'use strict';
// Normal (non-film) playback exercises the audio clock, pauses, keyboard
// focus and the final episode handoff. No virtual camera or save location.
const {chromium}=require('playwright');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
const {languages,out}=require('../../build-core.cjs');
const {home}=require('../../../yui-everyday/paths.cjs');
const review=path.join(home,'week2-check');
fs.mkdirSync(review,{recursive:true});
async function run(b,lang,day){
 const p=await b.newPage({offline:true,viewport:{width:1280,height:720}});
 p.setDefaultTimeout(18000);
 const errors=[];
 p.on('pageerror',e=>errors.push(e.message));
 try{
   const name=pathToFileURL(path.join(out,lang+'-week2.html')).href;
   await p.goto(name+'#'+day);
   await p.waitForFunction(()=>window.candy);
   await p.evaluate(()=>candy.ready);
   assert.equal(await p.evaluate(()=>document.documentElement.lang),lang);
   await p.locator('#begin').click();
   await p.waitForFunction(()=>!document.querySelector('#caption').hidden);
   const caption=await p.locator('#caption').innerText();
   assert(caption.length);
   await p.locator('#pause').click();
   assert(await p.evaluate(()=>candy.state().paused));
   const paused=await p.evaluate(()=>candy.state().age);
   await p.waitForTimeout(150);assert.equal(await p.evaluate(()=>candy.state().age),paused);
   const mute=p.locator('#mute'),original=await mute.innerText();
   await mute.click();assert.notEqual(await mute.innerText(),original);await mute.click();
   await p.locator('#pause').click();
   await p.waitForFunction(()=>!candy.state().paused);
   await p.locator('#again').click();
   await p.waitForFunction(()=>window.candy&&document.getElementById('begin')&&!document.getElementById('begin').disabled);
   assert(await p.locator('#cover').isVisible());
   const back=p.waitForRequest(r=>r.url().includes('index.html?lang='+lang+'&day='+day));
   await p.locator('#leave').click({noWaitAfter:true});
   await back;
   assert.deepEqual(errors,[]);
   console.log(lang,day,'real audio clock, pause, mute, replay and back OK');
 }finally{await p.close()}
}
(async()=>{
 const b=await chromium.launch({channel:'chrome',headless:true,args:['--enable-unsafe-swiftshader']});
 try{
   const selected=process.argv[2]?process.argv[2].split(','):languages;
   for(let i=0;i<selected.length;i++)await run(b,selected[i],8+(i%7));
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
