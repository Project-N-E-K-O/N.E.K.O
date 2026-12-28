import assert from 'node:assert/strict';
import vm from 'node:vm';
import {test} from 'node:test';
import testUtils from '../../static/app-part-test-utils.cjs';
import flatDomains from '../helpers/flat-domain-source.cjs';

const { readMigratedPartSource } = testUtils;
const { flatDomainScript } = flatDomains;
let completed = false;
process.on('exit', () => {
    if (!completed) {
        console.error('Screen inspection scenarios did not finish');
        process.exitCode = 1;
    }
});
const code = readMigratedPartSource('static/app/app-screen-inspection.js', { transpile: true, format: 'esm' });
const {handleScreenInspection: run} = await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'));
global.WebSocket = {OPEN:1};
function fixture() {
    const sent=[], captures=[];
    const state={selectedScreenSourceId:null, proactiveVisionEnabled:true};
    const socket={readyState:1,send:s=>sent.push(JSON.parse(s))}; state.socket=socket;
    global.window={appProactive:{isProactiveVisionEnabledNow:()=>state.proactiveVisionEnabled},
        getAvatarScreenPosition:()=>({centerX:.9,centerY:.8,width:.1,height:.2}),
        electronDesktopCapturer:{sourceEnumerationMayPrompt:false,getSources:async()=>[
            {id:'screen:1',name:'Screen'}, {id:'window:2',name:'Chrome'}, {id:'window:3',name:'Music'}],
            captureSourceAsDataUrl:async id=>{captures.push(id);return {success:true,dataUrl:'data:image/png;base64,test'};}}};
    return {state,socket,sent,captures};
}
// Exercise the two existing successful window paths through the same
// overview and explicit simulated click as the live controller.
async function acceptedOverview(f) {
    const request_id = 'a'.repeat(32);
    const oldDocument = global.document;
    const control = 'synthetic';
    window.lanlan_config = {lanlan_name:'Lan'};
    window.nekoTerminalControl = {actionScope:()=>control};
    window.addEventListener = window.removeEventListener = ()=>{};
    window.NekoPowerAsk = {onWindowQuestion:null,word:key=>key,answer:async()=>({ok:true})};
    const label = {style:{},setAttribute(){},remove(){}};
    window.showDecisionPrompt = async ({onShown,onResolve})=>{
        onShown({overlay:{querySelector:()=>({appendChild(){}})}});
        onResolve('yes');
        return 'yes';
    };
    try {
        global.document = {createElement:()=>label};
        await run({operation:'overview',request_id},f.state,f.socket);
        assert.deepEqual(f.sent[0].window_confirmation_numbers,[1,2]);
        window.NekoPowerAsk.onWindowQuestion({task_id:'role-action:test',question_id:'q',question:null,
            action_scope:control,lanlan_name:'Lan',window_confirmation:{window_number:2,window_id:'window:3',
                question:'Synthetic window?',overview_request_id:request_id,expires_in_ms:1000}});
        await Promise.resolve();
        assert.equal(label.textContent,'Music');
        return request_id;
    } finally { global.document = oldDocument; }
}
{
    const f=fixture(); const overview_request_id=await acceptedOverview(f);
    assert.deepEqual(f.captures,['screen:1']); assert.equal(f.sent[0].windows.length,2);
    assert.ok(f.sent[0].avatar_position); assert.equal(f.state.selectedScreenSourceId,null);
    await run({operation:'window',scope:'desktop',window_id:'window:3',request_id:'2',overview_request_id},f.state,f.socket);
    assert.equal(f.captures[1],'window:3'); assert.equal(f.sent[1].title,'Music');
    assert.equal(f.state.selectedScreenSourceId,null); assert.equal(f.sent[1].avatar_position,null);
}
{
    const f=fixture(); f.state.selectedScreenSourceId='window:2';
    await run({operation:'overview',request_id:'1'},f.state,f.socket);
    assert.deepEqual(f.captures,['window:2']); assert.equal(f.sent[0].windows.length,1);
    await run({operation:'window',scope:f.sent[0].scope,window_id:'window:3',request_id:'2'},f.state,f.socket);
    assert.equal(f.sent[1].success,false); assert.equal(f.captures.length,1);
}
{
    const f=fixture(); f.state.proactiveVisionEnabled=false;
    await run({operation:'overview',request_id:'1'},f.state,f.socket);
    assert.equal(f.sent[0].success,false); assert.equal(f.captures.length,0);
}
{
    const f=fixture(); window.electronDesktopCapturer.captureSourceAsDataUrl=async()=>{
        f.state.proactiveVisionEnabled=false; return {success:true,dataUrl:'pixels'};};
    await run({operation:'overview',request_id:'1'},f.state,f.socket);
    assert.equal(f.sent[0].success,false); assert.equal(f.sent[0].data_url,undefined);
}
{
    const f=fixture(); f.state.selectedScreenSourceId='window:2';
    await run({operation:'validate',scope:'desktop',request_id:'1'},f.state,f.socket);
    assert.equal(f.sent[0].success,false);
}
{
    const f=fixture(); window.electronDesktopCapturer.captureSourceAsDataUrl=async()=>({success:false});
    await run({operation:'window',scope:'desktop',window_id:'window:3',request_id:'1'},f.state,f.socket);
    assert.equal(f.sent[0].success,false); assert.equal(f.sent[0].data_url,undefined);
}
{
    const f=fixture(); const replacement={readyState:1,send:()=>assert.fail('replacement socket received old frame')};
    window.electronDesktopCapturer.captureSourceAsDataUrl=async()=>{
        f.state.socket=replacement; return {success:true,dataUrl:'pixels'};};
    await run({operation:'overview',request_id:'old'},f.state,f.socket);
    assert.equal(f.sent.length,0);
}
{
    const f=fixture(); window.prepareRememberedWindowCapture=async()=>({required:true,allowed:false});
    await run({operation:'overview',request_id:'1'},f.state,f.socket);
    assert.equal(f.sent[0].error,'scope_changed'); assert.equal(f.captures.length,0);
}
{
    const f=fixture(); window.prepareRememberedWindowCapture=async()=>({required:true,allowed:true,isCurrent:()=>true});
    await run({operation:'overview',request_id:'1'},f.state,f.socket);
    assert.equal(f.sent[0].error,'scope_changed'); assert.equal(f.captures.length,0);
}
{
    const f=fixture(); f.state.selectedScreenSourceId='window:2'; let current=true;
    window.prepareRememberedWindowCapture=async()=>({required:true,allowed:true,isCurrent:()=>current});
    window.electronDesktopCapturer.captureSourceAsDataUrl=async()=>{current=false;return {success:true,dataUrl:'pixels'};};
    await run({operation:'overview',request_id:'1'},f.state,f.socket);
    assert.equal(f.sent[0].error,'scope_changed'); assert.equal(f.sent[0].data_url,undefined);
}
{
    // The pre-check saw window:2 as "Chrome"; by the second enumeration the ID names another window.
    for (const allows of [false, true]) {
        const f=fixture(); f.state.selectedScreenSourceId='window:2'; const seen=[];
        window.prepareRememberedWindowCapture=async()=>({required:true,allowed:true,isCurrent:()=>true,
            allowsSources:sources=>{seen.push(sources.map(s=>s.id)); return allows;}});
        await run({operation:'overview',request_id:'1'},f.state,f.socket);
        assert.equal(seen.length,1); assert.ok(seen[0].includes('window:2'));
        if (allows) { assert.equal(f.sent[0].success,true); assert.deepEqual(f.captures,['window:2']); }
        else { assert.equal(f.sent[0].error,'scope_changed'); assert.equal(f.captures.length,0); }
    }
}
{
    const f=fixture(); window.electronDesktopCapturer.sourceEnumerationMayPrompt=true;
    // The handler catches what a stub throws: count calls, assert afterwards.
    let enumerated=0; window.electronDesktopCapturer.getSources=async()=>{enumerated++;throw new Error('portal');};
    await run({operation:'window',scope:'desktop',window_id:'window:3',request_id:'1'},f.state,f.socket);
    assert.equal(f.sent[0].success,false);assert.equal(f.captures.length,0);
    assert.equal(enumerated,0,'must not open a portal');
}
{
    const f=fixture(); f.state.selectedScreenSourceId='window:2';
    window.electronDesktopCapturer.getSources=async()=>[{id:'window:3',name:'Music'}];
    await run({operation:'validate',request_id:'scope'},f.state,f.socket);
    await run({operation:'window',scope:f.sent[0].scope,window_id:'window:2',request_id:'1'},f.state,f.socket);
    assert.equal(f.sent[1].error,'window_unavailable'); assert.equal(f.captures.length,0);
}
{
    const f=fixture(); window.isNekoHomeTutorialProactiveSuppressed=()=>true;
    await run({operation:'overview',request_id:'1'},f.state,f.socket);
    assert.equal(f.sent[0].error,'disabled'); assert.equal(f.captures.length,0);
}
{
    const f=fixture(); let paused=false,drawn=false;
    const track={id:'browser-tab',getSettings:()=>({displaySurface:'browser'}),stop:()=>assert.fail('shared track stopped')};
    f.state.screenCaptureStream={active:true,getVideoTracks:()=>[track]};
    const video={videoWidth:2048,videoHeight:1200,play:async()=>{},pause:()=>{paused=true;}};
    const canvas={getContext:()=>({drawImage:()=>{drawn=true;}}),toDataURL:()=> 'data:image/png;base64,stream'};
    global.document={createElement:name=>name==='video'?video:canvas};
    await run({operation:'overview',request_id:'1'},f.state,f.socket);
    assert.equal(f.sent[0].success,true);assert.match(f.sent[0].scope,/^stream:/);
    assert.equal(f.sent[0].avatar_position,null);assert.deepEqual(f.sent[0].windows,[]);
    assert.equal(canvas.width,2048);assert.equal(canvas.height,1200);assert.ok(paused&&drawn);assert.equal(video.srcObject,null);
    assert.equal(f.captures.length,0);
}
{
    const f=fixture(); f.state.selectedScreenSourceId='screen:1';
    window.electronDesktopCapturer.captureSourceAsDataUrl=async()=>{
        f.state.selectedScreenSourceId='window:2';return {success:true,dataUrl:'pixels'};};
    await run({operation:'overview',request_id:'1'},f.state,f.socket);
    assert.equal(f.sent[0].error,'scope_changed');assert.equal(f.sent[0].data_url,undefined);
}
{
    const f=fixture(); window.electronDesktopCapturer.captureSourceAsDataUrl=async()=>({success:true,dataUrl:'x'.repeat(12*1024*1024+1)});
    await run({operation:'overview',request_id:'large'},f.state,f.socket);
    assert.equal(f.sent[0].error,'invalid_image');assert.equal(f.sent[0].data_url,undefined);
}
for (const fits of [true, false]) {
    // A lossless 5K frame over the transport ceiling is re-encoded as JPEG
    // (halving the size per step) rather than failing outright.
    const f=fixture(); const huge='data:image/png;base64,'+'p'.repeat(12*1024*1024);
    const track={id:'monitor',getSettings:()=>({displaySurface:'monitor'}),stop(){}};
    f.state.screenCaptureStream={active:true,getVideoTracks:()=>[track]};
    const video={videoWidth:5120,videoHeight:2880,play:async()=>{},pause(){}};
    const sizes=[];
    global.Image=class{set src(v){this.naturalWidth=5120;this.naturalHeight=2880;queueMicrotask(()=>this.onload());}};
    const painted=[];
    global.document={createElement:name=>name==='video'?video:{
        getContext:()=>({
            set fillStyle(v){painted.push(['fill',v]);},
            fillRect(){painted.push(['rect']);},
            drawImage(){painted.push(['draw']);},
        }),
        toDataURL(type){
            if(type!=='image/jpeg')return huge;
            sizes.push([this.width,this.height]);
            return fits&&this.width<=2560?'data:image/jpeg;base64,small':huge;
        }}};
    await run({operation:'overview',request_id:'5k'},f.state,f.socket);
    delete global.Image;
    if(fits){
        assert.equal(f.sent[0].success,true);assert.equal(f.sent[0].data_url,'data:image/jpeg;base64,small');
        assert.deepEqual(sizes,[[5120,2880],[2560,1440]]);
        // JPEG has no alpha: white under the frame, as the backend decode does.
        const fill=painted.findIndex(entry=>entry[0]==='fill');
        assert.ok(fill>=0);assert.deepEqual(painted.slice(fill,fill+3),[['fill','#fff'],['rect'],['draw']]);
    }else{
        assert.equal(f.sent[0].error,'invalid_image');assert.equal(f.sent[0].data_url,undefined);
        assert.equal(sizes.length,3);
    }
}
{
    // An 8K lossless frame under the size ceiling but over the backend's
    // 25-megapixel limit is halved first instead of failing in the backend.
    const f=fixture();
    const header=Buffer.alloc(24);
    Buffer.from([0x89,0x50,0x4e,0x47,0x0d,0x0a,0x1a,0x0a]).copy(header,0);
    header.writeUInt32BE(13,8); header.write('IHDR',12,'latin1');
    header.writeUInt32BE(7680,16); header.writeUInt32BE(4320,20);
    const eightK='data:image/png;base64,'+header.toString('base64')+'AAAA';
    const track={id:'monitor',getSettings:()=>({displaySurface:'monitor'}),stop(){}};
    f.state.screenCaptureStream={active:true,getVideoTracks:()=>[track]};
    const video={videoWidth:7680,videoHeight:4320,play:async()=>{},pause(){}};
    const sizes=[];
    global.Image=class{set src(v){this.naturalWidth=7680;this.naturalHeight=4320;queueMicrotask(()=>this.onload());}};
    global.document={createElement:name=>name==='video'?video:{
        getContext:()=>({fillRect(){},drawImage(){}}),
        toDataURL(type){
            if(type!=='image/jpeg')return eightK;
            sizes.push([this.width,this.height]);
            return 'data:image/jpeg;base64,fits';
        }}};
    await run({operation:'overview',request_id:'8k'},f.state,f.socket);
    delete global.Image;
    assert.equal(f.sent[0].success,true);assert.equal(f.sent[0].data_url,'data:image/jpeg;base64,fits');
    assert.deepEqual(sizes,[[3840,2160]]);
}
for (const [width,height,iccBytes] of [[7680,4320,0],[1920,1080,0],[7680,4320,80000],[1920,1080,80000]]) {
    // The same for an 8K JPEG (the desktop shell's native frames), read from
    // its SOF segment past an EXIF one; a 1080p JPEG is never decoded. Past a
    // large ICC profile the SOF is out of reach: the frame is decoded to
    // measure it, and goes out unchanged when it fits.
    const f=fixture(); delete window.electronDesktopCapturer;
    const app2=[];
    for (let left=iccBytes; left>0; left-=40000) {
        const segment=Buffer.alloc(4+40000); segment.writeUInt16BE(0xffe2,0); segment.writeUInt16BE(40002,2);
        app2.push(segment);
    }
    const exif=Buffer.concat([(()=>{const b=Buffer.alloc(4+300); b.writeUInt16BE(0xffe1,0); b.writeUInt16BE(302,2); return b;})(),...app2]);
    const sof=Buffer.from([0xff,0xc0,0,17,8,height>>8,height&255,width>>8,width&255,3]);
    const jpeg='data:image/jpeg;base64,'+Buffer.concat([Buffer.from([0xff,0xd8]),exif,sof,Buffer.alloc(20)]).toString('base64');
    window.appScreen={fetchBackendScreenshot:async()=>({dataUrl:jpeg})};
    const sizes=[]; let decoded=0;
    global.Image=class{set src(v){decoded++;this.naturalWidth=width;this.naturalHeight=height;queueMicrotask(()=>this.onload());}};
    global.document={createElement:()=>({
        getContext:()=>({fillRect(){},drawImage(){}}),
        toDataURL(type){sizes.push([this.width,this.height]);return 'data:image/jpeg;base64,fits';}})};
    try { await run({operation:'overview',request_id:'8k-jpeg'},f.state,f.socket); }
    finally { delete window.appScreen; delete global.Image; }
    assert.equal(f.sent[0].success,true);
    if(width===7680){
        assert.equal(f.sent[0].data_url,'data:image/jpeg;base64,fits');
        assert.deepEqual(sizes,[[3840,2160]]);
    }else{
        assert.equal(f.sent[0].data_url,jpeg);assert.equal(decoded,iccBytes?1:0);assert.deepEqual(sizes,[]);
    }
}
// Legacy Linux bridges must use the shared portal-risk inference.
{
    const f=fixture(); delete window.electronDesktopCapturer.sourceEnumerationMayPrompt;
    const helpers = flatDomainScript('static/app/desktop-capture-provider.js');
    const savedNavigator=Object.getOwnPropertyDescriptor(globalThis,'navigator');
    Object.defineProperty(globalThis,'navigator',{configurable:true,value:{userAgent:'Linux'}});
    try {
        (0,eval)(helpers);
        const forbidden=[];
        window.electronDesktopCapturer.getSources=async()=>{forbidden.push('legacy portal enumeration');throw new Error('x');};
        window.electronDesktopCapturer.captureSourceAsDataUrl=async()=>{forbidden.push('legacy portal capture');throw new Error('x');};
        window.appProactive.captureProactiveChatScreenshotWithSource=async()=>{forbidden.push('portal fallback');throw new Error('x');};
        await run({operation:'overview',request_id:'legacy-linux'},f.state,f.socket);
        assert.equal(f.sent[0].success,false);
        assert.deepEqual(forbidden,[]);
    } finally {
        if(savedNavigator) Object.defineProperty(globalThis,'navigator',savedNavigator);
        else delete globalThis.navigator;
    }
}
// A restricted browser stream must win over a stale selected monitor ID.
{
    const f=fixture(); f.state.selectedScreenSourceId='screen:1';
    const track={id:'restricted',getSettings:()=>({displaySurface:'browser'})};
    f.state.screenCaptureStream={active:true,getVideoTracks:()=>[track]};
    const video={videoWidth:64,videoHeight:64,play:async()=>{},pause(){}};
    global.document={createElement:name=>name==='video'?video:{getContext:()=>({drawImage(){}}),toDataURL:()=> 'stream-pixels'}};
    await run({operation:'overview',request_id:'restricted'},f.state,f.socket);
    assert.equal(f.sent[0].data_url,'stream-pixels');assert.deepEqual(f.captures,[]);
    assert.deepEqual(f.sent[0].windows,[]);
}
// A picker-selected monitor stream must override a stale selected screen ID.
{
    const f=fixture(); f.state.selectedScreenSourceId='screen:1';
    window.electronDesktopCapturer.sourceEnumerationMayPrompt=true;
    const track={id:'picker-monitor',getSettings:()=>({displaySurface:'monitor'})};
    f.state.screenCaptureStream={active:true,getVideoTracks:()=>[track]};
    const video={videoWidth:1280,videoHeight:720,play:async()=>{},pause(){}};
    global.document={createElement:name=>name==='video'?video:{getContext:()=>({drawImage(){}}),toDataURL:()=> 'picker-monitor-pixels'}};
    window.electronDesktopCapturer.captureSourceAsDataUrl=async id=>{
        f.captures.push(id); return {success:true,dataUrl:'stale-native-pixels'};
    };
    await run({operation:'overview',request_id:'picker-monitor'},f.state,f.socket);
    assert.equal(f.sent[0].success,true);
    assert.equal(f.sent[0].data_url,'picker-monitor-pixels');
    assert.match(f.sent[0].scope,/^stream:/);
    assert.deepEqual(f.captures,[]);
}
// Unnamed monitor streams have different scopes, even when track IDs are reused.
{
    const f=fixture();
    const track={id:'same',getSettings:()=>({displaySurface:'monitor'})};
    const stream=()=>({active:true,getVideoTracks:()=>[track]});
    f.state.screenCaptureStream=stream();
    await run({operation:'validate',request_id:'before'},f.state,f.socket);
    f.state.screenCaptureStream=stream();
    await run({operation:'validate',request_id:'after',scope:f.sent[0].scope},f.state,f.socket);
    assert.equal(f.sent[1].error,'scope_changed');
}
// "Share this tab instead": same stream and track, another tab. The switch
// (capturehandlechange, or a new deviceId) voids the former tab's scope.
for (const signal of ['capturehandlechange','deviceId']) {
    const f=fixture(); const listeners={}; let device='tab-a';
    const track={id:'tab',getSettings:()=>({displaySurface:'browser',deviceId:device}),
        addEventListener:(type,fn)=>{listeners[type]=fn;}};
    f.state.screenCaptureStream={active:true,getVideoTracks:()=>[track]};
    await run({operation:'validate',request_id:'before'},f.state,f.socket);
    await run({operation:'validate',request_id:'same',scope:f.sent[0].scope},f.state,f.socket);
    assert.equal(f.sent[1].success,true);
    if(signal==='capturehandlechange'){
        // The backend is told at once: it may hold the former tab's evidence.
        listeners.capturehandlechange();
        assert.deepEqual(f.sent[2],{action:'proactive_vision_invalidate'});
        f.sent.splice(2,1);
    }else device='tab-b';
    await run({operation:'validate',request_id:'after',scope:f.sent[0].scope},f.state,f.socket);
    assert.equal(f.sent[2].error,'scope_changed');
}
// Replacing the picker stream during capture invalidates the original stream scope.
{
    const f=fixture(); f.state.selectedScreenSourceId='screen:1';
    const track={id:'monitor',getSettings:()=>({displaySurface:'monitor'})};
    f.state.screenCaptureStream={active:true,getVideoTracks:()=>[track]};
    const video={videoWidth:64,videoHeight:64,play:async()=>{
        f.state.screenCaptureStream={active:true,getVideoTracks:()=>[track]};
    },pause(){}};
    global.document={createElement:name=>name==='video'?video:{getContext:()=>({drawImage(){}}),toDataURL:()=> 'old-pixels'}};
    let staleCaptures=0;
    window.electronDesktopCapturer.captureSourceAsDataUrl=async()=>{staleCaptures++;throw new Error('stale screen:1');};
    await run({operation:'overview',request_id:'replace-stream'},f.state,f.socket);
    assert.equal(f.sent[0].error,'scope_changed');assert.equal(f.sent[0].data_url,undefined);
    assert.equal(staleCaptures,0,'must not capture stale screen:1');
    assert.deepEqual(f.captures,[]);
}
// A proven window stream can be reused without native capture or a new picker.
for (const bound of [true,false]) {
    const f=fixture(); f.state.selectedScreenSourceId='window:2';
    window.electronDesktopCapturer.sourceEnumerationMayPrompt=true;
    const track={id:'window',getSettings:()=>({displaySurface:'window'})};
    f.state.screenCaptureStream={active:true,getVideoTracks:()=>[track]};
    window.getScreenCaptureStreamSourceId=()=>bound?'window:2':undefined;
    const video={videoWidth:64,videoHeight:64,play:async()=>{},pause(){}};
    global.document={createElement:name=>name==='video'?video:{getContext:()=>({drawImage(){}}),toDataURL:()=> 'window-pixels'}};
    await run({operation:'overview',request_id:'bound-stream'},f.state,f.socket);
    assert.equal(f.sent[0].success,bound);assert.deepEqual(f.captures,[]);
}
// A blocked video play has a deadline, detaches the video, and ignores late completion.
{
    const f=fixture(); let resume, paused=false, drawn=false;
    const track={id:'slow',getSettings:()=>({displaySurface:'browser'})};
    f.state.screenCaptureStream={active:true,getVideoTracks:()=>[track]};
    const video={videoWidth:64,videoHeight:64,play:()=>new Promise(resolve=>{resume=resolve;}),pause(){paused=true;}};
    global.document={createElement:name=>name==='video'?video:{getContext:()=>({drawImage(){drawn=true;}})}};
    const realSetTimeout=globalThis.setTimeout;
    globalThis.setTimeout=(callback)=>realSetTimeout(callback,10);
    try { await run({operation:'overview',request_id:'slow'},f.state,f.socket); }
    finally { globalThis.setTimeout=realSetTimeout; }
    assert.equal(f.sent[0].error,'timeout');assert.ok(paused);assert.equal(video.srcObject,null);
    resume();await Promise.resolve();assert.equal(drawn,false);assert.equal(f.sent.length,1);
}
console.log('Frontend: 25 scenarios passed');
console.log('Frontend permission regression scenarios passed');

