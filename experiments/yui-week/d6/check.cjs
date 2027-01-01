'use strict';
// Set YUI_LANG and run node d6/check.cjs. Output stays in the language's lab folder.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require('playwright');
const {lang,locale,copy,out}=require('./config.cjs');
const words=require('../../../static/locales/'+lang+'.json').agent.taskHud;
const doc='<!doctype html><html lang="'+lang+'"><meta charset="utf-8"><style>body{margin:0;background:#eaf4ff}#host{position:absolute;inset:0}</style><body><div id="host"></div>'+
  require('../plugin.cjs')()+require('../hud.cjs')()+'</body></html>';
const report={lang,images:[],requests:[],errors:[],issues:[]};
async function run(browser,touch){
  const page=await browser.newPage({offline:true,serviceWorkers:'block',locale:lang==='zh-CN'?'en':'zh-CN',
    hasTouch:touch,viewport:touch?{width:896,height:504}:{width:1600,height:900}});
  page.setDefaultTimeout(24000);
  const mode=touch?'tap':'mouse';
  page.on('request',r=>{if(!r.url().startsWith('data:'))report.requests.push(r.url().split('?')[0].slice(0,130));});
  page.on('pageerror',e=>report.errors.push(e.message.slice(0,170)));
  page.on('console',e=>{if(['error','warning'].includes(e.type()))report.errors.push(e.text().slice(0,170));});
  try {
    await page.setContent(doc);
    await page.evaluate(async touch=>{
      if(touch)document.getElementById('host').style.cssText='width:1600px;height:900px;transform-origin:0 0;transform:scale(.56)';
      window.events=[];
      window.show=async key=>{
        window.part?.destroy();
        window.part=await WeekParts[key](document.getElementById('host'),(k,v)=>events.push([k,v]));
      };
      await show('plugin');
    },touch);
    const waitKey=key=>page.waitForFunction(k=>window.part.targets()[k]?.getBoundingClientRect().width>0,key);
    async function center(key){
      await waitKey(key);
      return page.evaluate(k=>{
        const f=part.frame,b=f.getBoundingClientRect(),s=b.width/f.offsetWidth;
        const el=part.targets()[k],r=el.getBoundingClientRect();
        const x=r.x+r.width/2,y=r.y+r.height/2;
        if(k!=='stop'&&!el.contains(f.contentDocument.elementFromPoint(x,y)))throw Error('Covered '+k);
        if(document.elementFromPoint(b.x+x*s,b.y+y*s)!==f)throw Error('Outside '+k);
        return [b.x+x*s,b.y+y*s];
      },key);
    }
    async function press(key){
      const at=await center(key);
      if(touch)await page.touchscreen.tap(...at);
      else await page.mouse.click(...at);
    }
    async function inspect(where){
      await page.waitForTimeout(550);
      const check=await page.evaluate(()=>{
        const frame=window.part.frame;
        const d=frame.contentDocument;
        const targetInfo={};
        for(const [k,node] of Object.entries(window.part.targets())){
          if(!node)continue;
          const {x,y,width,height}=node.getBoundingClientRect();
          targetInfo[k]={text:node.innerText.trim(),aria:node.getAttribute('aria-label'),title:node.title,rect:[x,y,width,height].map(Math.round)};
        }
        const extras=new Set(),overflow=[];
        for(const e of d.querySelectorAll('body *')){
          if(e.closest('script,style,svg')||e.hidden||!e.offsetWidth)continue;
          for(const k of ['title','alt','aria-label','placeholder','data-neko-tooltip','aria-description']){
            const t=e.getAttribute(k);if(t)extras.add(t);
          }
          // Only report clipped text. The icon strip, hover halo, and
          // collapsed titlebar hint intentionally extend past a clip box.
          if(!e.innerText?.trim() || !e.checkVisibility({checkOpacity:true}) || e.closest('.titlebar-power__room'))continue;
          const range=d.createRange();range.selectNodeContents(e.querySelector('.nav-words')||e);
          const style=d.defaultView.getComputedStyle(e);
          if(e.clientWidth && e.scrollWidth-e.clientWidth>1 && range.getBoundingClientRect().width>e.clientWidth+1 && ['hidden','clip'].includes(style.overflowX))
            overflow.push([e.className,e.innerText.slice(0,78),e.scrollWidth-e.clientWidth]);
        }
        return {title:frame.title,lang:d.documentElement.lang,body:d.body.innerText.trim(),extras:[...extras],overflow,targetInfo};
      });
      report[mode+'-'+where]=check;
      if(!/^zh|ja/.test(lang) && /\p{Script=Han}/u.test([check.title,check.body,...check.extras].join(' ')))
        report.issues.push(where+' Han text');
      if(check.overflow.length)report.issues.push(where+' overflow '+JSON.stringify(check.overflow).slice(0,170));
      const img=mode+'-'+where+'.png';
      if(process.env.YUI_PROOF==='1'){
        await page.screenshot({path:path.join(out,img),clip:touch?undefined:(where==='task'?{x:22,y:169,width:802,height:554}:{x:572,y:66,width:1004,height:721})});
        report.images.push(img);
      }
      return check;
    }
    await waitKey('plugins');
    const start=await inspect('home');
    assert.equal(start.lang,locale);
    await press('plugins');
    await waitKey('status');
    const installed=await inspect('installed');
    assert.ok(installed.targetInfo.status?.text,installed.body);
    for(const item of [copy.water,copy.helper,copy.waterDescription,copy.helperDescription])assert.ok(installed.body.includes(item),item);
    await press('installed');
    await press('close');
    await page.evaluate(()=>show('hud'));
    await press('sill');
    await waitKey('stop');
    await page.waitForTimeout(520);
    if(!touch)await page.mouse.move(...await center('stop'));
    const task=await inspect('task');
    assert.equal(task.lang,lang);
    assert.equal(task.targetInfo.stop.aria,words.stopOne);
    assert.ok(task.body.includes(copy.task)&&task.body.includes(copy.line),task.body);
    await press('stop');
    const events=await page.evaluate(()=>{part.destroy();return window.events;});
    assert.deepEqual(events,['plugins','installed','close','sill','stop'].map(k=>[k,true]));
    console.log(lang,mode,[start.targetInfo.plugins.text,installed.targetInfo.installed.text,installed.targetInfo.status.text,words.stopOne].join(' / '));
  } finally {await page.close();}
}
(async()=>{
  const browser=await chromium.launch({channel:'chromium',headless:true,args:['--disable-background-networking']});
  try {
    await run(browser,false);
    if(!process.env.YUI_QUICK)await run(browser,true);
    assert.deepEqual(report.errors,[]);
    assert.deepEqual(report.requests,[]);
    assert.deepEqual(report.issues,[]);
  } finally {
    fs.writeFileSync(path.join(out,'check.json'),JSON.stringify(report,null,2));
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
