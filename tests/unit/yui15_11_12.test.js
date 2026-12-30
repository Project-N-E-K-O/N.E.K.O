'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const base = path.resolve(__dirname, '../../static/tutorial/yui15');
const read = file => fs.readFileSync(path.join(base, file), 'utf8');
const json = file => JSON.parse(read(file));
const languages = ['zh-CN', 'zh-TW', 'en', 'es', 'pt', 'ru', 'ja', 'ko'];
const route = ['profile', 'aboutYou', 'impression', 'why', 'sourceClose', 'close'];
const tile = '.nk-quick [id$="-menu-memory"]';

// No DOM text, application state, network or persistence in this fixture.
// A page relay can report only the outcome of a named, read-only action.
async function run(day, { lang = 'zh-CN', menu = false, skip, confirm = 'yes', answer = 'one', abort } = {}) {
    const copy = json('lessons/' + day + '/' + lang + '.json');
    const lines = json('dialogue/' + lang + '.json');
    const spoken = [], relays = [], notes = [], clicks = [], practice = [];
    let props = 0, chat = false;
    const memoryTile = {};
    const window = {
        Yui15Lessons: {},
        YuiGuideHomeInteractionApi: { async closeSettingsPanel() {
            assert.ok(menu);
            menu = false;
        } }
    };
    const document = { createElement(tag) {
        assert.equal(tag, 'span');
        return { setAttribute(name, value) { assert.deepEqual([name, value], ['aria-hidden', 'true']); } };
    } };
    vm.runInNewContext(read('lessons/' + day + '.js'), { window, document });
    const check = key => {
        assert.equal(props, 0);
        assert.equal(copy.steps[key]?.length, 2, key);
        return key !== skip;
    };
    const t = {
        day, lang, copy,
        line: id => lines['2-' + id].text,
        label: id => copy.labels[id],
        prop() { props++; return () => { props--; }; },
        async say(id) {
            assert.ok(lines['2-' + id]?.text);
            spoken.push(id);
            if (abort === id) throw new Error('interrupted');
        },
        find(selector) { assert.equal(selector, tile); return menu ? memoryTile : null; },
        async act(key, selector, options) {
            clicks.push(key);
            if (!check(key)) return false;
            if (key === 'quick') {
                assert.equal(selector, '[id$="-btn-settings"]');
                menu = true;
                assert.ok(options.until());
            } else assert.equal(selector, tile);
            return true;
        },
        async relay(key, page, { target }) {
            assert.equal(page, 'memory');
            assert.equal(target, key === 'back' ? 'close' : key);
            relays.push(target);
            return check(key);
        },
        async note(key) { check(key); notes.push(key); },
        async choice(key, ids) {
            assert.equal(key, 'choice');
            assert.equal(skip, 'unavailable');
            assert.deepEqual(Array.from(ids), ['one', 'two']);
            return answer;
        },
        async practice(key, spec) {
            chat = true;
            practice.push(key);
            if (!check(key)) return null;
            if (skip === 'offline' || skip === 'unavailable') return { ok: false, reason: skip };
            if (key === 'send') {
                assert.equal(spec.action, 'send');
                assert.equal(spec.fixedDraft, true);
                assert.equal(spec.draft, copy.draft);
                assert.deepEqual(Array.from(spec.messages, m => m.text), [copy.start, copy.reply]);
                return { ok: true, action: spec.action };
            }
            assert.equal(spec.action, 'choice');
            const ids = key === 'confirm' ? ['yes', 'no'] : ['one', 'two'];
            assert.deepEqual(Array.from(spec.choices, c => c.id), ids);
            assert.deepEqual(Array.from(spec.choices, c => c.text), ids.map(t.label));
            assert.equal(spec.messages[0].text, key === 'confirm' ? copy.question : t.line(day === 11 ? 1101 : 1205));
            return { ok: true, action: spec.action, choiceId: key === 'confirm' ? confirm : answer };
        },
        async closeChat() { chat = false; }
    };
    let result;
    try { result = await window.Yui15Lessons[day](t); }
    finally { assert.equal(props, 0); assert.equal(chat, false); }
    return { spoken, relays, notes, clicks, practice, menu, afterChat:result?.afterChat };
}

