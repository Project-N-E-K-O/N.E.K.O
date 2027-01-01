'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { EventEmitter } = require('node:events');
const { JSDOM } = require('jsdom');

const asset = file => readFileSync(join(__dirname, '../../static/tutorial/yui15', file), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

// Drive the real player and runtime with a manual audio clock. Keep the sofa's
// geometry, replacing only canvas painting and the host's Live2D scene.
function fixture(t, lang = 'zh-CN', reduced = false) {
    const { window: w } = new JSDOM('<!doctype html><body></body>', {
        url: 'http://localhost/', runScripts: 'outside-only', pretendToBeVisual: true
    });
    t.after(() => w.close());
    const doc = w.document, labels = require('../../static/locales/' + lang + '.json').tutorial15;
    const frames = new Set(), requests = [], layers = {}, head = {left: 100, right: 200, top: 150, bottom: 250};
    let audio, skips = 0;
    w.i18n = {language: lang};
    w.t = key => key === 'tutorial15.skip' ? labels.skip : key;
    w.matchMedia = () => ({matches: reduced});
    w.Yui15Scene = {actor: () => head, room() {}, follow: () => () => {}};
    w.eval(asset('sofa.js'));
    const {layout} = w.Yui15Sofa;
    w.Yui15Sofa = {...w.Yui15Sofa, create({part}) {
        return layers[part] = {
            canvas: doc.createElement('canvas'), draws: 0, destroyed: 0,
            draw(state) {
                this.draws++;
                this.state = {...state};
                return this.box = layout(state);
            },
            destroy() { this.destroyed++; }
        };
    }};
    w.nekoFramePacing = {requestPacedFrame(fn) {
        frames.add(fn);
        return () => frames.delete(fn);
    }};
    w.Audio = class {
        currentTime = 0;
        play() { audio = this; }
        pause() { this.paused = true; }
        removeAttribute(key) { delete this[key]; }
        load() {}
    };
    w.fetch = async (url, opts) => {
        requests.push([url, opts.body]);
        return {ok: true, json: () => require('../../static/tutorial/yui15/dialogue/' + lang + '.json')};
    };
    doc.head.appendChild(doc.createElement('style')).textContent = asset('guide.css');
    Object.defineProperty(doc, 'currentScript', {value: {src: '/static/tutorial/yui15/runtime.js'}});
    doc.head.appendChild = node => queueMicrotask(() => node.onload());
    for (const file of ['performance.js', 'seat.js', 'runtime.js']) w.eval(asset(file));

    const api = w.NekoYui15;
    function open(clip, owner = new w.AbortController()) {
        w.dispatchEvent(new w.CustomEvent('neko:yui15-seat-start', {
            detail: {clip, signal: owner.signal, skip() { skips++; owner.abort(); }}
        }));
        return owner;
    }
    async function play(id) {
        const controller = new w.AbortController();
        const done = api.playSeat(id, {signal: controller.signal});
        await flush();
        const track = audio, line = api.getLine(id);
        assert.equal(api.seatActive, true);
        assert.equal(new URL(track.src).pathname, '/static/assets/tutorial/yui15/' + lang + '/0-' + id + '.mp3');
        function at(seconds) {
            track.currentTime = seconds;
            for (const next of [...frames]) if (frames.delete(next)) next();
            assert.deepEqual(layers.back.state, layers.front.state);
            return layers.front.box;
        }
        async function end() {
            track.onended();
            assert.equal(await done, true);
            assert.equal(api.seatActive, false);
        }
        return {at, end, done, controller, track, line};
    }
    return {w, doc, open, play, labels, layers, frames, requests, head,
        get skips() { return skips; },
        get caption() { return doc.querySelector('#yui15-seat [aria-live]'); },
        get skip() { return doc.querySelector('#yui15-seat button'); }};
}

test('both answers lead to the same seated wait without moving the sofa with the actor', async t => {
    for (const answer of [1602, 1603]) {
        const f = fixture(t);
        const owner = f.open();
        const ask = await f.play(1601);
        const {front, back} = f.layers;
        const initial = front.box, placement = front.canvas.style.transform;
        assert.ok(initial.seatX < initial.freeX);
        assert.equal(f.caption.textContent, ask.line.cues[0][1]);
        await ask.end();
        assert.ok(f.caption.hidden && !f.caption.textContent && f.skip.isConnected);

        const reaction = await f.play(answer);
        f.head.left = 810;
        f.head.right = 910;
        reaction.at(reaction.line.duration * .75);
        await reaction.end();
        const settled = front.box;
        assert.ok(settled.seatY > initial.seatY);
        assert.equal(front.canvas.style.transform, placement);
        assert.equal(back.canvas.style.transform, placement);
        const question = await f.play(1604);
        assert.equal(front.box.seatY, settled.seatY);
        await question.end();
        assert.ok(f.caption.hidden && !f.caption.textContent);
        f.w.dispatchEvent(new f.w.Event('resize'));
        assert.ok(front.box.seatX > front.box.freeX);
        assert.notEqual(front.canvas.style.transform, placement);
        const skip = f.skip;
        skip.click();
        assert.ok(owner.signal.aborted);
        assert.equal(f.doc.querySelector('#yui15-seat, canvas'), null);
        const draws = front.draws;
        skip.click();
        f.w.dispatchEvent(new f.w.Event('resize'));
        assert.equal(f.skips, 1);
        assert.equal(front.draws, draws);
        assert.equal(front.destroyed, 1);
        assert.equal(back.destroyed, 1);
    }
});

function candyAt(f) {
    const image = f.doc.querySelector('body > img.y15-seat-candy');
    assert.ok(image && !image.hidden);
    const [x,y,angle] = image.style.transform.match(/-?\d+(?:\.\d+)?(?=px|deg)/g).map(Number);
    const h = parseFloat(image.style.height);
    return {x:x+h*.44*186/273, y:y+h*.44, angle, h, spot:image.dataset.spot};
}

test('each dub arches the cushion before its own surprise, then lands with decreasing bounce', async t => {
    for (const lang of ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt']) {
        const f = fixture(t, lang);
        const owner = f.open(1604);
        const {line, at, done} = await f.play(1605);
        assert.equal(f.skip.textContent, f.labels.skip);
        assert.equal(f.caption.textContent, line.cues[0][1]);
        const [cue, phrase] = line.cues[1];
        assert.equal(at(0).bump, 0);
        assert.ok(at(.52).bump >= .5, lang);
        assert.equal(f.doc.querySelector('.y15-seat-candy').hidden, true);
        assert.ok(at(cue - .12).bump > .7, lang);
        assert.equal(at(cue).tagRect, null);
        assert.equal(f.caption.textContent, phrase);
        const takeoff = candyAt(f);
        assert.equal(takeoff.spot, 'cushion');
        at(cue + .25);
        const apex = candyAt(f);
        assert.ok(apex.y < takeoff.y, lang);
        assert.equal(at(cue + .54).bump, 0);
        const impact = candyAt(f);
        at(cue + .675);
        const rebound = candyAt(f);
        assert.ok(apex.x < impact.x && impact.x < rebound.x);
        assert.ok(apex.y < rebound.y && rebound.y < impact.y);
        assert.equal(f.doc.querySelector('.y15-seat-shadow').hidden, false);
        owner.abort();
        assert.equal(await done, false);
        assert.equal(f.doc.querySelector('.y15-seat-candy, .y15-seat-shadow'), null);
    }
});

test('the compact reply bar leaves room for all three diminishing hops at desktop and small sizes', t => {
    for (const [width,height] of [[1919,1079],[1280,720],[1024,680]]) {
        const f = fixture(t), {w} = f;
        w.innerWidth = width;
        w.innerHeight = height;
        const bar = {left:width*.647-215,right:width*.647+215,top:height*.729-27,bottom:height*.729+27};
        w.NekoYui15Chat = {obstacles:() => [bar]};
        w.Yui15ActorFrame = {create:() => ({place:() => true})};
        const owner = new w.AbortController(), line = new w.AbortController();
        const seat = w.Yui15Seat.create({signal:owner.signal,clip:1604});
        const tick = seat.begin('0-1605',{duration:3,cues:[[0,'A'],[1.8,'B']]},line.signal);
        function sample(age) {
            tick(1.8+age);
            const {x,y,h} = candyAt(f);
            assert.ok(x > bar.left && x < bar.right);
            assert.ok(y-h*.32 > bar.bottom && y+h*.6 < height);
            return y;
        }
        const start = sample(0), up = sample(.12), first = sample(.23), down = sample(.36);
        const land = sample(.54), second = sample(.675), third = sample(.88);
        assert.ok(start > up && up > first && first < down && down < land);
        assert.ok(land-first > height*.03);
        assert.ok(first < second && second < third && third < land);
        assert.ok(Math.abs(sample(1)-land) < .001);
        line.abort();
        owner.abort();
    }
});

test('a single lollipop passes out of frame and stays hidden until the chosen hiding place', async t => {
    const f = fixture(t, 'ja');
    const held = [];
    f.w.Yui15Performance = {...f.w.Yui15Performance, holdCandy(signal, peek) {
        held.push(peek);
        const release = () => held.push('released');
        signal.addEventListener('abort', release, {once:true});
        return () => { signal.removeEventListener('abort',release); release(); };
    }};
    const owner = f.open();
    const ask = await f.play(1601);
    const image = f.doc.querySelector('.y15-seat-candy');
    assert.match(image.src, /\/avatar-tools\/lollipop\/primary-icon\.png$/);
    assert.equal(f.w.getComputedStyle(image).pointerEvents, 'none');
    ask.at(.32);
    const offered = candyAt(f);
    assert.equal(offered.spot, 'offer');
    ask.at(ask.line.duration - .24);
    assert.ok(candyAt(f).x > offered.x);
    await ask.end();
    assert.ok(image.hidden);
    for (const id of [1602, 1604]) {
        const close = await f.play(id);
        close.at(close.line.duration / 2);
        assert.ok(image.hidden);
        await close.end();
        assert.ok(image.hidden && f.caption.hidden);
    }
    assert.deepEqual(held, [false, 'released', true]);
    const found = await f.play(1606);
    assert.deepEqual(held, [false, 'released', true, 'released']);
    found.at(found.line.duration - .12);
    assert.equal(candyAt(f).spot, 'ear');
    assert.equal(f.layers.front.box.tagRect, null);
    assert.equal(f.doc.querySelector('#yui15-seat bdi, #yui15-seat input'), null);
    assert.equal(f.doc.querySelectorAll('.y15-seat-candy').length, 1);
    found.track.onended();
    await flush();
    assert.ok(!image.hidden && f.w.NekoYui15.seatActive);
    f.skip.click();
    assert.equal(await found.done, false);
    assert.ok(owner.signal.aborted && !image.isConnected && !f.frames.size);
    assert.equal(f.doc.body.textContent, '');
    for (const [url, body] of f.requests) {
        assert.equal(url, '/static/tutorial/yui15/dialogue/ja.json');
        assert.equal(body, undefined);
    }
    assert.equal(f.w.localStorage.length + f.w.sessionStorage.length, 0);
});

test('ear reveal follows the left mesh, camera and CSS canvas scale, and tolerates model removal', t => {
    const f = fixture(t), {w} = f;
    const owner = new w.AbortController(), line = new w.AbortController();
    const stage = w.Yui15Seat.create({signal:owner.signal, clip:1604});
    Object.assign(f.head, {left:420,right:600,top:240,bottom:430});
    let x = 160, dx = 0;
    w.live2dManager = {
        modelName:'yui-lolita',
        pixi_app: {renderer:{screen:{width:500,height:400}},view:{getBoundingClientRect() {
            return {left:10,top:6,width:1000,height:800};
        }}},
        currentModel: {
            worldTransform:{apply:p => ({x:p.x+4, y:p.y})},
            internalModel: {
                localTransform:{apply:p => ({x:p.x+3,y:p.y})},
                getDrawableBounds(id) {
                    return {x:id === 'ArtMesh169' ? 220 : x,y:84,width:10,height:40};
                }
            }
        }
    };
    w.NekoLive2DPresenceMotion = {presentedView:() => ({scale:1.25,x:dx,y:0})};
    const tick = stage.begin('0-1606', {duration:4,cues:[[0,'A'],[1.6,'B'],[2.3,'C']]},line.signal);
    tick(.22);
    const twitch = candyAt(f);
    tick(.52);
    assert.ok(twitch.angle > candyAt(f).angle + 30);
    tick(2.4);
    const seen = candyAt(f);
    assert.ok(Math.abs(seen.x - (440 - seen.h*.27)) < .01);
    assert.ok(Math.abs(seen.y - (216 - seen.h*.13)) < .01);
    assert.ok(seen.y < f.head.top && seen.x < f.head.left);
    x += 12;
    dx += 3;
    tick(2.5);
    assert.ok(Math.abs(candyAt(f).x - seen.x - 36) < .01);
    w.live2dManager.currentModel.destroyed = true;
    tick(2.6);
    assert.ok(candyAt(f).y < f.head.top);
    w.Yui15Scene.actor = () => null;
    tick(2.7);
    assert.ok(f.doc.querySelector('.y15-seat-candy').hidden);
    owner.abort();
    line.abort();
});

test('saved question restores peeking, reduced motion shows a static find and abort releases immediately', async t => {
    for (const id of [1605,1606]) {
        const f = fixture(t, 'en', true);
        let peek = false;
        f.w.Yui15Performance = {...f.w.Yui15Performance, holdCandy(signal, value) {
            peek = value;
            return () => { peek = false; };
        }};
        const owner = f.open(1604);
        await flush();
        assert.equal(peek,true);
        const clip = await f.play(id);
        assert.equal(peek,false);
        const fixed = candyAt(f);
        assert.equal(fixed.spot, id === 1605 ? 'cushion' : 'ear');
        for (const time of [.22,.52,clip.line.duration-.1]) {
            assert.equal(clip.at(time).bump, 0);
            assert.deepEqual(candyAt(f),fixed);
        }
        clip.track.onended();
        await flush();
        assert.deepEqual(candyAt(f),fixed);
        owner.abort();
        assert.equal(await clip.done,false);
        assert.equal(f.doc.querySelector('.y15-seat-candy, .y15-seat-shadow'),null);
    }
});

test('a saved question can be skipped without a recording, even after cancelled loading', async t => {
    const f = fixture(t);
    f.open().abort();
    await flush();
    assert.equal(f.doc.querySelector('#yui15-seat, canvas'), null);
    f.open();
    await flush();
    assert.equal(f.w.NekoYui15.seatActive, false);
    assert.ok(f.caption.hidden);
    assert.equal(f.w.getComputedStyle(f.doc.querySelector('#yui15-seat')).pointerEvents, 'none');
    assert.equal(f.w.getComputedStyle(f.skip).pointerEvents, 'auto');
    f.skip.click();
    assert.equal(f.doc.querySelector('#yui15-seat, canvas'), null);
});

test('a prepared meeting keeps its lines, subtitles and voice across an in-page language change', async t => {
    for (const lang of ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt']) {
        const f = fixture(t, lang);
        const api = f.w.NekoYui15;
        const owner = new f.w.AbortController();
        await api.prepareSeat(lang, owner.signal);
        f.open(1601, owner);
        const first = await f.play(1601);
        await first.end();
        const nextLang = lang === 'en' ? 'zh-CN' : 'en';
        f.w.i18n.language = nextLang;
        f.w.dispatchEvent(new f.w.Event('localechange'));
        const lines = JSON.parse(asset('dialogue/' + lang + '.json'));
        for (const id of [1602, 1604, 1605]) {
            const original = lines['0-' + id];
            assert.equal(api.getLine(id)?.text, original.text);
            const track = await f.play(id);
            assert.equal(f.caption.textContent, original.cues[0][1]);
            await track.end();
        }
        owner.abort();
        assert.equal(api.getLine(1601), null);
        const fresh = JSON.parse(asset('dialogue/' + nextLang + '.json'));
        f.w.fetch = async url => {
            assert.ok(url.includes('dialogue/' + nextLang + '.json'));
            return {ok:true, json: () => fresh};
        };
        const next = f.open(1601);
        await flush();
        assert.equal(api.getLine(1601).text, fresh['0-1601'].text);
        next.abort();
    }
});

test('a reply takes over immediately while the shared meeting assets are still pending', async t => {
    const f = fixture(t);
    const api = f.w.NekoYui15, fetch = f.w.fetch;
    let release;
    const loading = new Promise(resolve => { release = resolve; });
    f.w.fetch = (...args) => loading.then(() => fetch(...args));
    const owner = f.open();
    const line = new f.w.AbortController();
    const first = api.playSeat(1601, {signal: line.signal});
    line.abort();
    const released = !api.seatActive;
    const reply = api.playSeat(1602);
    // Give the interrupted clip a turn to finish before resolving the bank.
    const interrupted = await Promise.race([first, flush().then(() => 'pending')]);
    release();
    await flush();
    assert.equal(released, true);
    assert.equal(interrupted, false);
    assert.equal(api.seatActive, true, 'stale cleanup must not clear the replacement clip');
    assert.equal(f.caption.textContent, api.getLine(1602).cues[0][1]);
    assert.equal(f.requests.length, 1);
    owner.abort();
    assert.equal(await reply, false);
    assert.equal(api.seatActive, false);
    assert.equal(f.frames.size, 0);
    assert.equal(f.doc.querySelector('#yui15-seat'), null);
});

test('a waiting meeting excludes other lessons until the owner releases the scene', async t => {
    const f = fixture(t);
    const api = f.w.NekoYui15, owner = f.open();
    let launches = 0;
    f.w.NekoTutorialEncounter = {playFinale() { launches++; return {status: 'completed'}; }};
    f.w.addEventListener('neko:yui15-seat-interrupt', () => owner.abort(), {once: true});
    await flush();
    assert.equal(api.seatActive, false);
    assert.ok(f.skip.isConnected);
    assert.equal((await api.run(15, {replay: true})).status, 'cancelled');
    assert.equal(launches, 0);
    api.cancel();
    assert.equal(owner.signal.aborted, true);
    assert.equal(f.skip, null);
    assert.equal((await api.run(15, {replay: true})).status, 'completed');
    assert.equal(launches, 1);
});

test('an early answer stops only the recording and reduced motion keeps the second phrase still', async t => {
    const f = fixture(t, 'en', true);
    const {view, original} = cameraRig(t, f);
    const owner = f.open();
    const ask = await f.play(1601);
    const late = [...f.frames];
    ask.controller.abort();
    assert.equal(await ask.done, false);
    assert.ok(ask.track.paused && f.caption.hidden && f.skip.isConnected);
    assert.equal(f.frames.size, 0);
    const answer = await f.play(1603);
    const cue = answer.line.cues[1][0];
    for (let ms = -400; ms <= 800; ms += 20) assert.equal(answer.at(cue + ms / 1000).press, 0);
    assert.deepEqual(view(), original);
    for (const stale of late) stale();
    assert.equal(f.caption.textContent, answer.line.cues[1][1]);
    await answer.end();
    owner.abort();
});

// Exercise the actual Live2D projection against an identity renderer. A frame
// observed in draw() can change, but its matrix must never be saved on the model.
function cameraRig(t, {w, head}, right = false) {
    const cx = w.innerWidth * (right ? .77 : .23), cy = 225;
    Object.assign(head, {left: cx - 45, right: cx + 45, top: cy - 45, bottom: cy + 45});
    const identity = {a: 1, b: 0, c: 0, d: 1, tx: 0, ty: 0};
    const internal = new EventEmitter();
    internal.drawingMatrix = {...identity};
    internal.draw = function () { return {...this.drawingMatrix}; };
    const model = {internalModel: internal, x: cx, y: cy};
    const renderer = {screen: {width: w.innerWidth, height: w.innerHeight},
        globalUniforms: {uniforms: {projectionMatrix: identity}}};
    w.live2dManager = {
        currentModel: model, pixi_app: {renderer},
        getHeadScreenRectInfo: () => ({rect: head}),
        getModelScreenBounds: () => ({...head, bottom: 720}),
        beginLipSync: () => true, endLipSync() {}, setMouth() {}
    };
    w.NekoFaceBridge = {face: {model, opts: {}}};
    w.NekoFace = class { speak() {} drawFrame() {} onAudio() {} destroy() {} };
    w.NekoPresence = {sample: () => ({}), apply() {}};
    const coordinator = {
        getActiveSession({capability}) { return capability === 'motion' ? this.motion : null; },
        acquire({owner}) { return this.motion = {owner, id: Symbol()}; },
        release(id) { if (this.motion?.id === id) this.motion = null; }
    };
    w.AvatarPerformance = {getDefaultCoordinator: () => coordinator};
    const errors = [], cameras = [];
    w.addEventListener('error', event => { errors.push(event.message); event.preventDefault(); });
    t.after(() => assert.deepEqual(errors, []));
    w.eval(asset('../../live2d/live2d-presence-motion.js'));
    const motion = w.NekoLive2DPresenceMotion;
    w.NekoLive2DPresenceMotion = {...motion, create(...args) {
        const camera = motion.create(...args);
        cameras.push(camera);
        return camera;
    }};
    function view() {
        const m = internal.draw();
        assert.deepEqual(internal.drawingMatrix, identity);
        assert.deepEqual([model.x, model.y], [cx, cy]);
        return {x: cx * m.a + m.tx, y: cy * m.d + m.ty, scale: m.a};
    }
    function sample(clip, at) {
        clip.at(at);
        internal.emit('beforeModelUpdate');
        clip.at(at + .01);
        return view();
    }
    return {view, sample, cameras, coordinator, original: view()};
}

function liveResponseRig(t, reduced = false) {
    const f = fixture(t, 'zh-CN', reduced), {w} = f;
    const camera = cameraRig(t,f);
    const raf = new Map();
    let id = 0;
    w.requestAnimationFrame = fn => { raf.set(++id,fn); return id; };
    w.cancelAnimationFrame = key => raf.delete(key);
    function step(ms) {
        const now = w.performance.now()+ms;
        for (const [key,fn] of [...raf]) if (raf.delete(key)) fn(now);
        return camera.view();
    }
    function reply(owner) {
        w.dispatchEvent(new w.CustomEvent('neko:yui15-seat-response',{detail:{signal:owner.signal}}));
    }
    return {f,raf,step,reply,...camera};
}

test('only the current second wait yields its eyes to a live reply and keeps its seat without a reveal', async t => {
    const {f,raf,step,reply,coordinator,original,view} = liveResponseRig(t);
    const {w,doc} = f;
    const owner = f.open();
    const closing = await f.play(1602);
    await closing.end();
    const closed = coordinator.motion;
    assert.equal(closed?.owner,'yui15');
    reply(owner);
    assert.equal(coordinator.motion,closed);
    assert.equal(raf.size,0);

    const question = await f.play(1604);
    await question.end();
    const peeking = coordinator.motion;
    assert.equal(peeking?.owner,'yui15');
    assert.notEqual(peeking,closed);
    const seated = view(), sofa = f.layers.front.canvas.style.transform;
    reply(new w.AbortController());
    assert.equal(coordinator.motion,peeking);
    assert.equal(raf.size,0);

    let mouthWrites = 0;
    const manager = w.live2dManager;
    manager.beginLipSync = manager.setMouth = manager.endLipSync = () => { mouthWrites++; };
    reply(owner);
    assert.equal(coordinator.motion,null);
    assert.equal(manager.currentModel.internalModel.listenerCount('beforeModelUpdate'),0);
    const live = coordinator.motion = {owner:'neko-face'};
    manager.hasActiveLipSync = () => true;
    const halfway = step(240), listening = step(680);
    assert.ok(seated.scale < halfway.scale && halfway.scale < listening.scale);
    assert.ok(listening.x > seated.x && listening.y < seated.y);
    assert.equal(raf.size,0);
    reply(owner);
    assert.equal(raf.size,0);
    assert.deepEqual(step(6000),listening);
    assert.equal(f.layers.front.canvas.style.transform,sofa);
    assert.equal(f.layers.front.box.bump,0);
    assert.ok(doc.querySelector('.y15-seat-candy').hidden && doc.querySelector('.y15-seat-shadow').hidden);
    assert.ok(f.skip.isConnected && f.caption.hidden && !f.caption.textContent);
    assert.equal(w.NekoYui15.seatActive,false);
    owner.abort();
    assert.equal(doc.querySelector('#yui15-seat, .y15-seat-candy, canvas'),null);
    assert.deepEqual(view(),original);
    assert.equal(mouthWrites,0);
    assert.equal(coordinator.motion,live);
});

test('a restored custom answer stops on skip and respects the reduced motion preference', async t => {
    for (const reduced of [false,true]) {
        const {f,raf,step,reply,coordinator,original,view} = liveResponseRig(t,reduced);
        const owner = f.open(1604);
        await flush();
        reply(owner);
        assert.ok(!coordinator.motion);
        assert.equal(raf.size, reduced ? 0 : 1);
        const pending = [...raf.values()];
        if (reduced) assert.deepEqual(step(220),original);
        else assert.notDeepEqual(step(220),original);
        assert.ok(f.doc.querySelector('.y15-seat-candy').hidden);
        f.skip.click();
        assert.ok(owner.signal.aborted && !f.skip);
        assert.equal(raf.size,0);
        for (const late of pending) late(f.w.performance.now()+400);
        reply(owner);
        assert.equal(raf.size,0);
        assert.deepEqual(view(),original);
        assert.equal(f.doc.querySelector('#yui15-seat, .y15-seat-candy, canvas'),null);
    }
});

test('the seated projection keeps the face clear of the fixed toolbar', t => {
    const f = fixture(t);
    const {w, doc, head} = f;
    w.innerWidth = 1000;
    w.innerHeight = 800;
    const {view, original} = cameraRig(t, f, true);
    Object.assign(head, {left: 740, right: 860, top: 200, bottom: 330});
    const manager = w.live2dManager;
    manager.getModelDrawableScreenRects = () => [head];
    const canvas = manager.pixi_app.view = doc.createElement('canvas');
    canvas.getBoundingClientRect = () => new w.DOMRect(0, 0, 1000, 800);
    const rail = doc.body.appendChild(doc.createElement('div'));
    rail.id = 'live2d-floating-buttons';
    rail.getBoundingClientRect = () => new w.DOMRect(670, 225, 54, 55);
    const camera = w.NekoLive2DPresenceMotion.create(manager, {seated: true});
    t.after(() => camera.destroy());
    assert.ok(camera.apply({near: .91, side: -.22, bob: .46}));
    assert.ok(view().scale > 1);
    const v = w.NekoLive2DPresenceMotion.presentedView(manager.currentModel);
    assert.ok(v.scale * head.left + v.x >= rail.getBoundingClientRect().right);
    assert.ok(v.scale * head.right + v.x <= w.innerWidth);
    assert.equal(rail.style.cssText, '');
    camera.destroy();
    assert.deepEqual(view(), original);
});

test('typing in another window preserves the seated shot, but real input still takes over', async t => {
    const f = fixture(t);
    const {w, doc} = f;
    w.nekoChatSurfaceProtocol = {};
    const {view, original} = cameraRig(t, f);
    const manager = w.live2dManager;
    const canvas = manager.pixi_app.view = doc.createElement('canvas');
    const owner = f.open();
    const question = await f.play(1601);
    await question.end();
    const waiting = view();
    assert.notDeepEqual(waiting, original);
    w.dispatchEvent(new w.Event('blur'));
    assert.deepEqual(view(), waiting);
    canvas.dispatchEvent(new w.Event('wheel'));
    assert.deepEqual(view(), original);
    owner.abort();

    const ordinary = w.NekoLive2DPresenceMotion.create(manager);
    t.after(() => ordinary.destroy());
    assert.ok(ordinary.apply({near: .8}));
    assert.notDeepEqual(view(), original);
    w.dispatchEvent(new w.Event('blur'));
    assert.deepEqual(view(), original);
});

test('one seated shot spans both waits and stays on the actor’s original side', async t => {
    for (const right of [false, true]) {
        const f = fixture(t);
        const {view, sample, original, cameras} = cameraRig(t, f, right);
        const owner = f.open();
        const ask = await f.play(1601);
        assert.deepEqual(view(), original);
        await ask.end();
        const waiting = view();
        assert.ok(waiting.scale > 1.35);
        const reaction = await f.play(right ? 1603 : 1602);
        assert.deepEqual(view(), waiting);
        assert.ok(sample(reaction, reaction.line.duration*.75).scale > waiting.scale);
        sample(reaction, reaction.line.duration - .02);
        await reaction.end();
        const seated = view();
        assert.equal(seated.x > f.w.innerWidth / 2, right);
        assert.equal(f.layers.front.box.seatX > f.layers.front.box.freeX, right);
        // The actor can be one model frame behind the audio end event.
        function stillSeated() {
            const next = view();
            assert.ok(Math.hypot(next.x - seated.x, next.y - seated.y) < 1);
            assert.ok(Math.abs(next.scale - seated.scale) < .005);
        }
        const wait = await f.play(1604);
        stillSeated();
        await wait.end();
        stillSeated();
        const find = await f.play(right ? 1605 : 1606);
        stillSeated();
        const cue = find.line.cues[1][0];
        if (right) {
            const lift = sample(find, cue + .16);
            const dip = sample(find, cue + .5);
            assert.ok(dip.y > lift.y + 20);
        } else {
            assert.ok(sample(find, find.line.duration-.02).scale > seated.scale);
        }
        await find.end();
        assert.deepEqual(view(), original);
        owner.abort();
        assert.equal(cameras.length, 1);
        assert.equal(cameras[0].canStart(), false);
    }
});

test('an answer at 0.25 s carries the opening camera motion into either reaction', async t => {
    const reference = fixture(t);
    const uninterrupted = cameraRig(t, reference);
    const owner = reference.open();
    const question = await reference.play(1601);
    question.at(.45);
    const expected = uninterrupted.view();
    await question.end();
    owner.abort();

    for (const id of [1602, 1603]) {
        const f = fixture(t);
        const {view, original} = cameraRig(t, f);
        const meeting = f.open();
        const ask = await f.play(1601);
        ask.at(.25);
        const before = view();
        assert.ok(before.scale > original.scale && before.scale < expected.scale);
        ask.controller.abort();
        assert.equal(await ask.done, false);
        assert.deepEqual(view(), before);
        const answer = await f.play(id);
        assert.deepEqual(view(), before, 'the first frame must match the interrupted question');
        answer.at(.20);
        assert.deepEqual(view(), expected, 'keep moving at the uninterrupted rate');
        await answer.end();
        meeting.abort();
    }
});

test('skipping a waiting scene destroys the projected view before another owner takes over', async t => {
    const f = fixture(t);
    const {view, original, cameras} = cameraRig(t, f);
    f.open();
    const ask = await f.play(1601);
    await ask.end();
    assert.notDeepEqual(view(), original);
    f.skip.click();
    assert.deepEqual(view(), original);
    assert.equal(cameras[0].canStart(), false);
});

test('a motion owner vetoes the shot on entry or during a wait, without a later camera restart', async t => {
    for (const onEntry of [true, false]) {
        const f = fixture(t);
        const {view, original, coordinator} = cameraRig(t, f);
        const other = {owner: 'preview', id: Symbol()};
        if (onEntry) coordinator.motion = other;
        const owner = f.open();
        const ask = await f.play(1601);
        await ask.end();
        if (!onEntry) {
            assert.notDeepEqual(view(), original);
            coordinator.motion = other;
        }
        assert.deepEqual(view(), original);
        assert.equal(coordinator.motion, other);
        coordinator.motion = null;
        const next = await f.play(1602);
        next.at(1);
        assert.deepEqual(view(), original);
        await next.end();
        owner.abort();
    }
});

// Real actor-frame placement over the same synthetic desktop model. Start from
// the opposite edge so fallback to the old position is observable.
function trayRig(t) {
    const f = fixture(t);
    const {w, doc} = f;
    cameraRig(t, f, true);
    const manager = w.live2dManager, model = manager.currentModel;
    const canvas = doc.createElement('canvas');
    canvas.getBoundingClientRect = () => ({left:0,top:0,width:w.innerWidth,height:w.innerHeight});
    const stage = {
        x:0, y:0,
        position: {set(x,y) { stage.x = x; stage.y = y; }},
        scale: {x:1, y:1, set(x,y) { this.x = x; this.y = y; }}
    };
    Object.assign(manager.pixi_app, {stage, view:canvas});
    model.parent = stage;
    model.getBounds = () => manager.getModelScreenBounds();
    manager.getHeadScreenAnchor = () => ({
        x:model.x * stage.scale.x + stage.x, y:model.y * stage.scale.y + stage.y
    });
    const anchors = [];
    w.NekoYui15Chat = {place(point) { anchors.push(point && {...point}); }};
    w.eval(asset('actor-frame.js'));
    const pose = () => [stage.x,stage.y,stage.scale.x,stage.scale.y];
    return {f, manager, canvas, anchors, pose, original:pose()};
}

// The room, drawing camera and parent stage share a single frame clock. The
// room's own completion is controllable so a late repaint can't hide a cut.
function exitRig(t) {
    const rig = trayRig(t), {f,manager,canvas} = rig, {w} = f;
    installRoom(f);
    const frames = new Map(), backgrounds = [];
    let time = 0, id = 0;
    Object.defineProperty(w.performance,'now',{value:() => time});
    w.requestAnimationFrame = callback => { frames.set(++id,callback); return id; };
    w.cancelAnimationFrame = key => frames.delete(key);
    const step = ms => {
        time += ms;
        for (const [key,fn] of [...frames]) if (frames.delete(key)) fn(time);
    };
    w.Yui15Scene.leave = (image,ms,signal) => new Promise(resolve => {
        backgrounds.push({image,ms,signal,resolve});
        signal.addEventListener('abort',resolve,{once:true});
    });
    manager.getHeadScreenRectInfo = () => {
        const {x,y} = manager.getHeadScreenAnchor();
        return {rect:{left:x-45,right:x+45,top:y-45,bottom:y+45}};
    };
    function shown() {
        const matrix = manager.currentModel.internalModel.draw();
        const head = manager.getHeadScreenAnchor();
        return {x:head.x*matrix.a + matrix.tx, scale:manager.pixi_app.stage.scale.x*matrix.a};
    }
    function leave(owner) {
        let promise;
        w.dispatchEvent(new w.CustomEvent('neko:yui15-seat-exit', {
            detail:{signal:owner.signal, waitUntil(work) { promise = work; }}
        }));
        return promise;
    }
    return {...rig,canvas,frames,backgrounds,step,shown,leave};
}

test('a live answer eases out of the actual seated projection without refitting the sofa to the desktop', async t => {
    const {f,pose,anchors,original,frames,backgrounds,step,shown,leave} = exitRig(t);
    const {w,doc} = f;
    const desktop = shown();
    const tray = new w.AbortController();
    doc.body.classList.add('neko-day1-systray-intro-open');
    w.Yui15Seat.prepare(tray.signal);
    const image = checkRoom(f,true);
    const owner = f.open(1604);
    await flush();
    tray.abort();
    w.dispatchEvent(new w.CustomEvent('neko:yui15-seat-response',{detail:{signal:owner.signal}}));
    step(660);
    const near = shown(), seat = pose();
    const {front,back} = f.layers;
    const location = front.canvas.style.transform;
    assert.ok(near.scale > seat[2] && near.x < desktop.x);
    assert.equal(leave(new w.AbortController()),undefined);
    assert.equal(backgrounds.length,0);
    const done = leave(owner);
    assert.equal(done,leave(owner));
    assert.equal(backgrounds.length,1);
    assert.equal(backgrounds[0].ms,560);
    assert.equal(backgrounds[0].image,image);
    assert.deepEqual(shown(),near);
    let last = near;
    for (let i=1; i<=28; i++) {
        step(20);
        const sample = shown();
        assert.ok(sample.x >= last.x - .25 && sample.x <= desktop.x + .25);
        assert.ok(sample.x - last.x < (desktop.x-near.x)*.15);
        assert.ok(sample.scale <= last.scale + .001 && sample.scale >= desktop.scale);
        assert.equal(front.canvas.style.transform,location);
        assert.equal(back.canvas.style.transform,location);
        assert.equal(front.canvas.style.opacity,back.canvas.style.opacity);
        if (i === 14) {
            assert.equal(Number(front.canvas.style.opacity),.5);
            assert.notDeepEqual(pose(),seat);
            assert.notDeepEqual(pose(),original);
        }
        last = sample;
    }
    assert.equal(front.canvas.style.opacity,'0');
    assert.deepEqual(shown(),desktop);
    assert.deepEqual(pose(),original);
    await flush();
    assert.equal(anchors.length,1);
    assert.ok(image.isConnected);
    backgrounds[0].resolve();
    await done;
    assert.ok(backgrounds[0].signal.aborted);
    checkRoom(f,false);
    assert.equal(anchors.at(-1),null);
    owner.abort();
    assert.equal(frames.size,0);
    assert.equal(front.destroyed,1);
    assert.equal(back.destroyed,1);
    assert.equal(doc.querySelector('#yui15-seat, .y15-seat-candy, canvas'),null);
});

test('both recorded discoveries finish their existing candy hold before the shared 560 ms exit', async t => {
    for (const id of [1605,1606]) {
        const {f,original,pose,backgrounds,step,shown,leave} = exitRig(t);
        const owner = f.open(1604);
        const clip = await f.play(id);
        clip.at(clip.line.duration-.1);
        const seat = pose();
        const image = f.doc.querySelector('.y15-seat-candy');
        assert.equal(image.dataset.spot,id === 1605 ? 'cushion' : 'ear');
        clip.track.onended();
        await flush();
        step(400);
        assert.ok(!image.hidden);
        step(501);
        assert.equal(await clip.done,true);
        assert.ok(image.hidden && f.doc.querySelector('.y15-seat-shadow').hidden);
        assert.deepEqual(pose(),seat);
        const start = shown();
        const done = leave(owner);
        backgrounds[0].resolve();
        step(280);
        assert.ok(image.hidden);
        assert.ok(shown().x > start.x);
        assert.equal(Number(f.layers.back.canvas.style.opacity),.5);
        step(280);
        await done;
        assert.deepEqual(pose(),original);
        assert.equal(f.layers.front.canvas.style.opacity,'0');
        owner.abort();
        assert.equal(leave(owner),undefined);
    }
});

test('skip, manual control and reduced motion settle immediately, including when room fade is pending', async t => {
    for (const how of ['skip','wheel','reduced','toggle']) {
        const {f,manager,canvas,pose,original,anchors,frames,step,backgrounds,leave} = exitRig(t);
        const {w} = f;
        let reduced = how === 'reduced';
        w.matchMedia = () => ({matches:reduced});
        const owner = f.open(1604);
        await flush();
        const done = leave(owner);
        assert.ok(done);
        const stale = [...frames.values()];
        if (reduced) assert.equal(backgrounds.length,0);
        else {
            step(180);
            assert.equal(backgrounds.length,1);
            if (how === 'skip') f.skip.click();
            if (how === 'wheel') {
                manager._live2DWheelZoomGeneration = 1;
                canvas.dispatchEvent(new w.Event('wheel'));
            }
            if (how === 'toggle') {
                reduced = true;
                step(16);
            }
        }
        await flush();
        assert.deepEqual(pose(),original);
        assert.equal(frames.size,0);
        checkRoom(f,false);
        await done;
        if (!reduced) assert.ok(backgrounds[0].signal.aborted);
        owner.abort();
        for (const late of stale) late(590);
        assert.equal(frames.size,0);
        assert.deepEqual(pose(),original);
        assert.deepEqual(anchors,[{x:.647,y:.729},null]);
        assert.equal(f.doc.querySelector('#yui15-seat, .y15-seat-candy, canvas'),null);
    }
});

test('a failed backdrop cannot cancel the actor tween, and a suspended renderer has a bounded exit', async t => {
    for (const suspended of [false,true]) {
        const {f,pose,original,frames,step,leave} = exitRig(t);
        const {w} = f, owner = f.open(1604);
        await flush();
        const start = pose();
        if (!suspended) {
            w.Yui15Scene.leave = () => { throw new Error('room retired'); };
            const done = leave(owner);
            step(280);
            assert.notDeepEqual(pose(),start);
            assert.notDeepEqual(pose(),original);
            step(280);
            await done;
        } else {
            const timers = new Set();
            w.setTimeout = (fn,ms) => {
                const timer = {fn,ms};
                timers.add(timer);
                return timer;
            };
            w.clearTimeout = timer => timers.delete(timer);
            const done = leave(owner);
            // No RAF or room completion. The deadline must retire all owners.
            const last = [...timers].sort((a,b) => b.ms-a.ms)[0];
            assert.ok(last.ms > 560 && last.ms < 1000);
            last.fn();
            await done;
            assert.equal(timers.size,0);
        }
        assert.deepEqual(pose(),original);
        checkRoom(f,false);
        assert.equal(frames.size,0);
        owner.abort();
    }
});

test('the tray hands its live placement to either story branch until the meeting ends', async t => {
    for (const id of [1602,1603]) {
        const {f, manager, pose, anchors, original} = trayRig(t);
        const tray = new f.w.AbortController();
        const pending = f.w.Yui15Seat.prepare(tray.signal);
        const framed = pose();
        const head = manager.getHeadScreenAnchor();
        assert.equal(f.doc.querySelector('#yui15-seat, canvas'), null);
        assert.ok(Math.abs(head.x / f.w.innerWidth - .471) < .001);
        assert.ok(Math.abs(head.y / f.w.innerHeight - .334) < .001);
        assert.equal(framed[2], 1.11);
        assert.deepEqual(anchors, [{x:.647, y:.729}]);
        const owner = f.open(1601);
        const question = await f.play(1601);
        tray.abort();
        pending.dispose();
        await question.end();
        assert.deepEqual(pose(), framed);
        const {front} = f.layers;
        const transform = front.canvas.style.transform;
        assert.ok(front.box.seatX < front.box.freeX);
        const answer = await f.play(id);
        answer.at(answer.line.duration * .75);
        await answer.end();
        const wait = await f.play(1604);
        await wait.end();
        assert.deepEqual(pose(), framed);
        assert.equal(front.canvas.style.transform, transform);
        assert.equal(anchors.length, 1, 'waiting must not move a user-adjusted bar');
        const find = await f.play(id === 1602 ? 1605 : 1606);
        find.at(find.line.duration - .1);
        assert.equal(candyAt(f).spot, id === 1602 ? 'cushion' : 'ear');
        assert.equal(front.box.tagRect, null);
        await find.end();
        assert.deepEqual(pose(), framed);
        owner.abort();
        assert.deepEqual(pose(), original);
        assert.deepEqual(anchors, [{x:.647,y:.729}, null]);
    }
});

test('tray cancellation restores immediately and a saved hiding wait yields to a manual zoom', async t => {
    const {f, pose, anchors, original, manager, canvas} = trayRig(t);
    const tray = new f.w.AbortController();
    f.w.Yui15Seat.prepare(tray.signal);
    tray.abort();
    assert.deepEqual(pose(), original);
    assert.equal(anchors.at(-1), null);
    f.open(1604);
    await flush();
    const {front} = f.layers;
    assert.equal(front.box.sit, 1);
    assert.equal(front.state.side, 'left');
    assert.ok(f.caption.hidden);
    assert.notDeepEqual(pose(), original);
    manager._live2DWheelZoomGeneration = 1;
    canvas.dispatchEvent(new f.w.Event('wheel'));
    assert.deepEqual(pose(), original);
    assert.equal(front.state.side, 'right');
    const find = await f.play(1605);
    await find.end();
    assert.equal(front.state.side, 'right');
    assert.deepEqual(pose(), original);
    f.skip.click();
    assert.equal(anchors.at(-1), null);
});

test('the seat keeps its current cue when the real chat visibility check hides and reveals it', async t => {
    const f = fixture(t);
    const {w, doc} = f;
    doc.body.innerHTML = '<div id="react-chat-window-overlay"><div id="react-chat-window-root">' +
        '<textarea class="composer-input"></textarea></div></div>';
    const input = doc.querySelector('textarea');
    input.getBoundingClientRect = () => new w.DOMRect(640,490,300,45);
    w.eval(asset('chat.js'));
    w.eval(asset('scene.js'));
    const owner = f.open();
    const answer = await f.play(1603);
    const [cue, phrase] = answer.line.cues[1];
    assert.equal(w.NekoYui15Chat.inputVisible(), true);
    assert.equal(w.getComputedStyle(f.caption).display, 'none');
    answer.at(cue);
    assert.equal(f.caption.hidden, true);
    function toggle(hidden) {
        input.hidden = hidden;
        w.dispatchEvent(new w.Event('yui15-chat-geometry'));
    }
    toggle(true);
    assert.equal(f.caption.hidden, false);
    assert.equal(f.caption.textContent, phrase);
    toggle(false);
    assert.equal(f.caption.hidden, true);
    await answer.end();
    toggle(true);
    assert.equal(f.caption.hidden, true);
    assert.equal(f.caption.textContent, '');
    owner.abort();
});

test('a motion already in progress keeps its own stage when the tray prepares a seat', async t => {
    const {f, pose, original} = trayRig(t);
    const motion = f.w.AvatarPerformance.getDefaultCoordinator();
    const preview = {owner:'preview'};
    motion.motion = preview;
    const tray = new f.w.AbortController();
    f.w.Yui15Seat.prepare(tray.signal);
    assert.deepEqual(pose(), original);
    const owner = f.open(1601);
    const ask = await f.play(1601);
    assert.equal(f.layers.front.state.side, 'right');
    assert.equal(motion.motion, preview);
    await ask.end();
    owner.abort();
    tray.abort();
    assert.deepEqual(pose(), original);
});

function installRoom(f, desktop = true) {
    const {w,doc} = f;
    const scene = w.Yui15Scene;
    w.eval(asset('scene.js'));
    w.Yui15Scene = {...scene, room:w.Yui15Scene.room};
    const live = doc.createElement('div');
    live.id = 'live2d-container';
    doc.body.append(live);
    if (desktop) w.nekoChatSurfaceProtocol = {};
}

function checkRoom(f, visible, desktop = true) {
    const count = query => f.doc.querySelectorAll(query).length;
    assert.equal(count('body > img.y15-room'),Number(visible));
    assert.equal(count('.y15-room-input.neko-dialog'),Number(visible && desktop));
    assert.equal(count('#live2d-container.neko-dialog.y15-room-host'),Number(visible && desktop));
    return f.doc.querySelector('img.y15-room');
}

function trayRoute(t) {
    const rig = trayRig(t), {w, doc} = rig.f;
    installRoom(rig.f);
    const routes = [], prompts = [];
    w.lanlan_config = {lanlan_name: 'Test'};
    w.appState = {};
    w.__NEKO_MULTI_WINDOW__ = true;
    w.nekoElectronIcebreakerBridge = {send(message) {
        if (message.action === 'icebreaker_set_choice_prompt') prompts.push(message.prompt);
    }};
    w.nekoLocalMutationSecurity = {getMutationHeaders: async () => ({})};
    const bank = w.fetch;
    w.fetch = async (url, init) => {
        if (url.includes('/dialogue/')) return bank(url, init);
        const ok = data => ({ok: true, json: async () => data});
        if (url.includes('icebreaker_scripts.json')) return ok(require('../../static/tutorial/icebreaker/icebreaker_scripts.json'));
        if (url.includes('/locales/')) return ok(require('../../static/tutorial/icebreaker/locales/zh-CN.json'));
        routes.push(url);
        return ok({ok:true});
    };
    w.eval(asset('../icebreaker/free-text-runtime.js'));
    w.eval(asset('../icebreaker/new-user-icebreaker.js'));
    const emit = (type, detail) => w.dispatchEvent(new w.CustomEvent(type, {detail}));
    let now = Date.now();
    w.Date.now = () => now;
    const endState = w.avatarFloatingGuideEndState = {day:1, ended:true, outcome:'complete', source:'auto', endedAt:now};
    const detail = {yui15:true, page:'home', day:1, endState};
    doc.body.classList.add('neko-day1-systray-intro-open');
    emit('neko:avatar-floating-guide-complete', detail);
    emit('neko:tutorial-completed', detail);
    function close(duration = 125000) {
        doc.body.classList.remove('neko-day1-systray-intro-open');
        now += duration;
        emit('neko:day1-systray-intro-closed', {source:'day1_systray_intro', endState, openedAt:endState.endedAt});
    }
    return {...rig, emit, close, routes, prompts};
}

test('both live completion events reserve one shot and hand it to the meeting after the tray closes', async t => {
    const {f, pose, anchors, original, routes, prompts, close, emit} = trayRoute(t);
    assert.deepEqual(anchors, []);
    await flush();
    const waiting = pose();
    assert.notDeepEqual(waiting, original);
    assert.equal(anchors.length, 1);
    assert.equal(routes.length, 0);
    assert.equal(f.skip, null);
    const backdrop = checkRoom(f,true);
    assert.equal(backdrop.style.animation,'none');
    assert.equal(f.doc.querySelector('.y15-sofa,#yui15-seat'),null);
    close();
    assert.equal(checkRoom(f,true),backdrop);
    await flush();
    assert.equal(checkRoom(f,true),backdrop);
    assert.equal(prompts.length, 1);
    assert.equal(routes.filter(url => url.endsWith('/route/start')).length, 1);
    assert.equal(f.w.newUserIcebreaker.getActiveSession().nodeId, 'seat-1601');
    assert.equal(anchors.length, 1);
    assert.deepEqual(pose(), waiting);
    assert.ok(f.skip.isConnected);
    emit('neko:voice-session-started');
    await flush();
    checkRoom(f,false);
    assert.equal(f.skip, null);
    assert.deepEqual(pose(), original);
    assert.equal(anchors.at(-1), null);
});

test('an interrupted tray gives up its shot and cannot revive the meeting on close', async t => {
    for (const type of ['neko:cross-window-user-activity','neko:voice-session-started',
        'neko:theater-before-draft','neko-character-switch-settled','neko:tutorial-started','pagehide']) {
        const {f, pose, anchors, original, routes, close, emit} = trayRoute(t);
        await flush();
        assert.notDeepEqual(pose(), original);
        checkRoom(f,true);
        emit(type, type === 'neko:cross-window-user-activity' ? {kind:'conversation'} : undefined);
        checkRoom(f,false);
        assert.deepEqual(pose(), original, type);
        assert.equal(anchors.at(-1), null, type);
        close(type === 'neko:cross-window-user-activity' ? 0 : 2000);
        await flush();
        assert.deepEqual(routes, [], type);
        assert.equal(f.skip, null);
        checkRoom(f,false);
    }
});

test('a slow tray handoff releases only its background, then the original route may still start once', async t => {
    const {f,pose,anchors,original,routes,close} = trayRoute(t);
    const {w} = f;
    const fetch = w.fetch, set = w.setTimeout.bind(w);
    let finish, release;
    w.fetch = (url,...args) => url.endsWith('/route/start') ? new Promise(resolve => {
        finish = () => resolve(fetch(url,...args));
    }) : fetch(url,...args);
    w.setTimeout = (fn,ms,...args) => {
        if (ms === 1500) { release = fn; return -1; }
        return set(fn,ms,...args);
    };
    await flush();
    const image = checkRoom(f,true);
    const waiting = pose();
    assert.equal(release,undefined,'no deadline during the user-controlled modal');
    close();
    await flush();
    assert.equal(typeof finish,'function','the route started without waiting for a visual timer');
    assert.equal(checkRoom(f,true),image);
    assert.equal(f.skip,null);
    release();
    checkRoom(f,false);
    assert.deepEqual(pose(),waiting);
    assert.equal(anchors.length,1);
    finish();
    await flush();
    assert.equal(routes.filter(url => url.endsWith('/route/start')).length,1);
    assert.equal(w.newUserIcebreaker.getActiveSession().nodeId,'seat-1601');
    const next = checkRoom(f,true);
    assert.notEqual(next,image);
    release(); // Even a queued old deadline must never clear the meeting.
    assert.equal(checkRoom(f,true),next);
    f.skip.click();
    checkRoom(f,false);
    assert.deepEqual(pose(),original);
});

test('a rejected handoff leaves no desktop layer or stale pending shot', async t => {
    const {f,pose,original,close} = trayRoute(t);
    const fetch = f.w.fetch;
    f.w.fetch = (url,...args) => url.endsWith('/route/start')
        ? Promise.resolve({ok:true,json:async () => ({ok:false})}) : fetch(url,...args);
    await flush();
    checkRoom(f,true);
    close();
    await flush();
    checkRoom(f,false);
    assert.deepEqual(pose(),original);
    assert.equal(f.skip,null);
    assert.equal(f.w.newUserIcebreaker.getActiveSession(),null);
});

test('a new conversation during route startup clears the preview before a late success can claim it', async t => {
    const {f,pose,original,routes,prompts,close,emit} = trayRoute(t);
    const fetch = f.w.fetch;
    let resume;
    f.w.fetch = (url,...args) => url.endsWith('/route/start') ? new Promise(resolve => {
        resume = () => resolve(fetch(url,...args));
    }) : fetch(url,...args);
    await flush();
    close();
    await flush();
    checkRoom(f,true);
    assert.equal(typeof resume,'function');
    emit('neko:cross-window-user-activity',{kind:'conversation'});
    checkRoom(f,false);
    assert.deepEqual(pose(),original);
    resume();
    await flush();
    assert.deepEqual(routes.filter(url => url.includes('/route/')),['/api/icebreaker/route/start','/api/icebreaker/route/end']);
    assert.deepEqual(prompts,[]);
    assert.equal(f.skip,null);
    checkRoom(f,false);
});

test('a failed room image releases its input and the meeting can retry with a single new layer', async t => {
    const {f,close} = trayRoute(t);
    await flush();
    const old = checkRoom(f,true);
    old.dispatchEvent(new f.w.Event('error'));
    checkRoom(f,false);
    close();
    await flush();
    const active = checkRoom(f,true);
    assert.notEqual(active,old);
    old.dispatchEvent(new f.w.Event('error'));
    assert.equal(checkRoom(f,true),active);
    f.skip.click();
    checkRoom(f,false);
});

test('an aborted web preview cannot remove a later restored naming room or claim desktop input', async t => {
    const {f} = trayRig(t);
    installRoom(f,false);
    f.doc.body.classList.add('neko-day1-systray-intro-open');
    const tray = new f.w.AbortController();
    const pending = f.w.Yui15Seat.prepare(tray.signal);
    const first = checkRoom(f,true,false);
    pending.dispose();
    checkRoom(f,false,false);
    f.doc.body.classList.remove('neko-day1-systray-intro-open');
    const owner = f.open(1604);
    await flush();
    const restored = checkRoom(f,true,false);
    assert.notEqual(first,restored);
    tray.abort();
    pending.dispose();
    assert.equal(checkRoom(f,true,false),restored);
    assert.equal(f.caption.hidden,true);
    assert.equal(f.layers.front.state.sit,1);
    owner.abort();
    checkRoom(f,false,false);
});
