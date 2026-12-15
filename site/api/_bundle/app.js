let BASE = [], CUSTOM = [], WORDS = [], mode = 'start', used = new Set();
let BASE_RAW = [], BASEOV = { rm: [], add: [] };
let PDICT = null;   // kamus pribadi (tersimpan di perangkat ini); null = pakai kamus default bersama
const pdOpen = () => new Promise((res, rej) => { const q = indexedDB.open('wh_pd', 1); q.onupgradeneeded = () => q.result.createObjectStore('d'); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
async function pdGet() { try { const db = await pdOpen(); return await new Promise(res => { const r = db.transaction('d').objectStore('d').get('p'); r.onsuccess = () => res(r.result || null); r.onerror = () => res(null); }); } catch (e) { return null; } }
async function pdSet(v) { const db = await pdOpen(); await new Promise((res, rej) => { const t = db.transaction('d', 'readwrite'); t.objectStore('d').put(v, 'p'); t.oncomplete = res; t.onerror = () => rej(t.error); }); }
async function pdDel() { try { const db = await pdOpen(); await new Promise(res => { const t = db.transaction('d', 'readwrite'); t.objectStore('d').delete('p'); t.oncomplete = res; t.onerror = res; }); } catch (e) {} }            // mode web: kamus bersama + perubahan pribadi (hapus/tambah) milik akun
const CLOUD = window.WH_CLOUD || null;
const DESKTOP_WINDOW = Boolean(window.WH_BRIDGE_TOKEN);
const $ = id => document.getElementById(id);
const clean = s => s.toLowerCase().replace(/[^a-z]/g, '');
const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function rebuild() {
  WORDS = [...new Set([...BASE, ...CUSTOM])].sort();
  $('count').textContent = WORDS.length.toLocaleString('id-ID') + ' kata';
  $('customN').textContent = CUSTOM.length;
  buildStats(); rebuildUsed(); syncCaches(); if (typeof oodSeed === "function") oodSeed(); renderCustom(); renderGroups(); search(); refreshDisc();
  if ($('solveExploreModal')?.style.display === 'flex') renderSolveExplore();
  if ($('researchList')) researchRender();
  if (typeof brSyncDiscordDict === 'function') brSyncDiscordDict();
}

// ---------- statistik trap (akhir ÷ awal) ----------
const STATL = 7;
let ENDC = new Map(), STARTC = new Map(), scan_cache = {};
const USED_TIP = 'Dicoret: kata ini sudah terpakai di match ini';      // penjelasan coretan pada kata
const PALETTE = ['#00ffbb', '#ff2e74', '#ffd426', '#1ec8ff', '#d98236', '#ff7b1a', '#00d4e6', '#a6f022', '#f1f5f9', '#7c8aa5'];
const PAL_OLD = { '#ff4d4d': '#ff3d71', '#ff7a1a': '#ff8a1f', '#3dffb0': '#22c55e', '#ff5f7e': '#ff3d71', '#ffcc44': '#ffe033', '#5b9fff': '#69a8ff', '#3b6cff': '#69a8ff', '#c084fc': '#c08a5a', '#fb923c': '#ff8a1f', '#a3e635': '#b8e61a', '#e8438a': '#f1f5f9', '#8fa2bc': '#7c8aa5' };   // warna lama grup -> warna baru yang lebih beda
const palFix = c => PAL_OLD[String(c).toLowerCase()] || c;
function lsGet(k, d) { try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch (e) { return d; } }
function lsSet(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }
if (CLOUD) {                                                  // mode web: kata tambahan & perubahan kamus pribadi disimpan di akun
  CUSTOM = lsGet('wh_custom_v1', []); if (!Array.isArray(CUSTOM)) CUSTOM = [];
  BASEOV = lsGet('wh_baseov_v1', { rm: [], add: [] }); if (!BASEOV || !Array.isArray(BASEOV.rm) || !Array.isArray(BASEOV.add)) BASEOV = { rm: [], add: [] };
}
// Mode game: Normal = kata berikutnya diawali maks 3 huruf terakhir (mis. "nya", "ya", "a"); Brutal = maks 5 huruf ("annya").
const MAXLEN = { normal: 3, brutal: 5 };
let RANKED = lsGet('wh_ranked', true) !== false;     // true = Ranked (ban, panjang 5/6/7); false = Brutal biasa (tanpa ban, maks 5 huruf, batas muncul awalan 2 huruf)
const MAXABS = { normal: 3, get brutal() { return RANKED ? 7 : 5; } };       // batas mutlak panjang akhiran trap yang boleh disimpan (MAXLEN = panjang yang sedang aktif)
let LEN = +lsGet('wh_len', 5); if (![5, 6, 7].includes(LEN)) LEN = 5;
MAXLEN.brutal = RANKED ? LEN : 5;
const RNAME = { 5: 'Normal', 6: 'Legend', 7: 'Mythic' };                     // nama tingkat Ranked menurut panjang awalan
const rk = () => GM === 'brutal' && RANKED;
const modeName = () => GM === 'normal' ? 'Normal' : RANKED ? 'Ranked (' + LEN + ')' : 'Brutal';
const oddsKey = () => GM === 'normal' ? 'normal' : RANKED ? 'ranked' : 'brutal';
const modeMax = k => k === 'normal' ? 3 : k === 'ranked' ? LEN : 5;
const hiddenTrap = t => GM === 'brutal' && !RANKED && t.length > 5;         // di Brutal biasa trap 6-7 huruf disembunyikan sama sekali
let GM = lsGet('wh_gm', 'brutal'); if (!MAXLEN[GM]) GM = 'brutal';
// Tiap mode punya beberapa PRESET; tiap preset berisi daftar grup: [{name, color, suffixes:[...], off?}] (urutan = prioritas)
const uid = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
const PRE = (() => {
  let s = lsGet('wh_presets_v3', null);
  if (!s) {   // migrasi dari versi lama: satu daftar grup per mode -> jadi "Preset 1"
    const old = lsGet('wh_groups_v2', null), mk = gs => ({ active: null, list: [{ id: uid(), name: 'Preset 1', groups: gs || [] }] });
    s = { normal: mk(old && old.normal), brutal: mk(old && old.brutal) };
    if (!old) {
      const older = lsGet('wh_groups', []);
      if (older.length) (older.some(g => g.suffixes.some(x => x.length > MAXLEN.normal)) ? s.brutal : s.normal).list[0].groups = older;
    }
  }
  ['normal', 'brutal'].forEach(m => {
    const P = s[m] = s[m] || { active: null, list: [] };
    if (!Array.isArray(P.list) || !P.list.length) P.list = [{ id: uid(), name: 'Preset 1', groups: [] }];
    if (!P.list.some(p => p.id === P.active)) P.active = P.list[0].id;
    P.list.forEach(p => {
      if (!Array.isArray(p.groups)) p.groups = [];
      p.groups.forEach((g, i) => { if (!g.color) g.color = PALETTE[i % PALETTE.length]; else g.color = palFix(g.color); delete g.w; delete g.zero; });   // warna melekat ke grup; tanpa sistem bobot
    });
  });
  return s;
})();
const activePreset = m => PRE[m].list.find(p => p.id === PRE[m].active);
// GSTORE.normal / GSTORE.brutal = daftar grup dari preset yang sedang aktif di mode itu
const GSTORE = {
  get normal() { return activePreset('normal').groups; }, set normal(v) { activePreset('normal').groups = v; },
  get brutal() { return activePreset('brutal').groups; }, set brutal(v) { activePreset('brutal').groups = v; },
};
let GROUPS = GSTORE[GM];
function setGroups(arr) { GSTORE[GM] = arr; GROUPS = arr; }
let CFG = Object.assign({ minEnd: 20, trap: 5, maxSolve: 15, strategy: 'def', K: 10, cap2: 6, normal: { minLen: 1, maxLen: 3 }, brutal: { minLen: 1, maxLen: 5 } }, lsGet('wh_cfg_v2', {}));
let STRB = Math.max(0, Math.round(+lsGet('wh_strongb_v1', 3)) || 0);      // ekor kuat boleh punya paling banyak segini jawaban lawan yang menjebak balik

function buildStats() {
  ENDC = new Map(); STARTC = new Map(); scan_cache = {}; WSET = new Set(WORDS);
  for (let i = 0, wn = WORDS.length; i < wn; i++) {
    const w = WORDS[i], n = w.length, mx = n < STATL ? n : STATL;
    for (let L = 1; L <= mx; L++) {
      const e = w.slice(n - L);
      ENDC.set(e, (ENDC.get(e) || 0) + 1);
    }
  }
}
// hitungan tidak memasukkan kata yang sama persis dengan akhiran/awalannya (sama seperti 335/4 untuk "anus")
let WSET = new Set();
function localEndCount(s) {
  const self = WSET.has(s) ? 1 : 0;
  if (s.length <= STATL) return (ENDC.get(s) || 0) - self;
  const k = 'e' + s; if (k in scan_cache) return scan_cache[k];
  let c = 0;
  const sl = s.length, c1 = s.charCodeAt(sl - 1), c2 = sl > 1 ? s.charCodeAt(sl - 2) : -1;
  for (let i = 0, wn = WORDS.length; i < wn; i++) {
    const w = WORDS[i], wl = w.length;
    if (wl >= sl && w.charCodeAt(wl - 1) === c1 && (c2 < 0 || w.charCodeAt(wl - 2) === c2) && w.endsWith(s)) c++;
  }
  return (scan_cache[k] = c - self);
}
function localStartCount(s) {
  if (!s) return WORDS.length;
  const hit = STARTC.get(s);
  if (hit !== undefined) return hit;
  const lo = bsearchStart(s);
  const hi = bsearchStart(s.slice(0, -1) + String.fromCharCode(s.charCodeAt(s.length - 1) + 1));
  const c = hi - lo - (lo < hi && WORDS[lo] === s ? 1 : 0);
  STARTC.set(s, c);
  return c;
}
const BOT_STATS_KEY = 'wh_discord_candidates_v1';
let botStatsRevision = 0;
let botStats = lsGet(BOT_STATS_KEY, {}) || {};
function botCount(t, metric) {
  const count = Object.hasOwn(botStats, t) ? botStats[t]?.[metric] : undefined;
  return Number.isSafeInteger(count) && count >= 0 ? count : undefined;
}
const TRAP_METRIC_LABELS = {
  solveLocal: 'Solve Kamus', solveBot: 'Solve Bot', triggerLocal: 'Trigger Kamus', triggerBot: 'Trigger Bot'
};
function trapMetricValue(row, key) {
  const t = typeof row === 'string' ? row : row.t || row.s;
  if (key === 'solveLocal') return localStartCount(t);
  if (key === 'triggerLocal') return localEndCount(t);
  const metric = key === 'solveBot' ? 'sol' : 'trig';
  return row[metric] ?? row.row?.[metric] ?? botCount(t, metric) ?? null;
}
function compareTrapValues(x, y, dir) {
  return x === y ? 0 : x == null ? 1 : y == null ? -1 : x < y ? -dir : dir;
}
const SOLVE_STATUS_LABELS = { incomplete:'Solve Tidak Lengkap', complete:'Solve Lengkap', unchecked:'Solve Belum Dicek' };
function trapSolveStatus(t) {
  const bot = botCount(t, 'sol');
  return bot === undefined ? 'unchecked' : localStartCount(t) < bot ? 'incomplete' : 'complete';
}
const TRIGGER_STATUS_LABELS = { incomplete:'Trigger Belum Lengkap', complete:'Trigger Lengkap', unchecked:'Trigger Belum Dicek' };
function trapTriggerStatus(t, bot = botCount(t,'trig')) {
  return bot === undefined ? 'unchecked' : localEndCount(t) < bot ? 'incomplete' : 'complete';
}
function solveStatusFilter(handler, value = '', trigger = false, attrs = '') {
  return `<label>Status ${trigger ? 'Trigger' : 'Solve'}<select class="num" ${attrs}${handler ? ` onchange="${handler}"` : ''}><option value="">Semua</option>${Object.entries(trigger ? TRIGGER_STATUS_LABELS : SOLVE_STATUS_LABELS).map(([key,label]) =>
    `<option value="${key}"${key === value ? ' selected' : ''}>${label}</option>`).join('')}</select></label>`;
}
function trapCountLabel(prefix, metric, extra = '') {
  const localNum = metric === 'sol' ? localStartCount(prefix) : localEndCount(prefix);
  const botNum = botCount(prefix, metric);
  const local = localNum.toLocaleString('id-ID');
  const bot = botNum?.toLocaleString('id-ID');
  const label = metric === 'sol' ? 'Solve' : 'Trigger';
  if (botNum === undefined) {
    const tip = `${label} · Kamus: ${local} · Bot: belum ada data`;
    return `<span class="trap-count local-only" data-tip="${esc(tip + (extra ? '\n' + extra : ''))}">${local}</span>`;
  }
  if (botNum === localNum) {
    const tip = `${label} · Kamus & Bot sama: ${local}`;
    return `<span class="trap-count synced" data-tip="${esc(tip + (extra ? '\n' + extra : ''))}">${local}</span>`;
  }
  const tip = `${label} · Kamus: ${local} · Bot: ${bot}`;
  return `<span class="trap-count" data-tip="${esc(tip + (extra ? '\n' + extra : ''))}">${local} <small>(${bot})</small></span>`;
}
function startCount(t) { return botCount(t, 'sol') ?? localStartCount(t); }
function endCount(t) { return botCount(t, 'trig') ?? localEndCount(t); }
window.addEventListener('wh-discord-stats', () => {
  botStats = lsGet(BOT_STATS_KEY, {}) || {};
  botStatsRevision++;
  syncCaches();
  renderGroups();
  search();
  refreshDisc();
  if ($('blModal').style.display === 'flex') renderBl();
  if ($('researchList')) researchRender();
});
// ---- solve yang MASIH TERSISA: kata yang sudah terpakai di match mengurangi jumlah solve sebuah prefix.
// Kalau semua solve sebuah prefix habis, prefix itu jadi trap (lawan tidak bisa menjawab).
let USTART = new Map();
let answeredScans = null;
function answeredScanCount(prefix) {
  if (!answeredScans) {
    answeredScans = new Map();
    for (const e of AD.log) {
      if (e.answered) answeredScans.set(e.t, (answeredScans.get(e.t) || 0) + 1);
    }
  }
  return answeredScans.get(prefix) || 0;
}
function rebuildUsed() {
  USTART = new Map();
  for (const w of used) for (let L = 1; L <= STATL && L < w.length; L++) { const s = w.slice(0, L); USTART.set(s, (USTART.get(s) || 0) + 1); }
}
function localUsedSolves(t) {
  if (t.length <= STATL) return USTART.get(t) || 0;
  let count = 0;
  for (const w of used) if (w.length > t.length && w.startsWith(t)) count++;
  return count;
}
function solvesLeft(t) {
  const observed = AD.on ? answeredScanCount(t) : 0;
  const bot = botCount(t, 'sol');
  if (bot !== undefined) {
    return Math.max(0, bot - Math.max(localUsedSolves(t), observed));
  }
  let c;
  if (t.length <= STATL) c = startCount(t) - (USTART.get(t) || 0);
  else { c = startCount(t); for (const w of used) if (w.length > t.length && w.startsWith(t)) c--; }
  if (c < 1 && startCount(t) === 0 && (CONF[t] || 0) >= 1) c = 1;      // awalan yang pernah muncul tanpa satu pun solve lokal masih belum diketahui jumlahnya
  if (observed > 0 && c >= 1) c = Math.max(1, Math.min(c, startCount(t) - observed));
  return c;
}
const mySolvesLeft = t => Math.min(Math.max(solvesLeft(t), 0), localSolvesLeft(t));
// jumlah solve prefix `t` setelah kata `w` dipakai (w sendiri ikut menghabiskan solve kalau berawalan t)
const solvesAfter = (t, w) => solvesLeft(t) - (w.startsWith(t) && !used.has(w) ? 1 : 0);

// Awalan yang BISA dihadapi lawan dari sebuah kata = ekor 1..maks huruf (3 di Normal, 5 di Brutal)
// yang punya minimal 2 solve di kamus. Ekor dengan 0 atau 1 solve TIDAK PERNAH muncul di game: dilewati,
// game memakai ekor lain (mis. "nse" tanpa solve -> game pakai "ense", "se", atau "e").
// Jadi sebuah kata dinilai dari semua ekor yang valid:
//   semua aman -> aman | sebagian trap -> campuran | semua trap -> tidak direkomendasikan
const ignoredPrefix = t => startCount(t) === 1;
// ---- MODE ADAPTIF: kemunculan dan jawaban dicatat terpisah.
// Awalan yang solve-nya sisa <= 1 masuk grup "Adaptif" (paling atas, warna khusus). Kalau awalan muncul lagi padahal solve sudah 0,
// berarti ada yang mati karena trap itu: trap itu tidak akan muncul lagi, jadi dikeluarkan (ADS = trap yang sudah terpakai).
const ADC = '#e879f9', AD0C = '#c8cdd9', PREDC = '#ff5f7e';
const AD = Object.assign({ on: true, seen: {}, spent: [], log: [], off: 0, inf: true, im: 'count' }, lsGet('wh_adapt_v1', {}) || {});
AD.im = 'count';      // bawaan Eliminasi: Hitung Awalan Yang Berulang
if (AD.mgv !== 2) { AD.mg = {}; AD.mgv = 2; }      // pilihan Gabung/Pisah lama dibuat saat tombolnya belum jelas: direset sekali ke bawaan (semua tergabung)
const INF = { prev: '', beforePrev: '', ev: [], pending: new Map(), pvT: 0, cntT: 0 };      // ev = kejadian scan (awalan A lalu B) yang kandidat katanya lebih dari satu
if (!Array.isArray(AD.log)) AD.log = [];
AD.manual = Array.isArray(AD.manual) ? [...new Set(AD.manual.filter(t => typeof t === 'string' && /^[a-z]{1,7}$/.test(t)))] : [];
if (!Array.isArray(AD.lim)) AD.lim = [];
if (typeof AD.first !== 'string') AD.first = '';
const ADS = new Set(AD.spent || []);
// ---- KESEMPATAN TERAKHIR: trap yang sudah memakan korban SEKALI (tercatat 'spent' satu kali) masih bisa dipicu lagi lewat lempar koin
// (bisa kena trap, atau gagal dan hanya keluar satu huruf). Kena = kadaluarsa (spent kedua). Gagal tidak terbaca scan, jadi tetap tampil (pudar) sampai reset.
const isBrutal = () => GM === 'brutal' && !RANKED;      // Brutal: Trap dengan nol solve habis setelah satu pemicu terakhir.
let ADLK = null;
const adSpentInfo = () => {
  const b = isBrutal();
  if (ADLK && ADLK.n === AD.log.length && ADLK.o === (AD.off || 0) && ADLK.a === ADS.size && ADLK.b === b && ADLK.ranked === RANKED && ADLK.u === used.size) return ADLK;
  const c = {}; AD.log.forEach(e => { if (e && e.c === 'spent') c[e.t] = (c[e.t] || 0) + 1; });
  ADLK = {
    n: AD.log.length, o: AD.off || 0, a: ADS.size, b, ranked: RANKED, u: used.size,
    s: new Set(b || !RANKED ? [] : [...ADS].filter(t => c[t] === 1)),
    d: new Set([...ADS].filter(t => (c[t] || 0) >= (b || !RANKED ? 1 : 2)))
  };
  return ADLK;
};
const adLastSet = () => adSpentInfo().s;
const adDoneSet = () => adSpentInfo().d;
const adLast = t => ADS.has(t) && adLastSet().has(t);
const adDead = t => AD.on && adDoneSet().has(t);
// awalan yang pernah muncul di game (dicatat tiap scan OCR). Tidak dihapus oleh reset: ini pengetahuan permanen tentang game.
// ---- BAN: awalan yang diban (oleh kamu atau lawan) tidak akan muncul di match, jadi dikeluarkan dari kemungkinan awalan.
// Ban kamu bertahan antar game (preset ban di game); ban lawan dikosongkan saat reset.
const BAN_RANKS = [['bronze', 'Bronze', 1], ['silver', 'Silver', 2], ['gold', 'Gold', 3], ['platinum', 'Platinum', 4], ['diamond', 'Diamond', 5], ['legend', 'Legend', 6], ['mythic', 'Mythic', 8]];
let scannedBanPlayer = '';
const BAN = Object.assign({ meRank: 'legend', oppRank: 'legend', me: [], opp: [], def: [] }, lsGet('wh_bans_v1', {}) || {});
if (!Array.isArray(BAN.def)) BAN.def = [];
let BANSET = null;
const NOBAN = new Set();
const banSet = () => !rk() ? NOBAN : (BANSET || (BANSET = new Set([...BAN.me, ...BAN.opp].filter(Boolean))));      // mode Normal tidak punya ban
const BAN_SLOTS = 8;                       // jatah maksimal (Mythic); tidak semua kotak harus diisi
const banSlots = () => BAN_SLOTS;
let BAN_AREA = false;
function banSave() { BANSET = null; lsSet('wh_bans_v1', BAN); }
const CONF = Object.assign({}, lsGet('wh_conf_v1', {}) || {});
for (const t in AD.seen) CONF[t] = Math.max(CONF[t] || 0, AD.seen[t]);
let EVV = 0;      // naik tiap data kemunculan, prediksi, atau match berubah (supaya cache peluang dihitung ulang)
const confSave = () => { EVV++; lsSet('wh_conf_v1', CONF); };
try { localStorage.removeItem('wh_miss_v1'); localStorage.removeItem('wh_predhit_v1'); } catch (e) { }      // data lama (dihitung per scan) dihapus, sudah tidak dipakai
const PV = Object.assign({}, lsGet('wh_pv_v1', {}) || {});      // PV[t] = { o: berapa kali t jadi ekor yang mungkin muncul dari kata yang dimainkan, e: jumlah peluangnya, q: jumlah -ln(1-peluang), h: berapa kali benar muncul }
let EVOFF = false, PVPICK = null;      // EVOFF: hitung peluang dasar tanpa pengali bukti; PVPICK: kata terakhir yang kamu klik
const PV_NEED = -Math.log(0.05);      // data prediksi (jumlah -ln(1-peluang) tiap ronde) yang perlu terkumpul sebelum awalan bisa dinilai hampir pasti tidak muncul (peluang tidak muncul di bawah 5%)
function pvVerdict(t) {      // kekuatan prediksi satu awalan: 4 = muncul 2x atau lebih, 3 = sekali, 2 = belum muncul tapi datanya belum cukup, 1 = belum muncul padahal harusnya sudah (peluang tidak pernah muncul di bawah 5% kalau ia memang bisa spawn)
  const v = PV[t] || { o: 0, e: 0, q: 0, h: 0 }, n = Math.max(CONF[t] || 0, v.h), p0 = Math.exp(-v.q);
  return { lvl: n >= 2 ? 4 : n === 1 ? 3 : (v.o && p0 < 0.05 ? 1 : 2), n, o: v.o, h: v.h, e: v.e, q: v.q, p0 };
}
let PVC = { k: '', fc: [1, 1], m: new Map() };
const trapSeen = t => VALIDM.has(t) || (CONF[t] || 0) > 0;      // awalan yang pernah benar-benar muncul di scan atau ditandai valid
const endOk = (t, ec, rem) => ec >= CFG.minEnd || (trapSeen(t) && ec >= 1 && ec / Math.max(rem, 0.5) >= CFG.trap);      // awalan yang terbukti muncul boleh melewati Min. kata akhir asal rasionya tetap memenuhi syarat (Rasio minimal)
const pvIsTrap = t => endCount(t) >= CFG.minEnd && Math.max(solvesLeft(t), 0) <= CFG.maxSolve;
function pvCal(t) {      // pengali kalibrasi satu awalan dari data nyata: (muncul + prior) / (diharapkan + prior). Diharapkan dihitung dari peluang per panjang di pengaturan, jadi pengali ini menangkap bedanya tiap awalan (misal trap lebih jarang muncul dari bukan trap). Prior = kecenderungan kelasnya (trap atau bukan trap), supaya awalan yang datanya sedikit tidak melenceng
  const key = EVV + '|' + used.size;
  if (PVC.k !== key) { const H = [0, 0], E = [0, 0]; for (const k in PV) { if (k[0] === '_') continue; const v = PV[k]; if (!(v.o > 0)) continue; const c = pvIsTrap(k) ? 1 : 0; H[c] += v.h; E[c] += v.e; } PVC = { k: key, fc: [0, 1].map(c => Math.min(2.5, Math.max(0.3, (H[c] + 2) / (E[c] + 2)))), m: new Map() }; }
  let f = PVC.m.get(t); if (f !== undefined) return f;
  const v = PV[t] || { e: 0, h: 0 }; f = Math.min(3, Math.max(0.05, (v.h + 3 * PVC.fc[pvIsTrap(t) ? 1 : 0]) / (v.e + 3))); PVC.m.set(t, f); return f;
}
function pvRound(prev, v) {      // satu ronde: kata yang dimainkan (kata yang kamu klik, atau satu-satunya kandidat dari dua scan berurutan), peluang tiap ekornya, dan awalan yang benar-benar muncul sesudahnya
  if (!prev || !v || prev === v || INF.prev !== v || !WORDS.length) return;
  let w = '';
  if (PVPICK && Date.now() - PVPICK.t < 300000 && PVPICK.w.startsWith(prev) && PVPICK.w.endsWith(v)) w = PVPICK.w;
  if (!w) { const C = []; for (let i = bsearchStart(prev); i < WORDS.length && WORDS[i].startsWith(prev); i++) { const x = WORDS[i]; if (x !== prev && x.length >= prev.length && x.endsWith(v) && !used.has(x)) { C.push(x); if (C.length > 1) return; } } if (C.length === 1) w = C[0]; }
  PVPICK = null; if (!w) return;      // kata tidak diketahui: ronde ini tidak dihitung
  let tb; EVOFF = true; try { tb = tailBase(w); } finally { EVOFF = false; }
  tb.tails.forEach(x => { if (!x.ok || !(x.p > 0)) return; const e = PV[x.t] || (PV[x.t] = { o: 0, e: 0, q: 0, h: 0 }); e.o++; e.e += x.p; e.q += -Math.log(1 - Math.min(x.p, 0.95)); });
  (PV[v] || (PV[v] = { o: 0, e: 0, q: 0, h: 0 })).h++; PV._r = (PV._r || 0) + 1;
  EVV++; lsSet('wh_pv_v1', PV);
}
let CONF_LAST = { v: '', t: 0 };
function confSeen(v) {
  if (!v || v.length > 7) return;
  const now = Date.now(); if (CONF_LAST.v === v && now - CONF_LAST.t < 1500 && !adSelfLoop(v)) return; CONF_LAST = { v, t: now };
  CONF[v] = (CONF[v] || 0) + 1; confSave();
  if ($('blModal').style.display === 'flex' && BLT !== 'bl') renderBl();
}
const adSave = () => { ADLK = null; answeredScans = null; const logClean = (AD.log || []).map(e => e && e.img ? (({ img, ...rest }) => rest)(e) : e); lsSet('wh_adapt_v1', { mg: AD.mg || {}, on: AD.on, seen: AD.seen, manual: AD.manual, spent: [...ADS], log: logClean, ood: Array.isArray(AD.ood) ? AD.ood : [], note: Array.isArray(AD.note) ? AD.note : [], noteIds: Array.isArray(AD.noteIds) ? AD.noteIds : [], lim: Array.isArray(AD.lim) ? AD.lim : [], first: AD.first || '', player: AD.player || '', off: AD.off || 0, inf: AD.inf !== false, imv: 1, lay: AD.lay || null, mgv: AD.mgv || 2, at: AD.at || {}, im: AD.im === 'sure' ? 'sure' : 'count', sc: ['mine', 'valid'].includes(AD.sc) ? AD.sc : 'all' }); };
const adMerged = t => t[0] !== 'g' && (AD.mg && AD.mg[t] !== undefined ? !!AD.mg[t] : true);      // di sidebar, blok ini ikut kotak Adaptif paling atas (bawaan: ya)
function adMergeTog(t) { AD.mg = Object.assign({}, AD.mg || {}); AD.mg[t] = !adMerged(t); adSave(); renderAds(); adsFit(); renderGroups(); }
const localSolvesLeft = t => Math.max(0, localStartCount(t) - localUsedSolves(t));
function adSolvesLeft(t) {
  const rem = solvesLeft(t);
  return WORDS.length && botCount(t, 'sol') !== undefined ? Math.min(rem, localSolvesLeft(t)) : rem;
}
const adGi = t => { const r = adSolvesLeft(t); return r <= 0 || adLast(t) ? -1 : r === 1 ? -2 : r === 2 ? -3 : -4; };
// posisi tiap tingkat Adaptif di antara grupmu: nilai k = disisipkan sebelum grup ke-(k+1) (0 = paling atas); bisa diatur di pengaturan Match
const rkOf = m => m.rk !== undefined ? m.rk : m.gi;    // peringkat urutan: semua tingkat Adaptif (habis, sisa 1, 2, 3) selalu di atas grup #1, berurutan -4 sampai -1
const adSolveLimit = () => Math.min(3, CFG.maxSolve);
function adCanSpawn(t) {
  const bot = Object.hasOwn(botStats, t) ? botStats[t] : undefined;
  if (bot?.ok === false) return false;
  // Pakai total awal untuk membedakan awalan tanpa solve dan Trap yang solve-nya habis selama match.
  const total = Math.max(botCount(t, 'sol') ?? 0, localStartCount(t));
  return total >= 2 || (total === 1 && (bot?.ok === true || VALIDM.has(t)));
}
function adEligible(t, rem, ec, manual = false) {
  if (rem > adSolveLimit() || t.length > MAXLEN[GM] || BL.has(t) || banSet().has(t) || !adCanSpawn(t)) return false;
  const mine = GROUPS.some(g => !g.off && g.suffixes.includes(t));
  if (!manual && !mine && (AD.sc === 'mine' || (AD.sc === 'valid' && !trapSeen(t)))) return false;
  return mine || matchesTrapRules(t, ec, rem);
}
function adZeroSolveRisks() {
  if (!AD.on || !WORDS.length) return new Set();
  const banned = banSet();
  return new Set(AD.log.filter(({t, c}) => c === 'zero-risk' &&
    t.length <= MAXLEN[GM] && !ADS.has(t) && !BL.has(t) && !banned.has(t) &&
    localStartCount(t) === 0).map(({t}) => t));
}
function adList(includeManualOverride = true) {                                  // daftar awalan adaptif, urut: solve paling sedikit dulu, lalu akhiran terbanyak
  if (!AD.on) return [];
  const out = [], LS = adLastSet();
  // Kandidat berasal dari awalan yang tercatat atau ditambahkan manual.
  const keys = new Set([...Object.keys(AD.seen), ...AD.manual, ...ADS]);
  for (const t of keys) {
    const rem = adSolvesLeft(t);
    const manual = AD.manual.includes(t);
    const forced = includeManualOverride && manual;
    if (!forced && (capHit(t) || adDead(t) || rem > adSolveLimit())) continue;
    const ec = endCount(t);
    if (!forced && !adEligible(t, rem, ec, manual)) continue;
    out.push({ t, rem, ec, last: LS.has(t) });
  }
  out.sort((a, b) => a.rem - b.rem || (a.last ? 1 : 0) - (b.last ? 1 : 0) || b.ec - a.ec || (a.t < b.t ? -1 : 1));      // kesempatan terakhir di bawah trap habis biasa
  const active = out.map(x => x.t);
  if (!includeManualOverride) return active;
  const risks = adZeroSolveRisks();
  return [...risks, ...active.filter(t => !risks.has(t))];
}
function adDoneList() {      // trap yang sudah kelempar koinnya (spent >= 2x): tampil pudar di paling bawah kartu Adaptif, tetap nonaktif
  if (!AD.on) return [];
  const out = [];
  adDoneSet().forEach(t => {
    const rem = adSolvesLeft(t), ec = endCount(t);
    if (adEligible(t, rem, ec)) out.push({ t, ec });
  });
  out.sort((a, b) => b.ec - a.ec || (a.t < b.t ? -1 : 1));
  return out.map(x => x.t);
}
let AD_LAST = { v: '', t: 0 };
const adReal = t => botCount(t, 'sol') !== undefined || startCount(t) >= 2 || VALIDM.has(t) || (CONF[t] || 0) >= 1;      // awalan nyata: kamus punya 2 solve atau lebih, ditandai valid, atau sudah pernah muncul sebelumnya di scan (kamusmu bisa kurang lengkap, mis. nator)
function adApply(v) {
  if (BL.has(v)) return 'skip';
  if (WORDS.length && v.length <= MAXLEN[GM] && !banSet().has(v) && localStartCount(v) === 0) return 'zero-risk';
  if (!adCanSpawn(v)) return 'skip';
  const brutal = isBrutal();
  const rem = brutal && botCount(v, 'sol') === 0 ? localSolvesLeft(v) : solvesLeft(v);
  if (rem <= 0 && (brutal || (AD.seen[v] || 0) > 0 || ADS.has(v))) {
    ADS.add(v);
    return 'spent';
  }
  AD.seen[v] = (AD.seen[v] || 0) + 1; return 'seen';
}
function adUndoEffect(e) {
  if (e.c === 'seen') { AD.seen[e.t] = (AD.seen[e.t] || 1) - 1; if (AD.seen[e.t] <= 0) delete AD.seen[e.t]; }
  else if (e.c === 'spent' && !AD.log.some(x => x !== e && x.t === e.t && x.c === 'spent')) ADS.delete(e.t);
}
const adSelfLoop = v => !!(v && PVPICK && PVPICK.t >= AD_LAST.t && PVPICK.w.startsWith(v) && PVPICK.w.endsWith(v));
const adIsDup = v => !!v && AD_LAST.v === v && Date.now() - AD_LAST.t < 1500 && !adSelfLoop(v);
function adRecordAnswer(entry, next, minimumPickTime) {
  if (!entry) return;
  const prev = entry.t;
  const pick = PVPICK;
  const chosen = pick && pick.t >= minimumPickTime && used.has(pick.w) &&
    pick.w.length > prev.length && pick.w.startsWith(prev) && pick.w.endsWith(next);
  entry.answered = entry.c === 'seen' && Boolean(chosen || (prev !== next && linked(prev, next, true)));
  answeredScans = null;
}
function scanEvidence(reading) {
  return {raw:clean(reading.prefix || ''), alternatives:(reading.alts || []).slice(0,5).map(clean),
    confidence:reading.conf ?? null, minConfidence:reading.min_conf ?? null, agreement:reading.agree ?? null,
    stage:reading.deep ? 'deep' : reading.replace ? 'correction' : reading.type === 'ocr_repeat_verified' ? 'repeat' : 'fast'};
}
function adSeen(v, samePromptWord = '', reading) {
  if (!v || (!samePromptWord && adIsDup(v))) return false;
  const prevE = AD.log.at(-1);
  adRecordAnswer(prevE, v, AD_LAST.t);
  if (samePromptWord && prevE?.c === 'seen') prevE.answered = true;
  AD_LAST = { v, t: Date.now() };   // scan ganda dalam 1,5 dtk diabaikan agar tidak salah menghapus kata
  const c = AD.on ? adApply(v) : 'off';
  AD.log.push({ t: v, c, ...(reading ? {ocr:scanEvidence(reading)} : {}), scannedAt: AD_LAST.t, initialSolve: AD.log.find(e => e.t === v)?.initialSolve ?? startCount(v) }); if (AD.log.length > 500) { AD.log.shift(); AD.off = (AD.off || 0) + 1; }
  clearTimeout(INF.cntT);
  if (AD.inf !== false && AD.im === 'count' && prevE?.answered) INF.cntT = setTimeout(() => infCountRun(prevE.t), 350);
  adSave(); if ($('adModal').style.display === 'flex') renderAd();
  return true;
}
function adReset() { AD.seen = {}; AD.manual = []; ADS.clear(); AD.log = []; AD.ood = []; AD.note = []; AD.noteIds = []; AD.lim = []; AD.first = ''; AD.player = ''; scannedBanPlayer = ''; AD.off = 0; INF.prev = ''; INF.beforePrev = ''; INF.pending.forEach(timer => clearTimeout(timer)); INF.pending.clear(); clearTimeout(INF.pvT); clearTimeout(INF.cntT); AD_LAST = { v: '', t: 0 }; adSave(); NOTE_PIN_ON = false; try { matchNoteSync(); } catch (_) { } }
// ================================ Match: simpan hasil sebelum direset ================================
// ban hanya ada di mode Ranked; match Normal/Brutal dianggap tanpa ban walau tersimpan dengan ban sisa
const msBans = m => (m.gm || 'ranked') === 'ranked' ? { me: (m.bans && m.bans.me) || [], opp: (m.bans && m.bans.opp) || [] } : { me: [], opp: [] };
const msRl = m => [5, 6, 7].includes(+m.rl) ? +m.rl : 0;      // 0 = match Ranked lama tanpa data tingkat
const msModeLbl = m => ({ normal: 'Normal', brutal: 'Brutal' }[m.gm] || ((m.gm || 'ranked') === 'ranked' ? (msRl(m) ? `(${msRl(m)}) Ranked` : 'Ranked') : (m.gm || '—')));
const msModeCol = m => ({ normal: '#ffcc44', brutal: '#ff9f43' }[m.gm] || ({ 5: '#ff5f7e', 6: '#d56bff', 7: '#ff3b3b' }[msRl(m)] || '#ff5f7e'));
const MS_BOTS = ['Easy', 'Medium', 'Hard', 'Expert', 'Impossible'];
const msBotName = level => 'Bot (' + level + ')';
function msOppNorm(value) {
  const name = String(value || '').trim();
  const difficulty = /^bot[ _(-]+(easy|medium|hard|expert|impossible)\)?$/i.exec(name)?.[1].toLowerCase();
  const level = MS_BOTS.find(item => item.toLowerCase() === difficulty);
  return level ? msBotName(level) : name.toLowerCase();
}
const msPlayerCount = value => Number.isInteger(Number(value)) && Number(value) >= 2 && Number(value) <= 8 ? Number(value) : 2;
const MS_TABLES = [['2', 'Meja 2'], ['4', 'Meja 4'], ['8', 'Meja 8'], ['team', 'Meja Tim']];
const msTableOf = m => MS_TABLES.some(([key]) => key === m?.table) ? m.table :
  msPlayerCount(m?.players) <= 2 ? '2' : msPlayerCount(m?.players) <= 4 ? '4' : '8';
const msNamesFromInput = value => value.trim().toLowerCase().split(/[\s,]+/).filter(Boolean);
const msBotInput = value => /^bot(?:$|[ _(-])/i.test(value.trim());
const msAllowsBot = () => !MSMODE.startsWith('ranked') && $('msPlayers').dataset.value === '2';
function msSetPlayers(value) {
  const row = $('msPlayers');
  row.dataset.value = value;
  const ranked = MSMODE.startsWith('ranked'), team = !ranked && value === 'team';
  $('msTableField').hidden = ranked;
  $('msMateField').hidden = !team;
  $('msOppLabel').textContent = team ? 'Tim Musuh' : 'Lawan';
  $('msOpp').placeholder = team ? 'Maks. 2 username' : !ranked && value !== '2' ? 'Maks. ' + value + ' username' : 'Username lawan';
  for (const button of row.children) {
    const selected = button.dataset.table === value;
    button.classList.toggle('active', selected);
    button.setAttribute('aria-pressed', String(selected));
  }
  msSug();
}
let MATCHES = lsGet('wh_matches_v1', []) || [], ADMAIN = 'store', MSEDIT = '', MSRES = '', MSFIRST = '';
const msPersist = () => { EVV++; lsSet('wh_matches_v1', MATCHES); };
if (MATCHES.some(m => m && m.opp && m.opp !== msOppNorm(m.opp))) { MATCHES.forEach(m => { if (m && m.opp) m.opp = msOppNorm(m.opp); }); msPersist(); }
const MSF = { q: '', res: '', mode: '', banMe: new Set(), banOpp: new Set(), open: '', words: new Set(), scans: new Set() };
const msDate = ts => { try { return new Date(ts).toLocaleString('id-ID', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }); } catch (e) { return ''; } };
function msArchiveCount() {
  const selected = MATCHES.filter(match => MSSEL.has(match.id)).length;
  const total = MATCHES.length.toLocaleString('id-ID');
  return selected ? selected.toLocaleString('id-ID') + '/' + total : total;
}
function msTop() {
  const el = $('adTop'); if (!el) return;
  el.innerHTML = `<div class="seg" style="display:flex;flex:1"><button type="button" class="dbt${ADMAIN !== 'inbox' ? ' active' : ''}" onclick="msMain('store')">Arsip <b id="msArchiveCount">${msArchiveCount()}</b></button><button type="button" class="dbt${ADMAIN === 'inbox' ? ' active' : ''}" onclick="msMain('inbox')">Inbox <b>${MATCH_INBOX.length}</b></button></div>`;
  $('adSaveMatch').title = 'Simpan match (' + (SC.savematch || 'Alt+S') + ')';
  const ps = $('adSet'); if (ps) { ps.style.display = 'none'; ps.innerHTML = ''; }
}
const AD_TOK = ['a-1', 'a-2', 'a-3', 'a-4'];
const AD_NAME = { 'a-1': 'Trap Habis', 'a-2': 'Sisa 1', 'a-3': 'Sisa 2', 'a-4': 'Sisa 3' };
const AD_DESC = { 'a-1': 'Solve awalan ini sudah habis, lawan tidak punya jawaban.', 'a-2': 'Tinggal 1 solve untuk awalan ini.', 'a-3': 'Tinggal 2 solve untuk awalan ini.', 'a-4': 'Tinggal 3 solve untuk awalan ini.' };
function adLayout() {      // urutan blok: token a-1..a-4 (Adaptif) dan g0.. (grup, selalu berurutan, tidak bisa dipindah)
  const G = GROUPS.length, grp = Array.from({ length: G }, (_, i) => 'g' + i);
  let lay = Array.isArray(AD.lay) ? AD.lay.filter(t => /^(a-[1-4]|g\d+)$/.test(t)) : null;
  if (lay && AD_TOK.every(t => lay.filter(x => x === t).length === 1) && JSON.stringify(lay.filter(t => t[0] === 'g')) === JSON.stringify(grp)) return lay;
  const slots = {}; let gs = 0, ord = AD_TOK.slice();
  if (Array.isArray(AD.lay)) { ord = AD.lay.filter(t => AD_TOK.includes(t)); AD_TOK.forEach(t => { if (!ord.includes(t)) ord.push(t); }); AD.lay.forEach(t => { if (t[0] === 'g') gs++; else if (AD_TOK.includes(t)) slots[t] = Math.min(gs, G); }); }
  const out = []; for (let k = 0; k <= G; k++) { ord.filter(t => (slots[t] || 0) === k).forEach(t => out.push(t)); if (k < G) out.push('g' + k); }
  return out;
}
function adRk(g) {      // peringkat urutan: slot k = disisipkan sebelum grup ke-(k+1); beberapa blok di slot yang sama berurutan tipis
  const lay = adLayout(), idx = lay.indexOf('a' + g); if (idx < 0) return -0.5 + (-1 - g) * 0.01;
  const slot = lay.slice(0, idx).filter(t => t[0] === 'g').length; let sub = 0; for (let i = idx - 1; i >= 0 && lay[i][0] === 'a'; i--) sub++;
  return slot - 0.5 + sub * 0.01;
}
function closeAds() { closeView(); }
function adsFit() {}      // pemotongan elipsis kini murni lewat CSS (#adsBody .adb small.adws) tanpa layout reflow
addEventListener('resize', () => { if ($('viewModal').style.display === 'flex') adsFit(); });
function adSetTog() { openView('match'); }
function adsRefresh() { if ($('viewModal').style.display === 'flex') { renderAds(); adsFit(); } }
let _adLayTmr = 0;
function adLaySave(lay) {
  AD.lay = lay; adSave(); renderAds();
  clearTimeout(_adLayTmr);
  _adLayTmr = setTimeout(() => { renderGroups(); search(); }, 120);
}
function adMove(t, d) {      // geser di antara blok yang tampil terpisah (blok yang digabung tidak ikut)
  const lay = adLayout().slice(), vis = lay.filter(x => !adMerged(x)), vi = vis.indexOf(t), vj = vi + d; if (vi < 0 || vj < 0 || vj >= vis.length) return;
  const i = lay.indexOf(t), j = lay.indexOf(vis[vj]); [lay[i], lay[j]] = [lay[j], lay[i]]; adLaySave(lay);
}
let ADRAG = '';
function cmpTable() {
  const items = adLayout().filter(t => t[0] === 'g' || AD.on).map(t => { const k = t[0] === 'g' ? +t.slice(1) : 0; return { t, nm: t[0] === 'g' ? '#' + (k + 1) + ' ' + esc(GROUPS[k].name || 'Tanpa nama') : AD_NAME[t], col: t[0] === 'g' ? gcolor(k) : (t === 'a-1' ? AD0C : ADC) }; });
  const cell = it => it ? `<td><div class="cmpc"><b style="color:${it.col}">${it.nm}</b><div class="kin"><input class="num" type="number" min="0" placeholder="${CMP.def}" value="${CMP.lim[it.t] === undefined ? '' : CMP.lim[it.t]}" onchange="cmpLim('${it.t}',this.value)"><span>kata</span></div></div></td>` : '<td></td>';
  let rows = ''; for (let i = 0; i < items.length; i += 2) { const pr = items.slice(i, i + 2); rows += `<tr>${cell(pr[0])}${cell(pr[1])}</tr>`; }
  return `<table class="bltab mst cmpt"><colgroup><col style="width:50%"><col style="width:50%"></colgroup><tbody><tr><td colspan="2"><div class="cmpc"><div><b>Batas Bawaan</b><small>Jumlah kata yang tampil per blok. 0 = semua.</small></div><div class="kin"><input class="num" type="number" min="0" value="${CMP.def}" onchange="cmpDef(this.value)"><span>kata</span></div></div></td></tr><tr><td colspan="2"><div class="cmpc"><div><b>Jatah per Trap</b><small>Maks. kata per trap (jika grup >2 trap). 0 = semua.</small></div><div class="kin"><input class="num" type="number" min="0" value="${CMP.pdef}" onchange="cmpPdef(this.value)"><span>kata</span></div></div></td></tr>${rows}</tbody></table>`;
}
function renderAds() {
  const b = $('adsBody'); if (!b) return;
  const inf = AD.inf !== false, sc = ['mine', 'valid'].includes(AD.sc) ? AD.sc : 'all';
  const toggle = (on, fn, title) => `<input type="checkbox" aria-label="${title}"${on ? ' checked' : ''} onchange="${fn}">`;
  const head = (title, detail, on, fn, id) => id
    ? `<div class="adsh2 game-acc-head"><div class="acct" onclick="accTog('${id}')"><b>${title}</b><small>${detail}</small></div>
      ${toggle(on, fn, title)}<button class="choice-chevron" type="button" onclick="accTog('${id}')" aria-label="Rincian ${title}"><span class="ms chev">expand_more</span></button></div>`
    : `<label class="adsh2 choice-row">${toggle(on, fn, title)}<span><b>${title}</b><small>${detail}</small></span></label>`;
  const lay = adLayout();
  const vis = lay.filter(t => !adMerged(t)), mj = lay.filter(t => adMerged(t));
  const blk1 = t => {
    if (t[0] === 'g') { const g = GROUPS[+t.slice(1)], k = +t.slice(1); return `<div class="adb fix" data-t="${t}" style="--c:${gcolor(k)}"><span class="adnum">#${k + 1}</span><div><b style="color:${gcolor(k)}">${g.name ? esc(g.name) : 'Tanpa nama'}</b><small class="adws" data-w="${esc(g.suffixes.join('|'))}">${g.suffixes.slice(0, 12).map(esc).join(', ') || 'kosong'}</small></div></div>`; }
    const c = t === 'a-1' ? AD0C : ADC, m = adMerged(t), i = vis.indexOf(t);
    const pill = `<button type="button" class="adpill${m ? ' on' : ''}" onclick="event.stopPropagation();adMergeTog('${t}')" data-tip="${m ? 'Gabung dengan blok Adaptif lain. Klik untuk memisah.' : 'Kotak sendiri. Klik untuk gabung ke Adaptif teratas.'} Hasil pencarian tetap mengikuti Posisi.">${m ? 'Pisah' : 'Gabung'}</button>`;
    const ud = m ? '' : `<span class="adud"><button type="button" onclick="adMove('${t}',-1)" aria-label="Naik"${i === 0 ? ' disabled' : ''}><span class="ms">keyboard_arrow_up</span></button><button type="button" onclick="adMove('${t}',1)" aria-label="Turun"${i === vis.length - 1 ? ' disabled' : ''}><span class="ms">keyboard_arrow_down</span></button></span>`;
    return `<div class="adb ab${t.slice(2)}${m ? ' mj' : ''}"${m ? '' : ' draggable="true"'} data-t="${t}" style="--c:${c}">${m ? '' : '<span class="ms">drag_indicator</span>'}<div><b>${AD_NAME[t]}</b><small>${AD_DESC[t]}</small></div>${ud}${pill}</div>`;
  };
  const blocks = (mj.length ? `<div class="adjoin" style="--c:${ADC}">${mj.map(blk1).join('')}</div>` : '') + vis.map(blk1).join('');
  b.innerHTML = `${AD.on ? `<section class="adsx accp" data-acc="pos"><div class="adsh2 game-acc-head"><div class="acct" onclick="accTog('pos')"><b>Posisi</b><small>Seret blok Adaptif di antara grupmu (grup tetap statis).</small></div><button type="button" class="choice-chevron" onclick="accTog('pos')" aria-label="Rincian Posisi"><span class="ms chev">expand_more</span></button></div><div class="adlay accb" id="adLay">${blocks}</div></section>` : ''}
    <section class="adsx accp" data-acc="ada">${head('Mode Adaptif', 'Trap hampir habis naik ke grup Adaptif.', AD.on, 'adToggle()', 'ada')}
    ${AD.on ? `<div class="adopts accb"><div class="adolab">Cakupan Trap</div>${settingChoiceTable('adapt-scope', sc, [
      ['mine', 'Hanya Trap di Grupku', 'Tampilkan trap yang sudah ada di grupmu.'],
      ['valid', 'Sertakan Trap Valid', 'Sertakan trap valid di luar grupmu.'],
      ['all', 'Semua Trap', 'Sertakan juga trap di luar grup yang belum divalidasi.']
    ], 'adSc(this.value)')}
      <div class="adolab">Opsi Lainnya</div>
      <div class="adsub choice-table">
        ${head('Eliminasi Kata Terpakai', 'Tandai kata terpakai dari scan berurutan.', inf, 'adInfToggle()')}
        ${head('Peringatan Trap Balik', 'Pindahkan jawaban yang berisiko dibalas trap ke Trap Barusan / Trap Lain.', BNC, 'bncToggle()')}
      </div></div>` : ''}</section>
    <section class="adsx accp" data-acc="cmp">${head('Mode Compact', 'Batasi kata yang tampil per grup dan blok Adaptif.', CMP.on, 'cmpToggle()', 'cmp')}
    ${CMP.on ? `<div class="adopts accb">${cmpTable()}</div>` : ''}</section>`;
  accApply();
}
(function () {      // seret blok Adaptif untuk mengatur posisinya
  const blk = e => e.target.closest && e.target.closest('#adLay .adb');
  document.addEventListener('dragstart', e => { const r = blk(e); if (!r || !r.dataset.t) { return; } ADRAG = r.dataset.t; r.classList.add('drag'); e.dataTransfer.effectAllowed = 'move'; try { e.dataTransfer.setData('text/plain', ADRAG); } catch (x) { } });
  document.addEventListener('dragover', e => {
    if (!ADRAG) return; const r = blk(e); if (!r) return; if (r.dataset.t === ADRAG) return; e.preventDefault();
    const bx = r.getBoundingClientRect(), after = e.clientY > bx.top + bx.height / 2;
    document.querySelectorAll('#adLay .adb').forEach(x => x.classList.remove('dropb', 'dropa')); r.classList.add(after ? 'dropa' : 'dropb');
  });
  document.addEventListener('drop', e => {
    if (!ADRAG) return; const r = blk(e); if (!r) { ADRAG = ''; return; } e.preventDefault();
    const lay = adLayout(), bx = r.getBoundingClientRect(), after = e.clientY > bx.top + bx.height / 2, tok = r.dataset.t;
    const from = lay.indexOf(ADRAG); ADRAG = ''; if (from < 0 || tok === undefined || tok === lay[from]) { renderAds(); return; }
    const out = lay.filter(t => t !== lay[from]), at = out.indexOf(tok) + (after ? 1 : 0); out.splice(at, 0, lay[from]); adLaySave(out);
  });
  document.addEventListener('dragend', () => { ADRAG = ''; document.querySelectorAll('#adLay .adb').forEach(x => x.classList.remove('drag', 'dropb', 'dropa')); });
})();
function adSc(v) { AD.sc = v; adSave(); renderAd(); renderGroups(); search(); }
let ADSET = false;
function msMain(t) { ADMAIN = t; renderAd(); }
const msRank = () => (typeof rk === 'function' && rk()) ? 'ranked' : GM;
let MS_RESET = false, MS_INBOX_ID = '', MS_REVIEW_RETURN = null;
let MATCH_INBOX = lsGet('wh_match_inbox_v1', []) || [];
const storeInbox = () => lsSet('wh_match_inbox_v1', MATCH_INBOX);
if (MATCH_INBOX.some(({match}) => match?.opp && msOppNorm(match.opp) !== match.opp)) {
  MATCH_INBOX.forEach(({match}) => { if (match?.opp) match.opp = msOppNorm(match.opp); });
  storeInbox();
}
function msOpenSave(id, reset = false, inbox = null) {
  MS_RESET = reset;
  MS_INBOX_ID = inbox?.id || '';
  MSEDIT = id || ''; const m = inbox?.match || (id ? MATCHES.find(x => x.id === id) : null);
  $('msSkipSave').hidden = !!(id || inbox || (!reset && !matchInProgress()));
  $('msSaveInbox').hidden = !!(id || inbox);
  $('msModal').classList.toggle('match-inbox-review', !!inbox);
  $('msTitle').textContent = id ? 'Ubah Match' : inbox ? 'Tinjau Match Inbox' : 'Simpan Game?';
  const playersRow = $('msPlayers');
  if (!playersRow.childElementCount) playersRow.innerHTML = MS_TABLES.map(([key,label]) =>
    `<button type="button" class="dbt" data-table="${key}" onclick="msSetPlayers(this.dataset.table)">${label}</button>`).join('');
  playersRow.dataset.value = msTableOf(m);
  $('msMate').value = m?.teammate || '';
  $('msBanMe').value = (m?.bans?.me || []).join(' ');
  $('msBanOpp').value = (m?.bans?.opp || []).join(' ');
  $('msOpp').value = m ? msOppNorm(m.opp) : msOppNorm(AD.player); $('msDesc').value = m ? m.desc : (AD.note || []).join('\n'); $('msReplay').value = m ? m.replay : ''; MSRES = m ? m.res : ''; MSFIRST = m ? (m.first || '') : (AD.first || ''); MSMODE = m ? ((m.gm || 'ranked') === 'ranked' ? (msRl(m) ? 'ranked' + msRl(m) : 'ranked') : m.gm) : (msRank() === 'ranked' ? 'ranked' + LEN : msRank()); msResRender(); msFirstRender(); msModeRender(); MSSNAP = msSnap();
  if (!id) {
    $('msReview').append($('oodReview'));
    oodPrepare(inbox ? inbox.words : oodPending(), inbox ? inbox.traps : trapPending(), inbox ? inbox.research : matchResearch());
  }
  $('msDetails').open = true;
  msAoUnkRender();
  syncMatchReviewDock();
  $('msModal').style.display = 'flex';
  $('msSaveBody').scrollTop = 0;
  msSug();
  setTimeout(() => $('msOpp').focus({ preventScroll: true }), 30);
}
// saran nama lawan: muncul di bawah kolom seiring mengetik, diurutkan dari yang paling sering dilawan, lengkap dengan jumlah match
function msNames() { const c = new Map(); MATCHES.forEach((m, i) => { const n = msOppNorm(m.opp); if (!n) return; const e = c.get(n) || { n, c: 0, i }; e.c++; c.set(n, e); }); return [...c.values()].sort((a, b) => b.c - a.c || a.i - b.i); }
function msSug() {
  const el = $('msOpp'), box = $('msSug'); if (!el || !box) return;
  const v = el.value.trim().toLowerCase(); if (!v || (!MSMODE.startsWith('ranked') && $('msPlayers').dataset.value !== '2')) { box.innerHTML = ''; return; }
  const m = msNames().filter(e => (msAllowsBot() || !msBotInput(e.n)) && (msBotInput(e.n) || msNamesFromInput(e.n).length === 1) && e.n.toLowerCase().includes(v) && e.n.toLowerCase() !== v);
  if (msAllowsBot() && msBotInput(v)) {
    const query = v.replace(/[^a-z]/g, '');
    const bots = MS_BOTS.map(msBotName).filter(name => name.toLowerCase() !== v && name.toLowerCase().replace(/[^a-z]/g, '').startsWith(query));
    const counts = new Map(m.map(({n,c}) => [n,c]));
    const other = m.filter(entry => !bots.includes(entry.n));
    m.splice(0, m.length, ...bots.map(n => ({n,c:counts.get(n) || 0})), ...other);
  }
  box.innerHTML = m.slice(0, 6).map(e => `<button type="button" class="mssg" data-n="${esc(e.n)}" onclick="msPickOpp(this.dataset.n)"><span>${esc(e.n)}</span><small>${e.c ? e.c.toLocaleString('id-ID') + ' match' : 'AI'}</small></button>`).join('');
}
function msPickOpp(n) { const el = $('msOpp'); el.value = msOppNorm(n); msSug(); el.focus(); }
function msOppInput() { const el = $('msOpp'), lo = /^bot(?:$|[ _(-])/i.test(el.value.trim()) ? el.value : el.value.toLowerCase(); if (el.value !== lo) { const s = el.selectionStart, e = el.selectionEnd; el.value = lo; try { el.setSelectionRange(s, e); } catch (_) { } } msSug(); }
function msOppKey(e) { if (e.key === 'Enter') msSubmit(); }
let MSMODE = 'normal';
const MSMODES = [['normal', 'Normal', '#ffcc44'], ['brutal', 'Brutal', '#ff9f43'], ['ranked5', 'Ranked (5)', '#ff5f7e'], ['ranked6', 'Ranked (6)', '#d56bff'], ['ranked7', 'Ranked (7)', '#ff3b3b']];
function msModeRender() {
  const option = MSMODES.find(x => x[0] === MSMODE) || (MSMODE === 'ranked' ? ['ranked', 'Ranked', '#ff5f7e'] : MSMODES[0]);
  $('msModeBtn').innerHTML = `<span style="color:${option[2]}">${option[1]}</span><span class="ms">expand_more</span>`;
  $('msEditBans').hidden = !MSEDIT || !MSMODE.startsWith('ranked');
  msSetPlayers($('msPlayers').dataset.value || '2');
}
function msModeMenu(ev) {
  const ck = on => `<span class="ms" style="margin-left:auto;width:16px;margin-right:-4px;font-size:16px;color:currentColor">${on ? 'check' : ''}</span>`;
  showMenu(ev, MSMODES.map(o => ({ t: `<span style="margin-right:22px">${o[1]}</span>${ck(o[0] === MSMODE)}`, fn: `MSMODE='${o[0]}';msModeRender()`, cls: o[0] === MSMODE ? 'on' : '', oc: o[2] })), { left: true, gap: 8, compact: true });
}
function msResRender() {
  $('msRes').innerHTML = [['win', 'Win'], ['lose', 'Lose'], ['', 'Unknown']].map(([v, l]) => `<button type="button" class="dbt${MSRES === v ? ' active' : ''}${v === 'win' ? ' g' : v === 'lose' ? ' r' : ' u'}" onclick="MSRES='${v}';msResRender();msAoUnkRender()">${l}</button>`).join('');
}
function msFirstRender() {      // Unknown (bawaan) = giliran dihitung otomatis dari hasil
  $('msFirst').innerHTML = [['me', 'Aku'], ['opp', 'Lawan'], ['', 'Unknown']].map(([v, l]) => `<button type="button" class="dbt${MSFIRST === v ? ' active' : ''}${v === '' ? ' u' : ''}" onclick="MSFIRST='${v}';msFirstRender();msAoUnkRender()">${l}</button>`).join('');
}
const msSnap = () => JSON.stringify([$('msOpp').value, $('msMate').value, $('msPlayers').dataset.value, $('msDesc').value, $('msReplay').value, MSRES, MSFIRST, MSMODE, ...(MSEDIT ? [$('msBanMe').value, $('msBanOpp').value] : [])]);
const msParseBans = value => [...new Set(value.toLowerCase().split(/[^a-z]+/).filter(Boolean).map(word => word.slice(0, 8)))].slice(0, BAN_SLOTS);
let MSSNAP = '';
function msTryClose() {
  const review = $('oodReview').parentElement === $('msReview');
  const dirty = msSnap() !== MSSNAP || (review && (OOD_UI.actions.size || OOD_UI.addWords.size));
  if ($('msModal').style.display === 'flex' && dirty) {
    if (!$('matchDiscard').open) $('matchDiscard').showModal();
    return false;
  }
  msClose();
  return true;
}

let matchReviewDock = null;
function syncMatchReviewDock() {
  if (matchReviewDock) {
    const {actions, anchor, sections} = matchReviewDock;
    for (const [section,placeholder] of sections) placeholder.replaceWith(section);
    anchor.replaceWith(actions);
    matchReviewDock = null;
  }
  if ($('oodReview').parentElement !== $('msReview')) return;
  const actions = $('oodTrapSection').open ? $('oodTrapActionDock') :
    $('oodWordSection').open ? $('oodWordPane').querySelector('.bulk-action-row') :
    $('oodResearchSection').open ? $('oodResearchDock') : null;
  if (!actions) return;
  const anchor = document.createComment('match review actions');
  actions.before(anchor);
  $('msReviewActionDock').append(actions);
  const sections = [];
  const following = actions === $('oodTrapActionDock') ? ['oodResearchSection'] :
    $('oodWordSection').open ? ['oodTrapSection','oodResearchSection'] : [];
  for (const id of following) {
    const section = $(id);
    if (section.hidden) continue;
    const placeholder = document.createComment('match review following section');
    section.before(placeholder);
    $('msReviewActionDock').append(section);
    sections.push([section,placeholder]);
  }
  matchReviewDock = {actions,anchor,sections};
}
for (const id of ['oodWordSection','oodTrapSection','oodResearchSection']) {
  $(id).addEventListener('toggle',syncMatchReviewDock);
}
function msClose() {
  if ($('matchDiscard').open) $('matchDiscard').close();
  $('msModal').style.display = 'none';
  if ($('oodReview').parentElement === $('msReview')) $('oodReviewHome').append($('oodReview'));
  syncMatchReviewDock();
  const previous = MS_REVIEW_RETURN;
  MS_RESET = false; MS_INBOX_ID = ''; MS_REVIEW_RETURN = null;
  if (previous) {
    inboxOpen('match');
    $('inboxBody').scrollTop = previous.scroll;
    $('inboxBody').querySelector('button[data-id="' + CSS.escape(previous.id) + '"]')?.focus({preventScroll:true});
  }
}
function msSubmit(toInbox = false) {
  const reset = MS_RESET, inbox = MATCH_INBOX.find(x => x.id === MS_INBOX_ID);
  const ranked = MSMODE.startsWith('ranked');
  const table = ranked ? '2' : $('msPlayers').dataset.value;
  const players = table === 'team' ? 4 : Number(table);
  const mate = table === 'team' ? msNamesFromInput($('msMate').value) : [];
  const input = $('msOpp').value;
  const isBot = msBotInput(input);
  const opponents = isBot && msAllowsBot() ? [msOppNorm(input)] : msNamesFromInput(input);
  const limit = table === 'team' ? 2 : table === '2' ? 1 : players;
  if (opponents.length > limit || mate.length > 1 || (!msAllowsBot() && (isBot || [...opponents, ...mate].some(name => name === 'bot')))) {
    toast(mate.length > 1 ? 'Timku menerima maksimal satu rekan.' : !msAllowsBot() &&
      (isBot || [...opponents, ...mate].includes('bot')) ? 'Bot hanya tersedia di Meja 2.' : `Masukkan maksimal ${limit} nama lawan.`);
    return;
  }
  const roster = { opp: opponents.join(', '), table, players, teammate: mate[0] || '' };
  const { opp } = roster;
  const desc = $('msDesc').value.trim(), replay = $('msReplay').value.trim(), wasEdit = !!MSEDIT;
  if (MSEDIT) {
    const m = MATCHES.find(x => x.id === MSEDIT);
    if (m) {
      const ranked = MSMODE.startsWith('ranked'), length = +MSMODE.slice(6);
      Object.assign(m, { ...roster, res: MSRES, gm: ranked ? 'ranked' : MSMODE, desc, replay });
      if (ranked && length) m.rl = length;
      else delete m.rl;
      if (ranked) m.bans = { me: msParseBans($('msBanMe').value), opp: msParseBans($('msBanOpp').value) };
      if (MSFIRST) {
        if (m.first !== MSFIRST) delete m.firstAuto;
        m.first = MSFIRST;
      } else {
        delete m.first;
        delete m.firstAuto;
      }
      if (m.firstAuto) {
        const predicted = msPredFirst(m);
        if (predicted) m.first = predicted;
      }
    }
  } else {
    const match = inbox ? { ...inbox.match } : {
      id: 'm' + Date.now().toString(36), ts: new Date().toISOString(),
      log: (AD.log || []).map(e => ({ t: e.t, c: e.c, ...(e.w ? { w: e.w } : {}), ...(e.ocr ? { ocr: e.ocr } : {}), ...(!e.w && e.aoUnk ? { aoUnk: e.aoUnk } : {}) })),
      off: AD.off || 0, used: [...used], seen: { ...AD.seen },
      bans: MSMODE.startsWith('ranked') ? { me: BAN.me.filter(Boolean), opp: BAN.opp.filter(Boolean) } : { me: [], opp: [] }
    };
    Object.assign(match, { ...roster, res: MSRES, desc, replay, first: MSFIRST, gm: MSMODE.startsWith('ranked') ? 'ranked' : MSMODE, rl: +MSMODE.slice(6) || undefined });
    if (toInbox) {
      if (OOD_UI.actions.size || OOD_UI.solveActions.size) oodCommit();
      MATCH_INBOX.unshift({ id: match.id, match, words: OOD_UI.words, traps: OOD_UI.traps.filter(({t}) => !OOD_UI.actions.has(t)), research: OOD_UI.research.filter(([t]) => !OOD_UI.solveActions.has(t)) });
      queueMatchReview();
      storeInbox(); msClose(); toast('Match masuk Inbox');
      if (reset || matchInProgress()) finishMatchReset();
      if ($('adModal').style.display === 'flex') { ADMAIN = 'inbox'; renderAd(); }
      return;
    }
    oodCommit();
    MATCHES.unshift(match);
    if (inbox) { MATCH_INBOX = MATCH_INBOX.filter(x => x !== inbox); storeInbox(); }
  }
  if (!wasEdit && !inbox && ((AD.note && AD.note.length) || (AD.noteIds && AD.noteIds.length) || AD.first)) { if (opp && AD.noteIds && AD.noteIds.length) { const idSet = new Set(AD.noteIds); let nch = false; NOTES.forEach(n => { if (idSet.has(n.id) && !n.opp) { n.opp = opp; nch = true; } }); if (nch) notesSave(); } AD.note = []; AD.noteIds = []; AD.first = ''; adSave(); NOTE_PIN_ON = false; matchNoteSync(); if ($('notesModal') && $('notesModal').style.display === 'flex') renderNotes(); }
  msPersist(); msClose(); toast(wasEdit ? 'Match diperbarui' : 'Match disimpan'); MSEDIT = '';
  if ($('msdModal').style.display === 'flex') msdRender();
  if ($('adModal').style.display === 'flex') { if (!wasEdit && ADMAIN === 'now') ADMAIN = 'store'; renderAd(); }
  if (reset || (!wasEdit && !inbox && matchInProgress())) finishMatchReset();
}
async function msDel(id) { const m = MATCHES.find(x => x.id === id); if (!m || !await window.whConfirm(`Hapus match melawan ${msOppNorm(m.opp) || 'Lawan'}? Tidak bisa dikembalikan.`)) return; MATCHES = MATCHES.filter(x => x.id !== id); msPersist(); renderAd(); }
function msTogOpen(id) { msdOpen(id); }
// ---- detail match: popup tersendiri (Back / tombol Back browser kembali ke daftar), tabel statistik, ban, urutan scan yang bisa diedit ----
let MSD = '', MSD_LIMIT = 80;
const SCAN_PAGE_SIZE = 80;
function msdShowMore() { MSD_LIMIT += SCAN_PAGE_SIZE; const b = $('msdBody'), y = b ? b.scrollTop : 0; msdRender(); if (b) b.scrollTop = y; }
function msdClose() { $('msdModal').style.display = 'none'; MSD = ''; MSD_LIMIT = SCAN_PAGE_SIZE; MSDO.clear(); MSBO.clear(); MSDE.clear(); }
function msdOpen(id) { MSD = id; MSD_LIMIT = SCAN_PAGE_SIZE; msdRender(); $('msdModal').style.display = 'flex'; }
function msprClose() { $('msprModal').style.display = 'none'; }
// ---- cari player (Alt+P): kotak pencarian dengan saran dari player yang sudah disimpan; pilih untuk membuka profilnya ----
let PLSEL = 0;
function plMatches() { const v = $('plQ').value.trim().toLowerCase(); return msNames().filter(e => !v || e.n.toLowerCase().includes(v)).sort((x, y) => (v ? (y.n.toLowerCase().startsWith(v) - x.n.toLowerCase().startsWith(v)) : 0) || y.c - x.c).slice(0, 8); }
function plRender() {
  const v0 = $('plQ').value.trim().toLowerCase(), L = plMatches(); if (MATCHES.length && (!v0 || 'semua lawan'.includes(v0))) L.unshift({ n: '*', l: 'Semua lawan', c: MATCHES.length }); PLSEL = Math.min(PLSEL, Math.max(L.length - 1, 0));
  $('plList').innerHTML = L.length ? L.map((e, i) => `<button type="button" class="mssg${i === PLSEL ? ' on' : ''}" data-n="${esc(e.n)}" onclick="plPick(this.dataset.n)" onmousemove="PLSEL=${i};plMark()"><span class="pl-name"><span class="ms" aria-hidden="true">${e.n === '*' ? 'group' : msBotInput(e.n) ? 'smart_toy' : 'person'}</span><span>${esc(e.l || e.n)}</span></span><small>${e.c.toLocaleString('id-ID')} match</small></button>`).join('') : `<div class="status" style="padding:10px 12px">${MATCHES.length ? 'Tidak ada pemain yang cocok.' : 'Belum ada match tersimpan.'}</div>`;
}
function plMark() { document.querySelectorAll('#plList .mssg').forEach((b, i) => b.classList.toggle('on', i === PLSEL)); }
function plOpen() { const m = $('plModal'); if (m.style.display === 'flex') { plClose(); return; } $('plQ').value = ''; PLSEL = 0; plRender(); m.style.display = 'flex'; setTimeout(() => $('plQ').focus(), 30); }
function plClose() { $('plModal').style.display = 'none'; }
function plKey(e) {
  const n = document.querySelectorAll('#plList .mssg').length;
  if (e.key === 'Escape') { plClose(); return; }
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); if (n) { PLSEL = (PLSEL + (e.key === 'ArrowDown' ? 1 : n - 1)) % n; plMark(); } return; }
  if (e.key === 'Enter') { const b = document.querySelectorAll('#plList .mssg')[PLSEL]; if (b) plPick(b.dataset.n); }
}
function plPick(n) { plClose(); try { if ($('msdModal').style.display === 'flex') msdClose(); } catch (e) { } msprOpen(n); }
const msKey = o => (o || '').trim().toLowerCase();
function matchesTrapRules(t, ec, rem) {
  const { minLen, maxLen } = CFG[GM] || {};
  return endOk(t, ec, rem) && (rem <= 0 || (rem <= CFG.maxSolve && ec / Math.max(rem, 0.5) >= CFG.trap && t.length >= minLen && t.length <= maxLen));
}
function isTrapLike(t) {
  if (getSM().has(t)) return true;
  return !BL.has(t) && startCount(t) > 1 && matchesTrapRules(t, endCount(t), solvesLeft(t));
}
function msdSides(m) {      // giliran tiap scan: dari giliran pertama bila diisi; kalau tidak, dari hasil (yang menghadapi awalan terakhir, solve habis, adalah yang kalah)
  if (m.first === 'me' || m.first === 'opp') return m.log.map((_, i) => i % 2 === 0 ? m.first : (m.first === 'opp' ? 'me' : 'opp'));
  if (m.res !== 'win' && m.res !== 'lose') return null;
  const last = m.res === 'win' ? 'opp' : 'me', n = m.log.length;
  return m.log.map((_, i) => ((n - 1 - i) % 2 === 0) ? last : (last === 'opp' ? 'me' : 'opp'));
}
const MSDD = new Map();
function msdDict(t, next) {      // tebakan dari kamus: kata berawalan awalan ronde ini dan (bila ada) berakhiran awalan ronde berikutnya
  if (!t) return []; const k = t + '|' + next; if (MSDD.has(k)) return MSDD.get(k);
  const out = []; let lo = 0, hi = WORDS.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (WORDS[mid] < t) lo = mid + 1; else hi = mid; }
  for (let q = lo; q < WORDS.length && WORDS[q].startsWith(t) && out.length < 40; q++) { const x = WORDS[q]; if (x.length >= Math.max(t.length, next.length) && (!next || x.endsWith(next))) out.push(x); }
  MSDD.set(k, out); return out;
}
function msdAssign(m) {      // kata tiap ronde: dari daftar kata terpakai yang cocok; kalau tidak ada, ditebak dari kamus
  const log = m.log, pool = (m.used || []).slice(), res = log.map(() => null);
  const nextT = q => (log[q + 1] && log[q + 1].t) || '';
  const fits = (w, q) => { const t = log[q].t, n = nextT(q); return !!t && w.startsWith(t) && (!n || w.endsWith(n)) && w.length >= Math.max(t.length, n.length); };
  log.forEach((e, q) => { if (!e.w) return; let tq = q; if (e.t && !e.w.startsWith(e.t) && q > 0 && log[q - 1].t && e.w.startsWith(log[q - 1].t) && e.w.endsWith(e.t) && !res[q - 1]) tq = q - 1;      // kata hasil deteksi otomatis tersimpan di awalan SESUDAH kata itu dimainkan: pindahkan ke barisnya sendiri
    const k = pool.indexOf(e.w); if (k >= 0) pool.splice(k, 1); res[tq] = { w: e.w, c: [], p: [], ex: true }; });
  log.forEach((e, q) => { if (!res[q]) res[q] = { w: '', c: pool.filter(w => fits(w, q)), p: [], ex: false }; });
  for (let ch = true; ch;) { ch = false; res.forEach(r => { if (r.w) return; r.c = r.c.filter(w => pool.includes(w)); if (r.c.length === 1) { r.w = r.c[0]; pool.splice(pool.indexOf(r.w), 1); ch = true; } }); }
  const taken = new Set(res.map(x => x.w).filter(Boolean));
  res.forEach((r, q) => { if (!r.w && log[q].t) r.p = msdDict(log[q].t, nextT(q)).filter(w => !taken.has(w) && !r.c.includes(w)); });
  for (let ch = true, g = 0; ch && g < 10; g++) {      // pilihannya cuma satu kata (dari daftar terpakai atau kamus): langsung dipasang, ditandai Prediksi
    ch = false;
    res.forEach((r, q) => { if (r.w || !log[q].t) return; const cand = r.c.concat(r.p.filter(w => !r.c.includes(w))).filter(w => !taken.has(w)); if (cand.length === 1) { r.w = cand[0]; r.auto = true; taken.add(r.w); ch = true; } });
    res.forEach(r => { if (!r.w) r.p = r.p.filter(w => !taken.has(w)); });
  }
  return res;
}
async function kbEnsure() { if (KB.loaded) return; if (!KB._p) KB._p = kbDbAll().then(s => { KB.src = kbOrderSources(s, 'wh_kbsrc_order_v1', x => x.id); KB.loaded = true; kbBuildIdx(); }).catch(() => { KB.src = []; KB.loaded = true; kbBuildIdx(); }); await KB._p; }      // basis data unggahan (Eksplor kata baru) siap dipakai di mana saja
async function msdOnline(ev, i) {      // ronde tanpa tebakan: cari kata di internet (sumber yang sama dengan pencarian saat kamus habis), lalu pilih kandidatnya
  ev.stopPropagation(); const m = MATCHES.find(x => x.id === MSD); if (!m) return;
  const el = ev.currentTarget, t = (m.log[i] && m.log[i].t) || '', n1 = m.log[i + 1], nx = n1 && n1.t && !(n1.c === 'skip' && !VALIDM.has(n1.t)) ? n1.t : '';
  if (!t) return;
  await kbEnsure();
  const fit = () => kbCands(t).filter(c => !c.bad && (!nx || c.w.endsWith(nx))).slice(0, 40);      // basis data unggahan dan hasil online yang sudah ada
  let cs = fit();
  if (!cs.length) {
    if (KBO[t] && KBO[t].state === 'load') { toast('Masih mencari di internet…'); return; }
    if (!KBO[t] || KBO[t].state !== 'done') { toast(`Mencari “${t}” di basis data dan internet…`); try { await kbFindQ(t); } catch (e) { toast('Gagal mencari di internet'); return; } }
    cs = fit();
  }
  if (!cs.length) { toast(nx ? `Tidak ada kata berawalan ${t} dan berakhiran ${nx} di basis data maupun internet` : `Tidak ada kata berawalan ${t} di basis data maupun internet`); return; }
  showMenu({ stopPropagation() { }, currentTarget: el }, cs.map(c => ({ t: `<span><b style="color:var(--ok)">${esc(t)}</b>${esc(c.w.slice(t.length))}</span><small style="margin-left:10px;color:var(--mute)">${c.src.map(kbShort).join(' · ')}</small><small style="margin-left:6px;color:#fbbf24">Unverified</small>`, cls: 'pk', fn: `msdPick(${i},'${c.w}')` })), { left: true, gap: 4, compact: true, maxH: 'min(55vh,400px)' });
}
let MSDF = false;      // filter Urutan scan: hanya ronde yang katanya belum terisi (yang bertitik tiga)
function msdFilt() { MSDF = !MSDF; msdRender(); }
let MSQO = false, MSQ = '', MSQM = 'all';      // cari di Urutan scan: semua / hanya awalan / hanya kata
function msqToggle() { MSQO = !MSQO; if (!MSQO) MSQ = ''; msdRender(); if (MSQO) { const i = $('msqIn'); if (i) i.focus(); } }
function msqMode(m) { MSQM = m; msdRender(); const i = $('msqIn'); if (i) i.focus(); }
function msqInput(v) { MSQ = v.trim().toLowerCase(); msdRender(); const i = $('msqIn'); if (i) { i.focus(); i.setSelectionRange(v.length, v.length); } }
const msqHit = r => { if (!MSQ) return true; const t = (r.e.t || '').toLowerCase(), w = (r.a.w || '').toLowerCase(); return MSQM === 'start' ? t.includes(MSQ) : MSQM === 'word' ? w.includes(MSQ) : (t.includes(MSQ) || w.includes(MSQ)); };
function msdRender() {
  const m = MATCHES.find(x => x.id === MSD); if (!m) { msdClose(); return; }
  if (!m.log) m.log = [];
  const n = x => x.toLocaleString('id-ID'), ws = m.used || [], tl = ws.reduce((a, w) => a + w.length, 0), sides = msdSides(m), as = msdAssign(m);
  const cnt = {}, dead = new Set(), rows = m.log.map((e, i) => {
    const bad = e.c === 'skip' && !!e.t && !VALIDM.has(e.t), tot = startCount(e.t); if (!bad && e.t) cnt[e.t] = (cnt[e.t] || 0) + 1;
    const rem = Math.max(tot - (cnt[e.t] || 0), 0), kill = !bad && !!e.t && (e.c === 'spent' || (cnt[e.t] || 0) > tot) && !dead.has(e.t); if (kill) dead.add(e.t);      // merah hanya sekali: saat awalan itu muncul padahal tidak ada solve tersisa (kemunculan ke-tot+1), bukan saat solve terakhir dipakai
    return { e, i, bad, tot, rem, kill, side: sides ? sides[i] : '', a: as[i] };
  });
  const killers = []; rows.forEach(r => { if (r.kill && !killers.includes(r.e.t)) killers.push(r.e.t); }); const kshow = killers.slice(-3);      // asumsi: awalan yang solve-nya habis; tampilkan 3 terakhir
  const cell = r => {      // teks biasa: awalan hijau + sisa kata, lalu (sisa/total solve); kotak isian hanya saat baris diedit
    const e = r.e, w = r.a.w, ed = MSDE.has(r.i), t = e.t || '', L = t.length, cand = r.a.c.concat(r.a.p.filter(x => !r.a.c.includes(x)));
    const sol = r.bad && t ? `<button type="button" class="mspen unk-ic" onclick="event.stopPropagation();msdValid(${r.i})" title="Awalan belum dicek. Klik untuk tandai valid"><span class="ms">help_outline</span></button><small class="msrem" style="color:var(--mute)">(${r.rem}/${r.tot})</small>` : (t ? `<small class="msrem" style="color:${r.kill ? '#ff5f7e' : 'var(--mute)'}">(${r.rem}/${r.tot})</small>` : '');
    const gbt = k => `<b class="dgr msp tl${MSDO.has(r.i) ? ' open' : ''}" onclick="event.stopPropagation();msdToggleT(${r.i})" data-tip="${k === 'start' ? 'Awalan ronde ini, di awal kata' : k === 'end' ? 'Awalan ronde ini, di akhir kata' : 'Awalan hasil scan ronde ini'}">${esc(t)}</b>`, gb = gbt('');
    const hl = x => !t ? esc(x) : x.startsWith(t) ? gbt('start') + `<span>${esc(x.slice(L))}</span>` : x.endsWith(t) && x.length > L ? `<span>${esc(x.slice(0, x.length - L))}</span>` + gbt('end') : esc(x);
    let main;
    if (ed) main = `<input class="msin wd" value="${esc(w || t)}" placeholder="kata atau awalan" spellcheck="false" autocomplete="off" onchange="msdSetCell(${r.i},this.value)" onkeydown="if(event.key==='Enter')this.blur()">`;
    else if (w) main = `<span class="msp wd" onclick="wdOpen('${w}')">${hl(w)}</span>${r.a.auto ? '<small class="unc" data-tip="Satu-satunya yang cocok">(Prediksi)</small>' : ''}`;
    else main = `${t ? gb : '<span class="msp wd none">—</span>'}<span class="mspd${cand.length || e.aoUnk ? '' : ' off'}" data-tip="Klik untuk memperbaiki atau pilih rekomendasi kata" onclick="event.stopPropagation();aoFixOpen('match',${r.i})">…</span>`;
    return `<div class="mscell${r.side === 'opp' ? ' opp' : ''}"><span class="msmain">${main}</span>${sol}</div>`;
  };
  const head = sides ? '<th class="g" scope="col">Urut</th><th class="n">#</th><th>Aku</th><th class="r">Lawan</th><th class="table-action-heading x msd-actions-heading" colspan="2" scope="colgroup">Aksi</th>' : '<th class="g" scope="col">Urut</th><th class="n">#</th><th>Scan</th><th class="table-action-heading x msd-actions-heading" colspan="2" scope="colgroup">Aksi</th>';
  const NC = sides ? 6 : 5;
  const isU = r => (!r.a.w && r.e.t) || !!r.e.aoUnk, unfilled = rows.filter(isU).length;
  let shown = MSDF ? rows.filter(r => isU(r) || MSDE.has(r.i)) : rows; if (MSQ) shown = shown.filter(r => MSDE.has(r.i) || msqHit(r));
  const msdPage = shown.slice(0, MSD_LIMIT), msdRem = shown.length - msdPage.length;
  const trs = msdPage.map((r, k) => `<tr data-i="${r.i}" class="${r.kill ? 'mskill' : ''}${MSDE.has(r.i) ? ' editing' : ''}"><td class="g">${MSDF || MSQ ? '' : `<span class="msdrag" title="Seret untuk memindah" onmousedown="this.closest('tr').draggable=true"><span class="ms">drag_indicator</span></span>`}</td><td class="n msn">${r.i + 1}</td>${sides ? `<td colspan="2" class="${r.side === 'opp' ? 'r' : ''}">${cell(r)}</td>` : `<td>${cell(r)}</td>`}<td class="x"><button type="button" class="msx2 ed${MSDE.has(r.i) ? ' on' : ''}" onclick="msdEditRow(${r.i})" title="${MSDE.has(r.i) ? 'Selesai edit' : 'Edit awalan dan kata'}"><span class="ms">${MSDE.has(r.i) ? 'check' : 'edit'}</span></button></td><td class="x">${MSDE.has(r.i) ? `<button type="button" class="msx2 cancel" onclick="msdCancelRow(${r.i})" title="Batal (kembalikan perubahan)"><span class="ms">undo</span></button>` : `<button type="button" class="msx2 del" onclick="msdDel(${r.i})" title="Hapus ronde"><span class="ms">close</span></button>`}</td></tr>${MSDO.has(r.i) && r.e.t && !MSDE.has(r.i) ? blDetail(r.e.t, NC) : ''}`).join('');
  const bo = msBans(m).opp, bm = msBans(m).me, BN = Math.max(bo.length, bm.length);
  const GRAD = 'linear-gradient(90deg,#4ade80,#ff5f7e)';
  const kind = t => {      // defensif = awalan yang diban itu sendiri trap menurut pengaturan; ofensif = diban supaya awalan x+t (mis. ella dari lla) bisa dipakai menyerang; Mixed = keduanya
    const e = endCount(t), rem = Math.max(solvesLeft(t), 0), def = isTrapLike(t);
    let pr = []; try { pr = oppPredict([t], 1); } catch (x) { }
    const off = pr.length > 0, names = pr.slice(0, 3).map(x => x.t).join(', ');
    const dT = `Trap (${e.toLocaleString('id-ID')} akhiran, ${rem} solve): diban agar tidak menimpa yang mem-ban.`, oT = `Membuka serangan seperti ${names}.`;
    return def && off ? { c: 'both', tc: GRAD, tip: `Mixed\nTrap yang juga membuka serangan seperti ${names}.` } : def ? { c: 'def', tc: '#4ade80', tip: 'Defensif\n' + dT } : off ? { c: 'off', tc: '#ff5f7e', tip: 'Ofensif\n' + oT } : { c: '', tc: '', tip: 'Netral\nBukan trap dan tidak membuka serangan.' };
  };
  const bcell = (k, t) => t ? (kd => `<button type="button" class="msbtxt ${kd.c}${MSBO.has(k + '|' + t) ? ' on' : ''}" data-tip="${esc(kd.tip)}"${kd.tc ? ` data-tipc="${kd.tc}"` : ''} onclick="msdBanTog('${k}|${t}')">${t}</button><small class="bnr">(${endCount(t).toLocaleString('id-ID')}/${startCount(t).toLocaleString('id-ID')})</small>`)(kind(t)) : '';
  const banRows = BN ? Array.from({ length: BN }, (_, i) => `<tr><td>${bcell('me', bm[i])}</td><td class="r">${bcell('opp', bo[i])}</td></tr>${bm[i] && MSBO.has('me|' + bm[i]) ? blDetail(bm[i], 2) : ''}${bo[i] && MSBO.has('opp|' + bo[i]) ? blDetail(bo[i], 2) : ''}`).join('') : `<tr><td colspan="2" class="mspe">${(m.gm || 'ranked') === 'ranked' ? 'Tidak ada' : 'Mode ini tanpa ban'}</td></tr>`;
  const res = m.res === 'win' ? '<span class="msr g">Win</span>' : m.res === 'lose' ? '<span class="msr r">Lose</span>' : '<span class="msr">Unknown</span>';
  const oppN = msOppNorm(m.opp);
  $('msdTitle').innerHTML = `<button type="button" class="msopp" onclick="msprOpen('${esc(oppN)}')" title="Lihat profil lawan">${esc(oppN || 'Lawan')}</button>${res}`;
  const pf = msPredFirst(m), fl = m.first === 'me' || m.first === 'opp' ? (m.firstAuto ? '<span class="unc">(Prediksi)</span> ' : '') + (m.first === 'me' ? 'Aku' : 'Lawan') + (pf && pf !== m.first ? ' <button type="button" class="msplk" onclick="msdPredictFirst()" data-tip="Yang kalah menghadapi awalan terakhir. Dari hasil ini, giliran pertama seharusnya ' + (pf === 'me' ? 'Aku' : 'Lawan') + '">Tidak cocok dengan hasil. Prediksi ulang?</button>' : '') : '<button type="button" class="msplk" onclick="msdPredictFirst()">Belum Diisi. Prediksi?</button>';
  const unf = '<span class="unc">Belum Diisi</span>', gml = msModeLbl(m);
  $('msdBody').innerHTML = `<table class="bltab mst ms-summary"><tbody><tr><td>Tanggal</td><td class="n">${msDate(m.ts)}</td></tr><tr><td>Mode</td><td class="n msmd" style="color:${msModeCol(m)}">${esc(gml)}</td></tr><tr><td>Meja</td><td class="n">${m.table ? MS_TABLES.find(([key]) => key === m.table)?.[1] || "–" : m.players ? msPlayerCount(m.players) : "–"}</td></tr>${m.table === "team" ? `<tr><td>Timku</td><td class="n">${esc(m.teammate || "–")}</td></tr>` : ""}<tr><td>Giliran Pertama</td><td class="n">${fl}</td></tr><tr><td>Deskripsi</td><td class="n msdv">${m.desc ? esc(m.desc) : unf}</td></tr><tr><td>Kode Replay</td><td class="n">${m.replay ? `<code>${esc(m.replay)}</code> <button type="button" class="sm sq msix" onclick="msCopy('${m.id}')" title="Salin"><span class="ms">content_copy</span></button>` : unf}</td></tr><tr><td>Ronde Scan</td><td class="n">${n(rows.length)}</td></tr><tr><td>Kata Terpakai</td><td class="n">${n(ws.length)}</td></tr><tr><td>Huruf</td><td class="n">${n(tl)}</td></tr><tr><td>Rata-Rata Panjang</td><td class="n">${ws.length ? (tl / ws.length).toFixed(2) : '0'}</td></tr><tr><td>Trap Pembunuh</td><td class="n" style="color:#ff5f7e">${killers.length ? killers.map(t => '<b>' + t + '</b>').join(', ') : '—'}</td></tr></tbody></table>
    ${(m.gm || 'ranked') === 'ranked' ? `<table class="bltab mst msbt2"><colgroup><col style="width:50%"><col style="width:50%"></colgroup><thead><tr><th>Ban Kamu</th><th class="r">Ban Lawan</th></tr></thead><tbody>${banRows}</tbody></table>` : ''}
    <div class="msbt msurh"><span>Urutan Scan</span><span class="msurr"><button type="button" class="msfilt${MSQO ? ' on' : ''}" onclick="msqToggle()" data-tip="Cari awalan atau kata"><span class="ms">search</span></button><button type="button" class="msfilt${MSDF ? ' on' : ''}" onclick="msdFilt()" data-tip="Tampilkan hanya ronde yang perlu dicek"><span class="ms">filter_alt</span>Perlu Dicek <b>${n(unfilled)}</b></button><button type="button" class="msplus" onclick="msdAddRow()" title="Tambah ronde"><span class="ms">add</span></button></span></div>
    ${MSQO ? `<div class="msq"><span class="ms">search</span><input id="msqIn" type="text" value="${esc(MSQ)}" placeholder="${MSQM === 'start' ? 'Cari awalan' : MSQM === 'word' ? 'Cari kata' : 'Cari awalan atau kata'}" autocomplete="off" spellcheck="false" oninput="msqInput(this.value)"><span class="seg">${[['all', 'Semua'], ['start', 'Awalan'], ['word', 'Kata']].map(([k, n2]) => `<button type="button" class="dbt${MSQM === k ? ' active' : ''}" onclick="msqMode('${k}')">${n2}</button>`).join('')}</span></div>` : ''}
    ${rows.length && !shown.length ? `<div class="status">${MSQ ? 'Tidak ada yang cocok.' : 'Semua kata sudah terisi.'}</div>` : rows.length ? `<table class="bltab mst" id="msdTbl"><colgroup><col class="cg"><col class="cn">${sides ? '<col><col>' : '<col>'}<col class="ce"><col class="cx"></colgroup><thead><tr>${head}</tr></thead><tbody>${trs}</tbody></table>${msdRem > 0 ? `<button type="button" class="more" onclick="msdShowMore()">+${msdRem.toLocaleString('id-ID')} tampilkan</button>` : ''}` : '<div class="status">Belum ada ronde. Klik + untuk menambah.</div>'}`;
  blFitDet();
}
(function () {      // setelah fokus keluar dari tabel, hitung ulang (kata cocok, solve, trap pembunuh)
  document.addEventListener('focusout', e => { if (MSD && e.target.closest && e.target.closest('#msdTbl') && !(e.relatedTarget && e.relatedTarget.closest && e.relatedTarget.closest('#msdTbl'))) setTimeout(() => { if (MSD && !document.activeElement.closest('#msdTbl')) msdRender(); }, 80); });
  let from = -1;
  document.addEventListener('dragstart', e => { const tr = e.target.closest && e.target.closest('#msdTbl tr[data-i]'); if (!tr) return; from = +tr.dataset.i; tr.classList.add('drag'); e.dataTransfer.effectAllowed = 'move'; try { e.dataTransfer.setData('text/plain', String(from)); } catch (x) { } });
  document.addEventListener('dragover', e => { if (from < 0) return; const tr = e.target.closest && e.target.closest('#msdTbl tr[data-i]'); if (!tr) return; e.preventDefault(); const b = tr.getBoundingClientRect(), after = e.clientY > b.top + b.height / 2; document.querySelectorAll('#msdTbl tr').forEach(x => x.classList.remove('dropb', 'dropa')); tr.classList.add(after ? 'dropa' : 'dropb'); });
  document.addEventListener('drop', e => {
    if (from < 0) return; const tr = e.target.closest && e.target.closest('#msdTbl tr[data-i]'); if (!tr) { from = -1; return; } e.preventDefault();
    const m = MATCHES.find(x => x.id === MSD), to = +tr.dataset.i, b = tr.getBoundingClientRect(), after = e.clientY > b.top + b.height / 2, f = from; from = -1; if (!m || f === to) { msdRender(); return; }
    MSDO.clear(); MSDE.clear(); Object.keys(MSDSNAP).forEach(k => delete MSDSNAP[k]); const it = m.log.splice(f, 1)[0]; let at = to + (after ? 1 : 0); if (f < at) at--; m.log.splice(Math.max(0, at), 0, it); msdSaveRender();
  });
  document.addEventListener('dragend', () => { from = -1; document.querySelectorAll('#msdTbl tr').forEach(x => { x.classList.remove('drag', 'dropb', 'dropa'); x.draggable = false; }); });
})();
const MSDO = new Set(), MSBO = new Set(), MSDE = new Set();
function msPredFirst(m) {      // giliran pertama dari pemenang dan proses scan: yang kalah menghadapi awalan yang solve-nya habis ('me' / 'opp', atau '' bila belum bisa)
  const n = (m.log || []).length; if (!n || (m.res !== 'win' && m.res !== 'lose')) return '';
  const loser = m.res === 'win' ? 'opp' : 'me', cnt = {}; let ki = n - 1;
  m.log.forEach((e, i) => { if (!e || !e.t || (e.c === 'skip' && !VALIDM.has(e.t))) return; cnt[e.t] = (cnt[e.t] || 0) + 1; if (e.c === 'spent' || startCount(e.t) - cnt[e.t] <= 0) ki = i; });
  return (ki % 2 === 0) ? loser : (loser === 'opp' ? 'me' : 'opp');
}
function msdPredictFirst() {
  const m = MATCHES.find(x => x.id === MSD); if (!m) return;
  if (!(m.log || []).length) { toast('Belum ada scan untuk diprediksi'); return; }
  if (m.res !== 'win' && m.res !== 'lose') { toast('Tentukan Win atau Lose dulu untuk memprediksi giliran'); return; }
  m.first = msPredFirst(m); m.firstAuto = true;
  msdSaveRender(); toast(`Giliran pertama: ${m.first === 'me' ? 'Aku' : 'Lawan'} (prediksi)`);
}
const MSDSNAP = {};
function msdCancelRow(i) {      // batalkan edit: kembalikan baris dan daftar kata terpakai seperti sebelum diedit (baris baru yang kosong dihapus)
  const m = MATCHES.find(x => x.id === MSD), s = MSDSNAP[i]; if (m && s) { if (s.isNew) m.log.splice(i, 1); else m.log[i] = s.e; m.used = s.used; msPersist(); }
  MSDE.clear(); Object.keys(MSDSNAP).forEach(k => delete MSDSNAP[k]); msdSaveRender();
}
function msdDetectHead(w) {      // awalan sebuah kata: awalan terpanjang yang punya solve
  const M = Math.min(MAXLEN[GM], w.length - 1);
  for (let L = M; L >= 1; L--) { const t = w.slice(0, L); if (startCount(t) >= 2) return t; }
  return w.slice(0, Math.max(1, Math.min(2, M)));
}
function msdSetCell(i, v) {      // satu kolom: kata (awalannya terdeteksi otomatis) atau awalan saja
  const m = MATCHES.find(x => x.id === MSD), e = m && m.log[i]; if (!e) return; v = clean(v || ''); m.used = m.used || [];
  const drop = () => { if (e.w && !m.log.some((x, k) => k !== i && x.w === e.w)) m.used = m.used.filter(x => x !== e.w); delete e.w; };
  const mark = () => { e.c = !e.t || !adReal(e.t) ? 'skip' : 'seen'; delete e.alts; };
  const put = () => { e.w = v; delete e.aoUnk; if (!m.used.includes(v)) m.used.push(v); };
  if (!v || (e.t && v === e.t)) { drop(); }
  else if (e.t && v.startsWith(e.t) && v.length > e.t.length) { drop(); put(); }
  else if (v.length > MAXLEN[GM]) { drop(); e.t = msdDetectHead(v); put(); mark(); }
  else { drop(); e.t = v; mark(); }
  msPersist();
}
function msdEditRow(i) {
  const m = MATCHES.find(x => x.id === MSD);
  if (MSDE.has(i)) { MSDE.delete(i); delete MSDSNAP[i]; } else { MSDE.add(i); MSDO.delete(i); if (m && m.log[i] && !MSDSNAP[i]) MSDSNAP[i] = { e: JSON.parse(JSON.stringify(m.log[i])), used: (m.used || []).slice() }; }
  const b = document.getElementById('msdBody'), y = b.scrollTop; msdRender(); b.scrollTop = y; }
function msdBanTog(k) { MSBO.has(k) ? MSBO.delete(k) : MSBO.add(k); const b = document.getElementById('msdBody'), y = b.scrollTop; msdRender(); b.scrollTop = y; }
function msdToggleT(i) { if (MSDO.has(i)) MSDO.delete(i); else MSDO.add(i); const b = document.getElementById('msdBody'), y = b.scrollTop; msdRender(); b.scrollTop = y; }
function msdClickT(el, i) { if (!el.readOnly) return; if (MSDO.has(i)) MSDO.delete(i); else MSDO.add(i); const y = document.getElementById('msdBody').scrollTop; msdRender(); document.getElementById('msdBody').scrollTop = y; }
function msdClickW(el) { if (el.readOnly && el.value) wdOpen(el.value); }
function msdEditable(el) { el.readOnly = false; el.focus(); try { el.select(); } catch (e) { } }
function msdExport() {      // ekspor satu match ke JSON supaya bisa dibagikan; formatnya sama dengan ekspor semua match, jadi bisa diimpor lewat Impor & Ekspor
  const m = MATCHES.find(x => x.id === MSD); if (!m) return;
  const nm = (m.opp || 'lawan').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'lawan', day = stampS();
  dlFile(`426800-match-${nm}-${day}.json`, JSON.stringify({ app: '426800', type: 'match-tersimpan', version: 1, exported: new Date().toISOString(), items: [m] }, null, 2), 'application/json');
  toast('Match diekspor (JSON)');
}
function msdSaveRender() { msPersist(); msdRender(); if ($('adModal').style.display === 'flex' && ADMAIN === 'store') msStore(); }
function aoMarkFirst(who) {
  if (!who || AD.first) return;
  const v = who === 'kamu' ? 'me' : who === 'lawan' ? 'opp' : '';
  if (!v) return;
  AD.first = v;
  adSave();
}
function aoFindOrPushLog(start, word, unk, nextHint = '', img = '') {
  if (!Array.isArray(AD.log)) AD.log = [];
  const st = clean(start || ''), nx = clean(nextHint || (unk && unk.next) || '');
  const back = Math.max(0, AD.log.length - 4);
  if (word) {
    for (let i = AD.log.length - 1; i >= back; i--) {
      if (AD.log[i]?.w === word) return;
    }
  }
  let target = null;
  for (let i = AD.log.length - 1; i >= back; i--) {
    const e = AD.log[i];
    if (e && !e.w && (!st || e.t === st)) { target = e; break; }
  }
  if (!target) {
    if (!st) return;
    target = { t: st, c: AD.on ? (adReal(st) ? 'seen' : 'skip') : 'off', scannedAt: Date.now(), initialSolve: startCount(st) };
    let insAt = -1;
    if (nx && nx !== st) {
      for (let i = AD.log.length - 1; i >= back; i--) {
        if (AD.log[i]?.t === nx) { insAt = i; break; }
      }
    }
    if (insAt >= 0) AD.log.splice(insAt, 0, target);
    else AD.log.push(target);
  }
  if (word) {
    target.w = word;
    if (img) target.img = img;
    else if (target.aoUnk?.img && !target.img) target.img = target.aoUnk.img;
    delete target.aoUnk;
  } else if (unk) {
    target.aoUnk = unk;
  }
}
let MS_SCAN_FILT = false, MS_SCAN_QO = false, MS_SCAN_Q = '', MS_SCAN_QM = 'all', MS_SCAN_LIMIT = 80;
function msAoScanMore() { MS_SCAN_LIMIT += SCAN_PAGE_SIZE; msAoUnkRender(); }
function msScanFiltTog() { MS_SCAN_FILT = !MS_SCAN_FILT; MS_SCAN_LIMIT = SCAN_PAGE_SIZE; msAoUnkRender(); }
function msAoQToggle() { MS_SCAN_QO = !MS_SCAN_QO; if (!MS_SCAN_QO) MS_SCAN_Q = ''; MS_SCAN_LIMIT = SCAN_PAGE_SIZE; msAoUnkRender(); if (MS_SCAN_QO) setTimeout(() => { const i = $('msAoQIn'); if (i) i.focus(); }, 10); }
function msAoQInput(v) { MS_SCAN_Q = clean(v || ''); MS_SCAN_LIMIT = SCAN_PAGE_SIZE; msAoUnkRender(); const i = $('msAoQIn'); if (i) { i.focus(); i.setSelectionRange(i.value.length, i.value.length); } }
function msAoQMode(k) { MS_SCAN_QM = k; MS_SCAN_LIMIT = SCAN_PAGE_SIZE; msAoUnkRender(); const i = $('msAoQIn'); if (i) i.focus(); }
function aoScanDel(scope, idx) {
  const matchObj = scope === 'edit' ? MATCHES.find(x => x.id === MSEDIT)
    : scope === 'inbox' ? MATCH_INBOX.find(x => x.id === MS_INBOX_ID)?.match : null;
  const log = matchObj ? matchObj.log : AD.log;
  if (!Array.isArray(log) || idx < 0 || idx >= log.length) return;
  log.splice(idx, 1);
  if (scope === 'live') adSave();
  else if (scope === 'inbox') storeInbox();
  else msPersist();
  msAoUnkRender();
  if ($('msdModal').style.display === 'flex') msdRender();
}
function aoMarkValid(scope, idx) {
  if (scope === 'live') { adLogValid(idx); msAoUnkRender(); return; }
  const match = scope === 'inbox' ? MATCH_INBOX.find(x => x.id === MS_INBOX_ID)?.match : MATCHES.find(x => x.id === (scope === 'edit' ? MSEDIT : MSD));
  const e = match && match.log && match.log[idx]; if (!e || !e.t) return;
  VALIDM.add(e.t); validSave(); BL.delete(e.t); blSave();
  e.c = 'seen';
  if (scope === 'inbox') storeInbox(); else msPersist();
  msAoUnkRender();
  if ($('msdModal').style.display === 'flex') msdRender();
  toast(`${e.t} ditandai valid`);
}
function msAoUnkRender() {
  const sec = $('msAoUnkSection'), list = $('msAoUnkList'), title = $('msAoUnkTitle');
  if (!sec || !list || !title) return;
  const scope = MSEDIT ? 'edit' : MS_INBOX_ID ? 'inbox' : 'live';
  const matchObj = scope === 'edit' ? MATCHES.find(x => x.id === MSEDIT)
    : scope === 'inbox' ? MATCH_INBOX.find(x => x.id === MS_INBOX_ID)?.match : null;
  const log = matchObj ? (matchObj.log || []) : (AD.log || []);
  sec.hidden = !log.length;
  if (!log.length) { list.innerHTML = ''; return; }
  const vMatch = { log, used: matchObj ? (matchObj.used || []) : [...used], first: MSFIRST, res: MSRES };
  const sides = msdSides(vMatch), as = msdAssign(vMatch);
  const cnt = {}, dead = new Set(), rows = log.map((e, i) => {
    const bad = e.c === 'skip' && !!e.t && !VALIDM.has(e.t), tot = startCount(e.t);
    if (!bad && e.t) cnt[e.t] = (cnt[e.t] || 0) + 1;
    const rem = Math.max(tot - (cnt[e.t] || 0), 0), kill = !bad && !!e.t && (e.c === 'spent' || (cnt[e.t] || 0) > tot) && !dead.has(e.t);
    if (kill) dead.add(e.t);
    return { e, i, bad, tot, rem, kill, side: sides ? sides[i] : '', a: as[i] };
  });
  const isU = r => (!r.a.w && !!r.e.t) || !!r.e.aoUnk;
  const unkCount = rows.filter(isU).length;
  const countLabel = unkCount ? `${unkCount.toLocaleString('id-ID')}/${rows.length.toLocaleString('id-ID')}` : rows.length.toLocaleString('id-ID');
  const secLabel = scope === 'edit' ? 'Urutan Scan' : 'Perlu Dicek';
  title.innerHTML = `<span class="ood-summary-label">${secLabel} (${countLabel})</span><span class="ms ch" aria-hidden="true">expand_more</span>`;
  let shown = MS_SCAN_FILT ? rows.filter(isU) : rows;
  if (MS_SCAN_Q) {
    const q = MS_SCAN_Q;
    shown = shown.filter(r => {
      const t = r.e.t || '', w = r.a.w || '';
      if (MS_SCAN_QM === 'start') return t.includes(q);
      if (MS_SCAN_QM === 'word') return w.includes(q);
      return t.includes(q) || w.includes(q);
    });
  }
  const cell = r => {
    const e = r.e, w = r.a.w, t = e.t || '', L = t.length;
    const cand = r.a.c.concat(r.a.p.filter(x => !r.a.c.includes(x)));
    const sol = r.bad && t ? `<button type="button" class="mspen unk-ic" onclick="event.stopPropagation();aoMarkValid('${scope}',${r.i})" title="Awalan belum dicek. Klik untuk tandai valid"><span class="ms">help_outline</span></button><small class="msrem" style="color:var(--mute)">(${r.rem}/${r.tot})</small>` : (t ? `<small class="msrem" style="color:${r.kill ? '#ff5f7e' : 'var(--mute)'}">(${r.rem}/${r.tot})</small>` : '');
    const hl = x => !t ? esc(x) : x.startsWith(t) ? `<b class="dgr msp tl">${esc(t)}</b><span>${esc(x.slice(L))}</span>` : esc(x);
    let main;
    if (w) main = `<span class="msp wd" onclick="wdOpen('${w}')">${hl(w)}</span>${r.a.auto ? '<small class="unc">(Prediksi)</small>' : ''}`;
    else main = `${t ? `<b class="dgr msp tl">${esc(t)}</b>` : '<span class="msp wd none">—</span>'}<span class="mspd${cand.length || e.aoUnk ? '' : ' off'}" data-tip="Klik untuk memperbaiki atau pilih rekomendasi kata" onclick="event.stopPropagation();aoFixOpen('${scope}',${r.i})">…</span>`;
    return `<div class="mscell${r.side === 'opp' ? ' opp' : ''}"><span class="msmain">${main}</span>${sol}</div>`;
  };
  const head = sides ? '<th class="n">#</th><th>Aku</th><th class="r">Lawan</th><th class="table-action-heading x msd-actions-heading" colspan="2" scope="colgroup">Aksi</th>' : '<th class="n">#</th><th>Scan</th><th class="table-action-heading x msd-actions-heading" colspan="2" scope="colgroup">Aksi</th>';
  const scanPage = shown.slice(0, MS_SCAN_LIMIT), scanRem = shown.length - scanPage.length;
  const trs = scanPage.map(r => `<tr class="${r.kill ? 'mskill' : ''}"><td class="n msn">${r.i + 1}</td>${sides ? `<td colspan="2" class="${r.side === 'opp' ? 'r' : ''}">${cell(r)}</td>` : `<td>${cell(r)}</td>`}<td class="x"><button type="button" class="msx2 ed" onclick="aoFixOpen('${scope}',${r.i})" title="Edit kata"><span class="ms">edit</span></button></td><td class="x"><button type="button" class="msx2 del" onclick="aoScanDel('${scope}',${r.i})" title="Hapus ronde"><span class="ms">close</span></button></td></tr>`).join('');
  const searchBar = MS_SCAN_QO ? `<div class="msq"><span class="ms">search</span><input id="msAoQIn" type="text" value="${esc(MS_SCAN_Q)}" placeholder="${MS_SCAN_QM === 'start' ? 'Cari awalan' : MS_SCAN_QM === 'word' ? 'Cari kata' : 'Cari awalan atau kata'}" autocomplete="off" spellcheck="false" oninput="msAoQInput(this.value)"><span class="seg">${[['all', 'Semua'], ['start', 'Awalan'], ['word', 'Kata']].map(([k, n2]) => `<button type="button" class="dbt${MS_SCAN_QM === k ? ' active' : ''}" onclick="msAoQMode('${k}')">${n2}</button>`).join('')}</span></div>` : '';
  list.innerHTML = `<div class="msbt msurh ao-scan-bar"><span>${shown.length.toLocaleString('id-ID')} ronde</span><span class="msurr"><button type="button" class="msfilt${MS_SCAN_QO ? ' on' : ''}" onclick="msAoQToggle()" data-tip="Cari awalan atau kata"><span class="ms">search</span></button><button type="button" class="msfilt${MS_SCAN_FILT ? ' on' : ''}" onclick="msScanFiltTog()" data-tip="Tampilkan hanya ronde yang perlu dicek"><span class="ms">filter_alt</span>Perlu Dicek <b>${unkCount.toLocaleString('id-ID')}</b></button></span></div>${searchBar}${shown.length ? `<table class="bltab mst ao-unk-table"><colgroup><col class="cn">${sides ? '<col><col>' : '<col>'}<col class="ce"><col class="cx"></colgroup><thead><tr>${head}</tr></thead><tbody>${trs}</tbody></table>${scanRem > 0 ? `<button type="button" class="more" onclick="msAoScanMore()">+${scanRem.toLocaleString('id-ID')} tampilkan</button>` : ''}` : `<div class="status">${MS_SCAN_Q ? 'Tidak ada yang cocok.' : 'Semua kata sudah terisi.'}</div>`}`;
}
let AO_FIX = null;
function aoFixTarget() {
  if (!AO_FIX) return null;
  const { scope, idx } = AO_FIX;
  if (scope === 'live') return { log: AD.log || [], idx, scope };
  if (scope === 'inbox') {
    const inbox = MATCH_INBOX.find(x => x.id === MS_INBOX_ID);
    return inbox && inbox.match ? { log: inbox.match.log || [], idx, scope, inbox, match: inbox.match } : null;
  }
  const id = scope === 'edit' ? MSEDIT : MSD;
  const match = MATCHES.find(x => x.id === id);
  return match ? { log: match.log || [], idx, scope, match } : null;
}
function aoFixOpen(scope, idx) {
  AO_FIX = { scope, idx };
  const tgt = aoFixTarget(), e = tgt && tgt.log[idx];
  if (!e) { AO_FIX = null; return; }
  const u = e.aoUnk || {};
  const nx = u.next || (tgt.log[idx + 1] && tgt.log[idx + 1].t) || '';
  const preCls = u.speaker === 'lawan' ? ' opp' : '';
  const left = `<span class="ao-fix-left"><span class="ao-fix-rn">#${idx + 1}</span>${e.t ? `<b class="ao-fix-pre${preCls}">${esc(e.t)}</b>` : ''}${nx ? `<span class="ms ao-fix-arr" aria-hidden="true">arrow_forward</span><b>${esc(nx)}</b>` : ''}</span>`;
  const right = u.preview ? `<span class="ao-fix-ocr"><b>${esc(u.preview)}</b> (OCR)</span>` : '';
  $('aoFixMeta').innerHTML = left + right;
  const img = $('aoFixImg'), empty = $('aoFixImgEmpty'), thumb = u.img || e.img || '';
  if (thumb) { img.src = thumb; img.hidden = false; if (empty) empty.hidden = true; }
  else { img.removeAttribute('src'); img.hidden = true; if (empty) empty.hidden = false; }
  $('aoFixDismissBtn').hidden = !e.aoUnk;
  const inp = $('aoFixIn');
  inp.value = u.preview || e.t || '';
  aoFixSugHide();
  $('aoFixModal').style.display = 'flex';
}
function aoFixSugHide() {
  const box = $('aoFixSug');
  if (box) box.innerHTML = '';
}
function aoFixSugRender() {
  const box = $('aoFixSug'); if (!box) return;
  const tgt = aoFixTarget(), e = tgt && tgt.log[tgt.idx];
  if (!e) { box.innerHTML = ''; return; }
  const u = e.aoUnk || {}, t = clean(e.t || ''), nx = clean(u.next || (tgt.log[tgt.idx + 1] && tgt.log[tgt.idx + 1].t) || '');
  const q = clean($('aoFixIn')?.value || '');
  const taken = new Set(tgt.log.map(x => x && x.w).filter(Boolean));
  const seen = new Set(), items = [];
  const push = (w, src, unv) => {
    if (!w || seen.has(w)) return;
    seen.add(w);
    items.push({ w, src, unv });
  };
  const usedPool = tgt.scope === 'live' ? [...used] : (tgt.match?.used || []);
  if (t) {
    usedPool.forEach(w => { if (!taken.has(w) && w.startsWith(t) && (!nx || w.endsWith(nx)) && w.length >= Math.max(t.length, nx.length)) push(w, 'Terpakai', false); });
    msdDict(t, nx).forEach(w => { if (!taken.has(w)) push(w, 'Kamus', false); });
    if (KB.loaded) {
      kbCands(t).filter(c => !c.bad && (!nx || c.w.endsWith(nx))).slice(0, 20).forEach(c => push(c.w, c.src.map(kbShort).join(' · '), true));
    }
  }
  const filtered = q && q !== t && q !== clean(u.preview || '')
    ? items.filter(it => it.w.startsWith(q) || it.w.includes(q))
    : items;
  const list = (filtered.length ? filtered : items).slice(0, 12);
  const rows = list.map(it => {
    const pre = t && it.w.startsWith(t) ? `<b>${esc(t)}</b>${esc(it.w.slice(t.length))}` : esc(it.w);
    return `<button type="button" class="mssg" onmousedown="event.preventDefault()" onclick="aoFixPick('${esc(it.w)}')"><span>${pre}${it.unv ? '<small class="ao-unv">Unverified</small>' : ''}</span><small>${esc(it.src)}</small></button>`;
  }).join('');
  const onlineBtn = t ? `<button type="button" class="mssg" onmousedown="event.preventDefault()" onclick="aoFixOnline()"><span><span class="ms" style="font-size:14px;vertical-align:-2px;margin-right:4px">travel_explore</span>Cari “${esc(t)}” di internet &amp; dataset…</span></button>` : '';
  box.innerHTML = rows + onlineBtn;
}
function aoFixPick(w) {
  const inp = $('aoFixIn'); if (!inp) return;
  inp.value = w;
  aoFixSave();
}
async function aoFixOnline() {
  const tgt = aoFixTarget(), e = tgt && tgt.log[tgt.idx];
  const t = clean(e?.t || '');
  if (!t) return;
  await kbEnsure();
  if (!KBO[t] || KBO[t].state !== 'done') {
    toast(`Mencari “${t}” di basis data dan internet…`);
    try { await kbFindQ(t); } catch (_) { toast('Gagal mencari di internet'); }
  }
  aoFixSugRender();
}
function aoFixClose() {
  $('aoFixModal').style.display = 'none';
  $('aoFixImg').removeAttribute('src');
  if ($('aoFixSug')) $('aoFixSug').innerHTML = '';
  AO_FIX = null;
}
function aoFixSave() {
  const tgt = aoFixTarget(), e = tgt && tgt.log[tgt.idx];
  if (!e) { aoFixClose(); return; }
  const w = clean($('aoFixIn').value || '');
  if (w.length < 2) { toast('Masukkan kata minimal 2 huruf'); return; }
  e.w = w;
  delete e.aoUnk;
  if (!e.t) { e.t = msdDetectHead(w); e.c = adReal(e.t) ? 'seen' : 'skip'; }
  if (tgt.scope === 'live') {
    if (!used.has(w)) { used.add(w); usedChanged(); }
    if (!WSET.has(w)) oodRecord(w, true);
    adSave();
    if ($('msModal').style.display === 'flex') {
      msAoUnkRender();
      if ($('oodReview').parentElement === $('msReview')) oodPrepare(oodPending(), trapPending(), matchResearch());
    }
  } else if (tgt.scope === 'inbox') {
    tgt.match.used = tgt.match.used || [];
    if (!tgt.match.used.includes(w)) tgt.match.used.push(w);
    if (!WSET.has(w)) {
      oodRecord(w, false);
      if (Array.isArray(tgt.inbox.words) && !tgt.inbox.words.includes(w)) tgt.inbox.words.push(w);
    }
    storeInbox();
    msAoUnkRender();
    if ($('oodReview').parentElement === $('msReview')) oodPrepare(tgt.inbox.words, tgt.inbox.traps, tgt.inbox.research);
  } else {
    tgt.match.used = tgt.match.used || [];
    if (!tgt.match.used.includes(w)) tgt.match.used.push(w);
    if (!WSET.has(w)) oodRecord(w, false);
    msPersist();
    if ($('msdModal').style.display === 'flex') msdRender();
    if (tgt.scope === 'edit') msAoUnkRender();
  }
  aoFixClose();
  toast('Kata disimpan: ' + w);
}
function aoFixDismiss() {
  const tgt = aoFixTarget(), e = tgt && tgt.log[tgt.idx];
  if (!e) { aoFixClose(); return; }
  delete e.aoUnk;
  if (tgt.scope === 'live') { adSave(); msAoUnkRender(); }
  else if (tgt.scope === 'inbox') { storeInbox(); msAoUnkRender(); }
  else { msPersist(); if ($('msdModal').style.display === 'flex') msdRender(); if (tgt.scope === 'edit') msAoUnkRender(); }
  aoFixClose();
  toast('Penanda perlu dicek dihapus');
}
function msdCommit() { msPersist(); }
function msdSetT(i, v) { const m = MATCHES.find(x => x.id === MSD), e = m && m.log[i]; if (!e) return; const t = clean(v || ''); e.t = t; e.c = !t || !adReal(t) ? 'skip' : 'seen'; delete e.alts; msdCommit(); }
function msdSetW(i, v) {
  const m = MATCHES.find(x => x.id === MSD), e = m && m.log[i]; if (!e) return; const w = clean(v || ''), old = e.w; m.used = m.used || [];
  if (old && old !== w && !m.log.some((x, k) => k !== i && x.w === old)) m.used = m.used.filter(x => x !== old);
  if (w) { e.w = w; if (!m.used.includes(w)) m.used.push(w); } else delete e.w;
  msdCommit();
}
function msdPred(ev, i) {
  ev.stopPropagation(); const m = MATCHES.find(x => x.id === MSD); if (!m) return; const r = msdAssign(m)[i], t = (m.log[i] && m.log[i].t) || '';
  const list = r.c.concat(r.p.filter(x => !r.c.includes(x))).slice(0, 40);
  showMenu(ev, list.map(w => ({ t: w.startsWith(t) ? `<span><b style="color:var(--ok)">${esc(t)}</b><span>${esc(w.slice(t.length))}</span></span>` : `<span>${esc(w)}</span>`, cls: 'pk', fn: `msdPick(${i},'${w}')` })), { left: true, gap: 4, compact: true, maxH: 'min(55vh,400px)' });
}
function msdPick(i, w) { msdSetW(i, w); msdRender(); }
function msdAddRow() { const m = MATCHES.find(x => x.id === MSD); if (!m) return; (m.log = m.log || []).push({ t: '', c: 'skip' }); MSDE.add(m.log.length - 1); MSDSNAP[m.log.length - 1] = { e: { t: '', c: 'skip' }, used: (m.used || []).slice(), isNew: true }; msdSaveRender(); setTimeout(() => { const r = [...document.querySelectorAll('#msdTbl .msin.t')].pop(); if (r) { r.focus(); r.scrollIntoView({ block: 'nearest' }); } }, 30); }
function msdDel(i) { MSDO.clear(); MSDE.clear(); Object.keys(MSDSNAP).forEach(k => delete MSDSNAP[k]); const m = MATCHES.find(x => x.id === MSD); if (!m || !m.log[i]) return; const e = m.log[i]; m.log.splice(i, 1); if (e.w && !m.log.some(x => x.w === e.w)) m.used = (m.used || []).filter(x => x !== e.w); msdSaveRender(); }
function msdValid(i) { const m = MATCHES.find(x => x.id === MSD), e = m && m.log[i]; if (!e) return; markAddedTraps([e.t]); e.c = 'seen'; msdSaveRender(); toast(`“${e.t}” ditandai valid`); }
function msdBanGo(side, w) {      // kembali ke daftar match dengan ban itu langsung difilter
  const S = side === 'me' ? MSF.banMe : MSF.banOpp; S.add(w); MSF.banOpenAcc = true; MSF.open = ''; msdClose(); ADMAIN = 'store'; if ($('adModal').style.display !== 'flex') openAd(); renderAd();
}
async function msdDelMatch() { const m = MATCHES.find(x => x.id === MSD); if (!m || !await window.whConfirm(`Hapus match melawan ${msOppNorm(m.opp) || 'Lawan'}? Tidak bisa dikembalikan.`)) return; MATCHES = MATCHES.filter(x => x.id !== m.id); msPersist(); msdClose(); renderAd(); }
let MSPOPP = '', MSPTAB = '', MSP_FILTER_OPEN = false;
const MSPO = new Set(), MSPX = new Set(), MSPS = {};
function msprSort(k) { MSPS[k] = (MSPS[k] || -1) * -1; msprKeep(); }
const MSPF = { q: '', res: '', mode: '' };
function msprListRender() {      // daftar match di profil: mengikuti cari, Status, dan Mode
  const el = $('msprList'); if (!el) return;
  const ms = MATCHES.filter(m => MSPOPP === '*' || msKey(m.opp) === msKey(MSPOPP)), q = MSPF.q.trim().toLowerCase(), f = MSPF.mode;
  const list = ms.filter(m => (!q || ((m.desc || '') + ' ' + (m.replay || '')).toLowerCase().includes(q)) && (!MSPF.res || (MSPF.res === 'none' ? !m.res : m.res === MSPF.res)) && (!f || (/^ranked\d$/.test(f) ? (m.gm || 'ranked') === 'ranked' && String(msRl(m)) === f.slice(6) : (m.gm || 'ranked') === f)));
  el.innerHTML = list.length ? mslTable(list, true) : '<div class="status">Tidak ada match yang cocok.</div>';
  const cnt = $('msprCnt'); if (cnt) cnt.textContent = `${list.length} dari ${ms.length}`;
}
function msprOpen(opp) { MSPOPP = opp === '*' ? '*' : msOppNorm(opp); MSPF.q = ''; MSPF.res = ''; MSPF.mode = ''; MSPTAB = ''; MSPAF = false; MSP_FILTER_OPEN = false; MSPO.clear(); MSPX.clear(); msprRender(); $('msprModal').style.display = 'flex'; }
let MSPAF = false;
function msprTab(tab) { MSPTAB = tab; msprKeep(); }
function msprAf() { MSPAF = !MSPAF; msprKeep(); }
function msprKeep() { const b = $('msprBody'), y = b.scrollTop; msprRender(); b.scrollTop = y; }
function msprTog(k) { MSPO.has(k) ? MSPO.delete(k) : MSPO.add(k); msprKeep(); }
function msprMore(k) { MSPX.add(k); msprKeep(); }
function msprLess(k) { MSPX.delete(k); msprKeep(); }
function msKillers(m) {      // sama dengan aturan merah di Urutan scan: kemunculan pertama yang melebihi total solve, atau ditandai Terpakai
  const cnt = {}, out = [];
  (m.log || []).forEach(e => {
    if (!e || !e.t || (e.c === 'skip' && !VALIDM.has(e.t))) return;
    cnt[e.t] = (cnt[e.t] || 0) + 1;
    if ((e.c === 'spent' || cnt[e.t] > startCount(e.t)) && !out.includes(e.t)) out.push(e.t);
  });
  return out;
}
function msprRender() {
  const opp = MSPOPP, key = msKey(opp), ms = MATCHES.filter(m => opp === '*' || msKey(m.opp) === key), n = x => x.toLocaleString('id-ID');
  const w = ms.filter(m => m.res === 'win').length, l = ms.filter(m => m.res === 'lose').length, dec = w + l;
  const top = fn => { const c = new Map(); ms.forEach(m => fn(m).forEach(x => c.set(x, (c.get(x) || 0) + 1))); return [...c].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1)); };
  const tbl = (k, title, arr0) => {      // tiga kolom item (kata + jumlah samar), warna menurut tingkat bahaya; judul "Jumlah" bisa diklik untuk mengurutkan
    const dir = MSPS[k] || -1, arr = arr0.slice().sort((x, y) => (x[1] - y[1]) * dir || (x[0] < y[0] ? -1 : 1)), open = MSPX.has(k), list = open ? arr : arr.slice(0, 9);
    const cell = ([t, cc]) => { const col = SIG4[cls4(tier(endCount(t), Math.max(solvesLeft(t), 0)))]; return `<button type="button" class="mspi${MSPO.has(k + '|' + t) ? ' on' : ''}" onclick="msprTog('${k}|${t}')"><b style="color:${col}">${t}</b><small>${cc}×</small></button>`; };
    let trs = '';
    for (let q = 0; q < list.length; q += 3) {
      const g = [list[q], list[q + 1], list[q + 2]];
      trs += `<tr>${g.map(x => `<td>${x ? cell(x) : ''}</td>`).join('')}</tr>${g.map(x => x && MSPO.has(k + '|' + x[0]) ? blDetail(x[0], 3) : '').join('')}`;
    }
    const more = arr.length > 9 ? `<tr><td colspan="3"><button type="button" class="msmorerow" onclick="${open ? 'msprLess' : 'msprMore'}('${k}')">${open ? 'Sembunyikan' : `Lihat ${n(arr.length - 9)} lagi`}</button></td></tr>` : '';
    return `<section class="msps"><table class="bltab mst msp2"><colgroup><col style="width:33.34%"><col style="width:33.33%"><col style="width:33.33%"></colgroup><thead><tr><th colspan="2">${title}</th><th class="r"><button type="button" class="msth on" onclick="msprSort('${k}')">Jumlah<span class="ms">${dir > 0 ? 'arrow_upward' : 'arrow_downward'}</span></button></th></tr></thead><tbody>${trs}${more}</tbody></table></section>`;
  };
  const trapTop = top(m => (m.log || []).filter(e => e.c !== 'skip' && e.t).map(e => e.t)), banTop = top(m => msBans(m).opp);
  const killTop = top(msKillers);      // trap pembunuh di semua match (menang maupun kalah): awalan yang muncul padahal solve-nya sudah habis, atau ditandai Terpakai
  let pr = [], sg = [], ready = true; try { ready = rk(); } catch (e) { ready = false; }
  if (ready) try {
    const oppB = banTop.slice(0, 4).map(x => x[0]); if (oppB.length) pr = oppPredict(oppB, 2).map(x => ({ t: x.t, sc: x.score }));
    const M = MAXLEN[GM], cand = new Map(), mx = Math.max(1e-9, ...pr.map(x => x.sc)), tm = trapTop.length ? trapTop[0][1] : 1;
    pr.forEach(x => cand.set(x.t, x.sc / mx));
    trapTop.slice(0, 12).forEach(([t, c]) => { if (t.length >= 2 && t.length <= M && startCount(t) >= 2) cand.set(t, (cand.get(t) || 0) + c / tm * 0.8); });
    sg = [...cand].filter(([t]) => !BL.has(t)).sort((x, y) => y[1] - x[1]).slice(0, 8).map(([t]) => ({ t }));
  } catch (e) { }
  const prAll = pr, sgSet = new Set(sg.map(x => x.t)); if (MSPAF) pr = pr.filter(x => { for (let i = 0; i < x.t.length - 1; i++) if (sgSet.has(x.t.slice(i))) return false; return true; });      // setelah rekomendasi di atas dikuban: buang trap yang tertutup ban itu (trap itu sendiri atau ekornya)
  const pbox = (k, title, arr, col, none, ex) => `<section class="msps"><table class="bltab mst msp2"><thead><tr><th class="mspht">${title}${ex || ''}</th></tr></thead><tbody>${arr.length ? `<tr><td class="mspc"><div class="mspp">${arr.map(x => `<button type="button" class="pp${MSPO.has(k + '|' + x.t) ? ' on' : ''}" style="color:${col};border-color:color-mix(in srgb,${col} 55%,transparent)" data-tip="${Math.max(solvesLeft(x.t), 0)} solve, ${endCount(x.t)} akhiran" onclick="msprTog('${k}|${x.t}')">${x.t}<small>${Math.max(solvesLeft(x.t), 0)}</small></button>`).join('')}</div></td></tr>${arr.filter(x => MSPO.has(k + '|' + x.t)).map(x => blDetail(x.t, 1)).join('')}` : `<tr><td class="mspe">${none}</td></tr>`}</tbody></table></section>`;
  const tabs = [
    ['ban', 'Ban', banTop.length, () => tbl('bo', 'Ban Dia', banTop)],
    ['prediction', 'Rekomendasi', opp !== '*' && (prAll.length || sg.length), () =>
      (sg.length ? pbox('sg', 'Rekomendasi Ban', sg, '#ffb020') : '') +
      (prAll.length ? pbox('pr', 'Prediksi Trap', pr, PREDC,
        'Semua prediksi tertutup rekomendasi Ban.', `<button type="button" class="msfilt msprf${MSPAF ? ' on' : ''}" onclick="msprAf()" aria-pressed="${MSPAF}" data-tip="Trap yang masih lolos jika rekomendasi Ban diterapkan">After Ban</button>`) : '')],
    ['favorite', 'Andalan', trapTop.length, () => tbl('tr', 'Trap Andalan', trapTop)],
    ['killer', 'Pembunuh', killTop.length, () => tbl('ls', 'Trap Pembunuh', killTop)]
  ].filter(tab => tab[2]);
  const active = tabs.find(tab => tab[0] === MSPTAB) || tabs[0];
  MSPTAB = active?.[0] || '';
  const trapPanel = active ? `<section class="mspr-insights"><div class="seg mspr-tabs" aria-label="Statistik trap pemain">${tabs.map(([id, label]) => `<button type="button" class="dbt${id === MSPTAB ? ' active' : ''}" aria-pressed="${id === MSPTAB}" onclick="msprTab('${id}')">${label}</button>`).join('')}</div><div class="mspr-insight-body">${active[3]()}</div></section>` : '';
  $('msprTitle').textContent = opp === '*' ? 'Semua Lawan' : (msOppNorm(opp) || 'Lawan');
  $('msprBody').innerHTML = ms.length ? `<section class="mspr-summary"><table class="bltab mst"><tbody><tr><td>Total match</td><td class="r">${n(ms.length)}</td></tr>${dec ? `<tr><td>Win / Lose</td><td class="r"><span style="color:var(--ok)">${w}</span>/<span style="color:#ff5f7e">${l}</span></td></tr><tr><td>Win Rate</td><td class="r">${Math.round(w / dec * 100)}%</td></tr>` : ''}${ms.length > dec ? `<tr><td>Unknown</td><td class="r">${n(ms.length - dec)}</td></tr>` : ''}</tbody></table></section>
    ${trapPanel}
    <section class="msps mspm"><div class="msbt">Riwayat Match <small id="msprCnt"></small></div><div class="mspr-history-card">
      <div class="msfil"><input type="search" id="msprQ" placeholder="Cari deskripsi atau kode replay…" autocomplete="off" spellcheck="false" value="${esc(MSPF.q)}" oninput="MSPF.q=this.value;msprListRender()"></div>
      <details class="profile-filter"${MSP_FILTER_OPEN ? ' open' : ''} ontoggle="MSP_FILTER_OPEN=this.open">
        <summary class="azacc"><span class="ms">tune</span>Filter<span class="azsum">${MSPF.res || MSPF.mode ? '<b class="azreset" data-tip="Klik untuk kembali ke default" onclick="event.preventDefault();event.stopPropagation();MSPF.res=\'\';MSPF.mode=\'\';msprKeep()">Aktif</b>' : 'Default'}</span><span class="ms ch">expand_more</span></summary>
        <div class="msfil3">${msDD('res','mspr')}${msDD('mode','mspr')}</div>
      </details><div id="msprList"></div></div></section>` : '';
  msprListRender();
  blFitDet();
}
const MSDDF = {
  res: { t: 'Status', o: [['', 'Semua', '#f3f4f6'], ['win', 'Win', '#4ade80'], ['lose', 'Lose', '#ff5f7e'], ['none', 'Unknown', '#8b92a5']] },
  mode: { t: 'Mode', o: [['', 'Semua', '#f3f4f6'], ['normal', 'Normal', '#ffcc44'], ['brutal', 'Brutal', '#ff9f43'], ['ranked', 'Ranked', '#f3f4f6'], ['ranked5', 'Normal', '#ff5f7e', 'Ranked (5)'], ['ranked6', 'Legend', '#d56bff', 'Ranked (6)'], ['ranked7', 'Mythic', '#ff3b3b', 'Ranked (7)']] }
};
const msddSt = c => c === 'mspr' ? MSPF : MSF;
function msDD(k, c) {      // tombol filter berlabel; menunya memakai gaya menu yang sama dengan dropdown Mode di header
  const d = MSDDF[k], v = msddSt(c)[k] || '', o = d.o.find(x => x[0] === v) || d.o[0];
  return `<label>${d.t}<button type="button" class="msdd" onclick="msddOpen(event,'${k}','${c}')"><span style="color:${o[2]}">${o[3] || o[1]}</span><span class="ms">expand_more</span></button></label>`;
}
function msArchiveSelect(k) {
  const field = MSDDF[k];
  return `<label>${field.t}<select class="num" onchange="msFilt('${k}',this.value)">${field.o.map(([value, label, , full]) =>
    `<option value="${value}"${(MSF[k] || '') === value ? ' selected' : ''}>${full || label}</option>`).join('')}</select></label>`;
}
function msddOpen(ev, k, c) {
  const d = MSDDF[k], v = msddSt(c)[k] || '', ck = on => `<span class="ms" style="margin-left:auto;width:16px;margin-right:-4px;font-size:16px;color:currentColor">${on ? 'check' : ''}</span>`;
  showMenu(ev, d.o.map(o => ({ t: `<span style="${o[0].length > 6 ? 'margin-left:18px;' : ''}margin-right:22px">${o[1]}</span>${ck(o[0] === v)}`, fn: `msddSet('${k}','${o[0]}','${c}')`, cls: o[0] === v ? 'on' : '', oc: o[2] })), { left: true, gap: 8, compact: true });
}
function msddSet(k, v, c) { if (c === 'mspr') { MSPF[k] = v; msprKeep(); } else msFilt(k, v); }
function msFilt(k, v) { MSF[k] = v; MSF.open = ''; msStore(); }
function msBan(side, w) { const S = side === 'me' ? MSF.banMe : MSF.banOpp; S.has(w) ? S.delete(w) : S.add(w); MSF.open = ''; msStore(); }
function msCopy(id) { const m = MATCHES.find(x => x.id === id); if (!m || !m.replay) return; try { navigator.clipboard.writeText(m.replay); toast('Kode replay disalin'); } catch (e) { toast('Tidak bisa menyalin'); } }
function msMore(kind, id) { MSF[kind].add(id); msStore(); }
const MSS = { k: 'd', d: -1 };      // urutan daftar match: p = pemain, d = waktu, s = status
const msShort = ts => { try { const d = new Date(ts); return d.toLocaleDateString('en-GB', { day: '2-digit', month: '2-digit', year: '2-digit' }) + ' ' + d.toLocaleTimeString('id-ID', { hour: '2-digit', minute: '2-digit' }); } catch (e) { return ''; } };
function msSort(k) { if (MSS.k === k) MSS.d = -MSS.d; else { MSS.k = k; MSS.d = k === 'p' ? 1 : -1; } if ($('msprModal') && $('msprModal').style.display === 'flex') msprListRender(); else msStore(); }
const MSSEL = new Set(); let MSVIS = [];      // pilihan baris untuk hapus massal
function msSelTog(id, on) { on ? MSSEL.add(id) : MSSEL.delete(id); msStore(); }
function msSelAll(on) { MSVIS.forEach(id => on ? MSSEL.add(id) : MSSEL.delete(id)); msStore(); }
function msSelClear() { MSSEL.clear(); msStore(); }
function msSelPred() {      // prediksi giliran pertama untuk match terpilih yang punya hasil (Win atau Lose) dan scan; giliran yang kamu isi sendiri tidak ditimpa
  const ms = [...MSSEL].map(id => MATCHES.find(m => m.id === id)).filter(Boolean); let ok = 0, keep = 0, skip = 0;
  ms.forEach(m => { if (m.first && !m.firstAuto) { keep++; return; } const f = msPredFirst(m); if (!f) { skip++; return; } m.first = f; m.firstAuto = true; ok++; });
  if (ok) msPersist(); msStore();
  toast(`${ok} giliran diprediksi` + (keep ? `, ${keep} diisi manual dilewati` : '') + (skip ? `, ${skip} belum bisa (butuh Win atau Lose dan scan)` : ''));
}
async function msSelDel() {
  const ids = [...MSSEL].filter(id => MATCHES.some(m => m.id === id)); if (!ids.length) return;
  if (!await window.whConfirm(`Hapus ${ids.length} match? Tidak bisa dikembalikan.`)) return;
  MATCHES = MATCHES.filter(m => !MSSEL.has(m.id)); MSSEL.clear(); msPersist(); msStore();
}
const MS_LIST_PAGE = 50;
let MS_LIST_LIMIT = MS_LIST_PAGE;
function msListMore() { MS_LIST_LIMIT += MS_LIST_PAGE; const b = $('adBody'), y = b ? b.scrollTop : 0; msStore(); if (b) b.scrollTop = y; }
function mslTable(list, fromProfile) {
  const st = m => m.res === 'win' ? 0 : m.res === 'lose' ? 1 : 2, md = m => ({ normal: 0, brutal: 1, ranked: 2 }[m.gm || 'ranked'] * 10 + ((m.gm || 'ranked') === 'ranked' ? msRl(m) : 0)), key = { p: m => (m.opp || 'Lawan').toLowerCase(), d: m => new Date(m.ts).getTime() || 0, m: md, s: st }[MSS.k];
  const a = list.slice().sort((x, y) => { const u = key(x), v = key(y); return (u < v ? -1 : u > v ? 1 : 0) * MSS.d || (new Date(y.ts) - new Date(x.ts)); });
  const th = (k, t, cls) => `<th class="c-${k} ${cls || ''}"><button type="button" class="msth${MSS.k === k ? ' on' : ''}" onclick="msSort('${k}')">${t}${MSS.k === k ? `<span class="ms">${MSS.d > 0 ? 'arrow_upward' : 'arrow_downward'}</span>` : ''}</button></th>`;
  const badge = r => r === 'win' ? '<span class="msr g">Win</span>' : r === 'lose' ? '<span class="msr r">Lose</span>' : '<span class="msr">Unknown</span>';
  if (!fromProfile) { MSVIS = a.map(m => m.id); [...MSSEL].forEach(id => { if (!MATCHES.some(m => m.id === id)) MSSEL.delete(id); }); }
  const nsel = fromProfile ? 0 : MSVIS.filter(id => MSSEL.has(id)).length, allsel = !fromProfile && MSVIS.length > 0 && nsel === MSVIS.length;
  const selTh = fromProfile ? '' : `<th class="sel"><input type="checkbox" onclick="msSelAll(this.checked)" aria-label="Pilih semua"${allsel ? ' checked' : ''}></th>`;
  const page = fromProfile ? a : a.slice(0, MS_LIST_LIMIT), rem = fromProfile ? 0 : a.length - page.length;
  return `<table class="bltab mst mslt"><thead><tr>${selTh}${th('p', 'Pemain')}${th('d', 'Waktu')}${th('m', 'Mode', 'mode-right')}${th('s', 'Status', 'r')}</tr></thead><tbody>${page.map(m => `<tr onclick="${fromProfile ? 'msprClose();' : ''}msdOpen('${m.id}')">${fromProfile ? '' : `<td class="sel" onclick="event.stopPropagation()"><input type="checkbox" onchange="msSelTog('${m.id}',this.checked)"${MSSEL.has(m.id) ? ' checked' : ''}></td>`}<td class="mspn"><b>${esc(msOppNorm(m.opp) || 'Lawan')}</b>${m.desc ? `<small>${esc(m.desc)}</small>` : ''}</td><td class="msdt2">${msShort(m.ts)}</td><td class="msmd" style="color:${msModeCol(m)}">${esc(msModeLbl(m))}</td><td class="r">${badge(m.res)}</td></tr>`).join('')}</tbody></table>${rem > 0 ? `<button type="button" class="more" onclick="msListMore()">+${rem.toLocaleString('id-ID')} tampilkan</button>` : ''}`;
}
function msbReset() { MSF.res = ''; MSF.mode = ''; MSF.banMe.clear(); MSF.banOpp.clear(); MSF.q_opp = ''; MSF.q_me = ''; MSF.open = ''; msStore(); }
function msbExp(side) { MSF.bx = MSF.bx || {}; MSF.bx[side] = !MSF.bx[side]; msStore(); }
function msbFit() {
  document.querySelectorAll('#adBody .msbl2[data-total]').forEach(c => {
    const chips = [...c.querySelectorAll('.msbp')], more = c.querySelector('.msbmore'), total = +c.dataset.total; if (!chips.length || !more) return;
    let k = chips.length; const apply = () => { chips.forEach((x, i) => x.style.display = i < k ? '' : 'none'); more.style.display = total > k ? '' : 'none'; more.textContent = `+${(total - k).toLocaleString('id-ID')}`; };
    apply(); const rows = () => { const cs = [...chips.slice(0, k), ...(total > k ? [more] : [])].map(e => e.offsetTop + e.offsetHeight / 2).sort((x, y) => x - y); let n = 0, last = -1e9; cs.forEach(v => { if (v - last > 8) n++; last = v; }); return n; };
    const tops = chips.map(x => x.offsetTop), uniq = [...new Set(tops)].sort((a, b) => a - b); if (uniq.length > 2) k = tops.filter(t => t <= uniq[1]).length;
    apply(); while (k > 0 && rows() > 2) { k--; apply(); }
  });
}
addEventListener('resize', () => { if (typeof ADMAIN !== 'undefined' && ADMAIN === 'store') msbFit(); });
function msFilterOverlay(details) {
  if (!details?.isConnected) return;
  MSF.banOpenAcc = details.open;
  const panel = details.querySelector('.ms-filter-overlay');
  if (!panel?.showPopover) return;
  if (!details.open) {
    if (panel.matches(':popover-open')) panel.hidePopover();
    return;
  }
  const rect = details.getBoundingClientRect();
  const body = $('adBody'), bounds = body.getBoundingClientRect();
  const left = Math.max(rect.left, bounds.left);
  const right = Math.min(rect.right, bounds.left + body.clientWidth);
  const roomBelow = innerHeight - rect.bottom - 20;
  const roomAbove = rect.top - 20;
  const above = roomBelow < 180 && roomAbove > roomBelow;
  panel.style.left = left + 'px';
  panel.style.width = Math.max(0, right - left) + 'px';
  panel.style.maxHeight = Math.min(365, Math.max(100, above ? roomAbove : roomBelow)) + 'px';
  panel.style.top = above ? 'auto' : rect.bottom + 'px';
  panel.style.bottom = above ? innerHeight - rect.top + 'px' : 'auto';
  if (!panel.matches(':popover-open')) panel.showPopover();
  msbFit();
}
document.addEventListener('click', event => {
  const details = document.querySelector('#adBody .msban[open]');
  if (details && !details.contains(event.target)) details.open = false;
}, true);
document.addEventListener('keydown', event => {
  const details = document.querySelector('#adBody .msban[open]');
  if (event.key === 'Escape' && details) {
    details.open = false;
    event.stopImmediatePropagation();
  }
}, true);
$('adBody').addEventListener('scroll', () => {
  const details = $('adBody').querySelector('.msban[open]');
  if (details) msFilterOverlay(details);
}, { passive: true });
addEventListener('resize', () => msFilterOverlay(document.querySelector('#adBody .msban[open]')));
function msBulkRender() {
  const count = $('msArchiveCount');
  if (count) count.textContent = msArchiveCount();
  $('adBulk').innerHTML = MSSEL.size ? `<button type="button" onclick="msSelPred()" title="Prediksi giliran pertama untuk match terpilih"><span class="ms">swap_horiz</span>Prediksi Giliran</button>
    <button type="button" class="bulk-danger" onclick="msSelDel()"><span class="ms">delete</span>Hapus</button>
    <button type="button" onclick="msSelClear()">Batal</button>` : '';
}
function msStore() {
  const body = $('adBody'); if (!body) return;
  const q = MSF.q.trim().toLowerCase(), n = x => x.toLocaleString('id-ID');
  const bansOf = side => [...new Set(MATCHES.flatMap(m => (m.bans && m.bans[side]) || []))].sort();
  const list = MATCHES.filter(m => (!q || (m.opp + ' ' + m.desc + ' ' + m.replay).toLowerCase().includes(q)) && (!MSF.res || (MSF.res === 'none' ? !m.res : m.res === MSF.res)) && ((f, g) => !f || (/^ranked\d$/.test(f) ? g === 'ranked' && String(msRl(m)) === f.slice(6) : g === f))(MSF.mode, m.gm || 'ranked') && [...MSF.banMe].every(w => msBans(m).me.includes(w)) && [...MSF.banOpp].every(w => msBans(m).opp.includes(w)));
  const chips = (side, S) => { const a = bansOf(side); return a.length ? `<div class="msbl"><span>${side === 'me' ? 'Ban kamu' : 'Ban lawan'}</span><div class="blch2">${a.map(w => `<button type="button" class="msbp${S.has(w) ? ' on' : ''}" onclick="msBan('${side}','${w}')">${w}</button>`).join('')}</div></div>` : ''; };
  const resBadge = r => r === 'win' ? '<span class="msr g">Win</span>' : r === 'lose' ? '<span class="msr r">Lose</span>' : '<span class="msr">Unknown</span>';
  const card = m => {
    const open = MSF.open === m.id, ws = m.used || [], tl = ws.reduce((a, w) => a + w.length, 0), lg = m.log || [], off = m.off || 0;
    let det = '';
    if (open) {
      const allW = MSF.words.has(m.id), allS = MSF.scans.has(m.id);
      const wl = (allW ? ws : ws.slice(0, 120)).map(w => `<span class="bw">${w}</span>`).join('') + (!allW && ws.length > 120 ? `<button type="button" class="blmore" onclick="msMore('words','${m.id}')">+${n(ws.length - 120)}</button>` : '');
      const sl = lg.map((e, i) => `<span class="bw" title="${e.c === 'skip' && !VALIDM.has(e.t) ? 'Unchecked' : ''}"><i class="msn">${off + i + 1}</i>${e.t}</span>`);
      det = `<div class="msd" onclick="event.stopPropagation()">
        ${m.desc ? `<div class="msdesc">${esc(m.desc)}</div>` : ''}
        ${m.replay ? `<div class="msrp"><span>Kode replay</span><code>${esc(m.replay)}</code><button type="button" class="sm" onclick="msCopy('${m.id}')" title="Salin"><span class="ms">content_copy</span></button></div>` : ''}
        <div class="msstat"><span><b>${n(lg.length)}</b> ronde scan</span><span><b>${n(ws.length)}</b> kata terpakai</span><span><b>${n(tl)}</b> huruf</span><span><b>${ws.length ? (tl / ws.length).toFixed(2) : '0'}</b> rata-rata panjang</span><span>mode <b>${esc(m.gm || '')}</b></span></div>
        <div class="msbl"><span>Ban kamu</span><div class="blch2">${((m.bans && m.bans.me) || []).map(w => `<span class="msbp">${w}</span>`).join('') || '<span class="status" style="padding:0">Tidak ada</span>'}</div></div>
        <div class="msbl"><span>Ban lawan</span><div class="blch2">${((m.bans && m.bans.opp) || []).map(w => `<span class="msbp">${w}</span>`).join('') || '<span class="status" style="padding:0">Tidak ada</span>'}</div></div>
        <div class="msbl"><span>Urutan scan (${n(lg.length)})</span><div class="blch2">${(lg.length ? (allS ? sl : sl.slice(0, 80)).join('') + (!allS && sl.length > 80 ? `<button type="button" class="blmore" onclick="msMore('scans','${m.id}')">+${n(sl.length - 80)}</button>` : '') : '<span class="status" style="padding:0">Tidak ada</span>')}</div></div>
        <div class="msbl"><span>Word log (${n(ws.length)})</span><div class="blch2">${wl || '<span class="status" style="padding:0">Tidak ada</span>'}</div></div>
        <div class="row" style="gap:6px"><button type="button" onclick="msOpenSave('${m.id}')"><span class="ms">edit</span> Ubah</button><button type="button" onclick="msDel('${m.id}')" style="margin-left:auto;border-color:#ff5f7e;color:#ff5f7e"><span class="ms">delete</span> Hapus</button></div>
      </div>`;
    }
    return `<div class="msc${open ? ' open' : ''}"><div class="msh" onclick="msTogOpen('${m.id}')"><b class="mso" onclick="event.stopPropagation();msprOpen('${esc(msOppNorm(m.opp))}')" title="Lihat profil lawan">${esc(msOppNorm(m.opp) || 'Lawan')}</b>${resBadge(m.res)}<span class="msdt">${msDate(m.ts)}</span><span class="ms ch">expand_more</span></div>${!open && m.desc ? `<div class="msdesc sm1">${esc(m.desc)}</div>` : ''}${det}</div>`;
  };
  const bcol = (side, S, title) => {      // pil diurutkan dari yang paling sering diban; maksimal 2 baris, sisanya "+N" (klik untuk membuka semua)
    const cnt = new Map(); MATCHES.forEach(m => msBans(m)[side].forEach(w => cnt.set(w, (cnt.get(w) || 0) + 1)));
    const bq = (MSF['q_' + side] || '').trim().toLowerCase().replace(/[^a-z]/g, '');
    const all = [...cnt].filter(([w]) => !bq || w.includes(bq)).sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1));
    const picked = [...S], rest = all.filter(([w]) => !S.has(w)).slice(0, 400), op = !!(MSF.bx && MSF.bx[side]), total = picked.length + rest.length;
    const pill = ([w, c], on) => `<button type="button" class="msbp${on ? ' on' : ''}" onclick="msBan('${side}','${w}')">${w}<small>${c}</small></button>`;
    return `<div class="msbc"><input type="search" class="num" placeholder="${title}…" autocomplete="off" spellcheck="false" value="${esc(MSF['q_' + side] || '')}" oninput="MSF['q_${side}']=this.value;msStore();var e=document.getElementById('msq_${side}');e.focus();e.setSelectionRange(e.value.length,e.value.length)" id="msq_${side}"><div class="blch2 msbl2" data-side="${side}"${op ? '' : ` data-total="${total}"`}>${picked.map(w => pill([w, cnt.get(w) || 0], true)).join('')}${rest.map(x => pill(x, false)).join('') || (picked.length ? '' : '<span class="status" style="padding:0">Tidak ada</span>')}${total ? `<button type="button" class="msbmore" onclick="msbExp('${side}')">${op ? 'Sembunyikan' : '+0'}</button>` : ''}</div></div>`;
  };
  const bans = `<details class="msban"${MSF.banOpenAcc ? ' open' : ''} ontoggle="msFilterOverlay(this)"><summary><span class="ms">filter_list</span> Filter${MSF.banMe.size + MSF.banOpp.size + (MSF.res ? 1 : 0) + (MSF.mode ? 1 : 0) ? ` <b>${MSF.banMe.size + MSF.banOpp.size + (MSF.res ? 1 : 0) + (MSF.mode ? 1 : 0)}</b>` : ''}${MSF.banMe.size + MSF.banOpp.size || MSF.res || MSF.mode || MSF.q_opp || MSF.q_me ? '<button type="button" class="sm msrst" onclick="event.preventDefault();event.stopPropagation();msbReset()">Reset Filter</button>' : ''}<span class="ms ch">expand_more</span></summary><div class="ms-filter-overlay" popover="manual"><div class="msfil3">${msArchiveSelect('res')}${msArchiveSelect('mode')}</div><div class="msbg"><div><span class="msbt">Ban Lawan</span>${bcol('opp', MSF.banOpp, 'Cari ban lawan')}</div><div><span class="msbt">Ban Kamu</span>${bcol('me', MSF.banMe, 'Cari ban kamu')}</div></div></div></details>`;
  if (!list.length) MSVIS = [];
  body.innerHTML = `<div class="archive-tools"><div class="msfil"><input type="search" id="msQ" placeholder="Cari lawan, deskripsi, atau kode replay…" autocomplete="off" spellcheck="false" value="${esc(MSF.q)}" oninput="MSF.q=this.value;MSF.open='';msStore();var e=document.getElementById('msQ');e.focus();e.setSelectionRange(e.value.length,e.value.length)"></div>${bans}</div><div class="mslist">${list.length ? mslTable(list) : `<div class="status">${MATCHES.length ? 'Tidak ada match yang cocok.' : 'Belum ada match. Simpan dengan ' + esc(SC.savematch || 'Alt+S') + '.'}</div>`}</div>`;
  msBulkRender();
  if (MSF.banOpenAcc) msFilterOverlay(body.querySelector('.msban'));
  body.querySelectorAll('select.gcol').forEach(gcolSync); msbFit();
}
function adInvalidateEditedAnswer(i) {
  if (i > 0) delete AD.log[i - 1].answered;
  delete AD.log[i].answered;
  answeredScans = null;
}
function adLogDel(i) { const e = AD.log[i]; if (!e) return; adInvalidateEditedAnswer(i); adUndoEffect(e); AD.log.splice(i, 1); ADLO.clear(); adSave(); renderAd(); renderGroups(); search(); }
async function adLogEdit(i) {
  const e = AD.log[i]; if (!e) return;
  const v = clean(await window.whPrompt('Koreksi awalan ronde ' + ((AD.off || 0) + i + 1) + ':', e.t) || '');
  if (!v || v === e.t) return;
  adInvalidateEditedAnswer(i); CONF_LAST = { v: '', t: 0 }; confSeen(v); adUndoEffect(e); e.t = v; e.c = AD.on ? adApply(v) : 'off'; adSave(); renderAd(); renderGroups(); search();
}
function adLogSet(i, v) {      // koreksi awalan langsung di sel
  const e = AD.log[i], t = clean(v || ''); if (!e || !t || t === e.t) { renderAd(); return; }
  adInvalidateEditedAnswer(i); CONF_LAST = { v: '', t: 0 }; confSeen(t); adUndoEffect(e); e.t = t; e.c = AD.on ? adApply(t) : 'off'; adSave(); renderAd(); renderGroups(); search();
}
function adLogValid(i) {      // awalan yang dianggap tidak valid ditandai valid sekali klik; peringatannya hilang dan awalan dicatat seperti scan biasa
  const e = AD.log[i]; if (!e) return;
  markAddedTraps([e.t]);
  e.c = 'seen'; AD.seen[e.t] = (AD.seen[e.t] || 0) + 1; adSave(); renderAd(); renderGroups(); search(); toast(`“${e.t}” ditandai valid`);
}
function adDismiss(t) { AD.manual = AD.manual.filter(prefix => prefix !== t); ADS.add(t); adSave(); renderGroups(); search(); }
const MS_INBOX_SEL = new Set(), MS_INBOX_PAGE = 50;
let MS_INBOX_LIMIT = MS_INBOX_PAGE;
function msInboxMore() { MS_INBOX_LIMIT += MS_INBOX_PAGE; const b = $('inboxModal')?.style.display === 'flex' && inboxTab === 'match' ? $('inboxBody') : $('adBody'), y = b ? b.scrollTop : 0; msInboxRender(b); if (b) b.scrollTop = y; }
function msInboxSelection(host) {
  const ids = MATCH_INBOX.map(item => item.id);
  for (const id of [...MS_INBOX_SEL]) if (!ids.includes(id)) MS_INBOX_SEL.delete(id);
  const picked = ids.filter(id => MS_INBOX_SEL.has(id));
  const root = host || ($('inboxModal')?.style.display === 'flex' && inboxTab === 'match' ? $('inboxBody') : $('adBody'));
  const all = root && root.querySelector('.ms-inbox-all');
  if (all) {
    all.checked = ids.length > 0 && picked.length === ids.length;
    all.indeterminate = picked.length > 0 && picked.length < ids.length;
  }
  const inModal = $('inboxModal')?.style.display === 'flex' && inboxTab === 'match';
  const bar = $('inboxMatchActions');
  if (bar) {
    const show = inModal && picked.length > 0;
    bar.hidden = !show;
    if (show) {
      $('inboxMatchSaveBtn').innerHTML = `<span class="ms" aria-hidden="true">save</span> Simpan (${picked.length})`;
      $('inboxMatchDelBtn').innerHTML = `<span class="ms" aria-hidden="true">close</span> Keluarkan (${picked.length})`;
    }
  }
  if ($('adModal')?.style.display === 'flex' && ADMAIN === 'inbox' && $('adBulk')) {
    $('adBulk').innerHTML = picked.length ? `<div class="bulk-action-row"><button type="button" class="bt-seen" onclick="msInboxBulkSave()"><span class="ms" aria-hidden="true">save</span> Simpan (${picked.length})</button><button type="button" class="bulk-danger" onclick="msInboxBulkDrop()"><span class="ms" aria-hidden="true">close</span> Keluarkan (${picked.length})</button></div>` : '';
  }
}
function msInboxSel(id, checked) {
  if (checked) MS_INBOX_SEL.add(id); else MS_INBOX_SEL.delete(id);
  msInboxSelection();
}
function msInboxSelAll(checked, el) {
  MATCH_INBOX.forEach(item => checked ? MS_INBOX_SEL.add(item.id) : MS_INBOX_SEL.delete(item.id));
  const tbl = el && el.closest('table');
  if (tbl) tbl.querySelectorAll('input[data-inbox-match]').forEach(cb => { cb.checked = checked; });
  msInboxSelection(tbl && tbl.parentElement);
}
function msInboxRefresh() {
  const badge = $('inboxModal')?.querySelector('[data-inbox="match"] small');
  if (badge) badge.textContent = MATCH_INBOX.length || '';
  if ($('inboxModal')?.style.display === 'flex' && inboxTab === 'match') inboxOpen('match');
  if ($('adModal')?.style.display === 'flex') renderAd();
}
function msInboxSave(id) {
  const item = MATCH_INBOX.find(x => x.id === id);
  if (!item) return;
  MATCHES.unshift(item.match);
  MATCH_INBOX = MATCH_INBOX.filter(x => x.id !== id);
  MS_INBOX_SEL.delete(id);
  msPersist(); storeInbox();
  toast('Match disimpan');
  msInboxRefresh();
}
function msInboxDrop(id) {
  if (!MATCH_INBOX.some(x => x.id === id)) return;
  MATCH_INBOX = MATCH_INBOX.filter(x => x.id !== id);
  MS_INBOX_SEL.delete(id);
  storeInbox();
  toast('Match dikeluarkan dari Inbox');
  msInboxRefresh();
}
function msInboxBulkSave() {
  const picked = MATCH_INBOX.filter(x => MS_INBOX_SEL.has(x.id));
  if (!picked.length) return;
  const ids = new Set(picked.map(x => x.id));
  for (let i = picked.length - 1; i >= 0; i--) MATCHES.unshift(picked[i].match);
  MATCH_INBOX = MATCH_INBOX.filter(x => !ids.has(x.id));
  ids.forEach(id => MS_INBOX_SEL.delete(id));
  msPersist(); storeInbox();
  toast(`${picked.length} match disimpan`);
  msInboxRefresh();
}
function msInboxBulkDrop() {
  const picked = MATCH_INBOX.filter(x => MS_INBOX_SEL.has(x.id));
  if (!picked.length) return;
  const ids = new Set(picked.map(x => x.id));
  MATCH_INBOX = MATCH_INBOX.filter(x => !ids.has(x.id));
  ids.forEach(id => MS_INBOX_SEL.delete(id));
  storeInbox();
  toast(`${picked.length} match dikeluarkan dari Inbox`);
  msInboxRefresh();
}
function msInboxRender(host = $('adBody')) {
  const page = MATCH_INBOX.slice(0, MS_INBOX_LIMIT), rem = MATCH_INBOX.length - page.length;
  host.innerHTML = MATCH_INBOX.length ? `<table class="bltab inbox-table inbox-words-table"><thead><tr><th class="sel" scope="col"><input type="checkbox" class="ms-inbox-all" aria-label="Pilih semua match" onchange="msInboxSelAll(this.checked,this)"></th><th scope="col">Match</th><th colspan="2" class="table-action-heading inbox-actions-heading" scope="colgroup">Aksi</th></tr></thead><tbody>${page.map(item => `<tr><td class="sel"><input type="checkbox" data-inbox-match="${esc(item.id)}" aria-label="Pilih match ${esc(item.match.opp || 'Lawan')}"${MS_INBOX_SEL.has(item.id) ? ' checked' : ''} onchange="msInboxSel(this.dataset.inboxMatch,this.checked)"></td><td class="inbox-match-cell" onclick="msReviewInbox(this.dataset.id)" data-id="${esc(item.id)}" title="Klik untuk tinjau match"><strong>${esc(item.match.opp || 'Lawan')}</strong><small>${msDate(item.match.ts)} · ${item.words.length} kata · ${item.traps.length} trap · ${item.research?.length ?? 0} solve</small></td><td class="inbox-cell-icon"><button type="button" class="sm sq inbox-act-add" title="Simpan jadi Match" aria-label="Simpan match ${esc(item.match.opp || 'Lawan')}" onclick="msInboxSave(this.dataset.id)" data-id="${esc(item.id)}"><span class="ms">save</span></button></td><td class="inbox-cell-icon"><button type="button" class="sm sq inbox-act-del" title="Keluarkan dari Inbox" aria-label="Keluarkan match ${esc(item.match.opp || 'Lawan')} dari Inbox" onclick="msInboxDrop(this.dataset.id)" data-id="${esc(item.id)}"><span class="ms">close</span></button></td></tr>`).join('')}</tbody></table>${rem > 0 ? `<button type="button" class="more" onclick="msInboxMore()">+${rem.toLocaleString('id-ID')} tampilkan</button>` : ''}` : inboxEmpty('Belum ada match di Inbox.');
  msInboxSelection(host);
}
function msReviewInbox(id) {
  const item = MATCH_INBOX.find(x => x.id === id);
  if (!item) return;
  if ($('inboxModal').style.display === 'flex') {
    MS_REVIEW_RETURN = {id, scroll:$('inboxBody').scrollTop};
    inboxClose(false);
  }
  msOpenSave(null, false, item);
}
function renderAd() {
  if (ADMAIN !== 'inbox') ADMAIN = 'store';
  msTop();
  $('adBody').classList.toggle('match-archive', ADMAIN === 'store');
  if (ADMAIN === 'store') msStore();
  else {
    $('adBulk').replaceChildren();
    msInboxRender();
  }
  adsRefresh();
}
function renderAdNow() {
  const body = $('adBody');
  const L = AD.log || [], off = AD.off || 0;
  const rows = L.map((e, i) => {
    const bad = e.c === 'skip' && !VALIDM.has(e.t), tot = startCount(e.t), rem = Math.max(solvesLeft(e.t), 0);
    return `<tr class="blr${ADLO.has(i) ? ' open' : ''}" onclick="adLogTog(${i},event)"><td class="n">${off + i + 1}</td><td class="tn" style="color:${SIG4[cls4(tier(endCount(e.t), rem))]}"><input class="msin t" style="color:inherit" size="${Math.max(e.t.length, 1)}" value="${esc(e.t)}" spellcheck="false" autocomplete="off" onchange="adLogSet(${i},this.value)" onkeydown="if(event.key==='Enter')this.blur()">${bad ? '<button type="button" class="mspen unk-ic" onclick="event.stopPropagation();adLogValid(' + i + ')" title="Awalan belum dicek. Klik untuk tandai valid"><span class="ms">help_outline</span></button>' : ''}${e.w ? '<div style="color:var(--mute);text-transform:none;font-weight:500;font-size:11px;margin-top:2px">↑ ' + e.w + '</div>' : e.aoUnk ? '<div><button type="button" class="ao-unk-sub" onclick="event.stopPropagation();aoFixOpen(\'live\',' + i + ')">↑ Unchecked</button></div>' : ''}</td><td class="n" style="color:var(--mute)">${tot === 0 ? '0?' : rem + '/' + tot}</td><td class="x"><button type="button" class="msx2 del" onclick="adLogDel(${i})" title="Hapus dari urutan"><span class="ms">close</span></button></td></tr>${ADLO.has(i) && e.t ? blDetail(e.t, 4) : ''}`;
  }).join('');
  body.innerHTML = L.length ? '<div class="status" style="line-height:1.5">Urutan Scan · Klik awalan untuk koreksi.</div><table class="bltab adt"><colgroup><col style="width:52px"><col><col style="width:116px"><col style="width:48px"></colgroup><thead><tr><th class="n">Ronde</th><th>Awalan</th><th class="n">Solve</th><th class="x"></th></tr></thead><tbody>' + rows + '</tbody></table>' : '<div class="status">Belum ada scan. Setiap scan OCR tercatat di sini per ronde.</div>';
  if (ADKEEPY != null) { body.scrollTop = ADKEEPY; ADKEEPY = null; } else body.scrollTop = body.scrollHeight;
  blFitDet();
}
let ADLO = new Set(), ADKEEPY = null;
function adLogKeep() { ADKEEPY = $('adBody').scrollTop; renderAdNow(); }
function adLogTog(i, ev) { if (ev && ev.target.closest('input,button')) return; ADLO.has(i) ? ADLO.delete(i) : ADLO.add(i); adLogKeep(); }
function openAd() {
  $('adModal').style.display = 'flex'; ADMAIN = 'store';
  try { renderAd(); } catch (e) { $('adBody').innerHTML = '<div class="status">Gagal menampilkan Mode Adaptif: ' + String(e && e.message || e).replace(/</g, '&lt;') + '</div>'; }
}
function closeAd() { const filter = document.querySelector('#adBody .msban[open]'); if (filter) { filter.open = false; msFilterOverlay(filter); } $('adModal').style.display = 'none'; }
function adToggle() { AD.on = !AD.on; adSave(); renderAds(); renderAd(); renderGroups(); search(); }
// PELUANG PANJANG AWALAN ronde ini (panel "Prefix Length Odds" di game; berubah tiap ronde, isi lewat kotak 🎲 di atas).
// Game memilih panjang awalan dengan peluang ini, tapi hanya dari panjang yang bisa dibentuk kata kita (ekor dengan solve >= 2).
// Peluang sebenarnya = peluang dasar dinormalkan ulang di antara panjang yang valid ("Actual odds depend on your word").
const ODDS_BUILT = { normal: { 1: 0, 2: 5, 3: 25, 4: 0, 5: 0, 6: 0, 7: 0 }, brutal: { 1: 0, 2: 5, 3: 25, 4: 38, 5: 32, 6: 0, 7: 0 }, ranked: { 1: 0, 2: 5, 3: 25, 4: 38, 5: 32, 6: 0, 7: 0 } };
const ODMODES = ['normal', 'brutal', 'ranked'];
let CAPC = { k: '', m: {} };
function capCount(t) {         // berapa kali awalan 2 huruf t muncul di scan sejak reset
  const last = AD.log[AD.log.length - 1], k = AD.log.length + '|' + (AD.off || 0) + '|' + (last ? last.t : '');
  if (CAPC.k !== k) { const m = {}; AD.log.forEach(e => { if (e && e.t && e.t.length === 2) m[e.t] = (m[e.t] || 0) + 1; }); CAPC = { k, m }; }
  return CAPC.m[t] || 0;
}
const capOn = () => GM === 'brutal' && !RANKED && CFG.cap2 > 0;
const limHas = t => isBrutal() && Array.isArray(AD.lim) && AD.lim.includes(t);
const capHit = t => limHas(t) || (capOn() && t.length === 2 && capCount(t) >= CFG.cap2);      // game memberi huruf terakhir saja (mis. l), bukan yl
const capSig = () => {
  const parts = [];
  if (capOn()) { capCount('__'); parts.push(...Object.keys(CAPC.m).filter(t => CAPC.m[t] >= CFG.cap2)); }
  if (isBrutal() && Array.isArray(AD.lim) && AD.lim.length) parts.push(...AD.lim);
  return parts.length ? [...new Set(parts)].sort().join(',') : '';
};
const whd = () => (window.WH_DEF && window.WH_DEF.odds) || null;            // default dari admin
let ODDS_OWN = lsGet('wh_odds_own_v1', null);                                // angka yang kamu ubah sendiri (per akun)
if (!ODDS_OWN) {                                                             // migrasi: angka lama yang beda dari bawaan dianggap milikmu
  ODDS_OWN = { normal: {}, brutal: {}, ranked: {} };
  const old = lsGet('wh_odds_v1', null);
  if (old) for (let L = 1; L <= 7; L++) {          // angka lama 'brutal' = mode lama, sekarang Ranked
    if (old.normal && old.normal[L] !== undefined && +old.normal[L] !== ODDS_BUILT.normal[L]) ODDS_OWN.normal[L] = +old.normal[L];
    if (old.brutal && old.brutal[L] !== undefined && +old.brutal[L] !== ODDS_BUILT.ranked[L]) ODDS_OWN.ranked[L] = +old.brutal[L];
  }
  lsSet('wh_odds_own_v1', ODDS_OWN);
}
ODMODES.forEach(m => { ODDS_OWN[m] = ODDS_OWN[m] || {}; });
const ODDS = { normal: {}, brutal: {}, ranked: {} };
function oddsCompute() {
  const d = whd();
  ODMODES.forEach(m => { for (let L = 1; L <= 7; L++) ODDS[m][L] = ODDS_OWN[m][L] !== undefined ? +ODDS_OWN[m][L] : (d && d[m] && d[m][L] !== undefined ? +d[m][L] : ODDS_BUILT[m][L]); });
}
oddsCompute();
const admSave = () => !!(window.WH_CLOUD && window.WH_CLOUD.isAdmin && lsGet('wh_adm_save_def', false));       // admin menyalakan "simpan sebagai default semua akun"
function whdSet(key, val) {                                                  // admin: perbarui default semua akun di server
  const D = window.WH_DEF = window.WH_DEF || {}; D[key] = val;
  if (window.WH_CLOUD && window.WH_CLOUD.saveDefault) window.WH_CLOUD.saveDefault(key, val).then(() => toast('Default semua akun diperbarui'), e => toast('Gagal menyimpan default: ' + ((e && e.message) || e)));
}
// ---- ADAPTIF PER RONDE: di awal game awalan 2 huruf mendominasi; 3, 4, 5 huruf naik pelan sampai peluang di panel (batas maksimal, tidak pernah dilewati).
// Ronde = jumlah scan sejak reset. Sisa peluang yang belum "terbuka" dialihkan ke awalan 2 huruf.
const RND = Object.assign({ n: 0, full: 32 }, lsGet('wh_round_v1', {}) || {}, { on: true });
const rndSave = () => lsSet('wh_round_v1', RND);
let RFULL_OWN = lsGet('wh_rfull_own_v1', null);                              // 0 = tidak ada angka sendiri (ikut default admin)
if (RFULL_OWN === null) { RFULL_OWN = (RND.full && RND.full !== 32) ? RND.full : 0; lsSet('wh_rfull_own_v1', RFULL_OWN); }
const rfullEff = () => RFULL_OWN > 0 ? RFULL_OWN : ((window.WH_DEF && window.WH_DEF.round && +window.WH_DEF.round.full) || 32);
RND.full = rfullEff();
const RND_RAMP = { 3: [0, 0.4], 4: [0.1, 0.75], 5: [0.2, 1], 6: [0.2, 1], 7: [0.2, 1] };      // 6 dan 7 huruf sementara mengikuti 5 huruf      // [mulai, penuh] sebagai pecahan dari "Penuh di ronde"
function rndMul(L, r) {
  const q = RND_RAMP[L]; if (!q) return 1; const F = Math.max(8, RND.full || 32);
  const t = Math.max(0, Math.min(1, (r - q[0] * F) / ((q[1] - q[0]) * F)));
  return 0.12 + 0.88 * t;                                              // tidak pernah 0: awalan panjang tetap mungkin muncul di awal, hanya jarang
}
let EO = null;
function effOdds() {                                            // kalau semua 0, jatuh ke peluang sama rata supaya tidak error
  if (EO) return EO;
  const O = ODDS[oddsKey()], M = MAXLEN[GM]; let base = null;
  for (let L = 1; L <= M; L++) if (+O[L] > 0) { base = {}; for (let k = 1; k <= 7; k++) base[k] = +O[k] || 0; break; }
  if (!base) { const u = {}; for (let L = 1; L <= M; L++) u[L] = 1; return (EO = u); }
  return (EO = adaptOdds(base, M));
}
function adaptOdds(base, M) {                                     // terapkan penyesuaian ronde pada peluang batas maksimal
  const o = {}; for (let k = 1; k <= 7; k++) o[k] = +base[k] || 0;
  if (RND.on && M >= 2) { let moved = 0; for (let L = 3; L <= Math.min(M, 7); L++) { const m = rndMul(L, RND.n); moved += o[L] * (1 - m); o[L] *= m; } o[2] += moved; }
  return o;
}
let RND_LAST = { v: '', t: 0 };
function rndTick(v) {                                           // tiap scan = satu ronde (scan ganda dalam 1,5 detik dihitung satu)
  if (!RND.on || !v) return;
  const now = Date.now(); if (RND_LAST.v === v && now - RND_LAST.t < 1500) return; RND_LAST = { v, t: now };
  RND.n++; EO = null; rndSave(); if ($('oddsModal').style.display === 'flex') rndRender();
}
function rndChanged() { EO = null; rndSave(); rndRender(); search(); }
function rndFullSet(v) {
  v = Math.max(8, Math.round(+v || 32));
  if (admSave()) { whdSet('round', { full: v }); RFULL_OWN = 0; } else RFULL_OWN = v;
  lsSet('wh_rfull_own_v1', RFULL_OWN); RND.full = rfullEff(); rndChanged();
}
function rndRender() {
  $('rndFull').value = RND.full;
  oddsBar(L => oddsVal(L));
}
const pc = p => Math.round(p * 100) + '%';
// bukti dari data nyata: seberapa sering awalan itu benar-benar muncul (scan + match tersimpan) dan seberapa tepat prediksinya
let EVC = { k: '', m: new Map(), total: 0 };
function evData() {
  const mode = oddsKey(), k = mode + '|' + EVV + '|' + MATCHES.length; if (EVC.k === k) return EVC;
  const m = new Map(); let total = 0;
  MATCHES.forEach(x => { if ((x.gm || 'ranked') !== mode) return; const s = new Set(); (x.log || []).forEach(e => { if (!e || !e.t) return; if (e.c === 'skip' && !VALIDM.has(e.t)) return; s.add(e.t); total++; }); s.forEach(t => m.set(t, (m.get(t) || 0) + 1)); });
  return (EVC = { k, m, total });
}
function evF(t) {      // pengali peluang spawn dari data ronde nyata, aktif sejak ronde pertama: tanpa data = 1 (peluang dasar per panjang), lalu bergeser pelan seiring data bertambah
  if (EVOFF) return 1;
  return pvCal(t);
}
function tailBase(w) {
  const n = w.length, M = Math.min(MAXLEN[GM], n - 1), c = CFG[GM], O = effOdds();
  const tails = []; let risk = 0, live = null, nValid = 0, nRisky = 0, pSum = 0;
  for (let L = M; L >= 1; L--) {                                 // terpanjang -> terpendek, mis. ense, nse, se, e
    const t = w.slice(n - L), tot = startCount(t), base = (+O[L] || 0) * evF(t);
    if (L === 1 && tails.some(x => x.L === 2 && x.ok)) { tails.push({ t, L, ok: false, why: 'peluang' }); continue; }    // 1 huruf hanya muncul kalau 2 huruf tidak bisa spawn
    // 0/1 solve di kamus: tidak muncul di game, KECUALI akhiran 1 solve yang sudah kamu masukkan ke grup (kamus bisa belum lengkap)
    if (capHit(t)) { tails.push({ t, L, ok: false, why: 'batas' }); continue; }                 // awalan 2 huruf sudah mencapai batas muncul
    if (banSet().has(t)) { tails.push({ t, L, ok: false, why: 'ban' }); continue; }                // awalan diban: tidak akan muncul
    if (BL.has(t)) { tails.push({ t, L, ok: false, why: 'blacklist' }); continue; }            // awalan di blacklist: dianggap tidak bisa spawn sama sekali
    const rem = solvesAfter(t, w);
    if (adDead(t, rem)) { tails.push({ t, L, ok: false, why: 'spent' }); continue; }     // trap yang sudah habis/memakan korban tidak muncul lagi
    if (tot <= 1 && !getSM().has(t)) { tails.push({ t, L, ok: false, why: 'solve' }); continue; }
    if (base <= 0) { tails.push({ t, L, ok: false, why: 'peluang' }); continue; }    // panjang ini tidak mungkin di ronde ini
    const ec = endCount(t);
    // trap = akhirannya banyak, TAPI solve yang tersisa sedikit (<= maks. solve). Awalan dengan ribuan solve bukan trap.
    const few = rem <= CFG.maxSolve;
    const okEnd = endOk(t, ec, rem), ratio = okEnd && few ? ec / Math.max(rem, 0.5) : 0;
    const risky = !BL.has(t) && okEnd && (rem <= 0 || (few && ratio >= CFG.trap && L >= c.minLen && L <= c.maxLen));
    nValid++; if (risky) nRisky++;
    if (rem <= 0 && okEnd) live = live || { t, ec };
    risk = Math.max(risk, ratio);
    pSum += base;
    tails.push({ t, L, ok: true, risky, rem, ec, base });
  }
  let pTrap = 0;                                                  // peluang lawan mendapat awalan trap dari kata ini
  tails.forEach(x => { if (x.ok) { x.p = x.base / pSum; if (x.risky) pTrap += x.p; } });
  if (live) live.p = (tails.find(x => x.ok && x.t === live.t) || {}).p || 0;
  return { tails, risk, live, nValid, nRisky, pTrap };
}
// ================= STRATEGI (defensif / ofensif) =================
// "Ancaman balik" sebuah awalan = seberapa mudah lawan menjebak KITA balik lewat jawabannya: berapa banyak jawaban
// (solve yang belum terpakai) yang SENDIRI berakhiran trap. Lawan dianggap pasti bisa membalas kalau punya >= K kata begitu.
//   pAny  = peluang lawan menerima awalan trap dari kata ini (trap otomatis atau trap di grupmu)
//   pBack = peluang lawan bisa menjebak balik (jumlah peluang tiap awalan x ancaman baliknya)
let SMC = null, DCACHE = new Map(), SIG = '';
const getSM = () => SMC || (SMC = sufMap());
// blacklist trap: awalan yang dianggap TIDAK akan jadi trap oleh sistem (hanya trap otomatis; trap di grupmu tetap dihitung)
const BL = new Set(lsGet('wh_bl_v1', []));
const VALIDM = new Set(lsGet('wh_valid_v1', []));          // trap yang kamu tandai valid sendiri (selain yang terverifikasi lewat scan)
const ENTRY_CHANGES = lsGet('wh_entry_changes_v1', {}) || {};
let ENTRY_CUSTOM_TS = null;
function entryRecord(kind, changes, tsMap) {
  if (!changes.length) return;
  for (const [key, value] of Object.entries(lsGet('wh_entry_changes_v1', {}) || {})) {
    if (!ENTRY_CHANGES[key] || value.ts > ENTRY_CHANGES[key].ts) ENTRY_CHANGES[key] = value;
  }
  const now = Date.now(), map = tsMap || ENTRY_CUSTOM_TS;
  for (const [word, action] of changes) {
    const key = kind + ':' + word, previous = ENTRY_CHANGES[key];
    const customTs = map && map.get(key);
    const ts = Number.isSafeInteger(customTs) && customTs > 0 ? customTs : now;
    ENTRY_CHANGES[key] = { action, ts, history: { ...previous?.history, [action]: ts } };
  }
  lsSet('wh_entry_changes_v1', ENTRY_CHANGES);
}
const ENTRY_BASELINE = Date.parse('2026-11-08T00:00:00+08:00');
const ENTRY_ACTIONS = { added: 'Ditambah', removed: 'Dihapus', blacklist: 'Blacklist', valid: 'Ditandai Valid', unchecked: 'Dibuka Kembali' };
const ENTRY_DATE = new Intl.DateTimeFormat('id-ID', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Makassar' });
const ENTRY_BASELINE_LABEL = ENTRY_DATE.format(ENTRY_BASELINE);
function entryDateLabel(kind, word) {
  const entry = ENTRY_CHANGES[kind + ':' + word];
  if (!entry?.ts) return ENTRY_BASELINE_LABEL;
  return (ENTRY_ACTIONS[entry.action] || 'Diubah') + ' · ' + ENTRY_DATE.format(entry.ts);
}
const TRAP_ENTRY_DATE = new Intl.DateTimeFormat('en-GB', {day:'2-digit',month:'2-digit',year:'2-digit',timeZone:'Asia/Makassar'});
function trapDateCell(t, action) {
  const entry = ENTRY_CHANGES['trap:' + t];
  const ts = entry?.history?.[action] || (entry?.action === action ? entry.ts : 0);
  return `<small class="trap-entry-date" title="${esc(ENTRY_ACTIONS[action])}">${TRAP_ENTRY_DATE.format(ts || ENTRY_BASELINE)}</small>`;
}
let previousValid = new Set(VALIDM), previousBlacklist = new Set(BL);
function recordTrapChanges() {
  const changed = [];
  for (const t of new Set([...previousValid, ...previousBlacklist, ...VALIDM, ...BL])) {
    const before = previousBlacklist.has(t) ? 'blacklist' : previousValid.has(t) ? 'valid' : 'unchecked';
    const after = BL.has(t) ? 'blacklist' : VALIDM.has(t) ? 'valid' : 'unchecked';
    if (before !== after) changed.push([t, after]);
  }
  previousValid = new Set(VALIDM); previousBlacklist = new Set(BL);
  entryRecord('trap', changed);
}
function markAddedTraps(traps) {
  if (!traps.length) return;
  for (const t of traps) { VALIDM.add(t); BL.delete(t); }
  validSave(); blSave();
}
const validSave = () => { EVV++; recordTrapChanges(); lsSet('wh_valid_v1', [...VALIDM]); if (typeof brSyncDiscordDict === 'function') brSyncDiscordDict(); };
const CTC = new Map();
let AUTOTRAP_C = { st: '', list: null };
function autoTraps() {                                  // trap yang dianggap sistem sendiri (aturan sama dengan tailBase), di luar grup dan blacklist
  if (AUTOTRAP_C.list && AUTOTRAP_C.st === SIG_ST) return AUTOTRAP_C.list;
  const M = MAXLEN[GM], c = CFG[GM], O = effOdds(), SM = getSM(), ban = banSet(), out = [];
  for (const [t, ec] of ENDC) {
    const L = t.length; if (L < 1 || L > M || BL.has(t) || ban.has(t) || SM.has(t) || !((+O[L] || 0) > 0)) continue;
    if (ec < CFG.minEnd && !trapSeen(t)) continue;
    const tot = startCount(t); if (tot <= 1) continue;
    const rem = solvesLeft(t), e = endCount(t), few = rem <= CFG.maxSolve, ratio = few ? e / Math.max(rem, 0.5) : 0;
    if (endOk(t, e, rem) && (rem <= 0 || (few && ratio >= CFG.trap && L >= c.minLen && L <= c.maxLen))) out.push({ t, e, tot, rem: Math.max(rem, 0), r: rem <= 0 ? Infinity : e / rem, n: CONF[t] || 0 });
  }
  out.sort((a, b) => (b.r === a.r ? b.e - a.e : b.r - a.r) || (a.t < b.t ? -1 : 1));
  AUTOTRAP_C = { st: SIG_ST, list: out };
  return out;
}
let BLT = 'bl', BLQ = '';
const BLF = { sort: 'def', dir: 1, lmin: '', lmax: '' };      // urutan dan filter panjang awalan di dialog Blacklist Trap
const blFilterQuery = () => BLQ.trim().toLowerCase().replace(/[^a-z]/g, '');
function blFilt(query = blFilterQuery()) {
  return t => t.includes(query) && (!BLF.triggerStatus || trapTriggerStatus(t) === BLF.triggerStatus) && (!BLF.solveStatus || trapSolveStatus(t) === BLF.solveStatus) && (BLF.lmin === '' || t.length >= +BLF.lmin) && (BLF.lmax === '' || t.length <= +BLF.lmax);
}
function blVal(x, k) {
  const t = typeof x === 'string' ? x : x.t, o = typeof x === 'object';
  if (Object.hasOwn(TRAP_METRIC_LABELS, k)) return trapMetricValue(x,k);
  if (k === 'len') return t.length;
  if (k === 'az') return t;
  if (k === 'solve') return o ? x.rem : Math.max(solvesLeft(t), 0);
  if (k === 'trigger') return endCount(t);
  if (k === 'cnt') return trapSolves(t).n;
  if (k === 'r') { if (o && x.r !== undefined) return x.r; const rem = Math.max(solvesLeft(t), 0); return rem <= 0 ? Infinity : endCount(t) / rem; }
  if (k === 'n') return o ? (x.n || 0) : (CONF[t] || 0);
  if (k === 'pr') return o ? x.prediction ?? null : null;
  return 0;
}
function blOrder(arr) {
  if (BLF.sort === 'def') {
    const li = new Map(); AD.log.forEach((e, i) => li.set(e.t, i));
    const hit = arr.filter(x => li.has(x.t)).sort((p, q) => li.get(q.t) - li.get(p.t));
    return hit.length ? hit.concat(arr.filter(x => !li.has(x.t))) : arr;
  }
  return arr.slice().sort((a, b) => { const x = blVal(a, BLF.sort), y = blVal(b, BLF.sort); if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1; const c = x === y ? 0 : x < y ? -1 : 1; return c * BLF.dir; });
}
function blOrderV(arr) {
  if (BLF.sort !== 'def') return blOrder(arr);
  const vi = new Map([...VALIDM].map((t, i) => [t, i])), hit = arr.filter(x => vi.has(x.t)).sort((p, q) => vi.get(q.t) - vi.get(p.t));
  return hit.length ? hit.concat(arr.filter(x => !vi.has(x.t))) : arr;
}
function blSortBy(k) { if (BLF.sort === k) BLF.dir = -BLF.dir; else { BLF.sort = k; BLF.dir = k === 'az' ? 1 : -1; } renderBl(); }
const blth = (k, t, cls, tip) => t === 'Solve' || t === 'Trigger' ?
  `<th class="${cls}">${trapMetricHead(t,{key:BLF.sort,dir:BLF.dir},'blSortBy','bth')}</th>` : `<th class="${cls}"><button${tip ? ` data-tip="${tip}"` : ''} class="bth${BLF.sort === k ? ' on' : ''}" onclick="blSortBy('${k}')">${t}${BLF.sort === k ? `<span class="ms">${BLF.dir > 0 ? 'arrow_upward' : 'arrow_downward'}</span>` : ''}</button></th>`;
function blTab(t) { BLT = t; BLCAP = BL_PAGE; BLOPEN = ''; BLSEL.clear(); renderBl(); }
function tailDangerWeight(t, L, own, c, O, SM) {      // bobot bahaya (0..1) jika lawan mengirim awalan t ke kita (hitung sisa solve LOKAL kita, bukan hanya solve bot)
  const tot = startCount(t), rem = solvesLeft(t) - (own ? 1 : 0);
  if (!capHit(t) && !banSet().has(t) && !BL.has(t) && !adDead(t, rem) && !(tot <= 1 && !SM.has(t)) && (+O[L] || 0) > 0) {
    const myRem = Math.min(Math.max(rem, 0), Math.max(0, localSolvesLeft(t) - (own ? 1 : 0)));
    const ec = endCount(t), few = rem <= CFG.maxSolve;
    const ratio = endOk(t, ec, rem) && few ? ec / Math.max(rem, 0.5) : 0;
    const asymLethal = myRem <= 1 && (myRem < rem || (endOk(t, ec, myRem) && L >= c.minLen && L <= c.maxLen));
    const f = asymLethal || (!BL.has(t) && endOk(t, ec, rem) && (rem <= 0 || (few && ratio >= CFG.trap && L >= c.minLen && L <= c.maxLen))) || SM.has(t);
    if (f) return trapDanger(t, SM, myRem).w;
  }
  return 0;
}
const tailF = (t, L, own, c, O, SM) => tailDangerWeight(t, L, own, c, O, SM) > 0;
function trapTailsOf(x) {                     // semua awalan trap yang akan diterima pemain berikutnya kalau x dijawab (selaras dengan sendsTrap)
  const n = x.length, M = Math.min(MAXLEN[GM], n - 1), c = CFG[GM], O = effOdds(), SM = getSM(), isUsed = used.has(x), out = [];
  for (let L = M; L >= 1; L--) {
    const t = x.slice(n - L), own = !isUsed && x.startsWith(t);
    if (!own) { const m = TFM.get(t); if (m !== undefined) { if (m > 0) out.push(t); continue; } }
    const w = tailDangerWeight(t, L, own, c, O, SM);
    if (!own) TFM.set(t, w);
    if (w > 0) out.push(t);
  }
  return out;
}
function counterTraps(t) {                    // kalau lawan menjawab dengan awalan t: trap apa saja yang bisa dia kirim balik ke kita (+ berapa jawaban yang bisa)
  if (CTC.has(t)) return CTC.get(t);
  const lo = bsearchStart(t);
  const cnt = new Map(); let scanned = 0;
  for (let i = lo; i < WORDS.length && scanned < 600 && WORDS[i].startsWith(t); i++) {
    const x = WORDS[i]; if (x === t || used.has(x)) continue;
    scanned++;
    const tt = trapTailsOf(x); if (tt.length) { tt.forEach(u => cnt.set(u, (cnt.get(u) || 0) + 1)); }
  }
  CTC.set(t, cnt); return cnt;
}
function bsearchStart(p) {
  let lo = 0, hi = WORDS.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (WORDS[mid] < p) lo = mid + 1; else hi = mid; }
  return lo;
}
let SIG_ST = '';
const TOKC = new Map();
function rememberCombo(cache, key, value, limit) {
  if (cache.size >= limit) cache.delete(cache.keys().next().value);
  cache.set(key, value);
}
function syncCaches() {
  EO = null;                       // pisahkan cache statis (tidak tergantung ronde) vs peluang ronde supaya scan cepat tidak membakar semua cache tiap ronde
  const O = ODDS[oddsKey()] || {}, M = MAXLEN[GM];
  let omask = 0; for (let L = 1; L <= M; L++) if ((+O[L] || 0) > 0) omask |= (1 << L);
  const st = [GM, M, RANKED, botStatsRevision, CFG.cap2, capSig(), [...BL].join(','), AD.on, adList(false).join(','), AD.manual.join(','), [...ADS].join(','), [...adLastSet()].join(','), PRE[GM].active, WORDS.length, used.size, omask, [...banSet()].join(','), CFG.minEnd, CFG.trap, CFG.maxSolve, CFG.K, JSON.stringify(CFG[GM]),
    GROUPS.map(g => g.off ? '' : g.suffixes.join(',')).join(';')].join('|');
  const rEff = RND.on ? Math.min(RND.n, RND.full) + '/' + RND.full : '';      // setelah mencapai RND.full, peluang ronde tidak lagi berubah
  const sig = st + '|' + rEff + '|' + JSON.stringify(O) + '|' + EVV;
  if (st !== SIG_ST) { SIG_ST = st; SIG = sig; SMC = null; AUTOTRAP_C.list = null; DCACHE = new Map(); CTC.clear(); CBC.clear(); TSM.clear(); TFM.clear(); TOKC.clear(); schedWarm(); }
  else if (sig !== SIG) { SIG = sig; CBC.clear(); TSM.clear(); TOKC.clear(); }
}
// pemanasan di latar belakang: tunda sebentar setelah scan supaya tidak berebut CPU saat tempo game cepat
let WARMTOK = 0, WARM_T = 0;
function cancelWarm() { WARMTOK++; clearTimeout(WARM_T); }
function schedWarm() {
  cancelWarm();
  WARM_T = setTimeout(warmBg, 1300);
}
function warmBg() {
  const tok = ++WARMTOK, M = Math.min(MAXLEN[GM], 3), it = ENDC.keys();
  if (!window.requestIdleCallback) return;
  const sched = fn => requestIdleCallback(fn);
  let remaining = 128;
  (function step() {
    if (tok !== WARMTOK || remaining <= 0) return;
    const end = performance.now() + 3;
    let n = 0;
    while (n++ < 400) {
      const r = it.next();
      if (r.done) return;
      const t = r.value;
      if (t.length >= 1 && t.length <= M && startCount(t) > 1) { trapSolves(t); if (--remaining <= 0) return; }
      if ((n & 31) === 0 && performance.now() >= end) break;
    }
    sched(step);
  })();
}
function sendsTrapSlow(x) {
  const ts = tailBase(x), SM = getSM();
  return ts.tails.some(t => t.ok && (t.risky || SM.has(t.t)));
}
// 5 tingkat bahaya trap counter (tanpa hijau): Adaptif (ungu) > Kritis 0-1 solve (merah) > Bahaya 2 solve (oranye) > Waspada 3-4 solve (kuning) > Ringan 5+ solve (abu lembut)
function trapDanger(u, SM, remOv) {
  const m = SM.get(u), ad = !!(m && m.gi < 0 && m.gi !== -5);
  const rem = remOv !== undefined ? Math.max(remOv, 0) : mySolvesLeft(u);
  if (ad && rem <= 0) return { pri: 7, col: AD0C, lbl: 'Adaptif · Habis', w: 1.0 };
  if (rem <= 0) return { pri: 6, col: AD0C, lbl: 'Habis', w: 0.96 };
  if (ad && rem === 1) return { pri: 5, col: ADC, lbl: 'Adaptif · Sisa 1', w: 0.92 };
  if (rem === 1) return { pri: 4, col: '#ff4769', lbl: 'Kritis', w: 0.85 };
  if (ad) return { pri: 3, col: ADC, lbl: 'Adaptif', w: 0.72 };
  if (rem === 2) return { pri: 2, col: '#ff9f43', lbl: 'Bahaya', w: 0.55 };
  if (rem <= 4) return { pri: 1, col: '#ffcc44', lbl: 'Waspada', w: 0.28 };
  return { pri: 0, col: '#9aa3b8', lbl: 'Ringan', w: 0.12 };
}
const TFM = new Map();
function sendsTrap(x) {                       // bobot bahaya terbesar (0..1) jika lawan menjawab kata x (0 = tidak menjebak; >0 = menjebak dengan tingkat bahaya tertentu)
  const n = x.length, M = Math.min(MAXLEN[GM], n - 1), c = CFG[GM], O = effOdds(), SM = getSM(), isUsed = used.has(x);
  let mx = 0;
  for (let L = M; L >= 1; L--) {
    const t = x.slice(n - L), own = !isUsed && x.startsWith(t);
    if (!own) {
      const m = TFM.get(t);
      if (m !== undefined) { if (m > mx) { mx = m; if (mx >= 1) return 1; } continue; }
    }
    const w = tailDangerWeight(t, L, own, c, O, SM);
    if (!own) TFM.set(t, w);
    if (w > mx) { mx = w; if (mx >= 1) return 1; }
  }
  return mx;
}
function trapSolves(t) {                      // jumlah jawaban untuk awalan t yang bisa menjebak kita (+ tingkat bahaya tertingginya)
  if (DCACHE.has(t)) return DCACHE.get(t);
  const lo = bsearchStart(t);
  let n = 0, m = 0, sSum = 0, sMax = 0, scanned = 0; const ex = [];
  for (let i = lo; i < WORDS.length && scanned < 600 && WORDS[i].startsWith(t); i++) {
    const x = WORDS[i]; if (x === t || used.has(x)) continue;
    scanned++;
    if (n < CFG.K) m++;
    const sw = sendsTrap(x);
    if (sw > 0) {
      if (sw > sMax) sMax = sw;
      if (n < CFG.K) { n++; sSum += sw; if (ex.length < 3) ex.push(x); }
      else if (sw >= 0.85) { ex[0] = x; break; }
    }
    if (n >= CFG.K && sMax >= 0.85) break;
  }
  // b = seberapa terpaksa lawan menjebak balik: kalau semua solve yang tersisa berbahaya (mis. arius: ariusi, ariusia) = 1, walau jumlahnya cuma 2. Kalau solve masih banyak, n dibagi K seperti biasa
  const b = n >= CFG.K ? 1 : !m ? 0 : n === m ? 1 : n > 0 && m <= 3 ? Math.max(0.75, n / m) : n / Math.min(CFG.K, m);      // solve sedikit (<= 3) dan ada yang berbahaya: lawan pasti memilih yang menjebak, jadi minimal 0,75 (semua berbahaya = 1)
  const sev = n ? b * Math.max(sSum / n, sMax * 0.9) : 0;      // 0..1: seberapa mematikan trap balasan lawan (membedakan counter kuning/abu vs merah/adaptif/0-lokal)
  const r = { n, m, b, sev, ex }; DCACHE.set(t, r); return r;
}
function tailScan(w) {
  const ts = tailBase(w), SM = getSM();
  let pReg = 0, pAny = 0, pBack = 0, pSev = 0, pNew = 0;
  ts.tails.forEach(x => {
    if (!x.ok) return;
    x.reg = SM.has(x.t); x.trap = x.risky || x.reg;
    const d = trapSolves(x.t);
    x.back = d.b; x.sev = d.sev; x.ex = d.ex;                // 0..1: seberapa pasti & seberapa mematikan lawan bisa menjebak balik dari awalan ini
    if (x.reg) pReg += x.p; if (x.trap) pAny += x.p; if (x.risky && !x.reg) pNew += x.p; pBack += x.p * x.back; pSev += x.p * x.sev;
  });
  ts.pReg = pReg; ts.pAny = pAny; ts.pNew = pNew; ts.pBack = pBack; ts.pSev = pSev;
  if (CB_FOCUS.mode !== 'off' || CFG.strategy === 'off') scanCombos(ts, w);
  else { ts.cbScore = 0; ts.combos = []; }
  return ts;
}
// ---- COMBO 2 LANGKAH (Ofensif): lacak mundur dari trap Adaptif atau grup pilihan ----
// Alur: kamu kirim kata w -> lawan dapat ekor t -> mayoritas jawaban lawan x memberi awalan u -> kamu balas y -> lawan kena target T
const CBC = new Map();
const COMBO_COVERAGE = 0.40;
let KMC = { k: '', km: null, tset: null };
function comboTargets() {
  const O = effOdds(), M = MAXLEN[GM], ban = banSet(), out = [], seen = new Set();
  const add = (t, src, grouped = false) => {
    if (!t || seen.has(t) || t.length < 2 || t.length > M || ban.has(t) || BL.has(t) || capHit(t)) return;
    if (adDead(t)) return;
    if (!((+O[t.length] || 0) > 0)) return;
    const tot = startCount(t); if (tot <= 1 && !getSM().has(t)) return;
    seen.add(t);
    const rem = Math.max(solvesLeft(t), 0);
    const pri = rem <= 0 ? 3 : src === 'ad' ? 2 : 1;      // 3 = habis (DOR), 2 = adaptif (sisa 1-3), 1 = grup pilihan
    out.push({ t, src, rem, tot, pri, grouped });
  };
  const activeGroups = GROUPS.filter(group => !group.off);
  const grouped = new Set(activeGroups.flatMap(group => group.suffixes));
  adList(false).forEach(t => add(t, 'ad', grouped.has(t)));
  grouped.forEach(t => add(t, 'group', true));
  autoTraps().forEach(({t}) => add(t, 'candidate'));
  return out;
}
function comboTailChances(w, O, M, ban, SM) {
  const n = w.length, mx = Math.min(M, n - 1), weights = new Float64Array(mx + 1);
  let sum = 0, has2 = false;
  for (let L = mx; L >= 1; L--) {
    if (L === 1 && has2) continue;
    const b = (+O[L] || 0); if (b <= 0) continue;
    const t = w.slice(n - L);
    if (capHit(t) || ban.has(t) || BL.has(t) || adDead(t, solvesAfter(t, w))) continue;
    const tot = startCount(t); if (tot <= 1 && !SM.has(t)) continue;
    if (L === 2) has2 = true;
    const wgt = b * evF(t); if (wgt <= 0) continue;
    sum += wgt;
    weights[L] = wgt;
  }
  if (sum) for (let i = 1; i <= mx; i++) weights[i] /= sum;
  return weights;
}
function cachedComboTailChance(w, targetL, O, M, ban, SM) {
  let weights = TOKC.get(w);
  if (!weights) { weights = comboTailChances(w, O, M, ban, SM); rememberCombo(TOKC, w, weights, 16384); }
  return weights[targetL] || 0;
}
function getKillerMap() {      // peta awalan u -> { [T]: [y1..y8] }, diisi on-demand per awalan u via binary search (0 ms cold start, tanpa pindai 800k kata)
  if (KMC.signature === SIG && KMC.words === WORDS) return KMC.tset.size ? KMC : null;
  const tgts = comboTargets();
  if (!tgts.length) { KMC = {k:'',signature:SIG,words:WORDS,tset:new Map()}; return null; }
  const tset = new Map(), e2 = new Uint8Array(676);
  let maxL = 0;
  for (let i = 0; i < tgts.length; i++) {
    const x = tgts[i], s = x.t, l = s.length;
    tset.set(s, x);
    if (l > maxL) maxL = l;
    const a = s.charCodeAt(l - 2) - 97, b = s.charCodeAt(l - 1) - 97;
    if (a >= 0 && a < 26 && b >= 0 && b < 26) e2[a * 26 + b] |= (1 << l);
  }
  const k = WORDS.length + '|' + tgts.map(x => x.t).join(',');
  if (KMC.k === k && KMC.words === WORDS) { KMC.tset = tset; KMC.signature = SIG; return KMC; }
  return (KMC = { k, signature:SIG, words:WORDS, km: new Map(), tset, e2, maxL });
}
function killerForU(u, kmObj) {
  const ul = u.length;
  if (ul < 2) return null;
  const km = kmObj.km;
  if (km.has(u)) return km.get(u);
  const tset = kmObj.tset, e2 = kmObj.e2, maxL = kmObj.maxL;
  const lo = bsearchStart(u);
  const hi = bsearchStart(u.slice(0, -1) + String.fromCharCode(u.charCodeAt(ul - 1) + 1));
  let um = null;
  for (let i = lo; i < hi; i++) {
    const y = WORDS[i], n = y.length;
    if (n <= ul || n < 3) continue;
    const c1 = y.charCodeAt(n - 2) - 97, c2 = y.charCodeAt(n - 1) - 97;
    if (c1 < 0 || c1 >= 26 || c2 < 0 || c2 >= 26) continue;
    const mask = e2[c1 * 26 + c2];
    if (!mask) continue;
    const mx = n - 1 < maxL ? n - 1 : maxL;
    for (let L = 2; L <= mx; L++) {
      if (!(mask & (1 << L))) continue;
      const T = y.slice(n - L);
      if (!tset.has(T)) continue;
      if (!um) um = Object.create(null);
      const arr = um[T];
      if (!arr) um[T] = [y];
      else if (arr.length < 8) arr.push(y);
    }
  }
  rememberCombo(km, u, um, 512);
  return um;
}
function trapComboOf(t) {      // analisis balasan untuk ekor dengan 1–15 solve tersisa
  if (CBC.has(t)) return CBC.get(t);
  const remT = solvesLeft(t);
  if (remT < 1 || remT > 15) { CBC.set(t, null); return null; }
  const kmObj = getKillerMap();
  if (!kmObj) { CBC.set(t, null); return null; }
  const lo = bsearchStart(t), xs = [];
  for (let i = lo; i < WORDS.length && WORDS[i].startsWith(t); i++) { const x = WORDS[i]; if (x !== t && !used.has(x)) xs.push(x); }
  if (!xs.length) { CBC.set(t, null); return null; }
  const O = effOdds(), M = MAXLEN[GM], ban = banSet(), SM = getSM(), tset = kmObj.tset;
  const hit = new Map();
  for (let xi = 0; xi < xs.length; xi++) {
    const x = xs[xi], nx = x.length, mx = Math.min(M, nx - 1);
    const uts = []; let sum = 0, has2 = false;
    for (let L = mx; L >= 1; L--) {
      if (L === 1 && has2) continue;
      const b = (+O[L] || 0); if (b <= 0) continue;
      const u = x.slice(nx - L);
      if (capHit(u) || ban.has(u) || BL.has(u) || adDead(u, solvesAfter(u, x))) continue;
      const tot = startCount(u); if (tot <= 1 && !SM.has(u)) continue;
      if (L === 2) has2 = true;
      const wgt = b * evF(u); if (wgt <= 0) continue;
      sum += wgt;
      uts.push({ u, wgt });
    }
    if (!sum) continue;
    const xHit = new Map();
    for (let ui = 0; ui < uts.length; ui++) {
      const pu = uts[ui].wgt / sum;
      const um = killerForU(uts[ui].u, kmObj); if (!um) continue;
      for (const T in um) {
        let best = null;
        for (const y of um[T]) {
          if (y === x || used.has(y)) continue;
          const chance = pu * cachedComboTailChance(y, T.length, O, M, ban, SM);
          if (chance > (best?.chance || 0)) best = { chance, u: uts[ui].u, y };
        }
        if (!best) continue;
        const route = xHit.get(T) || { chance: 0, best: null };
        route.chance += best.chance;
        if (!route.best || best.chance > route.best.chance) route.best = best;
        xHit.set(T, route);
      }
    }
    xHit.forEach(({ chance, best }, T) => {
      const entry = hit.get(T) || { c: 0, sum: 0, bestChance: 0 };
      entry.c++;
      entry.sum += chance;
      if (best.chance > entry.bestChance) Object.assign(entry, { bestChance: best.chance, x, u: best.u, y: best.y });
      hit.set(T, entry);
    });
  }
  const out = [];
  hit.forEach((e, T) => {
    const ratio = e.c / xs.length;
    const info = tset.get(T); if (!info) return;
    const selfKill = info.rem === 1 && e.y.startsWith(T);
    const pri = (info.rem <= 0 || selfKill) ? 3 : info.pri;
    out.push({ T, pri, rem: info.rem, tot: info.tot, src: info.src, grouped:info.grouped, c: e.c, m: xs.length, ratio, chance: e.sum / xs.length, x: e.x, u: e.u, y: e.y, selfKill });
  });
  const res = out.length ? out.sort((a, b) => b.pri - a.pri || b.ratio - a.ratio || b.c - a.c || a.rem - b.rem) : null;
  CBC.set(t, res); return res;
}
const rankComboRoute = (a, b) => Number(b.grouped) - Number(a.grouped) || Number(b.strong) - Number(a.strong) || b.pri - a.pri || b.score - a.score || b.ratio - a.ratio || a.rem - b.rem || b.T.length - a.T.length;
function scanCombos(ts, word) {
  const map = new Map();
  ts.tails.forEach(x => {
    if (!x.ok || !(x.p > 0)) return;
    const list = trapComboOf(x.t); if (!list) return;
    list.forEach(z => {
      if (z.x === word || z.y === word) return;
      const chance = x.p * z.chance;
      const strong = chance >= COMBO_COVERAGE;
      const score = chance * (z.pri === 3 ? 1.5 : z.pri === 2 ? 1.2 : 1);
      const prev = map.get(z.T);
      if (!prev || score > prev.score) map.set(z.T, { ...z, tail: x.t, p: x.p, chance, strong, score });
    });
  });
  let best;
  for (const route of map.values()) {
    if (route.ratio >= COMBO_COVERAGE && (!best || rankComboRoute(route, best) < 0)) best = route;
  }
  ts.cbScore = best?.score || 0;
  ts.combos = [...map.values()];
}
const COMBO_MIN_CHANCE = 0.12;
const comboValue = route => route.chance * (route.selfKill || route.rem <= 0 ? 1.25 : route.y.startsWith(route.T) ? 1.12 : 1);
function comboStrength(route) {
  const value = comboValue(route);
  return value >= .65 ? 4 : value >= .40 ? 3 : value >= .25 ? 2 : 1;
}
function comboDisplayOrder(ts) {
  return ts.comboDisplay ||= (ts.combos || []).filter(route => route.chance >= COMBO_MIN_CHANCE)
    .sort((a, b) => comboValue(b) - comboValue(a) || rankComboRoute(a, b)).slice(0, 3);
}
let CB_FOCUS = (() => {
  const saved = lsGet('wh_cbfocus_v1', null);
  if (saved && typeof saved === 'object' && ['off', 'ad', 'group'].includes(saved.mode)) {
    return { mode: saved.mode, group: typeof saved.group === 'string' ? saved.group : '' };
  }
  return { mode: lsGet('wh_cbinline_v1', false) ? 'ad' : 'off', group: '' };
})();
function cbFocusGroup() {
  if (!CB_FOCUS.group) return null;
  const active = GROUPS.map((g, i) => ({ g, i })).filter(x => !x.g.off);
  return active.find(x => x.g.name === CB_FOCUS.group) || null;
}
function cbFocusSave() { lsSet('wh_cbfocus_v1', CB_FOCUS); }
function setCbFocus(mode) {
  if (!['off', 'ad', 'group'].includes(mode)) return;
  CB_FOCUS.mode = mode;
  cbFocusSave();
  CBC.clear();
  if (typeof renderView === 'function') renderView();
  if (typeof showCardInfoPreview === 'function') showCardInfoPreview('strat');
  search();
}
function setCbFocusGroup(name) {
  CB_FOCUS.mode = 'group';
  CB_FOCUS.group = String(name || '');
  cbFocusSave();
  CBC.clear();
  if (typeof renderView === 'function') renderView();
  if (typeof showCardInfoPreview === 'function') showCardInfoPreview('strat');
  search();
}
function openCbGroupMenu(event) {
  if (event) { event.preventDefault(); event.stopPropagation(); }
  const active = GROUPS.map((g, i) => ({ g, i })).filter(x => !x.g.off);
  const picked = cbFocusGroup();
  const items = active.map(({ g, i }) => {
    const col = gcolor(i), nm = g.name || 'Tanpa nama', cnt = (g.suffixes || []).length;
    const on = CB_FOCUS.mode === 'group' && picked && picked.i === i;
    return {
      t: `<span class="cb-grp-opt" style="--gc:${col}"><b style="color:${col}">#${i + 1}</b><span>${esc(nm)}</span><small>${cnt}</small></span>`,
      cls: on ? 'solve-info-option on' : 'solve-info-option',
      fn: `setCbFocusGroup(${JSON.stringify(g.name || '')})`
    };
  });
  if (picked) items.push({ t: 'Grup Tertentu', cls: 'solve-info-option', fn: "setCbFocusGroup('')" });
  if (!items.length) items.push({ t: 'Belum ada grup', disabled: true });
  const rowEl = event?.currentTarget?.closest?.('.choice-row') || event?.currentTarget;
  showMenu(event, items, { anchor: rowEl, divided: true, matchWidth: true, flip: true, attached: true, gap: 0, left: true });
}
function cbWord(wordHtml, ts) {
  if (CB_FOCUS.mode === 'off' || !ts || !ts.combos || !ts.combos.length) return '<span>' + wordHtml + '</span>';
  const picked = CB_FOCUS.mode === 'group' ? cbFocusGroup() : null;
  const selSet = picked ? new Set(picked.g.suffixes || []) : null;
  const gCol = picked ? gcolor(picked.i) : 'var(--ok)';
  const arr = ts.combos
    .filter(z => z.chance >= COMBO_MIN_CHANCE && (z.src === 'ad' || (selSet && selSet.has(z.T))))
    .sort((a, b) => b.pri - a.pri || b.chance - a.chance || a.rem - b.rem);
  if (!arr.length) return '<span>' + wordHtml + '</span>';
  const csv = arr.slice(0, 8).map(z => {
    const col = z.pri === 3 ? AD0C : z.src === 'ad' ? ADC : gCol;
    const lbl = z.pri === 3 ? (z.selfKill ? 'habis setelah balas' : 'habis') : `sisa ${z.rem}`;
    const tip = `${z.tail} (${z.c}/${z.m} · ${pc(z.chance)}) → ${z.x} → ${z.y} · ${lbl}`;
    return `<span style="color:${col}" title="${esc(tip)}">${esc(z.T)}</span>`;
  }).join(', ');
  return `<span class="wcb"><span class="wcbm"><span class="wcbw">${wordHtml}</span><span class="wcbl">${csv}</span></span></span>`;
}
// skor menurut strategi (makin besar makin baik): defensif = sekecil mungkin dibalas; ofensif = peluang menjebak dikurangi peluang dibalas
const stratScore = ts => CFG.strategy === 'off' ? ts.pNew - ts.pBack : -ts.pBack;      // defensif: murni seberapa kecil lawan bisa membalas; menjebak lawan hanya jadi penentu terakhir saat keamanannya setara
function ocrMenu(ev) {      // satu tombol: pilih scan atau ganti area
  showMenu(ev, [{ t: `<span class="ms">document_scanner</span> Scan Awalan<small style="margin-left:auto;padding-left:14px;color:var(--mute)">${ocrFmt(OCR.scan)}</small>`, fn: 'scan()' }, { t: `<span class="ms">crop_free</span> Ganti Area<small style="margin-left:auto;padding-left:14px;color:var(--mute)">${ocrFmt(OCR.region)}</small>`, fn: 'reselect()' }], { left: true, gap: 6 });
}
function setLen(n) {      // panjang awalan Brutal: 5, 6, atau 7 huruf
  if (![5, 6, 7].includes(n)) return;
  const old = LEN, c = CFG.brutal; RANKED = true; lsSet('wh_ranked', true); LEN = n; MAXLEN.brutal = n; lsSet('wh_len', n);
  if (c && c.maxLen >= old) c.maxLen = n; if (c && c.maxLen > n) c.maxLen = n; lsSet('wh_cfg_v2', CFG);       // batas panjang di Syarat jadi trap ikut kalau sebelumnya di batas atas
  EO = null; setGM('brutal'); toast(`Ranked (${RNAME[n]})`);
}
function setGameMode(m) {      // Normal, Brutal (tanpa ban), atau Ranked (ban, panjang Normal/Legend/Mythic)
  if (m === 'normal') { setGM('normal'); return; }
  RANKED = m === 'ranked'; lsSet('wh_ranked', RANKED); MAXLEN.brutal = RANKED ? LEN : 5; EO = null; setGM('brutal');
}
function gmMenu(ev) {
  const ck = on => `<span class="ms" style="margin-left:auto;width:16px;margin-right:-4px;font-size:16px;color:currentColor">${on ? 'check' : ''}</span>`;     // centang di kanan supaya indentasi kiri rapi
  const it = (m, t, on) => ({ t: `<span style="margin-right:22px">${t}</span>${ck(on)}`, fn: `setGameMode('${m}')`, cls: on ? 'on' : '', oc: { normal: '#ffcc44', brutal: '#ff9f43', ranked: '#ff5f7e' }[m] });
  const sub = n => ({ t: `<span style="margin-left:18px;margin-right:22px">${RNAME[n]}</span>${ck(rk() && LEN === n)}`, fn: `setLen(${n})`, oc: { 5: '#ff5f7e', 6: '#d56bff', 7: '#ff3b3b' }[n] });
  showMenu(ev, [it('normal', 'Normal', GM === 'normal'), it('brutal', 'Brutal', GM === 'brutal' && !RANKED), it('ranked', 'Ranked', rk()), sub(5), sub(6), sub(7)], { left: true, gap: 8, compact: true });
}
function setK(v) { CFG.K = Math.max(1, Math.round(+v || 5)); $('cfgRisk').value = CFG.K; lsSet('wh_cfg_v2', CFG); search(); }
function setOdds(L, v) {
  ODP = null;
  v = Math.max(0, Math.min(100, parseFloat(v) || 0)); const m = om();
  if (admSave()) {                       // jadi default semua akun; akun admin sendiri ikut default
    const base = JSON.parse(JSON.stringify(ODDS_BUILT)), d = whd(); if (d) ODMODES.forEach(k => Object.assign(base[k], d[k] || {}));
    base[m][L] = v; whdSet('odds', base); delete ODDS_OWN[m][L];
  } else ODDS_OWN[m][L] = v;
  lsSet('wh_odds_own_v1', ODDS_OWN); oddsCompute(); EO = null; oddsInputs(); search(); refreshDisc(); rndRender(); }
// bar panjang awalan bergaya panel game: lebar tiap segmen = peluang yang sudah dinormalkan
function oddsBar(get) {                                          // get(L) = batas maksimal; yang digambar adalah peluang SEKARANG (setelah adaptasi ronde)
  const M = modeMax(om()), mx = {}; let msum = 0;
  for (let L = 1; L <= 7; L++) { mx[L] = L <= M ? Math.max(0, +get(L) || 0) : 0; msum += mx[L]; }
  const cur = msum > 0 ? adaptOdds(mx, M) : mx; let sum = 0;
  for (let L = 1; L <= 7; L++) sum += cur[L];
  for (let L = 1; L <= 7; L++) {
    const b = $('ob' + L), t = $('ot' + L), v = $('cv' + L), pct = sum > 0 ? cur[L] / sum * 100 : 0;
    if (b) b.style.width = pct + '%';
    if (v) v.textContent = Math.round(pct);
    if (t) t.classList.toggle('dis', L > M);
  }
  const ms = $('oddsMaxSum'); if (ms) ms.textContent = `Total ${(Math.round(msum * 10) / 10).toLocaleString('id-ID')}%${msum > 0 && Math.abs(msum - 100) >= .05 ? ' (dinormalkan)' : ''}`;      // jumlah desimal sering meleset di belakang koma (99,99999…): dibulatkan, dan dianggap 100 kalau selisihnya kecil
}
const oddsFit = el => { el.style.width = (String(el.value === '' ? 0 : el.value).length + 0.3) + 'ch'; };   // lebar kolom = jumlah digit, jadi % ikut bergeser
function oddsPreview(el) { oddsBar(L => $('od' + L).value); }
function oddsAdmRender() {
  const el = $('oddsAdm'); if (!el) return;
  if (!(window.WH_CLOUD && window.WH_CLOUD.on)) { el.innerHTML = ''; return; }
  if (window.WH_CLOUD.isAdmin) {
    el.innerHTML = '';      // saklar default admin ada di akordion Dari match tersimpan
  } else {
    const own = ODMODES.some(m => Object.keys(ODDS_OWN[m]).length) || RFULL_OWN > 0;
    el.innerHTML = (whd() ? '<div class="status" style="line-height:1.5">Angka awal dari default admin.</div>' : '') + (own ? '<button style="margin-top:6px" onclick="oddsResetOwn()"><span class="ms">restore</span> Kembalikan ke default admin</button>' : '');
  }
}
// ---- peluang dari match tersimpan: panjang awalan yang benar-benar muncul di semua scan match mode ini ----
function oddsObs(mode) {      // awalan yang hanya muncul di satu match belum pasti (bisa salah baca atau kebetulan): dihitung 0,6x; yang muncul di dua match atau lebih penuh
  const cnt = {}, raw = {}; for (let L = 1; L <= 7; L++) { cnt[L] = 0; raw[L] = 0; } let total = 0, wt = 0, nm = 0; const seenIn = new Map();
  MATCHES.forEach(m => { if ((m.gm || 'ranked') !== mode) return; const s = new Set(); (m.log || []).forEach(e => { if (e && e.t && !(e.c === 'skip' && !VALIDM.has(e.t))) s.add(e.t); }); s.forEach(t => seenIn.set(t, (seenIn.get(t) || 0) + 1)); });
  MATCHES.forEach(m => {
    if ((m.gm || 'ranked') !== mode) return; nm++;
    (m.log || []).forEach(e => { if (!e || !e.t) return; if (e.c === 'skip' && !VALIDM.has(e.t)) return; const L = e.t.length; if (L >= 1 && L <= 7) { const w = Math.max(seenIn.get(e.t) || 0, CONF[e.t] || 0) >= 2 ? 1 : 0.6; raw[L]++; cnt[L] += w; total++; wt += w; } });
  });
  const pct = {}; for (let L = 1; L <= 7; L++) pct[L] = wt ? Math.round(cnt[L] / wt * 1000) / 10 : 0;
  for (let L = 1; L <= 7; L++) cnt[L] = Math.round(cnt[L]);
  return { cnt, total, nm, pct };
}
let BTHTML = '';
let ODP = null;      // ODP = angka dari match tersimpan yang sudah mengisi kotak tapi belum disimpan
const oddsVal = L => (ODP && ODP.m === om()) ? ODP.pct[L] : ODDS[om()][L];
function oddsObsRender() {
  const el = $('oddsObs'); if (!el) return;
  const m = om(), o = oddsObs(m), rows = [1, 2, 3, 4, 5, 6, 7];      // semua panjang tampil, walau 0%
  const body = o.total ? `<table class="bltab mst"><thead><tr><th>Panjang</th><th class="r">Muncul</th><th class="r">Peluang</th></tr></thead><tbody>${rows.map(L => `<tr${o.cnt[L] ? '' : ' style="opacity:.5"'}><td>${L} huruf</td><td class="r">${o.cnt[L].toLocaleString('id-ID')}</td><td class="r">${o.pct[L].toLocaleString('id-ID')}%</td></tr>`).join('')}</tbody></table><div class="odds-actions"><button type="button" class="oddsapply" onclick="oddsApplyObs()"><span class="ms">calculate</span> Pakai Sebagai Batas Maksimal</button><button type="button" class="oddsapply" onclick="btRun()"><span class="ms">science</span> Uji Akurasi Prediksi</button></div><div id="btOut">${BTHTML}</div>` : '<small>Belum ada scan tersimpan untuk mode ini.</small>';
  el.innerHTML = `<section class="oddsacc"><div class="odds-match-head"><h3 class="stt">Dari Match Tersimpan</h3><span>${o.total.toLocaleString('id-ID')} dari ${o.nm.toLocaleString('id-ID')} match</span></div><div class="oddsacb">${body}</div></section>`;
}
function btRun() {      // uji mundur: untuk tiap ronde yang katanya diketahui, hitung peluang awalan berikutnya dari data match LAIN, lalu cocokkan dengan awalan yang benar-benar muncul
  const mode = om(), O = ODDS[mode] || {}; let M = 0; for (let L = 1; L <= 7; L++) if (+O[L] > 0) M = L;
  const okE = e => e && e.t && !(e.c === 'skip' && !VALIDM.has(e.t));
  const ms = MATCHES.filter(m => (m.gm || 'ranked') === mode && (m.log || []).length > 1), cm = new Map(), sets = [], tots = []; let totAll = 0;
  ms.forEach(m => { const s = new Set(); let n = 0; m.log.forEach(e => { if (okE(e)) { s.add(e.t); n++; } }); sets.push(s); tots.push(n); totAll += n; s.forEach(t => cm.set(t, (cm.get(t) || 0) + 1)); });
  const rounds = []; let skipped = 0;
  ms.forEach((m, i) => { const as = msdAssign(m), bn = new Set([...((m.bans && m.bans.me) || []), ...((m.bans && m.bans.opp) || [])]); m.log.forEach((e, q) => { const nx = m.log[q + 1]; if (!okE(e) || !okE(nx)) return; const w = as[q] && as[q].w; if (!w || !w.startsWith(e.t)) { skipped++; return; } rounds.push({ w, nx: nx.t, i, bn }); }); });
  const gate = RND.full || 32;
  if (rounds.length < 10) { BTHTML = `<small>Ronde belum cukup (${rounds.length}). Simpan lebih banyak match terisi.</small>`; oddsObsRender(); return; }
  const evalF = (f0, f1) => {
    let top3 = 0, sp = 0, ll = 0, act = 0;
    rounds.forEach(r => {
      const on = totAll - tots[r.i] >= gate; if (on) act++;
      const tl = []; for (let L = Math.min(M, r.w.length - 1); L >= 1; L--) { const t = r.w.slice(r.w.length - L), base = +O[L] || 0; if (r.bn.has(t) || startCount(t) <= 1 || base <= 0) continue; const n = (cm.get(t) || 0) - (sets[r.i].has(t) ? 1 : 0); tl.push({ t, p: base * (on ? (n >= 2 ? 1 : n === 1 ? f1 : f0) : 1) }); }
      const sum = tl.reduce((s, x) => s + x.p, 0), me = tl.find(x => x.t === r.nx), pa = me && sum ? me.p / sum : 0;
      if (me && tl.filter(x => x.p > me.p).length < 3) top3++; sp += pa; ll += Math.log(Math.max(pa, 0.001));
    });
    return { top3: top3 / rounds.length, mean: sp / rounds.length, ll: ll / rounds.length, act };
  };
  // kalibrasi per awalan (cara sekarang): untuk tiap ronde, statistik (diharapkan, muncul) tiap awalan hanya dari match LAIN
  rounds.forEach(r => { const tl = []; for (let L = Math.min(M, r.w.length - 1); L >= 1; L--) { const t = r.w.slice(r.w.length - L), b0 = +O[L] || 0; if (r.bn.has(t) || startCount(t) <= 1 || b0 <= 0) continue; tl.push({ t, p: b0 }); } const s = tl.reduce((x, y) => x + y.p, 0) || 1; tl.forEach(x => { x.p /= s; }); r.tl = tl; });
  const S = ms.map(() => new Map()), nR = ms.map(() => 0), TOT = new Map(), cls = new Map();
  const isT = t => { let v = cls.get(t); if (v === undefined) { v = pvIsTrap(t) ? 1 : 0; cls.set(t, v); } return v; };
  const bump = (m, t, de, dh) => { const v = m.get(t) || { e: 0, h: 0 }; v.e += de; v.h += dh; m.set(t, v); };
  rounds.forEach(r => { nR[r.i]++; r.tl.forEach(x => bump(S[r.i], x.t, x.p, 0)); bump(S[r.i], r.nx, 0, 1); });
  S.forEach(m => m.forEach((v, t) => bump(TOT, t, v.e, v.h)));
  const CT = [[0, 0], [0, 0]]; TOT.forEach((v, t) => { CT[isT(t)][0] += v.h; CT[isT(t)][1] += v.e; });
  const MC = S.map(m => { const c = [[0, 0], [0, 0]]; m.forEach((v, t) => { c[isT(t)][0] += v.h; c[isT(t)][1] += v.e; }); return c; });
  const clp = (x, lo, hi) => Math.min(hi, Math.max(lo, x));
  const evalCal = K => {
    let top3 = 0, sp = 0, ll = 0, act = 0;
    rounds.forEach(r => {
      const i = r.i, on = true; act++;
      const fc = [0, 1].map(c => clp((CT[c][0] - MC[i][c][0] + 2) / (CT[c][1] - MC[i][c][1] + 2), 0.3, 2.5));
      const tl = r.tl.map(x => { let f = 1; if (on) { const tt = TOT.get(x.t) || { e: 0, h: 0 }, st = S[i].get(x.t) || { e: 0, h: 0 }; f = clp((tt.h - st.h + K * fc[isT(x.t)]) / (tt.e - st.e + K), 0.05, 3); } return { t: x.t, p: x.p * f }; });
      const sum = tl.reduce((s, x) => s + x.p, 0), me = tl.find(x => x.t === r.nx), pa = me && sum ? me.p / sum : 0;
      if (me && tl.filter(x => x.p > me.p).length < 3) top3++; sp += pa; ll += Math.log(Math.max(pa, 0.001));
    });
    return { top3: top3 / rounds.length, mean: sp / rounds.length, ll: ll / rounds.length, act };
  };
  const base = evalF(1, 1), old = evalF(0.15, 0.6), cal = evalCal(3); let bestK = { K: 3, r: cal };
  [1, 2, 5, 8, 12].forEach(K => { const r = evalCal(K); if (r.ll > bestK.r.ll) bestK = { K, r }; });
  const P = x => (x * 100).toFixed(1).replace('.', ',') + '%';
  const row = (t, r) => `<tr><td>${t}</td><td class="r">${P(r.top3)}</td><td class="r">${P(r.mean)}</td></tr>`;
  BTHTML = `<table class="bltab mst" style="margin-top:8px"><thead><tr><th>Cara Hitung</th><th class="r">3 Teratas</th><th class="r" style="white-space:nowrap">Rata-Rata</th></tr></thead><tbody>${row('Tanpa data bukti', base)}${row('Hitungan kemunculan (lama)', old)}${row('Kalibrasi per awalan (sekarang)', cal)}${row(`Kalibrasi, prior terbaik (${bestK.K})`, bestK.r)}</tbody></table><small style="display:block;margin-top:14px">${rounds.length.toLocaleString('id-ID')} ronde dari ${ms.length.toLocaleString('id-ID')} match diuji, ${skipped.toLocaleString('id-ID')} ronde dilewati karena katanya belum diketahui. Tiap ronde dihitung hanya dari match lain. Mengabaikan kata terpakai dan ronde. Prior terbaik hanya saran; sistem memakai 3.</small>`;
  oddsObsRender();
}
function oddsTrayRender() {
  const el = $('oddsTray'); if (!el) return;
  if (!ODP || ODP.m !== om()) { el.innerHTML = ''; return; }
  const adm = !!(window.WH_CLOUD && window.WH_CLOUD.on && window.WH_CLOUD.isAdmin);
  el.innerHTML = `<div class="labtray otray"><button type="button" class="labcell use" onclick="oddsDraftSave(false)">Simpan Pribadi</button>${adm ? '<button type="button" class="labcell use" onclick="oddsDraftSave(true)">Jadikan Default</button>' : ''}<button type="button" class="labcell" onclick="oddsDraftCancel()">Batal</button></div>`;
}
function oddsApplyObs() {      // isi kotak Batas maksimal di atas dengan angka dari match tersimpan; disimpan setelah dikonfirmasi lewat kotak melayang
  const m = om(), o = oddsObs(m); if (!o.total) { toast('Belum ada scan tersimpan untuk mode ini'); return; }
  ODP = { m, pct: o.pct }; oddsInputs();
}
function oddsDraftCancel() { ODP = null; oddsInputs(); }
function oddsDraftSave(def) {
  const d = ODP; if (!d) return; const m = d.m;
  if (def && window.WH_CLOUD && window.WH_CLOUD.isAdmin) {      // default semua akun
    const base = JSON.parse(JSON.stringify(ODDS_BUILT)), w = whd(); if (w) ODMODES.forEach(k => Object.assign(base[k], w[k] || {}));
    for (let L = 1; L <= 7; L++) { base[m][L] = d.pct[L]; delete ODDS_OWN[m][L]; }
    whdSet('odds', base);
  } else for (let L = 1; L <= 7; L++) ODDS_OWN[m][L] = d.pct[L];
  ODP = null; lsSet('wh_odds_own_v1', ODDS_OWN); oddsCompute(); EO = null; oddsInputs(); search(); refreshDisc(); rndRender();
  toast(def ? 'Disimpan sebagai default semua akun' : 'Peluang disimpan untuk akunmu');
}
function admSaveSet(on) { lsSet('wh_adm_save_def', on); oddsAdmRender(); oddsObsRender(); }
function oddsResetOwn() {
  ODDS_OWN = { normal: {}, brutal: {}, ranked: {} }; lsSet('wh_odds_own_v1', ODDS_OWN); RFULL_OWN = 0; lsSet('wh_rfull_own_v1', 0);
  oddsCompute(); RND.full = rfullEff(); EO = null; oddsInputs(); rndChanged(); toast('Kembali ke default admin');
}
let OM = null;                                   // mode yang sedang diedit di popup Peluang spawn (kosong = mode aktif)
const om = () => OM || oddsKey();
function oddsTab(k) { OM = k; ODP = null; EO = null; oddsInputs(); }
function oddsTabsRender() {
  const el = $('oddsTabs'); if (el) el.innerHTML = [['normal', 'Normal', '#ffcc44'], ['brutal', 'Brutal', '#ff9f43'], ['ranked', 'Ranked', '#ff5f7e']].map(([k, n, c]) => `<button class="dbt${om() === k ? ' active' : ''}" style="--tc:${c}" onclick="oddsTab('${k}')">${n}</button>`).join('');
  const cp = $('oddsCap'); if (cp) cp.innerHTML = om() === 'brutal' ? `<div class="kbox"><div><b>Batas Muncul Awalan 2 Huruf</b><small title="Setelah mencapai batas, game memotong awalan menjadi 1 huruf (misalnya yl → l). 0 menonaktifkan batas.">Lewat batas, awalan jadi 1 huruf. 0 = mati.</small></div><div class="kin"><input class="num" type="number" min="0" value="${CFG.cap2}" onchange="setCap2(this.value)"><span>kali</span></div></div>` : '';
}
function setCap2(v) { CFG.cap2 = Math.max(0, Math.round(+v || 0)); lsSet('wh_cfg_v2', CFG); EO = null; renderGroups(); search(); }
function oddsInputs() {
  oddsTabsRender(); oddsAdmRender(); oddsObsRender();
  for (let L = 1; L <= 7; L++) { const el = $('od' + L); if (!el) return; el.value = oddsVal(L) || 0; el.disabled = L > modeMax(om()) && om() !== 'ranked'; if (el.parentElement) el.parentElement.style.opacity = L > modeMax(om()) ? '.45' : ''; }      // Brutal: 6 dan 7 huruf selalu bisa diisi, redup bila belum aktif
  oddsBar(L => oddsVal(L)); oddsTrayRender(); fillCfg();
}
// ---- penanda kekuatan yang gampang dibaca (pengganti angka rasio) ----
// 0..5 batang: makin penuh makin mematikan. 5 = solve sudah habis (lawan tidak bisa menjawab).
function tier(e, rem) { if (rem <= 0) return 5; const r = e / rem; return r >= 200 ? 5 : r >= 80 ? 4 : r >= 30 ? 3 : r >= 10 ? 2 : r >= 3 ? 1 : 0; }
const TIER_NAME = ['Lemah', 'Lemah', 'Sedang', 'Kuat', 'Ganas', 'Ganas'];   // satu kata pendek (maks. 6 huruf)
function stTip(e, rem, tot) {                       // satu tooltip seragam untuk batang kekuatan, angka solve, dan barisnya: "Sedang (25 awal, 500 akhir)"
  tot = tot === undefined ? rem : tot;
  const awal = tot === 0 ? (rem > 0 ? '0 di kamus' : '0 awal') : (rem <= 0 ? '0/' + tot : rem === tot ? String(tot) : rem + '/' + tot) + ' awal';
  return `${TIER_NAME[tier(e, rem)]} (${awal}, ${e.toLocaleString('id-ID')} akhir)` + (tot === 0 && rem <= 0 ? ' · tidak muncul' : '');
}
function strengthLevel(e, rem, metric) {
  return metric === 'solve' ? (rem <= 0 ? 3 : rem <= 1 ? 2 : rem <= 3 ? 1 : 0)
    : metric === 'trigger' ? (e >= 80 ? 3 : e >= 30 ? 2 : e >= 10 ? 1 : 0)
    : cls4(tier(e, rem));
}
function strength(e, rem, tot, metric = 'ratio') {
  const level = strengthLevel(e, rem, metric);
  return '<span class="sg" style="color:' + SIG4[level] + '">' + sigSvg(level + 1) + '</span>';
}
// kartu ekor: awalan apa saja yang mungkin muncul untuk lawan (merah = trap, hijau = aman, coret = tidak akan muncul)
// defensif: 3 trap paling mungkin yang bisa DIKIRIM LAWAN KE KITA kalau kita menjawab kata ini (lewat jawaban balasannya)
let BXK = '', BX = [], BX_PRE = null;
const BX_RAW = new Map();
function bounceList() {                       // jawaban lawan yang mengembalikan awalan yang sedang kita jawab (berakhiran awalan itu dan awalan itu memang trap)
  const key = CURA + '|' + SIG_ST; if (BXK === key) return BX;
  BX_PRE = null;
  if (CURA && CURA.length <= MAXLEN[GM]) {      // hasil trapTailsOf(x).includes(CURA) hanya bergantung pada apakah kata itu juga berawalan CURA, jadi cukup dihitung dua kali, bukan sekali per kata
    const L = CURA.length, c = CFG[GM], O = effOdds(), SM = getSM(), fNo = tailF(CURA, L, false, c, O, SM), fOwn = tailF(CURA, L, true, c, O, SM);
    if (fNo || fOwn) {
      const rKey = CURA + '|' + WORDS.length;
      let raw = BX_RAW.get(rKey);
      if (!raw) {
        const cLast = CURA.charCodeAt(L - 1), cPrev = L > 1 ? CURA.charCodeAt(L - 2) : -1;
        raw = [];
        for (let i = 0, wn = WORDS.length; i < wn; i++) {
          const x = WORDS[i], nx = x.length;
          if (nx <= L || x.charCodeAt(nx - 1) !== cLast || (cPrev >= 0 && x.charCodeAt(nx - 2) !== cPrev)) continue;
          if (x.endsWith(CURA)) raw.push(x);
        }
        if (BX_RAW.size > 60) BX_RAW.clear();
        BX_RAW.set(rKey, raw);
      }
      const out = [], pre = new Set(), M = MAXLEN[GM];
      for (let i = 0; i < raw.length; i++) {
        const x = raw[i];
        if (!used.has(x) && (x.startsWith(CURA) ? fOwn : fNo)) {
          out.push(x);
          const mx = Math.min(M, x.length - 1);
          for (let k = 1; k <= mx; k++) pre.add(x.slice(0, k));
        }
      }
      BX = out; BX_PRE = pre;
    } else BX = [];
  } else BX = [];
  BXK = key; return BX;
}
var CURA = '';                                // awalan yang sedang dicari (untuk mendeteksi trap bolak-balik)
function dpList(ts) {      // daftar trap defensif Trap Untukku (dipakai dpills & pengelompokan Trap Barusan / Trap Lain)
  if (ts._dp !== undefined && ts._dpA === CURA) return ts._dp;
  const SM = getSM(), tally = new Map(), pMap = new Map();
  let pMax = 0;
  ts.tails.forEach(x => {
    if (!x.ok) return;
    if (x.p > pMax) pMax = x.p;
    if (!(x.back > 0)) return;
    counterTraps(x.t).forEach((c, u) => {
      tally.set(u, (tally.get(u) || 0) + x.p * c);
      pMap.set(u, Math.min(1, (pMap.get(u) || 0) + x.p));
    });
  });
  const bx = CURA ? bounceList() : [];
  if (bx.length && BX_PRE) {
    let bw = 0;
    ts.tails.forEach(x => { if (x.ok && BX_PRE.has(x.t)) bw += x.p; });
    if (bw > 0) { tally.set(CURA, Math.max(tally.get(CURA) || 0, bw)); pMap.set(CURA, Math.max(pMap.get(CURA) || 0, Math.min(1, bw))); }
  }
  // bolak-balik: trap yang dikirim balik lawan SAMA dengan awalan yang sedang kita jawab (esmus -> esmussar -> sardodesmus -> esmus lagi), diprioritaskan jika peluang sama
  const cut = Math.max(0.12, pMax * 0.3), minP = 0.05;      // tetap hitung ekor valid (mis. 2 huruf seperti ab di late game) selama peluangnya >= 5%
  const tr = [...tally].map(([u, w]) => {
    const bo = !!CURA && u === CURA, m = SM.get(u);
    const botRem = Math.max(solvesLeft(u), 0), rem = mySolvesLeft(u), tot = startCount(u);
    const dg = trapDanger(u, SM, rem);      // 5 tingkat: Habis (putih, pri 6-7) > Adaptif Sisa 1 (ungu, pri 5) > Kritis 1 solve (merah, pri 4) > lainnya (pri 0-3)
    const p = pMap.get(u) || 0, hi = p >= cut ? 1 : 0;
    return { u, w, p, hi, bo, m, adaptive: !!(m && m.gi < 0 && m.gi !== -5), pri: dg.pri, col: dg.col, lbl: dg.lbl, rem, botRem, tot };
  }).sort((a, b) => Math.round(b.p * 10) - Math.round(a.p * 10) || b.bo - a.bo || b.pri - a.pri || b.p - a.p || b.hi - a.hi || a.rem - b.rem || b.w - a.w || b.u.length - a.u.length).filter(x => x.bo || x.p >= minP);
  ts._dp = tr; ts._dpA = CURA;
  return tr;
}
function counterPillStyle(remaining, adaptive) {
  if (remaining <= 0) return { level:' depleted', color:'#fff' };
  if (remaining === 1) return { level:adaptive ? ' adaptive last-solve' : '', color:ADC };
  if (remaining === 2) return { level:'', color:'#ff4769' };
  if (remaining === 3) return { level:'', color:'#ff9f43' };
  return { level:'', color:'#ffcc44' };
}
function dpills(ts) {
  const tr = dpList(ts);
  if (!tr.length) return '';
  return `<div class="tails wr btm dp"><span class="ms dpic" title="Trap yang bisa dibalikkan lawan ke kamu" aria-hidden="true">repeat</span><div class="tin" data-all="${tr.length}">${tr.slice(0, 12).map(({ u, bo, m, adaptive, rem, botRem, tot, p }) => {
    const label = rem <= 0 ? 'Habis' : adaptive ? 'Adaptif' : 'Trap balik';
    const solveTxt = botRem !== undefined && rem < botRem ? `${rem} lokal (bot ${botRem})` : (tot === 0 ? '0 di kamus' : (rem === tot ? tot : rem + '/' + tot) + ' solve');
    const tip = `${label} · ${solveTxt} · peluang ${pc(p)}`;
    const {level,color:col} = counterPillStyle(rem,adaptive);
    if (bo) return `<i class="tp trap-route-pill${level} bounce" oncontextmenu="return false" style="--trap-tone:${col}" title="Bolak-balik (trap yang sama) · ${tip}"><span class="ms">all_inclusive</span>${u}</i>`;
    return `<i class="tp trap-route-pill${level}" ${m ? '' : `oncontextmenu="blMenu(event,'${u}');return false"`} style="--trap-tone:${col}" title="${tip}">${u}</i>`;
  }).join('')}${tr.length > 1 ? `<i class="tp more">+${tr.length}</i>` : ''}</div></div>`;      // jumlah pil yang tampil menyesuaikan lebar kotak (fitTails); sisanya jadi +N
}

const COMBO_LEVEL_LABELS = ['', 'Rendah', 'Sedang', 'Tinggi', 'Sangat tinggi'];
function comboPills(ts) {
  const targets = comboDisplayOrder(ts);
  if (!targets.length) return '';
  return `<div class="tails wr btm cb combo-summary" style="--combo-columns:${targets.length}">
    <span class="ms dpic" title="Jalur Kombo" aria-label="Jalur Kombo">route</span>${targets.map(route => {
      const level = comboStrength(route);
      const effect = route.selfKill || route.rem <= 0 ? 'Lawan kehabisan solve' :
        route.y.startsWith(route.T) ? 'Pakai satu solve lalu kirim target ke lawan' : 'Arahkan lawan untuk memakai solve';
      const tip = `${route.T} · ${COMBO_LEVEL_LABELS[level]}
Jika lawan dapat ${route.tail} dan main ${route.x}
Jika kamu dapat ${route.u}, mainkan ${route.y}
${effect}`;
      return `<div class="combo-cell combo-level-${level}" data-tip="${esc(tip)}">
        <span class="combo-name"><b>${esc(route.T)}</b>${route.src === 'ad' ? '<span class="combo-adaptive" aria-label="Adaptif">✦</span>' : ''}</span>
        ${sigSvg(level, true)}</div>`;
    }).join('')}</div>`;
}
const INFO_OPTS = [
  ['sum', 'Baca Situasi'],
  ['def', 'Trap Untukku']
];
const validInfo = key => key === 'none' || INFO_OPTS.some(([value]) => value === key);
function normalizeInfo(rows) {
  const migrate = key => key === 'tu' ? 'def' : (key === 'spawn' || key === 'new') ? 'none' : ['summary', 'pill', 'ratio', 'trap', 'cnt'].includes(key) ? 'sum' : key;
  const first = migrate(rows?.[0]), second = migrate(rows?.[1]);
  const primary = validInfo(first) ? first : 'sum';
  return [primary, validInfo(second) && primary !== second ? second : 'none'];
}
if (CFG.strategy !== 'off') CFG.strategy = 'def';
const storedInfo = lsGet('wh_info_v2', {}) || {};
const answerInfo = normalizeInfo(storedInfo.rows ?? [storedInfo[CFG.strategy] ?? lsGet('wh_info_v1', 'sum'), 'none']);
const hasAnswerInfo = key => answerInfo.includes(key);
const lvl5 = p => !(p > 0) ? 0 : p <= 0.25 ? 1 : p <= 0.5 ? 2 : p <= 0.75 ? 3 : 4;
function setInfo(row, key) {
  if (!validInfo(key) || (key !== 'none' && answerInfo[1 - row] === key)) return;
  answerInfo[row] = key;
  lsSet('wh_info_v2', { ...storedInfo, rows:answerInfo });
  renderView();
  showCardInfoPreview('strat');
  search();
}
function trapCardInfo(word, stats) {
  return sideInfo(stats,word);
}
const DOT_TRAP = '#ff5f7e', DOT_CNT = '#3dffb0', C_SOLVE = '#a78bfa', C_RATIO = '#fb923c';   // tiap info punya warna sendiri yang tidak berubah   // warna tetap: trap merah, counter hijau; yang berubah hanya isi bulatannya
const TRAPC = ['#7b8094', '#c98aa0', '#ec7595', '#fb6483', '#ff3b5f'];
const CNTC = ['#3dffb0', '#a3e635', '#ffcc44', '#fb923c', '#ff5f7e'];
// lv 0-4: bulatan terisi seperti air di gelas (0, 25, 50, 75, 100%)
const DOT_SVG = {
  target: '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><circle cx="12" cy="12" r="9.2" fill="none" stroke="currentColor" stroke-width="2"/><circle cx="12" cy="12" r="5" fill="none" stroke="currentColor" stroke-width="2"/><circle cx="12" cy="12" r="1.7" fill="currentColor"/></svg>',
  bolt: '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M13.2 2.5 5.6 13.4h5.2l-1.1 8.1 8.7-11.4h-5.3z" fill="currentColor"/></svg>',
};
// lima tingkat warna (0-4), hijau = bagus, merah = jelek; setiap info punya deret warna sendiri supaya merah/hijaunya tidak sama
const TRAP_PAL = ['#fb7185', '#fb923c', '#fbbf24', '#a3e635', '#4ade80'];     // peluang lawan kena trap: 0 (jelek) -> 4 (bagus)
const CNT_PAL = ['#10b981', '#84cc16', '#eab308', '#f97316', '#ef4444'];      // peluang counter: 0 (bagus) -> 4 (jelek)
const RAT_PAL = ['#b91c1c', '#c2410c', '#ca8a04', '#65a30d', '#16a34a'];      // rasio: Lemah -> Buntu
const RAT_CL = [0, 0, 1, 2, 3, 4];                                           // indeks TIER_NAME -> kelas warna rasio
const G3 = '#4ade80', Y3 = '#fbbf24', R3 = '#fb7185';       // tiga warna saja: hijau = menguntungkanmu, kuning = sedang, merah = merugikanmu
// Jebak = peluang lawan kena trapmu (besar = hijau); Balas = peluang lawan membalas menjebakmu (besar = merah)
const TRAP4 = ['#8b92a5', '#f59e0b', '#fbbf24', '#a3e635', '#4ade80'];     // Trap ("Kena"): 0% redup abu, 25% amber, 50% kuning, 75% hijau muda, 100% hijau
const CNT4 = ['#4ade80', '#fbbf24', '#f97316', '#ef4444'];     // Bahaya (counter): 4 tingkat, hijau (kecil, aman) -> merah (besar, bahaya)
const TRAP5 = ['#fb7185', '#fb7185', '#fb7185', '#fb7185', '#fb7185'], CNT5 = ['#4ade80', '#4ade80', '#4ade80', '#4ade80', '#4ade80'];     // satu warna per jenis (Trap merah, Counter hijau); tingkat dibaca dari panjang isiannya
const SIG4 = ['#fb7185', '#fbbf24', '#a3e635', '#22c55e'];      // empat tingkat sinyal: Lemah (merah), Sedang (kuning), Kuat (hijau muda), Ganas (hijau)
const cls4 = t => t <= 1 ? 0 : t === 2 ? 1 : t === 3 ? 2 : 3;     // tier 0-5 -> 4 kelas
const sigSvg = (n, pre) => `<svg class="table-signal" viewBox="0 0 19 9" width="19" height="9" aria-hidden="true" style="margin:${pre ? '0 5px 0 -1px' : '0 0 0 5px'};vertical-align:-1px">${[0, 5.25, 10.5, 15.75].map((x, i) => `<rect x="${x}" y="0.5" width="3.25" height="8" rx="1" fill="currentColor"${n > i ? '' : ' opacity="0.22"'}/>`).join('')}</svg>`;
function sumWord(w, ts, na) {      // mode Ringkasan: huruf akhir yang jadi awalan trap untuk lawan diberi warna yang sama dengan pil "Kena"
  const tr = ts.tails.filter(x => x.ok && x.trap); if (!tr.length || !(ts.pAny > 0)) return null;
  const L = Math.min(w.length, Math.max(...tr.map(x => x.t.length))), c = 'var(--situation-hit)';
  let h = ''; for (let i = 0; i < w.length; i++) h += i < na ? `<b>${w[i]}</b>` : i >= w.length - L ? `<span style="color:${c};font-weight:500">${w[i]}</span>` : w[i];
  return h;
}
function infoLine(html) { return '<div class="tails wr btm"><div class="tin">' + html + '</div></div>'; }
const fmtSolveN = n => n >= 10000 ? Math.round(n / 1000) + 'K' : n >= 1000 ? (n / 1000).toFixed(1).replace(/\.0$/, '') + 'K' : String(n);
function situationTable(solve, hit, counter, suffix, target, counterTrap, rawRem, exactSolve, counterLbl, hitColor = '', counterColor = '', counterDeadly = false) {
  const opacity = value => (.46 + .54 * Math.max(0, Math.min(1, Number(value) || 0))).toFixed(2);
  const remaining = solve === '–' ? Infinity : (Number.isFinite(rawRem) ? rawRem : Number(solve.split('/')[0]));
  const solveOpacity = opacity(1 - remaining / 6);
  const wideSolve = /\d{2,}|K/.test(solve);
  const hitBars = target ? cls4(tier(endCount(target), Math.max(0, solvesLeft(target)))) + 1 : lvl5(hit);
  const hitTone = hitColor || (target ? SIG4[Math.max(0, Math.min(3, hitBars - 1))] : '');
  const cntOp = counterDeadly ? '1' : opacity(counter);
  return `<div class="tails wr btm situation-table" aria-label="Baca Situasi">
    <span class="situation-cell situation-solve${wideSolve ? ' wide-solve' : ''}" style="--severity-opacity:${solveOpacity}" title="${suffix ? 'Awalan lawan: ' + esc(suffix) + ' · ' + (exactSolve ? exactSolve + ' solve' : 'Sisa / total jawaban') : 'Sisa / total jawaban'}"><span class="situation-solve-label">Solve</span><b class="situation-value">${solve}</b></span>
    <span class="situation-cell situation-hit" style="--severity-opacity:${opacity(hitBars / 4)}${hitTone ? ';--situation-hit:' + hitTone : ''}" title="${target ? 'Target trap: ' + esc(target) + ' · ' + TIER_NAME[tier(endCount(target), Math.max(0, solvesLeft(target)))] : target === null ? 'Tidak ada target trap' : 'Peluang kena trap: ' + pc(hit)}"><span>${target ? esc(target) : target === null ? '–' : 'Kena'}</span>${target === null ? '' : sigSvg(hitBars)}</span>
    <span class="situation-cell situation-counter" style="--severity-opacity:${cntOp}${counterColor ? ';--situation-counter:' + counterColor : ''}" title="${counterTrap ? 'Trap balik paling mematikan: ' + esc(counterTrap) + (counterLbl ? ' · ' + esc(counterLbl) : '') + ' · peluang ' + pc(counter) : 'Tidak ada trap balik terdeteksi'}"><span>${counterTrap ? esc(counterTrap) : '–'}</span>${counterTrap ? sigSvg(lvl5(counter)) : ''}</span>
  </div>`;
}
function situationCounter(ts) {
  const list = dpList(ts);
  if (!list.length) return null;
  let best = list[0];
  for (let i = 1; i < list.length; i++) {
    const x = list[i];
    if (x.pri !== best.pri ? x.pri > best.pri
      : x.rem !== best.rem ? x.rem < best.rem
      : x.bo !== best.bo ? x.bo > best.bo
      : x.p !== best.p ? x.p > best.p
      : x.w > best.w) best = x;
  }
  return best;
}
function renderAnswerInfo(ts, key, word) {
  if (key === 'def') return dpills(ts);
  if (key !== 'sum') return '';
  const tails = (ts.tails || []).filter(t => t.ok && word.endsWith(t.t)).sort((a, b) => b.p - a.p);
  const target = tails.find(t => t.trap && t.p > 0)?.t ?? null;
  const suffix = target || tails[0]?.t;
  const remN = suffix ? Math.max(0, solvesAfter(suffix, word)) : Infinity;
  const totN = suffix ? startCount(suffix) : 0;
  const solve = suffix ? fmtSolveN(remN) + '/' + fmtSolveN(totN) : '–';
  const exactSolve = suffix ? remN.toLocaleString('id-ID') + '/' + totN.toLocaleString('id-ID') : '';
  const counter = situationCounter(ts);
  const targetMatch = target ? getSM().get(target) : null;
  const hitColor = targetMatch ? gcolor(targetMatch.gi) : '';
  const counterColor = counter ? counterPillStyle(counter.rem, counter.adaptive).color : '';
  return situationTable(solve, ts.pAny, counter?.p ?? 0, suffix, target, counter?.u, remN, exactSolve, counter?.lbl, hitColor, counterColor, !!(counter && counter.rem <= 0));
}
function closeCardInfoPreview() { $('cardInfoPreview').hidden = true; }
function cardInfoPreviewStats() {
  // A late round after berangkat. Both lines use the same remaining replies and solve counts.
  const branches = [
    ['at', .90, [
      ['atestasi', [['si', .70], ['asi', .30]]],
      ['atraksi', [['si', .68], ['ksi', .32]]],
      ['atensi', [['si', 1]]],
      ['atur', [['ur', .70], ['tur', .30]]],
      ['atlet', [['let', .65], ['et', .35]]]
    ]],
    ['kat', .10, [['katarak', [['rak', .58], ['ak', .42]]]]]
  ];
  const traps = {
    ksi: [0, 2], asi: [1, 6, true], rak: [2, 5, true], let: [1, 6], et: [2, 8], tur: [3, 9], ur: [5, 11],
    tis: [0, 2], tik: [5, 9], afi: [5, 12], oid: [1, 2, true], ido: [2, 3, true], oma: [4, 5], bih: [3, 4], tus: [3, 4]
  };
  const answers = {
    si: [['sialitis', 'tis', .98], ['siatik', 'tik', .95], ['sigmoid', 'oid', .68],
      ['sianido', 'ido', .40], ['sialografi', 'afi', .72], ['sialoma', 'oma', .43], ['sibih', 'bih', .24]],
    let: [['letus', 'tus', .06]]
  };
  const adaptive = new Map(Object.keys(traps).filter(t => traps[t][2]).map(t => [t, { gi: -2 }]));
  const counters = new Map(), combos = new Map();
  for (const [tail, p, replies] of branches) {
    for (const [x, prompts] of replies) {
      for (const [u, spawn] of prompts) {
        const chance = p * spawn / replies.length;
        if (traps[u]) counters.set(u, (counters.get(u) || 0) + chance);
        for (const [y, T, targetSpawn] of answers[u] || []) {
          const route = combos.get(T) || { tail, x, y, T, m: replies.length, c: 0, chance: 0,
            rem: traps[T][0], src: adaptive.has(T) ? 'ad' : 'group' };
          route.c++;
          route.chance += chance * targetSpawn;
          combos.set(T, route);
        }
      }
    }
  }
  return {
    _dpA: CURA,
    _dp: [...counters].filter(([,p]) => p >= .05).map(([u,p]) => {
      const [rem, tot] = traps[u];
      return { u, p, rem, tot, m: true, adaptive:adaptive.has(u), ...trapDanger(u, adaptive, rem) };
    }).sort((a,b) => b.p - a.p),
    combos: [...combos.values()].sort((a,b) => b.chance - a.chance)
  };
}
function showCardInfoPreview(section) {
  if (section !== 'strat') return closeCardInfoPreview();
  const word = 'berangkat';
  const basePrev = cardInfoPreviewStats();
  const picked = CB_FOCUS.mode === 'group' ? cbFocusGroup() : null;
  const grpT = picked && picked.g.suffixes && picked.g.suffixes.length ? picked.g.suffixes[0] : '';
  const prevCombos = [
    { T: 'ksi', src: 'ad', pri: 3, rem: 0, chance: 0.72, c: 2, m: 3, tail: 'at', x: 'ataksi', u: 'si', y: 'siksi', selfKill: false },
    { T: 'asi', src: 'ad', pri: 2, rem: 1, chance: 0.54, c: 2, m: 4, tail: 'at', x: 'atasi', u: 'si', y: 'siasi', selfKill: false }
  ];
  if (grpT && grpT !== 'ksi' && grpT !== 'asi') {
    prevCombos.push({ T: grpT, src: 'group', pri: 1, rem: 3, chance: 0.45, c: 2, m: 4, tail: 'at', x: 'at' + grpT, u: grpT, y: 'ber' + grpT, selfKill: false });
  }
  const stats = { ...(answerInfo.includes('sum') ? tailScan(word) : {}), ...basePrev, combos: prevCombos };
  const wordHtml = cbWord(esc(word), stats);
  $('cardInfoPreviewBody').innerHTML = `<div class="w lw" style="--gc:var(--ok)"><div class="card-preview-head"><div class="card-preview-word">${wordHtml}</div><button type="button" class="sm sq" onclick="closeCardInfoPreview()" aria-label="Tutup Pratinjau"><span class="ms">close</span></button></div>${answerInfo.map(key => renderAnswerInfo(stats, key, word)).join('')}</div>`;
  $('cardInfoPreview').hidden = false;
}
function sideInfo(ts, word) { return answerInfo.map(key => renderAnswerInfo(ts, key, word)).join(''); }
function setStrat(v) {
  CFG.strategy = v;
  lsSet('wh_cfg_v2', CFG);

  renderView();
  search();
}
// semua akhiran milik grupmu yang cocok dengan kata (peta akhiran -> {gi, si}), pakai peta supaya cepat
// semua akhiran di grupmu ikut (termasuk yang 1 solve: kamus bisa belum lengkap); grup yang disembunyikan (g.off) tidak dihitung
const sufMap = () => {
  const m = new Map(), e1 = new Uint8Array(26), e2 = new Uint8Array(676);
  let has1 = false, maxL = 0;
  const idx = s => {
    const L = s.length; if (L > maxL) maxL = L;
    const c2 = s.charCodeAt(L - 1) - 97;
    if (c2 < 0 || c2 >= 26) return;
    if (L === 1) { has1 = true; e1[c2] = 1; }
    else { const c1 = s.charCodeAt(L - 2) - 97; if (c1 >= 0 && c1 < 26) e2[c1 * 26 + c2] |= (1 << L); }
  };
  GROUPS.forEach((g, gi) => { if (g.off) return; g.suffixes.forEach((s, si) => { if (s.length > MAXLEN[GM] || capHit(s) || adDead(s)) return; m.set(s, { gi, si, suf: s }); idx(s); }); });
  adList(false).forEach((s, si) => { const g = adGi(s), lc = adLast(s); m.set(s, { gi: g, rk: adRk(g) + (lc ? 0.005 : 0), si, suf: s, last: lc }); idx(s); });
  m._e1 = e1; m._e2 = e2; m._has1 = has1; m._maxL = maxL;
  return m;
};      // last = kesempatan terakhir (lempar koin): tetap dihitung trap, tampil pudar, di bawah Trap habis biasa
const EMPTY_ARR = [];
function allMatches(w, SM) {
  const n = w.length; if (n < 2) return EMPTY_ARR;
  const e2 = SM._e2;
  if (!e2) {
    const out = [];
    for (let L = 1; L <= STATL && L < n; L++) { const x = SM.get(w.slice(n - L)); if (x) out.push(x); }
    return out;
  }
  const c2 = w.charCodeAt(n - 1) - 97, c1 = w.charCodeAt(n - 2) - 97;
  if (c2 < 0 || c2 >= 26 || c1 < 0 || c1 >= 26) {
    const out = [];
    for (let L = 1; L <= STATL && L < n; L++) { const x = SM.get(w.slice(n - L)); if (x) out.push(x); }
    return out;
  }
  const h1 = SM._has1 && SM._e1[c2];
  let mask = e2[c1 * 26 + c2];
  if (!mask && !h1) return EMPTY_ARR;
  const out = [];
  if (h1) { const x = SM.get(w.slice(n - 1)); if (x) out.push(x); }
  const mx = n - 1 < SM._maxL ? n - 1 : SM._maxL;
  for (let L = 2; L <= mx; L++) {
    if (mask & (1 << L)) { const x = SM.get(w.slice(n - L)); if (x) out.push(x); }
  }
  return out;
}
// satu-satunya solve yang tersisa untuk prefix t (biar kelihatan kata apa itu)
function firstSolve(t, ex) {
  let lo = 0, hi = WORDS.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (WORDS[mid] < t) lo = mid + 1; else hi = mid; }
  for (let i = lo; i < WORDS.length && WORDS[i].startsWith(t); i++) { const x = WORDS[i]; if (x !== t && x !== ex && !used.has(x)) return x; }
  return '—';
}
function groupMatch(w) {
  for (let gi = 0; gi < GROUPS.length; gi++) {
    const sf = GROUPS[gi].suffixes;
    for (let si = 0; si < sf.length; si++) if (w.length > sf[si].length && w.endsWith(sf[si])) return { gi, si, suf: sf[si] };
  }
  return null;
}
const gcolor = gi => { if (gi === -1) return AD0C; if (gi < 0) return ADC; const c = (GROUPS[gi] && GROUPS[gi].color) || PALETTE[gi % PALETTE.length]; return palFix(c); };
const fmtRatio = (e, s) => s === 0 ? (e ? '∞' : '—') : (e / s >= 10 ? Math.round(e / s) : (e / s).toFixed(1)) + '×';

// ---------- sidebar grup trap (terpisah per mode: Normal maks 3 huruf, Brutal maks 5 huruf) ----------
let DRAG = null;
function saveGroups() { lsSet('wh_presets_v3', PRE); }
function changed() { saveGroups(); renderPresetBar(); renderGroups(); search(); refreshDisc(); }
function setSide(show, store = true) {
  $('side').classList.toggle('hide', !show);
  if (store) lsSet('wh_side', show);
}
const inPage = () => document.body.classList.contains('v-disc') || $('discModal').style.display === 'flex';
function updSideBtn() { const b = $('sideBtn'); if (b) b.setAttribute('data-tip', 'Atur trap'), b.removeAttribute('title'); }
function selActive() { const c = document.body.classList; return c.contains('v-db') ? (DB.sel ? DB.sel.size : 0) : c.contains('v-kb') ? 0 : c.contains('v-disc') ? (DISC.sel ? DISC.sel.size : 0) : 0; }
function sideGuard() { const on = !!selActive(), b = $('sideBtn'); if (b) b.classList.toggle('dis', on); if (on && !$('side').classList.contains('hide')) setSide(false, false); }
function toggleSide() {
  if (selActive() && $('side').classList.contains('hide')) { toast('Lepas pilihan untuk membuka sidebar'); return; }
  setSide($('side').classList.contains('hide'), !inPage());
}      // di halaman selain pencarian, pilihan buka/tutup tidak mengubah preferensi halaman pencarian
let LASTVIEW = 'search';
addEventListener('resize', () => updSideBtn());
function openGroups() { setSide(true); renderGroups(); }
// ---- preset ----
function renderPresetBar() {
  const P = PRE[GM];
  $('presetSel').innerHTML = P.list.map(p => `<option value="${p.id}"${p.id === P.active ? ' selected' : ''}>${esc(p.name)} (${p.groups.reduce((n, g) => n + g.suffixes.length, 0)})</option>`).join('');
}
function setPreset(id) {
  if (!PRE[GM].list.some(preset => preset.id === id)) return;
  if (PRE[GM].active !== id) DISC.bulkG = '';
  PRE[GM].active = id; GROUPS = GSTORE[GM]; saveGroups();
  $('grpNote').style.display = 'none'; renderPresetBar(); renderGroups(); search(); refreshDisc();
}
let presetAction = null;
function openPresetAction(kind, group = null) {
  const preset = activePreset(GM);
  if (kind === 'delete' && PRE[GM].list.length <= 1) { toast('Minimal harus ada satu preset'); return; }
  presetAction = { kind, mode: GM, id: preset.id, group };
  const deleting = kind === 'delete';
  const labels = { create: 'Preset Baru', copy: 'Duplikat Preset', rename: 'Ganti Nama Preset', delete: 'Hapus Preset', group: 'Ganti Nama Grup' };
  $('presetActionTitle').textContent = labels[kind];
  $('presetActionField').textContent = group ? 'Nama Grup' : 'Nama Preset';
  $('presetActionLabel').hidden = deleting;
  $('presetActionText').hidden = !deleting;
  $('presetActionText').textContent = deleting ? 'Hapus preset “' + preset.name + '” beserta semua grupnya?' : '';
  const name = $('presetActionName');
  name.value = group ? group.name || '' : kind === 'create' ? 'Preset ' + (PRE[GM].list.length + 1) : kind === 'copy' ? preset.name + ' (salinan)' : preset.name;
  const button = $('presetActionSubmit');
  button.textContent = deleting ? 'Hapus' : 'Simpan';
  button.className = deleting ? 'bulk-danger' : 'bt-seen';
  $('presetActionModal').style.display = 'flex';
  if (deleting) $('presetActionClose').focus();
  else { name.focus(); name.select(); }
}
function closePresetAction() { presetAction = null; $('presetActionModal').style.display = 'none'; }
function submitPresetAction() {
  if (!presetAction || presetAction.mode !== GM) return closePresetAction();
  const { kind, id, group } = presetAction, collection = PRE[GM];
  const original = collection.list.find(preset => preset.id === id);
  if (!original) return closePresetAction();
  const name = $('presetActionName').value.trim();
  if (kind !== 'delete' && kind !== 'group' && !name) { $('presetActionName').focus(); return; }
  closePresetAction();
  if (kind === 'group') {
    if (original.id === collection.active && original.groups.includes(group)) {
      group.name = name;
      changed();
    }
  } else if (kind === 'delete') {
    if (collection.list.length <= 1) return;
    collection.list = collection.list.filter(preset => preset.id !== id);
    setPreset(collection.active === id ? collection.list[0].id : collection.active);
  } else if (kind === 'rename') {
    original.name = name;
    setPreset(collection.active);
  } else {
    const groups = kind === 'copy' ? JSON.parse(JSON.stringify(original.groups)) : [];
    const preset = { id: uid(), name, groups, ...(kind === 'copy' && original.comboGroup ? {comboGroup:original.comboGroup} : {}) };
    collection.list.push(preset);
    setPreset(preset.id);
  }
}
function newPreset() { openPresetAction('create'); }
function dupPreset() { openPresetAction('copy'); }
function renamePreset() { openPresetAction('rename'); }
function delPreset() { openPresetAction('delete'); }
function toggleOff(i) { GROUPS[i].off = !GROUPS[i].off; changed(); toast(GROUPS[i].off ? `Grup #${i + 1} disembunyikan` : `Grup #${i + 1} ditampilkan`); }
function hdrFit() {      // header terlalu penuh sampai turun dua baris: sembunyikan dropdown mode (pindah ke Lainnya)
  const b = document.body, top = document.querySelector('header .top'); if (!top) return;
  b.classList.remove('hdr-tight');
  const ys = [...top.children].filter(e => e.offsetParent).map(e => { const r = e.getBoundingClientRect(); return r.top + r.height / 2; });
  if (ys.length && Math.max(...ys) - Math.min(...ys) > 8) b.classList.add('hdr-tight');
}
addEventListener('resize', hdrFit); addEventListener('load', hdrFit);
if (window.ResizeObserver) { const t = document.querySelector('header .top'); if (t) new ResizeObserver(hdrFit).observe(t); }
function setGM(gm) {
  if (!MAXLEN[gm]) return;
  MAXLEN.brutal = RANKED ? LEN : 5;
  GM = gm; GROUPS = GSTORE[gm]; lsSet('wh_gm', gm); renderPresetBar(); oddsInputs(); banBar();
  $('gmNormal').classList.toggle('active', gm === 'normal');
  $('gmBrutal').classList.toggle('active', gm === 'brutal');
  const dt = $('gmDropT'), dd = $('gmDrop'); if (dt) { dt.textContent = modeName(); dd.classList.toggle('bru', gm === 'brutal' && RANKED); dd.classList.toggle('ora', gm === 'brutal' && !RANKED); }
  { const gs = $('gmSet'); if (gs) { $('gmSetT').textContent = modeName(); gs.classList.toggle('bru', gm === 'brutal' && RANKED); gs.classList.toggle('ora', gm === 'brutal' && !RANKED); } }
  { const tc = { 5: '#ff5f7e', 6: '#d56bff', 7: '#ff3b3b' }[LEN] || '#ff5f7e'; ['gmDrop', 'gmSet'].forEach(id => { const e = $(id); if (e) e.style.setProperty('--gmc', tc); }); }
  $('sideMode').textContent = modeName(); hdrFit(); $('sideMode').style.color = gm === 'brutal' ? (RANKED ? '#ff5f7e' : '#ff9f43') : '#ffcc44';
  $('grpNote').style.display = 'none';
  if ($('oddsModal').style.display !== 'none') fillCfg();
  renderGroups(); search(); refreshDisc();
}
let RM = null;
function ruleModeMenu(ev) {
  const it = (m, t) => ({ t: `<span style="margin-right:18px">${t}</span><span class="ms" style="margin-left:auto;width:18px;font-size:16px">${RM === m ? 'check' : ''}</span>`, fn: `setRM('${m}')` });
  showMenu(ev, [it('normal', 'Normal'), it('brutal', '<span style="color:#ff9f43">Brutal</span> &amp; <span style="color:#ff5f7e">Ranked</span>')], { left: true, gap: 10, compact: true });
}
function fillCfg() {
  RM = om() === 'normal' ? 'normal' : 'brutal';
  const c = CFG[RM], M = modeMax(om());
  $('cfgMin').value = c.minLen; $('cfgMax').value = c.maxLen; $('cfgMax').max = M; $('cfgMin').max = M;
  $('cfgEnd').value = CFG.minEnd; $('cfgTrap').value = CFG.trap; $('cfgSolve').value = CFG.maxSolve;
  $('cfgRisk').value = CFG.K; $('cfgStrongBack').value = STRB;
}
function saveCfg() {
  const n = (id, d, lo, hi) => Math.min(hi, Math.max(lo, parseFloat($(id).value) || d)), c = CFG[RM || GM], M = modeMax(om());
  c.minLen = n('cfgMin', 1, 1, M); c.maxLen = Math.max(c.minLen, n('cfgMax', M, 1, M));
  CFG.minEnd = n('cfgEnd', 20, 1, 1e6); CFG.trap = n('cfgTrap', 5, 0.5, 1e6); CFG.maxSolve = n('cfgSolve', 15, 1, 1e6); DISC.minE = CFG.minEnd;
  lsSet('wh_cfg_v2', CFG); toast('Pengaturan disimpan'); renderGroups(); search(); refreshDisc();
}
// pilihan warna grup: sesuai skema warna web (tanpa color picker bawaan Windows)
const GROUP_COLOR_SHADES = [
  ['Electric mint', '#059e78', '#8ce6cf'],
  ['Merah muda', '#9e224d', '#ff8fb3'],
  ['Kuning', '#9e841f', '#ffe985'],
  ['Biru', '#187ea1', '#8ce2ff'],
  ['Cokelat', '#875427', '#ebb88a'],
  ['Oranye', '#9e4f17', '#ffb680'],
  ['Sian', '#078591', '#8cf0fa'],
  ['Hijau limau', '#69961c', '#d6f78d'],
  ['Putih', '#646c7a', '#ffffff'],
  ['Abu-abu', '#3d4554', '#abb8d0']
];
function openGroupColors(index) {
  const group = GROUPS[index];
  if (!group) return;
  const dialog = $('groupColorDialog'), palette = $('groupColorChoices');
  const selected = String(gcolor(index)).toLowerCase();
  const swatches = GROUP_COLOR_SHADES.flatMap(([name,dark,light],i) =>
    [dark,PALETTE[i],light].map((color,j) => ({color,label:name + ' ' + ['tua','sedang','muda'][j]})));
  palette.replaceChildren(...swatches.map(({color,label}) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.style.setProperty('--swatch',color);
    button.title = label;
    button.setAttribute('aria-label',label);
    button.setAttribute('aria-pressed',String(color === selected));
    button.onclick = () => {
      const current = GROUPS.indexOf(group);
      if (current >= 0) { setColorMenu(current,color); search(); refreshDisc(); }
      dialog.close();
    };
    return button;
  }));
  if (!dialog.open) dialog.showModal();
  (palette.querySelector('[aria-pressed="true"]') || palette.firstElementChild)?.focus();
}
function setColorMenu(i, v) {                       // warna dari menu ⚙ grup: simpan dan perbarui sidebar langsung
  GROUPS[i].color = v; saveGroups();
  const el = document.querySelector(`.grp[data-gi="${i}"]`); if (el) el.style.setProperty('--gc', v);
}
function setColor(i, v, el) { GROUPS[i].color = v; saveGroups(); el.closest('.grp').style.setProperty('--gc', v); }
function addGroup() {
  const index = GROUPS.length;
  GROUPS.push({ name: '', color: PALETTE[index % PALETTE.length], suffixes: [] });
  changed();
  scrollToTrapGroup(index);
}
function scrollToTrapGroup(index) {
  setSide(true);
  requestAnimationFrame(() => {
    const side = $('sideScroll');
    const group = $('grpList').querySelector('[data-gi="' + index + '"]');
    if (group) {
      side.style.removeProperty('--new-group-space');
      const top = side.scrollTop + group.getBoundingClientRect().top - Math.max(side.getBoundingClientRect().top,$('sideStk').getBoundingClientRect().bottom) - 8;
      const space = Math.ceil(top - (side.scrollHeight - side.clientHeight));
      if (space > 0) side.style.setProperty('--new-group-space',space + 'px');
      side.scrollTo({top,behavior:matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'});
    }
  });
}
async function delGroup(i) { const group = GROUPS[i]; if (!group || !await window.whConfirm(`Hapus grup #${i + 1}?`,{title:'Hapus Grup',acceptLabel:'Hapus'})) return; const index = GROUPS.indexOf(group); if (index < 0) return; GROUPS.splice(index, 1); changed(); }
function renameGroup(i) { if (GROUPS[i]) openPresetAction('group', GROUPS[i]); }
function addSuffixes(i) {
  const inp = $('gi-' + i), all = inp.value.toLowerCase().split(/[\s,;]+/).map(clean).filter(Boolean);
  if (!all.length) return;
  const parts = all.filter(p => p.length <= MAXABS[GM]);
  if (parts.length < all.length) toast(`${all.length - parts.length} dilewati (maks ${MAXABS[GM]} huruf)`);
  for (const p of parts) {
    GROUPS.forEach(g => g.suffixes = g.suffixes.filter(s => s !== p));   // satu akhiran hanya di satu grup
    GROUPS[i].suffixes.push(p);
  }
  markAddedTraps(parts); changed(); setTimeout(() => $('gi-' + i)?.focus(), 20);
}
function delSuffix(i, s) { GROUPS[i].suffixes = GROUPS[i].suffixes.filter(x => x !== s); changed(); }

// ---------- tambah trap cepat (dialog) ----------
let LASTGRP = 0;
function addSuffixesText(gi, text) {                // dipakai dialog "Tambah trap"; mengembalikan jumlah yang masuk
  const all = [...new Set(text.toLowerCase().split(/[\s,;]+/).map(clean).filter(Boolean))];
  const parts = all.filter(p => p.length <= MAXABS[GM]);
  if (parts.length < all.length) toast(`${all.length - parts.length} dilewati (maks ${MAXABS[GM]} huruf)`);
  for (const p of parts) { GROUPS.forEach(g => g.suffixes = g.suffixes.filter(s => s !== p)); GROUPS[gi].suffixes.push(p); }   // satu akhiran hanya di satu grup
  markAddedTraps(parts);
  return parts.length;
}
const chevOf = c => { const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="${c}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6 6-6"/></svg>`; return 'url(data:image/svg+xml,' + encodeURIComponent(svg).replace(/[()']/g, ch => '%' + ch.charCodeAt(0).toString(16).toUpperCase()) + ')'; };
function chevSync() {      // panah tiap dropdown mengikuti warna tulisannya (warna biasa tetap abu)
  const base = getComputedStyle(document.body).color;
  document.querySelectorAll('select').forEach(sel => {
    const c = getComputedStyle(sel).color;
    if (sel.dataset.chc === c) return; sel.dataset.chc = c;
    if (c === base) sel.style.removeProperty('--chev'); else sel.style.setProperty('--chev', chevOf(c));
  });
}
(function () { let t; const go = () => { clearTimeout(t); t = setTimeout(chevSync, 60); }; new MutationObserver(recs => { const o = $('out'); if (o && recs.every(r => r.target === o || o.contains(r.target))) return; go(); }).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['class', 'style'] }); addEventListener('change', go); addEventListener('load', go); go(); })();
// Tab di kolom isian: nilai yang berubah sering membuat daftar dirender ulang, sehingga fokus hilang dan Tab tidak ke mana-mana. Di sini fokus dipindahkan setelah render.
document.addEventListener('keydown', e => {
  const el = e.target;
  if (!el || !/^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName) || e.defaultPrevented || e.ctrlKey || e.altKey || e.metaKey) return;
  const enterNext = e.key === 'Enter' && el.tagName === 'INPUT' && el.closest('.banrow');
  if (e.key !== 'Tab' && !enterNext) return;
  const dir = e.shiftKey && e.key === 'Tab' ? -1 : 1, scope = el.closest('[id$="Modal"]') || document;
  const list = () => [...scope.querySelectorAll('input,select,textarea,button,a[href],[tabindex]')].filter(x => !x.disabled && x.tabIndex >= 0 && x.getClientRects().length);
  const before = list(), i = before.indexOf(el); if (i < 0 || !before[i + dir]) return;
  e.preventDefault();
  el.blur();
  const t = list()[i + dir]; if (!t) return;
  t.focus(); if (/^(INPUT|TEXTAREA)$/.test(t.tagName)) { try { t.select(); } catch (_) { } }
});
function gcolSync(s) { const o = s.selectedOptions && s.selectedOptions[0], c = o && o.dataset.c; s.classList.toggle('gcoln', !!c); s.classList.toggle('ggrad', !!(o && o.dataset.grad)); if (c) { s.style.setProperty('--gc', c); if (/^#/.test(c)) s.style.setProperty('--chev', chevOf(c)); } }
document.addEventListener('change', e => { const s = e.target; if (s && s.tagName === 'SELECT' && s.classList.contains('gcol')) gcolSync(s); });
function fillTrapGroups() {
  const sel = $('trapGrp');
  sel.innerHTML = GROUPS.map((g, i) => `<option value="${i}" data-c="${gcolor(i)}">#${i + 1}${g.name ? ' ' + esc(g.name) : ''} (${g.suffixes.length})</option>`).join('') + '<option value="new">+ Grup Baru</option>';
  sel.value = !GROUPS.length ? 'new' : String(Math.min(LASTGRP, GROUPS.length - 1)); sel.classList.add('gcol'); gcolSync(sel);
}
function openAddTrap(gi) {
  if (typeof gi === 'number') LASTGRP = gi;
  trapFillWhere();
  fillTrapGroups(); $('trapIn').value = ''; $('trapInfo').innerHTML = ''; $('trapModal').style.display = 'flex';
  setTimeout(() => $('trapIn').focus(), 30);
}
function closeAddTrap() { $('trapModal').style.display = 'none'; }
function trapFillWhere() {                          // mode & preset tujuan trap: dropdown (mengganti mode/preset aktif aplikasi)
  $('trapMode').innerHTML = `<option value="normal" data-c="#ffcc44"${GM === 'normal' ? ' selected' : ''}>Normal</option><option value="brutal" data-c="#ff5f7e"${GM === 'brutal' ? ' selected' : ''}>Brutal &amp; Ranked</option>`; $('trapMode').classList.add('gcol'); gcolSync($('trapMode'));
  const P = PRE[GM]; $('trapPre').innerHTML = P.list.map(p => `<option value="${p.id}"${p.id === P.active ? ' selected' : ''}>${esc(p.name)}</option>`).join('');
}
function trapSetMode(m) { setGM(m); LASTGRP = 0; trapFillWhere(); fillTrapGroups(); trapPreview(); }
function trapSetPre(id) { setPreset(id); LASTGRP = 0; trapFillWhere(); fillTrapGroups(); trapPreview(); }
function trapPreview() {                            // pratinjau langsung: akhir, solve, dan peringatan untuk tiap akhiran yang diketik
  const parts = [...new Set($('trapIn').value.toLowerCase().split(/[\s,;]+/).map(clean).filter(Boolean))];
  if (!parts.length) { $('trapInfo').innerHTML = ''; return; }
  $('trapInfo').innerHTML = parts.slice(0, 8).map(s => {
    const e = endCount(s), tot = startCount(s), long = s.length > MAXABS[GM], dimmed = !long && s.length > MAXLEN[GM], big = tot > CFG.maxSolve;
    const note = long ? `terlalu panjang (maks ${MAXABS[GM]})` : dimmed ? `redup, aktif di Ranked (${RNAME[s.length] || s.length})` : tot === 0 ? '0 solve, tidak akan muncul' : `${tot} solve` + (big ? ` (di atas ${CFG.maxSolve}: bukan trap)` : '');
    return `<div><b style="color:${long || tot === 0 ? '#ff5f7e' : big ? '#ffcc44' : '#3dffb0'}">${s}</b> · ${e.toLocaleString('id-ID')} akhir · ${note}</div>`;
  }).join('') + (parts.length > 8 ? `<div>… +${parts.length - 8}</div>` : '');
}
function submitTrap() {
  const v = $('trapGrp').value; let gi, created = false;
  if (v === 'new' || !GROUPS.length) { GROUPS.push({ name: '', color: PALETTE[GROUPS.length % PALETTE.length], suffixes: [] }); gi = GROUPS.length - 1; created = true; }
  else gi = +v;
  const n = addSuffixesText(gi, $('trapIn').value);
  if (!n) { if (created) GROUPS.pop(); toast('Tidak ada akhiran yang valid'); return; }
  LASTGRP = gi; changed(); toast(`${n} trap → #${gi + 1}`);
  if (created) scrollToTrapGroup(gi);
  $('trapIn').value = ''; $('trapInfo').innerHTML = ''; fillTrapGroups(); $('trapIn').focus();   // dialog tetap terbuka untuk input berikutnya
}

// ---------- pintasan keyboard (bisa dilihat dan diedit) ----------
const SC_DEFS = [
  { id: 'cmd', label: 'Command Palette', def: 'Ctrl+K', run: () => openCmd() },
  { id: 'notes', label: 'Catatan', def: 'Alt+C', run: () => openNotes() },
  { id: 'addWord', label: 'Tambah Kata', def: 'Alt+K', run: () => openAdd() },
  { id: 'addTrap', label: 'Tambah Trap', def: 'Alt+T', run: () => openAddTrap() },
  { id: 'sidebar', label: 'Tampil/Sembunyikan Grup Trap', def: 'Alt+G', run: () => toggleSide() },
  { id: 'mode', label: 'Ganti Mode Normal/Brutal/Ranked', def: 'Alt+M', run: () => setGameMode(GM === 'normal' ? 'brutal' : RANKED ? 'normal' : 'ranked') },
  { id: 'len5', label: 'Ranked Normal (5 Huruf)', def: 'Alt+5', run: () => setLen(5) },
  { id: 'len6', label: 'Ranked Legend (6 Huruf)', def: 'Alt+6', run: () => setLen(6) },
  { id: 'len7', label: 'Ranked Mythic (7 Huruf)', def: 'Alt+7', run: () => setLen(7) },
  { id: 'reset', label: 'Reset Terpakai', def: 'Alt+R', run: () => resetUsed() },
  { id: 'savematch', label: 'Simpan Match', def: 'Alt+S', run: () => msOpenSave() },
  { id: 'player', label: 'Cari Pemain', def: 'Alt+P', run: () => plOpen() },
  { id: 'blacklist', label: 'Buka Blacklist Trap', def: 'Alt+B', run: () => openBlTab('bl') },
  { id: 'validtrap', label: 'Tambah Trap Valid', def: 'Alt+V', run: () => openBlTab('seen') },
  { id: 'focus', label: 'Fokus Ke Kolom Pencarian', def: 'Alt+F', run: () => { setView('search'); const el = mode === 'end' ? $('b') : $('a'); el.focus(); el.select(); } },
];
const SC_FIXED = [['Cari di halaman', 'Ctrl+F'], ['Urungkan', 'Ctrl+Z'], ['Ulangi', 'Ctrl+Y']];
let SC = Object.assign(Object.fromEntries(SC_DEFS.map(d => [d.id, d.def])), lsGet('wh_shortcuts_v1', {})), SC_REC = null;
function comboOf(e) {                               // ubah kejadian tombol jadi teks seperti "Alt+W"
  if (['Control', 'Shift', 'Alt', 'Meta'].includes(e.key)) return '';
  const parts = []; if (e.ctrlKey || e.metaKey) parts.push('Ctrl'); if (e.altKey) parts.push('Alt'); if (e.shiftKey) parts.push('Shift');
  let key = e.key.length === 1 ? e.key.toUpperCase() : e.key;
  if (/^Key[A-Z]$/.test(e.code)) key = e.code.slice(3); else if (/^Digit\d$/.test(e.code)) key = e.code.slice(5);   // Alt+huruf tidak berubah karakter
  parts.push(key); return parts.join('+');
}
// ---------- shortcut OCR: global lewat bridge Python, disinkronkan ke bridge.py (config.json) ----------
const OCR_DEFS = [{ id: 'scan', label: 'Scan OCR', def: '\\' }, { id: 'region', label: 'Pilih Area OCR', def: "'" }, { id: 'scan_ban', label: 'Scan Ban', def: ']' }, { id: 'region_ban', label: 'Pilih Area Ban', def: '[' }, { id: 'cmd', label: 'Command Palette', def: 'ctrl+k' }, { id: 'cmd_pin', label: 'Always On Top Command Palette', def: 'alt+t' }, { id: 'cmd_focus', label: 'Fokus Command Palette', def: 'tab' }];
const OCR_MC = {};
let OCR = Object.assign({ scan: '\\', region: "'", scan_ban: ']', region_ban: '[', cmd: 'ctrl+k', cmd_pin: 'alt+t', cmd_focus: 'tab' }, lsGet('wh_ocrkeys_v1', {})), OCR_REC = null, OCR_PEND = false, OCR_MODS = new Set(), OCR_T = 0;
if (OCR.cmd_pin === 'ctrl+alt+t') { OCR.cmd_pin = 'alt+t'; lsSet('wh_ocrkeys_v1', OCR); }
const ocrFmt = h => (h || '').split('+').map(p => p.length === 1 ? p.toUpperCase() : p.split(' ').map(w => w.replace(/^./, c => c.toUpperCase())).join(' ')).join('+');
const OCR_MODN = { Control: 'ctrl', Alt: 'alt', Shift: 'shift', Meta: 'windows' }, OCR_ORD = ['ctrl', 'alt', 'shift', 'windows'];
const OCR_CODES = { Backslash: '\\', Slash: '/', Period: '.', Comma: ',', Semicolon: ';', Quote: "'", BracketLeft: '[', BracketRight: ']', Minus: '-', Equal: '=', Backquote: '`', Space: 'space', Enter: 'enter', Tab: 'tab', ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', Home: 'home', End: 'end', PageUp: 'page up', PageDown: 'page down', Insert: 'insert' };
function ocrMain(e) {
  const c = e.code || '';
  if (/^Key[A-Z]$/.test(c)) return c.slice(3).toLowerCase();
  if (/^Digit\d$/.test(c)) return c.slice(5);
  if (/^F\d{1,2}$/.test(c)) return c.toLowerCase();
  return OCR_CODES[c] || '';
}
const ocrAlt = () => OCR_DEFS.some(d => /^(left |right )?alt$/.test(OCR[d.id] || ''));   // Alt (kiri/kanan) dipakai OCR, jadi shortcut halaman ber-Alt mati
function ocrPause(on) { if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'pause_hotkeys', on })); }   // selama merekam, shortcut lama di bridge jangan ikut terpicu
function ocrRecord(id) { SC_REC = null; OCR_REC = OCR_REC === id ? null : id; OCR_MODS.clear(); ocrPause(!!OCR_REC); renderShortcuts(); }
function ocrCancel() { if (!OCR_REC) return; OCR_REC = null; OCR_MODS.clear(); ocrPause(false); }
function ocrSend(keys) {
  if (!ws || ws.readyState !== 1) { toast('Bridge belum jalan'); return false; }
  OCR_PEND = true; clearTimeout(OCR_T); OCR_T = setTimeout(() => { if (OCR_PEND) { OCR_PEND = false; toast('Bridge tidak merespons'); renderShortcuts(); } }, 3000);
  ws.send(JSON.stringify({ type: 'set_hotkeys', ...keys })); return true;
}
function ocrCommit(combo) {
  const id = OCR_REC; OCR_REC = null; OCR_MODS.clear();
  if (OCR_DEFS.some(d => d.id !== id && OCR[d.id] === combo)) { ocrPause(false); toast('Sudah dipakai OCR lain'); renderShortcuts(); return; }
  if (!ocrSend({ ...OCR, [id]: combo })) ocrPause(false);
  renderShortcuts();
}
document.addEventListener('keydown', e => {
  if (!OCR_REC) return;
  e.preventDefault(); e.stopPropagation();
  if (e.key === 'Escape') { ocrCancel(); renderShortcuts(); return; }
  if (e.key === 'Backspace' || e.key === 'Delete') { toast('Shortcut OCR tidak boleh kosong'); return; }
  if (OCR_MODN[e.key]) { OCR_MODS.add(OCR_MODN[e.key]); OCR_MC[OCR_MODN[e.key]] = e.code || ''; return; }
  const k = ocrMain(e); if (!k) { toast('Tombol ini tidak didukung'); return; }
  const mods = OCR_ORD.filter(m => (m === 'ctrl' && e.ctrlKey) || (m === 'alt' && e.altKey) || (m === 'shift' && e.shiftKey) || (m === 'windows' && e.metaKey));
  ocrCommit([...mods, k].join('+'));
}, true);
document.addEventListener('keyup', e => {                                // hanya modifier (mis. Alt saja): disimpan saat tombolnya dilepas
  if (!OCR_REC || !OCR_MODN[e.key] || !OCR_MODS.size) return;
  e.preventDefault(); e.stopPropagation();
  const ms = OCR_ORD.filter(m => OCR_MODS.has(m));
  ocrCommit(ms.length === 1 && /(Left|Right)$/.test(OCR_MC[ms[0]] || '') ? (/Right$/.test(OCR_MC[ms[0]]) ? 'right ' : 'left ') + ms[0] : ms.join('+'));      // modifier kanan dikenali terpisah (mis. Ctrl kanan)
}, true);
function scSave() { lsSet('wh_shortcuts_v1', SC); applyShortcutTitles(); }
function applyShortcutTitles() {
  const set = (id, base, sid) => { const el = $(id); if (!el) return; el.setAttribute('data-tip', base + (SC[sid] ? ` (${SC[sid]})` : '')); el.removeAttribute('title'); };
  set('btnReset', 'Reset Kata Terpakai', 'reset');
  const o = (id, base, k) => { const el = $(id); if (!el) return; el.setAttribute('data-tip', base + (OCR[k] ? ` (${ocrFmt(OCR[k])})` : '')); el.removeAttribute('title'); };
  o('btnScan', 'Scan OCR', 'scan'); o('banScanBtn', 'Scan Ban', 'scan_ban'); o('banAreaBtn', 'Pilih Area Ban', 'region_ban');
}
function renderShortcuts() {
  const groups = [
    ['Navigasi & Pencarian', ['cmd', 'focus', 'sidebar', 'notes', 'player']],
    ['Match & Mode Game', ['savematch', 'reset', 'mode', 'len5', 'len6', 'len7']],
    ['Kata & Trap', ['addWord', 'addTrap', 'blacklist', 'validtrap']]
  ];
  const table = (heading, rows) => `<section class="shortcut-group"><h3 class="stt">${heading}</h3>${rows}</section>`;
  const row = (label, binding) => `<div class="srow"><span>${label}</span>${binding}</div>`;
  const hotkey = (id, value, current, handler) => `<button type="button" class="kbd${current === id ? ' rec' : ''}" onclick="${handler}('${id}')">${current === id ? 'Tekan tombol…' : value}</button>`;
  const defs = new Map(SC_DEFS.map(item => [item.id, item]));
  const bridgeOwnsPalette = ws?.readyState === 1;
  const bridgeKey = id => hotkey(id, OCR_PEND ? 'Menyimpan…' : ocrFmt(OCR[id]), OCR_REC, 'ocrRecord');
  $('scList').innerHTML = groups.map(([heading, ids]) => table(heading, ids.map(id =>
    row(defs.get(id).label, id === 'cmd' && bridgeOwnsPalette ? bridgeKey(id) : hotkey(id, SC[id] || '— kosong —', SC_REC, 'scRecord'))).join(''))).join('') +
    table('Bridge & OCR', OCR_DEFS.filter(item=>item.id !== 'cmd').map(item => row(item.label, bridgeKey(item.id))).join('')) +
    table('Pintasan Tetap', SC_FIXED.map(([label, key]) => row(label, `<span class="kbd off">${key}</span>`)).join(''));
}
function openShortcuts() { SC_REC = null; renderShortcuts(); showSettingPanel('scModal'); }
function closeShortcuts() { closeSettingsHub(); }
function scRecord(id) { ocrCancel(); SC_REC = SC_REC === id ? null : id; renderShortcuts(); }
function resetShortcuts() { SC = Object.fromEntries(SC_DEFS.map(d => [d.id, d.def])); SC_REC = null; ocrCancel(); scSave(); if (OCR_DEFS.some(d => OCR[d.id] !== d.def)) ocrSend(Object.fromEntries(OCR_DEFS.map(d => [d.id, d.def]))); renderShortcuts(); toast('Dikembalikan'); }
// perekam: aktif saat sebuah pintasan diklik; berjalan paling awal supaya tidak memicu aksi lain
document.addEventListener('keydown', e => {
  if (!SC_REC) return;
  e.preventDefault(); e.stopPropagation();
  if (e.key === 'Escape') { SC_REC = null; renderShortcuts(); return; }
  if (e.key === 'Backspace' || e.key === 'Delete') { SC[SC_REC] = ''; SC_REC = null; scSave(); renderShortcuts(); return; }
  const c = comboOf(e); if (!c) return;                                  // baru tombol modifier: tunggu tombol utamanya
  const last = c.split('+').pop();
  if (!/^(Ctrl|Alt)\+/.test(c) && !/^F\d{1,2}$/.test(last)) { toast('Pakai Ctrl/Alt'); return; }
  if (ocrAlt() && /^Alt\+/.test(c)) { toast('Alt dipakai OCR, shortcut ber-Alt mati'); return; }
  const fixed = SC_FIXED.find(f => f[1] === c) || (c === 'Ctrl+Shift+Z' ? ['Ulangi'] : null);
  const other = SC_DEFS.find(d => d.id !== SC_REC && SC[d.id] === c);
  if (fixed || other) { toast(`Sudah dipakai: ${fixed ? fixed[0] : other.label}`); return; }
  SC[SC_REC] = c; SC_REC = null; scSave(); renderShortcuts();
}, true);
document.addEventListener('keydown', e => {                              // menjalankan pintasan
  if (SC_REC) return;
  const c = comboOf(e); if (!c) return;
  const d = SC_DEFS.find(x => SC[x.id] && SC[x.id] === c && (x.id !== 'cmd' || ws?.readyState !== 1));
  if (d && !(ocrAlt() && /^Alt\+/.test(c))) { e.preventDefault(); d.run(); }
});
(function () {                                          // Alt+S milik Simpan match: pintasan lain yang memakai kombinasi itu dipindah ke kombinasi bebas
  const want = SC.savematch; let moved = false;
  Object.keys(SC).forEach(id => { if (id !== 'savematch' && SC[id] === want) { const taken = new Set(Object.values(SC)); SC[id] = ['Alt+F', 'Alt+Q', 'Alt+E', 'Alt+D', 'Alt+A', 'Alt+J', 'Alt+K'].find(c => !taken.has(c)) || ''; moved = true; } });
  if (!('savematch' in lsGet('wh_shortcuts_v1', {})) || moved) scSave();
})();
(function () {      // Tambah kata pindah ke Alt+K, Blacklist Trap Alt+B, trap valid Alt+V: pintasan lain yang memakai kombinasi itu dipindah ke yang bebas
  const sv = lsGet('wh_shortcuts_v1', {}); let ch = false;
  if (sv.addWord === 'Alt+W') { SC.addWord = 'Alt+K'; ch = true; }
  const pool = ['Alt+W', 'Alt+F', 'Alt+Q', 'Alt+E', 'Alt+D', 'Alt+A', 'Alt+J', 'Alt+X', 'Alt+Z', 'Alt+N'];
  [['addWord', 'Alt+K'], ['blacklist', 'Alt+B'], ['validtrap', 'Alt+V']].forEach(([id, want]) => {
    if (SC[id] !== want) return;
    Object.keys(SC).forEach(o => { if (o !== id && SC[o] === want) { const taken = new Set(Object.values(SC)); SC[o] = pool.find(c => !taken.has(c)) || ''; ch = true; } });
    if (!(id in sv)) ch = true;
  });
  if (ch) scSave();
})();
applyShortcutTitles();
// kotak status bridge ikut warna titik (tanpa :has supaya jalan di semua browser)
(function () {
  const dot = $('dot'), box = $('bridgeBox'), sync = () => { const on = dot.classList.contains('on'); box.classList.toggle('on', on); $('ocrSeg').classList.toggle('on', on); };
  new MutationObserver(sync).observe(dot, { attributes: true, attributeFilter: ['class'] }); sync();
})();

// pindah posisi lewat angka (1 = paling atas)
function setGroupRank(i, n) { n = Math.min(GROUPS.length, Math.max(1, n)); const [g] = GROUPS.splice(i, 1); GROUPS.splice(n - 1, 0, g); changed(); }
function setSuffixRank(gi, si, n) {
  const g = GROUPS[gi], a = g.suffixes; n = Math.min(a.length, Math.max(1, n));
  if (n - 1 === si) return;
  groupsEdit(() => {
    const s = a[si];
    (g.pin ||= {})[s] ??= { idx: si, prev: a[si - 1] };
    a.splice(si, 1); a.splice(n - 1, 0, s);
  });
}
// pindah lewat drag: pos = indeks sisip pada array sebelum elemen dicabut
function moveSuffixTo(fg, fs, tg, pos) {
  const s = GROUPS[fg].suffixes[fs];
  GROUPS[fg].suffixes.splice(fs, 1);
  if (fg === tg && pos > fs) pos--;
  GROUPS[tg].suffixes.splice(pos, 0, s);
}
function editRank(ev, kind, gi, si) {
  ev.stopPropagation();                              // klik kotak nomor jangan ikut menaikkan baris
  const box = ev.currentTarget; if (box.querySelector('input')) return;
  const cur = box.textContent.replace('#', '').trim();
  box.draggable = false;
  const hd = box.closest('.hd'); if (hd) hd.draggable = false;      // saat mengetik angka, grup jangan ikut tertarik
  box.innerHTML = `<input value="${cur}" inputmode="numeric" onclick="event.stopPropagation()">`;
  const inp = box.firstChild; inp.focus(); inp.select();
  let done = false;
  const commit = () => {
    if (done) return; done = true;
    const n = parseInt(inp.value, 10);
    if (!n || String(n) === cur) { renderGroups(); return; }
    kind === 'g' ? setGroupRank(gi, n) : setSuffixRank(gi, si, n);
  };
  inp.onkeydown = e => { if (e.key === 'Enter') commit(); else if (e.key === 'Escape') { done = true; renderGroups(); } };
  inp.onblur = commit;
}

const moveOpts = i => GROUPS.map((g, k) => k === i ? '' : `<option value="${k}">#${k + 1}${g.name ? ' ' + esc(g.name) : ''}</option>`).join('') + '<option value="new">+ Grup Baru</option>';
// pindah akhiran ke grup lain lewat dropdown: masuk di urutan paling bawah grup tujuan (atur posisinya dengan klik nomor)
function moveSuffixToGroup(gi, si, v) {
  const s = GROUPS[gi]?.suffixes[si];
  if (s) placeTrapsInGroup([s], v);
}
// ---- tooltip instan: atribut title diubah jadi data-tip saat kursor masuk, lalu ditampilkan langsung ----
(function () {
  const tip = $('tip'); let cur = null;
  const hide = () => { cur = null; if (tip.matches(':popover-open')) tip.hidePopover(); tip.removeAttribute('popover'); tip.style.display = 'none'; };
  function show(el) {
    const t = el.getAttribute('data-tip'); if (!t) return hide();
    if (tip.matches(':popover-open')) tip.hidePopover();
    tip.removeAttribute('popover');
    if (el.closest('dialog[open]')) { tip.setAttribute('popover','manual'); tip.showPopover(); }
    cur = el; { const tc = el.getAttribute('data-tipc'); if (tc) { const nl = t.indexOf('\n'), hd = nl < 0 ? (t.indexOf(' ') < 0 ? t : t.slice(0, t.indexOf(' '))) : t.slice(0, nl); tip.innerHTML = `<span style="${/^linear-gradient/.test(tc) ? `background:${esc(tc)};-webkit-background-clip:text;background-clip:text;color:transparent` : `color:${esc(tc)}`};font-weight:500">${esc(hd)}</span>${esc(t.slice(hd.length))}`; } else tip.textContent = t; } tip.style.left = '0px'; tip.style.top = '0px'; tip.style.display = 'block';
    const r = el.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight;
    let x = r.left + r.width / 2 - w / 2, y = r.bottom + 7;
    if (y + h > innerHeight - 4) y = r.top - h - 7;                       // tidak muat di bawah -> taruh di atas
    const sd = el.closest('#side');
    if (sd && !sd.classList.contains('hide') && innerWidth > 820) {          // di sidebar: tooltip muncul di luar sidebar (kanan), jadi tidak menutupi baris lain
      const sr = sd.getBoundingClientRect(); x = sr.right + 8; y = r.top + r.height / 2 - h / 2;
    }
    tip.style.left = Math.max(6, Math.min(innerWidth - w - 6, x)) + 'px'; tip.style.top = Math.max(6, y) + 'px';
  }
  document.addEventListener('mouseover', e => {
    if (cur && !cur.isConnected) hide();                                   // elemen sudah dirender ulang
    const el = e.target.closest && e.target.closest('[title]:not([title=""]),[data-tip]');
    if (!el) { if (cur) hide(); return; }
    if (el.hasAttribute('title')) { el.setAttribute('data-tip', el.getAttribute('title')); el.removeAttribute('title'); }   // cegah tooltip bawaan
    if (el !== cur) show(el);
  });
  document.addEventListener('mouseout', e => { if (cur && !cur.contains(e.relatedTarget)) hide(); });
  document.addEventListener('mousedown', hide, true);
  document.addEventListener('scroll', hide, true);
  window.addEventListener('blur', hide);
})();
// heading grup yang sedang menempel di atas sidebar diberi garis atas & bawah (pengganti border kotak yang sudah tergulir)
(function () {
  const side = $('sideScroll'); let raf = 0;
  const upd = () => { raf = 0; const sh0 = $('sideStk'), top = sh0 ? sh0.getBoundingClientRect().bottom : side.getBoundingClientRect().top; document.querySelectorAll('#grpList .grp .hd').forEach(h => h.classList.toggle('stuck', h.getBoundingClientRect().top <= top + 2)); };
  side.addEventListener('scroll', upd, { passive: true });
  window.updStuck = upd;
  const sh = $('sideStk'), setH = () => { side.style.setProperty('--sh2', sh.offsetHeight + 'px'); upd(); };
  window.updSideHead = setH; if (window.ResizeObserver) new ResizeObserver(setH).observe(sh); if (document.fonts && document.fonts.ready) document.fonts.ready.then(setH); setH();
})();
// ---- menu kecil (⋯) supaya sidebar tidak penuh tombol ----
let SM_KEY = null;
function hideMenu() {
  const m = $('ctx');
  if (m) {
    if (m.matches(':popover-open')) m.hidePopover();
    m.removeAttribute('popover');
    m.style.display = 'none';
  }
  SM_KEY = null;
}
function showMenu(ev, items, o = {}) {
  ev.stopPropagation();
  const m = $('ctx'), anchor = o.anchor || ev.currentTarget, key = o.key || ev.currentTarget;
  if (SM_KEY === key && m.style.display !== 'none') { hideMenu(); return false; }      // klik pemicu yang sama lagi: tutup
  SM_KEY = key;
  m.innerHTML = items.map(it => it === '-' ? '<div class="sep"></div>' : it.html ? it.html : `<button${it.disabled ? ' disabled' : ''}${it.cls ? ` class="${it.cls}"` : ''}${it.tip ? ` data-tip="${it.tip.replace(/"/g, '&quot;')}"` : ''}${it.oc ? ` style="--oc:${it.oc}"` : ''} onclick="hideMenu();${it.fn}">${it.t}</button>`).join('');
  const r = anchor.getBoundingClientRect();
  m.classList.toggle('compact', !!o.compact);
  m.classList.toggle('divided', o.divided ?? !m.querySelector('.ctx-indent,.ctx-heading,.sep,.swatches'));
  m.classList.toggle('match-width', !!o.matchWidth);
  m.classList.toggle('attached', !!o.attached);
  m.style.maxHeight = o.maxH || '';
  m.style.overflowY = o.maxH ? 'auto' : '';
  m.style.width = o.matchWidth ? r.width + 'px' : '';
  m.style.maxWidth = '';
  m.style.gridTemplateColumns = '';
  m.style.display = 'flex';
  if (ev.currentTarget.closest('dialog[open]') && typeof m.showPopover === 'function') {
    m.setAttribute('popover', 'manual');
    if (!m.matches(':popover-open')) m.showPopover();
  }
  const w = m.offsetWidth, gap = o.gap ?? 4, below = r.bottom + gap;
  const spaceBelow = innerHeight - below - 8, spaceAbove = r.top - gap - 8;
  const above = (o.matchWidth || o.flip) && m.offsetHeight > spaceBelow && spaceAbove > spaceBelow;
  if (o.flip) {
    m.style.maxHeight = Math.max(40, above ? spaceAbove : spaceBelow) + 'px';
    m.style.overflowY = 'auto';
  }
  const h = m.offsetHeight, top = above ? r.top - h - gap : below;
  m.style.left = Math.max(8, Math.min(innerWidth - w - 8, o.left ? r.left : r.right - w)) + 'px';
  m.style.top = Math.max(8, Math.min(innerHeight - h - 8, top)) + 'px';
}
document.addEventListener('click', hideMenu);
document.addEventListener('keydown', e => { if (e.key === 'Escape') hideMenu(); });
function rowMenu(ev, gi, si) {
  const s = GROUPS[gi].suffixes[si];
  const items = [];
  GROUPS.forEach((g, k) => { if (k !== gi) items.push({ t: `<b style="color:${gcolor(k)}">#${k + 1}</b>${g.name ? ' ' + esc(g.name) : ''}`, cls: 'trap-row-destination', fn: `moveSuffixToGroup(${gi},${si},'${k}')` }); });
  items.push({ t: '<span class="ms">add</span> Grup Baru', fn: `moveSuffixToGroup(${gi},${si},'new')` }, { t: '<span class="ms">delete</span> Hapus Akhiran', fn: `delSuffix(${gi},'${s}')` });
  showMenu(ev, items, { divided:true });
}
// urutkan akhiran menurut rasio (akhir ÷ awal tersisa), terbesar dulu. Bisa diurungkan (Ctrl+Z / ↶): memakai riwayat yang sama dengan bersih-bersih
function ratioOf(s) { const e = endCount(s), rem = Math.max(solvesLeft(s), 0); return rem <= 0 ? Infinity : e / rem; }
// ubah susunan grup lewat satu fungsi: simpan kondisi sebelum/sesudah ke riwayat Ctrl+Z (dipakai sortir, naik sementara, bersih-bersih)
function groupsEdit(fn, msg) {
  const before = JSON.parse(JSON.stringify(GROUPS)); fn();
  const after = JSON.parse(JSON.stringify(GROUPS));
  if (JSON.stringify(before) === JSON.stringify(after)) return false;
  USED_UNDO.push({ cleanup: { mode: GM, pid: PRE[GM].active, before, after } }); USED_REDO.length = 0;
  changed(); if (msg) toast(msg);
  return true;
}
// urutan hasil "urutkan menurut rasio" belum final: tombol Simpan / Batal menempel di bawah sidebar, drag tetap bisa dilakukan dulu
let PEND = null;
function updPend() {
  const ok = PEND && PEND.mode === GM && PEND.pid === PRE[GM].active;
  if (PEND && !ok) PEND = null;                                    // pindah mode / preset = urutan dianggap disimpan
  const b = $('pendBar'); if (b) b.hidden = !PEND;
  const changedOrder = PEND && GROUPS.some((g, i) => g.suffixes.some((s, j) => s !== PEND.before[i]?.suffixes[j]));
  $('btnTrapUndo').hidden = !changedOrder && !hasPins(-1);
}
function undoTrapPosition() { if (PEND) pendCancel(); else restorePins(-1); }
function pendSave() { PEND = null; updPend(); toast('Urutan disimpan'); }
function pendCancel() {
  if (!PEND) return;
  GSTORE[PEND.mode] = JSON.parse(JSON.stringify(PEND.before)); GROUPS = GSTORE[GM];
  USED_UNDO.length = Math.min(USED_UNDO.length, PEND.undoLen); USED_REDO.length = 0;
  PEND = null; changed(); updPend(); toast('Urutan dikembalikan');
}
const TRAP_SORT_LABELS = { ratio: 'Rasio', ...TRAP_METRIC_LABELS };
function trapMetricMenu(event, label, current, handler) {
  const stem = label.toLowerCase();
  showMenu(event, ['Local', 'Bot'].map(source => {
    const key = stem + source;
    return { t: TRAP_METRIC_LABELS[key] + (current === key ? ' <span class="ms">check</span>' : ''),
      cls: current === key ? 'on' : '', fn: `${handler}('${key}')` };
  }), {flip:true});
}
function trapMetricHead(label, sort, handler, cls = '') {
  const active = sort.key?.startsWith(label.toLowerCase()) && Object.hasOwn(TRAP_METRIC_LABELS, sort.key);
  const source = active ? TRAP_METRIC_LABELS[sort.key] : 'Urutkan ' + label;
  return `<button type="button" class="trap-metric-sort ${cls}${active ? ' on' : ''}" aria-label="${source}" title="${source}" aria-haspopup="true"
    onclick="trapMetricMenu(event,'${label}','${sort.key}','${handler}')">${label}<span class="ms" aria-hidden="true">${active ? sort.dir > 0 ? 'arrow_upward' : 'arrow_downward' : 'expand_more'}</span></button>`;
}
function compareTraps(a, b, metric) {
  if (Object.hasOwn(TRAP_METRIC_LABELS, metric)) {
    return compareTrapValues(trapMetricValue(a,metric), trapMetricValue(b,metric), metric.startsWith('solve') ? 1 : -1) || a.localeCompare(b);
  }
  if (metric === 'solve') return solvesLeft(a) - solvesLeft(b) || endCount(b) - endCount(a) || a.localeCompare(b);
  if (metric === 'trigger') return endCount(b) - endCount(a) || solvesLeft(a) - solvesLeft(b) || a.localeCompare(b);
  const x = ratioOf(a), y = ratioOf(b);
  return (x === y ? 0 : y > x ? 1 : -1) || endCount(b) - endCount(a) || a.localeCompare(b);
}
function trapSortOptions(gi) {
  return [
    trapMenuHeading('Urutkan', 'sort'),
    ...Object.entries(TRAP_SORT_LABELS).map(([metric, label]) => ({
      t: label, cls: 'ctx-indent', fn: `sortTrapGroup(${gi},'${metric}')`
    }))
  ];
}
function sortTrapGroup(gi, metric) {
  const snap = JSON.parse(JSON.stringify(GROUPS)), n0 = USED_UNDO.length;                          // gi = indeks grup, atau -1 untuk semua grup
  const cmp = (a, b) => compareTraps(a, b, metric);
  const done = groupsEdit(() => GROUPS.forEach((g, i) => { if (gi < 0 || gi === i) { g.suffixes.sort(cmp); delete g.pin; g.sortMetric = metric; } }),
    (gi < 0 ? 'Semua grup' : `Grup #${gi + 1}`) + ' diurutkan');
  if (!done) toast('Sudah terurut');
  else { if (!PEND) PEND = { mode: GM, pid: PRE[GM].active, before: snap, undoLen: n0 }; updPend(); }
}
// klik baris akhiran: naik sementara ke paling atas grupnya; klik lagi untuk kembali ke posisi semula
function pinSuffix(gi, si) {
  const g = GROUPS[gi], s = g.suffixes[si]; if (!s) return;
  const pinned = g.pin && g.pin[s];
  if (!pinned && si === 0) { toast('Sudah paling atas'); return; }
  groupsEdit(() => {
    g.pin = g.pin || {};
    if (pinned) {
      const p = g.pin[s]; delete g.pin[s]; g.suffixes.splice(si, 1);
      const at = p.prev && g.suffixes.includes(p.prev) ? g.suffixes.indexOf(p.prev) + 1 : Math.min(p.idx, g.suffixes.length);
      g.suffixes.splice(at, 0, s);
    } else { g.pin[s] = { idx: si, prev: g.suffixes[si - 1] }; g.suffixes.splice(si, 1); g.suffixes.unshift(s); }
    if (!Object.keys(g.pin).length) delete g.pin;
  }, pinned ? `“${s}” kembali` : `“${s}” naik`);
}
function restorePins(gi) {                          // kembalikan semua akhiran yang dinaikkan sementara (gi = grup, atau -1 semua)
  groupsEdit(() => GROUPS.forEach((g, i) => {
    if ((gi >= 0 && gi !== i) || !g.pin) return;
    const pins = Object.entries(g.pin).filter(([s]) => g.suffixes.includes(s)).sort((a, b) => a[1].idx - b[1].idx);
    pins.forEach(([s]) => g.suffixes.splice(g.suffixes.indexOf(s), 1));
    pins.forEach(([s, p]) => g.suffixes.splice(Math.min(p.idx, g.suffixes.length), 0, s));
    delete g.pin;
  }), 'Dikembalikan');
}
const hasPins = gi => GROUPS.some((g, i) => (gi < 0 || gi === i) && Object.entries(g.pin || {}).some(([s, pin]) => {
  const index = g.suffixes.indexOf(s);
  return index >= 0 && index !== pin.idx;
}));
function groupMenu(ev, gi) {
  const g = GROUPS[gi];
  showMenu(ev, [
    ...trapSortOptions(gi),
    '-', { t: `<span class="cdot" style="background:${gcolor(gi)}"></span>Warna`, fn: `openGroupColors(${gi})` },
    '-', { t: '<span class="ms">edit</span> Ganti Nama', fn: `renameGroup(${gi})` },
    '-', { t: g.off ? '<span class="ms">visibility</span> Tampilkan Grup' : '<span class="ms">visibility_off</span> Sembunyikan', fn: `toggleOff(${gi})` },
    '-', { t: '<span class="ms">delete</span> Hapus Grup', fn: `delGroup(${gi})` }]);
}
function openOdds() {
  OM = null;
  RM = GM;
  oddsInputs();
  EO = null;
  rndRender();
  fillCfg();
  showSettingPanel('oddsModal');
}
function closeOdds() { closeSettingsHub(); }
function settingChoiceTable(name, selected, options, action, label = '', unavailable = 'none') {
  return `<div class="choice-table" role="group"${label ? ' aria-label="' + label + '"' : ''}>
    ${options.map(([key, title, detail, sample, extra]) => {
      const id = name + '-' + key;
      const input = `<input type="radio" id="${id}" name="${name}" value="${key}"${key !== 'none' && key === unavailable ? ' disabled' : ''}${key === selected ? ' checked' : ''} onchange="${action}">`;
      const text = `<b>${title}</b><small>${detail}</small>`;
      if (extra) return `<div class="choice-row">${input}<label class="choice-text" for="${id}">${text}</label>${extra}</div>`;
      return `<label class="choice-row">${input}<span>${text}</span>${sample ? `<span class="choice-sample" aria-hidden="true">${sample}</span>` : ''}</label>`;
    }).join('')}</div>`;
}
function infoRowTables(container, name, current, options, action) {
  const previous = [...container.querySelectorAll('.info-row')];
  container.innerHTML = current.map((key, i) => {
    const open = previous.length ? previous[i]?.open : i === 0;
    const label = 'Baris ' + (i + 1);
    return `<details class="info-row"${open ? ' open' : ''}><summary class="choice-heading">${label}<span class="ms ch" aria-hidden="true">expand_more</span></summary>${settingChoiceTable(name + '-' + i, key, options, action + '(' + i + ',this.value)', label, current[1 - i])}${key !== 'none' ? `<button class="info-clear" type="button" onclick="${action}(${i},'none')">Kosongkan Baris</button>` : ''}</details>`;
  }).join('');
}

const SOLVE_INFO_OPTIONS = [
  ['sum', 'Baca Situasi', 'Sisa jawaban dan peluang menjebak atau dibalas.'],
  ['def', 'Trap Untukku', 'Trap yang bisa dikirim balik oleh lawan.'],
  ['none', 'Kosong', 'Sembunyikan info di posisi ini.']
];
function openSolveInfo(event, index) {
  const items = SOLVE_INFO_OPTIONS.map(([key, title, detail]) => ({
    t: `<span><b>${esc(title)}</b><small>${esc(detail)}</small></span>`,
    cls: key === answerInfo[index] ? 'solve-info-option on' : 'solve-info-option',
    disabled: key === answerInfo[index] || (key !== 'none' && key === answerInfo[1 - index]),
    fn: `setInfo(${index},'${key}');$('solveInfo${index}').focus()`
  }));
  showMenu(event, items, { divided:true, matchWidth:true, flip:true, attached:true, gap:0, left:true });
}
function solveInfoPickers() {
  return answerInfo.map((selected, index) => {
    const [, label, description] = SOLVE_INFO_OPTIONS.find(([key]) => key === selected);
    return `<button type="button" class="choice-row solve-info-row" id="solveInfo${index}" onclick="openSolveInfo(event,${index})" aria-haspopup="true">
      <span class="solve-info-index">#${index + 1}</span>
      <span class="solve-info-label"><b>${esc(label)}</b><small>${esc(description)}</small></span>
      <span class="solve-info-chevron" aria-hidden="true"><span class="ms ch">expand_more</span></span>
      </button>`;
  }).join('');
}
function renderView() {
  $('infoBody').innerHTML = solveInfoPickers();
  const SP = [['def', 'Utamakan Defensif', 'Hybrid paling atas, lalu kata yang paling aman dari balasan lawan.'], ['off', 'Utamakan Ofensif', 'Hybrid paling atas, lalu kata dengan combo 2 langkah / menjebak.']];
  $('stratPick').innerHTML = settingChoiceTable('strategy-choice', CFG.strategy, SP, 'setStrat(this.value)');
  const cbPick = $('cbFocusPick');
  if (cbPick) {
    const picked = cbFocusGroup();
    const grpTitle = picked
      ? `Adaptif + Grup (<span style="color:${gcolor(picked.i)}">#${picked.i + 1}</span>)`
      : 'Adaptif + Grup Tertentu';
    const row = (val, title, sub) => `<label class="choice-row"><input type="radio" name="cb-focus-choice" value="${val}"${CB_FOCUS.mode === val ? ' checked' : ''} onchange="setCbFocus(this.value)"><span><b>${title}</b><small>${sub}</small></span></label>`;
    const grpRow = `<div class="choice-row"><input type="radio" id="cb-focus-group" name="cb-focus-choice" value="group"${CB_FOCUS.mode === 'group' ? ' checked' : ''} onchange="setCbFocus(this.value)"><label class="choice-text" for="cb-focus-group"><b>${grpTitle}</b><small>Incar trap Adaptif sekaligus trap dari grup pilihan sejak awal game.</small></label><button type="button" class="choice-chevron" onclick="openCbGroupMenu(event)" aria-label="Pilih grup fokus kombo" aria-haspopup="true"><span class="ms ch">expand_more</span></button></div>`;
    cbPick.innerHTML = `<div class="choice-table">${row('off', 'Mati', 'Sembunyikan target kombo 2 langkah di bawah kata.')}${row('ad', 'Adaptif Saja', 'Incar trap Adaptif (sisa 0–3 solve). Awal game fokus bertahan.')}${grpRow}</div>`;
  }
}
const DL_TABS = [['app', 'Aplikasi'], ['us', 'Userscript']];
let userscriptRelease = null;
let userscriptOnlyDialog = false;
let seenUserscriptRelease = '';
try { seenUserscriptRelease = localStorage.getItem('wh-userscript-release-seen') || ''; } catch {}

function renderUserscriptUpdate(allowed = true) {
  const visible = Boolean(allowed && userscriptRelease && userscriptRelease.version !== seenUserscriptRelease);
  $('userscriptUpdate').hidden = !visible;
  $('userscriptUpdateInstall').hidden = !visible;
  if (!visible) return false;
  $('userscriptUpdateHeading').textContent = 'Discord Userscript v' + userscriptRelease.version;
  renderReleaseNotes('userscriptUpdateNotes', userscriptRelease.notes);
  const modal = $('desktopUpdateModal');
  if (!modal.dataset.userscriptVersion) {
    modal.addEventListener('close', () => {
      seenUserscriptRelease = modal.dataset.userscriptVersion;
      delete modal.dataset.userscriptVersion;
      try { localStorage.setItem('wh-userscript-release-seen', seenUserscriptRelease); } catch {}
    }, { once: true });
  }
  modal.dataset.userscriptVersion = userscriptRelease.version;
  return true;
}

function showUserscriptUpdateWhenIdle() {
  if (!userscriptRelease || userscriptRelease.version === seenUserscriptRelease ||
      $('btnReset').classList.contains('on') || document.hidden) return;
  const modal = $('desktopUpdateModal');
  if (modal.open) {
    if (modal.dataset.appUpdateInstalled !== 'true' && renderUserscriptUpdate()) $('desktopUpdateBody').hidden = false;
    return;
  }
  if (document.querySelector('dialog[open]')) return;
  const popup = window.showDesktopUpdateDialog({ title: 'Yang Baru di 426800', action: 'Tutup' });
  userscriptOnlyDialog = modal.open;
  popup.then(() => { userscriptOnlyDialog = false; });
}

fetch(
  DESKTOP_WINDOW ? 'https://426800.vercel.app/userscript-release.json' : '/userscript-release.json',
  { cache: 'no-store', credentials: 'omit' }
).then(response => response.ok ? response.json() : null).then(release => {
  if (!release || !/^\d+\.\d+\.\d+$/.test(release.version) ||
      !Array.isArray(release.notes) || !release.notes.every(note => typeof note === 'string')) return;
  userscriptRelease = release;
  if (DLT === 'us' && $('dlModal').style.display === 'flex') renderDl();
  setTimeout(showUserscriptUpdateWhenIdle, 5000);
}).catch(() => {});

document.addEventListener('visibilitychange', showUserscriptUpdateWhenIdle);
document.addEventListener('close', event => {
  if (event.target.id !== 'desktopUpdateModal') setTimeout(showUserscriptUpdateWhenIdle, 0);
}, true);

window.showDesktopUpdateDialog = ({ title, heading = '', notes = [], action, offerPatch = false, installed = false }) => {
  const modal = $('desktopUpdateModal');
  if ($('btnReset').classList.contains('on')) return Promise.resolve('defer');
  if (modal.open) {
    if (!userscriptOnlyDialog) return Promise.resolve('dismiss');
    return new Promise(resolve => {
      modal.addEventListener('close', () => {
        setTimeout(() => resolve(window.showDesktopUpdateDialog({ title, heading, notes, action, offerPatch, installed })), 0);
      }, { once: true });
    });
  }
  $('desktopUpdateTitle').textContent = title;
  $('desktopUpdateHeading').textContent = heading;
  renderReleaseNotes('desktopUpdateNotes', notes);
  $('desktopUpdateAction').textContent = action;
  $('desktopUpdatePatch').hidden = !offerPatch;
  $('desktopUpdateApp').hidden = !heading && !notes.length;
  modal.dataset.appUpdateInstalled = String(installed);
  const hasUserscriptUpdate = renderUserscriptUpdate(!installed);
  $('desktopUpdateBody').hidden = !heading && !notes.length && !hasUserscriptUpdate;
  modal.returnValue = 'dismiss';
  modal.showModal();
  $('desktopUpdateBody').scrollTop = 0;
  return new Promise(resolve => {
    modal.addEventListener('close', () => {
      resolve(modal.returnValue);
      if (installed) setTimeout(showUserscriptUpdateWhenIdle, 0);
    }, { once: true });
  });
};
let DLT = 'app';
let desktopDlStatus = '';
let desktopDlBusy = false;
let desktopRelease = null;
let desktopPatch = null;
let patchBusy = false;
function openDl() {
  DLT = 'app'; renderDl(); $('dlModal').style.display = 'flex'; syncDlProgress();
  window.getDesktopPatch?.().then(release => {
    desktopPatch = release;
    if ($('dlModal').style.display === 'flex') renderDl();
  }).catch(() => {});
  if (window.desktopReleaseInfo && !desktopRelease) {
    const info = DESKTOP_WINDOW
      ? fetch('/api/app-release').then(response => response.ok ? response.json() : window.desktopReleaseInfo())
      : window.desktopReleaseInfo();
    info.then(release => {
      desktopRelease = release;
      if (DLT === 'app' && $('dlModal').style.display === 'flex') renderDl();
    }).catch(() => {});
  }
}
window.openManualDownload = openDl;
async function downloadLatestPatch() {
  if (!desktopPatch || patchBusy) return;
  patchBusy = true; renderDl();
  try { await window.downloadDesktopPatch(desktopPatch); toast('Patch dikirim ke daftar unduhan.'); }
  catch (error) { toast(error.message || 'Unduhan patch gagal.'); }
  finally { patchBusy = false; renderDl(); }
}
function openUpdateDownloadMenu(event) {
  const items = [];
  if (DESKTOP_WINDOW) items.push({ t:'Update Otomatis', fn:'requestSystemUpdate()' });
  items.push({ t:'Unduh Manual', fn:'downloadLatestPatch()' });
  showMenu(event, items, { divided:true, flip:true, matchWidth:true });
}
function requestSystemUpdate() {
  if ($('btnReset').classList.contains('on')) return toast('Selesaikan atau reset match untuk melihat update.');
  window.checkDesktopUpdateWhenIdle(true);
}
function closeDl() { $('dlModal').style.display = 'none'; syncDlProgress(); }
function dlTab(k) { DLT = k; renderDl(); $('dlBody').scrollTop = 0; }
function syncDlProgress() {
  const status = $('desktopDlStatus');
  if (status) status.textContent = desktopDlBusy ? '' : desktopDlStatus;
  const pill = $('downloadPill');
  const visible = desktopDlBusy;
  pill.hidden = !visible;
  if (visible) pill.querySelector('.downloadProgress').textContent = desktopDlStatus;
}
const DOWNLOAD_HISTORY = {
  "app": [
    [
      "1.1.244",
      [
        "Pembaruan transisi untuk menyiapkan reset versi ke rilis publik v1.0 — pasang pembaruan ini agar aplikasi otomatis menerima v1.0 saat dirilis."
      ]
    ],
    [
      "1.1.243",
      [
        "Posisi toast kini adaptif ke sisi kiri (boleh 2 baris) saat kotak HUD Always-On berada di kanan bawah, ke sisi kanan saat HUD di kiri, dan naik ke atas HUD saat HUD berada di tengah."
      ]
    ],
    [
      "1.1.242",
      [
        "Selaraskan warna baris Baca Situasi: sel tengah mengikuti warna grup/tingkat trap target, dan sel kanan (trap balik) mengikuti warna tingkat bahaya pil di Trap Untukku (putih/ungu/merah/oranye/kuning)."
      ]
    ],
    [
      "1.1.241",
      [
        "Perbaiki Klik Tanpa Pindah Fokus (Bridge v52): lepas setFocusable(false) agar semua tombol/centang tetap bisa diklik normal, dan kembalikan fokus ke Roblox otomatis 50 ms setelah klik."
      ]
    ],
    [
      "1.1.240",
      [
        "Kirim thumbnail tangkapan bubble terbaik dari Bridge v51 untuk giliran terkonfirmasi (kamu & lawan) maupun Perlu Dicek, dan tampilkan di modal Perbaiki Kata."
      ]
    ],
    [
      "1.1.239",
      [
        "Perbaiki trap grup yang juga masuk Adaptif (seperti gaan) agar tidak terseret ke kolom kiri (Dihindari) ketika akhiran lain di kata yang sama masuk blacklist/risiko."
      ]
    ],
    [
      "1.1.238",
      [
        "Sel trap balik di baris Baca Situasi kini menyorot trap paling mematikan (Habis/0 solve putih > Adaptif/Kritis > Bahaya) meski peluangnya kecil, bukan sekadar yang paling mungkin muncul."
      ]
    ],
    [
      "1.1.237",
      [
        "Perbaiki mode Klik Tanpa Pindah Fokus di aplikasi desktop dengan mengaktifkan kembali setFocusable(false) + showInactive() agar klik di jendela 426800 tidak mencuri fokus dari Roblox."
      ]
    ],
    [
      "1.1.236",
      [
        "Perbaiki rekomendasi faulty di Brutal: kata yang hanya menyisakan awalan 1 huruf (mis. akhiran 2+ huruf di-blacklist/tak bisa spawn) otomatis masuk Dihindari, dan cegah trap grup yang tak bisa spawn membypass blacklist."
      ]
    ],
    [
      "1.1.235",
      [
        "Perbaiki bug kritis ReferenceError (tailF tidak terdefinisi di bounceList) yang menyebabkan hasil pencarian tidak muncul saat scan/ketik."
      ]
    ],
    [
      "1.1.234",
      [
        "Kembalikan semua akordion filter ke mode overlay (tidak mendorong tabel ke bawah) dengan min-height kontainer modal yang cukup memuat akordion penuh, dan hapus tombol Reset Filter yang redundan."
      ]
    ],
    [
      "1.1.233",
      [
        "Ubah akordion filter #clnFilters (Trapku), .profile-filter, dan .ms-filter-overlay menjadi aliran normal (position: static) agar tidak pernah terpotong tepi bawah modal."
      ]
    ],
    [
      "1.1.232",
      [
        "Cegah akordion filter terpotong di semua halaman/modal, jadikan label Aktif bisa diklik untuk reset ke Default di semua filter, dan buat PASTI/Istilah lebih andal dengan prefixsearch + retry ringan."
      ]
    ],
    [
      "1.1.231",
      [
        "Perbaiki PASTI/Istilah yang sering gagal akibat antrean Wikimedia (kurangi request duplikat + percepat jeda antrean) dan rapikan kotak pesan sumber tidak merespons dengan padding serta border bawah."
      ]
    ],
    [
      "1.1.230",
      [
        "Dukung perintah hapus + shortcut singkat di Command Palette: hapus k <kata>, hapus t <trap>, hapus v <valid>, dan hapus b <blacklist>."
      ]
    ],
    [
      "1.1.229",
      [
        "Tampilkan format lokal/bot (mis. 6/7) pada judul Sudah Ada di Eksplor Kata bila jumlah kata di kamus lokal berbeda dengan jumlah Bot."
      ]
    ],
    [
      "1.1.228",
      [
        "Tambahkan filter Jumlah Huruf, Grup, dan Status Solve di tab Solve Inbox, serta ratakan lebar kolom filter Asal di Eksplor Trap agar tidak ada ruang kosong."
      ]
    ],
    [
      "1.1.227",
      [
        "Cegah hasil scan berubah/hilang saat mengetik akibat always_on_word giliran sebelumnya, pisahkan pertahanan solve lokal vs bot (0/1 lokal jadi bahaya kritis termasuk fi→isme), perkuat gradien bawah HUD & geser toast adaptif."
      ]
    ],
    [
      "1.1.226",
      [
        "Perbaiki konfirmasi kata OOV cepat di Always-On (Bridge v50: batas awalan+akhiran >=2 huruf dengan conf >=0,88 langsung terkonfirmasi) dan cegah baris urutan scan terbalik/duplikat saat hasil giliran masuk setelah awalan berikutnya."
      ]
    ],
    [
      "1.1.225",
      [
        "Perbaiki Always-On OCR (Bridge v49) yang salah membaca II/III menjadi I akibat CTC collapse, dengan deteksi geometris batang I murni dan pemulihan II pada awalan campuran."
      ]
    ],
    [
      "1.1.224",
      [
        "Percepat Command Palette: preview live tanpa drop saat mengetik cepat, hapus jeda sinkron kamus Discord 8MB di thread utama/WebSocket (kini delta ringan + background thread)."
      ]
    ],
    [
      "1.1.223",
      [
        "Ubah posisi kotak HUD Always-On agar selalu anchor bottom (tumbuh ke atas saat baris bertambah, tepi bawah tetap di posisi terakhir yang kamu geser)."
      ]
    ],
    [
      "1.1.222",
      [
        "Percepat scan ke hasil muncul (Bridge v47: prioritas OCR awalan di atas OCR bubble latar belakang, 1x tangkap layar, polling lebih cepat; App: cache DCACHE & autoTraps tetap hangat antar giliran, pool kandidat terukur tanpa reorder)."
      ]
    ],
    [
      "1.1.221",
      [
        "Hilangkan celah antara top bar Bridge dan tab Awalan/Ban/5-X, percepat menu Posisi (elipsis CSS tanpa reflow + debounce), dan simpan tanggal pesan Discord asli sebagai acuan override kata/trap."
      ]
    ],
    [
      "1.1.220",
      [
        "Trap di grupmu (mis. idae) tidak lagi ditarik ke Dihindari akibat akhiran lain di Blacklist/0-solve (mis. didae), dan perbaiki deteksi G vs C (ngges/ngces) di Bridge v46 + koreksi khusus C/G."
      ]
    ],
    [
      "1.1.219",
      [
        "Perketat ambang koreksi otomatis Always-On (hanya koreksi bila tak nyambung & kandidat unik kuat >=3-5 solve, anti-overcorrect) serta optimasi anggaran scan 55ms dan lazy tailScan untuk kartu Dihindari yang tampil."
      ]
    ],
    [
      "1.1.218",
      [
        "Perbaiki salah baca G/C (nggi/nggol) di Always-On (Bridge v45 + koreksi kamus otomatis), hapus pergeseran urutan kartu 2-tahap saat sedang mengetik, dan pastikan semua kartu langsung menampilkan 2 baris info."
      ]
    ],
    [
      "1.1.217",
      [
        "Memperjelas penjelasan Batas Risiko, Balasan Ekor Kuat, dan tooltip Panjang Akhiran di pengaturan Syarat Jadi Trap."
      ]
    ],
    [
      "1.1.216",
      [
        "Percepat Eksplor Trap, Validitas Trap (termasuk tab Blacklist), dan modal tempel Hasil Cek Trap/Kata dengan pagination awal 50 baris (+100 per klik) serta lazy-load dropdown grup."
      ]
    ],
    [
      "1.1.215",
      [
        "Dukung format CEK TRAP Sierra dengan status \"Bisa Muncul\" / \"Tidak Bisa Muncul\" di aplikasi Web/Desktop dan Userscript Discord v2.8.1."
      ]
    ],
    [
      "1.1.214",
      [
        "Konsolidasi sumber online Eksplor Kata ke 7 kategori rapi (bisa dibuka untuk atur per sumber), tambah sinkronisasi kamus lokal di Bridge v44, dan hubungkan userscript Discord v2.8.0 ke aplikasi Desktop secara lokal."
      ]
    ],
    [
      "1.1.213",
      [
        "Rapikan urutan sumber Eksplor Kata: Wiktionary & Wikipedia (Indonesia di atas, Inggris di bawah) berdekatan, GBIF & Imbuhan tetap di paling bawah, dan label memakai format Kateglo/KBBI & PASTI/Istilah tanpa spasi."
      ]
    ],
    [
      "1.1.212",
      [
        "Tambah 9 sumber baru di Eksplor Kata: Obat & Farmasi (RxNav/openFDA), Istilah Medis (NLM/ICD-10), Biologi+ (iNaturalist/CoL/WoRMS), Wiktionary EN, Wikipedia EN, Wikidata, Bahasa Daerah Lain, Kateglo/KBBI, dan PASTI/Istilah."
      ]
    ],
    [
      "1.1.211",
      [
        "Ubah kapitalisasi label opsi Target Kombo Ringkas menjadi \"Adaptif Saja\"."
      ]
    ],
    [
      "1.1.210",
      [
        "Selaraskan Target Kombo Ringkas dengan desain lama (Adaptif + Grup Tertentu / Adaptif + Grup (#N) berwarna) dan perbaiki dropdown grup agar melebar penuh sejajar dengan barisnya."
      ]
    ],
    [
      "1.1.209",
      [
        "Pemilih grup Target Kombo Ringkas kini berupa tombol chevron langsung di baris Adaptif + Satu Grup dengan daftar grup berwarna, preview berangkat ikut menampilkan kombo ringkas secara langsung, dan kartu preview diberi latar solid."
      ]
    ],
    [
      "1.1.208",
      [
        "Hapus baris Jalur Kombo dari Info Kartu Solve (tersisa Baca Situasi & Trap Untukku) dan pindahkan Target Kombo Ringkas ke menu Strategi dengan pilihan Mati, Adaptif Aja, atau Adaptif + Satu Grup."
      ]
    ],
    [
      "1.1.207",
      [
        "Kembalikan gradien bawah (#scanHudBackdrop) agar tetap tampil saat HUD aktif walau posisi sudah dipindah, dan perbaiki garis batas bawah Edit Default 5-X dengan melebarkan tombol Kembalikan ke Default penuh."
      ]
    ],
    [
      "1.1.206",
      [
        "Akordion tinjau match baru & inbox kini bernama \"Perlu Dicek\" (dan \"Urutan Scan\" untuk match tersimpan), geser kotak HUD dibuat mulus tanpa tooltip/reset, serta posisi HUD ikut tersinkron ke akun tiap kali login."
      ]
    ],
    [
      "1.1.205",
      [
        "Perbaiki pembedaan G vs C di Always-On (Bridge v43: polaritas terbalik + padding 4px + cek palang G), HUD kini bisa dipindah dengan tekan-tahan, dan HUD hanya tampil saat Always-On OCR aktif (scan manual kembali pakai toast/pil)."
      ]
    ],
    [
      "1.1.204",
      [
        "Hapus jeda blokir 2 detik Always-On setelah scan manual (\\) agar awalan baru dari giliran berikutnya langsung masuk ke kolom pencarian dan HUD tanpa pernah terlewat."
      ]
    ],
    [
      "1.1.203",
      [
        "Hentikan always_on_state menimpa label giliran baris awalan yang sudah aktif di HUD sehingga giliran tidak lagi bolak-balik saat pergantian ronde."
      ]
    ],
    [
      "1.1.202",
      [
        "Hilangkan jeda perubahan giliran di HUD: awalan baru langsung tampil sebagai giliran berikutnya secara instan, lalu dikoreksi otomatis jika Bridge mengirim state giliran terbaru yang berbeda."
      ]
    ],
    [
      "1.1.201",
      [
        "Perbaiki giliran HUD yang terbalik setelah self-loop (mis. cc -> ccc -> ccp -> cp): bedakan giliran berdasarkan akhiran & pemain pada aoHasTurnWord/scanHudWord serta sinkronkan pemilik giliran aktif di HUD saat always_on_state berubah."
      ]
    ],
    [
      "1.1.200",
      [
        "Perbaiki HUD agar tidak menggabungkan dua kata hasil eliminasi ke satu baris (mis. \"a, b\"), bersihkan bukti eliminasi saat Always-On mengonfirmasi kata agar tidak salah eliminasi, dan cegah baris kata ganda di HUD."
      ]
    ],
    [
      "1.1.199",
      [
        "Perbaiki awalan Always-On terpindai ganda di HUD (dedup kirim awalan antara pemantau cepat & capture loop, hapus sinyal scanning duplikat, dan cegah baris ganda di HUD)."
      ]
    ],
    [
      "1.1.198",
      [
        "Rescan manual tidak lagi membalik giliran dan langsung menimpa awalan salah baca Always-On (Bridge v41). Deteksi bubble lawan diperbaiki agar tidak terkunci pada elemen UI statis dan kata lawan lebih konsisten muncul di HUD."
      ]
    ],
    [
      "1.1.197",
      [
        "Header Aksi di Inbox Kata & Match rata tengah, warna ikon aksi (+/simpan hijau, × merah) diperbaiki, dan paginasi +tampilkan ditambahkan ke semua daftar besar (Inbox Kata/Match/Trap/Solve, Simpan Match, Arsip, Urutan Scan, Catatan)."
      ]
    ],
    [
      "1.1.196",
      [
        "Tab Match di Inbox kini mendukung pilihan massal (Simpan / Keluarkan), aksi ikon Simpan & Keluarkan per baris, dan klik kolom Match langsung membuka tinjauan match."
      ]
    ],
    [
      "1.1.195",
      [
        "Perbaikan jarak & alignment vertikal ikon awalan belum dicek, placeholder foto bubble di popup Perbaiki Kata, dan dropdown rekomendasi kata hanya muncul saat kolom input diklik."
      ]
    ],
    [
      "1.1.194",
      [
        "Inbox Kata kini punya pilihan massal (Salin ke Bot, Tambah, Hapus), aksi ikon berwarna tanpa kolom Unchecked, dan klik kata buka info kata. Akordion & tabel Urutan Scan di Simpan Match diselaraskan dengan Detail Match."
      ]
    ],
    [
      "1.1.193",
      [
        "Menyelaraskan tampilan Urutan Scan, ikon awalan belum dicek (help_outline), filter Perlu Dicek, dan popup Perbaiki Kata di seluruh halaman: Simpan Match, Inbox, dan Arsip (Detail Match)."
      ]
    ],
    [
      "1.1.192",
      [
        "Tab Sekarang di Match dihapus, akordion Simpan Match kini menampilkan Urutan Scan lengkap dengan filter Perlu Dicek (tanpa baris pudar), dan klik … membuka popup Perbaiki Kata lengkap dengan rekomendasi kata otomatis."
      ]
    ],
    [
      "1.1.191",
      [
        "Filter bubble pastel persegi di vision.py dibuat agnostik warna border (pakai ketegasan bentuk persegi >= 84%, bukan syarat border gelap) agar skin seperti Peony/Peach/Sakura tetap terbaca."
      ]
    ],
    [
      "1.1.190",
      [
        "Perlu Dicek diselaraskan jadi tabel Urutan Scan dengan ↑ Unchecked & ikon trap belum dicek, popup Perbaiki Kata diperbesar fotonya & tombol rapat ke tepi, serta filter wajah avatar agar tidak ikut terfoto."
      ]
    ],
    [
      "1.1.189",
      [
        "Teks 'Memindai…' kini rata kiri tanpa indentasi, tidak bold, abu-abu lebih cerah dari 'Menunggu…', serta tambahan konfirmasi kata unik (awalan+akhiran) saat lawan mengetik sangat cepat."
      ]
    ],
    [
      "1.1.188",
      [
        "Target Kombo Ringkas kembali khusus trap Adaptif (formula lama), urutan baris kotak status kini menyisipkan kata giliran sebelumnya di atas baris aktif agar giliran selalu bergantian rapi, plus border gradien memudar ke atas."
      ]
    ],
    [
      "1.1.187",
      [
        "Baris kotak status dibuat lebih bersih tanpa garis pemisah vertikal: awalan/kata rata kiri dan label Aku/Lawan rata kanan."
      ]
    ],
    [
      "1.1.186",
      [
        "Angka Solve besar diringkas (13K/13K) tanpa terpotong 'Sol...', kotak status disembunyikan saat popup terbuka, pilihan tunggal pakai bulatan hijau, dan opsi Target Kombo Ringkas gaya lama ditambahkan di Mode Adaptif."
      ]
    ],
    [
      "1.1.185",
      [
        "Kotak status pakai border abu-abu terang, gradien bawah layar dikembalikan penuh, posisi toast & kotak dinaikkan, serta giliran bergantian otomatis dengan baris 'Menunggu…' begitu kata selesai."
      ]
    ],
    [
      "1.1.184",
      [
        "Kata & awalan lawan kini berwarna merah, kotak status dinaikkan di atas posisi asli toast dengan bayangan lebih lembut, perbaikan giliran pertama yang sempat salah jadi Lawan dari lobi, serta perbaikan OCR stiker huruf pertama."
      ]
    ],
    [
      "1.1.183",
      [
        "Kotak status kini jadi feed naik maks 3 baris (Aku hijau, Lawan merah, makin ke atas makin redup, awalan lebih tebal), gradien bawah layar lembut, toast biasa selalu di bawah kotak, plus OCR awalan huruf besar agar geh tidak terbaca ceh."
      ]
    ],
    [
      "1.1.182",
      [
        "Perbaikan auto-scan untuk awalan panjang 5-7 huruf (seperti anton/angsi/sokko): melonggarkan batas rasio lebar & tepi kotak Starts with serta mendukung awalan hingga 7 huruf."
      ]
    ],
    [
      "1.1.181",
      [
        "Pindahkan kolom Giliran (lebar tetap) ke baris bawah kotak status (Giliran | awalan), tambah bayangan gelap & naikkan posisi, perbaiki warna/ikon kata terpakai, serta perbaiki konfirmasi giliran lokal saat lawan terlewat."
      ]
    ],
    [
      "1.1.180",
      [
        "Kotak status 2 baris permanen di posisi toast (kata terpakai abu-abu di atas, status memindai kuning / awalan hijau di bawah) serta anti-eliminasi ganda manual vs Always-On."
      ]
    ],
    [
      "1.1.179",
      [
        "Perbaikan tata letak pesan error sumber online (.source-error) agar penuh satu lebar dan rata tengah dengan padding rapi, serta menghilangkan pil 'Memindai awalan…' yang sempat nyangkut saat awalan tidak berubah."
      ]
    ],
    [
      "1.1.178",
      [
        "Pemantau awalan cepat terpisah (~40 fps) agar auto-scan & sugesti kata muncul instan, kotak kata terakhir di header diganti toast 'Dipakai: ...', dan kotak giliran kini berlebar tetap agar tidak bergeser."
      ]
    ],
    [
      "1.1.177",
      [
        "Perbaikan kritis Always-On OCR: jalur PyTorch cepat diperbaiki (~25x lebih cepat dari ~600ms ke ~20ms), bug detektor bubble lawan di strip jendela diperbaiki agar giliran lawan & kata selalu tercatat, plus indikator Memindai saat auto-scan."
      ]
    ],
    [
      "1.1.176",
      [
        "Kotak hasil pencarian (solve & trap) kini berlatar transparan agar menyatu bersih dengan latar belakang hitam."
      ]
    ],
    [
      "1.1.175",
      [
        "Perbaikan Always-On OCR: auto-scan lebih cepat, sinkronisasi kamus otomatis ke Bridge agar kata tercatat di header/match, deteksi bubble lawan diperluas untuk jendela split-screen, dan pratinjau foto Area 5-X di Pengaturan diperbaiki."
      ]
    ],
    [
      "1.1.174",
      [
        "Warna redup (tier longgar) pada palet grup sedikit diterangkan agar lebih nyaman dibaca di latar gelap namun tetap kalah mencolok dari tier ketat."
      ]
    ],
    [
      "1.1.173",
      [
        "Latar belakang pill Bridge Always-On di header disamakan menjadi gelap (var(--card)) selaras dengan tombol Match dan mode di sebelahnya."
      ]
    ],
    [
      "1.1.172",
      [
        "Saat opsi Hanya di Roblox aktif, hotkey pilih area scan dan area ban kini ikut dibatasi hanya di Roblox/426800 — hanya Command Palette yang tetap bisa dipakai di luar."
      ]
    ],
    [
      "1.1.171",
      [
        "Penyelarasan tepi kiri tombol Command Palette dengan tombol hapus di bawahnya, serta pill Bridge Always-On kini tetap berborder hijau dengan placeholder Giliran & Kata (abu-abu saat kosong, hijau saat sudah terisi)."
      ]
    ],
    [
      "1.1.170",
      [
        "Perbaikan desain header: lebar tombol Command Palette disamakan dengan tombol hapus (40px), tombol sidebar trap & menu dibingkai dalam satu container melengkung, serta pill Bridge Always-On diseragamkan dengan border utuh dan placeholder."
      ]
    ],
    [
      "1.1.169",
      [
        "Integrasi penuh Always-On OCR ke Match: giliran pertama otomatis terisi, pencatatan log & kata luar kamus diperbaiki, serta popup perbaikan kata perlu dicek lengkap dengan 1 foto bubble terakhir di Simpan Match & Detail Match."
      ]
    ],
    [
      "1.1.168",
      [
        "Angka solve/trigger yang sama antara kamus dan bot kini digabung menjadi satu angka putih tebal (terverifikasi); angka tanpa data bot tampil abu-abu redup, sedangkan yang selisih tetap tampil berpasangan."
      ]
    ],
    [
      "1.1.167",
      [
        "Menambahkan Always-On OCR (sekunder) di Bridge dengan indikator giliran & kata terakhir di header, tab Area 5-X, tombol sidebar dan menu tanpa jarak, serta lebar Command Palette sejajar tombol hapus."
      ]
    ],
    [
      "1.1.166",
      [
        "Palet warna grup diperbarui ke pasangan Vivid vs Muted/Dusty serta Electric Mint (3 tingkat)."
      ]
    ],
    [
      "1.1.164",
      [
        "Trapku menampilkan 48 baris pertama. Tombol Tampilkan di bawah daftar menambahkan hingga 120 baris per klik.",
        "Warna Grup menyediakan tiga pilihan dari tua ke muda untuk setiap warna."
      ]
    ],
    [
      "1.1.163",
      [
        "Luar Kamus tampil otomatis. Kandidat unggahan muncul lebih dulu dan hasil internet menyusul. Scan menilai lebih banyak kandidat kamus setelah hasil pertama siap."
      ]
    ],
    [
      "1.1.162",
      [
        "Panel Luar Kamus memenuhi lebar kedua kolom hasil pencarian."
      ]
    ],
    [
      "1.1.161",
      [
        "Nama bot tampil dengan kapitalisasi yang benar. Kandidat luar kamus tetap tertutup jika kamus sudah punya saran."
      ]
    ],
    [
      "1.1.160",
      [
        "Popup dan dropdown tampil langsung dengan latar sekitar 90% opak. Command Palette bebas blur dan kandidat luar kamus muncul tanpa animasi."
      ]
    ],
    [
      "1.1.159",
      [
        "Scan memprioritaskan kandidat grup trap, membatasi pekerjaan latar dan cache kombo, serta meringkas Dihindari. Warna Trap Untukku mengikuti sisa solve."
      ]
    ],
    [
      "1.1.158",
      [
        "Scan dengan banyak hasil langsung menampilkan kandidat awal. Peringkat berikutnya menyusul, dan hasil sumber tambahan masuk bertahap dengan animasi singkat.",
        "Trapku menampilkan 48 baris dulu. Hitungan seluruh tab dan baris berikutnya dimuat bertahap. Validitas Trap hanya mengurutkan tab yang terbuka.",
        "Pengaturan Game, Database Kata, dan Eksplor Kata mengurangi pengukuran tata letak dan penghitungan ulang saat dibuka.",
        "Baris grup dan Adaptif selalu punya garis bawah. Di Eksplor Trap yang sempit, chevron hanya terlihat pada potongan yang belum masuk grup."
      ]
    ],
    [
      "1.1.157",
      [
        "Awalan hasil scan dan daftar solve diperbarui bersama. Kata yang ditandai terpakai langsung disegarkan pada frame berikutnya.",
        "OCR memeriksa alternatif huruf dengan konteks giliran dan membaca ulang perubahan yang meragukan, termasuk awalan ii dan iii.",
        "Bacaan yang dikoreksi dapat menggantikan entri scan yang keliru agar tidak dihitung sebagai giliran baru."
      ]
    ],
    [
      "1.1.156",
      [
        "Bacaan OCR yang meragukan diperiksa lebih teliti. Hasil baca ulang lama diabaikan ketika scan baru dimulai.",
        "Eliminasi tidak terus tertunda akibat scan beruntun. Kandidat harus lebih panjang daripada kedua awalan scan.",
        "Ekspor match baru menyertakan bacaan mentah, alternatif, dan keyakinan OCR."
      ]
    ],
    [
      "1.1.155",
      [
        "Warna Trap Untukku mengikuti peluang, dengan aksen khusus untuk Adaptif dan trap yang habis.",
        "Sparkle Adaptif mengikuti warna sinyal Jalur Kombo. Teks dan sinyal ringkasan lebih jelas.",
        "Jarak kosong di atas kelompok Beberapa Sumber dihilangkan."
      ]
    ],
    [
      "1.1.154",
      [
        "Kartu Reset/Preset mengisi sel berikutnya di bantuan Command Palette."
      ]
    ],
    [
      "1.1.153",
      [
        "Klik Tanpa Pindah Fokus membiarkan tombol dan kontrol jendela tetap bisa diklik.",
        "Klik kolom pencarian mengembalikan fokus ke Roblox. Bridge meneruskan ketikan, Backspace, dan Delete ke kolom selama Roblox menerima fokus."
      ]
    ],
    [
      "1.1.152",
      [
        "Warna nama target Jalur Kombo mengikuti warna sinyalnya."
      ]
    ],
    [
      "1.1.151",
      [
        "Detail Jalur Kombo ada di tooltip. Ukuran sinyal mengikuti Baca Situasi dan pemisah kolom mengikuti warna kartu."
      ]
    ],
    [
      "1.1.150",
      [
        "Jalur Kombo menampilkan maksimal tiga target dengan sinyal kekuatan dan detail langkah. Baris hanya tampil untuk jalur yang layak."
      ]
    ],
    [
      "1.1.149",
      [
        "Scan menilai seluruh kandidat yang cocok secara ringan, lalu mendahulukan kandidat strategis dari setiap grup trap dan kolom kiri untuk analisis mendalam."
      ]
    ],
    [
      "1.1.148",
      [
        "Adaptif menampilkan awalan yang terbaca di match dengan nol solve di kamus sebagai peringatan. Kata yang bisa memicunya masuk ke Dihindari."
      ]
    ],
    [
      "1.1.147",
      [
        "Awalan baru diprioritaskan saat scan beruntun. Eliminasi otomatis menunggu jeda scan, dan hasilnya memakai pembaruan saran yang dibatasi waktu."
      ]
    ],
    [
      "1.1.146",
      [
        "Scan beruntun menampilkan awalan sebelum menilai saran. Saran yang tampil sudah diurutkan, perhitungan kombo dipakai ulang, dan hasil tambahan bisa dimuat bila pencarian besar."
      ]
    ],
    [
      "1.1.145",
      [
        "Saran kamus langsung tampil dengan peringkat lengkap. Pemrosesan kombo menghindari pengurutan yang berulang, dan pencarian web serta unggahan menunggu scan selesai."
      ]
    ],
    [
      "1.1.144",
      [
        "Setelah scan, kandidat kamus mulai tampil bersama awalan. Peringkat lengkap dan Jalur Kombo menyusul setelah tampilan awal siap."
      ]
    ],
    [
      "1.1.143",
      [
        "Hotkey memberi tanda scan sebelum memulai tangkapan layar. Kolom pencarian tampil sebelum kartu rekomendasi diproses.",
        "Log Bridge mencatat waktu persiapan, tangkapan, OCR, dan waktu tampilan di aplikasi Windows."
      ]
    ],
    [
      "1.1.142",
      [
        "Scan awalan memakai hasil OCR sebelumnya jika piksel crop identik dan hasilnya meyakinkan. Prompt berubah tetap dibaca ulang.",
        "Tombol Scan langsung mengirim permintaan ke Bridge dan indikator tidak digambar ulang saat Bridge mulai."
      ]
    ],
    [
      "1.1.141",
      [
        "Indikator scan muncul lebih awal. Bridge mengirim hasil pembacaan awal tanpa menunggu pemeriksaan pergantian giliran.",
        "Untuk awalan berulang, Bridge memeriksa tulisan di layar selama 2,5 detik sebelum mempertimbangkan eliminasi satu kandidat."
      ]
    ],
    [
      "1.1.140",
      [
        "Bacaan awal OCR langsung mengisi kolom pencarian sementara Bridge memeriksa pergantian awalan.",
        "Awalan sama dapat menandai satu kandidat terpakai jika jeda scan dan keyakinan OCR memenuhi syarat.",
        "Kata Baru pada tinjauan match memakai kolom Aksi yang selaras dengan tabel Inbox lainnya."
      ]
    ],
    [
      "1.1.139",
      [
        "Kata Baru pada tinjauan match bisa dimasukkan ke Inbox Kata satu per satu atau sekaligus.",
        "Bridge mengirim hasil scan awalan dan koreksinya sebelum menulis gambar diagnostik, dengan jeda pemeriksaan pergantian awalan yang lebih pendek."
      ]
    ],
    [
      "1.1.138",
      [
        "Pintasan Command Palette muncul sekali dan mengikuti Bridge saat tersambung.",
        "Pintasan Alt+N untuk Putus Rantai Scan dihapus.",
        "Popup Cari Pemain memakai pencarian dan daftar yang selaras dengan tampilan aplikasi."
      ]
    ],
    [
      "1.1.137",
      [
        "Jarak kolom Grup, Trigger, dan Solve di Trapku dibuat lebih seimbang.",
        "Command Palette menerima l untuk Limit dan menampilkan contoh perintah Inbox di web dan desktop."
      ]
    ],
    [
      "1.1.136",
      [
        "Ctrl+F membuka pencarian teks di halaman atau popup aktif, dengan sorotan dan jumlah hasil.",
        "Enter dan Shift+Enter berpindah hasil. Esc menutup pencarian."
      ]
    ],
    [
      "1.1.135",
      [
        "Footer Trapku menempatkan Urungkan, Inbox, Salin ke Bot, Pilih Grup, dan Pindahkan dengan tombol ikon berbentuk persegi.",
        "Kolom angka di Inbox Trap dan Tinjau Match Inbox lebih lega. Lebar kolom Grup dibatasi pada layar lebar.",
        "Filter Jumlah Solve dan Jumlah Huruf menggunakan lebar penuh. Awalan dan Akhiran berganti langsung saat judul mode diklik."
      ]
    ],
    [
      "1.1.134",
      [
        "Tabel Inbox dan Tinjau Match Inbox punya ruang lebih lega untuk angka. Heading, rincian dan footer Trapku diselaraskan.",
        "Eksplor Kata Baru dari Solve bisa beralih antara Awalan dan Akhiran. Filter kelengkapan Trigger tersedia di tampilan trap.",
        "Eksplor Trap mengurangi pekerjaan saat merender daftar dan saat memilih satu baris."
      ]
    ],
    [
      "1.1.133",
      [
        "Aksi Ke Inbox Solve memakai label lebih ringkas dan ada di bagian bawah menu trap."
      ]
    ],
    [
      "1.1.132",
      [
        "Ukuran heading Aksi diseragamkan di seluruh tabel.",
        "Heading Trapku tetap berada di atas baris hasil. Tombol salin di footer tampil dengan ikon dan angka halaman.",
        "Tiga kategori kelengkapan Solve di Trapku kini menampilkan jumlah trap."
      ]
    ],
    [
      "1.1.131",
      [
        "Normal dan Brutal punya pilihan Meja 2, 4, 8, dan Tim. Ranked tetap berdua.",
        "Filter Trap kini tersedia di Eksplor Trap → Trapku. Status kelengkapan solve tersedia di Eksplor Trap, Validitas Trap, dan Inbox Trap.",
        "Trap bisa ditambahkan ke Inbox Solve satu per satu atau sekaligus dari tabel dan tinjauan match.",
        "Pengurutan Solve dan Trigger bisa memakai data Kamus atau Bot. Konektor juga bisa mengubah posisi trap di dalam grup."
      ]
    ],
    [
      "1.1.130",
      [
        "Jalur Kombo diurutkan berdasarkan peluang. Jalur yang tidak muat bisa dibuka lewat +N.",
        "Border dan bayangan penanda bahaya dipulihkan. Preview memakai satu contoh ronde lanjut.",
        "Akordion Solve dan Trap Baru diselaraskan. Angka Trigger mendapat lebih banyak ruang dan data bot kosong tidak ditampilkan.",
        "Hitungan kandidat mendapat padding lebih lega. Judul kelompok berikutnya memiliki garis atas."
      ]
    ],
    [
      "1.1.129",
      [
        "Jalur Kombo memakai ambang sorotan 40%, tooltip dua baris, dan warna putih untuk target tanpa sisa solve.",
        "Preview Info Kartu Solve memperlihatkan semua warna Jalur Kombo dan Trap Untukku.",
        "Nama grup terlihat di layar lebar. Sidebar menampilkan sisa solve Kamus (Bot), dan tabel serta footer dirapikan."
      ]
    ],
    [
      "1.1.128",
      [
        "Dropdown Preset dan Pilih Grup diselaraskan. Tinjau Match Inbox dan Hasil Cek Trap lebih lebar.",
        "Tabel Validitas Trap, aksi pilihan di Eksplor Kata, dan posisi tombol Simpan di Match dirapikan.",
        "Jalur Kombo menampilkan peluang kecil dengan warna redup. Target biasa hijau dan target Adaptif ungu."
      ]
    ],
    [
      "1.1.127",
      [
        "Menu Unduh memulihkan catatan rilis yang terlewat dan mengarsipkan catatan versi saat membuat update.",
        "Kandidat tunggal memenuhi lebar tabel. Info Kartu Solve memakai dropdown overlay, dan Jalur Kombo tetap terlihat saat belum ada jalur."
      ]
    ],
    [
      "1.1.126",
      [
        "Validitas Trap merapikan tanggal, metrik, dan aksi Blacklist. Sinyal tabel memakai ukuran seragam.",
        "Aksi kandidat Eksplor Kata tetap terlihat selama tabel digulir dan menampilkan jumlah pilihan."
      ]
    ],
    [
      "1.1.125",
      [
        "Strategi menggabungkan Urutan dan Info Kartu Solve dalam satu pengaturan.",
        "Solve di Inbox dan Tinjau Match bisa menambahkan pilihan ke preset dan grup. Eksplor Trap menata ulang lebar kolom dan perataan Solve serta Trigger."
      ]
    ],
    [
      "1.1.124",
      [
        "Kartu jawaban dan trap berbagi pengaturan info. Jalur Kombo menampilkan target dari grupmu lebih dulu.",
        "Kandidat kata tampil dalam dua atau tiga kolom. Hasil pencarian bisa digulir di atas sidebar pada layar kecil."
      ]
    ],
    [
      "1.1.123",
      [
        "Pemilih warna grup dibuka di popup tersendiri. Label grup di Target Kombo tampil tanpa tanda kurung."
      ]
    ],
    [
      "1.1.122",
      [
        "Dialog konfirmasi kembali di tengah. Popup nama preset dan grup memakai header dan footer yang seragam.",
        "Grup baru terlihat lewat gulir halus. Label Duplikat Preset dipersingkat."
      ]
    ],
    [
      "1.1.121",
      [
        "Hasil Cek Trap lebih lebar, punya pemilih Preset dan Grup terpisah, serta pemindahan grup langsung dari tabel."
      ]
    ],
    [
      "1.1.120",
      [
        "Cek Kata memisahkan status Kamus dan Bot. Kata invalid yang memang tidak ada di kamus masuk Sesuai Kamus."
      ]
    ],
    [
      "1.1.119",
      [
        "Detail Validitas Trap tetap selebar tabel saat kolom disembunyikan. Baris Unchecked lebih rapat.",
        "Eksplor Kata merapikan urutan angka dan ikon. Dialog Abaikan Kata tampil di tengah dengan tombol yang sesuai."
      ]
    ],
    [
      "1.1.118",
      [
        "Eksplor Trap memberi pilihan preset tujuan, menampilkan nama grup di layar lebar, dan merapikan tombol aksi.",
        "Inbox menampilkan grup di Solve layar kecil dan jumlah Solve di daftar Match. Aksi Kata Baru berada di atas Trap Baru."
      ]
    ],
    [
      "1.1.117",
      [
        "Tabel Trap dan Solve memberi lebih banyak ruang untuk Awalan dan menyembunyikan Grup di layar sempit.",
        "Trap Baru menampilkan status sebagai ikon dan membandingkan angka Kamus dengan Bot. Judul Solve muncul di bawah aksi Trap Baru."
      ]
    ],
    [
      "1.1.116",
      [
        "Memulihkan isi Inbox Trap, Solve, dan Tinjau Match. Lebar Inbox di layar kecil diselaraskan dengan popup lain."
      ]
    ],
    [
      "1.1.115",
      [
        "Inbox Trap dan Solve menampilkan grup saat ruang cukup, dengan pemilih berwarna dan nama grup pada layar lebar. Rasio menampilkan sinyal di kiri angka."
      ]
    ],
    [
      "1.1.114",
      [
        "Pengaturan sempit mengikuti tinggi menu. Target Kombo memilih grup pertama saat belum ada pilihan grup.",
        "Tabel Trap dan Solve Inbox lebih rapi. Aksi akordion Tinjau Match tetap terlihat di atas Simpan."
      ]
    ],
    [
      "1.1.113",
      [
        "Menu Unduh mengurutkan catatan dari versi terbaru ke terlama dan menampilkan versi pada tombol Pasang Userscript."
      ]
    ],
    [
      "1.1.112",
      [
        "Tinjau Hasil Discord menghitung aksi berdasarkan isi kamus dan mendukung pindah grup per baris.",
        "Cek Kata dan Cek Trap merapikan tabel, aksi, serta tampilan di layar sempit."
      ]
    ],
    [
      "1.1.111",
      [
        "Popup update memakai baris tabel dan konfirmasi Update Berhasil tampil sendiri.",
        "Tinjau Hasil Discord, Cek Kata, dan Cek Trap merapikan tabel, pilihan, serta aksi per baris."
      ]
    ],
    [
      "1.1.110",
      [
        "Tinjau Hasil Discord, Cek Kata, dan Cek Trap memakai tab status dan tabel yang bisa diurutkan. Aksi mengikuti pilihan, dengan pemilih Preset dan Grup untuk trap."
      ]
    ],
    [
      "1.1.109",
      [
        "Yang Baru menampilkan pembaruan Discord Userscript beserta tombol pemasangan manual lewat Tampermonkey."
      ]
    ],
    [
      "1.1.108",
      [
        "Eksplor Akhiran tampil lebih cepat. Tabel Trap dan Solve membandingkan angka Kamus dan Bot. Panel Sinkron Discord menampilkan ringkasan kata dan status trap sejajar."
      ]
    ],
    [
      "1.1.107",
      [
        "Pilih grup prioritas combo per preset. Arsip Match lebih rapat, Eksplor Trap menampilkan nomor grup, dan sinyal Prediksi mengikuti persentasenya."
      ]
    ],
    [
      "1.1.105",
      [
        "Solve dan Trap punya sort di header, menu aksi per baris, dan tombol keluarkan dari Inbox. Pengaturan layar kecil lebih tinggi. Bridge menyimpan pratinjau terbaru dan potongan scan."
      ]
    ],
    [
      "1.1.104",
      [
        "Eksplor Kata memakai panel sama lebar, ikon sejajar, dan aksi massal dari centang. Kolom tanggal Kata Diabaikan dirapikan dan tabel dapat tampil dalam dua kolom."
      ]
    ],
    [
      "1.1.103",
      [
        "Inbox lebih lebar, status Kamus dan Bot tampil sebagai ikon di layar kecil, dan sinyal mengikuti perataan kolom. Tombol Salin ke Bot tetap satu baris. Kolom Kata Ditemukan tetap sejajar pada layar sempit."
      ]
    ],
    [
      "1.1.102",
      [
        "Kata Diabaikan memakai tanggal default kamus. Aksi Inbox tetap terlihat pada layar sempit, dan hover serta pengelompokan sumber Eksplor Kata diselaraskan."
      ]
    ],
    [
      "1.1.101",
      [
        "Kotak centang dan aksi, tabel Eksplor Kata, riwayat match, dan kontrol bawah diselaraskan. Kata Diabaikan bisa disalin ke bot dalam batch."
      ]
    ],
    [
      "1.1.100",
      [
        "Database Kata menampilkan seluruh hasil secara bertahap. Garis detail Database Kata dan Validitas Trap dirapikan, dan kolom Rasio di Eksplor Trap sejajar dengan Solve serta Trigger pada layar lebar."
      ]
    ],
    [
      "1.1.99",
      [
        "Tinjau Match kembali ke Inbox saat ditutup. Eksplor Kata memakai satu baris ringkas dan tabel rekomendasi dengan Tambah atau Abaikan terpilih."
      ]
    ],
    [
      "1.1.98",
      [
        "Kata Diabaikan memakai tabel dengan tanggal dan aksi Pulihkan. Heading Pengaturan dan detail trap dirapikan. Jumlah Pemain memakai tombol 2 sampai 8, dan tiga kontrol grup rata lebar."
      ]
    ],
    [
      "1.1.97",
      [
        "Inbox Trap menampilkan trap bertahap dan menyesuaikan kolom dengan lebar panel. Tiga kontrol grup sama lebar. Bridge menyimpan pratinjau area Awalan dan Ban serta menyelaraskan gambar dengan tombol."
      ]
    ],
    [
      "1.1.96",
      [
        "Tombol Delete berbentuk persegi. Tombol Reset mengisi sisa ruang agar Delete sejajar dengan Command Palette."
      ]
    ],
    [
      "1.1.95",
      [
        "Tombol hapus otomatis tampil sebagai ikon. Tombol hapus otomatis dan Reset sama lebar dan sejajar dengan Command Palette."
      ]
    ],
    [
      "1.1.94",
      [
        "Form match mendukung 2, 4, atau 8 pemain dan saran Bot per tingkat. Tampilan Eksplor Kata, Eksplor Trap, filter match, Bridge, dan Pengaturan dirapikan."
      ]
    ],
    [
      "1.1.93",
      [
        "Inbox Trap punya aksi Valid, Blacklist, Keluarkan, dan pilih grup per baris. Match yang masuk Inbox juga mengantrekan kata, trap, dan solve ke tab masing-masing. Tinjau Match menampilkan Solve Bot dan memakai chevron serta kontrol grup yang seragam."
      ]
    ],
    [
      "1.1.92",
      [
        "Tombol Auto menggantikan label Instant. Inbox Trap lebih lebar dan mendukung filter serta urutan Status di Kamus dan Status di Bot. Kolom Rasio tersembunyi di layar kecil."
      ]
    ],
    [
      "1.1.91",
      [
        "Command Palette tampil sebagai ikon dan sejajar dengan tepi kiri Instant. Undo Trap muncul saat ada posisi yang bisa dikembalikan. Aksi pengaturan grup dipisahkan garis."
      ]
    ],
    [
      "1.1.90",
      [
        "Eksplor Kata memiliki ringkasan dua baris, salin batch langsung, dan bilah cari tanpa celah.",
        "Hasil sumber tampil sebagai tabel dengan heading kategori sticky."
      ]
    ],
    [
      "1.1.89",
      [
        "Tombol Instant sejajar dengan Pallette dan pencarian Arsip Match memenuhi lebar.",
        "Sumber tampil sebagai teks ringkas dan kartu trap menamai awalan yang bisa kena.",
        "Penambahan manual ke Adaptif dapat melewati syarat otomatis."
      ]
    ],
    [
      "1.1.88",
      [
        "Grafik peluang menyatu dengan tabel dan angka ronde rata kanan.",
        "Nama grup responsif dan menu dropdown memakai divider.",
        "Dialog konfirmasi serta edit memakai tampilan 426800."
      ]
    ],
    [
      "1.1.87",
      [
        "Kolom centang Penyaring Game diselaraskan.",
        "Urutan sumber memakai drag-and-drop tanpa panah.",
        "Panel Pengaturan dan teks batas awalan dirapikan."
      ]
    ],
    [
      "1.1.86",
      [
        "Filter Inbox tampil sebagai overlay. Aksi pilihan tetap di footer.",
        "Command Palette menerima akhiran inbox.",
        "Catatan, Match Inbox, dan tampilan grup Eksplor Trap dirapikan."
      ]
    ],
    [
      "1.1.85",
      [
        "Inbox Solve mengikuti tabel, filter, dan footer Inbox Trap. Popup menggunakan tata letak responsif Eksplor Kata."
      ]
    ],
    [
      "1.1.84",
      [
        "Inbox Solve menyalin sk trap dan membuka Eksplor Kata Baru untuk awalan yang dipilih."
      ]
    ],
    [
      "1.1.83",
      [
        "Inbox Solve memiliki pilihan massal, Salin ke Bot, filter 1–2 solve, dan penanda perbedaan Kamus dan Bot."
      ]
    ],
    [
      "1.1.82",
      [
        "Inbox memiliki tab Solve. Pilih awalan di dialog reset dan simpan langsung ke Inbox."
      ]
    ],
    [
      "1.1.81",
      [
        "OCR menjaga huruf di tepi kotak agar awalan seperti IA tidak terbaca hanya sebagai I."
      ]
    ],
    [
      "1.1.80",
      [
        "Label Kamus dan Bot tampil di Adaptif.",
        "Inbox, Sumber Kata, userscript Discord, pintasan hapus, dan pratinjau kartu diperbarui."
      ]
    ],
    [
      "1.1.79",
      [
        "OCR mencoba memperlebar area saat huruf terpotong dan menolak koreksi dari potongan gambar yang tidak utuh."
      ]
    ],
    [
      "1.1.78",
      [
        "Awalan baru setelah lawan gagal jawab tidak lagi mengurangi sisa solve trap sebelumnya."
      ]
    ],
    [
      "1.1.77",
      [
        "OCR tetap membaca awalan saat latar game bersalju.",
        "Tempel hasil bot langsung di Command Palette.",
        "Tampilan Bridge dan Pengaturan dirapikan."
      ]
    ],
    [
      "1.1.76",
      [
        "Tombol Kelola Izin Konektor tampil utuh di heading Chatbot. Label tombol salin diubah menjadi Salin ID."
      ]
    ],
    [
      "1.1.75",
      [
        "URL dan Client ID Chatbot tampil dalam satu tabel. Tombol Kelola izin konektor ada di heading Chatbot."
      ]
    ],
    [
      "1.1.74",
      [
        "Tab Chatbot selebar panel pengaturan dan Antrean Konektor pindah ke tab Antrean. Izin konektor dikelompokkan per platform dengan centang setinggi baris."
      ]
    ],
    [
      "1.1.73",
      [
        "Pengaturan Chatbot punya tab Claude dan ChatGPT dengan petunjuk pemasangan masing-masing."
      ]
    ],
    [
      "1.1.72",
      [
        "Pengaturan Chatbot menampilkan URL konektor dan Client ID publik yang bisa disalin."
      ]
    ],
    [
      "1.1.71",
      [
        "Antrean Konektor tersedia di menu Lainnya untuk perintah yang perlu dijalankan di aplikasi. Konektor juga bisa mengedit kamus, ban, dan status Trap serta menganalisis strategi."
      ]
    ],
    [
      "1.1.70",
      [
        "Tinjau Hasil Discord memakai filter status, panjang Trap, serta rentang solve dan trigger. Hasil dibagi per halaman dan dropdown grup tampil di atas dialog.",
        "Di Brutal, Trap dengan 0 solve tetap menampilkan trigger sampai kesempatan terakhir terpakai."
      ]
    ],
    [
      "1.1.69",
      [
        "Tinjau Hasil Discord memakai filter status, panjang trap, serta rentang solve dan trigger. Hasil dibagi per halaman dan dropdown grup tampil di atas dialog."
      ]
    ],
    [
      "1.1.68",
      [
        "Adaptif memakai awalan yang tercatat dari scan atau ditambahkan manual. Potongan dari akhir kata terpakai tidak ditambahkan otomatis."
      ]
    ],
    [
      "1.1.67",
      [
        "Adaptif menyaring awalan tanpa solve sejak awal, awalan yang dinyatakan tidak bisa spawn, dan awalan di Blacklist."
      ]
    ],
    [
      "1.1.66",
      [
        "Adaptif memakai sisa solve terendah dari kamus dan bot untuk menentukan apakah Trap memenuhi ambang."
      ]
    ],
    [
      "1.1.65",
      [
        "Adaptif hanya menampilkan Trap yang memenuhi batas sisa solve. Perbandingan solve bot dan kamus mengikuti aturan yang sama."
      ]
    ],
    [
      "1.1.64",
      [
        "Seret file .426800patch ke aplikasi Windows untuk memverifikasi dan menyiapkan pembaruan."
      ]
    ],
    [
      "1.1.63",
      [
        "Unduh Update menampilkan pilihan Update Lewat Aplikasi dan Unduh Manual.",
        "Buka file .426800patch langsung dari Windows untuk menyiapkan update tanpa membuka situs."
      ]
    ],
    [
      "1.1.62",
      [
        "Pasang Userscript membuka tautan instalasi Tampermonkey di browser."
      ]
    ],
    [
      "1.1.61",
      [
        "Kirim ke Web dan Ctrl+V dari Discord langsung membuka popup Tinjau Hasil Discord.",
        "Masukkan ke Inbox tersedia sebagai aksi pilihan di popup tinjauan."
      ]
    ],
    [
      "1.1.60",
      [
        "Filter Trap kembali bisa memindahkan pilihan ke grup yang sudah ada.",
        "Inbox menampilkan kata, match, dan trap dengan tata letak konsisten. Hasil Discord bisa ditempel dari userscript.",
        "Pencarian Wikimedia memakai cache dan menampilkan detail sumber yang gagal sebagai teks kecil."
      ]
    ],
    [
      "1.1.59",
      [
        "Adaptif mengurutkan trap dari solve yang tersisa di kamus dan tetap menampilkan angka dari bot.",
        "Grup baru langsung terlihat. Pemindahan trap, nama grup, dan tombol kembalikan posisi dirapikan.",
        "Match mempertahankan Urutan Scan. Filter, pemilih grup, dan heading sortir dirapikan.",
        "Pencarian Wikimedia memberi jeda saat menerima HTTP 429."
      ]
    ],
    [
      "1.1.58",
      [
        "Unduh menawarkan patch manual dan update lewat aplikasi. Konfirmasi berhasil tampil setelah versi baru aktif.",
        "Tutup match memakai konfirmasi 426800. Hasil tambah kata membungkus teks panjang.",
        "Sumber Kata Pribadi dan Sumber Online bisa diurutkan.",
        "Ketikan di kolom terpilih tidak kedaluwarsa. Bridge mengenali kursor di atas 426800 saat scan tanpa pindah fokus."
      ]
    ],
    [
      "1.1.57",
      [
        "Detail Match dan bagian tinjauan memakai akordeon yang hanya membuka satu bagian.",
        "Kata Baru dan Inventory Solve memakai sel centang penuh. Filter Trap dan pemilih tujuan grup ditata ulang."
      ]
    ],
    [
      "1.1.56",
      [
        "Backspace dan Delete langsung menghapus teks di kolom yang dipilih.",
        "Pintasan scan tombol tunggal tetap berjalan saat kolom dipilih. Bridge memberi pesan saat jendela atau area OCR tidak cocok."
      ]
    ],
    [
      "1.1.55",
      [
        "Kolom yang dipilih menerima ketikan saat Klik Tanpa Pindah Fokus aktif.",
        "Bridge memeriksa jendela aktif untuk baca ulang OCR juga."
      ]
    ],
    [
      "1.1.54",
      [
        "Eliminasi kata terpakai tetap memproses setiap pasangan scan OCR yang masuk berdekatan."
      ]
    ],
    [
      "1.1.53",
      [
        "Jarak label dan angka menyesuaikan lebar kartu jawaban agar tetap satu baris.",
        "Command Palette tetap menangkap ketikan saat pintasan Bridge dijeda."
      ]
    ],
    [
      "1.1.52",
      [
        "Simpan dan Ubah Match memakai header serta footer penuh dengan isi yang bisa digulir.",
        "Trap Baru menata ulang pilihan grup, kontrol urutan, tabel, dan baris aksi.",
        "Heading Kamu dan Lawan di Ban Awalan lebih ringkas.",
        "Progres installer tampil di atas popup. Tooltip Bridge menunjukkan versi aplikasi. Bantuan Command Palette memakai baris Lainnya selebar panel."
      ]
    ],
    [
      "1.1.51",
      [
        "Progres unduhan installer tampil di atas popup dan mengikuti data yang diterima.",
        "Tooltip Bridge menunjukkan versi Bridge dan aplikasi.",
        "Tombol bantuan di Command Palette Bridge memenuhi tinggi baris dan Lainnya memenuhi lebarnya."
      ]
    ],
    [
      "1.1.50",
      [
        "Pratinjau dan dropdown Pengaturan sejajar.",
        "Unduhan installer kembali mencoba sumber cadangan bila sumber pertama gagal.",
        "Bridge mengenali overlay miliknya saat pembatasan scan aktif."
      ]
    ],
    [
      "1.1.49",
      [
        "Kotak Pilih Semua kini sejajar dengan kotak kata di bawahnya.",
        "Baris Installer Windows dan tombol Unggah membuka pemilih berkas."
      ]
    ],
    [
      "1.1.48",
      [
        "Pratinjau kartu tetap terlihat saat menggulir dan punya ruang sendiri di akhir Pengaturan.",
        "Ikon plus pada pratinjau Trap Baru berwarna hijau."
      ]
    ],
    [
      "1.1.47",
      [
        "Lebar chevron, centang, dan tombol Keluar di Pengaturan layar sempit diselaraskan.",
        "Kotak Pilih Semua di Database Kata menempel ke tepi kiri baris."
      ]
    ],
    [
      "1.1.46",
      [
        "Kotak Pilih Semua di Database Kata menempel ke tepi kiri baris."
      ]
    ],
    [
      "1.1.45",
      [
        "Kartu jawaban menampilkan awalan target trap dan sinyal kekuatannya.",
        "Ikon Trap Baru berwarna hijau. Fokus pencarian dan jarak teks di Pengaturan dirapikan.",
        "Menu preset punya pintasan Trap Baru. Ringkasan cek bot memakai ukuran teks yang konsisten."
      ]
    ],
    [
      "1.1.44",
      [
        "Bantuan Command Palette mencantumkan perintah tambahan dan contoh.",
        "Bridge memeriksa jendela aktif untuk scan awalan dan ban, termasuk saat Command Palette terbuka."
      ]
    ],
    [
      "1.1.43",
      [
        "Preset baru, duplikat, ganti nama, dan hapus memakai popup aplikasi. Sidebar menggulir ke grup yang baru dibuat.",
        "Eksplor Trap dan Validitas Trap bisa menyalin trap pilihan ke bot dalam batch lima.",
        "Reset Sementara menampilkan kembali kandidat yang diabaikan. Hasil bot dan info kata memakai tampilan yang lebih konsisten.",
        "Pengaturan, Database Kata, sumber kata dan detail match mendapat perapian tabel serta kontrol."
      ]
    ],
    [
      "1.1.42",
      [
        "Arsip mempertahankan pencarian dan filter saat daftar digulir. Profil lawan merapikan tab statistik, rekomendasi ban, dan riwayat.",
        "Unduh menampilkan riwayat versi aplikasi dan userscript.",
        "Footer simpan match, Pengaturan layar kecil, serta jarak teks dan kontrol diselaraskan."
      ]
    ],
    [
      "1.1.41",
      [
        "Pilihan grup di Filter Trap mengikuti tampilan ringkas Eksplor Trap.",
        "Tombol kategori hasil Cek Trap mengubah centangan kategorinya tanpa menghapus pilihan kategori lain."
      ]
    ],
    [
      "1.1.40",
      [
        "Pengaturan memakai pencarian di footer, satu judul per bagian di layar kecil, dan scrollbar di atas konten.",
        "Sumber Kata, Bridge, impor dan ekspor, serta popup tambah kata dan trap mengikuti tata letak panel lain.",
        "Cek Trap dapat menyimpan hasil Valid ke Valid dan hasil Invalid ke Blacklist dalam satu langkah.",
        "Filter Trap, riwayat match, panel Ban, dan kartu pratinjau disesuaikan untuk layar kecil."
      ]
    ],
    [
      "1.1.39",
      [
        "Memperbaiki startup yang berhenti di Memuat kata. Kamus, pencarian, dan grup Trap bisa dibuka kembali."
      ]
    ],
    [
      "1.1.38",
      [
        "Popup update lebih lebar dan tingginya mengikuti panjang catatan."
      ]
    ],
    [
      "1.1.37",
      [
        "Setting memakai pencarian selebar panel. Pratinjau Game menutupi konten dengan gradien tanpa mengubah area gulir.",
        "Eksplor Trap memakai pencarian lintas tab, sinyal horizontal, dan kolom yang menyesuaikan lebar panel.",
        "Arsip, profil pemain, Inbox, dan Catatan memakai kontrol yang lebih rapat dan menampilkan jumlah pilihan.",
        "Ban Awalan memakai tabel per sisi dan bar pilihan Eksperimen di luar area gulir."
      ]
    ],
    [
      "1.1.36",
      [
        "Daftar Database Kata mengisi ruang yang tersedia dan memakai centang yang lebih ringkas.",
        "Tab dan tombol Unduh memenuhi lebar popup. Detail Eksplor Kata memakai dua kolom sama lebar di desktop.",
        "Validitas Trap menyembunyikan kolom berprioritas rendah saat ruang terbatas."
      ]
    ],
    [
      "1.1.35",
      [
        "Toolbar Trap kini selebar panel dengan Preset, Cari, Tambah Grup, dan menu Trap.",
        "Popup update dipersempit dan memakai satu tombol aksi di bawah.",
        "Aksi simpan urutan Trap menempel di bawah daftar, di luar area gulir."
      ]
    ],
    [
      "1.1.34",
      [
        "Ban tampil sebagai tabel selebar sidebar. Pemilih dan menu Preset pindah ke baris tombol trap."
      ]
    ],
    [
      "1.1.33",
      [
        "Lainnya lebih ringkas, header Match sejajar, dan tab Inbox serta Ban menempel ke header.",
        "Match, Eksplor Trap, dan Validitas Trap menampilkan aksi pilihan di footer terpisah dari area scroll.",
        "Catatan memakai filter overlay dan kolom aksi rata kanan. Header utama memakai satu tombol Pallette."
      ]
    ],
    [
      "1.1.32",
      [
        "Validitas Trap memakai satu pencarian untuk semua tab, kontrol tambah menyatu, dan aksi massal setinggi baris."
      ]
    ],
    [
      "1.1.31",
      [
        "Baca Situasi tampil sebagai tabel tiga kolom dengan intensitas sesuai sisa solve dan peluang.",
        "Bridge, Game, Pintasan Keyboard, dan popup Eksplor Trap mengikuti pola header dan baris Setting.",
        "Eksplor Kata mengelola unggahan pribadi. Publikasi sumber bersama dilakukan dari Admin → Berkas."
      ]
    ],
    [
      "1.1.30",
      [
        "Bridge mengambil satu gambar layar saat mulai memilih area. Tab Awalan dan Ban menampilkan gambar serta kotak pilihan masing-masing."
      ]
    ],
    [
      "1.1.29",
      [
        "Merapikan Setting, pratinjau kartu, dan tabel Eksplor Kata. Tambah reset sementara tanda dicek.",
        "Catatan punya pilihan massal dan menu aksi. Database Kata memakai popup Tambah Kata.",
        "Bridge desktop dapat mengambil pratinjau layar untuk peta Area saat diminta."
      ]
    ],
    [
      "1.1.28",
      [
        "Spawn & Trap memakai tabel rapat. Pintasan Keyboard dikelompokkan dan Setting punya pencarian.",
        "Admin dapat mengunggah userscript dan installer di tab Berkas.",
        "Sumber Eksplor Kata bisa diedit. Admin dapat menerbitkan sumber agar anggota bisa memilih untuk mengunduhnya."
      ]
    ],
    [
      "1.1.27",
      [
        "Menu Game menampilkan pratinjau kartu yang mengikuti pilihan info.",
        "Eksplor Trap membuka popup dengan sinyal bergradasi. Eksplor Kata memakai dua kolom di layar lebar dan pengaturan tersendiri.",
        "Ranked menampilkan sugesti ban dari riwayat lawan hingga ban dipindai."
      ]
    ],
    [
      "1.1.26",
      [
        "Merapikan header, pemisah tabel, dan pilihan Bridge serta Adaptif.",
        "Pilihan info yang dipakai di satu baris dinonaktifkan di baris lainnya."
      ]
    ],
    [
      "1.1.25",
      [
        "Header pembaruan, Match, Profil Pemain, dan tombol Unduh mengikuti ukuran kontrol yang konsisten.",
        "Menu Lainnya dan sidebar Setting memakai baris sampai tepi. Tab aktif ditandai garis bawah.",
        "Strategi dan Bridge memakai sel centang setinggi baris. Contoh info Solve dan Rasio tampil di bagian yang bisa dilipat."
      ]
    ],
    [
      "1.1.24",
      [
        "Tampilan dan urutan Trap dikembalikan ke versi 1.1.22."
      ]
    ],
    [
      "1.1.23",
      [
        "Tombol Tutup dan Simpan di Match kini persegi dan sejajar.",
        "Chevron Unduh di Database Kata rata tengah. Kotak centang Eksplor Trap tetap persegi.",
        "Trap yang sudah habis dipakai tampil setelah semua trap yang masih aktif dalam kartu Adaptif."
      ]
    ],
    [
      "1.1.22",
      [
        "Filter Trap dan header Match memakai garis dan ukuran aksi yang konsisten.",
        "Eksplor Trap menampilkan pilihan grup bernama dalam satu kolom berlebar tetap.",
        "Coinflip Ranked tampil putih redup. Trap yang sudah terpakai tetap berpindah ke bawah."
      ]
    ],
    [
      "1.1.21",
      [
        "Jendela desktop bisa diperkecil sampai 512 px. Popup menyisakan jarak lebih lebar dari tepi jendela.",
        "Match kembali ke home dan tetap ada di Lainnya. Unduh kembali ke header Lainnya.",
        "Pilihan Strategi memakai tabel. Info di kartu jawaban dan kolom trap masing-masing punya dua baris dengan contoh.",
        "Serangan Dari Ban dihapus. Trap Adaptif 0 solve tampil putih dan coinflip Ranked tetap ungu redup.",
        "Bridge memakai kotak centang. Sinyal Prediksi dan Rasio tampil bersama metriknya."
      ]
    ],
    [
      "1.1.20",
      [
        "Header popup memakai pembatas vertikal dan scrollbar lebih tipis. Match serta Unduh pindah ke Lainnya.",
        "Tab Match memenuhi lebar popup. Filter Arsip terbuka sebagai overlay.",
        "Catatan tampil dalam tabel dengan filter lawan dan mode serta urutan tanggal.",
        "Panel trap pindah ke bawah saat jendela sempit. Pencarian akhiran memakai indeks dan menampilkan saran dari dataset.",
        "Tempel hasil bot Discord untuk membuka popup tinjauan secara langsung."
      ]
    ],
    [
      "1.1.19",
      [
        "Match memakai ikon penyimpanan dan tab Arsip.",
        "Adaptasi per ronde selalu aktif. Tab mode di Spawn & Trap juga mengatur bagian Syarat Jadi Trap.",
        "Eliminasi Kata Terpakai dan Peringatan Trap Balik pindah ke Mode Adaptif.",
        "Tabel trap punya kolom Sinyal. Command Palette mendukung afk dan hide.",
        "Info di kartu jawaban bisa ditampilkan dalam dua baris dan dipilih terpisah dari pengurutan."
      ]
    ],
    [
      "1.1.18",
      [
        "Jendela bisa diperkecil sampai lebar 575 px. Tekan F11 untuk masuk atau keluar fullscreen.",
        "Setting kembali ke halaman terpisah. Pengaturan peluang spawn dan syarat trap digabung di Spawn & Trap.",
        "Pengurutan trap ada di menu titik tiga Preset. Lainnya dibagi menjadi Alat dan Kata & Trap.",
        "Prediksi tampil sejak awal. Blacklist dan Valid menampilkan trigger serta tanggal, dan Database Kata menampilkan waktu saat disorot."
      ]
    ],
    [
      "1.1.17",
      [
        "Setting menjadi satu halaman dengan navigasi scroll dan dropdown di jendela sempit.",
        "Urutkan trap menurut rasio, sisa solve, atau jumlah trigger. Ikon sinyal mengikuti pilihan.",
        "Inbox menggabungkan Kata, Match, dan Trap. Menu Match tetap menampilkan antrean match.",
        "Adaptif mengikuti total dari bot dan menampilkan perbedaan dengan kamus lokal.",
        "Bridge mengenali jendela 426800 berdasarkan proses aplikasi."
      ]
    ],
    [
      "1.1.16",
      [
        "Setting menjadi satu halaman dengan navigasi scroll dan dropdown di jendela sempit.",
        "Urutkan trap menurut rasio, sisa solve, atau jumlah trigger. Ikon sinyal mengikuti pilihan.",
        "Inbox menggabungkan Kata, Match, dan Trap. Menu Match tetap menampilkan antrean match.",
        "Adaptif mengikuti total dari bot dan menampilkan perbedaan dengan kamus lokal.",
        "Bridge mengenali jendela 426800 berdasarkan proses aplikasi."
      ]
    ],
    [
      "1.1.15",
      [
        "Popup pembaruan boleh muncul saat Reset netral dan ditunda saat Reset kuning.",
        "Simpan Match, Inbox, dan Inventory Solve terpisah dari perubahan kamus yang masih ditinjau.",
        "Trap Baru punya filter, tujuan grup yang dipilih sendiri, dan salinan bot berisi lima trap.",
        "Adaptif membedakan nol solve, coinflip Ranked, dan trap yang sudah terpakai.",
        "Setting memakai dropdown di jendela sempit. Lebar jendela desktop dibatasi 1.440 piksel.",
        "Setting menggabungkan pengaturan dalam satu popup. Pintasan Strategi dan Bridge langsung membuka bagian yang sesuai.",
        "Mode Klik Tanpa Pindah Fokus mendukung ketikan di kolom yang dipilih.",
        "Teks Pilih aksi Bridge dihapus.",
        "Popup pembaruan dan muat ulang menunggu reset match selesai.",
        "Saat Klik Tanpa Pindah Fokus aktif, jendela 426800 tetap terlihat di atas game.",
        "Pembaruan diunduh dan disiapkan di dalam aplikasi. Versi baru aktif setelah memilih Mulai Ulang.",
        "Bridge ikut diperbarui bersama aplikasi. Panel Admin kini berisi Pengguna dan Kamus."
      ]
    ],
    [
      "1.1.14",
      [
        "Popup pembaruan boleh muncul saat Reset netral dan ditunda saat Reset kuning.",
        "Simpan Match, Inbox, dan Inventory Solve terpisah dari perubahan kamus yang masih ditinjau.",
        "Trap Baru punya filter, tujuan grup yang dipilih sendiri, dan salinan bot berisi lima trap.",
        "Adaptif membedakan nol solve, coinflip Ranked, dan trap yang sudah terpakai.",
        "Setting memakai dropdown di jendela sempit. Lebar jendela desktop dibatasi 1.440 piksel.",
        "Setting menggabungkan pengaturan dalam satu popup. Pintasan Strategi dan Bridge langsung membuka bagian yang sesuai.",
        "Mode Klik Tanpa Pindah Fokus mendukung ketikan di kolom yang dipilih.",
        "Teks Pilih aksi Bridge dihapus.",
        "Popup pembaruan dan muat ulang menunggu reset match selesai.",
        "Saat Klik Tanpa Pindah Fokus aktif, jendela 426800 tetap terlihat di atas game.",
        "Pembaruan diunduh dan disiapkan di dalam aplikasi. Versi baru aktif setelah memilih Mulai Ulang.",
        "Bridge ikut diperbarui bersama aplikasi. Panel Admin kini berisi Pengguna dan Kamus."
      ]
    ],
    [
      "1.1.13",
      [
        "Setting menggabungkan pengaturan dalam satu popup. Pintasan Strategi dan Bridge langsung membuka bagian yang sesuai.",
        "Mode Klik Tanpa Pindah Fokus mendukung ketikan di kolom yang dipilih.",
        "Teks Pilih aksi Bridge dihapus.",
        "Popup pembaruan dan muat ulang menunggu reset match selesai.",
        "Saat Klik Tanpa Pindah Fokus aktif, jendela 426800 tetap terlihat di atas game.",
        "Pembaruan diunduh dan disiapkan di dalam aplikasi. Versi baru aktif setelah memilih Mulai Ulang.",
        "Bridge ikut diperbarui bersama aplikasi. Panel Admin kini berisi Pengguna dan Kamus."
      ]
    ],
    [
      "1.1.12",
      [
        "Mode Klik Tanpa Pindah Fokus mendukung ketikan di kolom yang dipilih.",
        "Teks Pilih aksi Bridge dihapus.",
        "Popup pembaruan dan muat ulang menunggu reset match selesai.",
        "Saat Klik Tanpa Pindah Fokus aktif, jendela 426800 tetap terlihat di atas game.",
        "Pembaruan diunduh dan disiapkan di dalam aplikasi. Versi baru aktif setelah memilih Mulai Ulang.",
        "Bridge ikut diperbarui bersama aplikasi. Panel Admin kini berisi Pengguna dan Kamus."
      ]
    ],
    [
      "1.1.11",
      [
        "Mode Klik Tanpa Pindah Fokus mendukung ketikan di kolom yang dipilih dan tombol minimalkan di bar atas.",
        "Teks Pilih aksi Bridge dihapus.",
        "Popup pembaruan dan muat ulang menunggu reset match selesai.",
        "Saat Klik Tanpa Pindah Fokus aktif, jendela 426800 tetap terlihat di atas game.",
        "Pembaruan diunduh dan disiapkan di dalam aplikasi. Versi baru aktif setelah memilih Mulai Ulang.",
        "Bridge ikut diperbarui bersama aplikasi. Panel Admin kini berisi Pengguna dan Kamus."
      ]
    ],
    [
      "1.1.10",
      [
        "Popup pembaruan dan muat ulang menunggu reset match selesai.",
        "Saat Klik Tanpa Pindah Fokus aktif, jendela 426800 tetap terlihat di atas game.",
        "Pembaruan diunduh dan disiapkan di dalam aplikasi. Versi baru aktif setelah memilih Mulai Ulang.",
        "Bridge ikut diperbarui bersama aplikasi. Panel Admin kini berisi Pengguna dan Kamus."
      ]
    ],
    [
      "1.1.9",
      [
        "Saat Klik Tanpa Pindah Fokus aktif, jendela 426800 tetap terlihat di atas game.",
        "Pembaruan diunduh dan disiapkan di dalam aplikasi. Versi baru aktif setelah memilih Mulai Ulang.",
        "Bridge ikut diperbarui bersama aplikasi. Panel Admin kini berisi Pengguna dan Kamus."
      ]
    ],
    [
      "1.1.8",
      [
        "Pembaruan diunduh dan disiapkan di dalam aplikasi. Versi baru aktif setelah memilih Mulai Ulang.",
        "Bridge ikut diperbarui bersama aplikasi. Panel Admin kini berisi Pengguna dan Kamus."
      ]
    ],
    [
      "1.1.6",
      [
        "Admin bisa membuat dan menyalin tautan pendaftaran dalam satu klik. Undangan yang tidak berlaku menampilkan 403 Access Denied.",
        "Kartu Database Kata mengikuti tinggi kata panjang, termasuk kata yang membutuhkan tiga baris atau lebih.",
        "Popup Unduh menyesuaikan tinggi dengan isi, dan dialog pembaruan memakai tampilan yang sama.",
        "Pembaruan memeriksa runtime Bridge sebelum mengalihkan shortcut ke versi baru.",
        "Tombol Periksa di desktop menampilkan status Bridge bawaan."
      ]
    ],
    [
      "1.1.5",
      [
        "Kartu Database Kata mengikuti tinggi kata panjang, termasuk kata yang membutuhkan tiga baris atau lebih.",
        "Popup Unduh menyesuaikan tinggi dengan isi, dan dialog pembaruan memakai tampilan yang sama.",
        "Pembaruan memeriksa runtime Bridge sebelum mengalihkan shortcut ke versi baru.",
        "Tombol Periksa di desktop menampilkan status Bridge bawaan."
      ]
    ],
    [
      "1.1.4",
      [
        "Popup Unduh menyesuaikan tinggi dengan isi, dan dialog pembaruan memakai tampilan yang sama.",
        "Pembaruan memeriksa runtime Bridge sebelum mengalihkan shortcut ke versi baru.",
        "Tombol Periksa di desktop menampilkan status Bridge bawaan."
      ]
    ],
    [
      "1.1.3",
      [
        "Simpan nama lawan untuk match saat ini dengan p atau player di Command Palette.",
        "Saat reset, nama lawan langsung terisi di dialog Simpan game.",
        "Kata Baru dan Trap Baru dapat ditinjau melalui akordion di dialog yang sama."
      ]
    ],
    [
      "1.1.2",
      [
        "Menu Unduh menampilkan catatan versi aplikasi dan Userscript.",
        "Progres unduhan tetap terlihat saat popup ditutup.",
        "Setelah patch terpasang, Yang Baru menampilkan konfirmasi Update berhasil."
      ]
    ],
    [
      "1.1.1",
      []
    ],
    [
      "1.1.0",
      []
    ],
    [
      "1.0.0",
      []
    ]
  ],
  "us": [
    [
      "2.8.1",
      [
        "Dukung format CEK TRAP Sierra dengan status \"Bisa Muncul\" / \"Tidak Bisa Muncul\" dan \"Jumlah Solve\"."
      ]
    ],
    [
      "2.8.0",
      [
        "Terhubung otomatis ke kamus aplikasi Desktop 426800 lewat Bridge lokal (127.0.0.1:6789) dan disimpan di cache Tampermonkey, sehingga hitungan Sesuai Kamus dan status trap langsung muncul real-time tanpa perlu klik Kirim ke Web."
      ]
    ],
    [
      "2.7.11",
      [
        "Panah kiri dan kanan mengapit tombol Kirim ke Web untuk pesan terbaru dan terlama.",
        "Ringkasan Kata dan Trap kini memakai warna teks netral, jarak baris seragam, dan label Invalid."
      ]
    ],
    [
      "2.7.10",
      [
        "Pratinjau penanda menampilkan tanggal dan waktu di bawah nama pengirim. Tombol Salin untuk Aplikasi diberi aksen hijau."
      ]
    ],
    [
      "2.7.9",
      [
        "Pratinjau penanda Discord menampilkan isi embed bot. Tombol terbaru dan terlama tetap terpisah saat menunjuk pesan yang sama."
      ]
    ],
    [
      "2.7.8",
      [
        "Angka Sinkron Discord dipudarkan. Penanda pesan bisa memakai ID dari isi hasil pencarian saat tautan pesan tidak ditampilkan."
      ]
    ],
    [
      "2.7.7",
      [
        "Ringkasan Kata dan Trap kini memakai warna teks netral, jarak baris seragam, dan label Invalid. Panah pesan terlama berada di kanan Salin untuk Aplikasi."
      ]
    ],
    [
      "2.7.6",
      [
        "Sinkron Discord menyimpan penanda pesan terbaru dan terlama per pencarian. Arahkan kursor ke panah untuk melihat pesan, atau klik untuk mencari halamannya."
      ]
    ]
  ]
};
function renderReleaseNotes(id, notes) {
  const body = $(id);
  body.closest('table').hidden = notes.length === 0;
  body.replaceChildren(...notes.map(note => {
    const row = document.createElement('tr');
    row.insertCell().textContent = note;
    return row;
  }));
}
function releaseHistoryHtml(type, ...updates) {
  const releases = new Map(DOWNLOAD_HISTORY[type]);
  for (const release of updates) {
    if (release?.version && !releases.has(release.version) && Array.isArray(release.notes) && release.notes.length) releases.set(release.version, release.notes);
  }
  const history = [...releases].filter(([, changes]) => changes.length)
    .sort(([a], [b]) => b.localeCompare(a, 'en', {numeric:true}));
  if (!history.length) return '<div class="status release-empty">Belum ada catatan versi.</div>';
  return history.map(([version, changes], index) =>
    '<section class="dlg' + (index === 0 ? ' release-latest' : '') + '"><div class="dlh"><b>v' + esc(version) +
    '</b></div><table class="release-notes"><tbody>' + changes.map(note => '<tr><td>' + esc(note) + '</td></tr>').join('') + '</tbody></table></section>'
  ).join('');
}
function renderDl() {
  $('dlTabs').innerHTML = DL_TABS.map(([key, label]) =>
    '<button class="dbt' + (DLT === key ? ' active' : '') + '" onclick="dlTab(\'' + key + '\')">' + label + '</button>'
  ).join('');
  const b = $('dlBtn');
  $('dlPatch').hidden = DLT !== 'app' || !desktopPatch;
  $('dlPatch').disabled = patchBusy;
  $('dlPatchVersion').textContent = desktopPatch ? 'v' + desktopPatch.version : '';
  if (DLT === 'app') {
    $('dlBody').innerHTML = releaseHistoryHtml('app', desktopRelease, desktopPatch) + '<p class="status" id="desktopDlStatus" role="status"></p>';
    b.textContent = 'Unduh Installer Windows';
    b.style.display = '';
    b.disabled = desktopDlBusy;
  } else {
    $('dlBody').innerHTML = releaseHistoryHtml('us', userscriptRelease);
    b.innerHTML = '<span class="ms" aria-hidden="true">open_in_new</span> <span>Pasang Userscript' +
      (userscriptRelease?.version ? ' <small class="dl-asset-version">v' + esc(userscriptRelease.version) + '</small>' : '') + '</span>';
    b.style.display = '';
    b.disabled = false;
  }
  syncDlProgress();
}
function dlAct() { if (DLT === 'us') usDl(); else if (DLT === 'app') downloadWindows(); }
async function downloadWindows() {
  if (desktopDlBusy) return;
  const setStatus = value => { desktopDlStatus = value; syncDlProgress(); };
  desktopDlBusy = true;
  $('dlBtn').disabled = true;
  setStatus('Menyiapkan unduhan…');
  try {
    let downloaded = false;
    try {
      downloaded = await window.WHFiles?.downloadAsset('installer', setStatus);
    } catch (error) {
      if (!window.desktopDl) throw error;
      setStatus('Mencoba sumber unduhan lain…');
    }
    if (!downloaded) {
      if (!window.desktopDl) throw new Error('Installer belum tersedia. Masuk kembali dan coba lagi.');
      await window.desktopDl(setStatus);
    }
    setStatus('Installer dikirim ke daftar unduhan.');
  } catch (error) {
    setStatus(error.message || 'Unduhan gagal. Coba lagi.');
    toast(desktopDlStatus);
  } finally {
    desktopDlBusy = false;
    syncDlProgress();
    if (DLT === 'app') $('dlBtn').disabled = false;
  }
}
function usDl() {
  window.open('https://426800.vercel.app/discord_cek_kata.user.js', '_blank', 'noopener');
}
let ACC = 'strat';      // satu bagian pengaturan terbuka sekali waktu (akordion)
function accApply() { document.querySelectorAll('#viewModal [data-acc]').forEach(e => e.classList.toggle('open', e.dataset.acc === ACC)); }
function accTog(id) { ACC = ACC === id ? '' : id; accApply(); showCardInfoPreview(ACC); if (ACC) { adsFit(); const e = document.querySelector('#viewModal [data-acc="' + ACC + '"]'); if (e) e.scrollIntoView({ block: 'nearest' }); } }
function viewTab(k) {      // k = 'match' membuka bagian Mode Adaptif
  if (k === 'match') ACC = 'ada'; renderAds(); adsFit();
}
function openView(tab) { renderView(); showSettingPanel('viewModal'); viewTab(tab); showCardInfoPreview(ACC); }
function closeView() { closeSettingsHub(); }
const blSave = () => { recordTrapChanges(); lsSet('wh_bl_v1', [...BL]); if (typeof brSyncDiscordDict === 'function') brSyncDiscordDict(); };
const BL_HIT = Object.assign({}, lsGet('wh_blhit_v1', {}) || {});      // jumlah kemunculan bersih awalan di blacklist; > 3× (ke-4) lepas otomatis ke Valid
const blHitSave = () => lsSet('wh_blhit_v1', BL_HIT);
let BL_HIT_LAST = { v: '', t: 0 };
function blRefresh() { blSave(); renderBl(); search(); refreshDisc(); }
function blAdd(raw) {
  const el = $('blIn'), v = String(raw !== undefined ? raw : el.value).toLowerCase().split(/[\s,;]+/).filter(x => /^[a-z]+$/.test(x));
  if (!v.length) return;
  if (raw === undefined && BLT === 'seen') {                       // di tab Valid: tambahkan ke daftar valid (dan keluarkan dari blacklist bila ada)
    v.forEach(x => { VALIDM.delete(x); VALIDM.add(x); BL.delete(x); delete BL_HIT[x]; CONF[x] = Math.max(CONF[x] || 0, 1); }); el.value = ''; validSave(); confSave(); blHitSave();
    blRefresh(); toast(v.length === 1 ? `“${v[0]}” masuk valid` : `${v.length} trap masuk valid`); return;
  }
  v.forEach(x => { BL.delete(x); BL.add(x); VALIDM.delete(x); delete BL_HIT[x]; }); if (raw === undefined) el.value = ''; validSave(); blHitSave();
  blRefresh(); toast(v.length === 1 ? `“${v[0]}” masuk blacklist` : `${v.length} trap masuk blacklist`);
}
const BLSEL = new Set(); let BL_VIS = [];      // trap yang dicentang, dan daftar trap yang tampil di tabel sekarang
function blSelTog(t, c) { c ? BLSEL.add(t) : BLSEL.delete(t); blBarRender(); const h = document.querySelector('#blList th.sel input'); if (h) h.checked = BL_VIS.length > 0 && BL_VIS.every(x => BLSEL.has(x)); }
function blSelAll(c) { BL_VIS.forEach(t => c ? BLSEL.add(t) : BLSEL.delete(t)); renderBl(); }
function blSelClear() { BLSEL.clear(); renderBl(); }
const blPicked = () => BL_VIS.filter(t => BLSEL.has(t));
function blBulkDel() { const l = blPicked(); l.forEach(t => { BL.delete(t); delete BL_HIT[t]; }); blHitSave(); BLSEL.clear(); blRefresh(); toast(`${l.length} trap dihapus dari blacklist`); }
function blBulkAdd() { const l = blPicked(); l.forEach(t => { BL.delete(t); BL.add(t); VALIDM.delete(t); delete BL_HIT[t]; }); blHitSave(); BLSEL.clear(); validSave(); blRefresh(); toast(`${l.length} trap masuk blacklist`); }
function blBulkOut() { const l = blPicked().filter(t => VALIDM.has(t)); l.forEach(t => VALIDM.delete(t)); BLSEL.clear(); validSave(); blRefresh(); toast(`${l.length} trap dikeluarkan dari valid`); }
function compactActionLabel(icon, label, count = '') {
  const symbol = `<span class="ms" aria-hidden="true">${icon}</span>`;
  const number = count ? `<span class="bl-bulk-count">${count}</span>` : '';
  return `<bot-copy-label><span class="bot-copy-full" aria-hidden="true">${symbol}${label}${number}</span><span class="bot-copy-short" aria-hidden="true">${symbol}${number}</span></bot-copy-label>`;
}
function botCopyContent(count) {
  const icon = '<span class="ms" aria-hidden="true">content_copy</span>';
  return `<bot-copy-label><span class="bot-copy-full" aria-hidden="true">${icon}Salin ke Bot (${count})</span><span class="bot-copy-short" aria-hidden="true">${icon}<span>${count}</span></span></bot-copy-label>`;
}
function setBotCopyLabel(button, count) {
  button.setAttribute('aria-label', 'Salin ke Bot (' + count + ')');
  button.innerHTML = botCopyContent(count);
}
const botCopyResize = new ResizeObserver(entries => {
  for (const {target} of entries) {
    const label = target.closest('bot-copy-label');
    if (label?.isConnected) label.toggleAttribute('compact', label.firstElementChild.offsetWidth > label.clientWidth);
  }
});
customElements.define('bot-copy-label', class extends HTMLElement {
  connectedCallback() {
    botCopyResize.observe(this);
    botCopyResize.observe(this.firstElementChild);
  }
  disconnectedCallback() {
    botCopyResize.unobserve(this);
    botCopyResize.unobserve(this.firstElementChild);
  }
});
const trapClipboardPages = new Map();
function trapClipboardState(scope, list) {
  const key = list.join(',');
  const previous = trapClipboardPages.get(scope);
  return previous?.key === key ? previous : { key, index: 0 };
}
function trapClipboardButton(scope, list) {
  const { index } = trapClipboardState(scope, list);
  const count = kbCopyPageLabel(index, Math.ceil(list.length / 5));
  return `<button type="button" onclick="copySelectedTraps('${scope}')" aria-label="Salin ke Bot (${count})" title="Salin ke Bot (${count})">${botCopyContent(count)}</button>`;
}
async function copySelectedTraps(scope) {
  const list = scope === 'validity' ? blPicked() : scope === 'mine' ? cleanPicked() : [...DISC.sel];
  if (!list.length) return;
  const state = trapClipboardState(scope, list);
  const batch = list.slice(state.index * 5, state.index * 5 + 5);
  try { await navigator.clipboard.writeText('sk trap ' + batch.join(' ')); }
  catch { toast('Gagal menyalin'); return; }
  trapClipboardPages.set(scope, { key: state.key, index: (state.index + 1) % Math.ceil(list.length / 5) });
  if (scope === 'validity') blBarRender(); else if (scope === 'mine') cleanRender(); else renderDisc();
  toast('Disalin ke clipboard');
}
function blBarRender() {
  const el = $('blBar'); if (!el) return; const sel = blPicked(); if (!sel.length) { el.innerHTML = ''; return; }
  const n = sel.length.toLocaleString('id-ID');
  const bt = (d, l, i) => `<button type="button" class="bl-bulk-action bt-${d}" aria-label="${l} ${n}" title="${l} ${n}" onclick="blMoveSel('${d}')">${compactActionLabel(i,l,n)}</button>`;
  const acts = BLT === 'bl' ? bt('new', 'Unchecked', 'question_mark') + bt('seen', 'Valid', 'check') : BLT === 'new' ? bt('seen', 'Valid', 'check') + bt('bl', 'Blacklist', 'block') : bt('new', 'Unchecked', 'question_mark') + bt('bl', 'Blacklist', 'block');
  el.innerHTML = `${acts}${trapClipboardButton('validity', sel)}${inboxSolveButton('queueInboxSolve(blPicked())','Solve')}`;
}
function blDel(t) { BL.delete(t); delete BL_HIT[t]; blHitSave(); blRefresh(); }
const BL_ACT = { new: ['question_mark', 'Pindah ke Unchecked'], seen: ['check', 'Pindah ke Valid'], bl: ['block', 'Pindah ke Blacklist'] };
const BL_CLS = { new: '', seen: 'ok', bl: 'bad' };
const blAct = (t, d) => `<button type="button" class="${BL_CLS[d]}" onclick="blMove(['${t}'],'${d}')" title="${BL_ACT[d][1]}"><span class="ms">${BL_ACT[d][0]}</span></button>`;
function blMove(ts, dest) {
  ts.forEach(x => {
    if (dest === 'bl') { BL.delete(x); BL.add(x); VALIDM.delete(x); }
    else if (dest === 'seen') { VALIDM.delete(x); VALIDM.add(x); BL.delete(x); CONF[x] = Math.max(CONF[x] || 0, 1); }
    else { BL.delete(x); VALIDM.delete(x); delete CONF[x]; }
    delete BL_HIT[x]; BLSEL.delete(x); if (BLOPEN === x) BLOPEN = '';
  });
  blHitSave(); validSave(); confSave(); blRefresh();
  const nm = { bl: 'blacklist', seen: 'valid', new: 'unchecked' }[dest]; toast(ts.length === 1 ? `“${ts[0]}” masuk ${nm}` : `${ts.length.toLocaleString('id-ID')} trap masuk ${nm}`);
}
const blMoveSel = d => blMove(blPicked(), d);
let BLOPEN = '';
const BLEXP = new Set();
const blRerender = () => { if ($('adModal') && $('adModal').style.display === 'flex') { adLogKeep(); return; } if ($('banModal') && $('banModal').style.display === 'flex' && typeof BANTAB !== 'undefined' && BANTAB === 'lab' && !($('msprModal').style.display === 'flex')) { banLabTog_keep(); return; } if ($('msprModal') && $('msprModal').style.display === 'flex') { msprKeep(); return; } if (MSD && $('msdModal').style.display === 'flex') { const b = $('msdBody'), y = b.scrollTop; msdRender(); b.scrollTop = y; return; } if ($('blModal').style.display !== 'flex' && DISC.tab === 'mine' && $('discModal').style.display === 'flex') cleanRender(); else renderBl(); };
function blExpand(k) { BLEXP.add(k); blRerender(); }
function blCollapse(k) { BLEXP.delete(k); blRerender(); }
// ---- popup rincian kata: apa yang dipicu kata ini, solve tiap pemicu, serta kata berawalan dan berakhiran kata ini ----
const WD = { w: '', stack: [], exp: new Set() };
function wdOpen(w, keep) {
  const m = $('wdModal'), shown = m.style.display === 'flex';
  if (!shown) { WD.stack = []; WD.exp = new Set(); } else if (!keep && WD.w && WD.w !== w) WD.stack.push(WD.w);
  WD.w = w; m.style.display = 'flex'; $('wdBody').innerHTML = '<div class="status">Memuat…</div>'; $('wdTitle').textContent = w;
  setTimeout(() => { wdRender(); }, 20);
}
function wdBack() { if (WD.stack.length) { const w = WD.stack.pop(); wdOpen(w, true); } else wdClose(); }
function wdClose() { $('wdModal').style.display = 'none'; WD.w = ''; WD.stack = []; }
function wdGoogle() { if (WD.w) kbGoogle(WD.w); }
function wdSearch() { const w = WD.w; wdClose(); closeBl(); closeClean(); discOpen(w); }
function wdFit() {      // tiap daftar maksimal 3 baris; sisanya "+N" (klik untuk membuka semua)
  document.querySelectorAll('#wdBody .wdl[data-total]').forEach(c => {
    const chips = [...c.querySelectorAll('.dw')], more = c.querySelector('.wdmore'), total = +c.dataset.total; if (!chips.length || !more) return;
    let k = chips.length; const apply = () => { chips.forEach((x, i) => x.style.display = i < k ? '' : 'none'); more.style.display = total > k ? '' : 'none'; more.textContent = `+${(total - k).toLocaleString('id-ID')}`; };
    apply();
    const rows = () => { const cs = [...chips.slice(0, k), ...(total > k ? [more] : [])].map(e => e.offsetTop + e.offsetHeight / 2).sort((x, y) => x - y); let n = 0, last = -1e9; cs.forEach(v => { if (v - last > 10) n++; last = v; }); return n; };
    const tops = chips.map(x => x.offsetTop), uniq = [...new Set(tops)].sort((a, b) => a - b);
    if (uniq.length > 3) k = tops.filter(t => t <= uniq[2]).length;
    apply(); while (k > 0 && rows() > 3) { k--; apply(); }
  });
}
function wdExp(k) { WD.exp.add(k); wdRender(); }
function wdRender() {
  const w = WD.w; if (!w) return;
  const n = x => x.toLocaleString('id-ID'), M = Math.min(MAXLEN[GM], w.length - 1), CAP = 400;
  const str = (e, rem, tot) => ({ t: stTip(e, rem, tot), c: SIG4[cls4(tier(e, rem))] });
  const list = (key, arr, total, chip) => {
    const op = WD.exp.has(key), lst = op ? arr : arr.slice(0, CAP);
    return `<div class="wdl"${op ? '' : ` data-total="${total}"`}>${lst.length ? lst.map(chip).join('') + (op ? '' : (total > 0 ? `<button type="button" class="wdmore" onclick="wdExp('${key}')">+0</button>` : '')) : '<span class="blno">Tidak ada</span>'}</div>`;
  };
  const chipW = (x, pre, suf) => `<span class="dw${used.has(x) ? ' u' : ''}" onclick="wdOpen('${x}')"${used.has(x) ? ` data-tip="${USED_TIP}"` : ''}>${pre ? `<b class="dgr">${x.slice(0, pre)}</b>${x.slice(pre)}` : suf ? `${x.slice(0, x.length - suf)}<b class="dgr">${x.slice(x.length - suf)}</b>` : x}</span>`;
  const starts = [], ends = []; let lo = 0, hi = WORDS.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (WORDS[mid] < w) lo = mid + 1; else hi = mid; }
  if (w.length <= 7) { for (let i = lo; i < WORDS.length && WORDS[i].startsWith(w); i++) if (WORDS[i] !== w) starts.push(WORDS[i]); for (let i = 0; i < WORDS.length; i++) { const x = WORDS[i]; if (x.length > w.length && x.endsWith(w)) ends.push(x); } }
  const e0 = endCount(w), tot0 = startCount(w), rem0 = Math.max(solvesLeft(w), 0), me = str(e0, rem0, tot0), traps = new Set(trapTailsOf(w)), SMw = getSM(), short = w.length <= 7;
  const rows = [];
  for (let L = M; L >= 1; L--) {
    const t = w.slice(w.length - L), tt = startCount(t); if (tt < 1) continue;
    const sol = [], trg = []; let l2 = 0, h2 = WORDS.length; while (l2 < h2) { const mid = (l2 + h2) >> 1; if (WORDS[mid] < t) l2 = mid + 1; else h2 = mid; }
    for (let i = l2; i < WORDS.length && WORDS[i].startsWith(t); i++) if (WORDS[i] !== w) sol.push(WORDS[i]);
    for (let i = 0; i < WORDS.length; i++) { const x = WORDS[i]; if (x !== w && x.length > t.length && x.endsWith(t)) trg.push(x); }
    const e = endCount(t), rem = Math.max(solvesLeft(t), 0), tr = tier(e, rem), col = SIG4[cls4(tr)], sm = SMw.get(t), g = sm && sm.gi >= 0 ? GROUPS[sm.gi] : null;
    const gp = sm ? (sm.gi >= 0 ? `<span class="wdgp" style="--gc:${gcolor(sm.gi)}">#${sm.gi + 1}${g && g.name ? ' ' + esc(g.name) : ''}</span>` : `<span class="wdgp" style="--gc:${gcolor(sm.gi)}">${sm.gi === -1 ? 'Trap Habis' : 'Adaptif'}</span>`) : traps.has(t) ? '<span class="wdgp" style="--gc:#ff5f7e">Trap</span>' : '';
    rows.push(`<section class="wdbox"><div class="wdbh"><span class="wdt">${t}</span>${gp}<span class="wdsp"></span><span class="wdst" style="--gc:${col}">${TIER_NAME[tr]}${sigSvg(cls4(tr) + 1)}</span><span class="wdn">${rem === tt ? tt : rem + '/' + tt} awal</span><span class="wdn">${n(e)} akhir</span></div><div class="wdcols"><div><div class="wdl2">Solve (${n(sol.length)})</div>${list('t' + L, sol, sol.length, x => chipW(x, t.length, 0))}</div><div><div class="wdl2">Kata Pemicu (${n(trg.length)})</div>${list('p' + L, trg, trg.length, x => chipW(x, 0, t.length))}</div></div></section>`);
  }
  const t0 = tier(e0, rem0), c0 = SIG4[cls4(t0)];
  $('wdTitle').innerHTML = `<div class="wdtw"><span class="wd-title-word">${esc(w)}</span>${short ? ` <span class="wdst" style="--gc:${c0}">${TIER_NAME[t0]}${sigSvg(cls4(t0) + 1)}</span>${tot0 === 0 ? ' <span class="wdn">Tidak muncul</span>' : ''}` : ''}${used.has(w) ? ' <span class="msr">Terpakai</span>' : ''}</div>`;
  $('wdBody').innerHTML = `<section class="wdsec"><div class="wdh"><b>Memicu</b></div></section>${rows.join('') || '<div class="status">Tidak ada awalan yang bisa dipicu.</div>'}` + (short ? `
    <section class="wdsec"><div class="wdh"><b>Kata Terkait</b></div><div class="wdbox"><div class="wdcols"><div><div class="wdl2 sc">Kata Berawalan ${esc(w)} <span>${n(starts.length)}</span></div>${list('s', starts, starts.length, x => chipW(x, w.length, 0))}</div><div><div class="wdl2 sc">Kata Berakhiran ${esc(w)} <span>${n(ends.length)}</span></div>${list('e', ends, ends.length, x => chipW(x, 0, w.length))}</div></div></div></section>` : '');
  wdFit();
}
function blWord(w) { wdOpen(w); }
function blTog(t) { keepAnchor(() => document.querySelector(`#blList tr[onclick="blTog('${t}')"]`), () => { BLOPEN = BLOPEN === t ? '' : t; renderBl(); }); }
function blGoSearch(t, m) { closeBl(); try { msprClose(); msdClose(); closeAd(); } catch (e) { } if (m === 'end') discOpenEnd(t); else discOpen(t); }
function blDetail(t, cols) {      // kata yang memicu trap (berakhiran t) dan kata yang menjadi solve (berawalan t); kata yang sudah terpakai tetap ditampilkan di bagian akhir, dipudarkan
  const trig = [], sol = [], trigX = [], solX = []; let nt = 0, ns = 0, ntx = 0, nsx = 0;
  for (let i = 0; i < WORDS.length; i++) { const w = WORDS[i]; if (w.length > t.length && w.endsWith(t)) { if (used.has(w)) { ntx++; if (trigX.length < 300) trigX.push(w); } else { nt++; if (trig.length < 1500) trig.push(w); } } }
  let lo = 0, hi = WORDS.length; while (lo < hi) { const mid = (lo + hi) >> 1; if (WORDS[mid] < t) lo = mid + 1; else hi = mid; }
  for (let i = lo; i < WORDS.length && WORDS[i].startsWith(t); i++) { const w = WORDS[i]; if (w === t) continue; if (used.has(w)) { nsx++; if (solX.length < 300) solX.push(w); } else { ns++; if (sol.length < 1500) sol.push(w); } }
  const n = x => x.toLocaleString('id-ID');
  const sec = (ttl, list, tot, all, m, chip) => { const key = t + '|' + m, op = BLEXP.has(key), lst = op ? list : list.slice(0, 80), rest = Math.max(all - lst.length, 0); return `<section><div class="blh"><h5>${ttl} <span>(${n(tot)})</span></h5>${m === 'start' ? inboxSolveButton(`queueInboxSolve(['${t}'])`,'Solve','blsrch') : ''}<button type="button" class="blsrch" onclick="blGoSearch('${t}','${m}')" title="Buka di pencarian"><span class="ms">search</span></button></div><div class="blch"${op ? '' : ` data-total="${all}"`}>${lst.length ? lst.map(chip).join('') + (op ? `<button type="button" class="blmore" onclick="blCollapse('${key}')">Sembunyikan</button>` : (all > lst.length || list.length > 0 ? `<button type="button" class="blmore" onclick="blExpand('${key}')">+${n(rest)}</button>` : '')) : '<span class="blno">Tidak ada</span>'}</div></section>`; };
  const fade = (w, why) => used.has(w) ? ` used" data-tip="${why}` : '';
  return `<tr class="bldet"><td colspan="${cols}"><div class="bldg"><div class="blhd"><b>${t}</b>${bladdBtn(t)}</div>${sec('Kata Yang Memicu', trig.concat(trigX), nt, nt + ntx, 'end', w => `<span class="bw${fade(w, 'Sudah terpakai, tidak bisa memicu trap ini')}" onclick="blWord('${w}')">${w.slice(0, w.length - t.length)}<b>${t}</b></span>`)}${sec('Solve', sol.concat(solX), ns, ns + nsx, 'start', w => `<span class="bw${fade(w, 'Sudah terpakai, tidak bisa dijawab')}" onclick="blWord('${w}')"><b>${t}</b>${w.slice(t.length)}</span>`)}</div></td></tr>`;
}
function blFitDet() {
  const table = $('blList')?.querySelector('.bltab');
  const detail = table?.querySelector('.bldet>td');
  if (detail) {
    const visibleColumns = [...table.tHead.rows[0].cells].filter(cell=>getComputedStyle(cell).display !== 'none').length;
    if (visibleColumns) detail.colSpan = visibleColumns;
  }
  document.querySelectorAll('#blList .blch[data-total],#clnList .blch[data-total],#msdBody .blch[data-total],#msprBody .blch[data-total],#adBody .blch[data-total],#banBody .blch[data-total]').forEach(c => {
    const chips = [...c.querySelectorAll('.bw')], more = c.querySelector('.blmore'), total = +c.dataset.total; let k = chips.length;
    const apply = () => { chips.forEach((x, i) => x.style.display = i < k ? '' : 'none'); if (more) { more.style.display = total > k ? '' : 'none'; more.textContent = `+${(total - k).toLocaleString('id-ID')}`; } };
    const rows = () => { const cs = [...chips.slice(0, k), ...(more && total > k ? [more] : [])].map(e => e.offsetTop + e.offsetHeight / 2).sort((x, y) => x - y); let n = 0, last = -1e9; cs.forEach(c => { if (c - last > 10) n++; last = c; }); return n; };
    apply(); while (k > 0 && rows() > 2) { k--; apply(); }
  });
}
addEventListener('resize', () => { if (($('blModal') && $('blModal').style.display === 'flex') || (DISC.tab === 'mine' && $('discModal')?.style.display === 'flex')) blFitDet(); });
function blClear() { BL.clear(); blRefresh(); }
function blMenu(ev, t) { ev.preventDefault(); ev.stopPropagation(); showMenu(ev, [{ t: `<span class="ms">block</span> Blacklist “${t}”`, fn: `blAdd('${t}')` }]); }
function validAll() {      // daftar yang sama dengan tab Valid di dialog Blacklist: trap yang pernah muncul di scan atau ditandai valid, ditambah yang ditandai valid tapi di luar daftar otomatis
  const cand = autoTraps(), have = new Set(cand.map(x => x.t));
  return [...new Set(cand.filter(x => x.n > 0 || VALIDM.has(x.t)).map(x => x.t).concat([...VALIDM].filter(t => !have.has(t) && !BL.has(t))))];
}
function blPredictionBaseline(rows) {
  const pending = new Map(rows.filter(({ t }) => pvVerdict(t).q < PV_NEED).map(({ t }) => [t, { sum: 0, sampled: 0 }]));
  if (!pending.size) return pending;
  let remaining = 0;
  const lengths = new Set();
  for (const [t, item] of pending) {
    item.limit = Math.min(8, Math.max(0, localEndCount(t)));
    if (item.limit) { lengths.add(t.length); remaining++; }
  }
  if (!remaining) return pending;
  for (const word of WORDS) {
    if (used.has(word)) continue;
    let tails;
    for (const length of lengths) {
      if (word.length <= length) continue;
      const t = word.slice(-length), item = pending.get(t);
      if (!item || item.sampled >= item.limit) continue;
      tails ??= tailBase(word).tails;
      item.sum += tails.find(tail => tail.t === t)?.p || 0;
      if (++item.sampled === item.limit) remaining--;
    }
    if (!remaining) break;
  }
  return pending;
}
function blPrediction(t, baseline) {
  const v = pvVerdict(t), sample = baseline.get(t);
  if (sample?.sampled) return {probability:Math.min(1,sample.sum / sample.sampled), detail:`Estimasi dari ${sample.sampled} kata pemicu`};
  if (v.o) return {probability:Math.min(1,v.h / v.o), detail:`Tercatat ${v.h}× dari ${v.o} peluang`};
  return {probability:null, detail:'Belum ada data peluang'};
}
function blPredictionCell(t, baseline) {
  const {probability,detail} = blPrediction(t,baseline);
  const percent = probability === null ? '–' : probability > 0 && probability < .001 ? '<0,1%' : (probability * 100).toLocaleString('id-ID',{maximumFractionDigits:1}) + '%';
  const bars = probability > 0 ? Math.ceil(probability * SIG4.length) : 0;
  const color = bars ? SIG4[bars - 1] : 'var(--mute)';
  return `<td class="n rsg bl-metric" data-tip="${esc(detail)}"><span class="bl-stat-value" style="color:${color}">${esc(percent)}${sigSvg(bars)}</span></td>`;
}
const BL_PAGE = 50, BL_STEP = 100;
let BLCAP = BL_PAGE;      // batas baris tampil di daftar trap; bisa ditambah lewat klik
function renderBl() {
  if (!$('blTriggerFilter').firstElementChild) {
    $('blTriggerFilter').innerHTML = solveStatusFilter('BLF.triggerStatus=this.value;renderBl()',BLF.triggerStatus,true);
  }
  const q = blFilterQuery(), f = blFilt(q); $('blLmin').value = BLF.lmin; $('blLmax').value = BLF.lmax;
  let a = [...BL].filter(f);
  if (BLT === 'bl') a = BLF.sort === 'def' ? a.reverse() : blOrder(a.sort((x,y) => x.length - y.length || x.localeCompare(y)));
  const cand = autoTraps(), have = new Set(cand.map(x => x.t));
  const man = [...VALIDM].filter(t => !have.has(t) && !BL.has(t)).map(t => { const tot = startCount(t), rem = Math.max(solvesLeft(t), 0), e = endCount(t); return { t, e, tot, rem, r: rem <= 0 ? Infinity : e / rem, n: CONF[t] || 0 }; });
  let seen = cand.filter(x => x.n > 0 || VALIDM.has(x.t)).concat(man).filter(x => f(x.t));
  if (BLT === 'seen') seen = blOrderV(seen.sort((x,y) => (y.r === x.r ? y.e - x.e : y.r - x.r) || (x.t < y.t ? -1 : 1)));
  const mu = new Map(); [AD.log, ...MATCHES.map(m => m.log || [])].forEach(lg => lg.forEach(e => { if (e.c === 'skip' && e.t && !VALIDM.has(e.t) && !BL.has(e.t) && f(e.t)) mu.set(e.t, (mu.get(e.t) || 0) + 1); }));      // awalan yang muncul di match (tersimpan atau sekarang) tapi solve kamusnya 0 atau 1 dan belum Valid: ditandai Unchecked di tabel match, jadi ikut di sini dengan hitungan munculnya
  const muItems = [...mu].filter(([t]) => !have.has(t)).map(([t, n]) => { const tot = startCount(t), rem = Math.max(solvesLeft(t), 0), e = endCount(t); return { t, e, tot, rem, r: rem <= 0 ? Infinity : e / rem, n: Math.max(n, CONF[t] || 0), mu: true }; });
  let unseen = cand.filter(x => !x.n && !VALIDM.has(x.t) && f(x.t)).concat(muItems);
  const sortBaseline = BLT === 'new' && BLF.sort === 'pr' ? blPredictionBaseline(unseen) : null;
  if (sortBaseline) unseen = unseen.map(row => ({...row,prediction:blPrediction(row.t,sortBaseline).probability}));
  if (BLT === 'new') {
    unseen = blOrder(unseen);
    if (BLF.sort === 'def') {
      unseen = unseen.map(row => ({row, verdict:row.mu ? null : pvVerdict(row.t)})).sort((a,b) => {
        if (a.verdict && b.verdict) return (a.verdict.o ? a.verdict.lvl : 9) - (b.verdict.o ? b.verdict.lvl : 9) || b.verdict.q - a.verdict.q;
        if (!a.verdict && !b.verdict) return b.row.n - a.row.n;
        return a.verdict ? 1 : -1;
      }).map(item => item.row);
    }
  }
  const tabs = [['bl', 'Blacklist', a.length], ['new', 'Unchecked', unseen.length], ['seen', 'Valid', seen.length]];
  $('blTabs').innerHTML = tabs.map(([k, n, c]) => `<button class="dbt${BLT === k ? ' active' : ''}" onclick="blTab('${k}')">${n} <b>${c.toLocaleString('id-ID')}</b></button>`).join('');
  $('blInLbl').innerHTML = BLT === 'seen' ? '<b style="color:var(--ok)">Valid</b>' : '<b style="color:#ff5f7e">Blacklist</b>';
  $('blNote').textContent = BLT === 'bl' ? 'Diabaikan di semua strategi (trap di grupmu tetap aman).'
    : BLT === 'new' ? 'Tebakan belum terlihat di scan & awalan match solve 0–1 (belum pasti ada di game).' : 'Trap yang sudah pasti muncul di game. Ketik awalan di atas untuk tambah.';
  const signalMetric = BLF.sort.startsWith('solve') ? 'solve' : BLF.sort.startsWith('trigger') ? 'trigger' : 'ratio';
  if (BLT === 'bl') {
    const CAPN = BLCAP, rows = a.slice(0, CAPN);
    BL_VIS = rows.slice();
    $('blList').innerHTML = a.length ? `<table class="bltab bltab-${BLT}"><thead><tr>${blSelTh()}${blth('az', 'Trap', '')}${blth('solve', 'Solve', 'n')}${blth('trigger', 'Trigger', 'n bl-trigger')}${blth('n', 'Muncul', 'n bl-appear')}${blth('r','Kekuatan','n bl-metric','Rasio trigger terhadap sisa solve')}<th scope="col" class="table-action-heading tact">Aksi</th></tr></thead><tbody>${rows.map(t => {
      const tot = startCount(t), rem = Math.max(solvesLeft(t), 0), n = CONF[t] || 0;
      return `<tr class="blr${BLOPEN === t ? ' open' : ''}" onclick="blTog('${t}')">${blSelTd(t)}<td class="tn">${t}${trapDateCell(t, 'blacklist')}</td><td class="n">${trapCountLabel(t,'sol','Sisa solve: ' + rem + '/' + tot)}</td><td class="n bl-trigger">${trapCountLabel(t,'trig')}</td><td class="n bl-appear" title="Berapa kali muncul di scan">${n ? n + '×' : '—'}</td><td class="n rsg bl-metric" title="${esc(stTip(endCount(t), rem, tot))}"><span class="bl-stat-value">${fmtR(blVal(t,'r'))}${strength(endCount(t), rem, tot)}</span></td><td class="tact" onclick="event.stopPropagation()"><div class="tacts">${blAct(t, 'new')}${blAct(t, 'seen')}${inboxSolveButton(`queueInboxSolve(['${t}'])`)}</div></td></tr>${BLOPEN === t ? blDetail(t, 7) : ''}`;
    }).join('')}</tbody></table>${a.length > CAPN ? `<div class="more" style="cursor:pointer" onclick="BLCAP+=BL_STEP;renderBl()">+${(a.length - CAPN).toLocaleString('id-ID')} · tampilkan</div>` : ''}` : `<div class="status">${q ? 'Tidak ada yang cocok.' : 'Belum ada trap di blacklist.'}</div>`;
  } else {
    const list = BLT === 'seen' ? seen : unseen, CAPN = BLCAP;
    const showN = BLT === 'seen', rows = list.slice(0, CAPN);
    const baseline = showN ? null : sortBaseline || blPredictionBaseline(rows);
    BL_VIS = rows.map(x => x.t);
    $('blList').innerHTML = list.length ? `<table class="bltab bltab-${BLT}"><thead><tr>${blSelTh()}${blth('az', 'Trap', '')}${blth('solve', 'Solve', 'n')}${blth('trigger', 'Trigger', 'n bl-trigger')}${blth('n', 'Muncul', 'n bl-appear', 'Berapa kali awalan ini muncul di scan')}${blth(showN ? 'r' : 'pr', showN ? 'Rasio' : 'Prediksi', 'n bl-metric', showN ? 'Kata berakhiran dibagi sisa solve' : 'Peluang muncul per kata pemicu')}<th scope="col" class="table-action-heading tact">Aksi</th></tr></thead><tbody>${rows.map(x =>
      `<tr class="blr${BLOPEN === x.t ? ' open' : ''}" onclick="blTog('${x.t}')">${blSelTd(x.t)}<td class="tn"${BLT === 'seen' ? ` style="color:${SIG4[strengthLevel(x.e, x.rem, signalMetric)]}"` : ''}>${x.t}${showN ? trapDateCell(x.t, 'valid') : ''}</td><td class="n">${trapCountLabel(x.t,'sol','Sisa solve: ' + x.rem + '/' + x.tot)}</td><td class="n bl-trigger">${trapCountLabel(x.t,'trig')}</td><td class="n bl-appear" style="color:${x.n >= 2 ? SIG4[3] : x.n === 1 ? SIG4[1] : SIG4[0]}" title="${x.n >= 2 ? 'Sudah beberapa kali muncul' : x.n === 1 ? 'Baru sekali muncul, belum pasti' : 'Belum pernah muncul'}">${x.n}×</td>${showN ? `<td class="n rsg bl-metric" title="${esc(stTip(x.e, x.rem, x.tot))}"><span class="bl-stat-value">${fmtR(x.r)}${strength(x.e, x.rem, x.tot)}</span></td>` : blPredictionCell(x.t, baseline)}<td class="tact" onclick="event.stopPropagation()"><div class="tacts">${BLT === 'seen' ? blAct(x.t, 'new') + blAct(x.t, 'bl') : blAct(x.t, 'seen') + blAct(x.t, 'bl')}${inboxSolveButton(`queueInboxSolve(['${x.t}'])`)}</div></td></tr>${BLOPEN === x.t ? blDetail(x.t, 7) : ''}`).join('')}</tbody></table>${list.length > CAPN ? `<div class="status" style="cursor:pointer" onclick="BLCAP+=BL_STEP;renderBl()">+${(list.length - CAPN).toLocaleString('id-ID')} · tampilkan</div>` : ''}`
      : `<div class="status">${q ? 'Tidak ada yang cocok.' : BLT === 'seen' ? `Scan dengan ${ocrFmt(OCR.scan)} saat bermain.` : 'Tidak ada trap unchecked yang tersisa.'}</div>`;
  }
  $('blCount').textContent = ''; blBarRender(); blFitDet();
}
const blSelTh = () => `<th class="sel"><input type="checkbox" onclick="blSelAll(this.checked)" aria-label="Pilih semua"${BL_VIS.length && BL_VIS.every(t => BLSEL.has(t)) ? ' checked' : ''}></th>`;
const blSelTd = t => `<td class="sel" onclick="event.stopPropagation()"><input type="checkbox" onchange="blSelTog('${t}',this.checked)"${BLSEL.has(t) ? ' checked' : ''}></td>`;
// ---- ban awalan ----
const banClean = v => String(v || '').toLowerCase().replace(/[^a-z]/g, '').slice(0, 8);
const OPP_PC = new Map(); let BP_T = 0;      // cache hasil prediksi per kombinasi (beberapa pemanggil bergantian dengan ban berbeda; satu slot cache dulu saling menimpa dan menghitung ulang terus)
const DEEP = new Map();
function deepEnds(b, M) {      // akhiran kata yang berujung b, lebih panjang dari b dan paling panjang M
  const key = b + '|' + M + '|' + WORDS.length; let r = DEEP.get(key); if (r) return r;
  const s = new Set(), bl = b.length, c1 = b.charCodeAt(bl - 1), c2 = bl > 1 ? b.charCodeAt(bl - 2) : -1; for (let i = 0, wn = WORDS.length; i < wn; i++) { const x = WORDS[i], xl = x.length; if (xl > bl + 1 && x.charCodeAt(xl - 1) === c1 && (c2 < 0 || x.charCodeAt(xl - 2) === c2) && x.endsWith(b)) for (let L = bl + 1; L <= M && L < xl; L++) s.add(x.slice(xl - L)); }
  r = [...s]; if (DEEP.size > 60) DEEP.clear(); DEEP.set(key, r); return r;
}
function oppPredict(src, wide) {      // ban lawan b = ia ingin awalan "x+b" (satu huruf tambahan di kiri) sampai ke kamu: ban b dan ekor pendeknya menutup awalan yang lebih pendek
  const op = [...new Set((src || BAN.opp).filter(Boolean))]; if (!op.length) return [];
  const ban = banSet(), M = MAXLEN[GM], O = ODDS[oddsKey()] || {};   // peluang dasar (bukan yang diredam ronde): lawan bebas memilih
  const sig = [GM, String(wide || ''), op.join(','), [...ban].join(','), [...BL].join(','), WORDS.length, used.size, CFG.maxSolve, JSON.stringify(O)].join('|');
  { const hit = OPP_PC.get(sig); if (hit) return hit; }
  const out = new Map();
  for (const b of op) {
    const cand = [];
    const tl = wide ? deepEnds(b, M) : [...'abcdefghijklmnopqrstuvwxyz'].map(x => x + b);      // wide: semua akhiran kata yang berujung ban itu, sampai panjang maksimum awalan di tingkat ini (mis. ae -> dae, idae, ...); wide=2 (profil lawan): ban kamu saat ini tidak menyingkirkan apa pun
    for (const T of tl) {
      if (T.length > M || (wide !== 2 && ban.has(T)) || BL.has(T) || !((+O[T.length] || 0) > 0)) continue;
      const tot = startCount(T), e = endCount(T); if (tot < 2 || e < 1) continue;     // awalan dengan solve cuma 1 tidak akan muncul di game
      const rem = solvesLeft(T); if (rem > Math.max(CFG.maxSolve, 12)) continue;
      let sup = 0; for (let i = 1; i < T.length; i++) if (ban.has(T.slice(i))) sup++;      // ekor lebih pendek yang diban (oleh siapa pun) menutup jalan
      cand.push({ t: T, b, rem: Math.max(rem, 0), e, score: Math.log10((rem <= 0 ? e * 2 : e / rem) + 1) * 3 + Math.log10(e + 1) * 8 + sup * 3 });   // utama: banyaknya kata berakhiran itu (lawan ingin trap yang gampang dipicu), lalu rasio mematikan (akhiran : solve), lalu ekor pendek yang ikut diban
    }
    cand.sort((p, q) => q.score - p.score).slice(0, wide ? 4 : 3).forEach(c => { if (!out.has(c.t) || out.get(c.t).score < c.score) out.set(c.t, c); });
  }
  const res = [...out.values()].sort((p, q) => q.score - p.score).slice(0, wide ? 12 : 8);
  if (OPP_PC.size > 40) OPP_PC.clear(); OPP_PC.set(sig, res); return res;
}
function banBar() {
  const el = $('banBar'); if (!el) return;
  el.style.display = !rk() ? 'none' : '';       // ban hanya ada di mode Ranked
  const me = BAN.me.filter(Boolean), op = BAN.opp.filter(Boolean), both = me.filter(t => op.includes(t));
  el.classList.toggle('has', !!(me.length || op.length));
  const pills = (list, col, who) => list.map(t => `<span class="bp" style="--bc:${col}" title="Ban ${who}">${t}</span>`).join('');   // kamu = oranye, lawan = merah; tanpa tulisan
  const mid = both.map(t => `<span class="bp both" title="Ban kamu & lawan">${t}</span>`).join('');                                    // sama-sama diban: satu chip gradien kuning-merah di tengah
  let h = '<span class="bl">Ban</span><span class="bpl">' + ((me.length || op.length) ? pills(me.filter(t => !both.includes(t)), '#ffb020', 'Kamu') + mid + pills(op.filter(t => !both.includes(t)), '#ff5f7e', 'Lawan') : '<span class="em">Klik untuk mengatur</span>') + '</span>';
  el.innerHTML = h; delete el.dataset.pred;
  clearTimeout(BP_T); BP_T = setTimeout(banPredRender, 200);      // analisis menyusul setelah ban tampil
}
function historyBanSuggestions(player) {
  const counts = new Map();
  const banned = new Set(BAN.me.filter(Boolean));
  for (const match of MATCHES) {
    if (msOppNorm(match.opp) !== player || !String(match.gm || 'ranked').startsWith('ranked')) continue;
    for (const entry of match.log || []) {
      const suffix = entry?.t;
      if (!suffix || !/^[a-z]{2,7}$/.test(suffix) || suffix.length > MAXLEN[GM] || banned.has(suffix) || entry.c === 'skip') continue;
      counts.set(suffix, (counts.get(suffix) || 0) + (entry.c === 'spent' ? 2 : 1));
    }
  }
  return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, 5).map(([suffix]) => suffix);
}
function banPredRender() {      // baris Prediksi (awalan lawan, merah) dan Serang (awalan yang akan kamu pakai, hijau); membaca keadaan terbaru sehingga ikut muncul setelah kamus selesai dimuat
  const el = $('banBar'); if (!el || !el.isConnected || !rk()) return;
  const op = BAN.opp.filter(Boolean);
  let list = []; try { if (op.length) list = oppPredict(BAN.opp, 1); } catch (e) { }
  const row = (lbl, tip, arr, col) => `<div class="bpred"><span class="pl" title="${tip}" style="color:${col}">${lbl}</span><div class="pchips">${arr.map(x => `<span class="pp" style="color:${col};border-color:color-mix(in srgb,${col} 55%,transparent)" title="ban ${x.b}: ${x.rem} solve, ${x.e} akhiran">${x.t}<small>${x.rem}</small></span>`).join('')}</div></div>`;
  const player = msOppNorm(AD.player);
  const suggestions = player && player !== scannedBanPlayer ? historyBanSuggestions(player) : [];
  const suggestionRow = suggestions.length ? `<div class="bpred"><span class="pl" title="Riwayat match melawan ${esc(player)}">Sugesti</span><div class="pchips">${suggestions.map(suffix => `<span class="pp">${suffix}</span>`).join('')}</div></div>` : '';
  const html = (list.length ? row('Prediksi', 'Perkiraan awalan lawan, dari ban lawan', list, PREDC) : '') + suggestionRow;
  if (el.dataset.pred === html) return;      // tidak berubah: jangan render ulang (tanpa kedip)
  el.dataset.pred = html; el.querySelectorAll('.bpred').forEach(x => x.remove());
  if (html) { el.insertAdjacentHTML('beforeend', html); el.querySelectorAll('.pchips').forEach(pc => pc.classList.toggle('fade', pc.scrollWidth > pc.clientWidth + 1)); }
}
// ---- eksperimen ban: sistem merekomendasikan ban terbaik (ofensif / defensif / campuran) ----
const BANLAB = Object.assign({ k: 'm', d: -1 }, lsGet('wh_banlab_v1', {}) || {});
function banLabRank() {
  const M = MAXLEN[GM], mine = new Set(BAN.me.filter(Boolean)), skip = t => mine.has(t) || BL.has(t) || t.length < 2 || t.length > M || startCount(t) < 2;
  const def = new Map(), off = new Map();
  for (const x of autoTraps()) { if (skip(x.t)) continue; def.set(x.t, Math.log10((x.r === Infinity ? x.e * 2 : x.r) + 1) * 3 + Math.log10(x.e + 1) * 8); }
  const sfx = [...new Set(GROUPS.flatMap(g => g.suffixes))].slice(0, 150);
  for (const t of sfx) counterTraps(t).forEach((c, u) => { if (!skip(u)) off.set(u, (off.get(u) || 0) + c); });
  const mx = m => Math.max(1e-9, ...m.values()), md = mx(def), mo = mx(off), keys = new Set([...def.keys(), ...off.keys()]);
  return [...keys].map(t => { const d = (def.get(t) || 0) / md, o = (off.get(t) || 0) / mo; return { t, d, o, m: (d + o) / 2 }; }).filter(x => x.m > 0).sort((p, q) => q.m - p.m || (p.t < q.t ? -1 : 1)).slice(0, 60);
}
let BLP = [], BLO = new Set();      // ban yang dipilih dari tabel (menunggu dipakai)
function banLabHtml() {
  const L = banLabRank(), k = BANLAB.k || 'm', dir = BANLAB.d || -1, val = x => k === 'o' ? x.o : k === 'd' ? x.d : x.m;
  const S = L.slice().sort((p, q) => (k === 't' ? (p.t < q.t ? -1 : p.t > q.t ? 1 : 0) : val(p) - val(q)) * dir || (p.t < q.t ? -1 : 1));
  const sg = v => { const i = v <= 0 ? -1 : v < 0.25 ? 0 : v < 0.5 ? 1 : v < 0.75 ? 2 : 3; return `<span class="sg" style="color:${i < 0 ? 'var(--mute)' : SIG4[i]}" title="${Math.round(v * 100)}%">${sigSvg(i + 1)}</span>`; };
  const th = (c, t, cl) => `<th class="${cl || ''}"><button type="button" class="msth${k === c ? ' on' : ''}" onclick="banLabSort('${c}')">${k === c ? `<span class="ms">${dir > 0 ? 'arrow_upward' : 'arrow_downward'}</span>` : ''}${t}</button></th>`;
  const rows = S.map(x => { const on = BLP.includes(x.t); return `<tr class="blr${BLO.has(x.t) ? ' open' : ''}" onclick="banLabTog('${x.t}')"><td class="tn">${x.t}</td><td class="c">${sg(x.o)}</td><td class="c">${sg(x.d)}</td><td class="c">${sg(x.m)}</td><td class="x" onclick="event.stopPropagation()"><button type="button" class="msx2 pick${on ? ' on' : ''}" onclick="banLabPick('${x.t}')" title="${on ? 'Batal pilih' : 'Pilih'}"><span class="ms">${on ? 'check' : 'add'}</span></button></td></tr>${BLO.has(x.t) ? blDetail(x.t, 5) : ''}`; }).join('');
  return `<div class="lab"><table class="bltab mst labt"><colgroup><col style="width:30%"><col><col><col><col class="ban-lab-action-col"></colgroup><thead><tr>${th('t', 'Awalan')}${th('o', 'Off', 'c')}${th('d', 'Def', 'c')}${th('m', 'Mix', 'c')}<th class="x"></th></tr></thead><tbody>${rows || '<tr><td colspan="5"><em>Tidak ada rekomendasi</em></td></tr>'}</tbody></table></div>`;
}
function banLabSort(c) { if ((BANLAB.k || 'm') === c) BANLAB.d = -(BANLAB.d || -1); else { BANLAB.k = c; BANLAB.d = c === 't' ? 1 : -1; } lsSet('wh_banlab_v1', BANLAB); banRender(); }
function banLabPick(t) { const i = BLP.indexOf(t); if (i < 0 && BLP.length >= BAN_SLOTS) { toast(`Maksimal ${BAN_SLOTS} ban`); return; } if (i >= 0) BLP.splice(i, 1); else BLP.push(t); const b = $('banBody').parentElement, y = b ? b.scrollTop : 0; banRender(); if (b) b.scrollTop = y; }
function banLabTog(t) { BLO.has(t) ? BLO.delete(t) : BLO.add(t); const b = $('banBody').parentElement, y = b ? b.scrollTop : 0; banRender(); if (b) { b.scrollTop = y; blFitDet(); } }
function banLabTog_keep() { const b = $('banBody').parentElement, y = b ? b.scrollTop : 0; banRender(); if (b) { b.scrollTop = y; blFitDet(); } }
function banLabClear() { BLP = []; banRender(); }
function banLabUse() { if (BLP.length) banPlOpen(); }
// ---- popup penempatan: ban lama (kiri) dan ban baru (kanan); seret ban baru ke slot kosong atau slot lama ----
let BPL = null, BPDRAG = null;
function banPlOpen() {
  const cur = Array.from({ length: BAN_SLOTS }, (_, i) => BAN.me[i] || '');
  BPL = { cur, neu: cur.slice(), isNew: Array(BAN_SLOTS).fill(false), pool: BLP.slice(), sel: '' };
  banPlRender(); $('banPlModal').style.display = 'flex';
}
function banPlClose() { $('banPlModal').style.display = 'none'; BPL = null; }
function banPlRender() {
  const B = BPL; if (!B) return;
  const pool = B.pool.length ? B.pool.map(t => `<span class="bpt${B.sel === t ? ' sel' : ''}" draggable="true" data-bpt="${t}" data-src="pool" onclick="banPlSel('${t}')">${t}</span>`).join('') : '<em>Semua ban baru sudah ditempatkan</em>';
  const left = B.cur.map((t, i) => `<div class="bpls old${t ? '' : ' empty'}"><span class="bpn">${i + 1}</span>${t ? `<b>${t}</b>` : '<em>Kosong</em>'}</div>`).join('');
  const right = B.neu.map((t, i) => { const nw = B.isNew[i], cleared = !t && B.cur[i]; return `<div class="bpls${nw ? ' new' : ''}${t ? '' : ' empty'}${cleared ? ' cleared' : ''}" data-i="${i}" onclick="banPlSlot(${i})"><span class="bpn">${i + 1}</span>${t ? `<b${nw ? ` draggable="true" data-bpt="${t}" data-src="${i}"` : ''}>${t}</b>${nw ? `<button type="button" class="bprm" onclick="event.stopPropagation();banPlRemove(${i})" title="Kembalikan">×</button>` : ''}` : `<em>${cleared ? 'Dikosongkan' : 'Kosong'}</em>`}</div>`; }).join('');
  const changed = B.isNew.some(Boolean);
  $('banPlBody').innerHTML = `<div class="bppool"><div class="labh">Ban Baru</div><div class="bppc">${pool}</div></div><div class="bpg"><div><div class="labh">Ban Lama</div>${left}</div><div><div class="labh">Ban Baru</div>${right}</div></div>`;
  const sv = document.querySelector('#banPlModal [onclick="banPlSave()"]'); if (sv) sv.disabled = !changed;
}
function banPlSel(t) { BPL.sel = BPL.sel === t ? '' : t; banPlRender(); }
function banPlSlot(i) { if (BPL && BPL.sel) banPlPlace(i, BPL.sel, 'pool'); }
function banPlPlace(i, t, src) {
  const B = BPL; if (!B) return;
  if (src === 'pool') B.pool = B.pool.filter(x => x !== t); else { const s = +src; if (s === i) return; B.neu[s] = B.cur[s]; B.isNew[s] = false; }
  if (B.isNew[i] && B.neu[i]) B.pool.push(B.neu[i]);      // ban baru yang ditimpa kembali ke pilihan
  B.neu[i] = t; B.isNew[i] = true; B.sel = ''; banPlRender();
}
function banPlRemove(i) { const B = BPL; if (!B || !B.isNew[i]) return; B.pool.push(B.neu[i]); B.neu[i] = B.cur[i]; B.isNew[i] = false; banPlRender(); }
function banPlSave() {
  const B = BPL; if (!B || !B.isNew.some(Boolean)) return;
  BAN.me = B.neu.slice(); BLP = BLP.filter(t => !B.neu.includes(t));
  banPlClose(); banRender(); banChanged(); toast('Ban kamu diperbarui');
}
(function () {
  document.addEventListener('dragstart', e => { const s = e.target.closest && e.target.closest('#banPlBody [data-bpt]'); if (!s) return; BPDRAG = { t: s.dataset.bpt, src: s.dataset.src }; e.dataTransfer.effectAllowed = 'move'; try { e.dataTransfer.setData('text/plain', BPDRAG.t); } catch (x) { } });
  document.addEventListener('dragover', e => { if (!BPDRAG) return; const s = e.target.closest && e.target.closest('#banPlBody .bpg [data-i]'); if (!s) return; e.preventDefault(); document.querySelectorAll('#banPlBody .bpls').forEach(x => x.classList.remove('over')); s.classList.add('over'); });
  document.addEventListener('drop', e => { if (!BPDRAG) return; const s = e.target.closest && e.target.closest('#banPlBody .bpg [data-i]'); if (!s) { BPDRAG = null; return; } e.preventDefault(); const d = BPDRAG; BPDRAG = null; banPlPlace(+s.dataset.i, d.t, d.src); });
  document.addEventListener('dragend', () => { BPDRAG = null; document.querySelectorAll('#banPlBody .bpls').forEach(x => x.classList.remove('over')); });
})();
let BANTAB = 'ban';
function banTab(t) { BANTAB = t; banRender(); }
function banClearDef() { BAN.def = []; banRender(); banChanged(); toast('Default ban dikosongkan'); }
function banRender() {
  const side = (k, title) => `<section class="bansec"><table class="ban-inputs" aria-label="${title}">
    <colgroup><col class="ban-slot"><col></colgroup>
    <thead><tr><th colspan="2"><div class="banh"><b>${title}</b>${k === 'me' ? '<button type="button" class="sm bandef" onclick="banSetDef()">Jadikan Default</button>' : ''}</div></th></tr></thead>
    <tbody>${Array.from({ length: BAN_SLOTS }, (_, i) => `<tr class="banrow"><th scope="row">${i + 1}</th><td><input type="text" aria-label="${title}, slot ${i + 1}" maxlength="8" value="${esc(BAN[k][i] || '')}" placeholder="awalan" autocomplete="off" spellcheck="false" onchange="banEdit('${k}',${i},this.value)"></td></tr>`).join('')}</tbody>
    </table></section>`;
  $('banTabs').innerHTML = [['ban', 'Ban'], ['def', 'Default'], ['lab', 'Eksperimen']].map(([k, l]) => `<button class="${BANTAB === k ? 'on' : ''}" onclick="banTab('${k}')">${l}</button>`).join('');
  $('banBody').innerHTML = BANTAB === 'ban' ? side('me', 'Kamu') + side('opp', 'Lawan') : BANTAB === 'lab' ? banLabHtml() : side('def', 'Default Kamu'); if (BANTAB === 'lab') blFitDet();
  $('banActsBan').style.display = BANTAB === 'ban' ? '' : 'none'; $('banActsDef').style.display = BANTAB === 'def' ? '' : 'none';
  const labActions = $('banActsLab');
  labActions.hidden = BANTAB !== 'lab' || !BLP.length;
  if (BANTAB === 'lab') {
    $('banLabCount').textContent = BLP.length.toLocaleString('id-ID');
    $('banHint').textContent = '';
    return;
  }
  $('banHint').textContent = BANTAB === 'def' ? 'Dipakai ulang setelah reset (tidak diubah scan). Atur lewat Jadikan Default.'
    : (BAN_AREA ? 'Area ban siap. Scan menimpa ban kamu & lawan; reset kembali ke Default.' : 'Pilih area daftar ban (tanpa judul), lalu scan. Reset kembali ke Default.');
}
function banSetDef() { BAN.def = BAN.me.filter(Boolean).slice(0, BAN_SLOTS); banRender(); banChanged(); toast(BAN.def.length ? 'Default ban diperbarui' : 'Default ban dikosongkan'); }
let BC_T = 0;
function banChanged() { banSave(); banBar(); clearTimeout(BC_T); BC_T = setTimeout(() => { search(); refreshDisc(); renderGroups(); }, 40); }   // ban tampil dulu; pekerjaan berat menyusul
function banFixList(raw) {       // buang bacaan terlalu pendek (1 huruf) dan duplikat; awalan ban boleh tidak ada di kamus, jadi tidak dicocokkan ke kamus
  const list = [], dropped = [];
  raw.map(banClean).map(w => w === 'hi' ? 'ii' : w).filter(w => w && w !== 'nobans' && w !== 'noban').forEach(w => { if (w.length < 2) dropped.push(w); else if (!list.includes(w)) list.push(w); });
  return { list, dropped };
}
function banEdit(k, i, v) { BAN[k][i] = banClean(v); banRender(); banChanged(); }
function banScan() { send({ type: 'scan_ban' }); }
function banArea() { send({ type: 'reselect_ban_region' }); }
function banClearOpp() { BAN.opp = []; banRender(); banChanged(); toast('Ban lawan dikosongkan'); }
function banApplyDef() {
  const d = BAN.def.filter(Boolean).slice(0, BAN_SLOTS);
  if (!d.length) { toast('Default kosong, isi di tab Default'); return; }
  BAN.me = d; banRender(); banChanged(); toast('Ban kamu diganti dengan default');
}
function banClearAll() { BAN.opp = []; BAN.me = []; banRender(); banChanged(); toast('Semua ban dikosongkan'); }      // untuk mode tanpa ban
function banClearMenu(ev) {
  showMenu(ev, [
    { t: '<span class="ms">delete_sweep</span> Kosongkan Semua', fn: 'banClearAll()' },
    { t: '<span class="ms">person_remove</span> Hanya Lawan', fn: 'banClearOpp()' }
  ], { divided: true, matchWidth: true });
}
function openBan() { banRender(); $('banModal').style.display = 'flex'; }
function closeBan() { $('banModal').style.display = 'none'; }
function openBlTab(k) { BLT = k; BLOPEN = ''; BLSEL.clear(); openBl(); }
function openBl() { renderBl(); $('blModal').style.display = 'flex'; setTimeout(() => $('blIn').focus(), 30); }
function closeBl() { $('blModal').style.display = 'none'; }
function openRules() {
  openOdds();
  $('settingsContent').scrollTop = $('spawnTrapRules').offsetTop - $('oddsModal').offsetTop;
}

const settingNav = [...document.querySelectorAll('[data-setting]')];
let activeSetting = '';
const settingsMobile = matchMedia('(max-width: 690px)');
let settingsHeadingActions = [];
function syncSettingsHeading(panel) {
  for (const [action, placeholder] of settingsHeadingActions) placeholder.replaceWith(action);
  settingsHeadingActions = [];
  if (!panel || !settingsMobile.matches) return;
  const heading = panel.querySelector('.modal > .mhead');
  if (!heading) return;
  for (const action of heading.querySelectorAll(':scope > button:not([aria-label="Tutup"])')) {
    const placeholder = document.createComment('heading action');
    action.replaceWith(placeholder);
    $('settingsMobileActions').append(action);
    settingsHeadingActions.push([action, placeholder]);
  }
}
settingsMobile.addEventListener('change', () => syncSettingsHeading(activeSetting && $(activeSetting)));

function showSettingPanel(id) {
  const content = $('settingsContent'), panel = $(id);
  if (activeSetting && activeSetting !== id) {
    $(activeSetting).style.display = 'none';
    if (activeSetting === 'viewModal') closeCardInfoPreview();
    if (activeSetting === 'brModal') clearBridgePreview();
    if (activeSetting === 'scModal') { SC_REC = null; ocrCancel(); }
    if (activeSetting === 'oddsModal') OM = null;
  }
  const current = settingNav.find(button => button.dataset.setting === id);
  const icon = current.querySelector('.ms');
  $('settingsSelectIcon').textContent = icon.textContent;
  $('settingsSelectLabel').textContent = icon.nextSibling.textContent.trim();
  if ($('settingsSelect').getAttribute('aria-expanded') === 'true') $('settingsSelect').focus({ preventScroll: true });
  toggleSettingsNav(false);
  for (const button of settingNav) {
    if (button.dataset.setting === id) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  closeSettings();
  RETSET = false;
  if (panel.parentElement !== content) {
    panel.classList.add('setting-panel');
    content.insertBefore(panel, $('cardInfoPreview'));
  }
  panel.style.display = 'flex';
  $('settingsHubModal').style.display = 'flex';
  if (id !== activeSetting) content.scrollTop = 0;
  activeSetting = id;
  syncSettingsHeading(panel);
}
const chatbotTabs = ['Claude','ChatGPT','Queue'];
function chatbotTab(platform) {
  for (const name of chatbotTabs) {
    const active = name === platform, tab = $('chatbot' + name + 'Tab');
    tab.classList.toggle('active',active);
    tab.setAttribute('aria-selected',String(active));
    tab.tabIndex = active ? 0 : -1;
    $('chatbot' + name + 'Panel').hidden = !active;
  }
  const showingQueue = platform === 'Queue';
  if (showingQueue) {
    if (window.WH_CLOUD?.refreshConnectorQueue) window.WH_CLOUD.refreshConnectorQueue();
    else $('connectorQueueList').textContent = 'Antrean tersedia setelah masuk ke konektor.';
  }
}
function chatbotTabKey(event) {
  if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
  event.preventDefault();
  const index = chatbotTabs.findIndex(platform => $('chatbot' + platform + 'Tab') === event.target);
  const offset = event.key === 'ArrowLeft' ? -1 : 1;
  const target = event.key === 'Home' ? 0 : event.key === 'End' ? chatbotTabs.length - 1 :
    (index + offset + chatbotTabs.length) % chatbotTabs.length;
  const platform = chatbotTabs[target];
  chatbotTab(platform);
  $('chatbot' + platform + 'Tab').focus();
}
async function openChatbotSettings() {
  showSettingPanel('chatbotModal');
  const rows = [['claude','chatbotClaude'],['chatgpt','chatbotChatGPT']];
  for (const [,id] of rows) { $(id).textContent = 'Memuat…'; $(id + 'Copy').disabled = true; }
  try {
    const response = await fetch('https://426800.vercel.app/api/mcp-resource?setup=1', { cache:'no-store' });
    if (!response.ok) throw Error('Setup unavailable');
    const { endpoint,clients } = await response.json();
    document.querySelectorAll('[data-chatbot-endpoint]').forEach(node => { node.textContent = endpoint; });
    for (const [platform,id] of rows) {
      $(id).textContent = clients[platform] || 'Belum tersedia';
      $(id + 'Copy').disabled = !clients[platform];
    }
  } catch {
    for (const [,id] of rows) $(id).textContent = 'Gagal memuat';
  }
}
async function copyChatbotSetup(id) {
  try { await navigator.clipboard.writeText($(id).textContent); toast('Disalin'); }
  catch { toast('Clipboard tidak tersedia. Pilih teks untuk menyalin.'); }
}
function toggleSettingsNav(open) {
  const button = $('settingsSelect');
  const expanded = open ?? (button.getAttribute('aria-expanded') !== 'true');
  if (button.getAttribute('aria-expanded') !== String(expanded)) button.setAttribute('aria-expanded', expanded);
  if (expanded && settingsMobile.matches) {
    const hub = button.closest('.settings-hub');
    const chrome = [...hub.querySelectorAll(':scope > .mhead, .settings-mobile-head, .settings-footer')].reduce((height,el)=>height + el.offsetHeight,0);
    hub.style.setProperty('--settings-menu-min', ($('settingsNav').scrollHeight + chrome + 2) + 'px');
  }
}
document.addEventListener('click', e => {
  if (!e.target.closest?.('#settingsSelect,#settingsNav')) toggleSettingsNav(false);
  if (!e.target.closest?.('.settings-search')) $('settingsSearchResults').hidden = true;
});
document.addEventListener('focusin', e => {
  if (e.target === $('settingsSearch') && e.target.value) searchSettings(e.target.value);
});
$('settingsHubModal').addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  if ($('settingsSelect').getAttribute('aria-expanded') === 'true') {
    toggleSettingsNav(false);
    $('settingsSelect').focus();
  } else if (!$('settingsSearchResults').hidden) {
    $('settingsSearch').focus();
    $('settingsSearchResults').hidden = true;
  } else return;
  e.preventDefault();
  e.stopPropagation();
});

function searchSettings(query) {
  const list = $('settingsSearchResults');
  const term = query.trim().toLowerCase();
  list.replaceChildren();
  list.hidden = !term;
  if (!term) return;
  for (const nav of settingNav) {
    if (nav.style.display === 'none') continue;
    const label = nav.querySelector('.ms').nextSibling.textContent.trim();
    const panel = $(nav.dataset.setting);
    const content = [...panel.querySelectorAll('b,label,.stt')].map(element => element.textContent.trim());
    const match = content.find(text => text.toLowerCase().includes(term));
    if (!label.toLowerCase().includes(term) && !match) continue;
    const item = document.createElement('li');
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label.toLowerCase().includes(term) ? label : label + ' · ' + match;
    button.onclick = () => { nav.click(); $('settingsSearch').value = ''; searchSettings(''); };
    item.append(button);
    list.append(item);
  }
  if (!list.children.length) {
    const item = document.createElement('li');
    item.textContent = 'Tidak ada setting yang cocok.';
    list.append(item);
  }
}
function openSettingsHub() { openView(); }
function closeSettingsHub() {
  syncSettingsHeading(null);
  toggleSettingsNav(false);
  $('settingsSearchResults').hidden = true;
  clearBridgePreview();
  closeCardInfoPreview();
  SC_REC = null;
  ocrCancel();
  OM = null;
  if (activeSetting) $(activeSetting).style.display = 'none';
  activeSetting = '';
  $('settingsHubModal').style.display = 'none';
}
function openSettings() {
matchNoteSync(false);
  const cls = document.body.classList, here = cls.contains('v-db') ? "openDb('base')" : cls.contains('v-kb') ? "setView('kb')" : cls.contains('v-disc') ? "setView('disc')" : '';
  document.querySelectorAll('#setModal .mrow').forEach(r => r.classList.toggle('here', !!here && (r.getAttribute('onclick') || '').includes(here)));
  $('setModal').style.display = 'flex';
}
function closeSettings() { $('setModal').style.display = 'none'; }
function trapMenuHeading(label, icon) {
  return { html: `<div class="ctx-heading"><span class="ms" aria-hidden="true">${icon}</span>${label}</div>` };
}
function presetMenu(ev) {
  const allCollapsed = GROUPS.every(g => g.collapsed);
  showMenu(ev, [
    ...trapSortOptions(-1),
    '-', trapMenuHeading('Pengaturan', 'tune'),
    ...(GROUPS.length ? [{ t: allCollapsed ? 'Buka' : 'Lipat', cls: 'ctx-indent', fn: 'collapseAll()' }] : []),
    { t: 'Game', cls: 'ctx-indent', fn: 'openView()' },
    { t: 'Filter', cls: 'ctx-indent', fn: 'openClean()' },
    '-', trapMenuHeading('Preset', 'lists'),
    { t: 'Preset Baru', cls: 'ctx-indent', fn: 'newPreset()' },
    { t: 'Duplikat Preset', cls: 'ctx-indent', fn: 'dupPreset()' },
    { t: 'Ganti Nama', cls: 'ctx-indent', fn: 'renamePreset()' },
    { t: 'Hapus Preset Ini', cls: 'ctx-indent', fn: 'delPreset()' }
  ], { maxH: 'calc(100dvh - 16px)', flip: true });
}
function sidebarSolveLabel(t, remaining) {
  const rem = Math.max(0, remaining);
  const bot = botCount(t, 'sol');
  if (bot === undefined) {
    return `<span class="trap-count local-only" data-tip="Sisa solve · Kamus: ${rem.toLocaleString('id-ID')} · Bot: belum ada data">${rem.toLocaleString('id-ID')}</span>`;
  }
  const localNum = WORDS.length ? localSolvesLeft(t) : null;
  const local = localNum !== null ? localNum.toLocaleString('id-ID') : '–';
  const remTxt = rem.toLocaleString('id-ID');
  if (localNum !== null && localNum === rem) {
    return `<span class="trap-count synced" data-tip="Sisa solve · Kamus & Bot sama: ${remTxt}">${remTxt}</span>`;
  }
  return `<span class="trap-count" data-tip="Sisa solve · Kamus: ${local} · Bot: ${remTxt}">${local} <small>(${remTxt})</small></span>`;
}
function adCard(tokens, showEmpty, showDone) {      // satu kartu: tingkat Adaptif (Trap habis, Sisa 1-3)
  if (!AD.on) return '';
  const risks = adZeroSolveRisks();
  const groupOf = t => risks.has(t) ? -1 : adGi(t);
  const onlyZero = tokens.length === 1 && tokens[0] === 'a-1', all = adList(), l = all.filter(t => tokens.includes('a' + groupOf(t)));
  const done = showDone ? adDoneList() : [];
  if (!l.length && !done.length && !showEmpty) return '';      // kartu Adaptif pertama tetap tampil walau kosong, supaya posisinya terlihat
  const activeRow = (t, i) => {
    if (risks.has(t)) return `<div class="sr zero" title="Awalan muncul saat scan · 0 solve di kamus · Hindari memicu lagi">
      <div class="rkb">#${i + 1}</div><b class="sn">${esc(t)}</b>
      <span class="rt"><span class="sv">0</span></span>
      <button class="sm" onclick="adDismiss('${t}')" title="Keluarkan dari Adaptif"><span class="ms">close</span></button></div>`;
    const e = endCount(t), tot = startCount(t), rem = Math.max(solvesLeft(t), 0), n = AD.seen[t] || 0, lc = adLast(t);
    const bot = botCount(t, 'sol'), local = WORDS.length && bot !== undefined ? localSolvesLeft(t) : undefined;
    const zero = adGi(t) === -1 && !lc;
    const lastTrigger = isBrutal() && zero;
    return `<div class="sr${lc ? ' lc' : zero ? ' zero' : ''}${local !== undefined && rem > local ? ' bot-high' : ''}" data-si="${i}" title="${stTip(e, rem, tot)} · ${n}×${lc ? ' · Lempar koin' : lastTrigger ? ' · Kesempatan terakhir di Brutal' : ''}">
          <div class="rkb" style="cursor:default">#${i + 1}</div>
          <b class="sn">${t}</b>
          <span class="rt">${strength(e, rem, tot, lastTrigger ? 'trigger' : 'ratio')}<span class="sv adaptive-solve-counts" aria-label="Sisa solve">${sidebarSolveLabel(t, lc ? 0 : rem)}</span></span>
          <button class="sm"${lc ? ' style="visibility:hidden"' : ''} onclick="adDismiss('${t}')" title="Keluarkan dari Adaptif"><span class="ms">close</span></button>
        </div>`;
  };
  const doneRow = (t, i) => {
    const n = AD.seen[t] || 0;
    return `<div class="sr done" data-si="${i}" title="${n}× · ${isBrutal() ? 'Sudah terpakai di Brutal' : 'Sudah terpakai'}">
          <div class="rkb" style="cursor:default">#${i + 1}</div>
          <b class="sn">${t}</b>
          <span class="rt"><span class="sv">${botCount(t, 'sol') === undefined ? '–' : sidebarSolveLabel(t, solvesLeft(t))}</span></span>
          <button class="sm" style="visibility:hidden" tabindex="-1"><span class="ms">close</span></button>
        </div>`;
  };
  const zero = l.filter(t => groupOf(t) === -1).sort((a, b) => Number(risks.has(b)) - Number(risks.has(a)) || Number(adLast(a)) - Number(adLast(b)));
  const rest = l.filter(t => groupOf(t) !== -1);
  const rows = zero.map(activeRow).join('') + done.map((t, i) => doneRow(t, zero.length + i)).join('') + rest.map((t, i) => activeRow(t, zero.length + done.length + i)).join('');
  return `<div class="grp ad${onlyZero ? ' zero-card' : ''}${rows ? '' : ' empty'}" style="--gc:${onlyZero ? AD0C : ADC}"><div class="hd"><div class="rkb"><span class="ms">${onlyZero ? 'whatshot' : 'auto_awesome'}</span></div><span class="nm nmt">${onlyZero ? 'Trap Habis' : 'Adaptif'}</span><span class="gn">${l.length}</span><button class="sm" onclick="openView()" aria-label="Game"><span class="ms">settings</span></button></div>${rows ? `<div class="srl">${rows}</div>` : ''}</div>`;
}
function renderGroups() {
  const L = $('grpList');
  const grpHtml = (g, i) => `
    <div class="grp${g.collapsed ? ' col' : ''}${g.off ? ' off' : ''}" data-gi="${i}" style="--gc:${gcolor(i)}">
      <div class="hd" draggable="true" data-drag="g:${i}:0" style="cursor:pointer" onclick="if(!event.target.closest('button,input,.rkb'))toggleCollapse(${i})">
        <div class="rkb" onclick="editRank(event,'g',${i},0)">#${i + 1}</div>
        <span class="nm nmt${g.name ? '' : ' empty'}"${g.off ? ' data-tip="Dicoret: grup nonaktif"' : ''}>${g.name ? esc(g.name) : 'Tanpa nama'}</span>
        <span class="gn">${g.suffixes.length}</span>
        <button class="sm" onclick="openAddTrap(${i})" aria-label="Tambah trap"><span class="ms">add</span></button>
        <button class="sm" onclick="groupMenu(event,${i})" aria-label="Pengaturan grup"><span class="ms">settings</span></button>
      </div>
      <div class="srl">${g.suffixes.length ? g.suffixes.map((s, si) => {
        if (hiddenTrap(s)) return '';
        const e = endCount(s), tot = startCount(s), rem = solvesLeft(s);
        const done = adDead(s);
        const lastTrigger = !done && isBrutal() && rem <= 0 && adCanSpawn(s) && !BL.has(s) && !capHit(s);
        const bad = !lastTrigger && (tot <= 1 || rem <= 0);
        const tip = done ? 'Sudah terpakai' : stTip(e, rem, tot) + (lastTrigger ? ' · Kesempatan terakhir di Brutal' : '');
        const pin = g.pin && g.pin[s];
        return `<div class="sr${pin ? ' pinned' : ''}${s.length > MAXLEN[GM] ? ' long' : ''}${done ? ' done' : lastTrigger ? ' zero' : ''}" data-si="${si}" title="${pin ? 'Klik lagi: kembali ke #' + (pin.idx + 1) : tip}" onclick="pinSuffix(${i},${si})">
          <div class="rkb" draggable="true" data-drag="s:${i}:${si}" onclick="editRank(event,'s',${i},${si})">#${si + 1}</div>
          <b class="sn">${s}</b>
          <span class="rt">${done ? '' : strength(e, rem, tot, lastTrigger || g.sortMetric?.startsWith('trigger') ? 'trigger' : g.sortMetric?.startsWith('solve') ? 'solve' : g.sortMetric)}<span class="sv${!done && bad ? ' bad' : ''}">${done && botCount(s, 'sol') === undefined ? '–' : sidebarSolveLabel(s, rem)}</span></span>
          <button class="sm" onclick="rowMenu(event,${i},${si})" aria-label="Menu"><span class="ms">more_horiz</span></button>
        </div>`;
      }).join('') : '<span class="status">kosong</span>'}</div>
    </div>`;
  { const lay = adLayout(); let html = '', run = [], first = true;      // blok yang digabung selalu di kotak Adaptif paling atas (sidebar); sisanya mengikuti pengaturan posisi
    const mtoks = lay.filter(t => t[0] !== 'g' && adMerged(t));
    if (mtoks.length) { html += adCard(mtoks, true, mtoks.includes('a-1')); first = false; }
    const flush = () => { if (run.length) { html += adCard(run, first, run.includes('a-1')); first = false; run = []; } };
    lay.forEach(t => { if (t[0] === 'g') { flush(); const k = +t.slice(1); if (GROUPS[k]) html += grpHtml(GROUPS[k], k); } else if (adMerged(t)) { } else run.push(t); });
    flush();
    L.innerHTML = html + (GROUPS.length ? '' : '<div class="status" style="padding:14px;text-align:center">Belum ada grup. Klik + untuk membuat.</div>'); }
  clearTimeout(window.BP2); window.BP2 = setTimeout(banPredRender, 150);
  if (window.updSideHead) updSideHead(); else if (window.updStuck) updStuck();
  updPend();
  const ab = $('btnAd'); if (ab) ab.classList.toggle('on', AD.on);
}

// drag & drop (delegasi, dipasang sekali)
let FIND = { q: '', i: -1 };
function findOpen() { $('findRow').style.display = 'flex'; const f = $('findIn'); f.focus(); f.select(); if (window.updSideHead) updSideHead(); }
function findClose() { $('findRow').style.display = 'none'; $('findIn').value = ''; $('findCnt').textContent = ''; FIND = { q: '', i: -1 }; document.querySelectorAll('.sr.found').forEach(e => e.classList.remove('found')); if (window.updSideHead) updSideHead(); }
function findGo(step) {      // cari akhiran di semua grup (persis dulu, lalu yang mengandung); Enter = hasil berikutnya
  const q = clean($('findIn').value); document.querySelectorAll('.sr.found').forEach(e => e.classList.remove('found'));
  if (!q) { $('findCnt').textContent = ''; FIND = { q: '', i: -1 }; return; }
  const hits = []; GROUPS.forEach((g, gi) => g.suffixes.forEach((s, si) => { if (s === q) hits.push([gi, si, 0]); else if (s.includes(q)) hits.push([gi, si, 1]); }));
  hits.sort((a, b) => a[2] - b[2] || a[0] - b[0] || a[1] - b[1]);
  if (!hits.length) { $('findCnt').textContent = 'Tidak ada'; FIND = { q, i: -1 }; return; }
  FIND.i = FIND.q === q && step ? (FIND.i + 1) % hits.length : 0; FIND.q = q;
  const [gi, si] = hits[FIND.i];
  if (GROUPS[gi].collapsed) { GROUPS[gi].collapsed = false; saveGroups(); renderGroups(); }
  const el = document.querySelector(`.grp[data-gi="${gi}"] .sr[data-si="${si}"]`);
  $('findCnt').textContent = `${FIND.i + 1}/${hits.length} · grup #${gi + 1}`;
  if (el) { el.classList.add('found'); el.scrollIntoView({ block: 'center', behavior: 'smooth' }); }
}
function toggleCollapse(i) { GROUPS[i].collapsed = !GROUPS[i].collapsed; saveGroups(); renderGroups(); }
function collapseAll() {
  const open = GROUPS.some(g => !g.collapsed);          // ada yang terbuka -> lipat semua; kalau sudah terlipat semua -> buka semua
  GROUPS.forEach(g => g.collapsed = open); saveGroups(); renderGroups();
}
function dropAt(e) {
  const t = e.target.closest ? e.target : e.target.parentElement;
  const grp = t.closest('.grp');
  if (!grp) {                                            // jatuh di sela-sela / area kosong: cari grup terdekat dari posisi mouse
    if (DRAG.t !== 'g' || !t.closest('#grpList')) return null;
    const gs = [...$('grpList').querySelectorAll('.grp:not(.ad)')];
    for (const el of gs) { const r = el.getBoundingClientRect(); if (e.clientY < r.top + r.height / 2) return { kind: 'g', gi: +el.dataset.gi, after: false, el }; }
    const last = gs[gs.length - 1]; return last ? { kind: 'g', gi: +last.dataset.gi, after: true, el: last } : null;
  }
  if (grp.classList.contains('ad')) return null;
  const gi = +grp.dataset.gi, half = el => { const r = el.getBoundingClientRect(); return e.clientY > r.top + r.height / 2; };
  if (DRAG.t === 'g') return { kind: 'g', gi, after: half(grp), el: grp };
  const row = t.closest('.sr');
  if (row) {
    const sib = row.parentElement.children, multi = sib.length > 1 && sib[0].offsetTop === sib[1].offsetTop;     // grid dua kolom: kiri/kanan, bukan atas/bawah
    const r = row.getBoundingClientRect();
    return { kind: 's', gi, si: +row.dataset.si, after: multi ? e.clientX > r.left + r.width / 2 : half(row), el: row, h: multi };
  }
  const rows = grp.querySelectorAll('.sr');
  return { kind: 's', gi, end: true, after: !!rows.length, el: rows.length ? rows[rows.length - 1] : grp };
}
(function () {
  const L = $('grpList');
  const wipe = () => L.querySelectorAll('.ind-b,.ind-a,.ind-l,.ind-r').forEach(x => x.classList.remove('ind-b', 'ind-a', 'ind-l', 'ind-r'));
  L.addEventListener('dragstart', e => {
    const h = e.target.closest && e.target.closest('[data-drag]'); if (!h) return;
    const [t, gi, si] = h.dataset.drag.split(':'); DRAG = { t, gi: +gi, si: +si };
    e.dataTransfer.effectAllowed = 'move'; try { e.dataTransfer.setData('text/plain', 'trap'); } catch (_) {}
    const host = h.closest(t === 's' ? '.sr' : '.grp');
    // saat menyeret grup, semua grup dilipat sementara supaya muat satu layar: grup paling bawah gampang dibawa ke paling atas
    setTimeout(() => { host && host.classList.add('dragging'); if (t === 'g') L.classList.add('dragging-g'); }, 0);
  });
  L.addEventListener('dragover', e => {
    if (!DRAG) return;
    const sd = $('sideScroll'), sr = sd.getBoundingClientRect();           // auto-scroll sidebar kalau mouse dekat tepi atas/bawah
    if (e.clientY < sr.top + 70) sd.scrollTop -= 16; else if (e.clientY > sr.bottom - 70) sd.scrollTop += 16;
    const d = dropAt(e); if (!d) return;
    e.preventDefault(); e.dataTransfer.dropEffect = 'move'; wipe(); d.el.classList.add(d.h ? (d.after ? 'ind-r' : 'ind-l') : (d.after ? 'ind-a' : 'ind-b'));
  });
  L.addEventListener('drop', e => {
    if (!DRAG) return; const d = dropAt(e); if (!d) return; e.preventDefault();
    L.classList.remove('dragging-g');
    if (DRAG.t === 'g') {
      if (d.gi !== DRAG.gi) { let pos = d.gi + (d.after ? 1 : 0); const [g] = GROUPS.splice(DRAG.gi, 1); if (pos > DRAG.gi) pos--; GROUPS.splice(pos, 0, g); }
    } else if (DRAG.gi === d.gi) {
      const pos = d.end ? GROUPS[d.gi].suffixes.length : d.si + Number(d.after);
      setSuffixRank(DRAG.gi, DRAG.si, pos + (pos <= DRAG.si ? 1 : 0));
    } else moveSuffixTo(DRAG.gi, DRAG.si, d.gi, d.end ? GROUPS[d.gi].suffixes.length : d.si + Number(d.after));
    DRAG = null; changed();
  });
  L.addEventListener('dragend', () => { DRAG = null; wipe(); L.classList.remove('dragging-g'); L.querySelectorAll('.dragging').forEach(x => x.classList.remove('dragging')); renderGroups(); });
})();
(function () { const s = lsGet('wh_side', null); setSide(s === null ? true : s, false); })();
// lebar sidebar bisa diseret (tersimpan); klik dua kali pada garisnya = kembali ke lebar bawaan
(function () {
  const side = $('side'), grip = $('sideGrip'), KEY = 'wh_sidew';
  if (window.ResizeObserver) new ResizeObserver(() => document.documentElement.style.setProperty('--sidebh', side.offsetHeight + 'px')).observe(side);
  const clampW = w => Math.max(260, Math.min(w, Math.min(760, innerWidth - 340)));
  const mq = matchMedia('(max-width:820px)'), KEYH = 'wh_sideh', clampH = h => Math.max(110, Math.min(h, innerHeight * 0.7));
  const saved = lsGet(KEY, null); if (saved) side.style.width = clampW(saved) + 'px';
  const savedH = lsGet(KEYH, null); if (savedH) { side.style.setProperty('--sideh', clampH(savedH) + 'px'); side.classList.add('sized'); }
  let drag = false;
  grip.addEventListener('pointerdown', e => { drag = true; grip.setPointerCapture(e.pointerId); grip.classList.add('drag'); document.body.style.userSelect = 'none'; });
  grip.addEventListener('pointermove', e => {
    if (!drag) return;
    if (mq.matches) { side.style.setProperty('--sideh', clampH(side.getBoundingClientRect().bottom - e.clientY) + 'px'); side.classList.add('sized'); }
    else side.style.width = clampW(e.clientX - side.getBoundingClientRect().left) + 'px';
  });
  const end = () => { if (!drag) return; drag = false; grip.classList.remove('drag'); document.body.style.userSelect = ''; if (mq.matches) lsSet(KEYH, Math.round(side.getBoundingClientRect().height)); else lsSet(KEY, Math.round(side.getBoundingClientRect().width)); };
  grip.addEventListener('pointerup', end); grip.addEventListener('pointercancel', end);
  grip.addEventListener('dblclick', () => { if (mq.matches) { side.style.removeProperty('--sideh'); side.classList.remove('sized'); try { localStorage.removeItem(KEYH); } catch (e) {} } else { side.style.width = ''; try { localStorage.removeItem(KEY); } catch (e) {} } });
})();
setGM(GM);

function setBase(arr) {
  BASE_RAW = arr;
  if (CLOUD) {
    const rm = new Set(BASEOV.rm); BASE = arr.filter(w => !rm.has(w));
    const have = new Set(BASE); BASEOV.add.forEach(w => { if (!have.has(w)) { BASE.push(w); have.add(w); } });
  } else BASE = arr;
  rebuild();
  if (!$('a').value && !$('b').value) $('out').textContent = BASE.length ? 'Ketik atau scan untuk mencari.' : (CLOUD ? CLOUD.emptyDictMsg() : 'Kamus kosong.');
}
function loadBase() {
  if (CLOUD) return pdGet().then(p => (p && p.words && p.words.length) ? (PDICT = p, p.words) : (PDICT = null, CLOUD.loadDict())).then(setBase).catch(e => { toast('Gagal memuat kamus: ' + ((e && e.message) || e)); $('out').textContent = 'Kamus gagal dimuat. Muat ulang halaman.'; });
  return fetch('words.txt?t=' + Date.now(), { cache: 'no-store' }).then(r => r.text()).then(t => {
    setBase(t.split('\n').map(w => w.trim().toLowerCase()).filter(w => /^[a-z]{2,}$/.test(w)));
  });
}
// mode web: edit kata dikerjakan di sini (tersimpan di akun), bukan dikirim ke Bridge
function cloudEditCustom(rm, add) {
  const rms = new Set(rm), words = CUSTOM.filter(w => !rms.has(w)), have = new Set(words);
  add.forEach(w => { if (/^[a-z]{2,}$/.test(w) && !have.has(w)) { words.push(w); have.add(w); } });
  CUSTOM = words; lsSet('wh_custom_v1', CUSTOM); rebuild();
}
function cloudEditBase(rm, add) {
  const raw = new Set(BASE_RAW), rmS = new Set(BASEOV.rm), addS = new Set(BASEOV.add);
  rm.forEach(w => { addS.delete(w); if (raw.has(w)) rmS.add(w); });
  add.forEach(w => { if (!/^[a-z]{2,}$/.test(w)) return; if (rmS.has(w)) rmS.delete(w); else if (!raw.has(w)) addS.add(w); });
  BASEOV = { rm: [...rmS], add: [...addS] }; lsSet('wh_baseov_v1', BASEOV); setBase(BASE_RAW);
}
loadBase();

// ---------- menu bersih-bersih: saring trap di grupmu menurut jumlah solve, lalu hapus massal ----------
// Kategori (solve = jumlah kata berawalan akhiran itu di kamus): 0 = tidak akan muncul, 1 = diabaikan game,
// 2..maks = trap yang berlaku, di atas maks (default 15) = bukan trap karena solve-nya terlalu banyak.
const cleanFilterDefaults = {cat:-1, grp:-1, len:0, rmin:'', rmax:'', emin:'', emax:'', smin:'', smax:'', remMin:'', remMax:'',
  lsort:'', one:true, hideUnv:false, derived:false, triggerStatus:''};
const CLEAN_FIRST_PAGE = 48, CLEAN_PAGE_SIZE = 120;
const CLN = { ...cleanFilterDefaults, off: new Set(), sk: 'r', sd: 1, show:CLEAN_FIRST_PAGE };       // off = akhiran yang dicentang "jangan diproses"
let cleanViewRows = [], cleanRowsCache = null;
function cleanRows() {
  if (AD.on) answeredScanCount('');
  const key = JSON.stringify([GM,RANKED,CFG.maxSolve,botStatsRevision,CONF,GROUPS.map(g => g.suffixes)]);
  const answers = AD.on ? answeredScans : null;
  if (cleanRowsCache?.key === key && cleanRowsCache.words === ENDC && cleanRowsCache.used === USTART &&
      cleanRowsCache.answers === answers) return cleanRowsCache.rows;
  const rows = [];
  GROUPS.forEach((g, gi) => g.suffixes.forEach(s => {
    if (hiddenTrap(s)) return;
    const tot = startCount(s), rem = Math.max(solvesLeft(s), 0), e = endCount(s);
    rows.push({ s, gi, tot, rem, e, r: rem <= 0 ? Infinity : e / rem, cat: tot === 0 ? 0 : tot === 1 ? 1 : tot <= CFG.maxSolve ? 2 : 3 });
  }));
  cleanRowsCache = {key, words:ENDC, used:USTART, answers, rows};
  return rows;
}
const cleanN = v => (v === '' || v === null || v === undefined || !isFinite(+v)) ? null : +v;
function cleanVis(sort = true) {
  const rmin = cleanN(CLN.rmin), rmax = cleanN(CLN.rmax), emin = cleanN(CLN.emin), emax = cleanN(CLN.emax), smin = cleanN(CLN.smin), smax = cleanN(CLN.smax), remMin = cleanN(CLN.remMin), remMax = cleanN(CLN.remMax), q = DISC.q.trim().toLowerCase();
  const groups = CLN.derived || CLN.lsort === 'derived' ? new Set(GROUPS.flatMap(g => g.suffixes)) : null;
  const vis = cleanRows().filter(r => (typeof CLN.cat === 'number' ? CLN.cat < 0 || r.cat === CLN.cat : trapSolveStatus(r.s) === CLN.cat) && (CLN.grp < 0 || r.gi === CLN.grp) && (!CLN.len || r.s.length === CLN.len) && (!q || r.s.includes(q))
    && (!CLN.triggerStatus || trapTriggerStatus(r.s) === CLN.triggerStatus) && (CLN.one || r.tot !== 1) && (!CLN.hideUnv || CONF[r.s] > 0) && (!CLN.derived || discFrom(r,groups))
    && (remMin === null || r.rem >= remMin) && (remMax === null || r.rem <= remMax)
    && (rmin === null || r.r >= rmin) && (rmax === null || r.r < rmax) && (emin === null || r.e >= emin) && (emax === null || r.e <= emax) && (smin === null || r.tot >= smin) && (smax === null || r.tot <= smax));
  if (!sort) return vis;
  const metric = Object.hasOwn(TRAP_METRIC_LABELS,CLN.sk);
  const val = r => metric ? trapMetricValue(r,CLN.sk) : CLN.sk === 'w' ? r.s : CLN.sk === 'g' ? r.gi : CLN.sk === 'e' ? r.e : CLN.sk === 's' ? r.tot : r.r;
  vis.sort((a, b) => discLengthOrder(a,b,CLN.lsort,groups) || compareTrapValues(val(a),val(b),CLN.sd) ||
    a.gi - b.gi || (a.s < b.s ? -1 : a.s > b.s ? 1 : 0));
  return vis;
}
function cleanResetPage() {
  CLN.show = CLEAN_FIRST_PAGE;
  $('disc').scrollTop = 0;
}
function openClean() {
  cleanResetPage();
  DISC.tab = 'mine';
  DISC.q = '';
  setView('disc',false,true);
}
function closeClean() { if (DISC.tab === 'mine' && $('discModal').style.display === 'flex') setView('search'); }
function cleanSort(k) { cleanResetPage(); CLN.lsort = ''; cleanFiltUi(); if (CLN.sk === k) CLN.sd = -CLN.sd; else { CLN.sk = k; CLN.sd = (k === 'g' || k === 'r' || k === 'w') ? 1 : -1; } cleanRender(); }
function cleanSet(k, v) { cleanResetPage(); CLN[k] = k === 'cat' ? (/^-?\d+$/.test(v) ? +v : v) : k === 'grp' || k === 'len' ? +v : ['one','hideUnv','derived'].includes(k) ? v === 'true' : v; CLN.off = new Set(); { const _s = $('clnFilters').querySelector('.azsum'); if (_s) _s.innerHTML = Object.keys(cleanFilterDefaults).some(key=>CLN[key] !== cleanFilterDefaults[key]) ? '<b class="azreset" data-tip="Klik untuk kembali ke default" onclick="event.stopPropagation();cleanPreset(\'reset\')">Aktif</b>' : 'Default'; } cleanRender(); }
function cleanPreset(p) {
  cleanResetPage();
  if (p === 'reset') Object.assign(CLN,cleanFilterDefaults);
  else if (p === 'rasio') { CLN.rmax = String(CFG.trap); CLN.rmin = ''; }
  else if (p === 'akhir') { CLN.emax = String(Math.max(1, CFG.minEnd - 1)); CLN.emin = ''; }
  else if (p === 'solve') { CLN.smax = '1'; CLN.smin = ''; }
  CLN.off = new Set(); cleanFiltUi(); cleanRender();
}
function cleanFilterHeading() {
  const active = Object.keys(cleanFilterDefaults).some(key => CLN[key] !== cleanFilterDefaults[key]);
  return `<button type="button" class="azacc${CLN.fOpen ? ' open' : ''}" aria-expanded="${CLN.fOpen}" onclick="cleanFTog()"><span class="ms">tune</span><span>Filter</span><span class="azsum">${active ? '<b class="azreset" data-tip="Klik untuk kembali ke default" onclick="event.stopPropagation();cleanPreset(\'reset\')">Aktif</b>' : 'Default'}</span><span class="ms ch">expand_more</span></button>`;
}
function cleanFiltUi() {
  if (!CLN.fOpen) {
    $('clnFilters').innerHTML = cleanFilterHeading();
    return;
  }
  const cnt = [0, 0, 0, 0], statusCounts = {incomplete:0, complete:0, unchecked:0};
  for (const row of cleanRows()) {
    cnt[row.cat]++;
    statusCounts[trapSolveStatus(row.s)]++;
  }
  const statusOptions = Object.entries(SOLVE_STATUS_LABELS).map(([key,label]) =>
    [key, `${label} (${statusCounts[key].toLocaleString('id-ID')})`]);
  const sel = (t, k, opts, cur) => `<label>${t}<select class="num${opts.some(o => o[2]) ? ' gcol' : ''}" onchange="cleanSet('${k}',this.value)">${opts.map(([v, n, c]) => `<option value="${v}"${c ? ` data-c="${c}"` : ''}${String(cur) === String(v) ? ' selected' : ''}>${n}</option>`).join('')}</select></label>`;
  const inp = (t, k, ph) => `<label>${t}<input class="num" type="number" step="any" placeholder="${ph}" value="${esc(String(CLN[k]))}" oninput="cleanSet('${k}',this.value)"></label>`;
  const rg1 = (lab, k, ph) => `<span class="rf"><b>${lab}</b><input type="number" step="any" placeholder="${ph}" value="${esc(String(CLN[k]))}" oninput="cleanSet('${k}',this.value)"></span>`;
  const rg = (t, k1, p1, k2, p2) => `<label class="lr">${t}<span class="rng">${rg1('Min', k1, p1)}<i></i>${rg1('Maks', k2, p2)}</span></label>`;
  const lens = [[0, 'Semua']]; for (let L = 2; L <= MAXABS[GM]; L++) lens.push([L, L + ' huruf', TRC[L]]);
  const fbody = `<div class="frow">${sel('Kategori', 'cat', [[-1, 'Semua'], [0, `0 solve (${cnt[0]})`], [1, `1 solve (${cnt[1]})`], [2, `Valid (${cnt[2]})`], [3, `Terlalu banyak (${cnt[3]})`], ...statusOptions], CLN.cat)}${sel('Grup', 'grp', [[-1, 'Semua'], ...GROUPS.map((g, k) => [k, `#${k + 1}${g.name ? ' ' + esc(g.name) : ''}`, gcolor(k)])], CLN.grp)}${sel('Panjang', 'len', lens, CLN.len)}${sel('Urutkan','lsort',[['','Sesuai kolom'],['short','Terpendek dulu'],['long','Terpanjang dulu'],['derived','Turunan dulu']],CLN.lsort)}</div>
    <div class="frow">${sel('Solve 1','one',[[true,'Tampilkan'],[false,'Sembunyikan']],CLN.one)}
    ${sel('Belum Terverifikasi','hideUnv',[[false,'Perlihatkan'],[true,'Sembunyikan']],CLN.hideUnv)}
    ${sel('Asal','derived',[[false,'Semua'],[true,'Turunan trapku']],CLN.derived)}
    ${sel('Status Trigger','triggerStatus',[['','Semua'],...Object.entries(TRIGGER_STATUS_LABELS)],CLN.triggerStatus)}</div>
    <div class="frow">${rg('Rasio', 'rmin', '0', 'rmax', String(CFG.trap))}${rg('Akhiran', 'emin', '0', 'emax', '∞')}${rg('Solve', 'smin', '0', 'smax', '∞')}${rg('Sisa Solve', 'remMin', '0', 'remMax', '∞')}</div>`;
  $('clnFilters').innerHTML = cleanFilterHeading() + `<div class="cfbody">${fbody}</div>`;
  $('clnFilters').querySelectorAll('select.gcol').forEach(gcolSync);
}
function cleanRender(vis = cleanVis(), selectionOnly = false) {
  cleanViewRows = vis;
  const tabCount = $('discMineCount');
  if (tabCount) tabCount.textContent = vis.length.toLocaleString('id-ID');
  const sel = vis.filter(r => !CLN.off.has(r.s)), tone = ['#ff5f7e', '#ffcc44', '#22c55e', '#7b8094'];
  $('clnWhere').textContent = '';
  { const th = $('clnTrapTh'); if (th) { th.classList.toggle('on', CLN.sk === 'w'); th.innerHTML = 'Trap' + (CLN.sk === 'w' ? `<span class="ms">${CLN.sd > 0 ? 'arrow_upward' : 'arrow_downward'}</span>` : ''); } }
  $('clnCols').innerHTML = [['g', 'Grup'], ['e', 'Trigger'], ['s', 'Solve'], ['r', 'Rasio']].map(([k, t]) => k === 'e' || k === 's' ?
    trapMetricHead(t,{key:CLN.sk,dir:CLN.sd},'cleanSort','cth cr cln-col-' + k) : `<button class="cth cr cln-col-${k}${CLN.sk === k ? ' on' : ''}" onclick="cleanSort('${k}')">${CLN.sk === k ? `<span class="ms" aria-hidden="true">${CLN.sd > 0 ? 'arrow_upward' : 'arrow_downward'}</span>` : ''}<span class="sort-label">${t}</span></button>`).join('') + '<span class="clean-action-head table-action-heading">Aksi</span>';
  $('clnStats').textContent = `${vis.length.toLocaleString('id-ID')} trap cocok · ${sel.length.toLocaleString('id-ID')} dipilih`;
  if (!selectionOnly) {
    const mlog = Math.log1p(vis.reduce((max,r) => Number.isFinite(r.r) ? Math.max(max,r.r) : max,1));
    const list = $('clnList');
    const row = r => `<div class="crow${CLN.open === r.s ? ' open' : ''}" data-trap="${r.s}" onclick="cleanTog('${r.s}')"><input type="checkbox" ${CLN.off.has(r.s) ? '' : 'checked'} onchange="cleanTick('${r.s}', this.checked)" onclick="event.stopPropagation()">
        <b>${r.s}</b><span class="clean-group"><span class="clean-group-number" aria-hidden="true" style="--gc:${gcolor(r.gi)}">#${r.gi + 1}<span class="clean-group-name">${GROUPS[r.gi]?.name ? ' ' + esc(GROUPS[r.gi].name) : ''}</span></span><select class="gsel gcol gcoln cgs" style="--gc:${gcolor(r.gi)};--chev:${chevOf(gcolor(r.gi))}" title="Pindah ke grup" aria-label="Pindah ke grup" onfocus="cleanGroupOptions(this)" onpointerdown="cleanGroupOptions(this)" onchange="cleanMoveOne('${r.s}',this.value)" onclick="event.stopPropagation()"><option value="${r.gi}">#${r.gi + 1}${GROUPS[r.gi]?.name ? ' ' + esc(GROUPS[r.gi].name) : ''}</option></select></span><span class="bd cr cln-col-e">${trapCountLabel(r.s,'trig')}</span><span class="bd cr" style="color:${tone[r.cat]}">${trapCountLabel(r.s,'sol','Sisa solve: ' + r.rem + '/' + r.tot)}</span><span class="rcw cln-col-r"><span class="rv">${fmtR(r.r)}</span><span class="rbar">${discSignal(r.r, mlog)}</span></span>${inboxSolveButton(`queueInboxSolve(['${r.s}'])`,'','trap-row-square')}</div>${CLN.open === r.s ? cleanDetail(r.s) : ''}`;
    let shown = Math.min(vis.length,CLN.show);
    list.innerHTML = vis.length ? vis.slice(0,shown).map(row).join('') : '<div class="more">Tidak ada trap dengan filter ini.</div>';
    if (shown < vis.length) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'more clean-list-more';
      const updateLabel = () => {
        button.textContent = '+' + (vis.length - shown).toLocaleString('id-ID') + ' · tampilkan';
      };
      updateLabel();
      button.addEventListener('click', () => {
        const end = Math.min(shown + CLEAN_PAGE_SIZE,vis.length);
        const batch = vis.slice(shown,end);
        const previous = button.previousElementSibling;
        button.insertAdjacentHTML('beforebegin',batch.map(row).join(''));
        if (button === document.activeElement) previous.nextElementSibling.querySelector('input').focus({preventScroll:true});
        shown = CLN.show = end;
        if (shown < vis.length) updateLabel();
        else button.remove();
        if (CLN.open && batch.some(r => r.s === CLN.open)) cleanFitDet();
      });
      list.append(button);
    }
    if (CLN.open) cleanFitDet();
  }
  $('clnAll').checked = vis.length > 0 && sel.length === vis.length; $('clnAll').indeterminate = sel.length > 0 && sel.length < vis.length;
  $('clnSelN').textContent = `(${sel.length}/${vis.length})`;
  const mg = $('clnMoveG'), keep = mg.value;
  if (!selectionOnly) {
    mg.innerHTML = '<option value="">Pilih Grup</option>' + GROUPS.map((g, k) => `<option value="${k}" data-c="${gcolor(k)}">#${k + 1}${g.name ? ' ' + esc(g.name) : ''}</option>`).join('') + '<option value="new">＋ Grup Baru</option>';
    if ([...mg.options].some(o => o.value === keep)) mg.value = keep;
    gcolSync(mg);
  }
  const copy = $('clnCopy');
  copy.disabled = !sel.length;
  setBotCopyLabel(copy,kbCopyPageLabel(trapClipboardState('mine',sel.map(row=>row.s)).index,Math.ceil(sel.length / 5)));
  $('clnQueueSolve').disabled = !sel.length;
  $('clnApply').innerHTML = '<span class="ms">delete</span>'; $('clnApply').setAttribute('data-tip', `Hapus ${sel.length} trap`); $('clnApply').disabled = !sel.length;
  $('clnMove').disabled = !sel.length || !mg.value; $('clnMove').innerHTML = '<span class="ms">drive_file_move</span>'; $('clnMove').setAttribute('data-tip', `Pindahkan ${sel.length} trap ke grup tujuan`);
}
const CLN_OPEN_INIT = (CLN.open = CLN.open || '');
CLN.fOpen = !!lsGet('wh_clnf', false);
function discGroupOptions(select) {
  if (select.options.length > 1) return;
  const assigned = select.value;
  select.replaceChildren(new Option('Tanpa Grup', ''), ...GROUPS.map((g, i) => {
    const opt = new Option(`#${i + 1}${g.name ? ' ' + g.name : ''}`, String(i));
    opt.dataset.c = gcolor(i);
    return opt;
  }), new Option('+ Grup Baru', 'new'));
  select.value = assigned;
}
function cleanGroupOptions(select) {
  if (select.options.length > 1) return;
  const assigned = select.value;
  select.replaceChildren(...GROUPS.map((g,i) => new Option(`#${i + 1}${g.name ? ' ' + g.name : ''}`,i)),new Option('+ Grup Baru','new'));
  select.value = assigned;
}
function cleanFTog() { CLN.fOpen = !CLN.fOpen; lsSet('wh_clnf', CLN.fOpen); cleanFiltUi(); }
function cleanTog(t) {
  const find = () => document.querySelector(`#clnList .crow[data-trap="${t}"]`);
  keepAnchor(find, () => {
    $('clnList').querySelector('.cdet')?.remove();
    $('clnList').querySelector('.crow.open')?.classList.remove('open');
    CLN.open = CLN.open === t ? '' : t;
    if (!CLN.open) return;
    const row = find();
    row.classList.add('open');
    row.insertAdjacentHTML('afterend',cleanDetail(t));
    cleanFitDet();
  });
}
function cleanDetail(t) { return `<div class="cdet">${blDetail(t, 1).replace(/^<tr class="bldet"><td colspan="1">/, '').replace(/<\/td><\/tr>$/, '').replace(/blGoSearch\(/g, 'cleanGoSearch(')}</div>`; }
function cleanGoSearch(t, m) { closeClean(); if (m === 'end') discOpenEnd(t); else discOpen(t); }
function cleanFitDet() { if (typeof blFitDet === 'function') blFitDet(); }
function cleanTick(s, on) { on ? CLN.off.delete(s) : CLN.off.add(s); cleanRender(cleanViewRows,true); }
function cleanPicked() { return cleanVis().filter(row => !CLN.off.has(row.s)).map(row => row.s); }
function cleanAll(on) {
  CLN.off = on ? new Set() : new Set(cleanViewRows.map(r => r.s));
  $('clnList').querySelectorAll('.crow > input[type=checkbox]').forEach(input => { input.checked = on; });
  cleanRender(cleanViewRows,true);
}
// hapus akhiran dari preset aktif; bisa diurungkan dengan Ctrl+Z (disimpan di riwayat yang sama dengan kata terpakai)
function removeSuffixes(rm, dropEmpty) {
  const set = new Set(rm), before = JSON.parse(JSON.stringify(GROUPS));
  GROUPS.forEach(g => g.suffixes = g.suffixes.filter(s => !set.has(s)));
  if (dropEmpty) setGroups(GROUPS.filter(g => g.suffixes.length));
  USED_UNDO.push({ cleanup: { mode: GM, pid: PRE[GM].active, before, after: JSON.parse(JSON.stringify(GROUPS)) } }); USED_REDO.length = 0;
  changed(); cleanRender();
}
function cleanDropEmpty() {      // hapus semua grup yang kosong, bisa diurungkan (Ctrl+Z)
  const n = GROUPS.filter(g => !g.suffixes.length).length; if (!n) { toast('Tidak ada grup kosong'); return; }
  const before = JSON.parse(JSON.stringify(GROUPS)); setGroups(GROUPS.filter(g => g.suffixes.length));
  USED_UNDO.push({ cleanup: { mode: GM, pid: PRE[GM].active, before, after: JSON.parse(JSON.stringify(GROUPS)) } }); USED_REDO.length = 0;
  changed(); CLN.off = new Set(); cleanFiltUi(); cleanRender(); toast(`${n} grup kosong dihapus`);
}
function cleanMoveOne(s, v) {      // pindahkan satu trap ke grup lain lewat dropdown di barisnya (bisa diurungkan)
  if (placeTrapsInGroup([s], v)) { cleanFiltUi(); cleanRender(); }
}
async function cleanApply() {
  const rm = cleanVis().filter(r => !CLN.off.has(r.s)).map(r => r.s);
  if (!rm.length) return;
  if (!await window.whConfirm(`Hapus ${rm.length} akhiran dari preset “${activePreset(GM).name}”?\n(Bisa diurungkan dengan Ctrl+Z)`)) return;
  removeSuffixes(rm, false); CLN.off = new Set(); cleanFiltUi(); cleanRender(); toast(`${rm.length} akhiran dihapus`);
}
function cleanMove() {          // pindahkan semua trap yang dipilih ke satu grup (satu akhiran hanya di satu grup)
  const mv = cleanVis().filter(r => !CLN.off.has(r.s)).map(r => r.s), v = $('clnMoveG').value; if (!mv.length || v === '') return;
  if (placeTrapsInGroup(mv, v)) {
    $('clnMoveG').value = '';
    CLN.off = new Set(); cleanFiltUi(); cleanRender();
  } else toast('Trap yang dipilih sudah berada di grup tujuan.');
}
function cleanMoveTarget() {
  const select = $('clnMoveG');
  const hasSelection = cleanVis().some(row => !CLN.off.has(row.s));
  $('clnMove').disabled = !select.value || !hasSelection;
  if (select.value === 'new' && hasSelection) cleanMove();
}
function cleanOne(s) { removeSuffixes([s], false); toast(`“${s}” dihapus`); }
function restoreGroups(c, which) {
  const P = PRE[c.mode].list.find(p => p.id === c.pid);
  if (!P) { toast('Preset-nya sudah dihapus'); return false; }
  P.groups = JSON.parse(JSON.stringify(c[which]));
  if (c.mode === GM && PRE[GM].active === c.pid) GROUPS = GSTORE[GM];
  saveGroups(); renderPresetBar(); renderGroups(); search(); refreshDisc(); cleanRender();
  return true;
}

// ---------- Eksplor trap: tabel trap-ku + kandidat baru dari kamus (rasio = akhir ÷ awal) ----------
const DISC = { tab: 'mine', q: '', key: 'r', dir: -1, len: 0, fOpen: !!lsGet('wh_discf', false), lsort: '', minE: CFG.minEnd, maxE: Infinity, minS: 0, maxS: 5, rmin: 0, rmax: Infinity, derived: false, one: false, solveStatus:'', triggerStatus:'', hideUnv: !!lsGet('wh_hideunv', false), open: '', show: 120 };
const DTIERS = [
  { min: 100, c: 'var(--t4)', n: 'Sangat Kuat', r: '100 ke atas' },
  { min: 30,  c: 'var(--t3)', n: 'Kuat',        r: '30 sampai 100' },
  { min: 10,  c: 'var(--t2)', n: 'Cukup Kuat',   r: '10 sampai 30' },
  { min: 1,   c: 'var(--t1)', n: 'Seimbang',      r: '1 sampai 10' },
  { min: 0,   c: 'var(--t0)', n: 'Aman',          r: 'di bawah 1' },
];
const dTier = r => DTIERS.find(t => r >= t.min) || DTIERS[4];
document.addEventListener('click', event => {
  if (!event.target.closest) return;
  const profile = document.querySelector('#msprModal .profile-filter[open]');
  if (profile && !profile.contains(event.target) && !event.target.closest('#ctx,.selmenu')) profile.open = false;
  if (CLN.fOpen && DISC.tab === 'mine' && $('discModal').style.display === 'flex' && !event.composedPath().some(node => node.matches?.('#clnFilters,.selmenu,#ctx'))) cleanFTog();
});
function discSignal(ratio, maxLog) {
  const fill = ratio === Infinity ? 1 : Math.min(1, Math.log1p(ratio) / maxLog);
  const bars = Array.from({ length: 4 }, (_, i) => {
    const x = i * 5, fraction = Math.max(0, Math.min(1, fill * 4 - i));
    return `<rect x="${x}" y="1" width="3" height="9" opacity=".2"/><rect x="${x}" y="1" width="${3 * fraction}" height="9"/>`;
  }).join('');
  return `<svg class="disc-signal" viewBox="0 0 19 10" width="24" height="13" fill="currentColor" style="color:${dTier(ratio).c}" role="img" aria-label="${dTier(ratio).n}"><title>${dTier(ratio).n}</title>${bars}</svg>`;
}
const discRatioFormat = new Intl.NumberFormat('id-ID',{maximumFractionDigits:1});
const fmtR = r => r === Infinity ? '∞' : discRatioFormat.format(r >= 100 ? Math.round(r) : r);
function refreshDisc() { const c = document.body.classList; if (c.contains('v-kb')) kbRefresh(); if ($('discModal').style.display === 'flex') renderDisc(); }
function setView(v, quiet, forceMine = false) {
  const d = v === 'disc', b = v === 'db', k = v === 'kb', page = b || k, want = d ? '#eksplor' : b ? '#database' : k ? '#kata-baru' : '';
  if (!quiet && (want !== hashView() || (history.state && history.state.modal))) {
    const url = want || location.pathname + location.search;
    history.pushState(null, '', url);       // entri popup (kalau ada) tetap di riwayat, jadi Back kembali ke popup itu
    if (window.modalReplaced) modalReplaced();
  }
  document.body.classList.toggle('v-disc', page); document.body.classList.toggle('v-db', b); document.body.classList.toggle('v-kb', k); $('discBack').style.display = page ? '' : 'none';
  $('out').style.display = page ? 'none' : ''; $('discModal').style.display = d ? 'flex' : 'none'; $('dbpage').style.display = b ? '' : 'none'; $('kb').style.display = k ? '' : 'none';
  if (d) { if (!forceMine && !GROUPS.some(g => g.suffixes.length)) DISC.tab = 'cand'; renderDisc(); }   // belum punya trap -> langsung ke kandidat
  if (b) dbRender();
  if (k) kbOpen();
  updSideBtn();
  const vname = d ? 'disc' : b ? 'db' : k ? 'kb' : 'search';
  if (vname !== LASTVIEW) { LASTVIEW = vname; if (page) setSide(false, false); else { const sv = lsGet('wh_side', null); setSide(sv === null ? true : sv, false); } }   // halaman selain pencarian: sidebar tertutup dulu, tetap bisa dibuka
}
function discGrp(s, v) {
  if (v === '') { GROUPS.forEach(g => g.suffixes = g.suffixes.filter(x => x !== s)); changed(); toast(`“${s}” dilepas dari grup`); }
  else discAdd(s, v);
}
function discToggle(s) { keepAnchor(() => [...document.querySelectorAll('#disc tr.drt')].find(x => x.dataset.s === s), () => discToggle0(s)); }
function discToggle0(s) {
  const was = DISC.open; DISC.open = was === s ? '' : s;
  const tb = document.querySelector('.dtable tbody'); if (!tb) return renderDisc();
  tb.querySelectorAll('tr.drow').forEach(e => e.remove()); tb.querySelectorAll('tr.open').forEach(e => e.classList.remove('open'));
  if (!DISC.open) return;
  const tr = [...tb.querySelectorAll('tr.drt')].find(x => x.dataset.s === s), d = DISC.rowMap && DISC.rowMap.get(s);
  if (!tr || !d) return renderDisc();
  tr.classList.add('open'); tr.insertAdjacentHTML('afterend', discDetail(d)); discFit();
}
async function discDel(s) {
  if (!await window.whConfirm(`Yakin hapus “${s}” dari grup trap?`)) return;
  GROUPS.forEach(g => g.suffixes = g.suffixes.filter(x => x !== s)); changed(); toast(`“${s}” dihapus dari grup`);
}
function discFrom(d, groups) {
  if (d.from !== undefined) return d.from;
  for (let start = 1; start < d.s.length; start++) {
    const suffix = d.s.slice(start);
    if (groups ? groups.has(suffix) : GROUPS.some(g => g.suffixes.includes(suffix))) return (d.from = suffix);
  }
  return (d.from = '');
}
function discDetail(d) {
  const t = dTier(d.r), g = d.gi >= 0 ? GROUPS[d.gi] : null, used0 = [...used].filter(w => w.startsWith(d.s) && w !== d.s).length;
  const starts = [], ends = [];
  for (const w of WORDS) { if (w === d.s) continue; if (w.startsWith(d.s)) starts.push(w); if (w.endsWith(d.s)) ends.push(w); }
  ends.sort((a, b) => a.length - b.length || a.localeCompare(b)); starts.sort();
  const SMd = getSM(), mcn = new Map(starts.map(w => [w, used.has(w) ? 0 : allMatches(w, SMd).length]));
  starts.sort((a, b) => (mcn.get(b) - mcn.get(a)) || (a < b ? -1 : 1));      // jawaban yang bisa menjebak balik dulu, baru yang lain
  const pl = d.s.length, sTip = (s) => { const e = endCount(s), rem = Math.max(solvesLeft(s), 0); return { t: stTip(e, rem, startCount(s)), c: SIG4[cls4(tier(e, rem))] }; };
  const dtp = sTip(d.s);
  const chip = (w, u) => `<span class="dw dwc${u ? ' u' : ''}" onclick="wdOpen('${w}')" data-tip="${esc(dtp.t + (u ? '\nSudah terpakai' : ''))}" data-tipc="${dtp.c}">${w.slice(0, w.length - pl)}<b class="dgr">${w.slice(w.length - pl)}</b></span>`, CAP = 90;
  const ans = (w, u) => {
    const ms = u ? [] : allMatches(w, SMd), nw = w.length;
    const pre = `<b class="dgr">${w.slice(0, pl)}</b>`;
    if (!ms.length) return `<span class="dw dwc${u ? ' u' : ''}" onclick="wdOpen('${w}')" data-tip="${esc(dtp.t + '\n' + (u ? USED_TIP : 'Tidak menjebakmu balik'))}" data-tipc="${dtp.c}">${pre}${w.slice(pl)}</span>`;
    const byLen = {}; ms.forEach(m => { byLen[m.suf.length] = m; });
    const Ls = Object.keys(byLen).map(Number).sort((x, y) => x - y), maxL = Ls[Ls.length - 1];
    let out = '', run = '', cur = '', curU = '';
    const flush = () => { if (!run) return; out += cur ? `<span class="${curU ? 'tg ul' : 'tg'}" style="color:${cur}${curU ? ';--uc:' + curU : ''}">${run}</span>` : run; run = ''; };
    for (let i = pl; i < nw; i++) { const d = nw - i, L = Ls.find(x => x >= d), c = L ? gcolor(byLen[L].gi) : '', ul = L && Ls.length > 1 ? gcolor(byLen[maxL].gi) : ''; if (c !== cur || ul !== curU) { flush(); cur = c; curU = ul; } run += w[i]; }
    flush();
    const best = ms.map(m => ({ m, s: sTip(m.suf), r: endCount(m.suf) / Math.max(solvesLeft(m.suf), 0.5) })).sort((a, b) => b.r - a.r)[0];
    const tip = best.s.t + '\nMenjebakmu balik: ' + ms.map(m => `${m.suf} (${m.gi < 0 ? 'Adaptif' : '#' + (m.gi + 1)})`).join(' · ');
    return `<span class="dw dwc" onclick="wdOpen('${w}')" data-tip="${esc(tip)}" data-tipc="${best.s.c}">${pre}${out}</span>`;
  };
  const st = (k, v, c) => `<div class="dst"><small>${k}</small><b${c ? ` style="color:${c}"` : ''}>${v}</b></div>`;
  return `<tr class="drow"><td colspan="7"><div class="dbox">
    <div class="dbh"><span class="dtier" style="color:${t.c}">${t.n}</span>
      ${discFrom(d) ? `<small class="dfrom" style="color:var(--mute);font-size:12px;margin-left:10px">Turunan dari ${discFrom(d)}</small>` : ''}<span class="dbsbw">${inboxSolveButton(`queueInboxSolve(['${d.s}'])`,'Solve','dbsb')}<button class="dbsb" onclick="discOpenSearch('${d.s}')" data-tip="Cari kata berawalan ${d.s}"><span class="ms">search</span> Awalan</button><button class="dbsb" onclick="discOpenEnd('${d.s}')" data-tip="Cari kata berakhiran ${d.s}"><span class="ms">search</span> Akhiran</button></span></div>
    <div class="dcols"><div><div class="dlab">Jawaban Lawan (${starts.length})</div><div class="dws" data-s="${d.s}" data-k="start" data-total="${starts.length}"${DEXP.has(d.s + '|start') ? ' data-open="1"' : ''}>${starts.slice(0, DEXP.has(d.s + '|start') ? 1500 : CAP).map(w => ans(w, used.has(w))).join('') || '<span class="muted">tidak ada</span>'}</div>
    </div><div><div class="dlab">Kata Pemicu (${ends.length.toLocaleString('id-ID')})</div><div class="dws" data-s="${d.s}" data-k="end" data-total="${ends.length}"${DEXP.has(d.s + '|end') ? ' data-open="1"' : ''}>${ends.slice(0, DEXP.has(d.s + '|end') ? 1500 : CAP).map(w => chip(w, used.has(w))).join('')}</div></div></div>
  </div></td></tr>`;
}
function discOpenSearch(s) { discOpen(s); }
function discOpenEnd(s) { setView('search'); setMode('end'); $('b').value = s; $('a').value = ''; search(); }
const DEXP = new Set();
function discExpand(sfx, kind, on) {
  const k = sfx + '|' + kind; on ? DEXP.add(k) : DEXP.delete(k);
  const tb = document.querySelector('.dtable tbody'), d = DISC.rowMap && DISC.rowMap.get(sfx), tr = tb && [...tb.querySelectorAll('tr.drt')].find(x => x.dataset.s === sfx);
  if (!tr || !d) return renderDisc();
  keepAnchor(() => tr, () => { tb.querySelectorAll('tr.drow').forEach(e => e.remove()); tr.insertAdjacentHTML('afterend', discDetail(d)); discFit(); });
}
function discFit() {
  const table = $('disc').querySelector('.dtable');
  const detail = table?.querySelector('.drow>td');
  if (detail) detail.colSpan = [...table.tHead.rows[0].cells].filter(cell => getComputedStyle(cell).display !== 'none').length;
  document.querySelectorAll('.dws[data-s]').forEach(box => {
    const chips = [...box.querySelectorAll('.dw')], total = +box.dataset.total, sfx = box.dataset.s, kind = box.dataset.k;
    box.querySelectorAll('.dmore').forEach(e => e.remove()); chips.forEach(c => c.style.display = '');
    if (box.dataset.open) { const less = document.createElement('span'); less.className = 'dmore'; less.textContent = 'Sembunyikan'; less.onclick = e => { e.stopPropagation(); discExpand(sfx, kind, false); }; box.appendChild(less); return; }
    if (!chips.length) return;
    const tops = chips.map(c => c.offsetTop), rows = [...new Set(tops)], lim = rows[Math.min(2, rows.length - 1)], h = chips[0].offsetHeight;
    const keep = tops.map(t => t <= lim);
    chips.forEach((c, i) => { if (!keep[i]) c.style.display = 'none'; });
    let n = keep.filter(Boolean).length;
    if (total - n <= 0) return;
    const more = document.createElement('span'); more.className = 'dmore';
    more.onclick = e => { e.stopPropagation(); discExpand(sfx, kind, true); };
    box.appendChild(more);
    const upd = () => more.textContent = `+${(total - n).toLocaleString('id-ID')}`;
    upd(); while (n > 1 && more.offsetTop > lim + h / 2) { chips[--n].style.display = 'none'; upd(); }
  });
}
addEventListener('resize', () => discFit());
function discOpen(s) { setView('search'); setMode('start'); $('a').value = s; $('b').value = ''; search(); }
function stuckSync() {      // tandai header lengket yang sedang menempel supaya sudutnya jadi kotak
  const m = document.querySelector('main'); if (!m) return; const top = m.getBoundingClientRect().top;
  document.querySelectorAll('.dsticky').forEach(s => s.classList.toggle('stuck', m.scrollTop > 2 && s.getBoundingClientRect().top <= top + 1.5));
}
(function () { const m = document.querySelector('main'); if (m) m.addEventListener('scroll', stuckSync, { passive: true }); addEventListener('resize', stuckSync); })();
const stickyHeaderObservers = new WeakMap();
function fitSh(el) {
  sideGuard();      // tinggi header lengket selalu terukur ulang (tab/pencarian bisa membungkus), supaya header tabel tidak menyisakan celah
  const stk = el.querySelector('.dsticky'); if (!stk) return;
  const set = () => { el.style.setProperty('--sh', stk.offsetHeight + 'px'); stuckSync(); }; set();
  if (window.ResizeObserver) {
    stickyHeaderObservers.get(el)?.disconnect();
    const observer = new ResizeObserver(set);
    observer.observe(stk);
    stickyHeaderObservers.set(el,observer);
  }
}
function dbulkCol(sel) {
  DISC.bulkG = sel.value;
  sel.style.setProperty('--gc', sel.selectedOptions[0].dataset.c || 'var(--mute)');
  sel.style.setProperty('--chev', chevOf(sel.selectedOptions[0].dataset.c || '#858b98'));
  $('discBulkAddBtn').disabled = !sel.value || !DISC.sel.size;
}
function discFTog() { DISC.fOpen = !DISC.fOpen; lsSet('wh_discf', DISC.fOpen); renderDisc(); }
function discFReset() { Object.assign(DISC, { len: 0, lsort: '', minE: CFG.minEnd, maxE: Infinity, minS: 0, maxS: 5, rmin: 0, rmax: Infinity, one: false, hideUnv: false, derived: false, solveStatus:'', triggerStatus:'', show: 120 }); lsSet('wh_hideunv', false); renderDisc(); }
function discSet(k, v) { DISC[k] = v; DISC.show = 50; renderDisc(); }
function discRg(k, v, d) { v = String(v).trim(); DISC[k] = v === '' || !isFinite(+v) ? d : Math.max(0, +v); DISC.show = 50; renderDisc(); }
function discTab(t) { cleanResetPage(); DISC.tab = t; DISC.show = 50; renderDisc(); }
function discQ(v) { CLN.show = CLEAN_FIRST_PAGE; DISC.q = v; DISC.show = 50; renderDisc('dq'); }
function discSort(k) { DISC.lsort = ''; if (DISC.key === k) DISC.dir = -DISC.dir; else { DISC.key = k; DISC.dir = k === 'w' || k === 'g' ? 1 : -1; } renderDisc(); }
function discSelTog(s, on) { DISC.sel = DISC.sel || new Set(); on ? DISC.sel.add(s) : DISC.sel.delete(s); renderDisc(); }
function discSelAll(on) { DISC.sel = DISC.sel || new Set(); (DISC.shownKeys || []).forEach(s => on ? DISC.sel.add(s) : DISC.sel.delete(s)); renderDisc(); }
function discSelClear() { DISC.sel = new Set(); renderDisc(); }
async function discBulkDel() {      // hapus semua trap terpilih dari grupnya
  if (!DISC.sel || !DISC.sel.size) return; const set = new Set(DISC.sel), had = [...set].filter(s => GROUPS.some(g => g.suffixes.includes(s))).length;
  if (!had) { toast('Tidak ada yang ada di grup'); return; }
  if (!await window.whConfirm(`Yakin hapus ${had} trap dari grupnya?`)) return;
  GROUPS.forEach(g => g.suffixes = g.suffixes.filter(x => !set.has(x))); DISC.sel = new Set(); changed(); toast(`${had} trap dihapus dari grup`);
}
function discBulkAdd() {         // semua trap yang dipilih masuk ke satu grup pilihan (satu akhiran hanya di satu grup)
  const v = $('dbulkG') ? $('dbulkG').value : ''; if (v === '' || !DISC.sel || !DISC.sel.size) { toast('Pilih grup tujuan dulu'); return; }
  const list = [...DISC.sel];
  const preset = activePreset(GM);
  if (!preset || (v !== 'new' && !preset.groups[Number(v)])) return;
  if (!placeBotTraps(list,preset.id,v)) return;
  DISC.sel.clear();
  if (v === 'new') DISC.bulkG = '';
  renderDisc();
}
function discAdd(s, v) {
  if (placeTrapsInGroup([s], v, true)) bladdSync();
}
function placeTrapsInGroup(list, destination, markValid = false) {
  const create = destination === 'new', index = create ? GROUPS.length : Number(destination);
  if (!list.length || destination === '' || (!create && !GROUPS[index])) return false;
  const selected = new Set(list);
  const applied = groupsEdit(() => {
    if (create) GROUPS.push({ name: '', color: PALETTE[index % PALETTE.length], suffixes: [] });
    GROUPS.forEach(group => {
      group.suffixes = group.suffixes.filter(word => !selected.has(word));
      if (group.pin) selected.forEach(word => delete group.pin[word]);
    });
    GROUPS[index].suffixes.push(...selected);
    if (markValid) markAddedTraps([...selected]);
  }, `${selected.size} trap → #${index + 1}`);
  if (applied && create) scrollToTrapGroup(index);
  return applied;
}
const grpIdx = s => GROUPS.findIndex(g => g.suffixes.includes(s));
function bladdParts(s) {      // label tombol grup mengikuti keadaan: sudah di grup -> "+ #n Nama" berwarna grup
  const k = grpIdx(s); if (k < 0) return { st: '', html: '<span class="ms">add</span><span>Tambah ke Grup</span>' };
  const c = gcolor(k); return { st: `color:${c}`, html: `<span class="ms">add</span><span>#${k + 1}${GROUPS[k].name ? ' ' + esc(GROUPS[k].name) : ''}</span>` };
}
function bladdBtn(s, cls) { const q = bladdParts(s); return `<button type="button" class="bladd${cls ? ' ' + cls : ''}" data-s="${s}" style="${q.st}" onclick="event.stopPropagation();discMenu(event,'${s}')" title="Tambah atau pindahkan ke grup">${q.html}</button>`; }
function bladdSync() { document.querySelectorAll('.bladd[data-s]').forEach(b => { const q = bladdParts(b.dataset.s); b.style.cssText = q.st; b.innerHTML = q.html; }); }
function discRemove(s) { GROUPS.forEach(g => g.suffixes = g.suffixes.filter(x => x !== s)); changed(); bladdSync(); toast(`“${s}” dihapus dari grup`); }
function discMenu(ev, s) {
  const items = [{ t: `<b>${s}</b> — masukkan ke:`, fn: '' }];
  const cur = grpIdx(s), ck = on => `<span class="ms" style="margin-left:auto;width:16px;font-size:16px">${on ? 'check' : ''}</span>`;
  GROUPS.forEach((g, k) => items.push({ t: `<b style="color:${gcolor(k)}">#${k + 1}</b>${g.name ? ' ' + esc(g.name) : ''}${cur >= 0 ? ck(k === cur) : ''}`, fn: `discAdd('${s}','${k}')` }));
  items.push({ t: '<span class="ms">add</span> Grup baru', fn: `discAdd('${s}','new')` });
  if (cur >= 0) items.push({ t: '<span class="ms" style="color:#ff5f7e">delete</span> <span style="color:#ff5f7e">Hapus dari grup</span>', fn: `discRemove('${s}')` });
  showMenu(ev, items);
}
function* discData() {
  const M = MAXLEN[GM], mineMap = new Map(cleanRows().map(row => [row.s,row])), cand = [], banned = banSet();
  const grouped = DISC.derived ? new Set(GROUPS.flatMap(g=>g.suffixes)) : null;
  let checked = 0;
  for (const [s] of ENDC) {
    if (++checked % 256 === 0) yield;
    const L = s.length; if (L < 2 || L > M || (DISC.len && L !== DISC.len) || mineMap.has(s) || BL.has(s) || banned.has(s)) continue;   // akhiran 1 huruf tidak pernah jadi trap
    const e = endCount(s); if (e < DISC.minE || e > DISC.maxE) continue;
    const tot = startCount(s), rem = solvesLeft(s);
    if (tot < 1 || (tot === 1 && !DISC.one)) continue;        // 0 solve tidak muncul di game; 1 solve hanya kalau opsinya dinyalakan
    if (rem < DISC.minS || rem > DISC.maxS) continue;
    if (grouped) {
      let derived = false;
      for (let start = 1; start < L && !derived; start++) derived = grouped.has(s.slice(start));
      if (!derived) continue;
    }
    if ((DISC.hideUnv && !(CONF[s] > 0)) || (DISC.solveStatus && trapSolveStatus(s) !== DISC.solveStatus) || (DISC.triggerStatus && trapTriggerStatus(s) !== DISC.triggerStatus)) continue;                       // belum pernah muncul di scan = belum terverifikasi
    const r = rem <= 0 ? Infinity : e / rem;
    if (r < DISC.rmin || r > DISC.rmax) continue;
    cand.push({s, e, tot, rem:Math.max(rem,0), gi:-1, r});
  }
  let mn = [...mineMap.values()]; if (DISC.derived) mn = mn.filter(d => discFrom(d,grouped)); if (DISC.len) mn = mn.filter(d => d.s.length === DISC.len);       // semua filter juga berlaku untuk trap-ku, bukan hanya kandidat
  mn = mn.filter(d => (!DISC.triggerStatus || trapTriggerStatus(d.s) === DISC.triggerStatus) && (!DISC.solveStatus || trapSolveStatus(d.s) === DISC.solveStatus) && d.e >= DISC.minE && d.e <= DISC.maxE && d.r >= DISC.rmin && d.r <= DISC.rmax && d.rem >= DISC.minS && d.rem <= DISC.maxS && (DISC.one || d.tot !== 1) && (!DISC.hideUnv || CONF[d.s] > 0));
  return { mine: mn, cand };
}
let discDataset = null;
function discDatasetKey() {
  return JSON.stringify([GM,RANKED,botStatsRevision,AD.on,[...BL],[...banSet()],GROUPS.map(g => g.suffixes),
    DISC.len,DISC.minE,DISC.maxE,DISC.minS,DISC.maxS,DISC.rmin,DISC.rmax,DISC.one,DISC.derived,
    DISC.solveStatus,DISC.triggerStatus,DISC.hideUnv,CONF]);
}
function discTabCount(items, selection = true) {
  const selected = selection ? items.filter(item => DISC.sel?.has(item.s)).length : 0;
  const count = items.length.toLocaleString('id-ID');
  return selected ? selected.toLocaleString('id-ID') + '/' + count : count;
}
function readDiscDataset() {
  const key = discDatasetKey();
  if (AD.on) answeredScanCount('');
  const answers = AD.on ? answeredScans : null;
  if (discDataset?.key === key && discDataset.words === ENDC && discDataset.used === USTART &&
      discDataset.answers === answers) return discDataset.value;
  const job = discDataset = { key, words:ENDC, used:USTART, answers, value:null };
  const iterator = discData();
  function step() {
    if (discDataset !== job) return;
    const deadline = performance.now() + 6;
    let result;
    do { result = iterator.next(); } while (!result.done && performance.now() < deadline);
    if (!result.done) { setTimeout(step,16); return; }
    job.value = result.value;
    if (!inPage()) return;
    if (DISC.tab !== 'mine') {
      renderDisc(document.activeElement === $('dq') ? 'dq' : undefined);
      return;
    }
    const query = DISC.q.trim().toLowerCase();
    const matching = rows => query ? rows.filter(row => row.s.includes(query)) : rows;
    const cand = matching(job.value.cand);
    const candCount = $('discCandCount'), allCount = $('discAllCount');
    if (candCount) candCount.textContent = discTabCount(cand);
    if (allCount) allCount.textContent = discTabCount(matching(job.value.mine).concat(cand));
  }
  requestAnimationFrame(() => setTimeout(step,0));
  return null;
}
function discLengthOrder(a,b,sort,groups) {
  if (sort === 'derived') return Number(!!discFrom(b,groups)) - Number(!!discFrom(a,groups));
  return sort ? (a.s.length - b.s.length) * (sort === 'long' ? -1 : 1) : 0;
}
function renderDisc(focusId) { setTimeout(() => document.querySelectorAll('#disc select.gcol:not(.cgs)').forEach(gcolSync), 0);
  const el = $('disc'), footer = $('discBulk'), mineRoot = $('discMine'), mineTab = DISC.tab === 'mine';
  $('cleanDropEmpty').hidden = !mineTab;
  if (mineRoot.parentElement === el) $('discMineHome').append(mineRoot);
  const preset = PRE[GM];
  const select = $('discPreset');
  select.replaceChildren(...preset.list.map(item => new Option(item.name, item.id)));
  select.value = preset.active;
  select.disabled = preset.list.length < 2;
  if (!ENDC.size) { footer.replaceChildren(); el.innerHTML = '<div class="empty">Memuat…</div>'; return; }
  const dataset = readDiscDataset();
  const M = MAXLEN[GM], { mine = [], cand = [] } = dataset || {};
  const q = DISC.q.trim().toLowerCase();
  const matchMine = q ? mine.filter(d => d.s.includes(q)) : mine;
  const matchCand = q ? cand.filter(d => d.s.includes(q)) : cand;
  const cleanMatch = cleanVis(mineTab);
  const rows = mineTab ? [] : DISC.tab === 'cand' ? matchCand.slice() : matchMine.concat(matchCand);
  const grouped = mineTab ? null : new Set(GROUPS.flatMap(g => g.suffixes));
  const val = (d, k) => Object.hasOwn(TRAP_METRIC_LABELS,k) ? trapMetricValue(d,k) : k === 'w' ? d.s : k === 'g' ? (d.gi < 0 ? 1e9 : d.gi) : k === 'e' ? d.e : k === 's' ? d.rem : d.r;
  rows.sort((a,b) => discLengthOrder(a,b,DISC.lsort,grouped) || compareTrapValues(val(a,DISC.key),val(b,DISC.key),DISC.dir) || a.s.localeCompare(b.s));
  const maxLog = Math.log1p(mine.concat(cand).reduce((max, row) => Number.isFinite(row.r) ? Math.max(max, row.r) : max, 1));
  const SHOW = DISC.show, shown = rows.slice(0, SHOW); DISC.rowMap = new Map(rows.map(d => [d.s, d]));

  const th = (k, label, cls) => label === 'Solve' || label === 'Trigger' ?
    sortableInboxHead(label,k,DISC,'discSort',cls) : `<th class="${cls || ''}"${DISC.key === k && !DISC.lsort ? ` aria-sort="${DISC.dir === 1 ? 'ascending' : 'descending'}"` : ''}><button type="button" onclick="discSort('${k}')">${label} <span class="ar"></span></button></th>`;
  const opt = (v, t, cur, c) => `<option value="${v}"${c ? ` data-c="${c}"` : ''}${String(cur) === String(v) ? ' selected' : ''}>${t}</option>`;
  const lens = [0]; for (let L = 2; L <= M; L++) lens.push(L);
  DISC.sel ??= new Set();
  const tabBtn = (t, label, items) => {
    const id = t === 'mine' ? 'discMineCount' : t === 'cand' ? 'discCandCount' : 'discAllCount';
    return `<button class="dbt${DISC.tab === t ? ' active' : ''}" onclick="discTab('${t}')">${label} <b id="${id}">${t === 'mine' || dataset ? discTabCount(items,t !== 'mine') : '…'}</b></button>`;
  };
  const dv = (x, d) => x === d ? '' : x;      // nilai bawaan ditampilkan sebagai placeholder
  const rg = (t, k1, p1, d1, k2, p2, d2) => `<label class="lr">${t}<span class="rng"><span class="rf"><b>Min</b><input type="number" min="0" step="any" placeholder="${p1}" value="${dv(DISC[k1], d1)}" onchange="discRg('${k1}',this.value,${d1})"></span><i></i><span class="rf"><b>Maks</b><input type="number" min="0" step="any" placeholder="${p2}" value="${isFinite(DISC[k2]) ? DISC[k2] : ''}" onchange="discRg('${k2}',this.value,Infinity)"></span></span></label>`;
  const filters = `
      <div class="dfilters">
        <label>Urutkan<select class="num" onchange="discSet('lsort',this.value)">${opt('', 'Sesuai kolom', DISC.lsort)}${opt('short', 'Terpendek dulu', DISC.lsort)}${opt('long', 'Terpanjang dulu', DISC.lsort)}${opt('derived', 'Turunan dulu', DISC.lsort)}</select></label>
        <label>Panjang<select class="num gcol" onchange="discSet('len',+this.value)">${lens.map(L => opt(L, L ? L + ' huruf' : 'Semua', DISC.len, L ? TRC[L] : '')).join('')}</select></label>
        ${rg('Akhiran', 'minE', '1', 1, 'maxE', '∞')}
        ${rg('Solve', 'minS', '0', 0, 'maxS', '∞')}
        ${rg('Rasio', 'rmin', '0', 0, 'rmax', '∞')}
        ${solveStatusFilter("discSet('solveStatus',this.value)",DISC.solveStatus)}
        ${solveStatusFilter("discSet('triggerStatus',this.value)",DISC.triggerStatus,true)}
        <label>Solve 1<select class="num" onchange="discSet('one',this.value==='1')"><option value="0"${DISC.one ? '' : ' selected'}>Sembunyikan</option><option value="1"${DISC.one ? ' selected' : ''}>Tampilkan</option></select></label>
        <label>Belum Terverifikasi<select class="num" onchange="discSet('hideUnv',this.value==='1');lsSet('wh_hideunv',DISC.hideUnv)"><option value="0"${DISC.hideUnv ? '' : ' selected'}>Perlihatkan</option><option value="1"${DISC.hideUnv ? ' selected' : ''}>Sembunyikan</option></select></label>
        <label class="lr full">Asal<select class="num" onchange="discSet('derived',this.value==='1')"><option value="0"${DISC.derived ? '' : ' selected'}>Semua</option><option value="1"${DISC.derived ? ' selected' : ''}>Turunan trapku</option></select></label>
      </div>`;
  const fAct = Number(!!DISC.solveStatus) + Number(!!DISC.triggerStatus) + (DISC.len ? 1 : 0) + (DISC.lsort ? 1 : 0) + (DISC.minE !== CFG.minEnd || isFinite(DISC.maxE) ? 1 : 0) + (DISC.minS > 0 || DISC.maxS !== 5 ? 1 : 0) + (DISC.rmin > 0 || isFinite(DISC.rmax) ? 1 : 0) + (DISC.one ? 1 : 0) + (DISC.hideUnv ? 1 : 0) + (DISC.derived ? 1 : 0);
  const filtersBlock = `<div class="dfwrap"><button class="azacc${DISC.fOpen ? ' open' : ''}" onclick="discFTog()"><span class="ms">tune</span><span>Filter</span><span class="azsum">${fAct ? '<b class="azreset" data-tip="Klik untuk kembali ke default" onclick="event.stopPropagation();discFReset()">Aktif</b>' : 'Default'}</span><span class="ms ch">expand_more</span></button>${DISC.fOpen ? filters : ''}</div>`;
  DISC.shownKeys = shown.map(d => d.s);
  const hasGrouped = GROUPS.some(group => group.suffixes.some(suffix => DISC.sel.has(suffix)));
  const targetPreset = activePreset(GM);
  const targetGroups = targetPreset?.groups || [];
  const groupChoice = DISC.bulkG === 'new' || targetGroups[DISC.bulkG] ? String(DISC.bulkG) : '';
  const targetColor = groupChoice && groupChoice !== 'new' ? botGroupColor(targetGroups[Number(groupChoice)],Number(groupChoice)) : '#858b98';
  footer.innerHTML = !mineTab && DISC.sel.size ? `${trapClipboardButton('explore', [...DISC.sel])}${inboxSolveButton('queueInboxSolve([...DISC.sel])','Solve')}<label class="disc-bulk-group">
    <select id="dbulkG" class="num destination-select" aria-label="Grup tujuan" style="--gc:${esc(targetColor)};--chev:${chevOf(targetColor)}" onchange="dbulkCol(this)">
    <option value="">Pilih Grup</option>${botGroupOptions(targetGroups, groupChoice)}
    <option value="new"${groupChoice === 'new' ? ' selected' : ''}>+ Grup Baru</option></select></label>
    <button type="button" id="discBulkAddBtn" aria-label="Masukkan" title="Masukkan" class="bt-seen" onclick="discBulkAdd()"${groupChoice ? '' : ' disabled'}><span class="ms">playlist_add</span></button>
    ${hasGrouped ? '<button type="button" class="bulk-danger" aria-label="Hapus" title="Hapus" onclick="discBulkDel()"><span class="ms">delete</span></button>' : ''}` : '';
  const mainEl = el, keepTop = mainEl.scrollTop, keepFil = el.querySelector('.dfilters'), keepFilL = keepFil ? keepFil.scrollLeft : 0;
  el.innerHTML = `
        <div class="dsticky"><div class="dtools">
          <div class="dsrch"><input id="dq" type="search" placeholder="Cari potongan…" aria-label="Cari potongan di semua tab" autocomplete="off" value="${esc(DISC.q)}" oninput="discQ(this.value)"></div>
          <div class="seg">${tabBtn('mine', 'Trapku', cleanMatch)}${tabBtn('cand', 'Kandidat', matchCand)}${tabBtn('all', 'Semua', matchMine.concat(matchCand))}</div>
        </div>${mineTab ? '' : filtersBlock}</div>
        ${mineTab ? '' : `<div class="dscroll"><table class="dtable">
          <thead><tr><th class="sel"><input type="checkbox" onclick="discSelAll(this.checked)" aria-label="Pilih semua"${shown.length && shown.every(d => DISC.sel.has(d.s)) ? ' checked' : ''}></th>${th('w', 'Potongan')}${th('e', 'Trigger', 'rn')}${th('s', 'Solve', 'rn disc-solve')}${th('r', 'Rasio', 'rn disc-ratio')}${th('g', 'Grup', 'disc-group')}<th scope="col" class="table-action-heading trap-inbox-cell">Aksi</th></tr></thead>
          <tbody>${shown.map(d => {
            const g = d.gi >= 0 ? GROUPS[d.gi] : null;
            const from = discFrom(d,grouped);
            return `<tr data-s="${d.s}" class="${g && g.off ? 'dim ' : ''}drt${DISC.open === d.s ? ' open' : ''}" onclick="discToggle('${d.s}')"><td class="sel" onclick="event.stopPropagation()"><input type="checkbox" aria-label="Pilih ${d.s}"${DISC.sel.has(d.s) ? ' checked' : ''} onchange="discSelTog('${d.s}',this.checked)"></td><td class="pw"><i>…</i>${d.s}${CONF[d.s] > 0 ? `<span class="ms vfy" title="Terverifikasi: pernah muncul di game (${CONF[d.s]}×)">check_circle</span>` : ''}${from ? `<small class="from">↑ ${from}</small>` : ''}</td>
              <td class="rn">${trapCountLabel(d.s,'trig')}</td><td class="rn disc-solve${d.tot <= 1 ? ' bad' : ''}">${trapCountLabel(d.s,'sol','Sisa solve: ' + d.rem + '/' + d.tot)}</td>
              <td class="rn disc-ratio"><div class="rcell">${discSignal(d.r, maxLog)}<span class="rv">${fmtR(d.r)}</span></div></td>
              <td class="disc-group" onclick="event.stopPropagation()"><span class="disc-group-number" aria-hidden="true" style="--gc:${g ? gcolor(d.gi) : 'var(--mute)'}">${g ? '#' + (d.gi + 1) : '–'}</span><select aria-label="Grup untuk ${d.s}" title="${g ? esc('#' + (d.gi + 1) + (g.name ? ' ' + g.name : '')) : 'Tanpa Grup'}" class="gsel cgs${g ? ' on' : ''}"${g ? ` style="--gc:${gcolor(d.gi)};--chev:${chevOf(gcolor(d.gi))}"` : ''} onfocus="discGroupOptions(this)" onpointerdown="discGroupOptions(this)" onchange="discGrp('${d.s}',this.value)">
                <option value="${g ? d.gi : ''}" selected>${g ? '#' + (d.gi + 1) + (g.name ? ' ' + esc(g.name) : '') : 'Tanpa Grup'}</option>
              </select></td><td class="trap-inbox-cell">${inboxSolveButton(`queueInboxSolve(['${d.s}'])`,'','trap-row-square')}</td></tr>${DISC.open === d.s ? discDetail(d) : ''}`;
          }).join('') || `<tr><td colspan="7" class="emptyrow">${dataset ? 'Tidak ada yang cocok dengan filter ini.' : 'Memuat…'}</td></tr>`}</tbody>
        </table></div>${rows.length > SHOW ? `<div class="more" style="cursor:pointer" onclick="DISC.show+=100;renderDisc()">+${(rows.length - SHOW).toLocaleString('id-ID')} · tampilkan</div>` : ''}`}`;
  if (mineTab) {
    el.append(mineRoot);
    cleanFiltUi();
    cleanRender(cleanMatch);
  }
  const header = el.firstElementChild;
  requestAnimationFrame(() => {
    if (el.firstElementChild !== header || $('discModal').style.display !== 'flex') return;
    fitSh(el);
    if (keepTop) mainEl.scrollTop = keepTop;
    const nf = el.querySelector('.dfilters'); if (nf && keepFilL) nf.scrollLeft = keepFilL;
    discFade(); discFit();
  });
  if (focusId) { const i = $(focusId); if (i) { i.focus(); i.setSelectionRange(i.value.length, i.value.length); } }
}


// ---------- Eksplor Solve Baru: cari kata baru untuk awalan yang solve-nya sedikit ----------
const KBF = { open: !!lsGet('wh_kbf', false) };
const kbFAct = () => (KBCFG.len ? 1 : 0) + (KBCFG.minS !== 0 || KBCFG.maxS !== 3 ? 1 : 0) + (KBCFG.zero !== 'seen' ? 1 : 0) + (KBCFG.minE !== CFG.minEnd || KBCFG.maxE ? 1 : 0) + (KBCFG.sort !== 's' ? 1 : 0) + (KBCFG.only ? 1 : 0) + (KBCFG.sf !== 'all' ? 1 : 0) + (KBCFG.chk !== 'hide' ? 1 : 0);
function kbFReset() { Object.assign(KBCFG, { len: 0, minS: 0, maxS: 3, zero: 'seen', minE: CFG.minEnd, maxE: 0, sort: 's', only: false, sf: 'all', chk: 'hide' }); kbSaveCfg(); KB.show = 80; KB.cc = new Map(); KB.order = null; kbRender(true); }
function kbFTog() { KBF.open = !KBF.open; lsSet('wh_kbf', KBF.open); kbRender(true); }
const KBCFG = Object.assign({ filt: true, strict2: true, rej: false, wikt: true, wiki: true, gbif: true, gbifIN: false, gbifSp: false, pubchem: false, chebi: false, glr: false, alay: false, wilayah: false, javlex: false, singkatan: false, wikten: false, wikien: false, wikidata: false, bio: false, rxnav: false, medis: false, daerah: false, kateglo: false, pasti: false, affix: false, afx: [], afxSmart: true, chk: 'hide', sf: 'all', maxS: 3, minS: 0, zero: 'seen', minE: CFG.minEnd, maxE: 0, len: 0, sort: 's', only: false }, lsGet('wh_kbcfg_v1', {}) || {});
const KBIGN = new Set(lsGet('wh_kbign_v1', []) || []);
const KBIGN_AT = Object.assign(Object.create(null), lsGet('wh_kbign_at_v1', {}));
const KB = { mode: 'start', q: '', open: '', show: 80, src: [], idx: null, loaded: false, cc: new Map(), rowMap: new Map(), expand: '' };
const KBO = {};                                   // hasil pencarian online per awalan (hanya di memori)
const kbSaveCfg = () => lsSet('wh_kbcfg_v1', KBCFG);
const kbSaveIgn = () => {
  for (const word of Object.keys(KBIGN_AT)) if (!KBIGN.has(word)) delete KBIGN_AT[word];
  lsSet('wh_kbign_v1', [...KBIGN]);
  lsSet('wh_kbign_at_v1', KBIGN_AT);
};
const KBCHK = new Set(lsGet('wh_kbchk_v1', []) || []);          // awalan yang sudah dicek (kandidatnya pernah diabaikan, atau ditandai manual)
let kbCheckReset = lsGet('wh_kbchk_reset_v1', null);
const kbIgnored = word => KBIGN.has(word) && (!kbCheckReset || kbTemporaryIgnored.has(word));
const kbTemporaryIgnored = new Set(lsGet('wh_kbign_temp_v1', []) || []);
function kbAddIgnored(word) {
  if (!KBIGN.has(word)) KBIGN_AT[word] = Date.now();
  KBIGN.add(word);
}
function kbRememberIgnored(word) {
  kbAddIgnored(word);
  if (kbCheckReset) { kbTemporaryIgnored.add(word); lsSet('wh_kbign_temp_v1', [...kbTemporaryIgnored]); }
}
const kbCheckLog = lsGet('wh_kbchk_log_v1', {}) || {};
if (kbCheckReset) {
  KBCHK.clear();
  for (const [prefix, checked] of Object.entries(kbCheckReset)) if (checked) KBCHK.add(prefix);
}
function kbMark(prefix, checked, reason = 'manual') {
  checked ? KBCHK.add(prefix) : KBCHK.delete(prefix);
  kbCheckLog[prefix] = { at: Date.now(), checked, reason };
  lsSet('wh_kbchk_log_v1', kbCheckLog);
  if (kbCheckReset) {
    kbCheckReset[prefix] = checked;
    lsSet('wh_kbchk_reset_v1', kbCheckReset);
  } else lsSet('wh_kbchk_v1', [...KBCHK]);
}
function kbResetChecks() {
  KBCHK.clear();
  if (kbCheckReset) {
    for (const prefix of lsGet('wh_kbchk_v1', [])) if (kbCheckReset[prefix] !== false) KBCHK.add(prefix);
    for (const [prefix, checked] of Object.entries(kbCheckReset)) if (checked) KBCHK.add(prefix);
    lsSet('wh_kbchk_v1', [...KBCHK]);
    kbCheckReset = null;
  } else kbCheckReset = {};
  lsSet('wh_kbchk_reset_v1', kbCheckReset);
  kbTemporaryIgnored.clear();
  lsSet('wh_kbign_temp_v1', []);
  KB.cc = new Map();
  KB.order = null;
  kbRender(true);
}
function kbCheckedTip(prefix) {
  const entry = kbCheckLog[prefix];
  return entry?.checked ? 'Dicek ' + msDate(entry.at) : 'Sudah dicek';
}
function kbToggleChk(p) { const on = !KBCHK.has(p); kbMark(p, on); KB.order = null; toast(on ? `“${p}” ditandai sudah dicek` : `Tanda dicek “${p}” dibatalkan`); kbRender(true); }
// ---- Imbuhan: tebak bentuk kata dari kamusmu + imbuhan (opsional, pilih imbuhannya). Hanya tebakan, tapi dengan dua penjaga: perubahan bunyi me-/pe- ditulis benar (hitung -> menghitung, pukul -> memukul, sapu -> menyapu), dan (mode cerdas) hanya kata dasar yang terbukti bisa berimbuhan, yaitu kamusmu sudah punya minimal satu bentuk berimbuhannya, sehingga nama ilmiah tidak ikut diberi imbuhan
const AFX_SUF = ['nya', 'kan', 'an', 'i', 'lah', 'kah', 'pun', 'ku', 'mu', 'kannya', 'annya', 'inya'];
const AFX_PRE = ['di', 'ke', 'se', 'ter', 'ber', 'per', 'me', 'pe', 'memper', 'diper'];
const AFX_CONF = ['ke-an', 'pe-an', 'per-an', 'ber-an', 'se-nya', 'me-kan', 'me-i', 'di-kan', 'di-i', 'ter-kan', 'ber-kan', 'memper-kan', 'memper-i', 'diper-kan', 'diper-i'];
function afxApply(pre, b) {      // awalan + kata dasar, dengan peluluhan bunyi untuk me- dan pe-; null bila kata dasar tidak cocok
  if (!pre) return b;
  if (pre !== 'me' && pre !== 'pe') return pre + b;
  const c = b[0], r = b.slice(1);
  if ('lmnrwy'.includes(c)) return pre + b;
  if ('bfv'.includes(c)) return pre + 'm' + b;
  if (c === 'p') return pre + 'm' + r;
  if ('cdjz'.includes(c)) return pre + 'n' + b;
  if (c === 't') return pre + 'n' + r;
  if (c === 's') return pre + 'ny' + r;
  if (c === 'k') return pre + 'ng' + r;
  if ('aiueogh'.includes(c)) return pre + 'ng' + b;
  return null;
}
const AFX_EV = new Map();
function afxOk(b) {      // kata dasar yang pantas diberi imbuhan: kamusmu sudah punya salah satu bentuk berimbuhannya
  if (b.length < 3) return false; let v = AFX_EV.get(b); if (v !== undefined) return v;
  v = WSET.has(b + 'an') || WSET.has(b + 'kan') || WSET.has(b + 'i') || WSET.has('ber' + b) || WSET.has('di' + b) || WSET.has('ter' + b) || WSET.has('per' + b) || WSET.has('ke' + b + 'an') || WSET.has('pe' + b + 'an') || WSET.has('per' + b + 'an') || WSET.has('se' + b) || WSET.has(afxApply('me', b) || '-') || WSET.has(afxApply('pe', b) || '-');
  if (AFX_EV.size > 200000) AFX_EV.clear(); AFX_EV.set(b, v); return v;
}
function kbAffixGen(p, eq) {
  const sel = (KBCFG.afx || []).map(k => { const m = k.split('-'); return m.length === 2 ? { pre: m[0], suf: m[1] } : null; }).filter(Boolean), out = new Set(), CAP = 1500, smart = KBCFG.afxSmart !== false;
  if (!sel.length) return [];
  const lo = s => { let a = 0, b = WORDS.length; while (a < b) { const m = (a + b) >> 1; if (WORDS[m] < s) a = m + 1; else b = m; } return a; };
  const add = (b, pre, suf) => { if (smart && !afxOk(b)) return; const h = afxApply(pre, b); if (!h) return; const f = h + suf; if (f.length <= 15 && (f.length > p.length || (eq && f === p)) && f.startsWith(p) && !WSET.has(f) && /^[a-z]+$/.test(f)) out.add(f); };
  sel.forEach(({ pre, suf }) => {
    // awalan dasar yang mungkin dimiliki kata dasar, dibalik dari p (peluluhan me-/pe-: huruf pertama dasar p/t/s/k luluh)
    const bps = [];
    if (!pre) bps.push(p);
    else {
      if (p.length <= pre.length || !p.startsWith(pre)) return; const r = p.slice(pre.length);
      if (pre !== 'me' && pre !== 'pe') bps.push(r);
      else {
        if (/^[lmnrwy]/.test(r)) bps.push(r);
        if (/^m[bfv]/.test(r)) bps.push(r.slice(1));
        if (/^m/.test(r) && r.length > 1 && !/^m[bfv]/.test(r)) bps.push('p' + r.slice(1));
        if (/^n[cdjz]/.test(r)) bps.push(r.slice(1));
        if (/^n/.test(r) && !/^ny|^ng/.test(r) && r.length > 1 && !/^n[cdjz]/.test(r)) bps.push('t' + r.slice(1));
        if (/^ny/.test(r) && r.length > 2) bps.push('s' + r.slice(2));
        if (/^ng[aiueogh]/.test(r)) bps.push(r.slice(2));
        if (/^ng/.test(r) && r.length > 2 && !/^ng[aiueogh]/.test(r)) bps.push('k' + r.slice(2));
        if (/^ng$/.test(r) || /^m$|^n$|^ny$/.test(r)) return;      // belum ada huruf dasar yang bisa dicocokkan
      }
    }
    new Set(bps.filter(x => x)).forEach(bp => {
      let n = 0; for (let i = lo(bp); i < WORDS.length && WORDS[i].startsWith(bp) && n < CAP; i++, n++) add(WORDS[i], pre, suf);      // dasar berawalan bp
      for (let k = 1; k < bp.length; k++) { const b = bp.slice(0, k); if (WSET.has(b)) add(b, pre, suf); }      // dasar lebih pendek dari bp, p memuat sebagian imbuhan
    });
  });
  return [...out];
}
function kbAfx(k) { const s = new Set(KBCFG.afx || []); s.has(k) ? s.delete(k) : s.add(k); KBCFG.afx = [...s]; kbSaveCfg(); KB.cc = new Map(); KB.order = null; kbRender(true); }
function kbAfxClear() { KBCFG.afx = []; kbSaveCfg(); KB.cc = new Map(); KB.order = null; kbRender(true); }
const kbNorm = t => String(t).normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

// penyaring bentuk kata menurut pengumuman game (nama tumbuhan hanya disaring panjang & famili)
const KB_BAD_SEQ = /ph|th|ck|sch|gh|wh|ou|ea|ee|q|x|ii|ae|kh(?![aeiou])/;
const KB_BAD_END = /(tion|ment|ness|ical|ally|ity|ous|ers|ted|ded|ly|ensis|ata|ae|ii)$/;
const KB_OK_END = /(ng|ks|rs|ns|st|rt|rk)$/;
const KB_PRE = ['memper', 'diper', 'meng', 'meny', 'mem', 'men', 'me', 'ber', 'be', 'per', 'pe', 'pem', 'pen', 'peny', 'di', 'ter', 'te', 'ke', 'se', 'ku', 'kau'];
const KB_SUF = ['kannya', 'annya', 'inya', 'kan', 'an', 'i', 'nya', 'lah', 'kah', 'pun'];
function kbCheck(w, plant) {
  if (w.length < 3 || w.length > 15) return 'panjang di luar 3–15';
  if (!KBCFG.filt) return '';
  if (plant) return /aceae$/.test(w) ? 'nama famili' : '';
  if (KB_BAD_SEQ.test(w)) return 'huruf asing';
  if (KB_BAD_END.test(w)) return 'akhiran asing';
  if (KBCFG.strict2 && /[^aeiou]{2}$/.test(w) && !KB_OK_END.test(w)) return 'akhiran dua konsonan';
  return '';
}
const kbAffix = w => KB_PRE.some(p => w.length >= p.length + 3 && w.startsWith(p)) || KB_SUF.some(x => w.length >= x.length + 3 && w.endsWith(x));
const kbShort = n => n === 'Wiktionary' ? 'wikt' : n === 'Wikipedia' ? 'wiki' : n === 'GBIF' ? 'gbif' : (n.length > 12 ? n.slice(0, 11) + '…' : n);

// ---- penyimpanan sumber unggahan: IndexedDB (hanya di perangkat ini) ----
const kbDb = () => new Promise((res, rej) => { const q = indexedDB.open('wh_kb', 1); q.onupgradeneeded = () => q.result.createObjectStore('src', { keyPath: 'id' }); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
async function kbDbAll() { try { const db = await kbDb(); return await new Promise(res => { const r = db.transaction('src').objectStore('src').getAll(); r.onsuccess = () => res(r.result || []); r.onerror = () => res([]); }); } catch (e) { return []; } }
async function kbDbPut(x) { const db = await kbDb(); await new Promise((res, rej) => { const t = db.transaction('src', 'readwrite'); t.objectStore('src').put(x); t.oncomplete = res; t.onerror = () => rej(t.error); }); }
async function kbDbDel(id) { const db = await kbDb(); await new Promise(res => { const t = db.transaction('src', 'readwrite'); t.objectStore('src').delete(id); t.oncomplete = res; t.onerror = res; }); }

const KBHIDE = new Set(lsGet('wh_kbhide_v1', []));      // sumber yang disembunyikan (tidak dipakai mencari kandidat) tanpa dihapus
function kbSrcHide(id) { KBHIDE.has(id) ? KBHIDE.delete(id) : KBHIDE.add(id); lsSet('wh_kbhide_v1', [...KBHIDE]); kbBuildIdx(); kbRender(true); }
function kbBuildIdx() {
  const m = new Map();
  KB.src.forEach(x => {
    if (KBHIDE.has(x.id)) return;
    const sci = x.kind === 'campuran' ? (x._sci || (x._sci = new Set(x.sci || []))) : null;           // sumber campuran: jenis dicatat per kata
    x.words.forEach(w => { let e = m.get(w); if (!e) m.set(w, e = { w, src: [], plant: true }); e.src.push(x.name); if (!(x.kind === 'tumbuhan' || (sci && sci.has(w)))) e.plant = false; });
  });
  KB.idx = [...m.values()].sort((a, b) => a.w < b.w ? -1 : a.w > b.w ? 1 : 0);
  KB.cc = new Map();
}
function kbLower(arr, p) { let lo = 0, hi = arr.length; while (lo < hi) { const mid = (lo + hi) >> 1; if (arr[mid].w < p) lo = mid + 1; else hi = mid; } return lo; }

// ---- membaca file unggahan: .txt / .json / .csv / .tsv (POWO, WCVP, GBIF) ----
const KB_NAMEKEYS = ['genus', 'species', 'specificepithet', 'specific_epithet', 'epithet', 'word', 'kata', 'lemma', 'name', 'taxon_name', 'taxonname', 'canonicalname', 'canonical_name', 'scientificname', 'scientific_name', 'infraspecificepithet'];
const KB_SCI = new Set(['taxon_name', 'taxonname', 'canonicalname', 'canonical_name', 'scientificname', 'scientific_name', 'name']);   // "Genus species Pengarang": ambil 2 kata pertama
const kbTokens = (str, two) => { const t = kbNorm(str).split(/[^a-z]+/).filter(x => x.length >= 2); return two ? t.slice(0, 2) : t; };
function kbCsvLine(l, d) {
  const out = []; let cur = '', q = false;
  for (let i = 0; i < l.length; i++) {
    const c = l[i];
    if (c === '"') { if (q && l[i + 1] === '"') { cur += '"'; i++; } else q = !q; }
    else if (c === d && !q) { out.push(cur); cur = ''; } else cur += c;
  }
  out.push(cur); return out;
}
const KB_LATIN_END = /(us|um|is|ii|ae|ia|ensis|oides|ifolia|ifolium|ifolius|idae|inae|aceae|ales|osa|osus|anus|ica|icus|icum|alis|aris|ella|ellus)$/;   // "-ata" / "-ana" sengaja tidak ada: banyak kata Indonesia (kata, mata, bijaksana)
const KB_SCI_COLS = new Set(['genus', 'species', 'specificepithet', 'specific_epithet', 'epithet', 'infraspecificepithet', 'taxon_name', 'taxonname', 'canonicalname', 'canonical_name', 'scientificname', 'scientific_name']);
const KB_NORM_COLS = new Set(['word', 'kata', 'lemma', 'name']);
const kbShapeBad = w => KB_BAD_SEQ.test(w) || KB_BAD_END.test(w) || (KBCFG.strict2 && /[^aeiou]{2}$/.test(w) && !KB_OK_END.test(w));
// membaca file dan menandai tiap kata: kolom ilmiah (genus, species, ...) = ilmiah; kolom kata/word/lemma = umum;
// tanpa kolom (mis. .txt): kata yang gagal kriteria kata umum tetapi berakhiran khas Latin ditebak ilmiah
function kbExtractTagged(text, fname) {
  const ext = (fname.split('.').pop() || '').toLowerCase(), words = new Set(), sciSet = new Set(), normSet = new Set(), heur = new Set();
  let hasSci = false, hasNorm = false;
  const flagOf = k => KB_SCI_COLS.has(k) ? 'sci' : KB_NORM_COLS.has(k) ? 'norm' : '';
  const add = (str, two, flag) => kbTokens(str, two).forEach(w => {
    words.add(w);
    if (flag === 'sci') { sciSet.add(w); hasSci = true; }
    else if (flag === 'norm') { normSet.add(w); hasNorm = true; }
    else if (kbShapeBad(w) && KB_LATIN_END.test(w)) heur.add(w);
  });
  if (ext === 'json') {
    const walk = (v, depth) => {
      if (depth > 4) return;
      if (typeof v === 'string') add(v, false, '');
      else if (Array.isArray(v)) v.forEach(x => walk(x, depth + 1));
      else if (v && typeof v === 'object') {
        const keys = Object.keys(v), named = keys.filter(k => KB_NAMEKEYS.includes(k.toLowerCase()));
        if (Array.isArray(v.words)) walk(v.words, depth + 1);
        else if (v.indexedDB && Array.isArray(v.indexedDB.words)) walk(v.indexedDB.words, depth + 1);
        else if (named.length) named.forEach(k => { if (typeof v[k] === 'string') add(v[k], KB_SCI.has(k.toLowerCase()), flagOf(k.toLowerCase())); });
        else keys.forEach(k => { if (v[k] && typeof v[k] === 'object') walk(v[k], depth + 1); else add(k, false, ''); });
      }
    };
    walk(JSON.parse(text), 0);
  } else {
    const lines = text.split(/\r?\n/), first = lines[0] || '';
    const dm = [',', ';', '\t', '|'].map(d => [d, first.split(d).length]).sort((a, b) => b[1] - a[1])[0], delim = dm[1] > 1 ? dm[0] : null;
    let cols = null;
    if (delim) {
      const head = kbCsvLine(first, delim).map(h => h.trim().toLowerCase().replace(/^"|"$/g, '').replace(/[\s-]+/g, '_'));
      const idx = head.map((h, i) => KB_NAMEKEYS.includes(h) ? i : -1).filter(i => i >= 0);
      if (idx.length) cols = { idx, head };
    }
    if (cols) lines.slice(1).forEach(l => { if (!l) return; const f = kbCsvLine(l, delim); cols.idx.forEach(i => { if (f[i]) add(f[i], KB_SCI.has(cols.head[i]), flagOf(cols.head[i])); }); });
    else lines.forEach(l => add(l, false, ''));
  }
  const sci = new Set([...sciSet, ...heur]); normSet.forEach(w => sci.delete(w));
  return { words: [...words].sort(), sci: [...sci].sort(), mixed: hasSci && hasNorm };
}
function kbExtract(text, fname) { return kbExtractTagged(text, fname).words; }
let kbSharedSources = [];
let kbSharedError = '';
const kbSourceJobs = new Set();
const kbKinds = { kata: 'Kata Umum', tumbuhan: 'Nama Ilmiah', campuran: 'Campuran' };
async function kbRefreshShared() {
  if (!window.WHFiles) return;
  try {
    kbSharedSources = await window.WHFiles.listSources();
    kbSharedError = '';
  } catch {
    kbSharedError = 'Sumber bersama belum bisa dimuat.';
  }
  kbSharedRender();
}
function kbSharedRender() {
  const body = $('kbSharedSources');
  if (!body) return;
  body.innerHTML = kbSharedSources.map((source, index) => {
    const downloaded = KB.src.some(local => local.id === 'shared-' + source.id);
    return `<div class="kb-shared-row"><span><b>${esc(source.name)}</b><small>${kbKinds[source.kind]}</small></span><button type="button" onclick="kbDownloadShared(${index})" ${kbSourceJobs.has(source.id) ? 'disabled' : ''}>${downloaded ? 'Unduh Ulang' : 'Unduh'}</button></div>`;
  }).join('') || `<div class="status">${kbSharedError || 'Belum ada sumber bersama.'}</div>`;
}
function kbEditSource(id) {
  const source = KB.src.find(item => item.id === id);
  if (!source) return;
  KBUP = { ...source };
  kbUpRender();
  $('kbUpModal').style.display = 'flex';
}
async function renderAdminWordSources() {
  await kbEnsure();
  const select = $('adminWordSource');
  if (!select) return;
  const available = KB.src.filter(item => !item.id.startsWith('shared-'));
  select.replaceChildren(new Option(available.length ? 'Pilih unggahan pribadi' : 'Belum ada unggahan pribadi', ''),
    ...available.map(item => new Option(item.name + ' · ' + kbKinds[item.kind], item.id)));
  select.disabled = !available.length;
  $('adminPublishSource').disabled = true;
}
async function kbPublishSource(id) {
  const source = KB.src.find(item => item.id === id);
  if (!source || !window.WH_CLOUD?.isAdmin || kbSourceJobs.has(id)) return;
  kbSourceJobs.add(id);
  const button = $('adminPublishSource');
  if (button) button.disabled = true;
  try {
    await window.WHFiles.publishSource(source);
    toast('Sumber tersedia untuk diunduh anggota.');
  } catch (error) { toast(error.message || 'Gagal menerbitkan sumber.'); }
  finally {
    kbSourceJobs.delete(id);
    if (button?.isConnected) button.disabled = !$('adminWordSource').value;
  }
}
async function kbDownloadShared(index) {
  const source = kbSharedSources[index];
  if (!source || kbSourceJobs.has(source.id)) return;
  kbSourceJobs.add(source.id);
  kbSharedRender();
  try {
    await kbEnsure();
    const data = await window.WHFiles.downloadSource(source);
    if (typeof data.name !== 'string' || !Object.hasOwn(kbKinds, data.kind) || !Array.isArray(data.words) || !data.words.length || !data.words.every(word => typeof word === 'string' && /^[a-z]{2,40}$/.test(word))) throw new Error('Format sumber tidak valid.');
    const words = [...new Set(data.words)].sort();
    const wordSet = new Set(words);
    const item = { id: 'shared-' + source.id, name: data.name.slice(0, 40), kind: data.kind, words, sci: Array.isArray(data.sci) ? data.sci.filter(word => wordSet.has(word)) : [], added: Date.now() };
    await kbDbPut(item);
    KB.src = [...KB.src.filter(local => local.id !== item.id), item];
    kbBuildIdx();
    kbRender(true);
    toast('Sumber diunduh ke Eksplor Kata.');
  } catch (error) { toast(error.message || 'Gagal mengunduh sumber.'); }
  finally { kbSourceJobs.delete(source.id); kbSharedRender(); }
}

let KBUP = null;
function kbPick(file, publish = false) {
  const input = $(publish ? 'adminSourceUpload' : 'kbFile');
  if (input) input.value = '';
  if (!file || (publish && !window.WH_CLOUD?.isAdmin)) return;
  if (file.size > 40e6) { toast('File terlalu besar (maks 40 MB)'); return; }
  const r = new FileReader();
  r.onload = () => {
    try {
      const tg = kbExtractTagged(r.result, file.name), words = tg.words;
      if (!words.length) throw new Error('tidak ada kata valid (huruf a–z, minimal 2 huruf)');
      KBUP = { publish, name: file.name.replace(/\.[^.]+$/, ''), words, sci: tg.sci, kind: tg.mixed ? 'campuran' : /tumbuh|plant|genus|species|powo|wcvp|gbif|flora/i.test(file.name) ? 'tumbuhan' : 'kata' };
      kbUpRender(); $('kbUpModal').style.display = 'flex';
    } catch (e) { toast('File tidak valid: ' + e.message); }
  };
  r.readAsText(file);
}
function kbUpRender() {
  const u = KBUP; if (!u) return;
  $('kbUpTitle').textContent = u.publish ? 'Unggah Sumber Bersama' : u.id ? 'Edit Sumber Kata' : 'Tambah Sumber Kata';
  $('kbUpSaveBtn').textContent = u.publish ? 'Terbitkan' : 'Simpan Sumber';
  $('kbUpSaveBtn').disabled = false;
  const kinds = [
    ['kata', 'Kata umum', 'Kosakata Indonesia yang disaring menurut bentuk kata.'],
    ['tumbuhan', 'Nama ilmiah', 'Nama tumbuhan atau hewan yang disaring menurut panjang dan famili.'],
    ['campuran', 'Campuran', 'Kata umum dan nama ilmiah dalam satu file.']
  ];
  $('kbUpBody').innerHTML = `<label class="status">Nama sumber<input type="text" id="kbUpName" value="${esc(u.name)}" maxlength="40"></label>
    <section><h3 class="stt">Jenis isi file</h3>${settingChoiceTable('kbk',u.kind,kinds,'','Jenis isi file')}</section>
    <div class="status"><b>${u.words.length.toLocaleString('id-ID')}</b> kata unik${u.sci?.length ? ` · ${u.sci.length.toLocaleString('id-ID')} nama ilmiah` : ''}<br>Contoh: ${u.words.slice(0, 8).map(esc).join(', ')}</div>
    <p class="status">${u.publish ? 'Anggota bisa mengunduh sumber ini dari Eksplor Kata.' : 'Disimpan di perangkat ini. Kata di kamus dilewati.'}</p>`;
}
function kbUpClose() { $('kbUpModal').style.display = 'none'; KBUP = null; }
async function kbUpSave() {
  const u = KBUP; if (!u) return;
  const name = ($('kbUpName').value || '').trim() || u.name, kind = (document.querySelector('input[name=kbk]:checked') || {}).value || 'kata';
  const x = { id: u.id || 's' + crypto.randomUUID(), name, kind, words: u.words, sci: u.sci || [], added: u.added || Date.now() };
  if (u.publish) {
    if (!window.WH_CLOUD?.isAdmin) return;
    const button = $('kbUpSaveBtn');
    if (button.disabled) return;
    button.disabled = true;
    try {
      await window.WHFiles.publishSource(x);
      if (KBUP === u) kbUpClose();
      toast('Sumber tersedia untuk diunduh anggota.');
    } catch (error) {
      toast(error.message || 'Gagal menerbitkan sumber.');
    } finally {
      if (KBUP === u) button.disabled = false;
    }
    return;
  }
  try { await kbDbPut(x); } catch (e) { toast('Gagal menyimpan: ' + ((e && e.message) || e)); return; }
  const index = KB.src.findIndex(item => item.id === x.id);
  if (index < 0) KB.src.push(x); else KB.src[index] = x;
  kbBuildIdx(); kbUpClose();
  toast(`${x.words.length.toLocaleString('id-ID')} kata dari “${name}” disimpan`); kbRender(true);
}
async function kbSrcDel(id) {
  const x = KB.src.find(y => y.id === id); if (!x) return;
  if (!await window.whConfirm(`Hapus sumber “${x.name}” (${x.words.length.toLocaleString('id-ID')} kata)? Kata yang sudah kamu tambahkan ke kamus tetap ada.`)) return;
  await kbDbDel(id); KB.src = KB.src.filter(y => y.id !== id); kbBuildIdx(); toast('Sumber dihapus'); kbRender(true);
}

// ---- kandidat untuk satu awalan ----
function kbCands(p, eq, md, localOnly = false) {      // md: 'start' (bawaan) atau 'end' (mode Akhiran di Eksplor); eq = kata yang sama persis dengan p ikut dihitung (pencarian kata di internet, bukan awalan)
  if (md === 'end') return kbCandsEnd(p);
  const out = new Map();
  const put = (w, srcs, plant) => {
    if ((w.length <= p.length && !(eq && w === p)) || !w.startsWith(p) || WSET.has(w) || kbIgnored(w)) return;
    let e = out.get(w); if (!e) out.set(w, e = { w, src: [], plant: true });
    srcs.forEach(n => { if (!e.src.includes(n)) e.src.push(n); }); if (!plant) e.plant = false;
  };
  if (KB.idx) for (let i = kbLower(KB.idx, p); i < KB.idx.length && KB.idx[i].w.startsWith(p); i++) put(KB.idx[i].w, KB.idx[i].src, KB.idx[i].plant);
  if (KBCFG.affix) kbAffixGen(p, eq).forEach(w => put(w, ['Imbuhan'], false));
  const o = localOnly ? null : KBO[p];
  if (o) { o.wikt.forEach(w => put(w, ['Wiktionary'], false)); o.wiki.forEach(w => put(w, ['Wikipedia'], false)); o.gbif.forEach(w => put(w, ['GBIF'], true)); (o.pubchem || []).forEach(w => put(w, ['PubChem'], true)); (o.chebi || []).forEach(w => put(w, ['ChEBI'], true)); (o.glr || []).forEach(w => put(w, ['Google LR'], false)); (o.alay || []).forEach(w => put(w, ['Kamus Alay'], false)); (o.wilayah || []).forEach(w => put(w, ['Wilayah ID'], false)); (o.javlex || []).forEach(w => put(w, ['Leksikon Jawa'], false)); (o.singkatan || []).forEach(w => put(w, ['Singkatan ID'], false)); (o.wikten || []).forEach(w => put(w, ['Wiktionary EN'], false)); (o.wikien || []).forEach(w => put(w, ['Wikipedia EN'], false)); (o.wikidata || []).forEach(w => put(w, ['Wikidata'], false)); (o.bio || []).forEach(w => put(w, ['Biologi+'], true)); (o.rxnav || []).forEach(w => put(w, ['Obat & Farmasi'], true)); (o.medis || []).forEach(w => put(w, ['Istilah Medis'], true)); (o.daerah || []).forEach(w => put(w, ['Bahasa Daerah'], false)); (o.kateglo || []).forEach(w => put(w, ['Kateglo/KBBI'], false)); (o.pasti || []).forEach(w => put(w, ['PASTI/Istilah'], false)); }      // kata yang sama dari beberapa sumber tampil sekali, sumbernya digabung
  const arr = [...out.values()];
  arr.forEach(e => {
    e.bad = kbCheck(e.w, e.plant); e.aff = !e.plant && kbAffix(e.w); e.p = p.length;
    e.info = o && o.gbifInfo ? o.gbifInfo.get(e.w) || null : null;
    if (!e.bad && KBCFG.gbifIN && e.info && e.src.length === 1 && e.src[0] === 'GBIF' && e.info.id === 0) e.bad = 'tidak tercatat di Indonesia (GBIF)';
  });
  arr.sort((a, b) => (a.bad ? 1 : 0) - (b.bad ? 1 : 0) || (b.aff ? 1 : 0) - (a.aff ? 1 : 0) || (a.w < b.w ? -1 : 1));
  return arr;
}
function kbSummary(prefix) {
  const key = KB.mode + prefix;
  if (KB.cc.has(key)) return KB.cc.get(key);
  if (KB.mode === 'end') return null;
  const candidates = kbCands(prefix,false,'start');
  const summary = {good:candidates.filter(candidate => !candidate.bad).length,total:candidates.length};
  KB.cc.set(key,summary);
  return summary;
}
let kbEndCountJob = null;
function kbRequestEndCounts(rows) {
  const needed = rows.filter(({s}) => !KB.cc.has('end' + s));
  if (!needed.length) return false;
  if (!KB.idx?.length) {
    for (const {s} of needed) KB.cc.set('end' + s,{good:0,total:0});
    return false;
  }
  let job = kbEndCountJob;
  if (!job || job.cache !== KB.cc || job.words !== WORDS) {
    job = kbEndCountJob = {cache:KB.cc,words:WORDS,pending:new Set(),active:new Set()};
    setTimeout(() => kbCountEndBatch(job),0);
  }
  for (const {s} of needed) if (!job.active.has(s)) job.pending.add(s);
  return true;
}
async function kbCountEndBatch(job) {
  while (kbEndCountJob === job && job.pending.size) {
    const targets = job.active = job.pending;
    job.pending = new Set();
    const trie = {next:new Map()};
    const counts = new Map();
    for (const suffix of targets) {
      let node = trie;
      for (let i = suffix.length - 1; i >= 0; i--) {
        const char = suffix[i];
        if (!node.next.has(char)) node.next.set(char,{next:new Map()});
        node = node.next.get(char);
      }
      node.summary = {good:0,total:0};
      counts.set('end' + suffix,node.summary);
    }
    const entries = KB.idx;
    for (let i = 0; i < entries.length; i++) {
      const {w,plant} = entries[i];
      let node = trie, allowed, good;
      for (let j = w.length - 1; j > 0; j--) {
        node = node.next.get(w[j]);
        if (!node) break;
        if (!node.summary) continue;
        allowed ??= !WSET.has(w) && !kbIgnored(w);
        if (!allowed) break;
        good ??= !kbCheck(w,plant);
        node.summary.total++;
        if (good) node.summary.good++;
      }
      if ((i + 1) % 4096 === 0) {
        await new Promise(resolve => setTimeout(resolve,0));
        if (kbEndCountJob !== job || job.cache !== KB.cc || job.words !== WORDS) break;
      }
    }
    if (kbEndCountJob !== job || job.cache !== KB.cc || job.words !== WORDS) break;
    for (const [key,summary] of counts) job.cache.set(key,summary);
    job.active.clear();
    if (KB.mode === 'end' && document.body.classList.contains('v-kb')) {
      const query = document.activeElement?.id === 'kbq' ? document.activeElement : null;
      const selection = query ? [query.selectionStart,query.selectionEnd] : null;
      kbRender(true,query?.id);
      if (selection && $('kbq')) $('kbq').setSelectionRange(...selection);
    }
  }
  if (kbEndCountJob === job) kbEndCountJob = null;
}
// ---- Detail akhiran dari kamus dan file unggahan ----
function kbEndWords(s, limit) {
  const words = [];
  for (const word of WORDS) {
    if (word.length <= s.length || !word.endsWith(s)) continue;
    words.push(word);
    if (words.length === limit) break;
  }
  return words;
}
function kbCandsEnd(prefix) {
  const candidates = [];
  for (const {w,src,plant} of KB.idx || []) {
    if (w.length <= prefix.length || !w.endsWith(prefix) || WSET.has(w) || kbIgnored(w)) continue;
    candidates.push({w,src:src.slice(),plant,bad:kbCheck(w,plant),aff:!plant && kbAffix(w),p:prefix.length,info:null});
  }
  candidates.sort((a,b) => Number(!!a.bad) - Number(!!b.bad) || Number(b.aff) - Number(a.aff) || (a.w < b.w ? -1 : 1));
  return candidates;
}
function kbMode(m) { KB.mode = m === 'end' ? 'end' : 'start'; KB.order = null; KB.open = ''; KB.tab = 'all'; KB.show = 80; kbRender(true); }

// ---- pencarian online (Wiktionary / Wikipedia Indonesia, GBIF). POWO tidak bisa dipanggil dari browser: lewat unggah file ----
async function kbWiki(base, p, into, onPage) {
  let cont = null;
  for (let page = 0; page < 6; page++) {
    const u = `${base}?action=query&list=allpages&apprefix=${encodeURIComponent(p)}&aplimit=500&apfilterredir=nonredirects&format=json&origin=*` + (cont ? `&apcontinue=${encodeURIComponent(cont)}` : '');
    const j = await kbWikimediaJson(u);
    ((j.query && j.query.allpages) || []).forEach(x => { if (!/^[A-Za-zÀ-ÿ]+$/.test(x.title)) return; const t = kbNorm(x.title); if (/^[a-z]+$/.test(t) && t.startsWith(p)) into.push(t); });
    if (onPage) onPage();      // halaman pertama langsung dilaporkan supaya kata yang sudah ada tampil tanpa menunggu halaman berikutnya
    cont = j.continue && j.continue.apcontinue; if (!cont) break;
  }
}
let wikiRetryAt = 0, wikiNextRequest = 0;
const wikiCache = new Map();
function kbWikimediaJson(url) {
  const cached = wikiCache.get(url);
  if (cached && cached.until > Date.now()) return cached.result;
  const entry = { until: Infinity, result: null };
  entry.result = kbWikimediaFetch(url).then(response => response.json()).then(data => {
    entry.until = Date.now() + 10 * 60 * 1000;
    if (wikiCache.size > 128) wikiCache.delete(wikiCache.keys().next().value);
    return data;
  }).catch(error => { wikiCache.delete(url); throw error; });
  wikiCache.set(url, entry);
  return entry.result;
}
async function kbWikimediaFetch(url) {
  if (Date.now() < wikiRetryAt) throw new Error('HTTP 429');
  const start = Math.max(Date.now(), wikiNextRequest);
  wikiNextRequest = start + 250;
  if (start > Date.now()) await new Promise(resolve => setTimeout(resolve, start - Date.now()));
  if (Date.now() < wikiRetryAt) throw new Error('HTTP 429');
  const response = await fetch(url, { signal: AbortSignal.timeout(8000) });
  if (response.status === 429) {
    const header = response.headers.get('Retry-After');
    const now = Date.now();
    const retry = header && Number.isFinite(Number(header)) ? Number(header) * 1000 : Date.parse(header) - now;
    wikiRetryAt = Math.max(wikiRetryAt, now + Math.min(8000, Math.max(2500, Number.isFinite(retry) ? retry : 4000)));
  }
  if (!response.ok) throw new Error('HTTP ' + response.status);
  return response;
}
let KBPT = 0;
function kbProgress() { const t = Date.now(); if (t - KBPT > 400) { KBPT = t; if (document.body.classList.contains('v-kb')) kbRender(true); } }
// GBIF: genus + famili semua makhluk hidup. Game tampaknya hanya menerima takson yang tercatat di Indonesia, jadi tiap nama dicek ke GBIF (country=ID)
const kbGbifGet = async (p, rank) => { const r = await kbTimed(fetch(`https://api.gbif.org/v1/species/suggest?q=${encodeURIComponent(p)}&rank=${rank}&limit=100`), 6000); if (!r.ok) throw new Error('HTTP ' + r.status); return kbTimed(r.json(), 6000); };
async function kbGbif(p, o, part) {      // tahap 1: genus dan famili; tiap daftar langsung dicatat dan dilaporkan begitu datang
  await Promise.all(['GENUS', 'FAMILY'].map(rank => kbGbifGet(p, rank).catch(() => []).then(l => {
    l.forEach(x => {
      const t = kbNorm(x.canonicalName || '');
      if (/^[a-z]+$/.test(t) && t.startsWith(p) && !o.gbifInfo.has(t)) { o.gbifInfo.set(t, { w: t, key: x.key || x.nubKey, rank: x.rank, kingdom: x.kingdom, id: null, sp: false }); o.gbif.push(t); }
    });
    if (part) part();
  })));
  if (KBCFG.gbifIN) await kbGbifCheck(o);
}
async function kbGbifSp(p, o) {      // tahap 2: epitet spesies (kata kedua nama ilmiah), mis. aliumbellatus dari Lupinus aliumbellatus
  const l = await kbGbifGet(p, 'SPECIES');
  l.forEach(x => {
    const t = kbNorm(((x.canonicalName || '').split(' ')[1]) || '');
    if (/^[a-z]+$/.test(t) && t.startsWith(p) && !o.gbifInfo.has(t)) { o.gbifInfo.set(t, { w: t, key: x.key || x.nubKey, rank: 'SPECIES', kingdom: x.kingdom, id: null, sp: true }); o.gbif.push(t); }
  });
}
// cek catatan di Indonesia per nama (hanya bila opsi "Hanya yang tercatat di Indonesia" menyala)
async function kbGbifCheck(o) {
  const todo = [...o.gbifInfo.values()].filter(e => e.key && !e.sp && e.id === null && !WSET.has(e.w) && !kbIgnored(e.w) && !kbCheck(e.w, true)).slice(0, 150);
  o.gbifTotal = todo.length; o.gbifChecked = 0;
  const worker = async () => {
    while (todo.length) {
      const e = todo.pop();
      try { const r = await fetch(`https://api.gbif.org/v1/occurrence/count?taxonKey=${e.key}&country=ID`); e.id = r.ok ? +(await r.text()) : null; } catch (x) { e.id = null; }
      o.gbifChecked++; kbProgress();
    }
  };
  await Promise.all([1, 2, 3, 4, 5, 6].map(worker));
}
// salin "sk cek kata1 kata2 …" (maks 15 kata, sesuai batas bot) ke clipboard; klik lagi untuk batch berikutnya
const KBCP = {};
const KB_COPY_BATCH = 15;
function kbCopyPageLabel(index, pages) { return (pages ? index + 1 : 0) + '/' + pages; }
function kbCopyList(p) { const cs = kbCands(p, false, p === solveExplorePrefix ? $('solveExploreMode').dataset.mode : KB.mode), ok = cs.filter(c => !c.bad), rej = cs.filter(c => c.bad); return ok.concat(rej).map(c => c.w); }
function kbCopyBot(p) {
  const all = kbCopyList(p); if (!all.length) { toast('Tidak ada kata untuk disalin'); return; }
  const SZ = KB_COPY_BATCH, total = Math.ceil(all.length / SZ); let i = (KBCP[p] || 0) % total;
  const batch = all.slice(i * SZ, i * SZ + SZ), text = 'sk cek ' + batch.join(' ');
  const done = () => { KBCP[p] = (i + 1) % total; toast(`Disalin ${batch.length} kata` + (total > 1 ? ` (${i + 1}/${total})` : '')); kbRender(true); };
  kbWriteClipboard(text, done);
}
function kbWriteClipboard(text, done) {
  const fallback = () => {
    const input = document.createElement('textarea');
    input.value = text; input.style.cssText = 'position:fixed;opacity:0';
    document.body.appendChild(input); input.select();
    let copied = false;
    try { copied = document.execCommand('copy'); } catch {}
    input.remove();
    if (copied) done(); else toast('Clipboard tidak bisa ditulis.');
  };
  if (navigator.clipboard?.writeText) navigator.clipboard.writeText(text).then(done, fallback);
  else fallback();
}
async function kbIgnoreWords(p, ws) {
  if (!ws.length) return;
  if (ws.length > 30 && !await window.whConfirm(`Abaikan ${ws.length.toLocaleString('id-ID')} kata terpilih? Kamu bisa memulihkannya dari daftar Kata yang Diabaikan.`, {title:'Abaikan Kata',acceptLabel:'Abaikan'})) return;
  ws.forEach(kbRememberIgnored); kbSaveIgn(); kbMark(p, true, 'abaikan kandidat'); KB.cc = new Map(); kbRender(true);
  toast(`${ws.length.toLocaleString('id-ID')} kata diabaikan.`);
  return true;
}
// Wiktionary Indonesia memuat entri banyak bahasa. Buang yang jelas bahasa lain (kategori "fr:", "en:", dst. tanpa "id:")
async function kbWiktIndo(list, p) {
  const cand = [...new Set(list)].filter(w => w.length > p.length && !WSET.has(w) && !kbIgnored(w) && !kbCheck(w, false)).slice(0, 600);
  const info = new Map();
  for (let i = 0; i < cand.length; i += 50) {
    const titles = cand.slice(i, i + 50).join('|'); let cont = null;
    for (let k = 0; k < 4; k++) {
      const u = `https://id.wiktionary.org/w/api.php?action=query&titles=${encodeURIComponent(titles)}&prop=categories&cllimit=max&format=json&origin=*` + (cont ? `&clcontinue=${encodeURIComponent(cont)}` : '');
      const j = await kbWikimediaJson(u);
      Object.values((j.query && j.query.pages) || {}).forEach(pg => {
        let e = info.get(pg.title); if (!e) info.set(pg.title, e = { id: false, other: false });
        (pg.categories || []).forEach(c => { const n = c.title.replace(/^Kategori:/, ''); if (/^id:/.test(n)) e.id = true; else if (/^[a-z]{2,3}:/.test(n)) e.other = true; });
      });
      cont = j.continue && j.continue.clcontinue; if (!cont) break;
    }
  }
  const drop = new Set(); info.forEach((e, t) => { if (e.other && !e.id) drop.add(t); });
  return drop;
}
const kbTimed = (pr, ms) => Promise.race([pr, new Promise((_, rj) => setTimeout(() => rj(new Error('timeout')), ms))]);
function kbNameWords(terms, p, out) {      // tiap kata (huruf saja) dari nama yang berawalan p; duplikat dibuang
  terms.forEach(t => String(t || '').split(/[^A-Za-z]+/).forEach(x => { const w = kbNorm(x); if (w.length > p.length && w.startsWith(p) && !out.includes(w)) out.push(w); }));
}
async function kbPubchem(p, o) {      // PubChem: nama senyawa (autocomplete, tanpa API key). Opsional, mati secara bawaan
  const r = await kbTimed(fetch(`https://pubchem.ncbi.nlm.nih.gov/rest/autocomplete/compound/${encodeURIComponent(p)}/json?limit=100`), 6000); if (!r.ok) throw new Error('HTTP ' + r.status);
  const j = await r.json(); kbNameWords((j.dictionary_terms && j.dictionary_terms.compound) || [], p, o.pubchem);
}
async function kbChebi(p, o) {      // ChEBI (lewat EBI OLS): nama senyawa. Opsional, mati secara bawaan
  const r = await kbTimed(fetch(`https://www.ebi.ac.uk/ols4/api/suggest?q=${encodeURIComponent(p)}&ontology=chebi&rows=100`), 6000); if (!r.ok) throw new Error('HTTP ' + r.status);
  const j = await r.json(); kbNameWords(((j.response && j.response.docs) || []).map(d => d.autosuggest), p, o.chebi);
}
let KB_GLR_CACHE = null, KB_ALAY_CACHE = null, KB_WIL_CACHE = null, KB_SING_CACHE = null;
async function kbGlr(p, o) {      // Google Language Resources: korpus Jawa & Sunda (di-cache di memori)
  if (!KB_GLR_CACHE) {
    const urls = [
      'https://raw.githubusercontent.com/google/language-resources/master/jv/data/prompts.txt',
      'https://raw.githubusercontent.com/google/language-resources/master/su/data/prompts.txt'
    ];
    const set = new Set();
    const res = await Promise.all(urls.map(u => kbTimed(fetch(u), 8000).then(r => r.ok ? r.text() : '').catch(() => '')));
    res.forEach(txt => {
      txt.split(/[^A-Za-z]+/).forEach(x => { const w = kbNorm(x); if (w.length >= 2) set.add(w); });
    });
    if (!set.size) throw new Error('Kosong');
    KB_GLR_CACHE = [...set].sort();
  }
  for (const w of KB_GLR_CACHE) { if (w.length > p.length && w.startsWith(p) && !o.glr.includes(w)) o.glr.push(w); }
}
async function kbAlay(p, o) {      // nasalsabila/kamus-alay: CSV singkatan & padanan baku (di-cache di memori)
  if (!KB_ALAY_CACHE) {
    const r = await kbTimed(fetch('https://raw.githubusercontent.com/nasalsabila/kamus-alay/master/colloquial-indonesian-lexicon.csv'), 8000);
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const txt = await r.text(), set = new Set();
    txt.split(/\r?\n/).slice(1).forEach(line => {
      const cols = line.split(',');
      [cols[0], cols[1]].forEach(c => String(c || '').split(/[^A-Za-z]+/).forEach(x => { const w = kbNorm(x); if (w.length >= 2) set.add(w); }));
    });
    if (!set.size) throw new Error('Kosong');
    KB_ALAY_CACHE = [...set].sort();
  }
  for (const w of KB_ALAY_CACHE) { if (w.length > p.length && w.startsWith(p) && !o.alay.includes(w)) o.alay.push(w); }
}
async function kbWilayah(p, o) {      // cahyadsn/wilayah: seluruh nama desa, kecamatan, kabupaten, provinsi Indonesia (di-cache di memori)
  if (!KB_WIL_CACHE) {
    const r = await kbTimed(fetch('https://raw.githubusercontent.com/cahyadsn/wilayah/master/db/wilayah.sql'), 12000);
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const txt = await r.text(), set = new Set();
    const re = /'[\d.]+'\s*,\s*'([^']+)'/g;
    let m;
    while ((m = re.exec(txt)) !== null) {
      m[1].split(/[^A-Za-z]+/).forEach(x => { const w = kbNorm(x); if (w.length >= 2) set.add(w); });
    }
    if (!set.size) throw new Error('Kosong');
    KB_WIL_CACHE = [...set].sort();
  }
  for (const w of KB_WIL_CACHE) { if (w.length > p.length && w.startsWith(p) && !o.wilayah.includes(w)) o.wilayah.push(w); }
}
async function kbJavlex(p, o) {      // Wiktionary Bahasa Jawa (jv.wiktionary.org — cepat, tanpa login)
  await kbWiki('https://jv.wiktionary.org/w/api.php', p, o.javlex);
}
async function kbSingkatan(p, o) {      // Wiktionary ID: Lampiran Daftar singkatan dan akronim dalam bahasa Indonesia (di-cache di memori)
  if (!KB_SING_CACHE) {
    const j = await kbWikimediaJson('https://id.wiktionary.org/w/api.php?action=parse&page=Lampiran:Daftar_singkatan_dan_akronim_dalam_bahasa_Indonesia&prop=wikitext&format=json&origin=*');
    const wt = (j && j.parse && j.parse.wikitext && j.parse.wikitext['*']) || '';
    const set = new Set();
    wt.split(/\r?\n/).forEach(line => {
      // Ambil entri daftar (* '''NKKBS''' atau * [[NKKBS]] atau * NKKBS - ...)
      const m = line.match(/^\s*\*\s*(?:'{2,3}|\[\[)?([A-Za-z][A-Za-z0-9./-]{1,20})/);
      if (m) {
        const w = kbNorm(m[1]);
        if (w.length >= 2) set.add(w);
      }
    });
    if (!set.size) throw new Error('Kosong');
    KB_SING_CACHE = [...set].sort();
  }
  for (const w of KB_SING_CACHE) { if (w.length > p.length && w.startsWith(p) && !o.singkatan.includes(w)) o.singkatan.push(w); }
}
async function kbWiktEn(p, o) {
  await kbWiki('https://en.wiktionary.org/w/api.php', p, o.wikten);
}
async function kbWikiEn(p, o) {
  await kbWiki('https://en.wikipedia.org/w/api.php', p, o.wikien);
}
async function kbWikidata(p, o) {
  const urls = ['id', 'en'].map(lang => `https://www.wikidata.org/w/api.php?action=wbsearchentities&search=${encodeURIComponent(p)}&language=${lang}&uselang=${lang}&limit=50&format=json&origin=*`);
  const res = await Promise.allSettled(urls.map(u => kbTimed(fetch(u), 6000).then(r => r.ok ? r.json() : null)));
  const terms = [];
  res.forEach(r => { if (r.status === 'fulfilled' && r.value && Array.isArray(r.value.search)) r.value.search.forEach(it => { if (it.label) terms.push(it.label); if (Array.isArray(it.aliases)) terms.push(...it.aliases); }); });
  kbNameWords(terms, p, o.wikidata);
}
async function kbBio(p, o) {      // Biologi & Taksonomi tambahan: iNaturalist, Catalogue of Life, WoRMS
  const jobs = [
    kbTimed(fetch(`https://api.inaturalist.org/v1/taxa/autocomplete?q=${encodeURIComponent(p)}&per_page=30`), 6000).then(r => r.ok ? r.json() : null).then(j => ((j && j.results) || []).map(x => x.name)),
    kbTimed(fetch(`https://api.checklistbank.org/dataset/3LR/nameusage/suggest?q=${encodeURIComponent(p)}&limit=50`), 6000).then(r => r.ok ? r.json() : null).then(j => ((j && j.suggestions) || []).map(x => x.match)),
    kbTimed(fetch(`https://www.marinespecies.org/rest/AphiaRecordsByName/${encodeURIComponent(p)}%25?like=true&marine_only=false`), 6000).then(r => r.ok ? r.json() : null).then(j => Array.isArray(j) ? j.map(x => x.scientificname) : [])
  ];
  const res = await Promise.allSettled(jobs);
  const terms = [];
  let ok = 0;
  res.forEach(r => { if (r.status === 'fulfilled' && Array.isArray(r.value)) { ok++; terms.push(...r.value); } });
  if (!ok) throw new Error('Gagal memuat Biologi+');
  kbNameWords(terms, p, o.bio);
}
async function kbRxnav(p, o) {      // Obat & Farmasi: NLM RxTerms (RxNorm) & openFDA
  const jobs = [
    kbTimed(fetch(`https://clinicaltables.nlm.nih.gov/api/rxterms/v3/search?terms=${encodeURIComponent(p)}&maxList=80`), 6000).then(r => r.ok ? r.json() : null).then(j => Array.isArray(j && j[1]) ? j[1] : []),
    kbTimed(fetch(`https://api.fda.gov/drug/ndc.json?search=generic_name:${encodeURIComponent(p)}*+brand_name:${encodeURIComponent(p)}*&limit=30`), 6000).then(r => r.ok ? r.json() : null).then(j => ((j && j.results) || []).flatMap(x => [x.generic_name, x.brand_name]))
  ];
  const res = await Promise.allSettled(jobs);
  const terms = [];
  let ok = 0;
  res.forEach(r => { if (r.status === 'fulfilled' && Array.isArray(r.value)) { ok++; terms.push(...r.value); } });
  if (!ok) throw new Error('Gagal memuat Obat & Farmasi');
  kbNameWords(terms, p, o.rxnav);
}
async function kbMedis(p, o) {      // Istilah Medis: NLM ICD-10-CM & MedlinePlus Conditions
  const jobs = [
    kbTimed(fetch(`https://clinicaltables.nlm.nih.gov/api/icd10cm/v3/search?sf=name&terms=${encodeURIComponent(p)}&maxList=80`), 6000).then(r => r.ok ? r.json() : null).then(j => Array.isArray(j && j[3]) ? j[3].map(r => r[1] || r[0]) : []),
    kbTimed(fetch(`https://clinicaltables.nlm.nih.gov/api/conditions/v3/search?terms=${encodeURIComponent(p)}&maxList=80`), 6000).then(r => r.ok ? r.json() : null).then(j => Array.isArray(j && j[1]) ? j[1] : [])
  ];
  const res = await Promise.allSettled(jobs);
  const terms = [];
  let ok = 0;
  res.forEach(r => { if (r.status === 'fulfilled' && Array.isArray(r.value)) { ok++; terms.push(...r.value); } });
  if (!ok) throw new Error('Gagal memuat Istilah Medis');
  kbNameWords(terms, p, o.medis);
}
async function kbDaerah(p, o) {      // Bahasa Daerah tambahan: Wiktionary Sunda, Melayu, Minangkabau, Banjar, Bali
  const wikis = ['su', 'ms', 'min', 'bjn', 'ban'].map(c => `https://${c}.wiktionary.org/w/api.php`);
  const res = await Promise.allSettled(wikis.map(u => kbTimed(kbWiki(u, p, o.daerah), 6000)));
  if (!res.some(r => r.status === 'fulfilled')) throw new Error('Gagal memuat Bahasa Daerah');
}
let KB_KATEGLO_CACHE = null;
async function kbKateglo(p, o) {      // Kateglo / korpus KBBI terbuka (di-cache di memori)
  if (!KB_KATEGLO_CACHE) {
    const r = await kbTimed(fetch('https://raw.githubusercontent.com/damzaky/kumpulan-kata-bahasa-indonesia-KBBI/master/list_1.0.0.txt'), 10000);
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const txt = await r.text(), set = new Set();
    txt.split(/[^A-Za-z]+/).forEach(x => { const w = kbNorm(x); if (w.length >= 2) set.add(w); });
    if (!set.size) throw new Error('Kosong');
    KB_KATEGLO_CACHE = [...set].sort();
  }
  for (const w of KB_KATEGLO_CACHE) { if (w.length > p.length && w.startsWith(p) && !o.kateglo.includes(w)) o.kateglo.push(w); }
}
async function kbPasti(p, o) {      // PASTI / Glosarium istilah Indonesia (prefixsearch Wiktionary ID, case-insensitive + 1x retry ringan)
  const url = `https://id.wiktionary.org/w/api.php?action=query&list=prefixsearch&pssearch=${encodeURIComponent(p)}&pslimit=50&format=json&origin=*`;
  let j;
  try {
    j = await kbWikimediaJson(url);
  } catch (err) {
    await new Promise(r => setTimeout(r, 700));
    j = await kbWikimediaJson(url);
  }
  const terms = ((j && j.query && j.query.prefixsearch) || []).map(x => String(x.title || '').replace(/^[^:]+:/, ''));
  kbNameWords(terms, p, o.pasti);
}
async function kbFindQ(p, onPart) {      // bertingkat. Tahap 1 (cepat): Wiktionary, Wikipedia, GBIF genus dan famili. Tahap 2: sumber tambahan yang diaktifkan di pengaturan.
  const o = KBO[p] = { state: 'load', wikt: [], wiki: [], gbif: [], err: [], dropped: 0, gbifInfo: new Map(), gbifTotal: 0, gbifChecked: 0, pubchem: [], chebi: [], glr: [], alay: [], wilayah: [], javlex: [], singkatan: [], wikten: [], wikien: [], wikidata: [], bio: [], rxnav: [], medis: [], daerah: [], kateglo: [], pasti: [] };
  const part = () => { try { onPart && onPart(); } catch (e) { } }, jobs = [], more = [];
  if (KBCFG.wikt) jobs.push((async () => {
    const words = [];
    try { await kbWiki('https://id.wiktionary.org/w/api.php',p,words); }
    catch (error) { kbSourceFailure(o,'Wiktionary',error); }
    if (!words.length) return;
    try {
      const drop = await kbTimed(kbWiktIndo(words,p),6000);
      o.dropped = drop.size; o.droppedList = [...drop].sort();
      o.wikt = words.filter(w => !drop.has(w));
    } catch (e) { o.langErr = true; o.wikt = words; }
  })().catch(error => kbSourceFailure(o, 'Wiktionary', error)).then(part));
  if (KBCFG.wiki) jobs.push(kbWiki('https://id.wikipedia.org/w/api.php', p, o.wiki, part).catch(error => kbSourceFailure(o, 'Wikipedia', error)).then(part));
  if (KBCFG.gbif) jobs.push(kbGbif(p, o, part).catch(error => kbSourceFailure(o, 'GBIF', error)).then(part));
  await Promise.race([Promise.all(jobs), new Promise(r => setTimeout(r, 8000))]); o.state = 'done'; part();
  if (CURA !== p && !document.body.classList.contains('v-kb')) return;
  if (KBCFG.gbif && KBCFG.gbifSp) more.push(kbGbifSp(p, o).catch(error => kbSourceFailure(o, 'GBIF', error)).then(part));
  if (KBCFG.pubchem) more.push(kbPubchem(p, o).catch(error => kbSourceFailure(o, 'PubChem', error)).then(part));
  if (KBCFG.chebi) more.push(kbChebi(p, o).catch(error => kbSourceFailure(o, 'ChEBI', error)).then(part));
  if (KBCFG.glr) more.push(kbGlr(p, o).catch(error => kbSourceFailure(o, 'Google LR', error)).then(part));
  if (KBCFG.alay) more.push(kbAlay(p, o).catch(error => kbSourceFailure(o, 'Kamus Alay', error)).then(part));
  if (KBCFG.wilayah) more.push(kbWilayah(p, o).catch(error => kbSourceFailure(o, 'Wilayah ID', error)).then(part));
  if (KBCFG.javlex) more.push(kbJavlex(p, o).catch(error => kbSourceFailure(o, 'Leksikon Jawa', error)).then(part));
  if (KBCFG.singkatan) more.push(kbSingkatan(p, o).catch(error => kbSourceFailure(o, 'Singkatan ID', error)).then(part));
  if (KBCFG.wikten) more.push(kbWiktEn(p, o).catch(error => kbSourceFailure(o, 'Wiktionary EN', error)).then(part));
  if (KBCFG.wikien) more.push(kbWikiEn(p, o).catch(error => kbSourceFailure(o, 'Wikipedia EN', error)).then(part));
  if (KBCFG.wikidata) more.push(kbWikidata(p, o).catch(error => kbSourceFailure(o, 'Wikidata', error)).then(part));
  if (KBCFG.bio) more.push(kbBio(p, o).catch(error => kbSourceFailure(o, 'Biologi+', error)).then(part));
  if (KBCFG.rxnav) more.push(kbRxnav(p, o).catch(error => kbSourceFailure(o, 'Obat & Farmasi', error)).then(part));
  if (KBCFG.medis) more.push(kbMedis(p, o).catch(error => kbSourceFailure(o, 'Istilah Medis', error)).then(part));
  if (KBCFG.daerah) more.push(kbDaerah(p, o).catch(error => kbSourceFailure(o, 'Bahasa Daerah', error)).then(part));
  if (KBCFG.kateglo) more.push(kbKateglo(p, o).catch(error => kbSourceFailure(o, 'Kateglo/KBBI', error)).then(part));
  if (KBCFG.pasti) more.push(kbPasti(p, o).catch(error => kbSourceFailure(o, 'PASTI/Istilah', error)).then(part));
  if (more.length) { o.more = true; part(); await Promise.race([Promise.all(more), new Promise(r => setTimeout(r, 7000))]); o.more = false; part(); }
}
// ---- Kata di luar kamus yang pernah terdeteksi OCR (disimpan permanen sampai ditambahkan ke kamus) ----
const OOD_RAW = lsGet('wh_ood_v1', null);
const OOD = Object.assign({}, OOD_RAW || {});
let OOD_SEEDED = false;
const oodSave = () => lsSet('wh_ood_v1', OOD);
function oodRecord(w, inMatch) {
  w = clean(w); if (!w || w.length < 2 || WSET.has(w)) return;
  const cur = OOD[w];
  OOD[w] = { n: (cur && cur.n ? cur.n : 0) + 1, ts: Date.now() };
  oodSave();
  if (inMatch) {
    if (!Array.isArray(AD.ood)) AD.ood = [];
    if (!AD.ood.includes(w)) { AD.ood.push(w); adSave(); }
  }
}
function oodDrop(ws) {
  let ch = false, ach = false;
  ws.forEach(w => {
    if (OOD[w]) { delete OOD[w]; ch = true; }
    if (Array.isArray(AD.ood) && AD.ood.includes(w)) { AD.ood = AD.ood.filter(x => x !== w); ach = true; }
  });
  if (ch) oodSave();
  if (ach) adSave();
}
function oodSeed() {
  if (!WSET.size) return;
  let ch = false, ach = false;
  // Bersihkan kata yang sudah masuk kamus
  Object.keys(OOD).forEach(w => { if (WSET.has(w)) { delete OOD[w]; ch = true; } });
  // Pastikan log match saat ini ikut tercatat
  if (!Array.isArray(AD.ood)) AD.ood = [];
  (AD.log || []).forEach(e => {
    const w = e && e.w ? clean(e.w) : '';
    if (w && w.length >= 2 && !WSET.has(w)) {
      if (!OOD[w]) { OOD[w] = { n: 1, ts: Date.now() }; ch = true; }
      if (!AD.ood.includes(w)) { AD.ood.push(w); ach = true; }
    }
  });
  // Pertama kali: impor kata di luar kamus dari match tersimpan
  if (!OOD_SEEDED && OOD_RAW === null) {
    OOD_SEEDED = true;
    (MATCHES || []).forEach(m => {
      const ts = m && m.ts ? Date.parse(m.ts) || Date.now() : Date.now();
      const ws = new Set();
      ((m && m.log) || []).forEach(e => { if (e && e.w) ws.add(clean(e.w)); });
      ws.forEach(w => {
        if (w && w.length >= 2 && !WSET.has(w)) {
          const cur = OOD[w];
          OOD[w] = { n: (cur ? cur.n : 0) + 1, ts: Math.max(cur ? cur.ts : 0, ts) };
          ch = true;
        }
      });
    });
  } else OOD_SEEDED = true;
  if (ch || OOD_RAW === null) oodSave();
  if (ach) adSave();
}
function oodMatchWords() {
  const out = [], seen = new Set();
  const add = w => { w = clean(w); if (w && w.length >= 2 && !WSET.has(w) && !seen.has(w)) { seen.add(w); out.push(w); } };
  (AD.ood || []).forEach(add);
  (AD.log || []).forEach(e => { if (e && e.w) add(e.w); });
  return out;
}
function oodPending() { return oodMatchWords(); }
function oodMatchTraps() {
  const cnt = new Map();
  (AD.log || []).forEach(e => {
    const t = clean((e && e.t) || '');
    if (!t || t.length < ocrMin() || t.length > MAXABS[GM]) return;
    cnt.set(t, (cnt.get(t) || 0) + 1);
  });
  const inMine = getSM(), out = [];
  cnt.forEach((n, t) => {
    if (inMine.has(t) || BL.has(t) || VALIDM.has(t)) return;
    const tot = startCount(t), ec = endCount(t);
    if (tot > CFG.maxSolve && !isTrapLike(t)) return;
    out.push({ t, n, tot, ec });
  });
  out.sort((a, b) => a.tot - b.tot || b.ec - a.ec || (a.t < b.t ? -1 : 1));
  return out;
}
function trapPending() { return oodMatchTraps(); }
const SOLVE_INVENTORY = lsGet('wh_solve_inventory_v1', {}) || {};
function queueInboxSolve(prefixes) {
  const eligible = [...new Set(prefixes)].filter(t => /^[a-z]{1,7}$/.test(t));
  const added = eligible.filter(t => !Object.hasOwn(SOLVE_INVENTORY, t));
  if (!added.length) {
    toast(eligible.length ? 'Sudah ada di Inbox Solve.' : 'Pilih trap dengan 1–7 huruf.');
    return;
  }
  const ts = Date.now();
  for (const t of added) SOLVE_INVENTORY[t] = {initial:localStartCount(t), ts};
  lsSet('wh_solve_inventory_v1', SOLVE_INVENTORY);
  $('inboxModal').querySelector('[data-inbox="solve"] small').textContent = Object.keys(SOLVE_INVENTORY).length;
  if ($('researchList')) researchRender();
  toast(`${added.length.toLocaleString('id-ID')} trap masuk Inbox Solve.`);
}
function inboxSolveButton(action, label = '', cls = '') {
  return `<button type="button" class="inbox-solve-add ${cls}" aria-label="Masukkan ke Inbox Solve" title="Masukkan ke Inbox Solve" onclick="event.stopPropagation();${action}">${label ? compactActionLabel('inbox',label) : '<span class="ms" aria-hidden="true">inbox</span>'}</button>`;
}
const SOLVE_INBOX_PAGE = 50;
const SOLVE_INBOX_UI = { selected: new Set(), len: '', group: '', count: '', bot: '', solveStatus: '', triggerStatus:'', sort: {key:'date',dir:-1}, copy: 0, limit: SOLVE_INBOX_PAGE };
function researchShowMore() { SOLVE_INBOX_UI.limit += SOLVE_INBOX_PAGE; const b = $('inboxBody'), y = b ? b.scrollTop : 0; researchRender(); if (b) b.scrollTop = y; }
function solveCounts(t) {
  const local = localStartCount(t), bot = botCount(t, 'sol');
  return { local, bot, same: bot !== undefined && bot === local, different: bot !== undefined && bot !== local };
}
function solveBotBatch(prefixes, index) {
  const sorted = prefixes.slice().sort((a, b) => Number(botCount(a, 'sol') !== undefined) - Number(botCount(b, 'sol') !== undefined));
  const pages = Math.ceil(sorted.length / 5);
  const page = pages ? index % pages : 0;
  return { batch: sorted.slice(page * 5, page * 5 + 5), page, pages };
}
function solveCopyLabel(prefixes, index) {
  const { page, pages } = solveBotBatch(prefixes, index);
  return kbCopyPageLabel(page, pages);
}
async function copySolveToBot(prefixes, index) {
  if (!prefixes.length) return false;
  const command = 'sk trap ' + solveBotBatch(prefixes, index).batch.join(' ');
  try {
    await navigator.clipboard.writeText(command);
    toast('Disalin: ' + command);
    return true;
  } catch (_) {
    toast('Clipboard tidak bisa ditulis.');
    return false;
  }
}
function matchResearch() {
  const found = new Map();
  for (const entry of AD.log || []) {
    const t = clean(entry.t || '');
    if (t && !found.has(t)) found.set(t, entry.initialSolve ?? startCount(t));
  }
  return [...found].filter(([t, count]) => count <= 2 && !solveCounts(t).same);
}
function sortableInboxHead(label, key, sort, handler, cls = '') {
  if (label === 'Solve' || label === 'Trigger') {
    const active = sort.key.startsWith(label.toLowerCase()) && Object.hasOwn(TRAP_METRIC_LABELS, sort.key);
    return `<th scope="col" class="${cls}"${active ? ` aria-sort="${sort.dir > 0 ? 'ascending' : 'descending'}"` : ''}>${trapMetricHead(label,sort,handler,'inbox-sort-head')}</th>`;
  }
  const active = sort.key === key;
  return `<th scope="col" class="${cls}"${active ? ` aria-sort="${sort.dir > 0 ? 'ascending' : 'descending'}"` : ''}><button type="button" class="inbox-sort-head" onclick="${handler}('${key}')">${label}${active ? `<span class="ms" aria-hidden="true">${sort.dir > 0 ? 'arrow_upward' : 'arrow_downward'}</span>` : ''}</button></th>`;
}
function setInboxSort(state, key, descending = ['ratio','trigger','date']) {
  state.dir = state.key === key ? -state.dir : (descending.includes(key) || key.startsWith('trigger')) ? -1 : 1;
  state.key = key;
}
function inboxSortRows(rows, sort) {
  return rows.sort((a,b) => {
    const source = Object.hasOwn(TRAP_METRIC_LABELS, sort.key);
    const x = source ? trapMetricValue(a,sort.key) : a[sort.key], y = source ? trapMetricValue(b,sort.key) : b[sort.key];
    return compareTrapValues(x,y,sort.dir) || a.t.localeCompare(b.t);
  });
}
function inboxRatio(ec, total) { return total ? ec / total : ec ? Infinity : 0; }
function inboxRatioCell(ec, total) {
  return `<td class="ood-trap-ratio"><span class="ood-ratio-value"><span>${inboxRatio(ec,total) === Infinity ? '<span class="ms ratio-infinite" aria-label="Tak terbatas">all_inclusive</span>' : fmtR(inboxRatio(ec,total))}</span>${strength(ec,total,total)}</span></td>`;
}
function inboxGroup(t, groups) {
  const index = groups.findIndex(group => group.suffixes.includes(t));
  return index < 0 ? '' : '#' + (index + 1) + (groups[index].name ? ' ' + groups[index].name : '');
}
function inboxRowMenu(event, scope, t) {
  const status = oodTrapStatus({t}, 'dictionary');
  const choices = [
    ['valid','check','Valid',status === 'Valid'],
    ['bl','block','Blacklist',status === 'Blacklist'],
    ['dismiss','delete','Keluarkan Item',false]
  ];
  if (scope === 'trap') choices.push(['solve-inbox','inbox','Ke Inbox Solve',false]);
  showMenu(event, choices.map(([action, icon, label, disabled]) => ({
    t:`<span class="ms" aria-hidden="true">${icon}</span> ${label}`, disabled,
    cls: action === 'solve-inbox' ? '' : action === 'valid' ? 'inbox-menu-valid' : action === 'bl' ? 'inbox-menu-blacklist' : scope === 'trap' ? 'inbox-menu-remove' : 'inbox-menu-remove solve-menu-remove',
    fn:`applyInboxRowAction('${scope}','${action}','${t}')`
  })), {flip:true});
  if ($('ctx').style.display !== 'none') $('ctx').querySelector('button:not(:disabled)')?.focus({preventScroll:true});
}
function inboxRowActionCell(scope, t) {
  return `<td class="inbox-row-action"><button type="button" aria-label="Aksi ${t}" aria-haspopup="true" onclick="inboxRowMenu(event,'${scope}','${t}')"><span class="ms" aria-hidden="true">more_horiz</span></button></td>`;
}
function applyInboxRowAction(scope, action, t) {
  if (action === 'solve-inbox') return queueInboxSolve([t]);
  if (action === 'valid' && VALIDM.has(t) || action === 'bl' && BL.has(t)) return;
  if (scope === 'trap') {
    if (OOD_UI.inbox) inboxTrapRowAction(action,t);
    else oodTrapAct(action,[t]);
    return;
  }
  if (scope === 'reviewSolve') {
    OOD_UI.solveActions.set(t,action);
    OOD_UI.researchSelected.delete(t);
    OOD_UI.researchCopy = 0;
    oodRender();
    return;
  }
  if (action !== 'dismiss') {
    applyTrapValidity(t,action);
    persistTrapValidity();
  }
  researchRemoveMany([t]);
}
function solveRows(entries, sort, review = false) {
  const groups = activePreset(GM)?.groups || [];
  return inboxSortRows(entries.map(([t,item]) => {
    const {local,bot,different} = solveCounts(t), trigger = localEndCount(t);
    const ratioTrigger = endCount(t), ratioSolve = review ? item.initial : local;
    return {t,local,bot,different,trigger,initial:item.initial,ratioTrigger,ratioSolve,ratio:inboxRatio(ratioTrigger,ratioSolve),group:inboxGroup(t,groups),date:item.ts};
  }).filter(row => {
    if (review) return true;
    if (SOLVE_INBOX_UI.len && row.t.length !== Number(SOLVE_INBOX_UI.len)) return false;
    if (SOLVE_INBOX_UI.group) {
      const gi = groups.findIndex(g => g.suffixes.includes(row.t));
      if (SOLVE_INBOX_UI.group === 'none' && gi >= 0) return false;
      else if (SOLVE_INBOX_UI.group === 'any' && gi < 0) return false;
      else if (SOLVE_INBOX_UI.group !== 'none' && SOLVE_INBOX_UI.group !== 'any' && gi !== Number(SOLVE_INBOX_UI.group)) return false;
    }
    if (SOLVE_INBOX_UI.count && row.local !== Number(SOLVE_INBOX_UI.count)) return false;
    if (SOLVE_INBOX_UI.solveStatus && trapSolveStatus(row.t) !== SOLVE_INBOX_UI.solveStatus) return false;
    if (SOLVE_INBOX_UI.triggerStatus && trapTriggerStatus(row.t) !== SOLVE_INBOX_UI.triggerStatus) return false;
    if (SOLVE_INBOX_UI.bot && !(SOLVE_INBOX_UI.bot === 'unknown' ? row.bot === undefined : row.different)) return false;
    return true;
  }),sort);
}
function researchRows() {
  return solveRows(Object.entries(SOLVE_INVENTORY).filter(([t]) => /^[a-z]{1,7}$/.test(t)),SOLVE_INBOX_UI.sort);
}

function inboxGroupPicker(t, groups, handler, disabled = false) {
  const colorOf = (group,index) => palFix(group.color || PALETTE[index % PALETTE.length]);
  const index = groups.findIndex(group => group.suffixes.includes(t));
  const color = index < 0 ? '#858b98' : colorOf(groups[index],index);
  const selectedName = index >= 0 ? '#' + (index + 1) + (groups[index].name ? ' ' + groups[index].name : '') : '';
  const choices = groups.map((group,i) => {
    const number = '#' + (i + 1), full = group.name ? number + ' ' + group.name : number;
    return `<option value="${i}" data-c="${esc(colorOf(group,i))}" data-full="${esc(full)}"${i === index ? ' selected' : ''}>${esc(full)}</option>`;
  }).join('');
  return `<td class="inbox-trap-group inbox-group-col" style="--gc:${esc(color)};--chev:${chevOf(color)}"><select class="num" aria-label="Grup untuk ${t}"${selectedName ? ` title="${esc(selectedName)}"` : ''} onchange="${handler}('${t}',this.value)"${disabled ? ' disabled' : ''}><option value="" data-full="Pilih Grup">Pilih Grup</option>${choices}<option value="new">+ Grup Baru</option></select><span class="inbox-group-short" aria-hidden="true">${index < 0 ? '–' : '#' + (index + 1)}</span></td>`;
}
function solveMoveGroup(t, group) {
  if (group && placeBotTraps([t],activePreset(GM)?.id,group)) researchRender();
}
function reviewMoveGroup(t, group) {
  if (group) oodTrapAct('preset',[t],group);
}
function inboxMoveTrapGroup(t, group) {
  if (group) inboxTrapRowAction('preset',t,group);
}
function solveTableContent(rows, review = false) {
  const scope = review ? 'reviewSolve' : 'solve';
  const groups = (review ? oodPresetObj() : activePreset(GM))?.groups || [];
  const sort = review ? OOD_UI.researchSort : SOLVE_INBOX_UI.sort;
  const selected = review ? OOD_UI.researchSelected : SOLVE_INBOX_UI.selected;
  const header = (label,key,cls) => sortableInboxHead(label,key,sort,review ? 'oodResearchSort' : 'researchSort',cls);
  const selectAll = review ? '<input type="checkbox" id="oodResearchAll" onchange="oodResearchToggleAll(this.checked)" aria-label="Pilih semua awalan yang terlihat">' : '<input type="checkbox" id="researchAll" onchange="researchToggleAll(this.checked)" aria-label="Pilih semua awalan yang terlihat">';
  const head = `<thead><tr><th class="sel">${selectAll}</th>${header('Awalan','t')}${header('Solve','local','inbox-solve-count')}${header('Trigger','trigger','ood-trap-trigger')}${header('Rasio','ratio','ood-trap-ratio')}${header('Grup','group','inbox-group-col')}<th class="table-action-heading inbox-row-action">Aksi</th></tr></thead>`;
  const body = rows.map(({t,initial,ratioTrigger,ratioSolve,group}) => `<tr>
    <td class="sel"><input type="checkbox" aria-label="Pilih ${t}" ${selected.has(t) ? 'checked' : ''} onchange="${review ? 'oodResearchToggle' : 'researchToggle'}('${t}',this.checked)"></td>
    <td><button type="button" class="oodtn" onclick="researchFind('${t}')" aria-label="Eksplor kata berawalan ${t}">${t}</button></td>
    <td class="inbox-solve-count">${trapCountLabel(t,'sol',review && Number.isInteger(initial) ? 'Solve awal saat dipindai: ' + initial : '')}</td>
    <td class="ood-trap-trigger">${trapCountLabel(t,'trig')}</td>${inboxRatioCell(ratioTrigger,ratioSolve)}${inboxGroupPicker(t,groups,review ? 'reviewMoveGroup' : 'solveMoveGroup',t.length > MAXABS[GM])}${inboxRowActionCell(scope,t)}</tr>`).join('');
  return head + '<tbody id="' + (review ? 'oodResearchList' : 'researchRows') + '">' + (body || '<tr><td colspan="7" class="ood-trap-empty">Tidak ada awalan yang cocok.</td></tr>') + '</tbody>';
}

function solveGroupControls(review, selected) {
  const dock = $(review ? 'oodSolveGroups' : 'inboxSolveGroups');
  if (!dock) return;
  dock.hidden = !review && !selected.length;
  if (dock.hidden) return;
  const state = review ? OOD_UI : SOLVE_INBOX_UI;
  const preset = fillBotPreset(review ? 'oodSolvePreset' : 'inboxSolvePreset',state.solvePreset);
  state.solvePreset = preset?.id || '';
  const group = $(review ? 'oodSolveGroup' : 'inboxSolveGroup');
  const groups = preset?.groups || [];
  if (state.solveGroup !== 'new' && !groups[state.solveGroup]) state.solveGroup = '';
  group.innerHTML = '<option value="">Pilih Grup</option>' + botGroupOptions(groups,state.solveGroup) + '<option value="new">+ Grup Baru</option>';
  group.value = state.solveGroup;
  group.style.color = state.solveGroup ? botGroupColor(groups[Number(state.solveGroup)],Number(state.solveGroup)) : 'var(--mute)';
  $(review ? 'oodSolveAdd' : 'inboxSolveAdd').disabled = !state.solveGroup || !selected.length;
}
function solveGroupChange(review, preset, value) {
  const state = review ? OOD_UI : SOLVE_INBOX_UI;
  if (preset) { state.solvePreset = value; state.solveGroup = ''; }
  else state.solveGroup = value;
  review ? oodResearchActions() : researchUpdateActions();
}
function solveGroupAdd(review) {
  const state = review ? OOD_UI : SOLVE_INBOX_UI;
  if (!state.solveGroup) return;
  const keys = review ? OOD_UI.research.filter(([t])=>state.researchSelected.has(t) && !state.solveActions.has(t)).map(([t])=>t) :
    researchRows().filter(({t})=>state.selected.has(t)).map(({t})=>t);
  const eligible = keys.filter(t=>t.length <= MAXABS[review ? state.mode : GM]);
  if (!eligible.length) return;
  if (review) {
    for (const t of eligible) {
      state.actions.set(t,{act:'preset',pre:state.solvePreset,group:state.solveGroup});
      state.researchSelected.delete(t);
    }
    oodRender();
  } else if (placeBotTraps(eligible,state.solvePreset,state.solveGroup)) {
    for (const t of eligible) state.selected.delete(t);
    state.solveGroup = '';
    researchRender();
  }
}
function researchRender() {
  $('inboxModal').querySelector('[data-inbox="solve"] small').textContent = Object.keys(SOLVE_INVENTORY).length || '';
  const rows = researchRows(), page = rows.slice(0, SOLVE_INBOX_UI.limit), rem = rows.length - page.length;
  $('researchList').innerHTML = rows.length ? `<table class="bltab inbox-table ood-trap-table solve-inbox-table">${solveTableContent(page)}</table>${rem > 0 ? `<button type="button" class="more" onclick="researchShowMore()">+${rem.toLocaleString('id-ID')} tampilkan</button>` : ''}` : inboxEmpty('Belum ada awalan yang cocok.');
  researchUpdateActions(rows);
}
function researchSort(key) { setInboxSort(SOLVE_INBOX_UI.sort,key); SOLVE_INBOX_UI.copy = 0; SOLVE_INBOX_UI.limit = SOLVE_INBOX_PAGE; researchRender(); }
function oodResearchSort(key) { setInboxSort(OOD_UI.researchSort,key); OOD_UI.researchCopy = 0; oodRender(); }
function researchUpdateActions(rows = researchRows()) {
  const selected = rows.filter(({t}) => SOLVE_INBOX_UI.selected.has(t)).map(({t}) => t);
  const all = $('researchAll');
  if (all) {
    all.checked = rows.length > 0 && selected.length === rows.length;
    all.indeterminate = selected.length > 0 && selected.length !== rows.length;
  }
  $('researchDismiss').hidden = !selected.length;
  $('researchCopy').hidden = !selected.length;
  $('researchCopy').disabled = !selected.length;
  setBotCopyLabel($('researchCopy'), solveCopyLabel(selected, SOLVE_INBOX_UI.copy));
  solveGroupControls(false,selected);
  return selected;
}
function researchToggle(t, checked) {
  if (checked) SOLVE_INBOX_UI.selected.add(t); else SOLVE_INBOX_UI.selected.delete(t);
  SOLVE_INBOX_UI.copy = 0;
  researchUpdateActions();
}
function researchToggleAll(checked) {
  for (const { t } of researchRows()) {
    if (checked) SOLVE_INBOX_UI.selected.add(t); else SOLVE_INBOX_UI.selected.delete(t);
  }
  SOLVE_INBOX_UI.copy = 0;
  researchRender();
  $('researchAll')?.focus();
}
function researchFilter() {
  SOLVE_INBOX_UI.len = $('researchLen')?.value || '';
  SOLVE_INBOX_UI.group = $('researchGroup')?.value || '';
  SOLVE_INBOX_UI.count = $('researchCount').value;
  SOLVE_INBOX_UI.bot = $('researchBot').value;
  SOLVE_INBOX_UI.solveStatus = $('researchSolveStatus')?.value || '';
  SOLVE_INBOX_UI.triggerStatus = $('researchTriggerStatus')?.value || '';
  SOLVE_INBOX_UI.copy = 0;
  SOLVE_INBOX_UI.limit = SOLVE_INBOX_PAGE;
  inboxFilterSync('solve');
  researchRender();
}
async function researchCopyToBot() {
  if (!(await copySolveToBot(researchUpdateActions(), SOLVE_INBOX_UI.copy))) return;
  SOLVE_INBOX_UI.copy++;
  if ($('researchList')) researchUpdateActions();
}
function researchRemoveMany(list, redraw = true) {
  for (const t of list) { delete SOLVE_INVENTORY[t]; SOLVE_INBOX_UI.selected.delete(t); }
  SOLVE_INBOX_UI.copy = 0;
  lsSet('wh_solve_inventory_v1', SOLVE_INVENTORY);
  if (redraw) researchRender();
}
function researchRemoveSelected() { researchRemoveMany(researchUpdateActions()); }
let solveExplorePrefix = '';
function researchFind(t) {
  if (!/^[a-z]{1,7}$/.test(t)) return;
  solveExplorePrefix = t;
  $('solveExploreMode').dataset.mode = 'start';
  $('solveExploreTitle').textContent = t;
  $('solveExploreModal').style.display = 'flex';
  renderSolveExplore();
  $('solveExploreBody').scrollTop = 0;
  kbEnsure().then(renderSolveExplore);
}
function closeSolveExplore() {
  solveExplorePrefix = '';
  $('solveExploreModal').style.display = 'none';
}
function toggleSolveExploreMode() {
  const button = $('solveExploreMode');
  button.dataset.mode = button.dataset.mode === 'start' ? 'end' : 'start';
  renderSolveExplore();
  $('solveExploreBody').scrollTop = 0;
}
function renderSolveExplore() {
  const s = solveExplorePrefix;
  if (!s) return;
  const button = $('solveExploreMode'), mode = button.dataset.mode;
  button.textContent = mode === 'end' ? 'Akhiran' : 'Awalan';
  button.setAttribute('aria-label',mode === 'end' ? 'Akhiran. Ganti ke Awalan' : 'Awalan. Ganti ke Akhiran');
  $('solveExploreBody').innerHTML = mode === 'end' ? kbDetailEnd({s,e:localEndCount(s)}) : kbDetail({s,tot:localStartCount(s)});
  kbFitLines();
}
const DISCORD_INBOX_KEY = 'wh_discord_inbox_v1';
const DISCORD_CLIPBOARD_PREFIX = /^426800 DISCORD\r?\n/;
const discordReview = { words:new Map(), traps:new Map(), group:'' };
const discordReviewSections = { words:'discordWord', traps:'discordTrap' };
const discordReviewChunk = 100;
const discordReviewViews = { words:{ shown:discordReviewChunk, sort:{key:'category',dir:1}, rows:[], count:0 }, traps:{ shown:discordReviewChunk, sort:{key:'category',dir:1}, rows:[], count:0 } };
let discordOpenWord = '';
const discordResultLabels = { valid:'Valid', invalid:'Invalid', unchecked:'Unchecked', existing:'Sesuai Kamus' };
function reviewDiscordPayload(text) {
  if (typeof text !== 'string' || !DISCORD_CLIPBOARD_PREFIX.test(text)) return null;
  if (text.length > 2_000_000) throw new Error('Hasil Discord terlalu besar.');
  const payload = JSON.parse(text.replace(DISCORD_CLIPBOARD_PREFIX, ''));
  if (!payload || !Number.isSafeInteger(payload.ts) ||
      !['wordsValid', 'wordsInvalid', 'traps', 'candidates'].some(key => Array.isArray(payload[key]))) {
    throw new Error('Format hasil Discord tidak valid.');
  }
  const records = lsGet('wh_entry_changes_v1', {}) || {};
  const list = key => Array.isArray(payload[key]) ? payload[key] : [];
  const stamp = value => Number.isSafeInteger(value) && value > 0 && value <= Date.now() + 300000 ? value : 0;
  const dialog = $('discordReview');
  if (!dialog.open) {
    discordReview.words.clear();
    discordReview.traps.clear();
    discordReview.group = '';
    discordReview.preset = activePreset(GM)?.id || '';
    discordOpenWord = '';
    discordExpandedTrap = '';
    discordRenderRanges();
    const filterButton = $('discordTrapFilterOverlay').previousElementSibling;
    if (filterButton.getAttribute('aria-expanded') === 'true') toggleInboxFilter(filterButton);
    for (const [kind, section] of Object.entries(discordReviewSections)) {
      $(section + 'Filter').reset();
      discordReviewViews[kind].shown = discordReviewChunk;
    }
    discordReviewStatus('');
  }
  const previousTraps = new Set(discordReview.traps.keys());
  const words = new Set(), traps = new Set();
  for (const [key, ok] of [['wordsValid', true], ['wordsInvalid', false]]) {
    for (const word of list(key)) {
      if (typeof word !== 'string' || !/^[a-z]{2,128}$/.test(word)) continue;
      const ts = stamp(payload.wordTimes?.[word]), previous = discordReview.words.get(word);
      if (!ts || ts < (records['word:' + word]?.ts || 0) || ts < (previous?.ts || 0)) continue;
      discordReview.words.set(word, { ok, ts, selected: previous?.selected ?? false });
      words.add(word);
    }
  }
  for (const item of [...list('candidates'), ...list('traps')]) {
    if (!item || typeof item.t !== 'string' || !/^[a-z]{1,7}$/.test(item.t)) continue;
    const t = item.t, ts = stamp(item.ts);
    if (!ts || ts < (records['trap:' + t]?.ts || 0)) continue;
    const previous = discordReview.traps.get(t), row = { ...previous, ts: Math.max(ts, previous?.ts || 0) };
    for (const field of ['sol', 'trig']) {
      const at = stamp(item[field + 'At'] ?? ts);
      if (!at || !Number.isSafeInteger(item[field]) || item[field] < 0 || at < (row[field + 'At'] || 0)) continue;
      row[field] = item[field]; row[field + 'At'] = at;
    }
    if (typeof item.ok === 'boolean' && ts >= (row.okAt || 0)) { row.ok = item.ok; row.okAt = ts; }
    row.selected = previousTraps.has(t) ? previous.selected : false;
    discordReview.traps.set(t, row);
    traps.add(t);
  }
  renderDiscordReview();
  if (!dialog.open) {
    $('discordWordSection').open = !!discordReview.words.size;
    $('discordTrapSection').open = !discordReview.words.size && !!discordReview.traps.size;
    dialog.showModal();
  }
  const grouped = new Set(GROUPS.flatMap(group => group.suffixes));
  const wordMatches = {valid:0,invalid:0};
  for (const [field,key] of [['wordsValid','valid'],['wordsInvalid','invalid']]) {
    for (const word of new Set(list(field))) if (typeof word === 'string' && WSET.has(word)) wordMatches[key]++;
  }
  const trapMatches = {valid:[0,0,0],invalid:[0,0,0]};
  const reportedTraps = new Map();
  for (const item of list('traps')) {
    if (item && typeof item.t === 'string' && /^[a-z]{1,7}$/.test(item.t) && typeof item.ok === 'boolean') reportedTraps.set(item.t,item.ok);
  }
  let existingValidTraps = 0;
  for (const [trap,ok] of reportedTraps) {
    const index = BL.has(trap) ? 2 : VALIDM.has(trap) ? 0 : 1;
    trapMatches[ok ? 'valid' : 'invalid'][index]++;
    if (ok && (index === 0 || (index === 1 && grouped.has(trap)))) existingValidTraps++;
  }
  return { ts:payload.ts,words:words.size,traps:traps.size,wordMatches,trapMatches,
    existingWords:wordMatches.valid,existingValidTraps,existingInvalidTraps:trapMatches.invalid[2] };
}
function discordResultStatus(kind, key, row, grouped) {
  const existing = kind === 'words' ? row.ok && WSET.has(key) :
    row.ok === false ? BL.has(key) : !BL.has(key) && (VALIDM.has(key) || grouped.has(key));
  return existing ? 'existing' : row.ok === true ? 'valid' : row.ok === false ? 'invalid' : 'unchecked';
}
function discordRenderRanges() {
  const container = $('discordTrapRanges');
  if (container.firstElementChild) return;
  const lengths = Array.from({ length:7 }, (_, i) => '<option>' + (i + 1) + '</option>').join('');
  const range = (key, label) => trapRangeMarkup(key, label, name => 'name="' + name + '"');
  container.innerHTML = inboxFilterMarkup('discordTrap', '<label>Jumlah Huruf<select name="length" class="num"><option value="">Semua</option>' +
    lengths + '</select></label>' + range('solve', 'Solve') + range('trigger', 'Trigger') + solveStatusFilter('', '', true, 'name="triggerStatus"'));
}
function discordFilterChanged(kind) {
  discordReviewViews[kind].shown = discordReviewChunk;
  discordRenderSection(kind);
  $(discordReviewSections[kind] + 'List').scrollTop = 0;
  discordUpdateQueue();
}
function discordRenderSection(kind) {
  const prefix = discordReviewSections[kind], source = discordReview[kind], view = discordReviewViews[kind];
  const section = $(prefix + 'Section'), filter = $(prefix + 'Filter').elements;
  section.hidden = !source.size;
  if (!source.size) section.open = false;
  $(prefix + 'Title').firstElementChild.textContent = (kind === 'words' ? 'Kata' : 'Trap') + ' (' + source.size.toLocaleString('id-ID') + ')';
  const grouped = kind === 'traps' ? new Set(GROUPS.flatMap(group => group.suffixes)) : null;
  const buckets = { valid:[], invalid:[], unchecked:[], existing:[] };
  const status = filter.status.value;
  const length = Number(filter.namedItem('length')?.value || 0);
  const ranges = kind === 'traps' ? [
    ['sol', filter.solveMin.valueAsNumber, filter.solveMax.valueAsNumber],
    ['trig', filter.triggerMin.valueAsNumber, filter.triggerMax.valueAsNumber]
  ] : [];
  for (const [key, row] of source) {
    const type = discordResultStatus(kind, key, row, grouped);
    if (status && status !== type) continue;
    if (length && key.length !== length) continue;
    if (filter.triggerStatus?.value && trapTriggerStatus(key,row.trig ?? botCount(key,'trig')) !== filter.triggerStatus.value) continue;
    if (ranges.some(([field, min, max]) =>
      (Number.isFinite(min) && !(row[field] >= min)) || (Number.isFinite(max) && !(row[field] <= max)))) continue;
    buckets[type].push({ key, row, type });
  }
  view.rows = Object.values(buckets).flatMap((rows, category) => rows.map(entry => ({
    ...entry, category, t:entry.key, status:discordResultLabels[entry.type], ...(kind === 'traps' ? discordTrapInfo(entry.key,entry.row) : {})
  })));
  inboxSortRows(view.rows, view.sort);
  view.count = view.rows.reduce((count, entry) => count + Number(entry.row.selected), 0);
  discordRenderRows(kind);
}

const discordTrapHead = [['Solve','solve','discord-metric'],['Trigger','trigger','discord-metric ood-trap-trigger'],
  ['Rasio','ratio','ood-trap-ratio'],['Kamus','dictionary','ood-trap-status'],['Bot','bot','ood-trap-status'],
  ['Grup','group','inbox-group-col']];
let discordExpandedTrap = '';
function discordToggleTrap(key) {
  discordExpandedTrap = discordExpandedTrap === key ? '' : key;
  discordRenderRows('traps');
}
function discordTrapInfo(key, row) {
  const solve = localStartCount(key), trigger = localEndCount(key);
  const groups = PRE[GM].list.find(p=>p.id === discordReview.preset)?.groups || GROUPS;
  return { solve, trigger, ratio:inboxRatio(trigger,solve), group:inboxGroup(key,groups),
    dictionary:BL.has(key) ? 'Blacklist' : VALIDM.has(key) ? 'Valid' : 'Unchecked',
    bot:row.ok === undefined ? 'Unchecked' : row.ok ? 'Valid' : 'Invalid' };
}
function discordTrapCells(key,row) {
  const data = discordTrapInfo(key,row);
  const groups = discordPresetGroups();
  const index = groups.findIndex(group=>group.suffixes.includes(key));
  const metric = (local,bot) => local + (bot === undefined ? '' : ' <small>(' + bot + ')</small>');
  return `<td class="discord-metric">${metric(data.solve,row.sol ?? botCount(key,'sol'))}</td>
    <td class="discord-metric ood-trap-trigger">${metric(data.trigger,row.trig ?? botCount(key,'trig'))}</td>
    ${inboxRatioCell(data.trigger,data.solve)}
    <td class="ood-trap-status ${botStatusClass(data.dictionary)}">${data.dictionary}</td>
    <td class="ood-trap-status ${botStatusClass(data.bot)}">${data.bot}</td>
<td class="inbox-group-col"><select class="num discord-row-group" aria-label="Grup untuk ${key}" style="color:${esc(botGroupColor(groups[index],index))}" onchange="discordMoveTrap('${key}',this.value)"><option value="" disabled ${index < 0 ? 'selected' : ''}>Belum ada</option>${botGroupOptions(groups,String(index),true)}<option value="new">+ Grup Baru</option></select></td>`;
}

function discordPresetGroups() { return PRE[GM].list.find(p=>p.id === discordReview.preset)?.groups || GROUPS; }
function botGroupColor(group,index) { return group ? group.color || PALETTE[index % PALETTE.length] : 'var(--mute)'; }
function botGroupOptions(groups,selected,compact = false) {
  return groups.map((group,index)=>`<option value="${index}" data-c="${esc(botGroupColor(group,index))}" style="color:${esc(botGroupColor(group,index))}"${String(index) === selected ? ' selected' : ''}>#${index+1}${group.name && !compact ? ' ' + esc(group.name) : ''}</option>`).join('');
}
function discordMoveTrap(key,group) {
  if (placeBotTraps([key],discordReview.preset,group)) renderDiscordReview();
  else discordRenderRows('traps');
}
function discordRenderRows(kind) {
  const prefix = discordReviewSections[kind], view = discordReviewViews[kind];
  const list = $(prefix + 'List'), word = kind === 'words';
  const handler = word ? 'discordSortWords' : 'discordSortTraps';
  const rows = view.rows.slice(0, view.shown);
  const scroll = list.scrollTop;
  list.innerHTML = !rows.length ? '<div class="inbox-empty status">Tidak ada hasil yang cocok.</div>' :
    `<table class="bltab inbox-table${word ? '' : ' discord-trap-table'}"><thead><tr><th class="sel"><input type="checkbox" aria-label="Pilih semua hasil yang cocok" onchange="discordSelectAll('${kind}',this.checked)"></th>
    ${sortableInboxHead(word ? 'Kata' : 'Trap', 't', view.sort, handler)}${(word ? [['Status','status','discord-result-status']] : discordTrapHead).map(([label,key,cls])=>sortableInboxHead(label,key,view.sort,handler,cls)).join('')}${word ? '' : '<th class="table-action-heading bot-row-action">Aksi</th>'}</tr></thead><tbody>` +
    rows.map(({ key, row, type }) => `<tr class="${type}"><td class="sel"><input type="checkbox" aria-label="Pilih ${key}" ${row.selected ? 'checked' : ''} onchange="discordSelect('${kind}','${key}',this.checked)"></td>
      <td>${word ? `<button type="button" class="discord-word-link" aria-expanded="${discordOpenWord === key}" onclick="discordToggleWord('${key}')"><strong>${key}</strong></button>` : `<button type="button" class="discord-word-link" aria-expanded="${discordExpandedTrap === key}" onclick="discordToggleTrap('${key}')"><strong>${key}</strong></button>`}</td>${word ? '' : discordTrapCells(key,row)}
      ${word ? `<td class="discord-result-status ${type}">${discordResultLabels[type]}</td>` : `<td class="bot-row-action">${botRowActions(true,{t:key,dictionary:discordTrapInfo(key,row).dictionary},'discordApplyTraps')}</td>`}</tr>` + (word && discordOpenWord === key ? `<tr class="discord-word-detail"><td colspan="3">${dbDetailHtml(key, { review:true })}</td></tr>` : !word && discordExpandedTrap === key ? blDetail(key,9) : '')).join('') + '</tbody></table>';
  if (view.rows.length > rows.length) {
    list.insertAdjacentHTML('beforeend', `<button type="button" class="more db-list-more" onclick="discordShowMore('${kind}')">+${(view.rows.length - rows.length).toLocaleString('id-ID')} tampilkan</button>`);
  }
  list.scrollTop = scroll;
  discordUpdateSelection(kind);
}
function discordSortWords(key) { discordSort('words', key); }
function discordSortTraps(key) { discordSort('traps', key); }
function discordSort(kind, key) { setInboxSort(discordReviewViews[kind].sort, key); discordRenderSection(kind); }
function discordShowMore(kind) {
  discordReviewViews[kind].shown += discordReviewChunk;
  discordRenderRows(kind);
}
function discordToggleWord(key) {
  discordOpenWord = discordOpenWord === key ? '' : key;
  discordRenderRows('words');
  $('discordWordList').querySelector(`button[onclick="discordToggleWord('${key}')"]`)?.focus({preventScroll:true});
}
function discordWordExpand(word, length, on) {
  const key = 'discord:' + word + '|' + length;
  on ? DBEXP.add(key) : DBEXP.delete(key);
  discordRenderRows('words');
}
function discordUpdateSelection(kind) {
  const prefix = discordReviewSections[kind], view = discordReviewViews[kind];
  const header = $(prefix + 'List').querySelector('thead input');
  if (header) {
    header.checked = view.count === view.rows.length;
    header.indeterminate = view.count > 0 && !header.checked;
  }
}
function discordUpdateQueue() {
  const words = discordSelected('words'), traps = discordSelected('traps');
  const update = (id, label, count) => {
    const button = $(id);
    button.lastElementChild.textContent = label + ' (' + count.toLocaleString('id-ID') + ')';
    button.disabled = count === 0;
  };
  update('discordRemoveWords', 'Hapus', words.filter(([word, row]) => row.ok === false && WSET.has(word)).length);
  update('discordAddWords', 'Tambah', words.filter(([word, row]) => row.ok === true && !WSET.has(word)).length);
  update('discordStats', 'Catat Statistik', traps.filter(([, row]) => row.sol !== undefined || row.trig !== undefined).length);
  update('discordValidate', 'Validasi', traps.filter(([key])=>!VALIDM.has(key) || BL.has(key)).length);
  update('discordBlacklist', 'Blacklist', traps.filter(([key])=>!BL.has(key)).length);
  $('discordAddTrapGroup').disabled = !discordReview.group || !traps.length;
  $('discordQueue').disabled = !words.length && !traps.length;
}
function renderDiscordReview() {
  discordRenderSection('words');
  discordRenderSection('traps');
  const { words, traps } = discordReview;
  $('discordReviewEmpty').hidden = !!(words.size || traps.size);
  if (!$('discordWordSection').open && !$('discordTrapSection').open) {
    if (words.size) $('discordWordSection').open = true;
    else if (traps.size) $('discordTrapSection').open = true;
  }
  discordRenderGroups();
  discordUpdateQueue();
}
function discordRenderGroups() {
  const preset = fillBotPreset('discordPreset', discordReview.preset);
  discordReview.preset = preset?.id || '';
  const groups = preset?.groups || [];
  if (discordReview.group !== 'new' && !groups[discordReview.group]) discordReview.group = '';
  const select = $('discordGroup');
  select.innerHTML = '<option value="">Pilih Grup</option>' + botGroupOptions(groups, discordReview.group) + '<option value="new">+ Grup Baru</option>';
  select.value = discordReview.group;
  select.style.color = select.value ? botGroupColor(groups[Number(select.value)], Number(select.value)) : 'var(--mute)';
}
function discordChoosePreset(id) { discordReview.preset = id; discordChooseGroup(''); }
function discordChooseGroup(group) {
  discordReview.group = group;
  discordRenderGroups();
  discordRenderSection('traps');
  discordUpdateQueue();
  $('discordGroup').focus();
}
function discordSelect(kind, key, selected) {
  const row = discordReview[kind].get(key);
  if (!row || row.selected === selected) return;
  row.selected = selected;
  discordReviewViews[kind].count += selected ? 1 : -1;
  discordUpdateSelection(kind);
  discordUpdateQueue();
}
function discordSelectAll(kind, selected) {
  const view = discordReviewViews[kind];
  for (const { row } of view.rows) row.selected = selected;
  view.count = selected ? view.rows.length : 0;
  $(discordReviewSections[kind] + 'List').querySelectorAll('tbody input').forEach(input => { input.checked = selected; });
  discordUpdateSelection(kind);
  discordUpdateQueue();
}
function discordCanApply(kind,key,row,records) {
  const type = kind === 'words' ? 'word' : 'trap';
  return row.ts >= (records[type + ':' + key]?.ts || 0);
}
function discordSelected(kind) {
  const records = lsGet('wh_entry_changes_v1', {}) || {};
  return discordReviewViews[kind].rows.filter(({key,row}) => row.selected && discordCanApply(kind,key,row,records)).map(({key,row}) => [key,row]);
}
function discordReviewStatus(message) { $('discordReviewStatus').textContent = message; }
function discordApplyWords(ok) {
  const pickedRows = discordSelected('words').filter(([word, row]) => row.ok === ok && WSET.has(word) !== ok);
  const words = pickedRows.map(([word]) => word);
  if (!words.length) return discordReviewStatus('Pilih kata dengan status yang sesuai.');
  if (!CLOUD && ws?.readyState !== 1) return discordReviewStatus('Bridge belum jalan.');
  const tsMap = new Map(pickedRows.map(([word, row]) => ['word:' + word, row.ts]));
  if (ok) dbRun([{ tab:'custom', remove:[], add:words.filter(word => !WSET.has(word)) }], 'Kata valid ditambahkan', tsMap);
  else {
    const selected = new Set(words);
    dbRun(['base', 'custom'].map(tab => ({ tab, remove:dbWords(tab).filter(word => selected.has(word)), add:[] })), 'Kata tidak valid dihapus', tsMap);
  }
  words.forEach(word => discordReview.words.delete(word));
  renderDiscordReview();
  discordReviewStatus(ok ? 'Pilihan kata valid diproses.' : 'Pilihan kata tidak valid diproses.');
}
function storeDiscordStats(items) {
  const stats = { ...botStats };
  for (const [key, row] of items) {
    const old = stats[key] || {}, next = { ...old, ts:Math.max(row.ts, old.ts || 0) };
    for (const field of ['sol', 'trig', 'ok']) {
      if (row[field] === undefined || (row[field + 'At'] || 0) < (old[field + 'At'] || 0)) continue;
      next[field] = row[field]; next[field + 'At'] = row[field + 'At'];
    }
    stats[key] = next;
  }
  if (items.length) {
    localStorage.setItem(BOT_STATS_KEY, JSON.stringify(stats));
    window.dispatchEvent(new Event('wh-discord-stats'));
  }
}
function discordApplyTraps(action, key = '') {
  let rows = key ? discordReviewViews.traps.rows.filter(entry=>entry.key === key && discordCanApply('traps',entry.key,entry.row,lsGet('wh_entry_changes_v1', {}) || {})).map(entry=>[entry.key,entry.row]) : discordSelected('traps');
  if (action === 'seen') rows = rows.filter(([key]) => !VALIDM.has(key) || BL.has(key));
  if (action === 'bl') rows = rows.filter(([key]) => !BL.has(key));
  if (action === 'stats') rows = rows.filter(([, row]) => row.sol !== undefined || row.trig !== undefined);
  if (!rows.length) return discordReviewStatus('Pilih trap yang ingin diproses.');
  const keys = rows.map(([key]) => key);
  ENTRY_CUSTOM_TS = new Map(rows.map(([k, row]) => ['trap:' + k, row.ts]));
  try {
    if (action === 'group') {
      const destination = discordReview.group;
      if (!destination) return discordReviewStatus('Pilih grup tujuan dulu.');
      if (!placeBotTraps(keys, discordReview.preset, destination)) return discordReviewStatus('Trap sudah berada di grup tujuan.');
    } else if (action !== 'stats') blMove(keys, action);
  } finally { ENTRY_CUSTOM_TS = null; }
  storeDiscordStats(rows);
  if (action !== 'stats') keys.forEach(key => discordReview.traps.delete(key));
  renderDiscordReview();
  discordReviewStatus(action === 'stats' ? 'Jumlah solve dan trigger dicatat.' :
    keys.length + ' trap ' + (action === 'group' ? 'masuk grup.' : action === 'bl' ? 'masuk Blacklist.' : 'masuk Valid.'));
}
function discordQueueSelected() {
  const words = discordSelected('words'), traps = discordSelected('traps');
  if (!words.length && !traps.length) return discordReviewStatus('Pilih hasil yang ingin dimasukkan.');
  const queue = readInbox();
  for (const [key, row] of words) if ((queue.words[key]?.ts || 0) <= row.ts) queue.words[key] = { ok:row.ok, ts:row.ts };
  for (const [key, row] of traps) if ((queue.traps[key]?.ts || 0) <= row.ts) queue.traps[key] = { ok:row.ok, ts:row.ts };
  storeDiscordStats(traps);
  localStorage.setItem(DISCORD_INBOX_KEY, JSON.stringify(queue));
  words.forEach(([key]) => discordReview.words.delete(key));
  traps.forEach(([key]) => discordReview.traps.delete(key));
  renderDiscordReview();
  discordReviewStatus(words.length + ' kata dan ' + traps.length + ' trap masuk Inbox.');
}
async function inboxPaste() {
  try {
    if (!reviewDiscordPayload(await navigator.clipboard.readText())) toast('Salin hasil dari panel Sinkron Discord dulu.');
  } catch { toast('Clipboard tidak bisa dibaca. Coba Ctrl+V di 426800.'); }
}
window.addEventListener('wh-discord-deliver', event => {
  try {
    const receipt = reviewDiscordPayload(event.detail);
    if (receipt) window.dispatchEvent(new CustomEvent('wh-discord-received', { detail:JSON.stringify(receipt) }));
  } catch { toast('Format hasil Discord tidak valid.'); }
});
function queueMatchReview() {
  const queue = readInbox(), ts = Date.now();
  for (const word of OOD_UI.words) queue.words[word] ??= {ts};
  for (const {t, botStatus} of OOD_UI.traps) {
    const ok = typeof botStatus === 'boolean' ? botStatus : botStats[t]?.ok;
    queue.traps[t] ??= typeof ok === 'boolean' ? {ok, ts} : {ts};
  }
  lsSet(DISCORD_INBOX_KEY, queue);
  oodStoreResearch(true);
}
function readInbox() {
  const saved = lsGet(DISCORD_INBOX_KEY, null);
  if (saved) return { words: saved.words || {}, traps: saved.traps || {} };
  return { words: {}, traps: Object.fromEntries(Object.entries(botStats).filter(([t, item]) =>
    /^[a-z]{1,7}$/.test(t) && item.ts && !BL.has(t) && !VALIDM.has(t)).map(([t, item]) => [t, { ts: item.ts }])) };
}
let inboxTab = '';
const INBOX_WORD_SEL = new Set(), INBOX_WORD_PAGE = 50;
let INBOX_WORD_CP = 0, INBOX_WORD_LIMIT = INBOX_WORD_PAGE;
function inboxWordMore() { INBOX_WORD_LIMIT += INBOX_WORD_PAGE; const b = $('inboxBody'), y = b ? b.scrollTop : 0; inboxOpen('words', true); if (b) b.scrollTop = y; }
function inboxEmpty(text) {
  return `<div class="inbox-empty status"><span class="ms" aria-hidden="true">inbox</span>${text}</div>`;
}
function inboxWordList() {
  const queue = readInbox();
  return Object.entries(queue.words).filter(([w]) => /^[a-z]{2,}$/.test(w)).sort((a, b) => b[1].ts - a[1].ts || a[0].localeCompare(b[0]));
}
function inboxWordSelection() {
  const words = inboxWordList().map(([w]) => w);
  for (const w of [...INBOX_WORD_SEL]) if (!words.includes(w)) INBOX_WORD_SEL.delete(w);
  const picked = words.filter(w => INBOX_WORD_SEL.has(w));
  const all = $('inboxWordAll');
  if (all) {
    all.checked = words.length > 0 && picked.length === words.length;
    all.indeterminate = picked.length > 0 && picked.length < words.length;
  }
  const bar = $('inboxWordActions');
  if (!bar) return;
  const show = inboxTab === 'words' && picked.length > 0;
  bar.hidden = !show;
  if (!show) return;
  const pages = Math.ceil(picked.length / KB_COPY_BATCH);
  setBotCopyLabel($('inboxWordCopyBtn'), kbCopyPageLabel(pages ? INBOX_WORD_CP % pages : 0, pages));
  $('inboxWordAddBtn').innerHTML = `<span class="ms" aria-hidden="true">add</span> Tambah (${picked.length})`;
  $('inboxWordDelBtn').innerHTML = `<span class="ms" aria-hidden="true">close</span> Hapus (${picked.length})`;
}
function inboxWordSel(w, checked) {
  if (checked) INBOX_WORD_SEL.add(w); else INBOX_WORD_SEL.delete(w);
  INBOX_WORD_CP = 0;
  inboxWordSelection();
}
function inboxWordSelAll(checked) {
  INBOX_WORD_CP = 0;
  const words = inboxWordList().map(([w]) => w);
  words.forEach(w => checked ? INBOX_WORD_SEL.add(w) : INBOX_WORD_SEL.delete(w));
  $('inboxBody').querySelectorAll('input[data-inbox-word]').forEach(el => { el.checked = checked; });
  inboxWordSelection();
}
function inboxWordCopy(w) {
  if (!w) return;
  kbWriteClipboard('sk cek ' + w, () => toast(`Disalin: sk cek ${w}`));
}
function inboxWordBulkCopy() {
  const picked = inboxWordList().map(([w]) => w).filter(w => INBOX_WORD_SEL.has(w));
  if (!picked.length) return;
  const pages = Math.ceil(picked.length / KB_COPY_BATCH), i = INBOX_WORD_CP % pages;
  const batch = picked.slice(i * KB_COPY_BATCH, (i + 1) * KB_COPY_BATCH);
  kbWriteClipboard('sk cek ' + batch.join(' '), () => {
    INBOX_WORD_CP = (i + 1) % pages;
    inboxWordSelection();
    toast(`Disalin ${batch.length} kata` + (pages > 1 ? ` (${i + 1}/${pages})` : ''));
  });
}
function inboxWordBulkAdd() {
  const queue = readInbox();
  const picked = inboxWordList().map(([w]) => w).filter(w => INBOX_WORD_SEL.has(w));
  if (!picked.length) return;
  if (!CLOUD && ws?.readyState !== 1) { toast('Bridge belum jalan'); return; }
  const changes = lsGet('wh_entry_changes_v1', {});
  const toAdd = [], toRemBase = [], toRemCustom = [];
  for (const w of picked) {
    const item = queue.words[w];
    if (!item) continue;
    if ((changes['word:' + w]?.ts || 0) <= item.ts) {
      if (item.ok !== false && !WSET.has(w)) toAdd.push(w);
      if (item.ok === false && WSET.has(w)) {
        if (dbWords('base').includes(w)) toRemBase.push(w);
        if (dbWords('custom').includes(w)) toRemCustom.push(w);
      }
    }
    delete queue.words[w];
    INBOX_WORD_SEL.delete(w);
  }
  const ops = [];
  if (toAdd.length) ops.push({ tab: 'custom', remove: [], add: toAdd });
  if (toRemBase.length) ops.push({ tab: 'base', remove: toRemBase, add: [] });
  if (toRemCustom.length) ops.push({ tab: 'custom', remove: toRemCustom, add: [] });
  if (ops.length) dbRun(ops, `${picked.length} kata diterapkan`);
  lsSet(DISCORD_INBOX_KEY, queue);
  INBOX_WORD_CP = 0;
  inboxOpen('words');
}
function inboxWordBulkDel() {
  const queue = readInbox();
  const picked = inboxWordList().map(([w]) => w).filter(w => INBOX_WORD_SEL.has(w));
  if (!picked.length) return;
  for (const w of picked) { delete queue.words[w]; INBOX_WORD_SEL.delete(w); }
  lsSet(DISCORD_INBOX_KEY, queue);
  INBOX_WORD_CP = 0;
  toast(`${picked.length} kata dihapus dari Inbox`);
  inboxOpen('words');
}
function inboxOpen(tab = 'words', keepPage = false) {
  closeSettings();
  if (!keepPage) { INBOX_WORD_LIMIT = INBOX_WORD_PAGE; MS_INBOX_LIMIT = MS_INBOX_PAGE; SOLVE_INBOX_UI.limit = SOLVE_INBOX_PAGE; }
  const body = $('inboxBody'), review = $('oodReview');
  if ($('oodTrapActionDock').parentElement === $('inboxTrapActions')) $('oodTrapPane').append($('oodTrapActionDock'));
  if (review.parentElement === body) $('oodReviewHome').append(review);
  inboxTab = tab;
  $('inboxModal').classList.toggle('inbox-traps', tab === 'traps' || tab === 'solve');
  const queue = readInbox(), counts = { words: Object.keys(queue.words).length, match: MATCH_INBOX.length, traps: Object.keys(queue.traps).length, solve: Object.keys(SOLVE_INVENTORY).length };
  $('inboxModal').querySelectorAll('[data-inbox]').forEach(button => {
    button.classList.toggle('active', button.dataset.inbox === tab);
    button.querySelector('small').textContent = counts[button.dataset.inbox] || '';
  });
  $('inboxWordActions').hidden = true;
  $('inboxMatchActions').hidden = true;
  $('inboxTrapActions').hidden = true;
  $('researchDismiss').hidden = true;
  $('researchCopy').hidden = true;
  $('inboxSolveGroups').hidden = true;
  body.replaceChildren();
  if (tab === 'match') msInboxRender(body);
  if (tab === 'solve') {
    const solveGroups = activePreset(GM)?.groups || [];
    const lenOpts = Array.from({ length: 7 }, (_, i) => `<option value="${i + 1}">${i + 1} huruf</option>`).join('');
    const grpOpts = solveGroups.map((g, i) => `<option value="${i}">#${i + 1}${g.name ? ' ' + esc(g.name) : ''}</option>`).join('');
    body.innerHTML = inboxFilterMarkup('solve', `
      <label class="ood-length">Jumlah Huruf <select class="num" id="researchLen" onchange="researchFilter()"><option value="">Semua</option>${lenOpts}</select></label>
      <label class="ood-length">Grup <select class="num" id="researchGroup" onchange="researchFilter()"><option value="">Semua</option><option value="any">Sudah di grup</option><option value="none">Belum di grup</option>${grpOpts}</select></label>
      <label class="ood-length">Jumlah Solve di Kamus <select class="num" id="researchCount" onchange="researchFilter()"><option value="">Semua</option><option value="1">1 solve</option><option value="2">2 solve</option></select></label>
      <label class="ood-length">Status Bot <select class="num" id="researchBot" onchange="researchFilter()"><option value="">Semua</option><option value="unknown">Belum diketahui</option><option value="different">Berbeda dari Kamus</option></select></label>
      ${solveStatusFilter('researchFilter()',SOLVE_INBOX_UI.solveStatus,false,'id="researchSolveStatus"')}
      ${solveStatusFilter('researchFilter()',SOLVE_INBOX_UI.triggerStatus,true,'id="researchTriggerStatus"')}`) + '<div id="researchList"></div>';
    $('researchLen').value = SOLVE_INBOX_UI.len;
    $('researchGroup').value = SOLVE_INBOX_UI.group;
    $('researchCount').value = SOLVE_INBOX_UI.count;
    $('researchBot').value = SOLVE_INBOX_UI.bot;
    researchRender();
  }
  if (tab === 'words') {
    const words = inboxWordList(), page = words.slice(0, INBOX_WORD_LIMIT), rem = words.length - page.length;
    body.innerHTML = words.length ? `<table class="bltab inbox-table inbox-words-table"><thead><tr><th class="sel" scope="col"><input type="checkbox" id="inboxWordAll" aria-label="Pilih semua kata" onchange="inboxWordSelAll(this.checked)"></th><th scope="col">Kata</th><th colspan="3" class="table-action-heading inbox-actions-heading" scope="colgroup">Aksi</th></tr></thead><tbody>${page.map(([w, item]) => `<tr>
      <td class="sel"><input type="checkbox" data-inbox-word="${esc(w)}" aria-label="Pilih ${esc(w)}"${INBOX_WORD_SEL.has(w) ? ' checked' : ''} onchange="inboxWordSel(this.dataset.inboxWord,this.checked)"></td>
      <td><button type="button" class="inbox-word-btn" onclick="wdOpen('${esc(w)}')" title="Lihat informasi kata">${esc(w)}</button><small>${msDate(item.ts)}</small></td>
      <td class="inbox-cell-icon"><button type="button" class="sm sq inbox-act-bot" title="Salin ke Bot" aria-label="Salin ${esc(w)} ke Bot" onclick="inboxWordCopy('${esc(w)}')"><span class="ms">content_copy</span></button></td>
      <td class="inbox-cell-icon"><button type="button" class="sm sq inbox-act-add" title="${item.ok === false ? 'Hapus dari Kamus' : 'Tambah ke Kamus'}" aria-label="${item.ok === false ? 'Hapus ' + esc(w) + ' dari Kamus' : 'Tambah ' + esc(w) + ' ke Kamus'}" onclick="inboxWord(this.dataset.word,true)" data-word="${esc(w)}"><span class="ms">${item.ok === false ? 'delete' : 'add'}</span></button></td>
      <td class="inbox-cell-icon"><button type="button" class="sm sq inbox-act-del" title="Hapus dari Inbox" aria-label="Keluarkan ${esc(w)} dari Inbox" onclick="inboxWord(this.dataset.word,false)" data-word="${esc(w)}"><span class="ms">close</span></button></td></tr>`).join('')}</tbody></table>${rem > 0 ? `<button type="button" class="more" onclick="inboxWordMore()">+${rem.toLocaleString('id-ID')} tampilkan</button>` : ''}` : inboxEmpty('Belum ada kata di Inbox.');
    inboxWordSelection();
  }
  if (tab === 'traps') {
    const traps = Object.entries(queue.traps).filter(([t]) => /^[a-z]{1,7}$/.test(t)).map(([t, item]) =>
      ({ t, tot: startCount(t), ec: endCount(t), n: 1, botStatus: item.ok, sourceTs: item.ts }));
    if (traps.length) {
      oodPrepare([], traps, [], true);
      review.querySelector("#oodTrapSection").open = true;
      body.append(review);
      $('inboxTrapActions').append($('oodTrapActionDock'));
      $('inboxTrapActions').hidden = !OOD_UI.tsel.size;
    } else body.innerHTML = inboxEmpty('Belum ada trap di Inbox.');
  }
  $('inboxModal').style.display = 'flex';
}
function inboxClose(returnToSettings = true) {
  $('oodTrapPane').append($('oodTrapActionDock'));
  $('inboxWordActions').hidden = true;
  $('inboxMatchActions').hidden = true;
  $('inboxTrapActions').hidden = true;
  $('inboxModal').style.display = 'none';
  if ($('oodReview').parentElement === $('inboxBody')) $('oodReviewHome').append($('oodReview'));
  if (returnToSettings) openSettings();
}
function inboxWord(w, apply) {
  const queue = readInbox(), item = queue.words[w];
  if (!item) return;
  if (apply && !CLOUD && ws?.readyState !== 1) { toast('Bridge belum jalan'); return; }
  if (apply && (lsGet('wh_entry_changes_v1', {})['word:' + w]?.ts || 0) <= item.ts) {
    if (item.ok !== false && !WSET.has(w)) dbRun([{ tab: 'custom', remove: [], add: [w] }], 'Kata ditambahkan');
    if (item.ok === false && WSET.has(w)) {
      const ops = ['base','custom'].filter(tab => dbWords(tab).includes(w)).map(tab => ({ tab, remove: [w], add: [] }));
      dbRun(ops, 'Kata dihapus');
    }
  }
  delete queue.words[w];
  INBOX_WORD_SEL.delete(w);
  lsSet(DISCORD_INBOX_KEY, queue);
  inboxOpen('words');
}
function inboxSave() {
  if (inboxTab !== 'traps' || $('oodReview').parentElement !== $('inboxBody')) return;
  const queue = readInbox(), records = lsGet('wh_entry_changes_v1', {}) || {};
  for (const t of OOD_UI.actions.keys()) {
    const queued = queue.traps[t], reviewed = OOD_UI.traps.find(item => item.t === t);
    if (!queued || queued.ts !== reviewed?.sourceTs) { OOD_UI.actions.delete(t); continue; }
    if (OOD_UI.actions.get(t).act === 'dismiss' || (records['trap:' + t]?.ts || 0) > queued.ts) {
      OOD_UI.actions.delete(t);
      delete queue.traps[t];
    }
  }
  for (const t of oodCommit()) delete queue.traps[t];
  lsSet(DISCORD_INBOX_KEY, queue);
  inboxOpen('traps');
}
let OOD_UI;
const trapInboxSort = {key:'ratio',dir:-1};
function oodPrepare(words = [], traps = [], research = [], inbox = false) {
  const cur = activePreset(GM);
  OOD_UI = { words: words.slice(), sel: new Set(words), cp: 0, tcp: 0, researchCopy: 0,
    traps: traps.slice(), tsel: new Set(), pre: cur?.id || PRE[GM].active, grp: '',
    filters: { lengths: new Set() }, trapLimit: INBOX_TRAP_PAGE_SIZE, wordLimit: INBOX_TRAP_PAGE_SIZE, researchLimit: INBOX_TRAP_PAGE_SIZE, sort: inbox ? trapInboxSort : {key:'ratio',dir:-1}, actions: new Map(), solveActions: new Map(), researchSort: {key:'t',dir:1}, queuedTraps: readInbox().traps, queuedSolves: Object.fromEntries(research.map(([t])=>[t,SOLVE_INVENTORY[t]?.ts])), addWords: new Set(), research, inbox, researchSelected: new Set(), mode: GM };
  $('oodWordSection').open = !!words.length;
  $('oodTrapSection').open = !words.length && !!traps.length;
  $('oodResearchSection').open = !words.length && !traps.length && !!research.length;
  $('oodTrapFilters').innerHTML = trapFilterMarkup('ood');
  oodRender();
}
function oodToggle(w) {
  if (OOD_UI.sel.has(w)) OOD_UI.sel.delete(w); else OOD_UI.sel.add(w);
  OOD_UI.cp = 0; oodRender();
}
function oodToggleAll() {
  if (OOD_UI.sel.size === OOD_UI.words.length - OOD_UI.addWords.size) OOD_UI.sel.clear();
  else OOD_UI.words.filter(w => !OOD_UI.addWords.has(w)).forEach(w => OOD_UI.sel.add(w));
  OOD_UI.cp = 0; oodRender();
}
function oodPresetObj() { const P = PRE[GM]; return P.list.find(p => p.id === OOD_UI.pre) || activePreset(GM); }
function oodSetPre(id) {
  OOD_UI.pre = id;
  OOD_UI.grp = '';
  oodRender();
}
function oodSetGrp(v) { OOD_UI.grp = v; oodRender(); }
function oodTrapToggle(t) {
  if (OOD_UI.tsel.has(t)) OOD_UI.tsel.delete(t); else OOD_UI.tsel.add(t);
  OOD_UI.tcp = 0; oodRender();
}
const OOD_TRAP_BATCH = 5;
const INBOX_TRAP_PAGE_SIZE = 50;
function oodShowMoreTraps() { OOD_UI.trapLimit += INBOX_TRAP_PAGE_SIZE; oodRender(); }
function oodShowMoreWords() { OOD_UI.wordLimit += INBOX_TRAP_PAGE_SIZE; oodRender(); }
function oodShowMoreResearch() { OOD_UI.researchLimit += INBOX_TRAP_PAGE_SIZE; oodRender(); }
const trapFields = [['tot', 'Solve'], ['ec', 'Trigger'], ['ratio', 'Rasio']];
const oodStatusOrder = {
  dictionary: ['Valid', 'Blacklist', 'Unchecked'],
  bot: ['Valid', 'Invalid', 'Unchecked']
};
function oodTrapStatus({t, botStatus}, source) {
  if (source === 'dictionary') return BL.has(t) ? 'Blacklist' : VALIDM.has(t) ? 'Valid' : 'Unchecked';
  return botStatus === true ? 'Valid' : botStatus === false ? 'Invalid' : 'Unchecked';
}
function oodTrapStatusCell(status, date = '') {
  const [icon, tone] = {
    Valid: ['check_circle', 'valid'],
    Invalid: ['cancel', 'invalid'],
    Blacklist: ['block', 'invalid'],
    Unchecked: ['help', 'muted']
  }[status];
  const label = status + (date ? ' · ' + date : '');
  return `<td class="ood-trap-status ${tone}" title="${esc(label)}" aria-label="${status}"><span class="ood-trap-status-text">${status}</span><span class="ms ood-trap-status-icon" aria-hidden="true">${icon}</span></td>`;
}
function inboxFilterIsActive(key) {
  if (key === 'solve') return !!(SOLVE_INBOX_UI.len || SOLVE_INBOX_UI.group || SOLVE_INBOX_UI.count || SOLVE_INBOX_UI.bot || SOLVE_INBOX_UI.solveStatus || SOLVE_INBOX_UI.triggerStatus);
  if (key === 'ood') {
    const f = OOD_UI.filters;
    return !!(f.lengths.size || f.dictionary || f.bot || f.solveStatus || f.triggerStatus || f.totMin != null || f.totMax != null || f.ecMin != null || f.ecMax != null || f.ratioMin != null || f.ratioMax != null);
  }
  if (key === 'discordTrap') {
    const f = discordReview.filters;
    return !!(f.length || f.status || f.solveStatus || f.triggerStatus || f.totMin != null || f.totMax != null || f.ecMin != null || f.ecMax != null || f.ratioMin != null || f.ratioMax != null);
  }
  return false;
}
function inboxFilterSumHtml(key) {
  return inboxFilterIsActive(key) ? `<b class="azreset" data-tip="Klik untuk kembali ke default" onclick="event.stopPropagation();inboxFilterReset('${key}')">Aktif</b>` : 'Default';
}
function inboxFilterSync(key) {
  const el = $(key + 'FilterSum');
  if (el) el.innerHTML = inboxFilterSumHtml(key);
}
function inboxFilterReset(key) {
  if (key === 'solve') {
    Object.assign(SOLVE_INBOX_UI, { len: '', group: '', count: '', bot: '', solveStatus: '', triggerStatus: '', copy: 0, limit: SOLVE_INBOX_PAGE });
    ['researchLen', 'researchGroup', 'researchCount', 'researchBot', 'researchSolveStatus', 'researchTriggerStatus'].forEach(id => { const el = $(id); if (el) el.value = ''; });
    inboxFilterSync('solve');
    researchRender();
    return;
  }
  if (key === 'ood') {
    OOD_UI.filters = { lengths: new Set(), dictionary: '', bot: '', solveStatus: '', triggerStatus: '', totMin: null, totMax: null, ecMin: null, ecMax: null, ratioMin: null, ratioMax: null };
    const box = $('oodFilterOverlay');
    if (box) box.querySelectorAll('select,input').forEach(el => { el.value = ''; });
    inboxFilterSync('ood');
    oodRefreshTrapPage();
    return;
  }
  if (key === 'discordTrap') {
    discordReview.filters = { length: '', status: '', solveStatus: '', triggerStatus: '', totMin: null, totMax: null, ecMin: null, ecMax: null, ratioMin: null, ratioMax: null };
    const box = $('discordTrapFilterOverlay');
    if (box) box.querySelectorAll('select,input').forEach(el => { el.value = ''; });
    inboxFilterSync('discordTrap');
    renderDiscordReview();
  }
}
function inboxFilterMarkup(key, controls) {
  return `<div class="dfwrap inbox-filter"><button type="button" class="azacc" aria-expanded="false" aria-controls="${key}FilterOverlay" onclick="toggleInboxFilter(this)"><span class="ms">tune</span><span>Filter</span><span class="azsum" id="${key}FilterSum">${inboxFilterSumHtml(key)}</span><span class="ms ch">expand_more</span></button><div class="dfilters" id="${key}FilterOverlay" hidden>${controls}</div></div>`;
}
function toggleInboxFilter(button) {
  const panel = $(button.getAttribute('aria-controls'));
  panel.hidden = !panel.hidden;
  button.classList.toggle('open', !panel.hidden);
  button.setAttribute('aria-expanded', String(!panel.hidden));
}
document.addEventListener('click', event => {
  for (const panel of document.querySelectorAll('.inbox-filter>.dfilters:not([hidden])')) {
    if (!panel.parentElement.contains(event.target)) toggleInboxFilter(panel.previousElementSibling);
  }
});
function trapRangeMarkup(key, label, attrs) { return `<label>${label}<span class="rng"><span class="rf"><b>Min</b><input type="number" min="0" step="any" aria-label="Minimum ${label}" ${attrs(key + 'Min')}></span><i aria-hidden="true"></i><span class="rf"><b>Maks</b><input type="number" min="0" step="any" aria-label="Maksimum ${label}" ${attrs(key + 'Max')}></span></span></label>`; }
function trapFilterMarkup(prefix) {
  const lengths = Array.from({ length: 7 }, (_, i) => `<option>${i + 1}</option>`).join('');
  const range = ([key,label]) => trapRangeMarkup(key, label, name => `oninput="${prefix}FilterValue('${name}',this.value)"`);
  const status = (key, label) => `<label>${label}<select class="num" aria-label="${label}" onchange="oodFilterStatus('${key}',this.value)"><option value="">Semua</option>${oodStatusOrder[key].map(value => `<option>${value}</option>`).join('')}</select></label>`;
  return inboxFilterMarkup(prefix, `<label>Jumlah Huruf<select class="num" onchange="${prefix}FilterLength(this.value)"><option value="">Semua</option>${lengths}</select></label>${trapFields.map(range).join('')}${status('dictionary', 'Status di Kamus')}${status('bot', 'Status di Bot')}${solveStatusFilter("oodFilterStatus('solveStatus',this.value)")}${solveStatusFilter("oodFilterStatus('triggerStatus',this.value)",'',true)}`);

}
function trapMatchesFilters(item, filters) {
  if (filters.triggerStatus && trapTriggerStatus(item.t) !== filters.triggerStatus) return false;
  if (filters.solveStatus && trapSolveStatus(item.t) !== filters.solveStatus) return false;
  if (filters.lengths.size && !filters.lengths.has(item.t.length)) return false;
  for (const source of Object.keys(oodStatusOrder)) {
    if (filters[source] && filters[source] !== oodTrapStatus(item, source)) return false;
  }
  const values = { tot: item.tot, ec: item.ec, ratio: item.tot ? item.ec / item.tot : Infinity };
  return trapFields.every(([key]) => (filters[key + 'Min'] == null || values[key] >= filters[key + 'Min']) &&
    (filters[key + 'Max'] == null || values[key] <= filters[key + 'Max']));
}
function oodShownTraps() {
  const groups = oodPresetObj()?.groups || [];
  const sort = OOD_UI.sort;
  return inboxSortRows(OOD_UI.traps.filter(item => !OOD_UI.actions.has(item.t) && trapMatchesFilters(item, OOD_UI.filters))
    .map(item => ({...item,ratio:inboxRatio(item.ec,item.tot),group:sort.key === 'group' ? inboxGroup(item.t,groups) : '',
      ...(oodStatusOrder[sort.key] ? {[sort.key]:oodStatusOrder[sort.key].indexOf(oodTrapStatus(item,sort.key))} : {})})),sort);
}
function oodRefreshTrapPage() {
  if (OOD_UI.inbox) OOD_UI.trapLimit = INBOX_TRAP_PAGE_SIZE;
  OOD_UI.tcp = 0; oodRender();
}
function oodSort(metric) { setInboxSort(OOD_UI.sort,metric,['ratio','ec']); oodRefreshTrapPage(); }
function oodFilterStatus(source, value) { OOD_UI.filters[source] = value; inboxFilterSync('ood'); oodRefreshTrapPage(); }
function oodFilterLength(len) { OOD_UI.filters.lengths = new Set(len ? [Number(len)] : []); inboxFilterSync('ood'); oodRefreshTrapPage(); }
function oodFilterValue(key, value) { OOD_UI.filters[key] = value === '' ? null : Number(value); inboxFilterSync('ood'); oodRefreshTrapPage(); }
function oodQueueSelectedSolve() { queueInboxSolve(oodShownTraps().filter(({t}) => OOD_UI.tsel.has(t)).map(({t}) => t)); }
function oodTrapToggleAll() {
  const shown = oodShownTraps(), all = shown.every(item => OOD_UI.tsel.has(item.t));
  shown.forEach(({ t }) => { if (all) OOD_UI.tsel.delete(t); else OOD_UI.tsel.add(t); });
  OOD_UI.tcp = 0; oodRender();
}
function oodTrapAct(act, list, group = OOD_UI.grp) {
  if (act === 'preset' && !group) { toast('Pilih grup dulu'); return; }
  for (const t of list) {
    if ((act === 'valid' && VALIDM.has(t)) || (act === 'bl' && BL.has(t))) continue;
    OOD_UI.actions.set(t, { act, pre: OOD_UI.pre, group });
    OOD_UI.tsel.delete(t);
  }
  if (!OOD_UI.inbox) oodRender();
}
function oodTrapBulk(act) {
  oodTrapAct(act, oodShownTraps().filter(x => OOD_UI.tsel.has(x.t)).map(x => x.t));
  if (OOD_UI.inbox && OOD_UI.actions.size) inboxSave();
}
function inboxTrapRowAction(act, t, group) {
  if (!OOD_UI.inbox || (act === 'preset' && group === '')) return;
  oodTrapAct(act, [t], group);
  inboxSave();
}
function applyTrapValidity(t,action) {
  if (action === 'bl') { BL.add(t); VALIDM.delete(t); }
  else { BL.delete(t); VALIDM.add(t); CONF[t] = Math.max(CONF[t] || 0, 1); }
  delete BL_HIT[t];
}
function persistTrapValidity() { blHitSave(); validSave(); blSave(); confSave(); changed(); }
function oodCommit() {
  const mode = OOD_UI.mode, pre = PRE[mode], created = new Map(), applied = new Set(), dequeued = new Set();
  const queue = OOD_UI.inbox ? null : readInbox();
  for (const [t, { act, pre: id, group }] of OOD_UI.actions) {
    if (act === 'dismiss') { dequeued.add(t); continue; }
    if (act === 'preset') {
      const p = pre.list.find(item => item.id === id);
      if (!p || t.length > MAXABS[mode]) continue;
      let destination = group === 'new' ? created.get(id) : p.groups[Number(group)];
      if (!destination && group === 'new') {
        destination = { name: '', color: PALETTE[p.groups.length % PALETTE.length], suffixes: [] };
        p.groups.push(destination); created.set(id, destination);
      }
      if (!destination) continue;
      p.groups.forEach(g => { g.suffixes = g.suffixes.filter(item => item !== t); });
      destination.suffixes.push(t);
    }
    applyTrapValidity(t,act);
    applied.add(t);
    dequeued.add(t);
  }
  for (const [t,action] of OOD_UI.solveActions) {
    if (action !== 'dismiss') { applyTrapValidity(t,action); applied.add(t); }
  }
  if (queue) {
    let dirty = false;
    for (const t of dequeued) {
      if (queue.traps[t] && queue.traps[t].ts === OOD_UI.queuedTraps[t]?.ts) { delete queue.traps[t]; dirty = true; }
    }
    if (dirty) lsSet(DISCORD_INBOX_KEY,queue);
    const removed = [...OOD_UI.solveActions.keys()].filter(t => SOLVE_INVENTORY[t] && SOLVE_INVENTORY[t].ts === OOD_UI.queuedSolves[t]);
    if (removed.length) researchRemoveMany(removed,false);
  }
  if (applied.size) {
    persistTrapValidity();
    const group = mode === GM ? created.get(PRE[GM].active) : null;
    if (group) scrollToTrapGroup(GROUPS.indexOf(group));
  }
  const words = [...OOD_UI.addWords].filter(w => !WSET.has(w));
  if (words.length) { oodDrop(words); dbRun([{ tab: 'custom', remove: [], add: words }], words.length + ' kata ditambahkan'); }
  oodStoreResearch();
  return applied;
}
function oodQueueWords(word) {
  const queue = readInbox();
  const words = OOD_UI.words.filter(w => !OOD_UI.addWords.has(w) &&
    (word ? w === word : OOD_UI.sel.has(w)) && !Object.hasOwn(queue.words,w));
  if (!words.length) return;
  const ts = Date.now();
  for (const w of words) queue.words[w] = {ok:null,ts};
  lsSet(DISCORD_INBOX_KEY,queue);
  const badge = $('inboxModal').querySelector('[data-inbox="words"] small');
  badge.textContent = Object.keys(queue.words).length;
  oodRender();
  toast(`${words.length} kata masuk Inbox`);
}
function oodRender() {
  const ws = OOD_UI.words.filter(w => !OOD_UI.addWords.has(w)), ts = oodShownTraps();
  $('oodWordSection').hidden = !OOD_UI.words.length;
  $('oodTrapSection').hidden = !OOD_UI.traps.length;
  const reviewSolves = OOD_UI.research.filter(([t]) => !OOD_UI.solveActions.has(t)).map(([t,initial]) => [t,{initial}]);
  const reviewSolveRows = solveRows(reviewSolves,OOD_UI.researchSort,true);
  const reviewSolvePage = reviewSolveRows.slice(0, OOD_UI.researchLimit), reviewSolveRem = reviewSolveRows.length - reviewSolvePage.length;
  $('oodResearchTable').innerHTML = solveTableContent(reviewSolvePage,true) + (reviewSolveRem > 0 ? `<tfoot><tr><td colspan="7" style="padding:0;border:0"><button type="button" class="more" onclick="oodShowMoreResearch()">+${reviewSolveRem.toLocaleString('id-ID')} tampilkan</button></td></tr></tfoot>` : '');
  $('oodResearchSection').hidden = !reviewSolves.length;
  $('oodResearchTitle').querySelector('.ood-summary-label').textContent = 'Solve (' + reviewSolves.length + ')';
  oodResearchActions();
  $('oodWordTitle').querySelector('.ood-summary-label').textContent = 'Kata Baru (' + ws.length + ')';
  $('oodTrapTitle').querySelector('.ood-summary-label').textContent = 'Trap Baru (' + ts.length + ')';
  const queuedWords = readInbox().words;
  $('oodQueueWordsBtn').disabled = !ws.some(w=>OOD_UI.sel.has(w) && !Object.hasOwn(queuedWords,w));
  if (!ws.length) {
    $('oodSelInfo').textContent = OOD_UI.addWords.size ? OOD_UI.addWords.size + ' kata akan ditambah saat disimpan.' : '';
    $('oodList').replaceChildren();
    $('oodAddBtn').disabled = true;
    $('oodCopyBtn').disabled = true;
  } else $('oodCopyBtn').disabled = false;
  if (ws.length) {
    const sel = OOD_UI.sel, allOn = ws.length > 0 && sel.size === ws.length;
    $('oodTogBtn').textContent = allOn ? 'Hapus pilihan' : 'Pilih semua';
    $('oodSelInfo').textContent = `${sel.size}/${ws.length} dipilih`;
    const wsPage = ws.slice(0, OOD_UI.wordLimit), wsRem = ws.length - wsPage.length;
    $('oodList').innerHTML = '<table class="bltab ood-trap-table"><thead><tr><th class="sel" scope="col" aria-label="Pilihan"></th><th scope="col">Kata</th><th class="table-action-heading inbox-row-action" scope="col">Aksi</th></tr></thead><tbody>' + wsPage.map(w => {
      const on = sel.has(w), n = (OOD[w] && OOD[w].n) || 1;
      return `<tr><td class="sel"><input type="checkbox" aria-label="Pilih ${esc(w)}"${on ? ' checked' : ''} onchange="oodToggle('${esc(w)}')"></td><td><span><b>${esc(w)}</b></span>${n > 1 ? `<small>${n}× terscan</small>` : ''}</td><td class="inbox-row-action"><button type="button" class="trap-row-square" aria-label="Ke Inbox Kata: ${esc(w)}" title="${Object.hasOwn(queuedWords,w) ? 'Sudah di Inbox Kata' : 'Ke Inbox Kata'}" onclick="oodQueueWords(this.dataset.word)" data-word="${esc(w)}"${Object.hasOwn(queuedWords,w) ? ' disabled' : ''}><span class="ms" aria-hidden="true">inbox</span></button></td></tr>`;
    }).join('') + '</tbody></table>' + (wsRem > 0 ? `<button type="button" class="more" onclick="oodShowMoreWords()">+${wsRem.toLocaleString('id-ID')} tampilkan</button>` : '');
    const ab = $('oodAddBtn');
    ab.disabled = !sel.size;
    ab.innerHTML = `<span class="ms">add</span> ${allOn ? `Tambah Semua (${ws.length})` : `Tambah Terpilih (${sel.size})`}`;
    const cb = $('oodCopyBtn'), list = sel.size ? ws.filter(w => sel.has(w)) : ws, tot = Math.ceil(list.length / 15);
    setBotCopyLabel(cb, kbCopyPageLabel(tot ? OOD_UI.cp % tot : 0, tot));
  }
  if (OOD_UI.traps.length) {
    const P = PRE[GM], p = oodPresetObj(), ps = $('oodPre'), gs = $('oodGrp'), all = ts.length && ts.every(x => OOD_UI.tsel.has(x.t));
    ps.innerHTML = P.list.map(x => `<option value="${x.id}"${x.id === p.id ? ' selected' : ''}>${esc(x.name)}</option>`).join('');
    const groupName = (g, i) => g.name || 'Grup #' + (i + 1);
    const groupColor = (g, i) => palFix(g.color || PALETTE[i % PALETTE.length]);
    const groupOptions = p.groups.map((g, i) => `<option value="${i}" data-c="${groupColor(g, i)}">#${i + 1}${g.name ? ' ' + esc(g.name) : ''}</option>`).join('') + '<option value="new">+ Grup Baru</option>';
    gs.innerHTML = '<option value="">Pilih Grup</option>' + groupOptions;
    gs.value = OOD_UI.grp; gcolSync(gs);
    const chosen = OOD_UI.grp === '' || OOD_UI.grp === 'new' ? null : p.groups[Number(OOD_UI.grp)];
    const n = ts.filter(x => OOD_UI.tsel.has(x.t)).length;
    $('oodTrapTogBtn').checked = !!all;
    $('oodTrapTogBtn').indeterminate = n > 0 && !all;
    $('oodTrapTogBtn').disabled = !ts.length;
    $('oodTrapSelInfo').textContent = OOD_UI.inbox ? n + '/' + ts.length + ' dipilih' :
      OOD_UI.actions.size ? OOD_UI.actions.size + ' siap disimpan' : '';
    const add = $('oodTrapAddBtn');
    add.disabled = !n || !OOD_UI.grp;
    add.style.setProperty('--target-group', chosen ? groupColor(chosen, Number(OOD_UI.grp)) : 'var(--ok)');
    const addLabel = OOD_UI.grp ? 'Tambah ' + n + (chosen ? ' ke #' + (Number(OOD_UI.grp) + 1) : ' ke Baru') : 'Tambah ke Grup';
    add.textContent = OOD_UI.inbox ? 'Tambah ke Grup' : addLabel;
    add.title = addLabel;
    if ($('oodTrapActionDock').parentElement === $('inboxTrapActions')) $('inboxTrapActions').hidden = !n;
    $('oodTrapValBtn').disabled = !ts.some(({t}) => OOD_UI.tsel.has(t) && !VALIDM.has(t));
    $('oodTrapBlBtn').disabled = !ts.some(({t}) => OOD_UI.tsel.has(t) && !BL.has(t));
    $('oodTrapDismiss').disabled = !n;
    $('oodTrapQueueSolve').disabled = !n;
    const copy = $('oodTrapCopyBtn'), pages = Math.ceil((n || ts.length) / OOD_TRAP_BATCH);
    copy.disabled = !ts.length;
    setBotCopyLabel(copy, kbCopyPageLabel(pages ? OOD_UI.tcp % pages : 0, pages));
    const heading = (label,key,cls) => sortableInboxHead(label,key,OOD_UI.sort,'oodSort',cls);
    const headers = [['Awalan','t'],['Solve','tot','inbox-solve-count'],['Trigger','ec','ood-trap-trigger'],['Rasio','ratio','ood-trap-ratio'],['Kamus','dictionary','ood-trap-status'],['Bot','bot','ood-trap-status'],['Grup','group','inbox-group-col']];
    const head = $('oodTrapHead');
    while (head.children.length > 1) head.lastElementChild.remove();
    head.insertAdjacentHTML('beforeend', headers.map(([label,key,cls]) => heading(label,key,cls)).join('') + '<th class="table-action-heading inbox-row-action">Aksi</th>');
    const page = ts.slice(0, OOD_UI.trapLimit), remaining = ts.length - page.length;
    const more = $('oodTrapMore');
    more.hidden = !remaining;
    more.textContent = remaining ? '+' + remaining.toLocaleString('id-ID') + ' tampilkan' : '';
    $('oodTrapTogBtn').setAttribute('aria-label', OOD_UI.inbox ? 'Pilih semua trap yang cocok' : 'Pilih semua trap yang terlihat');
    $('oodTrapList').innerHTML = page.map(item => {
      const {t, tot, ec} = item;
      const status = oodTrapStatus(item, 'dictionary'), bot = oodTrapStatus(item, 'bot');
      return `<tr><td class="sel"><input type="checkbox" aria-label="Pilih ${t}" ${OOD_UI.tsel.has(t) ? 'checked' : ''} onchange="oodTrapToggle('${t}')"></td>
        <td><button type="button" class="oodtn" onclick="wdOpen('${t}')">${t}</button></td><td class="inbox-solve-count">${trapCountLabel(t,'sol')}</td><td class="ood-trap-trigger">${trapCountLabel(t,'trig')}</td>${inboxRatioCell(ec,tot)}
        ${oodTrapStatusCell(status, entryDateLabel('trap', t))}${oodTrapStatusCell(bot)}
        ${inboxGroupPicker(t,p.groups,OOD_UI.inbox ? 'inboxMoveTrapGroup' : 'reviewMoveGroup',t.length > MAXABS[OOD_UI.mode])}${inboxRowActionCell('trap',t)}</tr>`;
    }).join('') || `<tr><td colspan="9" class="ood-trap-empty">Tidak ada trap yang cocok.</td></tr>`;
  }
}
function oodResearchToggle(t, checked) {
  if (checked) OOD_UI.researchSelected.add(t); else OOD_UI.researchSelected.delete(t);
  OOD_UI.researchCopy = 0;
  oodResearchActions();
}
function oodResearchToggleAll(checked) {
  for (const [t] of OOD_UI.research) {
    if (!OOD_UI.solveActions.has(t)) {
      if (checked) OOD_UI.researchSelected.add(t); else OOD_UI.researchSelected.delete(t);
    }
  }
  OOD_UI.researchCopy = 0;
  oodRender();
  $('oodResearchAll').focus({preventScroll:true});
}
function oodResearchDismissSelected() {
  for (const t of OOD_UI.researchSelected) OOD_UI.solveActions.set(t,'dismiss');
  OOD_UI.researchSelected.clear();
  OOD_UI.researchCopy = 0;
  oodRender();
}
function oodResearchActions() {
  const remaining = OOD_UI.research.filter(([t]) => !OOD_UI.solveActions.has(t));
  const picked = remaining.filter(([t]) => OOD_UI.researchSelected.has(t)).length;
  const all = $('oodResearchAll');
  all.checked = remaining.length > 0 && picked === remaining.length;
  all.indeterminate = picked > 0 && picked < remaining.length;
  $('oodResearchDismiss').disabled = picked === 0;
  const prefixes = OOD_UI.research.filter(([t]) => OOD_UI.researchSelected.has(t) && !OOD_UI.solveActions.has(t) && !solveCounts(t).same).map(([t]) => t);
  const copy = $('oodResearchCopy');
  copy.disabled = !prefixes.length;
  const save = $('oodResearchSave');
  save.hidden = !!MS_INBOX_ID;
  save.disabled = !prefixes.some(t => !Object.hasOwn(SOLVE_INVENTORY, t));
  setBotCopyLabel(copy, solveCopyLabel(prefixes, OOD_UI.researchCopy));
  solveGroupControls(true,[...OOD_UI.researchSelected]);
  return prefixes;
}
async function oodCopyResearchToBot() {
  const review = OOD_UI;
  if (await copySolveToBot(oodResearchActions(), review.researchCopy) && review === OOD_UI) {
    review.researchCopy++;
    oodResearchActions();
  }
}
function oodStoreResearch(all = false) {
  let added = 0;
  const ts = Date.now();
  for (const [t, initial] of OOD_UI.research) {
    if (OOD_UI.solveActions.has(t) || Object.hasOwn(SOLVE_INVENTORY, t) || (!all && (!OOD_UI.researchSelected.has(t) || solveCounts(t).same))) continue;
    SOLVE_INVENTORY[t] = { initial, ts };
    added++;
  }
  if (added) lsSet('wh_solve_inventory_v1', SOLVE_INVENTORY);
  return added;
}
function oodSaveResearchToInbox() {
  const added = oodStoreResearch();
  OOD_UI.researchSelected.clear();
  oodRender();
  if (added) toast(added + ' awalan masuk Inbox Solve');
}
function oodCopyBot() {
  const ws = OOD_UI.words.filter(w => !OOD_UI.addWords.has(w)), list = OOD_UI.sel.size ? ws.filter(w => OOD_UI.sel.has(w)) : ws;
  if (!list.length) { toast('Tidak ada kata untuk disalin'); return; }
  const SZ = 15, tot = Math.ceil(list.length / SZ), i = OOD_UI.cp % tot;
  const batch = list.slice(i * SZ, i * SZ + SZ), text = 'sk cek ' + batch.join(' ');
  const done = () => { OOD_UI.cp = (i + 1) % tot; toast(`Disalin ${batch.length} kata` + (tot > 1 ? ` (${i + 1}/${tot})` : '')); oodRender(); };
  const fallback = () => { const t = document.createElement('textarea'); t.value = text; t.style.cssText = 'position:fixed;opacity:0'; document.body.appendChild(t); t.select(); try { document.execCommand('copy'); } catch (e) {} t.remove(); done(); };
  if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, fallback); else fallback();
}
function oodCopyTrapBot() {
  const ts = oodShownTraps(), selected = ts.filter(x => OOD_UI.tsel.has(x.t));
  const list = (selected.length ? selected : ts).map(x => x.t);
  if (!list.length) { toast('Tidak ada trap untuk disalin'); return; }
  const SZ = OOD_TRAP_BATCH, tot = Math.ceil(list.length / SZ), i = OOD_UI.tcp % tot;
  const batch = list.slice(i * SZ, i * SZ + SZ), text = 'sk trap ' + batch.join(' ');
  const done = () => { OOD_UI.tcp = (i + 1) % tot; toast(`Disalin ${batch.length} trap` + (tot > 1 ? ` (${i + 1}/${tot})` : '')); oodRender(); };
  const fallback = () => { const t = document.createElement('textarea'); t.value = text; t.style.cssText = 'position:fixed;opacity:0'; document.body.appendChild(t); t.select(); try { document.execCommand('copy'); } catch (e) {} t.remove(); done(); };
  if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, fallback); else fallback();
}
function oodAddSelected() {
  OOD_UI.sel.forEach(w => OOD_UI.addWords.add(w));
  OOD_UI.sel.clear();
  oodRender();
}
const NET_RANK = { 'Pernah Terscan': -1, GBIF: 0, 'Biologi+': 0, Wikipedia: 1, Wiktionary: 2, 'Kateglo/KBBI': 2, 'PASTI/Istilah': 2, 'Singkatan ID': 3, 'Wilayah ID': 3, 'Leksikon Jawa': 3, 'Bahasa Daerah': 3, 'Google LR': 3, 'Kamus Alay': 3, 'Obat & Farmasi': 4, 'Istilah Medis': 4, PubChem: 4, ChEBI: 5, 'Wiktionary EN': 5, 'Wikipedia EN': 5, Wikidata: 5, Imbuhan: 999 };
const NET_COL = { 'Pernah Terscan': '#3dffb0', GBIF: '#22c55e', 'Biologi+': '#4ade80', Wikipedia: '#38bdf8', 'Wikipedia EN': '#60a5fa', Wiktionary: '#a78bfa', 'Wiktionary EN': '#c084fc', Wikidata: '#818cf8', 'Kateglo/KBBI': '#2dd4bf', 'PASTI/Istilah': '#14b8a6', 'Singkatan ID': '#f43f5e', 'Wilayah ID': '#34d399', 'Leksikon Jawa': '#facc15', 'Bahasa Daerah': '#fde047', 'Google LR': '#22d3ee', 'Kamus Alay': '#b8e61a', 'Obat & Farmasi': '#f97316', 'Istilah Medis': '#fb7185', PubChem: '#fb923c', ChEBI: '#f472b6', Imbuhan: '#fbbf24' };
var NET_TMR = null, CUR_END = '', sourceView = null, sourceTimer = 0;
function cancelCandidateSources() {
  sourceView = null;
  clearTimeout(NET_TMR);
  clearTimeout(sourceTimer);
  sourceTimer = 0;
}
function deferCandidateSources(a, b, embedded) {
  if (sourceView?.a === a && sourceView.b === b && sourceView.embedded === embedded) {
    refreshCandidateSources(a || b, !a);
    return;
  }
  cancelCandidateSources();
  if (a && b) return;
  const view = sourceView = { a, b, embedded, readyAt:performance.now() + 800 };
  function showUploads() {
    if (sourceView !== view || CURA !== a || CUR_END !== b) return;
    const section = embedded ? $('netSec') : null;
    if (!embedded || section) renderOnlineRec(a || b, section, !a, true);
  }
  requestAnimationFrame(() => {
    showUploads();
    if (!KB.loaded) kbEnsure().then(() => requestAnimationFrame(showUploads));
  });
  refreshCandidateSources(a || b, !a);
}
function refreshCandidateSources(query, suffix) {
  const view = sourceView;
  if (!view || view.a !== CURA || view.b !== CUR_END || query !== (suffix ? view.b : view.a) || sourceTimer) return;
  sourceTimer = setTimeout(() => {
    sourceTimer = 0;
    if (view !== sourceView) return;
    if (performance.now() < scanQuietAfter) {
      view.readyAt = scanQuietAfter;
      refreshCandidateSources(query, suffix);
      return;
    }
    const section = view.embedded ? $('netSec') : null;
    if (view.embedded && !section) return;
    const target = section || $('out');
    if (target.contains(document.activeElement)) {
      if (view.focusTarget !== target) {
        view.focusTarget = target;
        target.addEventListener('focusout', () => {
          view.focusTarget = null;
          refreshCandidateSources(query,suffix);
        }, {once:true});
      }
      return;
    }
    renderOnlineRec(query, section, suffix);
  }, Math.max(300, view.readyAt - performance.now()));
}
function renderOnlineRec(a, box, suffix = false, localOnly = false) {       // cari online & dataset otomatis; box = elemen #netSec di bawah hasil pencarian (atau null jika menggantikan seluruh #out saat tidak ada solve)
  const target = box || $('out'), embedded = !!box;
  if (!target || !a) return;
  const o = suffix || localOnly ? null : KBO[a], isScan = !!(AOS && AOS.a === a);
  if (!localOnly && !KB.loaded) { kbEnsure().then(() => refreshCandidateSources(a, suffix)); return; }
  const again = () => refreshCandidateSources(a, suffix);      // sumber txt/dataset yang kamu unggah ikut dicari walau halaman Eksplor belum pernah dibuka
  const canNet = !suffix && a.length >= 2 && (KBCFG.wikt || KBCFG.wiki || KBCFG.gbif || KBCFG.pubchem || KBCFG.chebi || KBCFG.glr || KBCFG.alay || KBCFG.wilayah || KBCFG.javlex || KBCFG.singkatan || KBCFG.wikten || KBCFG.wikien || KBCFG.wikidata || KBCFG.bio || KBCFG.rxnav || KBCFG.medis || KBCFG.daerah || KBCFG.kateglo || KBCFG.pasti);
  if (!localOnly && !o && canNet) {
    clearTimeout(NET_TMR);
    if (isScan || !embedded) kbFindQ(a, again).then(again, again);
    else NET_TMR = setTimeout(() => { if (CURA === a && !KBO[a]) kbFindQ(a, again).then(again, again); }, 400);
  }
  if (!localOnly && o?.state === 'load') return;
  if (sourceView) sourceView.internetShown ||= !localOnly && !!o;
  if (localOnly && sourceView?.internetShown) return;
  const ld = (canNet && (!o || o.state === 'load' || !!o.more)) || !KB.loaded;
  const oodHits = Object.keys(OOD)
    .filter(w => w.length > a.length && (suffix ? w.endsWith(a) : w.startsWith(a)) && !WSET.has(w))
    .sort((x, y) => (used.has(x) ? 1 : 0) - (used.has(y) ? 1 : 0) || ((OOD[y].n || 0) - (OOD[x].n || 0)) || ((OOD[y].ts || 0) - (OOD[x].ts || 0)) || (x < y ? -1 : 1));
  const oodSet = new Set(oodHits);
  const all = (suffix ? kbCandsEnd(a) : kbCands(a, true, undefined, localOnly)).filter(c => !c.bad && !oodSet.has(c.w));      // sumber yang sudah selesai langsung tampil, sisanya masih dicari
  const total = oodHits.length + all.length;
  if (!embedded) {
    if (ld && !total) { target.className = 'empty'; target.textContent = 'Mencari kandidat dari sumber tambahan…'; return; }
    if (!total) {
      target.className = 'empty';
      target.innerHTML = (suffix || o?.err?.length ? 'Tidak ada kata cocok dari sumber yang bisa diperiksa.' : 'Tidak ada kata cocok, dan internet maupun dataset tidak menemukan kandidat.') + kbFailureNote(o);
      return;
    }
    target.className = 'netcol';
  } else {
    if (!total) {
      const message = ld || suffix ? '' : kbFailureNote(o);
      if (target.innerHTML !== message) target.innerHTML = message;
      return;
    }
  }
  const groups = new Map([['Pernah Terscan', []], ['Beberapa Sumber', []], ['Pola Mirip Kamus', []], ['Bukti Terbatas', []]]);
  groups.set('Pernah Terscan', oodHits.map(w => ({ w, src: ['Pernah Terscan'], used: used.has(w) })));
  for (const candidate of all) {
    const { w } = candidate;
    const sources = new Set(candidate.src.filter(source => source !== 'Imbuhan').map(source => /Wiktionary|Singkatan ID|Leksikon Jawa/i.test(source) ? 'Wiktionary' : source));
    const prefixMatches = w.length >= 5 ? localStartCount(w.slice(0, 3)) : 0;
    const suffixMatches = w.length >= 5 ? localEndCount(w.slice(-3)) : 0;
    const familiarity = Math.log1p(prefixMatches) + Math.log1p(suffixMatches);
    const label = sources.size >= 2 ? 'Beberapa Sumber' : prefixMatches >= 5 && suffixMatches >= 5 ? 'Pola Mirip Kamus' : 'Bukti Terbatas';
    groups.get(label).push({ ...candidate, evidence:sources.size, familiarity });
  }
  const order = [...groups.keys()].filter(label => groups.get(label).length);
  for (const label of order.slice(groups.get('Pernah Terscan').length ? 1 : 0)) {
    groups.get(label).sort((a, b) => b.evidence - a.evidence || b.familiarity - a.familiarity || a.w.localeCompare(b.w));
  }

  const row = candidate => {
    const word = candidate.w, sources = [...new Set(candidate.src)];
    const highlighted = suffix
      ? esc(word.slice(0, -a.length)) + '<b>' + esc(word.slice(-a.length)) + '</b>'
      : '<b>' + esc(word.slice(0, a.length)) + '</b>' + esc(word.slice(a.length));
    const sourceLabel = sources.length + ' sumber' + (sources.length ? ': ' + sources.join(', ') : '');
    return `<div class="net-candidate-cell${candidate.used ? ' oodused' : ''}">
      <button type="button" class="net-word" onclick="pick('${word}')">${highlighted}</button>
      <span class="net-source-count" title="${esc(sourceLabel)}" aria-label="${esc(sourceLabel)}">${sources.length || '–'}</span>
      <button type="button" class="sm sq netadd" onclick="kbAdd('${word}');this.disabled=true;this.querySelector('.ms').textContent='check'" aria-label="Tambahkan ${word} ke kamus"><span class="ms">add</span></button>
    </div>`;
  };
  const sections = order.map(group => {
    const all = groups.get(group), visible = all.slice(0,60);
    return `<section class="net-candidate-group"><div class="net-candidate-heading">${esc(group)} <small>(${all.length.toLocaleString('id-ID')})</small></div>
      <div class="net-candidate-grid">${visible.map(row).join('')}</div>
      ${all.length > visible.length ? '<div class="status">+' + (all.length - visible.length).toLocaleString('id-ID') + '</div>' : ''}</section>`;
  }).join('');
  const html = `<div class="net-candidate-table">${sections}</div><div class="status netft">Urutan mengikuti jumlah sumber dan kemiripan pola kamus. Cek bot untuk memastikan.</div>`;
  if (sourceView.html === html && target.querySelector('.net-candidate-table')) return;
  sourceView.html = html;
  target.innerHTML = html;
}
async function kbFind(p) {
  if (!KBCFG.wikt && !KBCFG.wiki && !KBCFG.gbif && !KBCFG.pubchem && !KBCFG.chebi && !KBCFG.glr && !KBCFG.alay && !KBCFG.wilayah && !KBCFG.javlex && !KBCFG.singkatan && !KBCFG.wikten && !KBCFG.wikien && !KBCFG.wikidata && !KBCFG.bio && !KBCFG.rxnav && !KBCFG.medis && !KBCFG.daerah && !KBCFG.kateglo && !KBCFG.pasti) { toast('Nyalakan minimal satu sumber online'); return; }
  const renderCandidates = () => { KB.cc.delete('start' + p); kbRender(true); };
  const o = KBO[p] = { state: 'load', wikt: [], wiki: [], gbif: [], err: [], dropped: 0, gbifInfo: new Map(), gbifTotal: 0, gbifChecked: 0, pubchem: [], chebi: [], glr: [], alay: [], wilayah: [], javlex: [], singkatan: [], wikten: [], wikien: [], wikidata: [], bio: [], rxnav: [], medis: [], daerah: [], kateglo: [], pasti: [] };
  renderCandidates();
  const jobs = [], more = [];      // tahap 1: Wiktionary, Wikipedia, GBIF genus dan famili; tahap 2 menyusul
  if (KBCFG.wikt) jobs.push((async () => {
    await kbWiki('https://id.wiktionary.org/w/api.php', p, o.wikt);
    try { const drop = await kbTimed(kbWiktIndo(o.wikt, p), 6000); o.dropped = drop.size; o.droppedList = [...drop].sort(); o.wikt = o.wikt.filter(w => !drop.has(w)); } catch (e) { o.langErr = true; }
  })().catch(error => kbSourceFailure(o, 'Wiktionary', error)));
  if (KBCFG.wiki) jobs.push(kbWiki('https://id.wikipedia.org/w/api.php', p, o.wiki).catch(error => kbSourceFailure(o, 'Wikipedia', error)));
  if (KBCFG.gbif) jobs.push(kbGbif(p, o).catch(error => kbSourceFailure(o, 'GBIF', error)));
  await Promise.all(jobs);
  o.state = 'done'; renderCandidates();
  if (KBCFG.gbif && KBCFG.gbifSp) more.push(kbGbifSp(p, o).catch(error => kbSourceFailure(o, 'GBIF', error)).then(() => renderCandidates()));
  if (KBCFG.pubchem) more.push(kbPubchem(p, o).catch(error => kbSourceFailure(o, 'PubChem', error)).then(() => renderCandidates()));
  if (KBCFG.chebi) more.push(kbChebi(p, o).catch(error => kbSourceFailure(o, 'ChEBI', error)).then(() => renderCandidates()));
  if (KBCFG.glr) more.push(kbGlr(p, o).catch(error => kbSourceFailure(o, 'Google LR', error)).then(() => renderCandidates()));
  if (KBCFG.alay) more.push(kbAlay(p, o).catch(error => kbSourceFailure(o, 'Kamus Alay', error)).then(() => renderCandidates()));
  if (KBCFG.wilayah) more.push(kbWilayah(p, o).catch(error => kbSourceFailure(o, 'Wilayah ID', error)).then(() => renderCandidates()));
  if (KBCFG.javlex) more.push(kbJavlex(p, o).catch(error => kbSourceFailure(o, 'Leksikon Jawa', error)).then(() => renderCandidates()));
  if (KBCFG.singkatan) more.push(kbSingkatan(p, o).catch(error => kbSourceFailure(o, 'Singkatan ID', error)).then(() => renderCandidates()));
  if (KBCFG.wikten) more.push(kbWiktEn(p, o).catch(error => kbSourceFailure(o, 'Wiktionary EN', error)).then(() => renderCandidates()));
  if (KBCFG.wikien) more.push(kbWikiEn(p, o).catch(error => kbSourceFailure(o, 'Wikipedia EN', error)).then(() => renderCandidates()));
  if (KBCFG.wikidata) more.push(kbWikidata(p, o).catch(error => kbSourceFailure(o, 'Wikidata', error)).then(() => renderCandidates()));
  if (KBCFG.bio) more.push(kbBio(p, o).catch(error => kbSourceFailure(o, 'Biologi+', error)).then(() => renderCandidates()));
  if (KBCFG.rxnav) more.push(kbRxnav(p, o).catch(error => kbSourceFailure(o, 'Obat & Farmasi', error)).then(() => renderCandidates()));
  if (KBCFG.medis) more.push(kbMedis(p, o).catch(error => kbSourceFailure(o, 'Istilah Medis', error)).then(() => renderCandidates()));
  if (KBCFG.daerah) more.push(kbDaerah(p, o).catch(error => kbSourceFailure(o, 'Bahasa Daerah', error)).then(() => renderCandidates()));
  if (KBCFG.kateglo) more.push(kbKateglo(p, o).catch(error => kbSourceFailure(o, 'Kateglo/KBBI', error)).then(() => renderCandidates()));
  if (KBCFG.pasti) more.push(kbPasti(p, o).catch(error => kbSourceFailure(o, 'PASTI/Istilah', error)).then(() => renderCandidates()));
  if (more.length) { o.more = true; renderCandidates(); await Promise.all(more); o.more = false; renderCandidates(); }
}

// ---- aksi pada kandidat ----
function kbAdd(w) { oodDrop([w]); dbRun([{ tab: 'custom', remove: [], add: [w] }], `“${w}” ditambahkan`); }
function kbIgnore(w) { kbRememberIgnored(w); kbSaveIgn(); if (solveExplorePrefix || KB.open) kbMark(solveExplorePrefix || KB.open, true, 'abaikan kandidat'); KB.cc = new Map(); kbRender(true); toast(`“${w}” tidak direkomendasikan lagi`); }
function kbIgnOpen() { KBI.q = ''; KBI.limit = KB_IGN_PAGE; KBI.sel = new Set(); KBI.copy = 0; $('kbIgnQ').value = ''; $('kbIgnModal').style.display = 'flex'; kbIgnRender(); $('kbIgnList').scrollTop = 0; }
function kbIgnClose() { $('kbIgnModal').style.display = 'none'; }
const KB_IGN_PAGE = 120;
const KBI = { q: '', fa: new Set(), fz: new Set(), open: !!lsGet('wh_kbignaz', false), limit: KB_IGN_PAGE, sel: new Set(), copy: 0, sort: 'az' };
function kbIgnRender() { kbIgnAz(); kbIgnList(); }
function kbIgnAz() {                              // filter huruf awalan/akhiran, desain sama dengan Database kata
  const all = [...KBIGN], L = 'abcdefghijklmnopqrstuvwxyz'.split(''), A = {}, Z = {};
  all.forEach(w => { A[w[0]] = (A[w[0]] || 0) + 1; Z[w[w.length - 1]] = (Z[w[w.length - 1]] || 0) + 1; });
  const sum = (KBI.fa.size || KBI.fz.size) ? '<b class="azreset" data-tip="Klik untuk kembali ke default" onclick="event.stopPropagation();kbIgnAzReset()">Aktif</b>' : 'Default';
  const AR = azRows(L, ($('kbIgnAZ').clientWidth || 480) - 24);
  const row = (k, T, S, lab) => `<div class="azc"><div class="azh"><span>${lab}</span>${S.size ? `<a onclick="kbIgnLetterClear('${k}')">HAPUS PILIHAN</a>` : ''}</div><div class="azgx">${AR.map(rw => `<div class="azr" style="grid-template-columns:repeat(${AR.n},minmax(0,1fr))">${rw.map((c, ci) => `<button${ci === 0 && rw.length < AR.n ? ` style="grid-column-start:${1 + (AR.n - rw.length) / 2}"` : ''} class="azt${S.has(c) ? ' on' : ''}${T[c] ? '' : ' z'}" onclick="kbIgnLetter('${k}','${c}')"><b>${c.toUpperCase()}</b><small>${fmtK(T[c] || 0)}</small></button>`).join('')}</div>`).join('')}</div></div>`;
  $('kbIgnAZ').innerHTML = `<button class="azacc${KBI.open ? ' open' : ''}" onclick="kbIgnAzToggle()"><span class="ms">tune</span><span>Filter Huruf</span><span class="azsum">${sum}</span><span class="ms ch">expand_more</span></button>` + (KBI.open ? `<div class="azbody">${row('a', A, KBI.fa, 'Awalan')}${row('z', Z, KBI.fz, 'Akhiran')}</div>` : '');
}
function kbIgnRows() {
  const all = [...KBIGN], q = KBI.q.trim().toLowerCase(), so = KBI.sort;
  const rows = all.filter(w => (!q || w.includes(q)) && (!KBI.fa.size || KBI.fa.has(w[0])) && (!KBI.fz.size || KBI.fz.has(w[w.length - 1])));
  if (so === 'new' || so === 'old') rows.sort((a,b) => (so === 'new' ? -1 : 1) * ((KBIGN_AT[a] || ENTRY_BASELINE) - (KBIGN_AT[b] || ENTRY_BASELINE)) || a.localeCompare(b)); else if (so === 'az') rows.sort(); else if (so === 'za') rows.sort().reverse();
  else rows.sort((a, b) => (so === 'long' ? b.length - a.length : a.length - b.length) || (a < b ? -1 : 1));
  return { all, rows };
}
function kbIgnSortBy(key) { KBI.sort = key === 't' ? KBI.sort === 'az' ? 'za' : 'az' : KBI.sort === 'new' ? 'old' : 'new'; kbIgnResetPage(); }
function kbIgnResetPage() { KBI.limit = KB_IGN_PAGE; $('kbIgnList').scrollTop = 0; kbIgnList(); }
function kbIgnList() {
  const {all, rows} = kbIgnRows(), n = x => x.toLocaleString('id-ID');
  $('kbIgnN').textContent = all.length ? (rows.length === all.length ? `(${n(all.length)})` : `(${n(rows.length)} dari ${n(all.length)})`) : '';
  const page = rows.slice(0, KBI.limit);
  $('kbIgnList').innerHTML = rows.length
    ? kbIgnoredTable(page, {managed:true}) + (rows.length > KBI.limit ? `<button type="button" class="more kb-ignored-more" onclick="KBI.limit+=KB_IGN_PAGE;kbIgnList()">+${n(rows.length - KBI.limit)} tampilkan</button>` : '')
    : `<div class="inbox-empty status">${all.length ? 'Tidak ada kata yang cocok.' : 'Belum ada kata yang diabaikan.'}</div>`;
  kbIgnSelection(rows);
}
function kbIgnoredTable(words, {managed = false, prefix = '', more = ''} = {}) {
  if (!words.length) return '';
  const scope = 'ignored:' + prefix, selection = managed ? KBI.sel : kbCandidateSelections.get(scope);
  const all = managed ? 'class="kb-ignored-select-all" onchange="kbIgnSelAll(this.checked)"' : 'class="kb-candidate-all" onchange="kbCandidateCheck(this)"';
  const check = managed ? 'kbIgnSel(this.dataset.word,this.checked)' : 'kbCandidateCheck(this)';
  const picked = words.filter(word=>selection?.has(word)).length;
  const table = lane => `<table class="bltab kb-ignored-table">
    <colgroup><col class="kb-ignored-square"><col class="kb-ignored-word-col"><col class="kb-ignored-date-col"><col class="kb-ignored-square"></colgroup>
    <thead><tr><th scope="col" class="sel"><input type="checkbox" ${all} ${picked === words.length ? 'checked' : ''} aria-label="Pilih semua kata yang cocok"></th>${managed ? sortableInboxHead('Kata','t',{key:['az','za'].includes(KBI.sort) ? 't' : '',dir:KBI.sort === 'za' ? -1 : 1},'kbIgnSortBy') + sortableInboxHead('Diabaikan','date',{key:['new','old'].includes(KBI.sort) ? 'date' : '',dir:KBI.sort === 'new' ? -1 : 1},'kbIgnSortBy') : '<th scope="col">Kata</th><th scope="col">Diabaikan</th>'}<th class="table-action-heading" scope="col">Aksi</th></tr></thead>
    <tbody>${lane.map(word => {
      const ts = KBIGN_AT[word], date = Number.isSafeInteger(ts) && ts > 0 && ts <= 8640000000000000 ? ENTRY_DATE.format(ts) : ENTRY_BASELINE_LABEL;
      const label = esc(word);
      return `<tr><td class="sel"><input type="checkbox" data-word="${label}" aria-label="Pilih ${label}" ${selection?.has(word) ? 'checked' : ''} onchange="${check}"></td><td>${label}</td><td class="kb-ignored-date">${date}</td><td><button type="button" class="kb-ignored-action" data-word="${label}" data-tip="Pulihkan" aria-label="Pulihkan ${label}" onclick="kbIgnUndo(this.dataset.word)"><span class="ms" aria-hidden="true">settings_backup_restore</span></button></td></tr>`;
    }).join('')}</tbody></table>`;
  const midpoint = Math.ceil(words.length / 2);
  const tables = `<div class="kb-candidate-lanes kb-ignored-lanes">${table(words.slice(0, midpoint))}${words.length > midpoint ? table(words.slice(midpoint)) : ''}</div>`;
  return managed ? tables : `<div class="kb-candidate-box" data-candidate-scope="${esc(scope)}">${tables}${more}<div class="bulk-action-row kb-candidate-bulk" ${picked ? '' : 'hidden'}><button type="button" class="bt-seen" data-restore-selected onclick="kbRestoreWords(kbSelectedCandidates(this))">Pulihkan (${picked.toLocaleString('id-ID')})</button></div></div>`;
}
function kbIgnSelection(rows = kbIgnRows().rows) {
  const checked = rows.filter(word => KBI.sel.has(word)).length;
  $('kbIgnList').querySelectorAll('.kb-ignored-select-all').forEach(header => {
    header.checked = checked === rows.length;
    header.indeterminate = checked > 0 && checked < rows.length;
  });
  const count = KBI.sel.size, restore = $('kbIgnRestoreSelection');
  restore.hidden = !count;
  restore.textContent = 'Pulihkan (' + count.toLocaleString('id-ID') + ')';
  const pages = Math.ceil(count / KB_COPY_BATCH), copy = $('kbIgnCopy');
  copy.disabled = !pages;
  setBotCopyLabel(copy, kbCopyPageLabel(pages ? KBI.copy % pages : 0, pages));
  $('kbIgnRestoreAll').disabled = !KBIGN.size;
}
function kbIgnLetter(k, c) { const S = k === 'a' ? KBI.fa : KBI.fz; S.has(c) ? S.delete(c) : S.add(c); KBI.limit = KB_IGN_PAGE; kbIgnRender(); }
function kbIgnLetterClear(k) { (k === 'a' ? KBI.fa : KBI.fz).clear(); KBI.limit = KB_IGN_PAGE; kbIgnRender(); }
function kbIgnAzReset() { KBI.fa.clear(); KBI.fz.clear(); KBI.limit = KB_IGN_PAGE; kbIgnRender(); }
function kbIgnAzToggle() { KBI.open = !KBI.open; lsSet('wh_kbignaz', KBI.open); kbIgnAz(); }
function kbIgnSel(word, checked) { checked ? KBI.sel.add(word) : KBI.sel.delete(word); KBI.copy = 0; kbIgnSelection(); }
function kbIgnSelAll(checked) {
  KBI.copy = 0;
  const {rows} = kbIgnRows();
  rows.forEach(word => checked ? KBI.sel.add(word) : KBI.sel.delete(word));
  $('kbIgnList').querySelectorAll('input[data-word]').forEach(input => { input.checked = checked; });
  kbIgnSelection(rows);
}
function kbIgnCopy() {
  const words = [...KBI.sel].filter(word => KBIGN.has(word));
  const pages = Math.ceil(words.length / KB_COPY_BATCH);
  if (!pages) return;
  const page = KBI.copy % pages, batch = words.slice(page * KB_COPY_BATCH, (page + 1) * KB_COPY_BATCH);
  kbWriteClipboard('sk cek ' + batch.join(' '), () => {
    KBI.copy = (page + 1) % pages;
    kbIgnSelection();
    toast('Disalin.');
  });
}
async function kbIgnUndo(w) { if (!await window.whConfirm(`Pulihkan “${w}”?`)) return; KBI.sel.delete(w); kbUnign(w); }
async function kbRestoreWords(words) {
  const active = words.filter(word => KBIGN.has(word));
  if (!active.length || !await window.whConfirm(`Pulihkan ${active.length.toLocaleString('id-ID')} kata?`)) return;
  active.forEach(word => { KBIGN.delete(word); KBI.sel.delete(word); });
  KBI.copy = 0; kbSaveIgn(); KB.cc = new Map(); kbIgnRender(); kbRender(true);
}
function kbIgnSelRestore() { return kbRestoreWords([...KBI.sel]); }
function kbUnign(w) { KBIGN.delete(w); kbSaveIgn(); KB.cc = new Map(); kbIgnRender(); kbRender(true); }
async function kbIgnClear() { if (!KBIGN.size || !await window.whConfirm(`Pulihkan semua ${KBIGN.size.toLocaleString('id-ID')} kata yang diabaikan?`)) return; KBIGN.clear(); KBI.sel.clear(); kbSaveIgn(); KB.cc = new Map(); kbIgnRender(); kbRender(true); }

// ---- pengaturan & tampilan ----
async function openKbSettings() {
  showSettingPanel('kbSettingsModal');
  renderKbSettings();
  await kbEnsure();
  kbRender(true);
  if (!window.WH_CLOUD?.isAdmin) await kbRefreshShared();
}
function kbCfg(k, v) { KBCFG[k] = v; kbSaveCfg(); if (k === 'gbifSp') toast('Berlaku untuk pencarian GBIF berikutnya'); KB.show = 80; KB.cc = new Map(); KB.order = null; kbRender(true);
  if (k === 'gbifIN' && v) Object.values(KBO).forEach(o => { if (o && o.gbifInfo && o.gbifInfo.size && !o.gbifTotal) kbGbifCheck(o).then(() => { KB.cc = new Map(); kbRender(true); }); }); }
function scrollParentOf(el) { for (let p = el.parentElement; p; p = p.parentElement) { const o = getComputedStyle(p).overflowY; if ((o === 'auto' || o === 'scroll') && p.scrollHeight > p.clientHeight) return p; } return document.scrollingElement; }
function keepAnchor(find, run) {      // baris lain yang tadi terbuka menutup dan menggeser isi; geser scroll supaya baris yang diklik tetap berada di tempat jarinya
  const e0 = find(), top0 = e0 ? e0.getBoundingClientRect().top : null;
  run();
  if (top0 === null) return;
  const e1 = find(); if (!e1) return;
  const sp = scrollParentOf(e1); if (!sp) return;
  const d = e1.getBoundingClientRect().top - top0; if (Math.abs(d) > 1) sp.scrollTop += d;
}
function kbToggle(s) { keepAnchor(() => document.querySelector(`#kb .kbr[data-prefix="${s}"] .kbh`), () => { KB.open = KB.open === s ? '' : s; KB.expand = ''; KB.tab = 'all'; kbRender(true); }); }
let KBT = null;
function kbRefresh() { clearTimeout(KBT); KBT = setTimeout(() => { if (document.body.classList.contains('v-kb')) { if (KB.gm !== GM) KB.order = null; kbRender(true); } }, 80); }
function kbOpen() {
  KB.order = null; kbRender();
  if (!KB.loaded) kbEnsure().then(() => { if (document.body.classList.contains('v-kb')) kbRender(true); });
}
function kbSolveList(p, lim) {                    // kata berawalan p (WORDS sudah terurut): cari batas bawah lalu ambil beberapa
  let lo = 0, hi = WORDS.length; while (lo < hi) { const m = (lo + hi) >> 1; if (WORDS[m] < p) lo = m + 1; else hi = m; }
  const out = []; for (let i = lo; i < WORDS.length && WORDS[i].startsWith(p); i++) { if (WORDS[i] !== p) { out.push(WORDS[i]); if (out.length >= lim) break; } }
  return out;
}
function kbSolveChips(r) {
  if (r.tot < 1) return '<span class="kbmute">Belum Ada Kata</span>';
  const ws = kbSolveList(r.s, 8), rest = r.tot - ws.length;
  return ws.map(w => `<span class="dw"><b>${w.slice(0, r.s.length)}</b>${w.slice(r.s.length)}</span>`).join('') + (rest > 0 ? `<span class="kbmore">+${rest.toLocaleString('id-ID')}</span>` : '');
}
function kbEndChips(r) {
  if (r.e < 1) return '<span class="kbmute">Belum Ada Kata</span>';
  const ws = kbEndWords(r.s, 8), rest = r.e - ws.length;
  return ws.map(w => `<span class="dw">${w.slice(0, w.length - r.s.length)}<b>${r.s}</b></span>`).join('') + (rest > 0 ? `<span class="kbmore">+${rest.toLocaleString('id-ID')}</span>` : '');
}
const kbCandidateSelections = new Map(), kbCandidateGroups = new Map();
function kbCandidateTable(prefix, mode, groups, highlight) {
  const scope = mode + ':' + prefix;
  const selection = kbCandidateSelections.get(scope);
  const total = groups.reduce((sum, [,words]) => sum + words.length, 0);
  if (!total) return '';
  const groupsByName = new Map();
  for (const [name, words] of groups) {
    if (!groupsByName.has(name)) groupsByName.set(name, []);
    groupsByName.get(name).push(...words.map(({w}) => w));
  }
  kbCandidateGroups.set(scope, groupsByName);
  let remaining = KBEXP.has(prefix + '|table-' + mode) ? total : 150;
  const rendered = groups.map(([name, words]) => {
    const page = words.slice(0, Math.max(0, remaining)); remaining -= page.length;
    return {name, page};
  }).filter(({page}) => page.length);
  const visible = rendered.flatMap(({page}) => page);
  const picked = [...groupsByName.values()].flat().filter(word => selection?.has(word)).length;
  const controls = (w, action, icon, label) => `<button type="button" class="kb-candidate-action ${action}" data-word="${esc(w)}" data-tip="${label}" aria-label="${label} ${esc(w)}" onclick="kbCandidateAct(this,'${action}')"><span class="ms" aria-hidden="true">${icon}</span></button>`;
  const body = ({name,page,continued}) => `<tbody data-group="${esc(name)}">${name ? `<tr class="kb-candidate-group${continued ? ' kb-candidate-continued' : ''}"><td class="sel"><input type="checkbox" data-candidate-group="${esc(name)}" aria-label="Pilih semua kandidat ${esc(name)}" ${groupsByName.get(name).every(word=>selection?.has(word)) ? 'checked' : ''} onchange="kbCandidateCheck(this)"></td><th colspan="3" scope="rowgroup">${esc(name)}</th></tr>` : ''}
    ${page.map(({w}) => `<tr><td class="sel"><input type="checkbox" data-word="${esc(w)}" aria-label="Pilih ${esc(w)}" ${selection?.has(w) ? 'checked' : ''} onchange="kbCandidateCheck(this)"></td>
      <td><button type="button" class="kb-candidate-word" data-word="${esc(w)}" onclick="kbGoogle(this.dataset.word)" data-tip="Cari arti di Google">${highlight(w)}</button></td>
      <td class="kb-candidate-icon">${controls(w,'add','add','Tambah')}</td>
      <td class="kb-candidate-icon">${controls(w,'ignore','close','Abaikan')}</td></tr>`).join('')}</tbody>`;
  const table = list => `<table class="bltab kb-candidate-table"><colgroup><col class="kb-candidate-square"><col class="kb-candidate-text-col"><col class="kb-candidate-square"><col class="kb-candidate-square"></colgroup>
    <thead><tr><th class="sel"><input type="checkbox" class="kb-candidate-all" aria-label="Pilih semua kandidat" onchange="kbCandidateCheck(this)" ${picked === total ? 'checked' : ''}></th><th scope="col">Kata</th><th scope="col" class="table-action-heading kb-candidate-actions-heading" colspan="2">Aksi</th></tr></thead>
    ${list.map(body).join('')}</table>`;
  let left = Math.ceil(visible.length / 2);
  const lanes = [[],[]];
  for (const {name,page} of rendered) {
    if (left > 0) lanes[0].push({name,page:page.slice(0,left)});
    if (page.length > left) lanes[1].push({name,page:page.slice(left),continued:left > 0});
    left = Math.max(0,left - page.length);
  }
  return `<div class="kb-candidate-box" data-candidate-scope="${esc(scope)}" data-prefix="${esc(prefix)}"><div class="kb-candidate-lanes">${lanes.filter(lane=>lane.length).map(table).join('')}</div>
    ${visible.length < total ? `<button type="button" class="more kb-table-more" onclick="kbExp('table-${mode}')">+${(total - visible.length).toLocaleString('id-ID')} tampilkan</button>` : ''}
    <div class="bulk-action-row kb-candidate-bulk" ${picked ? '' : 'hidden'}>
      <button type="button" class="bt-seen" onclick="kbCandidateAct(this,'add')"><span class="ms" aria-hidden="true">add</span> <span data-kb-bulk-label="Tambah">Tambah (${picked.toLocaleString('id-ID')})</span></button>
      <button type="button" class="bulk-danger" onclick="kbCandidateAct(this,'ignore')"><span class="ms" aria-hidden="true">close</span> <span data-kb-bulk-label="Abaikan">Abaikan (${picked.toLocaleString('id-ID')})</span></button>
    </div></div>`;
}
function kbCandidateCheck(input) {
  const box = input.closest('.kb-candidate-box');
  const scope = box.dataset.candidateScope;
  const selection = kbCandidateSelections.get(scope) || new Set();
  const rows = [...box.querySelectorAll('input[data-word]')];
  const groupRows = key => rows.filter(item=>item.closest('tbody').dataset.group === key);
  const groupLists = kbCandidateGroups.get(scope);
  const allWords = groupLists ? [...groupLists.values()].flat() : rows.map(item => item.dataset.word);
  const select = words => words.forEach(word => input.checked ? selection.add(word) : selection.delete(word));
  if (input.classList.contains('kb-candidate-all')) {
    select(allWords);
    rows.forEach(item => { item.checked = input.checked; });
  }
  if (Object.hasOwn(input.dataset,'candidateGroup')) {
    const group = input.dataset.candidateGroup;
    groupRows(group).forEach(item => { item.checked = input.checked; });
    select(groupLists.get(group));
  }
  for (const item of rows) {
    if (item.checked) selection.add(item.dataset.word);
    else selection.delete(item.dataset.word);
  }
  if (selection.size) kbCandidateSelections.set(scope, selection);
  else kbCandidateSelections.delete(scope);
  const update = (control, words) => {
    const checked = words.filter(word => selection.has(word)).length;
    control.checked = checked === words.length;
    control.indeterminate = checked > 0 && checked < words.length;
  };
  box.querySelectorAll('.kb-candidate-all').forEach(control => update(control, allWords));
  box.querySelectorAll('[data-candidate-group]').forEach(control => {
    const words = groupLists.get(control.dataset.candidateGroup);
    update(control, words);
  });
  const count = kbSelectedCandidates(input).length;
  box.querySelector('.kb-candidate-bulk').hidden = !count;
  box.querySelectorAll('[data-kb-bulk-label]').forEach(label => {
    label.textContent = label.dataset.kbBulkLabel + ' (' + count.toLocaleString('id-ID') + ')';
  });
  const restore = box.querySelector('[data-restore-selected]');
  if (restore) restore.textContent = 'Pulihkan (' + count.toLocaleString('id-ID') + ')';
}
function kbSelectedCandidates(button) {
  const box = button.closest('.kb-candidate-box'), scope = box.dataset.candidateScope;
  const groups = kbCandidateGroups.get(scope), selection = kbCandidateSelections.get(scope);
  return groups ? [...groups.values()].flat().filter(word=>selection?.has(word))
    : [...box.querySelectorAll('input[data-word]:checked')].map(item=>item.dataset.word);
}
async function kbCandidateAct(button, action) {
  const box = button.closest('.kb-candidate-box'), scope = box.dataset.candidateScope;
  const words = button.dataset.word ? [button.dataset.word] : kbSelectedCandidates(button);
  if (!words.length) return;
  const selection = kbCandidateSelections.get(scope);
  if (action === 'ignore') {
    if (!await kbIgnoreWords(box.dataset.prefix, words)) return;
  } else {
    const fresh = words.filter(word => !WSET.has(word));
    if (!fresh.length) return;
    oodDrop(fresh);
    dbRun([{tab:'custom',remove:[],add:fresh}], fresh.length.toLocaleString('id-ID') + ' kata ditambahkan');
  }
  words.forEach(word => selection?.delete(word));
  if (!selection?.size) kbCandidateSelections.delete(scope);
}
function kbExistingPills(words, total = words.length, more = false, key = 'solve') {
  if (!words.length) return '<div class="kbno kb-existing-empty"><span class="ms" aria-hidden="true">search_off</span><div><b>Belum ada kata di kamus</b><span>Tambahkan kata dari hasil di Kata Ditemukan.</span></div></div>';
  return `<div class="kbws kb-existing-pills">${words.map(word => `<button type="button" class="dw kbpick" data-word="${esc(word)}" onclick="wdOpen(this.dataset.word)">${esc(word)}</button>`).join('')}
    ${more && total > words.length ? `<button type="button" class="more kb-table-more" onclick="kbExp('${key}')">+${(total - words.length).toLocaleString('id-ID')} tampilkan</button>` : ''}</div>`;
}
function kbExploreIgnored(prefix, words) {
  const expanded = KBEXP.has(prefix + '|ignored'), page = expanded ? words : words.slice(0, KB_IGN_PAGE);
  const remaining = words.length - page.length;
  return kbIgnoredTable(page, {prefix, more: remaining ? `<button type="button" class="more kb-table-more" onclick="kbExp('ignored')">+${remaining.toLocaleString('id-ID')} tampilkan</button>` : ''});
}
function kbGroupBySource(candidates) {
  const bySource = new Map();
  for (const item of candidates) {
    const source = item.src.find(value => value !== 'GBIF') || 'GBIF';
    if (!bySource.has(source)) bySource.set(source, []);
    bySource.get(source).push(item);
  }
  return [...bySource].sort((a, b) => b[1].length - a[1].length);
}
function kbDetailEnd(r) {
  const n = x => x.toLocaleString('id-ID'), cs = kbCands(r.s, false, 'end');
  const ok = cs.filter(c => !c.bad), rej = cs.filter(c => c.bad);
  const expanded = KBEXP.has(r.s + '|solve'), words = kbEndWords(r.s, expanded ? 2000 : 150);
  const hl = w => esc(w.slice(0, -r.s.length)) + '<b>' + esc(r.s) + '</b>';
  const table = kbCandidateTable(r.s, 'end', [...kbGroupBySource(ok),['Tidak lolos',rej]], hl);
  const ignored = [...KBIGN].filter(word=>word.length > r.s.length && word.endsWith(r.s) && kbIgnored(word) && !WSET.has(word)).sort();
  return `<div class="kbdet">
    <section class="kbsec kb-found">
      <div class="kbsh"><h4>Kata Ditemukan</h4>${solveExplorePrefix === r.s && $('solveExploreMode').dataset.mode === 'end' ? `<div class="kbacts"><button type="button" class="kbbtn" onclick="kbCopyBot('${r.s}')" aria-label="Salin ke Bot"${cs.length ? '' : ' disabled'}>${botCopyContent(kbCopyPageLabel((KBCP[r.s] || 0) % Math.max(1,Math.ceil(cs.length / KB_COPY_BATCH)),Math.ceil(cs.length / KB_COPY_BATCH)))}</button></div>` : ''}</div>
      <div class="kbbox">${table || '<div class="kbmute">Belum ada kandidat dari file unggahan.</div>'}${ignored.length ? '<div class="kbgh kb-inline-heading">Diabaikan</div>' + kbExploreIgnored(r.s, ignored) : ''}<div class="kbmute">Untuk mencari akhiran baru, unggah daftar kata dari panel Sumber Kata.</div></div>
    </section>
    <section class="kbsec kb-existing">
      <div class="kbsh"><h4>Sudah Ada <span class="kbn">(${localEndCount(r.s) !== r.e ? `${n(localEndCount(r.s))}/${n(r.e)}` : n(r.e)})</span></h4><div class="kblinks"><button class="kblink" aria-label="Pencarian" onclick="discOpenEnd('${r.s}')"><span class="ms">search</span><span class="kblink-label"> Pencarian</span></button></div></div>
      ${kbExistingPills(words, r.e, !expanded)}
    </section>
  </div>`;
}
function kbStat(s) { if (!ENDC.has(s)) return null; return { s, e: endCount(s), tot: startCount(s), seen: CONF[s] > 0, c: -1 }; }
function kbRows(md, other = null) {
  md = md || KB.mode; const M = MAXLEN[GM], ban = banSet(), q = KB.q.trim().toLowerCase(), rows = [];
  let hasQ = false;
  for (const [s] of ENDC) {
    if (q && s === q) { rows.push({ s, e: endCount(s), tot: startCount(s), seen: CONF[s] > 0, c: -1 }); hasQ = true; if (other) other.count++; continue; }
    const L = s.length; if (L < 2 || L > M || (KBCFG.len && L !== KBCFG.len) || ban.has(s)) continue;
    if (q && !s.includes(q)) continue;
    const e = endCount(s); if (e < KBCFG.minE || (KBCFG.maxE && e > KBCFG.maxE)) continue;
    if (KBCFG.chk === 'hide' && KBCHK.has(s)) continue;            // sudah dicek: disembunyikan kecuali filter diubah
    if (KBCFG.chk === 'only' && !KBCHK.has(s)) continue;
    const tot = startCount(s), seen = CONF[s] > 0;
    if ((KBCFG.sf === 'seen' && !seen) || (KBCFG.sf === 'unseen' && seen)) continue;
    const start = tot <= KBCFG.maxS && tot >= KBCFG.minS &&
      (tot >= 1 || (KBCFG.zero !== 'none' && (KBCFG.zero !== 'seen' || seen)));
    if (other && (md === 'start' || start)) other.count++;
    if (md === 'end' || start) rows.push({ s, e, tot, seen, c: -1 });
  }
  if (q && !hasQ && /^[a-z]{2,8}$/.test(q) && !ban.has(q)) {
    rows.push({ s: q, e: 0, tot: startCount(q), seen: CONF[q] > 0, c: -1 });
    if (other) other.count++;
  }
  return rows;
}
function kbSourceFailure(o, name, error) {
  if (!o.err.includes(name)) o.err.push(name);
  o.failure ??= {};
  const message = String(error?.message || '');
  const http = message.match(/\bHTTP\s+(\d{3})\b/i);
  o.failure[name] = http ? 'HTTP ' + http[1] : /timeout|timed out|waktu/i.test(message) ? 'waktu tunggu habis' : 'sumber tidak merespons';
}
function kbFailureText(o) {
  return [...new Set(o?.err || [])].map(name => name + ' (' +
    (o.failure?.[name] || 'tidak merespons') + ')').join(', ');
}
function kbFailureNote(o) {
  return o?.err?.length ? '<div class="source-error" role="status">' + esc(kbFailureText(o)) + '</div>' : '';
}
function kbEmptyWhy() {          // daftar kosong: tunjukkan filter mana yang kemungkinan penyebabnya
  const M = MAXLEN[GM], ban = banSet(), q = KB.q.trim().toLowerCase(), single = {}, any = {}; let cand = 0, outLen = 0;
  const hit = (k, only) => { any[k] = (any[k] || 0) + 1; if (only) single[k] = (single[k] || 0) + 1; };
  for (const [s] of ENDC) {
    if (q && !s.includes(q)) continue;
    const L = s.length;
    if (L < 2 || L > M) { outLen++; continue; }
    cand++;
    const f = [], e = endCount(s), tot = startCount(s), seen = CONF[s] > 0;
    if (KBCFG.len && L !== KBCFG.len) f.push('len');
    if (ban.has(s)) f.push('ban');
    if (e < KBCFG.minE || (KBCFG.maxE && e > KBCFG.maxE)) f.push('minE');
    if ((KBCFG.chk === 'hide' && KBCHK.has(s)) || (KBCFG.chk === 'only' && !KBCHK.has(s))) f.push('chk');
    if (tot > KBCFG.maxS) f.push('maxS');
    if (tot < KBCFG.minS) f.push('minS');
    if (tot < 1 && (KBCFG.zero === 'none' || (KBCFG.zero === 'seen' && !seen))) f.push('zero');
    f.forEach(k => hit(k, f.length === 1));
  }
  const li = [], say = (k, txt) => { if (any[k]) li.push([single[k] || 0, any[k], `<li>${txt}</li>`]); };
  if (q && !cand) li.push([1e9, 0, `<li>Pencarian <b>“${esc(q)}”</b>: tidak ada awalan ${outLen ? `berpanjang 2–${M} huruf (mode ${modeName()})` : ''} yang mengandung itu${outLen && q.length > M ? `. Awalan itu lebih panjang dari batas mode ini, coba pindah ke Brutal` : ''}.</li>`]);
  say('zero', `<b>Awalan tanpa kata</b> (${KBCFG.zero === 'seen' ? 'hanya yang muncul di game' : 'sembunyikan semua'}): ${any.zero} awalan yang tidak punya kata di kamus disembunyikan${single.zero ? `, ${single.zero} di antaranya muncul kalau filter ini diubah` : ''}. Ubah ke <b>Tampilkan semua</b>.`);
  say('maxS', `<b>Solve maksimal</b> (${KBCFG.maxS}): ${any.maxS} awalan punya solve lebih banyak${single.maxS ? `, ${single.maxS} muncul bila dinaikkan` : ''}.`);
  say('minS', `<b>Solve minimal</b> (${KBCFG.minS}): ${any.minS} awalan punya solve lebih sedikit. Turunkan.`);
  say('minE', `<b>Akhir minimal</b> (${KBCFG.minE}): ${any.minE} awalan berakhiran lebih sedikit${single.minE ? `, ${single.minE} muncul bila diturunkan` : ''}.`);
  say('chk', `<b>Sudah dicek</b>: ${any.chk} awalan ${KBCFG.chk === 'hide' ? 'sudah dicek dan disembunyikan' : 'belum dicek dan disembunyikan'}. Ubah filter dicek.`);
  say('len', `<b>Panjang awalan</b> (${KBCFG.len}): ${any.len} awalan berpanjang lain. Ubah ke <b>Semua</b>.`);
  say('ban', `<b>Ban</b>: ${any.ban} awalan diban.`);
  li.sort((a, b) => b[0] - a[0] || b[1] - a[1]);
  const note = !li.length ? '<li>Belum ada kata di kamus atau data awalan belum siap. Muat ulang halaman.</li>' : (li[0][0] === 0 && li.length > 1 ? '<li style="color:var(--mute)">Tidak ada satu filter pun yang sendirian menyembunyikannya: beberapa filter bekerja bersamaan. Longgarkan beberapa sekaligus.</li>' : '');
  return `<div class="kbempty"><b>Tidak ada awalan yang cocok.</b><ul class="kbwhy">${li.map(x => x[2]).join('')}${note}</ul></div>`;
}
function kbDetail(r) {
  const n = x => x.toLocaleString('id-ID'), rc = SIG4[cls4(tier(endCount(r.s), Math.max(solvesLeft(r.s), 0)))];
  const cs = kbCands(r.s), ok = cs.filter(c => !c.bad), rej = cs.filter(c => c.bad), o = KBO[r.s], loading = !!(o && (o.state === 'load' || o.more));
  const solveWords = []; for (let i = bsearchStart(r.s); i < WORDS.length && WORDS[i].startsWith(r.s); i++) { if (WORDS[i] !== r.s) solveWords.push(WORDS[i]); }
  const SMk = getSM(), mcw = new Map(solveWords.map(w => [w, used.has(w) ? 0 : allMatches(w, SMk).length]));
  solveWords.sort((a, b) => (mcw.get(b) - mcw.get(a)) || (a < b ? -1 : 1));      // yang bisa menjebak balik dulu, baru yang lain
  // semua nama yang ditemukan (unggahan + online), dipilah menurut statusnya
  const found = new Set();
  if (o) [...o.wikt, ...o.wiki, ...o.gbif, ...(o.pubchem || []), ...(o.chebi || [])].forEach(w => { if (w.startsWith(r.s) && w.length > r.s.length) found.add(w); });
  if (KB.idx) for (let i = kbLower(KB.idx, r.s); i < KB.idx.length && KB.idx[i].w.startsWith(r.s); i++) { if (KB.idx[i].w.length > r.s.length) found.add(KB.idx[i].w); }
  const exWords = [...found].filter(w => WSET.has(w)).sort(), ignWords = [...found].filter(w => !WSET.has(w) && kbIgnored(w)).sort();
  const tab = ['all', 'ex', 'new', 'rej', 'ign', 'drop'].includes(KB.tab) ? KB.tab : 'all';
  const pre = w => `<span class="kbw"><b>${w.slice(0, r.s.length)}</b>${w.slice(r.s.length)}</span>`;
  const isOpen = k => KBEXP.has(r.s + '|' + k);
  const lst = (arr, f, k) => { const op = isOpen(k), list = op ? arr : arr.slice(0, 150); return `<div class="kbws kbclamp${op ? ' open' : ''}" data-total="${arr.length}" data-key="${esc(k)}">${list.map(f).join('')}${op ? '' : `<button type="button" class="kbmoreb" onclick="kbExp('${esc(k).replace(/'/g, '')}')">+0</button>`}</div>`; };
  const sourceGroups = kbGroupBySource(ok);
  const recommendations = groups => kbCandidateTable(r.s, 'start', groups, pre);
  const existing = heading => exWords.length ? (heading ? '<div class="kbgh kb-inline-heading">' + heading + '</div>' : '') +
    kbExistingPills(isOpen('found-existing') ? exWords : exWords.slice(0, 150), exWords.length, !isOpen('found-existing'), 'found-existing') : '';
  const lone = (arr, f, k, head) => arr.length ? `<div class="kbg">${head ? `<div class="kbgh">${head} <span>(${n(arr.length)})</span></div>` : ''}${lst(arr, f, k)}</div>` : '';
  const dropWords = (o && o.droppedList ? o.droppedList : []).filter(w => w.startsWith(r.s));
  const dropChip = w => `<span class="kbc rej" title="Entri bahasa lain di Wiktionary (dibuang)">${pre(w)}</span>`;
  const views = {
    all: () => recommendations([...sourceGroups, ['Tidak lolos',rej]]) + existing('Sudah Ada') + (ignWords.length ? '<div class="kbgh kb-inline-heading">Diabaikan</div>' + kbExploreIgnored(r.s, ignWords) : ''),
    new: () => recommendations(sourceGroups),
    rej: () => recommendations([['',rej]]),
    ex: () => existing(''),
    ign: () => kbExploreIgnored(r.s, ignWords),
    drop: () => lone(dropWords, dropChip, 'drop')
  };
  const counts = { all: new Set([...found, ...cs.map(c => c.w)]).size, ex: exWords.length, new: ok.length, rej: rej.length, ign: ignWords.length, drop: dropWords.length };
  const tabBtn = (t, label, cls, tip) => (counts[t] || t === 'all' || t === 'new') ? `<button type="button" class="kbt${cls ? ' ' + cls : ''}${tab === t ? ' on' : ''}" onclick="kbTab('${t}')" title="${tip}"><span class="l">${label}</span><span class="s">${({ all: 'Semua', ex: 'Ada', new: 'Baru', rej: 'Tolak', ign: 'Abai', drop: 'Buang' })[t]}</span> <b>${n(counts[t])}</b></button>` : '';
  let pills = '';
  if (loading) pills = '<span class="kbspin"></span><span>Mencari…</span>' + (o.gbifTotal ? `<span class="kpill" title="Mengecek catatan Indonesia di GBIF">${o.gbifChecked}/${o.gbifTotal}</span>` : '');
  else if (counts.all || o) pills = `<div class="kbtabs">` + tabBtn('all', 'Ditemukan', '', 'Semua nama yang ditemukan')
    + tabBtn('ex', 'Sudah Ada', '', 'Sudah ada di kamusmu') + tabBtn('new', 'Baru', 'g', 'Kandidat baru yang lolos penyaring')
    + tabBtn('rej', 'Tidak Lolos', 'r', 'Tidak lolos penyaring') + tabBtn('ign', 'Diabaikan', '', 'Sudah kamu abaikan')
    + tabBtn('drop', 'Dibuang', '', 'Entri bahasa lain di Wiktionary yang dibuang') + `</div>`
    + (o && o.langErr ? '<span class="kpill o" title="Bahasa entri Wiktionary tidak bisa dicek">bahasa ?</span>' : '')
    + kbFailureNote(o);
  { const nT = (pills.match(/class="kbt(?: |")/g) || []).length; pills = pills.replace('<div class="kbtabs">', `<div class="kbtabs" data-n="${nT}">`); }
  const have = KB.src.length || o;
  const empty = `<div class="kbno"><span class="ms">${have || solveExplorePrefix ? 'search_off' : 'upload_file'}</span><div><b>${have ? 'Belum ada kata ditemukan' : 'Belum ada kandidat'}</b><span>${have ? 'Cari online atau tambah sumber lain di panel Sumber Kata.' : 'Unggah daftar kata di panel Sumber Kata, atau cari langsung di sumber online.'}</span></div>${have || solveExplorePrefix ? '' : `<button class="kbbtn" onclick="document.getElementById('kbFile').click()"><span class="ms">upload_file</span> Unggah file</button>`}</div>`;
  const cp = ok.concat(rej).map(c => c.w), cpT = Math.ceil(cp.length / KB_COPY_BATCH), cpI = cpT ? (KBCP[r.s] || 0) % cpT : 0;   // "Salin untuk bot": maks 15 kata per salinan
  const solvesExpanded = isOpen('solve');
  const solves = kbExistingPills(solveWords.slice(0, solvesExpanded ? 2000 : 150), solveWords.length, !solvesExpanded);
  const view = views[tab]();
  const content = view ? `<div class="kbgl">${view}</div>` : (counts.all ? '<div class="kbmute">Tidak ada.</div>' : empty);
  return `<div class="kbdet" style="--rc:${rc}">
    <section class="kbsec kb-found">
      <div class="kbsh"><h4>Kata Ditemukan</h4>
        <div class="kbacts"><button class="kbbtn" onclick="kbCopyBot('${r.s}')"${cp.length ? '' : ' disabled'} aria-label="Salin ke Bot (${kbCopyPageLabel(cpI, cpT)})" data-tip="Salin “sk cek …” untuk bot">${botCopyContent(kbCopyPageLabel(cpI, cpT))}</button><button class="kbbtn pri" onclick="kbFind('${r.s}')"${loading ? ' disabled' : ''}><span class="ms">travel_explore</span> Cari online</button></div></div>
      <div class="kbbox">${pills ? `<div class="kbstat">${pills}</div>` : ''}${content}</div>
    </section>
    <section class="kbsec kb-existing">
      <div class="kbsh"><h4>Sudah Ada <span class="kbn">(${solveWords.length !== r.tot ? `${n(solveWords.length)}/${n(r.tot)}` : n(r.tot)})</span></h4><div class="kblinks"><button class="kblink${KBCHK.has(r.s) ? ' on' : ''}" aria-label="Dicek" aria-pressed="${KBCHK.has(r.s)}" onclick="kbToggleChk('${r.s}')" data-tip="${KBCHK.has(r.s) ? esc(kbCheckedTip(r.s)) + ' · klik untuk membatalkan' : 'Tandai awalan ini sudah dicek'}"><span class="ms">${KBCHK.has(r.s) ? 'check_circle' : 'task_alt'}</span><span class="kblink-label"> Dicek</span></button><button class="kblink" aria-label="Pencarian" onclick="discOpen('${r.s}')"><span class="ms">search</span><span class="kblink-label"> Pencarian</span></button></div></div>
      ${solves}
    </section>
  </div>`;
}
function trapChip(w, SM) {     // kata dengan huruf akhir diwarnai menurut grup trapmu (garis bawah tipis bila kena dua grup); klik membuka pencarian dengan kata itu
  const ms = used.has(w) ? [] : allMatches(w, SM), nw = w.length;
  if (!ms.length) return `<span class="dw kbpick${used.has(w) ? ' u' : ''}" onclick="discOpen('${w}')" data-tip="${used.has(w) ? USED_TIP : 'Tidak menjebakmu balik'}">${w}</span>`;
  const byLen = {}; ms.forEach(m => { byLen[m.suf.length] = m; });
  const Ls = Object.keys(byLen).map(Number).sort((x, y) => x - y), maxL = Ls[Ls.length - 1];
  let out = '', run = '', cur = '', curU = '';
  const flush = () => { if (!run) return; out += cur ? `<span class="${curU ? 'tg ul' : 'tg'}" style="color:${cur}${curU ? ';--uc:' + curU : ''}">${run}</span>` : run; run = ''; };
  for (let i = 0; i < nw; i++) { const d = nw - i, L = Ls.find(x => x >= d), c = L ? gcolor(byLen[L].gi) : '', ul = L && Ls.length > 1 ? gcolor(byLen[maxL].gi) : ''; if (c !== cur || ul !== curU) { flush(); cur = c; curU = ul; } run += w[i]; }
  flush();
  return `<span class="dw kbpick" onclick="discOpen('${w}')" data-tip="${esc('Menjebakmu balik: ' + ms.map(m => `${m.suf} (${m.gi < 0 ? 'Adaptif' : '#' + (m.gi + 1)})`).join(' · '))}">${out}</span>`;
}
function kbGoogle(w) { window.open('https://www.google.com/search?q=' + encodeURIComponent('"' + w + '"'), '_blank', 'noopener'); }
function kbTab(t) { KB.tab = t; KB.expand = ''; kbRender(true); }
const KBEXP = new Set();
function kbExp(k) { KBEXP.add((solveExplorePrefix || KB.open) + '|' + k); kbRender(true); }
function kbFitLines() {      // maksimal 2 baris per daftar; sisanya ringkas jadi "+N lagi"
  document.querySelectorAll('#kb .kbclamp:not(.open), #solveExploreBody .kbclamp:not(.open)').forEach(c => {
    const more = c.querySelector('.kbmoreb'); if (!more) return;
    const chips = [...c.children].filter(e => e !== more), total = +c.dataset.total; if (!chips.length) return;
    chips.forEach(x => x.style.display = ''); more.style.display = 'none';
    const rowsOf = () => [...new Set(chips.filter(x => x.style.display !== 'none').map(x => x.offsetTop))].sort((a, b) => a - b);
    let k = chips.length; const tops = chips.map(x => x.offsetTop), uniq = [...new Set(tops)].sort((a, b) => a - b);
    if (uniq.length > 2) k = tops.filter(t => t <= uniq[1]).length;
    const apply = () => { chips.forEach((x, i) => x.style.display = i < k ? '' : 'none'); more.style.display = total > k ? '' : 'none'; more.textContent = `+${(total - k).toLocaleString('id-ID')}`; };
    apply();
    const rows = () => { const cs = [...chips.slice(0, k), ...(total > k ? [more] : [])].map(e => e.offsetTop + e.offsetHeight / 2).sort((x, y) => x - y); let n = 0, last = -1e9; cs.forEach(c => { if (c - last > 10) n++; last = c; }); return n; };
    while (k > 0 && rows() > 2) { k--; apply(); }
  });
}
(function () { let tm; addEventListener('resize', () => { clearTimeout(tm); tm = setTimeout(() => { if (document.body.classList.contains('v-kb')) { kbFitLines(); } }, 120); }); })();
let kbSourceOptions = '';
const KB_ONLINE_TAGS = { wikt:'Wiktionary', wikten:'Wiktionary EN', wiki:'Wikipedia', wikien:'Wikipedia EN',
  wikidata:'Wikidata', kateglo:'Kateglo/KBBI', pasti:'PASTI/Istilah', singkatan:'Singkatan ID',
  wilayah:'Wilayah ID', javlex:'Leksikon Jawa', daerah:'Bahasa Daerah', glr:'Google LR',
  alay:'Kamus Alay', pubchem:'PubChem', chebi:'ChEBI', rxnav:'Obat & Farmasi',
  medis:'Istilah Medis', bio:'Biologi+', gbif:'GBIF', affix:'Imbuhan' };
function kbMoveOnlineSource(key, offset) {
  const order = kbOrderSources(Object.keys(KB_ONLINE_TAGS), 'wh_kbonline_order_v1', value => value);
  const index = order.indexOf(key), next = index + offset;
  if (index < 0 || next < 0 || next >= order.length) return;
  order.splice(next, 0, order.splice(index, 1)[0]);
  lsSet('wh_kbonline_order_v1', order);
  kbRender(true);
  document.querySelector(`#kbSettingsBody [data-online-source="${key}"]:not(:disabled)`)?.focus({ preventScroll:true });
  if (document.body.classList.contains('v-search')) search();
}
function kbOrderSources(items, storeKey, idOf) {
  const saved = lsGet(storeKey, []);
  if (!Array.isArray(saved) || !saved.length) return items.slice();
  if (storeKey === 'wh_kbonline_order_v1' && items.some(it => !saved.includes(idOf(it)))) return items.slice();
  const index = new Map(saved.map((id, i) => [id, i]));
  return items.slice().sort((a, b) => (index.get(idOf(a)) ?? Infinity) - (index.get(idOf(b)) ?? Infinity));
}
function kbMovePrivateSource(index, offset) {
  const next = index + offset;
  if (index < 0 || next < 0 || index >= KB.src.length || next >= KB.src.length || next === index) return;
  KB.src.splice(next, 0, KB.src.splice(index, 1)[0]);
  lsSet('wh_kbsrc_order_v1', KB.src.map(source => source.id));
  kbBuildIdx();
  kbRender(true);
  document.querySelector(`#kbSettingsBody [data-source-index="${next}"]`)?.focus({ preventScroll:true });
}
const KB_SOURCE_DRAG = 'application/x-426800-source';
let kbDraggedSource = null, kbDropTarget = null;
function kbClearDropTarget() {
  kbDropTarget?.removeAttribute('data-drop-side');
  kbDropTarget = null;
}
function kbBeginSourceDrag(event, kind, id) {
  kbDraggedSource = {kind, id};
  event.dataTransfer.setData(KB_SOURCE_DRAG, kind + ':' + id);
  event.dataTransfer.effectAllowed = 'move';
}
function kbSourceOffset(kind, source, target) {
  if (kind === 'file') return Number(target) - Number(source);
  const order = kbOrderSources(Object.keys(KB_ONLINE_TAGS), 'wh_kbonline_order_v1', key => key);
  return order.indexOf(target) - order.indexOf(source);
}
function kbSourceDragOver(event, kind, target) {
  if (kbDraggedSource?.kind !== kind) return;
  const offset = kbSourceOffset(kind, kbDraggedSource.id, target);
  if (!offset) { kbClearDropTarget(); return; }
  event.preventDefault();
  event.dataTransfer.dropEffect = 'move';
  if (kbDropTarget !== event.currentTarget) kbClearDropTarget();
  kbDropTarget = event.currentTarget;
  kbDropTarget.dataset.dropSide = offset > 0 ? 'after' : 'before';
}
function kbDropSource(event, kind, target) {
  const data = event.dataTransfer.getData(KB_SOURCE_DRAG);
  kbClearDropTarget();
  if (!data.startsWith(kind + ':')) return;
  event.preventDefault();
  const source = data.slice(kind.length + 1), offset = kbSourceOffset(kind, source, target);
  if (kind === 'file') kbMovePrivateSource(Number(source), offset);
  else kbMoveOnlineSource(source, offset);
}
function kbSourceDrag(kind, id) {
  return ` draggable="true" ondragstart="kbBeginSourceDrag(event,'${kind}','${id}')" ondragover="kbSourceDragOver(event,'${kind}','${id}')" ondragleave="if(!this.contains(event.relatedTarget) && kbDropTarget===this)kbClearDropTarget()" ondragend="kbDraggedSource=null;kbClearDropTarget()" ondrop="kbDropSource(event,'${kind}','${id}')"`;
}
function kbSourceMenu(ev, index) {
  const source = KB.src[index];
  if (!source) return;
  const id = esc(JSON.stringify(source.id));
  showMenu(ev, [
    { t:'<span class="ms">edit</span>Edit', fn:`kbEditSource(${id})` },
    { t:'<span class="ms">visibility</span>' + (KBHIDE.has(source.id) ? 'Tampilkan' : 'Sembunyikan'), fn:`kbSrcHide(${id})` },
    { t:'<span class="ms">delete</span>Hapus', fn:`kbSrcDel(${id})` }
  ], { divided:true, flip:true });
}
function toggleKbSourceOptions(key) {
  kbSourceOptions = kbSourceOptions === key ? '' : key;
  renderKbSettings();
  document.querySelector(`#kbSettingsBody [data-source-options="${key}"]`)?.focus({preventScroll:true});
}
const KB_SOURCE_CATS = [
  { id: 'kamus', label: 'Kamus & Ensiklopedia', desc: 'Wiktionary, Wikipedia, Wikidata, Kateglo/KBBI, PASTI/Istilah, Singkatan.', items: [
    ['wikt','Wiktionary Indonesia','Entri bahasa Indonesia dari Wiktionary.'],
    ['wikten','Wiktionary Inggris','Entri lintas bahasa dari Wiktionary Inggris.'],
    ['wiki','Wikipedia Indonesia','Judul artikel berbahasa Indonesia.'],
    ['wikien','Wikipedia Inggris','Judul artikel ensiklopedia berbahasa Inggris.'],
    ['wikidata','Wikidata','Entitas dan konsep dari basis data Wikidata.'],
    ['kateglo','Kateglo/KBBI','Daftar lema kamus dan glosarium bahasa Indonesia.'],
    ['pasti','PASTI/Istilah','Glosarium dan padanan istilah bahasa Indonesia.'],
    ['singkatan','Wiktionary Singkatan','Singkatan dan kepanjangan yang tercatat.']
  ]},
  { id: 'daerah_grp', label: 'Bahasa Daerah & Gaul', desc: 'Wiktionary Jawa, Bahasa Daerah Lain, Google LR, dan Kamus Alay.', items: [
    ['javlex','Wiktionary Jawa','Kosakata bahasa Jawa.'],
    ['daerah','Bahasa Daerah Lain','Wiktionary Sunda, Melayu, Minang, Banjar, dan Bali.'],
    ['glr','Google LR','Kosakata bahasa Jawa dan Sunda.'],
    ['alay','Kamus Alay','Singkatan dan padanan kata gaul.']
  ]},
  { id: 'wilayah', label: 'Wilayah Indonesia', desc: 'Nama desa, kecamatan, kabupaten, dan provinsi (Kemendagri).', single: 'wilayah' },
  { id: 'kimia', label: 'Kimia & Sains', desc: 'PubChem dan ChEBI (nama senyawa kimia).', items: [
    ['pubchem','PubChem','Nama senyawa dari PubChem.'],
    ['chebi','ChEBI','Nama senyawa dari basis data ChEBI.']
  ]},
  { id: 'medis_grp', label: 'Medis & Farmasi', desc: 'RxNav/openFDA (obat) serta NLM/ICD-10 (istilah medis).', items: [
    ['rxnav','Obat & Farmasi','Nama obat & zat aktif dari RxNav dan openFDA.'],
    ['medis','Istilah Medis','Istilah penyakit & klinis dari NLM dan ICD-10.']
  ]},
  { id: 'bio_grp', label: 'Biologi & Taksonomi', desc: 'GBIF, iNaturalist, Catalogue of Life, dan WoRMS.', items: [
    ['gbif','GBIF','Nama ilmiah tumbuhan dan hewan.'],
    ['bio','Biologi & Taksonomi+','iNaturalist, Catalogue of Life, dan WoRMS.']
  ], extra: [
    ['gbifIN','Hanya tercatat di Indonesia (GBIF)','Batasi hasil GBIF pada spesies dengan catatan dari Indonesia.'],
    ['gbifSp','Sertakan epitet spesies (GBIF)','Tambahkan kata kedua dari nama ilmiah GBIF.']
  ]},
  { id: 'affix', label: 'Imbuhan', desc: 'Bentuk kata dari kata dasar dalam kamus.', single: 'affix', isAffix: true }
];
function kbCfgGroup(catId, on) {
  const cat = KB_SOURCE_CATS.find(c => c.id === catId);
  if (!cat) return;
  const keys = cat.single ? [cat.single] : cat.items.map(([k]) => k);
  keys.forEach(k => { KBCFG[k] = !!on; });
  kbSaveCfg();
  Object.keys(KBO).forEach(k => delete KBO[k]);
  KB.cc = new Map();
  kbRender(true);
  if (document.body.classList.contains('v-search')) search();
}
function renderKbSettings() {
  const check = (key, label, description) => `<label class="kbchk"><input type="checkbox"${KBCFG[key] !== undefined ? (KBCFG[key] ? ' checked' : '') : key === 'afxSmart' ? ' checked' : ''} onchange="kbCfg('${key}',this.checked)"><span><b>${label}</b><small>${description}</small></span></label>`;
  const optionButton = (id, label) => `<button type="button" class="kb-source-gear" aria-label="Rincian ${esc(label)}" data-source-options="${id}" aria-expanded="${kbSourceOptions === id}" onclick="toggleKbSourceOptions('${id}')"><span class="ms" aria-hidden="true">expand_more</span></button>`;
  const affixes = [['Awalan', AFX_PRE.map(x => x + '-')], ['Akhiran', AFX_SUF.map(x => '-' + x)], ['Gabungan', AFX_CONF]];
  const affixOptions = () => `<div class="kb-source-detail">${check('afxSmart','Hanya kata dasar yang cocok','Gunakan kata dasar yang bentuk berimbuhannya sudah ada di kamus.')}${affixes.map(([title, values]) =>
    `<section><h4>${title}</h4><div class="kb-affix-options">${values.map(x => `<label><input type="checkbox"${(KBCFG.afx || []).includes(x) ? ' checked' : ''} onchange="kbAfx('${x}')"><span>${x}</span></label>`).join('')}</div></section>`).join('')}
    <div class="bulk-action-row"><button type="button" onclick="kbAfxClear()"${(KBCFG.afx || []).length ? '' : ' disabled'}>Kosongkan</button></div></div>`;
  const online = KB_SOURCE_CATS.map(cat => {
    const keys = cat.single ? [cat.single] : cat.items.map(([k]) => k);
    const activeCount = keys.filter(k => !!KBCFG[k]).length;
    const isOn = activeCount > 0;
    const expandable = !!cat.items || !!cat.isAffix;
    const sub = !cat.single && activeCount > 0 && activeCount < keys.length ? `${activeCount}/${keys.length} aktif · ${cat.desc}` : cat.desc;
    const headRow = `<label class="kbchk"><input type="checkbox"${isOn ? ' checked' : ''} onchange="kbCfgGroup('${cat.id}',this.checked)"><span><b>${cat.label}</b><small>${sub}</small></span></label>`;
    let details = '';
    if (expandable && kbSourceOptions === cat.id) {
      if (cat.isAffix) details = affixOptions();
      else {
        const subRows = cat.items.map(([k, l, d]) => check(k, l, d)).join('');
        const extraRows = (cat.extra || []).map(([k, l, d]) => check(k, l, d)).join('');
        details = `<div class="kb-source-detail">${subRows}${extraRows}</div>`;
      }
    }
    return `<div class="kb-source-with-options">${headRow}${expandable ? optionButton(cat.id, cat.label) : ''}</div>${details}`;
  }).join('');
  const files = KB.src.map((x,index) => `<div class="kbsrc"${kbSourceDrag('file',index)}${KBHIDE.has(x.id) ? ' style="opacity:.55"' : ''}><span class="ms" aria-hidden="true">${x.kind === 'tumbuhan' ? 'eco' : x.kind === 'campuran' ? 'category' : 'menu_book'}</span><span class="n" title="${esc(x.name)}">${esc(x.name)}</span><small>${x.words.length.toLocaleString('id-ID')}</small><button type="button" class="sm source-menu" data-source-index="${index}" onclick="kbSourceMenu(event,${index})" aria-label="Opsi sumber"><span class="ms">more_horiz</span></button></div>`).join('') || '<div class="status">Belum ada file.</div>';
  $('kbResetChecksBtn').textContent = kbCheckReset ? 'Pulihkan' : 'Reset Sementara';
  $('kbSettingsBody').innerHTML = `<div class="setting-files">
    <section class="setting-file-section"><h3 class="stt">Sumber Kata Pribadi</h3><div class="setting-file-table">
      <div class="setting-file-row"><span class="setting-file-name"><span class="ms">description</span><span>Daftar Kata<small>TXT, CSV, JSON, TSV</small></span></span><label class="setting-file-action">Unggah<input id="kbFile" type="file" accept=".txt,.json,.csv,.tsv" onchange="kbPick(this.files[0])"></label></div>${files}</div></section>
    ${window.WH_CLOUD?.isAdmin ? '' : '<section class="setting-file-section"><h3 class="stt">Sumber Kata Bersama</h3><div class="setting-file-table" id="kbSharedSources"></div></section>'}
    <section class="setting-file-section"><h3 class="stt">Sumber Online</h3><div class="setting-file-table kb-source-options">${online}</div></section>
    <section class="setting-file-section"><h3 class="stt">Penyaring Game</h3><div class="setting-file-table kb-source-options">
      <div class="kb-source-with-options">${check('filt','Terapkan kriteria bentuk kata','Saring kata berdasarkan panjang dan pola ejaan.')}</div>
      <div class="kb-source-with-options">${check('strict2','Tolak akhiran dua konsonan','Pengecualian: ng, ks, rs, ns, st, rt, rk.')}</div>
      <p class="status">Panjang 3–15 huruf. Pola asing dan akhiran Inggris atau Latin disaring. Untuk nama ilmiah, penyaringan hanya memeriksa panjang dan famili tumbuhan (-aceae).</p>
    </div></section>
    <section class="setting-file-section"><h3 class="stt">Diabaikan</h3><div class="setting-file-table"><div class="setting-file-row"><span class="setting-file-name"><span class="ms">visibility_off</span><span>${KBIGN.size.toLocaleString('id-ID')} kata</span></span><button type="button" onclick="kbIgnOpen()">Kelola</button></div></div></section>
  </div>`;
  kbSharedRender();
}
function kbRender(keep, focusId) {
  renderSolveExplore();
  const el = $('kb');
  const settingsOpen = $('kbSettingsModal').style.display === 'flex';
  if (settingsOpen) renderKbSettings();
  if (!document.body.classList.contains('v-kb')) return;
  if (!ENDC.size) { el.innerHTML = '<div class="empty">Belum ada kata di kamus.</div>'; return; }
  const M = MAXLEN[GM], mainEl = document.querySelector('main'), keepTop = keep ? mainEl.scrollTop : 0;
  const keepFil = el.querySelector('.dfilters'), keepFilL = keepFil ? keepFil.scrollLeft : 0;
  const frozen = !!KB.order;                      // urutan & isi daftar dibekukan sampai filter/urutan/pencarian diubah pengguna
  const other = {count:0};
  let rows = frozen ? KB.order.map(kbStat).filter(Boolean) : kbRows(KB.mode, other);
  KB.gm = GM;
  const needsAllCounts = !frozen && (KBCFG.sort === 'c' || KBCFG.only);
  const waitingOnCounts = needsAllCounts && KB.mode === 'end' && kbRequestEndCounts(rows);
  if (needsAllCounts && !waitingOnCounts) {
    rows.forEach(r => { r.c = kbSummary(r.s)?.good ?? 0; });
    if (KBCFG.only) rows = rows.filter(r => r.c > 0);
  }
  const sorters = {
    s: (a, b) => KB.mode === 'end' ? a.e - b.e || a.tot - b.tot : a.tot - b.tot || b.e - a.e,
    e: (a, b) => b.e - a.e || a.tot - b.tot,
    c: (a, b) => b.c - a.c || a.tot - b.tot || b.e - a.e,
    v: (a, b) => (CONF[b.s] || 0) - (CONF[a.s] || 0) || a.tot - b.tot || b.e - a.e
  };
  if (!frozen) {
    rows.sort((a, b) => (sorters[KBCFG.sort] || sorters.s)(a, b) || a.s.localeCompare(b.s));
    if (KBCFG.chk === 'show') rows = [...rows.filter(r => !KBCHK.has(r.s)), ...rows.filter(r => KBCHK.has(r.s))];   // yang sudah dicek di paling bawah
    { const q0 = KB.q.trim().toLowerCase(); if (q0) rows = [...rows.filter(r => r.s === q0), ...rows.filter(r => r.s !== q0)]; }      // awalan yang diketik persis selalu di paling atas
    if (!waitingOnCounts) KB.order = rows.map(r => r.s);
  }
  const shown = waitingOnCounts ? [] : rows.slice(0, KB.show);
  if (KB.mode === 'end') kbRequestEndCounts(shown);
  const opposite = KB.mode === 'end' ? 'start' : 'end';
  const nMode = { [KB.mode]:rows.length, [opposite]:frozen ? kbRows(opposite).length : other.count };
  const opt = (v, t, cur, c) => `<option value="${v}"${c ? ` data-c="${c}"` : ''}${String(cur) === String(v) ? ' selected' : ''}>${t}</option>`;
  const lens = [0]; for (let L = 2; L <= M; L++) lens.push(L);
  el.innerHTML = `
    <div class="dhead"><h2 class="dtitle">Eksplor Kata</h2><button class="sm sq" onclick="openKbSettings()" aria-label="Pengaturan Eksplor Kata"><span class="ms">settings</span></button></div>
      <div class="kbgrid">
      <div class="panel">
        <div class="dsticky"><div class="dtools">
          <input id="kbq" type="search" placeholder="${KB.mode === 'end' ? 'Cari akhiran…' : 'Cari awalan…'}" autocomplete="off" value="${esc(KB.q)}" oninput="KB.q=this.value;KB.show=80;KB.order=null;kbRender(true,'kbq')">
          <div class="seg kbmode"${KBCFG.chk === 'hide' && KBCHK.size ? ` title="${KBCHK.size.toLocaleString('id-ID')} dicek disembunyikan"` : ''}>${[['start', 'Awalan'], ['end', 'Akhiran']].map(([k, t]) => `<button type="button" class="dbt${KB.mode === k ? ' active' : ''}" onclick="kbMode('${k}')">${t} <b>${nMode[k].toLocaleString('id-ID')}</b></button>`).join('')}</div>
        </div>
        <div class="dfwrap"><button class="azacc${KBF.open ? ' open' : ''}" onclick="kbFTog()"><span class="ms">tune</span><span>Filter</span><span class="azsum">${kbFAct() ? '<b class="azreset" data-tip="Klik untuk kembali ke default" onclick="event.stopPropagation();kbFReset()">Aktif</b>' : 'Default'}</span><span class="ms ch">expand_more</span></button>${KBF.open ? `<div class="dfilters">
          <label>Urutkan<select class="num" onchange="kbCfg('sort',this.value)">${opt('s', 'Kata tersedikit', KBCFG.sort)}${opt('e', 'Paling sering muncul', KBCFG.sort)}${opt('c', 'Kandidat terbanyak', KBCFG.sort)}${opt('v', 'Terverifikasi dulu', KBCFG.sort)}</select></label>
          <label>Panjang<select class="num gcol" onchange="kbCfg('len',+this.value)">${lens.map(L => opt(L, L ? L + ' huruf' : 'Semua', KBCFG.len, L ? TRC[L] : '')).join('')}</select></label>
          <label class="lr">Kata<span class="rng"><span class="rf"><b>Min</b><input type="number" min="0" placeholder="0" value="${KBCFG.minS}" onchange="kbCfg('minS',Math.max(0,+this.value||0))"></span><i></i><span class="rf"><b>Maks</b><input type="number" min="0" placeholder="∞" value="${KBCFG.maxS}" onchange="kbCfg('maxS',Math.max(0,+this.value||0))"></span></span></label>
          <label class="lr">Akhiran<span class="rng"><span class="rf"><b>Min</b><input type="number" min="1" placeholder="1" value="${KBCFG.minE}" onchange="kbCfg('minE',Math.max(1,+this.value||1))"></span><i></i><span class="rf"><b>Maks</b><input type="number" min="0" placeholder="∞" value="${KBCFG.maxE || ''}" onchange="kbCfg('maxE',Math.max(0,+this.value||0))"></span></span></label>
          <label>Awalan Tanpa Kata<select class="num" onchange="kbCfg('zero',this.value)">${opt('all', 'Tampilkan semua', KBCFG.zero)}${opt('seen', 'Hanya yang muncul di game', KBCFG.zero)}${opt('none', 'Sembunyikan semua', KBCFG.zero)}</select></label>
          <label>Tampilkan<select class="num" onchange="kbCfg('only',this.value==='1')">${opt('0', 'Semua awalan', KBCFG.only ? 1 : 0)}${opt('1', 'Hanya yang ada kandidat', KBCFG.only ? 1 : 0)}</select></label>
          <label class="lw">Muncul Di Game<select class="num" onchange="kbCfg('sf',this.value)">${opt('all', 'Semua', KBCFG.sf)}${opt('seen', 'Pernah terlihat', KBCFG.sf)}${opt('unseen', 'Belum pernah terlihat', KBCFG.sf)}</select></label>
          <label class="lw">Sudah Dicek<select class="num" onchange="kbCfg('chk',this.value)">${opt('hide', 'Sembunyikan', KBCFG.chk)}${opt('show', 'Tampilkan (pudar)', KBCFG.chk)}${opt('only', 'Hanya yang dicek', KBCFG.chk)}</select></label>
        </div>` : ''}</div>
</div>
        <div class="kbl">${shown.map(r => {
          const summary = kbSummary(r.s);
          const pages = Math.ceil((summary?.total ?? 0) / KB_COPY_BATCH);
          const page = pages ? (KBCP[r.s] || 0) % pages + 1 : 0;
          const open = KB.open === r.s;
          return `<div class="kbr${open ? ' open' : ''}${KBCHK.has(r.s) ? ' chk' : ''}" data-prefix="${r.s}"><div class="kbh">
            <div class="kb-row-main">
              <button type="button" class="kb-summary" aria-label="Buka detail ${r.s}" aria-expanded="${open}" onclick="kbToggle('${r.s}')">
                <span class="kbp"><span class="kb-prefix-label">${r.s}</span><span class="ms vfy${r.seen ? '' : ' nv'}" title="${r.seen ? 'Pernah muncul di game' : 'Belum pernah terlihat'}">${r.seen ? 'check_circle' : 'visibility_off'}</span></span>
              </button>
              <div class="kb-summary-counts">
                <span title="Kandidat baru${summary ? ' · ' + summary.good.toLocaleString('id-ID') : ''}"><span class="ms" aria-hidden="true">add_circle</span><span class="kb-summary-number">${summary?.good.toLocaleString('id-ID') ?? '…'}</span></span>
                <span title="Sudah ada · ${r.tot.toLocaleString('id-ID')}"><span class="ms" aria-hidden="true">inventory_2</span><span class="kb-summary-number">${r.tot.toLocaleString('id-ID')}</span></span>
                <span title="${KB.mode === 'end' ? 'Kata berakhiran' : 'Trigger'} · ${r.e.toLocaleString('id-ID')}"><span class="ms" aria-hidden="true">bolt</span><span class="kb-summary-number">${r.e.toLocaleString('id-ID')}</span></span>
                <button type="button" class="kb-row-copy" onclick="kbCopyBot('${r.s}')" aria-label="Salin kandidat ${r.s} ke bot (${kbCopyPageLabel(page - 1, pages)})"${pages ? '' : ' disabled'}>${botCopyContent(kbCopyPageLabel(page - 1, pages))}</button>
              </div>
            </div>
            <button type="button" class="kb-row-expand" onclick="kbToggle('${r.s}')" aria-label="Detail ${r.s}" aria-expanded="${open}"><span class="ms ch">expand_more</span></button>
          </div></div>`;
        }).reduce((html, card, index) => {
          const rowStart = index % 2 === 0;
          const rowEnd = !rowStart || index === shown.length - 1;
          if (rowStart) html += '<div class="kbpair">';
          html += card;
          if (rowEnd) {
            html += '</div>';
            const open = shown.slice(index - (rowStart ? 0 : 1), index + 1).find(row => row.s === KB.open);
            if (open) html += KB.mode === 'end' ? kbDetailEnd(open) : kbDetail(open);
          }
          return html;
        }, '') || (waitingOnCounts ? '<div class="more" role="status">Menghitung kandidat akhiran…</div>' : kbEmptyWhy())}</div>
        ${!waitingOnCounts && rows.length > KB.show ? `<div class="more" style="cursor:pointer" onclick="KB.show+=120;kbRender(true)">+${(rows.length - KB.show).toLocaleString('id-ID')} · tampilkan</div>` : ''}
      </div>

    </div>`;
  fitSh(el); kbFitLines();
  if (settingsOpen) $('kbSettingsBody').querySelectorAll('select.gcol').forEach(gcolSync);
  if (keep) mainEl.scrollTop = keepTop;
  const nf = el.querySelector('.dfilters'); if (nf) nf.scrollLeft = keepFilL;
  discFade();
  if (focusId) { const i = $(focusId); if (i) { i.focus(); i.setSelectionRange(i.value.length, i.value.length); } }
}

// ---------- tempel hasil cek bot ("CEK KATA"): saring yang Valid, pilih, lalu tambahkan ----------

const CEK = { items:[], sel:new Set(), tab:'valid', sort:{key:'t',dir:1} };
const CT = { items:[], sel:new Set(), tab:'valid', sort:{key:'t',dir:1}, preset:'', group:'' };
function fillBotPreset(id, selected) {
  const list = PRE[GM].list;
  const preset = list.find(p => p.id === selected) || activePreset(GM);
  const select = $(id);
  select.replaceChildren(...list.map(p => new Option(p.name || 'Preset', p.id)));
  select.value = preset?.id || '';
  return preset;
}
function placeBotTraps(keys, presetId, group) {
  const preset = PRE[GM].list.find(p => p.id === presetId);
  if (!preset || group === '') return false;
  if (preset === activePreset(GM)) return placeTrapsInGroup(keys, group, true);
  const selected = new Set(keys.filter(t => t.length <= MAXABS[GM]));
  if (!selected.size) return false;
  let target = preset.groups[Number(group)];
  if (group === 'new') {
    target = {name:'',color:PALETTE[preset.groups.length % PALETTE.length],suffixes:[]};
    preset.groups.push(target);
  }
  if (!target) return false;
  for (const row of preset.groups) {
    row.suffixes = row.suffixes.filter(t => !selected.has(t));
    if (row.pin) selected.forEach(t => delete row.pin[t]);
  }
  target.suffixes.push(...selected);
  selected.forEach(t => applyTrapValidity(t,'valid'));
  persistTrapValidity();
  return true;
}
function botCheckRows(trap) {
  const state = trap ? CT : CEK;
  const groups = trap ? (PRE[GM].list.find(p => p.id === CT.preset)?.groups || GROUPS) : [];
  return state.items.map(item => {
    const t = item.w;
    const valid = trap ? item.spawn : item.ok;
    const inDictionary = !trap && WSET.has(t);
    const dictionary = trap ? BL.has(t) ? 'Blacklist' : VALIDM.has(t) ? 'Valid' : 'Unchecked' : inDictionary ? 'Ada' : 'Tidak Ada';
    const existing = trap ? dictionary === (valid ? 'Valid' : 'Blacklist') : valid === inDictionary;
    const category = existing ? 'existing' : valid ? 'valid' : 'invalid';
    const available = trap || category === 'valid' || (category === 'invalid' && WSET.has(t));
    const tot = trap ? localStartCount(t) : 0, ec = trap ? localEndCount(t) : 0;
    const groupIndex = groups.findIndex(group => group.suffixes.includes(t));
    return {...item,t,category,available,dictionary,bot:valid ? 'Valid' : 'Invalid',tot,ec,ratio:inboxRatio(ec,tot),
      group:inboxGroup(t,groups),groupIndex};
  });
}
function botCheckAction(id, label, count) {
  const button = $(id);
  button.lastElementChild.textContent = label + ' (' + count.toLocaleString('id-ID') + ')';
  button.disabled = count === 0;
}
function botCheckTab(trap, tab) {
  (trap ? CT : CEK).tab = tab;
  trap ? ctRender() : cekRender();
}
function botCheckSort(trap, key) {
  setInboxSort((trap ? CT : CEK).sort,key);
  trap ? ctRender() : cekRender();
}
function ctSort(key) { botCheckSort(true,key); }
function cekSort(key) { botCheckSort(false,key); }
function botCheckToggle(trap, key, checked) {
  const state = trap ? CT : CEK;
  const rows = botCheckRows(trap).filter(row => (state.tab === 'all' || row.category === state.tab) && row.available);
  for (const {t} of rows) if (!key || key === t) checked ? state.sel.add(t) : state.sel.delete(t);
  trap ? ctRender() : cekRender();
}
const BOT_CHECK_PAGE = 50, BOT_CHECK_STEP = 100;
function botCheckMore(trap) {
  const state = trap ? CT : CEK;
  state.limit = (state.limit || BOT_CHECK_PAGE) + BOT_CHECK_STEP;
  trap ? ctRender() : cekRender();
}
function botCheckTable(trap, allRows) {
  const state = trap ? CT : CEK, prefix = trap ? 'ct' : 'cek';
  if (!state.limit) state.limit = BOT_CHECK_PAGE;
  $(prefix + 'Sum').innerHTML = allRows.length ? [...(!trap ? [['all','Semua']] : []),['valid','Valid'],['invalid','Invalid'],['existing','Sesuai Kamus']].map(([tab,label]) =>
    `<button type="button" class="dbt${tab === state.tab ? ' active' : ''}" aria-pressed="${tab === state.tab}" onclick="botCheckTab(${trap},'${tab}')">${label} <span>${tab === 'all' ? allRows.length : allRows.filter(row=>row.category === tab).length}</span></button>`).join('') : '';
  const rows = inboxSortRows(allRows.filter(row=>(state.tab === 'all' || row.category === state.tab)),state.sort);
  const shown = rows.slice(0, state.limit);
  const selectable = rows.filter(row=>row.available), selected = selectable.filter(row=>state.sel.has(row.t));
  const columns = trap ? [['Trap','t'],['Solve','tot'],['Trigger','ec','ood-trap-trigger'],['Rasio','ratio','ood-trap-ratio'],
    ['Kamus','dictionary','ood-trap-status'],['Bot','bot','ood-trap-status'],['Grup','group','inbox-group-col']] : [['Kata','t'],['Kamus','dictionary','bot-result-status'],['Bot','bot','bot-result-status']];
  const count = (row, metric, local) => {
    const bot = row[metric] ?? botCount(row.t,metric);
    if (bot === undefined) return `<span class="trap-count local-only" title="Kamus: ${local} · Bot: belum ada data">${local}</span>`;
    if (bot === local) return `<span class="trap-count synced" title="Kamus & Bot sama: ${local}">${local}</span>`;
    return `<span class="trap-count" title="Kamus: ${local} · Bot: ${bot}">${local} <small>(${bot})</small></span>`;
  };
  $(prefix + 'List').innerHTML = !rows.length ? (!state.done ? '<div class="status bot-hint">Belum ada hasil.</div>' : '') :
    `<table class="bltab bot-result-table${trap ? ' ood-trap-table' : ''}"><thead><tr><th class="sel bot-select"><input type="checkbox" aria-label="Pilih semua di tab ini" ${!selectable.length ? 'disabled' : ''} ${selected.length && selected.length === selectable.length ? 'checked' : ''} onchange="botCheckToggle(${trap},'',this.checked)"></th>${columns.map(([label,key,cls])=>sortableInboxHead(label,key,state.sort,prefix+'Sort',cls)).join('')}<th class="table-action-heading bot-row-action">Aksi</th></tr></thead><tbody>` +
    shown.map(row => `<tr class="${row.category === 'existing' ? 'bot-unavailable' : ''}"><td class="sel bot-select"><input type="checkbox" aria-label="Pilih ${row.t}" ${row.available ? '' : 'disabled'} ${state.sel.has(row.t) ? 'checked' : ''} onchange="botCheckToggle(${trap},'${row.t}',this.checked)"></td><td>${trap ? `<button class="bot-trap-detail" type="button" aria-expanded="${CT.open === row.t}" onclick="ctToggleDetail('${row.t}')">${row.t}</button>` : `<button class="discord-word-link" type="button" aria-expanded="${CEK.open === row.t}" onclick="cekToggleWord('${row.t}')"><b>${row.t}</b></button>`}</td>${trap ?
      `<td>${count(row,'sol',row.tot)}</td><td class="ood-trap-trigger">${count(row,'trig',row.ec)}</td>${inboxRatioCell(row.ec,row.tot)}<td class="ood-trap-status ${botStatusClass(row.dictionary)}">${row.dictionary}</td><td class="ood-trap-status ${botStatusClass(row.bot)}">${row.bot}</td>${inboxGroupPicker(row.t,PRE[GM].list.find(p=>p.id === CT.preset)?.groups || GROUPS,'ctMoveRowGroup',row.t.length > MAXABS[GM])}` :
      `<td class="bot-result-status">${row.dictionary}</td><td class="bot-result-status ${botStatusClass(row.bot)}">${row.bot}</td>`}<td class="bot-row-action">${botRowActions(trap,row)}</td></tr>`).join('') + '</tbody></table>' +
    (rows.length > shown.length ? `<div class="more" style="cursor:pointer" onclick="botCheckMore(${trap})">+${(rows.length - shown.length).toLocaleString('id-ID')} · tampilkan</div>` : '');
  const head = $(prefix + 'List').querySelector('thead input');
  if (head) head.indeterminate = selected.length > 0 && selected.length < selectable.length;
  return selected;
}
function ctToggleDetail(t) { CT.open = CT.open === t ? '' : t; ctRender(); }
function ctChoosePreset(id) { CT.preset = id; CT.group = ''; ctRender(); }
function ctMoveRowGroup(t, group) { if (group && placeBotTraps([t],CT.preset,group)) ctRender(); }
function ctParseInput() {
  CT.open = '';
  CT.items = ctParse($('ctIn').value);
  CT.done = '';
  CT.sel = new Set();
  CT.limit = BOT_CHECK_PAGE;
  CT.tab = botCheckRows(true).some(x=>x.category === 'valid') ? 'valid' : botCheckRows(true).some(x=>x.category === 'invalid') ? 'invalid' : 'existing';
  ctRender();
}
function ctRender() {
  const preset = fillBotPreset('ctPreset',CT.preset);
  CT.preset = preset?.id || '';
  const groupInput = $('ctGroup');
  const groups = preset?.groups || [];
  if (CT.group !== 'new' && !groups[CT.group]) CT.group = '';
  groupInput.innerHTML = '<option value="">Pilih Grup</option>' + botGroupOptions(groups,CT.group) + '<option value="new">+ Grup Baru</option>';
  groupInput.value = CT.group;
  groupInput.style.color = CT.group ? botGroupColor(groups[Number(CT.group)],Number(CT.group)) : 'var(--mute)';
  const selected = botCheckTable(true,botCheckRows(true));
  botCheckAction('ctStats','Catat Statistik',selected.filter(x=>x.sol !== undefined || x.trig !== undefined).length);
  botCheckAction('ctValid','Validasi',selected.filter(x=>x.dictionary !== 'Valid').length);
  botCheckAction('ctBlacklist','Blacklist',selected.filter(x=>x.dictionary !== 'Blacklist').length);
  $('ctGroupAdd').disabled = !CT.group || !selected.length;
  $('ctDone').textContent = CT.done === 'Solve & Trigger dicatat.' ? '' : CT.done || '';
}
function ctApply(action, key = '') {
  let selected = botCheckRows(true).filter(x=>x.category === CT.tab && (key ? key === x.t : CT.sel.has(x.t)));
  if (action === 'stats') selected = selected.filter(x=>x.sol !== undefined || x.trig !== undefined);
  if (action === 'seen') selected = selected.filter(x=>x.dictionary !== 'Valid');
  if (action === 'bl') selected = selected.filter(x=>x.dictionary !== 'Blacklist');
  if (!selected.length) return;
  const keys = selected.map(x=>x.t);
  if (action === 'group') { if (!placeBotTraps(keys,CT.preset,CT.group)) return; if (CT.group === 'new') CT.group = ''; }
  else if (action !== 'stats') blMove(keys,action);
  const ts = Date.now();
  storeDiscordStats(selected.map(x=>[x.t,{sol:x.sol,trig:x.trig,solAt:ts,trigAt:ts,ts}]));
  keys.forEach(t=>CT.sel.delete(t));
  CT.done = action === 'stats' ? 'Solve & Trigger dicatat.' : 'Pilihan trap diproses.';
  ctRender();
  if (action === 'stats') toast(CT.done);
}
function ctParse(text) {
  const traps = new Map();
  for (const block of String(text).split(/\bTrap\s*:\s*/i).slice(1)) {
    const w = block.match(/^[a-z]{1,8}\b/i)?.[0].toLowerCase();
    const status = block.match(/\bStatus\s*:\s*([^\n]+)/i)?.[1];
    if (!w || !status || traps.has(w)) continue;
    const number = field => { const value = block.match(new RegExp(field + '\\s*:\\s*([\\d.,]+)', 'i'))?.[1]; return value === undefined ? undefined : Number(value.replace(/[.,]/g,'')); };
    const sol = number('Solve'), trig = number('Trigger');
    if (/tidak\s*(?:bisa\s*(?:spawn|muncul)|valid)|\binvalid\b/i.test(status)) traps.set(w, {w,spawn:false,sol,trig});
    else if (/bisa\s*(?:spawn|muncul)|\bvalid\b/i.test(status)) traps.set(w, {w,spawn:true,sol,trig});
  }
  return [...traps.values()];
}
function ctOpen(text) { $('ctIn').value = text || ''; ctParseInput(); $('ctModal').style.display = 'flex'; if (!text) setTimeout(() => $('ctIn').focus(), 30); }
function ctClose() { $('ctModal').style.display = 'none'; }
function cekParse(text) {
  const out = new Map(), add = (w, bad) => { w = w.toLowerCase(); if (/^[a-z]{2,}$/.test(w) && !out.has(w)) out.set(w, !bad); };
  String(text).split(/\r?\n/).forEach(line => {                      // "🔹1 | Amsyong | :checkmark: Valid"
    const m = line.match(/\|\s*([A-Za-z]{2,})\s*\|[^|]*?(tidak\s*valid|invalid|valid)/i);
    if (m) add(m[1], /tidak|invalid/i.test(m[2]));
    const sv = line.match(/^\s*[`'"]?\d+[`'"]?\s*\|\s*([A-Za-z]{2,})\s*$/);     // "CARI SOLVE": "`1` | litasida" (hasil solve = kata valid)
    if (sv) add(sv[1], false);
  });
  const re = /Kata\s*:\s*([A-Za-z]{2,})[\s\S]{0,80}?Status\s*:[^\n]*?(tidak\s*valid|invalid|valid)/gi; let m;   // balasan satu kata: "Kata: X" ... "Status: Valid"
  while ((m = re.exec(text))) add(m[1], /tidak|invalid/i.test(m[2]));
  const list = /Daftar\s+(?:Solve|Trigger)\b([\s\S]*)/i.exec(text);
  if (list) {
    for (const [, word] of list[1].matchAll(/(?:^|\s)[`'"]?\d+[`'"]?\s*\|\s*([a-z]{2,})(?=\s|$)/gi)) add(word, false);
  }
  return [...out].map(([w, ok]) => ({ w, ok }));
}
function cekOpen(text) { $('cekIn').value = text || ''; cekParseInput(); $('cekModal').style.display = 'flex'; if (!text) setTimeout(() => $('cekIn').focus(), 30); }
function cekClose() { $('cekModal').style.display = 'none'; }
function cekParseInput() {
  CEK.open = '';
  CEK.items = cekParse($('cekIn').value); if ($('cekIn').value.trim()) CEK.done = null;
  CEK.sel = new Set();
  CEK.limit = BOT_CHECK_PAGE;
  CEK.tab = 'all';
  cekRender();
}

function cekToggleWord(word) { CEK.open = CEK.open === word ? '' : word; cekRender(); }
function cekExpandWord(word,length,on) { const key = 'discord:' + word + '|' + length; on ? DBEXP.add(key) : DBEXP.delete(key); cekRender(); }
function cekRender() {
  const rows = botCheckRows(false);
  const selected = botCheckTable(false,rows);
  botCheckAction('cekAddBtn','Tambah',selected.filter(row=>row.category === 'valid').length);
  botCheckAction('cekRemoveBtn','Hapus',selected.filter(row=>row.category === 'invalid').length);
  const done = CEK.done && !rows.length ? CEK.done : null;
  $('cekDone').textContent = done ? done.length + ' kata ditambahkan' : '';
}

function botStatusClass(status) {
  return status === 'Valid' ? 'valid' : ['Invalid','Blacklist'].includes(status) ? 'invalid' : 'muted';
}
function botRowActions(trap,row,trapAction = 'ctApply') {
  const action = (icon,label,command,cls='') => `<button type="button" class="sm ${cls}" aria-label="${label}" title="${label}" onclick="${command}"><span class="ms">${icon}</span></button>`;
  const t = row.t;
  if (trap) return (row.dictionary === 'Valid' ? '' : action('check','Validasi',`${trapAction}('seen','${t}')`,'valid')) +
    (row.dictionary === 'Blacklist' ? '' : action('block','Blacklist',`${trapAction}('bl','${t}')`,'invalid'));
  if (row.category === 'existing') return '';
  if (!row.available) return '<button class="sm" type="button" disabled aria-label="Tambah ke Kamus"><span class="ms">add</span></button>';
  return row.category === 'valid' ? action('add','Tambah ke Kamus',`cekApply(true,'${t}')`,'valid') :
    action('delete','Hapus dari Kamus',`cekApply(false,'${t}')`,'invalid');
}
function cekAdd() { cekApply(true); }
function cekApply(add, key = '') {
  const category = add ? 'valid' : 'invalid';
  const list = botCheckRows(false).filter(row=>row.available && row.category === category &&
    (CEK.tab === 'all' || CEK.tab === category) && (key ? key === row.t : CEK.sel.has(row.t))).map(row=>row.t);
  if (!list.length) return;
  if (!CLOUD && ws?.readyState !== 1) { toast('Bridge belum jalan'); return; }
  if (add) list.forEach(w=>DB.recent.add(w));
  const ops = add ? [{tab:'custom',remove:[],add:list}] : [['custom',CUSTOM],['base',BASE]].map(([tab,words]) => ({tab,remove:list.filter(w=>words.includes(w)),add:[]})).filter(op=>op.remove.length);
  if (!ops.length) return;
  dbRun(ops,list.length + (add ? ' kata ditambahkan' : ' kata dihapus'));
  const applied = new Set(list);
  CEK.items = CEK.items.filter(row=>!applied.has(row.w));
  list.forEach(w=>CEK.sel.delete(w));
  CEK.done = add ? list : null;
  cekRender();
}
function openBotPaste(text, fromPalette = false) {
  if (!text) return false;
  const closePalette = () => { if (fromPalette) closeCmd(); };
  if (DISCORD_CLIPBOARD_PREFIX.test(text)) {
    closePalette();
    try { reviewDiscordPayload(text); } catch { toast('Format hasil Discord tidak valid.'); }
    return true;
  }
  const traps = ctParse(text);
  if (traps.length) {
    closePalette();
    if ($('cekModal').style.display === 'flex') cekClose();
    ctOpen(text);
    return true;
  }
  const looksLikeWords = /(?:CEK\s*KATA|CARI\s*(?:SOLVE|TRIGGER)|Daftar\s*(?:Solve|Trigger))/i.test(text) ||
    /(?:\||Status\s*:)\s*[^\n]*(?:valid|invalid)/i.test(text) ||
    /^\s*[`'"]?\d+[`'"]?\s*\|\s*[A-Za-z]{2,}\s*$/m.test(text);
  if (looksLikeWords && cekParse(text).length) {
    closePalette();
    if ($('ctModal').style.display === 'flex') ctClose();
    cekOpen(text);
    return true;
  }
  return false;
}
document.addEventListener('paste', event => {
  const target = event.target;
  const editing = target instanceof Element && !!target.closest('input,textarea,[contenteditable="true"]');
  if (editing && target.matches('input[type=password]')) return;
  const text = event.clipboardData?.getData('text/plain')?.trim();
  if (!text) return;
  if (openBotPaste(text, target?.id === 'cmdIn')) event.preventDefault();
  else if (!editing || ['ctIn', 'cekIn'].includes(target.id)) toast('Hasil bot tidak dikenali');
});

// ---------- impor / ekspor trap (format Samkat: {normal:[{name,groups:[{segment,weight,mode}]}], brutal:[...]}) ----------
const RAW_KEY = 'wh_import_raw', META_KEY = 'wh_import_meta';
let IMP = null;

const dlFile = (name, text, type) => { const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([text], { type })); a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000); };
const todayS = () => new Date().toISOString().slice(0, 10);
const csvQ = v => /[",;\n\r]/.test(String(v)) ? '"' + String(v).replace(/"/g, '""') + '"' : String(v);
function csvRows(text) {           // pembaca CSV/TSV sederhana (pemisah koma, titik koma, atau tab; tanda kutip didukung)
  const first = text.split(/\r?\n/, 1)[0] || '', cnt = c => first.split(c).length - 1;
  const d = cnt('\t') ? '\t' : cnt(';') > cnt(',') ? ';' : ',', rows = []; let row = [], cur = '', q = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (q) { if (c === '"') { if (text[i + 1] === '"') { cur += '"'; i++; } else q = false; } else cur += c; }
    else if (c === '"') q = true;
    else if (c === d) { row.push(cur); cur = ''; }
    else if (c === '\n' || c === '\r') { if (c === '\r' && text[i + 1] === '\n') i++; row.push(cur); rows.push(row); row = []; cur = ''; }
    else cur += c;
  }
  if (cur || row.length) { row.push(cur); rows.push(row); }
  return rows.filter(r => r.some(x => x.trim()));
}
const WKEYS = ['word', 'kata', 'segment', 'akhiran', 'awalan', 'suffix', 'prefix', 'text', 'name', 'value', 'item'];
function listFrom(text, name) {    // daftar kata dari bentuk apa pun: JSON (array, {items}, {words}, array objek), CSV/TSV (kolom berjudul), atau teks polos
  if (/\.json$/i.test(name) || /^\s*[\[{]/.test(text)) {
    let j = null; try { j = JSON.parse(text); } catch (e) { j = null; }
    if (j !== null) {
      let arr = Array.isArray(j) ? j : ['items', 'words', 'list', 'data', 'segments', 'kata'].map(k => j && j[k]).find(Array.isArray);
      if (!arr && j && j.indexedDB && Array.isArray(j.indexedDB.words)) arr = j.indexedDB.words;
      if (!arr && j && typeof j === 'object') arr = Object.keys(j);
      if (arr) return arr.map(x => typeof x === 'string' ? x : x && typeof x === 'object' ? (WKEYS.map(k => x[k]).find(v => typeof v === 'string') || '') : '');
    }
  }
  if (/\.(csv|tsv)$/i.test(name) || /[,;\t]/.test(text.split(/\r?\n/, 1)[0] || '')) {
    const rows = csvRows(text);
    if (rows.length) {
      const ci = rows[0].map(x => x.trim().toLowerCase()).findIndex(h => WKEYS.includes(h));
      if (ci >= 0 || /\.(csv|tsv)$/i.test(name)) return (ci >= 0 ? rows.slice(1) : rows).map(r => r[ci >= 0 ? ci : 0] || '');
    }
  }
  return text.split(/[\s,;]+/);
}
function openImport() {
  IMP = { raw: null, presets: [], sel: -1, strategy: 'tier', tiers: '1000, 100, 10', zero: true, target: 'new', fname: '' };
  impRender(); $('impModal').style.display = 'flex';
}
function closeImport() { $('impModal').style.display = 'none'; }
function impPick(file) {
  if (!file) return;
  const r = new FileReader();
  r.onload = () => { try { impLoad(impParse(String(r.result), file.name), file.name); } catch (e) { toast('File tidak valid: ' + e.message); } };
  r.readAsText(file);
}
function impParse(text, fname) {
  const base = String(fname || 'File').replace(/\.[^.]+$/, '') || 'File', seg = (s, w) => ({ s: clean(String(s || '')), w: Number(w) || 0 });
  let j = null; if (/\.json$/i.test(fname) || /^\s*[\[{]/.test(text)) { try { j = JSON.parse(text); } catch (e) { j = null; } }
  const presets = [];
  if (j && !Array.isArray(j) && typeof j === 'object' && (Array.isArray(j.normal) || Array.isArray(j.brutal))) {          // Samkat
    ['normal', 'brutal'].forEach(mode => (Array.isArray(j[mode]) ? j[mode] : []).forEach(p => {
      const gl = p.groups || [];
      if (gl.some(g => g && g.groupNo !== undefined)) {          // ekspor dari 426800: grup, nama, warna, dan grup tersembunyi dipulihkan persis
        const gm = new Map(); gl.forEach(g => { const k = g.groupNo; if (!gm.has(k)) gm.set(k, { name: g.group, color: g.color, off: !!g.hidden, suffixes: [] }); gm.get(k).suffixes.push(g.segment); });
        presets.push(mkNative(mode, p.name || 'Preset', [...gm.values()]));
      } else presets.push({ mode, name: p.name || 'Preset', segs: gl.map(g => seg(g.segment, g.weight)).filter(x => x.s) });
    }));
    return { raw: j, presets };
  }
  function mkNative(mode, name, groups) { const gs = groups.map(g => ({ name: String(g.name || ''), color: g.color || '', off: !!g.off, suffixes: [...new Set((g.suffixes || []).map(x => clean(String(x))).filter(Boolean))] })).filter(g => g.suffixes.length); return { mode, name: name || 'Preset', native: true, groups: gs, segs: gs.flatMap(g => g.suffixes.map(s => ({ s, w: 0 }))) }; }
  if (j && j.presets && typeof j.presets === 'object' && !Array.isArray(j.presets)) {                                      // 426800 persis
    ['normal', 'brutal'].forEach(mode => (Array.isArray(j.presets[mode]) ? j.presets[mode] : []).forEach(p => presets.push(mkNative(mode, p.name, p.groups || []))));
    return { raw: { normal: [], brutal: [] }, presets };
  }
  let rows = [];                                                                                                          // daftar polos: {s, w, mode, preset, group}
  const sw = v => (typeof v === 'string' ? v.split(/\s+/) : [v]);
  if (Array.isArray(j) || (j && typeof j === 'object' && Array.isArray(j.items))) {
    (Array.isArray(j) ? j : j.items).forEach(x => {
      if (typeof x === 'string') { const [a, b] = sw(x); rows.push({ s: a, w: b }); }
      else if (x && typeof x === 'object') rows.push({ s: WKEYS.map(k => x[k]).find(v => typeof v === 'string'), w: x.weight ?? x.bobot, mode: x.mode, preset: x.preset, group: x.group ?? x.grup });
    });
  } else {
    const tab = csvRows(text); if (!tab.length) throw new Error('file kosong');
    const head = tab[0].map(x => x.trim().toLowerCase()), at = (...ns) => head.findIndex(h => ns.includes(h));
    const cs = at(...WKEYS), hasHead = cs >= 0;
    const cw = at('bobot', 'weight'), cm = at('mode'), cp = at('preset'), cg = at('grup', 'group');
    (hasHead ? tab.slice(1) : tab).forEach(r => {
      const c = hasHead ? cs : 0, first = (r[c] || '').trim(), parts = sw(first);
      rows.push({ s: parts[0], w: hasHead ? (cw >= 0 ? r[cw] : undefined) : (r.length > 1 && r[1] !== '' ? r[1] : parts[1]), mode: cm >= 0 ? r[cm] : undefined, preset: cp >= 0 ? r[cp] : undefined, group: cg >= 0 ? r[cg] : undefined });
    });
  }
  const map = new Map();
  rows.forEach(r => {
    const s = clean(String(r.s || '')); if (!s) return;
    const mode = String(r.mode || '').toLowerCase() === 'normal' ? 'normal' : String(r.mode || '').toLowerCase() === 'brutal' ? 'brutal' : GM, name = String(r.preset || '').trim() || base, key = mode + '|' + name;
    if (!map.has(key)) map.set(key, { mode, name, rows: [] });
    map.get(key).rows.push({ s, w: Number(r.w) || 0, g: String(r.group || '').trim() });
  });
  map.forEach(P => {
    if (P.rows.some(r => r.g)) {
      const gm = new Map(); P.rows.forEach(r => { const k = r.g || 'Tanpa grup'; if (!gm.has(k)) gm.set(k, []); gm.get(k).push(r.s); });
      presets.push(mkNative(P.mode, P.name, [...gm].map(([name, suffixes]) => ({ name, suffixes }))));
    } else presets.push({ mode: P.mode, name: P.name, segs: P.rows.map(r => ({ s: r.s, w: r.w })) });
  });
  return { raw: { normal: [], brutal: [] }, presets };
}
function impLoad(P, fname) {
  if (!P.presets.length) throw new Error('tidak ada data yang bisa dibaca (format Samkat, 426800, CSV, atau teks satu akhiran per baris)');
  IMP.raw = P.raw; IMP.presets = P.presets; IMP.fname = fname || '';
  IMP.sel = Math.max(0, P.presets.findIndex(p => p.segs.length));
  const cp = P.presets[IMP.sel];
  IMP.strategy = cp.native || !cp.segs.some(x => x.w > 0) ? 'raw' : 'tier';
  impRender();
}
function impSet(k, v) { IMP[k] = v; impRender(); }

function impBuild() {
  const p = IMP.presets[IMP.sel]; if (!p) return [];
  if (p.native && IMP.strategy === 'raw') {        // file 426800 / CSV ber-grup: grup, nama, warna, urutan tetap persis
    const max = MAXABS[p.mode], seen = new Set(); let drop = 0;
    const gs = p.groups.map(g => { const arr = g.suffixes.filter(x => { if (seen.has(x)) return false; if (x.length > max) { drop++; return false; } seen.add(x); return true; }); return { name: g.name, color: g.color, off: g.off, suffixes: arr, w: Object.fromEntries(arr.map(x => [x, 0])) }; }).filter(g => g.suffixes.length);
    IMP.dropped = drop; return gs;
  }
  const best = new Map();
  p.segs.forEach(x => { if (!best.has(x.s) || best.get(x.s) < x.w) best.set(x.s, x.w); });   // duplikat: ambil bobot tertinggi
  const max = MAXABS[p.mode];                                         // Normal maks 3 huruf, Brutal maks 7 (yang lebih panjang dari pilihan jadi redup)
  const all = [...best].map(([s, w]) => ({ s, w }));
  const items = all.filter(x => x.s.length <= max);
  IMP.dropped = all.length - items.length;
  const pos = items.filter(x => x.w > 0), zero = items.filter(x => x.w <= 0);
  const byW = (a, b) => b.w - a.w;
  // bobot dari file hanya dipakai untuk menentukan urutan/pengelompokan saat impor, lalu dibuang (w = hanya untuk pratinjau)
  const mk = (name, arr) => ({ name, color: '', suffixes: arr.map(x => x.s), w: Object.fromEntries(arr.map(x => [x.s, x.w])) });
  const groups = [];
  if (IMP.strategy === 'tier') {
    const ts = [...new Set(IMP.tiers.split(/[\s,;]+/).map(Number).filter(n => n > 0))].sort((a, b) => b - a);
    const buckets = ts.map(() => []).concat([[]]);
    pos.forEach(x => { let i = ts.findIndex(t => x.w >= t); if (i < 0) i = ts.length; buckets[i].push(x); });
    buckets.forEach((arr, i) => {
      if (!arr.length) return;
      const name = !ts.length ? 'Semua' : i === 0 ? `Bobot ≥ ${ts[0]}` : i === ts.length ? `Bobot < ${ts[ts.length - 1]}` : `Bobot ${ts[i]}–${ts[i - 1] - 1}`;
      groups.push(mk(name, [...arr].sort(byW)));
    });
  } else if (IMP.strategy === 'exact') {
    [...new Set(pos.map(x => x.w))].sort((a, b) => b - a).forEach(w => groups.push(mk('Bobot ' + w, pos.filter(x => x.w === w))));
  } else if (IMP.strategy === 'single') {
    if (pos.length) groups.push(mk('Semua (urut bobot)', [...pos].sort(byW)));
  } else if (pos.length) groups.push(mk('Impor mentah', pos));
  if (IMP.zero && zero.length) groups.push(mk('Tanpa bobot', zero));
  return groups;
}

function impPreview() {
  const gs = impBuild(), el = $('impPv'); if (!el) return;
  const total = gs.reduce((n, g) => n + g.suffixes.length, 0);
  $('impApplyBtn').disabled = !total;
  const pm = IMP.presets[IMP.sel], mn = pm.mode === 'brutal' ? 'Brutal' : 'Normal';
  const warn = IMP.dropped ? `<div class="status" style="margin-bottom:6px;color:var(--warn)"><span class="ms">warning</span> ${IMP.dropped} akhiran dilewati karena lebih dari ${MAXABS[pm.mode]} huruf (batas mode ${mn}).</div>` : '';
  el.innerHTML = gs.length ? `<div class="stt sep">Hasilnya nanti di mode ${mn} — ${total} akhiran dalam ${gs.length} grup</div>${warn}` + gs.map((g, i) =>
    `<div class="pv" style="--gc:${PALETTE[i % PALETTE.length]};margin-bottom:6px"><b>#${i + 1} ${esc(g.name)}</b> <span>(${g.suffixes.length})</span><br>${g.suffixes.slice(0, 10).map(s => `${esc(s)}${pm.native ? '' : ` <span>${g.w[s]}</span>`}`).join(' · ')}${g.suffixes.length > 10 ? ` <span>… +${g.suffixes.length - 10}</span>` : ''}</div>`).join('')
    : '<div class="status">Tidak ada akhiran dengan pilihan ini.</div>';
}

function impRender() {
  const body = $('impBody');
  const tm = IMP.presets[IMP.sel] ? IMP.presets[IMP.sel].mode : GM, tmn = tm === 'brutal' ? 'Brutal' : 'Normal';
  const hasExisting = GSTORE[tm].some(g => g.suffixes.length), nat = !!(IMP.presets[IMP.sel] && IMP.presets[IMP.sel].native);
  let h =`<label class="import-file">${IMP.fname ? '<span class="ms">description</span> <b style="color:var(--text)">' + esc(IMP.fname) + '</b> — klik untuk ganti file' : 'Pilih file trap (.json Samkat atau 426800, .csv, .txt)'}<input type="file" accept=".json,.csv,.tsv,.txt,application/json,text/csv,text/plain" style="display:none" onchange="impPick(this.files[0])"></label>`;
  if (IMP.raw) {
    h += `<div><div class="stt sep">1 · Pilih preset yang mau diimpor</div><div class="choice-table">` + IMP.presets.map((p, i) =>
      `<label class="choice-row"><input type="radio" name="impP" ${IMP.sel === i ? 'checked' : ''} ${p.segs.length ? '' : 'disabled'} onchange="impSet('sel',${i})"><span><b>${p.mode === 'brutal' ? 'Brutal' : 'Normal'} · ${esc(p.name)}</b><small>${p.segs.length} akhiran</small></span></label>`).join('') + '</div></div>';
    const S = [['tier', 'Kelompokkan per tingkat bobot (disarankan)', 'Bobot besar jadi grup #1, lalu turun. Di dalam grup diurutkan dari bobot terbesar.'],
      ['exact', 'Satu grup untuk tiap bobot yang sama', 'Bisa jadi banyak grup kalau bobotmu bervariasi.'],
      ['single', 'Satu grup saja, diurutkan berdasarkan bobot', 'Hanya mengurutkan, tanpa memecah grup.'],
      ['raw', 'Persis seperti di file', nat ? 'Grup, nama, warna, urutan, dan grup tersembunyi sama dengan di file.' : 'Satu grup, urutan sama dengan di file; bobot tidak dipakai untuk mengurutkan.']];
    h += `<div><div class="stt sep">2 · Susunan Grup</div><div class="choice-table">` + S.filter(x => !nat || x[0] === 'raw').map(([k, t, d]) =>
      `<label class="choice-row"><input type="radio" name="impS" ${IMP.strategy === k ? 'checked' : ''} onchange="impSet('strategy','${k}')"><span><b>${t}</b><small>${d}</small>${k === 'tier' && IMP.strategy === 'tier' ? `<span style="display:block;margin-top:6px" class="status">Batas bobot (pisah koma): <input class="num" style="width:150px" value="${esc(IMP.tiers)}" oninput="IMP.tiers=this.value;impPreview()"></span>` : ''}</span></label>`).join('') +
      `</div><label class="status" style="display:${nat ? 'none' : 'flex'};gap:6px;align-items:center;margin-top:4px"><input type="checkbox" ${IMP.zero ? 'checked' : ''} onchange="impSet('zero',this.checked)"> Sertakan akhiran berbobot 0 di file (masuk grup “Tanpa bobot” paling bawah)</label>
      <div class="status" style="${nat ? 'display:none;' : ''}margin-top:6px;line-height:1.5">Bobot file hanya untuk urutan awal; setelah masuk diatur lewat nomor <b>#</b>.</div></div>`;
    const curName = esc(activePreset(tm).name);
    const T = [['new', 'Buat preset baru dari file ini (disarankan)', `Namanya mengikuti file, preset yang sudah ada di mode ${tmn} tidak disentuh.`],
      ['replace', `Ganti isi preset aktif “${curName}”`, hasExisting ? 'Grup yang ada di preset itu akan hilang.' : 'Preset itu masih kosong.'],
      ['append', `Tambahkan di bawah grup preset aktif “${curName}”`, 'Akhiran yang sama dipindah ke hasil impor.']];
    h += `<div><div class="stt sep">3 · Tujuan · ${tmn}</div><div class="choice-table">` + T.map(([v, t, d]) =>
      `<label class="choice-row"><input type="radio" name="impR" ${IMP.target === v ? 'checked' : ''} onchange="impSet('target','${v}')"><span><b>${t}</b><small>${d}</small></span></label>`).join('') + '</div></div>';
    h += '<div id="impPv"></div>';
  }
  body.innerHTML = h;
  $('impApplyBtn').disabled = true;
  if (IMP.raw) impPreview();
}

function impApply() {
  const built = impBuild(); if (!built.length) return;
  const p = IMP.presets[IMP.sel], dropped = IMP.dropped || 0;
  setGM(p.mode);                                   // trap & grup terpisah per mode: masuk ke mode preset
  if (IMP.target === 'new') {                      // preset baru, nama mengikuti file (dibuat unik)
    const names = new Set(PRE[p.mode].list.map(x => x.name)); let name = p.name || 'Preset', k = 2;
    while (names.has(name)) name = `${p.name || 'Preset'} (${k++})`;
    const np = { id: uid(), name, groups: [] }; PRE[p.mode].list.push(np); PRE[p.mode].active = np.id; GROUPS = GSTORE[p.mode];
  }
  const keep = IMP.target === 'append' && GROUPS.some(g => g.suffixes.length);
  if (!keep) setGroups([]);
  else {
    const taken = new Set(built.flatMap(g => g.suffixes));
    GROUPS.forEach(g => g.suffixes = g.suffixes.filter(s => !taken.has(s)));
    setGroups(GROUPS.filter(g => g.suffixes.length));
  }
  built.forEach(g => { g.color = g.color || PALETTE[GROUPS.length % PALETTE.length]; delete g.w; if (!g.off) delete g.off; GROUPS.push(g); });
  if (IMP.raw.normal.length || IMP.raw.brutal.length) lsSet(RAW_KEY, IMP.raw);
  saveGroups(); closeImport(); renderPresetBar(); renderGroups(); search(); openGroups();
  const n = built.reduce((a, g) => a + g.suffixes.length, 0), mn = p.mode === 'brutal' ? 'Brutal' : 'Normal';
  const note = $('grpNote');
  note.innerHTML = `<span class="ms">check_circle</span> <b>${n} akhiran</b> masuk ke ${built.length} grup di mode <b>${mn}</b>${dropped ? ` (${dropped} dilewati: terlalu panjang)` : ''}. Belum selesai — sekarang cek dan rapikan di sini: seret kotak <b>#</b> untuk mengurutkan atau memindah antar grup, klik nomornya untuk mengetik posisi, ganti warna, atau pecah/gabung grup. Kalau sudah, pakai <b>📤 Ekspor</b>.`;
  note.style.display = '';
}

// ---- ekspor ----
// bobot dibuat otomatis dari urutan: grup #1 nomor #1 = bobot terbesar (N), turun satu-satu sampai 1
function exportSegments(groups, mode, incOff) {
  const flat = [];
  groups.forEach((g, gi) => { if (g.off && !incOff) return; g.suffixes.forEach(s => flat.push({ s, g, gi })); });   // grup yang disembunyikan dilewati
  const t = Date.now();   // group/groupNo/color/hidden = info tambahan supaya impor ke 426800 bisa memulihkan grup persis; situs lain mengabaikannya
  return flat.map((x, i) => Object.assign({ id: 'g' + (t + i), segment: x.s, weight: flat.length - i, mode, group: x.g.name || '', groupNo: x.gi + 1, color: x.g.color || '' }, x.g.off ? { hidden: true } : {}));
}
// semua preset di kedua mode diekspor sekaligus; preset bernama sama di file impor diganti, preset lain tetap utuh
function buildExport() {
  const incOff = $('expOff').checked, raw = lsGet(RAW_KEY, null);
  const out = raw && typeof raw === 'object' ? JSON.parse(JSON.stringify(raw)) : {};
  if (!Array.isArray(out.normal)) out.normal = [];
  if (!Array.isArray(out.brutal)) out.brutal = [];
  const info = [];
  ['normal', 'brutal'].forEach(mode => PRE[mode].list.forEach(pr => {
    const segs = exportSegments(pr.groups, mode, incOff), off = pr.groups.filter(g => g.off).reduce((n, g) => n + g.suffixes.length, 0);
    if (!segs.length) { info.push({ mode, name: pr.name, count: 0, skippedOff: off }); return; }
    const ex = out[mode].find(x => x.name === pr.name);
    if (ex) ex.groups = segs; else out[mode].push({ id: 'p' + uid(), name: pr.name, groups: segs });
    info.push({ mode, name: pr.name, count: segs.length, replaced: !!ex, skippedOff: incOff ? 0 : off });
  }));
  return { out, info, total: info.reduce((n, i) => n + i.count, 0) };
}
const EXPF = [['samkat', 'Samkat (.json)', 'Bobot dibuat dari urutan. Cocok untuk situs lain berformat Samkat; info grup ikut disimpan.'],
  ['native', '426800 (.json) · persis', 'Grup, nama, warna, urutan, dan grup tersembunyi tetap utuh. Untuk pindah perangkat atau berbagi.'],
  ['csv', 'CSV (.csv)', 'Kolom mode, preset, grup, akhiran, bobot untuk semua preset. Bisa dibuka di spreadsheet.'],
  ['txt', 'Teks (.txt)', 'Satu akhiran per baris, hanya preset aktif di mode ini.']];
let EXP = { fmt: lsGet('wh_expfmt_v1', 'samkat') }; if (!EXPF.some(f => f[0] === EXP.fmt)) EXP.fmt = 'samkat';
function expFmtSet(k) { EXP.fmt = k; lsSet('wh_expfmt_v1', k); expFmtRender(); expInfo(); }
function expFmtRender() {
  $('expFmt').innerHTML = settingChoiceTable('expF', EXP.fmt, EXPF, 'expFmtSet(this.value)', 'Format file');
}
function openExport() { $('expOff').checked = false; expFmtRender(); expInfo(); $('expModal').style.display = 'flex'; }
function closeExport() { $('expModal').style.display = 'none'; }
function expInfo() {
  const r = buildExport(), hasRaw = !!lsGet(RAW_KEY, null);
  $('expSummary').innerHTML = r.info.map(i => {
    const t = i.mode === 'brutal' ? 'Brutal' : 'Normal';
    if (!i.count) return `<b>${t} · ${esc(i.name)}</b>: kosong, dilewati.`;
    return `<b>${t} · ${esc(i.name)}</b>: ${i.count} akhiran` + (i.skippedOff ? ` (${i.skippedOff} dilewati: grup disembunyikan)` : '') + ' · ' + (i.replaced ? 'menggantikan preset bernama sama di file' : 'preset baru');
  }).join('<br>') + (EXP.fmt === 'samkat' || EXP.fmt === 'csv' ? `<br><span style="color:var(--mute)">Bobot dibuat dari nomor urut (paling atas = terbesar).${hasRaw && EXP.fmt === 'samkat' ? ' Preset lain dari file impor tetap utuh.' : ''}</span>` : '');
}
function doExport() {
  const f = EXP.fmt, incOff = $('expOff').checked, day = stampS();
  if (f !== 'samkat') {
    const flat = pr => pr.groups.filter(g => incOff || !g.off).flatMap(g => g.suffixes.map(s => [g, s]));
    if (f === 'native') {
      const out = { app: '426800', type: 'trap', version: 2, exported: new Date().toISOString(), presets: { normal: [], brutal: [] } }; let n = 0;
      ['normal', 'brutal'].forEach(m => PRE[m].list.forEach(pr => {
        const gs = pr.groups.filter(g => g.suffixes.length && (incOff || !g.off)); if (!gs.length) return;
        out.presets[m].push({ id: pr.id, name: pr.name, active: PRE[m].active === pr.id, groups: gs.map(g => ({ name: g.name || '', color: g.color || '', off: !!g.off, suffixes: g.suffixes.slice() })) });
        n += gs.reduce((a, g) => a + g.suffixes.length, 0);
      }));
      if (!n) { toast('Tidak ada yang diekspor'); return; }
      dlFile(`426800-trap-${day}.json`, JSON.stringify(out, null, 2), 'application/json'); closeExport(); toast(n + ' akhiran diekspor'); return;
    }
    if (f === 'csv') {
      const lines = ['mode,preset,grup,akhiran,bobot']; let n = 0;
      ['normal', 'brutal'].forEach(m => PRE[m].list.forEach(pr => { const fl = flat(pr); fl.forEach(([g, s], i) => { lines.push([m, pr.name, g.name || '', s, fl.length - i].map(csvQ).join(',')); n++; }); }));
      if (!n) { toast('Tidak ada yang diekspor'); return; }
      dlFile(`426800-trap-${day}.csv`, lines.join('\n') + '\n', 'text/csv'); closeExport(); toast(n + ' akhiran diekspor'); return;
    }
    const pr = activePreset(GM), fl = flat(pr);
    if (!fl.length) { toast('Preset aktif kosong'); return; }
    dlFile(`426800-trap-${GM}-${day}.txt`, fl.map(x => x[1]).join('\n') + '\n', 'text/plain'); closeExport(); toast(fl.length + ' akhiran diekspor'); return;
  }
  const r = buildExport();
  if (!r.total) { toast('Tidak ada yang diekspor'); return; }
  const blob = new Blob([JSON.stringify(r.out, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob); a.download = `samkat-trap-${stampS()}.json`; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  closeExport(); toast(r.total + ' akhiran diekspor');
}

// ---------- upload kamus ----------
let dictPending = null;
function openDict() {
  $('dictCurrent').innerHTML = 'Kamus aktif: ' + BASE.length.toLocaleString('id-ID') + ' kata' + (CLOUD ? (PDICT ? ' (milikmu: ' + PDICT.name.replace(/</g, '&lt;') + ')' : ' (default)') + '<br><small style="color:var(--mute)">Hanya berlaku di perangkat ini — kamus default tidak berubah.</small>' : '');
  if (CLOUD) { const b = $('dictRestoreBtn'); b.innerHTML = '<span class="ms">history</span> Kembali ke Default'; b.style.display = ''; b.disabled = !PDICT; }
  $('dictPreview').style.display = $('dictActions').style.display = 'none';
  dictPending = null; $('dictFile').value = '';
  $('dictModal').style.display = 'flex';
}
function closeDict() { $('dictModal').style.display = 'none'; }
['dragover', 'drop'].forEach(ev => $('dictDrop').addEventListener(ev, e => {
  e.preventDefault();
  if (ev === 'drop' && e.dataTransfer.files[0]) dictPick(e.dataTransfer.files[0]);
}));

function extractWords(text, name) {
  return [...new Set(listFrom(text, name).filter(x => typeof x === 'string').map(w => w.trim().toLowerCase()).filter(w => /^[a-z]{2,}$/.test(w)))];
}

function dictPick(file) {
  if (!file) return;
  const r = new FileReader();
  r.onload = () => {
    try {
      const words = extractWords(r.result, file.name);
      if (!words.length) throw new Error('tidak ada kata valid (a–z, min 2 huruf)');
      dictPending = { name: file.name, words };
      $('dictPreview').innerHTML = `<span class="ms">description</span> <b>${file.name}</b><div style="margin-top:10px">${words.length.toLocaleString('id-ID')} kata valid. Contoh: ${words.slice(0, 5).join(', ')}</div>`;
      $('dictPreview').style.display = $('dictActions').style.display = '';
    } catch (e) { toast('File tidak valid: ' + e.message); }
  };
  r.readAsText(file);
}

function dictRestore() {
  if (!CLOUD) { send({ type: 'restore_dictionary' }); return; }
  pdDel().then(() => { closeDict(); toast('Kembali ke kamus default'); return loadBase(); });
}
async function dictApply(m) {
  if (!dictPending) return;
  if (CLOUD) {
    const p = dictPending, words = m === 'merge' ? [...new Set([...BASE_RAW, ...p.words])].sort() : p.words;
    if (m === 'replace' && !await window.whConfirm(`Pakai ${p.words.length.toLocaleString('id-ID')} kata dari ${p.name} sebagai kamusmu? Kamus default tidak berubah dan kamu bisa kembali kapan saja.`)) return;
    dictPending = null; closeDict();
    pdSet({ name: m === 'merge' ? (PDICT ? PDICT.name : 'default + ' + p.name) : p.name, words })
      .then(() => { toast(words.length.toLocaleString('id-ID') + ' kata dipakai'); return loadBase(); })
      .catch(e => toast('Gagal menyimpan: ' + ((e && e.message) || e)));
    return;
  }
  if (!ws || ws.readyState !== 1) { toast('Bridge belum jalan'); return; }
  if (m === 'replace' && !await window.whConfirm(`Ganti kamus dengan ${dictPending.words.length.toLocaleString('id-ID')} kata dari ${dictPending.name}? Kamus lama dicadangkan.`)) return;
  ws.send(JSON.stringify({ type: 'set_dictionary', mode: m, words: dictPending.words }));
  dictPending = null; closeDict(); toast('Mengirim…');
}

// ---------- database kata: kata tambahan (custom_words.txt) dipisah dari kamus dasar (words.txt) ----------
const DB = { azOpen: !!lsGet('wh_dbaz', false), sort: 'new', qm: 'start', tab: 'custom', sel: new Set(), recent: new Set(), editing: null, vis: [], fa: new Set(), fz: new Set(), open: '', pm: 'awalan', tr: new Set(), ts: '', tm: 'or', lmin: '', lmax: '', umin: '', umax: '' };
const fmtK = n => n >= 1e6 ? (n / 1e6).toFixed(1).replace(/\.0$/, '') + 'M' : n >= 10000 ? Math.round(n / 1000) + 'K' : n >= 1000 ? (n / 1000).toFixed(1).replace(/\.0$/, '') + 'K' : String(n);
function dbAz(k, c) { const S = k === 'a' ? DB.fa : DB.fz, was = S.has(c); S.clear(); if (!was) S.add(c); DB.sel = new Set(); dbRender(); }   // satu pilihan per kategori: klik lagi untuk melepas
// filter tambahan: kata bisa dipicu lewat awalan N huruf kalau ada kata lain yang berakhiran N huruf pertamanya; panjang kata dan jumlah huruf unik min-maks
const dbExOn = () => DB.tr.size > 0 || DB.lmin !== '' || DB.lmax !== '' || DB.umin !== '' || DB.umax !== '';
function dbExOk(w) {
  const n = w.length;
  if (DB.lmin !== '' && n < +DB.lmin) return false; if (DB.lmax !== '' && n > +DB.lmax) return false;
  if (DB.umin !== '' || DB.umax !== '') { const u = new Set(w).size; if (DB.umin !== '' && u < +DB.umin) return false; if (DB.umax !== '' && u > +DB.umax) return false; }
  if (DB.tr.size) { const hit = L => dbTrHit(w, L); if (DB.tm === 'and' ? ![...DB.tr].every(hit) : ![...DB.tr].some(hit)) return false; }
  return true;
}
function dbTrMenu(ev) {      // dropdown pilihan ganda: tetap terbuka saat memilih
  const btn = ev.currentTarget;
  if (showMenu(ev, [2, 3, 4, 5, 6, 7].map(n => ({ html: `<label class="mck" onclick="event.stopPropagation()"><input type="checkbox" ${DB.tr.has(n) ? 'checked' : ''} onchange="dbTr(${n})"><i class="mdot" style="background:${TRC[n]}"></i><span>${n} huruf</span></label>` })), { left: true, gap: 6, key: 'dbtr' }) === false) return;
  const m = $('ctx'), r = btn.getBoundingClientRect(), cols = r.width >= 420 ? 3 : r.width >= 260 ? 2 : 1;      // selebar tombolnya; makin lebar makin banyak kolom
  m.style.width = r.width + 'px'; m.style.maxWidth = 'none'; m.style.display = 'grid'; m.style.gridTemplateColumns = `repeat(${cols},minmax(0,1fr))`;
  m.style.left = Math.max(8, Math.min(innerWidth - r.width - 8, r.left)) + 'px'; m.style.top = Math.max(8, Math.min(innerHeight - m.offsetHeight - 8, r.bottom + 6)) + 'px';
}
function dbPm(v) { DB.pm = v; DB.sel = new Set(); DB.open = ''; dbRender(); }
function dbBlinkSort() {
  const e = document.querySelector('#dbAZ .azs select'); if (!e) return;
  e.classList.remove('blink'); void e.offsetWidth; e.classList.add('blink'); e.addEventListener('animationend', () => e.classList.remove('blink'), { once: true });
}
function dbTm(v) { DB.tm = v; DB.sel = new Set(); dbRender(); if (v === 'or' && DB.tr.size >= 2) dbBlinkSort(); }
const dbTsEx = longFirst => { const Ls = [...DB.tr].sort((x, y) => y - x), a = Ls.length >= 2 ? Ls : [7, 6, 5], b = longFirst ? a : [...a].reverse(); return b.slice(0, 3).join(' → ') + (b.length > 3 ? ' …' : ''); };
function dbTs(v) { DB.ts = v; DB.sel = new Set(); dbRender(); }
function dbTr(L) { const was = DB.tr.size; DB.tr.has(L) ? DB.tr.delete(L) : DB.tr.add(L); DB.sel = new Set(); dbRender(); if (was < 2 && DB.tr.size >= 2 && DB.tm !== 'and') dbBlinkSort(); }
function dbEx(k, v) { DB[k] = (v === '' || !isFinite(+v)) ? '' : String(Math.max(0, Math.round(+v))); DB.sel = new Set(); dbRender(); }
function dbExClear() { DB.tr.clear(); DB.ts = ''; DB.tm = 'or'; DB.lmin = DB.lmax = DB.umin = DB.umax = ''; DB.sel = new Set(); dbRender(); }
function dbFReset() { DB.fa.clear(); DB.fz.clear(); dbExClear(); }
function dbAzClear(k) { (k === 'a' ? DB.fa : DB.fz).clear(); DB.sel = new Set(); dbRender(); }
let DBAZC = { src: null, n: -1, A: {}, Z: {} };
function dbAzToggle() { DB.azOpen = !DB.azOpen; lsSet('wh_dbaz', DB.azOpen); dbAzRender(dbSrcArr()); }
function azRows(L, cwOver) {      // bagi 26 huruf ke baris-baris; sel tetap semi-persegi, baris terakhir boleh pendek asal sisa kolom kosong genap (dipusatkan)
  const box = $('dbAZ'), w = box ? box.clientWidth : innerWidth, cw = cwOver || (innerWidth >= 1100 ? (w - 56) / 2 : w - 24), maxN = Math.max(6, Math.floor(cw / 33)), tot = L.length;
  let rows = Math.max(2, Math.ceil(tot / maxN)), n = 0;
  for (; ; rows++) { n = Math.ceil(tot / rows); let m = n; while ((rows * m - tot) % 2) m++; if (m <= maxN || rows >= tot) { n = m; break; } }
  while (rows > 1 && (rows - 1) * n >= tot) rows--;
  const out = []; for (let i = 0; i < tot; i += n) out.push(L.slice(i, i + n));
  out.n = n; return out;
}
let AZRT = 0; addEventListener('resize', () => { clearTimeout(AZRT); AZRT = setTimeout(() => { if (document.body.classList.contains('v-db') && DB.azOpen) dbAzRender(dbSrcArr()); }, 120); });
function dbAzRender(src) {
  const one = S => [...S][0].toUpperCase();
  const sum = (DB.fa.size || DB.fz.size || dbExOn()) ? '<b class="azreset" data-tip="Klik untuk kembali ke default" onclick="event.stopPropagation();dbFReset()">Aktif</b>' : 'Default';
  let body = '';
  if (DB.azOpen) {
    if (DBAZC.src !== src || DBAZC.n !== src.length) { const A = {}, Z = {}; for (const w of src) { const a = w[0], z = w[w.length - 1]; A[a] = (A[a] || 0) + 1; Z[z] = (Z[z] || 0) + 1; } DBAZC = { src, n: src.length, A, Z }; }
    const { A, Z } = DBAZC;
    const L = 'abcdefghijklmnopqrstuvwxyz'.split(''), AR = azRows(L), row = (k, T, S, lab) => `<div class="azc"><div class="azh"><span>${lab}</span>${S.size ? `<a onclick="dbAzClear('${k}')">Hapus Pilihan</a>` : ''}</div><div class="azgx">${AR.map(rw => `<div class="azr" style="grid-template-columns:repeat(${AR.n},minmax(0,1fr))">${rw.map((c, ci) => `<button${ci === 0 && rw.length < AR.n ? ` style="grid-column-start:${1 + (AR.n - rw.length) / 2}"` : ''} class="azt${S.has(c) ? ' on' : ''}${T[c] ? '' : ' z'}" onclick="dbAz('${k}','${c}')"><b>${c.toUpperCase()}</b><small>${fmtK(T[c] || 0)}</small></button>`).join('')}</div>`).join('')}</div></div>`;
    const num = (k, ph) => `<input type="number" min="0" placeholder="${ph}" value="${DB[k]}" onchange="dbEx('${k}',this.value)">`;
    const trl = DB.tr.size && DB.tr.size < 6 ? [...DB.tr].sort((x, y) => x - y).join(', ') + ' huruf' : 'Semua';
    const ex = `<div class="azc azx"><div class="azh"><span>Filter Kata</span>${dbExOn() ? '<a onclick="dbExClear()">Hapus Pilihan</a>' : ''}</div><div class="azfil"><label class="azm" title="Arah filter saat kata diklik.&#10;Tidak mengubah hasil pencarian."><span>Arah Pemicu &amp; Solve</span><span class="seg" style="display:flex"><button type="button" class="dbt${DB.pm === 'akhiran' ? '' : ' active'}" onclick="dbPm('awalan')" title="Arah filter saat kata diklik.&#10;Tidak mengubah hasil pencarian.">Awalan</button><button type="button" class="dbt${DB.pm === 'akhiran' ? ' active' : ''}" onclick="dbPm('akhiran')" title="Arah filter saat kata diklik.&#10;Tidak mengubah hasil pencarian.">Akhiran</button></span></label><label>Panjang Kata<span class="rng"><span class="rf"><b>Min</b>${num('lmin', '2')}</span><i></i><span class="rf"><b>Maks</b>${num('lmax', '∞')}</span></span></label><label>${DB.pm === 'akhiran' ? 'Akhiran Yang Bisa Spawn' : 'Awalan Hasil Spawn'}<span class="azrow"><button class="msb" onclick="dbTrMenu(event)"><span>${trl}</span><span class="ms">expand_more</span></button>${DB.tr.size >= 2 ? `<button type="button" class="azmt${DB.tm === 'and' ? ' on' : ''}" onclick="dbTm('${DB.tm === 'and' ? 'or' : 'and'}')" title="Klik untuk ganti">${DB.tm === 'and' ? 'Semua' : 'Salah Satu'}</button>` : ''}</span></label><small class="azhint">${(() => { const Ls = [...DB.tr].sort((x, y) => y - x); if (!Ls.length) return ''; const ak = DB.pm === 'akhiran', run = Ls.length >= 3 && Ls.every((x, i) => i === 0 || Ls[i - 1] - x === 1), lab = Ls.length === 1 ? Ls[0] : run ? `${Ls[Ls.length - 1]}–${Ls[0]}` : (Ls.slice(0, -1).join(', ') + (Ls.length > 2 ? ',' : '') + ' dan ' + Ls[Ls.length - 1]), base = ak ? 'akhiran' : 'awalan', pre = Ls.length === 1 ? base[0].toUpperCase() + base.slice(1) : (DB.tm === 'and' ? '<b>Semua</b> ' : '<b>Salah satu</b> ') + base; return `${pre} <b>${lab}</b> huruf ${ak ? 'bisa spawn' : 'jadi hasil spawn'}`; })()}</small></div></div>`;
    body = `<div class="azbody">${row('a', A, DB.fa, 'Awalan')}${row('z', Z, DB.fz, 'Akhiran')}${ex}</div>`;
  }
  $('dbAZ').innerHTML = `<button class="azacc${DB.azOpen ? ' open' : ''}" onclick="dbAzToggle()"><span class="ms">tune</span><span>Filter Huruf</span><span class="azsum">${sum}</span><span class="ms ch">expand_more</span></button>${body}`;
}
let DBUNDO = [];
const QA_TIP = 'Pisahkan kata dengan spasi atau koma.';
function openAdd() { $('qaLast').textContent = QA_TIP; $('qaModal').style.display = 'flex'; setTimeout(() => $('qaIn').focus(), 30); }   // tombol "Kata" dan shortcut-nya: popup kecil, bukan halaman database
function closeAdd() { $('qaModal').style.display = 'none'; }
function qaAdd() {
  const inp = $('qaIn'), tok = dbTokens(inp.value); if (!tok.length) return;
  const fresh = tok.filter(w => !WSET.has(w));
  if (!fresh.length) { $('qaLast').textContent = tok.length === 1 ? `“${tok[0]}” sudah ada di kamus.` : 'Semua sudah ada di kamus.'; inp.select(); return; }
  if (!CLOUD && (!ws || ws.readyState !== 1)) { toast('Bridge belum jalan'); return; }
  fresh.forEach(w => DB.recent.add(w));
  dbRun([{ tab: 'custom', remove: [], add: fresh }], `${fresh.length} kata ditambahkan`);
  $('qaLast').textContent = 'Ditambahkan: ' + fresh.join(', ') + (tok.length > fresh.length ? ` (${tok.length - fresh.length} sudah ada)` : '');
  inp.value = ''; inp.focus();
}
function openDb(tab, focusAdd) {
  if (tab) DB.tab = tab;
  DB.sel = new Set(); DB.editing = null; $('dbSearch').value = ''; $('dbSearch2').value = '';
  setView('db');
  if (focusAdd) openAdd();
}
function closeDb() { setView('search'); }
function dbTab(t) { DB.tab = t; DB.sel = new Set(); DB.editing = null; dbRender(); }
function renderCustom() { $('customN').textContent = CUSTOM.length; dbRender(); }
let DBALL = { b: null, c: '', arr: [] };
function dbAll() {
  const c = CUSTOM.join('\n'); if (DBALL.b !== BASE || DBALL.c !== c) { const set = new Set(BASE); CUSTOM.forEach(w => set.add(w)); DBALL = { b: BASE, c, arr: [...set].sort() }; }
  return DBALL.arr;
}
const dbWords = tab => tab === 'custom' ? CUSTOM : tab === 'all' ? dbAll() : BASE;
const dbSrcArr = () => DB.tab === 'custom' ? CUSTOM : DB.tab === 'all' ? dbAll() : BASE;
function dbPred(q) {                                              // ab* = awalan, *an = akhiran, a*z = keduanya, selain itu "mengandung"
  q = q.toLowerCase().replace(/[^a-z*]/g, ''); if (!q) return () => true;
  if (q.includes('*')) { const re = new RegExp('^' + q.split('*').join('.*') + '$'); return w => re.test(w); }
  return w => w.includes(q);
}
let DBT = 0;
function dbRenderSoon() { clearTimeout(DBT); DBT = setTimeout(dbRender, 40); }                 // ketikan beruntun digabung
function dbQuery() {                                              // hasil: pred (penyaring) + p/s (awalan/akhiran untuk disorot) + m (potongan untuk mode mengandung)
  const c = v => v.toLowerCase().replace(/[^a-z*]/g, ''), m = DB.qm, q1 = c($('dbSearch').value), q2 = c($('dbSearch2').value).replace(/\*/g, ''), q = q1.replace(/\*/g, '');
  if (m === 'start') return { pred: q ? w => w.startsWith(q) : () => true, none: !q, p: q, s: '', m: '' };
  if (m === 'end') return { pred: q ? w => w.endsWith(q) : () => true, none: !q, p: '', s: q, m: '' };
  if (m === 'both') return { pred: w => (!q || w.startsWith(q)) && (!q2 || w.endsWith(q2)), none: !q && !q2, p: q, s: q2, m: '' };
  if (!q1) return { pred: () => true, none: true, p: '', s: '', m: '' };
  if (q1.includes('*')) { const parts = q1.split('*'); return { pred: dbPred(q1), p: parts[0], s: parts[parts.length - 1], m: '' }; }
  return { pred: w => w.includes(q1), p: '', s: '', m: q1 };
}
const TRC = { 2: '#22c55e', 3: '#ff3d71', 4: '#69a8ff', 5: '#ffe033', 6: '#22d3ee', 7: '#ff8a1f' };      // warna tiap panjang awalan pemicu
function dbTrHl(w, R) {      // mode Awalan: huruf 1..L; mode Akhiran: huruf terakhir sampai L dari belakang; diwarnai sesuai panjang terpendek yang memuatnya
  const ak = DB.pm === 'akhiran', n = w.length, Ls = [...DB.tr].filter(L => dbTrHit(w, L)).sort((x, y) => x - y); if (!Ls.length) return '';
  let out = '', run = '', cur = '', curU = '', curM = false;
  const maxL = Ls[Ls.length - 1];
  const flush = () => { if (!run) return; out += (cur || curM) ? `<span class="${['tg', curU ? 'ul' : '', curM ? 'mk' : ''].filter(Boolean).join(' ')}"${cur ? ` style="color:${cur}${curU ? ';--uc:' + curU : ''}"` : ''}>${run}</span>` : run; run = ''; };
  for (let i = 0; i < n; i++) { const d = ak ? n - i : i + 1, L = Ls.find(x => x >= d), c = L ? (TRC[L] || '#999') : '', u = L && Ls.length > 1 ? (TRC[maxL] || '#999') : '', mk = !!(R && R(i)); if (c !== cur || u !== curU || mk !== curM) { flush(); cur = c; curU = u; curM = mk; } run += w[i]; }
  flush(); return out;
}
function dbHl(w, Q) {
  let p = Q.p, s = Q.s;
  if (!p && DB.fa.size) p = w[0]; if (!s && DB.fz.size) s = w[w.length - 1];
  if (p && !w.startsWith(p)) p = ''; if (s && !w.endsWith(s)) s = '';
  if (p && s && p.length + s.length > w.length) s = '';
  if (DB.tr.size) {                                                                                       // warna pemicu + sorotan latar untuk bagian yang cocok dengan pencarian
    const mi = !p && !s && Q.m ? w.indexOf(Q.m) : -1, R = i => (p && i < p.length) || (s && i >= w.length - s.length) || (mi >= 0 && i >= mi && i < mi + Q.m.length);
    const h = dbTrHl(w, R); if (h) return h;
  }
  if (!p && !s) { const i = Q.m ? w.indexOf(Q.m) : -1; return i < 0 ? w : w.slice(0, i) + '<b>' + Q.m + '</b>' + w.slice(i + Q.m.length); }
  return (p ? `<b>${p}</b>` : '') + w.slice(p.length, w.length - s.length) + (s ? `<span class="end">${s}</span>` : '');
}
// ---- pengambilan kata cepat: tanpa mengurutkan 226 ribu kata tiap ketikan ----
let DBX = { base: null, az: null, len: null };
function dbBaseIdx(S = BASE) {                                    // sekali per sumber: daftar urut a-z + pengelompokan per panjang
  if (DBX.base !== S) {
    let ok = true; for (let i = 1; i < S.length; i++) if (S[i - 1] > S[i]) { ok = false; break; }
    const az = ok ? S : S.slice().sort(), len = []; for (const w of az) (len[w.length] || (len[w.length] = [])).push(w);
    DBX = { base: S, az, len };
  }
  return DBX;
}
const dbTrHit = (w, L) => {
  if (w.length <= L) return false;
  if (DB.pm === 'akhiran') return startCount(w.slice(w.length - L)) >= 2;      // akhiran L huruf bisa spawn: solve-nya 2 atau lebih
  const p = w.slice(0, L); return endCount(p) > 0 && startCount(p) >= 2;      // awalan L huruf hasil spawn: ada kata berakhiran itu, dan solve-nya 2 atau lebih
};      // awalan L huruf: ada kata lain yang berakhiran itu, dan solve-nya 2 atau lebih (1 solve tidak muncul di game)
const dbTrLevel = w => { let b = 0; for (const L of DB.tr) if (dbTrHit(w, L)) b++; return b; };      // banyaknya pemicu (panjang) yang cocok untuk kata ini      // panjang awalan pemicu terpanjang yang cocok untuk kata ini
function dbPick(custom, src, pred, none, sort) {
  if (sort === 'trig' || sort === 'trigs') {
    const buckets = new Map();
    const ordered = custom ? src.slice().sort() : dbBaseIdx(src).az;
    for (const word of ordered) {
      if (!none && !pred(word)) continue;
      const level = dbTrLevel(word);
      if (!buckets.has(level)) buckets.set(level, []);
      buckets.get(level).push(word);
    }
    return [...buckets.keys()].sort((a, b) => sort === 'trig' ? b - a : a - b).flatMap(level => buckets.get(level));
  }
  if (custom) {
    const rows = src.filter(pred);
    if (sort === 'old') rows.reverse();
    if (sort === 'az' || sort === 'za') rows.sort();
    if (sort === 'za') rows.reverse();
    if (sort === 'short' || sort === 'long') rows.sort((a, b) =>
      (sort === 'short' ? a.length - b.length : b.length - a.length) || (a < b ? -1 : a > b ? 1 : 0));
    return rows;
  }
  const {az, len} = dbBaseIdx(src);
  if (sort === 'short' || sort === 'long') {
    const lengths = len.filter(Boolean);
    if (sort === 'long') lengths.reverse();
    return lengths.flatMap(words => none ? words : words.filter(pred));
  }
  const rows = none ? az : az.filter(pred);
  return sort === 'za' ? (rows === az ? rows.slice() : rows).reverse() : rows;
}
function dbOrderBy(key) {
  const pairs = {kata:['az','za'],panjang:['short','long'],tanggal:['new','old'],pemicu:['most','least']};
  const [first,second] = pairs[key];
  dbSetSort(DB.sort === first ? second : first);
}
function dbOrderHeaders() {
  const groups = [['Kata','kata','az','za'],['Panjang','panjang','short','long']];
  if (DB.tab === 'custom') groups.push(['Tanggal','tanggal','old','new']);
  if (DB.tr.size >= 2 && DB.tm !== 'and') groups.push(['Pemicu','pemicu','least','most']);
  const current = DB.tab !== 'custom' && ['new','old'].includes(DB.sort) ? 'az' : DB.sort;
  $('dbOrderHead').innerHTML = '<table class="bltab"><thead><tr>' + groups.map(([label,key,ascending,descending]) =>
    sortableInboxHead(label,key,{key:[ascending,descending].includes(current) ? key : '',dir:current === descending ? -1 : 1},'dbOrderBy')).join('') + '</tr></thead></table>';
}
function dbSetSort(k) { DB.sort = k; DB.sel = new Set(); dbRender(); }
function dbScan(v) {                                              // scan OCR saat di halaman database: langsung cari kata yang cocok
  DB.fa.clear(); DB.fz.clear(); DB.tr.clear(); DB.ts = ''; DB.tm = 'or'; DB.lmin = DB.lmax = DB.umin = DB.umax = ''; DB.sel = new Set(); $('dbSearch2').value = '';
  const m = mode === 'end' ? 'end' : 'start'; $('dbSearch').value = v; dbSetMode(m);
}
function dbModeMenu(ev) {
  const it = (m, t) => ({ t: `<span class="ms">${DB.qm === m ? 'check' : ''}</span> ${t}`, fn: `dbSetMode('${m}')` });
  showMenu(ev, [it('start', 'Awalan'), it('end', 'Akhiran'), it('both', 'Awalan + Akhiran'), it('any', 'Mengandung')]);
}
function dbSetMode(m) {
  DB.qm = m; DB.sel = new Set();
  if (m === 'start' || m === 'end') { const pm = m === 'start' ? 'awalan' : 'akhiran'; if (DB.pm !== pm) { DB.pm = pm; DB.open = ''; } }      // mode filter ikut mode cari (default), tetap bisa diganti manual di Filter Kata
  $('dbSearch2').style.display = m === 'both' ? '' : 'none'; $('dbSearch2').parentElement.classList.toggle('two', m === 'both');
  $('dbModeGlyph').textContent = { any: '·A·', start: 'A···', end: '···Z', both: 'A···Z' }[m];
  $('dbSearch').placeholder = { any: 'Cari kata…', start: 'Awalan…', end: 'Akhiran…', both: 'Awalan…' }[m];
  dbRender();
}
function dbRender() {
  if (!document.body.classList.contains('v-db')) return;
  const custom = DB.tab === 'custom', Q = dbQuery(), pred0 = Q.pred, src = custom ? CUSTOM.slice().reverse() : DB.tab === 'all' ? dbAll() : BASE;   // tambahan: yang terbaru di atas
  dbAzRender(src);
  const fa = DB.fa, fz = DB.fz, ex = dbExOn(), pred = w => (!fa.size || fa.has(w[0])) && (!fz.size || fz.has(w[w.length - 1])) && pred0(w) && (!ex || dbExOk(w));
  let none = Q.none && !fa.size && !fz.size && !ex, so = ['new','old'].includes(DB.sort) && !custom ? 'az' : DB.sort;
  if ((DB.sort === 'most' || DB.sort === 'least') && !(DB.tr.size >= 2 && DB.tm !== 'and')) { DB.sort = custom ? 'new' : 'az'; so = ['new','old'].includes(DB.sort) && !custom ? 'az' : DB.sort; }      // opsi tambahan hanya ada untuk 2+ panjang dengan Salah satu
  else if (DB.sort === 'most') so = 'trig'; else if (DB.sort === 'least') so = 'trigs';
  const vis = dbPick(custom, src, pred, none, so);
  DB.vis = vis;
  { const sel = $('dbSrc'), n = a => a.length.toLocaleString('id-ID'); if (sel) { sel.innerHTML = `<option value="custom">Tambahan</option><option value="base">Default</option><option value="all">Semua</option>`; sel.value = DB.tab; } }
  $('dbCount').textContent = `${vis.length.toLocaleString('id-ID')} kata`;
  dbOrderHeaders();
  const key = [DB.tab, DB.sort, DB.qm, $('dbSearch').value, $('dbSearch2').value, [...fa], [...fz], [...DB.tr], DB.pm, DB.ts, DB.tm, DB.lmin, DB.lmax, DB.umin, DB.umax, src.length].join('|'), sc = $('dbList').scrollTop;
  if (key !== DB.key) { DB.key = key; DB.shown = DB_CHUNK; }                                            // kueri baru: mulai dari bagian pertama; edit/hapus: pertahankan posisi
  DB.Q = Q; DB.custom = custom; DB.shown = Math.min(Math.max(DB.shown, DB_CHUNK), vis.length);
  $('dbList').innerHTML = vis.length ? vis.slice(0, DB.shown).map(dbRowHtml).join('') + dbMoreMarkup() : `<div class="more">${custom && !CUSTOM.length ? 'Belum ada kata tambahan. Tambahkan lewat panel Tambah kata.' : 'Tidak ada kata yang cocok.'}</div>`;
  $('dbList').scrollTop = sc;
  if (DB.editing) { const el = $('dbEditIn'); if (el) { el.focus(); el.select(); } }
  dbSelInfo();
  const list = $('dbList'), first = list.firstElementChild;
  const fit = () => {
    if (!document.body.classList.contains('v-db') || list.firstElementChild !== first) return;
    dbFitWords(); dbFitDet();
  };
  if (DB.open) fit();
  else requestAnimationFrame(fit);
}
const DB_CHUNK = 120;
function dbBreakAt(el, idx, hy) {
  const tw = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let n, acc = 0;
  while ((n = tw.nextNode())) { if (acc + n.length > idx) { const t = n.splitText(idx - acc); if (hy) t.parentNode.insertBefore(Object.assign(document.createElement('span'), { className: 'hy' }), t); t.parentNode.insertBefore(Object.assign(document.createElement('br'), { className: 'fb' }), t); return; } acc += n.length; }
}
// batas suku kata sederhana (bahasa Indonesia): V-KV, VK-KV; ng, ny, sy, kh dihitung satu konsonan
function sylBreaks(w) {
  const v = c => 'aeiou'.includes(c), u = []; let i = 0;
  while (i < w.length) { const d = w.slice(i, i + 2); if (!v(w[i]) && ['ng', 'ny', 'sy', 'kh', 'ch', 'sh', 'th', 'ph'].includes(d)) { u.push([i, 2, 0]); i += 2; } else { u.push([i, 1, v(w[i]) ? 1 : 0]); i++; } }
  const out = [];
  for (let k = 0; k < u.length; k++) {
    if (!u[k][2]) continue;
    let j = k + 1; while (j < u.length && !u[j][2]) j++;
    if (j >= u.length) break;
    const c = j - k - 1;
    if (c === 0) out.push(u[j][0]); else if (c === 1) out.push(u[k + 1][0]); else out.push(u[k + 2][0]);
    k = j - 1;
  }
  return out;
}
function dbFirstLine(w) {                                                // jumlah huruf yang muat di baris pertama (pemecahan bawaan browser)
  const tw = document.createTreeWalker(w, NodeFilter.SHOW_TEXT), r = document.createRange(); let n, i = 0, top0 = null;
  while ((n = tw.nextNode())) for (let k = 0; k < n.length; k++, i++) { r.setStart(n, k); r.setEnd(n, k + 1); const b = r.getBoundingClientRect(); if (!b.height) continue; if (top0 === null) top0 = b.top; else if (b.top > top0 + 4) return i; }
  return i;
}
function dbFitWords(words) {                                                 // kata yang harus turun baris dibagi rata (tidak ada satu huruf yatim di baris bawah)
  const L = $('dbList'); if (!L) return;
  const ws = words || [...L.querySelectorAll('.dbw')];
  if (!ws.length) return;
  if (!words) ws.forEach(w => { w.querySelectorAll('br.fb,span.hy').forEach(b => b.remove()); w.normalize(); });
  const lh = parseFloat(getComputedStyle(ws[0]).lineHeight) || 18;
  const need = ws.map(w => Math.round(w.getBoundingClientRect().height / lh));
  ws.forEach((w, i) => {
    const n = need[i]; if (n < 2) return; const txt = w.textContent, len = txt.length;
    if (n === 2) { const fit = dbFirstLine(w), bs = sylBreaks(txt.toLowerCase()).filter(b => b >= 3 && len - b >= 4), ok = bs.filter(b => b <= fit - 1);
      const b = ok.length ? ok[ok.length - 1] : bs.length ? bs[0] : 0;
      if (b) { dbBreakAt(w, b, true); if (Math.round(w.getBoundingClientRect().height / lh) <= 2) return; w.querySelectorAll('br.fb,span.hy').forEach(x => x.remove()); w.normalize(); } }
    const chunk = Math.ceil(len / n); for (let k = n - 1; k >= 1; k--) dbBreakAt(w, chunk * k);
  });
}
function dbToggle(ev, w) {
  if (ev.target.closest('button,input,textarea,select')) return;
  keepAnchor(() => document.querySelector(`#dbList .dbrow[onclick="dbToggle(event,'${w}')"]`), () => { DB.open = DB.open === w ? '' : w; dbRender(); });
}
function dbGoSearch(v, m) { DB.open = ''; DB.fa.clear(); DB.fz.clear(); DB.tr.clear(); DB.ts = ''; DB.tm = 'or'; DB.lmin = DB.lmax = DB.umin = DB.umax = ''; DB.sel = new Set(); $('dbSearch2').value = ''; $('dbSearch').value = v; dbSetMode(m); const l = $('dbList'); if (l) l.scrollTop = 0; }
function dbDetailHtml(w, { review = false, expandHandler = 'discordWordExpand' } = {}) {
  const changeLabel = ENTRY_CHANGES['word:' + w]?.ts ? entryDateLabel('word', w) : '';
  const expand = review ? expandHandler : 'dbExp';
  const ak = !review && DB.pm === 'akhiran', Ls = [7, 6, 5, 4, 3, 2].filter(L => L <= w.length), az = dbBaseIdx().az, secs = [];
  for (const L of Ls) {
    // mode Awalan: kata yang BERAKHIRAN awalan w (L huruf pertama); mode Akhiran: kata yang BERAWALAN akhiran w (L huruf terakhir)
    const p = ak ? w.slice(w.length - L) : w.slice(0, L), list = []; let total = 0;
    const op = DBEXP.has((review ? 'discord:' : '') + w + '|' + L); for (let i = 0; i < az.length; i++) { const x = az[i]; if (x === w) continue; if (ak ? x.startsWith(p) : x.endsWith(p)) { total++; if (list.length < (op ? 1500 : 40)) list.push(x); } }
    const col = 'var(--ok)', chip = x => ak ? `<span class="dw"${review ? '' : ` onclick="wdOpen('${x}')"`}><b style="color:${col}">${p}</b>${x.slice(L)}</span>` : `<span class="dw"${review ? '' : ` onclick="wdOpen('${x}')"`}>${x.slice(0, x.length - L)}<b style="color:${col}">${p}</b></span>`;
    const lab = ak ? `${total.toLocaleString('id-ID')} solve${total < 2 ? ' · tidak muncul di game' : ''}` : `${total.toLocaleString('id-ID')} kata berakhiran`;
    secs.push(`<div class="dbds${!review && DB.tr.size && !DB.tr.has(L) ? ' dim' : ''}${ak && total < 2 ? ' lo' : ''}"><div class="dbdh"><span class="dbdhr"><b style="color:${col}">${p}</b>${review ? '' : `<button type="button" class="blsrch" onclick="${ak ? `discOpen('${p}')` : `discOpenEnd('${p}')`}" data-tip="Cari di pencarian"><span class="ms">search</span></button>`}</span><span>${lab}</span></div><div class="dbdc"${op ? '' : ` data-total="${total}"`}>${list.map(chip).join('')}${total > 0 ? (op ? `<button type="button" class="kbmore dbmore" onclick="${expand}('${w}',${L},false)">Sembunyikan</button>` : (!review || total > list.length) ? `<button type="button" class="kbmore dbmore" onclick="${expand}('${w}',${L},true)">+${(total - list.length).toLocaleString('id-ID')}</button>` : '') : '<span class="kbmore">Tidak ada</span>'}</div></div>`);
  }
  return `<div class="dbdet" onclick="event.stopPropagation()"><div class="dbdt">${ak ? 'Solve dari akhiran' : 'Kata yang spawn awalan'} ${review ? `<b>${w}</b>` : `<button type="button" class="dbwd" onclick="discOpen('${w}')" title="Cari di pencarian"><span>${w}</span><span class="ms">search</span></button>${bladdBtn(w, 'dbadd')}`}</div>${changeLabel ? '<div class="status">' + esc(changeLabel) + '</div>' : ''}${secs.length ? `<div class="dbdg" style="--n:${Math.min(secs.length, 7)}">${secs.join('')}</div>` : '<div class="dbdc"><span class="kbmore">Kata terlalu pendek untuk panjang terpilih</span></div>'}</div>`;
}
function dbPlaceDet() {      // kotak solve ditaruh setelah kata terakhir di baris yang sama, supaya kata di sebelahnya tidak ikut turun
  const d = document.querySelector('#dbList .dbdet'), r = document.querySelector('#dbList .dbrow.open'); if (!d || !r) return;
  d.remove(); let last = r, n = r.nextElementSibling;
  while (n && n.classList.contains('dbrow') && Math.abs(n.offsetTop - r.offsetTop) < 4) { last = n; n = n.nextElementSibling; }
  last.after(d);
}
const DBEXP = new Set();
function dbExp(w, L, on) { const k = w + '|' + L; on ? DBEXP.add(k) : DBEXP.delete(k); keepAnchor(() => document.querySelector(`#dbList .dbrow[onclick="dbToggle(event,'${w}')"]`), () => dbRender()); }
function dbFitDet() {      // tiap solve maksimal dua baris; sisanya diringkas jadi "+N lagi"
  dbPlaceDet();
  document.querySelectorAll('#dbList .dbdg').forEach(g => {      // baris terakhir yang tidak penuh: kotak terakhir melebar mengisi sisa kolom (tanpa kotak kosong dan garis kanan)
    const ds = [...g.children].filter(e => e.classList.contains('dbds')); ds.forEach(e => { e.style.gridColumn = ''; e.style.borderRight = ''; });
    const cols = getComputedStyle(g).gridTemplateColumns.split(' ').filter(Boolean).length, rem = cols ? ds.length % cols : 0;
    if (rem && ds.length) { const l = ds[ds.length - 1]; l.style.gridColumn = `span ${cols - rem + 1}`; l.style.borderRight = 'none'; }
  });
  document.querySelectorAll('#dbList .dbdc[data-total]').forEach(c => {
    const chips = [...c.querySelectorAll('.dw')], more = c.querySelector('.dbmore'), total = +c.dataset.total; let k = chips.length;
    const apply = () => { chips.forEach((x, i) => x.style.display = i < k ? '' : 'none'); if (more) { more.style.display = total > k ? '' : 'none'; more.textContent = `+${(total - k).toLocaleString('id-ID')}`; } };
    const rows = () => { const cs = [...chips.slice(0, k), ...(more && total > k ? [more] : [])].map(e => e.offsetTop + e.offsetHeight / 2).sort((x, y) => x - y); let n = 0, last = -1e9; cs.forEach(c => { if (c - last > 10) n++; last = c; }); return n; };
    apply(); while (k > 0 && rows() > 2) { k--; apply(); }
  });
}
function dbRowHtml(w) { return dbRowHtml0(w) + (DB.open === w && DB.editing !== w ? dbDetailHtml(w) : ''); }
function dbRowHtml0(w) {
  const isNew = DB.custom && DB.recent.has(w), editing = DB.editing === w;
  return `<div class="dbrow${isNew ? ' new' : ''}${DB.open === w ? ' open' : ''}" onclick="dbToggle(event,'${w}')">
      <input type="checkbox" aria-label="Pilih ${w}" ${DB.sel.has(w) ? 'checked' : ''} onchange="dbTick('${w}', this.checked)">
      ${editing ? `<input class="dbedit" id="dbEditIn" value="${w}" onkeydown="if(event.key==='Enter')dbEditCommit('${w}',this.value);else if(event.key==='Escape'){DB.editing=null;dbRender()}">`
                : `<span class="dbw" ${ENTRY_CHANGES['word:' + w]?.ts ? 'title="' + esc(entryDateLabel('word', w)) + '"' : ''}>${dbHl(w, DB.Q)}</span>`}
      <button class="sm" aria-label="Opsi" onclick="dbRowMenu(event,'${w}')"><span class="ms">more_vert</span></button>
    </div>`;
}
function dbMoreLabel() {
  return '+' + (DB.vis.length - DB.shown).toLocaleString('id-ID') + ' tampilkan';
}
function dbMoreMarkup() {
  return DB.shown < DB.vis.length
    ? `<button type="button" class="more db-list-more" onclick="dbShowMore(this)">${dbMoreLabel()}</button>` : '';
}
function dbShowMore(button) {
  const list = $('dbList'), scroll = list.scrollTop;
  const next = DB.vis.slice(DB.shown, DB.shown + DB_CHUNK);
  if (!next.length) return;
  DB.shown += next.length;
  const added = document.createElement('template');
  added.innerHTML = next.map(dbRowHtml).join('');
  const words = [...added.content.querySelectorAll('.dbw')];
  const focus = added.content.querySelector('input[type=checkbox]');
  button.before(added.content);
  if (DB.shown < DB.vis.length) button.textContent = dbMoreLabel();
  else button.remove();
  dbFitWords(words); dbFitDet(); dbSelInfo();
  list.scrollTop = scroll;
  focus?.focus({preventScroll:true});
}
(function () { let tm; const go = () => { clearTimeout(tm); tm = setTimeout(() => { if (document.body.classList.contains('v-db')) { dbFitWords(); dbFitDet(); } }, 80); }; addEventListener('resize', go); if (window.ResizeObserver && $('dbList')) new ResizeObserver(go).observe($('dbList')); })();
function dbSelInfo() {
  sideGuard();
  const shown = DB.vis.slice(0, DB.shown);
  const n = shown.filter(w => DB.sel.has(w)).length;
  $('dbAll').checked = shown.length > 0 && n === shown.length; $('dbAll').indeterminate = n > 0 && n < shown.length;
  $('dbSelN').textContent = n ? `(${n})` : '';
  { const b = $('dbDelSel'); b.disabled = !n; b.innerHTML = `<span class="ms">delete</span> Hapus${n ? ` (${n})` : ''}`; }
}
function dbTick(w, on) { on ? DB.sel.add(w) : DB.sel.delete(w); dbSelInfo(); }
function dbSelAll(on) { DB.vis.slice(0, DB.shown).forEach(w => on ? DB.sel.add(w) : DB.sel.delete(w)); dbRender(); }
// ---- operasi: kirim ke bridge, simpan kebalikannya untuk Urungkan ----
function dbSend(ops, tsMap) {
  if (!CLOUD && (!ws || ws.readyState !== 1)) { toast('Bridge belum jalan'); return false; }
  entryRecord('word', ops.flatMap(o => [...o.remove.map(w => [w, 'removed']), ...o.add.map(w => [w, 'added'])]), tsMap);
  if (CLOUD) { ops.forEach(o => { if (o.remove.length || o.add.length) (o.tab === 'custom' ? cloudEditCustom : cloudEditBase)(o.remove, o.add); }); return true; }
  ops.forEach(o => { if (o.remove.length || o.add.length) ws.send(JSON.stringify({ type: o.tab === 'custom' ? 'edit_custom' : 'edit_base', remove: o.remove, add: o.add })); });
  return true;
}
function dbRun(ops, label, tsMap) {
  ops = ops.filter(o => o.remove.length || o.add.length); if (!ops.length) return;
  scanPill('work', 'Memproses…', CLOUD ? 15000 : 4000);                       // pil tampil dulu, pekerjaan berat menyusul
  setTimeout(() => { try { dbRunNow(ops, label, tsMap); } catch (e) { scanPill(null); throw e; } if (CLOUD) scanPill(null); }, 40);
}
function dbRunNow(ops, label, tsMap) {
  if (!dbSend(ops, tsMap)) { scanPill(null); return; }
  DBUNDO.push(ops.map(o => ({ tab: o.tab, remove: o.add, add: o.remove })).reverse()); if (DBUNDO.length > 30) DBUNDO.shift();
  toast(label);
}
function undoDb() {
  const ops = DBUNDO.pop(); if (!ops) { toast('Tidak ada yang diurungkan'); return; }
  if (dbSend(ops)) toast('Dibatalkan');
}
const dbTokens = s => [...new Set(s.toLowerCase().split(/[\s,;]+/).map(clean).filter(w => w.length > 1))];

function dbDel(words) {
  if (!words.length) return;
  const ops = DB.tab === 'all' ? [{ tab: 'custom', remove: words.filter(w => CUSTOM.includes(w)), add: [] }, { tab: 'base', remove: words.filter(w => BASE.includes(w)), add: [] }].filter(o => o.remove.length) : [{ tab: DB.tab, remove: words, add: [] }];
  dbRun(ops, `${words.length} kata dihapus`); words.forEach(w => DB.sel.delete(w));
}
async function dbDelSelected() {
  const ws_ = DB.vis.slice(0, DB.shown).filter(word => DB.sel.has(word)); if (!ws_.length) return;
  if (!await window.whConfirm(`Hapus ${ws_.length} kata dari ${DB.tab === 'custom' ? 'kata tambahan' : DB.tab === 'all' ? 'kata tambahan dan kamus dasar' : 'kamus dasar'}?`)) return;
  dbDel(ws_);
}
function dbRowMenu(ev, w) { showMenu(ev, [{ t: '<span class="ms">edit</span> Edit', fn: `dbEdit('${w}')` }, { t: '<span class="ms">delete</span> Hapus', fn: `dbDel(['${w}'])` }], { key: 'dbrow:' + w, divided: true }); }
function dbEdit(w) { DB.editing = w; dbRender(); }
function dbEditCommit(old, val) {
  const nw = clean(val.toLowerCase()); DB.editing = null;
  if (nw.length < 2 || nw === old) { dbRender(); return; }
  if (dbWords(DB.tab).includes(nw)) { toast(`“${nw}” sudah ada`); dbRender(); return; }
  const tabs = DB.tab === 'all' ? ['custom', 'base'].filter(t => dbWords(t).includes(old)) : [DB.tab];
  if (tabs.includes('custom')) DB.recent.add(nw);
  dbRun(tabs.map(t => ({ tab: t, remove: [old], add: [nw] })), `“${old}” → “${nw}”`);
}
function dbDlMenu(ev) { showMenu(ev, [{ t: '<span class="ms">description</span> Teks (.txt)', fn: "dbDownload('txt')" }, { t: '<span class="ms">table_chart</span> CSV (.csv)', fn: "dbDownload('csv')" }, { t: '<span class="ms">data_object</span> JSON (.json)', fn: "dbDownload('json')" }], { left: true, gap: 6 }); }
function dbDownload(fmt = 'txt') {
  const list = dbWords(DB.tab), json = fmt === 'json', csv = fmt === 'csv', blob = new Blob([json ? JSON.stringify(list) : csv ? 'kata\n' + list.join('\n') + '\n' : list.join('\n') + '\n'], { type: json ? 'application/json' : csv ? 'text/csv' : 'text/plain' }), a = document.createElement('a');
  a.href = URL.createObjectURL(blob); a.download = (DB.tab === 'custom' ? 'kata-tambahan' : DB.tab === 'all' ? 'semua-kata' : 'kamus-dasar') + (json ? '.json' : csv ? '.csv' : '.txt'); a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000); toast(`${list.length.toLocaleString('id-ID')} kata diunduh`);
}

function modeMenu(ev) {
  const cur = mode, it = (m, t) => ({ t: `<span class="ms">${cur === m ? 'check' : ''}</span> ${t}`, fn: `setMode('${m}')` });
  showMenu(ev, [it('start', 'Awalan'), it('end', 'Akhiran'), it('both', 'Awalan + Akhiran')]);
}
function setMode(m) {
  mode = m;
  const gl = $('modeGlyph'); if (gl) gl.textContent = { start: 'A···', end: '···Z', both: 'A···Z' }[m];
  const ms = $('modeSel'); if (ms) ms.classList.toggle('alt', m !== 'start');
  $('a').style.display = m === 'end' ? 'none' : '';
  $('b').style.display = m === 'start' ? 'none' : '';
  $('a').placeholder = 'Awalan...';
  search();
}

var SRCH_TMR = 0;
function searchInput() {      // pengetikan manual ditunda tipis supaya huruf yang diketik langsung tampil tanpa macet; scan OCR tetap langsung lewat search()
  clearTimeout(SRCH_TMR); SRCH_TMR = 0;
  const a = clean($('a').value), b = clean($('b').value);
  const wantA = mode !== 'end' && a, wantB = mode !== 'start' && b;
  if (!wantA && !wantB) { search(); return; }
  const isOne = (wantA && !wantB || wantB && !wantA) && (wantA || wantB).length === 1;
  SRCH_TMR = setTimeout(() => { SRCH_TMR = 0; search(); }, isOne ? 90 : 28);
}
let suffixSearchSource = null, suffixSearchIndex;
function searchSuffixWords(suffix) {
  if (suffixSearchSource !== WORDS) {
    suffixSearchSource = WORDS;
    suffixSearchIndex = new Map();
    for (const word of WORDS) {
      for (const key of [word.slice(-1), word.length > 1 ? word.slice(-2) : '']) {
        if (!key) continue;
        const bucket = suffixSearchIndex.get(key);
        if (bucket) bucket.push(word);
        else suffixSearchIndex.set(key, [word]);
      }
    }
  }
  return (suffixSearchIndex.get(suffix.slice(-2)) || []).filter(word =>
    word.length > suffix.length && word.endsWith(suffix) && !used.has(word));
}
var scanRankTimer = 0;
function search(fromScan = false, finishScan = false) {
  clearTimeout(scanRankTimer);
  if (SRCH_TMR) { clearTimeout(SRCH_TMR); SRCH_TMR = 0; }
  const a = clean($('a').value), b = clean($('b').value);
  const wantA = mode !== 'end' && a, wantB = mode !== 'start' && b;
  if (!wantA && !wantB) { cancelCandidateSources(); CURA = ''; CUR_END = ''; $('out').className = 'empty'; $('out').textContent = 'Ketik atau scan untuk mencari.'; return; }
  const q = mode + '|' + a + '|' + b; if (q !== LASTQ) { LASTQ = q; CAP = 40; const isOne = (!wantA || !wantB) && (wantA || wantB).length === 1; RBUD = isOne ? 90 : 140; RSTEP = isOne ? 100 : 300; }      // awalan satu huruf: tiap tahap 80 kata; awalan normal: tampilkan batch pertama secepat mungkin
  let res;
  if (wantA) {      // binary search di daftar kata terurut: <0,1 ms daripada memindai 800 ribu kata
    res = [];
    for (let i = bsearchStart(a); i < WORDS.length && WORDS[i].startsWith(a); i++) {
      const w = WORDS[i];
      if (w !== a && !used.has(w) && (!wantB || w !== b && w.endsWith(b))) res.push(w);
    }
  } else {
    res = searchSuffixWords(b);
  }
  render(res, wantA ? a : '', wantB ? b : '', fromScan === true, false);
}

// layout adaptif info di samping kata: sejajar di kanan kata kalau muat, kalau tidak turun ke bawah dengan garis pemisah
function fitTails(fresh, outEl = $('out')) {      // semua pembacaan ukuran dikumpulkan per tahap (bukan selang-seling dengan penulisan kelas), supaya browser hanya menghitung layout sekali
  if (!outEl || !outEl.offsetWidth) return;
  const ts = [...outEl.querySelectorAll('.w .tails')]; if (!ts.length) return;
  const dpT = [...outEl.querySelectorAll('.w .tails.dp .tin')];      // Trap Untukku & Combo: banyaknya pil mengikuti lebar kotak (layar lebar = lebih banyak pil)
  if (!fresh) {
    for (let i = 0; i < ts.length; i++) {
      const t = ts[i];
      if (!t.classList.contains('btm')) t.classList.remove('wr');
      const n = t.querySelector('.tin'); if (n) { n.classList.remove('tt', 't2', 'ov'); for (const chip of n.children) chip.style.display = ''; }
    }
    for (let i = 0; i < dpT.length; i++) {
      const n = dpT[i], kids = n.children, kn = kids.length;
      for (let j = 0; j < kn; j++) kids[j].style.display = '';
      const last = kn ? kids[kn - 1] : null;
      if (last && last.classList.contains('more')) last.textContent = '+' + (+n.dataset.all || 0);
    }
  }
  if (dpT.length) {
    const g0 = parseFloat(getComputedStyle(dpT[0]).columnGap) || 4;      // baca columnGap sekali saja (sama untuk semua baris .tin)
    const info = new Array(dpT.length);
    for (let idx = 0; idx < dpT.length; idx++) {
      const n = dpT[idx], kids = n.children, kn = kids.length;
      const last = kn ? kids[kn - 1] : null;
      const mo = last && last.classList.contains('more') ? last : null;
      const pn = mo ? kn - 1 : kn;
      const pw = new Array(pn);
      for (let i = 0; i < pn; i++) pw[i] = kids[i].getBoundingClientRect().width;
      info[idx] = { kids, pn, mo, W: n.clientWidth, pw, mw: mo ? mo.getBoundingClientRect().width : 0, tot: +n.dataset.all || 0, k: pn };
    }
    for (let idx = 0; idx < info.length; idx++) {
      const o = info[idx], pw = o.pw, W = o.W, tot = o.tot, mw = o.mw;
      let k = o.pn, sum = 0;
      for (let i = 0; i < k; i++) sum += pw[i];
      while (k > 0) {
        const need = sum + g0 * (k - 1) + (k < tot ? g0 + mw : 0);
        if (need <= W) break;
        k--; sum -= pw[k];
      }
      o.showMore = k < tot && mw <= W;
      if (!k && pw[0] <= W && (!o.showMore || o.mo?.tagName !== 'BUTTON')) { k = 1; o.showMore = false; }
      o.k = k;
    }
    for (let idx = 0; idx < info.length; idx++) {
      const o = info[idx], kids = o.kids, k = o.k;
      for (let i = 0; i < o.pn; i++) {
        const want = i < k ? '' : 'none';
        if (kids[i].style.display !== want) kids[i].style.display = want;
      }
      if (o.mo) {
        if (o.showMore) {
          if (o.mo.style.display !== '') o.mo.style.display = '';
          const txt = '+' + (o.tot - k);
          if (o.mo.textContent !== txt) o.mo.textContent = txt;
        } else if (o.mo.style.display !== 'none') {
          o.mo.style.display = 'none';
        }
      }
    }
  }
  const nonBtm = [];
  for (let i = 0; i < ts.length; i++) if (!ts[i].classList.contains('btm')) nonBtm.push(ts[i]);
  if (nonBtm.length) {
    const wr = nonBtm.map(t => { const w = t.previousElementSibling; return !!w && t.offsetTop > w.offsetTop + 2; });
    nonBtm.forEach((t, i) => t.classList.toggle('wr', wr[i]));
  }
  const cur = [];
  for (let i = 0; i < ts.length; i++) {
    const t = ts[i];
    if (t.classList.contains('wr') && !t.classList.contains('dp') && !t.classList.contains('cb')) {
      const n = t.querySelector('.tin'); if (n) cur.push(n);
    }
  }
  if (cur.length) {
    const cg = parseFloat(getComputedStyle(cur[0]).columnGap) || 4;
    const fit = cur.map(n => {
      let width = 0;
      return [...n.children].findIndex((chip, index) => (width += chip.getBoundingClientRect().width + (index ? cg : 0)) > n.clientWidth);
    });
    cur.forEach((n, i) => [...n.children].forEach((chip, index) => {
      chip.style.display = fit[i] >= 0 && index >= fit[i] ? 'none' : '';
    }));
  }
}
(function () { let tm, lw = 0; const go = () => { clearTimeout(tm); tm = setTimeout(() => { fitTails(false); }, 60); }; addEventListener('resize', go); if (window.ResizeObserver) new ResizeObserver(es => { const w = Math.round((es[0] && es[0].contentRect && es[0].contentRect.width) || 0); if (w && w !== lw) { lw = w; go(); } }).observe($('out')); })();
let CAP = 60, LASTQ = '', AOS = null, RBUD = 1500, RSTEP = 1500, CMPF = false, BTOT = {};      // RBUD = berapa kata yang dihitung dulu kalau hasilnya sangat banyak (mis. awalan satu huruf); NRSHOW = daftar Percuma/Dihindari ditampilkan     // AOS = awalan hasil scan terakhir (untuk pencarian online otomatis)
const TSM = new Map();
// ---- peringatan trap balik: jawaban yang bisa dibalas lawan dengan trap sisa solve sedikit ditaruh di bawah daftar tidak direkomendasikan, dua kelompok:
//      Trap Barusan = awalan yang sedang kamu jawab (esmus -> esmussar -> sardodesmus -> esmus), Trap Lain = trap adaptif lain (sisa 3 atau kurang) yang bisa muncul lewat balasan lawan, tidak langsung.
//      Makin sedikit sisa solve trapnya, makin gelap barisnya; semuanya diberi border merah. ----
let BNCP = Math.min(100, Math.max(0, +lsGet('wh_bncp_v1', 75) || 0));      // setelah ronde BNCR, dua huruf hanya dipantau kalau peluang spawn dua huruf (dari Peluang spawn) setidaknya sebesar ini (persen)
const bncPSig = v => v <= 0 ? 0 : v <= 25 ? 1 : v <= 50 ? 2 : v <= 75 ? 3 : 4;      // 0-4 batang sinyal, sama seperti sinyal di tempat lain
const bncSigCol = n => n <= 0 ? '#8b92a5' : SIG4[Math.min(n, 4) - 1];      // warna sinyal sama dengan sinyal peluang lain: merah (1 batang) sampai hijau (4 batang)
function bncSigHtml(v) { const n = bncPSig(v), c = bncSigCol(n); return `<svg viewBox="0 0 19 9" width="80" height="38" aria-hidden="true" style="color:${c}">${[0, 5.25, 10.5, 15.75].map((x, i) => `<rect x="${x}" y="0.5" width="3.25" height="8" rx="1" fill="currentColor"${n > i ? '' : ' opacity="0.22"'}/>`).join('')}</svg><em style="color:${c}">${v}%</em>`; }      // bentuk sinyal sama dengan sigSvg (empat batang sama tinggi), hanya diperbesar
function bncProbLive(v) { BNCP = Math.min(100, Math.max(0, Math.round(+v) || 0)); const s = document.getElementById('bncpS'); if (s) s.innerHTML = bncSigHtml(BNCP); lsSet('wh_bncp_v1', BNCP); }
const bncSigVal = (e, el) => { const r = el.getBoundingClientRect(), w = r.width || 1, f = Math.min(1, Math.max(0, (e.clientX - r.left) / w)); return Math.round(f * 4) * 25; };
function bncSigDown(e) { const el = e.currentTarget; try { el.setPointerCapture(e.pointerId); } catch (x) { } el.dataset.d = '1'; bncProbLive(bncSigVal(e, el)); }
function bncSigMove(e) { const el = e.currentTarget; if (el.dataset.d === '1') bncProbLive(bncSigVal(e, el)); }
function bncSigUp(e) { const el = e.currentTarget; if (el.dataset.d !== '1') return; el.dataset.d = ''; bncProb(bncSigVal(e, el)); }
function bncProb(v) { BNCP = Math.min(100, Math.max(0, Math.round(+v) || 0)); lsSet('wh_bncp_v1', BNCP); renderAds(); search(); }
let BNCR = Math.max(0, +lsGet('wh_bncr_v1', 20) || 0);      // setelah ronde ke-berapa trap dua huruf tidak lagi dipantau (0 = selalu), kecuali tiga huruf ke atas hampir tidak bisa spawn
let BNCB = lsGet('wh_bncb_v1', true) !== false;      // border peringatan menyala; mati = hanya ikon balik dan angkanya
function bncBorder() { BNCB = !BNCB; lsSet('wh_bncb_v1', BNCB); renderAds(); search(); }
function bncRound(v) { BNCR = Math.max(0, Math.round(+v || 0)); lsSet('wh_bncr_v1', BNCR); renderAds(); search(); }
function bncShortOff() {
  if (!BNCR || used.size < BNCR) return false;
  const O = ODDS[oddsKey()] || {}, M = MAXLEN[GM]; let two = 0, all = 0; for (let L = 2; L <= M; L++) { const p = +O[L] || 0; all += p; if (L === 2) two = p; }
  return all > 0 && two / all * 100 < BNCP;      // peluang spawn dua huruf di bawah batas: dua huruf diabaikan
}
let BNC = !!lsGet('wh_bnc_v1', false);
let BNCS = Math.min(3, Math.max(1, Math.round(+lsGet('wh_bncs_v1', 3)) || 3));      // ikon balik baru muncul untuk trap dengan sisa solve sebanyak ini atau kurang (1 sampai 3)
function bncStart(v) { BNCS = Math.min(3, Math.max(1, Math.round(+v) || 3)); lsSet('wh_bncs_v1', BNCS); renderAds(); search(); }
let BNCTR = [];      // trap yang dipantau untuk pencarian sekarang
const BNCST = new Map();
let BNCM = lsGet('wh_bncm_v1', 'move') === 'mark' ? 'mark' : 'move';      // move = pindahkan ke kelompok Trap Barusan/Trap Lain di bawah, mark = tetap di kategori semula, hanya diberi border
function bncMode(v) { BNCM = v === 'mark' ? 'mark' : 'move'; lsSet('wh_bncm_v1', BNCM); renderAds(); search(); }
function bncToggle() { BNC = !BNC; lsSet('wh_bnc_v1', BNC); renderAds(); search(); }
const bncCls = bn => bn.now ? ' bncw bncn' : !BNCB ? ' bncq' : ' bncw';      // merah-hijau (trap barusan) tidak ikut saklar Border dan batas Ikon Muncul Di Sisa: selalu sisa 3 ke bawah      // Trap Barusan: border gradien merah-hijau tipis (bisa jadi bagus kalau kamu yang menjebak, mati kalau kamu yang kena); Trap Lain: merah bertingkat menurut sisa solve
const bncOpac = bn => {      // lebar cincin peringatan (--bw) dan cahaya menurut sisa solve: mulai sisa 3 (cincin 1px + border normal = 2px), makin sedikit makin tebal; opacity dan border normal kotak tidak disentuh
  if (!BNCB && !bn.now) return '--bw:0px';
  const rem = Math.max(bn.rem, 0), lv = rem >= 4 ? 0 : rem === 3 ? 1 : rem === 2 ? 2 : rem === 1 ? 3 : 4;
  return `--bw:${[0, 1, 2, 2, 3][lv]}px${lv === 3 ? ';filter:drop-shadow(0 0 5px rgba(255,23,68,.35))' : lv === 4 ? ';filter:drop-shadow(0 0 10px rgba(255,23,68,.55))' : ''}`;
};
const bncIc = bn => `<i class="bnci${bn.now ? ' n' : ''}"><span class="ms">repeat</span>${Math.max(bn.rem, 0)}</i>`;      // ikon balik + sisa solve trapnya
function bncStarts(t) {      // balasan lawan (berakhiran t) dikelompokkan menurut awalannya: awet sepanjang match (tidak dihitung ulang tiap kata terpakai bertambah)
  const key = t + '|' + WORDS.length; let st = BNCST.get(key); if (st) return st;
  st = Array.from({ length: 8 }, () => new Map());
  const tl = t.length, cLast = t.charCodeAt(tl - 1), cPrev = tl > 1 ? t.charCodeAt(tl - 2) : -1;
  for (let i = 0; i < WORDS.length; i++) {
    const x = WORDS[i], nx = x.length;
    if (nx <= tl || x.charCodeAt(nx - 1) !== cLast || (cPrev >= 0 && x.charCodeAt(nx - 2) !== cPrev) || !x.endsWith(t)) continue;
    for (let L = 1; L <= 7 && L < nx; L++) { const m = st[L], p = x.slice(0, L), arr = m.get(p); if (!arr) m.set(p, [x]); else if (arr.length < 4) arr.push(x); }
  }
  if (BNCST.size > 120) BNCST.clear(); BNCST.set(key, st); return st;
}
let BNC_IDX = { k: '', byU: null, tset: null, e1: null, e2: null, has1: false, maxL: 0 };
function bncTraps(a, b, adl) {
  if (!BNC || !a || b) return [];
  const out = [], seen = new Set(), sOff = bncShortOff();
  const add = (t, now) => {
    if (seen.has(t) || (sOff && t.length < 3)) return;
    seen.add(t);
    out.push({ t, now, rem: Math.max(solvesLeft(t), 0) });
  };
  { const r = Math.max(solvesLeft(a), 0); if (r >= 1 && r <= 3 && endOk(a, endCount(a), r)) add(a, true); }
  (adl || adList(false)).forEach(t => { if (t !== a && Math.max(solvesLeft(t), 0) <= BNCS) add(t, false); });
  if (!out.length) return out;
  out.sort((p, q) => (q.now ? 1 : 0) - (p.now ? 1 : 0) || p.rem - q.rem);      // prioritas: Trap Barusan dulu, lalu sisa solve tersedikit
  const k = WORDS.length + '|' + out.map(x => x.t).join(',');
  if (BNC_IDX.k !== k) {
    const tset = new Set(), e1 = new Uint8Array(26), e2 = new Uint8Array(676);
    let has1 = false, maxL = 0;
    for (let i = 0; i < out.length; i++) {
      const s = out[i].t, l = s.length;
      tset.add(s); if (l > maxL) maxL = l;
      const c2 = s.charCodeAt(l - 1) - 97;
      if (c2 < 0 || c2 >= 26) continue;
      if (l === 1) { has1 = true; e1[c2] = 1; }
      else { const c1 = s.charCodeAt(l - 2) - 97; if (c1 >= 0 && c1 < 26) e2[c1 * 26 + c2] |= (1 << l); }
    }
    BNC_IDX = { k, byU: new Map(), tset, e1, e2, has1, maxL };
  }
  return out;
}
function bncForTail(u) {      // cari balasan lawan berawalan u yang berakhir salah satu trap BNCTR via binary search (di-cache per u)
  const byU = BNC_IDX.byU;
  if (byU.has(u)) return byU.get(u);
  const ul = u.length, tset = BNC_IDX.tset, e1 = BNC_IDX.e1, e2 = BNC_IDX.e2, has1 = BNC_IDX.has1, maxL = BNC_IDX.maxL;
  const lo = bsearchStart(u);
  const hi = bsearchStart(u.slice(0, -1) + String.fromCharCode(u.charCodeAt(ul - 1) + 1));
  let map = null;
  for (let i = lo; i < hi; i++) {
    const x = WORDS[i], nx = x.length;
    if (nx <= ul) continue;
    const c2 = x.charCodeAt(nx - 1) - 97;
    if (c2 < 0 || c2 >= 26) continue;
    if (has1 && e1[c2] && nx > 1) {
      const s1 = x.slice(nx - 1);
      if (tset.has(s1)) { if (!map) map = Object.create(null); const a = map[s1]; if (!a) map[s1] = [x]; else if (a.length < 4) a.push(x); }
    }
    if (nx < 2) continue;
    const c1 = x.charCodeAt(nx - 2) - 97;
    if (c1 < 0 || c1 >= 26) continue;
    const mask = e2[c1 * 26 + c2];
    if (!mask) continue;
    const mx = nx - 1 < maxL ? nx - 1 : maxL;
    for (let L = 2; L <= mx; L++) {
      if (!(mask & (1 << L))) continue;
      const T = x.slice(nx - L);
      if (!tset.has(T)) continue;
      if (!map) map = Object.create(null);
      const a = map[T];
      if (!a) map[T] = [x];
      else if (a.length < 4) a.push(x);
    }
  }
  byU.set(u, map);
  return map;
}
function bncOf(w, ts) {      // mengikuti Trap Untukku (dpList): Trap Barusan (ikon ∞) atau Trap Lain jika bisa spawn putih (habis, pri 6-7), Adaptif sisa 1 (pri 5), atau merah (sisa 1, pri 4)
  if (!ts) return null;
  const tr = dpList(ts);
  let hit = null;
  for (let i = 0; i < tr.length; i++) {
    const x = tr[i];
    if (x.pri < 4) continue;
    if (x.bo) return { t: x.u, now: true, rem: x.rem, pri: x.pri };
    if (!hit || x.pri > hit.pri || x.rem < hit.rem) hit = { t: x.u, now: false, rem: x.rem, pri: x.pri };
  }
  return hit;
}
const bncTip = bn => `Lawan bisa membalas dengan ${bn.reply}, trap ${bn.t} (sisa ${bn.rem} solve) kembali padamu`;
// ---- Mode Compact: batasi jumlah kata yang tampil di tiap grup dan blok Adaptif di kolom kanan; sisanya lewat tombol Lihat ----
const CMP = Object.assign({ on: false, def: 5, lim: {}, pdef: 0, tr: {} }, lsGet('wh_cmp_v1', {}) || {});
if (!CMP.tr || typeof CMP.tr !== 'object') CMP.tr = {};
let CMPHID = {};
const cmpTrapLim = t => { if (!CMP.on) return 0; const v = CMP.tr[t]; return Math.max(0, Math.round(+(v === undefined || v === '' ? CMP.pdef : v) || 0)); };      // jatah tampil satu trap (akhiran) di dalam grupnya; 0 = semua
function cmpPdef(v) { CMP.pdef = Math.max(0, Math.round(+v || 0)); cmpSave(); renderAds(); search(); }
const CMPX = new Set();      // blok yang sedang dibuka penuh (tidak disimpan)
const cmpSave = () => lsSet('wh_cmp_v1', CMP);
const cmpTok = gi => gi >= 0 ? 'g' + gi : 'a' + gi;
function cmpLimOf(gi) { if (!CMP.on && !CMPF) return 0; const v = CMP.lim[cmpTok(gi)]; return Math.max(0, Math.round(+(v === undefined || v === '' ? CMP.def : v) || 0)); }      // 0 = semua
function cmpBtn(gi, n) { const lim = cmpLimOf(gi), tok = cmpTok(gi), tot = Math.max(BTOT[tok] || 0, n); if (!CMPF && CMP.on) { const h = CMPHID[gi] || 0; if (!h) return ''; return `<div class="more" style="cursor:pointer" onclick="cmpMore('${tok}')">${CMPX.has(tok) ? 'Sembunyikan' : `Lihat +${h.toLocaleString('id-ID')}`}</div>`; } if (!lim || tot <= lim) return ''; return `<div class="more" style="cursor:pointer" onclick="cmpMore('${tok}')">${CMPX.has(tok) ? 'Sembunyikan' : `Lihat +${(tot - lim).toLocaleString('id-ID')}`}</div>`; }
function cmpMore(tok) { CMPX.has(tok) ? CMPX.delete(tok) : CMPX.add(tok); search(); }
function cmpToggle() { CMP.on = !CMP.on; cmpSave(); renderAds(); search(); }
function cmpDef(v) { CMP.def = Math.max(0, Math.round(+v || 0)); cmpSave(); renderAds(); search(); }
function cmpLim(t, v) { if (v === '' || v == null) delete CMP.lim[t]; else CMP.lim[t] = Math.max(0, Math.round(+v || 0)); cmpSave(); search(); }
function setStrB(v) { STRB = Math.max(0, Math.round(+v) || 0); $('cfgStrongBack').value = STRB; lsSet('wh_strongb_v1', STRB); search(); }
const riskyTail = ts => ts.tails.some(x => x.ok && x.p >= 0.05 && x.back >= 0.5);      // ada ekor valid (termasuk 2 huruf di late game, peluang >= 5%) yang gampang dibalas trap -> tidak boleh dianggap Aman
const strongLen = ts => { if (riskyTail(ts)) return 0; let pm = 0; for (const x of ts.tails) if (x.ok && x.p > pm) pm = x.p; const cut = Math.max(0.12, pm * 0.3); let m = 0; for (const x of ts.tails) if (x.ok && x.p >= cut && x.rem <= CFG.maxSolve && Math.round((x.back || 0) * CFG.K) <= STRB && (!m || x.L < m)) m = x.L; return m; };      // panjang ekor terpendek yang kuat: solve-nya sedikit dan tidak ada ekor lain yang gampang dibalas trap; 0 = tidak ada
function stampS() { const d = new Date(), p = n => String(n).padStart(2, '0'); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`; }      // nama file ekspor memuat waktu supaya tidak dianggap duplikat
function blockedRecommendation(word) {
  if (BL.has(word)) return true;
  for (let len = 1; len <= Math.min(MAXLEN[GM], word.length - 1); len++) if (BL.has(word.slice(-len))) return true;
  return false;
}
function scanCandidateOrder(words, trapMap, odds, offensive, budget) {
  const suffixes = new Map(), groups = new Map(), left = [];
  const limit = MAXLEN[GM], bans = banSet();
  const scoreOrder = (a, b) => b.score - a.score || a.index - b.index;
  for (let index = 0; index < words.length; index++) {
    const word = words[index];
    let group, attack = 0, back = 0, weight = 0, hasTwo = false, hasMulti = false;
    for (let len = Math.min(limit, word.length - 1); len >= 1; len--) {
      const chance = +odds[len] || 0;
      if (!chance || (len === 1 && hasTwo)) continue;
      const suffix = word.slice(-len);
      let estimate = suffixes.get(suffix);
      if (estimate === undefined) {
        const match = trapMap.get(suffix);
        if (bans.has(suffix) || BL.has(suffix) || capHit(suffix) || adDead(suffix) ||
            (!match && startCount(suffix) < 2)) {
          estimate = null;
        } else {
          const remaining = solvesLeft(suffix);
          const threat = remaining > CFG.maxSolve ? 0 : Math.min(1, endCount(suffix) / (Math.max(remaining, .5) * Math.max(1, CFG.trap)));
          estimate = {match, attack:match ? 1 : threat, back:DCACHE.get(suffix)?.b ?? .25};
        }
        suffixes.set(suffix, estimate);
      }
      if (!estimate) continue;
      if (len === 2) hasTwo = true;
      if (len >= 2) hasMulti = true;
      const match = estimate.match;
      if (match && (!group || rkOf(match) < rkOf(group))) group = match;
      attack += chance * estimate.attack;
      back += chance * estimate.back;
      weight += chance;
    }
    const score = (weight && (hasMulti || group)) ? (offensive ? (attack - back) / weight : (-back + attack * .2) / weight) : -Infinity;
    const row = {word, score, index};
    if (!group) { left.push(row); continue; }
    let bucket = groups.get(group.gi);
    if (!bucket) groups.set(group.gi, bucket = { rank:rkOf(group), rows:[] });
    bucket.rows.push(row);
  }
  const buckets = [...groups.values()].sort((a, b) => a.rank - b.rank).map(({rows}) => rows.sort(scoreOrder));
  left.sort(scoreOrder);
  const withGroups = buckets.length > 0;
  if (left.length) buckets.splice(withGroups ? 1 : 0, 0, left);
  const order = [], firstRound = buckets.length;
  const cap = Math.max(budget, firstRound);
  for (let depth = 0; order.length < cap; depth++) {
    let added = false;
    for (const bucket of buckets) {
      if (!bucket[depth]) continue;
      order.push(bucket[depth].word);
      added = true;
      if (order.length >= cap) break;
    }
    if (!added) break;
  }
  return { order, firstRound };
}
function render(res, a, b, fromScan = false, quick = false) {
  const out = $('out'); CURA = a; CUR_END = b;
  const sameSources = sourceView && a === sourceView.a && b === sourceView.b;
  if (!res.length) {
    $('count').textContent = '0 cocok';
    if (!sameSources || sourceView.embedded) {
      out.className = 'empty';
      out.textContent = a && b ? 'Tidak ada kata cocok.' : 'Tidak ada kata cocok di kamus.';
    }
    deferCandidateSources(a,b,false);
    return;
  }

  // klasifikasi tiap kata:
  //  trap  = berakhiran akhiran milik grupmu (kanan, per grup)
  //  live  = akhiran yang BELUM ada di grupmu tapi semua solve-nya sudah terpakai -> trap aktif (kanan, paling atas)
  //  safe  = kiri. Dinilai dari SEMUA awalan lawan yang bisa muncul (ekor dengan solve >= 2):
  //          semua aman = "aman", sebagian trap = "campuran" (di bawah yang aman)
  //  nr    = tidak direkomendasikan: tidak ada awalan yang bisa muncul, atau semua awalan yang bisa muncul berbahaya
  //  (ekor yang di kamus 0/1 solve tidak akan muncul di game, jadi tidak dihitung)
  const _p0 = performance.now(); syncCaches();
  const off = CFG.strategy === 'off', ADL = adList(false), SM = getSM(), trap = [], live = [], safe = [], nr = [], bncN = [], bncA = [], bnOn = BNC;
  const BIGN = 400, one = (!a || !b) && (a || b).length === 1 && res.length > 300; let todo = res, cut = 0;
  CMPF = one; if (!one || fromScan) BTOT = {};
  let scanFirstRound = 0;
  if (fromScan) {
    let pool = res;
    if (res.length > 1500) {
      const words = new Set();
      const baseN = 900;
      for (let i = 0; i < baseN; i++) words.add(res[Math.floor(i * res.length / baseN)]);
      const counts = new Map();
      const stride = Math.max(1, Math.floor(res.length / 4500));
      for (let i = 0; i < res.length; i += stride) {
        const word = res[i];
        if (words.has(word)) continue;
        const ms = allMatches(word, SM);
        for (let j = 0; j < ms.length; j++) {
          const gi = ms[j].gi, count = counts.get(gi) || 0;
          if (count >= 12) continue;
          counts.set(gi, count + 1);
          words.add(word);
          break;
        }
      }
      pool = [...words];
    }
    const sample = scanCandidateOrder(pool, SM, effOdds(), off, RBUD);
    todo = sample.order;
    scanFirstRound = sample.firstRound;
    cut = res.length - todo.length;
  } else if (one) {      // awalan satu huruf: Compact otomatis, tiap grup dan blok Adaptif dapat jatah hitungan sendiri supaya semuanya kebagian, plus contoh tersebar merata tanpa memindai 60 ribu kata secara sinkron
    const SM1 = SM, byBlk = new Map(), rest1 = []; BTOT = {};
    for (let i = 0, rn = res.length; i < rn; i++) { const w = res[i], ms1 = allMatches(w, SM1); if (ms1.length) { const bm = ms1.reduce((x, y) => rkOf(y) < rkOf(x) ? y : x); let e = byBlk.get(bm.gi); if (!e) byBlk.set(bm.gi, e = { rk: rkOf(bm), ws: [] }); e.ws.push(w); } else rest1.push(w); }
    const sel = []; let trapTot = 0;
    [...byBlk.entries()].sort((p, q) => p[1].rk - q[1].rk).forEach(([gi, e]) => {
      const tok = cmpTok(gi); BTOT[tok] = e.ws.length; trapTot += e.ws.length;
      const q = CMPX.has(tok) ? Math.min(e.ws.length, CAP) : Math.min(e.ws.length, Math.max(cmpLimOf(gi) * 3, 12)), st = e.ws.length / q;
      for (let k = 0; k < q; k++) sel.push(e.ws[Math.floor(k * st)]);      // tersebar merata di dalam blok
    });
    // ambil contoh tersebar merata lebih dulu sebelum menilai ekor (hindari 60.000 panggilan trapSolves yang bikin macet 2,5 detik)
    const poolN = Math.min(rest1.length, Math.max(RBUD * 3, 240)), pool = [];
    if (poolN === rest1.length) { for (let i = 0; i < poolN; i++) pool.push(rest1[i]); }
    else { const st1 = rest1.length / poolN; for (let k = 0; k < poolN; k++) pool.push(rest1[Math.floor(k * st1)]); }
    const bkc = new Map(), back2 = t => { let v = bkc.get(t); if (v === undefined) { const c = DCACHE.get(t); v = c ? c.b : trapSolves(t).b; bkc.set(t, v); } return v; };
    const O1 = effOdds(), M1 = Math.min(MAXLEN[GM], 5), ban1 = banSet();
    const strongP = w => { const mL = Math.min(M1, w.length - 1); for (let L = 1; L <= mL; L++) { const t = w.slice(-L); if (!((+O1[L] || 0) > 0) || ban1.has(t) || BL.has(t) || adDead(t)) continue; const sl = solvesLeft(t); if (startCount(t) >= 2 && sl >= 0 && sl <= CFG.maxSolve && Math.round(trapSolves(t).b * CFG.K) <= STRB) return L; } return 0; };
    const bucket = new Map();
    for (let i = 0; i < pool.length; i++) { const w = pool[i], sp = strongP(w), k = sp ? sp - 10 : (w.length > 2 ? Math.round(back2(w.slice(-2)) * 10) : 0); let l = bucket.get(k); if (!l) bucket.set(k, l = []); l.push(w); }
    const samp1 = []; [...bucket.keys()].sort((p, q) => p - q).forEach(k => { const l = bucket.get(k); for (let i0 = 0; i0 < l.length; i0++) samp1.push(l[i0]); });
    const sp1 = samp1.slice(0, RBUD), m1 = Math.max(sel.length, sp1.length); todo = []; for (let k = 0; k < m1; k++) { if (k < sel.length) todo.push(sel[k]); if (k < sp1.length) todo.push(sp1[k]); }
    cut = (trapTot - sel.length) + Math.max(rest1.length - RBUD, 0);
  } else if (res.length > BIGN) {      // hasil sangat banyak: hitung sebagian dulu. Kata berakhiran grup trap dan Adaptif diprioritaskan menurut urutan kolom kanan (Adaptif dulu, lalu grup #1, #2, ...); sisanya contoh yang tersebar merata di seluruh daftar. Sisanya lewat tombol muat lagi
    const SM0 = SM, tw = [], rest = [];
    for (let i = 0, rn = res.length; i < rn; i++) { const w = res[i], ms0 = allMatches(w, SM0); if (ms0.length) { let best = Infinity; for (let j = 0; j < ms0.length; j++) { const k = rkOf(ms0[j]); if (k < best) best = k; } tw.push([best, w]); } else rest.push(w); }
    tw.sort((p, q) => p[0] - q[0]);
    const K = Math.max(1, Math.ceil(rest.length / Math.max(RBUD, 300))), samp = [];
    for (let r0 = 0; r0 < K && samp.length < RBUD; r0++) for (let i0 = r0; i0 < rest.length && samp.length < RBUD; i0 += K) samp.push(rest[i0]);
    const twTop = tw.slice(0, RBUD).map(x => x[1]), m2 = Math.max(twTop.length, samp.length); todo = []; for (let k = 0; k < m2; k++) { if (k < twTop.length) todo.push(twTop[k]); if (k < samp.length) todo.push(samp[k]); }
    cut = Math.max(tw.length - RBUD, 0) + Math.max(rest.length - samp.length, 0);
  }
  const risks = [...adZeroSolveRisks()], curOdds = effOdds(), curBans = banSet();
  const tStart = performance.now(), tLim = RBUD > 260 ? 110 : 24; let nDone = 0;
  for (const w of todo) {
    if ((fromScan && nDone >= Math.max(18, Math.min(scanFirstRound, 24)) && performance.now() - tStart > 28) ||
        (!fromScan && todo.length > 64 && nDone >= 48 && performance.now() - tStart > tLim)) { cut += todo.length - nDone; break; }      // anggaran waktu 24 ms pada tampilan pertama supaya pengetikan & scan selalu instan
    nDone++;
    const hasUserTrap = allMatches(w, SM).some(m => !BL.has(m.suf) && !curBans.has(m.suf) && !capHit(m.suf) && !adDead(m.suf, solvesAfter(m.suf, w)) && (+curOdds[m.suf.length] || 0) > 0);
    const risk = hasUserTrap ? '' : risks.find(t => t.length < w.length && w.endsWith(t));
    const blocked = hasUserTrap ? BL.has(w) : blockedRecommendation(w);
    if (fromScan && (blocked || risk)) { nr.push({ w, why: blocked ? 'kata atau akhiran diblacklist' : risk + ' · 0 solve di kamus' }); continue; }
    let ts = TSM.get(w); if (!ts) { ts = tailScan(w); TSM.set(w, ts); }
    if (blocked || risk) { nr.push({ w, ts, why: blocked ? 'kata atau akhiran diblacklist' : risk + ' · 0 solve di kamus' }); continue; }
    const sc = stratScore(ts);
    // akhiran grupmu yang benar-benar BISA muncul: ekor dengan solve >= 2 dan panjangnya punya peluang di ronde ini
    const ms = allMatches(w, SM).filter(m => ts.tails.some(x => x.ok && x.t === m.suf));
    const onlyOneLetter = ts.nValid > 0 && ts.tails.every(x => !x.ok || x.L === 1);
    if (ms.length) {
      const p = ms.reduce((x, y) => (rkOf(y) < rkOf(x) || (rkOf(y) === rkOf(x) && y.si < x.si)) ? y : x);   // grup & urutan paling prioritas
      // pReg = peluang lawan mendapat salah satu awalan trapmu (jumlah peluang semua ekor yang cocok dengan grupmu)
      trap.push({ w, ms, p, rem: solvesAfter(p.suf, w), pReg: ts.pReg, ts, sc, hy: !riskyTail(ts) && (strongLen(ts) > 0 || ts.pBack < 0.25) && (ts.cbScore > 0 || (off && ts.pReg >= 0.5)), bn: bnOn ? bncOf(w, ts) : null });
    } else if (!ts.nValid) nr.push({ w, ts, why: 'tidak ada awalan yang bisa muncul' });
    else if (onlyOneLetter) nr.push({ w, ts, why: 'hanya tersisa awalan 1 huruf' });
    else if (ts.live) live.push({ w, t: ts.live.t, ec: ts.live.ec, p: ts.live.p, bn: bnOn ? bncOf(w, ts) : null });
    // defensif: lawan hampir pasti bisa menjebak balik -> jangan diarahkan
    else if (!off && ts.pBack >= 0.6) { const bw = bnOn ? bncOf(w, ts) : null; if (bw) (bw.now ? bncN : bncA).push({ w, ts, sc, bn: bw }); else nr.push({ w, ts, why: '' }); }
    // ofensif: peluang menjebak kecil (dan tanpa combo) DAN gampang dibalas -> jangan diarahkan
    else if (off && !ts.cbScore && ts.pAny < 0.2 && ts.pBack >= 0.5) { const bw = bnOn ? bncOf(w, ts) : null; if (bw) (bw.now ? bncN : bncA).push({ w, ts, sc, bn: bw }); else nr.push({ w, ts, why: '' }); }
    else { const bw = bnOn ? bncOf(w, ts) : null; if (bw) (bw.now ? bncN : bncA).push({ w, ts, sc, bn: bw }); else safe.push({ w, ts, sc }); }
  }
  const _p1 = performance.now();
  // urutan mengikuti strategi. Di kolom kanan, urutan grup tetap yang utama; di dalam grup, Hybrid paling atas lalu prioritas strategi
  const abc = (x, y) => (x.w < y.w ? -1 : 1);
  trap.sort((x, y) => rkOf(x.p) - rkOf(y.p) || (x.bn ? 1 : 0) - (y.bn ? 1 : 0) || (y.hy ? 1 : 0) - (x.hy ? 1 : 0) || (off ? (y.ts.cbScore - x.ts.cbScore || y.pReg - x.pReg || y.sc - x.sc) : (Math.round(y.sc * 20) - Math.round(x.sc * 20) || Math.round((x.ts.pSev || 0) * 20) - Math.round((y.ts.pSev || 0) * 20) || y.ts.cbScore - x.ts.cbScore || y.pReg - x.pReg)) || y.ms.length - x.ms.length || x.p.si - y.p.si || abc(x, y));
  { const lcN = {}, lcSeen = new Set(); trap.forEach(x => { if (x.p.last) lcN[x.p.suf] = (lcN[x.p.suf] || 0) + 1; });      // kesempatan terakhir: hanya SATU kata (yang terbaik menurut urutan) per trap yang ditampilkan, sisanya disembunyikan
    const keep = trap.filter(x => { if (!x.p.last) return true; if (lcSeen.has(x.p.suf)) return false; lcSeen.add(x.p.suf); x.lcHid = lcN[x.p.suf] - 1; return true; });
    trap.length = 0; keep.forEach(x => trap.push(x)); }
  live.sort((x, y) => (x.bn ? 1 : 0) - (y.bn ? 1 : 0) || y.p - x.p || y.ec - x.ec || abc(x, y));
  [bncN, bncA].forEach(l => l.sort((x, y) => x.bn.pri - y.bn.pri || y.bn.rem - x.bn.rem || y.sc - x.sc || abc(x, y)));      // yang solvenya masih banyak (terang) dulu, yang habis (gelap) paling bawah
  const sLen = ts => strongLen(ts);      // ekor kuat (solve sedikit, balasan lawan sedikit) = langsung kategori teratas, dan paling atas di dalamnya (2 huruf dulu)
  nr.sort((x, y) => (x.w < y.w ? -1 : 1));

  const _p2 = performance.now();
  const pre = (w, cut) => a && cut >= a.length ? `<b>${a}</b>${w.slice(a.length, cut)}` : w.slice(0, Math.max(cut, 0));

  // ---- kiri ----
  // kiri: Hybrid (aman + combo/menjebak) selalu paling atas di kedua strategi; di bawahnya mengikuti prioritas Defensif atau Ofensif
  const defOk = ts => !riskyTail(ts) && (sLen(ts) > 0 || ts.pBack < 0.25);
  const offOk = ts => ts.cbScore > 0 || (off && ts.pNew >= 0.3);
  const catOf = ts => (defOk(ts) && offOk(ts)) ? 0 : off ? (offOk(ts) ? 1 : (defOk(ts) || ts.pNew - ts.pBack > 0) ? 2 : 3) : (defOk(ts) ? 1 : ts.pBack < 0.5 ? 2 : 3);
  const CATS = off ? [['Hybrid', '#38bdf8', 'hyb'], ['Menyerang', '#3dffb0', 'grn'], ['Menjebak Sedang', '#ffcc44', 'amb'], ['Lemah', '#ff5f7e', 'red']]
                   : [['Hybrid', '#38bdf8', 'hyb'], ['Aman', '#3dffb0', 'grn'], ['Bisa dibalas trap', '#ffcc44', 'amb'], ['Berisiko', '#ff5f7e', 'red']];
  safe.sort((x, y) => {
    const cx = catOf(x.ts), cy = catOf(y.ts); if (cx !== cy) return cx - cy;
    if (cx === 0 || off) return (y.ts.cbScore - x.ts.cbScore) || (Math.round(y.sc * 20) - Math.round(x.sc * 20)) || (Math.round((x.ts.pSev || 0) * 20) - Math.round((y.ts.pSev || 0) * 20)) || (y.ts.pNew - x.ts.pNew) || abc(x, y);
    return (Math.round(y.sc * 20) - Math.round(x.sc * 20)) || (Math.round((x.ts.pSev || 0) * 20) - Math.round((y.ts.pSev || 0) * 20)) || (y.ts.cbScore - x.ts.cbScore) || (y.ts.pNew - x.ts.pNew) || ((sLen(x.ts) || 99) - (sLen(y.ts) || 99)) || abc(x, y);
  });
  const catN = [0, 0, 0, 0]; safe.forEach(x => catN[catOf(x.ts)]++);
  let left = '', lastC = -1;
  safe.slice(0, CAP).forEach(({ w, ts, bn }) => {
    const c = catOf(ts);
    if (c !== lastC) { lastC = c; left += `<div class="gh" style="--gc:${CATS[c][1]}">${CATS[c][0]} <span>(${catN[c].toLocaleString('id-ID')})</span></div>`; }
    const mid = w.slice(a.length, w.length - b.length);
    const wh = (hasAnswerInfo('sum') && sumWord(w, ts, a.length)) || `<b>${w.slice(0, a.length)}</b>${mid}<span class="end">${b ? w.slice(w.length - b.length) : ''}</span>`;
    left += `<div class="w lw dl${c === 3 ? ' mixed' : ''}" onclick="pick('${w}')">${cbWord(wh, ts)}${sideInfo(ts, w)}</div>`;
  });
  if (safe.length > CAP) left += `<div class="more" style="cursor:pointer" onclick="CAP+=300;search()">+${(safe.length - CAP).toLocaleString('id-ID')} · tampilkan</div>`;
  const subCap = CAP <= 40 ? 24 : CAP;
  const avoidCap = fromScan ? 3 : subCap;
  if (nr.length) {
    left += `<div class="gh" style="--gc:#7b8094">${off ? 'Percuma' : 'Dihindari'} <span>(${nr.length.toLocaleString('id-ID')})</span></div>` +
      nr.slice(0, avoidCap).map(x => { const xts = x.ts || TSM.get(x.w) || (x.ts = tailScan(x.w), TSM.set(x.w, x.ts), x.ts); return `<div class="w lw dl" onclick="pick('${x.w}')"${x.why ? ` title="${x.why}"` : ''}>${cbWord(x.w, xts)}${sideInfo(xts, x.w)}</div>`; }).join('') +
      (nr.length > avoidCap ? `<div class="more" style="cursor:pointer" onclick="CAP+=300;search()">+${(nr.length - avoidCap).toLocaleString('id-ID')} · tampilkan</div>` : '');
  }
  const bncRow = ({ w, ts }) => `<div class="w lw dl" onclick="pick('${w}')">${cbWord(`<b>${w.slice(0, a.length)}</b>${w.slice(a.length)}`, ts)}${sideInfo(ts, w)}</div>`;
  [[bncN, 'Trap Barusan'], [bncA, 'Trap Lain']].forEach(([l, ttl]) => { if (l.length) left += `<div class="gh" style="--gc:#ff1744">${ttl} <span>(${l.length.toLocaleString('id-ID')})</span></div>` + l.slice(0, subCap).map(bncRow).join('') + (l.length > subCap ? `<div class="more" style="cursor:pointer" onclick="CAP+=300;search()">+${(l.length - subCap).toLocaleString('id-ID')} · tampilkan</div>` : ''); });
  if (cut) left += `<div class="more" style="cursor:pointer" onclick="RBUD+=RSTEP;search()">+${cut.toLocaleString('id-ID')} kata belum dihitung · muat ${Math.min(cut, RSTEP).toLocaleString('id-ID')} lagi</div>`;
  const nrHtml = '';

  // ---- kanan ----
  let right = '';
  if (live.length) {
    right += `<div class="gh" style="--gc:#e5e7eb">Trap aktif <span>(${live.length})</span></div>`;
    live.slice(0, Math.min(CAP, 120)).forEach(({ w, t, ec, p, bn }) => {
      const lts = TSM.get(w) || tailScan(w);
      right += `<div class="w g live" style="--gc:#e5e7eb" onclick="pick('${w}')">${cbWord(`${pre(w, w.length - t.length)}<span class="sfx">${t}</span>`, lts)}${trapCardInfo(w, lts)}</div>`;
    });
  }
  const per = {}; trap.forEach(t => per[t.p.gi] = (per[t.p.gi] || 0) + 1);
  let lastG = null; const cmpShown = {}, cmpSufN = {}, cmpSufs = {}; CMPHID = {}; trap.forEach(t => { (cmpSufs[t.p.gi] = cmpSufs[t.p.gi] || new Set()).add(t.p.suf); });      // trap berbeda yang terlihat per blok
  trap.slice(0, (CMP.on || CMPF) ? trap.length : CAP).forEach(({ w, ms, p, rem, pReg, ts, bn, lcHid }) => {      // Mode Compact: batas per blok yang berlaku, jadi semua grup tetap kebagian
    if (p.gi !== lastG) {
      if (lastG !== null) right += cmpBtn(lastG, per[lastG]);
      lastG = p.gi; const g = p.gi < 0 ? { name: '', suffixes: ADL.filter(t => adGi(t) === p.gi) } : GROUPS[p.gi];
      right += `<div class="gh gg" style="--gc:${gcolor(p.gi)}"><b class="gt">${p.gi < 0 ? `<span class="ms">${p.gi === -1 ? 'whatshot' : 'auto_awesome'}</span> ${p.gi === -1 ? 'Trap habis' : 'Adaptif · Sisa ' + (-1 - p.gi)}` : '#' + (p.gi + 1) + (g.name ? ' ' + esc(g.name) : '')}</b><span>(${g.suffixes.length}/${Math.max(per[p.gi], BTOT[cmpTok(p.gi)] || 0)})</span></div>`;
    }
    { const lim = cmpLimOf(p.gi), tl = cmpSufs[p.gi].size > 2 ? cmpTrapLim(p.suf) : 0;      // jatah per trap hanya berlaku kalau blok menampilkan lebih dari dua trap; satu atau dua trap tampil semua solvenya
      cmpSufN[p.suf] = (cmpSufN[p.suf] || 0) + 1; let over = !!(tl && cmpSufN[p.suf] > tl);      // jatah per trap dulu, lalu batas per blok (yang lolos jatah trap saja yang dihitung ke blok)
      if (!over) { cmpShown[p.gi] = (cmpShown[p.gi] || 0) + 1; if ((CMP.on || CMPF) && cmpShown[p.gi] > (lim || CAP)) over = true; }
      if (over) { CMPHID[p.gi] = (CMPHID[p.gi] || 0) + 1; if (!CMPX.has(cmpTok(p.gi))) return; } }
    // akhiran bersarang (mis. idae -> didae/lidae): huruf tambahan di-highlight dengan warna grup trap yang lebih panjang
    const n = w.length;
    const sh = ms.reduce((x, y) => y.suf.length < x.suf.length ? y : x), lo = ms.reduce((x, y) => y.suf.length > x.suf.length ? y : x);
    const ext = lo.suf.length > sh.suf.length ? w.slice(n - lo.suf.length, n - sh.suf.length) : '';
    // huruf tambahan cukup beda WARNA HURUF: pakai warna grup trap yang lebih panjang; kalau warnanya sama dengan akhiran dasar -> putih
    const extCol = gcolor(p.gi);
    // akhiran terpanjang (grup lebih penting) diwarnai penuh; akhiran bersarang di grup lain digarisbawahi dengan warna grupnya
    const nest = lo.suf.length > sh.suf.length;   // akhiran bersarang selalu digarisbawahi, walau satu grup (warna sama)
    const sfxHtml = nest ? `<span class="sfx" style="color:${gcolor(lo.gi)}" title="“${lo.suf}” trap · “${sh.suf}” juga trap di ${sh.gi < 0 ? 'grup Adaptif' : 'grup #' + (sh.gi + 1)}">${ext}<span style="color:${gcolor(sh.gi)}">${sh.suf}</span></span>` : `<span class="sfx" style="color:${gcolor(lo.gi)}">${lo.suf}</span>`;
    right += `<div class="w g${rem <= 0 ? ' live' : ''}${p.last ? ' lc' : ''}${p.gi < -1 ? ' at' + (-p.gi - 1 + 1) : ''}"${p.last ? ' title="Lempar koin"' : ''} style="--gc:${gcolor(p.gi)}" onclick="pick('${w}')">${cbWord(`${pre(w, n - lo.suf.length)}${sfxHtml}`, ts)}${trapCardInfo(w, ts)}</div>`;
  });
  if (lastG !== null) right += cmpBtn(lastG, per[lastG]);
  if (!(CMP.on || CMPF) && trap.length > CAP) right += `<div class="more" style="cursor:pointer" onclick="CAP+=300;search()">+${trap.length - CAP} · tampilkan</div>`;
  const nTrap = trap.length + live.length;
  if (!nTrap) right = `<div class="more">${GROUPS.some(g => g.suffixes.length) ? 'Tidak ada kata yang berakhiran akhiran grupmu.' : 'Buat grup dulu lewat sidebar, atau buka Eksplor trap di Pengaturan.'}</div>`;

  out.className = 'cols';
  const _p3 = performance.now(); window.__prof = { classify: _p1 - _p0, sort: _p2 - _p1, html: _p3 - _p2 };
  const columns = `<div class="col"><div class="list">${left || '<div class="more">—</div>'}</div></div>
    <div class="col"><div class="list">${right}</div></div>`;
  const sourceKey = a + '|' + b;
  const sourcePanel = $('netSec');
  const sources = sourcePanel?.dataset.query === sourceKey && sourcePanel;
  if (sources) {
    while (out.firstElementChild !== sources) out.firstElementChild.remove();
    sources.insertAdjacentHTML('beforebegin',columns);
  } else {
    out.innerHTML = columns + (!a || !b ? `<div id="netSec" class="netcol netsec" data-query="${esc(sourceKey)}"></div>` : '');
  }
  $('count').textContent = res.length.toLocaleString('id-ID') + ' cocok';
  fitTails(true); if (document.fonts && document.fonts.status !== 'loaded') document.fonts.ready.then(() => fitTails(false));
  deferCandidateSources(a, b, true);
}

// ---------- kata terpakai + undo/redo (Ctrl+Z / Ctrl+Y) ----------
const USED_UNDO = [], USED_REDO = [];
const BK = { cur: '' };
const BK_ITEMS = {
  custom: { name: 'Kata Tambahan', sub: 'Database Kata', file: 'kata-tambahan', get: () => CUSTOM, re: /^[a-z]{2,}$/ },
  bl: { name: 'Blacklist Trap', sub: 'Validitas Trap', file: 'blacklist-trap', get: () => [...BL], re: /^[a-z]{1,15}$/ },
  valid: { name: 'Valid Trap', sub: 'Validitas Trap', file: 'valid-trap', get: () => validAll(), re: /^[a-z]{1,15}$/ },
  kbign: { name: 'Kata Diabaikan', sub: 'Eksplor Kata', file: 'kata-diabaikan', get: () => [...KBIGN], re: /^[a-z]{2,40}$/ },
  kbchk: { name: 'Awalan Sudah Dicek', sub: 'Eksplor Kata', file: 'awalan-dicek', get: () => [...KBCHK], re: /^[a-z]{1,15}$/ }
};
function renderBackup() {
  const ib = (fn, icon, tip) => '<button type="button" class="pri" onclick="' + fn + '" data-tip="' + tip + '"><span class="ms">' + icon + '</span></button>';
  const row = (name, sub, cnt, ex, im) => '<tr><td><div style="font-weight:500">' + name + '</div><div style="font-size:11px;color:var(--mute);margin-top:2px">' + sub + '</div></td><td style="text-align:right;color:var(--mute)">' + cnt + '</td><td class="tact"><div class="tacts">' + ib(ex, 'upload', 'Ekspor') + ib(im, 'download', 'Impor') + '</div></td></tr>';
  const nTrap = GROUPS.reduce((n, g) => n + g.suffixes.length, 0).toLocaleString('id-ID');
  let h = row('Trap', 'Sidebar trap, beberapa format', nTrap, 'closeBackup();openExport()', 'closeBackup();openImport()') + row('Kamus', 'Database Kata', BASE.length.toLocaleString('id-ID'), "bkExportMenu(event,'dict')", 'closeBackup();openDict()');
  h += Object.keys(BK_ITEMS).map(k => row(BK_ITEMS[k].name, BK_ITEMS[k].sub, BK_ITEMS[k].get().length.toLocaleString('id-ID'), "bkExportMenu(event,'" + k + "')", "bkPick('" + k + "')")).join('');
  h += row('Match Tersimpan', 'Match', MATCHES.length.toLocaleString('id-ID'), 'bkMatchMenu(event)', "bkPick('matches')");
  $('bkBody').innerHTML = '<div class="atw"><table class="atb" style="min-width:0"><thead><tr><th>Data</th><th style="text-align:right">Jumlah</th><th class="table-action-heading tact">Aksi</th></tr></thead><tbody>' + h + '</tbody></table></div>';
}
function bkMatchMenu(ev) { showMenu(ev, [{ t: '<span class="ms">data_object</span> JSON (.json)', fn: "bkExportMatches('json')" }, { t: '<span class="ms">table_chart</span> CSV Ringkasan (.csv)', fn: "bkExportMatches('csv')" }], { left: true, gap: 4, compact: true }); }
function bkExportMatches(fmt) {
  if (!MATCHES.length) { toast('Belum ada match tersimpan'); return; }
  const day = stampS();
  if (fmt === 'csv') {
    const q = csvQ, lines = ['waktu,lawan,hasil,mode,deskripsi,kode_replay,ronde_scan,kata_terpakai,ban_kamu,ban_lawan'];
    MATCHES.forEach(m => lines.push([m.ts, m.opp || '', m.res || 'unknown', m.gm || '', m.desc || '', m.replay || '', (m.log || []).length, (m.used || []).length, ((m.bans && m.bans.me) || []).join(' '), ((m.bans && m.bans.opp) || []).join(' ')].map(q).join(',')));
    dlFile(`426800-match-tersimpan-${day}.csv`, lines.join('\n') + '\n', 'text/csv');
  } else dlFile(`426800-match-tersimpan-${day}.json`, JSON.stringify({ app: '426800', type: 'match-tersimpan', version: 1, exported: new Date().toISOString(), items: MATCHES }, null, 2), 'application/json');
  toast(`${MATCHES.length.toLocaleString('id-ID')} match diekspor`);
}
function bkImportMatches(file) {      // gabung ke match yang sudah ada: id yang sama dilewati
  const r = new FileReader();
  r.onload = async () => {
    let j; try { j = JSON.parse(String(r.result)); } catch (e) { toast('File tidak valid: ' + e.message); return; }
    const list = Array.isArray(j) ? j : (j && Array.isArray(j.items) ? j.items : null);
    if (!list) { toast('Bukan file match tersimpan'); return; }
    const have = new Set(MATCHES.map(m => m.id)), ok = list.filter(m => m && typeof m === 'object' && m.id && m.ts && Array.isArray(m.log || []) && !have.has(m.id));
    if (!ok.length) { toast(list.length ? 'Semua match sudah ada' : 'Tidak ada match di file'); return; }
    if (!await window.whConfirm(`Gabungkan ${ok.length.toLocaleString('id-ID')} match baru?`)) return;
    MATCHES = MATCHES.concat(ok.map(m => ({ ...m, opp: msOppNorm(m.opp), log: m.log || [], used: m.used || [], bans: m.bans || { me: [], opp: [] } }))).sort((a, b) => new Date(b.ts) - new Date(a.ts));
    msPersist(); renderBackup(); if ($('adModal').style.display === 'flex' && ADMAIN === 'store') msStore(); toast(`${ok.length.toLocaleString('id-ID')} match diimpor`);
  };
  r.readAsText(file);
}
function bkExportMenu(ev, k) { showMenu(ev, [{ t: '<span class="ms">description</span> Teks (.txt)', fn: `bkExport('${k}','txt')` }, { t: '<span class="ms">table_chart</span> CSV (.csv)', fn: `bkExport('${k}','csv')` }, { t: '<span class="ms">data_object</span> JSON (.json)', fn: `bkExport('${k}','json')` }], { left: true, gap: 6 }); }
function bkExportDict(fmt) {
  if (!BASE.length) { toast('Kamus kosong'); return; }
  const day = stampS();
  if (fmt === 'json') dlFile(`426800-kamus-${day}.json`, JSON.stringify(BASE), 'application/json');
  else if (fmt === 'csv') dlFile(`426800-kamus-${day}.csv`, 'kata\n' + BASE.join('\n') + '\n', 'text/csv');
  else dlFile(`426800-kamus-${day}.txt`, BASE.join('\n'), 'text/plain');
  toast(`${BASE.length.toLocaleString('id-ID')} kata diekspor`);
}
function openBackup() { renderBackup(); showSettingPanel('bkModal'); }
function closeBackup() { closeSettingsHub(); }
function bkExport(k, fmt = 'json') {
  if (k === 'dict') { bkExportDict(fmt); return; }
  const it = BK_ITEMS[k], items = it.get(), day = stampS();
  if (!items.length) { toast('Belum ada data untuk diekspor'); return; }
  if (fmt === 'txt') dlFile(`426800-${it.file}-${day}.txt`, items.join('\n') + '\n', 'text/plain');
  else if (fmt === 'csv') dlFile(`426800-${it.file}-${day}.csv`, 'item\n' + items.map(csvQ).join('\n') + '\n', 'text/csv');
  else dlFile(`426800-${it.file}-${day}.json`, JSON.stringify({ app: '426800', type: it.file, version: 1, exported: new Date().toISOString(), items }, null, 2), 'application/json');
  toast(`${items.length.toLocaleString('id-ID')} item diekspor`);
}
function bkPick(k) { BK.cur = k; const f = $('bkFile'); f.value = ''; f.click(); }
function bkImport(file) {
  if (!file) return;
  const k = BK.cur; if (k === 'matches') { bkImportMatches(file); return; }
  const it = BK_ITEMS[k]; if (!it) return;
  const r = new FileReader();
  r.onload = async () => {
    let list;
    try {
      list = listFrom(String(r.result), file.name);
    } catch (e) { toast('File tidak valid: ' + e.message); return; }
    const items = [...new Set(list.filter(x => typeof x === 'string').map(x => x.trim().toLowerCase()).filter(x => it.re.test(x)))];
    if (!items.length) { toast('Tidak ada data valid di file'); return; }
    const have = new Set(it.get()), fresh = items.filter(x => !have.has(x));
    if (!fresh.length) { toast('Semua sudah ada'); return; }
    if (!await window.whConfirm(`Gabungkan ${fresh.length.toLocaleString('id-ID')} item baru ke ${it.name}?`)) return;
    if (k === 'custom') {
      if (CLOUD) cloudEditCustom([], fresh);
      else if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'edit_custom', remove: [], add: fresh }));
      else { toast('Bridge belum jalan'); return; }
    } else if (k === 'bl') { fresh.forEach(x => { BL.add(x); VALIDM.delete(x); }); validSave(); blRefresh(); }
    else if (k === 'valid') { fresh.forEach(x => { VALIDM.add(x); BL.delete(x); }); validSave(); blRefresh(); }      // valid yang diimpor keluar dari blacklist, sama seperti menandai valid lewat dialog
    else {
      if (k === 'kbign') { fresh.forEach(kbAddIgnored); kbSaveIgn(); } else { fresh.forEach(x => kbMark(x, true, 'impor')); }
      KB.cc = new Map(); if (document.body.classList.contains('v-kb')) kbRender(true);
    }
    toast(`${fresh.length.toLocaleString('id-ID')} item digabung ke ${it.name}`);
    setTimeout(renderBackup, 300);
  };
  r.readAsText(file);
}
function resetBtnState() {       // redup bila belum ada yang bisa direset; beraksen bila sudah ada (pengingat untuk reset)
  try {
    const can = !!(used.size || Object.keys(AD.seen).length || AD.manual.length || ADS.size || RND.n || BAN.opp.some(Boolean));
    const b = $('btnReset'); if (b) { const wasActive = b.classList.contains('on'); b.classList.toggle('on', can); b.classList.toggle('off', !can); if (wasActive && !can) { window.checkDesktopUpdateWhenIdle?.(); setTimeout(showUserscriptUpdateWhenIdle, 1500); } }
  } catch (e) {}
}
setInterval(resetBtnState, 500);
let infRefresh = 0;
function usedChanged(inferred = false, eliminatedWord = '') {
  ADLK = null; resetBtnState(); rebuildUsed(); $('usedN').textContent = used.size;
  cancelAnimationFrame(infRefresh);
  if (inferred) {
    const affectsCurrent = !eliminatedWord || (CURA && eliminatedWord.startsWith(CURA)) || (CUR_END && eliminatedWord.endsWith(CUR_END));
    infRefresh = requestAnimationFrame(() => {
      if (affectsCurrent) search(true);
      renderGroups(); refreshDisc();
    });
  } else {
    renderGroups(); search(); refreshDisc();
  }
}
let IDEL = !!lsGet('wh_idel_v1', false);      // Instant Delete: kolom cari dikosongkan saat diklik lagi setelah sempat ditinggalkan
function idelRender() { const b = $('idelBtn'); if (b) { b.classList.toggle('on', IDEL); b.setAttribute('aria-pressed', IDEL ? 'true' : 'false'); } }
function toggleInstantDelete() { IDEL = !IDEL; lsSet('wh_idel_v1', IDEL); idelRender(); toast(IDEL ? 'Auto aktif' : 'Auto nonaktif'); }
['a', 'b'].forEach(id => { const el = $(id); if (!el) return; el.addEventListener('blur', () => { el._hb = !!el.value; }); el.addEventListener('focus', () => { if (IDEL && el._hb) { el._hb = false; el.value = ''; el.dispatchEvent(new Event('input', { bubbles: true })); } }); });
idelRender();
function addUsed(el) {      // tandai kata terpakai secara manual (mis. jawaban lawan): ketik, Enter
  const ws_ = el.value.toLowerCase().split(/[\s,;]+/).map(clean).filter(w => w.length > 1 && !used.has(w));
  el.value = ''; if (!ws_.length) return;
  ws_.forEach(w => used.add(w)); USED_UNDO.push({ add: ws_ }); USED_REDO.length = 0;
  toast(`${ws_.length} kata terpakai`); usedChanged();
}
function pick(w) {
  PVPICK = { w, t: Date.now() };
  navigator.clipboard?.writeText(w);
  if (!used.has(w)) { used.add(w); USED_UNDO.push({ add: [w] }); USED_REDO.length = 0; }
  toast(`Disalin: ${w}`);
  usedChanged();
}
function matchInProgress() {
  return !!(used.size || Object.keys(AD.seen).length || AD.manual.length || ADS.size ||
    AD.log?.length || AD.note?.length || AD.lim?.length || AD.first || AD.player ||
    RND.n || BAN.opp.some(Boolean));
}
function resetUsed() {
  if (!matchInProgress()) return;
  if ($('msModal').style.display === 'flex') return;
  msOpenSave(null, true);
}
function finishMatchReset() {
  if (MS_RESET) msClose();
  USED_UNDO.push({ clear: [...used], ad: { seen: AD.seen, manual: [...AD.manual], spent: [...ADS], log: AD.log, ood: [...(AD.ood || [])], note: [...(AD.note || [])], noteIds: [...(AD.noteIds || [])], lim: [...(AD.lim || [])], first: AD.first || '', player: AD.player || '', off: AD.off }, rnd: RND.n, opp: [...BAN.opp], me: [...BAN.me] }); USED_REDO.length = 0;
  const hasDef = BAN.def.some(Boolean);
  used.clear(); INF.ev = []; adReset(); RND.n = 0; EO = null; rndSave(); BAN.opp = []; if (hasDef) BAN.me = BAN.def.filter(Boolean).slice(0, BAN_SLOTS); banSave(); banBar(); toast('Terpakai direset' + (hasDef ? ', ban kembali ke default' : '')); usedChanged();
  AO_STATE.last_word = ''; aoHeaderRender(); scanHudReset();
  LAST_AO_PREFIX = { v: '', t: 0 }; LAST_ELIM_TURN = { start: '', word: '', t: 0 };
  if (ws && ws.readyState === 1) try { ws.send(JSON.stringify({ type: 'always_on_reset' })); } catch (e) { }
}
function undoUsed() {
  const a = USED_UNDO.pop(); if (!a) { toast('Tidak ada yang dibatalkan'); return; }
  if (a.cleanup) { if (restoreGroups(a.cleanup, 'before')) toast('Dibatalkan'); USED_REDO.push(a); return; }
  if (a.add) a.add.forEach(w => used.delete(w)); else { a.clear.forEach(w => used.add(w)); if (a.ad) { AD.seen = a.ad.seen; AD.manual = a.ad.manual || []; AD.log = a.ad.log || []; AD.ood = a.ad.ood || []; AD.note = a.ad.note || []; AD.noteIds = a.ad.noteIds || []; AD.lim = a.ad.lim || []; AD.first = a.ad.first || ''; AD.player = a.ad.player || ''; AD.off = a.ad.off || 0; ADS.clear(); a.ad.spent.forEach(x => ADS.add(x)); adSave(); if (AD.note.length) NOTE_PIN_ON = true; matchNoteSync(); } if (a.rnd != null) { RND.n = a.rnd; EO = null; rndSave(); } if (a.opp) { BAN.opp = a.opp; if (a.me) BAN.me = a.me; banSave(); banBar(); } }
  USED_REDO.push(a);
  toast(a.add ? 'Dibatalkan' : `${a.clear.length} kata dipulihkan`); usedChanged();
}
function redoUsed() {
  const a = USED_REDO.pop(); if (!a) { toast('Tidak ada yang diulang'); return; }
  if (a.cleanup) { if (restoreGroups(a.cleanup, 'after')) toast('Diulang'); USED_UNDO.push(a); return; }
  if (a.add) a.add.forEach(w => used.add(w)); else used.clear();
  USED_UNDO.push(a); toast('Diulang'); usedChanged();
}
document.addEventListener('keydown', e => {
  if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
  const k = e.key.toLowerCase(), isUndo = k === 'z' && !e.shiftKey, isRedo = k === 'y' || (k === 'z' && e.shiftKey);
  if (!isUndo && !isRedo) return;
  // kolom ketik biasa (nama grup, tambah akhiran, dialog) tetap pakai undo bawaan browser; kolom pencarian #a/#b ikut kita
  const t = e.target, typing = t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) && t.id !== 'a' && t.id !== 'b';
  if (typing) return;
  if (isUndo && document.body.classList.contains('v-db') && DBUNDO.length) { e.preventDefault(); undoDb(); return; }   // di menu Database: urungkan edit kata
  if (isUndo ? !USED_UNDO.length : !USED_REDO.length) return;      // tidak ada riwayat: biarkan undo bawaan
  e.preventDefault(); isUndo ? undoUsed() : redoUsed();
});

const TOAST_OP = [1, 0.55, 0.3, 0.15];      // toast yang saling bertumpuk: yang baru di posisi normal (paling bawah), yang lama naik ke atas dan makin pudar
const toastVis = () => [...$('toast').children].filter(e => e.id !== 'scanPill' || e.classList.contains('on'));      // pil "Memindai…" ikut tumpukan selama tampil
function toastAvoidHud() {
  const t = $('toast'), hud = $('scanHud');
  if (!t) return;
  const reset = () => { t.style.bottom = ''; t.style.left = ''; t.style.right = ''; t.style.transform = ''; t.style.maxWidth = ''; t.style.alignItems = ''; };
  if (!hud || !hud.classList.contains('on')) { reset(); return; }
  const hr = hud.getBoundingClientRect();
  if (!hr.width || !hr.height) { reset(); return; }
  const vw = window.innerWidth, vh = window.innerHeight;
  const nearBottom = hr.bottom > vh - 135;
  if (!nearBottom) { reset(); return; }
  const leftSpace = Math.floor(hr.left - 24);
  const rightSpace = Math.floor(vw - hr.right - 24);
  const hudCenter = (hr.left + hr.right) / 2;
  const isCentered = Math.abs(hudCenter - vw / 2) < Math.min(56, vw * 0.12);
  if (!isCentered && leftSpace >= 140 && leftSpace >= rightSpace) {
    t.style.bottom = '26px';
    t.style.left = '14px';
    t.style.right = 'auto';
    t.style.transform = 'none';
    t.style.maxWidth = leftSpace + 'px';
    t.style.alignItems = 'flex-start';
  } else if (!isCentered && rightSpace >= 140) {
    t.style.bottom = '26px';
    t.style.left = 'auto';
    t.style.right = '14px';
    t.style.transform = 'none';
    t.style.maxWidth = rightSpace + 'px';
    t.style.alignItems = 'flex-end';
  } else if (hr.top > 72) {
    reset();
    t.style.bottom = Math.round(vh - hr.top + 10) + 'px';
  } else {
    reset();
  }
}
function toastLayout() { toastVis().reverse().forEach((e, i) => { e.style.setProperty('--tf', TOAST_OP[Math.min(i, TOAST_OP.length - 1)]); if (!e._gone) e.style.opacity = 1; }); toastAvoidHud(); }      // yang lama dipudarkan lewat warna teks dan border, bukan opacity elemen, supaya latarnya tetap solid dan isi di belakangnya tidak tembus
function toast(t) {
  const h = $('toast'), vis = toastVis().filter(e => e.id !== 'scanPill' && e.id !== 'scanHud'), last = vis[vis.length - 1];
  if (last && last.textContent === t && !last._gone) { clearTimeout(last._t); last._t = setTimeout(() => toastGone(last), 2000); return; }      // pesan yang sama: cukup perpanjang
  const e = document.createElement('div'); e.className = 'tst'; e.textContent = t;
  h.appendChild(e);
  while (toastVis().filter(x => x.id !== 'scanHud').length > TOAST_OP.length) { const o = toastVis().find(x => x.id !== 'scanPill' && x.id !== 'scanHud'); if (!o) break; o.remove(); }
  toastLayout(); e._t = setTimeout(() => toastGone(e), 2000);
}
function toastGone(e) { e._gone = true; e.style.opacity = 0; setTimeout(() => { e.remove(); toastLayout(); }, 160); }

// ---------- bridge ----------
let ws;
function brClick(scroll = true) {
  const conn = !!(ws && ws.readyState === 1 && bridgeReady);
  if ($('brFocusBox')) $('brFocusBox').style.display = DESKTOP_WINDOW ? '' : 'none';
  if (DESKTOP_WINDOW && $('brHideDesc')) $('brHideDesc').textContent = 'Sembunyikan jendela 426800 dan overlay Bridge dari tangkapan layar yang mendukung.';
  $('brIco').textContent = conn ? 'sensors' : 'sensors_off'; $('brTtl').textContent = conn ? 'Bridge Terhubung' : 'Bridge Belum Terhubung';
  $('brOn').hidden = !conn; $('brOff').style.display = conn ? 'none' : 'flex';
  if ($('brRbxBox')) $('brRbxBox').style.display = conn ? '' : 'none';
  if ($('brHideBox')) $('brHideBox').style.display = conn ? '' : 'none';
  if ($('brAoBox')) $('brAoBox').style.display = conn ? '' : 'none';
  if ($('brAoPreBox')) $('brAoPreBox').style.display = (conn && BR_AO) ? '' : 'none';
  brOnlyRbxRender(); brHideCapRender(); brAoRender(); aoHeaderRender();
  if (conn) {
    brAreasRender(); try { send({ type: 'get_areas' }); } catch (e) { }
    if (scroll) showSettingPanel('brModal'); return;
  }
  $('brSteps').innerHTML = CLOUD
    ? '<li>Unduh dan buka aplikasi 426800 untuk Windows. Bridge berjalan otomatis.</li><li>Kalau browser meminta izin jaringan lokal, pilih <b>Izinkan</b> lalu klik <b>Periksa</b>.</li>'
    : '<li>Jalankan <b>start.bat</b> (atau <b>python bridge.py</b>) di folder program ini dan biarkan jendelanya terbuka.</li><li>Klik <b>Periksa</b>.</li>';
  if (DESKTOP_WINDOW) $('brSteps').innerHTML = '<li>Bridge dimulai otomatis saat 426800 dibuka.</li><li>Kalau gagal mulai, tutup dan buka lagi 426800.</li>';
  $('brDl').hidden = DESKTOP_WINDOW || !CLOUD; $('brMsg').textContent = '';
  if (scroll) showSettingPanel('brModal');
}
let BRAREAS = null, ARPEND = '';
const ARREL = lsGet('wh_area_rel_v1', {}) || {};      // area default disimpan sebagai pecahan layar (x, y, lebar, tinggi), ikut akun; di layar lain otomatis jadi piksel yang sesuai
const ARLEG = lsGet('wh_area_def', {}) || {};        // format lama (piksel, per perangkat): hanya dibaca sekali untuk dipindah ke format baru
const arSame = (p, q) => p && q && ['left', 'top', 'width', 'height'].every(k => p[k] === q[k]);
const arToRel = (r, S) => ({ x: +((r.left - S.left) / S.width).toFixed(5), y: +((r.top - S.top) / S.height).toFixed(5), w: +(r.width / S.width).toFixed(5), h: +(r.height / S.height).toFixed(5) });
const arAbs = (k, S) => { const r = ARREL[k]; if (!r || !S || !S.width || !S.height) return null; return { left: Math.round(S.left + r.x * S.width), top: Math.round(S.top + r.y * S.height), width: Math.max(6, Math.round(r.w * S.width)), height: Math.max(6, Math.round(r.h * S.height)) }; };
function arTrack(m) {
  const S = m.screen; if (!S || !S.width || !S.height) return;
  ['scan', 'ban'].forEach(k => {
    if (!m[k]) return;
    if (ARPEND === k && !arSame(BRAREAS && BRAREAS[k], m[k])) { ARREL[k] = arToRel(m[k], S); ARPEND = ''; }
    else if (!ARREL[k]) ARREL[k] = arToRel(ARLEG[k] || m[k], S);
  });
  lsSet('wh_area_rel_v1', ARREL);
  const last = lsGet('wh_scr_last', null), same = last && last.width === S.width && last.height === S.height;      // layar berubah ukuran: area di Bridge disesuaikan ke default
  lsSet('wh_scr_last', { width: S.width, height: S.height });
  if (last && !same) { let n = 0; ['scan', 'ban'].forEach(k => { const v = arAbs(k, S); if (v && !arSame(m[k], v)) { send({ type: 'set_region', which: k, ...v }); n++; } }); if (n) toast(`Layar berubah ke ${S.width} × ${S.height}, area disesuaikan`); }
}
function arReset() {
  const A = BRAREAS || {}, S = A.screen; let n = 0;
  ['scan', 'ban'].forEach(k => { const v = arAbs(k, S); if (v && !arSame(A[k], v)) { send({ type: 'set_region', which: k, ...v }); n++; } });
  toast(n ? 'Area dikembalikan ke default' : 'Area sudah sama dengan default');
}
let bridgeAreaTab = 'scan';
let bridgeScreenPreview = null;
function clearBridgePreview() {
  bridgeScreenPreview = null;
  $('brAreas')?.querySelector('svg image')?.remove();
}
function refreshBridgePreview() {
  if (DESKTOP_WINDOW) send({ type: 'area_preview', kind: bridgeAreaTab });
}
function setBridgeAreaTab(kind) {
  bridgeAreaTab = kind;
  clearBridgePreview();
  brAreasRender();
  refreshBridgePreview();
}
function brAreasRender() {
  const el = $('brAreas'); if (!el) return;
  const A = BRAREAS;
  if (!A) {
    el.innerHTML = '<div class="status">Info area belum tersedia.</div>';
    return;
  }
  const kind = bridgeAreaTab, isBan = kind === 'ban', isStrikes = kind === 'strikes', name = isBan ? 'Ban' : isStrikes ? '5-X' : 'Awalan';
  const preview = bridgeScreenPreview;
  const S = preview?.screen || A.screen || { left: 0, top: 0, width: 1920, height: 1080 };
  const region = A[kind];
  const r = region || preview?.region;
  const color = isBan ? 'var(--warn)' : isStrikes ? '#ff5f7e' : 'var(--ok)';
  const stroke = Math.max(3, Math.round(S.width / 260));
  const dim = r => r ? `${r.width} × ${r.height}` : 'Belum dipilih';
  const tabs = [['scan', 'Awalan'], ['ban', 'Ban'], ['strikes', '5-X']].map(([key, label]) =>
    `<button type="button" class="dbt${key === kind ? ' active' : ''}" aria-pressed="${key === kind}" onclick="setBridgeAreaTab('${key}')">${label}</button>`).join('');
  el.innerHTML = `<div class="seg br-area-tabs">${tabs}</div>
    <div class="br-area-card"><svg class="brmap" viewBox="0 0 ${S.width} ${S.height}" role="img" aria-label="Pratinjau area ${name}">
      ${preview ? `<image href="${preview.image}" width="${S.width}" height="${S.height}" preserveAspectRatio="none"/>` : ''}
      ${r ? `<rect x="${r.left - S.left}" y="${r.top - S.top}" width="${r.width}" height="${r.height}" fill="${color}" fill-opacity=".2" stroke="${color}" stroke-width="${stroke}"/>` : ''}
    </svg>
    <div class="br-area-actions"><button type="button" onclick="arPickBridgeArea('${kind}')"><span class="ms">crop_free</span><span>Pilih Area ${name}</span><small>${dim(region)}</small></button>
    <button type="button" onclick="arEdit('${kind}')"><span class="ms">edit</span><span>Edit Default ${name}</span><small>${dim(arAbs(kind, A.screen) || region)}</small></button>
    ${isStrikes ? '' : `<button type="button" onclick="lsOpen('${kind}')"><span class="ms">image</span><span>Scan Terakhir</span></button>`}<button type="button" onclick="arReset()"><span class="ms">restart_alt</span><span>Kembalikan ke Default</span></button></div></div>`;
}
function arPickBridgeArea(kind) {
  ARPEND = '';
  closeBr();
  send({ type: kind === 'ban' ? 'reselect_ban_region' : kind === 'strikes' ? 'reselect_strikes_region' : 'reselect_region' });
}
function lsOpen(kind) { const A = BRAREAS, img = A && (kind === 'ban' ? A.ban_img : A.scan_img); $('lsSub').textContent = kind === 'ban' ? 'Ban' : 'Awalan'; $('lsBody').innerHTML = img ? `<img alt="Scan terakhir" src="${img}" style="width:100%;max-width:100%;image-rendering:pixelated;object-fit:contain;display:block">` : `<div class="status">${kind === 'ban' ? 'Belum ada scan ban. Scan ban sekali supaya gambarnya tersimpan.' : 'Belum ada scan.'}</div>`; $('lsModal').style.display = 'flex'; }
function lsClose() { $('lsModal').style.display = 'none'; }
// ---- edit area: tulis dimensi atau crop di layar ----
let AREDIT = '', AREMODE = 'def';      // def = ubah area default (tersimpan di akun), cur = ubah area yang dipakai Bridge sekarang (default tidak berubah)
function arPick() {
  const A = BRAREAS || {}; AREMODE = 'cur'; AREDIT = 'scan';
  $('arTitle').textContent = 'Pilih Area';
  arBody(A.scan || { left: 0, top: 0, width: 0, height: 0 });
  $('arModal').style.display = 'flex';
}
function arEdit(w) {
  AREMODE = 'def'; AREDIT = w; const A = BRAREAS || {}, r = arAbs(w, A.screen) || A[w] || { left: 0, top: 0, width: 0, height: 0 };
  $('arTitle').textContent = w === 'ban' ? 'Edit Default Ban' : w === 'strikes' ? 'Edit Default 5-X' : 'Edit Default Awalan';
  arBody(r);
  $('arModal').style.display = 'flex';
}
function arBody(r) {
  $('arBody').innerHTML = `<div class="arch"><button type="button" onclick="arCrop()"><span class="ms">crop</span><span><b>Crop di Layar</b><small>Pilih area langsung di layar</small></span></button><button type="button" onclick="arForm()"><span class="ms">edit_square</span><span><b>Tulis Dimensi</b><small>Ketik dimensi area</small></span></button></div><div id="arForm" style="display:none"><div class="arfg">${[['left', 'Kiri'], ['top', 'Atas'], ['width', 'Lebar'], ['height', 'Tinggi']].map(([k, l]) => `<label>${l}<input class="num" id="ar_${k}" type="number" value="${r[k]}"></label>`).join('')}</div><button type="button" class="oddsapply" onclick="arSave()"><span class="ms">check</span> Simpan</button></div>`;
}
function arCrop() { ARPEND = AREMODE === 'def' ? AREDIT : ''; $('arModal').style.display = 'none'; closeBr(); if (AREDIT === 'ban') banArea(); else if (AREDIT === 'strikes') send({ type: 'reselect_strikes_region' }); else reselect(); toast('Pilih area di layar'); }
function arForm() { $('arForm').style.display = ''; $('ar_width').focus(); }
function arSave() {
  const v = {}; ['left', 'top', 'width', 'height'].forEach(k => { v[k] = Math.round(+$('ar_' + k).value); });
  if (!(v.width >= 6) || !(v.height >= 6)) { toast('Lebar dan tinggi minimal 6'); return; }
  const S = BRAREAS && BRAREAS.screen; if (!S) { toast('Ukuran layar belum diketahui, sambungkan Bridge dulu'); return; }
  if (AREMODE === 'cur') { send({ type: 'set_region', which: AREDIT, ...v }); $('arModal').style.display = 'none'; return; }
  ARREL[AREDIT] = arToRel(v, S); lsSet('wh_area_rel_v1', ARREL); send({ type: 'set_region', which: AREDIT, ...v }); $('arModal').style.display = 'none';
}
function closeBr() { closeSettingsHub(); }
let bridgeReady = false;
let bridgeWasReady = false;
let runningAppVersion = '';

function renderBridgeTooltip() {
  const bridge = $('bridgeBox');
  const label = window.BRV ? 'Bridge OCR v' + window.BRV : 'Status Bridge OCR';
  bridge.setAttribute('data-tip', runningAppVersion ? label + '\nAplikasi v' + runningAppVersion : label);
  bridge.removeAttribute('title');
}

function openBridgeSocket() {
  const address = 'ws://127.0.0.1:6789';
  return DESKTOP_WINDOW ? new WebSocket(address, ['426800', window.WH_BRIDGE_TOKEN]) : new WebSocket(address);
}

async function renderBridgePending(socket) {
  let starting = false;
  if (DESKTOP_WINDOW && !bridgeWasReady) {
    try {
      const response = await fetch('/api/bridge-status', { cache: 'no-store' });
      starting = response.ok && (await response.json()).running;
    } catch {}
  }
  if (socket !== ws || bridgeReady) return;
  $('dot').className = starting ? 'dot loading' : 'dot';
  $('status').textContent = starting ? 'Bridge sedang memuat OCR…' : 'Bridge offline';
}

function brRefresh() {
  const m = $('brMsg'), btn = $('brChk');
  if (ws && ws.readyState === 1 && bridgeReady) { brClick(); toast('Bridge terhubung'); return; }
  m.textContent = 'Memeriksa…'; btn.disabled = true;
  let done = false, t;
  const end = async ok => {
    if (done) return;
    done = true; clearTimeout(t);
    try {
      if (ok) { m.textContent = 'Terhubung.'; if ($('settingsHubModal').style.display !== 'none' && bridgeReady) brClick(false); return; }
      if (!DESKTOP_WINDOW) { m.textContent = 'Belum terhubung. Buka start.bat, lalu coba lagi.'; return; }
      const response = await fetch('/api/bridge-status', { cache: 'no-store' });
      const running = response.ok && (await response.json()).running;
      m.textContent = running ? 'Bridge belum siap. Periksa lagi setelah OCR selesai memuat.' :
        'Bridge gagal mulai. Tutup dan buka ulang 426800.';
    } catch {
      m.textContent = 'Status Bridge gagal diperiksa. Coba lagi.';
    } finally { btn.disabled = false; }
  };
  try {
    const s = openBridgeSocket();
    t = setTimeout(() => { try { s.close(); } catch (e) {} end(false); }, 2500);
    s.onmessage = event => {
      try { if (JSON.parse(event.data)?.type === 'version') { s.close(); end(true); } }
      catch {}
    };
    s.onerror = () => end(false);
  } catch (e) { end(false); }
}
function connect() {
  const socket = openBridgeSocket();
  ws = socket;
  renderBridgePending(socket);
  socket.onclose = () => {
    if (ws !== socket) return;
    bridgeReady = false;
    activeOcrScan = null; committedOcr = null; pendingSamePrompt = null; OCR_FIX = null;
    if (BR_KEEP_FOCUS) {
      window.resetKeepGameFocus();
      void setDesktopWindowOption({keepGameFocus:false}).catch(() => {});
    }
    if ($('scModal').style.display === 'flex') { ocrCancel(); renderShortcuts(); }
    renderBridgePending(socket);
    try { matchNoteSync(); } catch (_) {}
    setTimeout(connect, 2000);
  };
  socket.onmessage = event => {
    if (ws !== socket) return;
    let message;
    try { message = JSON.parse(event.data); } catch { return; }
    if (!bridgeReady && message?.type === 'version') {
      bridgeReady = true;
      bridgeWasReady = true;
      $('dot').className = 'dot on';
      $('status').textContent = 'Bridge terhubung';
      if ($('brModal').style.display === 'flex') {
        $('brMsg').textContent = 'Terhubung.';
        setTimeout(closeBr, 700);
      }
      try { matchNoteSync(); } catch (_) {}
    }
    if (message && typeof message.type === 'string') onBridgeMsg(message);
  };
}
const OCR_CONF = { i: 'lj', l: 'ij', u: 'nv', n: 'ur', c: 'eo', e: 'cod', o: 'cae', a: 'oe', v: 'uy', y: 'v', s: 'eg', g: 'qos', q: 'g', t: 'f', f: 't', h: 'bn', b: 'h', m: 'n', d: 'oe', w: 'v', r: 'n', k: 'x', x: 'k', z: 's', p: 'q', j: 'i' };
function ocrCands(w) {           // variasi satu huruf tertukar, dan "n/u/m" yang sebenarnya "ii"
  const out = new Set();
  for (let i = 0; i < w.length; i++) {
    for (const r of (OCR_CONF[w[i]] || '')) out.add(w.slice(0, i) + r + w.slice(i + 1));
    if ('numl'.includes(w[i])) out.add(w.slice(0, i) + 'ii' + w.slice(i + 1));
    if (w[i] === 'i' || w[i] === 'l') out.add(w.slice(0, i) + w[i] + w[i] + w.slice(i + 1));
  }
  return [...out];
}
let OCR_FIX = null, activeOcrScan = null, committedOcr = null;
let scanQuietAfter = 0;
let QRD = { v: '', t: 0 };      // bacaan cepat terakhir (mentah), untuk mencegah baca ulang teliti membuang huruf kembar (ii jadi i)
function ocrCorrect(v, v2, reading) {      // ganti bacaan cepat / layar lama dengan hasil baru (log Adaptif, kepastian awalan, kolom awalan)
  if ($('a').value === v) { $('a').value = v2; AOS = {a:v2}; }
  clearTimeout(INF.pvT); clearTimeout(INF.cntT);
  if (BL_HIT_LAST.v === v && Date.now() - BL_HIT_LAST.t < 15000 && BL_HIT[v] > 0) { BL_HIT[v]--; if (BL_HIT[v] <= 0) delete BL_HIT[v]; blHitSave(); BL_HIT_LAST = { v: '', t: 0 }; }
  if (BL.has(v2)) blHitSeen(v2);
  if (CONF[v] > 0) { CONF[v]--; if (CONF[v] <= 0) delete CONF[v]; }
  CONF_LAST = { v: '', t: 0 }; confSeen(v2);
  const e = AD.log[AD.log.length - 1];
  const prevE = AD.log.at(-2);
  if (e && e.t === v) { if (reading) e.ocr = {...(e.ocr || {}), correction:scanEvidence(reading)}; adRecordAnswer(prevE, v2, prevE?.scannedAt ?? Infinity); adUndoEffect(e); e.t = v2; e.initialSolve = AD.log.find(x => x !== e && x.t === v2)?.initialSolve ?? startCount(v2); e.c = AD.on ? adApply(v2) : 'off'; adSave(); if ($('adModal').style.display === 'flex') renderAd(); }
  AD_LAST = { v: v2, t: Date.now() };
  if (INF.prev === v) { INF.prev = INF.beforePrev; infScan(v2); }
  if (AD.inf !== false && AD.im === 'count' && prevE?.answered) INF.cntT = setTimeout(() => infCountRun(prevE.t), 350);
  scheduleOcrSearch(true);
}
// Kata terpakai otomatis: scan berurutan A lalu B. Bila hanya SATU kata (yang belum terpakai) berawalan A dan berakhiran B, itu kata yang dimainkan.
// Lebih dari satu kandidat = tidak menyimpulkan apa-apa; tanpa kandidat (awalan baru karena tidak ada yang bisa menjawab) = diabaikan. Berjalan saat browser menganggur, terpisah dari OCR.
function samePromptCandidate(prefix, reading) {
  if (AD.inf === false || INF.prev !== prefix || AD_LAST.v !== prefix || reading.deep || reading.replace ||
      reading.type !== 'ocr_repeat_verified' ||
      (reading.conf ?? 0) < .85 || (reading.min_conf ?? reading.conf ?? 0) < .75) return '';
  let candidate = '';
  for (let i = bsearchStart(prefix); i < WORDS.length && WORDS[i].startsWith(prefix); i++) {
    const word = WORDS[i];
    if (word.length <= prefix.length || !word.endsWith(prefix) || used.has(word)) continue;
    if (candidate) return '';
    candidate = word;
  }
  return candidate;
}
function infScan(v, samePromptWord = '') {
  const prev = INF.prev; INF.beforePrev = prev; INF.prev = v;
  clearTimeout(INF.pvT);
  if (prev && v) INF.pvT = setTimeout(() => { try { pvRound(prev, v); } catch (e) { } }, 350);
  const entry = AD.log[AD.log.length - 1];
  if (!entry || entry.t !== v) return;
  // Koreksi OCR menjadwalkan ulang entri yang sama. Scan baru punya timer sendiri.
  clearTimeout(INF.pending.get(entry));
  INF.pending.delete(entry);
  if (AD.inf === false || !prev || !v) return;
  const pick = PVPICK, deadline = performance.now() + 950;
  function inferWhenQuiet() {
    if (INF.pending.keys().next().value !== entry) {
      INF.pending.set(entry,setTimeout(inferWhenQuiet,25));
      return;
    }
    const now = performance.now(), wait = Math.min(deadline,scanQuietAfter) - now;
    if (wait > 0) {
      INF.pending.set(entry,setTimeout(inferWhenQuiet,wait));
      return;
    }
    INF.pending.delete(entry);
    infRun(prev, v, entry, pick, samePromptWord);
  }
  INF.pending.set(entry,setTimeout(inferWhenQuiet,300));
}
let INF_ONL = 0;
async function infOnline(prev, v, entry) {      // coba sumber tambahan bila tidak ada kandidat kamus
  try {
    await kbEnsure();
    const fit = () => kbCands(prev).filter(c => !c.bad && c.w.length > Math.max(prev.length, v.length) && c.w.endsWith(v) && !used.has(c.w));
    let cs = fit();
    if (!cs.length && !KBO[prev] && Date.now() - INF_ONL > 1500) { INF_ONL = Date.now(); await kbFindQ(prev); cs = fit(); }      // pencarian internet dijeda supaya tidak beruntun
    if (cs.length !== 1 || AD.inf === false || !AD.log.includes(entry) || entry.t !== v || entry.w) return;
    if (aoHasTurnWord(prev, v)) return;
    const w = cs[0].w; used.add(w); USED_UNDO.push({ add: [w] }); USED_REDO.length = 0;
    entry.w = w; adSave();
    LAST_ELIM_TURN = { start: prev, next: v, word: w, speaker: '', t: Date.now() };
    oodRecord(w, true);
    usedChanged(true); if (BR_AO) scanHudWord(w, prev); else toast(`Ditandai terpakai (di luar kamus): ${w}`);
  } catch (e) { }
}
function infRun(prev, v, entry, pick, samePromptWord = '') {
  if (AD.inf === false || !AD.log.includes(entry) || entry.t !== v) return;
  if (aoHasTurnWord(prev, v)) return;
  if (pick && Date.now() - pick.t < 120000 && pick.w.startsWith(prev) && pick.w.endsWith(v) && used.has(pick.w)) {
    if (!entry.w) { entry.w = pick.w; adSave(); }
    return;
  }
  if (prev === v && (!samePromptWord || used.has(samePromptWord))) return;
  const C = [];
  for (let i = bsearchStart(prev); i < WORDS.length && WORDS[i].startsWith(prev); i++) { const w = WORDS[i]; if (w.length > Math.max(prev.length,v.length) && w.endsWith(v) && !used.has(w)) { C.push(w); if (C.length > 12) return; } }      // terlalu banyak kandidat: tidak menyimpulkan apa-apa
  if (!C.length) { infOnline(prev, v, entry); return; }
  INF.ev.push({ p: prev, v, set: C });
  const hits = infSolve(); if (!hits.length) return;
  USED_UNDO.push({ add: hits }); USED_REDO.length = 0;
  if (!entry.w && hits.length === 1 && C.includes(hits[0])) { entry.w = hits[0]; adSave(); }
  const curHit = hits.find(w => C.includes(w)) || (hits.length === 1 ? hits[0] : '');
  LAST_ELIM_TURN = { start: prev, next: v, word: curHit || hits[0], speaker: '', t: Date.now() };
  usedChanged(true);
  if (BR_AO) {
    for (const w of hits) {
      const hint = (w === curHit && w.startsWith(prev)) ? prev : '';
      if (hint || SCAN_HUD.rows.some(r => !r.word && !r.waiting && r.prefix && w.startsWith(r.prefix))) {
        scanHudWord(w, hint);
      }
    }
  } else {
    toast(hits.length === 1 ? `Ditandai terpakai: ${hits[0]}` : `Ditandai terpakai: ${hits.slice(0, 3).join(', ')}${hits.length > 3 ? ' +' + (hits.length - 3) : ''}`);
  }
}
// N kejadian yang kandidatnya hanya N kata yang sama berarti tiap kejadian memakai satu kata berbeda, jadi semua kata itu terpakai (mis. arjo lalu gun, arjo lalu ngun, kandidatnya arjowilangun dan arjowinangun)
function infSolve() {
  const hits = [];
  for (let guard = 0; guard < 20; guard++) {
    INF.ev.forEach(e => { e.set = e.set.filter(w => !used.has(w)); });
    INF.ev = INF.ev.filter(e => e.set.length);
    const comps = [], seen = new Set();
    INF.ev.forEach(e => {
      if (seen.has(e)) return; seen.add(e);
      const comp = [e], words = new Set(e.set); let grown = true;
      while (grown) { grown = false; INF.ev.forEach(x => { if (!seen.has(x) && x.set.some(w => words.has(w))) { seen.add(x); comp.push(x); x.set.forEach(w => words.add(w)); grown = true; } }); }
      comps.push({ comp, words });
    });
    const done = comps.filter(c => c.comp.length >= c.words.size);
    if (!done.length) break;
    done.forEach(c => { c.words.forEach(w => { if (!used.has(w)) { used.add(w); hits.push(w); } }); INF.ev = INF.ev.filter(e => !c.comp.includes(e)); });
  }
  return hits;
}
function infCountRun(v) {      // awalan v sudah dijawab n kali = n kata berbeda berawalan v sudah dimainkan; yang sudah tercatat terpakai (U) tidak dihitung lagi. Kalau sisa kandidat tidak lebih dari n - U, semuanya terpakai
  if (AD.inf === false || AD.im !== 'count') return;
  const n = answeredScanCount(v); if (n < 2) return;
  let U = 0; for (const w of used) if (w !== v && w.startsWith(v)) U++;
  const m = n - U; if (m < 1) return;
  const C = []; for (let i = bsearchStart(v); i < WORDS.length && WORDS[i].startsWith(v); i++) { const w = WORDS[i]; if (w !== v && !used.has(w)) { C.push(w); if (C.length > m) return; } }
  if (!C.length) return;
  C.forEach(w => used.add(w)); USED_UNDO.push({ add: C }); USED_REDO.length = 0; usedChanged(true);
  toast(`Ditandai terpakai (${n}× dijawab): ${C.slice(0, 3).join(', ')}${C.length > 3 ? ' +' + (C.length - 3) : ''}`);
}
function adInfToggle() { AD.inf = AD.inf === false; adSave(); renderAds(); renderAd(); }
const OCR_LV = [[0, 'Tidak Ada', 'Catat semua scan tanpa filter keyakinan.'], [0.7, 'Normal', 'Scan ragu dibaca ulang; jika tetap ragu tidak dicatat (tetap tampil).'], [0.9, 'Ekstrem', 'Hanya catat scan sangat pasti (scan normal bisa terlewat).']];
let BR_ONLY_RBX = true, BR_HIDE_CAP = true, BR_KEEP_FOCUS = false;
let desktopInput = null;
function setDesktopInput(field, returnFocus = false) {
  if (field === desktopInput && !returnFocus) return;
  desktopInput?.classList.remove('bridge-input-active');
  desktopInput = field;
  desktopInput?.classList.add('bridge-input-active');
  if (ws?.readyState === 1) send({ type: 'desktop_input', active: Boolean(field), return_focus: returnFocus });
}
document.addEventListener('pointerdown', event => {
  if (!BR_KEEP_FOCUS) return;
  const field = event.target.closest('textarea,input[type="text"],input[type="search"],input[type="url"]');
  if (!field || field.disabled || field.readOnly || field.selectionStart == null) return setDesktopInput(null);
}, true);
document.addEventListener('click', event => {
  if (!BR_KEEP_FOCUS || !event.isTrusted || event.button !== 0) return;
  const field = event.target.closest('textarea,input[type="text"],input[type="search"],input[type="url"]');
  if (field && !field.disabled && !field.readOnly && field.selectionStart != null) setDesktopInput(field,true);
});
document.addEventListener('focusout', event => {
  if (event.target === desktopInput && event.relatedTarget) setDesktopInput(null);
});
document.documentElement.addEventListener('mouseleave', () => setDesktopInput(null));
document.addEventListener('visibilitychange', () => { if (document.hidden) setDesktopInput(null); });
function desktopInputKey(message) {
  const field = desktopInput;
  if (!BR_KEEP_FOCUS || !field?.isConnected || !field.getClientRects().length || field.disabled || field.readOnly) {
    setDesktopInput(null);
    return;
  }
  const raw = message.key, lower = raw.toLowerCase();
  const keys = { enter: 'Enter', esc: 'Escape', backspace: 'Backspace', delete: 'Delete',
    left: 'ArrowLeft', right: 'ArrowRight', home: 'Home', end: 'End', up: 'ArrowUp', down: 'ArrowDown', space: ' ' };
  const key = keys[lower] || (message.shift ? raw.toUpperCase() : raw);
  let start = field.selectionStart, end = field.selectionEnd;
  if (key === 'Backspace' || key === 'Delete') {
    if (start === end && key === 'Backspace') {
      start = message.ctrl ? start - (field.value.slice(0, start).match(/\S*\s*$/)?.[0].length || 0) : Math.max(0, start - 1);
    } else if (start === end) {
      end = message.ctrl ? end + (field.value.slice(end).match(/^\s*\S*/)?.[0].length || 0) : Math.min(field.value.length, end + 1);
    }
    if (start !== end) {
      field.setRangeText('', start, end, 'start');
      field.dispatchEvent(new Event('input', { bubbles: true }));
    }
    return;
  }
  const handled = !field.dispatchEvent(new KeyboardEvent('keydown', {
    key, ctrlKey: message.ctrl, shiftKey: message.shift, bubbles: true, cancelable: true
  }));
  if (key === 'Escape') { setDesktopInput(null); field.blur(); return; }
  if (handled || !field.isConnected) return;
  if (message.ctrl) { if (lower === 'a') field.select(); return; }
  let value = key;
  if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(key)) {
    const position = key === 'Home' ? 0 : key === 'End' ? field.value.length :
      key === 'ArrowLeft' ? Math.max(0, start - Number(start === end)) : Math.min(field.value.length, end + Number(start === end));
    field.setSelectionRange(position, position);
    return;
  }
  if (key === 'Enter' && field.tagName === 'TEXTAREA') value = '\n';
  else if (key.length !== 1) return;
  if (field.maxLength >= 0 && field.value.length - (end - start) + value.length > field.maxLength) return;
  field.setRangeText(value, start, end, 'end');
  field.dispatchEvent(new Event('input', { bubbles: true }));
}
async function setDesktopWindowOption(option) {
  if (!DESKTOP_WINDOW) return;
  const response = await fetch('/api/desktop-window', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-426800-Bridge': window.WH_BRIDGE_TOKEN },
    body: JSON.stringify(option)
  });
  if (!response.ok) throw Error('Pengaturan jendela gagal diubah');
}

let focusModeRequest = 0;
let _refocusRbxTmr = 0;
function scheduleRefocusRoblox(delay = 50) {
  clearTimeout(_refocusRbxTmr);
  if (!BR_KEEP_FOCUS || !DESKTOP_WINDOW || ws?.readyState !== 1) return;
  _refocusRbxTmr = setTimeout(() => {
    if (BR_KEEP_FOCUS && DESKTOP_WINDOW && ws?.readyState === 1) {
      try { ws.send(JSON.stringify({ type: 'refocus_roblox' })); } catch (e) { }
    }
  }, delay);
}
if (DESKTOP_WINDOW) {
  document.addEventListener('pointerup', e => {
    if (!BR_KEEP_FOCUS) return;
    if (e.target && e.target.closest('select')) return;
    scheduleRefocusRoblox(50);
  }, true);
}
function applyKeepGameFocus(on) {
  BR_KEEP_FOCUS = on;
  if (!on) { clearTimeout(_refocusRbxTmr); setDesktopInput(null); }
  else scheduleRefocusRoblox(80);
  $('brKeepFocus').checked = on;
}
window.resetKeepGameFocus = () => {
  focusModeRequest++;
  applyKeepGameFocus(false);
};
async function setKeepGameFocus(on) {
  const request = ++focusModeRequest;
  if (on && (!DESKTOP_WINDOW || ws?.readyState !== 1)) {
    applyKeepGameFocus(false);
    toast('Hubungkan Bridge desktop untuk memakai mode ini.');
    return;
  }
  if (!on) applyKeepGameFocus(false);
  try { await setDesktopWindowOption({ keepGameFocus:on }); }
  catch {
    if (request === focusModeRequest) {
      $('brKeepFocus').checked = BR_KEEP_FOCUS;
      toast('Pengaturan fokus gagal diubah');
    }
    return;
  }
  if (request !== focusModeRequest) return;
  if (on && ws?.readyState !== 1) {
    applyKeepGameFocus(false);
    void setDesktopWindowOption({keepGameFocus:false}).catch(() => {});
    return;
  }
  applyKeepGameFocus(on);
}
function brOnlyRbxRender() { const b = $('brOnlyRbx'); if (!b) return; b.checked = BR_ONLY_RBX; }
function setOnlyRoblox(on) { BR_ONLY_RBX = !!on; brOnlyRbxRender(); send({ type: 'set_bridge_opts', only_roblox: BR_ONLY_RBX }); }
function brHideCapRender() { const b = $('brHideCap'); if (!b) return; b.checked = BR_HIDE_CAP; }
function setHideCapture(on) { BR_HIDE_CAP = !!on; brHideCapRender(); send({ type: 'set_bridge_opts', hide_capture: BR_HIDE_CAP }); }
let BR_AO = false, BR_AO_PRE = false, LAST_MANUAL_SCAN = 0;
const AO_STATE = { enabled: false, owner: '', last_word: '' };
function brAoRender() {
  const b1 = $('brAlwaysOn'), b2 = $('brAlwaysOnPre'), box2 = $('brAoPreBox');
  if (b1) b1.checked = BR_AO;
  if (b2) b2.checked = BR_AO_PRE;
  if (box2) box2.style.display = (ws && ws.readyState === 1 && BR_AO) ? '' : 'none';
}
function setAlwaysOn(on) { BR_AO = !!on; AO_STATE.enabled = BR_AO; if (!BR_AO) scanHudReset(); brAoRender(); aoHeaderRender(); send({ type: 'set_bridge_opts', always_on: BR_AO }); }
function setAlwaysOnPrefix(on) { BR_AO_PRE = !!on; brAoRender(); send({ type: 'set_bridge_opts', always_on_prefix: BR_AO_PRE }); }
function aoHeaderRender() {
  if (typeof scanHudRender === 'function') scanHudRender();
}
let _brDictTmr = 0, _brDictWordsRef = null, _brDictWsRef = null;
function brSyncDiscordDict(immediate = false) {
  clearTimeout(_brDictTmr);
  const run = () => {
    if (!(ws && ws.readyState === 1)) return;
    if (!Array.isArray(WORDS) || !WORDS.length) { _brDictTmr = setTimeout(run, 1500); return; }
    try {
      const needWords = immediate || _brDictWordsRef !== WORDS || _brDictWsRef !== ws;
      const payload = { type: 'discord_dict_sync', ts: Date.now(), valid: [...VALIDM], bl: [...BL] };
      if (needWords) { payload.words = WORDS.join('\n'); _brDictWordsRef = WORDS; _brDictWsRef = ws; }
      send(payload);
    } catch (e) { }
  };
  if (immediate) _brDictTmr = setTimeout(run, 120);
  else _brDictTmr = setTimeout(run, 1200);
}
const ocrMin = () => GM === 'brutal' ? 1 : 2;          // di Brutal awalan satu huruf bisa muncul (jarang), jadi tetap dianggap sah
const dropsDup = (a, b) => a.length === b.length + 1 && [...a].some((c, i) => i > 0 && c === a[i - 1] && a.slice(0, i) + a.slice(i + 1) === b);
function kbHasPrefix(p) {      // ada kata yang berawalan p di basis data unggahan (atau kata di luar kamus yang pernah terscan)? Instan (lokal, tanpa internet)
  if (!p || p.length < 2) return false;
  if (KB.idx && KB.idx.length) {
    for (let i = kbLower(KB.idx, p); i < KB.idx.length && KB.idx[i].w.startsWith(p); i++) {
      const e = KB.idx[i];
      if (e.w.length > p.length && !kbIgnored(e.w) && !kbCheck(e.w, e.plant)) return true;
    }
  }
  for (const w in OOD) if (w.length > p.length && w.startsWith(p)) return true;
  return false;
}
const ocrOk = w => !!w && w.length >= ocrMin() && w.length <= 7 && (startCount(w) > 0 || kbHasPrefix(w)) && !BL.has(w);
function ocrSure(m, v) {      // bacaan Bridge tajam dan sepakat: jangan "dikoreksi" ke kata kamus lain walau 0 solve (mis. awalan baru dari update game)
  if (!v || v !== clean(m.prefix || '')) return false;
  const c = m.conf || 0, alts = (m.alts || []).length, mc = m.min_conf, ag = m.agree;
  if (mc != null) {
    const cMin = v.length <= 2 ? 0.75 : 0.65;
    if (c >= cMin && mc >= 0.86 && (!alts || (ag != null && ag >= 0.66))) return true;
    if (m.deep && ag != null && ag >= 0.83 && mc >= 0.78 && c >= 0.65) return true;
    return false;
  }
  const cMin = v.length <= 2 ? 0.84 : 0.90;
  return c >= cMin && !alts;
}
function blBypass(m, w) {      // bacaan tajam & jelas untuk awalan di blacklist: tetap tampilkan langsung (tanpa klik mouse) dan hitung kemunculan; bacaan buram/ragu tetap ditolak blacklist
  if (!w || !BL.has(w) || w.length < ocrMin() || w.length > 7) return false;
  if (ocrSure(m, w)) return true;
  return kbHasPrefix(w) && (m.conf || 0) >= 0.75 && (m.min_conf == null || m.min_conf >= 0.75);
}
function blHitSeen(v) {      // hitung kemunculan bersih awalan di blacklist (dedup 15 dtk agar 1 giliran = 1×); muncul > 3× (ke-4) otomatis dilepas ke Valid
  if (!v || !BL.has(v) || !adCanSpawn(v)) return false;
  const now = Date.now();
  if (BL_HIT_LAST.v === v && now - BL_HIT_LAST.t < 15000) return false;
  BL_HIT_LAST = { v, t: now };
  const n = (BL_HIT[v] || 0) + 1;
  if (n > 3) {
    BL.delete(v); delete BL_HIT[v]; blHitSave();
    VALIDM.add(v); CONF[v] = Math.max(CONF[v] || 0, 1);
    validSave(); confSave(); blSave();
    if ($('blModal') && $('blModal').style.display === 'flex') renderBl();
    toast(`“${v}” sudah muncul ${n}× — otomatis dilepas dari blacklist`);
    return true;
  }
  BL_HIT[v] = n; blHitSave();
  toast(`“${v}” di blacklist (${n}/4 — lepas otomatis setelah >3×)`);
  return false;
}
function linked(prev, w, unusedOnly = false) {      // ada kata kamus yang berawalan prev dan berakhiran w?
  if (!prev || !w) return false;
  let lo = 0, hi = WORDS.length; while (lo < hi) { const mid = (lo + hi) >> 1; if (WORDS[mid] < prev) lo = mid + 1; else hi = mid; }
  for (let i = lo; i < WORDS.length && WORDS[i].startsWith(prev); i++) { const x = WORDS[i]; if (x.length > Math.max(prev.length,w.length) && x.endsWith(w) && (!unusedOnly || !used.has(x))) return true; }
  return false;
}
function ocrLinkedAlternatives(m, first, prev) {
  if (!first || !prev || linked(prev,first)) return [];
  const fits = w => w.length >= ocrMin() && w.length <= 7 && !BL.has(w) && linked(prev,w,true);
  const alternatives = [...new Set((m.alts || []).map(clean))].filter(fits);
  if (alternatives.length) return alternatives;
  const variants = ocrCands(first).filter(w => w.length === first.length && !BL.has(w));
  const connected = variants.filter(fits);
  if (connected.length || prev.length < 3 || first.length < ocrMin() || first.length > 7) return connected;
  const extra = kbCands(prev).filter(c => !c.bad && !used.has(c.w));
  const matches = (candidate, suffix) => candidate.w.length > suffix.length && candidate.w.endsWith(suffix);
  if (extra.some(c => matches(c,first))) return [];
  return variants.filter(w => extra.some(c => matches(c,w)));
}
function pickOcr(m, prev) {      // prev = awalan scan sebelumnya. Bacaan yang ada di kamus/unggahan, tajam (ocrSure), atau nyambung dengan prev dipakai apa adanya; hanya bacaan ragu yang dikoreksi ke kamus
  const first = clean(m.prefix || ''), cands = [first, ...(m.alts || []).map(clean)].filter(Boolean);
  if (blBypass(m, first)) return first;
  const validLen = w => w.length >= ocrMin() && w.length <= 7 && !BL.has(w);
  const c = m.conf || 0, mc = m.min_conf, sure = ocrSure(m, first);
  if (prev && validLen(first) && !sure) {
    const connected = ocrLinkedAlternatives(m,first,prev);
    if (connected.length === 1) return connected[0];
    if (connected.length > 1) return m.deep ? first : '';
  }
  const known = !!first && validLen(first) && (startCount(first) > 0 || kbHasPrefix(first) || (CONF[first] || 0) > 0 || VALIDM.has(first));
  const clear = sure || (!(m.alts || []).length && c >= 0.75 && (mc == null || mc >= 0.75)) || c >= 0.9;
  if (validLen(first) && (sure || (known && (!prev || linked(prev, first) || clear)))) return first;
  const okDict = w => validLen(w) && startCount(w) > 0;
  const okAny = w => validLen(w) && (startCount(w) > 0 || kbHasPrefix(w));
  if (okDict(first)) {                              // Bridge juga membaca varian yang mirip (mis. G/S) dan varian itu lebih umum di kamus: pakai varian itu
    const vs = new Set(ocrCands(first)), alt = cands.slice(1).filter(w => w.length === first.length && vs.has(w) && okDict(w)).sort((x, y) => startCount(y) - startCount(x))[0];
    if (alt && startCount(alt) > startCount(first)) { toast(`OCR ragu “${first}”/“${alt}”, dipilih “${alt}”`); return alt; }
  }
  for (const w of cands) if (okAny(w)) return w;
  if (validLen(first) && prev && linked(prev, first) && c >= 0.65 && (mc == null || mc >= 0.65)) return first;
  let best = '', bn = 0;
  for (const base of cands.slice(0, 3)) for (const v of ocrCands(base)) { const n = okDict(v) ? startCount(v) : 0; if (n > bn) { bn = n; best = v; } }
  if (best) { toast(`Dikoreksi “${first}” → “${best}”`); return best; }
  if (BL.has(first)) { toast(`“${first}” ada di blacklist, scan lagi`); return ''; }
  return first;
}
const BRIDGE_LATEST = 22;
let SCANP_T = 0, pendingSamePrompt = null, ocrSearchFrame = 0, ocrGroupsDirty = false;
function scheduleOcrSearch(needGrp) {
  ocrGroupsDirty ||= needGrp;
  search(true);
  cancelAnimationFrame(ocrSearchFrame);
  ocrSearchFrame = requestAnimationFrame(() => {
    ocrSearchFrame = requestAnimationFrame(() => {
      if (ocrGroupsDirty) { ocrGroupsDirty = false; renderGroups(); }
      if (document.body.classList.contains('v-db')) dbScan((mode === 'end' ? $('b') : $('a')).value);
    });
  });
}
const SCAN_HUD = { on: false, rows: [], lastNewId: 0 };
let HUD_SEQ = 0;
let LAST_AO_PREFIX = { v: '', t: 0 };
let LAST_ELIM_TURN = { start: '', next: '', word: '', speaker: '', t: 0 };
function aoHasTurnWord(start, next, speaker = '') {
  const st = clean(start || ''), nx = clean(next || '');
  if (!st) return false;
  if (LAST_ELIM_TURN.start === st && Date.now() - LAST_ELIM_TURN.t < 4000 &&
      (!nx || !LAST_ELIM_TURN.next || LAST_ELIM_TURN.next === nx) &&
      (!speaker || !LAST_ELIM_TURN.speaker || LAST_ELIM_TURN.speaker === speaker)) return true;
  const log = AD.log || [], back = Math.max(0, log.length - 3);
  for (let i = log.length - 1; i >= back; i--) {
    const e = log[i];
    if (e && e.w && (e.t === st || (nx && e.t === nx)) && e.w.startsWith(st) && (!nx || e.w.endsWith(nx))) return true;
  }
  return false;
}
const hudOtherOwner = o => o === 'kamu' ? 'lawan' : o === 'lawan' ? 'kamu' : '';
function hudNextOwner(prev) {
  if (prev && prev.owner) return hudOtherOwner(prev.owner);
  return AO_STATE.owner || '';
}
const SCAN_HUD_POS_KEY = 'wh_scanhud_pos_v1';
function scanHudLoadPos() {
  try {
    let p = lsGet(SCAN_HUD_POS_KEY, null);
    if (typeof p === 'string') p = JSON.parse(p);
    if (!p || !Number.isFinite(p.x)) return null;
    if (Number.isFinite(p.b)) return { x: p.x, b: p.b };
    if (Number.isFinite(p.y)) return { x: p.x, y: p.y };
    return null;
  } catch (e) { return null; }
}
let SCAN_HUD_POS = scanHudLoadPos();
function scanHudApplyPos(el) {
  if (!el || el._hudDragging) return;
  if (!SCAN_HUD_POS) SCAN_HUD_POS = scanHudLoadPos();
  if (!SCAN_HUD_POS) return;
  const r = el.getBoundingClientRect();
  const w = r.width || Math.min(224, window.innerWidth - 24);
  const h = r.height || 86;
  const x = Math.max(8, Math.min(window.innerWidth - w - 8, Math.round(SCAN_HUD_POS.x)));
  const rawB = Number.isFinite(SCAN_HUD_POS.b) ? SCAN_HUD_POS.b : (window.innerHeight - SCAN_HUD_POS.y - h);
  const b = Math.max(8, Math.min(window.innerHeight - h - 8, Math.round(rawB)));
  el.style.left = x + 'px';
  el.style.bottom = b + 'px';
  el.style.top = 'auto';
  el.style.transform = 'none';
  toastAvoidHud();
}
function scanHudBindDrag(el) {
  if (!el || el._hudDragBound) return;
  el._hudDragBound = true;
  let holdT = 0, down = false, dragging = false, pid = null, sx = 0, sy = 0, ox = 0, oy = 0, lx = 0, lb = 0;
  const beginDrag = () => {
    if (dragging) return;
    clearTimeout(holdT); holdT = 0;
    const r = el.getBoundingClientRect();
    dragging = true;
    el._hudDragging = true;
    ox = sx - r.left; oy = sy - r.bottom;
    lx = Math.round(r.left); lb = Math.round(window.innerHeight - r.bottom);
    el.classList.add('dragging');
    el.style.left = lx + 'px';
    el.style.bottom = lb + 'px';
    el.style.top = 'auto';
    el.style.transform = 'none';
    if (pid != null) { try { el.setPointerCapture(pid); } catch (err) { } }
  };
  const stopDrag = (save) => {
    clearTimeout(holdT); holdT = 0;
    down = false;
    if (!dragging) { pid = null; return; }
    dragging = false;
    el._hudDragging = false;
    el.classList.remove('dragging');
    if (pid != null) { try { el.releasePointerCapture(pid); } catch (e) { } pid = null; }
    if (save) {
      SCAN_HUD_POS = { x: lx, b: lb };
      lsSet(SCAN_HUD_POS_KEY, SCAN_HUD_POS);
    }
    toastAvoidHud();
  };
  el.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    e.preventDefault();
    down = true;
    sx = e.clientX; sy = e.clientY; pid = e.pointerId;
    clearTimeout(holdT);
    holdT = setTimeout(beginDrag, 160);
  });
  el.addEventListener('pointermove', e => {
    if (!down) return;
    if (!dragging) {
      if (Math.hypot(e.clientX - sx, e.clientY - sy) >= 4) beginDrag();
      else return;
    }
    const r = el.getBoundingClientRect();
    lx = Math.max(8, Math.min(window.innerWidth - r.width - 8, Math.round(e.clientX - ox)));
    const newBottom = e.clientY - oy;
    lb = Math.max(8, Math.min(window.innerHeight - r.height - 8, Math.round(window.innerHeight - newBottom)));
    el.style.left = lx + 'px';
    el.style.bottom = lb + 'px';
    el.style.top = 'auto';
    el.style.transform = 'none';
  });
  el.addEventListener('pointerup', () => stopDrag(true));
  el.addEventListener('pointercancel', () => stopDrag(false));
  window.addEventListener('resize', () => { const curEl = $('scanHud'); if (curEl && curEl.classList.contains('on')) scanHudApplyPos(curEl); });
}
function scanHudRender() {
  let bg = $('scanHudBackdrop');
  if (!bg) { bg = document.createElement('div'); bg.id = 'scanHudBackdrop'; document.body.appendChild(bg); }
  let el = $('scanHud');
  if (!el) { el = document.createElement('div'); el.id = 'scanHud'; document.body.appendChild(el); }
  else if (el.parentElement !== document.body) document.body.appendChild(el);
  scanHudBindDrag(el);
  const active = BR_AO && SCAN_HUD.on && SCAN_HUD.rows.length > 0;
  bg.classList.toggle('on', active);
  if (!active) { el.classList.remove('on'); el.innerHTML = ''; return; }
  const n = SCAN_HUD.rows.length;
  const cur = SCAN_HUD.rows[n - 1], prev = n >= 2 ? SCAN_HUD.rows[n - 2] : null;
  if (cur && !cur.word && !cur.owner && AO_STATE.owner) cur.owner = AO_STATE.owner;
  el.innerHTML = SCAN_HUD.rows.map((r, i) => {
    const age = n - 1 - i;
    const ageCls = age === 1 ? ' age-1' : age >= 2 ? ' age-2' : '';
    const entCls = r.id === SCAN_HUD.lastNewId ? ' enter' : '';
    const who = r.owner === 'kamu' ? 'Aku' : r.owner === 'lawan' ? 'Lawan' : 'Giliran';
    const whoCls = r.owner === 'kamu' ? ' me' : r.owner === 'lawan' ? ' opp' : '';
    let valCls = 'pre', valHtml = esc(r.prefix || '—'), spin = '';
    if (r.waiting) {
      valCls = 'wait';
      valHtml = 'Menunggu…';
    } else if (r.scanning) {
      valCls = 'busy';
      valHtml = r.ban ? 'Memindai ban…' : 'Memindai…';
    } else if (r.word) {
      valCls = 'word' + (r.owner === 'lawan' ? ' opp' : '');
      if (r.prefix && r.word.startsWith(r.prefix)) valHtml = `<b>${esc(r.prefix)}</b>${esc(r.word.slice(r.prefix.length))}`;
      else valHtml = esc(r.word);
    } else if (r.owner === 'lawan') {
      valCls = 'pre opp';
    }
    return `<div class="hud-r${ageCls}${entCls}"><span class="hud-val ${valCls}">${spin}<span class="hud-t">${valHtml}</span></span><span class="hud-turn${whoCls}">${who}</span></div>`;
  }).join('');
  SCAN_HUD.lastNewId = 0;
  el.classList.add('on');
  scanHudApplyPos(el);
}
function scanHudStart(what, isManual = false) {
  if (!BR_AO) return;
  clearTimeout(SCANP_T);
  SCAN_HUD.on = true;
  const cur = SCAN_HUD.rows[SCAN_HUD.rows.length - 1];
  if (!isManual && BR_AO_PRE && cur && !cur.word && !cur.waiting && cur.prefix && (!AO_STATE.owner || cur.owner === AO_STATE.owner)) return;
  const sameTurnRescan = isManual && BR_AO_PRE && cur && !cur.word && !cur.waiting && cur.prefix && (!AO_STATE.owner || cur.owner === AO_STATE.owner);
  if (cur && (cur.waiting || cur.scanning || sameTurnRescan)) {
    cur.waiting = false; cur.scanning = true; cur.ban = (what === 'ban');
  } else {
    const id = ++HUD_SEQ;
    SCAN_HUD.rows.push({ id, owner: hudNextOwner(cur), prefix: '', word: '', scanning: true, waiting: false, ban: what === 'ban' });
    if (SCAN_HUD.rows.length > 3) SCAN_HUD.rows = SCAN_HUD.rows.slice(-3);
    SCAN_HUD.lastNewId = id;
  }
  scanHudRender();
  SCANP_T = setTimeout(() => {
    const last = SCAN_HUD.rows[SCAN_HUD.rows.length - 1];
    if (last && last.scanning) {
      last.scanning = false;
      if (!last.prefix && !last.word) last.waiting = true;
      scanHudRender();
    }
  }, 6000);
}
function scanHudPrefix(v, isManual = false) {
  if (!BR_AO) return;
  clearTimeout(SCANP_T);
  if (!v) return;
  SCAN_HUD.on = true;
  const cur = SCAN_HUD.rows[SCAN_HUD.rows.length - 1];
  const prev = SCAN_HUD.rows.length >= 2 ? SCAN_HUD.rows[SCAN_HUD.rows.length - 2] : null;
  const sameTurnRescan = isManual && BR_AO_PRE && cur && !cur.word && !cur.waiting && cur.prefix && (!AO_STATE.owner || cur.owner === AO_STATE.owner);
  if (!isManual && cur && cur.scanning && !cur.prefix && !cur.word && prev && !prev.word && prev.prefix === v) {
    SCAN_HUD.rows.pop();
  } else if (cur && (cur.scanning || cur.waiting || sameTurnRescan)) {
    cur.scanning = false; cur.waiting = false; cur.ban = false; cur.prefix = v; cur.createdAt = Date.now();
  } else if (cur && !cur.word && cur.prefix === v) {
    // same active prefix
  } else {
    const id = ++HUD_SEQ;
    SCAN_HUD.rows.push({ id, owner: hudNextOwner(cur), prefix: v, word: '', scanning: false, waiting: false, ban: false, createdAt: Date.now() });
    if (SCAN_HUD.rows.length > 3) SCAN_HUD.rows = SCAN_HUD.rows.slice(-3);
    SCAN_HUD.lastNewId = id;
  }
  scanHudRender();
}
function scanHudWord(w, startHint = '', speaker = '') {
  if (!BR_AO || !w) return;
  SCAN_HUD.on = true;
  const st = clean(startHint || '');
  const existing = SCAN_HUD.rows.find(r => r.word === w || (st && r.prefix === st && r.word && r.word.startsWith(st) && (!speaker || !r.owner || r.owner === speaker)));
  if (existing) {
    if (speaker && existing.owner !== speaker) {
      existing.owner = speaker;
      const idx = SCAN_HUD.rows.indexOf(existing);
      if (idx >= 0 && idx + 1 < SCAN_HUD.rows.length) SCAN_HUD.rows[idx + 1].owner = hudOtherOwner(speaker);
    }
    scanHudRender();
    return;
  }
  let target = null;
  for (let i = SCAN_HUD.rows.length - 1; i >= 0; i--) {
    const r = SCAN_HUD.rows[i];
    if (!r.word && (
      (!r.waiting && (!st ? (!r.prefix || w.startsWith(r.prefix)) : (r.prefix === st || (!r.prefix && r.scanning)))) ||
      (r.waiting && speaker && r.owner === speaker)
    )) {
      target = r; break;
    }
  }
  if (target) {
    target.word = w;
    target.scanning = false;
    target.waiting = false;
    if (!target.prefix && st) target.prefix = st;
    if (speaker) target.owner = speaker;
    const idx = SCAN_HUD.rows.indexOf(target);
    if (idx >= 0 && idx + 1 < SCAN_HUD.rows.length && target.owner) {
      SCAN_HUD.rows[idx + 1].owner = hudOtherOwner(target.owner);
    }
  } else {
    const id = ++HUD_SEQ;
    const last = SCAN_HUD.rows[SCAN_HUD.rows.length - 1];
    // Jika awalan giliran baru sudah masuk duluan (karena pemantau awalan cepat), sisipkan kata giliran sebelumnya tepat DI ATAS baris aktif
    if (last && !last.word && !last.waiting && last.prefix && (!st || last.prefix !== st) && !w.startsWith(last.prefix)) {
      const prevRow = SCAN_HUD.rows.length >= 2 ? SCAN_HUD.rows[SCAN_HUD.rows.length - 2] : null;
      const own = speaker || (prevRow && prevRow.owner ? hudOtherOwner(prevRow.owner) : hudOtherOwner(last.owner));
      target = { id, owner: own, prefix: st, word: w, scanning: false, waiting: false, ban: false };
      SCAN_HUD.rows.splice(SCAN_HUD.rows.length - 1, 0, target);
      if (own) last.owner = hudOtherOwner(own);
    } else {
      if (last && last.waiting) SCAN_HUD.rows.pop();
      const prev = SCAN_HUD.rows[SCAN_HUD.rows.length - 1];
      target = { id, owner: speaker || hudNextOwner(prev), prefix: st, word: w, scanning: false, waiting: false, ban: false };
      SCAN_HUD.rows.push(target);
    }
  }
  const tail = SCAN_HUD.rows[SCAN_HUD.rows.length - 1];
  if (tail === target && target.owner) {
    const nid = ++HUD_SEQ;
    SCAN_HUD.rows.push({ id: nid, owner: hudOtherOwner(target.owner), prefix: '', word: '', scanning: false, waiting: true, ban: false });
    SCAN_HUD.lastNewId = nid;
  }
  // Pastikan urutan giliran tidak pernah kembar pada baris aktif
  if (SCAN_HUD.rows.length >= 2) {
    const a = SCAN_HUD.rows[SCAN_HUD.rows.length - 2], b = SCAN_HUD.rows[SCAN_HUD.rows.length - 1];
    if (a.owner && b.owner === a.owner && !b.word) b.owner = hudOtherOwner(a.owner);
  }
  if (SCAN_HUD.rows.length > 3) SCAN_HUD.rows = SCAN_HUD.rows.slice(-3);
  scanHudRender();
}
function scanHudReset() {
  clearTimeout(SCANP_T);
  SCAN_HUD.on = false; SCAN_HUD.rows = []; SCAN_HUD.lastNewId = 0;
  scanHudRender();
}
function scanPill(what, text, ms) {
  const h = $('toast');
  let pill = $('scanPill');
  if (!what) {
    clearTimeout(SCANP_T);
    if (pill) { pill.dataset.what = ''; pill.classList.remove('on'); toastLayout(); }
    const last = SCAN_HUD.rows[SCAN_HUD.rows.length - 1];
    if (last && last.scanning) {
      last.scanning = false;
      if (!last.prefix && !last.word) SCAN_HUD.rows.pop();
      scanHudRender();
    }
    return;
  }
  if (BR_AO && what !== 'work') {
    if (pill && pill.classList.contains('on')) { pill.dataset.what = ''; pill.classList.remove('on'); toastLayout(); }
    scanHudStart(what, true);
    return;
  }
  if (!pill) { pill = document.createElement('div'); pill.id = 'scanPill'; pill.className = 'tst'; h.appendChild(pill); }
  if (pill.dataset.what === what && pill.classList.contains('on')) return;
  clearTimeout(SCANP_T);
  pill.dataset.what = what;
  pill.innerHTML = '<span class="spin"></span>' + (text || (what === 'ban' ? 'Memindai ban…' : 'Memindai awalan…'));
  h.appendChild(pill); pill.classList.add('on'); toastLayout();
  SCANP_T = setTimeout(() => { pill.dataset.what = ''; pill.classList.remove('on'); toastLayout(); }, ms || 30000);
}
function onBridgeMsg(m) {
  {
    if (m.type === 'desktop_input_key') { desktopInputKey(m); return; }
    if (m.type === 'scanning') {
      if (m.what === 'ocr') {
        scanQuietAfter = performance.now() + 650;
        clearTimeout(scanRankTimer);
        cancelWarm();
        pendingSamePrompt = null;
        if (Number.isInteger(m.scan_id)) {
          activeOcrScan = m.scan_id;
          OCR_FIX = null;
        }
        cancelAnimationFrame(ocrSearchFrame);
      }
      scanPill(m.what);
      return;
    }
    if (m.type === 'ban_result' || m.type === 'toast' || m.type === 'custom_words' || m.type === 'dict_reload') scanPill(null);
    if (m.type === 'version') {
      window.BRV = +m.version || 0;
      brSyncDiscordDict(true);
      renderBridgeTooltip();
      if (!DESKTOP_WINDOW && BRV < BRIDGE_LATEST && !window.__brOld) { window.__brOld = 1; toast('Jalankan ulang Bridge untuk mendapat pembaruan.'); }
      const need = BRV < BRIDGE_LATEST, why = t => { try { console.warn('[Bridge update]', t); } catch (e) { } if (need) toast('Pembaruan Bridge gagal: ' + t); };      // kalau Bridge usang tapi pembaruan tidak jalan, alasannya ditampilkan (tidak diam-diam)
      if (need && !m.updatable) why('Bridge ini tidak bisa diperbarui (folder berisi index.html, atau versinya terlalu lama). Unduh ulang paketnya.');
      if (m.updatable) {      // pengecekan pembaruan Bridge; ditunda sampai koneksi cloud siap (tab baru dari start.bat sering tersambung sebelum login selesai)
        let tries = 0; const tryUpd = () => {
          if (!(window.WH_CLOUD && WH_CLOUD.fetchBridgeUpdate)) { if (++tries < 40) setTimeout(tryUpd, 1500); else why('koneksi akun belum siap, muat ulang situs'); return; }
          WH_CLOUD.fetchBridgeUpdate().then(u => {
            if (!u) return why('update.json tidak terbaca dari akun (belum diunggah, atau tidak bisa diakses)');
            if (+u.version <= +m.version) return why('update.json di akun masih v' + u.version + ', Bridge sudah v' + m.version);
            if (!(ws && ws.readyState === 1)) return why('koneksi ke Bridge terputus');
            toast('Memperbarui Bridge…'); ws.send(JSON.stringify({ type: 'update', version: +u.version, code: u.code, sig: u.sig }));
          }).catch(e => why((e && e.message) || 'gagal mengunduh update.json'));
        }; tryUpd();
      }
      return;
    }
    if (m.type === 'ocr_repeat_verified') {
      const pending = pendingSamePrompt;
      if (!pending || pending.id !== m.scan_id) return;
      pendingSamePrompt = null;
      const v = clean(m.prefix || '');
      if (mode === 'end' || pending.entry !== AD.log.at(-1) || $('a').value !== v || pending.prefix !== v) return;
      const word = samePromptCandidate(v,m);
      if (!word) return;
      blHitSeen(v); confSeen(v); adSeen(v,word,m); rndTick(v); infScan(v,word);
      return;
    }
    if (m.type === 'ocr_result') {
      LAST_MANUAL_SCAN = Date.now();
      if (Number.isInteger(m.scan_id) && activeOcrScan !== null && m.scan_id !== activeOcrScan) return;
      const received = performance.now();
      scanQuietAfter = performance.now() + 450;
      const prevAt = mode === 'end' ? '' : INF.prev, BR = window.BRV || 0, rawFirst = clean(m.prefix || '');
      const canReread = !m.deep && !m.replace && BR >= 6;
      const rawLinked = prevAt && linked(prevAt,rawFirst);
      const seenClear = rawFirst && !BL.has(rawFirst) && ((CONF[rawFirst] || 0) > 0 || VALIDM.has(rawFirst)) && (m.conf || 0) >= 0.75 && (m.min_conf == null || m.min_conf >= 0.75);
      const rawBl = !!rawFirst && BL.has(rawFirst);
      const unsupported = rawFirst && !ocrOk(rawFirst) && !seenClear && !rawLinked;
      const previous = AD.log.at(-1);
      const confusable = prevAt && prevAt !== rawFirst && prevAt.length === rawFirst.length &&
        previous === committedOcr?.entry && !previous.w && !rawLinked && ocrCands(prevAt).includes(rawFirst);
      const disputed = confusable && Date.now() - previous.scannedAt < 2500 &&
        !ocrOk(prevAt) && !ocrOk(rawFirst);
      const context = (m.replace ? INF.beforePrev : m.deep && OCR_FIX ? OCR_FIX.p : prevAt) || '';
      const vFast = pickOcr(m, context);
      const verifiedAlternative = vFast && vFast !== rawFirst && (m.alts || []).some(w => clean(w) === vFast) &&
        (m.conf ?? 0) >= .75 && (m.min_conf ?? 0) >= .60 && prevAt && linked(prevAt,vFast,true);
      if (canReread && (disputed || !vFast || (rawBl && !blBypass(m, rawFirst)) ||
          (unsupported && !verifiedAlternative && (!ocrSure(m,rawFirst) || ocrLinkedAlternatives(m,rawFirst,prevAt).length)))) {
        QRD = { v: rawFirst, t: Date.now() };
        scanPill('ocr');
        send({type:'ocr_deep',silent:true,scan_id:m.scan_id}); return;
      }
      scanPill(null);
      let v = vFast;
      if (!m.deep) QRD = { v: rawFirst, t: Date.now() };
      else if (QRD.v && Date.now() - QRD.t < 15000 && dropsDup(QRD.v, v) && (m.alts || []).map(clean).includes(QRD.v)) v = QRD.v;      // bacaan cepat huruf kembar (ii) dan baca ulang teliti juga menyebutnya sebagai alternatif: pakai ii, bukan i
      if (!m.deep && !m.replace && BR >= 6 && !ocrOk(v) && !ocrSure(m, v) && !blBypass(m, v) && !seenClear && !(prevAt && linked(prevAt, v))) { send({type:'ocr_deep',scan_id:m.scan_id}); toast('Membaca ulang lebih teliti…'); return; }       // hasil cepat tidak bisa dipakai: tunggu baca ulang
      if (!v) return;
      if (mode !== 'end' && v.length > MAXLEN[GM] && !(m.deep && OCR_FIX && Date.now() - OCR_FIX.t < 15000 && OCR_FIX.v.length > MAXLEN[GM])) toast(`Ini ${v.length} huruf, ganti mode (Alt+${Math.min(Math.max(v.length, 5), 7)})`);
      if (m.replace && mode !== 'end') {                                                                                     // layar selesai berganti sesaat setelah scan: ganti catatan scan lama, bukan tambah scan ganda
        if (Number.isInteger(m.scan_id) && (committedOcr?.id !== m.scan_id || committedOcr.entry !== AD.log.at(-1))) return;
        const original = Number.isInteger(m.scan_id) ? committedOcr.entry.t : m.replace;
        if (v && v !== original && AD.log.at(-1)?.t === original) {
          ocrCorrect(original,v,m); toast(`Layar berganti: ${original} → ${v}`);
        }
        return;
      }
      if (m.deep && OCR_FIX && Date.now() - OCR_FIX.t < 15000) {                                                             // koreksi diam-diam bacaan yang tadi kurang yakin
        const old = OCR_FIX.v, fp = OCR_FIX.p; OCR_FIX = null;
        if (AD.log.at(-1) === committedOcr?.entry && AD.log.at(-1)?.t === old && v !== old && ocrOk(v) && fp && linked(fp, v) && !(dropsDup(old, v) && linked(fp, old))) { ocrCorrect(old,v,m); toast(`Dikoreksi: ${old} → ${v}`); }      // koreksi diam-diam hanya bila hasil baca ulang nyambung dengan awalan sebelumnya
        return;
      }
      if (prevAt && prevAt !== v && previous === committedOcr?.entry && !previous.w &&
          ocrCands(prevAt).includes(v) && v.length === prevAt.length && INF.beforePrev &&
          !linked(prevAt,v) && !linked(INF.beforePrev,prevAt) && linked(INF.beforePrev,v,true)) {
        ocrCorrect(prevAt,v,m);
        committedOcr = {id:m.scan_id,entry:previous};
        return;
      }
      AOS = mode === 'end' ? null : { a: v };
      const aoRescanReplace = mode !== 'end' && BR_AO_PRE && prevAt && prevAt !== v &&
        prevAt === LAST_AO_PREFIX.v && Date.now() - LAST_AO_PREFIX.t < 8000 &&
        previous && previous.t === prevAt && !previous.w;
      scanHudPrefix(v, true);
      if (aoRescanReplace) {
        LAST_AO_PREFIX = { v, t: Date.now() };
        ocrCorrect(prevAt, v, m);
        committedOcr = { id: m.scan_id, entry: previous };
        return;
      }
      let needGrp = false;
      if (mode === 'end') $('b').value = v;
      else {
        const dupAo = v === LAST_AO_PREFIX.v && Date.now() - LAST_AO_PREFIX.t < 2500;
        $('a').value = v;
        if (!dupAo) {
          const pickedLoop = adSelfLoop(v);
          if (!m.deep) pendingSamePrompt = null;
          if (v !== prevAt || pickedLoop) {
            if (adSeen(v,'',m)) {
              committedOcr = {id:m.scan_id,entry:AD.log.at(-1)};
              blHitSeen(v); confSeen(v); rndTick(v); infScan(v); needGrp = true;
            }
          } else if (m.repeat_pending && v === rawFirst) {
            pendingSamePrompt = {id:m.scan_id,prefix:v,entry:AD.log.at(-1)};
          }
        }
      }
      scheduleOcrSearch(needGrp);
      if (DESKTOP_WINDOW && Number.isInteger(m.scan_id)) requestAnimationFrame(() => {
        if (m.scan_id === activeOcrScan && ws?.readyState === 1) send({type:'ocr_display_timing',scan_id:m.scan_id,elapsed_ms:Math.round(performance.now() - received)});
      });
      if (!m.deep && BR >= 12 && !ocrSure(m, v) && m.conf != null && (m.conf < 0.85 || m.min_conf < 0.82) && mode !== 'end') { OCR_FIX = { v, t: Date.now(), p: prevAt }; send({type:'ocr_deep',silent:true,scan_id:m.scan_id}); }   // kurang yakin: periksa ulang di latar belakang, tanpa menunda hasil
    } else if (m.type === 'hotkeys') {
      const was = OCR_PEND; OCR_PEND = false; clearTimeout(OCR_T);
      OCR = Object.assign({}, OCR, { scan: m.scan, region: m.region }, m.scan_ban ? { scan_ban: m.scan_ban, region_ban: m.region_ban } : {}, m.cmd ? { cmd: m.cmd } : {}, m.cmd_pin ? { cmd_pin: m.cmd_pin } : {}, m.cmd_focus ? { cmd_focus: m.cmd_focus } : {}); lsSet('wh_ocrkeys_v1', OCR);
      if (m.ok === false && m.error) toast(m.error); else if (was) toast('Shortcut OCR disimpan');
      applyShortcutTitles(); if ($('scModal').style.display === 'flex') renderShortcuts();
    } else if (m.type === 'bridge_opts') {
      if (typeof m.only_roblox === 'boolean') { BR_ONLY_RBX = m.only_roblox; brOnlyRbxRender(); }
      if (typeof m.hide_capture === 'boolean') {
        BR_HIDE_CAP = m.hide_capture;
        brHideCapRender();
        setDesktopWindowOption({ hideCapture: BR_HIDE_CAP }).catch(() => toast('Pengaturan share screen gagal diubah'));
      }
      if (typeof m.always_on === 'boolean') { BR_AO = m.always_on; AO_STATE.enabled = BR_AO; if (!BR_AO) scanHudReset(); }
      if (typeof m.always_on_prefix === 'boolean') { BR_AO_PRE = m.always_on_prefix; }
      brAoRender(); aoHeaderRender();
    } else if (m.type === 'always_on_state') {
      if (typeof m.enabled === 'boolean') { BR_AO = m.enabled; AO_STATE.enabled = m.enabled; if (!BR_AO) scanHudReset(); }
      if (typeof m.auto_prefix === 'boolean') BR_AO_PRE = m.auto_prefix;
      if (typeof m.owner === 'string') { AO_STATE.owner = m.owner; }
      if (typeof m.last_word === 'string') AO_STATE.last_word = m.last_word;
      if (m.need_dict && !window.__aoDictSent) {
        const pushDict = () => {
          if (window.__aoDictSent || !(ws && ws.readyState === 1)) return;
          if (Array.isArray(WORDS) && WORDS.length > 0) { window.__aoDictSent = true; send({ type: 'ao_dict', text: WORDS.join('\n') }); }
          else setTimeout(pushDict, 1500);
        };
        pushDict();
      }
      brAoRender(); aoHeaderRender();
    } else if (m.type === 'always_on_word') {
      const w = clean(m.word || ''), st = clean(m.start || ''), nx = clean(m.next || '');
      if (w && w.length >= 3) {
        aoMarkFirst(m.speaker);
        AO_STATE.last_word = w;
        aoHeaderRender();
        const dupTurn = st && aoHasTurnWord(st, nx, m.speaker || '') && !used.has(w);
        if (!dupTurn) {
          const isNew = !used.has(w);
          if (isNew) used.add(w);
          if (st && Array.isArray(INF.ev) && INF.ev.length) {
            INF.ev = INF.ev.filter(e => !(e.p === st && ((nx && e.v === nx) || (e.set && e.set.includes(w)))));
          }
          if (st) LAST_ELIM_TURN = { start: st, next: nx, word: w, speaker: m.speaker || '', t: Date.now() };
          const wImg = typeof m.img === 'string' && m.img.startsWith('data:image/jpeg;base64,') && m.img.length < 150000 ? m.img : '';
          aoFindOrPushLog(st, w, null, nx, wImg);
          if (!WSET.has(w)) oodRecord(w, true);
          adSave();
          scanHudWord(w, st, m.speaker || '');
          if (isNew) usedChanged(true, w);
          if ($('msModal').style.display === 'flex' && !MSEDIT && !MS_INBOX_ID) msAoUnkRender();
        }
      }
    } else if (m.type === 'always_on_unconfirmed') {
      const st = clean(m.start || ''), nx = clean(m.next || ''), pv = clean(m.preview || '');
      aoMarkFirst(m.speaker);
      const validImg = typeof m.img === 'string' && m.img.startsWith('data:image/jpeg;base64,') && m.img.length < 150000 ? m.img : '';
      if (st && !aoHasTurnWord(st, nx)) {
        aoFindOrPushLog(st, '', { preview: pv, next: nx, speaker: m.speaker || '', img: validImg }, nx);
        adSave();
        if ($('msModal').style.display === 'flex' && !MSEDIT && !MS_INBOX_ID) msAoUnkRender();
      }
    } else if (m.type === 'always_on_scanning') {
      if (BR_AO_PRE && Date.now() - LAST_MANUAL_SCAN > 500 && mode !== 'end') scanHudStart('ocr');
    } else if (m.type === 'always_on_prefix') {
      const rawV = clean(m.prefix || '');
      let v = rawV;
      const prevAt = mode === 'end' ? '' : INF.prev;
      const rawLinked = !!(prevAt && v && linked(prevAt, v));
      if (v && v.length >= ocrMin() && startCount(v) === 0 && !kbHasPrefix(v) && !VALIDM.has(v) && !(CONF[v] > 0) && !rawLinked) {
        const isCg = c => c.replace(/g/g, 'c') === v.replace(/g/g, 'c');
        const allCands = ocrCands(v).filter(c => c.length === v.length && c.length >= ocrMin() && c.length <= 7 && !BL.has(c) && startCount(c) >= (isCg(c) ? 1 : 3));
        const linkedCands = prevAt ? allCands.filter(c => linked(prevAt, c)) : [];
        let best = '';
        if (linkedCands.length === 1) best = linkedCands[0];
        else if (linkedCands.length > 1) {
          const cgLinked = linkedCands.filter(isCg);
          if (cgLinked.length === 1) best = cgLinked[0];
        } else {
          const cgStrong = allCands.filter(c => isCg(c) && startCount(c) >= 2);
          if (cgStrong.length === 1) best = cgStrong[0];
        }
        if (best) { v = best; toast(`Dikoreksi: ${rawV} → ${best}`); }
      }
      const staleInFlight = Date.now() - LAST_MANUAL_SCAN < 350 && v === LAST_AO_PREFIX.v;
      if (BR_AO_PRE && v && !staleInFlight && mode !== 'end') {
        const dupAoPre = v === LAST_AO_PREFIX.v && Date.now() - LAST_AO_PREFIX.t < 2500;
        if (!dupAoPre || ($('a') && $('a').value !== v)) scanHudPrefix(v);
        if ($('a') && $('a').value !== v) {
          const lastLog = AD.log && AD.log.at(-1);
          const dupLog = lastLog && lastLog.t === v && Date.now() - (lastLog.scannedAt || 0) < 2500;
          LAST_AO_PREFIX = { v, t: Date.now() };
          AOS = { a: v };
          $('a').value = v;
          if (!dupLog && !adIsDup(v)) { blHitSeen(v); confSeen(v); adSeen(v); rndTick(v); infScan(v); }
          if (document.body.classList.contains('v-db')) dbScan(v);
          scheduleOcrSearch(true);
        }
      }
    } else if (m.type === 'areas') {
      arTrack(m); BRAREAS = m;
      if ($('brModal').style.display === 'flex') {
        brAreasRender();
        refreshBridgePreview();
      }
    } else if (m.type === 'area_preview') {
      if ($('brModal').style.display !== 'flex' || m.kind !== bridgeAreaTab) return;
      const preview = m.preview;
      const isRect = rect => rect && ['left', 'top', 'width', 'height'].every(key => Number.isFinite(rect[key])) && rect.width > 0 && rect.height > 0;
      bridgeScreenPreview = preview && isRect(preview.screen) && isRect(preview.region) &&
        typeof preview.image === 'string' && /^data:image\/jpeg;base64,[A-Za-z0-9+/=]{1,300000}$/.test(preview.image) ? preview : null;
      brAreasRender();
    } else if (m.type === 'ban_area') {
      BAN_AREA = !!m.set; if ($('banModal').style.display === 'flex') banRender();
    } else if (m.type === 'ban_result') {
      const fx = banFixList([...(m.you || []), ...(m.opp || [])]), nYou = (m.you || []).length;
      const fixed = { me: banFixList(m.you || []), opp: banFixList(m.opp || []) };
      BAN.me = fixed.me.list.slice(0, BAN_SLOTS); BAN.opp = fixed.opp.list.slice(0, BAN_SLOTS);
      scannedBanPlayer = msOppNorm(AD.player);
      banChanged(); if ($('banModal').style.display === 'flex') banRender();
      const dropped = fixed.me.dropped.concat(fixed.opp.dropped);
      { const L = Math.max(0, ...BAN.me.concat(BAN.opp).map(x => (x || '').length)); toast(L > MAXLEN[GM] ? `Ada ban ${L} huruf, ganti mode (Alt+${Math.min(Math.max(L, 5), 7)})` : ((exp => exp && (BAN.me.length < exp || BAN.opp.length < exp) ? `Ban terbaca: kamu ${BAN.me.length} dari ${exp}, lawan ${BAN.opp.length} dari ${exp}. Area ban mungkin terpotong` : `Ban terbaca: kamu ${BAN.me.length}, lawan ${BAN.opp.length}`)(rk() && LEN >= 6 ? LEN + 1 : 0)) + (dropped.length ? ` (dibuang ${dropped.length})` : '')); }      // Legend (6 huruf) punya 7 ban per sisi, Mythic (7 huruf) punya 8
    } else if (m.type === 'dict_reload') {
      if (CLOUD) return;
      loadBase().then(() => { if (!m.silent) toast((m.count || BASE.length).toLocaleString('id-ID') + ' kata'); });
    } else if (m.type === 'custom_words') {
      if (CLOUD) return;
      const had = CUSTOM.length, changed = JSON.stringify(CUSTOM) !== JSON.stringify(m.words || []);
      CUSTOM = m.words || [];
      if (BASE.length && changed) rebuild();
      if (changed && CUSTOM.length > had && BASE.length) toast('Kata tersimpan');
    } else if (m.type === 'cmd_preview') {
      const res = cmdPreviewPayload(m.q || '');
      if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'cmd_preview_res', id: m.id || 0, ...res }));
    } else if (m.type === 'cmd_exec') {
      cmdExec(m.q || '', true);
    } else if (m.type === 'cmd_bot_paste') {
      if (!openBotPaste(typeof m.text === 'string' ? m.text.trim() : '', true)) toast('Hasil bot tidak dikenali');
    } else if (m.type === 'match_notes_closed') {
      NOTE_PIN_ON = false; matchNoteSync(false);
    } else if (m.type === 'toast') toast(m.message);
  }
}
function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); else toast('Bridge belum jalan'); }
function scan() {
  pendingSamePrompt = null;
  if (ws?.readyState !== 1) return toast('Bridge belum jalan');
  send({type:'trigger_ocr'});
  scanPill('ocr');
}
function reselect() { send({ type: 'reselect_region' }); }
if (DESKTOP_WINDOW) {
  fetch('/api/app-release', { cache: 'no-store' })
    .then(response => response.ok ? response.json() : null)
    .then(release => {
      if (!release?.version) return;
      runningAppVersion = release.version;
      renderBridgeTooltip();
    })
    .catch(() => {});
}
connect();
function discFade() { document.querySelectorAll('.dfilters,.dtools').forEach(e => { e.onscroll = discFade; e.style.setProperty('--ml', e.scrollLeft > 2 ? '56px' : '0px'); e.style.setProperty('--mr', e.scrollLeft + e.clientWidth < e.scrollWidth - 2 ? '56px' : '0px'); }); }
document.addEventListener('scroll', e => { if (e.target.classList && e.target.matches('.dfilters,.dtools')) discFade(); }, true);
addEventListener('resize', discFade);
// ---- tombol Back browser menutup popup (satu lapis), bukan pindah halaman; dari popup yang dibuka lewat Pengaturan kembali ke Pengaturan ----
let RETSET = false;
const MOD_OPEN = { bl: () => openBl(), clean: () => openClean(), ad: () => openAd(), ban: () => openBan(), kbign: () => kbIgnOpen(), set: () => openSettings(), settingshub: () => openSettingsHub(), sc: () => openShortcuts(), dict: () => openDict(), rule: () => openRules(), notes: () => openNotes() };
const hashView = () => { const v = location.hash.split('+')[0]; return v === '#' ? '' : v; }, hashMod = () => location.hash.split('+')[1] || '';
(function () {
  const embedded = new Set(settingNav.map(button => button.dataset.setting));
  const mods = [...document.querySelectorAll('[id$="Modal"]')].filter(m => !embedded.has(m.id)), ORDER = []; let flag = false, ign = 0;
  const vis = m => m.style.display !== 'none' && m.style.display !== '';
  const nameOf = m => m.id.replace(/Modal$/, '').toLowerCase();
  const sync = () => {
    mods.forEach(m => { const i = ORDER.indexOf(m); if (vis(m)) { if (i < 0) ORDER.push(m); } else if (i >= 0) ORDER.splice(i, 1); });
    if (vis($('setModal'))) RETSET = false;
    if (ORDER.length && !flag) { history.pushState({ modal: 1 }, '', (hashView() || '#') + '+' + nameOf(ORDER[ORDER.length - 1])); flag = true; }
    else if (!ORDER.length && flag) { flag = false; RETSET = false; if (history.state && history.state.modal) { ign++; history.back(); } }
  };
  window.modalReplaced = () => { flag = false; };
  window.modalSetFlag = v => { flag = v; };
  const mo = new MutationObserver(sync);
  mods.forEach(m => mo.observe(m, { attributes: true, attributeFilter: ['style'] }));
  addEventListener('popstate', () => {
    if (ign > 0) { ign--; return; }
    const want = hashMod(), top = ORDER[ORDER.length - 1];
    if (want) {                                                      // kembali ke entri popup: buka lagi popup itu
      if (!top && MOD_OPEN[want]) { flag = true; try { MOD_OPEN[want](); } catch (e) { } sync(); }
      return;
    }
    if (!flag) return;
    flag = false;
    if (!top) return;
    const back = RETSET && top !== $('setModal');
    if (top === $('settingsHubModal')) closeSettingsHub();
    else if (top === $('presetActionModal')) closePresetAction();
    else if (top === $('adModal')) closeAd();
    else if (top === $('msModal')) {
      if (!msTryClose()) {
        history.pushState({ modal: 1 }, '', (hashView() || '#') + '+ms');
        flag = true;
      }
    }
    else if (top === $('solveExploreModal')) closeSolveExplore();
    else if (top === $('inboxModal')) inboxClose();
    else top.style.display = 'none';
    if (back) openSettings();
    sync();
  });
})();
// semua popup ditutup dengan tombol X persegi di pojok kanan atas judulnya (tombol "Tutup" teks diganti)
[['setModal', 'closeSettings'], ['trapModal', 'closeAddTrap'], ['scModal', 'closeShortcuts'], ['dictModal', 'closeDict']].forEach(([id, fn]) => {
  const box = $(id) && $(id).firstElementChild, head = box && box.firstElementChild; if (!head) return;
  box.querySelectorAll('button').forEach(b => { if (b.textContent.trim() === 'Tutup') { const row = b.parentElement; b.remove(); if (row.classList.contains('row') && !row.children.length) row.remove(); } });
  if (head.querySelector(':scope > button[aria-label="Tutup"]')) return;
  head.style.display = 'flex'; head.style.alignItems = 'center'; head.style.gap = '8px';
  const sp = document.createElement('span'); sp.style.flex = '1'; head.appendChild(sp);
  const x = document.createElement('button'); x.className = 'sm sq'; x.setAttribute('aria-label', 'Tutup'); x.innerHTML = '<span class="ms">close</span>'; x.onclick = () => { window[fn](); if (id === 'scModal' && RETSET) openSettings(); }; head.appendChild(x);
});
// ---- dropdown seragam: <select> tetap jadi sumber nilai, tapi daftar pilihannya digambar sendiri (bukan pop-up bawaan Windows)
let SELM = null;
function selClose() { if (SELM) { SELM.el.remove(); SELM = null; } }
function selPick(i) {
  if (!SELM) return; const o = SELM.opts[i], sel = SELM.sel; if (!o || o.disabled) return;
  const ch = sel.value !== o.value; sel.value = o.value; selClose();
  if (ch) { sel.dispatchEvent(new Event('input', { bubbles: true })); sel.dispatchEvent(new Event('change', { bubbles: true })); }
  sel.focus({ preventScroll: true });
}
function selMark(i) { if (!SELM) return; SELM.idx = i; [...SELM.el.children].forEach((b, k) => b.classList.toggle('kb', k === i)); const b = SELM.el.children[i]; if (b) b.scrollIntoView({ block: 'nearest' }); }
function selOpen(sel) {
  if (sel.disabled || sel.multiple) return; const same = SELM && SELM.sel === sel; selClose(); if (same) return;
  const opts = [...sel.options].filter(o => !o.hidden), el = document.createElement('div'); el.className = 'selmenu' + (sel.id === 'discPreset' ? ' preset-select-menu' : '');
  el.innerHTML = opts.map((o, i) => `<button type="button" data-i="${i}" class="${o.selected ? 'on' : ''}${o.disabled ? ' dis' : ''}"${o.disabled ? ' disabled' : ''}${o.dataset.c ? ` style="--oc:${o.dataset.c}"` : ''}><span class="t">${o.dataset.grad === 'br' ? '<span style="color:#ff9f43">Brutal</span> <span style="color:var(--text)">&amp;</span> <span style="color:#ff5f7e">Ranked</span>' : esc(o.dataset.full || o.textContent)}</span>${o.dataset.hint ? `<span class="hn">${esc(o.dataset.hint)}</span>` : ''}<span class="ms ck">${o.selected ? 'check' : ''}</span></button>`).join('');
  const nativeDialog = sel.closest('dialog:modal');
  if (nativeDialog) {
    el.setAttribute('popover', 'manual');
    nativeDialog.appendChild(el);
    el.showPopover();
  } else document.body.appendChild(el);
  const r = sel.getBoundingClientRect(), review = sel.closest('#oodReview');
  const dialog = review?.closest('.modal')?.getBoundingClientRect();
  const left = dialog ? dialog.left + 8 : 8;
  const right = dialog ? dialog.right - 14 : innerWidth - 8;
  el.style.maxWidth = Math.max(0, right - left) + 'px';
  el.style.minWidth = Math.min(Math.max(r.width, 150), right - left) + 'px';
  const h = el.offsetHeight, below = innerHeight - r.bottom - 12, above = r.top - 12, up = h > below && above > below, mh = Math.max(120, up ? above : below);
  el.style.maxHeight = mh + 'px'; const hh = Math.min(h, mh);
  el.style.left = Math.max(left, Math.min(right - el.offsetWidth, r.left)) + 'px'; el.style.top = (up ? r.top - hh - 4 : r.bottom + 4) + 'px';
  SELM = { sel, el, opts, idx: Math.max(0, opts.findIndex(o => o.selected)) }; selMark(SELM.idx);
}
document.addEventListener('mousedown', e => {
  const s = e.target.closest && e.target.closest('select');
  if (s && !s.disabled && !s.multiple) { e.preventDefault(); selOpen(s); s.focus({ preventScroll: true }); return; }
  const b = e.target.closest && e.target.closest('.selmenu button'); if (b) { e.preventDefault(); selPick(+b.dataset.i); return; }
  if (SELM && !(e.target.closest && e.target.closest('.selmenu'))) selClose();
}, true);
document.addEventListener('keydown', e => {
  if (SELM) {
    const n = SELM.opts.length; let i = SELM.idx;
    if (e.key === 'Escape') { selClose(); e.preventDefault(); e.stopPropagation(); }
    else if (e.key === 'ArrowDown') { do { i = (i + 1) % n; } while (SELM.opts[i].disabled && i !== SELM.idx); selMark(i); e.preventDefault(); }
    else if (e.key === 'ArrowUp') { do { i = (i - 1 + n) % n; } while (SELM.opts[i].disabled && i !== SELM.idx); selMark(i); e.preventDefault(); }
    else if (e.key === 'Enter' || e.key === ' ') { selPick(SELM.idx); e.preventDefault(); }
    else if (e.key === 'Tab') selClose();
    return;
  }
  const s = document.activeElement;
  if (s && s.tagName === 'SELECT' && !s.disabled && !s.multiple && ['Enter', ' ', 'ArrowDown', 'ArrowUp'].includes(e.key)) { e.preventDefault(); selOpen(s); }
}, true);
addEventListener('resize', selClose); addEventListener('scroll', e => { if (SELM && !(e.target.closest && e.target.closest('.selmenu'))) selClose(); }, true);
const viewFromHash = () => hashView() === '#eksplor' ? 'disc' : hashView() === '#database' ? 'db' : hashView() === '#kata-baru' ? 'kb' : 'search';
addEventListener('popstate', () => setView(viewFromHash(), true));
if (['#eksplor', '#database', '#kata-baru'].includes(hashView())) setView(viewFromHash(), true);
{ const m0 = hashMod(); if (m0 && MOD_OPEN[m0]) { history.replaceState({ modal: 1 }, '', location.href); modalSetFlag(true); setTimeout(() => { try { MOD_OPEN[m0](); } catch (e) { } }, 900); } }

// ================================ Catatan (Notes) & Auto-Tempel Deskripsi Match ================================
let NOTES = (lsGet('wh_notes_v1', []) || []).filter(n => n && typeof n.text === 'string' && typeof n.id === 'string' && /^[a-z0-9_-]{1,80}$/i.test(n.id));
let NOTE_TAB = 'all';
function notesSave() { lsSet('wh_notes_v1', NOTES); }
function curModeTag() {
  const gm = msRank(), rl = gm === 'ranked' ? LEN : 0;
  return { mode: msModeLbl({ gm, rl }), col: msModeCol({ gm, rl }) };
}
function noteAdd(text, attachMatch = true) {
  const t = String(text || '').trim(); if (!t) return null;
  const mt = curModeTag();
  const item = { id: 'n' + Date.now().toString(36) + Math.random().toString(36).slice(2, 5), text: t, ts: new Date().toISOString(), done: false, mode: mt.mode, col: mt.col, opp: '' };
  NOTES.unshift(item); notesSave();
  if (attachMatch) {
    if (!Array.isArray(AD.note)) AD.note = [];
    if (!Array.isArray(AD.noteIds)) AD.noteIds = [];
    AD.note.push(t); AD.noteIds.push(item.id); adSave();
    NOTE_PIN_ON = true; matchNoteSync();
  }
  if ($('notesModal') && $('notesModal').style.display === 'flex') renderNotes();
  return item;
}
let NOTE_PIN_ON = !!(Array.isArray(AD.note) && AD.note.length);
function matchNoteSync(pushBridge = true) {
  const list = Array.isArray(AD.note) ? AD.note.filter(Boolean) : [];
  const show = NOTE_PIN_ON && list.length > 0;
  const conn = !!(ws && ws.readyState === 1);
  if (pushBridge && conn) {
    try { ws.send(JSON.stringify({ type: 'match_notes', notes: list, show })); } catch (_) { }
  }
  const el = $('matchNotePin');
  if (!el) return;
  if (!show || conn) { el.style.display = 'none'; return; }
  const cnt = $('matchNoteCnt'), body = $('matchNoteBody');
  if (cnt) cnt.textContent = list.length > 1 ? `(${list.length})` : '';
  if (body) {
    body.innerHTML = list.slice(-8).map((t, i) => `<div style="${i > 0 ? 'padding-top:6px;border-top:1px solid var(--line);' : ''}display:flex;gap:6px">${list.length > 1 ? '<span style="color:#38bdf8;font-weight:600">•</span>' : ''}<span style="word-break:break-word">${esc(t)}</span></div>`).join('');
  }
  el.style.display = '';
}
function matchNoteClose() { NOTE_PIN_ON = false; matchNoteSync(); }
function openNotes() {
  if ($('notesModal').style.display === 'flex') { closeNotes(); return; }
  if ($('noteQ')) $('noteQ').value = '';
  renderNotes(); $('notesModal').style.display = 'flex';
  setTimeout(() => $('noteIn') && $('noteIn').focus(), 30);
}
function closeNotes() {
  $('notesModal').querySelector('.note-filter-panel').open = false;
  $('notesModal').style.display = 'none';
  noteSelected.clear();
}
document.addEventListener('click', event => {
  const filter = $('notesModal').querySelector('.note-filter-panel[open]');
  if (filter && !filter.contains(event.target) && !event.target.closest('.selmenu')) filter.open = false;
}, true);
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape' || SELM) return;
  const filter = $('notesModal').querySelector('.note-filter-panel[open]');
  if (filter) { filter.open = false; event.stopImmediatePropagation(); }
}, true);
function noteTab(t) { NOTE_TAB = t; renderNotes(); }
function noteSubmit() {
  const inp = $('noteIn'); if (!inp) return;
  const t = inp.value.trim(); if (!t) return;
  noteAdd(t, false); inp.value = ''; inp.focus();
  toast('Catatan disimpan');
}
function noteToggle(id) {
  const n = NOTES.find(x => x.id === id); if (!n) return;
  n.done = !n.done; notesSave(); renderNotes();
}
async function noteEdit(id) {
  const n = NOTES.find(x => x.id === id); if (!n) return;
  const v = await window.whPrompt('Ubah catatan:', n.text); if (v === null) return;
  const t = v.trim(); if (!t) return;
  const idx = (AD.noteIds || []).indexOf(id);
  if (idx >= 0 && Array.isArray(AD.note) && AD.note[idx] === n.text) { AD.note[idx] = t; adSave(); matchNoteSync(); }
  n.text = t; notesSave(); renderNotes(); toast('Catatan diperbarui');
}
function noteAttachToggle(id) {
  const n = NOTES.find(x => x.id === id); if (!n) return;
  if (!Array.isArray(AD.note)) AD.note = [];
  if (!Array.isArray(AD.noteIds)) AD.noteIds = [];
  const i = AD.noteIds.indexOf(id);
  if (i >= 0) { AD.noteIds.splice(i, 1); const ti = AD.note.indexOf(n.text); if (ti >= 0) AD.note.splice(ti, 1); adSave(); if (!AD.note.length) NOTE_PIN_ON = false; matchNoteSync(); toast('Dilepas dari deskripsi match ini'); }
  else { AD.noteIds.push(id); AD.note.push(n.text); adSave(); NOTE_PIN_ON = true; matchNoteSync(); toast('Ditempel ke deskripsi match ini'); }
  renderNotes();
}
function noteCopy(id) {
  const n = NOTES.find(x => x.id === id); if (!n) return;
  navigator.clipboard?.writeText(n.text); toast('Catatan disalin');
}
function noteDel(id) {
  const n = NOTES.find(x => x.id === id); if (!n) return;
  NOTES = NOTES.filter(x => x.id !== id); notesSave();
  const i = (AD.noteIds || []).indexOf(id);
  if (i >= 0) { AD.noteIds.splice(i, 1); const ti = (AD.note || []).indexOf(n.text); if (ti >= 0) AD.note.splice(ti, 1); adSave(); if (!AD.note.length) NOTE_PIN_ON = false; matchNoteSync(); }
  renderNotes(); toast('Catatan dihapus');
}
async function noteDeleteBatch() {
  const selected = noteSelected.size > 0;
  const rm = new Set(NOTES.filter(note => selected ? noteSelected.has(note.id) : note.done).map(note => note.id));
  const cnt = rm.size;
  if (!cnt || !await window.whConfirm(`Hapus ${cnt.toLocaleString('id-ID')} catatan ${selected ? 'terpilih' : 'yang sudah selesai'}?`)) return;
  NOTES = NOTES.filter(note => !rm.has(note.id)); notesSave();
  if (Array.isArray(AD.noteIds) && AD.noteIds.some(id => rm.has(id))) {
    const keepN = [], keepI = [];
    AD.noteIds.forEach((id, k) => { if (!rm.has(id)) { keepI.push(id); if (AD.note && AD.note[k] !== undefined) keepN.push(AD.note[k]); } });
    AD.noteIds = keepI; AD.note = keepN; adSave(); if (!AD.note.length) NOTE_PIN_ON = false; matchNoteSync();
  }
  renderNotes(); toast(`${cnt} catatan dihapus`);
}
const noteSelected = new Set();
let visibleNoteIds = [];
function noteSelect(id, checked) {
  checked ? noteSelected.add(id) : noteSelected.delete(id);
  renderNotes();
}
function noteSelectAll(checked) {
  for (const id of visibleNoteIds) checked ? noteSelected.add(id) : noteSelected.delete(id);
  renderNotes();
}
function notePinSelected() {
  AD.note ||= [];
  AD.noteIds ||= [];
  for (const note of NOTES) {
    if (!noteSelected.has(note.id) || AD.noteIds.includes(note.id)) continue;
    AD.noteIds.push(note.id);
    AD.note.push(note.text);
  }
  if (AD.noteIds.length) NOTE_PIN_ON = true;
  adSave();
  matchNoteSync();
  noteSelected.clear();
  renderNotes();
}
function noteMenu(event, index) {
  const n = NOTES.find(note => note.id === visibleNoteIds[index]);
  if (!n) return;
  const id = esc(JSON.stringify(n.id));
  showMenu(event, [
    { t: n.done ? '<span class="ms">radio_button_unchecked</span>Aktif' : '<span class="ms">check_circle</span>Selesai', fn: 'noteToggle(' + id + ')' },
    { t: '<span class="ms">edit</span>Edit', fn: 'noteEdit(' + id + ')' },
    { t: '<span class="ms">content_copy</span>Salin', fn: 'noteCopy(' + id + ')' },
    { t: '<span class="ms">delete</span><span class="t">Hapus</span>', fn: 'noteDel(' + id + ')', oc: '#ff5f7e' }
  ], { divided: true });
}
function renderNotes() {
  const list = $('notesList'); if (!list) return;
  const q = ($('noteQ') ? $('noteQ').value : '').trim().toLowerCase();
  const doneN = NOTES.some(x => x.done);
  if ($('noteTabs')) {
    $('noteTabs').innerHTML = [['all', 'Semua'], ['open', 'Aktif'], ['done', 'Selesai']]
      .map(([k, l]) => `<button type="button" class="dbt${NOTE_TAB === k ? ' active' : ''}" onclick="noteTab('${k}')">${l}</button>`).join('');
  }
  const filterOptions = (id, values) => {
    const select = $(id), current = select.value;
    const items = [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b, 'id'));
    select.replaceChildren(new Option('Semua', ''), ...items.map(value => new Option(value, value)));
    select.value = items.includes(current) ? current : '';
    return select.value;
  };
  const opponent = filterOptions('noteOpponent', NOTES.map(n => msOppNorm(n.opp)));
  const noteMode = filterOptions('noteMode', NOTES.map(n => n.mode));
  const direction = $('noteOrder').value === 'old' ? 1 : -1;
  $('noteFilterStatus').textContent = opponent || noteMode || direction === 1 ? 'Aktif' : 'Default';
  const attSet = new Set(AD.noteIds || []);
  const rows = NOTES.filter(n => {
    if (opponent && msOppNorm(n.opp) !== opponent) return false;
    if (noteMode && n.mode !== noteMode) return false;
    if (NOTE_TAB === 'open' && n.done) return false;
    if (NOTE_TAB === 'done' && !n.done) return false;
    if (q && !n.text.toLowerCase().includes(q) && !(n.opp || '').toLowerCase().includes(q) && !(n.mode || '').toLowerCase().includes(q)) return false;
    return true;
  }).sort((a, b) => direction * (a.ts - b.ts));
  visibleNoteIds = rows.map(note => note.id);
  const existing = new Set(NOTES.map(note => note.id));
  for (const id of noteSelected) if (!existing.has(id)) noteSelected.delete(id);
  const selected = noteSelected.size;
  const count = selected.toLocaleString('id-ID');
  $('notesPinSelected').style.display = selected ? '' : 'none';
  $('notePinCount').textContent = selected ? count : '';
  $('notesClearDone').style.display = selected || doneN ? '' : 'none';
  $('noteDeleteLabel').textContent = selected ? 'Hapus' : 'Hapus yang Selesai';
  $('noteDeleteCount').hidden = !selected;
  $('noteDeleteCount').textContent = selected ? '(' + count + ')' : '';
  if (!rows.length) {
    list.innerHTML = `<div class="status" style="padding:18px 8px;text-align:center">${NOTES.length ? 'Tidak ada catatan yang cocok.' : 'Belum ada catatan. Ketik di atas atau tekan Ctrl+K.'}</div>`;
    return;
  }
  if (typeof window.NOTE_LIMIT !== 'number') window.NOTE_LIMIT = 50;
  const notePage = rows.slice(0, window.NOTE_LIMIT), noteRem = rows.length - notePage.length;
  list.innerHTML = `<table class="notes-table"><thead><tr><th scope="col" class="note-select"><input id="noteSelectAll" type="checkbox" aria-label="Pilih semua catatan yang tampil" onchange="noteSelectAll(this.checked)"${rows.every(note => noteSelected.has(note.id)) ? ' checked' : ''}></th><th scope="col">Catatan</th><th scope="col" class="table-action-heading note-action-title">Aksi</th></tr></thead><tbody>` + notePage.map((n, index) => {
    const att = attSet.has(n.id);
    return `<tr class="noteit${n.done ? ' done' : ''}">
      <td class="note-select"><input type="checkbox" aria-label="Pilih catatan" onchange="noteSelect(visibleNoteIds[${index}],this.checked)"${noteSelected.has(n.id) ? ' checked' : ''}></td>
      <td class="notebody">
        <div class="notetxt">${esc(n.text)}</div>
        <div class="notemeta">
          <span>${esc(msDate(n.ts))}</span>
          ${n.mode ? `<span class="notetag" style="--tc:${/^#[a-f0-9]{6}$/i.test(n.col) ? n.col : 'var(--mute)'}">${esc(n.mode)}</span>` : ''}
          ${n.opp ? `<span class="notetag" style="--tc:#a78bfa">${esc(msOppNorm(n.opp))}</span>` : ''}
          ${att ? '<span class="notetag" style="--tc:#3dffb0">Match ini</span>' : ''}
        </div>
      </td>
      <td class="note-action-cell"><div class="noteacts">
        <button type="button" onclick="noteAttachToggle('${n.id}')" title="${att ? 'Lepas dari deskripsi match ini' : 'Tempel ke deskripsi match ini'}" style="${att ? 'color:var(--ok)' : ''}"><span class="ms">push_pin</span></button>
        <button type="button" onclick="noteMenu(event,${index})" aria-label="Aksi Catatan"><span class="ms">more_vert</span></button>
      </div></td>
    </tr>`;
  }).join('') + '</tbody></table>' + (noteRem > 0 ? `<button type="button" class="more" onclick="window.NOTE_LIMIT=(window.NOTE_LIMIT||50)+50;renderNotes()">+${noteRem.toLocaleString('id-ID')} tampilkan</button>` : '');
  $('noteSelectAll').indeterminate = rows.some(note => noteSelected.has(note.id)) && !rows.every(note => noteSelected.has(note.id));
}

// ================================ Command Palette NLP (Todoist-style, Ctrl+K) ================================
const CMD_CONN = new Set(['dan', 'sama', 'serta', 'atau', 'juga', 'yang', 'dong', 'nih', 'deh', 'aja']);
const CMD_EXAMPLES = [
  { ico: 'check_circle', col: '#3dffb0', title: 'Tambah Trap Valid', sh: 'v / valid', ex: 'v zv qw', fill: 'v ' },
  { ico: 'playlist_add', col: '#ffcc44', title: 'Tambah Trap ke Grup', sh: 't / trap', ex: 't zv tiga · t aniak adaptif', fill: 't ' },
  { ico: 'block', col: '#ff5f7e', title: 'Blacklist Trap', sh: 'b / blacklist', ex: 'b zx qw', fill: 'b ' },
  { ico: 'lock_open', col: '#60a5fa', title: 'Whitelist Trap', sh: 'unb', ex: 'unb zx · whitelist zx', fill: 'unb ' },
  { ico: 'menu_book', col: '#a78bfa', title: 'Tambah Kata', sh: 'k', ex: 'k abcd', fill: 'k ' },
  { ico: 'sticky_note_2', col: '#38bdf8', title: 'Note', sh: 'n', ex: 'n lawan ban il', fill: 'n ' },
  { ico: 'person', col: '#60a5fa', title: 'Nama Lawan', sh: 'p / player', ex: 'p nama_player', fill: 'p ' },
  { ico: 'gavel', col: '#ff9f43', title: 'Ban', sh: 'ban', ex: 'ban ii · aku ng · lawan il', fill: 'ban ' },
  { ico: 'delete_outline', col: '#ff5f7e', title: 'Hapus', sh: 'hapus', ex: 'hs kata / ht trap / hapus ban', fill: 'hapus ' },
  { ico: 'do_not_disturb_on', col: '#ff9f43', title: 'Limit Brutal', sh: 'l / limit', ex: 'l ii · ii limit · lepas l ii', fill: 'l ' },
  { ico: 'tune', col: '#ffcc44', title: 'Ganti Mode', sh: 'mode', ex: 'normal · brutal · ranked 7', fill: 'ranked ' },
  { ico: 'swap_horiz', col: '#3dffb0', title: 'Giliran Pertama', sh: 'pertama', ex: 'aku pertama · lawan pertama', fill: 'aku pertama' },
  { ico: 'inbox', col: '#60a5fa', title: 'Inbox', sh: 'inbox', ex: 'inbox trap · t zv inbox · solve zv inbox', fill: 'inbox ' },
  { ico: 'restart_alt', col: '#ff9f43', title: 'Reset / Preset', sh: 'reset', ex: 'reset · preset Utama · \\teks', fill: 'reset' },
];
const CMD_BAN_PROSE = new Set([
  'suka', 'spam', 'sering', 'main', 'pake', 'pakai', 'selalu', 'lagi', 'baru', 'bisa', 'gak', 'ga',
  'nggak', 'ngga', 'tidak', 'tdk', 'ada', 'punya', 'kalah', 'menang', 'hati', 'awas', 'takut', 'bingung',
  'lupa', 'mati', 'hidup', 'mau', 'coba', 'udah', 'sudah', 'belum', 'jangan', 'harus', 'perlu', 'kalau',
  'kalo', 'pas', 'saat', 'waktu', 'tadi', 'nanti', 'besok', 'terus', 'sangat', 'banget', 'parah', 'jago',
  'noob', 'cepat', 'lambat', 'lama', 'susah', 'gampang', 'mudah', 'bagus', 'jelek', 'kayak', 'kaya',
  'seperti', 'ambil', 'kasih', 'buat', 'bikin', 'masuk', 'keluar', 'cari', 'lihat', 'tahu', 'tau',
]);
let CMD_HIST = (lsGet('wh_cmdhist_v1', []) || []).slice(0, 6);
let CMD_SEL = -1, CMD_SUGS = [], CMD_HELP_OPEN = false;
function cmdHistPush(q) {
  const t = q.trim(); if (!t) return;
  CMD_HIST = [t, ...CMD_HIST.filter(x => x !== t)].slice(0, 6);
  lsSet('wh_cmdhist_v1', CMD_HIST);
}
function cmdEscRe(s) { return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
function cmdUnescape(s) { return String(s || '').replace(/\\([a-zA-Z0-9#@])/g, '$1'); }
function cmdTokSpans(raw, offset, minL = 1, maxL = 7, skipWords = null) {
  const out = [], seen = new Set(), re = /(\\?)([a-zA-Z]+)/g; let m;
  while ((m = re.exec(raw)) !== null) {
    const escaped = m[1] === '\\', w = m[2].toLowerCase();
    if (!escaped && (CMD_CONN.has(w) || (skipWords && skipWords.has(w)))) continue;
    if (w.length < minL || w.length > maxL) continue;
    out.push({ w, escaped, s: offset + m.index, e: offset + m.index + m[0].length, dup: seen.has(w) });
    seen.add(w);
  }
  return out;
}
function cmdFindPreset(name) {
  const list = (PRE[GM] && PRE[GM].list) || [];
  if (!name) return list.find(p => p.id === PRE[GM].active) || list[0] || null;
  const q = name.toLowerCase().trim();
  return list.find(p => p.name.toLowerCase() === q) || list.find(p => p.name.toLowerCase().startsWith(q)) || list.find(p => p.name.toLowerCase().includes(q)) || null;
}
function cmdFindGroup(preset, spec) {
  const gs = (preset && preset.groups) || GROUPS;
  if (!spec) {
    if (!gs.length) return { idx: 'new', name: '+ Grup Baru', col: '#3dffb0' };
    const i = Math.min(LASTGRP, gs.length - 1);
    return { idx: i, name: `#${i + 1}${gs[i].name ? ' ' + gs[i].name : ''}`, col: gs[i].color || PALETTE[i % PALETTE.length] };
  }
  const q = spec.toLowerCase().trim().replace(/^#/, '');
  if (/^(\+?baru|new|grup\s+baru)$/.test(q)) return { idx: 'new', name: '+ Grup Baru', col: '#3dffb0' };
  if (/^\d+$/.test(q)) {
    const i = +q - 1;
    if (i >= 0 && i < gs.length) return { idx: i, name: `#${i + 1}${gs[i].name ? ' ' + gs[i].name : ''}`, col: gs[i].color || PALETTE[i % PALETTE.length] };
    return null;
  }
  const exact = gs.findIndex(g => (g.name || '').toLowerCase() === q);
  const starts = exact >= 0 ? exact : gs.findIndex(g => (g.name || '').toLowerCase().startsWith(q));
  const inc = starts >= 0 ? starts : gs.findIndex(g => (g.name || '').toLowerCase().includes(q));
  if (inc >= 0) return { idx: inc, name: `#${inc + 1}${gs[inc].name ? ' ' + gs[inc].name : ''}`, col: gs[inc].color || PALETTE[inc % PALETTE.length] };
  return null;
}
function cmdMatchNamedAfter(work, prefixRe, names) {
  const m = work.match(prefixRe);
  if (!m) return null;
  const start = m.index;
  if (start > 0 && work[start - 1] === '\\') return null;
  const afterIdx = start + m[0].length, rest = work.slice(afterIdx);
  const sorted = [...new Set(names.map(x => String(x || '').trim()).filter(Boolean))].sort((a, b) => b.length - a.length);
  for (const nm of sorted) {
    const re = new RegExp('^(' + cmdEscRe(nm) + ')(?=$|[\\s,;+])', 'i');
    const hit = rest.match(re);
    if (hit) return { start, end: afterIdx + hit[1].length, spec: hit[1].trim() };
  }
  const fb = rest.match(/^(\+?baru|grup\s+baru|new|[^\s#@,;+]+)/i);
  if (fb) return { start, end: afterIdx + fb[1].length, spec: fb[1].trim() };
  return null;
}
function cmdFindUnescapedPhrase(work, names, minLen = 1) {
  const sorted = [...new Set(names.map(x => String(x || '').trim()).filter(x => x.length >= minLen))].sort((a, b) => b.length - a.length);
  for (const nm of sorted) {
    const re = new RegExp('(^|[\\s,;+])(' + cmdEscRe(nm) + ')(?=$|[\\s,;+])', 'gi');
    let m, best = null;
    while ((m = re.exec(work)) !== null) {
      const s = m.index + m[1].length;
      if (s > 0 && work[s - 1] === '\\') continue;
      best = { start: s, end: s + m[2].length, spec: m[2].trim() };
    }
    if (best) return best;
  }
  return null;
}
function cmdAddSpans(spans, s, e, c) { if (e > s) spans.push({ s, e, c }); }
function cmdParse(raw) {
  const suffix = /\s+inbox\s*$/i.exec(String(raw ?? ''));
  if (!suffix) return cmdParseCore(raw);
  const base = raw.slice(0, suffix.index);
  const solve = /^solve\s+(.+)$/i.exec(base.trim());
  let parsed = cmdParseCore(base);
  const trap = /^(?:t|trap)\s+([a-z]{1,7}(?:[\s,;+]+[a-z]{1,7})*)$/i.exec(base.trim());
  if (solve || trap && !parsed.ok && !/\b(?:grup|ke|adaptif|preset)\b/i.test(trap[1])) {
    const kind = solve ? 'solve' : 'trap', input = (solve || trap)[1];
    const items = cmdTokSpans(input, 0, 1, 7).map(item => item.w);
    parsed = {kind,items,ok:items.length > 0,badge:solve ? 'Solve' : 'Trap',title:input};
  }
  if (!['word','trap','valid','bl','solve','savematch'].includes(parsed.kind)) return cmdParseCore(raw);
  return { ...parsed, toInbox:true, sub:'Masukkan ke Inbox' };
}
function cmdParseCore(raw) {
  const bridgeCommand = String(raw || '').trim().toLowerCase();
  if (bridgeCommand === 'afk' || bridgeCommand === 'hide') {
    const title = bridgeCommand === 'afk' ? 'Klik Tanpa Pindah Fokus' : 'Sembunyikan dari Share Screen';
    return { kind: bridgeCommand, title, ok: bridgeCommand !== 'afk' || DESKTOP_WINDOW };
  }
  const src = String(raw || ''), trimmed = src.trim(), lead = src.indexOf(trimmed);
  if (!trimmed) return { kind: 'empty', ok: false, spans: [] };
  const spans = []; let m;

  if ((m = trimmed.match(/^(p|player)(?:\s+(.+))?$/i))) {
    const player = msOppNorm(m[2]);
    cmdAddSpans(spans, lead, lead + m[1].length, '#60a5fa');
    return { kind: 'player', ok: !!player, player, badge: 'Player', color: '#60a5fa', title: player || 'Ketik nama lawan', sub: 'Untuk match saat ini', chips: [], spans };
  }

  // 1) Catatan eksplisit (n / note / catatan): isi 100% bebas tanpa aturan escape / shortcut lain
  if ((m = trimmed.match(/^(n|note|notes|catatan|catat|memo)\s*[:\-]?\s+(.+)$/i))) {
    cmdAddSpans(spans, lead, lead + m[1].length, '#38bdf8');
    const body = m[2].trim();
    return { kind: 'note', ok: !!body, text: body, badge: 'Note', color: '#38bdf8', title: body, sub: '+ deskripsi match', chips: [], spans };
  }
  if (/^(?:n|note|notes|catatan|memo|(?:buka|lihat)\s+(?:catatan|note))$/i.test(trimmed)) {
    cmdAddSpans(spans, lead, lead + trimmed.length, '#38bdf8');
    return { kind: 'openNotes', ok: true, badge: 'Note', color: '#38bdf8', title: 'Buka Catatan', sub: '', chips: [], spans };
  }

  // 2) Escape awal \ -> paksa jadi note (bukan shortcut)
  if (trimmed.startsWith('\\') && trimmed.length > 1) {
    const body = cmdUnescape(trimmed.slice(1)).trim();
    if (body) return { kind: 'note', escaped: true, ok: true, text: body, badge: 'Note', color: '#38bdf8', title: body, sub: '+ deskripsi match', chips: [], spans: [] };
  }

  // 3) Perintah tunggal: reset, putus rantai, simpan, buka daftar, mode, giliran pertama, ban, preset
  if (/^(?:reset|reset\s+terpakai|clear\s+used)$/i.test(trimmed)) {
    cmdAddSpans(spans, lead, lead + trimmed.length, '#ff9f43');
    return { kind: 'reset', ok: true, badge: 'Reset', color: '#ff9f43', title: `Reset Terpakai (${used.size})`, sub: '', chips: [], spans };
  }
  if (/^(?:putus|putus\s+rantai|awalan\s+baru)$/i.test(trimmed)) {
    cmdAddSpans(spans, lead, lead + trimmed.length, '#c084fc');
    return { kind: 'newstart', ok: true, badge: 'Rantai', color: '#c084fc', title: 'Putus Rantai Scan', sub: '', chips: [], spans };
  }
  if (/^(?:simpan|simpan\s+match|save\s+match)$/i.test(trimmed)) {
    cmdAddSpans(spans, lead, lead + trimmed.length, '#3dffb0');
    return { kind: 'savematch', ok: true, badge: 'Match', color: '#3dffb0', title: 'Simpan Match', sub: (AD.note && AD.note.length) ? `${AD.note.length} catatan` : '', chips: [], spans };
  }
  if ((m = trimmed.match(/^(?:buka\s+)?inbox(?:\s+(kata|match|trap|solve))?$/i))) {
    const name = m[1]?.toLowerCase() || 'kata';
    const tab = {kata:'words',match:'match',trap:'traps',solve:'solve'}[name];
    return {kind:'openInbox',tab,ok:true,badge:'Inbox',color:'#60a5fa',title:'Buka Inbox ' + name,spans};
  }
  if (/^(?:buka\s+)?blacklist$/i.test(trimmed)) {
    cmdAddSpans(spans, lead, lead + trimmed.length, '#ff5f7e');
    return { kind: 'openBl', tab: 'bl', ok: true, badge: 'Blacklist', color: '#ff5f7e', title: 'Buka Blacklist', sub: `${BL.size}`, chips: [], spans };
  }
  if (/^(?:buka\s+)?(?:valid|valid\s+trap)$/i.test(trimmed)) {
    cmdAddSpans(spans, lead, lead + trimmed.length, '#3dffb0');
    return { kind: 'openBl', tab: 'seen', ok: true, badge: 'Valid', color: '#3dffb0', title: 'Buka Valid', sub: `${VALIDM.size}`, chips: [], spans };
  }
  if ((m = trimmed.match(/^(?:mode\s+)?(normal|brutal)$/i))) {
    const modeV = m[1].toLowerCase(), col = modeV === 'normal' ? '#ffcc44' : '#ff9f43';
    cmdAddSpans(spans, lead, lead + trimmed.length, col);
    return { kind: 'mode', mode: modeV, ok: true, badge: 'Mode', color: col, title: modeV === 'normal' ? 'Normal' : 'Brutal', sub: '', chips: [], spans };
  }
  if ((m = trimmed.match(/^(?:mode\s+)?ranked(?:\s*(5|6|7|normal|legend|mythic))?$/i))) {
    const arg = (m[1] || '').toLowerCase();
    const n = arg === '5' || arg === 'normal' ? 5 : arg === '6' || arg === 'legend' ? 6 : arg === '7' || arg === 'mythic' ? 7 : 0;
    const col = n ? ({ 5: '#ff5f7e', 6: '#d56bff', 7: '#ff3b3b' }[n]) : '#ff5f7e';
    cmdAddSpans(spans, lead, lead + trimmed.length, col);
    return { kind: 'mode', mode: 'ranked', len: n, ok: true, badge: 'Mode', color: col, title: n ? `Ranked · ${RNAME[n]}` : `Ranked · ${RNAME[LEN]}`, sub: '', chips: [], spans };
  }
  if (/^(?:(?:aku|saya|gw|gua|me)\s+(?:pertama|duluan|first|jalan\s+duluan)|(?:giliran\s+pertama|pertama|first)\s+(?:aku|saya|gw|gua|me))$/i.test(trimmed)) {
    cmdAddSpans(spans, lead, lead + trimmed.length, '#3dffb0');
    return { kind: 'first', side: 'me', ok: true, badge: 'Giliran', color: '#3dffb0', title: 'Aku Pertama', sub: 'tersimpan untuk match ini', chips: [], spans };
  }
  if (/^(?:(?:lawan|musuh|opp|dia)\s+(?:pertama|duluan|first|jalan\s+duluan)|(?:giliran\s+pertama|pertama|first)\s+(?:lawan|musuh|opp|dia))$/i.test(trimmed)) {
    cmdAddSpans(spans, lead, lead + trimmed.length, '#ff9f43');
    return { kind: 'first', side: 'opp', ok: true, badge: 'Giliran', color: '#ff9f43', title: 'Lawan Pertama', sub: 'tersimpan untuk match ini', chips: [], spans };
  }
  if ((m = trimmed.match(/^preset\s+(.+)$/i))) {
    const preObj = cmdFindPreset(cmdUnescape(m[1].trim()));
    cmdAddSpans(spans, lead, lead + trimmed.length, preObj ? '#c084fc' : '#ff5f7e');
    return { kind: 'preset', ok: !!preObj, presetId: preObj ? preObj.id : '', presetName: preObj ? preObj.name : '', badge: 'Preset', color: preObj ? '#c084fc' : '#ff5f7e', title: preObj ? preObj.name : `Preset “${m[1].trim()}” tidak ada`, sub: preObj ? `${preObj.groups.length} grup` : '', chips: [], spans };
  }

  // 4) Whitelist Trap (unb / unbl / unblacklist / whitelist / white / lepas blacklist)
  if ((m = trimmed.match(/^(unb|unbl|unblacklist|whitelist|white|(?:lepas|hapus|del|rm|buang|keluarin|keluarkan|batal)\s+(?:b|bl|blacklist))\s+(.+)$/i))) {
    cmdAddSpans(spans, lead, lead + m[1].length, '#60a5fa');
    const bodyStart = lead + trimmed.indexOf(m[2], m[1].length);
    const toks = cmdTokSpans(m[2], bodyStart, 1, 7), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#60a5fa'));
    return { kind: 'unbl', ok: items.length > 0, items, badge: 'Whitelist', color: '#60a5fa', title: items.join(', ') || '…', sub: items.length > 1 ? `${items.length} trap` : '', chips: items, spans };
  }
  if ((m = trimmed.match(/^(lepas|hapus|keluarin|keluarkan)\s+(.+?)\s+((?:dari\s+)?(?:bl|blacklist))$/i))) {
    cmdAddSpans(spans, lead, lead + m[1].length, '#60a5fa');
    const bodyStart = lead + trimmed.indexOf(m[2], m[1].length);
    const toks = cmdTokSpans(m[2], bodyStart, 1, 7), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#60a5fa'));
    cmdAddSpans(spans, lead + trimmed.length - m[3].length, lead + trimmed.length, '#60a5fa');
    if (items.length) return { kind: 'unbl', ok: true, items, badge: 'Whitelist', color: '#60a5fa', title: items.join(', '), sub: items.length > 1 ? `${items.length} trap` : '', chips: items, spans };
  }

  // 4b) Hapus spesifik: hapus ban <x>, hapus kata <x>, hapus trap <x>, hapus valid <x>, kosongkan ban
  if ((m = trimmed.match(/^(?:hapus|kosongkan|clear)\s+ban(?:\s+(lawan|opp|musuh|semua|all))?$/i))) {
    const oppOnly = /^(lawan|opp|musuh)$/i.test(m[1] || '');
    cmdAddSpans(spans, lead, lead + trimmed.length, '#ff9f43');
    return { kind: 'clearBan', oppOnly, ok: true, badge: 'Ban', color: '#ff9f43', title: oppOnly ? 'Kosongkan Ban Lawan' : 'Kosongkan Ban', sub: '', chips: [], spans };
  }
  if ((m = trimmed.match(/^(unban|(?:hapus|del|rm|buang|lepas)\s+(?:bk|banku|bl|ban(?:\s+(lawan|opp|musuh|aku|saya|me|kamu|ku))?))\s+(.+)$/i))) {
    const head = m[1].toLowerCase();
    const side = /\b(bl|lawan|opp|musuh)\b/.test(head) ? 'opp' : /\b(bk|banku|aku|saya|me|kamu|ku)\b/.test(head) ? 'me' : 'any';
    cmdAddSpans(spans, lead, lead + m[1].length, '#ff5f7e');
    const bodyStart = lead + trimmed.indexOf(m[3], m[1].length);
    const toks = cmdTokSpans(m[3], bodyStart, 2, 7), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#ff5f7e'));
    return { kind: 'delBan', side, ok: items.length > 0, items, badge: 'Hapus Ban', color: '#ff5f7e', title: items.join(', ') || '…', sub: side === 'opp' ? 'dari ban lawan' : side === 'me' ? 'dari ban kamu' : 'dari daftar ban', chips: items, spans };
  }
  if ((m = trimmed.match(/^(hk|hs|(?:hapus|del|rm|buang)\s+(?:k|tk|kata|word|kamus))\s+(.+)$/i))) {
    cmdAddSpans(spans, lead, lead + m[1].length, '#ff5f7e');
    const bodyStart = lead + trimmed.indexOf(m[2], m[1].length);
    const toks = cmdTokSpans(m[2], bodyStart, 2, 40), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#ff5f7e'));
    const found = items.filter(w => WSET.has(w));
    return { kind: 'delWord', ok: items.length > 0, items, found, badge: 'Hapus Kata', color: '#ff5f7e', title: items.join(', ') || '…', sub: found.length ? `${found.length} ada di kamus` : (items.length ? 'tidak ada di kamus' : ''), chips: items, spans };
  }
  if ((m = trimmed.match(/^(unvalid|(?:hapus|del|rm|buang)\s+(?:v|valid(?:\s+trap)?))\s+(.+)$/i))) {
    cmdAddSpans(spans, lead, lead + m[1].length, '#ff5f7e');
    const bodyStart = lead + trimmed.indexOf(m[2], m[1].length);
    const toks = cmdTokSpans(m[2], bodyStart, 1, 7), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#ff5f7e'));
    return { kind: 'delValid', ok: items.length > 0, items, badge: 'Hapus Valid', color: '#ff5f7e', title: items.join(', ') || '…', sub: '', chips: items, spans };
  }
  if ((m = trimmed.match(/^(ht|(?:hapus|del|rm|buang)\s+(?:t|trap))\s+(.+)$/i))) {
    cmdAddSpans(spans, lead, lead + m[1].length, '#ff5f7e');
    const bodyOff = lead + trimmed.indexOf(m[2], m[1].length);
    let work = m[2], presetSpec = '', grpSpec = '';
    const tagSpans = [];
    const preList = (PRE[GM] && PRE[GM].list) || [];
    const preNames = preList.map(p => p.name).filter(Boolean);
    const eraseWork = (s, e, kind, spec) => {
      if (kind === 'pre') presetSpec = spec; else grpSpec = spec;
      tagSpans.push({ kind, s: bodyOff + s, e: bodyOff + e });
      work = work.slice(0, s) + ' '.repeat(e - s) + work.slice(e);
    };
    const atM = work.match(/(^|\s)@([^\s#@]+)/i);
    if (atM && !(atM.index + atM[1].length > 0 && work[atM.index + atM[1].length - 1] === '\\')) {
      const s = atM.index + atM[1].length;
      eraseWork(s, s + atM[2].length + 1, 'pre', atM[2].trim());
    } else {
      const pm = cmdMatchNamedAfter(work, /(?:^|\s)preset\s+/i, preNames);
      if (pm) eraseWork(pm.start + (/^\s/.test(work.slice(pm.start)) ? 1 : 0), pm.end, 'pre', pm.spec);
    }
    const preObj = cmdFindPreset(presetSpec);
    const gNames = ((preObj && preObj.groups) || GROUPS).map(g => g.name).filter(Boolean);
    const hm = work.match(/(^|\s)#([^\s#@]+)/i);
    if (hm && !(hm.index + hm[1].length > 0 && work[hm.index + hm[1].length - 1] === '\\')) {
      const s = hm.index + hm[1].length;
      eraseWork(s, s + hm[2].length + 1, 'grp', hm[2].trim());
    } else {
      const gm = cmdMatchNamedAfter(work, /(?:^|\s)(?:dari\s+)?grup\s+/i, gNames) || cmdMatchNamedAfter(work, /(?:^|\s)dari\s+/i, gNames);
      if (gm) eraseWork(gm.start + (/^\s/.test(work.slice(gm.start)) ? 1 : 0), gm.end, 'grp', gm.spec);
    }
    const grpObj = grpSpec && preObj ? cmdFindGroup(preObj, grpSpec) : null;
    tagSpans.forEach(t => cmdAddSpans(spans, t.s, t.e, t.kind === 'pre' ? '#c084fc' : '#ffcc44'));
    const toks = cmdTokSpans(work, bodyOff, 1, MAXABS[GM]), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#ff5f7e'));
    const err = presetSpec && !preObj ? `Preset “${presetSpec}” tidak ada` : grpSpec && !grpObj ? `Grup “${grpSpec}” tidak ada` : !items.length ? '…' : '';
    return {
      kind: 'delTrap', ok: !err && items.length > 0, items,
      presetId: preObj ? preObj.id : '', groupIdx: grpObj ? grpObj.idx : null,
      badge: 'Hapus Trap', color: '#ff5f7e',
      title: err || (grpObj ? `${items.join(', ')} ← ${grpObj.name}` : items.join(', ')),
      sub: err ? '' : (grpObj ? '' : 'dari semua grup di preset aktif'),
      chips: items, spans
    };
  }

  // 5) Valid (v / valid)
  if ((m = trimmed.match(/^(v|valid|validin|validasi|tandai\s+valid)\s+(.+)$/i))) {
    cmdAddSpans(spans, lead, lead + m[1].length, '#3dffb0');
    const bodyStart = lead + trimmed.indexOf(m[2], m[1].length);
    const toks = cmdTokSpans(m[2], bodyStart, 1, 7), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#3dffb0'));
    return { kind: 'valid', ok: items.length > 0, items, badge: 'Valid', color: '#3dffb0', title: items.join(', ') || '…', sub: items.length > 1 ? `${items.length} trap` : '', chips: items, spans };
  }
  if ((m = trimmed.match(/^(masukin|masukkan|tambah|tambahin|taruh|tandai)\s+(.+?)\s+((?:ke|jadi|sebagai)\s+valid(?:\s+trap)?)$/i))) {
    cmdAddSpans(spans, lead, lead + m[1].length, '#3dffb0');
    const bodyStart = lead + trimmed.indexOf(m[2], m[1].length);
    const toks = cmdTokSpans(m[2], bodyStart, 1, 7), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#3dffb0'));
    cmdAddSpans(spans, lead + trimmed.length - m[3].length, lead + trimmed.length, '#3dffb0');
    if (items.length) return { kind: 'valid', ok: true, items, badge: 'Valid', color: '#3dffb0', title: items.join(', '), sub: items.length > 1 ? `${items.length} trap` : '', chips: items, spans };
  }

  // 6) Ban Universal (ban <x>) + Ban Kamu (bk / banku / ban kamu / aku <x>) + Ban Lawan (bl / ban lawan / lawan <x>)
  if ((m = trimmed.match(/^(bk|banku|bl|ban\s+(lawan|opp|musuh|aku|saya|me|kamu|ku))\s+(.+)$/i))) {
    const h = m[1].toLowerCase(), side = (h === 'bl' || /^(lawan|opp|musuh)$/i.test(m[2] || '')) ? 'opp' : 'me';
    cmdAddSpans(spans, lead, lead + m[1].length, '#ff9f43');
    const bodyStart = lead + trimmed.indexOf(m[3], m[1].length);
    const toks = cmdTokSpans(m[3], bodyStart, 2, 7), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#ff9f43'));
    return { kind: 'ban', side, ok: items.length > 0, items, badge: side === 'opp' ? 'Ban Lawan' : 'Ban Kamu', color: '#ff9f43', title: items.join(', ') || '…', sub: '', chips: items, spans };
  }
  if ((m = trimmed.match(/^(ban)\s+(.+)$/i))) {
    cmdAddSpans(spans, lead, lead + m[1].length, '#ff9f43');
    const bodyStart = lead + trimmed.indexOf(m[2], m[1].length);
    const toks = cmdTokSpans(m[2], bodyStart, 2, 7), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#ff9f43'));
    return { kind: 'ban', side: 'any', ok: items.length > 0, items, badge: 'Ban', color: '#ff9f43', title: items.join(', ') || '…', sub: 'tambah ke daftar ban', chips: items, spans };
  }
  if ((m = trimmed.match(/^(aku|lawan)\s+(.+)$/i))) {
    const rawParts = m[2].trim().split(/[\s,;+]+/).filter(Boolean);
    const okParts = rawParts.length > 0 && rawParts.every(w => {
      const lw = w.toLowerCase();
      return CMD_CONN.has(lw) || (/^\\?[a-zA-Z]{2,7}$/.test(w) && !CMD_BAN_PROSE.has(lw));
    });
    if (okParts) {
      const side = m[1].toLowerCase() === 'lawan' ? 'opp' : 'me';
      const bodyStart = lead + trimmed.indexOf(m[2], m[1].length);
      const toks = cmdTokSpans(m[2], bodyStart, 2, 7), items = [...new Set(toks.map(x => x.w))];
      if (items.length) {
        cmdAddSpans(spans, lead, lead + m[1].length, '#ff9f43');
        toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#ff9f43'));
        return { kind: 'ban', side, ok: true, items, badge: side === 'opp' ? 'Ban Lawan' : 'Ban Kamu', color: '#ff9f43', title: items.join(', '), sub: '', chips: items, spans };
      }
    }
  }

  // 7) Blacklist (b / blacklist)
  if ((m = trimmed.match(/^(b|blacklist|blokir|blok)\s+(.+)$/i))) {
    cmdAddSpans(spans, lead, lead + m[1].length, '#ff5f7e');
    const bodyStart = lead + trimmed.indexOf(m[2], m[1].length);
    const toks = cmdTokSpans(m[2], bodyStart, 1, 7), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#ff5f7e'));
    return { kind: 'bl', ok: items.length > 0, items, badge: 'Blacklist', color: '#ff5f7e', title: items.join(', ') || '…', sub: items.length > 1 ? `${items.length} trap` : '', chips: items, spans };
  }
  if ((m = trimmed.match(/^(masukin|masukkan|tambah|tambahin|taruh)\s+(.+?)\s+((?:ke|jadi)\s+blacklist)$/i))) {
    cmdAddSpans(spans, lead, lead + m[1].length, '#ff5f7e');
    const bodyStart = lead + trimmed.indexOf(m[2], m[1].length);
    const toks = cmdTokSpans(m[2], bodyStart, 1, 7), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#ff5f7e'));
    cmdAddSpans(spans, lead + trimmed.length - m[3].length, lead + trimmed.length, '#ff5f7e');
    if (items.length) return { kind: 'bl', ok: true, items, badge: 'Blacklist', color: '#ff5f7e', title: items.join(', '), sub: items.length > 1 ? `${items.length} trap` : '', chips: items, spans };
  }

  const adaptive = trimmed.match(/^(t|trap|tambah(?:in)?(?:\s+trap)?|masukin(?:\s+trap)?|masukkan(?:\s+trap)?)\s+(.+?)\s+(?:ke\s+)?adaptif$/i);
  if (adaptive) {
    const bodyOffset = lead + trimmed.indexOf(adaptive[2], adaptive[1].length);
    const toks = cmdTokSpans(adaptive[2], bodyOffset, 1, 7);
    const items = [...new Set(toks.map(t => t.w))];
    cmdAddSpans(spans, lead, lead + adaptive[1].length, ADC);
    toks.forEach(t => cmdAddSpans(spans, t.s, t.e, ADC));
    cmdAddSpans(spans, lead + trimmed.length - 'adaptif'.length, lead + trimmed.length, ADC);
    return { kind: 'manualAdaptive', ok: items.length > 0, items, badge: 'Adaptif', color: ADC,
      title: items.join(', ') + ' → Adaptif',
      sub: 'Match ini', chips: items, spans };
  }

  // 8) Trap (t / trap / masukin ... ke ... / grup <nama> / #<nama>) — kenali preset & grup milik pengguna secara natural!
  let trapHead = null, trapBody = '', trapOff = 0;
  if ((m = trimmed.match(/^(t|(?:(?:tambah|tambahin|masukin|masukkan)\s+)?trap)\s+(.+)$/i))) {
    trapHead = m[1]; trapBody = m[2]; trapOff = lead + trimmed.indexOf(m[2], m[1].length);
  } else if ((m = trimmed.match(/^(masukin|masukkan|tambah|tambahin|taruh)\s+(.+?)\s+(?=(?:ke\s+|#|@|grup\s+|preset\s+))(.+)$/i))) {
    trapHead = m[1]; trapBody = m[2] + ' ' + m[3]; trapOff = lead + trimmed.indexOf(m[2], m[1].length);
  } else if (/(?:^|\s)(?:ke\s+)?grup\s+\S+/i.test(trimmed) && !/\\grup\b/i.test(trimmed)) {
    trapHead = ''; trapBody = trimmed; trapOff = lead;
  } else if (/(?:^|\s)#[^\s#@]+/.test(trimmed) && !/\\#/.test(trimmed)) {
    trapHead = ''; trapBody = trimmed; trapOff = lead;
  }
  if (trapHead !== null) {
    let work = trapBody, presetSpec = '', grpSpec = '';
    const tagSpans = [];
    const preList = (PRE[GM] && PRE[GM].list) || [];
    const preNames = preList.map(p => p.name).filter(Boolean);
    const eraseWork = (s, e, kind, spec) => {
      if (kind === 'pre') presetSpec = spec; else grpSpec = spec;
      tagSpans.push({ kind, s: trapOff + s, e: trapOff + e });
      work = work.slice(0, s) + ' '.repeat(e - s) + work.slice(e);
    };
    {
      const atM = work.match(/(^|\s)@([^\s#@]+)/i);
      if (atM && !(atM.index + atM[1].length > 0 && work[atM.index + atM[1].length - 1] === '\\')) {
        const s = atM.index + atM[1].length;
        eraseWork(s, s + atM[2].length + 1, 'pre', atM[2].trim());
      } else {
        const pm = cmdMatchNamedAfter(work, /(?:^|\s)preset\s+/i, preNames);
        if (pm) eraseWork(pm.start + (/^\s/.test(work.slice(pm.start)) ? 1 : 0), pm.end, 'pre', pm.spec);
      }
    }
    let preObj = cmdFindPreset(presetSpec);
    const getGrpNames = po => ((po && po.groups) || GROUPS).map(g => g.name).filter(Boolean);

    {
      const hm = work.match(/(^|\s)#([^\s#@]+)/i);
      if (hm && !(hm.index + hm[1].length > 0 && work[hm.index + hm[1].length - 1] === '\\')) {
        const s = hm.index + hm[1].length;
        eraseWork(s, s + hm[2].length + 1, 'grp', hm[2].trim());
      } else {
        const gm1 = cmdMatchNamedAfter(work, /(?:^|\s)(?:ke\s+)?grup\s+/i, getGrpNames(preObj));
        if (gm1) eraseWork(gm1.start + (/^\s/.test(work.slice(gm1.start)) ? 1 : 0), gm1.end, 'grp', gm1.spec);
        else {
          const gm2 = cmdMatchNamedAfter(work, /(?:^|\s)ke\s+/i, getGrpNames(preObj));
          if (gm2 && !work.slice(gm2.end).trim()) eraseWork(gm2.start + (/^\s/.test(work.slice(gm2.start)) ? 1 : 0), gm2.end, 'grp', gm2.spec);
        }
      }
    }

    if (!presetSpec && preNames.length) {
      const hit = cmdFindUnescapedPhrase(work, preNames, 3);
      if (hit) {
        const remWork = work.slice(0, hit.start) + ' '.repeat(hit.end - hit.start) + work.slice(hit.end);
        if (cmdTokSpans(remWork, 0, 1, MAXABS[GM]).length > 0) {
          eraseWork(hit.start, hit.end, 'pre', hit.spec);
          preObj = cmdFindPreset(presetSpec);
        }
      }
    }

    if (!grpSpec && preObj) {
      const gNames = getGrpNames(preObj);
      if (gNames.length) {
        const hit = cmdFindUnescapedPhrase(work, gNames, 2);
        if (hit) {
          const remWork = work.slice(0, hit.start) + ' '.repeat(hit.end - hit.start) + work.slice(hit.end);
          if (cmdTokSpans(remWork, 0, 1, MAXABS[GM]).length > 0) {
            eraseWork(hit.start, hit.end, 'grp', hit.spec);
          }
        }
      }
    }

    const grpObj = preObj ? cmdFindGroup(preObj, grpSpec) : null;
    const col = (grpObj && grpObj.col) || '#ffcc44';
    if (trapHead) cmdAddSpans(spans, lead, lead + trapHead.length, col);
    tagSpans.forEach(t => cmdAddSpans(spans, t.s, t.e, t.kind === 'pre' ? '#c084fc' : col));
    const toks = cmdTokSpans(work, trapOff, 1, MAXABS[GM]), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, col));
    const err = presetSpec && !preObj ? `Preset “${presetSpec}” tidak ada` : grpSpec && !grpObj ? `Grup “${grpSpec}” tidak ada` : !items.length ? '…' : '';
    return {
      kind: 'trap', ok: !err && items.length > 0, items, presetId: preObj ? preObj.id : '', groupIdx: grpObj ? grpObj.idx : 0,
      badge: 'Trap', color: (presetSpec && !preObj) || (grpSpec && !grpObj) ? '#ff5f7e' : col,
      title: err || `${items.join(', ')} → ${grpObj.name}`,
      sub: err ? '' : (preObj && presetSpec ? preObj.name : ''),
      chips: items, spans
    };
  }

  // 9) Tambah ke Kamus (tambah / tk / k / kata / kamus)
  if ((m = trimmed.match(/^(tk|k|tambah|tambahin|(?:(?:tambah|tambahin|masukin|masukkan)\s+)?(?:kata|word|kamus))\s+(.+)$/i))) {
    cmdAddSpans(spans, lead, lead + m[1].length, '#a78bfa');
    const bodyStart = lead + trimmed.indexOf(m[2], m[1].length);
    const toks = cmdTokSpans(m[2], bodyStart, 2, 40), items = [...new Set(toks.map(x => x.w))];
    toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#a78bfa'));
    const fresh = items.filter(w => !WSET.has(w)), dup = items.length - fresh.length;
    return { kind: 'word', ok: items.length > 0, items, fresh, badge: 'Kata', color: '#a78bfa', title: items.join(', ') || '…', sub: dup ? `${dup} sudah ada` : '', chips: items, spans };
  }

  // 10) Sufiks natural: "<x> gak bisa spawn / blacklist" & "<x> bisa spawn / valid"
  if ((m = trimmed.match(/^(.+?)\s+((?:gak|ga|nggak|ngga|tidak|tdk)\s+(?:bisa\s+)?(?:spawn|muncul)|blacklist)$/i)) && !/\\(?:blacklist|spawn|muncul)\b/i.test(m[2])) {
    const rawParts = m[1].trim().split(/[\s,;+]+/).filter(Boolean);
    if (rawParts.length > 0 && rawParts.every(w => CMD_CONN.has(w.toLowerCase()) || /^\\?[a-zA-Z]{1,7}$/.test(w))) {
      const toks = cmdTokSpans(m[1], lead, 1, 7), items = [...new Set(toks.map(x => x.w))];
      if (items.length) {
        toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#ff5f7e'));
        cmdAddSpans(spans, lead + trimmed.length - m[2].length, lead + trimmed.length, '#ff5f7e');
        return { kind: 'bl', ok: true, items, badge: 'Blacklist', color: '#ff5f7e', title: items.join(', '), sub: items.length > 1 ? `${items.length} trap` : '', chips: items, spans };
      }
    }
  }
  if ((m = trimmed.match(/^(.+?)\s+(whitelist|white|unblacklist)$/i)) && !/\\(?:whitelist|white|unblacklist)\b/i.test(m[2])) {
    const rawParts = m[1].trim().split(/[\s,;+]+/).filter(Boolean);
    if (rawParts.length > 0 && rawParts.every(w => CMD_CONN.has(w.toLowerCase()) || /^\\?[a-zA-Z]{1,7}$/.test(w))) {
      const toks = cmdTokSpans(m[1], lead, 1, 7), items = [...new Set(toks.map(x => x.w))];
      if (items.length) {
        toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#60a5fa'));
        cmdAddSpans(spans, lead + trimmed.length - m[2].length, lead + trimmed.length, '#60a5fa');
        return { kind: 'unbl', ok: true, items, badge: 'Whitelist', color: '#60a5fa', title: items.join(', '), sub: items.length > 1 ? `${items.length} trap` : '', chips: items, spans };
      }
    }
  }
  if ((m = trimmed.match(/^(.+?)\s+(bisa\s+(?:spawn|muncul)|valid)$/i)) && !/\\(?:valid|spawn|muncul)\b/i.test(m[2])) {
    const rawParts = m[1].trim().split(/[\s,;+]+/).filter(Boolean);
    if (rawParts.length > 0 && rawParts.every(w => CMD_CONN.has(w.toLowerCase()) || /^\\?[a-zA-Z]{1,7}$/.test(w))) {
      const toks = cmdTokSpans(m[1], lead, 1, 7), items = [...new Set(toks.map(x => x.w))];
      if (items.length) {
        toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#3dffb0'));
        cmdAddSpans(spans, lead + trimmed.length - m[2].length, lead + trimmed.length, '#3dffb0');
        return { kind: 'valid', ok: true, items, badge: 'Valid', color: '#3dffb0', title: items.join(', '), sub: items.length > 1 ? `${items.length} trap` : '', chips: items, spans };
      }
    }
  }

  // 11) Limit Brutal: kata "limit" / "unlimit" bisa ditulis DI MANAPUN (asal tidak di-escape \)
  {
    const unlRe = /(^|[\s,;+])(unlimit|(?:lepas|batal|hapus)\s+(?:limit|l))(?=$|[\s,;+])/i;
    const uHit = trimmed.match(unlRe);
    if (uHit && !(uHit.index + uHit[1].length > 0 && trimmed[uHit.index + uHit[1].length - 1] === '\\')) {
      const us = uHit.index + uHit[1].length, ue = us + uHit[2].length;
      const rest = trimmed.slice(0, us) + ' '.repeat(ue - us) + trimmed.slice(ue);
      const rawParts = rest.trim().split(/[\s,;+]+/).filter(Boolean);
      const skipL = new Set(['udah', 'sudah', 'brutal']);
      if (rawParts.every(w => CMD_CONN.has(w.toLowerCase()) || skipL.has(w.toLowerCase()) || /^\\?[a-zA-Z]{1,7}$/.test(w))) {
        const toks = cmdTokSpans(rest, lead, 1, 7, skipL), items = [...new Set(toks.map(x => x.w))];
        cmdAddSpans(spans, lead + us, lead + ue, '#60a5fa');
        toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#60a5fa'));
        return { kind: 'unlimit', ok: items.length > 0, items, badge: 'Lepas Limit', color: '#60a5fa', title: items.join(', ') || '…', sub: '', chips: items, spans };
      }
    }
    const limRe = /(^|[\s,;+])(limit)(?=$|[\s,;+])/i;
    const lHit = trimmed.match(limRe) || trimmed.match(/^(\s*)(l)(?=$|[\s,;+])/i);
    if (lHit && !(lHit.index + lHit[1].length > 0 && trimmed[lHit.index + lHit[1].length - 1] === '\\')) {
      const ls = lHit.index + lHit[1].length, le = ls + lHit[2].length;
      const rest = trimmed.slice(0, ls) + ' '.repeat(le - ls) + trimmed.slice(le);
      const rawParts = rest.trim().split(/[\s,;+]+/).filter(Boolean);
      const skipL = new Set(['udah', 'sudah', 'brutal']);
      if (rawParts.every(w => CMD_CONN.has(w.toLowerCase()) || skipL.has(w.toLowerCase()) || /^\\?[a-zA-Z]{1,7}$/.test(w))) {
        const toks = cmdTokSpans(rest, lead, 1, 7, skipL), items = [...new Set(toks.map(x => x.w))];
        cmdAddSpans(spans, lead + ls, lead + le, '#ff9f43');
        toks.forEach(x => cmdAddSpans(spans, x.s, x.e, '#ff9f43'));
        return {
          kind: 'limit', ok: items.length > 0, items, badge: 'Limit', color: '#ff9f43',
          title: items.join(', ') || ((AD.lim && AD.lim.length) ? `Aktif: ${AD.lim.join(', ')}` : '…'),
          sub: items.length ? (isBrutal() ? 'tidak direkomendasikan s/d reset' : 'aktif saat mode Brutal') : '',
          chips: items, spans
        };
      }
    }
  }

  // 12) Fallback Catatan implisit
  const noteTxt = cmdUnescape(trimmed);
  return { kind: 'note', implicit: true, ok: true, text: noteTxt, badge: 'Note', color: '#38bdf8', title: noteTxt, sub: '+ deskripsi match', chips: [], spans: [] };
}

function cmdHighlight(raw, spans) {
  if (!raw) return '';
  const sorted = (spans || []).filter(x => x.e > x.s).sort((a, b) => a.s - b.s);
  let out = '', cur = 0;
  for (const sp of sorted) {
    if (sp.s < cur) continue;
    if (sp.s > cur) out += esc(raw.slice(cur, sp.s));
    out += `<mark style="--hc:${sp.c}">${esc(raw.slice(sp.s, sp.e))}</mark>`;
    cur = sp.e;
  }
  if (cur < raw.length) out += esc(raw.slice(cur));
  return out;
}
function cmdPreviewPayload(raw) {
  const p = cmdParse(raw);
  if (p.kind === 'empty') return { empty: true, badge: '', color: '#3dffb0', title: '', sub: '', ok: false, spans: [] };
  return { empty: false, badge: p.badge || '', color: p.color || '#3dffb0', title: p.title || '', sub: p.sub || '', ok: !!p.ok, spans: p.spans || [] };
}
function cmdQueueInbox(p) {
  if (p.kind === 'savematch') { msOpenSave(); msSubmit(true); return true; }
  if (p.kind === 'solve') { queueInboxSolve(p.items); return true; }
  const items = [...new Set(p.items)], ts = Date.now();
  const queue = readInbox();
  let added = 0;
  for (const key of items) {
    if (p.kind === 'word') {
      queue.words[key] = { ok:true, ts };
    } else {
      queue.traps[key] = { ok:p.kind === 'trap' ? null : p.kind === 'valid', ts };
    }
    added++;
  }
  lsSet(DISCORD_INBOX_KEY, queue);
  toast(added ? added + ' masuk Inbox' : 'Tidak ada awalan baru untuk Inbox');
  return true;
}
function cmdExec(raw, fromBridge = false) {
  const p = cmdParse(raw);
  if (p.kind === 'afk' && !p.ok) { toast('Perintah afk tersedia di aplikasi Windows'); return false; }
  if (!p.ok) { if (p.title && p.title !== '…') toast(p.title); return false; }
  cmdHistPush(raw);
  if (p.toInbox) return cmdQueueInbox(p);
  if (p.kind === 'afk') { void setKeepGameFocus(!BR_KEEP_FOCUS); return true; }
  if (p.kind === 'hide') {
    if (ws?.readyState !== 1) { toast('Bridge belum jalan'); return false; }
    setHideCapture(!BR_HIDE_CAP);
    return true;
  }
  if (p.kind === 'note') {
    noteAdd(p.text, true);
    toast(`Note: ${p.text.slice(0, 42)}`);
    return true;
  }
  if (p.kind === 'player') { if (AD.player !== p.player) scannedBanPlayer = ''; AD.player = p.player; adSave(); banBar(); toast(MATCHES.some(m => msOppNorm(m.opp) === p.player) ? p.player + ' tercatat' : 'Lawan: ' + p.player); return true; }
  if (p.kind === 'openNotes') { openNotes(); return true; }
  if (p.kind === 'reset') { resetUsed(); return true; }
  if (p.kind === 'newstart') { INF.prev = ''; INF.at = 0; toast('Rantai scan diputus'); return true; }
  if (p.kind === 'savematch') { msOpenSave(); return true; }
  if (p.kind === 'openInbox') { inboxOpen(p.tab); return true; }
  if (p.kind === 'openBl') { openBlTab(p.tab); return true; }
  if (p.kind === 'mode') { if (p.mode === 'ranked' && p.len) setLen(p.len); else { setGameMode(p.mode); toast(`Mode ${p.mode === 'normal' ? 'Normal' : p.mode === 'brutal' ? 'Brutal' : 'Ranked'}`); } return true; }
  if (p.kind === 'first') {
    AD.first = p.side; adSave();
    toast(`Giliran pertama: ${p.side === 'me' ? 'Aku' : 'Lawan'}`);
    return true;
  }
  if (p.kind === 'preset') {
    setPreset(p.presetId);
    toast(`Preset: ${p.presetName}`);
    return true;
  }
  if (p.kind === 'limit') {
    if (!Array.isArray(AD.lim)) AD.lim = [];
    p.items.forEach(t => { if (!AD.lim.includes(t)) AD.lim.push(t); });
    adSave(); EO = null; renderGroups(); search();
    if ($('adModal') && $('adModal').style.display === 'flex') renderAd();
    toast(`Limit Brutal: ${p.items.join(', ')}${isBrutal() ? '' : ' (aktif di Brutal)'}`);
    return true;
  }
  if (p.kind === 'unlimit') {
    if (!Array.isArray(AD.lim)) AD.lim = [];
    const rm = new Set(p.items);
    AD.lim = AD.lim.filter(t => !rm.has(t));
    adSave(); EO = null; renderGroups(); search();
    if ($('adModal') && $('adModal').style.display === 'flex') renderAd();
    toast(`Limit dilepas: ${p.items.join(', ')}`);
    return true;
  }
  if (p.kind === 'clearBan') { if (p.oppOnly) banClearOpp(); else banClearAll(); return true; }
  if (p.kind === 'delBan') {
    const rm = new Set(p.items);
    let removed = 0;
    const sides = p.side === 'me' ? ['me'] : p.side === 'opp' ? ['opp'] : ['opp', 'me'];
    sides.forEach(sk => {
      const before = (BAN[sk] || []).filter(Boolean);
      const after = before.filter(w => !rm.has(w));
      removed += before.length - after.length;
      BAN[sk] = after;
    });
    if (removed) {
      banChanged();
      if ($('banModal') && $('banModal').style.display === 'flex') banRender();
      toast(removed === 1 ? `Ban “${p.items[0]}” dihapus` : `${removed} ban dihapus`);
    } else toast(`“${p.items.join(', ')}” tidak ada di daftar ban`);
    return true;
  }
  if (p.kind === 'delWord') {
    const cSet = new Set(CUSTOM), bSet = new Set(BASE);
    const rmC = p.items.filter(w => cSet.has(w)), rmB = p.items.filter(w => bSet.has(w));
    if (!rmC.length && !rmB.length) { toast('Kata tidak ada di kamus'); return true; }
    if (!CLOUD && (!ws || ws.readyState !== 1)) { toast('Bridge belum jalan'); return false; }
    const ops = [];
    if (rmC.length) ops.push({ tab: 'custom', remove: rmC, add: [] });
    if (rmB.length) ops.push({ tab: 'base', remove: rmB, add: [] });
    const cnt = new Set([...rmC, ...rmB]).size;
    dbRun(ops, cnt === 1 ? `“${p.items[0]}” dihapus dari kamus` : `${cnt} kata dihapus dari kamus`);
    return true;
  }
  if (p.kind === 'delValid') {
    let removed = 0;
    p.items.forEach(t => { if (VALIDM.delete(t)) removed++; });
    if (removed) { validSave(); blRefresh(); toast(removed === 1 ? `“${p.items[0]}” dihapus dari Valid` : `${removed} trap dihapus dari Valid`); }
    else toast('Tidak ada di daftar Valid');
    return true;
  }
  if (p.kind === 'delTrap') {
    const pre = (PRE[GM] && PRE[GM].list || []).find(x => x.id === p.presetId);
    if (!pre) { toast('Preset tidak ditemukan'); return false; }
    const rm = new Set(p.items);
    let removed = 0, grpTouched = 0;
    const targets = (p.groupIdx !== null && p.groupIdx !== undefined && pre.groups[p.groupIdx]) ? [pre.groups[p.groupIdx]] : pre.groups;
    targets.forEach(g => {
      const before = g.suffixes.length;
      g.suffixes = g.suffixes.filter(s => !rm.has(s));
      if (g.suffixes.length < before) { removed += before - g.suffixes.length; grpTouched++; }
    });
    if (removed) {
      if (pre.id === PRE[GM].active) { GROUPS = pre.groups; changed(); } else saveGroups();
      renderPresetBar();
      toast(removed === 1 ? `Trap “${p.items[0]}” dihapus` : `${removed} trap dihapus dari ${grpTouched} grup`);
      return true;
    }
    let rmV = 0;
    p.items.forEach(t => { if (VALIDM.delete(t)) rmV++; });
    if (rmV) { validSave(); blRefresh(); toast(`${rmV} trap dihapus dari Valid`); return true; }
    toast(`Trap “${p.items.join(', ')}” tidak ditemukan`);
    return true;
  }
  if (p.kind === 'valid') {
    p.items.forEach(t => { VALIDM.delete(t); VALIDM.add(t); BL.delete(t); delete BL_HIT[t]; CONF[t] = Math.max(CONF[t] || 0, 1); });
    blHitSave(); validSave(); confSave(); blRefresh();
    toast(p.items.length === 1 ? `“${p.items[0]}” valid` : `${p.items.length} trap valid`);
    return true;
  }
  if (p.kind === 'bl') {
    p.items.forEach(t => { BL.delete(t); BL.add(t); VALIDM.delete(t); delete BL_HIT[t]; });
    blHitSave(); validSave(); blRefresh();
    toast(p.items.length === 1 ? `“${p.items[0]}” masuk blacklist` : `${p.items.length} trap masuk blacklist`);
    return true;
  }
  if (p.kind === 'unbl') {
    p.items.forEach(t => { BL.delete(t); delete BL_HIT[t]; });
    blHitSave(); blRefresh();
    toast(p.items.length === 1 ? `“${p.items[0]}” di-whitelist` : `${p.items.length} trap di-whitelist`);
    return true;
  }
  if (p.kind === 'word') {
    const fresh = p.items.filter(w => !WSET.has(w));
    if (!fresh.length) { toast('Sudah ada di kamus'); return true; }
    if (!CLOUD && (!ws || ws.readyState !== 1)) { toast('Bridge belum jalan'); return false; }
    fresh.forEach(w => DB.recent.add(w));
    dbRun([{ tab: 'custom', remove: [], add: fresh }], `${fresh.length} kata ditambahkan`);
    return true;
  }
  if (p.kind === 'ban') {
    if (p.side === 'any') {
      const curOpp = (BAN.opp || []).filter(Boolean), curMe = (BAN.me || []).filter(Boolean);
      const have = new Set([...curOpp, ...curMe]);
      let added = 0;
      for (const w of p.items) {
        if (have.has(w)) continue;
        if (curOpp.length < BAN_SLOTS) { curOpp.push(w); have.add(w); added++; }
        else if (curMe.length < BAN_SLOTS) { curMe.push(w); have.add(w); added++; }
      }
      BAN.opp = curOpp; BAN.me = curMe; banChanged();
      if ($('banModal') && $('banModal').style.display === 'flex') banRender();
      toast(added ? `${added} ban ditambahkan` : 'Ban sudah ada atau penuh');
      return true;
    }
    const cur = (BAN[p.side] || []).filter(Boolean);
    let added = 0;
    for (const w of p.items) { if (!cur.includes(w) && cur.length < BAN_SLOTS) { cur.push(w); added++; } }
    BAN[p.side] = cur; banChanged();
    if ($('banModal') && $('banModal').style.display === 'flex') banRender();
    toast(added ? `${added} ban ${p.side === 'opp' ? 'lawan' : 'kamu'} ditambahkan` : 'Ban sudah ada atau penuh');
    return true;
  }
  if (p.kind === 'manualAdaptive') {
    AD.manual = [...new Set([...AD.manual, ...p.items])];
    AD.on = true;
    adSave(); renderAd(); renderGroups(); search();
    toast(p.items.join(', ') + ' → Adaptif');
    return true;
  }
  if (p.kind === 'trap') {
    const pre = (PRE[GM] && PRE[GM].list || []).find(x => x.id === p.presetId);
    if (!pre) { toast('Preset tidak ditemukan'); return false; }
    let gi;
    if (p.groupIdx === 'new' || !pre.groups.length) {
      pre.groups.push({ name: '', color: PALETTE[pre.groups.length % PALETTE.length], suffixes: [] });
      gi = pre.groups.length - 1;
    } else gi = Math.min(+p.groupIdx || 0, pre.groups.length - 1);
    let blCh = false;
    p.items.forEach(t => {
      pre.groups.forEach(g => { g.suffixes = g.suffixes.filter(s => s !== t); });
      pre.groups[gi].suffixes.push(t);
      if (BL.has(t)) { BL.delete(t); delete BL_HIT[t]; blCh = true; }
    });
    if (blCh) { blHitSave(); blSave(); }
    markAddedTraps(p.items);
    if (pre.id === PRE[GM].active) { LASTGRP = gi; GROUPS = pre.groups; changed(); } else saveGroups();
    renderPresetBar();
    const g = pre.groups[gi], gn = `#${gi + 1}${g.name ? ' ' + g.name : ''}`;
    toast(p.items.length === 1 ? `“${p.items[0]}” → ${pre.name} (${gn})` : `${p.items.length} trap → ${pre.name} (${gn})`);
    return true;
  }
  return false;
}
function openCmd(forceWeb = false) {
  if (!forceWeb && ws && ws.readyState === 1) {
    closeCmd();
    send({ type: 'trigger_cmd' });
    return;
  }
  const m = $('cmdModal'); if (!m) return;
  if (m.style.display === 'flex') { closeCmd(); return; }
  $('cmdIn').value = ''; CMD_SEL = -1; CMD_HELP_OPEN = false; cmdInput();
  m.style.display = 'flex';
  setTimeout(() => $('cmdIn').focus(), 20);
}
function closeCmd() { CMD_HELP_OPEN = false; const m = $('cmdModal'); if (m) m.style.display = 'none'; }
function cmdScroll() { const hi = $('cmdHi'), inp = $('cmdIn'); if (hi && inp) hi.scrollLeft = inp.scrollLeft; }
function cmdPickSug(i) {
  const s = CMD_SUGS[i]; if (!s) return;
  if (s.run) { closeCmd(); cmdExec(s.run); return; }
  const inp = $('cmdIn'); inp.value = s.fill || ''; CMD_SEL = -1; CMD_HELP_OPEN = false; cmdInput(); inp.focus();
  try { inp.setSelectionRange(inp.value.length, inp.value.length); } catch (_) { }
}
function cmdFill(v) { const inp = $('cmdIn'); if (!inp) return; inp.value = v; CMD_SEL = -1; CMD_HELP_OPEN = false; cmdInput(); inp.focus(); }
function cmdToggleHelp() { CMD_HELP_OPEN = !CMD_HELP_OPEN; cmdInput(); }
function cmdRenderSugs(raw, parsed) {
  const box = $('cmdList'); if (!box) return;
  const q = raw.trim().toLowerCase();
  CMD_SUGS = []; let html = '';
  if (!q) {
    const primary = CMD_EXAMPLES.slice(0, 7);
    html += '<div style="display:flex;align-items:center;gap:14px;padding:10px 14px;border-top:1px solid var(--line);background:#000">'
      + '<div style="display:flex;align-items:center;gap:18px;flex:1;overflow:hidden;white-space:nowrap">'
      + primary.map(ex => `<span onclick="cmdFill('${ex.fill}')" style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;font-size:12px;color:var(--mute);flex-shrink:0"><b style="color:${ex.col};font-weight:600">${ex.sh}</b>${ex.title}</span>`).join('')
      + '</div>'
      + `<button type="button" onclick="cmdToggleHelp()" title="Semua perintah" class="cmd-help-toggle" aria-pressed="${CMD_HELP_OPEN}">?</button>`
      + '</div>';
    if (CMD_HELP_OPEN) {
      html += '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:1px;border-top:1px solid color-mix(in srgb,#3dffb0 32%,var(--line));background:color-mix(in srgb,#3dffb0 32%,var(--line))">'
        + CMD_EXAMPLES.map(ex => `<div onclick="cmdFill('${ex.fill}')" style="display:flex;flex-direction:column;gap:2px;padding:8px 12px;background:#07080b;cursor:pointer" onmouseenter="this.style.background='#12141c'" onmouseleave="this.style.background='#07080b'"><div style="display:flex;align-items:baseline;gap:7px;font-size:12px"><b style="color:${ex.col};font-weight:600">${ex.sh}</b><span style="color:var(--text)">${ex.title}</span></div><small style="color:var(--mute);font-size:11px">${esc(ex.ex)}</small></div>`).join('')
        + `<section class="cmd-other-help"><b>Lainnya</b><div>
          <button type="button" onclick="cmdFill('preset ')"><b>preset &lt;nama&gt;</b><small>Pindah ke preset yang sudah ada. Contoh: preset Utama.</small></button>
          <button type="button" onclick="cmdFill('reset')"><b>reset</b><small>Buka dialog simpan sebelum reset match.</small></button>
          <button type="button" onclick="cmdFill('simpan match')"><b>simpan match</b><small>Buka dialog simpan match saat ini.</small></button>
          <button type="button" onclick="cmdFill('putus rantai')"><b>putus rantai</b><small>Mulai ulang hubungan antar-scan, tanpa reset match.</small></button>
          <button type="button" onclick="cmdFill('catatan')"><b>catatan</b><small>Buka daftar catatan.</small></button>
          <button type="button" onclick="cmdFill('buka blacklist')"><b>buka blacklist</b><small>Buka tab Blacklist di Validitas Trap.</small></button>
          <button type="button" onclick="cmdFill('afk')"><b>afk</b><small>Aktifkan atau matikan Klik Tanpa Pindah Fokus di desktop.</small></button>
          <button type="button" onclick="cmdFill('hide')"><b>hide</b><small>Aktifkan atau matikan Sembunyikan dari Share Screen saat Bridge tersambung.</small></button>
          <div><b>&#92;&lt;teks&gt;</b><small>Paksa teks jadi catatan. Contoh: &#92;reset menyimpan kata “reset” sebagai catatan.</small></div>
        </div></section></div>`;
    }
    if (CMD_HIST.length && !CMD_HELP_OPEN) {
      CMD_HIST.slice(0, 4).forEach(h => {
        const idx = CMD_SUGS.length, hp = cmdParse(h);
        CMD_SUGS.push({ run: h, fill: h });
        html += `<button type="button" class="cmdrow${CMD_SEL === idx ? ' on' : ''}" data-ci="${idx}" style="--rc:${hp.color || 'var(--mute)'}" onclick="cmdPickSug(${idx})" onmousemove="CMD_SEL=${idx};cmdMark()"><span class="ms">history</span><span class="cmdrt"><b>${esc(h)}</b></span><span class="cmdex">${esc(hp.badge || '')}</span></button>`;
      });
    }
  } else if (parsed.kind === 'trap' && GROUPS.length) {
    GROUPS.slice(0, 8).forEach((g, i) => {
      const idx = CMD_SUGS.length, nm = `#${i + 1}${g.name ? ' ' + g.name : ''}`;
      const base = raw.replace(/\s+(?:#[^\s#@]+|(?:ke\s+grup|grup|ke)\s+[^\s#@]+)\s*$/i, '').trim();
      CMD_SUGS.push({ fill: `${base} #${i + 1}` });
      html += `<button type="button" class="cmdrow${CMD_SEL === idx ? ' on' : ''}" data-ci="${idx}" style="--rc:${gcolor(i)}" onclick="cmdPickSug(${idx})" onmousemove="CMD_SEL=${idx};cmdMark()"><span class="ms">folder</span><span class="cmdrt"><b style="color:${gcolor(i)}">${esc(nm)}</b><small>${g.suffixes.length}</small></span><span class="cmdex">#${i + 1}</span></button>`;
    });
  } else {
    const hit = CMD_EXAMPLES.filter(ex => ex.title.toLowerCase().includes(q) || ex.sh.toLowerCase().includes(q) || ex.ex.toLowerCase().includes(q));
    hit.slice(0, 5).forEach(ex => {
      const idx = CMD_SUGS.length;
      CMD_SUGS.push({ fill: ex.fill });
      html += `<button type="button" class="cmdrow${CMD_SEL === idx ? ' on' : ''}" data-ci="${idx}" style="--rc:${ex.col}" onclick="cmdPickSug(${idx})" onmousemove="CMD_SEL=${idx};cmdMark()"><span class="ms">${ex.ico}</span><span class="cmdrt"><b>${esc(ex.title)}</b></span><span class="cmdex">${esc(ex.ex)}</span></button>`;
    });
  }
  box.innerHTML = html; box.style.display = html ? '' : 'none';
}
function cmdMark() { document.querySelectorAll('#cmdList .cmdrow').forEach(b => b.classList.toggle('on', +b.dataset.ci === CMD_SEL)); }
function cmdInput() {
  const inp = $('cmdIn'), hi = $('cmdHi'), prev = $('cmdPrev'), card = $('cmdCard'); if (!inp) return;
  const raw = inp.value, p = cmdParse(raw);
  if (raw.trim()) CMD_HELP_OPEN = false;
  const col = p.color || '#3dffb0';
  if (card) card.style.setProperty('--pc', col);
  if (hi) { hi.innerHTML = cmdHighlight(raw, p.spans); cmdScroll(); }
  if (prev) {
    if (p.kind === 'empty') { prev.style.display = 'none'; prev.innerHTML = ''; }
    else {
      prev.style.display = 'flex';
      prev.style.setProperty('--pc', col);
      prev.innerHTML = `<span style="color:${col};font-weight:600;font-size:12px;margin-right:4px;flex-shrink:0">${esc(p.badge || '')}</span><div class="cmdpt"><b>${esc(p.title || '')}</b>${p.sub ? `<small>${esc(p.sub)}</small>` : ''}</div>${p.ok ? '<button type="button" class="cmdgo" onclick="cmdRunNow()">Enter</button>' : ''}`;
    }
  }
  CMD_SEL = -1; cmdRenderSugs(raw, p);
}
function cmdRunNow() { const inp = $('cmdIn'); if (!inp) return; if (cmdExec(inp.value, false)) closeCmd(); }
function cmdKey(e) {
  if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeCmd(); return; }
  if (e.key === 'ArrowDown' && CMD_SUGS.length) { e.preventDefault(); CMD_SEL = (CMD_SEL + 1) % CMD_SUGS.length; cmdMark(); return; }
  if (e.key === 'ArrowUp' && CMD_SUGS.length) { e.preventDefault(); CMD_SEL = CMD_SEL <= 0 ? CMD_SUGS.length - 1 : CMD_SEL - 1; cmdMark(); return; }
  if (e.key === 'Tab' && CMD_SUGS.length) { e.preventDefault(); cmdPickSug(CMD_SEL >= 0 ? CMD_SEL : 0); return; }
  if (e.key === 'Enter') {
    e.preventDefault();
    if (CMD_SEL >= 0 && CMD_SUGS[CMD_SEL]) { cmdPickSug(CMD_SEL); return; }
    cmdRunNow();
  }
}

// ---- header semua popup: tetap di atas saat isi digulir, selebar kartu, dengan garis di bawahnya ----
function fixModalHeaders() {
  document.querySelectorAll('[id$="Modal"]').forEach(m => {
    const card = m.firstElementChild, hd = card && card.firstElementChild; if (!card || !hd || card.dataset.hdr) return;
    if (!hd.matches('.mhead,.mtitle') && !hd.querySelector('button[onclick*="lose"], button[title="Tutup"], button[title="Kembali"], button[aria-label="Tutup"], button[aria-label="Kembali"]')) return;
    card.dataset.hdr = '1';
    const cs = getComputedStyle(card), hs = getComputedStyle(hd), px = v => parseFloat(v) || 0;
    const pt = px(cs.paddingTop), pl = px(cs.paddingLeft), pr = px(cs.paddingRight);
    const hpl = pl + px(hs.paddingLeft) || 16;
    hd.classList.add('mhd');
    hd.style.margin = `${-pt}px ${-pr}px 0 ${-pl}px`;
    hd.style.top = `${-pt}px`;      // sticky dihitung dari tepi isi kartu (di luar padding), jadi geser naik setinggi padding atas
    hd.style.padding = `0 0 0 ${hpl}px`;
  });
}
fixModalHeaders();

// Keep scrollbar indicators above the content without reserving a scrollbar gutter.
(function () {
  const axes = [
    { client:'clientHeight', size:'scrollHeight', position:'scrollTop', overflow:'overflowY', pointer:'clientY', vertical:true },
    { client:'clientWidth', size:'scrollWidth', position:'scrollLeft', overflow:'overflowX', pointer:'clientX', vertical:false }
  ];
  let host, frame, hideTimer, drag;
  for (const axis of axes) {
    const thumb = axis.thumb = document.createElement('div');
    thumb.className = 'overlay-scroll-thumb' + (axis.vertical ? '' : ' horizontal');
    thumb.setAttribute('aria-hidden', 'true');
    thumb.hidden = true;
    document.body.append(thumb);
    thumb.addEventListener('pointerdown', event => {
      if (!host || event.button !== 0) return;
      event.preventDefault();
      thumb.setPointerCapture(event.pointerId);
      drag = { axis, origin:event[axis.pointer], offset:host[axis.position] };
      clearTimeout(hideTimer);
    });
    thumb.addEventListener('pointermove', event => {
      if (drag?.axis !== axis) return;
      host[axis.position] = drag.offset + (event[axis.pointer] - drag.origin) * axis.scrollPerPixel;
    });
    thumb.addEventListener('lostpointercapture', () => { drag = null; refresh(host); });
  }
  const root = document.scrollingElement;
  const scrolls = (element, axis) => element[axis.size] > element[axis.client] + 1 &&
    (element === root || /auto|scroll|overlay/.test(getComputedStyle(element)[axis.overflow]));
  function refresh(element) {
    if (!element?.isConnected) return;
    if (!drag) host = element;
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      const rect = host === root ? {top:0,left:0,right:innerWidth,bottom:innerHeight} : host.getBoundingClientRect();
      const layer = host.closest('dialog[open]') || document.body;
      for (const axis of axes) {
        const {thumb, vertical} = axis;
        if (!scrolls(host, axis)) { thumb.hidden = true; continue; }
        if (thumb.parentNode !== layer) layer.append(thumb);
        const visible = host[axis.client], distance = host[axis.size] - visible;
        const track = visible - 4;
        if (track < 24) { thumb.hidden = true; continue; }
        const length = Math.max(20, track * visible / host[axis.size]);
        axis.scrollPerPixel = distance / (track - length || 1);
        const along = (vertical ? rect.top : rect.left) + 2 + host[axis.position] / axis.scrollPerPixel;
        thumb.style.top = (vertical ? along : rect.bottom - 9) + 'px';
        thumb.style.left = (vertical ? rect.right - 9 : along) + 'px';
        thumb.style[vertical ? 'height' : 'width'] = length + 'px';
        thumb.hidden = false;
      }
      if (!drag) {
        clearTimeout(hideTimer);
        hideTimer = setTimeout(() => axes.forEach(axis => { axis.thumb.hidden = true; }), 1050);
      }
    });
  }
  document.addEventListener('scroll', event => refresh(event.target === document ? root : event.target), true);
  document.addEventListener('pointerover', event => {
    if (event.target.closest?.('.overlay-scroll-thumb')) return;
    for (let element = event.target; element instanceof Element; element = element.parentElement) {
      if (axes.some(axis => scrolls(element, axis))) { refresh(element); return; }
    }
  });
  window.addEventListener('resize', () => { if (host) refresh(host); });
})();

(function setupPageFind() {
  const bar = $('pageFind'), query = $('pageFindQuery'), count = $('pageFindCount');
  if (!bar?.showPopover || !globalThis.CSS?.highlights || !globalThis.Highlight) return;

  const steps = [...bar.querySelectorAll('[data-find-step]')];
  const excluded = '#pageFind,#ctx,#tip,#toast,.selmenu,.ms,svg,script,style,textarea,select,[aria-hidden="true"]';
  let scope, previousFocus, matches = [], index = -1, timer = 0, searched = '';

  function activeScope() {
    const dialogs = document.querySelectorAll('dialog:modal');
    if (dialogs.length) return dialogs[dialogs.length - 1];
    let top = document.body, z = -Infinity;
    for (const scrim of document.querySelectorAll('.scrim')) {
      if (!scrim.getClientRects().length) continue;
      const level = Number(getComputedStyle(scrim).zIndex) || 0;
      if (level >= z) { top = scrim; z = level; }
    }
    return top;
  }

  function collect(root, pattern) {
    const found = [];
    let content = '', pieces = [];
    function flush() {
      if (!pieces.length) return;
      pattern.lastIndex = 0;
      let first = 0, last = 0;
      for (const hit of content.matchAll(pattern)) {
        const end = hit.index + hit[0].length;
        while (pieces[first].end <= hit.index) first++;
        last = Math.max(first,last);
        while (pieces[last].end < end) last++;
        const range = document.createRange();
        range.setStart(pieces[first].node,hit.index - pieces[first].start);
        range.setEnd(pieces[last].node,end - pieces[last].start);
        found.push(range);
      }
      content = '';
      pieces = [];
    }
    function visit(element) {
      if (element.matches(excluded)) return;
      const style = getComputedStyle(element);
      if (style.display === 'none' || style.visibility === 'hidden' || style.contentVisibility === 'hidden') return;
      const boundary = !/^(inline|contents)$/.test(style.display) || element.tagName === 'BR';
      if (boundary) flush();
      for (const node of element.childNodes) {
        if (node.nodeType === Node.ELEMENT_NODE) visit(node);
        if (node.nodeType === Node.TEXT_NODE && node.data) {
          const start = content.length;
          content += node.data;
          pieces.push({node,start,end:content.length});
        }
      }
      if (boundary) flush();
    }
    visit(root);
    flush();
    return found;
  }

  function selectMatch(scroll) {
    const range = matches[index];
    for (const step of steps) step.disabled = matches.length < 2;
    count.textContent = matches.length ? `${index + 1}/${matches.length}` : query.value.trim() ? '0 hasil' : '';
    CSS.highlights.delete('page-find-current');
    if (!range) return;
    const current = new Highlight(range);
    current.priority = 1;
    CSS.highlights.set('page-find-current',current);
    if (scroll) range.startContainer.parentElement.scrollIntoView({block:'center',inline:'nearest'});
  }

  function refresh(reset = false, scroll = false) {
    clearTimeout(timer);
    const next = activeScope();
    if (scope !== next) {
      const focused = bar.contains(document.activeElement);
      scope = next;
      const host = scope.matches('dialog') ? scope : document.body;
      if (bar.parentElement !== host) {
        host.append(bar);
        bar.showPopover();
        if (focused) query.focus({preventScroll:true});
      }
      reset = true;
    }
    searched = query.value;
    const text = searched.trim();
    const literal = text.split(/\s+/).map(part=>part.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')).join('\\s+');
    const old = matches[index];
    matches = literal ? collect(scope,new RegExp(literal,'giu')) : [];
    const same = reset || !old ? -1 : matches.findIndex(range =>
      range.startContainer === old.startContainer && range.startOffset === old.startOffset);
    index = matches.length ? same < 0 ? 0 : same : -1;
    CSS.highlights.delete('page-find-all');
    if (matches.length) {
      const all = new Highlight();
      for (const range of matches) all.add(range);
      CSS.highlights.set('page-find-all',all);
    }
    selectMatch(scroll);
  }

  const changes = new MutationObserver(records => {
    if (!records.some(record => {
      const element = record.target.nodeType === Node.ELEMENT_NODE ? record.target : record.target.parentElement;
      return element && !element.closest(excluded) && (!scope || scope.contains(element) ||
        record.type === 'attributes' && element.matches('.scrim,dialog'));
    })) return;
    clearTimeout(timer);
    const addedTrapRows = records.some(record => record.target === $('clnList') && record.addedNodes.length);
    const scroll = addedTrapRows && !matches.length && query === document.activeElement;
    timer = setTimeout(()=>refresh(false,scroll),120);
  });

  function open() {
    hideMenu();
    selClose();
    if (!bar.matches(':popover-open')) {
      previousFocus = document.activeElement;
      const selected = getSelection()?.toString().trim();
      if (selected && selected.length <= 180) query.value = selected;
      scope = activeScope();
      (scope.matches('dialog') ? scope : document.body).append(bar);
      bar.showPopover();
      refresh(true,true);
      changes.observe(document.body,{subtree:true,childList:true,characterData:true,attributes:true,attributeFilter:['hidden','open','style']});
    }
    query.focus({preventScroll:true});
    query.select();
  }

  function close() {
    changes.disconnect();
    clearTimeout(timer);
    bar.hidePopover();
    if (bar.parentElement !== document.body) document.body.append(bar);
    CSS.highlights.delete('page-find-all');
    CSS.highlights.delete('page-find-current');
    matches = [];
    index = -1;
    if (previousFocus?.isConnected) previousFocus.focus({preventScroll:true});
  }

  function step(direction) {
    if (searched !== query.value) { refresh(true,true); return; }
    if (!matches.length) return;
    index = (index + direction + matches.length) % matches.length;
    selectMatch(true);
  }

  query.addEventListener('input', () => {
    clearTimeout(timer);
    timer = setTimeout(()=>refresh(true,true),90);
  });
  for (const button of steps) button.addEventListener('click',()=>step(Number(button.dataset.findStep)));
  $('pageFindClose').addEventListener('click',close);
  window.addEventListener('keydown',event=>{
    if (event.isComposing || SC_REC || OCR_REC) return;
    const opened = bar.matches(':popover-open');
    const shortcut = (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'f';
    const navigate = opened && (event.key === 'F3' || event.key === 'Enter' && event.target === query);
    if (!shortcut && !navigate && !(opened && event.key === 'Escape')) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (shortcut) open();
    else if (navigate) step(event.shiftKey ? -1 : 1);
    else close();
  },true);
})();
