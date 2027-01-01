(() => {
  'use strict';

  // Both props use a 200-unit silhouette, centred at the supplied stage point.
  // A single scene clock drives every reflection and ripple, even when seeking.
  const tau = Math.PI * 2;
  const paths = new Map();
  const phase = (n,period=1) => n - Math.floor(n/period)*period;
  function shape(d) {
    if (typeof d !== 'string') return d;
    if (!paths.has(d)) paths.set(d, new Path2D(d));
    return paths.get(d);
  }
  function paint(c, d, fill, stroke, weight) {
    const p = shape(d);
    if (fill) { c.fillStyle = fill; c.fill(p); }
    if (stroke) { c.lineWidth = weight; c.strokeStyle = stroke; c.stroke(p); }
  }
  function oval(x, y, w, h, angle = 0) {
    const p = new Path2D();
    p.ellipse(x,y,w,h,angle,0,tau);
    return p;
  }
  function wash(c, x1, y1, x2, y2, ...colors) {
    const g = c.createLinearGradient(x1,y1,x2,y2);
    colors.forEach((color,i)=>g.addColorStop(i/(colors.length-1),color));
    return g;
  }
  function draw(c,x,y,size,t,angle,render) {
    if (![x,y,size,t,angle].every(Number.isFinite) || !(size>0) || c.globalAlpha===0) return;
    c.save();
    try {
      c.translate(x,y);
      c.rotate(angle);
      c.scale(size/200,size/200);
      c.lineCap = c.lineJoin = 'round';
      c.setLineDash([]);
      c.shadowColor = 'transparent';
      render(c,t,angle);
    } finally { c.restore(); }
  }
  function sticker(c, outline) {
    const m = c.getTransform(), s = Math.hypot(m.a,m.b);
    c.save();
    c.shadowColor = '#26395e47';
    c.shadowOffsetX = 0;
    c.shadowOffsetY = 5*s;
    c.shadowBlur = 10*s;
    paint(c,outline,'white','white',10);
    c.restore();
  }
  const glint = 'M0 -19 Q2 -3 14 0 Q2 3 0 19 Q-2 3 -14 0 Q-2 -3 0 -19Z';
  function sparkle(c,x,y,k,angle,ink,edge) {
    if (k<.06) return;
    c.save();
    c.translate(x,y);
    c.rotate(angle);
    c.scale(k,k);
    paint(c,glint,ink,edge,3);
    c.restore();
  }

  const gem = 'M-94 -34 L-57 -73 Q-54 -76 -49 -76 L48 -76 Q54 -76 58 -72 L94 -34 Q99 -28 94 -22 L6 74 Q0 81 -6 74 L-94 -22 Q-99 -28 -94 -34Z';
  // Crown, girdle and pavilion. Let the warm desk reflect in the lower cuts.
  const facets = [
    ['M-100 -29 L-55 -78 L-45 -26Z','#81c7ff'],
    ['M-55 -78 L-10 -80 L-45 -26Z','#c6faff'],
    ['M-45 -26 L-8 -80 L14 -25Z','#6ee6f4'],
    ['M-8 -80 L59 -79 L14 -25Z','#acfff7'],
    ['M14 -25 L58 -79 L50 -28Z','#76c1ff'],
    ['M50 -28 L58 -79 L99 -29Z','#bcdeff'],
    ['M-100 -29 L-45 -26 L-54 23Z','#4288e2'],
    ['M-100 -29 L-67 -14 L-54 23Z','#9282f9'],
    ['M-45 -26 L-54 23 L3 82Z','#6469e6'],
    ['M-54 23 L-29 34 L3 82Z','#b59af9'],
    ['M-45 -26 L14 -25 L-21 31Z','#63d8ff'],
    ['M-21 31 L14 -25 L0 82Z','#4d9ef3'],
    ['M14 -25 L50 -28 L0 82Z','#5082ed'],
    ['M50 -28 L99 -29 L53 22Z','#337ad6'],
    ['M50 -28 L53 22 L0 82Z','#7768df'],
    ['M50 -28 L34 16 L54 22Z','#baaeff'],
    ['M34 16 L54 22 L0 82Z','#aa79eb'],
    ['M54 22 L29 40 L0 82Z','#ffc2f0'],
    ['M-21 31 L3 42 L0 82Z','#cfb4ff'],
    ['M-45 -26 L-36 -4 L-13 -25Z','#b4feff'],
    ['M14 -25 L26 -6 L50 -28Z','#87dbff'],
    ['M-100 -32 L-63 -40 L-45 -26Z','#e5fbff'],
  ];
  function jewel(c,t) {
    const wave = Math.sin(t*2.3), pulse = .5+.5*wave;
    sticker(c,gem);
    c.save();
    c.clip(shape(gem));
    paint(c,gem,wash(c,0,-74,8,81,'#b9fff7','#68dffe','#408df0','#8664ee','#ffa9eb'));

    for (const [d,ink] of facets) paint(c,d,ink);
    paint(c,'M-44 -25 L14 -24 L50 -27 L0 78Z',
      wash(c,0,-25,0,77,'#a4fbff17','#235cca32','#ffc8fe9f'));
    c.save();
    c.globalAlpha *= .14 + .3*pulse;
    paint(c,'M14 -25 L50 -28 L0 82Z M-8 -80 L-45 -26 L-55 -78Z','#bffffd');
    c.restore();
    const beam = phase(t*.39 + .36)*540 - 255;
    const light = wash(c,beam-47,0,beam+47,38,'#ffffff00','#ffffffe0','#ffffff00');
    paint(c,gem,light);
    paint(c,'M-95 -29 Q-11 -22 96 -29 M-54 -75 L-44 -26 L0 77 L50 -28 L57 -76 M-44 -26 L-8 -77 L14 -25 L50 -74 M-96 -30 L-43 -26 L-53 21 M50 -28 L53 21',null,'#ecffffac',2);
    paint(c,'M-80 -34 L-52 -65 Q-49 -68 -45 -68 L-22 -68 M-33 -26 L-6 -25 M26 -26 L36 -27',null,'#fff',5.4);
    paint(c,'M62 -56 L81 -35 M35 35 L15 57 M-38 27 L-29 37',null,'#fff4fcac',3.2);
    c.restore();
    paint(c,gem,null,wash(c,10,-76,0,74,'#367faa','#565897','#876099'),4.2);
    sparkle(c,-58,-47,1.09+.2*wave,.12*wave,'white','#ffffff60');
    sparkle(c,47,2,.51+.29*Math.sin(3*t+.8),-.2,'#fff','#d7fffe99');
    sparkle(c,93,-70,.76+.35*Math.sin(t*3.4+.8),.16,'#ffca53','#fff9ed');
    sparkle(c,113,-45,.39+.19*Math.cos(t*3.4),.2,'#ffab89','#fff9ed');
    sparkle(c,-84,31,.65+.26*Math.cos(t*2.4),-.09,'#ffe180','white');
  }

  const cup = 'M-95 -58 A76 21 0 0 1 57 -58 L52 42 C49 72 23 81 -18 81 C-62 81 -88 72 -91 42Z';
  const handle = 'M50 -35 C111 -52 117 28 49 39 L49 19 C87 14 88 -25 50 -16 Z';
  const silhouette = 'M-95 -58 A76 21 0 0 1 57 -58 L56 -36 C111 -52 117 28 52 38 L52 42 C49 72 23 81 -18 81 C-62 81 -88 72 -91 42 Z M53 18 C87 14 88 -25 55 -17Z';
  const edge = '#496483';
  const inner = oval(-19,-58,68,15.7);

  function water(c,t,angle) {
    paint(c,oval(-19,-58,76,21),'#fffcff',edge,4);
    c.save();
    c.clip(inner);
    paint(c,inner,wash(c,0,-72,0,-54,'#657fab','#b8d2f5','#d9e5ff'));
    // The liquid tends to stay level as the mug tips. Clip the meniscus
    // and its highlights at the porcelain rim, including on a small tilt.
    c.translate(-19,-52+Math.sin(t*3.1)*1.2);
    c.rotate(-.22*Math.tanh(4*angle)+.027*Math.sin(t*4));
    paint(c,oval(0,1,73,14),wash(c,-67,0,67,0,'#70cafa','#a1f6fb','#59bcf5'));
    paint(c,'M-61 -6 Q-20 -18 44 -10 M-63 -2 Q-54 6 -30 7',null,'#e1ffff',2.3);
    for(let i=0;i<2;i++){
      const u=phase(t*.74+i*.5);
      const loop=oval(9+5*Math.sin(t*2.1),-2,7+38*u,1.6+6*u);
      c.save();
      c.globalAlpha *= Math.sin(Math.PI*u)**.5;
      paint(c,loop,null,'#fbffff',2.1);
      c.restore();
    }
    paint(c,oval(-33+3*Math.sin(2*t),-5,6,1.9,-.18),'white');
    paint(c,oval(41,-3,3,1.6),'white');
    c.restore();
    paint(c,inner,null,'#739ac7',2);
    paint(c,'M-85 -52 Q-68 -41 -18 -41 M17 -43 Q32 -44 39 -48',null,'white',3);
  }

  function mug(c,t,angle) {
    sticker(c,silhouette);
    paint(c,handle,wash(c,52,-35,87,32,'#cad7f2','#ffffff','#d9edff','#a2badc'),edge,4);
    paint(c,'M61 -29 C72 -32 84 -27 88 -18',null,'white',5);
    paint(c,'M87 10 Q79 23 59 27',null,'#90afd68f',4);
    paint(c,cup,wash(c,-93,10,54,14,'#afd0f3','#f6fbff','#fffcf3','#fff6ee','#c8dcf3'));
    c.save();
    c.clip(shape(cup));
    // Soft cel shadow, sky-blue foot and the little blush-coloured inner edge.
    paint(c,'M-96 -52 Q-89 -29 -74 -25 C-76 53 -61 60 -13 65 Q31 68 55 31 L48 93 L-99 95Z','#96bde74f');
    paint(c,'M-92 36 C-78 75 36 78 54 33 L55 85 L-92 85Z',
      wash(c,-92,0,54,0,'#5daede','#7cd2ef','#c0e7fe','#70afdc'));
    paint(c,'M-88 32 C-76 67 34 71 50 31',null,'#fcbbbc',3.7);
    paint(c,'M-83 -28 Q-81 -13 -82 -1 M-81 7 L-80 10',null,'#fff',5);
    paint(c,'M43 -24 Q48 15 42 34',null,'#a7bcd761',3.2);
    // A tiny face on the glaze. The eyelids briefly meet every few seconds.
    const blink = Math.max(0,1-Math.abs(phase(t+.57,3.9)-1.75)/.095);
    for(const side of [-1,1]){
      const x=-20+side*25, cheek=-20+side*38;
      paint(c,oval(cheek,19,12,6,-side*.08),'#ffabb7b5');
      for (const shift of [-3,3]) {
        const stripe=new Path2D();
        stripe.moveTo(cheek+shift-1,21);
        stripe.lineTo(cheek+shift+1,17);
        paint(c,stripe,null,'#df839680',1.8);
      }
      const h=8.5-7.1*blink;
      paint(c,oval(x,5,5.8,h),'#354c6b');
      paint(c,oval(x-1.55,5-h*.45,1.7,h*.21),'white');
    }
    paint(c,'M-30 14 Q-25 21 -20 13 Q-15 21 -10 14',null,'#435977',3.5);
    paint(c,'M-24 9 Q-20 7 -16 9 L-20 13 Z','#ef8e9b');
    paint(c,'M-61 6 L-72 4 M-62 10 L-71 12 M21 6 L32 4 M22 10 L31 12',null,'#6485a7',2.4);
    c.restore();
    paint(c,cup,null,edge,4);
    water(c,t,angle);
    sparkle(c,39,-45,.46+.2*Math.sin(t*3.6),.1,'#fff','#ffffff8c');
  }

  window.drawJewel = (ctx,x,y,size,t,angle=0) => draw(ctx,x,y,size,t,angle,jewel);
  window.drawMug = (ctx,x,y,size,t,angle=0) => draw(ctx,x,y,size,t,angle,mug);
})();
