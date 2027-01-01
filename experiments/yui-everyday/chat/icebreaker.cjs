'use strict';
// node icebreaker.cjs       No app session, network, microphone or saved conversation.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {transformSync}=require('esbuild');
const {chromium}=require('playwright');
const {open,opts}=require('../runtime-proof/proof.cjs');
const source=path.resolve(__dirname,'../../../static/tutorial/icebreaker');
const read=p=>fs.readFileSync(path.join(source,p),'utf8');
// Compile these exact entrypoints in memory. The route itself is synthetic,
// but the WS grace period and both speech-cancel emitters are production code.
function client(file,globalName){
  const src=path.resolve(__dirname,'../../../frontend/app-shell/src',file+'.ts');
  return transformSync(fs.readFileSync(src,'utf8'),{loader:'ts',format:'iife',globalName,target:'es2022'}).code;
}
const scenarios=[
  {key:'A',mode:'button',entry:true,speech:'current'},
  {key:'B',mode:'button',speech:'lateEnd'},
  {key:'A',mode:'freeText',speech:'silent'},
  {key:'B',mode:'freeText',speech:'current'},
  {key:'A',mode:'button',speech:'switchId'},
  {key:'B',mode:'button',speech:'switchEmpty'},
  {key:'B',mode:'button',speech:'switchDelayed'},
  {key:'A',mode:'button',speech:'interrupt'},
  {key:'A',mode:'button',speech:'mismatch'},
  {key:'B',mode:'freeText',speech:'staleId'},
  {key:'A',mode:'button',speech:'legacyServer'},
  {key:'A',mode:'button',speech:'wrongSource'},
  {key:'B',mode:'button',speech:'expiredRoute'},
  {key:'A',mode:'freeText',speech:'blankTag'},
  {key:'B',mode:'freeText',speech:'noBridge'},
  {key:'B',mode:'button',speech:'legacyProducer'},
  {key:'B',mode:'button',speech:'switchThenUser'},
  {key:'A',mode:'freeText',speech:'switchDelayed'},
  {key:'B',mode:'button',speech:'next'},
  {key:'A',mode:'button',speech:'current',reject:true},
  {key:'B',mode:'button',speech:'noContext'},
  {key:'A',mode:'freeText',speech:'resetBefore'},
  {key:'A',mode:'button',speech:'failedDelivery'},
  {key:'B',mode:'button',speech:'resetAfter'},
  {key:'A',mode:'button',speech:'ordinary'}
];

