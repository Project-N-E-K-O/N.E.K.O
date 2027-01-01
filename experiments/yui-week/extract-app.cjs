'use strict';

// From the repository root:
//   node experiments/yui-week/extract-app.cjs [--check] [--decode]
//   node experiments/yui-week/extract-app.cjs --review-seat --seat <dir>
//   node experiments/yui-week/extract-app.cjs --write-seat --seat <dir>
//   node experiments/yui-week/extract-app.cjs --write <encounter> --masters <masters> --candy <candy> --seat <dir>
// Each <dir>/<lang>/0-1601 .. 0-1606 has a post-gain float32 WAV and a
// six-field JSON line. Review prints only proposed signatures. Save the
// reviewed JSON as dub/seat-signatures.json before either write command.
// First unpack the tutorial audio via the normal build or scripts/tutorial_audio.py.
// --decode also verifies every lip frame against real PCM with ffmpeg.
// No code from the export is run.
const assert = require('node:assert/strict');
const { parseArgs } = require('node:util');
const codec = require('./release-audio.cjs');
const { validateMaster, validateMp3, decodeAndCheck } = codec;
const { createHash } = require('node:crypto');
const { combine } = require('../yui-everyday/audio/build.cjs');
const fs = require('node:fs');
const path = require('node:path');
const retainedKey = '2-1302';
const candyKey = '1-103';
const keepOriginal = key => key === retainedKey || key === candyKey;
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');
// Each first-day signature pins the new audio and its own text, subtitle
// timing, mood and facial frames together, independent of JSON property order.
const candySignatures = {
    "zh-CN": {
        "clip": "d83900559239974384247c7eb0e12358618466f74fbe8629ffa61dd687a2a69d",
        "master": "e122cc01885ae13587d832c9fbaf7d4bd5aeb26f322871a1ca7da11c4c50b1d1"
    },
    "zh-TW": {
        "clip": "875f8134ee2b766170547240e7b2b5a867bedd198acd8e1e3085404b826219a6",
        "master": "ceca8f62e4631dbe88697b3a0bc9454698bdcf49fe6a16fb84fafc0e00c49c30"
    },
    "en": {
        "clip": "dee58233d7663e6871978c5953c48058682ef2c55a2f0942593f52f70535b9f6",
        "master": "efdb9b646c455c3d3d606a972b831a724c46964ba9495ab7f2c8d5b4401003d7"
    },
    "es": {
        "clip": "e4944d8a1c2cc6e3beb8a42a54bab644f16e6e5ca06d59478f777c68804875a0",
        "master": "58a36d2b4b03fc88aa1937303418c0bf620ea2392ae8c2c7a5fd764e81e8741d"
    },
    "pt": {
        "clip": "6da370389064efadfc0b29b3d49faa4523d358230cb26b2dce7e31815d3555e2",
        "master": "70783878eb25d227fa9be94c1fde79ec18968fd7570532f4f3652a94514eea58"
    },
    "ru": {
        "clip": "322754252df5b89da2ab5fc77a5c303e388998dc0e2492f7998f38c0b00fb887",
        "master": "c2c002058da1259511360ff61afcb1e36bcbc8989750baa6d0e6398953f6bbb8"
    },
    "ja": {
        "clip": "b281379d614e7b531a72fd2d3f93c1899f2f12aa628eee7db0652583840e4fec",
        "master": "ed78f87f7e06d94f3a8f83bfd6e3a99915b7fd1fb00c80f02bf2d160b7322a91"
    },
    "ko": {
        "clip": "87fa3d27aa9729567d502af60656894623994b679c6f3172ad82715c2ec96734",
        "master": "3544f4ec337a8ec277439964fc192d80e23944ace9d482c9c93489edd279b202"
    }
};
function metadata(line) {
    const { text, duration, fps, frames, cues, mood } = line;
    return JSON.stringify([text, duration, fps, frames, cues, mood]);
}
function clipSignature(bytes, line) {
    return createHash('sha256').update(bytes).update(metadata(line)).digest('hex');
}
// Keep the approved day 13 sign-off byte for byte in every locale.
const retainedHash = {
    "en": "6ed79c21f57fc59337372411a48289f28b29f843f45fad6fc668a521c78e0b41",
    "es": "2a8dd53ad07130a04cf0a476a5a53c36acdf5636ba63d9646ac65d03326b10c9",
    "ja": "5b4b664bc80e011dc573849406a94851b5a95d279abd7a366958be97dd1bfc7b",
    "ko": "91e5f78c80c47cb49ae9bb49533dd16913c3f33b76f23df6e10e50a873161489",
    "pt": "a49c0d73b2d480210d366b69e35acba0546d3ab45285453526fb80837f7e83f6",
    "ru": "c589062a5c6f80c116a17ba4a74b0b248ebb1ab38743aabed3b1742d54fe5209",
    "zh-CN": "30c733592ec7eb6bea7c2d68dbab3efe698a4c39ec6f5976a0a041c7f071a106",
    "zh-TW": "bfca80b8ee13a179b22f556dfb01afe77256bc8e4381088fdd4d35d7e0d0400b"
};
const languages = ['zh-CN', 'zh-TW', 'ja', 'ko', 'en', 'es', 'pt', 'ru'];
const audio = path.resolve(__dirname, '../../static/assets/tutorial/yui15');
const dialogue = path.resolve(__dirname, '../../static/tutorial/yui15/dialogue');
const read = file => fs.readFileSync(file, 'utf8').trim();
const dict = file => JSON.parse(read(file));
const mp3File = (lang, key) => path.join(audio, lang, key + '.mp3');
const linesFile = lang => path.join(dialogue, lang + '.json');
const prefix = 'data:audio/mpeg;base64,';

