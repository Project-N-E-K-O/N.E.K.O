'use strict';
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const bundle = require('./part.cjs');
const languages = ['en','es','pt','ru','zh-CN','zh-TW','ko','ja'];
const keys = ['one','two','three'];

async function check(browser,locale,debug) {
  const page=await browser.newPage({offline:true,viewport:{width:1600,height:900},locale:'zh-CN'});
  const failed=[];
  page.on('request',req=>{if (/^https?:/.test(req.url())) failed.push(req.url().slice(0,120));});
  page.on('pageerror',e=>failed.push(e.message));
  page.on('console',m=>{if (m.type()==='error') failed.push(m.text().slice(0,120));});
  const {voice,ui,name} = require('../locales/'+locale+'.json');
  const join = key=>voice[key].split('|').join(/^zh|ja/.test(locale)?'':' ');

  try {
    await page.setContent('<!doctype html><meta charset="utf-8"><body style="margin:0;background:#eef6fc"><div id="host"></div>'+bundle(locale));
    for (const [count,index,daily=false] of [[2,0],[2,1],[3,0],[3,1],[3,2],[3,2,true]]) {
      const question=join(daily?6:1503);
      const choices=daily?[ui.answer,ui.move,ui.shush]:[ui.a,ui.b,ui.move].slice(0,count);
      const history=daily?[]:count===2?[join(1502)]:[join(1501),join(1502)];
      await page.evaluate(async opts=>{
        window.events=[];
        window.card=await WeekParts.chat(document.querySelector('#host'),(...args)=>events.push(args),opts);
      },{day:15,question,name,choices,history});
      await page.waitForTimeout(580);
      const inner=page.frameLocator('iframe');
      const locator=inner.locator('.composer-choice-option');
      const shown=await page.evaluate(()=>{
        const doc=card.frame.contentDocument;
        const info=el=>{
          const r=el.getBoundingClientRect();
          return [el.className,el.innerText,Math.round(r.x),Math.round(r.y),Math.round(r.width),Math.round(r.height),el.scrollWidth-el.clientWidth,el.scrollHeight-el.clientHeight];
        };
        return {
          buttons:Object.values(card.targets()).filter(Boolean).map(info),
          rows:Array.from(doc.querySelectorAll('.compact-export-history-bubble'),info),
          labels:[doc.body.innerText,...Array.from(doc.querySelectorAll('[title],[placeholder],[aria-label]'),node=>['title','placeholder','aria-label'].map(k=>node.getAttribute(k)||'').join(' '))].join(' '),
          lang:doc.documentElement.lang,
          storage:[doc.defaultView.localStorage.length,doc.defaultView.sessionStorage.length]
        };
      });
      if(debug){
        console.log(locale,JSON.stringify(shown).slice(0,2000),failed);
        await page.screenshot({path:__dirname+'/'+locale+'-'+count+'.jpg',type:'jpeg',quality:93,clip:{x:0,y:150,width:796,height:660}});
      }
      assert.equal(shown.lang,locale);
      assert.deepEqual(shown.storage,[0,0]);
      assert.equal(shown.buttons.length,count);
      if(!/^zh|ja/.test(locale)) assert.doesNotMatch(shown.labels,/\p{Script=Han}/u);
      for(const [i,item] of shown.buttons.entries()){
        assert.equal(item[1],choices[i]);
        assert.ok(item[6]<2 && item[7]<2);
        const b=await locator.nth(i).boundingBox();
        assert.ok(b.x>=70 && b.x+b.width<=711 && b.y>=225 && b.y+b.height<=761,JSON.stringify(b));
      }
      assert.equal(shown.rows.length,history.length+1);
      const overflow=await inner.locator('.composer-galgame-option-text-inner').evaluateAll(nodes=>
        nodes.some(el=>el.scrollWidth-el.clientWidth>1 || el.scrollHeight-el.clientHeight>1));
      assert.equal(overflow,false);
      for (let k=0;k<shown.rows.length;k++){
        const box=await inner.locator('.compact-export-history-bubble').nth(k).boundingBox();
        assert.ok(box.y>=225 && box.y+box.height<=761, JSON.stringify([locale,box]));
      }
      await locator.nth(index).click({timeout:2600});
      const reply=join(daily?9:index===1?1506:1504);
      await page.evaluate(txt=>{card.do('reply',txt);card.do('reply',txt);},reply);
      await page.waitForTimeout(290);
      if(debug) await page.screenshot({path:__dirname+'/'+locale+'-reply.jpg',type:'jpeg',quality:93,clip:{x:0,y:150,width:796,height:660}});
      const labels=await page.evaluate(()=>{
        const doc=card.frame.contentDocument;
        const rows=[...doc.querySelectorAll('.compact-export-history-bubble')].map(b=>b.innerText);
        card.do('visible',false); const hidden=card.frame.style.visibility;
        card.do('visible',true); const visible=card.frame.style.visibility;
        card.destroy();
        return {rows,events,hidden,visible,frames:document.querySelectorAll('iframe').length};
      });
      if(debug) console.log(JSON.stringify(labels));
      assert.deepEqual(labels.events,[[keys[index],true]]);
      assert.equal(labels.hidden,'hidden');
      assert.equal(labels.visible,'visible');
      assert.equal(labels.frames,0);
      assert.equal(labels.rows.length,3);
      if (!/^zh|ja/.test(locale)) assert.doesNotMatch(labels.rows.join(' '),/\p{Script=Han}/u);
      assert.ok(labels.rows[1].includes(choices[index]));
      assert.ok(labels.rows[2].includes(reply));
      assert.deepEqual(failed,[]);
    }
    console.log(locale,'ok');
  } finally {await page.close();}
}
(async()=>{
 const browser=await chromium.launch({headless:true,channel:'chromium'});
 try {
   const locales = process.argv[2] ? process.argv.slice(2) : languages;
   for(let i=0;i<locales.length;i+=3)
     await Promise.all(locales.slice(i,i+3).map(l=>check(browser,l,!!process.argv[2])));
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
