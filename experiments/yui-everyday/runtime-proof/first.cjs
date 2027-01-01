'use strict';
// node first.cjs [record|--check] [zh-CN en ...]   Default: all eight locales.
const { chromium } = require('playwright');
const { execFileSync, spawn } = require('node:child_process');
const { once } = require('node:events');
const { pipeline } = require('node:stream/promises');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { open, opts } = require('./proof.cjs');
const { release } = require('../paths.cjs');
const captions = require('./first-copy.cjs');
const fps = 30, frames = 306;
const cues = [
  { frame: 21, action: 'invite', key: 'A' },
  { frame: 180, action: 'cushion', key: 'B' }
];
const icebreaker=path.resolve(__dirname,'../../../static/tutorial/icebreaker');
const day=require(path.join(icebreaker,'icebreaker_scripts.json')).days['1'];
const prompt=day.nodes[day.root];
function content(lang) {
  const texts=require(path.join(icebreaker,'locales',lang+'.json'));
  const labels=cues.map(({key})=>{
    const option=prompt.options.find(x=>x.id===key);
    assert.equal(option.next,'1'+key);
    assert(texts[option.labelKey]?.trim(),'Missing choice '+lang+' '+key);
    return texts[option.labelKey];
  });
  const copy={lang,labels,...captions[lang]};
  if(!['zh-CN','zh-TW','ja'].includes(lang))
    assert(!/\p{Script=Han}/u.test(JSON.stringify(copy)),'Unexpected Chinese caption in '+lang);
  return copy;
}
async function prepare({copy,cues}) {
  const html=document.documentElement;
  html.lang=copy.lang;
  html.style.height='100%';
  html.style.background='radial-gradient(ellipse at 70% 38%,#fffaf6 5%,#faf5f2 37%,#e7f3fc 100%)';
  document.body.style.background='transparent';
  const host=document.getElementById('host');
  const rules=document.createElement('style');
  rules.textContent=[
    '#host{color:#213a52;font-family:"Segoe UI",Arial,sans-serif;line-height:1.32}',
    '#host:lang(zh-CN){font-family:"Noto Sans SC","Microsoft YaHei",sans-serif}',
    '#host:lang(zh-TW){font-family:"Noto Sans TC","Microsoft JhengHei",sans-serif}',
    '#host:lang(ja){font-family:"Noto Sans JP",Meiryo,sans-serif;line-break:strict}',
    '#host:lang(ko){font-family:"Noto Sans KR","Malgun Gothic",sans-serif;word-break:keep-all}',
    '#host>div{position:absolute;left:98px;width:528px;text-wrap:balance}',
    '#host .title{top:177px;color:#397c98;font-weight:600;font-size:25px;letter-spacing:.02em}',
    '#host .choose{top:290px;font-weight:650;font-size:27px;color:#237a98;display:flex;gap:14px;align-items:center}',
    '#host .choose:before{content:"";width:36px;height:5px;border-radius:4px;background:#3a94ac}',
    '#host .quote{top:348px;font-size:43px;font-weight:650;letter-spacing:-.016em;line-height:1.33}',
    '#host .quote:lang(zh),#host .quote:lang(ja){white-space:pre}',
    '#host .result{font-size:27px;font-weight:500;color:#397185}',
    '#host .result:lang(ja){white-space:pre-line}',
    '#host .note{top:695px;width:464px;line-height:1.5;font-size:22px;color:#486175}',
    '#host .note:before{content:"";display:block;height:1px;margin-bottom:17px;width:86px;background:#91b6c8}'
  ].join('\n');
  document.head.appendChild(rules);
  function add(cls,value){
    const el=document.createElement('div');
    el.className=cls;
    el.textContent=value;
    host.appendChild(el);
    return el;
  }
  const title=add('title',copy.title),note=add('note',copy.note);
  function label(i){
    const text=copy.labels[i];
    if(copy.lang.startsWith('zh-'))return text.replaceAll('，','，\n');
    if(copy.lang==='ja')return text.replace(/(。|、|引っかいたら)(?=.)/gu,'$1\n');
    return text;
  }
  const blocks=cues.map((q,i)=>({
    select:add('choose',copy.choose[i]),
    // Keep each CJK clause together, especially the two characters for sofa.
    quote:add('quote',label(i)),
    result:add('result',copy.lang==='ja' ? copy.reaction[i].replace(/。(?=.)/gu,'。\n') : copy.reaction[i])
  }));
  await document.fonts.ready;
  function fit(el,bottom,minSize){
    let size=parseFloat(getComputedStyle(el).fontSize);
    while((el.scrollWidth>el.clientWidth || el.getBoundingClientRect().bottom>bottom) && size>minSize){
      el.style.fontSize=--size+'px';
    }
    const rect=el.getBoundingClientRect();
    if(el.scrollWidth>el.clientWidth || rect.bottom>bottom)throw Error('Subtitle overflow '+copy.lang+' '+el.className);
    return {size,y:rect.top,end:rect.bottom};
  }
  const metrics=[fit(title,254,22),fit(note,854,20)];
  for(const block of blocks){
    fit(block.select,339,22);
    const quote=fit(block.quote,524,34);
    metrics.push(quote);
    block.result.style.top=(quote.end+26)+'px';
    fit(block.result,634,24);
  }
  const smooth=x=>(x=Math.min(1,Math.max(0,x)),x*x*(3-2*x));
  window.firstFrame=n=>{
    const state=proof.tick(n/30,0);
    const cue=cues.find(c=>c.frame===n);
    const accepted=cue ? NekoFaceBridge.playIcebreakerReaction(cue.action,()=>true,'first-'+cue.key) : null;
    const opacity=[1-smooth((n-140)/12),smooth((n-152)/12)];
    blocks.forEach((b,i)=>{
      for(const el of Object.values(b)){
        el.style.opacity=opacity[i];
        el.style.transform='translateY('+((1-opacity[i])*7)+'px)';
      }
    });
    return {state,accepted};
  };
  return metrics;
}

