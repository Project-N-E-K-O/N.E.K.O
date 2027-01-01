'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = file => new vm.Script(fs.readFileSync(path.resolve(__dirname, '../../static', file), 'utf8'), {filename:file});
const controller = source('tutorial/yui15/actor-frame.js');
const interaction = source('live2d/live2d-interaction.js');
const actor = {x:.526, y:.317, k:1.42}, candy = {k:2.025, dx:-.012, dy:.064};
const sofa = {x:.471, y:.334, k:1.11};
const near = (a, b) => assert.ok(Math.abs(a - b) < .001, a + ' vs ' + b);

function scene(inset = false) {
    const pending = new Map(), timers = [], order = [], events = [];
    let time = 0, counter = 0, pins = 0;
    const scale = (x, y) => ({ x, y, set(a, b = a) { this.x = a; this.y = b; } });
    const stage = { x:24, y:-16, scale:scale(1.1,.9), position:{ set(x,y) {stage.x = x; stage.y = y;} } };
    const pose = () => [stage.x,stage.y,stage.scale.x,stage.scale.y];
    const canvas = inset ? {left:64,top:24,width:1600,height:930} : {left:0,top:0,width:1920,height:1080};
    const screen = {width:1920,height:1080};
    const view = Object.assign(new EventTarget(), {getBoundingClientRect:() => canvas});
    const rail = {dataset:{nkSide:'left'}};
    const window = Object.assign(new EventTarget(), {
        innerWidth:1920, innerHeight:1080,
        performance:{ now:() => time }, matchMedia:() => ({matches:false}),
        requestAnimationFrame(fn) {pending.set(++counter,fn); return counter;},
        cancelAnimationFrame(id) {pending.delete(id);},
        document:{getElementById:id => id === 'live2d-canvas' ? view : rail},
        AvatarPopupUI:{pinToolbarSide(host) {
            assert.equal(host,rail);
            pins++;
            return () => {pins--; order.push('unpin');};
        }}
    });
    const handler = new Map();
    const model = {
        parent:stage, x:1450, y:420, scale:scale(.25,.25),
        on(name,f) {handler.set(name,f);},
        off(name,f) {if (handler.get(name) === f) handler.delete(name);},
        getBounds() {
            const {x,y} = anchor();
            return {left:x-140,top:y-90,width:280,height:350};
        },
        hitTest:() => ['Head']
    };
    const anchor = () => ({x:stage.x + model.x * stage.scale.x, y:stage.y + model.y * stage.scale.y});
    const user = () => [model.x,model.y,model.scale.x,model.scale.y];
    class Live2DManager {}
    const m = window.live2dManager = Object.assign(new Live2DManager(), {
        currentModel:model, pixi_app:{view,stage,renderer:{screen}},
        getHeadScreenAnchor:anchor, getModelScreenBounds:() => ({centerX:anchor().x}),
        isLive2DEffectiveLocked:() => false, isLive2DPeekActive:() => false,
        _floatingButtonsTicker() {order.push('rail');},
        _lockIconTicker() {order.push('lock');},
        saveUserPreferences() {assert.fail('A frame must not persist an avatar pose');}
    });
    view.style = {};
    const context = vm.createContext({window, document:window.document, Live2DManager, AbortController,
        setTimeout(fn,ms) {timers.push({fn,ms});return timers.length;}, clearTimeout() {}});
    interaction.runInContext(context);
    m.setupWheelZoom(model);
    controller.runInContext(context);
    const abort = new AbortController();
    const create = () => window.Yui15ActorFrame.create({signal:abort.signal,onRestore:why => events.push(why)});
    const tick = delta => {
        time += delta;
        for (const [key,fn] of [...pending]) if (pending.delete(key)) fn(time);
    };
    const check = ({x,y,k}) => {
        near(canvas.left + anchor().x * canvas.width / screen.width, window.innerWidth*x);
        near(canvas.top + anchor().y * canvas.height / screen.height, window.innerHeight*y);
        near(stage.scale.x,1.1*k);
        near(stage.scale.y,.9*k);
    };
    const fire = (dest,name,data) => {
        const event = Object.assign(new Event(name,{cancelable:true}), data);
        dest.dispatchEvent(event);
        return event.defaultPrevented;
    };
    return { context, m, model, stage, screen, canvas, view, window, order, handler, events, pose, user, create, tick, check, fire,
        pending, timers, abort, pins:() => pins, original:pose(), stored:user() };
}

