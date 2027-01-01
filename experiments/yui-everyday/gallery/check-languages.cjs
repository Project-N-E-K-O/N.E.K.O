'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
const {chromium}=require('playwright');
const {release}=require('../paths.cjs');
const test=path.join(process.env.YUI_WEEK_QA||path.join(require('../paths.cjs').home,'qa-w2'),'languages');
fs.mkdirSync(test,{recursive:true});
const file=name=>path.join(test,name);
const pageFile=path.join(release,'index.html');
const html=fs.readFileSync(pageFile,'utf8');

const langs=['en','es','ru','pt','ko','ja','zh-CN','zh-TW'];
const index=pathToFileURL(pageFile).href;
async function inspect(p,lang,w){
  const data=await p.evaluate(()=>{
    const out=[...document.querySelectorAll('a,button,select,.cap,.heading,#now,.tools,.chapters,#detail')].filter(node=>node.clientWidth&&node.scrollWidth>node.clientWidth+2);
    const text=document.title+' '+document.body.innerText+' '+[...document.querySelectorAll('[aria-label],[title]')].map(v=>v.title+' '+v.getAttribute('aria-label')).join(' ');
    const id=document.querySelector('[aria-current]').dataset.line;
    return {out:out.map(v=>v.textContent),lang:document.documentElement.lang,match:document.querySelector('#local').textContent===YuiTakes[document.documentElement.lang].bank[id].text,
      overflow:document.documentElement.scrollWidth-window.innerWidth,haveChinese:/[\u4e00-\u9fff]/.test(text),hid:document.querySelector('#original').hidden,
      urls:['first','guide','try','daily','firstFilm','audition','days'].map(k=>document.getElementById(k).getAttribute('href'))};
  });
  assert.equal(data.lang,lang);assert(data.hid);
  if(['en','ru','pt','es','ko'].includes(lang))assert(!data.haveChinese,lang+' still has Chinese');
  assert(data.match,lang+' text');
  assert.deepEqual(data.urls,['stage.html?lang='+lang+'&from=daily#first','first-minute.html?lang='+lang,'stage.html?lang='+lang+'&from=daily#15','stage.html?lang='+lang+'&from=daily#daily','clips/'+lang+'-first.mp4','listening.html?lang='+lang,'days/index.html?lang='+lang+'&day=1']);
  if(data.out.length||data.overflow)console.warn(w,lang,data.out,data.overflow);
  return !data.overflow&&!data.out.length;
}
(async()=>{
 const b=await chromium.launch({headless:true,channel:'chrome'});
 try{
   const p=await b.newPage({offline:true});
   const errors=[];p.on('pageerror',e=>errors.push(e.message));p.on('request',r=>{if(/^https?:/.test(r.url()))errors.push(r.url())});
   const widths=[1440,390,320,1024,730,963,480,365,731];
   let checks=0;
   for(const w of widths){
     await p.setViewportSize({width:w,height:850});
     await p.goto(index+'?lang=en&scene=daily');
     await p.waitForFunction(()=>movie.readyState>=2&&window.YuiTakes.en?.bank);
     for(const code of langs){
       await p.evaluate(code=>document.querySelector('[data-lang="'+code+'"]').click(),code);
       await p.waitForFunction(code=>window.YuiTakes[code]?.bank&&movie.currentSrc.endsWith('/'+code+'-daily.mp4')&&movie.readyState>=2,code);
       if(await inspect(p,code,w))checks++;
       if(process.env.YUI_GALLERY_SHOTS==='1'&&[1440,390].includes(w))await p.screenshot({path:file(code+'-'+w+'.png'),fullPage:true,animations:'disabled'});
     }
   }
   await p.goto(index+'?lang=en&scene=daily');
   await p.waitForFunction(()=>movie.readyState>=2&&window.YuiTakes.en?.bank);
   assert(!await p.evaluate(()=>!!YuiTakes['zh-CN']));
   await p.click('#compare');
   await p.waitForFunction(()=>!document.querySelector('#original').hidden&&!take.paused);
   assert(await p.evaluate(()=>document.querySelector('#original').textContent===YuiTakes['zh-CN'].bank[1].text));
   await p.click('#next');
   await p.waitForFunction(()=>document.querySelector('#original').hidden&&take.src===YuiTakes.en.bank[2].src);
   await p.selectOption('#dub','es');
   await p.waitForFunction(()=>window.YuiTakes.es?.bank&&take.src===YuiTakes.es.bank[2].src);
   // Rehearsal text is embedded in the page, so compare every alternate
   // against its locale even when its recording is still in production.
   const missing=file('missing.html');
   fs.writeFileSync(missing,html.replace("return 'clips/'","return 'absent/'").replace("script.src='voices/'","script.src='absent/'"));
   for(const lang of langs){
     await p.goto(index+'?lang='+lang+'&scene=live');
     await p.waitForFunction(k=>movie.readyState>=2&&movie.currentSrc.endsWith('/'+k+'-live.mp4'),lang);
     assert.equal(await p.locator('#mode').textContent(),require('./i18n/'+lang+'.json').labels.liveMode);
     await p.goto(pathToFileURL(path.join(release,'clips',lang+'-first.mp4')).href);
     await p.waitForFunction(()=>document.querySelector('video')?.readyState>=1);
     await p.goto(pathToFileURL(missing).href+'?lang='+lang+'&scene=meet');
     await p.waitForFunction(()=>!document.getElementById('missing').hidden&&!document.getElementById('voiceError').hidden);
     const {voice,ui}=require('../locales/'+lang+'.json');
     const own=require('./i18n/'+lang+'.json');
     assert.equal(await p.locator('h1').textContent(),ui.seat);
     assert.equal(await p.locator('#voiceError').textContent(),own.labels.missingBank);
     assert.equal(await p.locator('#first').getAttribute('href'),'stage.html?lang='+lang+'&from=meet#first');
     const lines=await p.evaluate(()=>{
       const seen={};
       function collect(){
         for(const el of document.querySelectorAll('[data-line]'))seen[el.dataset.line]=el.title;
       }
       collect();
       for(const target of ['[data-route=a]','[data-route=b]','[data-route=daily]','[data-chapter=extra]']){
         document.querySelector(target).click();
         collect();
       }
       return seen;
     });
     assert.deepEqual(Object.keys(lines),Object.keys(voice));
     assert.equal(Object.keys(lines).length,33);
     assert.equal(await p.locator('[data-route="a"] span').textContent(),ui.a);
     assert.equal(await p.locator('[data-route="b"] span').textContent(),ui.b);
     await p.locator('[data-route="b"]').click();
     assert.equal(await p.locator('[data-line][aria-current]').getAttribute('data-line'),'1501');
     assert.equal(await p.locator('#try').getAttribute('href'),'stage.html?lang='+lang+'&from=b#15');
     assert.equal(await p.locator('#days').getAttribute('href'),'days/index.html?lang='+lang+'&day=1');
     for(const [id,txt] of Object.entries(voice)){
       assert.equal(lines[id],txt.split('|').map(x=>x.trim()).join(/^(zh|ja)/.test(lang)?'':' '));
     }
   }
   assert.deepEqual(errors,[]);console.log('Passed',checks,'of',langs.length*widths.length,'layouts, all translated lines, optional Chinese and 16 first/live videos');
   assert.equal(checks,langs.length*widths.length);
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
