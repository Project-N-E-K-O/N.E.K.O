'use strict';
// YUI_LANG=... node qa/chat-controls-i18n/prefill.cjs [output-directory] [--live]
// Run from the first animation frame. A settled screenshot alone misses the
// restored draft and the unselected orb briefly painting over one another.
const {chromium}=require('playwright');
const {pathToFileURL}=require('node:url');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {lang,practice}=require('../../chat-controls-i18n/index.cjs');
const live=process.argv.includes('--live');
const out=process.argv[2]&&!process.argv[2].startsWith('--')&&path.join(path.resolve(process.argv[2]),lang);
if(out)fs.mkdirSync(out,{recursive:true});
async function test(){
  const browser=await chromium.launch({headless:true,args:['--disable-background-networking']});
  const failures=[];
  try{
    const page=await browser.newPage({viewport:{width:1280,height:720},offline:true,serviceWorkers:'block'});
    page.on('pageerror',e=>failures.push(e.message));
    await page.route(/^https?:/,r=>{failures.push('network');return r.abort()});
    if(live){
      const file=path.join(require('../../build-core.cjs').out,lang+'-week1.html');
      await page.goto(pathToFileURL(file).href+'#day=1',{timeout:90000});
      await page.evaluate(()=>week.ready);
    }else{
      await page.setContent('<!doctype html><html lang="'+lang+'"><meta charset="utf-8">'+
        '<style>body{margin:0;background:#edf6ff;overflow:hidden}#host{position:absolute;inset:0;width:1600px;height:900px;transform-origin:0 0;transform:scale(.8);pointer-events:none}</style>'+
        '<body><div id=host></div>'+require('../../chat.cjs')()+'</body></html>');
    }
    await page.evaluate(({live,draft})=>{
      const test=window.qa={samples:[],errors:[],events:[]};
      function inspect(){
        const frame=document.querySelector(live?'[data-part="chat"] iframe':'iframe');
        if(frame&&getComputedStyle(frame).opacity!=='0'){
          const d=frame.contentDocument,win=frame.contentWindow;
          const input=d.querySelector('textarea.composer-input'),send=d.querySelector('button[data-face=send]');
          if(input){
            const speech=d.querySelector('.compact-chat-speech');
            const speechStyle=speech&&win.getComputedStyle(speech);
            const ghost=speechStyle&&speechStyle.visibility!=='hidden'?Number(speechStyle.opacity):0;
            const paw=Number(win.getComputedStyle(d.querySelector('.compact-orb-paw')).opacity);
            const plus=d.querySelector('.compact-input-tool-plus');
            const separate=send&&plus&&plus.getBoundingClientRect().right<send.getBoundingClientRect().left+5;
            test.initial??=performance.now();
            const time=Math.round(performance.now()-test.initial);
            const state={time,ghost,paw,separate,filled:input.value===draft};
            test.samples.push(state);
            if(ghost>0||paw<.99||!separate||!state.filled)test.errors.push(state);
          }
        }
        if(!test.end)requestAnimationFrame(inspect);
      }
      requestAnimationFrame(inspect);
    },{live,draft:practice.draft});
    if(live)await page.click('#begin');
    else await page.evaluate(async()=>{window.demo=await WeekParts.chat(document.querySelector('#host'),k=>qa.events.push(k),{day:1})});
    await page.waitForFunction(()=>qa.samples.at(-1)?.time>=720,null,{timeout:30000});
    if(out)await page.screenshot({path:path.join(out,live?'live-prefill.jpg':'prefill.jpg'),quality:91});
    const a=await page.evaluate(()=>{qa.end=true;return qa});
    if(out)fs.writeFileSync(path.join(out,live?'live-prefill.json':'prefill.json'),JSON.stringify(a,null,2));
    assert(a.samples.length>=2);
    assert.deepEqual(a.errors.slice(0,3),[]);
    await page.frameLocator(live?'[data-part="chat"] iframe':'iframe').locator('button[data-face=send]').click({timeout:9000});
    if(live)await page.waitForFunction(()=>week.state().step==='afterSend'||week.state().step==='plus');
    else await page.waitForFunction(()=>qa.events.includes('send'));
    await page.waitForTimeout(1170);
    const after=await page.evaluate(()=>{
      const doc=document.querySelector('[data-part="chat"] iframe,iframe').contentDocument;
      const speech=doc.querySelector('.compact-chat-speech');
      return {ready:!doc.documentElement.hasAttribute('data-lesson-prefill'),
        empty:!doc.querySelector('textarea.composer-input').value,
        restored:doc.defaultView.getComputedStyle(speech).visibility==='visible',
        plus:!!doc.querySelector('.compact-input-tool-toggle[data-face="plus"]')};
    });
    assert.deepEqual(after,{ready:true,empty:true,restored:true,plus:true});
    assert.deepEqual(failures,[]);
    console.log(lang,live?'live':'fixture',a.samples.length,'frames',a.samples.at(-1).time+'ms','sent');
  }finally{await browser.close()}
}
test().catch(e=>{console.error(lang,e);process.exitCode=1});
