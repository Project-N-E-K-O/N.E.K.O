'use strict';
const path=require('node:path'),fs=require('node:fs'),assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url'),{chromium}=require('playwright');
const out=file=>path.resolve(__dirname,file);
const uri=pathToFileURL(out('preview.html')).href;
const {languages:locales,program,lamp}=require('./program.cjs');
const bundled=require('./part.cjs')();
const html='<!doctype html><html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'+
  '<style>body{overflow:hidden;margin:0;background:#eaf6ff}#demo{position:absolute;width:1600px;height:900px;transform-origin:top left}</style><main id="demo"></main>'+bundled+
  '<script>function fit(){const {width:w,height:h}=visualViewport,s=Math.min(w/1600,h/900); Object.assign(demo.style,{left:(w-1600*s)/2+"px",top:(h-900*s)/2+"px",transform:"scale("+s+")"})}fit();addEventListener("resize",fit);'+
  'window.mount=async locale=>{window.part?.destroy();window.steps=[];window.part=await WeekParts.next15(demo,(k,v)=>steps.push([k,v]),{locale})};mount(location.hash.slice(1)||"zh-CN");</script></html>';
fs.writeFileSync(out('preview.html'),html);
async function inspect(browser,touch){
  const viewport=touch?{width:844,height:390}:{width:1600,height:900};
  const context=await browser.newContext({viewport,hasTouch:touch,isMobile:touch,offline:true,permissions:[],serviceWorkers:'block'});
  const page=await context.newPage();
  const errors=[],requests=[];
  await page.addInitScript(()=>{
    window.violations=[];
    for(const key of ['getUserMedia','getDisplayMedia','enumerateDevices'])if(navigator.mediaDevices){
      Object.defineProperty(navigator.mediaDevices,key,{value:()=>{violations.push(key);throw Error('Device access')}});
    }
    for(const name of ['sessionStorage','localStorage']){
      Object.defineProperty(window,name,{configurable:true,get(){violations.push(name);throw Error('Storage access')}});
    }
    document.addEventListener('securitypolicyviolation',e=>violations.push(e.violatedDirective));
  });
  page.setDefaultTimeout(3900);
  page.on('request',r=>requests.push(r.url().slice(0,180)));
  page.on('pageerror',e=>errors.push(e.stack));
  page.on('console',m=>{if(['error','warning'].includes(m.type()))errors.push(m.text().slice(0,150))});
  page.on('filechooser',()=>errors.push('file access'));
  page.on('popup',win=>{errors.push('window opened');void win.close()});
  await page.route('**/*',r=>r.request().url()===uri?r.continue():r.abort());
  try{
    await page.goto(uri);
    await page.waitForFunction(()=>window.part);
    const center=key=>page.evaluate(key=>{
      const frame=part.frame,node=part.targets()[key];
      const f=frame.getBoundingClientRect(),r=node.getBoundingClientRect(),doc=frame.contentDocument;
      const cx=r.left+r.width/2,cy=r.top+r.height/2;
      const hit=doc.elementFromPoint(cx,cy);
      if(!node.contains(hit))throw Error(key+' occluded in '+doc.documentElement.lang+': '+hit?.outerHTML.slice(0,80));
      return [Math.round(f.x+cx*f.width/frame.offsetWidth),Math.round(f.y+cy*f.height/frame.offsetHeight)];
    },key);
    const press=async key=>{
      const coords=await center(key);
      if(touch)await page.touchscreen.tap(...coords);
      else await page.mouse.click(...coords);
      await page.waitForFunction(key=>steps.at(-1)?.[0]===key,key);
      return coords;
    };
    for(const locale of locales){
      if(locale!=='zh-CN')await page.evaluate(lang=>mount(lang),locale);
      const raw=require('../../../static/locales/'+locale+'.json');
      const capture=async key=>{
        await page.evaluate(async()=>{
          const doc=part.frame.contentDocument;
          const animationNames=['nk-rise','nk-content-swap','nk-set-fade'];
          const pending=doc.getAnimations().filter(a=>animationNames.includes(a.animationName));
          await Promise.allSettled(pending.map(a=>a.finished));
        });
        await page.waitForTimeout(90);
        const clip=touch?undefined:await page.locator('iframe').boundingBox();
        await page.screenshot({path:out((touch?'touch-':'mouse-')+locale+'-'+key+'.png'),clip});
      };
      const verify=()=>page.evaluate(()=>{
        const d=part.frame.contentDocument,t=part.targets();
        return {state:part.state(),tooltip:t.enter?.title,topic:t.chip?.querySelector('label')?.textContent,
          title:d.querySelector('h2[data-i18n="theater.title"]').textContent,
          start:t.start?.textContent,story:t.title?.textContent,body:t.intro?.textContent,
          violations:[...window.violations,...part.frame.contentWindow.violations]};
      });
      await capture('enter');
      const before=await verify();
      assert.equal(before.state.locale,locale);
      assert.equal(before.tooltip,raw.theater.marketEnter);
      assert.equal(before.title,raw.theater.title);
      assert.equal(before.state.invites,false);
      if(locale==='zh-CN'){
        const chip=await page.evaluate(()=>{
          const f=part.frame.getBoundingClientRect(),r=part.targets().chip.getBoundingClientRect(),s=f.width/part.frame.offsetWidth;
          return [f.x+(r.left+14)*s,f.y+(r.top+r.height/2)*s];
        });
        if(touch)await page.touchscreen.tap(...chip);else await page.mouse.click(...chip);
        assert.equal((await verify()).state.invites,false);
        assert.deepEqual(await page.evaluate(()=>steps),[]);
      }
      const a=await press('enter');
      assert.equal((await verify()).state.mode,'library');
      await capture('library');
      const b=await press('story');
      await capture('story');
      const after=await verify();
      assert.equal(after.start,raw.theater.start);
      const projected=program(locale).stories.find(story=>story.story_id===lamp);
      assert.equal(after.story,projected.title);
      assert.equal(after.body,projected.display_intro.background);
      assert.equal(after.state.selected,true);
      assert.equal(after.state.invites,false);
      assert.deepEqual(after.violations,[]);
      await page.evaluate(()=>part.targets().start.click());
      const c=await press('close');
      assert.deepEqual(await page.evaluate(()=>steps),[['enter',true],['story',true],['close',true]]);
      console.log(touch?'touch':'mouse',locale,JSON.stringify({a,b,c}));
      assert.deepEqual(errors,[]);
    }
    await page.evaluate(()=>mount('zh-CN'));
    await page.waitForTimeout(360);
    await press('close');
    await page.evaluate(()=>{part.do('enter');part.do('story')});
    await page.waitForFunction(()=>part.state().selected);
    await page.evaluate(()=>{part.do('close');part.destroy()});
    assert.deepEqual(await page.evaluate(()=>steps),[['close',true],['enter',true],['story',true],['close',true]]);
    assert.equal(await page.locator('iframe').count(),0);
    assert.deepEqual(requests,[uri]);assert.deepEqual(errors,[]);
  }finally{
    if(errors.length)console.log(errors);
    await context.close();
  }
}
(async()=>{
  const browser=await chromium.launch({headless:true});
  try{await Promise.all([inspect(browser,false),inspect(browser,true)]);console.log('PASS')}
  finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
