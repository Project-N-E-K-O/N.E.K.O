'use strict';

// Day 15, a rehearsal prop. Only the director's light value can energise
// the lamp. The rain and the glass glints use the supplied story clock.
(() => {
  const {PI,sin,cos,hypot}=Math;
  const clamp=n=>Math.min(1,Math.max(0,+n||0));
  const paths=new Map();
  const composites=new WeakMap();
  function form(d) {
    if (!paths.has(d)) paths.set(d,new Path2D(d));
    return paths.get(d);
  }
  function draw(ctx,{t=0,light=0,rain=0,alpha=1,x=400,y=460,scale=1}={}) {
    const c=ctx, power=clamp(light), wet=clamp(rain), fade=clamp(alpha);
    if (!(scale>0 && fade>0)) return;
    const edge='#253d54', brassEdge='#674f42';
    const transform=c.getTransform(), density=hypot(transform.a,transform.b)*scale;
    // A translucent transition needs a flattened prop: otherwise the
    // ticket overlaps and individual strips turn opaque at different rates.
    const blend=fade*c.globalAlpha;
    if (blend<=0) return;
    if (blend<1) {
      const k=Math.min(3,Math.max(1,Math.ceil(density)));
      let buffer=composites.get(c);
      if (!buffer || buffer.width!==k*620) {
        buffer=typeof OffscreenCanvas==='function' ? new OffscreenCanvas(620*k,500*k) :
          Object.assign(document.createElement('canvas'),{width:620*k,height:500*k});
        composites.set(c,buffer);
      }
      const b=buffer.getContext('2d');
      b.clearRect(0,0,buffer.width,buffer.height);
      draw(b,{t,light,rain,x:310*k,y:250*k,scale:k});
      c.save(); c.globalAlpha=blend;
      c.drawImage(buffer,x-310*scale,y-250*scale,620*scale,500*scale);
      c.restore();
      return;
    }
    c.save();
    c.translate(x,y);c.scale(scale,scale);
    c.lineCap='round';c.lineJoin='round';
    c.globalAlpha*=fade;
    function tint(g,colors) {
      colors.forEach((col,i)=>Array.isArray(col)?g.addColorStop(col[0],col[1]):g.addColorStop(i/(colors.length-1),col));
      return g;
    }
    const L=(x1,y1,x2,y2,...cols)=>tint(c.createLinearGradient(x1,y1,x2,y2),cols);
    const R=(x,y,r,...cols)=>tint(c.createRadialGradient(x,y,0,x,y,r),cols);
    function paint(p,f,s,w=1.3,rule='nonzero') {
      if (f) {c.fillStyle=f;c.fill(p,rule);}
      if (s) {c.lineWidth=w;c.strokeStyle=s;c.stroke(p);}
      return p;
    }
    const shape=(d,f,s,w)=>paint(form(d),f,s,w);
    const stroke=(d,s,w)=>shape(d,null,s,w);
    function disc(x,y,r,f,s,w) {
      const p=new Path2D();p.arc(x,y,r,0,PI*2);
      return paint(p,f,s,w);
    }
    function plate(x,y,w,h,r,fill,outline,l) {
      const p=new Path2D();p.roundRect(x,y,w,h,r);
      return paint(p,fill,outline,l);
    }
    function at(x,y,rotation,s,fn) {
      c.save(); c.translate(x,y); c.rotate(rotation); c.scale(s,s);fn(); c.restore();
    }
    function opacity(value,fn) {
      if (value<=0) return;
      c.save(); c.globalAlpha*=clamp(value);fn(); c.restore();
    }
    function shadow(offsetX,offsetY,blur,color,fn) {
      c.save(); c.shadowOffsetX=offsetX*density;c.shadowOffsetY=offsetY*density;
      c.shadowBlur=blur*density;c.shadowColor=color;fn();c.restore();
    }
    function pool(x,y,w,h,...colors) {
      c.save(); c.translate(x,y);c.scale(1,h/w);
      disc(0,0,w,R(0,0,w,...colors)); c.restore();
    }
    function both(fn) {
      for (const s of [-1,1]) { c.save();c.scale(s,1);fn(s);c.restore(); }
    }
    function screw(x,y,r=4,gold=false) {
      const color=gold?brassEdge:edge;
      disc(x,y+.8,r+.85,color);
      disc(x,y,r,L(x-r,y-r,x+r,y+r,...(gold?
        ['#fff3c5','#d7a26c','#82553d']:['#e7f4f6','#97b5c5','#4d637e'])));
      at(x,y,-.63,r,()=>stroke('M-.51 0H.51',color,.25));
    }
    function drops(x,y,r) {
      at(x,y,.24,r,()=>{
        shape('M0 -1.2 C.4 -.85 1 -.4 1 .15 C1 1.49 -1 1.5 -1 .15 C-1 -.48 -.3 -.95 0 -1.2Z',
          L(-.1,-.4,0,1,'#2c597544','#a9daef49','#dcfaffba'),'#33506678',.14);
        stroke('M-.6 -.11 Q-.54 -.5 -.16 -.64','#fcffffd0',.22);
      });
    }
    function drizzle(front) {
      if (!wet) return;
      const n=front?13:66;
      for(let i=0;i<n;i++) {
        const k=i+1+(front?100:0);
        const speed=front?347+(k*239)%184:205+(k*233)%229;
        const v=(((k*157+t*speed)%500)+500)%500-250;
        const u=((k*191+29)%690)-345-v*.3;
        const len=front?13+k*7%23:7+k*11%20;
        const mask=clamp((284-Math.abs(u))/57)*clamp((221-Math.max(-v,v+len))/37);
        if (!mask) continue;
        const w=.54+.35*((k*13)%7)/6;
        const p=new Path2D();p.moveTo(u,v);p.lineTo(u-len*.3,v+len);
        opacity(wet*mask*(front?.33:.51),()=>{
          paint(p,null,'#6392ad',w*2.25);
          paint(p,null,'#f1ffff',w*1.05);
        });
      }
    }
    function top() {
      // One bent carrying bail. The ears appear in its silhouette.
      const wire='M-116 -67 C-142 -108 -130 -142 -101 -156 Q-99 -186 -88 -200 Q-84 -206 -77 -201 Q-59 -193 -41 -176 C-13 -181 13 -181 41 -176 Q61 -194 78 -201 Q86 -205 89 -198 Q100 -177 101 -156 C131 -142 141 -108 116 -67';
      stroke(wire,edge,16.6);
      stroke(wire,L(-124,-130,117,-190,'#546d84','#99b6bf','#738aa0','#bdd3dc','#567289'),12);
      stroke(wire,L(-77,-185,0,-115,'#e1ebef','#d3edff73'),3.1);
      both(()=>{
        at(99,-151,.22,1,()=>{
          plate(-10,-9,20,21,5,L(-10,0,10,0,'#825d4a','#f8d092','#b27e52'),brassEdge,1.5);
          stroke('M-8 -5H8M-8 4H8','#fff2be99',1.5);
        });
      });
      // A worn loop of leather where it is held.
      plate(-37,-188,74,20,8,L(0,-188,0,-169,'#f1bf84','#bf8061','#784d45'),brassEdge,1.85);
      for(let i=-29;i<31;i+=8) at(i,-180,.13,1,()=>stroke('M0 -6V5','#814c4287',1.2));
      stroke('M-27 -184Q-11 -187 20 -185','#fff0cc9e',2);
      // Vent under the handle.
      plate(-53,-154,106,25,7,L(-50,0,52,0,'#456079','#829eae','#395570'),edge,2);
      for(let x=-39;x<=39;x+=13) {
        plate(x-3,-148,6,14,3,'#243950');
        plate(x-2,-147,2,11,1,'#13273b');
      }
      plate(-57,-159,114,11,5,L(-57,0,57,0,'#4e7084','#b9d0d4','#668298'),edge,1.9);
    }
    function casework() {
      const panel='M-115 -66 Q-119 -99 -89 -114 L-69 -124 Q-60 -129 -57 -135 L57 -135 Q64 -126 70 -124 L89 -114 Q117 -100 115 -66 L114 82 Q118 98 97 113 H-97 Q-117 103 -114 82Z';
      both(()=>{
        plate(98,-95,34,63,11,L(95,-86,130,-42,'#849daa','#49627c','#283c57'),edge,2.2);
        plate(116,-83,22,30,5,L(116,-83,116,-50,'#f3cf8e','#8e6552'),brassEdge,2);
        screw(129,-67,5,true);
        plate(106,19,24,36,5,'#304b61',edge,2);
      });
      shadeBody();
      function shadeBody() {
        shape(panel,L(-118,0,116,0,'#354f69','#809bae','#63879c','#557289','#4c6982','#304964'),edge,3.8);
        c.save();c.clip(form(panel));
        shape('M-126 -22 L-70 -72 L-6 -51 L-95 114 L-121 118Z','#2549653a');
        shape('M-98 -104H92Q118 -94 101 -66Q37 -92 -9 -89Q-78 -89 -107 -53Z','#30476079');
        shape('M-102 102 Q49 102 116 34 L123 130 H-102Z','#1d365553');
        stroke('M-107 78L-107 -62Q-107 -92 -78 -104','#dae9f46b',4);
        stroke('M108 -43V88','#122d487c',4);
        c.restore();
      }
      // Rounded brow protects the glass. Brassy edges show through the blue.
      shape('M-117 -90 Q-103 -116 -71 -123 Q-56 -128 -56 -136 H56 Q57 -129 71 -123 Q103 -115 117 -90 Q116 -81 104 -80 Q57 -89 0 -89 Q-57 -89 -104 -80 Q-116 -81 -117 -90Z',
        L(-95,-134,97,-77,'#b6cdd5','#7192aa','#577b92','#405e7a'),edge,2.6);
      stroke('M-103 -93Q-64 -116 -5 -116 Q44 -117 97 -97','#e1f3f492',3.3);
      stroke('M-106 -85Q-20 -102 105 -85','#c59465',3.5);
      stroke('M-95 -87L-83 -89 M69 -91L83 -89 M-98 -81L-93 -82','#ffdc9b',1.7);
      // Pedestal and ribbed bottom rim.
      plate(-111,86,222,42,12,L(-100,0,102,0,'#426078','#6f8a9d','#3d5775'),edge,3);
      plate(-124,108,248,23,8,L(0,108,0,131,'#8ca8b6','#39536f','#34465c'),edge,2.5);
      plate(-118,110,236,5,2.4,'#789aab');
      stroke('M-104 117H104','#233c52',1.6);
      both(()=>{
        plate(90,-20,33,62,7,L(94,-12,125,-11,'#526477','#daac72','#fce3a7','#996348'),brassEdge,1.7);
        plate(99,-10,27,44,5,L(99,0,122,0,'#786352','#af8055','#e5b076'),brassEdge,1.8);
        screw(116,-13,3.25,true);screw(116,36,3.25,true);
        screw(102,73,4.7);screw(102,-64,4.7);
        stroke('M87 82L98 85Q103 86 104 80','#bfd3db8c',1.9);
        stroke('M99 58L104 53M99 61L103 57','#fad39188',1.15);
      });
    }
    function lens() {
      const bezel=L(-43,-83,60,86,'#e2ecd9','#a9bbbe','#617b8f','#3e5771','#1b344c');
      const rim=L(-57,-82,56,79,'#ffdf9b','#97684f','#facb87','#a57350','#755042');
      shadow(1,6,6,'#132d456e',()=>disc(0,4,106,'#233d56',edge,2));
      disc(0,0,107,bezel,edge,2.5);
      disc(0,0,102,L(36,-95,-37,95,'#55748f','#304961','#223c58','#698397'),edge,1.5);
      disc(0,0,94,rim,'#25374a',1.8);
      disc(0,0,89,'#1f2c41',brassEdge,2.2);
      for(let j=0;j<8;j++) {
        const a=PI*(.125+j/4);
        screw(98.3*cos(a),98.3*sin(a),3.6);
      }
      const lensFace=disc(0,0,84,R(-6,-15,104,'#516476','#2d4559','#202f48','#547b98'));
      c.save(); c.clip(lensFace);
      // Cocoon of smoked glass. Reflector rings remain visible when unlit.
      disc(0,3,78,L(-12,-73,31,68,'#132640','#1d344b','#2b4359','#6c8791'),'#6997aa',2.7);
      disc(0,0,72,R(5,27,89,'#55474a','#403f49','#35414f','#233447'));
      const amber=Math.sqrt(power);
      opacity(amber,()=>{
        disc(0,0,87,R(-1,14,86,'#fff7b0','#ffc474','#ea813f','#c35633','#643339'));
      });
      for(const r of [75,66,56,44]) {
        disc(0,2,r,null,'#152a423e',3.8);
        disc(0,0,r,null,'#e8eee62b',1.65);
      }
      // Small glass chimney and wick. In the off state it stays a dark,
      // unlit copper lamp; only the requested light value brings up a flame.
      shape('M-27 48 L-25 31 Q-37 14 -26 -11 L-20 -39 H20 L26 -11 Q37 14 25 31 L27 48Z',
        L(-28,-7,29,0,'#fffde422','#a0724d17','#ffd28c14','#a767410a','#ffefbc26'),'#f1cc9952',1.6);
      stroke('M-19 -37Q0 -34 19 -37M-19 -31L-22 -11M27 0Q32 17 23 27','#fff5d958',2.2);
      plate(-27,38,54,15,4,L(-19,0,21,0,'#583d39','#ba9067','#74564b'),'#493637',1.4);
      plate(-16,31,32,8,3,L(-18,0,16,0,'#4e3b40','#ad774d','#85533b'),'#322a2c',1.4);
      plate(-6,22,12,13,3,'#352e35','#2f2931',1);
      opacity(amber,()=>pool(0,5,64,73,'#fff3ab','#ffae4cad','#ff72312e','#ff691500'));
      opacity(Math.min(1,power*4.3),()=>{
        at(0,26,0,.6+.4*amber,()=>{
          shape('M-1 4C-33 -12 -2 -44 -4 -58 C14 -47 14 -27 14 -22 Q21 -28 20 -32 C31 -11 12 7 -1 4Z',
            L(0,-51,0,6,'#ff9043','#ffc668','#ffdf7a','#ff9b39'));
          shape('M1 3Q-14 -4 -5 -18 Q1 -26 2 -39 Q20 -7 1 3Z','#fff7b9');
          shape('M1 1Q-6 -5 1 -20 Q10 -4 1 1Z','#fffef1');
        });
        stroke('M-20 36L-6 36M8 36L18 36','#fff5bdb7',2);
      });
      opacity(power,()=>pool(1,4,55,61,'#fffdd8aa','#fff5ac98','#ffdc8500'));
      // A long window reflection and a fine, curved edge highlight. The
      // shine is pale blue even when the rest of the glass is completely dark.
      const shift=sin(t*1.1)*.55;
      at(shift,0,0,1,()=>{
        shape('M-80 -8 Q-73 -65 -17 -75 Q9 -77 24 -64 C-29 -71 -57 -32 -64 4 L-77 2Z',
          L(-36,-70,-63,-6,'#e2fbff88','#f0ffff29','#eaffff06'));
        shape('M-61 -53Q-45 -72 -19 -71L-23 -64 Q-44 -62 -55 -47Z','#effffc78');
        shape('M-60 -44 L-49 -39 Q-58 -22 -56 -8L-70 -10 Q-70 -28 -60 -44Z','#dbf8ff53');
        shape('M39 -66Q74 -44 75 -8L63 -22 Q59 -45 39 -66Z','#f7fbff3c');
        stroke('M-64 34 Q-39 75 5 74 M22 69 Q45 63 57 46','#e3f6ff65',2.45);
        stroke('M-43 -54 Q-34 -60 -29 -59M-71 -7L-71 3','#ffffff9c',2.7);
      });
      opacity(wet,()=>{
        for (const [x,y,r] of [[-55,21,2.7],[-50,29,1.5],[-39,-57,1.75],[44,-34,2.1],[55,15,3],[61,12,1.25]])drops(x,y,r);
      });
      c.restore();
      disc(0,0,85,null,'#233244',2.2);
      stroke('M-84 -3Q-78 -65 -25 -80 M34 78Q73 61 82 18','#d3e8eb5d',2);
      opacity(amber,()=>stroke('M-68 62Q-8 121 65 65','#ffcf8d92',3));
    }
    function paw(x,y,scale,color) {
      at(x,y,-.19,scale,()=>{
        shape('M0 -6 C8 -6 9 -1 15 5 C21 13 12 17 5 14 Q0 12 -5 14 C-13 17 -20 12 -15 5 Q-7 -6 0 -6Z',color);
        for(const [u,v,r] of [[-17,-5,4.7],[-7,-15,5.6],[6,-16,5.5],[17,-6,4.6]]) {
          at(u,v,.13*u/2,1,()=>{c.scale(.84,1);disc(0,0,r,color);});
        }
      });
    }
    function ticket(warm) {
      const color=warm?'#b06a47':'#366881';
      const mid=warm?'#f5b36f':'#7fbbbe';
      const panel=warm?'#ffd49a':'#a4d3d0';
      // Uneven folded stock, punched on the end and scored at the stub.
      // Keep perforations entirely inside the edge. Stroke the outer stock
      // once, then carve out a small round punch and the perforated section.
      const paper=form('M-111 -43L-66 -44L-32 -42L-7 -46L21 -44L58 -45L111 -42L110 -11Q96 -4 110 4L111 38L64 42L10 41L-8 44L-47 40L-87 43L-112 39L-110 7Q-97 0 -110 -8Z');
      const cut=new Path2D(paper);
      cut.moveTo(-82,-21); cut.arc(-89,-21,7,0,PI*2);
      for(let y=-33;y<=33;y+=8.25){cut.moveTo(54,y);cut.arc(52.5,y,1.5,0,PI*2);}
      shadow(2,5,5,'#2137503d',()=>paint(cut,
        L(-106,33,86,-30,warm?'#f4c99e':'#d2e6e0','#fff7e3','#fffcf4',warm?'#feeaca':'#e6f4ea'),null,1,'evenodd'));
      c.save(); c.clip(cut,'evenodd');
      plate(-112,-45,223,13,0,panel);plate(-112,30,223,13,0,mid);
      plate(56,-43,57,85,0,panel);
      stroke('M-107 -32H50M-106 30H50M56 -42V42',color,1.2);
      // Two different cancellation marks. No letters, numbers, or symbol fonts.
      at(-20,-2,warm?.075:-.04,1,()=>{
        disc(0,0,25,null,color,1.8);
        disc(0,0,21.7,null,color,.75);
        if (warm) {
          paw(0,0,.93,color);
        } else {
          for(let i=0;i<12;i++)disc(17.5*sin(i*PI/6),-17.5*cos(i*PI/6),i%3?1.03:1.6,color);
          stroke('M0 -1L-10 -8M0 0L11 -7',color,2.6);
          disc(0,0,2.7,color);
        }
      });
      stroke('M-96 14Q-86 8 -76 14T-56 14 M-97 21Q-87 15 -77 21T-57 21 M11 -17Q20 -22 29 -17T46 -17 M11 -10Q20 -15 29 -10T46 -10',color,1.45);
      if (warm) {
        for(let j=-1;j<=1;j++)at(81,j*8,.12,1,()=>stroke('M-17 0Q-11 -6 -4 0T11 0L17 -2',color,1.75));
      } else stroke('M66 -15Q73 -21 80 -15T95 -15M67 -7Q74 -13 81 -7T96 -7',color,1.65);
      // A bent ticket catches light on adjacent facets. The diagonal creases
      // continue across the ink, clipping cleanly at the punch and stub holes.
      shape('M-96 42L-51 -23L-32 -45L-53 -5L-72 25Z',
        L(-89,3,-58,25,'#f3e2cc00','#96634736','#fffef48a'));
      shape('M-51 -23L-96 42L-87 43L-41 -43Z','#fffef572');
      shape('M-36 -46L-7 -15L-8 44L-19 3Z','#7b594c18');
      shape('M-12 -25L-8 -44L-9 -12L-2 42L-9 44Z','#fffdf371');
      shape('M-8 44L1 14L43 -43L20 -4L26 41Z',L(-5,-26,35,-4,'#fffdf51f','#83583a25','#fffcef69'));
      stroke('M-106 20L-76 13L-51 -21M-10 41L-7 6L-13 -8M3 13L35 -29L46 -21','#a37c643a',1.2);
      stroke('M-103 21L-76 15L-53 -16M-11 40L-8 6M4 14L36 -27','#fffefa91',1.4);
      shape('M90 -43L112 -32L108 -5L96 -14Z','#9f6e4c21');
      shape('M111 21Q97 32 87 41 L111 39Z','#9261464a');
      shape('M111 19L111 39L88 42Q92 25 111 19Z',L(96,22,105,34,'#fffef4','#edd1a2'),'#a27857',.95);
      c.restore();
      paint(paper,null,color,1.55);
      disc(-89,-21,7.5,null,color,1.05);
      if(wet)opacity(wet*.67,()=>{drops(-68,-12,2.8);drops(-61,-9,1.6);drops(28,8,2.1);});
    }
    // The rain is local to the lamp. Do not lay a vignette over Yui or
    // turn a dark stage into daylight when the lantern is off.
    pool(3,135,260,45,'#14293959','#25498b22','#132b5100');
    opacity(wet,()=>pool(0,-13,285,220,'#a2d7f236','#8ec1da28','#5488b200'));
    drizzle(false);
    opacity(power,()=>pool(12,-12,244,224,'#fff6c68a','#ffbd6277','#fca35e25','#f5964500'));
    at(12,-9,0,1,()=>{
      top();casework();lens();
      if (wet) opacity(wet*.89,()=>{
        drops(-82,-204,2.8);drops(-74,-200,1.8);drops(50,-153,2.5);
        drops(72,-112,3.1);drops(80,-107,1.85);drops(-99,-92,1.7);
        drops(-115,17,2.3);drops(-104,60,2.7);drops(72,98,1.7);
      });
    });
    opacity(Math.sqrt(power),()=>pool(8,122,174,41,'#ffa44d59','#ffc16720','#f59d3d00'));
    at(-109,123,-.19,1.02,()=>ticket(false));
    at(78,154,.115,1.085,()=>ticket(true));
    opacity(power*.63,()=>pool(8,92,140,49,'#ffc45ba2','#ffdf8811','#ffda8b00'));
    drizzle(true);
    c.restore();
  }
  window.CatStation={draw};
})();
