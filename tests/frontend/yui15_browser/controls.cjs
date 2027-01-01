'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const { parseArgs } = require('node:util');
const { withHome, progress } = require('./session.cjs');
const { enter, button } = require('./check.cjs');

const guide = '#yui15-guide';
const languages = ['zh-CN', 'zh-TW', 'en', 'es', 'ja', 'ko', 'pt', 'ru'];
async function verify(session, lang, full) {
    const { page, report, screenshot } = session;
    const strings = require('../../../static/locales/' + lang + '.json').tutorial15;
    await enter(session, 1, 'auto');
    const click = name => page.locator(button(name)).click({ timeout: 6000 });
    const settled = async () => {
        await page.waitForFunction(() => !window.isInTutorial && !window.NekoYui15Schedule.active);
        assert.equal(await page.locator(guide).count(), 0);
        await page.evaluate(() => window.NekoSevenDayTutorialState.flush());
        return (await progress(page)).state;
    };
    report.dayLabel = await page.locator('.y15-progress').innerText();
    assert.equal(report.dayLabel, strings.day.replace('{{day}}', '1'));
    assert.equal(await page.locator(button('start')).innerText(), strings.start);
    await click('skip');
    const modal = page.locator(guide + ' dialog.y15-confirm');
    await modal.waitFor({state:'visible'});
    const labels = await modal.locator('button').allTextContents();
    assert.deepEqual(labels, [strings.stop, strings.skipDay, strings.later, strings.back]);
    await screenshot('options');
    await page.keyboard.press('Escape');
    await modal.waitFor({ state: 'hidden' });
    assert(await page.locator(button('start')).isVisible());
    if (!full) {
        await click('skip');
        await click('later');
        const state = await settled();
        assert(!state.autoStopped);
        assert.deepEqual(state.completedRounds, []);
        assert.deepEqual(state.skippedRounds, []);
        return;
    }

    await click('mute');
    assert.equal(await page.locator(button('mute')).getAttribute('aria-pressed'), 'true');
    const mp3 = page.waitForResponse(r => r.url().includes('/' + lang + '/1-101.mp3') && r.ok());
    await click('start');
    await mp3;
    await page.locator(guide + '[data-line="1-101"]').waitFor();
    await click('skip');
    await modal.waitFor({ state: 'visible' });
    await page.waitForTimeout(2600);
    assert.equal(await page.locator(guide).getAttribute('data-line'), '1-101', 'paused speech advanced');
    await click('back');
    await page.locator(guide + '[data-step="send"]').waitFor();
    await page.locator('#react-chat-window-root[data-yui15-practice] [data-yui15-step]').waitFor();
    await click('skip');
    await click('stop');
    const state = await settled();
    assert(state.autoStopped);
    assert.deepEqual(state.completedRounds, []);
    assert.deepEqual(state.skippedRounds, []);
    assert.equal(await page.locator('[data-yui15-practice],[data-yui15-step]').count(), 0);
    await page.reload({waitUntil:'domcontentloaded'});
    await page.waitForFunction(() => window.NekoYui15Schedule && window.universalTutorialManager
        && window.live2dManager?.currentModel && window.appState?.socket?.readyState === 1);
    await page.evaluate(() => window.NekoSevenDayTutorialState.ready());
    assert(await page.evaluate(() => {
        const progress = window.NekoSevenDayTutorialState;
        const persisted = progress.loadState();
        return persisted.autoStopped && progress.getNextAutoRound(persisted) === null;
    }));
    await enter(session, 13, 'replay');
    // Pause on the silent lead-in, before the first audio is created.
    await page.evaluate(() => {
        const layer = document.querySelector('#yui15-guide');
        const watcher = new MutationObserver(() => {
            if (!layer.querySelector('.yui15-d13-clock')) return;
            watcher.disconnect();
            layer.querySelector('[data-yui15-action="skip"]').click();
        });
        watcher.observe(layer, {childList: true, subtree: true});
    });
    await click('start');
    await modal.waitFor({state: 'visible'});
    await page.waitForTimeout(900);
    assert.equal(await page.locator(guide).getAttribute('data-line'), null, 'silent lead-in advanced');
    const delay = await page.evaluate(async () => {
        const layer = document.querySelector('#yui15-guide');
        const at = performance.now();
        const firstLine = new Promise(resolve => {
            const watcher = new MutationObserver(() => {
                if (layer.dataset.line !== '2-1304') return;
                watcher.disconnect();
                resolve(performance.now() - at);
            });
            watcher.observe(layer, {attributes:true, attributeFilter:['data-line']});
            setTimeout(() => { watcher.disconnect(); resolve(-1); }, 5000);
        });
        layer.querySelector('[data-yui15-action="back"]').click();
        return firstLine;
    });
    assert(delay > 250, 'the pause consumed the remaining stage time');
    await click('skip');
    assert.equal(await page.locator(button('stop')).count(), 0);
    await click('later');
    assert.deepEqual(await settled(), state, 'replay modified auto-stop or progress');
}
async function main() {
    const { values } = parseArgs({ options: {
        out: { type: 'string' }, locale: {type: 'string'}, quick: {type: 'boolean'}
    } });
    assert(values.out && (!values.locale || languages.includes(values.locale)));
    for (const lang of values.locale ? [values.locale] : languages) {
        const out = path.join(values.out, lang);
        const result = await withHome({ out, manual: false, locale: lang },
            session => verify(session, lang, !values.quick && lang === 'zh-CN'));
        assert.deepEqual(result.failures, []);
        console.log(lang, result.dayLabel, 'OK');
    }
}
if (require.main === module) main().catch(e => {console.error(e);process.exitCode=1;});
