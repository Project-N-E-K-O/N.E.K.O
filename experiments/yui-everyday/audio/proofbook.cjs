'use strict';

// Run after audio/build.cjs. Only the final, public dialogue, approved review
// notes, and two audio streams per line are published. No voice IDs or prompts.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const {root,readJSON,cached,targetLufs} = require('./encode.cjs');
const verifyCopy=require('../gallery/check-copy.cjs');
const {themes}=require('../gallery/program.cjs');
const {languages,ids,picks,destination,validate,combine,locale,align} = require('./build.cjs');
const output = path.join(root,'release','listening.html');
const regions = {
  'zh-CN':'zh-CN','zh-TW':'zh-TW',ja:'ja-JP',ko:'ko-KR',
  en:'en-US',es:'es-MX',pt:'pt-BR',ru:'ru-RU'
};
// One entry per recording in the complete catalog. The shorter lists below
// follow the actual film cuts. 1602 is available only in the interactive branch.
const chapters = {
  hide:[1,2,3,4,5,6,7], move:[8,9], delivery:[10,11,12], work:[13,14,15],
  rain:[1501,1502,1503,1504,1505], ears:[1506,1507], thunder:[1508,1509],
  fade:[1510,1511], theater:[1512], seat:[1601,1603,1604,1605,1606],
  seatAlt:[1602]
};
const routes={
  all:Object.values(chapters).flat(),
  A:themes.story.a, B:themes.story.b, meet:themes.meet
};
const resources=Object.fromEntries(languages.map(lang=>[lang,readJSON(path.join(__dirname,'proof-'+lang+'.json'))]));
const base=resources['zh-CN'];
const placeholderKeys=s=>s.match(/\{\w+\}/g)?.sort()||[];
function verifyUI(){
  assert.equal(new Set(routes.all).size,33);
  for(const route of [routes.A,routes.B])assert.deepEqual(route.slice(-3),[1510,1511,1512]);
  const order=routes.all.map(String).sort((a,b)=>Number(a)-Number(b));
  assert.deepEqual(order,ids,'Recording catalog differs from the voice pack');
  for(const [lang,dict] of Object.entries(resources)){
    const script=locale(lang);
    verifyCopy(dict,lang+' studio');
    verifyCopy(script.voice,lang+' dialogue');
    assert.deepEqual(Object.keys(script.voice),order,lang+' incomplete script');
    assert.equal(dict.chapters.rain,script.ui.title,lang+' wrong show');
    assert.equal(dict.chapters.seat,script.ui.seat,lang+' wrong rehearsal');
    assert.equal(script.voice[1511].split('|').length,2,lang+' wrong ending cue count');
    assert.deepEqual(Object.keys(dict.routes),Object.keys(routes),lang+' routes');
    for(const id of order){
      publicText(combine(lang,script.voice[id].split('|').map(t=>t.trim())),lang+' '+id);
      publicText(dict.directions[id]||dict.summaries[id],lang+' '+id+' note');
    }
    const {summaries,directions,...ui}=dict;
    const {summaries:sourceNotes,directions:sourceCues,...ref}=base;
    assert.deepEqual(Object.keys(ui).sort(),Object.keys(ref).sort(),lang+' missing UI key');
    assert.deepEqual(Object.keys(ui.names).sort(),[...languages].sort());
    assert.deepEqual(Object.keys(ui.chapters).sort(),[...Object.keys(chapters),'other'].sort());
    for(const [key,value] of Object.entries(ui)){
      if(typeof ref[key]==='string'){
        assert(typeof value==='string' && (value.trim()||key==='voiceInfo'),lang+' '+key);
        assert.deepEqual(placeholderKeys(value),placeholderKeys(ref[key]),lang+' '+key+' tokens');
      } else assert(Object.values(value).every(t=>t.trim()),lang+' '+key);
    }
    assert.deepEqual(Object.keys(summaries),Object.keys(sourceNotes),lang+' inconsistent review summaries');
    assert.deepEqual(Object.keys(directions),Object.keys(sourceCues),lang+' inconsistent performance cues');
    assert.deepEqual([...Object.keys(summaries),...Object.keys(directions)].map(Number).sort((a,b)=>a-b),
      Object.values(chapters).flat().sort((a,b)=>a-b),lang+' incomplete chapter notes');
  }
}

const voices = {'yui-04':'Yui 04','yui-en':'Yui EN','yui-ja':'Yui JA','yui-ko':'Yui KO','yui-ru':'Yui RU'};
const originals = {'3':'A','4':'B','5':'C'};
const media = 'data:audio/mpeg;base64,';

function publicText(value, tag) {
  assert(typeof value==='string' && value.trim() && value.length<360 &&
    !/[\[\]<>\\/]|https?:|@|inworld|authorization|bearer|[\w-]{40}/i.test(value), tag+' unexpected text');
  return value;
}

