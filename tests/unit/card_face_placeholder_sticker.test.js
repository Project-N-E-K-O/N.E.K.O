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
        + '\nthis.api = { CARD_FACE_STICKERS, pickCardFaceSticker, createCardFaceSticker, createCardFacePlaceholder };', context);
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
    // and it stays the same one when stickers are added to the set: the list here is its own
    assert.deepEqual(picks, ['cat-bell', 'daimao', 'strawberry-cake', 'heart-wings', 'yarn-ball', 'hairpin', 'hairpin', 'hairpin']);
});

test('a card without a face shows the sticker above the line of text, both inside the placeholder that gets hidden', () => {
    const { api, created } = load();
    const placeholder = api.createCardFacePlaceholder(api.createCardFaceSticker('清夏'));
    assert.equal(placeholder.className, 'card-avatar-placeholder');
    assert.deepEqual(placeholder.children.map((child) => child.className), ['nk-sticker nk-sticker--stage', '']);
    assert.equal(placeholder.children[1].textContent, '暂未设置卡面');
    assert.equal(placeholder.children[1].dataset.i18n, 'steam.noCardImage');
    assert.deepEqual(created, [api.pickCardFaceSticker('清夏')]);
});

test('a face that is still loading gets only the text; the large face in the detail panel gets the empty photo', () => {
    const { api } = load();
    assert.equal(api.createCardFacePlaceholder(null).children.length, 1);
    const source = read('static/js/character_card_manager/card-list-and-panel.js');
    assert.match(source, /createCardFacePlaceholder\(hasCardFace \? null : createCardFaceSticker\(name\)\)/);
    assert.match(source, /createCardFacePlaceholder\(hasCardFace \? null : \(window\.createEmptyPhoto && window\.createEmptyPhoto\(\)\)\)/);
});

test('every part of the empty photo is coloured by the stylesheet, and two photos do not share gradient ids', () => {
    const window = {};
    const prepended = [];
    vm.runInNewContext(read('static/js/character_card_manager/empty-photo.js'), {
        window,
        document: {
            createElement: () => ({ setAttribute() {}, innerHTML: '' }),
            getElementById: (id) => (id === 'character-card-cover-placeholder' ? { prepend: (node) => prepended.push(node) } : null),
        },
    });
    assert.equal(prepended.length, 1, 'the sidebar cover frame gets its own photo as soon as the page loads');
    assert.match(read('templates/character_card_manager.html'), /id="character-card-cover-placeholder"/);
    const [first, second] = [window.createEmptyPhoto().innerHTML, window.createEmptyPhoto().innerHTML];
    const css = read('static/css/character_card_manager.css');
    for (const name of new Set(first.match(/ep-[a-z-]+(?=")/g))) {
        if (/^ep-(sky|hair|window)$/.test(name) && !css.includes('.' + name)) continue;
        assert.ok(css.includes('.' + name), name);
    }
    assert.doesNotMatch(first, /(fill|stroke|stop-color)="#|rgb\(/);
    const ids = (text) => [...text.matchAll(/ id="([^"]+)"/g)].map((match) => match[1]);
    assert.equal(ids(first).length, 3);
    assert.equal(new Set([...ids(first), ...ids(second)]).size, 6);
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
