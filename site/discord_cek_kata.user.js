// ==UserScript==
// @name         426800 - Discord Search Sync
// @namespace    https://426800.vercel.app
// @version      2.8.1
// @description  Kumpulkan hasil CEK KATA, CEK TRAP, CARI SOLVE, dan CARI TRIGGER dari panel Search Discord Web lalu kirim ke 426800.
// @author       426800
// @match        https://discord.com/*
// @match        https://426800.vercel.app/*
// @match        http://127.0.0.1:*/*
// @match        http://localhost:*/*
// @noframes
// @grant        GM_setClipboard
// @grant        GM_setValue
// @grant        GM_getValue
// @grant        GM_addValueChangeListener
// @grant        GM_xmlhttpRequest
// @connect      127.0.0.1
// @updateURL    https://426800.vercel.app/discord_cek_kata.user.js
// @downloadURL  https://426800.vercel.app/discord_cek_kata.user.js
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  const PAYLOAD_KEY = 'wh_discord_payload_v3';
  const APPLIED_KEY = 'wh_discord_applied_ts_v3';
  const clean = (s) => String(s || '').toLowerCase().replace(/[^a-z]/g, '');

  // =========================================================================
  // Sisi 426800 Web. Aplikasi Windows menerima format yang sama lewat clipboard.
  const ACK_KEY = 'wh_discord_inbox_receipt_v1';
  const CLIPBOARD_PREFIX = '426800 DISCORD\n';
  const serialize = payload => CLIPBOARD_PREFIX + JSON.stringify(payload);

  if (location.hostname !== 'discord.com') {
    const deliver = payload => {
      if (!payload?.ts || payload.ts <= (Number(GM_getValue(APPLIED_KEY, 0)) || 0) ||
          !document.getElementById('inboxModal')) return;
      window.dispatchEvent(new CustomEvent('wh-discord-deliver', { detail:serialize(payload) }));
    };
    window.addEventListener('wh-discord-received', event => {
      try {
        const receipt = JSON.parse(event.detail);
        GM_setValue(APPLIED_KEY, receipt.ts);
        GM_setValue(ACK_KEY, receipt);
      } catch {}
    });
    GM_addValueChangeListener(PAYLOAD_KEY, (_key, _old, payload) => deliver(payload));
    const pending = () => deliver(GM_getValue(PAYLOAD_KEY, null));
    if (document.getElementById('inboxModal')) pending();
    else {
      const observer = new MutationObserver(() => {
        if (!document.getElementById('inboxModal')) return;
        observer.disconnect();
        pending();
      });
      observer.observe(document.body, { childList:true, subtree:true });
    }
    return;
  }

  // Sisi Discord Web.
  const wordsMap = new Map(); // word -> { ok, ts }
  const candidatesMap = new Map();
  const trapsMap = new Map(); // trap -> { ok, trig, sol, ts }
  let lastSig = '', summaryRevision = 0;
  const MARKERS_KEY = 'wh_discord_search_markers_v1';
  const searches = GM_getValue(MARKERS_KEY, {});
  let activeSearch = '', previousNewest = null, navigation = null;
  let currentPage = [];
  const staged = new Map();

  function searchKey() {
    const editor = document.querySelector('[class*="searchBar_"][contenteditable="true"], [class*="searchBar_"] [contenteditable="true"], [class*="searchBar_"] input, [role="search"] [contenteditable="true"], [role="search"] input');
    const query = (editor?.value || editor?.textContent || new URLSearchParams(location.search).get('query') || '').replace(/\s+/g, ' ').trim();
    const scope = location.pathname.match(/^\/channels\/(@me\/\d+|\d+)/)?.[1];
    const sort = document.querySelector('[class*="searchHeader_"] [aria-selected="true"]')?.textContent?.trim() || '';
    return scope && query ? JSON.stringify([scope, query, sort]) : '';
  }

  function messageRecord(el) {
    const link = [...el.querySelectorAll('a[href*="/channels/"]')].find(a =>
      /^\/channels\/(?:@me|\d+)\/\d+\/\d+$/.test(a.pathname));
    const selector = '[id^="chat-messages-"], [data-list-item-id*="chat-messages-"]';
    const node = el.matches(selector) ? el : el.querySelector(selector);
    const ids = (node?.dataset.listItemId || node?.id)?.match(/chat-messages-(?:(\d+)-)?(\d+)$/);
    const content = el.querySelector('[id^="message-content-"], [id^="message-accessories-"], [id^="message-timestamp-"]');
    const id = ids?.[2] || content?.id.match(/-(\d+)$/)?.[1] || link?.pathname.split('/').pop();
    if (!id) return null;
    const scope = location.pathname.split('/')[2];
    const channel = ids?.[1] || el.closest('[data-channel-id]')?.dataset.channelId ||
      el.querySelector('[data-channel-id]')?.dataset.channelId || (scope === '@me' ? location.pathname.split('/')[3] : '');
    const path = channel ? '/channels/' + scope + '/' + channel + '/' + id :
      link?.pathname.endsWith('/' + id) ? link.pathname : '';
    const ts = getMessageTimestamp(el) || Number((BigInt(id) >> 22n) + 1420070400000n);
    const author = el.querySelector('[id^="message-username-"], [class*="username_"]')?.textContent?.replace(/(?:\s*(?:Verified App|APP))+$/gi, '').trim() || '';
    return { id, ts, url: path ? 'https://discord.com' + path : '', author };
  }

  function rememberDelivered(entries) {
    for (const [key, ids] of entries) {
      const record = searches[key];
      if (record) record.seen = [...new Set([...(record.seen || []), ...ids])];
    }
    if (entries.size) GM_setValue(MARKERS_KEY, searches);
  }


  function markerBody(raw) {
    const start = raw.search(/\b(?:CEK KATA|CEK TRAP|CARI SOLVE|CARI TRIGGER)\b/i);
    return (start < 0 ? raw : raw.slice(start)).split(/\r?\n/).map(line => line.trim())
      .filter(line => line && !/^[\s,'’—-]+$/.test(line)).join('\n');
  }

  function refreshMarkers() {
    const record = searches[activeSearch];
    for (const [side, marker, title] of [
      ['new', previousNewest || record?.newest, 'Pesan terbaru yang sudah dipindai'],
      ['old', record?.oldest, 'Pesan terlama yang sudah dipindai'],
    ]) {
      const button = document.getElementById('wh-tm-' + side);
      const preview = document.getElementById('wh-tm-' + side + '-preview');
      button.disabled = !marker;

      const body = marker ? markerBody(marker.text || '') : '';
      const author = marker?.author?.replace(/(?:\s*(?:Verified App|APP))+$/gi, '').trim() || '';
      const key = JSON.stringify([marker?.id,marker?.ts,body,author]);
      if (preview.dataset.content === key) continue;
      preview.dataset.content = key;
      const label = document.createElement('strong');
      label.textContent = title;
      const name = document.createElement('div');
      name.className = 'wh-tm-message-author';
      name.textContent = author;
      const embed = document.createElement('div');
      embed.className = 'wh-tm-embed';
      if (!marker) embed.textContent = 'Belum ada penanda untuk pencarian ini.';
      else body.split('\n').forEach((line, i) => {
        const row = document.createElement(i === 0 ? 'strong' : 'div');
        row.textContent = line;
        if (/^(Sisa kuota|Daftar )/i.test(line)) row.className = 'wh-tm-embed-section';
        if (/^Sisa kuota/i.test(line)) row.classList.add('wh-tm-embed-muted');
        embed.append(row);
      });
      const time = document.createElement('time');
      time.className = 'wh-tm-message-time';
      if (marker?.ts) time.textContent = new Intl.DateTimeFormat('id-ID',{dateStyle:'medium',timeStyle:'short'}).format(marker.ts);
      preview.replaceChildren(label, ...(author ? [name] : []), ...(time.textContent ? [time] : []), embed);
    }
  }

  function advanceNavigation(panel) {
    if (!navigation || !currentPage.length) return;
    const { marker } = navigation;
    const match = currentPage.find(row => row.id === marker.id);
    if (match) {
      match.el.scrollIntoView({ block: 'center' });
      showToast('Sampai di pesan penanda.');
      navigation = null;
      return;
    }
    const signature = currentPage.map(row => row.id).join(',');
    if (signature === navigation.page) return;
    const times = currentPage.map(row => row.ts);
    const older = marker.ts < Math.min(...times);
    const newer = marker.ts > Math.max(...times);
    const ascending = /oldest|terlama/i.test(JSON.parse(activeSearch)[2]);
    const forward = ascending ? newer : older;
    const pagination = panel.querySelector('[class*="pagination" i]') || panel;
    const label = forward ? /^(next(?: page)?|berikutnya|halaman berikutnya)$/i : /^(previous(?: page)?|sebelumnya|halaman sebelumnya)$/i;
    const button = [...pagination.querySelectorAll('button')].find(btn =>
      label.test((btn.getAttribute('aria-label') || btn.textContent).trim()));
    if ((!older && !newer) || !button || button.disabled || button.getAttribute('aria-disabled') === 'true') {
      showToast('Halaman penanda tidak ditemukan. Klik panah lagi untuk buka tautan pesan.');
      navigation.fallback = true;
      return;
    }
    navigation.page = signature;
    const attempt = navigation;
    button.click();
    setTimeout(() => {
      if (navigation !== attempt || navigation.page !== signature || navigation.fallback) return;
      navigation.fallback = true;
      showToast('Paginasi tidak berubah. Klik panah lagi untuk buka tautan pesan.');
    }, 4500);
  }



  function setWordIfNewer(key, ok, ts) {
    const prev = wordsMap.get(key);
    if (!prev || ts > prev.ts || (ts === prev.ts && ok !== prev.ok)) {
      if (prev?.ok !== ok) summaryRevision++;
      wordsMap.set(key, { ok, ts });
    }
  }

  function setTrapIfNewer(key, ok, trig, sol, ts) {
    const prev = trapsMap.get(key);
    if (!prev || ts > prev.ts || (ts === prev.ts && ok !== prev.ok)) {
      if (prev?.ok !== ok) summaryRevision++;
      trapsMap.set(key, { ok, trig, sol, ts });
    }
  }

  function getMessageTimestamp(el) {
    const msg =
      el.closest('[class*="searchResult_"]') ||
      el.closest('[id^="chat-messages-"]') ||
      el.closest('li') ||
      el.parentElement;
    if (!msg) return 0;
    const timeEl = msg.querySelector('time[datetime]');
    if (!timeEl) return 0;
    const parsed = Date.parse(timeEl.getAttribute('datetime'));
    return Number.isFinite(parsed) ? parsed : 0;
  }

  function getSearchContainer() {
    const panel = document.querySelector('#search-results, [class*="searchResultsWrap"], [class*="searchResultsContainer"], [data-list-id="search-results"]');
    if (panel) return panel;
    const result = document.querySelector('[class*="searchResult_"]');
    return result?.closest('section, [role="region"]') || result?.parentElement || null;
  }

  function parseEmbedText(raw, ts) {
    if (!raw) return;

    if (/CEK KATA/i.test(raw)) {
      const listRegex = /\b\d+\s*\|\s*([A-Za-z-]+)\s*\|\s*([^\n]+)/g;
      let m;
      while ((m = listRegex.exec(raw)) !== null) {
        const w = clean(m[1]);
        const st = m[2];
        if (w.length < 2) continue;
        const inv = /tidak\s+valid/i.test(st);
        const val = !inv && /\bvalid\b/i.test(st);
        if (val || inv) setWordIfNewer(w, val, ts);
      }
      const sw = raw.match(/Kata\s*:\s*([A-Za-z-]+)/i);
      const ss = raw.match(/Status\s*:\s*([^\n]+)/i);
      if (sw && ss) {
        const w = clean(sw[1]);
        const st = ss[1];
        if (w.length >= 2) {
          const inv = /tidak\s+valid/i.test(st);
          const val = !inv && /\bvalid\b/i.test(st);
          if (val || inv) setWordIfNewer(w, val, ts);
        }
      }
    }

    if (/CEK TRAP/i.test(raw)) {
      const blocks = raw.split(/\bTrap\s*:\s*/i).slice(1);
      for (const block of blocks) {
        const t = clean(block.match(/^[A-Za-z-]+/)?.[0] || '');
        const parseCount = label => {
          const value = block.match(new RegExp(label + '\\s*:\\s*([\\d.,]+)', 'i'))?.[1];
          return value === undefined ? null : Number(value.replace(/[.,]/g, ''));
        };
        const st = block.match(/Status\s*:\s*([^\n]+)/i)?.[1] || '';
        if (!t) continue;
        const inv = /tidak\s+bisa\s+(?:spawn|muncul)|tidak\s+valid|\binvalid\b|error/i.test(st);
        const val = !inv && /bisa\s+(?:spawn|muncul)|\bvalid\b/i.test(st);
        if (val || inv) setTrapIfNewer(t, val, parseCount('Trigger'), parseCount('Solve'), ts);
      }
    }

    if (/CARI SOLVE|CARI TRIGGER/i.test(raw)) {
      const kind = /CARI SOLVE/i.test(raw) ? 'sol' : 'trig';
      const target = raw.match(/(?:Awalan|Akhiran|Trap)\s*:\s*([a-z]{1,7})\b/i) ||
        raw.match(/CARI (?:SOLVE|TRIGGER)\s*[:–-]\s*([a-z]{1,7})\b/i);
      if (target) {
        const t = clean(target[1]), at = kind + 'At';
        const existing = candidatesMap.get(t) || { t, ts: 0 };
        const total = raw.match(/(?:Total(?:\s+(?:kata|solve|trigger))?|Jumlah\s+(?:kata|solve|trigger))\s*:\s*([\d.,]+)/i);
        if (total && ts >= (existing[at] || 0)) {
          candidatesMap.set(t, { ...existing, ts: Math.max(ts, existing.ts), [at]: ts,
            ...(total ? { [kind]: Number(total[1].replace(/[.,]/g, '')) } : {}) });
        }
      }
      const rowRegex = /^\s*\d+\s*\|\s*([A-Za-z-]+)\s*$/gm;
      let m;
      while ((m = rowRegex.exec(raw)) !== null) {
        const w = clean(m[1]);
        if (w.length >= 2) setWordIfNewer(w, true, ts);
      }
    }
  }

  function scanSearchPanel() {
    const onChannels = location.pathname.startsWith('/channels/');
    const panel = onChannels ? getSearchContainer() : null;
    const ui = document.getElementById('wh-tm-box');
    const launcher = document.getElementById('wh-tm-launch');
    if (!panel) {
      activeSearch = '';
      navigation = null;
      if (ui && (!onChannels || !ui.dataset.manual)) ui.hidden = true;
      if (launcher) launcher.hidden = !onChannels || !ui?.hidden;
      return;
    }
    if (ui) ui.hidden = !!ui.dataset.collapsed;
    if (launcher) launcher.hidden = !ui?.hidden;

    const key = searchKey();
    if (activeSearch !== key) {
      activeSearch = key;
      previousNewest = searches[key]?.newest || null;
      navigation = null;
    }
    const record = searches[key] || { seen: [] };
    const delivered = new Set(record.seen);
    const pending = staged.get(key) || new Set();
    let changed = false;
    currentPage = [];
    let items = panel.querySelectorAll('[class*="searchResult_"]');
    if (!items.length) items = panel.querySelectorAll('[id^="chat-messages-"]');
    if (!items.length) items = panel.querySelectorAll('article, li');
    items.forEach((el) => {
      const ts = getMessageTimestamp(el);
      const txt = (el.innerText || '').replace(/\r/g, '');
      const message = key && messageRecord(el);
      if (message) currentPage.push({ ...message, el });
      if (message && (delivered.has(message.id) || pending.has(message.id))) return;
      parseEmbedText(txt, ts);
      if (!message || !/CEK KATA|CEK TRAP|CARI SOLVE|CARI TRIGGER/i.test(txt)) return;
      const marker = { ...message, text: markerBody(el.querySelector('[class*="embedFull_"], [class*="embedWrapper_"]')?.innerText || txt).slice(0, 1800) };
      if (!record.newest || BigInt(marker.id) > BigInt(record.newest.id)) {
        record.newest = marker;
        changed = true;
      }
      if (!record.oldest || BigInt(marker.id) < BigInt(record.oldest.id)) {
        record.oldest = marker;
        changed = true;
      }
      pending.add(message.id);
      staged.set(key, pending);
    });
    if (changed) {
      searches[key] = record;
      GM_setValue(MARKERS_KEY, searches);
    }
    refreshMarkers();
    if (navigation && !navigation.fallback) advanceNavigation(panel);
    if (previousNewest && currentPage.some(row => row.id === previousNewest.id)) {
      showToast('Penanda pemindaian sebelumnya ditemukan.');
      previousNewest = null;
      refreshMarkers();
    }

    let wv = 0, wi = 0, tv = 0, ti = 0;
    wordsMap.forEach((v) => { if (v.ok) wv++; else wi++; });
    trapsMap.forEach((v) => { if (v.ok) tv++; else ti++; });
    const sig = `${summaryRevision}:${wv}:${wi}:${tv}:${ti}`;
    if (sig !== lastSig) {
      lastSig = sig;
      updateUI(wv, wi, tv, ti);
    }
  }

  function showToast(msg) {
    const t = document.getElementById('wh-tm-toast');
    if (!t) return;
    t.textContent = msg;
    t.hidden = !msg;
  }

  const DICT_CACHE_KEY = 'wh_discord_dict_cache_v1';
  let dictWords = new Set(), dictValid = new Set(), dictBl = new Set(), dictTs = 0;

  function applyDictSnapshot(data, persist = false) {
    if (!data || typeof data.words !== 'string' || !data.words) return false;
    dictTs = Number(data.ts) || Date.now();
    dictWords = new Set(data.words.split('\n').filter(Boolean));
    dictValid = new Set(Array.isArray(data.valid) ? data.valid : []);
    dictBl = new Set(Array.isArray(data.bl) ? data.bl : []);
    if (persist) {
      try { GM_setValue(DICT_CACHE_KEY, { ts: dictTs, words: data.words, valid: [...dictValid], bl: [...dictBl] }); } catch {}
    }
    if (document.getElementById('wh-tm-box')) updateDictionaryCounts(computeLocalReceipt());
    return true;
  }

  function computeLocalReceipt() {
    if (!dictWords.size) return null;
    const wordMatches = { valid: 0, invalid: 0 };
    wordsMap.forEach((v, w) => {
      if (dictWords.has(w)) wordMatches[v.ok ? 'valid' : 'invalid']++;
    });
    const trapMatches = { valid: [0, 0, 0], invalid: [0, 0, 0] };
    trapsMap.forEach((v, t) => {
      const row = v.ok ? 'valid' : 'invalid';
      const idx = dictBl.has(t) ? 2 : dictValid.has(t) ? 0 : 1;
      trapMatches[row][idx]++;
    });
    return { wordMatches, trapMatches };
  }

  function refreshLocalDict() {
    if (typeof GM_xmlhttpRequest !== 'function') return;
    try {
      GM_xmlhttpRequest({
        method: 'GET',
        url: 'http://127.0.0.1:6789/discord-dict',
        timeout: 2500,
        onload: (res) => {
          if (res.status !== 200 || !res.responseText) return;
          try {
            const data = JSON.parse(res.responseText);
            if (data && data.words && (!dictTs || (Number(data.ts) || 0) >= dictTs)) {
              applyDictSnapshot(data, true);
            }
          } catch {}
        }
      });
    } catch {}
  }

  try { applyDictSnapshot(GM_getValue(DICT_CACHE_KEY, null), false); } catch {}

  function updateUI(wv = 0, wi = 0, tv = 0, ti = 0) {
    const stats = { wv, wi, tv, ti };
    for (const [key, value] of Object.entries(stats)) document.getElementById('wh-tm-' + key).textContent = value;
    updateDictionaryCounts(computeLocalReceipt());
  }

  const dictionaryStatuses = [
    ['valid','✓','Valid di kamus'],
    ['unchecked','?','Unchecked di kamus'],
    ['blacklist','⊘','Blacklist di kamus']
  ];
  function updateDictionaryCounts(receipt) {
    const set = (id,value) => { document.getElementById(id).textContent = Number.isSafeInteger(value) ? value : '–'; };
    for (const row of ['valid','invalid']) {
      set('wh-tm-word-' + row,receipt?.wordMatches?.[row]);
      dictionaryStatuses.forEach(([status],index) => set('wh-tm-trap-' + row + '-' + status,receipt?.trapMatches?.[row]?.[index]));
    }
  }
  function buildPayload() {
    const wordsValid = [], wordsInvalid = [], traps = [], wordTimes = {};
    wordsMap.forEach((v, w) => { (v.ok ? wordsValid : wordsInvalid).push(w); wordTimes[w] = v.ts; });
    trapsMap.forEach((v, t) => traps.push({ t, ok: v.ok, trig: v.trig, sol: v.sol, ts: v.ts }));
    traps.sort((a, b) => (b.ok - a.ok) || a.t.localeCompare(b.t));
    return {
      ts: Date.now(),
      wordsValid: wordsValid.sort(),
      wordsInvalid: wordsInvalid.sort(),
      traps, wordTimes, candidates: [...candidatesMap.values()]
    };
  }

  function mountUI() {
    if (document.getElementById('wh-tm-box')) return;
    const box = document.createElement('div');
    box.id = 'wh-tm-box';
    const style = document.createElement('style');
    style.textContent = `
      #wh-tm-box{--wh-line:#242630;--wh-mute:#959aac;--wh-accent:#3dffb0;position:fixed;right:16px;bottom:68px;z-index:99999;display:flex;flex-direction:column;width:min(336px,calc(100vw - 32px));box-sizing:border-box;background:#101116;color:#f1f2f6;border:1px solid var(--wh-line);border-radius:6px;box-shadow:0 12px 34px #000c,0 2px 10px #000a;font:13px/1.4 Inter,system-ui,sans-serif}
      #wh-tm-box[hidden],#wh-tm-launch[hidden]{display:none}
      #wh-tm-launch{position:fixed;right:16px;bottom:68px;z-index:99999;padding:8px 12px;background:#101116;color:#f1f2f6;border:1px solid #242630;border-radius:6px;cursor:pointer;font:13px/1.4 system-ui,sans-serif}
      #wh-tm-box button{appearance:none;background:transparent;border:0;color:inherit;border-radius:0;font:inherit;cursor:pointer;min-height:39px;padding:7px 10px}
      #wh-tm-box button:hover{background:#1a1c23}
      #wh-tm-box button:focus-visible{outline:1px solid var(--wh-accent);outline-offset:-2px}
      #wh-tm-box header,#wh-tm-box .wh-tm-actions{display:flex;align-items:stretch;border-bottom:1px solid var(--wh-line)}
      #wh-tm-box header b{flex:1;align-self:center;padding-inline:12px;font-weight:600}
      #wh-tm-box header button{color:#ff6582;border-left:1px solid var(--wh-line)}
      #wh-tm-box #wh-tm-collapse{flex:0 0 40px;width:40px;height:40px;padding:0;line-height:1;font-size:17px;color:inherit}
      #wh-tm-box .wh-tm-summary{width:100%;table-layout:fixed;border-collapse:collapse;font:inherit}
      #wh-tm-box .wh-tm-summary :is(th,td){padding:6px;border-bottom:1px solid var(--wh-line);text-align:left}
      #wh-tm-box .wh-tm-summary th{border-right:1px solid var(--wh-line);vertical-align:top;font-size:11px;font-weight:500}
      #wh-tm-box .wh-tm-category-col{width:17%}
      #wh-tm-box .wh-tm-result-col{width:33%}
      #wh-tm-box .wh-tm-status-col{width:calc(50% / 3)}
      #wh-tm-box .wh-tm-summary tbody+tbody tr:first-child>*{border-top:1px solid var(--wh-line)}
      #wh-tm-box .wh-tm-summary td+td{border-left:1px solid var(--wh-line)}
      #wh-tm-box .wh-tm-stat{display:flex;justify-content:space-between;align-items:center;gap:4px;min-width:0;font-size:11px;line-height:18px}
      #wh-tm-box .wh-tm-stat b{font-weight:400;color:var(--wh-mute);font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
      #wh-tm-box .wh-tm-icon{width:13px;flex:none;text-align:center;font-size:14px}
      #wh-tm-box .wh-tm-actions{border-bottom:0}
      #wh-tm-box .wh-tm-actions button{flex:1;min-width:0;white-space:nowrap;padding-inline:5px;font-size:12px}
      #wh-tm-box #wh-tm-copy{color:var(--wh-accent)}
      #wh-tm-box .wh-tm-marker{display:flex;flex:0 0 36px;align-items:stretch}
      #wh-tm-box .wh-tm-actions > * + *{border-left:1px solid var(--wh-line)}
      #wh-tm-box .wh-tm-marker button{font-size:16px}
      #wh-tm-box .wh-tm-marker button:disabled{opacity:.35;cursor:default}
      #wh-tm-box .wh-tm-preview{display:none;position:absolute;inset:auto 0 calc(100% + 6px);padding:10px 12px;background:#101116;border:1px solid var(--wh-line);border-radius:6px;box-shadow:0 8px 24px #0008;white-space:pre-line;overflow-wrap:anywhere;max-height:34vh;overflow:auto}
      #wh-tm-box .wh-tm-marker:is(:hover,:focus-within) .wh-tm-preview{display:block}
      #wh-tm-box .wh-tm-preview>strong{display:block;font-size:11px;font-weight:500;color:var(--wh-mute);padding-bottom:6px;border-bottom:1px solid var(--wh-line);margin-bottom:6px}
      #wh-tm-box .wh-tm-message-author{color:var(--wh-accent);font-size:12px;margin-bottom:1px}
      #wh-tm-box .wh-tm-message-time{display:block;color:var(--wh-mute);font-size:11px;margin-bottom:5px}
      #wh-tm-box .wh-tm-embed{background:#1b1d25;border:1px solid var(--wh-line);border-left:2px solid var(--wh-accent);border-radius:5px;padding:9px 10px;font-size:12px;line-height:1.4}
      #wh-tm-box .wh-tm-embed-section{border-top:1px solid var(--wh-line);margin-top:6px;padding-top:6px}
      #wh-tm-box .wh-tm-embed-muted{color:var(--wh-mute);font-size:11px}
      #wh-tm-toast{padding:8px 12px;border-top:1px solid var(--wh-line);color:var(--wh-mute);white-space:normal;overflow-wrap:anywhere}
    `;
    document.head.appendChild(style);
    const stat = (label,id,value = '–') => `<span class="wh-tm-stat">${label}<b id="${id}">${value}</b></span>`;
    const result = (kind,row,id) => `<td>${stat(row === 'valid' ? 'Valid' : 'Invalid','wh-tm-' + id,0)}</td>` +
      (kind === 'word' ? `<td colspan="3">${stat('Sesuai Kamus','wh-tm-word-' + row)}</td>` :
        dictionaryStatuses.map(([status,icon,title]) => `<td>${stat(`<span class="wh-tm-icon" title="${title}" aria-label="${title}" role="img">${icon}</span>`,'wh-tm-trap-' + row + '-' + status)}</td>`).join(''));
    box.innerHTML = `
      <header><b>Sinkron Discord</b><button type="button" id="wh-tm-reset">Reset</button><button type="button" id="wh-tm-collapse" aria-label="Tutup ringkasan">×</button></header>
      <table class="wh-tm-summary">
        <colgroup><col class="wh-tm-category-col"><col class="wh-tm-result-col"><col span="3" class="wh-tm-status-col"></colgroup>
        <tbody><tr><th rowspan="2" scope="rowgroup">Kata</th>${result('word','valid','wv')}</tr><tr>${result('word','invalid','wi')}</tr></tbody>
        <tbody><tr><th rowspan="2" scope="rowgroup">Trap</th>${result('trap','valid','tv')}</tr><tr>${result('trap','invalid','ti')}</tr></tbody>
      </table>
      <div class="wh-tm-actions">
        <div class="wh-tm-marker"><button type="button" id="wh-tm-new" aria-label="Pesan terbaru" aria-describedby="wh-tm-new-preview" disabled>←</button><div class="wh-tm-preview" id="wh-tm-new-preview" role="tooltip"></div></div>
        <button type="button" id="wh-tm-send">Kirim ke Web</button>
        <div class="wh-tm-marker"><button type="button" id="wh-tm-old" aria-label="Pesan terlama" aria-describedby="wh-tm-old-preview" disabled>→</button><div class="wh-tm-preview" id="wh-tm-old-preview" role="tooltip"></div></div>
        <button type="button" id="wh-tm-copy">Salin untuk Aplikasi</button>
      </div>
      <div id="wh-tm-toast" role="status" hidden></div>
    `;

    box.hidden = true;
    const launcher = document.createElement('button');
    launcher.type = 'button';
    launcher.id = 'wh-tm-launch';
    launcher.hidden = true;
    launcher.textContent = 'Sinkron Discord';
    launcher.setAttribute('aria-controls', box.id);
    launcher.onclick = () => {
      delete box.dataset.collapsed;
      box.dataset.manual = 'true';
      box.hidden = false;
      launcher.hidden = true;
    };
    box.querySelector('#wh-tm-collapse').onclick = () => {
      delete box.dataset.manual;
      box.dataset.collapsed = 'true';
      box.hidden = true;
      launcher.hidden = false;
    };
    document.body.append(box, launcher);

    for (const side of ['new', 'old']) {
      box.querySelector('#wh-tm-' + side).onclick = () => {
        const record = searches[activeSearch];
        const marker = navigation?.side === side ? navigation.marker :
          (side === 'new' ? previousNewest || record?.newest : record?.oldest);
        if (!marker) return;
        if (navigation?.fallback && navigation.side === side && navigation.marker.id === marker.id) {
          if (marker.url) window.open(marker.url, '_blank', 'noopener,noreferrer');
          else showToast('Discord tidak menampilkan tautan untuk pesan ini.');
          navigation = null;
          return;
        }
        if (navigation?.side === side && navigation.marker.id === marker.id) {
          navigation = null;
          showToast('Pencarian penanda dihentikan.');
          return;
        }
        navigation = { marker, side };
        showToast('Mencari halaman pesan…');
        const panel = getSearchContainer();
        if (panel && currentPage.length) advanceNavigation(panel);
        else {
          navigation.fallback = true;
          showToast('Hasil pencarian tidak terlihat. Klik panah lagi untuk buka tautan pesan.');
        }
      };
    }

    let awaiting = 0, sentSignature = '', sentEntries;
    GM_addValueChangeListener(ACK_KEY, (_key, _old, receipt) => {
      if (receipt?.ts !== awaiting) return;
      if (sentEntries) rememberDelivered(sentEntries);
      if (lastSig === sentSignature) updateDictionaryCounts(receipt);
      showToast('Diterima di 426800 Web.');
    });
    document.getElementById('wh-tm-send').onclick = () => {
      if (!wordsMap.size && !trapsMap.size && !candidatesMap.size) return showToast('Belum ada data.');
      const payload = buildPayload();
      awaiting = payload.ts;
      sentSignature = lastSig;
      sentEntries = new Map([...staged].map(([key, ids]) => [key, [...ids]]));
      showToast('Menunggu 426800 Web…');
      GM_setValue(PAYLOAD_KEY, payload);
    };

    document.getElementById('wh-tm-copy').onclick = async () => {
      if (!wordsMap.size && !trapsMap.size && !candidatesMap.size) return showToast('Belum ada data.');
      try {
        const text = serialize(buildPayload());
        if (typeof GM_setClipboard === 'function') GM_setClipboard(text, 'text');
        else await navigator.clipboard.writeText(text);
        rememberDelivered(staged);
        showToast('Disalin. Ctrl+V di 426800.');
      } catch { showToast('Clipboard tidak bisa ditulis.'); }
    };

    document.getElementById('wh-tm-reset').onclick = () => {
      wordsMap.clear();
      staged.clear();
      trapsMap.clear(); candidatesMap.clear();
      lastSig = '';
      updateUI(0, 0, 0, 0);
      refreshLocalDict();
      showToast('Direset.');
    };
  }

  mountUI();
  refreshLocalDict();
  setInterval(() => { if (!document.hidden) refreshLocalDict(); }, 60000);
  scanSearchPanel();
  let debounce = null;
  const observer = new MutationObserver(records => {
    if (records.every(({target}) => target.closest?.('#wh-tm-box, #wh-tm-launch'))) return;
    clearTimeout(debounce);
    debounce = setTimeout(scanSearchPanel, 300);
  });
  observer.observe(document.body, { childList: true, subtree: true });
})();
