'use strict';

// Reuse the seven-day instrumental themes. Both the score and the foley are synthesized locally.
const { execFileSync } = require('node:child_process');
const { render, validScene,
  arrangement, proximity, addNear, voiceLevel, musicLevel, actionLevel } = require('./mix.cjs');
const { WeekAudio } = require('./theme.js');
const rate = 48000, tau = 2 * Math.PI;
const samples = t => Math.round(rate*t);
const hz = k => 440 * 2**((k-69)/12);
const dB = d => 10**(d/20);
const fade = x => 0.5 - 0.5*Math.cos(Math.PI*Math.min(1,Math.max(0,x)));
const voiceGain = Math.SQRT1_2;
const opts = { windowsHide: true, maxBuffer: 96*1024*1024 };
const input = ['-f','f32le','-ar',String(rate),'-ac','2','-i','pipe:0'];
const run = (args,stream) => execFileSync('ffmpeg',['-nostdin','-v','error',...args],{
  ...opts, input:stream && Buffer.from(stream.buffer,stream.byteOffset,stream.byteLength)
});
function loudness(track) {
  const log = run([...input,'-af','ebur128=metadata=1,ametadata=print:key=lavfi.r128.I:file=-','-f','null','-'],track).toString();
  const value = +[...log.matchAll(/lavfi\.r128\.I=(-?[\d.]+)/g)].at(-1)?.[1];
  // EBU R128 cannot gate less than 400 ms. Estimate a short rehearsal
  // non-destructively, and allow a completely silent cut.
  if (!Number.isFinite(value) || value < -68) {
    let sum=0;
    for(const v of track)sum+=v*v;
    return sum>0 ? 10*Math.log10(2*sum/track.length) : -Infinity;
  }
  return value;
}

// For each instrument, separate the short hammer from the longer resonating body.
const voices = new Map();
function sample(inst,key){
  const id = inst+key;
  if (voices.has(id)) return voices.get(id);
  const f = hz(key);
  const length = { piano:2.34, bass:1.44, guitar:1.09, wood:0.73, pluck:.96, glass:1.47, brush:.164 }[inst];
  const out = new Float32Array(samples(length));
  let seed=key*701+17, prev=0;
  for(let i=0;i<out.length;i++){
    const t=i/rate, a=tau*t*f;
    let value;
    if (inst==='piano') {
      const tine = 0.44*Math.exp(-13*t)*Math.sin(2.003*a);
      const body = 0.67*Math.sin(a+tine)+0.33*Math.sin(a+tau*.62*t+.008*Math.sin(22*t));
      const bar = 0.174*Math.sin(2.005*a)*Math.exp(-6*t)+.093*Math.sin(3.009*a)*Math.exp(-14*t);
      value=(body+bar)*(1-Math.exp(-174*t))*Math.exp(-(2.69+(key-60)*.031)*t);
    } else if (inst==='bass') {
      const bend = a+.29*(1-Math.exp(-78*t));
      const body = Math.sin(bend)+0.49*Math.sin(2.004*bend)*Math.exp(-2.7*t)+0.17*Math.sin(3.005*bend)*Math.exp(-9*t);
      value = body*(1-Math.exp(-108*t))*Math.exp(-3.93*t);
    } else if (inst==='guitar') {
      const g = a+.085*Math.sin(17*t)*fade(t/.47)+.18*(1-Math.exp(-92*t));
      const stroke = Math.sin(g)+.405*Math.sin(g*2.0006)*Math.exp(-7*t)+.189*Math.sin(g*3.001)*Math.exp(-11*t);
      const pick = (.086*Math.sin(g*5.02)+.059*Math.sin(g*7.065))*Math.exp(-44*t);
      value=(stroke+pick)*(1-Math.exp(-630*t))*Math.exp(-5.6*t);
    } else if(inst==='pluck') {
      // Pizzicato. The pluck starts from a slightly sharp stretched string.
      const g=a+.67*(1-Math.exp(-56*t));
      const bridge=.39*Math.sin(2.003*g)*Math.exp(-7*t)+.28*Math.sin(3.011*g)*Math.exp(-26*t);
      value=(Math.sin(g)+bridge+.126*Math.sin(4.019*g)*Math.exp(-31*t))
        *(1-Math.exp(-362*t))*Math.exp(-8.3*t);
    } else if(inst==='glass') {
      // A tiny glass resonator, with a short, much higher inharmonic partial.
      const b=.74*Math.sin(a)+.26*Math.sin(a+tau*1.4*t);
      value=(b+.131*Math.sin(2.746*a)*Math.exp(-24*t)+.059*Math.sin(4.5*a)*Math.exp(-35*t))
        *(1-Math.exp(-302*t))*Math.exp(-4.27*t);
    } else if(inst==='brush') {
      // One dry brush stroke at the edge, varied but repeatable.
      seed=(Math.imul(1664525,seed)+1013904223)>>>0;
      const white=seed/2147483648-1;
      prev+=.37*(white-prev);
      value=(white-prev)*Math.exp(-34*t)*(1-Math.exp(-268*t));
    } else {
      const marimba = Math.sin(a)+.304*Math.sin(4.012*a)*Math.exp(-38*t)+.121*Math.sin(3.977*a)*Math.exp(-63*t);
      const knock = (.63*Math.sin(1319*t)+.175*Math.sin(2883*t))*Math.exp(-56*t);
      value=(marimba+knock)*(1-Math.exp(-506*t))*Math.exp(-8.29*t);
    }
    out[i] = value*fade((length-t)/.061);
  }
  voices.set(id,out);
  return out;
}
function play(stereo,at,pcm,v,pan=0){
  const start=samples(at), end=Math.min(stereo.length/2,start+pcm.length);
  const l=v*Math.cos(Math.PI*(pan+1)*.25), r=v*Math.sin(Math.PI*(pan+1)*.25);
  for(let i=Math.max(0,start);i<end;i++){
    stereo[2*i]+=l*pcm[i-start];
    stereo[2*i+1]+=r*pcm[i-start];
  }
}


