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
  return res.json({
    resource:endpoint,
    authorization_servers:['https://ecakcbhjznzpabsdikph.supabase.co/auth/v1'],
    bearer_methods_supported:['header']
  });
};
