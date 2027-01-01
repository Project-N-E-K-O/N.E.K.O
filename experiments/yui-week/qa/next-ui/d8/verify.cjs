'use strict';
// Run once per YUI_LANG. Optional redacted contact sheets go to the offline QA area.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require('playwright');
const address=require('../../week-stage/check-address.cjs');
const {home}=require('../../../../yui-everyday/paths.cjs');
const {lang,portrait}=require('../../../build-core.cjs');
const words=require('../objects/words.cjs');
const labels=require('../../../../../static/locales/'+lang+'.json');
const target=path.join(home,'qa-d89');
const captures=process.argv.includes('--capture');
const html='<!doctype html><html lang="'+lang+'"><body style="background:#eff6ff"><div id="host"></div>'+
  '<canvas width="1540" height="865"></canvas><script>window.weekLang="'+lang+'";\n'+
  fs.readFileSync(path.join(__dirname,'../objects/props.js'),'utf8')+'</script>'+
  require('./part.cjs')()+require('../d9/part.cjs')()+require('../souvenir/part.cjs')()+'</body></html>';

async function run(browser) {
  const page=await browser.newPage({offline:true,viewport:{width:1600,height:900}});
  page.setDefaultTimeout(15000);
  const errors=[],external=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',r=>{if(/^https?:/.test(r.url()))external.push(r.method());});
  if(captures)fs.mkdirSync(target,{recursive:true});
  await page.setContent(html);
  const mount=day=>page.evaluate(async d=>{
    window.events=[];
    window.api=await WeekParts['next'+d](document.getElementById('host'),(...a)=>events.push(a));
  },day);
  const getEvents=()=>page.evaluate(()=>events);
  const content=page.frameLocator('iframe');
  const click=selector=>content.locator(selector).click();
  const pause=()=>page.waitForTimeout(430);
  async function inspect(day) {
    const report=await page.evaluate(()=>{
      const doc=api.frame.contentDocument;
      const clipping=[],labels=[];
      const input=doc.getElementById('chara-search-input');
      if(input){
        const style=doc.defaultView.getComputedStyle(input,'::placeholder');
        const measure=doc.createElement('canvas').getContext('2d');
        const inner=doc.defaultView.getComputedStyle(input);
        const available=input.getBoundingClientRect().width-parseFloat(inner.paddingLeft)-parseFloat(inner.paddingRight)
          -parseFloat(inner.borderLeftWidth)-parseFloat(inner.borderRightWidth);
        measure.font=style.font;
        measure.letterSpacing=style.letterSpacing;
        const width=measure.measureText(input.placeholder).width;
        if(width>available+1)clipping.push([input.placeholder,available,width]);
      }
      for(const el of doc.body.querySelectorAll('*')){
        if(!el.getClientRects().length||!el.clientWidth)continue;
        const text=[...el.childNodes].filter(n=>n.nodeType===3).map(n=>n.textContent.trim()).join('');
        if(text&&el.scrollWidth>el.clientWidth+2)clipping.push([text.slice(0,64),el.clientWidth,el.scrollWidth]);
        for(const attr of ['aria-label','title','placeholder','alt'])if(el.hasAttribute(attr))labels.push(el.getAttribute(attr));
      }
      const lines=[doc.body.innerText,api.frame.title,...labels].join('\n').split(/\n+/).map(s=>s.trim()).filter(Boolean);
      return {lang:doc.documentElement.lang,title:api.frame.title,clipping,lines:[...new Set(lines)]};
    });
    assert.equal(report.lang,lang);
    assert(report.lines.every(line=>!address.test(line)),lang+' D'+day+' unexpected address');
    const leftovers=report.lines.filter(line=>line.includes('{{')||/^(common|character|avatarMenu|steam|chatSync)\./.test(line)||
      (!['zh-CN','zh-TW','ja'].includes(lang)&&/\p{Script=Han}/u.test(line)));
    if(captures){
      await page.locator('iframe').screenshot({path:path.join(target,lang+'-'+day+'.png'),mask:[
        content.locator('#master-profile-photo'),content.locator('.master-avatar-custom')
      ],maskColor:'#b4d8fa'});
    }
    assert.deepEqual({lang,day,clipping:report.clipping,leftovers},{lang,day,clipping:[],leftovers:[]});
    return report;
  }
  await mount(8);
  await click('#master-profile-header');
  await pause();
  await click('#practice-nickname');
  await pause();
  const d8=await inspect(8);
  assert(d8.lines.includes(labels.character.masterProfileTitle));
  assert(d8.lines.includes(labels.characterProfile.labels['昵称']));
  assert(d8.lines.includes(labels.common.save));
  assert(d8.lines.includes(words.name));
  assert.equal(await content.locator('#practice-nickname').inputValue(),words.sample);
  assert(await content.locator('#master-profile-photo img').evaluate((img,src)=>img.src===src&&img.naturalWidth>0,portrait()));
  assert(await content.locator('.master-avatar-custom input').isChecked());
  await click('#save-master-btn');
  await page.waitForFunction(()=>api.state().saved);
  await click('.neko-window-controls .close-btn');
  assert.deepEqual(await getEvents(),[['profile',true],['nickname',true],['save',true],['close',true]]);
  await page.evaluate(()=>api.destroy());
  await mount(8);
  await click('#master-profile-header');
  await pause();
  await click('#practice-nickname');
  await click('.neko-window-controls .close-btn');
  assert.deepEqual(await getEvents(),[['profile',true],['nickname',true],['close',true]]);
  await page.evaluate(()=>api.destroy());
  await mount(9);
  await pause();
  const d9=await inspect(9);
  assert(d9.lines.includes(labels.avatarMenu.settings.avatar.edgePeek));
  await click('[role="switch"]:has([data-neko-setting="edgePeekEnabled"])');
  assert.deepEqual(await page.evaluate(()=>api.state()),{enabled:true,stealth:false,lock:false});
  await click('.nk-winbtn--close');
  await page.waitForFunction(()=>events.some(([key])=>key==='close'));
  assert.deepEqual(await getEvents(),[['peek',true],['close',true]]);
  await page.evaluate(()=>api.destroy());
  const props=await page.evaluate(async()=>{
    await YuiKeepsake.ready;
    const c=document.querySelector('canvas').getContext('2d');
    // Only sample the inscription strip from the front of the print.
    c.save();c.beginPath();c.rect(0,400,680,84);c.clip();
    YuiKeepsake.draw(c,0,{x:340,y:251});c.restore();
    const proto=CanvasRenderingContext2D.prototype;
    const text=[],paint=proto.fillText;
    proto.fillText=function(s,...args){text.push(s);paint.call(this,s,...args);};
    YuiKeepsake.draw(c,1,{flip:1,name:1,x:340,y:198,scale:.92});
    DayThings.draw(c,'journey',{x:1098,y:242,scale:.93});
    DayThings.draw(c,'bag',{x:301,y:670,scale:.84});
    DayThings.draw(c,'clock',{x:854,y:683,seconds:10,scale:.87});
    DayThings.draw(c,'clock',{x:1300,y:683,seconds:0,scale:.87});
    const train=new Intl.DateTimeFormat(weekLang,{hour:'numeric',minute:'2-digit'}).format(new Date(2026,0,15,9,40));
    proto.fillText=paint;
    return {text,train};
  });
  assert(props.text.every(text=>!address.test(text)),lang+' prop unexpected address');
  assert(props.text.includes(props.train));
  assert(props.text.includes(words.trip.title));
  if(lang!=='zh-CN')assert(props.text.join('').includes(words.sample));
  if(captures)await page.locator('canvas').screenshot({path:path.join(target,lang+'-props.png')});
  assert.deepEqual(external,[]);
  assert.deepEqual(errors,[]);
  console.log(lang,d8.title,d9.title,props.train,'OK');
}
chromium.launch({headless:true}).then(async browser=>{
  try {await run(browser);} finally {await browser.close();}
}).catch(error=>{console.error(error.message);process.exitCode=1;});
