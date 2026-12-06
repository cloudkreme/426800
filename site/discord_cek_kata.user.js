// ==UserScript==
// @name         426800 - Discord Search Sync (Cek Kata, Trap, Solve, Trigger)
// @namespace    https://426800.vercel.app
// @version      2.2.0
// @description  Kumpulkan hasil CEK KATA, CEK TRAP, CARI SOLVE, dan CARI TRIGGER dari bot Sierra di panel Search Discord Web lalu kirim ke popup review di 426800 (prioritas pesan terbaru).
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
  // BAGIAN 1: SISI 426800 (Popup Review 3 Kotak: Valid, Sudah Ada, Tidak Valid)
  // =========================================================================
  if (location.hostname !== 'discord.com') {
    const lsGet = (k, d) => {
      try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; }
      catch (e) { return d; }
    };
    const lsSet = (k, v) => {
      try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {}
    };

    // Baca kamus dasar dari IndexedDB (wh_dict -> d -> 'dict') agar deteksi "Sudah Ada" akurat
    function getExistingWordSet() {
      return new Promise((resolve) => {
        const set = new Set(lsGet('wh_custom_v1', []));
        const ov = lsGet('wh_baseov_v1', { rm: [], add: [] });
        const rmSet = new Set(Array.isArray(ov.rm) ? ov.rm : []);
        if (Array.isArray(ov.add)) ov.add.forEach((w) => set.add(w));
        try {
          const req = indexedDB.open('wh_dict', 1);
          req.onerror = () => resolve(set);
          req.onsuccess = () => {
            try {
              const db = req.result;
              if (!db.objectStoreNames.contains('d')) { db.close(); return resolve(set); }
              const getReq = db.transaction('d', 'readonly').objectStore('d').get('dict');
              getReq.onerror = () => { db.close(); resolve(set); };
              getReq.onsuccess = () => {
                const res = getReq.result;
                if (res && Array.isArray(res.words)) {
                  for (const w of res.words) {
                    if (!rmSet.has(w)) set.add(w);
                  }
                }
                db.close();
                resolve(set);
              };
            } catch (e) { resolve(set); }
          };
        } catch (e) { resolve(set); }
      });
    }

    function showRefreshBanner(summary) {
      let el = document.getElementById('wh-tm-banner');
      if (!el) {
        el = document.createElement('div');
        el.id = 'wh-tm-banner';
        el.style.cssText = [
          'position:fixed', 'right:16px', 'bottom:16px', 'z-index:99999',
          'display:flex', 'align-items:center', 'gap:10px', 'padding:10px 14px',
          'background:#181b22', 'color:#f2f3f5', 'border:1px solid #23a55a',
          'border-radius:10px', 'box-shadow:0 8px 24px rgba(0,0,0,.5)',
          'font:12px/1.4 Inter,system-ui,sans-serif', 'max-width:420px'
        ].join(';');
        document.body.appendChild(el);
      }
      el.innerHTML = `
        <div style="flex:1"><b style="color:#3dffb0">426800 · Sinkron Discord</b><br><span>${summary}</span></div>
        <button id="wh-tm-reload" style="background:#23a55a;color:#fff;border:none;border-radius:6px;padding:6px 12px;cursor:pointer;font-weight:600;font-size:11px;white-space:nowrap">Refresh</button>
        <button id="wh-tm-close" style="background:none;border:none;color:#9ca3af;cursor:pointer;font-size:14px;padding:0 2px">✕</button>
      `;
      document.getElementById('wh-tm-reload').onclick = () => location.reload();
      document.getElementById('wh-tm-close').onclick = () => el.remove();
    }

    async function openReviewModal(p) {
      if (!p || !p.ts) return;
      const lastTs = Number(GM_getValue(APPLIED_KEY, 0)) || 0;
      if (p.ts <= lastTs) return;

      const existing = await getExistingWordSet();
      const rawValid = Array.isArray(p.wordsValid) ? p.wordsValid.map(clean).filter((w) => w.length >= 2) : [];
      const rawInvalid = Array.isArray(p.wordsInvalid) ? p.wordsInvalid.map(clean).filter((w) => w.length >= 2) : [];
      const trapsValid = Array.isArray(p.trapsValid) ? p.trapsValid.map(clean).filter(Boolean) : [];
      const trapsInvalid = Array.isArray(p.trapsInvalid) ? p.trapsInvalid.map(clean).filter(Boolean) : [];

      const validBaru = rawValid.filter((w) => !existing.has(w));
      const sudahAda = rawValid.filter((w) => existing.has(w));
      const invalidAda = rawInvalid.filter((w) => existing.has(w));

      // State pilihan user
      const selValid = new Set(validBaru);
      const selInvalid = new Set(invalidAda); // default hanya centang kata invalid yang memang ada di kamus
      const selTrapsV = new Set(trapsValid);
      const selTrapsI = new Set(trapsInvalid);

      const old = document.getElementById('wh-tm-modal');
      if (old) old.remove();

      const overlay = document.createElement('div');
      overlay.id = 'wh-tm-modal';
      overlay.style.cssText = [
        'position:fixed', 'inset:0', 'background:rgba(0,0,0,.78)', 'z-index:99999',
        'display:flex', 'align-items:center', 'justify-content:center', 'padding:16px',
        'font:13px/1.45 Inter,system-ui,sans-serif', 'color:#f2f3f5'
      ].join(';');

      const card = document.createElement('div');
      card.style.cssText = [
        'background:var(--card,#14171d)', 'border:1px solid var(--line,#272c38)',
        'border-radius:14px', 'max-width:560px', 'width:100%', 'max-height:90vh',
        'display:flex', 'flex-direction:column', 'gap:12px', 'padding:16px',
        'box-shadow:0 16px 48px rgba(0,0,0,.6)'
      ].join(';');

      const chipBoxStyle = 'display:flex;flex-wrap:wrap;gap:6px;max-height:130px;overflow-y:auto;padding:10px;border-radius:10px;background:var(--bg,#0d1015);border:1px solid var(--line,#272c38)';

      card.innerHTML = `
        <div style="display:flex;align-items:center;gap:8px">
          <b style="font-size:15px;flex:1">Hasil cek bot (Discord)</b>
          <button id="wh-tm-x" style="background:var(--bg,#0d1015);color:#b5bac1;border:1px solid var(--line,#272c38);border-radius:8px;width:30px;height:30px;cursor:pointer;font-size:14px">✕</button>
        </div>

        <div style="display:flex;flex-wrap:wrap;gap:6px;font-size:11px;font-weight:700">
          <span style="padding:3px 9px;border-radius:99px;background:rgba(35,165,90,.16);color:#3dffb0;border:1px solid rgba(61,255,176,.35)">${validBaru.length} VALID BARU</span>
          <span style="padding:3px 9px;border-radius:99px;background:rgba(148,163,184,.12);color:#9ca3af;border:1px solid rgba(148,163,184,.25)">${sudahAda.length} SUDAH ADA</span>
          <span style="padding:3px 9px;border-radius:99px;background:rgba(242,63,67,.14);color:#ff6b7a;border:1px solid rgba(242,63,67,.35)">${rawInvalid.length} TIDAK VALID</span>
          ${(trapsValid.length || trapsInvalid.length) ? `<span style="padding:3px 9px;border-radius:99px;background:rgba(88,101,242,.18);color:#9aa5ff;border:1px solid rgba(88,101,242,.4)">TRAP: +${trapsValid.length} / -${trapsInvalid.length}</span>` : ''}
        </div>

        <div style="overflow-y:auto;display:flex;flex-direction:column;gap:10px;min-height:0">
          <!-- Kotak 1: Valid Baru -->
          <div style="display:flex;flex-direction:column;gap:6px">
            <div style="display:flex;align-items:center;justify-content:space-between;font-size:12px">
              <b style="color:#3dffb0">Valid (${validBaru.length})</b>
              <span style="display:flex;gap:6px">
                <button id="wh-tm-vall" style="background:none;border:1px solid var(--line,#272c38);color:#d1d5db;border-radius:6px;padding:2px 8px;cursor:pointer;font-size:11px">Pilih semua</button>
                <button id="wh-tm-vclr" style="background:none;border:1px solid var(--line,#272c38);color:#9ca3af;border-radius:6px;padding:2px 8px;cursor:pointer;font-size:11px">Kosongkan</button>
              </span>
            </div>
            <div id="wh-tm-box-valid" style="${chipBoxStyle}"></div>
          </div>

          <!-- Kotak 2: Sudah Ada -->
          <div style="display:flex;flex-direction:column;gap:6px">
            <b style="font-size:12px;color:#9ca3af">Sudah Ada (${sudahAda.length})</b>
            <div id="wh-tm-box-exist" style="${chipBoxStyle};max-height:90px"></div>
          </div>

          <!-- Kotak 3: Tidak Valid -->
          <div style="display:flex;flex-direction:column;gap:6px">
            <div style="display:flex;align-items:center;justify-content:space-between;font-size:12px">
              <b style="color:#ff6b7a">Tidak Valid (${rawInvalid.length}) <span style="font-weight:400;color:#9ca3af;font-size:11px">· klik kata untuk hapus dari kamus</span></b>
            </div>
            <div id="wh-tm-box-invalid" style="${chipBoxStyle};max-height:95px"></div>
          </div>

          <!-- Bagian Trap (hanya tampil jika ada data CEK TRAP) -->
          ${(trapsValid.length || trapsInvalid.length) ? `
          <div style="display:flex;flex-direction:column;gap:6px;border-top:1px solid var(--line,#272c38);padding-top:10px">
            <b style="font-size:12px;color:#9aa5ff">Hasil Cek Trap (Valid: ${trapsValid.length} · Blacklist: ${trapsInvalid.length})</b>
            <div id="wh-tm-box-traps" style="${chipBoxStyle};max-height:95px"></div>
          </div>` : ''}
        </div>

        <div style="display:flex;align-items:center;gap:8px;border-top:1px solid var(--line,#272c38);padding-top:10px">
          <button id="wh-tm-cancel" style="background:var(--bg,#0d1015);color:#d1d5db;border:1px solid var(--line,#272c38);border-radius:8px;padding:8px 14px;cursor:pointer;font-size:12px">Batal</button>
          <button id="wh-tm-apply" style="margin-left:auto;background:rgba(35,165,90,.16);color:#3dffb0;border:1px solid #23a55a;border-radius:8px;padding:8px 16px;cursor:pointer;font-weight:700;font-size:12px">Terapkan</button>
        </div>
      `;

      overlay.appendChild(card);
      document.body.appendChild(overlay);

      function renderChips() {
        const bv = document.getElementById('wh-tm-box-valid');
        bv.innerHTML = validBaru.length
          ? validBaru.map((w) => {
              const on = selValid.has(w);
              return `<button data-w="${w}" class="wh-c-v" style="padding:3px 9px;border-radius:7px;font-size:12px;font-weight:600;cursor:pointer;border:1px solid ${on ? '#23a55a' : '#272c38'};background:${on ? 'rgba(35,165,90,.18)' : 'transparent'};color:${on ? '#3dffb0' : '#6b7280'}">${w}</button>`;
            }).join('')
          : '<span style="color:#6b7280;font-size:12px">Tidak ada kata valid baru.</span>';

        const be = document.getElementById('wh-tm-box-exist');
        be.innerHTML = sudahAda.length
          ? sudahAda.map((w) => `<span style="padding:3px 8px;border-radius:7px;font-size:12px;background:rgba(148,163,184,.08);color:#9ca3af;border:1px solid rgba(148,163,184,.18)">${w}</span>`).join('')
          : '<span style="color:#6b7280;font-size:12px">Kosong.</span>';

        const bi = document.getElementById('wh-tm-box-invalid');
        bi.innerHTML = rawInvalid.length
          ? rawInvalid.map((w) => {
              const on = selInvalid.has(w);
              return `<button data-w="${w}" class="wh-c-i" style="padding:3px 9px;border-radius:7px;font-size:12px;font-weight:600;cursor:pointer;border:1px solid ${on ? '#f23f43' : '#272c38'};background:${on ? 'rgba(242,63,67,.18)' : 'transparent'};color:${on ? '#ff6b7a' : '#6b7280'}">${w}</button>`;
            }).join('')
          : '<span style="color:#6b7280;font-size:12px">Kosong.</span>';

        const bt = document.getElementById('wh-tm-box-traps');
        if (bt) {
          const tvHtml = trapsValid.map((t) => {
            const on = selTrapsV.has(t);
            return `<button data-t="${t}" class="wh-c-tv" style="padding:3px 9px;border-radius:7px;font-size:12px;font-weight:600;cursor:pointer;border:1px solid ${on ? '#23a55a' : '#272c38'};background:${on ? 'rgba(35,165,90,.18)' : 'transparent'};color:${on ? '#3dffb0' : '#6b7280'}">+ ${t}</button>`;
          }).join('');
          const tiHtml = trapsInvalid.map((t) => {
            const on = selTrapsI.has(t);
            return `<button data-t="${t}" class="wh-c-ti" style="padding:3px 9px;border-radius:7px;font-size:12px;font-weight:600;cursor:pointer;border:1px solid ${on ? '#f23f43' : '#272c38'};background:${on ? 'rgba(242,63,67,.18)' : 'transparent'};color:${on ? '#ff6b7a' : '#6b7280'}">✕ ${t}</button>`;
          }).join('');
          bt.innerHTML = tvHtml + tiHtml;
        }

        const totalAct = selValid.size + selInvalid.size + selTrapsV.size + selTrapsI.size;
        const btn = document.getElementById('wh-tm-apply');
        btn.textContent = totalAct ? `Terapkan (${totalAct})` : 'Tutup';

        bv.querySelectorAll('.wh-c-v').forEach((b) => {
          b.onclick = () => { const w = b.dataset.w; selValid.has(w) ? selValid.delete(w) : selValid.add(w); renderChips(); };
        });
        bi.querySelectorAll('.wh-c-i').forEach((b) => {
          b.onclick = () => { const w = b.dataset.w; selInvalid.has(w) ? selInvalid.delete(w) : selInvalid.add(w); renderChips(); };
        });
        if (bt) {
          bt.querySelectorAll('.wh-c-tv').forEach((b) => {
            b.onclick = () => { const t = b.dataset.t; selTrapsV.has(t) ? selTrapsV.delete(t) : selTrapsV.add(t); renderChips(); };
          });
          bt.querySelectorAll('.wh-c-ti').forEach((b) => {
            b.onclick = () => { const t = b.dataset.t; selTrapsI.has(t) ? selTrapsI.delete(t) : selTrapsI.add(t); renderChips(); };
          });
        }
      }

      renderChips();

      document.getElementById('wh-tm-vall').onclick = () => { validBaru.forEach((w) => selValid.add(w)); renderChips(); };
      document.getElementById('wh-tm-vclr').onclick = () => { selValid.clear(); renderChips(); };
      const closeModal = () => { GM_setValue(APPLIED_KEY, p.ts); overlay.remove(); };
      document.getElementById('wh-tm-x').onclick = closeModal;
      document.getElementById('wh-tm-cancel').onclick = closeModal;
      overlay.onclick = (e) => { if (e.target === overlay) closeModal(); };

      document.getElementById('wh-tm-apply').onclick = () => {
        let addedW = 0, removedW = 0, addedT = 0, removedT = 0;

        if (selValid.size || selInvalid.size) {
          const customSet = new Set(lsGet('wh_custom_v1', []));
          const ov = lsGet('wh_baseov_v1', { rm: [], add: [] });
          const rmSet = new Set(Array.isArray(ov.rm) ? ov.rm : []);
          const addSet = new Set(Array.isArray(ov.add) ? ov.add : []);

          selValid.forEach((w) => {
            rmSet.delete(w);
            if (!customSet.has(w)) { customSet.add(w); addedW++; }
          });
          selInvalid.forEach((w) => {
            customSet.delete(w);
            addSet.delete(w);
            if (!rmSet.has(w)) { rmSet.add(w); removedW++; }
          });

          lsSet('wh_custom_v1', [...customSet].sort());
          lsSet('wh_baseov_v1', { rm: [...rmSet].sort(), add: [...addSet].sort() });
        }

        if (selTrapsV.size || selTrapsI.size) {
          const validSet = new Set(lsGet('wh_valid_v1', []));
          const blSet = new Set(lsGet('wh_bl_v1', []));

          selTrapsV.forEach((t) => {
            blSet.delete(t);
            if (!validSet.has(t)) { validSet.add(t); addedT++; }
          });
          selTrapsI.forEach((t) => {
            validSet.delete(t);
            if (!blSet.has(t)) { blSet.add(t); removedT++; }
          });

          lsSet('wh_valid_v1', [...validSet]);
          lsSet('wh_bl_v1', [...blSet]);

          if (selTrapsI.size) {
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
                    g.suffixes = g.suffixes.filter((s) => !selTrapsI.has(clean(s)));
                    if (g.suffixes.length !== before) changedPre = true;
                  });
                });
              });
              if (changedPre) lsSet('wh_presets_v3', pre);
            }
          }
        }

        GM_setValue(APPLIED_KEY, p.ts);
        overlay.remove();

        const parts = [];
        if (addedW) parts.push(`+${addedW} kata`);
        if (removedW) parts.push(`-${removedW} kata`);
        if (addedT) parts.push(`+${addedT} trap valid`);
        if (removedT) parts.push(`-${removedT} trap invalid`);
        if (parts.length) {
          showRefreshBanner(`${parts.join(', ')}. Klik Refresh untuk memperbarui tampilan.`);
        }
      };
    }

    const pending = GM_getValue(PAYLOAD_KEY, null);
    if (pending) openReviewModal(pending);

    if (typeof GM_addValueChangeListener === 'function') {
      GM_addValueChangeListener(PAYLOAD_KEY, (_name, _oldVal, newVal) => {
        if (newVal) openReviewModal(newVal);
      });
    }
    return;
  }

  // =========================================================================
  // BAGIAN 2: SISI DISCORD WEB (Hanya memindai panel Search, paginasi manual)
  // =========================================================================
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
      showToast('Terkirim! Cek popup di tab 426800.');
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