// The two-note D–F# greeting in theme.js is the start of the tune. Each
// episode changes the instrument, pulse and answer to that small question.
// A chord is the bass followed by the three keyboard notes, bottom up.
const harmony = {
  D:[38,54,61,64], D6:[38,54,59,62], D9:[38,57,62,64],
  B:[47,54,57,62], F:[42,57,61,66], Fs:[42,58,61,64],
  G:[43,54,59,62], Gm:[43,55,58,64], E:[40,55,59,66],
  A:[45,55,61,64], Sus:[45,55,59,62], A6:[45,54,61,64],
  C:[49,52,57,61], G6:[43,52,59,62]
};
const tunes = {
  knock:[[.03,62,.82],[.56,66,.94]],
  up:[[.07,62,.75],[.54,66,.96],[1.53,69,.69],[2.56,71,.79],[3.04,69,.57]],
  down:[[.59,69,.66],[1.03,66,.83],[2.56,64,.75],[3,62,.71]],
  skip:[[.57,62,.62],[1.04,71,.93],[1.55,69,.68],[2.58,66,.6]],
  tiptoe:[[.06,71,.65],[.59,69,.52],[1.1,66,.8],[2.65,64,.46]],
  turn:[[.05,66,.83],[.6,64,.69],[1.03,61,.76],[2.05,64,.52]],
  sneak:[[.52,59,.77],[1.03,62,.62],[2.64,67,.79]],
  echo:[[.04,69,.69],[.58,69,.51],[1.54,71,.9],[2,74,.61]],
  call:[[.02,69,.86],[.51,69,.76],[1.49,66,.68],[2.5,64,.57]],
  run:[[.04,62,.66],[.51,64,.53],[1.03,66,.89],[1.57,69,.64],[2,71,.76]],
  jewel:[[0,71,.8],[.54,74,.68],[1.04,78,.74],[2.07,76,.58]],
  march:[[.03,59,.77],[.85,62,.69],[1.05,66,.84],[2.09,62,.64]],
  bow:[[0,64,.73],[1,67,.64],[1.54,66,.5],[2.02,64,.69]],
  sip:[[.03,69,.65],[1.15,66,.87],[2.55,64,.53]],
  smile:[[.1,66,.7],[1.55,69,.74],[2,71,.86]],
  look:[[.04,71,.81],[1.55,66,.79],[2.1,64,.74]],
  drift:[[.06,64,.84],[1.59,66,.76],[2.5,69,.6]],
  home:[[.02,66,.68],[1,64,.51],[2.04,62,.85]],
  rest:[]
};
// Pulse types: bouncy bass, fingerpicking, tiptoe, waltz and space.
const arrangements = {
  1:[.529,4,'bounce','guitar','D.up F.down G.skip A.rest B.tiptoe F.knock E.sneak A.turn'],
  2:[.565,4,'tiptoe','pluck','B.tiptoe F.rest G.knock Sus.sneak D.look C.turn E.rest A.drift'],
  3:[.482,4,'bounce','wood','D.call A.turn B.run G.rest D.knock F.echo E.bow A.rest'],
  4:[.504,4,'tiptoe','wood','G.sneak F.knock E.tiptoe Sus.rest B.look G6.sneak Gm.bow A.turn'],
  5:[.494,3,'waltz','pluck','B.march Fs.rest B.smile F.look G.sneak E.bow Sus.look A.turn'],
  6:[.56,3,'waltz','guitar','D.sip C.turn B.look F.rest G6.bow F.smile E.sip A.rest'],
  7:[.643,4,'pick','piano','D.knock F.look G.smile A.drift B.rest G.tiptoe E.look Sus.rest'],
  15:[.512,4,'tiptoe','wood','D.knock G.skip F.tiptoe E.rest B.look G.echo Sus.sneak A.turn'],
  16:[.621,4,'space','piano','G.smile F.knock E.drift A.rest D.home F.look G.knock Sus.rest']
};
const finales = {
  1:'G.smile A.down D6.knock', 2:'E.sneak A.turn D6.home',
  3:'G.echo A.call D6.knock', 4:'E.tiptoe Sus.knock D9.home',
  5:'G.jewel A.sip D6.smile', 6:'E.bow A.rest D6.home',
  7:'G.knock F.smile E.drift A.rest D6.home',
  8:'G.knock A.sip D6.smile', 9:'E.rest A.turn D9.knock',
  10:'G.knock Sus.rest D6.rest', 11:'G.sneak Gm.rest D6.knock',
  12:'B.march G.jewel A.sip D6.knock', 13:'G.sip A.sip D6.smile',
  14:'G.skip A.look D6.home', 15:'G.skip A.down D6.knock',
  16:'G.smile Sus.rest D9.home'
};
function phrase(out,from,until,scene,opts={}) {
  if (until<=from+.08) return;
  const chapter=scene>7 && scene<15 ? scene-7 : scene;
  const [tempo,meter,feel,lead,tune]=arrangements[chapter];
  const span=until-from;
  const bars=Math.max(1,Math.round(span/(meter*tempo)));
  const beat=Math.max(tempo*.78,Math.min(tempo*1.25,span/(bars*meter)));
  const part=(opts.tune||tune).split(' ');
  const cadence=opts.close ? finales[scene].split(' ').slice(-bars) : [];
  const note=(instrument,t,pitch,gain,pan)=>{
    if(t<until-.065) play(out,t,sample(instrument,pitch),gain,pan);
  };
  for(let i=0;i<bars;i++) {
    const at=from+meter*i*beat, final=opts.close && i===bars-1;
    const [name,word]=(cadence[i-bars+cadence.length]||part[i%part.length]).split('.');
    const [bass,low,mid,high]=harmony[name];
    const style=final || i%6===5 ? 'space' : (opts.style||feel);
    const side=chapter===15 ? (i%2 ? .53 : -.53) : (i%2 ? .19 : -.21);
    const strength=(style==='space'?.77:1)*(i%4?.88:1);
    const hit=(inst,pos,k,v,pan)=>note(inst,at+pos*beat,k,v*strength,pan);
    hit('bass',0,bass,.51,-.035);
    if(style==='tiptoe'){
      hit('pluck',.04,low,.31,-.19);
      hit('guitar',1.51,high,.29,.27);
      hit('bass',2.02,bass+7,.24,.07);
      hit('pluck',3.06,mid,.28,.18);
    } else {
      hit('piano',.028,low,.33,-.27);
      hit('piano',.057,mid,.35,-.14);
      hit('piano',.09,high,.31,.23);
    }
    if(style==='bounce'){
      hit('bass',2.03,bass+7,.29,.03);
      for(const pos of [1.04,3.02]){
        hit('guitar',pos,mid,.25,.22);
        hit('pluck',pos+.032,high,.28,.25);
        hit('brush',pos-.03,64,.047,-.26);
      }
      if(i%2===1) hit('wood',3.58,low,.16,-.16);
    } else if(style==='pick'){
      hit('guitar',.58,mid,.23,.18);
      hit('guitar',1.58,high,.19,.23);
      hit('bass',2.01,bass+12,.16,0);
      hit('guitar',2.56,low,.26,.27);
      hit('piano',3.13,mid,.19,-.2);
    } else if(style==='waltz'){
      for(const pos of [1.035,2.09]) {
        hit('pluck',pos,mid,.22,.23);
        hit('guitar',pos+.014,high,.24,.17);
      }
    }
    const inst=final?'piano':word==='jewel'?'glass':opts.lead||(i%4===2?'piano':lead);
    for(const [pos,pitch,vol] of tunes[word]){
      const volume=inst==='glass'?.35:inst==='piano'?.415:.471;
      hit(inst,pos+.024,pitch,vol*volume,side);
    }
    if(final && span>2.8) hit('glass',meter-.87,74,.17,.22);
  }
}

