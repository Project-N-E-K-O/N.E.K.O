'use strict';

// 没设卡面的卡：「暂未设置卡面」上面顶一张贴纸。守三件事：款式都在现役贴纸里、同一个角色每次同一款、该只有字的时候不带贴纸。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');
const read = (file) => fs.readFileSync(path.join(ROOT, file), 'utf8');

function element(tag) {
    return {
        tag, className: '', textContent: '', dataset: {}, children: [],
        appendChild(child) { this.children.push(child); return child; },
    };
}

function load() {
    const source = read('static/js/character_card_manager/card-list-and-panel.js');
    const start = source.indexOf('const CARD_FACE_STICKERS');
    const end = source.indexOf('// 卡片视图渲染', start);
    assert.ok(start > 0 && end > start, 'the placeholder helpers are where the test expects them');
    const window = {};
    const context = { window, document: { createElement: element } };
    vm.createContext(context);
    vm.runInContext(read('static/neko-stickers.js'), context);
    const created = [];
    window.NekoStickers = Object.assign({}, window.NekoStickers, {
        create(id, options) { created.push(id); return Object.assign(element('span'), { className: 'nk-sticker ' + options.className }); },
    });
    vm.runInContext(source.slice(start, end)
        + '\nthis.api = { CARD_FACE_STICKERS, pickCardFaceSticker, createCardFacePlaceholder };', context);
    return { api: context.api, window, created };
}

test('every placeholder sticker is one of the stickers in service', () => {
    const { api, window } = load();
    assert.equal(api.CARD_FACE_STICKERS.length, 16);
    for (const id of api.CARD_FACE_STICKERS) assert.ok(window.NekoStickers.has(id), id);
});

test('a character always gets the same sticker, and different names spread over several', () => {
    const { api } = load();
    const names = ['小葵', '星野', '清夏', '铃兰', '月见', '白露', 'YUI', 'Neko'];
    const picks = names.map((name) => api.pickCardFaceSticker(name));
    assert.deepEqual(names.map((name) => api.pickCardFaceSticker(name)), picks);
    assert.ok(new Set(picks).size >= 4, picks.join(','));
});

test('a card without a face shows the sticker above the line of text, both inside the placeholder that gets hidden', () => {
    const { api, created } = load();
    const placeholder = api.createCardFacePlaceholder(api.pickCardFaceSticker('清夏'));
    assert.equal(placeholder.className, 'card-avatar-placeholder');
    assert.deepEqual(placeholder.children.map((child) => child.className), ['nk-sticker nk-sticker--stage', '']);
    assert.equal(placeholder.children[1].textContent, '暂未设置卡面');
    assert.equal(placeholder.children[1].dataset.i18n, 'steam.noCardImage');
    assert.deepEqual(created, [api.pickCardFaceSticker('清夏')]);
});

test('only the text: the large face in the detail panel, and a card in the list whose face is still loading', () => {
    const { api, created } = load();
    assert.equal(api.createCardFacePlaceholder().children.length, 1);
    assert.equal(api.createCardFacePlaceholder('').children.length, 1);
    assert.deepEqual(created, []);
    const source = read('static/js/character_card_manager/card-list-and-panel.js');
    assert.match(source, /createCardFacePlaceholder\(hasCardFace \? '' : pickCardFaceSticker\(name\)\)/);
    assert.match(source, /imgPlaceholder = createCardFacePlaceholder\(\)/);
});

test('a sticker standing alone is moved back to the centre of its box, each theme by its own amount', () => {
    // The drawings were composed for a card's top-right corner and sit to the right in their box.
    const context = { window: {} };
    vm.createContext(context);
    vm.runInContext(read('static/neko-stickers.js'), context);
    for (const id of context.window.NekoStickers.ids) {
        const offsets = [...context.window.NekoStickers.markup(id).matchAll(/--nk-sticker-center: (-?[\d.]+)% (-?[\d.]+)%/g)];
        assert.equal(offsets.length, 2, id);
    }
    assert.match(read('static/css/neko-ui.css'), /\.nk-sticker--stage > \.nk-sticker__svg \{ translate: var\(--nk-sticker-center, none\); \}/);
});
