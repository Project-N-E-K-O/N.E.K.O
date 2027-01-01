'use strict';
// Read-only against the production media. The temporary pages are isolated
// in the QA directory, including the simulated no-timeline page.
const {chromium}=require('playwright');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
const {release}=require('../paths.cjs');
const table=require('./timeline.cjs').schedules();
const temp=path.join(process.env.YUI_WEEK_QA||path.join(require('../paths.cjs').home,'qa-w2'),'clock');
fs.mkdirSync(temp,{recursive:true});
const local=file=>path.join(temp,file);
function noTimeline(html){
  const fallback=html.replace('const schedules='+JSON.stringify(table)+';','const schedules={};');
  assert(fallback.includes('const schedules={};'));
  return fallback;
}
function fixture(name,html){
  const url=pathToFileURL(release+path.sep).href;
  const file=local(name+'.html');
  fs.writeFileSync(file,html.replace('<head>','<head><base href="'+url+'">'));
  return pathToFileURL(file).href;
}
async function run(){
  assert.equal(Object.keys(table).length,32,'Missing synchronized film(s)');
  for(const [key,{marks}] of Object.entries(table)){
    if(!/-[ab]$/.test(key))continue;
    const gap=marks['say-1511']-marks['end-1510'];
    assert(Math.abs(gap-2160)<=60,key+' media gap before 1511: '+gap+'ms');
    assert(marks['end-1511']<=marks.invitation&&marks.invitation<=marks['guide-open']&&marks['guide-open']<marks['say-1512'],key+' guide order');
  }
  const file=path.join(release,'index.html');
  const original=fs.readFileSync(file,'utf8');
  const synced=pathToFileURL(file).href,fallback=fixture('fallback',noTimeline(original));
  const browser=await chromium.launch({channel:'chrome',headless:true});
  try{
    const page=await browser.newPage({offline:true});
    page.setDefaultTimeout(12000);
    const errs=[];page.on('pageerror',e=>errs.push(e.message));
    const ready=k=>page.waitForFunction(k=>movie.currentSrc.endsWith('/'+k+'.mp4')&&movie.currentSrc===movie.src&&movie.readyState>=2&&!movie.seeking,k);
    const select=lang=>page.evaluate(l=>document.querySelector('[data-lang="'+l+'"]').click(),lang);
    async function jump(ms){
      await page.evaluate(ms=>{movie.pause();movie.currentTime=ms/1000},ms);
      await page.waitForFunction(()=>!movie.seeking&&movie.readyState>=2);
    }
    const time=()=>page.evaluate(()=>movie.currentTime*1000);
    const languages=['zh-CN','ko','en','pt','es','zh-TW','ru','ja','zh-CN'];
    let checks=0,maxError=0;
    for(const [scene,line] of Object.entries({a:1507,b:1509,meet:1604,daily:14})){
      await page.goto(synced+'?lang=zh-CN&scene='+scene);
      await ready('zh-CN-'+scene);
      const cue='cue-'+line+'-1',intervals=[[cue,'end-'+line]];
      // Keep a language change in the same beat of the ending, even when
      // the second phrase in the target dub starts much later.
      if(scene==='a'||scene==='b')intervals.push(
        ['end-1510','line-1511'],['say-1511','cue-1511-1'],
        ['cue-1511-1','end-1511'],['end-1511','invitation']
      );
      for(const [start,hi] of intervals)for(let i=1;i<languages.length;i++){
        const before=languages[i-1]+'-'+scene,after=languages[i]+'-'+scene;
        const a=table[before],b=table[after];
        const lo=start===cue&&(!a.marks[start]||!b.marks[start])?'say-'+line:start;
        const stamp=t=>t.marks[lo]+(t.marks[hi]-t.marks[lo])*.37;
        assert([a,b].every(t=>t.marks[lo]<t.marks[hi]),before+' to '+after+' missing '+lo+'/'+hi);
        await jump(stamp(a));await select(languages[i]);await ready(after);
        const err=Math.abs(await time()-stamp(b));
        maxError=Math.max(maxError,err);
        assert(err<20,before+' to '+after+' at '+lo+' '+err+'ms');
        assert(await page.evaluate(()=>movie.paused&&take.paused));
        checks++;
      }
      if(scene==='a'||scene==='b'){
        const key='zh-CN-'+scene,other='en-'+scene;
        await jump(table[key].marks['guide-open']);await select('en');await ready(other);
        const drift=Math.abs(await time()-table[other].marks['guide-open']);
        assert(drift<20,scene+' guide click drift '+drift+'ms');
      }
    }
    // The long quiet interval before the last daily reaction stays quiet.
    const midpoint=key=>(table[key].marks['end-14']+table[key].marks['line-15'])/2;
    await jump(midpoint('zh-CN-daily'));await select('ru');await ready('ru-daily');
    assert(Math.abs(await time()-midpoint('ru-daily'))<25);
    const midpoint14=t=>(t.marks['say-14']+t.marks['end-14'])/2;
    const ruDailyMs=midpoint14(table['ru-daily']);
    await jump(ruDailyMs);
    await page.evaluate(()=>{for(const x of ['en','zh-TW','ko','es','ja'])document.querySelector('[data-lang="'+x+'"]').click()});
    await ready('ja-daily');const day14=await time();
    assert(Math.abs(day14-midpoint14(table['ja-daily']))<20,day14.toString());
    await page.evaluate(()=>{document.querySelector('[data-lang=ko]').click();document.querySelector('#rewind').click();document.querySelector('[data-lang=pt]').click()});
    await ready('pt-daily');await page.waitForFunction(()=>!movie.paused&&movie.currentTime>.05);
    assert(await time()<1500);
    // Last intent wins, even with queued play promises and metadata callbacks.
    await page.evaluate(()=>{
      document.querySelector('#rewind').click();
      document.querySelector('[data-lang=ja]').click();
      document.querySelector('#hear').click();
    });
    await ready('ja-daily');
    await page.waitForFunction(()=>movie.paused&&!take.paused&&take.currentTime>.08);
    await page.evaluate(()=>{document.querySelector('#rewind').click();document.querySelector('[data-lang=es]').click()});
    await ready('es-daily');await page.waitForFunction(()=>!movie.paused&&take.paused);
    // A playing swap may start from a paused seek; it must never restart at zero.
    await jump(table['es-daily'].marks['say-14']+150);
    await page.evaluate(async()=>{await movie.play();document.querySelector('[data-lang=ja]').click()});
    await ready('ja-daily');await page.waitForFunction(t=>!movie.paused&&movie.currentTime*1000>=t,table['ja-daily'].marks['say-14']);
    assert(await time()<table['ja-daily'].marks['end-14']+100);
    await page.goto(fallback+'?lang=zh-CN&scene=b');await ready('zh-CN-b');
    await page.evaluate(()=>movie.currentTime=movie.duration*.37);
    await page.waitForFunction(()=>!movie.seeking);await select('ja');await ready('ja-b');
    assert(await page.evaluate(()=>Math.abs(movie.currentTime/movie.duration-.37)<.001));
    assert.deepEqual(errs,[]);
    console.log({checks,maxErrorMs:maxError,ruDailyMs,jaDailyMs:day14,quiet:true,races:true,fallback:true});
  }finally{await browser.close()}
}
run().catch(e=>{console.error(e);process.exitCode=1});