// Main-chat reads pass the same two gates as proactive screenshots.
{
    const f=fixture(); f.state.proactiveVisionChatEnabled=false;
    await run({operation:'overview',request_id:'switch-off'},f.state,f.socket);
    assert.equal(f.sent[0].error,'disabled'); assert.equal(f.captures.length,0);
}
{
    const f=fixture(); const saved=globalThis.localStorage;
    globalThis.localStorage={getItem:()=>JSON.stringify({proactiveVisionChatEnabled:false})};
    try { await run({operation:'overview',request_id:'saved-switch-off'},f.state,f.socket); }
    finally { if (saved===undefined) delete globalThis.localStorage; else globalThis.localStorage=saved; }
    assert.equal(f.sent[0].error,'disabled'); assert.equal(f.captures.length,0);
}
{
    const f=fixture(); window.appProactive.isVisionConsentHeldNow=()=>false;
    await run({operation:'overview',request_id:'consent'},f.state,f.socket);
    assert.equal(f.sent[0].error,'disabled'); assert.equal(f.captures.length,0);
}
{
    const f=fixture(); window.electronDesktopCapturer.captureSourceAsDataUrl=async id=>{
        f.captures.push(id); f.state.proactiveVisionChatEnabled=false; return {success:true,dataUrl:'pixels'};};
    await run({operation:'overview',request_id:'switch-off-mid'},f.state,f.socket);
    assert.equal(f.sent[0].success,false); assert.equal(f.sent[0].data_url,undefined);
}
// The self-UI mask runs on every frame before it is sent.
{
    const f=fixture(); const hints=[], contexts=[];
    window.appCaptureMask={beginMaskSession:hint=>{hints.push(hint);return {id:hints.length};},
        maskFrameForModel:async(dataUrl,ctx,session)=>{contexts.push([ctx,session]);return dataUrl+'#masked';}};
    try {
        const overview_request_id=await acceptedOverview(f);
        await run({operation:'window',scope:f.sent[0].scope,window_id:'window:3',request_id:'masked-window',overview_request_id},f.state,f.socket);
    } finally { delete window.appCaptureMask; }
    assert.equal(f.sent[0].data_url,'data:image/png;base64,test#masked');
    assert.equal(f.sent[1].data_url,'data:image/png;base64,test#masked');
    assert.deepEqual(hints.map(h=>h.sourceId),['screen:1','window:3']);
    assert.equal(contexts[0][0].captureType,'screen'); assert.equal(contexts[1][0].captureType,null);
    assert.deepEqual(contexts.map(c=>c[1].id),[1,2]);
}
{
    // Sharing a browser tab (possibly N.E.K.O's own): the mask must get the
    // 'viewport' type proactive chat derives from the stream, or it cannot
    // place the self-UI regions and sends the frame unmasked.
    const f=fixture(); const contexts=[];
    const track={id:'own-tab',getSettings:()=>({displaySurface:'browser'}),stop(){}};
    f.state.screenCaptureStream={active:true,getVideoTracks:()=>[track]};
    const video={videoWidth:1600,videoHeight:900,play:async()=>{},pause(){}};
    global.document={createElement:name=>name==='video'?video:{getContext:()=>({drawImage(){}}),toDataURL:()=> 'data:image/png;base64,tab'}};
    window.detectScreenshotCaptureType=(stream,sourceId)=>
        !sourceId&&stream.getVideoTracks()[0].getSettings().displaySurface==='browser'?'viewport':null;
    const avatarTypes=[]; const position=window.getAvatarScreenPosition;
    window.getAvatarScreenPosition=type=>{avatarTypes.push(type);return position(type);};
    window.appCaptureMask={beginMaskSession:()=>({id:1}),
        maskFrameForModel:async(dataUrl,ctx)=>{contexts.push(ctx);return dataUrl+'#masked';}};
    try { await run({operation:'overview',request_id:'tab'},f.state,f.socket); }
    finally { delete window.appCaptureMask; delete window.detectScreenshotCaptureType; window.getAvatarScreenPosition=position; }
    assert.equal(f.sent[0].data_url,'data:image/png;base64,tab#masked');
    assert.equal(contexts[0].captureType,'viewport');
    // Any page may be the shared tab: no avatar position from this page.
    assert.deepEqual(avatarTypes,[]); assert.equal(f.sent[0].avatar_position,null);
}
{
    const f=fixture();
    window.appCaptureMask={beginMaskSession:()=>({}),maskFrameForModel:async()=>null};
    try { await run({operation:'overview',request_id:'mask-drop'},f.state,f.socket); }
    finally { delete window.appCaptureMask; }
    assert.equal(f.sent[0].error,'capture_failed'); assert.equal(f.sent[0].data_url,undefined);
}
// Nothing shared and no shell source: the whole-desktop backend screenshot, like proactive chat.
{
    const f=fixture(); delete window.electronDesktopCapturer; let calls=0;
    window.appScreen={fetchBackendScreenshot:async()=>{calls++;return {dataUrl:'data:image/jpeg;base64,backend'};}};
    try { await run({operation:'overview',request_id:'backend'},f.state,f.socket); }
    finally { delete window.appScreen; }
    assert.equal(calls,1); assert.equal(f.sent[0].success,true);
    assert.equal(f.sent[0].data_url,'data:image/jpeg;base64,backend');
    assert.equal(f.sent[0].scope,'desktop'); assert.equal(f.sent[0].source_id,null);
    assert.deepEqual(f.sent[0].windows,[]); assert.ok(f.sent[0].avatar_position);
}
for (const setup of ['restricted', 'remembered', 'window-op', 'empty']) {
    const f=fixture(); delete window.electronDesktopCapturer; let calls=0;
    window.appScreen={fetchBackendScreenshot:async()=>{calls++;return {dataUrl:setup==='empty'?null:'data:image/jpeg;base64,backend'};}};
    if (setup==='restricted') {
        const track={id:'tab',getSettings:()=>({displaySurface:'browser'})};
        f.state.screenCaptureStream={active:true,getVideoTracks:()=>[track]};
        global.document={createElement:name=>name==='video'?{videoWidth:0,videoHeight:0,play:async()=>{},pause(){}}:{}};
    }
    if (setup==='remembered') window.prepareRememberedWindowCapture=async()=>({required:true,allowed:true,isCurrent:()=>true});
    try {
        await run(setup==='window-op'
            ? {operation:'window',scope:'desktop',window_id:'window:3',request_id:setup}
            : {operation:'overview',request_id:setup},f.state,f.socket);
    } finally { delete window.appScreen; delete window.prepareRememberedWindowCapture; }
    assert.equal(f.sent[0].success,false,setup); assert.equal(f.sent[0].data_url,undefined,setup);
    assert.equal(calls,setup==='empty'?1:0,setup);
}
console.log('Frontend gate, mask and backend fallback scenarios passed');

