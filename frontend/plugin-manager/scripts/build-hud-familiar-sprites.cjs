#!/usr/bin/env node
/* =====================================================================
   任务悬浮窗（首页 agent HUD）里的小猫：把每种职业、每种姿态预先合成成一张小图
   ---------------------------------------------------------------------
   首页的悬浮窗是普通脚本，用不了喵能力页的 Vue 组件，所以小猫在这里事先拼好：
   - 配准：用产品自己的算法。familiarRig.ts、familiarArt.ts（加上 familiarIdentity.ts）和
     formal/manifest.json 原样用 TypeScript 转译后在 Node 里跑，唯一的改动是把 import.meta.glob
     那一段换成「直接给本机文件的地址」。不凭眼睛摆位置。
   - 叠法：照 FamiliarFigure.vue 的结构（rig-canvas > body-motion > layer > img，没交成的那张纸放在
     body-motion 外面），静止时生效的几条 familiarMotion.css 规则（blink-eye、work-open 藏起来，
     blue-ink 的滤镜）搬过来，动作不带。
   - 用系统里的 Chrome 截透明底的图，在页面里用 canvas 缩到 132×132，存成 WebP（质量 0.92）。
   输出 static/assets/familiars/hud/<职业>-<姿态>.webp，共 7 × 6 = 42 张，只出本体（后端不告诉悬浮窗
   哪只是分身）、不带美术自带的漫画提示符号（状态靠悬浮窗自己的头顶记号和文字表达）。
   另出一套大的给事务所站在软垫上的那只用：static/assets/familiars/stage/general-<姿态>.webp，
   只有普通职业、没有「待合并」姿态，共 5 张，396×396（同一种叠法，三倍大）。
   同目录的 manifest.json 记下这个脚本和它读过的每个源文件的 sha256；tests/unit/familiar_hud_sprites.test.js
   重算这些数，美术或配准一变就提醒重新跑这个脚本。

   取景：小图覆盖产品画布单位 [-PAD, 256 + PAD]（FRAME = 280 个单位）。悬浮窗里小图显示成 58px 见方，
   所以产品画布在那里实际约 53px（HUD_CANVAS_PX），按这个大小调用 familiarRig（小尺寸下提示符号的规矩照产品走）。
   悬浮窗的样式（static/css 里的 .nkh-cat__sprite：58px 见方、左移 7、上移 8）依赖这组数，改了要一起改。

   用法（在仓库根目录或任何地方都行）：
     node frontend/plugin-manager/scripts/build-hud-familiar-sprites.cjs           出图并重写 manifest.json
     node frontend/plugin-manager/scripts/build-hud-familiar-sprites.cjs --check   只重算哈希、和 manifest 比对，不开浏览器
   依赖 plugin-manager 的 typescript 和 playwright（npm ci 之后就有）；没装依赖的检出可以用
   NODE_PATH 指到一份装好的 node_modules。浏览器默认用系统 Chrome，NEKO_TEST_BROWSER_CHANNEL 可以换。
   ===================================================================== */
'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');
const crypto = require('crypto');
const { pathToFileURL, fileURLToPath } = require('url');

const ROOT = path.resolve(__dirname, '..', '..', '..');
const SRC = path.join(ROOT, 'frontend', 'plugin-manager', 'src');
const FIG = path.join(SRC, 'components', 'power', 'colony', 'figure');
const FORMAL = path.join(SRC, 'assets', 'familiars', 'formal');
const OUT = path.join(ROOT, 'static', 'assets', 'familiars', 'hud');
const STAGE_OUT = path.join(ROOT, 'static', 'assets', 'familiars', 'stage');
const MANIFEST = path.join(OUT, 'manifest.json');

