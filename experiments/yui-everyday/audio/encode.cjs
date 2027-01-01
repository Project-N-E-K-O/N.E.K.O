'use strict';

// Only the chosen performance goes into the offline lesson. Keep editorial
// picks and workbench paths out of the browser payload.
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const root=require('../paths.cjs').home;
const cache=process.env.YUI_ENCODING_DIR||path.join(root,'cache','everyday-voice');
const normalLufs=-18;
const targetLufs=line=>String(line)==='1511' ? -20.3 : normalLufs;
const rate = 48000, fps = 60, width = rate / fps;
const input = ['-f','f32le','-ar',String(rate),'-ac','1','-i','pipe:0'];
const readJSON = p => JSON.parse(fs.readFileSync(p, 'utf8').replace(/^\uFEFF/, ''));
const bytes = a => Buffer.from(a.buffer, a.byteOffset, a.byteLength);

function ffmpeg(args, raw) {
  return execFileSync('ffmpeg', ['-v','error','-nostdin','-nostats', ...args], {
    input: raw, windowsHide: true, maxBuffer: 32 * 1024 * 1024
  });
}

function decodeWav(data) {
  if (data.toString('ascii', 0, 4) === 'RIFF' && data.toString('ascii', 8, 16) === 'WAVEfmt ' &&
      data.readUInt16LE(20) === 1 && data.readUInt16LE(22) === 1 && data.readUInt32LE(24) === rate &&
      data.readUInt16LE(34) === 16 && data.toString('ascii', 36, 40) === 'data' &&
      data.readUInt32LE(40) === data.length - 44) {
    return Float32Array.from(new Int16Array(data.buffer, data.byteOffset + 44, (data.length - 44) / 2), v => v / 32768);
  }
  const pcm = ffmpeg(['-i','pipe:0','-vn','-ar',String(rate),'-ac','1','-f','f32le','pipe:1'],data);
  return new Float32Array(pcm.buffer,pcm.byteOffset,pcm.length/4);
}

// Locate only the outer edges. A quiet inhalation, a hesitation, and the last
// breath in a laugh all belong to the same take. Never splice inside a line.
function trim(pcm) {
  const block = rate / 200;
  let first = -1, last = -1;
  for (let i=0; i<pcm.length; i+=block) {
    const end = Math.min(pcm.length,i+block);
    let sum=0;
    for (let j=i; j<end; j++) sum += pcm[j]*pcm[j];
    if (sum > (end-i)*0.0014**2) {
      if (first<0) first = i;
      last = end;
    }
  }
  if (first<0) throw Error('Silent speech source');
  const start = Math.max(0,first-rate*.05);
  const end = Math.min(pcm.length,last+rate*.12);
  return {data:pcm.subarray(start,end), lead:start/rate, tail:(pcm.length-end)/rate};
}

// Single integrated gain per line. The limiter acts only on transient peaks;
// no time stretch, noise gate, or syllable compression.
function measure(data) {
  const report = ffmpeg([...input,'-af',
    'apad=pad_dur=0.4,ebur128=metadata=1:peak=true,ametadata=print:file=-','-f','null','-'],bytes(data)).toString();
  const value = key => Number(report.split('lavfi.r128.'+key+'=').at(-1).split('\n')[0]);
  const loudness = value('I'), peak = value('true_peak');
  if (!(loudness>-60) || !(peak>0)) throw Error('No audible speech');
  return {loudness,peak};
}

// YIN-style normalized difference at 12 kHz. Search the bridge's 120–600 Hz
// range and prefer the first convincing period, not a later octave.
function pitch(signal,center) {
  const window = 240, maxLag = 100, minLag = 20;
  const start = center - 170;
  if (start < 0 || start + window + maxLag >= signal.length) return 0;
  const score = new Float32Array(maxLag+1);
  let acc=0;
  for (let lag=1; lag<=maxLag; lag++) {
    let d=0;
    for (let i=start; i<start+window; i++) {
      const v = signal[i] - signal[i+lag];
      d += v*v;
    }
    acc += d;
    score[lag] = acc ? d * lag / acc : 1;
  }
  let best=minLag;
  for (let i=minLag;i<=maxLag;i++) {
    if (score[i] < score[best]) best=i;
    if (score[i] < .17) {
      while (i<maxLag && score[i+1]<score[i]) i++;
      best=i;
      break;
    }
  }
  if (score[best]>.27) return 0;
  let lag=best;
  if (best>minLag && best<maxLag) {
    const l=score[best-1], r=score[best+1], width=l+r-2*score[best];
    if (width>0) lag += Math.max(-.5,Math.min(.5,(l-r)*.5/width));
  }
  return Math.round(12000/lag);
}