// The desktop fixture's native zoom snapshot was .115607 at 1919x1079,
// with an unprojected head of roughly 135 CSS px. Use the equivalent 1080p
// proportions here, including the real 8% wheel increment.
function home(relative = 1, inset = false) {
    const s = scene(inset);
    const native = .75 * 1080 / 7000;
    s.window.top = s.window;
    s.window.location = {pathname:'/'};
    s.window.NekoYui15 = {active:true};
    s.window.document.body = {dataset:{}};
    s.model.scale.set(native * relative);
    s.m.getHeadDetectionGeometryInfo = () => {
        const height = 135 * s.model.scale.y / native * s.stage.scale.y / s.original[3];
        return {headRect:{height, width:height},rawHeadAnchor:s.m.getHeadScreenAnchor()};
    };
    return s;
}

test('the default head and three wheel steps either way retain every authored scale exactly', () => {
    for (let steps = -3; steps <= 3; steps++) {
        const s = home(1.08 ** steps), shot = s.create(), saved = s.user();
        s.window.NekoLive2DPresenceMotion = {presentedView:() => ({scale:1.91,x:100,y:70})};
        for (const spec of [actor,sofa,{x:.551,y:.346,k:1.455}]) {
            shot.place(spec);
            assert.equal(s.stage.scale.y, s.original[3]*spec.k);
            s.check(spec);
        }
        shot.place(actor);
        shot.approach(candy,0);
        assert.equal(s.stage.scale.x,s.original[2]*candy.k);
        shot.restore();
        assert.deepEqual(s.user(), saved);
    }
});

test('extreme saved scales fit only the neutral actor; D, B and D13 keep their relative push-ins', () => {
    for (const relative of [.005/(.75*1080/7000), 4, 9.9/(.75*1080/7000)]) {
        const s = home(relative), shot = s.create(), saved = s.user();
        const adjusted = 1080 * (relative < 1 ? .09 : .165) / (135 * relative);
        const geometry = s.m.getHeadDetectionGeometryInfo;
        let measurements = 0;
        s.m.getHeadDetectionGeometryInfo = () => { measurements++; return geometry(); };
        for (const spec of [sofa,{x:.551,y:.346,k:1.455},actor]) {
            shot.place(spec);
            s.check({...spec,k:adjusted*spec.k});
        }
        shot.approach(candy,0);
        s.check({x:actor.x+candy.dx, y:actor.y+candy.dy,k:adjusted*candy.k});
        assert.equal(measurements,1);
        shot.restore();
        assert.deepEqual(s.pose(),s.original);
        assert.deepEqual(s.user(), saved);
        assert.equal(s.timers.length,0);
    }
});

test('a delayed canvas size change keeps the same head anchor and stops with the scene', () => {
    const s = scene(), shot = s.create();
    let notify, closed = 0;
    Object.defineProperties(s.view, {
        clientWidth: {get:() => s.canvas.width},
        clientHeight: {get:() => s.canvas.height}
    });
    s.window.ResizeObserver = class {
        constructor(cb) { notify = cb; }
        observe(view) { assert.equal(view, s.view); }
        disconnect() { ++closed; }
    };
    shot.place(actor);
    notify();
    assert.equal(s.pending.size, 0, 'the initial observation is not a resize');
    s.window.innerWidth = s.screen.width = 1360;
    s.window.innerHeight = s.screen.height = 790;
    s.fire(s.window, 'resize');
    s.tick(16);
    s.check(actor);
    // The renderer has already changed. CSS catches up later without
    // a second window.resize event in the desktop host.
    s.canvas.width = 1360;
    s.canvas.height = 790;
    notify();
    notify();
    s.tick(16);
    s.check(actor);
    assert.deepEqual(s.user(), s.stored);
    s.abort.abort();
    assert.equal(closed, 1);
    s.canvas.width = 1040;
    notify();
    assert.equal(s.pending.size, 0);
    assert.deepEqual(s.pose(), s.original);
});

