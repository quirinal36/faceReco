// Recover the local desktop connection when launched from SSH or a remote terminal.
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');

const env = { ...process.env };
delete env.ELECTRON_RUN_AS_NODE;
if (process.platform === 'linux' && !env.DISPLAY && !env.WAYLAND_DISPLAY) {
  const desktops = new Set(['gnome-shell', 'plasmashell', 'xfce4-session']);
  for (const pid of fs.readdirSync('/proc').filter(name => /^\d+$/.test(name))) {
    try {
      const proc = `/proc/${pid}`;
      if (fs.statSync(proc).uid !== process.getuid()) continue;
      if (!desktops.has(fs.readFileSync(`${proc}/comm`, 'utf8').trim())) continue;
      const desktop = Object.fromEntries(
        fs.readFileSync(`${proc}/environ`, 'utf8').split('\0')
          .filter(item => item.includes('='))
          .map(item => [item.slice(0, item.indexOf('=')), item.slice(item.indexOf('=') + 1)])
      );
      if (!desktop.DISPLAY && !desktop.WAYLAND_DISPLAY) continue;
      for (const key of ['DISPLAY', 'XAUTHORITY', 'WAYLAND_DISPLAY', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS']) {
        delete env[key];
        if (desktop[key]) env[key] = desktop[key];
      }
      console.log('FaceReco: 현재 로그인된 데스크톱에서 실행합니다.');
      break;
    } catch (error) {
      if (!['ENOENT', 'EACCES', 'EPERM', 'ESRCH'].includes(error.code)) throw error;
    }
  }
  if (!env.DISPLAY && !env.WAYLAND_DISPLAY) {
    console.error('FaceReco: 데스크톱 세션을 찾을 수 없습니다. 이 컴퓨터의 그래픽 데스크톱에 로그인한 뒤 다시 실행하세요.');
    process.exit(1);
  }
}

const child = spawn(require('electron'), ['--no-sandbox', '.', ...process.argv.slice(2)], {
  cwd: path.resolve(__dirname, '..'), env, stdio: 'inherit',
});
child.on('error', error => { console.error(error.message); process.exitCode = 1; });
child.on('exit', code => { process.exitCode = code ?? 1; });
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => child.kill(signal));
}
