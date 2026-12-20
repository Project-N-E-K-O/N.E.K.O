// 她头边气泡里的字（static/avatar/avatar-speech-words.js）和它在表情气泡里的出场、收起
// （static/avatar/avatar-reaction-bubble.js）。两份脚本原样放进 jsdom 里跑，时钟是手动走的。
// jsdom 不排版、没有画布，量字退回「每个字 17px」，一行能放 14 个字；真浏览器里的样子在 PR 的截图里看。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');

const ROOT = path.resolve(__dirname, '../..');
const { JSDOM } = createRequire(path.join(ROOT, 'frontend/react-neko-chat/package.json'))('jsdom');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const read = (file) => fs.readFileSync(path.join(ROOT, file), 'utf8').replace(/\r\n/g, '\n');

const TWO = '外面好像停雨了，要不要一起出去走走？我想去上次那家店看看有没有新出的布丁。';
const LONG = '好呀，那我把这个周末从头到尾排一遍，你听听看合不合适。周六上午先睡到自然醒，起来以后把攒了一个星期的衣服洗掉，'
    + '趁着出太阳晾到阳台上。中午别点外卖了，冰箱里还有上次剩下的番茄和鸡蛋，我教你做一个很简单的盖饭，十五分钟就能吃上。'
    + '下午三点出发去公园，那个时候人最少，风也不大。周日我想留白，什么都不排。';

function load(t, { folded = true, face, text, desktop = false, late = false } = {}) {
    const dom = new JSDOM(`<!doctype html><body>
        <div id="react-chat-window-overlay"><div id="react-chat-window-shell" class="${folded ? 'is-minimized' : ''}"></div></div>
        <div id="live2d-container"></div></body>`, { runScripts: 'outside-only', pretendToBeVisual: true });
    const w = dom.window;
    t.after(() => w.close());
    let now = 1000;
    let nextId = 1;
    const timers = new Map();
    const add = (fn, ms) => { timers.set(nextId, { at: now + Math.max(0, Number(ms) || 0), fn }); return nextId++; };
    w.setTimeout = add;
    w.clearTimeout = (id) => timers.delete(id);
    w.requestAnimationFrame = (fn) => add(() => fn(now), 16);
    w.cancelAnimationFrame = (id) => timers.delete(id);
    w.Date.now = () => now;
    w.performance.now = () => now;
    w.matchMedia = () => ({ matches: true });   // 减少动态效果：星不飞，当场算到了
    const clock = {
        async run(ms) {
            const until = now + ms;
            for (;;) {
                const due = [...timers].filter(([, timer]) => timer.at <= until).sort((a, b) => a[1].at - b[1].at)[0];
                if (!due) break;
                timers.delete(due[0]);
                now = Math.max(now, due[1].at);
                due[1].fn();
                await Promise.resolve();
            }
            now = until;
            for (let i = 0; i < 10; i += 1) await Promise.resolve();
        },
        // 卡住了：时间过去了，中间的定时器一个都没按时跑，到点只跑一次
        async stall(ms) {
            now += ms;
            for (const [id, timer] of [...timers].filter(([, timer]) => timer.at <= now)) {
                timers.delete(id);
                timer.fn();
            }
            await Promise.resolve();
        },
        get now() { return now; },
    };
    w.appState = { avatarReactionBubbleEnabled: face !== false, avatarBubbleTextEnabled: text !== false };
    if (desktop) w.__NEKO_MULTI_WINDOW__ = true;
    const bounds = { left: 700, top: 100, right: 1000, bottom: 700, width: 300, height: 600, centerX: 850, centerY: 400 };
    w.live2dManager = { getModelScreenBounds: () => bounds, getHeadScreenAnchor: () => ({ x: 850, y: 190 }), getCurrentModel: () => ({}) };
    w.document.getElementById('live2d-container').getClientRects = () => [bounds];
    // 字占多大：每个字 17px、每行 26px
    const isPage = (el) => el.classList && el.classList.contains('avatar-speech-words-page');
    Object.defineProperty(w.HTMLElement.prototype, 'scrollWidth', { get() { return isPage(this) ? 17 * Math.max(...[...this.children].map((line) => line.textContent.length)) : 0; } });
    Object.defineProperty(w.HTMLElement.prototype, 'offsetHeight', { get() { return isPage(this) ? 26 * this.children.length : 0; } });
    const announced = [];
    const heartbeats = [];
    w.addEventListener('neko-head-words', (event) => {
        announced.push([event.detail.phase, event.detail.turnId]);
        if (event.detail.phase === 'speaking') heartbeats.push(now);
    });
    if (late) {
        // 首页的真实情形：页面上只有气泡那份脚本，写字的那份由它自己去取
        Object.defineProperty(w.document, 'currentScript', { configurable: true, value: { src: 'http://neko.test/static/avatar/avatar-reaction-bubble.js?v=7' } });
    } else {
        w.eval(read('static/avatar/avatar-speech-words.js'));
    }
    w.eval(read('static/avatar/avatar-reaction-bubble.js'));
    w.eval(flatDomainScript('static/app/app-chat-text-utils.js'));
    const page = {
        w, clock, announced, heartbeats,
        fire: (name, detail) => w.dispatchEvent(new w.CustomEvent(name, { detail })),
        bubble: () => w.document.getElementById('avatar-reaction-bubble'),
        visible: () => page.bubble().classList.contains('is-visible'),
        writing: () => page.bubble().classList.contains('has-words'),
        current: () => [...w.document.querySelectorAll('.avatar-speech-words-page')].filter((el) => !el.classList.contains('is-leaving')).at(-1),
        lines: () => [...(page.current()?.children || [])].map((line) => line.textContent),
        said: () => [...(page.current()?.children || [])].map((line) => line.children[0].textContent + line.children[1].textContent).join(''),
        // 她说的原文，连同换行和 Markdown；发出去的样子和 app-chat-adapter.ts 的 emitCompactCaptionUpdate 一样。final：这一段话说完了
        write: (turnId, raw, { segmentId = 's1', final = false } = {}) => {
            const parts = [...w.appChatTextUtils.splitCaptionParts(raw)].map((part) => (final ? { ...part, held: false } : part));
            const line = w.appChatTextUtils.captionLine(parts);
            const hasBlock = parts.some((part) => part.block && !part.held);
            if (final && !line.text && hasBlock) line.text = NOTE;
            if (line.text || hasBlock) page.fire('neko-compact-caption-update', { turnId, segmentId, ...line, parts });
        },
        hideChat: (on) => { w.document.getElementById('react-chat-window-overlay').hidden = on; },
        fold: (on) => w.document.getElementById('react-chat-window-shell').classList.toggle('is-minimized', on),
        // 一轮话：字一段一段到，声音从现在起放 seconds 秒，每 200 毫秒报一次进度
        speak(turnId, seconds) {
            const start = now;
            page.fire('neko-assistant-speech-start', { turnId });
            const beat = () => {
                const at = (now - start) / 1000;
                const active = at < seconds;
                const state = { active, turnId, playbackTurnId: turnId, audioContextTime: at, playbackStartAudioTime: 0, playbackEndAudioTime: seconds, updatedAt: now };
                w.NekoSpeechPlaybackState = state;
                page.fire('neko-speech-playback-state', state);
                if (active) { add(beat, 200); return; }
                // 放空先报一次停，认定说完了再补报一次
                page.fire('neko-assistant-speech-end', { turnId });
                page.fire('neko-speech-playback-state', { ...state, ended: true });
            };
            beat();
        },
    };
    return page;
}

