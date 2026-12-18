'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { compileFlatDomainSource, flatDomainScript } = require('../helpers/flat-domain-source.cjs');

test('flat domain fixtures resolve relative and absolute legacy paths without leaking globals', t => {
    const repoRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-flat-domain-'));
    t.after(() => fs.rmSync(repoRoot, { recursive: true, force: true }));
    const entry = 'static/app/app-sample.js';
    const options = { repoRoot, manifestPath: path.join(repoRoot, 'domain-sources.json') };
    fs.writeFileSync(options.manifestPath, JSON.stringify({
        version: 1, directories: {}, files: { [entry]: 'leaf.js' },
    }));
    fs.writeFileSync(path.join(repoRoot, 'leaf.js'), [
        'export function init() {',
        '    // marker for source probes',
        '    window.count += 1;',
        '}',
    ].join('\n'));
    const script = flatDomainScript(entry, options);
    assert.equal(flatDomainScript(path.resolve(repoRoot, entry), options), script);
    assert.match(script, /\/\/ marker for source probes/);
    const context = { window: { count: 0 } };
    vm.runInNewContext(script, context);
    assert.equal(context.window.count, 1);
    assert.equal(context.init, undefined);
});

test('the TypeScript fixture erases type-only dependencies and calls init once', () => {
    const source = [
        "import type { Counter } from './unused';",
        'export function init(): void {',
        '    const counter: Counter = window;',
        '    counter.value++;',
        '}',
    ].join('\n');
    const context = { window: { value: 0 } };
    vm.runInNewContext(compileFlatDomainSource(source, 'leaf.ts'), context);
    assert.equal(context.window.value, 1);
    assert.equal(context.module, undefined);
    assert.equal(context.exports, undefined);
});

test('a stale classic script cannot silently substitute for a migrated leaf', () => {
    assert.throws(() => compileFlatDomainSource('window.ready = true;', 'old.js'), /init\(\) export/);
});
