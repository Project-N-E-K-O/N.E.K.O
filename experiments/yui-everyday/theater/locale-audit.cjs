'use strict';
// Render live, independent copies of the offline rehearsal. No cached screenshots,
// user data, market requests, installed stories or system settings are read.
const {chromium}=require('playwright');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const out=file=>path.join(__dirname,file);
const {languages:locales,program,lamp}=require('./program.cjs');
const files=Object.fromEntries(locales.map(k=>[k,require('../../../static/locales/'+k+'.json')]));
const words=Object.fromEntries(locales.map(k=>[k, Object.fromEntries(['theater','settings','avatarMenu','common','buttons','microphone','speaker'].map(n=>[n,files[k][n]]))]));
function examine({locale,messages,screen,program,expectedId}) {
  const part=window.parts[locale], frame=part.frame,d=frame.contentDocument,v=frame.contentWindow;
  const root=screen==='settings'?d.querySelector('.nk-set-scrim'):d.body;
  const find=k=>k.split('.').reduce((obj,n)=>obj?.[n],messages);
  const clean=str=>str.replace(/\s+/g,' ').trim();
  const dictionary=new Set();
  function gather(tree){
    for(const a of Object.values(tree||{})) {
      if(typeof a==='string')dictionary.add(clean(a));
      else if(a&&typeof a==='object')gather(a);
    }
  }
  gather(messages);
  gather(program);
  const controlStrings=[],scriptText=[],signals=[],residue=[],icons=[],truncated=[],attributes=[],translations=[];
  const scriptNodes=['#theater-detail-title','#theater-detail-background','#theater-detail-player','#theater-detail-catgirl','.theater-story-card strong'];
  const issues=[];
  const identify=el=>el.id?'#'+el.id:el.tagName.toLowerCase()+'.'+(el.getAttribute('class')||'').split(' ')[0];
  function visible(el){
    const style=v.getComputedStyle(el);
    return !!el.getClientRects().length&&style.display!=='none'&&style.visibility!=='hidden'&&style.opacity!=='0';
  }
  for(const el of root.querySelectorAll('*')){
    if(el.matches('script,style,noscript,template'))continue;
    const id=identify(el),shown=visible(el);
    const inspect=(text,type)=>{
      if(!text||!clean(text))return;
      text=clean(text);
      const item={id,type,text,shown};
      if(type!=='text')attributes.push(item);
      if(type==='text'&&scriptNodes.some(sel=>el.matches(sel))){
        const fontSize=parseFloat(v.getComputedStyle(el).fontSize);
        scriptText.push({...item,fontSize});
      } else controlStrings.push(item);
      if(/NEKO_Numeric_drama|zh-CN|story_[a-z0-9]|workshop-|rev\.|draft_|\{\{name\}\}/i.test(text))issues.push({...item,reason:'raw metadata'});
      if(/(?:theater|buttons|common|avatarMenu|settings|microphone|speaker)\.[A-Za-z0-9_]+|{{|}}|�|□|\uFFFC/.test(text))issues.push({...item,reason:'key or glyph'});
      if(/\p{Script=Han}/u.test(text)){
        if(!locale.startsWith('zh')&&!(locale==='ja'&&dictionary.has(text)))residue.push(item);
      }
      if(/[\p{Extended_Pictographic}\u2190-\u21ff\u2300-\u23ff✓✕]/u.test(text))signals.push(item);
    };
    for(const n of el.childNodes)if(n.nodeType===3)inspect(n.nodeValue,'text');
    for(const a of el.attributes){
      if(/^(placeholder|title|aria-label|aria-description|aria-placeholder|aria-valuetext|data-tooltip|data-tip|data-tt|data-title|alt|data-text)$/.test(a.name))
        inspect(a.value,a.name);
    }
    for(const [name,attr] of [['data-i18n',''],['data-i18n-title','title'],['data-i18n-aria','aria-label'],['data-i18n-placeholder','placeholder']]){
      if(!el.hasAttribute(name))continue;
      const key=el.getAttribute(name),expected=find(key),actual=clean(attr?el.getAttribute(attr)||'':el.textContent);
      translations.push({key,actual,id,attr,shown});
      if(typeof expected!=='string'||(!expected.includes('{{')&&actual!==clean(expected)))
        issues.push({id,key,expected,actual,reason:'locale comparison'});
    }
    if(el.matches('svg')){
      const r=el.getBoundingClientRect(),name=el.dataset.nkIcon||el.classList[0];
      const shapes=el.querySelectorAll('path,polyline,line,ellipse,rect,polygon,circle,use').length;
      icons.push({name,shown,shapes,w:Math.round(r.width),h:Math.round(r.height)});
      if(!shapes||shown&&(!r.width||!r.height))issues.push({name,id,reason:'missing icon'});
    }
    if(shown&&el.clientWidth>0&&el.scrollWidth>el.clientWidth+2&&el.childElementCount===0&&el.textContent.trim()){
      // Primary buttons have a decorative star outside the border. Test
      // the actual line boxes of the text, not the width of that decoration.
      const range=d.createRange();range.selectNodeContents(el);
      const box=el.getBoundingClientRect();
      const overflow=Math.max(0,...[...range.getClientRects()].map(r=>Math.max(box.left-r.left,r.right-box.right)));
      if(overflow>1)truncated.push({id,text:clean(el.textContent).slice(0,95),overflow,style:v.getComputedStyle(el).textOverflow});
    }
  }
  if(screen==='settings'){
    const {enter,chip}=part.targets();
    const fields=[
      [d.querySelector('input[type=search]').placeholder,'avatarMenu.settings.search.placeholder'],
      [enter.title,'theater.marketEnter'],[chip.title,'settings.toggles.proactiveTheaterInviteChatTooltip'],
      [chip.querySelector('label')?.textContent,'settings.toggles.proactiveTheaterInviteChat']
    ];
    for(const [actual,key] of fields)if(actual!==find(key))issues.push({key,actual,expected:find(key),reason:'explicit comparison'});
  } else {
    const {title,player,cat,intro,close}=part.targets();
    const active=program.stories.find(row=>row.story_id===expectedId);
    if(!active||part.state().storyId!==expectedId||title.textContent!==active.title||
       player.textContent!==active.display_intro.player_identity||cat.textContent!==active.display_intro.catgirl_identity||
       !cat.textContent.includes(program.character)||intro.textContent!==active.display_intro.background||
       d.querySelector('#theater-detail-meta').textContent!==active.details)issues.push({reason:'intro mismatch'});
    const cards=[...d.querySelectorAll('.theater-story-card')];
    if(cards.length!==3||cards.some((el,i)=>el.dataset.storyId!==program.stories[i].story_id||
       el.querySelector('strong').textContent!==program.stories[i].title||
       el.querySelector('span').textContent!==program.stories[i].listing))issues.push({reason:'story list'});
    if(!locale.startsWith('zh')&&scriptText.some(t=>/林悠怡|《雁回镖局|《霓虹下|月台尽头的猫灯|夜班管理员|失物招领室/.test(t.text)))issues.push({reason:'untranslated name or original text'});
    const bounds=d.querySelector('.theater-story-detail').getBoundingClientRect();
    for(const el of [title,intro,player,cat]){
      const rect=el.getBoundingClientRect();
      if(rect.top<bounds.top||rect.bottom>bounds.bottom||!visible(el))
        issues.push({reason:'scroll required',field:el.id,extra:Math.ceil(rect.bottom-bounds.bottom)});
      const script=locale.startsWith('zh')?/\p{Script=Han}/u:
        locale==='ja'?/[\p{Script=Hiragana}\p{Script=Katakana}]/u:
        locale==='ko'?/\p{Script=Hangul}/u:locale==='ru'?/\p{Script=Cyrillic}/u:/\p{Script=Latin}/u;
      if(!script.test(el.textContent))issues.push({reason:'unexpected writing system',field:el.id});
    }
    if(close.title!==find('common.close'))issues.push({reason:'window control title'});
    if(part.state().selected!==(screen==='theater'))issues.push({reason:'wrong lesson signal'});
  }
  const hit=Object.fromEntries(['enter','story','close'].filter(k=>part.targets()[k]).map(k=>{
    const n=part.targets()[k],r=n.getBoundingClientRect(),target=d.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
    return [k,n.contains(target)];
  }));
  for(const [key,ok] of Object.entries(hit))if(!ok)issues.push({key,reason:'occluded'});
  const hints=screen!=='settings'?{start:part.targets().start.textContent,hint:d.querySelector('#theater-session-hint').textContent,
    matches:d.querySelector('#theater-session-hint').textContent.includes(part.targets().start.textContent)}:null;
  return {locale,screen,issues,residue,hit,signals,icons,hints,attributeCount:attributes.length,translatedCount:translations.length,
    controls:controlStrings.length,scriptText,truncated,attributes,translations};
}
const pageMarkup='<!doctype html><html><head><meta charset="utf-8"><style>'+
  'html,body{padding:0;margin:0;background:#e8eff7;color:#22405f}body{display:grid;grid-template-columns:repeat(2,max-content);gap:18px 20px;padding:20px}'+
  'section{display:grid;gap:7px;grid-template-rows:30px auto}header{display:flex;align-items:center;gap:16px;font:600 20px/1 system-ui}header small{font:500 17px/1 system-ui;color:#456789}'+
  '.tile{position:relative;width:980px;height:713px}.slot{position:absolute;inset:0;width:980px;height:713px;transform-origin:0 0}'+
  'body.small{grid-template-columns:repeat(4,max-content)}body.small .tile{width:588px;height:428px}body.small .slot{transform:scale(.6)}'+
  '</style></head><body>'+locales.map(l=>'<section><header>'+l+'<small>'+files[l].theater.title+'</small></header><div class="tile"><div class="slot" id="'+l+'"></div></div></section>').join('')+
  require('./part.cjs')()+'</body></html>';
