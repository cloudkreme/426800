const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { PART_SIZE, getUpdate, stageUpdate, fileMatches } = require('../update.cjs');

async function setup(t, alter = '') {
  const cacheDir = await fs.mkdtemp(path.join(os.tmpdir(), '426800-test-update-'));
  t.after(() => fs.rm(cacheDir, { recursive: true, force: true }));
  const data = Buffer.alloc(PART_SIZE + 41, 42);
  const release = {
    version: '1.2.0', baseVersion: '1.1.0', kind: 'patch', notes: ['Rilis baru'], platform: 'win32-x64', size: data.length,
    sha256: createHash('sha256').update(data).digest('hex')
  };
  const requests = [];
  const fetch = async (url, options) => {
    requests.push(url);
    assert.equal(options.redirect, 'error');
    assert.equal(options.headers.Authorization, 'Bearer test-user-session');
    if (url === 'https://426800.vercel.app/api/bundle?desktop=update') {
      return Response.json(release);
    }
    assert.match(url, new RegExp('^https://ecakcbhjznzpabsdikph\\.supabase\\.co/storage/v1/object/authenticated/bridge/desktop/' + release.sha256 + '/00[01]$'));
    const part = url.endsWith('000') ? data.subarray(0, PART_SIZE) : data.subarray(PART_SIZE);
    if (url.endsWith('001') && alter === 'corrupt') return new Response(Buffer.alloc(part.length));
    if (url.endsWith('001') && alter === 'truncate') return new Response(part.subarray(0, 10));
    return new Response(part);
  };
  return { cacheDir, data, release, requests, fetch, authorization: 'Bearer test-user-session', installedVersion: '1.1.0' };
}

test('checking shows release notes without downloading the patch', async t => {
  const config = await setup(t);
  assert.deepEqual(await getUpdate(config), config.release);
  assert.equal(config.requests.length, 1);
  assert.deepEqual(await fs.readdir(config.cacheDir), []);
  assert.equal(await getUpdate({ ...config, installedVersion: '1.0.0' }), null);
});

test('stages the complete Windows patch and verifies cached bytes before reuse', async t => {
  const config = await setup(t);
  const update = await stageUpdate(config);
  assert.equal(update.version, '1.2.0');
  assert.deepEqual(await fs.readFile(update.filepath), config.data);
  assert.equal(config.requests.length, 3);
  assert.equal((await stageUpdate(config)).filepath, update.filepath);
  assert.equal(config.requests.length, 4);
  await fs.writeFile(update.filepath, 'tampered');
  assert.equal(await fileMatches(update.filepath, update), false);
  await stageUpdate(config);
  assert.equal(await fileMatches(update.filepath, update), true);
});
test('rejects corrupt and incomplete parts without leaving an installable file', async t => {
  for (const alter of ['corrupt', 'truncate']) {
    const config = await setup(t, alter);
    await assert.rejects(stageUpdate(config), /checksum mismatch|Incomplete desktop update part/);
    assert.deepEqual(await fs.readdir(config.cacheDir), []);
  }
});
test('rejects unapproved, invalid, equal and older releases', async t => {
  const config = await setup(t);
  assert.equal(await stageUpdate({ ...config, installedVersion: '1.2.0' }), null);
  assert.equal(await stageUpdate({ ...config, installedVersion: '2.0.0' }), null);
  await assert.rejects(stageUpdate({ ...config, fetch: async () => new Response(null, { status: 403 }) }), /HTTP 403/);
  await assert.rejects(stageUpdate({ ...config, fetch: async () => Response.json({ ...config.release, sha256: '../outside' }) }), /Invalid desktop release metadata/);
  assert.deepEqual(await fs.readdir(config.cacheDir), []);
});
