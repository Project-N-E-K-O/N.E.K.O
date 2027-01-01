'use strict';
// Render the character alone. No session, voice, profile or chat page is loaded.
const fs=require('node:fs'),path=require('node:path');
const {pathToFileURL}=require('node:url');
const {createHash}=require('node:crypto');
const {home,model}=require('../../yui-everyday/paths.cjs');
const {bundle}=require('../../yui-everyday/pack.cjs');
const rig=fs.readFileSync(path.resolve(__dirname,'../rig.js'),'utf8');
const folder=path.join(home,'qa-landing');
const poses=[
  {action:'wave',smile:.92,tilt:-5},
  {action:'cover',smile:.78,tilt:8,shy:.9},
  {action:'both',smile:.88,wide:.4,tilt:3},
  {action:'heart',smile:.96,tilt:-6,squint:.75},
  {action:'wave',smile:.93,star:1,tilt:7},
  {smile:.58,tilt:-9,shy:.65,headY:-4}
];
module.exports=async function portraits(){
  const fingerprint=createHash('sha256').update(rig).update(fs.readFileSync(__filename))
    .update(fs.readFileSync(path.join(model,'yui-lolita.model3.json'))).digest('hex').slice(0,12);
  const cache=path.join(folder,'poses-'+fingerprint+'.json');
  if(fs.existsSync(cache))return JSON.parse(fs.readFileSync(cache,'utf8'));
  const {chromium}=require('playwright');
  const browser=await chromium.launch({headless:true,args:['--enable-gpu','--use-angle=d3d11','--ignore-gpu-blocklist','--disable-background-networking','--enable-unsafe-swiftshader']});
  try{
    const page=await browser.newPage({offline:true,viewport:{width:1600,height:900}});
    const uri=pathToFileURL(__filename).href;
    const html=bundle('<!doctype html><html><head><meta charset="utf-8"></head><body><!--BUNDLE--><script>'+rig+'</script></body></html>');
    await page.route('**/*',route=>route.request().url()===uri
      ?route.fulfill({status:200,contentType:'text/html',body:html})
      :route.abort());
    await page.goto(uri);
    const output=await page.evaluate(async poses=>{
      const actor=await createYuiRig({resolution:1,seed:1228});
      const canvas=document.createElement('canvas');
      canvas.width=1600;canvas.height=900;
      const c=canvas.getContext('2d');
      return poses.map(p=>{
        actor.reset();
        for(let i=0;i<=18;i++){
          actor.draw(c,i/25,{x:800,y:350,h:1740,focus:1,gx:.12,gy:0,...p});
        }
        const top=Math.floor(actor.anchors().earTop)-30;
        const photo=actor.snapshot({x:212,y:Math.max(0,top),w:1176,h:736,scale:.77});
        const alpha=photo.getContext('2d').getImageData(0,0,photo.width,photo.height).data;
        let count=0;
        for(let i=3;i<alpha.length;i+=4)if(alpha[i]>180)count++;
        if(count<photo.width*photo.height*.15)throw Error('Incomplete model render');
        return photo.toDataURL('image/webp',.93);
      });
    },poses);
    fs.mkdirSync(folder,{recursive:true});
    fs.writeFileSync(cache,JSON.stringify(output));
    return output;
  }finally{await browser.close()}
};
