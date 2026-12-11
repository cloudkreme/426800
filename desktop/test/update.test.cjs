const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { gzipSync } = require('node:zlib');
const test = require('node:test');
const { UPDATE_FILES, getUpdate, stageUpdate, activateUpdate } = require('../update.cjs');

async function setup(t, change) {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), '426800-update-test-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  await fs.mkdir(path.join(root, 'site/js'), { recursive: true });
  await fs.writeFile(path.join(root, 'site/js/supabase.js'), 'bootstrap SDK');
  const files = Object.fromEntries(UPDATE_FILES.map(file => [file, Buffer.from(file).toString('base64')]));
  files['package.json'] = Buffer.from('{"version":"1.1.8"}').toString('base64');
  if (change === 'unexpected') files['../untrusted'] = 'YQ==';
  const payload = gzipSync(JSON.stringify(files));
  const release = {
    version: '1.1.8', runtime: 1, kind: 'app-data', notes: ['Rilis baru'], platform: 'win32-x64',
    size: payload.length, sha256: createHash('sha256').update(payload).digest('hex')
  };
  const requests = [];
  const fetch = async (url, options) => {
    requests.push(url);
    assert.equal(options.redirect, 'error');
    assert.equal(options.headers.Authorization, 'Bearer test-user-session');
    if (url.endsWith('desktop=update')) return Response.json(release);
    assert(url.endsWith('desktop=payload&sha=' + release.sha256));
    return new Response(change === 'corrupt' ? Buffer.alloc(payload.length) : payload);
  };
  return {
    updatesDir: path.join(root, 'updates'), bootstrapDir: root, release, requests, fetch, payload,
    authorization: 'Bearer test-user-session', installedVersion: '1.1.7'
  };
}

test('checking returns notes without downloading or activating an update', async t => {
  const config = await setup(t);
  assert.deepEqual(await getUpdate(config), config.release);
  assert.equal(config.requests.length, 1);
  assert.equal(await getUpdate({ ...config, installedVersion: '1.1.8' }), null);
  await assert.rejects(fs.access(config.updatesDir), { code: 'ENOENT' });
});

test('verified data is staged separately and only activated explicitly', async t => {
  const config = await setup(t);
  const release = await stageUpdate(config);
  assert.equal(await fs.readFile(path.join(release.dir, 'site/js/supabase.js'), 'utf8'), 'bootstrap SDK');
  const active = path.join(config.updatesDir, 'active');
  await assert.rejects(fs.access(active), { code: 'ENOENT' });
  await fs.writeFile(active, 'release-old');
  await activateUpdate(config.updatesDir, release);
  assert.equal(await fs.readFile(active, 'utf8'), path.basename(release.dir));
  assert.equal(await fs.readFile(path.join(release.dir, 'update-complete.txt'), 'utf8'), '1.1.8');
});

test('corrupt data and unexpected paths cannot activate a release', async t => {
  for (const [change, message] of [['corrupt', /checksum/], ['unexpected', /Unexpected/]]) {
    const config = await setup(t, change);
    await assert.rejects(stageUpdate(config), message);
    await assert.rejects(fs.access(config.updatesDir), { code: 'ENOENT' });
  }
});

test('manual patch is staged only if it matches the authenticated release', async t => {
  const config = await setup(t);
  const patchFile = path.join(config.bootstrapDir, '426800-update-v1.1.8.426800patch');
  await fs.writeFile(patchFile, config.payload);
  const release = await stageUpdate({ ...config, patchFile });
  assert.equal(release.sha256, config.release.sha256);
  assert.equal(config.requests.length, 1);
  await assert.rejects(fs.access(path.join(config.updatesDir, 'active')), { code: 'ENOENT' });
  await fs.writeFile(patchFile, Buffer.alloc(config.payload.length));
  await assert.rejects(stageUpdate({ ...config, patchFile }), /checksum/);
  await fs.writeFile(patchFile, Buffer.alloc(config.payload.length + 1));
  await assert.rejects(stageUpdate({ ...config, patchFile }), /exceeded/);
});

test('dropped patch bytes use the same authenticated integrity checks', async t => {
  const config = await setup(t);
  const release = await stageUpdate({ ...config, patchBody: new Response(config.payload).body });
  assert.equal(release.sha256, config.release.sha256);
  assert.equal(config.requests.length, 1);
  await assert.rejects(fs.access(path.join(config.updatesDir, 'active')), { code: 'ENOENT' });
  await assert.rejects(stageUpdate({
    ...config, patchBody: new Response(Buffer.alloc(config.payload.length)).body
  }), /checksum/);
});
