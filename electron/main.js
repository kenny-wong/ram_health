// The desktop app: Electron starts the RAM Health server (Python) and shows its page in a window of its own.
//
// The installed app runs the Python that comes with the installer (resources/python, copied from a Python
// install by scripts/bundle-python.mjs) and the code in resources/app, so the PC needs no Python of its own.
// A development copy (`npm run app`) runs the repo's code with the Python on PATH.

import { app, BrowserWindow, Menu, dialog, shell } from 'electron';
import { spawn } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const NAME = 'RAM Health';
// 7789 is the scripts' (ram_health.cmd, ram_health.sh), so the installed app and a development copy run beside it.
const PORT = app.isPackaged ? 7790 : 7791;
const ROOT = fileURLToPath(new URL('..', import.meta.url));
const CODE = app.isPackaged ? join(process.resourcesPath, 'app') : ROOT;
const STATE = join(process.env.LOCALAPPDATA || app.getPath('appData'), app.isPackaged ? NAME : `${NAME} (development)`);
const devIcon = join(ROOT, 'build', 'icon.png');

app.setPath('userData', join(STATE, 'window'));
app.setAppUserModelId(app.isPackaged ? 'io.github.kenny-wong.ram-health' : 'io.github.kenny-wong.ram-health.dev');

let win = null;
let server = null;
let quitting = false;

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
  win.on('closed', () => { win = null; });
  win.loadURL(address);
}

async function start() {
  Menu.setApplicationMenu(null);
  const port = await freePort(PORT);
  const address = `http://127.0.0.1:${port}/`;
  server = startServer(port);
  if (!(await waitUp(address))) {
    dialog.showErrorBox(NAME, `The RAM Health server didn’t answer within 20 seconds.\n\n${logTail()}`);
    app.exit(1);
    return;
  }
  openWindow(address);
}

function stopServer() {
  quitting = true;
  if (server && server.exitCode === null) server.kill();
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (!win) return;
    if (win.isMinimized()) win.restore();
    win.focus();
  });
  app.on('window-all-closed', () => app.quit());
  app.on('before-quit', stopServer);
  app.on('will-quit', stopServer);
  app.whenReady().then(start).catch((err) => {
    dialog.showErrorBox(NAME, `The app couldn’t start:\n${err.stack ?? err.message}`);
    app.exit(1);
  });
}
