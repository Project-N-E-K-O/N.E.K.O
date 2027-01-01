'use strict';

// Shared by the first two weeks and the finale. Only the offline mastering
// command accepts a source recording. The default checks need no FFmpeg.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const run = require('node:util').promisify(require('node:child_process').execFile);

// All approved clips are gapless LAME-tagged MPEG-1 Layer III, mono, 96 or 128 kbps,
// 48 kHz. Their Info frame carries a CRC-16 of the tag and one of all audio bytes.
const crcTable = Array.from({ length: 256 }, (_, x) => {
    for (let j = 0; j < 8; j++) x = (x >>> 1) ^ ((x & 1) ? 0xa001 : 0);
    return x;
});
function crc16(data) {
    let crc = 0;
    for (const byte of data) crc = (crc >>> 8) ^ crcTable[(crc ^ byte) & 255];
    return crc;
}

function validateMp3(bytes, duration, tag, bitrate = 96) {
    assert(bitrate === 96 || bitrate === 128, tag + ' unsupported bitrate');
    const frameBytes = bitrate * 3; // 1152 samples at 48 kHz, constant bitrate
    const headerBits = bitrate === 96 ? 0xfffb74 : 0xfffb94;
    assert(bytes.length >= 2 * frameBytes && bytes.length % frameBytes === 0, tag + ' truncated MP3');
    for (let at = 0; at < bytes.length; at += frameBytes) {
        assert(bytes.readUIntBE(at, 3) === headerBits && (bytes[at + 3] & 0xc0) === 0xc0, tag + ' MP3 format');
    }
    const info = 21; // 4-byte header and 17 bytes of mono side information
    assert(bytes.toString('ascii', info, info + 4) === 'Info' && bytes.readUInt32BE(info + 4) === 15,
        tag + ' missing gapless metadata');
    const frames = bytes.readUInt32BE(info + 8);
    assert.equal((frames + 1) * frameBytes, bytes.length, tag + ' MP3 frame count');
    assert.equal(bytes.readUInt32BE(info + 12), bytes.length, tag + ' MP3 length');
    const lame = info + 120;
    const delay = bytes.readUInt16BE(lame + 21) >>> 4;
    const padding = bytes.readUInt16BE(lame + 22) & 0xfff;
    assert(Math.abs(frames * 1152 - delay - padding - duration * 48000) < .001, tag + ' duration mismatch');
    const header = Buffer.from(bytes.subarray(0, 190));
    header.writeUInt16BE(0, lame + 34);
    assert.equal(crc16(header), bytes.readUInt16BE(lame + 34), tag + ' MP3 header CRC');
    assert.equal(crc16(bytes.subarray(frameBytes)), bytes.readUInt16BE(lame + 32), tag + ' MP3 audio CRC');
}

// The approved masters are post-trim, post-gain mono float WAV. Parsing RIFF
// chunks also handles FFmpeg's extra fact and LIST chunks before the PCM.
function validateMaster(bytes, duration, tag) {
    assert(bytes.toString('ascii', 0, 4) === 'RIFF' && bytes.toString('ascii', 8, 12) === 'WAVE'
        && bytes.readUInt32LE(4) === bytes.length - 8, tag + ' expected a PCM WAV master');
    let fmt = false, samples = 0;
    for (let at = 12; at < bytes.length;) {
        assert(at + 8 <= bytes.length, tag + ' truncated master');
        const name = bytes.toString('ascii', at, at + 4);
        const size = bytes.readUInt32LE(at + 4);
        at += 8;
        assert(at + size + (size & 1) <= bytes.length, tag + ' truncated WAV chunk');
        if (name === 'fmt ') {
            assert(!fmt && size >= 16 && bytes.readUInt16LE(at) === 3
                && bytes.readUInt16LE(at + 2) === 1 && bytes.readUInt32LE(at + 4) === 48000
                && bytes.readUInt32LE(at + 8) === 192000 && bytes.readUInt16LE(at + 12) === 4
                && bytes.readUInt16LE(at + 14) === 32, tag + ' expected mono 48 kHz float32 PCM');
            fmt = true;
        } else if (name === 'data') {
            assert(fmt && samples === 0 && size > 0 && size % 4 === 0, tag + ' invalid PCM data');
            samples = size / 4;
        }
        at += size + (size & 1);
    }
    assert(samples > 0 && Math.abs(samples - duration * 48000) < .001, tag + ' master sample count');
}

async function ffmpeg(args) {
    const result = await run('ffmpeg', ['-v', 'error', '-xerror', '-nostdin', '-threads', '1',
        '-filter_threads', '1', ...args], { windowsHide: true, encoding: 'buffer', maxBuffer: 16 * 1024 * 1024 });
    return result.stdout;
}

// FFmpeg reads and writes the LAME trim data reliably on seekable files. Keep
// input and output separate, even if several locales are built in parallel.
async function processClip(source, line, tag, encode) {
    const root = process.env.YUI_AUDIO_TMP || os.tmpdir();
    fs.mkdirSync(root, { recursive: true });
    const dir = fs.mkdtempSync(path.join(root, 'yui-audio-'));
    const input = path.join(dir, encode ? 'source.wav' : 'check.mp3'), output = path.join(dir, 'release.mp3');
    try {
        fs.writeFileSync(input, source);
        let bytes = source;
        if (encode) {
            await ffmpeg(['-i', input, '-map', '0:a:0', '-map_metadata', '-1', '-ac', '1', '-ar', '48000',
                '-threads', '1', '-c:a', 'libmp3lame', '-id3v2_version', '0', '-b:a', '96k', output]);
            bytes = fs.readFileSync(output);
            validateMp3(bytes, line.duration, tag);
        }
        const raw = await ffmpeg(['-i', encode ? output : input, '-vn', '-f', 'f32le', 'pipe:1']);
        const pcm = new Float32Array(raw.buffer, raw.byteOffset, raw.length / 4);
        assert.equal(pcm.length, Math.round(line.duration * 48000), tag + ' decoded sample count');
        assert.equal(line.fps, 60, tag + ' lip clock');
        assert.equal(line.frames.length, Math.ceil(pcm.length / 800), tag + ' lip count');
        let maxError = 0;
        const frames = line.frames.map(([env, f0], j) => {
            const start = j * 800, end = Math.min(start + 800, pcm.length);
            let power = 0;
            for (let i = start; i < end; i++) power += pcm[i] * pcm[i];
            const rms = Math.sqrt(power / (end - start));
            assert(Number.isFinite(rms) && rms < 1, tag + ' invalid RMS at frame ' + j);
            if (!encode) {
                const delta = Math.abs(rms - env);
                assert(delta < .0001, tag + ' envelope mismatch at frame ' + j);
                maxError = Math.max(maxError, delta);
            }
            return [Number(rms.toFixed(5)), f0];
        });
        return { bytes, frames, maxError };
    } finally {
        fs.rmSync(input, { force: true });
        fs.rmSync(output, { force: true });
        fs.rmdirSync(dir);
    }
}

async function encodeClip(source, line, { keepOriginal = false, tag = 'voice' } = {}) {
    // Never create another lossy generation from an existing release clip.
    if (keepOriginal) {
        validateMp3(source, line.duration, tag, 128);
        return { bytes: source, frames: line.frames };
    }
    validateMaster(source, line.duration, tag);
    const { bytes, frames } = await processClip(source, line, tag, true);
    return { bytes, frames };
}

async function decodeAndCheck(bytes, line, tag) {
    const { maxError } = await processClip(bytes, line, tag, false);
    return maxError;
}

module.exports = { validateMaster, validateMp3, encodeClip, decodeAndCheck };
