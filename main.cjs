'use strict';

const { app, BrowserWindow, dialog, ipcMain, shell } = require('electron');
const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const net = require('node:net');
const path = require('node:path');
const { spawn } = require('node:child_process');

const APP_NAME = 'Cutroom';
const isWindows = process.platform === 'win32';
let mainWindow = null;
let engineProcess = null;
let enginePort = 0;
let engineToken = '';
let isQuitting = false;
let engineLog = null;
let uiServer = null;
let uiPort = 0;
let uiOrigin = '';

app.setName(APP_NAME);
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.show();
      mainWindow.focus();
    }
  });
}

function userDataPath(...parts) {
  return path.join(app.getPath('userData'), ...parts);
}

function log(message) {
  const line = `${new Date().toISOString()} ${message}\n`;
  try {
    fs.mkdirSync(userDataPath('logs'), { recursive: true });
    fs.appendFileSync(userDataPath('logs', 'desktop.log'), line);
  } catch { /* logging must never block the application */ }
}

function reserveLocalPort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const port = server.address().port;
      server.close(error => error ? reject(error) : resolve(port));
    });
  });
}

function enginePaths() {
  const root = app.getAppPath();
  if (app.isPackaged) {
    const folder = path.join(root, 'engine');
    return {
      executable: path.join(folder, 'python', isWindows ? 'python.exe' : 'python3'),
      script: path.join(folder, 'server.py'),
      cwd: folder
    };
  }
  const projectRoot = path.resolve(root, '..');
  return {
    executable: process.env.CUTROOM_PYTHON || (isWindows ? 'python.exe' : 'python3'),
    script: path.join(projectRoot, 'engine', 'server.py'),
    cwd: path.join(projectRoot, 'engine')
  };
}

function engineArguments() {
  return [
    '--host', '127.0.0.1',
    '--port', String(enginePort),
    '--token', engineToken,
    '--model-dir', userDataPath('models'),
    '--log-file', userDataPath('logs', 'engine.log')
  ];
}

async function waitForEngine(timeoutMs = 90000) {
  const start = Date.now();
  let lastError = 'Engine has not responded yet.';
  while (Date.now() - start < timeoutMs) {
    if (!engineProcess || engineProcess.exitCode !== null) {
      throw new Error(`The transcription engine stopped during startup. ${lastError}`);
    }
    try {
      const status = await requestEngine('/health', { timeoutMs: 1800 });
      if (status && status.ok) return;
    } catch (error) {
      lastError = error.message;
    }
    await new Promise(resolve => setTimeout(resolve, 350));
  }
  throw new Error(`Timed out while starting the local transcription engine. ${lastError}`);
}

function requestEngine(route, options = {}) {
  return new Promise((resolve, reject) => {
    const req = http.request({
      hostname: '127.0.0.1',
      port: enginePort,
      path: route,
      method: options.method || 'GET',
      headers: {
        'X-Cutroom-Token': engineToken,
        ...(options.headers || {})
      },
      timeout: options.timeoutMs || 0
    }, res => {
      const chunks = [];
      res.on('data', chunk => chunks.push(chunk));
      res.on('end', () => {
        const body = Buffer.concat(chunks).toString('utf8');
        let parsed;
        try { parsed = body ? JSON.parse(body) : {}; }
        catch { return reject(new Error(`The transcription engine returned invalid data (HTTP ${res.statusCode}).`)); }
        if (res.statusCode < 200 || res.statusCode >= 300) {
          return reject(new Error(parsed.error || `Transcription engine error (HTTP ${res.statusCode}).`));
        }
        resolve(parsed);
      });
    });
    req.on('timeout', () => req.destroy(new Error('The local transcription engine timed out.')));
    req.on('error', reject);
    if (options.body) req.write(options.body);
    req.end();
  });
}

async function startEngine() {
  enginePort = await reserveLocalPort();
  engineToken = crypto.randomBytes(32).toString('hex');
  const paths = enginePaths();
  const args = paths.script ? [paths.script, ...engineArguments()] : engineArguments();
  const env = {
    ...process.env,
    HF_HOME: userDataPath('models', 'huggingface'),
    HF_HUB_DISABLE_TELEMETRY: '1',
    TOKENIZERS_PARALLELISM: 'false',
    PYTHONUNBUFFERED: '1'
  };

  log(`Starting local engine (${paths.executable}) on 127.0.0.1:${enginePort}`);
  engineProcess = spawn(paths.executable, args, {
    cwd: paths.cwd,
    env,
    windowsHide: true,
    stdio: 'ignore'
  });
  engineProcess.once('error', error => log(`Engine spawn error: ${error.message}`));
  engineProcess.once('exit', (code, signal) => {
    log(`Engine exited: code=${code} signal=${signal}`);
    if (!isQuitting && mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('cutroom:engine-stopped', { code, signal });
    }
  });
  await waitForEngine();
  log('Local transcription engine is ready.');
}

