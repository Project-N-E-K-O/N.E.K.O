'use strict';

// Node + local FFmpeg. Only the new epilogue is transcoded. The original
// 14-day release and the approved alternate ending are read-only inputs.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const {checkTimeline,checkRoute} = require('./capture.cjs');
const dir = require('../paths.cjs').home;
const restored = path.join(dir,'NEKO-days-01-14-restored.mp4');
const base = process.env.YUI_ORIGINAL_FILM || (fs.existsSync(restored)?restored:path.join(dir,'original','NEKO-days-01-14.mp4'));
// This particular early master still contains the retired address on the D7
// photo card. Changing its UI source does not update the recorded pixels.
async function earlyMaster(file) {
  if(fs.statSync(file).size!==751465261)return false;
  const digest=require('node:crypto').createHash('sha256');
  for await(const block of fs.createReadStream(file))digest.update(block);
  return digest.digest('hex')==='3a5de6e4b1daca3ae7d5e99d7adfd6d14a7b675ddb07e21141149632be2a59ef';
}
const ending = path.join(dir, 'release/clips/zh-CN-b.mp4');
const output = path.join(dir, 'NEKO-days-01-15.mp4');
const rate = 48000, step = 1600, aac = 1024;
const options = { windowsHide: true, maxBuffer: 64 * 1024 * 1024 };
function ff(args) {
  return execFileSync('ffmpeg', ['-nostdin','-v','error','-xerror','-n',...args], options);
}
function probe(file, args) {
  return JSON.parse(execFileSync('ffprobe', ['-v','error',...args,'-of','json',file],options));
}
function info(file) {
  const {streams,chapters}=probe(file,['-show_streams','-show_chapters','-show_data_hash','sha256']);
  const [v,a]=streams;
  assert(v.codec_name==='h264' && v.width===1600 && v.height===900 && v.pix_fmt==='yuv420p');
  assert(v.time_base==='1/48000' && v.avg_frame_rate==='30/1' && v.start_pts===0);
  assert.equal(v.duration_ts,+v.nb_frames * step);
  assert(a.codec_name==='aac' && a.profile==='LC' && a.channels===2 && +a.sample_rate===rate);
  assert(a.time_base==='1/48000' && a.start_pts===0);
  return {v,a,chapters,n:v.duration_ts};
}
function getPackets(file) {
  const text=execFileSync('ffprobe',['-v','error','-show_packets','-show_entries',
    'packet=stream_index,pts,dts,duration,flags,data_hash','-show_data_hash','sha256',
    '-of','compact=p=0:nk=0',file],options).toString();
  const groups=[[],[]];
  // The leading AAC sample can carry side data with an extra line break.
  for(const row of text.replace(/\r?\n\|?data_hash=/g,'|data_hash=').split(/\r?\n/)) {
    if(!row.startsWith('stream_index='))continue;
    const fields=Object.fromEntries(row.split('|').map(q=>q.split('=')));
    const dest=groups[+fields.stream_index];
    if(!dest)continue;
    assert(fields.data_hash?.startsWith('SHA256:'),row);
    dest.push({p:+fields.pts,d:+fields.dts,n:+fields.duration,h:fields.data_hash,k:fields.flags.startsWith('K')});
  }
  return groups;
}
function check(file,tail,b,append,list,seam) {
  const result=info(file);
  assert.equal(result.n,b.n+append.n);
  assert.equal(result.a.duration_ts,result.n);
  assert.equal(result.v.extradata_hash,b.v.extradata_hash);
  assert.equal(result.a.extradata_hash,b.a.extradata_hash);
  if(result.chapters[0]?.time_base!=='1/48000')console.log('investigate',probe(file,['-show_entries','stream=id,codec_type,nb_frames,duration_ts,time_base,start_time']),result.chapters[0]);
  assert.equal(result.chapters.length,list.length);
  for(const [i,c] of result.chapters.entries()) {
    assert.equal(c.time_base,'1/48000');
    assert.deepEqual([c.start,c.end,c.tags.title],list[i]);
  }
  const [ov,oa]=getPackets(base),[tv,ta]=getPackets(tail),[fv,fa]=getPackets(file);
  assert.equal(ov.length,+b.v.nb_frames);
  assert.equal(oa.length,+b.a.nb_frames);
  assert.equal(fv.length,ov.length+tv.length);
  assert.equal(fa.length,oa.length+ta.length-1);
  for(const [i,v] of fv.entries()){
    const old=i<ov.length;
    const s=old?ov[i]:tv[i-ov.length];
    const off=old?0:b.n;
    assert.equal(v.h,s.h,'video payload '+i);
    assert.equal(v.d,s.d+off,'video DTS '+i);
    assert.equal(v.p,s.p+off,'video PTS '+i);
    assert.equal(v.n,step);
    assert(v.p%step===0 && v.p>=0 && v.p<result.n);
    if(i)assert.equal(v.d-fv[i-1].d,step);
  }
  assert.equal(new Set(fv.map(v=>v.p)).size,fv.length);
  for(const c of list)assert(fv.some(v=>v.k&&v.p===c[0]),'Missing chapter keyframe at '+c[0]);
  for(const [i,v] of fa.entries()){
    const old=i<oa.length;
    const s=old?oa[i]:ta[1+i-oa.length];
    const off=old?0:b.n+seam;
    assert.equal(v.h,s.h,'audio payload '+i);
    assert.equal(v.d,s.d+off,'audio DTS '+i);
    assert.equal(v.p,s.p+off,'audio PTS '+i);
    if(i)assert.equal(v.d-fa[i-1].d,aac);
    assert.equal(v.n,Math.min(aac,result.n-v.p),'audio duration '+i);
  }
  assert.equal(fa[0].p,-aac);
  assert.equal(fa.at(-1).p+fa.at(-1).n,result.n);
  // Decode all frames, so an incompatible SPS/PPS or a corrupt sample fails before publish.
  ff(['-i',file,'-map','0:v','-map','0:a','-f','null','-']);
  console.log('Verified',fv.length,'frames,',fa.length,'audio packets,',list.length,'chapters,',result.n/rate,'s');
  console.log('Original payloads preserved:',ov.length,'video and',oa.length,'audio');
}
function sourceReady() {
  const s=fs.statSync(ending);
  assert(s.size>0,'Empty zh-CN-b.mp4');
  const read=name=>JSON.parse(fs.readFileSync(path.join(dir,'renders/zh-CN-b',name+'.json'),'utf8'));
  const states=read('states');
  checkTimeline(states);
  checkRoute('b',states,read('events'),'zh-CN');
  return [s.mtimeMs,s.size,states.length];
}
async function main() {
  assert(!(await earlyMaster(base)),'Run restore-photo.cjs first and select the revised D7 cut in YUI_ORIGINAL_FILM');
  assert(!fs.existsSync(output),'Output already exists');
  const stamp=sourceReady();
  const b=info(base),copy=info(ending);
  assert.equal(b.n,b.a.duration_ts);
  assert.equal(copy.n,copy.a.duration_ts);
  assert.equal(stamp[2],+copy.v.nb_frames);
  assert.equal(b.chapters.length,14);
  const chapters=b.chapters.map(({start,end,tags,time_base},i)=>{
    assert.equal(time_base,'1/48000');
    assert(tags.title.startsWith('第 '+(i+1)+' 天 · '));
    assert.equal(start,i?b.chapters[i-1].end:0);
    return [start,end,tags.title];
  });
  assert.equal(chapters.at(-1)[1],b.n);
  const title=require('../locales/zh-CN.json').ui.title;
  chapters.push([b.n,b.n+copy.n,'第 15 天 · '+title]);

  // The original track ends partway through its last encoded AAC frame.
  // Keep that frame and compensate its padding ONLY in the silent head of B.
  const seam=(aac-b.n%aac)%aac;
  if(seam){
    const head=ff(['-i',ending,'-vn','-af','atrim=end_sample='+seam,'-f','f32le','pipe:1']);
    assert.equal(head.length,seam*8);
    assert(!head.some(Boolean),'Intro must begin with silence');
  }
  const tmp=fs.mkdtempSync(path.join(dir,'.join15-'));
  const part=path.join(tmp,'epilogue.mp4'),draft=path.join(tmp,'running.mp4');
  const meta=path.join(tmp,'chapters.ffmeta');
  const lists=[];
  try {
    ff(['-i',ending,'-map','0:v:0','-map','0:a:0','-map_chapters','-1',
      '-vf','settb=1/30,setsar=1','-c:v','h264_nvenc','-preset','p6','-tune','hq','-rc','vbr',
      '-cq','11','-b:v','0','-spatial-aq','1','-aq-strength','5','-pix_fmt','yuv420p',
      '-color_range','tv','-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709',
      '-af','atrim=start_sample='+seam+':end_sample='+copy.n+',asetpts=PTS-STARTPTS',
      '-c:a','aac','-b:a','320k','-video_track_timescale','48000','-movie_timescale','48000',part]);
    const append=info(part);
    assert.equal(append.v.extradata_hash,b.v.extradata_hash,'Video headers differ');
    assert.equal(append.a.extradata_hash,b.a.extradata_hash);
    assert.equal(append.n,copy.n);
    assert.equal(append.a.duration_ts,copy.n-seam);
    fs.writeFileSync(meta,';FFMETADATA1\n'+chapters.map(([a,z,name])=>
      '[CHAPTER]\nTIMEBASE=1/48000\nSTART='+a+'\nEND='+z+'\ntitle='+name+'\n').join(''));
    for(const [stream,samples] of [['video',b.n],['audio',b.n+seam]]){
      const file=path.join(tmp,stream+'.ffconcat');
      const quote=p=>"'"+p.replaceAll('\\','/').replaceAll("'","'\\''")+"'";
      fs.writeFileSync(file,'ffconcat version 1.0\nfile '+quote(base)+'\nduration '+
        (samples/rate).toFixed(9)+'\nfile '+quote(part)+'\n');
      lists.push(file);
    }
    // AAC priming belongs only at the start of a movie. Remove B's encoder
    // priming packet at the junction, retaining all earlier AAC payloads.
    ff(['-copyts',...lists.flatMap(p=>['-f','concat','-safe','0','-auto_convert','0','-i',p]),
      '-f','ffmetadata','-i',meta,'-map','0:v:0','-map','1:a:0','-map_chapters','2',
      '-map_metadata','2','-c','copy','-bsf:a',"noise=drop='eq(n,"+b.a.nb_frames+")'",
      '-video_track_timescale','48000','-movie_timescale','48000','-movflags','+faststart',draft]);
    check(draft,part,b,append,chapters,seam);
    assert.deepEqual(sourceReady(),stamp,'Ending changed during verification');
    fs.linkSync(draft,output); // Same volume. Atomically refuse to overwrite.
    console.log(output);
  } finally {
    for(const file of [...lists,meta,draft,part]) fs.rmSync(file,{force:true});
    fs.rmdirSync(tmp);
  }
}
module.exports={info,getPackets,earlyMaster};
if(require.main===module)main().catch(err=>{console.error(err);process.exitCode=1});