// Compare the selected recording byte for byte. Re-encode only the alternate,
// dropping file tags and matching playback loudness while preserving pauses.
function alternate(file,id) {
  // Both versions of the quiet last line use one constant gain per take.
  if(id==='1511')return cached(file,id,true).clip.src;
  const mp3=execFileSync('ffmpeg',['-v','error','-nostdin','-i',file,'-vn','-map_metadata','-1',
    '-af','loudnorm=I='+targetLufs(id)+':LRA=11:TP=-2','-ac','1','-ar','24000','-c:a','libmp3lame',
    '-b:a','48k','-id3v2_version','0','-f','mp3','pipe:1'],{windowsHide:true});
  assert(mp3.length>1000 && mp3[0]===255,'Missing alternate');
  return media+mp3.toString('base64');
}

function collect(){
  verifyUI();
  const book={};
  for(const lang of languages){
    const region=regions[lang];
    const {summaries,directions,...ui}=resources[lang];
    const raw=fs.readFileSync(path.join(destination,lang+'.js'),'utf8');
    const bankStart=raw.indexOf(']={');
    assert(bankStart>0 && raw.slice(0,bankStart).endsWith('['+JSON.stringify(lang)));
    const {name,bank}=JSON.parse(raw.slice(bankStart+2).trim().slice(0,-1));
    const transcript=locale(lang).voice;
    const pick=picks(lang),review=readJSON(path.join(root,'picks',lang+'-review.json'));
    const actor=publicText(name,lang+' character');
    for(const list of [pick,review,bank]) assert.deepEqual(Object.keys(list),ids,lang+' incomplete voice picks, reviews or bank');
    const rows={};
    for(const id of ids){
      const tag=lang+' '+id;
      const clip=bank[id], edited=review[id];
      validate(clip,tag);
      const parts=transcript[id].split('|').map(part=>part.trim());
      assert(clip.text===combine(lang,parts),tag+' stale recording');
      assert.deepEqual(clip.cues.map(pair=>pair[1]),parts,tag+' stale subtitles');
      const old=lang==='zh-CN' ? originals[id] : undefined;
      const selected=pick[id], alt=old ? selected : edited.alt;
      assert([selected,alt].every(n=>Number.isInteger(n) && n>=0) && (old||selected!==alt),tag);
      const file=n=>path.join(root,'takes',lang,id+'-'+n);
      if(id==='1511')assert(clip.src===cached(file(selected)+'.wav',id).clip.src,tag+' stale mix');
      const origin=n=>{
        const meta=readJSON(file(n)+'.json');
        const {voice,locale}=meta;
        assert(Object.hasOwn(voices,voice) && locale===region,tag+' unknown voice or language');
        // Both takes must match the same pronunciation map used in the pack,
        // while the reader continues to display the original written form.
        try {align(meta,parts,lang,id,0)}
        catch(error){throw Error(tag+' stale take '+n+': '+error.message)}
        return voices[voice];
      };
      // The notes for A/B/C describe the retake first. Name both performances
      // explicitly so these three notes cannot be mistaken for the released take.
      const note=publicText(edited.note,tag);
      verifyCopy(note,tag+' review');
      if(id==='1603')assert(!/踩奶|making biscuits|pan con las patitas|amassando pãozinho|ふみふみ|꾹꾹이|мну/iu.test(note),tag+' stale review');
      const comment=old ? ui.best+' · '+note.replace(/旧 \d+-\d+ /,ui.used+' · ') : note;
      assert(/^data:audio\/mpeg;base64,[A-Za-z0-9+/]+=*$/.test(clip.src),tag);
      rows[id]={
        text:publicText(clip.text,tag),note:comment,old,
        summary:summaries[id] && publicText(summaries[id],tag),
        direction:directions[id] && publicText(directions[id],tag),
        primary:{tone:old?null:origin(selected),take:old?null:selected,src:clip.src},
        other:{tone:origin(alt),take:alt,src:alternate(file(alt)+'.wav',id)}
      };
    }
    book[lang]={ui,region,actor,rows};
    console.log(lang,ids.length+' pairs');
  }
  return book;
}

