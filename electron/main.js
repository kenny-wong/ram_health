// The desktop app: Electron starts the RAM Health server (Python) and shows its page in a window of its own.
//
// The installed app runs the Python that comes with the installer (resources/python, copied from a Python
// install by scripts/bundle-python.mjs) and the code in resources/app, so the PC needs no Python of its own.
// A development copy (`npm run app`) runs the repo's code with the Python on PATH.
//
// Closing the window keeps the app in the tray, where it goes on watching: when paging to disk starts, the server
// raises an alert (GET /api/paging) and the app shows it once as a desktop notification. The tray icon shows the
// GPU's power draw in watts (drawn by tray-icon.js), with the GPU's figures in its tooltip.

import { app, BrowserWindow, Menu, Notification, Tray, dialog, nativeImage, screen, shell } from 'electron';
import { execFile, spawn } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { wattsIcon, wattsText } from './tray-icon.js';

const NAME = 'RAM Health';
// 7789 is the scripts' (ram_health.cmd, ram_health.sh), so the installed app and a development copy run beside it.
const PORT = app.isPackaged ? 7790 : 7791;
const ROOT = fileURLToPath(new URL('..', import.meta.url));
const CODE = app.isPackaged ? join(process.resourcesPath, 'app') : ROOT;
const STATE = join(process.env.LOCALAPPDATA || app.getPath('appData'), app.isPackaged ? NAME : `${NAME} (development)`);
const devIcon = join(ROOT, 'build', 'icon.png');
const ICON = join(CODE, 'web', 'icon-192.png');    // in resources/app/web when installed
const SETTINGS = join(STATE, 'settings.json');
const POLL_MS = 5000;
const HIDDEN = process.argv.includes('--hidden'); // started with Windows: tray only, no window
const LOGIN_ARGS = ['--hidden'];
const STARTED = Date.now() / 1000;

app.setPath('userData', join(STATE, 'window'));
app.setAppUserModelId(app.isPackaged ? 'io.github.kenny-wong.ram-health' : 'io.github.kenny-wong.ram-health.dev');

let win = null;
let server = null;
let quitting = false;
let tray = null;
let address = null;
let settings = loadSettings();
const shown = new Set();   // alerts already shown, as "<server start>:<id>"

function loadSettings() {
  const defaults = { notify: true, trayHintShown: false, trayWatts: true };
  try {
    return { ...defaults, ...JSON.parse(readFileSync(SETTINGS, 'utf8')) };
  } catch {
    return defaults;
  }
}

function saveSettings() {
  try {
    mkdirSync(STATE, { recursive: true });
    writeFileSync(SETTINGS, JSON.stringify(settings, null, 2));
  } catch { /* settings stay for this run only */ }
}

function python() {
  const bundled = join(process.resourcesPath, 'python', 'pythonw.exe');
  if (app.isPackaged && existsSync(bundled)) return bundled;
  const built = join(ROOT, 'build', 'python', 'pythonw.exe');
  if (existsSync(built)) return built;
  return process.platform === 'win32' ? 'pythonw.exe' : 'python3';
}

/** The first port from `port` that nothing listens on. */
function freePort(port, tries = 20) {
  return new Promise((resolve, reject) => {
    const probe = createServer();
    probe.once('error', () => (tries > 1 ? freePort(port + 1, tries - 1).then(resolve, reject) : reject(new Error(`No free port from ${port}`))));
    probe.listen(port, '127.0.0.1', () => probe.close(() => resolve(port)));
  });
}

function logTail() {
  try {
    return readFileSync(join(STATE, 'server.log'), 'utf8').trim().split('\n').slice(-12).join('\n');
  } catch {
    return '(no log)';
  }
}

/** Start the Python server. It runs with -c so the bundled Python, which ignores PYTHONPATH, finds the code. */
function startServer(port) {
  const boot = `import sys; sys.path.insert(0, ${JSON.stringify(CODE)}); from ramhealth import server; server.main()`;
  const child = spawn(python(), ['-B', '-c', boot], {
    cwd: CODE,
    windowsHide: true,
    stdio: 'ignore',
    env: { ...process.env, RAMHEALTH_PORT: String(port), RAMHEALTH_STATE: STATE, RAMHEALTH_SUPERVISED: '1' },
  });
  child.on('error', (err) => {
    if (quitting) return;
    dialog.showErrorBox(NAME, `RAM Health couldn’t start Python (${python()}):\n${err.message}`);
    app.exit(1);
  });
  child.on('exit', (code) => {
    if (quitting) return;
    // 3: the page's Restart server button; the server asks to be started again with the code on disk
    if (code === 3) {
      server = startServer(port);
      return;
    }
    dialog.showErrorBox(NAME, `The RAM Health server stopped (exit code ${code}).\n\n${logTail()}`);
    app.exit(1);
  });
  return child;
}

