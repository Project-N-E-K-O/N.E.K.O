'use strict';

// Capture after drawing both participants but before the camera corners,
// flash, instructional overlays, or demonstration pointer are painted.
window.createWeekAlbum = async function createWeekAlbum() {
  const rect = Object.freeze({ x:270, y:192, w:1060, h:596 });
  const W = 2304, H = 1536;
  const ink = '#345776';
  const pen = printCopy.lang.startsWith('zh')
    ? '"KaiTi","Kaiti SC",STKaiti,"DFKai-SB","LXGW WenKai","Microsoft JhengHei",sans-serif'
    : printCopy.lang==='ja' ? '"Yu Mincho","Hiragino Mincho ProN",Meiryo,serif'
    : printCopy.lang==='ko' ? '"Malgun Gothic","Apple SD Gothic Neo",sans-serif'
    : '"Segoe Print","Comic Sans MS",Georgia,serif';
  const segmenter = typeof Intl.Segmenter === 'function'
    ? new Intl.Segmenter(printCopy.lang, {granularity:'grapheme'}) : null;
  const letters = text => segmenter ? Array.from(segmenter.segment(text),v=>v.segment) : Array.from(text);
  const clamp = n => Math.min(1,Math.max(0,n));
  const smooth = t => clamp(t) ** 2 * (3 - 2 * clamp(t));

  // A single frozen print. The editable sentence belongs to the current
  // lesson and is never stored in this object or drawn into this canvas.
  let print = null;

  function blank() {
    const c = document.createElement('canvas');
    c.width=W;
    c.height=H;
    return c;
  }

  function caption(value) {
    if (typeof value !== 'string') return '';
    const clean = value.trim().split(/[\r\n\u2028\u2029]/,1)[0]
      .replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g,'')
      .replace(/\s+/g,' ').trim();
    return clean;
  }

  function path(c, d, stroke, width, fill) {
    const p = new Path2D(d);
    if (fill) { c.fillStyle = fill; c.fill(p); }
    if (stroke) { c.strokeStyle = stroke; c.lineWidth = width; c.stroke(p); }
  }

  // Two quick pen portraits leave the rest of the margin free for a line.
  function pair(c) {
    c.save();
    c.translate(97,1403);
    c.rotate(-.047);
    c.lineCap = c.lineJoin = 'round';
    const line = '#567898';
    path(c,'M1 11 Q-2 -2 6 -19 L7 -45 Q8 -51 14 -47 L34 -30 Q46 -34 59 -29 L82 -45 Q88 -48 86 -39 L85 -18 Q95 11 79 23 Q64 36 36 33 Q7 33 1 11Z',line,5.3,'#f2f9ff');
    path(c,'M19 0 Q23 -9 29 0 M57 0 Q63 -9 68 0 M34 12 Q39 18 44 11 Q47 18 52 13',line,4.3);
    path(c,'M13 10l7 -1 M68 8l7 -1','#f3a5a5',6);
    path(c,'M106 2 C105 -20 122 -33 145 -34 C173 -35 194 -22 193 3 Q190 40 148 38 Q107 38 106 2Z',line,5.3,'#fff5e9');
    path(c,'M115 -17 Q130 -18 141 -28 Q141 -20 152 -17 Q151 -23 154 -26 M149 -36 Q147 -50 133 -45 M147 -37 Q155 -51 165 -48',line,4.7);
    path(c,'M124 2 Q129 -5 134 3 M165 2 Q169 -5 175 2 M141 13 Q148 24 157 12',line,4.3);
    path(c,'M118 11l7 -1 M176 10l6 -1','#f3a5a5',6);
    path(c,'M94 -55 Q79 -70 88 -77 Q96 -83 101 -74 C108 -85 122 -76 112 -65 L100 -54Z',null,0,'#f18da0');
    c.restore();
  }

  function signature(c) {
    c.save();
    c.translate(1845,1405);
    c.rotate(-.055);
    c.lineCap = c.lineJoin = 'round';
    c.fillStyle = c.strokeStyle = ink;
    c.font = '82px ' + pen;
    c.textBaseline = 'middle';
    c.textAlign = 'left';
    const signature = letters(printCopy.name);
    const widths = signature.map(ch=>c.measureText(ch).width);
    const factor = Math.min(1,235 / Math.max(1,widths.reduce((a,b)=>a+b,0)));
    let offset=0;
    for (const [i,ch] of signature.entries()) {
      c.save();
      c.translate(offset,[3,-2,1][i%3]);
      c.scale(factor,factor);
      c.rotate([-.04,.019,-.013][i%3]);
      c.lineWidth = 1.4;
      c.strokeText(ch,0,0);
      c.fillText(ch,0,0);
      c.restore();
      offset+=widths[i]*factor;
    }
    path(c,'M5 52 Q122 40 266 48 Q188 53 147 62', '#80a5be',3.7);
    path(c,'M286 23 C268 10 235 -16 252 -32 C264 -43 281 -29 284 -17 C292 -43 318 -48 319 -26 Q319 -10 288 23Z','#d76584',5,'#ffb1be');
    path(c,'M261 -23 Q263 -28 269 -23','#fff5ee',4);
    c.restore();
  }

  function makePrint(source, fromPrint=false) {
    const sw = source?.naturalWidth || source?.width;
    const sh = source?.naturalHeight || source?.height;
    if (!(sw>0 && sh>0) || Math.abs(sw/sh - (fromPrint?W/H:1600/900))>.004)
      throw new RangeError(printCopy.error);
    const next=blank();
    const c=next.getContext('2d');
    const paper=c.createLinearGradient(0,0,W,H);
    paper.addColorStop(0,'#fffdf8');
    paper.addColorStop(.6,'#fffefb');
    paper.addColorStop(1,'#fffaf3');
    c.fillStyle=paper;
    c.fillRect(0,0,W,H);
    const x=92, y=84, w=2*rect.w, h=2*rect.h;
    const sky=c.createLinearGradient(x,y,x+w,y+h);
    sky.addColorStop(0,'#e4f4ff');
    sky.addColorStop(.53,'#f8fbff');
    sky.addColorStop(1,'#fff2e5');
    c.fillStyle=sky;
    c.fillRect(x,y,w,h);
    c.imageSmoothingEnabled=true;
    c.imageSmoothingQuality='high';
    const sx=sw/1600, sy=sh/900;
    if (fromPrint) {
      // Reuse only the photograph inside the old paper border. No old
      // lettering is copied and no substitute portrait is ever supplied.
      c.drawImage(source,x*sw/W,y*sh/H,w*sw/W,h*sh/H,x,y,w,h);
    } else c.drawImage(source,rect.x*sx,rect.y*sy,rect.w*sx,rect.h*sy,x,y,w,h);
    c.strokeStyle='rgba(58,84,111,.15)';
    c.lineWidth=2;
    c.strokeRect(x-1,y-1,w+2,h+2);
    pair(c);
    signature(c);
    return next;
  }

  function capture(source) {
    print=makePrint(source);
  }

  function reprint(source,option='A') {
    const next=makePrint(source,true);
    inscribe(next.getContext('2d'), option==='B'?printCopy.captionB:printCopy.captionA);
    return next;
  }

  // Both captions are fixed for a given language. Measure line breaks only
  // once, even though the animated print is painted on every frame.
  const captions = new Map();
  const limit=1370;
  function fitCaption(c,text) {
    if(captions.has(text))return captions.get(text);
    c.font='82px '+pen;
    const layout = rows => Math.max(...rows.map(row=>c.measureText(row).width));
    const chars=letters(text);
    let rows=[text];
    if(layout(rows)>limit*1.16) {
      const byWord=/\s/u.test(text);
      let best=Infinity;
      for(let k=1;k<chars.length;k++) {
        if(byWord && !/\s/u.test(chars[k]))continue;
        if(!byWord && /[。、，！？…]/u.test(chars[k]))continue;
        const pair=[chars.slice(0,k).join('').trim(),chars.slice(k).join('').trim()];
        const widest=layout(pair);
        if(widest<best){best=widest;rows=pair;}
      }
    }
    const base=rows.length===2?71:82;
    const size=Math.min(base,82*limit/Math.max(1,layout(rows)));
    const result={rows,size};
    if(text===printCopy.captionA||text===printCopy.captionB)captions.set(text,result);
    return result;
  }

  function inscribe(c, line) {
    const text=caption(line);
    if (!text) return;
    c.save();
    // Combining marks and tall emoji must stay inside the writing strip.
    c.beginPath();
    c.rect(319,1290,1460,226);
    c.clip();
    c.textBaseline='middle';
    c.textAlign='center';
    c.lineCap=c.lineJoin='round';
    c.translate(1049,1402);
    const {rows,size}=fitCaption(c,text);
    c.font=size+'px '+pen;
    for(const [i,row] of rows.entries()){
      c.save();
      c.translate(0,rows.length===1?0:(i-.5)*90);
      const half=Math.min(limit,c.measureText(row).width)/2+12;
      c.fillStyle='#d7edf6';
      c.beginPath();
      c.moveTo(-half,26);
      c.quadraticCurveTo(-half*.35,14,half,23);
      c.lineTo(half-5,32);
      c.lineTo(half+4,39);
      c.quadraticCurveTo(half*.3,32,-half,43);
      c.closePath();
      c.fill();
      c.fillStyle=ink;
      c.fillText(row,0,0,limit);
      c.restore();
    }
    c.restore();
  }

  // Render both the stage preview and the PNG with identical print geometry.
  // No changes to the caller's canvas style or to the frozen print survive.
  function paint(c, line) {
    c.drawImage(print,0,0);
    inscribe(c,line);
  }

  function draw(c,t,opts={}) {
    if (!print) return;
    const age=opts.age ?? t ?? 1;
    const opacity=clamp(opts.alpha ?? 1)*smooth(age/.22);
    if (!(opacity>0)) return;
    const entering=1-smooth(age/.52);
    const width=(opts.width ?? 884)*(opts.scale ?? 1)*(1-.062*entering);
    if (!(width>0)) return;
    c.save();
    c.globalAlpha *= opacity;
    c.translate(opts.x ?? 800,(opts.y ?? 494)+entering*8);
    c.rotate((opts.angle ?? -.008)+.036*entering);
    c.scale(width/W,width/W);
    c.translate(-W/2,-H/2);
    c.save();
    c.fillStyle='#fffdf9';
    c.shadowColor='rgba(35,71,100,.27)';
    c.shadowOffsetY=width*.016;
    c.shadowBlur=width*.047;
    c.fillRect(0,0,W,H);
    c.restore();
    c.imageSmoothingEnabled=true;
    c.imageSmoothingQuality='high';
    paint(c,opts.line);
    c.strokeStyle='rgba(94,119,145,.22)';
    c.lineWidth=W/width;
    c.strokeRect(0,0,W,H);
    c.restore();
  }

  function exportPhoto(opts={}) {
    if (!print) return null;
    const out=blank();
    paint(out.getContext('2d'),opts.line);
    return out;
  }

  return {rect,caption,capture,draw,reprint,exportPhoto,hasPhoto:()=>print!==null,clear(){print=null;}};
};
