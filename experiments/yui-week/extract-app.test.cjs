'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { checkAll, parseAssignment, validateLine, validateMp3 } = require('./extract-app.cjs');
const { encodeClip } = require('./release-audio.cjs');
const lines = require('../../static/tutorial/yui15/dialogue/zh-CN.json');

test('app exports omit retired and bonus takes only from the first week', () => {
    const { appVoiceIds } = require('./extract-app.cjs');
    const first = require('./week1-text/zh-CN.json').voice;
    const second = require('./week2-copy/zh-CN.json').voice;
    const selected = appVoiceIds(1, first);
    assert.equal(Object.keys(first).length, 87);
    assert.equal(selected.length, 68);
    assert.deepEqual(Object.keys(first).filter(id => !selected.includes(id)).map(Number), [
        105, 106, 111, 801, 802, 803, 804, 805, 806, 807, 808, 809, 901, 902, 903, 904, 1204, 1301, 1303,
    ]);
    assert.deepEqual(appVoiceIds(2, second), Object.keys(second));
    assert.deepEqual(new Set(selected.map(id => '1-' + id)), new Set(Object.keys(lines).filter(key => key.startsWith('1-'))));
});

test('the app ships 110 recordings per locale, without requiring the offline export', () => {
    const { jobs, mp3Bytes, jsonBytes } = checkAll();
    assert.equal(jobs.length, 8 * 110);
    assert(mp3Bytes > 0 && jsonBytes > 0);
    const originals = jobs.filter(job => ['1-103.mp3', '2-1302.mp3'].includes(path.basename(job.file)));
    assert.equal(originals.length, 16);
    assert.equal(jobs.length - originals.length, 864);
    assert.ok(!lines['1-1301'] && lines['2-1301'].text);
    assert.deepEqual(lines['1-101'].cues, [[0, lines['1-101'].text]]);
    assert.deepEqual(Array.from({ length: 6 }, (_, i) => lines['0-' + (1601 + i)].cues.length), [2, 1, 3, 1, 2, 3]);
    assert.equal(lines['2-1303'].cues.length, 5);
});

test('voice banks can be sparse arrays or dictionaries, never executable scripts', () => {
    const marker = 'window.voiceBank=';
    assert.deepEqual(parseAssignment('\n' + marker + '[null,{"fps":60}];\n', marker), [null, { fps: 60 }]);
    assert.deepEqual(parseAssignment(marker + '{"101":{}};', marker), { 101: {} });
    assert.throws(() => parseAssignment('other={};', marker), /literal/);
    assert.throws(() => parseAssignment(marker + 'getVoices();', marker), SyntaxError);
    assert.throws(() => parseAssignment(marker + '{};more();', marker), SyntaxError);
});

test('reject missing or mistimed cues, leaked source data and corrupt facial data', () => {
    const line = lines['1-101'];
    const check = delta => validateLine({ ...line, ...delta }, 1, line.text, 'test');
    assert.throws(() => check({ src: 'embedded' }), /fields/);
    assert.throws(() => check({ say: '' }), /fields/);
    assert.throws(() => check({ text: 'different' }), /transcript/);
    assert.throws(() => check({ cues: [] }), /opening cue/);
    assert.throws(() => check({ cues: [[0, 'a'], [0, 'b']] }), /cue/);
    assert.throws(() => check({ cues: [[0, 'a'], [line.duration, 'b']] }), /cue/);
    assert.throws(() => check({ cues: [[0, 'b']] }), /subtitles/);
    assert.throws(() => check({ frames: line.frames.slice(1) }), /frame count/);
    for (const invalid of [[-1, 0], [NaN, 0], [.2, 119], [.2, 601]]) {
        assert.throws(() => check({ frames: [invalid, ...line.frames.slice(1)] }), /RMS or pitch/);
    }
});

test('MP3 metadata, gapless duration and payload are checked even without ffmpeg', () => {
    const file = path.resolve(__dirname, '../../static/assets/tutorial/yui15/zh-CN/1-101.mp3');
    const source = fs.readFileSync(file);
    const duration = lines['1-101'].duration;
    validateMp3(source, duration, 'test', 96);
    assert.throws(() => validateMp3(source, duration, 'test', 128), /MP3/);
    assert.throws(() => validateMp3(source, duration + 1 / 48000, 'test'), /duration/);
    assert.throws(() => validateMp3(source.subarray(0, -1), duration, 'test'), /truncated/);
    for (const offset of [56, 4096]) {
        const damaged = Buffer.from(source);
        damaged[offset] ^= 1;
        assert.throws(() => validateMp3(damaged, duration, 'test'), /CRC/);
    }
});

test('keep the approved sign-off and reject any second transcode before starting FFmpeg', async () => {
    const input = id => fs.readFileSync(path.resolve(__dirname, '../../static/assets/tutorial/yui15/zh-CN', id + '.mp3'));
    const original = input('2-1302');
    const line = lines['2-1302'];
    validateMp3(original, line.duration, 'sign-off', 128);
    assert.throws(() => validateMp3(original, line.duration, 'sign-off', 96), /MP3/);
    const preserved = await encodeClip(original, line, { keepOriginal: true });
    assert.equal(preserved.bytes, original);
    assert.deepEqual(preserved.frames, line.frames);
    const compact = input('1-101');
    await assert.rejects(encodeClip(compact, lines['1-101']), /WAV/);
    await assert.rejects(encodeClip(original, line), /WAV/);
    await assert.rejects(encodeClip(compact, lines['1-101'], { keepOriginal: true }), /MP3/);
});