const ROLES = ['boss', 'worker', 'scout', 'inspector', 'planner', 'general', 'messenger'];
const POSES = ['idle', 'working', 'waiting', 'sleeping', 'success', 'unlanded'];
const PAD = 12;
const FRAME = 256 + PAD * 2;
const SPRITE_PX = 132;                              // 44px 座位的三倍
const HUD_SPRITE_PX = 58;                           // 悬浮窗里小图显示多大
const HUD_CANVAS_PX = HUD_SPRITE_PX * 256 / FRAME;  // 产品画布在悬浮窗里实际多大（约 53px）
const STAGE = { role: 'general', poses: POSES.filter((p) => p !== 'unlanded'), spritePx: SPRITE_PX * 3 };   // 事务所里站在软垫上的那只
const WEBP_QUALITY = 0.92;
// 叠法是照这两个文件抄的：它们变了，要回头核对下面 STAGE_CSS 和 figureHtml 还对不对
const MIRRORS = [path.join(FIG, 'FamiliarFigure.vue'), path.join(FIG, 'familiarMotion.css')];

const rel = (abs) => path.relative(ROOT, abs).split(path.sep).join('/');
const TEXT_EXT = new Set(['.ts', '.json', '.cjs', '.js', '.css', '.vue']);
// sha256：文本文件先把 CRLF 换成 LF（Windows 上按 CRLF 检出也算同一份），图按原样的字节
function hashFile(abs) {
    let buf = fs.readFileSync(abs);
    if (TEXT_EXT.has(path.extname(abs).toLowerCase())) buf = Buffer.from(buf.toString('utf8').replace(/\r\n/g, '\n'), 'utf8');
    return crypto.createHash('sha256').update(buf).digest('hex');
}
const spriteName = (role, pose) => `${role}-${pose}`;

// ── --check：只比哈希 ──
function check() {
    const m = JSON.parse(fs.readFileSync(MANIFEST, 'utf8'));
    const bad = [];
    const cmp = (file, want) => {
        const abs = path.join(ROOT, file);
        if (!fs.existsSync(abs)) bad.push(`${file}：找不到了`);
        else if (hashFile(abs) !== want) bad.push(`${file}：内容变了`);
    };
    cmp(m.generator.path, m.generator.sha256);
    Object.entries(m.sources).forEach(([f, h]) => cmp(f, h));
    Object.entries(m.mirrors || {}).forEach(([f, h]) => cmp(f, h));
    m.sprites.forEach((n) => { if (!fs.existsSync(path.join(OUT, n + '.webp'))) bad.push(`${n}.webp：找不到了`); });
    m.stage.sprites.forEach((n) => { if (!fs.existsSync(path.join(STAGE_OUT, n + '.webp'))) bad.push(`stage/${n}.webp：找不到了`); });
    if (bad.length) {
        console.error('小猫图和美术源文件对不上，重新跑 frontend/plugin-manager/scripts/build-hud-familiar-sprites.cjs：\n  ' + bad.join('\n  '));
        process.exit(1);
    }
    console.log(`对得上：${Object.keys(m.sources).length} 个源文件，${m.sprites.length} 张图`);
}

// ── 把产品的配准算法转成 Node 能跑的模块 ──
function loadRig(reads) {
    const ts = require('typescript');
    const cache = {};
    function load(file, patch) {
        if (cache[file]) return cache[file].exports;
        reads.add(file);
        let code = fs.readFileSync(file, 'utf8');
        if (patch) code = patch(code);
        const out = ts.transpileModule(code, {
            compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true, resolveJsonModule: true }
        }).outputText;
        const mod = { exports: {} };
        cache[file] = mod;
        const req = (spec) => {
            if (spec === '@/assets/familiars/formal/manifest.json') {
                const f = path.join(FORMAL, 'manifest.json');
                reads.add(f);
                return JSON.parse(fs.readFileSync(f, 'utf8'));
            }
            if (spec.startsWith('./')) return load(path.join(path.dirname(file), spec + '.ts'));
            throw new Error('生成脚本不认识的依赖：' + spec + '（在 ' + rel(file) + ' 里）');
        };
        new Function('require', 'module', 'exports', out)(req, mod, mod.exports);
        return mod.exports;
    }
    // familiarArt.ts：import.meta.glob 那一段换成「按 manifest 里的 file 给本机文件的 file:// 地址」
    const GLOB = /import\.meta\.glob<string>\([\s\S]*?\}\)\s*\n/;
    globalThis.__nekoHudFamiliarArtUrl = (key) => pathToFileURL(path.join(FORMAL, String(key).replace('/src/assets/familiars/formal/', ''))).href;
    const art = load(path.join(FIG, 'familiarArt.ts'), (code) => {
        if (!GLOB.test(code)) throw new Error('familiarArt.ts 里没找到 import.meta.glob 那一段，结构变了，要改生成脚本');
        return code.replace(GLOB, 'new Proxy({}, { get: (_, k) => globalThis.__nekoHudFamiliarArtUrl(k) })\n');
    });
    const rig = load(path.join(FIG, 'familiarRig.ts'));
    const professions = art.PROFESSIONS || [];
    const missing = ROLES.filter((r) => !professions.includes(r)).concat(professions.filter((r) => !ROLES.includes(r)));
    if (missing.length) throw new Error('职业表和生成脚本对不上：' + missing.join('、'));
    return rig.familiarRig;
}