function parseAssignment(code, marker) {
    const value = code.trim();
    assert(value.startsWith(marker), 'Expected a literal ' + marker);
    return JSON.parse(value.slice(marker.length).trim().replace(/;$/, ''));
}

function weekBank(root, lang, week) {
    const days = path.join(root, 'days');
    const html = read(path.join(days, lang + '-week' + week + '.html'));
    const marker = 'window.voiceBank=';
    const scripts = html.matchAll(/<script\s+src="assets\/([a-f0-9]{24})\.js"/g);
    let bank;
    for (const [, hash] of scripts) {
        const asset = fs.readFileSync(path.join(days, 'assets', hash + '.js'));
        // Most scripts are large shared model data. Do not parse them as voices.
        if (!asset.subarray(0, 128).toString('utf8').trimStart().startsWith(marker)) continue;
        assert(!bank, 'Duplicate bank in ' + lang + ' week ' + week);
        assert.equal(createHash('sha256').update(asset).digest('hex').slice(0, 24), hash, 'Changed asset ' + hash);
        bank = parseAssignment(asset.toString('utf8'), marker);
    }
    assert(bank, 'Missing bank in ' + lang + ' week ' + week);
    return bank;
}

function seatScript(lang) {
    const seat = dict(path.join(__dirname, '../yui-everyday/locales', lang + '.json')).voice;
    return Object.fromEntries(seatKeys.map(key => [key.slice(2), seat[key.slice(2)]]));
}

// Validate the complete offline inventory before selecting the app's lines.
// The earlier candy scene, bonus games and reserved lines belong to week 1
// of the offline preview. Week 2 uses some of the same numbers for new lines.
const offlineOnly = new Set([
    '1-105', '1-106', '1-111',
    '1-801', '1-802', '1-803', '1-804', '1-805', '1-806', '1-807', '1-808', '1-809',
    '1-901', '1-902', '1-903', '1-904', '1-1204', '1-1301', '1-1303',
]);

function appVoiceIds(week, script) {
    return Object.keys(script).filter(id => !offlineOnly.has(week + '-' + id));
}

function scriptsFor(lang) {
    const first = dict(path.join(__dirname, 'week1-text', lang + '.json')).voice;
    const second = dict(path.join(__dirname, 'week2-copy', lang + '.json')).voice;
    assert.equal(Object.keys(first).length, 87);
    assert.equal(Object.keys(second).length, 36);
    return [seatScript(lang), first, second];
}

// Each reviewed seat performance has three independent checks. A different
// source RMS must be rejected even though encoding recomputes it for playback.
const seatKeys = Array.from({ length: 6 }, (_, i) => '0-' + (1601 + i));
const seatTags = languages.flatMap(lang => seatKeys.map(key => lang + '/' + key));
const signatureFile = path.join(__dirname, 'dub/seat-signatures.json');

function seatApprovals(signatures) {
    if (signatures === undefined) {
        assert(fs.existsSync(signatureFile), 'Missing reviewed dub/seat-signatures.json. Use --review-seat --seat <dir> to propose signatures.');
        signatures = dict(signatureFile);
    }
    assert.deepEqual(Object.keys(signatures).sort(), [...seatTags].sort(), 'seat approval inventory');
    for (const tag of seatTags) {
        const entry = signatures[tag];
        assert.deepEqual(Object.keys(entry).sort(), ['clip', 'master', 'metadata'], tag + ' signature fields');
        assert(Object.values(entry).every(hash => typeof hash === 'string' && /^[a-f0-9]{64}$/.test(hash)),
            tag + ' invalid signature');
    }
    return signatures;
}

