"use strict";
const { app, BrowserWindow } = require('electron');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const assert = require('node:assert/strict');
const { createPageDiagnostics } = require('./remote_voice_page_diagnostics.cjs');
if (!process.env.NEKO_TEST_ELECTRON_PROFILE) throw Error('Use remote_voice_electron_runner.cjs');
app.setPath('userData', process.env.NEKO_TEST_ELECTRON_PROFILE);
app.on('window-all-closed', () => {});
const diagnostics = createPageDiagnostics('pngtuber-state-electron');
const assetRoot = process.env.NEKO_YUI_RESOURCE_DIR;
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64');
const clip = playback => ({ playback, duration_ms: 200, width: 2, height: 2, lipsync: false,
    frames: [0, 1].map(i => ({ image: 'frame.png', time_ms: i * 100, duration_ms: 100, x: 0, y: 0 })) });
const original = assetRoot ? JSON.parse(fs.readFileSync(path.join(assetRoot, 'metadata.actions.json'), 'utf8')) : {
    runtime: 'layered_canvas', state_count: 4, canvas: { width: 2, height: 2 }, layers: [{ image: 'frame.png' }],
    reviewed_actions: { version: 1, groups: { idle: [0], happy: [1], sad: [2], angry: [3] } },
    state_catalog: ['idle', 'happy', 'sad', 'angry'].map((group, state_index) => ({ group, name: group, state_index })),
    tracked_animations: { 0: clip('loop'), 1: clip('once'), 2: clip('once'), 3: clip('once') }
};
original.tracked_animation ||= original.tracked_animations[original.reviewed_actions.groups.idle[0]];
const fixture = structuredClone(original);
const a = fixture.reviewed_actions.groups.happy[0], b = fixture.reviewed_actions.groups.sad[0], talking = fixture.reviewed_actions.groups.angry[0];
fixture.reviewed_actions.groups.happy = [a];
fixture.reviewed_actions.groups.drag = [b];
fixture.state_catalog.find(r => r.state_index === talking).name = 'talking';
fixture.tracked_animations[a].playback = fixture.tracked_animations[talking].playback = 'loop';
const legacy = structuredClone(fixture);
delete legacy.reviewed_actions;
legacy.emotion_mappings = { happy: 0 };
let win, finished = false;
const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://localhost');
    if (url.pathname === '/favicon.ico') { res.writeHead(204).end(); return; }
    if (url.pathname === '/') { res.setHeader('Content-Type', 'text/html');res.end('<body class="model-manager-page"><script>window.t=(k,f)=>f||k;window.lanlan_config={model_type:"pngtuber"};</script><script src="/core.js"></script>');return; }
    if (url.pathname === '/core.js') { res.setHeader('Content-Type', 'text/javascript');res.end(fs.readFileSync(path.join(__dirname, '../../static/pngtuber-core.js')));return; }
    if (url.pathname === '/assets/meta.json' || url.pathname === '/fixture/meta.json') { res.setHeader('Content-Type', 'application/json');res.end(JSON.stringify(url.pathname.startsWith('/fixture/') ? fixture : original));return; }
    if (url.pathname === '/legacy/meta.json') { res.setHeader('Content-Type', 'application/json');res.end(JSON.stringify(legacy));return; }
    const relative = url.pathname.replace(/^\/(assets|fixture|legacy)\//, '');
    if (!assetRoot && ['frame.png', 'idle.png'].includes(relative)) { res.setHeader('Content-Type', 'image/png');res.end(png);return; }
    if (assetRoot && /^\/(assets|fixture|legacy)\//.test(url.pathname)) {
        const file = path.resolve(assetRoot, relative), rel = path.relative(assetRoot, file);
        if (!rel.startsWith('..') && !path.isAbsolute(rel) && fs.existsSync(file) && fs.statSync(file).isFile()) { res.end(fs.readFileSync(file));return; }
    }
    res.writeHead(404).end();
});
async function finish(error) {
    if (finished) return;finished = true;clearTimeout(watchdog);
    if (error) diagnostics.error(error);
    try { if (win && !win.isDestroyed()) win.destroy(); } catch (e) { diagnostics.error(e);error ||= e; }
    server.closeAllConnections();await new Promise(resolve => server.close(resolve));
    diagnostics.finish({ electron: process.versions.electron, productionAssets: Boolean(assetRoot), controlledModelVariants: true, realImageDecoder: true, realCanvas: true, cases: 109 }, error);
    if (error) console.error(error);app.exit(error ? 1 : 0);
}
const watchdog = setTimeout(() => void finish(Error('PNGTuber Electron acceptance timeout')), 75000);
process.on('unhandledRejection', error => void finish(error));
process.on('uncaughtException', error => void finish(error));
app.whenReady().then(async () => {
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    win = new BrowserWindow({ show: false, width: 900, height: 900, webPreferences: { sandbox: false, contextIsolation: true, backgroundThrottling: false } });
    win.webContents.on('console-message', event => diagnostics.log(event.level, event.message));
    win.webContents.on('render-process-gone', (_event, details) => diagnostics.error(Error(JSON.stringify(details))));
    win.webContents.debugger.attach('1.3');
    win.webContents.debugger.on('message', (_event, method, params) => {
        if (method === 'Runtime.exceptionThrown') diagnostics.error(Error(params.exceptionDetails.exception?.description || params.exceptionDetails.text));
        if (method === 'Runtime.consoleAPICalled' && params.type === 'error') diagnostics.consoleError(params.args);
    });
    const capture = win.webContents.debugger.sendCommand('Runtime.enable');
    await win.loadURL('http://127.0.0.1:' + server.address().port);
    await capture;
    const results = await win.webContents.executeJavaScript(`(async () => {
        const check=(value,message)=>{if(!value)throw Error(message)};
        const wait=async predicate=>{const until=Date.now()+12000;while(!predicate()){if(Date.now()>until)throw Error('state wait timeout');await new Promise(r=>setTimeout(r,20));}};
        const withPlaybackClock=async run=>{
            const descriptor=Object.getOwnPropertyDescriptor(performance,'now'),frame=window.requestAnimationFrame;
            let time=performance.now();
            Object.defineProperty(performance,'now',{configurable:true,value:()=>time});
            window.requestAnimationFrame=callback=>frame.call(window,()=>callback(time));
            const clock={now:()=>time,set:value=>{check(value>=time,'test clock moved backwards');time=value;},
                complete:async manager=>{
                    const body=manager._trackedPlayback,start=manager.layeredAnimationStart,last=body.data.frames.length-1;
                    time=start+body.data.duration_ms-0.001;manager.drawLayeredState('idle',time);
                    await wait(()=>body.cache.has(last));manager.drawLayeredState('idle',time);
                    time=start+body.data.duration_ms+1;manager.reviewedPlaybackTick(time);
                }};
            try{return await run(clock);}finally{window.requestAnimationFrame=frame;if(descriptor)Object.defineProperty(performance,'now',descriptor);else delete performance.now;}
        };
        const create=async(prefix,reviewed=true)=>{const m=new PNGTuberManager();window.pngtuberManager=m;check(await m.load({adapter:'layered_canvas_v1',idle_image:prefix+'/idle.png',layered_metadata:prefix+'/meta.json',state_priority:'emotion'}),'load failed');m.show();check(m.hasReviewedActions()===reviewed,'unexpected reviewed adapter');return m;};
        let m=await create('/assets');await wait(()=>m.canvasElement.getContext('2d').getImageData(0,0,m.canvasElement.width,m.canvasElement.height).data.some((v,i)=>i%4===3&&v>0));const preview=m.canvasElement.toDataURL();m.dispose();
        const results=[];
        for(const cleanup of ['clear','voice-end'])for(const stage of ['queued','preparing','retry']){
            m=await create('/fixture');m.config.state_priority='talking';
            m.layeredMetadata.tracked_animations[cleanup==='clear'?${a}:${talking}].playback=stage==='queued'?'once':'loop';
            if(cleanup==='clear')m.setEmotion('happy',{durationMs:0});else m.startSpeakingMouthAnimation();
            await wait(()=>m.layeredStateIndex===(cleanup==='clear'?${a}:${talking}));
            let release,first=true;const gate=new Promise(r=>release=r),prepare=m.prepareReviewedEntry.bind(m);
            m.prepareReviewedEntry=async index=>{const entries=await prepare(index);if(index===${b}&&first){first=false;if(stage==='retry')throw Error('controlled entry retry');await gate;}return entries;};
            m.playLayeredAnimation(${b}+1);
            if(stage==='retry')await wait(()=>Boolean(m._reviewedRetry));
            const token=m._reviewedRequest;cleanup==='clear'?m.clearEmotion():m.stopSpeakingMouthAnimation();check(m._reviewedRequest===token,'independent request superseded');
            release();if(stage==='retry')m._reviewedRetry.at=performance.now();if(stage==='queued')m.layeredAnimationStart=performance.now()-m._trackedPlayback.data.duration_ms-10;
            await wait(()=>m.layeredStateIndex===${b});check(m._trackedPlayback.cache.size>0,'no decoded entry');
            m.layeredAnimationStart=performance.now()-m._trackedPlayback.data.duration_ms-10;
            await wait(()=>m.layeredMetadata.reviewed_actions.groups.idle.includes(m.layeredStateIndex));
            results.push({cleanup,stage,played:true,returnedToIdle:true});m.dispose();
        }

        for(const touch of [false,true])for(const stage of ['queued','preparing','retry']){
            m=await create('/fixture');m.config.state_priority='talking';m.layeredMetadata.tracked_animations[${talking}].playback=stage==='queued'?'once':'loop';m.setSpeaking(true);await wait(()=>m.layeredStateIndex===${talking});
            let release,first=true;const gate=new Promise(r=>release=r),prepare=m.prepareReviewedEntry.bind(m);
            m.prepareReviewedEntry=async index=>{const entries=await prepare(index);if(index===${b}&&first){first=false;if(stage==='retry')throw Error('controlled cancelled drag retry');await gate;}return entries;};
            const gesture=touch?{changed:true}:{moved:true,pointerId:7};m[touch?'_touchZoomState':'_dragState']=gesture;
            if(stage==='queued')m.layeredAnimationStart=performance.now();
            m.showDragImage();
            if(stage==='queued')check(m._reviewedQueued?.options?.source==='reviewed-drag'&&m._reviewedQueued.options.dragGesture===gesture,'drag did not enter its gesture queue');
            if(stage==='retry')await wait(()=>Boolean(m._reviewedRetry));
            m.setSpeaking(false);if(touch)await m.endTouchZoom();else await m.endDrag({pointerId:7,screenX:0,screenY:0});release();
            if(stage==='queued')m.layeredAnimationStart=performance.now()-m._trackedPlayback.data.duration_ms-10;
            await wait(()=>m.layeredMetadata.reviewed_actions.groups.idle.includes(m.layeredStateIndex));check(!m._reviewedRetry&&!m._reviewedPreparing,'cancelled work survived');
            results.push({cancelledGesture:touch?'pinch':'pointer',stage,returnedToIdle:true});m.dispose();
        }
        for(const playback of ['once','loop'])for(const phase of ['preparing','retry','committed']){
            m=await create('/fixture');m.config.state_priority='talking';m.layeredMetadata.state_catalog.find(r=>r.state_index===${a}).name='click';m.layeredMetadata.tracked_animations[${a}].playback='once';m.layeredMetadata.tracked_animations[${talking}].playback=playback;
            let release,first=true;const gate=new Promise(r=>release=r),prepare=m.prepareReviewedEntry.bind(m);m.prepareReviewedEntry=async index=>{const entries=await prepare(index);if(index===${a}&&first&&phase!=='committed'){first=false;if(phase==='retry')throw Error('controlled click retry');await gate;}return entries;};
            const click=()=>m.handleClick({target:null,preventDefault(){},stopPropagation(){}});click();if(phase==='committed')await wait(()=>m.layeredStateIndex===${a});if(phase==='retry')await wait(()=>Boolean(m._reviewedRetry));
            m.setSpeaking(true);await wait(()=>m.layeredStateIndex===${talking});release();m.setSpeaking(false);if(playback==='once')m.layeredAnimationStart=performance.now()-m._trackedPlayback.data.duration_ms-10;
            await wait(()=>m.layeredMetadata.reviewed_actions.groups.idle.includes(m.layeredStateIndex));check(!m.layeredSlotStack().some(slot=>slot.kind==='click'),'interrupted click survived');check(m._reviewedQueued?.options?.source!=='slot:click','old click queued');
            results.push({interruptedClick:phase,talkingPlayback:playback,noReplay:true});m.dispose();
        }
        for(const playback of ['once','loop']){
            m=await create('/fixture');m.layeredMetadata.state_catalog.find(r=>r.state_index===${a}).name='click';m.layeredMetadata.tracked_animations[${a}].playback=playback;m.playLayeredAnimation(${a}+1,{returnToDefaultAfterMs:0});await wait(()=>m.layeredStateIndex===${a});
            m.handleClick({target:null,preventDefault(){},stopPropagation(){}});await wait(()=>m._trackedPlayback.reviewedSlot===m.layeredSlotStack().at(-1)&&m.layeredSlotStack().at(-1)?.kind==='click');m.layeredAnimationStart=performance.now()-m._trackedPlayback.data.duration_ms-10;
            await wait(()=>!m.layeredSlotStack().some(slot=>slot.kind==='click'));results.push({firstClickOnCurrent:playback,ownedAndReleased:true});m.dispose();
        }
        for(const repeat of [false,true])await withPlaybackClock(async clock=>{
            m=await create('/fixture');m.layeredMetadata.state_catalog.find(r=>r.state_index===${a}).name='click';m.layeredMetadata.tracked_animations[${a}].playback='once';m.setSpeaking(true);await wait(()=>m.layeredStateIndex===${talking});
            const click=()=>m.handleClick({target:null,preventDefault(){},stopPropagation(){}});click();await wait(()=>m.layeredStateIndex===${a});const start=m.layeredAnimationStart,slot=m.layeredSlotStack().at(-1);clock.set(start+30);
            if(repeat){click();await wait(()=>{const next=m.layeredSlotStack().at(-1);return next!==slot&&next?.kind==='click'&&next.index===${a}&&m._trackedPlayback.reviewedSlot===next;});check(m.layeredAnimationStart>start,'new click did not restart');}
            else{m.setSpeaking(false);check(m.layeredAnimationStart===start,'lower speech release restarted click');}
            results.push({explicitRepeat:repeat,clockPolicyCorrect:true});m.dispose();
        });

        m=await create('/fixture');m.layeredMetadata.tracked_animations[${talking}].playback='once';m.setSpeaking(true);await wait(()=>m.layeredStateIndex===${talking});
        const speakingSlot=m.layeredSlotStack().at(-1);m.layeredAnimationStart=performance.now()-m._trackedPlayback.data.duration_ms-10;
        await wait(()=>m._trackedPlayback.lastIndex===m._trackedPlayback.data.frames.length-1);await new Promise(r=>setTimeout(r,50));
        check(m.isSpeaking&&m.layeredStateIndex===${talking}&&m._trackedPlayback.reviewedSlot===speakingSlot,'once speech released before voice ended');
        m.setSpeaking(false);await wait(()=>m.layeredMetadata.reviewed_actions.groups.idle.includes(m.layeredStateIndex));results.push({onceSpeechHoldsUntilVoiceEnd:true});m.dispose();


        for(const playback of ['once','loop']){
            m=await create('/fixture');m.config.state_priority='talking';m.layeredMetadata.tracked_animations[${talking}].playback=playback;m.setSpeaking(true);await wait(()=>m.layeredStateIndex===${talking});
            const clock=m.layeredAnimationStart,body=m._trackedPlayback;m.playLayeredAnimation(${talking}+1,{returnToDefaultAfterMs:0});
            check(m.layeredAnimationStart===clock&&m._trackedPlayback===body,'same-index explicit request restarted playback');check(body.reviewedSlot===null&&m.layeredSlotHomeIndex===${talking},'same-index request retained speech ownership');
            m.setSpeaking(false);await new Promise(r=>setTimeout(r,50));check(m.layeredStateIndex===${talking}&&m._reviewedHoldLast,'explicit persistent request was overwritten');results.push({sameIndexExplicit:playback,retained:true});m.dispose();
        }
        m=await create('/fixture');m.config.state_priority='talking';m.layeredMetadata.tracked_animations[${talking}].playback='once';m.playLayeredAnimation(${talking}+1);await wait(()=>m.layeredStateIndex===${talking});
        const adoptedClock=m.layeredAnimationStart;m.setSpeaking(true);check(m._trackedPlayback.reviewedSlot===m.layeredSlotStack().at(-1),'speech did not adopt same-index playback');check(m.layeredAnimationStart===adoptedClock,'speech adoption restarted clock');
        m.layeredAnimationStart=performance.now()-m._trackedPlayback.data.duration_ms-10;await wait(()=>m._trackedPlayback.lastIndex===m._trackedPlayback.data.frames.length-1);await new Promise(r=>setTimeout(r,50));check(m.layeredStateIndex===${talking}&&m.isSpeaking,'once speech returned early');results.push({sameIndexSpeechAdoption:true});m.dispose();
        for(const touch of [false,true]){
            m=await create('/fixture');m.config.state_priority='talking';m.setEmotion('happy',{durationMs:0});await wait(()=>m.layeredStateIndex===${a});m.setSpeaking(true);await wait(()=>m.layeredStateIndex===${talking});
            const prepare=m.prepareReviewedEntry.bind(m);let failures=0;m.prepareReviewedEntry=index=>index===${b}?(failures++,Promise.reject(Error('controlled exhausted drag entry'))):prepare(index);
            const gesture=touch?{changed:true}:{moved:true,pointerId:7};m[touch?'_touchZoomState':'_dragState']=gesture;m.showDragImage();m.setSpeaking(false);await wait(()=>failures===3&&m.layeredStateIndex===${a});
            check(m.currentEmotion==='happy'&&m._reviewedHoldLast,'retry exhaustion lost persistent emotion');results.push({exhaustedGesture:touch?'pinch':'pointer',emotionRestored:true});m.dispose();
        }
        for(const touch of [false,true])for(const complete of [false,true]){
            m=await create('/fixture');m.setEmotion('happy',{durationMs:0});await wait(()=>m.layeredStateIndex===${a});m.setSpeaking(true);check(m.layeredStateIndex===${a},'emotion priority lost');
            let release;const gate=new Promise(r=>release=r),prepare=m.prepareReviewedEntry.bind(m);m.prepareReviewedEntry=async index=>{const entries=await prepare(index);if(index===${b})await gate;return entries;};
            const gesture=touch?{changed:true}:{moved:true,pointerId:7};m[touch?'_touchZoomState':'_dragState']=gesture;m.showDragImage();m.clearEmotion();if(complete){release();await wait(()=>m.layeredStateIndex===${b});}
            if(touch)await m.endTouchZoom();else await m.endDrag({pointerId:7,screenX:0,screenY:0});release();
            if(complete)check(m.layeredStateIndex===${b},'successful independent action lost ownership');else{await wait(()=>m.layeredStateIndex===${talking});check(m._trackedPlayback.reviewedSlot?.kind==='talking','cancelled gesture did not arbitrate speech');}
            results.push({clearedEmotionGesture:touch?'pinch':'pointer',complete,speechArbitration:true});m.dispose();
        }


        m=await create('/fixture');m.layeredMetadata.reviewed_actions.groups.happy=[m.layeredStateIndex];const idleClock=m.layeredAnimationStart;
        m.setEmotion('happy',{durationMs:100});check(m.currentEmotion==='happy','shared idle emotion was not entered');await wait(()=>m.currentEmotion===null);
        check(m.activeLayeredEmotionIndex===null&&m.layeredAnimationStart===idleClock,'idle expiry retained emotion or rewound playback');results.push({sharedIdleEmotionExpires:true});m.dispose();
        for(const playback of ['once','loop']){
            m=await create('/fixture');m.config.state_priority='talking';m.layeredMetadata.tracked_animations[${talking}].playback=playback;m.playLayeredAnimation(${talking}+1,{returnToDefaultAfterMs:200});await wait(()=>m.layeredStateIndex===${talking});
            const deadline=m._reviewedReturnDeadline,clock=m.layeredAnimationStart;m.setSpeaking(true);
            check(m._reviewedReturnDeadline===null&&m.layeredStateReturnTimer===null,'speech retained the old return deadline');check(m.layeredAnimationStart===clock,'speech reset the existing clock');
            await wait(()=>performance.now()>deadline+30);check(m.isSpeaking&&m.layeredStateIndex===${talking},'old deadline displaced active speech');
            m.setSpeaking(false);await wait(()=>m.layeredMetadata.reviewed_actions.groups.idle.includes(m.layeredStateIndex));results.push({speechReplacesReturnPolicy:playback});m.dispose();
        }

        m=await create('/fixture');m.config.state_priority='talking';const shared=m.layeredStateIndex;
        m.layeredMetadata.reviewed_actions.groups.idle=[shared];m.layeredMetadata.reviewed_actions.groups.happy=[shared];
        for(const row of m.layeredMetadata.state_catalog)if(row.name==='talking')row.name='unused-talking';
        m.layeredMetadata.state_catalog.find(row=>row.state_index===shared).name='talking';
        m.setEmotion('happy',{durationMs:150});const sharedDeadline=m._reviewedReturnDeadline,sharedClock=m.layeredAnimationStart;m.setSpeaking(true);
        check(m._trackedPlayback.reviewedSlot?.kind==='talking','shared idle speech did not take ownership');
        await wait(()=>performance.now()>sharedDeadline+30);m.setSpeaking(false);await wait(()=>m.currentEmotion===null);
        check(m.activeLayeredEmotionIndex===null&&m.layeredAnimationStart===sharedClock,'shared speech expiry retained emotion or restarted idle');results.push({expiredSharedSpeechEmotionCleared:true});m.dispose();

        m=await create('/fixture');const sharedIdle=m.layeredStateIndex;m.setEmotion('happy',{durationMs:0});await wait(()=>m.layeredStateIndex===${a});
        m.layeredMetadata.reviewed_actions.groups.happy=[sharedIdle];m.setEmotion('happy',{durationMs:0});await wait(()=>m.layeredStateIndex===sharedIdle);
        check(m.currentEmotion==='happy'&&m.activeLayeredEmotionIndex===sharedIdle&&m._reviewedHoldLast,'async shared idle emotion lost identity');results.push({explicitSharedIdleEmotionRetained:true});m.dispose();

        m=await create('/fixture');m.layeredMetadata.tracked_animations[${a}].playback='once';m.setEmotion('happy',{durationMs:0});await wait(()=>m.layeredStateIndex===${a});const onceClock=m.layeredAnimationStart;
        m.setEmotion('happy');check(!m._reviewedHoldLast&&m.layeredAnimationStart===onceClock,'default once retained persistent hold or restarted body');
        m.layeredAnimationStart=performance.now()-m._trackedPlayback.data.duration_ms-10;await wait(()=>m.layeredMetadata.reviewed_actions.groups.idle.includes(m.layeredStateIndex));results.push({defaultOnceReleasesPreviousHold:true});m.dispose();
        m=await create('/legacy',false);m.setEmotion('happy',{durationMs:0});check(m.activeLayeredEmotionIndex===0,'legacy zero emotion fixture missing');
        check(!m.emotionIsActive()&&!m.layeredEmotionHeld(),'ordinary zero emotion changed legacy arbitration');m.setSpeaking(true);await wait(()=>m.layeredStateIndex===${talking});
        results.push({ordinaryZeroEmotionPreservesSpeechPriority:true});m.dispose();
        for(const playback of ['once','loop']){
            m=await create('/fixture');m.config.state_priority='talking';m.layeredMetadata.tracked_animations[${talking}].playback=playback;
            const owner=m;let started=false;
            const onState=event=>{if(event.detail.stateIndex===${talking}&&!started){started=true;owner.setSpeaking(true);}};
            window.addEventListener('pngtuber-layered-state-changed',onState);
            try{
                m.playLayeredAnimation(${talking}+1,{force:true});await wait(()=>started&&m.layeredStateIndex===${talking}&&m.isSpeaking);
                const slot=m.layeredSlotStack().at(-1);check(slot?.kind==='talking'&&m._trackedPlayback.reviewedSlot===slot,'synchronous listener speech ownership was overwritten');
                m.layeredAnimationStart=performance.now()-m._trackedPlayback.data.duration_ms-10;
                if(playback==='once')await wait(()=>m._trackedPlayback.lastIndex===m._trackedPlayback.data.frames.length-1);
                await new Promise(r=>setTimeout(r,80));check(m.isSpeaking&&m.layeredStateIndex===${talking}&&m._trackedPlayback.reviewedSlot===slot,'state event speech returned before voice ended');
                m.setSpeaking(false);if(playback==='once')await wait(()=>m.layeredMetadata.reviewed_actions.groups.idle.includes(m.layeredStateIndex));
                check(!m.layeredSlotStack().some(entry=>entry.kind==='talking'),'speech slot remained after voice ended');
                results.push({synchronousStateEventSpeech:playback,ownershipRetained:true});
            }finally{window.removeEventListener('pngtuber-layered-state-changed',onState);m.dispose();}
        }
        for(const policy of ['persistent','remaining','expired']){
            m=await create('/fixture');m.config.state_priority='talking';const shared=m.layeredStateIndex;
            m.layeredMetadata.reviewed_actions.groups.idle=[shared];m.layeredMetadata.reviewed_actions.groups.happy=[shared];
            m.setEmotion('happy',{durationMs:policy==='persistent'?0:policy==='remaining'?5000:150});const deadline=m._reviewedReturnDeadline;
            m.setSpeaking(true);await wait(()=>m.layeredStateIndex===${talking});
            if(policy==='expired')await wait(()=>performance.now()>deadline+30);
            m.setSpeaking(false);await wait(()=>m.layeredStateIndex===shared&&!m.hasPendingReviewedAction());
            if(policy==='expired')check(m.currentEmotion===null&&m.activeLayeredEmotionIndex===null,'expired shared home retained emotion identity');
            else{
                check(m.currentEmotion==='happy'&&m.activeLayeredEmotionIndex===shared,'shared idle home lost valid emotion identity');
                check(m._reviewedReturnDeadline===deadline&&m._reviewedHoldLast===(policy==='persistent'),'shared home return policy changed');
                m.config.state_priority='emotion';m.setSpeaking(true);check(m.layeredStateIndex===shared,'restored identity did not participate in speech arbitration');m.setSpeaking(false);
            }
            results.push({sharedIdleEmotionHome:policy,identityCorrect:true});m.dispose();
        }
        for(const newer of ['none','emotion','action']){
            m=await create('/fixture');m.config.state_priority='talking';m.layeredMetadata.reviewed_actions.groups.angry=[${b}];
            const track=m.layeredMetadata.tracked_animations[${talking}],scale=2000/track.duration_ms;
            track.playback='once';track.duration_ms=2000;for(const frame of track.frames){frame.time_ms=Math.round(frame.time_ms*scale);frame.duration_ms=Math.round(frame.duration_ms*scale);}
            m.playLayeredAnimation(${talking}+1,{force:true,returnToDefaultAfterMs:500});await wait(()=>m.layeredStateIndex===${talking});
            const body=m._trackedPlayback,clock=m.layeredAnimationStart,prepare=m.prepareReviewedEntry.bind(m);let release,first=true;
            const gate=new Promise(resolve=>release=resolve);m.prepareReviewedEntry=async index=>{const entries=await prepare(index);if(index===${a}&&first){first=false;await gate;}return entries;};
            m.setEmotion('happy',{durationMs:0});await wait(()=>m._reviewedPreparingRequest?.options?.emotion==='happy');
            if(newer==='emotion')m.setEmotion('angry',{durationMs:0});if(newer==='action')m.playLayeredAnimation(${b}+1,{returnToDefaultAfterMs:0});
            m.setSpeaking(true);const pending=m.pendingEmotion;
            check(newer==='action'?!pending:pending?.name===(newer==='emotion'?'angry':'happy'),'same-track speech selected an obsolete emotion');
            check(!m._reviewedPreparing,'superseded emotion decode is still active');release();await new Promise(resolve=>setTimeout(resolve,30));
            check(m.pendingEmotion===pending,'late decode replaced the accepted emotion');check(m._trackedPlayback===body&&m.layeredAnimationStart===clock,'same-track arbitration restarted the body');
            check(body.reviewedSlot?.kind==='talking'&&m._reviewedReturnDeadline===null,'same-track speech lost its ownership or policy');
            m.setSpeaking(false);await wait(()=>newer==='action'?m.layeredStateIndex===${b}:m.currentEmotion===(newer==='emotion'?'angry':'happy'));
            check(m.currentEmotion!=='happy'||newer==='none','superseded happy emotion replayed');results.push({sameTrackPendingEmotion:newer,latestRequestRetained:true,clockPreserved:true});m.dispose();
        }
        for(const policy of ['idle','persistent','expired']){
            m=await create('/fixture');m.config.state_priority='talking';const initial=m.layeredStateIndex;
            if(policy!=='idle'){m.setEmotion('happy',{durationMs:policy==='persistent'?0:500});await wait(()=>m.layeredStateIndex===${a});}
            const home=m.layeredStateIndex,deadline=m._reviewedReturnDeadline;m.setSpeaking(true);await wait(()=>m.layeredStateIndex===${talking});
            const body=m._trackedPlayback,clock=m.layeredAnimationStart,prepare=m.prepareReviewedEntry.bind(m);let release,first=true;
            const gate=new Promise(resolve=>release=resolve);m.prepareReviewedEntry=async index=>{const entries=await prepare(index);if(index===home&&first){first=false;await gate;}return entries;};
            m.setSpeaking(false);await wait(()=>m._reviewedPreparingRequest?.options?.source==='slot-home');m.setSpeaking(true);release();await new Promise(resolve=>setTimeout(resolve,30));
            check(m.layeredStateIndex===${talking}&&m._trackedPlayback===body&&m.layeredAnimationStart===clock,'home decode displaced restarted speech');
            check(m.layeredSlotHomeIndex===home,'restarted speech overwrote the pending home');
            if(policy==='expired')await wait(()=>performance.now()>deadline+30);
            m.setSpeaking(false);await wait(()=>m.layeredStateIndex===(policy==='persistent'?home:initial)&&!m.hasPendingReviewedAction());
            check(m.currentEmotion===(policy==='persistent'?'happy':null),'home restoration kept the wrong emotion identity');
            results.push({backToBackSpeechHome:policy,clockAndHomePreserved:true});m.dispose();
        }
        for(const expiry of ['natural-once','deadline-once','deadline-loop','shared-idle-deadline','queued-control']){
            m=await create('/fixture');m.config.state_priority='emotion';
            const emotionIndex=expiry==='shared-idle-deadline'?m.layeredStateIndex:${a};
            m.layeredMetadata.reviewed_actions.groups.happy=[emotionIndex];
            m.layeredMetadata.tracked_animations[emotionIndex].playback=expiry==='deadline-loop'||expiry==='shared-idle-deadline'?'loop':'once';
            m.layeredMetadata.tracked_animations[${b}].playback='loop';
            m.setEmotion('happy',expiry.includes('deadline')?{durationMs:150}:{});
            await wait(()=>m.currentEmotion==='happy'&&m.layeredStateIndex===emotionIndex);m.setSpeaking(true);
            check(m.layeredStateIndex===emotionIndex&&!m.layeredSlotStack().some(slot=>slot.kind==='talking'),'emotion priority did not retain the finite emotion');
            if(expiry==='queued-control')m.playLayeredAnimation(${b}+1);
            await wait(()=>m.layeredStateIndex===(expiry==='queued-control'?${b}:${talking}));
            check(m.isSpeaking,'speech ended before the expiry assertion');
            if(expiry!=='queued-control'){
                check(m.currentEmotion===null&&m.activeLayeredEmotionIndex===null,'expired emotion identity remained');
                const slot=m.layeredSlotStack().at(-1);
                check(slot?.kind==='talking'&&m._trackedPlayback.reviewedSlot===slot,'ongoing speech did not regain playback ownership');
            }
            results.push({emotionPriorityExpiry:expiry,speechReconciled:true,queuedActionRetained:true});m.dispose();
        }
        for(const playback of ['once','loop'])for(const expiry of ['natural','deadline'])await withPlaybackClock(async clock=>{
            m=await create('/fixture');m.config.state_priority='emotion';
            const shared=m.layeredStateIndex;m.layeredMetadata.state_catalog.find(row=>row.state_index===shared).name='click';
            m.layeredMetadata.tracked_animations[${a}].playback='once';
            m.setEmotion('happy',expiry==='deadline'?{durationMs:150}:{});await wait(()=>m.layeredStateIndex===${a});
            m.layeredMetadata.tracked_animations[shared].playback=playback;m.setSpeaking(true);
            m.handleClick({target:null,preventDefault(){},stopPropagation(){}});
            if(expiry==='deadline'){clock.set(m._reviewedReturnDeadline+1);m.reviewedPlaybackTick(clock.now());}else await clock.complete(m);
            await wait(()=>m.layeredStateIndex===shared&&m._trackedPlayback.reviewedSlot?.kind==='click');
            const body=m._trackedPlayback,start=m.layeredAnimationStart,slot=body.reviewedSlot;
            // Wall-clock scheduling can stall while controlled playback remains unexpired.
            await new Promise(resolve=>setTimeout(resolve,${Number(process.env.NEKO_TEST_SCHEDULING_DELAY_MS || 450)}));
            clock.set(start+body.data.duration_ms/2);m.drawLayeredState('idle',clock.now());
            check(m.isSpeaking&&m._trackedPlayback===body&&body.reviewedSlot===slot&&m.layeredAnimationStart===start,'speech stole the shared click before completion');
            await clock.complete(m);
            await wait(()=>m.layeredStateIndex===${talking}&&m._trackedPlayback.reviewedSlot?.kind==='talking');
            check(!m.layeredSlotStack().some(item=>item.kind==='click'),'completed shared click still owns a slot');
            m.setSpeaking(false);await wait(()=>m.layeredStateIndex===shared&&!m.layeredSlotStack().length);
            results.push({sharedIdleClick:playback,emotionExpiry:expiry,clockPreserved:true,speechResumedAfterRelease:true});m.dispose();
        });
        for(const shared of [false,true])for(const policy of ['persistent','remaining','expired'])for(const ending of ['restore','clear'])await withPlaybackClock(async clock=>{
            m=await create('/fixture');m.config.state_priority='emotion';
            const idle=m.layeredStateIndex,click=shared?idle:${b};m.layeredMetadata.state_catalog.find(row=>row.state_index===click).name='click';
            m.layeredMetadata.tracked_animations[${a}].playback=m.layeredMetadata.tracked_animations[click].playback='loop';
            m.setEmotion('happy',{durationMs:policy==='persistent'?0:policy==='remaining'?5000:150});await wait(()=>m.currentEmotion==='happy'&&m.layeredStateIndex===${a});
            const deadline=m._reviewedReturnDeadline;m.setSpeaking(true);m.handleClick({target:null,preventDefault(){},stopPropagation(){}});
            await wait(()=>m.layeredStateIndex===click&&m._trackedPlayback.reviewedSlot?.kind==='click');const body=m._trackedPlayback,start=m.layeredAnimationStart;
            check(m.currentEmotion==='happy'&&m.activeLayeredEmotionIndex===${a},'live home identity was cleared on click commit');
            clock.set(start+100);if(ending==='clear')m.clearEmotion();
            check(m._trackedPlayback===body&&m.layeredAnimationStart===start&&body.reviewedSlot?.kind==='click','emotion clear stole the transient playback');
            await clock.complete(m);const retained=ending==='restore'&&policy!=='expired';
            await wait(()=>m.layeredStateIndex===(retained?${a}:${talking}));
            check(m.currentEmotion===(retained?'happy':null)&&m.activeLayeredEmotionIndex===(retained?${a}:null),'home restoration lost or revived emotion identity');
            m.setSpeaking(false);await wait(()=>!m.returnIdleTimer&&!m.hasPendingReviewedAction());m.setSpeaking(true);
            await wait(()=>!m.hasPendingReviewedAction()&&m.layeredStateIndex===(retained?${a}:${talking}));
            check(m.layeredStateIndex===(retained?${a}:${talking}),'the next utterance used a stale home identity');
            if(retained&&deadline){clock.set(deadline+1);m.reviewedPlaybackTick(clock.now());await wait(()=>m.layeredStateIndex===${talking});check(m.currentEmotion===null,'finite home survived its deadline');}
            results.push({homeIdentityAudit:{shared,policy,ending},nextSpeechArbitrationCorrect:true});m.dispose();
        });
        for(const shared of [false,true])await withPlaybackClock(async clock=>{
            m=await create('/fixture');m.config.state_priority='emotion';const click=shared?m.layeredStateIndex:${b};
            m.layeredMetadata.state_catalog.find(row=>row.state_index===click).name='click';m.layeredMetadata.reviewed_actions.groups.angry=[${b}];
            m.layeredMetadata.tracked_animations[${a}].playback=m.layeredMetadata.tracked_animations[click].playback=m.layeredMetadata.tracked_animations[${b}].playback='loop';
            m.setEmotion('happy',{durationMs:0});await wait(()=>m.currentEmotion==='happy');m.setSpeaking(true);m.handleClick({target:null,preventDefault(){},stopPropagation(){}});
            await wait(()=>m._trackedPlayback.reviewedSlot?.kind==='click');clock.set(m.layeredAnimationStart+100);m.setEmotion('angry',{durationMs:0});
            await wait(()=>m.currentEmotion==='angry'&&m.layeredStateIndex===${b});check(!m.layeredSlotStack().length,'new emotion retained the old click');
            m.setSpeaking(false);await wait(()=>!m.returnIdleTimer&&!m.hasPendingReviewedAction());m.setSpeaking(true);
            check(m.currentEmotion==='angry'&&m.layeredStateIndex===${b},'old home displaced the replacement emotion');
            results.push({replacementEmotionAudit:{shared},latestIdentityRetained:true});m.dispose();
        });
        for(const shared of [false,true])for(const playback of ['once','loop'])for(const duration of [0,100,3000])for(const late of [false,true])await withPlaybackClock(async clock=>{
            m=await create('/fixture');m.config.state_priority='talking';
            const home=${a},click=shared?home:${b};m.layeredMetadata.state_catalog.find(row=>row.state_index===click).name='click';
            m.layeredMetadata.tracked_animations[home].playback=shared?playback:'loop';m.layeredMetadata.tracked_animations[click].playback=playback;
            m.setSpeaking(true);await wait(()=>m.layeredStateIndex===${talking}&&!m.hasPendingReviewedAction());
            m.playLayeredAnimation(home+1,{returnToDefaultAfterMs:duration});await wait(()=>m.layeredStateIndex===home&&!m.hasPendingReviewedAction());
            const deadline=m._reviewedReturnDeadline;clock.set(clock.now()+20);m.handleClick({target:null,preventDefault(){},stopPropagation(){}});
            await wait(()=>m._trackedPlayback.reviewedSlot?.kind==='click'&&!m.hasPendingReviewedAction());await clock.complete(m);
            await wait(()=>!m.layeredSlotStack().some(slot=>slot.kind==='click')&&!m.hasPendingReviewedAction());
            const expiredAtRelease=duration>0&&deadline<=clock.now();
            if(shared){check(m.layeredStateIndex===${talking},'shared click did not resume speech');if(!expiredAtRelease)check(m._reviewedSlotHomePolicy?.deadline===deadline&&m._reviewedSlotHomePolicy?.holdLast===(duration===0),'speech dropped the API home policy');else check(m.layeredSlotHomeIndex===0,'expired API home was retained');}
            if(late)clock.set(Math.max(clock.now()+1,deadline==null?clock.now()+3500:deadline+1));
            m.setSpeaking(false);await wait(()=>!m.returnIdleTimer&&!m.hasPendingReviewedAction());
            check(m.layeredStateIndex===(duration&&(late||expiredAtRelease)?0:home),'API home restored an expired or wrong track');
            check(m._reviewedReturnDeadline===(duration&&!late&&!expiredAtRelease?deadline:null),'API home return deadline changed');
            if(!duration)check(m._reviewedHoldLast,'API persistent home lost its hold policy');
            if(duration&&!late&&!expiredAtRelease){clock.set(deadline+1);m.reviewedPlaybackTick(clock.now());await wait(()=>m.layeredStateIndex===0&&!m.hasPendingReviewedAction());}
            results.push({apiHomePolicyAudit:{shared,playback,duration,late},returnPolicyPreserved:true});m.dispose();
        });
        for(const kind of ['click','drag'])for(const playback of ['once','loop'])for(const commit of ['before-stop','before-cleanup','after-cleanup'])await withPlaybackClock(async clock=>{
            m=await create('/fixture');m.config.state_priority='talking';m.layeredMetadata.state_catalog.find(row=>row.state_index===${b}).name=kind;
            m.layeredMetadata.tracked_animations[${b}].playback=playback;m.setSpeaking(true);await wait(()=>m.layeredStateIndex===${talking}&&!m.hasPendingReviewedAction());
            m.setEmotion('happy',{durationMs:0});const pending=m.pendingEmotion,prepare=m.prepareReviewedEntry.bind(m);let finish;
            m.prepareReviewedEntry=index=>index===${b}?new Promise(resolve=>finish=async()=>resolve(await prepare(index))):prepare(index);
            m.setLayeredTransientSlot(kind);
            if(commit==='before-stop'){await finish();await wait(()=>m.layeredStateIndex===${b}&&!m.hasPendingReviewedAction());}
            m.setSpeaking(false);
            if(commit==='before-cleanup'){await finish();await wait(()=>m.layeredStateIndex===${b}&&!m.hasPendingReviewedAction());}
            await wait(()=>!m.returnIdleTimer);
            if(commit==='after-cleanup'){await finish();await wait(()=>m.layeredStateIndex===${b}&&!m.hasPendingReviewedAction());}
            const body=m._trackedPlayback,start=m.layeredAnimationStart,last=body.data.frames.length-1;
            check(body.reviewedSlot?.kind===kind&&m.pendingEmotion===pending,'voice cleanup replaced a committed transient');
            check(m.flushPendingEmotion()===false&&m._trackedPlayback===body&&m.layeredAnimationStart===start,'explicit flush stole an owned transient');
            clock.set(start+body.data.duration_ms-0.001);m.drawLayeredState('idle',clock.now());await wait(()=>body.cache.has(last));m.drawLayeredState('idle',clock.now());clock.set(start+body.data.duration_ms+1);
            if(kind==='click')m.reviewedPlaybackTick(clock.now());else m.clearLayeredTransientSlot(kind);
            await wait(()=>!m.hasPendingReviewedAction());clock.set(clock.now()+1);m.reviewedPlaybackTick(clock.now());
            await wait(()=>m.currentEmotion==='happy'&&m.layeredStateIndex===${a}&&!m.hasPendingReviewedAction());
            results.push({committedTransientAudit:{kind,playback,commit},emotionResumedAfterRelease:true});m.dispose();
        });
        return {results,preview};
    })()`, true);
    assert.equal(results.results.length, 109);diagnostics.log('results', JSON.stringify(results.results));
    fs.writeFileSync(path.join(diagnostics.directory, 'model.png'), Buffer.from(results.preview.split(',')[1], 'base64'));
    fs.writeFileSync(path.join(diagnostics.directory, 'page.png'), (await win.webContents.capturePage()).toPNG());
    diagnostics.assertClean();await finish();
}).catch(error => void finish(error));
