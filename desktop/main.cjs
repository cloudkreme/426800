const { app, BrowserWindow, net, protocol, shell } = require('electron');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const APP_URL = 'app://desktop';
const SESSION_URL = 'https://426800.vercel.app/api/bundle?session=1';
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
  if (url.host !== 'desktop' || request.method !== 'GET') return new Response(null, { status: 404 });
  if (url.pathname === '/api/session') {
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

let bridge;
let mainWindow;

function startBridge() {
  const data = path.join(app.getPath('userData'), 'bridge');
  fs.mkdirSync(data, { recursive: true });
  const log = path.join(data, 'bridge.log');
  const fd = fs.openSync(log, 'w');
  try {
    const python = path.join(process.resourcesPath, 'python', 'python.exe');
    const worker = path.join(process.resourcesPath, 'bridge', 'bridge.py');
    bridge = spawn(python, ['-u', worker], {
      cwd: data,
      env: { ...process.env, WH_DESKTOP: '1', WH_BRIDGE_DATA: data, PYTHONNOUSERSITE: '1' },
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
    width: 1260,
    height: 820,
    minWidth: 460,
    minHeight: 350,
    autoHideMenuBar: true,
    backgroundColor: '#000000',
    webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false }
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
  mainWindow.loadURL(APP_URL + '/index.html');
  mainWindow.on('closed', () => { mainWindow = null; });
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow?.isMinimized()) mainWindow.restore();
    mainWindow?.focus();
  });
  app.whenReady().then(() => {
    protocol.handle('app', desktopProtocol);
    if (process.platform === 'win32') startBridge();
    openWindow();
  });
  app.on('window-all-closed', () => app.quit());
  app.on('before-quit', () => bridge?.kill());
}
