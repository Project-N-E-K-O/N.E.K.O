'use strict';
// node landing/build.cjs [--dubbed] builds days/index.html only.
// The flag describes the recorded tracks shipped with days 1–14.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {languages,out}=require('../build-core.cjs');
const read=rel=>fs.readFileSync(path.resolve(__dirname,rel),'utf8');
const load=rel=>JSON.parse(read(rel).replace(/^\ufeff/,''));
const everyday='../../yui-everyday/';
const base=load('i18n/zh-CN.json');
function localize(lang){
  const labels=load('i18n/'+lang+'.json');
  assert.deepEqual(Object.keys(labels),Object.keys(base),lang+' landing keys');
  const {ui,name}=load(everyday+'locales/'+lang+'.json');
  const gallery=load(everyday+'gallery/i18n/'+lang+'.json');
  const {chapters}=load('../week1-text/'+lang+'.json');
  const week2=load('../qa/week2/locales/'+lang+'.json');
  const {episodes}=load('../week2-copy/'+lang+'.json');
  const candy=load('../qa/candy-pilot/i18n/'+lang+'.json');
  const {cardExport}=load('../../../static/locales/'+lang+'.json');
  const days=[];
  for(let day=1;day<=15;++day){
    const label=week2.ui.day.replace('{day}',day);
    if(day<8){
      const [title,hook,lesson]=chapters[day];
      days.push({label,title,hook,lesson});
    }else if(day<15){
      const title=day===13?ui.chapter13:week2.episodes[day-8].title;
      const hook=day===10?candy.intro.replaceAll('{variant}',cardExport.switchStickerVariant):episodes[day].intro;
      const lesson=day===10?labels.d10:episodes[day].topic;
      days.push({label,title,hook,lesson});
    }else{
      days.push({label,title:ui.title,hook:labels.story,lesson:labels.theater});
    }
  }
  const entry={...labels,artist:name,language:ui.language,meet:gallery.labels.first,guide:gallery.labels.guide,days};
  for(const v of [entry,...days]){
    for(const [key,value] of Object.entries(v)){
      if(key==='days')continue;
      assert(typeof value==='string'&&value.trim()&&!/[{}]/u.test(value),lang+' incomplete label '+key);
      if(!['zh-CN','zh-TW','ja'].includes(lang))assert(!/\p{Script=Han}/u.test(value),lang+' untranslated '+key);
    }
  }
  return entry;
}
const json=value=>JSON.stringify(value).replaceAll('<','\\u003c');
async function render(dubbed){
  const rows=Object.fromEntries(languages.map(l=>[l,localize(l)]));
  const art=await require('./portraits.cjs')();
  const css=read('../../../static/css/neko-ui.css')
    .replaceAll('../assets/ui/refract-day.webp','data:image/webp;base64,'+
      fs.readFileSync(path.resolve(__dirname,'../../../static/assets/ui/refract-day.webp'),'base64'));
  const gallery=read(everyday+'gallery/screen.html');
  const icons=gallery.match(/<svg class="symbols"[\s\S]*?<\/svg>/)?.[0];
  assert(icons&&icons.includes('id="paw"'),'Missing screening-room icons');
  const tokens={
    UI:css,STYLE:read('style.css'),ICONS:icons,
    LANTERN:read(everyday+'art/lantern.js'),
    STATION:read(everyday+'gallery/station.js'),
    BOOT:'const catalog='+json(rows)+', art='+json(art)+', dubbed='+json(Boolean(dubbed))+';\n'+read('catalog.js')
  };
  return read('index.template.html').replace(/<!--([A-Z]+)-->/g,(_,name)=>{
    assert(Object.hasOwn(tokens,name),name);return tokens[name];
  });
}
if(require.main===module){
  assert(process.argv.slice(2).every(v=>v==='--dubbed'),'Usage: node landing/build.cjs [--dubbed]');
  const dubbed=process.argv.includes('--dubbed');
  render(dubbed).then(html=>{
    fs.mkdirSync(out,{recursive:true});
    fs.writeFileSync(path.join(out,'index.html'),html);
    console.log('Built days/index.html',languages.length+' languages',dubbed?'localized audio':'Chinese audio, days 1–14');
  }).catch(err=>{console.error(err);process.exitCode=1});
}
module.exports={render,localize};
