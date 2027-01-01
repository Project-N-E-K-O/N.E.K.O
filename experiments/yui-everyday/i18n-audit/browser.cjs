'use strict';
// Offline UI check. Mount the production tray dialog and sticker controls in Chromium.
// Only the static files under this checkout are served. No account or costume is loaded.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require('playwright');
const base=path.resolve(__dirname,'../../..'), read=rel=>fs.readFileSync(path.join(base,rel),'utf8');
const out=path.resolve(process.argv[2] || path.join(__dirname,'checks'));
const tray=read('static/tutorial/core/universal-manager.js');
const dialog=tray.slice(tray.indexOf('\n    showDay1SystrayIntroModal('),tray.indexOf('\n    static getAvatarHost()'));
const template=read('templates/card_maker.html');
const body=template.slice(template.indexOf('<header class="page-title-bar'),template.indexOf('</main>')+7);
const i18n=read('static/i18n-i18next.js');
const attrs=i18n.slice(i18n.indexOf("document.querySelectorAll('[data-i18n-placeholder]')"),i18n.indexOf('// 译文替换会通过'));
const locales=['en','ko','ja','ru','es','pt','zh-TW','zh-CN'];
const errors=[];
async function mount(page,type) {
  const styles=type==='tray'?['neko-ui','yui-guide']:['neko-ui','window_controls','neko-page','card_maker'];
  const head=styles.map(file=>'<link href="/static/css/'+file+'.css" rel="stylesheet">').join('');
  const part=type==='tray'?'<body class="nk" style="background:#eff4ff">':'<body class="nk nk-standalone-page card-maker-page">'+body;
  await page.route('**/*',route=>{
    const url=new URL(route.request().url());
    if(url.origin!=='http://screen.test')return route.abort();
    if(url.pathname==='/')return route.fulfill({contentType:'text/html; charset=utf-8',body:'<!doctype html><html data-theme="light" data-nk-palette="qingchuang"><head>'+head+'</head>'+part+'</body></html>'});
    const file=path.resolve(base,'.'+url.pathname);
    return file.startsWith(path.join(base,'static')+path.sep)&&fs.existsSync(file)&&fs.statSync(file).isFile()?route.fulfill({path:file}):route.abort();
  });
  await page.goto('http://screen.test/?mode=maker');
  page.on('pageerror',e=>errors.push(e.message));
  await page.addScriptTag({path:path.join(base,'static/avatar/avatar-ui-icons.js')});
  await page.evaluate(({dialog,attrs})=>{
    window.changeWords=(lang,dict)=>{
      document.documentElement.lang=lang;
      window.t=key=>key.split('.').reduce((n,k)=>n?.[k],dict) || key;
      window.i18next={t:window.t};
      document.querySelectorAll('[data-i18n]').forEach(n=>{
        const val=window.t(n.dataset.i18n);
        if(!n.childElementCount&&typeof val==='string'&&val!==n.dataset.i18n)n.textContent=val;
      });
      new Function(attrs)();
    };
    window.show=platform=>{
      window.homeTutorialPlatformCapabilities={detectPlatform:()=>platform};
      const manager=new Function('return ({'+dialog+'});')();
      manager.t=window.t;
      manager.safeEscapeHtml=value=>{const n=document.createElement('span');n.textContent=value;return n.innerHTML.replaceAll('"','&quot;')};
      manager.shouldShowDay1SystrayIntro=()=>true;
      manager.closeDay1SystrayIntroModal=()=>document.getElementById('neko-day1-systray-intro-modal')?.remove();
      manager.showDay1SystrayIntroModal({reason:'complete'},{day:1});
    };
  },{dialog,attrs});
}
async function run(){
 fs.mkdirSync(out,{recursive:true});
 const browser=await chromium.launch({headless:true});
 try{
  const page=await browser.newPage();
  await mount(page,'tray');
  const result=[];
  for(const lang of locales){
   const dict=JSON.parse(read('static/locales/'+lang+'.json'));
   await page.evaluate(args=>window.changeWords(...args),[lang,dict]);
   for(const platform of ['macos','windows']){
    const mac=platform==='macos';
    await page.evaluate(p=>window.show(p),platform);
    for(const width of [1230,625,390]){
     await page.setViewportSize({width,height:width===625?490:800});
     const sample=await page.locator('.neko-day1-systray-sample img').evaluate(async img=>{
       await img.decode();
       await document.fonts.ready;
       const rect=img.getBoundingClientRect(),box=img.parentElement,cs=getComputedStyle(img);
       const scale=Math.max(rect.width/img.naturalWidth,rect.height/img.naturalHeight);
       const x=(box.getBoundingClientRect().left+box.clientLeft-rect.left)/scale;
       return {width:box.clientWidth,h:box.clientHeight/scale,x,x2:x+box.clientWidth/scale,alt:img.alt,fit:cs.objectFit,overflow:document.documentElement.scrollWidth>innerWidth,ring:getComputedStyle(box,'::after').content};
     });
     assert.equal(sample.alt, (mac?dict.tutorial.systray.macos:dict.tutorial.systray).location.alt);
     assert.equal(sample.fit,'cover');
     assert(!sample.overflow && sample.width>120,JSON.stringify(sample));
     assert(mac ? sample.h<29 && sample.x<75 && sample.x2<258 && sample.x2>=101 && sample.ring!=='none' : sample.h<116 && sample.h>=105,JSON.stringify(sample));
     result.push({lang,platform,width,...sample});
     if((width===1230 && ['en','ko'].includes(lang)) || (width===390 && lang==='ru')){
       await page.locator('.neko-day1-systray-card').screenshot({path:path.join(out,[lang,platform,width].join('-')+'.png')});
     }
    }
    await page.locator('.neko-day1-systray-primary').click();
    assert.equal(await page.locator('.neko-day1-systray-card').count(),0);
   }
  }
  await page.close();
  const app=await browser.newPage({viewport:{width:1280,height:820}});
  await mount(app,'stickers');
  // Allow UI construction before the language bundle arrives.
  await app.addScriptTag({path:path.join(base,'static/js/card_maker.js')});
  await app.locator('#sticker-grid .sticker-item[role=button]').first().waitFor();
  const sugar=app.locator('#sticker-grid .sticker-variant-item').first();
  const switches=app.locator('.sticker-variant-toggle-btn');
  for(const lang of locales){
   const words=JSON.parse(read('static/locales/'+lang+'.json'));
   await app.evaluate(args=>window.changeWords(...args),[lang,words]);
   const variants=await app.evaluate(()=>{
     const list=new Set();
     for(const n of document.querySelectorAll('#sticker-grid .sticker-item[role=button]')){
       const capture=()=>{
         const a=n.querySelector('img');
         if(n.getAttribute('aria-label')!==a.alt || !a.alt || a.alt!==window.t(a.dataset.i18nAlt))throw Error(n.outerHTML);
         list.add(a.alt);
       };
       capture();
       const btn=n.querySelector('.sticker-variant-toggle-btn');
       if(btn){btn.click();capture();btn.click();capture();}
     }
     return Array.from(list);
   });
   const names=words.cardExport.stickerNames;
   assert.equal(variants.length,25);
   assert.deepEqual(variants.sort(),Object.values(names).sort());
   assert.equal(await switches.count(),3);
   assert.equal(await sugar.getAttribute('aria-label'),names['lollipop-primary-icon']);
   await sugar.press('Enter');
   const onStage=app.locator('.sticker-placed').last();
   const swap=app.locator('#sticker-switch-variant-btn');
   await swap.click({timeout:2000});
   assert.equal(await onStage.getAttribute('alt'),names['lollipop-tertiary-icon']);
   assert.equal(await app.locator('.layer-item-thumb').first().getAttribute('alt'),names['lollipop-tertiary-icon']);
   if(lang==='ko'||lang==='en'){
    await sugar.scrollIntoViewIfNeeded();
    await app.screenshot({path:path.join(out,'sticker-'+lang+'.png')});
    fs.writeFileSync(path.join(out,'sticker-'+lang+'.txt'),await app.locator('#sticker-grid').ariaSnapshot());
   }
  }
  assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(out,'bounds.json'),JSON.stringify(result,null,2));
  console.log(result.length,'dialog checks and',locales.length*25,'sticker checks passed in Chromium');
 }finally{await browser.close()}
}
run().catch(e=>{console.error(e);console.error(errors);process.exitCode=1});
