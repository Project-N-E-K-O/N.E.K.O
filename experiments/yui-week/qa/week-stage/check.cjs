'use strict';
// Exercise only the offline package. Each simulated choice is made through
// the visible element with browser pointer input, including both edge drags.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
const {chromium}=require('playwright');
const address=require('./check-address.cjs');
const {languages,out}=require('../../build-core.cjs');
const {home}=require('../../../yui-everyday/paths.cjs');
const review=process.env.YUI_WEEK_QA||path.join(home,'week2-check');
fs.mkdirSync(review,{recursive:true});
const [filter='all',range='8,9,10,11,12,13,14',branches='abx']=process.argv.slice(2);
const langs=filter==='all'?languages:filter.split(',');
assert(langs.every(l=>languages.includes(l)));
const jobs=langs.flatMap(lang=>range.split(',').map(Number).flatMap(day=>
  Array.from(branches).filter(choice=>choice!=='x'||day===12).map(choice=>({lang,day,choice}))));
async function run(b,job){
 const {lang,day,choice}=job,id=lang+'-'+day+choice;
 const p=await b.newPage({offline:true,viewport:{width:1600,height:900},deviceScaleFactor:1});
 p.setDefaultTimeout(11000);
 const errors=[],seen=new Set(),leaks=new Set(),layout=new Set(),steps=[];
 p.on('pageerror',e=>errors.push(e.message));
 p.on('request',r=>{if(/^https?:/.test(r.url()))errors.push('Remote request '+r.url().slice(0,64))});
 p.on('dialog',d=>{errors.push('Unexpected dialog');d.dismiss()});
 const result={id,steps};
 // Keep only a flag for a match, never a chat or canvas snapshot.
 // Playwright installs this in the top-level document and srcdoc frames.
 await p.addInitScript(source=>{
   const pattern=new RegExp(source,'iu');
   const proto=CanvasRenderingContext2D.prototype;
   for(const method of ['fillText','strokeText']){
     const draw=proto[method];
     proto[method]=function(text,...args){
       if(typeof text==='string'&&pattern.test(text))window.__addressInCanvas=true;
       return draw.call(this,text,...args);
     };
   }
 },address.source);
 const shot=async label=>{await p.screenshot({path:path.join(review,id+'-'+label+'.jpg'),quality:82,animations:'disabled',timeout:6000})};
 async function inspect(label){
  const checks=await p.evaluate(source=>{
   const pattern=new RegExp(source,'iu');
   const issues=[],wrong=[];
   const latin=['en','es','pt','ru','ko'].includes(window.weekLang);
   const rect=el=>el.getBoundingClientRect();
   const deck=document.getElementById('desk');
   if(deck.scrollLeft||deck.scrollTop)issues.push('deck scrolled');
   for(const node of document.querySelectorAll('#cover,#finish,#help,#caption,#topic,#action,#detail,#summary,#lead,#intro,#note,#tools button')){
    const r=rect(node);if(r.width<1||r.height<1)continue;
    if(r.x<-.5||r.right>1600.5||r.y<-.5||r.bottom>900.5)issues.push(node.id+' outside');
    if(node.scrollWidth>node.clientWidth+3||node.scrollHeight>node.clientHeight+3)issues.push(node.id+' clipped');
   }
   const texts=[];
   function readDocument(doc){
     texts.push(doc.body.innerText);
     if(pattern.test(doc.title))issues.push('unexpected address in title');
     if(doc.defaultView.__addressInCanvas)issues.push('unexpected address in canvas');
     for(const el of doc.querySelectorAll('[title],[aria-label],[aria-description],[aria-valuetext],[placeholder],[alt],input,textarea')){
       if(!el.getClientRects().length||el.closest('[hidden]'))continue;
       for(const key of ['title','aria-label','aria-description','aria-valuetext','placeholder','alt']){
         const value=el.getAttribute(key);
         if(value&&pattern.test(value))issues.push('unexpected address in '+key);
       }
       if(el.matches('input,textarea')&&pattern.test(el.value))issues.push('unexpected address in form');
     }
     for(const frame of doc.querySelectorAll('iframe')){
       if(!frame.contentDocument?.body||!frame.getBoundingClientRect().width||frame.closest('[style*="opacity: 0;"]'))continue;
       readDocument(frame.contentDocument);
     }
   }
   readDocument(document);
   if(texts.some(t=>pattern.test(t)))issues.push('unexpected address in text');
   if(latin)for(const text of texts){
     for(const s of text.split('\n'))if(/[\u4e00-\u9fff]/.test(s))wrong.push(s.trim().slice(0,65));
   }
   return {issues,wrong};
  },address.source);
  checks.issues.forEach(k=>layout.add(label+' '+k));
  checks.wrong.forEach(k=>leaks.add(k));
  if(process.env.YUI_WEEK_SHOTS==='all'||process.env.YUI_WEEK_SHOTS?.split(',').includes(label))await shot(label);
 }
 try{
   const url=pathToFileURL(path.join(out,lang+'-week2.html')).href+'#film='+day+(choice==='x'?'a':choice);
   await p.goto(url,{waitUntil:'load',timeout:30000});
   await p.waitForFunction(()=>window.candy||window.__bootError);
   await p.evaluate(()=>window.candy.ready);
   await inspect('cover');await p.locator('#begin').click();
   let t=0,last='',attempts=0,retry=0,ok=false,state;
   for(let i=0;i<200;i++){
     t+=.47;
     state=await p.evaluate(t=>window.candy.tick(t),t);
     if(state.name!==last){last=state.name;attempts=0;retry=0}
     if(!seen.has(last)&&state.age>.15){seen.add(last);await inspect(last)}
     if(state.done){ok=true;break}
     if(!state.want)continue;
     if(!state.hit||state.age<1.04){
       if(state.age>2)await p.waitForTimeout(90);
       if(++retry>24)throw Error('Missing target '+state.want);
       continue;
     }
     if(++attempts>5)throw Error('Stuck at '+last+' '+state.want);
     let pt=state.hit;
     if(choice==='x'&&state.want==='confirm'){
       const decline=p.frameLocator('#panelHost iframe').locator('[data-confirm="no"]:visible').first();
       const r=await decline.boundingBox();assert(r);pt={x:r.x+r.width/2,y:r.y+r.height/2};
     }
     if(attempts===1)steps.push(state.want==='confirm'&&choice==='x'?'decline':state.want);
     if(pt.dragTo){
       await p.mouse.move(pt.x,pt.y);await p.mouse.down();
       await p.mouse.move(pt.dragTo.x,pt.dragTo.y,{steps:7});await p.mouse.up();
     }else{
       await p.mouse.move(pt.x,pt.y);await p.mouse.click(pt.x,pt.y);
     }
     await p.waitForTimeout(75);
   }
   assert(ok,'No ending at '+JSON.stringify(state));
   if(choice==='x')assert.equal(state.declined,true);
   else assert.equal(state.answer,choice==='b'?'two':'one');
   await inspect('finish');
   const records=await p.evaluate(()=>candy.log.filter(e=>e[1]==='say').map(([at,,id])=>({id,at,duration:voiceBank[id].duration,dubbed:voiceBank[id].dubbed===true})));
   const ids=records.map(r=>r.id);
   for(let n=1;n<records.length;n++)assert(records[n].at+1e-4>=records[n-1].at+records[n-1].duration,'Overlapping lines '+ids.join(','));
   if(day===10)assert.deepEqual(ids,[1004,1006,1005,1001,choice==='a'?1002:1003]);
   if(day===13)assert.deepEqual(ids,[1304,1305,1301,choice==='a'?1302:1303]);
   if(process.env.YUI_WEEK_DUBBED==='1'&&lang!=='zh-CN')assert(records.every(r=>r.dubbed),'Expected localized recording');
   result.dubbed=records.filter(r=>r.dubbed).length;
   if(choice!=='x')assert(ids.includes(day*100+(choice==='a'?2:3)),'Branch voice '+ids.join(','));
   result.ids=ids;
   if(day===14){
     assert(await p.locator('#follow').isVisible());
     const req=p.waitForRequest(r=>r.isNavigationRequest()&&r.url().endsWith('/index.html?lang='+lang+'&day=15'));
     await p.locator('#follow').click({noWaitAfter:true});await req;
     result.follow=15;
   }
   result.ok=true;
 }catch(e){
   result.error=e.message.slice(0,340);
   await shot('failure').catch(()=>{});
 }finally{
   await p.close();
   result.errors=errors;result.layout=[...layout];result.leaks=[...leaks];
   if(errors.length||leaks.size||layout.size)result.ok=false;
   fs.writeFileSync(path.join(review,id+'.json'),JSON.stringify(result,null,2));
   console.log(id,result.ok?'OK':'FAIL',result.error||'',result.errors.slice(0,2),result.layout.slice(0,3),result.leaks.slice(0,4));
 }
 return result.ok;
}
(async()=>{
 const b=await chromium.launch({headless:true,channel:'chrome',args:['--enable-unsafe-swiftshader']});
 let passed=0;
 try{
   const tasks=[...jobs];
   await Promise.all(Array.from({length:Number(process.env.YUI_WEEK_JOBS||2)},async()=>{
     while(tasks.length)if(await run(b,tasks.shift()))passed++;
   }));
 }finally{await b.close()}
 console.log('Passed',passed,'of',jobs.length);
 if(passed!==jobs.length)process.exitCode=1;
})().catch(e=>{console.error(e);process.exitCode=1});