function room(stereo){
  // Reflected notes from the opposite side, each darker and less distinct.
  for(const [delay,gain,decay] of [[.032,.081,.41],[.049,.075,.41],[.082,.052,.32],[.111,.04,.29],[.146,.034,.27],[.193,.029,.24],[.256,.022,.19],[.327,.016,.17]]){
    const lag=samples(delay)*2;
    let l=0,r=0;
    for(let i=stereo.length-2;i>=lag;i-=2){
      l+=decay*(stereo[i-lag+1]-l);
      r+=decay*(stereo[i-lag]-r);
      stereo[i]+=gain*l;
      stereo[i+1]+=gain*r;
    }
  }
}


// All cues are relative to the actual performance. There is no fixed count
// of spoken lines, and cut-down endings need not contain the day's setup.
function timing(scene,length,events,bank={}) {
  scene=arrangement(scene);
  const span=length/rate;
  const chapter=scene>7 && scene<15 ? scene-7 : scene;
  const ordered=events.filter(([t])=>Number.isFinite(t)&&t>=0&&t<=span)
    .sort((a,b)=>a[0]-b[0]);
  const locate=(type,id)=>ordered.find(([,kind,key])=>kind===type&&key===id)?.[0];
  const speech=[];
  for(const [t,type,key] of ordered) {
    if(type!=='say' && type!=='stop') continue;
    const previous=speech.at(-1);
    if(previous) previous.end=Math.min(t,previous.end);
    if(type==='say'){
      const duration=+bank?.[key]?.duration;
      const end=Math.min(span,t+(duration>0?duration:.95));
      speech.push({at:t,end,id:+key});
    }
  }
  const line=id=>speech.find(item=>item.id===id);
  const at=id=>line(id)?.at;
  const end=id=>line(id)?.end;
  const hush=locate('beat','hush');
  const quiet=hush ?? (scene===10 ? end(306) : undefined);
  const snap=chapter===7 ? locate('sfx','snap') : undefined;
  const count=chapter===7 ? at(710) : undefined;
  const shutter=snap ?? (count!=null ? end(710) : undefined);
  const cut=shutter!=null ? Math.max(0,Math.min(count??shutter,shutter)-.12) : undefined;
  const laugh=speech.find(e=>[714,904].includes(e.id) && e.at>=(cut??span));
  const resume=shutter!=null ? Math.max(shutter+.81,(end(710)??0)+.24,(laugh?.end??0)+.16) : undefined;
  return {span,chapter,at,end,locate,speech,quiet,cut,resume};
}

