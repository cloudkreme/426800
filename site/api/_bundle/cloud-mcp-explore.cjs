'use strict';
const { sourceNames } = require('./cloud-mcp-game.cjs');

const sources = {
  wikt:'Wiktionary Indonesia', wiki:'Wikipedia Indonesia', gbif:'GBIF', pubchem:'PubChem',
  chebi:'ChEBI', javlex:'Wiktionary Jawa', glr:'Google Language Resources', alay:'Kamus Alay',
  wilayah:'Wilayah Indonesia', singkatan:'Wiktionary Singkatan', affix:'Imbuhan'
};
const defaults = new Set(['wikt','wiki','gbif']);
const normalize = value => String(value || '').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
const splitWords = value => normalize(value).split(/[^a-z]+/).filter(Boolean);
const urls = {
  wikt:'https://id.wiktionary.org/w/api.php',
  wiki:'https://id.wikipedia.org/w/api.php',
  javlex:'https://jv.wiktionary.org/w/api.php',
  alay:'https://raw.githubusercontent.com/nasalsabila/kamus-alay/master/colloquial-indonesian-lexicon.csv',
  wilayah:'https://raw.githubusercontent.com/cahyadsn/wilayah/master/db/wilayah.sql'
};
const corpora = new Map();
async function fetchBody(url, fetcher) {
  const response = await fetcher(url,{headers:{'User-Agent':'426800/0.3 (https://426800.vercel.app/)'},redirect:'error',signal:AbortSignal.timeout(6500)});
  if (!response.ok || !response.body) throw Error('HTTP '+response.status);
  const decoder = new TextDecoder();
  let text='', bytes=0;
  for await (const part of response.body) {
    bytes+=part.byteLength;
    if (bytes>16*1024*1024) throw Error('Source response too large');
    text+=decoder.decode(part,{stream:true});
  }
  return text+decoder.decode();
}
const json = async (url, fetcher) => JSON.parse(await fetchBody(url,fetcher));
async function corpus(key, fetcher, parse) {
  const cached=corpora.get(key);
  if (cached && cached.until>Date.now()) return cached.result;
  const result=Promise.resolve().then(()=>parse(fetcher)).catch(error=>{corpora.delete(key);throw error;});
  corpora.set(key,{until:Date.now()+10*60*1000,result});
  return result;
}

async function wikimedia(key, prefix, fetcher) {
  const words=[];
  let continuation;
  for (let page=0;page<3;page++) {
    const q=new URLSearchParams({action:'query',list:'allpages',apprefix:prefix,aplimit:'100',apfilterredir:'nonredirects',format:'json'});
    if (continuation) q.set('apcontinue',continuation);
    const result=await json(urls[key]+'?'+q,fetcher);
    for (const row of result.query?.allpages ?? []) if (/^[a-z]+$/i.test(normalize(row.title))) words.push(normalize(row.title));
    continuation=result.continue?.apcontinue;
    if (!continuation) break;
  }
  return words;
}

function morph(pre, base) {
  if (pre!=='me' && pre!=='pe') return pre+base;
  const first=base[0];
  if ('lmnrwy'.includes(first)) return pre+base;
  if ('bfv'.includes(first)) return pre+'m'+base;
  if ('cdjz'.includes(first)) return pre+'n'+base;
  if ('aiueogh'.includes(first)) return pre+'ng'+base;
  const assimilated={p:'m',t:'n',s:'ny',k:'ng'}[first];
  return assimilated ? pre+assimilated+base.slice(1) : '';
}