const page=String.raw`<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; media-src data:; img-src data:">
<link rel="icon" href="data:,">
<title></title>
<style>
*{box-sizing:border-box} :root{color-scheme:light;--ink:#28334a;--soft:#616c80;--line:#e5e1dc;--warm:#a94642;--teal:#246666}
body{margin:0;padding:clamp(16px,4vw,54px) 4vw;background:radial-gradient(ellipse at top right,#fae1d3,transparent 58%),#f7f5ed;color:var(--ink);font:15px/1.6 "Segoe UI","Microsoft YaHei UI","PingFang SC",sans-serif;min-height:100vh}
main{max-width:1150px;margin:auto}button,select,input{font:inherit;color:inherit;cursor:pointer}button{padding:0;border:none;background:none;transition:background .16s}button:hover{background:#eeeae3}button:disabled{cursor:default;opacity:.4}button:focus-visible,select:focus-visible,input:focus-visible{outline:3px solid #407db7;outline-offset:2px}
header,.meta,.nav,.row,.tape{display:flex;align-items:center;gap:14px}header{justify-content:space-between;margin-bottom:22px}.brand{display:flex;align-items:center;gap:14px}header svg{width:56px;flex:none}h1,h2,p{margin:0}h1{font-size:clamp(23px,2.5vw,30px);letter-spacing:1px}small,.sub{font-size:13px;color:var(--soft)}.sub{margin-top:1px}#langs{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 20px}#langs button{padding:7px 15px;border-radius:25px;font-size:14px}#langs button[aria-pressed=true]{background:var(--ink);color:white}
.frame{display:grid;grid-template-columns:minmax(240px,28%) minmax(0,1fr);box-shadow:0 15px 40px #5535220c;border:1px solid #e9e1d9;border-radius:23px;overflow:hidden;background:#fffefa}
aside{padding:20px 10px 12px;background:#fdfaf4;border-right:1px solid var(--line);display:flex;flex-direction:column;min-height:0}aside strong{padding:0 12px 10px}#lines{position:relative;overflow:auto;height:0;flex:1;scrollbar-width:thin;overscroll-behavior:contain}#lines h2{font-size:12px;color:var(--soft);padding:12px 12px 4px;letter-spacing:1px}#lines button{display:block;border-radius:10px;text-align:left;padding:10px;width:100%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:14px}#lines button span{font-family:Consolas,monospace;width:42px;display:inline-block;color:var(--soft);font-size:13px}#lines button[aria-current=true]{background:#f9e4db;color:#89372e;font-weight:bold}
article{padding:clamp(22px,3.3vw,46px);min-width:0}select{border:1px solid var(--line);background:#fffefa;padding:10px;border-radius:12px;max-width:100%;min-width:0}#mobile{display:none}
.meta{justify-content:space-between;gap:8px;flex-wrap:wrap}.tag{color:var(--warm);font-weight:600;font-size:14px}#phrase{font-size:clamp(23px,2.35vw,32px);line-height:1.46;letter-spacing:.01em;overflow-wrap:anywhere;font-weight:650;min-height:2.9em;margin:18px 0 6px}
.tape{--tone:var(--warm);--paper:#fdf0ea;--dim:#deb4a7;margin:10px 0;background:var(--paper);padding:17px 18px;border-radius:16px;color:var(--tone)}.tape+ .tape{--tone:var(--teal);--paper:#e9f4ef;--dim:#9bc6bf}.tape .play{height:45px;width:45px;flex:none;border-radius:50%;background:var(--tone);color:white;font-size:17px;display:grid;place-items:center}.tape .play:hover{filter:brightness(1.12)}.play svg{width:21px;height:21px;fill:currentColor}.pause,.playing .triangle{display:none}.playing .pause{display:block}.label{width:174px;flex:none}.label b{font-size:15px;line-height:1.3;display:block}.label small{color:inherit;font-size:12px}.right{flex:1;min-width:0;display:flex;align-items:center;gap:10px}.track{position:relative;width:100%;height:46px}.track canvas,.track input{position:absolute;inset:0;width:100%;height:100%;margin:0}.track input{opacity:0}.track:focus-within{outline:2px solid var(--tone);outline-offset:2px;border-radius:6px}.clock{min-width:85px;text-align:center;font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap}
#both{border-radius:10px;background:var(--ink);color:white;padding:9px 16px}#both:hover{background:#445474}.nav{justify-content:space-between;margin-top:18px;flex-wrap:wrap}.row{gap:5px}.row button{border:1px solid var(--line);padding:8px 13px;border-radius:10px}.note{padding:18px 0 0;border-top:1px dashed #d8d2cb;margin-top:20px}.note h2{font-size:14px}.note p{margin:6px 0;font-size:15px;line-height:1.8}.note small{display:block}#alert{color:#982629}
footer{display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;margin-top:16px;color:var(--soft);font-size:12px}kbd{font:inherit;padding:1px 4px;border-radius:5px;background:#ffffffb0;border:1px solid var(--line)}
@media(max-width:930px){body{padding:22px 3vw}.label{width:145px}.tape{padding:15px 12px;gap:10px}.right{flex-direction:column;gap:0}.track{height:34px}#langs button{padding:7px 10px}}
@media(max-width:790px){.frame{display:block}aside,#keys{display:none}#mobile{display:block;width:100%;margin:0 0 10px}article{padding:18px}#langs{gap:2px}#langs button{padding:6px 9px}header{margin-bottom:15px}#phrase{min-height:0;margin:12px 0 4px}.meta{gap:4px}header svg{width:44px}}
@media(max-width:500px){body{padding:15px 12px}.frame{border-radius:18px}.brand{gap:9px}article{padding:15px 12px}.tape{padding:11px 9px;gap:8px}.label{width:111px}.label b{font-size:14px}.tag{font-size:13px}#langs{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));margin-bottom:11px}#langs button{font-size:13px;padding:8px 1px}.sub{font-size:12px}.nav{gap:6px}.row button,#both{font-size:14px;padding:9px 10px}.clock{font-size:11px}.track{height:29px}.tape .play{width:41px;height:41px}}
aside{contain:size}#lines{min-height:0}#phrase{min-height:1.5em}
@media(min-width:791px) and (max-height:840px){body{padding-top:26px;padding-bottom:24px}header{margin-bottom:13px}#langs{margin-bottom:15px}article{padding-block:30px}}
#langs button{font-size:14px;padding-inline:11px}#lines h2{letter-spacing:normal}
#comment{margin-block:6px 0}.note small{margin-top:8px}details{margin-top:10px;color:var(--soft)}
summary{cursor:pointer;font-size:14px}summary:focus-visible{outline:2px solid #407db7}
#reference,#notes{font-size:14px}.label,.nav button,article,footer,.brand,.tag{overflow-wrap:anywhere}
#keys span{margin-right:12px}#keys kbd{margin-right:4px}
@media(max-width:650px){#langs{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:5px}
#langs button{font-size:13px;padding:6px 4px;line-height:1.25;border-radius:12px;overflow-wrap:anywhere}
html:is(:lang(ru),:lang(en),:lang(es),:lang(pt)) #langs{grid-template-columns:repeat(2,minmax(0,1fr))}
.tape{display:grid;grid-template-columns:45px minmax(0,1fr);gap:6px 10px}.tape .play{grid-row:1 / span 2}
.tape .label{width:auto;display:flex;align-items:baseline;column-gap:8px;flex-wrap:wrap}
.right{flex-direction:row;gap:8px}.track{height:32px}.clock{min-width:0;flex:none}
.nav,.row{gap:5px}.row{flex-wrap:wrap}.nav{margin-top:12px}.nav button{line-height:1.35}
h1{line-height:1.2}.sub{margin-top:4px}}
#routeRow{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;margin:0 0 16px;font-size:14px}
#route{min-height:42px;max-width:100%}
#lines button[hidden],#lines h2[hidden]{display:none}
</style>
<main>
<header><div class="brand"><svg viewBox="0 0 64 64" aria-hidden="true"><path fill="#29344a" d="M7 10 Q8 5 13 9L23 17Q32 14 41 17L51 9Q57 5 57 11L57 37Q57 55 32 56Q7 55 7 37Z"/><path stroke="#ffd4c0" stroke-width="4" stroke-linecap="round" d="M18 34v4m7-10v16m7-21v26m7-21v16m7-10v4"/></svg>
<div><h1 id="title"></h1><p class="sub" id="sub"></p></div></div></header>
<nav id="langs"></nav>
<label id="routeRow"><span id="routeLabel"></span><select id="route"></select></label>
<select id="mobile"></select>
<div class="frame"><aside><strong><span id="catalog"></span>　<small id="num"></small></strong><nav id="lines"></nav></aside>
<article>
<div class="meta"><span class="tag" id="scene"></span><small id="voice"></small></div>
<h2 id="phrase" aria-live="polite"></h2>
<div id="players"></div>
<div class="nav"><button id="both"></button><div class="row"><button id="prev"></button><button id="next"></button></div></div>
<p id="alert" role="alert"></p>
<section class="note"><h2 id="heading"></h2><p id="comment"></p><small id="origin"></small>
<details id="source"><summary id="reviewer"></summary>
<p id="reference"><strong id="compare"></strong>　<span id="ref" lang="zh-CN"></span></p>
<p id="notes"></p></details></section>
</article></div>
<footer><span id="footer"></span><span id="keys"><kbd>1</kbd><span id="first"></span><kbd>2</kbd><span id="second"></span><kbd>←</kbd><kbd>→</kbd><span id="change"></span></span></footer>
</main>
<template id="player"><div class="tape">
<button class="play"><svg viewBox="0 0 24 24" aria-hidden="true"><path class="triangle" d="M6 3L22 12 6 21Z"/><path class="pause" d="M5 4h5v16H5zm9 0h5v16h-5z"/></svg></button>
<div class="label"><b></b><small></small></div>
<div class="right"><div class="track"><canvas aria-hidden="true" width="900" height="96"></canvas><input type="range" min="0" max="1000" value="0"></div><span class="clock"></span></div>
<audio preload="metadata"></audio>
</div></template>
`;


