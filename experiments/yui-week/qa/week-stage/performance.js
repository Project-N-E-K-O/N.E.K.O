'use strict'
// The original gestures were keyframed against the Chinese take. Each row
// holds its phrase starts (excluding zero) and its end. Move the animation
// clock between corresponding cues, never the sound or the lip-sync clock.
window.Week2Timing=(()=>{
 const reference={
  801:[3.207,5.315],802:[1.177,2.597,5.285],803:[2.457,4.415],804:[3.25],805:[1.845],
  901:[1.607,4.007,4.935],902:[2.197,4.635],903:[1.257,3.895],904:[1.877,3.84],905:[1.28],
  1001:[1.75,3.1,4.435],1002:[.9,1.76,3.39,4.795],1003:[3.12,4.3],
  1004:[1.98,3.305],1005:[1.37,2.575],1006:[1.12,2.37,2.915],
  1101:[2.287,4.517,5.63],1102:[1.077,3.115],1103:[1.967,3.21],1104:[2.297,3.795],1105:[2.395],
  1201:[2.237,3.21],1202:[.837,3.14],1203:[3.227,4.835],1204:[1.207,2.737,3.26],1205:[1.277,2.94],
  1301:[.977,2.617,4.15],1302:[3.477,5.38],1303:[2.597,3.827,4.607,5.667,6.66],1304:[1.725],1305:[.845],
  1401:[.977,1.987,4.145],1402:[2.087,3.417,4.955],1403:[2.727,4.405],1404:[1.207,3.105],1405:[2.47]
 }
 const cache=new WeakMap()
 function map(t,src,dst){
  if(t<=0)return t
  const end=src.length-1
  if(t>=src[end])return dst[end]+(t-src[end])
  let i=1
  while(src[i]<t)i++
  const u=(t-src[i-1])/(src[i]-src[i-1])
  return dst[i-1]+u*(dst[i]-dst[i-1])
 }
 // Follow the body of the spoken phrase, with only a slight correction
 // for a breath at either end. Never displace a caption boundary.
 function emphasis(clip,start,end){
  const mid=(start+end)/2,frames=clip.frames,fps=clip.fps
  if(!frames?.length||!fps||end-start<.45)return mid
  let sum=0,weighted=0
  for(let i=Math.ceil(start*fps);i<end*fps&&i<frames.length;i++){
   const level=Math.max(0,(frames[i]?.[0]||0)-.009)
   sum+=level;weighted+=level*i/fps
  }
  if(!sum)return mid
  const radius=Math.min(.115,(end-start)*.09)
  return mid+Math.max(-radius,Math.min(radius,(weighted/sum-mid)*.6))
 }
 function timing(id,clip){
  id=Number(id)
  if(clip?.dubbed!==true||!reference[id])return null
  if(cache.has(clip))return cache.get(clip)
  const ref=reference[id],times=(clip.cues||[]).map(pair=>pair[0])
  // Missing internal boundaries can still be timed as a single utterance.
  const aligned=times.length===ref.length&&times[0]===0&&times.every((x,i)=>
    Number.isFinite(x)&&(!i||x>times[i-1])&&x<clip.duration)
  const src=[0],dst=[0],ends=aligned?ref:[ref.at(-1)]
  for(const [i,x] of ends.entries()){
   const y=aligned?(times[i+1]??clip.duration):clip.duration
   if(id!==1303){
    const mid=(src.at(-1)+x)/2,accent=emphasis(clip,dst.at(-1),y)
    src.push(mid);dst.push(accent)
   }
   src.push(x);dst.push(y)
  }
  const score=t=>map(t,dst,src),at=t=>map(t,src,dst)
  const entry={score,at,length:ref.at(-1)}
  if(id===1303){
   const beats=ref.slice(0,4).map(at)
   entry.beats=beats
   entry.remaining=t=>t<=beats[0]?3:t>=beats[3]?0:3-map(t,beats,[0,1,2,3])
  }
  cache.set(clip,entry)
  return entry
 }
 return timing
})()
const yuiSketchSheet=document.createElement('canvas')
yuiSketchSheet.width=1280;yuiSketchSheet.height=854
function sketchPaper(sketch,angle,left){
 const g=yuiSketchSheet.getContext('2d')
 g.fillStyle='#fffcf4';g.fillRect(0,0,1280,854)
 g.save()
 g.translate(left?355:640,435)
 g.rotate(angle)
 g.globalCompositeOperation='multiply'
 const w=left?864:1014
 g.drawImage(sketch,-w/2,-w*.327,w,w*.75)
 g.restore()
 return yuiSketchSheet
}
window.YuiSecondAct=function({model,ctx,scene,name,day,answer,t,a,v,line,d,slide,edge,nearTime,ink,aim,speaker,sweet,sketch,timing}){
 const elapsed=v,spokenLength=d
 if(timing&&line!==1303){v=timing.score(elapsed);d=timing.length}
 const unit=x=>Math.max(0,Math.min(1,x)),ease=x=>unit(x)**2*(3-2*unit(x))
 const between=(t,a,b)=>ease((t-a)/(b-a))
 const rise=(x,y)=>between(v,x,y)
 const span=(x,y,z,h)=>rise(x,y)*(1-rise(z,h))
 const beat=(start,len=.42)=>v>start&&v<start+len
 const now=t-(speaker?.at??t)
 const p={x:1055-777*slide,y:376+108*slide,h:1990-565*slide,smile:.29,blush:.08,headX:0,tilt:2,headY:0,bodyTilt:0,focus:.32,gx:0,gy:0}
 const transit=Math.sin(Math.PI*slide)
 p.y-=transit*43;p.spring=.43*transit;p.bodyTilt=(scene.view==='ui'?3.4:-3.4)*transit
 const face=(x,y,f=.79)=>{p.lookAt={x,y};p.focus=f}
 const eye=(x=0,y=0)=>{delete p.lookAt;p.focus=.97;p.gx=x;p.gy=y}
 const hop=(b,k=1)=>{
  const u=v-b;if(u<0||u>.94)return
  const m=unit(u/.42)
  p.y+=k*(14*Math.sin(2*Math.PI*m)-57*Math.sin(Math.PI*m)**3+(u>.42?12*Math.sin(19*(u-.42))*Math.exp(-6*(u-.42)):0))
  p.spring+=k*(u<.42?-.48*Math.cos(11*u):.42*Math.cos(17*u)*Math.exp(-6*(u-.42)))
 }
 const wash=(weight,fn)=>{ctx.save();ctx.globalAlpha=unit(weight);fn();ctx.restore()}
 const show=ease(a/.37)
 if(scene.prop==='photo'||scene.prop==='sign'||scene.prop==='keepsake'){
   const signed=scene.prop==='sign',final=scene.prop==='keepsake'
   const flip=final?1-between(a,.75,1.73):signed?1:between(a,.73,1.42)
   const reverseArt=final&&sketch?sketchPaper(sketch,answer==='one'?Math.PI:0,answer==='two'):null
   YuiKeepsake.draw(ctx,t,{flip,reverseArt,name:signed&&answer==='one'?between(a,.65,2.08):0,alpha:final?1:show*(1-slide),scale:final?1:.984+.016*show})
   face(475,485,.74)
   if(signed||final){if(a>2.07){eye();p.wink=a>2.3&&a<2.69;p.smile=.73;p.blush=.5;p.tilt=-5}}
 }
 if(day===14&&name==='reply'&&sketch){
   const reverseArt=sketchPaper(sketch,line===1402?Math.PI*rise(.63,1.56):0,line===1403)
   YuiKeepsake.draw(ctx,t,{flip:1,alpha:rise(.57,1.03),reverseArt})
 }
 if(scene.prop==='journey'||(day===9&&scene.view==='chat')){
   const small=name==='choice'?between(a,0,.68):name==='reply'?1:name==='pull'||name==='late'&&answer==='one'?1-between(a,0,.56):0
   const fade=name==='table'?between(a,.661,1.01):name==='blocked'?show:1
   wash(fade,()=>DayThings.draw(ctx,'journey',{x:864+94*small,y:456+125*small,t,scale:1-.52*small}))
 }
 if(scene.prop==='bag'||scene.prop==='packed'){
   const u=scene.prop==='packed'?between(a,.29,1.18):0
   wash(show*(1-slide),()=>DayThings.draw(ctx,'bag',{x:425,y:464,t,progress:u}))
   face(640-u*226,527-160*Math.sin(Math.PI*u),.72)
   if(name==='packed'){p.smile=.68;p.tilt=-6;if(a>1.15){p.nod=.56;eye()}}
 }
 if(scene.prop==='sweet'){
  wash(show,()=>{
   ctx.translate(437,427+8*Math.sin(t*3.1));ctx.rotate(-.36+.08*Math.sin(t*2.7))
   ctx.shadowColor='rgba(158,72,83,.16)';ctx.shadowBlur=17;ctx.shadowOffsetY=11
   ctx.drawImage(sweet,-163,-163,326,326)
  })
  face(436,450,.67)
 }
 if(scene.prop==='clock'||line===1303){
   const clock=scene.prop==='clock'?name==='home'?0:10:timing?timing.remaining(elapsed):v<2.48?3:v<3.62?3-(v-2.48)/1.14:v<4.55?2-(v-3.62)/.93:v<5.60?1-(v-4.55)/1.05:0
   const alpha=line===1303?(timing?between(elapsed,Math.min(.66,timing.beats[0]*.3),Math.min(1.19,timing.beats[0]*.85)):rise(.66,1.19)):name==='home'&&answer==='two'?1:show
   wash(alpha,()=>DayThings.draw(ctx,'clock',{x:411,y:451,scale:1.08,t,seconds:clock}))
 }
 if(slide>.49){
  face(ink?.x||aim?.x||957,ink?.y||aim?.y||391,.78*slide)
  p.tilt=5*slide;p.smile=.22
 }
 if(name==='cover'){p.smile=.54;p.wink=a>1.3&&a<1.64;p.tilt=-3}
 if(name==='choice'){face(437,482,.64);p.tilt=-4;p.blush=.37;p.smile=.46}
 if(name==='end'){p.smile=.62;p.blush=.54;p.tilt=-3;p.wink=a>.54&&a<.82}
 if(line===801){p.tilt=6-11*rise(.76,1.24);p.smile=.56;if(v>1.36)eye();p.wink=beat(4.29,.32)}
 if(line===802){
   if(v<.9)face(415,396,.76);else eye()
   hop(1,.64);p.smile=.71;p.blush=.49*rise(.72,1.66)
 }
 if(line===803){p.tilt=-6+14*rise(1.68,2.24);p.smile=.69;p.shy=.39;p.wink=beat(3.52)}
 if(line===804||line===805){if(v<1.2)face(801,348);else eye();p.tilt=-5;p.smile=.57;p.blush=.48;p.nod=beat(2.36)?.59:0}
 if(line===904){
  p.tilt=7-13*rise(1.56,1.98);if(v<1.66)face(705,444);else if(v<2.47)eye(.52,-.13);else eye()
  hop(1.78,.93);p.wide=.89*span(1.36,1.66,2.3,2.71);p.shy=.51*rise(2.56,3.12)
 }
 if(line===905){p.tilt=6;hop(.37,.42);p.smile=.45}
 if(line===901){p.headY=-4;p.tilt=-5;p.shake=beat(4,.53)?.61:0;p.squint=.8*span(3,3.25,3.65,3.98);p.blush=.63*rise(2.19,3.14)}
 if(line===902){p.smile=.7;p.wink=beat(3.68,.36);p.tilt=-4;p.nod=beat(3.18)?.54:0}
 if(line===903){p.nod=beat(.3)?.4:0;p.wide=.72*span(2.68,2.94,3.33,3.56);p.shake=beat(2.55,.6)?.54:0}
 if(line===1104){hop(.43,.63);p.smile=.71-.46*rise(1.84,2.44);p.tilt=-5+13*rise(1.64,2.34);if(v>1.69)eye();p.wide=.39*rise(2,2.36)}
 if(line===1105){if(v<1.25)eye();p.wide=.38;p.headY=4}
 if(line===1101){
  p.smile=.21;p.tilt=8-14*rise(2.03,2.7)
  if(v<1.35)eye()
  if(v>2.15&&v<2.89)p.wide=.64
  if(v>3.77)eye(-.23,-.15)
  p.shy=.62*rise(4.04,4.61)
 }
 if(line===1102){hop(-.11,.55);p.blush=.48;p.shy=.68*rise(.8,1.25);p.tilt=6;p.smile=.42;p.chew=v>2.8&&v<3.27?.6:0}
 if(line===1103){p.tilt=7;p.shake=beat(.13)?.65:0;p.shy=.58*rise(1.54,1.98);p.blush=.62;p.smile=.43}
 if(line===1204){
   p.headY=-4;p.tilt=5;hop(2.56,.81);if(v>2.42)eye();p.star=beat(2.75,.4)?.63:0
   if(v>d+.08){p.headX=10;eye(.62,.12);p.wide=.74;p.tilt=-6}
 }
 if(line===1201){eye();p.tilt=-5;p.smile=.72;hop(2.10,.71);p.wink=beat(2.66,.29)}
 if(line===1205){eye();p.tilt=-6;p.smile=.54;p.nod=beat(.15)?.63:0}
 if(line===1202){hop(-.17);p.tilt=7;p.smile=.68;p.nod=beat(1.32)?.54:0;p.star=beat(.04,.52)?.58:0}
 if(line===1203){p.smile=.56;p.tilt=-7;p.shy=.23;eye();if(beat(.13))p.nod=.47}
 if(line===1304){face(431,450);p.shy=.7;p.tilt=-4;p.blush=.44;p.smile=.22}
 if(line===1305){p.tilt=-7;eye(-.34);p.shy=.67;p.headY=-3}
 if(line===1301){hop(.02,.87);p.wide=beat(.07,.67)?.8:0;p.blush=.85*rise(.8,2.71);p.shy=.68*rise(.77,1.52);if(v>2.17)eye()}
 if(line===1302){p.smile=.56;p.tilt=-5;p.headY=-3;if(v<1.82)face(464,480);else eye()}
 if(line===1303){
   p.smile=.78;p.blush=.42
   const keys=timing?.beats||[2.57,3.61,4.55,5.60]
   const finish=keys[3]
   if(v>keys[0]-.65&&v<finish-.13)face(427,447)
   for(let i=0;i<3;i++){
    const k=keys[i],gap=keys[i+1]-k
    hop(k-.17,timing ? .47*Math.min(1,gap/.5) : .47)
    if(beat(k,Math.min(.31,gap*.74)))p.nod=.65
   }
   const scale=timing?Math.max(.65,Math.min(1.35,(d-finish)/1.06)):1
   hop(finish-.2,1.43)
   p.squint=.89*span(finish-.13,finish+.18*scale,finish+.44*scale,finish+.8*scale)
   p.wink=beat(finish+.8*scale,.3)
 }
 if(line===1404){hop(-.06,.8);p.tilt=-5;p.smile=.68;p.squint=span(1.21,1.41,2.26,2.56);p.shake=beat(1.47,.5)?.45:0;p.wink=beat(2.58,.3)}
 if(line===1405){p.tilt=7-15*rise(.03,.62);p.headY=2;p.wide=.48*rise(-.19,.28)}
 if(line===1401){hop(-.16,.94);p.star=beat(.08)?.73:0;p.tilt=-4+13*rise(.77,1.34);p.wide=beat(1,.62)?.66:0;if(v>2)eye()}
 if(line===1402){p.tilt=-7;p.smile=.7;hop(.83,.94);p.nod=beat(1.75)?.61:0;p.wink=beat(4.09)}
 if(line===1403){face(475,454,.66);p.tilt=-4;p.smile=.48;p.blush=.28}
 if(name==='draw'&&ink)face(ink.x,ink.y,.99)
 const close=nearTime!=null&&elapsed>=nearTime&&elapsed<spokenLength+1
 if(close){
   const m=unit((elapsed-nearTime)/Math.max(timing?1.45:2.24,spokenLength+.97-nearTime))
   const type=line===1203?'b':line===802?'a':'c'
   const seq=NearYui.seq[type]
   NearYui.apply(p,{dir:-1,variant:type,peak:seq.peak,end:seq.end},m*seq.end)
   p.y+=18*between(m,.01,.26)*(1-between(m,.74,1))
   const glow=ctx.createRadialGradient(931,357,74,961,394,727)
   glow.addColorStop(0,'#fff7ef');glow.addColorStop(.48,'#ffe6da');glow.addColorStop(1,'#ffe9e100')
   wash(.43*p.intimacy.flush,()=>{ctx.fillStyle=glow;ctx.fillRect(0,0,1600,900)})
 }
 if(day===9&&edge>0){
   const extra=line===902?.37*rise(.67,1.67)+.63*rise(2.67,3.52):name==='late'&&answer==='one'?1:0
   YuiEdge.draw(ctx,model,t,p,speaker?.clip||null,now,edge,extra)
 }else model.draw(ctx,t,p,speaker?.clip||null,now)
 return close
}
