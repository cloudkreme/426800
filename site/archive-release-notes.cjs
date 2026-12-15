const fs = require('node:fs');
const path = require('node:path');

const bundle = path.join(__dirname, 'api/_bundle/app.js');
const historyPattern = /const DOWNLOAD_HISTORY = (\{[\s\S]*?\n\});/;

function archiveReleaseNotes(desktop) {
  const app = fs.readFileSync(bundle, 'utf8');
  const match = app.match(historyPattern);
  const history = JSON.parse(match[1]);
  const userscript = JSON.parse(fs.readFileSync(path.join(__dirname, 'userscript-release.json'), 'utf8'));
  for (const [key, release] of [['app', desktop], ['us', userscript]]) {
    if (!release?.notes?.length) continue;
    const versions = new Map(history[key]);
    const olderNotes = new Set(key === 'us'
      ? history[key].filter(([version]) => version.localeCompare(release.version, 'en', { numeric: true }) < 0).flatMap(([, notes]) => notes)
      : []);
    const notes = release.notes.filter(note => !olderNotes.has(note));
    const verKey = String(release.version || '').replace(/^(\d+\.\d+)\.0$/, '$1');
    if (notes.length) versions.set(verKey, notes);
    history[key] = [...versions].sort(([a], [b]) => b.localeCompare(a, 'en', { numeric: true }));
  }
  const updated = app.replace(historyPattern, () => 'const DOWNLOAD_HISTORY = ' + JSON.stringify(history, null, 2) + ';');
  if (updated !== app) fs.writeFileSync(bundle, updated);
}

module.exports = { archiveReleaseNotes };
