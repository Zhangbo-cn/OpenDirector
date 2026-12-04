// Measures what the desktop shell's renderer permission policy actually does to
// clipboard and fullscreen calls in the installed Electron build.
//
//   electron.exe probe.mjs shell   -> apps/desktop/src/permissions.mjs
//   electron.exe probe.mjs deny    -> deny everything (the pre-fix handler)
//   electron.exe probe.mjs grant   -> grant everything (Electron's own default)
//
// The page is served from opendirector://app/ so the origin check under test is
// the real one. Output is one JSON line on stdout.
import { app, BrowserWindow, clipboard, protocol, session } from 'electron';
import { permissionGranted as shellPolicy } from './app/src/permissions.mjs';

const policies = {
  shell: (permission, url) => shellPolicy(permission, url),
  deny: () => false,
  grant: () => true,
};
const variant = process.argv[2] ?? 'shell';
const policy = policies[variant];
if (!policy) throw new Error(`unknown variant ${variant}`);

protocol.registerSchemesAsPrivileged([
  { scheme: 'opendirector', privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true, corsEnabled: true } },
]);

const page = `<!doctype html><html><body>
<div id="target" style="width:200px;height:100px;background:#ccc"></div>
</body></html>`;

const requests = [];
const log = [];
function emit(extra) {
  process.stdout.write(`${JSON.stringify({ variant, electron: process.versions.electron, requests, ...extra })}\n`);
}

function delay(ms) { return new Promise(resolve => setTimeout(resolve, ms)); }

process.on('uncaughtException', error => { emit({ crashed: String(error) }); app.exit(1); });
setTimeout(() => { emit({ timeout: true, log }); app.exit(3); }, 180000).unref();

app.whenReady().then(async () => {
  const owned = session.fromPartition('probe');
  await owned.protocol.handle('opendirector', () => new Response(page, { headers: { 'content-type': 'text/html' } }));
  const record = (kind, permission, origin) => {
    const granted = policy(permission, origin);
    requests.push({ kind, permission, origin, granted });
    return granted;
  };
  owned.setPermissionRequestHandler((_contents, permission, callback, details) => {
    callback(record('request', permission, details?.requestingUrl));
  });
  owned.setPermissionCheckHandler((_contents, permission, requestingOrigin) => {
    return record('check', permission, requestingOrigin);
  });

  const window = new BrowserWindow({
    width: 640, height: 420, show: true,
    webPreferences: { session: owned, nodeIntegration: false, contextIsolation: true, sandbox: true },
  });
  await window.loadURL('opendirector://app/');
  let focused = false;
  for (let attempt = 0; attempt < 50 && !focused; attempt++) {
    app.focus({ steal: true });
    window.focus();
    window.webContents.focus();
    await delay(100);
    focused = await window.webContents.executeJavaScript('document.hasFocus()');
  }

  const run = (code, userGesture = false) => window.webContents.executeJavaScript(code, userGesture);
  const outcome = expression => run(`(${expression}).then(() => 'ok', error => 'rejected:' + error.name)`);

  const secure = await run('window.isSecureContext');
  const results = { focused, secure, url: await run('location.href') };
  if (!focused) { emit({ results, unmeasured: 'renderer never took document focus' }); app.exit(2); }

  clipboard.writeText('probe-initial');
  results.noActivationWrite = await outcome("navigator.clipboard.writeText('probe-scripted')");
  results.clipboardAfterNoActivationWrite = await clipboard.readText();

  results.readText = await run("navigator.clipboard.readText().then(value => 'ok:' + value, error => 'rejected:' + error.name)");

  results.activatedWrite = await run("navigator.clipboard.writeText('probe-clicked').then(() => 'ok', error => 'rejected:' + error.name)", true);
  let seen = await clipboard.readText();
  for (let attempt = 0; attempt < 20 && seen !== 'probe-clicked'; attempt++) {
    await delay(100);
    seen = await clipboard.readText();
  }
  results.clipboardAfterActivatedWrite = seen;

  results.fullscreen = await run(`Promise.race([
    document.getElementById('target').requestFullscreen().then(() => 'entered', error => 'rejected:' + error.name),
    new Promise(resolve => setTimeout(() => resolve('pending'), 4000)),
  ])`, true);
  results.fullscreenElement = await run("document.fullscreenElement ? 'set' : 'none'");
  if (results.fullscreenElement === 'set') {
    results.fullscreenExit = await run("document.exitFullscreen().then(() => 'ok', error => 'rejected:' + error.name)", true);
    for (let attempt = 0; attempt < 60 && await run("document.fullscreenElement ? 'set' : 'none'") === 'set'; attempt++) await delay(100);
    results.fullscreenElementAfterExit = await run("document.fullscreenElement ? 'set' : 'none'");
  }

  emit({ results });
  clipboard.writeText('probe-initial');
  app.exit(0);
}).catch(error => { emit({ crashed: String(error) }); app.exit(1); });