// Serialized as the only executable code in the review page.
function listen({book,chapters,routes}) {
  const $=id=>document.getElementById(id);
  const available=new Set(Object.keys(book['zh-CN'].rows).map(Number));
  const groups=Object.entries(chapters)
    .map(([key,list])=>[key,list.filter(id=>available.delete(id))])
    .filter(([,list])=>list.length);
  if(available.size)groups.push(['other',[...available]]);
  const labels=new Map();
  const format=(template,fields)=>template.replace(/\{(\w+)\}/g,(_,key)=>fields[key]);
  const titles=new Map(groups.flatMap(([name,list])=>list.map(id=>[id,name])));
  let lines=routes.all;
  let decoder;
  try{decoder=new OfflineAudioContext(1,1,24000);}catch{/* Native playback can still work. */}
  const menu=new Map(), tabs=new Map();
  const requested=new URLSearchParams(location.search).get('lang');
  let language=Object.hasOwn(book,requested)?requested:'zh-CN',id=3,queued=false,generation=0;
  let ui=book[language].ui,seconds;
  function localize(lang){
    ui=book[lang].ui;
    document.documentElement.lang=book[lang].region;
    seconds=new Intl.NumberFormat(book[lang].region,{minimumFractionDigits:1,maximumFractionDigits:1});
    document.title=ui.title+' · '+ui.review;
    const text={
      title:ui.title, sub:ui.review+' · '+format(ui.counts,{langs:tabs.size,pairs:lines.length*tabs.size}),
      catalog:ui.lines,routeLabel:ui.route,prev:'‹ '+ui.previous, next:ui.next+' ›', footer:ui.footer,
      reviewer:ui.reviewer, compare:ui.compare, first:ui.selected, second:ui.backup, change:ui.change
    };
    for(const [key,value] of Object.entries(text)) $(key).textContent=value;
    for(const [key,value] of [['langs',ui.languages],['lines',ui.lines],['mobile',ui.choose]])
      $(key).setAttribute('aria-label',value);
    for(const [key,tab] of tabs){
      tab.textContent=ui.names[key];
      tab.title=ui.names[key];
      tab.setAttribute('aria-pressed',key===lang);
    }
    for(const [key,{heading,options}] of labels)heading.textContent=options.label=ui.chapters[key];
    for(const option of $('route').options)option.textContent=ui.routes[option.value];
  }
  function put(parent,tag,text) {
    const el=document.createElement(tag);
    el.textContent=text;parent.append(el);return el;
  }
  const players=['selected','backup'].map((key,i)=>{
    const root=$('player').content.firstElementChild.cloneNode(true);
    $('players').append(root);
    const find=s=>root.querySelector(s);
    const audio=find('audio'), btn=find('button'), meter=find('input');
    const canvas=find('canvas'),ctx=canvas.getContext('2d');
    const style=getComputedStyle(root),fg=style.getPropertyValue('--tone'),bg=style.getPropertyValue('--dim');
    let bars=[],raf=0;
    function draw() {
      const t=audio.currentTime||0, len=Number.isFinite(audio.duration)?audio.duration:0;
      const ratio=len?Math.min(1,t/len):0;
      meter.value=Math.round(1000*ratio);
      const time=seconds.format(t),total=seconds.format(len);
      meter.setAttribute('aria-valuetext',format(ui.progress,{time,total}));
      find('.clock').textContent=time+' / '+total+' '+ui.unit;
      ctx.clearRect(0,0,900,96);
      bars.forEach((v,j)=>{
        ctx.fillStyle=j/90<ratio?fg:bg;
        ctx.fillRect(j*10,48-v,6,v*2);
      });
      cancelAnimationFrame(raf);
      if(!audio.paused&&!audio.ended) raf=requestAnimationFrame(draw);
    }
    function state() {
      root.classList.toggle('playing',!audio.paused);
      btn.setAttribute('aria-label',format(audio.paused?ui.play:ui.pause,{take:ui[key]}));
      draw();
    }
    async function load(data,old){
      const ticket=generation;
      const tag=old?(i?ui.best:ui.used):ui.retake;
      find('b').textContent=ui[key]+' · '+tag;
      find('small').textContent=data.take===null?ui.original+' '+old:data.tone+' #'+data.take;
      root.dataset.original=String(data.take===null);
      meter.setAttribute('aria-label',format(ui.seek,{take:ui[key]}));
      audio.onerror=()=>{
        if(ticket===generation){sequence(false);$('alert').textContent=ui.loadError;}
      };
      audio.src=data.src;
      bars=[];state();
      try{
        const binary=Uint8Array.from(atob(data.src.split(',')[1]),c=>c.charCodeAt(0));
        const pcm=(await decoder.decodeAudioData(binary.buffer)).getChannelData(0);
        if(ticket!==generation)return;
        for(let n=0;n<90;n++){
          let peak=0;
          for(let j=Math.floor(n*pcm.length/90);j<(n+1)*pcm.length/90&&j<pcm.length;j++) peak=Math.max(peak,Math.abs(pcm[j]));
          bars.push(Math.max(3,Math.sqrt(peak)*44));
        }
        draw();
      }catch{if(ticket===generation&&!audio.error)$('alert').textContent=ui.waveError;}
    }
    meter.oninput=()=>{
      if(Number.isFinite(audio.duration))audio.currentTime=audio.duration*Number(meter.value)/1000;
      draw();
    };
    btn.onclick=()=>{sequence(false);if(audio.paused)play(i);else audio.pause();};
    audio.onpause=audio.onplay=audio.onloadedmetadata=audio.onseeked=state;
    audio.onended=()=>{
      state();
      if(!queued)return;
      if(i===0)play(1);
      else sequence(false);
    };
    return {load,audio,btn};
  });
  function sequence(flag){
    queued=flag;
    $('both').textContent=flag?ui.stop:ui.both;
  }
  function reset(){
    sequence(false);
    for(const {audio} of players){audio.pause();audio.currentTime=0;}
  }
  async function play(which){
    const ticket=generation;
    for(const [i,{audio}] of players.entries()) if(i!==which)audio.pause();
    try{await players[which].audio.play();}
    catch(e){
      if(generation===ticket&&e.name!=='AbortError'){
        sequence(false);$('alert').textContent=ui.playError;
      }
    }
  }
  $('both').onclick=()=>{
    const start=!queued;
    reset();
    if(start){sequence(true);play(0);}
  };
  for(const lang of Object.keys(book)){
    const button=put($('langs'),'button','');
    button.onclick=()=>choose(id,lang);tabs.set(lang,button);
  }
  for(const key of Object.keys(routes))put($('route'),'option','').value=key;
  for (const [title,group] of groups){
    const heading=put($('lines'),'h2','');
    const options=put($('mobile'),'optgroup','');
    labels.set(title,{heading,options});
    for (const i of group){
      const button=put($('lines'),'button','');
      put(button,'span',String(i).padStart(2,'0'));
      const option=put(options,'option','');
      option.value=i;button.onclick=()=>choose(i);
      menu.set(i,{button,option,text:button.appendChild(document.createTextNode(''))});
    }
  }
  function choose(next,lang=language){
    if(!lines.includes(next))return;
    generation++;localize(lang);reset();
    id=next;language=lang;
    const info=book[lang],row=info.rows[id],index=lines.indexOf(id);
    for(const [key,{button,option,text}] of menu){
      const line=info.rows[key].text;
      text.data=line;button.title=line;button.lang=info.region;
      button.setAttribute('aria-current',key===id);
      option.textContent=key+'　'+line;option.lang=info.region;
    }
    $('mobile').value=id;
    const active=menu.get(id).button, list=$('lines');
    if(active.offsetTop<list.scrollTop||active.offsetTop+active.offsetHeight>list.scrollTop+list.clientHeight)
      list.scrollTop=active.offsetTop-list.clientHeight/2;
    $('num').textContent=(index+1)+' / '+lines.length;
    $('scene').textContent=ui.chapters[titles.get(id)]+' · '+id;
    $('voice').textContent=info.actor+' · '+ui.names[lang]+' · '+info.region;
    $('phrase').lang=info.region;
    $('phrase').textContent=row.text;
    const isChinese=lang==='zh-CN';
    $('source').open=false;
    $('source').hidden=isChinese&&!row.summary&&!row.direction;
    $('reference').hidden=isChinese;
    $('ref').textContent=book['zh-CN'].rows[id].text;
    $('notes').lang=lang==='zh-TW'?'zh-TW':'zh-CN';
    $('notes').textContent=row.note;
    $('heading').textContent=row.direction?ui.direction:ui.listen;
    $('comment').textContent=row.direction||row.summary||(isChinese?row.note:ui.explain);
    $('origin').textContent=row.old?format(ui.originInfo,{id:row.old}):ui.voiceInfo;
    $('prev').disabled=index===0;
    $('next').disabled=index===lines.length-1;
    $('alert').textContent='';
    players[0].load(row.primary,row.old);
    players[1].load(row.other,row.old);
  }
  $('route').onchange=()=>{
    lines=routes[$('route').value];
    // Rebuild the native list so mobile pickers never offer a hidden branch.
    $('mobile').replaceChildren();
    for(const [chapter,group] of groups){
      const {heading,options}=labels.get(chapter);
      heading.hidden=!group.some(k=>lines.includes(k));
      options.replaceChildren();
      for(const k of group){
        const {button,option}=menu.get(k);
        button.hidden=!lines.includes(k);
        if(!button.hidden)options.append(option);
      }
      if(!heading.hidden)$('mobile').append(options);
    }
    choose(lines[0]);
  };
  $('mobile').onchange=()=>choose(Number($('mobile').value));
  $('prev').onclick=()=>choose(lines[lines.indexOf(id)-1]);
  $('next').onclick=()=>choose(lines[lines.indexOf(id)+1]);
  document.addEventListener('keydown',event=>{
    if(event.altKey||event.ctrlKey||event.metaKey||event.repeat||event.target.matches('select,input'))return;
    const target={ArrowLeft:$('prev'),ArrowRight:$('next'),1:players[0].btn,2:players[1].btn}[event.key];
    if(target) {event.preventDefault();target.click();}
  });
  choose(id);
}

