'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {cueTimes,checkStoryAudio,files}=require('./audit.cjs');
const {films}=require('../gallery/program.cjs');

function story(cut){
  const events=films[cut].map((id,i)=>[i*5,'say',id]);
  events.push([6.06,'beat','rain'],[9.4,'beat','stop-rain'],[35.5,'beat','home'],
    [44,'guide','open'],[44,'beat','teach']);
  if(cut==='b')events.push([23,'beat','thunder']);
  events.sort((a,b)=>a[0]-b[0]);
  const invitation={name:'invitation',voice:0,want:'guide'};
  const states=[
    {click:true},{click:true,want:'answer',clickAt:23,name:'line-1505',id:1505},
    {...invitation,t:42},{...invitation,t:44,click:true,clickAt:44},
    {click:true,want:'enter',t:47},{click:true,want:'story'},{click:true,want:'close'},
    {answer:cut==='a'?'one':'two'}
  ];
  const bank={1502:{cues:[[0],[.5],[1]]},1510:{cues:[[0],[.5]],duration:2.85},1511:{duration:1.6}};
  return {events,states,bank};
}

for(const cut of ['a','b'])test(cut+' waits for 1511 and a silent invitation before opening the guide',()=>{
  const {events,states,bank}=story(cut);
  const check=log=>cueTimes(cut,log,states,bank);
  assert.equal(check(events).length,10);
  assert.throws(()=>check(events.filter(e=>e[2]!==1511)),/branch or order/);
  assert.throws(()=>check(events.concat([[43,'say',1511]])),/branch or order/);
  assert.throws(()=>check(events.filter(e=>e[1]!=='guide')),/explicit guide/);
  assert.throws(()=>check(events.map(e=>e[2]===1512?[43,'say',1512]:e)),/precede the lesson/);
  for(const gap of [1.8,2.30]){
    bank[1510].duration=5-gap;
    assert.throws(()=>check(events),/media gap/);
  }
  bank[1510].duration=2.85;
  states[2].voice=1511;
  assert.throws(()=>check(events),/silent invitation/);
  states[2].voice=0;
  states[2].t=41;
  assert.throws(()=>check(events),/silent invitation/);
});

test('decoded speech pause includes both clip margins and stays quiet after the reply',()=>{
  const rate=48000;
  const events=[[0,'say',1510],[3.15,'say',1511],[5,'guide','open']];
  const track=new Float32Array(5*rate);
  track.fill(.1,0,.9*rate);
  track.fill(.1,3.20*rate,4.05*rate);
  const check=()=>checkStoryAudio(track,events,{1511:{duration:1}},'fixture');
  assert(Math.abs(check()-2.30)<.006);
  track.fill(.1,4.6*rate,4.7*rate);
  assert.throws(check,/audio before the guide click/);
  track.fill(0,4.5*rate);
  track.fill(.1,2*rate,2.1*rate);
  assert.throws(check,/audible pause/);
});

test('eight languages retain 33 recordings each and 320 spoken lines across 48 films',()=>{
  const languages=['zh-CN','zh-TW','en','es','ja','ko','pt','ru'];
  const expected=languages.flatMap(lang=>
    ['a','b','live','first','daily','meet'].map(cut=>'clips/'+lang+'-'+cut+'.mp4'));
  assert.deepEqual(files.filter(name=>name.endsWith('.mp4')).sort(),expected.sort());
  const live=cueTimes('live',[[6.9,'say',8],[13,'say',4],[19,'say',5]],[],{});
  const ids=[...Object.values(films).flat(),...live.map(e=>e[2])];
  assert.equal(ids.length*languages.length,320);
  for(const lang of languages){
    const {voice}=require('../locales/'+lang+'.json');
    assert.equal(Object.keys(voice).length,33,lang);
    assert(ids.every(id=>voice[id]?.trim()),lang+' missing a spoken line');
    if(lang==='zh-CN')assert.equal(voice[1511].split('|').join(''),'刚才那句，是剧本里的。');
  }
});
