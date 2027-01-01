'use strict';
// Exercise the real WebGL host. The proof harness supplies its paced rendering clock.
// A hidden Electron window can go an entire visibility cycle with no renderer updates.
// Visibility and settings events are simulated. Reduced motion is Chromium media emulation.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const {open,opts}=require('../runtime-proof/proof.cjs');
async function run(){
 const browser=await chromium.launch(opts),failures=[];
 try{
  const f=await open(browser,{seed:42,resolution:.6});
  const p=f.page;
  await p.evaluate(()=>{
   window.configEnabled=true;
   window.NekoSettingsStore={get:k=>k==='live2dPresenceEnabled'?configEnabled:false};
   window.updateConfig=ok=>{
    window.configEnabled=ok;
    dispatchEvent(new CustomEvent('neko:settings-changed',{detail:{key:'live2dPresenceEnabled',value:ok,ok:true,external:true}}));
   };
   window.simulateVisibility=hide=>{
    Object.defineProperty(document,'hidden',{configurable:true,value:hide});
    Object.defineProperty(document,'visibilityState',{configurable:true,value:hide?'hidden':'visible'});
    document.dispatchEvent(new Event('visibilitychange',{bubbles:true}));
   };
  });
  let t=0;
  async function frames(n){
   let zoom=0;
   for(let i=0;i<n;i++){
    const s=await f.tick(t+=.06,.14);
    assert.deepEqual(s.saved,f.initial.original);
    zoom=Math.max(zoom,s.view.scale-1);
   }
   return +zoom.toFixed(3);
  }
  async function interrupt(name,on){
   if(name==='reduce'){await p.emulateMedia({reducedMotion:on?'reduce':'no-preference'});await p.waitForTimeout(70);return}
   await p.evaluate(([name,on])=>{
    if(name==='setting')updateConfig(!on);
    if(name==='hidden')simulateVisibility(on);
    if(name==='global')window.NEKO_FACE_DISABLED=on;
    if(name==='setting-hidden'){
     if(on)simulateVisibility(true);
     updateConfig(!on);
     if(!on)simulateVisibility(false);
    }
   },[name,on]);
  }
  async function prepare(turnId){
   await f.emit('turn-start',{turnId});
   await f.emit('text-delta',{turnId,isNewMessage:true,text:'我在听。',origin:'chat',ttsEnabled:true,uiEnabled:true});
   await f.emit('turn-end',{turnId});
  }
  async function clear(turnId){await f.emit('speech-cancel',{turnId});await f.tick(t+=42,0)}
  for(const [name,count] of [['hidden',6],['setting',6],['reduce',6],['global',6],['setting-hidden',0],['hidden',0],['setting',0],['reduce',0]]){
   const id=name+'-'+count;
   await prepare(id);await interrupt(name,true);await frames(count);await interrupt(name,false);
   await f.emit('speech-start',{turnId:id});
   const stale=await frames(24);await clear(id);
   const freshId=id+'-fresh';
   await prepare(freshId);await f.emit('speech-start',{turnId:freshId});
   const fresh=await frames(24);await clear(freshId);
   if(stale!==0||fresh<.07)failures.push(id);
   console.log(id,{stale,fresh});
  }
  assert.equal(f.requests.length,0);assert.equal(f.errors.length,0);await f.close();
  console.log('Mismatches',failures);if(process.argv.includes('--strict'))assert.deepEqual(failures,[]);
 }finally{await browser.close()}
}
run().catch(e=>{console.error(e.name,e.stack?.split('\n').slice(1,4));process.exitCode=1});
