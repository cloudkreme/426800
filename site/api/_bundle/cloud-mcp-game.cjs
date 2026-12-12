'use strict';

const prefix = {type:'string',pattern:'^[a-z]{1,7}$'};
const word = {type:'string',pattern:'^[a-z]{2,128}$'};
const fragment = {type:'string',pattern:'^[a-z]{1,128}$'};
const choices = (...values) => ({type:'string',enum:values});
const items = (schema, minItems = 1, maxItems = 100) => ({type:'array',items:schema,minItems,maxItems});
const number = (minimum, maximum) => ({type:'integer',minimum,maximum});
const gameMode = choices('normal','brutal','ranked');
const resultLimit = number(1,100);
const sourceNames = ['wikt','wiki','gbif','pubchem','chebi','javlex','glr','alay','wilayah','singkatan','affix'];
function tool(name, description, properties = {}, required = [], access = 'read') {
  return {name,description,inputSchema:{type:'object',properties,required,additionalProperties:false},
    annotations:{readOnlyHint:access==='read',destructiveHint:access==='delete',openWorldHint:['word_explore','word_explore_for_bot'].includes(name)}};
}

const gameTools = [
  tool('game_state','Read synced game mode, bans, opponent, first turn, and recent scan log. Used words in an open app are local; ask the user before estimating a live turn.'),
  tool('notes_list','Read account notes, most recent first.',{limit:resultLimit}),
  tool('trap_status_list','List explicitly valid or blacklisted traps. Filter by prefix and paginate.',{status:choices('valid','blacklist'),startsWith:prefix,limit:resultLimit,offset:number(0,1000000)}),
  tool('words_search','Search synced 426800 dictionary by exact word, start, end, or both. Return pagination.',{exact:word,startsWith:fragment,endsWith:fragment,limit:resultLimit,offset:number(0,1000000)}),
  tool('word_sources_list','List published shared word sources and their IDs for word_explore.'),
  tool('word_explore','Find new candidate words outside the synced dictionary from the online sources used by 426800. Results are candidates; game validity remains unverified.',{
    startsWith:prefix,sources:items(choices(...sourceNames),0,sourceNames.length),
    sharedSourceIds:items({type:'string',pattern:'^[a-z0-9-]{1,80}$'},1,3),limit:resultLimit
  },['startsWith']),
  tool('word_explore_for_bot','Jalankan Eksplor Kata lalu Salin untuk Bot dari kandidat yang ditemukan. Mengembalikan sumber kandidat dan perintah Discord sk cek siap salin.',{
    startsWith:prefix,sources:items(choices(...sourceNames),0,sourceNames.length),
    sharedSourceIds:items({type:'string',pattern:'^[a-z0-9-]{1,80}$'},1,3),limit:resultLimit
  },['startsWith']),
  tool('trap_strategy','Plan how to answer an exact incoming trap (e.g. ianus), and find counter-traps. Rank concrete moves using all allowed suffix lengths, both bans, used words, bot validity, preset priorities and likely opponent replies. Explain whichever input and evidence limits apply.',{
    incoming:prefix,mode:gameMode,rankedLength:number(5,7),usedWords:items(word,0,1000),bannedPrefixes:items(prefix,0,30),limit:number(1,20)
  },['incoming']),
  tool('words_add','Add words to the account dictionary.',{words:items(word)},['words'],'write'),
  tool('words_remove','Remove words from the account dictionary, including personal overrides of shared dictionary words.',{words:items(word)},['words'],'delete'),
  tool('words_replace','Rename a word in the account dictionary.',{oldWord:word,newWord:word},['oldWord','newWord'],'delete'),
  tool('trap_status_set','Set trap status, move Blacklist to Valid, whitelist, or remove a Valid mark. Does not alter preset membership.',{
    prefixes:items(prefix),status:choices('blacklist','valid','unchecked','unblacklist','remove_valid')
  },['prefixes','status'],'delete'),
  tool('bans_edit','Add, remove, replace, or clear bans for you (me), opponent (opp), your default list (def), or both current sides. Use any with add to fill the opponent list first. Maximum eight per list.',{
    action:choices('add','remove','replace','clear'),side:choices('me','opp','def','both','any'),prefixes:items(prefix,0,100)
  },['action','side'],'delete'),
  tool('game_mode_set','Set Normal, Brutal, or Ranked. Ranked supports lengths 5, 6, or 7.',{mode:gameMode,rankedLength:number(5,7)},['mode'],'write'),
  tool('match_setup','Set current opponent or first turn; add/remove a Brutal limit or add a candidate to Adaptif. Adaptif still applies its validity and solve thresholds.',{
    action:choices('player','first','limit','unlimit','adaptive'),player:{type:'string',pattern:'^[A-Za-z0-9_]{0,40}$'},
    side:choices('me','opp',''),prefixes:items(prefix)
  },['action'],'write'),
  tool('note_add','Create a standalone note or attach it to the current game, as the Command Palette does.',{
    text:{type:'string',minLength:1,maxLength:2000},attachToMatch:{type:'boolean'}
  },['text'],'write'),
  tool('device_command_queue','Queue a Command Palette action requiring a running app. It is pending until the user opens 426800 and runs it from the queue. Reset and Save Match open the existing confirmation dialog; AFK and hide require the Windows app or Bridge as appropriate.',{
    command:choices('reset','simpan match','putus rantai','afk','hide','catatan','buka blacklist','buka valid')
  },['command'],'delete'),
  tool('device_commands_list','Read queued Command Palette commands and their device status.')
];
const byName = new Map(gameTools.map(value => [value.name,value]));
const gameWrites = {
  words_add: a => ({p_op:'words_add',p_items:a.words}),
  words_remove: a => ({p_op:'words_remove',p_items:a.words}),
  words_replace: a => ({p_op:'words_replace',p_items:[a.oldWord],p_value:a.newWord}),
  trap_status_set: a => ({p_op:'trap_status',p_items:a.prefixes,p_value:a.status}),
  bans_edit: a => ({p_op:'ban_'+a.action,p_target:a.side,p_items:a.prefixes ?? []}),
  game_mode_set: a => ({p_op:'mode',p_value:a.mode,p_target:a.rankedLength ? String(a.rankedLength) : null}),
  match_setup: a => ({p_op:a.action,p_items:a.prefixes ?? [],p_value:a.action==='player' ? a.player : a.side}),
  note_add: a => ({p_op:'note',p_value:a.text,p_target:a.attachToMatch===false ? 'standalone' : 'match'}),
  device_command_queue: a => ({p_op:'device_command',p_value:a.command})
};

