'use strict';

// Run after building react-neko-chat and app-shell:
// node tests/frontend/icebreaker_reply_hint.browser.cjs
// Use both actual chat bundles. Network responses and the desktop window are simulated.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const root = path.resolve(__dirname, '../..');
const file = name => path.join(root, name);
const read = name => fs.readFileSync(file(name), 'utf8');
const hint = '.icebreaker-reply-hint';
const cases = [
    ['/', 'compact', 1280, 760, 'zh-CN'],
    ['/', 'full', 1280, 760, 'zh-TW'],
    ['/chat', 'compact', 340, 580, 'en'],
    ['/chat', 'compact', 360, 510, 'ja'],
    ['/chat', 'compact', 340, 570, 'ko'],
    ['/chat_full', 'full', 480, 640, 'ru'],
    ['/chat_full', 'full', 420, 590, 'es'],
    ['/chat', 'compact', 340, 520, 'pt'],
];

function markup(independent, mode) {
    const template = read(independent ? 'templates/chat.html' : 'templates/index.html');
    const styles = [...template.matchAll(/<link rel="stylesheet" href="(\/static\/[^"?]+\.css)/g)]
        .map(m => '<link rel="stylesheet" href="' + m[1] + '">').join('');
    const extra = independent ? [...template.matchAll(/<style>([\s\S]*?)<\/style>/g)].map(m => m[0]).join('') : '';
    const attrs = independent ? 'class="electron-chat-window subtitle-web-host nk-dialogs neko-electron-runtime" '
        + 'data-chat-host-kind="' + mode + '" data-initial-chat-surface-mode="' + mode + '"' : '';
    return '<!doctype html><html><head>' + styles + extra + '</head><body ' + attrs + '>'
        + '<div id="react-chat-window-overlay" hidden><div id="react-chat-window-shell" role="dialog">'
        + '<div id="react-chat-window-root"></div></div></div></body></html>';
}

