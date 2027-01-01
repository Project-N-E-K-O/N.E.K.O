'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createRequire} = require('node:module');
const root = path.resolve(__dirname, '../..');
const app = createRequire(path.join(root, 'frontend/app-shell/package.json'));
const {JSDOM} = app('jsdom');
const ts = app('typescript');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const capture = ts.transpileModule(read('frontend/app-shell/src/media/app-audio-capture.ts'), {
    compilerOptions: {target:ts.ScriptTarget.ES2020, module:ts.ModuleKind.CommonJS}
}).outputText;
const native = read('static/avatar/avatar-ui-popup.js');

function menu(t, prefix = 'live2d') {
    const w = new JSDOM('<!doctype html><body><div style="display:none"></div></body>', {
        runScripts:'outside-only'
    }).window;
    t.after(() => w.close());
    const popup = w.document.querySelector('div');
    popup.id = prefix + '-popup-mic';
    const calls = [], closes = [];
    const settings = {selectedMicrophoneId:'before', speakerVolume:31, micGain:2};
    Object.assign(w, {
        exports:{}, appState:{...settings}, appConst:{}, appUtils:{}, NekoYui15:{active:false},
        t:key => key, requestAnimationFrame:fn => fn(),
        refreshCoreApiCapability() { calls.push('refresh'); },
        reconcileSelectedSpeakerDevices() { calls.push('reconcile'); },
        appSettings:{saveSettings() { calls.push('save'); }}
    });
    Object.defineProperty(w.navigator, 'mediaDevices', {value:{
        async getUserMedia() { calls.push('capture'); throw Error('synthetic denial'); },
        async getDisplayMedia() { calls.push('screen'); throw Error('synthetic denial'); },
        async enumerateDevices() { calls.push('enumerate'); return []; }
    }});
    w.eval(capture);
    w.exports.init();
    // Exercise the same show token, close animation and icon update as the actual toolbar.
    w.eval(native + '\nwindow.popupMixin = AvatarPopupMixin;');
    class Manager {}
    w.popupMixin.apply(Manager.prototype, prefix, {animationDurationMs:1});
    const manager = w[prefix + 'Manager'] = new Manager();
    manager.updateSeparatePopupTriggerIcon = (key, on) => { if (on === false) closes.push(key); };
    const fire = (name, detail = {day:3, yui15:true}) =>
        w.dispatchEvent(new w.CustomEvent('neko:tutorial-' + name,{detail}));
    const start = () => { fire('started'); w.NekoYui15.active = true; };
    const end = name => { w.NekoYui15.active = false; fire(name); };
    const open = () => manager.showPopup('mic',popup);
    const render = () => w.renderFloatingMicList(popup);
    const unchanged = () => {
        assert.deepEqual(calls,[]);
        for (const [key,value] of Object.entries(settings)) assert.equal(w.appState[key],value);
    };
    return {w, popup, manager, start, end, fire, open, render, unchanged, closes};
}

for (const prefix of ['live2d','vrm','mmd','pngtuber']) {
    test(prefix + ' drops only the tutorial microphone preview on skip', async t => {
        const f = menu(t,prefix);
        f.start();
        await f.open();
        assert.equal(await f.render(),true);
        assert.equal(f.popup.querySelectorAll('button:disabled').length,3);
        f.fire('skipped',{day:3});
        assert.equal(f.popup.style.opacity,'1');
        f.end('skipped');
        assert.deepEqual(f.closes,['mic']);
        await new Promise(resolve => setTimeout(resolve,8));
        assert.equal(f.popup.style.display,'none');
        assert.equal(f.popup.querySelectorAll('button:disabled').length,0);
        f.unchanged();
    });
}

test('completion closes a refreshed lesson menu once, without reopening on repeated cleanup', async t => {
    const f = menu(t);
    f.start();
    await f.open();
    await f.render();
    await f.render();
    f.end('completed');
    f.end('skipped');
    assert.deepEqual(f.closes,['mic']);
    assert.equal(f.popup.childElementCount,0);
    f.unchanged();
});

test('cancellation before the delayed first render retires the native opening', async t => {
    const f = menu(t);
    f.start();
    f.open();
    f.end('ended-without-completion');
    await Promise.resolve();
    assert.deepEqual(f.closes,['mic']);
    assert.equal(await f.render(),false);
    f.unchanged();
});

test('a real menu that was already open keeps its controls through a refresh and completion', async t => {
    const f = menu(t);
    await f.open();
    const control = f.w.document.createElement('input');
    f.popup.append(control);
    f.start();
    await f.render();
    f.end('completed');
    assert.equal(f.popup.firstElementChild,control);
    assert.equal(f.popup.style.opacity,'1');
    assert.deepEqual(f.closes,[]);
    f.unchanged();
});

test('a later native opening and a replacement node with the same ID are not owned by the lesson', async t => {
    for (const replace of [false,true]) {
        const f = menu(t);
        f.start();
        await f.open();
        await f.render();
        f.w.NekoYui15.active = false;
        const next = replace ? f.popup.cloneNode(false) : f.popup;
        if (replace) f.popup.replaceWith(next);
        else {
            f.manager.closePopupById('mic');
            assert.equal(f.popup.childElementCount,0, 'no disabled rows during the next opening');
            await f.open();
        }
        const control = f.w.document.createElement('input');
        next.append(control);
        const before = next.innerHTML;
        f.end('skipped');
        assert.equal(next.innerHTML,before);
        assert.equal(next.lastElementChild,control);
        assert.equal(next.style.opacity,'1');
        assert.deepEqual(f.closes,replace ? [] : ['mic']);
        f.unchanged();
    }
});