async function collect(key, prefix, snapshot, cfg, fetcher) {
  if (['wikt','wiki','javlex'].includes(key)) return wikimedia(key,prefix,fetcher);
  const q=encodeURIComponent(prefix);
  if (key==='gbif') {
    const ranks=cfg.gbifSp ? ['GENUS','FAMILY','SPECIES'] : ['GENUS','FAMILY'];
    const data=await Promise.all(ranks.map(async rank => {
      const rows=await json('https://api.gbif.org/v1/species/suggest?q='+q+'&rank='+rank+'&limit=50',fetcher);
      const matching=rows.map(row=>({name:splitWords(row.canonicalName)[rank==='SPECIES'?1:0],id:row.key ?? row.nubKey}))
        .filter(row=>row.name?.startsWith(prefix));
      if (!cfg.gbifIN) return matching.map(row=>row.name);
      const known=await Promise.all(matching.filter(row=>Number.isSafeInteger(row.id)).slice(0,8).map(async row=>{
        const hits=await fetchBody('https://api.gbif.org/v1/occurrence/count?taxonKey='+row.id+'&country=ID',fetcher);
        return Number(hits)>0 ? row.name : null;
      }));
      return known.filter(Boolean);
    }));
    return data.flat();
  }
  if (key==='pubchem') return (await json('https://pubchem.ncbi.nlm.nih.gov/rest/autocomplete/compound/'+q+'/json?limit=100',fetcher))
    .dictionary_terms?.compound?.flatMap(splitWords) ?? [];
  if (key==='chebi') return (await json('https://www.ebi.ac.uk/ols4/api/suggest?q='+q+'&ontology=chebi&rows=100',fetcher))
    .response?.docs?.flatMap(row=>splitWords(row.autosuggest)) ?? [];
  if (key==='glr') return corpus(key,fetcher,async read=>(await Promise.all(['jv','su'].map(lang=>
    fetchBody('https://raw.githubusercontent.com/google/language-resources/master/'+lang+'/data/prompts.txt',read)))).flatMap(splitWords));
  if (key==='alay') return corpus(key,fetcher,async read=>splitWords(await fetchBody(urls.alay,read)));
  if (key==='wilayah') return corpus(key,fetcher,async read=>[...(await fetchBody(urls.wilayah,read)).matchAll(/'[\d.]+'\s*,\s*'([^']+)'/g)].flatMap(match=>splitWords(match[1])));
  if (key==='singkatan') return corpus(key,fetcher,async read=>{
    const q=new URLSearchParams({action:'parse',page:'Lampiran:Daftar_singkatan_dan_akronim_dalam_bahasa_Indonesia',prop:'wikitext',format:'json'});
    const result=await json(urls.wikt+'?'+q,read);
    return (result.parse?.wikitext?.['*'] ?? '').split('\n').map(line=>/^\s*\*\s*(?:'{2,3}|\[\[)?([A-Za-z][A-Za-z0-9./-]{1,20})/.exec(line)?.[1]).filter(Boolean).map(normalize);
  });
  const affixes=(cfg.afx ?? []).filter(value=>typeof value==='string' && /^[a-z]{0,7}-[a-z]{0,7}$/.test(value)).slice(0,40);
  const known=new Set(snapshot.words);
  const found=new Set();
  for (const affix of affixes) {
    const [pre,suffix]=affix.split('-');
    if (pre && !prefix.startsWith(pre) && !pre.startsWith(prefix)) continue;
    for (const base of snapshot.words) {
      if ((!pre && !base.startsWith(prefix)) || (pre && pre!=='me' && pre!=='pe' && !(pre+base).startsWith(prefix))) continue;
      if (cfg.afxSmart!==false && ![base+'an',base+'kan',base+'i','ber'+base,'di'+base,'ter'+base,'per'+base,'ke'+base+'an'].some(value=>known.has(value))) continue;
      const root=morph(pre,base);
      if (root && root.startsWith(prefix) && root.length+suffix.length<=15 && !known.has(root+suffix)) found.add(root+suffix);
      if (found.size>=300) return [...found];
    }
  }
  return [...found];
}

async function exploreWords(snapshot, state, args, fetcher=fetch, shared=null) {
  const cfg=state.wh_kbcfg_v1 ?? {}, prefix=args.startsWith;
  const selected=[...new Set(args.sources ?? sourceNames.filter(key=>cfg[key] ?? defaults.has(key)))];
  const limit=args.limit ?? 25;
  const excluded=new Set([...snapshot.words,...(state.wh_kbign_v1 ?? [])]);
  const settled=await Promise.allSettled(selected.map(key=>collect(key,prefix,snapshot,cfg,fetcher)));
  const found=new Map(), unavailable=[];
  const add = (value,source) => {
    const word=normalize(value);
    if (!word.startsWith(prefix) || word.length<=prefix.length || !/^[a-z]{2,128}$/.test(word) || excluded.has(word)) return;
    if (!found.has(word)) found.set(word,[]);
    if (!found.get(word).includes(source)) found.get(word).push(source);
  };
  settled.forEach((result,index)=>{
    const source=sources[selected[index]];
    if (result.status==='rejected') { unavailable.push(source); return; }
    for (const value of result.value) add(value,source);
  });
  const sharedReport=await shared;
  const checkedSources=selected.map(key=>sources[key]);
  for (const entry of sharedReport?.matches ?? []) {
    checkedSources.push(entry.source);
    for (const value of entry.words) add(value,entry.source);
  }
  unavailable.push(...(sharedReport?.unavailable ?? []));
  return {prefix,checkedSources,unavailable,total:found.size,
    candidates:[...found].sort((a,b)=>b[1].length-a[1].length || a[0].localeCompare(b[0])).slice(0,limit)
      .map(([word,sources])=>({word,sources,gameValidity:'unchecked'})),
    evidence:'Candidates are gathered from bounded online results or inferred affixes. Confirm game validity before using them.'};
}
module.exports={exploreWords};