test('a resize rescales the one head measurement, including on a CSS-scaled canvas', () => {
    const s = home(4,true), shot = s.create();
    s.window.location.pathname = '/index.html';
    s.window.NekoYui15.active = false; // Pre-position for the first seat before its recording.
    shot.place(sofa);
    const fit = .165*1080 / (540*930/1080);
    s.check({...sofa,k:sofa.k*fit});
    s.m.getHeadDetectionGeometryInfo = () => { throw Error('Already zoomed'); };
    s.model.scale.set(s.model.scale.x * .8);
    s.window.innerWidth = 1000;
    s.screen.width = 1200;
    s.canvas.height = 810;
    s.fire(s.window,'resize');
    s.tick(16);
    s.check({...sofa,k:sofa.k*.165*800/(540*.8*810/1080)});
    const expected = s.user();
    s.abort.abort();
    assert.deepEqual(s.user(),expected);
    assert.deepEqual(s.pose(),s.original);
});

test('non-tutorial windows and unavailable or invalid measurements keep the unmodified camera', () => {
    for (const host of ['other','child','chat','missing','throw','unreliable','anchor',NaN,Infinity,0,-1]) {
        const s = home(4), shot = s.create();
        if (host === 'other') s.window.location.pathname = '/model_manager';
        if (host === 'child') s.window.top = {};
        if (host === 'chat') s.window.document.body.dataset.chatHostKind = 'compact';
        if (host === 'missing') delete s.window.NekoYui15;
        if (host === 'throw') s.m.getHeadDetectionGeometryInfo = () => { throw Error('unavailable'); };
        if (host === 'unreliable' || host === 'anchor' || typeof host === 'number') {
            s.m.getHeadDetectionGeometryInfo = () => ({
                headRect:{height:typeof host === 'number' ? host : 600,width:120},
                reliableHeadRect:host !== 'unreliable',
                rawHeadAnchor:host === 'anchor' ? {x:NaN,y:200} : s.m.getHeadScreenAnchor()
            });
        }
        assert.ok(shot.place(actor));
        s.check(actor);
        shot.dispose();
    }
});

test('native gestures take permanent precedence over size correction even after resize', () => {
    for (const input of ['wheel','drag']) {
        const s = home(4), shot = s.create();
        shot.place(actor);
        if (input === 'wheel') {
            assert.ok(s.fire(s.view,'wheel',{clientX:actor.x*1920,clientY:actor.y*1080,deltaY:120}));
        } else {
            s.m._isDraggingModel = true;
            s.fire(s.view,'pointerdown',{pointerId:1,clientX:100,clientY:100});
            s.fire(s.window,'pointermove',{pointerId:1,clientX:120,clientY:120});
            s.model.x -= 150;
            s.m._isDraggingModel = false;
        }
        const saved = s.user();
        s.fire(s.window,'resize');
        s.tick(800);
        assert.equal(shot.place(sofa),false);
        assert.deepEqual(s.pose(),s.original);
        assert.deepEqual(s.user(),saved);
    }
});

test('D feeding and B sofa use the unclipped head with desktop and offset web canvases, without drift', () => {
    for (const inset of [false,true]) {
        const s = scene(inset), shot = s.create();
        for (let i = 0; i < 20; i++) {
            for (const spec of [actor,sofa]) {
                assert.equal(shot.place(spec),true);
                s.check(spec);
            }
        }
        assert.equal(s.pins(),1);
        assert.deepEqual(s.user(),s.stored);
        shot.restore();
        assert.deepEqual(s.pose(),s.original);
        assert.deepEqual(s.order.slice(-3),['unpin','rail','lock']);
        assert.equal(shot.active,false);
        assert.equal(s.pins(),0);
        assert.equal(s.timers.length,0);
        assert.equal(shot.place(actor,200),true);
        s.tick(100);
        near(s.stage.scale.x,1.1 * 1.21);
        s.tick(100);
        s.check(actor);
        shot.place(null,200);
        s.tick(200);
        assert.deepEqual(s.pose(),s.original);
        assert.equal(s.pending.size,0);
    }
});