// 照 FamiliarFigure.vue 叠：静止时生效的几条 familiarMotion.css 规则搬过来
const STAGE_CSS = `
html,body{margin:0;background:transparent}
#stage{position:absolute;left:0;top:0;width:${FRAME}px;height:${FRAME}px;overflow:hidden}
.rig-canvas{position:absolute;left:${PAD}px;top:${PAD}px;display:block;width:256px;height:256px}
.body-motion,.layer{position:absolute;inset:0;display:block;width:256px;height:256px}
.layer>img{display:block;position:absolute;inset:0;width:256px;height:256px;max-width:none;transform-origin:0 0}
.blue-ink{filter:brightness(.7) saturate(1.1)}
.prop{opacity:1;mix-blend-mode:normal}
.blink-eye{visibility:hidden}
.work-open{visibility:hidden}
`;
function figureHtml(layers, pose) {
    const grounded = pose === 'unlanded' ? layers.filter((l) => l.group === 'paper') : [];
    const moving = pose === 'unlanded' ? layers.filter((l) => l.group !== 'paper') : layers;
    const one = (l) => `<span class="layer ${l.group} ${l.part} ${l.className}" style="transform-origin:${l.origin}"><img src="${l.src}" style="transform:${l.matrix};${l.clip ? `clip-path:${l.clip}` : ''}"></span>`;
    return `<span class="rig-canvas"><span class="body-motion">${moving.map(one).join('')}</span>${grounded.map(one).join('')}</span>`;
}

async function launch(chromium) {
    const channel = process.env.NEKO_TEST_BROWSER_CHANNEL || 'chrome';
    if (channel === 'chromium') return chromium.launch({ headless: true });
    return chromium.launch({ channel, headless: true });
}

