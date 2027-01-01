'use strict';
// Test both weeks' multi-line icebreakers without opening a media pack.
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const {chromium}=require('playwright');
const {lang}=require('../../chat-controls-i18n/index.cjs');
const first=require('../../week1-text/'+lang+'.json');
const second=require('../../week2-copy/'+lang+'.json');
const {info}=require('../week2/stories.cjs');
const gap=['zh-CN','zh-TW','ja'].includes(lang)?'':' ';
const result=[];
const out=process.argv[2]&&path.join(path.resolve(process.argv[2]),lang);
if(out)fs.mkdirSync(out,{recursive:true});

async function run(){
  const browser=await chromium.launch({headless:true,args:['--disable-background-networking']});
  const failures=[];
  try{
    const page=await browser.newPage({viewport:{width:1600,height:900},offline:true,serviceWorkers:'block'});
    page.on('pageerror',e=>failures.push(e.message));
    await page.route(/^https?:/,r=>{failures.push('network');return r.abort()});
    await page.setContent('<!doctype html><html lang="'+lang+'"><meta charset="utf-8">'+
      '<style>body{margin:0;background:#edf6ff;overflow:hidden}#host{position:absolute;inset:0;pointer-events:none}</style>'+
      '<body><div id=host></div>'+require('../../chat.cjs')()+'</body></html>');
    for(let day=1;day<=14;day++){
      if(day===2)continue; // GalGame is tested with both native tools in check.cjs.
      const question=day<8?first.voice[first.iceOptions[day][0]]:second.voice[day*100+1].join(gap);
      const choices=day<8?first.iceOptions[day].slice(1):info[day-8].choices;
      await page.evaluate(async opts=>{
        window.demo?.destroy();
        window.demo=await WeekParts.chat(document.getElementById('host'),()=>{},opts);
      },{day,question,choices});
      await page.waitForTimeout(460);
      const stats=await page.evaluate(()=>{
        const frame=document.querySelector('iframe'),doc=frame.contentDocument;
        const [t,r,b,l]=getComputedStyle(frame).clipPath.match(/[0-9.]+px/g).map(parseFloat);
        const nodes=[doc.querySelector('.compact-export-history-bubble'),demo.targets().one,demo.targets().two];
        return nodes.map(e=>{
          const p=e.getBoundingClientRect();
          const flat=Array.from(e.querySelectorAll('*')).filter(s=>s.clientWidth&&s.innerText?.trim()&&
            (s.scrollWidth>s.clientWidth+3||s.scrollHeight>s.clientHeight+4)).map(s=>s.className);
          const hit=e.ownerDocument.elementFromPoint(p.left+p.width/2,p.top+p.height/2);
          return {gap:Math.min(p.top-t,p.left-l,frame.offsetWidth-r-p.right,frame.offsetHeight-b-p.bottom),
            top:p.top,bottom:p.bottom,flat,hit:e.contains(hit)};
        });
      });
      result.push({day,stats});
      if(stats.some((v,i)=>v.gap<-.5||v.flat.length||(i&&(!v.hit||v.top<stats[i-1].bottom-1)))){
        failures.push([day,stats]);
        if(out)await page.screenshot({path:path.join(out,'ice-'+day+'.jpg'),quality:90,clip:{x:0,y:170,width:750,height:490}});
      }
    }
    assert.deepEqual(failures,[]);
    console.log(lang,'questions',result.length,'minimum margin',Math.min(...result.flatMap(s=>s.stats.map(x=>x.gap))).toFixed(1));
  }finally{
    if(out)fs.writeFileSync(path.join(out,'choices.json'),JSON.stringify(result,null,2));
    await browser.close();
  }
}
run().catch(e=>{console.error(lang,e);process.exitCode=1;});
