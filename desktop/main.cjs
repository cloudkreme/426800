const { app, BrowserWindow, net, protocol, shell } = require('electron');
const { randomBytes } = require('node:crypto');
const { getUpdate, stageUpdate, activateUpdate } = require('./update.cjs');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const BRIDGE_TOKEN = randomBytes(32).toString('hex');
const APP_URL = 'app://desktop';
const APP_VERSION = require('./package.json').version;
const UPDATES_DIR = path.join(app.getAppPath(), 'updates');
const SESSION_URL = 'https://426800.vercel.app/api/bundle?session=1';
const PATCH_EXTENSION = '.426800patch';
const PATCH_PROG_ID = '426800.Patch';
let pendingPatch;

function patchFromArgs(args) {
  const index = args.indexOf('--open-patch');
  const file = index < 0 ? null : args[index + 1];
  return file && /^[a-z]:[\\/]/i.test(file) && path.extname(file).toLowerCase() === PATCH_EXTENSION ? file : null;
}

function registerPatchAssociation() {
  const base = 'HKCU\\Software\\Classes\\';
  const entries = [
    [base + PATCH_EXTENSION, PATCH_PROG_ID],
    [base + PATCH_PROG_ID, 'Pembaruan 426800'],
    [base + PATCH_PROG_ID + '\\shell\\open\\command', '"' + process.execPath + '" --open-patch "%1"']
  ];
  for (const [key, value] of entries) {
    const reg = spawn(path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'reg.exe'),
      ['add', key, '/ve', '/t', 'REG_SZ', '/d', value, '/f'], { windowsHide:true, stdio:'ignore' });
    reg.on('error', error => console.warn('Patch association:', error.message));
  }
}
const WEB_FILES = new Set([
  '/index.html', '/config.js', '/css/style.css', '/favicon-42.svg',
  '/js/gate.js', '/js/supabase.js', '/api/_bundle/app.html', '/api/_bundle/app.js',
  '/discord_cek_kata.user.js'
]);
const CSP = [
  "default-src 'self'",
  "script-src 'self' 'unsafe-inline'",
  "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
  "font-src 'self' https://fonts.gstatic.com",
  "connect-src 'self' https: ws://127.0.0.1:6789",
  "img-src 'self' data: https:",
  "base-uri 'none'",
  "object-src 'none'",
  "frame-src 'none'",
  "form-action 'none'"
].join('; ');

protocol.registerSchemesAsPrivileged([{
  scheme: 'app',
  privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true }
}]);

