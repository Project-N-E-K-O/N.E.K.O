'use strict';
// Browser-only timing probe for restart and speaker interruption, including delayed decode.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
const {chromium}=require('playwright');
const {languages,out}=require('../build-core.cjs');
const {home}=require('../../yui-everyday/paths.cjs');
const folder=path.join(home,'qa-dub-clock');
fs.mkdirSync(folder,{recursive:true});
async function check(browser,lang){
  const page=await browser.newPage({viewport:{width:1366,height:768},offline:true,serviceWorkers:'block'});
  page.setDefaultTimeout(9500);
  const result={lang,network:0,errors:[],passed:false};
  page.on('request',r=>{if(/^https?:/.test(r.url()))result.network++});
  page.on('pageerror',e=>result.errors.push(e.message.slice(0,120)));
  try{
    await page.addInitScript(()=>{
      const decode=AudioContext.prototype.decodeAudioData;
      const source=AudioContext.prototype.createBufferSource;
      const tracks=new WeakMap();
      const ready=new Promise(resolve=>{window.releaseDecode=resolve});
      window.spoken=[];
      AudioContext.prototype.decodeAudioData=function(...args){
        return decode.apply(this,args).then(async buffer=>{
          const first=window.voiceBank?.[101];
          if(first&&Math.abs(first.duration-buffer.duration)<.004){
            tracks.set(buffer,'intro');
            await ready;
          }
          return buffer;
        });
      };
      AudioContext.prototype.createBufferSource=function(...args){
        const node=source.apply(this,args),run=node.start;
        node.start=function(...params){
          if(tracks.has(node.buffer)){
            const entry={at:node.context.currentTime,ended:false};
            window.spoken.push(entry);
            node.addEventListener('ended',()=>{entry.ended=true;entry.end=node.context.currentTime},{once:true});
          }
          return run.apply(this,params);
        };
        return node;
      };
    });
    await page.goto(pathToFileURL(path.join(out,lang+'-week1.html')).href+'#day=1',{timeout:45000});
    await page.evaluate(async()=>{await week.ready});
    const first=async()=>{
      await page.locator('#begin').click();
      await page.waitForFunction(()=>!document.getElementById('caption').hidden&&document.getElementById('caption').textContent===voiceBank[101].text);
    };
    await first();
    if(lang!=='zh-CN'){
      const before=await page.evaluate(()=>week.state().age);
      await page.waitForTimeout(330);
      const age=await page.evaluate(()=>week.state().age);
      assert(Math.abs(age-before)<.001,'dub elapsed before decode');
    }
    await page.locator('#again').click();await page.locator('#cover').waitFor();
    await page.evaluate(()=>window.releaseDecode());
    await page.waitForTimeout(360);
    assert.equal(await page.evaluate(()=>spoken.length),0,'discarded intro started late');
    await first();
    await page.waitForFunction(()=>spoken.length===1);
    await page.locator('#again').click();await page.locator('#cover').waitFor();
    await page.waitForFunction(()=>spoken[0].ended);
    assert(await page.locator('#caption').isHidden());
    await first();
    await page.waitForFunction(()=>spoken.length===2&&spoken[1].ended);
    await page.waitForFunction(()=>week.state().key==='send');
    const state=await page.evaluate(()=>({duration:voiceBank[101].duration,played:spoken.map(x=>x.end-x.at)}));
    assert(state.played.length===2&&state.played[0]<state.duration&&state.played[1]>state.duration-.06,'restart duration');
    assert(await page.locator('#caption').isHidden());
    result.times=state;
    assert.equal(result.network,0);assert.deepEqual(result.errors,[]);
    result.passed=true;
  }catch(e){result.errors.push(e.message.slice(0,150));process.exitCode=1}
  finally{
    fs.writeFileSync(path.join(folder,lang+'-interrupt.json'),JSON.stringify(result,null,2));
    console.log(lang,result.passed,result.errors);await page.close();
  }
}
(async()=>{
  const list=process.argv.length>2?process.argv.slice(2):languages.slice();
  assert(list.every(l=>languages.includes(l)));
  const b=await chromium.launch({headless:true,args:['--enable-gpu','--use-angle=d3d11','--ignore-gpu-blocklist','--disable-background-networking','--enable-unsafe-swiftshader']});
  try{for(const lang of list)await check(b,lang)}finally{await b.close()}
})().catch(e=>{console.error(e.message.slice(0,140));process.exitCode=1});
