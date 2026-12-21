const { app, BrowserWindow, dialog, session } = require('electron');
const fs = require('node:fs');
const path = require('node:path');
const net = require('node:net');
const crypto = require('node:crypto');
const { spawn, spawnSync } = require('node:child_process');
const { createGateway } = require('./gateway.cjs');
const bundle = app.isPackaged ? process.resourcesPath : path.join(__dirname, '.stage', 'resources');
const config = JSON.parse(fs.readFileSync(path.join(bundle, 'runtime.json'), 'utf8'));
const databaseProfile = config.databaseProfile ?? 'debug';
if (!['debug', 'demo'].includes(databaseProfile)) throw new Error('runtime.json의 databaseProfile은 debug 또는 demo여야 합니다.');
const smoke = process.argv.includes('--smoke-test');
// Smoke checks must never reset the user's demo data or write to their worklog archive.
const runtime = smoke ? fs.mkdtempSync(path.join(app.getPath('temp'), 'OnbitnuriDemo-smoke-'))
  : path.join(app.getPath('appData'), 'OnbitnuriDemo', databaseProfile);
if (smoke) console.log(`SMOKE_RUNTIME ${runtime}`);
app.setPath('userData', path.join(runtime, 'browser'));
const children = [];
let closing = false, gateway, win, splash, startupComplete = false, exitConfirmed = false;
const startupProgress = [];
function log(message) { fs.appendFileSync(path.join(runtime, 'desktop.log'), `${new Date().toISOString()} ${message}\n`); }
async function progress(value, label) {
  if (closing || splash?.isDestroyed()) return;
  startupProgress.push(value);
  log(`STARTUP ${value}% ${label}`);
  await splash.webContents.executeJavaScript(`{
    document.getElementById('fill').style.width = ${JSON.stringify(value + '%')};
    document.getElementById('progress').setAttribute('aria-valuenow', ${JSON.stringify(String(value))});
    document.getElementById('status').textContent = ${JSON.stringify(label)};
  }`);
  if (!smoke) win.setProgressBar(value / 100);
}
function launch(exe, args, env, cwd) {
  if (closing) throw new Error('Application is closing');
  const child = spawn(exe, args, { env, cwd, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  children.push(child);
  child.stdout.on('data', chunk => log(chunk.toString()));
  child.stderr.on('data', chunk => log(chunk.toString()));
  child.on('error', error => log(error.stack));
  child.on('exit', code => { log(`process ${child.pid} exited ${code}`); });
  child.on('exit', () => {
    if (!closing) {
      if (!smoke) dialog.showErrorBox('로컬 서버 종료', `서버가 예기치 않게 종료되었습니다. 앱을 다시 실행하세요. 로그: ${runtime}`);
      shutdown(); app.exit(1);
    }
  });
  return child;
}
async function port() {
  return new Promise((resolve, reject) => {
    const server = net.createServer(); server.on('error', reject);
    server.listen(0, '127.0.0.1', () => { const value = server.address().port; server.close(() => resolve(value)); });
  });
}
async function ready(url, child, timeout = 180000) {
  const end = Date.now() + timeout;
  while (!closing && Date.now() < end) {
    if (child.exitCode !== null) throw new Error(`서버가 종료되었습니다. 로그: ${runtime}`);
    try { const response = await fetch(url, { signal: AbortSignal.timeout(1000) }); if (response.ok) return await response.json(); } catch {}
    await new Promise(resolve => setTimeout(resolve, 300));
  }
  throw new Error(`서버 준비 시간 초과: ${url}. 로그: ${runtime}`);
}
function shutdown() {
  if (closing) return;
  closing = true;
  gateway?.close();
  for (const child of children.toReversed()) {
    if (child.pid && child.exitCode === null) spawnSync('taskkill.exe', ['/PID', String(child.pid), '/T', '/F'], { windowsHide: true, timeout: 15000 });
  }
}
function confirmExit(event) {
  if (smoke || closing || !startupComplete || exitConfirmed) return true;
  const response = dialog.showMessageBoxSync(win, {
    type: 'warning', title: '온빛누리 종료', message: '프로그램을 종료하시겠습니까?',
    detail: '아직 처리하지 않은 보류·연기 검토 내용과 작성 중인 고발장·첨부파일의 저장하지 않은 변경사항이 사라집니다.',
    buttons: ['돌아가기', '종료'], defaultId: 0, cancelId: 0, noLink: true,
  });
  if (response !== 1) { event.preventDefault(); return false; }
  exitConfirmed = true;
  return true;
}
if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on('second-instance', () => { const current = startupComplete ? win : splash; current?.show(); current?.focus(); });
  app.on('before-quit', event => { if (confirmExit(event)) shutdown(); });
  app.on('window-all-closed', () => app.quit());
  process.on('exit', shutdown);
  app.whenReady().then(async () => {
    fs.mkdirSync(runtime, { recursive: true });
    fs.writeFileSync(path.join(runtime, 'desktop.log'), '');
    win = new BrowserWindow({ width: 1600, height: 920, show: false, title: '온빛누리', backgroundColor: '#c4c4c4',
      icon: path.join(bundle, 'app.ico'),
      webPreferences: { nodeIntegration: false, contextIsolation: true, sandbox: true, partition: 'demo' } });
    win.removeMenu();
    win.on('close', confirmExit);
    win.webContents.on('will-prevent-unload', event => { if (exitConfirmed) event.preventDefault(); });
    win.on('page-title-updated', event => event.preventDefault());
    splash = new BrowserWindow({ width: 1600, height: 920, show: false, frame: true, backgroundColor: '#071225',
      icon: path.join(bundle, 'app.ico'), title: '온빛누리 시작',
      webPreferences: { nodeIntegration: false, contextIsolation: true, sandbox: true } });
    splash.removeMenu();
    splash.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    splash.webContents.on('will-navigate', event => event.preventDefault());
    splash.on('closed', () => { if (!startupComplete) app.quit(); });
    await splash.loadFile(path.join(bundle, 'loading.html'));
    if (!smoke) splash.show();
    win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    win.webContents.on('will-navigate', (event, url) => {
      if (!url.startsWith('http://127.0.0.1:')) event.preventDefault();
    });
    if (!fs.existsSync(config.python) || !fs.existsSync(config.ollama)) throw new Error('runtime.json의 Python/Ollama 실행 파일 경로를 확인하세요.');
    await progress(5, '실행 환경 확인 완료');
    const data = path.join(runtime, 'data');
    const preparedDb = path.join(bundle, 'seed', 'business.sqlite3');
    const worklogDb = path.join(runtime, 'archives', 'worklogs.sqlite3');
    const worklogTemplate = path.join(bundle, 'templates', 'worklogs.sqlite3');
    if (!fs.existsSync(preparedDb)) throw new Error('빌드에서 준비한 업무 DB가 없습니다. 다시 빌드하세요.');
    if (!fs.existsSync(worklogDb)) {
      if (!fs.existsSync(worklogTemplate)) throw new Error('빌드에서 준비한 업무일지 DB가 없습니다. 다시 빌드하세요.');
      fs.mkdirSync(path.dirname(worklogDb), { recursive: true });
      fs.copyFileSync(worklogTemplate, worklogDb, fs.constants.COPYFILE_EXCL);
    }
    // Only this app-owned directory may be replaced; never touch source databases.
    if (path.dirname(path.resolve(data)) !== path.resolve(runtime)) throw new Error('Invalid runtime path');
    fs.rmSync(data, { recursive: true, force: true });
    fs.cpSync(path.join(bundle, 'seed'), data, { recursive: true });
    const digest = file => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
    const restored = digest(preparedDb) === digest(path.join(data, 'business.sqlite3'));
    if (!restored) throw new Error('시연 DB 초기 상태 복원에 실패했습니다.');
    await progress(20, '초기 데이터 복원 완료');
    const backendPort = await port();
    let ollamaPort = await port();
    while (ollamaPort === backendPort) ollamaPort = await port();
    const ollamaUrl = `http://127.0.0.1:${ollamaPort}`;
    const backendUrl = `http://127.0.0.1:${backendPort}`;
    const env = { ...process.env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1',
      DB_PATH: path.join(data, 'business.sqlite3'), DATABASE_URL: `sqlite:///${path.join(data, 'business.sqlite3').replaceAll('\\', '/')}`,
      DB_STARTUP_MODE: 'validate', DB_REPAIR_LEGACY_DATA: '0',
      CLASSIFIER_DB_PATH: path.join(data, 'business.sqlite3'), TRAVEL_FILES_DIR: path.join(data, 'travel_files'),
      WORKLOG_DB_PATH: worklogDb,
      WORKLOG_TEMPLATE_PATH: path.join(bundle, 'backend', 'user', 'app', 'worklog', 'templates', 'daily.pdf'),
      PROSECUTION_TEMPLATE_PATH: path.join(bundle, 'backend', 'user', 'app', 'services', 'templates', 'prosecution.pdf'),
      FORMATION_CARD_TEMPLATE_PATH: path.join(bundle, 'backend', 'user', 'app', 'formation_card', 'templates', 'formation-card.pdf'),
      CLASSIFIER_DATA_DIR: path.join(data, 'classifier'), BUSINESS_API_URL: backendUrl,
      VERIFICATION_URL: backendUrl + '/classifier-api', OLLAMA_HOST: ollamaUrl, OLLAMA_URL: ollamaUrl,
      CLASSIFIER_MODEL: config.classifierModel, OPENAI_BASE_URL: ollamaUrl + '/v1', OPENAI_API_KEY: 'ollama',
      OPENAI_MODEL: config.chatModel, COPILOT_MODEL: config.chatModel,
      RAG_EMBEDDING_MODEL: config.embeddingModel || 'BAAI/bge-m3',
      PREDICTION_CACHE_DIR: path.join(data, 'prediction-cache') };
    const ollama = launch(config.ollama, ['serve'], env, bundle);
    const tags = await ready(ollamaUrl + '/api/tags', ollama, 30000);
    const missing = [config.classifierModel, config.chatModel].filter(model => !tags.models.some(item => item.name === model || item.model === model));
    if (missing.includes(config.classifierModel)) throw new Error(`문서 분석 모델을 설치하세요: ollama pull ${config.classifierModel}`);
    if (missing.length) log(`WARNING chatbot model missing: ollama pull ${config.chatModel}`);
    await progress(35, 'AI 서버 및 모델 설치 확인 완료');
    const backend = launch(config.python, ['-m', 'uvicorn', 'user.app.main:app', '--host', '127.0.0.1', '--port', String(backendPort)], env, path.join(bundle, 'backend'));
    await ready(backendUrl + '/health/db', backend);
    if (closing) return;
    await progress(60, '백엔드 및 DB 준비 완료');
    if (smoke) fs.writeFileSync(path.join(runtime, 'loading.png'), (await splash.webContents.capturePage()).toPNG());
    const ragDeadline = Date.now() + 180000;
    let ragWarning = '';
    while (!closing) {
      const status = await ready(backendUrl + '/rag-api/api/status', backend, 10000);
      if (status.ready) break;
      if (status.error || Date.now() > ragDeadline) {
        ragWarning = status.error || '법령 검색 준비 시간이 초과되었습니다.';
        log(`WARNING RAG ${ragWarning}`);
        if (smoke) throw new Error(ragWarning);
        break;
      }
      await new Promise(resolve => setTimeout(resolve, 500));
    }
    if (closing) return;
    await progress(85, ragWarning ? '법령 검색 확인 완료 · 일부 기능 사용 불가' : '법령 검색 준비 완료');
    gateway = createGateway(path.join(bundle, 'frontend'), backendPort);
    await new Promise(resolve => gateway.listen(0, '127.0.0.1', resolve));
    const origin = `http://127.0.0.1:${gateway.address().port}`;
    await session.fromPartition('demo').clearStorageData();
    await progress(90, '화면 연결 준비 완료');
    await win.loadURL(origin);
    await progress(100, '화면 로딩 완료');
    // Let the completed bar paint before switching to the already-loaded application.
    await new Promise(resolve => setTimeout(resolve, 260));
    if (closing) return;
    startupComplete = true;
    win.setProgressBar(-1);
    // Keep the size/position and user-selected window state across the handoff.
    win.setBounds(splash.getNormalBounds());
    if (!smoke) {
      if (splash.isMaximized()) win.maximize();
      if (splash.isMinimized()) { win.showInactive(); win.minimize(); }
      else win.show();
    }
    splash.destroy();
    if (ragWarning) await dialog.showMessageBox(win, { type: 'warning', title: '법령 검색 준비 확인', message: '법령 검색을 준비하지 못했습니다. 다른 기능은 사용할 수 있습니다.', detail: ragWarning });
    log(`READY ${origin}`);
    if (smoke) {
      await new Promise(resolve => setTimeout(resolve, 2500));
      const checks = await win.webContents.executeJavaScript(`(async () => {
        const get = async url => { const response = await fetch(url); if (!response.ok) throw new Error(url + ': ' + response.status); return response; };
        const submissions = await (await get('/classifier-api/submissions')).json();
        const types = await (await get('/classifier-api/application-types')).json();
        let pdf = null;
        if (submissions.length) { const response = await get('/classifier-api/submissions/' + submissions[0].id + '/pdf'); pdf = {type: response.headers.get('content-type'), bytes: (await response.arrayBuffer()).byteLength}; }
        const provision = await (await get('/classifier-api/verification-view/postponement.illness')).json();
        const searchResponse = await fetch('/rag-api/api/search', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({question: '예비군 훈련', top_k: 3})});
        if (!searchResponse.ok) throw new Error('RAG search failed');
        const search = await searchResponse.json();
        return {db: await (await get('/api/health/db')).json(), submissions: submissions.length, types: types.length, pdf,
          ragSearch: search,
          provision: !!provision, rag: await (await get('/rag-api/api/status')).json(),
          rendered: document.body.innerText.length > 100, brokenImages: [...document.images].filter(img => !img.complete || !img.naturalWidth).map(img => img.src)};
      })()`);
      if (!checks.rendered || checks.brokenImages.length) throw new Error('화면/이미지 로딩 검사 실패');
      fs.writeFileSync(path.join(runtime, 'smoke.json'), JSON.stringify({ ...checks, restored, startupProgress, backendPid: backend.pid, ollamaPid: ollama.pid }, null, 2));
      fs.writeFileSync(path.join(runtime, 'smoke.png'), (await win.webContents.capturePage()).toPNG());
      app.quit();
    }
  }).catch(error => {
    log(error.stack);
    if (!smoke && !closing) dialog.showErrorBox('온빛누리 실행 오류', error.message);
    shutdown(); app.exit(1);
  });
}
