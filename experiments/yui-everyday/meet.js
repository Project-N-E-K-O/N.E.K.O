// The first answer chooses a reaction. The second, written in the actual
// compact composer, becomes the label on the cushion for this scene only.
(() => {
  'use strict';
  const clamp=x=>Math.min(1,Math.max(0,x));
  const ease=(v,a,b)=>{const x=clamp((v-a)/(b-a));return x*x*(3-2*x)};
  const hop=(t,d)=>t>=0&&t<=d?Math.sin(t*Math.PI/d)**2:0;
  function testSeat(v,remaining) {
    // The two squish cues are relative to the second phrase in every dub.
    // Seat.draw uses a 0..1 cycle whose deepest point is at 23%.
    const first=v+.23,second=v-.29,period=.52;
    const cycle=clamp((first/period+.23)%1);
    const cushion=first<-.23*period||second>.77*period?0:cycle;
    const press=s=>ease(s,-.1196,0)*(1-ease(s,0,.115));
    const lift=(s,d)=>{const x=clamp((s-.047)/d);return 4*x*(1-x)};
    const settle=ease(v,Math.max(.77,remaining-.47),Math.max(1,remaining+.24));
    return {
      cushion, lean:ease(v,-.78,-.27)*(1-settle),settle,
      tap:press(first),push:press(second),
      up:lift(first,.33),bounce:lift(second,.41),
      echo:hop(second-.40,.23)
    };
  }
  window.drawMeet=function({ctx,rig,t,p,clip,at,id,u,span,next,lang,word,choice,cover,fin,age}){
    const v=u-next,out=u-span,r=(a,b)=>ease(u,a,b),k=(a,b)=>ease(v,a,b);
    const named=id>=1605||fin;
    const settling=[1602,1603,1605].includes(id);
    const alpha=choice?0:cover?.37:settling?ease(age,.43,.83):id===1601||id===1604?1-ease(out,-.16,.19):1;
    const test=id===1603?testSeat(v,span-next):null;
    const invite=fin||id>1603?1:test?k(-.71,-.3):id===1602?r(.24,.93):0;
    const focus=named?(id===1605?r(.02,next+.26):1):0;
    const tag=named?(id===1605?k(-.13,.42):1):0;
    const glow=id===1606?k(-.71,.41):fin?1:0;
    drawPlatform(ctx,{t,station:0,warm:glow*.41,light:.56*tag,home:.36*glow});
    const cushion=test?test.cushion:id===1602?r(.71,1.39):0;
    // Keep the pink pillow and armrest clear of her hair on the lean.
    ctx.save();
    if(test)ctx.translate(-41*test.lean,0);
    Seat.draw(ctx,{t,invite,cushion,tag,word,lang,focus,alpha});
    ctx.restore();
    p.x=1090;p.y=376;p.h=1990;p.focus=.9;p.smile=.49;p.blush=.43;
    if(cover){
      p.tilt=6;p.headX=-6;p.shy=.24;
    } else if(id===1601){
      const glance=r(-.29,.04)*(1-r(.28,Math.min(.87,span-.03)));
      const listen=r(.21,.83);
      p.headX=-15*glance;p.headY=-6*glance;
      p.gx=-.82*glance;p.gy=-.44*glance;p.wide=.32*listen;
      p.tilt=6-14*listen;p.h+=83*listen;p.x-=38*listen;
      p.spring=.25*hop(u+.06,.49);
      if(choice){p.tilt=6+Math.sin(t*2);p.gx=-.28;p.headX=-7;p.gy=-.12}
    } else if(id===1602){
      const seq=NearYui.seq.a;
      const frame=seq.peak+(v<0?v:(seq.end-seq.peak)*v/Math.max(1.73,span-next+.36));
      const step=r(-.08,.76);
      p.x-=61*step;p.y+=10*step;
      if(frame>=0&&frame<=seq.end)NearYui.apply(p,{...seq,dir:-1,variant:'a'},frame);
      p.blush=.61;
    } else if(test){
      const {tap,push,up,bounce,lean,echo,settle}=test;
      const denial=r(-.13,.08)*(1-k(-.75,-.48));
      // A cautious press, then a much bigger rebound than she bargained for.
      // She checks the cushion first and looks back at you in midair.
      const watch=k(-.84,-.55)*(1-k(.39,.63));
      const caught=k(.38,.54)*(1-k(.66,.86));
      const grin=k(.64,.95)*(1-.4*settle);
      const dip=.66*tap+push,rise=.44*up+bounce;
      p.wide=.56*denial+.32*up+.85*caught;
      p.shake=.69*denial;p.stern=.42*denial;
      p.smile=.22+.16*up+.16*k(.21,.42)+.47*grin;
      p.blush=.5+.31*k(.32,.8)-.23*settle;p.shy=.5*grin;
      p.gx=-.84*watch;p.gy=-.52*watch+.15*caught;
      p.x-=90*lean+13*push-35*bounce;
      p.y+=37*lean+56*dip-86*rise+12*echo;
      p.h-=127*lean+36*dip-54*rise;
      p.headX=-17*watch+4*caught;p.headY=-5*watch-9*dip+10*rise-5*echo;
      p.bodyY=5*rise-6*dip;p.bodyTilt=-4*lean+4*bounce;
      p.tilt=-6*lean-5*tap+9*push+12*bounce+5*grin;
      p.squint=.4*tap+.97*push+.64*echo;
      p.spring=-.87*dip+.82*rise-.33*echo;
    } else if(id===1604){
      const proud=hop(u+.09,.49);
      const ask=k(-.4,.26);
      p.nod=.47*(1-ask);p.y+=-27*proud+11*hop(u-.31,.26);
      p.tilt=-6+14*ask;p.smile=.66;p.wide=.19*ask;
      p.gx=-.37*(1-ask);p.headY=5*(1-ask);
      if(choice){p.tilt=5+Math.sin(t*2.2);p.gx=-.4;p.gy=-.2;p.headX=-10}
    } else if(id===1605){
      const yes=hop(v+.12,.54);
      p.gx=-.84;p.gy=-.47;p.headX=-17;p.headY=-5-7*yes;
      p.tilt=-7;p.squint=.86*yes;p.spring=-.39*yes;p.y+=18*yes;
      p.smile=.68;p.blush=.57;p.bodyTilt=-5;
    } else if(id===1606) {
      const up=r(-.26,.42),toward=k(-.72,.15),makeRoom=k(-.1,.79);
      p.headX=-17*(1-up)+4*makeRoom;p.headY=-5*(1-up);
      p.gx=-.84*(1-up);p.gy=-.47*(1-up);
      p.x+=94*makeRoom-39*toward;p.h+=192*toward;p.y+=23*toward-19*hop(v+.11,.54);
      p.tilt=-7+14*up;p.blush=.6+.17*toward;p.smile=.61;
      p.intimacy={gaze:.87*up,soft:.67*toward,smile:.81*toward,flush:.58*toward};
    } else if(fin) {
      const back=1-ease(age,.11,.91);
      p.x+=55*back;p.h+=192*back;p.y+=23*back;
      p.smile=.64;p.tilt=7;p.blush=.56;p.focus=.86;
    }
    rig.draw(ctx,t,p,clip,at);
  };
})();
