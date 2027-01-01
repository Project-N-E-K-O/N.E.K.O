'use strict';
// Exercise the actual packaged links. In the staging lab only, route parent-page
// requests to their original release files until days/ is copied next to them.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {pathToFileURL,fileURLToPath}=require('node:url');
const {chromium}=require('playwright');
const {out,languages}=require('../build-core.cjs');
const {home,release}=require('../../yui-everyday/paths.cjs');
const dir=path.join(home,'qa-landing'),root=path.dirname(out);
const url=pathToFileURL(path.join(out,'index.html')).href;
const mirror=!fs.existsSync(path.join(root,'stage.html'));
const result={mirror,checks:[],network:0,errors:[]};
function verifyPackage(){
  const loaded=new Set();
  function source(file){
    if(loaded.has(file))return;
    loaded.add(file);
    const text=fs.readFileSync(file,'utf8');
    assert(!/(?:demo|play|closer|encore|bounce|day-[1-7])\.html|neko-yui-close|tutlab1227|D:\/Documents\/Codex/i.test(text),'Stale trial path in '+path.basename(file));
    if(file.endsWith('.html'))for(const [,asset] of text.matchAll(/<script src="([^"]+)"/gi)){
      assert(/^assets\/[0-9a-f]+\.js$/.test(asset),'Unexpected script link');
      source(path.join(out,asset));
    }
  }
  for(const lang of languages)for(const week of [1,2])source(path.join(out,lang+'-week'+week+'.html'));
  source(path.join(out,'index.html'));
  for(const name of ['index.html','stage.html','first-minute.html']){
    const html=fs.readFileSync(path.join(mirror?release:root,name),'utf8');
    assert(!/(?:demo|play|closer|encore|bounce)\.html/.test(html),'Old parent route in '+name);
  }
  result.filesChecked=loaded.size;
}
async function test(){
 verifyPackage();
 const b=await chromium.launch({headless:true,args:['--enable-gpu','--use-angle=d3d11','--ignore-gpu-blocklist','--disable-background-networking','--enable-unsafe-swiftshader']});
 try{
  const p=await b.newPage({offline:true,serviceWorkers:'block',viewport:{width:1280,height:840}});
  p.setDefaultTimeout(12000);
  p.on('pageerror',e=>result.errors.push(e.message.slice(0,200)));
  await p.route(/^https?:/,r=>{result.network++;return r.abort()});
  if(mirror)await p.route(/^file:/,r=>{
    const rel=path.relative(root,fileURLToPath(r.request().url())).replaceAll('\\','/');
    if(/^(?:stage\.html|first-minute\.html|index\.html|(?:forms|voices|clips)\/[A-Za-z0-9_.-]+)$/.test(rel))
      return r.fulfill({path:path.resolve(release,rel)});
    return r.continue();
  });
  for(const [lang,n] of [['zh-CN',1],['en',8],['ko',10],['es',14],['zh-TW',15]]){
    await p.goto(url+'?lang='+lang+'&day=2');
    await p.locator('[data-day="'+n+'"]').click();
    assert.equal(await p.locator('#open').getAttribute('href'),n===15?'../stage.html?lang='+lang+'&from=b#15':lang+(n>7?'-week2.html#':'-week1.html#day=')+n);
    await p.locator('#open').click();await p.waitForLoadState();
    await p.waitForFunction(()=>window.week?.ready||window.candy?.ready);
    await p.evaluate(async()=>{await (window.week||window.candy).ready});
    assert(await p.locator('#begin').isEnabled());
    assert.equal(await p.locator('html').getAttribute('lang'),lang);
    result.checks.push([lang,n,new URL(p.url()).hash]);
    if(n<15){
      await p.locator('#choose').click();
      await p.locator('#ticket').waitFor();
      assert.equal(await p.locator('.entry[aria-pressed=true]').getAttribute('data-day'),String(n));
      assert.equal(await p.locator('#language').inputValue(),lang);
      result.checks.push([lang,'catalog',n]);
    }
  }
  await p.setViewportSize({width:360,height:755});
  await p.goto(url+'?lang=en&day=1');
  await p.selectOption('#language','ru');
  await p.locator('[data-day="15"]').click();
  assert(await p.locator('#open').evaluate(b=>b.getBoundingClientRect().bottom<=innerHeight+1));
  await p.reload();
  assert.equal(await p.locator('#language').inputValue(),'ru');
  assert.equal(await p.locator('.entry[aria-pressed=true]').getAttribute('data-day'),'15');
  result.checks.push(['ru','mobile','reload']);
  for(const [id,target] of [['meet','stage.html'],['guide','first-minute.html'],['voices','index.html']]){
    await p.goto(url+'?lang=en&day=3');
    await p.locator('#'+id).click();await p.waitForLoadState();
    const next=new URL(p.url());
    assert.equal(path.basename(next.pathname),target);
    assert.equal(next.searchParams.get('lang'),'en');
    if(id==='meet'){
      assert.equal(next.hash,'#first');
      await p.waitForFunction(()=>window.candy?.ready);
      await p.evaluate(async()=>{await window.candy.ready});
      assert(await p.locator('#begin').isEnabled());
    }
    result.checks.push([id,target]);
  }
  // The last visit opened the parent screening room. Follow the actual directory entry.
  await p.locator('#days').click();
  await p.locator('#ticket').waitFor();
  assert.equal(await p.locator('#language').inputValue(),'en');
  assert.equal(await p.locator('.entry[aria-pressed=true]').getAttribute('data-day'),'1');
  result.checks.push(['voices','days/index.html']);
  assert.equal(result.network,0);assert.deepEqual(result.errors,[]);
 }finally{
  fs.mkdirSync(dir,{recursive:true});
  fs.writeFileSync(path.join(dir,'routes.json'),JSON.stringify(result,null,2));
  console.log(result);
  await b.close();
 }
}
test().catch(e=>{console.error(e.message.slice(0,220));process.exitCode=1});
