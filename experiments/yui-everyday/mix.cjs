'use strict';

// events.json is [[seconds, action, id], ...] in presentation order.
const { execFileSync } = require('node:child_process');
const { WeekAudio } = require('./theme.js');
const sr = 48000;
const samples = seconds => Math.round(seconds * sr);
const stream = ['-f', 'f32le', '-ar', String(sr), '-ac', '1', '-i', 'pipe:0'];
const ffArgs = ['-nostdin', '-hide_banner', '-nostats'];
const options = { windowsHide: true, maxBuffer: 32 * 1024 * 1024 };
const pcmBytes = track => Buffer.from(track.buffer, track.byteOffset, track.byteLength);
const fromClip = new WeakMap();

const validScene = id => /^(?:[1-9]|1[0-9])$/.test(String(id));

// Extra rehearsals use the music of the episode that contains the action.
// The animation log alone decides when the character leans in. A silent
// approach must stay silent even when no spoken line was selected.
const arrangement = id => ({17:1,18:2,19:15}[id] ?? Number(id));
const nearSounds = new Set(['pulse','cloth','chime','hand']);
function proximity(events,length) {
  const cues = events.filter(([,type])=>type==='lean').sort((a,b)=>a[0]-b[0]);
  const sounds = [];
  let amount = null;
  let cursor=0, from=0, target=0, start=0, duration=1;
  function level(i) {
    if (i<=start) return from;
    if (i>=start+duration) return target;
    const phase=(i-start)/duration;
    return from+(target-from)*(.5-.5*Math.cos(Math.PI*phase));
  }
  function fill(until) {
    if (!amount) return;
    while(cursor<until) {
      amount[cursor]=level(cursor);
      cursor++;
    }
  }
  for(const [t,,name] of cues) {
    if(!Number.isFinite(t) || t<0) throw Error('Bad lean timestamp '+t);
    const index=samples(t);
    if(index>=length) continue;
    if(nearSounds.has(name)) {
      sounds.push({index,name});
      continue;
    }
    if(!['in','hold','release'].includes(name)) throw Error('Unknown lean cue '+name);
    const goal=name==='release' ? 0 : 1;
    // Do not restart or jump the fade when an in is followed by a hold.
    if(goal===target) continue;
    amount ??=new Float32Array(length);
    fill(index);
    from=level(index);
    target=goal;
    // Leave room for the end of a breath before the accompaniment returns.
    start=index+(goal ? 0 : samples(.18));
    duration=samples(goal ? .60 : 1.18);
  }
  fill(length);
  return {amount,sounds};
}

// The actor stays centred and dry. Keep the original consonants, breaths and
// room tone intact. The sense of proximity comes from the quieter surroundings.
const voiceLevel = amount => 1-.215*amount;
const musicLevel = amount => 1-.922*amount;
const actionLevel = amount => 1-.695*amount;
function addNear(output,channels,sounds) {
  if(!sounds.length) return;
  const close=require('./closeness-audio.js');
  for(const {name,index} of sounds) {
    const pcm=close.stereo(name,sr);
    const frames=Math.min(pcm.length/2, output.length/channels-index);
    const clipped=frames<pcm.length/2;
    const tail=Math.min(frames,samples(.012));
    for(let i=0;i<frames;i++) {
      const v=clipped && i>=frames-tail ? .5-.5*Math.cos(Math.PI*(frames-i-1)/tail) : 1;
      if(channels===2) {
        output[2*(index+i)]+=v*pcm[2*i];
        output[2*(index+i)+1]+=v*pcm[2*i+1];
      } else {
        output[index+i]+=v*(pcm[2*i]+pcm[2*i+1])*Math.SQRT1_2;
      }
    }
  }
}

function dialogue(clip, id) {
  if (!clip?.src) throw new Error('Missing dialogue ' + id);
  if (fromClip.has(clip)) return fromClip.get(clip);
  const pcm = execFileSync('ffmpeg', [...ffArgs, '-v', 'error', '-i', 'pipe:0',
    '-ar', String(sr), '-ac', '1', '-f', 'f32le', 'pipe:1'], {
    ...options, input: Buffer.from(clip.src.split(',')[1], 'base64')
  });
  if (!pcm.length) throw new Error('Empty dialogue ' + id);
  // A streamed LAME file can retain up to one trailing frame of padding.
  // Match the seekable decode used for lip-sync and the interactive player.
  const raw = new Float32Array(pcm.buffer, pcm.byteOffset, pcm.length / 4);
  const audio = clip.duration > 0 ? raw.subarray(0, samples(clip.duration)) : raw;
  fromClip.set(clip, audio);
  return audio;
}