function envelope(data) {
  const frames=[];
  const low = new Float32Array(Math.floor(data.length/4));
  for (let j=0;j<low.length;j++) {
    const i=j*4;
    low[j] = (data[i]+data[i+1]+data[i+2]+data[i+3])*.25;
  }
  for (let i=0;i<data.length;i+=width) {
    const end = Math.min(i+width,data.length);
    let sq=0;
    for (let j=i;j<end;j++) sq+=data[j]*data[j];
    const energy = Math.sqrt(sq/(end-i));
    frames.push([+energy.toFixed(5),energy>.009 ? pitch(low,(i+width/2)/4) : 0]);
  }
  return frames;
}

function encode(source,tmp,target,bitrate) {
  const {data,lead,tail}=trim(decodeWav(source));
  const {loudness,peak}=measure(data);
  // Keep the original trim and pitch. Very quiet retakes need a little more
  // gain headroom to reach the same soft target in both listening tracks.
  const maxGain=target===normalLufs ? 8 : 12;
  const gain=Math.max(-10,Math.min(maxGain,target-loudness));
  const fade=Math.min(192,Math.floor(data.length/2));
  const filters = [
    'volume='+gain+'dB',
    'afade=t=in:ns='+fade, 'afade=t=out:ss='+(data.length-fade)+':ns='+fade,
    'alimiter=limit=0.79:attack=4:release=65:level=false:latency=true'
  ];
  // A seekable output writes LAME's delay/padding tag, keeping browser
  // playback aligned with the lip frames, even for the shortest interjections.
  // Keep the same sample clock on the lighter preview. Downsampling before
  // MP3 encoding can leave padding on some takes after gapless playback.
  ffmpeg([...input,'-af',filters.join(','),'-c:a','libmp3lame','-b:a',bitrate,'-map_metadata','-1',
    '-id3v2_version','0','-y',tmp],bytes(data));
  const audio=fs.readFileSync(tmp);
  const raw=ffmpeg(['-i',tmp,'-f','f32le','pipe:1']);
  const decoded=new Float32Array(raw.buffer,raw.byteOffset,raw.length/4);
  if (Math.abs(decoded.length-data.length)>1) throw Error('Speech encoding length mismatch');
  const outputLufs=target===normalLufs ? undefined : measure(decoded).loudness;
  return { measure:{lead,tail,loudness,peak,gain,target,outputLufs}, clip:{
    duration:decoded.length/rate, fps, frames:envelope(decoded), src:'data:audio/mpeg;base64,'+audio.toString('base64')
  }};
}

function cached(file,line,preview=false) {
  fs.mkdirSync(cache,{recursive:true});
  const source=fs.readFileSync(file),target=targetLufs(line),bitrate=preview?'64k':'128k';
  // Replacing a take can preserve both size and mtime. Key the precise bytes
  // being encoded, and keep the studio preview separate from the full clip.
  const id=createHash('sha256').update(JSON.stringify(['v2',target,rate,bitrate]))
    .update(source).digest('hex').slice(0,24);
  const dest=path.join(cache,id+'.json');
  if (fs.existsSync(dest)) return readJSON(dest);
  const stem=path.join(cache,id+'-'+process.pid);
  try {
    const result=encode(source,stem+'.mp3',target,bitrate);
    fs.writeFileSync(stem+'.tmp',JSON.stringify(result));
    fs.renameSync(stem+'.tmp',dest);
    return result;
  } finally {
    fs.rmSync(stem+'.mp3',{force:true});
    fs.rmSync(stem+'.tmp',{force:true});
  }
}

module.exports={cached,root,readJSON,targetLufs};
