'use strict';
// YUI_LANG=en node qa/next-ui/d11/check.cjs [--touch] [--shots]
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const {chromium}=require('playwright');
const address=require('../../week-stage/check-address.cjs');
const {home}=require('../../../../yui-everyday/paths.cjs');
const {lang,photo,candy}=require('../../../memory-copy.cjs');
const touch=process.argv.includes('--touch'), shots=process.argv.includes('--shots');
const dir=path.join(home,'memory-audit',lang,touch?'touch':'mouse');
const origin=path.join(__dirname,'../../..');
const source=require(path.join(origin,'memory.cjs'))()+require(path.join(origin,'album.cjs'))()+require('./part.cjs')();
const viewport=touch?{width:932,height:430}:{width:1600,height:900};
const scale=Math.min(viewport.width/1600,viewport.height/900);
async function checkAlbum(page){
  const result=await page.evaluate(async()=>{
    const album=await createWeekAlbum();
    const clean=document.createElement('canvas');clean.width=1600;clean.height=900;
    const pen=clean.getContext('2d');pen.fillStyle='#f0c737';pen.fillRect(650,350,80,80);
    album.capture(clean);
    const extracts=[];
    const labels=['captionA','captionB'];
    for(const key of labels){
      const line=weekPhoto[key];
      const poster=album.exportPhoto({line});
      const redraw=album.reprint(poster,key==='captionA'?'A':'B');
      const ctx=poster.getContext('2d'),other=redraw.getContext('2d');
      const square=c=>c.getImageData(912,460,1,1).data.join();
      if(square(ctx)!=='240,199,55,255'||square(other)!==square(ctx))throw Error('Changed photograph');
      const strip=document.createElement('canvas');
      strip.width=1152;strip.height=124;
      strip.getContext('2d').drawImage(poster,0,1288,2304,248,0,0,1152,124);
      extracts.push({text:album.caption(line),size:[poster.width,poster.height],data:strip.toDataURL().split(',')[1]});
    }
    album.clear();
    return {extracts,noPhoto:album.exportPhoto()===null};
  });
  assert(result.noPhoto);
  result.extracts.forEach((clip,i)=>{
    assert.equal(clip.text,photo[i?'captionB':'captionA']);
    assert.deepEqual(clip.size,[2304,1536]);
    if(shots)fs.writeFileSync(path.join(dir,'strip-'+i+'.png'),Buffer.from(clip.data,'base64'));
  });
}
(async()=>{
 const browser=await chromium.launch({channel:'chromium',headless:true});
 try{
  const page=await browser.newPage({viewport,offline:true,hasTouch:touch,isMobile:touch,serviceWorkers:'block'});
  const errors=[],leaks=new Set();
  if(shots)fs.mkdirSync(dir,{recursive:true});
  page.setDefaultTimeout(15000);
  page.on('pageerror',e=>{errors.push(e.message);console.error(e.message);});
  page.on('request',r=>{if(!/^(data:|about:|blob:)/.test(r.url()))errors.push(r.url().slice(0,100));});
  page.on('popup',()=>errors.push('popup'));
  page.on('download',()=>errors.push('download'));
  await page.setContent('<!doctype html><html lang="'+lang+'"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>body{margin:0;overflow:hidden;background:#edf6fc}#host{position:absolute;inset:0;width:1600px;height:900px;pointer-events:none;transform-origin:0 0;transform:scale('+scale+')}</style><div id="host"></div>'+source+'</html>');
  await page.evaluate(()=>{window.unexpected=[];addEventListener('message',e=>{if(e.data?.type==='memory_edited')unexpected.push('write');});});
  await checkAlbum(page);
  for(const [part,sequence] of [
    ['memory',['guide','expand','dismiss','recent','response','edit','fill','confirm','saveMemory','close']],
    ['next11',['profile','entry','why','dismiss','edit','fill','save','close']]
  ]){
    await page.evaluate(async name=>{
      window.log=[];
      window.item=await WeekParts[name](document.querySelector('#host'),(key,value)=>log.push([key,value]));
    },part);
    await page.waitForTimeout(180);
    async function audit(key){
      const state=await page.evaluate(()=>{
        const doc=item.frame.contentDocument;
        return {lang:doc.documentElement.lang,text:doc.body.innerText,labels:[...doc.querySelectorAll('[title],[aria-label],[placeholder]')]
          .filter(el=>el.getClientRects().length).flatMap(el=>[el.title,el.getAttribute('aria-label'),el.getAttribute('placeholder')]).filter(Boolean)};
      });
      assert.equal(state.lang,lang);
      if(part==='next11')assert([state.text,...state.labels].every(text=>!address.test(text)),lang+' D11 '+key+' unexpected address');
      if(!['ja','zh-CN','zh-TW'].includes(lang)){
        for(const label of [...state.text.split('\n'),...state.labels]){
          if(/\p{Script=Han}/u.test(label))leaks.add(label);
        }
      }
      if(shots && ['initial','expand','response','fill','saveMemory','entry','why','save'].includes(key))
        await page.screenshot({path:path.join(dir,part+'-'+key+'.png')});
    }
    await audit('initial');
    for(const key of sequence) {
      const target=await page.evaluate(key=>{
        item.do('center',key);
        const e=item.targets()[key];
        if(!e)return null;
        const f=item.frame.getBoundingClientRect(),s=f.width/item.frame.offsetWidth;
        const b=e.getBoundingClientRect(),x=b.x+b.width/2,y=b.y+b.height/2;
        const hit=item.frame.contentDocument.elementFromPoint(x,y);
        return {x:f.x+x*s,y:f.y+y*s,visible:e.contains(hit),hit:hit?.outerHTML.slice(0,86),text:e.value||e.innerText};
      },key);
      assert(target?.visible,part+' '+key+' '+JSON.stringify(target));
      if(key==='response')assert.equal(target.text,photo.before);
      if(touch)await page.touchscreen.tap(target.x,target.y);else await page.mouse.click(target.x,target.y);
      try{await page.waitForFunction(key=>log.some(x=>x[0]===key),key);}
      catch(e){console.error(part,key,target,await page.evaluate(()=>[log,item.frame.contentDocument.body.innerText.slice(-600)]));throw e;}
      if(key!=='close'){
        await page.waitForTimeout(['guide','expand','dismiss','profile','why','entry','recent','edit','confirm'].includes(key)?260:40);
        await audit(key);
      }
      if(key==='fill')assert.equal(await page.evaluate(()=>item.targets().fill.value),part==='memory'?photo.after:candy.correction);
      if(key==='why')assert.equal(await page.evaluate(()=>item.targets().source.textContent),candy.quote);
      if(key==='save')assert.ok(await page.evaluate(()=>item.targets().entry.innerText).then(s=>s.includes(candy.correction)));
      if(key==='saveMemory')assert.equal(await page.evaluate(()=>item.targets().response.textContent),photo.after);
    }
    await page.evaluate(()=>item.destroy());
  }
  assert.deepEqual(await page.evaluate(()=>unexpected),[]);
  assert.deepEqual(errors,[]);
  assert.deepEqual([...leaks],[]);
  console.log(lang,touch?'touch':'mouse','OK');
 } finally {await browser.close()}
})().catch(e=>{console.error(lang,e);process.exitCode=1});
