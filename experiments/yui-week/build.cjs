'use strict';
const path=require('node:path');
const fs=require('node:fs');
const assert=require('node:assert/strict');
const {lang,voiceBank,portrait,writePage}=require('./build-core.cjs');
const copy=require('./week1-copy.cjs');
const read=file=>fs.readFileSync(path.resolve(__dirname,file),'utf8');
const inline=code=>'<script>\n'+code.replace(/<\/script/gi,'<\\/script')+'\n</script>';
const messages=JSON.parse(read('week1-ui/'+lang+'.json'));
const schema=JSON.parse(read('week1-ui/zh-CN.json'));
assert.deepEqual(Object.keys(messages),Object.keys(schema),lang+' missing player strings');
for(const [key,value] of Object.entries(messages)){
  assert(typeof value==='string'&&value.trim(),lang+' missing '+key);
  assert.equal(value.includes('{n}'),schema[key].includes('{n}'),lang+' number missing in '+key);
}
const {name}=JSON.parse(read('../yui-everyday/locales/'+lang+'.json'));
// Keep audio and its motion envelope in the same asset. Text is separate,
// so subtitle-only builds can share the original recording across locales.
const original=voiceBank(1), localized=structuredClone(original);
copy.translate(localized);
const subtitles={};
for(const [id,row] of Object.entries(original)){
  if(!row)continue;
  const value=localized[id].text;
  assert(typeof value==='string'&&value.trim(),lang+' missing subtitle '+id);
  subtitles[id]=value;
  delete row.text;
}
const labels={...messages,lang,name};
const escape=s=>s.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const page=read('index.html').replace(/\{\{([A-Za-z]+)\}\}/g,(_,key)=>{
  assert(Object.hasOwn(labels,key),'Unknown player label '+key);
  return escape(labels[key]);
});
const components=['controls','chat','memory','model','hud','plugin','social','cat','props','album'];
const ui=components.map(name=>require('./'+name+'.cjs')()).join('\n');
const guide=require('./guide-kit.cjs').bundleGuide();
const scripts=[
  'window.profilePortrait='+JSON.stringify(portrait())+';',
  'window.voiceBank='+JSON.stringify(original)+';',
  'window.weekUI='+JSON.stringify(messages)+';\n'+
    'for (const [id,text] of Object.entries('+JSON.stringify(subtitles)+')) window.voiceBank[id].text=text;',
  ...['rig','boing','sounds','theme','trinkets','closeness-audio','closer','toy'].map(n=>read(n+'.js')),
  copy.script(),read('acting.js'),read('player.js')
].map(inline).join('\n');
writePage(1,page.replace('<!--WIDGETS-->',()=>ui+guide).replace('<!--PLAYER-->',()=>scripts));
