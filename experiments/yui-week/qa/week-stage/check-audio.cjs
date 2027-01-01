'use strict';
// Observe buffer starts in the real Web Audio graph, not just subtitles.
// The optional --delay fixture postpones the first line beyond its normal
// duration; it changes no files and never modifies the selected take.
const {pathToFileURL}=require('node:url');
const path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require('playwright');
const {out,languages}=require('../../build-core.cjs');
const delay=process.argv.includes('--delay');
const list=process.argv.slice(2).filter(a=>!a.startsWith('--'));
const selected=list.length?list:['zh-CN'];
assert(selected.every(l=>languages.includes(l)));
async function run(browser,lang,option){
 const p=await browser.newPage({offline:true,viewport:{width:1600,height:900}});
 const problems=[];p.on('pageerror',e=>problems.push(e.message));
 p.setDefaultTimeout(21000);
 try{
  await p.addInitScript(force=>{
    const sources=new WeakSet(),start=AudioBufferSourceNode.prototype.start,decode=AudioContext.prototype.decodeAudioData;
    window.voiceStarts=[];
    AudioContext.prototype.decodeAudioData=async function(bytes,...args){
      const buffer=await decode.call(this,bytes,...args);
      const first=window.voiceBank?.[1004]?.duration;
      if(force&&Math.abs(buffer.duration-first)<.04)await new Promise(resolve=>setTimeout(resolve,1000*(first+1.2)));
      sources.add(buffer);return buffer;
    };
    AudioBufferSourceNode.prototype.start=function(...args){
      if(sources.has(this.buffer)&&window.candy){
        const state=candy.state();
        window.voiceStarts.push({id:state.voice,t:this.context.currentTime,duration:this.buffer.duration,age:state.age});
      }
      return start.apply(this,args);
    };
  },delay);
  const file=pathToFileURL(path.join(out,lang+'-week2.html')).href;
  await p.goto(file+'#10');
  await p.waitForFunction(()=>window.candy);
  await p.evaluate(()=>candy.ready);
  await p.locator('#begin').click();
  for(const type of (option==='a'?['sugar','variant','answer','variant']:['sugar','variant','answer'])){
    await p.waitForFunction(key=>candy.state().want===key&&candy.state().hit&&candy.state().age>.8,type);
    let pt=await p.evaluate(()=>candy.state().hit);
    if(type==='answer'&&option==='b'){
      // The human page normally aims the cursor at the first reply.
      // Resolve the second reply via its actual translated button instead.
      const label=await p.evaluate(()=>window.answers[1]);
      let candidate;
      for(const frame of p.frames().slice(1)){
        const btn=frame.getByText(label,{exact:true}).first();
        if(await btn.isVisible()){candidate=await btn.boundingBox();break}
      }
      assert(candidate,'No visible second answer');
      pt={x:candidate.x+candidate.width/2,y:candidate.y+candidate.height/2};
    }
    await p.mouse.click(pt.x,pt.y);
    await p.waitForFunction(k=>candy.state().want!==k,type);
  }
  await p.waitForFunction(()=>candy.state().done);
  const trace=await p.evaluate(()=>voiceStarts.map(row=>({...row,nominal:voiceBank[row.id]?.duration})));
  const ids=trace.map(s=>s.id);
  assert.deepEqual(ids,[1004,1006,1005,1001,option==='a'?1002:1003]);
  for(const [n,rec] of trace.entries()){
    assert(Math.abs(rec.nominal-rec.duration)<.035,'Incorrect buffer '+rec.id);
    if(n)assert(rec.t+.005>=trace[n-1].t+trace[n-1].duration,'Overlapping samples '+rec.id);
  }
  if(delay)assert(trace[0].age<.61,'Stage moved during decoding');
  assert.deepEqual(problems,[]);
  console.log(lang,option,'Web Audio starts',ids.join(','),'first frame',trace[0].age.toFixed(3),'delay',delay);
 }finally{await p.close()}
}
(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true,args:['--enable-unsafe-swiftshader']});
 try{for(const lang of selected)await Promise.all(['a','b'].map(option=>run(browser,lang,option)))}
 finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