// With --preview the page lives only in memory, including during browser checks.
function render(book=collect()){
  const data=JSON.stringify({book,chapters,routes}).replaceAll('<','\\u003c').replaceAll('\u2028','\\u2028').replaceAll('\u2029','\\u2029');
  const html=page+'<script>('+listen.toString()+')('+data+');</script></html>\n';
  return html;
}
function build(){
  const prepared=Object.values(chapters).flat();
  assert(prepared.every(id=>ids.includes(String(id))),'Build the current voice packs first');
  const html=render();
  fs.writeFileSync(output,html,'utf8');
  console.log('listening.html',Buffer.byteLength(html),'bytes');
}

// Text-only QA before recording selection is complete. Two brief test tones
// live exclusively in memory. The normal build always takes its audio from collect().
function layoutBook(){
  const tone=hz=>media+execFileSync('ffmpeg',['-v','error','-nostdin','-f','lavfi','-i',
    'sine=frequency='+hz+':duration=0.55:sample_rate=24000','-id3v2_version','0','-f','mp3','pipe:1'],
  {windowsHide:true}).toString('base64');
  const primary=tone(420),alternate=tone(500),book={};
  for(const lang of languages){
    const {summaries,directions,...ui}=resources[lang];
    const {voice,name}=locale(lang),rows={};
    for(const id of Object.keys(voice)){
      const old=lang==='zh-CN'?originals[id]:undefined;
      rows[id]={text:combine(lang,voice[id].split('|').map(t=>t.trim())),old,
        note:'',summary:summaries[id],direction:directions[id],
        primary:{tone:'Yui',take:old?null:1,src:primary},other:{tone:'Yui',take:2,src:alternate}};
    }
    book[lang]={ui,region:regions[lang],actor:name,rows};
  }
  return book;
}

