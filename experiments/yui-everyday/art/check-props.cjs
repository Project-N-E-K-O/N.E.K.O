'use strict';

// From this directory: node check-props.cjs
// No release assets, profile, data files or real web pages are loaded.
const {chromium}=require('playwright');
const path=require('node:path');
const fs=require('node:fs');
const assert=require('node:assert/strict');
const languages=['zh-CN','zh-TW','ja','ko','en','es','pt','ru'];
const title=['去看海','去看海','海を見に行こう','바다 보러 가자','A day by the sea','¡Vamos al mar!','Um dia à beira-mar','К морю!'];
const oldTitle=['zh-CN','zh-TW'];

(async()=>{
  const browser=await chromium.launch({headless:true});
  try {
    const page=await browser.newPage({offline:true,viewport:{width:1472,height:2464},serviceWorkers:'block'});
    const errors=[];
    page.on('request',()=>errors.push('network request'));
    page.on('pageerror',e=>errors.push(e.message));
    await page.setContent('<style>body{margin:0}canvas{display:block}</style><canvas width="1472" height="2464"></canvas>');
    await page.addScriptTag({content:fs.readFileSync(path.join(__dirname,'props.js'),'utf8')});
    const results=await page.evaluate(languages=>{
      const checks=[], paper=document.querySelector('canvas').getContext('2d');
      const probe=document.createElement('canvas');
      probe.width=1000; probe.height=540;
      const ctx=probe.getContext('2d'),put=ctx.fillText.bind(ctx),draw=window.DayThings.draw;
      let rows=[];
      ctx.fillText=(str,x,y)=>{
        const m=ctx.measureText(str);
        rows.push({str,x,left:x-m.actualBoundingBoxLeft,right:x+m.actualBoundingBoxRight,
          top:y-m.actualBoundingBoxAscent,bottom:y+m.actualBoundingBoxDescent,
          size:parseFloat(ctx.font.match(/[\d.]+px/)[0])});
        return put(str,x,y);
      };
      function paint(kind,options={}){
        ctx.clearRect(0,0,probe.width,probe.height);
        rows=[];
        draw(ctx,kind,{x:500,y:270,...options});
        if(!ctx.getTransform().isIdentity) throw Error('Leaked transform');
        return rows;
      }
      for(const [i,locale] of languages.entries()){
        const y=308*i;
        paper.fillStyle=i%2 ? '#edf5fa' : '#fffbf4';
        paper.fillRect(0,y,1472,308);
        paper.fillStyle='#294863';paper.font='600 19px "Segoe UI",sans-serif';paper.fillText(locale,9,y+23);
        draw(paper,'journey',{locale,x:341,y:y+156,scale:.597});
        draw(paper,'bag',{locale,x:789,y:y+158,scale:.46,t:0.4,progress:i%2});
        draw(paper,'clock',{locale,x:1081,y:y+151,scale:.52,seconds:10});
        draw(paper,'clock',{locale,x:1340,y:y+151,scale:.48,seconds:0});
        const cells=paint('journey',{locale});
        const overflow=[];
        for(const row of cells){
          const h=row.top>-128&&row.bottom<-66;
          if (row===cells[0]){
            if(row.left< -393||row.right> -27||row.bottom> -135||row.top< -210)overflow.push(row.str);
            continue;
          }
          const [lo,hi]=row.x<0?[h?-390:-327,-109]:row.x<155?[-100,156]:[166,403];
          const center=(row.top+row.bottom)/2;
          if(/\d+:\d+/.test(row.str) && row.right>339)overflow.push('exposed time');
          const track=[[-124,-69],[-69,12],[12,93],[93,174]].find(([a,b])=>a<center&&center<b);
          if(row.left<lo||row.right>hi||!track||row.top<track[0]+4||row.bottom>track[1]-4)overflow.push(row.str);
        }
        const direct=probe.toDataURL();
        window.UI_LANG=locale==='ja'?'ru':'ja';
        paint('journey',{locale});
        if(probe.toDataURL()!==direct)throw Error('explicit locale ignored for '+locale);
        window.UI_LANG=locale;
        paint('journey');
        const defaultSame=probe.toDataURL()===direct;
        const bag=paint('bag',{progress:.5});
        const clock=[];
        for(let seconds=10;seconds>=0;seconds--){
          const words=paint('clock',{seconds}).map(r=>r.str);
          clock.push(words);
        }
        const labels=cells.map(r=>r.str);
        checks.push({locale,labels,clock,overflow,defaultSame,bagText:bag.length,
          minimum:Math.min(...cells.map(r=>r.size)),hasEmoji:labels.some(t=>/\p{Extended_Pictographic}/u.test(t))});
      }
      return checks;
    },languages);
    await page.screenshot({path:path.join(__dirname,'props-matrix.png')});
    assert.equal(new Set(results.map(r=>r.labels.join('|'))).size,8);
    for(const [i,row] of results.entries()){
      const {locale,labels,clock,overflow,minimum}=row;
      assert.equal(labels[0],title[i]);
      assert.equal(row.bagText,0);
      assert(row.defaultSame && !row.hasEmoji);
      if(!oldTitle.includes(locale))assert(!labels.includes('去看海'));
      const mark={en:['AM','PM'],ko:['오전','오후'],'zh-TW':['上午','下午']}[locale];
      const times=labels.filter(t=>/\d+:\d+/.test(t));
      const expected=mark?['9:40','1:30','6:00'].map((x,j)=>locale==='en'?x+' '+mark[+(j>0)]:mark[+(j>0)]+' '+x):['09:40','13:30','18:00'];
      assert.deepEqual(times,expected);
      for(const [j,words] of clock.entries()){
        const time=(j===10?(mark?'06:00:00':'18:00:00'):(mark?'05:59:':'17:59:')+(50+j));
        assert.deepEqual(words,[...(mark?[mark[1]]:[]),...time.split(':')]);
      }
      console.log(locale,'min font',minimum,'px |',times.join(', '),'|',clock[10].join(' '));
      assert.deepEqual(overflow,[],locale+' text crosses a printed boundary');
      assert(minimum>=21,locale+' tiny text');
    }
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
