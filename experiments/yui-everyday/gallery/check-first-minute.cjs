'use strict';
// Review the standalone page in place, with production clips served from
// their real local file URLs. Does not write the distribution or copy films.
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const {pathToFileURL}=require('node:url');
const {chromium}=require('playwright');
const {release}=require('../paths.cjs');
const src=pathToFileURL(path.join(__dirname,'first-minute.html')).href;
const markup=fs.readFileSync(path.join(__dirname,'first-minute.html'),'utf8')
  .replace('<head>','<head><base href="'+pathToFileURL(release+path.sep).href+'">');
const languages=['zh-CN','zh-TW','en','ja','ko','ru','es','pt'];
const partial=process.argv.includes('--allow-pending-meet');
async function viewport(b,width){
 const p=await b.newPage({viewport:{width,height:width<500?812:920},isMobile:width<500,
  hasTouch:width<500,offline:true});
 await p.route('**/first-minute.html*',r=>r.fulfill({body:markup,contentType:'text/html'}));
 p.setDefaultTimeout(7000);
 const errors=[];
 p.on('pageerror',e=>errors.push(e.message));
 p.on('request',e=>{if(/^https?:/i.test(e.url()))errors.push('external request')});
 let reviewed=0,missing=0;
 for(const lang of languages){
  await p.goto(src+'?lang='+lang);
  for(const scene of ['first','meet','live']){
   if(scene!=='first')await p.locator('[data-scene="'+scene+'"]').click();
   const file=lang+'-'+scene+'.mp4';
   await p.waitForFunction(name=>movie.currentSrc.endsWith('/'+name)&&(movie.readyState>1||movie.error),file);
   const result=await p.evaluate(()=>{
    const out=Array.from(document.querySelectorAll('button,nav,.copy,.line,#path,#topic,a,article,#cues dt,#cues dd,#prototype'))
      .filter(n=>n.offsetWidth&&n.scrollWidth>n.clientWidth+2).map(n=>n.tagName+'.'+n.id);
    return {lang:document.documentElement.lang,chosen:document.querySelector('[aria-pressed=true]').dataset.scene,
      breaks:document.documentElement.scrollWidth>innerWidth+1,clip:movie.getAttribute('src'),
      card:document.querySelector('.stage').getAttribute('href'),
      back:document.querySelector('.back').getAttribute('href'),out,error:!!movie.error,
      native:/\p{Script=Han}/u.test(document.title+' '+document.body.innerText)};
   });
   assert.equal(result.lang,lang);assert.equal(result.chosen,scene);assert.equal(result.clip,'clips/'+file);
   assert.equal(result.card,'stage.html?lang='+lang+'&from=meet#first');
   assert.equal(result.back,'index.html?lang='+lang+'&scene=meet');
   assert.equal(result.breaks,false,width+' '+lang+' '+scene);
   assert.deepEqual(result.out,[],width+' '+lang+' '+scene);
   if(!['zh-CN','zh-TW','ja'].includes(lang))assert.equal(result.native,false,lang);
   assert.equal(await p.locator('#prototype').isVisible(),scene==='meet');
   if(scene==='first'){
    assert.match(await p.locator('[data-label=tapBody]').textContent(),/17/);
    const delays=await p.locator('[data-label=gapBody]').textContent();
    for(const n of ['5','33','38'])assert(delays.includes(n));
    assert.deepEqual(await p.locator('.gesture').evaluateAll(rows=>rows.map(r=>r.dataset.key)),
      ['curious','listening','shy','aside','giggle']);
    assert.equal(await p.locator('.watchCue').count(),3);
    assert.deepEqual(await p.locator('#actions em').allTextContents(),require('../runtime-proof/first-copy.cjs')[lang].reaction);
   }else if(scene==='meet'){
    const {voice,ui}=require('../locales/'+lang+'.json');
    const reply=voice['1603'].split('|').join(['zh-CN','zh-TW','ja'].includes(lang)?'':' ');
    assert.equal(await p.locator('.exchange p').textContent(),ui.no);
    assert.equal(await p.locator('.exchange strong').textContent(),reply);
    assert.equal(await p.locator('.prompt strong').textContent(),ui.sample);
    assert.equal(await p.locator('#actions a').getAttribute('href'),result.card);
   }
   if(result.error){
    assert(partial&&scene==='meet'&&!fs.existsSync(path.join(release,'clips',file)),file+' cannot play');
    assert(await p.locator('#failed').isVisible());missing++;continue;
   }
   const cueCount=scene==='first'?2:scene==='live'?5:0;
   assert.equal(await p.locator('#actions button').count(),cueCount);
   if(width===390 || lang==='zh-CN'){
    await p.locator('#bigPlay').click();
    await p.waitForFunction(()=>!movie.paused&&movie.controls&&movie.currentTime>0);
    for(let i=0;i<cueCount;i++){
     const cue=p.locator('#actions button').nth(i);
     const t=Number(await cue.getAttribute('data-at'));
     await cue.click();await p.waitForFunction(time=>!movie.seeking&&!movie.paused&&Math.abs(movie.currentTime-time)<1,t);
    }
    await p.evaluate(()=>movie.pause());
   }
   reviewed++;
  }
  if(width===390||lang==='zh-CN'){
   for(const [key,time] of [['listening',12.45],['shy',18.36],['aside',5.48]]){
    await p.locator('[data-scene=first]').click();
    await p.locator('[data-key='+key+'] .watchCue').click();
    await p.waitForFunction(t=>movie.currentSrc.endsWith('-live.mp4')&&!movie.seeking&&!movie.paused&&
      Math.abs(movie.currentTime-t)<1.5&&document.querySelector('[data-scene=live]').getAttribute('aria-pressed')==='true',time);
    await p.evaluate(()=>movie.pause());
   }
  }
 }
 await p.selectOption('#lang','ja');
 await p.waitForFunction(()=>document.documentElement.lang==='ja'&&location.hash==='#live'&&movie.currentSrc.endsWith('/ja-live.mp4'));
 assert.deepEqual(errors,[]);
 await p.close();
 console.log(width+'px / '+reviewed+' playable / '+missing+' pending / 24 layouts');
}
(async()=>{
 const b=await chromium.launch({headless:true,channel:'chromium'});
 try{await Promise.all([320,390,1440].map(w=>viewport(b,w)))}finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