// Load the real source-selection and manual-sharing module for cross-module contracts.
const appScreenCode = flatDomainScript('static/app/app-screen.js');
const providerCode = flatDomainScript('static/app/desktop-capture-provider.js');
function sharingFixture({prompting = false, storage = {}, sources} = {}) {
    const f = fixture();
    const values = new Map(Object.entries(storage));
    const nodes = new Map(['screenButton', 'micButton', 'muteButton', 'stopButton', 'resetSessionButton'].map(id => {
        const classes = new Set();
        return [id, {disabled: true, classList: {
            add: name => classes.add(name), remove: name => classes.delete(name),
            contains: name => classes.has(name), toggle: (name, on) => on ? classes.add(name) : classes.delete(name),
        }}];
    }));
    const document = {
        getElementById: id => nodes.get(id) || null,
        querySelectorAll: () => [], querySelector: () => null,
        createElement: name => name === 'video'
            ? {videoWidth: 640, videoHeight: 480, play: async () => {}, pause() {}}
            : {getContext: () => ({drawImage() {}}), toDataURL: () => 'data:image/png;base64,shared-pixels'},
    };
    const localStorage = {
        getItem: key => values.get(key) ?? null,
        setItem: (key, value) => values.set(key, String(value)),
        removeItem: key => values.delete(key),
    };
    const provider = window.electronDesktopCapturer;
    f.sources = sources || [{id: 'screen:1', name: 'Screen'}, {id: 'window:2', name: 'Editor'}];
    f.enumerations = [];
    provider.sourceEnumerationMayPrompt = prompting;
    provider.getSources = async options => {
        f.enumerations.push(options);
        assert.equal(provider.sourceEnumerationMayPrompt, false, 'inspection must not open a portal');
        return f.sources.filter(source => options.types.includes(source.id.split(':')[0]));
    };
    provider.setSelectedSource = () => {};
    Object.assign(f.state, {screenCaptureStream: null, audioPlayerContext: {state: 'running'},
        isRecording: false, voiceChatActive: true});
    Object.assign(window, {appState: f.state, appConst: {}, appUtils: {isMobile: () => false},
        safeT: (_key, fallback) => fallback, t: key => key, showStatusToast() {},
        addEventListener() {}, dispatchEvent() {}, document});
    const mediaDevices = {
        getUserMedia: async () => assert.fail('unexpected stream acquisition'),
        getDisplayMedia: async () => assert.fail('must not widen capture through a new picker'),
    };
    const context = vm.createContext({window, document, localStorage,
        navigator: {userAgent: prompting ? 'Linux' : 'Windows', mediaDevices},
        console: {log() {}, warn() {}, error: (...args) => f.errors.push(args)},
        CustomEvent: class {}, WebSocket: global.WebSocket,
        setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {}});
    f.errors = [];
    vm.runInContext(providerCode, context, {filename: 'desktop-capture-provider.js'});
    vm.runInContext(appScreenCode, context, {filename: 'app-screen.js'});
    global.document = document;
    return Object.assign(f, {window, provider, mediaDevices, values, nodes});
}
function sharedStream(displaySurface) {
    const track = {readyState: 'live', getSettings: () => ({displaySurface}),
        addEventListener() {},
        stop() { this.readyState = 'ended'; }};
    return {active: true, getVideoTracks: () => [track], getTracks: () => [track]};
}

