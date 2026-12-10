const { createHash, timingSafeEqual } = require('node:crypto');
const { createReadStream } = require('node:fs');
const fs = require('node:fs/promises');
const path = require('node:path');

const PART_SIZE = 5 * 1024 * 1024;
const VERSION = /^(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})$/;
const FEED = 'https://426800.vercel.app/api/bundle?desktop=update';
const STORAGE = 'https://ecakcbhjznzpabsdikph.supabase.co/storage/v1/object/authenticated/bridge/desktop/';
const KEY = 'sb_publishable_IuhF60QLdYdpyb1Ke6onsw_u6QrUnW5';

function newer(version, installed) {
  const candidate = VERSION.exec(version);
  const current = VERSION.exec(installed);
  if (!candidate || !current) return false;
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
  const chunks = [];
  let length = 0;
  for await (const chunk of response.body) {
    length += chunk.length;
    if (length > limit) throw Error('Desktop update exceeded the expected size');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks, length);
}

async function getUpdate({ fetch, authorization, installedVersion }) {
  // Trust metadata only from the authenticated production deployment, separately from the binary store.
  const response = await fetch(FEED, {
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
  if (release.kind !== 'patch' || release.baseVersion !== installedVersion ||
      !newer(release.version, installedVersion)) return null;
  if (!Array.isArray(release.notes) || !release.notes.length ||
      release.notes.some(note => typeof note !== 'string' || !note.trim() || note.length > 240)) {
    throw Error('Invalid desktop release notes');
  }
  return release;
}

async function stageUpdate({ fetch, authorization, installedVersion, cacheDir, expectedRelease, onProgress }) {
  const release = await getUpdate({ fetch, authorization, installedVersion });
  if (!release) return null;
  if (expectedRelease && release.sha256 !== expectedRelease.sha256) throw Error('Desktop release changed');
  await fs.mkdir(cacheDir, { recursive: true });
  const filepath = path.join(cacheDir, '426800-' + release.sha256 + '.exe');
  if (await fileMatches(filepath, release)) return { ...release, filepath };
  await fs.rm(filepath, { force: true });
  const dir = await fs.mkdtemp(path.join(cacheDir, 'download-'));
  try {
    const candidate = path.join(dir, 'installer.exe');
    const handle = await fs.open(candidate, 'wx');
    try {
      for (let offset = 0, index = 0; offset < release.size; offset += PART_SIZE, index += 1) {
        const expected = Math.min(PART_SIZE, release.size - offset);
        const part = await fetch(STORAGE + release.sha256 + '/' + String(index).padStart(3, '0'), {
          headers: { Authorization: authorization, apikey: KEY },
          redirect: 'error',
          signal: AbortSignal.timeout(45000)
        });
        const data = await readLimited(part, expected);
        if (data.length !== expected) throw Error('Incomplete desktop update part');
        await handle.writeFile(data);
        onProgress?.(Math.floor((offset + expected) / release.size * 100));
      }
    } finally {
      await handle.close();
    }
    if (!await fileMatches(candidate, release)) throw Error('Desktop installer checksum mismatch');
    await fs.rename(candidate, filepath);
    return { ...release, filepath };
  } finally {
    await fs.rm(dir, { recursive: true, force: true });
  }
}

module.exports = { PART_SIZE, validRelease, newer, fileMatches, getUpdate, stageUpdate };
