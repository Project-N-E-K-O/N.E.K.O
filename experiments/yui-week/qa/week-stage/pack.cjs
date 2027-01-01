'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {voiceBank,writePage}=require('../../build-core.cjs');
const {info,ui}=require('../week2/stories.cjs');
const copy=require('../../week2-copy.cjs');
const read=f=>fs.readFileSync(path.join(__dirname,f),'utf8');
const block=s=>'<script>\n'+s.replace(/<\/script/gi,'<\\/script')+'\n</script>';
const json=o=>JSON.stringify(o).replaceAll('<','\\u003c');
const bank=copy.translate(voiceBank(2));
assert.equal(Object.keys(bank).length,36);
function setup(){
  const {week2UI:u,episodeNo:d,episodeInfo:item}=window;
  const text=(id,v)=>{document.getElementById(id).textContent=v};
  const title=u.day.replace('{day}',d)+' · '+item.title;
  document.title=title;
  document.body.dataset.rotate=u.rotate;
  document.getElementById('stage').setAttribute('aria-label',u.name);
  for(const [id,v] of Object.entries({introTitle:u.week,length:u.optional,lead:item.title,
      begin:u.wait,choose:u.back,leave:u.back,skip:u.back,next:u.watch,pause:u.pause,
      mute:u.mute,again:u.restart,review:u.again,talk:u.back,follow:d===14?u.continue15:u.next})){
    text(id,v);
  }
  document.getElementById('save').hidden=true;
}
const intro=block('window.episodeNo=Number(location.hash.match(/^#(?:film=)?(8|9|1[0-4])(?:a|b)?$/)?.[1]||8);\n'+
   'window.episodeInfo='+json(info)+'[episodeNo-8];window.answers=episodeInfo.choices;\n'+
   'window.week2UI='+json(ui)+';('+setup.toString()+')();');
const cards=info.map((_,index)=>{
  const day=index+8;
  const src=day===10?require('../candy-ui/candy.cjs')():require('../next-ui/d'+day+'/part.cjs')();
  if(!src.startsWith('<script>')||!src.endsWith('</script>'))throw Error('Invalid component '+day);
  return block('if(episodeNo==='+day+'){\n'+src.slice(8,-9)+'\n}');
}).join('\n');
const widgets=intro+require('../../controls.cjs')()+require('../../chat.cjs')()+
              require('../../guide-kit.cjs').bundleGuide()+cards;
const extras=['../../rig','../../sounds','../../theme','../../trinkets','door','../../closer',
              '../../closeness-audio','../next-ui/peek/peek','../next-ui/objects/props','performance'];
const sweet='data:image/png;base64,'+fs.readFileSync(path.resolve(__dirname,'../../../../static/assets/avatar-tools/lollipop/primary-icon.png')).toString('base64');
const player='<style>'+read('../candy-pilot/candy.css')+'\n'+read('stage.css')+'</style>'+
  block('window.candyArt='+json(sweet)+';')+block('window.voiceBank='+json(bank)+';')+
  extras.map(n=>block(read(n+'.js'))).join('\n')+block(copy.script())+
  require('../next-ui/souvenir/part.cjs')()+
  block('if(episodeNo===10){\n'+read('../candy-pilot/pilot.js')+'\n}else{\n'+read('stage.js')+'\n}');
writePage(2,read('../../index2.html').replace('<!--WIDGETS-->',()=>widgets).replace('<!--PLAYER-->',()=>player));
