'use strict';
// In-memory offline click-through. One process per language, no profile or disk storage.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const address=require('../../week-stage/check-address.cjs');
const {lang,locale,name}=require('../../../chat-controls-i18n/index.cjs');
const story=require('../../../../yui-everyday/locales/'+lang+'.json');
const copy=n=>require('../d'+n+'/locales/'+lang+'.json');
const debug=!!process.env.YUI_TEST_LOG;
const screenshot=process.env.YUI_TEST_SHOTS;
const clean=s=>s.replace(/\s/g,'');
async function main(){
  const browser=await chromium.launch({headless:true});
  const errors=[], warnings=new Set();
  try{
    const p=await browser.newPage({offline:true,viewport:{width:992,height:720},acceptDownloads:false});
    p.on('pageerror',e=>errors.push(e.message));
    p.on('download',()=>errors.push('download'));
    await p.route('**/*',r=>{errors.push('network');return r.abort()});
    const wait=()=>p.waitForTimeout(250);
    async function start(day) {
      const html=require('../d'+day+'/part.cjs')();
      await p.setContent('<!doctype html><style>html,body{margin:0}</style><main id="host"></main>'+html);
      const frameLang=await p.evaluate(async n=>{
        window.events=[];
        window.panel=await WeekParts['next'+n](document.querySelector('main'),id=>events.push(id),{top:0,left:0});
        const w=panel.frame.contentWindow;
        window.fills=[];
        const ctx=w.CanvasRenderingContext2D.prototype, old=ctx.fillText;
        ctx.fillText=function(text,x,y,...args){
          fills.push([text,Math.round(x),Math.round(y),this.canvas.width,this.canvas.height]);
          return old.call(this,text,x,y,...args);
        };
        return panel.frame.contentDocument.documentElement.lang;
      },day);
      assert.equal(frameLang,lang);
      await wait();
    }
    const close=()=>p.evaluate(()=>panel.destroy());
    const command=(action,value)=>p.evaluate(([a,v])=>panel.do(a,v),[action,value]);
    async function observe(phase) {
      const snap=await p.evaluate(()=>{
        const doc=panel.frame.contentDocument,cut=[],labels=[];
        const input=doc.querySelector('#chat-input'),log=doc.querySelector('#message-log');
        if(input){
          const css=panel.frame.contentWindow.getComputedStyle(input);
          const ctx=doc.createElement('canvas').getContext('2d');
          ctx.font=css.font;
          const width=input.clientWidth-parseFloat(css.paddingLeft)-parseFloat(css.paddingRight);
          if(ctx.measureText(input.placeholder).width>width)cut.push('placeholder '+input.placeholder);
          if(log.scrollHeight>log.clientHeight)cut.push('message log '+(log.scrollHeight-log.clientHeight));
        }
        for(const el of doc.querySelectorAll('*')){
          if(!el.getClientRects().length||el.closest('[hidden]')) continue;
          for(const attr of ['title','aria-label','placeholder','alt']){
            const v=el.getAttribute(attr);
            if(v)labels.push(v);
          }
          const text=el.innerText?.trim();
          if(text&&!el.childElementCount&&el.clientWidth&&(el.scrollWidth>el.clientWidth+2||el.scrollHeight>el.clientHeight+2)){
            cut.push([el.id||el.className,text.slice(0,48),el.scrollWidth-el.clientWidth,el.scrollHeight-el.clientHeight].join('/'));
          }
        }
        return {body:doc.body.innerText,labels,cut,draft:[...doc.querySelectorAll('textarea')].map(e=>e.value).join('')};
      });
      if(debug)console.log(phase,snap.body.replaceAll('\n','/'),snap.cut);
      if(screenshot)await p.screenshot({path:screenshot+'/'+lang+'-'+phase+'.png'});
      const text=[snap.body,snap.draft,...snap.labels].join('\n');
      assert(!address.test(text),lang+' '+phase+' unexpected address');
      for(const cut of snap.cut)warnings.add(cut);
      if(!/^(zh|ja)/.test(lang))for(const word of text.split('\n').filter(s=>/[\u3400-\u9fff]/.test(s)))errors.push(phase+' untranslated '+word);
      for(const word of text.split('\n').filter(s=>/^(?:chat|drawingGuess|workNote|common)\.\w+|{{\w+}}/.test(s)))errors.push(phase+' unresolved '+word);
      return text;
    }
    async function click(key) {
      const at=await p.evaluate(k=>{
        const f=panel.frame,r=f.getBoundingClientRect(),el=panel.targets()[k];
        if(!el||el.disabled)return null;
        const b=el.getBoundingClientRect();
        const x=b.x+b.width/2,y=b.y+b.height/2;
        return {x:r.x+x*r.width/f.offsetWidth,y:r.y+y*r.height/f.offsetHeight,hit:el.contains(f.contentDocument.elementFromPoint(x,y))};
      },key);
      assert.ok(at?.hit,key+' unavailable '+JSON.stringify(at));
      await p.mouse.click(at.x,at.y);
      await p.waitForFunction(k=>events.includes(k),key,{timeout:4000});
      await wait();
    }
    for(const k of ['confirm','decline']){
      await start(12);
      const t=await observe('draft');
      for(const s of [copy(12).start,copy(12).reply,copy(12).request])assert.ok(clean(t).includes(clean(s)),s);
      await click('send');
      const a=await observe('ask');
      for(const s of [locale.agent.ask.yes,locale.agent.ask.no,locale.workNote.confirmSave])assert.ok(clean(a).includes(clean(s)),s);
      await click(k);
      const b=await observe(k);
      assert.equal(b.includes(locale.workNote.saved),k==='confirm');
      assert.equal(await p.evaluate(()=>!!panel.targets().saved),k==='confirm');
      assert.deepEqual(await p.evaluate(()=>events),['send',k]);
      await close();
    }
    await start(13);
    const t=await observe('export');
    for(const s of [story.voice[13],story.voice[14]])assert.ok(clean(t).includes(clean(s)),s);
    for(const key of ['export','all','preview']){
      await click(key);
      await observe('after-'+key);
    }
    const fills=await p.evaluate(()=>window.fills);
    if(debug)console.log('PNG',fills.slice(-20));
    assert(fills.every(([text])=>!address.test(text)),lang+' PNG unexpected address');
    const png=clean(fills.map(v=>v[0]).join(''));
    const stamp=new Intl.DateTimeFormat(lang,{hour:'numeric',minute:'2-digit'}).format(new Date(2026,11,28,17,59,50));
    for(const s of [story.voice[13],story.voice[14],name,stamp])assert.ok(png.includes(clean(s)),s);
    await command('zoom',1);
    await observe('zoom');
    assert.deepEqual(await p.evaluate(()=>events),['export','all','preview']);
    await close();
    await start(14);
    const q=await observe('fish');
    assert.ok(q.includes(copy(14).fish));
    await command('draw',1);
    assert.equal(await p.evaluate(()=>panel.state().hasDrawn),true);
    await click('done');
    await command('guess');
    await wait();
    const g=await observe('guess');
    assert.ok(g.includes(copy(14).line));
    assert.deepEqual(await p.evaluate(()=>events),['done']);
    await close();
    assert.deepEqual(errors,[]);
    console.log(lang,'D12..14 OK; inspect',Array.from(warnings));
  }finally{
    if(errors.length)console.log('errors',errors.slice(0,8));
    await browser.close();
  }
}
main().catch(e=>{console.error(e);process.exitCode=1});