async function build() {
    const { chromium } = require('playwright');
    const reads = new Set();
    const familiarRig = loadRig(reads);
    fs.mkdirSync(OUT, { recursive: true });
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-hud-familiars-'));
    const host = path.join(tmp, 'stage.html');
    fs.writeFileSync(host, `<!doctype html><html><head><meta charset="utf-8"><style>${STAGE_CSS}</style></head><body><div id="stage"></div></body></html>`);
    const browser = await launch(chromium);
    const errors = [];
    try {
        const ctx = await browser.newContext({ viewport: { width: 600, height: 600 }, deviceScaleFactor: 2 });
        const page = await ctx.newPage();
        page.on('pageerror', (e) => errors.push(e.message));
        page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
        await page.goto(pathToFileURL(host).href);
        // 一张图：按 canvasPx 那么大配准，缩到 size 见方，放进 out
        async function draw(role, pose, canvasPx, size, out) {
            const layers = familiarRig(role, false, pose, canvasPx).filter((l) => l.group !== 'mark');
            layers.forEach((l) => reads.add(fileURLToPath(l.src)));
            await page.evaluate(async (html) => {
                const st = document.getElementById('stage');
                st.innerHTML = html;
                await Promise.all([...st.querySelectorAll('img')].map((i) => i.decode()));
            }, figureHtml(layers, pose));
            const shot = await page.locator('#stage').screenshot({ omitBackground: true, type: 'png' });
            // 截图（FRAME×2 像素）→ 一半一半地缩，最后一步缩到 size → WebP
            const url = await page.evaluate(async ({ b64, size, q }) => {
                const img = new Image(); img.src = 'data:image/png;base64,' + b64; await img.decode();
                let cur = img, w = img.width;
                while (w / 2 >= size) {
                    const c = document.createElement('canvas'); c.width = c.height = Math.round(w / 2);
                    const g = c.getContext('2d'); g.imageSmoothingQuality = 'high'; g.drawImage(cur, 0, 0, c.width, c.height);
                    cur = c; w = c.width;
                }
                const c = document.createElement('canvas'); c.width = c.height = size;
                const g = c.getContext('2d'); g.imageSmoothingQuality = 'high'; g.drawImage(cur, 0, 0, size, size);
                const png = new Image(); png.src = c.toDataURL('image/png'); await png.decode();
                const w2 = document.createElement('canvas'); w2.width = w2.height = size; w2.getContext('2d').drawImage(png, 0, 0);
                return w2.toDataURL('image/webp', q);
            }, { b64: shot.toString('base64'), size, q: WEBP_QUALITY });
            if (!url.startsWith('data:image/webp')) throw new Error('浏览器没出 WebP：' + url.slice(0, 30));
            const name = spriteName(role, pose);
            fs.writeFileSync(path.join(out, name + '.webp'), Buffer.from(url.split(',')[1], 'base64'));
            return name;
        }
        const sprites = [], large = [];
        for (const role of ROLES) for (const pose of POSES) sprites.push(await draw(role, pose, HUD_CANVAS_PX, SPRITE_PX, OUT));
        fs.mkdirSync(STAGE_OUT, { recursive: true });
        for (const pose of STAGE.poses) large.push(await draw(STAGE.role, pose, 256, STAGE.spritePx, STAGE_OUT));
        // 目录里不留生成以外的图
        for (const [dir, names] of [[OUT, sprites], [STAGE_OUT, large]]) {
            fs.readdirSync(dir).forEach((f) => { if (f.endsWith('.webp') && !names.includes(f.replace(/\.webp$/, ''))) fs.unlinkSync(path.join(dir, f)); });
        }
        const sources = {};
        [...reads].map((f) => [rel(f), f]).sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0)).forEach(([r, f]) => { sources[r] = hashFile(f); });
        const mirrors = {};
        MIRRORS.forEach((f) => { mirrors[rel(f)] = hashFile(f); });
        const manifest = {
            note: '任务悬浮窗的小猫图：由 frontend/plugin-manager/scripts/build-hud-familiar-sprites.cjs 生成，不要手改。sources 是生成时读过的源文件，mirrors 是叠法照着抄的文件；哈希对不上就重新跑那个脚本。',
            generator: { path: rel(__filename), sha256: hashFile(__filename) },
            sources,
            mirrors,
            frame: { pad: PAD, units: FRAME, spritePx: SPRITE_PX, hudSpritePx: HUD_SPRITE_PX, hudCanvasPx: +HUD_CANVAS_PX.toFixed(4), webpQuality: WEBP_QUALITY },
            roles: ROLES,
            poses: POSES,
            sprites,
            stage: { role: STAGE.role, poses: STAGE.poses, spritePx: STAGE.spritePx, sprites: large }
        };
        fs.writeFileSync(MANIFEST, JSON.stringify(manifest, null, 2) + '\n');
        console.log(`写了 ${sprites.length} 张小图、${large.length} 张大图和 manifest.json（${Object.keys(sources).length} 个源文件）`);
    } finally {
        await browser.close();
        fs.rmSync(tmp, { recursive: true, force: true });
    }
    if (errors.length) { console.error('页面报错：\n' + errors.join('\n')); process.exit(1); }
}

if (process.argv.includes('--check')) check();
else build().catch((e) => { console.error(e); process.exit(1); });
