'use strict';
// Run with node tests/frontend/yui15_relay.browser.cjs. Playwright fulfills every
// request in memory. No app server, real identities, profile store or model is used.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../..');
const origin = 'http://127.0.0.1:48271';
const files = new Set(['tutorial/yui15/relay.js', 'tutorial/click-guide/highlight.js',
    'js/model_manager/dropdown-manager.js', 'libs/driver.min.js', 'libs/driver.min.css', 'tutorial/core/page-tutorial-manager.js',
    'tutorial/click-guide/click-guide.css', 'css/yui-guide.css', 'css/neko-ui.css',
    'css/neko-avatar-menu.css', 'tutorial/yui15/guide.css', 'tutorial/yui15/view.js', 'tutorial/yui15/steps.js',
    'avatar/avatar-ui-icons.js', 'avatar/avatar-ui-menu.js', 'neko-ui.js']);
const ring = '[data-yui15-relay] .click-guide-highlight.is-visible';
const skip = '[data-yui15-relay] .click-guide-skip';
const lesson = '<img src=x onerror="window.injected=true">';

async function exercise(browser) {
    const errors = [];
    const context = await browser.newContext({ serviceWorkers: 'block' });
    context.on('weberror', err => errors.push(err.error().message));
    await context.route('**/*', route => {
        const url = new URL(route.request().url());
        const file = url.pathname.slice('/static/'.length);
        if (url.origin !== origin) return route.abort();
        if (url.pathname.startsWith('/static/') && files.has(file)) {
            return route.fulfill({ path: path.join(root, 'static', file) });
        }
        if (route.request().isNavigationRequest()) return route.fulfill({
            contentType: 'text/html',
            body: '<!doctype html><meta charset=utf-8><link rel="stylesheet" href="/static/css/neko-ui.css">' +
                '<body><main></main><script src="/static/tutorial/yui15/relay.js?v=qa"></script></body>'
        });
        return route.abort();
    });
    async function open(route, markup = '') {
        const page = await context.newPage();
        page.setDefaultTimeout(4500);
        await page.goto(origin + route);
        await page.locator('main').evaluate((node, html) => { node.innerHTML = html; }, markup);
        return page;
    }
    const home = await open('/');
    const start = (page, target, extra = {}) => home.evaluate(input => {
        window.controller = new AbortController();
        if (!window.runAbort || runAbort.signal.aborted) window.runAbort = new AbortController();
        window.reply = undefined;
        window.childCard = false;
        window.step = NekoYui15Relay.wait({ ...input, signal: controller.signal, runSignal: runAbort.signal,
            onCard: visible => { window.childCard = visible; } })
            .then(ok => (window.reply = ok));
    }, { page, target, title: 'QA', body: lesson, skipLabel: 'Skip', timeout: 2500, ...extra });
    async function result(expected) {
        await home.waitForFunction(() => window.reply !== undefined, null, {timeout: 6500});
        assert.equal(await home.evaluate(() => window.reply), expected);
    }
    async function cue(page) {
        await page.waitForSelector(ring);
        if (page === home) return;
        await home.waitForFunction(() => window.childCard, null, {timeout: 2500});
        assert.equal(await page.locator('[data-yui15-relay] p').textContent(), lesson);
        assert.equal(await page.evaluate(() => window.injected), undefined);
    }
    async function cleared(page) {
        await page.waitForSelector('[data-yui15-relay]', {state: 'detached'});
    }
    async function settings(page) {
        await page.addStyleTag({url: origin + '/static/css/neko-avatar-menu.css'});
        for (const script of ['avatar/avatar-ui-icons.js', 'neko-ui.js', 'avatar/avatar-ui-menu.js']) {
            await page.addScriptTag({url: origin + '/static/' + script});
        }
        await page.evaluate(() => {
            const state = { proactiveChatEnabled: true, edgePeekEnabled: false, edgePeekLockEnabled: true };
            window.changes = [];
            const listeners = new Set();
            window.NekoSettingsStore = {
                bindManager() {}, subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); }, get: key => state[key],
                isAvailable: key => Object.hasOwn(state, key), canRun: () => false,
                settlesLater: () => true, isPending: key => window.pending === key,
                set(key, value) {
                    changes.push(key);
                    window.pending = key;
                    return new Promise(resolve => {
                        window.commit = () => { state[key] = value; window.pending = null; listeners.forEach(fn => fn({key})); resolve({ok:true}); };
                    });
                }
            };
            NekoAvatarMenu.openSettings(null, 'live2d', 'chat');
        });
    }

    // Exercise the real embedded settings UI, including controls mounted lazily by a section.
    await settings(home);
    await start('settings', 'chat');
    await result(true);
    await start('settings', 'frequencyLow');
    await cue(home);
    await result(true);
    assert.deepEqual(await home.evaluate(() => changes), []);
    // The real home card and the spotlight must share the same target, so the card
    // cannot cover the next control. A watched setting uses a ring without a click cursor.
    for (const name of ['css/yui-guide.css','tutorial/click-guide/click-guide.css','tutorial/yui15/guide.css']) {
        await home.addStyleTag({url: origin + '/static/' + name});
    }
    for (const name of ['tutorial/yui15/view.js','tutorial/yui15/steps.js']) {
        await home.addScriptTag({url: origin + '/static/' + name});
    }
    await home.evaluate(() => {
        window.lessonAbort = new AbortController();
        const run = {day:3, tr:s=>s, runId:'test', signal:lessonAbort.signal,
            copy:{steps:{go:['QA','View the topics'], nav:['QA','Go to the character section']}}};
        run.view = Yui15View.create(run);
        window.lesson = Yui15Steps.create(run).api;
        window.go = (key, target) => {
            window.reply = undefined;
            lesson.relay(key, 'settings', {target}).then(ok => { window.reply = ok; });
        };
        go('go', 'topics');
    });
    await home.waitForSelector('#yui15-guide .click-guide-highlight.is-visible');
    assert.equal(await home.locator('#yui15-guide .is-click-step').count(), 0);
    await result(true);
    await home.evaluate(() => go('nav', 'character'));
    await home.waitForSelector('#yui15-guide .click-guide-highlight.is-click-step.is-visible');
    await home.click('[data-nk-nav="character"]');
    await result(true);
    await home.evaluate(() => lessonAbort.abort());

    await start('settings', 'close');
    await cue(home);
    await home.click('#neko-settings-window .nk-winbtn--close');
    await result(true);
    await cleared(home);

    const desk = await open('/settings_window');
    await settings(desk);
    await start('settings', 'avatar');
    await cue(desk);
    await desk.click('[data-nk-nav="avatar"]');
    await result(true);
    for (const [name, key] of [['edgePeek', 'edgePeekEnabled'], ['edgeUnlock', 'edgePeekLockEnabled']]) {
        assert.deepEqual(errors, []);
        assert.equal(await desk.locator('[data-neko-setting="' + key + '"]').count(), 1, key);
        await start('settings', name);
        await cue(desk);
        const row = ':is(.nk-check,.nk-setrow):has([data-neko-setting="' + key + '"])';
        await desk.locator(row).click();
        await desk.waitForFunction(key => window.pending === key, key);
        assert.equal(await home.evaluate(() => window.reply), undefined);
        await desk.evaluate(() => commit());
        await result(true);
    }
    assert.deepEqual(await desk.evaluate(() => changes), ['edgePeekEnabled', 'edgePeekLockEnabled']);
    await desk.close();

    // Isolate a reused window without an opener. A simulated click or edit cannot count.
    const mem = await open('/memory_browser', '<div id="memory-panel-profile">' +
        '<button class="profile-row" role="button" aria-expanded="false">A</button>' +
        '<button class="profile-row" role="button" aria-expanded="false">B</button></div>' +
        '<input value="private-fixture"><button id="edit">Edit</button>');
    await mem.evaluate(() => {
        window.traffic = [];
        window.tap = new BroadcastChannel('neko:yui15:relay');
        tap.onmessage = e => traffic.push(JSON.stringify(e.data));
        document.addEventListener('click', event => {
            if (event.isTrusted && event.target.matches('.profile-row')) event.target.setAttribute('aria-expanded','true');
        });
    });
    await start('memory', 'impression');
    await cue(mem);
    await mem.evaluate(() => document.querySelector('.profile-row').click());
    await mem.click('#edit');
    assert.equal(await home.evaluate(() => window.reply), undefined);
    await mem.locator('.profile-row').last().click();
    await result(true);
    await cleared(mem);
    assert.ok(await mem.evaluate(() => traffic.length && !traffic.join('').includes('private-fixture')));
    for (const target of ['#edit', 'constructor', '__proto__', 'why']) {
        await start('memory', target, {timeout: 350});
        await result(false);
    }
    await start('memory', 'profile', {timeout: 350});
    await result(false);
    await mem.close();

    // Reused windows have no opener on desktop. A second lesson must not
    // take ownership between two prompts or release the first one's tour.
    const peer = await open('/');
    const cardMarkup = '<button id="master-profile-header" aria-expanded="false">Profile</button>';
    const retained = await open('/character_card_manager?ui_lang=zh-CN', cardMarkup);
    await start('character', 'profile');
    await cue(retained);
    await retained.click(skip);
    await result(false);
    const owner = () => retained.getAttribute('html', 'data-neko-click-guide-inspection');
    const firstVisit = await owner();
    assert.ok(firstVisit);
    const secondVisit = () => peer.evaluate(() => {
        window.foreign = new AbortController();
        window.foreignResult = undefined;
        NekoYui15Relay.wait({page:'character', target:'profile', timeout:400, runSignal:foreign.signal})
            .then(ok => { window.foreignResult = ok; });
    });
    await secondVisit();
    await peer.waitForTimeout(750);
    assert.equal(await owner(), firstVisit);
    assert.equal(await retained.locator('[data-yui15-relay]').count(), 0);
    assert.equal(await peer.evaluate(() => window.foreignResult), false);
    const alsoOpen = await open('/chara_manager', cardMarkup);
    await alsoOpen.bringToFront();
    await start('character', 'profile');
    await cue(retained);
    assert.equal(await alsoOpen.locator('[data-yui15-relay]').count(), 0);
    await retained.click(skip);
    await result(false);
    await alsoOpen.close();
    await home.evaluate(() => runAbort.abort());
    await retained.waitForFunction(() => !document.documentElement.hasAttribute('data-neko-click-guide-inspection'));
    await secondVisit();
    await retained.waitForSelector(ring);
    assert.notEqual(await owner(), firstVisit);
    await peer.evaluate(() => foreign.abort());
    await cleared(retained);
    await peer.close();
    await retained.close();

    // Match the desktop shell's normalized manager paths. A management
    // control can be present and still hidden, clipped or covered by a modal.
    const alias = await open('/l2d/?ui_lang=en#model', '<button id="expression-select-btn">Select</button>');
    await start('model', 'expression');
    await cue(alias);
    await alias.click('#expression-select-btn');
    await result(true);
    await alias.close();
    const obscured = await open('/chara_manager/', '<form id="master-form"><textarea name="Nickname">Fixture</textarea></form>' +
        '<div style="position:fixed;inset:0;z-index:20;background:white"></div>');
    await start('character', 'nickname', {timeout:450});
    await result(false);
    await cleared(obscured);
    await obscured.close();
    const stuck = await open('/memory_browser?ui_lang=en', '<div id="memory-panel-profile" hidden>' +
        '<button class="profile-row" role="button" aria-expanded="true">Hidden</button></div>' +
        '<button class="close-page-btn">Close</button>');
    await start('memory', 'impression', {timeout:350});
    await result(false);
    await start('memory', 'close', {timeout:350});
    await cue(stuck);
    await stuck.click('.close-page-btn');
    await result(false);
    await cleared(stuck);
    await stuck.close();

    // The current character's title and avatar both open its panel. An
    // unrelated already open panel is not a successful selection.
    const panel = await open('/character_card_manager',
        '<section class="chara-card-item active"><span class="card-avatar">Avatar</span><span class="card-name">Test</span></section>' +
        '<section id="catgirl-panel-wrapper" data-catgirl-name="Other">Details</section>');
    await panel.evaluate(() => {
        document.querySelector('.chara-card-item').onclick = () => {
            document.getElementById('catgirl-panel-wrapper').dataset.catgirlName = 'Test';
        };
    });
    await start('character', 'currentCard');
    await cue(panel);
    assert.equal(await home.evaluate(() => window.reply), undefined);
    await panel.click('.card-name');
    await result(true);
    await panel.close();

    // A visible, initially disabled picker has to finish loading before
    // the highlight script can paint. Do not credit disabled controls.
    const loading = await open('/model_manager', '<button id="expression-select-btn" disabled>Choose</button>');
    await start('model', 'expression', {timeout:350});
    await loading.waitForTimeout(850);
    assert.equal(await home.evaluate(() => window.reply), undefined);
    assert.equal(await loading.locator(ring).count(), 0);
    await loading.evaluate(() => {document.querySelector('#expression-select-btn').disabled = false;});
    await cue(loading);
    await loading.click('#expression-select-btn');
    await result(true);
    await loading.close();

    // Suspend the actual old Driver tour without marking it seen, then resume it on exit.
    const old = await open('/character_card_manager', '<section id="master-profile-section">' +
        '<button id="master-profile-header" aria-expanded="false">Open</button></section>');
    await old.addStyleTag({url: origin + '/static/libs/driver.min.css'});
    for (const name of ['libs/driver.min.js', 'tutorial/core/page-tutorial-manager.js']) {
        await old.addScriptTag({url: origin + '/static/' + name});
    }
    assert.equal(await old.evaluate(() => {
        window.completed = 0;
        for (const name of ['neko:tutorial-completed', 'neko:tutorial-skipped']) {
            window.addEventListener(name, () => window.completed++);
        }
        window.pageTutorialManager = new PageTutorialManager();
        return pageTutorialManager.startTutorial();
    }), true);
    await old.waitForSelector('.driver-popover');
    await start('character', 'profile');
    await cue(old);
    await old.waitForSelector('.driver-popover', {state: 'detached'});
    await old.click(skip);
    await result(false);
    assert.equal(await old.evaluate(() => pageTutorialManager.isTutorialRunning), false);
    await home.evaluate(() => window.runAbort.abort());
    await old.waitForSelector('.driver-popover');
    assert.deepEqual(await old.evaluate(() => [
        completed, localStorage.getItem('neko_tutorial_chara_manager'),
        document.documentElement.hasAttribute('data-neko-click-guide-inspection')
    ]), [0, null, false]);
    await old.close();

    const character = await open('/character_card_manager', '<button id="master-profile-header" aria-expanded="false">Open</button>' +
        '<form id="master-form" hidden><textarea name="昵稱">private-fixture</textarea></form>' +
        '<button class="neko-window-control-btn close-btn">Back</button>');
    await character.evaluate(() => {
        document.querySelector('#master-profile-header').onclick = event => {
            event.target.setAttribute('aria-expanded','true');
            document.querySelector('#master-form').hidden = false;
        };
        document.querySelector('.close-btn').onclick = () => location.replace('/returned');
    });
    await start('character', 'profile');
    await cue(character);
    await character.click('#master-profile-header');
    await result(true);
    await start('character', 'nickname');
    await cue(character);
    assert.equal(await character.locator('[data-yui15-relay] .is-click-step').count(), 0);
    await result(true);
    assert.equal(await character.locator('textarea').inputValue(), 'private-fixture');
    await start('character', 'close');
    await cue(character);
    await character.click('.close-btn');
    await result(true);
    await character.close();

    // Use the real scrollable dropdown. Import, clear, disabled and clipped rows are not valid cues.
    const model = await open('/model_manager', '<button id="expression-select-btn">Select</button>' +
        '<button id="play-expression-btn">Preview</button><select id="expression-select" hidden></select>' +
        '<div id="expression-dropdown" style="width:240px;height:128px;overflow-y:auto;display:none"></div>' +
        '<style>#expression-select-btn {width:240px} #expression-dropdown {border:0;padding:0} .dropdown-item {height:32px}</style>');
    await model.addScriptTag({url: origin + '/static/neko-ui.js'});
    await model.addScriptTag({url: origin + '/static/js/model_manager/dropdown-manager.js'});
    await model.evaluate(() => {
        const select = document.querySelector('#expression-select');
        select.add(new Option('Upload',''));
        select.add(new Option('None','_no_expression_'));
        for (const name of ['off','first','second','third','fourth','fifth','sixth','xxy','last']) {
            const opt = new Option(name, 'expressions/' + name + '.exp3.json');
            opt.disabled = name === 'off';
            select.add(opt);
        }
        new DropdownManager({buttonId:'expression-select-btn', selectId:'expression-select',
            dropdownId:'expression-dropdown', textSpanId:'expression-select-text', defaultText:'Choose'});
    });
    const expectRow = expected => model.waitForFunction(([selector,expected]) => {
        const r = document.querySelector(selector)?.getBoundingClientRect();
        if (!r) return false;
        const row = document.elementFromPoint(r.x+r.width/2, r.y+r.height/2)?.closest('[role=option]');
        return row?.dataset.value === 'expressions/' + expected + '.exp3.json';
    }, [ring,expected]);
    await model.click('#expression-select-btn');
    await start('model', 'pickExpression');
    await cue(model);
    await expectRow('xxy');
    assert.equal(await model.locator('#expression-dropdown:popover-open').count(), 1);
    assert.equal(await model.locator('[data-yui15-relay]:popover-open').count(), 1);
    await model.locator('#expression-dropdown').evaluate(menu => { menu.scrollTop = 0; });
    await expectRow('first');
    await model.locator('#expression-dropdown').evaluate(menu => { menu.scrollTop = 110; });
    await expectRow('second');
    assert.equal(await home.evaluate(() => window.reply), undefined);
    await model.click('[data-value="expressions/third.exp3.json"]');
    await result(true);
    assert.equal(await model.locator(':popover-open').count(), 0);
    assert.equal(await model.locator('#expression-select').inputValue(), 'expressions/third.exp3.json');
    await model.click('#expression-select-btn');
    await start('model', 'pickExpression', {timeout: 1200});
    await cue(model);
    await model.click('[data-value=""]');
    await result(false);
    await start('model', 'preview');
    await cue(model);
    await model.click('#play-expression-btn');
    assert.equal(await home.evaluate(() => window.reply), undefined);
    await model.evaluate(() => { window._expressionPreviewRestoreTimer = 100; });
    await result(true);
    await start('model', 'expression');
    await cue(model);
    await model.click(skip);
    await result(false);
    await start('model', 'expression');
    await cue(model);
    await home.evaluate(() => controller.abort());
    await result(false);
    await cleared(model);
    assert.equal(model.isClosed(), false);
    await start('model', 'expression');
    await cue(model);
    await model.close();
    await result(false);

    // The card action is revealed only on hover and opens a second popup.
    // A missed first receipt must not require a second click on the original action.
    const cards = await open('/character_card_manager',
        '<style>.catgirl-panel-card-image:not(:hover) button{opacity:0}</style>' +
        '<div id="catgirl-panel-wrapper" data-catgirl-name="fixture"><div class="catgirl-panel-card-image">' +
        '<button data-i18n="character.editCardFace">Edit</button></div></div>');
    await cards.evaluate(() => {
        const post = BroadcastChannel.prototype.postMessage;
        window.edits = 0;
        let lost = false;
        BroadcastChannel.prototype.postMessage = function (packet) {
            if (packet.kind === 'result' && !lost) { lost = true; return; }
            return post.call(this, packet);
        };
        document.querySelector('button').onclick = () => {
            window.edits++;
            window.open('/card_maker?mode=maker', 'fixture-card', 'popup');
        };
    });
    await start('character', 'maker');
    await cue(cards);
    const edit = cards.locator('button[data-i18n="character.editCardFace"]');
    await edit.hover();
    await cards.waitForSelector(ring + '.is-click-step');
    const popup = cards.waitForEvent('popup');
    await edit.click();
    const maker = await popup;
    await result(true);
    assert.equal(await cards.evaluate(() => window.edits), 1);
    await cards.close();
    await maker.locator('main').evaluate((node, html) => { node.innerHTML = html; },
        '<div id="sticker-grid"><button class="sticker-item" ' +
        'data-sticker-src="/static/assets/avatar-tools/lollipop/primary-icon.png">Candy</button></div>' +
        '<button id="sticker-switch-variant-btn">Variant</button>');
    await maker.evaluate(() => {
        document.querySelector('.sticker-item').onclick = () => {
            const candy = document.createElement('img');
            candy.className = 'sticker-placed selected';
            candy.style.cssText = 'position:fixed;top:300px;left:260px;width:80px;height:80px;';
            candy.src = '/static/assets/avatar-tools/lollipop/primary-icon.png';
            candy.onpointermove = e => { if (e.buttons) candy.style.left = e.clientX + 'px'; };
            document.body.append(candy);
            document.querySelector('#sticker-switch-variant-btn').onclick = () => {
                candy.src = '/static/assets/avatar-tools/lollipop/tertiary-icon.png';
            };
        };
    });
    await start('card_maker', 'lollipop');
    await cue(maker);
    await maker.click('.sticker-item');
    await result(true);
    await start('card_maker', 'drag');
    await cue(maker);
    await maker.mouse.click(290, 330);
    assert.equal(await home.evaluate(() => window.reply), undefined);
    await maker.mouse.down();
    await maker.mouse.move(310, 330);
    await maker.mouse.up();
    await result(true);
    await start('card_maker', 'variant');
    await cue(maker);
    await maker.click('#sticker-switch-variant-btn');
    await result(true);
    await maker.close();
    const auto = await open('/card_maker?mode=maker&fallback_default_on_close=1');
    assert.equal(await auto.evaluate(() => !!window.NekoYui15Relay), false);
    await auto.close();
    assert.deepEqual(errors, []);
    await context.close();
}
(async () => {
    const browser = await chromium.launch({ headless: true });
    try {
        await exercise(browser);
        console.log('Yui relay: inline settings and separate page checks passed');
    } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
