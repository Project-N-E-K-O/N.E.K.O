// Stateless poses, with t in local seconds. Call on a fresh renderPose() just before rig.draw().
// A positive dir travels to screen right. Existing gaze targets and UI stay put.
(() => {
  'use strict';
  const duration = Object.freeze({
    pounce: 1.30, peek: 1.36, jolt: .68, wobble: 1.02,
    hop: 1.06, skip: .98, duang: 1.82, bob: 1.92, puni: 1.10, nuzzle: 1.47
  });
  const clamp = (v,lo,hi) => Math.min(hi,Math.max(lo,v));
  const smooth = x => x <= 0 ? 0 : x >= 1 ? 1 : x*x*(3-2*x);
  // Airborne motion follows a parabola. The squat and recovery overlap contact.
  function arc(t, lift, land) {
    const x = (t-lift)/(land-lift);
    return x <= 0 || x >= 1 ? 0 : 4*x*(1-x);
  }

  function yuiBoing(p, action, t, amount=1, dir=1) {
    const end = duration[action];
    if (!p || p.photoLook || !(t>0 && t<end) || !(amount>0)) return p;
    const a = clamp(amount,0,1.15), d = dir < 0 ? -1 : 1;
    const h = p.h ?? 1900, x = p.x ?? 800, y = p.y ?? 350;
    // The Cubism root is anchored near the eye line. Move the character in
    // this 1600x900 coordinate system without scaling the interface around it.
    const k = clamp(h/1990,.56,1.18);
    const close = smooth((Math.min(x,1600-x)-165)/365);
    const ramp = (from,to) => smooth((t-from)/(to-from));
    const hold = (from,peak,release,last) => ramp(from,peak)*(1-ramp(release,last));
    const bump = (from,peak,last) => hold(from,peak,peak,last);
    const add = (key,v) => { p[key]=(p[key]??0)+a*v; };
    const show = (key,v) => { p[key]=Math.max(p[key]??0,clamp(a*v,0,1)); };
    const root = (dx,dy,zoom=0) => {
      p.x=x+a*d*k*dx;
      p.y=y+a*k*dy;
      // A close-up may crop ears, never an eye. In a settings window leave
      // more room for the narrow strip of stage occupied by the character.
      const depth = a*zoom*(zoom>0 ? .38+.62*close : 1);
      p.h=h+clamp(h*depth,-h*.22,Math.max(0,5140-h));
    };
    const pose = (turn,pitch,roll,tx,ty,tr) => {
      add('headX',turn*d); add('headY',pitch); add('tilt',roll*d);
      add('bodyX',tx*d); add('bodyY',ty); add('bodyTilt',tr*d);
    };
    const eyes = (weight,dx,dy) => {
      if (p.lookAt || !(weight>0)) return;
      const focus=clamp(weight*a,0,1);
      p.gx=(p.gx??0)*(1-focus)+focus*d*dx;
      p.gy=(p.gy??0)*(1-focus)+focus*dy;
      show('focus',weight);
    };
    const push = (dx,dy,strength) => {
      if (strength <= 0 || p.puni?.strength>0) return;
      p.puni={x:dx*d,y:dy,strength:clamp(strength*a,0,1)};
    };

    // Drive the ear, bow and ponytail springs with signed vertical velocity.
    // Sample the curve itself to avoid dependence on frame rate or past poses.
    const travel = (curve, speed) => {
      const dt=1/120;
      const velocity=(curve(t-dt)-curve(t+dt))/(2*dt);
      p.spring=clamp((p.spring||0)+a*velocity/speed,-1,1);
      return curve(t);
    };
    // Let the knees take the extra movement in closer framing.
    const room = clamp((y-.14*h-23)/(a*k*103),.28,1);
    const leg = (v,start,peak,last) => v<peak ? smooth((v-start)/(peak-start)) : 1-smooth((v-peak)/(last-peak));

    if(action==='pounce'){
      // Notice, recoil, arrive before the hair, linger, then spring away.
      const wind=bump(0,.13,.27), rush=hold(.13,.36,.64,.92);
      const closeUp=rush-.118*hold(.36,.475,.63,.79);
      const heel=bump(.79,.928,1.07), echo=bump(.94,1.073,end);
      const chin=bump(.23,.37,.58);
      root(24*rush-9*wind-6*heel,30*wind-14*rush+27*chin+23*heel-7*echo,
        1.41*closeUp-.078*wind-.071*heel+.058*echo);
      pose(-5*rush+4*heel, -9*wind+6*rush-10*chin-5*heel,-7*rush+3*heel,
        3*rush, -5*wind+6*rush-4*heel,2*rush);
      eyes(hold(.01,.12,.71,1.09),.035,.035);
      show('wide',.84*bump(.105,.318,.58));
      show('bulge',.72*chin+.21*rush);
      show('blush',.68*rush);
      show('smile',.62*hold(.388,.532,.78,1.14));
      show('squint',.55*wind+.51*heel);
    } else if(action==='peek'){
      const scan=hold(.01,.11,.76,1.19), lean=hold(.075,.42,.86,1.263);
      const first=bump(.23,.41,.606), closer=bump(.546,.74,.96), recoil=bump(1.04,1.225,end);
      root(58*lean+16*closer-9*recoil,17*lean-13*first+11*closer-5*recoil,.352*lean+.106*closer-.041*recoil);
      pose(12*lean-5*closer,-4*lean+7*closer,-15*lean-4*first+5*recoil,4*lean,2*lean,-4*lean);
      eyes(scan,.53-.42*closer,-.09);
      show('wide',.45*first+.58*closer);
      show('bulge',.19*first+.33*closer);
      show('smile',.52*hold(.63,.90,1.07,end));
    } else if(action==='jolt'){
      const jump=bump(.01,.13,.314), settle=bump(.196,.322,.475);
      const env=hold(.058,.143,.21,.506);
      const shake=env*Math.sin(2*Math.PI*(t-.13)*7.16)*Math.exp(-3.1*Math.max(0,t-.18));
      const alert=hold(.014,.101,.277,.58);
      root(7.3*shake-9*jump,-44*jump+14*settle+3*shake,.114*jump-.029*settle);
      pose(-7*jump+3.1*shake,12*jump-6*settle,6*jump-3.6*shake,-2*jump,3*jump,1.7*shake);
      eyes(alert,.29,.18);
      show('wide',alert);
      show('bulge',.31*jump);
      show('squint',.76*bump(.378,.455,.572));
    } else if(action==='wobble'){
      const lean=bump(0,.18,.315)-.9*bump(.293,.43,.55)+.49*bump(.543,.66,.78)-.19*bump(.77,.879,end);
      const lag=bump(.06,.23,.39)-.78*bump(.382,.501,.623)+.38*bump(.61,.736,.863)-.12*bump(.849,.923,end);
      const tension=hold(0,.154,.544,.954);
      root(24*lag,-9*Math.abs(lean)+6*lag,.082*tension);
      pose(18*lean,4*lag-4*Math.abs(lean),-19*lean,2*lag,1.4*lag,-4*lag);
      eyes(tension,-.24*lean,.1);
      show('squint',.65*bump(.187,.302,.44)+.38*bump(.462,.567,.701));
      show('blush',.86*tension);
    } else if(action==='hop'||action==='skip'){
      const big = action==='hop';
      const wind=big ? bump(0,.17,.255) : bump(0,.097,.16);
      const leap=big ? arc(t,.18,.65) : arc(t,.105,.425);
      const land=big ? bump(.57,.694,.808) : bump(.361,.448,.516);
      const echo=big ? arc(t,.719,.953) : arc(t,.451,.759);
      const settle=big ? bump(.899,.974,end) : bump(.703,.795,end);
      const high=big ? 84 : 51, second=big ? 19 : 42;
      const compress=wind+.86*land+.38*settle;
      const joy=hold(.05,.225,.632,end);
      root((big ? 17 : 27)*leap-(big ? 7 : 21)*echo,
        (big ? 37 : 19)*compress-high*leap-second*echo,
        -.054*compress+.074*leap+.03*echo);
      pose(4*leap-6*echo,10*leap+6*echo-12*compress,-10*leap+9*echo,
        2*leap-2*echo,6*leap+4*echo-7*compress,-4*leap+3*echo);
      eyes(joy,.21*(leap-echo),.32*leap-.146*compress);
      show('squint',.83*compress);
      show('wide',.30*leap);
      show('smile',.87*joy);
      show('blush',.58*joy);
      show('bulge',.18*land);
    } else if(action==='duang'){
      // Three impatient jumps. Positive spans absorb the landing, then
      // launch again. The last little oscillation only moves her shoulders.
      const dip = v => 81*leg(v,0,.12,.21)+68*arc(v,.59,.74)
        +49*arc(v,1.06,1.19)+26*arc(v,1.43,1.55);
      const lift = v => 93*arc(v,.21,.59)+79*arc(v,.74,1.06)
        +48*arc(v,1.19,1.43)+11*leg(v,1.55,1.642,end);
      const drop=travel(v=>dip(v)-room*lift(v),1080);
      const up=lift(t)/93, crouch=dip(t)/81;
      const sway=arc(t,.21,.59)-.79*arc(t,.74,1.06)+.43*arc(t,1.19,1.43);
      const trail=arc(t-.046,.21,.59)-.79*arc(t-.046,.74,1.06)+.43*arc(t-.046,1.19,1.43);
      const drive=hold(.08,.25,1.39,1.733);
      // The body follows the chin by 1-2 frames. Depth is isotropic.
      root(17*trail,drop,.062*drive-.035*up-.109*crouch+.034*p.spring);
      pose(8*sway,7*up-12*crouch+3*p.spring,-9*sway,2*trail,6*up-8*crouch,-4*trail);
      eyes(drive,.19*sway,.25*up-.24*crouch);
      show('squint',.93*crouch);
      show('wide',.46*up);
      show('smile',.85*hold(.042,.18,1.465,end));
      show('blush',.81*drive);
      show('bulge',.34*crouch+.12*up);
    } else if(action==='bob'){
      // A hesitant inhale, another attempt, two much smaller aftershocks.
      const dip=v=>89*leg(v,0,.22,.37)+64*leg(v,.62,.77,.908)
        +38*leg(v,1.188,1.34,1.43)+11*leg(v,1.61,1.7,end);
      const lift=v=>57*leg(v,.37,.50,.62)+51*leg(v,.908,1.06,1.188)
        +22*leg(v,1.43,1.53,1.61);
      const drop=travel(v=>dip(v)-room*lift(v),757);
      const up=lift(t)/57, duck=dip(t)/89;
      const look=hold(.011,.144,.60,.886)-.79*hold(.703,.933,1.189,1.459);
      const holdBreath=hold(.08,.26,1.13,1.76);
      const shiver=Math.sin((t-.16)*31)*bump(.063,.211,.36)
        +.62*Math.sin((t-.76)*31)*bump(.62,.76,.96);
      root(18*look+4*shiver,drop,.044*holdBreath-.096*duck+.087*up);
      pose(11*look+2.3*shiver,-10*duck+8*up,8*look+2*shiver,2*look,-6*duck+4*up,2*look);
      eyes(holdBreath,.59*look,.35*duck-.18*up);
      show('squint',.56*bump(.64,.812,.942)+.51*bump(1.193,1.341,1.49));
      show('wide',.51*bump(.023,.147,.362)+.64*up);
      show('blush',.79*holdBreath);
      show('smile',.67*hold(1.16,1.507,1.64,end));
      show('bulge',.19*duck);
    } else if(action==='puni'){
      const reach=hold(.014,.214,.506,.837);
      const stretch=hold(.071,.26,.47,.541);
      const tug=stretch*(.955+.045*Math.cos(27*(t-.26)));
      const snap=bump(.47,.606,.73), echo=bump(.633,.754,.903);
      root(16*reach+16*tug-27*snap+9*echo,8*reach-13*snap+8*echo,.22*reach+.11*tug-.047*snap);
      pose(-9*tug+10*snap-4*echo,-6*tug+3*snap,2*tug-11*snap+4*echo,2*reach,-2*tug,2*tug);
      eyes(hold(0,.14,.635,1.01),.43,-.04);
      // The mesh owns the spring. Let go at full stretch rather than easing
      // the pull to zero before the rig gets a chance to react.
      if(t<.50) push(.98,.24*Math.sin(11*t),tug);
      show('bulge',.20*reach+.24*snap);
      show('squint',.89*snap);
      show('smile',.76*hold(.54,.704,.78,end));
      show('blush',.96*hold(.108,.284,.73,end));
    } else if(action==='nuzzle'){
      const left=hold(.01,.29,.35,.618), right=hold(.508,.81,.91,1.16);
      const press=left+right, sway=left-right, rise=hold(0,.23,.98,1.368);
      const trail=bump(1.02,1.196,end);
      root(31*sway+9*trail,16*press-12*trail,.204*rise+.121*press);
      pose(-8*sway,5*rise-7*press,-11*sway+4*trail,2.8*sway,-2*press,-3*sway);
      eyes(rise,.18*sway,-.12);
      // Let each cheek recoil just as the eyelids close in contentment.
      if(t<.20) push(1,.22,.46*ramp(.02,.16));
      if(t>.54 && t<.71) push(-1,.22,.46*ramp(.54,.682));
      show('bulge',.115*press+.15*trail);
      show('smile',.94*rise);
      show('squint',.98*press+.15*rise);
      show('blush',.94*hold(.01,.225,1.015,end));
    }
    return p;
  }

  yuiBoing.duration=duration;
  window.yuiBoing=yuiBoing;
})();
