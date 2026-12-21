'use strict';

const vm = require('node:vm');
const { readMigratedPartSource, transpileTsSource } = require('../../static/app-part-test-utils.cjs');

// These isolated domains have no runtime imports. Preserve the harness's own
// VM realm and stubs, and invoke the real TypeScript initializer, including
// in CI jobs that use Node's built-in TypeScript fallback without esbuild.
const cache = new Map();
function foundationScript(name, source) {
    if (source === undefined && cache.has(name)) return cache.get(name);
    const ts = source ?? readMigratedPartSource('static/app/' + name + '.js');
    const code = transpileTsSource(ts, name + '.ts');
    const init = 'init' + name.split('-').map(word => word[0].toUpperCase() + word.slice(1)).join('');
    const script = '(function () {\n' +
        'const module = { exports: {} }; const exports = module.exports;\n' +
        code + '\nreturn module.exports.' + init + '();\n})()';
    if (source === undefined) cache.set(name, script);
    return script;
}

// Same-realm snapshots for deepStrictEqual, without installing on Node globals.
function sessionControlModule() {
    const code = foundationScript('session-control-store');
    return vm.runInThisContext('(function (window) { return ' + code + '; })')({});
}

module.exports = { foundationScript, sessionControlModule };
