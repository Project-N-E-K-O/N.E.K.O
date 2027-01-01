'use strict'
;(()=>{
const $=id=>document.getElementById(id),desk=$('desk'),canvas=$('stage'),ctx=canvas.getContext('2d',{alpha:false})
const film=location.hash.startsWith('#film='),alt=location.hash.endsWith('b'),day=window.episodeNo
const copy=window.week2UI, dayName=copy.day.replace('{day}',day)
const ep=secondWeekEpisode(day), info=window.episodeInfo,voice=window.voiceBank
const log=[],clamp=(x,l,h)=>Math.max(l,Math.min(x,h)),unit=x=>clamp(x,0,1),smooth=x=>unit(x)**2*(3-2*unit(x))
const sweet=new Image();sweet.src=window.candyArt
let scale=1,ac,gain,fx,silent=false,speaker,model,card,chat,chatFrame,hostUI,hostChat,loading=true,paused=false,declined=false
let t=0,stamp=0,start=0,focusNext=true,toldReply=false,name='cover',want='',line=0,slide=0,answer='',tipUntil=0,pointer={x:754,y:657},pressed=false
let scene={},index=-1,drag=null,edge=0,fromSlide=0,playing=false,busy=false,demo=null,boardAt=0
let timing=null,voiceStart=null,nearTime=null,made=new Set(),ink=null,sketch=null
const age=()=>t-start
function resize(){
 const w=visualViewport?.width||innerWidth,h=visualViewport?.height||innerHeight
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
  for(const [id,clip] of Object.entries(voice))if(Math.floor(Number(id)/100)===day){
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

function say(id){
 const clip=voice[id]
 playing=true;voiceStart=t;speaker={id,clip,at:t}
 $('caption').hidden=false;$('caption').textContent=clip.cues[0][1]
 if(film){cue('say',id);return}
 const ref=speaker
 ref.pending=true
 clip.promise.then(b=>{
  ref.pending=false
  if(!b){if(ref===speaker)hint(copy.error);return}
  if(speaker!==ref)return
  const node=ac.createBufferSource(),v=ac.createGain();node.buffer=b
  node.connect(v);v.connect(gain);ref.origin=ac.currentTime;ref.node=node
  if(nearTime!=null){
   v.gain.setValueAtTime(1,ac.currentTime+Math.max(0,nearTime))
   v.gain.linearRampToValueAtTime(.785,ac.currentTime+Math.max(.05,nearTime+.6))
  }
  node.start()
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

function picks(){
 if(want==='answer'){
  const c=chat.targets()
  return [c.one,c.two].filter(Boolean)
 }
 if(!want||scene.view==='drag')return []
 const c=card.targets()
 return (want==='confirm'?[c.confirm,c.decline]:[c[want]]).filter(Boolean)
}
function target(){
 if(!want||scene.view==='drag')return null
 if(want==='answer')return chat.targets()[alt?'two':'one']
 return card.targets()[want]
}
function aim(){
 if(!want||paused||busy||age()<(film?scene.delay:.05))return null
 if(scene.view==='drag'){
  return want==='pull'?{x:1460,y:194,dragTo:{x:947,y:377}}:{x:1056,y:399,dragTo:{x:1596,y:403}}
 }
 if(scene.view==='ui'&&slide<.999)return null
 const el=want==='peek'?card.targets().dial:target()
 if(!el||el.disabled||!el.getBoundingClientRect().width)return null
 return center(el)
}
function state(){
 return {day,name,age:age(),hit:aim(),done:name==='end'&&(!film||age()>1.68),want,answer,paused,declined,edge,pos:slide,voice:speaker?.id||0}
}
function availability(frame,on){
 const body=frame.contentDocument.body
 if(frame.inert!==!on)frame.inert=!on
 if(body.inert!==!on){
   if(!on&&document.activeElement===frame)frame.contentDocument.activeElement?.blur()
   body.inert=!on
 }
}
function focusStep(){
 if(film||!focusNext||paused||loading)return
 let el
 if(name==='cover')el=$('begin')
 else if(name==='end')el=$('review')
 else if(want){
  if(age()<.21||(!aim()&&scene.view!=='drag'))return
  if(scene.view==='drag')el=canvas
  else{
   const allowed=picks()
   el=allowed[0]
   if(!el)return
   for(const item of el.ownerDocument.querySelectorAll('button,input,textarea,select,a[href],[contenteditable],[tabindex]')){
    item.tabIndex=allowed.includes(item)?0:-1
   }
   for(const item of allowed)item.tabIndex=0
  }
 }
 if(!el||el.disabled||!el.getBoundingClientRect().width)return
 el.focus({preventScroll:true})
 focusNext=el.ownerDocument.activeElement!==el
}
function hint(s){
 $('tip').textContent=s;$('tip').hidden=false;tipUntil=t+1.2
}

function guide(){
 const el=$('help');el.hidden=!scene.action
 $('topic').textContent=dayName+' · '+ep.topic;$('progress').textContent=copy.optional
 $('action').textContent=scene.action||'';$('detail').textContent=scene.note||''
 $('next').hidden=!want||['answer','confirm'].includes(want)
}
function enter(row){
 scene=row;name=scene.name;want=scene.want||'';line=scene.response?day*100+(answer==='two'?3:2):answer==='two'&&scene.idB?scene.idB:scene.id||0
 timing=window.Week2Timing(line,voice[line]);voiceStart=null
 start=t;made=new Set();playing=busy=toldReply=false;focusNext=true
 fromSlide=slide
 if(scene.name==='choice')chat.do('visible',true)
 if(scene.view!=='chat')chat.do('visible',false)
 nearTime=({802:1.99,1203:2.45,1302:2.69,1403:1.82})[line]??null
 if(timing&&nearTime!=null)nearTime=timing.at(nearTime)
 if(name==='draw')boardAt=t
 if(day===14&&name==='done'){
  const board=card.targets().board
  sketch=document.createElement('canvas');sketch.width=board.width;sketch.height=board.height
  sketch.getContext('2d').drawImage(board,0,0)
 }
 if(name==='end'){
  $('endTitle').textContent=declined?copy.declined:(day===8&&answer==='two'?copy.blank:ep.finish)
  $('summary').textContent=declined?copy.noNote:ep.lesson
 }
 $('cover').hidden=name!=='cover';$('finish').hidden=name!=='end';$('tip').hidden=true
 $('again').hidden=$('pause').hidden=name==='cover'||name==='end'
 $('choose').hidden=false
 lessonHighlight.clear();guide()
}
function next(){
 do{index++}while(ep.scenes[index]?.only&&ep.scenes[index].only!==answer)
 enter(ep.scenes[index]||{name:'end'})
}
function accepted(key,value){
 if(paused||loading||busy||!want)return
 if(want==='confirm'&&key==='decline'){declined=true;cue('sfx','tap');enter({name:'end'});return}
 if(key!==want||value===false)return
 busy=true;cue('sfx',({save:'stamp',confirm:'tick',peek:'wink',done:'paper',preview:'print',drag:'pop',pull:'back'})[key]||'tap')
 next()
}
function onChat(key){
 if(paused||loading||want!=='answer'||!['one','two'].includes(key))return
 answer=key;cue('sfx','tap');next()
}
function listen(doc,f){
 const point=e=>{
  const b=desk.getBoundingClientRect(),r=f?.getBoundingClientRect(),s=f?r.width/f.offsetWidth:1
  pointer={x:((r?.x||0)+s*e.clientX-b.x)/scale,y:((r?.y||0)+s*e.clientY-b.y)/scale}
 }
 doc.addEventListener('pointermove',point,true)
 doc.addEventListener('pointerdown',e=>{point(e);pressed=true},true)
 doc.addEventListener('pointerup',e=>{point(e);pressed=false},true)
 doc.defaultView.addEventListener('keydown',e=>{
  if(e.key==='Escape'&&!e.repeat&&name!=='cover'&&name!=='end'){
   e.preventDefault();e.stopImmediatePropagation();pause(!paused)
  }else if(!f&&scene.view==='drag'&&e.target===canvas&&e.key==='Enter'&&!paused){e.preventDefault();helpMe()}
 },true)
 if(!f)return
 const guard=e=>{
  if(day===14&&scene.name==='draw'&&!e.isTrusted&&e.target===card.targets().board)return
  if(e.type==='keydown'&&(e.key==='Tab'||e.key==='Escape'))return
  if(!loading&&!paused&&!busy&&want&&(f===chatFrame)===(want==='answer')){
   const ok=picks().some(el=>el===e.target||el.contains(e.target))
   if(ok&&!['wheel','touchmove'].includes(e.type))return
   if(day===8&&want==='nickname'&&e.target.closest?.('label')?.htmlFor==='practice-nickname')return
   if(e.type==='click'&&want!=='answer')hint(copy.press)
  }
  e.preventDefault();e.stopImmediatePropagation()
 }
 for(const event of ['pointerdown','mousedown','click','keydown','keyup','touchstart','touchmove','wheel','contextmenu']){
  doc.defaultView.addEventListener(event,guard,{capture:true,passive:false})
 }
}
function helpMe(){
 if(paused||!want||want==='answer'||want==='confirm')return
 if(scene.view==='drag'){demo={at:t,from:edge,to:1-edge};return}
 if(target())target().click()
}
canvas.addEventListener('pointerdown',e=>{
 if(scene.view!=='drag'||paused||demo)return
 if(!YuiEdge.hit(model,pointer.x,pointer.y)){hint(copy.drag);return}
 canvas.setPointerCapture(e.pointerId);drag={x:pointer.x,from:edge,id:e.pointerId};e.preventDefault()
})
canvas.addEventListener('pointermove',e=>{
 if(drag&&drag.id===e.pointerId&&!paused)edge=unit(drag.from+(pointer.x-drag.x)/520)
})
function endDrag(e){
 if(!drag||e.pointerId!==drag.id)return
 const ok=!paused&&e.type==='pointerup'&&(want==='drag'?pointer.x>1555||edge>.967:edge<.74)
 const home=drag.from;drag=null
 if(ok){demo={at:t,from:edge,to:home?0:1,quick:true}}
 else{edge=home;pressed=false;if(!paused)hint(want==='drag'?copy.right:copy.inward)}
}
canvas.addEventListener('pointerup',endDrag)
canvas.addEventListener('pointercancel',endDrag)

function once(id,test,fn){if(test&&!made.has(id)){made.add(id);fn()}}
function elapsedVoice(){
 return timing&&voiceStart!=null?t-voiceStart:age()-(scene.pre||0)
}
function advance(){
 const a=age(),duration=line?voice[line].duration:0
 if(speaker&&t-speaker.at>=speaker.clip.duration){speaker=null;$('caption').hidden=true}
 if(line&&!playing&&a>=(scene.pre||0))say(line)
 const rel=elapsedVoice()
 if(speaker){
  const sub=speaker.clip.cues.findLast(([at])=>t-speaker.at>=at)[1]
  if($('caption').textContent!==sub)$('caption').textContent=sub
 }
 if(name==='reply'&&!toldReply&&rel>=duration-.09){toldReply=true;chat.do('reply',voice[line].text)}
 if(nearTime!=null){
  once('in',rel>nearTime,()=>cue('lean','in'))
  if(line===1302)once('pulse',rel>nearTime+.2,()=>cue('lean','pulse'))
  once('release',rel>duration+.1,()=>cue('lean','release'))
 }
 if(name==='photo')once('flip',a>.59,()=>cue('sfx','paper'))
 if(name==='sign'&&answer==='one')once('stamp',a>1.88,()=>cue('sfx','stamp'))
 if(name==='blocked')once('ah',rel>(timing?timing.at(1.78):1.78),()=>cue('sfx','oops'))
 if(name==='pack')once('door',rel>duration+.08,()=>cue('sfx','doorbell'))
 if(name==='packed')once('in',a>.92,()=>cue('sfx','pop'))
 if(name==='keepsake')once('flip',a>.79,()=>cue('sfx','paper'))
 if(demo){
   const u=unit((t-demo.at)/(demo.quick?.29:.89))
   edge=demo.from+(demo.to-demo.from)*smooth(u)
   if(u>=1){demo=null;accepted(want,true);return}
 }
 if(scene.duration&&a>=scene.duration)next()
 else if(line&&playing&&rel>=duration+(scene.gap||0)){
  // The native drawing board needs 2.91s after the pen lands even when
  // the localized interjection finishes before the final stroke.
  if(timing&&name==='draw'&&a<3.83)return
  next()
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
 const a=age(),v=elapsedVoice(),d=line?voice[line].duration:0
 const wantUI=scene.view==='ui'
 const easing=smooth(a/.72)
 slide=fromSlide+((wantUI?1:0)-fromSlide)*easing
 const keys=!!want&&want!=='answer'&&wantUI
 desk.classList.toggle('edit',slide>.08)
 card.do('visible',slide>0)
 hostUI.style.opacity=slide
 hostUI.style.transform='translateX('+((1-slide)*62)+'px)'
 const paperReply=[1303,1402,1403].includes(line)
 hostChat.style.opacity=scene.view==='chat'?(paperReply?1-smooth((v-.29)/.34):1):0
 if(day===11){
  const zoom=name==='source'?smooth((a-.49)/.73):name==='choice'?1-smooth(a/.66):0
  card.frame.style.transformOrigin='97% 2.25%'
  card.frame.style.transform='scale('+(1+zoom*1.015)+')'
  hostUI.style.clipPath='inset(63px 46px 124px 574px round 22px)'
 }
 availability(card.frame,keys&&!paused&&slide>=.998)
 availability(chatFrame,!paused&&want==='answer')
 if(wantUI&&slide>.86&&day===11&&(want||scene.mark))once('center',true,()=>card.do('center',want||scene.mark))
 if(day===13&&name==='request')card.do('zoom',smooth((a-.46)/.48))
 if(day===14&&wantUI){
  card.do('tick',t-boardAt)
  if(name==='draw'&&a>.84){
   const u=unit((a-.85)/2.91)
   const pt=card.do('draw',u)
   const r=bounds(card.targets().board),box=desk.getBoundingClientRect()
   ink=u<1&&pt&&r?{x:(r.left+r.width*pt.x-box.x)/scale,y:(r.top+r.height*pt.y-box.y)/scale}:null
  }
  if(name==='guess')once('cat',v>=.04,()=>card.do('guess'))
 }
 focusStep()
 bg()
 const close=YuiSecondAct({model,ctx,scene,name,day,answer,t,a,v,line,d,slide,edge,nearTime,timing,ink,sweet,sketch,
  aim:want&&scene.view==='ui'?center(target()):scene.mark?center(card.targets()[scene.mark]):null,speaker})
 desk.classList.toggle('short-answer',!!close)
 $('caption').classList.toggle('near',!!close)
 const guideEl=name==='source'||want==='answer'&&!film?null:scene.mark?card.targets()[scene.mark]:target()
 const rect=bounds(guideEl)
 if(rect&&rect.width>0&&a>.13&&!paused&&(!wantUI||slide>.995))lessonHighlight.point(rect,'rect',guideEl)
 else lessonHighlight.clear()
 canvas.style.cursor=scene.view==='drag'?(drag?'grabbing':'grab'):'default'
 const cursor=$('cur')
 cursor.hidden=(!film&&!ink)||(!ink&&!want&&name!=='cover'&&a>.11)
 const pt=ink||pointer
 cursor.style.left=(pt.x-5)+'px';cursor.style.top=(pt.y-4)+'px';cursor.classList.toggle('pressed',pressed||!!ink)
}
function tick(time){if(!paused&&!loading){t=time;advance();render();if(t>tipUntil)$('tip').hidden=true}return state()}
function loop(now){
 let delta=stamp?clamp((now-stamp)/1000,0,.09):0;stamp=now
 const clock=speaker?.pending?t:speaker?.origin==null?t+delta:Math.max(t,speaker.at+ac.currentTime-speaker.origin)
 tick(clock);requestAnimationFrame(loop)
}
function pause(p){
 paused=p;desk.classList.toggle('paused',p);$('pause').textContent=p?copy.unpause:copy.pause
 if(p){
  ac?.suspend();lessonHighlight.clear();availability(card.frame,false);availability(chatFrame,false);$('pause').focus({preventScroll:true})
 }else{
  // Restore the active frame before the next keyboard event, without
  // changing story time or starting another voice.
  availability(card.frame,!!want&&scene.view==='ui'&&slide>=.998)
  availability(chatFrame,want==='answer')
  focusNext=true;focusStep();ac?.resume()
 }
}

function directory(target){location.href='index.html?lang='+window.weekLang+'&day='+target}
function back(){directory(day)}
function reset(){location.reload()}
async function boot(){
 $('introTitle').textContent=copy.week+' · '+dayName
 $('intro').textContent=ep.intro
 $('note').textContent=ep.note
 $('talk').hidden=false
 $('choose').onclick=$('skip').onclick=$('talk').onclick=$('leave').onclick=back
 $('again').onclick=$('review').onclick=reset
 $('follow').onclick=()=>{if(day===14){directory(15);return} location.hash=String(day+1);location.reload()}
 $('pause').onclick=()=>pause(!paused)
 $('next').onclick=helpMe
 $('mute').onclick=()=>{silent=!silent;if(gain)gain.gain.value=silent?0:.94;$('mute').textContent=silent?copy.sound:copy.mute}
 const note=document.createElement('div');note.className='nk-card nk-popup__body'
 const summary=document.createElement('p');summary.id='summary';note.append(summary)
 $('finish').insertBefore(note,$('finish').querySelector('footer'))
 const host=id=>{let el=document.createElement('div');el.className='week-host';el.id=id;$('widgets').appendChild(el);el.style.opacity='0';return el}
 hostUI=host('panelHost');hostChat=host('iceHost')
 const options={left:574,top:63,height:713,width:980}
 ;[model,card,chat]=await Promise.all([
  createYuiRig(),WeekParts['next'+day](hostUI,accepted,options),
  WeekParts.chat(hostChat,onChat,{day,question:voice[day*100+1].text,choices:info.choices}),YuiKeepsake.ready,sweet.decode()
 ])
 chatFrame=hostChat.querySelector('iframe')
 if(!film){chatFrame.tabIndex=-1;card.frame.tabIndex=-1}
 for(const f of [card.frame,chatFrame])listen(f.contentDocument,f)
 listen(document,null)
 enter({name:'cover'});loading=false
 $('begin').disabled=false;$('begin').textContent=ep.button
 $('begin').onclick=()=>{if(name==='cover'){audio();cue('music','day'+ep.song);cue('sfx','start');next()}}
 tick(0);if(!film)requestAnimationFrame(loop)
}
window.candy={state,tick,log,ready:boot().catch(e=>{$('note').textContent=copy.error;throw e})}
})()