async function check(preview=false,copyOnly=false){
  const {chromium}=require('playwright');
  const {pathToFileURL}=require('node:url');
  verifyUI();
  const pageSource=copyOnly?render(layoutBook()):preview?render():fs.readFileSync(output,'utf8');
  const html=pageSource.replace(/data:audio\/mpeg;base64,[A-Za-z0-9+/=]+/g,'');
  assert(!/\b(?:[a-z]:[\\/]|https?:|file:)|inworld|api[_-]?key|bearer\s|authorization|wordStartTimeSeconds/i.test(html));
  const browser=await chromium.launch({args:['--disable-background-networking']});
  try{
    const page=await browser.newPage({offline:true,serviceWorkers:'block'});
    const url=pathToFileURL(output).href, failures=[];
    page.on('pageerror',e=>failures.push(e.name));
    page.on('request',r=>{if(r.url()!==url) failures.push(r.resourceType());});
    if(preview||copyOnly) await page.setContent(pageSource);
    else await page.goto(url);
    for(const lang of languages){
      const clips=await page.evaluate(async ({index,region,ui,routes,phrases})=>{
        document.querySelectorAll('#langs button')[index].click();
        const el=id=>document.getElementById(id);
        if(document.documentElement.lang!==region||el('title').textContent!==ui.title||
           el('langs').ariaLabel!==ui.languages||el('mobile').ariaLabel!==ui.choose||
           el('both').textContent!==ui.both||el('source').open||
           (region!=='zh-CN'&&el('source').hidden)||
           ![...el('lines').querySelectorAll('h2')].every(h=>Object.values(ui.chapters).includes(h.textContent))||
           ![...el('langs').children].every(b=>Object.values(ui.names).includes(b.textContent)))
          throw Error('UI language mismatch '+region);
        if(String([...el('route').options].map(o=>o.value))!==String(Object.keys(routes)))
          throw Error('Unexpected route menu '+region);
        for(const [key,expected] of Object.entries(routes)){
          const route=el('route');
          route.value=key;route.dispatchEvent(new Event('change'));
          const available=[...el('mobile').options].map(o=>Number(o.value));
          const shown=[...document.querySelectorAll('#lines button:not([hidden])')].map(b=>Number(b.querySelector('span').textContent));
          if(route.selectedOptions[0]?.textContent!==ui.routes[key]||el('routeLabel').textContent!==ui.route||
             String(available)!==String(expected)||String(shown)!==String(expected)||!el('prev').disabled)
            throw Error('Incorrect route '+region+' '+key);
          for(const id of expected){
            if(Number(el('mobile').value)!==id||el('phrase').textContent!==phrases[id])
              throw Error('Wrong dialogue '+region+' '+key+' '+id);
            el('next').click();
          }
          if(!el('next').disabled)throw Error('Route end '+region+' '+key);
        }
        el('route').value='all';el('route').dispatchEvent(new Event('change'));
        const result=[],decoder=new OfflineAudioContext(1,1,24000);
        for(const btn of document.querySelectorAll('#lines button')){
          btn.click();
          const direction=ui.directions[el('mobile').value];
          const summary=direction||ui.summaries[el('mobile').value];
          if(el('heading').textContent!==(direction?ui.direction:ui.listen))throw Error('Review type mismatch '+region);
          if(el('source').open||(summary&&el('comment').textContent!==summary)||
              (region!=='zh-CN'&&el('source').hidden))throw Error('Notes mismatch '+region);
          const players=[...document.querySelectorAll('audio')];
          if(players.length!==2 || players[0].src===players[1].src) throw Error('Invalid pair');
          await Promise.all(players.map(a=>new Promise((resolve,reject)=>{
            if(a.readyState>=1)return resolve();
            a.addEventListener('loadedmetadata',resolve,{once:true});
            a.addEventListener('error',()=>reject(Error('Invalid stream')),{once:true});
          })));
          if(players.some(a=>!(a.duration>0)||!a.paused))throw Error('Incorrect playback');
          for(const audio of players){
            const data=Uint8Array.from(atob(audio.src.split(',')[1]),c=>c.charCodeAt(0));
            const decoded=await decoder.decodeAudioData(data.buffer);
            if(!decoded.getChannelData(0).some(v=>Math.abs(v)>.025))throw Error('Silent line');
          }
          const id=+btn.querySelector('span').textContent;
          result.push({id,src:players[0].src,old:document.querySelector('.tape').dataset.original==='true',
            alternate:id===1511?players[1].src:undefined});
        }
        return result;
      },{index:languages.indexOf(lang),region:regions[lang],ui:resources[lang],routes,
         phrases:Object.fromEntries(Object.entries(locale(lang).voice).map(([id,t])=>[id,combine(lang,t.split('|').map(p=>p.trim()))]))});
      assert.equal(clips.length,ids.length);
      if(copyOnly){console.log(lang,clips.length+' lines, '+Object.keys(routes).length+' routes, mock audio');continue;}
      const source=fs.readFileSync(path.join(destination,lang+'.js'),'utf8');
      const {bank}=JSON.parse(source.slice(source.indexOf(']={')+2).trim().slice(0,-1));
      for(const {id,src,old} of clips) {
        assert(bank[id].src===src && old===(lang==='zh-CN' && !!originals[id]),lang+' '+id+' source mismatch');
      }
      const final=clips.find(c=>c.id===1511);
      const primary=picks(lang)[1511], backup=readJSON(path.join(root,'picks',lang+'-review.json'))[1511].alt;
      const levels=[primary,backup].map((take,index)=>{
        const wav=path.join(root,'takes',lang,'1511-'+take+'.wav');
        const {clip,measure}=cached(wav,1511,index===1);
        assert(clip.src===(index?final.alternate:final.src),lang+' stale last line '+take);
        assert(Math.abs(measure.outputLufs-targetLufs(1511))<1,lang+' wrong last line level '+take);
        return measure.outputLufs;
      });
      console.log(lang,clips.length+' primary and alternate pairs, 1511 LUFS',levels.join(' / '));
    }
    await page.locator('#langs button').first().click();
    await page.locator('#lines button').nth(3).click();
    await page.locator('#both').click();
    await page.waitForFunction(()=>!document.querySelectorAll('audio')[1].paused);
    await page.locator('#next').click();
    assert(await page.evaluate(()=>[...document.querySelectorAll('audio')].every(a=>a.paused)));
    await page.setViewportSize({width:365,height:780});
    const current=String(routes.all.at(-1));
    await page.selectOption('#mobile',current);
    for(const [index,lang] of languages.entries()){
      await page.locator('#langs button').nth(index).click();
      const ui=resources[lang];
      const ok=await page.evaluate(({current,ui})=>{
        const el=id=>document.getElementById(id);
        return document.documentElement.scrollWidth<=innerWidth &&
          el('mobile').value===current && !el('alert').textContent &&
          document.querySelector('.play').ariaLabel===ui.play.replace('{take}',ui.selected) &&
          document.querySelector('.track input').ariaLabel===ui.seek.replace('{take}',ui.selected) &&
          el('source').open===false &&
          ![...document.querySelectorAll('#langs button,.nav button,.label,h2,.clock')].some(b=>b.offsetWidth && b.scrollWidth>b.offsetWidth+1);
      },{current,ui});
      assert(ok,lang+' incorrect mobile UI');
      await page.locator('#both').click();
      assert.equal(await page.locator('#both').textContent(),ui.stop);
      await page.locator('#both').click();
    }
    // Simulate failures after normal playback so no bad bytes enter the page.
    await page.evaluate(()=>{
      OfflineAudioContext.prototype.decodeAudioData=()=>Promise.reject(Error('test'));
      HTMLMediaElement.prototype.play=()=>Promise.reject(Error('test'));
    });
    for(const [index,lang] of languages.entries()){
      const ui=resources[lang];
      await page.locator('#langs button').nth(index).click();
      await page.waitForFunction(value=>document.getElementById('alert').textContent===value,ui.waveError);
      await page.locator('.play').first().click();
      assert.equal(await page.locator('#alert').textContent(),ui.playError);
      await page.evaluate(()=>document.querySelector('audio').dispatchEvent(new Event('error')));
      assert.equal(await page.locator('#alert').textContent(),ui.loadError);
    }
    assert.deepEqual(failures,[]);
    console.log(copyOnly?'Offline UI verified with test tones':'Verified offline listening and language changes');
  }finally{await browser.close();}
}

if(require.main===module){
  const preview=process.argv.includes('--preview');
  const copyOnly=process.argv.includes('--check-copy');
  if(preview||copyOnly||process.argv.includes('--check'))check(preview,copyOnly).catch(e=>{console.error(e.message.slice(0,300));process.exitCode=1;});
  else build();
}
