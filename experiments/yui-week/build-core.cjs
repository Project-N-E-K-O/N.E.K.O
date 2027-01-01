'use strict';
// Shared by both weeks. Private audio and the owner's approved portrait are
// read as data from the supplied offline packages, never executed or fetched.
const fs=require('node:fs');
const path=require('node:path');
const {createHash}=require('node:crypto');
const {home}=require('../yui-everyday/paths.cjs');
const languages=['zh-CN','zh-TW','ja','ko','en','es','pt','ru'];
const lang=process.env.YUI_LANG || 'zh-CN';
if(!languages.includes(lang))throw Error('Unsupported YUI_LANG');
const out=path.resolve(process.env.YUI_WEEK_OUT || path.join(home,'days'));
const sources=[null,
  process.env.YUI_ORIGINAL_DEMO||path.join(home,'original/closer/demo.html'),
  process.env.YUI_ORIGINAL_WEEK||path.join(home,'original/encore/play.html')];
const cache=new Map();
function data(week,field){
  if(!sources[week])throw Error('Unknown week');
  if(!cache.has(week)){
    const source=fs.readFileSync(sources[week],'utf8');
    const fields={};
    for(const key of week===1?['profilePortrait','voiceBank']:['voiceBank']){
      const marker='window.'+key+'=',i=source.indexOf(marker),j=source.indexOf('</script>',i);
      if(i<0||j<=i||source.indexOf(marker,i+1)>=0)throw Error('Expected single literal '+key);
      fields[key]=JSON.parse(source.slice(i+marker.length,j).trim().replace(/;$/,''));
    }
    cache.set(week,fields);
  }
  return cache.get(week)[field];
}
function voiceBank(week,dubbed=process.env.YUI_DUBBED==='1') {
  const bank=data(week,'voiceBank');
  const clips=Object.values(bank).filter(Boolean);
  if(clips.length!==(week===1?87:36)||!clips.every(c=>c.fps===60&&c.duration>0&&typeof c.text==='string'&&c.src.startsWith('data:audio/')))
    throw Error('Unexpected rehearsal audio '+week);
  const {build,original}=require('./dub/bank.cjs');
  return (dubbed?build:original)(lang,week,structuredClone(bank));
}
function portrait(){
  const src=data(1,'profilePortrait');
  if(!/^data:image\/(webp|png|jpeg);base64,[A-Za-z0-9+/=]+$/.test(src))throw Error('Missing profile portrait');
  return src;
}
// Split only complete, parser-blocking scripts. The same model, renderer and
// unmodified app bundles can be shared by all 16 pages, including on file://.
function externalize(html,output=out) {
  fs.mkdirSync(path.join(output,'assets'),{recursive:true});
  return html.replace(/<script>([\s\S]*?)<\/script>/gi,(tag,source)=>{
    if(source.length<14000)return tag;
    const hash=createHash('sha256').update(source).digest('hex').slice(0,24);
    const name='assets/'+hash+'.js';
    const file=path.join(output,name);
    if(!fs.existsSync(file)){
      try{ fs.writeFileSync(file,source,{flag:'wx'}); }
      catch(e){ if(e.code!=='EEXIST')throw e; }
    }
    return '<script src="'+name+'"></script>';
  });
}
function writePage(week,html) {
  if(![1,2].includes(week))throw Error('Unknown week');
  const shell=html.replace(/<html\b[^>]*>/i,tag=>tag.replace(/\slang="[^"]*"/i,'').replace('<html','<html lang="'+lang+'"'))
    .replace('</head>',()=>'<script>window.weekLang='+JSON.stringify(lang)+'</script></head>');
  const page=externalize(require('../yui-everyday/pack.cjs').bundle(shell));
  const dest=path.join(out,lang+'-week'+week+'.html');
  fs.writeFileSync(dest+'.'+process.pid+'.tmp',page);
  fs.renameSync(dest+'.'+process.pid+'.tmp',dest);
  console.log('Built',lang,'week',week,Buffer.byteLength(page));
  return dest;
}
module.exports={lang,languages,out,voiceBank,portrait,writePage};
