'use strict';
const fs=require('node:fs'),path=require('node:path');
const {project:root,modelRoot}=require('./inputs.cjs');
const modelPath='/static/yui-lolita/yui-lolita.model3.json';
const js=[
  'libs/live2dcubismcore.min.js','libs/live2d.min.js','libs/pixi.min.js','libs/index.min.js',
  'avatar/avatar-touch-gestures.js','live2d/live2d-core.js','live2d/live2d-emotion.js',
  'live2d/live2d-interaction.js','live2d/live2d-model.js','avatar/avatar-performance-stage.js',
  'live2d/face/neko-face-adapter.js','live2d/face/neko-face.js','live2d/face/neko-presence.js',
  'live2d/live2d-presence-motion.js','live2d/face/neko-everyday.js','live2d/face/neko-face-bridge.js'
];
const opts={channel:'chromium',headless:true,args:['--enable-webgl','--disable-background-networking',
  '--ignore-gpu-blocklist','--enable-unsafe-swiftshader','--disable-dev-shm-usage']};

function init() {
  const queue=new Set();
  window.nekoFramePacing={requestPacedFrame(fn){queue.add(fn);return ()=>queue.delete(fn)}};
  window.advancePaced=()=>{const callbacks=Array.from(queue);queue.clear();for(const fn of callbacks)fn(performance.now())};
  window.appState={};
  window.lanlan_config={lanlan_name:'林悠怡'};
  window.isInTutorial=false;
  window.events=[];
  for(const k of ['turn-start','turn-end','text-delta','emotion-ready','speech-start','speech-end','speech-cancel']){
    addEventListener('neko-assistant-'+k,e=>window.events.push({type:e.type,t:window.proof?.time,turnId:e.detail?.turnId}));
  }
}
async function mount({url,resolution,seed}) {
  const app=new PIXI.Application({view:document.querySelector('canvas'),width:1600,height:900,
    autoDensity:true,resolution,preserveDrawingBuffer:true,backgroundAlpha:0,antialias:true,autoStart:false});
  const model=await PIXI.live2d.Live2DModel.from(url,{autoInteract:false,autoUpdate:false});
  const m=window.live2dManager=new Live2DManager();
  const im=model.internalModel,core=im.coreModel;
  Object.assign(m,{currentModel:model,pixi_app:app,_isModelReadyForInteraction:false,
    modelRootPath:url.slice(0,url.lastIndexOf('/')),_lastLoadedModelPath:url,
    fileReferences:im.settings.json.FileReferences,emotionMapping:{expressions:{}},currentModelPath:url});
  app.stage.addChild(model);
  model.anchor.set(.5,0);model.position.set(1010,395-1960/6);
  model.scale.set(1960/im.originalHeight);
  const saved=()=>[model.x,model.y,model.scale.x,model.scale.y,model.rotation];
  const original=saved();
  model.update(16.67);app.renderer.render(app.stage);
  // Prime the very same profile the bridge will consume, but without remote
  // image analysis. Storage is the browser's temporary isolated context.
  await NekoAdapter.profile(app,model,url,{vision:false});
  // A preload may have started the SDK idle during the profile scan.
  im.motionManager.stopAllMotions();
  for(let i=0;i<core.getParameterCount();i++) core.setParameterValueByIndex(i,core.getParameterDefaultValue(i));
  im.physics?.initialize?.();im.physics?.stabilization?.(core);
  core.saveParameters();
  let ms=25000, base=ms;
  const epoch=Date.now()-ms;
  Object.defineProperty(performance,'now',{value:()=>ms});
  Date.now=()=>epoch+Math.round(ms);
  const nativeClear=window.clearTimeout.bind(window),pending=new Map();
  let task=0;
  window.setTimeout=(fn,delay=0,...args)=>{
    const id=--task;
    pending.set(id,{fn,at:ms+Math.max(0,Number(delay)||0),args});
    return id;
  };
  window.clearTimeout=id=>{if(!pending.delete(id))nativeClear(id)};
  Math.random=()=>{seed=(Math.imul(1664525,seed)+1013904223)>>>0;return seed/4294967296};
  m.recordInitialParameters();m.installMouthOverride();
  m.setupDragAndDrop(model);
  m._isModelReadyForInteraction=true;
  dispatchEvent(new CustomEvent('live2d-model-ready',{detail:{modelPath:url}}));
  await NekoFaceBridge.attach(url);
  if(!NekoFaceBridge.face)throw Error('NekoFace failed to attach');
  let speaker;
  const center=id=>{
    const b=im.getDrawableBounds('ArtMesh'+id);
    const p=model.worldTransform.apply(im.localTransform.apply({x:b.x+b.width/2,y:b.y+b.height/2}));
    return {x:p.x,y:p.y};
  };
  // The original transparent Yui canvas contains neither chat nor pointer.
  // Sample only the right strip, after the real projection has been drawn.
  const gl=app.renderer.gl, strip=Math.round(256*resolution);
  const edge=new Uint8Array(gl.drawingBufferHeight*strip*4);
  function rightInset(){
    const height=gl.drawingBufferHeight;
    gl.readPixels(gl.drawingBufferWidth-strip,0,strip,height,gl.RGBA,gl.UNSIGNED_BYTE,edge);
    for(let x=strip-1;x>=0;x--){
      for(let i=x*4+3;i<edge.length;i+=strip*4){
        if(edge[i]>=24)return (strip-1-x)/resolution;
      }
    }
    return strip/resolution;
  }
  function state(){
    const face=NekoFaceBridge.face;
    const l=center(195),r=center(217);
    const project=(x,y)=>NekoLive2DPresenceMotion.inputPoint(model,{},x,y);
    const p=project(0,0),q=p&&project(1600,900),scale=p?1600/(q.x-p.x):1;
    const screen=v=>p?{x:(v.x-p.x)*scale,y:(v.y-p.y)*scale}:v;
    const centerX=screen({x:model.x,y:model.y}).x;
    const boundsX=m.getModelScreenBounds()?.centerX;
    const rightGap=scale===1&&centerX>model.x?rightInset():null;
    if(rightGap===0)throw Error('Right edge of model clipped at '+(ms-base)/1000);
    return {time:(ms-base)/1000,eyes:screen({x:(l.x+r.x)/2,y:(l.y+r.y)/2}),nose:screen(center(219)),
      centerX,rightGap,boundsX,
      view:{scale,dx:p?-p.x*scale:0,dy:p?-p.y*scale:0},
      mouth:screen(center(230)),face:face?.state,held:NekoFaceBridge.holding,saved:saved(),original,
      daily:!!window.NekoEveryday,projection:!!window.NekoLive2DPresenceMotion};
  }
  function emit(kind,detail={}) {
    const event=kind.startsWith('neko-')?kind:'neko-assistant-'+kind;
    if(event==='neko-assistant-speech-start'){
      speaker={turnId:detail.turnId};m.beginLipSync(speaker);
    }
    if(speaker&&(event==='neko-assistant-speech-cancel'||(event==='neko-assistant-speech-end'&&(!detail.turnId||detail.turnId===speaker.turnId)))){
      m.endLipSync(speaker);speaker=undefined;
    }
    dispatchEvent(new CustomEvent(event,{detail}));
  }
  function render(dt,mouth) {
    ms+=dt;
    for(const [id,h] of [...pending])if(h.at<=ms+.0001&&pending.delete(id))h.fn(...h.args);
    m.setMouth(mouth,speaker);
    advancePaced();
    model.update(dt);app.renderer.render(app.stage);
  }
  for(let i=0;i<10;i++)render(1000/30,0);
  base=ms;
  function tick(t,mouth=0){
    if(!Number.isFinite(t)||base+1000*t<ms-.01)throw Error('Scene time must be monotonic');
    const dt=base+1000*t-ms;
    if(dt>0)render(dt,mouth);
    return state();
  }
  window.proof={app,model,manager:m,core,original,emit,tick,state,get time(){return (ms-base)/1000}};
  return state();
}