async function waitUp(address, ms = 20000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    try {
      if ((await fetch(`${address}api/version`)).ok) return true;
    } catch { /* not up yet */ }
    await new Promise((r) => setTimeout(r, 200));
  }
  return false;
}

function openWindow(address) {
  const origin = new URL(address).origin;
  win = new BrowserWindow({
    width: 1440,
    height: 950,
    title: app.isPackaged ? NAME : `${NAME} (dev)`,
    backgroundColor: '#f6f7f9',
    icon: !app.isPackaged && existsSync(devIcon) ? devIcon : undefined,
    webPreferences: { contextIsolation: true, sandbox: true, nodeIntegration: false },
  });
  // the page has no links of its own; anything else opens in the browser
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/.test(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (event, url) => {
    if (new URL(url).origin === origin) return;
    event.preventDefault();
    if (/^https?:/.test(url)) shell.openExternal(url);
  });
  win.webContents.on('before-input-event', (event, input) => {
    if (input.type !== 'keyDown') return;
    if (input.key === 'F5' || (input.control && input.key.toLowerCase() === 'r')) { win.webContents.reload(); event.preventDefault(); }
    if (input.key === 'F12' || (input.control && input.shift && input.key.toLowerCase() === 'i')) { win.webContents.toggleDevTools(); event.preventDefault(); }
  });
  win.on('page-title-updated', (event) => event.preventDefault());
  // closing hides the window: the tray icon stays and paging notifications go on
  win.on('close', (event) => {
    if (quitting) return;
    event.preventDefault();
    win.hide();
    if (!settings.trayHintShown) {
      notify('RAM Health is still running', 'It keeps watching for paging in the tray. Right-click its icon there to quit.');
      settings.trayHintShown = true;
      saveSettings();
    }
  });
  win.on('session-end', () => { quitting = true; });
  win.on('closed', () => { win = null; });
  win.loadURL(address);
}

function showWindow() {
  if (!address) return;
  if (!win) return openWindow(address);
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
}

function notify(title, body) {
  if (!Notification.isSupported()) return;
  const n = new Notification({ title, body, icon: existsSync(ICON) ? ICON : undefined });
  n.on('click', showWindow);
  n.show();
}

// ---------------------------------------------------------------- tray and paging notifications

function startsWithWindows() {
  return app.isPackaged && app.getLoginItemSettings({ args: LOGIN_ARGS }).openAtLogin;
}

function trayMenu() {
  return Menu.buildFromTemplate([
    { label: 'Open RAM Health', click: showWindow },
    { type: 'separator' },
    {
      label: 'Paging notifications', type: 'checkbox', checked: settings.notify,
      click: (item) => { settings.notify = item.checked; saveSettings(); },
    },
    {
      label: 'Start with Windows', type: 'checkbox', checked: startsWithWindows(), enabled: app.isPackaged,
      click: (item) => {
        app.setLoginItemSettings({ openAtLogin: item.checked, args: LOGIN_ARGS });
        tray.setContextMenu(trayMenu());
      },
    },
    {
      label: 'Show GPU watts in the tray', type: 'checkbox', checked: settings.trayWatts,
      click: (item) => { settings.trayWatts = item.checked; saveSettings(); updateTray(lastStatus); },
    },
    { label: 'Send a test notification', click: testNotification },
    { type: 'separator' },
    { label: 'Quit RAM Health', click: () => app.quit() },
  ]);
}

const NOTIFY_ICONS = 'HKCU\\Control Panel\\NotifyIconSettings';

function reg(args) {
  return new Promise((resolve) => execFile('reg', args, { windowsHide: true }, (err, out) => resolve(err ? '' : out)));
}

/** Windows 11 puts a new tray icon behind the ^ of hidden icons, where closing the window seems to lose the app.
 * Show ours on the taskbar the first time Explorer lists it, unless the person has chosen already (IsPromoted set,
 * 1 shown or 0 hidden, in Settings > Personalisation > Taskbar > Other system tray icons). */