function score(scene,length,events,bank={},near) {
  scene=arrangement(scene);
  if(!validScene(scene) || !Number.isSafeInteger(length) || length<1) throw Error('Bad score input');
  const out=new Float32Array(length*2);
  const {span,chapter,at,end,locate,speech,quiet,cut,resume}=timing(scene,length,events,bank);
  const short=scene>=8 && scene<=14;
  const start=chapter===6 && at(601)!=null ? end(601)+.19 : Math.min(span*.09,short?.08:.23);
  const last=quiet??span;
  if(cut!=null){
    // Both actors lean in. The last sound before the camera is her own count.
    phrase(out,start,cut,scene,{style:short?'tiptoe':undefined});
    phrase(out,resume,span,scene,{close:true,style:'space',tune:'D6.knock G.smile F.look A.drift'});
  } else if(chapter===5 && at(505)!=null) {
    // The dragon's pompous three-beat march melts into the jewel's high notes.
    const gleam=at(505)+.12;
    phrase(out,start,gleam,scene);
    phrase(out,gleam,last,scene,{close:true,tune:'G.jewel D.smile E.look A.sip',lead:'piano'});
  } else if(chapter===6 && at(605)!=null) {
    const salute=at(605);
    phrase(out,start,salute,scene);
    phrase(out,salute,last,scene,{close:true,tune:'D.march A.sip B.bow F.rest',lead:'wood'});
  } else {
    phrase(out,start,last,scene,{close:true,
      style:scene===10?'space':scene===13?'pick':undefined});
  }

  // Day six: two glass rims touch. Only the invitation earns these notes.
  if(at(610)!=null) {
    const clink=end(610)-.02;
    play(out,clink,sample('glass',78),.34,-.24);
    play(out,clink+.081,sample('glass',81),.25,.24);
  }
  room(out);
  const level=loudness(out);
  if(!Number.isFinite(level)) return out;
  const target=chapter===7?-30.7:chapter===16?-31.3:-29.8;
  const norm=Math.min(.45,dB(target-level));
  const automation=new Float32Array(length).fill(1);
  function lower(from,to,depth,attack=.19,release=.26) {
    if(!Number.isFinite(from) || !Number.isFinite(to) || to<from) return;
    const begin=samples(from), finish=samples(to);
    const on=samples(attack), off=samples(release);
    for(let i=Math.max(0,begin-on);i<Math.min(length,finish+off);i++){
      const envelope=i<begin?fade(1-(begin-i)/on):i<finish?1:fade(1-(i-finish)/off);
      automation[i]=Math.min(automation[i],1-depth*envelope);
    }
  }
  for(const {at:t,end:finish,id} of speech){
    lower(t-.036,finish,.37,.226,.36);
    // Punctuate the setup and let her deliver the punch line dry.
    if([106,206,303,404,407,504,606].includes(id)) lower(t-.04,finish-.1,.94,.21,.34);
    if([203,207,304,308,705].includes(id)) lower(t-.08,finish,.82,.34,.41);
    if([714,904].includes(id)) lower(t,finish,.86,.23,.4);
  }
  // Physical contact gets a short pocket in the music, not a second impact.
  for(const [t,action,id] of events){
    if(action==='sfx' && ['squish','bounce','pounce','tickle','idea'].includes(id)) {
      lower(t,t+.144,.49,.083,.205);
    }
  }
  if(chapter===3 && at(302)!=null) lower(at(302)-.09,end(302),.96,.22,.36);
  if(chapter===6 && locate('sfx','stop')!=null){
    const stop=locate('sfx','stop');
    lower(stop-.04,stop+.39,1,.12,.33);
  }
  if(cut!=null) lower(cut,resume,1,.72,.28);
  if(quiet!=null) lower(quiet,span,1,Math.min(1.08,quiet*.38),.02);

  // Apply the physical distance after normalising the score. Otherwise a
  // chapter spent mostly in close-up would undo its own reduction in level.
  const {amount}=near ?? proximity(events,length);
  const release=Math.min(.72,span*.23);
  for(let i=0;i<length;i++){
    const v=norm*automation[i]*fade((length-1-i)/(rate*release))*musicLevel(amount?.[i] ?? 0);
    out[2*i]*=v;
    out[2*i+1]*=v;
  }
  if(cut!=null && out.subarray(2*samples(cut),2*samples(resume)).some(Boolean))
    throw Error('Music crossed the countdown');
  if(quiet!=null && out.subarray(2*samples(quiet)).some(Boolean))
    throw Error('Music crossed the quiet choice');
  return out;
}


