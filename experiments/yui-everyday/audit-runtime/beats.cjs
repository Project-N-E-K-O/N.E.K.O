'use strict';
const {audit}=require('./check.cjs');
const {release}=require('../paths.cjs');
const fs=require('node:fs'),path=require('node:path');
const {spawnSync}=require('node:child_process');
const assert=require('node:assert/strict');
async function main(){
 const report=[];
 for(const lang of ['zh-CN','zh-TW','en','ja','ko','ru','es','pt']){
  const js=fs.readFileSync(path.join(release,'voices',lang+'.js'),'utf8');
  const clip=JSON.parse(js.slice(js.indexOf('={',js.indexOf('\n'))+1,js.lastIndexOf('}')+1)).bank[3];
  const decoded=spawnSync('ffmpeg',['-v','error','-threads','1','-i','pipe:0','-f','f32le','-ac','1','-ar','48000','pipe:1'],{
   input:Buffer.from(clip.src.split(',')[1],'base64'),maxBuffer:5242880,windowsHide:true});
  assert.equal(decoded.status,0);
  const pcm=new Float32Array(decoded.stdout.buffer,decoded.stdout.byteOffset,decoded.stdout.length/4);
  const entry=await audit(lang,async p=>{
   let at=0;
   p.ctx.appState.globalAnalyser.getFloatTimeDomainData=buf=>{
    buf.fill(0);buf.set(pcm.subarray(Math.max(at-buf.length,0),at),Math.max(buf.length-at,0));
   };
   const face=p.B.face,orig=face.onAudio;
   let frame;
   face.onAudio=function(v){frame=v;return orig.call(this,v)};
   p.evt('TurnStart');p.text(clip.text);p.evt('TurnEnd');p.evt('SpeechStart');
   const r={lang,seconds:clip.duration,cue2:+clip.cues[1][0].toFixed(2),lastPitch:0},seen=new Set();
   for(let i=1;i<=Math.ceil(clip.duration*30)+25;i++){
    const t=+(i/30).toFixed(2);
    if(i===Math.ceil(clip.duration*30)+1)p.evt('SpeechEnd');
    at=i*1600;
    await p.frames(1);
    if(i<=Math.ceil(clip.duration*30)&&frame.voiced&&frame.f0>0)r.lastPitch=t;
    if(face.plan&&face.state==='speaking'){
      if(!seen.has(face.plan)){seen.add(face.plan);r['p'+seen.size]=t;r['est'+seen.size]=+face.plan.s.est.toFixed(2)}
      if(seen.size===1&&frame.voiced&&frame.f0>0)r.pitched1=(r.pitched1||0)+1;
      if(seen.size===2&&frame.voiced&&frame.f0>0)r.pitched2=(r.pitched2||0)+1;
    }
    if(p.out().frames&&!r.visible)r.visible=t;
   }
   return r;
  },false);
  report.push(entry);console.log(JSON.stringify(entry));
 }
 fs.writeFileSync(path.join(__dirname,'beats.json'),JSON.stringify(report,null,2));
}
main().catch(e=>{console.error(e.name,e.message?.slice(0,120));process.exitCode=1});
