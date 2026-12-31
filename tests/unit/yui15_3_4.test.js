'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const app = createRequire(path.join(root, 'frontend/app-shell/package.json'));
const { JSDOM } = app('jsdom');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const base = 'static/tutorial/yui15/';
const copy = (day, lang) => JSON.parse(read(base + 'lessons/0' + day + '/' + lang + '.json'));
const languages = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt'];

async function play(day, opts = {}) {
    const { lang = 'zh-CN', answer, skip, social = 'login', prefix = 'live2d' } = opts;
    const data = copy(day, lang);
    const bank = JSON.parse(read(base + 'dialogue/' + lang + '.json'));
    const page = new JSDOM('<main></main>', { runScripts: 'outside-only' });
    const w = page.window, d = w.document;
    const find = s => d.querySelector(s);
    if (opts.frame) {
        d.body.insertAdjacentHTML('afterbegin', '<img class="y15-room"><section id="yui15-guide"></section>');
        find('#yui15-guide').dataset.frame = opts.frame;
    }
    const spoken = [], actions = [], notes = [], waits = [], relays = [];
    const add = (id, cls = '') => {
        const button = d.createElement('button');
        button.className = cls;
        button.id = prefix + '-' + id;
        d.body.appendChild(button);
        return button;
    };
    Object.assign(w, {
        Yui15Lessons: {}, appState: {},
        nekoSessionControl: { isMicActive: () => !!opts.mic, isScreenSharing: () => !!opts.share },
        nekoSocialHub: social === 'missing' ? null : { handlePrimaryClick: () => true }
    });
    if (!opts.noControls) {
        const arrow = add('arrow', prefix + '-trigger-btn');
        arrow.innerHTML = '<span class="' + prefix + '-trigger-icon-mic"></span>';
        arrow.onclick = () => {
            if (find('.neko-mic-popup-surface')) return find('.neko-mic-popup-surface').remove();
            const popup = d.createElement('div');
            popup.className = 'neko-mic-popup-surface';
            popup.innerHTML = '<button data-neko-mic-main-action="screen" disabled></button>';
            d.body.appendChild(popup);
        };
        add('btn-settings').onclick = () => {
            const panel = d.createElement('section');
            panel.className = 'nk-quick';
            panel.append(add('toggle-proactive-chat'), add('menu-all-settings'));
            d.body.appendChild(panel);
        };
        const lock = add('lock-icon');
        lock.dataset.nkLocked = String(!!opts.locked);
        lock.onclick = () => { lock.dataset.nkLocked = String(lock.dataset.nkLocked !== 'true'); };
        add('btn-goodbye').onclick = () => {
            if (opts.failRest) return;
            const cat = add('btn-return');
            cat.onclick = () => cat.remove();
        };
        const planet = add('btn-social');
        planet.dataset.socialLocked = String(social === 'locked');
        planet.onclick = () => {
            const sel = '.neko-social-hub-layer';
            if (find(sel)) return find(sel).remove();
            const layer = d.createElement('aside');
            layer.className = sel.slice(1);
            const marker = social === 'account' ? 'neko-social-hub-self' : 'neko-social-hub-empty is-' + social;
            layer.innerHTML = '<div class="neko-social-hub-panel"><div class="' + marker + '"></div></div>';
            d.body.appendChild(layer);
        };
    }
    const step = k => { assert.equal(data.steps[k]?.length, 2, k); };
    const t = {
        find, label: k => data.labels[k], line: id => bank['1-' + id].text,
        say: async id => {
            assert.ok(bank['1-' + id]?.duration > 0);
            assert.ok(fs.statSync(path.join(root, 'static/assets/tutorial/yui15', lang, '1-' + id + '.mp3')).size > 0);
            if (opts.frame && (id === 402 || id === 403)) {
                const sign = find('body > .y15-room + .yui15-d04-box');
                assert.ok(sign);
                assert.equal(sign.classList.contains('yui15-d04-open'), id === 403);
                assert.equal(sign.querySelector('b').textContent, data.labels.kitten);
            }
            if (id === 404 && opts.earlyRecall) {
                find('[id$="-btn-return"]').click();
                w.appState.voiceChatActive = true;
            }
            if (id === 405) assert.ok(!w.appState.voiceChatActive, 'composer must be visible before asking');
            spoken.push(id);
        },
        wait: async ms => {
            if (opts.frame && ms === 2200) assert.ok(find('body > .yui15-d04-reveal:not(.yui15-d04-open)'));
            waits.push(ms);
        },
        waitFor: async (cb, timeout) => {
            if (w.appState.voiceChatActive && opts.earlyRecall) {
                assert.ok(timeout > 0 && timeout <= 9000);
                assert.ok(!cb());
                if (opts.earlyRecall === 'timeout') return null;
                w.appState.voiceChatActive = false;
            }
            return cb();
        },
        note: async k => { step(k); notes.push(k); },
        caption: k => { if (k) { step(k); notes.push(k); } },
        prop(node) { find('main').appendChild(node); return () => node.remove(); },
        async relay(k, route, options) {
            step(k); assert.equal(route, 'settings'); relays.push(options.target);
            return k !== skip;
        },
        async act(k, target, options = {}) {
            step(k);
            if (skip === k) return false;
            const node = typeof target === 'string' ? find(target) : target();
            if (!node) return false;
            actions.push(k);
            node.click();
            return options.until ? options.until() : true;
        },
        async practice(k, spec) {
            step(k); assert.equal(spec.action, 'choice');
            assert.equal(spec.messages[0].text, t.line(day === 3 ? 306 : 405));
            const labels = JSON.parse(read('experiments/yui-week/week1-text/' + lang + '.json')).iceOptions[day];
            assert.deepEqual(Array.from(spec.choices, c => c.text), labels.slice(1));
            return { ok: skip !== 'choice', choiceId: answer };
        },
        async closeChat() { actions.push('closeChat'); }
    };
    try {
        w.eval(read(base + 'lessons/0' + day + '.js'));
        const result = await w.Yui15Lessons[day](t);
        assert.equal(find('main').children.length, 0);
        assert.equal(find('.yui15-d04-box'), null);
        return { spoken, actions, notes, waits, relays, afterChat:result?.afterChat };
    } finally {
        w.close();
    }
}

