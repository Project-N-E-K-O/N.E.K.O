'use strict';

// node build.cjs [zh-CN ...]. Only hand-picked, time-aligned clips are packaged.
const path=require('node:path');
const fs=require('node:fs');
const assert=require('node:assert/strict');
const {cached,root,readJSON}=require('./encode.cjs');
const languages=['zh-CN','zh-TW','ja','ko','en','es','pt','ru'];
const destination=path.join(root,'release','voices');
const previous=process.env.YUI_ORIGINAL_DEMO || path.join(root,'original','closer','demo.html');
const carry={3:1301,4:1303,5:1204};
const moods={
  1:'happy',2:'surprised',3:'shy',4:'shy',5:'shy',6:'happy',7:'surprised',8:'neutral',
  9:'shy',10:'surprised',11:'happy',12:'surprised',13:'shy',14:'happy',15:'shy',
  1501:'happy',1502:'happy',1503:'surprised',1504:'happy',1505:'happy',1506:'shy',
  1507:'shy',1508:'surprised',1509:'happy',1510:'shy',1511:'shy',1512:'happy',
  1601:'happy',1602:'shy',1603:'surprised',1604:'happy',1605:'happy',1606:'shy'
};
const ids=Object.keys(moods);
const locale=lang=>readJSON(path.resolve(__dirname,'../locales',lang+'.json'));
const picks=lang=>readJSON(path.join(root,'picks',lang+'.json'));
function oldBank() {
  // Read just the serialized bank. Do not run the old application.
  if(!fs.existsSync(previous))throw Error('Set YUI_ORIGINAL_DEMO to the previously approved closer/demo.html');
  const html=fs.readFileSync(previous,'utf8');
  const tag='window.voiceBank=',at=html.indexOf(tag),end=html.indexOf('</script>',at);
  assert(at>=0 && end>at,'Missing reference recordings');
  const all=JSON.parse(html.slice(at+tag.length,end).trim().replace(/;$/,''));
  return Object.fromEntries(Object.entries(carry).map(([id,old])=>[id,all[old]]));
}
function combine(lang,parts) {
  return parts.join(['zh-CN','zh-TW','ja'].includes(lang)?'':' ');
}
function letters(s) {
  return s.normalize('NFKC').toLowerCase().replace(/[^\p{Letter}\p{Number}]/gu,'');
}
function readings(lang,id,part) {
  // Reading overrides can include combining stress marks. Align by pronounced letters.
  return letters(part);
}
function align(meta,parts,lang,id,lead) {
  const tag=lang+'/'+id;
  const {words,wordStartTimeSeconds:starts,wordEndTimeSeconds:ends}=meta.spans||{};
  assert(words?.length && starts?.length===words.length && ends?.length===words.length,tag+' invalid word timings');
  // Punctuation, tags, and whitespace have durations in this API too.
  // Anchor each subtitle to the first pronounced token of its own phrase.
  const marks=new Map();
  let syllables='';
  words.forEach((word,j)=>{
    const token=letters(word.replace(/\[[^\]]*\]/g,''));
    if(!token) return;
    assert(Number.isFinite(starts[j]) && ends[j]>=starts[j],tag+' corrupt timestamp');
    marks.set(syllables.length,starts[j]);
    syllables+=token;
  });
  const mapping=path.join(__dirname,'../cast',lang+'-reading.json');
  const alt=fs.existsSync(mapping)?readJSON(mapping)[id]:null;
  const spoken=alt?alt.split('|'):parts;
  assert.equal(spoken.length,parts.length,tag+' pronunciation and subtitle segmentation');
  const expected=spoken.map(p=>readings(lang,id,p));
  assert(expected.every(Boolean) && syllables===expected.join('') && syllables===letters(meta.text),
    tag+' spoken text differs from transcript');
  let offset=0;
  return parts.map((part,j)=>{
    const start=marks.get(offset);
    assert(Number.isFinite(start),tag+' missing word boundary for phrase '+(j+1));
    offset+=expected[j].length;
    return [j?+(start-lead).toFixed(5):0,part];
  });
}
function validate(clip,tag) {
  assert(clip.fps===60 && clip.duration>0 && Math.abs(clip.frames.length-clip.duration*60)<1.001 &&
    /^data:audio\/mpeg;base64,/.test(clip.src),tag+' missing sound or frames');
  let last=-1;
  for(const [t,s] of clip.cues) {
    assert(Number.isFinite(t)&&t>last&&t<clip.duration&&s.trim(),tag+' invalid subtitle boundary');
    last=t;
  }
}
function build(lang) {
  assert(languages.includes(lang),'Unsupported language');
  const {name,ui,voice}=locale(lang), choices=picks(lang);
  assert.deepEqual(Object.keys(voice),ids,lang+' incomplete lines');
  assert.deepEqual(Object.keys(choices),ids,lang+' incomplete picks');
  const old=lang==='zh-CN'?oldBank():{};
  const bank={};
  let aligned=0,segments=0;
  for(const id of ids) {
    const tag=lang+'/'+id;
    const parts=voice[id].split('|').map(s=>s.trim());
    let text=combine(lang,parts),mood=moods[id],audio,cues;
    if(old[id]){
      audio=old[id];
      assert.equal(text,audio.text,tag+' changed original subtitle');
      text=audio.text;mood=audio.mood;
      // The earlier bank has no word timing. In its original 60 Hz envelope
      // frame 43 begins the second phrase, immediately after the breath.
      if(id==='3') {
        assert(parts.length===2 && audio.frames[42][0]<.008 && audio.frames[43][0]>.03,tag+' original onset changed');
        cues=[[0,parts[0]],[43/audio.fps,parts[1]]];
      } else {
        assert(parts.length===1,tag+' unexpected additional phrase');
        cues=[[0,text]];
      }
    } else {
      const pick=choices[id];
      assert(Number.isInteger(pick)&&pick>=0,tag+' invalid take');
      const stem=path.join(root,'takes',lang,id+'-'+pick);
      const meta=readJSON(stem+'.json');
      const {clip,measure}=cached(stem+'.wav',id);
      audio=clip;
      cues=align(meta,parts,lang,id,measure.lead);
      aligned+=cues.length-1;
    }
    const {src,duration,frames,fps}=audio;
    const line=bank[id]={text,src,duration,frames,fps,cues,mood};
    validate(line,tag);segments+=cues.length;
  }
  assert(aligned>0,lang+' no timed secondary cues');
  const data={name,ui,bank};
  const script='window.YuiTakes=window.YuiTakes||{};\nwindow.YuiTakes['+JSON.stringify(lang)+']='+
    JSON.stringify(data).replaceAll('<','\\u003c').replaceAll('\u2028','\\u2028').replaceAll('\u2029','\\u2029')+';\n';
  fs.mkdirSync(destination,{recursive:true});
  const file=path.join(destination,lang+'.js');
  const temp=file+'.'+process.pid+'.tmp';
  try { fs.writeFileSync(temp,script);fs.renameSync(temp,file); }
  finally {fs.rmSync(temp,{force:true});}
  console.log(lang,ids.length+' lines',segments+' phrases',aligned+' span boundaries',Object.keys(old).length+' originals');
}
module.exports={languages,ids,destination,locale,picks,oldBank,combine,align,validate,build};
if(require.main===module){
  const which=process.argv.slice(2);
  for(const lang of which.length?which:languages){
    try { build(lang); }
    catch(err){console.error(lang,err.message);process.exitCode=1;}
  }
}
