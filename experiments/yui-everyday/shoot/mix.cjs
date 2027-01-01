'use strict';

// node shoot/mix.cjs zh-CN a    (or b, meet, daily)
// The recorder's event times are on the same clock as the unedited H.264.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { soundtrack } = require('../score.cjs');
const {films}=require('../gallery/program.cjs');
const rainTiming=require('../theater/rain-timing.js');
const { thunder } = require('../shelter-audio.js');
const home=require('../paths.cjs').home;
const release = path.join(home,'release');
const rate = 48000;
const sample = t => Math.round(t * rate);
const tau = 2*Math.PI;
const opts = { windowsHide:true, maxBuffer:96*1024*1024 };
const read = file => fs.readFileSync(file,'utf8').replace(/^\uFEFF/,'');
function bankOf(lang) {
  assert(['en','es','pt','ru','ja','ko','zh-TW','zh-CN'].includes(lang),'Unsupported language');
  const src = read(path.join(release,'voices',lang+'.js'));
  const key = 'window.YuiTakes['+JSON.stringify(lang)+']=';
  const start = src.indexOf(key);
  assert(start >= 0,'Missing voice pack for '+lang);
  return JSON.parse(src.slice(start+key.length).trim().replace(/;$/,'')).bank;
}
function inspect(file) {
  const {streams} = JSON.parse(execFileSync('ffprobe',['-v','error','-show_streams','-of','json',file],opts));
  const v=streams.find(s=>s.codec_type==='video'), a=streams.find(s=>s.codec_type==='audio');
  assert(v?.codec_name==='h264' && v.start_pts===0,'Expected a zero-based H.264 source');
  const [num,den] = v.time_base.split('/').map(Number);
  const [fps,unit] = v.avg_frame_rate.split('/').map(Number);
  const n = Math.round(v.duration_ts*num*rate/den);
  assert(n>0 && n===Math.round(v.nb_frames*unit*rate/fps),'Incomplete motion stream');
  return {n,frames:+v.nb_frames,a};
}
function verifyEvents(events,n,bank) {
  const sorted = events.slice().sort((a,b)=>a[0]-b[0]);
  const lines = [];
  let end = 0;
  for(const [t,type,key] of sorted){
    assert(Number.isFinite(t) && t>=0,'Bad event time');
    if(type==='stop'){end=0;continue;}
    if(type!=='say') continue;
    const clip=bank[key];
    assert(clip?.src?.startsWith('data:audio/mpeg;base64,') && clip.duration>0,'Missing take '+key);
    assert(sample(t)>=end-1,'Overlapping voice at '+key);
    end=sample(t)+sample(clip.duration);
    assert(end<=n+1,'Truncated take '+key);
    lines.push({id:+key,t,end:end/rate});
  }
  assert(lines.length,'Empty voice track');
  return {lines,sorted};
}
const fade = x => .5-.5*Math.cos(Math.PI*Math.max(0,Math.min(1,x)));
// The recorder supplies a landing for each bounce and the moment the tag
// touches the cushion. All sounds are generated locally and repeat exactly.
function foley(kind,n,events,lines) {
  const beats=events.filter(([t,type])=>type==='beat' && sample(t)<n);
  const mark=name=>beats.find(([,,key])=>key===name)?.[0];
  const bed=new Float32Array(2*n);
  let seed=1620;
  const rand=()=>((seed=Math.imul(1664525,seed)+1013904223>>>0)/4294967296);
  const add=(when,length,pan,level,generate)=>{
    const from=sample(when), to=Math.min(n,from+sample(length));
    const l=level*Math.cos(Math.PI*(pan+1)*.25),r=level*Math.sin(Math.PI*(pan+1)*.25);
    for(let i=Math.max(0,from);i<to;i++){
      const x=generate((i-from)/rate)*fade((to-1-i)/640);
      bed[2*i]+=l*x;
      bed[2*i+1]+=r*x;
    }
  };
  // Damped cloth and air. Each surface gets a fresh noise stream.
  const air=(lo,hi)=>{
    const a=1-Math.exp(-tau*hi/rate), b=1-Math.exp(-tau*lo/rate);
    let top=0,mid=0,bass=0;
    return ()=>{
      top+=a*(2*rand()-1-top);
      mid+=a*(top-mid);
      bass+=b*(mid-bass);
      return mid-bass;
    };
  };
  const brush=(at,duration,pan,gain,low,high)=>{
    const rub=air(low,high);
    add(at,duration,pan,gain,t=>rub()*Math.sin(Math.PI*t/duration)**2);
  };
  const press=(at,pan,gain,hz)=>{
    add(at,.24,pan,gain,t=>{
      const a=tau*(hz*t+.92*(1-Math.exp(-44*t)));
      return fade(t/.009)*Math.exp(-23*t)*(Math.sin(a)+.35*Math.sin(2.13*a));
    });
  };
  if(kind==='meet') {
    let last=-Infinity;
    for(const [at,,key] of beats){
      if(key==='squish'){
        // Lower, heavier first landing, a smaller and faster rebound.
        const echo=at-last<1;
        const gain=echo ? .68 : 1;
        const pan=echo ? .24 : .16;
        brush(at-.045,.20,pan,.19*gain,154,1450);
        press(at,pan,.061*gain,echo?139:112);
        brush(at+.063,.19,pan+.04,.10*gain,340,1850);
        last=at;
      } else if(key==='nameplate'){
        brush(at-.092,.16,-.18,.105,590,3250);
        press(at,-.14,.025,192);
        // Thumb strokes the sewn edge flat.
        brush(at+.047,.21,-.09,.115,360,2220);
        brush(at+.147,.11,-.05,.051,910,2860);
      }
    }
    const lastLine=lines.at(-1);
    return {bed,quiet:mark('home')??lastLine.t,resume:lastLine.end+.54};
  }

  const start=mark('rain'), stop=mark('stop-rain');
  const thunderAt=mark('thunder');
  if(kind==='b' && thunderAt!=null) {
    thunder((delay,...args)=>add(thunderAt+delay,...args),air);
  }
  // End the rain before Yui imitates the droplets.
  if(start!=null && stop>start) {
    const span=stop-start;
    const weather=t=>fade(t/.20)*fade((span-t)/.23);
    for(const side of [-1,1]){
      const street=air(260,4100), breeze=air(92,560);
      add(start,span,side*.78,1,t=>{
        const drift=.76+.32*Math.sin(.89*t+side)+.12*Math.sin(1.63*t);
        return weather(t)*(.020*street()+.077*drift*breeze());
      });
    }
    // Individual soft impacts under the eaves, spread around the voice.
    for(let t=0;t<span;t+=.004+.022*rand()){
      const depth=rand()**3, pan=(rand()<.5?-1:1)*(.28+.61*rand());
      const f=370+760*rand(), grit=air(475,3100+2700*rand());
      const decay=32+49*rand();
      add(start+t,Math.min(.115,span-t),pan,(.012+.041*depth)*weather(t),s=>
        Math.exp(-decay*s)*(1-Math.exp(-1880*s))*
        (grit()+.24*Math.sin(tau*f*s)*Math.exp(-78*s)));
    }
  }
  return {bed,quiet:mark('home')??Infinity,resume:mark('teach')??Infinity,
    stop:stop??Infinity};
}
const themes={a:16,b:16,meet:1,daily:7};
function mix(kind,n,events,bank,lang) {
  assert(Object.hasOwn(films,kind),'Unknown rehearsal '+kind);
  const {lines,sorted} = verifyEvents(events,n,bank);
  if(kind==='a'||kind==='b'){
    assert.deepEqual(lines.map(line=>line.id),films[kind],kind+' dialogue order');
    assert(!sorted.some(e=>e[1]==='lean'),'Unexpected proximity cue in '+kind);
    const [scene,aside,lesson]=lines.slice(-3);
    // The voice files already include a breath and a short lead-in. Only
    // the remaining part of the 2.3 s pause belongs on the recording clock.
    const gap=aside.t-scene.end;
    const expected=rainTiming(lang).gap;
    assert(Math.abs(gap-expected)<=(lang?1/30+.001:.06),'Unexpected pause before 1511: '+gap);
    const home=sorted.find(([,type,id])=>type==='beat'&&id==='home')?.[0];
    const teach=sorted.find(([,type,id])=>type==='beat'&&id==='teach')?.[0];
    assert(scene.t<=home && home<scene.end && aside.end<=teach && teach<lesson.t,
      'Expected quiet from late 1510 through 1511 and the invitation');
    assert.deepEqual(sorted.filter(e=>e[1]==='guide'),[[teach,'guide','open']]);
    assert(!sorted.some(([t,type])=>home<=t && t<teach && ['sfx','music','stop'].includes(type)),
      'Unexpected sound cue during the quiet ending');
  }
  // Meet recalls the day-one guitar greeting. Both paths through the rain
  // use the same sparse piano theme and the previous daily reel is unchanged.
  const {out,music}=soundtrack(themes[kind],n,sorted,bank);
  if(kind==='daily'){
    for(let j=0;j<out.length;j++)out[j]-=.24*music[j];
    return out;
  }
  const {bed,quiet,resume,stop}=foley(kind,n,sorted,lines);
  const meet=kind==='meet';
  let index=0;
  for(let i=0;i<n;i++){
    const t=i/rate;
    while(index<lines.length-1 && t>=lines[index].end+.25)index++;
    const line=lines[index];
    const talking=fade((t-line.t+.17)/.17)*fade((line.end+.25-t)/.25);
    const ambience=(1-.34*talking)*fade((n-1-i)/(.12*rate));
    // Leave 1511 and the invitation unaccompanied until the guide opens.
    let gain;
    if(meet){
      gain=.70*(1-fade((t-quiet+.93)/.91)*(1-fade((t-resume)/.78)));
    }else{
      const piano=.58-.28*fade((t-stop+.1)/.78);
      gain=piano*(1-fade((t-quiet+.65)/.65))+.56*fade((t-resume)/.78);
    }
    for(let j=2*i;j<2*i+2;j++){
      out[j]+=bed[j]*ambience-music[j]*(1-gain);
    }
  }
  return out;
}
function main(lang,kind) {
  assert(Object.hasOwn(films,kind),`Usage: node shoot/mix.cjs zh-CN ${Object.keys(films).join('|')}`);
  const bank=bankOf(lang);
  const key=lang+'-'+kind;
  const folder=path.join(home,'renders',key);
  const input=path.join(folder,'motion.mp4');
  const {n,frames}=inspect(input);
  const events=JSON.parse(read(path.join(folder,'events.json')));
  const out=mix(kind,n,events,bank,lang);
  const target=path.join(release,'clips',key+'.mp4');
  fs.mkdirSync(path.dirname(target),{recursive:true});
  const staged=target+'.'+process.pid+'.mp4';
  try {
    execFileSync('ffmpeg',['-nostdin','-v','error','-y','-i',input,
      '-f','f32le','-ar',String(rate),'-ac','2','-i','pipe:0',
      '-map','0:v:0','-map','1:a:0','-c:v','copy','-c:a','aac','-b:a','224k',
      '-af','alimiter=limit=0.555:attack=4:release=60:level=false:latency=true',
      '-video_track_timescale','48000','-movie_timescale','48000','-movflags','+faststart',staged],
      {...opts,input:Buffer.from(out.buffer,out.byteOffset,out.byteLength)});
    const result=inspect(staged), a=result.a;
    assert(result.frames===frames && result.n===n,'Video frame count changed');
    assert(a.codec_name==='aac' && a.start_pts===0 && a.channels===2 && +a.sample_rate===rate &&
      a.time_base==='1/48000' && a.duration_ts===n,'Unexpected audio format or sync');
    fs.renameSync(staged,target);
  } finally {fs.rmSync(staged,{force:true});}
  console.log(key,frames+' frames',(n/rate).toFixed(3)+'s',events.filter(e=>e[1]==='say').length+' lines');
}
module.exports={main,mix,inspect,bankOf};
if(require.main===module)main(...process.argv.slice(2));
