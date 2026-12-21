#!/usr/bin/env node
/**
 * 贴纸生成脚本：把贴纸的数据（插件管理页卡片角上那 30 款，加上只给记忆星图用的几款），搬成原生页面能直接 <script> 引的普通脚本。
 *
 *   读：frontend/shared/plugin-motifs/pluginCardMotifs.ts          （星辉 · 细线版，含内置映射）
 *       frontend/shared/plugin-motifs/pluginCardPaperCutMotifs.ts  （晴窗 · 剪纸版）
 *       sticker-centers.json  （摆在正中时每款要挪多少，sticker-center.cjs 量出来的）
 *   写：static/neko-stickers.js  （挂 window.NekoStickers）
 *
 * 用法（在仓库根目录）：
 *   node docs/design/ui-overhaul/tools/sticker-build.cjs           重新生成
 *   node docs/design/ui-overhaul/tools/sticker-build.cjs --check   只比对，不一致时退出码 1
 *
 * 数据原样搬：TS 文件交给 Node 22 自带的 --experimental-strip-types 在子进程里导入，
 * 再逐个值写成 JS 字面量（数字用 String()，能原样读回；数组里空着的位置写 undefined，不变成 null）。
 * 渲染的模板照 frontend/plugin-manager/src/components/plugin/PluginCardMotif.vue；
 * 样式在 static/css/neko-ui.css 的「贴纸」一节。守卫测试：frontend/plugin-manager/src/components/plugin/nekoStickersSync.test.ts。
 */
'use strict';

const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const { pathToFileURL } = require('url');

const ROOT = path.resolve(__dirname, '..', '..', '..', '..');
const SRC_DIR = path.join(ROOT, 'frontend', 'shared', 'plugin-motifs');
const OUT = path.join(ROOT, 'static', 'neko-stickers.js');
const CENTERS = path.join(__dirname, 'sticker-centers.json');

function loadData() {
  const lineUrl = pathToFileURL(path.join(SRC_DIR, 'pluginCardMotifs.ts')).href;
  const cutUrl = pathToFileURL(path.join(SRC_DIR, 'pluginCardPaperCutMotifs.ts')).href;
  // 子进程里导入 TS，把三份数据交回来。undefined 用一个占位串标出来，JSON 才不会把它变成 null
  const code = [
    'const a = await import(' + JSON.stringify(lineUrl) + ');',
    'const b = await import(' + JSON.stringify(cutUrl) + ');',
    'const U = "\\u0000undefined\\u0000";',
    'const out = JSON.stringify({ line: a.PLUGIN_CARD_MOTIFS, starMap: a.STAR_MAP_MOTIFS, cut: b.PLUGIN_CARD_PAPERCUT_MOTIFS, builtin: a.BUILTIN_PLUGIN_MOTIFS },',
    '  function (k, v) { return v === undefined && Array.isArray(this) ? U : v; });',
    'process.stdout.write(out);',
  ].join('\n');
  const raw = execFileSync(process.execPath, ['--experimental-strip-types', '--no-warnings', '--input-type=module', '-e', code], {
    cwd: ROOT,
    encoding: 'utf8',
    maxBuffer: 16 * 1024 * 1024,
  });
  const U = '\u0000undefined\u0000';
  return JSON.parse(raw, function (k, v) { return v === U ? undefined : v; });
}

// 写成 JS 字面量。字符串和键用 JSON 的写法；数字 String() 后能原样读回
function lit(v) {
  if (v === undefined) return 'undefined';
  if (v === null) return 'null';
  if (typeof v === 'number') {
    if (!Number.isFinite(v)) throw new Error('非有限数字：' + v);
    return Object.is(v, -0) ? '-0' : String(v);
  }
  if (typeof v === 'string' || typeof v === 'boolean') return JSON.stringify(v);
  if (Array.isArray(v)) {
    const parts = [];
    for (let i = 0; i < v.length; i += 1) parts.push(lit(v[i]));
    return '[' + parts.join(', ') + ']';
  }
  const keys = Object.keys(v).filter(function (k) { return v[k] !== undefined; });
  return '{ ' + keys.map(function (k) {
    return (/^[A-Za-z_$][\w$]*$/.test(k) ? k : JSON.stringify(k)) + ': ' + lit(v[k]);
  }).join(', ') + ' }';
}

