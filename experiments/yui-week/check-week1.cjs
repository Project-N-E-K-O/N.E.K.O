'use strict';
// node check-week1.cjs en zh-CN ...   (WEEK_LIVE=1 live, WEEK_ALT=1 branch, WEEK_JUMP=1 D7→D8, WEEK_BONUS=15 or 16)
// Playwright drives real controls. The offline film clock only skips idle frames.
const {chromium}=require('playwright');
const names=require('./qa/check-week1-names.cjs');
const assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
const fs=require('node:fs'),path=require('node:path');
const {home}=require('../yui-everyday/paths.cjs');
const {out,languages}=require('./build-core.cjs');
const dir=path.join(home,'qa-week1');
fs.mkdirSync(dir,{recursive:true});
const live=process.env.WEEK_LIVE==='1';
const jump=process.env.WEEK_JUMP==='1';
const bonus=Number(process.env.WEEK_BONUS||0);
const alternate=process.env.WEEK_ALT==='1';
assert([0,15,16].includes(bonus));
assert([live,jump,alternate,bonus].filter(Boolean).length<=1,'Use one test route at a time');
const start=bonus===15?4:bonus===16?7:Number(process.env.WEEK_START||1);
const end=bonus?start:Number(process.env.WEEK_END||7);
const requested=process.argv.slice(2);
const langs=requested.length?requested:languages;
assert(langs.every(l=>languages.includes(l))&&start>=1&&end<=7&&start<=end);
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));