test('D close-up freezes native controls both ways and releases only its own freeze', () => {
    const s = scene(true), shot = s.create();
    shot.place(actor);
    const start = s.pose();
    s.order.length = 0;
    assert.ok(shot.approach(candy));
    s.tick(320);
    assert.ok(s.m._freezeFloatingButtonsPosition);
    assert.ok(s.stage.scale.x > start[2] && s.stage.scale.x < 1.1*candy.k);
    s.tick(330);
    s.check({x:actor.x+candy.dx, y:actor.y+candy.dy, k:candy.k});
    const other = {};
    s.m._floatingButtonsPositionFreezeTokens.add(other);
    shot.approach(null);
    s.tick(570);
    assert.equal(s.m._floatingButtonsPositionFreezeTokens.size,2);
    s.tick(20);
    assert.deepEqual(s.order,[]);
    assert.deepEqual(s.pose(),start);
    assert.deepEqual([...s.m._floatingButtonsPositionFreezeTokens],[other]);
    assert.equal(s.m._freezeFloatingButtonsPosition,true);
    shot.dispose();
    assert.deepEqual(s.user(),s.stored);
    assert.deepEqual(s.pose(),s.original);
});

test('a resize reprojects the current approach once without treating a user scale as a camera value', () => {
    const s = scene(true), shot = s.create();
    shot.place(actor);
    shot.approach(candy);
    s.tick(250);
    s.screen.width = s.window.innerWidth = 1500;
    s.screen.height = s.window.innerHeight = 790;
    s.model.x = 1084;
    s.model.y = 331;
    s.model.scale.set(.17);
    const resized = s.user();
    s.fire(s.window,'resize');
    s.fire(s.window,'resize');
    s.tick(16);
    s.check({x:actor.x+candy.dx,y:actor.y+candy.dy,k:candy.k});
    assert.equal(s.pending.size,0);
    shot.approach(null,0);
    s.check(actor);
    assert.equal(s.m._freezeFloatingButtonsPosition,false);
    s.abort.abort();
    assert.deepEqual(s.user(),resized);
    assert.deepEqual(s.pose(),s.original);
});

test('the native kitten return keeps the same stage through a hidden canvas and CSS entrance', () => {
    const s = scene(), shot = s.create();
    const kitten = {x:.529,y:.326,k:1.025};
    shot.place(kitten);
    const before = s.pose(), normal = {...s.canvas};
    s.m._goodbyeClicked = true;
    s.canvas.width = s.canvas.height = 0;
    s.fire(s.window,'resize');
    s.tick(16);
    assert.deepEqual(s.pose(),before);
    s.fire(s.window,'neko:cat-return-commit');
    s.m._goodbyeClicked = false;
    // The native smoke uses a CSS scale centred on the real return button.
    Object.assign(s.canvas,{left:626,top:401,width:normal.width*.38,height:normal.height*.38});
    s.fire(s.window,'resize');
    s.tick(32);
    assert.deepEqual(s.pose(),before);
    assert.equal(s.pins(),1);
    assert.equal(shot.active,true);
    Object.assign(s.canvas,normal);
    s.fire(s.window,'neko:cat-return-complete');
    s.tick(16);
    assert.deepEqual(s.pose(),before);
    assert.deepEqual(s.events,[]);
    shot.place({x:.463,y:.324,k:1.47},440);
    assert.deepEqual(s.pose(),before);
    s.tick(440);
    s.check({x:.463,y:.324,k:1.47});
    s.abort.abort();
    assert.deepEqual(s.pose(),s.original);
    assert.deepEqual(s.user(),s.stored);
    assert.equal(s.pins(),0);
});

test('the next shot arriving before the return animation settles keeps its transition', () => {
    const s = scene(), shot = s.create();
    const reply = {x:.463,y:.324,k:1.47};
    shot.place(actor);
    const before = s.pose();
    s.fire(s.window,'neko:cat-return-commit');
    shot.place(reply,440);
    s.fire(s.window,'resize');
    s.tick(300);
    assert.deepEqual(s.pose(),before);
    s.fire(s.window,'resize');
    s.fire(s.window,'neko:cat-return-complete');
    assert.deepEqual(s.pose(),before);
    s.tick(220);
    near(s.stage.scale.x,1.1*(actor.k+reply.k)/2);
    s.tick(220);
    s.check(reply);
    shot.restore();
    assert.equal(s.pending.size,0);
});