for (const lang of languages) {
    test(lang + ' has both complete voice branches, native labels and a local-only bookmark example', async () => {
        const lines = json('dialogue/' + lang + '.json');
        const words = json('../../locales/' + lang + '.json');
        for (const day of [11, 12]) {
            const copy = json('lessons/' + day + '/' + lang + '.json');
            const shape = json('lessons/' + day + '/zh-CN.json');
            for (const part of ['steps', 'labels']) assert.deepEqual(Object.keys(copy[part]), Object.keys(shape[part]));
            for (const text of [copy.title, copy.intro, copy.outro, ...Object.values(copy.labels), ...Object.values(copy.steps).flat()]) {
                assert.ok(text.trim());
                assert.doesNotMatch(text, /主人|搭档|搭檔|老师|老師|マスター|주인|\b(?:master|mistress)\b/iu);
            }
            for (let i = 1; i <= 5; i++) {
                const key = '2-' + (100 * day + i);
                assert.ok(lines[key]?.duration > 0 && lines[key].text.trim(), key);
                assert.ok(fs.statSync(path.join(base, '../../assets/tutorial/yui15', lang, key + '.mp3')).size > 100);
            }
            if (day === 11) {
                assert.equal(copy.steps.memory[0], words.avatarMenu.quick.tiles.memory);
                assert.equal(copy.steps.profile[0], words.memory.tabProfile);
                assert.equal(copy.steps.aboutYou[0], words.memory.groupAboutYou);
                assert.equal(copy.steps.why[0], words.memory.actionWhyRemember);
            } else {
                assert.equal(copy.question, words.workNote.confirmSave);
                assert.equal(copy.labels.yes, words.agent.ask.yes);
                assert.equal(copy.labels.no, words.agent.ask.no);
                assert.ok(copy.steps.choice[1].includes(copy.labels.one));
                assert.ok(copy.draft.length < 400);
                assert.match(copy.outro, /8/);
            }
        }
        for (const answer of ['one', 'two']) {
            const candy = await run(11, { lang, answer });
            assert.deepEqual(candy.spoken, [1104, 1105, 1101, answer === 'one' ? 1102 : 1103]);
            assert.deepEqual(candy.relays, route);
            assert.deepEqual(candy.notes, answer === 'one' ? ['candy', 'correction'] : ['candy']);
            const trip = await run(12, { lang, answer });
            assert.deepEqual(trip.spoken, [1204, 1201, 1205, answer === 'one' ? 1202 : 1203]);
            assert.deepEqual(trip.practice, ['send', 'confirm', 'choice']);
        }
    });
}

function framing(day, side = 'left') {
    const window = {
        innerWidth: 1280, innerHeight: 720, addEventListener() {},
        document: { getElementById: () => ({ dataset: { nkSide: side } }) },
        Yui15ActorFrame: { create: () => ({ active: true, place() {} }) },
        Yui15Layouts: {}
    };
    vm.runInNewContext(read('layouts/' + day + '.js'), { window });
    vm.runInNewContext(read('framing.js'), { window });
    const view = { layer: { dataset: {} }, move() {} };
    const frame = window.Yui15Framing.create({ day, view, signal: new AbortController().signal });
    return {
        step(key) { frame.step(key); return frame.layout; },
        line(id) { frame.line('2-' + id, false); return frame.layout; }
    };
}

