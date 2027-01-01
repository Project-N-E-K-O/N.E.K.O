'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {spawn,execFileSync}=require('node:child_process');
const {pipeline}=require('node:stream/promises');
const {once}=require('node:events');

async function screencast(page){
  const cdp=await page.context().newCDPSession(page);
  const images=[];
  cdp.on('Page.screencastFrame', ({sessionId,metadata,data})=>{
    cdp.send('Page.screencastFrameAck',{sessionId}).catch(()=>{});
    if(Number.isFinite(metadata.timestamp))images.push({epoch:metadata.timestamp*1000,jpeg:Buffer.from(data,'base64')});
  });
  await cdp.send('Page.startScreencast',{format:'jpeg',quality:90,everyNthFrame:1,maxWidth:1600,maxHeight:900});
  return async()=>{
    // A guided subwindow can be closed by its own real Back button.
    if(!page.isClosed()){
      await cdp.send('Page.stopScreencast').catch(e=>{if(!page.isClosed())throw e;});
      await cdp.detach().catch(e=>{if(!page.isClosed())throw e;});
    }
    assert(images.length>1,'No timestamped browser frames');
    return images.sort((a,b)=>a.epoch-b.epoch);
  };
}
function wav(pcm,rate){
  const h=Buffer.alloc(44);
  h.write('RIFF');h.writeUInt32LE(pcm.length+36,4);h.write('WAVEfmt ',8);
  h.writeUInt32LE(16,16);h.writeUInt16LE(1,20);h.writeUInt16LE(1,22);
  h.writeUInt32LE(rate,24);h.writeUInt32LE(rate*2,28);h.writeUInt16LE(2,32);h.writeUInt16LE(16,34);
  h.write('data',36);h.writeUInt32LE(pcm.length,40);
  return Buffer.concat([h,pcm]);
}
async function encode(out,images,trace,fps){
  const start=images[0].epoch,end=images.at(-1).epoch;
  const duration=(end-start)/1000, count=Math.round(fps*duration);
  assert(count>fps && duration<900,'Invalid screencast duration');
  const {sampleRate,events,frames,timeOrigin}=trace;
  const offset=start-timeOrigin;
  assert(Math.abs(offset-frames[0].ms)<3000,'Mismatched browser and compositor clocks');
  const raw=Buffer.from(trace.audio,'base64');
  delete trace.audio;
  const shift=Math.round((trace.audioAt-offset)*sampleRate/1000);
  const pcm=Buffer.alloc(2*Math.round(count*sampleRate/fps));
  assert(shift*2<pcm.length && -shift*2<raw.length,'Audio outside the screencast');
  raw.copy(pcm,Math.max(0,shift*2),Math.max(0,-shift*2));
  const sound=path.join(out,'assistant.wav');
  fs.writeFileSync(sound,wav(pcm,sampleRate));
  const audible=[];
  const step=Math.round(sampleRate/100);
  for(let i=0;i+step<=pcm.length/2;i+=step){
    let energy=0;
    for(let j=0;j<step;j++)energy+=(pcm.readInt16LE(2*(i+j))/32768)**2;
    if(energy/step>0.000004)audible.push(i*1000/sampleRate);
  }
  const stamps=images.map(i=>i.epoch-start);
  const total=48000*count/fps;
  trace.capture={width:1600,height:900,fps,frameCount:count,realFrames:images.length,
    captureFps:+(images.length/duration).toFixed(2),duration:count/fps,offset,
    firstAudioMs:audible[0],lastAudioMs:audible.at(-1),audioFrames:total,
    maxCaptureGapMs:stamps.reduce((mx,t,i)=>Math.max(mx,t-(stamps[i-1]||0)),0)};
  for(const entry of [...events,...frames])entry.atMs=Math.round((entry.ms-offset)*1000)/1000;
  trace.imageTimesMs=stamps;
  const entries=events.filter(e=>e.type==='enter');
  trace.turns=entries.map((enter,i)=>{
    const end=entries[i+1]?.atMs??count*1000/fps;
    const within=t=>t>=enter.atMs && t<end;
    const batch=events.filter(e=>within(e.atMs));
    const speech=batch.find(e=>e.type==='speech-start');
    const at=speech?.atMs??enter.atMs;
    const stop=batch.findLast(e=>e.type==='speech-end')?.atMs??end;
    const active=frames.filter(f=>f.atMs>=at && f.atMs<end);
    const max=fn=>active.reduce((m,f)=>Math.max(m,fn(f)),0);
    const actual=audible.find(t=>t>=at-30 && t<stop+60);
    const lip=active.find(f=>f.params[0]>.08)?.atMs;
    return {requestId:trace.wire.sent[i]?.requestId,turnId:batch.find(e=>e.type==='turn-start')?.turnId,
      origins:[...new Set(batch.filter(e=>e.type==='text-delta').map(e=>e.origin))],
      submitMs:enter.atMs,speechMs:speech?.atMs,endMs:stop,firstAudioMs:actual,firstMouthMs:lip,
      mouthMinusAudioMs:lip!=null&&actual!=null?Math.round(lip-actual):null,
      peakMouth:max(f=>f.params[0]),peakScale:max(f=>f.projection[0]),
      maxAbsDx:max(f=>Math.abs(f.projection[1])),maxAbsDy:max(f=>Math.abs(f.projection[2])),
      speechCaptureFps:speech && stop>at?Math.round(stamps.filter(t=>t>=at && t<stop).length*1000/(stop-at)):null};
  });
  // Keep original compositor timing: hold the most recent real image on
  // the CFR grid. Never synthesize motion, or speed up a slower machine.
  async function* video(){
    let j=0;
    for(let i=0;i<count;i++){
      while(j+1<images.length && stamps[j+1]<=i*1000/fps)++j;
      yield images[j].jpeg;
    }
  }
  const file=path.join(out,'chat.mp4');
  const proc=spawn('ffmpeg',['-nostdin','-v','error','-n','-f','image2pipe','-framerate',String(fps),
    '-c:v','mjpeg','-i','pipe:0','-i',sound,'-map','0:v:0','-map','1:a:0',
    '-vf','scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p',
    '-color_range','tv','-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709',
    '-c:v','libx264','-crf','15','-threads','6','-preset','veryfast','-c:a','aac','-b:a','192k','-ar','48000','-ac','2',
    '-video_track_timescale','48000','-movie_timescale','48000','-movflags','+faststart',file],
    {stdio:['pipe','ignore','inherit'],windowsHide:true});
  const complete=once(proc,'close');
  try {await pipeline(video(),proc.stdin);const [code]=await complete;assert.equal(code,0,'ffmpeg failed');}
  catch(e){if(proc.exitCode===null)proc.kill();await complete.catch(()=>{});throw e;}
  const {streams:[v,a]}=JSON.parse(execFileSync('ffprobe',['-v','error','-show_streams','-of','json',file],{windowsHide:true}));
  assert.deepEqual([v.width,v.height,+v.nb_frames,v.start_pts,v.time_base,v.duration_ts],[1600,900,count,0,'1/48000',total]);
  assert.deepEqual([a.start_pts,a.time_base,a.duration_ts],[0,'1/48000',total]);
  if(events.some(e=>e.type==='speech-start'))assert(audible.length>5,'Silent assistant track');
}
module.exports={screencast,encode};
