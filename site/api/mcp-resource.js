'use strict';
module.exports = function (req,res) {
  const endpoint = process.env.WH_CHATBOT_MCP_URL || 'https://426800.vercel.app/api/mcp';
  res.setHeader('Cache-Control','no-store');
  if (req.method !== 'GET') return res.status(405).end();
  if (req.query?.consent === '1') {
    const clients = (process.env.WH_CHATBOT_OAUTH_CLIENTS || '').split(',').filter(Boolean);
    if (!clients.length) return res.status(503).json({error:'No approved connector clients.'});
    return res.json({clients});
  }
  if (req.query?.setup === '1') {
    const allowed = new Set((process.env.WH_CHATBOT_OAUTH_CLIENTS || '').split(',').map(id => id.trim()));
    const configured = {
      claude:process.env.WH_CHATBOT_CLAUDE_CLIENT_ID || '11de289f-3c2c-4880-848e-31d56ad232f1',
      chatgpt:process.env.WH_CHATBOT_CHATGPT_CLIENT_ID
    };
    const clients = Object.fromEntries(Object.entries(configured).filter(([,id]) =>
      /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(id || '') && allowed.has(id)));
    res.setHeader('Access-Control-Allow-Origin','*');
    return res.json({endpoint,clients});
  }
  return res.json({
    resource:endpoint,
    authorization_servers:['https://ecakcbhjznzpabsdikph.supabase.co/auth/v1'],
    bearer_methods_supported:['header']
  });
};
