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
    vm.runInContext(lists + FORM.slice(start, end) + '\nthis.api = { attach: _panelAttachGenderChoice, short: _isShortSingleLineFieldRow, pick: _pickCardGender };', context);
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

test('一张卡有几个性别栏时，和后端挑同一个', () => {
    const { pick } = load('en');
    const field = (name, value) => ({ name, value });
    assert.equal(pick([field('性格', '安静'), field('Gender', 'Female'), field('性别', '男')]), '男');
    assert.equal(pick([field('性别', ' '), field('GENDER', 'Male')]), 'Male');
    assert.equal(pick([field('gender', 'Male'), field('Gender', 'Female')]), 'Female');
    assert.equal(pick([field('性格', '安静')]), '');
});

test('三处建字段行的地方都接上了按钮', () => {
    const companion = read('static', 'js', 'character_card_manager', 'card-companion.js');
    assert.equal(FORM.match(/fr\.appendChild\(textareaEl\);\r?\n\s+_panelAttachGenderChoice\(textareaEl\);/g).length, 2);
    assert.match(companion, /fr\.appendChild\(textareaEl\);\r?\n.*_panelAttachGenderChoice\(textareaEl\);/);
});

test('预设文案按这一批预设自己的性别走，晚到的旧响应影响不到现在这一批', async () => {
    const source = read('static', 'js', 'character_personality_onboarding.js');
    const method = (from, to) => source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from)));
    const asked = [];
    const context = vm.createContext({
        URLSearchParams,
        requestJson: async url => { asked.push(url); return replies.shift(); },
        translate: (key, fallback, options) => key + (options ? '_' + options.context : ''),
    });
    const replies = [
        { gender: 'male', presets: [{ preset_id: 'frail' }] },
        { gender: 'female', presets: [{ preset_id: 'frail' }] },
        { presets: [{ preset_id: 'frail' }] },
        {},
    ];
    const picker = vm.runInContext('({' + method('async fetchPresets(', 'async refreshForLocaleChange(') + ','
        + method('translatePreset(preset', 'getPresetHighlights(') + '})', context);
    picker.currentCharacterName = '莲 & 雪';
    const [male, female, unset, none] = [await picker.fetchPresets('en'), await picker.fetchPresets('en'), await picker.fetchPresets(''), await picker.fetchPresets('')];
    assert.equal(new URLSearchParams(asked[0].split('?')[1]).get('character'), '莲 & 雪');
    assert.deepEqual([male, female, unset].map(([preset]) => picker.translatePreset(preset, 'name', '')), ['name_male', 'name', 'name']);
    assert.equal(none.length, 0);
    // 预设自己的文案一条都不走普通的 translate
    assert.doesNotMatch(source, /[^.\w]translate\(\s*(`\$\{baseKey\}|`memory\.characterSelection\.\$\{presetId\})/);
});

/** 「选择风格」的点击处理，连同它等保存用的函数 */
function styleButton({ panel = {} } = {}) {
    const slice = (from, to) => {
        const start = FORM.indexOf(from);
        const end = FORM.indexOf(to, start);
        assert.ok(start > 0 && end > start, from);
        return FORM.slice(start, end);
    };
    const log = [];
    const button = new Element('button');
    // 等的时候面板可能变：open 还开着、closing 正在关、card 现在显示的是哪张卡
    const { open = true, closing = false, card = 'Ren' } = panel;
    const container = {
        isConnected: open,
        closest: () => ({ dataset: { closing: String(closing) } }),
        querySelector: () => card && { _catgirlName: card },
    };
    const context = vm.createContext({
        container, name: 'Ren', isNew: false, setTimeout, Promise, Map, personalitySelectBtn: button,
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

test('打开途中又点了另一张卡：先点的晚到什么都不改，确认不会写到先点的那张', async () => {
    const source = read('static', 'js', 'character_personality_onboarding.js');
    const start = source.indexOf('async openFromSettings(');
    const picker = vm.runInNewContext('({' + source.slice(start, source.indexOf('async waitForStartupBarrier(', start)) + '})', {
        resolveCurrentLanguage: async name => name + '-language',
    });
    const answers = [];
    const asked = [];
    Object.assign(picker, {
        openRunId: 0,
        rendered: [],
        isHomeTutorialInteractionLocked: () => false,
        waitForTutorialFlowToSettle: async () => {},
        fetchPresets: (...args) => { asked.push(args); return new Promise(resolve => answers.push(resolve)); },
        ensureOverlay() {},
        renderStageOne() { this.rendered.push(this.presets); },
        showOverlay() {},
    });
    const first = picker.openFromSettings('Ren');
    const second = picker.openFromSettings('Yui');
    await later(0, () => {});
    answers[1](['second']);
    await second;
    answers[0](['first']);
    await first;
    assert.deepEqual(picker.rendered, [['second']]);
    assert.deepEqual(asked, [['Ren-language', true, 'Ren'], ['Yui-language', true, 'Yui']]);
    const { currentCharacterName, currentLanguage, openReason, presets } = picker;
    assert.deepEqual({ currentCharacterName, currentLanguage, openReason, presets },
        { currentCharacterName: 'Yui', currentLanguage: 'Yui-language', openReason: 'settings', presets: ['second'] });
});

test('保存失败也打开；等的时候面板关了、换了卡就不打开', async () => {
    const failed = styleButton();
    failed.track('Ren', Promise.reject(new Error('offline'))).catch(() => {});
    await failed.click();
    assert.deepEqual(failed.log, ['open Ren']);
    for (const panel of [{ open: false }, { closing: true }, { card: 'Yui' }, { card: '' }]) {
        const left = styleButton({ panel });
        await left.click();
        assert.deepEqual(left.log, []);
    }
});