test('a deferred cat layout still yields to a moved return button, a model swap or cancellation', () => {
    for (const event of ['drag','model','cancel','retry']) {
        const s = scene(), shot = s.create();
        shot.place(actor);
        s.m._goodbyeClicked = true;
        s.fire(s.window,'neko:cat-return-commit');
        s.m._goodbyeClicked = false;
        s.fire(s.window,'resize');
        s.tick(16);
        if (event === 'drag') s.model.x += 61;
        if (event === 'model') s.m.currentModel = {};
        if (event === 'cancel') s.abort.abort();
        if (event === 'retry') {
            s.m._goodbyeClicked = true;
            s.fire(s.window,'neko:cat-return-abort');
            assert.equal(shot.active,true);
            s.fire(s.window,'neko:cat-return-commit');
            s.m._goodbyeClicked = false;
            s.screen.width = s.window.innerWidth = 1470;
            s.canvas.width = 1470;
        }
        s.fire(s.window,'neko:cat-return-complete');
        if (event === 'retry') {
            s.check(actor);
            shot.dispose();
        }
        assert.equal(shot.active,false);
        assert.equal(s.pins(),0);
        assert.deepEqual(s.pose(),s.original);
        assert.equal(s.model.x,s.stored[0] + (event === 'drag' ? 61 : 0));
    }
});

test('the production wheel handler hits the displayed pixel, snapshots the user position and owns the new scale', () => {
    const s = scene(), shot = s.create();
    shot.place(actor);
    const wheel = (x,y) => s.fire(s.view,'wheel',{clientX:x,clientY:y,deltaY:125});
    assert.equal(wheel(40,40),false);
    assert.equal(shot.active,true);
    assert.equal(wheel(actor.x*1920,actor.y*1080),true);
    assert.deepEqual(s.events,['input']);
    assert.deepEqual(s.pose(),s.original);
    assert.equal(s.timers[0].ms,300);
    const pending = s.m._live2DPendingWheelSave;
    assert.equal(pending.position.x,s.stored[0]);
    assert.equal(pending.position.y,s.stored[1]);
    near(pending.scale.x,s.stored[2]/1.08);
    near(s.model.scale.x,pending.scale.x);
    assert.equal(shot.place(sofa),false);
});

test('the 400ms return finishes before the explicit zoom step, or yields immediately to an early native wheel', () => {
    for (const early of [false,true]) {
        const s = scene(), shot = s.create();
        shot.place(actor);
        assert.equal(shot.place(null,400),true);
        s.tick(200);
        const mid = s.pose();
        near(mid[2],1.1 * 1.21);
        assert.equal(shot.active,true);
        assert.equal(s.pins(),1);
        assert.deepEqual(s.events,[]);
        if (!early) {
            s.tick(199);
            assert.ok(shot.active);
            s.tick(1);
            assert.equal(shot.active,false);
            assert.deepEqual(s.order.slice(-3),['unpin','rail','lock']);
        }
        const head = s.m.getHeadScreenAnchor();
        assert.equal(s.fire(s.view,'wheel',{clientX:head.x,clientY:head.y,deltaY:120}),true);
        assert.equal(s.pins(),0);
        assert.equal(s.pending.size,0);
        assert.deepEqual(s.events,[early ? 'input' : 'restore']);
        assert.deepEqual(s.pose(),s.original);
        s.tick(600);
        assert.equal(shot.active,false);
        near(s.model.scale.x,s.stored[2]/1.08);
        assert.equal(s.m._live2DPendingWheelSave.position.x,s.stored[0]);
    }
});