async function check(browser, [route, mode, width, height, locale]) {
    const independent = route !== '/';
    const ending = mode === 'full' ? 1605 : 1606;
    const hide = ending === 1605 ? 'A' : 'B';
    const page = await browser.newPage({ locale, viewport: { width, height } });
    page.setDefaultTimeout(4000);
    const errors = [], traffic = [];
    page.on('pageerror', error => errors.push(error.message));
    const html = markup(independent, mode);
    await page.route('**/*', async request => {
        const url = new URL(request.request().url());
        if (url.origin !== 'http://neko.test') return request.abort();
        if (url.pathname === route) return request.fulfill({ contentType: 'text/html', body: html });
        if (url.pathname.startsWith('/static/')) {
            // A cold question can start well after its chat bubble. The
            // player must not expose the choices at the nominal duration.
            if (/\/0-160[14]\.mp3$/.test(url.pathname)) await new Promise(resolve => setTimeout(resolve, 650));
            const asset = file(url.pathname.slice(1));
            if (fs.existsSync(asset) && fs.statSync(asset).isFile()) return request.fulfill({ path: asset });
        }
        if (url.pathname.startsWith('/api/icebreaker/')) {
            const body = request.request().postDataJSON();
            traffic.push({ path: url.pathname, body });
            if (url.pathname.endsWith('/free-text/interpret')) {
                return request.fulfill({json: {ok: true, action: 'choose',
                    choice: body.node_id === 'seat-1604' ? hide : 'A', reply: ''}});
            }
            return request.fulfill({ json: { ok: true, state: { icebreaker_active: false } } });
        }
        return request.fulfill({ status: 404, json: {} });
    });
    await page.goto('http://neko.test' + route);
    const data = JSON.parse(read('static/locales/' + locale + '.json'));
    await page.evaluate(({ data, locale, independent }) => {
        document.documentElement.lang = locale;
        window.t = key => key.split('.').reduce((o, k) => o?.[k], data) || key;
        window.lanlan_config = { lanlan_name: 'Example' };
        window.__NEKO_MULTI_WINDOW__ = independent;
        window.actions = [];
        window.addEventListener('neko:icebreaker-free-text-submitted', e => actions.push(e.detail.text));
        window.addEventListener('neko:icebreaker-choice-selected', e => actions.push(e.detail.choice));
    }, { data, locale, independent });
    const script = name => page.addScriptTag({ path: file('static/' + name) });
    await script('dist/app-shell/neko-' + (independent ? 'chat' : 'pet') + '-shell.iife.js');
    await page.evaluate(() => window.__NEKO_APP_SHELL__.initDomain('chat-host-core'));
    await script('react/neko-chat/neko-chat-window.iife.js');
    await page.evaluate(async mode => {
        for (const name of ['chat-host-surface', 'chat-host-features', 'chat-host-api']) {
            window.__NEKO_APP_SHELL__.initDomain(name);
        }
        await reactChatWindowHost.openWindow({ chatSurfaceMode: mode, mode });
        reactChatWindowHost.setChatSurfaceMode(mode);
    }, mode);
    const lines = JSON.parse(read('static/tutorial/icebreaker/locales/' + locale + '.json'));
    const options = ['A', 'B'].map((choice, i) => ({ choice, label: lines[i ? 'seat.no' : 'seat.yes'] }));
    if (!independent) {
        page.setDefaultTimeout(14000);
        await page.evaluate(() => {
            window.NekoFaceBridge = { presenceReady: true };
            window.i18next = {language: document.documentElement.lang};
            window.played = [];
            window.finished = [];
            window.early = [];
            window.synced = [];
            window.addEventListener('neko:yui15-seat-cue', ({detail}) => {
                if (detail.index < 0 || detail.waiting) return;
                const started = performance.now();
                function painted() {
                    if (document.querySelector('.compact-chat-capsule-text')?.textContent === detail.text) {
                        synced.push([detail.clip, detail.index]);
                    } else if (performance.now() - started < 500) requestAnimationFrame(painted);
                }
                requestAnimationFrame(painted);
            });
            const play = HTMLMediaElement.prototype.play;
            HTMLMediaElement.prototype.play = function () {
                if (this.src.includes('/0-160')) {
                    const key = new URL(this.src).pathname.split('/').at(-1);
                    window.played.push(key);
                    // Capture before the player's onended resolves the prompt.
                    this.addEventListener('ended', () => finished.push(key), {capture: true, once: true});
                }
                return play.call(this);
            };
            new MutationObserver(() => {
                const key = played.at(-1);
                if (/0-160[14]\.mp3/.test(key) && !finished.includes(key) &&
                    document.querySelector('.composer-choice-option')) early.push(key);
            }).observe(document.body, {subtree: true, childList: true});
            window.nekoLocalMutationSecurity = { getMutationHeaders: async () => ({}) };
        });
        await script('tutorial/yui15/runtime.js');
        await script('tutorial/icebreaker/free-text-runtime.js');
        await script('tutorial/icebreaker/new-user-icebreaker.js');
        assert.ok(await page.evaluate(() => newUserIcebreaker.startFromEndState({
            ended: true, day: 1, outcome: 'complete', endedAt: Date.now(),
        })));
    } else {
        await page.evaluate(options => {
            reactChatWindowHost.setIcebreakerChoicePrompt({
                options, sessionId: 'first', day1SeatHint: 'seat', revealDelayMs: 350,
            });
        }, options);
    }
    assert.equal(await page.locator(hint).count(), 0, 'hint must wait for the choices');
    const write = page.locator(hint + ' button');
    const input = page.locator('textarea.composer-input:visible');
    const questionVisible = async (id, typing = false) => {
        if (independent || mode !== 'compact') return;
        const text = JSON.parse(read('static/tutorial/yui15/dialogue/' + locale + '.json'))['0-' + id].cues.at(-1)[1];
        await page.waitForFunction(({ text, typing }) => {
            const el = document.querySelector('.compact-chat-capsule-text');
            return el?.textContent === text && el.getClientRects().length &&
                (!typing || !!el.closest('[data-speech-position="ticker"]'));
        }, { text, typing });
    };
    if (!independent) {
        // Start a real draft while only the input route is bound.
        if (!await input.isVisible()) await page.locator('[data-compact-hit-region-id="capsule:text"]').click();
        await input.fill('draft');
        await input.press('Shift+ArrowLeft');
        assert.equal(await page.locator(hint).count(), 0);
    }
    await write.waitFor({ state: 'visible' });
    await questionVisible(1601);
    if (!independent) {
        assert.equal(await input.inputValue(), 'draft');
        assert.deepEqual(await input.evaluate(el => [el.selectionStart, el.selectionEnd]), [4, 5]);
    }
    await page.evaluate(() => document.fonts.ready);
    assert.equal(await write.textContent(), data.chat.icebreakerWrite);
    assert.equal(await page.locator(hint + ' span').textContent(), data.chat.icebreakerSeatHint);
    const choices = page.locator('.composer-choice-option');
    assert.deepEqual(await choices.allTextContents(), options.map(o => o.label));
    const box = await page.locator(hint).boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= width + 1 && box.y >= 0 && box.y + box.height <= height + 1,
        locale + ' ' + JSON.stringify(box));
    assert.ok(await page.locator(hint).evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    if (mode === 'full') {
        await write.focus();
        await page.keyboard.press('Enter');
    } else {
        await write.click();
    }
    await page.waitForFunction(() => document.activeElement?.matches('textarea.composer-input'));
    assert.equal(await input.getAttribute('placeholder'), data.chat.icebreakerSeatPlaceholder);
    assert.deepEqual(await page.evaluate(() => actions), []);
    const draft = lines['seat.yes'];
    await input.fill(draft);
    await input.press('Enter');
    await page.locator(hint).waitFor({ state: 'detached' });
    assert.deepEqual(await page.evaluate(() => actions), [draft]);
    const hiding = ['A', 'B'].map((choice, i) => ({ choice, label: lines[i ? 'seat.ear' : 'seat.cushion'] }));
    if (independent) {
        await page.evaluate(options => reactChatWindowHost.setIcebreakerChoicePrompt({
            gameType: 'new_user_icebreaker', options, sessionId: 'first',
            day1SeatHint: 'hide', seatStage: 'question',
        }), hiding);
    }
    await write.waitFor({ state: 'visible' });
    await questionVisible(1604);
    assert.equal(await page.locator(hint + ' span').textContent(), data.chat.icebreakerHideHint);
    assert.deepEqual(await choices.allTextContents(), hiding.map(o => o.label));
    const second = await page.locator(hint).boundingBox();
    assert.ok(second.x >= 0 && second.x + second.width <= width + 1 &&
        second.y >= 0 && second.y + second.height <= height + 1, locale + ' ' + JSON.stringify(second));
    assert.ok(await page.locator(hint).evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    await write.click();
    await page.waitForFunction(() => document.activeElement?.matches('textarea.composer-input'));
    assert.equal(await input.getAttribute('placeholder'), data.chat.icebreakerHidePlaceholder);
    assert.equal(await input.inputValue(), '');
    assert.deepEqual(await page.evaluate(() => actions), [draft]);
    const action = hiding.find(o => o.choice === hide).label + '!';
    await input.fill(action);
    await questionVisible(1604, true);
    await input.press('Enter');
    await page.locator(hint).waitFor({ state: 'detached' });
    assert.deepEqual(await page.evaluate(() => actions), [draft, action]);
    if (!independent) {
        await page.waitForFunction(() => !window.newUserIcebreaker.getActiveSession());
        assert.equal(await page.locator('.y15-nameplate').count(), 0);
        const clips = [1601, 1602, 1604, ending].map(n => '0-' + n + '.mp3');
        assert.deepEqual(await page.evaluate(() => played), clips);
        assert.deepEqual(await page.evaluate(() => finished), clips);
        assert.deepEqual(await page.evaluate(() => early), [], 'choices preceded actual audio end');
        if (mode === 'compact') {
            const bank = JSON.parse(read('static/tutorial/yui15/dialogue/' + locale + '.json'));
            const cues = [1601, 1602, 1604, ending].flatMap(id => bank['0-' + id].cues.map((_, i) => [id, i]));
            assert.deepEqual(await page.evaluate(() => synced), cues, 'caption must follow each recorded cue');
            await page.locator('[data-reply-tail-caption-turn-id^="icebreaker-assistant-"]').waitFor({state: 'detached'});
        }
        assert.deepEqual(traffic.filter(req => req.path.endsWith('/free-text/interpret'))
            .map(req => req.body.user_text), [draft, action]);
        assert.equal(traffic.filter(req => req.path.endsWith('/speak')).length, 0);
        assert.equal(traffic.filter(req => req.path.endsWith('/route/end')).length, 1);
        assert.ok(!JSON.stringify(traffic.filter(req => !req.path.endsWith('/free-text/interpret'))).includes(action));
    }
    assert.deepEqual(errors, []);
    console.log(route, mode, locale, width + 'px', Math.round(box.width) + 'x' + Math.round(box.height));
    await page.close();
}

(async () => {
    const browser = await chromium.launch({ headless: true });
    try {
        for (const scenario of cases) await check(browser, scenario);
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
