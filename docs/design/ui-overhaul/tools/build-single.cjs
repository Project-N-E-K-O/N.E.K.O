// 把设计稿源文件打成「单文件」：样式、脚本、图片、字体全部内嵌，直接双击或在任何预览器里打开都不会丢样式。
// 用法：node build-single.cjs            （按下面的清单全部重建）
//
// 字体：「她说的话」的手写体和圆体都是从完整字库里裁出来的小字库（只含用到的字，并按许可改了名）。
// 这个脚本会自己调 make-voice-font.py 去裁，不用手动跑：
//   1) 先按全部源文件裁一份共用的，放在 kit/fonts/（直接打开源文件时用）；
//   2) 打每个单文件时，再按那一页自己的字各裁一份内嵌进去。两款字体共用一份的话，
//      单文件会超过应用预览面板的大小上限（实测 471 KB 能开、572 KB 打不开）。
// 裁字库要用仓库 .venv 里的 fontTools，所以需要本机有 uv。
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');
const ROOT = path.resolve(__dirname, '..');
const REPO = path.resolve(ROOT, '..', '..', '..');
const JOBS = [
  ['mockups/src/home.html', 'mockups/home.html'],
  ['mockups/src/api-settings.html', 'mockups/api-settings.html'],
  ['kit/styleguide.src.html', 'kit/styleguide.html'],
  // 另一种字体组合的预览（负责人 2026-12-06 已否决，只作留档）：多并一份样式，默认打开就是日间
  ['mockups/src/home.html', 'mockups/alt/home.html', { css: 'mockups/src/alt-fonts.css', attrs: { 'data-theme': 'light', 'data-wall': 'light', 'data-voice': 'hand' }, title: '已否决的字体组合（留档） · ' }],
  ['mockups/src/api-settings.html', 'mockups/alt/api-settings.html', { css: 'mockups/src/alt-fonts.css', attrs: { 'data-theme': 'light', 'data-voice': 'hand' }, title: '已否决的字体组合（留档） · ' }],
];
// 裁出来的小字库 -> 完整字库在哪、裁完叫什么名字
const FONTS = {
  'neko-voice-round.woff2': { src: path.join(ROOT, 'kit/fonts/chillround-src/ChillRoundF-v3.0.ttf'), family: 'Neko Voice Round' },
  'neko-voice-hand.woff2': { src: path.join(REPO, 'frontend/react-neko-chat/public/assets/Yozai-Medium.ttf'), family: 'Neko Voice Hand' },
};
const SUBSET_SCRIPT = path.join(__dirname, 'make-voice-font.py');
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-fonts-'));
const cache = {};
function subset(fontName, textFiles, outFile) {
  const f = FONTS[fontName];
  execFileSync('uv', ['run', '--no-sync', 'python', '-I', SUBSET_SCRIPT, '--family', f.family, f.src, outFile, ...textFiles], { cwd: REPO, stdio: ['ignore', 'pipe', 'pipe'] });
  return outFile;
}
function pageFont(fontName, srcAbs) {   // 按某一页的字裁一份，同一页只裁一次
  const key = fontName + '|' + srcAbs;
  if (!cache[key]) cache[key] = subset(fontName, [srcAbs], path.join(TMP, Object.keys(cache).length + '-' + fontName));
  return cache[key];
}
// 样式里引用的字体文件一并内嵌；认识的字体换成按页面裁的那份
const inlineFonts = (css, cssFile, srcAbs) => css.replace(/url\("([^")]+\.woff2)"\)/g, (mm, rel) => {
  const name = path.basename(rel);
  const file = FONTS[name] ? pageFont(name, srcAbs) : path.join(path.dirname(cssFile), rel);
  return 'url("data:font/woff2;base64,' + fs.readFileSync(file).toString('base64') + '")';
});
const mime = (f) => ({ '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.svg': 'image/svg+xml' }[path.extname(f).toLowerCase()] || 'application/octet-stream');

// 1) 共用的小字库：按全部源文件裁
const allSources = [...new Set(JOBS.map((j) => path.join(ROOT, j[0])))];
for (const name of Object.keys(FONTS)) {
  const out = subset(name, allSources, path.join(ROOT, 'kit', 'fonts', name));
  console.log('font ', 'kit/fonts/' + name, Math.round(fs.statSync(out).size / 1024) + ' KB');
}

// 2) 单文件
for (const [src, out, variant] of JOBS) {
  const srcAbs = path.join(ROOT, src);
  if (!fs.existsSync(srcAbs)) { console.log('skip (no source)', src); continue; }
  const dir = path.dirname(srcAbs);
  let html = fs.readFileSync(srcAbs, 'utf8');
  html = html.replace(/<link rel="stylesheet" href="([^"]+\.css)">/g, (m, href) => {
    if (/^https?:/.test(href)) return m;
    const cssFile = path.join(dir, href);
    return '<style>\n' + inlineFonts(fs.readFileSync(cssFile, 'utf8'), cssFile, srcAbs) + '\n</style>';
  });
  if (variant) {
    const cssFile = path.join(ROOT, variant.css);
    html = html.replace('</head>', '<style>\n' + inlineFonts(fs.readFileSync(cssFile, 'utf8'), cssFile, srcAbs) + '\n</style>\n</head>');
    html = html.replace(/<html ([^>]*)>/, (m, attrs) => {
      for (const [k, v] of Object.entries(variant.attrs || {})) {
        attrs = new RegExp(k + '="[^"]*"').test(attrs) ? attrs.replace(new RegExp(k + '="[^"]*"'), k + '="' + v + '"') : attrs + ' ' + k + '="' + v + '"';
      }
      return '<html ' + attrs + '>';
    });
    if (variant.title) html = html.replace('<title>', '<title>' + variant.title);
  }
  html = html.replace(/<script src="([^"]+\.js)"><\/script>/g, (m, href) => {
    if (/^https?:/.test(href)) return m;
    return '<script>\n' + fs.readFileSync(path.join(dir, href), 'utf8') + '\n</script>';
  });
  html = html.replace(/(<img[^>]*\ssrc=")([^"]+\.(?:png|jpe?g|webp|svg))(")/g, (m, a, href, b) => {
    if (/^(https?:|data:)/.test(href)) return m;
    const f = path.join(dir, href);
    return a + 'data:' + mime(f) + ';base64,' + fs.readFileSync(f).toString('base64') + b;
  });
  html = html.replace('<head>', '<head>\n<!-- 本文件由 tools/build-single.cjs 从 ' + src + ' 生成，请改源文件后重新生成 -->');
  fs.mkdirSync(path.dirname(path.join(ROOT, out)), { recursive: true });
  fs.writeFileSync(path.join(ROOT, out), html);
  const kb = Math.round(html.length / 1024);
  console.log('built', out, kb + ' KB' + (kb > 470 ? '  ⚠ 超过 470 KB，应用预览面板可能打不开' : ''));
}
fs.rmSync(TMP, { recursive: true, force: true });
