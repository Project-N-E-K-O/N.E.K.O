// vn-actions.js match(): library.json tags are Simplified Chinese only; ALIASES adds English /
// Japanese / Traditional Chinese forms. Chinese results must be exactly what the tags alone give.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const actionsSource = fs.readFileSync(path.join(projectRoot, 'static', 'theater', 'curtain', 'vn', 'vn-actions.js'), 'utf8');
const libText = fs.readFileSync(path.join(projectRoot, 'static', 'theater', 'curtain', 'vn', 'actions', 'library.json'), 'utf8');
const library = JSON.parse(libText).actions;

// Loads vn-actions.js in a bare context with the real library; resolves to { api, fetches }.
function load(source) {
    const fetches = [];
    const window = { addEventListener() {}, dispatchEvent() {} };
    const context = vm.createContext({
        window,
        document: { currentScript: { src: 'http://127.0.0.1/static/theater/curtain/vn/vn-actions.js?v=abc123' } },
        setTimeout: () => 0,
        clearTimeout() {},
        CustomEvent: function CustomEvent() {},
        unescape,
        encodeURIComponent,
        fetch(url, opts) {
            fetches.push({ url, opts });
            if (url.indexOf('/actions/library.json') >= 0) return Promise.resolve({ ok: true, json: async () => JSON.parse(libText) });
            return Promise.resolve({ ok: false, json: async () => null });
        },
    });
    vm.runInContext(source, context);
    return new Promise((resolve) => setImmediate(() => setImmediate(() => resolve({ api: window.DemoVNActions, fetches }))));
}

// vm results come from another realm: compare as plain data.
const plain = (v) => JSON.parse(JSON.stringify(v));

// The same module with the alias pass removed: the tag-only baseline.
const tagOnlySource = actionsSource.replace('.concat(matchAliases(seg))', '');

function chineseCorpus() {
    const out = [];
    library.forEach((a) => {
        out.push(a.name || '', a.intent || '', (a.tags || []).join('，'));
        (a.tags || []).forEach((t) => out.push(t));
    });
    return out.concat(['她害羞地转过身去，偷偷回头看', '点点头，然后挥了挥手', '歪着脑袋想了想', '叹了口气，无奈地摇头',
        '双手抱胸，哼了一声', '脸一红，捂住嘴偷笑', '拍着手跳了起来', '凑过来看着你', '后退一步', '深深地鞠了一躬', '抬起头看着天空']);
}

test('Chinese matching is unchanged by the aliases', async () => {
    assert.notEqual(tagOnlySource, actionsSource, 'alias pass not found in match()');
    const [withAliases, tagOnly] = await Promise.all([load(actionsSource), load(tagOnlySource)]);
    assert.equal(withAliases.api.list().length, library.length);
    for (const text of chineseCorpus()) {
        const got = plain(withAliases.api.match(text));
        assert.deepEqual(got, plain(tagOnly.api.match(text)), text);
        assert.ok(!got.some((h) => h.alias), 'alias hit on Chinese text: ' + text);
    }
});

test('English, Japanese and Traditional Chinese actions match', async () => {
    const { api } = await load(actionsSource);
    const first = (t) => (api.match(t)[0] || {}).id || null;
    const cases = {
        'nods': 'look.nod', 'Nods eagerly': 'look.nod_eager', 'nods off': 'idle.doze',
        'shakes her head': 'look.shake', 'shook his head gently': 'look.shake_soft',
        'waves': 'gest.wave.right', 'bows deeply': 'emo.grateful', 'looks away': 'look.away',
        'tilts her head': 'look.tilt', 'smiles softly': 'emo.happy.soft', 'laughs': 'react.giggle_burst',
        'Laughs out loud': 'pose.lean_back_laugh', 'sighs': 'react.sigh', 'crosses her arms': 'pose.arms_crossed',
        'blushes': 'react.blush_sudden', 'covers her mouth': 'gest.cover_mouth', 'claps her hands': 'gest.clap',
        'jumps for joy': 'emo.happy.bounce', 'jumps in surprise': 'react.startle', 'turns around': 'emo.shy.turn_away',
        'shyly turns away': 'emo.shy.turn_away', 'steps closer': 'pose.lean_in', 'leans forward': 'pose.lean_in',
        'steps back': 'pose.lean_back',
        'うなずく': 'look.nod', '首をかしげる': 'look.tilt', '手を振る': 'gest.wave.right', 'ため息をつく': 'react.sigh',
        '腕を組む': 'pose.arms_crossed', '顔を赤らめる': 'react.blush_sudden', '目をそらす': 'look.away', 'お辞儀する': 'emo.grateful',
        '點點頭': 'look.nod', '搖頭': 'look.shake', '歪頭': 'look.tilt', '揮手': 'gest.wave.right', '嘆氣': 'react.sigh',
    };
    for (const [text, id] of Object.entries(cases)) assert.equal(first(text), id, text);
    // Whole words only
    assert.equal(api.match('node').length, 0);
    assert.equal(api.match('the waiver').length, 0);
    // Several actions in one bracket keep text order
    assert.deepEqual(plain(api.match('she smiles, then waves goodbye').map((h) => h.id)), ['emo.happy.soft', 'gest.wave.right']);
});

test('every alias points at an action in the library', () => {
    const ids = new Set(library.map((a) => a.id));
    const aliasIds = [...actionsSource.matchAll(/^ {4}'([a-z_.]+)': \{ en:/gm)].map((m) => m[1]);
    assert.ok(aliasIds.length >= 40);
    assert.deepEqual(aliasIds.filter((id) => !ids.has(id)), []);
});

test('library and bindings are fetched with the asset version, not no-store', async () => {
    const { fetches } = await load(actionsSource);
    const lib = fetches.find((f) => f.url.indexOf('/actions/library.json') >= 0);
    assert.ok(lib);
    assert.equal(lib.url, '/static/theater/curtain/vn/actions/library.json?v=abc123');
    for (const f of fetches) assert.ok(!f.opts || f.opts.cache !== 'no-store', f.url);
    assert.ok(!/no-store/.test(actionsSource));
});