const gains={tap:.62,tick:.58,pop:.63,bite:.84,pet:.81,star:.93,paper:.56};
function soundtrack(scene,n,events,bank) {
  const active=events.filter(([t])=>Number.isFinite(t)&&t>=0&&samples(t)<n)
    .sort((a,b)=>a[0]-b[0]);
  const voice=render(active.filter(e=>e[1]==='say'||e[1]==='stop'),n,bank);
  const near=proximity(events,n);
  const music=score(scene,n,events,bank,near);
  const out=new Float32Array(music);
  const actions=near.amount?new Float32Array(2*n):out;
  const {quiet,cut,resume}=timing(scene,n,events,bank);
  const ordinary=new Set(['start','win','hush']);
  // Keep interaction sounds in their native lanes. Only the shutter is
  // allowed to sound between the count and the end of the laugh.
  const lanes=new Map();
  for(const [at,action,id] of active) {
    if(action==='hush' || (action==='sfx'&&id==='hush')){
      for(const lane of lanes.values()) lane.push([at,null]);
      continue;
    }
    if(action!=='sfx'||ordinary.has(id)||at>=quiet) continue;
    if(cut!=null && at>=cut && at<resume && id!=='snap') continue;
    const key=WeekAudio.lane(id);
    if(!lanes.has(key)) lanes.set(key,[]);
    lanes.get(key).push([at,id]);
  }
  for(const lane of lanes.values()) {
    for(const [i,[at,id]] of lane.entries()) {
      if(!id)continue;
      const pcm=WeekAudio.effect(id);
      const boundary=lane[i+1]?.[0]??n/rate;
      const count=Math.min(pcm.length,samples(boundary)-samples(at));
      const tail=Math.min(count,samples(.008));
      for(let j=count-tail;j<count;j++) pcm[j]*=fade((count-1-j)/tail);
      play(actions,at,pcm.subarray(0,count),gains[id]??.87);
    }
  }
  // Only an explicit lean sound cue adds foley. Never infer a heartbeat
  // from a pause, a voice line, the animation or the close-up itself.
  addNear(out,2,near.sounds);
  for(let i=0;i<n;i++) {
    const amount=near.amount?.[i]??0;
    if(near.amount){
      const soften=actionLevel(amount);
      out[2*i]+=actions[2*i]*soften;
      out[2*i+1]+=actions[2*i+1]*soften;
    }
    const x=voice[i]*voiceGain*voiceLevel(amount);
    const gain=quiet==null?1:fade((samples(quiet)-i)/(.018*rate));
    out[2*i]=(out[2*i]+x)*gain;
    out[2*i+1]=(out[2*i+1]+x)*gain;
  }
  return {music,out};
}

module.exports={score,soundtrack,timing};