for (const surface of ['window', 'browser']) {
    await test(`picker fallback cannot inspect the stale native window: ${surface}`, async () => {
        const f = sharingFixture();
        await f.window.selectScreenSource('window:2', 'Editor');
        const stream = sharedStream(surface);
        const acquisitions = [];
        f.mediaDevices.getUserMedia = async options => {
            acquisitions.push(options.video.mandatory.chromeMediaSourceId);
            throw new Error('native capture unavailable');
        };
        let prompts = 0;
        f.mediaDevices.getDisplayMedia = async () => { prompts++; return stream; };
        assert.equal(await f.window.acquireOrReuseCachedStream({allowPrompt: true}), stream);
        assert.deepEqual(acquisitions, ['window:2']);
        assert.equal(prompts, 1);
        assert.equal(f.state.selectedScreenSourceId, 'window:2');
        assert.equal(f.window.getScreenCaptureStreamSourceId(stream), undefined);
        const enumerations = f.enumerations.length;
        for (const operation of ['overview', 'window', 'validate']) {
            await run({operation, window_id: 'window:2', request_id: operation}, f.state, f.socket);
            assert.equal(f.sent.at(-1).error, 'scope_changed');
            assert.equal(f.sent.at(-1).data_url, undefined);
            assert.equal(f.sent.at(-1).windows, undefined);
        }
        assert.deepEqual(f.captures, [], 'inspection must not capture the formerly selected window');
        assert.equal(f.enumerations.length, enumerations, 'inspection does not enumerate stale sources');
        assert.equal(prompts, 1, 'inspection does not prompt for another source');
        assert.equal(f.state.screenCaptureStream, stream);
        assert.equal(stream.getVideoTracks()[0].readyState, 'live');
    });
}