const ready = async (t, options) => {
    const page = load(t, options);
    if (!page.w.document.getElementById('avatar-reaction-bubble')) page.w.document.dispatchEvent(new page.w.Event('DOMContentLoaded'));
    await page.clock.run(0);
    return page;
};

/* ---------- 分页 ---------- */

test('pages keep every character, hold three rows at most, and share a page only when two rows are enough', async (t) => {
    const { w } = await ready(t);
    const { paginate, MAX_ROWS, SHARED_ROWS } = w.NekoSpeechWords;
    const fits = (text) => text.trimEnd().length <= 14;
    const cut = (text) => Array.from(paginate([text], fits, MAX_ROWS, SHARED_ROWS), (page) => Array.from(page));
    for (const text of [TWO, LONG, 'ok', 'See https://example.com/a/very/long/address/that/never/ends now.', '。。。', '一二三四五六七八九十一二三四五六七八九十一二三四五六七八九十一二三四五六七八九十一二三四五六七八九十']) {
        const pages = cut(text);
        assert.equal(pages.flat().join(''), text);
        assert.ok(pages.every((page) => page.length <= MAX_ROWS), JSON.stringify(pages));
        assert.ok(pages.flat().every(fits), JSON.stringify(pages));
    }
    assert.deepEqual(cut(TWO), [['外面好像停雨了，', '要不要一起出去走走？'], ['我想去上次那家店看看', '有没有新出的布丁。']]);
    assert.deepEqual(cut('在呢。我听着。'), [['在呢。我听着。']]);
});

test('what is already laid out does not move when the next sentence arrives', async (t) => {
    const { w } = await ready(t);
    const { paginate, MAX_ROWS, SHARED_ROWS } = w.NekoSpeechWords;
    const fits = (text) => text.trimEnd().length <= 14;
    const all = JSON.parse(JSON.stringify(paginate([LONG], fits, MAX_ROWS, SHARED_ROWS)));
    const half = LONG.slice(0, LONG.indexOf('中午'));
    const first = JSON.parse(JSON.stringify(paginate([half], fits, MAX_ROWS, SHARED_ROWS)));
    assert.deepEqual(all.slice(0, first.length - 1), first.slice(0, -1));
});

/* ---------- 出场、节奏、收起 ---------- */

test('while the chat is a ball her words are written beside her head, in step with her voice', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    assert.equal(page.writing(), true);
    assert.equal(page.w.document.querySelector('.avatar-speech-words').dataset.kind, 'thinking');
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: TWO });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    page.speak('t1', TWO.length / 5);
    await page.clock.run(1500);
    const early = page.said();
    assert.ok(early.length >= 4 && early.length <= 11, early);
    assert.ok(TWO.startsWith(early));
    // 第二句翻到新的一页，前一页不留在上面
    await page.clock.run(4200);
    assert.ok(page.said().startsWith('我想去'), page.said());
    await page.clock.run(6000);
    assert.equal(page.visible(), false);
    assert.equal(page.writing(), false);
    assert.deepEqual(page.announced.at(0), ['speaking', 't1']);
    assert.deepEqual(page.announced.at(-1), ['end', 't1']);
});

test('a long speech is not cut off by the ten seconds an ordinary mood bubble gets', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    page.speak('t1', LONG.length / 5);
    const bubble = () => page.w.document.querySelector('.avatar-speech-words');
    let widest = 0;
    for (let second = 0; second < 25; second += 1) {
        await page.clock.run(1000);
        assert.equal(page.visible(), true, `gone after ${second + 1} s`);
        const width = parseFloat(bubble().style.width);
        assert.ok(width >= widest, 'the bubble may grow but never shrinks while she talks');
        widest = width;
    }
    // Never taken away and brought back in between either.
    assert.deepEqual(page.announced.filter(([phase]) => phase === 'end'), []);
    await page.clock.run(LONG.length * 200);
    assert.equal(page.visible(), false);
});

test('a half-written sentence waits until everything before it has been shown', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '外面好像停雨了，要不要一起出去走走？我想去上次那家店看' });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    await page.clock.run(400);
    const first = ['外面好像停雨了，', '要不要一起出去走走？'];
    assert.deepEqual(page.lines(), first);
    // The rest of the sentence arrives while the first page is being read: that page stays as it is.
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '外面好像停雨了，要不要一起出去走走？我想去。对了，伞呢？' });
    await page.clock.run(1200);
    assert.deepEqual(page.lines(), first);
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '外面好像停雨了，要不要一起出去走走？我想去上次那家店看' });
    await page.clock.run(2600);
    assert.ok(page.lines().join('').startsWith('我想去上次那家店看'), page.lines().join('/'));
});

test('without a voice the words walk at reading speed and then leave', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢。' });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    await page.clock.run(700);
    assert.equal(page.said(), '在呢。');
    await page.clock.run(3000);
    assert.equal(page.visible(), false);
});

test('a voice that starts after the words are through keeps them until she has finished speaking', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢。' });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    await page.clock.run(2300);
    assert.equal(page.said(), '在呢。');
    page.speak('t1', 3);
    await page.clock.run(2500);
    assert.equal(page.visible(), true);
    await page.clock.run(4000);
    assert.equal(page.visible(), false);
});

test('cancelling her voice takes the words away at once', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
    page.speak('t1', 20);
    await page.clock.run(1000);
    page.fire('neko-assistant-speech-cancel', { turnId: 't1' });
    assert.equal(page.visible(), false);
    assert.deepEqual(page.announced.at(-1), ['end', 't1']);
});

/* ---------- 话只出在一处 ---------- */

test('with the chat open the words stay in the chat and the mood bubble is what it was', async (t) => {
    const page = await ready(t, { folded: false });
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: TWO });
    page.speak('t1', 20);
    page.fire('neko-assistant-emotion-ready', { turnId: 't1', emotion: 'happy' });
    await page.clock.run(1000);
    assert.equal(page.visible(), true);
    assert.equal(page.writing(), false);
    assert.equal(page.bubble().classList.contains('has-emotion-art'), true);
    assert.deepEqual(page.announced, []);
    await page.clock.run(9500);
    assert.equal(page.visible(), false, 'ten seconds at most, as before');
});

test('folding the chat half way carries on from where her voice is', async (t) => {
    const page = await ready(t, { folded: false });
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    page.speak('t1', LONG.length / 5);
    await page.clock.run(14000);
    assert.equal(page.visible(), false);
    page.fold(true);
    await page.clock.run(500);
    assert.equal(page.writing(), true);
    const at = LONG.indexOf(page.said().slice(0, 6));
    assert.ok(at > 20 && at < 80, `${at}: ${page.said()}`);
    page.fold(false);
    await page.clock.run(200);
    assert.equal(page.writing(), false);
    assert.deepEqual(page.announced.at(-1), ['end', 't1']);
});

test('a reply without a voice carries on beside her head when the chat folds, also with the mood bubble off', async (t) => {
    const reply = async (runBeforeFold, { ended = true } = {}) => {
        const page = await ready(t, { folded: false, face: false });
        page.fire('neko-assistant-turn-start', { turnId: 't1' });
        page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
        page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
        if (ended) page.fire('neko-assistant-turn-end', { turnId: 't1' });
        await page.clock.run(runBeforeFold);
        assert.equal(page.visible(), false);
        page.fold(true);
        await page.clock.run(200);
        return page;
    };
    const page = await reply(6000);
    assert.equal(page.writing(), true);
    const at = LONG.indexOf(page.said().slice(0, 6));
    assert.ok(at > 20 && at < 60, `${at}: ${page.said()}`);
    await page.clock.run(40000);
    assert.equal(page.visible(), false);

    // Folding the chat long after the reply is over brings nothing back.
    assert.equal((await reply(LONG.length * 125 + 2000)).writing(), false);

    // More of the same reply arriving after the fold starts the writing too.
    const streaming = await ready(t, { folded: false, face: false });
    streaming.fire('neko-assistant-turn-start', { turnId: 't1' });
    streaming.fold(true);
    await streaming.clock.run(100);
    assert.equal(streaming.writing(), false);
    streaming.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: TWO });
    assert.equal(streaming.writing(), true);
});