test('a seated or still-moving close-up returns along one smooth path without changing the saved model', async () => {
    for (const [initial, inset] of [['seated',false],['approaching',true]]) {
        const s = scene(inset), shot = s.create();
        shot.place(sofa);
        if (initial === 'approaching') {
            shot.approach(candy);
            s.tick(315);
            assert.equal(s.m._freezeFloatingButtonsPosition,true);
        }
        const start = s.pose();
        const done = shot.exit(560);
        assert.equal(shot.exit(20),done);
        assert.equal(shot.place(actor),false);
        assert.equal(shot.approach(candy),false);
        assert.deepEqual(s.pose(),start);
        const progress = [0];
        for (let i = 1; i <= 16; ++i) {
            if (i === 5) s.fire(s.window,'resize');
            s.tick(35);
            const p = i / 16;
            const axis = start.findIndex((v,j) => Math.abs(s.original[j] - v) > 1);
            const q = (s.pose()[axis] - start[axis]) / (s.original[axis] - start[axis]);
            const delta = q - progress.at(-1);
            assert.ok(delta > 0 && delta <= 1.25 / 16 + 1e-6, 'bounded speed at ' + p);
            if (i === 1 || i === 16) assert.ok(delta < .01, 'ease at both ends');
            if (i === 8) near(q, .5);
            if (i > 8) near(q + progress[16 - i], 1);
            progress.push(q);
            s.pose().forEach((v, j) => near(v, start[j] + q * (s.original[j] - start[j])));
            assert.equal(shot.active, i < 16);
            assert.equal(s.pins(), Number(i < 16));
            assert.deepEqual(s.user(),s.stored);
        }
        await done;
        assert.equal(shot.exit(),done);
        assert.ok(!s.m._freezeFloatingButtonsPosition && !s.m._live2DPendingWheelSave);
        assert.equal(s.pending.size,0);
        assert.deepEqual(s.events,['restore']);
        assert.deepEqual(s.pose(),s.original);
    }
});

test('the finishing step in each desk lesson releases the real stage once and keeps chat with its owner', async () => {
    for (let day = 1; day <= 14; ++day) {
        const s = scene(), bars = [], layer = {dataset:{}};
        s.window.Yui15Layouts = {};
        const get = s.window.document.getElementById;
        s.window.document.getElementById = id => id === 'yui15-guide' ? {hasAttribute:() => false} : get(id);
        s.window.NekoYui15Chat = {place:bar => bars.push(bar)};
        source('tutorial/yui15/layouts/' + String(day).padStart(2,'0') + '.js').runInContext(s.context);
        source('tutorial/yui15/framing.js').runInContext(s.context);
        const framing = s.window.Yui15Framing.create({day, signal:s.abort.signal, view:{layer,move(){}}});
        framing.step('outro');
        const positions = bars.length, start = s.pose();
        const done = framing.exit();
        assert.equal(framing.exit(),done);
        s.fire(s.window,'resize');
        framing.step('intro');
        framing.line('1-103', false);
        s.tick(280);
        assert.equal(framing.moving,day !== 9, 'day ' + day);
        assert.equal(bars.length,positions);
        s.pose().forEach((v, j) => near(v,(start[j] + s.original[j]) / 2));
        s.tick(280);
        await done;
        assert.deepEqual(s.pose(),s.original);
        assert.deepEqual(s.user(),s.stored);
        assert.equal(layer.dataset.frame,undefined);
        assert.equal(s.pins(),0);
        assert.equal(bars.length,positions);
        s.abort.abort();
        if (positions) assert.equal(bars.at(-1),null);
    }
});

test('cancel, wheel, model retirement and an external stage owner all settle an exit and retire stale callbacks', async () => {
    for (const why of ['dispose','input','model','layout','restore']) {
        const s = scene(), shot = s.create();
        shot.place(actor);
        const done = shot.exit(460);
        s.tick(170);
        const pending = [...s.pending.values()], timer = s.timers[0];
        if (why === 'dispose') s.abort.abort();
        if (why === 'input') {
            const {x,y} = s.m.getHeadScreenAnchor();
            assert.equal(s.fire(s.view,'wheel',{clientX:x,clientY:y,deltaY:120}),true);
            near(s.m._live2DPendingWheelSave.scale.x,s.stored[2] / 1.08);
            near(s.m._live2DPendingWheelSave.position.x,s.stored[0]);
        }
        if (why === 'model') s.handler.get('neko-live2d-model-retiring')();
        if (why === 'layout') {
            s.stage.position.set(98,81);
            s.tick(14);
            assert.deepEqual(s.pose().slice(0,2),[98,81]);
        }
        if (why === 'restore') timer.fn(); // stalled animation frames
        assert.equal(shot.active,false);
        assert.equal(s.pins(),0);
        assert.equal(s.pending.size,0);
        await done;
        assert.deepEqual(s.events,[why]);
        if (why !== 'layout') assert.deepEqual(s.pose(),s.original);
        const next = s.create();
        next.place(sofa);
        const latest = s.pose();
        timer.fn();
        for (const stale of pending) stale(700);
        assert.deepEqual(s.pose(),latest);
        assert.equal(shot.place(actor),false);
        next.dispose();
    }
});

