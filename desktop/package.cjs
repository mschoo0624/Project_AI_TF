const { packager } = require('@electron/packager');
const fs = require('node:fs');
const path = require('node:path');
const { checkArchive } = require('./electron-assets.cjs');
(async () => {
  const [dir, resources, out, electronDirectory] = process.argv.slice(2);
  const electron = await checkArchive(electronDirectory);
  const results = await packager({ dir, out, name: 'Onbitnuri', executableName: 'Onbitnuri',
    icon: path.join(resources, 'app.ico'),
    platform: 'win32', arch: 'x64', electronVersion: electron.version,
    electronZipDir: path.dirname(electron.file),
    asar: true, prune: true, overwrite: false });
  for (const result of results) fs.cpSync(resources, path.join(result, 'resources'), { recursive: true });
})().catch(error => { console.error(error); process.exitCode = 1; });
