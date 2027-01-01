'use strict';
// YUI_LANG=... node qa/chat-controls-i18n/check.cjs [output-directory]
// Exercises the original React and floating controls in an isolated fixture.
const {chromium}=require('playwright');
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const {lang,locale,practice}=require('../../chat-controls-i18n/index.cjs');
const storyFile=path.join(__dirname,'../../week1-text',lang+'.json');
const {iceOptions,voice}=fs.existsSync(storyFile)?require(storyFile):{};
const out=process.argv[2]&&path.join(path.resolve(process.argv[2]),lang);
if(out)fs.mkdirSync(out,{recursive:true});

async function run(){
  const browser=await chromium.launch({headless:true,args:['--disable-background-networking']});
  const failures=[], report={};
  try{
    const page=await browser.newPage({viewport:{width:1600,height:900},offline:true,serviceWorkers:'block'});
    page.setDefaultTimeout(4000);
    page.on('pageerror',e=>{failures.push(e.message);console.error(e.message);});
    await page.route(/^https?:/,r=>{failures.push('network');return r.abort()});
    await page.setContent('<!doctype html><html lang="'+lang+'"><meta charset="utf-8">'+
      '<style>body{margin:0;background:#edf6ff;overflow:hidden}#host{position:absolute;inset:0;pointer-events:none}</style>'+
      '<body><div id=host></div>'+require('../../controls.cjs')()+require('../../chat.cjs')()+'</body></html>');
    await page.evaluate(()=>{
      const deny=()=>{throw Error('Media access during offline test')};
      Object.defineProperty(navigator,'mediaDevices',{value:{getDisplayMedia:deny,getUserMedia:deny,enumerateDevices:deny}});
    });
    const wait=ms=>page.waitForTimeout(ms);
    async function mount(type,day,opts={}){
      await page.evaluate(async ({type,day,opts})=>{
        window.demo?.destroy();
        window.log=[];
        window.demo=await WeekParts[type](document.getElementById('host'),(k,v)=>{if(k!=='move')log.push([k,v])},{day,...opts});
      },{type,day,opts});
      await wait(type==='chat'?410:515);
    }
    async function hover(key){
      await page.waitForFunction(k=>!!demo.targets()[k]?.getBoundingClientRect().width,key);
      const p=await page.evaluate(k=>{
        const el=demo.targets()[k],doc=el.ownerDocument,frame=doc.defaultView.frameElement;
        const rect=el.getBoundingClientRect();
        let x=rect.x+rect.width/2,y=rect.y+rect.height/2;
        const hit=doc.elementFromPoint(x,y);
        if(!el.contains(hit))throw Error('Obscured '+k+' by '+hit?.outerHTML.slice(0,150));
        if(frame){
          const r=frame.getBoundingClientRect();
          x=r.x+x*r.width/frame.offsetWidth;y=r.y+y*r.height/frame.offsetHeight;
          if(document.elementFromPoint(x,y)!==frame)throw Error('Cut off '+k);
        }
        return [x,y];
      },key);
      await page.mouse.move(...p,{steps:4});
      return p;
    }
    async function click(key,ms=290){
      const p=await hover(key);await page.mouse.click(...p);await wait(ms);
    }
    async function snap(n){
      const data=await page.evaluate(()=>{
        const frame=document.querySelector('iframe'),d=frame?.contentDocument||document;
        const root=frame?d.body:document.querySelector('[data-week-controls]');
        const all=[...root.querySelectorAll('*')].filter(e=>e.clientWidth&&e.clientHeight);
        const out=[];
        for(const e of all){
          if(e.children.length||!e.innerText?.trim())continue;
          if(e.scrollWidth>e.clientWidth+2||e.scrollHeight>e.clientHeight+5)
            out.push([e.className,e.innerText,e.scrollWidth,e.clientWidth,e.scrollHeight,e.clientHeight]);
        }
        const labels=[...new Set([...root.querySelectorAll('[aria-label],[title],[placeholder]')].flatMap(e=>
          ['aria-label','title','placeholder'].map(k=>e.getAttribute(k))).filter(Boolean))];
        const bubbles=[...root.querySelectorAll('.compact-export-history-bubble,.composer-galgame-option')]
          .map(e=>[e.innerText,...['top','right','bottom','left'].map(k=>Math.round(e.getBoundingClientRect()[k]))]);
        return {lang:d.documentElement.lang,labels,text:root.innerText,events:log,overflow:out,bubbles};
      });
      report[n]=data;
      if(data.lang!==lang)failures.push(n+' lang');
      for(const [text,top,right,bottom,left] of data.bubbles)
        if(top<224||right>671||bottom>761||left<89)failures.push(n+' clipping '+text);
      for(const line of data.labels.concat(data.text.split('\n'))){
        if(!['zh-CN','zh-TW','ja'].includes(lang)&&/[\u4e00-\u9fff]/.test(line))failures.push(n+' CJK '+line);
        if(/\{\{\w+\}\}|^(chat|buttons|avatarMenu|microphone|settings|common|app)\.[\w.]+$/.test(line))failures.push(n+' missing '+line);
      }
      if(out)await page.screenshot({path:path.join(out,n+'.jpg'),quality:86});
      return data;
    }
    const event=async(k,v=true)=>assert(await page.evaluate(([k,v])=>log.some(([name,x])=>name===k&&x===v),[k,v]),'Missing '+k+' event');
    await mount('chat',1);
    const greeting=await snap('greeting');
    if(voice)assert.equal(practice.greeting,voice[101]);
    assert(greeting.text.includes(practice.greeting));
    assert.equal(await page.frameLocator('iframe').locator('textarea').first().inputValue(),practice.draft);
    await click('send',1200);await event('send');
    assert((await snap('sent')).text.includes(practice.draft));
    await page.mouse.move(500,460,{steps:6});await click('plus',650);
    await hover('sugar');await wait(695);await snap('tools');await click('sugar');await event('sugar');await click('sugar');await event('sugar',false);
    const firstChoices=iceOptions?.[1]?.slice(1)||[practice.guess,practice.mind];
    await mount('chat',1,{question:voice?.[112]||practice.greeting,choices:firstChoices});
    await snap('ice');await click('one');await event('one');await snap('picked');
    const choices=iceOptions?.[2]?.slice(1)||[practice.mind,practice.guess];
    await mount('chat',2,{choices});await click('history',650);
    const history=await snap('history');
    assert(history.text.includes(practice.mind)&&history.text.includes(practice.guess));
    await click('history',560);await click('plus',640);await click('paw');await event('paw');
    await snap('paw');await click('paw');await event('paw',false);
    await page.evaluate(s=>demo.do('appendGuess',s),voice?.[205]||practice.mind);
    await hover('inspire');await wait(695);await snap('inspire');
    await click('inspire',730);await event('inspire');await snap('ideas');
    await click('B',535);await event('B');
    await page.evaluate(s=>demo.do('reply',s),voice?.[212]||practice.guess);await wait(420);await snap('answer');
    await mount('controls',3);await click('micArrow');
    const mic=await snap('mic');
    assert(mic.text.includes(locale.buttons.screenShare)&&mic.text.includes(locale.app.screenSource.choosePrompt));
    assert(!mic.overflow.some(([key,w,sw,cw])=>key.includes('sub-label')&&sw>cw+2));
    await click('closeMic');await click('star');await snap('quick');
    await click('settings',490);await click('few');await event('frequency',60);
    const topics=await snap('settings');
    assert(topics.text.includes(locale.settings.toggles.proactiveVisionChat));
    assert(topics.text.includes(locale.avatarMenu.settings.chat.freqLow));
    assert(topics.labels.includes(locale.avatarMenu.settings.chat.frequency));
    await click('voice');await snap('voice');await click('close');
    await mount('controls',4);await click('lock');
    assert((await snap('locked')).labels.includes(locale.subtitle.settings.unlockPosition));
    await click('lock');await click('social');await event('social');await click('rest');await event('rest');
    await mount('controls',5);await click('star');await click('settings');await click('character');
    await snap('character');await click('model');await event('model');
    await mount('controls',6);await click('star');await click('power');await event('power');
    await mount('controls',7);await click('star');await click('memory');await event('memory');
    await mount('controls',4,{tour:'gaze'});await click('star');await click('settings');
    await click('avatar');await snap('avatar');await click('tracking');await event('tracking',false);
    await click('close');await page.evaluate(()=>demo.destroy());
    assert.deepEqual([...new Set(failures)],[]);
    console.log(lang, 'OK',Object.keys(report).length,'states',iceOptions?'script':'fixture');
  }finally{
    if(out)fs.writeFileSync(path.join(out,'report.json'),JSON.stringify({failures,report},null,2));
    await browser.close();
  }
}
run().catch(e=>{console.error(lang,e);process.exitCode=1;});