function seatInput(lang, key, line, master, reference, approved) {
    const tag = lang + '/' + key;
    validateLine(line, 0, reference, tag);
    assert.equal(line.text, combine(lang, reference.split('|')), tag + ' seat transcript');
    validateMaster(master, line.duration, tag);
    const hashes = { master: sha256(master), metadata: sha256(metadata(line)) };
    if (approved) {
        assert.equal(hashes.master, approved.master, tag + ' wrong seat master');
        assert.equal(hashes.metadata, approved.metadata, tag + ' changed seat performance');
    }
    return hashes;
}

async function seatPackage(root, approved) {
    const signatures = {}, packs = new Map(), jobs = [];
    for (const lang of languages) {
        const voice = seatScript(lang);
        const pack = { lang, lines: {}, files: new Map() };
        packs.set(lang, pack);
        for (const key of seatKeys) {
            const tag = lang + '/' + key;
            const stem = path.join(root, lang, key);
            const line = dict(stem + '.json');
            const master = fs.readFileSync(stem + '.wav');
            signatures[tag] = seatInput(lang, key, line, master, voice[key.slice(2)], approved?.[tag]);
            const { text, duration, mood, cues, frames, fps } = line;
            pack.lines[key] = { text, duration, mood, cues, frames, fps };
            jobs.push({ pack, key, tag, line, master });
        }
    }
    // The exact buffers checked above go to the encoder. No path in a source
    // file or an old voice bank can redirect a clip to a lossy intermediate.
    await eachClip(jobs, async ({ pack, key, tag, line, master }) => {
        const { bytes, frames } = await codec.encodeClip(master, line, { tag });
        const result = pack.lines[key];
        result.frames = frames;
        const clip = clipSignature(bytes, result);
        signatures[tag].clip = clip;
        if (approved) assert.equal(clip, approved[tag].clip, tag + ' changed seat recording or dialogue');
        pack.files.set(key, bytes);
    });
    return { signatures, packs };
}

function extract(root, lang, scripts, candy, { lines, files }) {
    // The old export's voices/*.js contains an obsolete first meeting.
    // Only the two numbered week banks supplement the reviewed seat pack.
    for (const week of [1, 2]) {
        const script = scripts[week];
        const voices = weekBank(root, lang, week);
        // The original Chinese first-week bank is a sparse JSON array.
        assert.deepEqual(Object.keys(voices).filter(id => voices[id] != null),
            Object.keys(script), lang + ' week ' + week + ' inventory');
        for (const id of appVoiceIds(week, script)) {
            const key = week + '-' + id;
            if (key === candyKey) {
                // The old offline scene has a different performance and script.
                const stem = path.join(candy, lang, key);
                lines[key] = dict(stem + '.json');
                files.set(key, fs.readFileSync(stem + '.mp3'));
                continue;
            }
            const clip = voices[id];
            assert(clip && clip.src?.startsWith(prefix), lang + '/' + key + ' missing recording');
            const { duration, mood, frames, fps } = clip;
            const text = week === 1 ? script[id] : clip.text;
            const cues = week === 1 && !clip.cues ? [[0, text]] : clip.cues;
            const base64 = clip.src.slice(prefix.length);
            const bytes = Buffer.from(base64, 'base64');
            assert(bytes.toString('base64') === base64, lang + '/' + key + ' invalid base64');
            lines[key] = { text, duration, mood, cues, frames, fps };
            files.set(key, bytes);
        }
    }
    return { lines, files };
}

