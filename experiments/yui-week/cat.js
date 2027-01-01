function registerWeekCat(art) {
  'use strict';
  const unit = x => Math.max(0, Math.min(1, x));
  const smooth = x => { x = unit(x); return x*x*(3-2*x); };
  const mix = (a,b,k) => a+(b-a)*k;
  const tau = Math.PI * 2;

  async function still(src) {
    const img = new Image();
    img.src = src;
    await img.decode();
    return img;
  }

  // Extract native composited frames (including GIF disposal and WebP delays).
  // This keeps the clip on the cinema clock even if rendering isn't real time.
  async function sequence(key, first, count, stride = 1) {
    const src = art[key];
    if (!window.ImageDecoder) {
      const img = await still(src);  // Older interactive browsers use native playback.
      return () => img;
    }
    const data = Uint8Array.from(atob(src.split(',')[1]), x => x.charCodeAt(0));
    const decoder = new ImageDecoder({ type:src.slice(5,src.indexOf(';')), data, preferAnimation:true });
    const frames = [];
    let end = 0;
    try {
      await decoder.tracks.ready;
      const n = Math.min(count, decoder.tracks.selectedTrack.frameCount);
      for (let i=first; i<n; i++) {
        const { image } = await decoder.decode({ frameIndex:i });
        try {
          const time = image.timestamp / 1e6;
          end = time + image.duration / 1e6;
          if ((i-first) % stride === 0) frames.push({ time, img:await createImageBitmap(image) });
        } finally { image.close(); }
      }
    } finally { decoder.close(); }
    return seconds => {
      const when = key === 'sit' ? Math.max(0,seconds) % end : Math.max(0,seconds);
      for (let i=frames.length-1; i>0; --i) if (frames[i].time <= when) return frames[i].img;
      return frames[0].img;
    };
  }

  function paw(ctx,x,y,scale) {
    if (scale <= 0) return;
    ctx.save();
    ctx.translate(x,y);
    ctx.rotate(-.32);
    ctx.scale(scale,scale);
    ctx.fillStyle='#eb8390';
    ctx.beginPath();
    ctx.moveTo(0,-3);
    ctx.bezierCurveTo(-10,-3,-22,12,-17,19);
    ctx.bezierCurveTo(-13,25,-5,19,0,20);
    ctx.bezierCurveTo(9,20,16,25,18,18);
    ctx.bezierCurveTo(21,10,11,-3,0,-3);
    ctx.fill();
    for (const i of [-1.5,-.5,.5,1.5]) {
      ctx.beginPath();
      ctx.ellipse(i*13, Math.abs(i) < 1 ? -15 : -6,5.8,8.2,i*.34,0,tau);
      ctx.fill();
    }
    ctx.restore();
  }


  const step = (a, lo, hi) => smooth((a-lo)/(hi-lo));
  const arc = (a, lo, hi) => {
    const t=unit((a-lo)/(hi-lo));
    return 4*t*(1-t);
  };
  const tap = (a, lo, hi) => Math.sin(Math.PI*unit((a-lo)/(hi-lo)))**2;
  const ring = (a, k, w) => a > 0 ? Math.exp(-k*a)*Math.sin(a*w) : 0;

  // Keep the avatar in the real rig and direct its take-off and landing here.
  // Apply after smoothing the ordinary pose. Frames are in logical 1600×900.
  function pose(mode,a) {
    if(mode==='morph') {
      const crouch=step(a,0,.19)-step(a,.19,.34);
      const lift=arc(a,.19,.49), vanish=step(a,.31,.48);
      return {
        x:1030-26*lift-15*vanish, y:420+105*crouch-85*lift+92*vanish,
        h:2020-190*crouch+85*lift-910*vanish, alpha:1-vanish,
        headY:-19*crouch+13*lift, tilt:-6*crouch+12*lift,
        bodyY:-8*crouch+7*lift,bodyTilt:-6*crouch+7*lift,
        squint:crouch, smile:.5, focus:1, gx:-.68, gy:-.42,
        action:a>.22&&a<.48?'both':''
      };
    }
    if(mode==='return') {
      const up=step(a,.49,.75);
      const land=step(a,.75,.91);
      const bounce=ring(a-.91,12,30);
      const recoil=tap(a,.78,1.04);
      return {
        x:900+130*up+27*bounce, y:504-164*up+80*land+55*bounce,
        h:820+1320*up-120*land-165*bounce, alpha:step(a,.50,.65),
        headY:12*(up-land)-11*recoil,tilt:8*(up-land)-6*bounce,
        bodyTilt:7*(up-land)-7*bounce,bodyY:-8*recoil,
        smile:.81, squint:.97*recoil, blush:.72,focus:.64,
        gx:-.55*land,gy:.2,action:a<.87?'wave':''
      };
    }
    return mode==='cat' ? {alpha:0} : {};
  }

  function floor(ctx,x,y,width,weight) {
    if(weight<=.001)return;
    ctx.save();
    ctx.translate(x,y);
    ctx.scale(width,.13*width);
    const shadow=ctx.createRadialGradient(0,0,.08,0,0,1);
    shadow.addColorStop(0,'rgba(80,111,147,.23)');
    shadow.addColorStop(1,'rgba(80,111,147,0)');
    ctx.fillStyle=shadow;ctx.globalAlpha*=unit(weight);
    ctx.fillRect(-1,-1,2,2);
    ctx.restore();
  }

  // Two little dust strokes travel away from the contact point. They never
  // cover the face or the floating toolbar, and are not another button.
  function thump(ctx,x,y,age,spread=1) {
    const t=age/.29;
    if(t<0||t>=1)return;
    ctx.save();
    ctx.translate(x,y);ctx.scale(spread,spread);
    ctx.globalAlpha*=(1-t)**1.15;
    ctx.lineCap='round';
    for(const s of [-1,1]) {
      const l=65+110*Math.sqrt(t),z=22*arc(t,0,1);
      ctx.strokeStyle='#a2c7e8';ctx.lineWidth=5;
      ctx.beginPath();ctx.moveTo(s*(l-8),-z);ctx.quadraticCurveTo(s*l,-z-4,s*(l+15),-z-20);ctx.stroke();
      ctx.fillStyle='#fff';ctx.beginPath();ctx.arc(s*(l+15),-z+3,9,0,tau);ctx.fill();
    }
    ctx.restore();
  }

  function surprise(ctx,x,y,age) {
    const t=age/.31;
    if(t<0||t>=1)return;
    ctx.save();ctx.translate(x,y);
    ctx.globalAlpha*=1-t;
    ctx.lineWidth=8;ctx.lineCap='round';ctx.strokeStyle='#eda960';
    for(let i=-1;i<=1;i++) {
      const theta=-1.57+i*.67;
      const r=22+29*t;
      ctx.beginPath();ctx.moveTo(r*Math.cos(theta),r*Math.sin(theta));
      ctx.lineTo((r+23)*Math.cos(theta),(r+23)*Math.sin(theta));ctx.stroke();
    }
    ctx.restore();
  }

  // The parcel label starts behind the tip of Yui's ear. Its front becomes
  // the label on the same box when she changes form.
  function label(ctx,x,y,k,angle,age,stamp) {
    const f=unit(age/.49),spin=1-(1-f)**3;
    ctx.save();
    ctx.translate(x,y-24*(1-spin));
    ctx.rotate(angle+.10*(1-spin));
    ctx.transform(k,0,-.11*(1-spin),k*(.012+.988*spin+.043*Math.sin(Math.PI*f)),0,0);
    ctx.globalAlpha*=unit(f*4);
    ctx.save();
    ctx.shadowColor='rgba(60,69,95,.17)';ctx.shadowBlur=21*k;ctx.shadowOffsetY=9*k;
    ctx.fillStyle='#fffefa';ctx.beginPath();ctx.roundRect(-250,-64,500,128,10);ctx.fill();
    ctx.restore();
    ctx.strokeStyle='#e6e2dc';ctx.lineWidth=1.4;ctx.stroke();
    ctx.save();ctx.translate(-125,-62);ctx.rotate(-.046);
    ctx.fillStyle='rgba(151,211,242,.72)';ctx.fillRect(-47,-11,94,22);
    ctx.fillStyle='rgba(255,255,255,.68)';
    for(let i=-38;i<45;i+=14){ctx.beginPath();ctx.arc(i,0,2.5,0,tau);ctx.fill();}
    ctx.restore();
    ctx.fillStyle='#e9eff7';
    ctx.beginPath();ctx.moveTo(219,64);ctx.lineTo(219,42);ctx.lineTo(250,42);ctx.fill();
    // The answer always occupies the same patch under her left ear.
    // Measure the three labels independently so long words and two-line
    // addresses never push the answer into view before the hover reveal.
    ctx.textAlign='center';ctx.textBaseline='middle';
    const {home,prefix,answer}=art.label;
    function print(text,cx,cy,width,size,color,mark=false) {
      const font=px=>'600 '+px+'px system-ui, "Microsoft YaHei UI", "Yu Gothic UI", "Malgun Gothic", sans-serif';
      ctx.font=font(size);
      const first=ctx.measureText(text).width;
      if(first>width)ctx.font=font(Math.floor(size*width/first));
      if(mark){
        const w=Math.min(ctx.measureText(text).width,width)+5;
        ctx.fillStyle='#ffe6ec';ctx.fillRect(cx-w/2,cy+8,w,13);
      }
      ctx.fillStyle=color;ctx.fillText(text,cx,cy,width);
    }
    home.forEach((text,i)=>print(text,-147,35*(i-(home.length-1)/2),162,34,'#946145'));
    ctx.strokeStyle='#d9ad8d';ctx.lineWidth=2.5;
    ctx.beginPath();ctx.moveTo(-43,-23);ctx.lineTo(-57,23);ctx.stroke();
    print(prefix,27,0,122,38,'#304662');
    print(answer,146,0,104,39,'#b34764',true);
    if(stamp>0)paw(ctx,198,24,smooth(stamp)+.2*Math.sin(Math.PI*stamp));
    ctx.restore();
  }

  function parcel(ctx,front,bow,wobble) {
    const edge='#a87654';
    function path(fill,ps,line=edge,width=3) {
      ctx.beginPath();ctx.moveTo(...ps[0]);
      for(const p of ps.slice(1))ctx.lineTo(...p);
      ctx.closePath();ctx.fillStyle=fill;ctx.fill();
      if(width){ctx.strokeStyle=line;ctx.lineWidth=width;ctx.stroke();}
    }
    ctx.save();
    ctx.lineJoin='round';ctx.lineCap='round';
    if(!front) {
      path('#e5b37e',[[-174,0],[-149,-66],[149,-66],[174,0]]);
      path('#ac7555',[[-170,-1],[-147,-63],[147,-63],[170,-1]],edge,1);
      path('#c99165',[[-145,-60],[145,-60],[145,-3],[-145,-3]],edge,1.6);
      path('#f7d6aa',[[-147,-65],[-120,-106],[119,-106],[147,-65]]);
      for(const s of [-1,1]){
        ctx.save();ctx.scale(s,1);
        const flutter=wobble*15+s*bow*5;
        path('#f8d4a2',[[147,-65],[213,-84+flutter],[258,-19+flutter],[173,0]]);
        path('#f5c68f',[[173,-1],[258,-20+flutter],[257,-14+flutter],[174,5]]);
        ctx.restore();
      }
    }else{
      const shade=ctx.createLinearGradient(0,0,0,193);
      shade.addColorStop(0,'#ffe1ad');shade.addColorStop(1,'#eab276');
      ctx.fillStyle=shade;ctx.strokeStyle=edge;ctx.lineWidth=3;
      ctx.beginPath();ctx.roundRect(-174,0,348,192,8);ctx.fill();ctx.stroke();
      ctx.fillStyle='rgba(241,187,123,.45)';ctx.fillRect(-171,5,342,14);
      ctx.fillStyle='rgba(255,240,191,.76)';ctx.fillRect(-26,129,52,61);
      ctx.fillStyle='#fff0c7';ctx.fillRect(-166,3,332,4);
      ctx.strokeStyle='#c3865c';ctx.lineWidth=2;
      for(let i=0;i<5;i++) {
        ctx.beginPath();ctx.moveTo(111+i*8,162);ctx.lineTo(111+i*8,174);ctx.stroke();
      }
      ctx.save();ctx.translate(-137,161);ctx.scale(.69,.69);
      ctx.strokeStyle=edge;ctx.lineWidth=4;
      for(let i=0;i<2;i++) {
        const d=i*16;
        ctx.beginPath();ctx.moveTo(-6+d,0);ctx.lineTo(d,-9);ctx.lineTo(d+6,0);ctx.moveTo(d,-8);ctx.lineTo(d,19);ctx.stroke();
      }
      ctx.restore();
    }
    ctx.restore();
  }

  let assets;
  window.createWeekCat = async function createWeekCat() {
    assets ||= Promise.all([
      sequence('walk',0,31), sequence('stretch',18,39),
      sequence('startled',33,63), sequence('sulk',10,91), sequence('paw',26,94),
      sequence('sit',0,235,2), sequence('cloud',0,30)
    ]);
    const [walk,stretch,startled,sulk,push,sit,cloud]=await assets;
    const sample=document.createElement('canvas');
    sample.width=sample.height=1;
    const pixel=sample.getContext('2d',{willReadFrequently:true});
    let targets=[],aim=null,lip=540;
    function hit(x,y) {
      if(!Number.isFinite(x)||!Number.isFinite(y)) return false;
      for(const {frame,from,clip,rect} of targets){
        if(clip&&y>=lip)continue;
        const u=Math.floor(from.a*x+from.c*y+from.e);
        const v=Math.floor(from.b*x+from.d*y+from.f);
        if(u<rect[0]||u>=rect[2]||v<rect[1]||v>=rect[3])continue;
        pixel.clearRect(0,0,1,1);pixel.drawImage(frame,u,v,1,1,0,0,1,1);
        if(pixel.getImageData(0,0,1,1).data[3]>32)return true;
      }
      return false;
    }
    function point() {
      if (aim && hit(aim.x, aim.y)) return aim;
      for (let i=0; i<targets.length; ++i) {
        const area=targets[i].rect;
        const p=targets[i].from.inverse().transformPoint(new DOMPoint((area[0]+area[2])/2,(area[1]+area[3])/2));
        if(hit(p.x,p.y))return {x:p.x,y:p.y};
      }
      return {x:900,y:490};
    }

    function draw(ctx,t,{mode='note',age=t,alpha=1}={}) {
      targets=[];aim=null;
      if(alpha<=0||age<0)return;
      const a=age;
      const morph=mode==='morph', cat=mode==='cat', back=mode==='return', end=mode==='stamp';
      ctx.save();ctx.globalAlpha*=unit(alpha);
      if(!morph&&!cat&&!back&&!end) {
        label(ctx,822,221,1,-.032,a,0);
        ctx.restore();return;
      }
      const enter=morph?step(a,.12,.77):1;
      const leave=back?step(a,.45,.97):end?1:0;
      const bounce=cat ? ring(a-1.39,9,28)+.72*ring(a-2.01,10,28) : 0;
      const focus=cat?tap(a,1.28,1.57)+.76*tap(a,1.91,2.16):0;
      const squeeze=cat?tap(a,1.3,1.77):0;
      const x=900-420*leave+5*bounce;
      lip=540-87*leave+13*focus+11*bounce;
      const boxScale=(1-.08*leave)*(.82+.18*enter);
      function box(front) {
        ctx.save();
        ctx.globalAlpha*=enter;
        ctx.translate(x,lip+410*(1-enter));
        ctx.scale(boxScale*(1+.075*focus-.048*squeeze),boxScale*(1-.10*focus));
        if(!front)floor(ctx,0,190,244,1);
        parcel(ctx,front,bounce,cat?bounce+tap(a,.89,1.34):0);
        ctx.restore();
      }
      function image(frame,cx,cy,w,h,angle,focusY,clip=true,mask=[0,0,256,256]) {
        ctx.save();
        if(clip){ctx.beginPath();ctx.rect(0,0,1600,lip+1);ctx.clip()}
        ctx.translate(cx,cy);ctx.rotate(angle);ctx.scale(w/256,h/256);ctx.translate(-128,-128);
        if(cat){
          const matrix=ctx.getTransform();
          const from=matrix.inverse();
          targets.push({frame,from,clip,rect:mask});
          if(focusY!==null) {
            const p=matrix.transformPoint(new DOMPoint(128,focusY));
            aim={x:p.x,y:Math.min(clip?lip-16:759,p.y)};
          }
        }
        const [u,v,r,b]=mask;
        ctx.drawImage(frame,u,v,r-u,b-v,u,v,r-u,b-v);
        ctx.restore();
      }
      box(false);
      // First hide the front paws behind the lip. The tail that stays out
      // is the raised tail from dev_neko's real stretch animation.
      if((cat && a>1.80) || (back && a<.48)) {
        const until=back?1-step(a,.06,.40):step(a,1.80,2.04);
        const sway=cat? .29*Math.sin(6.8*a)+.14*Math.sin(11.2*a):.16;
        const angle=.35+sway;
        const elbowX=970,elbowY=lip+3+185*(1-until);
        const h=446;
        const offX=42*h/256, offY=115*h/256;
        ctx.save();ctx.beginPath();ctx.rect(0,0,1600,lip);ctx.clip();
        image(stretch(2.01),elbowX-offX*Math.cos(angle)-offY*.113*Math.sin(angle),
          elbowY-offX*Math.sin(angle)+offY*.113*Math.cos(angle),h,h,angle,null,true,[162,29,228,117]);
        ctx.restore();
      }
      if(morph) {
        const fly=unit((a-.40)/.48), bob=ring(a-.88,14,31),p=step(a,.35,.50);
        const squash=tap(a,.84,1.00);
        const px=1010+252*fly;
        const rise=219*(1-fly*fly)+83*arc(a,.4,.88);
        const w=356*(1+.24*squash-.09*bob),h=356*(1-.23*squash+.1*bob);
        ctx.save();ctx.globalAlpha*=p;
        floor(ctx,px,734,171,unit(1-rise/310));
        image(walk(.1+a*.52),px,729-rise-.377*h,w,h,-.33*(1-fly)+.08*bob,null,false);
        thump(ctx,px,726,a-.88,1);
        ctx.restore();
      }

      if(cat&&a<1.24) {
        const sniff=tap(a,.33,.55)+.86*tap(a,.57,.76);
        const crouch=tap(a,.69,.97);
        const approach=step(a,0,.66),jump=unit((a-.88)/.49);
        const height=274*arc(a,.88,1.37)+93*jump;
        const px=1262-28*approach-12*sniff-326*jump;
        const w=356*(1+.08*crouch-.06*jump);
        const h=356*(1-.16*crouch+.065*sniff);
        const frame=a<.31?walk(.65+a):stretch(.99+1.63*step(a,.31,.95));
        floor(ctx,px,734,171,1-unit(height/238));
        image(frame,px,729-height-.377*h,w,h,-.062*sniff-.22*Math.sin(Math.PI*jump),133,false);
      }
      if(cat&&a>=1.24) {
        const land=unit((a-1.24)/.15);
        const shocked=a<2.06;
        const arcY=arc(a,1.45,2.01);
        const peek=step(a,2.53,3.05);
        const surpriseHop=arc(a,3.0,3.42);
        const dip=step(a,1.84,2.23);
        const peekBack=tap(a,3.22,3.51);
        const ear=tap(a,3.51,3.70)-tap(a,3.70,3.84);
        const sprite=shocked ? startled(1.42+(a-1.24)*1.22)
          : a<3.46 ? sulk(.58+(a-2.06)*2.57) : sit(a-2.88);
        const cx=900+82*(1-land)+29*arcY+13*dip*(1-peek)-6*ear;
        const cy=551-202*(1-land)-161*arcY+75*dip-112*peek-19*surpriseHop+21*peekBack+7*bounce;
        const w=366*(1+.15*focus-.055*arcY),h=366*(1-.18*focus+.09*arcY);
        const angle=-.11*(1-land)+.15*arcY-.09*dip*(1-peek)+.055*ear+.06*Math.sin(3.3*a)*peek;
        image(sprite,cx,cy,w,h,angle,104);
        surprise(ctx,cx-14,cy-132,a-1.44);
      }
      if(back) {
        const hold=tap(a,0,.22),pop=step(a,.10,.41);
        const size=366+66*pop;
        const k=1-step(a,.51,.63);
        ctx.save();ctx.globalAlpha*=k;
        image(push(1.25+2.58*step(a,0,.45)),900,514+34*hold-107*pop,
          size+33*hold,size-27*hold,.055*(1-pop),null);
        ctx.restore();
      }
      box(true);
      const p=back?unit((a-.51)/.16):end?1:0;
      label(ctx,mix(822,x,enter),mix(221,lip+91*boxScale,enter),
        mix(1,.623*boxScale,enter),-.032+.035*enter+.025*bounce,1,p);
      if(cat) {
        thump(ctx,900,lip,a-1.40,1.13);
        thump(ctx,900,lip,a-2.01,.88);
      }
      if(morph||back) {
        const u=morph?(a-.20)/.76:(a-.45)/.66;
        if(u>=0&&u<1) {
          const size=morph?656:689, cx=morph?1014:900;
          ctx.drawImage(cloud(u*.85),cx-size/2,(morph?435:467)-size/2,size,size);
        }
      }
      ctx.restore();
    }
    return {draw,hit,point,pose};
  };
}