test('opening and closing a native panel keeps the actor and toolbar still', () => {
    const w = new JSDOM('', { runScripts: 'outside-only' }).window;
    try {
        const copyVoice = JSON.parse(read(base + 'dialogue/en.json'));
        w.Yui15Layouts = {};
        for (const day of [3, 4]) {
            w.eval(read(base + 'layouts/0' + day + '.js'));
            const { base: initial, steps, lines } = w.Yui15Layouts[day];
            for (const key of Object.keys(steps)) assert.ok(copy(day, 'en').steps[key]);
            for (const id of Object.keys(lines)) assert.ok(copyVoice['1-' + id]);
            const actor = key => (lines[key] || steps[key])?.actor || initial.actor;
            const groups = day === 3
                ? [['mic', 'showMic', 304, 'closeMic'], ['star', 'proactive', 305, 'settings'], [306, 'choice']]
                : [['lock', 'fade', 403, 'unlock'], ['rest', 404, 'kitty'], [405, 'choice'],
                    ['offer', 'login', 411, 412, 'community', 'offline', 'closeSocial']];
            for (const [first, ...rest] of groups) {
                for (const key of rest) assert.deepEqual(actor(key), actor(first));
            }
        }
    } finally {
        w.close();
    }
});

test('the box is revealed behind the actor and removed before the next scene on both sides', async () => {
    for (const frame of ['left', 'right']) {
        const showing = await play(4, { frame, answer: 'tail' });
        assert.ok(showing.notes.includes('fade'));
        const skipped = await play(4, { frame, skip: 'lock' });
        assert.ok(!skipped.notes.includes('fade'));
    }
});

test('both game and hiding branches use translated React choices and real dialogue IDs', async () => {
    for (const lang of languages) {
        for (const day of [3, 4]) {
            const item = copy(day, lang), reference = copy(day, 'zh-CN');
            for (const key of ['labels', 'steps']) assert.deepEqual(Object.keys(item[key]), Object.keys(reference[key]));
            assert.ok([item.title, item.intro, item.outro, ...Object.values(item.steps).flat(),
                ...Object.values(item.labels)].every(v => typeof v === 'string' && v.trim()));
        }
        const cheer = await play(3, { lang, answer: 'cheer' });
        assert.deepEqual(cheer.spoken, [309, 302, 303, 304, 305, 306, 307, 308]);
        assert.deepEqual(cheer.actions, ['mic', 'closeMic', 'star', 'settings', 'closeChat']);
        assert.deepEqual(cheer.relays, ['chat', 'frequencyLow', 'topics', 'close']);
        const quiet = await play(3, { lang, answer: 'hush' });
        assert.deepEqual(quiet.spoken, [309, 302, 303, 304, 305, 306]);
        assert.ok(quiet.waits.includes(3300));
        assert.equal(quiet.afterChat, 'text');
        assert.equal(cheer.afterChat, undefined);
        const box = await play(4, { lang, answer: 'meow' });
        assert.deepEqual(box.spoken, [401, 402, 403, 404, 405, 407, 408, 411, 412]);
        assert.deepEqual(box.actions, ['lock', 'unlock', 'rest', 'kitty', 'closeChat', 'offer', 'closeSocial']);
        const tail = await play(4, { lang, answer: 'tail', social: 'account' });
        assert.deepEqual(tail.spoken, [401, 402, 403, 404, 405, 406, 408]);
        assert.ok(tail.notes.includes('community'));
    }
});

