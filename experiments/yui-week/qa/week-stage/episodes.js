'use strict';
// The localized copy and the timing of the rehearsal stay independent.
window.secondWeekEpisode=function(day){
 const copy=window.week2EpisodeCopy[day] || {};
 const {topic,intro,note,button,finish,lesson}=copy;
 const ep={scenes:[],song:[0,1,4,2,3,6,2,7][day-7]};
 if(!topic)return ep; // Day 10 has a dedicated sticker pilot.
 Object.assign(ep,{topic,intro,note,button,finish,lesson});
 const add=(name,data)=>ep.scenes.push({name,...data});
 const line=(name,id,options={})=>add(name,{id,pre:.16,gap:.31,...options});
 const wait=(name,duration,options={})=>add(name,{duration,...options});
 const tap=(key,options={})=>{
  const [action,note]=copy[key];
  add(key,{view:'ui',want:key,action,note,delay:.15,...options});
 };
 const chat=()=>add('choice',{view:'chat',want:'answer',action:copy.choice[0],note:copy.choice[1],delay:.96});
 const reply=(opts={})=>line('reply',day*100+2,{pre:.33,view:'chat',response:true,gap:1.08,...opts});
 const ui={view:'ui'};
 if(day===8){
  line('photo',801,{pre:1.32,prop:'photo',gap:.6})
  chat()
  reply({gap:.6})
  line('nameAsk',804,{idB:805,view:'ui',pre:.79,gap:.25})
  tap('profile')
  tap('nickname',{only:'one'})
  tap('save',{only:'one',delay:.52})
  tap('close',{only:'two',delay:1.08})
  wait('sign',3.2,{prop:'sign'})
 }
 if(day===9){
  line('blocked',904,{prop:'journey',pre:.33})
  line('shift',905,{view:'ui',pre:.66})
  tap('peek')
  tap('close',{delay:.35})
  wait('table',1.37,{prop:'journey'})
  tap('drag',{view:'drag',prop:'journey',delay:.24})
  line('peekLine',901,{prop:'journey',pre:.52,gap:.43})
  chat()
  reply({gap:.62})
  tap('pull',{view:'drag',prop:'journey',only:'two',delay:.34})
  wait('late',1.52,{prop:'journey'})
 }
 if(day===11){
  line('offer',1104,{prop:'sweet',pre:.37})
  line('mistake',1105,{view:'ui',pre:.55})
  tap('profile')
  tap('entry',{delay:.47})
  tap('why',{delay:.5})
  line('source',1101,{view:'ui',pre:.57,mark:'source',gap:.22})
  chat()
  reply({gap:.55})
  tap('dismiss',{only:'one',delay:.82})
  tap('edit',{only:'one',delay:.35})
  tap('fill',{only:'one',delay:.37})
  tap('save',{only:'one',delay:.97})
  wait('corrected',2.22,{...ui,only:'one'})
  wait('both',1.25,{prop:'sweet',only:'two'})
 }
 if(day===12){
  line('pack',1204,{prop:'bag',pre:.28,gap:.95})
  line('door',1201,{view:'ui',pre:.6})
  tap('send')
  tap('confirm',{delay:.56})
  wait('saved',3.33,{...ui,mark:'saved'})
  line('welcome',1205,{prop:'bag',pre:.76,gap:.32})
  chat()
  reply({gap:.66})
  wait('packed',2.11,{prop:'packed'})
 }
 if(day===13){
  line('time',1304,{prop:'clock',pre:.46})
  line('seconds',1305,{view:'ui',pre:.32,gap:.67})
  tap('export')
  tap('all',{delay:.47})
  tap('preview',{delay:.38})
  line('request',1301,{view:'ui',pre:1.26,gap:.52})
  chat()
  reply({gap:1.06})
  wait('home',1.31,{prop:'clock'})
 }
 if(day===14){
  line('drawIntro',1404,{pre:.31,gap:.25})
  line('draw',1405,{view:'ui',pre:2.43,gap:.12})
  tap('done')
  line('guess',1401,{view:'ui',pre:.28,gap:.5})
  chat()
  reply({gap:.75})
  wait('keepsake',3.42,{prop:'keepsake'})
 }
 return ep
}
