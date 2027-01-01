'use strict';
// No browser, no recordings written. Run the actual expression and clock
// functions against nonuniform phrase lengths as well as the original takes.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const bank=require('../../build-core.cjs').voiceBank(2);
const referenceCaptions=require('../../week2-copy.cjs').candy();
let display,pose;
const world={
  window:{},document:{createElement(){return {}}},
  DayThings:{draw(ctx,kind,opts){if(kind==='clock')display=opts.seconds}}
};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'performance.js'),'utf8'),world);
const timing=world.window.Week2Timing;
function scene(clip,motion,t){
  pose=null;display=null;
  const actor={draw(ctx,at,p,current,time){pose=p;assert.equal(current,clip);assert(Math.abs(time-t)<1e-5)}};
  world.window.YuiSecondAct({line:1303,name:'reply',day:13,scene:{},answer:'two',a:t+.33,t:t+9,v:t,d:clip.duration,
   model:actor,ctx:{save(){},restore(){}},nearTime:null,slide:0,edge:0,speaker:{clip,at:9},timing:motion});
  return display;
}
const equal=(x,y)=>assert(Math.abs(x-y)<1e-6,'expected '+y+', got '+x);
function verifyCountdown(clip,motion){
 const [three,two,one,off]=clip.cues.slice(1).map(r=>r[0]);
 const starts=[three,two,one,off];
 for(let i=0;i<4;i++){
   const at=starts[i];equal(motion.at([2.597,3.827,4.607,5.667][i]),at);
   equal(scene(clip,motion,at),3-i);
   if(i<3){
     assert(pose.y<375,'counting bounce');
     scene(clip,motion,at+.03);assert.equal(pose.nod,.65);
     equal(scene(clip,motion,(at+starts[i+1])/2),2.5-i);
   }else assert(pose.y<330,'end-of-day jump');
 }
 equal(scene(clip,motion,off+.21),0);
 equal(scene(clip,motion,three*.66),3);
}
let clips=0,ticks=0;
for(const [id,original] of Object.entries(bank)){
 const cues=referenceCaptions[id]||original.cues;
 const source={...original,dubbed:false,cues};
 assert.equal(timing(id,source),null);
 if(id==='1303'){
   for(const [t,sec] of [[2.48,3],[3.05,2.5],[3.62,2],[4.55,1],[5.6,0]])equal(scene(source,null,t),sec);
 }
 const times=[...cues.map(c=>c[0]),original.duration];
 for(const stretch of [.51,1.11,1.94]){
   const m=[0];
   for(let i=1;i<times.length;i++){
     const span=(times[i]-times[i-1])*stretch*(i%2?.83:1.14);
     m.push(m.at(-1)+span);
   }
   const clip={...source,dubbed:true,cues:cues.map((c,i)=>[m[i],c[1]]),duration:m.at(-1)};
   const mt=timing(id,clip);assert(mt);clips++;
   for(const [i,at] of times.entries()){
     equal(mt.at(at),m[i]);equal(mt.score(m[i]),at);
   }
   let last=-1;
   for(let t=0;t<clip.duration+1;t+=1/60){
     const phase=mt.score(t);
     assert(phase>last);equal(mt.at(phase),t);last=phase;ticks++;
   }
   if(id==='1303')verifyCountdown(clip,mt);
 }
}
console.log('Checked',clips,'phrase maps and',ticks,'animation ticks, including original and dubbed D13 countdown.');
