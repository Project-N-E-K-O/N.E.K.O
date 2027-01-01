'use strict'
;(()=>{
const ui=window.weekUI
const number=(key,n)=>ui[key].replace('{n}',n)
const catalogPage=()=>{location.href='index.html?lang='+window.weekLang+'&day='+day}
const $=id=>document.getElementById(id), desk=$('desk'), canvas=$('stage'), ctx=canvas.getContext('2d',{alpha:false})
const film=+(location.hash.match(/^#film=(\d+)/)?.[1]||0)
if(film)document.body.classList.add('film')
const clamp=(v,a,b)=>Math.max(a,Math.min(b,v)),unit=v=>clamp(v,0,1), smooth=v=>unit(v)**2*(3-2*unit(v)), ease=(a,b,s)=>a+(b-a)*s
let scale=1
function resize(){
 const V=window.visualViewport,w=V?.width||innerWidth,h=V?.height||innerHeight
 scale=Math.min(w/1600,h/900)
 desk.style.transform='scale('+scale+')'
 desk.style.left=((w-1600*scale)/2+(V?.offsetLeft||0))+'px'
 desk.style.top=((h-900*scale)/2+(V?.offsetTop||0))+'px'
 desk.classList.toggle('tiny',scale<.55)
}
resize();addEventListener('resize',resize);visualViewport?.addEventListener('resize',resize)
const log=[],parts={},mounted={},inputs=new WeakSet(),voice=window.voiceBank
let startAt=0,t=0,zero=0,prev=0,last=0,day=1,epoch=0,story=[],i=-1,step={},s={},phase='boot',pending=null,loading=false,paused=false,muted=false,catalog=false
let ac,gain,fx,source,speaker,token=0,lastLine,said=-1,lineAt=-99,sfxUntil=-1,tipEnd=-1
let rig,cat,props,album,toy=null,portrait,pose={},pointer={x:100,y:845},pressed=false,down=null,touches=new Map(),pinch
const custom=new Set(['bite','bonus','pet','petMore','zoom','fade','away','cat','pos','glanceLeft','glanceRight'])
const toyRoute=/^#toy(?:-[bc])?$/.test(location.hash)
const toyChoice=(location.hash.match(/^#toy-([bc])$/)?.[1]||'a')
const nearSources=new Set()
function lean(name){
 if(film){log.push([t,'lean',name]);return}
 if(!ac||!CloseAudio.names.includes(name))return
 const note=ac.createBufferSource()
 note.buffer=CloseAudio.buffer(ac,name)
 note.connect(gain);note.onended=()=>{nearSources.delete(note);note.disconnect()}
 nearSources.add(note);note.start()
}
function endLean(){
 for(const node of nearSources){try{node.stop()}catch{}}
 nearSources.clear()
}
const alternate=film>=8&&film<=14
const initialDay=film?(film===15?4:film===16?7:alternate?film-7:film):+(location.hash.match(/^#day=([1-7])$/)?.[1]||1)
function audioInit(){
 if(film)return
 if(!ac){
  ac=new AudioContext()
  gain=ac.createGain();gain.gain.value=muted?0:.95;gain.connect(ac.destination)
  fx=WeekAudio.create(ac,gain)
  for(const clip of Object.values(voice))if(clip?.src)clip.promise=ac.decodeAudioData(Uint8Array.from(atob(clip.src.split(',')[1]),c=>c.charCodeAt(0)).buffer).catch(()=>null)
 }
 ac.resume().catch(()=>{})
}
function effect(name){if(!name)return;if(film)log.push([t,'sfx',name]);else fx?.sfx(name)}
function music(name){if(film)log.push([t,'music',name]);else fx?.music(name)}
function shut(){
 token++
 if(speaker&&film)log.push([t,'stop'])
 if(source&&ac){try{let at=ac.currentTime;speaker?.level?.gain.setTargetAtTime(0,at,.007);source.stop(at+.03)}catch{}}
 source=null;speaker=null;$('caption').hidden=true
}
function say(id){
 if(!id)return
 shut()
 const clip=voice[id];if(!clip)throw new Error('missing line '+id)
 said=id;lineAt=t;speaker={id,clip,at:t}
 lastLine=id
 const subtitle=$('caption')
 subtitle.style.left=s.toy&&id>=1000?'556px':''
 subtitle.textContent=clip.text;subtitle.hidden=false
 if(step.id==='guess')parts.chat?.do('appendGuess',clip.text)
 if(step.reply)parts.chat?.do('reply',clip.text)
 if(film){log.push([t,'say',id]);return}
 const k=token
 // Start the dub clock with decoded audio, even after a slow local first load.
 speaker.decoding=!!(clip.dubbed&&clip.promise)
 clip.promise?.then(b=>{
   if(k!==token||!speaker)return
   speaker.decoding=false
   if(!b)return
   source=ac.createBufferSource();source.buffer=b
   const level=ac.createGain();level.gain.value=s.toy&&id>=1000?.82:1
   source.connect(level);level.connect(gain);speaker.level=level
   speaker.audioOrigin=ac.currentTime
   source.start()
 })
}
function endVoice(){
 if(speaker&&t-speaker.at>=speaker.clip.duration){speaker=null;source=null;$('caption').hidden=true}
}
function free(which='all'){
 for(const k of Object.keys(parts)){
  if(which!=='all'&&k!==which)continue
  const p=parts[k];delete parts[k];p.destroy?.();mounted[k]?.remove();delete mounted[k]
 }
 lessonHighlight.clear()
}
async function mount(key){
 const n=key==='ice'?'chat':key
 free(n)
 const el=document.createElement('div');el.className='week-host';el.dataset.part=n
 $('widgets').appendChild(el);mounted[n]=el
 const rev=epoch
 let part
 const options=iceOptions[day]
 part=await WeekParts[n](el,(action,value)=>{
   if(rev!==epoch||!part||parts[n]!==part)return
   if(action==='move'){
     const f=n==='chat'?el.querySelector('iframe')?.contentDocument:null
     const local=f?toStage(value.x,value.y,f):value
     point(local.x,local.y)
     return
   }
   accept(action,value)
 },{...(key==='ice'?{question:voice[options[0]].text}:{}),choices:options?.slice(1),tour:s.gaze?'gaze':'main',day,anchor:parts.controls?.targets().social})
 if(epoch!==rev){part.destroy();el.remove();return}
 parts[n]=part
 for(const frame of el.querySelectorAll('iframe'))if(frame.contentDocument)listen(frame.contentDocument)
}
function bounds(el){
 if(!el||!el.isConnected)return null
 let r=el.getBoundingClientRect()
 if(!r.width||!r.height)return null
 for(let f=el.ownerDocument?.defaultView?.frameElement;f;f=f.ownerDocument?.defaultView?.frameElement){
  const b=f.getBoundingClientRect(),sx=b.width/f.offsetWidth,sy=b.height/f.offsetHeight
  r=new DOMRect(b.left+(r.left+f.clientLeft)*sx,b.top+(r.top+f.clientTop)*sy,r.width*sx,r.height*sy)
 }
 return r
}
function targetEl(key){
 if(key==='begin')return $('begin')
 for(let p of Object.values(parts).reverse()){let el=p.targets?.()[key];if(el&&bounds(el))return el}
 return null
}
function pos(el){
 const r=bounds(el),stage=desk.getBoundingClientRect()
 return r?{x:(r.x+r.width/2-stage.x)/scale,y:(r.y+r.height/2-stage.y)/scale}:null
}
function toStage(x,y,doc=document){
 const f=doc.defaultView?.frameElement,bb=desk.getBoundingClientRect()
 if(f){let r=f.getBoundingClientRect();x=r.left+x*r.width/f.offsetWidth;y=r.top+y*r.height/f.offsetHeight}
 return {x:(x-bb.left)/scale,y:(y-bb.top)/scale}
}
function mark(key){
 const el=targetEl(key),r=bounds(el)
 if(!r||r.x<0||r.y<0||paused||catalog||s.accepted||nowAge()<.09){lessonHighlight.clear();return}
 const circle=['star','send','plus','sugar','paw','inspire','lock','social','micArrow','closeMic','rest','close','sill','stop','play','dismiss','few'].includes(key)
 lessonHighlight.point(r,circle?'circle':'rect',el)
}
function point(x,y){pointer={x,y};s.moved=t}
function wantKey(){
 const w=step.want
 if(w==='chatChoice')return s.auto==='B'?'two':'one'
 if(w==='option')return s.auto
 return w||''
}
function allowed(){
 const w=step.want
 switch(w){
 case 'bonus':return ['sugar']
 case 'petMore':return ['paw']
 case 'option':return ['A','B']
 case 'chatChoice':return ['one','two']
 case 'few':return ['few','frequency']
 default:return [w]
 }
}
function notify(txt){$('tip').textContent=txt;$('tip').hidden=false;tipEnd=t+1.75}
function listen(doc){
 if(inputs.has(doc))return;inputs.add(doc)
 for(const type of ['pointermove','pointerdown','pointerup','pointercancel'])doc.addEventListener(type,e=>{
  if(paused||catalog||s.toy)return
  const v=toStage(e.clientX,e.clientY,doc)
  if(type==='pointermove'||type==='pointerdown')point(v.x,v.y)
  if(type==='pointerdown')pressed=true
  else if(type==='pointerup'||type==='pointercancel')pressed=false
 },{capture:true,passive:true})
 const guard=e=>{
  if(doc===document&&!$('widgets').contains(e.target))return
  if(!e.isTrusted)return
  const item=e.target.closest?.('button,input,textarea,a,select,label,[role="button"],[role="option"],[role="switch"],[tabindex]')
  if(!item&&e.type!=='click')return
  const matches=allowed().some(k=>{const el=k&&targetEl(k);return el&&(el===item||el.contains(e.target)||item?.contains(el))})
  if(phase!=='run'||s.accepted||paused||catalog||(!matches&&item)){
   if(phase==='run'&&step.want&&!paused&&!film&&e.type==='click'&&!s.accepted)notify(ui.highlight)
   e.preventDefault();e.stopImmediatePropagation()
  }
 }
 for(const event of ['pointerdown','mousedown','click'])doc.addEventListener(event,guard,true)
 doc.addEventListener('keydown',e=>{
  if(e.key==='Escape'){
   e.preventDefault();e.stopImmediatePropagation()
   if(catalog){menu(false);return}
   if(paused){pause(false);return}
   if(s.toy){endToy();return}
   if(phase==='run'&&s.tool){
    if(['bonus','sugar','petMore','paw'].includes(step.want))accept(s.tool,false)
    else if(step.want==='bite'||step.want==='pet'){backTool();return}
    parts.chat?.do('drop');return
   }
   if(phase==='run'&&step.want==='close'){targetEl('close')?.click();return}
   if(!loading)menu(true)
  }
  if(paused||phase!=='run'||e.repeat)return
  if(step.want==='pos'&&['ArrowLeft','ArrowRight'].includes(e.key)){
   e.preventDefault();point(989,475);s.selected=true
  }
  if(e.key==='Enter'&&custom.has(step.want)&&doc===document&&(!e.target.closest?.('button'))){
    e.preventDefault();demonstrate()
  }
 },true)
}
function backTool(){
 parts.chat?.do('drop');s.tool=''
 const find=step.want==='bite'?'sugar':'paw'
 request(story.findIndex(o=>o.id===find))
}
function accept(k,value=true){
 if(day===4&&step.id==='community'&&k==='close'){s.socialSeen=true;return}
 if(phase!=='run'||s.accepted||paused||loading||!allowed().includes(k))return
 if(k==='history'&&value!==(step.id==='openHistory'))return
 if(k==='plus'&&!value||k==='inspire'&&!value)return
 if(k==='lock'&&value!==(step.id==='lock'))return
 if(k==='sugar'||k==='paw'){
  if(step.id==='drop'||step.id==='pawDrop'||step.want==='bonus'||step.want==='petMore'){
    if(value)return
    s.tool=''
  }else if(value)s.tool=k
  else return
 }
 if(k==='one'||k==='two')s.option=k==='one'?'A':'B'
 if(k==='A'||k==='B')s.option=k
 if(['A','B','one','two'].includes(k)){
   s.lastChoice=s.option
   if(day===7)s.line=s.option==='A'?weekPhoto.captionA:weekPhoto.captionB
 }
 if(k==='play')s.play=t
 if(k==='close'&&day===4){s.socialSeen=true}
 effect(k==='stop'?'stop':k==='sugar'||k==='paw'?'pop':'tap')
 ack()
}
function ack(){
 if(!s.accepted){
   s.accepted=true;s.when=t;lessonHighlight.clear()
   const receipt=({
     openHistory:[ui.history,ui.read], paw:[ui.paw,ui.pawNext],
     fade:[ui.found,''], sugar:[ui.lollipop,ui.give],
     fill:[window.weekPhoto?.after,ui.fixed], saveMemory:[ui.updated,ui.unsent]
   })[step.id]
   if(receipt){
     $('action').textContent=receipt[0]
     $('detail').textContent=receipt[1];$('detail').hidden=!receipt[1]
     $('next').hidden=true
   }
 }
}
function hit(x,y){
 if(phase!=='run'||paused||loading||s.accepted)return
 const k=step.want
 if(['bite','bonus','pet','petMore'].includes(k)){
  if(!rig.hit(x,y)||((k==='pet'||k==='petMore')&&y>478)){
    if(!film)notify(k==='pet'||k==='petMore'?ui.pet:ui.candy)
    return
  }
  if(k==='bite'||k==='bonus'){s.bites++;effect('bite')}
  else {s.petSide=x<1030?-1:1;effect('pet')}
  s.hitAt=t;s.hitPoint={x,y};s.hitTool=s.tool;ack()
  }else if(k==='cat'&&cat.hit(x,y)){
   if(nowAge()>=3.14)ack()
   else s.queueCat=true
 }else if(k==='pos'){
   if(Math.hypot(x-989,y-473)<=194){point(x,y);s.selected=true;effect('tap');ack()}
   else if(!film)notify(ui.pose)
 }
 else if(k==='fade'&&rig.hit(x,y))s.hover=t-1.05
}
function zoomBy(f){
 if(step.want!=='zoom'||s.accepted||paused)return
 const size=clamp(s.size*f,1810,3310)
 if(Math.abs(size-s.size)<.001)return
 s.size=size
 s.lastZoom=t
 if(t-s.tick>.14){effect('tick');s.tick=t}
}
listen(document)
canvas.addEventListener('pointerdown',e=>{
 if(paused||loading||s.toy)return
 down=toStage(e.clientX,e.clientY);touches.set(e.pointerId,down)
 if(e.pointerType!=='mouse')canvas.setPointerCapture(e.pointerId)
 if(touches.size===2){let [a,b]=touches.values();pinch=Math.hypot(a.x-b.x,a.y-b.y);down=null}
})
canvas.addEventListener('pointermove',e=>{
 if(!touches.has(e.pointerId))return
 touches.set(e.pointerId,toStage(e.clientX,e.clientY))
 if(touches.size===2&&pinch){let[a,b]=touches.values(),length=Math.hypot(a.x-b.x,a.y-b.y);zoomBy(length/pinch);pinch=length}
 if(step.want==='pos'&&e.pointerType!=='mouse')s.selected=true
})
canvas.addEventListener('pointerup',e=>{
 const p=toStage(e.clientX,e.clientY)
 if(down&&Math.hypot(p.x-down.x,p.y-down.y)<34)hit(p.x,p.y)
 touches.delete(e.pointerId);pinch=null;down=null
})
canvas.addEventListener('pointercancel',()=>{touches.clear();pinch=down=null})
canvas.addEventListener('wheel',e=>{
 if(step.want!=='zoom')return
 e.preventDefault()
 const p=toStage(e.clientX,e.clientY)
 if(!rig.hit(p.x,p.y)){notify(ui.wheel);return}
 zoomBy((1+Math.min(.08,Math.abs(e.deltaY)/1000))**(e.deltaY>0?-1:1))
},{passive:false})

function nowAge(){return t-startAt}
function choice(){
 if(step.id==='cover')return {key:'begin',mode:'click',...pos($('begin')),delay:alternate?1.02:2.14}
 const key=wantKey()
 if(step.point)return {key:'focus',mode:'move',x:step.point[0],y:step.point[1],delay:.8}
 if(!key||s.accepted)return {key:'',mode:'hold'}
 const o={key,mode:step.mode||'click',delay:step.delay||1.06}
 const at={
   glanceLeft:[598,385],glanceRight:[1460,413],bite:[1040,479],bonus:[1041+(s.bites===1?-28:16),473],pet:[954,275],petMore:[1116,268],
   zoom:[1023,468],fade:[1010,408],away:[1447,322],cat:[900,490],pos:[991,474]
 }[key]
 if(at)return {...o,x:at[0],y:at[1]}
 const el=targetEl(key),p=pos(el)
 if(p&&['A','B','one','two'].includes(key))p.x+=bounds(el).width*.386/scale
 return p?{...o,...p}:{...o,key:''}
}
function capStatus(){
 const waiting=choice()
 return {step:step.id,done:phase==='end',...waiting,day,age:nowAge(),accepted:s.accepted,branch:s.option}
}
function motion(){
 if(phase!=='run'||s.accepted||paused)return
 let {x,y}=pointer
 if(step.want==='glanceLeft'||step.want==='glanceRight'){
   const left=step.want==='glanceLeft'
   if((left?x<740:x>1290)&&y>220&&y<730&&nowAge()>.8){ack();effect('tick')}
 }else if(step.want==='fade'){
  if(rig.hit(x,y)&&nowAge()>.12){
   if(s.hover==null)s.hover=t
   if(t-s.hover>1.16){s.faded=true;ack();effect('wink')}
  }else s.hover=null
 }else if(step.want==='away'&&s.faded&&!rig.hit(x,y)&&nowAge()>.15){s.faded=false;ack()}
 else if(step.want==='zoom'&&s.size<=2185&&t-s.lastZoom>.32){ack()}
}
function request(index){
 if(loading)return
 pending=index
}
function setCard(){
 const el=$('help'), visible=!!step.action&&!step.showAt
 el.hidden=!visible
 $('topic').textContent=ui['topic'+day]
 $('progress').textContent=number('progress',day)
 $('action').textContent=step.action||''
 $('detail').textContent=step.detail||''
 $('detail').hidden=!step.detail
 $('next').hidden=!(step.want||step.skip)
 $('next').textContent=step.skip?(step.id==='offer'?ui.later:step.skip==='decline'?ui.noPhoto:ui.skip):ui.demo
 $('skip').textContent=s.extra?ui.back:ui.skipDay
 if(s.gaze)$('topic').textContent=ui.gaze
 if(s.replay)$('topic').textContent=ui.replay
 if(step.id==='choice')$('topic').textContent=ui.chooseReply
 if(s.toy){
   $('topic').textContent=ui.toy
   $('progress').textContent=ui.free
   $('skip').textContent=s.directToy?ui.endToy:ui.back
 }
 if(matchMedia('(pointer: coarse)').matches){
   if(step.want==='response')$('detail').textContent=ui.touchEdit
   if(step.want==='zoom')$('action').textContent=ui.touchZoom
   if(step.want==='pos')$('action').textContent=ui.touchAvatar
   if(step.want==='away')$('action').textContent=ui.touchAway
   if(step.want==='fade')$('action').textContent=ui.touchFade

 }
}
function setPose(p){pose={x:p.x,y:p.y,h:p.h,alpha:p.alpha??1}}
async function enter(index){
 const rev=epoch
 loading=true;pending=null
 if(speaker)shut()
 while(story[index]?.when&&!story[index].when(s))index++
 if(index>=story.length){finish();loading=false;return}
 step=story[i=index]
 s.accepted=false;s.when=0;s.hover=null;s.selected=false
 startAt=t
 said=-1;lastLine=null
 $('tip').hidden=true
 $('cover').hidden=true;$('finish').hidden=true
 $('pause').hidden=false
 desk.classList.toggle('dialog',step.place==='dialog')
 if(step.remove)free(step.remove)
 if(step.fold)parts.chat?.do('hideTools')
 if(step.open)await mount(step.open)
 if(rev!==epoch)return
 if(step.id==='unlock')s.faded=false
 if(step.id==='spark')s.play=t
 if(step.id==='chase')s.tool=''
 if(step.id==='decline'){s.prize=false;s.line='';album.clear()}
 if(step.id==='zoom')s.lastZoom=t
 if(step.note&&step.note!==s.note){s.note=step.note;s.noteAt=t}
 if(step.album&&!s.album)s.albumAt=t
 s.album=!!step.album
 if(film)log.push([t,'beat',step.id])
 s.effects=[...(step.noises||[])]
 for(const [at,name,amt=1] of step.acts||[]){
   if(name==='duang')for(const offset of [.59,1.06,1.43])s.effects.push([at+offset,'bounce'])
   if(name==='hop'&&amt>.72)s.effects.push([at+.64,'bounce'])
   if(name==='pounce'&&amt>.68&&!step.noises)s.effects.push([at+.29,'pounce'])
 }
 s.effects.sort((a,b)=>a[0]-b[0])
 if(step.music)music(step.music)
 if(step.fx)effect(step.fx)
 if(step.id==='hush')fx?.hush(true)
 const num=typeof step.voice==='function'?step.voice(s):step.voice
 s.num=num
 const clip=voice[num], dub=clip?.dubbed===true, duration=clip?.duration||0
 s.min=Math.max(step.hold??0,(step.pre||0)+(num?duration+(step.linger??.24):0))
 // A long dragon line must finish before the preview cue, not after its status clears.
 if(dub&&step.id==='play'){
   step={...step,showAt:Math.max(.45,duration-.84),delay:duration+.36}
 }
 if(step.id==='count'){
   // Encoder retains up to 120 ms of silence. Place the shutter after the final number.
   s.shutter=dub?Math.max(.4,duration-.12):2.10
   s.min=Math.max(s.min,(step.pre||0)+s.shutter+.54)
 }
 s.since=performance.now()
 setCard()
 loading=false
}
async function openDay(d){
 epoch++;loading=true;phase='cover';free();shut();fx?.hush();toy?.destroy();toy=null;endLean()
 t=0;prev=0;last=0;startAt=0;pending=null
 day=d;story=makeStory(day,alternate);i=-1;step={id:'cover'}
 album.clear()
 s={line:'',auto:alternate?'B':'A',option:'',lastChoice:'',socialSeen:false,accepted:false,hover:null,faded:false,bites:0,tool:'',hitAt:-100,flash:-100,hitTool:'',size:3100,selected:false,moved:-10,tick:-1,play:-20,album:false,lastZoom:-1,prize:false,effects:[]}
 rig.reset();pressed=false;down=null;touches.clear()
 $('help').hidden=$('finish').hidden=$('tip').hidden=$('caption').hidden=true
 $('cover').hidden=false;$('leave').onclick=jump;$('begin').disabled=false;$('begin').textContent=ui.open
 $('introTitle').textContent=ui.tutorial+' · '+number('progress',day)
 $('lead').textContent=chapters[day][1];$('intro').textContent=chapters[day][2]
 $('length').hidden=true;$('note').textContent=chapters[day][3];$('leave').textContent=ui.skipDay
 if(film===15||film===16){
   const gaze=film===15
   $('lead').textContent=gaze?ui.gaze:ui.replay
   $('introTitle').textContent=number('extra',day)
   $('intro').textContent=gaze?ui.gazeHint:ui.replayHint
   $('note').textContent=gaze?ui.gazeNote:ui.replayNote
 }
 if(alternate){
   $('lead').textContent=chapters[day][0]
   $('introTitle').textContent=number('alt',day)
   $('intro').textContent=iceOptions[day][2]
   $('note').textContent=''
   $('begin').textContent=ui.try
 }
 $('chapters').hidden=true;$('pause').hidden=$('again').hidden=true;$('choose').hidden=false
 desk.classList.remove('dialog','paused');catalog=paused=false
 setPose({x:1054,y:360,h:1830})
 loading=false
 draw()
}
function start(){
 if(phase!=='cover'||loading)return
 audioInit()
 phase='run';$('cover').hidden=true;$('again').hidden=false
 if(!film&&toyRoute&&day===1&&s.directToy){startToy();return}
 if(film===15){s.extra=true;s.gaze=true;story=gazeLesson()}
 if(film===16){s.extra=true;s.replay=true;story=replayLesson()}
 music('day'+day);if(!alternate)effect('start')
 request(0)
}
function finish(skip=false){
 if(s.extra){skip=false;s.gaze=false;s.replay=false;s.extra=false;step={id:'done',album:s.prize};s.album=s.prize;s.albumAt=t-.6}
 free();shut();phase='end'
 if(skip){fx?.hush();s.prize=false;s.album=false;s.note=null;s.tool='';step={id:'skip'}}
 $('cover').hidden=$('help').hidden=$('pause').hidden=true
 $('finish').hidden=false;$('finish').classList.toggle('photo',day===7)
 $('endTitle').textContent=number(skip?'skipped':'finished',day)
 $('review').textContent=ui.review
 $('talk').hidden=!!film||skip
 $('talk').textContent=ui.reply
 $('gaze').hidden=!!film||![1,4,7].includes(day)||skip
 $('gaze').textContent=day===7?ui.replay:day===4?ui.gaze:ui.toy
 $('follow').hidden=film&&day===7
 $('follow').textContent=number('next',day+1)
 $('save').hidden=!s.prize
 $('choose').hidden=false
 desk.classList.remove('dialog')
 $('again').hidden=true
 if(s.directToy){
   $('endTitle').textContent=ui.toyDone
   $('review').textContent=number('next',1)
   $('gaze').textContent=ui.toyAgain
   $('talk').hidden=$('follow').hidden=true
 }
}
function jump(){
 if(s.toy){endToy();return}
 if(phase==='run'||phase==='cover'){pending=null;epoch++;loading=false;finish(true)}
}
function choose(d){pause(false);openDay(d).catch(fail)}
function pause(on){
 paused=on
 desk.classList.toggle('paused',paused);$('pause').textContent=on?ui.resume:ui.pause
 if(on){lessonHighlight.clear();ac?.suspend()}else ac?.resume()
 for(const node of Object.values(mounted))node.inert=on
 last=performance.now()
}
function menu(on){
 if(loading||film)return
 catalog=on;pause(on)
 $('chapters').hidden=!on
 if(on)$('chaptersBody').querySelector('[data-id="'+day+'"]')?.focus()
}
function reset(){
 audioInit();choose(day)
}
function startToy(){
 phase='run';s.toy=true;s.extra=true;startAt=t;pending=null;s.accepted=false;s.effects=[];s.num=0
 step={id:'toy',action:ui.toyAction,detail:ui.toyDetail}
 toy=createSpringToy({canvas,rig,lean,variant:toyChoice,point:e=>toStage(e.clientX,e.clientY),effect,say:id=>{if(speaker)return false;say(id);return true},now:()=>t})
 $('pause').hidden=false;setCard()
}
function endToy(){if(paused)pause(false);toy?.destroy();endLean();toy=null;s.toy=false;pressed=false;down=null;touches.clear();finish()}
$('gaze').onclick=()=>{
 if(phase!=='end'||loading)return
 audioInit();catalog=false;pause(false)
 $('finish').hidden=true;$('again').hidden=false
 if(day===1){startToy();return}
 s.extra=true;s.gaze=day===4;s.replay=day===7;phase='run';story=s.gaze?gazeLesson():replayLesson();i=-1
 music('day'+day);request(0)
}
$('talk').onclick=()=>{
 if(phase!=='end'||loading)return
 audioInit();catalog=false;pause(false)
 s.extra=false;s.auto=s.lastChoice==='A'?'B':'A';s.option='';s.album=false;s.prize=false;s.line='';s.note=null;album.clear()
 phase='run';story=makeStory(day,true);i=-1
 $('finish').hidden=true;$('again').hidden=false
 music('day'+day);request(0)
}
$('begin').onclick=start;$('skip').onclick=$('leave').onclick=jump
$('pause').onclick=()=>{if(catalog)menu(false);else pause(!paused)}
$('mute').onclick=()=>{muted=!muted;$('mute').textContent=muted?ui.unmute:ui.mute;if(gain)gain.gain.value=muted?0:.95}
$('again').onclick=$('review').onclick=()=>{if(s.toy){pause(false);toy?.destroy();toy=null;endLean();shut();startToy()}else reset()}
$('choose').onclick=catalogPage;$('resume').onclick=()=>menu(false)
$('follow').onclick=()=>{if(day<7)choose(day+1);else location.href=window.weekLang+'-week2.html#8'}
$('save').onclick=()=>{
 if(!s.prize)return
 const img=album.exportPhoto({line:s.line})
 const link=document.createElement('a');link.download=weekPhoto.download
 link.href=img.toDataURL('image/png');link.click()
 notify(ui.saved)
}
for(let d=1;d<=7;d++){
 const b=document.createElement('button');b.className='nk-btn nk-btn--ghost';b.dataset.id=d
 b.textContent=number('next',d)+' · '+chapters[d][0]
 b.onclick=()=>choose(d);$('chaptersBody').appendChild(b)
}
function demonstrate(){
 s.demoUntil=t+.61
 if(phase!=='run'||s.accepted||loading)return
 if(step.id==='offer'){s.socialSeen=true}
 if(step.skip){if(step.id==='count'&&s.prize)return
   const next=story.findIndex(o=>o.id===step.skip)
   if(next>=0)request(next);return
 }
 let {x,y,key}=choice()
 if(!key||x===undefined){notify(ui.wait);return}
 point(x,y)
 if(custom.has(key)){
  if(key==='zoom'){s.size=1875;s.lastZoom=t;return}
  if(key==='fade'){s.hover=t-1.02;return}
  if(key==='pos'){s.selected=true;ack();return}
  if(key==='cat'&&nowAge()<3.15){s.queueCat=true;return}
  if(key==='away')return
  hit(x,y)
 }else{
  const el=targetEl(key)
  if(!el)return
  if(key==='response')parts.memory?.do('response')
  else if(key==='fill')parts.memory?.do('fill')
  else el.click()
 }
}
$('next').onclick=demonstrate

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
// Retarget only speech-led choreography. The original gesture keyframes,
// input windows, physical impacts, silent acting and Live2D lip clock stay intact.
function actingAge(){
 const age=nowAge(),clip=voice[s.num]
 if(!clip?.dubbed||phase!=='run'||s.toy)return age
 if(step.id==='count'){
   const before=step.pre||0
   return before+Math.max(0,said===710?t-lineAt:0)*2.10/s.shutter
 }
 // Durations in seconds of the original recorded performances.
 const source={chase:3.27,promise:3.275,left:1.34,photoRun:2.175}[step.id]
 if(!source)return age
 const pre=step.pre||0
 return Math.min(age,pre)+Math.max(0,age-pre)*source/clip.duration
}
function renderPose(){
 const a=actingAge()
 const p=WeekAct.framePose(step,day,s,pointer,t,a)
 const r=1-Math.exp(-clamp(t-prev,0,.1)*10.6)
 for(const key of ['x','y','h','alpha'])pose[key]=ease(pose[key],p[key],key==='alpha'&&step.note!=='note'?1:r)
 const result=WeekAct.action({...p,...pose},step,s,t,a,cat)
 if(step.note==='morph'||step.note==='return'||step.id==='bonk')setPose(result)
 if(s.toy&&toy)return toy.pose(result,t)
 return result
}
function draw(){
 const a=nowAge(),id=step.id
 bg()
 if(step.note)cat.draw(ctx,t,{mode:step.note,age:t-s.noteAt,alpha:1})
 const p=renderPose()
 if(s.toy&&p.intimacy){
   const light=p.intimacy.flush*.52+p.intimacy.soft*.17
   const glow=ctx.createRadialGradient(950,353,83,950,393,819)
   glow.addColorStop(0,'#fff9e7');glow.addColorStop(.39,'#ffe3d7');glow.addColorStop(.81,'#ffded430');glow.addColorStop(1,'#fefef800')
   ctx.save();ctx.globalAlpha=light;ctx.fillStyle=glow;ctx.fillRect(0,0,1600,900);ctx.restore()
 }
 rig.draw(ctx,t,p,speaker?.clip||null,speaker?t-speaker.at:0)
 const anchors=rig.anchors()
 WeekAct.paint(ctx,step,s,portrait,anchors,pointer,t,actingAge())
 if(s.toy)toy?.draw(ctx,t)
 if(id==='count'&&said===710&&t-lineAt>=s.shutter&&!s.prize){
   album.capture(ctx.canvas)
   if(voice[710].dubbed)s.min=Math.max(s.min,a+.42)
   s.prize=true;s.flash=t
   effect('snap')
   $('next').hidden=true
 }
 if(id==='fade'&&s.hover!=null&&!s.faded){
   const progress=unit((t-s.hover)/1.14)
   ctx.save();ctx.strokeStyle='#5695bd';ctx.lineWidth=4;ctx.lineCap='round';ctx.beginPath();ctx.arc(pointer.x,pointer.y,26,-Math.PI/2,-Math.PI/2+progress*2*Math.PI);ctx.stroke();ctx.restore()
 }
 if(step.frame){
   props.frame(ctx,t,{rect:album.rect,ready:id==='count'||id==='pose'&&s.accepted,flashAge:t-s.flash,alpha:1})
 }
 if(step.album&&s.prize){
   album.draw(ctx,t,{x:416,y:470,width:725,angle:-.027,line:s.line,age:t-s.albumAt})
 }
 const hasProp=s.tool&&!(s.tool==='sugar'&&s.bites===3)
 let propPoint=pointer
 if(s.tool==='sugar'&&s.bites>0&&t-s.hitAt<1.15){
    const k=smooth((t-s.hitAt)/.17)*(1-smooth((t-s.hitAt-.63)/.42))
    propPoint={x:pointer.x+92*k,y:pointer.y+36*k}
 }
 if(s.tool||(t-s.hitAt<1.24))props.draw(ctx,t,{tool:s.tool,pt:propPoint,pressed,bites:s.bites,hitPoint:s.hitPoint,hitAge:t-s.hitAt,hitTool:s.hitTool,head:anchors.head,mouth:anchors.mouth,inRange:rig.hit(pointer.x,pointer.y)})
 canvas.style.cursor=hasProp?'none':custom.has(step.want)?'pointer':'default'
 const cur=$('cur')
 const visible=(film||s.demoUntil>t)&&!hasProp&&!step.frame&&id!=='count'&&!s.toy&&!s.prize&&(!!step.want||!!step.point||id==='chase'||id==='bonk'&&a<.29)
 cur.hidden=!visible&&!(id==='pose'&&film)
 if(!cur.hidden){
   cur.style.left=(pointer.x-5)+'px';cur.style.top=(pointer.y-4)+'px';cur.classList.toggle('pressed',pressed)
 }
 if(t>tipEnd)$('tip').hidden=true
 if(phase==='run'&&!paused){
   let key=step.mark||wantKey()
   if(custom.has(key)||['option','chatChoice'].includes(step.want))key=''
   if(key&&(!step.showAt||a>=step.showAt))mark(key);else lessonHighlight.clear()
 }else lessonHighlight.clear()
}
function fail(e){
 console.error('week:',e)
 $('note').textContent=ui.error
 $('tip').textContent=ui.error;$('tip').hidden=false
}
async function tick(stamp){
 if(loading||paused||catalog)return capStatus()
 prev=t;t=stamp
 endVoice()
 if(pending!==null)await enter(pending)
 if(phase==='run'&&!s.toy){
  if(step.showAt&&nowAge()>=step.showAt)$('help').hidden=false
  if(s.num&&said!==s.num&&nowAge()>=(step.pre||0))say(s.num)
  while(s.effects?.length&&s.effects[0][0]<=nowAge())effect(s.effects.shift()[1])
  if(s.queueCat&&step.want==='cat'&&nowAge()>3.15){ack();s.queueCat=false}
  motion()
  const satisfied=!step.want||(s.accepted&&t-s.when>=(step.post??.16))
  if(satisfied&&nowAge()+.00001>=s.min&&!speaker&&(step.id!=='count'||s.prize))await enter(i+1)
 }
 draw()
 return capStatus()
}
let liveStamp=0
async function run(now){
 const delta=liveStamp?clamp((now-liveStamp)/1000,0,.086):0
 liveStamp=now
 if(!paused&&!loading&&!catalog&&!speaker?.decoding){
  let next=t+delta
  if(speaker?.audioOrigin!=null)next=Math.max(t,speaker.at+ac.currentTime-speaker.audioOrigin)
  await tick(next)
 }
 requestAnimationFrame(x=>run(x).catch(fail))
}
async function boot(){
 const options=await Promise.all([createYuiRig(),createWeekCat(),createWeekProps(),createWeekAlbum()])
 ;[rig,cat,props,album]=options
 if(!window.profilePortrait)throw Error('Missing profile picture')
 portrait=new Image()
 portrait.src=window.profilePortrait
 await portrait.decode()
 await openDay(initialDay)
 if(!film){
   if(toyRoute){
     s.directToy=true;$('lead').textContent=ui.toyLead
     $('introTitle').textContent=ui.toy+' · '+toyChoice.toUpperCase()
     $('intro').textContent=ui.toyIntro;$('note').textContent=ui.toyAction
     $('begin').textContent=ui.try;$('leave').textContent=ui.catalog;$('leave').onclick=catalogPage
   }
   requestAnimationFrame(x=>run(x).catch(fail))
 }
}
window.week={log,tick,state:capStatus,ready:boot().catch(e=>{fail(e);throw e})}
})()
