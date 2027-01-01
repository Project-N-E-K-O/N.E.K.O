'use strict';
// Play Day 7 at normal speed. Only in-memory timing/pose facts leave the page.
const {chromium}=require('playwright');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
const {out,languages}=require('../build-core.cjs');
const {home}=require('../../yui-everyday/paths.cjs');
const dir=path.join(home,'qa-dub-clock');
fs.mkdirSync(dir,{recursive:true});
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function test(browser,lang){
  assert(languages.includes(lang));
  const page=await browser.newPage({offline:true,serviceWorkers:'block',acceptDownloads:false,viewport:{width:1280,height:720}});
  const report={lang,network:0,errors:[],trials:[]};
  page.on('request',r=>{if(/^https?:/i.test(r.url()))report.network++});
  page.on('pageerror',e=>report.errors.push(e.message.slice(0,120)));
  page.on('download',()=>report.errors.push('unsolicited file'));
  try{
    await page.goto(pathToFileURL(path.join(out,lang+'-week1.html')).href+'#day=7',{timeout:45000});
    await page.evaluate(async()=>{await week.ready});
    report.clip=await page.evaluate(async()=>{
      const clip=voiceBank[710];
      const data=Uint8Array.from(atob(clip.src.split(',')[1]),c=>c.charCodeAt(0));
      const a=await new OfflineAudioContext(1,48000,48000).decodeAudioData(data.buffer);
      const old=WeekAct.paint;
      let inCountdown=false,trial;
      window.photoTimes=[];
      WeekAct.paint=function(c,step,state,portrait,anchors,pointer,t,age){
        if(step.id==='count'){
          if(!inCountdown){
            trial={start:t,option:state.option};
            window.photoTimes.push(trial);
          }
          if(!document.querySelector('#caption').hidden)trial.line??=t;
          if(state.prize)trial.shot??=state.flash;
        }
        inCountdown=step.id==='count';
        return old.apply(this,arguments);
      };
      return {dubbed:clip.dubbed===true,duration:clip.duration,decoded:a.duration};
    });
    assert(Math.abs(report.clip.duration-report.clip.decoded)<.04,'voice duration mismatch');
    for(const trial of ['A','B','cancel']){
      const path=[];
      if(trial!=='A'){
        await page.locator('#talk').click();
        await page.waitForFunction(()=>!week.state().done);
      }
      const until=Date.now()+105000;
      let pressed=0,cancelled=false;
      while(Date.now()<until){
        const s=await page.evaluate(()=>week.state());
        if(s.step!==path.at(-1)){path.push(s.step);pressed=0}
        if(s.done)break;
        if(trial==='cancel'&&s.step==='count'&&!cancelled&&s.age>=.28){
          await page.locator('#next').click({timeout:1600});cancelled=true;
        }else if(!s.accepted&&s.age>.33&&s.key&&Number.isFinite(s.x)&&Date.now()-pressed>600){
          await page.mouse.move(s.x*.8,s.y*.8,{steps:2});
          if(s.mode==='click')await page.mouse.click(s.x*.8,s.y*.8,{delay:35});
          pressed=Date.now();
        }
        await wait(54);
      }
      assert(await page.evaluate(()=>week.state().done),'stalled '+path.at(-1));
      const stats=await page.evaluate(()=>window.photoTimes.at(-1));
      assert(stats&&Number.isFinite(stats.line),'missing countdown');
      const saved=await page.locator('#save').isVisible();
      if(trial==='cancel'){
        assert(cancelled&&path.includes('decline')&&!path.includes('result')&&!saved&&stats.shot==null,'cancel took a photograph');
      }else{
        const aim=report.clip.dubbed?Math.max(.4,report.clip.duration-.12):2.1;
        assert.equal(stats.option,trial);
        assert(path.includes('result')&&saved&&Math.abs(stats.shot-stats.line-aim)<.19,'unexpected shutter timing');
      }
      report.trials.push({trial,steps:path,saveVisible:saved,shutter:stats.shot==null?null:stats.shot-stats.line});
      console.log(lang,trial,report.trials.at(-1).shutter);
    }
    assert.equal(report.network,0);assert.deepEqual(report.errors,[]);
  }catch(e){report.errors.push(e.message.slice(0,180));throw e}
  finally{
    await page.close();
    fs.writeFileSync(path.join(dir,lang+'-photo.json'),JSON.stringify(report,null,2));
  }
}
(async()=>{
  const browser=await chromium.launch({headless:true,args:['--enable-gpu','--use-angle=d3d11','--ignore-gpu-blocklist','--disable-background-networking','--enable-unsafe-swiftshader']});
  try{
    const langs=process.argv.slice(2);
    for(const lang of langs.length?langs:['zh-CN'])await test(browser,lang);
  }finally{await browser.close()}
})().catch(e=>{console.error(e.message.slice(0,180));process.exitCode=1});
