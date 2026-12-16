const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname,'../site/api/_bundle/app.js'),'utf8');
function part(start,end) {
  const a=source.indexOf(start), b=source.indexOf(end,a+1);
  assert(a>=0 && b>a,start);
  return source.slice(a,b);
}
// Exercise production sampling, tail validation and sorting without booting the UI.
// Deliberately favor idae in every strategy tie-breaker.
const run = new Function('res','a','fromScan','suffixes','banned','strategy','odds',`
  const GM='brutal', MAXLEN={brutal:5}, STATL=7, CFG={strategy,maxSolve:3,trap:2,K:10,brutal:{minLen:2,maxLen:5}};
  const BL=new Set(), BAN={me:banned.slice(0,2),opp:banned.slice(2)}, rk=()=>true;
  let BANSET=null;
  ${part('const banSet =','const BAN_SLOTS')}
  ${source.match(/^const rkOf = .*$/m)[0]}
  const GROUPS=[{suffixes}], adList=()=>[], capHit=()=>false, adDead=()=>false;
  ${part('const sufMap =','function firstSolve')}
  const map=sufMap(), getSM=()=>map, effOdds=()=>odds, evF=()=>1;
  const startCount=()=>5, solvesAfter=()=>5, solvesLeft=()=>5,endCount=()=>20,endOk=()=>true;
  ${part('function tailBase(', 'const getSM =').split('// ================= STRATEGI')[0]}
  const tailScan=w=>({...tailBase(w),cbScore:Number(w.endsWith('idae')),pReg:1,pBack:0,pAny:1});
  const stratScore=ts=>ts.cbScore,riskyTail=()=>false,strongLen=()=>1;
  const DCACHE=new Map(), TSM=new Map(), trapSolves=()=>({b:0}), adZeroSolveRisks=()=>[];
  const BNC=false, CAP=40, CMPX=new Set(),cmpTok=String,cmpLimOf=()=>4,STRB=3;
  const RBUD=a.length===1?90:140,b='',performance={now:()=>0};
  let CMPF,BTOT;
  ${part('function blockedRecommendation(', 'function render(res,')}
  ${part('const off = CFG.strategy === \'off\', ADL = adList(false)', '  { const lcN =')}
  return trap.map(x=>[x.w,x.p.suf]);
`);
const dict=process.argv[2]?fs.readFileSync(process.argv[2],'utf8').split(/\s+/):null;
const bans=['us','sia','ia','usi'], order=['arius','sia','us','idae'];
const odds={1:1,2:5,3:25,4:38,5:32};
for(const [prefix,word] of [['g','garius'],['ri','riparius']]){
  const sample=Array.from({length:2000},(_,i)=>prefix+'x'.repeat(i%8)+(i%7?'idae':'ius'));
  sample[1721]=word;
  const sets=[[prefix+'aidae',word],sample];
  if(dict)sets.push(dict.filter(w=>w!==prefix&&w.startsWith(prefix)));
  for(const words of sets)for(const scan of [false,true])for(const strategy of ['off','def']){
    const first=(suffixes,ban=bans,o=odds)=>run(words,prefix,scan,suffixes,ban,strategy,o)[0]?.[1];
    assert.equal(first(order),'arius');
    assert.equal(first(['idae','sia','us','arius']),'idae');
    assert.equal(first(order,[...bans,'arius']),'idae');
    assert.equal(first(order,bans,{...odds,5:0}),'idae');
    assert.equal(first(['us','arius','sia','idae'],[]),'us');
    assert.equal(first(['us','arius','sia','idae']),'arius');
  }
  console.log(prefix,word,'OK',sets.map(s=>s.length));
}
