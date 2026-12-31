'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = new vm.Script(readFileSync(join(__dirname, '../../static/tutorial/encounter-host.js'), 'utf8'),
    { filename: 'encounter-host.js' });
const flush = () => new Promise(resolve => setImmediate(resolve));

// Run the production host and drive only its DOM, theater, and chat boundaries.
async function scene({ desktop = false, manual = false, finish = {}, enabled = true, motion = false, reduced = false } = {}) {
    const w = new EventTarget();
    const events = [], calls = [], opens = [];
    const timers = new Map();
    const animations = [], media = Object.assign(new EventTarget(), { matches: !reduced });
    if (motion) w.matchMedia = query => {
        assert.equal(query, '(prefers-reduced-motion: no-preference)');
        return media;
    };
    const origin = 'https://example.invalid';
    const owner = { name:'Yui', uid:'avatar', identityEpoch:1 };
    const stage = { name:'invitation', finishedStory:true, answer:'one', returning:false };
    let frame, dialog, receive, uncover;
    class Node extends EventTarget {
        classList = {
            values:new Set(), toggle() {}, has(name) { return this.values.has(name); },
            add(...names) { for (const name of names) this.values.add(name); },
            remove(...names) { for (const name of names) this.values.delete(name); },
        };
        animate(keys, options) {
            const animation = { node:this, keys, options, cancel() { this.cancelled = true; } };
            animations.push(animation);
            return animation;
        }
        children = [];
        append(...nodes) { this.children.push(...nodes); }
        setAttribute() {}
        focus() { if (enabled) document.activeElement = this; }
        showModal() {}
        close() {}
        remove() { if (this === dialog) dialog = null; }
    }
    const input = Object.assign(new Node(), { value:'draft', getClientRects:()=>[{}], closest:()=>null });
    const actor = Object.assign(new Node(), { getClientRects:()=>[{}], opacity:'.65' });
    const document = {
        documentElement:{ lang:'en' }, body:new Node(), querySelector:()=>null,
        getElementById:id => id === 'live2d-container' ? actor :
            id === 'neko-encounter' ? dialog : id === 'react-chat-window-root'
            ? { querySelector:() => input } : null,
        createElement(tag) {
            const el = new Node();
            if (tag === 'dialog') dialog = el;
            if (tag === 'iframe') {
                frame = el;
                el.contentWindow = {
                    location: { get href() { return el.src; } }, document:{getElementById:()=>null},
                    candy: {ready:Promise.resolve(), state:()=>stage}, focus() {}, postMessage() {},
                };
            }
            return el;
        },
    };
    const cover = new Promise(resolve => { uncover = resolve; });
    Object.assign(w, {
        top:w, t:key=>key, appState:{lanlan_name:owner.name, socket:{readyState:1}},
        __NEKO_IS_ELECTRON_PET__:desktop, appChatAvatarState:{getIdentity:()=>owner},
        nekoTerminalControl:{urlQuery:()=>'tid=t&pid=p'},
        nekoLocalMutationSecurity:{getMutationHeaders:()=>({'X-CSRF-Token':'fixture'})},
        NekoYui15Cover:{hold() {}, settled:()=>cover},
        reactChatWindowHost:{openWindow() { opens.push('web'); return {opened:true}; }},
        nekoTheaterMarket:{open() { opens.push('selector'); return true; }},
        nekoCrossWindowBus:{
            subscribe(_, fn) { receive = fn; return () => { receive = null; }; },
            publish(_, p) { opens.push(p.action); return {ok:true}; },
        },
    });
    w.addEventListener('neko:yui15-curtain-chat', e => events.push(structuredClone(e.detail)));
    source.runInNewContext({
        window:w, document, getComputedStyle:node=>node, location:{origin, pathname:'/',protocol:'https:',search:''},
        URL, URLSearchParams, Headers, AbortController, CustomEvent, crypto:require('node:crypto').webcrypto,
        WebSocket:{OPEN:1}, MutationObserver:class {disconnect() {}},
        setTimeout(fn, ms) { timers.set(fn, ms); return fn; }, clearTimeout:fn=>timers.delete(fn),
        async fetch(url, options) {
            const action = url.split('/').at(-1);
            calls.push([action, JSON.parse(options.body).choice]);
            return { ok:true, json:async()=>({ok:true, lanlan_name:owner.name, character_uid:owner.uid,
                ...(action === 'begin' ? {ticket:'play'} : {status:'pending', ...finish})}) };
        },
    });
    const runId = 'yui15-episode';
    const finished = manual ? w.NekoTutorialEncounter.open() :
        w.NekoTutorialEncounter.playFinale({runId, lang:'en'});
    if (manual) await dialog.children[0].children.at(-1).children.at(-1).onclick();
    await flush();
    const id = new URL(frame.src).searchParams.get('runId');
    frame.dispatchEvent(new Event('load'));
    await flush();
    const post = (type, choice) => w.dispatchEvent(Object.assign(new Event('message'), {
        origin, source:frame.contentWindow, data:{type:'neko:tutorial-'+type, runId:id, episode:'rain-v1', choice},
    }));
    const carry = async choice => {
        stage.answer = choice === 'a' ? 'one' : 'two';
        stage.returning = true;
        post('curtain',choice);
        post('curtain',choice);
        await flush();
        // Dispose and resolve the existing finale before the cover releases.
        for (const [fn,ms] of timers) if (ms <= 32) { timers.delete(fn); void fn(); }
        await flush();
    };
    const ack = (opened, session = id, senderRole = 'compact-chat') => receive?.({
        senderRole, payload:{action:'tutorial_encounter_chat_ready', runId:session, opened},
    });
    return {stage, post, carry, finished, events, calls, opens, owner, ack, input, document,
        actor, frame, dialog, animations, timers, media, pagehide:() => w.dispatchEvent(new Event('pagehide')),
        reopen:() => w.NekoTutorialEncounter.playFinale({runId:'yui15-replay'}),
        close:()=>dialog.children.find(n=>n.className==='encounter-close').onclick(), reveal:async()=>{uncover(); await flush();}};
}