test('reduced motion, the gesture setting and a late opt-out release immediately without reacquiring', async () => {
    for (const mode of ['reduced','off','changed','empty','zero']) {
        const s = scene(), shot = s.create();
        if (mode !== 'empty') shot.place(sofa);
        let reduced = mode === 'reduced';
        s.window.matchMedia = () => ({matches:reduced});
        s.window.NekoSettingsStore = {get:() => mode !== 'off'};
        const done = shot.exit(mode === 'zero' ? 0 : 560);
        if (mode === 'changed') {
            s.tick(110);
            assert.equal(shot.moving,true);
            reduced = true;
            s.tick(16);
        }
        assert.equal(shot.active,false);
        assert.equal(s.pending.size,0);
        await done;
        assert.equal(shot.place(actor),false);
        assert.deepEqual(s.pose(),s.original);
    }
});

test('same-target approaches and interrupted slides cannot strand a toolbar freeze', () => {
    const s = scene(), shot = s.create();
    shot.place(actor);
    shot.approach({k:actor.k});
    assert.equal(s.m._freezeFloatingButtonsPosition,true);
    shot.approach(null);
    assert.equal(s.m._freezeFloatingButtonsPosition,false);
    shot.approach(candy);
    s.tick(230);
    const mid = s.pose();
    shot.approach(null);
    assert.deepEqual(s.pose(),mid);
    s.tick(590);
    s.check(actor);
    assert.equal(s.m._freezeFloatingButtonsPosition,false);
    assert.equal(s.pending.size,0);
    shot.dispose();
});

test('only a native drag crossing the PIXI threshold or a pinch yields the frame', () => {
    const s = scene(true), shot = s.create();
    shot.place(actor);
    const point = {clientX:500,clientY:300,pointerId:1};
    s.fire(s.view,'pointerdown',point); // no native owner, as when feeding
    s.fire(s.window,'pointermove',{...point,clientX:525});
    s.check(actor);
    s.m._isDraggingModel = true;
    s.fire(s.view,'pointerdown',point);
    s.fire(s.window,'pointermove',{...point,clientX:508});
    s.check(actor);
    s.fire(s.window,'pointermove',{...point,clientX:509});
    assert.deepEqual(s.pose(),s.original);
    s.model.x = 1150;
    s.abort.abort();
    assert.equal(s.model.x,1150);
    const other = scene(), pinch = other.create();
    pinch.place(actor);
    other.m._live2DDragGeneration = 1;
    other.fire(other.view,'pointerdown',{pointerId:2});
    assert.deepEqual(other.pose(),other.original);
    assert.deepEqual(other.events,['input']);
});

test('native setupDragAndDrop keeps the grabbed local point under the pointer after giving up the parent', () => {
    const s = scene(), shot = s.create();
    const { stage, model, m } = s;
    stage.toLocal = p => ({x:(p.x-stage.x)/stage.scale.x,y:(p.y-stage.y)/stage.scale.y});
    model.toLocal = p => {
        const a = stage.toLocal(p);
        return {x:(a.x-model.x)/model.scale.x, y:(a.y-model.y)/model.scale.y};
    };
    model.toGlobal = p => ({
        x:stage.x+(model.x+p.x*model.scale.x)*stage.scale.x,
        y:stage.y+(model.y+p.y*model.scale.y)*stage.scale.y
    });
    m.clearLive2DPeek = () => {};
    m._isModelReadyForInteraction = true;
    shot.place(actor);
    // Node EventTarget has no capture phase. Register the native bubble
    // listener after the controller's capture listener to preserve DOM order.
    m.setupDragAndDrop(model);
    const grab = {x:45,y:30}, start = model.toGlobal(grab);
    const down = {pointerId:2,clientX:start.x,clientY:start.y};
    s.handler.get('pointerdown')({data:{originalEvent:down,global:start}});
    s.fire(s.view,'pointerdown',down);
    assert.equal(m._isDraggingModel,true);
    const motion = {pointerId:2,clientX:start.x+48,clientY:start.y-16};
    s.fire(s.window,'pointermove',motion);
    assert.deepEqual(s.pose(),s.original);
    assert.equal(shot.active,false);
    near(model.toGlobal(grab).x,motion.clientX);
    near(model.toGlobal(grab).y,motion.clientY);
    const newPose = s.user();
    s.abort.abort();
    assert.deepEqual(s.user(),newPose);
});