function modeContext(state, args = {}) {
  const mode = args.mode ?? (state.wh_gm==='normal' ? 'normal' : state.wh_ranked===false ? 'brutal' : 'ranked');
  const length = mode==='normal' ? 3 : mode==='brutal' ? 5 : args.rankedLength ?? state.wh_len ?? 5;
  const bans = state.wh_bans_v1 ?? {};
  const banned = new Set(args.bannedPrefixes ?? (mode==='ranked' ? [...(bans.me ?? []),...(bans.opp ?? [])].filter(Boolean) : []));
  return {mode,length,banned};
}

function planStrategy(snapshot, state, args) {
  const {mode,length,banned} = modeContext(state,args);
  const used = new Set(args.usedWords ?? []);
  const usedByPrefix = new Map();
  for (const word of used) for (let size=1;size<=Math.min(length,word.length-1);size++) {
    const prefix=word.slice(0,size);
    usedByPrefix.set(prefix,(usedByPrefix.get(prefix) ?? 0)+1);
  }
  const blacklisted = new Set(state.wh_bl_v1 ?? []);
  const verified = new Set(state.wh_valid_v1 ?? []);
  const bot = state.wh_discord_candidates_v1 ?? {};
  const presets = snapshot.presets[mode==='normal' ? 'normal' : 'brutal'];
  const active = presets?.list?.find(preset => preset.id===presets.active);
  const priority = new Map();
  active?.groups?.forEach((group,index) => {
    if (!group.off) for (const suffix of group.suffixes) if (!priority.has(suffix)) priority.set(suffix,index+1);
  });

  const all = snapshot.words;
  const find = term => {
    let lo=0, hi=all.length;
    while (lo<hi) {
      const mid=(lo+hi)>>>1;
      if (all[mid]<term) lo=mid+1;
      else hi=mid;
    }
    return lo;
  };
  const sets = new Map();
  function candidates(term) {
    if (!sets.has(term)) {
      const start=find(term), last=term.at(-1);
      const end=find(term.slice(0,-1)+String.fromCharCode(last.charCodeAt(0)+1));
      const words=[];
      let total=0;
      const exact=all[start]===term;
      const count=end-start-Number(exact);
      for (let i=start+Number(exact); i<end; i++) {
        if (used.has(all[i])) continue;
        total++;
        if (words.length<121) words.push(all[i]);
      }
      sets.set(term,{count,total,words});
    }
    return sets.get(term);
  }
  function tails(word, played = []) {
    const options=[];
    for (let size=Math.min(length,word.length-1); size>=1; size--) {
      const tail=word.slice(-size);
      const report=Object.hasOwn(bot,tail) ? bot[tail] : null;
      if (banned.has(tail) || blacklisted.has(tail) || report?.ok===false) continue;
      const entry=candidates(tail);
      const initial=Math.max(entry.count,Number.isSafeInteger(report?.sol) ? report.sol : 0);
      if (initial<2 && !(initial===1 && (report?.ok===true || verified.has(tail)))) continue;
      if (size===1 && options.some(option=>option.prefix.length===2)) continue;
      const blocked=[...played,word].filter(item=>item!==tail && item.startsWith(tail));
      const remaining=Math.max(0,entry.total-blocked.length);
      const usedHere=usedByPrefix.get(tail) ?? 0;
      const botRemaining=Number.isSafeInteger(report?.sol) ? Math.max(0,report.sol-usedHere-blocked.length) : null;
      options.push({prefix:tail,dictionaryRemaining:remaining,botRemaining,
        risk:Math.max(remaining,botRemaining ?? 0),group:priority.get(tail) ?? null,
        evidence:report?.ok===true ? 'bot-valid' : verified.has(tail) ? 'marked-valid' : 'dictionary'});
    }
    return options;
  }
  const source=candidates(args.incoming);
  function evaluate(word) {
    const options=tails(word);
    const responses=[];
    for (const option of options) {
      const opponent=candidates(option.prefix);
      let unable=0, checked=0;
      const examples=[];
      for (const reply of opponent.words.filter(candidate=>candidate!==word).slice(0,16)) {
        const returnTails=tails(reply,[word]);
        checked++;
        if (returnTails.some(tail=>tail.dictionaryRemaining===0)) {
          unable++;
          if (examples.length<2) examples.push({opponentWord:reply,returns: returnTails
            .filter(tail=>tail.dictionaryRemaining===0).map(tail=>tail.prefix)});
        }
      }
      responses.push({prefix:option.prefix,checked,branchesWithNoDictionaryReply:unable,
        complete:option.dictionaryRemaining===checked,examples});
    }
    const worstRemaining=options.length ? Math.max(...options.map(option=>option.risk)) : null;
    const returnRisk=responses.reduce((total,response)=>total+response.branchesWithNoDictionaryReply,0);
    const minGroup=Math.min(...options.map(option=>option.group ?? 10000),10000);
    return {word,tails:options,worstRemaining,returnRisk,opponentResponses:responses,minGroup};
  }
  const moves=source.words.slice(0,100).map(evaluate).sort((a,b)=>
    (a.worstRemaining ?? 1e9)-(b.worstRemaining ?? 1e9) || a.returnRisk-b.returnRisk || a.minGroup-b.minGroup || a.word.localeCompare(b.word));
  const report=Object.hasOwn(bot,args.incoming) ? bot[args.incoming] : null;
  return {incoming:args.incoming,mode,maxSuffixLength:length,bans:[...banned],usedWordCount:used.size,usedWordsProvided:args.usedWords!==undefined,
    comingFrom:{dictionaryTotal:source.count,dictionaryRemaining:source.total,botTotal:report?.sol ?? null},
    reviewedMoves:moves.length,moreMoves:source.total>moves.length,
    counterTraps:moves.slice(0,20).flatMap(move=>move.tails.filter(tail=>tail.risk<=3)
      .map(tail=>({word:move.word,...tail}))).sort((a,b)=>a.risk-b.risk || (a.group ?? 10000)-(b.group ?? 10000))
      .slice(0,args.limit ?? 8),
    moves:moves.slice(0,args.limit ?? 8),
    evidence:'Dictionary branches and bot totals are separate. A modeled suffix is a possibility, not a guaranteed spawn. Opponent replies are sampled up to 16 per suffix; a response set marked incomplete is not exhaustive. Live counters and previous appearances may change eligibility.'};
}