test('opening the rehearsal during voice chat never suspends the call or its vision feed', t => {
    const { JSDOM } = require('jsdom');
    const dom = new JSDOM('<body></body>', {url:'https://example.invalid/?encounter=rain-v1', runScripts:'outside-only'});
    t.after(() => dom.window.close());
    const w = dom.window;
    const notices = [];
    w.showStatusToast = text => notices.push(text);
    w.t = key => key;
    w.HTMLDialogElement.prototype.showModal = () => {};
    w.HTMLDialogElement.prototype.close = () => {};
    const holds = [];
    w.addEventListener('neko:home-tutorial-features-suppressed', e => holds.push(e.detail.active));
    source.runInContext(dom.getInternalVMContext());
    w.document.dispatchEvent(new w.Event('DOMContentLoaded'));
    for (const flag of ['voiceChatActive', 'isRecording', 'voiceStartPending', 'isMicStarting']) {
        w.isMicStarting = flag === 'isMicStarting';
        w.appState = w.isMicStarting ? {} : {[flag]:true};
        w.NekoTutorialEncounter.open();
        assert.deepEqual(notices.splice(0), ['tutorialEncounter.requiresTextChat'], flag);
        w.document.getElementById('neko-encounter-entry').click();
        assert.deepEqual(notices.splice(0), ['tutorialEncounter.requiresTextChat'], flag);
        assert.deepEqual(holds, [], flag);
        assert.equal(w.document.getElementById('neko-encounter'), null);
    }
    w.isMicStarting = false;
    w.appState = {};
    w.NekoTutorialEncounter.open();
    assert.deepEqual(notices, []);
    assert.deepEqual(holds, [true]);
    w.dispatchEvent(new w.Event('pagehide'));
    assert.deepEqual(holds, [true,false]);
});

