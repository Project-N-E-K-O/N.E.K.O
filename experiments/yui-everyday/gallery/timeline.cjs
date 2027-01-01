'use strict';
const fs=require('node:fs'),path=require('node:path');
const {home,release}=require('../paths.cjs');
const {films}=require('./program.cjs');
const rainTiming=require('../theater/rain-timing.js');
const readJSON=file=>JSON.parse(fs.readFileSync(file,'utf8'));
const ms=t=>Math.round(t*1000);

// Render cues are measured on a different clock for each recorded language.
// Retain only numeric markers. No recording paths or voice assets go into HTML.
function timeline(key,bank,expected,voice,expired,lang){
  const dir=path.join(home,'renders',key);
  const events=path.join(dir,'events.json'),states=path.join(dir,'states.json');
  if(!fs.existsSync(events)||!fs.existsSync(states))return null;
  const frames=readJSON(states),log=readJSON(events),calls=log.filter(e=>e[1]==='say');
  // A previous export may share the filename and line numbers but belong
  // to an earlier story. Do not attach its recording to the current script.
  const normalize=s=>String(s).replace(/[\s|]/gu,'').normalize();
  if(calls.map(e=>e[2]).join()!==expected.join()||expected.some(id=>normalize(voice[id])!==normalize(bank[id]?.text))){
    expired.push(key);return null;
  }
  if(!frames.length||!frames.at(-1).frame)return null;
  // Older recordings may use the same IDs. Keep the picker tied to its
  // explicit click, including when viewers change languages mid-scene.
  const marks={};
  if(expected.includes(1512)){
    const opens=log.filter(e=>e[1]==='guide'&&e[2]==='open');
    const clicks=frames.filter(f=>f.click&&f.name==='invitation'&&f.want==='guide');
    const start=id=>calls.find(e=>e[2]===id)[0];
    const end=id=>start(id)+bank[id].duration;
    // This is the interval between files. The two clips contain the rest
    // of the roughly 2.3 s pause between audible syllables.
    const gap=ms(start(1511)-end(1510)),open=opens[0]?.[0];
    const invite=frames.find(f=>f.name==='invitation')?.t;
    if(opens.length!==1||clicks.length!==1||open!==clicks[0].clickAt||
      !(Math.abs(gap-ms(rainTiming(lang).gap))<=35&&end(1511)<=invite&&invite<=open&&open<start(1512))||
      log.some(e=>e[1]==='lean')){
      expired.push(key);return null;
    }
    marks['guide-open']=ms(open);
  }
  // The seat scene kept the same line IDs when its dialogue changed.
  // stage.js releases the speaker 150 ms after the clip, quantized to a
  // recording frame. Check that the actual spoken interval still matches.
  const lastSpoken=new Map();
  for(const {voice:id,t} of frames)if(id)lastSpoken.set(id,t);
  const framePeriod=frames.at(-1).t/frames.at(-1).frame;
  if(calls.some(([start,,id])=>{
    const observed=lastSpoken.get(id);
    return observed!==undefined&&Math.abs(observed-start-bank[id].duration-.15)>framePeriod+.003;
  })){
    expired.push(key);return null;
  }
  const last=frames.at(-1),duration=ms(last.t+last.t/last.frame);
  for(const [n,row] of frames.entries()){
    if(n>0&&row.name!==frames[n-1].name)marks[row.name]=ms(row.t);
  }
  for(const [start,,id] of calls){
    const line=bank[id];
    if(!line||!Number.isFinite(line.duration))throw new Error('Missing voice duration '+key+' '+id);
    marks['say-'+id]=ms(start);
    for(const [n,[offset]] of (line.cues||[]).entries()){
      if(n&&offset>0&&offset<line.duration)marks['cue-'+id+'-'+n]=ms(start+offset);
    }
    marks['end-'+id]=ms(start+line.duration);
  }
  if(!Number.isFinite(duration)||!Object.keys(marks).some(k=>k.startsWith('say-')))return null;
  return {duration,marks};
}
function schedules(expired=[]){
  const result={};
  for(const lang of ['zh-CN','zh-TW','ja','ko','ru','en','es','pt']){
    const file=path.join(release,'voices',lang+'.js');
    if(!fs.existsSync(file))continue;
    const js=fs.readFileSync(file,'utf8');
    const raw=js.slice(js.indexOf(']=')+2).trim().replace(/;$/,'');
    const {bank}=JSON.parse(raw);
    const {voice}=readJSON(path.join(__dirname,'../locales',lang+'.json'));
    for(const [scene,ids] of Object.entries(films)){
      const key=lang+'-'+scene;
      const item=timeline(key,bank,ids,voice,expired,lang);
      if(item)result[key]=item;
    }
  }
  return result;
}
module.exports={schedules};
