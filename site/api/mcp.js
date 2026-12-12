'use strict';

const { isDeepStrictEqual } = require('node:util');
const { cloudMcpSnapshot } = require('./_bundle/cloud-mcp-snapshot.cjs');
const { presetTools, validatePresetTool, editPresets } = require('./_bundle/cloud-mcp-presets.cjs');
const { gameTools, byName:gameToolByName, gameWrites, gameRead } = require('./_bundle/cloud-mcp-game.cjs');
const { exploreWords } = require('./_bundle/cloud-mcp-explore.cjs');
const { listSharedSources, searchSharedSources } = require('./_bundle/cloud-mcp-shared-sources.cjs');
const { guideTool, topics } = require('./_bundle/cloud-mcp-guide.cjs');
const { botTools, itemSchemas, botCommands } = require('./_bundle/cloud-mcp-bot.cjs');
const issuer = 'https://ecakcbhjznzpabsdikph.supabase.co/auth/v1';
const readTools = [
  { name:'trap_inspect', description:'Look up exact answers (words beginning with the prefix) and triggers (words ending with it) in the synced 426800 dictionary. Returns returnRoutes through all suffix lengths 1–7 using the full synced dictionary, even if triggerWords is paginated. Use returnRoutes for combos and only claim a route is blocked after checking every eligible branch.',
    inputSchema:{type:'object',properties:{prefix:{type:'string',pattern:'^[a-z]{1,7}$'},limit:{type:'integer',minimum:1,maximum:100},offset:{type:'integer',minimum:0,maximum:1000000}},required:['prefix'],additionalProperties:false} },
  { name:'presets_list', description:'Read trap presets and groups saved in the account. Use the returned revision and preset IDs for edits; group positions are one-based.',
    inputSchema:{type:'object',properties:{},additionalProperties:false} },
  { name:'matches_list', description:'Read up to 50 saved matches, optionally by opponent.',
    inputSchema:{type:'object',properties:{player:{type:'string',maxLength:128}},additionalProperties:false} }
].map(tool => ({...tool,annotations:{readOnlyHint:true,destructiveHint:false}}));
const tools = [guideTool, ...botTools, ...readTools, ...presetTools, ...gameTools];
const writeTools = new Map(presetTools.map(tool => [tool.name,tool]));
const content = (value, isError = false) => ({
  ...(isError && {isError}),content:[{type:'text',text:JSON.stringify(value)}]
});