test('the quick menu and each handoff keep the same frame until the memory page closes', () => {
    const { step, line } = framing(11);
    assert.deepEqual(step('quick'), step('memory'));
    const visit = step('profile');
    assert.equal(visit.bar, null);
    for (const key of route.slice(1, -1).concat('back')) assert.deepEqual(step(key), visit);
    assert.deepEqual(step('choice'), line(1101));
    for (const id of [1102, 1103]) assert.deepEqual(line(id).bar, step('choice').bar);
});

test('bookmark and candy choices keep the input below the instructions through both outcomes', () => {
    const bookmark = framing(12);
    assert.deepEqual(bookmark.step('send'), bookmark.step('confirm'));
    assert.deepEqual(bookmark.line(1205), bookmark.step('choice'));
    for (const id of [1202, 1203]) {
        assert.deepEqual(bookmark.line(id).bar, bookmark.step('choice').bar);
    }
    for (const side of ['left', 'right']) {
        const trip = framing(12, side);
        const shots = [framing(11, side).step('choice'), trip.step('send'), trip.step('confirm'), trip.step('choice')];
        for (const { actor, card, bar } of shots) {
            // Allow a 430px compact bar and the 388px card on either side of a 1280px desktop.
            const direction = side === 'left' ? 1 : -1;
            const left = 1280 * bar.x - 215;
            assert.ok(left > 0 && left + 430 < 1280);
            assert.ok(direction * 1280 * (bar.x - actor.x) > 215);
            assert.ok(direction * 1280 * (card.x - actor.x) > 194);
            assert.ok((bar.y - card.y) * 720 > 360);
            assert.ok((1 - bar.y) * 720 > 150);
        }
    }
});

test('an empty list, missing source or closed memory window still leaves the fictional clue', async () => {
    for (const skip of ['quick', 'memory', ...route.slice(0, -1), 'back']) {
        const r = await run(11, { skip });
        const index = route.indexOf(skip);
        assert.deepEqual(r.relays, ['quick', 'memory'].includes(skip) ? [] :
            index < 0 ? route : [...route.slice(0, index + 1), 'close']);
        assert.deepEqual(r.notes, ['candy', 'correction']);
    }
    assert.deepEqual((await run(11, { menu: true })).clicks, ['memory']);
});

test('the memory visit only folds the quick menu opened for this lesson', async () => {
    for (const menu of [true, false]) {
        for (const skip of [undefined, 'quick', 'memory', 'impression', 'back']) {
            assert.equal((await run(11, { menu, skip })).menu, menu);
        }
    }
});

test('declining ends immediately; skipping never answers a choice or confirms a save', async () => {
    const declined = await run(12, { confirm: 'no' });
    assert.deepEqual(declined.practice, ['send', 'confirm']);
    assert.deepEqual(declined.notes, ['declined']);
    assert.deepEqual(declined.spoken, [1204, 1201]);
    assert.equal(declined.afterChat, 'quiet');
    for (const skip of ['send', 'confirm', 'offline']) {
        const r = await run(12, { skip });
        assert.deepEqual(r.notes, ['skipped']);
        if (skip !== 'confirm') assert.ok(!r.practice.includes('confirm'));
    }
    assert.deepEqual((await run(11, { skip: 'choice' })).spoken, [1104, 1105, 1101]);
    assert.deepEqual((await run(12, { skip: 'choice' })).spoken, [1204, 1201, 1205]);
});

test('only a missing chat surface offers a second way to answer the story question', async () => {
    for (const day of [11, 12]) {
        const r = await run(day, { skip: 'unavailable', answer: 'two' });
        assert.equal(r.spoken.at(-1), 100 * day + 3);
        assert.ok(!r.practice.includes('confirm'));
    }
});

test('interruption removes the story prop and closes the exercise', async () => {
    await assert.rejects(run(11, { abort: 1104 }), /interrupted/);
    await assert.rejects(run(12, { abort: 1201 }), /interrupted/);
    await assert.rejects(run(11, { abort: 1102 }), /interrupted/);
    await assert.rejects(run(12, { abort: 1202 }), /interrupted/);
});
