'use strict'
// One small interaction in the spring toy. Neither a tutorial camera nor a
// replacement for the cheek-pull / bob / head gestures.
;(()=>{
 const sat=x=>Math.max(0,Math.min(x,1))
 const smooth=x=>sat(x)**2*(3-2*sat(x))
 const inOut=(t,a,b)=>smooth((t-a)/(b-a))
 const seq={
   a:{id:1301,at:.13,peak:.88,end:3.33,cues:[[0,'in'],[.22,'cloth'],[.85,'hold'],[.96,'pulse'],[2.44,'release']]},
   b:{id:1303,at:.73,peak:.86,end:3.20,cues:[[0,'in'],[.24,'cloth'],[.78,'hold'],[2.35,'release']]},
   c:{id:1204,at:.42,peak:1.05,end:3.28,cues:[[0,'in'],[.27,'cloth'],[1.01,'hold'],[1.83,'chime'],[2.41,'release']]}
 }
 function make(variant,t,side){
    const {id,at,peak,end,cues}=seq[variant]
    return {name:'closer',dir:side,variant,at:t,line:id,atVoice:at,peak,end,cues,nextCue:0}
 }
 function apply(p,play,t){
    const {dir,variant,peak,end}=play
    const one=variant==='a',listen=variant==='b'
    const r=(a,b)=>inOut(t,a,b)
    const span=(a,b,c,d)=>r(a,b)*(1-r(c,d))
    const flutter=(a,hold=.042)=>span(a,a+.064,a+.064+hold,a+.205+hold)
    // The eyes find the hand before either shoulder moves. The answer comes
    // closer on the second syllable. Only the hair trails as she settles.
    const start=one?.18:listen?.095:.25
    const shoulder=span(start,peak-.08,end-.93,end-.13)
    const lean=span(start+.065,peak+.053,end-.88,end-.043)
    const body=span(start+.105,peak+.21,end-.76,end)
    const look=r(.025,.18)*(1-r(end-.64,end))
    const direct=one?span(.435,.75,2.45,3.04):listen?span(.7,1.21,2.33,2.92):span(.78,1.07,2.05,2.36)+.82*span(2.58,2.82,2.91,3.22)
    const dip=span(.025,.21,.28,.79)
    const bright=one?span(.77,1.48,2.66,3.33):listen?span(1.30,1.94,2.58,3.2):span(1.05,1.73,2.6,3.28)
    const laugh=one?flutter(1.74,.079):listen?flutter(1.97,.066):flutter(2.18,.087)
    const blink=(one?flutter(.245,.012):listen?flutter(.293):flutter(.53,.034))+laugh
    const settle=span(peak-.16,peak+.10,peak+.14,peak+.42)
    const chin=span(1.51,1.92,2.01,2.41)
    const lookAway=variant==='c'?span(2.03,2.29,2.48,2.86):span(one?2.45:2.26,one?2.68:2.45,one?2.75:2.58,end)
    const ear=listen?span(.28,.77,.98,1.84):0
    const coy=variant==='c'?span(.17,.46,.7,1.21):0
    delete p.lookAt
    p.action=''
    p.wide=0;p.squint=0;p.puni=undefined;p.bulge=0
    p.h+=lean*(one?446:listen?385:493)+13*settle
    p.x+=(-58+dir*12)*shoulder+(listen?-57:one?-18:-22)*body+7*lookAway-15*ear+25*coy
    p.y+=12*dip+18*lean+(listen?8:2)*settle+3.8*chin-4*lookAway
    p.bodyX=(listen?-6:-4)*body;p.bodyY=-4.4*body
    p.bodyTilt=(listen?5.2:one?-2.6:2.6)*shoulder+1.1*ear-6*coy
    p.headX=(listen?14:one?-6:6)*lean+dir*6*dip-5*lookAway+6.1*ear-16*coy
    p.headY=-7*dip+1.3*settle-(listen?2.9:1.6)*lean-4.1*chin-(variant==='c'?6.1:0)*lookAway+3*ear
    p.tilt=(listen?11.5:one?-5.6:7.3)*lean+(one?2.7:-1.6)*bright+dir*1.7*dip+4.5*ear-13*coy
    p.spring=-.2*span(.12,.33,.38,.62)+.17*settle-.1*chin
    p.focus=look;p.gx=.23*dir*dip-.28*lookAway+(listen?.16:-.13)*(1-direct)*shoulder+.19*ear-.35*coy
    p.gy=-.23*dip-.15*(1-direct)*shoulder-.22*lookAway
    p.smile=.28+.13*bright
    p.intimacy={
      gaze:direct,blink,soft:(listen?.85:.57)*look+.15*bright,
      flush:(one?.25:listen?.28:.53)*lean+.38*bright+.14*lookAway,
      smile:.18*look+.17*shoulder+.56*bright,part:.62*dip+.43*span(.55,.68,.72,.94)
    }
    return p
 }
 window.NearYui={make,apply,seq}
})()
