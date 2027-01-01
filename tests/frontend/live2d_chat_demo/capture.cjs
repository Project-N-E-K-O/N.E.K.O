'use strict';
// node tests/frontend/live2d_chat_demo/capture.cjs --script case.json --out <new folder> [--python <venv>] [--model-dir <folder>] [--fps 30|60]
// Defaults to the synthetic host.py. --origin http://127.0.0.1:PORT uses
// an already running, isolated demo server and needs only user inputs.
// Every invocation uses a new browser profile and a fresh output folder.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {parseArgs}=require('node:util');
const {spawn}=require('node:child_process');
const readline=require('node:readline');
const {once}=require('node:events');
const {chromium}=require('playwright');
const {observe}=require('./observe.cjs');
const {screencast,encode}=require('./encode.cjs');
const root=path.resolve(__dirname,'../../..');
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const json=(file,value)=>fs.writeFileSync(file,JSON.stringify(value,null,2)+'\n');
function loopback(value){
  const url=new URL(value);
  assert(url.protocol==='http:' && ['127.0.0.1','localhost','[::1]'].includes(url.hostname) && url.port && !url.username && !url.password && url.pathname==='/' && !url.search && !url.hash,'Use the isolated loopback host only');
  return url.origin;
}
async function service(cfg,out,script){
  if(cfg.origin)return {origin:loopback(cfg.origin),close:async()=>{}};
  const python=cfg.python||process.env.QA_PYTHON;
  const interp=python?['--no-project','--python',python]:['--no-sync'];
  const model=path.resolve(cfg['model-dir']||process.env.NEKO_YUI_DIR||path.join(root,'static/yui-lolita'));
  const proc=spawn('uv',['run','--offline',...interp,'python','-u','-B',path.join(__dirname,'host.py'),
    '--script',script,'--out',path.join(out,'host'),'--model-dir',model,'--port','0'],
    {cwd:root,windowsHide:true,env:{...process.env,PYTHONUTF8:'1'},stdio:['ignore','pipe','pipe']});
  const closed=once(proc,'close');
  const lines=readline.createInterface({input:proc.stdout});
  proc.stderr.on('data',b=>{if(process.env.QA_DEBUG)process.stderr.write(b)});
  const ready=new Promise((resolve,reject)=>{
    lines.on('line',s=>{
      if(!s.startsWith('READY '))return;
      try{resolve(loopback(JSON.parse(s.slice(6)).origin));}catch(e){reject(e);}
    });
    closed.then(([status])=>reject(Error('Host exited ('+status+') before READY')),reject);
  });
  const timer=AbortSignal.timeout(90000);
  let origin;
  try{origin=await Promise.race([ready,new Promise((_,reject)=>timer.addEventListener('abort',()=>reject(Error('Host startup timeout'))))]);}
  catch(e){if(proc.exitCode===null)proc.kill();throw e;}
  return {origin,async close(){
    if(proc.exitCode!==null)return;
    await fetch(origin+'/__qa/stop',{method:'POST',headers:{Connection:'close'},signal:AbortSignal.timeout(4000)}).then(r=>r.text()).catch(()=>{});
    let timeout;
    try{await Promise.race([closed,new Promise(resolve=>{timeout=setTimeout(resolve,8000)})]);}
    finally{clearTimeout(timeout);if(proc.exitCode===null)proc.kill();}
  }};
}
const selector='#react-chat-window-root textarea.composer-input:visible';
async function ready(page,origin,returning){
  await page.goto(origin+'/',{waitUntil:'domcontentloaded',timeout:60000});
  // On a fresh synthetic profile the normal style picker may appear. Complete it
  // through its visible controls before recording any user input.
  if(returning){
    const tray=page.locator('#neko-day1-systray-intro-modal');
    async function closeTray(){
      if(await tray.isVisible())await tray.locator('.neko-day1-systray-actions button').first().click({timeout:3200});
    }
    const skip=page.locator('#neko-tutorial-skip-btn');
    if(await skip.waitFor({state:'visible',timeout:11500}).then(()=>true,()=>false)){
      await page.keyboard.press('Escape');
      await page.waitForTimeout(800);
      if(await skip.isVisible())await skip.click({timeout:4000});
      await page.waitForFunction(()=>!window.isInTutorial,null,{timeout:10000});
    }
    await tray.waitFor({state:'visible',timeout:3500}).catch(()=>{});
    await closeTray();
    const style=page.getByText('自然对话',{exact:true}).first();
    const active=await style.waitFor({state:'visible',timeout:8500}).then(()=>true,()=>false);
    if(active){
      await closeTray();
      await style.click();
      await closeTray();
      await page.locator('#confirmBtn').click({timeout:10000});
      await page.locator('#confirmBtn').waitFor({state:'hidden',timeout:13000});
    }
    await closeTray();
  }
  await page.waitForFunction(()=>window.NekoFaceBridge?.presenceReady &&
    window.appState?.socket?.readyState===1 && !!window.reactChatWindowHost?.openWindow && !!window.appAudioPlayback,
    null,{timeout:60000});
  if(!await page.locator(selector).count()){
    await page.evaluate(()=>window.reactChatWindowHost.openWindow({source:'user',desiredCompactState:'input'}));
  }
  const editor=page.locator(selector).first();
  await editor.waitFor({state:'visible',timeout:12000});
  // Seat the actual draggable chat window beside the actor, before filming.
  const grip=page.locator('#react-chat-window-drag-handle');
  const box=await grip.boundingBox();
  if(box && box.x>280){
    const y=box.y+box.height/2;
    await page.mouse.move(box.x+120,y);
    await page.mouse.down();
    await page.mouse.move(209,y,{steps:18});
    await page.mouse.up();
  }
  await editor.click();
  await page.evaluate(()=>document.fonts.ready);
  // Ownership is per frame. Idle actions, foreground changes and tutorial
  // transitions are allowed to yield the face slot while the UI is ready.
  // Keep the observer's actual ownership record, including any missed gesture.
  await page.waitForFunction(()=>window.NekoFaceBridge?.holding,null,{timeout:18000})
    .catch(error=>{ if (error.name!=='TimeoutError') throw error; });
  await page.evaluate(observe);
  await sleep(700);
}
function network(page,script,trace){
  page.on('websocket',socket=>{
    const observeFrame=sent=>({payload})=>{
      if(typeof payload!=='string'||!payload.startsWith('{'))return;
      let data;try{data=JSON.parse(payload);}catch{return;}
      if(sent){
        if(data.action==='stream_data'&&data.input_type==='text'){
          const n=trace.sent.length;
          trace.sent.push({requestId:data.request_id,source:data.source,match:data.data===script.turns[n]?.user});
        }
      }else if(data.type==='assistant_response'){
        trace.received.push({turnId:data.turn_id,requestId:data.request_id,origin:data.chat_original_source?.origin,
          chars:typeof data.text==='string'?data.text.length:0});
      }
    };
    socket.on('framesent',observeFrame(true));
    socket.on('framereceived',observeFrame(false));
  });
}
async function turn(page,script,index,wire,external){
  const item=script.turns[index];
  const editor=page.locator(selector).first();
  if(!await editor.count())await page.evaluate(()=>window.reactChatWindowHost.openWindow({source:'user',desiredCompactState:'input'}));
  await editor.click({timeout:12000});
  assert.equal(await editor.inputValue(),'','Unexpected prefilled input');
  const first=await page.evaluate(()=>window.__recordedDemo.events.length);
  const before=wire.received.length;
  const audio=item.expect_audio??(external||!!item.audio);
  for(const {segment} of new Intl.Segmenter(script.locale,{granularity:'grapheme'}).segment(item.user)){
    await page.keyboard.insertText(segment);
    await sleep(item.typing_ms??75);
  }
  assert.equal(await editor.inputValue(),item.user,'Composer did not accept input');
  await sleep(item.hold_ms??320);
  await page.keyboard.press('Enter');
  await page.waitForFunction(({first,audio})=>{
    const batch=window.__recordedDemo.events.slice(first);
    const has=type=>batch.some(e=>e.type===type);
    if(!has('enter') || !has('text-delta') || !has('turn-end'))return false;
    if(!audio && !has('speech-start'))return true;
    return batch.findLastIndex(e=>e.type==='speech-end')>batch.findLastIndex(e=>e.type==='speech-start')
      && !window.appState?.isPlaying;
  },{first,audio},{timeout:item.timeout_ms??90000});
  assert.equal(wire.sent.length,index+1,'Expected one submission per Enter');
  const sent=wire.sent.at(-1);
  assert(sent.requestId && sent.source==='react-chat-window' && sent.match,'Unexpected React submission');
  assert(wire.received.length>before,'No assistant WebSocket response');
  const events=await page.evaluate(n=>window.__recordedDemo.events.slice(n),first);
  assert(events.some(e=>e.type==='enter'&&e.trusted),'Untrusted Enter');
  if(!external)assert(events.some(e=>e.type==='text-delta'&&e.origin==='chat'),'Not an ordinary chat reply');
  console.log('Turn',index+1,'accepted, assistant events',events.length);
  await sleep(item.after_ms??(index===script.turns.length-1?2600:1600));
}
async function run(cfg){
  const scriptFile=path.resolve(cfg.script),out=path.resolve(cfg.out),fps=Number(cfg.fps||60);
  assert(fps===60||fps===30,'Use 30 or 60 fps');
  const script=JSON.parse(fs.readFileSync(scriptFile,'utf8').replace(/^\uFEFF/,''));
  assert(script.turns?.length && script.turns.every(t=>typeof t.user==='string'&&t.user.trim()),'Missing synthetic conversation');
  fs.mkdirSync(path.dirname(out),{recursive:true});
  fs.mkdirSync(out);
  const fixture=await service(cfg,out,scriptFile);
  const {origin}=fixture;
  let browser,page,frames,stop,trace;
  const wire={sent:[],received:[],blocked:[],errors:[]};
  try{
    browser=await chromium.launch({channel:'chromium',headless:true,chromiumSandbox:true,args:[
      '--enable-gpu','--use-angle=d3d11','--ignore-gpu-blocklist','--enable-unsafe-swiftshader',
      '--disable-background-networking','--disable-background-timer-throttling','--disable-renderer-backgrounding',
      '--proxy-server=http://127.0.0.1:9','--proxy-bypass-list=127.0.0.1','--mute-audio']});
    const context=await browser.newContext({viewport:{width:1600,height:900},deviceScaleFactor:1,
      locale:script.locale||'zh-CN',serviceWorkers:'block',permissions:[]});
    await context.route('**/*',route=>{
      const u=new URL(route.request().url());
      if(u.origin===origin || ['blob:','data:'].includes(u.protocol))return route.continue();
      wire.blocked.push(u.protocol);return route.abort();
    });
    await context.routeWebSocket(u=>u.origin!==origin.replace(/^http/,'ws'),ws=>{wire.blocked.push('ws');return ws.close()});
    const returning=!!cfg.origin&&script.returning===true&&script.locale==='zh-CN';
    if(returning)await context.addInitScript(()=>{
      localStorage.setItem('i18nextLng','zh-CN');
      localStorage.setItem('neko.reactChatWindow.galgameMode','false');
      localStorage.setItem('neko.new_user_icebreaker.v1',JSON.stringify({
        version:1,days:Object.fromEntries(Array.from({length:7},(_,i)=>[String(i+1),{completed:true}]))
      }));
    });
    page=await context.newPage();
    page.on('pageerror',e=>wire.errors.push(e.name));
    network(page,script,wire);
    let profile;
    if (process.env.QA_PROFILE==='1'){
      profile=await context.newCDPSession(page);
      await profile.send('Profiler.enable');
      await profile.send('Profiler.startPreciseCoverage',{callCount:true,detailed:true});
    }
    await ready(page,origin,returning);
    await page.screenshot({path:path.join(out,'ready.jpg'),quality:93});
    stop=await screencast(page);
    await sleep(800);
    for(let i=0;i<script.turns.length;i++)await turn(page,script,i,wire,!!cfg.origin);
    frames=await stop();stop=null;
    trace=await page.evaluate(()=>window.__recordedDemo.finish());
    trace.wire=wire;
    if(profile){
      const {result}=await profile.send('Profiler.takePreciseCoverage');
      json(path.join(out,'coverage.json'),result.filter(s=>/\/(?:neko-face-bridge|neko-everyday|live2d-presence-motion)\.js/.test(s.url)));
      await profile.send('Profiler.stopPreciseCoverage');
      await profile.detach();
    }
    if(!cfg.origin){
      const state=await fetch(origin+'/__qa/state',{signal:AbortSignal.timeout(5000)});
      assert(state.ok,'Local test host did not return a report');
      const report=await state.json();
      json(path.join(out,'host-state.json'),report);
      assert.equal(report.received,script.turns.length);
      assert.equal(report.replies,report.received);
    }
    await page.screenshot({path:path.join(out,'end.jpg'),quality:93});
  }catch(e){
    if(stop)await stop().catch(()=>{});
    if(page&&!page.isClosed()){
      const diagnostics=await page.evaluate(()=>({
        socket:window.appState?.socket?.readyState,face:window.NekoFaceBridge?.presenceReady,
        holding:window.NekoFaceBridge?.holding,model:!!window.live2dManager?.currentModel,
        chat:!!window.reactChatWindowHost,tutorial:window.isInTutorial,
        events:window.__recordedDemo?.events
      })).catch(()=>null);
      json(path.join(out,'failure.json'),{wire,diagnostics});
      await page.screenshot({path:path.join(out,'failure.jpg'),quality:92,timeout:4000}).catch(()=>{});
    }
    throw e;
  }finally{
    try {await browser?.close();} finally {await fixture.close();}
  }
  try{
    trace.mode=cfg.origin?'external':'fixture';
    await encode(out,frames,trace,fps);
    console.log('Video',path.join(out,'chat.mp4'),JSON.stringify(trace.capture));
  }finally{
    delete trace.audio;
    json(path.join(out,'trace.json'),trace);
  }
}
if(require.main===module){
  const {values}=parseArgs({options:Object.fromEntries(['script','out','origin','model-dir','python','fps'].map(k=>[k,{type:'string'}]))});
  if(!values.script||!values.out)throw Error('Expected --script <file> --out <new folder>');
  run(values).catch(e=>{console.error(e);process.exitCode=1});
}
module.exports={run};
