'use strict';
// Measure the real character's rendered view, head position and parameter writes.
// Only the isolated offline browser is touched. No screenshots or private data.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const {open,opts}=require('../runtime-proof/proof.cjs');
async function main(){
 const browser=await chromium.launch(opts);
 try{
  const p=await open(browser,{seed:84,resolution:.6}),page=p.page;
  await page.evaluate(()=>{
   window.metrics={};
   const raw=NekoPresence.apply;
   NekoPresence.apply=function(face,cue){
     const read=()=>['angleX','angleY','angleZ','eyeBallX','eyeBallY','mouthOpen','mouthForm'].map(id=>{
       const idx=face.P[id]?.i;return Number.isInteger(idx)&&idx>=0?face.core.getParameterValueByIndex(idx):0});
     const before=read(),changed=raw.call(this,face,cue),after=read();
     const delta=after.map((val,i)=>Math.abs(val-before[i]));
     if(delta.some(x=>!Number.isFinite(x)))throw Error('Nonfinite face track');
     if(changed)metrics.changed++;
     metrics.head=Math.max(metrics.head,...delta.slice(0,3));
     metrics.eyes=Math.max(metrics.eyes,...delta.slice(3,5));
     metrics.mouth=Math.max(metrics.mouth,...delta.slice(5));
     metrics.calls++;
     return changed;
   };
   window.onPetDown=0;
   proof.model.on('pointerdown',evt=>{if(evt.data?.originalEvent?.isTrusted)window.onPetDown++});
  });
  let t=0;
  const failures=[];
  const tick=(sec=.06)=>p.tick(t+=sec,.22);
  async function scenario(id,x,text,config={}){
   await p.emit('speech-cancel',{turnId:'prior'});
   await page.evaluate(({x,config})=>{
    const {model,manager}=proof;
    model.position.set(x,68.33);model.scale.set(config.flip?-.28:.28,.28);
    manager._live2DPeekState=config.peek?{active:true,phase:'peeking',model}:null;
    window.edgePeekLockEnabled=!!config.locked;
    window.NekoSettingsStore={get:key=>key==='live2dPresenceEnabled'&&!config.legacy?true:undefined};
    if(config.legacy||config.absent)localStorage.setItem('neko.live2d.presence.enabled','0');
    else localStorage.removeItem('neko.live2d.presence.enabled');
    if(config.absent)delete window.NekoSettingsStore;
    if(config.overlay)window.AvatarPopupUI={hasVisibleOverlay:()=>true};
    else delete window.AvatarPopupUI;
    document.querySelector('[data-ui-probe]')?.remove();
    if(config.control){
      const node=document.createElement('div');
      node.dataset.uiProbe='test';node.id=config.control==='chat'?'react-chat-window-root':'live2d-floating-buttons';
      const panel=config.control==='chat'?node.appendChild(document.createElement('div')):node;
      if(config.control==='chat')panel.className='compact-chat-surface-frame';
      panel.style.cssText='position:absolute;top:238px;width:136px;height:220px;left:'+(config.control==='chat'?285:1355)+'px;opacity:'+(config.invisible?0:1);
      document.body.append(node);
    }
    window.onPetDown=0;
    window.metrics={calls:0,changed:0,head:0,eyes:0,mouth:0};
   },{x,config});
   if(config.legacy||config.absent)await page.evaluate(async()=>{
    NekoFaceBridge.detach();
    await NekoFaceBridge.attach(proof.manager.currentModelPath);
    if(!NekoFaceBridge.holding)throw Error('Bridge did not reattach');
   });
   await tick(45);const before=await tick();
   if(config.preview)await page.evaluate(()=>{NekoFaceBridge.face.test('angleX',.35,9)});
   if(text){
    await p.emit('turn-start',{turnId:id});
    await p.emit('text-delta',{turnId:id,text,isNewMessage:true,origin:config.oldDelta?undefined:'chat',uiEnabled:true,ttsEnabled:true});
    await p.emit('turn-end',{turnId:id});await p.emit('speech-start',{turnId:id});
   }else{
    await p.click(Math.round(before.eyes.x),Math.round(before.eyes.y));
   }
   let side=0,near=0,exit;
   for(let i=0;i<96;i++){
    const s=await tick();assert.deepEqual(s.saved,before.saved);
    if(Math.abs(s.view.dx)>Math.abs(side))side=s.view.dx;
    near=Math.max(near,s.view.scale-1);
    exit=s;
   }
   const m=await page.evaluate(()=>({...metrics,hits:onPetDown}));
   console.log(id,JSON.stringify({x,dx:Math.round(side),zoom:+near.toFixed(3),hits:m.hits,calls:m.calls,changed:m.changed,head:+m.head.toFixed(1),eyes:+m.eyes.toFixed(2),mouth:+m.mouth.toFixed(3)}));
   assert.equal(m.mouth,0);assert.deepEqual(exit.view,{scale:1,dx:0,dy:0});
   const idle=config.peek||config.legacy||config.absent||config.oldDelta||config.preview||config.overlay;
   const shouldAnimate=id.startsWith('face')||id.startsWith('tap-');
   if(idle&&(near>.001||Math.abs(side)>1||m.changed))failures.push(id);
   if(shouldAnimate&&(near<.025||m.head<.1||m.eyes<.001))failures.push(id);
   if(!text&&m.hits!==1)failures.push(id);
   if(id.startsWith('auto')&&Math.abs(x+side-800)+1<Math.abs(x-800))failures.push(id);
   if(config.control&&!config.invisible&&Math.abs(side)>69)failures.push(id);
   if(config.invisible&&side<85)failures.push(id);
   if(config.preview)await page.evaluate(()=>{NekoFaceBridge.face._test=null});
  }
  for(const x of [98,450,734,800,1010,1330,1520])await scenario('auto'+x,x,'我让开。');
  await scenario('mirrored',430,'我往左挪一点。',{flip:true});
  await scenario('left-outward',106,'我往左挪一点。');
  await scenario('right-outward',1493,'我往右挪一点。');
  await scenario('toolbar',1010,'我让开。',{control:'toolbar'});
  await scenario('toolbar-hidden',1010,'我让开。',{control:'toolbar',invisible:true});
  await scenario('chat-bounds',734,'我让开。',{control:'chat'});
  await scenario('face',1010,'（凑近你）嘘。');
  await scenario('face-near-edge',1493,'我在听。');
  await scenario('tap-normal',1010,null);
  await scenario('tap-edge-left',113,null);
  await scenario('tap-edge-right',1495,null);
  await scenario('peek-face',1495,null,{peek:true});
  await scenario('locked-peek',1495,null,{peek:true,locked:true});
  await scenario('peek-voice',1495,'我在听。',{peek:true});
  await scenario('preview',1010,'（凑近你）嘘。',{preview:true});
  await scenario('menu',1010,'我在听。',{overlay:true});
  await scenario('old-events',1010,'我在听。',{oldDelta:true});
  await scenario('old-store-off',1010,'我在听。',{legacy:true});
  await scenario('no-store-off',1010,'我在听。',{absent:true});
  assert.equal(p.errors.length,0);assert.equal(p.requests.length,0);
  console.log('Mismatches',failures);
  if(process.argv.includes('--strict'))assert.deepEqual(failures,[]);
  await p.close();
 }finally{await browser.close()}
}
main().catch(e=>{console.error(e.name,e.stack?.split('\n').slice(1,5));process.exitCode=1});