async function desktopProtocol(request) {
  const url = new URL(request.url);
  if (url.host !== 'desktop') return new Response(null, { status: 404 });
  if (url.pathname === '/api/desktop-window' && request.method === 'POST') {
    if (request.headers.get('X-426800-Bridge') !== BRIDGE_TOKEN) return new Response(null, { status: 403 });
    try {
      const options = await request.json();
      if (!mainWindow || mainWindow.isDestroyed()) return new Response(null, { status: 409 });
      if (typeof options.hideCapture === 'boolean' && process.platform === 'win32') {
        mainWindow.setContentProtection(options.hideCapture);
      }
      if (typeof options.keepGameFocus === 'boolean' && process.platform === 'win32') {
        setKeepGameFocus(mainWindow, options.keepGameFocus);
      }
      return new Response(null, { status: 204 });
    } catch { return new Response(null, { status: 400 }); }
  }
  if (request.method !== 'GET') return new Response(null, { status: 404 });
  if (url.pathname === '/api/bridge-token') {
    return new Response(BRIDGE_TOKEN, { headers: { 'Cache-Control': 'no-store' } });
  }
  if (url.pathname === '/api/bridge-status') {
    return Response.json({ running: Boolean(bridge?.pid && bridge.exitCode === null && !bridge.killed) },
      { headers: { 'Cache-Control': 'no-store' } });
  }
  if (url.pathname === '/api/app-release') {
    return Response.json({ version: APP_VERSION, notes: require('./release-notes.json') });
  }
  if (url.pathname === '/api/drop-patch' && request.method === 'POST') {
    if (request.headers.get('X-426800-Bridge') !== BRIDGE_TOKEN) return new Response(null, { status: 403 });
    const authorization = request.headers.get('Authorization');
    if (!authorization?.startsWith('Bearer ')) return new Response(null, { status: 401 });
    if (!request.body) return new Response(null, { status: 400 });
    if (checkingUpdate || installingUpdate) return new Response(null, { status: 409 });
    checkingUpdate = true;
    try {
      readyUpdate = await stageUpdate({ fetch: net.fetch, authorization, installedVersion: APP_VERSION,
        updatesDir: UPDATES_DIR, bootstrapDir: app.getAppPath(), patchBody: request.body }) || readyUpdate;
      return new Response(null, { status: readyUpdate ? 204 : 404 });
    } catch (error) {
      console.warn('Dropped desktop patch:', error.message);
      return new Response(null, { status: 422 });
    } finally {
      checkingUpdate = false;
    }
  }
  const updateResource = url.pathname === '/api/bundle' && url.searchParams.get('desktop');
  if (updateResource === 'update' || updateResource === 'payload') {
    const authorization = request.headers.get('Authorization');
    if (!authorization?.startsWith('Bearer ')) return new Response(null, { status: 401 });
    const sha = url.searchParams.get('sha') || '';
    if (updateResource === 'payload' && !/^[a-f0-9]{64}$/.test(sha)) return new Response(null, { status: 400 });
    const params = new URLSearchParams({ runtime: '1', desktop: updateResource });
    if (sha) params.set('sha', sha);
    try {
      return await net.fetch('https://426800.vercel.app/api/bundle?' + params, {
        headers: { Authorization: authorization }, redirect: 'error', signal: AbortSignal.timeout(45000)
      });
    } catch {
      return new Response(null, { status: 503 });
    }
  }
  if (url.pathname === '/api/bundle' && url.searchParams.get('desktop') === 'installer') {
    const authorization = request.headers.get('Authorization');
    if (!authorization?.startsWith('Bearer ')) return new Response(null, { status: 401 });
    try {
      return await net.fetch('https://426800.vercel.app/api/bundle?desktop=installer', {
        headers: { Authorization: authorization }, redirect: 'error', signal: AbortSignal.timeout(12000)
      });
    } catch {
      return new Response(null, { status: 503 });
    }
  }
  if (url.pathname === '/api/session' || url.pathname === '/api/update-check') {
    const updating = url.pathname === '/api/update-check';
    if (updating && request.headers.get('X-426800-Bridge') !== BRIDGE_TOKEN) return new Response(null, { status: 403 });
    const authorization = request.headers.get('Authorization');
    if (!authorization?.startsWith('Bearer ')) return new Response(null, { status: 401 });
    try {
      const check = await net.fetch(SESSION_URL, {
        headers: { Authorization: authorization },
        redirect: 'error',
        signal: AbortSignal.timeout(12000)
      });
      // Older Vercel deployments respond with the full bundle after the same check.
      await check.body?.cancel();
      if (updating && check.ok && process.platform === 'win32' && app.isPackaged) checkForUpdate(authorization, url.searchParams.get('manual') === '1');
      return new Response(null, { status: check.ok ? 204 : check.status });
    } catch {
      return new Response(null, { status: 503 });
    }
  }
  if (!WEB_FILES.has(url.pathname)) return new Response(null, { status: 404 });
  const filepath = path.join(__dirname, 'site', url.pathname.slice(1));
  const file = await net.fetch(pathToFileURL(filepath).href);
  const headers = new Headers(file.headers);
  headers.set('Content-Security-Policy', CSP);
  headers.set('X-Content-Type-Options', 'nosniff');
  const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml' };
  headers.set('Content-Type', types[path.extname(filepath)] + '; charset=utf-8');
  return new Response(file.body, { status: file.status, headers });
}

let focusMode = null;

function setKeepGameFocus(window, enabled) {
  if (enabled) {
    if (focusMode) return;
    const wasAlwaysOnTop = window.isAlwaysOnTop();
    window.setAlwaysOnTop(true);
    window.setFocusable(false);
    if (window.isFocused()) window.blur();
    window.showInactive();
    focusMode = { wasAlwaysOnTop };
    return;
  }
  if (!focusMode) return;
  window.setFocusable(true);
  window.setAlwaysOnTop(focusMode.wasAlwaysOnTop);
  focusMode = null;
}

let bridge;
let mainWindow;
let checkingUpdate = false;
let readyUpdate;
let installingUpdate = false;
const offeredUpdates = new Set();

function captureProtectionEnabled() {
  try {
    const config = path.join(app.getPath('appData'), '426800', 'config.json');
    return JSON.parse(fs.readFileSync(config, 'utf8')).hide_capture !== false;
  } catch { return true; }
}

