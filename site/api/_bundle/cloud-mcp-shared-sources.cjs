'use strict';

const filePattern = /^([a-z0-9-]{1,80})--(kata|tumbuhan|campuran)--([A-Za-z0-9_-]+)\.json$/;
async function listSharedSources(origin,headers,fetcher=fetch) {
  const sources=[];
  for (let offset=0;offset<500;offset+=100) {
    const response=await fetcher(new URL('/storage/v1/object/list/member-files',origin),{
      method:'POST',headers:{...headers,'Content-Type':'application/json'},redirect:'error',signal:AbortSignal.timeout(7000),
      body:JSON.stringify({prefix:'sources',offset,limit:100,sortBy:{column:'name',order:'asc'}})
    });
    if (!response.ok) throw Error('Sumber bersama tidak dapat dimuat.');
    const files=await response.json();
    for (const file of files) {
      const match=filePattern.exec(file.name);
      if (match) sources.push({id:match[1],kind:match[2],name:match[3].replace(/_/g,' '),file:file.name});
    }
    if (files.length<100) break;
  }
  return sources;
}

async function searchSharedSources(origin,headers,ids,prefix,fetcher=fetch) {
  const sources=await listSharedSources(origin,headers,fetcher);
  const matches=[], unavailable=[];
  for (const id of new Set(ids)) {
    const source=sources.find(entry=>entry.id===id);
    if (!source) { unavailable.push(id); continue; }
    try {
      const response=await fetcher(new URL('/storage/v1/object/authenticated/member-files/sources/'+encodeURIComponent(source.file),origin),
        {headers,redirect:'error',signal:AbortSignal.timeout(12000)});
      if (!response.ok || !response.body) throw Error('Source unavailable');
      const chunks=[];
      let size=0;
      for await (const chunk of response.body) {
        size+=chunk.byteLength;
        if (size>52428800) throw Error('Source too large');
        chunks.push(chunk);
      }
      const {words}=JSON.parse(Buffer.concat(chunks,size));
      matches.push({source:source.name,words:words.filter(word=>typeof word==='string' && word.startsWith(prefix)).slice(0,1000)});
    } catch { unavailable.push(source.name); }
  }
  return {matches,unavailable};
}
module.exports={listSharedSources,searchSharedSources};
