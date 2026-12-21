'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');
const read = (...parts) => fs.readFileSync(path.join(ROOT, ...parts), 'utf8');
const FORM = read('static', 'js', 'character_card_manager', 'card-form-and-actions.js');

class Element {
    constructor(tag) { Object.assign(this, { tag, dataset: {}, children: [], attributes: {}, listeners: {}, events: [], next: null }); }
    setAttribute(key, value) { this.attributes[key] = value; }
    appendChild(child) { this.children.push(child); return child; }
    after(node) { this.next = node; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    dispatchEvent(event) { this.events.push(event.type); (this.listeners[event.type] || []).forEach(fn => fn(event)); }
}

/** 只取性别那一段，跑在假的 document 上 */
function load(language) {
    const start = FORM.indexOf('const _CARD_GENDER_WORDS');
    const end = FORM.indexOf('function _syncProfileFieldsGridLayout');
    assert.ok(start > 0 && end > start);
    class Event { constructor(type) { this.type = type; } }
    const context = vm.createContext({
        document: { createElement: tag => new Element(tag) },
        window: { i18n: { language }, t: key => key }, Event, FocusEvent: Event,
    });
    const lists = FORM.slice(FORM.indexOf('const _PANEL_SHORT_EMPTY_FIELD_KEYS'), start);
    vm.runInContext(lists + FORM.slice(start, end) + '\nthis.api = { attach: _panelAttachGenderChoice, short: _isShortSingleLineFieldRow };', context);
    return context.api;
}

function field(name, value, language = 'zh-CN') {
    const textarea = Object.assign(new Element('textarea'), { name, value });
    load(language).attach(textarea);
    const buttons = textarea.next ? textarea.next.children : [];
    return { textarea, buttons, pressed: () => buttons.map(button => button.attributes['aria-pressed']) };
}

test('按钮按字段名的语言写出厂的词，并让这一栏自动保存', () => {
    const cases = [
        ['性别', 'zh-CN', '女', '男'], ['性別', 'zh-TW', '女', '男'], ['性別', 'ja', '女性', '男性'],
        ['Gender', 'zh-CN', 'Female', 'Male'], ['Пол', 'en', 'Женский', 'Мужской'], ['Gênero', 'pt', 'Feminino', 'Masculino'],
    ];
    for (const [name, language, female, male] of cases) {
        const { textarea, buttons, pressed } = field(name, '还没想好', language);
        assert.deepEqual(pressed(), ['false', 'false']);
        buttons[1].dispatchEvent({ type: 'click' });
        assert.equal(textarea.value, male);
        assert.deepEqual(pressed(), ['false', 'true']);
        assert.deepEqual(textarea.events, ['input', 'change', 'blur']);
        buttons[0].dispatchEvent({ type: 'click' });
        assert.equal(textarea.value, female);
        assert.deepEqual(pressed(), ['true', 'false']);
    }
});

test('已经是这个性别时再点不改字；手写成别的，两个都不亮', () => {
    const { textarea, buttons, pressed } = field('性别', 'male');
    assert.deepEqual(pressed(), ['false', 'true']);
    buttons[1].dispatchEvent({ type: 'click' });
    assert.equal(textarea.value, 'male');
    assert.deepEqual(textarea.events, []);
    textarea.value = '非二元';
    textarea.dispatchEvent({ type: 'input' });
    assert.deepEqual(pressed(), ['false', 'false']);
});

test('别的栏没有这两个按钮', () => {
    assert.equal(field('性格', '安静').buttons.length, 0);
});

test('性别栏放得下才和别的短栏并排：都只有一个字', () => {
    const { short } = load('zh-CN');
    const row = (name, value, words) => ({
        classList: { contains: () => true },
        querySelector: selector => selector === 'textarea' ? { name, value }
            : words && { children: words.map(textContent => ({ textContent })) },
    });
    assert.equal(short(row('性别', '男', ['女', '男'])), true);
    assert.equal(short(row('性别', '', ['女', '男'])), true);
    assert.equal(short(row('性別', '男性', ['女性', '男性'])), false);
    assert.equal(short(row('性别', '非二元', ['女', '男'])), false);
    assert.equal(short(row('Gender', 'Male', ['女', '男'])), false);
    assert.equal(short(row('Пол', 'Женский', ['Женский', 'Мужской'])), false);
    assert.equal(short(row('年龄', '18')), true);
});

test('三处建字段行的地方都接上了按钮', () => {
    const companion = read('static', 'js', 'character_card_manager', 'card-companion.js');
    assert.equal(FORM.match(/fr\.appendChild\(textareaEl\);\r?\n\s+_panelAttachGenderChoice\(textareaEl\);/g).length, 2);
    assert.match(companion, /fr\.appendChild\(textareaEl\);\r?\n.*_panelAttachGenderChoice\(textareaEl\);/);
});

test('预设文案：男卡用 context 读 _male 那条', () => {
    const source = read('static', 'js', 'character_personality_onboarding.js');
    assert.match(source, /query\.set\('character', this\.currentCharacterName\)/);
    const presetKeys = source.match(/`(\$\{baseKey\}|memory\.characterSelection\.\$\{presetId\})\.[^`]+`/g);
    assert.ok(presetKeys.length >= 4);
    // 预设自己的文案一条都不走普通的 translate
    assert.doesNotMatch(source, /[^.\w]translate\(\s*(`\$\{baseKey\}|`memory\.characterSelection\.\$\{presetId\}|key, fallback\))/);
});

/** 「选择风格」的点击处理，连同它等保存用的函数 */
function styleButton({ connected = () => true } = {}) {
    const slice = (from, to) => {
        const start = FORM.indexOf(from);
        const end = FORM.indexOf(to, start);
        assert.ok(start > 0 && end > start, from);
        return FORM.slice(start, end);
    };
    const log = [];
    const button = new Element('button');
    const context = vm.createContext({
        name: 'Ren', isNew: false, setTimeout, Promise, Map, personalitySelectBtn: button,
        form: { get isConnected() { return connected(); } },
        window: { CharacterPersonalityOnboarding: { openFromSettings: async name => { log.push('open ' + name); } } },
    });
    vm.runInContext(slice('const _catgirlSaves = new Map();', '/** 重读这张卡在后端存着的内容 */')
        + slice("personalitySelectBtn.addEventListener('click'", 'const personalityClearBtn')
        + '\nthis.track = trackCatgirlSave;', context);
    const click = () => { if (!button.disabled) return Promise.all(button.listeners.click.map(fn => fn())); };
    return { log, button, click, track: context.track };
}

const later = (ms, fn) => new Promise(resolve => setTimeout(() => { fn(); resolve(); }, ms));

test('改完性别马上点「选择风格」：等保存有了结果再打开，等的时候点不动', async () => {
    const { log, button, click, track } = styleButton();
    // 失焦的自动保存隔一拍才发出去；存的时候又排进来一次
    setTimeout(() => track('Ren', later(20, () => {
        log.push('saved gender');
        track('Ren', later(10, () => log.push('saved again')));
    })), 0);
    const opening = click();
    assert.equal(button.disabled, true);
    assert.equal(click(), undefined);
    await opening;
    assert.deepEqual(log, ['saved gender', 'saved again', 'open Ren']);
    assert.equal(button.disabled, false);
});

test('保存失败也打开；等的时候面板关了就不打开', async () => {
    const failed = styleButton();
    failed.track('Ren', Promise.reject(new Error('offline'))).catch(() => {});
    await failed.click();
    assert.deepEqual(failed.log, ['open Ren']);
    const closed = styleButton({ connected: () => false });
    await closed.click();
    assert.deepEqual(closed.log, []);
});
