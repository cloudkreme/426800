const { createHash } = require('node:crypto');
const { createReadStream } = require('node:fs');
const fs = require('node:fs/promises');
const path = require('node:path');
const { PART_SIZE, validRelease } = require('./update.cjs');

const ENDPOINT = 'https://ecakcbhjznzpabsdikph.supabase.co/functions/v1/desktop-release-upload';

async function describe(filepath, version) {
  const hash = createHash('sha256');
  const parts = [];
  let size = 0;
  for await (const chunk of createReadStream(filepath, { highWaterMark: PART_SIZE })) {
    size += chunk.length;
    hash.update(chunk);
    parts.push({ size: chunk.length, sha256: createHash('sha256').update(chunk).digest('hex') });
  }
  const manifest = { version, platform: 'win32-x64', sha256: hash.digest('hex'), size };
  if (!validRelease(manifest)) throw Error('Invalid Windows release');
  return { manifest, parts };
}

async function upload(filepath, plan, secret) {
  const pending = new Set();
  const failures = [];
  let sent = 0;
  async function writePart(chunk, index) {
    let status;
    for (let attempt = 0; attempt < 3; attempt += 1) {
      const res = await fetch(ENDPOINT + '?part=' + index, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/octet-stream', 'X-Release-Upload': secret },
        body: chunk,
        redirect: 'error',
        signal: AbortSignal.timeout(60000)
      });
      status = res.status;
      await res.body?.cancel();
      if (res.ok) {
        sent += 1;
        if (sent % 10 === 0 || sent === plan.parts.length) console.log('Uploaded', sent, '/', plan.parts.length);
        return;
      }
      if (status < 500 && status !== 429) break;
      await new Promise(resolve => setTimeout(resolve, 1000 * (attempt + 1)));
    }
    throw Error('Could not upload part ' + index + ' (HTTP ' + status + ')');
  }
  let i = 0;
  for await (const chunk of createReadStream(filepath, { highWaterMark: PART_SIZE })) {
    if (pending.size >= 3) await Promise.race(pending);
    if (failures.length) break;
    const job = writePart(chunk, i++).catch(error => failures.push(error)).finally(() => pending.delete(job));
    pending.add(job);
  }
  await Promise.all(pending);
  if (failures.length) throw failures[0];
  if (sent !== plan.parts.length) throw Error('Incomplete release upload');
}

if (require.main === module) {
  (async () => {
    const [mode, input, planPath, baseVersion, notesPath] = process.argv.slice(2);
    if (!input || !planPath || !['plan', 'upload'].includes(mode)) {
      throw Error('Usage: node desktop/publish-release.cjs plan|upload ARTIFACT PLAN_JSON [BASE_VERSION NOTES_JSON]');
    }
    if (mode === 'plan') {
      const { version } = require('./package.json');
      const plan = await describe(path.resolve(input), version);
      if (baseVersion || notesPath) {
        if (!baseVersion || !notesPath || !require('./update.cjs').newer(version, baseVersion)) throw Error('Invalid patch base version');
        const notes = JSON.parse(await fs.readFile(notesPath, 'utf8'));
        if (!Array.isArray(notes) || !notes.length || notes.some(note => typeof note !== 'string' || !note.trim() || note.length > 240)) {
          throw Error('Invalid patch release notes');
        }
        Object.assign(plan.manifest, { kind: 'patch', baseVersion, notes });
      }
      await fs.writeFile(planPath, JSON.stringify(plan, null, 2) + '\n', { mode: 0o600 });
      console.log(plan.manifest);
    } else {
      const plan = JSON.parse(await fs.readFile(planPath, 'utf8'));
      const secretFile = process.env.WH_RELEASE_SECRET_FILE;
      if (!secretFile) throw Error('WH_RELEASE_SECRET_FILE is required');
      const secret = (await fs.readFile(secretFile, 'utf8')).trim();
      if (!/^[a-f0-9]{64}$/.test(secret)) throw Error('Invalid upload credential');
      const actual = await describe(path.resolve(input), plan.manifest.version);
      const { kind, baseVersion, notes, ...binary } = plan.manifest;
      if (JSON.stringify(actual) !== JSON.stringify({ manifest: binary, parts: plan.parts })) {
        throw Error('Artifact changed since release plan was created');
      }
      await upload(path.resolve(input), plan, secret);
    }
  })().catch(error => { console.error(error.message); process.exitCode = 1; });
}
