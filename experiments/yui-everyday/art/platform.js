'use strict';

// Behind the performance. Keep the wet landscape still, like pigment on
// paper. Only the train, rain and reflected light follow the story clock.
(() => {
  const W=1600, H=900;
  const unit=v=>Math.min(1,Math.max(0,Number(v)||0));
  const {PI,sin}=Math;
  const still={};
  function layer(w,h,paint) {
    const el=typeof OffscreenCanvas==='function' ? new OffscreenCanvas(w,h) :
      Object.assign(document.createElement('canvas'),{width:w,height:h});
    paint(el.getContext('2d'));
    return el;
  }
  function random(seed) {
    return ()=>((seed=Math.imul(seed,1664525)+1013904223>>>0)/4294967296);
  }
  function tint(g,colors) {
    for (const [i,col] of colors.entries()) {
      if (Array.isArray(col)) g.addColorStop(...col);
      else g.addColorStop(i/(colors.length-1),col);
    }
    return g;
  }
  const linear=(c,x,y,u,v,...colors)=>tint(c.createLinearGradient(x,y,u,v),colors);
  function rect(c,color,x=0,y=0,w=W,h=H) {
    c.fillStyle=color; c.fillRect(x,y,w,h);
  }
  function wash(c,x,y,w,h,...colors) {
    c.save();c.translate(x,y);c.scale(w,h);
    rect(c,tint(c.createRadialGradient(0,0,0,0,0,1),colors),-1,-1,2,2);
    c.restore();
  }
  function shape(c,d,fill,stroke,line=1) {
    const p=new Path2D(d);
    if(fill){c.fillStyle=fill;c.fill(p)}
    if(stroke){c.strokeStyle=stroke;c.lineWidth=line;c.stroke(p)}
  }
  function line(c,x,y,u,v,color,w=1) {
    c.beginPath();c.moveTo(x,y);c.lineTo(u,v);
    c.strokeStyle=color;c.lineWidth=w;c.stroke();
  }
  function daylight(c) {
    rect(c,linear(c,154,73,1510,810,'#daeffb',[.52,'#f9fcfc'],'#fff0e1'));
    rect(c,tint(c.createRadialGradient(1148,386,110,1148,386,746),
      ['#fffbf2ba',[.65,'#fffbf21b'],'#fffbf200']));
    rect(c,linear(c,128,650,1399,820,'#fef8ff17',[.41,'#fae9f84a'],[.81,'#fae9f800']));
  }
  function night(c) {
    const rng=random(210619);
    c.lineCap='round';
    rect(c,linear(c,0,-12,0,560,'#425a82',[.37,'#839ebf'],[.69,'#d3cde0'],'#8cacc6'));
    wash(c,1060,213,666,399,'#e2f1f9e6','#cdddea99','#bdcce400');
    wash(c,432,347,544,245,'#f5d7cd94','#f9d6cf37','#e7e1e900');
    // Ragged, low-contrast bands under the showers, with a clear patch
    // behind the dark ears at the top of the frame.
    for(let i=0;i<104;i++) {
      const x=rng()*W,y=rng()*340;
      const blue=i%3===0;
      wash(c,x,y,52+240*rng(),15+82*rng(),blue?'#85a7c316':'#f4f4fc11',
        blue?'#85a7c300':'#f4f4fc00');
    }
    for (const [y,a,b,color] of [[347,361,55,'#879eb94d'],[403,290,62,'#7898b25f']]) {
      c.beginPath();c.moveTo(-10,560);
      for(let x=-10;x<=W+12;x+=5){
        const d=sin(x/a*PI+.45)+.4*sin(x/76)+.17*sin(x/34)+.025*sin(x/5);
        c.lineTo(x,y-b*d*.52+2.5*rng());
      }
      c.lineTo(W+12,560);c.closePath();
      c.fillStyle=linear(c,0,y-b,0,485,color,'#aab9ce00');c.fill();
    }
    // The opposite shelter disappears into the mist just behind the lamp.
    const roof=linear(c,0,0,472,0,'#314865cd','#475d7e75','#6f8ba600');
    shape(c,'M-5 205L474 388L474 392L-5 255Z',roof);
    shape(c,'M-5 207L474 388L474 391L-5 223Z',roof);
    line(c,0,229,470,389,'#eef5ff61',2.5);
    for(let i=0;i<6;i++) {
      const s=.585**i,x=437-335*s,y=378-88*s;
      line(c,x,y,x,416+37*s,roof,11*s+1);
      line(c,x,y+56*s,x-54*s,y-18*s,roof,6*s);
      line(c,x,y+48*s,x+50*s,y+12*s,roof,5*s);
      wash(c,x+19*s,y+6*s,63*s,32*s,'#ffe8bd9f','#ffecd600');
      line(c,x+6*s,y+1*s,x+38*s,y+11*s,'#fff1d6ce',3*s);
    }
    for(let i=0;i<29;i++) {
      const x=40+rng()*1530,y=395+12*rng(),s=6+rng()*20;
      wash(c,x,y,s,s*.86,'#fff3d496','#ffeacc32','#ffffee00');
    }
    // Wet rails. The long, narrow highlights are broken up by the water.
    rect(c,linear(c,0,398,0,551,'#526f9100',[.11,'#7087a5cd'],[.48,'#849fbb'],'#5a759b'),0,398,W,161);
    shape(c,'M0 446Q400 410 963 416Q370 418 0 460Z','#6c859e70');
    for (const [y,k] of [[489,0],[545,25],[628,69]]) {
      shape(c,'M'+k+' '+y+'Q421 430 1003 416',null,'#53728e48',5);
      shape(c,'M'+k+' '+(y-3)+'Q421 427 1003 416',null,'#deedf1aa',2);
    }
    wash(c,543,417,721,154,'#d2e1f4b6','#e0e9f56d','#d3deef00');
    wash(c,1416,409,457,149,'#dce9f7bd','#dee9f700');
    for(let i=0;i<169;i++) {
      const x=rng()*W,y=435+rng()*97;
      line(c,x,y,x+6+71*rng(),y-.45,i%2?'#f2f8fa29':'#6691ab16',1+rng()*2);
    }
    wash(c,116,440,24,46,'#ffe3b688','#ffe6b200');
    wash(c,250,426,13,31,'#ffe3b675','#ffe6b200');
    // Cool reflections on the old window. Keep all uprights well clear of
    // the silhouette and the space where the signal handle swings.
    c.save();c.beginPath();c.rect(0,0,W,544);c.clip();
    for(const [x,w] of [[211,83],[335,21],[729,68],[1406,36],[1505,147]]) {
      c.save();c.transform(1,0,-.395,1,x,0);
      rect(c,linear(c,0,0,0,540,'#f5fbff2b','#f2fbff06'),0,0,w,543);
      c.restore();
    }
    for (const x of [37,1516]) {
      rect(c,linear(c,x,0,x+47,0,'#b2c7d9a6',[.09,'#5575948c'],[.8,'#48698989'],'#f3fdff44'),x,0,47,550);
      line(c,x+6,0,x+6,543,'#d4edf77f',2);
      line(c,x+41,0,x+41,543,'#435f7c75',3);
      line(c,x+52,0,x+52,543,'#dff6ff61',1.5);
    }
    rect(c,linear(c,0,0,0,58,'#4d688683',[.40,'#526f897b'],[.43,'#daf0fc69'],[.49,'#48678130'],'#90acc000'),0,0,W,58);
    // Tiny static beads keep their positions while rain falls beyond them.
    for(let i=0;i<130;i++) {
      const x=rng()*W,y=30+490*rng(),r=.68+2.75*rng()**2;
      if((x>740&&x<1340)||x<88||(x>1514&&x<1567))continue;
      const h=r*(1.12+rng());
      if(i%6===0)line(c,x,y,x+2,y-rng()*49,'#e0f7fd4b',r*.64);
      c.beginPath();c.ellipse(x,y,r,h,.09,0,PI*2);
      c.fillStyle=linear(c,x,y-h,x,y+h,'#607d9c49','#bcd9f02f','#f5fffea3');c.fill();
      line(c,x-r*.48,y-h*.3,x-r*.4,y-h*.58,'#faffffa9',.8);
    }
    c.restore();
    // Sill and broad counter. The two tickets rest on the front edge.
    rect(c,linear(c,0,528,0,576,'#4b698c32',[.12,'#6584a5a7'],[.16,'#d5e5ec'],[.24,'#839fba'],'#718ea8'),0,528,W,48);
    rect(c,linear(c,0,553,0,H,'#a1bdcf',[.14,'#8ca7bd'],[.67,'#6f89a9'],'#536986'),0,553,W,347);
    line(c,0,554,W,554,'#f2fbff9d',2);
    wash(c,426,580,565,157,'#e7edf5b0','#d7ddec00');
    wash(c,1448,712,444,363,'#bfc0da85','#c8c9d800');
    for(let i=0;i<114;i++){
      const x=rng()*W,y=560+340*rng();
      line(c,x,y,x+20+177*rng(),y,i%3?'#425e7908':'#eafaff18',.35+1.3*rng());
    }
    rect(c,linear(c,0,0,W,0,'#152f5455',[.2,'#29426800'],[.76,'#29426800'],'#17284759'));
    // A single grain pass, shared by every frame. Keep the render path
    // independent of readback, CSS blur, external images and wall time.
    const grain=layer(480,270,g=>{
      const data=g.createImageData(480,270);
      for(let i=0;i<data.data.length;i+=4){
        const n=(rng()+rng()-1)*10;
        if(n>0)data.data[i]=data.data[i+1]=data.data[i+2]=255;
        data.data[i+3]=Math.abs(n);
      }
      g.putImageData(data,0,0);
    });
    c.drawImage(grain,0,0,W,H);
  }

  // The warm pools and reflections belong to the train. Its dim silhouette
  // moves very slowly towards the window while the camera stays put.
  function train(c) {
    c.lineCap='round';
    shape(c,'M73 37H132L487 82V108L75 128Z',linear(c,92,0,487,0,'#748fa9','#8fa2ad00'));
    for(let n=0;n<12;n++){
      const x=158+340*(1-.85**n),s=.85**n,y=61+.1*(x-158);
      rect(c,'#ffebc2',x,y,29*s,25*s);
    }
    shape(c,'M58 113V56Q58 36 75 36H130Q145 36 145 51V110Q145 126 136 126H69Q58 126 58 113Z','#738da9');
    rect(c,'#516d89',67,49,69,38);rect(c,'#a1b7cc',99,49,6,40);
    rect(c,'#d0a28c',58,91,87,8);
    for(const x of [74,127]){
      wash(c,x,105,56,49,'#ffe0a4','#ffd78b55','#ffecb400');
      wash(c,x,105,16,15,'#fffde4','#fff9d8','#ffeebb00');
      wash(c,x,147,20,57,'#ffecb9c2','#ffd97700');
    }
  }
  const rain=(()=>{
    const rng=random(739);
    return Array.from({length:94},()=>[rng()*W,rng()*560,113+180*rng(),8+23*rng()]);
  })();
  function location(c,t,alpha,home,drizzle) {
    still.night??=layer(W,H,night);
    c.globalAlpha=alpha;
    c.drawImage(still.night,0,0);
    still.train??=layer(510,210,g=>{
      g.filter='blur(3.8px)';
      g.drawImage(layer(510,210,train),0,0);
    });
    const arrive=1-Math.exp(-Math.max(0,t)/32);
    const size=.77+.27*arrive;
    c.globalAlpha=alpha*(.54+.07*arrive);
    c.drawImage(still.train,710-80*arrive-size*101,424-size*95,size*510,size*210);
    c.globalAlpha=alpha*(1-.80*home)*unit(drizzle);
    c.beginPath();
    for(const [u,v,s,len] of rain){
      const y=(v+t*s)%560;
      if (y<18 || y+len>=530) continue;
      const x=u-(y-265)*.177;
      c.moveTo(x,y);c.lineTo(x-.177*len,y+len);
    }
    c.strokeStyle='#ecfdff47';c.lineWidth=1.25;c.stroke();
  }
  window.drawPlatform=function drawPlatform(c,{t=0,light=0,station=0,warm=0,home=0,rain=1}={}) {
    c.save();
    const base=c.globalAlpha,scene=unit(station),pulse=unit(warm),end=unit(home),power=unit(light);
    if (scene<1) {
      still.day??=layer(W,H,daylight);
      c.drawImage(still.day,0,0);
      c.globalAlpha=base*.11;
      for(const [x,w] of [[222,50],[356,24],[494,105]]){
        c.save();c.transform(1,0,-390/900,1,x+sin(t*.065)*14,0);
        rect(c,'#fff',0,0,w,H);c.restore();
      }
    }
    if(scene) location(c,t,scene*base,end,rain);
    // Store light maps at stage resolution to avoid resampling them on
    // every film frame. Allocate on the first use of each lighting cue.
    if(power){
      c.globalAlpha=base*power;
      still.power??=layer(864,864,g=>{
        wash(g,412,463,441,395,'#ffe9b9ab','#ffce9d58','#ffca9300');
        wash(g,409,602,353,90,'#ffe1a4ce','#ffd5ac48','#ffd19300');
      });
      c.drawImage(still.power,0,0);
    }
    if(pulse){
      c.globalAlpha=base*pulse;
      still.pulse??=layer(W,H,g=>wash(g,1042,375,790,650,'#fff4dcc4','#ffdac5a6','#ffc6b600'));
      c.drawImage(still.pulse,0,0);
    }
    if(end){
      c.globalAlpha=base*end;
      still.end??=layer(W,H,g=>wash(g,782,397,1180,684,'#fff4d9da','#ffe2c49e','#ffc6b532'));
      c.drawImage(still.end,0,0);
    }
    c.restore();
  };
})();
