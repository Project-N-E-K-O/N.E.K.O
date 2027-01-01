'use strict';

// Run the actual player and poses against independent frame and audio clocks.
// A blocked frame advances Web Audio. A user pause freezes it.
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const rainTiming=require('./rain-timing.js');
const scripts=['epilogue.js','stage.js'].map(file=>
  new vm.Script(fs.readFileSync(path.join(__dirname,'..',file),'utf8'),{filename:file}));
const lang='zh-CN',timing=rainTiming(lang),frame=1/60;

async function run({before=.31,stall=0,pause=false}={}){
  let wall=0,audio=0,suspended=false,draw,pick,blink=0;
  const played=new Map(),bank={};
  for(let id=1501;id<=1512;id++){
    bank[id]={duration:id===1510?4:3,cues:[[0,'a'],[1,'b'],[2,'c']],src:'data:audio/mp3;base64,'+btoa(String(id))};
  }
  class AudioContext {
    get currentTime(){return audio}
    async suspend(){suspended=true}
    async resume(){suspended=false}
    createGain(){return {gain:{},connect(){}}}
    async decodeAudioData(bytes){
      const id=Number(Buffer.from(bytes).toString());
      return {id,duration:bank[id].duration};
    }
    createBufferSource(){
      return {connect(){},start(when=0){
        assert(!played.has(this.buffer.id),'a cue played twice');
        this.startTime=Math.max(when,audio);
        played.set(this.buffer.id,this);
      },stop(when=0){this.stopTime=Math.max(when,audio)}};
    }
  }
  const elements=new Map();
  const element=()=>({ownerDocument:document,style:{},classList:{toggle(){}},getContext(){return {}},
    appendChild(){},setAttribute(){},focus(){},getBoundingClientRect(){return {width:10,height:10,x:0,y:0}}});
  const document={body:{},defaultView:{},addEventListener(){},createElement:element,getElementById(id){
    if(!elements.has(id))elements.set(id,element());
    return elements.get(id);
  }};
  const control=()=>({do(){},frame:{contentDocument:document},targets:()=>({one:element(),two:element()})});
  const player={
    stageLanguage:lang,rainTiming,document,AudioContext,atob,URLSearchParams,innerWidth:1600,innerHeight:900,
    location:{hash:'#15',search:'?scene=pick'},devicePixelRatio:1,addEventListener(){},requestAnimationFrame(fn){draw=fn},
    WeekAudio:{create:()=>({music(){},sfx(){}})},ShelterAudio:{create:()=>()=>{}},YuiTakes:{[lang]:{ui:{},bank}},
    WeekParts:{chat(_host,cb){pick=cb;return control()},next15:control},lessonHighlight:{clear(){}},drawPlatform(){},
    createYuiRig:()=>({draw(_ctx,_t,p){
      if(player.candy.state().id===1511)blink=Math.max(blink,p.intimacy.blink);
    }})
  };
  player.window=player.parent=player;
  vm.createContext(player);
  for(const script of scripts)script.runInContext(player);
  await player.candy.ready;
  const click=id=>document.getElementById(id).onclick();
  const tick=async seconds=>{
    wall+=seconds;
    if(!suspended)audio+=seconds;
    draw(wall*1000);
    await Promise.resolve();
  };
  click('begin');
  let exercised=false;
  while(wall<40&&player.candy.state().name!=='invitation'){
    await tick(frame);
    if(player.candy.state().want==='answer')pick('one');
    const first=played.get(1510);
    if(!first||exercised||audio<first.startTime+first.buffer.duration+timing.gap-before)continue;
    exercised=true;
    if(pause){
      const {age}=player.candy.state();
      click('pause');
      await tick(3);
      assert.equal(player.candy.state().age,age);
      click('pause');
    }
    if(stall)await tick(stall);
  }
  assert(exercised);
  assert.equal(player.candy.state().name,'invitation');
  for(const id of [1510,1511]){
    const cue=played.get(id);
    assert(cue,'missing line '+id);
    const elapsed=(cue.stopTime??audio)-cue.startTime;
    assert(elapsed>=cue.buffer.duration,'line '+id+' cut off after '+elapsed.toFixed(3)+' s');
  }
  assert(blink>.8,'pickup blink skipped');
  if(!stall){
    const first=played.get(1510);
    const gap=played.get(1511).startTime-first.startTime-first.buffer.duration+timing.tail+timing.pickup;
    assert(Math.abs(gap-2.3)<=frame+.001,'unexpected hold '+gap);
  }
}

test('normal playback keeps the audible hold and both complete lines',()=>run());
test('pausing during the hold preserves both clocks',()=>run({pause:true}));
for(const before of [.31,.18]){
  for(const stall of [.5,1.8]){
    test('stall for '+stall+' s starting '+before+' s before pickup',()=>run({before,stall}));
  }
}
