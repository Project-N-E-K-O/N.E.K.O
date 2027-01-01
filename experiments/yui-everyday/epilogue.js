// Rain on cue. The weather stops before the first imitation. All subsequent
// droplets come from the actress's voice, not a visual or audio rain loop.
(() => {
  'use strict';
  const unit=x=>Math.min(1,Math.max(0,x));
  const smooth=x=>unit(x)**2*(3-2*unit(x));
  const ease=(x,a,b)=>smooth((x-a)/(b-a));
  const hold=(x,a,b,c,d)=>ease(x,a,b)*(1-ease(x,c,d));
  const hop=(x,d=.5)=>x<0||x>d?0:Math.sin(Math.PI*x/d)**2;
  function drop(p,u,next,second=false) {
    const length=Math.max(.46,next);
    const beat=(at,scale)=>hop(u-length*at,Math.min(.55,length*.39))*scale;
    const first=beat(-.014,1),again=beat(.38,second?.78:1.15),nod=first+again;
    const release=beat(.14,1)+beat(.54,second?.6:1.04);
    p.tilt+=10*(first-again);p.headY+=-9*nod+4*release;
    p.y+=24*nod-13*release;p.spring+=-.59*nod+.29*release;
    p.squint=.74*nod;p.bodyTilt-=3*(first-again);
  }
  window.drawEpilogue=function({ctx,rig,t,p,clip,at,id,u,span,next,lang,slide,aim,choice,cover,fin,invite,age,third}) {
    const v=u-next,out=u-span;
    const r=(a,b)=>ease(u,a,b),k=(a,b)=>ease(v,a,b);
    const final=invite||fin||id>=1512||slide>.001;
    const transition=id===1502?ease(u,third-.48,third+.6):0;
    const station=cover?.42:id===1501?.42:id===1502?.42+.58*transition:1;
    const rain=id===1502?ease(u,third,third+.21):id===1503?1-r(-.67,-.23):0;
    const soft=final||id===1511?1:id===1510?k(-1.18,.28):0;
    const dawn=id===1503?k(-.35,.71):id>1503||final?1:0;
    drawPlatform(ctx,{t,station:station*(1-.94*slide),rain,light:.23*dawn+.57*soft,home:.12*dawn+.64*soft,
      warm:.11*dawn+.12*soft});
    // Moving left to center stage puts her face in the viewer's line of sight.
    const middle=id===1502?transition:id===1503||id===1504?1:id===1505?1-r(-.15,.87):0;
    p.x=1066-201*middle;p.y=380+5*middle;p.h=1980+22*middle;
    p.focus=.88;p.smile=.43;p.blush=.35;p.headY=0;p.tilt=0;p.bodyTilt=0;p.spring=0;
    if(cover){
      p.smile=.59;p.tilt=6;p.headX=-4;p.blush=.46;
      p.wink=hold(t,1.3,1.44,1.56,1.8)>.15;
    }else if(id===1501){
      const lift=hop(u+.09,.52),land=hop(u-.36,.36),ask=k(-.36,.51);
      p.y-=34*lift-13*land;p.spring=.61*lift-.58*land;
      p.headX=-10*(1-ask);p.tilt=6-11*ask;p.blush=.55;p.wide=.29*ask;
      p.action=u<Math.min(1.48,next+.35)?'wave':'';
      p.smile=.7;p.nod=.23*ask;
    }else if(id===1502){
      const tell=hold(u,.02,.41,next+.2,next+.66);
      const move=hop(u-third+.32,.78);
      p.y-=32*move-11*hop(u-third-.3,.3);p.spring=.41*move-.39*hop(u-third-.34,.29);
      p.headX=-12*tell;p.gx=-.59*tell;p.bodyTilt=-4*tell;
      p.tilt=-5+11*k(-.1,.35)-8*transition;p.smile=.57;p.blush=.41;
      p.wink=u>=third-.02&&u<third+.25;
    }else if(id===1503){
      const listen=r(-.48,.04)*(1-k(-.17,.43)),down=k(-.06,.53);
      p.gx=.44*listen-.31*down;p.gy=.74*listen-.31*down;
      p.headY=10*listen-7*down;p.headX=9*listen;p.wide=.65*listen;
      p.tilt=13*listen-5*down;p.smile=.44-.4*down;
      p.squint=.88*hop(v+.23,.21);p.y+=14*down;
    }else if(id===1504){
      const think=1-r(-.36,.22),shower=k(-.28,.22)*(1-ease(out,-.4,.12));
      const side=hold(v,-.19,.13,span-next-.41,span-next+.07);
      p.headX=-8*think;p.gx=-.4*think;p.gy=-.22*think;
      p.y+=14*think;p.tilt=-5*think;p.smile=.24+.39*shower;p.blush=.57;
      drop(p,u,next);
      p.y-=25*hop(v+.16,.54);p.h+=86*side;
      p.x+=18*shower*Math.sin(9.7*v);p.bodyTilt+=3*shower*Math.sin(9.7*v);
      p.shake=.52*shower;p.squint+=.92*shower;p.spring+=.18*shower*Math.sin(14*v);
    }else if(id===1505){
      const hopOver=hop(u+.04,.73),beam=k(-.45,.21);
      p.y-=30*hopOver-17*hop(u-.52,.38);p.spring=.54*hopOver-.42*hop(u-.52,.33);
      p.focus=.9;p.headY=6*hopOver;p.tilt=-8+14*beam;p.wide=.26*beam;
      p.headX=-7*beam;p.smile=.67;p.blush=.58;
      if(choice){p.gx=-.42;p.gy=-.26;p.tilt+=1.6*Math.sin(2.24*t)}
    }else if(id===1506){
      const glance=hold(u,-.21,.12,next-.32,next+.16),hide=ease(u,span*.61,span*.95);
      p.gx=-.4+.42*glance;p.gy=.86*glance;p.headY=13*glance-12*hide;
      p.tilt=6-14*glance;p.y+=611*hide;p.x-=319*hide;p.h-=80*hide;
      // Her face ducks out. Two very visible ears give the rain away.
      p.y-=29*hop(u-span*.55,.42);
      p.squint=.88*hide;p.spring=-.68*hop(u-span*.61,.59);
      p.blush=.7;p.smile=.38;p.bodyTilt=-3*hide;
    }else if(id===1507){
      const progress=unit(u/Math.max(.45,next));
      const peek=ease(progress,.24,.46);
      const stand=ease(progress,.53,.89);
      const hush=1-stand;
      const laugh=k(-.64,.06)*(1-ease(out,-.5,.14));
      p.y+=(611-189*peek)*hush-39*hop(progress-.76,.24);
      p.x-=319*hush+23*hush*Math.sin(t*5);p.h-=80*hush;
      p.headY=-12*hush+18*hush*peek;p.wide=.68*peek*hush;
      p.gx=-.5*peek*hush;p.gy=.54*peek*hush;
      p.spring=.45*hop(progress-.76,.24);
      p.smile=.53;p.blush=.69;p.tilt=6*hush;
      drop(p,u,next,true);
      const bump=hop(v+.33,.42)+.61*hop(v-.03,.46);
      p.shake=.49*laugh;p.squint=Math.max(p.squint,.97*bump);p.y-=31*bump;
      p.tilt+=10*laugh;p.spring+=.65*bump-.33*hop(v-.43,.33);
      p.shy=.39*laugh;p.bodyTilt+=4*laugh;
    }else if(id===1508){
      const shock=1-k(-.31,.12),leap=hop(u+.26,.55),land=hop(u-.18,.38),peek=k(-.32,.45);
      p.gx=-.62*shock;p.gy=.44*shock;p.headX=-17*shock;p.headY=9*shock;
      p.tilt=6+8*shock-14*peek;p.y-=49*leap-29*land+18*hop(u-.44,.37);
      p.x+=51*leap-33*peek;p.h+=76*peek;p.wide=.96*shock;p.blush=.62;
      p.spring=.97*leap-.91*land+.44*hop(u-.53,.41);p.smile=.21+.38*peek;
      p.squint=.97*land;
    }else if(id===1509){
      const giggle=hop(u+.12,.42)+.76*hop(u-.21,.38);
      const hide=1-k(-.47,.19);
      p.x-=33*hide;p.h+=76*hide;p.shy=.39*hide;p.squint=.94*giggle;p.smile=.63;
      p.blush=.62;p.spring=.41*giggle;p.y-=19*giggle;p.tilt=-8+15*k(-.24,.31);
      p.headY=-7*giggle;p.gx=-.31*hide;
    }else if(id===1510||id===1511){
      // Both lines use one expression clock. The subtitle and the active
      // voice can change while she is turning her eyes away.
      const first=id===1510;
      const {start,peak,tail,pickup,hold:rest}=window.rainTiming(lang);
      const pause=first?out+tail:rest+u-pickup;
      const thought=first?hold(u,-.34,.22,next-.5,next+.12):0;
      const settle=first?k(-.57,.32):1;
      const begun=first?r(start,peak):1;

      // Wait for a reaction. She catches herself, seals her lips, then
      // drops her gaze before her chin and ears sink.
      const caught=hold(pause,-.13,.19,.32,.63);
      const avoid=hold(pause,.28,.49,.82,1.16);
      const press=hold(pause,.26,.52,.70,1.01);
      const dip=hold(pause,.39,.83,.94,1.54);
      const close=hold(pause,.55,.73,.91,1.23);
      const ears=hold(pause,.41,.76,.94,1.33);
      // The eyes find the listener while the head is still low. The smile
      // lasts long enough to read at desktop size, then she hides it.
      const peek=hold(pause,1.01,1.22,1.35,1.67);
      const rise=hold(pause,1.14,1.56,1.71,2.24);
      const grin=hold(pause,.71,1.28,1.66,2.16);
      const shy=hold(pause,1.65,1.94,2.59,2.94);
      const soften=first?0:ease(out,.04,1.04);
      const side=hold(pause,1.70,1.94,rest+.50,rest+1.18);
      const turn=ease(pause,1.81,rest+.19)*(1-soften);
      // Give the small breath between the two halves of 1511 room.
      const fluster=first?0:hop(v+.91,.89);
      const laugh=first?0:hold(v,-1.04,-.59,-.36,.19);
      const glance=first?0:k(-.13,.57)*(1-soften);
      const duck=dip+.43*fluster;
      const smile=grin+.61*laugh;
      const squint=close+.77*fluster;
      const sidestep=side+.18*fluster;
      const blink=.99*close+.82*hop(pause-rest+.125,.235)+.53*fluster;
      p.gx=.42*thought+.45*avoid-.59*sidestep+.44*glance;
      p.gy=-.27*thought-.38*avoid+.14*peek-.42*sidestep+.12*glance;
      p.headX=9*thought+11*dip-3.6*rise-16*turn+7*glance;
      p.headY=-5*thought+3.1*caught-12*duck+3*rise-6*turn+2*glance;
      p.bodyTilt=-2*dip+2.4*turn;
      p.tilt=5-9*settle+8.4*dip-4.1*rise+11*turn+8*soften;
      p.y+=12*duck-3*caught-4*rise+5*turn;
      p.smile=.47-.15*settle+.13*soften;
      p.intimacy={
        gaze:unit(.52*settle+.29*caught-.38*avoid+.35*rise-.47*sidestep+.23*glance),
        soft:.33*settle+.32*dip+.47*grin+.18*turn,
        blink,smile:.24*settle-.13*press+.67*grin+.22*laugh+.11*soften,
        part:.8*hop(pause-1.15,.53),
        flush:.14*settle+.52*begun+.34*ease(pause,.16,1.10)-.5*soften
      };
      p.shyReaction={caught,avoid,press,duck,peek,smile,sidestep,squint,ears:ears+.48*shy+.4*fluster};
    }else if(invite){
      p.tilt=4;p.smile=.45;
      p.intimacy={gaze:.52,soft:.33,smile:.35,flush:.5-.28*ease(age,0,1.7)};
    }else{
      p.tilt=6*ease(age,0,.62);p.smile=.56;
      p.intimacy={gaze:.62,soft:.4,smile:.46,flush:.23};
    }
    if(slide>0){
      const m=slide;
      p.h+=(1450-p.h)*m;p.x+=(270-p.x)*m;p.y+=(541-p.y)*m-39*Math.sin(Math.PI*m);
      p.bodyTilt=4*Math.sin(Math.PI*m);p.headX=10*m;p.tilt-=5*m;p.smile=.44;p.focus=.7*m;
      if(aim&&m>.84){p.lookAt=aim;p.focus=.65}
    }
    for(const [key,value] of Object.entries(p))if(typeof value==='number'&&!Number.isFinite(value))
      throw new Error('Invalid pose '+key);
    rig.draw(ctx,t,p,clip,at);
  };
})();
