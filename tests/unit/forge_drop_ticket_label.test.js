// The ticket card is a picture, so its aria-label is all a screen reader gets.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const STATIC_DIR = path.join(__dirname, '..', '..', 'static');
const read = (name) => fs.readFileSync(path.join(STATIC_DIR, name), 'utf8').replace(/\r\n/g, '\n');

function overlayTokens(loaded) {
    const source = read('forge-drop-overlay.js');
    const start = source.indexOf('  function tokens() {');
    const end = source.indexOf('\n  }\n', start);
    assert.ok(start > 0 && end > start);
    return vm.runInNewContext(`${source.slice(start, end)}\n  }\n tokens();`, { T: loaded });
}

function loadTokens(t) {
    const window = { t };
    vm.runInNewContext(read('forge-drop-tokens.js'), { window });
    return window.NekoForgeDropTokens;
}

const first = { is_career_first: true };

test('the label names the ticket, the reason and the count without the token script', () => {
    const { ticketLabel } = overlayTokens(null);
    assert.equal(ticketLabel('SSR', first, 3), loadTokens().ticketLabel('SSR', first, 3));
    assert.equal(ticketLabel('N', { reason: 'unknown' }, 1), loadTokens().ticketLabel('N', { reason: 'unknown' }, 1));
    for (const part of ['SSR', '3']) assert.ok(ticketLabel('SSR', first, 3).includes(part));
    assert.notEqual(ticketLabel('SSR', first, 3), ticketLabel('SSR', null, 3));
});

test('the label is translated as a whole once the locale pack is there', () => {
    const locale = JSON.parse(read('locales/ru.json'));
    const t = (key, params = {}) => String(key.split('.').reduce((node, part) => node?.[part], locale) ?? key)
        .replace(/\{\{(\w+)\}\}/g, (_, name) => String(params[name]));
    const label = overlayTokens(loadTokens(t)).ticketLabel('UR', first, 2);
    assert.equal(label, t('forgeDrop.ticketLabel', { rarity: 'UR', reason: t('forgeDrop.reason.careerFirst'), count: 2 }));
    assert.doesNotMatch(label, /\p{Script=Han}/u);
});
