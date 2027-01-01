'use strict';

// Installed only in the dedicated synthetic host, never in a user profile.
// Observe the real player, model and UI. No patched clock, audio source,
// lifecycle event, expression API or model transform.
async function observe() {
  const playback = window.appAudioPlayback;
  const context = await playback.ensureAudioPlayerContext();
  playback.initializeGlobalAnalyser();
  const analyser = window.appState.globalAnalyser;
  if (!analyser || analyser.context !== context || !context.audioWorklet) throw Error('Assistant playback analyser unavailable');
  await context.resume();

  // A short silent branch on the assistant bus gives us the actual decoded
  // samples and their AudioContext frame numbers, including inter-chunk gaps.
  // The original speaker, gain, mute state and lip sync connections stay put.
  const monitor = `class Monitor extends AudioWorkletProcessor {
    process(inputs) {
      const left = inputs[0]?.[0];
      if (left) this.port.postMessage({at:currentFrame, data:left});
      return true;
    }
  }
  registerProcessor('assistant-monitor',Monitor);`;
  const url = URL.createObjectURL(new Blob([monitor],
    {type:'application/javascript'}));
  try { await context.audioWorklet.addModule(url); }
  finally { URL.revokeObjectURL(url); }
  const reader = new AudioWorkletNode(context, 'assistant-monitor', {channelCount:1, channelCountMode:'explicit'});
  const audio=[], events=[], frames=[], clocks=[], host=[];
  reader.port.onmessage = ({data})=>audio.push(data);
  analyser.connect(reader);
  reader.connect(context.destination);

  const listen = (topic, listener)=>window.addEventListener(topic,listener,true);
  for (const type of ['turn-start','text-delta','emotion-ready','speech-start','speech-end','speech-cancel','turn-end']) {
    listen('neko-assistant-'+type, e=>{
      const d=e.detail||{};
      events.push({ms:performance.now(),type,turnId:d.turnId,requestId:d.requestId,speechId:d.speechId,
        origin:d.origin,tts:d.ttsEnabled,ui:d.uiEnabled,chars:d.text?.length});
    });
  }
  listen('keydown', e=>{
    if (e.key==='Enter' && e.target.matches?.('#react-chat-window-root textarea.composer-input'))
      events.push({ms:performance.now(),type:'enter',trusted:e.isTrusted});
  });
  const round=x=>Math.round(x*10000)/10000;
  const mgr=window.live2dManager, model=mgr.currentModel, im=model.internalModel, core=im.coreModel;
  const present=window.NekoLive2DPresenceMotion;
  const axes=['MouthOpenY','MouthForm','EyeLOpen','EyeROpen','EyeBallX','EyeBallY','AngleX','AngleY','AngleZ','Cheek','45','50'];
  const ids=core.getModel().parameters.ids;
  const indices=axes.map(name=>ids.indexOf('Param'+name));
  const param=i=>i<0?null:round(core.getParameterValueByIndex(i));
  const signal=new Float32Array(analyser.fftSize);
  const ui=document.querySelector('#react-chat-window-shell');
  const rect=el=>{
    const r=el.getBoundingClientRect();
    return [r.x,r.y,r.width,r.height].map(Math.round);
  };
  let next;
  function trace() {
    const ms=performance.now(),ts=context.getOutputTimestamp();
    if (ts.contextTime>0 && ts.performanceTime>0) clocks.push(ts.performanceTime-ts.contextTime*1000);
    const a=present.inputPoint(model,{},0,0),b=a&&present.inputPoint(model,{},1600,900);
    const scale=b?1600/(b.x-a.x):1;
    analyser.getFloatTimeDomainData(signal);
    let energy=0;
    for(let i=0;i<signal.length;i++)energy+=signal[i]**2;
    if(frames.length%10===0){
      const face=window.NekoFaceBridge.face;
      host.push({ms,locked:!!mgr.isLive2DEffectiveLocked?.(),overlay:!!window.AvatarPopupUI?.hasVisibleOverlay?.('live2d'),
        interaction:!!mgr._isModelReadyForInteraction,enabled:!!face?.enabled,focused:document.hasFocus(),
        held:!!window.NekoFaceBridge?.holding,simple:!!mgr._simpleMotionActive,
        reserved:im.motionManager?.state?.reservePriority,pending:mgr._actionMotionRequestPendingModel===model,
        tutorial:!!window.isInTutorial || !!window.isNekoHomeTutorialInteractionLocked?.(),
        settling:!!mgr._motionResidueFade?.fades?.size,music:!!window.isMusicAudible?.(),
        busy:!!(mgr._isMouseOverButtons||mgr._freezeFloatingButtonsPosition||mgr._isSnapping||mgr._snapCheckTimer||mgr._live2DPendingWheelSave),
        settings:window.NekoSettingsStore?.get?.('live2dPresenceEnabled'),presence:!!window.NekoFaceBridge.presenceReady,
        reduced:window.matchMedia('(prefers-reduced-motion: reduce)').matches,idleFps:!!mgr._idleTickMode,
        plan:face?.plan?.s?.text?.length,motion:im.motionManager?.state?.currentPriority,idle:mgr._userIdleAnimations?.length,autoIdle:mgr._userIdleAutoPicked,
        testUntil:face?._test?.until,scene:!!window.nekoGalStage?.state?.()?.began,active:!!mgr.hasActiveActionMotion?.(),classes:document.body.className});
    }
    const face=window.NekoFaceBridge.face, plan=face?.plan, audio=face?.audio;
    frames.push({ms,ctx:context.currentTime,rms:round(Math.sqrt(energy/signal.length)),held:window.NekoFaceBridge.holding,state:face?.state,
      // Record only quantitative timing and mood evidence, not the message text.
      delivery:face?.state==='speaking' ? [audio?.paused?1:0,audio?.nEnv,round(audio?.meanEnv),
        round(plan?.s?.est),round(plan?.dims?.joy),round(plan?.dims?.shy),round(plan?.dims?.curious)] : undefined,
      projection:[scale,a?-a.x*scale:0,a?-a.y*scale:0].map(round),
      original:[model.x,model.y,model.scale.x,model.scale.y,model.rotation].map(round),
      params:indices.map(param),chat:rect(ui)});
    next=requestAnimationFrame(trace);
  }
  trace();
  window.__recordedDemo = {
    events,
    finish(){
      cancelAnimationFrame(next);
      analyser.disconnect(reader);reader.disconnect();reader.port.close();
      if(!audio.length)throw Error('No PCM from assistant analyser');
      const offset=audio[0].at;
      const pcm=new Int16Array(audio.at(-1).at+audio.at(-1).data.length-offset);
      for(const {at,data} of audio)
        for(let i=0;i<data.length;++i)pcm[at-offset+i]=Math.round(Math.max(-1,Math.min(1,data[i]))*32767);
      const bytes=new Uint8Array(pcm.buffer),chunks=[];
      for(let i=0;i<bytes.length;i+=32768)chunks.push(String.fromCharCode(...bytes.subarray(i,i+32768)));
      const median=list=>list.sort((a,b)=>a-b)[Math.floor(list.length/2)];
      const clock=clocks.length?median(clocks):median(frames.map(f=>f.ms-1000*f.ctx));
      return {events,frames,axes,host,timeOrigin:performance.timeOrigin,sampleRate:context.sampleRate,
        audioAt:clock+1000*offset/context.sampleRate,clockSource:clocks.length?'getOutputTimestamp':'currentTime',
        clockSpreadMs:clocks.length?clocks[Math.floor(.95*clocks.length)]-clocks[Math.floor(.05*clocks.length)]:null,
        audio:btoa(chunks.join(''))};
    }
  };
}
module.exports={observe};