(async()=>{
  const browser=await chromium.launch({headless:true});
  const report={settings:[],courier:[],neon:[],theater:[],errors:[],external:[]};
  const ids={courier:'story_a400cd1c2783',neon:'story_neon_rebuild_ea2e45dab7',theater:lamp};
  try{
    const page=await browser.newPage({viewport:{width:2020,height:3094},offline:true,permissions:[],serviceWorkers:'block'});
    page.setDefaultTimeout(10000);
    page.on('pageerror',e=>report.errors.push(e.stack));
    page.on('request',r=>report.external.push(r.url().slice(0,120)));
    page.on('console',e=>{if(['warning','error'].includes(e.type()))report.errors.push(e.text().slice(0,120))});
    await page.route('**/*',r=>r.abort());
    await page.setContent(pageMarkup);
    await page.evaluate(async locales=>{
      window.steps={};window.parts={};
      await Promise.all(locales.map(async locale=>{
        steps[locale]=[];
        parts[locale]=await WeekParts.next15(document.getElementById(locale),(k,v)=>steps[locale].push([k,v]),{locale,top:0,left:0});
      }));
    },locales);
    for(const stage of ['settings','courier','neon','theater']){
      if(stage!=='settings'){
        // Other story cards are inert to real input in the lesson. For this
        // inspection invoke the original card handler without enabling it.
        await page.evaluate(({stage,id})=>Object.values(parts).forEach(p=>{
          if(stage==='courier')p.do('enter');
          else if(stage==='theater')p.do('story');
          else p.frame.contentDocument.querySelector('[data-story-id="'+id+'"]').click();
        }),{stage,id:ids[stage]});
        await page.waitForFunction(id=>Object.values(parts).every(p=>{
          const d=p.frame.contentDocument,shown=d.querySelector('[data-story-id="'+id+'"] strong');
          return p.state().storyId===id&&shown.textContent===p.targets().title.textContent&&
            !d.getElementById('theater-detail-content').inert&&!p.targets().start.disabled;
        }),ids[stage]);
      }
      await page.evaluate(async()=>{
        const docs=Object.values(parts).map(p=>p.frame.contentDocument);
        await Promise.all(docs.map(d=>d.fonts.ready));
        for(const doc of docs)for(const a of doc.getAnimations()){
          if(Number.isFinite(a.effect.getComputedTiming().endTime))a.finish();
          else a.pause();
        }
      });
      await page.waitForTimeout(180);
      for(const locale of locales){
        const item=await page.evaluate(examine,{locale,messages:words[locale],screen:stage,program:program(locale),expectedId:ids[stage]});
        report[stage].push(item);
        console.log(stage,locale,JSON.stringify({issues:item.issues,leak:item.residue,icon:item.icons.length,attributes:item.attributeCount,translated:item.translatedCount,clipped:item.truncated.map(t=>t.id)}).slice(0,600));
      }
      await page.screenshot({path:out('matrix-'+stage+'.png')});
      await page.evaluate(()=>document.body.classList.add('small'));
      await page.setViewportSize({width:2452,height:988});
      await page.waitForTimeout(180);
      await page.screenshot({path:out('matrix-'+stage+'-60.png')});
      await page.evaluate(()=>document.body.classList.remove('small'));
      await page.setViewportSize({width:2020,height:3094});
    }
    report.steps=await page.evaluate(()=>steps);
    fs.writeFileSync(out('locale-report.json'),JSON.stringify(report,null,2));
    assert.deepEqual(report.errors,[]);assert.deepEqual(report.external,[]);
    for(const row of [...report.settings,...report.courier,...report.neon,...report.theater]){
      assert.deepEqual(row.issues,[],row.locale);assert.deepEqual(row.residue,[],row.locale);
      if(row.hints)assert(row.hints.matches,row.locale);
      assert.deepEqual(row.truncated,[],row.locale);
    }
    for(const [locale,steps] of Object.entries(report.steps))assert.deepEqual(steps,[['enter',true],['story',true]],locale);
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