test('a reply that trickles in is not skipped ahead of the words that have just arrived', async (t) => {
    const page = await ready(t, { folded: false, face: false });
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    const first = LONG.slice(0, LONG.indexOf('周六'));
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: first });
    await page.clock.run(20000);
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    await page.clock.run(500);
    page.fold(true);
    await page.clock.run(200);
    assert.equal(page.writing(), true, 'not taken for a reply that is long over');
    // It picks up a few characters early, on the page before; what has just arrived follows from its beginning.
    assert.ok(first.endsWith(page.lines().join('')) || page.lines().join('').startsWith('周六'), page.lines().join('/'));
    await page.clock.run(2000);
    assert.ok(page.lines().join('').startsWith('周六'), page.lines().join('/'));
});

test('folding the chat inside a sentence that is still being written goes on from there, not from the last full stop', async (t) => {
    const page = await ready(t, { folded: false, face: false });
    const text = '你好！后半句还在继续往下写没有写完';
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    await page.clock.run(1800);   // 8 字一秒，接手时往回退几个字
    page.fold(true);
    await page.clock.run(10);
    assert.equal(page.writing(), true);
    const shown = page.said();
    assert.ok(shown.length >= 7 && shown.length < text.length && text.startsWith(shown), shown);
});

test('closing the chat window altogether counts as folding it', async (t) => {
    const page = await ready(t, { folded: false, face: false });
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    await page.clock.run(1000);
    page.hideChat(true);
    await page.clock.run(100);
    assert.equal(page.writing(), true);
    page.hideChat(false);
    await page.clock.run(100);
    assert.equal(page.writing(), false);
});

test('switching the words on picks up the reply that is still going, also from another window', async (t) => {
  for (const tell of [
    (page) => page.fire('neko-avatar-bubble-text-setting-changed', { enabled: true }),
    (page) => page.fire('neko:settings-changed', { key: 'avatarBubbleTextEnabled', value: true, ok: true, external: true }),
  ]) {
    const page = await ready(t, { face: false, text: false });
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    await page.clock.run(1000);
    assert.equal(page.visible(), false);
    page.w.avatarBubbleTextEnabled = true;
    tell(page);
    assert.equal(page.writing(), true);
  }
});

test('words that arrive after a pause are written one by one, not all at once', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢' });
    await page.clock.run(4000);
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢我听着你慢慢说' });
    await page.clock.run(300);
    assert.ok(page.said().length <= 5, page.said());
});

test('a character made of several code units shows up whole, also where the browser cannot tell characters apart', async (t) => {
  for (const segmenter of [true, false]) {
    const page = await ready(t);
    if (!segmenter) page.w.eval('Intl.Segmenter = undefined');
    const family = '👨‍👩‍👧';
    const flag = '🇯🇵';
    const accented = 'e\u0301';
    const text = `猫🐱${family}👍🏽${flag}❤️${accented}好`;
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    const seen = new Set();
    for (let i = 0; i < 80; i += 1) {
        await page.clock.run(50);
        if (page.visible()) seen.add(page.said());
    }
    const whole = ['猫', '🐱', family, '👍🏽', flag, '❤️', accented, '好'].reduce((all, ch) => all.concat(all.at(-1) + ch), ['']);
    assert.deepEqual([...seen].filter((said) => !whole.includes(said)), []);
    assert.ok(seen.has(text));
    // A string too long for a row is cut between characters as well.
    const rows = Array.from(page.w.NekoSpeechWords.wrapLines(family.repeat(5), (s) => s.length <= 19));
    assert.ok(rows.every((row) => row.length % family.length === 0), JSON.stringify(rows));
    const mixed = `cafe\u0301 ${flag}${flag} ok👍🏽`;
    assert.equal(Array.from(page.w.NekoSpeechWords.wrapLines(mixed, (s) => s.length <= 6)).join(''), mixed);
  }
});

test('a reply taken back while its bubble is closing sends no star to the ball', async (t) => {
    const stars = async (interrupt) => {
        const page = await ready(t);
        page.w.matchMedia = () => ({ matches: false });
        const flights = [];
        page.w.Element.prototype.animate = function animate() {
            if (this.classList.contains('avatar-speech-star-body')) flights.push(1);
            return { finished: Promise.resolve() };
        };
        page.w.document.getElementById('react-chat-window-shell').getBoundingClientRect = () => ({ left: 400, top: 500, width: 50, height: 50 });
        page.fire('neko-assistant-turn-start', { turnId: 't1' });
        page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
        page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢。' });
        page.fire('neko-assistant-turn-end', { turnId: 't1' });
        for (let i = 0; i < 100 && !page.bubble().classList.contains('is-fading'); i += 1) await page.clock.run(50);
        assert.equal(page.bubble().classList.contains('is-fading'), true);
        if (interrupt) page.fire('neko-assistant-speech-cancel', { turnId: 't1' });
        await page.clock.run(1000);
        assert.deepEqual(page.announced.filter(([phase]) => phase === 'end'), [['end', 't1']]);
        return flights.length;
    };
    assert.equal(await stars(false), 1);
    assert.equal(await stars(true), 0);
});

test('the mood bubble does not take over the place the words had beside a PNGTuber', async (t) => {
    const page = await ready(t);
    page.w.live2dManager.getModelScreenBounds = () => null;
    page.w.live2dManager.getCurrentModel = () => null;
    page.w.document.getElementById('live2d-container').getClientRects = () => [];
    const holder = page.w.document.createElement('div');
    holder.id = 'pngtuber-container';
    holder.innerHTML = '<img class="pngtuber-image">';
    page.w.document.body.append(holder);
    const rect = { left: 700, top: 100, right: 1000, bottom: 700, width: 300, height: 600 };
    Object.assign(holder.firstChild, { getClientRects: () => [rect] });
    page.w.Element.prototype.getBoundingClientRect = function box() {
        return this === holder.firstChild ? rect : { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 };
    };
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
    page.speak('t1', 20);
    await page.clock.run(500);
    assert.ok(parseFloat(page.bubble().style.left) > 0, page.bubble().style.left);
    page.w.avatarBubbleTextEnabled = false;
    page.fire('neko-avatar-bubble-text-setting-changed', { enabled: false });
    await page.clock.run(500);
    assert.equal(page.bubble().style.left, '-9999px');
});

test('her words are painted over in screenshots for the model, like the chat history', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: TWO });
    await page.clock.run(1500);
    assert.ok(page.current().closest('[data-neko-capture-mask]'));
});

test('the writing script is fetched once the page is up, and the reply under way is picked up when it arrives', async (t) => {
    const page = await ready(t, { late: true });
    const wanted = [...page.w.document.querySelectorAll('script[src]')];
    assert.deepEqual(wanted.map((el) => el.src), ['http://neko.test/static/avatar/avatar-speech-words.js?v=7']);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
    await page.clock.run(300);
    assert.deepEqual([page.visible(), page.writing()], [true, false], 'until then: the ordinary mood bubble');
    page.w.eval(read('static/avatar/avatar-speech-words.js'));
    wanted[0].onload();
    assert.equal(page.writing(), true);
});