test('skips, missing controls and unconfirmed transitions never pretend to succeed', async () => {
    const skipped = await play(3, { skip: 'choice', answer: 'cheer' });
    assert.equal(skipped.spoken.at(-1), 306);
    assert.deepEqual((await play(3, { skip: 'settings' })).relays, []);
    assert.deepEqual((await play(3, { skip: 'chat' })).relays, ['chat', 'close']);
    assert.ok(!(await play(3, { noControls: true })).notes.includes('showMic'));
    for (const opts of [{ locked: true }, { mic: true }, { share: true }, { noControls: true }]) {
        const r = await play(4, opts);
        assert.ok(!r.actions.includes('rest') && !r.spoken.includes(404));
        if (opts.locked) assert.ok(!r.actions.includes('unlock'));
    }
    for (const opts of [{ skip: 'rest' }, { failRest: true }]) {
        const r = await play(4, opts);
        assert.ok(!r.actions.includes('kitty') && !r.spoken.includes(404));
    }
    assert.equal((await play(4, { skip: 'kitty' })).spoken.at(-1), 404);
    for (const social of ['locked', 'missing', 'loading', 'offline']) {
        const r = await play(4, { social, skip: 'choice', answer: 'tail' });
        assert.equal(r.spoken.at(-1), 408);
        assert.ok(!r.spoken.includes(406));
        if (['locked', 'missing'].includes(social)) assert.ok(!r.actions.includes('offer'));
        if (social === 'locked') assert.ok(r.notes.includes('charging'));
    }
});

test('avatar types use the same visible return and mic controls', async () => {
    for (const prefix of ['live2d', 'mmd', 'vrm', 'pngtuber']) {
        assert.ok((await play(3, { prefix })).actions.includes('closeMic'));
        assert.ok((await play(4, { prefix })).actions.includes('kitty'));
    }
});

test('only the new lesson keeps the quick settings layout during a tutorial', () => {
    const w = new JSDOM('', { runScripts: 'outside-only' }).window;
    try {
        const layout = w.eval(read('static/avatar/avatar-ui-popup.js') + '\nsettingsPopupLayout');
        w.NekoAvatarMenu = { buildQuickPanel() {} };
        w.isInTutorial = true;
        assert.equal(layout(), 'legacy');
        w.NekoYui15 = { active: true };
        assert.equal(layout(), 'quick');
        w.NekoYui15.active = false;
        assert.equal(layout(), 'legacy');
        w.isInTutorial = false;
        assert.equal(layout(), 'quick');
    } finally { w.close(); }
});

test('production voice menu preview opens no devices and does not change normal operation', async () => {
    const ts = app('typescript');
    const js = ts.transpileModule(read('frontend/app-shell/src/media/app-audio-capture.ts'), {
        compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS }
    }).outputText;
    const w = new JSDOM('<div id="live2d-popup-mic" style="display:flex;opacity:1"></div>',
        { runScripts: 'outside-only' }).window;
    const calls = [];
    try {
        Object.assign(w, {
            exports: {}, appState: {}, appConst: {}, appUtils: {}, NekoYui15: { active: true },
            t: key => key, refreshCoreApiCapability() { calls.push('refresh'); },
            reconcileSelectedSpeakerDevices() { calls.push('reconcile'); }
        });
        Object.defineProperty(w.navigator, 'mediaDevices', { value: {
            async getUserMedia() { calls.push('capture'); throw Error('synthetic device denial'); },
            async getDisplayMedia() { calls.push('screen'); throw Error('synthetic device denial'); },
            async enumerateDevices() { calls.push('enumerate'); return []; }
        } });
        w.eval(js); w.exports.init();
        const popup = w.document.querySelector('#live2d-popup-mic');
        assert.equal(await w.renderFloatingMicList(popup), true);
        const buttons = Array.from(popup.querySelectorAll('button'));
        assert.deepEqual(buttons.map(b => b.dataset.nekoMicMainAction), ['screen', 'device', 'speaker-device']);
        for (const button of buttons) {
            assert.equal(button.disabled, true);
            button.dispatchEvent(new w.MouseEvent('mouseenter'));
            button.click();
        }
        assert.deepEqual(calls, []);
        w.console = { log() {}, warn() {}, error() {} };
        w.NekoYui15.active = false;
        await w.renderFloatingMicList(popup);
        assert.ok(calls.includes('capture'));
    } finally { w.close(); }
});

