'use strict';
// The existing Chinese 14-chapter master predates the new profile prompt.
// Replace the 59 frames from the original WebGL/player render. Preserve every
// audio packet, chapter and video packet outside the enclosing keyframes.
const {execFileSync}=require('node:child_process');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const {info,getPackets,earlyMaster}=require('./join.cjs');
const {home}=require('../paths.cjs');
const original=process.env.YUI_ORIGINAL_FILM||path.join(home,'original','NEKO-days-01-14.mp4');
const frames=process.argv[2];
const first=8040,after=8099,fps=30,step=1600;
const fixed=path.join(home,'NEKO-days-01-14-restored.mp4');
const time=n=>(n/fps).toFixed(9);
const quote=p=>"'"+p.replaceAll('\\','/').replaceAll("'","'\\''")+"'";
function ff(args){
  execFileSync('ffmpeg',['-hide_banner','-v','error','-nostdin','-xerror','-n',...args],
    {windowsHide:true,stdio:['ignore','ignore','inherit']});
}
async function main(){
  assert(frames,'Provide the directory with the new 000.png to 058.png headless capture');
  assert(!fs.existsSync(fixed),'Already rebuilt');
  assert(await earlyMaster(original),'The cut points only apply to the approved 14-day Chinese master');
  for(let n=0;n<after-first;n++){
    const bytes=fs.readFileSync(path.join(frames,String(n).padStart(3,'0')+'.png'));
    assert(bytes.toString('ascii',1,4)==='PNG' && bytes.readUInt32BE(16)===1600 && bytes.readUInt32BE(20)===900);
  }
  const b=info(original),[v,a]=getPackets(original);
  const start=v.findLastIndex(f=>f.k&&f.p<=first*step);
  const end=v.findIndex(f=>f.k&&f.p>=after*step);
  assert(start>=0&&end>start&&v[start].p===start*step&&v[end].p===end*step);
  assert(v[start].d===start*step+v[0].d&&v[end].d===end*step+v[0].d);
  const tmp=fs.mkdtempSync(path.join(home,'.chapter7-'));
  const clip=path.join(tmp,'take.mp4'),files=path.join(tmp,'track.ffconcat'),draft=path.join(tmp,'movie.mp4');
  const timing=['-video_track_timescale','48000','-movie_timescale','48000'];
  try {
    const chunk=end-start;
    assert.equal(end,after,'The new shot must end on the original keyframe');
    const filter=[
      '[0:v]trim=end_frame='+(first-start)+',setpts=N/(30*TB),setsar=1[a]',
      '[1:v]trim=end_frame='+(after-first)+',setpts=N/(30*TB),scale=1600:900:out_color_matrix=bt709:out_range=tv,format=yuv420p,setsar=1[b]',
      '[a][b]concat=n=2:v=1:a=0,settb=1/30,setsar=1[out]'
    ].join(';');
    ff(['-ss',time(start),'-i',original,'-framerate','30','-start_number','0','-i',path.join(frames,'%03d.png'),
      '-filter_complex',filter,'-map','[out]','-map_chapters','-1','-map_metadata','-1',
      '-r','30','-pix_fmt','yuv420p','-c:v','h264_nvenc','-preset','p6','-tune','hq','-rc','vbr',
      '-cq','11','-b:v','0','-spatial-aq','1','-aq-strength','5','-color_range','tv',
      '-colorspace','bt709','-color_trc','bt709','-color_primaries','bt709',...timing,clip]);
    const [replacement]=getPackets(clip);
    assert.equal(replacement.length,chunk);
    assert.equal(replacement[0].d,v[0].d);
    const entries=['ffconcat version 1.0','file '+quote(original),'outpoint '+time(v[start].d/step),
      'duration '+time(start),'file '+quote(clip),'duration '+time(chunk),'file '+quote(original),
      'inpoint '+time(end),''];
    fs.writeFileSync(files,entries.join('\n'));
    ff(['-copyts','-auto_convert','0','-safe','0','-f','concat','-i',files,'-i',original,
      '-map','0:v:0','-map','1:a:0','-map_chapters','1','-map_metadata','1',
      '-c','copy',...timing,'-movflags','+faststart',draft]);
    const result=info(draft);
    assert.equal(result.n,b.n);
    assert.equal(result.a.duration_ts,b.n);
    assert.deepEqual(result.chapters.map(({start,end,tags})=>[start,end,tags.title]),
      b.chapters.map(({start,end,tags})=>[start,end,tags.title]));
    assert.equal(result.v.extradata_hash,b.v.extradata_hash);
    const [rv,ra]=getPackets(draft);
    assert.equal(ra.length,a.length);assert.equal(rv.length,v.length);
    for(const [i,packet]of ra.entries())assert.deepEqual(packet,a[i],'Audio '+i);
    for(const [i,packet]of rv.entries()){
      if(i<start||i>=end)assert.deepEqual(packet,v[i],'Original video '+i);
      else {
        const f=replacement[i-start];
        assert.equal(packet.h,f.h);
        assert.equal(packet.p,f.p+start*step);
        assert.equal(packet.d,f.d+start*step);
      }
    }
    fs.linkSync(draft,fixed);
    console.log(fixed,after-first,'new frames',chunk,'frames in affected GOP, preserved',v.length-chunk,'other pictures and',a.length,'audio packets');
  } finally {
    for(const f of [draft,clip,files])fs.rmSync(f,{force:true});
    fs.rmdirSync(tmp);
  }
}
main().catch(err=>{console.error(err);process.exitCode=1});