function install({script,locale}) {
  const qa=window.iceSmoke={steps:[],a:[],prompt:null,unknown:[]};
  const record=(type,value)=>qa.steps.push({type,value,t:proof.time});
  const S=window.appState;
  Object.assign(S,{assistantAudioTurnBySpeechId:{},incomingAudioEpoch:0,
    scheduledSources:[],audioBufferQueue:[],incomingAudioBlobQueue:[],pendingAudioChunkMetaQueue:[]});
  window.appConst={};
  window.t=key=>key;
  shellPlayback.init();
  const environment={window,S,C:window.appConst,voice:{},controls:{}};
  environment.assistant=shellTurn.createAssistantTurn(environment);
  const ws=shellVoice.createVoiceAndAudioHandlers(environment);
  addEventListener('neko-assistant-speech-cancel',event=>{
    const d=event.detail;
    qa.cancels.push({source:d.source,tag:d.icebreakerRequestId===qa.request,
      present:!!d.icebreakerRequestId,time:proof.time});
  });
  qa.activity=(requestId,old,mode)=>{
    // Model an active old stream, an empty audio sink, and the pending
    // completed-turn case. A queued source will force the second cancel.
    const delayed=mode==='switchDelayed',empty=mode==='switchEmpty';
    Object.assign(S,{
      assistantPendingTurnServerId:null,assistantTurnId:empty?null:old,
      assistantTurnCompletedId:delayed?old:null,assistantSpeechActiveTurnId:delayed||empty?null:old,
      scheduledSources:delayed||empty?[]:[{_nekoAssistantTurnId:old,stop(){}}],
      audioBufferQueue:[],pendingAudioChunkMetaQueue:[],incomingAudioBlobQueue:[]
    });
    const packet={type:'user_activity',interrupted_speech_id:old};
    if(requestId!==undefined)packet.icebreaker_request_id=requestId;
    ws.user_activity(packet);
  };
  const alias=window.NekoFaceBridge;
  const play=alias.playIcebreakerReaction;
  alias.playIcebreakerReaction=function(kind,valid,requestId) {
    // Simulate an older two-argument caller on one path only.
    const accepted=qa.config.speech==='legacyProducer'?play.call(this,kind,valid):
      play.call(this,kind,valid,requestId);
    const entry={kind,accepted,at:proof.time,valid,requestId};
    qa.a.push(entry);
    record('reaction',kind);
    return accepted;
  };
  // All writes stay in this context, including the isolated tutorial state.
  navigator.sendBeacon=()=>true;
  window.nekoLocalMutationSecurity={getMutationHeaders:()=>({})};
  window.fetch=async (url,options={})=>{
    const key=new URL(url,location.href).pathname;
    const body=JSON.parse(options.body||'{}');
    const ok=value=>({ok:true,status:200,json:async()=>value});
    if(key==='/static/tutorial/icebreaker/icebreaker_scripts.json')return ok(script);
    if(key==='/static/tutorial/icebreaker/locales/zh-CN.json')return ok(locale);
    if(key==='/api/config/page_config')return ok({});
    const path=key.replace(/^\/api\/icebreaker\//,'');
    if(!['route/start','route/end','speak','context','choice','free-text/interpret'].includes(path)){
      qa.unknown.push(key);throw Error('Unexpected endpoint: '+key);
    }
    if(path==='free-text/interpret'){
      record('interpret',body.node_id);
      return ok({ok:true,action:'choose',topic_state:'on_topic',choice:qa.config.key});
    }
    if(path==='context' && qa.config.speech==='noContext' && body.event.node_id==='1B'){
      record('rejectedContext',body.event.node_id);
      return ok({ok:false});
    }
    if(path==='choice')record('pool',body.node_id+'/'+body.choice);
    if(path==='speak'){
      const voice=body.event.voice_key.split('_').pop();
      record('speak',voice);
      // Keep the synthetic server as strict as _is_icebreaker_tts_request.
      const tagged=body.mirror_text===false && body.emit_turn_end===true && body.interrupt_audio===true
        && /^icebreaker-tts-[0-9]{13}-[0-9a-z]{6}$/.test(body.request_id)
        && body.session_id===newUserIcebreaker.getActiveSession()?.sessionId
        && body.event.kind==='icebreaker-line' && body.event.source==='new_user_icebreaker';
      if(!tagged)qa.unknown.push('speech shape');
      const speechId='synthetic-speech-'+body.request_id;
      if(voice==='1'){qa.old=speechId;qa.firstRequest=body.request_id;}
      else {
        qa.audio=speechId;
        // mirror_assistant_speech interrupts the previous turn before it
        // enqueues the new voice. The shell may have no active speech id.
        if(voice==='1A'||voice==='1B'){
          qa.request=body.request_id;
          if(!body.interrupt_audio||!qa.request||qa.request===qa.firstRequest)qa.unknown.push('takeover request');
          if(tagged&&qa.config.speech.startsWith('switch'))qa.activity(qa.request,qa.old,qa.config.speech);
        }
      }
      return ok({ok:true,audio_queued:true,speech_id:speechId,interrupt_audio:body.interrupt_audio});
    }
    return ok({ok:true});
  };
  window.reactChatWindowHost={
    isMounted:()=>true,openWindow(){},
    appendMessage(m){
      const node=m.icebreaker.nodeId;
      record('append',m.role+'/'+node);
      if(m.role==='user'&&qa.config.reject){qa.config.reject=false;record('reject',node);return null;}
      const accept=()=>{record('accepted',m.role+'/'+node);return m;};
      if(m.role==='assistant'){
        if(m.blocks[0].text!==locale['day1.'+node+'.line'])qa.unknown.push('line '+node);
        if(node==='1A'||node==='1B')return new Promise(resolve=>{qa.accept=(deliver=true)=>{qa.accept=null;resolve(deliver?accept():null);};});
      }
      return accept();
    },
    setIcebreakerChoicePrompt(p){qa.prompt=p;record('prompt',p.options.map(x=>x.choice).join(''));},
    clearIcebreakerChoicePrompt(){qa.prompt=null;}
  };
  window.addEventListener('neko-assistant-turn-start',e=>record('caption',e.detail.source));
}

async function run(config) {
  const q=iceSmoke;
  q.steps=[];q.a=[];q.prompt=null;q.accept=null;q.audio='';q.old='';q.config=config;q.request='';q.cancels=[];
  const state=()=>newUserIcebreaker.getActiveSession();
  const send=(name,detail)=>dispatchEvent(new CustomEvent('neko:'+name,{detail}));
  const fail=(message)=>{throw Error(message+' '+JSON.stringify(q.steps));};
  const tick=async(dt=.04,mouth=0)=>{
    const v=proof.tick(proof.time+dt,mouth);
    // Allow the production fetch/append promise chain to drain between model frames.
    for(let i=0;i<36;i++)await Promise.resolve();
    return v;
  };
  async function until(test,name){
    for(let i=0;i<65;i++){
      if(test())return;
      await tick(.075);
    }
    fail('Timeout: '+name);
  }
  // Starting a new route exercises the actual session guard and five-second cooldown.
  if(proof.time>0)for(let i=0;i<9;i++)await tick(.35);
  const endState={day:'1',ended:true,outcome:'complete',endedAt:Date.now()};
  if(config.entry){
    window.isInTutorial=true;
    send('avatar-floating-guide-complete',{endState});
    await tick(.55);
    if(state())fail('Started behind tutorial');
    window.isInTutorial=false;
  }else newUserIcebreaker.start(1);
  await until(()=>q.prompt&&q.old,'opening');
  if(q.a.length||state().nodeId!=='1')fail('Motion before answer');
  const id=state().sessionId;
  const submit=(sessionId,choice=config.key)=>{
    if(config.mode==='button')send('icebreaker-choice-selected',{sessionId,choice});
    else send('icebreaker-free-text-submitted',{sessionId,text:choice==='A'?'坐我旁边就行':'可以，但别抓沙发',requestId:'synthetic'});
  };
  // An old session must not be able to click through the current prompt.
  const count=q.steps.length;
  submit('stale-session');
  await tick();
  if(q.steps.length!==count)fail('Stale choice accepted');
  if(config.reject){
    submit(id);
    await until(()=>q.steps.some(x=>x.type==='reject')&&q.prompt&&!state().choiceInFlight,'rejected user');
    if(q.a.length||q.steps.some(x=>x.type==='pool'))fail('Rejected user message advanced');
  }
  if(!['silent','switchEmpty','switchDelayed'].includes(config.speech))proof.emit('speech-start',{turnId:q.old,source:'audio_playback'});
  submit(id);submit(id,config.key==='A'?'B':'A');
  await until(()=>q.accept,'pending assistant');
  await tick(.13,.1);
  if(q.a.length||q.audio)fail('Unaccepted assistant triggered speech or motion');
  const speech=config.speech;
  if(speech==='resetBefore')send('new-user-icebreaker-reset',{});
  const bridge=NekoFaceBridge.playIcebreakerReaction;
  if(speech==='noBridge')NekoFaceBridge.playIcebreakerReaction=undefined;
  q.accept(speech!=='failedDelivery');
  await until(()=>q.prompt&&(q.audio||speech==='failedDelivery'),'assistant decision');
  NekoFaceBridge.playIcebreakerReaction=bridge;
  const silent=['noContext','resetBefore','failedDelivery','noBridge'].includes(speech);
  if(q.a.length!==(silent?0:1))fail('Unexpected reaction count');
  const reaction=q.a[0],start=reaction?.at??proof.time,frames=[];
  if(speech==='current')proof.emit('speech-end',{turnId:q.old});
  if(!['silent','switchDelayed','failedDelivery'].includes(speech))proof.emit('speech-start',{turnId:q.audio,source:'audio_playback'});
  for(let i=1;i<=107;i++){
    if(i===26&&speech==='switchDelayed')proof.emit('speech-start',{turnId:q.audio,source:'audio_playback'});
    if(i===25&&speech==='resetAfter')send('new-user-icebreaker-reset',{});
    if(i===25&&speech==='ordinary'){
      proof.emit('turn-start',{turnId:'synthetic-other',source:'chat'});
      proof.emit('text-delta',{turnId:'synthetic-other',origin:'chat',text:'今天是星期一。'});
      proof.emit('speech-start',{turnId:'synthetic-other',source:'audio_playback'});
    }
    if(i===25){
      if(speech==='interrupt'||speech==='switchThenUser')q.activity(undefined,q.audio,speech);
      if(speech==='mismatch')q.activity(q.request.slice(0,-1)+(q.request.endsWith('a')?'b':'a'),q.old,speech);
      if(speech==='staleId')q.activity(q.firstRequest,q.old,speech);
      if(speech==='legacyServer')q.activity(undefined,q.old,speech);
      if(speech==='legacyProducer')q.activity(q.request,q.old,speech);
      if(speech==='wrongSource')proof.emit('speech-cancel',{
        turnId:q.old,source:'clear_audio_queue',icebreakerRequestId:q.request
      });
      if(speech==='blankTag')q.activity('   ',q.old,speech);
      if(speech==='expiredRoute'){
        send('new-user-icebreaker-reset',{});
        q.activity(q.request,q.old,speech);
      }
    }
    if(i===7&&speech==='lateEnd')proof.emit('speech-end',{turnId:q.old});
    if(i===9&&speech==='next')submit(id,'A');
    if(i===16&&q.audio&&speech!=='silent')proof.emit('turn-end',{turnId:q.audio});
    if(i===46&&speech!=='silent')proof.emit('speech-end',{turnId:speech==='ordinary'?'synthetic-other':q.audio||q.old});
    const s=await tick(1/30,i<46&&speech!=='silent'?.16:0);
    if(s.saved.some((n,k)=>Math.abs(n-s.original[k])>.0001))fail('Permanent model transform');
    frames.push([s.time-start,s.view.scale,s.view.dx,s.view.dy,s.eyes.x,s.eyes.y]);
  }
  return {trace:q.steps,unknown:q.unknown,config,cancels:q.cancels,
    matched:!!q.request&&q.request===reaction?.requestId&&q.request!==q.firstRequest,kind:reaction?.kind,ok:reaction?.accepted,
    valid:reaction?.valid(),node:state()?.nodeId,calls:q.a.length,frames};
}

(async()=>{
  const browser=await chromium.launch(opts);
  try{
    const proof=await open(browser,{resolution:.46,seed:31});
    try{
      const page=proof.page;
      for(const [file,globalName] of [['media/app-audio-playback','shellPlayback'],
        ['websocket/assistant-turn','shellTurn'],['websocket/handlers/voice-and-audio','shellVoice']])
        await page.addScriptTag({content:client(file,globalName)});
      await page.evaluate(install,{script:JSON.parse(read('icebreaker_scripts.json')),locale:JSON.parse(read('locales/zh-CN.json'))});
      for(const name of ['free-text-runtime.js','assistant-loading.js','new-user-icebreaker.js'])
        await page.addScriptTag({content:read(name)});
      const failures=[];
      for(const cfg of scenarios){
        const result=await page.evaluate(run,cfg);
        const {frames,trace,...meta}=result;
        const track=frames.filter((_,i)=>[0,11,17,28,35,41,53,74,100].includes(i)).map(row=>row.map(n=>+n.toFixed(2)));
        const peak=Math.max(...frames.map(f=>f[1]));
        const eyeYs=[11,17,28,35].map(i=>frames[i][5]);
        const [y1,y2,y3,y4]=eyeYs;
        const twoBeats=y1-y2>16&&y3-y2>15&&y3-y4>15;
        const node='1'+cfg.key;
        const at=(t,v)=>trace.findIndex(e=>e.type===t&&e.value===v);
        const expected=cfg.key==='A'?'invite':'cushion';
        assert.deepEqual(meta.unknown,[]);
        if(['noContext','resetBefore','failedDelivery','noBridge'].includes(cfg.speech)){
          assert.equal(meta.calls,0);
          assert.equal(peak,1);
          assert.equal(meta.node,cfg.speech==='failedDelivery'?'1':node);
          assert.equal(at('speak',node)>=0,cfg.speech!=='failedDelivery');
          assert.deepEqual(proof.requests,[]);
          console.log(cfg.speech,'OK, suppressed');
          continue;
        }
        assert.equal(meta.kind,expected);
        assert.equal(meta.calls,1);
        assert.equal(meta.ok,true);
        assert.ok(at('accepted','user/1')>=0 && at('accepted','user/1')<at('pool','1/'+cfg.key));
        assert.ok(at('accepted','assistant/'+node)>at('pool','1/'+cfg.key));
        assert.ok(at('reaction',expected)>at('accepted','assistant/'+node));
        assert.ok(at('speak',node)>at('accepted','assistant/'+node));
        assert.equal(at('interpret','1')>=0,cfg.mode==='freeText');
        assert.ok(frames.at(-1).slice(1,4).every((v,k)=>Math.abs(v-[1,0,0][k])<.001));
        const stopped=frames.slice(24).every(row=>row[1]===1&&row[2]===0&&row[3]===0);
        const byTurn=['interrupt','mismatch','staleId','legacyServer','legacyProducer',
          'switchThenUser','wrongSource','expiredRoute','blankTag'];
        const first=meta.cancels[0];
        if(cfg.speech.startsWith('switch')){
          const delayed=cfg.speech==='switchDelayed';
          if(!first?.tag||first.source!==(delayed?'user_activity_delayed':'user_activity'))failures.push(cfg.speech+' WS tag');
          if(delayed&&!(first.time-trace[at('speak',node)].t>=.699&&first.time-trace[at('speak',node)].t<.75))
            failures.push('700ms grace timing');
          if(['switchId','switchThenUser'].includes(cfg.speech)&&!meta.cancels.some(x=>x.source==='clear_audio_queue_without_decoder_reset'&&x.tag))
            failures.push('queue tag');
        }
        if(!meta.matched)failures.push(cfg.speech+' request ID');
        if(byTurn.includes(cfg.speech)&&!meta.cancels.length)failures.push(cfg.speech+' missing cancel');
        if(['legacyServer','interrupt','blankTag'].includes(cfg.speech)&&meta.cancels.some(e=>e.present))
          failures.push(cfg.speech+' should have no takeover tag');
        if(cfg.speech==='expiredRoute'&&meta.valid)failures.push('status after reset');
        if(cfg.speech==='wrongSource'&&!first?.tag)failures.push('wrong source must test matching request');
        const pass=cfg.speech==='next'?stopped&&!meta.valid&&meta.node==='1BA':
          byTurn.includes(cfg.speech)||cfg.speech==='ordinary'?stopped&&peak>(cfg.key==='B'?1.01:1.04):
          cfg.speech==='resetAfter'?stopped&&!meta.valid&&peak>1.01:
          cfg.key==='A'?peak>1.08:twoBeats;
        const name=[cfg.mode,cfg.key,cfg.speech,cfg.reject?'retry':''].filter(Boolean).join('/');
        if(!pass)failures.push(name);
        console.log(name,pass?'OK':'FAILED','scale',peak.toFixed(3),'eye-y',eyeYs.map(Math.round).join(' '));
        if(process.env.ICE_DEBUG)console.log(JSON.stringify({meta,track,trace}));
      }
      // Chromium deprecates unload in all new documents. The production
      // script also attaches pagehide and beforeunload. Do not hide other errors.
      assert.deepEqual(proof.errors.filter(e=>e!=='Permissions policy violation: unload is not allowed in this document.'),[]);
      assert.deepEqual(proof.requests,[]);
      assert.deepEqual(failures,[],'Reaction projection should match the accepted seat choice: '+failures.join(', '));
      console.log(scenarios.length+' icebreaker scenarios passed');
    }finally{await proof.close();}
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
