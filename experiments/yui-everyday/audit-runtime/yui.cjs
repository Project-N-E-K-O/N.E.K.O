'use strict';
// Browser proof with the production stream handler, actor and renderer. Synthetic events only.
const path=require('node:path'),fs=require('node:fs'),assert=require('node:assert/strict');
const {open,opts}=require('../runtime-proof/proof.cjs');
const src=path.resolve(__dirname,'../../../frontend/app-shell/src/websocket/handlers/chat-stream.ts');
const js=require('esbuild').transformSync(fs.readFileSync(src,'utf8'),{loader:'ts',format:'iife',globalName:'stream'}).code;
async function run(){
 const browser=await require('playwright').chromium.launch(opts);
 try {
  const p=await open(browser,{seed:42,resolution:.6});
  await p.page.addScriptTag({content:js});
  await p.page.evaluate(()=>{
   const S={assistantTurnId:null};
   const assistant=new Proxy({
    isVisitAssistantMirrorResponse:()=>false,
    normalizeAssistantTurnId:s=>s||null,
    getRenderableAssistantChunkText:t=>t,
    resolveAssistantRequestId:()=>null,
    ensureAssistantTurnStarted:(_src,id)=>{S.assistantTurnId=id}
   },{get:(obj,k)=>k in obj?obj[k]:()=>{}});
   const h=stream.createChatStreamHandlers({window,S,assistant});
   window.audit={S,send:frame=>h.assistant_response(frame)};
   window.appState.globalAnalyser={fftSize:2048,context:{sampleRate:48000},getFloatTimeDomainData(buf){
     for(let i=0;i<buf.length;i++)buf[i]=.084*Math.sin(2*Math.PI*240*i/48000);
   }};
  });
  let t=0;
  const begin=async id=>{
   await p.page.evaluate(id=>{audit.S.assistantTurnId=id;proof.emit('turn-start',{turnId:id});},id);
  };
  const send=(text,extra={})=>p.page.evaluate(([text,extra])=>{
   audit.send({type:'assistant_response',text,turn_id:audit.S.assistantTurnId,
    isNewMessage:false,chat_original_source:{origin:'chat'},...extra});
  },[text,extra]);
  const peak=async n=>{
    let scale=1,drift=0;
    for(let i=0;i<n;i++){
      const s=await p.tick(t+=.075,.25);
      assert.deepEqual(s.saved,p.initial.original);
      scale=Math.max(scale,s.view.scale);
      drift=Math.max(drift,Math.abs(s.view.dx));
    }
    return {zoom:+(scale-1).toFixed(3),drift:Math.round(drift)};
  };
  const mismatches=[];
  const positive=new Set(['curious-positive','laugh-positive','apostrophe-positive','yes','plain-gesture','delayed-real-speech']);
  const one=async(id,submit,n=34)=>{
   await begin(id);const emit=kind=>p.emit(kind,{turnId:id});
   await submit(emit);await emit('turn-end');await emit('speech-start');
   const result=await peak(n);
   const correct=positive.has(id)?result.zoom>.01:id==='happy-first'?result.zoom===0&&result.drift>40:result.zoom===0&&result.drift===0;
   if(!correct)mismatches.push(id);
   console.log(id,correct?'PASS':'CHECK',result);
   await emit('speech-cancel');
   const reset=await p.tick(t+=42,0);assert.deepEqual(reset.view,{scale:1,dx:0,dy:0});
  };
  await one('curious-positive',()=>send('嗯？'));
  await one('laugh-positive',()=>send('哈哈哈哈！'));
  await one('apostrophe-positive',()=>send("I'm listening."));
  await one('single-quote',()=>send("'What? I am listening. Sure.'"),43);
  await one('quoted-block',()=>send('> 示例。 我在听。 完毕。'),54);
  await one('rollback',()=>send('（凑近）才怪，我就站这儿。'));
  await one('yes',()=>send('我在听。'));
  await one('no',()=>send('我不靠近。'));
  await one('quote',async()=>{await send('“What? ');await send('I am listening. ');await send('Sure.”')},42);
  await one('code',()=>send('例：\n```txt\n我在听。\n```'),68);
  await one('aside-quote',()=>send('示范：“好。我往左挪一点。再见。”'),47);
  await one('different-source',async()=>{await send('正文。',{tts_enabled:false,ui_enabled:true});await send('我在听。',{ui_enabled:false,tts_enabled:true,tts_cutover:true,chat_original_source:undefined})});
  await one('delayed-cancel',async emit=>{await emit('speech-cancel');await send('我在听。')});
  await one('typed',async()=>{await send('我在听。');await p.page.evaluate(()=>{const input=document.createElement('textarea');document.body.append(input);input.focus()});await p.page.keyboard.type('test');});
  await one('after-theater', async()=>{ await p.page.evaluate(()=>{window.nekoTheaterRuntime={blocksOrdinaryChat:()=>true}}); await send('我在听。'); await p.page.evaluate(()=>{window.nekoTheaterRuntime={blocksOrdinaryChat:()=>false}});});
  await one('queued-through-theater',async()=>{await send('我在听。');await p.page.evaluate(()=>{window.nekoTheaterRuntime={blocksOrdinaryChat:()=>true}});await peak(5);await p.page.evaluate(()=>{window.nekoTheaterRuntime={blocksOrdinaryChat:()=>false}})});
  await one('queued-through-setting',async()=>{await send('我在听。');await p.page.evaluate(()=>{window.NekoSettingsStore={get:()=>false}});await peak(5);await p.page.evaluate(()=>{window.NekoSettingsStore={get:key=>key==='live2dPresenceEnabled'}})});
  await one('jp-quote',()=>send('“ね。聞いてるよ。いいね。”'),44);
  await one('happy-first',()=>send('哈哈哈哈！我往右挪一点。'),64);
  await one('meaning',()=>send('（凑近）是动作标签，请勿表演。'));
  await one('hesitate',()=>send('嗯？我才不要靠近你呢。'));
  await one('giggle-no-voice',async()=>{await p.page.evaluate(()=>{window.restoreAnalyser=appState.globalAnalyser;appState.globalAnalyser={fftSize:2048,getFloatTimeDomainData(buf){buf.fill(0)}}});await send('哈哈哈哈！');});
  await p.page.evaluate(()=>{appState.globalAnalyser=window.restoreAnalyser});
  await one('plain-gesture',()=>send('（凑近你）这是秘密。'));
  assert.equal(p.errors.length,0);assert.equal(p.requests.length,0);
  console.log('Mismatches',mismatches);
  if(process.argv.includes('--strict'))assert.deepEqual(mismatches,[]);
  await p.close();
 }finally{await browser.close()}
}
run().catch(e=>{console.error(e.name,e.stack?.split('\n').slice(1,4));process.exitCode=1});