test('manual rehearsal pauses proactive chat for the lifetime of the dialog without releasing other owners', t => {
    const { JSDOM } = require('jsdom');
    const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
    const sourceText = flatDomainScript('static/app/app-proactive.js');
    for (const exit of ['close', 'pagehide', 'failed', 'overlap']) {
        const dom = new JSDOM('<body></body>', {url:'https://example.invalid/', runScripts:'outside-only'});
        t.after(() => dom.window.close());
        const w = dom.window;
        w.t = key => key;
        w.appConst = {};
        const state = w.appState = {proactiveChatEnabled:true, proactiveNewsChatEnabled:true,
            proactiveChatInterval:15, proactiveChatBackoffLevel:0, _proactiveSchedulerInitialized:true};
        w.HTMLDialogElement.prototype.showModal = () => { if (exit === 'failed') throw Error('unavailable'); };
        w.HTMLDialogElement.prototype.close = () => {};
        w.eval(sourceText);
        source.runInContext(dom.getInternalVMContext());
        w.scheduleProactiveChat();
        const other = active => w.dispatchEvent(new w.CustomEvent('neko:home-tutorial-features-suppressed',
            {detail:{source:'yui15-finale',active}}));
        assert.ok(state.proactiveChatTimer);
        w.NekoTutorialEncounter.open();
        if (exit !== 'failed') {
            assert.ok(w.document.getElementById('neko-encounter'));
            assert.equal(w.appProactive.canTriggerProactively(), false);
            assert.equal(state.proactiveChatTimer, null);
            if (exit === 'overlap') other(true);
            if (exit === 'pagehide') w.dispatchEvent(new w.Event('pagehide'));
            else w.document.querySelector('#neko-encounter .nk-btn--ghost').click();
            if (exit === 'overlap') {
                assert.equal(state.proactiveChatTimer, null);
                other(false);
            }
        }
        assert.equal(w.document.getElementById('neko-encounter'), null);
        assert.ok(state.proactiveChatTimer);
        assert.equal(w.appProactive.canTriggerProactively(), true);
        w.stopProactiveChatSchedule();
    }
});

test('explicit Web carry follows the cover and actual input focus, only once', async () => {
    const s = await scene();
    await s.carry('a');
    assert.deepEqual(structuredClone(await s.finished), {status:'completed',chat:true});
    assert.deepEqual(s.opens, []);
    assert.deepEqual(s.events, []);
    await s.reveal();
    assert.equal(s.document.activeElement, s.input);
    assert.equal(s.input.value, 'draft');
    assert.deepEqual(s.calls, [['begin', undefined],['finish','a']]);
    assert.deepEqual(s.events,[{branch:'A',runId:'yui15-episode',uid:'avatar'}]);
});

test('desktop delivery requires the compact window receipt for this run', async () => {
    const s = await scene({desktop:true});
    s.stage.name = 'end';
    s.stage.done = true;
    s.stage.answer = 'two';
    s.post('selector');
    assert.deepEqual(s.opens,['selector']);
    assert.deepEqual(s.events,[]);
    await s.carry('b');
    await s.reveal();
    assert.deepEqual(s.opens,['selector','tutorial_encounter_open_chat']);
    s.ack(true, 'old');
    s.ack(true, undefined, 'pet');
    await flush();
    assert.deepEqual(s.events, []);
    s.ack(true);
    s.ack(true);
    await flush();
    assert.deepEqual(s.events,[{branch:'B',runId:'yui15-episode',uid:'avatar'}]);
});

test('skip, curtain close and merely browsing the selector never signal chat', async () => {
    for (const mode of ['skip','close','selector']) {
        const s = await scene();
        s.stage.finishedStory = mode !== 'skip';
        if (mode === 'selector') {
            Object.assign(s.stage,{name:'end', done:true});
            s.post('selector');
        }
        s.close();
        await s.reveal();
        assert.equal((await s.finished).status,mode === 'skip' ? 'skipped' : 'completed');
        assert.deepEqual(s.events, []);
        assert.equal(s.calls.length,1);
    }
});

test('failed finish, refused focus, stale owner and negative receipt never signal', async () => {
    for (const options of [{finish:{status:'expired'}},{finish:{character_uid:'other'}},
        {enabled:false},{desktop:true},{desktop:true,switched:true}]) {
        const s = await scene(options);
        await s.carry('b');
        await s.reveal();
        if (options.switched) s.owner.identityEpoch++;
        s.ack(!!options.switched);
        await flush();
        assert.deepEqual(s.events, []);
    }
});

