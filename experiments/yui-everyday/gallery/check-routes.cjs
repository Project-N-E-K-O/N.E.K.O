'use strict';
// The routing and translation suite uses no recorded film, actor assets,
// external scripts, posters or audio banks. The day chooser is the actual
// offline directory built in the current project.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
const {chromium}=require('playwright');
const {home,release}=require('../paths.cjs');
const {themes}=require('./program.cjs');

const langs=['zh-CN','zh-TW','en','ja','ko','ru','pt','es'];
const scenes=['a','b','meet','daily','live'];
const sourceOnly=process.argv.includes('--source');
const base=path.join(process.env.YUI_WEEK_QA||path.join(home,'qa-w2'),'empty');
const root=file=>path.join(base,file);
fs.mkdirSync(root('days'),{recursive:true});
if(sourceOnly)fs.writeFileSync(root('index.html'),require('./build.cjs').render({}));
else{
  const days=path.join(release,'days/index.html');
  fs.copyFileSync(fs.existsSync(days)?days:path.join(home,'days/index.html'),root('days/index.html'));
  fs.copyFileSync(path.join(release,'index.html'),root('index.html'));
}
const page=pathToFileURL(root('index.html')).href;
const clean=t=>t.replace(/[\s|]/gu,'').normalize();
function inspect(){
 const q=s=>document.querySelector(s),list=s=>[...document.querySelectorAll(s)];
 const overflow=list('.ticket a,button,header,h1,#local,#original,.caption,.chapters,select,.studio').filter(el=>el.clientWidth&&el.scrollWidth-el.clientWidth>2).map(el=>el.id||el.className);
 return {
  title:document.title,lang:document.documentElement.lang,head:q('h1').textContent,active:q('[data-route][aria-pressed="true"]').dataset.route,
  count:list('[data-route][aria-pressed="true"]').length,lines:list('[data-line]').map(row=>+row.dataset.line),
  line:+q('[data-line][aria-current]').dataset.line,actual:q('#local').textContent,detail:q('#detail').textContent,
  hidden:q('#original').hidden&&q('#original').textContent==='',
  state:[q('#missing').hidden,q('#bigPlay').hidden,q('#rewind').disabled,q('#movie').controls],
  missing:q('#missing span').textContent,error:q('#voiceError').textContent,poster:q('#movie').getAttribute('poster'),src:q('#movie').getAttribute('src'),
  links:Object.fromEntries(list('a[id]').map(a=>[a.id,a.getAttribute('href')])),
  elements:list('body [aria-label],body [title]').map(el=>[el.getAttribute('aria-label'),el.getAttribute('title')]).flat().filter(Boolean).join(' '),
  text:document.body.innerText,overflow,horizontal:document.documentElement.scrollWidth-innerWidth
 };
}
async function run(){
 const b=await chromium.launch({channel:'chromium',headless:true});
 try{
  const p=await b.newPage({offline:true,viewport:{width:1366,height:840}});
  const problems=[];
  p.on('pageerror',e=>problems.push(e.message));p.on('request',r=>{if(/^https?:/.test(r.url()))problems.push('network')});
  p.setDefaultTimeout(3800);
  let count=0,notes=0;
  for(const lang of langs){
   const {ui,voice}=require('../locales/'+lang+'.json'),{labels,notes:hints}=require('./i18n/'+lang+'.json');
   for(const scene of scenes){
    await p.goto(page+'?lang='+lang+'&scene='+scene);
    await p.waitForFunction(()=>!document.getElementById('missing').hidden&&!document.getElementById('voiceError').hidden);
    const s=await p.evaluate(inspect);
    const name=scene==='meet'?ui.seat:['daily','live'].includes(scene)?ui.dailyTitle:ui.title;
    assert.equal(s.head,name);assert(s.title.includes(name));assert.equal(s.lang,lang);assert.equal(s.active,scene);assert.equal(s.count,1);
    assert.deepEqual(s.lines,scene==='meet'?themes.meet:themes.story[scene]||themes.daily);
    if(scene==='a'||scene==='b'){
      assert.equal(s.lines.length,10);
      assert.deepEqual(s.lines.slice(-3),[1510,1511,1512]);
    }
    assert.equal(s.line,s.lines[0]);
    assert.equal(s.detail,hints[s.line]);assert.equal(clean(s.actual),clean(voice[s.line]));
    assert(s.hidden);assert.deepEqual(s.state,[false,true,true,false]);assert.equal(s.missing,labels.missing);assert.equal(s.error,labels.missingBank);
    assert.equal(s.poster,['a','b'].includes(scene)?'found.png':null);
    require('./check-copy.cjs')([s.text,s.elements,s.title],lang+' '+scene);
    assert.deepEqual(await p.locator('[data-route]').evaluateAll(rows=>rows.map(r=>r.dataset.route)),scenes);
    assert.deepEqual(await p.locator('[data-chapter]').evaluateAll(rows=>rows.map(r=>r.dataset.chapter)),['meet','story','ten','daily','extra']);
    assert.equal(await p.locator('#try').textContent(),labels.dayPlay);
    assert.equal(s.src,'clips/'+lang+'-'+scene+'.mp4');
    assert.equal(s.links.days,'days/index.html?lang='+lang+'&day=1');
    for(const [id,hash] of Object.entries({first:'first',try:'15',daily:'daily'}))assert.equal(s.links[id],'stage.html?lang='+lang+'&from='+scene+'#'+hash);
    assert.equal(s.links.guide,'first-minute.html?lang='+lang);assert.equal(s.links.audition,'listening.html?lang='+lang);assert.equal(s.links.firstFilm,'clips/'+lang+'-first.mp4');
    if(['en','ru','es','pt','ko'].includes(lang))assert(!/[\u4e00-\u9fff]/.test(s.text+s.elements+s.title),lang+' leaked Chinese');
    for(const width of [320,390,730,963,1280,1440]){
      await p.setViewportSize({width,height:860});const layout=await p.evaluate(inspect);
      if(layout.horizontal||layout.overflow.length)problems.push(lang+' '+scene+' '+width+' '+layout.overflow.join(','));
      count++;
      if(process.env.YUI_GALLERY_SHOTS==='1'&&['zh-CN','en','ru'].includes(lang)&&[390,1440].includes(width)&&scene==='a'){
        await p.screenshot({path:root(lang+'-'+scene+'-'+width+'.jpg'),type:'jpeg',quality:85,fullPage:true,animations:'disabled'});
      }
    }
    await p.click('#retry');await p.waitForFunction(()=>!document.getElementById('missing').hidden);
    if(scene==='b'){
      await p.click('[data-chapter=extra]');
      assert.equal(await p.locator('[data-line][aria-current]').getAttribute('data-line'),'1602');
      await p.click('#hear');await p.waitForFunction(()=>!document.getElementById('voiceError').hidden);
      assert.equal(await p.locator('#voiceError').textContent(),labels.voiceError);
      const other=lang==='zh-CN'?'ru':'zh-CN';
      await p.selectOption('#dub',other);
      assert.equal(await p.locator('[data-line][aria-current]').getAttribute('data-line'),'1602');
      assert.equal(await p.locator('[data-route][aria-pressed=true]').getAttribute('data-route'),'b');
      await p.selectOption('#dub',lang);
    }
   }
   const rendered=await p.evaluate(()=>{
     const seen={};
     for(const selector of ['[data-route=a]','[data-route=b]','[data-route=meet]','[data-route=daily]','[data-chapter=extra]']){
       document.querySelector(selector).click();
       for(const button of document.querySelectorAll('[data-line]')){
         document.querySelector('[data-line="'+button.dataset.line+'"]').click();
         seen[button.dataset.line]=[document.querySelector('#local').textContent,document.querySelector('#detail').textContent];
       }
     }
     return seen;
   });
   assert.equal(Object.keys(rendered).length,33);
   assert.deepEqual(Object.keys(rendered),Object.keys(voice));
   for(const [id,[text,note]] of Object.entries(rendered)){
     assert.equal(clean(text),clean(voice[id]));
     assert.equal(note,hints[id]);notes++;
   }
   if(sourceOnly)continue;
   await p.click('#days');
   await p.waitForURL('**/days/index.html?lang='+lang+'&day=1');
   assert.equal(await p.locator('html').getAttribute('lang'),lang);
   assert.equal(await p.locator('#open').getAttribute('href'),lang+'-week1.html#day=1');
   await p.click('[data-day="14"]');assert.equal(await p.locator('#open').getAttribute('href'),lang+'-week2.html#14');
   await p.click('[data-day="15"]');assert.equal(await p.locator('#open').getAttribute('href'),'../stage.html?lang='+lang+'&from=b#15');
   await p.click('#voices');await p.waitForURL(url=>url.pathname.endsWith('/empty/index.html')&&url.searchParams.get('lang')===lang);
   assert.equal(await p.locator('html').getAttribute('lang'),lang);
   console.log(lang,'navigation OK');
  }
  // Stale bookmarks and history must return to the paused opening scene.
  for(const old of ['chat-a','chat-b','script']){
    await p.goto(page+'?lang=ja&scene='+old+'#page');
    for(const historyEntry of [false,true]){
      if(historyEntry){
        await p.evaluate(scene=>history.replaceState({gallery:true,lang:'ja',scene,route:'b',chapter:'script',line:3},''),old);
        await p.reload();
      }
      const state=await p.evaluate(inspect);
      assert.equal(state.active,'a');assert.equal(state.line,1501);
      assert.equal(state.src,'clips/ja-a.mp4');assert.equal(state.links.try,'stage.html?lang=ja&from=a#15');
      assert(await p.evaluate(()=>movie.paused&&take.paused));
    }
  }
  await p.goto(page+'?lang=constructor&scene=invalid');
  assert.equal(await p.locator('html').getAttribute('lang'),'zh-CN');
  assert.equal(await p.locator('[data-route][aria-pressed=true]').getAttribute('data-route'),'a');
  assert.deepEqual(problems,[]);
  console.log({count,notes,returnTrips:sourceOnly?0:langs.length,filmsRead:0});
 }finally{await b.close()}
}
run().catch(e=>{console.error(e);process.exitCode=1});