function gameRead(name, args, state, snapshot) {
  if (name==='game_state') {
    const {mode,length,banned}=modeContext(state);
    const {player='',first='',manual=[],lim=[],log=[]}=state.wh_adapt_v1 ?? {};
    return {mode,maxSuffixLength:length,bans:state.wh_bans_v1 ?? {},activeBanPrefixes:[...banned],player,first,adaptive:manual,limits:lim,recentScans:log.slice(-25)};
  }
  if (name==='notes_list') return (state.wh_notes_v1 ?? []).slice(0,args.limit ?? 30);
  if (name==='trap_status_list') {
    const groups={valid:state.wh_valid_v1 ?? [],blacklist:state.wh_bl_v1 ?? []};
    const rows=(args.status ? [args.status] : ['valid','blacklist']).flatMap(status=>
      groups[status].filter(term=>!args.startsWith || term.startsWith(args.startsWith)).sort().map(term=>({prefix:term,status})));
    return page(rows,args);
  }
  if (name==='words_search') {
    if (!args.exact && !args.startsWith && !args.endsWith) throw Error('Tentukan kata, awalan, atau akhiran.');
    return page(snapshot.words.filter(word=>(!args.exact || word===args.exact) &&
      (!args.startsWith || word.startsWith(args.startsWith)) && (!args.endsWith || word.endsWith(args.endsWith))),args);
  }
  return planStrategy(snapshot,state,args);
}
function page(rows,{limit=30,offset=0}) {
  return {results:rows.slice(offset,offset+limit),total:rows.length,nextOffset:offset+limit<rows.length ? offset+limit : null};
}

module.exports = {gameTools,byName,gameWrites,gameRead,planStrategy,sourceNames};
