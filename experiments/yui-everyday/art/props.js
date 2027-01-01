'use strict';
// Physical props for the sea-trip story. Local coordinates are relative to
// each object's center. None of these drawings are controls or hit targets.
(() => {
  const clamp = n => Math.max(0, Math.min(1, Number(n)||0));
  const ease = n => clamp(n) ** 2 * (3 - 2*clamp(n));
  const paths = new Map();
  const boxes = {
    journey: {x:870,y:432.5,w:900,h:485},
    bag:     {x:451,y:470,w:680,h:500},
    clock:   {x:426,y:462,w:530,h:310}
  };
  // The stamped paper is part of the scenery, not one of the app's menus.
  // Keep its text local to this prop. The train time must stay behind Yui
  // until she has stepped aside, regardless of the width of the translation.
  const trip = {
    'zh-CN': {
      title:'去看海', headings:['事项','地点','时间'],
      rows:[['列车出发','南站 3 号站台'],['沿海散步','渔港栈道'],['等日落','白灯塔']],
      type:'"Microsoft YaHei UI","PingFang SC","Noto Sans CJK SC",sans-serif',
      titleType:'"KaiTi","Kaiti SC","STKaiti","Microsoft YaHei",serif'
    },
    'zh-TW': {
      title:'去看海', headings:['行程','地點','時間'],
      rows:[['列車出發','南站 3 號月台'],['海邊散步','漁港棧道'],['等日落','白色燈塔']],
      type:'"Microsoft JhengHei UI","PingFang TC","Noto Sans CJK TC",sans-serif',
      titleType:'"DFKai-SB","Kaiti TC","STKaiti","Microsoft JhengHei",serif',
      periods:['上午','下午']
    },
    ja: {
      title:'海を見に行こう', headings:['予定','場所','時刻'],
      rows:[['列車出発','南駅 3番のりば'],['海辺を散歩','漁港の遊歩道'],['夕日を見る','白い灯台']],
      type:'"Yu Gothic UI","Hiragino Kaku Gothic ProN","Meiryo","Noto Sans CJK JP",sans-serif',
      titleType:'"Yu Mincho","Hiragino Mincho ProN","Noto Serif CJK JP","Yu Gothic UI",serif'
    },
    ko: {
      title:'바다 보러 가자', headings:['일정','장소','시간'],
      rows:[['기차 출발','남역 3번 승강장'],['바닷가 산책','항구 산책로'],['노을 감상','하얀 등대']],
      type:'"Malgun Gothic","Apple SD Gothic Neo","Noto Sans CJK KR",sans-serif',
      periods:['오전','오후']
    },
    en: {
      title:'A day by the sea', headings:['Plan','Place','Time'],
      rows:[['Train departs','South Station\nPlatform 3'],['Seaside walk','Harbor boardwalk'],['Sunset','White lighthouse']],
      periods:['AM','PM'], suffix:true
    },
    es: {
      title:'¡Vamos al mar!', headings:['Plan','Lugar','Hora'],
      rows:[['Sale el tren','Estación Sur\nAndén 3'],['Paseo costero','Muelle pesquero'],['Puesta de sol','Faro blanco']]
    },
    pt: {
      title:'Um dia à beira-mar', headings:['Atividade','Local','Hora'],
      rows:[['Saída do trem','Estação Sul\nPlataforma 3'],['Caminhada\nà beira-mar','Cais do porto'],['Pôr do sol','Farol branco']]
    },
    ru: {
      title:'К морю!', headings:['Что','Где','Когда'],
      rows:[['Поезд отходит','Южный вокзал\nПлатформа 3'],['Прогулка\nу моря','Набережная'],['Закат','Белый маяк']]
    }
  };
  function language(value) {
    const tag=String(value || window.UI_LANG || 'zh-CN').toLowerCase().replaceAll('_','-');
    if (/^zh-(tw|hk|mo|hant)\b/.test(tag) || tag==='tw') return 'zh-TW';
    const short=tag.split('-')[0];
    return Object.hasOwn(trip,short)?short:'zh-CN';
  }
  const two = n => String(n).padStart(2,'0');
  const localHour = (words,h) => words.periods ? h%12 || 12 : h;
  function printedTime(words,hour,minute) {
    if (!words.periods) return two(hour)+':'+two(minute);
    const part=words.periods[+(hour>=12)];
    const value=localHour(words,hour)+':'+two(minute);
    return words.suffix ? value+' '+part : part+' '+value;
  }
  const schedule=[[9,40],[13,30],[18,0]];

  function draw(c, kind, options={}) {
    const box=boxes[kind];
    if (!box) return;
    const {x=box.x,y=box.y,scale=1,t=0,progress=0,seconds=10}=options;
    if (!(scale>0)) return;
    const {sin,cos,PI}=Math;
    const lang=language(options.locale), words=trip[lang];
    const face=words.type || '"Segoe UI","Arial",sans-serif';
    const num='"Arial","Helvetica Neue","Microsoft YaHei",sans-serif';
    const ink='#294863',sea='#317f91',red='#cf6358',white='#fffdf5';
    function g(x1,y1,x2,y2,...colors) {
      const brush=c.createLinearGradient(x1,y1,x2,y2);
      colors.forEach((p,i)=>brush.addColorStop(i/(colors.length-1),p));
      return brush;
    }
    function paint(p,f,s,w) {
      if(f){ c.fillStyle=f;c.fill(p); }
      if(s){ c.strokeStyle=s;c.lineWidth=w || 1.8;c.stroke(p); }
    }
    function path(d,f,s,w) {
      if (!paths.has(d)) paths.set(d,new Path2D(d));
      paint(paths.get(d),f,s,w);
    }
    const line=(d,s,w)=>path(d,null,s,w);
    function rect(x,y,w,h,r,f,s,l) {
      const p=new Path2D();p.roundRect(x,y,w,h,r);
      paint(p,f,s,l);return p;
    }
    function oval(x,y,rx,ry,f,s,l,angle=0) {
      const p=new Path2D();p.ellipse(x,y,rx,ry,angle,0,PI*2);paint(p,f,s,l);
    }
    function label(str,x,y,size,color=ink,font=face,weight=600) {
      c.textAlign='center';c.textBaseline='middle';
      c.font=weight+' '+size+'px '+font;c.fillStyle=color;c.fillText(str,x,y);
    }
    // Fit the measured ink in the physical box. Names can have two printed
    // lines, but a time is always on one line and on the same column center.
    function fit(str,x,y,size,maxWidth,maxHeight,color=ink,font=face,weight=600,alignLeft=false) {
      c.save();
      c.textAlign='center';c.textBaseline='alphabetic';
      const parts=str.split('\n');
      const lineHeight=1.18;
      c.font=weight+' '+size+'px '+font;
      function metrics(s) {
        const m=c.measureText(s);
        return {w:Math.max(m.width,m.actualBoundingBoxLeft+m.actualBoundingBoxRight),
          center:(m.actualBoundingBoxAscent-m.actualBoundingBoxDescent)/2,
          h:m.actualBoundingBoxAscent+m.actualBoundingBoxDescent};
      }
      const raw=parts.map(metrics);
      const ratio=Math.min(1,maxWidth/Math.max(1,...raw.map(m=>m.w)),
        maxHeight/(Math.max(1,...raw.map(m=>m.h))+(parts.length-1)*size*lineHeight));
      size=Math.floor(size*ratio*4)/4;
      c.font=weight+' '+size+'px '+font;c.fillStyle=color;
      const lines=parts.map(metrics), w=Math.max(...lines.map(m=>m.w));
      const mid=alignLeft ? x+w/2 : x;
      parts.forEach((s,i)=>c.fillText(s,mid,y+(i-(parts.length-1)/2)*size*lineHeight+lines[i].center));
      c.restore();
      return w;
    }
    function at(x,y,angle,s,fn) {
      c.save();c.translate(x,y);c.rotate(angle);c.scale(s,s);fn();c.restore();
    }
    function shade(dx,dy,blur,tint,fn) {
      c.save();
      const m=c.getTransform(), k=Math.hypot(m.a,m.b);
      c.shadowColor=tint;c.shadowOffsetX=dx*k;c.shadowOffsetY=dy*k;c.shadowBlur=blur*k;
      fn();c.restore();
    }
    function gull(x,y,k,angle=0) {
      at(x,y,angle,k,()=>path('M-28 0Q-11 -4 0 7Q11 -8 29 -8Q12 -4 1 14Q-9 4 -28 0Z',ink));
    }
    function coast(x,y,s) {
      at(x,y,0,s,()=>{
        oval(0,0,42,42,'#f9e9bd','#fffef4',5);
        c.save();const p=new Path2D();p.arc(0,0,41,0,PI*2);c.clip(p);
        oval(11,-8,15,15,'#f78b6c');
        path('M-45 13 Q-12 -9 6 2T49 3V49H-45Z','#78c5c8');
        path('M-44 17 Q-23 6 6 15T49 10V49H-44Z','#327e96');
        line('M-28 26q11 -6 24 -2t29 -1M-6 31l16 1M8 10l13 1M8 4h7',white,2);
        gull(-15,-18,.5,-.12);c.restore();
        oval(0,0,42,42,null,'#526c85',1.6);
      });
    }
    function tape(x,y,angle,color) {
      at(x,y,angle,1,()=>{
        path('M-69 -16H67L64 -10L68 -5L65 0L68 6L65 11L68 17H-68L-65 12L-69 6L-66 2L-69 -5L-65 -11Z',color);
        for(let i=-57;i<=59;i+=15)at(i,0,0,1,()=>line('M-7 16L7 -16','#ffffff60',5));
      });
    }
    function tripIcon(row) {
      if(row===0){
        rect(-15,-18,30,32,7,'#e9f6f7',ink,2.4);
        rect(-11,-13,22,13,3,'#6aaab8');
        line('M0 -13V0M-8 14L-13 19M8 14L13 19',ink,2);
        oval(-8,7,2.5,2.5,red);oval(8,7,2.5,2.5,red);
      } else if(row===1){
        path('M-19 5L20 5L12 14H-12Z','#ef9f79',ink,2);
        path('M0 3L0 -19L15 1Z','#e4f7f4',ink,2);
        path('M-5 -10L-6 1H-15Z','#6cbcbf',ink,1.8);
        line('M-18 18q6 -4 12 0t12 0t12 0',sea,2);
      } else {
        path('M-14 6 A14 14 0 0 1 14 6Z','#ffb472','#c57952',1.7);
        line('M-20 7H20M-12 13H12M-6 18H6',sea,2.3);
        line('M-1 -13V-19M-14 -7L-19 -12M14 -7L19 -12','#d99845',2.5);
      }
    }
    function journey() {
      c.rotate(-.009);
      shade(0,10,26,'#34516b29',()=>rect(-442,-231,884,466,6,'#e1d9c5','#d3c8b4',1));
      rect(-443,-234,886,466,5,'#e9e3d2','#e1daca',1);
      rect(-444,-236,888,465,5,g(-385,-230,188,246,'#fffdf6','#fffef8','#fff7e2'),'#dfd6c0',1.35);
      // A punched paper edge, striped washi, and a printed sea vignette.
      for(let i=0;i<11;i++) {
        const y=-202+i*40;
        oval(-423,y,5.2,5.4,'#ebe4d5');
        oval(-423,y+1.1,4.6,4.7,'#ced9d9');
      }
      tape(-300,-221,-.047,'#8dcbd7be');
      tape(274,-220,.061,'#ffcb85e0');
      const titleFace=words.titleType || (lang==='ko'?face:'Georgia,"Times New Roman",serif');
      const titleWidth=fit(words.title,-378,-175,60,346,58,'#274765',titleFace,700,true);
      c.save();
      c.globalCompositeOperation='source-over';
      c.translate(-388,-143);
      c.scale((titleWidth+18)/210,1);
      path('M0 -3Q87 -10 207 -9L199 -4L211 1Q103 5 -1 5Z','#ffce4280');
      c.restore();
      gull(-378+titleWidth+47,-186,.82,-.18);
      gull(-378+titleWidth+86,-166,.55,.09);
      oval(290,-170,37,37,'#ffb183');
      path('M29 -129Q90 -149 139 -141Q228 -155 296 -140Q362 -157 408 -156V-128Z','#bde0d9');
      path('M-37 -125Q25 -145 124 -131C176 -126 190 -143 222 -143C270 -142 285 -132 313 -135Q368 -150 408 -141V-124Z','#7fc3c7');
      line('M141 -132L179 -134M273 -137L305 -134M287 -130L314 -132M360 -139H392',white,2.2);
      path('M317 -135Q349 -158 363 -153Q378 -163 408 -164V-129Z','#668b91');
      at(357,-155,0,1,()=>{
        path('M-13 4L-8 -31L8 -31L13 4Z',white,'#3e667b',1.6);
        path('M-10 -21L9 -28L10 -18L-11 -10Z',red);
        rect(-8,-44,16,12,1,'#ffe8a3','#3e6b7c',1.5);
        path('M-12 -44L0 -53L12 -44Z',red,ink,1.4);
        line('M-12 -31H12M0 -53V-58',ink,2.3);
        rect(-3,-7,6,10,2,ink);
      });
      gull(199,-168,.52,.04);gull(245,-194,.65,-.1);
      rect(-398,-124,806,55,0,'#d7ede8');
      line('M-398 -124H408M-398 -69H408M-398 174H408','#75a6a5',2);
      c.save();c.setLineDash([3,6]);
      line('M-398 12H408 M-398 93H408','#a7bfbd',1.6);c.restore();
      line('M-105 -124V174 M161 -124V174','#b0c9c6',1.6);
      const whenX=words.periods ? 265 : 284;
      words.headings.forEach((s,i)=>fit(s,[-252,28,whenX][i],-96,27,200,40,'#2c6571'));
      words.rows.forEach(([act,place],i)=>{
        const yy=-27+i*81;
        at(-355,yy,0,1,()=>tripIcon(i));
        fit(act,-224,yy,34,201,62);
        fit(place,28,yy,30,232,62,'#455975',face,500);
        // A leading day period must not let the minute digits peek out on
        // the right. All eight readings end within 338 units of center.
        fit(printedTime(words,...schedule[i]),whenX,yy,42,words.periods?146:108,54,
          i===0?'#b54a43':ink,words.periods&&!words.suffix?face:num,700);
      });
      at(whenX,-5,0,words.periods?1.16:1,()=>line('M-67 3 Q-2 -2 67 -1','#ee9478',3.3));
      line('M-391 198Q-379 188 -367 198T-343 198T-319 198T-295 198','#8bc1c8',3);
      // Dog-eared corner.
      path('M399 231 L445 185V232Z','#e8dfc9');
      path('M397 229 Q406 196 444 184L418 217Z','#e4cda2a0');
      path('M398 229 Q410 200 403 189 Q426 194 444 183Z',g(405,187,432,219,'#f6e7c8','#fffef4'),'#e2ceaa',1);
    }

    function chargingCable() {
      c.save(); c.rotate(-.29);
      const cord=g(-52,-30,49,42,'#fefaf0','#f3e2cf','#fffdf9');
      for(const [x,y,w,h] of [[-2,3,57,41],[0,3,49,35],[2,4,41,29]]) {
        oval(x,y,w,h,null,'#435465',10);
        oval(x,y-1,w,h,null,cord,6.7);
        oval(x,y-2,w+1,h,null,'#ffffff',1.1);
      }
      line('M-52 20Q-67 11 -64 -27Q-62 -41 -57 -49 M53 20Q65 5 65 -31','#344960',11);
      line('M-52 20Q-67 11 -64 -27Q-62 -41 -57 -49 M53 20Q65 5 65 -31',white,6.7);
      rect(-13,19,27,35,5,'#dc866a','#865751',1.55);
      rect(-11,20,23,13,4,'#ffb794');oval(0,27,3.2,3.2,white);
      at(-56,-53,.27,1,()=>{
        rect(-9,-21,18,17,2,'#a5b6c3',ink);
        rect(-5,-17,3,5,.5,ink);rect(2,-17,3,5,.5,ink);
        rect(-13,-8,26,29,4,g(-13,0,10,0,'#dae0e2',white,'#d4dee6'),ink,2);
        line('M0 14V0 M0 8L-6 3 M0 11L6 5','#5f7d8a',1.7);
      });
      at(65,-33,.03,1,()=>{
        rect(-6,-21,12,16,4,'#a6b7c6',ink);
        rect(-10,-12,20,27,5,g(-10,4,5,4,'#bad1d5',white,'#ddd8c9'),ink,2);
      });
      c.restore();
    }
    function phones() {
      const band='M-75 20C-99 -112 99 -112 75 20';
      const plush=g(0,-83,0,-9,'#365584','#324665','#1f334c');
      line(band,'#283e5c',28);
      line(band,g(-74,-53,78,-19,'#477cb8','#addefd','#5a88bd'),20);
      line('M-77 -12C-63 -96 61 -98 77 -14','#dbf3ff',4.5);
      line('M-66 -35C-44 -73 46 -74 66 -35',plush,12);
      for(const side of [-1,1]){
        c.save();c.scale(side,1);
        line('M71 -34L75 13','#334266',22);
        line('M71 -31L75 13','#97bad6',16);
        line('M68 -30L72 13','#edf6fb',5);
        at(65,30,.19,1,()=>{
          rect(-27,-33,47,88,19,plush,'#243954',3.2);
          rect(-21,-31,33,83,14,'#476688','#6082a2',1.4);
          rect(-13,-36,44,89,19,g(-10,-47,37,60,'#effaff','#b4ddf8','#709fda'),'#2a4f74',2.8);
          rect(6,-25,22,67,11,'#77acdf','#5481af',1.8);
          line('M-5 23V-16Q-3 -30 7 -29','#ebfaff',4.9);
          rect(10,-10,20,31,9,'#f7e6b1','#647794',1.8);
          path('M20 -5 L23 2 L28 6 L23 10 L20 16 L17 10 L12 6 L17 2Z','#f8fcf6');
        });
        c.restore();
      }
    }
    function bag() {
      const u=clamp(progress), along=ease(u);
      const rim='#795245', seam='#914f34', straw='#f7c370';
      oval(-98,187,225,24,'#405b7d12');oval(-100,183,194,18,'#223a4b18');
      // Lid, piped lining, and a woven inside pocket.
      at(-96,-9,.016,1,()=>{
        rect(-76,-210,152,46,16,null,rim,13);
        rect(-76,-210,152,46,16,null,'#c08762',6);
        rect(-193,-187,386,211,31,'#ab633b',rim,3.4);
        rect(-195,-196,390,210,31,g(0,-195,0,-14,'#f9dc9d',straw,'#e59859'),rim,3.2);
        rect(-179,-180,358,177,22,'#eed9b2','#a56d47',2.5);
        const p=rect(-172,-173,344,165,20,g(0,-164,0,-24,'#68a7ae','#a6d1c9','#eff3d7'),ink,1.6);
        c.save();c.clip(p);
        for(let i=-185;i<180;i+=21)at(i,-168,0,1,()=>line('M0 0V180','#ffffff46',8));
        // A folded travel schedule in the pocket echoes day nine.
        at(-65,-108,-.11,1,()=>{
          rect(-78,-47,156,95,4,'#fff2d9','#b79071',1.4);
          // A miniature linocut. The sun, lighthouse and birds rhyme with
          // the itinerary, even when the card is too small for words.
          rect(-69,-39,138,68,1,g(-38,-38,25,24,'#dbf4ee','#ffedb3'));
          oval(-24,-16,15,15,'#ff9568');
          path('M-69 -5Q-45 -12 -15 -7T33 -7Q53 -12 69 -17V26H-69Z','#62bbc2');
          path('M-69 0Q-52 -6 -16 2T32 1Q55 -7 69 0V27H-69Z','#327e96');
          path('M19 0Q33 -12 43 -11L69 -16V-4L50 1Z','#32666b');
          path('M39 -11L41 -29H48L50 -12Z',white,ink,1);
          path('M40 -20L49 -24V-19L40 -15Z',red);
          path('M37 -28L44 -35L51 -28Z',red,ink,1);
          line('M-47 -6L-19 -5M-35 -1L-9 2M-52 11Q-36 5 -18 11T18 12M14 3H29',white,2);
          gull(10,-24,.44,-.08);gull(24,-19,.23,.05);
        });
        path('M-179 -87 Q-51 -67 51 -80 Q119 -90 178 -96V3H-180Z','#75a8ab','#315e6a',2);
        line('M-179 -85 Q-51 -65 51 -78 Q119 -88 178 -94','#dbfae4',7);
        c.setLineDash([4,5]);line('M-171 -74Q0 -48 170 -81','#efeed4',1.35);c.restore();
        at(83,-88,.16,1.42,()=>coast(0,0,.81));
        for(const k of [-1,1]) {
          at(k*133,-7,0,1,()=>{
            rect(-14,-20,28,39,4,'#967255','#694a47',2);
            rect(-12,-15,24,17,4,'#f8c97e',rim,2.1);
            oval(0,-7,3,3,rim);
          });
        }
      });
      // A shallow open case, front lip and wheels.
      const rimPath='M-289 -36Q-285 -48 -265 -46 H73 Q91 -46 96 -31 L129 93 Q133 122 100 128 H-298 Q-326 126 -322 96Z';
      for(const x of [-268,76]) {
        rect(x-18,156,36,37,11,'#42536a','#283d52',3);
        rect(x+3,165,7,24,3,'#84919b');
      }
      path('M-321 101L-313 156Q-309 177 -288 181H103Q126 175 128 158L130 104Z',g(-8,123,-8,180,straw,'#ec9a52','#e58848'),rim,3.5);
      path(rimPath,'#ebb76b',rim,3.7);
      path('M-282 -20Q-280 -35 -263 -33H72 Q86 -33 87 -18 L116 91 Q116 113 99 114 H-289Q-311 113 -306 93Z','#628383','#b47a48',2.4);
      path('M-271 -7Q-271 -18 -257 -18H61 Q74 -18 77 -6L107 93Q108 101 96 103H-288Q-299 102 -295 92Z','#abc9bb','#527973',1.6);
      at(-194,37,-.015,1,()=>{
        rect(-91,-51,181,111,18,'#6d99ae','#37566a',1.6);
        rect(-89,-57,180,106,16,g(-50,-56,0,40,'#f7f5e3','#d5ebea','#aaceda'),'#548593',1.8);
        line('M-75 -47H45M-77 34H77','#8cc0d0',5);
        line('M-77 40H74',white,2);
      });
      at(-3,43,.04,1,()=>{
        rect(-91,-59,178,114,20,'#84aaa5','#598e90',2);
        rect(-91,-67,175,110,18,g(0,-60,0,41,'#cee9d9','#91cbbb','#7ebbb9'),'#558b86',1.7);
        line('M-67 -52Q-85 -36 -79 -25M66 -47L69 -29 M-77 35H63','#e2f3e2',3.5);
      });
      at(-198,47,0,.97,chargingCable);
      for(const x of [-256,60]){
        rect(x-13,126,26,55,2,'#c47749',seam,2);
        rect(x-16,128,32,23,4,'#efb270','#875336',2);
        oval(x,141,4,4,white,'#956746',1.3);
      }
      rect(-159,135,126,24,8,'#975133',seam,2);
      rect(-143,137,94,15,5,'#f8bd76');
      line('M-151 142V158Q-149 165 -136 165H-54 Q-41 165 -41 158V142',rim,11);
      line('M-151 142V158Q-149 165 -136 165H-54 Q-41 165 -41 158V142','#c58961',5);
      line('M-299 128H-279M-229 128H-164M-28 128H38M77 128H104','#ffeeb0',2.8);
      // The ear cups settle into the right-hand packing well.
      const arc=4*along*(1-along), bob=sin(t*3.6)*(1-along);
      const x=223-224*along, y=96-66*along-178*arc+2*bob;
      const size=1-.18*along+.045*arc;
      c.save(); c.globalAlpha*=1-along;
      oval(222,182,98,16,'#213e5a14');c.restore();
      const landing=u>.80 ? sin((u-.8)*PI*10)*5*(1-u)/.2 : 0;
      at(x,y+landing,.2-.27*along-.33*arc+.019*bob,size,phones);
    }

    function clock() {
      const remaining=Math.min(10,Math.max(0,Number(seconds)||0));
      const until=Math.ceil(remaining-1e-7);
      const atHour=until===0;
      const digits=secs=>[localHour(words,Math.floor(secs/3600)),Math.floor(secs/60)%60,secs%60].map(two);
      const now=digits(18*3600-until), next=digits(18*3600-Math.max(0,until-1));
      // A fractional countdown supplies the actual second boundary. With
      // whole ticks the face still always reads the time passed by its caller.
      const flip=!Number.isInteger(remaining) ? ease((until-remaining-.81)/.19) : 0;
      oval(0,135,252,15,'#2b4b6d19');
      rect(-239,100,476,37,11,'#637e99',ink,2.5);
      rect(-251,92,502,36,13,g(0,96,0,134,'#91b6da','#d5e7ef','#91b6da'),'#577695',2.3);
      rect(-247,-114,494,234,22,g(-190,-118,181,126,'#e3edff','#c6dff0','#9eb7d9'),'#456383',3);
      rect(-242,-110,484,221,18,null,'#f8fbff',2.6);
      for(let i=0;i<4;i++)rect(-229-i,-109-i,458+i*2,205,10,'#e5e1dc','#adc1d4',1.45);
      rect(-234,-119,468,206,11,g(0,-119,0,88,'#fff6e6','#fffdfa','#f5ecdb'),'#607c97',1.9);
      path('M-234 -109Q-234 -119 -224 -119H224Q234 -119 234 -109V-61H-234Z',g(-118,-112,193,-67,'#4b6e96','#587fa8','#497298'));
      // Wire-bound stationery, with a repeating sea motif.
      for(const x of [-197,-155,-113,113,155,197]){
        oval(x,-96,8.6,9,'#223f60','#8eb4db',1.4);
        at(x,-97,0,1,()=>{
          line('M0 0V-25C0 -40 14 -46 20 -33L21 -26','#233d5a',9.5);
          line('M0 0V-25C0 -40 14 -46 20 -33L21 -26','#b6d4ec',5.3);
          line('M-1 -5V-24Q0 -32 6 -36','#fffdfb',2);
        });
      }
      // The original calendar strip has space for a local day period.
      // In a 24-hour locale the little print is entirely pictorial.
      const sunX=words.periods?-48:0;
      at(sunX,-89,0,1,()=>{
        path('M-19 1A19 19 0 0 1 19 1Z','#ffcf88');
        line('M-29 4Q-20 0 -12 4T4 4T20 4L28 2M-21 11Q-15 8 -7 11T8 11T21 10',white,2.8);
        line('M-25 -9L-30 -12M25 -9L30 -12M-17 -17L-20 -21M17 -17L20 -21','#ffe4b8',2.3);
      });
      if (words.periods) {
        fit(words.periods[1],28,-89,28,77,37,white,face,700);
      } else {
        line('M-83 -86H-47 M47 -86H83','#ffe6bc',2.1);
      }
      for(const x of [-153,0,153]){
        rect(x-63,-42,126,111,7,'#d0c7bd','#c6b6a4',1.5);
        rect(x-63,-46,126,111,7,g(0,-48,0,63,'#f3f0ea','#ffffff','#fdf8f3'),'#c2c9d0',1.4);
      }
      for(const x of [-76.5,76.5])for(const y of [-8,23])oval(x,y,5.8,5.8,ink);
      for(let i=0;i<3;i++){
        at((i-1)*153,9,0,1,()=>{
          const primary=i===2?red:ink;
          const digitsAt=(d,color=primary)=>label(d,0,-1,90,color,num,700);
          const changing=flip>0 && now[i]!==next[i];
          digitsAt(now[i]);
          if(changing){
            // Fold the top half up to the seam, then the next lower half
            // down. Never crossfade two overlapping glyphs.
            c.save();c.beginPath(); c.rect(-62,-54,124,54);c.clip();
            c.fillStyle='#f5f4ee';c.fillRect(-62,-54,124,54);
            digitsAt(next[i]);c.restore();
            const height=Math.abs(cos(PI*flip));
            if(height>.01){
              c.save(); c.scale(1,height);
              const lower=flip>.5, y=lower?0:-54;
              c.beginPath();c.rect(-62,y,124,54);c.clip();
              c.fillStyle='#fffaf4';c.fillRect(-62,y,124,54);
              digitsAt(lower?next[i]:now[i]);
              c.fillStyle='rgba(68,78,107,'+(.28*(1-height))+')';c.fillRect(-62,y,124,54);
              c.restore();
            }
          }
          line('M-62 0H62','#c7c4bf',1.35);
          rect(-62,-5,4,10,1.8,'#8699ac');rect(58,-5,4,10,1.8,'#8699ac');
        });
      }
      line('M-33 101q8 -5 16 0t16 0t16 0t16 0','#5e8da3',2.5);
      if(atHour) {
        at(228,-84,.2,1+.03*sin(t*5),()=>{
          line('M7 -11L17 -30M18 -4L32 -16M20 7L34 5','#fff5ce',8);
          line('M7 -11L17 -30M18 -4L32 -16M20 7L34 5','#df8660',4.1);
        });
      }
    }
    c.save();
    c.translate(x,y); c.scale(scale,scale);
    c.lineCap=c.lineJoin='round';
    if(kind==='journey') journey();
    if(kind==='bag') bag();
    if(kind==='clock') clock();
    c.restore();
  }
  window.DayThings={draw,label:lang=>trip[language(lang)].title};
})();
