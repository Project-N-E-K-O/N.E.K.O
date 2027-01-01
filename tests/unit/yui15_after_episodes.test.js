'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync, readdirSync } = require('node:fs');
const { join } = require('node:path');
const { matches } = require('../../experiments/yui-everyday/i18n-audit/check-addresses.cjs');

const tutorial = join(__dirname, '../../static/tutorial');
const openings = join(tutorial, 'yui15/after');
const episodes = join(tutorial, 'icebreaker/episodes');
const load = (dir, file) => JSON.parse(readFileSync(join(dir, file), 'utf8'));
const days = Array.from({ length: 15 }, (_, i) => String(i + 1).padStart(2, '0'));
const variants = {
    '01': ['ear', 'cushion', 'other'], '07': ['photo', 'declined'],
    '13': ['both', 'one'], '15': ['A', 'B']
};
const latin = /\p{Script=Latin}/u;
const scripts = {
    'zh-CN': /\p{Script=Han}/u, 'zh-TW': /\p{Script=Han}/u,
    ja: /[\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Han}]/u,
    ko: /\p{Script=Hangul}/u, ru: /\p{Script=Cyrillic}/u, en: latin, es: latin, pt: latin
};
const poses = new Set(['listen', 'shy', 'peek', 'bounce', 'ask', 'giggle', 'lean', 'nod', 'surprise', 'aside', 'blush']);

function keys(record, expected, at) {
    assert.ok(record && typeof record === 'object' && !Array.isArray(record), at);
    assert.deepEqual(Object.keys(record).sort(), [...expected].sort(), at);
}
function text(value, lang, at) {
    assert.equal(typeof value, 'string', at);
    assert.equal(value.trim(), value, at);
    assert.match(value, scripts[lang], at);
    assert.doesNotMatch(value, /[=|<>{}\[\]\p{Cc}\uFFFD]|^(?:TODO|TBD|placeholder|null|undefined|[AB]{1,3})$/iu, at);
    assert.doesNotMatch(value, /data:audio|\/voices\/|\.(?:mp3|wav|ogg|opus|webm)\b/i, at);
    assert.deepEqual(matches(value, lang), [], at + ' forbidden address');
    return value.normalize('NFKC').toLowerCase().replace(/[\s\p{P}]/gu, '');
}

// The first pair lives in the opening sheet. Only choices actually reached
// through these pairs can lead to an ending. There is no second root line.
function walk(opening, tree, reference, lang, scene) {
    const visited = new Set(), endings = new Set();
    function visit(path, node, previous) {
        const at = scene + '.' + (path || 'root');
        const leaf = path.length === 3;
        let lines = previous;
        if (path) {
            visited.add(path);
            keys(node, leaf ? ['line', 'pose'] : ['line', 'pose', 'replies'], at);
            assert.ok(poses.has(node.pose), at + ' pose');
            assert.equal(node.pose, reference[path].pose, at + ' localized pose');
        }
        if (node.line !== undefined) {
            const line = text(node.line, lang, at + '.line');
            assert.doesNotMatch(node.line, /[()（）]/u, at + ' spoken stage direction');
            assert.ok(!previous.includes(line), at + ' repeats a previous spoken line');
            lines = [...previous, line];
            if (leaf) {
                endings.add(line);
                return;
            }
        }
        assert.ok(Array.isArray(node.replies) && node.replies.length === 2, at + ' replies');
        const replies = node.replies.map((s, i) => text(s, lang, at + '.replies.' + i));
        assert.notEqual(replies[0], replies[1], at + ' identical choices');
        const a = path + 'A', b = path + 'B';
        assert.ok(tree[a] && tree[b], at + ' missing continuation');
        assert.notEqual(tree[a].line, tree[b].line, at + ' choices have the same result');
        visit(a, tree[a], lines);
        visit(b, tree[b], lines);
    }
    visit('', opening, []);
    keys(tree, visited, scene + ' unreachable nodes');
    assert.equal(endings.size, 8, scene + ' distinct three-choice endings');
    return [...endings].join('\n');
}

test('after-chat data consists only of the daily text sheets, without local voice banks', () => {
    for (const dir of [openings, episodes]) {
        const files = readdirSync(dir, { recursive: true, withFileTypes: true })
            .filter(entry => entry.isFile()).map(entry => entry.name).sort();
        assert.deepEqual(files, days.map(day => day + '.json'), dir);
    }
});

for (const day of days) {
    test('day ' + day + ' connects every localized opening to all three rounds and eight endings', () => {
        const first = load(openings, day + '.json'), next = load(episodes, day + '.json');
        const branches = variants[day] || ['default'];
        keys(first, Object.keys(scripts), day + ' opening languages');
        keys(next, Object.keys(scripts), day + ' episode languages');
        const localized = new Set();
        for (const lang of Object.keys(scripts)) {
            const roots = variants[day] ? first[lang] : { default: first[lang] };
            keys(roots, branches, lang + ' opening branches');
            keys(next[lang], branches, lang + ' episode branches');
            // These lines already played in the lesson. The final curtain
            // shares the same line across routes but the replies must differ.
            if (day === '13') {
                const script = load(join(tutorial, 'yui15/dialogue'), lang + '.json');
                assert.equal(roots.both.line, script['2-1302'].text, lang);
                assert.equal(roots.one.line, script['2-1303'].text, lang);
            }
            if (day === '15') assert.equal(roots.A.line, roots.B.line, lang);
            const choices = new Set();
            for (const branch of branches) {
                const scene = [day, lang, branch].join('.');
                const root = roots[branch];
                // The player's own hiding place has a live answer, never a canned substitute.
                const live = day === '01' && branch === 'other';
                keys(root, live ? ['context', 'replies'] : ['context', 'replies', 'line'], scene);
                text(root.context, lang, scene + '.context');
                const endings = walk(root, next[lang][branch], next['zh-CN'][branch], lang, scene);
                assert.ok(!localized.has(endings), scene + ' copied the endings of another locale or route');
                localized.add(endings);
                choices.add(root.replies.join('\n'));
            }
            assert.equal(choices.size, branches.length, lang + ' distinct opening choices');
        }
    });
}
