'use strict';
// Verify final voice packs and gestures without reading profiles or producing screenshots.
const {chromium}=require('playwright');
const {pathToFileURL}=require('node:url');
const {out,languages}=require('../build-core.cjs');
const {home}=require('../../yui-everyday/paths.cjs');
const path=require('node:path'),fs=require('node:fs'),assert=require('node:assert/strict');
const folder=path.join(home,'qa-dub-clock');
fs.mkdirSync(folder,{recursive:true});
async function check(browser,lang){
  const page=await browser.newPage({viewport:{width:1280,height:720},offline:true,serviceWorkers:'block',acceptDownloads:false});
  const report={lang,network:0,errors:[],gestures:[],banks:0,passed:false};
  page.on('request',r=>{if(/^https?:/i.test(r.url()))report.network++});
  page.on('pageerror',e=>report.errors.push(e.message.slice(0,150)));
  page.setDefaultTimeout(9000);
  await page.addInitScript(()=>{
    window.audioAudit={contexts:[],sources:[]};
    const create=AudioContext.prototype.createBufferSource;
    AudioContext.prototype.createBufferSource=function(){
      const source=create.call(this);
      const play=source.start;
      source.start=function(...args){
        if(!audioAudit.contexts.includes(this.context))audioAudit.contexts.push(this.context);
        const entry={duration:this.buffer?.duration||0,started:this.context.currentTime,ended:false};
        this.addEventListener('ended',()=>{entry.ended=true;entry.endTime=this.context.currentTime},{once:true});
        audioAudit.sources.push(entry);
        return play.apply(this,args);
      };
      return source;
    };
  });
  const touch=async(x,y,dx=0,dy=0)=>{
    await page.mouse.move(x*.8,y*.8);await page.mouse.down();
    if(dx||dy)await page.mouse.move((x+dx)*.8,(y+dy)*.8,{steps:6});
    await page.mouse.up();
  };
  const waitForLine=async id=>page.waitForFunction(id=>{
    const label=document.querySelector('#caption');
    return !label.hidden&&label.textContent===voiceBank[id].text;
  },id,{timeout:6500});
  async function gesture(id,coords,pause=false){
    const prior=await page.evaluate(()=>audioAudit.sources.length);
    await touch(...coords);
    await waitForLine(id);
    const d=await page.evaluate(id=>voiceBank[id].duration,id);
    if(pause){
      await page.locator('#pause').click();
      const before=await page.evaluate(()=>week.state().age);
      await page.waitForTimeout(310);
      const after=await page.evaluate(()=>({age:week.state().age,still:!document.getElementById('caption').hidden,audio:audioAudit.contexts.every(c=>c.state==='suspended')}));
      assert.equal(before,after.age);assert(after.still&&after.audio,lang+' paused voice');
      await page.locator('#pause').click();
    }
    await page.waitForFunction(()=>document.getElementById('caption').hidden,null,{timeout:(d+4)*1000});
    await page.waitForTimeout(150);
    const sound=await page.evaluate(({d,prior})=>audioAudit.sources.slice(prior).filter(s=>Math.abs(s.duration-d)<.004&&s.ended),{d,prior});
    assert(sound.some(s=>s.endTime-s.started>=d-.06),lang+' truncated clip '+id);
    report.gestures.push({id,duration:d,paused:pause});
    await page.waitForTimeout(560);
  }
  try{
    const url=pathToFileURL(path.join(out,lang+'-week1.html')).href;
    for(const [route,id] of [['toy',1301],['toy-b',1303],['toy-c',1204]]){
      await page.goto('about:blank');
      await page.goto(url+'#'+route,{timeout:45000});
      await page.evaluate(async()=>{await week.ready});
      if(route==='toy'){
        const expected=require('../week1-text/'+lang+'.json').voice;
        report.banks=await page.evaluate(async({lang,expected})=>{
          const context=new OfflineAudioContext(1,48000,48000);
          const clips=Object.entries(voiceBank).filter(([,v])=>v);
          for(const [id,v] of clips){
            if(!!v.dubbed!==(lang!=='zh-CN')||v.text!==expected[id])throw Error('locale mismatch '+id);
            if(v.frames.length!==Math.ceil(v.duration*v.fps-1e-5))throw Error('motion duration '+id);
            const bytes=Uint8Array.from(atob(v.src.split(',')[1]),x=>x.charCodeAt(0));
            const audio=await context.decodeAudioData(bytes.buffer);
            if(Math.abs(audio.duration-v.duration)>.04)throw Error('decoded length '+id);
          }
          return clips.length;
        },{lang,expected});
        assert.equal(report.banks,87);
      }
      await page.locator('#begin').click();
      await page.waitForFunction(()=>week.state().step==='toy');
      await page.waitForTimeout(920);
      if(route==='toy'){
        await gesture(903,[1030,247,4,160]);
        await gesture(901,[943,446,-132,5]);
        await gesture(902,[1100,450]);
      }
      await gesture(id,[1030,662],route==='toy');
      const now=await page.evaluate(()=>week.state().age);
      if(now<5.8)await page.waitForTimeout((5.9-now)*1000);
      if(route==='toy')await page.waitForTimeout(2500);
      await touch(1030,662);await waitForLine(id);
      const before=await page.evaluate(()=>audioAudit.sources.length);
      await page.locator(route==='toy-c'?'#again':'#skip').click();
      await page.waitForTimeout(520);
      const ending=await page.evaluate(({before,id})=>{
        const expected=voiceBank[id].duration;
        return {hidden:document.getElementById('caption').hidden,step:week.state().step,done:week.state().done,
          oldEnded:audioAudit.sources.slice(0,before).filter(s=>Math.abs(s.duration-expected)<.004).every(s=>s.ended),
          stale:audioAudit.sources.slice(before).some(s=>Math.abs(s.duration-expected)<.004)};
      },{before,id});
      assert(ending.hidden&&ending.oldEnded&&!ending.stale,lang+' '+route+' stale voice '+JSON.stringify(ending));
      if(route==='toy-c')assert(!ending.done&&ending.step==='toy');else assert(ending.done);
    }
    assert.deepEqual(report.errors,[]);assert.equal(report.network,0);
    report.passed=true;
  }catch(e){
    report.errors.push(e.message.slice(0,200));process.exitCode=1;
  }finally{
    fs.writeFileSync(path.join(folder,lang+'-bonus.json'),JSON.stringify(report,null,2));
    console.log(lang,report.banks,report.gestures.map(v=>v.id),report.errors);
    await page.close();
  }
}
(async()=>{
  const queue=process.argv.length>2?process.argv.slice(2):languages.slice();
  assert(queue.every(l=>languages.includes(l)));
  const browser=await chromium.launch({headless:true,args:['--enable-gpu','--use-angle=d3d11','--ignore-gpu-blocklist','--disable-background-networking','--enable-unsafe-swiftshader']});
  try{
    await Promise.all(Array.from({length:Math.min(Number(process.env.WEEK_JOBS||2),queue.length)},async()=>{
      while(queue.length)await check(browser,queue.shift());
    }));
  }finally{await browser.close()}
})().catch(e=>{console.error(e.message.slice(0,160));process.exitCode=1});