function pcmMaster(samples) {
    const master = Buffer.alloc(44 + samples * 4);
    master.write('RIFF');
    master.writeUInt32LE(master.length - 8, 4);
    master.write('WAVEfmt ', 8);
    master.writeUInt32LE(16, 16);
    master.writeUInt16LE(3, 20);
    master.writeUInt16LE(1, 22);
    master.writeUInt32LE(48000, 24);
    master.writeUInt32LE(192000, 28);
    master.writeUInt16LE(4, 32);
    master.writeUInt16LE(32, 34);
    master.write('data', 36);
    master.writeUInt32LE(samples * 4, 40);
    return master;
}

test('a PCM master must be mono float32 at 48 kHz with the exact sample count', () => {
    const { validateMaster } = require('./release-audio.cjs');
    const master = pcmMaster(800);
    validateMaster(master, 1 / 60, 'master');
    assert.throws(() => validateMaster(master, 801 / 48000, 'master'), /sample count/);
    assert.throws(() => validateMaster(master.subarray(0, -4), 1 / 60, 'master'), /master/);
    for (const offset of [20, 22, 24, 34]) {
        const invalid = Buffer.from(master);
        invalid[offset] ^= 1;
        assert.throws(() => validateMaster(invalid, 1 / 60, 'master'), /float32/);
    }
});

test('day 1 approval binds dialogue, cue timing and MP3 bytes as a unit', () => {
    const { candySignature } = require('./extract-app.cjs');
    const clip = lines['1-103'];
    const file = path.resolve(__dirname, '../../static/assets/tutorial/yui15/zh-CN/1-103.mp3');
    const mp3 = fs.readFileSync(file);
    const original = candySignature(mp3, clip);
    assert.notEqual(original, candySignature(mp3, { ...clip, text: clip.text + '!' }));
    assert.notEqual(original, candySignature(mp3, { ...clip, cues: [[.1, clip.text]] }));
    assert.notEqual(original, candySignature(mp3.subarray(1), clip));
});

test('seat review pins all 48 PCM sources, their direction and the encoded results before merging', async t => {
    const { seatApprovals, seatPackage, installedPack } = require('./extract-app.cjs');
    const { languages, combine, locale } = require('../yui-everyday/audio/build.cjs');
    const root = path.resolve(__dirname, 'virtual-seat');
    const source = lines['1-101'];
    const pcm = pcmMaster(Math.round(source.duration * 48000));
    const bytes = fs.readFileSync(path.resolve(__dirname, '../../static/assets/tutorial/yui15/zh-CN/1-101.mp3'));
    const scripts = Object.fromEntries(languages.map(lang => [lang, locale(lang).voice]));
    const read = fs.readFileSync;
    let master = pcm, changeLine = line => line;
    t.mock.method(fs, 'writeFileSync', () => assert.fail('review must not publish'));
    t.mock.method(fs, 'readFileSync', (file, ...args) => {
        if (!file.startsWith(root + path.sep)) return read(file, ...args);
        const lang = path.basename(path.dirname(file));
        const [, id, ext] = /^0-(160[1-6])\.(wav|json)$/.exec(path.basename(file));
        const last = lang === languages.at(-1) && id === '1606';
        if (ext === 'wav') return last ? master : pcm;
        const parts = scripts[lang][id].split('|');
        const cues = parts.map((text, i) => [source.duration * i / parts.length, text]);
        const line = { ...source, text: combine(lang, parts), cues };
        return JSON.stringify(last ? changeLine(line) : line);
    });
    // Exercise the actual merge and MP3 checks without FFmpeg or a private voice directory.
    const encode = t.mock.method(require('./release-audio.cjs'), 'encodeClip', async (wav, line, options) => {
        assert.equal(wav, pcm);
        assert(!options.keepOriginal);
        return { bytes, frames: line.frames.map(([, pitch]) => [.015, pitch]) };
    });
    const { signatures } = await seatPackage(root);
    assert.equal(Object.keys(signatures).length, 48);
    const approved = seatApprovals(JSON.parse(JSON.stringify(signatures)));
    const { packs } = await seatPackage(root, approved);
    assert.equal(encode.mock.callCount(), 96);
    for (const lang of languages) {
        const merged = installedPack(lang, approved, packs.get(lang));
        assert.equal(merged.files.size, 6);
        assert.equal(Object.keys(merged.lines).length, 110);
        assert.deepEqual(merged.lines['0-1601'].frames[0], [.015, source.frames[0][1]]);
        assert.deepEqual(merged.lines['1-103'], require('../../static/tutorial/yui15/dialogue/' + lang + '.json')['1-103']);
    }
    const tag = languages.at(-1) + '/0-1606';
    const partial = { ...approved };
    delete partial[tag];
    assert.throws(() => seatApprovals(partial), /inventory/);
    const wrong = { ...approved, [tag]: { ...approved[tag], clip: '0'.repeat(64) } };
    assert.throws(() => installedPack(languages.at(-1), wrong, packs.get(languages.at(-1))), /changed recording/);
    master = bytes;
    await assert.rejects(seatPackage(root), /WAV/);
    master = Buffer.from(pcm);
    master.writeFloatLE(.02, 44);
    await assert.rejects(seatPackage(root, approved), /wrong seat master/);
    master = pcm;
    changeLine = line => ({ ...line, frames: [[.9, 220], ...line.frames.slice(1)] });
    await assert.rejects(seatPackage(root, approved), /changed seat performance/);
    changeLine = line => ({ ...line, text: 'legacy', cues: [[0, 'legacy']] });
    await assert.rejects(seatPackage(root), /seat copy/);
    assert.equal(encode.mock.callCount(), 96, 'the last input must pass before encoding starts');
});
