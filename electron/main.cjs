const { app, BrowserWindow, session, dialog } = require('electron');
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { randomBytes } = require('node:crypto');
const { startLocalServer } = require('./local-server.cjs');

let backend;
let server;
let window;
let origin;
let localAuth;

function prepareLocalAuth() {
  if ((process.env.FACERECO_ENV || 'development') !== 'development') return undefined;
  const credentialPath = path.join(app.getPath('userData'), 'local-credentials.json');
  let saved;
  try { saved = JSON.parse(fs.readFileSync(credentialPath, 'utf8')); }
  catch (error) { if (error.code !== 'ENOENT') throw error; }
  if (!saved) {
    saved = { operator: randomBytes(48).toString('base64url'), device: randomBytes(48).toString('base64url') };
    fs.mkdirSync(path.dirname(credentialPath), { recursive: true });
    fs.writeFileSync(credentialPath, JSON.stringify(saved), { mode: 0o600, flag: 'wx' });
  }
  for (const role of ['operator', 'device']) {
    const name = `FACERECO_${role.toUpperCase()}_TOKEN`;
    // A login PIN may remain in the shell; it is not a backend credential.
    if (!process.env[`${name}_FILE`] && (process.env[name] || '').trim().length < 32) {
      process.env[name] = saved[role];
    }
  }
  const operatorToken = process.env.FACERECO_OPERATOR_TOKEN_FILE
    ? fs.readFileSync(process.env.FACERECO_OPERATOR_TOKEN_FILE, 'utf8').trim()
    : process.env.FACERECO_OPERATOR_TOKEN;
  return { pin: '142536', operatorToken };
}
const singleInstance = app.requestSingleInstanceLock();
if (!singleInstance) app.quit();
app.on('second-instance', () => { if (window) { window.restore(); window.focus(); } });

function backendReady() {
  return new Promise(resolve => {
    const req = http.get('http://127.0.0.1:8000/', res => {
      let body = '';
      res.on('data', chunk => { body += chunk; });
      res.on('end', () => {
        try { resolve(JSON.parse(body).message === '얼굴 인식 API 서버'); }
        catch { resolve(false); }
      });
    });
    req.setTimeout(1000, () => req.destroy());
    req.on('error', () => resolve(false));
  });
}

const LOG_ROTATE_BYTES = 10 * 1024 * 1024;

// Keep one previous log (backend.log.1) so the file cannot grow without bound.
function rotateLog(logPath) {
  try {
    if (fs.statSync(logPath).size > LOG_ROTATE_BYTES) fs.renameSync(logPath, `${logPath}.1`);
  } catch (error) {
    if (error.code !== 'ENOENT') console.warn(`backend.log rotation failed: ${error.message}`);
  }
}

async function ensureBackend() {
  if (await backendReady()) return;
  const configPath = path.join(app.getAppPath(), 'runtime.json');
  const root = fs.existsSync(configPath)
    ? JSON.parse(fs.readFileSync(configPath, 'utf8')).workspace
    : path.resolve(__dirname, '..');
  const python = process.env.FACERECO_PYTHON || path.join(root, '.venv312/bin/python');
  if (!fs.existsSync(python)) throw new Error(`Python 환경을 찾을 수 없습니다: ${python}`);
  // /api/camera/stats is polled every second; access logs only grow the file.
  const uvicornArgs = ['-m', 'uvicorn', 'server:app', '--host', '127.0.0.1', '--port', '8000',
    '--timeout-graceful-shutdown', '3'];
  if (process.env.FACERECO_ACCESS_LOG !== '1') uvicornArgs.push('--no-access-log');
  backend = spawn(python, uvicornArgs, {
    cwd: path.join(root, 'backend'), stdio: ['ignore', 'pipe', 'pipe'],
  });
  const logPath = path.join(app.getPath('userData'), 'backend.log');
  rotateLog(logPath);
  const log = fs.createWriteStream(logPath, { flags: 'a' });
  backend.stdout.pipe(log, { end: false }); backend.stderr.pipe(log, { end: false });
  let launchError;
  backend.on('error', error => { launchError = error; });
  backend.on('exit', () => log.end());
  for (let i = 0; i < 120; i++) {
    if (launchError) throw launchError;
    if (backend.exitCode !== null) throw new Error('얼굴인식 서버 실행 실패. backend.log를 확인해주세요.');
    if (await backendReady()) return;
    await new Promise(resolve => setTimeout(resolve, 500));
  }
  throw new Error('얼굴인식 서버 시작 시간이 초과되었습니다.');
}

function createWindow() {
  window = new BrowserWindow({ width: 1360, height: 900, minWidth: 800, minHeight: 600,
    fullscreen: process.argv.includes('--fullscreen'), kiosk: process.argv.includes('--kiosk'),
    autoHideMenuBar: true, title: '얼굴 인식 시스템',
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  window.webContents.on('will-navigate', (event, url) => {
    if (new URL(url).origin !== origin) event.preventDefault();
  });
  window.on('page-title-updated', event => event.preventDefault());
  window.on('closed', () => { window = null; });
  window.loadURL(origin + (process.argv.includes('--demo') ? '/?demo=1' : '/'));
}

if (singleInstance) app.whenReady().then(async () => {
  localAuth = prepareLocalAuth();
  await ensureBackend();
  server = await startLocalServer(path.join(app.getAppPath(), 'frontend/dist'), 8000, localAuth);
  origin = `http://127.0.0.1:${server.address().port}`;
  session.defaultSession.setPermissionRequestHandler((contents, permission, callback) => {
    callback(permission === 'media' && contents.getURL().startsWith(origin + '/'));
  });
  session.defaultSession.setPermissionCheckHandler((_contents, permission, requestingOrigin) => {
    return permission === 'media' && requestingOrigin === origin;
  });
  createWindow();
  app.on('activate', () => { if (!window) createWindow(); });
}).catch(error => { dialog.showErrorBox('얼굴 인식 시스템 실행 오류', error.message); app.quit(); });

app.on('before-quit', () => {
  server?.close();
  if (backend && backend.exitCode === null) backend.kill('SIGTERM');
});
app.on('window-all-closed', () => app.quit());
