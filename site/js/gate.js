/* ===== 426800: pintu masuk web (daftar / login / izin perangkat / sinkron data) =====
   Mode lokal  : dibuka dari 127.0.0.1 / localhost  -> langsung jalan seperti biasa (tanpa login).
   Mode cloud  : dibuka dari situs yang di-host     -> wajib login + akun disetujui + perangkat diizinkan.
   Uji lokal mode cloud: http://127.0.0.1:8000/?cloud=1  (tambah &mock=1 untuk klien tiruan saat pengujian). */
(function () {
  'use strict';

  function askInApp(message, value, options = {}) {
    if (document.getElementById('appQuestion')?.open) return Promise.resolve(null);
    const dialog = document.createElement('dialog');
    const editing = value !== undefined;
    dialog.id = 'appQuestion';
    dialog.className = 'modal md';
    dialog.setAttribute('aria-labelledby','appQuestionTitle');
    dialog.innerHTML = '<form method="dialog"><div class="mhead"><b class="mtitle" id="appQuestionTitle"></b><button class="sm sq" value="cancel" aria-label="Tutup"><span class="ms">close</span></button></div><div class="app-question-body"><p></p><input aria-label="Nilai baru" type="text"></div><div class="bulk-action-row"><button value="cancel">Batal</button><button class="bt-seen" value="accept">Lanjutkan</button></div></form>';
    dialog.querySelector('b').textContent = editing ? message : options.title || 'Konfirmasi';
    dialog.querySelector('p').textContent = editing ? '' : message;
    dialog.querySelector('p').hidden = editing;
    const input = dialog.querySelector('input');
    input.hidden = !editing;
    input.value = editing ? value : '';
    dialog.querySelector('[value="accept"]').textContent = editing ? 'Simpan' : options.acceptLabel || 'Lanjutkan';
    dialog.addEventListener('keydown', event => {
      if (event.key !== 'Escape' && !(editing && event.target === input && event.key === 'Enter')) return;
      event.preventDefault();
      event.stopPropagation();
      dialog.close(event.key === 'Enter' ? 'accept' : 'cancel');
    });
    document.body.append(dialog);
    dialog.showModal();
    if (editing) { input.focus(); input.select(); }
    else dialog.querySelector('.bulk-action-row [value="cancel"]').focus();
    return new Promise(resolve => dialog.addEventListener('close', () => {
      resolve(dialog.returnValue === 'accept' ? editing ? input.value : true : null);
      dialog.remove();
    }, { once:true }));
  }
  window.whConfirm = async (message, options) => (await askInApp(message, undefined, options)) === true;
  window.whPrompt = (message, value = '') => askInApp(message, value);

  const CFG = window.WH_CONFIG || {};
  const QS = new URLSearchParams(location.search);
  const DESKTOP = location.protocol === 'app:' && location.hostname === 'desktop';
  const INVITE_ROUTE = !DESKTOP && location.pathname === '/daftar';
  const inviteFragment = INVITE_ROUTE ? location.hash.slice(1) : '';
  const INVITE_CODE = /^[0-9a-f]{64}$/.test(inviteFragment) ? inviteFragment : '';
  const WEB_ORIGIN = 'https://426800.vercel.app';
  const DEVICE_FIELDS = 'id,user_id,label,kind,status,geo_region,geo_country,session_id,note,requested_at,last_seen';
  const LOCALH = /^(localhost|127\.0\.0\.1|\[::1\]|::1)$/.test(location.hostname);
  const FORCE = LOCALH && QS.get('cloud') === '1';
  const MOCK = LOCALH && QS.get('mock') === '1';
  const g = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const toast = t => { try { if (typeof window.toast === 'function') window.toast(t); } catch (e) {} };

  // kunci localStorage yang ikut tersimpan di akun (pengaturan per-perangkat seperti ukuran sidebar dan tombol OCR Bridge TIDAK ikut)
  const SYNC_KEYS = ['wh_gm', 'wh_len', 'wh_ranked', 'wh_presets_v3', 'wh_cfg_v2', 'wh_adapt_v1', 'wh_bans_v1', 'wh_conf_v1', 'wh_odds_v1',
    'wh_round_v1', 'wh_bl_v1', 'wh_blhit_v1', 'wh_info_v2', 'wh_rshow_v1', 'wh_hideunv', 'wh_custom_v1', 'wh_baseov_v1', 'wh_kbcfg_v1', 'wh_kbign_v1', 'wh_kbign_at_v1', 'wh_kbchk_v1', 'wh_valid_v1', 'wh_rsec_v1', 'wh_odds_own_v1', 'wh_rfull_own_v1', 'wh_matches_v1', 'wh_pv_v1', 'wh_bncr_v1', 'wh_bncs_v1', 'wh_rshowp_v1', 'wh_kbhide_v1', 'wh_strongb_v1', 'wh_bncp_v1', 'wh_bncb_v1', 'wh_cmp_v1', 'wh_ocrconf_v1', 'wh_idel_v1', 'wh_bnc_v1', 'wh_bncm_v1', 'wh_area_rel_v1', 'wh_shortcuts_v1', 'wh_banlab_v1', 'wh_expfmt_v1', 'wh_notes_v1'];
  SYNC_KEYS.push('wh_match_inbox_v1', 'wh_solve_inventory_v1', 'wh_entry_changes_v1', 'wh_discord_candidates_v1', 'wh_discord_inbox_v1', 'wh_scanhud_pos_v1', 'wh_cbfocus_v1');
  const SYNC_SET = new Set(SYNC_KEYS);
  const META_KEY = 'wh_sync_meta';
  const rawSet = Storage.prototype.setItem;

  function startApp(token) {                  // muat HTML & JS aplikasi setelah gerbang lolos (di cloud lewat /api/bundle yang terproteksi sesi Supabase)
    const run = async () => {
      try {
        let html = '', js = '';
        if (DESKTOP) {
          const check = await fetch('/api/session', { headers: { Authorization: 'Bearer ' + token } });
          if (!check.ok) throw new Error('Izin sesi HTTP ' + check.status);
          const bridgeAuth = await fetch('/api/bridge-token', { cache: 'no-store' });
          if (bridgeAuth.ok) {
            const token = await bridgeAuth.text();
            if (/^[0-9a-f]{64}$/.test(token)) window.WH_BRIDGE_TOKEN = token;
          }
        }
        if (token && !MOCK && !DESKTOP) {
          const r = await fetch('/api/bundle', { headers: { Authorization: 'Bearer ' + token }, cache: 'no-store' });
          if (!r.ok) throw new Error('HTTP ' + r.status);
          const data = await r.json();
          html = data.html || '';
          js = data.js || '';
        } else {
          const [hr, jr] = await Promise.all([
            fetch('api/_bundle/app.html', { cache: 'no-cache' }),
            fetch('api/_bundle/app.js', { cache: 'no-cache' })
          ]);
          if (!hr.ok) throw new Error('app.html HTTP ' + hr.status);
          if (!jr.ok) throw new Error('app.js HTTP ' + jr.status);
          [html, js] = await Promise.all([hr.text(), jr.text()]);
        }
        const gateEl = g('gate');
        if (gateEl) gateEl.insertAdjacentHTML('beforebegin', html);
        else document.body.insertAdjacentHTML('afterbegin', html);
        const s = document.createElement('script');
        s.textContent = js;
        document.body.appendChild(s);
      } catch (e) {
        const m = document.createElement('div');
        m.style.cssText = 'padding:24px;color:#ff5f7e;font:14px Inter,sans-serif';
        m.textContent = 'Gagal memuat aplikasi: ' + e.message;
        document.body.appendChild(m);
        throw e;
      }
    };
    if (document.readyState === 'loading') {
      return new Promise((res, rej) => document.addEventListener('DOMContentLoaded', () => run().then(res, rej)));
    }
    return run();
  }

  if (LOCALH && !FORCE) { startApp(); return; }

  // ---------- mode cloud ----------
  let sb = null, SESSION = null, PROFILE = null, DEVICE = null, started = false, pollT = null, hbT = null, adT = null;
  const state = { sync: 'ok', syncAt: null, syncErr: '' };

  function show(html) { g('gate').style.display = 'flex'; g('gateBox').innerHTML = html; }
  function hide() { g('gate').style.display = 'none'; }
  function loading(t) { show('<div class="gspin"></div><div class="gtxt">' + esc(t) + '</div>'); }
  function errorScr(msg) {
    show('<div class="gh">Terjadi masalah</div><div class="gmsg gerr" style="display:block">' + esc(msg) + '</div>' +
      '<div class="grow"><button class="gbtn" onclick="location.reload()">Coba lagi</button></div>');
  }
  const SB_KEY = CFG.supabasePublishableKey || CFG.supabaseKey || CFG.supabaseAnonKey;      // kunci publik (publishable); nama lama supabaseAnonKey tetap diterima
  if (!CFG.supabaseUrl || !SB_KEY) {
    errorScr('Situs ini belum dikonfigurasi. Isi supabaseUrl dan supabasePublishableKey di config.js, lalu unggah ulang.');
    return;
  }
  loading('Memeriksa akun…');

  function loadScript(src) {
    return new Promise((res, rej) => {
      const s = document.createElement('script'); s.src = src;
      if (src === SB_SRC && !DESKTOP) {
        s.integrity = 'sha384-TcHRA3zBbn+Lexh5n+Oil4guNPOS3rjNDpGRAN46u/s/mB2IZ50ceC6TYDU2yvgK';
        s.crossOrigin = 'anonymous';
      }
      s.onload = res; s.onerror = () => rej(new Error('Gagal memuat pustaka. Cek koneksi internetmu.'));
      document.head.appendChild(s);
    });
  }
  const SB_SRC = DESKTOP ? '/js/supabase.js' : 'https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2.118.0/dist/umd/supabase.js';

  function deviceId() {
    let id = null;
    try { id = localStorage.getItem('wh_device_id'); } catch (e) {}
    if (!id || id.length < 16) {
      const a = new Uint8Array(16); crypto.getRandomValues(a);
      id = 'd_' + Array.from(a, b => b.toString(16).padStart(2, '0')).join('');
      try { rawSet.call(localStorage, 'wh_device_id', id); } catch (e) {}
    }
    return id;
  }
  function deviceLabel() {
    const ua = navigator.userAgent;
    const os = /Windows/i.test(ua) ? 'Windows' : /Android/i.test(ua) ? 'Android' : /iPhone|iPad|iPod/i.test(ua) ? 'iOS' : /Mac OS/i.test(ua) ? 'Mac' : /Linux/i.test(ua) ? 'Linux' : 'Perangkat';
    const br = /Edg\//.test(ua) ? 'Edge' : /OPR\//.test(ua) ? 'Opera' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : 'Browser';
    return os + ' · ' + (DESKTOP ? '426800 App' : br);
  }
  async function getGeo() {                 // hanya provinsi & negara; IP tidak disimpan di sistem ini
    if (MOCK) return { region: 'Jawa Barat', country: 'ID' };
    const tryFetch = async (url, pick) => {
      const c = new AbortController(), t = setTimeout(() => c.abort(), 4000);
      try { const r = await fetch(url, { signal: c.signal }); return pick(await r.json()); } catch (e) { return null; } finally { clearTimeout(t); }
    };
    let r = await tryFetch('https://ipwho.is/', j => j && j.success !== false && (j.region || j.country_code) ? { region: j.region || null, country: j.country_code || null } : null);
    if (!r) r = await tryFetch('https://ipapi.co/json/', j => j && (j.region || j.country_code) ? { region: j.region || null, country: j.country_code || null } : null);
    return r || { region: null, country: null };
  }
  const ago = ts => {
    if (!ts) return '—';
    const s = Math.max(0, (Date.now() - Date.parse(ts)) / 1000);
    if (s < 90) return 'baru saja';
    if (s < 3600) return Math.round(s / 60) + ' mnt lalu';
    if (s < 86400) return Math.round(s / 3600) + ' jam lalu';
    return Math.round(s / 86400) + ' hari lalu';
  };
  function authErr(e) {
    const m = ((e && e.message) || '').toLowerCase();
    if (m.includes('invalid login')) return 'Email atau password salah.';
    if (m.includes('already registered') || m.includes('already been registered')) return 'Email ini sudah terdaftar. Masuk saja.';
    if (m.includes('rate limit') || m.includes('too many')) return 'Terlalu banyak percobaan. Tunggu sebentar lalu coba lagi.';
    if (m.includes('not confirmed')) return 'Email belum dikonfirmasi.';
    if (m.includes('password')) return 'Password tidak valid atau terlalu lemah.';
    return (e && e.message) || 'Terjadi kesalahan.';
  }

  // ---------- layar masuk / daftar ----------
  function authScreen(tab, msg) {
    const su = tab === 'signup' && Boolean(INVITE_CODE);
    show(
      (su ? '<div class="gh">Daftar 426800</div>' : '') +
      '<form class="gform" onsubmit="event.preventDefault();WHG.' + (su ? 'signup' : 'login') + '()">' +
      (su ? '<label class="gl"><span>Username Roblox</span><input id="gUser" type="text" autocomplete="username" maxlength="20" required></label>' : '') +
      '<label class="gl"><span>Email</span><input id="gEmail" type="email" autocomplete="email" required></label>' +
      '<label class="gl"><span>Password' + (su ? ' (min. 8 karakter)' : '') + '</span><input id="gPass" type="password" autocomplete="' + (su ? 'new-password' : 'current-password') + '" required></label>' +
      (su ? '<label class="gl"><span>Ulangi Password</span><input id="gPass2" type="password" autocomplete="new-password" required></label>' : '') +
      '<div class="gmsg ' + (msg && msg.ok ? 'gok' : 'gerr') + '" id="gMsg" style="display:' + (msg ? 'block' : 'none') + '">' + esc(msg ? msg.t : '') + '</div>' +
      '<button class="gbtn pri" id="gGo" type="submit">' + (su ? 'Kirim Pendaftaran' : 'Masuk') + '</button></form>' +
      (su ? '<div class="gnote">Pendaftaran perlu disetujui admin. Admin melihat email, jenis perangkat, dan perkiraan provinsimu. Setelah disetujui, kamu hanya bisa masuk dari perangkat ini.</div>'
          : '') +
      (su ? '<a class="gnote" href="/">Kembali Ke Halaman Masuk</a>' : ''));
    const e = g(su ? 'gUser' : 'gEmail'); if (e) e.focus();
  }
  function invalidInvite() {
    show('<div class="gh">403 Access Denied</div>');
  }
  const val = id => (g(id) ? g(id).value : '');
  function msg(t, ok) { const m = g('gMsg'); if (m) { m.textContent = t; m.className = 'gmsg ' + (ok ? 'gok' : 'gerr'); m.style.display = 'block'; } }
  function busy(on) { const b = g('gGo'); if (b) b.disabled = on; }

  async function login() {
    const email = val('gEmail').trim(), pw = val('gPass');
    if (!email || !pw) return msg('Isi email dan password.');
    busy(true);
    const { data, error } = await sb.auth.signInWithPassword({ email, password: pw });
    if (error) { busy(false); return msg(authErr(error)); }
    SESSION = data.session; afterLogin();
  }
  async function signup() {
    if (!INVITE_CODE || !g('gUser')) return;
    const email = val('gEmail').trim(), user = val('gUser').trim(), p1 = val('gPass'), p2 = val('gPass2');
    if (!/^\S+@\S+\.\S+$/.test(email)) return msg('Email tidak valid.');
    if (!/^[A-Za-z0-9_]{3,20}$/.test(user)) return msg('Username Roblox: 3–20 karakter, hanya huruf, angka, atau _.');
    if (p1.length < 8) return msg('Password minimal 8 karakter.');
    if (p1 !== p2) return msg('Kedua password tidak sama.');
    busy(true);
    try {
      const check = await sb.rpc('signup_invite_available', { p_code: INVITE_CODE });
      if (check.error) { busy(false); return msg('Undangan gagal diperiksa. Coba lagi.'); }
      if (!check.data) return invalidInvite();
    } catch { busy(false); return msg('Undangan gagal diperiksa. Coba lagi.'); }
    const { data, error } = await sb.auth.signUp({
      email, password: p1, options: { emailRedirectTo: new URL('/', location.href).href, data: { roblox_username: user, signup_invite: INVITE_CODE } }
    });
    if (error) {
      busy(false);
      if (error.code === 'unexpected_failure' || /database error saving new user/i.test(error.message)) {
        return msg('Undangan gagal dipakai. Coba lagi atau minta tautan baru dari admin.');
      }
      return msg(authErr(error));
    }
    history.replaceState(null, '', '/');
    if (!data || !data.session) return authScreen('login', { ok: true, t: 'Pendaftaran dibuat. Cek emailmu untuk konfirmasi, lalu masuk.' });
    SESSION = data.session; afterLogin();
  }

  // ---------- pendaftaran perangkat & izin ----------
  async function afterLogin() {
    loading('Memeriksa izin perangkat…');
    let prof = null;
    for (let i = 0; i < 3 && !prof; i++) {
      try { const p = await sb.from('profiles').select('email,roblox_username,status,is_admin').eq('id', SESSION.user.id).maybeSingle(); prof = p.data; } catch (e) {}
      if (!prof) await sleep(700);
    }
    if (!prof) return errorScr('Profil akun tidak ditemukan. Jalankan skema SQL di Supabase dulu.');
    PROFILE = prof;
    let known = false;
    try { known = localStorage.getItem('wh_dev_reg') === SESSION.user.id; } catch (e) {}
    const geo = known ? { region: null, country: null } : await getGeo();
    const r = await sb.rpc('register_device', { p_device_id: deviceId(), p_label: deviceLabel(), p_region: geo.region, p_country: geo.country });
    if (r.error) return errorScr('Gagal mendaftarkan perangkat: ' + r.error.message);
    const row = Array.isArray(r.data) ? r.data[0] : r.data;
    DEVICE = { status: row.out_status, note: row.out_note, profile: row.out_profile };
    try { rawSet.call(localStorage, 'wh_dev_reg', SESSION.user.id); } catch (e) {}
    route();
  }
  function route() {
    clearInterval(pollT);
    if (DEVICE.status === 'rejected' || DEVICE.profile === 'rejected') return blockedScr('rejected');
    if (DEVICE.status === 'denied' || DEVICE.status === 'revoked') return blockedScr(DEVICE.status);
    if (DEVICE.status === 'approved' && DEVICE.profile === 'approved') return enter();
    pendingScr();
  }
  function pendingScr() {
    const reg = DEVICE.profile === 'pending';
    show('<div class="gico"><span class="ms">hourglass_top</span></div>' +
      '<div class="gh">' + (reg ? 'Pendaftaran terkirim' : 'Perangkat baru perlu izin') + '</div>' +
      '<div class="gtxt">' + (reg
        ? 'Menunggu persetujuan admin. Halaman terbuka otomatis.'
        : 'Permintaan izin untuk <b>' + esc(deviceLabel()) + '</b> dikirim ke admin. Halaman terbuka otomatis.') + '</div>' +
      '<div class="gnote">Masuk sebagai ' + esc(PROFILE.email) + '</div>' +
      '<div class="grow"><button class="gbtn" onclick="WHG.logout()">Keluar</button></div>');
    pollT = setInterval(async () => {
      let r; try { r = await sb.rpc('device_heartbeat'); } catch (e) { return; }
      if (!r || r.error) return;
      const s = r.data;
      if (s === 'approved' || s === 'unknown') { clearInterval(pollT); afterLogin(); }
      else if (s === 'rejected' || s === 'denied' || s === 'revoked') { clearInterval(pollT); blockedScr(s); }
    }, 4000);
  }
  function blockedScr(kind) {
    const T = {
      rejected: ['Pendaftaran ditolak', 'Admin menolak pendaftaran akun ini.'],
      denied: ['Izin perangkat ditolak', 'Admin menolak perangkat ini. Hubungi admin kalau ini keliru.'],
      revoked: ['Izin perangkat dicabut', 'Admin mencabut izin perangkat ini.']
    }[kind] || ['Akses ditolak', 'Hubungi admin.'];
    show('<div class="gico bad"><span class="ms">block</span></div><div class="gh">' + T[0] + '</div><div class="gtxt">' + T[1] + '</div>' +
      '<div class="grow"><button class="gbtn" onclick="WHG.logout()">Keluar</button></div>');
  }

  // ---------- data akun ----------
  const metaGet = () => { try { return JSON.parse(localStorage.getItem(META_KEY)) || {}; } catch (e) { return {}; } };
  const metaSet = m => { try { rawSet.call(localStorage, META_KEY, JSON.stringify(m)); } catch (e) {} };
  const toRemote = raw => { try { return JSON.parse(raw); } catch (e) { return { __raw: raw }; } };
  const toLocal = v => (v && typeof v === 'object' && v.__raw !== undefined) ? String(v.__raw) : JSON.stringify(v);

  function wipeLocal() {
    try { SYNC_KEYS.concat([META_KEY, 'wh_uid', 'wh_dev_reg']).forEach(k => localStorage.removeItem(k)); } catch (e) {}
    idbDel('dict');
    try { indexedDB.deleteDatabase('wh_kb'); } catch (e) {}
    try { indexedDB.deleteDatabase('wh_pd'); } catch (e) {}
  }
  async function pullData() {
    const { data, error } = await sb.from('user_data').select('k,v,updated_at');
    if (error) throw error;
    const meta = metaGet(), remote = {}, up = [];
    (data || []).forEach(r => { remote[r.k] = r; });
    for (const k of SYNC_KEYS) {
      const r = remote[k]; let loc = null;
      try { loc = localStorage.getItem(k); } catch (e) {}
      if (r) {
        const rt = Date.parse(r.updated_at), lt = meta[k] ? Date.parse(meta[k]) : 0;
        if (loc === null || rt >= lt) { rawSet.call(localStorage, k, toLocal(r.v)); meta[k] = r.updated_at; } else up.push(k);
      } else if (loc !== null) up.push(k);
    }
    metaSet(meta);
    if (up.length) await pushKeys(up);
  }
  async function pushKeys(keys) {
    const meta = metaGet(), rows = [];
    for (const k of keys) {
      let raw = null; try { raw = localStorage.getItem(k); } catch (e) {}
      if (raw === null) continue;
      if (!meta[k]) meta[k] = new Date().toISOString();
      rows.push({ user_id: SESSION.user.id, k, v: toRemote(raw), updated_at: meta[k] });
    }
    if (!rows.length) return;
    const { error } = await sb.from('user_data').upsert(rows, { onConflict: 'user_id,k' });
    if (error) throw error;
    metaSet(meta);
  }
  const dirty = new Set(); let flushT = null, retryT = null;
  async function flush() {
    clearTimeout(flushT);
    if (!dirty.size) return;
    const keys = [...dirty]; dirty.clear();
    try { await pushKeys(keys); state.sync = 'ok'; state.syncAt = new Date().toISOString(); state.syncErr = ''; }
    catch (e) {
      keys.forEach(k => dirty.add(k)); state.sync = 'err'; state.syncErr = (e && e.message) || String(e);
      clearTimeout(retryT); retryT = setTimeout(flush, 15000);
      if (!flush.warned) { flush.warned = true; toast('Belum tersimpan ke akun, dicoba lagi'); }
    }
  }
  function installSyncHook() {
    const queueSync = k => {
      const m = metaGet(); m[k] = new Date().toISOString(); metaSet(m);
      dirty.add(k); clearTimeout(flushT); flushT = setTimeout(flush, 2500);
    };
    Storage.prototype.setItem = function (k, v) {
      rawSet.call(this, k, v);
      if (this === localStorage && SYNC_SET.has(k)) queueSync(k);
    };
    window.addEventListener('wh-discord-stats', () => queueSync('wh_discord_candidates_v1'));
    window.addEventListener('wh-discord-inbox', () => queueSync('wh_discord_inbox_v1'));
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') flush(); });
    addEventListener('pagehide', flush);
  }

  // ---------- kamus bersama (di-cache di IndexedDB per versi) ----------
  const idbOpen = () => new Promise((res, rej) => { const q = indexedDB.open('wh_dict', 1); q.onupgradeneeded = () => q.result.createObjectStore('d'); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
  async function idbGet(k) { try { const db = await idbOpen(); return await new Promise(res => { const r = db.transaction('d').objectStore('d').get(k); r.onsuccess = () => res(r.result); r.onerror = () => res(undefined); }); } catch (e) { return undefined; } }
  async function idbSet(k, v) { try { const db = await idbOpen(); await new Promise(res => { const t = db.transaction('d', 'readwrite'); t.objectStore('d').put(v, k); t.oncomplete = res; t.onerror = res; }); } catch (e) {} }
  async function idbDel(k) { try { const db = await idbOpen(); await new Promise(res => { const t = db.transaction('d', 'readwrite'); t.objectStore('d').delete(k); t.oncomplete = res; t.onerror = res; }); } catch (e) {} }

  let dictVer = 0;
  async function loadDict() {
    const m = await sb.from('dict_meta').select('current_ver,word_count').eq('id', 1).maybeSingle();
    if (m.error) throw m.error;
    const ver = m.data ? m.data.current_ver : 0;
    dictVer = ver;
    if (!ver) return [];
    const cached = await idbGet('dict');
    if (cached && cached.ver === ver && Array.isArray(cached.words)) return cached.words;
    const r = await sb.from('dict_chunks').select('idx,words').eq('ver', ver).order('idx');
    if (r.error) throw r.error;
    const words = [];
    (r.data || []).forEach(c => c.words.split('\n').forEach(w => { w = w.trim().toLowerCase(); if (/^[a-z]{2,}$/.test(w)) words.push(w); }));
    await idbSet('dict', { ver, words });
    return words;
  }
  async function publishDict(words, mode, current, onProgress) {
    let list = mode === 'merge' ? [...current, ...words] : words;
    list = [...new Set(list)].sort();
    if (!list.length) throw new Error('Tidak ada kata valid');
    const m = await sb.from('dict_meta').select('current_ver,backup_ver').eq('id', 1).maybeSingle();
    if (m.error) throw m.error;
    const ver = Math.max(m.data ? m.data.current_ver : 0, (m.data && m.data.backup_ver) || 0) + 1;
    await sb.from('dict_chunks').delete().eq('ver', ver);          // sisa unggahan gagal sebelumnya
    const CH = 12000, total = Math.ceil(list.length / CH);
    for (let i = 0, idx = 0; i < list.length; i += CH, idx++) {
      const r = await sb.from('dict_chunks').insert([{ ver, idx, words: list.slice(i, i + CH).join('\n') }]);
      if (r.error) throw r.error;
      if (onProgress) onProgress(idx + 1, total);
    }
    const p = await sb.rpc('admin_publish_dict', { p_ver: ver, p_count: list.length });
    if (p.error) throw p.error;
    await idbDel('dict');
    return list.length;
  }
  async function restoreDict() {
    const r = await sb.rpc('admin_restore_dict');
    if (r.error) throw r.error;
    await idbDel('dict');
    return r.data;
  }

  // ---------- masuk ke aplikasi ----------
  function redirectChatbotAuthorization(url) {
    const redirect = new URL(url);
    if (redirect.protocol !== 'https:' && !(redirect.protocol === 'http:' && ['localhost','127.0.0.1','[::1]'].includes(redirect.hostname))) throw Error('Invalid redirect');
    location.replace(redirect.href);
  }
  async function showChatbotConsent() {
    const id = new URLSearchParams(location.search).get('authorization_id');
    if (!id || !/^[a-z0-9_-]{1,256}$/i.test(id)) return errorScr('Permintaan izin tidak valid atau sudah berakhir.');
    loading('Memeriksa permintaan akses Chatbot…');
    try {
      const config = await fetch('/api/mcp-resource?consent=1', {cache:'no-store'});
      if (!config.ok) return errorScr('Koneksi Chatbot belum tersedia.');
      const {clients} = await config.json();
      const {data,error} = await sb.auth.oauth.getAuthorizationDetails(id);
      if (error) return errorScr('Permintaan izin tidak bisa dibuka. Ulangi koneksi dari aplikasi Chatbot.');
      if (data?.redirect_url) return redirectChatbotAuthorization(data.redirect_url);
      if (!data?.client || !Array.isArray(clients) || !clients.includes(data.client.id)) return errorScr('Aplikasi yang meminta akses belum diizinkan oleh 426800.');
      const access = await sb.rpc('chatbot_preset_access_options');
      if (access.error) throw access.error;
      const name = esc(data.client.name || 'Aplikasi terdaftar');
      const scope = esc(data.scope || '–');
      const saved = access.data?.find(option => option.clientId === data.client.id);
      show('<section class="chatbot-consent" aria-labelledby="chatbot-consent-title">' +
        '<header class="mhead"><img src="/favicon-42.svg" width="24" height="24" alt=""><h1 id="chatbot-consent-title">Hubungkan ke 426800</h1></header>' +
        '<div class="chatbot-consent-body"><p><strong>' + name + '</strong> meminta akses baca ke akunmu.</p>' +
        '<ul><li>Statistik trap, solve, dan trigger</li><li>Preset dan grup trap</li><li>Ringkasan match yang tersinkron</li></ul>' +
        '<div class="choice-table chatbot-consent-options">' +
        '<label class="choice-row"><input type="checkbox" id="chatbot-preset-write"' + (saved?.canWrite ? ' checked' : '') + '><span>Izinkan membuat, mengubah, dan menghapus preset, grup, serta trap dalam preset.</span></label>' +
        '<label class="choice-row"><input type="checkbox" id="chatbot-game-write"' + (saved?.canEditGame ? ' checked' : '') + '><span>Izinkan akses catatan dan perubahan data permainan, termasuk kata, Valid, Blacklist, dan ban.</span></label></div>' +
        '<details><summary>Rincian izin OAuth</summary><p>' + scope + '</p></details><p id="chatbot-consent-error" role="status"></p></div>' +
        '<div class="bulk-action-row"><button type="button" id="chatbot-deny">Tolak</button><button type="button" class="bt-seen" id="chatbot-approve">Izinkan</button></div></section>');
      const approve = g('chatbot-approve'), deny = g('chatbot-deny');
      async function decide(allow) {
        approve.disabled = deny.disabled = true;
        try {
          if (allow) {
            const {error:scopeError} = await sb.rpc('chatbot_set_preset_access', {
              p_client:data.client.id, p_allow:g('chatbot-preset-write').checked
            });
            if (scopeError) throw scopeError;
            const {error:gameError} = await sb.rpc('chatbot_set_game_access', {
              p_client:data.client.id, p_allow:g('chatbot-game-write').checked
            });
            if (gameError) throw gameError;
          }
          const result = allow ? await sb.auth.oauth.approveAuthorization(id, {skipBrowserRedirect:true}) : await sb.auth.oauth.denyAuthorization(id, {skipBrowserRedirect:true});
          if (result.error) throw result.error;
          redirectChatbotAuthorization(result.data.redirect_url);
        } catch { g('chatbot-consent-error').textContent = 'Izin tidak bisa diproses. Ulangi koneksi dari aplikasi Chatbot.'; approve.disabled = deny.disabled = false; }
      }
      approve.onclick = () => decide(true);
      deny.onclick = () => decide(false);
    } catch { errorScr('Permintaan izin tidak bisa dibuka. Ulangi koneksi dari aplikasi Chatbot.'); }
  }
  async function showChatbotPermissions() {
    loading('Memeriksa izin konektor…');
    try {
      const [{data,error},setup] = await Promise.all([
        sb.rpc('chatbot_preset_access_options'),
        fetch('/api/mcp-resource?setup=1', {cache:'no-store'})
          .then(response => response.ok ? response.json() : {}).catch(() => ({}))
      ]);
      if (error) throw error;
      show('<section class="chatbot-consent" aria-label="Izin konektor">' +
        '<div id="chatbot-access-options" class="choice-table"></div>' +
        '<p id="chatbot-access-status" class="status" role="status"></p>' +
        '<div class="bulk-action-row"><a class="chatbot-return" href="/">Kembali ke 426800</a></div></section>');
      const options = g('chatbot-access-options'), status = g('chatbot-access-status');
      const platforms = [setup.clients?.claude, setup.clients?.chatgpt];
      const rank = id => platforms.includes(id) ? platforms.indexOf(id) : platforms.length;
      const unique = [...new Map((data || []).map(option => [option.clientId,option])).values()];
      unique.sort((a,b) => rank(a.clientId) - rank(b.clientId));
      const scopes = [
        ['canWrite','chatbot_set_preset_access','Edit preset'],
        ['canEditGame','chatbot_set_game_access','Akses catatan dan edit data permainan']
      ];
      for (const [index,option] of unique.entries()) {
        const title = document.createElement('div');
        title.className = 'choice-heading';
        title.textContent = ['Claude','ChatGPT'][rank(option.clientId)] || (unique.length === 1 ? 'Konektor' : 'Konektor ' + (index + 1));
        options.append(title);
        for (const [field,rpc,labelText] of scopes) {
          const label = document.createElement('label'), input = document.createElement('input'), text = document.createElement('span');
          label.className = 'choice-row';
          input.type = 'checkbox';
          input.checked = option[field];
          text.textContent = labelText;
          input.setAttribute('aria-label',title.textContent + ' · ' + labelText);
          label.append(input,text);
          options.append(label);
          input.onchange = async () => {
            const allow = input.checked;
            status.textContent = '';
            status.classList.remove('bad');
            input.disabled = true;
            try {
              const {error} = await sb.rpc(rpc,{p_client:option.clientId,p_allow:allow});
              if (error) throw error;
              status.textContent = allow ? 'Izin edit tersimpan.' : 'Izin edit dicabut.';
            } catch {
              input.checked = !allow;
              status.classList.add('bad');
              status.textContent = 'Izin gagal disimpan. Coba lagi.';
            } finally { input.disabled = false; }
          };
        }
      }
      if (!unique.length) {
        const empty = document.createElement('p');
        empty.className = 'status';
        empty.textContent = 'Belum ada konektor yang tersedia.';
        options.append(empty);
      }
    } catch { errorScr('Izin konektor tidak bisa dibuka.'); }
  }
  async function enter() {
    if (location.pathname === '/oauth/consent') return showChatbotConsent();
    if (location.pathname === '/oauth/permissions') return showChatbotPermissions();
    loading('Menyinkronkan data…');
    try {
      const last = localStorage.getItem('wh_uid');
      if (last && last !== SESSION.user.id) wipeLocal();
      rawSet.call(localStorage, 'wh_uid', SESSION.user.id);
      rawSet.call(localStorage, 'wh_dev_reg', SESSION.user.id);
    } catch (e) {}
    try { await pullData(); } catch (e) { return errorScr('Gagal menyinkronkan data: ' + ((e && e.message) || e)); }
    const loadDefaults = async () => { const { data, error } = await sb.from('app_defaults').select('k,v'); if (error) throw error; const o = {}; (data || []).forEach(r => { o[r.k] = r.v; }); return o; };
    const saveDefault = async (k, v) => { const { error } = await sb.from('app_defaults').upsert({ k, v, updated_at: new Date().toISOString() }, { onConflict: 'k' }); if (error) throw error; };
    window.WH_CLOUD = {
      on: true, isAdmin: !!PROFILE.is_admin, email: PROFILE.email, username: PROFILE.roblox_username, bridgeOk: false,
      loadDict, publishDict, restoreDict, state, saveDefault, refreshConnectorQueue:syncConnectorQueue,
      emptyDictMsg: () => PROFILE.is_admin ? 'Kamus default belum diunggah. Buka Lainnya → Admin → Kamus.' : 'Kamus default belum disiapkan. Kamu bisa memakai kamus sendiri lewat Lainnya → Impor & Ekspor → Kamus.'
    };
    try { window.WH_DEF = await loadDefaults(); } catch (e) { window.WH_DEF = null; }        // default dari admin (tabel belum ada = abaikan)
    try { await loadSettings(); } catch (e) {}
    installSyncHook();
    hbT = setInterval(heartbeat, 45000);
    started = true;
    loading('Memuat aplikasi…');
    try { await startApp(SESSION && SESSION.access_token); } catch (e) { return errorScr('Gagal memuat aplikasi: ' + ((e && e.message) || e)); }
    hide();
    postStart();
    void syncConnectorQueue();
  }
  async function syncConnectorQueue() {
    const summary = g('connectorQueueCount'), list = g('connectorQueueList');
    if (!list) return;
    const {data,error} = await sb.rpc('chatbot_device_queue');
    const jobs = Array.isArray(data) ? data : [];
    summary.textContent = jobs.length ? String(jobs.length) : '';
    list.replaceChildren();
    if (error || !jobs.length) {
      const status = document.createElement('p');
      status.className = 'inbox-empty status';
      status.setAttribute('role','status');
      status.textContent = error ? 'Antrean tidak bisa dimuat.' : 'Belum ada perintah dalam antrean.';
      list.append(status);
      return;
    }
    for (const job of jobs) {
      const row = document.createElement('div'), label = document.createElement('span');
      const run = document.createElement('button'), cancel = document.createElement('button');
      row.className = 'setting-file-row';
      label.className = 'setting-file-name';
      label.textContent = job.command;
      run.type = cancel.type = 'button';
      run.textContent = 'Jalankan';
      cancel.textContent = 'Batalkan';
      run.className = 'bt-seen';
      run.disabled = job.command === 'afk' && !DESKTOP;
      const resolve = p_status => sb.rpc('chatbot_device_resolve',{p_id:job.id,p_status});
      const respond = async execute => {
        run.disabled = cancel.disabled = true;
        try {
          const {data:changed,error} = await resolve(execute ? 'claimed' : 'cancelled');
          if (error) throw error;
          if (!changed) return;
          if (execute) {
            window.closeSettingsHub?.();
            let accepted = false;
            try { accepted = window.cmdExec(job.command) === true; } catch {}
            const result = await resolve(accepted ? 'done' : 'failed');
            if (result.error) throw result.error;
            if (!accepted) toast('Perintah membutuhkan perangkat atau Bridge yang aktif.');
          }
        } catch { toast('Status perintah konektor tidak bisa diperbarui.'); }
        finally { await syncConnectorQueue(); }
      };
      run.onclick = () => respond(true);
      cancel.onclick = () => respond(false);
      row.append(label,run,cancel);
      list.append(row);
    }
  }
  async function heartbeat() {
    let r; try { r = await sb.rpc('device_heartbeat'); } catch (e) { return; }
    if (!r || r.error) return;
    if (r.data !== 'approved') location.reload();
    else if (document.visibilityState === 'visible') void syncConnectorQueue();
  }
  const BRIDGE_FILE = '426800-Bridge.zip';
  async function loadSettings() {                 // ada tidaknya file Bridge di bucket 'bridge' (bucket belum ada / belum diunggah -> tombol tersembunyi)
    const r = await sb.storage.from('bridge').list('', { limit: 100 });
    window.WH_CLOUD.bridgeOk = !r.error && (r.data || []).some(x => x.name === BRIDGE_FILE);
    window.WH_CLOUD.fetchBridgeUpdate = async () => {      // paket pembaruan Bridge bertanda tangan (update.json); Bridge sendiri yang memeriksa tanda tangannya
      const d = await sb.storage.from('bridge').download('update.json');
      if (d.error || !d.data) return null;
      try { const j = JSON.parse(await d.data.text()); return (j && j.version && j.code && j.sig) ? j : null; } catch (e) { return null; }
    };
  }
  async function bridgeDl() {                     // tautan sementara (2 menit), dibuat hanya bila sesi sah
    const r = await sb.storage.from('bridge').createSignedUrl(BRIDGE_FILE, 120, { download: BRIDGE_FILE });
    if (r.error || !r.data) return toast('Gagal membuat tautan unduh: ' + ((r.error && r.error.message) || ''));
    const a = document.createElement('a'); a.href = r.data.signedUrl; a.download = BRIDGE_FILE; document.body.appendChild(a); a.click(); a.remove();
  }
  window.bridgeDl = bridgeDl;
  window.desktopReleaseInfo = async () => {
    const result = await sb.auth.getSession();
    const token = result.data?.session?.access_token;
    if (result.error || !token) throw new Error('Masuk kembali untuk mengunduh.');
    const response = await fetch('/api/bundle?desktop=installer', {
      headers: { Authorization: 'Bearer ' + token }, cache: 'no-store'
    });
    if (response.status === 204) throw new Error('Installer belum tersedia.');
    if (!response.ok) throw new Error('Gagal memeriksa installer. Periksa izin perangkatmu.');
    const release = await response.json();
    if (!release || release.platform !== 'win32-x64' ||
        !/^(0|[1-9][0-9]{0,3})(\.(0|[1-9][0-9]{0,3})){2}$/.test(release.version) ||
        !/^[a-f0-9]{64}$/.test(release.sha256) ||
        !Number.isSafeInteger(release.size) || release.size <= 0 || release.size > 1024 ** 3) {
      throw new Error('Informasi installer tidak valid.');
    }

    return release;
  };
  async function installerParts(bucket, prefix, size, partSize, partName, status) {
    const token = (await sb.auth.getSession()).data?.session?.access_token;
    if (!token) throw new Error('Masuk kembali untuk mengunduh.');
    const root = new URL('/storage/v1/object/authenticated/' + bucket + '/' + prefix + '/', CFG.supabaseUrl);
    const controller = new AbortController();
    const parts = new Array(Math.ceil(size / partSize));
    let next = 0, received = 0;
    const mib = bytes => (bytes / (1024 * 1024)).toFixed(1);
    status('Menghubungkan ke penyimpanan installer…');
    async function downloadParts() {
      while (next < parts.length) {
        const index = next++;
        const expected = Math.min(partSize, size - index * partSize);
        const response = await fetch(new URL(partName(index), root), {
          headers: { Authorization: 'Bearer ' + token, apikey: SB_KEY },
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(120000)]),
          redirect: 'error'
        });
        if (!response.ok || !response.body) throw new Error('Gagal mengunduh installer (HTTP ' + response.status + ').');
        const bytes = new Uint8Array(expected);
        let offset = 0;
        for await (const chunk of response.body) {
          if (offset + chunk.length > expected) throw new Error('Ukuran potongan installer tidak sesuai.');
          bytes.set(chunk, offset);
          offset += chunk.length;
          received += chunk.length;
          status('Mengunduh ' + Math.floor(received * 100 / size) + '% · ' + mib(received) + ' / ' + mib(size) + ' MB');
        }
        if (offset !== expected) throw new Error('Potongan installer tidak lengkap. Coba lagi.');
        parts[index] = bytes;
      }
    }
    try {
      await Promise.all(Array.from({ length: Math.min(3, parts.length) }, downloadParts));
      return parts;
    } catch (error) {
      controller.abort();
      if (error.name === 'TimeoutError') throw new Error('Unduhan installer melewati batas waktu. Coba lagi.');
      throw error;
    }
  }
  window.desktopDl = async (setStatus) => {
    const release = await window.desktopReleaseInfo();
    const partSize = 5 * 1024 * 1024;
    const parts = await installerParts('bridge', 'desktop/' + release.sha256, release.size, partSize,
      index => String(index).padStart(3, '0'), setStatus);
    const bytes = new Uint8Array(release.size);
    parts.forEach((part, index) => bytes.set(part, index * partSize));

    setStatus('Memeriksa installer…');
    const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
    const sha256 = Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('');
    if (sha256 !== release.sha256) throw new Error('Pemeriksaan installer gagal. Coba lagi.');
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
    link.download = '426800-Setup-' + release.version + '-x64.exe';
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 60000);
  };
  function bridgeUi() {                           // status unduhan Bridge dibaca modal Pembaruan lewat WH_CLOUD.bridgeOk
    const ok = !!(window.WH_CLOUD && window.WH_CLOUD.bridgeOk);
  }
  async function desktopPatchRequest(resource, sha) {
    const { data } = await sb.auth.getSession();
    if (!data?.session?.access_token) throw new Error('Masuk kembali untuk mengunduh patch.');
    const params = new URLSearchParams({ runtime:'1', desktop:resource });
    if (sha) params.set('sha', sha);
    return fetch('/api/bundle?' + params, {
      headers:{ Authorization:'Bearer ' + data.session.access_token },
      cache:'no-store', signal:AbortSignal.timeout(45000)
    });
  }
  window.getDesktopPatch = async () => {
    const response = await desktopPatchRequest('update');
    if (response.status === 204 || response.status === 404) return null;
    if (!response.ok) throw new Error('Info patch belum bisa dimuat.');
    const release = await response.json();
    if (release.kind !== 'app-data' || release.runtime !== 1 ||
        !/^\d{1,4}\.\d{1,4}\.\d{1,4}$/.test(release.version) ||
        !/^[a-f0-9]{64}$/.test(release.sha256) || !Number.isSafeInteger(release.size) ||
        release.size <= 0 || release.size > 5 * 1024 * 1024) throw new Error('Info patch tidak valid.');
    return release;
  };
  window.downloadDesktopPatch = async release => {
    const response = await desktopPatchRequest('payload', release.sha256);
    if (!response.ok) throw new Error('Unduhan patch gagal. Buka ulang menu Unduh dan coba lagi.');
    const blob = await response.blob();
    if (blob.size !== release.size) throw new Error('Ukuran patch tidak sesuai.');
    const digest = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
    const sha = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
    if (sha !== release.sha256) throw new Error('Pemeriksaan patch gagal.');
    saveMemberFile(blob, '426800-update-v' + release.version + '.426800patch');
  };
  let droppedPatch = null;
  async function prepareDroppedPatch() {
    if (!droppedPatch || !SESSION?.access_token || !window.WH_BRIDGE_TOKEN) return;
    const patch = droppedPatch;
    droppedPatch = null;
    window.toast?.('Memverifikasi patch…');
    try {
      const response = await fetch('/api/drop-patch', {
        method:'POST', body:patch, signal:AbortSignal.timeout(45000),
        headers:{ Authorization:'Bearer ' + SESSION.access_token, 'X-426800-Bridge':window.WH_BRIDGE_TOKEN }
      });
      if (response.status === 409) throw new Error('Update sedang diproses. Coba lagi setelah selesai.');
      if (response.status === 404) throw new Error('Tidak ada update yang lebih baru untuk aplikasi ini.');
      if (!response.ok) throw new Error('Patch gagal diverifikasi. Gunakan patch dari menu Unduh.');
      if (g('btnReset')?.classList.contains('on')) {
        window.toast?.('Patch siap. Muat ulang tersedia setelah match selesai.');
      } else {
        window.checkDesktopUpdateWhenIdle();
      }
    } catch (error) { window.toast?.(error.message || 'Patch gagal diproses.'); }
  }
  if (DESKTOP) {
    document.addEventListener('dragover', event => {
      if (Array.from(event.dataTransfer?.types || []).includes('Files')) event.preventDefault();
    }, true);
    document.addEventListener('drop', event => {
      const patches = Array.from(event.dataTransfer?.files || []).filter(file => /\.426800patch$/i.test(file.name));
      if (!patches.length) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (patches.length !== 1) return window.toast?.('Lepas satu file patch saja.');
      const patch = patches[0];
      if (!patch.size || patch.size > 5 * 1024 * 1024) return window.toast?.('Ukuran file patch tidak valid.');
      droppedPatch = patch;
      prepareDroppedPatch();
    }, true);
  }
  window.checkDesktopUpdateWhenIdle = (manual = false) => {
    if (DESKTOP && SESSION?.access_token && window.WH_BRIDGE_TOKEN && !g('btnReset')?.classList.contains('on')) {
      fetch('/api/update-check' + (manual === true ? '?manual=1' : ''), {
        headers: { Authorization: 'Bearer ' + SESSION.access_token, 'X-426800-Bridge': window.WH_BRIDGE_TOKEN },
        cache: 'no-store'
      }).catch(() => {});
    }
  };
  function postStart() {
    bridgeUi();
    resetBtnState();
    if (droppedPatch) prepareDroppedPatch();
    else window.checkDesktopUpdateWhenIdle();
    const row = g('acctRow'); if (row) row.style.display = '';
    const logout = g('settingsLogout'); if (logout) logout.hidden = false;
    if (PROFILE.is_admin) { const ar = g('adminRow'); if (ar) ar.style.display = ''; }
    if (PROFILE.is_admin) { adminPoll(); adT = setInterval(adminPoll, 12000); }
  }
  let lastPend = -1;
  async function adminPoll() {
    let d; try { d = await sb.from('devices').select('id,user_id,status').eq('status', 'pending'); } catch (e) { return; }
    if (!d || d.error) return;
    const n = (d.data || []).filter(x => x.user_id !== SESSION.user.id).length;
    const b = g('acctBadge'), mb = g('moreBtn');
    if (b) { b.textContent = n; b.style.display = n ? '' : 'none'; }
    if (mb) mb.classList.toggle('has-badge', n > 0);
    if (lastPend >= 0 && n > lastPend) toast('Ada permintaan baru menunggu');
    if (n !== lastPend && g('adminModal') && g('adminModal').style.display === 'flex') adminRender();
    lastPend = n;
  }
  async function logout() {
    if (dirty.size && !await window.whConfirm('Ada perubahan yang belum tersimpan. Tetap keluar?')) return;
    try { await flush(); } catch (e) {}
    try { await sb.rpc('device_logout'); } catch (e) {}
    clearInterval(hbT); clearInterval(adT); clearInterval(pollT);
    wipeLocal();
    try { await sb.auth.signOut(); } catch (e) {}
    location.reload();
  }

  // ---------- panel Akun & Perangkat (+ admin) ----------
  const STAT = { pending: ['Menunggu', 'w'], approved: ['Diizinkan', 'ok'], denied: ['Ditolak', 'bad'], revoked: ['Dicabut', 'bad'], rejected: ['Ditolak', 'bad'] };
  const chip = s => '<span class="gchip ' + (STAT[s] ? STAT[s][1] : '') + '">' + (STAT[s] ? STAT[s][0] : esc(s)) + '</span>';
  const where = d => esc(d.label || 'Perangkat') + ' · ' + (d.geo_region ? esc(d.geo_region) + (d.geo_country ? ', ' + esc(d.geo_country) : '') : 'provinsi tidak diketahui');
  window.openAcct = function () { if (SESSION) { showSettingPanel('acctModal'); acctRender(); } };
  window.closeAcct = function () { closeSettingsHub(); };
  const dtf = x => { if (!x) return '—'; const d = new Date(x), p = n => String(n).padStart(2, '0'); return p(d.getDate()) + '/' + p(d.getMonth() + 1) + '/' + d.getFullYear() + ' ' + p(d.getHours()) + '.' + p(d.getMinutes()); };
  const locf = d => d.geo_region ? esc(d.geo_region) + (d.geo_country ? ', ' + esc(d.geo_country) : '') : '—';
  window.fpName = inp => { const t = inp.parentNode.querySelector('span'); t.textContent = inp.files[0] ? inp.files[0].name : 'Pilih file'; };
  const tbl = (head, rows, empty) => '<div class="atw"><table class="atb"><thead><tr>' + head.map(x => '<th' + (x === 'Aksi' ? ' class="stk tact"' : '') + '>' + x + '</th>').join('') + '</tr></thead><tbody>' + (rows.length ? rows.join('') : '<tr><td colspan="' + head.length + '" class="ate">' + empty + '</td></tr>') + '</tbody></table></div>';
  async function acctRender() {
    const body = g('acctBody'); if (!body || !SESSION) return;
    const uid = SESSION.user.id;
    let currentSession = '';
    try { currentSession = JSON.parse(atob(SESSION.access_token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))).session_id; } catch {}
    let devs = [];
    try { const dv = await sb.from('devices').select(DEVICE_FIELDS).order('requested_at', { ascending: false }); devs = dv.data || []; } catch (e) {}
    const mine = devs.filter(x => x.user_id === uid);
    let h = '<div class="asec"><div class="at">Akun</div>' +
      '<div class="akv"><span>Email</span><b>' + esc(PROFILE.email) + '</b></div>' +
      '<div class="akv"><span>Username Roblox</span><b>' + esc(PROFILE.roblox_username || '—') + '</b></div>' +
      '<div class="akv"><span>Peran</span><b>' + (PROFILE.is_admin ? 'Admin' : 'Anggota') + '</b></div>' +
      '<div class="akv"><span>Data Tersimpan</span><b>' + (state.sync === 'err' ? '<span style="color:#ff5f7e">gagal, akan dicoba lagi</span>' : state.syncAt ? 'tersinkron ' + ago(state.syncAt) : 'tersinkron') + '</b></div></div>';
    h += '<div class="asec"><div class="at">Perangkat</div>' + tbl(['Perangkat', 'Lokasi', 'Terdaftar', 'Terakhir Aktif', 'Status'], mine.map(d =>
      '<tr><td>' + esc(d.label || 'Perangkat') + (currentSession && d.session_id === currentSession ? ' <span class="gchip ok me">Ini</span>' : '') + '</td><td>' + locf(d) + '</td><td>' + dtf(d.requested_at) + '</td><td>' + dtf(d.last_seen) + '</td><td>' + chip(d.status) + '</td></tr>'), 'Belum ada.') + '</div>';
    h += '<div class="asec"><div class="at">Ganti Password</div><div class="arow pwr"><input id="acctPw" type="password" placeholder="Password baru (min. 8)" autocomplete="new-password"><button class="gbtn" onclick="WHA.pw()">Simpan</button></div></div>';
    body.innerHTML = h;
  }
  const memberFiles = () => sb.storage.from('member-files');
  const fileChunkSize = 8 * 1024 * 1024;
  const installerLimit = 2 * 1024 * 1024 * 1024;
  function fileResult(result) {
    if (result.error) throw result.error;
    return result.data;
  }
  async function putFile(path, file, upsert = true) {
    return fileResult(await memberFiles().upload(path, file, { upsert, cacheControl: '0' }));
  }
  async function getFile(path, optional = false) {
    const result = await memberFiles().download(path);
    const status = result.error?.statusCode ?? result.error?.originalError?.status ?? result.error?.status;
    if (optional && result.error && (Number(status) === 404 || /not found|does not exist/i.test(result.error.message || ''))) return null;
    return fileResult(result);
  }
  function saveMemberFile(blob, filename) {
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  }
  let adminFileBusy = false;
  async function uploadMemberAsset(kind, input) {
    if (!PROFILE?.is_admin || !input.files[0]) return;
    if (adminFileBusy) {
      input.value = '';
      toast('Tunggu unggahan yang sedang berjalan.');
      return;
    }
    const file = input.files[0];
    adminFileBusy = true;
    input.disabled = true;
    try {
      if (kind === 'userscript') {
        if (!/\.user\.js$/i.test(file.name) || file.size > 2e6 || !/\/\/\s*==UserScript==/.test(await file.text())) throw new Error('Pilih userscript .user.js yang valid, maksimal 2 MB.');
        await putFile('userscript.user.js', file);
      } else {
        const signature = new Uint8Array(await file.slice(0, 2).arrayBuffer());
        if (!/\.exe$/i.test(file.name) || file.size > installerLimit || signature[0] !== 77 || signature[1] !== 90) throw new Error('Pilih installer Windows .exe yang valid, maksimal 2 GB.');
        const release = crypto.randomUUID();
        const paths = [];
        try {
          for (let offset = 0; offset < file.size; offset += fileChunkSize) {
            const path = 'installers/' + release + '/' + paths.length;
            await putFile(path, file.slice(offset, offset + fileChunkSize, 'application/octet-stream'), false);
            paths.push(path);
          }
          await putFile('installer.json', new Blob([JSON.stringify({ release, size: file.size })], { type: 'application/json' }));
        } catch (error) {
          if (paths.length) await memberFiles().remove(paths).catch(() => {});
          throw error;
        }
      }
      toast('Berkas sudah tersedia untuk anggota.');
    } catch (error) {
      toast(error.message || 'Unggah gagal.');
    } finally {
      input.value = '';
      input.disabled = false;
      adminFileBusy = false;
    }
  }
  window.WHFiles = {
    async downloadAsset(kind, status = () => {}) {
      if (kind === 'userscript') {
        const blob = await getFile('userscript.user.js', true);
        if (!blob) return false;
        saveMemberFile(blob, 'discord_cek_kata.user.js');
        return true;
      }
      const file = await getFile('installer.json', true);
      if (!file) return false;
      const { release, size } = JSON.parse(await file.text());
      if (!/^[a-f0-9-]{36}$/.test(release) || !Number.isSafeInteger(size) || size < 2 || size > installerLimit) throw new Error('Info installer tidak valid.');
      const pieces = await installerParts('member-files', 'installers/' + release, size, fileChunkSize, String, status);
      saveMemberFile(new Blob(pieces, { type: 'application/octet-stream' }), '426800-Setup.exe');
      return true;
    },
    async listSources() {
      const results = [];
      for (let offset = 0; ; offset += 100) {
        const batch = fileResult(await memberFiles().list('sources', { limit: 100, offset, sortBy: { column: 'name', order: 'asc' } }));
        for (const file of batch) {
          const match = /^([a-z0-9-]+)--(kata|tumbuhan|campuran)--(.+)\.json$/.exec(file.name);
          if (match) results.push({ path: 'sources/' + file.name, id: match[1], kind: match[2], name: match[3].replace(/_/g, ' ') });
        }
        if (batch.length < 100) return results;
      }
    },
    async publishSource(source) {
      if (!PROFILE?.is_admin) throw new Error('Hanya admin yang bisa menerbitkan sumber.');
      const name = source.name.normalize('NFKD').replace(/[^a-z0-9-]+/gi, '_').replace(/^_+|_+$/g, '') || 'Sumber_Kata';
      const blob = new Blob([JSON.stringify({ name: source.name, kind: source.kind, words: source.words, sci: source.sci })], { type: 'application/json' });
      if (blob.size > 52428800) throw new Error('Sumber bersama maksimal 50 MB.');
      const entries = await this.listSources();
      const path = 'sources/' + source.id + '--' + source.kind + '--' + name + '.json';
      await putFile(path, blob);
      const previous = entries.filter(item => item.id === source.id && item.path !== path).map(item => item.path);
      if (previous.length) fileResult(await memberFiles().remove(previous));
    },
    async downloadSource(source) {
      return JSON.parse(await (await getFile(source.path)).text());
    },
    uploadAsset: uploadMemberAsset
  };
  const ADM = { tab: 'user', inviteUrl: '', inviteBusy: false, inviteTimer: 0 };
  window.openAdmin = function () { if (PROFILE?.is_admin) { showSettingPanel('adminModal'); adminRender(); } };
  window.closeAdmin = function () { closeSettingsHub(); };
  window.admTab = function (t) { ADM.tab = t; adminRender(); };
  async function adminRender() {
    const body = g('adminBody'); if (!body || !SESSION || !PROFILE.is_admin) return;
    const tab0 = ADM.tab;
    g('adminTabs').innerHTML = [['user', 'Pengguna'], ['files', 'Berkas']].map(([k, l]) => '<button class="' + (ADM.tab === k ? 'on' : '') + '" onclick="admTab(\'' + k + '\')">' + l + (k === 'user' && lastPend > 0 ? ' <span class="gchip w">' + lastPend + '</span>' : '') + '</button>').join('');
    let h = '';
    if (ADM.tab === 'user') {
      const uid = SESSION.user.id;
      let devs = [], members = [];
      try {
        const [dv, mem] = await Promise.all([sb.from('devices').select(DEVICE_FIELDS).order('requested_at', { ascending: false }), sb.rpc('admin_list_members')]);
        devs = dv.data || []; members = mem.data || [];
      } catch (e) {}
      const byUser = {}; devs.forEach(d => { (byUser[d.user_id] = byUser[d.user_id] || []).push(d); });
      const emailOf = id => ((members.find(m => m.m_id === id) || {}).m_email) || '—';
      const newReg = members.filter(m => m.m_status === 'pending' && m.m_id !== uid);
      const pendDev = devs.filter(d => d.status === 'pending' && d.user_id !== uid && (members.find(m => m.m_id === d.user_id) || {}).m_status === 'approved');
      const others = members.filter(m => m.m_id !== uid && m.m_status !== 'pending');
      const btn = (cls, fn, t) => '<button class="gbtn ' + cls + '" onclick="' + fn + '">' + t + '</button>';
      const ibtn = (cls, fn, icon, tip) => '<button type="button" class="' + cls + '" onclick="' + fn + '" data-tip="' + tip + '"><span class="ms">' + icon + '</span></button>';
      const acts = (a, b) => '<td class="stk tact"><div class="tacts">' + (a || '<span class="tact-sp"></span>') + b + '</div></td>';
      h += '<div class="asec"><div class="at">Pendaftaran Baru <span class="gchip w">' + newReg.length + '</span></div>' + tbl(['Email', 'Roblox', 'Perangkat', 'Lokasi', 'Mendaftar', 'Aksi'], newReg.map(m => {
        const d = (byUser[m.m_id] || [])[0];
        return '<tr><td>' + esc(m.m_email) + '</td><td>' + esc(m.m_roblox || '—') + '</td><td>' + (d ? esc(d.label || 'Perangkat') : '—') + '</td><td>' + (d ? locf(d) : '—') + '</td><td>' + dtf(m.m_created) + '</td>' + acts(ibtn('ok', "WHA.approve('" + m.m_id + "')", 'check', 'Setujui'), ibtn('bad', "WHA.reject('" + m.m_id + "')", 'close', 'Tolak')) + '</tr>';
      }), 'Tidak ada.') + '</div>';
      h += '<div class="asec"><div class="at">Menunggu Izin <span class="gchip w">' + pendDev.length + '</span></div>' + tbl(['Email', 'Perangkat', 'Lokasi', 'Diminta', 'Catatan', 'Aksi'], pendDev.map(d =>
        '<tr><td>' + esc(emailOf(d.user_id)) + '</td><td>' + esc(d.label || 'Perangkat') + '</td><td>' + locf(d) + '</td><td>' + dtf(d.requested_at) + '</td><td>' + (d.note ? esc(d.note) : '—') + '</td>' + acts(ibtn('ok', "WHA.dev('" + d.id + "','approved')", 'check', 'Izinkan'), ibtn('bad', "WHA.dev('" + d.id + "','denied')", 'close', 'Tolak')) + '</tr>'), 'Tidak ada.') + '</div>';
      const rows = [];
      const small = (cls, fn, t) => '<button class="gbtn ' + cls + '" onclick="' + fn + '" style="padding:3px 9px;font-size:11px">' + t + '</button>';
      others.forEach(m => {
        const ds = byUser[m.m_id] || [], del = ibtn('bad', "WHA.delUser('" + m.m_id + "')", 'delete', 'Hapus akun beserta semua datanya (permanen)');
        const sico = m.m_status === 'approved' ? '<span class="ms" data-tip="Diizinkan" style="color:var(--ok);font-size:17px;margin:0">check_circle</span>' : m.m_status === 'rejected' ? '<span class="ms" data-tip="Ditolak" style="color:#ff5f7e;font-size:17px;margin:0">cancel</span>' : chip(m.m_status);
        const who = '<span style="display:inline-flex;align-items:center;gap:6px">' + esc(m.m_email) + sico + '</span>';
        if (!ds.length) { rows.push('<tr><td>' + who + '</td><td>' + esc(m.m_roblox || '—') + '</td><td colspan="4" class="ate">Belum ada perangkat</td>' + acts('', del) + '</tr>'); return; }
        ds.forEach((d, i) => rows.push('<tr>' + (i === 0 ? '<td>' + who + '</td><td>' + esc(m.m_roblox || '—') + '</td>' : '<td style="opacity:.5">' + who + '</td><td style="opacity:.5">' + esc(m.m_roblox || '—') + '</td>') +
          '<td>' + esc(d.label || 'Perangkat') + '</td><td>' + locf(d) + '</td><td>' + dtf(d.last_seen) + '</td><td>' + chip(d.status) + '</td>' +
          acts(d.status === 'approved' ? ibtn('warn', "WHA.dev('" + d.id + "','revoked')", 'block', 'Cabut izin: perangkat ini tidak bisa masuk sampai diizinkan lagi') : ibtn('ok', "WHA.dev('" + d.id + "','approved')", 'check', 'Izinkan perangkat ini'), del) + '</tr>'));
      });
      h += '<div class="asec"><div class="at">Anggota <span class="gchip">' + others.length + '</span></div>' + tbl(['Email', 'Roblox', 'Perangkat', 'Lokasi', 'Terakhir Aktif', 'Status', 'Aksi'], rows, 'Belum ada.') + '</div>';

    } else {
      h = `<div class="setting-files">
        <section class="setting-file-section"><h3 class="stt">Berkas Unduhan</h3><div class="setting-file-table">
          <div class="setting-file-row"><span class="setting-file-name"><span class="ms">code</span><span>Userscript<small>.user.js</small></span></span><label class="setting-file-action">Unggah<input type="file" accept=".js" onchange="WHFiles.uploadAsset('userscript', this)"></label></div>
          <div class="setting-file-row"><button type="button" class="setting-file-name" style="flex:1;text-align:left" onclick="document.getElementById('adminInstallerFile').click()"><span class="ms">desktop_windows</span><span>Installer Windows<small>.exe</small></span></button><button type="button" onclick="document.getElementById('adminInstallerFile').click()">Unggah</button><input id="adminInstallerFile" type="file" accept=".exe" hidden onchange="WHFiles.uploadAsset('installer', this)"></div>
        </div></section>
        <section class="setting-file-section"><h3 class="stt">Kamus Default</h3><div class="setting-file-table">
          <div class="setting-file-row"><label class="setting-file-action"><span>Pilih file .txt atau .json</span><input id="acctDefFile" type="file" accept=".txt,.json" onchange="fpName(this)"></label><button type="button" onclick="WHA.defDict()">Unggah</button></div>
        </div></section>
        <section class="setting-file-section"><h3 class="stt">Sumber Kata Bersama</h3><div class="setting-file-table">
          <div class="setting-file-row"><span class="setting-file-name"><span class="ms">description</span><span>Sumber Baru<small>TXT, CSV, JSON, TSV</small></span></span><label class="setting-file-action">Unggah<input id="adminSourceUpload" type="file" accept=".txt,.json,.csv,.tsv" onchange="kbPick(this.files[0],true)"></label></div>
          <div class="setting-file-row"><select class="num" id="adminWordSource" aria-label="Unggahan pribadi" onchange="document.getElementById('adminPublishSource').disabled=!this.value"><option value="">Memuat unggahan pribadi…</option></select><button id="adminPublishSource" type="button" aria-label="Jadikan sumber default" disabled onclick="kbPublishSource(document.getElementById('adminWordSource').value)">Default</button></div>
        </div></section>
      </div>`;
    }
    if (tab0 === ADM.tab) {
      body.innerHTML = h;
      if (tab0 === 'files') window.renderAdminWordSources?.();
    }
  }
  const rpcDo = async (name, args, ok) => {
    const r = await sb.rpc(name, args);
    if (r.error) { toast('Gagal: ' + r.error.message); return; }
    if (ok) toast(ok);
    await Promise.all([acctRender(), adminRender()]); adminPoll();
  };
  window.WHA = {
    makeInvite: async () => {
      const btn = g('adminInviteBtn');
      if (!btn || ADM.inviteBusy) return;
      ADM.inviteBusy = true;
      btn.disabled = true;
      try {
        if (!ADM.inviteUrl) {
          const response = await sb.rpc('admin_create_signup_invite');
          if (response.error || !/^[0-9a-f]{64}$/.test(response.data || '')) throw Error();
          const target = new URL('/daftar', DESKTOP || LOCALH ? WEB_ORIGIN : location.origin);
          target.hash = response.data;
          ADM.inviteUrl = target.href;
        }
      } catch {
        toast('Tautan undangan gagal dibuat.');
        ADM.inviteBusy = false;
        btn.disabled = false;
        return;
      }
      try {
        try { await navigator.clipboard.writeText(ADM.inviteUrl); }
        catch {
          const field = document.createElement('textarea');
          field.value = ADM.inviteUrl;
          field.style.cssText = 'position:fixed;opacity:0;pointer-events:none';
          document.body.appendChild(field);
          try {
            field.select();
            if (!document.execCommand('copy')) throw Error();
          } finally { field.remove(); }
        }
        ADM.inviteUrl = '';
        btn.textContent = 'Tautan Disalin';
        btn.classList.add('ok');
        clearTimeout(ADM.inviteTimer);
        ADM.inviteTimer = setTimeout(() => {
          btn.textContent = 'Tautan Pendaftaran';
          btn.classList.remove('ok');
        }, 2500);
      } catch {
        toast('Tautan gagal disalin. Klik lagi untuk mencoba.');
      } finally {
        ADM.inviteBusy = false;
        btn.disabled = false;
      }
    },
    approve: id => rpcDo('admin_approve_user', { p_uid: id }, 'Pendaftaran disetujui'),
    reject: async id => { if (await window.whConfirm('Tolak pendaftaran ini?')) rpcDo('admin_reject_user', { p_uid: id }, 'Pendaftaran ditolak'); },
    delUser: async id => { if (await window.whConfirm('Hapus akun ini beserta semua datanya? Tidak bisa dibatalkan.')) rpcDo('admin_delete_user', { p_uid: id }, 'Akun dihapus'); },
    dev: (id, st) => rpcDo('admin_set_device', { p_id: id, p_status: st }, st === 'approved' ? 'Perangkat diizinkan' : st === 'denied' ? 'Perangkat ditolak' : 'Izin perangkat dicabut'),
    delDev: async id => { if (await window.whConfirm('Hapus perangkat ini dari daftar?')) rpcDo('admin_delete_device', { p_id: id }, 'Perangkat dihapus'); },
    pw: async () => {
      const p = val('acctPw');
      if (p.length < 8) return toast('Password minimal 8 karakter');
      const { error } = await sb.auth.updateUser({ password: p });
      if (error) return toast('Gagal: ' + authErr(error));
      g('acctPw').value = ''; toast('Password diganti');
    },
    defDict: async () => {
      const f = g('acctDefFile') && g('acctDefFile').files[0];
      if (!f) return toast('Pilih file kamus dulu');
      let words; try { words = extractWords(await f.text(), f.name); } catch (e) { return toast('File tidak valid: ' + e.message); }
      if (!words.length) return toast('Tidak ada kata valid');
      if (!await window.whConfirm('Ganti kamus default untuk semua anggota dengan ' + words.length.toLocaleString('id-ID') + ' kata? Kamus lama dicadangkan.')) return;
      try { const n = await publishDict(words, 'replace', [], (i, t) => toast('Mengunggah ' + i + '/' + t + '…')); toast(n.toLocaleString('id-ID') + ' kata tersimpan sebagai default'); loadBase(); } catch (e) { toast('Gagal: ' + ((e && e.message) || e)); }
    },
    defDictRestore: async () => {
      if (!await window.whConfirm('Kembalikan kamus default ke versi sebelumnya?')) return;
      try { await restoreDict(); toast('Kamus default dipulihkan'); loadBase(); } catch (e) { toast('Gagal: ' + ((e && e.message) || e)); }
    },
  };
  window.WHG = { login, signup, logout };

  // ---------- mulai ----------
  (async function init() {
    try {
      if (MOCK) { await loadScript('mock_sb.js'); sb = window.__WH_SB_FACTORY(CFG.supabaseUrl, SB_KEY); }
      else { await loadScript(SB_SRC); sb = window.supabase.createClient((() => { try { return new URL(String(CFG.supabaseUrl).trim()).origin; } catch (e) { return CFG.supabaseUrl; } })(), SB_KEY, { auth: { persistSession: true, autoRefreshToken: true, storageKey: 'wh-auth' } }); }
    } catch (e) { return errorScr(e.message); }
    sb.auth.onAuthStateChange(ev => { if (ev === 'SIGNED_OUT' && started) location.reload(); });
    let s = null;
    try { s = (await sb.auth.getSession()).data.session; } catch (e) {}
    if (!s) {
      if (!INVITE_ROUTE) return authScreen('login');
      if (!INVITE_CODE) return invalidInvite();
      try {
        const check = await sb.rpc('signup_invite_available', { p_code: INVITE_CODE });
        if (check.error) return errorScr('Undangan gagal diperiksa. Coba lagi.');
        return check.data ? authScreen('signup') : invalidInvite();
      } catch { return errorScr('Undangan gagal diperiksa. Coba lagi.'); }
    }
    if (INVITE_ROUTE) history.replaceState(null, '', '/');
    SESSION = s; afterLogin();
  })();
})();