async function checkForUpdate(authorization, manual = false) {
  if (checkingUpdate || installingUpdate) return;
  checkingUpdate = true;
  const config = { fetch: net.fetch, authorization, installedVersion: APP_VERSION };
  const patchAtStart = pendingPatch;
  let loadingPatch = false;
  try {
    const receipt = path.join(__dirname, 'update-complete.txt');
    if (mainWindow && !mainWindow.isDestroyed() && fs.existsSync(receipt) &&
        fs.readFileSync(receipt, 'utf8').trim() === config.installedVersion) {
      const receiptResult = await showWhatsNew(mainWindow, config.installedVersion, require('./release-notes.json'), true);
      if (receiptResult === 'defer') return;
      fs.rmSync(receipt, { force: true });
    }
    const window = mainWindow;
    if (!window || window.isDestroyed()) return;
    if (readyUpdate) {
      await showReadyUpdate(window);
      return;
    }
    if (pendingPatch) {
      const patchFile = pendingPatch;
      pendingPatch = null;
      loadingPatch = true;
      readyUpdate = await stageUpdate({ ...config, patchFile, updatesDir: UPDATES_DIR, bootstrapDir: app.getAppPath() });
      if (readyUpdate) await showReadyUpdate(window);
      else await showUpdateDialog(window, { title:'Patch Tidak Tersedia', notes:['Feed pembaruan tidak menawarkan versi yang lebih baru.'], action:'Tutup' });
      return;
    }
    const release = await getUpdate(config);
    if (!release || (!manual && offeredUpdates.has(release.sha256)) || window.isDestroyed()) return;
    const offer = await showWhatsNew(window, release.version, release.notes);
    if (offer === 'defer') return;
    if (offer === 'patch' && !window.isDestroyed()) {
      offeredUpdates.add(release.sha256);
      await window.webContents.executeJavaScript('window.openManualDownload()');
      return;
    }
    if (offer !== 'apply' || window.isDestroyed()) {
      offeredUpdates.add(release.sha256);
      return;
    }
    readyUpdate = await stageUpdate({
      ...config,
      expectedRelease: release,
      onProgress: percent => { if (!window.isDestroyed()) window.setProgressBar(percent / 100); },
      updatesDir: UPDATES_DIR,
      bootstrapDir: app.getAppPath()
    });
    if (readyUpdate && !window.isDestroyed()) await showReadyUpdate(window);
  } catch (error) {
    console.warn('Desktop update:', error.message);
    if (mainWindow && !mainWindow.isDestroyed()) {
      showUpdateDialog(mainWindow, {
        title: 'Pembaruan Gagal',
        heading: 'Pembaruan gagal',
        notes: [loadingPatch ? 'Patch tidak cocok dengan rilis terbaru atau tidak bisa dibaca. Unduh patch terbaru dari menu Unduh.' :
          'Unduh patch manual dari menu Unduh, atau coba pembaruan aplikasi lagi.'],
        action: 'Tutup'
      }).catch(() => {});
    }
  } finally {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.setProgressBar(-1);
    checkingUpdate = false;
    if (pendingPatch && pendingPatch !== patchAtStart && mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.executeJavaScript('window.checkDesktopUpdateWhenIdle?.(true)').catch(() => {});
    }
  }
}

async function showReadyUpdate(window) {
  window.setProgressBar(-1);
  const result = await showUpdateDialog(window, {
    title: 'v' + readyUpdate.version + ' siap dipasang. Muat ulang?',
    action: 'Muat Ulang'
  });
  if (result !== 'apply' || window.isDestroyed()) return;
  installingUpdate = true;
  try { await activateUpdate(UPDATES_DIR, readyUpdate); }
  finally { installingUpdate = false; }
  const args = process.argv.slice(1);
  const patchIndex = args.indexOf('--open-patch');
  if (patchIndex >= 0) args.splice(patchIndex, 2);
  app.relaunch({ args });
  app.quit();
}

function showWhatsNew(window, version, notes, installed = false) {
  return showUpdateDialog(window, {
    title: installed ? 'Yang Baru di 426800' : 'Update Tersedia',
    heading: 'Versi ' + version,
    notes,
    action: installed ? 'Update Berhasil' : 'Update Otomatis',
    installed,
    offerPatch: !installed
  });
}

