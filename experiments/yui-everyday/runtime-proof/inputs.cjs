'use strict';
// YUI_ORIGINAL_WEEK points to the earlier encore/play.html; #905 has no
// equivalent in the current voice pack. YUI_ORIGINAL_DEMO (closer/demo.html)
// is optional, as the same recordings are in the zh-CN release voice pack.
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const {createHash}=require('node:crypto');
const project=path.resolve(__dirname,'../../..');
const modelRoot=path.resolve(process.env.NEKO_YUI_DIR||path.join(project,'static/yui-lolita'));
const {release}=require('../paths.cjs');

function required(file,message) {
  if(!file||!fs.statSync(file,{throwIfNoEntry:false})?.isFile())throw Error(message);
  return fs.readFileSync(file,'utf8');
}
function original(file,name) {
  const html=required(file,name==='YUI_ORIGINAL_WEEK'
    ? 'Set YUI_ORIGINAL_WEEK to the original encore/play.html with recording #905. The current #8 is a different line.'
    : 'Set YUI_ORIGINAL_DEMO to the original closer/demo.html or unset it to use the release voice pack.');
  const marker='window.voiceBank=',from=html.indexOf(marker),end=html.indexOf('</script>',from);
  assert(from>=0&&end>from,'Missing window.voiceBank in '+name);
  return JSON.parse(html.slice(from+marker.length,end).trim().replace(/;$/,''));
}
function releaseBank() {
  const text=required(path.join(release,'voices/zh-CN.js'),
    'Set YUI_AUDITIONS to a directory containing release/voices/zh-CN.js or supply YUI_ORIGINAL_DEMO.');
  const marker='window.YuiTakes["zh-CN"]=',start=text.indexOf(marker);
  assert(start>=0,'Invalid zh-CN voice pack');
  const {bank}=JSON.parse(text.slice(start+marker.length).trim().replace(/;$/,''));
  return {1303:bank[4],1204:bank[5]};
}
function loadBanks() {
  const encore=original(process.env.YUI_ORIGINAL_WEEK,'YUI_ORIGINAL_WEEK');
  const closer=process.env.YUI_ORIGINAL_DEMO?original(process.env.YUI_ORIGINAL_DEMO,'YUI_ORIGINAL_DEMO'):releaseBank();
  for(const [clip,id,text,duration] of [
    [encore[905],905,'我往边上挪挪。',1.28],
    [closer[1303],1303,'我听着呢。',1.115],
    [closer[1204],1204,'我在看你呀。',1.415]
  ]){
    assert(clip?.text===text && clip.duration===duration,'Wrong recording #'+id+'; expected '+text);
    assert(clip.src?.startsWith('data:audio/mpeg;base64,') && clip.src.length>512,'Missing MP3 #'+id);
    const {fps,frames}=clip;
    assert(fps===60 && frames.length===Math.ceil(fps*duration)
      && frames.every(f=>Number.isFinite(Array.isArray(f)?f[0]:f)),'Invalid mouth track #'+id);
  }
  const audio=Buffer.from(encore[905].src.split(',')[1],'base64');
  assert.equal(createHash('sha256').update(audio).digest('hex'),
    '229b54033cc55570e870461521653ca0157fb902fea697083d11c22b35e63177',
    'Recording #905 differs from the original. Check YUI_ORIGINAL_WEEK.');
  return {closer,encore};
}
module.exports={project,modelRoot,release,loadBanks};
