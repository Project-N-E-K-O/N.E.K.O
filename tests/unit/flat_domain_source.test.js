'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const { compileFlatDomainSource } = require('../helpers/flat-domain-source.cjs');

const leaf = [
    "import type { FixtureWindow } from './fixture-types';",
    'declare const window: FixtureWindow;',
    'export function init(): void {',
    '    // first callback',
    '    function greet(name: string): string { return "Hello " + name; }',
    '    // end of callbacks',
    '    window.greet = greet;',
    '}',
].join('\n');

test('standalone TypeScript fixtures can retain comments and execute without a runtime import', () => {
    const script = compileFlatDomainSource(leaf, 'fixture.ts', { preserveSource: true });
    const start = script.indexOf('// first callback');
    const end = script.indexOf('// end of callbacks');
    assert.ok(start !== -1 && end > start);
    const context = { window: {} };
    vm.runInNewContext(script, context);
    assert.equal(context.window.greet('Mao'), 'Hello Mao');
    assert.equal(vm.runInNewContext(script.slice(start, end) + '\ngreet("Mao")'), 'Hello Mao');
});

test('source-preserving fixtures reject runtime dependencies even when only a fragment is requested', () => {
    const source = "import './runtime';\n" + leaf;
    assert.throws(() => compileFlatDomainSource(source, 'fixture.ts', { preserveSource: true }), SyntaxError);
});
