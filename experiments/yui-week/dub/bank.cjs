'use strict';
// Both weeks share their exact filmed performances with Chinese playback.
// A dubbed line replaces *all* derived timing, including lip motion and pauses.
const fs=require('node:fs');
const path=require('node:path');
const {strict:assert}=require('node:assert');
const {home,release}=require('../../yui-everyday/paths.cjs');
const {loadCandy}=require('./candy.cjs');
const {align,combine,validate}=require('../../yui-everyday/audio/build.cjs');
const {cached,readJSON}=require('../../yui-everyday/audio/encode.cjs');
const daily={1:{1204:5,1301:3,1303:4},2:{1302:15,1304:13,1305:14}};
function rehearsed(lang){
  const code=fs.readFileSync(path.join(release,'voices',lang+'.js'),'utf8');
  // Read the literal, never evaluate a generated voice library.
  const marker=']={',index=code.indexOf(marker);
  assert(index>0);
  return JSON.parse(code.slice(index+2).trim().replace(/;$/,'')).bank;
}
function readings(lang,id,parts,bonus){
  const name=lang+(bonus?'-bonus':'')+'-reading.json';
  const file=path.join(__dirname,name);
  // A recorded alternative can spell a sustained vowel phonetically.
  const override=fs.existsSync(file)?readJSON(file)[id]:null;
  return override?override.split('|'):parts;
}
function sources(lang,week) {
  const main=path.join(home,'dub');
  const extra=path.resolve(process.env.YUI_BONUS_DIR || path.join(home,'bonus'));
  const list=week===1?'week1-text':'week2-copy';
  const transcript=readJSON(path.resolve(__dirname,'..',list,lang+'.json')).voice;
  const picks=new Map();
  function get(id){
    const bonus=week===1&&+id>=800&&+id<1000;
    const base=bonus?extra:main;
    if(!picks.has(base)){
      const filename=path.join(base,'picks',lang+'.json');
      picks.set(base,fs.existsSync(filename)?readJSON(filename):{});
    }
    const take=picks.get(base)[id];
    if(take===undefined)return null;
    assert(Number.isInteger(take)&&take>=0,lang+' invalid take '+id);
    const stem=path.join(base,'takes',lang,id+'-'+take);
    const parts=week===1?[transcript[id]]:transcript[id];
    const meta=readJSON(stem+'.json');
    const directed=readings(lang,id,parts,bonus);
    const {clip,measure}=cached(stem+'.wav');
    // A phonetic retake must project onto the original number of cues.
    assert.equal(directed.length,parts.length);
    const cues=align(meta,directed,lang,id,measure.lead).map(([at],i)=>[at,parts[i]]);
    return {...clip,cues,text:combine(lang,parts)};
  }
  return {transcript,get};
}
// The original demo predates the lollipop line, even in Chinese.
function original(lang,week,bank){
  assert([1,2].includes(week));
  if(week===1)bank[103]=loadCandy(lang);
  return bank;
}
function build(lang,week,bank,partial=false){
  original(lang,week,bank);
  if(lang==='zh-CN')return bank;
  const {transcript,get}=sources(lang,week);
  const held=rehearsed(lang);
  let n=0;
  for(const [id,source] of Object.entries(bank)){
    if(!source)continue;
    // Skip the old picks for 103. They belong to the previous script.
    if(week===1&&id==='103'){source.dubbed=true;n++;continue;}
    const rerun=daily[week][id];
    const line=rerun?held[rerun]:get(id);
    if(!line&&partial)continue;
    assert(line,lang+' lacks reviewed voice '+id);
    if(rerun){
      const text=week===1?transcript[id]:combine(lang,transcript[id]);
      const normalized=value=>value.replace(/[’]/g,"'").replace(/\s+/g,'');
      assert.equal(normalized(line.text),normalized(text),lang+' reused line '+id);
    }
    const item={...line,mood:source.mood,dubbed:true};
    validate(item,lang+' '+id);
    assert(item.duration>.15&&item.cues.at(-1)[0]<item.duration-.04);
    bank[id]=item;n++;
  }
  if(!partial)assert.equal(n,week===1?87:36);
  console.log(lang,'week',week,'reviewed',n);
  return bank;
}
module.exports={build,original};
if(require.main===module){
  const {voiceBank,languages}=require('../build-core.cjs');
  const langs=process.argv.slice(2);
  const base=[null,voiceBank(1,false),voiceBank(2,false)];
  for(const lang of (langs.length?langs:languages.slice(1))){
    assert(languages.includes(lang));
    for(const w of [1,2])build(lang,w,structuredClone(base[w]),true);
  }
}
