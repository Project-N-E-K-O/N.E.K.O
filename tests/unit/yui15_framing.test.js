'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const base = path.join(__dirname, '../../static/tutorial/yui15');
const read = name => fs.readFileSync(path.join(base, name), 'utf8');
const copy = obj => JSON.parse(JSON.stringify(obj));

function fixture(day, side = 'left', width = 1920, height = 1080) {
    const controller = new AbortController();
    const {signal} = controller;
    const layer = {dataset:{}}, frames = [], bars = [], close = [];
    const root = Object.assign(new EventTarget(), {
        document: {getElementById(id) {
            return id === 'live2d-floating-buttons' ? {dataset:{nkSide:side}} : null;
        }},
        innerWidth: width, innerHeight: height, Yui15Layouts: {},
        NekoYui15Chat: {place:shot => bars.push(shot)},
        Yui15Scene: {actor:() => ({left:width - 160, right:width - 40, top:350, bottom:480})},
        Yui15ActorFrame: {create({onRestore}) {
            const camera = {
                active:false,
                place(shot) {
                    if (!shot) return this.restore();
                    this.active = true;
                    frames.push(shot);
                },
                approach(shot) { close.push(shot); },
                restore() { this.active = false; onRestore(); }
            };
            signal.addEventListener('abort', () => camera.restore());
            return camera;
        }},
        requestAnimationFrame(cb) { cb(); },
        cancelAnimationFrame() {}
    });
    for (const file of ['framing.js','layouts/' + String(day).padStart(2, '0') + '.js']) {
        vm.runInNewContext(read(file), {window:root}, {filename:file});
    }
    const shot = root.Yui15Framing.create({day,signal,view:{layer,move(){}}});
    return {root, shot, layer, frames, bars, close, stop:() => controller.abort()};
}

test('the candy follows the mouth, she replies to the greeting, then yields to native zoom', async () => {
    const f = fixture(1);
    f.shot.step('intro');
    assert.deepEqual(copy(f.frames[0]), {x:.526,y:.317,k:1.42});
    assert.deepEqual(copy(f.bars[0]), {x:.536,y:.79});
    f.shot.step('feed');
    f.shot.step('eat');
    f.shot.line('1-104', true);
    f.shot.step('lastBite');
    assert.deepEqual(copy(f.close), [{k:2.025,dx:-.012,dy:.064}]);
    f.shot.step('drop');
    assert.equal(f.close.at(-1), null);
    assert.equal(f.frames.length, 1);
    f.shot.line('1-112', false);
    f.shot.step('choice');
    assert.equal(f.frames.length, 2);
    assert.ok(Math.abs(f.frames.at(-1).x - .5) < .1);
    assert.ok(Math.abs(f.bars.at(-1).x - f.frames.at(-1).x) < .17);
    await f.shot.release();
    f.shot.step('zoom');
    assert.equal(f.layer.dataset.frame, undefined);
    assert.equal(f.frames.length, 2);
    assert.ok(f.bars.at(-1).x > .7 && f.bars.at(-1).x * 1920 + 215 < 1920);
    f.stop();
    assert.equal(f.bars.at(-1), null);
});

test('a small window mirrors the framing coordinates, never text, with the real toolbar side', () => {
    const f = fixture(1, 'right', 640, 900);
    f.shot.step('intro');
    const shot = f.shot.layout;
    assert.ok(shot.actor.k < 1.42);
    assert.equal(shot.actor.x, 1 - .526);
    assert.equal(shot.bar.x, 1 - .536);
    assert.equal(shot.card.x, 1 - .719);
    assert.equal(f.layer.dataset.frame, 'right');
    f.shot.step('feed');
    assert.equal(f.close[0].dx, .012);
    f.root.innerWidth = 1600;
    f.root.dispatchEvent(new Event('resize'));
    assert.equal(f.shot.layout.actor.k, 1.42);
    assert.equal(f.shot.layout.close.k, 2.025);
    f.stop();
    assert.equal(f.layer.dataset.frame, undefined);
});

test('the editor is a separate window and a native drag never reacquires a tutorial camera', () => {
    const f = fixture(9);
    for (const key of ['intro','star','settings']) f.shot.step(key);
    assert.equal(f.frames.length, 1);
    for (const key of ['avatar','drag','choice','pull','outro']) {
        f.shot.step(key);
        assert.equal(f.layer.dataset.frame, undefined);
    }
    assert.equal(f.frames.length, 1);
    f.stop();
});

test('open compact follows each ordinary greeting and mirrors with the toolbar', () => {
    const lines = { 9: [904,905], 10: [1004], 13: [1304,1305], 14: [1404] };
    for (let day = 1; day <= 14; day++) {
        const left = fixture(day), right = fixture(day, 'right');
        for (const f of [left,right]) f.shot.step('intro');
        for (const id of [null,...(lines[day] || [])]) {
            if (id) for (const f of [left,right]) f.shot.line(day + '-' + id, true);
            const {actor, bar} = left.shot.layout;
            assert.ok(actor && bar, 'day ' + day + ' has a greeting with its own bar');
            assert.ok(bar.y > actor.y && bar.y < .9, 'day ' + day + ' within view');
            assert.ok(Math.abs(bar.x - actor.x) < .36, 'day ' + day + ' frames her and the bar');
            assert.equal(right.shot.layout.bar.x, 1 - bar.x);
        }
        for (const f of [left,right]) f.stop();
    }
});

