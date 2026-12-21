const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const { EventEmitter } = require('node:events');

function runtimeHarness({ databaseProfile, smoke = true, archiveExists = true,
  missingPrepared = false, missingArchiveTemplate = false, exitResponses = [1] } = {}) {
  const appData = path.join(os.tmpdir(), 'existing-demo-user');
  const isolated = smoke ? path.join(os.tmpdir(), 'OnbitnuriDemo-smoke-test')
    : path.join(appData, 'OnbitnuriDemo', databaseProfile ?? 'debug');
  const writes = [], copies = [], children = [], killed = [], output = [], prompts = [], windows = [];
  const app = Object.assign(new EventEmitter(), {
    isPackaged: true,
    getPath: name => name === 'temp' ? os.tmpdir() : appData,
    setPath: (name, value) => writes.push(value),
    requestSingleInstanceLock: () => true,
    quit: () => app.emit('before-quit', { preventDefault() {} }),
    exit: code => { throw new Error(`Unexpected app exit: ${code}`); },
  });
  let startup;
  app.whenReady = () => ({ then: callback => ({ catch: handler => {
    startup = Promise.resolve().then(callback).catch(handler);
  } }) });
  class Window extends EventEmitter {
    constructor() {
      super();
      windows.push(this);
      this.webContents = Object.assign(new EventEmitter(), {
        setWindowOpenHandler() {},
        async executeJavaScript(script) {
          return script.includes('const submissions') ? { rendered: true, brokenImages: [] } : undefined;
        },
        async capturePage() { return { toPNG: () => Buffer.from('image') }; },
      });
    }
    removeMenu() {}
    isDestroyed() { return false; }
    async loadFile() {}
    async loadURL() {}
    setProgressBar() {}
    setBounds() {}
    getNormalBounds() { return {}; }
    destroy() { this.emit('closed'); }
    isMaximized() { return false; }
    isMinimized() { return false; }
    show() {}
  }
  const mockedFs = {
    readFileSync: filename => filename.endsWith('runtime.json') ? JSON.stringify({
      python: 'python.exe', ollama: 'ollama.exe', classifierModel: 'classifier', chatModel: 'chat',
      databaseProfile,
    }) : Buffer.from('seed'),
    mkdtempSync: prefix => { assert.equal(prefix, path.join(os.tmpdir(), 'OnbitnuriDemo-smoke-')); return isolated; },
    existsSync: filename => {
      if (filename === path.join(isolated, 'archives', 'worklogs.sqlite3')) return archiveExists;
      if (filename.endsWith(path.join('seed', 'business.sqlite3'))) return !missingPrepared;
      if (filename.endsWith(path.join('templates', 'worklogs.sqlite3'))) return !missingArchiveTemplate;
      return true;
    },
    constants: fs.constants,
    mkdirSync: filename => writes.push(filename),
    writeFileSync: filename => writes.push(filename),
    appendFileSync: filename => writes.push(filename),
    rmSync: filename => writes.push(filename),
    cpSync: (source, destination) => writes.push(destination),
    copyFileSync: (source, destination, flags) => { copies.push({ source, destination, flags }); writes.push(destination); },
  };
  let nextPort = 45000;
  const mocks = {
    electron: { app, BrowserWindow: Window, dialog: { showMessageBoxSync: (_window, options) => {
      prompts.push(options); return exitResponses.shift() ?? 1;
    } }, session: { fromPartition: () => ({ async clearStorageData() {} }) } },
    'node:fs': mockedFs,
    'node:net': { createServer: () => ({
      on() {}, listen(port, host, callback) { callback(); },
      address: () => ({ port: nextPort++ }), close(callback) { callback(); },
    }) },
    'node:child_process': {
      spawn: (executable, args, options) => {
        const child = Object.assign(new EventEmitter(), { pid: 8000 + children.length, exitCode: null,
          stdout: new EventEmitter(), stderr: new EventEmitter(), options });
        children.push(child);
        return child;
      },
      spawnSync: (executable, args) => killed.push(Number(args[1])),
    },
    './gateway.cjs': { createGateway: () => ({
      listen(port, host, callback) { callback(); }, address: () => ({ port: nextPort++ }), close() {},
    }) },
  };
  const childProcess = Object.assign(new EventEmitter(), {
    argv: ['Onbitnuri.exe', ...(smoke ? ['--smoke-test'] : [])], resourcesPath: path.join(os.tmpdir(), 'bundle'),
    env: { CLASSIFIER_DB_PATH: 'original-business.db', TRAVEL_FILES_DIR: 'original-travel-files',
      WORKLOG_DB_PATH: 'original-worklogs.db',
      DB_STARTUP_MODE: 'initialize',
      DB_REPAIR_LEGACY_DATA: databaseProfile === 'demo' ? '1' : '0' },
  });
  function start() {
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '..', 'main.cjs'), 'utf8'), {
      require: name => mocks[name] || require(name), process: childProcess, __dirname,
      console: { log: value => output.push(value) },
      setTimeout: callback => { callback(); return 0; }, AbortSignal,
      fetch: async url => ({ ok: true, async json() {
        return url.endsWith('/api/tags') ? { models: [{ name: 'classifier' }, { name: 'chat' }] } : { ready: true };
      } }),
    });
    return startup;
  }
  return { start, app, isolated, writes, copies, children, killed, output, prompts, windows, databaseProfile };
}

