'use strict';
// node compose.cjs [locale ...]   Exercise the production composer in a clean
// offline browser context. No screenshots, real messages or test servers.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const bundle=require('./part.cjs');
const all=['zh-CN','zh-TW','en','ja','ko','ru','es','pt'];
const codes=['星星敲门','星星敲門','Starlight','星の合図','별빛 신호','Огонёк','Luciérnaga','Vagalume'];
const view={width:1600,height:900};
const actions=['enter','mouse','keyboard','tap'];

async function run(browser,lang) {
  const page=await browser.newPage({offline:true,hasTouch:true,viewport:view,serviceWorkers:'block',locale:lang==='zh-CN'?'en':'zh-CN'});
  const errors=[];
  page.on('request',req=>{if(!req.url().startsWith('data:'))errors.push('outgoing request: '+req.url().split('?')[0].slice(0,80));});
  page.on('pageerror',e=>errors.push(e.message));
  page.on('console',m=>{if(m.type()==='error')errors.push(m.text().slice(0,128));});
  const {name,ui,voice}=require('../locales/'+lang+'.json');
  const dict=require('../../../static/locales/'+lang+'.json');
  const words=dict.chat;
  const lead=voice[1].split('|').join(/^(zh|ja)/.test(lang)?'':' ');
  const reply=voice[4].split('|').join(' ');
  const initial=Array.from(name)[0].toUpperCase();
  const code=codes[all.indexOf(lang)];
  const expectedText=new Set([name,initial,words.exportUser,Array.from(words.exportUser)[0].toUpperCase(),lead,reply,ui.hi,ui.come,ui.shush,code]);
  const collect=o=>{if(typeof o==='string')expectedText.add(o);else if(o && typeof o==='object')Object.values(o).forEach(collect);};
  collect(dict);
  const strings=new Set();
  const checkText=async()=>{
    const labels=await page.evaluate(()=>{
      const doc=card.frame.contentDocument;
      const attrs=['placeholder','title','aria-label','aria-description','aria-valuetext','alt','data-neko-tooltip','data-tooltip'];
      return [...new Set([...doc.body.innerText.split('\n'),...Array.from(doc.querySelectorAll('*')).flatMap(el=>attrs.map(a=>el.getAttribute(a)))].filter(Boolean))];
    });
    for(const label of labels){
      assert.ok(expectedText.has(label)||label.split(' · ').every(part=>expectedText.has(part)),lang+' unexpected label '+JSON.stringify(label));
      strings.add(label);
    }
  };
  const init=async opts=>{
    await page.evaluate(async opts=>{
      window.calls=[];
      window.card=await WeekParts.chat(document.getElementById('host'),(...a)=>calls.push(a),opts);
    },opts);
    await page.waitForTimeout(190);
  };
  const finish=()=>page.evaluate(()=>{card.destroy();if(document.querySelector('iframe'))throw Error('Frame leaked');});
  try{
    await page.setContent('<!doctype html><meta charset="utf-8"><body style="margin:0"><div id="host"></div>'+bundle(lang));
    const guard=await page.evaluate(async()=>{
      try{await WeekParts.chat(document.querySelector('#host'),()=>{},{compose:true,choices:['x','y'],question:'?'})}
      catch(e){return e instanceof TypeError && !document.querySelector('iframe')}
      return false;
    });
    assert.equal(guard,true);
    const inside=page.frameLocator('iframe');
    const input=inside.locator('textarea.composer-input');
    const send=inside.locator('button.compact-input-tool-toggle[data-face="send"][type="submit"]');
    // Begin with the exact hide-and-seek choice UI that leads into the code.
    await init({day:1,name,question:lead,choices:[ui.hi,ui.come,ui.shush]});
    await checkText();
    await inside.locator('.composer-choice-option').nth(1).click({timeout:3000});
    assert.deepEqual(await page.evaluate(()=>calls),[['two',true]]);
    await finish();
    for(const mode of actions){
      const touch=mode==='tap';
      if(touch)await page.setViewportSize({width:915,height:430});
      await page.evaluate(touch=>{
        document.getElementById('host').style.cssText='position:absolute;width:1600px;height:900px;transform-origin:0 0;transform:scale('+(touch?430/900:1)+')';
      },touch);
      await init({day:1,name,compose:true,question:lead,history:[{role:'user',text:ui.come}]});
      await checkText();
      assert.equal(await input.getAttribute('placeholder'),words.textInputPlaceholder);
      assert.equal(await input.isEditable(),true);
      const state=await page.evaluate(()=>({
        exposed:card.input()===card.targets().input && card.input()?.tagName==='TEXTAREA',
        send:!!card.targets().send,lang:card.frame.contentDocument.documentElement.lang,
        avatar:[...card.frame.contentDocument.querySelectorAll('.compact-export-history-avatar')].at(-1)?.innerText
      }));
      assert.deepEqual(state,{exposed:true,send:false,lang,avatar:initial});
      if(touch)await input.tap({timeout:2000});
      else if(mode==='keyboard'){
        for(let i=0;i<5 && !await input.evaluate(el=>el.ownerDocument.activeElement===el);i++)await page.keyboard.press('Tab');
        assert.ok(await input.evaluate(el=>el.ownerDocument.activeElement===el),'Tab to composer');
      }else await input.click({timeout:3000});
      if(mode==='enter'){
        await page.keyboard.insertText('   ');
        await page.keyboard.press('Enter');
        assert.deepEqual(await page.evaluate(()=>calls),[]);
        await page.keyboard.press('Control+a');
      }
      await page.keyboard.insertText(code);
      await send.waitFor({state:'visible',timeout:3000});
      assert.ok(await page.evaluate(()=>card.targets().send?.type==='submit'));
      assert.equal(await send.getAttribute('aria-label'),words.send);
      await checkText();
      if(mode==='tap')await send.tap({timeout:2500});
      else if(mode==='mouse')await send.click({timeout:2500});
      else {
        if(mode==='keyboard'){
          await page.keyboard.press('Tab');
          assert.ok(await send.evaluate(el=>el===el.ownerDocument.activeElement),'Tab to send');
        }
        await page.keyboard.press('Enter');
      }
      await page.waitForFunction(()=>calls.length===1,null,{timeout:2000});
      await page.keyboard.press('Enter');
      await page.evaluate(t=>{card.do('reply',t);card.do('reply',t);},reply);
      await page.waitForTimeout(260);
      await checkText();
      const post=await page.evaluate(()=>{
        const doc=card.frame.contentDocument,w=doc.defaultView;
        const rows=[...doc.querySelectorAll('.compact-export-history-bubble')];
        return {
          calls,rows:rows.map(n=>n.innerText),clear:card.input().value,
          storage:[w.localStorage.length,w.sessionStorage.length,typeof w.indexedDB],
          overflow:rows.map(n=>n.querySelector('.compact-export-history-content')).some(n=>n.scrollWidth>n.clientWidth+1)
        };
      });
      assert.deepEqual(post.calls,[['input',code]]);
      assert.equal(post.rows.length,3);
      assert.equal(post.clear,'');
      assert.equal(post.overflow,false);
      assert.ok(post.rows[1].includes(code)&&post.rows[2].includes(reply));
      assert.deepEqual(post.storage,[0,0,'undefined']);
      await finish();
    }
    if (lang==='zh-CN') {
      // Composition Enter commits the candidate, never the pending message.
      // CDP drives Chromium's editing pipeline without opening an OS IME.
      await page.setViewportSize(view);
      await init({day:1,name,compose:true});
      await input.click({timeout:2500});
      const cdp=await page.context().newCDPSession(page);
      await cdp.send('Input.imeSetComposition',{text:'xing',selectionStart:4,selectionEnd:4});
      await page.keyboard.press('Enter');
      await cdp.send('Input.insertText',{text:code});
      await page.waitForTimeout(120);
      assert.deepEqual(await page.evaluate(()=>calls),[]);
      assert.equal((await input.inputValue()).trim(),code);
      await page.keyboard.press('Enter');
      await page.waitForFunction(()=>calls.length===1,null,{timeout:2200});
      assert.deepEqual(await page.evaluate(()=>calls),[['input',code]]);
      await cdp.detach();
      await finish();
    }
    if (lang==='en') {
      // Reserved shell commands are just a local exercise phrase here.
      await page.setViewportSize(view);
      await init({day:1,name,compose:true});
      await input.click({timeout:2500});
      await page.keyboard.insertText('/neko pair');
      await page.keyboard.press('Enter');
      await page.waitForFunction(()=>calls.length===1,null,{timeout:2200});
      assert.deepEqual(await page.evaluate(()=>calls),[['input','/neko pair']]);
      assert.equal(await inside.locator('dialog[open]').count(),0);
      await finish();
    }
    assert.deepEqual(errors,[]);
    assert.ok(strings.has(words.emptyState));
    console.log(lang,'OK',name,initial,strings.size,'localized labels');
  }finally{await page.close();}
}
(async()=>{
  const b=await chromium.launch({channel:'chromium',headless:true,args:['--disable-background-networking']});
  try{for(const lang of process.argv.length>2?process.argv.slice(2):all)await run(b,lang);}
  finally{await b.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
