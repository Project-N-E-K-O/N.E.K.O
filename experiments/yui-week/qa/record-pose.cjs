'use strict';
// YUI_WEEK_OUT contains the built first-week pages. Pass a separate production
// frame directory. Example: node qa/record-pose.cjs ../work/take7
// Optional YUI_MASTER_DEMO points to the original master demo HTML and matches its
// renderer and heading while using the updated choreography and hint.
const {chromium}=require('playwright');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
const {parseArgs}=require('node:util');
const {positionals,values}=parseArgs({allowPositionals:true,options:{'original-ui':{type:'string'}}});
if(positionals.length!==1||!process.env.YUI_WEEK_OUT)
 throw Error('Set YUI_WEEK_OUT and run node qa/record-pose.cjs <frame-directory> [--original-ui <demo.html>]');
const days=fs.realpathSync(process.env.YUI_WEEK_OUT);
const article=path.join(days,'zh-CN-week1.html');
const url=pathToFileURL(article).href+'#film=7';
const detail=require('../week1-text/zh-CN.json').actions[7].pose[1];
const masterStart=8040,dayStart=1109,length=55,extra=15;
const input=path.resolve(positionals[0]);
function resolveOutput(file){
 if(fs.existsSync(file))return fs.realpathSync(file);
 return path.join(resolveOutput(path.dirname(file)),path.basename(file));
}
const output=resolveOutput(input);
const inside=(parent,child)=>{
 const sub=path.relative(parent,child);
 return !sub||(!path.isAbsolute(sub)&&sub!=='..'&&!sub.startsWith('..'+path.sep));
};
if([input,output].some(dir=>dir.split(path.sep).some(name=>name.toLowerCase()==='release')||inside(days,dir)))
 throw Error('Keep frame output outside the release and the built pages');