test('standalone rehearsal can still open the composer without a daily lesson event', async () => {
    const s = await scene({manual:true});
    await s.carry('a');
    await s.reveal();
    assert.deepEqual(s.opens,['web']);
    assert.deepEqual(s.events,[]);
});

test('a late desktop acknowledgment cannot revive a previous play after a second one closed', async () => {
    const s = await scene({desktop:true});
    await s.carry('a');
    await s.reveal();
    const next = s.reopen();
    s.close();
    assert.equal((await next).status,'skipped');
    s.ack(true);
    await flush();
    assert.deepEqual(s.events,[]);
});

test('approved B return dissolves the stage before revealing the real actor and opening chat', async () => {
    const s = await scene({motion:true,desktop:true});
    assert.equal(s.animations.length,0);
    await s.carry('b');
    await s.reveal();
    const [actor, curtain] = s.animations;
    assert.equal(actor.node,s.actor);
    assert.equal(curtain.node,s.dialog);
    assert.equal(curtain.options.duration,560);
    assert.equal(actor.options.duration,curtain.options.duration);
    assert.equal(curtain.keys[1].offset,actor.keys[1].offset);
    assert.deepEqual(Array.from(curtain.keys,k=>Number(k.opacity)),[1,0,0]);
    assert.deepEqual(Array.from(actor.keys,k=>Number(k.opacity)),[0,0,.65]);
    assert.equal(s.frame.inert,true);
    assert.ok(s.dialog.classList.has('encounter-returning'));
    assert.deepEqual(s.opens,[]);
    assert.deepEqual(s.events,[]);
    curtain.onfinish();
    await flush();
    assert.ok(s.animations.every(a=>a.cancelled));
    assert.equal(s.frame.inert,false);
    assert.ok(!s.dialog.classList.has('encounter-returning'));
    assert.deepEqual(structuredClone(await s.finished),{status:'completed',chat:true});
    assert.deepEqual(s.opens,['tutorial_encounter_open_chat']);
    assert.deepEqual(s.events,[]);
    s.ack(true);
    await flush();
    assert.deepEqual(s.events.map(e=>e.branch),['B']);
    assert.equal(s.timers.size,0);
});

test('reduced motion, manual rehearsal, failed finish and closing without carry skip the dissolve', async () => {
    for (const options of [{reduced:true},{manual:true},{finish:{status:'expired'}},{leave:true}]) {
        const s = await scene({motion:true,...options});
        if (options.leave) s.close();
        else await s.carry('a');
        await s.reveal();
        assert.equal(s.animations.length,0);
        assert.equal(s.events.length,Number(!!options.reduced));
    }
});

test('closing or losing the page during the dissolve releases both layers without opening chat', async () => {
    for (const cancel of ['close','pagehide']) {
        const s = await scene({motion:true});
        await s.carry('a');
        s[cancel]();
        assert.ok(s.animations.every(a=>a.cancelled));
        assert.equal(s.timers.size,0);
        await s.reveal();
        assert.deepEqual(s.opens,[]);
        assert.deepEqual(s.events,[]);
        assert.equal((await s.finished).status,cancel==='close'?'completed':'cancelled');
    }
});

test('motion changes, a suspended timeline or actor replacement cannot strand the desktop', async () => {
    for (const change of ['motion','timeout','replaced']) {
        const s = await scene({motion:true});
        await s.carry('a');
        if (change==='motion') s.media.dispatchEvent(new Event('change'));
        if (change==='timeout') [...s.timers].find(([,ms])=>ms>560 && ms<900)[0]();
        if (change==='replaced') {
            s.owner.identityEpoch++;
            s.animations.at(-1).onfinish();
        }
        await s.reveal();
        assert.ok(s.animations.every(a=>a.cancelled));
        assert.equal(s.timers.size,0);
        assert.equal(s.events.length,Number(change!=='replaced'));
        assert.equal(s.opens.length,s.events.length);
    }
});
