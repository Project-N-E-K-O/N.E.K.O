'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const read=f=>fs.readFileSync(path.join(__dirname,f),'utf8');
const parse=f=>JSON.parse(read(f).replace(/^\uFEFF/,''));
const {themes}=require('./program.cjs');
const langs=['zh-CN','zh-TW','en','ja','ko','ru','pt','es'];
function localize(code){
  const {labels,languages,notes}=parse('i18n/'+code+'.json');
  const {ui,name,voice}=parse('../locales/'+code+'.json');
  const quotes=['«»','「」','“”'];
  const pair=quotes[code==='ru'||code==='es'?0:code==='ja'||code==='zh-TW'?1:2];
  const quote=id=>pair[0]+voice[id].split('|').join(/^(zh|ja)/.test(code)?'':' ')+pair[1];
  return {labels:{...labels,title:ui.title,lead:ui.lead,artist:name,day:ui.day,a:ui.a,b:ui.b,stop:ui.stop,
    quote:quote(1501),answers:ui.day+' · '+labels.answers,ten:labels.ten+' · '+ui.chapter13},
    meetHeader:{title:ui.seat,lead:ui.first,quote:quote(1601)},
    dailyHeader:{title:ui.dailyTitle,lead:ui.daily,quote:quote(13)},languages,notes,voice};
}
function render(table,expired=[]){
  const dictionaries=Object.fromEntries(langs.map(code=>[code,localize(code)]));
  const html=read('screen.html');
  for(const code of langs){
    const row=dictionaries[code];
    require('./check-copy.cjs')(row,code);
    for(const k of ['labels','languages','notes','voice','meetHeader','dailyHeader']){
      assert.deepEqual(Object.keys(row[k]).sort(),Object.keys(dictionaries['zh-CN'][k]).sort(),code+' '+k);
      for(const [id,v] of Object.entries(row[k]))assert(typeof v==='string'&&v.trim(),code+' '+k+' '+id);
    }
    assert.deepEqual(Object.keys(row.notes),Object.keys(row.voice),code+' notes');
    const ids=new Set([...Object.values(themes.story).flat(),...themes.daily,...themes.meet,...themes.extra]);
    assert.equal(ids.size,33);
    assert.deepEqual([...ids].sort((a,b)=>a-b),Object.keys(row.voice).map(Number),code+' line coverage');
    for(const [,attr] of html.matchAll(/data-(?:aria|i18n)="([^"]+)"/g))assert(row.labels[attr],code+' missing label '+attr);
  }
  let page=html;
  for(const [name,file] of Object.entries({STYLE:'style.css',LANTERN:'../art/lantern.js',STATION:'station.js',MEDIA:'media.js'})){
    page=page.replace('/*'+name+'*/',()=>read(file));
  }
  page=page.replace('/* CUE_MAP */{}',()=>JSON.stringify(table))
    .replace('/* CHAPTERS */{}',()=>JSON.stringify(themes))
    .replace('/* EXPIRED */[]',()=>JSON.stringify(expired));
  return page.replace('/* TRANSLATIONS */{}',()=>JSON.stringify(dictionaries).replaceAll('<','\\u003c'));
}
function build(){
  const expired=[],table=require('./timeline.cjs').schedules(expired);
  if(expired.length)console.warn('Skipped outdated recordings',expired.join(', '));
  fs.writeFileSync(path.join(__dirname,'index.html'),render(table,expired));
  console.log(langs.length+' languages, '+Object.keys(table).length+' synchronized films');
}
if(require.main===module)build();
module.exports={build,render};