assert(fs.statSync(article).isFile(),'Missing first-week page');
function referencePage(file){
 // Read only the explicitly supplied local recording page. The source, film,
 // portrait and deployed assets stay unchanged. No rendered pixels are edited.
 const html=fs.readFileSync(file,'utf8');
 const act=fs.readFileSync(path.resolve(__dirname,'../acting.js'),'utf8');
 let cast=0,story=0;
 const page=html.replace(/<script>([\s\S]*?)<\/script>/g,(raw,js)=>{
   if(js.includes('window.WeekAct=')){cast++;return '<script>\n'+act+'\n</script>'}
   if(js.includes('window.makeStory=')){
    story++;
    const cue=JSON.stringify(detail).replaceAll('<','\\u003c');
    return '<script>'+js+'\n;window.makeStory=(original=>(...args)=>{const q=original(...args);const step=q.find(o=>o.id==="pose");if(step)step.detail='+cue+';return q})(window.makeStory)\n</script>';
   }
   return raw;
 });
 assert(cast===1&&story===1,'Expected one inline first-week story and acting layer');
 return page;
}
const reference=values['original-ui']||process.env.YUI_MASTER_DEMO;
const legacy=reference?referencePage(path.resolve(reference)):null;
fs.mkdirSync(output,{recursive:true});
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
// These are the original pointer-down frames from Day 7 of the 30 fps master.
// Replaying the entire lead-in preserves the Live2D solver and speech history.
const marks={cover:65,star:341,memory:390,recent:444,response:499,edit:565,fill:625,confirm:696,saveMemory:763,back7:832,choice:1003};
const pos=(a,b,u)=>{
 const f=Math.min(1,Math.max(0,u)),v=f*f*(3-2*f);
 const dx=b.x-a.x,dy=b.y-a.y,h=Math.min(.09,46/Math.hypot(dx,dy))*4*v*(1-v);
 return {x:a.x+v*dx+h*dy,y:a.y+v*dy-h*dx};
};
async function run(){
 const browser=await chromium.launch({headless:true,channel:'chromium',args:['--enable-gpu','--use-angle=d3d11','--ignore-gpu-blocklist','--enable-unsafe-swiftshader','--disable-background-networking']});
 const log={fps:30,source:legacy?"original-ui":"zh-CN-week1.html",viewport:[1600,900],issues:[],entries:[],frames:[]};
 try{
  const page=await browser.newPage({offline:true,serviceWorkers:'block',locale:'zh-CN',viewport:{width:1600,height:900},deviceScaleFactor:1,acceptDownloads:false});
  page.on('pageerror',e=>log.issues.push(e.name));
  await page.route(/^https?:/i,r=>{log.issues.push('network');return r.abort()});
  if(legacy)await page.route('**/zh-CN-week1.html*',route=>route.fulfill({status:200,contentType:'text/html; charset=utf-8',body:legacy}));
  await page.goto(url,{timeout:45000});
  await page.evaluate(async()=>{await week.ready;await document.fonts.ready});
  const cdp=await page.context().newCDPSession(page);
  const shot=async name=>{
    const {data}=await cdp.send('Page.captureScreenshot',{format:'png',fromSurface:true,optimizeForSpeed:true,captureBeyondViewport:false});
    const buf=Buffer.from(data,'base64');
    assert(buf.readUInt32BE(16)===1600&&buf.readUInt32BE(20)===900);
    fs.writeFileSync(path.join(output,name),buf);
  };
  let last='',at=0,down=-1,mouse={x:100,y:845},from=mouse,shoot=-1;
  await page.mouse.move(mouse.x,mouse.y);
  for(let n=0;n<1360;n++){
    const s=await page.evaluate(t=>week.tick(t),n/30);
    if(s.step!==last){
      at=n;last=s.step;from=mouse;
      log.entries.push({step:last,n});
      if(last==='pose'){
        assert.equal(s.branch,'A');
        assert.equal(n,dayStart,'Day 7 no longer aligns with the master');
        shoot=n;
        assert.equal(await page.locator('#detail').textContent(),detail);
      }
      console.log(n,last);
    }
    if(log.issues.length)throw Error(log.issues.join(' '));
    if(down>=0&&n===down+3){
      await page.mouse.up();down=-1;
    }
    if(shoot>=0){
      const i=n-shoot;
      if(i===43){await page.mouse.down();down=n}
      const ui=await page.evaluate(detail=>{
        const cur=document.querySelector('#cur');
        return {cursor:cur.hidden?null:[parseFloat(cur.style.left)+5,parseFloat(cur.style.top)+4],pressed:cur.classList.contains('pressed'),
          ready:!document.querySelector('#help').hidden&&document.querySelector('#detail').textContent===detail,
          caption:!document.getElementById('caption').hidden};
      },detail);
      log.frames.push({frame:i,original:masterStart+i,t:n/30,step:s.step,age:s.age,accepted:s.accepted,...ui});
      assert.equal(s.step,i<length?'pose':'count');
      if(i<length)assert(ui.ready&&s.accepted===(i>=47),'Wrong guide or shutter state');
      if(i===0)assert.deepEqual(ui.cursor,[568,462]);
      if(i===43)assert.deepEqual(ui.cursor,[989,473]);
      await shot(String(i).padStart(3,'0')+'.png');
      if(i===length+extra-1){
        assert.deepEqual(log.issues,[]);
        log.events=await page.evaluate(()=>week.log.slice(-8));
        assert.deepEqual(log.events.slice(-4),[[dayStart/30,'beat','pose'],[38.5,'sfx','tap'],[38.8,'beat','count'],[39,'say',710]]);
        console.log('DONE',shoot,'count',log.entries.at(-1).n);
        return;
      }
      if(i<43){
        mouse=pos({x:568,y:462},{x:989,y:473},(i+1-22)/16);
        await page.mouse.move(mouse.x,mouse.y);
      }
      continue;
    }
    if(last==='heart'&&n-at>=50&&n-at<80){
      mouse=pos(from,{x:568,y:462},(n-at-50)/20);
      await page.mouse.move(mouse.x,mouse.y);
    }
    if(s.accepted||s.mode==='hold'||!s.key||!Number.isFinite(s.x)||!(last in marks))continue;
    const mark=marks[last];
    if(n<mark-25)continue;
    if(n>mark+14)throw Error('Missed original click at '+s.step);
    const target={x:s.x,y:s.y};
    const d=Math.hypot(from.x-s.x,from.y-s.y),duration=14+Math.round(Math.min(1,d/1100)*4);
    if(n<=mark){
      mouse=pos(from,target,(n-(mark-duration-5))/duration);
      await page.mouse.move(mouse.x,mouse.y);
    }
    if(n===mark&&down<0){
      await wait(35);
      const current=await page.evaluate(()=>week.state());
      if(current.step===s.step&&!current.accepted&&current.key===s.key){
        await page.mouse.move(current.x,current.y);
        mouse={x:current.x,y:current.y};
        await page.mouse.down();down=n;
      }
    }
  }
  throw Error('stalled '+last);
 }finally{
  fs.writeFileSync(path.join(output,'timing.json'),JSON.stringify(log,null,2));
  await browser.close();
 }
}
run().catch(e=>{console.error(e.stack.slice(0,470));process.exitCode=1});