function validateLine(line, week, reference, tag) {
    assert.deepEqual(Object.keys(line).sort(), ['cues', 'duration', 'fps', 'frames', 'mood', 'text'], tag + ' fields');
    const { text, duration, mood, frames, fps, cues } = line;
    assert(typeof text === 'string' && text.trim() && !text.includes('|'), tag + ' text');
    assert(['happy', 'surprised', 'shy', 'neutral'].includes(mood), tag + ' mood');
    assert(Number.isFinite(duration) && duration > 0 && fps === 60, tag + ' timing');
    assert(Array.isArray(frames) && frames.length === Math.ceil(Math.round(duration * 48000) / 800), tag + ' frame count');
    for (const frame of frames) {
        assert(Array.isArray(frame) && frame.length === 2, tag + ' lip frame');
        const [env, f0] = frame;
        assert(Number.isFinite(env) && env >= 0 && env < 1 &&
            (f0 === 0 || Number.isInteger(f0) && f0 >= 120 && f0 <= 600), tag + ' invalid RMS or pitch');
    }
    assert(Array.isArray(cues) && cues.length && cues[0][0] === 0, tag + ' missing opening cue');
    let prev = -1;
    for (const cue of cues) {
        assert(Array.isArray(cue) && cue.length === 2, tag + ' cue format');
        const [t, words] = cue;
        assert(Number.isFinite(t) && t > prev && t < duration && typeof words === 'string' && words.trim(), tag + ' cue');
        prev = t;
    }
    // The first-week transcript preserves typographic apostrophes and spaces.
    // Week two has a few punctuation/phrase-break differences in the approved takes.
    if (week === 1) assert.equal(text, reference, tag + ' transcript');
    const normalize = s => s.replace(/[\s’']/gu, '');
    const spoken = s => s.replace(/[\s\p{P}]/gu, '');
    assert.equal(normalize(cues.map(c => c[1]).join('')), normalize(text), tag + ' subtitles');
    if (week === 2) assert.equal(spoken(text), spoken(reference.join('')), tag + ' week two copy');
    if (week === 0) assert.equal(cues.map(c => c[1]).join('|'), reference, tag + ' seat copy');
}

function checkLanguage(lang, scripts, lines, files, approved, original = false) {
    const expected = scripts.flatMap((script, week) => appVoiceIds(week, script).map(id => week + '-' + id)).sort();
    assert.deepEqual(Object.keys(lines).sort(), expected, lang + ' dialogue inventory');
    assert.deepEqual([...files.keys()].sort(), expected, lang + ' MP3 inventory');
    for (const key of expected) {
        const [week, id] = key.split('-');
        const tag = lang + '/' + key;
        validateLine(lines[key], Number(week), scripts[week][id], tag);
        const bytes = files.get(key);
        const highRate = keepOriginal(key) || (original && week !== '0');
        validateMp3(bytes, lines[key].duration, tag, highRate ? 128 : 96);
        if (week === '0' || key === candyKey) {
            const signature = week === '0' ? approved[tag] : candySignatures[lang];
            assert.equal(clipSignature(bytes, lines[key]), signature.clip, tag + ' changed recording or dialogue');
        }
        if (key === retainedKey) {
            assert.equal(sha256(bytes), retainedHash[lang], tag + ' changed original');
        }
    }
}

function writeChanged(file, bytes) {
    if (fs.existsSync(file) && fs.readFileSync(file).equals(bytes)) return;
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, bytes);
}

async function eachClip(jobs, work) {
    let next = 0;
    async function worker() {
        while (next < jobs.length) await work(jobs[next++]);
    }
    await Promise.all(Array.from({ length: 2 }, worker));
}

async function writeAll(root, masters, candy, seats, approved) {
    const manifest = dict(path.resolve(masters, '../manifest.json'));
    // Preflight the entire 128 kbps source set. No output is written until every
    // newly encoded MP3 has been decoded and its exact sample count verified.
    const packs = languages.map(lang => {
        const scripts = scriptsFor(lang);
        const { lines, files } = extract(root, lang, scripts, candy, seats.get(lang));
        checkLanguage(lang, scripts, lines, files, approved, true);
        return { lang, scripts, lines, files };
    });
    const jobs = packs.flatMap(pack => [...pack.files.keys()].filter(key => !seatKeys.includes(key))
        .map(key => ({ pack, key })));
    await eachClip(jobs, async ({ pack, key }) => {
        const { lang, lines, files } = pack;
        const tag = lang + '/' + key;
        const original = files.get(key);
        const master = fs.readFileSync(path.join(key === candyKey ? candy : masters, lang, key + '.wav'));
        validateMaster(master, lines[key].duration, tag);
        if (key === candyKey) {
            assert.equal(sha256(master), candySignatures[lang].master, tag + ' wrong candy master');
            await decodeAndCheck(original, lines[key], tag);
        } else {
            const source = manifest[tag];
            assert.equal(sha256(original), source?.mp3?.original?.sha256, tag + ' different original');
            assert.equal(sha256(master), source.masterSha256, tag + ' wrong master');
        }
        const output = await codec.encodeClip(keepOriginal(key) ? original : master, lines[key], {
            tag, keepOriginal: keepOriginal(key),
        });
        files.set(key, output.bytes);
        lines[key].frames = output.frames;
    });
    for (const { lang, scripts, lines, files } of packs) checkLanguage(lang, scripts, lines, files, approved);
    publish(packs);
}

function publish(packs) {
    for (const { lang, lines, files } of packs) {
        for (const [key, bytes] of files) writeChanged(mp3File(lang, key), bytes);
        writeChanged(linesFile(lang), Buffer.from(JSON.stringify(lines) + '\n'));
    }
}

function installedPack(lang, approved, replacements) {
    const lines = dict(linesFile(lang));
    const files = new Map();
    for (const name of fs.readdirSync(path.join(audio, lang))) {
        assert(/^[012]-\d+\.mp3$/.test(name), lang + ' unexpected recording ' + name);
        const key = name.slice(0, -4);
        if (!replacements?.files.has(key)) files.set(key, fs.readFileSync(mp3File(lang, key)));
    }
    if (replacements) {
        Object.assign(lines, replacements.lines);
        for (const [key, bytes] of replacements.files) files.set(key, bytes);
    }
    checkLanguage(lang, scriptsFor(lang), lines, files, approved);
    return { lang, lines, files: replacements?.files ?? files };
}

function checkAll() {
    const approved = seatApprovals();
    const jobs = [];
    let mp3Bytes = 0, jsonBytes = 0;
    for (const lang of languages) {
        const { lines, files } = installedPack(lang, approved);
        for (const [key, data] of files) {
            mp3Bytes += data.length;
            jobs.push({ file: mp3File(lang, key), line: lines[key] });
        }
        jsonBytes += fs.statSync(linesFile(lang)).size;
    }
    return { jobs, mp3Bytes, jsonBytes };
}

async function decodeAll(jobs) {
    let maxError = 0;
    await eachClip(jobs, async ({ file, line }) => {
        const delta = await decodeAndCheck(fs.readFileSync(file), line, file);
        maxError = Math.max(maxError, delta);
    });
    return maxError;
}

async function main(args) {
    const { values } = parseArgs({ args, options: {
        check: { type: 'boolean' }, decode: { type: 'boolean' }, write: { type: 'string' },
        masters: { type: 'string' }, candy: { type: 'string' }, seat: { type: 'string' },
        'write-seat': { type: 'boolean' }, 'review-seat': { type: 'boolean' },
    } });
    const review = values['review-seat'], seatOnly = values['write-seat'];
    const modes = [values.write, review, seatOnly, values.check].filter(Boolean);
    assert(modes.length <= 1, 'Choose one of --check, --review-seat, --write-seat or --write');
    if (!values.write) assert(!values.masters && !values.candy, 'Only --write accepts --masters and --candy');
    if (review || seatOnly || values.write) {
        assert(values.seat, 'Supply --seat <dir> with all 48 approved WAV and JSON pairs');
        if (review) {
            assert(!values.decode, 'Review already decodes the newly encoded clips');
            const { signatures } = await seatPackage(path.resolve(values.seat));
            console.log(JSON.stringify(signatures, null, 2));
            return;
        }
        const masters = values.masters || process.env.YUI_AUDIO_MASTERS;
        if (values.write) assert(masters && values.candy, 'Use --write <encounter> --masters <masters> --candy <candy> --seat <dir>');
        const approved = seatApprovals();
        const { packs } = await seatPackage(path.resolve(values.seat), approved);
        if (seatOnly) {
            // Validate every merged bank before touching even the first locale.
            publish(languages.map(lang => installedPack(lang, approved, packs.get(lang))));
        } else {
            await writeAll(path.resolve(values.write), path.resolve(masters), path.resolve(values.candy), packs, approved);
        }
    } else {
        assert(!values.seat, 'Use --review-seat, --write-seat or --write with --seat');
    }
    const { jobs, mp3Bytes, jsonBytes } = checkAll();
    console.log(languages.length + ' locales, ' + jobs.length + ' lines, ' + mp3Bytes + ' MP3 bytes, ' + jsonBytes + ' JSON bytes');
    if (values.decode) {
        const selected = seatOnly ? jobs.filter(job => seatKeys.includes(path.basename(job.file, '.mp3'))) : jobs;
        console.log(selected.length, 'clips decoded, maximum per-frame RMS error', await decodeAll(selected));
    }
}

module.exports = { parseAssignment, validateMp3, validateLine, checkAll, candySignature: clipSignature, candySignatures,
    seatApprovals, seatPackage, installedPack, appVoiceIds };
if (require.main === module) main(process.argv.slice(2)).catch(e => { console.error(e.message); process.exitCode = 1; });
