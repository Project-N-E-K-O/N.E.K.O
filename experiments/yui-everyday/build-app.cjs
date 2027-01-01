'use strict';

// In-app build. Reproduce the page from the checkout without an audition
// directory. Imports need the approved original banks and their PCM masters.
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { parseArgs } = require('node:util');
const { assemble, langs } = require('./assemble.cjs');
const { locale, combine, validate } = require('./audio/build.cjs');
const { validateMp3, encodeClip, decodeAndCheck } = require('../yui-week/release-audio.cjs');

const target = path.resolve(__dirname, '../../static/tutorial/encounter');
const installed = path.join(target, 'voices');
const dataPrefix = 'data:audio/mpeg;base64,';
const keep = new Set(['1510', '1511']);
const ids = Array.from({ length: 12 }, (_, i) => String(i + 1501));

function recording(line, tag, bitrate) {
    const encoded = line.src.slice(dataPrefix.length);
    const bytes = Buffer.from(encoded, 'base64');
    assert(bytes.toString('base64') === encoded, tag + ' invalid base64');
    validateMp3(bytes, line.duration, tag, bitrate);
    return bytes;
}

function readEpisode(source, lang, original) {
    const prefix = 'window.YuiTakes=window.YuiTakes||{};\nwindow.YuiTakes[' + JSON.stringify(lang) + ']=';
    const text = source.replace(/\r\n/g, '\n').trim();
    if (!text.startsWith(prefix) || !text.endsWith(';')) throw Error('Invalid voice bank for ' + lang);
    const data = JSON.parse(text.slice(prefix.length, -1));
    const { name, ui, voice } = locale(lang);
    const bank = {};
    for (const id of ids) {
        const line = data.bank[id];
        const tag = lang + '/' + id;
        if (!line?.cues?.length) throw Error('Missing recording ' + tag);
        validate(line, tag);
        const parts = voice[id].split('|').map(part => part.trim());
        if (line.text !== combine(lang, parts) || parts.length !== line.cues.length ||
            line.cues.some((cue, index) => cue[1] !== parts[index])) {
            throw Error('Recording does not match subtitles ' + tag);
        }
        assert(line.cues[0][0] === 0 && line.cues.every(cue => cue.length === 2), tag + ' invalid cues');
        assert(line.frames.length === Math.ceil(Math.round(line.duration * 48000) / 800) &&
            line.frames.every(frame => Array.isArray(frame) && frame.length === 2 &&
                Number.isFinite(frame[0]) && frame[0] >= 0 && frame[0] < 1 &&
                (frame[1] === 0 || Number.isInteger(frame[1]) && frame[1] >= 120 && frame[1] <= 600)),
            tag + ' invalid lip frames');
        if (keep.has(id)) assert.equal(line.mood, 'shy', tag + ' changed performance');
        recording(line, tag, original || keep.has(id) ? 128 : 96);
        bank[id] = line;
    }
    return { prefix, name, ui, bank };
}

function serialize({ prefix, name, ui, bank }) {
    const payload = JSON.stringify({ name, ui, bank })
        .replaceAll('<', '\\u003c').replaceAll('\u2028', '\\u2028').replaceAll('\u2029', '\\u2029');
    return prefix + payload + ';\n';
}

function episode(source, lang) {
    return serialize(readEpisode(source, lang, false));
}

function approvedSource(masters, manifest, line, tag, keepOriginal) {
    const ref = manifest[tag];
    assert(ref && ref.text === line.text && ref.keepOriginal === keepOriginal &&
        ref.samples === Math.round(line.duration * 48000), tag + ' wrong master entry');
    const sha = bytes => createHash('sha256').update(bytes).digest('hex');
    const original = Buffer.from(line.src.slice(dataPrefix.length), 'base64');
    assert.equal(sha(original), ref.mp3.original.sha256, tag + ' wrong original');
    if (keepOriginal) return original;
    const wav = fs.readFileSync(path.join(masters, tag + '.wav'));
    assert.equal(sha(wav), ref.masterSha256, tag + ' wrong PCM master');
    return wav;
}

async function build({ out = target, voices = installed, masters = process.env.YUI_AUDIO_MASTERS,
    check = false, decode = false, voicesOnly = false } = {}) {
    // Never make an extra lossy generation when rebuilding the page from the checkout.
    const original = path.relative(installed, voices) !== '';
    if (original) assert(masters, 'Importing a voice bank requires --masters or YUI_AUDIO_MASTERS');
    const manifest = original && JSON.parse(fs.readFileSync(path.resolve(masters, '../manifest.json'), 'utf8'));
    const packs = langs.map(lang => {
        const source = fs.readFileSync(path.join(voices, lang + '.js'), 'utf8');
        return { lang, data: readEpisode(source, lang, original) };
    });
    if (original || decode) {
        const jobs = packs.flatMap(({ lang, data }) => ids.map(id => ({
            line: data.bank[id], tag: lang + '/3-' + id, keepOriginal: keep.has(id),
        })));
        // Bound the number of simultaneous FFmpeg processes. Publish only after
        // all languages have passed the same release checks.
        async function worker() {
            while (jobs.length) {
                const { line, tag, keepOriginal } = jobs.shift();
                if (original) {
                    const input = approvedSource(masters, manifest, line, tag, keepOriginal);
                    const { bytes, frames } = await encodeClip(input, line, { tag, keepOriginal });
                    line.src = dataPrefix + bytes.toString('base64');
                    line.frames = frames;
                }
                const bytes = recording(line, tag, keepOriginal ? 128 : 96);
                if (decode) await decodeAndCheck(bytes, line, tag);
            }
        }
        await Promise.all([worker(), worker(), worker()]);
    }
    const files = new Map(packs.map(({ lang, data }) => ['voices/' + lang + '.js', serialize(data)]));
    if (!voicesOnly) {
        const page = assemble({ app: true }).replace(/\r\n/g, '\n').replace(/[ \t]+$/gm, '');
        files.set('stage.html', page);
    }
    if (!check) fs.mkdirSync(path.join(out, 'voices'), { recursive: true });
    for (const [relative, bytes] of files) {
        const file = path.join(out, relative);
        if (check) {
            if (fs.readFileSync(file, 'utf8') !== bytes) throw Error('Out of date: ' + relative);
        } else if (!fs.existsSync(file) || fs.readFileSync(file, 'utf8') !== bytes) {
            fs.writeFileSync(file, bytes);
        }
    }
    console.log(check ? 'Checked' : 'Built', files.size, 'files,', ids.length * langs.length, 'voice clips');
}

if (require.main === module) {
    const { values } = parseArgs({ options: {
        voices: { type: 'string' }, masters: { type: 'string' }, 'voices-only': { type: 'boolean' },
        out: { type: 'string' }, check: { type: 'boolean' }, decode: { type: 'boolean' }
    } });
    build({ ...values, voicesOnly: values['voices-only'] }).catch(error => {
        console.error(error.message);
        process.exitCode = 1;
    });
}
module.exports = { episode, build };
