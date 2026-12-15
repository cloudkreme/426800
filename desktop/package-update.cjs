const fs = require('node:fs');
const path = require('node:path');
const { gzipSync } = require('node:zlib');
const { createHash } = require('node:crypto');
const { UPDATE_FILES } = require('./update.cjs');

const root = path.resolve(__dirname, '..');
const version = require('./package.json').version;
const notes = require('./release-notes.json');
require('../site/archive-release-notes.cjs').archiveReleaseNotes({ version, notes });
const files = Object.fromEntries(UPDATE_FILES.map(name => {
  const source = name === 'bridge.py' ? 'bridge/bridge.py' : name.startsWith('site/') ? name : 'desktop/' + name;
  return [name, fs.readFileSync(path.join(root, source)).toString('base64')];
}));
const payload = gzipSync(JSON.stringify(files), { level: 9 });
const release = {
  kind: 'app-data', runtime: 1, version, ...(version === '1.0.0' ? { reset: true } : {}), notes, platform: 'win32-x64',
  size: payload.length, sha256: createHash('sha256').update(payload).digest('hex')
};
fs.writeFileSync(path.join(root, 'site/api/_bundle/desktop-update.json'), JSON.stringify({
  release, payload: payload.toString('base64')
}) + '\n');
console.log('Update', version, payload.length, 'bytes');
