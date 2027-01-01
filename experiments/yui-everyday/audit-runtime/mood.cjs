'use strict';
// Follow the real emotion service hand-off before or during synthetic speech.
const {open,opts}=require('../runtime-proof/proof.cjs');
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
async function run(){
 const browser=await chromium.launch(opts);
 try {
  const p=await open(browser,{seed:42,resolution:.6});
  const mappings=await p.page.evaluate(()=>{
   const {manager:m,model}=proof;
   const im=model.internalModel;
   m.emotionMapping=im.settings.json.EmotionMapping;
   window.started=[];
   im.motionManager.on('motionStart',group=>started.push(group));
   return Object.entries(m.getEmotionMapping()?.motions||{}).map(([n,x])=>[n,x.length]);
  });
  console.log('maps',mappings);
  let t=0;
  async function frames(n){
   let peak=1,side=0,last;
   for(let i=0;i<n;i++){last=await p.tick(t+=.075,.24);peak=Math.max(peak,last.view.scale);side=Math.max(side,Math.abs(last.view.dx));assert.deepEqual(last.saved,p.initial.original)}
   return {zoom:+(peak-1).toFixed(3),side:Math.round(side),endZoom:+(last.view.scale-1).toFixed(3),endSide:Math.round(last.view.dx)};
  }
  const mood=(id,label)=>p.page.evaluate(([turnId,emotion])=>{
    proof.manager.setEmotion(emotion);
    proof.emit('emotion-ready',{turnId,emotion,source:'emotion_analysis'});
  },[id,label]);
  const mismatches=[];
  async function one(id,delay,label,chance,words='我往左挪一点。',gap=26){
   await p.page.evaluate(chance=>{window.started=[];Math.random=()=>chance;},chance);
   await p.emit('turn-start',{turnId:id});
   await p.emit('text-delta',{turnId:id,origin:'chat',text:words,ttsEnabled:true,isNewMessage:true,uiEnabled:true});
   await p.emit('turn-end',{turnId:id});
   if(delay===0)await mood(id,label);
   await p.emit('speech-start',{turnId:id});
   const before=await frames(Math.max(1,delay));
   if(delay>0)await mood(id,label);
   const after=await frames(36);
   const motions=await p.page.evaluate(()=>window.started);
   const correct=id.startsWith('ordinary')?motions.includes(label)&&after.side===0:
     id.startsWith('close')?after.zoom>.05:
     after.endSide < -100 && (delay<=0 || before.endSide < -100);
   if(!correct)mismatches.push(id);
   console.log(id,correct?'PASS':'CHECK',before.endSide,after,motions);
   await p.emit('speech-cancel',{turnId:id});
   await frames(52);await p.tick(t+=gap,0);
  }
  await one('control',-1,'neutral',.35);
  await one('neutral-early',0,'neutral',.35);
  await one('neutral-late',13,'neutral',.35);
  await one('neutral-skip',0,'neutral',.85);
  await one('happy-early',0,'happy',.35);
  await one('happy-late',13,'happy',.35);
  await one('close-early',0,'neutral',.35,'我在听。');
  await one('close-late',13,'happy',.35,'（凑近你）这是秘密。');
  await one('ordinary-happy',0,'happy',.35,'今天挺顺利的。');
  await one('ordinary-neutral',13,'neutral',.35,'喝一口温水。');
  await one('close-before-cooldown',0,'neutral',.35,'我在听。',5);
  await one('ordinary-during-cooldown',0,'happy',.35,'我在听。');
  console.log('Mismatches',mismatches);
  if(process.argv.includes('--strict'))assert.deepEqual(mismatches,[]);
  assert.equal(p.requests.length,0);assert.equal(p.errors.length,0);await p.close();
 }finally{await browser.close()}
}
run().catch(e=>{console.error(e.name,e.stack?.split('\n').slice(1,4));process.exitCode=1});
