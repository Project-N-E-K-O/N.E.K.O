'use strict'
;(()=>{
const $=id=>document.getElementById(id),desk=$('desk'),canvas=$('stage'),ctx=canvas.getContext('2d',{alpha:false})
const film=location.hash.startsWith('#film'),alt=location.hash==='#film=10b'
const ui=window.week2UI,words=window.candyWords,day=ui.day.replace('{day}',10)
const voice=window.voiceBank,log=[],clamp=(x,l,h)=>Math.max(l,Math.min(x,h)),unit=x=>clamp(x,0,1),smooth=x=>unit(x)**2*(3-2*unit(x))
const tune={1004:.45,1006:.15,1005:.12,1001:.71,1002:.32,1003:.36}
let scale=1,ac,gain,fx,silent=false,speaker,model,card,chat,chatFrame,loading=true,paused=false,changed=false
let t=0,stamp=0,start=0,focusNext=true,toldReply=false,name='cover',want='',line=0,hasSpoken=false,clean=false,slide=0,told=false,answer='',tipUntil=0,pointer={x:754,y:657},pressed=false
let timing=null,voiceStart=null
const age=()=>t-start
const elapsedVoice=()=>timing&&voiceStart!=null?t-voiceStart:age()-(tune[line]||0)
function resize(){
 const w=innerWidth,h=innerHeight
 scale=Math.min(w/1600,h/900);desk.style.transform='scale('+scale+')'
 desk.style.left=(w-1600*scale)/2+'px';desk.style.top=(h-900*scale)/2+'px'
}
resize();addEventListener('resize',resize)
if(film)document.body.classList.add('film')
function audio(){
 if(film)return
 if(!ac){
  ac=new AudioContext();gain=ac.createGain();gain.gain.value=silent?0:.94;gain.connect(ac.destination);fx=WeekAudio.create(ac,gain)
  // Decode only the current episode. A late decode cannot eat a short line.
  for(const [id,clip] of Object.entries(voice))if(Math.floor(Number(id)/100)===10){
   clip.promise=ac.decodeAudioData(Uint8Array.from(atob(clip.src.split(',')[1]),c=>c.charCodeAt(0)).buffer).catch(()=>null)
  }
 }
 ac.resume().catch(()=>{})
}
function cue(type,id){
 if(film){log.push([t,type,id]);return}
 if(type==='music')fx.music(id)
 else if(type==='sfx')fx.sfx(id)
 else if(type==='lean'&&CloseAudio.names.includes(id)){
  const n=ac.createBufferSource();n.buffer=CloseAudio.buffer(ac,id);n.connect(gain);n.start()
 }
}
const captions=window.week2CandyCaptions
function say(id){
 const clip=voice[id]
 hasSpoken=true;voiceStart=t;speaker={id,clip,at:t}
 $('caption').hidden=false;$('caption').textContent=captions[id][0][1]
 if(film){cue('say',id);return}
 const ref=speaker
 ref.pending=true
 clip.promise.then(b=>{
  ref.pending=false
  if(!b){if(ref===speaker)hint(ui.error);return}
  if(speaker!==ref)return
  const source=ac.createBufferSource();source.buffer=b;source.connect(gain);ref.origin=ac.currentTime;source.start()
 })
}
function bounds(el){
 if(!el)return null
 let r=el.getBoundingClientRect(),f=el.ownerDocument.defaultView.frameElement
 if(f){
  const b=f.getBoundingClientRect(),s=b.width/f.offsetWidth
  r=new DOMRect(b.x+r.x*s,b.y+r.y*s,r.width*s,r.height*s)
 }
 return r
}
function center(el){
 const r=bounds(el),b=desk.getBoundingClientRect()
 return r?{x:(r.x+r.width/2-b.x)/scale,y:(r.y+r.height/2-b.y)/scale}:null
}
function target(){
 return want==='answer'?chat.targets()[alt?'two':'one']:card?.targets()[want]
}
function state(){
 return {name,age:age(),hit:want&&age()>(film&&want==='answer'?.97:.25)&&!paused?center(target()):null,done:name==='end'&&(!film||age()>1.7),want,answer,paused,voice:speaker?.id||0,card:card?.state()}
}
// Only the controls used by the exercise take part in keyboard navigation.
function focusStep(){
 if(film||!focusNext||paused||loading)return
 let el
 if(name==='cover')el=$('begin')
 else if(name==='end')el=$('review')
 else if(want){
  const active=want==='answer'?[chat.targets().one,chat.targets().two]:[target()]
  el=active[0]
  if(!el)return
  for(const item of el.ownerDocument.querySelectorAll('button,input,textarea,select,a[href],[contenteditable],[tabindex]')){
   item.tabIndex=active.includes(item)?0:-1
  }
  for(const item of active)if(item)item.tabIndex=0
 }
 if(!el)return
 if(el.disabled||!el.getBoundingClientRect().width)return
 el.focus({preventScroll:true})
 focusNext=el.ownerDocument.activeElement!==el
}
function hint(s){
 $('tip').textContent=s;$('tip').hidden=false;tipUntil=t+1.2
}
function help(title,body){
 $('topic').textContent=day+' · '+words.edit;$('progress').textContent=ui.optional
 $('action').textContent=title;$('detail').textContent=body;$('help').hidden=!title
 $('next').hidden=!want||want==='answer'
}
function availability(frame,on){
 const body=frame.contentDocument.body
 if(frame.inert!==!on)frame.inert=!on
 if(!film&&body.inert!==!on){
  if(!on&&document.activeElement===frame)frame.contentDocument.activeElement?.blur()
  body.inert=!on
 }
}
function syncControls(){
 availability(card.frame,desk.classList.contains('edit')&&!paused&&['sugar','variant'].includes(want))
 availability(chatFrame,!paused&&want==='answer')
 focusStep()
}
function showChat(show){
 chat.do('visible',show)
 availability(chatFrame,show&&!paused&&want==='answer')
}
function enter(scene){
 name=scene;start=t;line=0;focusNext=true;hasSpoken=clean=told=false;want='';lessonHighlight.clear()
 $('cover').hidden=name!=='cover';$('finish').hidden=name!=='end';$('tip').hidden=true
 $('again').hidden=$('pause').hidden=name==='cover'||name==='end'
 $('choose').hidden=false
 help('','')
 if(name==='open'){
  line=1004;cue('music','day2');cue('sfx','start')
 }else if(name==='sugar'){
  want='sugar';card.do('center')
  help(words.sugar,words.sugarNote)
 }else if(name==='place'){
  line=1006;cue('sfx','pop')
 }else if(name==='vow'){
  line=1005
 }else if(name==='switch'){
  card.do('focus');want='variant'
  help(words.change,words.changeNote)
 }else if(name==='bite'){
  line=1001;cue('sfx','bite')
 }else if(name==='choice'){
  want='answer';showChat(true)
  help(words.choice,words.choiceNote)
 }else if(name==='restore'){
  card.do('focus')
 }else if(name==='second'){
  want='variant';help(words.second,words.secondNote)
 }else if(name==='a'||name==='b'){
  line=name==='a'?1002:1003
  cue('sfx',name==='a'?'pop':'tick')
 }else if(name==='end'){
  showChat(false);$('endTitle').textContent=answer==='one'?words.endA:words.endB
 }
 timing=window.Week2Timing?.(line,voice[line]);voiceStart=null
}
function onCard(key,value){
 if(paused||loading||key!==want)return
 if(key==='sugar')enter('place')
 if(key==='variant')enter(value?'bite':'a')
}
function onChat(key){
 if(paused||loading||want!=='answer'||!['one','two'].includes(key))return
 answer=key;cue('sfx','tap');enter(key==='one'?'restore':'b')
}
function listen(doc,f){
 const point=e=>{
  const b=desk.getBoundingClientRect(),r=f?.getBoundingClientRect(),s=f?r.width/f.offsetWidth:1
  pointer={x:((r?.x||0)+s*e.clientX-b.x)/scale,y:((r?.y||0)+s*e.clientY-b.y)/scale}
 }
 doc.addEventListener('pointermove',point,true)
 doc.addEventListener('pointerdown',e=>{point(e);pressed=true},true)
 doc.addEventListener('pointerup',e=>{point(e);pressed=false},true)
 doc.addEventListener('keydown',e=>{if(e.key==='Escape'&&!e.repeat&&name!=='cover'&&name!=='end'){e.preventDefault();e.stopImmediatePropagation();pause(!paused)}},true)
 if(f&&f===chatFrame&&!film){
  const guard=e=>{
   if(want==='answer'&&!loading&&!paused&&name==='choice')return
   if(e.type==='keydown'&&(e.key==='Tab'||e.key==='Escape'))return
   e.preventDefault();e.stopImmediatePropagation()
  }
  for(const event of ['pointerdown','mousedown','click','keydown','keyup','touchstart']){
   doc.defaultView.addEventListener(event,guard,{capture:true,passive:false})
  }
 }
 if(f===card?.frame){
  const block=e=>{
   if(e.key==='Tab')return
   if(!paused&&want&&target()?.contains(e.target)&&!['wheel','touchmove'].includes(e.type)&&(e.type!=='keydown'||e.key==='Enter'||e.key===' '))return
   if(e.type==='click'&&want)hint(ui.press)
   e.preventDefault();e.stopImmediatePropagation()
  }
  for(const k of ['pointerdown','mousedown','click','dblclick','wheel','keydown','touchstart','touchmove','contextmenu'])doc.addEventListener(k,block,{capture:true,passive:false})
 }
}
function advance(){
 const a=age(),q=line?tune[line]:0,d=line?voice[line].duration:0
 if(speaker&&t-speaker.at>=speaker.clip.duration){speaker=null;$('caption').hidden=true}
 if(line&&!hasSpoken&&a>=q)say(line)
 const elapsed=elapsedVoice(),v=timing?timing.score(elapsed):elapsed
 if(speaker){
  const sub=captions[speaker.id].findLast(([at])=>t-speaker.at>=at)[1]
  if($('caption').textContent!==sub)$('caption').textContent=sub
 }
 if(name==='place'&&!clean){
  card.do('place',.68*smooth((v-.04)/.9)+.32*smooth((v-1.28)/.83))
  if(v>=2.17){card.do('clean');clean=true}
 }
 if(['bite','a'].includes(name)&&!clean&&a>.32){card.do('clean');clean=true}
 if(['a','b'].includes(name)&&elapsed>=d-.08&&!toldReply){chat.do('reply',voice[line].text);toldReply=true}
 if(name==='bite'&&v>(timing?.length??d)*.65&&!told){told=true;cue('sfx','oops')}
 if(name==='restore'&&a>.65&&!told){told=true;showChat(false)}
 if(name==='restore'&&a>1.43)enter('second')
 if(name==='a'&&v>2.49&&!told){told=true;cue('lean','in');cue('lean','cloth')}
 if(name==='a'&&v>2.38)showChat(true)
 if(name==='a'&&elapsed>d+.15&&told&&!changed){changed=true;cue('lean','release')}
 if(line&&hasSpoken&&elapsed>d+({open:.07,place:.08,vow:.12,bite:.34,a:1.19,b:1.19})[name]){
  enter(({open:'sugar',place:'vow',vow:'switch',bite:'choice',a:'end',b:'end'})[name])
 }
}
const grad=ctx.createLinearGradient(154,73,1510,810)
grad.addColorStop(0,'#daeffb');grad.addColorStop(.52,'#f9fcfc');grad.addColorStop(1,'#fff0e1')
const halo=ctx.createRadialGradient(1148,386,110,1148,386,746)
halo.addColorStop(0,'#fffbf2ba');halo.addColorStop(.65,'#fffbf21b');halo.addColorStop(1,'#fffbf200')
const clouds=ctx.createLinearGradient(128,650,1399,820)
clouds.addColorStop(0,'#fef8ff17');clouds.addColorStop(.41,'#fae9f84a');clouds.addColorStop(.81,'#fae9f800')
function bg(){
 ctx.fillStyle=grad;ctx.fillRect(0,0,1600,900)
 ctx.fillStyle=halo;ctx.fillRect(0,0,1600,900)
 ctx.fillStyle=clouds;ctx.fillRect(0,0,1600,900)
 const angle=(t*.065)
 for(const [x,w] of [[222,50],[356,24],[494,105]]){
  const a=x+Math.sin(angle)*14
  ctx.beginPath();ctx.moveTo(a,0);ctx.lineTo(a+w,0);ctx.lineTo(a+w-390,900);ctx.lineTo(a-390,900);ctx.closePath()
  ctx.fillStyle='rgba(255,255,255,.11)';ctx.fill()
 }
}

function render(){
 const a=age(),elapsed=elapsedVoice(),v=timing?timing.score(elapsed):elapsed
 const d=timing?.length??voice[line]?.duration??0,ratio=d?v/d:0
 const gestureAge=timing?v+(tune[line]||0):a
 const q=x=>smooth((gestureAge-x)/.71)
 const to=({open:q(.065),sugar:1,place:1,vow:1,switch:1,bite:1-q(.65*d+.51),restore:q(.66),second:1,a:1-q(1.89)})[name]||0
 slide=to
 const side=slide>.15
 desk.classList.toggle('edit',side)
 card.frame.style.transform='translateX('+((1-slide)*85)+'px)'
 card.frame.style.opacity=slide
 card.do('visible',slide>.002)
 syncControls()
 const p={x:1055-777*slide,y:376+108*slide,h:1990-565*slide,smile:.32,blush:.08,headX:0,tilt:2,headY:0,bodyTilt:0,focus:.32,gx:0,gy:0}
 const transit=Math.sin(Math.PI*slide)
 p.y-=transit*48;p.spring=.38*transit
 p.bodyTilt=transit*(name==='bite'||name==='a'?-4:4)
 if(side){p.lookAt={x:892,y:402};p.focus=.82*slide;p.tilt=6*slide}
 const jump=(b,k=1)=>{
  const r=gestureAge-b
  if(r>=0&&r<.92){
   const t1=unit(r/.37)
   p.y+=k*(13*Math.sin(2*Math.PI*t1)-55*Math.sin(Math.PI*t1)**3+9*(r>.37?Math.sin(19*(r-.37))*Math.exp(-6*(r-.37)):0))
   p.spring=k*(r<.37?-.43*Math.cos(11*r):.34*Math.cos(16*r)*Math.exp(-5*(r-.37)))
  }
 }
 if(name==='cover'){p.tilt=-3;p.smile=.46;p.wink=a>1.35&&a<1.73}
 if(name==='open'){p.blush=.25;p.tilt=5+3*Math.sin(a*2.1);p.star=ratio>.58&&ratio<.84?.68:0}
 if(name==='sugar'||name==='switch'||name==='second'){
  const at=center(target());if(at){p.lookAt=at;p.focus=.77}
  p.headY=2;p.smile=.25
 }
 if(name==='place'){
  jump(.08,.75);p.smile=.65;p.headX=5;p.headY=3
  p.lookAt={x:911+49*(1-smooth(v/2.04)),y:433+82*(1-smooth(v/2.05))};p.focus=.9
  p.nod=v>2.32&&v<2.67?.77:0;p.tilt=-4;p.wink=v>2.34&&v<2.68
 }
 if(name==='vow'){
  delete p.lookAt;p.focus=.91;p.shy=.23;p.tilt=-5;p.smile=.19
  p.headY=ratio<.49?1:4;p.shake=v>1.52&&v<2.17?.73:0
  p.squint=.72*smooth((v-.69)/.26)*(1-smooth((v-1.22)/.15))
 }
 if(name==='bite'){
  jump(.12,1.24)
  if(a<.49){p.squeeze=true;p.squint=.8;p.chew=1;p.tilt=-7;p.blush=.64}
  else if(v<2.63){p.wide=.53;p.headY=3;p.shake=v>1.77&&v<2.55?.83:0;p.tilt=-6}
  else{delete p.lookAt;p.focus=.83;p.gx=ratio<.79?.51:0;p.gy=-.1;p.blush=.8;p.shy=.65;p.tilt=4;p.headY=-3;p.smile=.32}
 }
 if(name==='choice'){p.shy=.46;p.tilt=-6;p.focus=.8;p.lookAt={x:500,y:493}}
 if(name==='restore'){p.smile=.63}
 if(name==='a'){
  jump(1.21,.95);p.star=v>.88&&v<1.69?.84:0;p.smile=.75
  if(v>1.8&&v<2.58){p.nod=.95;p.squint=.48}
  if(v>2.58){
   const m=unit((v-2.58)/(d+.98-2.58))
   NearYui.apply(p,{dir:-1,variant:'c',peak:1.05,end:3.28},m*3.28)
   p.y+=11*smooth(m*4)*(1-smooth((m-.75)*4))
  }
 }
 if(name==='b'){
  p.blush=.63;p.headX=4;p.tilt=-7;p.smile=.6;p.wink=v>3.54&&v<3.92
  if(v>2.2&&v<3.08){p.squint=.87;p.y+=Math.sin((v-2.2)*16)*4.4}
  p.nod=v>3.14&&v<3.81?.6:0
  p.shy=ratio<.58?.46:0
 }
 if(name==='end'){p.blush=.5;p.tilt=4;p.smile=.7;p.wink=a>.25&&a<.58}
 bg()
 model.draw(ctx,t,p,speaker?.clip||null,speaker?t-speaker.at:0)
 const rect=want==='answer'&&!film?null:bounds(target())
 if(rect&&a>.13&&!paused)lessonHighlight.point(rect,want==='sugar'?'circle':'rect',target())
 else lessonHighlight.clear()
 const cur=$('cur')
 cur.hidden=!film||(!want&&name!=='cover'&&!(a<.16&&['open','place','bite','a','b','restore'].includes(name)))
 cur.style.left=(pointer.x-5)+'px';cur.style.top=(pointer.y-4)+'px';cur.classList.toggle('pressed',pressed)
 if(t>tipUntil)$('tip').hidden=true
}
function tick(time){if(!paused&&!loading){t=time;advance();render()}return state()}
function loop(now){
 let delta=stamp?clamp((now-stamp)/1000,0,.09):0;stamp=now
 const clock=speaker?.pending?t:speaker?.origin==null?t+delta:Math.max(t,speaker.at+ac.currentTime-speaker.origin)
 tick(clock);requestAnimationFrame(loop)
}
function pause(p){
 paused=p;desk.classList.toggle('paused',p);$('pause').textContent=p?ui.unpause:ui.pause
 if(p){
  ac?.suspend();lessonHighlight.clear();syncControls();$('pause').focus({preventScroll:true})
 }else{
  // The next Enter belongs to the active step, even before the next frame.
  focusNext=true;syncControls();ac?.resume()
 }
}
function back(){location.href='index.html?lang='+encodeURIComponent(window.weekLang)+'&day=10'}
function reset(){location.reload()}
async function boot(){
 $('introTitle').textContent=ui.week+' · '+day
 $('intro').textContent=words.intro;$('note').textContent=words.note
 $('talk').hidden=$('follow').hidden=false
 $('follow').onclick=()=>{location.hash='11';location.reload()}
 $('choose').onclick=$('skip').onclick=$('talk').onclick=$('leave').onclick=back
 $('again').onclick=$('review').onclick=reset
 $('pause').onclick=()=>pause(!paused)
 $('next').onclick=()=>{if(!paused&&want&&want!=='answer')target().click()}
 $('mute').onclick=()=>{silent=!silent;if(gain)gain.gain.value=silent?0:.94;$('mute').textContent=silent?ui.sound:ui.mute}
 const note=document.createElement('div');note.className='nk-card nk-popup__body'
 const info=document.createElement('p');info.textContent=words.finish;note.appendChild(info)
 $('finish').insertBefore(note,$('finish').querySelector('footer'))
 const host=()=>{let el=document.createElement('div');el.className='week-host';$('widgets').appendChild(el);return el}
 const left=host(),right=host()
 ;[model,card,chat]=await Promise.all([
  createYuiRig(),WeekParts.candy(right,onCard,{left:574,top:63,height:713,width:980,animated:true}),
  WeekParts.chat(left,onChat,{day:10,question:voice[1001].text,choices:window.answers})
 ])
 chatFrame=left.querySelector('iframe')
 if(!film){chatFrame.tabIndex=-1;card.frame.tabIndex=-1}
 showChat(false);card.do('visible',false)
 for(const f of [card.frame,chatFrame])listen(f.contentDocument,f)
 listen(document,null)
 enter('cover');loading=false
 $('begin').disabled=false;$('begin').textContent=words.begin
 $('begin').onclick=()=>{if(name==='cover'){audio();enter('open')}}
 tick(0);if(!film)requestAnimationFrame(loop)
}
window.candy={state,tick,log,ready:boot().catch(e=>{$('note').textContent=ui.error;throw e})}
})()
