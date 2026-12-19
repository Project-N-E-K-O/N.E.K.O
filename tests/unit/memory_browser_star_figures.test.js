'use strict';

// 星座的画像（static/js/memory_browser_star_map.js）：后端给星团挑了哪一款贴纸，就淡淡地画在这一团星的后面。
// 守这几件事：有认得的款名才画、最多画几幅、在星和连线的下面、摆正、当前星团亮一档、名字不写在画上、换主题和配色重出图。
// 脚本原样放进 jsdom 里跑；画布、图片解码、样式库算出来的颜色是替身（jsdom 都没有）。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');

const ROOT = path.resolve(__dirname, '../..');
const { JSDOM } = createRequire(path.join(ROOT, 'frontend/react-neko-chat/package.json'))('jsdom');
const read = (file) => fs.readFileSync(path.join(ROOT, file), 'utf8');
const CENTERS = JSON.parse(read('docs/design/ui-overhaul/tools/sticker-centers.json'));
const W = 560, H = 300;

function openPage([width, height] = [W, H]) {
    const { window } = new JSDOM('<!doctype html><html><body><div id="host"></div></body></html>', {
        runScripts: 'outside-only', pretendToBeVisual: true,
    });
    const root = window.document.documentElement;
    const page = { window, root, decoded: [], frames: [] };
    window.matchMedia = () => ({ matches: true, addEventListener() {} });

    // 每清一次星图的画布算一帧；记下这一帧里先后画了什么
    window.HTMLCanvasElement.prototype.getContext = function () {
        const canvas = this;
        if (!canvas.stubContext) {
            const onMap = () => canvas.classList.contains('starmap-canvas');
            const log = (kind, more) => { if (onMap()) page.frames.at(-1).push(Object.assign({ kind }, more)); };
            canvas.stubContext = {
                globalAlpha: 1,
                save() {}, restore() { this.globalAlpha = 1; }, scale() {}, beginPath() {}, closePath() {}, moveTo() {}, lineTo() {},
                bezierCurveTo() {}, fill() {}, stroke() {}, setLineDash() {},
                createLinearGradient: () => ({ addColorStop() {} }), createRadialGradient: () => ({ addColorStop() {} }),
                measureText: (text) => ({ width: text.length * 13 }),
                clearRect() { if (onMap()) page.frames.push([]); },
                quadraticCurveTo() { log('link'); },
                arc(x, y) { log('star', { x, y }); },
                fillText(text, x, y) { log('name', { text, x, y }); },
                drawImage(image, x, y, width, height) {
                    if (!onMap()) { canvas.markup = image.markup; return; }
                    log('figure', { markup: image.markup, x, y, width, height, alpha: this.globalAlpha });
                },
            };
        }
        return canvas.stubContext;
    };
    const measured = window.Element.prototype.getBoundingClientRect;
    window.Element.prototype.getBoundingClientRect = function () {
        return this.classList.contains('starmap-stage') ? new window.DOMRect(0, 0, width, height) : measured.call(this);
    };
    window.Image = class {
        set src(url) {
            this.markup = decodeURIComponent(url.slice(url.indexOf(',') + 1));
            page.decoded.push(this.markup);
            window.setTimeout(() => this.onload(), 0);
        }
    };
    // 样式库：显哪一层、每一笔是什么颜色，都跟着 <html> 上的主题和配色走
    const computed = window.getComputedStyle.bind(window);
    window.getComputedStyle = (node) => {
        const layer = node.closest('.nk-sticker__svg');
        if (!layer) return computed(node);
        const dark = root.getAttribute('data-theme') === 'dark';
        const paint = { fill: `paint-${dark ? 'dark' : 'light'}-${root.getAttribute('data-nk-palette') || 'default'}`, 'stroke-width': '2px' };
        return {
            opacity: layer.classList.contains(dark ? 'nk-sticker__night' : 'nk-sticker__day') ? '1' : '0',
            maskImage: 'none',
            getPropertyValue: (name) => paint[name] || '',
        };
    };

    window.eval(read('static/neko-stickers.js'));
    window.eval(read('static/js/memory_browser_star_map.js'));
    // 标记里带上款名，测试才认得出画的是哪一款
    const { create } = window.NekoStickers;
    window.NekoStickers.create = (id, options) => {
        const sticker = create(id, options);
        sticker.querySelectorAll('svg').forEach((svg) => svg.setAttribute('data-id', id));
        return sticker;
    };

    page.mount = (clusters, view) => {
        const unmount = window.nekoMemoryStarMap.mount(window.document.getElementById('host'), starMap(clusters), { spotlight: true, view });
        page.select = unmount.select;
        return unmount;
    };
    page.settle = async () => {
        for (let seen = -1; seen !== page.frames.length;) {
            seen = page.frames.length;
            await new Promise((resolve) => setTimeout(resolve, 60));
        }
    };
    page.figures = () => page.frames.at(-1).filter((mark) => mark.kind === 'figure')
        .map((mark) => Object.assign({ id: mark.markup.match(/data-id="([^"]+)"/)[1] }, mark));
    return page;
}

// 每个星团给一个款名和几颗星：排成一格一格，互相不挨着
function starMap(clusters) {
    const points = [];
    clusters.forEach(([, count], cid) => {
        for (let k = 0; k < count; k += 1) {
            points.push({
                uid: `s${cid}_${k}`, text: 'x', strength: 1, cluster_id: cid, neighbors: k ? [`s${cid}_0`] : [],
                x: (cid % 4) - 1.5 + 0.04 * (k % 2), y: Math.floor(cid / 4) - 1 + 0.05 * Math.floor(k / 2),
            });
        }
    });
    return {
        ready: true, points,
        clusters: clusters.map(([motif, count], id) => ({ id, label: `团${id}`, count, medoid_uid: `s${id}_0`, motif })),
    };
}

test('only clusters with a motif the sticker set knows get a picture', async () => {
    const page = openPage();
    page.mount([['cat-teacup', 4], [null, 4], [undefined, 4], ['not-a-sticker', 4], ['paper-plane', 4]]);
    await page.settle();
    assert.deepEqual(page.figures().map((figure) => figure.id), ['cat-teacup', 'paper-plane']);
    // nothing is left in the page: the sticker that was coloured is taken out again
    assert.equal(page.window.document.querySelector('.nk-sticker'), null);

    const plain = openPage();
    plain.mount([[null, 4], [null, 4]]);
    await plain.settle();
    assert.deepEqual(plain.figures(), []);
    assert.deepEqual(plain.decoded, []);
    assert.ok(plain.frames.at(-1).some((mark) => mark.kind === 'star'));
});

test('a page without the sticker script still draws its stars', async () => {
    const page = openPage();
    delete page.window.NekoStickers;
    page.mount([['cat-teacup', 4], ['paper-plane', 4]]);
    await page.settle();
    assert.deepEqual(page.figures(), []);
    assert.ok(page.frames.at(-1).some((mark) => mark.kind === 'star'));
});

test('at most eight pictures, the largest clusters first', async () => {
    const page = openPage();
    const ids = [...page.window.NekoStickers.ids].slice(0, 12);
    page.mount(ids.map((id, index) => [id, 2 + index]));
    await page.settle();
    assert.deepEqual(page.figures().map((figure) => figure.id), ids.slice(4).reverse());
});

test('pictures lie under the links and the stars, centred on their own ink', async () => {
    for (const theme of ['light', 'dark']) {
        const page = openPage();
        if (theme === 'dark') page.root.setAttribute('data-theme', 'dark');
        page.mount([['paw', 2], ['cat-bell', 2]]);
        await page.settle();
        const kinds = page.frames.at(-1).map((mark) => mark.kind);
        assert.ok(kinds.lastIndexOf('figure') < Math.min(kinds.indexOf('link'), kinds.indexOf('star')), kinds.join(' '));
        const [figure] = page.figures();
        // the pair of stars sits at x -1.5 and -1.46 of a map that spans -1.5 to -0.46, and alone on its row
        const shift = CENTERS.paw[theme === 'dark' ? 'night' : 'day'];
        const middle = W / 2 + ((-1.48 - -0.98) / 0.52) * (W / 2 - 56);
        assert.ok(Math.abs(figure.x + figure.width * (0.5 - shift[0] / 100) - middle) < 0.01);
        assert.ok(Math.abs(figure.y + figure.height * (0.5 - shift[1] / 100) - H / 2) < 0.01);
        assert.ok(Math.abs(figure.width / figure.height - 140 / 120) < 1e-9);
    }
});

test('the current cluster\'s picture is a step brighter, and the step moves with the selection', async () => {
    const page = openPage();
    page.mount([['cat-teacup', 4], ['paper-plane', 4]]);
    await page.settle();
    const alpha = () => Object.fromEntries(page.figures().map((figure) => [figure.id, figure.alpha]));
    const before = alpha();
    assert.ok(before['cat-teacup'] > before['paper-plane'] * 2, JSON.stringify(before));
    page.select('s1_0');
    await page.settle();
    const after = alpha();
    assert.ok(after['paper-plane'] > after['cat-teacup'] * 2, JSON.stringify(after));
});

test('a cluster with a picture has its name outside the picture', async () => {
    const page = openPage();
    // two stars in opposite corners: without a picture the name fits right between them
    const name = () => page.frames.at(-1).find((mark) => mark.kind === 'name' && mark.text === '团0');
    for (const [motif, outside] of [[null, false], ['cat-teacup', true]]) {
        const data = starMap([[motif, 2], [null, 2]]);
        Object.assign(data.points[0], { x: -1, y: -0.5 });
        Object.assign(data.points[1], { x: 1, y: 0.5 });
        Object.assign(data.points[2], { x: 0.9, y: -0.5 });
        Object.assign(data.points[3], { x: 0.95, y: -0.45 });
        page.window.nekoMemoryStarMap.mount(page.window.document.getElementById('host'), data, { spotlight: true });
        await page.settle();
        const reach = 0.4 * (page.figures()[0]?.height ?? 100);
        assert.equal(Math.abs(name().y - H / 2) > reach, outside, String(motif));
    }
});

test('a picture that grows with the camera stays within its limit and turns fainter, and its lines stay fine by night', async () => {
    // both clusters are wide; the first is the current one
    const spread = () => {
        const data = starMap([['cat-teacup', 2], [null, 2]]);
        [[-0.3, 0], [0.3, 0], [-1, -1], [1, 1]].forEach(([x, y], index) => Object.assign(data.points[index], { x, y }));
        return data;
    };
    for (const theme of ['light', 'dark']) {
        const page = openPage([1000, 800]);
        if (theme === 'dark') page.root.setAttribute('data-theme', 'dark');
        const drawn = {};
        for (const scale of [0.3, 3.5]) {
            page.window.nekoMemoryStarMap.mount(page.window.document.getElementById('host'), spread(), {
                spotlight: true, view: { selectedUid: 's0_0', picked: false, tracking: false, scale, offsetX: 0, offsetY: 0 },
            });
            await page.settle();
            const figures = page.figures();
            assert.equal(figures.length, 1, `${theme} ${scale}`);
            drawn[scale] = figures[0];
        }
        const [small, large] = [drawn[0.3], drawn[3.5]];
        assert.ok(small.width < 132, String(small.width));
        assert.equal(large.width, 340);
        assert.ok(large.alpha < small.alpha * 0.85, `${large.alpha} ${small.alpha}`);
        const stroke = (figure) => new Set([...figure.markup.matchAll(/stroke-width="([^"]+)"/g)].map((match) => parseFloat(match[1])));
        assert.deepEqual([...stroke(small)], [2]);
        assert.deepEqual([...stroke(large)], [theme === 'dark' ? 1 : 2]);
    }
});

test('in a low canvas a picture leaves room for the name, and the name goes to the side that is open', async () => {
    const page = openPage([560, 160]);
    const data = starMap([['cat-teacup', 2], [null, 2]]);
    [[-0.3, 0], [0.3, 0], [-1, -1], [1, 1]].forEach(([x, y], index) => Object.assign(data.points[index], { x, y }));
    for (const offsetY of [0, -40, 40]) {
        page.window.nekoMemoryStarMap.mount(page.window.document.getElementById('host'), data, {
            spotlight: true, view: { selectedUid: 's0_0', picked: false, tracking: false, scale: 3.5, offsetX: 0, offsetY },
        });
        await page.settle();
        const [figure] = page.figures();
        const name = page.frames.at(-1).find((mark) => mark.kind === 'name' && mark.text === '团0');
        const away = Math.abs(name.y - (80 + offsetY));
        assert.ok(away >= 0.33 * figure.height, `${offsetY}: ${away} of ${figure.height}`);
    }
});

test('a name pushed back by the edge of the canvas does not land on a star while the other side is free', async () => {
    const page = openPage();
    const data = starMap([['cat-teacup', 2], [null, 2]]);
    // one star above the other, 26px either side of the middle of the cluster
    [[0, -0.25], [0, 0.25], [-1, -1], [1, 1]].forEach(([x, y], index) => Object.assign(data.points[index], { x, y }));
    for (const [offsetY, side] of [[-70, 1], [70, -1]]) {
        page.window.nekoMemoryStarMap.mount(page.window.document.getElementById('host'), data, {
            spotlight: true, view: { selectedUid: 's0_0', picked: false, tracking: false, scale: 1, offsetX: 0, offsetY },
        });
        await page.settle();
        const frame = page.frames.at(-1);
        const name = frame.find((mark) => mark.kind === 'name' && mark.text === '团0');
        const stars = frame.filter((mark) => mark.kind === 'star' && Math.abs(mark.x - name.x) < 20);
        const nearest = Math.min(...stars.map((star) => Math.abs(star.y - name.y)));
        assert.ok(nearest >= 24, `${offsetY}: ${nearest}`);
        assert.equal(Math.sign(name.y - (H / 2 + offsetY)), side, String(offsetY));
    }
});

test('a change of theme or of palette draws the pictures anew in its own colours', async () => {
    const page = openPage();
    page.mount([['cat-teacup', 4]]);
    await page.settle();
    const paint = () => new Set(page.figures().map((figure) => figure.markup.match(/paint-[\w-]+/)[0]));
    assert.deepEqual([...paint()], ['paint-light-default']);

    page.root.setAttribute('data-theme', 'dark');
    await page.settle();
    assert.deepEqual([...paint()], ['paint-dark-default']);

    page.root.setAttribute('data-nk-palette', 'blackgold');
    await page.settle();
    assert.deepEqual([...paint()], ['paint-dark-blackgold']);
});

test('a repaint of the same map has its pictures from the first frame on', async () => {
    const page = openPage();
    const unmount = page.mount([['cat-teacup', 4], ['paper-plane', 4]]);
    await page.settle();
    const decoded = page.decoded.length;
    const first = page.frames.length;
    page.mount([['cat-teacup', 4], ['paper-plane', 4]], unmount());
    await page.settle();
    assert.equal(page.decoded.length, decoded);
    assert.equal(page.frames[first].filter((mark) => mark.kind === 'figure').length, 2);
});

test('the memory browser loads the stickers before the star map', () => {
    const template = read('templates/memory_browser.html');
    const at = template.indexOf('/static/neko-stickers.js');
    assert.ok(at > 0 && at < template.indexOf('/static/js/memory_browser_star_map.js'));
});
