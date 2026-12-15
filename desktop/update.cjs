const { createHash, timingSafeEqual } = require('node:crypto');
const { createReadStream } = require('node:fs');
const fs = require('node:fs/promises');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const { gunzipSync } = require('node:zlib');

const PART_SIZE = 5 * 1024 * 1024;
const VERSION = /^(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})$/;
const API = 'https://426800.vercel.app/api/bundle?runtime=1&desktop=';
const UPDATE_FILES = [
  'main.cjs', 'update.cjs', 'package.json', 'release-notes.json', '426800.ico', 'bridge.py',
  'site/index.html', 'site/config.js', 'site/favicon-42.svg', 'site/css/style.css',
  'site/js/gate.js', 'site/api/_bundle/app.html', 'site/api/_bundle/app.js', 'site/discord_cek_kata.user.js'
];

function newer(version, installed, reset = false) {
  const candidate = VERSION.exec(version);
  const current = VERSION.exec(installed);
  if (!candidate || !current) return false;
  if (reset && Number(current[1]) === 1 && Number(current[2]) === 1 && version !== installed) return true;
  for (let i = 1; i <= 3; i += 1) {
    if (candidate[i] !== current[i]) return Number(candidate[i]) > Number(current[i]);
  }
  return false;
}

function validRelease(release) {
  return release && typeof release.version === 'string' && VERSION.test(release.version) &&
    release.platform === 'win32-x64' && typeof release.sha256 === 'string' && /^[a-f0-9]{64}$/.test(release.sha256) &&
    Number.isSafeInteger(release.size) && release.size > 0 && release.size <= 1024 ** 3;
}

async function fileMatches(filepath, release) {
  try {
    if ((await fs.stat(filepath)).size !== release.size) return false;
    const hash = createHash('sha256');
    for await (const chunk of createReadStream(filepath)) hash.update(chunk);
    return timingSafeEqual(hash.digest(), Buffer.from(release.sha256, 'hex'));
  } catch (error) {
    if (error.code === 'ENOENT') return false;
    throw error;
  }
}

async function readLimited(response, limit) {
  if (!response.ok || !response.body) throw Error('Desktop update HTTP ' + response.status);
  return collectUpdateBytes(response.body, limit);
}

async function collectUpdateBytes(body, limit) {
  const chunks = [];
  let length = 0;
  for await (const chunk of body) {
    length += chunk.length;
    if (length > limit) throw Error('Desktop update exceeded the expected size');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks, length);
}

async function getUpdate({ fetch, authorization, installedVersion }) {
  // Trust metadata only from the authenticated production deployment, separately from the binary store.
  const response = await fetch(API + 'update', {
    headers: { Authorization: authorization },
    redirect: 'error',
    signal: AbortSignal.timeout(12000)
  });
  if (response.status === 204 || response.status === 404) {
    await response.body?.cancel();
    return null;
  }
  const release = JSON.parse(await readLimited(response, 4096));
  if (!validRelease(release)) throw Error('Invalid desktop release metadata');
  if (release.kind !== 'app-data' || release.runtime !== 1 || release.size > PART_SIZE ||
      !newer(release.version, installedVersion, release.reset === true)) return null;
  if (!Array.isArray(release.notes) || !release.notes.length ||
      release.notes.some(note => typeof note !== 'string' || !note.trim() || note.length > 240)) {
    throw Error('Invalid desktop release notes');
  }
  return release;
}

async function stageUpdate({ fetch, authorization, installedVersion, updatesDir, bootstrapDir, expectedRelease, onProgress, patchFile, patchBody }) {
  const release = await getUpdate({ fetch, authorization, installedVersion });
  if (!release) return null;
  if (expectedRelease && release.sha256 !== expectedRelease.sha256) throw Error('Desktop release changed');
  let payload;
  if (patchBody) {
    payload = await collectUpdateBytes(patchBody, release.size);
  } else if (patchFile) {
    if (!(await fs.stat(patchFile)).isFile()) throw Error('Desktop patch is not a file');
    payload = await collectUpdateBytes(createReadStream(patchFile), release.size);
  } else {
    const response = await fetch(API + 'payload&sha=' + release.sha256, {
      headers: { Authorization: authorization }, redirect: 'error', signal: AbortSignal.timeout(45000)
    });
    payload = await readLimited(response, release.size);
  }
  if (payload.length !== release.size ||
      createHash('sha256').update(payload).digest('hex') !== release.sha256) {
    throw Error('Desktop update checksum mismatch');
  }
  const files = JSON.parse(gunzipSync(payload, { maxOutputLength: 20 * 1024 * 1024 }));
  if (!files || Object.keys(files).length !== UPDATE_FILES.length ||
      UPDATE_FILES.some(name => !Object.hasOwn(files, name) || typeof files[name] !== 'string')) {
    throw Error('Unexpected desktop update files');
  }
  const pkg = JSON.parse(Buffer.from(files['package.json'], 'base64'));
  if (pkg.version !== release.version) throw Error('Mismatched desktop update version');
  await fs.mkdir(updatesDir, { recursive: true });
  const dir = await fs.mkdtemp(path.join(updatesDir, 'release-'));
  try {
    for (const name of UPDATE_FILES) {
      const target = path.join(dir, name);
      await fs.mkdir(path.dirname(target), { recursive: true });
      await fs.writeFile(target, Buffer.from(files[name], 'base64'), { flag: 'wx' });
    }
    const sdk = 'site/js/supabase.js';
    await fs.copyFile(path.join(bootstrapDir, sdk), path.join(dir, sdk));
    onProgress?.(100);
    return { ...release, dir };
  } catch (error) {
    await fs.rm(dir, { recursive: true, force: true });
    throw error;
  }
}

async function activateUpdate(updatesDir, release) {
  const name = path.basename(release.dir);
  if (path.dirname(release.dir) !== updatesDir || !/^release-[a-zA-Z0-9]+$/.test(name)) throw Error('Invalid staged release');
  await fs.writeFile(path.join(release.dir, 'update-complete.txt'), release.version);
  const pending = path.join(updatesDir, 'active-' + randomUUID());
  await fs.writeFile(pending, name, { flag: 'wx' });
  try { await fs.rename(pending, path.join(updatesDir, 'active')); }
  finally { await fs.rm(pending, { force: true }); }
}

module.exports = { PART_SIZE, UPDATE_FILES, validRelease, newer, fileMatches, getUpdate, stageUpdate, activateUpdate };
