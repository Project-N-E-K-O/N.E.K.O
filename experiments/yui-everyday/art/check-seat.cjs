'use strict';
// NEKO_YUI_DIR points to the folder containing yui-lolita.model3.json.
// node art/check-seat.cjs [output directory] writes a full shot and two contact sheets.
const fs=require('node:fs'),path=require('node:path');
const {pathToFileURL}=require('node:url');
const {chromium}=require('playwright');
const dir=process.argv[2]?path.resolve(process.argv[2]):__dirname;
(async()=>{
  const browser=await chromium.launch({headless:true,args:['--enable-unsafe-swiftshader','--disable-background-networking']});
  try {
    const page=await browser.newPage({viewport:{width:1600,height:900},offline:true});
    const showYui=!!process.env.NEKO_YUI_DIR;
    const html='<style>body{margin:0}canvas{display:block}</style><canvas id="view" width="1600" height="900"></canvas>';
    if(showYui)await page.goto(pathToFileURL(path.join(__dirname,'seat.js')).href);
    await page.setContent(showYui?require('../pack.cjs').bundle(html+'<!--BUNDLE-->'):html);
    for(const script of ['platform','../../../static/tutorial/yui15/sofa','seat',...(showYui?['../rig']:[])])
      await page.addScriptTag({path:path.join(__dirname,script+'.js')});
    const report=await page.evaluate(async(withModel)=>{
      const canvas=document.querySelector('#view'),c=canvas.getContext('2d',{willReadFrequently:true});
      const draw=opts=>Seat.draw(c,opts);
      const opts={t:9,tag:1,invite:1,focus:1,word:'摸鱼专座'};
      function test(params) {
        c.clearRect(0,0,1600,900);draw(params);
        if(!c.getTransform().isIdentity||c.globalAlpha!==1)throw Error('leaked state');
        return canvas.toDataURL();
      }
      const clear=canvas.toDataURL();
      if(test({...opts,alpha:0})!==clear)throw Error('fade');
      test({...opts,alpha:.5});
      const opacity=c.getImageData(0,0,1600,900).data;let top=0;
      for(let i=3;i<opacity.length;i+=4)top=Math.max(top,opacity[i]);
      if(top<126||top>129)throw Error('layer opacity leak '+top);
      const before=test(opts);
      if(before!==test({...opts,cushion:1}))throw Error('should settle');
      if(before===test({...opts,cushion:.21}))throw Error('no squish');
      const testName='🐈‍⬛'.repeat(14);
      if(test({...opts,word:testName})!==test({...opts,word:testName+'A'}))throw Error('bad grapheme cutoff');
      c.save();c.scale(.65,.65);c.globalAlpha=.54;draw({...opts,alpha:.82});
      if(Math.abs(c.getTransform().a-.65)>.0001||Math.abs(c.globalAlpha-.54)>.001)throw Error('restoration');
      c.restore();
      for(const row of [{},{focus:1,cushion:.22},{invite:1,focus:1,cushion:.54},opts]){
        test(row);const pixels=c.getImageData(0,0,1600,900).data;
        let x0=1600,x1=0,y0=900,y1=0;
        for(let i=3;i<pixels.length;i+=4){
          if(pixels[i]<79)continue;
          const pt=i>>2,x=pt%1600,y=Math.floor(pt/1600);
          x0=Math.min(x0,x);y0=Math.min(y0,y);x1=Math.max(x1,x);y1=Math.max(y1,y);
        }
        if(x0<20||x1>841||y1>763||y0<220||x1-x0<500)throw Error('framing '+[x0,x1,y0,y1]);
      }
      const start=performance.now();
      for(let i=0;i<90;i++){
        c.clearRect(0,0,1600,900);draw({...opts,t:i/30,cushion:i/89,word:'一二三四五六七八九十春夏秋冬'});
        c.getImageData(412,517,1,1);
      }
      const ms=(performance.now()-start)/90;
      if(test(opts)!==before)throw Error('non-deterministic');
      const rig=withModel?await createYuiRig({resolution:1}):null;
      const frame=(t,args)=>{
        drawPlatform(c,{t,station:0});
        draw({t,...args});
        if(rig)rig.draw(c,t,{x:1060,y:376,h:1990,tilt:-4,smile:.5,lookAt:{x:407,y:581},focus:.88});
      };
      function sheet(key,w,h) {
        const p=Object.assign(document.createElement('canvas'),{width:w,height:h});
        window[key]=p;return p.getContext('2d');
      }
      const grid=sheet('overview',1600,900);
      [{},{cushion:.23},{invite:1},{...opts}].forEach((o,i)=>{
        frame(2+i*1.5,o);grid.drawImage(canvas,i%2*800,Math.floor(i/2)*450,800,450);
      });
      const names=sheet('examples',1240,620);
      [['zh-CN','摸鱼专座'],['zh-TW','蹭蹭島'],['ja','世界一ふかふかの窓ぎわ特等席'],
      ['ko','고양이의 안식처'],['en','Cloud Nine'],['ru','Кошкин уголок'],['pt','Cantinho 🐈‍⬛'],['es','Rincón de sol'],
      ['en','<b>🥕🍓🐱</b>'],['zh-CN','一二三四五六七八九十春夏秋冬'],['en','👨‍👩‍👦‍👦🧶🌙🦴🧸🐱🐱🐱🐱🐱🐱🐱🐱🐱'],['en','W'.repeat(14)]]
      .forEach(([lang,word],i)=>{
        drawPlatform(c,{});draw({...opts,lang,word});names.drawImage(canvas,233,564,406,154,(i%3)*413,Math.floor(i/3)*155,410,154);
      });
      frame(9,opts);
      return {ms,withModel};
    },showYui);
    console.log(report);
    for(const key of ['view','overview','examples']){
      const b64=await page.evaluate(key=>window[key].toDataURL('image/png').split(',')[1],key);
      fs.writeFileSync(path.join(dir,'seat-'+key+'.png'),Buffer.from(b64,'base64'));
    }
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
