'use strict';

// Run with the same NEKO_YUI_DIR as pack.cjs to see Yui in the composition.
// Without the optional model, exercise the art layer and prop in isolation.
const path=require('node:path');
const fs=require('node:fs');
const {chromium}=require('playwright');
(async()=>{
  const browser=await chromium.launch({headless:true,args:['--enable-unsafe-swiftshader','--disable-background-networking']});
  try {
    const p=await browser.newPage({offline:true,viewport:{width:1600,height:1350}});
    const showYui=!!process.env.NEKO_YUI_DIR;
    const html='<style>body{margin:0}canvas{display:block}</style><canvas id="grid" width="1600" height="1350"></canvas>';
    if(showYui)await p.goto(require('node:url').pathToFileURL(path.join(__dirname,'platform.js')).href);
    await p.setContent(showYui?require('../pack.cjs').bundle(html+'<!--BUNDLE-->'):html);
    for(const key of ['platform','lantern'])await p.addScriptTag({path:path.join(__dirname,key+'.js')});
    const report=await p.evaluate(async(showYui)=>{
      const output=document.querySelector('#grid').getContext('2d');
      const stage=Object.assign(document.createElement('canvas'),{width:1600,height:900});
      const c=stage.getContext('2d',{willReadFrequently:true});
      const draw=window.drawPlatform;
      let pixi,model;
      if(showYui){
        pixi=new PIXI.Application({width:1600,height:900,backgroundAlpha:0,autoStart:false,preserveDrawingBuffer:true});
        model=await PIXI.live2d.Live2DModel.from('/static/yui-lolita/yui-lolita.model3.json',{autoInteract:false,autoUpdate:false});
        pixi.stage.addChild(model);model.anchor.set(.5,0);model.update(16.67);
        model.internalModel.motionManager.stopAllMotions();
      }
      const shot=(o,i)=>{
        draw(c,o);
        if(i>1)window.CatStation.draw(c,{t:o.t,light:o.light,rain:(1-o.home)*.7});
        if(showYui&&i!==1){
          const close=i===4;
          model.position.set(close?963:1055,close?-44:10);
          model.scale.set((close?2660:1960)/model.internalModel.originalHeight);
          pixi.renderer.render(pixi.stage);c.drawImage(pixi.view,0,0);
        }
        output.drawImage(stage,(i%2)*800,Math.floor(i/2)*450,800,450);
      };
      [{},{station:1,t:17},{station:1,t:24},{station:1,t:38,light:1},
        {station:1,t:49,light:1,warm:1},{station:1,t:64,light:1,home:1}]
        .forEach((o,i)=>shot({light:0,home:0,...o},i));
      const color=(x,y)=>Array.from(c.getImageData(x,y,1,1).data);
      function sample(o) {
        c.clearRect(0,0,1600,900);draw(c,o);
        if(!c.getTransform().isIdentity||c.globalAlpha!==1)throw Error('leaked canvas state');
        return [color(412,463),color(1042,375),color(782,397)];
      }
      const base={station:1,t:28};
      const day=sample({}),night=sample(base);
      if(day[0][0]-night[0][0]<10)throw Error('dusk did not fall');
      for(const [i,key] of ['light','warm','home'].entries()){
        const rgb=sample({...base,[key]:1})[i];
        if(rgb[0]-night[i][0]<20 || rgb[3]!==255)throw Error('missing '+key);
      }
      const test={station:.73,t:23.5,light:.17,warm:.06,home:.01};
      sample(test);const before=stage.toDataURL();
      const start=performance.now();
      for(let i=0;i<90;i++) {
        draw(c,{station:1,t:i/30,light:i/90,warm:.2});
        color(405,452); // Force rasterization instead of timing only command submission.
      }
      const meanMs=(performance.now()-start)/90;
      sample(test);if(before!==stage.toDataURL())throw Error('frame not reproducible');
      c.save();c.scale(.6,.6);c.globalAlpha=.68;
      draw(c,{station:1});if(c.globalAlpha!==.68||Math.abs(c.getTransform().a-.6)>.0001)throw Error('state after resize');
      c.restore();
      return {showYui,meanMs,day,night};
    },showYui);
    console.log(report);
    const dataURL=await p.evaluate(()=>document.querySelector('#grid').toDataURL());
    fs.writeFileSync(path.join(__dirname,'platform-matrix.png'),Buffer.from(dataURL.split(',')[1],'base64'));
  } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