async function* play(host,lang,record) {
  const {page}=host;
  assert(host.initial.held && host.initial.daily && host.initial.projection);
  assert(cues[1].frame-cues[0].frame>5*fps);
  const metrics=await page.evaluate(prepare,{copy:content(lang),cues});
  const capture=record && await page.context().newCDPSession(page);
  const states=[];
  for(let n=0;n<frames;n++){
    const {state,accepted}=await page.evaluate(n=>firstFrame(n),n);
    if(cues.some(c=>c.frame===n))assert.equal(accepted,true,'Gesture refused at frame '+n);
    assert.deepEqual(state.saved,host.initial.original);
    assert(state.held && state.face!=='speaking');
    states.push(state);
    if(record){
      const {data}=await capture.send('Page.captureScreenshot',{format:'png',fromSurface:true,optimizeForSpeed:true});
      yield Buffer.from(data,'base64');
    }
  }
  const y=n=>states[n].eyes.y;
  assert(states[60].view.scale>1.04 && y(60)<y(20)-10,'No visible approach');
  assert(y(192)-y(198)>12 && y(209)-y(216)>12,'Missing seated rebound');
  for(const n of [0,135,179,275,305])assert.deepEqual(states[n].view,{scale:1,dx:0,dy:0});
  assert.deepEqual(await page.evaluate(()=>window.events),[]);
  assert.deepEqual(host.errors,[]);
  assert.deepEqual(host.requests,[]);
  console.log(lang,'sizes',metrics.map(x=>x.size),'dip/rebound',[192,198,209,216].map(n=>Math.round(y(n))));
}

async function encode(lang, source) {
  const output = path.join(release,'clips',lang+'-first.mp4');
  fs.mkdirSync(path.dirname(output),{recursive:true});
  const temp = path.join(path.dirname(output), '.'+lang+'-first-'+process.pid+'.mp4');
  const proc=spawn('ffmpeg',[
    '-nostdin','-hide_banner','-v','error','-y','-f','image2pipe','-framerate',String(fps),'-c:v','png','-i','pipe:0',
    '-an','-vf','scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p',
    '-c:v','libx264','-crf','14','-preset','veryfast','-threads','3','-color_range','tv',
    '-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709',
    '-video_track_timescale','48000','-movie_timescale','48000','-movflags','+faststart',temp
  ],{stdio:['pipe','ignore','inherit'],windowsHide:true});
  const done=once(proc,'close');
  try {
    await pipeline(source,proc.stdin);
    const [code]=await done;assert.equal(code,0);
    const {streams}=JSON.parse(execFileSync('ffprobe',['-v','error','-show_streams','-of','json',temp],
      {encoding:'utf8',windowsHide:true}));
    assert.equal(streams.length,1,'Expected a silent clip');
    const [v]=streams;
    assert.deepEqual([v.codec_name,v.width,v.height,v.r_frame_rate,+v.duration,+v.nb_frames],
      ['h264',1600,900,'30/1',frames/fps,frames]);
    fs.renameSync(temp,output);
    console.log('OK '+lang+'-first.mp4',frames,'frames,',frames/fps,'s, silent');
  } catch(e) {
    if(proc.exitCode===null)proc.kill();
    await done.catch(()=>{});
    fs.rmSync(temp,{force:true});
    throw e;
  }
}

(async()=>{
  const mode=process.argv[2]||'record';
  assert(['record','check','--check'].includes(mode),'Usage: node first.cjs [record|--check] [zh-CN en ...]');
  const requested=process.argv.slice(3);
  const queue=requested.length?[...new Set(requested)]:Object.keys(captions);
  assert(queue.every(lang=>Object.hasOwn(captions,lang)),'Unexpected language');
  const browser=await chromium.launch(opts);
  async function worker(){
    while(queue.length){
      const lang=queue.shift();
      const host=await open(browser,{seed:42,resolution:1.25});
      try{
        const source=play(host,lang,mode==='record');
        if(mode==='record')await encode(lang,source);else for await(const _ of source)void _;
      } finally {await host.close();}
    }
  }
  try{
    const done=await Promise.allSettled(Array.from({length:Math.min(3,queue.length)},()=>worker()));
    for(const r of done)if(r.status==='rejected')throw r.reason;
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
