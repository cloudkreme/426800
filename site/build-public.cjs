const { copyFileSync, mkdirSync } = require('node:fs');
const { dirname, join } = require('node:path');
require('./archive-release-notes.cjs').archiveReleaseNotes();

// Only these files belong in the public output. The application bundle is served by the API.
const assets = ['index.html', 'config.js', 'favicon-42.svg', 'discord_cek_kata.user.js', 'userscript-release.json', 'css/style.css', 'css/chatbot-consent.css', 'js/gate.js'];
for (const asset of assets) {
  const target = join(__dirname, '.public-site', asset);
  mkdirSync(dirname(target), { recursive: true });
  copyFileSync(join(__dirname, asset), target);
}
