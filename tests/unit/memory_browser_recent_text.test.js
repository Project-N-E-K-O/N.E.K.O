'use strict';

// How the recent tab of the memory browser reads the text of a stored line: the time stamp before what she
// said, and the divider inside her memo.

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.resolve(__dirname, '../../static/js/memory_browser.js'), 'utf8');

function load(from, to, names) {
  const start = SOURCE.indexOf(from);
  const end = SOURCE.indexOf(to, start);
  assert.ok(start !== -1 && end !== -1, `Could not find ${from} .. ${to}`);
  return vm.runInNewContext(`${SOURCE.slice(start, end)}\n({ ${names.join(', ')} })`);
}

const { recentLineParts } = load('const RECENT_TIME_PREFIX_RE', 'function formatMemoryDay(', ['recentLineParts']);
const { recentMemoParts, composeMemo } = load(
  'const RECENT_MEMO_PREFIXES', 'function updateSystemContent(', ['recentMemoParts', 'composeMemo'],
);

const hers = (text) => recentLineParts({ role: 'ai', text });

test('the stamp the backend writes is read off her line, whatever language its weekday is in', () => {
  for (const weekday of ['Thu', '周四', 'чт', 'jue.']) {
    const stamp = `[20261210 ${weekday} 08:35]`;
    const parts = hers(`${stamp} 早呀！`);
    assert.equal(parts.prefix, stamp);
    assert.equal(parts.body, '早呀！');
    assert.equal(parts.clock, '08:35');
    assert.equal(new Date(parts.date).toString(), new Date(2026, 11, 10, 8, 35).toString());
  }
});

test('brackets that are not that stamp are her own words', () => {
  for (const text of [
    '[Meet at 12:30] Bring tea',
    '[12:30] Bring tea',
    '[2026-12-10 08:35] Bring tea',
    '[20261210 08:35] Bring tea',
    '[20260230 Mon 08:35] Bring tea',
    '[20261310 Thu 08:35] Bring tea',
    '[20261210 Thu 25:35] Bring tea',
    '[20261210 Thu 08:75] Bring tea',
  ]) {
    const parts = hers(text);
    assert.equal(parts.prefix, '', text);
    assert.equal(parts.body, text);
    assert.equal(parts.date, null);
    assert.equal(parts.clock, '');
  }
});

test('the memo divider is found however its blank lines, hyphens and line ends came out', () => {
  for (const divider of [
    '\n\n---\n\n', '\n---\n', '\r\n\r\n---\r\n\r\n', '\r\n---\r\n', '\n\n\n\n---\n', '\n  -----\t \n\n\n', '\n---\n \t\n',
  ]) {
    const parts = recentMemoParts(`Memo from prior conversations: now${divider}  - before`);
    assert.equal(composeMemo(parts.body, parts.older), 'now\n\n---\n\n  - before', JSON.stringify(divider));
  }
  // the first of two counts
  assert.equal(recentMemoParts('a\n---\nb\n---\nc').older, 'b\n---\nc');
  // not on a line of its own: nothing before it, nothing after it, words beside it
  for (const text of ['---\nafter', 'before\n---', 'one --- two', 'one\n--- two\nthree', 'one\n--\ntwo']) {
    const parts = recentMemoParts(text);
    assert.equal(parts.body, text);
    assert.equal(parts.older, '');
  }
});

test('a long run of blank lines does not hold up typing', () => {
  const blank = '\n'.repeat(20000);
  for (const text of [`${blank}x`, `x${blank}`, `x${'\r\n'.repeat(20000)}y`, `x\n${' '.repeat(20000)}y`, `x\n${'-'.repeat(20000)}y`]) {
    const started = performance.now();
    const parts = recentMemoParts(text);
    composeMemo(parts.body, parts.older);
    const took = performance.now() - started;
    assert.ok(took < 100, `${JSON.stringify(text.slice(0, 4))} took ${Math.round(took)} ms`);
  }
});