test('real removeModel releases a settled shot before clearing listeners and checking the next model for snap', async () => {
    const s = scene();
    source('live2d/live2d-model.js').runInContext(s.context);
    const {m, model, stage} = s;
    m._cancelAvatarOperations = () => {};
    m._invalidateParameterReloadTickets = () => {};
    m.clearLive2DPeek = () => {};
    let poseAtDetach;
    stage.removeChild = child => { poseAtDetach = s.pose(); child.parent = null; };
    Object.assign(model, {
        emit(name) { s.handler.get(name)?.(); },
        removeAllListeners() { s.handler.clear(); },
        destroy() { this.destroyed = true; this.emit('destroy'); }
    });
    const shot = s.create();
    shot.place(actor);
    shot.approach(candy,0);
    assert.equal(s.pending.size,0); // No animation left to notice a replacement.
    assert.equal(m._freezeFloatingButtonsPosition,true);
    await m.removeModel();
    assert.equal(model.destroyed,true);
    assert.deepEqual(poseAtDetach,s.original);
    assert.equal(shot.active,false);
    assert.equal(m._freezeFloatingButtonsPosition,false);
    assert.equal(s.pins(),0);
    assert.deepEqual(s.events,['model']);

    // The loading path checks geometry before the model-ready notification.
    m.currentModel = {x:470,y:400,parent:stage};
    m.getModelDrawableScreenRects = () => {
        const width = 280*stage.scale.x, center = stage.x + m.currentModel.x*stage.scale.x;
        return [{left:center-width/2, top:200, width, height:450}];
    };
    assert.equal(await m._checkSnapRequired(m.currentModel),null);
    s.fire(s.window,'neko-live2d-model-ready');
    assert.deepEqual(s.events,['model']);
    assert.deepEqual(s.pose(),s.original);
});

test('destroy, error and cancellation restore the parent, clear listeners and let a new owner take over', () => {
    for (const action of ['abort','destroy','pagehide','swap','error']) {
        const s = scene(), shot = s.create(), other = s.create();
        shot.place(actor);
        assert.equal(other.place(sofa),false);
        shot.approach(candy);
        s.tick(180);
        if (action === 'abort') s.abort.abort();
        if (action === 'destroy') {s.model.destroyed = true; s.handler.get('destroy')();}
        if (action === 'pagehide') s.fire(s.window,'pagehide');
        if (action === 'swap') s.m.currentModel = {};
        if (action === 'error') s.model.getBounds = () => {throw Error('retired');};
        s.tick(50);
        assert.equal(s.m._freezeFloatingButtonsPosition,false);
        assert.equal(s.pending.size,0);
        assert.equal(s.handler.size,0);
        assert.equal(s.pins(),0);
        assert.deepEqual(s.pose(),s.original);
        assert.equal(s.events.length,1);
        shot.dispose();
    }
});

test('an external stage change wins; unavailable and reduced-motion hosts do not animate', () => {
    const s = scene(), shot = s.create();
    s.window.live2dManager = null;
    assert.equal(shot.place(actor),false);
    s.window.live2dManager = s.m;
    s.m.getHeadScreenAnchor = () => null;
    assert.equal(shot.place(actor),false);
    assert.equal(s.pins(),0);
    assert.equal(shot.active,false);
    const other = scene(), reduced = other.create();
    other.window.matchMedia = () => ({matches:true});
    assert.ok(reduced.place(sofa,600));
    other.check(sofa);
    assert.equal(reduced.approach(candy),false);
    assert.equal(other.pending.size,0);
    other.stage.position.set(222,333);
    const changed = other.pose();
    reduced.dispose();
    assert.deepEqual(other.pose(),changed);
    assert.equal(other.pins(),0);
});
