const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const MANIFEST_FILENAME = 'parts-manifest.json';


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


function jsPartPaths(directory) {
    const manifestPaths = loadManifestPartPaths(directory);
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


function readJsParts(directory, options = {}) {
    const source = jsPartPaths(directory)
        .map((partPath) => fs.readFileSync(partPath, 'utf8'))
        .join('\n');
    if (options.contractView === false) return source;
    return source
        .replace(/\bI\.([A-Za-z_$][\w$]*)\s*=\s*async function\s+\1\s*\(/g, 'async function $1(')
        .replace(/\bI\.([A-Za-z_$][\w$]*)\s*=\s*function\s+\1\s*\(/g, 'function $1(')
        .replace(/^(\s*)I\.([A-Za-z_$][\w$]*)\s*=/gm, '$1var $2 =')
        .replace(/\bI\./g, '');
}


function runJsPartsInNewContext(directory, context) {
    for (const partPath of jsPartPaths(directory)) {
        vm.runInNewContext(fs.readFileSync(partPath, 'utf8'), context, { filename: partPath });
    }
}


module.exports = { jsPartPaths, readJsParts, runJsPartsInNewContext };
