'use strict';
// node audit-15b.cjs [zh-CN en ...]   Verify the released file in film mode.
// EARLY=1 clicks the real settings arrow before line 1512 finishes.
// AUDIT_TEXT_ONLY=1 skips screenshot writes.
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),{pathToFileURL}=require('node:url');
const {languages,program,lamp}=require('./program.cjs');
const base=process.env.YUI_RELEASE || require('../paths.cjs').release;
const url=file=>pathToFileURL(path.join(base,file)).href;
const early=process.env.EARLY==='1';
const out=path.join(require('../paths.cjs').home,'audit-15b');
fs.mkdirSync(out,{recursive:true});
const langs=process.argv.length>2?process.argv.slice(2):languages;
const clean=v=>v.replace(/\s+/gu,' ').trim();
function inspect(label) {
  const pane=document.querySelector('#panelHost iframe'),d=pane.contentDocument;
  const txt=id=>document.getElementById(id).textContent;
  const state=candy.state(),box=n=>n.getBoundingClientRect();
  const help=box(document.getElementById('help')),b=box(pane);
  const overflow=[];
  for(const id of ['topic','action','detail','next','skip','caption','progress']) {
    const n=document.getElementById(id);
    if(!n.getClientRects().length||!n.textContent)continue;
    const p=box(n),r=document.createRange();r.selectNodeContents(n);
    for(const line of r.getClientRects()){
      if(line.left<p.left-2||line.right>p.right+2||line.top<p.top-3||line.bottom>p.bottom+3||
        line.left<0||line.top<0||line.bottom>900||line.right>1600)overflow.push(id);
    }
  }
  const choices=Array.from(document.querySelectorAll('#iceHost iframe')).find(n=>!n.inert&&n.style.visibility!=='hidden');
  const answer=[...choices?.contentDocument.querySelectorAll('.composer-choice-option')||[]];
  const entry=d.querySelector('.theater-market-enter'),story=d.querySelector('[data-story-id="story_ccc0763441e3"]');
  const start=d.querySelector('#theater-start-btn');
  const panel=['in','story','start','close'].includes(label);
  if(panel){
    if(help.right>b.x||help.x<0||help.y<0||help.bottom>900)overflow.push('help');
    if(pane.inert||pane.style.visibility==='hidden')overflow.push('hidden panel');
  }else if(!pane.inert||state.slide!==0)overflow.push('premature panel');
  const hit={choose:answer[1],more:document.querySelector('#next'),in:entry,story,start,
    close:d.querySelector('[data-neko-window-control="close"]')}[label];
  if(!hit)throw Error('Missing target '+label);
  const h=box(hit),f=hit.ownerDocument.defaultView.frameElement,frame=f&&box(f);
  const scale=f?frame.width/f.offsetWidth:1;
  const pos=[(frame?.left||0)+(h.left+h.width/2)*scale,(frame?.top||0)+(h.top+h.height/2)*scale];
  if(!h.width||!h.height||pos[0]<0||pos[1]<0||pos[0]>1600||pos[1]>900)overflow.push('target');
  if(label!=='start'){
    const point=state.hit;
    if(!point||Math.hypot(point.x-pos[0],point.y-pos[1])>2)overflow.push('pointer');
    const top=document.elementFromPoint(...pos);
    if(f?top!==f||!hit.contains(f.contentDocument.elementFromPoint(h.x+h.width/2,h.y+h.height/2)):!hit.contains(top))overflow.push('covered');
  }
  return {
    label,action:txt('action'),detail:txt('detail'),caption:txt('caption'),helpHeight:Math.round(help.height),overflow,
    choices:answer.map(n=>n.innerText),next:txt('next'),skip:txt('skip'),
    visibleActions:Array.from(document.querySelectorAll('#help button')).filter(n=>n.getClientRects().length).map(n=>n.id),
    history:[...choices?.contentDocument.querySelectorAll('.compact-export-history-bubble')||[]].map(n=>n.innerText),
    branch:state.answer,finishedStory:state.finishedStory,
    tab:d.querySelector('[data-nk-nav="chat"]')?.textContent?.trim(),topic:entry?.closest('.nk-topic')?.querySelector('label')?.innerText,
    tooltip:entry?.title,story:story?.querySelector('strong')?.textContent,title:d.getElementById('theater-detail-title')?.textContent,
    start:start?.textContent,startHint:d.getElementById('theater-session-hint')?.textContent,
    startLocked:!!start?.closest('[inert]'),player:d.getElementById('theater-detail-player')?.textContent,
    cat:d.getElementById('theater-detail-catgirl')?.textContent,background:d.getElementById('theater-detail-background')?.textContent,
    selected:story?.getAttribute('aria-selected'),pos,hit:state.hit,step:state.name,want:state.want
  };
}
async function run(browser,lang){
  const page=await browser.newPage({viewport:{width:1600,height:900},locale:lang==='zh-CN'?'en':'zh-CN',deviceScaleFactor:1,offline:true,permissions:[],serviceWorkers:'block'});
  const issues=[],rows=[],prefix=lang+(early?'-early':'');
  const files=new Set([url('stage.html'),url('voices/'+lang+'.js'),url('forms/'+lang+'.js')]);
  const {ui,voice}=require('../locales/'+lang+'.json');
  const line=id=>voice[id].split('|').map(s=>s.trim()).join(/^(zh|ja)/.test(lang)?'':' ');
  const station=program(lang).stories.find(s=>s.story_id===lamp);
  page.on('pageerror',e=>issues.push(e.message));
  page.on('websocket',()=>issues.push('websocket'));
  page.on('popup',async w=>{issues.push('popup');await w.close()});
  await page.context().route('**/*',r=>{
    const key=r.request().url().split('?')[0].split('#')[0];
    if(r.request().method()==='GET'&&(files.has(key)||/^(blob:|about:|data:)/.test(key)))return r.continue();
    issues.push('unexpected '+r.request().resourceType());return r.abort();
  });
  page.setDefaultTimeout(60000);
  try{
    await page.goto(url('stage.html')+'?lang='+lang+'#film=15b');
    await page.evaluate(async()=>{await candy.ready;await document.fonts.ready;window.ct=2.35;candy.tick(ct)});
    await page.locator('#begin').click();
    const status=()=>page.evaluate(()=>candy.state());
    const trace=()=>page.evaluate(()=>candy.log.filter(row=>row[1]==='say').map(row=>row[2]));
    const storyIds=[1501,1502,1503,1504,1505,1508,1509,1510,1511];
    assert.equal(await page.evaluate(()=>Object.keys(YuiTakes[stageLanguage].bank).length),33);
    assert.equal(await page.locator('#iceHost iframe').count(),1,'Unexpected follow-up chat');
    async function checkIdle(name,want,expected){
      const before=await status();
      const idle=await page.evaluate(()=>candy.tick(ct+=30));
      assert.equal(idle.seq,before.seq,'Advanced without a click');
      assert.equal(idle.name,name);
      assert.equal(idle.want,want);
      assert.equal(idle.answer,'two');
      assert.ok(idle.finishedStory&&!idle.continued&&!idle.returning);
      assert.equal(idle.slide,0);
      assert.equal(idle.voice,0);
      assert.deepEqual(await trace(),expected);
      assert.equal(await page.locator('#caption').isVisible(),false);
      assert.equal(await page.locator('#iceHost iframe:not([inert])').count(),0);
      assert.equal(await page.locator('#carry:visible,#returnToChat:visible,#peekScript').count(),0);
    }
    async function next(want) {
      const state=await page.evaluate(()=>{
        let s=candy.state();
        const caption=document.querySelector('#caption');
        for(let i=0;i<180&&!s.hit&&!s.done;i++){
          const span=YuiTakes[stageLanguage].bank[s.id]?.duration??1;
          // Step through the entire rest at the film frame rate. The pose
          // can change before 1511, but no subtitle may appear in advance.
          const ending=s.id===1510||s.id===1511;
          const delay=ending?(s.voice?Math.max(1/30,span-s.age):1/30)
            :s.want?.35:s.age<.7?.72:Math.max(.5,span+.95-s.age);
          s=candy.tick(ct+=delay);
          if((s.id===1510||s.id===1511)&&!s.voice&&!caption.hidden)
            throw Error('Subtitle visible without a voice at '+s.id);
        }
        return s;
      });
      assert.equal(state.done?'end':state.want,want,JSON.stringify(state));
      if(!state.done)assert(state.hit);
      return state.hit;
    }
    const click=hit=>page.mouse.click(hit.x,hit.y);
    async function capture(key) {
      await page.waitForTimeout(225);
      const state=await page.evaluate(inspect,key);
      rows.push(state);
      if(!process.env.AUDIT_TEXT_ONLY)await page.screenshot({path:path.join(out,prefix+'-'+key+'.jpg'),type:'jpeg',quality:85});
      if(key==='choose'){
        assert.deepEqual(state.choices,[ui.a,ui.b]);
        assert.equal(state.history.length,1);
        assert(clean(state.history[0]).includes(clean(line(1505))));
      }
      if(key==='more'){
        assert.equal(state.step,'invitation');
        state.quietSeconds=await page.evaluate(()=>{
          const onset=id=>candy.log.find(row=>row[1]==='say'&&row[2]===id)[0];
          return onset(1511)-onset(1510)-YuiTakes[stageLanguage].bank[1510].duration;
        });
        assert.ok(Math.abs(state.quietSeconds-2.15)<=.10,'Media gap before 1511: '+state.quietSeconds);
        assert.equal(state.next,ui.guide);
        assert.equal(state.finishedStory,true);
        assert.deepEqual(state.choices,[]);
        assert.deepEqual(state.visibleActions,['next']);
      }
      if(key==='in')assert(ui.in.includes(state.topic));
      if(key==='story'){
        assert.equal(clean(state.story),clean(station.title));
        assert(clean(ui.story).includes(clean(station.title)));
      }
      if(key==='start'){
        assert(ui.start.includes(state.start)&&state.startHint.includes(state.start));
        assert.equal(state.selected,'true');
        assert.ok(state.startLocked);
        assert.equal(clean(state.title),clean(station.title));
        const intro=station.display_intro;
        for(const [field,k] of [['background','background'],['player','player_identity'],['cat','catgirl_identity']])
          assert.equal(clean(state[field]),clean(intro[k]));
      }
      assert.equal(state.action,ui[key]);
      assert.equal(state.detail,ui[key==='close'?'note':key+'Note']);
      return state;
    }
    const answer=await next('answer');
    assert.equal((await status()).id,1505);
    await capture('choose');await click(answer);
    assert.equal((await status()).id,1508);
    assert.equal((await status()).answer,'two');
    const invitation=await next('guide');
    await checkIdle('invitation','guide',storyIds);
    await capture('more');await click(invitation);
    assert.equal((await status()).id,1512);
    if(early){
      const state=await page.evaluate(()=>candy.tick(ct+=1.13));
      assert.equal(state.id,1512);assert(!state.want);
      const entry=page.frameLocator('#panelHost iframe').locator('.theater-market-enter');
      await entry.click({timeout:3500});
      assert.equal((await status()).id,1512);
      assert.equal((await status()).want,'');
    }else{
      const open=await next('enter');await capture('in');await click(open);
    }
    const hit=await next('story');await capture('story');await click(hit);
    await page.waitForFunction(()=>document.querySelector('#action').textContent===YuiTakes[stageLanguage].ui.start,null,{timeout:4000});
    await page.evaluate(()=>candy.tick(ct+=.38));
    const start=await capture('start');
    await page.mouse.click(...start.pos);
    assert.equal((await status()).name,start.step);
    const close=await next('close');await capture('close');await click(close);
    await next('end');
    await checkIdle('end','',[...storyIds,1512]);
    const actions=await page.locator('#finish button:visible').evaluateAll(nodes=>nodes.map(n=>n.id));
    assert.deepEqual(actions,['review','talk','follow']);
    assert.equal(await page.locator('#talk').innerText(),ui.pick);
    const beats=await page.evaluate(()=>candy.log.filter(row=>row[1]==='beat').map(row=>row[2]));
    assert.deepEqual(beats,['rain','stop-rain','thunder','home','teach']);
    assert.deepEqual(issues,[]);
    assert.deepEqual(rows.flatMap(r=>r.overflow.map(key=>r.label+'/'+key)),[]);
    console.log(prefix,rows.map(r=>r.label).join(' → '),'PASS');
  }catch(e){console.error(prefix,e.message.slice(0,450),issues);issues.push(e.message.slice(0,450));process.exitCode=1}
  finally{
    fs.writeFileSync(path.join(out,prefix+'.json'),JSON.stringify({lang,early,rows,issues},null,2));
    await page.close();
  }
}
(async()=>{
  const browser=await chromium.launch({channel:'chromium',headless:true,chromiumSandbox:true,args:['--enable-gpu','--disable-background-networking','--mute-audio']});
  try{for(let i=0;i<langs.length;i+=2)await Promise.all(langs.slice(i,i+2).map(lang=>run(browser,lang)))}
  finally{await browser.close()}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
