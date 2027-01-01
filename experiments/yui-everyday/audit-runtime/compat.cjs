'use strict';
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const {execFileSync}=require('node:child_process');
const {createFaceFixture}=require('../../../tests/unit/fixtures/live2d_face_fixture.cjs');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'../../..');
const oldRelease='df3660e4b9927c6c289786dcdace339ec7e1efc7';
const read=(p,old=false)=>old?execFileSync('git',['show',oldRelease+':'+p],{cwd:root,encoding:'utf8'}):fs.readFileSync(path.join(root,p),'utf8');
async function loader({old=false,pet=true,skip=[],version='last'}) {
 const file='static/avatar/avatar-performance-stage.js';
 const src=read(file,old);
 const idx=src.indexOf('// 表情层（static/live2d/face/）');assert(idx>=0);
 const received=[],ok=[];
 const document={readyState:'complete',currentScript:{src:'http://localhost/'+file+'?v='+version},querySelector:()=>pet,
  createElement:()=>({}),head:{appendChild(el){
   const href=new URL(el.src,'http://localhost');assert.equal(href.searchParams.get('v'),version);
   const f=href.pathname.slice(1);received.push(f);
   if(skip.some(k=>f.endsWith(k)))el.onerror();
   else {assert(fs.existsSync(path.join(root,f)));ok.push(f);el.onload()}
  }}};
 const window={localStorage:{getItem(){return null}}};
 vm.runInNewContext(src.slice(idx),{window,document,encodeURIComponent,console:{warn(){}}});
 return {received,ok};
}
async function run(){
 for(const [key,config] of [
  ['all',{}],['no-camera',{skip:['live2d-presence-motion.js']}],['no-face-gesture',{skip:['neko-presence.js']}],
  ['no-controller',{skip:['neko-everyday.js']}],['legacy-public-static',{skip:['live2d-presence-motion.js','neko-presence.js','neko-everyday.js']}],
  ['legacy-loader',{old:true}],['legacy-bridge',{old:true}],['chat-window',{pet:false}]]){
   const r=await loader(config);
   if(config.pet===false){assert.equal(r.received.length,0);console.log(key,'PASS');continue}
   assert.equal(path.basename(r.ok.at(-1)),'neko-face-bridge.js');
   const bridgeSource=r.ok.filter(f=>/(?:motion|neko-presence|neko-everyday|neko-face-bridge)\.js$/.test(f)).map(f=>read(f,key==='legacy-bridge')).join('\n;\n');
   const f=await createFaceFixture({bridgeSource});
   try {
    const b=f.bridge;
    b._onTurnStart({detail:{turnId:'current'}});
    b._onText({detail:{turnId:'current',origin:'chat',text:'你好。'}});
    assert.equal(f.B.queues.get('current').length,1);
    b._onTurnEnd({detail:{turnId:'current'}});b._onSpeechStart({detail:{turnId:'current'}});
    await f.frames(12);
    assert(f.B.face.enabled&&f.B.session&&f.B.speaking&&f.B.face.plan);
    if(key!=='all')assert(!f.B.presence);
    b._onSpeechCancel({detail:{turnId:'current'}});
    await f.frame();assert(!f.B.speaking);
    console.log(key,'PASS','layers',r.ok.length,'gesture',!!f.B.presence);
   } finally {f.release()}
 }
}
run().catch(e=>{console.error(e.name,e.stack?.split('\n').slice(1,4));process.exitCode=1});