test('words that are on screen stay where they are while the reply is still coming in, whatever the language', async (t) => {
    const scripts = [
        'Sure, I can help with that. Let me check the file first, it will not take long. Version 3.5 reads it.',
        'She said "wait here." Then she left. 1. Wash the rice. 2. Boil the water, then add it. That is all!',
        'Конечно, помогу. Сначала посмотрю файл, это недолго. Потом расскажу.',
        LONG.slice(0, 62),
        '嗯……让我想想，上次那家店好像是在车站旁边的小巷子里，门口有一只橘猫。对，就是那家！',
    ];
    for (const script of scripts) {
        for (const [step, every] of [[5, 300], [2, 400]]) {
            const page = await ready(t);
            const where = `${step} characters every ${every} ms: `;
            page.fire('neko-assistant-turn-start', { turnId: 't1' });
            page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
            let el = null;
            let rows = [];
            let turned = '';      // what was on the pages before this one
            let length = 4;
            let ended = false;
            for (let i = 0; i < 900 && !(ended && !page.writing()); i += 1) {
                if (i % (every / 100) === 0 && !ended) {
                    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: script.slice(0, length).trim() });
                    ended = length >= script.length;
                    if (ended) page.fire('neko-assistant-turn-end', { turnId: 't1' });
                    length += step;
                }
                await page.clock.run(100);
                if (!page.visible() || !page.current()) continue;
                const read = (of) => [...of.children].map((line) => line.children[0].textContent + line.children[1].textContent);
                const now = read(page.current());
                if (page.current() === el) {
                    rows.forEach((row, k) => assert.ok((now[k] || '').startsWith(row), `${where}row ${k} ${JSON.stringify(rows)} -> ${JSON.stringify(now)}`));
                } else {
                    if (el) turned += read(el).join('');
                    el = page.current();
                }
                rows = now;
                assert.ok(script.startsWith(turned + rows.join('')), `${where}${JSON.stringify(turned)} + ${JSON.stringify(rows)}`);
                assert.ok(page.lines().length <= page.w.NekoSpeechWords.MAX_ROWS, page.lines().join('/'));
                // The bubble is wide enough for every row on it, the ones just added included.
                const room = parseFloat(page.w.document.querySelector('.avatar-speech-words-body').style.width);
                const widest = Math.max(...page.lines().map((line) => line.length)) * 17;
                assert.ok(room >= Math.min(widest, 248), `${where}${room} px for ${JSON.stringify(page.lines())}`);
            }
            assert.equal((turned + rows.join('')).trim(), script, where);
        }
    }
});

test('the bubble grows with a row that is added to the page on screen', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: 'Hi' });
    await page.clock.run(500);
    // The last update: a word too long for the first row.
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: 'Hi responsibility' });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    await page.clock.run(1500);
    assert.deepEqual(page.lines(), ['Hi ', 'responsibility']);
    assert.ok(parseFloat(page.w.document.querySelector('.avatar-speech-words-body').style.width) >= 14 * 17);
});

test('a sentence ends at a full stop followed by a space, not inside a number or after the number of a list item', async (t) => {
    const { w } = await ready(t);
    const { paginate, MAX_ROWS, SHARED_ROWS } = w.NekoSpeechWords;
    const pages = (text) => Array.from(paginate([text], (s) => s.trimEnd().length <= 22, MAX_ROWS, SHARED_ROWS), (page) => Array.from(page).join('').trim());
    assert.deepEqual(pages('Sure, I can help with that. Let me look at the file first. It is version 3.5 of the reader.'),
        ['Sure, I can help with that.', 'Let me look at the file first.', 'It is version 3.5 of the reader.']);
    const marked = 'Wow!\uFE0F\u20E3 That is quite something, look at it.';
    for (const page of Array.from(paginate([marked], (s) => s.trimEnd().length <= 12, MAX_ROWS, SHARED_ROWS), (lines) => Array.from(lines).join(''))) {
        assert.ok(!/^[\uFE0F\u20E3]/.test(page), JSON.stringify(page));
    }
    assert.deepEqual(pages('1. Wash the rice three times. 2. Add the water and wait.'), ['1. Wash the rice three times.', '2. Add the water and wait.']);
    for (const text of ['她说：“好。”然后就走了，头也没回地走了很远很远。“等等！”我喊。', 'She said "wait here for me." Then she left the room. "Why?" I asked.']) {
        for (const width of [8, 11, 14, 22]) {
            const cut = Array.from(paginate([text], (s) => s.trimEnd().length <= width, MAX_ROWS, SHARED_ROWS), (page) => Array.from(page).join(''));
            assert.equal(cut.join(''), text);
            assert.ok(cut.every((page) => !/^[”"](\s|然|我)/.test(page)), JSON.stringify(cut));
        }
    }
});

test('a half-written English sentence waits as well', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    const first = 'Sure, I can help with that one.';
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: first + ' Oh' });
    await page.clock.run(1000);
    assert.equal(page.lines().join('').trim(), first);
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: first + ' Oh, and mind version 3.' });
    await page.clock.run(1000);
    assert.equal(page.lines().join('').trim(), first);
});

test('opening the chat right after she has spoken does not leave the mood bubble hanging', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: TWO });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    page.speak('t1', 2.5);      // the words are slower than that
    await page.clock.run(2700);
    assert.equal(page.writing(), true);
    page.fold(false);
    await page.clock.run(1200);
    assert.equal(page.writing(), false);
    assert.equal(page.visible(), false);
});

test('a voice that stopped reporting does not keep the bubble up for ever', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢。' });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    page.fire('neko-speech-playback-state', { active: true, turnId: 't1', playbackTurnId: 't1', audioContextTime: 0, playbackStartAudioTime: 0, playbackEndAudioTime: 2, updatedAt: page.clock.now });
    await page.clock.run(1800);
    assert.equal(page.visible(), true);
    await page.clock.run(4000);
    assert.equal(page.visible(), false);
});

test('an old reply put back in the middle of a turn does not take its place', async (t) => {
    const page = await ready(t, { folded: false, face: false });
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: TWO });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 'old', segmentId: 's1', text: LONG, __replay: true, isTurnEnded: true });
    await page.clock.run(500);
    page.fold(true);
    await page.clock.run(100);
    assert.ok(page.writing() && TWO.startsWith(page.said()), page.said());
});

// In these three the bar is at 16, 20 and 12 characters; her head picks up six characters before that.
test('a fast voice does not make her skip what the chat bar had not shown yet', async (t) => {
    const page = await ready(t, { folded: false });
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    page.speak('t1', LONG.length / 40);      // 40 characters a second; the bar shows 8 at most
    await page.clock.run(2000);
    page.fold(true);
    await page.clock.run(60);
    const at = LONG.indexOf(page.lines().join(''));
    const shown = at + page.said().length;
    assert.ok(at >= 0 && shown >= 9 && shown <= 12, `${shown}: ${page.said()}`);
});

test('text that keeps coming while she speaks does not push the place to go on from ahead', async (t) => {
    const page = await ready(t, { folded: false });
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG.slice(0, 40) });
    page.speak('t1', 10);      // 4 characters a second for what has arrived so far
    await page.clock.run(5000);
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
    page.fold(true);
    await page.clock.run(60);
    const at = LONG.indexOf(page.lines().join(''));
    const shown = at + page.said().length;
    assert.ok(at >= 0 && shown >= 13 && shown <= 16, `${shown}: ${page.said()}`);
});

