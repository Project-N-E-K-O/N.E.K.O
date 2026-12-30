'use strict';

// The app and the offline rehearsal use the same approved audio, captions
// and facial frames. Validate the entire replacement before copying it in.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { validateMaster, validateMp3 } = require('../release-audio.cjs');
const { candySignature, candySignatures, validateLine } = require('../extract-app.cjs');
const prefix = 'data:audio/mpeg;base64,';

function checkCandy(lang, clip, text) {
    const tag = lang + '/1-103';
    assert(clip?.src?.startsWith(prefix), tag + ' missing recording');
    const bytes = Buffer.from(clip.src.slice(prefix.length), 'base64');
    assert.equal(clip.text, text, tag + ' transcript');
    assert.equal(candySignature(bytes, clip), candySignatures[lang].clip, tag + ' changed recording or dialogue');
}

function loadCandy(lang) {
    const tag = lang + '/1-103';
    const root = process.env.YUI_CANDY_DIR;
    assert(root, tag + ' requires YUI_CANDY_DIR pointing to the approved candy directory');
    const stem = path.resolve(root, lang, '1-103');
    const line = JSON.parse(fs.readFileSync(stem + '.json', 'utf8'));
    const text = require('../week1-text/' + lang + '.json').voice[103];
    validateLine(line, 1, text, tag);
    const bytes = fs.readFileSync(stem + '.mp3');
    validateMp3(bytes, line.duration, tag, 128);
    const clip = { ...line, src: prefix + bytes.toString('base64') };
    checkCandy(lang, clip, text);
    const master = fs.readFileSync(stem + '.wav');
    validateMaster(master, line.duration, tag);
    assert.equal(createHash('sha256').update(master).digest('hex'), candySignatures[lang].master, tag + ' wrong candy master');
    return clip;
}

module.exports = { loadCandy, checkCandy };
