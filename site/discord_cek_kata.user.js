// ==UserScript==
// @name         426800 - Discord Search Sync
// @namespace    https://426800.vercel.app
// @version      2.6.0
// @description  Kumpulkan hasil CEK KATA, CEK TRAP, CARI SOLVE, dan CARI TRIGGER dari panel Search Discord Web lalu kirim ke 426800.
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

  const PAYLOAD_KEY = 'wh_discord_payload_v3';
  const APPLIED_KEY = 'wh_discord_applied_ts_v3';
  const clean = (s) => String(s || '').toLowerCase().replace(/[^a-z]/g, '');

  // =========================================================================
  // BAGIAN 1: SISI 426800
  // =========================================================================
  if (location.hostname !== 'discord.com') {
    const lsGet = (k, d) => {
      try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; }
      catch (e) { return d; }
    };
    const lsSet = (k, v) => {
      try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {}
    };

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
          'background:var(--card,#14171d)', 'color:var(--text,#f2f3f5)',
          'border:1px solid var(--ok,#22c55e)', 'border-radius:5px',
          'box-shadow:0 8px 24px rgba(0,0,0,.5)', 'font-size:12px', 'max-width:400px'
        ].join(';');
        document.body.appendChild(el);
      }
      el.innerHTML = `
        <div style="flex:1"><b>Sinkron Discord</b><div style="color:var(--mute,#9ca3af);margin-top:2px">${summary}</div></div>
        <button id="wh-tm-reload" style="border-color:var(--ok,#22c55e);color:var(--ok,#22c55e)">Refresh</button>
        <button id="wh-tm-close" class="sm sq" title="Tutup"><span class="ms">close</span></button>
      `;
      document.getElementById('wh-tm-reload').onclick = () => location.reload();
      document.getElementById('wh-tm-close').onclick = () => el.remove();
    }

    async function openReviewModal(p) {
      if (!p || !p.ts) return;
      const lastTs = Number(GM_getValue(APPLIED_KEY, 0)) || 0;
      if (p.ts <= lastTs) return;

      const candidates = lsGet('wh_discord_candidates_v1', {}) || {};
      const emptyInbox = { words: {}, traps: Object.fromEntries(Object.entries(candidates)
        .filter(([t, item]) => /^[a-z]{1,7}$/.test(t) && item.ts)
        .map(([t, item]) => [t, { ts: item.ts }])) };
      const saveInbox = inbox => {
        lsSet('wh_discord_inbox_v1', inbox);
        window.dispatchEvent(new Event('wh-discord-inbox'));
      };
      const observations = [...(p.candidates || []), ...(p.traps || [])];
      for (const item of observations) {
        const t = clean(item.t || '');
        if (!/^[a-z]{1,7}$/.test(t)) continue;
        const old = candidates[t] || {};
        const next = { ...old, ts: Math.max(Number(item.ts) || 0, old.ts || 0) };
        for (const key of ['sol', 'trig']) {
          const ts = Number(item[key + 'At'] ?? item.ts) || 0;
          if (Number.isSafeInteger(item[key]) && item[key] >= 0 && ts >= (old[key + 'At'] || 0)) {
            next[key] = item[key]; next[key + 'At'] = ts;
          }
        }
        candidates[t] = next;
      }
      if (observations.length) {
        if (!lsGet('wh_discord_inbox_v1', null)) saveInbox(emptyInbox);
        lsSet('wh_discord_candidates_v1', candidates);
        window.dispatchEvent(new Event('wh-discord-stats'));
      }
      const timeOfWord = word => Number(p.wordTimes?.[word]) || 0;
      const changes = () => lsGet('wh_entry_changes_v1', {}) || {};
      const isCurrent = (record, time) => !record || time >= record.ts;
      const mark = (data, key, action, sourceTs) => {
        const ts = Number(sourceTs) || 0;
        data[key] = { action, ts, history: { ...data[key]?.history, [action]: ts } };
      };
      const before = changes();
      const existing = await getExistingWordSet();
      const rawValid = Array.isArray(p.wordsValid) ? p.wordsValid.map(clean).filter((w) => w.length >= 2 && isCurrent(before['word:' + w], timeOfWord(w))) : [];
      const rawInvalid = Array.isArray(p.wordsInvalid) ? p.wordsInvalid.map(clean).filter((w) => w.length >= 2 && isCurrent(before['word:' + w], timeOfWord(w))) : [];
      const traps = Array.isArray(p.traps) ? p.traps.filter(item => /^[a-z]{1,7}$/.test(item.t) && isCurrent(before['trap:' + item.t], Number(item.ts) || 0)) : [];

      const validBaru = rawValid.filter((w) => !existing.has(w));
      const sudahAda = rawValid.filter((w) => existing.has(w));
      const invalidAda = rawInvalid.filter((w) => existing.has(w));

      const selValid = new Set(validBaru);
      const selInvalid = new Set(invalidAda);
      const trapsValid = traps.filter((t) => t.ok);
      const trapsInvalid = traps.filter((t) => !t.ok);
      const selTrapsValid = new Set(trapsValid.map((t) => t.t));

      const hasWords = rawValid.length > 0 || rawInvalid.length > 0;
      const hasTraps = traps.length > 0;
      if (!hasWords && !hasTraps && !p.candidates?.length) { GM_setValue(APPLIED_KEY, p.ts); return; }
      let activeTab = hasTraps && !hasWords ? 'trap' : 'kata';
      const trapFilter = { lengths: new Set(), limits: {} };
      const metrics = [['sol', 'Solve'], ['trig', 'Trigger'], ['ratio', 'Rasio']];
      const trapVisible = item => {
        if (trapFilter.lengths.size && !trapFilter.lengths.has(item.t.length)) return false;
        const values = { sol: item.sol, trig: item.trig, ratio: item.sol > 0 ? item.trig / item.sol : item.sol === 0 ? Infinity : null };
        return metrics.every(([key]) => ['Min', 'Max'].every(edge => {
          const limit = trapFilter.limits[key + edge];
          return limit == null || (values[key] != null && (edge === 'Min' ? values[key] >= limit : values[key] <= limit));
        }));
      };

      const preData = lsGet('wh_presets_v3', null);
      let selMode = lsGet('wh_gm', 'brutal') === 'normal' ? 'normal' : 'brutal';
      let selPreIdx = 0;
      let selGrpIdx = 0;
      let sortCol = 'ratio'; // 't' | 'trig' | 'sol' | 'ratio'
      let sortDir = -1;      // -1 = desc, 1 = asc

      const calcRatio = (trig, sol) => {
        if (trig == null || sol == null) return -1;
        if (sol === 0) return trig > 0 ? Infinity : 0;
        return trig / sol;
      };
      const fmtRatio = (r) => {
        if (r < 0) return '-';
        if (!Number.isFinite(r)) return '∞';
        return r >= 10 ? r.toFixed(1) : r.toFixed(2);
      };

      const old = document.getElementById('wh-tm-modal');
      if (old) old.remove();

      const overlay = document.createElement('div');
      overlay.id = 'wh-tm-modal';
      overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.75);z-index:25;display:flex;align-items:center;justify-content:center;padding:16px';

      const card = document.createElement('div');
      card.style.cssText = [
        'background:var(--card,#14171d)', 'border:1px solid var(--line,#272c38)',
        'border-radius:5px', 'max-width:600px', 'width:100%', 'max-height:90vh',
        'display:flex', 'flex-direction:column', 'gap:12px', 'padding:16px'
      ].join(';');

      const boxCss = 'display:flex;flex-wrap:wrap;gap:6px;max-height:125px;overflow-y:auto;padding:10px;border-radius:5px;background:var(--bg,#0d1015);border:1px solid var(--line,#272c38)';

      card.innerHTML = `
        <div style="display:flex;align-items:center;gap:8px">
          <b style="font-size:15px;flex:1">Hasil Cek Bot</b>
          <button id="wh-tm-x" class="sm sq" title="Tutup"><span class="ms">close</span></button>
        </div>

        ${hasWords && hasTraps ? `
        <div class="seg" style="display:flex">
          <button id="wh-tab-kata" class="dbt" style="flex:1">Kata (${rawValid.length + rawInvalid.length})</button>
          <button id="wh-tab-trap" class="dbt" style="flex:1">Trap (${traps.length})</button>
        </div>` : ''}

        <div id="wh-pane-kata" style="display:none;flex-direction:column;gap:16px;margin-top:6px;overflow-y:auto;min-height:0">
          <div style="display:flex;flex-direction:column;gap:6px">
            <div style="display:flex;align-items:center;justify-content:space-between;font-size:12px">
              <b style="color:var(--ok,#22c55e)">Valid (${validBaru.length})</b>
              <span style="display:flex;gap:6px">
                <button id="wh-tm-vall" class="sm" style="width:auto;padding:0 8px;height:24px;font-size:11px">Pilih Semua</button>
                <button id="wh-tm-vclr" class="sm" style="width:auto;padding:0 8px;height:24px;font-size:11px">Kosongkan</button>
              </span>
            </div>
            <div id="wh-tm-box-valid" style="${boxCss}"></div>
          </div>

          <div style="display:flex;flex-direction:column;gap:6px">
            <b style="font-size:12px;color:var(--mute,#9ca3af)">Sudah Ada (${sudahAda.length})</b>
            <div id="wh-tm-box-exist" style="${boxCss};max-height:86px"></div>
          </div>

          <div style="display:flex;flex-direction:column;gap:6px">
            <b style="font-size:12px;color:#ff5f7e">Tidak Valid (${rawInvalid.length})</b>
            <div id="wh-tm-box-invalid" style="${boxCss};max-height:92px"></div>
          </div>
        </div>

        <div id="wh-pane-trap" style="display:none;flex-direction:column;gap:12px;margin-top:4px;overflow-y:auto;min-height:0">
          <details class="oodfilters"><summary>Filter Trap</summary>
            <div class="oodfilterlen">${[1,2,3,4,5,6,7].map(len => `<label><input type="checkbox" data-wh-length="${len}">${len}</label>`).join('')}</div>
            <div class="oodfilterlimits">${metrics.map(([key,label]) => `<div><span>${label}</span><div class="rng"><label><input type="number" min="0" step="any" placeholder="Min" data-wh-limit="${key}Min" aria-label="Minimum ${label}"></label><label><input type="number" min="0" step="any" placeholder="Maks" data-wh-limit="${key}Max" aria-label="Maksimum ${label}"></label></div></div>`).join('')}</div>
          </details>
          ${trapsValid.length ? `
          <div style="display:flex;flex-direction:column;gap:6px">
            <b style="font-size:12px;color:var(--ok,#22c55e)">Valid (${trapsValid.length})</b>
            <div style="overflow-y:auto;max-height:26vh;border:1px solid var(--line,#272c38);border-radius:5px;background:var(--bg,#0d1015)">
              <table class="bltab" style="width:100%;border-collapse:collapse;font-size:12px">
                <thead>
                  <tr>
                    <th style="width:32px;text-align:center"><input type="checkbox" id="wh-tr-all" checked></th>
                    <th class="wh-th-s" data-col="t" style="text-align:left;cursor:pointer">Trap</th>
                    <th class="n wh-th-s" data-col="trig" style="text-align:right;cursor:pointer">Trigger</th>
                    <th class="n wh-th-s" data-col="sol" style="text-align:right;cursor:pointer">Solve</th>
                    <th class="n wh-th-s" data-col="ratio" style="text-align:right;cursor:pointer">Rasio</th>
                  </tr>
                </thead>
                <tbody id="wh-tr-body-v"></tbody>
              </table>
            </div>
            <div id="wh-tr-preset-bar" style="display:flex;flex-direction:column;gap:8px;padding:10px;border-radius:5px;background:var(--bg,#0d1015);border:1px solid var(--line,#272c38)">
              <div class="trapsel">
                <label>Mode
                  <select id="wh-pr-mode" class="num gcol">
                    <option value="normal" data-c="#ffcc44">Normal</option>
                    <option value="brutal" data-c="#ff5f7e">Brutal &amp; Ranked</option>
                  </select>
                </label>
                <label>Preset
                  <select id="wh-pr-pre" class="num"></select>
                </label>
              </div>
              <div style="display:flex;gap:8px;align-items:flex-end">
                <label class="status" style="display:flex;flex-direction:column;gap:6px;align-items:stretch;flex:1;min-width:0">Ke Grup
                  <select id="wh-pr-grp" class="num gcol" style="width:100%;min-width:0;padding:6px 8px"></select>
                </label>
                <button id="wh-pr-add" style="border-color:var(--ok,#22c55e);color:var(--ok,#22c55e);height:34px;white-space:nowrap">Tambah Ke Preset</button>
              </div>
            </div>
          </div>` : ''}

          ${trapsInvalid.length ? `
          <div style="display:flex;flex-direction:column;gap:6px">
            <b style="font-size:12px;color:#ff5f7e">Invalid (${trapsInvalid.length})</b>
            <div style="overflow-y:auto;max-height:22vh;border:1px solid var(--line,#272c38);border-radius:5px;background:var(--bg,#0d1015)">
              <table class="bltab" style="width:100%;border-collapse:collapse;font-size:12px">
                <thead>
                  <tr>
                    <th style="text-align:left">Trap</th>
                    <th class="n" style="text-align:right">Trigger</th>
                    <th class="n" style="text-align:right">Solve</th>
                    <th class="n" style="text-align:right">Rasio</th>
                  </tr>
                </thead>
                <tbody id="wh-tr-body-i"></tbody>
              </table>
            </div>
          </div>` : ''}
        </div>

        <div class="row" style="gap:8px;border-top:1px solid var(--line,#272c38);padding-top:10px">
          <button id="wh-tm-cancel">Batal</button>
          <button id="wh-tm-inbox">Simpan ke Inbox</button>
          <button id="wh-tm-apply" style="margin-left:auto;border-color:var(--ok,#22c55e);color:var(--ok,#22c55e)">Simpan</button>
        </div>
      `;

      overlay.appendChild(card);
      document.body.appendChild(overlay);

      function syncTabs() {
        const pk = document.getElementById('wh-pane-kata');
        const pt = document.getElementById('wh-pane-trap');
        pk.style.display = activeTab === 'kata' ? 'flex' : 'none';
        pt.style.display = activeTab === 'trap' ? 'flex' : 'none';
        const tk = document.getElementById('wh-tab-kata');
        const tt = document.getElementById('wh-tab-trap');
        if (tk) tk.classList.toggle('active', activeTab === 'kata');
        if (tt) tt.classList.toggle('active', activeTab === 'trap');
      }

      if (document.getElementById('wh-tab-kata')) {
        document.getElementById('wh-tab-kata').onclick = () => { activeTab = 'kata'; syncTabs(); };
        document.getElementById('wh-tab-trap').onclick = () => { activeTab = 'trap'; syncTabs(); };
      }

      function getActiveGroups() {
        if (!preData || !preData[selMode] || !Array.isArray(preData[selMode].list)) return [];
        const pr = preData[selMode].list[selPreIdx];
        return (pr && Array.isArray(pr.groups)) ? pr.groups : [];
      }

      function findTrapInActivePreset(t) {
        const groups = getActiveGroups();
        for (let i = 0; i < groups.length; i++) {
          const g = groups[i];
          if (Array.isArray(g.suffixes) && g.suffixes.some((s) => clean(s) === t)) {
            return { idx: i + 1, name: g.name || ('Grup ' + (i + 1)), color: g.color || '#69a8ff' };
          }
        }
        return null;
      }

      function syncSelectColor(sel) {
        if (!sel) return;
        const opt = sel.options[sel.selectedIndex];
        const c = opt && opt.getAttribute('data-c');
        if (c) sel.style.color = c;
      }

      function renderPresetSelectors() {
        const modeEl = document.getElementById('wh-pr-mode');
        const preEl = document.getElementById('wh-pr-pre');
        const grpEl = document.getElementById('wh-pr-grp');
        const bar = document.getElementById('wh-tr-preset-bar');
        if (!bar) return;
        if (!preData || !preData[selMode] || !Array.isArray(preData[selMode].list)) {
          bar.style.display = 'none';
          return;
        }
        modeEl.value = selMode;
        syncSelectColor(modeEl);

        const list = preData[selMode].list;
        if (selPreIdx >= list.length) selPreIdx = 0;
        preEl.innerHTML = list.map((pr, i) => `<option value="${i}">${pr.name || ('Preset ' + (i + 1))}</option>`).join('');
        preEl.value = String(selPreIdx);

        const groups = getActiveGroups();
        if (selGrpIdx >= groups.length) selGrpIdx = 0;
        grpEl.innerHTML = groups.length
          ? groups.map((g, i) => `<option value="${i}" data-c="${g.color || '#69a8ff'}">#${i + 1} ${g.name || ('Grup ' + (i + 1))} (${(g.suffixes || []).length})</option>`).join('')
          : '<option value="-1">(Belum ada grup)</option>';
        if (groups.length) grpEl.value = String(selGrpIdx);
        syncSelectColor(grpEl);
      }

      if (document.getElementById('wh-pr-mode')) {
        document.getElementById('wh-pr-mode').onchange = (e) => {
          selMode = e.target.value; selPreIdx = 0; selGrpIdx = 0;
          renderPresetSelectors();
          resetValidSelectionForPreset();
          renderTraps();
        };
        document.getElementById('wh-pr-pre').onchange = (e) => {
          selPreIdx = +e.target.value || 0; selGrpIdx = 0;
          renderPresetSelectors();
          resetValidSelectionForPreset();
          renderTraps();
        };
        document.getElementById('wh-pr-grp').onchange = (e) => {
          selGrpIdx = +e.target.value || 0;
          syncSelectColor(e.target);
        };
      }

      function resetValidSelectionForPreset() {
        selTrapsValid.clear();
        trapsValid.forEach((item) => {
          if (!findTrapInActivePreset(item.t)) selTrapsValid.add(item.t);
        });
      }

      function renderWords() {
        const bv = document.getElementById('wh-tm-box-valid');
        bv.innerHTML = validBaru.length
          ? validBaru.map((w) => {
              const on = selValid.has(w);
              return `<button data-w="${w}" class="wh-c-v" style="padding:3px 9px;border-radius:4px;font-size:12px;font-weight:500;cursor:pointer;border:1px solid ${on ? 'var(--ok,#22c55e)' : 'var(--line,#272c38)'};background:${on ? 'rgba(34,197,94,.14)' : 'transparent'};color:${on ? 'var(--ok,#22c55e)' : 'var(--mute,#6b7280)'}">${w}</button>`;
            }).join('')
          : '<span style="color:var(--mute,#6b7280);font-size:12px">Kosong</span>';

        const be = document.getElementById('wh-tm-box-exist');
        be.innerHTML = sudahAda.length
          ? sudahAda.map((w) => `<span style="padding:3px 8px;border-radius:4px;font-size:12px;color:var(--mute,#9ca3af);border:1px solid var(--line,#272c38)">${w}</span>`).join('')
          : '<span style="color:var(--mute,#6b7280);font-size:12px">Kosong</span>';

        const bi = document.getElementById('wh-tm-box-invalid');
        bi.innerHTML = rawInvalid.length
          ? rawInvalid.map((w) => {
              const on = selInvalid.has(w);
              return `<button data-w="${w}" class="wh-c-i" style="padding:3px 9px;border-radius:4px;font-size:12px;font-weight:500;cursor:pointer;border:1px solid ${on ? '#ff5f7e' : 'var(--line,#272c38)'};background:${on ? 'rgba(255,95,126,.14)' : 'transparent'};color:${on ? '#ff5f7e' : 'var(--mute,#6b7280)'}">${w}</button>`;
            }).join('')
          : '<span style="color:var(--mute,#6b7280);font-size:12px">Kosong</span>';

        bv.querySelectorAll('.wh-c-v').forEach((b) => {
          b.onclick = () => { const w = b.dataset.w; selValid.has(w) ? selValid.delete(w) : selValid.add(w); renderWords(); };
        });
        bi.querySelectorAll('.wh-c-i').forEach((b) => {
          b.onclick = () => { const w = b.dataset.w; selInvalid.has(w) ? selInvalid.delete(w) : selInvalid.add(w); renderWords(); };
        });
      }

      function cmpTrap(a, b) {
        if (sortCol === 't') return sortDir * a.t.localeCompare(b.t);
        const av = sortCol === 'trig' ? (a.trig ?? -1) : sortCol === 'sol' ? (a.sol ?? -1) : a.ratio;
        const bv = sortCol === 'trig' ? (b.trig ?? -1) : sortCol === 'sol' ? (b.sol ?? -1) : b.ratio;
        if (av !== bv) return sortDir * (av - bv);
        return a.t.localeCompare(b.t);
      }

      function renderTraps() {
        const LABELS = { t: 'Trap', trig: 'Trigger', sol: 'Solve', ratio: 'Rasio' };
        overlay.querySelectorAll('.wh-th-s').forEach((th) => {
          const c = th.dataset.col;
          const arrow = c === sortCol ? (sortDir > 0 ? ' ↑' : ' ↓') : '';
          th.textContent = LABELS[c] + arrow;
          th.onclick = () => {
            if (sortCol === c) sortDir = -sortDir;
            else { sortCol = c; sortDir = c === 't' || c === 'sol' ? 1 : -1; }
            renderTraps();
          };
        });

        const tbv = document.getElementById('wh-tr-body-v');
        if (tbv) {
          // Prioritaskan trap yang belum ada di preset di atas, lalu urutkan sesuai kolom aktif
          const sortedValid = trapsValid.filter(trapVisible).map((item) => ({
            ...item,
            ratio: calcRatio(item.trig, item.sol),
            inGrp: findTrapInActivePreset(item.t)
          })).sort((a, b) => (a.inGrp ? 1 : 0) - (b.inGrp ? 1 : 0) || cmpTrap(a, b));

          tbv.innerHTML = sortedValid.map((item) => {
            const checked = selTrapsValid.has(item.t) ? 'checked' : '';
            const pill = item.inGrp
              ? `<span style="margin-left:6px;padding:1px 6px;border-radius:4px;font-size:10px;font-weight:500;border:1px solid ${item.inGrp.color};color:${item.inGrp.color};white-space:nowrap">#${item.inGrp.idx} ${item.inGrp.name}</span>`
              : '';
            return `
              <tr>
                <td style="text-align:center"><input type="checkbox" class="wh-tr-chk" data-t="${item.t}" ${checked}></td>
                <td style="font-weight:500">${item.t}${pill}</td>
                <td class="n" style="text-align:right">${item.trig != null ? item.trig : '-'}</td>
                <td class="n" style="text-align:right">${item.sol != null ? item.sol : '-'}</td>
                <td class="n" style="text-align:right">${fmtRatio(item.ratio)}</td>
              </tr>
            `;
          }).join('');

          const allCb = document.getElementById('wh-tr-all');
          if (allCb) allCb.checked = sortedValid.length > 0 && sortedValid.every(item => selTrapsValid.has(item.t));

          tbv.querySelectorAll('.wh-tr-chk').forEach((cb) => {
            cb.onchange = () => {
              const t = cb.dataset.t;
              cb.checked ? selTrapsValid.add(t) : selTrapsValid.delete(t);
              if (allCb) allCb.checked = sortedValid.every(item => selTrapsValid.has(item.t));
            };
          });
        }

        const tbi = document.getElementById('wh-tr-body-i');
        if (tbi) {
          const sortedInvalid = trapsInvalid.filter(trapVisible).map((item) => ({
            ...item,
            ratio: calcRatio(item.trig, item.sol)
          })).sort(cmpTrap);

          tbi.innerHTML = sortedInvalid.map((item) => `
            <tr>
              <td style="font-weight:500;color:var(--mute,#9ca3af)">${item.t}</td>
              <td class="n" style="text-align:right">${item.trig != null ? item.trig : '-'}</td>
              <td class="n" style="text-align:right">${item.sol != null ? item.sol : '-'}</td>
              <td class="n" style="text-align:right">${fmtRatio(item.ratio)}</td>
            </tr>
          `).join('');
        }
      }

      overlay.querySelectorAll('[data-wh-length]').forEach(input => {
        input.onchange = () => { const len = Number(input.dataset.whLength); if (input.checked) trapFilter.lengths.add(len); else trapFilter.lengths.delete(len); renderTraps(); };
      });
      overlay.querySelectorAll('[data-wh-limit]').forEach(input => {
        input.onchange = () => { trapFilter.limits[input.dataset.whLimit] = input.value === '' ? null : Number(input.value); renderTraps(); };
      });
      if (document.getElementById('wh-tr-all')) {
        document.getElementById('wh-tr-all').onchange = (e) => {
          trapsValid.filter(trapVisible).forEach(({ t }) => e.target.checked ? selTrapsValid.add(t) : selTrapsValid.delete(t));
          renderTraps();
        };
      }

      if (document.getElementById('wh-pr-add')) {
        document.getElementById('wh-pr-add').onclick = () => {
          if (!preData || !preData[selMode] || !preData[selMode].list[selPreIdx]) return;
          const grp = preData[selMode].list[selPreIdx].groups[selGrpIdx];
          if (!grp) return;
          const latest = changes();
          const pickedValid = trapsValid.filter(item => trapVisible(item) && selTrapsValid.has(item.t) &&
            isCurrent(latest['trap:' + item.t], Number(item.ts) || 0));
          if (!pickedValid.length) return;
          const cur = new Set((grp.suffixes || []).map(clean));
          const valid = new Set(lsGet('wh_valid_v1', []));
          const blacklist = new Set(lsGet('wh_bl_v1', []));
          let added = 0;
          pickedValid.forEach(({ t, ts }) => {
            if (!cur.has(t)) { grp.suffixes.push(t); cur.add(t); added++; }
            valid.add(t);
            blacklist.delete(t);
            mark(latest, 'trap:' + t, 'valid', ts);
          });
          lsSet('wh_valid_v1', [...valid]);
          lsSet('wh_bl_v1', [...blacklist]);
          lsSet('wh_entry_changes_v1', latest);
          if (added) {
            lsSet('wh_presets_v3', preData);
            const validSet = new Set(lsGet('wh_valid_v1', []));
            const blSet = new Set(lsGet('wh_bl_v1', []));
            pickedValid.forEach((t) => { blSet.delete(t); validSet.add(t); });
            lsSet('wh_valid_v1', [...validSet]);
            lsSet('wh_bl_v1', [...blSet]);
            showRefreshBanner(`+${added} trap masuk ke ${grp.name || 'Grup'}`);
          }
        };
      }

      document.getElementById('wh-tm-vall').onclick = () => { validBaru.forEach((w) => selValid.add(w)); renderWords(); };
      document.getElementById('wh-tm-vclr').onclick = () => { selValid.clear(); renderWords(); };

      const closeModal = () => { GM_setValue(APPLIED_KEY, p.ts); overlay.remove(); };
      document.getElementById('wh-tm-x').onclick = closeModal;
      document.getElementById('wh-tm-cancel').onclick = closeModal;
      overlay.onclick = (e) => { if (e.target === overlay) closeModal(); };

      document.getElementById('wh-tm-inbox').onclick = () => {
        const inbox = lsGet('wh_discord_inbox_v1', null) || emptyInbox;
        for (const [ok, selected] of [[true, selValid], [false, selInvalid]]) {
          for (const w of selected) {
            const ts = timeOfWord(w) || p.ts;
            if (ts >= (inbox.words[w]?.ts || 0)) inbox.words[w] = { ok, ts };
          }
        }
        for (const item of observations) {
          const t = clean(item.t || ''), ts = Number(item.ts) || p.ts;
          if (!/^[a-z]{1,7}$/.test(t)) continue;
          const old = inbox.traps[t];
          if (ts >= (old?.ts || 0)) inbox.traps[t] = { ok: typeof item.ok === 'boolean' ? item.ok : old?.ok, ts };
        }
        saveInbox(inbox);
        closeModal();
      };

      document.getElementById('wh-tm-apply').onclick = () => {
        let addedW = 0, removedW = 0, addedT = 0, removedT = 0;
        const records = changes();

        if (selValid.size || selInvalid.size) {
          const customSet = new Set(lsGet('wh_custom_v1', []));
          const ov = lsGet('wh_baseov_v1', { rm: [], add: [] });
          const rmSet = new Set(Array.isArray(ov.rm) ? ov.rm : []);
          const addSet = new Set(Array.isArray(ov.add) ? ov.add : []);

          selValid.forEach((w) => {
            if (!isCurrent(records['word:' + w], timeOfWord(w))) return;
            mark(records, 'word:' + w, 'added', timeOfWord(w));
            rmSet.delete(w);
            if (!customSet.has(w)) { customSet.add(w); addedW++; }
          });
          selInvalid.forEach((w) => {
            if (!isCurrent(records['word:' + w], timeOfWord(w))) return;
            mark(records, 'word:' + w, 'removed', timeOfWord(w));
            customSet.delete(w);
            addSet.delete(w);
            if (!rmSet.has(w)) { rmSet.add(w); removedW++; }
          });

          lsSet('wh_custom_v1', [...customSet].sort());
          lsSet('wh_baseov_v1', { rm: [...rmSet].sort(), add: [...addSet].sort() });
        }

        if (selTrapsValid.size || trapsInvalid.length) {
          const validSet = new Set(lsGet('wh_valid_v1', []));
          const blSet = new Set(lsGet('wh_bl_v1', []));
          const invToRemove = new Set();

          trapsValid.filter(item => trapVisible(item) && selTrapsValid.has(item.t)).forEach(item => {
            const { t } = item;
            if (!isCurrent(records['trap:' + t], Number(item.ts) || 0)) return;
            mark(records, 'trap:' + t, 'valid', item.ts);
            blSet.delete(t);
            if (!validSet.has(t)) { validSet.add(t); addedT++; }
          });

          trapsInvalid.filter(trapVisible).forEach((item) => {
            if (!isCurrent(records['trap:' + item.t], Number(item.ts) || 0)) return;
            mark(records, 'trap:' + item.t, 'blacklist', item.ts);
            validSet.delete(item.t);
            invToRemove.add(item.t);
            if (!blSet.has(item.t)) { blSet.add(item.t); removedT++; }
          });

          lsSet('wh_valid_v1', [...validSet]);
          lsSet('wh_bl_v1', [...blSet]);

          if (invToRemove.size && preData && typeof preData === 'object') {
            let changedPre = false;
            ['normal', 'brutal'].forEach((m) => {
              const list = preData[m] && preData[m].list;
              if (!Array.isArray(list)) return;
              list.forEach((pr) => {
                if (!Array.isArray(pr.groups)) return;
                pr.groups.forEach((g) => {
                  if (!Array.isArray(g.suffixes)) return;
                  const before = g.suffixes.length;
                  g.suffixes = g.suffixes.filter((s) => !invToRemove.has(clean(s)));
                  if (g.suffixes.length !== before) changedPre = true;
                });
              });
            });
            if (changedPre) lsSet('wh_presets_v3', preData);
          }
        }

        lsSet('wh_entry_changes_v1', records);
        GM_setValue(APPLIED_KEY, p.ts);
        overlay.remove();

        const parts = [];
        if (addedW) parts.push(`+${addedW} kata`);
        if (removedW) parts.push(`-${removedW} kata`);
        if (addedT) parts.push(`+${addedT} trap valid`);
        if (removedT) parts.push(`-${removedT} trap blacklist`);
        if (parts.length) showRefreshBanner(parts.join(', '));
      };

      syncTabs();
      renderPresetSelectors();
      resetValidSelectionForPreset();
      renderWords();
      renderTraps();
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
  // BAGIAN 2: SISI DISCORD WEB
  // =========================================================================
  const wordsMap = new Map(); // word -> { ok, ts }
  const candidatesMap = new Map();
  const trapsMap = new Map(); // trap -> { ok, trig, sol, ts }
  let lastSig = '';

  function setWordIfNewer(key, ok, ts) {
    const prev = wordsMap.get(key);
    if (!prev || ts > prev.ts || (ts === prev.ts && ok !== prev.ok)) {
      wordsMap.set(key, { ok, ts });
    }
  }

  function setTrapIfNewer(key, ok, trig, sol, ts) {
    const prev = trapsMap.get(key);
    if (!prev || ts > prev.ts || (ts === prev.ts && ok !== prev.ok)) {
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
        const inv = /tidak\s+bisa\s+spawn|tidak\s+valid|error/i.test(st);
        const val = !inv && /bisa\s+spawn|\bvalid\b/i.test(st);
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
      const txt = (el.innerText || '').replace(/\r/g, '');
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
    t._timer = setTimeout(() => { t.style.opacity = '0'; }, 2200);
  }

  function updateUI(wv = 0, wi = 0, tv = 0, ti = 0) {
    const s1 = document.getElementById('wh-tm-stats-w');
    const s2 = document.getElementById('wh-tm-stats-t');
    if (s1) s1.textContent = `Kata: ${wv} valid, ${wi} tidak valid`;
    if (s2) s2.textContent = `Trap: ${tv} valid, ${ti} tidak valid`;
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
    box.style.cssText = [
      'position:fixed', 'right:16px', 'bottom:68px', 'z-index:99999',
      'display:none', 'flex-direction:column', 'gap:6px', 'padding:10px 12px',
      'background:#1e1f22', 'color:#f2f3f5', 'border:1px solid #3f4147',
      'border-radius:5px', 'box-shadow:0 6px 20px rgba(0,0,0,.45)',
      'font:12px/1.4 Inter,system-ui,sans-serif', 'min-width:230px'
    ].join(';');

    box.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
        <b style="font-size:12px">Discord Sync</b>
        <button id="wh-tm-reset" style="background:none;border:none;color:#f23f43;cursor:pointer;font-size:11px;padding:0">Reset</button>
      </div>
      <div id="wh-tm-stats-w" style="color:#b5bac1;font-size:11px">Kata: 0 valid, 0 tidak valid</div>
      <div id="wh-tm-stats-t" style="color:#b5bac1;font-size:11px;margin-top:-4px">Trap: 0 valid, 0 tidak valid</div>
      <div style="display:flex;gap:6px;margin-top:2px">
        <button id="wh-tm-send" style="flex:1;background:#23a55a;color:#fff;border:none;border-radius:4px;padding:6px 10px;cursor:pointer;font-weight:500;font-size:11px">Kirim ke 426800</button>
        <button id="wh-tm-copy" style="background:#5865f2;color:#fff;border:none;border-radius:4px;padding:6px 10px;cursor:pointer;font-weight:500;font-size:11px">Salin</button>
      </div>
      <div id="wh-tm-toast" style="font-size:11px;color:#3dffb0;min-height:14px;opacity:0;transition:opacity .2s"></div>
    `;

    document.body.appendChild(box);

    document.getElementById('wh-tm-send').onclick = () => {
      if (!wordsMap.size && !trapsMap.size && !candidatesMap.size) return showToast('Belum ada data.');
      GM_setValue(PAYLOAD_KEY, buildPayload());
      showToast('Terkirim ke 426800.');
    };

    document.getElementById('wh-tm-copy').onclick = () => {
      if (!wordsMap.size && !trapsMap.size && !candidatesMap.size) return showToast('Belum ada data.');
      const p = buildPayload();
      const lines = [];
      if (p.wordsValid.length) lines.push('# KATA VALID\n' + p.wordsValid.join('\n'));
      if (p.wordsInvalid.length) lines.push('# KATA TIDAK VALID\n' + p.wordsInvalid.join('\n'));
      if (p.traps.length) lines.push('# TRAP\n' + p.traps.map((x) => `${x.t} | Trigger ${x.trig ?? '-'} | Solve ${x.sol ?? '-'} | ${x.ok ? 'Valid' : 'Invalid'}`).join('\n'));
      const text = lines.join('\n\n');
      if (typeof GM_setClipboard === 'function') GM_setClipboard(text, 'text');
      else if (navigator.clipboard) navigator.clipboard.writeText(text);
      showToast('Disalin.');
    };

    document.getElementById('wh-tm-reset').onclick = () => {
      wordsMap.clear();
      trapsMap.clear(); candidatesMap.clear();
      lastSig = '';
      updateUI(0, 0, 0, 0);
      showToast('Direset.');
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
