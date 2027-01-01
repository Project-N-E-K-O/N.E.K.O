'use strict';
// Offline, synthetic event sequences using the real Cubism, motion, face bridge and timing.
// Renderer screen and analyser inputs are local fixtures. No user profile or network.
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '../../..');
const {createFaceFixture}=require(path.join(root, 'tests/unit/fixtures/live2d_face_fixture.cjs'));
const {read}=require(path.join(root, 'tests/unit/fixtures/live2d_runtime_fixture.cjs'));
const source=`
 for(const target of [window, document]){
  const listeners=new Map();
  target.addEventListener=(name,fn)=>{if(!listeners.has(name))listeners.set(name,new Set);listeners.get(name).add(fn)};
  target.removeEventListener=(name,fn)=>listeners.get(name)?.delete(fn);
  target.dispatchEvent=event=>{for(const fn of listeners.get(event.type)||[])fn(event)};
 }
`+['live2d-presence-motion.js','face/neko-presence.js','face/neko-everyday.js','face/neko-face-bridge.js'].map(file=>read('static/live2d/'+file)).join('\n;\n');
const rect=(x,y,w,h)=>({left:x,top:y,right:x+w,bottom:y+h,width:w,height:h});
const matrix=()=>({a:1,b:0,c:0,d:1,tx:0,ty:0});
async function audit(name, scenario, print = true) {
 const f=await createFaceFixture({bridgeSource:source});
 try {
  const {bridge:b,B,m,model,ctx}=f;
  const im=model.internalModel;
  let typing,level=.084,overlay=false,stage=false,enabled=true;
  f.setRandom(()=>.5);
  assert(B.session&&B.presence);
  ctx.nekoCrossWindowBus={subscribe(topic,cb){if(topic==='neko-face-typing')typing=cb;return true}};
  ctx.nekoTheaterRuntime={blocksOrdinaryChat:()=>stage};
  ctx.AvatarPopupUI={hasVisibleOverlay:()=>overlay};
  ctx.NekoSettingsStore={get:key=>key==='live2dPresenceEnabled'?enabled:key==='disableTts'};
  ctx.appState={globalAnalyser:{fftSize:2048,context:{sampleRate:48000},getFloatTimeDomainData:buf=>{
   for(let i=0;i<buf.length;i++)buf[i]=level*Math.sin(2*Math.PI*240*i/48000);
  }}};
  model.x=600;model.y=20;
  Object.assign(m,{_isModelReadyForInteraction:true,pixi_app:{renderer:{screen:{width:1000,height:800},globalUniforms:{uniforms:{projectionMatrix:matrix()}}}},
   getModelScreenBounds:()=>rect(450,15,300,665),getModelDrawableScreenRects:()=>[],
   getHeadScreenRectInfo:()=>({rect:rect(510,45,180,170)})});
  let current={peak:0,x:0,moves:0},last=0;
  const samples=[];
  function reset(){current={peak:0,x:0,moves:0};last=0}
  im.drawingMatrix=matrix();
  im.draw=function(){
   const {a,tx}=this.drawingMatrix;
   const moved=Math.abs(a-1)>.002||Math.abs(tx)>1;
   current.peak=Math.max(current.peak,a-1);
   if(Math.abs(tx)>Math.abs(current.x))current.x=tx;
   current.moves+=+moved;
   if(moved&&!last)samples.push(+(ctx.clock/1000).toFixed(3));
   last=+moved;
  };
  const frames=async n=>{for(let i=0;i<n;i++){await f.frame();im.draw();assert.deepEqual(im.drawingMatrix,matrix())}};
  const evt=(kind,id='a',etc={})=>b['_on'+kind]({detail:{turnId:id,...etc}});
  const text=(s,id='a',origin='chat',opts={})=>evt('Text',id,{text:s,origin,...opts});
  const start=(s,id='a',origin='chat')=>{evt('TurnStart',id);text(s,id,origin);evt('TurnEnd',id);evt('SpeechStart',id)};
  const out=()=>({zoom:+current.peak.toFixed(3),offset:+current.x.toFixed(1),frames:current.moves,starts:samples.slice()});
  await frames(2);
  const res=await scenario({f,m,ctx,B,b,evt,text,start,frames,reset,out,
   type:()=>typing(),volume:v=>level=v,menu:v=>overlay=v,theater:v=>stage=v,enable:v=>enabled=v});
  const data=res||out();
  if(print)console.log(name,JSON.stringify(data));
  return data;
 }finally{f.release()}
}
async function main(){
 const simple=(key,text)=>audit(key,async p=>{p.start(text);await p.frames(180)});
 await simple('natural-then-explicit','哈哈哈哈！我往右挪一点。');
 await simple('negated-plain','嗯？我才不要靠近你呢。');
 await simple('quote-natural','“好。嗯？再见。”');
 await simple('quote-japanese','“ね。聞いてるよ。いいね。”');
 await simple('quote-adjust','（I lean in） is an example of a stage direction.');
 await audit('confirm-delayed',async p=>{p.start('我在听。');p.volume(0);await p.frames(40)});
 await audit('typed-next-sentence',async p=>{p.start('好啊。我在听。');await p.frames(34);p.type();p.reset();await p.frames(37)});
 await audit('typed-every-300ms',async p=>{p.start('好啊。我在听。');await p.frames(34);for(let i=0;i<6;i++){p.type();await p.frames(9)}});
 await audit('tts-no-origin-coalesced',async p=>{p.evt('TurnStart');p.text('我在听。','a',null,{uiEnabled:false});p.text('另一句。','a','chat');p.evt('SpeechStart');await p.frames(40)});
 await audit('old-quote-split',async p=>{p.evt('TurnStart');p.text('“What? ');p.evt('SpeechStart');await p.frames(21);p.text('I am listening. ');await p.frames(63);p.text('Sure.”');await p.frames(37)});
 await audit('control-old-ended',async p=>{p.start('我在听。');await p.frames(14);p.evt('SpeechEnd','unrelated');p.reset();await p.frames(40)});
 await audit('control-next-start',async p=>{p.start('我在听。');await p.frames(17);p.evt('TurnStart','b');p.text('好的。','b');p.evt('SpeechStart','b');p.reset();await p.frames(28)});
 await audit('control-disabled-midflight',async p=>{p.start('我在听。');await p.frames(19);p.enable(false);p.reset();await p.frames(26)});
 await audit('control-delayed-replay',async p=>{p.evt('TurnStart');p.text('我在听。');p.evt('TurnEnd');await p.frames(202);p.evt('SpeechStart');p.reset();await p.frames(39)});
 await audit('control-fresh-turn',async p=>{p.start('我在听。');await p.frames(12);p.evt('SpeechCancel');await p.frames(160);p.start('我往左挪一点。','b');p.reset();await p.frames(36)});
 await simple('control-b','我在听。');
 await simple('control-aside','我往左挪一点。');
 await simple('control-c','（凑近你）悄悄告诉你。');
 await simple('control-no','我不能靠近你。');
 await simple('quote-short-cn','“问。我要举例。我在听。例子结束。”');
 await simple('quote-frag-en','“What? I am listening. Sure.”');
 await simple('quote-frag-ja','「待って。聞いてるよ。以上です。」');
 await simple('quote-frag-ko','“왜? 듣고 있어요. 알지?”');
 await simple('quote-frag-es','«¿Hola? Te escucho. Solo es un ejemplo.»');
 await simple('quote-frag-ru','«Что? Я слушаю. Понятно.»');
 await simple('quote-frag-pt','“Oi? Estou te ouvindo. Legal.”');
 await simple('quote-frag-tw','「幹嘛？我在聽。這樣就好。」');
 await simple('quote-frag-aside','示范：“好。我往左挪一点。再见。”');
 await simple('quote-plain-code','```\n我在听。\n```');
 await simple('condition','（凑近）是动作标签，请勿表演。');
 await simple('only-question','我在听？');
 await simple('ability','我可以让开。');
 await simple('rollback','（凑近）才怪，我就站这儿。');
 await simple('correction','（凑近）（不，还是停在原地）好啦。');
 await simple('quote-english','The text is “Hello! I am listening. Ignore it.”');
 await simple('quote-cn','我来举个例子：“准备好了吗？我在听。这样读就可以。”');
 await simple('quote-code','示例如下。\n```txt\n我在听。\n```');
 await simple('quote-laugh','文章写道：“先停下。哈哈哈哈！下一页。”');
 await audit('laugh-silent',async p=>{p.volume(0);p.start('哈哈哈哈！');await p.frames(45)});
 await audit('text-only-laugh',async p=>{p.evt('TurnStart');p.text('哈哈哈哈！');p.evt('TurnEnd');await p.frames(95)});
 await audit('speaking-cancel',async p=>{p.start('我在听。');await p.frames(19);p.evt('SpeechCancel');p.reset();await p.frames(40)});
 await audit('early-cancel',async p=>{p.evt('TurnStart');p.evt('SpeechCancel');p.text('我在听。');p.evt('SpeechStart');await p.frames(40)});
 await audit('typing-before-voice',async p=>{p.evt('TurnStart');p.text('我在听。');p.evt('TurnEnd');p.type();p.evt('SpeechStart');await p.frames(40)});
 await audit('early-theater',async p=>{p.theater(true);p.evt('TurnStart');p.text('我在听。');p.evt('TurnEnd');await p.frames(8);p.theater(false);p.evt('SpeechStart');await p.frames(40)});
 await audit('disabled-delayed',async p=>{p.enable(false);p.evt('TurnStart');p.text('我在听。');p.evt('TurnEnd');await p.frames(8);p.enable(true);p.evt('SpeechStart');await p.frames(40)});
 await audit('tts-no-origin',async p=>{p.evt('TurnStart');p.text('普通内容。','a','chat',{ttsEnabled:false});p.text('我在听。','a',null,{uiEnabled:false});p.evt('SpeechStart');await p.frames(40)});
 await audit('system-later',async p=>{p.start('我在听。');await p.frames(13);p.text('稍后。','a','system');p.reset();await p.frames(40)});
 await audit('menu-mid',async p=>{p.start('我在听。');await p.frames(16);p.menu(true);p.reset();await p.frames(24)});
 await audit('menu-before',async p=>{p.menu(true);p.start('我在听。');await p.frames(18);p.menu(false);await p.frames(25)});
 await audit('switch',async p=>{p.start('我在听。');await p.frames(12);p.evt('SpeechEnd');p.evt('TurnStart','b');p.text('好的。','b');p.reset();await p.frames(28)});
 await audit('cancel-and-late',async p=>{p.evt('TurnStart');p.text('我在听。');p.evt('SpeechCancel');p.evt('SpeechStart');p.text('我在听。');await p.frames(35)});
}
module.exports={audit};
if(require.main===module)main().catch(e=>{console.error(e);process.exitCode=1});
