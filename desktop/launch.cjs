const fs = require('node:fs');
const path = require('node:path');

const updates = path.join(__dirname, 'updates');
let entry = path.join(__dirname, 'main.cjs');
try {
  const active = fs.readFileSync(path.join(updates, 'active'), 'utf8').trim();
  if (/^release-[a-zA-Z0-9]+$/.test(active)) {
    const candidate = path.join(updates, active, 'main.cjs');
    if (fs.existsSync(candidate)) entry = candidate;
  }
} catch (error) {
  if (error.code !== 'ENOENT') throw error;
}
require(entry);