function checkModel(){
  const file=path.join(modelRoot,path.basename(modelPath));
  if(!fs.existsSync(file))throw Error('Set NEKO_YUI_DIR to the folder containing yui-lolita.model3.json');
  const refs=JSON.parse(fs.readFileSync(file,'utf8')).FileReferences;
  for(const asset of [refs.Moc,...refs.Textures,refs.Physics,refs.DisplayInfo].filter(Boolean)){
    if(!fs.existsSync(path.join(modelRoot,asset)))throw Error('Missing Live2D asset '+asset+' under NEKO_YUI_DIR');
  }
}
async function open(browser,{resolution=1,seed=1228}={}) {
  checkModel();
  const page=await browser.newPage({viewport:{width:1600,height:900},offline:true,hasTouch:true,
    locale:'zh-CN',deviceScaleFactor:1,serviceWorkers:'block'});
  const scripts=js.filter(n=>!n.endsWith('/neko-everyday.js')||fs.existsSync(path.join(root,'static',n)));
  const html='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'+
    '<style>*{margin:0;box-sizing:border-box}body{overflow:hidden;background:linear-gradient(120deg,#e8f6ff,#fff7f6 70%,#edf5ff)}'+
    '#live2d-container,#host{position:absolute;inset:0}#host{pointer-events:none}canvas{display:block;touch-action:none}</style>'+
    '<div id="live2d-container"><canvas id="live2d-canvas"></canvas></div><div id="host"></div>'+
    scripts.map(s=>'<script src="/static/'+s+'"></script>').join('')+'</html>';
  const errors=[],requests=[];
  page.on('pageerror',err=>{errors.push(err.stack||err.message);console.error(err.stack||err.message)});
  page.on('console',m=>{if(m.type()==='error'||m.text().includes('建档失败')){errors.push(m.text().slice(0,320));console.error(m.text().slice(0,320));}});
  await page.addInitScript(init);
  await page.route('**/*',route=>{
    const req=route.request(),u=new URL(req.url()),file=decodeURIComponent(u.pathname);
    if(u.origin==='http://localhost'&&req.method()==='GET'){
      if(file==='/')return route.fulfill({contentType:'text/html',body:html});
      if(scripts.includes(file.slice(8))&&file.startsWith('/static/'))return route.fulfill({path:path.join(root,file)});
      if(file.startsWith('/static/yui-lolita/')&&/\.(?:json|moc3|png|webp)$/i.test(file)){
        const resolved=path.resolve(modelRoot,file.slice('/static/yui-lolita/'.length));
        if(resolved.startsWith(path.resolve(modelRoot)+path.sep)&&fs.existsSync(resolved))return route.fulfill({path:resolved});
      }
    }
    requests.push(req.method()+' '+file);return route.abort();
  });
  try {
    await page.goto('http://localhost/');
    const initial=await page.evaluate(mount,{url:modelPath,resolution,seed});
    return {page,initial,errors,requests,
      tick:(t,mouth=0)=>page.evaluate(([t,mouth])=>proof.tick(t,mouth),[t,mouth]),
      state:()=>page.evaluate(()=>proof.state()),
      emit:(kind,detail={})=>page.evaluate(([k,d])=>proof.emit(k,d),[kind,detail]),
      click:(x,y)=>page.mouse.click(x,y,{delay:35}),
      tap:(x,y)=>page.touchscreen.tap(x,y),
      close:()=>page.close()};
  }catch(e){console.error({errors,requests});await page.close();throw e;}
}
module.exports={open,opts,checkModel};

if(require.main===module)(async()=>{
  if(['check','--check'].includes(process.argv[2])){checkModel();console.log('OK Yui model files');return;}
  if(process.argv[2])throw Error('Usage: node proof.cjs [check]');
  const browser=await require('playwright').chromium.launch(opts);
  try{
    const p=await open(browser);
    console.log(p.initial,p.errors,p.requests);
    await p.page.screenshot({path:path.join(__dirname,'ready.png')});
    await p.close();
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