test('early recall waits for the composer before the day four choice and can time out', async () => {
    const ready = await play(4, {earlyRecall:'ready', answer:'meow'});
    assert.ok(ready.spoken.includes(407));
    assert.ok(!ready.actions.includes('kitty'));
    const late = await play(4, {earlyRecall:'timeout'});
    assert.equal(late.spoken.at(-1), 404);
    assert.ok(!late.actions.includes('kitty'));
});

test('goodbye can hide the composer only while day four is at rest or calling back', async () => {
    const vm = require('node:vm');
    const source = read(base + 'runtime.js');
    async function run(day, cue, options = {}) {
        let poll, asleep = !options.awake;
        const events = new Map();
        const root = {
            crypto: options.basic ? { getRandomValues: a => a.fill(17) } : { randomUUID: () => 'test' },
            t: key => key,
            nekoTheaterRuntime: { isActive: () => options.theater && root.appState.voiceChatActive },
            addEventListener(type, handler) { events.set(type, handler); },
            appState: { voiceChatActive: !!options.initial },
            nekoSessionControl: {
                isMicActive: () => !!options.mic, isMicRecording: () => !!options.live,
                isScreenSharing: () => !!options.screen
            },
            nekoWindowRole: {}, nekoTerminalControl: { isReadonly: () => !!options.readOnly && root.appState.voiceChatActive },
            isNekoGoodbyeModeActive: () => asleep,
            Yui15View: { create: () => ({ layer: { dataset: cue }, paint() {} }) },
            Yui15Performance: { create: () => ({ setMuted() {}, dispose() {} }) },
            Yui15Steps: { create: () => ({ intro() {}, finish() {}, api: { closeChat() {} } }) }
        };
        root.top = root;
        const url = 'https://lesson.invalid/';
        const document = {
            currentScript: { src: url + base + 'runtime.js' }, documentElement: { lang: 'en' },
            createElement: () => ({}), head: { appendChild(node) { node.onload(); } }
        };
        vm.runInNewContext(source, {
            window: root, document, URL, location: { href: url }, AbortController, AbortSignal,
            fetch: async () => ({ ok: true, json: () => ({ title: 'Test' }) }),
            setInterval(cb) { poll = cb; return 1; }, clearInterval() {}, setTimeout, clearTimeout
        });
        root.Yui15Lessons[day] = async () => {
            const recall = day === 4 && (cue.step === 'rest' || cue.step === 'kitty' || cue.line === '1-404');
            assert.equal(root.NekoYui15.holdingRecall, recall && asleep &&
                !options.mic && !options.live && !options.screen);
            root.appState.voiceChatActive = true;
            root.appState.isRecording = !!options.recording;
            root.appState.voiceStartPending = !!options.pending;
            root.nekoWindowRole.leaving = !!options.leaving;
            if (options.returning) {
                events.get('neko:cat-return-commit')?.();
                asleep = false;
                if (options.nextLine) cue.line = options.nextLine;
                if (options.settle) events.get('neko:cat-return-' + options.settle)?.();
            }
            poll();
        };
        assert.equal(root.NekoYui15.holdingRecall, false);
        const result = await root.NekoYui15.run(day);
        assert.equal(root.appState.voiceChatActive, true);
        assert.equal(root.NekoYui15.holdingRecall, false);
        return result.status;
    }
    for (const cue of [{ step: 'rest' }, { line: '1-404' }, { step: 'kitty' }, { step: 'outro' }, { step: '' }, {}]) {
        assert.equal(await run(4, cue), 'completed');
        assert.equal(await run(4, cue, { returning: true }), 'completed', JSON.stringify(cue));
        for (const extra of [{ awake: true }, { mic: true }, { live: true }, { screen: true },
            { pending: true }, { recording: true }, { settle: 'abort' }, { settle: 'complete' }]) {
            assert.equal(await run(4, cue, { returning: true, ...extra }), 'cancelled');
        }
        for (const key of ['mic', 'live', 'screen', 'recording', 'pending', 'leaving', 'readOnly', 'initial', 'awake']) {
            assert.equal(await run(4, cue, { [key]: true }), 'cancelled', key);
        }
    }
    assert.equal(await run(4, { step: 'kitty' }, { basic: true }), 'completed');
    assert.equal(await run(4, { step: 'kitty' }, { theater: true }), 'cancelled');
    assert.equal(await run(3, { step: 'rest' }), 'cancelled');
    // The return ball is hidden before the avatar and composer finish restoring.
    assert.equal(await run(4, { line: '1-404' }, { returning: true, nextLine: '1-405' }), 'completed');
    assert.equal(await run(4, { line: '1-404' }, {
        returning: true, nextLine: '1-405', settle: 'abort'
    }), 'cancelled');
    assert.equal(await run(4, { step: 'choice' }), 'cancelled');
    assert.equal(await run(4, { step: '', line: '1-405' }), 'cancelled');
    assert.equal(await run(3, { step: 'outro' }), 'cancelled');
});