test('while the text grows faster than it can be shown, the place to go on from keeps moving like the chat bar does', async (t) => {
    const page = await ready(t, { folded: false });
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG.slice(0, 20) });
    page.speak('t1', 40);
    // A few characters every 100 ms, closer together than one shown character: the bar walks on at the voice's pace.
    for (let length = 23; length < 110; length += 3) {
        await page.clock.run(100);
        page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG.slice(0, length) });
    }
    await page.clock.run(3000);
    page.fold(true);
    await page.clock.run(60);
    const at = LONG.indexOf(page.lines().join(''));
    const shown = at + page.said().length;
    assert.ok(at >= 0 && shown >= 6 && shown <= 8, `${shown}: ${page.said()}`);
});

test('without a voice the words start 700 ms after the first of them, however long more keep coming', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    let length = 0;
    const write = async (ms) => {
        for (const until = page.clock.now + ms; page.clock.now < until;) {
            length += 3;
            page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG.slice(0, length) });
            await page.clock.run(100);
        }
    };
    await write(600);
    assert.equal(page.said(), '');
    await write(2200);      // 2.1 seconds of walking at 8 characters a second
    const at = LONG.indexOf(page.lines().join(''));
    const shown = at + page.said().length;
    assert.ok(at >= 0 && shown >= 14 && shown <= 17, `${shown}: ${page.said()}`);
});

test('a gap in the voice does not push the place to go on from ahead; her being through does', async (t) => {
    const reply = async (ended) => {
        const page = await ready(t, { folded: false });
        page.fire('neko-assistant-turn-start', { turnId: 't1' });
        page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
        const beat = (active, at, extra) => page.fire('neko-speech-playback-state', {
            active, turnId: 't1', playbackTurnId: 't1', audioContextTime: at, playbackStartAudioTime: 0, playbackEndAudioTime: at + 1, updatedAt: page.clock.now, ...extra,
        });
        for (let at = 0; at < 1; at += 0.2) { beat(true, at); await page.clock.run(200); }
        beat(false, 1);
        if (ended) beat(false, 1, { ended: true });
        await page.clock.run(1000);
        beat(true, 1);      // the next sentence
        page.fold(true);
        beat(true, 1);
        await page.clock.run(60);
        const start = LONG.indexOf(page.lines().join(''));
        assert.ok(start >= 0, page.lines().join('/'));
        return start + page.said().length;
    };
    // One second of her voice and one of the gap, 8 characters each, minus the few that are shown again.
    const afterGap = await reply(false);
    assert.ok(afterGap >= 8 && afterGap <= 12, String(afterGap));
    assert.ok(await reply(true) > 100);
});

test('a mark that joins the full stop before it stays with it, also when it arrives later', async (t) => {
    for (const mark of ['\uFE0F\u20E3', '\u1AB0', '\u200D']) {
        const page = await ready(t);
        page.fire('neko-assistant-turn-start', { turnId: 't1' });
        page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
        page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: 'Wow!' });
        await page.clock.run(400);
        const seen = new Set();
        page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: `Wow!${mark} That is quite something to look at.` });
        page.fire('neko-assistant-turn-end', { turnId: 't1' });
        for (let i = 0; i < 80 && page.visible(); i += 1) {
            seen.add(page.lines()[0]);
            await page.clock.run(100);
        }
        assert.ok(seen.size >= 2 && ![...seen].some((row) => row.startsWith(mark)), JSON.stringify([...seen]));
    }
});

test('more words for a turn that is just being put away bring it back', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢。' });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    for (let i = 0; i < 100 && !page.bubble().classList.contains('is-fading'); i += 1) await page.clock.run(50);
    assert.equal(page.bubble().classList.contains('is-fading'), true);
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢。' });   // the same again: nothing new
    assert.equal(page.bubble().classList.contains('is-fading'), true);
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's2', text: '对了，记得带伞。' });
    await page.clock.run(800);
    assert.equal(page.visible(), true);
    assert.deepEqual(page.announced.filter(([phase]) => phase === 'end'), []);
    await page.clock.run(4000);
    assert.equal(page.visible(), false);
    assert.equal(page.announced.filter(([phase]) => phase === 'end').length, 1);
});

test('white space alone is nothing new for a bubble that is being put away', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢。' });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    for (let i = 0; i < 100 && !page.bubble().classList.contains('is-fading'); i += 1) await page.clock.run(50);
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢。\n' });
    await page.clock.run(2000);
    assert.equal(page.visible(), false);
});

test('a text with line breaks in it is written to its end, three rows at a time like any other', async (t) => {
    const page = await ready(t);
    const items = ['米', '盐', '鸡蛋', '番茄', '牛奶', '面包', '苹果', '茶', '纸巾', '猫粮'];
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: items.join('\n') });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    let said = '';
    for (let i = 0; i < 120 && !page.bubble().classList.contains('is-fading'); i += 1) {
        await page.clock.run(50);
        const rows = page.lines().flatMap((line) => line.split('\n'));
        assert.ok(rows.length <= page.w.NekoSpeechWords.MAX_ROWS, JSON.stringify(rows));
        said = page.said() || said;
    }
    assert.ok(said.endsWith(items.at(-1)), JSON.stringify(said));
});

test('switching the mood off in another window takes the face off at once and keeps the words', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
    page.speak('t1', 20);
    await page.clock.run(1000);
    assert.equal(page.bubble().dataset.face, 'on');
    page.w.avatarReactionBubbleEnabled = false;
    page.w.appState.avatarReactionBubbleEnabled = false;
    page.fire('neko:settings-changed', { key: 'avatarReactionBubbleEnabled', value: false, ok: true, external: true });
    assert.deepEqual([page.bubble().dataset.face, page.writing()], ['off', true]);
});

test('a voice that comes after the words have gone does not write them again', async (t) => {
    for (const face of [true, false]) {
        const page = await ready(t, { face });
        page.fire('neko-assistant-turn-start', { turnId: 't1' });
        page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢。' });
        page.fire('neko-assistant-turn-end', { turnId: 't1' });
        await page.clock.run(4500);
        assert.equal(page.visible(), false);
        assert.deepEqual(page.announced.map(([phase]) => phase).at(-1), 'end');
        const told = page.announced.length;
        page.speak('t1', 2);
        for (let i = 0; i < 30; i += 1) {
            await page.clock.run(100);
            assert.equal(page.writing(), false);
        }
        assert.equal(page.announced.length, told);
        await page.clock.run(3000);
        assert.equal(page.visible(), false);
        // The next turn is written as usual.
        page.fire('neko-assistant-turn-start', { turnId: 't2' });
        page.fire('neko-compact-caption-update', { turnId: 't2', segmentId: 's1', text: '下一句。' });
        assert.equal(page.writing(), true);
    }
});

test('with the chat open again, a late voice brings the mood bubble, and folding it does not write the words again', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢。' });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    await page.clock.run(4500);
    assert.equal(page.visible(), false);
    page.fold(false);
    await page.clock.run(100);
    page.speak('t1', 3);
    await page.clock.run(600);
    assert.deepEqual([page.visible(), page.writing()], [true, false]);
    const told = page.announced.length;
    page.fold(true);
    for (let i = 0; i < 10; i += 1) {
        await page.clock.run(100);
        assert.equal(page.writing(), false);
    }
    assert.equal(page.visible(), true);
    await page.clock.run(4000);
    assert.equal(page.visible(), false);
    assert.equal(page.announced.length, told);
});

