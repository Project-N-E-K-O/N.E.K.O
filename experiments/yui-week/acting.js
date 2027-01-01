'use strict'
;(()=>{
 const unit=v=>Math.max(0,Math.min(v,1)),e=v=>unit(v)**2*(3-2*unit(v)),mix=(a,b,k)=>a+(b-a)*k
 const anim=(p,args,t)=>{for(const [at,name,gain,dir] of args||[]) yuiBoing(p,name,t-at,gain,dir)}
 const blink=(age,a,b)=>e((age-a)/.13)*(1-e((age-b)/.13))
 function framePose(step,day,s,pointer,t,a){
   const id=step.id,p={x:1030,y:406,h:1990,alpha:1,...step.pose}
   const age=t-s.hitAt
   if(step.aim)p.lookAt={...pointer}
   if(step.place==='quick')Object.assign(p,{x:776,y:429,h:1830})
   if(['star','offer','gazeStar'].includes(id))Object.assign(p,{x:790,y:420,h:1850})
   if(step.place==='social')Object.assign(p,{x:736,y:424,h:1810})
   if(step.place==='dialog')Object.assign(p,{x:311,y:477,h:1590})
   if(['settings','power','memory'].includes(id)){
      const k=e((a-(step.delay||1.1)+.38)/.42)
      p.x=mix(p.x,318,k);p.y=mix(p.y,476,k);p.h=mix(p.h,1600,k)
   }
   if(step.place==='model')Object.assign(p,{x:435,y:476,h:1670})
   if(step.place==='quiet'||step.place==='bye'&&s.option==='B')Object.assign(p,{x:1330,y:629,h:1220,tilt:6,smile:.56,headY:-5})
   if(id==='cover')Object.assign(p,{x:1054,y:361,h:1835,action:day===3?'both':'wave',smile:.68,tilt:-4})
   if(id==='smug'){p.squint=1-e((a-.57)/.31);p.headY=-6+12*e((a-.75)/.4);if(a>1.04)p.action=''}
   if(id==='smile'){p.shy=.72;p.tilt=7;p.headX=3;p.headY=-3}
   if(id==='noLeft'||id==='noRight'){p.focus=.94;p.gx=.06;p.gy=.07;p.smile=.35}
   if(id==='send'&&s.accepted)p.lookAt={x:554,y:456}
   if(id==='sugar'||id==='feed'&&!s.bites)p.expect=.71+.09*Math.sin(5*t)
   if(id==='plus'){p.headX=-5;p.shy=e(a/.67)*.36}
   if(s.hitTool==='sugar'&&age<.72){
      const strength=1-e((age-.35)/.38)
      p.chew=strength;p.smile=.85;p.squint=.72*strength;p.nod=.65*strength
   }
   if(['eat','lastBite','drop'].includes(id)){p.tilt=-4;p.headY=-3;p.smile=.81}
   if(id==='lastBite'&&s.bites===3&&age<.91){p.action='heart';p.star=.8*(1-e((age-.42)/.37))}
   if(id==='chase'){p.h=1990+370*e(a/1.8);p.y=439;p.headY=2}
   if(id==='bonk'){p.h=3100;p.x=952;p.y=381;p.gx=-.09;p.gy=-.08;p.focus=1}
   if(id==='nose'||id==='zoom'){
     p.x=960+70*e((3100-s.size)/1050);p.h=s.size;p.y=398;p.gx=0;p.gy=.04;p.focus=.87
     if(id==='nose'){p.squint=blink(a,.06,.55)*.88;p.headY=-5;p.smile=0}
     else{delete p.lookAt;p.smile=.61}
   }
   if(id==='reverse'&&a>1.55)p.action='cover'
   if(id==='mind'&&a>1.5)p.action='both'
   if(id==='againPet'){const d=s.petSide||-1;p.side=-d;p.tilt=-d*9*e(a/.46);p.headX=-d*7;p.lookAt={...pointer};p.focus=.45;p.smile=.88}
   if(s.hitTool==='paw'&&age<1.16){p.contented=e(age/.16)*(1-e((age-.72)/.41));p.side=s.petSide||-1}
   if(id==='promise'&&a>1.77){p.action='';p.smile=.22;p.headY=4;p.nod=.49}
   if(id==='left')p.x-=145*e((a-.14)/.23)*(1-e((a-1.47)/.41))
   if(id==='hush'){
      const k=e((a-.8)/.85)
      p.x=1030+300*k;p.y=406+223*k;p.h=1990-770*k;p.headX=-8
      p.action=a<1.64?'cover':'heart';p.squint=blink(a,.24,.65)*.91;p.smile=.82;p.tilt=6
   }
   if(step.note){
     p.x=1030;p.y=420;p.h=2020
     if(['note','lock','fade','found','unlock','rest'].includes(id)){p.gx=-.56;p.gy=.94;p.focus=1}
     if(s.faded||id==='fade'&&s.hover!=null&&t-s.hover>1)p.alpha=.1
     if(step.note==='cat')p.alpha=0
     if(id==='rest'||id==='found'&&a>1.39){p.lookAt={x:1370,y:460};p.focus=1}
   }
   if(id==='play'){p.headX=-9;p.stern=1;p.smile=0;p.shake=.66;p.lookAt={x:156,y:510}}
   if(id==='spark'||id==='revert'){
      const dt=t-s.play
      p.star=e(dt/.16)*(1-e((dt-5)/.48));p.focus=.99;p.tilt=2
      p.lookAt={x:172+57*Math.sin(dt*2.34),y:481+88*Math.sin(dt*2.54)}
      p.smile=.72
   }
   if(id==='closeSocial'){
     const k=e((a-.28)/1.03),peek=e((a-1.6)/.37)
     p.x=736+414*k-175*peek;p.y=424+59*k-19*peek;p.h=1810-674*k
     p.tilt=12*peek;p.lookAt={x:720,y:394};p.action=a>1.88?'cover':''
   }
   if(id==='letter'){p.tilt=-2;p.nod=.68;p.headY-=5*blink(a,.92,1.38);if(a>3.32){p.action='cover';p.tilt=9;p.wide=e((a-3.31)/.9)}}
   if(id==='drink'){p.squint=blink(a,1.24,1.88);p.smile=.89;p.headY=6-9*blink(a,1.23,1.79)}
   if(id==='replayed')p.tilt=4
   if(step.frame==='solo'){
      p.x=1256;p.y=434;p.h=1750
      if(id==='photoRun'){p.x+=690*e((a-.91)/.67);p.tilt=-7}
      if(id==='miss'){p.x=1369;p.y=499;p.h=1770;p.lookAt={x:805,y:442};p.tilt=15}
   }
   // Carry the chosen gesture through the move into the camera frame.
   if(id==='heart'||id==='fierce')p.action=s.option==='A'?'heart':'both'
   if(step.frame==='meet'||step.frame==='together'){
      p.x=625;p.y=448;p.h=1555;p.smile=.85;p.tilt=6;p.lookAt={x:967,y:447}
      if(id==='arrive'){p.x=-282+909*e(a/.8);p.y-=97*Math.sin(Math.PI*unit(a/.87));p.tilt=a<.8?13:5}
      if(id==='pose')p.action=s.option==='A'?'heart':'both'
      if(id==='count'){
        const dt=a-(step.pre||0)
        p.action=s.option==='A'?'heart':'both';p.headX=6;p.tilt=5
        p.y+=9*Math.sin(Math.max(0,dt)*7.2)
        if(s.option==='B'){p.smile=.02;p.tilt=-7;p.wide=.51;p.headY=-9;p.headX=-5;p.lookAt={x:713,y:500}}
        if(dt>1.61){
          p.tilt=6;p.smile=.96
          if(s.option==='A'){p.photoLook='together';p.photoSide=1}
          else {p.headY=4;p.squint=.86;p.action='cover';p.tilt=9;p.shy=.86}
        }
      }
   }
   if(step.album&&s.prize){p.x=1107;p.y=414;p.h=1910}
   if(id==='goodbye')p.shy=.24
   if(id==='here'&&a>.82)p.action='wave'
   return p
 }
 function action(p,step,s,t,a,cat){
   if(step.note==='morph'||step.note==='return')Object.assign(p,cat.pose(step.note,a))
   anim(p,step.acts,a)
   if(step.id==='bonk'){
     const u=e((a-.085)/.21),settle=e((a-.57)/.55)
     p.h=2310+2310*u-1520*settle;p.x=1030-114*u+44*settle
     p.y=436-71*u+33*settle
     p.bulge=blink(a,.14,.53)*.86;p.wide=1
     if(a>.25&&a<.71)p.puni={x:-1,y:.26,strength:e((a-.25)/.074)}
     p.tilt=-8*e((a-.2)/.2)*(1-settle)
     p.spring=(u-settle)*.81
   }
   const age=t-s.hitAt
   if(s.hitTool==='sugar'&&age<.66)yuiBoing(p,'jolt',age,.29,s.bites%2?1:-1)
   if(s.hitTool==='paw'&&age<1.37)yuiBoing(p,'nuzzle',age,.96,s.petSide||-1)
   if(step.id==='count'&&s.option==='B'&&a<1.73)yuiBoing(p,'wobble',a,.64)
   if(step.id==='smile'&&a>.88)p.shy=.8
   return p
 }
 const heart=new Path2D('M0 12C-22 -1 -8 -16 0 -6C8 -16 22 -1 0 12Z')
 function love(c,x,y,size,angle=0){
   c.save();c.translate(x,y);c.rotate(angle);c.scale(size,size);c.lineWidth=2.1;c.strokeStyle='#fffaf7';c.fillStyle='#f08096';c.stroke(heart);c.fill(heart);c.restore()
 }
 function avatar(c,portrait,x,y,r,tilt){
   c.save();c.translate(x,y);c.rotate(tilt)
   c.shadowColor='#243f683a';c.shadowBlur=r*.097;c.shadowOffsetY=8
   c.beginPath();c.arc(0,0,r,0,Math.PI*2);c.fillStyle='#fff';c.fill()
   c.shadowColor='transparent';c.strokeStyle='#d0e1ea';c.lineWidth=r/82;c.stroke()
   c.beginPath();c.arc(0,0,r*.938,0,Math.PI*2);c.clip()
   c.fillStyle='#f5f8fa';c.fillRect(-r,-r,r*2,r*2)
   const k=1.876*r/Math.min(portrait.width,portrait.height)
   c.drawImage(portrait,-portrait.width*k/2,-portrait.height*k/2,portrait.width*k,portrait.height*k)
   c.restore()
 }
 function paint(c,step,s,portrait,anchors,pointer,t,a){
   const id=step.id, mouth=anchors.mouth
   if(step.frame==='solo'){
      const shift=id==='text'?0:id==='miss'?1:e((a-.17)/.78)
      avatar(c,portrait,731+69*shift,484,183+17*shift,-.05+.054*shift)
   }
   if(step.portrait)avatar(c,portrait,1382,339,119,.1+.03*Math.sin(a*2))
   if(step.frame==='together'||step.frame==='meet'){
     const arrive=id==='arrive'?e((a-.16)/.7):1
     const tilt=.024+.14*(1-arrive)
     if(id==='pose'&&a<.32){
       // The actor is still sliding left. Use the scene clock so a pause
       // freezes both her motion and the portrait, even at a slow frame rate.
       if(a>.12){
         const u=unit((a-.12)/.20), settle=e(u)
         const lift=Math.sin(Math.PI*u)*u
         c.save()
         c.globalAlpha*=e(u/.63)
         avatar(c,portrait,989+52*(1-settle),473+14*(1-settle)-9*lift,
           169*(.80+.20*settle+.104*lift),tilt+.055*(1-settle))
         c.restore()
       }
     }else avatar(c,portrait,800+189*arrive,482-9*arrive,190-21*arrive,tilt)
     if(id==='count'&&s.option==='A'){
       for(const [x,y,size,off] of [[829,329,1.41,.02],[1134,308,1.1,.51],[869,291,.85,.87],[1168,640,1.6,1.24],[817,641,.93,1.66]]){
         const k=e((a-off)/.36)
         if(k>0)love(c,x,y+18*(1-k)+2*Math.sin(a*3.6+off),size*k,Math.sin(x)*.26)
       }
     }
   }
   if(step.jewel){
      const k=e(a/.59)
      let x=573,y=418,w=120
      if(step.jewel==='give'){x+=165*(1-k);y-=52*Math.sin(k*Math.PI)}
      if(step.jewel==='ask'){x=745;y=447}
      if(step.jewel==='touch'){x=745+98*k;y=447-38*k;w=120-20*k}
      if(step.jewel==='preview'){x=148+42*Math.sin(a*2.34);y=526+57*Math.sin(a*2.54);w=84}
      drawJewel(c,x,y+7*Math.sin(t*3.2),w,t,.13*Math.cos(3*t))
   }
   if(step.mug){
      let x=618,y=507,w=148,angle=.04*Math.sin(t*2)
      if(step.mug==='read'){x=541;y=708;w=110}
      if(step.mug==='small'){x=735;y=553;w=108}
      if(step.mug==='clink'){const k=blink(a,.65,1.02);x=726+56*k;y=507-87*k;w=117+31*k;angle=-.19*k}
      if(step.mug==='drink'&&mouth){const k=e((a-.26)/.77)*(1-e((a-1.72)/.66));x=mix(743,mouth.x+11,k);y=mix(519,mouth.y+26,k);angle=-.2*k;w=131}
      drawMug(c,x,y,w,t,angle)
   }
   if(id==='chase'||id==='bonk'&&a<.407){
      let {x,y}=pointer
      if(id==='bonk'&&anchors.nose){
        const k=e((a-.09)/.26)
        x=mix(x,anchors.nose.x,k);y=mix(y,anchors.nose.y,k)
      }
      c.save();c.lineWidth=3;c.strokeStyle='#fff'
      for(const [dx,dy,r] of [[-2,-2,8],[8,-12,4],[-14,-8,3]]){
       c.beginPath();c.arc(x+dx,y+dy,r,0,2*Math.PI);c.fillStyle='#fc7f96';c.stroke();c.fill()
      }
      c.restore()
   }
 }
 window.WeekAct={framePose,action,paint}
})()