function split(events, length) {
  const tracks = { voice: [], music: [], ui: [], action: [], paper: [], accent: [] };
  for (const [t, action, id] of events) {
    if (!Number.isFinite(t) || t < 0) throw new Error('Bad timestamp ' + t);
    const at = samples(t);
    if (at >= length) {
      if (action === 'say') throw new Error('Line ' + id + ' starts after video ends');
      continue;
    }
    if (action === 'lean') continue;
    if (action === 'beat') {
      if (id === 'hush') {
        for (const [name,lane] of Object.entries(tracks)) {
          if (name !== 'voice') lane.push({at,id:null});
        }
      }
      continue;
    }
    if (action === 'say' || action === 'stop') {
      if (action === 'say' && id == null) throw new Error('Missing voice id at ' + t);
      tracks.voice.push({ at, id: action === 'stop' ? null : id });
    } else if (action === 'music') {
      const match=/^day(\d+)$/.exec(id);
      const chapter=match ? arrangement(match[1]) : null;
      const title = chapter >= 8 && chapter <= 14 ? 'day'+(chapter-7)
        : chapter === 15 ? 'day4' : chapter === 16 ? 'newPage'
        : chapter ? 'day'+chapter : id;
      tracks.music.push({ at, id: title === 'hush' ? null : title });
    } else if (action === 'hush' || action === 'sfx' && id === 'hush') {
      for (const channel of ['ui', 'action', 'paper', 'accent']) tracks[channel].push({ at, id: null });
    } else if (action === 'sfx') {
      if (id == null) throw new Error('Missing effect id at ' + t);
      tracks[WeekAudio.lane(id)].push({ at, id });
    } else throw new Error('Unknown event type ' + action);
  }
  for (const lane of Object.values(tracks)) lane.sort((a,b) => a.at - b.at);
  return tracks;
}

function lay(target, events, get, voice = false) {
  const bank = new Map();
  for (const [i, { at, id }] of events.entries()) {
    if (id == null) continue;
    const stop = events[i + 1]?.at ?? target.length;
    if (at === stop) continue;
    if (!bank.has(id)) bank.set(id, get(id));
    const source = bank.get(id);
    const count = Math.min(source.length, stop - at);
    // The film may stop speech early if a player advances. Surface any audible cuts.
    if (voice && source.length - count > samples(0.09) && source.subarray(count).some(v => Math.abs(v) > 0.035)) {
      console.warn('Line', id, 'interrupted at', (stop / sr).toFixed(3), 's, removed',
        ((source.length - count) / sr).toFixed(3), 's');
    }
    const fade = Math.min(count, samples(voice ? 0.008 : 0.006));
    for (let j = 0; j < count; j++) {
      const tail = j < count - fade ? 1 : 0.5 - 0.5 * Math.cos(Math.PI * (count - j - 1) / fade);
      target[at + j] += source[j] * tail;
    }
  }
}

// Keep each day's expressive range intact with a single gain for the voice.
function voiceScale(track) {
  const report = execFileSync('ffmpeg', [...ffArgs, '-v', 'error', ...stream,
    '-af', 'ebur128=metadata=1,ametadata=print:key=lavfi.r128.I:file=-', '-f', 'null', '-'],
    { ...options, input: pcmBytes(track), encoding: 'utf8' });
  const match = [...report.matchAll(/lavfi\.r128\.I=(-?[\d.]+)/g)].at(-1);
  // An EBU gate needs at least 400 ms. Tiny rehearsal cuts can be shorter.
  if (track.length < samples(.4)) return 1;
  if (!match) throw new Error('Could not measure dialogue loudness');
  const measured = Number(match[1]);
  if (measured < -60) throw new Error('Dialogue stream contains no audible speech');
  const gain = Math.min(10, -17 - measured);
  console.log('Dialogue', measured, 'LUFS, applying', gain.toFixed(1), 'dB');
  return 10 ** (gain / 20);
}

function render(events, length, bank) {
  const tracks = split(events, length);
  const track = new Float32Array(length);
  const speech = tracks.voice.some((e, i) => e.id != null && e.at < (tracks.voice[i + 1]?.at ?? length));
  if (speech) {
    if (!bank) throw new Error('Missing selected voice bank');
    lay(track, tracks.voice, id => dialogue(bank[id], id), true);
    const scale = voiceScale(track);
    for (let i = 0; i < length; i++) track[i] *= scale;
  }
  const {amount,sounds}=proximity(events,length);
  const bed = new Float32Array(length);
  const music = amount ? new Float32Array(length) : bed;
  for (const [channel, lane] of Object.entries(tracks)) {
    if (channel === 'voice') continue;
    if (channel === 'music') lay(music,lane,WeekAudio.theme);
    else lay(bed,lane,WeekAudio.effect);
  }
  // Shallow ducking only while speech is audible. Do not pump across syllables.
  const attack = 1 - Math.exp(-1 / (sr * 0.012));
  const release = 1 - Math.exp(-1 / (sr * 0.15));
  let envelope = 0;
  for (let i = 0; i < length; i++) {
    const v = Math.abs(track[i]);
    envelope += (v - envelope) * (v > envelope ? attack : release);
    const level=amount?.[i] ?? 0;
    const ambient=amount ? music[i]*musicLevel(level)+bed[i]*actionLevel(level) : bed[i];
    track[i] = track[i]*voiceLevel(level)+ambient*(1-.24*Math.min(1,envelope/.12));
  }
  addNear(track,1,sounds);
  const quiet = events.find(([,kind,id])=>kind==='beat' && id==='hush');
  if (quiet && sounds.length) track.fill(0,Math.min(length,samples(quiet[0])));
  return track;
}

module.exports={render,validScene,arrangement,proximity,addNear,voiceLevel,musicLevel,actionLevel};
