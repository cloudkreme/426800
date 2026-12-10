const fs = require('fs');
const path = require('path');

const SUPABASE_URL = process.env.SUPABASE_URL || 'https://ecakcbhjznzpabsdikph.supabase.co';
const SUPABASE_KEY = process.env.SUPABASE_PUBLISHABLE_KEY || 'sb_publishable_IuhF60QLdYdpyb1Ke6onsw_u6QrUnW5';

let cachedHtml = null;
let cachedJs = null;

function readBundle() {
  if (cachedHtml === null) {
    cachedHtml = fs.readFileSync(path.join(__dirname, '_bundle', 'app.html'), 'utf8');
  }
  if (cachedJs === null) {
    cachedJs = fs.readFileSync(path.join(__dirname, '_bundle', 'app.js'), 'utf8');
  }
  return { html: cachedHtml, js: cachedJs };
}

module.exports = async function handler(req, res) {
  res.setHeader('Cache-Control', 'no-store, no-cache, must-revalidate, private');
  res.setHeader('X-Content-Type-Options', 'nosniff');

  if (req.method !== 'GET') {
    return res.status(405).json({ error: 'Method not allowed' });
  }

  const auth = req.headers.authorization || '';
  const match = auth.match(/^Bearer\s+(.+)$/i);
  if (!match) {
    return res.status(401).json({ error: 'Unauthorized' });
  }
  const token = match[1].trim();
  if (!token) {
    return res.status(401).json({ error: 'Unauthorized' });
  }

  try {
    const rpcRes = await fetch(`${SUPABASE_URL}/rest/v1/rpc/session_ok`, {
      method: 'POST',
      headers: {
        apikey: SUPABASE_KEY,
        Authorization: `Bearer ${token}`,
        'Content-Type': 'application/json'
      },
      body: '{}'
    });

    if (!rpcRes.ok) {
      return res.status(401).json({ error: 'Invalid session' });
    }

    const ok = await rpcRes.json();
    if (ok !== true) {
      return res.status(403).json({ error: 'Forbidden' });
    }

    if (req.query?.desktop === '1') return res.status(204).end();
    if (req.query?.desktop === 'installer') {
      const release = require('./_bundle/desktop-release.json');
      return release ? res.status(200).json(release) : res.status(204).end();
    }
    if (req.query?.desktop === 'update' || req.query?.desktop === 'payload') {
      const update = require('./_bundle/desktop-update.json');
      if (!update || req.query.runtime !== '1') return res.status(204).end();
      if (req.query.desktop === 'update') return res.status(200).json(update.release);
      if (req.query.sha !== update.release.sha256) return res.status(404).end();
      res.setHeader('Content-Type', 'application/octet-stream');
      return res.status(200).send(Buffer.from(update.payload, 'base64'));
    }
    if (req.query?.session === '1') return res.status(204).end();
    const bundle = readBundle();
    return res.status(200).json(bundle);
  } catch (err) {
    return res.status(500).json({ error: 'Failed to load application bundle' });
  }
};
