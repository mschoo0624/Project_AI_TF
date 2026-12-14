const { test } = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { electronConfig, checkArchive, prepareArchive } = require('../electron-assets.cjs');

function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'onbitnuri-electron-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const contents = Buffer.from('test archive contents');
  const config = {
    version: '44.7.1', platform: 'win32', arch: 'x64',
    filename: 'electron-v44.7.1-win32-x64.zip',
    sha256: crypto.createHash('sha256').update(contents).digest('hex'),
  };
  return { root, contents, config, file: path.join(root, config.filename) };
}

test('offline verification rejects missing or modified archives without preparing them', async t => {
  const { root, contents, config, file } = fixture(t);
  await assert.rejects(checkArchive(root, config), /archive is missing/);
  assert.deepEqual(fs.readdirSync(root), []);
  fs.writeFileSync(file, contents);
  assert.equal((await checkArchive(root, config)).file, file);
  fs.appendFileSync(file, 'modified');
  await assert.rejects(checkArchive(root, config), /checksum mismatch/);
  assert.equal(fs.readFileSync(file, 'utf8'), contents.toString() + 'modified');
});

test('preparation reuses an already verified archive without invoking downloader', async t => {
  const { root, contents, config, file } = fixture(t);
  fs.writeFileSync(file, contents);
  const result = await prepareArchive(root, {
    config, downloadArtifact: () => { throw new Error('Downloader must not run'); },
  });
  assert.equal(result.file, file);
});

test('preparation verifies downloaded bytes and supplies local official checksums', async t => {
  const { root, contents, config } = fixture(t);
  const cached = path.join(root, 'cached.zip');
  fs.writeFileSync(cached, contents);
  const destination = path.join(root, 'offline');
  const result = await prepareArchive(destination, {
    config, cacheRoot: path.join(root, 'cache'),
    downloadArtifact: async options => {
      assert.deepEqual(options, {
        version: config.version, platform: 'win32', arch: 'x64', artifactName: 'electron',
        cacheRoot: path.join(root, 'cache'), checksums: { [config.filename]: config.sha256 },
      });
      return cached;
    },
  });
  assert.deepEqual(fs.readFileSync(result.file), contents);
  assert.deepEqual(fs.readdirSync(destination), [config.filename]);
});

test('preparation never installs a damaged download', async t => {
  const { root, config } = fixture(t);
  const cached = path.join(root, 'cached.zip');
  fs.writeFileSync(cached, 'damaged');
  const destination = path.join(root, 'offline');
  await assert.rejects(prepareArchive(destination, {
    config, cacheRoot: root, downloadArtifact: async () => cached,
  }), /checksum mismatch/);
  assert.equal(fs.existsSync(destination), false);
});

test('official checksum and pinned installed version are required', t => {
  const { root, config } = fixture(t);
  const installed = path.join(root, 'node_modules', 'electron');
  fs.mkdirSync(installed, { recursive: true });
  const writeJson = (file, value) => fs.writeFileSync(file, JSON.stringify(value));
  writeJson(path.join(root, 'package.json'), { devDependencies: { electron: config.version } });
  writeJson(path.join(installed, 'package.json'), { version: config.version });
  writeJson(path.join(installed, 'checksums.json'), { [config.filename]: config.sha256 });
  assert.deepEqual(electronConfig(root), config);
  writeJson(path.join(installed, 'checksums.json'), {});
  assert.throws(() => electronConfig(root), /checksum is missing/);
  writeJson(path.join(installed, 'package.json'), { version: '43.0.0' });
  assert.throws(() => electronConfig(root), /does not match/);
});
