const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const DEFAULT_DIRECTORY = path.join(__dirname, '.offline', 'electron');

function electronConfig(root = __dirname) {
  const readJson = file => JSON.parse(fs.readFileSync(file, 'utf8'));
  const version = readJson(path.join(root, 'package.json')).devDependencies.electron;
  const installed = path.join(root, 'node_modules', 'electron');
  if (readJson(path.join(installed, 'package.json')).version !== version) {
    throw new Error('Installed Electron does not match desktop/package.json; install the locked dependencies first.');
  }
  const filename = `electron-v${version}-win32-x64.zip`;
  const sha256 = readJson(path.join(installed, 'checksums.json'))[filename];
  if (!/^[a-f0-9]{64}$/i.test(sha256 || '')) {
    throw new Error(`Official Electron checksum is missing: ${filename}`);
  }
  return { version, platform: 'win32', arch: 'x64', filename, sha256: sha256.toLowerCase() };
}

async function verifyFile(file, expectedHash) {
  if (!fs.existsSync(file) || !fs.statSync(file).isFile()) {
    throw new Error(`Offline Electron archive is missing: ${file}. Run the offline preparation command while online first.`);
  }
  const hash = crypto.createHash('sha256');
  for await (const chunk of fs.createReadStream(file)) hash.update(chunk);
  if (hash.digest('hex') !== expectedHash) {
    throw new Error(`Electron archive checksum mismatch: ${file}. Replace it with the matching official archive.`);
  }
}

async function checkArchive(directory = DEFAULT_DIRECTORY, config = electronConfig()) {
  const file = path.resolve(directory, config.filename);
  await verifyFile(file, config.sha256);
  return { version: config.version, file, sha256: config.sha256 };
}

async function prepareArchive(directory = DEFAULT_DIRECTORY, options = {}) {
  const config = options.config || electronConfig();
  const file = path.resolve(directory, config.filename);
  if (fs.existsSync(file)) return checkArchive(directory, config);

  const downloadArtifact = options.downloadArtifact || (await import('@electron/get')).downloadArtifact;
  const cacheRoot = options.cacheRoot || process.env.electron_config_cache
    || (await import('env-paths')).default('electron', { suffix: '' }).cache;
  const source = await downloadArtifact({
    version: config.version, platform: config.platform, arch: config.arch,
    artifactName: 'electron', cacheRoot,
    checksums: { [config.filename]: config.sha256 },
  });
  await verifyFile(source, config.sha256);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const temporary = `${file}.${process.pid}.tmp`;
  try {
    fs.copyFileSync(source, temporary);
    await verifyFile(temporary, config.sha256);
    fs.renameSync(temporary, file);
  } finally {
    fs.rmSync(temporary, { force: true });
  }
  return checkArchive(directory, config);
}

if (require.main === module) {
  const [command, directory = DEFAULT_DIRECTORY, ...extra] = process.argv.slice(2);
  const action = command === '--prepare' ? prepareArchive : command === '--check' ? checkArchive : null;
  if (!action || extra.length) {
    console.error('Usage: node electron-assets.cjs --prepare|--check [directory]');
    process.exitCode = 1;
  } else {
    action(directory).then(result => console.log(JSON.stringify(result, null, 2)))
      .catch(error => { console.error(error.message); process.exitCode = 1; });
  }
}

module.exports = { DEFAULT_DIRECTORY, electronConfig, checkArchive, prepareArchive };