await test('picker monitor stream overrides a stale selected monitor ID', async () => {
    const f = sharingFixture();
    await f.window.selectScreenSource('screen:1', 'Original monitor');
    const stream = sharedStream('monitor');
    const acquisitions = [];
    f.mediaDevices.getUserMedia = async options => {
        acquisitions.push(options.video.mandatory.chromeMediaSourceId);
        throw new Error('native capture unavailable');
    };
    let prompts = 0;
    f.mediaDevices.getDisplayMedia = async () => { prompts++; return stream; };
    assert.equal(await f.window.acquireOrReuseCachedStream({allowPrompt: true}), stream);
    assert.deepEqual(acquisitions, ['screen:1']);
    assert.equal(prompts, 1);
    assert.equal(f.state.selectedScreenSourceId, 'screen:1');
    assert.equal(f.window.getScreenCaptureStreamSourceId(stream), undefined);

    await run({operation: 'overview', request_id: 'picker-monitor'}, f.state, f.socket);
    const reply = f.sent.at(-1);
    assert.equal(reply.success, true);
    assert.equal(reply.data_url, 'data:image/png;base64,shared-pixels');
    assert.equal(reply.title, 'Shared screen');
    assert.match(reply.scope, /^stream:/);
    assert.equal(reply.source_id, reply.scope);
    assert.deepEqual(f.captures, [], 'must use the actual picker stream, not stale screen:1');
    assert.equal(stream.getVideoTracks()[0].readyState, 'live');
});
// Reading a cached picker stream renews its idle deadline, as the screenshot
// and proactive paths do, so a reply's crop after the overview still finds it.
await test('reading a cached picker stream renews its idle deadline', async () => {
    const f = sharingFixture();
    const stream = sharedStream('monitor');
    f.mediaDevices.getUserMedia = async () => { throw new Error('native capture unavailable'); };
    f.mediaDevices.getDisplayMedia = async () => stream;
    assert.equal(await f.window.acquireOrReuseCachedStream({allowPrompt: true}), stream);
    for (const operation of ['overview', 'validate']) {
        f.state.screenCaptureStreamLastUsed = 1;
        f.state.screenCaptureStreamIdleTimer = null;
        await run({operation, request_id: operation}, f.state, f.socket);
        assert.equal(f.sent.at(-1).success, true, operation);
        assert.ok(f.state.screenCaptureStreamLastUsed > 1, `${operation} renews the last use`);
        assert.ok(f.state.screenCaptureStreamIdleTimer, `${operation} reschedules the idle check`);
    }
});
await test('a bound native window stream still permits read-only inspection', async () => {
    const f = sharingFixture();
    await f.window.selectScreenSource('window:2', 'Editor');
    const stream = sharedStream('window');
    f.mediaDevices.getUserMedia = async () => stream;
    assert.equal(await f.window.acquireOrReuseCachedStream({allowPrompt: true}), stream);
    assert.equal(f.window.getScreenCaptureStreamSourceId(stream), 'window:2');
    await run({operation: 'overview', request_id: 'bound-native'}, f.state, f.socket);
    assert.equal(f.sent.at(-1).success, true);
    assert.deepEqual(f.captures, ['window:2']);
    assert.equal(f.sent.at(-1).source_id, 'window:2');
    assert.equal(stream.getVideoTracks()[0].readyState, 'live');
});

