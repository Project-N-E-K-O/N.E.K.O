'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const fs = require('node:fs');
const path = require('node:path');
const bundleModel = require('../../experiments/yui-week/model.cjs');

test('the offline model scene initializes both stock pickers for every replay', async t => {
    const dom = new JSDOM('<main></main>', {runScripts: 'outside-only', pretendToBeVisual: true});
    t.after(() => dom.window.close());
    const w = dom.window;
    w.eval(fs.readFileSync(path.resolve(__dirname, '../../static/avatar/avatar-ui-icons.js'), 'utf8'));
    const errors = [];
    w.addEventListener('error', event => errors.push(event.message));
    const slot = w.document.querySelector('main');
    const wrap = w.document.createElement('template');
    // The fixture provides filenames only. No Live2D assets are needed in CI.
    wrap.innerHTML = bundleModel({ motion:['idle.motion3.json'], expression:['expressions/xxy.exp3.json'] });
    w.eval(wrap.content.querySelector('script').textContent);
    for (let i=0; i<2; i++) {
        const sent = [];
        const scene = await w.WeekParts.model(slot, (key, value) => sent.push([key, value]));
        const {expr, play, close} = scene.targets();
        assert.equal(expr.disabled, false);
        assert.equal(slot.querySelector('#motion-select').disabled, false);
        expr.click();
        assert.ok(scene.targets().xxy);
        scene.targets().xxy.click();
        assert.equal(play.inert, false);
        play.click();
        scene.do('reset');
        assert.equal(slot.querySelector('#expression-select').selectedIndex, 0);
        assert.equal(scene.targets().xxy, null);
        assert.equal(play.inert, true);
        scene.do('visible', false);
        assert.deepEqual(Object.keys(scene.targets()), []);
        scene.do('visible', true);
        close.click();
        assert.deepEqual(sent.map(([key]) => key), ['expr', 'xxy', 'play', 'close']);
        scene.destroy();
        assert.equal(slot.children.length, 0);
    }
    assert.deepEqual(errors, []);
});