module.exports = async function handler(req,res) {
  res.setHeader('Cache-Control','no-store, private');
  const endpoint = process.env.WH_CHATBOT_MCP_URL || 'https://426800.vercel.app/api/mcp';
  const clients = (process.env.WH_CHATBOT_OAUTH_CLIENTS || '').split(',').filter(Boolean);
  const key = process.env.SUPABASE_PUBLISHABLE_KEY;
  if (req.method !== 'POST') return res.status(405).end();
  const challenge = () => {
    res.setHeader('WWW-Authenticate','Bearer resource_metadata="' + new URL('/api/mcp-resource',endpoint) + '"');
    return res.status(401).json({error:'Connect your 426800 account first.'});
  };
  const token = /^Bearer ([A-Za-z0-9._-]+)$/.exec(req.headers.authorization || '')?.[1];
  if (!token || token.length > 8192 || !clients.length || !key) return challenge();
  try {
    const claims = JSON.parse(Buffer.from(token.split('.')[1] || '','base64url').toString());
    if (claims.iss !== issuer || !clients.includes(claims.client_id) ||
        ![claims.aud].flat().includes(endpoint) || !/^[a-f0-9-]{36}$/i.test(claims.sub || '')) return challenge();
    const headers = {Authorization:'Bearer ' + token,apikey:key};
    const fetchJson = async path => {
      const result = await fetch(new URL(path,issuer),{headers,redirect:'error',signal:AbortSignal.timeout(10000)});
      if (!result.ok) throw Error('Account data unavailable.');
      return result.json();
    };
    const callRpc = (name, args) => fetch(new URL('/rest/v1/rpc/' + name,issuer),{
      method:'POST',headers:{...headers,'Content-Type':'application/json'},
      body:JSON.stringify(args),redirect:'error',signal:AbortSignal.timeout(10000)
    });
    // Auth verifies the token signature before any account data is read.
    const user = await fetchJson('/auth/v1/user').catch(() => null);
    if (!user || user.id !== claims.sub) return challenge();
    const body = req.body || {}, {id,method,params} = body;
    if (body.jsonrpc !== '2.0') return res.status(400).json({error:'Invalid JSON-RPC request.'});
    if (id === undefined) return res.status(202).end();
    const reply = result => res.json({jsonrpc:'2.0',id,result});
    if (method === 'initialize') return reply({protocolVersion:'2025-11-25',capabilities:{tools:{}},instructions:'Gunakan app_guide untuk memahami fitur dan istilah 426800, termasuk Salin untuk Bot. Untuk Salin untuk Bot, panggil word_explore_for_bot untuk calon kata baru, preset_traps_for_bot untuk trap dari preset, atau bot_commands_prepare untuk daftar yang sudah diketahui. Kembalikan perintah yang dihasilkan dalam blok kode. Gunakan tool akun untuk data aktual. Untuk menjawab trap lawan, utamakan trap_strategy dengan awalan persis dan mode. Minta kata terpakai jika belum diberikan. Gunakan word_explore jika perlu kandidat baru, lalu verifikasi sebelum menyebutnya bisa dimainkan. Gunakan trap_inspect untuk rincian trap. Gunakan returnRoutes untuk kombo; cek semua panjang akhiran yang relevan, termasuk yang lebih pendek. Ikuti nextSolveOffset untuk semua jawaban lawan dan nextTriggerOffset bila perlu daftar pemicu lengkap. Sebutkan kata konkret yang ditemukan. Jangan simpulkan bahwa potongan yang mirip bisa spawn. Bedakan hasil kamus, status bot, dan data match. Jawab ringkas tanpa nasihat dasar permainan.',serverInfo:{name:'426800',title:'426800',version:'0.3.0',websiteUrl:'https://426800.vercel.app',icons:[{src:'https://426800.vercel.app/favicon-42.svg',mimeType:'image/svg+xml',sizes:['any']}]}});
    if (method === 'ping') return reply({});
    if (method === 'tools/list') return reply({tools});
    if (method !== 'tools/call' || !tools.some(tool => tool.name === params?.name)) return res.json({jsonrpc:'2.0',id,error:{code:-32601,message:'Unknown operation'}});
    const args = params.arguments ?? {};
    if (params.name === 'bot_commands_prepare') {
      const [tool] = botTools;
      if (!validatePresetTool(tool,args) ||
          !validatePresetTool({inputSchema:itemSchemas[args.kind]},args.items)) {
        return reply(content({error:'Daftar tidak valid untuk jenis perintah bot yang dipilih.'},true));
      }
      return reply(content(botCommands(args.kind,args.items)));
    }
    if (params.name === guideTool.name) {
      if (!validatePresetTool(guideTool,args)) return reply(content({error:'Topik panduan tidak valid.'},true));
      return reply(content(args.topic ? {[args.topic]:topics[args.topic]} : topics));
    }
    const copyPreset = params.name === 'preset_traps_for_bot';
    if (copyPreset && !validatePresetTool(botTools.find(tool=>tool.name===params.name),args)) {
      return reply(content({error:'Mode, preset, atau grup untuk Salin ke Bot tidak valid.'},true));
    }
    const write = writeTools.get(params.name);
    if (write && !validatePresetTool(write,args)) return reply(content({error:'Parameter edit preset tidak valid.'},true));
    if (write || copyPreset || params.name === 'presets_list') {
      const response = await callRpc('chatbot_preset_state',{});
      if (response.status === 401 || response.status === 403) return challenge();
      if (!response.ok) throw Error('Account data unavailable.');
      const current = await response.json();
      if (copyPreset) {
        const set = current.presets[args.mode==='normal' ? 'normal' : 'brutal'];
        const preset = set?.list.find(item=>item.id===(args.presetId ?? set.active));
        if (!preset) return reply(content({error:'Preset tidak ditemukan. Periksa lewat presets_list.'},true));
        const group = args.group === undefined ? null : preset.groups[args.group-1];
        if (args.group !== undefined && !group) return reply(content({error:'Grup tidak ditemukan.'},true));
        const selected = (group ? [group] : preset.groups).flatMap(item=>item.suffixes);
        return reply(content({preset:preset.name,group:group?.name ?? null,...botCommands('traps',selected)}));
      }
      if (!write) return reply(content({...current.presets,revision:current.revision,canWrite:current.canWrite}));
      if (!current.canWrite) return reply(content({error:'Izin edit preset diperlukan. Aktifkan di https://426800.vercel.app/oauth/permissions.'},true));
      const conflict = () => reply(content({error:'Data berubah. Panggil presets_list lagi dan periksa target sebelum mengulangi perubahan.'},true));
      if (args.revision !== current.revision) return conflict();
      let change;
      try {
        change = editPresets(current.presets,params.name,args,current.blacklist);
      } catch (error) {
        return reply(content({error:error.message},true));
      }
      if (isDeepStrictEqual(current.presets,change.presets)) return reply(content({...change.result,revision:current.revision,changed:false}));
      const saved = await callRpc('chatbot_save_presets',{
        p_revision:current.revision,p_presets:change.presets,p_blacklisted:change.blacklisted || []
      });
      if (saved.status === 401 || saved.status === 403) return reply(content({error:'Izin edit preset tidak tersedia.'},true));
      if (!saved.ok) return reply(content({error:'Perubahan preset tidak dapat disimpan.'},true));
      const result = await saved.json();
      if (result.conflict) return conflict();
      return reply(content({...change.result,revision:result.revision,changed:true}));
    }
    const gameTool = gameToolByName.get(params.name);
    if (gameTool) {
      if (!validatePresetTool(gameTool,args)) return reply(content({error:'Parameter tidak valid.'},true));
      const buildEdit = Object.hasOwn(gameWrites,params.name) ? gameWrites[params.name] : null;
      if (buildEdit) {
        const result = await callRpc('chatbot_game_edit',buildEdit(args));
        if (result.status === 401 || result.status === 403) {
          return reply(content({error:'Izin edit data permainan diperlukan. Aktifkan di https://426800.vercel.app/oauth/permissions.'},true));
        }
        if (!result.ok) {
          const error = await result.json().catch(()=>({}));
          return reply(content({error:error.code==='22023' ? error.message : 'Perubahan gagal disimpan.'},true));
        }
        return reply(content(await result.json()));
      }
      if (params.name==='word_sources_list') {
        try { return reply(content((await listSharedSources(issuer,headers)).map(({id,kind,name})=>({id,kind,name})))); }
        catch (error) { return reply(content({error:error.message},true)); }
      }
      const needsDictionary = ['words_search','word_explore','word_explore_for_bot','trap_strategy'].includes(params.name);
      const calls = [callRpc(params.name==='device_commands_list'?'chatbot_device_status':'chatbot_game_state',{})];
      if (needsDictionary) calls.push(callRpc('chatbot_snapshot',{p_dictionary:true}));
      const [gameResponse,dictionaryResponse] = await Promise.all(calls);
      if ([gameResponse,dictionaryResponse].some(response=>response && (response.status===401 || response.status===403))) return challenge();
      if (!gameResponse.ok || (dictionaryResponse && !dictionaryResponse.ok)) throw Error('Game data unavailable.');
      const account = await gameResponse.json();
      if (params.name==='device_commands_list') return reply(content(account));
      if (params.name==='notes_list' && !account.canEditGame) return reply(content({
        error:'Izin akses catatan diperlukan. Aktifkan di https://426800.vercel.app/oauth/permissions.'
      },true));
      let snapshot;
      if (dictionaryResponse) {
        const {rows,dictionary} = await dictionaryResponse.json();
        snapshot = cloudMcpSnapshot(rows,dictionary.flatMap(chunk=>chunk.split(/\r?\n/)));
      }
      try {
        if (params.name==='word_explore' || params.name==='word_explore_for_bot') {
          const shared = args.sharedSourceIds ? searchSharedSources(issuer,headers,args.sharedSourceIds,args.startsWith)
            .catch(()=>({matches:[],unavailable:args.sharedSourceIds})) : null;
          const result = await exploreWords(snapshot,account.data,args,fetch,shared);
          if (params.name==='word_explore_for_bot') {
            result.bot = botCommands('words',result.candidates.map(candidate=>candidate.word));
          }
          return reply(content(result));
        }
        return reply(content(gameRead(params.name,args,account.data,snapshot)));
      } catch (error) {
        return reply(content({error:error.message},true));
      }
    }
    if (params.name === 'trap_inspect' && (typeof args.prefix !== 'string' || !/^[a-z]{1,7}$/.test(args.prefix))) return res.json({jsonrpc:'2.0',id,error:{code:-32602,message:'Invalid prefix'}});
    if (params.name === 'trap_inspect' && ((args.limit != null && (!Number.isInteger(args.limit) || args.limit < 1 || args.limit > 100)) || (args.offset != null && (!Number.isInteger(args.offset) || args.offset < 0 || args.offset > 1000000)))) return res.json({jsonrpc:'2.0',id,error:{code:-32602,message:'Invalid pagination'}});
    const rpc = await callRpc('chatbot_snapshot',{p_dictionary:params.name === 'trap_inspect'});
    if (rpc.status === 401 || rpc.status === 403) return challenge();
    if (!rpc.ok) throw Error('Account data unavailable.');
    const {rows,dictionary} = await rpc.json();
    const snapshot = cloudMcpSnapshot(rows,dictionary.flatMap(chunk => chunk.split(/\r?\n/)));
    const value = params.name === 'trap_inspect' ? snapshot.trap(args.prefix,{limit:args.limit ?? 30,offset:args.offset ?? 0}) :
      snapshot.matches.filter(match => !args.player || String(match.opp).toLowerCase() === String(args.player).toLowerCase())
        .slice(0,50).map(({id,opp,gm,res,ts}) => ({id,opp,gm,res,ts}));
    return reply(content(value));
  } catch {
    return res.status(502).json({error:'Unable to complete the 426800 account request.'});
  }
};