// 一款一块，每个字段一行，改动时 diff 好看
function specBlock(spec, indent) {
  const pad = ' '.repeat(indent);
  const lines = Object.keys(spec).filter(function (k) { return spec[k] !== undefined; }).map(function (k) {
    return pad + '    ' + k + ': ' + lit(spec[k]);
  });
  return '{\n' + lines.join(',\n') + '\n' + pad + '}';
}

function render(data) {
  const ids = data.line.concat(data.starMap).map(function (s) { return s.id; });
  const cutIds = Object.keys(data.cut);
  if (ids.length !== cutIds.length || ids.some(function (id) { return !data.cut[id]; })) {
    throw new Error('细线版和剪纸版的款式对不上：' + ids.join(',') + ' / ' + cutIds.join(','));
  }
  const centers = JSON.parse(fs.readFileSync(CENTERS, 'utf8'));
  // 新加的款式还没量过：先按不挪生成（量的脚本要从生成的文件里取它来画），--check 会拦着不让漏量
  const unmeasured = ids.filter(function (id) { return !centers[id]; });
  const centerSrc = ids.map(function (id) {
    const c = centers[id] || { day: [0, 0], night: [0, 0] };
    return '        ' + lit(id) + ': ' + lit([].concat(c.day, c.night));
  }).join(',\n');
  const lines = function (specs) { return specs.map(function (s) { return '        ' + specBlock(s, 8); }).join(',\n'); };
  const lineSrc = lines(data.line), starMapSrc = lines(data.starMap);
  const cutSrc = cutIds.map(function (id) { return '        ' + lit(id) + ': ' + specBlock(data.cut[id], 8); }).join(',\n');
  const builtinSrc = Object.keys(data.builtin).map(function (k) { return '        ' + lit(k) + ': ' + lit(data.builtin[k]); }).join(',\n');

  const text = `/**
 * 贴纸（插件管理页卡片角上那 30 款，加上只给记忆星图用的几款）：原生页面用的版本。
 *
 * ⚠ 这个文件是生成的，别手改。
 *   生成脚本：docs/design/ui-overhaul/tools/sticker-build.cjs
 *   数据来源：frontend/shared/plugin-motifs/pluginCardMotifs.ts（星辉 · 细线）
 *             frontend/shared/plugin-motifs/pluginCardPaperCutMotifs.ts（晴窗 · 剪纸）
 *   改贴纸去改上面两份 TS，再在仓库根目录跑 node docs/design/ui-overhaul/tools/sticker-build.cjs。
 *   守卫测试 frontend/plugin-manager/src/components/plugin/nekoStickersSync.test.ts 会比对两边。
 *
 * 用法（样式在 static/css/neko-ui.css 的「贴纸」一节）：
 *   NekoStickers.create('paw')                                   → <span class="nk-sticker nk-sticker--paw">…</span>
 *   NekoStickers.create('my_plugin', { className: 'nk-sticker--corner' })
 *                                                                → 不是贴纸名的字符串，按插件管理页同样的规则定一款
 *   NekoStickers.ids / has(id) / resolve(key)
 * 贴纸是装饰：aria-hidden，不可点。图标请用 NekoIcons。
 */
(function () {
    'use strict';

    // 星辉（夜间）细线版，122×104。哈希只在这一组里取模：款数和顺序一变，几乎每个插件的贴纸都会换一款
    var LINE = [
${lineSrc}
    ];

    // 同上，只给记忆星图按名字取用的，不参加哈希取模
    var STAR_MAP_LINE = [
${starMapSrc}
    ];

    // 晴窗（日间）剪纸版，140×120
    var CUT = {
${cutSrc}
    };

    // 内置插件固定用的款式
    var BUILTIN = {
${builtinSrc}
    };

    // 画面在格子里本来偏右（是给卡片右上角画的）。摆在一块地方正中时（nk-sticker--stage）挪这么多才是正的：
    // [晴窗 x, 晴窗 y, 星辉 x, 星辉 y]，格子宽、高的百分比。数是 docs/design/ui-overhaul/tools/sticker-center.cjs 量出来的
    var CENTER = {
${centerSrc}
    };

    var IDS = [];
    var LINE_BY_ID = {};
    LINE.concat(STAR_MAP_LINE).forEach(function (spec) {
        IDS.push(spec.id);
        LINE_BY_ID[spec.id] = spec;
    });

    function own(obj, key) { return Object.prototype.hasOwnProperty.call(obj, key); }
    function has(id) { return typeof id === 'string' && own(LINE_BY_ID, id); }

    // 和 pluginCardMotifs.ts 的 hashPluginId 一样：按 charCodeAt 算 CRC-32
    function hashKey(key) {
        var crc = 0xffffffff;
        for (var i = 0; i < key.length; i += 1) {
            crc ^= key.charCodeAt(i);
            for (var bit = 0; bit < 8; bit += 1) {
                crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1));
            }
        }
        return ~crc >>> 0;
    }

    // 定到哪一款：本来就是贴纸名就用它；否则内置映射优先；再否则在 LINE 里哈希取模（空串按 'default' 算）
    function resolve(key) {
        var k = key == null ? '' : String(key);
        if (has(k)) return k;
        if (own(BUILTIN, k) && has(BUILTIN[k])) return BUILTIN[k];
        return LINE[hashKey(k || 'default') % LINE.length].id;
    }

    function esc(v) {
        return String(v).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
    }
    // 一个属性；值是 undefined / null 时整个不写
    function at(name, v) { return v == null ? '' : ' ' + name + '="' + esc(v) + '"'; }
    function each(list, fn) {
        var s = '';
        if (!list) return s;
        for (var i = 0; i < list.length; i += 1) s += fn(list[i]);
        return s;
    }

    var maskSeq = 0;

    function centered(x, y) { return '--nk-sticker-center: ' + x + '% ' + y + '%'; }

    // 晴窗层：结构照 PluginCardMotif.vue 的日间 <svg>
    function dayMarkup(c, maskId, style) {
        var hasMask = !!((c.maskFill && c.maskFill.length) || (c.maskStrokes && c.maskStrokes.length) || (c.maskCircles && c.maskCircles.length));
        var m = function (flag) { return flag && hasMask ? at('mask', 'url(#' + maskId + ')') : ''; };
        var s = '<svg class="nk-sticker__svg nk-sticker__day" viewBox="0 0 140 120"' + at('style', style) + ' focusable="false" aria-hidden="true">';
        if (hasMask) {
            // 蒙版里的黑白只表示「挖掉」和「留下」，不是界面上的颜色
            s += '<defs><mask' + at('id', maskId) + ' maskUnits="userSpaceOnUse" x="0" y="0" width="140" height="120">' +
                '<rect x="0" y="0" width="140" height="120" fill="white"/>' +
                each(c.maskFill, function (d) { return '<path' + at('d', d) + ' fill="black"/>'; }) +
                each(c.maskStrokes, function (t) {
                    return '<path' + at('d', t[0]) + ' fill="none" stroke="black"' + at('stroke-width', t[1]) + ' stroke-linecap="round" stroke-linejoin="round"/>';
                }) +
                each(c.maskCircles, function (t) {
                    return '<circle' + at('cx', t[0]) + at('cy', t[1]) + at('r', t[2]) + at('fill', t[3] == null ? 'black' : t[3]) + '/>';
                }) +
                '</mask></defs>';
        }
        s += '<g' + at('transform', c.tx) + '>' +
            each(c.rings, function (t) { return '<circle' + at('class', t[3]) + at('cx', t[0]) + at('cy', t[1]) + at('r', t[2]) + at('stroke-width', t[4]) + '/>'; }) +
            each(c.paths, function (t) { return '<path' + at('class', t[1]) + at('d', t[0]) + m(t[2]) + at('stroke-width', t[3]) + '/>'; }) +
            each(c.rects, function (t) {
                return '<rect' + at('class', t[5]) + at('x', t[0]) + at('y', t[1]) + at('width', t[2]) + at('height', t[3]) + at('rx', t[4]) + at('transform', t[6]) + m(t[7]) + '/>';
            }) +
            each(c.ellipses, function (t) { return '<ellipse' + at('class', t[5]) + at('cx', t[0]) + at('cy', t[1]) + at('rx', t[2]) + at('ry', t[3]) + at('transform', t[4]) + '/>'; }) +
            each(c.dots, function (t) { return '<circle' + at('class', t[3]) + at('cx', t[0]) + at('cy', t[1]) + at('r', t[2]) + '/>'; }) +
            '</g>' +
            each(c.outerPaths, function (t) { return '<path' + at('class', t[1]) + at('d', t[0]) + '/>'; }) +
            each(c.outerDots, function (t) { return '<circle' + at('class', t[3]) + at('cx', t[0]) + at('cy', t[1]) + at('r', t[2]) + '/>'; });
        return s + '</svg>';
    }

    // 星辉层：结构照 PluginCardMotif.vue 的夜间 <svg>
    function nightMarkup(l, style) {
        return '<svg class="nk-sticker__svg nk-sticker__night" viewBox="0 0 122 104"' + at('style', style) + ' fill="none" focusable="false" aria-hidden="true">' +
            '<g' + at('transform', l.tx) + '>' +
            each(l.paths, function (t) { return '<path' + at('class', t[1]) + at('d', t[0]) + at('transform', t[2]) + '/>'; }) +
            each(l.rects, function (t) {
                return '<rect' + at('class', t[5]) + at('x', t[0]) + at('y', t[1]) + at('width', t[2]) + at('height', t[3]) + at('rx', t[4]) + at('transform', t[6]) + '/>';
            }) +
            each(l.ellipses, function (t) { return '<ellipse' + at('class', t[4]) + at('cx', t[0]) + at('cy', t[1]) + at('rx', t[2]) + at('ry', t[3]) + at('transform', t[5]) + '/>'; }) +
            each(l.circles, function (t) { return '<circle' + at('class', t[3]) + at('cx', t[0]) + at('cy', t[1]) + at('r', t[2]) + '/>'; }) +
            '</g>' +
            each(l.outerPaths, function (t) { return '<path' + at('class', t[1]) + at('d', t[0]) + at('transform', t[2]) + '/>'; }) +
            each(l.outerCircles, function (t) { return '<circle' + at('class', t[3]) + at('cx', t[0]) + at('cy', t[1]) + at('r', t[2]) + '/>'; }) +
            '</svg>';
    }

    // 只要标记（自己拼 HTML 的调用方用）。蒙版 id 每次都是新的，同一页摆多少张都不串
    function markup(idOrKey, options) {
        var id = resolve(idOrKey);
        var extra = options && options.className ? ' ' + options.className : '';
        return '<span' + at('class', 'nk-sticker nk-sticker--' + id + extra) + at('data-nk-sticker', id) + ' aria-hidden="true">' +
            dayMarkup(CUT[id], 'nk-stk-m' + (++maskSeq), centered(CENTER[id][0], CENTER[id][1])) +
            nightMarkup(LINE_BY_ID[id], centered(CENTER[id][2], CENTER[id][3])) + '</span>';
    }

    function create(idOrKey, options) {
        var box = document.createElement('div');
        box.innerHTML = markup(idOrKey, options);
        return box.firstChild;
    }

    window.NekoStickers = window.NekoStickers || {
        create: create,
        markup: markup,
        ids: IDS.slice(),
        has: has,
        resolve: resolve,
        // 原始数据，给守卫测试比对用；页面别直接读
        data: { line: LINE, starMap: STAR_MAP_LINE, cut: CUT, builtin: BUILTIN }
    };
})();
`;
  return { text: text, unmeasured: unmeasured };
}

function main() {
  const built = render(loadData());
  const out = built.text;
  const todo = built.unmeasured.length
    ? '这几款还没量过摆正要挪多少：' + built.unmeasured.join(',') + '。跑 sticker-center.cjs 量，再跑一次这个脚本' : '';
  const check = process.argv.includes('--check');
  if (check) {
    if (todo) { console.error(todo); process.exit(1); }
    const cur = fs.existsSync(OUT) ? fs.readFileSync(OUT, 'utf8') : '';
    if (cur !== out) {
      console.error('static/neko-stickers.js 和生成结果不一致：重新跑 node docs/design/ui-overhaul/tools/sticker-build.cjs');
      process.exit(1);
    }
    console.log('static/neko-stickers.js 和生成结果一致（' + Buffer.byteLength(out) + ' 字节）');
    return;
  }
  fs.writeFileSync(OUT, out);
  console.log('写好了 ' + path.relative(ROOT, OUT) + '（' + Buffer.byteLength(out) + ' 字节）');
  if (todo) console.log(todo);
}

main();
