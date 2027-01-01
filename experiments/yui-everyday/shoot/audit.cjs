'use strict';
// node shoot/audit.cjs [--check] [release-folder]
// --files-only runs the packaging preflight without playing the films.
// --manifest is the Python packer's read-only entry point.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {execFileSync} = require('node:child_process');
const {home,release} = require('../paths.cjs');
const rainTiming = require('../theater/rain-timing.js');
const languages = ['zh-CN','zh-TW','en','ja','ko','es','pt','ru'];
const recordedCuts = {
  a:[1501,1502,1503,1504,1505,1506,1507,1510,1511,1512],
  b:[1501,1502,1503,1504,1505,1508,1509,1510,1511,1512],
  daily:[1,2,6,7,4,8,9,10,12,13,14,15],
  meet:[1601,1603,1604,1605,1606]
};
const liveLines = [[6.9,'say',8],[13,'say',4],[19,'say',5]];
const cuts = {...recordedCuts,live:liveLines.map(line=>line[2]),first:[]};
const voiceIds = [...Array.from({length:15},(_,i)=>i+1),
  ...Array.from({length:12},(_,i)=>1501+i),...Array.from({length:6},(_,i)=>1601+i)].map(String);
const files = ['index.html','first-minute.html','listening.html','stage.html',
  'found.png','props.png'];
const pages = ['days/index.html'];
for(const lang of languages){
  files.push('forms/'+lang+'.js','voices/'+lang+'.js');
  for(const cut of Object.keys(cuts))files.push('clips/'+lang+'-'+cut+'.mp4');
  for(const week of [1,2])pages.push('days/'+lang+'-week'+week+'.html');
}
files.push(...pages);
const opts={windowsHide:true,maxBuffer:64*1024*1024};
const read=file=>fs.readFileSync(file,'utf8').replace(/^\uFEFF/,'');
const json=file=>JSON.parse(read(file));
const hash=file=>createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const probe=file=>JSON.parse(execFileSync('ffprobe',
  ['-v','error','-show_streams','-show_format','-of','json',file],opts));

