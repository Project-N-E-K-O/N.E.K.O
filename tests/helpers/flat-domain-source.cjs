'use strict';

// Run a single app-shell leaf in vm or jsdom at its former script slot.
// Pure slot metadata comes from the shell registry. Other runtime dependencies
// need the built bundles or runMigratedPartInContext.
const { execFileSync } = require('node:child_process');
const path = require('node:path');
const { stripTypeScriptTypes } = require('node:module');
const { Script } = require('node:vm');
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

// A few fixtures run a fragment selected by source comments. Keep those
// anchors intact and erase only types. Ordinary execution still uses the
// same compiler path as other migrated app-shell tests.
function eraseLeafTypes(source, sourcePath, options) {
    const strip = options.stripTypeScriptTypes === undefined
        ? stripTypeScriptTypes : options.stripTypeScriptTypes;
    if (typeof strip === 'function') return strip(source, { mode: 'strip' });

    // Node 22.12 predates module.stripTypeScriptTypes. Use the TypeScript
    // already installed for either frontend package, keeping comments.
    const root = path.resolve(options.repoRoot || path.join(__dirname, '../..'));
    const ts = require(require.resolve('typescript', {
        paths: ['app-shell', 'react-neko-chat'].map(pkg => path.join(root, 'frontend', pkg)),
    }));
    return ts.transpileModule(source, {
        fileName: sourcePath,
        compilerOptions: {
            target: ts.ScriptTarget.ES2020,
            module: ts.ModuleKind.ESNext,
            verbatimModuleSyntax: true,
            removeComments: false,
        },
    }).outputText;
}

function compileFlatDomainSource(source, sourcePath, options = {}) {
    const javascript = sourcePath.endsWith('.js');
    if (javascript || options.preserveSource) {
        const leaf = javascript ? source : eraseLeafTypes(source, sourcePath, options);
        const entry = /^export function init\(\)\s*\{/m;
        if (!entry.test(leaf)) {
            throw new Error('Expected a standalone app-shell init() export in ' + sourcePath);
        }
        const script = "(function () {\n'use strict';\n"
            + leaf.replace(entry, 'function init() {') + '\ninit();\n})();';
        // A fragment should never silently drop a runtime import or another
        // export. Validate as a classic script before returning it to a slicer.
        if (!javascript) new Script(script, { filename: sourcePath });
        return script;
    }
    const compiler = { ...options, format: 'cjs' };
    const compiled = transpileTsSource(source, sourcePath, compiler);
    // A leaf can read its host's asset tag. Compile the real helper into the
    // same VM and leave Node's require and the test process out of the page.
    let imports = '';
    if (/require\(["']\.\.\/runtime-registry["']\)/.test(compiled)) {
        const file = 'frontend/app-shell/src/runtime-registry.ts';
        const registry = options.readRevision
            ? options.readRevision(file) : readMigratedPartSource(file, { ...options, transpile: false });
        const body = transpileTsSource(registry, file, compiler);
        imports = "function require(name) {\n"
            + "if (name !== '../runtime-registry') throw new Error('Unexpected leaf import: ' + name);\n"
            + "const module = { exports: {} }; const exports = module.exports;\n"
            + body + "\nreturn module.exports;\n}\n";
    }
    return "(function () {\n'use strict';\nconst module = { exports: {} };\nconst exports = module.exports;\n"
        + imports + compiled + '\nmodule.exports.init();\n})();';
}

// Revision comparisons must read the manifest from the same commit as the leaf.
function flatDomainScriptAtRevision(legacyPath, revision, options = {}) {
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
    return compileFlatDomainSource(show(file), file, { ...options, readRevision: show });
}

module.exports = { compileFlatDomainSource, flatDomainScript, flatDomainScriptAtRevision };
