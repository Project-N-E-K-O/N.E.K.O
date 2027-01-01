'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { lang, languages } = require('./build-core.cjs');
const { build, original } = require('./dub/bank.cjs');
const { checkCandy } = require('./dub/candy.cjs');
const { translate } = require('./week1-copy.cjs');
const candy = process.env.YUI_CANDY_DIR;

function shipped(locale) {
    const line = require('../../static/tutorial/yui15/dialogue/' + locale + '.json')['1-103'];
    const file = path.resolve(__dirname, '../../static/assets/tutorial/yui15', locale, '1-103.mp3');
    return { ...line, src: 'data:audio/mpeg;base64,' + fs.readFileSync(file, 'base64') };
}

test('all eight first-week scripts match their own approved performance', () => {
    for (const locale of languages) {
        const clip = shipped(locale);
        const text = require('./week1-text/' + locale + '.json').voice[103];
        checkCandy(locale, clip, text);
        assert.throws(() => checkCandy(locale, { ...clip, frames: clip.frames.slice(1) }, text), /changed recording/);
    }
});

test('a subtitle pass cannot relabel a legacy take or reuse its audio under new captions', () => {
    const clip = shipped(lang);
    assert.throws(() => translate({ 103: { ...clip, text: 'legacy' } }), /transcript/);
    assert.throws(() => translate({ 103: { ...clip, src: 'data:audio/mpeg;base64,b2xk' } }), /changed recording/);
    assert.deepEqual(translate({ 103: structuredClone(clip) })[103], clip);
});

test('missing candy data blocks original, dubbed and partial first-week builds only', t => {
    delete process.env.YUI_CANDY_DIR;
    t.after(() => { if (candy !== undefined) process.env.YUI_CANDY_DIR = candy; });
    const bank = { 103: { text: 'legacy' } };
    assert.throws(() => original('en', 1, bank), /YUI_CANDY_DIR/);
    assert.throws(() => build('zh-CN', 1, bank), /YUI_CANDY_DIR/);
    assert.throws(() => build('ja', 1, bank, true), /YUI_CANDY_DIR/);
    assert.equal(bank[103].text, 'legacy');
    assert.equal(original('ja', 2, bank), bank);
    assert.equal(build('zh-CN', 2, bank), bank);
});

// Verify the production bundle when available. No FFmpeg, historical demo
// page, user's portrait or original audition directories are needed.
test('each rehearsal path replaces audio and timing together and bypasses stale picks', { skip: !candy }, t => {
    const read = fs.readFileSync;
    t.mock.method(fs, 'readFileSync', (file, ...args) => {
        // Other, unrelated performances in a partial dub come from this bank.
        if (path.basename(path.dirname(file)) === 'voices' && file.endsWith('.js')) return 'takes[x]={"bank":{}};';
        return read(file, ...args);
    });
    for (const locale of languages) {
        const clip = shipped(locale);
        const legacy = [];
        legacy[103] = { text: 'legacy', src: 'old', duration: 1, frames: [], mood: 'shy' };
        assert.deepEqual(original(locale, 1, structuredClone(legacy))[103], clip);
        const result = build(locale, 1, structuredClone(legacy), true);
        assert.deepEqual(result[103], locale === 'zh-CN' ? clip : { ...clip, dubbed: true });
        assert.equal(legacy[103].src, 'old');
    }
});