for (const id of ['window:2', 'screen:1']) {
    await test(`forced reselection invalidates persisted ${id} scopes`, async () => {
        const f = sharingFixture();
        await f.window.selectScreenSource(id, 'Original');
        await run({operation: 'overview', request_id: 'before'}, f.state, f.socket);
        const scope = f.sent.at(-1).scope;
        assert.equal(f.sent.at(-1).success, true);
        await run({operation: 'validate', scope, request_id: 'unchanged'}, f.state, f.socket);
        assert.equal(f.sent.at(-1).success, true, 'an unchanged selection remains valid');
        await f.window.selectScreenSource(id, 'Replacement', undefined, undefined, {force: true});
        const captures = f.captures.length;
        for (const operation of ['validate', 'window']) {
            await run({operation, scope, window_id: 'window:2', request_id: operation}, f.state, f.socket);
            assert.equal(f.sent.at(-1).error, 'scope_changed', 'old pixels must not survive a same-ID source switch');
            assert.equal(f.sent.at(-1).data_url, undefined);
        }
        assert.equal(f.captures.length, captures);
        await run({operation: 'overview', request_id: 'fresh'}, f.state, f.socket);
        assert.equal(f.sent.at(-1).success, true);
        assert.notEqual(f.sent.at(-1).scope, scope);
    });
}
await test('forced same-ID selection rejects a native frame already in flight', async () => {
    const f = sharingFixture();
    await f.window.selectScreenSource('window:2', 'Editor');
    let release, started;
    const capturing = new Promise(resolve => { started = resolve; });
    f.provider.captureSourceAsDataUrl = () => {
        started();
        return new Promise(resolve => { release = resolve; });
    };
    const pending = run({operation: 'overview', request_id: 'pending'}, f.state, f.socket);
    await capturing;
    await f.window.selectScreenSource('window:2', 'Replacement', undefined, undefined, {force: true});
    release({success: true, dataUrl: 'old-pixels'});
    await pending;
    assert.equal(f.sent.at(-1).error, 'scope_changed');
    assert.equal(f.sent.at(-1).data_url, undefined);
});
await test('manual portal sharing binds the authorized window stream for inspection', async () => {
    const f = sharingFixture({prompting: true});
    await f.window.selectScreenSource('window:2', 'Editor');
    const stream = sharedStream('window');
    f.mediaDevices.getUserMedia = async options => {
        assert.equal(options.video.mandatory.chromeMediaSourceId, 'window:2');
        return stream;
    };
    f.state.isRecording = true;
    await f.window.startScreenSharing();
    assert.equal(f.state.screenCaptureStream, stream);
    assert.equal(f.nodes.get('stopButton').disabled, false);
    assert.deepEqual(f.errors, []);
    assert.equal(f.window.getScreenCaptureStreamSourceId(stream), 'window:2');
    await run({operation: 'overview', request_id: 'manual'}, f.state, f.socket);
    assert.equal(f.sent.at(-1).success, true);
    assert.equal(f.sent.at(-1).data_url, 'data:image/png;base64,shared-pixels');
    assert.equal(f.sent.at(-1).source_id, 'window:2', 'source IDs remain separate from versioned scope keys');
    assert.equal(f.sent.at(-1).avatar_position, null);
    assert.deepEqual(f.enumerations, []);
    assert.deepEqual(f.captures, []);
    assert.equal(stream.getVideoTracks()[0].readyState, 'live');
});
await test('manual non-remembered fallback binds the actual monitor source', async () => {
    const f = sharingFixture();
    await f.window.selectScreenSource('window:2', 'Editor');
    const stream = sharedStream('monitor');
    const acquired = [];
    f.mediaDevices.getUserMedia = async options => {
        const id = options.video.mandatory.chromeMediaSourceId;
        acquired.push(id);
        if (id === 'window:2') throw new Error('window capture unavailable');
        return stream;
    };
    f.state.isRecording = true;
    await f.window.startScreenSharing();
    assert.deepEqual(acquired, ['window:2', 'screen:1']);
    assert.equal(f.state.selectedScreenSourceId, 'screen:1');
    assert.equal(f.state.screenCaptureStream, stream);
    assert.deepEqual(f.errors, []);
    assert.equal(f.window.getScreenCaptureStreamSourceId(stream), 'screen:1');
});
for (const scenario of [
    {name: 'explicit duplicate title', explicit: true, duplicate: true, remembered: 'editor', allowed: true},
    {name: 'restored duplicate title', explicit: false, duplicate: true, remembered: 'editor', allowed: false},
    {name: 'explicit different remembered title', explicit: true, duplicate: true, remembered: 'music', allowed: false},
    {name: 'restored unique title', explicit: false, duplicate: false, remembered: 'editor', allowed: true},
]) {
    await test(`read-only remembered capture: ${scenario.name}`, async () => {
        const sources = [{id: 'window:2', name: ' Editor '}, {id: 'window:4', name: 'Music'}];
        if (scenario.duplicate) sources.push({id: 'window:3', name: 'editor'});
        const f = sharingFixture({sources, storage: {selectedScreenSourceId: 'window:2',
            screenSourceTitleMatchEnabled: 'true', selectedScreenWindowTitle: scenario.remembered}});
        if (scenario.explicit) await f.window.selectScreenSource('window:2', ' Editor ');
        // A changed remembered title must not inherit permission from an explicit but different title.
        f.values.set('selectedScreenWindowTitle', scenario.remembered);
        const before = [...f.values];
        await run({operation: 'overview', request_id: scenario.name}, f.state, f.socket);
        assert.equal(f.sent.at(-1).success, scenario.allowed);
        assert.equal(f.state.selectedScreenSourceId, 'window:2', 'inspection cannot remap the selected source');
        assert.deepEqual([...f.values], before, 'read-only validation cannot rewrite remembered settings');
        assert.deepEqual(f.captures, scenario.allowed ? ['window:2'] : []);
        if (!scenario.allowed) assert.equal(f.sent.at(-1).error, 'scope_changed');
    });
}
for (const renamed of [false, true]) {
    await test(`real module rechecks the remembered window on the second enumeration: ${renamed ? 'ID reused' : 'unchanged'}`, async () => {
        const sources = [{id: 'window:2', name: 'Editor'}, {id: 'window:4', name: 'Music'}];
        const f = sharingFixture({sources, storage: {selectedScreenSourceId: 'window:2',
            screenSourceTitleMatchEnabled: 'true', selectedScreenWindowTitle: 'editor'}});
        const list = f.provider.getSources;
        let calls = 0;
        f.provider.getSources = async options => {
            const result = await list(options);
            // The pre-check sees "Editor"; by the second list the same ID may name another window.
            return ++calls > 1 && renamed
                ? result.map(source => source.id === 'window:2' ? {...source, name: 'Private'} : source)
                : result;
        };
        await run({operation: 'overview', request_id: 'second-list'}, f.state, f.socket);
        assert.equal(calls, 2);
        if (renamed) {
            assert.equal(f.sent.at(-1).error, 'scope_changed');
            assert.equal(f.sent.at(-1).data_url, undefined);
            assert.deepEqual(f.captures, []);
        } else {
            assert.equal(f.sent.at(-1).success, true);
            assert.deepEqual(f.captures, ['window:2']);
        }
    });
}
// The avatar position is the one when the frame was taken, not after the mask.
{
    const f=fixture(); let where={centerX:.9,centerY:.8,width:.1,height:.2};
    window.getAvatarScreenPosition=()=>where;
    window.appCaptureMask={beginMaskSession:()=>({}),maskFrameForModel:async url=>{
        where={centerX:.1,centerY:.1,width:.1,height:.2}; return url;}};
    try { await run({operation:'overview',request_id:'avatar-moves'},f.state,f.socket); }
    finally { delete window.appCaptureMask; }
    assert.equal(f.sent[0].success,true); assert.equal(f.sent[0].avatar_position.centerX,.9);
}
// A request from a replaced or closing connection is not captured at all.
for (const stale of ['replaced','closing']) {
    const f=fixture();
    if (stale==='replaced') f.state.socket={readyState:1,send:()=>{}}; else f.socket.readyState=2;
    await run({operation:'overview',request_id:stale},f.state,f.socket);
    assert.deepEqual(f.captures,[]); assert.deepEqual(f.sent,[]);
}
// Choosing another native window tells the backend at once, as a shared-tab switch does.
await test('reselecting a native window sends the invalidate notice', async () => {
    const f = sharingFixture({sources: [{id: 'screen:1', name: 'Screen'}, {id: 'window:2', name: 'Editor'},
        {id: 'window:3', name: 'Mail'}]});
    await f.window.selectScreenSource('window:2', 'Editor');
    f.sent.length = 0;
    await f.window.selectScreenSource('window:2', 'Editor');
    assert.deepEqual(f.sent, [], 'the same choice again changes nothing');
    await f.window.selectScreenSource('window:3', 'Mail');
    assert.deepEqual(f.sent.filter(m => m.action === 'proactive_vision_invalidate').length, 1);
    f.sent.length = 0; f.socket.readyState = 3;
    await f.window.selectScreenSource('window:2', 'Editor');
    assert.deepEqual(f.sent, [], 'nothing goes out on a closed connection');
});
// A remembered window found again by its title under a new ID (the program
// restarted) is the same window: no notice, or a proactive round would void
// its own screenshot. A manual reselection still sends one.
await test('remapping the remembered window by title sends no invalidate notice', async () => {
    const f = sharingFixture({storage: {screenSourceTitleMatchEnabled: 'true', selectedScreenWindowTitle: 'Editor'},
        sources: [{id: 'screen:1', name: 'Screen'}, {id: 'window:2', name: 'Editor'}, {id: 'window:3', name: 'Mail'}]});
    await f.window.selectScreenSource('window:2', 'Editor');
    f.sent.length = 0;
    const restarted = [{id: 'screen:1', name: 'Screen'}, {id: 'window:9', name: 'Editor'}, {id: 'window:3', name: 'Mail'}];
    f.window.appScreen.reconcileRememberedWindowSource(restarted);
    assert.equal(f.state.selectedScreenSourceId, 'window:9', 'remapped by title');
    assert.deepEqual(f.sent.filter(m => m.action === 'proactive_vision_invalidate'), []);
    await f.window.selectScreenSource('window:3', 'Mail');
    assert.equal(f.sent.filter(m => m.action === 'proactive_vision_invalidate').length, 1);
});
// A picker stream only cached for proactive vision (no manual share) that
// the browser ends: the backend may hold evidence read from it, so it is told
// at once, as for a shared-tab switch. A stream no longer cached sends nothing.
// A first picker pick (no stream before) can narrow what a screen read
// already took, e.g. the whole-desktop backend fallback: the backend is told
// as soon as the pick arrives. Reusing the cached stream sends nothing.
await test('a picker pick sends the invalidate notice, also with no stream before', async () => {
    const f = sharingFixture();
    const stream = sharedStream('browser');
    f.mediaDevices.getUserMedia = async () => { throw new Error('native capture unavailable'); };
    f.mediaDevices.getDisplayMedia = async () => stream;
    assert.equal(f.state.screenCaptureStream, null);
    f.sent.length = 0;
    assert.equal(await f.window.acquireOrReuseCachedStream({allowPrompt: true}), stream);
    assert.equal(f.sent.filter(m => m.action === 'proactive_vision_invalidate').length, 1);
    f.sent.length = 0;
    assert.equal(await f.window.acquireOrReuseCachedStream({allowPrompt: true}), stream);
    assert.deepEqual(f.sent, [], 'reusing the cached stream is no new pick');
});
await test('a cached-only picker stream that ends sends the invalidate notice', async () => {
    const f = sharingFixture();
    const stream = sharedStream('monitor');
    f.mediaDevices.getUserMedia = async () => { throw new Error('native capture unavailable'); };
    f.mediaDevices.getDisplayMedia = async () => stream;
    assert.equal(await f.window.acquireOrReuseCachedStream({allowPrompt: true}), stream);
    assert.equal(f.state.screenCaptureStream, stream);
    f.sent.length = 0;
    f.window.appScreen.handleScreenCaptureTrackEnded(sharedStream('monitor'));
    assert.deepEqual(f.sent, [], 'an uncached stream ending tells nothing');
    assert.equal(f.state.screenCaptureStream, stream);
    f.window.appScreen.handleScreenCaptureTrackEnded(stream);
    assert.equal(f.state.screenCaptureStream, null);
    assert.equal(f.sent.filter(m => m.action === 'proactive_vision_invalidate').length, 1);
    assert.equal(f.sent.filter(m => m.action === 'screen_share_stopped').length, 0);
});
await test('1B-B1c isolated-partition screen inspection trusts NekoSettingsStore + sharedSwitchRevokedElsewhere over stale localStorage', async () => {
    const prevStorage = global.localStorage;
    try {
        let storeVision = true;
        let revoked = false;
        global.localStorage = {
            getItem: (k) => (k === 'project_neko_settings' ? JSON.stringify({ proactiveVisionChatEnabled: false }) : null),
        };
        const installStoreAndAppSettings = () => {
            window.NekoSettingsStore = {
                get: (k) => (k === 'proactiveVisionChatEnabled' ? storeVision : undefined),
            };
            window.appSettings = {
                sharedSwitchRevokedElsewhere: (k) => k === 'proactiveVisionChatEnabled' && revoked,
            };
            window.appScreen = {
                fetchBackendScreenshot: async () => ({ dataUrl: 'data:image/jpeg;base64,backend-ok' }),
            };
            delete window.electronDesktopCapturer;
        };

        const f = fixture();
        installStoreAndAppSettings();
        f.state.proactiveVisionChatEnabled = true;
        await run({ operation: 'overview', request_id: 'b1c-store-true' }, f.state, f.socket);
        assert.equal(f.sent[0].success, true, 'store=true & !revoked must allow inspection even if isolated localStorage is stale false');

        storeVision = false;
        const fOff = fixture();
        installStoreAndAppSettings();
        fOff.state.proactiveVisionChatEnabled = true;
        await run({ operation: 'overview', request_id: 'b1c-store-false' }, fOff.state, fOff.socket);
        assert.equal(fOff.sent[0].success, false, 'store=false must reject inspection');
        assert.equal(fOff.sent[0].error, 'disabled');

        storeVision = true;
        revoked = true;
        const fRevoked = fixture();
        installStoreAndAppSettings();
        fRevoked.state.proactiveVisionChatEnabled = true;
        await run({ operation: 'overview', request_id: 'b1c-revoked' }, fRevoked.state, fRevoked.socket);
        assert.equal(fRevoked.sent[0].success, false, 'sharedSwitchRevokedElsewhere=true must reject inspection');
        assert.equal(fRevoked.sent[0].error, 'disabled');
    } finally {
        if (prevStorage === undefined) delete global.localStorage; else global.localStorage = prevStorage;
    }
});
completed = true;