const scriptReference=/<script\b[^>]{0,500}?\bsrc\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s>]+))/gi;
const dayScript=/^assets\/([a-f0-9]{24})\.js$/;
function checkText(body,name) {
  // Never include matching content or file contents in a diagnostic.
  const privateData = /(?:[a-z]:[\\/]+(?:Users|wehos|Documents|home)[\\/]|\/(?:Users|home)\/[\w.-]+\/|\.dpapi|api\.inworld\.ai|(?:Basic|Bearer)\s+[\w./+=-]{24,}|\bsk-[a-z0-9_-]{24,}|-----BEGIN (?:\w+ )?PRIVATE KEY-----|(?:INWORLD_API_KEY|OPENAI_API_KEY|api[_-]?key|access[_-]?token)["']?\s*[:=]\s*["'][\w./+=-]{16,})/i;
  assert(!privateData.test(body),'Unexpected local path or service credential in '+name);
  // Catch bare base64 ID/secret pairs even without an authorization
  // header. Bound both parts to avoid scanning whole embedded audio URIs.
  const literals=/(?:^|[\s"'=])([A-Za-z0-9+/_-]{40,180}={0,2})(?=[\s"';]|$)/g;
  for(const [,token] of body.matchAll(literals)){
    const pair=Buffer.from(token,'base64').toString('utf8');
    assert(!/^[\w.-]{16,72}:[\w.-]{12,72}$/.test(pair),'Unexpected credential in '+name);
  }
  if(name.endsWith('.html')){
    assert(!/clips\/(?:live|first)\.mp4/i.test(body),'Legacy monolingual clip in '+name);
    for(const [,a,b,c] of body.matchAll(scriptReference)){
      const ref=a||b||c;
      assert(name.startsWith('days/') ? dayScript.test(ref) : files.includes(ref)&&ref.endsWith('.js'),
        'Unexpected script dependency in '+name);
    }
  }
}

// Read the shipped pages rather than the build cache, which retains scripts
// from earlier rehearsals. Every allowed asset is referenced by a real page.
function dayManifest(root) {
  const scripts=new Set();
  for(const name of pages){
    const file=path.join(root,name);
    assert(fs.lstatSync(file).isFile(),'Expected a local page '+name);
    const body=read(file);
    checkText(body,name);
    const refs=Array.from(body.matchAll(scriptReference),m=>m[1]||m[2]||m[3]);
    if(name!=='days/index.html'){
      const lang=path.basename(name).split('-week')[0];
      assert(body.includes('window.weekLang='+JSON.stringify(lang))&&refs.length,
        'Missing language or chapter scripts in '+name);
    }
    for(const ref of refs)scripts.add('days/'+ref);
  }
  const sha256={};
  for(const name of [...scripts].sort()){
    const file=path.join(root,name);
    assert(fs.lstatSync(file).isFile(),'Expected a local script '+name);
    const digest=hash(file);
    assert.equal(name,'days/assets/'+digest.slice(0,24)+'.js','Wrong script hash for '+name);
    sha256[name]=digest;
  }
  return sha256;
}
function voicePack(src,lang) {
  const prefix='window.YuiTakes=window.YuiTakes||{};\nwindow.YuiTakes['+JSON.stringify(lang)+']=';
  const script=src.replaceAll('\r\n','\n').trim();
  assert(script.startsWith(prefix)&&script.endsWith(';'),'Unexpected voice wrapper for '+lang);
  let pack;
  try { pack=JSON.parse(script.slice(prefix.length,-1)); }
  catch { throw Error('Invalid serialized voice pack for '+lang); }
  const {name,ui,bank}=pack;
  const locale=json(path.resolve(__dirname,'../locales',lang+'.json'));
  assert(name===locale.name && JSON.stringify(ui)===JSON.stringify(locale.ui),'Wrong or stale UI for '+lang);
  assert.deepEqual(Object.keys(locale.voice),voiceIds,lang+' missing or extra lines');
  assert.deepEqual(Object.keys(bank),voiceIds,lang+' missing or extra recordings');
  for(const id of voiceIds){
    const clip=bank[id], label=lang+'/'+id;
    const parts=locale.voice[id].split('|').map(s=>s.trim());
    const text=parts.join(/^(zh|ja)/.test(lang)?'':' ');
    assert(clip.text===text && clip.duration>0 && clip.fps===60 &&
      Math.abs(clip.frames.length-clip.duration*60)<1.001 &&
      /^data:audio\/mpeg;base64,[A-Za-z0-9+/]+={0,2}$/.test(clip.src),'Invalid recording '+label);
    assert(clip.cues?.length===parts.length && clip.cues[0][0]===0 &&
      clip.cues.every(([t,s],i)=>Number.isFinite(t)&&t<clip.duration && s===parts[i] && s.trim() &&
        (!i||t>clip.cues[i-1][0])),
      'Invalid subtitles '+label);
  }
  return bank;
}
function collect(root) {
  const sha256=dayManifest(root);
  const manifest=files.concat(Object.keys(sha256));
  const allowed=new Set(manifest);
  const banks={};
  function visit(dir) {
    for(const entry of fs.readdirSync(path.join(root,dir),{withFileTypes:true})){
      const name=dir+entry.name,file=path.join(root,name);
      if(entry.isDirectory()&&['clips','forms','voices','days','days/assets'].includes(name)){
        visit(name+'/');
        continue;
      }
      assert(entry.isFile() && allowed.delete(name),'Unexpected release entry '+name);
      assert(fs.statSync(file).size>0,'Empty '+name);
      if(root!==release)assert(hash(file)===hash(path.join(release,name)),'Different local copy of '+name);
      if(pages.includes(name))continue; // Checked while resolving script dependencies.
      if(name.endsWith('.html')||name.endsWith('.js')){
        const body=read(file);
        checkText(body,name);
        if(dir==='voices/')banks[entry.name.slice(0,-3)]=voicePack(body,entry.name.slice(0,-3));
        if(dir==='forms/'){
          const trusted=require('../chat/part.cjs')(entry.name.slice(0,-3)).trim().slice(8,-9);
          assert(body===trusted,'Unrecognized chat form script '+name);
        }
      }else if(name.endsWith('.png')){
        const bytes=fs.readFileSync(file);
        assert(bytes.subarray(0,8).toString('hex')==='89504e470d0a1a0a' &&
          bytes.subarray(-8).toString('hex')==='49454e44ae426082','Invalid PNG '+name);
        checkText(bytes.toString('latin1'),name);
      }else{
        const {streams,format}=probe(file);
        checkText(JSON.stringify([format.tags,...streams.map(s=>s.tags)]),name);
      }
    }
  }
  visit('');
  assert(!allowed.size,'Missing release files: '+[...allowed].join(', '));
  return {banks,manifest,sha256};
}
function preflight(root) {
  return collect(root).banks;
}
function cueTimes(cut,events,states,bank,lang) {
  const lines=events.filter(e=>e[1]==='say');
  assert.deepEqual(lines.map(e=>e[2]),cuts[cut],cut+' wrong branch or order');
  const clicks=states.filter(s=>s.click).slice(1);
  const time=id=>lines.find(e=>e[2]===id)?.[0];
  const beat=key=>events.find(e=>e[1]==='beat'&&e[2]===key)?.[0];
  if(cut==='a'||cut==='b'){
    const alt=cut==='b';
    assert.equal(states.at(-1).answer,alt?'two':'one');
    assert.deepEqual(clicks.map(s=>s.want),['answer','guide','enter','story','close'],
      cut+' wrong actions after opening the film');
    const [reply,invite,enter]=clicks;
    assert.equal(reply.id,1505,cut+' wrong answer scene');
    assert.equal(reply.name,'line-1505');
    assert.equal(invite.name,'invitation');
    // The recorder rounds each transition to the first available 30 fps
    // frame. Both the start of a line and its subtitle boundary are rounded.
    const near=(a,b)=>Number.isFinite(a)&&Number.isFinite(b)&&Math.abs(a-b)<.035;
    const cue=(id,i)=>time(id)+bank[id].cues[i][0];
    const beats=events.filter(e=>e[1]==='beat').map(e=>e[2]);
    assert.deepEqual(beats,['rain','stop-rain',...(alt?['thunder']:[]),'home','teach']);
    const stop=beat('stop-rain');
    assert(near(beat('rain'),cue(1502,2)+.06)&&beat('rain')<stop&&
      time(1503)-stop>=.5-1e-6&&time(1503)-stop<=.71,'Incorrect rain timing');
    assert(time(1505)<reply.clickAt&&reply.clickAt<time(alt?1508:1506),'Answer must follow 1505');
    if(alt)assert(near(reply.clickAt,beat('thunder'))&&beat('thunder')<time(1508),
      'Expected thunder before 1508');
    const end=time(1510)+bank[1510].duration;
    assert(near(beat('home'),cue(1510,1))&&beat('home')<end,'Unexpected timing for 1510');
    // The encoded clips retain a little silence at each edge. Check their
    // schedule here, then measure the audible pause from the film itself.
    const gap=time(1511)-end;
    assert(Math.abs(gap-rainTiming(lang).gap)<=1/30+.001,cut+' unexpected media gap before 1511: '+gap);
    const invitation=states.filter(s=>s.name==='invitation');
    assert(time(1511)+bank[1511].duration<invitation[0].t&&invitation[0].t<invite.clickAt&&
      invitation.every(s=>s.voice===0&&s.want==='guide'),'Expected a silent invitation after 1511');
    const guide=events.filter(e=>e[1]==='guide');
    assert.deepEqual(guide,[[invite.clickAt,'guide','open']],'Missing explicit guide invitation');
    assert(invite.clickAt<=beat('teach')&&near(invite.clickAt,beat('teach'))&&
      beat('teach')<time(1512)&&time(1512)<enter.t,'Invitation must precede the lesson');
  }else if(cut==='meet'){
    assert.deepEqual(clicks.map(s=>s.want),['answer','type']);
    assert.equal(clicks[0].id,1601);
    assert.equal(clicks[1].id,1604);
    assert.equal(states.at(-1).answer,'two');
    const enter=states.find(s=>s.keyPhase==='enter');
    assert(states.some(s=>s.keyPhase==='type') && enter && time(1604)<enter.t && enter.t<time(1605),
      'Missing keyboard input before the name tag');
    assert.equal(events.filter(e=>e[1]==='beat'&&e[2]==='squish').length,2,'Missing sofa landings');
    assert(beat('nameplate')>=time(1605) && beat('nameplate')<time(1606),'Missing name tag');
  }
  return lines;
}
function pcm(src,input){
  const buffer=execFileSync('ffmpeg',['-nostdin','-v','error','-xerror','-i',src,
    '-vn','-ac','1','-ar','48000','-f','f32le','pipe:1'],{...opts,input});
  return new Float32Array(buffer.buffer,buffer.byteOffset,buffer.length/4);
}
function alignment(source,track,start,n) {
  let p=0,a=0,b=0;
  for(let i=0;i<Math.min(n,source.length);i++){
    const x=source[i],y=track[start+i];
    p+=x*y;a+=x*x;b+=y*y;
  }
  return p/Math.sqrt(a*b);
}
// The score falls silent on the last phrase of 1510 and returns only on
// opening the guide. Match audio/encode.cjs's 5 ms RMS gate on the final AAC.
function checkStoryAudio(track,events,bank,id) {
  const rate=48000,block=rate/200;
  const at=key=>events.find(e=>e[1]==='say'&&e[2]===key)[0];
  const open=events.find(e=>e[1]==='guide'&&e[2]==='open')[0];
  function speech(start,stop) {
    let first,last;
    const limit=Math.round(stop*rate);
    for(let i=Math.round(start*rate);i+block<=limit;i+=block){
      let energy=0;
      for(let j=i;j<i+block;j++)energy+=track[j]*track[j];
      if(energy>block*.0014**2){
        first??=i/rate;
        last=(i+block)/rate;
      }
    }
    assert(first!=null,id+' missing speech at '+start);
    return {first,last};
  }
  const before=speech(at(1510),at(1511));
  const after=speech(at(1511),open);
  const pause=after.first-before.last;
  assert(Math.abs(pause-2.30)<=.12,id+' unexpected audible pause before 1511: '+pause);
  assert(after.last<=at(1511)+bank[1511].duration+.03,id+' unexpected audio before the guide click');
  return pause;
}
function inspect(file,silent) {
  const {streams}=probe(file);
  assert.equal(streams.length,silent?1:2);
  const [v,a]=streams;
  assert.deepEqual([v.codec_name,v.start_pts,v.width,v.height,v.r_frame_rate,v.avg_frame_rate,v.pix_fmt],
    ['h264',0,1600,900,'30/1','30/1','yuv420p']);
  const frames=Number(v.nb_frames);
  const [num,den]=v.time_base.split('/').map(Number);
  assert(frames>0 && v.duration_ts*num*30===frames*den,'Unexpected video duration');
  if(!silent)assert.deepEqual([a.codec_name,a.start_pts,a.channels,a.time_base,a.duration_ts],
    ['aac',0,2,'1/48000',frames*1600]);
  execFileSync('ffmpeg',['-nostdin','-v','error','-xerror','-threads','4','-i',file,
    '-map','0:v:0','-f','null','-'],opts);
  return frames;
}
function films(root,banks,fileCount) {
  const {checkTimeline,checkRoute}=require('./capture.cjs');
  const totals={files:fileCount,films:0,timelines:0,frames:0,speech:0,min:1};
  for(const lang of languages){
    const bank=banks[lang],known={};
    for(const cut of Object.keys(cuts)){
      const id=lang+'-'+cut,file=path.join(root,'clips',id+'.mp4');
      const frames=inspect(file,cut==='first');
      totals.frames+=frames;
      totals.films++;
      if(cut==='first'){
        assert.equal(frames,306);
        console.log(id,frames,'frames, silent');
        continue;
      }
      let lines,events;
      if(cut==='live'){
        assert.equal(frames,855);
        lines=liveLines;
      }else{
        // Daily renders may retain only their verified timelines. Check the
        // actual delivered video, not an earlier intermediate master.
        const dir=path.join(home,'renders',id);
        assert(!fs.existsSync(path.join(dir,'failure.json')),id+' capture failed');
        const states=json(path.join(dir,'states.json'));
        events=json(path.join(dir,'events.json'));
        checkTimeline(states);
        checkRoute(cut,states,events,lang);
        assert.equal(frames,states.length,id+' wrong frame count');
        lines=cueTimes(cut,events,states,bank,lang);
        totals.timelines++;
      }
      const track=pcm(file);
      if(cut==='a'||cut==='b'){
        const pause=checkStoryAudio(track,events,bank,id);
        console.log(id,'audible pause before 1511',pause.toFixed(3)+'s');
      }
      let minimum=1,priorEnd=0;
      for(const [t,,key] of lines) {
        const clip=bank[key],start=Math.round(t*48000),n=Math.round(clip.duration*48000);
        assert(Number.isFinite(t)&&start>=priorEnd-1&&start+n<=frames*1600,id+' clipped line '+key);
        priorEnd=start+n;
        const raw=known[key]??=pcm('pipe:0',Buffer.from(clip.src.split(',')[1],'base64'));
        assert(raw.length>=n-1,id+' truncated voice '+key);
        const score=alignment(raw,track,start,n);
        assert(score>.85,id+' '+key+' mismatched audio at '+t+'s, corr='+score);
        minimum=Math.min(minimum,score);totals.speech++;
      }
      console.log(id,frames,'frames, min zero-lag correlation',minimum.toFixed(4));
      totals.min=Math.min(totals.min,minimum);
    }
  }
  const perLanguage=Object.values(cuts).reduce((n,ids)=>n+ids.length,0);
  assert.equal(totals.films,languages.length*Object.keys(cuts).length);
  assert.equal(totals.timelines,languages.length*Object.keys(recordedCuts).length);
  assert.equal(totals.speech,languages.length*perLanguage);
  return totals;
}
function main(args) {
  const dirs=args.filter(arg=>!['--check','--files-only','--manifest'].includes(arg));
  assert(dirs.length<=1&&!dirs[0]?.startsWith('-'),'Usage: node shoot/audit.cjs [--check|--files-only] [folder]');
  const root=path.resolve(dirs[0]||release);
  const {banks,manifest,sha256}=collect(root);
  if(args.includes('--manifest'))return console.log(JSON.stringify({root,files:manifest,sha256}));
  if(args.includes('--files-only'))return console.log(manifest.length,'offline files verified');
  console.log(JSON.stringify(films(root,banks,manifest.length)));
}
module.exports={preflight,dayManifest,checkText,cueTimes,checkStoryAudio,voicePack,files,inspect,alignment,pcm};
if(require.main===module)main(process.argv.slice(2));