test('cancelled exit keeps servers running and confirmed exit warns about both drafts', async () => {
  const runtime = runtimeHarness({ smoke: false, exitResponses: [0, 1] });
  await runtime.start();
  let prevented = false;
  runtime.windows[0].emit('close', { preventDefault() { prevented = true; } });
  assert.equal(prevented, true);
  assert.deepEqual(runtime.killed, []);
  assert.match(runtime.prompts[0].detail, /보류·연기 검토 내용/);
  assert.match(runtime.prompts[0].detail, /고발장·첨부파일/);
  runtime.app.quit();
  assert.deepEqual(runtime.killed.sort(), runtime.children.map(child => child.pid).sort());
  let unloadAllowed = false;
  runtime.windows[0].webContents.emit('will-prevent-unload', { preventDefault() { unloadAllowed = true; } });
  assert.equal(unloadAllowed, true);
});

function assertIsolatedStores({ isolated, writes, children, databaseProfile }) {
  assert.ok(writes.length > 0);
  assert.ok(writes.every(filename => filename.startsWith(isolated + path.sep) || filename === isolated));
  assert.equal(children.length, 2);
  for (const { options } of children) {
    assert.equal(options.env.DB_PATH, path.join(isolated, 'data', 'business.sqlite3'));
    assert.equal(options.env.DB_STARTUP_MODE, 'validate');
    assert.equal(options.env.DB_REPAIR_LEGACY_DATA, '0');
    assert.equal(options.env.CLASSIFIER_DB_PATH, options.env.DB_PATH);
    assert.equal(options.env.TRAVEL_FILES_DIR, path.join(isolated, 'data', 'travel_files'));
    assert.equal(options.env.WORKLOG_DB_PATH, path.join(isolated, 'archives', 'worklogs.sqlite3'));
    assert.equal(options.windowsHide, true);
  }
}

for (const databaseProfile of ['debug', 'demo', undefined]) {
  const label = databaseProfile ?? 'default debug';
  test(`${label} smoke startup isolates all stores and only stops its own servers`, async () => {
    const runtime = runtimeHarness({ databaseProfile });
    await runtime.start();
    assert.deepEqual(runtime.output, [`SMOKE_RUNTIME ${runtime.isolated}`]);
    assertIsolatedStores(runtime);
    assert.deepEqual(runtime.copies, []);
    assert.deepEqual(runtime.killed.sort(), runtime.children.map(child => child.pid).sort());
  });

  test(`${label} normal startup separates data, browser and archives by profile`, async () => {
    const runtime = runtimeHarness({ databaseProfile, smoke: false });
    await runtime.start();
    assertIsolatedStores(runtime);
    assert.deepEqual(runtime.output, []);
    assert.deepEqual(runtime.copies, []);
    assert.deepEqual(runtime.killed, []);
    runtime.app.quit();
    assert.deepEqual(runtime.killed.sort(), runtime.children.map(child => child.pid).sort());
  });
}

test('first launch copies the prepared archive without initializing it at runtime', async () => {
  const runtime = runtimeHarness({ archiveExists: false });
  await runtime.start();
  assertIsolatedStores(runtime);
  assert.deepEqual(runtime.copies, [{
    source: path.join(os.tmpdir(), 'bundle', 'templates', 'worklogs.sqlite3'),
    destination: path.join(runtime.isolated, 'archives', 'worklogs.sqlite3'),
    flags: fs.constants.COPYFILE_EXCL,
  }]);
});

for (const options of [{ missingPrepared: true }, { archiveExists: false, missingArchiveTemplate: true }]) {
  test(`missing prepared database stops before resetting data or launching servers: ${JSON.stringify(options)}`, async () => {
    const runtime = runtimeHarness(options);
    await assert.rejects(runtime.start(), /Unexpected app exit: 1/);
    assert.deepEqual(runtime.children, []);
    assert.deepEqual(runtime.copies, []);
    assert.ok(!runtime.writes.includes(path.join(runtime.isolated, 'data')));
  });
}

for (const databaseProfile of ['../debug', '', 'production', ['debug', 'demo']]) {
  test(`invalid database profile ${JSON.stringify(databaseProfile)} fails before filesystem changes or servers`, () => {
    const runtime = runtimeHarness({ databaseProfile });
    assert.throws(runtime.start, /databaseProfile/);
    assert.deepEqual(runtime.writes, []);
    assert.deepEqual(runtime.children, []);
  });
}
