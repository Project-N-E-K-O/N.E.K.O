'use strict';
const {chromium}=require('playwright');
const {pathToFileURL}=require('node:url');
const {render}=require('./build.cjs');
const {out,languages}=require('../build-core.cjs');
const {home}=require('../../yui-everyday/paths.cjs');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const dir=path.join(home,'qa-landing'),file=path.join(out,'index.html'),base=pathToFileURL(file).href;
fs.mkdirSync(dir,{recursive:true});
const result={states:0,errors:[],requests:0,layout:[],shots:[],switches:0};
function inspect(){
  const problems=[];
  if(document.documentElement.scrollWidth>innerWidth+1)problems.push('viewport width');
  function rect(el){return el.getBoundingClientRect()}
  for(const el of document.querySelectorAll('h1,.cap,#title,#storyTitle,.entry,.strip,#hook,#lesson,#open,#language,footer a')){
    const r=rect(el);
    if(r.left<-.5||r.right>innerWidth+.5||!r.width||r.height<1)problems.push(el.id||el.className||el.tagName);
    if(el.scrollWidth>el.clientWidth+2&&el.id!=='open')problems.push((el.id||el.className)+' scroll');
  }
  for(const key of ['h1','.cap','.hint']){
    const el=document.querySelector(key),range=document.createRange();
    range.selectNodeContents(el);
    const a=range.getBoundingClientRect(),b=rect(document.querySelector('#language'));
    if(Math.min(a.right,b.right)-Math.max(a.left,b.left)>0&&Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>0)problems.push('overlap '+key);
  }
  const c=document.querySelector('#open span'),s=rect(c),b=rect(c.parentElement);
  if(s.top<b.top||s.bottom>b.bottom||s.left<b.left||s.right>b.right)problems.push('CTA clipped');
  if(document.body.innerText.match(/(?:undefined|\{[a-z]+\}|\[object Object\])/i))problems.push('unresolved token');
  return [...new Set(problems)];
}
async function main(){
  const browser=await chromium.launch({headless:true,args:['--disable-background-networking']});
  try{
    const page=await browser.newPage({offline:true,serviceWorkers:'block'});
    page.setDefaultTimeout(6000);
    page.on('pageerror',e=>result.errors.push(e.message.slice(0,200)));
    page.on('request',r=>{if(/^https?:/i.test(r.url()))result.requests++});
    for(const dubbed of [false,true]){
      const html=await render(dubbed);
      await page.route('**/index.html*',route=>route.fulfill({status:200,contentType:'text/html',body:html}));
      await page.goto(base+'?lang=ru&day=15');
      assert.equal(await page.locator('.entry[aria-pressed="true"]').getAttribute('data-day'),'15');
      for(const [width,height] of (dubbed?[[1280,800]]:[[1280,800],[980,720],[768,920],[393,852],[320,640]])){
        await page.setViewportSize({width,height});
        for(const lang of languages){
          await page.selectOption('#language',lang);
          assert.equal(new URL(page.url()).searchParams.get('lang'),lang);
          assert.equal(await page.locator('html').getAttribute('lang'),lang);
          result.switches++;
          for(let n=1;n<=15;n++){
            const current=await page.evaluate(({n,lang})=>{
              const button=document.querySelector('[data-day="'+n+'"]');
              button.click();
              const href=id=>document.getElementById(id).getAttribute('href');
              return {url:location.href,selected:button.getAttribute('aria-pressed'),title:document.querySelector('#storyTitle').textContent,
                entry:button.querySelector('.name').textContent,
                open:href('open'),meet:href('meet'),guide:href('guide'),voices:href('voices'),
                audio:document.querySelector('#sound').textContent,expected:catalog[lang][dubbed||n===15?'dubbed':'original']};
            },{n,lang});
            const local=n===15?'../stage.html?lang='+lang+'&from=b#15':lang+(n<=7?'-week1.html#day=':'-week2.html#')+n;
            assert.equal(current.open,local);assert.equal(current.selected,'true');
            assert.equal(current.title,current.entry);assert.equal(current.audio,current.expected);
            assert.equal(new URL(current.url).searchParams.get('day'),String(n));
            assert.equal(current.meet,'../stage.html?lang='+lang+'&from=meet#first');
            assert.equal(current.guide,'../first-minute.html?lang='+lang);
            assert.equal(current.voices,'../index.html?lang='+lang);
            const problems=await page.evaluate(inspect);
            if(problems.length)result.layout.push({lang,n,width,problems});
            result.states++;
            if(!dubbed&&['zh-CN-1280-1','zh-CN-1280-15','en-393-15','en-1280-2','ru-320-6','ru-980-7','ko-768-8','ja-1280-5','pt-393-11'].includes([lang,width,n].join('-'))){
              const shot=[lang,width,n].join('-')+'.jpg';result.shots.push(shot);
              await page.evaluate(async()=>{scrollTo(0,0);await document.querySelector('#yui').decode()});
              await page.screenshot({path:path.join(dir,shot),fullPage:true,quality:94});
            }
          }
        }
      }
      await page.unroute('**/index.html*');
    }
    assert.equal(result.requests,0);
    assert.deepEqual(result.errors,[]);
    assert.equal(result.layout.length,0);
  }finally{
    fs.writeFileSync(path.join(dir,'report.json'),JSON.stringify(result,null,2));
    console.log(result.states,'states',result.switches,'language changes',result.errors,'script errors',result.layout.length,'layout findings',result.layout.slice(0,2));
    await browser.close();
  }
}
main().catch(e=>{console.error(e);process.exitCode=1});
