// ==UserScript==
// @name         426800 - Discord Search Sync (Cek Kata, Trap, Solve, Trigger)
// @namespace    https://426800.vercel.app
// @version      2.1.1
// @description  Kumpulkan hasil CEK KATA, CEK TRAP, CARI SOLVE, dan CARI TRIGGER dari bot Sierra di panel Search Discord Web lalu kirim langsung ke 426800 (prioritas pesan terbaru).
// @author       426800
// @match        https://discord.com/channels/*
// @match        https://426800.vercel.app/*
// @match        http://127.0.0.1:*/*
// @match        http://localhost:*/*
// @grant        GM_setClipboard
// @grant        GM_setValue
// @grant        GM_getValue
// @grant        GM_addValueChangeListener
// @updateURL    https://426800.vercel.app/discord_cek_kata.user.js
// @downloadURL  https://426800.vercel.app/discord_cek_kata.user.js
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  const PAYLOAD_KEY = 'wh_discord_payload_v2';
  const APPLIED_KEY = 'wh_discord_applied_ts';
  const clean = (s) => String(s || '').toLowerCase().replace(/[^a-z]/g, '');

  // =========================================================================
  // BAGIAN 1: SISI 426800 (Menerima data dari Discord & menerapkan otomatis)
  // =========================================================================
  if (location.hostname !== 'discord.com') {
    const lsGet = (k, d) => {
      try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; }
      catch (e) { return d; }
    };
    const lsSet = (k, v) => {
      try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {}
    };

    function showBanner(summary) {
      let el = document.getElementById('wh-tm-banner');
      if (!el) {
        el = document.createElement('div');
        el.id = 'wh-tm-banner';
        el.style.cssText = [
          'position:fixed', 'right:16px', 'bottom:68px', 'z-index:99999',
          'display:flex', 'align-items:center', 'gap:10px', 'padding:10px 14px',
          'background:#181b22', 'color:#f2f3f5', 'border:1px solid #23a55a',
          'border-radius:10px', 'box-shadow:0 8px 24px rgba(0,0,0,.5)',
          'font:12px/1.4 Inter,system-ui,sans-serif', 'max-width:420px'
        ].join(';');
        document.body.appendChild(el);
      }
      el.innerHTML = `
        <div style="flex:1"><b style="color:#3dffb0">426800 · Sinkron Discord</b><br><span>${summary}</span></div>
        <button id="wh-tm-reload" style="background:#23a55a;color:#fff;border:none;border-radius:6px;padding:6px 10px;cursor:pointer;font-weight:600;font-size:11px;white-space:nowrap">Muat Ulang</button>
        <button id="wh-tm-close" style="background:none;border:none;color:#9ca3af;cursor:pointer;font-size:14px;padding:0 2px">✕</button>
      `;
      document.getElementById('wh-tm-reload').onclick = () => location.reload();
      document.getElementById('wh-tm-close').onclick = () => el.remove();
    }

    function applyPayload(p) {
      if (!p || !p.ts) return;
      const lastTs = Number(GM_getValue(APPLIED_KEY, 0)) || 0;
      if (p.ts <= lastTs) return;

      const wordsValid = Array.isArray(p.wordsValid) ? p.wordsValid : [];
      const wordsInvalid = Array.isArray(p.wordsInvalid) ? p.wordsInvalid : [];
      const trapsValid = Array.isArray(p.trapsValid) ? p.trapsValid : [];
      const trapsInvalid = Array.isArray(p.trapsInvalid) ? p.trapsInvalid : [];

      let addedW = 0, removedW = 0, addedT = 0, removedT = 0;

      // 1. Kata Valid & Tidak Valid -> wh_custom_v1 & wh_baseov_v1
      if (wordsValid.length || wordsInvalid.length) {
        const customSet = new Set(lsGet('wh_custom_v1', []));
        const ov = lsGet('wh_baseov_v1', { rm: [], add: [] });
        const rmSet = new Set(Array.isArray(ov.rm) ? ov.rm : []);
        const addSet = new Set(Array.isArray(ov.add) ? ov.add : []);

        for (const raw of wordsValid) {
          const w = clean(raw);
          if (w.length < 2) continue;
          if (rmSet.delete(w)) addedW++;
          if (!customSet.has(w)) { customSet.add(w); addedW++; }
        }
        for (const raw of wordsInvalid) {
          const w = clean(raw);
          if (w.length < 2) continue;
          if (customSet.delete(w)) removedW++;
          addSet.delete(w);
          if (!rmSet.has(w)) { rmSet.add(w); removedW++; }
        }

        lsSet('wh_custom_v1', [...customSet].sort());
        lsSet('wh_baseov_v1', { rm: [...rmSet].sort(), add: [...addSet].sort() });
      }

      // 2. Trap Valid & Tidak Valid -> wh_valid_v1, wh_bl_v1, wh_presets_v3
      if (trapsValid.length || trapsInvalid.length) {
        const validSet = new Set(lsGet('wh_valid_v1', []));
        const blSet = new Set(lsGet('wh_bl_v1', []));

        for (const raw of trapsValid) {
          const t = clean(raw);
          if (!t) continue;
          blSet.delete(t);
          if (!validSet.has(t)) { validSet.add(t); addedT++; }
        }

        const invTraps = new Set();
        for (const raw of trapsInvalid) {
          const t = clean(raw);
          if (!t) continue;
          validSet.delete(t);
          invTraps.add(t);
          if (!blSet.has(t)) { blSet.add(t); removedT++; }
        }

        lsSet('wh_valid_v1', [...validSet]);
        lsSet('wh_bl_v1', [...blSet]);

        // Hapus trap yang tidak valid dari semua grup di preset
        if (invTraps.size) {
          const pre = lsGet('wh_presets_v3', null);
          if (pre && typeof pre === 'object') {
            let changedPre = false;
            ['normal', 'brutal'].forEach((m) => {
              const list = pre[m] && pre[m].list;
              if (!Array.isArray(list)) return;
              list.forEach((pr) => {
                if (!Array.isArray(pr.groups)) return;
                pr.groups.forEach((g) => {
                  if (!Array.isArray(g.suffixes)) return;
                  const before = g.suffixes.length;
                  g.suffixes = g.suffixes.filter((s) => !invTraps.has(clean(s)));
                  if (g.suffixes.length !== before) changedPre = true;
                });
              });
            });
            if (changedPre) lsSet('wh_presets_v3', pre);
          }
        }
      }

      GM_setValue(APPLIED_KEY, p.ts);

      const parts = [];
      if (addedW) parts.push(`+${addedW} kata`);
      if (removedW) parts.push(`-${removedW} kata`);
      if (addedT) parts.push(`+${addedT} trap valid`);
      if (removedT) parts.push(`-${removedT} trap invalid`);
      showBanner(parts.length ? `${parts.join(', ')}. Klik Muat Ulang untuk menerapkan.` : 'Semua data sudah terbaru di 426800.');
    }

    // Cek kalau ada kiriman yang menunggu saat tab 426800 baru dibuka
    const pending = GM_getValue(PAYLOAD_KEY, null);
    if (pending) applyPayload(pending);

    // Dengarkan kiriman real-time dari tab Discord
    if (typeof GM_addValueChangeListener === 'function') {
      GM_addValueChangeListener(PAYLOAD_KEY, (_name, _oldVal, newVal) => {
        if (newVal) applyPayload(newVal);
      });
    }
    return;
  }

  // =========================================================================
  // BAGIAN 2: SISI DISCORD WEB (Hanya memindai panel Search, paginasi manual)
  // =========================================================================
  // word/trap -> { ok: boolean, ts: number } (hanya ditimpa jika pesan lebih baru)
  const wordsMap = new Map();
  const trapsMap = new Map();
  let lastSig = '';

  function setIfNewer(map, key, ok, ts) {
    const prev = map.get(key);
    if (!prev) {
      map.set(key, { ok, ts });
      return 1;
    }
    if (ts > prev.ts || (ts === prev.ts && ok !== prev.ok)) {
      map.set(key, { ok, ts });
      return 1;
    }
    return 0;
  }

  function getMessageTimestamp(embedEl) {
    // Cari container pesan terdekat yang punya <time datetime="...">
    const msg =
      embedEl.closest('[class*="searchResult_"]') ||
      embedEl.closest('[id^="chat-messages-"]') ||
      embedEl.closest('li') ||
      embedEl.parentElement;
    if (!msg) return 0;
    const timeEl = msg.querySelector('time[datetime]');
    if (!timeEl) return 0;
    const parsed = Date.parse(timeEl.getAttribute('datetime'));
    return Number.isFinite(parsed) ? parsed : 0;
  }

  function getText(el) {
    if (!el) return '';
    let out = '';
    for (const node of el.childNodes) {
      if (node.nodeType === Node.TEXT_NODE) {
        out += node.textContent;
      } else if (node.nodeType === Node.ELEMENT_NODE) {
        if (node.tagName === 'IMG' && node.alt) {
          out += node.alt;
        } else if (node.tagName === 'BR') {
          out += '\n';
        } else {
          const isBlock = /^(DIV|P|LI|ARTICLE|SECTION|TR)$/.test(node.tagName);
          if (isBlock && out && !out.endsWith('\n')) out += '\n';
          out += getText(node);
          if (isBlock && !out.endsWith('\n')) out += '\n';
        }
      }
    }
    return out;
  }

  function getSearchContainer() {
    const res = document.querySelector('[class*="searchResult_"]');
    if (res) {
      return (
        res.closest('[class*="searchResultsWrap"]') ||
        res.closest('#search-results') ||
        res.closest('section') ||
        res.parentElement
      );
    }
    return (
      document.querySelector('[class*="searchResultsWrap"]') ||
      document.querySelector('#search-results')
    );
  }

  function parseEmbedText(raw, ts) {
    if (!raw) return 0;
    let changed = 0;

    // 1. CEK KATA (satuan & daftar massal)
    if (/CEK KATA/i.test(raw)) {
      const listRegex = /\b\d+\s*\|\s*([A-Za-z-]+)\s*\|\s*([^\n]+)/g;
      let m;
      while ((m = listRegex.exec(raw)) !== null) {
        const w = clean(m[1]);
        const st = m[2];
        if (w.length < 2) continue;
        const inv = /tidak\s+valid/i.test(st);
        const val = !inv && /\bvalid\b/i.test(st);
        if (val || inv) changed += setIfNewer(wordsMap, w, val, ts);
      }
      const sw = raw.match(/Kata\s*:\s*([A-Za-z-]+)/i);
      const ss = raw.match(/Status\s*:\s*([^\n]+)/i);
      if (sw && ss) {
        const w = clean(sw[1]);
        const st = ss[1];
        if (w.length >= 2) {
          const inv = /tidak\s+valid/i.test(st);
          const val = !inv && /\bvalid\b/i.test(st);
          if (val || inv) changed += setIfNewer(wordsMap, w, val, ts);
        }
      }
    }

    // 2. CEK TRAP (bisa banyak blok Trap/Trigger/Solve/Status dalam 1 embed)
    if (/CEK TRAP/i.test(raw)) {
      const trapRegex = /Trap\s*:\s*([A-Za-z-]+)[\s\S]*?Status\s*:\s*([^\n]+)/gi;
      let m;
      while ((m = trapRegex.exec(raw)) !== null) {
        const t = clean(m[1]);
        const st = m[2];
        if (!t) continue;
        const inv = /tidak\s+bisa\s+spawn|tidak\s+valid|error/i.test(st);
        const val = !inv && /bisa\s+spawn|\bvalid\b/i.test(st);
        if (val || inv) changed += setIfNewer(trapsMap, t, val, ts);
      }
    }

    // 3. CARI SOLVE & CARI TRIGGER (semua baris "1 | kata" dianggap kata valid)
    if (/CARI SOLVE|CARI TRIGGER/i.test(raw)) {
      const rowRegex = /^\s*\d+\s*\|\s*([A-Za-z-]+)\s*$/gm;
      let m;
      while ((m = rowRegex.exec(raw)) !== null) {
        const w = clean(m[1]);
        if (w.length < 2) continue;
        changed += setIfNewer(wordsMap, w, true, ts);
      }
    }

    return changed;
  }

  function scanSearchPanel() {
    const panel = getSearchContainer();
    const ui = document.getElementById('wh-tm-box');
    if (!panel) {
      if (ui) ui.style.display = 'none';
      return;
    }
    if (ui) ui.style.display = 'flex';

    // Pindai tiap item hasil search (lebih tahan terhadap perubahan class embed Discord)
    let items = panel.querySelectorAll('[class*="searchResult_"], [id^="chat-messages-"]');
    if (!items.length) items = panel.querySelectorAll('article, li');
    items.forEach((el) => {
      const ts = getMessageTimestamp(el);
      const txt = (el.innerText || getText(el) || '').replace(/\r/g, '');
      parseEmbedText(txt, ts);
    });

    let wv = 0, wi = 0, tv = 0, ti = 0;
    wordsMap.forEach((v) => { if (v.ok) wv++; else wi++; });
    trapsMap.forEach((v) => { if (v.ok) tv++; else ti++; });
    const sig = `${wv}:${wi}:${tv}:${ti}`;
    if (sig !== lastSig) {
      lastSig = sig;
      updateUI(wv, wi, tv, ti);
    }
  }

  function showToast(msg) {
    const t = document.getElementById('wh-tm-toast');
    if (!t) return;
    t.textContent = msg;
    t.style.opacity = '1';
    clearTimeout(t._timer);
    t._timer = setTimeout(() => { t.style.opacity = '0'; }, 2400);
  }

  function updateUI(wv = 0, wi = 0, tv = 0, ti = 0) {
    const s1 = document.getElementById('wh-tm-stats-w');
    const s2 = document.getElementById('wh-tm-stats-t');
    if (s1) s1.textContent = `Kata: +${wv} valid · ${wi} invalid`;
    if (s2) s2.textContent = `Trap: +${tv} valid · ${ti} invalid`;
  }

  function buildPayload() {
    const wordsValid = [], wordsInvalid = [], trapsValid = [], trapsInvalid = [];
    wordsMap.forEach((v, w) => (v.ok ? wordsValid : wordsInvalid).push(w));
    trapsMap.forEach((v, t) => (v.ok ? trapsValid : trapsInvalid).push(t));
    return {
      ts: Date.now(),
      wordsValid: wordsValid.sort(),
      wordsInvalid: wordsInvalid.sort(),
      trapsValid: trapsValid.sort(),
      trapsInvalid: trapsInvalid.sort()
    };
  }

  function mountUI() {
    if (document.getElementById('wh-tm-box')) return;
    const box = document.createElement('div');
    box.id = 'wh-tm-box';
    box.style.cssText = [
      'position:fixed', 'right:16px', 'bottom:68px', 'z-index:99999',
      'display:none', 'flex-direction:column', 'gap:6px', 'padding:10px 12px',
      'background:#1e1f22', 'color:#f2f3f5', 'border:1px solid #3f4147',
      'border-radius:10px', 'box-shadow:0 6px 20px rgba(0,0,0,.45)',
      'font:12px/1.4 Inter,system-ui,sans-serif', 'min-width:230px'
    ].join(';');

    box.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
        <b style="font-size:12px">426800 · Discord Sync</b>
        <button id="wh-tm-reset" style="background:none;border:none;color:#f23f43;cursor:pointer;font-size:11px;padding:0">Reset</button>
      </div>
      <div id="wh-tm-stats-w" style="color:#b5bac1;font-size:11px">Kata: +0 valid · 0 invalid</div>
      <div id="wh-tm-stats-t" style="color:#b5bac1;font-size:11px;margin-top:-4px">Trap: +0 valid · 0 invalid</div>
      <div style="display:flex;gap:6px;margin-top:2px">
        <button id="wh-tm-send" style="flex:1;background:#23a55a;color:#fff;border:none;border-radius:6px;padding:6px 10px;cursor:pointer;font-weight:600;font-size:11px">Kirim ke 426800</button>
        <button id="wh-tm-copy" style="background:#5865f2;color:#fff;border:none;border-radius:6px;padding:6px 10px;cursor:pointer;font-weight:600;font-size:11px">Salin</button>
      </div>
      <div id="wh-tm-toast" style="font-size:11px;color:#3dffb0;min-height:14px;opacity:0;transition:opacity .2s"></div>
    `;

    document.body.appendChild(box);

    document.getElementById('wh-tm-send').onclick = () => {
      if (!wordsMap.size && !trapsMap.size) return showToast('Belum ada data terkumpul.');
      const p = buildPayload();
      GM_setValue(PAYLOAD_KEY, p);
      showToast('Terkirim ke 426800! Cek tab 426800.');
    };

    document.getElementById('wh-tm-copy').onclick = () => {
      if (!wordsMap.size && !trapsMap.size) return showToast('Belum ada data terkumpul.');
      const p = buildPayload();
      const lines = [];
      if (p.wordsValid.length) lines.push('# KATA VALID\n' + p.wordsValid.join('\n'));
      if (p.wordsInvalid.length) lines.push('# KATA TIDAK VALID\n' + p.wordsInvalid.join('\n'));
      if (p.trapsValid.length) lines.push('# TRAP VALID\n' + p.trapsValid.join('\n'));
      if (p.trapsInvalid.length) lines.push('# TRAP TIDAK VALID\n' + p.trapsInvalid.join('\n'));
      const text = lines.join('\n\n');
      if (typeof GM_setClipboard === 'function') GM_setClipboard(text, 'text');
      else if (navigator.clipboard) navigator.clipboard.writeText(text);
      showToast('Ringkasan disalin ke clipboard!');
    };

    document.getElementById('wh-tm-reset').onclick = () => {
      wordsMap.clear();
      trapsMap.clear();
      lastSig = '';
      updateUI(0, 0, 0, 0);
      showToast('Daftar direset.');
    };
  }

  mountUI();
  scanSearchPanel();
  let debounce = null;
  const observer = new MutationObserver(() => {
    clearTimeout(debounce);
    debounce = setTimeout(scanSearchPanel, 300);
  });
  observer.observe(document.body, { childList: true, subtree: true });
})();
