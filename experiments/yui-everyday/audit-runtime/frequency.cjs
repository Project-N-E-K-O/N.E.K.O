'use strict';
// No network or microphone. The local generated bank is decoded by Chromium.
// Each step uses the preceding 2048 PCM samples at 48 kHz, as in app audio playback.
// Actor loading, face timeline, analyser feature extraction and WebGL draw use the app.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {open,opts}=require('../runtime-proof/proof.cjs');
const {chromium}=require('playwright');
const langs=['zh-CN','zh-TW','en','ja','ko','ru','es','pt'];
// Non-spoken stage directions attached to the unmodified fifth recording.
const stageDirections=['（凑近你）','（湊近你）','(I lean closer) ','（そっと近づく）',
 '(귓가에 다가간다) ','(Наклоняюсь ближе) ','(Me acerco a ti) ','(Me aproximo de você) '];
const {release}=require('../paths.cjs');
const dir=path.join(release,'voices');
function getBank(lang){
 const js=fs.readFileSync(path.join(dir,lang+'.js'),'utf8');
 const x=JSON.parse(js.slice(js.indexOf('={',js.indexOf('\n'))+1,js.lastIndexOf('}')+1));
 return x.bank;
}
function initialize(){
 const ctx=new OfflineAudioContext(1,48000,48000);
 let pcm=null,at=0,t=proof.time,probe=null;
 const face=NekoFaceBridge.face,m=proof.manager,model=proof.model;
 m.emotionMapping=model.internalModel.settings.json.EmotionMapping;
 const channel=new MessageChannel(),yieldControl=()=>new Promise(r=>{channel.port1.onmessage=r;channel.port2.postMessage(0)});
 const orig=NekoPresence.apply;
 NekoPresence.apply=function(f,c){const changed=orig.call(this,f,c);if(probe){probe.cue=c.variant;probe.faceWrites+=+changed}return changed};
 model.internalModel.motionManager.on('motionStart',group=>{if(probe&&group!=='Idle')probe.motion=true});
 const onAudio=face.onAudio;
 face.onAudio=function(frame){
  if(probe){probe.pitchFrames+=+(frame.voiced&&frame.f0>0);probe.voiceFrames+=+frame.voiced;probe.maxEnv=Math.max(probe.maxEnv,frame.env);}
  return onAudio.call(this,frame);
 };
 appState.globalAnalyser={fftSize:2048,context:{sampleRate:48000},getFloatTimeDomainData(out){
  out.fill(0);
  if(!pcm)return;
  const first=Math.max(0,at-out.length),last=Math.min(pcm.length,at),offset=Math.max(0,out.length-at);
  if(last>first)out.set(pcm.subarray(first,last),offset);
 }};
 const samples=new Map();
 window.decodeBank=async bank=>{
   samples.clear();
   for(const [id,v] of Object.entries(bank)){
     const raw=Uint8Array.from(atob(v.src.split(',')[1]),s=>s.charCodeAt(0));
     const wav=await ctx.decodeAudioData(raw.buffer);
     samples.set(id,new Float32Array(wav.getChannelData(0)));
   }
 };
 window.runClip=async item=>{
   const {uid,id,words,mode,group,mood,hold=45,hz=30,origin='chat',uiEnabled=true,ttsEnabled=true,mute=false,cut=0,late=0}=item;
   const track=samples.get(String(id));if(!track)throw Error('missing bank item');
   const source=track.subarray(Math.floor((item.from||0)*48000),item.to?Math.floor(item.to*48000):track.length);
   pcm=mute?null:source;
   const n=Math.ceil(source.length/48000*hz),secs=n/hz;
   const call=(kind,extra={})=>proof.emit(kind,{turnId:uid,...extra});
   window.nekoTheaterRuntime={blocksOrdinaryChat:()=>!!item.stage};
   t+=hold;proof.tick(t,0);await yieldControl();
   const base=proof.state();
   const r=probe={uid,id,group,mood,mode,secs:+secs.toFixed(2),cue:'',zoom:0,shift:0,first:null,
     faceWrites:0,voiceFrames:0,pitchFrames:0,maxEnv:0,motion:false,plans:0,pauses:0,joy:0,shy:0,curious:0,
     laughs:0,hesitations:0,voicedFinal:0,breaths:0,afterStop:0,original:true,active:false};
   const plans=new Set();
   call('turn-start');
   const chars=Array.from(words),step=Math.ceil(chars.length/3);
   for(let i=0;i<chars.length;i+=step)call('text-delta',{text:chars.slice(i,i+step).join(''),origin,uiEnabled,ttsEnabled,isNewMessage:i===0});
   call('turn-end');
   const mark=()=>{if(mood){m.setEmotion(mood);call('emotion-ready',{emotion:mood,source:'emotion_analysis'})}};
   if(!late)mark();await Promise.resolve();await Promise.resolve();
   call('speech-start');
   let stopped=false,paused=false;
   const post=Math.ceil(Math.min(.75,Math.max(0,hold-.08))*hz);
   for(let i=1;i<=n+post;i++){
    if(late&&i===Math.ceil(late*hz))mark();
    if(cut&&i===Math.ceil(cut*hz)){call('speech-cancel');stopped=true}
    if(i===n+1&&!stopped)call('speech-end');
    at=Math.floor(i/hz*48000);
    const s=proof.tick(t+=1/hz,i<=n&&!stopped?.25:0);
    const z=s.view.scale-1,x=s.view.dx;
    if(z>.002||Math.abs(x)>1){
      if(stopped)r.afterStop++;
      if(r.first===null)r.first=+(i/hz).toFixed(2);
      r.active=true;r.lastVisible=+(i/hz).toFixed(2);
    }
    r.zoom=Math.max(r.zoom,z);if(Math.abs(x)>Math.abs(r.shift))r.shift=x;
    if(s.saved.some((q,j)=>q!==base.saved[j]))r.original=false;
    if(face.plan&&face.state==='speaking'){
      const plan=face.plan;
      if(!plans.has(plan)){
       plans.add(plan);r.plans++;
       r.laughs+=+plan.ev.some(e=>e.kind==='laugh');
       r.hesitations+=+plan.ev.some(e=>e.kind==='hesitate');
      }
      for(const key of ['joy','shy','curious'])r[key]=Math.max(r[key],plan.dims[key]||0);
      if(face.audio.paused&&!paused)r.pauses++;
      paused=!!face.audio.paused;
      if(paused&&face.audio.nEnv>=12)r.breaths++;
    }
    if(!(i%20))await yieldControl();
   }
   if(post===0&&!stopped)call('speech-end');
   for(const key of ['joy','shy','curious','maxEnv','zoom','shift'])r[key]=+r[key].toFixed(3);
   r.kind=!r.active?'none':r.cue||((r.zoom>.001)?'giggle':'aside');
   probe=null;return r;
 };
}
async function main(){
 const jobs=process.argv.slice(2);if(!jobs.length)jobs.push('native');
 const browser=await chromium.launch(opts);
 try{
  const host=await open(browser,{seed:487,resolution:.28});
  const page=host.page;
  await page.evaluate(initialize);
  for(const job of jobs){
   assert(['native','mapped','lagged','parts','labBare','labLoop','labMixed','labEmotion','abc','abcLagged','abcStage','labBoundary'].includes(job));
   const custom=job.startsWith('lab');
   const tag=process.env.AUDIT_LABEL||'latest';
   assert(['current','latest','followup'].includes(tag));
   const save=path.join(__dirname,tag+'-'+job+'.json'),data=[];
   for(const lang of custom?['zh-CN']:langs){
    const bank=getBank(lang);
    await page.evaluate(b=>decodeBank(b),job==='parts'?{3:bank[3]}:job.startsWith('abc')?{3:bank[3],4:bank[4],5:bank[5]}:bank);
    const clip=bank[3];
    const schedule=job==='abcStage'?[null,'sad','angry'].map(mood=>({id:5,key:'stage-'+(mood||'base'),
      words:stageDirections[langs.indexOf(lang)]+bank[5].text,group:lang,mood,late:.45})):
     job.startsWith('abc')?[3,4,5].map(id=>({id,words:bank[id].text,group:lang,mood:job==='abc'?null:'neutral',late:.45})):job==='parts'?[
      {id:3,key:'whole',words:clip.text,group:lang},
      {id:3,key:'first-cue',words:clip.cues[0][1],group:lang,to:clip.cues[1][0]},
      {id:3,key:'second-cue',words:clip.cues[1][1],group:lang,from:clip.cues[1][0]}
    ]:custom?require('./cases.cjs').cases(job,bank):Object.entries(bank).map(([id,v])=>({
      id,words:v.text,group:lang,mood:job==='native'?null:v.mood==='shy'?'neutral':v.mood,
      late:job==='lagged'?.45:0,hold:45
    }));
    for(let i=0;i<schedule.length;i++){
     const {key,...entry}=schedule[i],uid=job+'-'+lang+'-'+i;
     const result=await page.evaluate(item=>runClip(item),{...entry,mode:job,uid});
     assert(result.original);data.push({...result,key:key||entry.id});
    }
    const list=data.slice(-schedule.length);
    console.log(job,lang,list.length,list.filter(r=>r.active).map(x=>x.key+'='+x.kind).join(','),'voice',list.filter(r=>r.pitchFrames).length,'body',list.filter(r=>r.motion).length);
    fs.writeFileSync(save,JSON.stringify(data,null,1));
   }
   assert.equal(host.requests.length,0);assert.equal(host.errors.length,0);
  }
  await host.close();
 }finally{await browser.close()}
}
main().catch(e=>{console.error(e.name,e.message?.slice(0,160),e.stack?.split('\n').slice(1,4));process.exitCode=1});