function inspect(lang) {
  const desk=document.querySelector('#desk');
  const problems=[];
  if(desk.scrollTop||desk.scrollLeft)problems.push('desk shifted');
  for(const node of desk.querySelectorAll('#cover,#help,#finish,#tools,#caption,#tip,#help p,#desk button:not(#widgets *)')){
    const box=node.getBoundingClientRect();
    if(!box.width||!box.height)continue;
    if(box.left < -1||box.top < -1||box.right>1601||box.bottom>901)problems.push(node.id+' outside');
    // Primary actions have an intentionally overhanging decorative star.
    // The actual text, not the star pseudoelement, must fit its button.
    if(node.matches('button')){
      const range=document.createRange(); range.selectNodeContents(node);
      const letters=range.getBoundingClientRect();
      if(letters.width&&[box.left-letters.left,letters.right-box.right,box.top-letters.top,letters.bottom-box.bottom].some(v=>v>1))problems.push(node.id+' text clipped');
    }else if(node.scrollWidth>node.clientWidth+2)problems.push(node.id+' overflow');
  }
  for(const doc of [document,...Array.from(document.querySelectorAll('iframe'),f=>f.contentDocument)]){
    if(!doc||!doc.body)continue;
    const words=doc.body.innerText;
    // Catch translated headings and hover/read-aloud text in the real child frames.
    if(window.checkPracticeTitle(words))problems.push('role label in displayed text');
    for(const el of doc.querySelectorAll('[aria-label],[title],[placeholder],[alt]')){
      if(!el.getBoundingClientRect().width)continue;
      for(const key of ['aria-label','title','placeholder','alt']){
        const value=el.getAttribute(key);
        if(value&&window.checkPracticeTitle(value))problems.push('role label in '+key);
      }
    }
    if(/\{\{\w+\}\}|undefined|\[object Object\]/.test(words))problems.push('unresolved text');
    if(!['zh-CN','zh-TW','ja'].includes(lang) && /\p{Script=Han}/u.test(words))
      problems.push('unexpected Han glyphs '+[...new Set(words.match(/\p{Script=Han}+/gu))].slice(0,10).join(','));
    if(!['zh-CN','zh-TW','ja'].includes(lang)){
      for(const el of doc.querySelectorAll('[aria-label],[title],[placeholder]')){
        if(!el.getBoundingClientRect().width)continue;
        for(const name of ['title','aria-label','placeholder']){
          const value=el.getAttribute(name);
          if(value&&/\p{Script=Han}/u.test(value))problems.push(name+' '+value.slice(0,40));
        }
      }
    }
  }
  return [...new Set(problems)];
}
async function check(browser,lang){
  const ctx=await browser.newContext({viewport:{width:1600,height:900},locale:lang,offline:true,acceptDownloads:false,serviceWorkers:'block'});
  const page=await ctx.newPage();
  await page.addInitScript({content:'window.checkPracticeTitle='+names.hasTitle.toString()+';'});
  const result={lang,live,alternate,bonus,jump,start,end,steps:[],days:[],clicks:0,wheels:0,foreignRequests:0,issues:{},errors:[],passed:false};
  const file=path.join(dir,lang+(bonus?'-bonus':jump?'-jump':live?'-live':alternate?'-alt':'')+'-'+start+'-'+end+'.json');
  const save=()=>fs.writeFileSync(file,JSON.stringify(result,null,2));
  const addIssues=(key,arr)=>{if(arr.length)result.issues[key]=[...new Set([...(result.issues[key]||[]),...arr])]};
  await ctx.route(/^https?:/i,r=>{result.foreignRequests++;return r.abort()});
  page.on('pageerror',e=>result.errors.push(e.message.slice(0,160)));
  page.on('download',()=>result.errors.push('unexpected download'));
  page.setDefaultTimeout(12000);
  const get=()=>page.evaluate(()=>window.week.state());
  let step='';
  try{
    const base=pathToFileURL(path.join(out,lang+'-week1.html')).href;
    const url=base+(jump?'#day=7':(live?'#day=':'#film=')+(bonus|| (alternate?start+7:start)));
    await page.goto(url,{timeout:45000});
    await page.evaluate(async()=>window.week.ready);
    assert(await page.evaluate(l=>document.documentElement.lang===l&&window.weekLang===l&&Object.values(voiceBank).filter(Boolean).length===87,lang));
    if(jump){
      assert.equal((await get()).day,7);
      addIssues('cover',await page.evaluate(inspect,lang));
      await page.locator('#mute').click();
      assert(await page.evaluate(()=>document.getElementById('mute').textContent===weekUI.unmute));
      await page.locator('#leave').click();
      assert.equal((await get()).step,'skip');
      assert.equal(await page.locator('#save').isVisible(),false);
      addIssues('finish',await page.evaluate(inspect,lang));
      const next=pathToFileURL(path.join(out,lang+'-week2.html')).href+'#8';
      await Promise.all([page.waitForURL(next,{timeout:45000}),page.locator('#follow').click()]);
      await page.evaluate(async()=>window.candy.ready);
      assert.equal(await page.evaluate(()=>window.candy.state().day),8);
      assert.equal(await page.evaluate(()=>window.weekLang),lang);
      assert.equal(await page.locator('#begin').isEnabled(),true);
      result.days.push(7,8);
      if(fs.existsSync(path.join(out,'index.html'))){
        const catalog=pathToFileURL(path.join(out,'index.html')).href+'?lang='+lang+'&day=7';
        await page.goto(url,{timeout:45000});
        await page.evaluate(async()=>window.week.ready);
        await Promise.all([page.waitForURL(catalog,{timeout:45000}),page.locator('#choose').click()]);
        result.catalog=true;
      }
    }else for(let day=start;day<=end;day++){
      let cursor=0,wall=0,attempt=0,passes=0;
      for(;;){
        const s=live?await get():await page.evaluate(t=>window.week.tick(t),cursor+=.42);
        const id=day+'-'+s.step;
        if(id!==step){
          step=id;wall=Date.now();attempt=0;passes=0;
          result.steps.push(id);
          if(process.env.WEEK_TRACE)console.log(lang,id);
        }
        if(++passes===2||s.done||s.step==='cover')addIssues(step,await page.evaluate(inspect,lang));
        assert.equal(s.day,day,'day changed');
        if(s.done){
          assert.equal(s.step,'done');assert.equal(s.branch,bonus?'':alternate?'B':'A');
          assert.equal(await page.locator('#save').isVisible(),day===7&&!bonus);
          result.days.push(day);
          console.log(lang,day,'passed');save();break;
        }
        if(Date.now()-wall>20000||s.age>75){
          const target=await page.evaluate(({x,y})=>{
            let el=document.elementFromPoint(x||0,y||0);
            if(el?.contentDocument){const b=el.getBoundingClientRect();el=el.contentDocument.elementFromPoint((x-b.x)*el.clientWidth/b.width,(y-b.y)*el.clientHeight/b.height)}
            return [el?.tagName,el?.id,el?.className?.baseVal||el?.className].join(' ').slice(0,160)
          },s);
          throw Error('stalled '+s.key+' '+Math.round(s.x)+','+Math.round(s.y)+' over '+target)
        }
        if(result.errors.length)throw Error(result.errors[0]);
        if(s.accepted||!s.key||s.mode==='hold'||!Number.isFinite(s.x)||s.age<Math.min(1,s.delay||.2)||Date.now()-attempt<330){
          await wait(live?62:10);continue;
        }
        assert(s.x>=0&&s.y>=0&&s.x<=1600&&s.y<=900,step+' out of bounds');
        await page.mouse.move(s.x,s.y,{steps:2});
        attempt=Date.now();
        if(s.mode==='click'||s.mode==='wheel'){
          await wait(65);
          const n=await get();
          if(n.accepted||n.done||s.step!==n.step||n.key!==s.key)continue;
          await page.mouse.move(n.x,n.y);
          if(s.mode==='click'){
            await page.mouse.click(n.x,n.y,{delay:20});result.clicks++;
          }else{
            for(let j=0;j<5;j++){await page.mouse.wheel(0,100);result.wheels++;await wait(35)}
          }
        }
      }
      if(day!==end){await page.locator('#follow').click();await page.waitForFunction(d=>week.state().day===d,day+1)}
    }
    assert.equal(result.foreignRequests,0);
    assert.deepEqual(result.errors,[]);
    assert(!Object.values(result.issues).flat().some(x=>x.startsWith('role label in ')), 'unexpected role label in the first-week page');
    result.passed=true;
  }catch(e){
    result.errors.push(step+' '+e.message.slice(0,200));
    console.error(lang,step,result.errors);
    process.exitCode=1;
  }finally{
    console.log(lang,'review flags',Object.keys(result.issues).length);
    save();await ctx.close();
  }
}
(async()=>{
  names.validate();
  const b=await chromium.launch({headless:true,args:['--enable-gpu','--use-angle=d3d11','--ignore-gpu-blocklist','--enable-unsafe-swiftshader','--disable-background-networking']});
  try{
    const queue=langs.slice();
    await Promise.all(Array.from({length:Math.min(queue.length,Number(process.env.WEEK_JOBS||2))},async()=>{
      while(queue.length)await check(b,queue.shift());
    }));
  }finally{await b.close()}
})().catch(e=>{console.error(e.message.slice(0,200));process.exitCode=1});
