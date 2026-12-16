const fs = require('node:fs');
const { createRequire } = require('node:module');
const path = require('node:path');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '..');
const MANIFEST_FILENAME = 'parts-manifest.json';
const DOMAIN_SOURCES_REL_PATH = path.join('frontend', 'app-shell', 'domain-sources.json');
const TS_EXTENSIONS = new Set(['.ts', '.tsx', '.mts', '.cts']);
const RELATIVE_RESOLVE_EXTENSIONS = ['.ts', '.tsx', '.mts', '.cts', '.js', '.cjs', '.mjs'];
const JS_TO_TS_EXTENSION_MAP = new Map([
    ['.js', ['.ts', '.tsx']],
    ['.jsx', ['.tsx']],
    ['.mjs', ['.mts']],
    ['.cjs', ['.cts']],
]);

let cachedDefaultEsbuild = null;
const contextModuleCaches = new WeakMap();


function toPosixRelative(targetPath, repoRoot) {
    const absTarget = path.resolve(targetPath);
    const absRoot = path.resolve(repoRoot);
    const rel = path.relative(absRoot, absTarget);
    if (!rel || rel.startsWith('..') || path.isAbsolute(rel)) {
        return null;
    }
    return rel.split(path.sep).join('/');
}


function normalizeRepoRelativeKey(inputPath, repoRoot) {
    if (typeof inputPath !== 'string' || !inputPath.trim()) {
        throw new Error(`expected a non-empty path string, got ${JSON.stringify(inputPath)}`);
    }
    if (path.isAbsolute(inputPath)) {
        return toPosixRelative(inputPath, repoRoot);
    }
    const normalized = path.posix.normalize(inputPath.replace(/\\/g, '/')).replace(/^\.\//, '').replace(/\/+$/, '');
    if (!normalized || normalized === '.' || normalized.startsWith('../') || normalized === '..') {
        return null;
    }
    return normalized;
}


function assertPathInsideDir(absPath, rootDir, label) {
    const rel = path.relative(path.resolve(rootDir), path.resolve(absPath));
    if (rel === '' || rel.startsWith('..') || path.isAbsolute(rel)) {
        throw new Error(`${label} escapes allowed root (${rootDir}): ${absPath}`);
    }
    return absPath;
}


function assertPathInsideRepoRoot(absPath, repoRoot, label) {
    const rel = path.relative(path.resolve(repoRoot), path.resolve(absPath));
    if (rel === '' || rel.startsWith('..') || path.isAbsolute(rel)) {
        throw new Error(`${label} escapes repository root: ${absPath}`);
    }
    return absPath;
}


function isTypeScriptPath(filePath) {
    return TS_EXTENSIONS.has(path.extname(filePath).toLowerCase());
}


function loadDomainSourcesManifest(options = {}) {
    const repoRoot = path.resolve(options.repoRoot || REPO_ROOT);
    const manifestPath = options.manifestPath
        ? path.resolve(options.manifestPath)
        : path.join(repoRoot, DOMAIN_SOURCES_REL_PATH);
    if (!fs.existsSync(manifestPath)) {
        return { version: 1, domains: {}, directories: {}, files: {} };
    }
    const data = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
    if (
        !data
        || typeof data !== 'object'
        || data.version !== 1
        || typeof data.directories !== 'object'
        || data.directories === null
        || Array.isArray(data.directories)
        || typeof data.files !== 'object'
        || data.files === null
        || Array.isArray(data.files)
    ) {
        throw new Error(`invalid domain-sources manifest format in ${manifestPath}`);
    }
    if (
        data.domains !== undefined
        && (typeof data.domains !== 'object' || data.domains === null || Array.isArray(data.domains))
    ) {
        throw new Error(`invalid domains map in ${manifestPath}`);
    }
    return {
        version: 1,
        domains: data.domains || {},
        directories: data.directories,
        files: data.files,
    };
}


function resolveEsbuild(options = {}) {
    const hasCustomOptions = Boolean(
        options.repoRoot
        || options.appShellPackageJson
        || options.reactChatPackageJson
        || Object.prototype.hasOwnProperty.call(options, 'nodePath')
    );
    if (!hasCustomOptions && cachedDefaultEsbuild) {
        return cachedDefaultEsbuild;
    }

    const repoRoot = path.resolve(options.repoRoot || REPO_ROOT);
    const appShellPkg = options.appShellPackageJson
        ? path.resolve(options.appShellPackageJson)
        : path.join(repoRoot, 'frontend', 'app-shell', 'package.json');
    const reactChatPkg = options.reactChatPackageJson
        ? path.resolve(options.reactChatPackageJson)
        : path.join(repoRoot, 'frontend', 'react-neko-chat', 'package.json');
    const rawNodePath = Object.prototype.hasOwnProperty.call(options, 'nodePath')
        ? options.nodePath
        : process.env.NODE_PATH;

    const searched = [];

    // Tier 1: frontend/app-shell/package.json
    // Tier 2: frontend/react-neko-chat/package.json (installed in CI frontend-contract (Node) job)
    for (const pkgPath of [appShellPkg, reactChatPkg]) {
        searched.push(pkgPath);
        if (!fs.existsSync(pkgPath)) {
            continue;
        }
        try {
            const scopedRequire = createRequire(pkgPath);
            const mod = scopedRequire('esbuild');
            if (mod && typeof mod.transformSync === 'function') {
                if (!hasCustomOptions) {
                    cachedDefaultEsbuild = mod;
                }
                return mod;
            }
        } catch (_err) {
            // Fall through to the next resolution tier.
        }
    }

    // Tier 3: process.env.NODE_PATH
    if (typeof rawNodePath === 'string' && rawNodePath.trim()) {
        const dirs = rawNodePath
            .split(path.delimiter)
            .map((entry) => entry.trim())
            .filter(Boolean);
        searched.push(`NODE_PATH(${dirs.join(path.delimiter)})`);
        if (dirs.length > 0) {
            try {
                const resolved = require.resolve('esbuild', { paths: dirs });
                const mod = require(resolved);
                if (mod && typeof mod.transformSync === 'function') {
                    if (!hasCustomOptions) {
                        cachedDefaultEsbuild = mod;
                    }
                    return mod;
                }
            } catch (_err) {
                // Fall through to error.
            }
        }
    }

    throw new Error(
        'Unable to resolve "esbuild" for TypeScript test transpilation. '
        + `Searched: ${searched.join(' -> ')}. `
        + 'Run "npm ci" in frontend/app-shell or frontend/react-neko-chat, or set NODE_PATH.'
    );
}


function transpileTsSource(source, filename, options = {}) {
    const esbuild = resolveEsbuild(options);
    const ext = path.extname(filename).toLowerCase();
    const loader = ext === '.tsx' ? 'tsx' : 'ts';
    const format = options.format || 'cjs';
    const result = esbuild.transformSync(source, {
        loader,
        format,
        target: 'es2020',
        sourcefile: filename,
    });
    return result.code;
}


function loadManifestPartPaths(directory) {
    const manifestPath = path.join(directory, MANIFEST_FILENAME);
    if (!fs.existsSync(manifestPath)) {
        return null;
    }
    const data = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
    if (!data || typeof data !== 'object' || !Array.isArray(data.parts) || data.parts.length === 0) {
        throw new Error(`invalid parts manifest format in ${manifestPath}`);
    }
    const seen = new Set();
    const resolved = [];
    for (const entry of data.parts) {
        if (typeof entry !== 'string' || !entry.endsWith('.js')) {
            throw new Error(`invalid part filename ${JSON.stringify(entry)} in ${manifestPath}`);
        }
        if (path.basename(entry) !== entry || entry.includes('/') || entry.includes('\\')) {
            throw new Error(`manifest part must be a flat filename, got ${JSON.stringify(entry)} in ${manifestPath}`);
        }
        if (seen.has(entry)) {
            throw new Error(`duplicate part ${JSON.stringify(entry)} in ${manifestPath}`);
        }
        seen.add(entry);
        const partPath = path.join(directory, entry);
        if (!fs.existsSync(partPath)) {
            throw new Error(`manifest part missing on disk: ${partPath}`);
        }
        resolved.push(partPath);
    }
    const diskNames = fs.readdirSync(directory).filter((name) => name.endsWith('.js'));
    const unlisted = diskNames.filter((name) => !seen.has(name)).sort();
    if (unlisted.length > 0) {
        throw new Error(`unlisted JavaScript parts in ${directory}: ${unlisted.join(', ')}`);
    }
    return resolved;
}


function loadDomainDirectoryPartPaths(directory, options = {}) {
    const repoRoot = path.resolve(options.repoRoot || REPO_ROOT);
    const relKey = normalizeRepoRelativeKey(directory, repoRoot);
    if (!relKey) {
        return null;
    }
    const manifest = loadDomainSourcesManifest(options);
    const entry = manifest.directories[relKey];
    if (!entry) {
        return null;
    }
    if (!entry || typeof entry !== 'object' || !Array.isArray(entry.sources) || entry.sources.length === 0) {
        throw new Error(`invalid domain-sources directory entry for ${JSON.stringify(relKey)}`);
    }
    const resolved = [];
    for (const sourceRel of entry.sources) {
        if (typeof sourceRel !== 'string' || !sourceRel.trim()) {
            throw new Error(`invalid migrated source entry ${JSON.stringify(sourceRel)} for ${relKey}`);
        }
        const absSource = assertPathInsideRepoRoot(
            path.resolve(repoRoot, sourceRel),
            repoRoot,
            `migrated source for ${relKey}`
        );
        if (!fs.existsSync(absSource)) {
            throw new Error(`migrated source missing on disk: ${absSource}`);
        }
        resolved.push(absSource);
    }
    return { relKey, paths: resolved, manifest, repoRoot };
}


function loadRemainingUnmigratedDiskJsParts(
    directory,
    dirKey,
    repoRoot,
    manifestFiles,
    migratedPaths
) {
    if (!fs.existsSync(directory) || !fs.statSync(directory).isDirectory()) {
        return [];
    }
    const migratedSet = new Set(migratedPaths.map((p) => path.resolve(p)));
    const remaining = [];
    const diskFiles = fs.readdirSync(directory)
        .filter((name) => name.endsWith('.js'))
        .sort()
        .map((name) => path.join(directory, name));
    for (const fullPath of diskFiles) {
        const rel = toPosixRelative(fullPath, repoRoot);
        if (rel && Object.prototype.hasOwnProperty.call(manifestFiles, rel)) {
            const mapped = manifestFiles[rel];
            if (typeof mapped !== 'string' || !mapped.trim()) {
                throw new Error(`invalid migrated file mapping for ${JSON.stringify(rel)}`);
            }
            const absMapped = assertPathInsideRepoRoot(
                path.resolve(repoRoot, mapped),
                repoRoot,
                `migrated file mapping for ${rel}`
            );
            if (!fs.existsSync(absMapped)) {
                throw new Error(`migrated part file missing on disk for ${rel}: ${absMapped}`);
            }
            if (!migratedSet.has(path.resolve(absMapped))) {
                throw new Error(
                    `coexisting legacy file ${JSON.stringify(rel)} is mapped in domain-sources.json["files"] `
                    + `to ${JSON.stringify(mapped)}, which is not listed in directories[${JSON.stringify(dirKey)}].sources`
                );
            }
            // Coexistence window (e.g. 1B-C4b): legacy .js is verified to be represented
            // by an active entry in directories[dirKey].sources.
            continue;
        }
        remaining.push(fullPath);
    }
    return remaining;
}


function domainSourcePaths(directory, options = {}) {
    const migrated = loadDomainDirectoryPartPaths(directory, options);
    const manifestPaths = loadManifestPartPaths(directory);
    if (migrated !== null) {
        const remainingPaths = manifestPaths !== null
            ? manifestPaths
            : loadRemainingUnmigratedDiskJsParts(
                directory,
                migrated.relKey,
                migrated.repoRoot,
                migrated.manifest.files,
                migrated.paths
            );
        const seen = new Set();
        const combined = [];
        for (const p of [...migrated.paths, ...remainingPaths]) {
            const key = path.resolve(p);
            if (!seen.has(key)) {
                seen.add(key);
                combined.push(p);
            }
        }
        return combined;
    }
    if (manifestPaths !== null) {
        return manifestPaths;
    }
    const partPaths = fs.readdirSync(directory)
        .filter((name) => name.endsWith('.js'))
        .sort()
        .map((name) => path.join(directory, name));
    if (partPaths.length === 0) {
        throw new Error(`no JavaScript parts found under ${directory}`);
    }
    return partPaths;
}


function jsPartPaths(directory, options = {}) {
    const migrated = loadDomainDirectoryPartPaths(directory, options);
    if (migrated !== null) {
        throw new Error(
            `Directory ${JSON.stringify(migrated.relKey)} is registered in domain-sources.json; `
            + 'jsPartPaths() only returns legacy .js files. Use domainSourcePaths() for source '
            + 'listing, readJsParts() for static text contracts, or runJsPartsInNewContext() for '
            + 'Node VM execution.'
        );
    }
    return domainSourcePaths(directory, options);
}


function readJsParts(directory, options = {}) {
    const source = domainSourcePaths(directory, options)
        .map((partPath) => fs.readFileSync(partPath, 'utf8'))
        .join('\n');
    if (options.contractView === false) return source;
    return source
        .replace(/\bI\.([A-Za-z_$][\w$]*)\s*=\s*async function\s+\1\s*\(/g, 'async function $1(')
        .replace(/\bI\.([A-Za-z_$][\w$]*)\s*=\s*function\s+\1\s*\(/g, 'function $1(')
        .replace(/^(\s*)I\.([A-Za-z_$][\w$]*)\s*=/gm, '$1var $2 =')
        .replace(/\bI\./g, '');
}


function resolveRelativeModuleFile(fromFile, specifier, repoRoot) {
    let basePath;
    let allowedRoot = repoRoot;
    if (specifier === '@neko/shared-contracts') {
        allowedRoot = path.join(repoRoot, 'frontend', 'shared-contracts');
        basePath = path.join(allowedRoot, 'index.ts');
    } else if (specifier.startsWith('@neko/shared-contracts/')) {
        allowedRoot = path.join(repoRoot, 'frontend', 'shared-contracts');
        const sub = specifier.slice('@neko/shared-contracts/'.length);
        basePath = path.resolve(allowedRoot, sub);
        assertPathInsideDir(basePath, allowedRoot, `module import ${JSON.stringify(specifier)}`);
    } else if (specifier.startsWith('.')) {
        basePath = path.resolve(path.dirname(fromFile), specifier);
    } else {
        return null;
    }

    // Fail early on any specifier that resolves outside the repository root.
    assertPathInsideRepoRoot(basePath, repoRoot, `module import ${JSON.stringify(specifier)}`);

    const candidates = [basePath];
    const ext = path.extname(basePath).toLowerCase();
    const mappedTsExts = JS_TO_TS_EXTENSION_MAP.get(ext);
    if (mappedTsExts) {
        const stem = basePath.slice(0, -ext.length);
        for (const tsExt of mappedTsExts) {
            candidates.push(stem + tsExt);
        }
    }
    for (const relExt of RELATIVE_RESOLVE_EXTENSIONS) {
        candidates.push(basePath + relExt);
    }
    for (const relExt of RELATIVE_RESOLVE_EXTENSIONS) {
        candidates.push(path.join(basePath, `index${relExt}`));
    }
    for (const candidate of candidates) {
        if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
            assertPathInsideDir(candidate, allowedRoot, `module import ${JSON.stringify(specifier)}`);
            return assertPathInsideRepoRoot(
                candidate,
                repoRoot,
                `module import ${JSON.stringify(specifier)}`
            );
        }
    }
    throw new Error(`Unable to resolve module ${JSON.stringify(specifier)} from ${fromFile}`);
}


function executeFileInVmContext(filePath, vmContext, options = {}, { forceCjsWrapper = false } = {}) {
    const rawSource = fs.readFileSync(filePath, 'utf8');
    if (!isTypeScriptPath(filePath)) {
        if (forceCjsWrapper) {
            return runCjsModuleInVmContext(filePath, rawSource, vmContext, options);
        }
        return vm.runInContext(rawSource, vmContext, { filename: filePath });
    }

    // Match frontend/app-shell/tsconfig.json ("moduleDetection": "force") and Vite/Rollup:
    // every TypeScript file executes in its own isolated module scope even without import/export.
    const compiled = transpileTsSource(rawSource, filePath, { ...options, format: 'cjs' });
    return runCjsModuleInVmContext(filePath, compiled, vmContext, options);
}


function runCjsModuleInVmContext(filePath, compiledCode, vmContext, options = {}) {
    const repoRoot = path.resolve(options.repoRoot || REPO_ROOT);
    const appShellPkg = options.appShellPackageJson
        ? path.resolve(options.appShellPackageJson)
        : path.join(repoRoot, 'frontend', 'app-shell', 'package.json');
    let cache = contextModuleCaches.get(vmContext);
    if (!cache) {
        cache = new Map();
        contextModuleCaches.set(vmContext, cache);
    }
    const cacheKey = path.resolve(filePath);
    if (cache.has(cacheKey)) {
        return cache.get(cacheKey).exports;
    }
    const moduleObj = { exports: {} };
    cache.set(cacheKey, moduleObj);

    let bareRequire = null;
    const sandboxRequire = (specifier) => {
        const resolved = resolveRelativeModuleFile(filePath, specifier, repoRoot);
        if (!resolved) {
            if (!bareRequire) {
                bareRequire = fs.existsSync(appShellPkg) ? createRequire(appShellPkg) : require;
            }
            return bareRequire(specifier);
        }
        const resolvedKey = path.resolve(resolved);
        if (cache.has(resolvedKey)) {
            return cache.get(resolvedKey).exports;
        }
        return executeFileInVmContext(resolved, vmContext, options, { forceCjsWrapper: true });
    };

    try {
        const wrapperSource = `(function(exports, require, module, __filename, __dirname) {\n${compiledCode}\n})`;
        const wrapperFn = vm.runInContext(wrapperSource, vmContext, { filename: filePath });
        wrapperFn(moduleObj.exports, sandboxRequire, moduleObj, filePath, path.dirname(filePath));
        return moduleObj.exports;
    } catch (err) {
        cache.delete(cacheKey);
        throw err;
    }
}


function runJsPartsInNewContext(directory, context, options = {}) {
    const vmContext = vm.isContext(context) ? context : vm.createContext(context);
    for (const partPath of domainSourcePaths(directory, options)) {
        executeFileInVmContext(partPath, vmContext, options);
    }
}


function resolveMigratedPartPath(legacyPath, options = {}) {
    const repoRoot = path.resolve(options.repoRoot || REPO_ROOT);
    const relKey = normalizeRepoRelativeKey(legacyPath, repoRoot);
    const manifest = loadDomainSourcesManifest(options);
    if (relKey && Object.prototype.hasOwnProperty.call(manifest.files, relKey)) {
        const mapped = manifest.files[relKey];
        if (typeof mapped !== 'string' || !mapped.trim()) {
            throw new Error(`invalid migrated file mapping for ${JSON.stringify(relKey)}`);
        }
        const absMapped = assertPathInsideRepoRoot(
            path.resolve(repoRoot, mapped),
            repoRoot,
            `migrated file mapping for ${relKey}`
        );
        if (!fs.existsSync(absMapped)) {
            throw new Error(`migrated part file missing on disk for ${relKey}: ${absMapped}`);
        }
        return absMapped;
    }

    const fallbackPath = path.isAbsolute(legacyPath)
        ? path.resolve(legacyPath)
        : path.resolve(repoRoot, legacyPath);
    if (!fs.existsSync(fallbackPath)) {
        throw new Error(`part file not found on disk (and not mapped in domain-sources.json): ${fallbackPath}`);
    }
    return fallbackPath;
}


function readMigratedPartSource(legacyPath, options = {}) {
    const resolvedPath = resolveMigratedPartPath(legacyPath, options);
    const raw = fs.readFileSync(resolvedPath, 'utf8');
    if (options.transpile === true && isTypeScriptPath(resolvedPath)) {
        return transpileTsSource(raw, resolvedPath, options);
    }
    return raw;
}


function runMigratedPartInContext(legacyPath, context, options = {}) {
    const resolvedPath = resolveMigratedPartPath(legacyPath, options);
    const vmContext = vm.isContext(context) ? context : vm.createContext(context);
    return executeFileInVmContext(resolvedPath, vmContext, options);
}


module.exports = {
    domainSourcePaths,
    jsPartPaths,
    readJsParts,
    runJsPartsInNewContext,
    loadDomainSourcesManifest,
    resolveEsbuild,
    transpileTsSource,
    resolveMigratedPartPath,
    readMigratedPartSource,
    runMigratedPartInContext,
};
