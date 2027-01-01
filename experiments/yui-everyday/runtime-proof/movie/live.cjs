'use strict';
// node live.cjs check (read only)   |   node live.cjs   |   node live.cjs publish
const fs = require('node:fs'), path = require('node:path'), assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { chromium } = require('playwright');
const { soundtrack } = require('../../score.cjs');
const { release, loadBanks } = require('../inputs.cjs');
const out = path.join(release,'clips/live.mp4');
const root = __dirname;
const production = path.resolve(root,'..');
const work = p => path.join(root,p);
const timeline = JSON.parse(fs.readFileSync(path.join(production,'timing.json'),'utf8'));
const {fps,nframes,duration,click,wheel,lines} = timeline;
const sr=48000;
const options = {cwd:root, windowsHide:true,maxBuffer:48*1024*1024};
function ff(args,data) {
  return execFileSync('ffmpeg',['-nostdin','-hide_banner','-loglevel','error','-y',...args],{...options,input:data});
}
const verify = file => JSON.parse(execFileSync('ffprobe',['-v','error','-show_streams','-of','json',file],options)).streams;
const source = path.join(production,'motion.mp4');
function reviewVoices() {
  // Older timing files included capture-machine paths. Resolve all inputs
  // here instead, retaining the original voice IDs and speaking times.
  const banks=loadBanks(),voices={};
  for(const line of lines) {
    const clip=banks[line.source]?.[line.id];
    assert(clip && clip.duration===line.duration && clip.text===line.text,
      'Voice and captured mouth timing disagree for #'+line.id);
    voices[line.id]=clip;
  }
  return voices;
}
function soundtrackForReview() {
  const voices=reviewVoices();
  const events=[
    [click,'sfx','tap'],
    ...lines.map(({at,id})=>[at,'say',id]),
    [19.04,'lean','in'],[20.33,'lean','pulse'],[21.12,'lean','release'],
    [wheel,'sfx','tick']
  ].sort((a,b)=>a[0]-b[0]);
  const n=sr*duration;
  const {out:mix,music}=soundtrack(7,n,events,voices);
  for(let i=0;i<mix.length;i++) mix[i]-=.24*music[i];
  assert.equal(mix.length,2*n);
  ff(['-f','f32le','-ar','48000','-ac','2','-i','pipe:0',
      '-af','alimiter=limit=0.61:attack=4:release=60:level=false:latency=true',
      '-c:a','pcm_s24le','mix.wav'],Buffer.from(mix.buffer));
}
async function lettering() {
  const browser=await chromium.launch({channel:'chromium',headless:true});
  try {
    const page=await browser.newPage({offline:true});
    const plates=await page.evaluate(async lines=>{
      const images=[];
      const family='"Noto Sans SC","Microsoft YaHei",sans-serif';
      function plate(w,h,draw) {
        const can=document.createElement('canvas');
        can.width=w;can.height=h;
        const ctx=can.getContext('2d');
        const text=(value,weight,size,color,x,y)=>{
          ctx.fillStyle=color;ctx.font=weight+' '+size+'px '+family;
          if(ctx.measureText(value).width+x>=w)throw Error('Plate too narrow');
          ctx.fillText(value,x,y);
        };
        draw(ctx,text);
        images.push(can.toDataURL('image/png').split(',')[1]);
      }
      const steps=['单击','给你让个位置','侧耳听','悄悄凑近','滚轮接手'];
      for(const [i,title] of steps.entries()){
        plate(344,126,(ctx,text)=>{
          text('0'+(i+1),650,24,'#397c98',5,32);
          for(let k=0;k<5;k++){
            const x=49+k*26;
            ctx.fillStyle=k===i?'#328caa':k<i?'#86b7c6':'#c1d4dc';
            ctx.beginPath();ctx.roundRect(x,21,20,4,2);ctx.fill();
          }
          text(title,630,44,'#233852',3,102);
        });
      }
      for(const line of lines)plate(344,60,(ctx,text)=>text('「'+line.text+'」',450,26,'#44657b',-6,36));
      plate(460,48,(ctx,text)=>text('普通聊天片段采用预先准备的合成对话',420,20,'#587386',4,32));
      return images;
    },lines);
    for(const [i,plate] of plates.entries())fs.writeFileSync(work('plate'+i+'.png'),Buffer.from(plate,'base64'));
  }finally{await browser.close();}
}
function render() {
  const [orig]=verify(source);
  assert.equal(+orig.nb_frames,nframes);
  assert.equal(+orig.duration,duration);
  const args=['-i',source,'-i','mix.wav'], filters=[];
  let index=0;
  function insert(start,stop,y,fade=.2){
    const i=index++, count=stop-start;
    args.push('-framerate',String(fps),'-i','plate'+i+'.png');
    const input=i===0?'0:v':'o'+(i-1);
    filters.push('['+(i+2)+':v]loop=loop=-1:size=1:start=0,trim=duration='+count+
      ',format=yuva420p,fade=t=in:st=0:d='+fade+':alpha=1,fade=t=out:st='+(count-fade)+
      ':d='+fade+':alpha=1,setpts=PTS+'+start+'/TB[p'+i+']');
    filters.push('['+input+'][p'+i+']overlay=x=98:y='+y+':eof_action=pass:repeatlast=0[o'+i+']');
  }
  const cuts=[0,5.48,12.45,18.36,24.58,duration];
  for(let i=0;i<5;i++)insert(cuts[i],cuts[i+1],338,.19);
  for(const {at,duration:len} of lines)insert(at-.08,at+len+.65,464,.15);
  insert(.06,duration,788,.26);
  ff([...args,'-filter_complex',filters.join(';'),'-map','[o9]','-map','1:a:0',
    '-c:v','libx264','-threads','6','-crf','15','-preset','fast','-pix_fmt','yuv420p',
    '-c:a','aac','-b:a','224k','-ar','48000','-ac','2','-movie_timescale','48000',
    '-map_metadata','-1','-movflags','+faststart','live.mp4']);
  const [v,a]=verify('live.mp4');
  assert.deepEqual([v.width,v.height,+v.duration,+v.nb_frames,v.r_frame_rate],[1600,900,duration,nframes,'30/1']);
  assert.deepEqual([a.codec_name,+a.sample_rate,a.channels,+a.duration],['aac',sr,2,duration]);
  console.log({frames:+v.nb_frames,duration:+v.duration,sampleRate:+a.sample_rate,channels:a.channels});
}
async function main() {
  if(![undefined,'check','--check','publish'].includes(process.argv[2]))
    throw Error('Usage: node movie/live.cjs [check|publish]');
  if(['check','--check'].includes(process.argv[2])){
    const voices=reviewVoices(),[original]=verify(source);
    assert.equal(+original.nb_frames,nframes);
    assert.equal(+original.duration,duration);
    assert.equal(typeof soundtrack,'function');
    console.log('OK',nframes,'frames,',Object.keys(voices).length,'recordings,',lines.length,'cues');
    return;
  }
  if(process.argv[2]==='publish'){
    fs.mkdirSync(path.dirname(out),{recursive:true});
    fs.copyFileSync(work('live.mp4'),out);
    assert(fs.readFileSync(out).equals(fs.readFileSync(work('live.mp4'))));
    return;
  }
  soundtrackForReview();
  await lettering();
  render();
}
main().catch(e=>{ console.error(e);process.exitCode=1; });
