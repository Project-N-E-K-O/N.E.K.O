'use strict';
// node interactive.cjs [en ru ...]      Full playable, one tab at a time.
// CHAT_ONLY=15|first|daily, CHAT_MODE=keyboard|touch|mouse, CHAT_PROOF=1.
// Stage time is stepped, but trusted input, iframe RAF, WebGL, navigation,
// focus, pause, real click handlers and all component layout run in Chromium.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const {pathToFileURL}=require('node:url');
const path=require('node:path');
const {chromium}=require('playwright');
const release=process.env.YUI_RELEASE || require('../paths.cjs').release;
const proof=path.join(require('../paths.cjs').home,'qa-interactive');
if(process.env.CHAT_PROOF)fs.mkdirSync(proof,{recursive:true});
const stage=pathToFileURL(path.join(release,'stage.html')).href;
const all=['en','zh-CN','es','ja','pt','zh-TW','ko','ru'];
const locales=process.argv.length>2?process.argv.slice(2):all;
const results=[],issues=[];
const quick=process.env.CHAT_QUICK==='1';
const only=process.env.CHAT_ONLY||'';
assert.ok(['','15','first','daily'].includes(only));
assert.ok(locales.every(lang=>all.includes(lang)));
assert.ok(!process.env.CHAT_MODE||['keyboard','touch','mouse'].includes(process.env.CHAT_MODE));
const synthetic={en:'Star Corner','zh-CN':'星星专座','zh-TW':'星星專座',es:'Rincón lunar',pt:'Cantinho',ja:'星の席',ru:'Огонёк',ko:'별빛 자리'};
let screens=0;
async function regression(browser,lang,mode) {
  const touch=mode==='touch';
  const code=synthetic[lang];
  const {name,voice,ui}=require('../locales/'+lang+'.json');
  const parts=id=>voice[id].split('|').map(s=>s.trim());
  const fullLine=id=>parts(id).join(/^(zh|ja)/.test(lang)?'':' ');
  const dictionary=require('../../../static/locales/'+lang+'.json');
  const expected=new Set([code,name,name[0].toUpperCase(),dictionary.chat.exportUser[0].toUpperCase(),ui.anon[0].toUpperCase()]);
  const collect=data=>{
    if(typeof data==='string')expected.add(data.trim().replace(/\s+/gu,' '));
    else if(data&&typeof data==='object')Object.values(data).forEach(collect);
  };
  collect(ui);collect(dictionary);
  collect([ui.writeNote+' '+ui.seatHint,ui.suggest+' · '+ui.sample]);
  for(const line of Object.values(voice)){
    collect(line.split('|'));collect(line.split('|').join(/^(zh|ja)/.test(lang)?'':' '));
  }
  const lines=[];
  const page=await browser.newPage({locale:lang==='zh-CN'?'en':'zh-CN',offline:true,permissions:[],hasTouch:touch,
    viewport:touch?{width:915,height:430}:{width:1440,height:900},
    deviceScaleFactor:1,serviceWorkers:'block'});
  const log=(msg)=>console.log(lang,mode,msg);
  let step='boot';
  const method=mode;
  const bug=msg=>issues.push({lang,mode,step,msg});
  page.on('pageerror',e=>bug(e.message.slice(0,160)));
  const local=pathToFileURL(path.resolve(release)+path.sep).href;
  const allowed=url=>url.startsWith(local)||/^(?:data:|blob:|about:)/i.test(url);
  await page.context().route('**/*',r=>allowed(r.request().url())?r.continue():r.abort());
  page.context().on('request',r=>{if(!allowed(r.url())||r.method()!=='GET')bug('Unexpected request '+r.resourceType());});
  page.context().on('page',popup=>{bug('Popup');void popup.close()});
  page.on('websocket',()=>bug('WebSocket'));
  page.on('download',()=>bug('download'));
  page.on('dialog',d=>{bug('dialog');void d.dismiss()});
  page.setDefaultTimeout(8000);
  await page.addInitScript(()=>{
    if(window.top!==window||!location.pathname.endsWith('/stage.html'))return;
    window.playableId=crypto.randomUUID();
    window.stageTime=0;
    // Confirm the synthetic seat name reaches the actual painted tag.
    // Keep the observer private to the page and forward every draw unchanged.
    if(location.hash==='#first'){
      const proto=CanvasRenderingContext2D.prototype,stroke=proto.strokeText;
      window.seatPaint=[];
      proto.strokeText=function(text,...args){
        window.seatPaint.push(String(text));
        return Reflect.apply(stroke,this,[text,...args]);
      };
    }
    const native=window.requestAnimationFrame.bind(window);
    window.requestAnimationFrame=fn=>fn.name==='loop'&&window.candy ? 0:native(fn);
    // Trusted event counters cover both the host and the original iframe UI.
    window.trust=[];
    const record=doc=>doc.addEventListener('click',e=>{
      if(e.isTrusted)trust.push(e.pointerType || 'keyboard');
    },true);
    record(document);
    document.addEventListener('load',e=>{
      if (e.target instanceof HTMLIFrameElement && e.target.contentDocument) {
        record(e.target.contentDocument);
      }
    },true);
  });
  const state=()=>page.evaluate(()=>window.candy.state());
  const tick=async(n=0)=>{
    const s=await page.evaluate(n=>{
      const before=candy.state();
      if(!before.paused)window.stageTime+=n;
      return candy.tick(window.stageTime);
    },n);
    if(s.id&&s.id!==lines.at(-1))lines.push(s.id);
    return s;
  };
  async function ready(route){
    lines.length=0;
    await page.waitForFunction(()=>window.candy?.ready && !document.querySelector('#begin').disabled,null,{timeout:60000});
    await page.evaluate(()=>candy.ready);
    const u=new URL(page.url());
    assert.equal(u.searchParams.get('lang'),lang);
    assert.equal(u.hash,'#'+route);
    assert.equal(await page.evaluate(()=>stageLanguage),lang);
    const data=await page.evaluate(()=>{
      const {ui,name,bank}=YuiTakes[stageLanguage];
      return {ui,name,journey:DayThings.label(stageLanguage),
        lines:Object.fromEntries(Object.entries(bank).map(([id,clip])=>[id,{
          text:clip.text,parts:clip.cues.map(c=>c[1]),
          aligned:clip.cues.every(([at],i)=>at<clip.duration&&(i?at>clip.cues[i-1][0]:at===0))
        }]))};
    });
    assert.deepEqual(data.ui,ui,'Obsolete language bundle '+lang);
    assert.equal(data.name,name);
    assert.equal(Object.keys(data.lines).length,33,'Unexpected rehearsal voice count');
    assert.deepEqual(Object.keys(data.lines),Object.keys(voice));
    for(const [id,clip] of Object.entries(data.lines)){
      assert.deepEqual(clip.parts,parts(id),'Subtitle segments '+lang+' '+id);
      assert.equal(clip.text,fullLine(id),'Chat text '+lang+' '+id);
      assert(clip.aligned,'Subtitle timing '+lang+' '+id);
    }
    collect(data.journey);
    assert.equal((await tick(.24)).name,'cover');
    assert.equal(await page.locator('body.film').count(),0);
    const scene=u.searchParams.get('scene');
    await labels('cover-'+route);
    if(route==='15'){
      const clean=v=>v.trim().replace(/\s+/gu,' ');
      for(const [id,value] of Object.entries({introTitle:ui.lead,lead:ui.title,intro:ui.intro,
        note:ui.tipPlay,begin:scene==='pick'?ui.pick:ui.begin}))
        assert.equal(clean(await page.locator('#'+id).innerText()),clean(value),'D15 '+id);
      const s=await state();
      assert(!s.finishedStory&&!s.answer,'Stale roleplay choice');
      assert.equal(await page.locator('#iceHost iframe').count(),1,'Only the initial answer should be rehearsed');
      assert.equal(await page.locator('#peekScript').count(),0);
    }
    if(route==='daily' && scene){
      const label=await page.locator('#routes [data-route="'+scene+'"]').textContent();
      const cover=await page.locator('#intro').textContent();
      if(process.env.CHAT_PROOF)await page.screenshot({path:path.join(proof,'review-'+lang+'.jpg'),type:'jpeg',quality:85});
      if(cover!==label)bug('Scene '+scene+' cover says '+JSON.stringify(cover)+' instead of '+JSON.stringify(label));
    }
  }
  async function open(route){
    step=route+' cover';
    if(page.url()!=='about:blank')await page.goto('about:blank');
    await page.goto(stage+'?lang='+lang+'#'+route,{waitUntil:'load',timeout:60000});
    await ready(route);
  }
  async function waitFor(key){
    step='await '+key;
    for(let i=0;i<20;i++){
      const s=await state();
      if(s.done||s.want){
        const now=s.done?'end':s.want;
        assert.equal(now,key,JSON.stringify(s));
        await tick(.72);
        await page.waitForTimeout(key==='story'?440:150);
        const final=await tick(.06);
        if(!s.done)assert.ok(final.hit,JSON.stringify(final));
        return final;
      }
      assert.ok((s.id||s.name==='preview')&&!s.paused,JSON.stringify(s));
      if(s.id===1510)await lastTwoLines(s);
      else await tick(s.age<.88?1.04:21);
    }
    throw Error('No interaction '+key);
  }
  // Return physical page coordinates, including the stage scale and any
  // parent-frame transform. Mouse and touch never call HTMLElement.click().
  async function target(key){
    const box=await page.evaluate(key=>{
      const d=document.getElementById('desk'),r=d.getBoundingClientRect();
      let el=null,f=null;
      if(['one','two','three'].includes(key)){
        f=Array.from(document.querySelectorAll('#iceHost iframe')).find(i=>!i.inert&&i.style.visibility!=='hidden');
        el=f?.contentDocument.querySelectorAll('.composer-choice-option')[['one','two','three'].indexOf(key)];
      }else if(['input','send'].includes(key)){
        f=document.querySelector('#iceHost iframe:not([inert])');
        el=f?.contentDocument.querySelector(key==='input'?'textarea.composer-input':'button[data-face="send"][type="submit"]');
      }else if(['enter','story','close'].includes(key)){
        const hit=window.candy.state().hit;
        f=document.querySelector('#panelHost iframe');
        const b=f.getBoundingClientRect(),factor=b.width/f.offsetWidth;
        el=hit&&f.contentDocument.elementFromPoint((r.left+r.width*hit.x/1600-b.x)/factor,(r.top+r.height*hit.y/900-b.y)/factor)?.closest('button,[data-story-id]');
      }else el=document.querySelector(key);
      if(!el)return null;
      const a=el.getBoundingClientRect(), b=f?.getBoundingClientRect(), k=b?b.width/f.offsetWidth:1;
      const x=(b?.x||0)+(a.x+a.width/2)*k,y=(b?.y||0)+(a.y+a.height/2)*k;
      const front=document.elementFromPoint(x,y);
      return {x,y,ok:!!a.width&&!!a.height&&(f?front===f&&el.contains(el.ownerDocument.elementFromPoint(
        a.x+a.width/2,a.y+a.height/2)):el.contains(front)),
        focused:el===el.ownerDocument.activeElement && (!f || document.activeElement===f),
        active:el.ownerDocument.activeElement?.id||el.ownerDocument.activeElement?.className||'-',
        expected:el.id||el.className||'-',label:el.innerText.slice(0,60)};
    },key);
    assert.ok(box?.ok,'Inaccessible: '+key+' '+JSON.stringify(box));
    return box;
  }
  async function tap(key,navigation=false){
    step='press '+key;
    let b=await target(key);
    if(process.env.CHAT_DEBUG)log(key+' '+JSON.stringify(b));
    if(method==='keyboard'){
      for(let i=0;i<18&&!b.focused;i++){
        await page.keyboard.press('Tab');
        b=await target(key);
      }
      assert.ok(b.focused,'Tab cannot reach '+key+' from '+b.active);
      await page.keyboard.press('Enter');
    }else if(method==='touch')await page.touchscreen.tap(b.x,b.y);
    else await page.mouse.click(b.x,b.y);
    if(navigation)return;
    await page.waitForTimeout(key==='story'||key==='#next'?410:100);
    await tick(.16);
  }
  async function navigate(key,route){
    const id=await page.evaluate(()=>playableId);
    await tap(key,true);
    await page.waitForFunction(id=>window.playableId&&playableId!==id,id,{timeout:60000});
    await ready(route);
  }
  async function launch() {
    await tap('#begin');
    assert.notEqual((await state()).name,'cover');
  }
  async function pauseCheck(){
    const s=await state();
    const answer=s.want==='answer'?await target('one'):s.want==='type'?await target('send'):s.want==='guide'?await target('#next'):null;
    // The native settings window owns Escape and closes the panel.
    // Reach the stage's Pause button by Tab while that panel is active.
    if(method==='keyboard'&&s.want!=='enter')await page.keyboard.press('Escape');
    else await tap('#pause');
    const p=await tick(4);
    assert.equal(await page.locator('#pause').innerText(),ui.resume);
    assert.ok(p.paused&&p.seq===s.seq&&p.age===s.age,JSON.stringify(p));
    if(answer){
      if(method==='touch')await page.touchscreen.tap(answer.x,answer.y);
      else await page.mouse.click(answer.x,answer.y);
      assert.ok((await state()).paused);
      assert.equal((await state()).answer,s.answer);assert.equal((await state()).seq,s.seq);
    }
    if(method==='keyboard')await page.keyboard.press('Escape');
    else await tap('#pause');
    assert.ok(!(await tick(.07)).paused);
    assert.equal(await page.locator('#pause').innerText(),ui.pause);
  }
  async function choose(key,id){
    const first=await waitFor('answer');
    await labels('daily-choice-'+first.id);await tap(key);
    const s=await state();
    assert.equal(s.answer,key,JSON.stringify(s));
    assert.equal(s.id,id,JSON.stringify(s));
  }

  async function labels(screen){
    const data=await page.evaluate(()=>{
      const values=[],host=[],react=[],fields=[],overflow=[];
      const squash=v=>v?.trim().replace(/\s+/gu,' ');
      const visible=el=>el.getClientRects().length>0 && el.checkVisibility({visibilityProperty:true,opacityProperty:true});
      function collect(doc,list){
        for(const n of doc.querySelectorAll('*')){
          if(!visible(n))continue;
          const attrs=['title','placeholder','aria-label','alt','data-tooltip','data-neko-tooltip'];
          for(const a of attrs){const value=squash(n.getAttribute(a));if(value)list.push(value);}
          for(const child of n.childNodes){
            if(child.nodeType!==3)continue;
            const label=squash(child.data);if(label)list.push(label);
          }
        }
      }
      collect(document,host);
      for(const f of document.querySelectorAll('iframe')){
        if(!visible(f))continue;
        const d=f.contentDocument;
        if(d.documentElement.lang!==stageLanguage)fields.push('wrong frame language');
        if(d.defaultView.localStorage.length || d.defaultView.sessionStorage.length)fields.push('frame storage');
        if(f.closest('#iceHost')){
          if(d.defaultView.indexedDB!==undefined||d.defaultView.BroadcastChannel!==undefined)fields.push('shared chat bridge');
          if(!['camera','microphone','display-capture'].every(api=>f.allow.includes(api+" 'none'")))fields.push('chat permission');
          collect(d,react);
          for (const n of d.querySelectorAll('.composer-galgame-option-text-inner,.compact-export-history-content')){
            if(visible(n)&&n.scrollWidth>n.clientWidth+1)overflow.push(n.className);
          }
        }else collect(d,values);
      }
      const buttons=Array.from(document.querySelectorAll('#desk button')).filter(visible);
      for(const n of buttons){
        const b=n.getBoundingClientRect();
        // The production primary button's star intentionally projects
        // beyond its right edge. Measure the lettering, not the decoration.
        const range=document.createRange();range.selectNodeContents(n);
        const clips=Array.from(range.getClientRects()).some(r=>r.x<b.x-2||r.right>b.right+2||r.y<b.y-2||r.bottom>b.bottom+2);
        if(b.left<0||b.top<0||b.bottom>innerHeight+1||b.right>innerWidth+1||clips)overflow.push(n.id||n.dataset.route);
      }
      if(localStorage.length||sessionStorage.length)fields.push('host storage');
      return {host,values,react,fields,overflow};
    });
    screens++;
    for(const v of [...data.host,...data.values,...data.react]){
      if(/(?:undefined|null|\uFFFD|\{\{[\w.]+\}\}|(?:common|chat|theater|tutorial|settings)\.[\w.]+|story_[a-z0-9_-]+)/iu.test(v)
        || (!/^(zh|ja)/.test(lang)&&/\p{Script=Han}/u.test(v)))bug(screen+' untranslated '+v.slice(0,90));
    }
    for(const label of [...data.host,...data.react]){
      if(!expected.has(label)&&!label.split(' · ').every(t=>expected.has(t))&&!/^\d \/ \d$/.test(label))
        bug(screen+' unknown label '+label.slice(0,90));
    }
    for(const message of [...data.fields,...data.overflow])bug(screen+' '+message);
    if(process.env.CHAT_PROOF)await page.screenshot({path:path.join(proof,lang+'-'+mode+'-'+screen+'.jpg'),type:'jpeg',quality:86});
  }
  async function chatOptions(options){
    const got=await page.evaluate(()=>{
      const active=Array.from(document.querySelectorAll('#iceHost iframe')).filter(f=>!f.inert&&f.style.visibility!=='hidden');
      if(active.length!==1)throw Error('Expected one active React chat');
      return [...active[0].contentDocument.querySelectorAll('.composer-choice-option')].map(el=>el.innerText.trim());
    });
    assert.deepEqual(got,options);
  }
  async function choice(key,id,expectedChoices){
    const s0=await waitFor('answer');
    assert.equal(s0.id,id>=1602?1601:1505);
    await chatOptions(expectedChoices);
    await labels('choice-'+(await state()).id);
    await pauseCheck();
    await tap(key);
    const s=await state();
    assert.equal(s.answer,key);
    assert.equal(s.id,id,JSON.stringify(s));
  }
  async function lastTwoLines(s){
    // The recorded tail and pickup contribute to the 2.3 s audible pause.
    // Measure the shorter interval between media clips separately.
    for(let i=0;i<20&&!s.voice&&s.id===1510;i++)s=await tick(.05);
    assert.equal(s.voice,1510);
    const [first,last]=await page.evaluate(()=>[1510,1511].map(id=>YuiTakes[stageLanguage].bank[id].duration));
    assert.equal((await tick(first-.05)).voice,1510);
    assert.equal(await page.locator('#caption').innerText(),parts(1510).at(-1));
    // The next pose may start before its audio. Its subtitle must wait.
    let elapsed=-.05;
    for(const offset of [.2,1,2.05]){
      s=await tick(offset-elapsed);
      elapsed=offset;
      assert.equal(s.voice,0);
      assert.equal(s.want,'');
      assert.equal(await page.locator('#caption:visible,#help:visible,#finish:visible').count(),0);
    }
    for(let i=0;i<6&&!s.voice;i++){
      s=await tick(1/30);
      if(!s.voice)assert.equal(await page.locator('#caption').isVisible(),false,'Early subtitle');
    }
    assert.equal(s.voice,1511,'Expected 1511 between 2.05 and 2.25 s after 1510');
    assert.equal(await page.locator('#caption').innerText(),parts(1511)[0]);
    assert.equal((await tick(last-.05)).voice,1511);
    assert.equal(await page.locator('#caption').innerText(),parts(1511).at(-1));
    const after=await tick(3);
    assert.equal(after.name,'invitation');
    assert.equal(after.want,'guide');
  }
  async function idleCurtain(before,answer,route){
    // Let the stage clock run past any spoken line or transition.
    const idle=await tick(30);
    assert.equal(idle.seq,before.seq,'Advanced without a click');
    assert.equal(idle.name,before.name);
    assert.equal(idle.want,before.want);
    assert.equal(idle.answer,answer);
    assert.ok(idle.finishedStory&&!idle.continued&&!idle.returning);
    assert.equal(idle.slide,0);
    assert.equal(idle.voice,0);
    assert.deepEqual(lines,route);
    assert.equal(await page.locator('#caption').isVisible(),false);
    assert.equal(await page.locator('#iceHost iframe:not([inert])').count(),0);
    assert.equal(await page.locator('#carry:visible,#returnToChat:visible,#peekScript').count(),0);
    const actions=await page.locator('#help button:visible,#finish button:visible').evaluateAll(nodes=>nodes.map(n=>n.id));
    assert.deepEqual(actions,idle.done?['review','talk','follow']:['next']);
  }
  async function invitation(answer,route){
    const s=await waitFor('guide');
    assert.equal(s.name,'invitation');
    await idleCurtain(s,answer,route);
    assert.equal(await page.locator('#action').innerText(),ui.more);
    assert.equal(await page.locator('#detail').innerText(),ui.moreNote);
    assert.equal(await page.locator('#next').innerText(),ui.guide);
    await labels('invitation');
    await pauseCheck();
    await tap('#next');
    assert.equal((await state()).id,1512);
  }
  async function library(early=false){
    if(early){
      const s=await tick(.98);
      assert.equal(s.id,1512);assert.equal(s.want,'');
      const host=page.frameLocator('#panelHost iframe');
      await host.locator('.theater-market-enter').click({timeout:3500});
      await host.locator('[data-story-id="story_ccc0763441e3"]').click({timeout:3500});
      await page.waitForTimeout(390);
      assert.equal((await state()).id,1512);
    }else{
      await waitFor('enter');await labels('enter');await tap('enter');
      await waitFor('story');await labels('story');await tap('story');
      assert.equal(await page.locator('#action').innerText(),ui.start);
      await labels('start');
      const start=page.frameLocator('#panelHost iframe').locator('#theater-start-btn');
      assert.equal(await start.evaluate(el=>!!el.closest('[inert]')),true);
    }
    await waitFor('close');await labels('close');
    if(method==='keyboard'){await page.keyboard.press('Escape');await tick(.14);}
    else await tap('close');
  }
  async function story(){
    await open('15');
    const mute=await page.locator('#mute').innerText();
    await tap('#mute');assert.notEqual(await page.locator('#mute').innerText(),mute);
    await tap('#mute');assert.equal(await page.locator('#mute').innerText(),mute);
    // Replay from the beginning and change both answers directly at the choice.
    for(const [restart,answer,skip] of [
      ['', 'one', false], ['#review', 'two', true], ['#talk', 'one', true], ['#talk', 'two', false]
    ]){
      if(restart)await navigate(restart,'15');
      await launch();
      const route=restart==='#talk'?[1505]:[1501,1502,1503,1504,1505];
      assert.equal((await state()).id,route[0]);
      const branch=answer==='two'?[1508,1509]:[1506,1507];
      await choice(answer,branch[0],[ui.a,ui.b]);
      route.push(...branch,1510,1511);
      await invitation(answer,route);
      if(skip){
        await waitFor('enter');await pauseCheck();
        assert.equal(await page.locator('#skip').innerText(),ui.skipToEnd);
        if(mode==='keyboard')await tap('#skip');
        else {
          const close=page.frameLocator('#panelHost iframe').locator('.nk-winbtn--close:visible').first();
          if(touch)await close.tap();else await close.click();
        }
      }else await library(!restart&&lang==='zh-CN'&&mode==='mouse');
      const end=await waitFor('end');
      await idleCurtain(end,answer,[...route,1512]);
      assert.equal(await page.locator('#talk').innerText(),ui.pick);
      await labels('theater-end');
      results.push(lang+' '+(answer==='two'?'B':'A')+' → '+(skip?'close':'library')+' → end '+mode);
    }
    await gallery('#follow','b');
    await open('15');await launch();await navigate('#again','15');
    await launch();assert.equal((await state()).id,1501);
    await gallery('#choose','a');
    results.push(lang+' D15 replay, retry and both gallery exits');
  }
  async function gallery(button,scene){
    await tap(button,true);
    await page.waitForURL(u=>u.pathname.endsWith('/index.html')&&u.searchParams.get('lang')===lang,{timeout:20000});
    assert.equal(new URL(page.url()).searchParams.get('scene'),scene);
  }
  async function seatTag(value){
    const rows=await page.evaluate(()=>window.seatPaint);
    assert.ok(rows.join('').replace(/\s+/gu,'').includes(value.replace(/\s+/gu,'')),'Missing embroidered name');
    assert.ok(!JSON.stringify(await state()).includes(value),'Seat name in exposed state');
  }
  async function couch(){
    await open('first');await launch();
    assert.equal((await state()).id,1601);
    const branch=all.indexOf(lang)%2;
    await choice(branch?'two':'one',branch?1603:1602,[ui.yes,ui.no]);
    const s=await waitFor('type');
    assert.equal(s.id,1604);
    assert.equal(await page.locator('#action').innerText(),ui.write);
    assert.equal(await page.locator('#detail').innerText(),ui.writeNote+' '+ui.seatHint);
    assert.equal(await page.locator('#next').innerText(),ui.suggest+' · '+ui.sample);
    await labels('input');
    const frame=page.frameLocator('#iceHost iframe:not([inert])');
    const edit=frame.locator('textarea.composer-input');
    const send=frame.locator('button[data-face="send"][type="submit"]');
    assert.equal(await edit.inputValue(),'');
    assert.equal(await edit.getAttribute('placeholder'),dictionary.chat.textInputPlaceholder);
    assert.ok(await edit.isEditable());
    assert.equal(await send.count(),0);
    if(method==='keyboard')assert.ok((await target('input')).focused);
    else await tap('input');
    await page.keyboard.insertText('  ');await page.keyboard.press('Enter');
    assert.equal((await state()).want,'type');
    await page.keyboard.press('Control+a');await page.keyboard.press('Backspace');
    if(lang==='zh-CN'){
      // Use Chromium's editing pipeline. The first Enter confirms the
      // candidate and must not send an incomplete pinyin syllable.
      const cdp=await page.context().newCDPSession(page);
      try{
        await edit.evaluate(el=>el.addEventListener('keydown',event=>{
          el.ownerDocument.defaultView.confirmedCandidate=event.isTrusted&&event.key==='Enter'&&event.isComposing;
        },{once:true,capture:true}));
        await cdp.send('Input.imeSetComposition',{text:'xing',selectionStart:4,selectionEnd:4});
        // A real IME consumes the character event. Sending an additional
        // CR via keyboard.press would insert a spurious newline in Chromium.
        const key={key:'Enter',code:'Enter',windowsVirtualKeyCode:229};
        await cdp.send('Input.dispatchKeyEvent',{type:'rawKeyDown',...key});
        await cdp.send('Input.dispatchKeyEvent',{type:'keyUp',...key});
        assert.equal(await edit.evaluate(el=>el.ownerDocument.defaultView.confirmedCandidate),true);
        assert.equal((await state()).want,'type');
        await cdp.send('Input.insertText',{text:code});
      }finally{await cdp.detach();}
    }else if(lang==='en')await page.keyboard.type(code);
    else await page.keyboard.insertText(code);
    await send.waitFor({state:'visible',timeout:3000});
    assert.equal(await send.getAttribute('aria-label'),dictionary.chat.send);
    assert.equal(await edit.inputValue(),code);
    await labels('draft');
    await pauseCheck();
    assert.equal(await edit.inputValue(),code);
    if(method==='keyboard'||lang==='zh-CN'){
      assert.ok((await target('input')).focused);
      await page.keyboard.press('Enter');
    }else await tap('send');
    await page.waitForFunction(()=>candy.state().id===1605,null,{timeout:2400});
    const accepted=await state();
    await page.keyboard.press('Enter');
    await tick(.27);
    assert.equal((await state()).seq,accepted.seq,'Duplicate submission');
    await page.waitForTimeout(160);
    const echo=await page.evaluate(()=>{
      const d=[...document.querySelectorAll('#iceHost iframe')].find(f=>f.contentDocument.querySelector('textarea.composer-input')&&!f.contentDocument.querySelector('.composer-choice-option')
        && f.style.visibility!=='hidden')?.contentDocument;
      return d&&{rows:[...d.querySelectorAll('.compact-export-history-bubble')].map(el=>el.innerText),value:d.querySelector('textarea.composer-input')?.value};
    });
    assert.equal(echo?.value,'');
    assert.equal(echo.rows.filter(row=>row.includes(code)).length,1);
    await labels('echo');
    await waitFor('end');
    assert.deepEqual(lines,[1601,branch?1603:1602,1604,1605,1606]);
    await seatTag(code);
    assert.equal(await page.locator('#endTitle').innerText(),ui.seatEnd);
    await labels('seat-end');
    assert.ok(!page.url().includes(encodeURIComponent(code)));
    results.push(lang+' first '+(branch?'B':'A')+' '+(lang==='zh-CN'?'IME+Enter':mode));
  }
  async function newSeat(){
    await navigate('#review','first');await launch();
    const other=all.indexOf(lang)%2===0;
    await choice(other?'two':'one',other?1603:1602,[ui.yes,ui.no]);await waitFor('type');
    const box=page.frameLocator('#iceHost iframe:not([inert])').locator('textarea.composer-input');
    assert.equal(await box.inputValue(),'');
    assert.ok(!(await box.evaluate((el,old)=>el.ownerDocument.body.innerText.includes(old),code)));
    if(lang==='zh-CN'){
      await tap('input');await page.keyboard.insertText(code);
      assert.equal(await box.inputValue(),code);
    }
    await tap('#next');await waitFor('end');
    assert.deepEqual(lines,[1601,other?1603:1602,1604,1605,1606]);
    await seatTag(ui.sample);
    assert.ok(!(await page.evaluate(v=>seatPaint.join('').includes(v),code)));
    results.push(lang+' first restart and suggested name');
  }
  async function daily(){
    await open('daily');
    await launch();
    assert.equal(await page.locator('#routes > button').count(),4);
    const report=await page.evaluate(()=>[...document.querySelectorAll('#routes > button')].map(e=>[e.dataset.route,e.getAttribute('aria-current'),e.innerText]));
    assert.deepEqual(report.map(v=>v[0]),['hide','journey','deliver','chapter13']);
    assert.equal(report[0][1],'true');
    if(!quick){
      if(['en','ko','es'].includes(lang)){
        await choose('one',2);await choose('one',7);await choose('two',5);
      }else if(['ru','zh-CN'].includes(lang)){
        await choose('three',0);
        assert.ok(await page.locator('#finish').evaluate(e=>e.classList.contains('quiet')));
      }else await choose('two',3);
      await waitFor('end');
      await tap('[data-route="journey"]');await waitFor('move');await tap('#move');
      await waitFor('together');await tap('#move');await waitFor('end');
      await tap('[data-route="deliver"]');
      const order=all.indexOf(lang)%3;
      await choose(['one','two','three'][order],[11,12,0][order]);await waitFor('end');
    }
    await tap('[data-route="chapter13"]');assert.equal((await state()).id,13);
    await waitFor('end');
    await labels('daily-end');
    const overlap = await page.evaluate(()=>{
      const area = s=>document.querySelector(s).getBoundingClientRect();
      const title=area('#endTitle'),routeButtons=[...document.querySelectorAll('#routes button')];
      const rows=routeButtons.map(e=>e.getBoundingClientRect());
      const intersect=box=>Math.max(0,Math.min(box.bottom,title.bottom)-Math.max(box.y,title.y));
      return {titleY:[title.y,title.bottom], height:title.height,
        menuHeight:area('#routes').height,covered:Math.max(...rows.map(intersect)),text:document.querySelector('#endTitle').textContent};
    });
    if (overlap.covered>2) bug('menu/title bounds '+JSON.stringify(overlap));
    if(process.env.CHAT_PROOF)await page.screenshot({path:path.join(proof,'menu-'+lang+'.jpg'),type:'jpeg',quality:84});
    results.push(lang+' daily '+mode);
  }
  async function back(){
    await navigate('#review','daily');
    assert.equal(new URL(page.url()).searchParams.get('scene'),'chapter13');
    await launch();assert.equal((await state()).id,13);
    await waitFor('end');await navigate('#follow','15');
    await tap('#leave',true);
    await page.waitForURL(u=>u.pathname.endsWith('/index.html')&&u.searchParams.get('lang')===lang,{timeout:8000});
    results.push(lang+' daily replay and return');
    assert.equal(new URL(page.url()).searchParams.get('scene'),'a');
    await open('daily');await launch();await tap('#choose',true);
    await page.waitForURL(u=>u.pathname.endsWith('/index.html')&&u.searchParams.get('lang')===lang,{timeout:8000});
    assert.equal(new URL(page.url()).searchParams.get('scene'),'daily');
    results.push(lang+' daily gallery');
  }
  async function attempt(fn){
    try{await fn();log('OK '+fn.name);return true;}
    catch(e){
      let s='';try{s=JSON.stringify(await state());}catch{}
      if(process.env.CHAT_DEBUG)console.log(await page.evaluate(()=>{const w=document.querySelector('#panelHost iframe')?.contentWindow;return {trusted:window.trust,story:[...w?.document.querySelectorAll('[data-story-id]')||[]].map(n=>[n.dataset.storyId,n.getAttribute('aria-selected'),n.innerText.slice(0,36)]),text:w?.document.querySelector('#theater-detail-title')?.textContent};}).catch(()=>{}));
      bug(e.message.slice(0,350)+' '+s);
      log('FAIL '+fn.name+' '+step+' '+issues.at(-1).msg);return false;
    }
  }
  try{
    if(!quick&&(!only||only==='15')){
      await attempt(story);
    }
    if(!quick&&(!only||only==='first')){
      const done=await attempt(couch);
      if(done)await attempt(newSeat);
    }
    const did=(!only||only==='daily')&&await attempt(async function dailyMenu(){await daily();});
    if(did&&(quick||lang==='en'||lang==='pt'))await attempt(back);
  }finally{await page.close();}
}

(async()=>{
 const browser=await chromium.launch({channel:'chromium',headless:true,chromiumSandbox:true,args:[
   '--enable-gpu',
   '--disable-background-networking','--mute-audio']});
 try {
   for(const lang of locales){
     const mode=['es','pt','zh-TW'].includes(lang)?'touch':['ko','ja','ru'].includes(lang)?'keyboard':'mouse';
     await regression(browser,lang,process.env.CHAT_MODE||mode);
   }
 }finally{await browser.close();}
 console.log(JSON.stringify({screens,results,issues},null,2));
 if(issues.length)process.exitCode=1;
})().catch(e=>{console.error(e);process.exitCode=1;});