test('a pause in the middle of a turn does not end it; what comes after is written too', async (t) => {
    for (const pause of [15000, 45000]) {
        const page = await ready(t);
        page.fire('neko-assistant-turn-start', { turnId: 't1' });
        page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
        page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '让我查一下。' });
        await page.clock.run(pause);
        page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's2', text: '查到了，明天会下雨。' });
        page.fire('neko-assistant-turn-end', { turnId: 't1' });
        await page.clock.run(2500);
        assert.equal(page.writing(), true, `after ${pause} ms`);
        assert.ok(page.said().includes('查到了') && !page.said().includes('让我查'), page.said());
        await page.clock.run(6000);
        assert.equal(page.visible(), false);
        assert.equal(page.announced.filter(([phase]) => phase === 'end').length, 1);
    }
});

test('an old reply put back by switching characters does not reappear beside her head', async (t) => {
    const page = await ready(t, { folded: false, face: false });
    page.fire('neko-compact-caption-update', { turnId: 'old', segmentId: 's1', text: TWO, __replay: true, isEnded: true, isTurnEnded: true });
    page.fold(true);
    await page.clock.run(500);
    assert.equal(page.writing(), false);
});

test('a short reply spoken slowly keeps telling the chat page she is still speaking', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: '在呢。' });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    page.speak('t1', 20);
    await page.clock.run(18000);
    const gaps = page.heartbeats.map((at, i, all) => (i ? at - all[i - 1] : 0)).concat(page.clock.now - page.heartbeats.at(-1));
    // The chat page gives up after 8 s of silence (minimized-message-preview.ts).
    assert.ok(Math.max(...gaps) <= 2000, gaps.join(' '));
    assert.equal(page.visible(), true);
});

test('on the desktop the chat page says whether it is folded; until it does, nothing is written', async (t) => {
    const page = await ready(t, { desktop: true });
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    assert.equal(page.writing(), false);
    page.fire('neko:idle-chat-minimized-state', { available: true, minimized: false, screenRect: null });
    page.fire('neko-assistant-turn-start', { turnId: 't2' });
    assert.equal(page.writing(), false);
    page.fire('neko:idle-chat-minimized-state', { available: true, minimized: true, screenRect: { left: 10, top: 10, width: 51, height: 51 } });
    page.fire('neko-assistant-turn-start', { turnId: 't3' });
    assert.equal(page.writing(), true);
});

/* ---------- 两个开关 ---------- */

test('the two switches combine: words only, mood only, neither', async (t) => {
    const wordsOnly = await ready(t, { face: false });
    wordsOnly.fire('neko-assistant-turn-start', { turnId: 't1' });
    assert.equal(wordsOnly.writing(), true);
    assert.equal(wordsOnly.bubble().dataset.face, 'off');

    const moodOnly = await ready(t, { text: false });
    moodOnly.fire('neko-assistant-turn-start', { turnId: 't1' });
    assert.equal(moodOnly.visible(), true);
    assert.equal(moodOnly.writing(), false);

    const neither = await ready(t, { face: false, text: false });
    neither.fire('neko-assistant-turn-start', { turnId: 't1' });
    neither.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: TWO });
    neither.speak('t1', 3);
    await neither.clock.run(1000);
    assert.equal(neither.visible(), false);

    const openAndNoMood = await ready(t, { face: false, folded: false });
    openAndNoMood.fire('neko-assistant-turn-start', { turnId: 't1' });
    assert.equal(openAndNoMood.visible(), false);
});

test('switching the words off while she talks leaves the mood bubble', async (t) => {
    const page = await ready(t);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: LONG });
    page.speak('t1', 20);
    await page.clock.run(1000);
    page.w.avatarBubbleTextEnabled = false;
    page.fire('neko-avatar-bubble-text-setting-changed', { enabled: false });
    assert.equal(page.writing(), false);
    assert.equal(page.visible(), true);
});

/* ---------- 摆在哪 ---------- */

test('the bubble steps aside for the buttons beside her, outwards first', async (t) => {
    const page = await ready(t);
    const buttons = page.w.document.createElement('div');
    buttons.id = 'live2d-floating-buttons';
    let box = { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 };
    buttons.getBoundingClientRect = () => box;
    page.w.document.body.append(buttons);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    page.fire('neko-compact-caption-update', { turnId: 't1', segmentId: 's1', text: TWO });
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    await page.clock.run(600);
    const words = page.w.document.querySelector('.avatar-speech-words');
    const shift = () => words.style.translate.split(' ').map(parseFloat);
    assert.deepEqual(shift().map((v) => v || 0), [0, 0]);
    const bubble = page.bubble();
    const side = bubble.dataset.side;
    const frame = { left: parseFloat(bubble.style.left), top: parseFloat(bubble.style.top), width: parseFloat(bubble.style.getPropertyValue('--bubble-width')), height: parseFloat(bubble.style.getPropertyValue('--bubble-height')) };
    const near = side === 'left' ? frame.left + frame.width - 70 : frame.left;
    box = { left: near, top: frame.top, right: near + 70, bottom: frame.top + frame.height, width: 70, height: frame.height };
    await page.clock.run(400);
    const [x] = shift();
    assert.ok(side === 'left' ? x <= -70 : x >= 70, `${side} ${words.style.translate}`);
    buttons.style.display = 'none';
    await page.clock.run(400);
    assert.deepEqual(shift().map((v) => v || 0), [0, 0]);
});

/* ---------- 代码块和表格：不写内容，只写一句「写在聊天里了」 ---------- */

const NOTE = '写在聊天里了';
const CODE = '```bash\nnpm install\nnpm run dev -- --port 4173 | tee log\n```';
const TABLE = '| 名字 | 价格 |\n|---|---|\n| 苹果 | 3 元 |\n| 香蕉 | 2 元 |';

// 一拍一拍看着走，直到收起来：露出来的字只许在原来那一行往后长，翻过去的页不许回头。返回每一页最后写成的样子
async function follow(page, { feed = () => {}, steps = 2000 } = {}) {
    const pages = [];
    const rows = new Map();
    let shown = '';
    for (let i = 0; i < steps; i += 1) {
        feed(i);
        await page.clock.run(50);
        if (i > 20 && !page.visible()) break;
        const at = page.current();
        if (!at) continue;
        if (pages.at(-1)?.at !== at) {
            assert.ok(!rows.has(at), 'a page that was turned does not come back');
            rows.set(at, []);
            pages.push({ at });
            shown = '';
        }
        const before = rows.get(at);
        const now = [...at.children].map((line) => line.children[0].textContent + line.children[1].textContent);
        before.forEach((text, row) => assert.ok((now[row] || '').startsWith(text), `row ${row}: ${text} -> ${now[row]}`));
        assert.ok(now.join('').startsWith(shown), `${shown} -> ${now.join('')}`);
        shown = now.join('');
        rows.set(at, now);
        pages.at(-1).text = now.map((text) => text.trim()).filter(Boolean);
    }
    return pages.map(({ text }) => text).filter((text) => text?.length);
}

// 一次来几个字，隔几拍来一次，来完这一轮就结束。隔四拍（一秒五个字）比露字慢，来一个露一个，抢先露出来的藏不住
const typed = (page, raw, perStep = 1, every = 1) => (i) => {
    if (i % every) return;
    const size = (i / every + 1) * perStep;
    if (size >= raw.length + perStep) return;
    page.write('t1', raw.slice(0, size));
    if (size < raw.length) return;
    page.write('t1', raw, { final: true });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
};

const start = async (t, options) => {
    const page = await ready(t, options);
    page.fire('neko-assistant-turn-start', { turnId: 't1' });
    return page;
};

