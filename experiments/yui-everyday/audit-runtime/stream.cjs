'use strict';
// Synthetic stream and recovery regression. No chat text, user media or app data is printed.
const {audit}=require('./check.cjs');
const assert=require('node:assert/strict');
const failures=[];
let count=0;
async function probe(label,fn,accept) {
 count++;
 try{
  const data=await audit(label,fn,false);
  const ok=accept(data);
  console.log(label,ok?'PASS':'CHECK',JSON.stringify(data));
  if(!ok)failures.push(label);
 }catch(error){console.log(label,'EXCEPTION',error.name);failures.push(label)}
}
async function trialStream(label,parts,kind,frames=72){
 await probe(label,async p=>{
  p.evt('TurnStart');
  for(const x of parts)p.text(x);
  p.evt('TurnEnd');
  const queue=p.B.queues.get('a')||[];
  const clauses=queue.length;
  const lengths=queue.map(s=>s.length);
  p.evt('SpeechStart');
  await p.frames(frames);
  const o=p.out();
  return {zoom:o.zoom,offset:o.offset,starts:o.starts.length,clauses,lengths};
 },r=>kind==='aside'?r.zoom===0&&Math.abs(r.offset)>50&&r.starts===1:kind==='close'?r.zoom>.06&&r.starts===1:r.zoom===0&&r.offset===0);
}
async function recovery(label,mode,trigger,when,nFrames=2){
 await probe(label,async p=>{
  let fault=false,exceptions=0;
  const original=p.ctx.NekoSettingsStore;
  if(mode==='store')p.ctx.NekoSettingsStore={get(key){
   if(fault&&key==='live2dPresenceEnabled')throw new Error('fault');
   return original.get(key)
  }};
  if(mode==='theater-throw')p.ctx.nekoTheaterRuntime={blocksOrdinaryChat(){if(fault)throw new Error('fault');return false}};
  if(mode==='overlay-throw')p.ctx.AvatarPopupUI={hasVisibleOverlay(){if(fault)throw new Error('fault');return false}};
  const activate=v=>{
   fault=v;
   if(mode==='disabled'){
    p.enable(!v);
    p.ctx.dispatchEvent({type:'neko:settings-changed',detail:{key:'live2dPresenceEnabled',value:!v}});
   }
   if(mode==='theater')p.theater(v);
   if(mode==='hidden'){p.ctx.document.hidden=v;p.ctx.document.dispatchEvent({type:'visibilitychange'})}
   if(mode==='menu')p.menu(v);
   if(mode==='face-flag')p.ctx.NEKO_FACE_DISABLED=v;
   if(mode==='hidden-model')p.m._isModelReadyForInteraction=!v;
  };
  p.evt('TurnStart');
  if(when==='delta')activate(true);
  try{p.text('我在听。')}catch(e){exceptions++}
  p.evt('TurnEnd');
  const queued=p.B.queues.get('a')?.length===1;
  if(when==='active'){p.evt('SpeechStart');await p.frames(24)}
  if(when!=='delta')activate(true);
  // Overlays are first read when playback starts. Keep a simulated outage
  // live until that read, even if it began when the delta was received.
  await p.frames(nFrames);if(mode!=='overlay-throw')activate(false);p.reset();
  if(when!=='active')p.evt('SpeechStart');
  await p.frames(38);const first=p.out(),attached=!!p.B.presence,ongoing=p.B.speaking;
  activate(false);p.evt('SpeechCancel');await p.f.frame(6400);p.reset();
  p.start('我往左挪一点。','fresh');await p.frames(40);
  const next=p.out();
  return {exceptions,queued,attached,ongoing,oldMove:!!first.frames,newMove:next.offset < -50};
 },d=>!d.exceptions&&d.queued&&d.attached&&d.ongoing&&d.newMove&&(!trigger||!d.oldMove));
}
async function main(){
 await trialStream('english-original',["I'm listening."],'close');
 await trialStream('english-join',["I","'m listening."],'close');
 await trialStream('english-bpe',["I","'","m lis","tening."],'close');
 await trialStream('aside-contraction',["I","'ll move aside."],'aside');
 await trialStream('aside-original',["I'll move aside."],'aside');
 await trialStream('apostrophe-later',["I don","'t mind. ","I am listening."],'close',119);
 await trialStream('curly-apostrophe',["I","’m listening."],'close');
 await trialStream('quoted-fragments',["'","What? ","I am listening. ","Sure.","'"],'still',140);
 await trialStream('quoted-inside',["He read: '","What? ","I am listening. ","Sure.","'"],'still',208);
 await trialStream('question-fragments',["我在听","？"],'still');
 await trialStream('brackets-chunks',["（慢","慢凑","近你","）我","在听","。"],'close');
 await trialStream('abbrev-title',["Ask Dr",". ","I am listening."],'still',137);
 await trialStream('abbrev-eg',["This is e",".","g. ","I am listening."],'still',137);
 await trialStream('abbrev-no',["Read No.", " 3.5 slowly."],'still',137);
 await trialStream('abbrev-next',["Dr. Lee waited 3.", "5 seconds."," I am listening."],'close',215);
 await trialStream('single-long-tag',["（凑近你）"+"轻声说".repeat(65)+"。"],'still');
 await trialStream('single-long-filler',["前半句".repeat(62),"我在听。"],'still');
 await trialStream('long-then-clear',["今天天气真的很好，".repeat(7),"喝点温水。","我在听。"],'close',767);
 await trialStream('quote-hidden-prefix',["示范：“","没关系。","我在听。","说完了。”"],'still',192);
 for(const mode of ['store','theater-throw','overlay-throw','disabled','hidden','theater']){
  for(const when of ['delta','waiting','active'])await recovery(mode+'-'+when,mode,true,when,5);
 }
 await recovery('menu-active','menu',true,'active',8);
 await recovery('face-flag-queued','face-flag',true,'waiting',5);
 await recovery('hidden-model-queued','hidden-model',true,'waiting',5);
 await recovery('disabled-no-tick','disabled',true,'waiting',0);
 await recovery('hidden-no-tick','hidden',true,'waiting',0);
 console.log('Summary',count-failures.length,'/',count,failures);
 if(process.argv.includes('--strict'))assert.deepEqual(failures,[]);
}
main().catch(e=>{console.error(e.name);process.exitCode=1});
