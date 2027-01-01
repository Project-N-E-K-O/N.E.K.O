// A transparent, local two-seat prop. The caller owns positioning, composition
// with the actor and the clock. All distances returned by layout are CSS pixels.
(function (root) {
  'use strict';

  const {sin, cos, PI} = Math;
  const unit = v => Math.max(0, Math.min(1, Number(v) || 0));
  const ease = x => unit(x) ** 2 * (3 - 2 * unit(x));
  const dimension = (value, fallback) => Number.isFinite(value) && value > 0 ? value : fallback;
  const segmenter = typeof Intl.Segmenter === 'function'
    ? new Intl.Segmenter(undefined, {granularity:'grapheme'}) : null;

  function textOf(value) {
    if (typeof value !== 'string') return '';
    const s = value.replace(/[\u0000-\u001F\u007F-\u009F\u2028-\u202E\u2066-\u2069]/g, ' ').trim();
    let label = '', length = 0;
    for (const part of segmenter ? segmenter.segment(s) : s) {
      label += segmenter ? part.segment : part;
      if (++length === 14) break;
    }
    return label.trim();
  }

  function measure(opts, named, out, box) {
    const w = dimension(opts.width, dimension(opts.height,420) * 700 / 420);
    const h = dimension(opts.height, w * 420 / 700);
    const scale = Math.min(w / 700, h / 420);
    const side = opts.side === 'left' ? -1 : 1;
    const sit = ease(opts.sit);
    const u = unit(opts.cushion);
    // The host supplies the phase. One press, a soft overshoot, then settle.
    // The two end states agree exactly, even when scrubbing in reverse.
    const spring = u > 0 && u < 1 ? ease(u/.23) * (1-ease((u-.23)/.21))
      - .38 * sin(PI*ease((u-.39)/.30)) + .11 * sin(PI*ease((u-.69)/.31)) : 0;
    const bump = unit(opts.bump);
    const depth = 20 * sit + 14 * spring - 37 * bump;
    const tag = named ? ease(opts.tag) : 0;
    out.width=w; out.height=h; out.scale=scale;
    out.side=side; out.sit=sit; out.press=spring; out.depth=depth;
    out.seatX=w/2 + side*109*scale;
    out.seatY=h/2 + (22 + depth*.65)*scale;
    out.freeX=w-out.seatX;
    out.freeY=h/2 + (22 - spring*1.5)*scale;
    // The inner edge of the occupied cushion curls up above the front welt.
    out.bump=bump;
    out.seamX=w/2 - side*9*scale;
    out.apronY=h/2 + 95*scale;
    out.seamY=out.apronY - bump*47*scale;
    out.contact.x1=out.seatX-68*scale;
    out.contact.x2=out.seatX+68*scale;
    out.contact.y1=out.contact.y2=out.seatY;
    out.tag=tag;
    out.tagX=out.tagY=out.tagAngle=out.pop=0;
    out.tagRect=null;
    if (tag) {
      // In the seated close-up the name belongs on the front apron,
      // clear of both the actor's skirt and the empty cushion.
      out.tagX=opts.beside ? -side*109 : 0;
      out.tagY=94-42*(1-tag);
      out.tagAngle=-.024-.11*(1-tag);
      out.pop=(.76+.24*tag+.055*sin(PI*tag))*(opts.beside ? .60 : 1);
      const a=Math.abs(cos(out.tagAngle)), b=Math.abs(sin(out.tagAngle));
      box.width=(334*a+94*b)*scale*out.pop;
      box.height=(334*b+94*a)*scale*out.pop;
      box.x=(w-box.width)/2+out.tagX*scale;
      box.y=(h-box.height)/2 + out.tagY*scale;
      out.tagRect=box;
    }
    return out;
  }

  // Callers measuring every animation frame can pass the previous layout
  // back in. Only drawing a changed name needs a grapheme measurement.
  const printable = /[^\s\u0000-\u001F\u007F-\u009F\u2028-\u202E\u2066-\u2069]/u;
  function layout(opts={}, out={}) {
    out.contact ??= {};
    const named = opts.tag>0 && typeof opts.word==='string' && printable.test(opts.word);
    return measure(opts, named, out, named ? out.tagRect || {} : null);
  }

  // Position from the settled cushion centre, before any name is chosen.
  // Reserve the full apron label and keep the spare pillow inside the view.
  function fit(w,h,{side,x,y,span}) {
    const resting = measure({width:1,side,sit:1,tag:1,beside:true},true,{contact:{}},{});
    const spare = side==='right' ? x : 1-x;
    const reach = Math.max(resting.seatX,resting.freeX) - .09;
    const label = resting.tagRect;
    const below = label.y + label.height - resting.seatY;
    const width = Math.max(1, Math.round(Math.min(w*span,w*spare/reach,h*(.98-y)/below)));
    return {side,width,left:Math.round(w*x-width*resting.seatX),top:Math.round(h*y-width*resting.seatY)};
  }

  // Rasterize the upholstery, piping and embroidery separately from movement.
  // The atlas belongs to one short-lived instance. There is no global name cache.
  function artwork(scale) {
    const cache = Object.create(null);
    function layer(w,h,draw) {
      const img=typeof OffscreenCanvas==='function'
        ?new OffscreenCanvas(Math.ceil(w*scale),Math.ceil(h*scale))
        :Object.assign(document.createElement('canvas'),{width:Math.ceil(w*scale),height:Math.ceil(h*scale)});
      const c=img.getContext('2d');
      c.scale(img.width/w,img.height/h);
      c.translate(w/2,h/2);
      c.lineJoin=c.lineCap='round';
      draw(c);
      return img;
    }
    function paint(c,path,fill,stroke,w=1) {
      const shape=typeof path==='string'?new Path2D(path):path;
      if(fill){c.fillStyle=fill;c.fill(shape)}
      if(stroke){c.lineWidth=w;c.strokeStyle=stroke;c.stroke(shape)}
      return shape;
    }
    const line=(c,d,color,w)=>paint(c,d,null,color,w);
    function oval(c,x,y,rx,ry,fill,stroke,w,a=0) {
      const p=new Path2D();
      p.ellipse(x,y,rx,ry,a,0,2*PI);
      return paint(c,p,fill,stroke,w);
    }
    function gradient(c,x,y,s,t,...colors) {
      const g=c.createLinearGradient(x,y,s,t);
      colors.forEach((color,i)=>g.addColorStop(i/(colors.length-1),color));
      return g;
    }
    function glow(c,x,y,rx,ry,color,a=0) {
      c.save();
      c.translate(x,y);c.rotate(a);c.scale(rx,ry);
      const g=c.createRadialGradient(0,0,0,0,0,1);
      g.addColorStop(0,color);
      g.addColorStop(1,color.slice(0,7)+'00');
      c.fillStyle=g;c.fillRect(-1,-1,2,2);
      c.restore();
    }
    function flecks(c) {
      let seed=71;
      const rand=()=>((seed=Math.imul(seed,1664525)+1013904223>>>0)/4294967296);
      const w=c.canvas.width,h=c.canvas.height;
      c.resetTransform();
      for(let y=0;y<h;y+=3) {
        for(let x=0;x<w;x+=3){
          c.fillStyle=rand()>.5?'#fff9e8':'#21455f';
          c.globalAlpha=.017+rand()*.081;
          c.fillRect(x+(y%2),y,rand()*1.8+.5,1.3);
        }
      }
      c.globalAlpha=.062;
      for(let i=0;i<650;i++){
        c.fillStyle=i%2?'#30435d':'#fff6dc';c.fillRect(rand()*w,rand()*h,1,rand()*6);
      }
    }
    function fabric(c,p) {
      cache.weave??=layer(100,100,flecks);
      const pattern=c.createPattern(cache.weave,'repeat');
      pattern.setTransform(new DOMMatrix().scale(1/scale));
      paint(c,p,pattern);
    }
    function thread(c,d,color,w=1.15,step=3.5) {
      c.save();
      c.setLineDash([step,step*.88]);line(c,d,color,w);c.restore();
    }
    function stud(c,x,y,r,emboss=false) {
      c.save();c.translate(x,y);c.scale(r/20,r/20);
      glow(c,1,3,34,27,'#314f6e95');
      oval(c,0,1,20,19,'#ac7149','#936b4b',1.5);
      oval(c,0,-1,20,18.5,gradient(c,-12,-17,14,16,'#fff9d4','#ebbd7a','#c7894c','#fee6a9'),'#bd8a54',1.1);
      oval(c,0,-1,16.5,15,gradient(c,0,-15,0,16,'#f4d28e','#fff5c7'),'#b47f4c',1);
      if(emboss){
        for(const [x,y,r] of [[-10,-4,-.45],[-4,-9,-.2],[4,-9,.2],[10,-4,.45]]){
          oval(c,x,y,2.6,3.5,'#fff8d8',null,0,r);
          oval(c,x,y-1,2.6,3.6,'#aa674c',null,0,r);
        }
        paint(c,'M-8 4Q-3 -3 0 -3Q4 -3 8 5Q11 13 2 10Q0 9 -3 10Q-12 12 -8 4Z','#fff8cd');
        paint(c,'M-8 3Q-3 -4 0 -4Q4 -4 8 4Q11 12 2 9Q0 8 -3 9Q-12 11 -8 3Z','#a96446');
      }else oval(c,-3,-4,6,3,'#ffffdcce',null,0,-.45);
      line(c,'M-18 -4 Q-15 -17 -3 -18','#fffadd',1.8);c.restore();
    }
    function body(c) {
      glow(c,4,161,344,39,'#465e8b48');
      glow(c,-32,154,293,21,'#53698436');
      for(const x of [-1,1]){
        c.save();c.scale(x,1);
        glow(c,233,170,52,7,'#3544576c');
        paint(c,'M201 113L241 111L243 163Q242 171 224 171Q218 171 216 165Z',
          gradient(c,215,142,247,134,'#825844','#bd7e58','#ecb983','#985d44'),'#96664a',1.8);
        line(c,'M228 126L232 162','#89604685',1.5);
        line(c,'M216 160Q230 164 242 158','#ffd98f',3);
        c.restore();
      }
      const base=paint(c,'M-276 47Q-285 123 -255 132Q-178 144 65 141Q227 141 252 131Q276 128 275 77Z',
        gradient(c,0,86,0,145,'#5287a5','#7cacc5','#6294b6','#467499'),'#426f92',2.4);
      fabric(c,base);
      line(c,'M-250 121Q0 140 250 121','#38719668',2.4);
      thread(c,'M-243 125Q0 142 243 125','#bad6e5',1.4,4);
      const d='M-252 32C-250 -43 -279 -140 -220 -156C-183 -167 -163 -143 -133 -154C-81 -177 -51 -181 -6 -181C49 -181 90 -176 137 -154C177 -139 203 -171 232 -149C264 -127 246 -40 253 29Q-4 67 -252 32Z';
      const back=paint(c,d,gradient(c,-34,-183,-14,24,'#effcff','#bdddee','#a6cce3','#83b1cd','#4d7da1'),'#5483a4',2.3);
      c.save();c.clip(back);
      for(const s of [-1,1]){
        c.save();c.scale(s,1);
        glow(c,99,-104,67,107,'#edfdff8b',-.25);
        glow(c,198,-119,61,96,'#e3f7ff88');
        glow(c,19,-140,110,56,'#effcff86');
        glow(c,155,-61,37,122,'#41769946',-.07);
        line(c,'M145 -150Q171 -108 140 20','#4e7e9f81',2.4);
        line(c,'M148 -149Q175 -108 144 20','#ecfbffab',2.1);
        thread(c,'M152 -146Q180 -108 149 17','#588ca396',1.15);
        // Tufts gather around the button, never crossing the central seat.
        paint(c,'M4 -85Q35 -107 116 -130Q35 -99 15 -79Z','#6199b65c');
        line(c,'M15 -79Q46 -104 110 -126','#e2f6ff77',2.3);
        paint(c,'M2 -68Q24 -53 88 3Q43 -50 15 -74Z','#497f9c48');
        line(c,'M17 -76Q42 -56 76 -17','#d4f1fcb0',2);
        glow(c,7,-79,49,39,'#4e749669');
        c.restore();
      }
      const welt='M-241 -49Q-253 -156 -209 -150C-170 -147 -160 -136 -125 -148Q-8 -198 125 -148C167 -131 192 -163 223 -145Q248 -136 242 -49';
      line(c,welt,'#ffffffb8',4);
      c.translate(0,3);line(c,welt,'#7bafceae',1.35);
      c.translate(0,4);thread(c,welt,'#739ebcb4',1.25,4);
      c.restore();
      fabric(c,back);
      stud(c,0,-78,22,true);
    }
    function arm(c) {
      const side=paint(c,'M-34 -25Q-35 -95 -10 -104Q26 -117 49 -54Q63 -22 56 20Q54 102 31 107Q-19 114 -29 97Q-43 86 -34 -25Z',
        gradient(c,-38,-44,55,-75,'#5b89a7','#a8d0e2','#e2f5fd','#99c7df'),'#537d9c',2.2);
      line(c,'M-26 -30 Q-18 -108 -5 -97','#f3fcffe5',2);
      fabric(c,side);
      const face=paint(c,'M-37 32C-72 -47 11 -83 46 -37C63 -15 59 21 54 76C51 107 35 114 -3 110Q-36 108 -37 85Z',
        gradient(c,-21,-51,18,108,'#ebf9ff','#c1e1f1','#9dc8de','#81aec8','#6795b6'),'#527f9f',2.1);
      c.save();c.clip(face);
      glow(c,-15,-22,40,31,'#fffdf9a4');
      glow(c,-35,84,36,84,'#406d954e');
      glow(c,44,57,23,80,'#4b719642');
      const edge='M-30 31C-63 -41 11 -73 40 -33Q56 -13 46 72Q41 105 -3 102Q-29 100 -30 81Z';
      line(c,edge,'#689cb4b3',2.6);
      line(c,edge,'#f5fdffbd',1.35);
      thread(c,'M-23 30C-53 -36 10 -61 36 -29Q51 -10 39 70Q36 98 0 96Q-23 95 -23 78Z','#f7fcffbb',1.3,3.55);
      fabric(c,face);
      c.restore();
    }
    function bench(c) {
      // One half, mirrored at the centre seam. The welt at y=61 remains fixed
      // as weight changes. The curved inner edge gives the gap a stitched lip.
      const d='M-115 -37Q-115 -57 -94 -60Q-19 -67 87 -50Q116 -39 114 22Q112 49 92 53Q26 63 -97 61Q-115 61 -116 45Z';
      const p=paint(c,d,gradient(c,-10,-64,-12,66,'#638eae','#b3d5e6','#e9f7ff','#bbd9ed','#89b4d2','#6b97b5'),'#5083aa',2);
      c.save();c.clip(p);
      glow(c,-24,-13,138,33,'#ffffffab');
      glow(c,97,-10,56,79,'#32698b81');
      glow(c,-117,-4,26,94,'#3b6a8c77');
      line(c,'M-116 -2Q-98 18 5 11Q92 8 114 1','#6892b5',4);
      line(c,'M-116 -4Q-98 16 5 9Q92 6 114 -1','#f3fdff',3);
      thread(c,'M-113 4Q-93 23 5 16Q95 14 113 7','#f8f9f7d6',1.3,4);
      thread(c,'M-109 44Q-95 60 99 42','#486d969c',1.3,4);
      line(c,'M-108 -42Q-111 -13 -108 3L-109 37','#e5f4fcb8',1.6);
      glow(c,0,54,146,17,'#42749652');fabric(c,p);c.restore();
    }
    function pillow(c,cat) {
      const d=cat
        ? 'M-75 -28Q-79 -54 -66 -76Q-60 -85 -47 -74L-22 -57Q0 -61 24 -55L49 -72Q68 -86 72 -59L74 -31Q90 0 78 41Q69 66 29 68Q-24 74 -54 66Q-91 57 -87 15Q-90 -11 -75 -28Z'
        : 'M-66 -52Q-82 -90 -52 -77Q-36 -68 -21 -72Q17 -79 52 -68Q84 -82 71 -50Q87 -6 71 44Q86 80 52 66Q9 76 -53 66Q-90 80 -74 43Q-89 -4 -66 -52Z';
      const p=paint(c,d,cat?
        gradient(c,-25,-67,12,74,'#fff9e4','#fff9eb','#fff4da','#f4dbba','#caa184'):
        gradient(c,-8,-74,16,81,'#ffe7d8','#ffb9b2','#f69ba3','#e08293','#b75971'),cat?'#b3876b':'#b65d74',2.45);
      c.save();c.clip(p);
      if(cat) {
        paint(c,'M-66 -38L-60 -66Q-58 -70 -38 -52Z M39 -50Q61 -71 62 -62L66 -35Z','#f8b8ae','#dd967f',1.3);
        thread(c,'M-75 -12C-94 53 -60 66 0 60Q60 64 69 40Q79 16 68 -19','#c6986c',1.2);
        glow(c,-28,-35,85,44,'#ffffffa1');
        for(const side of [-1,1]) {
          c.save();c.scale(side,1);
          glow(c,46,18,23,15,'#f7868789');
          line(c,'M17 2Q27 13 38 2M41 13L46 10M44 18L51 15','#fffcf0',3.8);
          line(c,'M16 0Q28 10 38 -1','#695366',4);
          line(c,'M42 14L48 12M44 19L52 18','#d48c7b',1.6);
          line(c,'M0 15Q6 24 13 15','#956762',2.6);
          c.restore();
        }
        paint(c,'M-5 10Q0 8 5 10Q3 15 0 16Q-4 14 -5 10Z','#bd7771');
      }else{
        for(let x=-83;x<84;x+=16) {
          line(c,'M'+x+' -100q-9 86 0 200','#fff8e821',6);
          line(c,'M-96 '+x+'q92 9 189 -1','#fff8e823',5);
        }
        glow(c,-13,-27,86,74,'#fff2d461');
        c.save();c.scale(.93,.93);line(c,d,'#ffdccc',3);c.scale(.956,.955);
        thread(c,d,'#b749638a',1.2,3);c.restore();
        for(let i=0;i<8;i++){
          const angle=PI*i/4+.11;
          const x=17*sin(angle),y=-17*cos(angle);
          oval(c,x+1,y+2,8.4,15,'#b7566c95',null,0,angle);
          oval(c,x,y,8.4,15,gradient(c,x-5,y-6,x+7,y+12,'#fffdf7','#fbe5d9'),'#f0b1a1',1,angle);
          line(c,'M0 0 L'+(x*1.4)+' '+(y*1.4),'#e3a89a',.8);
        }
        oval(c,0,0,12,12,'#e39649','#bc6853',1.25);
        oval(c,-1,-2,10.5,10.5,'#ffda7f');
        for(let r=0;r<6;r++)oval(c,6*cos(r*PI/3)-1,6*sin(r*PI/3)-2,1,1,'#c87848');
      }
      for(const s of [-1,1]){
        c.save(); c.scale(s,1);
        paint(c,'M74 60Q58 53 39 40L62 62L27 56Q53 68 75 68Z',cat?'#ab6f5b2e':'#922f5735');
        line(c,'M61 59Q54 53 46 50','#fffceeba',1.5);
        if(!cat)paint(c,'M73 -69L41 -39L62 -53L56 -29Z','#c6617645');
        c.restore();
      }
      fabric(c,p);c.restore();
    }
    function floss(c) {
      c.resetTransform();
      c.scale(c.canvas.width/16,c.canvas.height/16);
      c.fillStyle='#33536c';c.fillRect(0,0,16,16);
      c.beginPath();
      for(let j=-16;j<32;j+=4){c.moveTo(j,16);c.lineTo(j+16,0)}
      c.lineWidth=1.6;c.strokeStyle='#577891';c.stroke();
      c.lineWidth=.6;c.strokeStyle='#93b2bc';c.stroke();
    }
    function labelBase(c) {
      const d='M-153 -40Q-5 -45 145 -40Q161 -37 162 -25L164 24Q163 38 145 40Q0 46 -149 40Q-163 39 -164 23L-163 -26Q-163 -37 -153 -40Z';
      c.save();c.translate(1,4);paint(c,d,'#36577967','#3f6d8552',4);c.restore();
      const p=paint(c,d,gradient(c,-32,-40,-29,47,'#fffdf5','#fff5dd','#fbf0d4','#f2d9b2'),'#ae7957',2.25);
      fabric(c,p);
      c.save(); c.scale(.965,.865);line(c,d,'#fffef3',3);
      thread(c,d,'#ce876e',1.8,4.4);c.restore();
      stud(c,-143,0,7);stud(c,143,0,7);
    }
    const type={
      'zh-CN':'"Microsoft YaHei UI","PingFang SC","Noto Sans CJK SC"',
      'zh-TW':'"Microsoft JhengHei UI","PingFang TC","Noto Sans CJK TC"',
      ja:'"Meiryo","Hiragino Maru Gothic ProN","Noto Sans CJK JP"',
      ko:'"Malgun Gothic","Apple SD Gothic Neo","Noto Sans CJK KR"'
    };
    function embroider(c,name,lang) {
      const chars=segmenter ? Array.from(segmenter.segment(name),p=>p.segment) : Array.from(name);
      const family=(Object.hasOwn(type,lang)?type[lang]:'"Trebuchet MS","Segoe UI"')+',"Segoe UI Emoji",sans-serif';
      c.save();c.beginPath();c.rect(-132,-32,264,64);c.clip();
      c.textAlign='center';c.textBaseline='alphabetic';
      const set=size=>{c.font='bold '+size+'px '+family};
      const metrics=str=>{
        const m=c.measureText(str);
        return {w:Math.max(m.width,m.actualBoundingBoxLeft+m.actualBoundingBoxRight),
          h:m.actualBoundingBoxAscent+m.actualBoundingBoxDescent,
          y:(m.actualBoundingBoxAscent-m.actualBoundingBoxDescent)*.5};
      };
      set(38);
      let rows=[name];
      if(metrics(name).w>342){
        let cost=Infinity;
        for(let j=1;j<chars.length;j++){
          const parts=[chars.slice(0,j).join('').trim(),chars.slice(j).join('').trim()];
          if(parts.some(x=>!x))continue;
          const longest=Math.max(...parts.map(str=>metrics(str).w));
          const score=longest+(/\s/u.test(chars[j-1]+chars[j])?0:50);
          if(score<cost){cost=score;rows=parts}
        }
      }
      const two=rows.length===2;
      const ms=rows.map(metrics);
      const size=Math.floor(38*Math.min(two?.74:1,254/Math.max(1,...ms.map(m=>m.w)),
        (two?25:46)/Math.max(1,...ms.map(m=>m.h))));
      set(Math.max(1,size));
      cache.floss??=layer(10,10,floss);
      const threadInk=c.createPattern(cache.floss,'repeat');
      threadInk.setTransform(new DOMMatrix().scale(.67*16/cache.floss.width));
      rows.forEach((str,i)=>{
        const y=metrics(str).y+(two?(i?14:-14):0);
        c.fillStyle='#fffefa';c.fillText(str,0,y+1.7,257);
        c.strokeStyle='#23455e';c.lineWidth=.9;
        c.strokeText(str,0,y,257);
        c.fillStyle=threadInk;c.fillText(str,0,y,257);
      });
      c.restore();
    }
    function image(c,img,w,h,x=0,y=0,a=0,sx=1,sy=sx) {
      c.save();c.translate(x,y);c.rotate(a);c.scale(sx,sy);
      c.drawImage(img,-w/2,-h/2,w,h);c.restore();
    }
    let stitched = '', language = '';
    function seat(c, dir, depth, occupied) {
      // Scale vertically around the lower seam. A little width is displaced
      // toward the armrest instead of covering the neighbouring seat.
      const sy = 1 - depth / 122;
      const sx = 1 + .0011 * depth;
      image(c, cache.seat, 244,144, dir*116*sx,36+61*(1-sy),0,dir*sx,sy);
      image(c,cache.shade,240,52,dir*166,23+depth*.61,dir*.1,.8,.6);
      if (occupied) image(c,cache.shade,240,52,dir*109,22+depth*.65,0,1,.84);
    }
    function liftedEdge(c, side, amount) {
      if (!amount) return;
      c.save();
      c.translate(0,95);
      c.scale(-side,amount);
      // Underside in shadow, a folded lip and the two rows of piping.
      paint(c,'M-84 0C-32 -2 -12 -78 39 -35Q66 -4 94 0Q17 14 -84 0Z',
        gradient(c,0,-45,0,8,'#244261','#41647c','#547c91','#42688a36'));
      glow(c,8,-12,38,12,'#18314ea3');
      const fold='M-85 -2C-27 -5 -15 -88 38 -50C60 -33 66 -7 95 -1C60 -3 46 -35 21 -36C-12 -38 -31 1 -85 -2Z';
      paint(c,fold,gradient(c,3,-63,3,0,'#f6feff','#bfdfe9','#85b3ce'),'#638fac',1.9);
      line(c,'M-73 -4C-21 -10 -16 -82 38 -47Q50 -37 56 -26','#f8fdff',2);
      thread(c,'M-57 -6C-26 -11 6 -80 47 -35Q60 -18 69 -13','#6b9bb3',1.25,3.8);
      c.restore();
    }
    function draw(c, state, part, word, lang) {
      const {side, sit, press, depth, tag} = state;
      if (part !== 'front') {
        cache.base ??= layer(700,420,body);
        cache.seat ??= layer(244,144,bench);
        cache.cat ??= layer(194,184,g=>pillow(g,true));
        cache.rose ??= layer(194,184,g=>pillow(g,false));
        cache.shade ??= layer(240,52,g=>glow(g,0,0,120,26,'#385679a8'));
        image(c,cache.base,700,420);
        seat(c,-side,-2.3*press,false);
        seat(c,side,depth,true);
        // The cat pillow nestles against the spare arm. Keep the centre of the
        // empty cushion open and the rose pillow just behind the seated figure.
        image(c,cache.cat,194,184,-side*(164+13*sit),-37+1.5*press,
          -side*(.19+.12*sit-.035*press),.78,.78-.014*press);
        image(c,cache.rose,194,184,side*(146+29*sit+5*press),-38+19*sit+17*press,
          side*(.19+.15*sit-.12*press),.86+.07*press,.86-.12*sit-.17*press);
      }
      if (part !== 'back') {
        liftedEdge(c,side,state.bump);
        cache.arm ??= layer(136,240,arm);
        image(c,cache.arm,136,240,-242,20,0,-1,1);
        image(c,cache.arm,136,240,242,20,0,1,1);
        if (tag) {
          if (stitched!==word || language!==lang || !cache.label) {
            cache.label=layer(366,114,g=>{
              labelBase(g);
              embroider(g,word,lang);
            });
            stitched=word;
            language=lang;
          }
          c.save();c.globalAlpha*=tag;
          image(c,cache.label,366,114,state.tagX,state.tagY,state.tagAngle,state.pop);
          c.restore();
        } else {
          cache.label=null;
          stitched=language='';
        }
      }
    }
    return draw;
  }

  // One call per frame, in CSS pixels. Set part to "back" or "front" for a
  // pair of canvases around the actor. "all" gives a standalone transparent prop.
  // The returned geometry is updated in place on subsequent draw calls.
  function create({part: defaultPart='all'}={}) {
    const canvas=document.createElement('canvas');
    canvas.setAttribute('aria-hidden','true');
    const ctx=canvas.getContext('2d');
    const state={contact:{}}, tagBox={};
    let drawArt, resolution=0, destroyed=false;
    let rawName='', word='', lastLang, lastPart, lastAlpha;

    function draw(opts={}) {
      if (destroyed) return null;
      const raw=typeof opts.word==='string' && opts.tag>0 ? opts.word : '';
      const nameChanged=raw!==rawName;
      if (nameChanged) {
        word=textOf(raw);
        rawName=raw;
      }
      const width=state.width, height=state.height, before=state.side, sit=state.sit;
      const press=state.press, bump=state.bump, tag=state.tag, tagX=state.tagX;
      measure(opts,!!word,state,tagBox);
      const dpr=Math.min(dimension(opts.dpr, root.devicePixelRatio || 1), 3072/state.width, 2048/state.height);
      const pw=Math.max(1,Math.round(state.width*dpr)), ph=Math.max(1,Math.round(state.height*dpr));
      const alpha=opts.alpha==null ? 1 : unit(opts.alpha);
      const part=opts.part ?? defaultPart, lang=opts.lang || 'zh-CN';
      const resize=width!==state.width || height!==state.height;
      const pixels=canvas.width!==pw || canvas.height!==ph;
      if (!resize && !pixels && !nameChanged && before===state.side && sit===state.sit &&
          press===state.press && bump===state.bump && tag===state.tag && tagX===state.tagX &&
          lastLang===lang && lastPart===part && lastAlpha===alpha) {
        return state;
      }
      if (resize) {
        canvas.style.width=state.width+'px';
        canvas.style.height=state.height+'px';
      }
      if (canvas.width!==pw) canvas.width=pw;
      if (canvas.height!==ph) canvas.height=ph;
      lastAlpha=alpha;lastLang=lang;lastPart=part;
      ctx.resetTransform();
      ctx.clearRect(0,0,pw,ph);
      if (!alpha) return state;
      // Retain the highest atlas resolution until teardown. A resize through
      // a pixel boundary must not rerasterize every frame of a gentle push-in.
      const need=state.scale*dpr;
      if (!drawArt || need>resolution && resolution<4) {
        resolution=need<=1.6 ? 1.6 : need<=2.5 ? 2.5 : 4;
        drawArt=artwork(resolution);
      }
      ctx.save();
      ctx.imageSmoothingQuality='high';
      ctx.translate(pw/2,ph/2);
      ctx.scale(pw/state.width*state.scale,ph/state.height*state.scale);
      drawArt(ctx,state,part,word,lang);
      ctx.restore();
      if (alpha<1) {
        ctx.save();
        ctx.globalCompositeOperation='destination-in';
        ctx.globalAlpha=alpha;
        ctx.fillRect(0,0,pw,ph);
        ctx.restore();
      }
      return state;
    }
    function destroy() {
      if (destroyed) return;
      destroyed=true;
      rawName=word='';
      drawArt=null;
      canvas.width=canvas.height=0;
    }
    return Object.freeze({canvas,draw,destroy});
  }

  root.Yui15Sofa=Object.freeze({create,layout,fit});
})(window);
