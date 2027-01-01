// Offline rehearsal only. All coordinates refer to the 1600 × 900 character
// stage. The host owns the frame clock, voice source, UI, and camera.
(() => {
  'use strict';
  const clamp=(x,lo,hi)=>Math.max(lo,Math.min(hi,x));
  const smooth=x=>x<0 ? 0 : x>1 ? 1 : x*x*(3-2*x);
  const mix=(a,b,t)=>a+(b-a)*t;
  const finite=v=>Number.isFinite(v?.x)&&Number.isFinite(v?.y);
  const motion=['x','y','h','headX','headY','tilt','bodyX','bodyY','bodyTilt','spring','gx','gy'];
  const moods=['smile','blush','wide','squint','bulge','focus'];
  const fallbackTimes={901:3.5,902:3.4,903:3.3,904:2.6};

  window.createSpringToy=function createSpringToy({canvas,rig,point,effect,say,now,lean=()=>{},variant='a'}) {
    const listeners=new AbortController();
    const touches=new Map();
    const capture={capture:true,passive:false,signal:listeners.signal};
    const lastAction=Object.create(null);
    const start=now();
    let play, active, lastPose, hover, from, blendAt;
    let lastTouch=start, lastFx=-Infinity, voiceFree=-Infinity, ended=false;

    // Local axes turn with the face. Press tests are gated on opaque pixels,
    // so whitespace inside a bounding rectangle never grabs the model.
    function zone(v){
      if(!finite(v)||!rig.hit(v.x,v.y))return null;
      const a=rig.anchors();
      if(!finite(a?.leftEye)||!finite(a?.rightEye)||!finite(a.eyes))return null;
      const dx=a.rightEye.x-a.leftEye.x,dy=a.rightEye.y-a.leftEye.y;
      const span=Math.max(60,Math.hypot(dx,dy)), r=dx/span,s=dy/span;
      const x=v.x-a.eyes.x,y=v.y-a.eyes.y;
      const u=(x*r+y*s)/span, h=(y*r-x*s)/span;
      let kind='body';
      if(h<-.37&&Math.abs(u)<1.8)kind='head';
      else if(h>=-.37&&h<.95&&Math.abs(u)<1.36)kind='cheek';
      return {kind,side:u<0?-1:1,span};
    }
    function speak(id,t){
      const clip=window.voiceBank?.[id];
      if(ended||!say||!id||t<voiceFree||t-(lastAction[id]??-Infinity)<4.4)return false;
      if(window.voiceBank&&!clip)return false;
      if(say(id)===false)return false;
      lastAction[id]=t;
      voiceFree=t+(clip?.duration||fallbackTimes[id])+.18;
      return true;
    }
    function sound(id,t){
      if(ended||t-lastFx<.12)return;
      effect?.(id);
      lastFx=t;
    }
    function transition(t){
      from=lastPose;
      blendAt=t;
    }
    function move(c,v,t){
      if(!finite(v))return;
      const dy=v.y-c.y;
      if(Math.abs(dy)>.25){
        const dt=clamp(t-c.last,1/90,.16);
        c.vy=mix(c.vy*Math.exp(-dt*9),clamp(dy/dt,-2400,2400),.69);
        c.last=t;
      }
      c.x=v.x; c.y=v.y;
      c.dx=v.x-c.start.x; c.dy=v.y-c.start.y;
      c.distance=Math.hypot(c.dx,c.dy);
      c.travel=Math.max(c.distance,c.travel);
      if(c.kind==='cheek'&&c.distance>c.span*.68&&!active.spoke){
        active.spoke=speak(901,t);
      }
    }
    const consume=e=>{if(e.cancelable)e.preventDefault();e.stopImmediatePropagation()};
    function down(e){
      if(ended||e.button!==0||touches.has(e.pointerId))return;
      const v=point(e), hit=zone(v);
      if(!hit&&!active)return;
      consume(e);
      if(!hit)return;
      if(active){
        // Two fingers can pull opposite cheeks symmetrically.
        const first=touches.values().next().value;
        if(active.kind!=='cheek'||hit.kind!=='cheek'||touches.size>=2||first.side===hit.side)return;
      }
      const t=now();
      lastTouch=t;
      if(!active)active={kind:hit.kind,side:hit.side,at:t,spoke:false};
      transition(t);
      if(play?.name==='closer')lean('release');
      play=hover=null;
      touches.set(e.pointerId,{...hit,start:{...v},...v,last:t,dx:0,dy:0,distance:0,travel:0,vy:0});
      try{canvas.setPointerCapture(e.pointerId)}catch{/* A synthetic pointer can have no native capture. */}
    }
    function pointerMove(e){
      if(ended)return;
      const t=now(),v=point(e),c=touches.get(e.pointerId);
      if(!c){
        if(!active&&e.pointerType!=='touch'&&finite(v))hover={...v,at:t};
        return;
      }
      consume(e);lastTouch=t;move(c,v,t);
    }
    function free(id){
      if(canvas.hasPointerCapture?.(id))canvas.releasePointerCapture(id);
    }
    function launch(c,t){
      const dir=c.side, pressed=t-active.at;
      if(c.kind==='head'){
        const speed=Math.abs(c.vy)*Math.exp(-13*Math.max(0,t-c.last));
        const charge=clamp(.62*Math.min(1,Math.abs(c.dy)/94)+.72*Math.min(1,speed/940),0,1);
        const strong=charge>.43;
        play={name:strong?'duang':'skip',dir,at:t,
          amount:strong?.74+.34*charge:.70+.56*charge, speed:.93+.18*charge,
          offset:strong?.12:.091, line:903, atVoice:strong?.52:.36};
        sound('pop',t);
      }else if(c.kind==='cheek'){
        const tap=pressed<.095||c.travel<4;
        if(tap)play={name:'puni',dir,at:t,amount:c.travel>64?.95:.57,speed:1.14,
          line:active.spoke?0:902,atVoice:.32};
        else play={name:'release',dir,at:t,line:active.spoke?0:902,atVoice:.145};
        sound('pop',t);
      }else if(c.travel<34){
        play=NearYui.make(variant,t,dir);
      }
    }
    function up(e){
      const c=touches.get(e.pointerId);
      if(!c)return;
      consume(e);
      const t=now(), released=e.type==='pointerup';
      if(released)move(c,point(e),t);
      touches.delete(e.pointerId);
      free(e.pointerId);
      lastTouch=t;
      transition(t);
      if(touches.size)return;
      if(released)launch(c,t);
      active=null;
    }
    function cancel(){
      const ids=[...touches.keys()];
      touches.clear();
      for(const id of ids)free(id);
      if(play?.name==='closer')lean('release');
      active=hover=play=from=null;
    }
    function pressHead(p,c,t){
      const amount=Math.tanh((c.dy+8)/99),q=clamp(c.dx/131,-1,1);
      const down=Math.max(0,amount);
      p.x+=q*32;
      p.y+=amount*(amount>=0?104:69);
      p.h*=1-.084*amount;
      p.tilt=9*q;p.headY=-15*amount;p.bodyY=-8*amount;p.bodyTilt=q*3;
      p.focus=.93;p.gy=.48-.25*down;p.gx=q*.43;
      p.squint=.88*down;p.smile=.30+.46*down;p.wide=Math.max(0,-amount)*.48;
      p.bulge=.26*down;p.blush=.54+.29*down;
      p.spring=clamp(-c.vy*Math.exp(-19*(t-c.last))/910,-1,1);
    }
    function pressFace(p,points){
      let force=0,x=0,y=0;
      for(const c of points){
        const dx=c.dx/c.span,dy=c.dy/c.span;
        force+=.19+.81*Math.tanh(Math.hypot(dx,dy)*1.53);
        x+=Math.tanh(1.49*dx+.15*c.side);
        y+=Math.tanh(1.58*dy);
      }
      const count=points.length;
      force/=count;x/=count;y/=count;
      p.x+=x*51;p.y+=y*41;p.h*=1+.176*force;
      p.puni={x,y,strength:force};
      p.bulge=force*(count===2?.78:.18);
      p.headX=-11*x; p.headY=-8*y-2*force;p.tilt=2*x;
      p.bodyX=x*3;p.bodyTilt=1.9*x;
      p.focus=.97;p.gx=x*.62;p.gy=-y*.59;
      p.blush=.39+.59*force;
    }
    function pose(p,t){
      if(ended)return p;
      const c=touches.values().next().value;
      if(c){
        if(c.kind==='head')pressHead(p,c,t);
        else if(c.kind==='cheek')pressFace(p,[...touches.values()]);
        else {p.y+=3;p.smile=.4;p.gy=-.25;p.focus=.65;p.headY=-2}
      }else if(play){
        const age=t-play.at;
        if(play.name==='closer'){
          while(play.nextCue<play.cues.length&&play.cues[play.nextCue][0]<=age){
            const tag=play.cues[play.nextCue++][1];lean(tag)
          }
        }
        if(play.line&&age>=play.atVoice){
          speak(play.line,t);
          play.line=0;
        }
        const at=age*(play.speed??1)+(play.offset??0);
        if(play.name==='closer'){
          NearYui.apply(p,play,age)
          if(age>=play.end)play=null
        }else if(play.name==='release'){
          p.smile=.83*smooth(age/.122)*(1-smooth((age-.36)/.43));
          p.squint=.85*smooth(age/.083)*(1-smooth((age-.12)/.17));
          p.blush=.87*(1-smooth((age-.35)/.45));
          p.tilt=9*play.dir*Math.sin(8*age)*Math.exp(-age*4);
          if(age>=.84)play=null;
        }else{
          yuiBoing(p,play.name,at,play.amount,play.dir);
          if(at>=yuiBoing.duration[play.name])play=null;
        }
      }else{
        // Only a quiet breath remains if the player puts the mouse down.
        const breath=Math.sin((t-start)*1.97);
        p.y+=3.4*breath; p.headY=-1.35*breath;
        p.smile=.33;p.tilt=.67*Math.sin((t-start)*1.41);
        if(hover&&t-hover.at<2.5) {
          p.lookAt=hover;p.focus=.32*(1-smooth((t-hover.at-1.25)/1.25));
        }
      }
      if(from){
        const dt=Math.max(0,t-blendAt);
        const soft=play?.name==='release';
        const a=soft?1-Math.exp(-10.4*dt)*(Math.cos(23*dt)+.45*Math.sin(23*dt)):smooth(dt/.104);
        for(const key of motion)p[key]=mix(from[key]??0,p[key]??0,a);
        for(const key of moods)p[key]=mix(from[key]??0,p[key]??0,clamp(a,0,1));
        if(dt>=(soft?.44:.104))from=null;
      }
      lastPose={...p};
      return p;
    }
    function draw(ctx,t){
      if(ended||play)return;
      const a=rig.anchors();
      if(!a?.eyes)return;
      const ttl=t-lastTouch;
      ctx.save();
      ctx.lineWidth=2.5;
      if(touches.size){
        for(const c of touches.values()){
          ctx.beginPath();ctx.arc(c.x,c.y,13,0,2*Math.PI);
          ctx.strokeStyle='rgba(255,255,255,.8)';ctx.stroke();
        }
      }else if(ttl>=0&&ttl<4){
        const gap=Math.hypot(a.rightEye.x-a.leftEye.x,a.rightEye.y-a.leftEye.y);
        ctx.globalAlpha*=smooth(ttl/.32)*(1-smooth((ttl-2.6)/1.4));
        const dots=[a.head,...[-1,1].map(d=>({x:a.eyes.x+d*.74*gap,y:a.eyes.y+.33*gap}))];
        for(const [i,v] of dots.entries()){
          const phase=(ttl*.76+i*.21)%1;
          ctx.beginPath();ctx.arc(v.x,v.y,5,0,Math.PI*2);
          ctx.fillStyle=i?'#f79b9f':'#82c7f1';ctx.fill();
          ctx.strokeStyle='rgba(255,255,255,.88)';ctx.stroke();
          ctx.beginPath();ctx.arc(v.x,v.y,7+phase*12,0,Math.PI*2);
          ctx.strokeStyle='rgba(255,255,255,'+(.80*(1-phase))+')';ctx.stroke();
        }
      }
      ctx.restore();
    }
    canvas.addEventListener('pointerdown',down,capture);
    canvas.addEventListener('pointermove',pointerMove,capture);
    canvas.addEventListener('pointerleave',()=>{hover=null},capture);
    for(const key of ['pointerup','pointercancel','lostpointercapture'])canvas.addEventListener(key,up,capture);
    window.addEventListener('blur',cancel,{signal:listeners.signal});
    document.addEventListener('visibilitychange',()=>{if(document.hidden)cancel()},{signal:listeners.signal});
    return {pose,draw,destroy(){
      if(ended)return;
      ended=true;listeners.abort();cancel();lastPose=null;
    }};
  };
})();