test('a code block that arrives piece by piece is one short sentence; the words around it are written as usual', async (t) => {
    const plain = `先装一下依赖。\n\n${CODE}\n\n装好以后打开页面就行了。`;
    const inList = '先装一下依赖。\n1. ```bash\n   npm install\n   ```\n\n装好以后打开页面就行了。';
    for (const [raw, perStep, every] of [[plain, 1, 1], [plain, 3, 1], [plain, 200, 1], [plain, 1, 4], [inList, 1, 4]]) {
        const page = await start(t);
        page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
        assert.deepEqual(await follow(page, { feed: typed(page, raw, perStep, every) }), [['先装一下依赖。', NOTE], ['装好以后打开页面就行了。']], `${perStep} every ${every}`);
    }
});

test('a code block that opens at the end of a sentence counts as well; she does not read it either', async (t) => {
    for (const every of [1, 4]) {
        const page = await start(t);
        page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
        const raw = '代码如下：```js\nconst a = 1;\n```\n跑一下试试。';
        assert.deepEqual(await follow(page, { feed: typed(page, raw, 1, every) }), [['代码如下：', NOTE], ['跑一下试试。']]);
    }
});

test('a table that arrives piece by piece shows none of its cells, not even its first row', async (t) => {
    const raw = `三个价格我列出来了。\n\n${TABLE}\n你挑一个吧。`;
    for (const [perStep, every] of [[1, 1], [4, 1], [1, 4]]) {
        const page = await start(t);
        page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
        assert.deepEqual(await follow(page, { feed: typed(page, raw, perStep, every) }), [['三个价格我列出来了。', NOTE], ['你挑一个吧。']], `${perStep} every ${every}`);
    }
});

test('a reply that is nothing but code says where it is and then leaves', async (t) => {
    for (const perStep of [1, 500]) {
        const page = await start(t);
        assert.deepEqual(await follow(page, { feed: typed(page, CODE, perStep) }), [[NOTE]]);
        assert.equal(page.visible(), false);
        await page.clock.run(1000);
        assert.deepEqual(page.announced.at(-1), ['end', 't1']);
    }
});

test('the sentence stays with the words that lead up to it as long as the page has a row left', async (t) => {
    for (const every of [0, 4]) {
        const page = await start(t);
        page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
        const raw = `这一段我重新写了一遍，比原来短多了：\n${CODE}`;
        const pages = await follow(page, { feed: every ? typed(page, raw, 1, every) : typed(page, raw, 500) });
        assert.equal(pages.length, 1, JSON.stringify(pages));
        assert.equal(pages[0].length, 3);
        assert.equal(pages[0].at(-1), NOTE);
    }
});

test('several blocks in one reply: the sentence is written once, also when a later block comes in another part of the reply', async (t) => {
    const page = await start(t);
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.write('t1', `先装依赖：\n${CODE}\n再看看价格。\n\n${TABLE}\n\n最后重启。`);
    page.write('t1', `还有一段：\n${CODE}\n没别的了。`, { segmentId: 's2' });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    const pages = await follow(page);
    assert.deepEqual(pages.flat().filter((row) => row === NOTE), [NOTE]);
    assert.equal(pages.flat().join('').replace(NOTE, ''), '先装依赖：再看看价格。最后重启。还有一段：没别的了。');
});

test('a later part of the reply that is only code is mentioned beside her head, though the chat bar has nothing new', async (t) => {
    for (const folded of [true, false]) {
        const page = await start(t, { folded, face: folded });
        page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
        page.write('t1', '我查一下。');
        page.write('t1', CODE, { segmentId: 's2' });
        page.fire('neko-assistant-turn-end', { turnId: 't1' });
        if (!folded) {
            await page.clock.run(300);
            page.fold(true);
        }
        assert.deepEqual(await follow(page), [['我查一下。', NOTE]]);
    }
});

test('short code inside a sentence is part of the sentence, without its back quotes', async (t) => {
    const page = await start(t);
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    assert.deepEqual(await follow(page, { feed: typed(page, '改 `app.ts` 就行，\n```npm i``` 不用跑。') }), [['改 app.ts 就行，', 'npm i 不用跑。']]);
});

test('a file name is not broken in two at its dot, whatever the browser takes for a word', async (t) => {
    // Chrome 159 takes config.ts for three words, older ones and Node for one.
    const splitsAtDots = `{ const Real = Intl.Segmenter; Intl.Segmenter = class {
        constructor(locale, options) { this.real = new Real(locale, options); }
        segment(text) {
            return [...this.real.segment(text)].flatMap((part) => part.segment.split(/(\\.)/).filter(Boolean)
                .map((segment) => ({ segment, isWordLike: part.isWordLike && segment !== '.' })));
        }
    }; }`;
    for (const browser of ['', splitsAtDots, 'Intl.Segmenter = undefined']) {
        const { w } = await ready(t);
        w.eval(browser);
        const rows = Array.from(w.NekoSpeechWords.wrapLines('再改一行 config.ts 里的端口：', (text) => text.trimEnd().length <= 14));
        assert.equal(rows.length, 2);
        assert.ok(rows.some((row) => row.includes('config.ts')), rows.join('/'));
    }
});

test('a row of bars that never becomes a table is written once she is through', async (t) => {
    const page = await start(t);
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    const raw = '两个都行。\n| 甲 | 乙 |';
    page.write('t1', raw);
    await page.clock.run(6000);
    assert.equal(page.said(), '两个都行。');
    page.write('t1', raw, { final: true });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    assert.deepEqual(await follow(page), [['| 甲 | 乙 |']]);
});

test('a code block takes none of her voice: the words after it come up when she says them', async (t) => {
    const before = '我写好了，你拿去跑跑看。';
    const after = '不对的地方再叫我改，我一直都在这里。';
    const page = await start(t);
    page.write('t1', `${before}\n\`\`\`js\n${'const value = compute(1);\n'.repeat(40)}\`\`\`\n${after}`);
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    // 一秒念五个字，代码不念
    page.speak('t1', (before.length + after.length) / 5);
    await page.clock.run(before.length * 200 - 400);
    assert.ok(before.startsWith(page.said()) && page.said().length >= 8, page.said());
    await page.clock.run(400 + after.length * 100);
    const half = page.lines().join('') === after && page.said().length;
    assert.ok(half >= 2 && half <= 12, `${page.said()} / ${page.lines()}`);
    await page.clock.run(after.length * 100 + 1200);
    assert.equal(page.said(), after);
});

test('while she reads a table out the words after it wait for her', async (t) => {
    const before = '三个价格我列出来了。';
    const after = '你挑一个吧，我都可以的。';
    const page = await start(t);
    const rows = Array.from({ length: 10 }, (_, i) => `| 第${i}种水果 | ${i} 元一斤 |`).join('\n');
    const raw = `${before}\n\n| 名字 | 价格 |\n|---|---|\n${rows}\n\n${after}`;
    page.write('t1', raw);
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    const table = page.w.appChatTextUtils.splitCaptionParts(raw).find((part) => part.block).spoken;
    page.speak('t1', (before.length + table + after.length) / 5);
    const tableStarts = before.length * 200;
    await page.clock.run(tableStarts + 3000);
    assert.deepEqual(page.lines(), [before, NOTE]);
    assert.equal(page.said(), before + NOTE);
    await page.clock.run(table * 200 - 3000 - 400);
    assert.equal(page.said(), before + NOTE, 'still reading the table');
    await page.clock.run(400 + 1500);
    assert.ok(page.lines().join('').startsWith('你挑一个吧') && page.said().length >= 3, page.said());
});

