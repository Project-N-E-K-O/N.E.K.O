'use strict';
const fs = require('node:fs');
const path = require('node:path');
const {chromium}=require('playwright');
(async()=>{
 const b=await chromium.launch({headless:true});
 try {
  const p=await b.newPage({offline:true,viewport:{width:1340,height:1060}});
  await p.setContent('<style>body{margin:0}canvas{display:block}</style><canvas width="1340" height="1060"></canvas>');
  await p.addScriptTag({content:fs.readFileSync(path.join(__dirname,'lantern.js'),'utf8')});
  const info=await p.evaluate(()=>{
   const draw=window.CatStation.draw;
   const canvas=document.querySelector('canvas');
   const c=canvas.getContext('2d');
   const settings=[
    {light:0,t:0,rain:.7},{light:.19,t:1.7,rain:1},
    {light:.54,t:2.2,rain:1},{light:1,t:3.7,rain:.5}
   ];
   for(let i=0;i<4;i++) {
    const opt=settings[i],x=670*(i%2),y=Math.floor(i/2)*530;
    const sky=c.createLinearGradient(x,y,x+670,y+530);
    sky.addColorStop(0,i===0?'#e2f0f8':'#223450');
    sky.addColorStop(1,i===0?'#fff5e8':'#51647a');
    c.fillStyle=sky;c.fillRect(x,y,670,530);
    draw(c,{x:x+335,y:y+265,scale:1.08,...opt});
    if (!c.getTransform().isIdentity||c.globalAlpha!==1) throw Error('state leak');
   }
   const test=document.createElement('canvas');
   test.width=800;test.height=900;
   const ctx=test.getContext('2d',{willReadFrequently:true});
   function render(opts){
     ctx.clearRect(0,0,800,900);
     draw(ctx,opts);
     const pixels=ctx.getImageData(0,0,800,900).data;
     let left=800,right=0,top=900,bottom=0,alpha=0;
     for(let i=3;i<pixels.length;i+=4){
      if(!pixels[i])continue;
      alpha+=pixels[i];
      if(pixels[i]<7)continue;
      const j=i>>2,x=j%800,y=Math.floor(j/800);
      left=Math.min(left,x);right=Math.max(right,x);top=Math.min(top,y);bottom=Math.max(bottom,y);
     }
     return {bounds:[left,top,right,bottom],alpha,core:[...ctx.getImageData(412,452,1,1).data]};
   }
   const dark=render({}), light=render({light:1,rain:1}), hidden=render({alpha:0,light:1,rain:1});
   if(hidden.alpha||light.core[0]<=dark.core[0]) throw Error('opacity or light control');
   const half=render({alpha:.5,light:1,rain:1});
   if (Math.abs(half.alpha/light.alpha-.5)>.01) throw Error('Uneven transition');
   const night=render({t:2.81,light:0,rain:.64});
   if (night.core[0]>dark.core[0]+5) throw Error('The lamp switched on during the rain');
   const testFrame={t:0.38,light:.17,rain:.82,scale:.75};
   render(testFrame);
   const ref=test.toDataURL();
   for(let i=0;i<91;i++){ctx.clearRect(0,0,800,900);draw(ctx,{t:i/30,light:i/90,rain:i/90});}
   render(testFrame);
   if(test.toDataURL()!==ref)throw Error('unstable frame');
   return {dark,light};
  });
  console.log(info);
  await p.screenshot({path:path.join(__dirname,'lantern-matrix.png')});
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