function startUiServer() {
  return new Promise((resolve, reject) => {
    const root = app.isPackaged ? app.getAppPath() : __dirname;
    const files = new Map([
      ['/', { path: path.join(root, 'Cutroom.html'), type: 'text/html; charset=utf-8' }],
      ['/Cutroom.html', { path: path.join(root, 'Cutroom.html'), type: 'text/html; charset=utf-8' }]
    ]);
    uiServer = http.createServer((req, res) => {
      const pathname = new URL(req.url || '/', 'http://127.0.0.1').pathname;
      const entry = files.get(pathname);
      if (!entry || !['GET', 'HEAD'].includes(req.method || 'GET')) {
        res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' });
        res.end('Not found');
        return;
      }
      fs.stat(entry.path, (statError, stat) => {
        if (statError || !stat.isFile()) {
          res.writeHead(500, { 'Content-Type': 'text/plain; charset=utf-8' });
          res.end('Cutroom interface is missing.');
          return;
        }
        res.writeHead(200, {
          'Content-Type': entry.type,
          'Content-Length': String(stat.size),
          'Cache-Control': 'no-store',
          'X-Content-Type-Options': 'nosniff',
          'Referrer-Policy': 'no-referrer'
        });
        if (req.method === 'HEAD') return res.end();
        fs.createReadStream(entry.path).pipe(res);
      });
    });
    uiServer.once('error', reject);
    uiServer.listen(0, '127.0.0.1', () => {
      uiPort = uiServer.address().port;
      uiOrigin = `http://127.0.0.1:${uiPort}`;
      resolve();
    });
  });
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1500,
    height: 960,
    minWidth: 1050,
    minHeight: 680,
    show: false,
    backgroundColor: '#0b0b0d',
    title: APP_NAME,
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true
    }
  });

  mainWindow.once('ready-to-show', () => mainWindow && mainWindow.show());
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/i.test(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (url.startsWith('http:') || url.startsWith('https:')) {
      let sameOrigin = false;
      try { sameOrigin = new URL(url).origin === uiOrigin; } catch { /* malformed URL */ }
      if (!sameOrigin) {
        event.preventDefault();
        shell.openExternal(url);
      }
    }
  });
  mainWindow.on('closed', () => { mainWindow = null; });
  mainWindow.loadURL(`${uiOrigin}/`);
}

ipcMain.handle('cutroom:engine-status', async () => {
  return requestEngine('/status', { timeoutMs: 5000 });
});

ipcMain.handle('cutroom:transcribe-audio', async (event, payload) => {
  if (!payload || !(payload.pcmBuffer instanceof ArrayBuffer)) {
    throw new Error('Cutroom received an invalid audio buffer.');
  }
  const byteLength = payload.pcmBuffer.byteLength;
  if (!byteLength || byteLength > 64 * 1024 * 1024 || byteLength % 4 !== 0) {
    throw new Error('The audio section has an invalid size.');
  }
  const language = encodeURIComponent(payload.language || 'auto');
  const quality = payload.quality === 'fast' ? 'fast' : 'best';
  const response = await requestEngine(`/transcribe?language=${language}&quality=${quality}`, {
    method: 'POST',
    timeoutMs: 0,
    headers: {
      'Content-Type': 'application/octet-stream',
      'Content-Length': String(byteLength)
    },
    body: Buffer.from(payload.pcmBuffer)
  });
  return response;
});

ipcMain.handle('cutroom:save-blob', async (_event, payload) => {
  if (!payload || !(payload.arrayBuffer instanceof ArrayBuffer)) {
    throw new Error('The export data is invalid.');
  }
  const filename = path.basename(payload.filename || 'cutroom-export.mp4').replace(/[\\/:*?"<>|]/g, '_');
  const result = await dialog.showSaveDialog(mainWindow, {
    title: 'Save Cutroom export',
    defaultPath: path.join(app.getPath('videos'), filename),
    filters: [{ name: 'Video', extensions: ['mp4', 'webm'] }, { name: 'All files', extensions: ['*'] }]
  });
  if (result.canceled || !result.filePath) return { canceled: true };
  fs.writeFileSync(result.filePath, Buffer.from(payload.arrayBuffer));
  return { canceled: false, path: result.filePath };
});

async function shutdown() {
  if (isQuitting) return;
  isQuitting = true;
  if (uiServer) {
    const server = uiServer;
    uiServer = null;
    try { server.closeAllConnections(); } catch { /* no active connection API on older Node versions */ }
    await new Promise(resolve => server.close(() => resolve()));
  }
  if (engineProcess && engineProcess.exitCode === null) {
    try {
      await requestEngine('/shutdown', { method: 'POST', timeoutMs: 1800 });
    } catch { /* process is terminated below */ }
    await new Promise(resolve => {
      const timer = setTimeout(() => {
        try { engineProcess.kill(); } catch { /* already stopped */ }
        resolve();
      }, 2500);
      engineProcess.once('exit', () => { clearTimeout(timer); resolve(); });
    });
  }
}

app.whenReady().then(async () => {
  try {
    await startEngine();
    await startUiServer();
    createWindow();
  } catch (error) {
    log(`Startup failed: ${error.stack || error.message}`);
    await dialog.showMessageBox({
      type: 'error',
      title: 'Cutroom could not start',
      message: 'Cutroom could not start its local transcription engine.',
      detail: `${error.message}\n\nSee ${userDataPath('logs', 'desktop.log')} for diagnostics.`,
      buttons: ['Close']
    });
    app.quit();
  }
});

app.on('before-quit', event => {
  if (!isQuitting) {
    event.preventDefault();
    shutdown().finally(() => app.exit(0));
  }
});
app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});