test('a late tick does not run past the table she is reading into the words on the same page', async (t) => {
    const page = await start(t);
    const raw = `${TABLE}\n\n你挑。`;
    page.write('t1', raw);
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    const table = page.w.appChatTextUtils.splitCaptionParts(raw).find((part) => part.block).spoken;
    const total = table + 3;
    // 这几拍之间隔得久（页面卡住），一拍能走好几个字
    const at = page.clock.now;
    const beat = (seconds) => page.fire('neko-speech-playback-state', { active: true, turnId: 't1', playbackTurnId: 't1', audioContextTime: seconds, playbackStartAudioTime: 0, playbackEndAudioTime: total / 5, updatedAt: page.clock.now });
    const words = () => [...page.w.document.querySelectorAll('.avatar-speech-words-line')].map((line) => line.children[0].textContent + line.children[1].textContent).join('');
    const seen = [];
    for (let seconds = 0; seconds + 0.5 < table / 5; seconds = (page.clock.now - at) / 1000) {
        beat(seconds);
        await page.clock.stall(500);
        seen.push(words());
    }
    assert.ok(seen.at(-1).includes(NOTE), seen.at(-1));
    assert.deepEqual(seen.filter((text) => text.includes('你')), [], 'she has not finished the table');
    assert.deepEqual(page.lines(), [NOTE, '你挑。']);
});

test('folding the chat right where the bar has left the code out: beside her head the sentence comes first', async (t) => {
    const page = await start(t, { folded: false, face: false });
    page.write('t1', `先装一下依赖。\n${CODE}\n装好以后打开页面就行了。`);
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    await page.clock.run(1000);      // 七个字：「先装一下依赖。」刚露完
    page.fold(true);
    await page.clock.run(100);
    assert.deepEqual(page.lines(), ['先装一下依赖。', NOTE]);
    assert.ok(page.said().length >= 7 && page.said().length <= 9, page.said());
    assert.deepEqual((await follow(page)).at(-1), ['装好以后打开页面就行了。']);
});

test('folding the chat among many short pieces of code goes on at the same word, not further on', async (t) => {
    const page = await start(t, { folded: false, face: false });
    const pieces = ['一', '二', '三', '四', '五', '六', '七', '八'];
    const after = '后面还有一段长一点的话，慢慢说给你听，不着急。';
    page.write('t1', pieces.map((word) => `${word}\n${CODE}\n`).join('') + after);
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    await page.clock.run(2000);      // 聊天条走了 16 个字：八个字和八个空格，后面的话一个字都还没露
    page.fold(true);
    await page.clock.run(10);
    // 往回退的那六个字之内接上，不会跑到后面的话里
    assert.ok(page.lines().some((line) => pieces.includes(line)), page.lines().join('/'));
});

test('early in a long reply, with only the first seconds of audio there, the words after a table still wait', async (t) => {
    for (const folded of [true, false]) {
        const page = await start(t, { folded, face: folded });
        const rows = Array.from({ length: 6 }, (_, i) => `| 第${i}种水果 | ${i} 元 |`).join('\n');
        const raw = `| 名字 | 价格 |\n|---|---|\n${rows}\n\n${LONG}`;
        page.write('t1', raw);
        page.fire('neko-assistant-turn-end', { turnId: 't1' });
        const table = page.w.appChatTextUtils.splitCaptionParts(raw).find((part) => part.block).spoken;
        assert.ok(table > 40);
        const begun = page.clock.now;
        // 播放器只往前排五秒的音频：说到第 3 秒时，排好的只到第 8 秒
        const until = async (ms) => {
            while (page.clock.now - begun < ms) {
                const at = (page.clock.now - begun) / 1000;
                page.fire('neko-speech-playback-state', { active: true, turnId: 't1', playbackTurnId: 't1', audioContextTime: at, playbackStartAudioTime: 0, playbackEndAudioTime: at + 5, updatedAt: page.clock.now });
                await page.clock.run(200);
            }
        };
        await until(table / 8 * 1000 - 800);      // 再快也念不完这张表格
        if (!folded) page.fold(true);
        await until(table / 8 * 1000 - 200);
        assert.equal(page.writing(), true);
        assert.ok(NOTE.startsWith(page.said()), page.said());
    }
});

test('the audio running dry in the middle of a table does not let the words after it out, nor hold them for good', async (t) => {
    for (const folded of [true, false]) {
        const page = await start(t, { folded, face: folded });
        const rows = Array.from({ length: 6 }, (_, i) => `| 第${i}种水果 | ${i} 元 |`).join('\n');
        const raw = `| 名字 | 价格 |\n|---|---|\n${rows}\n\n你挑一个吧，我都可以的。`;
        page.write('t1', raw);
        page.fire('neko-assistant-turn-end', { turnId: 't1' });
        const table = page.w.appChatTextUtils.splitCaptionParts(raw).find((part) => part.block).spoken;
        const beat = (active, at) => {
            const state = { active, ended: false, turnId: 't1', playbackTurnId: 't1', audioContextTime: at, playbackStartAudioTime: 0, playbackEndAudioTime: 1, updatedAt: page.clock.now };
            page.w.NekoSpeechPlaybackState = state;
            page.fire('neko-speech-playback-state', state);
        };
        for (let at = 0; at < 1; at += 0.2) { beat(true, at); await page.clock.run(200); }
        beat(false, 1);      // 头一秒的音频放完了，后面的还没到
        await page.clock.run(3000);
        if (!folded) {
            page.fold(true);
            beat(true, 1);      // 又来了一小段，马上又断了
            await page.clock.run(100);
            beat(false, 1.1);
        }
        await page.clock.run(800);
        assert.equal(page.said(), NOTE, String(folded));
        let waited = 0;
        while (!page.said().includes('你挑') && waited < table / 8 * 1000 + 2000) {
            await page.clock.run(100);
            waited += 100;
        }
        assert.ok(page.said().includes('你挑'), `${folded}: ${page.said()}`);
    }
});

test('folding the chat after a reply that opens with a run of code blocks does not go back further than usual', async (t) => {
    const page = await start(t, { folded: false, face: false });
    const after = '后面还有一段长一点的话，慢慢说给你听，不着急。';
    page.write('t1', `${CODE}\n`.repeat(8) + after);
    page.fire('neko-assistant-speech-unavailable', { turnId: 't1' });
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    await page.clock.run(2000);      // 聊天条走了 16 个字
    page.fold(true);
    await page.clock.run(10);
    const shown = after.indexOf(page.lines().join('').replace(NOTE, '')) + page.said().replace(NOTE, '').length;
    assert.ok(shown >= 9 && shown <= 11, `${shown}: ${page.said()}`);
});

test('folding the chat while she reads a table out: the words after it have not been said yet', async (t) => {
    const before = '三个价格我列出来了。';
    const page = await start(t, { folded: false, face: false });
    const rows = Array.from({ length: 10 }, (_, i) => `| 第${i}种水果 | ${i} 元一斤 |`).join('\n');
    const raw = `${before}\n\n| 名字 | 价格 |\n|---|---|\n${rows}\n\n你挑一个吧，我都可以的。`;
    page.write('t1', raw);
    page.fire('neko-assistant-turn-end', { turnId: 't1' });
    const table = page.w.appChatTextUtils.splitCaptionParts(raw).find((part) => part.block).spoken;
    page.speak('t1', (before.length + table + 12) / 5);
    await page.clock.run((before.length + table) * 200 - 2500);
    page.fold(true);
    await page.clock.run(1500);
    assert.deepEqual(page.lines(), [before, NOTE]);
    await page.clock.run(3500);
    assert.ok(page.lines().join('').startsWith('你挑一个吧'), page.lines().join('/'));
});
