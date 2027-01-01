'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const lang=process.env.YUI_LANG||'zh-CN';
assert(['zh-CN','zh-TW','ja','ko','en','es','pt','ru'].includes(lang),'Invalid episode locale');
const copy=require('./week2-copy/'+lang+'.json');
const source=require('./week2-copy/zh-CN.json');
const joiner=['zh-CN','zh-TW','ja'].includes(lang)?'':' ';
const candyTimes={
  1001:[0,1.75,3.1],1002:[0,.9,1.76,3.39],1003:[0,3.12],
  1004:[0,1.98],1005:[0,1.37],1006:[0,1.12,2.37]
};
function verify(ref,value,key) {
  if(typeof ref==='string'){
    assert(typeof value==='string'&&value.trim(),lang+' missing '+key);
    return;
  }
  assert(value&&Array.isArray(ref)===Array.isArray(value),lang+' invalid '+key);
  assert.deepEqual(Object.keys(value).sort(),Object.keys(ref).sort(),lang+' mismatch '+key);
  for(const name of Object.keys(ref))verify(ref[name],value[name],key+'.'+name);
}
verify(source,copy,'week2');

// The sticker pilot originally timed each beat independently of its
// single-cue audio record. Retain both sets of timing data.
function candy(){
  return Object.fromEntries(Object.entries(candyTimes).map(([id,times])=>{
    const phrases=copy.voice[id];
    assert.equal(phrases.length,times.length,lang+' sticker beats '+id);
    return [id,times.map((at,i)=>[at,phrases[i]])];
  }));
}
function translate(bank){
  for(const [id,parts] of Object.entries(copy.voice)){
    const clip=bank[id];
    assert(clip&&Array.isArray(clip.cues),'Missing voice '+id);
    if(clip.dubbed){
      assert.deepEqual(clip.cues.map(pair=>pair[1]),parts,lang+' recorded captions '+id);
      continue;
    }
    const separate=candyTimes[id];
    assert.equal(clip.cues.length,separate?1:parts.length,lang+' cues '+id);
    if(separate)assert(separate.at(-1)<clip.duration,'Sticker caption outside audio '+id);
    // Keep even the original Chinese punctuation of the single-line record.
    if(lang==='zh-CN')continue;
    clip.text=parts.join(joiner);
    clip.cues.forEach((pair,i)=>{pair[1]=separate?clip.text:parts[i]});
  }
  return bank;
}
function script(){
  const json=v=>JSON.stringify(v).replaceAll('<','\\u003c');
  return 'window.week2EpisodeCopy='+json(copy.episodes)+';\n'+
    'window.week2CandyCaptions='+json(candy())+';\n'+
    'for(const id of Object.keys(window.week2CandyCaptions))if(window.voiceBank[id].dubbed)window.week2CandyCaptions[id]=window.voiceBank[id].cues;\n'+
    fs.readFileSync(path.join(__dirname,'qa/week-stage/episodes.js'),'utf8');
}
module.exports={translate,script,candy};
