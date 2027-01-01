'use strict';

const fs = require('node:fs');
const album = require('../../../album.cjs');
const words = require('../objects/words.cjs');
const original = process.env.YUI_PHOTO_PRINT || require('node:path').join(
  require('../../../../yui-everyday/paths.cjs').home, 'original','bounce','合照.png'
);

// Compile the actual day-seven print into the offline scene. No file access
// or avatar generation on the page, even on a second playback.
module.exports = function souvenir() {
  const data = 'data:image/png;base64,' + fs.readFileSync(original, 'base64');
  const content = JSON.stringify(words).replace(/</g,'\\u003c');
  return album() + '<script>\n(' + install.toString() + ')(' + JSON.stringify(data) + ',' + content + ');\n</script>\n';
};

function install(data, words) {
  'use strict';
  window.Week2Words = Object.freeze(words);
  const {lang,name,sample}=words;
  const W = 640, H = W * 2 / 3;
  const ink = '#345776';
  const clamp = v => Math.min(1, Math.max(0, Number(v) || 0));
  const photo = new Image();
  photo.src = data;

  function canvas(w, h) {
    const out = document.createElement('canvas');
    out.width = w;
    out.height = h;
    return out;
  }
  const stationery = canvas(1920, 1280);
  const written = canvas(1920, 1280);
  const prefilter = canvas(1280, 854);
  const turn = canvas(1280, 1080);
  let cachedName = -1, front;

  function mark(c, d, color, width, fill) {
    const p = new Path2D(d);
    if (fill) { c.fillStyle = fill; c.fill(p); }
    c.lineWidth = width;
    c.strokeStyle = color;
    c.stroke(p);
  }

  // Fit each signature to the same physical underline. The right-hand name
  // is revealed one character at a time as the example nickname is saved.
  function sign(c,text,x,y,maxWidth,progress=1) {
    const pen = {
      'zh-CN':'KaiTi, "Kaiti SC", STKaiti, "LXGW WenKai", "Microsoft YaHei"',
      'zh-TW':'DFKai-SB, "Kaiti TC", STKaiti, "Microsoft JhengHei"',
      ja:'"Yu Mincho", "Hiragino Mincho ProN", "Yu Gothic UI"',
      ko:'"Malgun Gothic", "Apple SD Gothic Neo", "Noto Sans CJK KR"'
    }[lang];
    c.save();
    c.translate(x,y);
    const chars=Array.from(text);
    const font=pen?'82px '+pen+', serif':'italic 76px "Segoe Print", "Comic Sans MS", Georgia, serif';
    c.font=font;
    c.fillStyle=c.strokeStyle=ink;
    c.lineWidth=1.4;
    c.textBaseline='middle';
    const widths=chars.map(ch=>c.measureText(ch).width*(pen ? .93 : 1));
    const total=widths.reduce((a,b)=>a+b,0);
    const scale=Math.min(1,maxWidth/total);
    c.scale(scale,scale);
    c.translate(-total/2,0);
    for(const [i,ch] of chars.entries()){
      const u=clamp(progress*chars.length-i);
      if (!u)break;
      c.save();
      c.translate(0,[3,-2,1][i%3]);
      c.rotate([-.04,.019,-.013][i%3]);
      if (u<1){
        c.beginPath();
        c.rect(-10,-70,(widths[i]+22)*u,140);
        c.clip();
      }
      c.strokeText(ch,0,0);
      c.fillText(ch,0,0);
      c.restore();
      c.translate(widths[i],0);
    }
    c.restore();
  }

  async function prepare() {
    const print = await window.createWeekAlbum();
    front = await print.reprint(photo,'A');
    // The same pen, spacing, small underline and heart as the album print.
    const c = stationery.getContext('2d');
    c.scale(3, 3);
    const paper = c.createLinearGradient(0, 0, W, H);
    paper.addColorStop(0, '#fcf8ef');
    paper.addColorStop(.47, '#fffef9');
    paper.addColorStop(1, '#fdf6eb');
    c.fillStyle = paper;
    c.fillRect(0, 0, W, H);
    let rnd = 345;
    function noise() {
      rnd = (Math.imul(1664525, rnd) + 1013904223) >>> 0;
      return rnd / 4294967296;
    }
    c.fillStyle = 'rgba(122,94,49,.055)';
    for (let i = 0; i < 33000; i++)
      c.fillRect(noise() * W, noise() * H, .5 + noise() * .9, .32 + noise() * .4);
    c.lineJoin = c.lineCap = 'round';

    c.save();
    c.translate(85, 225);
    c.rotate(-.055);
    c.scale(.765, .765);
    sign(c,name,121,0,243);
    mark(c, 'M5 52 Q122 40 266 48 Q188 53 147 62', '#80a5be', 3.7);
    mark(c, 'M306 17 C288 4 255 -22 272 -38 C284 -49 301 -35 304 -23 C312 -49 338 -54 339 -32 Q339 -16 308 17Z', '#d76584', 4, '#ffb1be');
    mark(c, 'M281 -29 Q283 -34 289 -29', '#fff5ee', 4);
    // A pair of ears turns her signature into a cat.
    mark(c, 'M78 -50 Q75 -70 79 -86 Q82 -91 103 -68 M132 -68 Q155 -93 157 -87 Q161 -64 157 -51', ink, 3.3);
    mark(c, 'M86 -63 L86 -73 L93 -66 M143 -66 L151 -73 L150 -63', '#f098a3', 3.5);
    c.restore();
    mark(c, 'M359 261 Q447 251 554 253 Q502 258 471 264', '#80a5be', 2.6);
  }

  // Pen strokes in writing order, each with intermediate quadratic control
  // points. The first character is complete at halfway and holds for a beat.
  const xiao = [
    [36,6,41,7,40,16,40,42,39,64,38,74,26,60],
    [21,29,19,43,8,51],
    [54,29,66,34,71,48]
  ];
  const man = [
    [8,9,15,11,17,16],
    [4,28,11,29,14,34],
    [5,55,9,56,10,59,15,49,20,39],
    [22,17,43,13,71,12],
    [32,7,35,9,36,23],
    [56,4,56,10,51,23],
    [20,32,43,27,75,26],
    [23,41,25,51,25,69],
    [24,42,47,37,68,37,72,37,71,42,71,59,69,68,68,74,60,66],
    [39,31,39,48,29,60],
    [36,47,40,49,43,55],
    [55,29,54,49,45,59],
    [53,46,60,50,63,56]
  ];

  function write(c, strokes, progress) {
    for (let i = 0; i < strokes.length; i++) {
      const amount = clamp(progress * strokes.length - i);
      if (!amount) break;
      const pts = strokes[i], n = (pts.length - 2) / 4;
      let x = pts[0], y = pts[1];
      const count = 22 * n;
      for (let j = 1; j <= count * amount; j++) {
        const part = Math.floor((j - 1) / 22);
        const k = 4 * part;
        const u = j / 22 - part, v = 1 - u;
        const tx = v*v*pts[k] + 2*v*u*pts[k+2] + u*u*pts[k+4];
        const ty = v*v*pts[k+1] + 2*v*u*pts[k+3] + u*u*pts[k+5];
        c.lineWidth = 2.35 + 1.97 * Math.sin(Math.PI * (.08 + .91 * j / count));
        c.beginPath();
        c.moveTo(x, y);
        c.lineTo(tx, ty);
        c.stroke();
        x = tx;
        y = ty;
      }
    }
  }

  function reverse(progress) {
    if (progress === 0) return stationery;
    if (cachedName === progress) return written;
    const c = written.getContext('2d');
    c.drawImage(stationery, 0, 0);
    c.save();
    c.scale(3, 3);
    c.lineCap = c.lineJoin = 'round';
    c.strokeStyle = ink;
    c.translate(387, 192);
    c.rotate(-.048);
    c.scale(.815, .815);
    if(lang==='zh-CN'){
      write(c, xiao, progress / .42);
      c.translate(83, 0);
      c.rotate(.025);
      write(c, man, (progress - .48) / .52);
    }else{
      sign(c,sample,81,40,216,progress);
    }
    c.restore();
    cachedName = progress;
    return written;
  }

  function tilted(c, source, flip) {
    // Reproject each vertical strip into integer pixels before compositing
    // opacity. This avoids seams when the whole print fades mid-turn.
    const sn = Math.sin(Math.PI * flip);
    const z = (flip < .5 ? 1 : -1) * sn * .145;
    const width = Math.abs(Math.cos(Math.PI * flip)) * W;
    const edge = 2.2 * sn;
    const g = turn.getContext('2d');
    const columns = Math.round(width * 2);
    const ox = Math.floor((turn.width - columns) * .5), oy = turn.height / 2;
    g.clearRect(0, 0, turn.width, turn.height);
    g.imageSmoothingQuality = 'low';
    // Narrow projected columns would take only one sample per strip on
    // some renderers. Low-pass the source first to keep the photo steady.
    const filtered = prefilter.getContext('2d');
    filtered.imageSmoothingQuality = 'high';
    const rasterWidth = Math.min(1280, Math.max(1, Math.ceil(columns * 1.25)));
    filtered.clearRect(0, 0, prefilter.width, prefilter.height);
    filtered.drawImage(source, 0, 0, rasterWidth, prefilter.height);
    const projection = p => 1 + z * (2 * p - 1);
    const sample = p => p * (1 + z) / projection(p) * rasterWidth;
    let sx = 0;
    for (let i = 0; i < columns; i++) {
      const sy = H * projection((i + .5) / columns);
      const end = sample((i + 1) / columns);
      g.drawImage(prefilter, sx, 0, end - sx, prefilter.height, ox + i, oy - sy, 1, sy * 2);
      sx = end;
    }
    g.globalCompositeOperation = 'source-atop';
    const shade = g.createLinearGradient(ox, 0, ox + columns + 1, 0);
    shade.addColorStop(0, 'rgba(77,59,47,' + sn * (z > 0 ? .22 : .05) + ')');
    shade.addColorStop(1, 'rgba(77,59,47,' + sn * (z > 0 ? .05 : .22) + ')');
    g.fillStyle = shade;
    g.fillRect(0, 0, turn.width, turn.height);
    g.globalCompositeOperation = 'source-over';
    const near = H * (1 + Math.abs(z));
    const side = z > 0 ? ox + columns - 1 : ox + 1 - 2 * edge;
    g.fillStyle = '#d9cdbb';
    g.fillRect(side, oy - near, 2 * edge, near * 2);
    g.fillStyle = '#fff9ee';
    g.fillRect(side + edge, oy - near, edge, near * 2);
    c.drawImage(turn, -W / 2, -turn.height / 4, W, turn.height / 2);
  }

  function draw(c, t, { flip = 0, name = 0, alpha = 1, scale = 1, x = 405, y = 460, reverseArt = null } = {}) {
    if (!front || !(scale > 0) || !(alpha > 0)) return;
    const progress = clamp(flip);
    const source = progress < .5 ? front : (reverseArt || reverse(clamp(name)));
    c.save();
    c.globalAlpha *= clamp(alpha);
    c.translate(x, y);
    c.scale(scale, scale);
    c.imageSmoothingEnabled = true;
    c.imageSmoothingQuality = 'high';
    c.shadowColor = 'rgba(57,61,79,.21)';
    c.shadowBlur = 18 * scale;
    c.shadowOffsetX = 0;
    c.shadowOffsetY = 9 * scale;
    if (progress === 0 || progress === 1)
      c.drawImage(source, -W / 2, -H / 2, W, H);
    else
      tilted(c, source, progress);
    c.restore();
  }

  window.YuiKeepsake = Object.freeze({ ready: photo.decode().then(prepare), draw });
}