async function showTrayIconOnTaskbar(tries = 6) {
  if (process.platform !== 'win32') return;
  const out = await reg(['query', NOTIFY_ICONS, '/s', '/v', 'ExecutablePath']);
  const exe = process.execPath.toLowerCase();
  // one block per key: "HKEY_CURRENT_USER\Control Panel\NotifyIconSettings\<id>" then "    ExecutablePath    REG_SZ    <exe>"
  const key = out.split(/\r?\n\r?\n/)
    .map((block) => block.trim().match(/^(HKEY_[^\r\n]+)\r?\n\s+ExecutablePath\s+REG_SZ\s+(.+)$/))
    .find((m) => m && m[2].trim().toLowerCase() === exe)?.[1].trim();
  if (!key) {
    if (tries > 1) setTimeout(() => showTrayIconOnTaskbar(tries - 1), 3000);   // Explorer adds the entry a moment later
    return;
  }
  if (/IsPromoted/.test(await reg(['query', key, '/v', 'IsPromoted']))) return;
  await reg(['add', key, '/v', 'IsPromoted', '/t', 'REG_DWORD', '/d', '1', '/f']);
}

const appIcon = () => nativeImage.createFromPath(existsSync(ICON) ? ICON : devIcon).resize({ width: 16, height: 16 });
let trayIconKey = 'app';
let lastStatus = null;

function makeTray() {
  tray = new Tray(appIcon());
  tray.setToolTip(app.isPackaged ? NAME : `${NAME} (dev)`);
  tray.setContextMenu(trayMenu());
  tray.on('click', showWindow);
  screen.on('display-metrics-changed', () => { trayIconKey = ''; updateTray(lastStatus); });   // scaling changed
  showTrayIconOnTaskbar();
}

/** The tray icon and tooltip from the server's status: the GPU's watts when it reports them and the setting is
 * on, else the app's icon. The icon is drawn at the screen's scaling (16 px at 100%, 24 at 150%, 32 at 200%) and
 * only when its figure, colour or size changed. */
function updateTray(p) {
  if (!tray) return;
  const gpu = p?.gpu;
  const watts = settings.trayWatts && gpu && gpu.power_w != null;
  const scale = screen.getPrimaryDisplay().scaleFactor || 1;
  const size = Math.round(16 * scale);
  const key = watts ? `${wattsText(gpu.power_w)}|${gpu.level}|${size}` : 'app';
  if (key !== trayIconKey) {
    trayIconKey = key;
    tray.setImage(watts ? nativeImage.createFromBuffer(wattsIcon(gpu, size), { scaleFactor: scale }) : appIcon());
  }
  const name = app.isPackaged ? NAME : `${NAME} (dev)`;
  const lines = [p?.ready ? `${name}: ${p.title}` : name];
  if (gpu) lines.push(gpu.text);
  tray.setToolTip(lines.join('\n').slice(0, 127));   // Windows cuts tooltips at 127 characters
}

async function pagingStatus() {
  const r = await fetch(`${address}api/paging`);
  return r.ok ? r.json() : null;
}

async function testNotification() {
  let now = '';
  try {
    const p = await pagingStatus();
    if (p?.ready) now = ` Right now: ${p.title}.`;
  } catch { /* the server is restarting */ }
  notify('RAM Health: test notification', `A notification like this appears when paging to disk starts.${now}`);
}

async function watchPaging() {
  try {
    const p = await pagingStatus();
    if (p?.ready) {
      lastStatus = p;
      updateTray(p);
      const a = p.alert;
      const key = a && `${p.started}:${a.id}`;
      // only alerts raised while this app runs, each once
      if (a && !shown.has(key) && a.t >= STARTED - 5) {
        shown.add(key);
        if (settings.notify) notify(a.title, a.body);
      }
    }
  } catch { /* the server is restarting; try again at the next tick */ }
  setTimeout(watchPaging, POLL_MS);
}

async function start() {
  Menu.setApplicationMenu(null);
  const port = await freePort(PORT);
  address = `http://127.0.0.1:${port}/`;
  server = startServer(port);
  if (!(await waitUp(address))) {
    dialog.showErrorBox(NAME, `The RAM Health server didn’t answer within 20 seconds.\n\n${logTail()}`);
    app.exit(1);
    return;
  }
  makeTray();
  if (!HIDDEN) openWindow(address);
  watchPaging();
}

function stopServer() {
  quitting = true;
  if (server && server.exitCode === null) server.kill();
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', showWindow);
  app.on('window-all-closed', () => { /* stays in the tray */ });
  app.on('before-quit', stopServer);
  app.on('will-quit', stopServer);
  app.whenReady().then(start).catch((err) => {
    dialog.showErrorBox(NAME, `The app couldn’t start:\n${err.stack ?? err.message}`);
    app.exit(1);
  });
}