test('release greeting positions before dragging, editing, the close-up and drawing', () => {
    for (const [day, step] of [[9,'drag'],[10,'edit'],[13,'choice'],[14,'draw']]) {
        const f = fixture(day);
        f.shot.step('intro');
        assert.ok(f.shot.layout.bar);
        f.shot.step(step);
        if (day === 13) f.shot.line('13-1302', true);
        assert.equal(f.shot.layout.bar, null);
        f.stop();
    }
});

test('the speaker moves once when Settings opens and stays beside the larger character window', () => {
    for (const day of [8,10]) for (const side of ['left','right']) {
        const f = fixture(day, side);
        f.shot.step(day === 8 ? 'quick' : 'star');
        const trigger = f.shot.layout.actor;
        f.shot.step('settings');
        assert.deepEqual(f.shot.layout.actor, trigger, 'the open shortcut menu stays still');
        assert.ok(Math.abs(trigger.x - .5) < .1);
        f.shot.step('character');
        assert.equal(f.frames.length, 2);
        for (const width of [1920,1680,1360,2560,3840]) {
            f.root.innerWidth = width;
            f.root.innerHeight = Math.round(width * 9 / 16);
            f.root.dispatchEvent(new Event('resize'));
            const before = f.frames.length;
            const {actor, card} = f.shot.layout;
            const x = side === 'left' ? actor.x : 1 - actor.x;
            const left = side === 'left' ? card.x : 1 - card.x;
            // Allow room on both sides of the head, from the 880px settings
            // panel through the 1240px manager, even on a small laptop.
            assert.ok(x - .04 * actor.k > .5 + 620 / width);
            assert.ok(x + .11 * actor.k < 1);
            assert.ok(left > 0 && left < .5 - 620 / width);
            for (const step of day === 8 ? ['card','profile','nickname','back','closeSettings']
                : ['card','select','edit','sugar','drag','bite','returnHome']) {
                f.shot.step(step);
                assert.deepEqual(f.shot.layout.actor,actor);
                assert.equal(f.shot.layout.bar,null);
                assert.equal(f.layer.dataset.frame,side);
            }
            assert.equal(f.frames.length,before,'no second trip across the desktop');
            f.shot.step('character');
        }
        f.root.innerWidth = 640;
        f.root.innerHeight = 900;
        f.root.dispatchEvent(new Event('resize'));
        assert.ok(f.shot.layout.actor.x >= .26 && f.shot.layout.actor.x <= .74);
        f.stop();
    }
});

test('the pen and toolbar already have separate places when the drawing option opens', () => {
    for (const side of ['left','right']) {
        const f = fixture(14, side, 1360, 790);
        f.shot.step('intro');
        f.shot.line(1404);
        const places = f.frames.length;
        f.shot.step('start');
        const target = f.shot.layout.actor;
        assert.ok(side === 'left' ? target.x > .66 : target.x < .34);
        f.shot.step('draw');
        f.shot.line(1405);
        f.shot.step('done');
        assert.equal(f.frames.length, places);
        assert.deepEqual(f.shot.layout.actor, target);
        f.stop();
    }
});

test('opening the board waits for a moving toolbar and a cancelled shot never mounts it', async () => {
    const root = {};
    vm.runInNewContext(read('steps.js'), {window:root, setTimeout, clearTimeout, DOMException});
    for (const cancel of [false,true]) {
        const controller = new AbortController();
        const {signal} = controller;
        let mounts = 0;
        const framing = { step(key) { assert.equal(key, 'draw'); }, moving:true };
        const view = {
            storyTime: () => performance.now(),
            layer: new EventTarget(),
            prop() { mounts++; }
        };
        const {api} = root.Yui15Steps.create({day:14, signal, framing, view});
        const opening = (async () => {
            await api.frameStep('draw');
            api.prop({});
        })();
        await Promise.resolve();
        assert.equal(mounts, 0);
        if (cancel) {
            controller.abort();
            await assert.rejects(opening, {name:'AbortError'});
            assert.throws(() => api.prop({}), {name:'AbortError'});
            assert.equal(mounts, 0);
        } else {
            framing.moving = false;
            await opening;
            assert.equal(mounts, 1);
        }
    }
});

test('all daily shots refer only to shipped directions or recordings in all eight locales', () => {
    const locales = ['zh-CN','zh-TW','en','ja','ko','pt','es','ru'];
    for (let day = 1; day <= 14; ++day) {
        const f = fixture(day);
        const plan = f.root.Yui15Layouts[day];
        const number = String(day).padStart(2,'0');
        for (const locale of locales) {
            const dialogue = JSON.parse(read('dialogue/' + locale + '.json'));
            const text = JSON.parse(read('lessons/' + number + '/' + locale + '.json'));
            for (const id of Object.keys(plan.lines || {})) {
                assert.ok(dialogue[(day <= 7 ? '1-' : '2-') + id], locale + ' / voice ' + id);
            }
            for (const id of Object.keys(plan.steps || {})) {
                assert.ok(id === 'intro' || id === 'outro' || text.steps[id], locale + ' / ' + day + ' / ' + id);
            }
        }
        for (const id of ['intro', ...Object.keys(plan.steps || {}), 'outro']) {
            f.shot.step(id);
            for (const key of ['actor','bar','card']) {
                const point = f.shot.layout[key];
                if (point) assert.ok(point.x >= 0 && point.x <= 1 && point.y >= 0 && point.y <= 1, key);
            }
        }
        f.stop();
    }
});
