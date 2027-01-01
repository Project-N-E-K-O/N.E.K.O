'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
const {chromium}=require('playwright');
const langs=['zh-CN','zh-TW','en','ja','ko','ru','pt','es'];
const root=require('../paths.cjs').release;
const timings=require('./timeline.cjs').schedules();
const test=path.join(process.env.YUI_WEEK_QA||path.join(require('../paths.cjs').home,'qa-w2'),'gallery');
fs.mkdirSync(test,{recursive:true});
const here=file=>path.join(test,file);
const published=path.join(root,'index.html');
function prepare(){
  // Open the release in place. Only the intentionally broken fixture and
  // a few diagnostic images go to the QA directory, never the movie files.
  assert.equal(Object.keys(timings).length,32,'Wait for 32 synchronized render timelines');
  const html=fs.readFileSync(published,'utf8');
  assert(html.includes('const schedules='+JSON.stringify(timings)+';'),'Refresh the published gallery timeline first');
  assert(html.includes('const expired=new Set([]);'),'Gallery still excludes a previous export');
  for(const item of ['found.png','stage.html','first-minute.html','listening.html','props.png'])
    assert(fs.statSync(path.join(root,item)).isFile(),'Missing '+item);
  const clips=fs.readdirSync(path.join(root,'clips')).filter(file=>file.endsWith('.mp4'));
  assert.equal(clips.length,48,'Expected exactly six clips per language');
  for(const lang of langs){
    for(const type of ['forms','voices'])assert(fs.statSync(path.join(root,type,lang+'.js')).size>0);
    for(const scene of ['a','b','daily','live','first','meet']){
      const file=path.join(root,'clips',lang+'-'+scene+'.mp4');
      assert(fs.statSync(file).size>0,'Empty movie '+file);
    }
  }
}
async function testPage(browser,width,height,full){
 const p=await browser.newPage({viewport:{width,height},deviceScaleFactor:1,offline:true,isMobile:width<600,hasTouch:width<600});
 const errors=[];
 p.on('pageerror',e=>errors.push('page '+e.message));
 p.on('request',r=>{if(/^https?:/.test(r.url()))errors.push('network '+r.url())});
 p.setDefaultTimeout(18000);
 await p.goto(pathToFileURL(published).href);
 const check=async(fn)=>p.waitForFunction(fn);
 const value=async fn=>p.evaluate(fn);
 await check(()=>document.querySelectorAll('[data-line]').length===10&&movie.readyState>=2);
 assert.equal(await value(()=>movie.getAttribute('src')),'clips/zh-CN-a.mp4');
 assert(await value(()=>movie.paused&&take.paused));
 const bounds=await value(()=>[document.documentElement.scrollWidth,window.innerWidth,document.querySelector('.screen').offsetHeight,document.querySelector('.ticket').offsetHeight,Array.from(document.querySelectorAll('button,a')).filter(b=>b.scrollWidth>b.clientWidth+1).map(b=>b.outerHTML.slice(0,94))]);
 console.log(width,JSON.stringify(bounds));assert.equal(bounds[0],bounds[1]);
 if(full||[1024,320,431,963].includes(width))await p.screenshot({path:here('view-'+width+'.png'),fullPage:true});
 if(!full){await p.close();return}
 const click=s=>p.locator(s).click();
 await click('#bigPlay');
 await check(()=>!movie.paused&&movie.currentTime>.15);
 await click('[data-route=b]');await check(()=>!movie.paused&&movie.readyState>=2&&movie.currentTime>.12);
 await p.evaluate(t=>{movie.pause();movie.currentTime=t},timings['zh-CN-b'].marks['cue-1508-1']/1000);
 await check(()=>!movie.seeking);
 await click('[data-lang=ru]');await check(()=>movie.readyState>=2&&!movie.seeking&&movie.currentSrc.includes('ru-b.mp4'));
 assert(await p.evaluate(t=>Math.abs(movie.currentTime-t)<.04&&movie.paused,timings['ru-b'].marks['cue-1508-1']/1000));
 await click('#rewind');await check(()=>!movie.paused);
 await click('[data-line="1508"]');await check(()=>movie.paused&&!take.paused&&take.currentTime>.05);
 await p.selectOption('#dub','ja');await check(()=>movie.paused&&!take.paused&&document.querySelector('#local').textContent===window.YuiTakes.ja?.bank['1508'].text);
 assert(await value(()=>movie.currentSrc.includes('ja-b.mp4')&&document.querySelector('[aria-current]').dataset.line==='1508'));
 await p.waitForTimeout(155);await p.screenshot({path:here('choice-'+width+'.png'),fullPage:true});
 await click('#compare');await check(()=>!take.paused&&take.src===YuiTakes['zh-CN'].bank['1508'].src);
 await click('#next');await check(()=>!take.paused&&take.src===YuiTakes.ja.bank['1509'].src);
 await click('#prev');await click('#rewind');await check(()=>!movie.paused&&take.paused);
 await click('#live');await check(()=>movie.currentSrc.includes('/ja-live.mp4')&&!movie.paused&&document.querySelectorAll('[data-line]').length===12);
 await p.waitForFunction(()=>movie.readyState>=3);
 assert(await value(()=>movie.videoWidth>0&&movie.duration>0));
 await p.screenshot({path:here('live-'+width+'.png'),fullPage:true});
 await click('[data-lang=ko]');await check(()=>movie.currentSrc.includes('/ko-live.mp4')&&document.querySelector('#local').textContent===window.YuiTakes.ko?.bank['1'].text);
 assert.equal(await value(()=>document.getElementById('mode').textContent),require('./i18n/ko.json').labels.liveMode);
 await click('#dailyFilm');await check(()=>movie.currentSrc.includes('ko-daily.mp4')&&!movie.paused);
 assert.equal(await value(()=>document.getElementById('mode').textContent),require('./i18n/ko.json').labels.offline);
 await click('[data-lang=ja]');await check(()=>movie.currentSrc.includes('ja-daily.mp4')&&!movie.paused);
 await p.waitForTimeout(200);
 await p.screenshot({path:here('daily-'+width+'.png'),fullPage:true});
 const lineIds=()=>p.locator('[data-line]').evaluateAll(rows=>rows.map(row=>+row.dataset.line));
 assert.deepEqual(await lineIds(),[1,2,6,7,4,8,9,10,12,13,14,15]);
 await click('[data-chapter=extra]');assert.deepEqual(await lineIds(),[1602,3,5,11]);
 for(const id of [1602,3,5,11]){
   await click('[data-line="'+id+'"]');
   await p.waitForFunction(id=>take.src===YuiTakes.ja.bank[id].src&&!take.paused&&movie.paused,id);
 }
 await p.screenshot({path:here('extra-'+width+'.png'),fullPage:true});
 await click('[data-route=meet]');await check(()=>movie.currentSrc.includes('ja-meet.mp4')&&!movie.paused);
 assert.deepEqual(await lineIds(),[1601,1603,1604,1605,1606]);
 await click('[data-route=b]');await check(()=>movie.currentSrc.includes('ja-b.mp4')&&!movie.paused);
 assert.deepEqual(await lineIds(),[1501,1502,1503,1504,1505,1508,1509,1510,1511,1512]);
 await click('[data-line="1510"]');await check(()=>movie.paused&&!take.paused&&take.src===YuiTakes.ja.bank[1510].src);
 await click('#next');await check(()=>!take.paused&&take.src===YuiTakes.ja.bank[1511].src);
 assert.equal(await p.locator('#local').textContent(),await value(()=>YuiTakes.ja.bank[1511].text));
 await click('#next');await check(()=>!take.paused&&take.src===YuiTakes.ja.bank[1512].src);
 assert(await p.locator('#next').isDisabled());
 await click('[data-chapter=ten]');await click('[data-line="14"]');await check(()=>!take.paused&&movie.paused);
 for(const lang of langs){
   await p.selectOption('#dub',lang);
   await p.waitForFunction(k=>window.YuiTakes[k]?.bank['14']?.src===take.src&&document.querySelector('[aria-current]').dataset.line==='14',lang);
   assert.equal(await value(()=>document.getElementById('try').getAttribute('href')),'stage.html?lang='+lang+'&from=b#15');
   assert.equal(await value(()=>document.getElementById('daily').getAttribute('href')),'stage.html?lang='+lang+'&from=b#daily');
 }
 await click('[data-route=a]');await check(()=>!movie.paused&&take.paused&&movie.currentSrc.includes('es-a.mp4'));
 assert.deepEqual(await lineIds(),[1501,1502,1503,1504,1505,1506,1507,1510,1511,1512]);
 await click('[data-line="1504"]');await check(()=>movie.paused&&!take.paused);
 await click('#hear');await check(()=>movie.paused&&take.paused);
 await click('#try');await p.waitForURL('**/stage.html?lang=es&from=a#15');
 await p.waitForFunction(()=>window.candy&&!document.getElementById('begin').disabled);await p.goBack();await check(()=>movie.currentSrc.includes('es-a.mp4')&&document.querySelector('[aria-current]')?.dataset.line==='1504');
 const index=pathToFileURL(published).href;
 for(const scene of ['a','b','daily','live','meet']){
   await p.goto(index+'?lang=ja&scene='+scene);
   const src='ja-'+scene;
   await p.waitForFunction(v=>movie.currentSrc.includes(v+'.mp4')&&movie.readyState>=2,src);
   assert.equal(await value(()=>document.querySelector('[data-route][aria-pressed=true]').dataset.route),scene);
   assert.equal(await value(()=>document.getElementById('dub').value),'ja');
   assert(await value(()=>movie.paused&&take.paused));
   assert.equal(await p.locator('#movie').getAttribute('poster'),['a','b'].includes(scene)?'found.png':null);
   assert.equal(await value(()=>document.getElementById('first').getAttribute('href')),'stage.html?lang=ja&from='+scene+'#first');
   const t=scene==='meet'?'first':scene==='daily'||scene==='live'?'daily':'try';
   await click('#'+t);await p.waitForURL('**/stage.html?lang=ja&from='+scene+'#'+(t==='first'?'first':t==='daily'?'daily':'15'));
   await p.waitForFunction(()=>window.candy&&!document.getElementById('begin').disabled);
   if(scene==='daily'||scene==='b'){
     await click('#begin');
     if(scene==='daily'){
       await click('#routes [data-route=chapter13]');
       await p.waitForFunction(()=>document.querySelector('#routes [data-route=chapter13]').getAttribute('aria-current')==='true');
     }
     await click('#pause');await p.waitForFunction(()=>document.getElementById('desk').classList.contains('paused'));
     await click('#pause');await click('#again');
     await p.waitForFunction(()=>window.candy&&!document.getElementById('begin').disabled&&!document.getElementById('cover').hidden);
     await click('#begin');await click('#choose');
   }else await click('#leave');
   await p.waitForFunction(v=>document.getElementById('movie')?.currentSrc.includes(v+'.mp4')&&movie.readyState>=2,src);
   assert.equal(await value(()=>document.querySelector('[data-route][aria-pressed=true]').dataset.route),scene);
 }
 await p.goto(index+'?lang=constructor&scene=bogus');
 await check(()=>movie.currentSrc.includes('zh-CN-a.mp4')&&movie.readyState>=2);
 assert.deepEqual(errors,[]);console.log(width,'interaction passed');
 await p.close();
}
async function resilience(b){
 const p=await b.newPage({offline:true});
 const errors=[];p.on('pageerror',err=>errors.push(err.message));
 const src=fs.readFileSync(published,'utf8');
 const fault=src.replace("return 'clips/'","return 'absent/'").replace("script.src='voices/'","script.src='missing/'");
 fs.writeFileSync(here('fault.html'),fault);
 await p.goto(pathToFileURL(here('fault.html')).href+'?lang=en&scene=daily');
 await p.waitForFunction(()=>!document.getElementById('missing').hidden&&!document.getElementById('voiceError').hidden,null,{timeout:3500});
 assert.equal(await p.locator('#voiceError').textContent(),require('./i18n/en.json').labels.missingBank);
 assert(!/[\u4e00-\u9fff]/.test(await p.locator('body').innerText()));
 await p.locator('#retry').click();
 await p.waitForFunction(()=>!document.getElementById('missing').hidden,null,{timeout:3500});
 assert.deepEqual(errors,[]);console.log('missing local media and voice files handled');
 await p.close();
}
(async()=>{
 prepare();
 const b=await chromium.launch({headless:true,channel:'chrome',args:['--enable-unsafe-swiftshader']});
 try{
   const tests=[[1440,920,true],[390,844,true],[1024,768],[963,850],[960,800],[731,900],[431,880],[430,880],[360,800],[320,700]];
   for(const set of tests)await testPage(b,...set);
   await resilience(b);
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
