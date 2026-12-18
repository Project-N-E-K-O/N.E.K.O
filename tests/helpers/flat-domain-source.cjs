'use strict';

// Run a single app-shell leaf in vm or jsdom at its former script slot.
// Use the built bundles for browser tests and for modules with runtime imports.
const { execFileSync } = require('node:child_process');
const path = require('node:path');
const {
    readMigratedPartSource,
    resolveMigratedPartPath,
    transpileTsSource,
} = require('../../static/app-part-test-utils.cjs');

const cache = new Map();

function flatDomainScript(legacyPath, options = {}) {
    const sourcePath = resolveMigratedPartPath(legacyPath, options);
    const cacheable = Object.keys(options).length === 0;
    if (cacheable && cache.has(sourcePath)) return cache.get(sourcePath);

    const source = readMigratedPartSource(legacyPath, { ...options, transpile: false });
    const script = compileFlatDomainSource(source, sourcePath, options);
    if (cacheable) cache.set(sourcePath, script);
    return script;
}

function compileFlatDomainSource(source, sourcePath, options = {}) {
    if (sourcePath.endsWith('.js')) {
        // Several fixtures extract helpers between source comments. A compiler
        // would strip those anchors, so only remove the leaf's export keyword.
        const entry = /^export function init\(\)\s*\{/m;
        if (!entry.test(source)) {
            throw new Error('Expected a standalone app-shell init() export in ' + sourcePath);
        }
        return "(function () {\n'use strict';\n"
            + source.replace(entry, 'function init() {') + '\ninit();\n})();';
    }
    const compiled = transpileTsSource(source, sourcePath, { ...options, format: 'cjs' });
    return "(function () {\n'use strict';\nconst module = { exports: {} };\nconst exports = module.exports;\n"
        + compiled + '\nmodule.exports.init();\n})();';
}

// Revision comparisons must read the manifest from the same commit as the leaf.
function flatDomainScriptAtRevision(legacyPath, revision) {
    const cwd = path.resolve(__dirname, '../..');
    const git = (...args) => execFileSync('git', args, { cwd, encoding: 'utf8' });
    const commit = git('rev-parse', '--verify', '--end-of-options', revision + '^{commit}').trim();
    const show = file => git('show', commit + ':' + file);
    const key = path.relative(cwd, path.resolve(cwd, legacyPath)).split(path.sep).join('/');
    if (git('ls-tree', '--name-only', '-r', commit, '--', key).trim() === key) {
        return show(key);
    }
    const manifest = JSON.parse(show('frontend/app-shell/domain-sources.json'));
    const file = manifest.files[key];
    if (!file) throw new Error('Missing domain for ' + key + ' at ' + revision);
    return compileFlatDomainSource(show(file), file);
}

module.exports = { compileFlatDomainSource, flatDomainScript, flatDomainScriptAtRevision };