async function showUpdateDialog(window, content) {
  return window.webContents.executeJavaScript('window.showDesktopUpdateDialog(' + JSON.stringify(content) + ')');
}

function startBridge() {
  const data = path.join(app.getPath('userData'), 'bridge');
  fs.mkdirSync(data, { recursive: true });
  const log = path.join(data, 'bridge.log');
  const fd = fs.openSync(log, 'w');
  try {
    const python = path.join(process.resourcesPath, 'python', 'python.exe');
    const bundledBridge = path.join(process.resourcesPath, 'bridge');
    const updatedWorker = path.join(__dirname, 'bridge.py');
    const worker = fs.existsSync(updatedWorker) ? updatedWorker : path.join(bundledBridge, 'bridge.py');
    bridge = spawn(python, ['-u', worker], {
      cwd: data,
      env: { ...process.env, WH_DESKTOP: '1', WH_DESKTOP_PID: String(process.pid), WH_BRIDGE_TOKEN: BRIDGE_TOKEN, WH_BRIDGE_DATA: data,
        WH_APP_HWND: mainWindow.getNativeWindowHandle().readBigUInt64LE().toString(),
        WH_BRIDGE_MODELS: path.join(bundledBridge, 'models'), WH_SITE_URL: 'https://426800.vercel.app',
        PYTHONNOUSERSITE: '1' },
      windowsHide: true,
      stdio: ['ignore', fd, fd]
    });
  } finally {
    fs.closeSync(fd);
  }
  bridge.on('error', error => fs.appendFileSync(log, error.message + '\n'));
}

function openWindow() {
  mainWindow = new BrowserWindow({
    title: '426800',
    show: false,
    icon: path.join(__dirname, '426800.ico'),
    width: 1260,
    height: 820,
    minWidth: 512,
    minHeight: 350,
    autoHideMenuBar: true,
    backgroundColor: '#000000',
    webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false, backgroundThrottling: false }
  });
  mainWindow.webContents.on('before-input-event', (event, input) => {
    if (input.type !== 'keyDown' || input.key !== 'F11' || input.isAutoRepeat) return;
    event.preventDefault();
    mainWindow.setFullScreen(!mainWindow.isFullScreen());
  });
  mainWindow.webContents.on('render-process-gone', () => {
    if (mainWindow && !mainWindow.isDestroyed()) setKeepGameFocus(mainWindow,false);
  });
  mainWindow.webContents.on('did-start-navigation', (_event, _url, isInPlace, isMainFrame) => {
    if (isMainFrame && !isInPlace && mainWindow && !mainWindow.isDestroyed()) setKeepGameFocus(mainWindow,false);
  });
  mainWindow.webContents.on('will-navigate', (event, target) => {
    const url = new URL(target);
    if (url.protocol !== 'app:' || url.host !== 'desktop' || url.pathname !== '/index.html') event.preventDefault();
  });
  mainWindow.webContents.on('will-redirect', event => event.preventDefault());
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (new URL(url).protocol === 'https:') shell.openExternal(url).catch(() => {});
    return { action: 'deny' };
  });
  if (process.platform === 'win32') mainWindow.setContentProtection(captureProtectionEnabled());
  mainWindow.once('ready-to-show', () => mainWindow?.show());
  mainWindow.loadURL(APP_URL + '/index.html');
  mainWindow.on('closed', () => { mainWindow = null; focusMode = null; });
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  if (process.platform === 'win32') pendingPatch = patchFromArgs(process.argv);
  app.on('second-instance', (_event, argv) => {
    const patch = process.platform === 'win32' && patchFromArgs(argv);
    if (patch) {
      pendingPatch = patch;
      mainWindow?.webContents.executeJavaScript('window.checkDesktopUpdateWhenIdle?.(true)').catch(() => {});
    }
    if (focusMode && mainWindow) {
      setKeepGameFocus(mainWindow,false);
      mainWindow.webContents.executeJavaScript('window.resetKeepGameFocus?.()').catch(() => {});
    }
    if (mainWindow?.isMinimized()) mainWindow.restore();
    mainWindow?.focus();
  });
  app.whenReady().then(() => {
    app.setAppUserModelId('426800');
    protocol.handle('app', desktopProtocol);
    openWindow();
    if (process.platform === 'win32') {
      if (app.isPackaged) registerPatchAssociation();
      startBridge();
    }
  });
  app.on('window-all-closed', () => app.quit());
  app.on('before-quit', () => bridge?.kill());
}
