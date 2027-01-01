'use strict';

// Everything here is local to the performance. The caller owns the background,
// input, chat, sound and scene clock. No drag, pointer or profile data is read.
(() => {
  const {sin, cos, PI} = Math;
  const sat = x => Math.min(1,Math.max(0,x));
  const mix = (a,b,p) => a+(b-a)*p;
  function ramp(u,a,b) {
    const q = sat((u-a)/(b-a));
    return q*q*(3-2*q);
  }
  const beat = (u,a,b,c) => ramp(u,a,b)*(1-ramp(u,b,c));
  const arc = (u,a,b) => {
    const k = sat((u-a)/(b-a));
    return 4*k*(1-k);
  };
  function layer(c,alpha,fn) {
    if (!(alpha>0)) return;
    c.save();
    c.globalAlpha *= sat(alpha);
    c.lineCap = c.lineJoin = 'round';
    try { fn(); } finally { c.restore(); }
  }

  const paths = new Map();
  function ink(c,path,fill,line,width=2) {
    if (typeof path === 'string') {
      if (!paths.has(path)) paths.set(path,new Path2D(path));
      path=paths.get(path);
    }
    if (fill) { c.fillStyle=fill; c.fill(path); }
    if (line) { c.strokeStyle=line; c.lineWidth=width; c.stroke(path); }
  }
  function oval(c,x,y,rx,ry,fill,line,width,angle=0) {
    const p=new Path2D();
    p.ellipse(x,y,rx,ry,angle,0,2*PI);
    ink(c,p,fill,line,width);
  }
  function tint(c,x,y,w,h,...colors) {
    const g=c.createLinearGradient(x,y,w,h);
    colors.forEach((color,i)=>g.addColorStop(i/(colors.length-1),color));
    return g;
  }
  function spark(c,x,y,r,angle,fill) {
    if (!(r>0))return;
    c.save();
    c.translate(x,y);
    c.rotate(angle);
    c.scale(r,r);
    ink(c,'M0 -1 Q.08 -.12 .76 0 Q.08 .12 0 1 Q-.08 .12 -.76 0 Q-.08 -.12 0 -1',fill);
    c.restore();
  }

  // A match between the courier's "address" and the paw on the receipt.
  // The pictogram and the stamp don't depend on any language.
  function parcel(c,x,y,scale,angle,stampAge=-1) {
    if (!(scale>0)) return;
    const edge='#936344', cord='#ce5f56', cream='#fff9e8';
    c.save();
    c.translate(x,y); c.rotate(angle); c.scale(scale,scale);
    c.save();
    c.shadowBlur=22*scale; c.shadowOffsetY=15*scale;
    c.shadowColor='#56432d28';
    ink(c,'M-161 -91 L118 -91 166 -37 166 97 -112 97 -161 45 Z',edge,edge,4);
    c.restore();
    ink(c,'M-161 -91 L118 -91 166 -37 -112 -37 Z',tint(c,-40,-91,-40,-34,'#ffdfad','#f4c682'),edge,3);
    ink(c,'M-161 -91 L-112 -37 -112 97 -161 45 Z',tint(c,-160,-28,-112,-20,'#ce945d','#be7647'),edge,3);
    ink(c,'M-112 -37 L166 -37 166 97 -112 97 Z',tint(c,6,-38,6,95,'#ffe1a6','#f9d198','#efbc7e'),edge,3);
    ink(c,'M-136 -63H142M-137 -64V67',null,'#9c663e',2);
    ink(c,'M-147 -75H132L153 -52H-126V81L-147 58Z','#ffefb585');
    ink(c,'M-143 -22v40m-6 -35 6 -7 6 17 M-131 -9v39m-6 -34 6 -7 6 17',null,'#815134',2.7);
    ink(c,'M-101 85H-69M-64 85H-57M-92 -26H-70M-65 -26H-64M153 80V54',null,'#a66d4263',1.6);
    for (let i=0;i<21;i++) {
      const dx=-99+(i*79%232),dy=-18+(i*31%99);
      oval(c,dx,dy,1.7,.85,'#9c6b435c');
    }
    // The two pieces of string meet in a tied bow on the top face.
    ink(c,'M-161 0L-112 53H166 M-74 -90L-25 -37V97',null,'#a2533f44',11);
    ink(c,'M-161 -3L-112 50H166 M-71 -90L-22 -37V97',null,cord,8);
    ink(c,'M-161 -5L-112 48H166 M-72 -90L-23 -37V97',null,'#ffb99c',2);
    ink(c,'M-47 -64Q-82 -109 -104 -96C-126 -76 -74 -63 -47 -64M-47 -64C-41 -96 -12 -114 1 -96Q11 -74 -47 -64 M-48 -64Q-70 -51 -74 -44M-47 -64Q-16 -67 12 -50',null,'#a94949',10);
    ink(c,'M-47 -65Q-82 -110 -104 -97C-126 -77 -74 -64 -47 -65M-47 -65C-41 -97 -12 -115 1 -97Q11 -75 -47 -65M-48 -65Q-70 -52 -74 -45M-47 -65Q-16 -68 12 -51',null,'#ff9783',5.5);
    oval(c,-47,-65,9,8,'#f8826c','#b45148',2);
    // Address slip, perforation and a little portrait postage stamp.
    c.translate(71,25); c.rotate(-.054);
    ink(c,'M-65 -44H68V45H-65Z','#9b704046');
    ink(c,'M-66 -47H66V41H-66Z',cream,'#cf9d66',1.5);
    c.translate(-64,-42);
    for (let i=0;i<10;i++) {
      ink(c,'M0 0H8L12 -4H4Z',i%2?'#7198b4':'#ed8277');
      c.translate(13,0);
    }
    c.translate(-66,42);
    ink(c,'M-56 -3V-30 H-44L-38 -36L-33 -30H-21V-3Z','#ffdfaf','#b87c57',1.4);
    ink(c,'M-51 -18L-50 -28L-43 -24Q-38 -26 -33 -24L-26 -28L-26 -19C-21 -3 -56 -3 -51 -18Z','#57708a');
    for (const a of [-43,-33]) oval(c,a,-17,1.2,1.7,'#fff');
    ink(c,'M-13 -27H25M-13 -17H48M-13 -8H9M-52 13H2M-52 23H-14',null,'#9b8672',2);
    if (stampAge>=0) {
      const punch=1-ramp(stampAge,0,.14);
      const k=1+1.24*punch-.095*beat(stampAge,.13,.19,.32);
      c.translate(34,7);c.rotate(-.24);c.scale(k,k);
      c.globalAlpha*=ramp(stampAge,0,.08);
      const rose='#ce4e52';
      oval(c,0,0,38,38,'#fff9ebf7',rose,3.6);
      oval(c,0,0,32,32,null,rose,1.5);
      ink(c,'M-15 8 Q-3 -11 8 0 Q28 18 13 20 Q0 17 -12 21 Q-25 19 -15 8Z',rose);
      for (const d of [-1,1]) {
        oval(c,d*18,-6,4.6,6.9,rose,null,0,d*.42);
        oval(c,d*6.5,-14,4.9,7.3,rose);
      }
    }
    c.restore();
  }

  function moon(c,u,start,flight) {
    // A soft patch of night behind the paper moon, leaving the stage intact.
    const halo=c.createRadialGradient(371,342,66,387,390,474);
    halo.addColorStop(0,'#628bc5c9');
    halo.addColorStop(.49,'#a1c3ed87');
    halo.addColorStop(1,'#aac7f500');
    c.fillStyle=halo;c.fillRect(0,0,882,880);
    for (let i=0;i<19;i++) {
      const a=i*2.4, d=193+i*8.2;
      spark(c,397+d*cos(a),377+.88*d*sin(a),(6+i%4*2)*(1+.2*sin(i+u*2.2)),a,'#fffdf3');
    }
    const phase=sat((u-start)/flight);
    const lit=ramp(u,0,.48);
    c.save();
    c.translate(378,284+20*(1-lit));c.rotate(-.2);
    c.scale(.86+.14*lit,.86+.14*lit);
    c.shadowColor='#fff0b19c';c.shadowBlur=34;
    oval(c,0,0,127,127,tint(c,-50,-107,73,119,'#fffde6','#ffe8a3','#fac77e'),'#fffdf4',5);
    c.shadowColor='transparent';
    for(const [x,y,r] of [[-69,29,20],[22,-70,29],[63,-43,9],[-56,64,8],[62,46,16],[-37,-79,10]]){
      oval(c,x,y+2,r,r*.84,'#fff8dcb0');
      oval(c,x,y,r,r*.84,'#eda85a50');
    }
    c.restore();
    // The stamp follows a ballistic arc from the lower right to the moon.
    const trace=new Path2D();
    trace.moveTo(702,583);
    trace.quadraticCurveTo(522,3,354,293);
    c.save(); c.setLineDash([3,11]);c.lineDashOffset=-phase*29;
    ink(c,trace,null,'#5272a789',3.3);c.restore();
    const v=1-phase;
    const x=702*v*v+1044*phase*v+354*phase*phase;
    const y=583*v*v+6*phase*v+293*phase*phase;
    parcel(c,x,y,.45-.08*phase,-.22+.41*phase+2*PI*ramp(phase,.12,.93));
    const a=u-start-flight;
    for(let i=0;i<6;i++) {
      const angle=i*PI/3+.12,k=ramp(a,0,.7);
      spark(c,x+(80+k*53)*cos(angle),y+(48+62*k)*sin(angle),18*sin(k*PI),angle,'#fff');
    }
  }

  // NearYui supplies the original eye, cheek and hand timing of the three
  // up-close performances. Keep its camera offset smaller than one head.
  function near(c,p,variant,now) {
    const play=NearYui.seq[variant];
    if(now<0 || now>=play.end)return;
    NearYui.apply(p,{dir:-1,variant,peak:play.peak,end:play.end},now);
    layer(c,.38*p.intimacy.flush,()=>{
      const warmth=c.createRadialGradient(952,362,105,952,362,711);
      warmth.addColorStop(0,'#fffaf4');warmth.addColorStop(.6,'#ffe5d9');warmth.addColorStop(1,'#ffe9e100');
      c.fillStyle=warmth;c.fillRect(0,0,1600,900);
    });
  }

  function courier(c,p,id,u,span,next,clip) {
    const eye=(x=0,y=0)=>{p.gx=x;p.gy=y;p.focus=.94;};
    const show=ramp(u,-.01,.32)*(1-ramp(u,span-.35,span+.08));
    if(id===10){
      const who=clip?.cues?.[2]?.[0] ?? mix(next,span,.54);
      const surprise=beat(u,next-.16,next+.15,who+.08);
      const own=ramp(u,who-.18,who+.24);
      const search=ramp(u,next-1.09,next-.32)*(1-own);
      const bounce=beat(u,.08,.39,.81);
      p.smile=.43-.38*surprise+.28*own;
      p.tilt=-2+10*search-4*own;
      p.headX=13*search;p.bodyX=6*search;p.headY=4*search-7*own;
      p.blush=.12+.54*own;
      p.wide=surprise*.84;
      if(u<next-1.13)eye(-.45,-.15);
      else if(u<next+.16)eye(.75,.07);
      else if(u<who+.14)eye(0,-.55);
      else eye();
      if(u>who+.15&&u<span-.08)p.action='cover';
      yuiBoing(p,'jolt',u-next+.045,.55,1);
      layer(c,show,()=>{
        oval(c,389,608,188,15,'#50546e1e');
        parcel(c,389,471-28*bounce-14*surprise,1.18,-.044+.063*surprise);
      });
      return;
    }
    if(id===11){
      const punch=next+.24;
      const squash=beat(u,punch+.04,punch+.14,punch+.31);
      const happy=ramp(u,punch+.04,punch+.35);
      p.tilt=7-12*happy;p.smile=.48+.4*happy;p.nod=squash;
      p.wink=u>punch+.32 && u<punch+.52;
      eye(-.67*(1-happy),-.17*(1-happy));
      layer(c,show,()=>{
        oval(c,389,608,188,15,'#50546e1e');
        parcel(c,389,471+9*squash,1.18-.07*squash,-.044+.03*squash,u-punch);
        for(let j=0;j<5;j++) {
          const v=ramp(u,punch+.13+j*.018,punch+.68);
          const a=-1.87+j*.72;
          spark(c,505+(55+62*v)*cos(a),501+(55+69*v)*sin(a),17*sin(v*PI),a,'#ffac44');
        }
      });
      return;
    }
    const lift=next+.2, flight=Math.max(.62,Math.min(.93,span-lift-.53)), land=lift+flight;
    const jump=arc(u,lift,land);
    const dip=beat(u,lift-.38,lift-.12,lift);
    const compression=beat(u,land-.035,land+.1,land+.34);
    const wind=sin(PI*2*sat((u-lift)/flight));
    const windup=ramp(u,.02,.55)*(1-ramp(u,lift-.3,lift));
    layer(c,show,()=>moon(c,u,lift,flight));
    eye(-.72*windup,.43*windup+.13*jump);
    p.wide=.72*windup+.54*jump;
    p.squint=.85*dip+.91*compression;
    p.smile=.54+.41*jump;p.blush=.37+.29*jump;
    p.x+=27*dip-98*jump;
    p.y+=47*dip-96*jump+43*compression-9*arc(u,land+.22,land+.53);
    p.h-=142*dip+238*jump+128*compression;
    p.tilt=6*windup+8*dip-12*wind+5*compression;
    p.headX=-13*windup-5*jump;
    p.headY=7*windup-10*dip+9*wind-8*compression;
    p.bodyTilt=-5*wind;p.bodyX=-7*jump;
    p.spring=.77*wind-.46*dip-.52*compression;
    if(u>lift-.02&&u<land+.21)p.action='both';
  }

  function afterWork(c,p,id,u,span,next,locale) {
    const seconds=id===13 ? 10 : id===14 ? Math.max(0,10-u) : 0;
    // Keep the same clock through all three lines, including when speech stops.
    // The clock animates its split flaps in the last 190 ms of each second.
    const leave=id===15?ramp(u,next-.8,next+.06):0;
    layer(c,1-leave,()=>DayThings.draw(c,'clock',{
      x:409,y:441+28*leave,scale:1.08-.08*leave,t:10-seconds,seconds,locale
    }));
    const glance=(weight)=>{
      p.focus=.96;p.gx=-.79*weight;p.gy=-.18*weight;
      p.headX=-8*weight;p.headY=-3*weight;
    };
    if(id===13) {
      // A denial with a tell. Her eyes go back to the clock before she
      // finishes the sentence.
      const guilty=ramp(u,span*.49,span*.75);
      const deny=beat(u,.07,.34,.86);
      p.smile=.29;p.tilt=4-10*guilty;p.shy=.43+.17*guilty;
      p.blush=.52;p.side=-1;
      p.focus=.96;p.gx=.51-.51*ramp(u,0,.53)-.83*guilty;
      p.gy=.07-.23*guilty;p.headX=7-12*guilty;
      p.shake=deny;
    } else if(id===14) {
      const quick=beat(u,2.43,2.87,3.69);
      const caught=beat(u,4.4,4.71,5.07);
      const wait=ramp(u,5.35,6.73);
      const last=beat(u,9.43,9.9,10.39);
      const second=u-Math.floor(u);
      const tap=beat(second,0,.145,.38)*ramp(u,6.56,7.04);
      glance((1-.93*quick-.67*caught)*(1-ramp(u,9.79,10.17)));
      p.x+=-58*wait+27*quick+12*last;
      p.y+=15*quick-8*wait+7*tap;
      p.tilt=-6+11*quick+7*caught+7*wait-3*tap;
      p.headY+=-4*tap+4*last;
      p.smile=.3+.3*quick+.37*wait;
      p.shy=.38+.36*quick;
      p.blush=.44+.13*wait;
      p.squint=.77*beat(u,3.18,3.31,3.53)+.74*beat(u,5.43,5.57,5.81);
      p.wide=.61*last+.29*caught;
      p.expect=.28*last;
      if(u>3.12&&u<4.74)p.action='cover';
    } else {
      const turn=ramp(u,.12,.68);
      glance(1-turn);
      p.x-=58*(1-turn);p.tilt=1-6*turn;p.smile=.55;p.blush=.48;
      yuiBoing(p,'hop',u+.025,.67,-1);
      // Arrive on the first sound of the second phrase in every dub.
      // Hold until it finishes, then ease back in the space after the line.
      const begin=next-.95, end=span+.69;
      if(u>begin&&u<end){
        const local=u<next ? (u-begin)/.95*1.05 :
          1.05+sat((u-next)/(end-next))*(NearYui.seq.c.end-1.05);
        near(c,p,'c',local);
      }
      if(u>=end){p.tilt=-5;p.smile=.62;p.blush=.54;}
    }
  }


  // Interrupted transitions use the same two poses as the choice screen.
  // k=0 keeps her hidden, k=1 hands back the caller's ordinary standing pose.
  // Draw the trailing tail before the body so it tucks behind her on re-entry.
  window.hideFromEars = function hideFromEars(p,k) {
    const f=ramp(k,0,1);
    p.x=mix(1110,p.x??1055,f);
    p.y=mix(1050,p.y??376,f);
    p.h=mix(1990,p.h??1990,f);
    return p;
  };
  window.hideFromTail = function hideFromTail(p,k,c,t=0) {
    const f=ramp(k,0,1);
    p.x=mix(2065,p.x??1055,f);
    p.y=mix(433,p.y??376,f);
    p.h=mix(1990,p.h??1990,f);
    if (!c || k>=.91) return p;
    // The rig's tail extends off the right side of the screen with Yui.
    // Continue it back into view using the width and ink of its eleven links.
    const fold=ramp(k,.09,.88);
    const wag=sin(t*3.32),curl=sin(t*3.32-.87);
    const twirl=sin(t*1.79+.6);
    const shape=new Path2D();
    shape.moveTo(mix(1658,1240,fold),mix(688+13*curl,1040,fold));
    shape.bezierCurveTo(mix(1494,1274,fold),mix(677+29*curl,997,fold),
      mix(1229-42*curl,1267,fold),mix(660+22*twirl,969,fold),
      mix(1191-31*wag,1216,fold),mix(472+30*twirl,934,fold));
    shape.quadraticCurveTo(mix(1167-18*wag,1185,fold),mix(358+18*curl,922,fold),
      mix(1232+72*wag,1170,fold),mix(320+34*twirl+12*wag,919,fold));
    layer(c,1,()=>{
      ink(c,shape,null,'#201f2a',53.4);
      ink(c,shape,null,tint(c,1301,278,1398,692,'#3c3843','#383541','#302f3b'),49.6);
    });
    return p;
  };

  function hideAndSeek(c,p,d,u,span,next,clip,t) {
    p.focus=.9;
    if(d===1) {
      // Stick her head round first, then duck just as the invitation ends.
      const peep=ramp(u,-.26,.44)*(1-ramp(u,next-.17,next+.34));
      const dip=sat((u-span+.32)/.49);
      p.x+=144*peep;
      p.y+=31*peep-19*beat(u,span-.49,span-.22,span+.04);
      p.tilt=9*peep-6*beat(u,next-.34,next+.04,next+.55);
      p.gx=-.42*peep;p.gy=.13*peep;
      p.wink=u>next+.09&&u<next+.42;
      p.smile=.73;
      hideFromEars(p,1-dip);
      const e=u-span;
      const flick=beat(e,.33,.46,.61)-.8*beat(e,.54,.66,.83);
      p.y+=14*beat(e,.1,.19,.32)-9*flick;
      p.spring=-.75*sin(PI*dip)+.86*flick;
      p.tilt+=6*flick;
      return;
    }
    if(d===2) {
      const last=clip?.cues?.[2]?.[0] ?? span*.8;
      const rise=ramp(u,-.06,.32);
      const tuck=ramp(u,next+.02,Math.min(next+.62,last-.22));
      const peek=ramp(u,last-.12,last+.23);
      const surprise=beat(u,.12,.4,next+.1);
      const shake=u-last;
      const tremble=sin(24*shake)*beat(shake,.02,.13,.57);
      p.x=1110+15*surprise+12*tremble;
      p.y=1050-503*rise*(1-tuck)-367*peek-27*beat(u,.15,.32,.58)-29*beat(shake,.03,.23,.47);
      p.gx=-.42*surprise+.51*beat(shake,-.1,.21,.52);
      p.gy=.84*surprise+.82*beat(shake,-.1,.17,.57);
      p.tilt=-8*surprise+5*tremble;
      p.headY=8*surprise;
      p.smile=.21+.4*peek;
      p.wide=.82*surprise+.9*beat(shake,-.09,.16,.6);
      p.shy=.54*tuck*(1-peek);
      p.spring=.79*surprise-.73*sin(tuck*PI)+.77*tremble;
      if(u>.29&&u<next+.27)p.action='both';
      return;
    }
    if(d===6) {
      const rise=ramp(u,-.06,.49);
      const leave=sat((u-next+.23)/.88);
      p.x=1110-43*rise;
      p.y=683-207*rise-24*arc(u,.19,.64);
      p.gx=.51*leave;p.gy=.07;
      p.tilt=-8*rise+14*leave;p.headX=14*leave;
      p.smile=.72;
      p.wink=u>.51&&u<.73;
      hideFromTail(p,1-leave,c,t);
      return;
    }
    const wake=sat((u-.03)/.85);
    const leap=arc(u,.15,.76);
    const land=beat(u,.69,.81,1);
    const glance=ramp(u,.41,.78)*(1-ramp(u,Math.max(1.17,next+.12),Math.max(1.58,next+.61)));
    p.y+=-74*leap+34*land-15*arc(u,.88,1.21);
    p.x+=-43*land+15*arc(u,.88,1.25);
    p.h-=165*leap+67*land;
    p.gx=.95*glance;p.gy=-.76*glance;
    p.tilt=8*leap-10*glance+5*land;
    p.headX=17*glance;p.headY=-8*glance;
    p.smile=.48+.22*ramp(u,next,next+.37);
    p.shy=.42*ramp(u,next+.16,next+.61);
    p.squint=.82*land;
    p.wide=.84*glance;
    p.spring=-.7*leap+.78*land;
    if(u>next+.46&&u<span-.32)p.action='cover';
    hideFromTail(p,wake,c,t);
  }

  window.drawDaily = function drawDaily({ctx:c,rig,t,p:base,clip=null,at=0,id,u,span,next,lang}) {
    const p={x:1055,y:376,h:1990,...base};
    const d=Number(id);
    const length=span||clip?.duration||2;
    const split=next??clip?.cues?.[1]?.[0]??length*.5;
    const look=(x,y)=>{p.gx=x;p.gy=y;p.focus=.87;};
    if([1,2,6,7].includes(d)) {
      hideAndSeek(c,p,d,u,length,split,clip,t);
    } else if(d>=3 && d<=5) {
      near(c,p,['a','b','c'][d-3],u);
    } else if(d===8 || d===9) {
      // The schedule's first departure sits behind her cheek. Once she moves,
      // all four digits, including the day-period marker, remain unobstructed.
      const over=d===8?ramp(u,.02,Math.max(.72,split+.06)):1;
      const back=d===9?ramp(u,.04,Math.max(.79,split+.37)):0;
      const step=sin(Math.PI*over);
      // Return before the next skit. The pinned time stays visible throughout her reply.
      const leave=d===9?ramp(u,length+.26,length+.94):0;
      layer(c,1-leave,()=>DayThings.draw(c,'journey',{x:790-114*back-65*leave,y:428,scale:1,locale:lang,t}));
      p.x+=(343*over-114*back)*(1-leave);
      p.y+=(86*over-28*step+11*back)*(1-leave)-16*sin(PI*leave);
      p.h-=(471*over-78*back)*(1-leave);
      p.bodyTilt=4*step;
      p.tilt=-6*step+5*over-7*back;
      p.smile=.41+.29*over-.17*back;p.shy=.16*back;
      p.blush=.28+.22*back;
      const check=d===8?beat(u,.02,.47,split+.53):0;
      look(-.7*check,.14*check);
      if(d===8)p.nod=beat(u,split+.1,split+.33,split+.62)*.43;
      if(d===9)p.squint=beat(u,split-.09,split+.22,split+.56)*.76;
    } else if(d>=10&&d<=12) {
      courier(c,p,d,u,length,split,clip);
    } else if(d>=13&&d<=15) {
      afterWork(c,p,d,u,length,split,lang);
    }
    rig.draw(c,t,p,clip,at);
  };
})();
