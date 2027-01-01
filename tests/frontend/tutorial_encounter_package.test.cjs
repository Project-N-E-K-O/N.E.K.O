'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const { episode, build } = require('../../experiments/yui-everyday/build-app.cjs');

const out = path.resolve(__dirname, '../../static/tutorial/encounter');
const voices = path.join(out, 'voices');

test('the app stage renders the reviewed episode without packing a second copy of the desktop', async () => {
    const html = fs.readFileSync(path.join(out, 'stage.html'), 'utf8');
    assert.ok(html.includes('/static/yui-lolita/yui-lolita.model3.json'));
    assert.ok(html.includes('/static/libs/live2dcubismcore.min.js'));
    assert.ok(html.includes('/static/react/neko-chat/neko-chat-window.iife.js'));
    assert.ok(!html.includes('data:audio/') && !html.includes('application/octet-stream;base64'));
    assert.deepEqual(fs.readdirSync(voices).filter(file => file.endsWith('.js')).sort(),
        ['en.js', 'es.js', 'ja.js', 'ko.js', 'pt.js', 'ru.js', 'zh-CN.js', 'zh-TW.js']);
    await build({ out, voices, check: true });
});

test('a rehearsal cannot replace a missing line, old translation or mistimed voice in the app', () => {
    const source = fs.readFileSync(path.join(voices, 'zh-CN.js'), 'utf8');
    const start = source.indexOf(']=') + 2;
    const data = JSON.parse(source.slice(start).trim().slice(0, -1));
    const serialize = () => source.slice(0, start) + JSON.stringify(data) + ';\n';
    assert.deepEqual(Object.keys(data.bank), Array.from({ length: 12 }, (_, i) => String(1501 + i)));
    assert.throws(() => episode(source, 'ja'), /Invalid voice bank/);
    data.bank[1511].cues[0][1] += '?';
    assert.throws(() => episode(serialize(), 'zh-CN'), /does not match subtitles/);
    data.bank[1511].cues[0][0] = -1;
    assert.throws(() => episode(serialize(), 'zh-CN'), /invalid subtitle boundary/);
    delete data.bank[1511];
    assert.throws(() => episode(serialize(), 'zh-CN'), /Missing recording/);
});

test('importing original banks without PCM masters cannot start a lossy transcode', async () => {
    await assert.rejects(build({ voices: out, masters: '', check: true }), /requires --masters/);
});

test('80 direct 96 kbps encodes preserve timing and pitch alongside 16 original 128 kbps clips', () => {
    const hash = require('node:crypto').createHash('sha256');
    const timing = require('node:crypto').createHash('sha256');
    for (const lang of ['zh-CN', 'zh-TW', 'ja', 'ko', 'en', 'es', 'pt', 'ru']) {
        const source = fs.readFileSync(path.join(voices, lang + '.js'), 'utf8');
        assert.equal(episode(source, lang), source);
        const { bank } = JSON.parse(source.slice(source.indexOf(']=') + 2).trim().slice(0, -1));
        for (const [id, line] of Object.entries(bank)) {
            const bytes = Buffer.from(line.src.split(',')[1], 'base64');
            const retained = id === '1510' || id === '1511';
            assert.equal(bytes[2], retained ? 0x94 : 0x74, lang + '/' + id);
            timing.update(JSON.stringify([lang, id, line.text, line.mood, line.cues, line.duration,
                line.fps, line.frames.map(frame => frame[1])]));
            if (retained) hash.update(bytes);
        }
    }
    // Only RMS is recomputed. The approved lip clock, pitch, text, mood and cues stay intact.
    assert.equal(timing.digest('hex'), '79e7d66d7004deab54aff397c91fb80b01f623630caebc17af1afb2e3f9709eb');
    // In the order above, 1510 then 1511 from each approved original bank.
    assert.equal(hash.digest('hex'), 'b4a3da13c2053960d3c45e32e5d41830aec8f1cf585321775e2a17300ff2ab4d');
});

test('offline validation rejects damaged MP3 frames, incorrect timing and invalid lip data', () => {
    const source = fs.readFileSync(path.join(voices, 'ja.js'), 'utf8');
    const start = source.indexOf(']=') + 2;
    function rejects(change, reason) {
        const data = JSON.parse(source.slice(start).trim().slice(0, -1));
        change(data.bank[1501]);
        assert.throws(() => episode(source.slice(0, start) + JSON.stringify(data) + ';\n', 'ja'), reason);
    }
    rejects(line => { line.src += '#'; }, /base64/);
    rejects(line => {
        const bytes = Buffer.from(line.src.split(',')[1], 'base64');
        bytes[bytes.length - 1] ^= 1;
        line.src = 'data:audio/mpeg;base64,' + bytes.toString('base64');
    }, /audio CRC/);
    rejects(line => { line.duration += 1 / 48000; }, /duration mismatch|lip frames/);
    rejects(line => { line.frames[0][1] = -1; }, /lip frames/);
    rejects(line => { line.cues[0][0] = .01; }, /invalid cues/);
});
