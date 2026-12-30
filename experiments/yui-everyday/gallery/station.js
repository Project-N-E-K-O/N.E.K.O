'use strict';
(() => {
  const lamp=document.querySelector('#lamp');
  window.CatStation.draw(lamp.getContext('2d'),{x:196,y:160,scale:.7,t:1.7,light:1,rain:.4});
  const bg=document.querySelector('#platform'),ctx=bg.getContext('2d');
  const tau=Math.PI*2;
  function paint(){
    const w=bg.clientWidth,h=bg.clientHeight,p=Math.min(devicePixelRatio,2);
    bg.width=w*p;bg.height=h*p;ctx.scale(p,p);
    let random=75;
    const rand=()=>((random=(random*48271)%2147483647)/2147483647);
    function fill(x,y,b,d,color){ctx.fillStyle=color;ctx.fillRect(x,y,b,d)}
    function line(points,color,size=1){
      ctx.beginPath();for(let i=0;i<points.length;i+=2)ctx.lineTo(points[i],points[i+1]);
      ctx.lineWidth=size;ctx.strokeStyle=color;ctx.stroke();
    }
    function dot(x,y,r,color){
      ctx.beginPath();ctx.arc(x,y,r,0,tau);ctx.fillStyle=color;ctx.fill();
    }
    function glow(x,y,r,rgba){let g=ctx.createRadialGradient(x,y,0,x,y,r);g.addColorStop(0,rgba);g.addColorStop(1,'#ffbe6500');dot(x,y,r,g)}
    let g=ctx.createLinearGradient(0,0,0,h);
    g.addColorStop(0,'#172e3d');g.addColorStop(.51,'#365469');g.addColorStop(1,'#577380');
    fill(0,0,w,h,g);
    // Distant windows behind the wet glass.
    const high=document.querySelector('header').clientHeight,small=w<740;
    for(let x=-10;x<w;){
      const b=17+rand()*65,y=high*(.6+rand()*.38);
      fill(x,y,b,h,'#18334344');
      for(let u=x+4;u<x+b-5;u+=8) if(rand()>.62)fill(u,y+6,4,6,'#ffdda041');
      x+=b+3;
    }
    for(let i=0;i<w*.13;i++) {
      const x=rand()*w,y=high*(.65+rand()*1.8);
      glow(x,y,5+rand()*31,'#ffc4852a');dot(x,y,1+rand()*4,'#fee7ba50');
    }
    ctx.save();
    // Platform roof, pendant lamps, and a clock showing six on the dot.
    const k=small?Math.min(.7,w/615):Math.min(1.4,high/150),right=Math.max(0,(w-1264)/2);
    ctx.translate(w-right,0);ctx.scale(k,k);
    const roof=new Path2D('M-680 112L-90 -8H600V58L-680 115Z');
    ctx.fillStyle='#152d3dd9';ctx.fill(roof);
    line([-680,112,-90,-8],'#8f9ca0a0',3);
    line([-680,114,600,56],'#7a8685',1);
    for(const x of [-401,-321,-194,-13,242]){
      const y=-26-x*.204;
      line([x,y,x+68,80-x*.045,x+68,330],'#122735',8);
      line([x+62,80-x*.045,x+62,320],'#61717b',1.3);
    }
    for(let i=0;i<6;i++){
      const d=.84**i, x=-664+705*d+(i===1?61:0),y=118-94*d;
      line([x,0,x,y],'#101d28',2.8*d);
      glow(x,y+6,66*d,'#ffab4077');glow(x,y+4,27*d,'#ffd483a6');
      dot(x,y+6*d,6*d,'#ffe4a8');dot(x,y+5*d,4*d,'#fffbd5');
      ctx.fillStyle='#35434c';ctx.fill(new Path2D('M'+x+' '+(y-8*d)+'l'+12*d+' '+11*d+'h'+-24*d+'z'));
      line([x-12*d,y+4*d,x+12*d,y+4*d],'#ffc679',1.7*d);
    }
    ctx.save();
    ctx.translate(-83,79);ctx.scale(.9,.9);
    glow(0,0,88,'#ffbb564f');
    line([-7,-90,-7,-31,7,-31,7,-90],'#112837',4.5);
    dot(0,0,40,'#172e38');dot(0,0,38,'#b79867');dot(0,0,37,'#30505d');dot(0,0,33,'#1d2d30');
    dot(0,0,31,'#ffdc9e');dot(0,0,28,'#ffe9be');
    for(let i=0;i<60;i++){ctx.rotate(tau/60);line([0,29,0,i%5===0?23:26.5],'#654826',i%5===0?1.8:.6)}
    line([0,-22,0,15],'#273746',2.4);line([0,1,0,15],'#273746',4);dot(0,0,3,'#a56336');
    ctx.restore();ctx.restore();
    let shade=ctx.createLinearGradient(0,0,w,0);
    shade.addColorStop(0,'#0c253388');shade.addColorStop(small?.64:.29,'#10293ada');shade.addColorStop(small?.94:.73,'#172d3800');
    fill(0,0,w,h,shade);
    for(let i=0;i<w*h/1050;i++){
      const x=rand()*w,y=rand()*h,l=3+rand()*21;
      line([x,y,x-.32*l,y+l],rand()>.64?'#cbe8f831':'#b1d0dc16',.5+rand()*.9);
    }
  }
  new ResizeObserver(paint).observe(bg);paint();
})();
