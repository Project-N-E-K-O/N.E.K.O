const fs = require('node:fs');
const nodeModule = require('node:module');
const { createRequire } = nodeModule;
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
const transformCache = new Map();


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

    // Node walks from each consumer to the workspace root, so both nested
    // and hoisted installs work. Explicit package overrides isolate source-only tests.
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
        + 'Run "npm ci" at the repository root, or set NODE_PATH.'
    );
}


const REGEX_PREFIX_KEYWORDS = new Set([
    'return', 'throw', 'case', 'delete', 'void', 'typeof', 'yield', 'await',
    'in', 'instanceof', 'of', 'new', 'else', 'do', 'export', 'default',
]);
const NON_REGEX_PREFIX_PUNCTS = new Set([')', ']', '++', '--']);
const MULTI_CHAR_PUNCTS_3 = new Set([
    '===', '!==', '>>>', '...', '**=', '<<=', '>>=', '&&=', '||=', '??=',
]);
const MULTI_CHAR_PUNCTS_2 = new Set([
    '=>', '++', '--', '==', '!=', '<=', '>=', '&&', '||', '??', '**', '<<', '>>',
    '?.', '+=', '-=', '*=', '/=', '%=', '&=', '|=', '^=',
]);
const EXPR_CONTINUATION_PUNCTS = new Set([
    '.', '?.', '(', '[', '+', '-', '*', '/', '%', '**', '&&', '||', '??', '?', ':',
    '=', '==', '!=', '===', '!==', '<', '>', '<=', '>=', '&', '|', '^', '<<', '>>',
    '>>>', '=>', ',', '+=', '-=', '*=', '/=', '%=', '**=', '<<=', '>>=', '>>>=',
    '&=', '|=', '^=', '&&=', '||=', '??=',
]);
const EXPR_CONTINUATION_KEYWORDS = new Set(['in', 'instanceof']);
const EXPR_CANNOT_END_PUNCTS = new Set([
    '(', '[', '{', ',', ';', ':', '?', '=', '==', '!=', '===', '!==', '<', '>',
    '<=', '>=', '+', '-', '*', '/', '%', '**', '&&', '||', '??', '&', '|', '^',
    '<<', '>>', '>>>', '!', '~', '.', '?.', '=>', '...', '+=', '-=', '*=', '/=',
    '%=', '**=', '<<=', '>>=', '>>>=', '&=', '|=', '^=', '&&=', '||=', '??=',
]);
const EXPR_CANNOT_END_KEYWORDS = new Set([
    'return', 'throw', 'case', 'delete', 'void', 'typeof', 'yield', 'await',
    'in', 'instanceof', 'of', 'new', 'else', 'do', 'const', 'let', 'var',
    'function', 'class', 'async', 'export', 'import',
]);
const IDENT_RE = /[\p{ID_Start}$_][\p{ID_Continue}$\u200C\u200D]*/uy;


function decodeJsStringLiteral(raw) {
    const inner = raw.slice(1, -1);
    let out = '';
    for (let i = 0; i < inner.length; i += 1) {
        const ch = inner[i];
        if (ch !== '\\') {
            out += ch;
            continue;
        }
        i += 1;
        if (i >= inner.length) break;
        const esc = inner[i];
        if (esc === '\n') {
            continue;
        }
        if (esc === '\r') {
            if (inner[i + 1] === '\n') i += 1;
            continue;
        }
        switch (esc) {
            case 'n': out += '\n'; break;
            case 'r': out += '\r'; break;
            case 't': out += '\t'; break;
            case 'b': out += '\b'; break;
            case 'f': out += '\f'; break;
            case 'v': out += '\v'; break;
            case '0': out += '\0'; break;
            case 'x': {
                const hex = inner.slice(i + 1, i + 3);
                if (/^[0-9a-fA-F]{2}$/.test(hex)) {
                    out += String.fromCharCode(parseInt(hex, 16));
                    i += 2;
                } else {
                    out += 'x';
                }
                break;
            }
            case 'u': {
                if (inner[i + 1] === '{') {
                    const close = inner.indexOf('}', i + 2);
                    if (close !== -1) {
                        const hex = inner.slice(i + 2, close);
                        if (/^[0-9a-fA-F]+$/.test(hex)) {
                            out += String.fromCodePoint(parseInt(hex, 16));
                            i = close;
                            break;
                        }
                    }
                } else {
                    const hex = inner.slice(i + 1, i + 5);
                    if (/^[0-9a-fA-F]{4}$/.test(hex)) {
                        out += String.fromCharCode(parseInt(hex, 16));
                        i += 4;
                        break;
                    }
                }
                out += 'u';
                break;
            }
            default:
                out += esc;
                break;
        }
    }
    return out;
}


const REGEX_PAREN_STATEMENT_KEYWORDS = new Set(['if', 'while', 'for', 'with']);
const EXPR_PREFIX_PUNCTS_FOR_BRACE = new Set([
    '(', '[', ',', '?',
    '=', '+=', '-=', '*=', '/=', '%=', '**=', '<<=', '>>=', '>>>=',
    '&=', '|=', '^=', '&&=', '||=', '??=',
    '==', '!=', '===', '!==', '<', '>', '<=', '>=',
    '+', '-', '*', '/', '%', '**', '&&', '||', '??', '&', '|', '^',
    '<<', '>>', '>>>', '!', '~', '...',
]);
const EXPR_PREFIX_KEYWORDS_FOR_BRACE = new Set([
    'return', 'throw', 'case', 'yield', 'await', 'typeof', 'void', 'delete',
    'in', 'instanceof', 'of', 'new', 'default', 'extends',
]);
const ASI_EXPR_PREFIX_KEYWORDS = new Set(['return', 'throw', 'yield']);
const COMPACT_TIGHT_FOLLOW_CHARS = new Set([',', ';', ')', ']', '.']);
const COMPACT_WORD_CHAR_RE = /[\p{ID_Continue}$_0-9]/u;


function isExprStartBefore(prevTok, currentLine, isForFnOrClass) {
    if (!prevTok) return false;
    if (prevTok.type === 'template_head' || prevTok.type === 'template_middle') {
        return true;
    }
    if (prevTok.type === 'punct') {
        if (prevTok.value === ':') {
            return Boolean(prevTok.isExprColon);
        }
        if (prevTok.value === '=>') {
            return Boolean(isForFnOrClass);
        }
        return EXPR_PREFIX_PUNCTS_FOR_BRACE.has(prevTok.value);
    }
    if (prevTok.type === 'ident' && !prevTok.isPropertyAccess) {
        if (prevTok.value === 'default') {
            return !isForFnOrClass;
        }
        if (ASI_EXPR_PREFIX_KEYWORDS.has(prevTok.value) && prevTok.endLine < currentLine) {
            return false;
        }
        return EXPR_PREFIX_KEYWORDS_FOR_BRACE.has(prevTok.value);
    }
    return false;
}


function canStartRegexLiteral(prevTok) {
    if (!prevTok) return true;
    if (prevTok.type === 'ident') {
        if (prevTok.isPropertyAccess) return false;
        return REGEX_PREFIX_KEYWORDS.has(prevTok.value);
    }
    if (prevTok.type === 'punct') {
        if (prevTok.value === ')' && prevTok.afterStatementParen) {
            return true;
        }
        if (prevTok.value === '}' && prevTok.isExprBraceClose) {
            return false;
        }
        return !NON_REGEX_PREFIX_PUNCTS.has(prevTok.value);
    }
    return prevTok.type === 'template_head' || prevTok.type === 'template_middle';
}


function tokenizeJsForEsm(source) {
    const tokens = [];
    const len = source.length;
    const templateBraceDepths = [];
    const frameStack = [{ open: 'root', kind: 'block', isExpr: false, ternaryDepth: 0 }];
    let pendingFunctionExpr = null;
    const pendingClassExprStack = [];
    let braceDepth = 0;
    let line = 1;
    let i = 0;

    function topFrame() {
        return frameStack[frameStack.length - 1];
    }

    function clearPendingAtOrAboveDepth(depth) {
        if (pendingFunctionExpr && pendingFunctionExpr.depth >= depth) {
            pendingFunctionExpr = null;
        }
        while (
            pendingClassExprStack.length > 0
            && pendingClassExprStack[pendingClassExprStack.length - 1].depth >= depth
        ) {
            pendingClassExprStack.pop();
        }
    }

    function clearPendingAboveDepth(depth) {
        if (pendingFunctionExpr && pendingFunctionExpr.depth > depth) {
            pendingFunctionExpr = null;
        }
        while (
            pendingClassExprStack.length > 0
            && pendingClassExprStack[pendingClassExprStack.length - 1].depth > depth
        ) {
            pendingClassExprStack.pop();
        }
    }

    function scanTemplateChunk(startIdx, isHead) {
        const startLine = line;
        let p = startIdx + 1;
        while (p < len) {
            const c = source[p];
            if (c === '\\') {
                if (source[p + 1] === '\r' && source[p + 2] === '\n') {
                    line += 1;
                    p += 3;
                } else {
                    if (source[p + 1] === '\n' || source[p + 1] === '\r') {
                        line += 1;
                    }
                    p += 2;
                }
                continue;
            }
            if (c === '\r') {
                if (source[p + 1] === '\n') p += 1;
                line += 1;
                p += 1;
                continue;
            }
            if (c === '\n') {
                line += 1;
                p += 1;
                continue;
            }
            if (c === '`') {
                p += 1;
                tokens.push({
                    type: isHead ? 'template' : 'template_tail',
                    value: source.slice(startIdx, p),
                    start: startIdx,
                    end: p,
                    startLine,
                    endLine: line,
                });
                return p;
            }
            if (c === '$' && source[p + 1] === '{') {
                p += 2;
                templateBraceDepths.push(braceDepth);
                frameStack.push({ open: '${', kind: 'block', isExpr: true, ternaryDepth: 0 });
                braceDepth += 1;
                tokens.push({
                    type: isHead ? 'template_head' : 'template_middle',
                    value: source.slice(startIdx, p),
                    start: startIdx,
                    end: p,
                    startLine,
                    endLine: line,
                });
                return p;
            }
            p += 1;
        }
        tokens.push({
            type: isHead ? 'template' : 'template_tail',
            value: source.slice(startIdx, len),
            start: startIdx,
            end: len,
            startLine,
            endLine: line,
        });
        return len;
    }

    while (i < len) {
        const ch = source[i];

        // Whitespace
        if (ch === ' ' || ch === '\t' || ch === '\f' || ch === '\v' || ch === '\uFEFF') {
            i += 1;
            continue;
        }
        if (ch === '\r') {
            if (source[i + 1] === '\n') i += 1;
            line += 1;
            i += 1;
            continue;
        }
        if (ch === '\n' || ch === '\u2028' || ch === '\u2029') {
            line += 1;
            i += 1;
            continue;
        }

        // Line comment or hashbang at byte 0
        if ((ch === '/' && source[i + 1] === '/') || (i === 0 && ch === '#' && source[i + 1] === '!')) {
            i += 2;
            while (i < len && source[i] !== '\n' && source[i] !== '\r') {
                i += 1;
            }
            continue;
        }

        // Block comment
        if (ch === '/' && source[i + 1] === '*') {
            i += 2;
            while (i < len) {
                if (source[i] === '*' && source[i + 1] === '/') {
                    i += 2;
                    break;
                }
                if (source[i] === '\r') {
                    if (source[i + 1] === '\n') i += 1;
                    line += 1;
                } else if (source[i] === '\n') {
                    line += 1;
                }
                i += 1;
            }
            continue;
        }

        // String literal
        if (ch === '"' || ch === "'") {
            const quote = ch;
            const start = i;
            const startLine = line;
            i += 1;
            while (i < len) {
                const c = source[i];
                if (c === '\\') {
                    if (source[i + 1] === '\r' && source[i + 2] === '\n') {
                        line += 1;
                        i += 3;
                    } else {
                        if (source[i + 1] === '\n' || source[i + 1] === '\r') {
                            line += 1;
                        }
                        i += 2;
                    }
                    continue;
                }
                if (c === quote) {
                    i += 1;
                    break;
                }
                if (c === '\n' || c === '\r') {
                    break;
                }
                i += 1;
            }
            const raw = source.slice(start, i);
            tokens.push({
                type: 'string',
                value: decodeJsStringLiteral(raw),
                raw,
                start,
                end: i,
                startLine,
                endLine: line,
            });
            continue;
        }

        // Template literal
        if (ch === '`') {
            i = scanTemplateChunk(i, true);
            continue;
        }

        // Closing brace of template interpolation
        if (
            ch === '}'
            && templateBraceDepths.length > 0
            && braceDepth - 1 === templateBraceDepths[templateBraceDepths.length - 1]
        ) {
            templateBraceDepths.pop();
            if (frameStack.length > 1 && topFrame().open === '${') {
                frameStack.pop();
                clearPendingAboveDepth(frameStack.length);
            }
            braceDepth -= 1;
            i = scanTemplateChunk(i, false);
            continue;
        }

        // Regex literal vs division operator
        if (ch === '/') {
            const prevTok = tokens.length > 0 ? tokens[tokens.length - 1] : null;
            if (canStartRegexLiteral(prevTok)) {
                const start = i;
                const startLine = line;
                let p = i + 1;
                let inCharClass = false;
                let closed = false;
                while (p < len) {
                    const c = source[p];
                    if (c === '\\') {
                        if (source[p + 1] === '\n' || source[p + 1] === '\r') break;
                        p += 2;
                        continue;
                    }
                    if (c === '\n' || c === '\r') {
                        break;
                    }
                    if (c === '[') {
                        inCharClass = true;
                    } else if (c === ']') {
                        inCharClass = false;
                    } else if (c === '/' && !inCharClass) {
                        p += 1;
                        while (p < len && /[a-zA-Z]/.test(source[p])) {
                            p += 1;
                        }
                        closed = true;
                        break;
                    }
                    p += 1;
                }
                if (closed) {
                    tokens.push({
                        type: 'regex',
                        value: source.slice(start, p),
                        start,
                        end: p,
                        startLine,
                        endLine: line,
                    });
                    i = p;
                    continue;
                }
            }
        }

        // Numeric literal
        if ((ch >= '0' && ch <= '9') || (ch === '.' && source[i + 1] >= '0' && source[i + 1] <= '9')) {
            const start = i;
            const startLine = line;
            if (ch === '0' && (source[i + 1] === 'x' || source[i + 1] === 'X' || source[i + 1] === 'b' || source[i + 1] === 'B' || source[i + 1] === 'o' || source[i + 1] === 'O')) {
                i += 2;
                while (i < len && /[0-9a-fA-F_n]/.test(source[i])) i += 1;
            } else {
                while (i < len && /[0-9._]/.test(source[i])) i += 1;
                if (i < len && (source[i] === 'e' || source[i] === 'E')) {
                    i += 1;
                    if (source[i] === '+' || source[i] === '-') i += 1;
                    while (i < len && /[0-9_]/.test(source[i])) i += 1;
                }
                if (source[i] === 'n') i += 1;
            }
            tokens.push({
                type: 'number',
                value: source.slice(start, i),
                start,
                end: i,
                startLine,
                endLine: line,
            });
            continue;
        }

        // Identifier or keyword
        IDENT_RE.lastIndex = i;
        const identMatch = IDENT_RE.exec(source);
        if (identMatch) {
            const val = identMatch[0];
            const prevSig = tokens.length > 0 ? tokens[tokens.length - 1] : null;
            const isPropertyAccess = Boolean(
                prevSig
                && prevSig.type === 'punct'
                && (
                    prevSig.value === '.'
                    || prevSig.value === '?.'
                    || (prevSig.value === '#' && prevSig.end === i)
                )
            );
            const currentForIdent = topFrame();
            const isObjectPropertyKey = Boolean(
                currentForIdent.open === '{'
                && currentForIdent.kind === 'object'
                && prevSig
                && (
                    (prevSig.type === 'punct' && (prevSig.value === '{' || prevSig.value === ',' || prevSig.value === '*'))
                    || (
                        prevSig.type === 'ident'
                        && !prevSig.isPropertyAccess
                        && (prevSig.value === 'get' || prevSig.value === 'set' || prevSig.value === 'async')
                    )
                )
            );
            if (!isPropertyAccess && !isObjectPropertyKey && val === 'function') {
                let beforeFn = prevSig;
                if (
                    beforeFn
                    && beforeFn.type === 'ident'
                    && !beforeFn.isPropertyAccess
                    && beforeFn.value === 'async'
                    && beforeFn.endLine === line
                ) {
                    beforeFn = tokens.length >= 2 ? tokens[tokens.length - 2] : null;
                }
                pendingFunctionExpr = {
                    isExpr: isExprStartBefore(beforeFn, line, true),
                    depth: frameStack.length,
                };
            } else if (!isPropertyAccess && !isObjectPropertyKey && val === 'class') {
                pendingClassExprStack.push({
                    isExpr: isExprStartBefore(prevSig, line, true),
                    depth: frameStack.length,
                });
            }
            tokens.push({
                type: 'ident',
                value: val,
                isPropertyAccess,
                start: i,
                end: i + val.length,
                startLine: line,
                endLine: line,
            });
            i += val.length;
            continue;
        }

        // Punctuators (check 4/3/2/1 char)
        const start = i;
        const startLine = line;
        let punct = ch;
        if (source.slice(i, i + 4) === '>>>=') {
            punct = '>>>=';
        } else if (MULTI_CHAR_PUNCTS_3.has(source.slice(i, i + 3))) {
            punct = source.slice(i, i + 3);
        } else if (
            MULTI_CHAR_PUNCTS_2.has(source.slice(i, i + 2))
            && !(ch === '?' && source[i + 1] === '.' && source[i + 2] >= '0' && source[i + 2] <= '9')
        ) {
            punct = source.slice(i, i + 2);
        }
        const prevTok = tokens.length > 0 ? tokens[tokens.length - 1] : null;
        let afterStatementParen = false;
        let afterFunctionExprParen = false;
        let isExprBraceClose = false;
        let isExprColon = false;
        if (punct === '?') {
            topFrame().ternaryDepth += 1;
        } else if (punct === ':') {
            const current = topFrame();
            if (current.ternaryDepth > 0) {
                current.ternaryDepth -= 1;
                isExprColon = true;
            } else if (current.open === '{' && current.kind === 'object') {
                isExprColon = true;
            }
            clearPendingAtOrAboveDepth(frameStack.length);
        } else if (punct === ';' || punct === ',' || punct === '=') {
            clearPendingAtOrAboveDepth(frameStack.length);
        } else if (punct === '{') {
            let kind = 'block';
            let isExpr = false;
            if (prevTok && prevTok.type === 'punct' && prevTok.value === ')' && prevTok.afterFunctionExprParen) {
                isExpr = true;
            } else if (
                prevTok
                && prevTok.type === 'ident'
                && !prevTok.isPropertyAccess
                && (prevTok.value === 'extends' || prevTok.value === 'new')
            ) {
                kind = 'object';
                isExpr = true;
            } else if (
                pendingClassExprStack.length > 0
                && pendingClassExprStack[pendingClassExprStack.length - 1].depth === frameStack.length
            ) {
                isExpr = pendingClassExprStack.pop().isExpr;
            } else if (isExprStartBefore(prevTok, startLine, false)) {
                kind = 'object';
                isExpr = true;
            }
            if (pendingFunctionExpr && frameStack.length <= pendingFunctionExpr.depth) {
                pendingFunctionExpr = null;
            }
            frameStack.push({ open: '{', kind, isExpr, ternaryDepth: 0 });
            braceDepth += 1;
        } else if (punct === '}') {
            if (frameStack.length > 1 && topFrame().open === '{') {
                const closed = frameStack.pop();
                isExprBraceClose = Boolean(closed.isExpr);
            }
            clearPendingAboveDepth(frameStack.length);
            braceDepth = Math.max(0, braceDepth - 1);
        } else if (punct === '(') {
            const prevPrevTok = tokens.length >= 2 ? tokens[tokens.length - 2] : null;
            const isStatementParen = Boolean(
                prevTok
                && prevTok.type === 'ident'
                && !prevTok.isPropertyAccess
                && (
                    REGEX_PAREN_STATEMENT_KEYWORDS.has(prevTok.value)
                    || (
                        prevTok.value === 'await'
                        && prevPrevTok
                        && prevPrevTok.type === 'ident'
                        && !prevPrevTok.isPropertyAccess
                        && prevPrevTok.value === 'for'
                    )
                )
            );
            let isFunctionExpr = false;
            if (pendingFunctionExpr && frameStack.length === pendingFunctionExpr.depth) {
                isFunctionExpr = pendingFunctionExpr.isExpr;
                pendingFunctionExpr = null;
            }
            frameStack.push({
                open: '(',
                kind: 'block',
                isExpr: false,
                afterStatementParen: isStatementParen,
                isFunctionExpr,
                ternaryDepth: 0,
            });
        } else if (punct === ')') {
            if (frameStack.length > 1 && topFrame().open === '(') {
                const closed = frameStack.pop();
                afterStatementParen = Boolean(closed.afterStatementParen);
                afterFunctionExprParen = Boolean(closed.isFunctionExpr);
                clearPendingAboveDepth(frameStack.length);
            }
        } else if (punct === '[') {
            frameStack.push({ open: '[', kind: 'block', isExpr: false, ternaryDepth: 0 });
        } else if (punct === ']') {
            if (frameStack.length > 1 && topFrame().open === '[') {
                frameStack.pop();
                clearPendingAboveDepth(frameStack.length);
            }
        }
        i += punct.length;
        tokens.push({
            type: 'punct',
            value: punct,
            afterStatementParen,
            afterFunctionExprParen,
            isExprBraceClose,
            isExprColon,
            start,
            end: i,
            startLine,
            endLine: line,
        });
    }

    return tokens;
}


function preserveNewlines(source, start, end) {
    let newlines = '';
    for (let i = start; i < end; i += 1) {
        if (source[i] === '\n') newlines += '\n';
    }
    return newlines;
}


function isNameToken(tok) {
    return Boolean(tok && (tok.type === 'ident' || tok.type === 'string'));
}


function parseNamedSpecifierList(tokens, openBraceIdx) {
    const specs = [];
    let p = openBraceIdx + 1;
    while (p < tokens.length) {
        const tok = tokens[p];
        if (tok.type === 'punct' && tok.value === '}') {
            return { specs, nextIdx: p + 1 };
        }
        if (tok.type === 'punct' && tok.value === ',') {
            p += 1;
            continue;
        }
        if (!isNameToken(tok)) {
            throw new Error(`Unexpected token ${JSON.stringify(tok.value)} in ESM specifier list`);
        }
        const first = tok.value;
        p += 1;
        let second = first;
        if (tokens[p] && tokens[p].type === 'ident' && tokens[p].value === 'as') {
            p += 1;
            const aliasTok = tokens[p];
            if (!isNameToken(aliasTok)) {
                throw new Error('Expected alias identifier/string after "as" in ESM specifier list');
            }
            second = aliasTok.value;
            p += 1;
        }
        specs.push({ first, second });
        if (tokens[p] && tokens[p].type === 'punct' && tokens[p].value === ',') {
            p += 1;
        }
    }
    throw new Error('Unterminated ESM specifier list');
}


function skipOptionalImportAttributesAndSemi(tokens, idx) {
    let p = idx;
    if (
        tokens[p]
        && tokens[p].type === 'ident'
        && (tokens[p].value === 'with' || tokens[p].value === 'assert')
        && tokens[p + 1]
        && tokens[p + 1].type === 'punct'
        && tokens[p + 1].value === '{'
    ) {
        p += 2;
        let depth = 1;
        while (p < tokens.length && depth > 0) {
            if (tokens[p].type === 'punct' && tokens[p].value === '{') depth += 1;
            else if (tokens[p].type === 'punct' && tokens[p].value === '}') depth -= 1;
            p += 1;
        }
    }
    if (tokens[p] && tokens[p].type === 'punct' && tokens[p].value === ';') {
        p += 1;
    }
    return p;
}


function collectBindingPatternNames(tokens, idx, outNames) {
    const tok = tokens[idx];
    if (!tok) return idx;
    if (tok.type === 'ident') {
        outNames.push(tok.value);
        return idx + 1;
    }
    if (tok.type === 'punct' && tok.value === '{') {
        let p = idx + 1;
        while (p < tokens.length) {
            const cur = tokens[p];
            if (cur.type === 'punct' && cur.value === '}') {
                return p + 1;
            }
            if (cur.type === 'punct' && cur.value === ',') {
                p += 1;
                continue;
            }
            if (cur.type === 'punct' && cur.value === '...') {
                p = collectBindingPatternNames(tokens, p + 1, outNames);
                continue;
            }
            if (cur.type === 'punct' && cur.value === '[') {
                // Computed property name `[expr]: target`
                p += 1;
                let depth = 1;
                while (p < tokens.length && depth > 0) {
                    if (tokens[p].type === 'punct' && tokens[p].value === '[') depth += 1;
                    else if (tokens[p].type === 'punct' && tokens[p].value === ']') depth -= 1;
                    p += 1;
                }
                if (tokens[p] && tokens[p].type === 'punct' && tokens[p].value === ':') {
                    p = collectBindingPatternNames(tokens, p + 1, outNames);
                }
            } else if (tokens[p + 1] && tokens[p + 1].type === 'punct' && tokens[p + 1].value === ':') {
                // `{ key: target }`
                p = collectBindingPatternNames(tokens, p + 2, outNames);
            } else if (cur.type === 'ident') {
                // Shorthand `{ a }` or `{ a = defaultVal }`
                outNames.push(cur.value);
                p += 1;
            } else {
                p += 1;
            }
            // Skip optional `= defaultExpr` inside object pattern
            if (tokens[p] && tokens[p].type === 'punct' && tokens[p].value === '=') {
                p = skipPatternDefaultExpr(tokens, p + 1, '}');
            }
        }
        return p;
    }
    if (tok.type === 'punct' && tok.value === '[') {
        let p = idx + 1;
        while (p < tokens.length) {
            const cur = tokens[p];
            if (cur.type === 'punct' && cur.value === ']') {
                return p + 1;
            }
            if (cur.type === 'punct' && cur.value === ',') {
                p += 1;
                continue;
            }
            if (cur.type === 'punct' && cur.value === '...') {
                p = collectBindingPatternNames(tokens, p + 1, outNames);
                continue;
            }
            p = collectBindingPatternNames(tokens, p, outNames);
            if (tokens[p] && tokens[p].type === 'punct' && tokens[p].value === '=') {
                p = skipPatternDefaultExpr(tokens, p + 1, ']');
            }
        }
        return p;
    }
    return idx + 1;
}


function skipPatternDefaultExpr(tokens, idx, closingPunct) {
    let p = idx;
    let brace = 0;
    let paren = 0;
    let bracket = 0;
    while (p < tokens.length) {
        const cur = tokens[p];
        if (brace === 0 && paren === 0 && bracket === 0) {
            if (cur.type === 'punct' && (cur.value === ',' || cur.value === closingPunct)) {
                return p;
            }
        }
        if (cur.type === 'template_head' || (cur.type === 'punct' && cur.value === '{')) brace += 1;
        else if (cur.type === 'template_tail' || (cur.type === 'punct' && cur.value === '}')) brace -= 1;
        else if (cur.type === 'punct' && cur.value === '(') paren += 1;
        else if (cur.type === 'punct' && cur.value === ')') paren -= 1;
        else if (cur.type === 'punct' && cur.value === '[') bracket += 1;
        else if (cur.type === 'punct' && cur.value === ']') bracket -= 1;
        p += 1;
    }
    return p;
}


function canTokenEndExpression(tok) {
    if (!tok) return false;
    if (tok.type === 'punct') return !EXPR_CANNOT_END_PUNCTS.has(tok.value);
    if (tok.type === 'ident') return !EXPR_CANNOT_END_KEYWORDS.has(tok.value);
    return tok.type !== 'template_head' && tok.type !== 'template_middle';
}


function canTokenContinueExpression(tok) {
    if (!tok) return false;
    if (tok.type === 'punct') return EXPR_CONTINUATION_PUNCTS.has(tok.value);
    if (tok.type === 'ident') return EXPR_CONTINUATION_KEYWORDS.has(tok.value);
    return tok.type === 'template' || tok.type === 'template_head';
}


function extractExportedVarDeclNames(tokens, firstBindingIdx) {
    const names = [];
    let p = firstBindingIdx;
    while (p < tokens.length) {
        p = collectBindingPatternNames(tokens, p, names);
        if (tokens[p] && tokens[p].type === 'punct' && tokens[p].value === '=') {
            p += 1;
            let brace = 0;
            let paren = 0;
            let bracket = 0;
            while (p < tokens.length) {
                const cur = tokens[p];
                if (brace === 0 && paren === 0 && bracket === 0) {
                    if (cur.type === 'punct' && (cur.value === ';' || cur.value === ',')) {
                        break;
                    }
                    const prev = tokens[p - 1];
                    if (
                        prev
                        && cur.startLine > prev.endLine
                        && canTokenEndExpression(prev)
                        && !canTokenContinueExpression(cur)
                    ) {
                        break;
                    }
                }
                if (cur.type === 'template_head' || (cur.type === 'punct' && cur.value === '{')) brace += 1;
                else if (cur.type === 'template_tail' || (cur.type === 'punct' && cur.value === '}')) brace -= 1;
                else if (cur.type === 'punct' && cur.value === '(') paren += 1;
                else if (cur.type === 'punct' && cur.value === ')') paren -= 1;
                else if (cur.type === 'punct' && cur.value === '[') bracket += 1;
                else if (cur.type === 'punct' && cur.value === ']') bracket -= 1;
                p += 1;
            }
        }
        if (tokens[p] && tokens[p].type === 'punct' && tokens[p].value === ',') {
            p += 1;
            continue;
        }
        break;
    }
    return names;
}


function allocateUniqueIdent(source, baseName, usedIdents) {
    const isTaken = (name) => source.includes(name) || Boolean(usedIdents && usedIdents.has(name));
    if (!isTaken(baseName)) {
        if (usedIdents) usedIdents.add(baseName);
        return baseName;
    }
    let suffix = 1;
    while (isTaken(`${baseName}_${suffix}`)) {
        suffix += 1;
    }
    const allocated = `${baseName}_${suffix}`;
    if (usedIdents) usedIdents.add(allocated);
    return allocated;
}


/**
 * Convert stripped ESM JavaScript to CommonJS for the Tier 4 zero-esbuild
 * test fallback.
 *
 * Known boundary of this lightweight fallback: named imports are bound as
 * `const x = __nekoImpN["x"]` snapshots rather than rewriting every identifier
 * reference across scopes, so live `export let` mutations and cyclic deferred
 * `export const` reads differ from esbuild's live-binding getters. This is
 * intentional and sufficient for the acyclic `app-shell` / `shared-contracts`
 * module graph verified in CI environments without esbuild.
 */
function transformStrippedEsmToCjs(source, filename) {
    const tokens = tokenizeJsForEsm(source);
    const usedIdents = new Set();
    for (const t of tokens) {
        if (t.type === 'ident') {
            usedIdents.add(t.value);
        }
    }
    const edits = [];
    const hoistedModuleOps = [];
    const localExportBindings = [];
    let hasEsmSyntax = false;
    let helperSeq = 0;

    function allocateHelperIdent(prefix) {
        let candidate;
        do {
            helperSeq += 1;
            candidate = `${prefix}${helperSeq}`;
        } while (usedIdents.has(candidate) || source.includes(candidate));
        usedIdents.add(candidate);
        return candidate;
    }

    let braceDepth = 0;
    let parenDepth = 0;
    let bracketDepth = 0;

    for (let idx = 0; idx < tokens.length; idx += 1) {
        const tok = tokens[idx];
        const atTopLevel = braceDepth === 0 && parenDepth === 0 && bracketDepth === 0;
        const isPropertyAccess = Boolean(tok.isPropertyAccess);

        if (
            !isPropertyAccess
            && tok.type === 'ident'
            && tok.value === 'import'
            && tokens[idx + 1]
            && tokens[idx + 1].type === 'punct'
            && tokens[idx + 1].value === '.'
            && tokens[idx + 2]
            && tokens[idx + 2].type === 'ident'
            && tokens[idx + 2].value === 'meta'
        ) {
            edits.push({
                start: tok.start,
                end: tokens[idx + 2].end,
                replacement: '({})',
            });
            idx += 2;
            continue;
        }

        if (atTopLevel && !isPropertyAccess && tok.type === 'ident' && tok.value === 'import') {
            const nextTok = tokens[idx + 1];
            const isDynamicOrMeta = Boolean(
                !nextTok || (nextTok.type === 'punct' && (nextTok.value === '(' || nextTok.value === '.'))
            );
            if (!isDynamicOrMeta) {
                hasEsmSyntax = true;
                if (nextTok.type === 'string') {
                    const endIdx = skipOptionalImportAttributesAndSemi(tokens, idx + 2);
                    const stmtEnd = tokens[endIdx - 1].end;
                    hoistedModuleOps.push(`require(${nextTok.raw});`);
                    edits.push({
                        start: tok.start,
                        end: stmtEnd,
                        replacement: preserveNewlines(source, tok.start, stmtEnd),
                    });
                    idx = endIdx - 1;
                    continue;
                }

                let p = idx + 1;
                let defaultIdent = null;
                let nsIdent = null;
                let namedSpecs = [];

                if (tokens[p] && tokens[p].type === 'ident') {
                    defaultIdent = tokens[p].value;
                    p += 1;
                    if (tokens[p] && tokens[p].type === 'punct' && tokens[p].value === ',') {
                        p += 1;
                    }
                }
                if (tokens[p] && tokens[p].type === 'punct' && tokens[p].value === '*') {
                    p += 1;
                    if (!tokens[p] || tokens[p].type !== 'ident' || tokens[p].value !== 'as' || !tokens[p + 1] || tokens[p + 1].type !== 'ident') {
                        throw new Error(`Malformed namespace import in ${filename}`);
                    }
                    nsIdent = tokens[p + 1].value;
                    p += 2;
                } else if (tokens[p] && tokens[p].type === 'punct' && tokens[p].value === '{') {
                    const parsed = parseNamedSpecifierList(tokens, p);
                    namedSpecs = parsed.specs;
                    p = parsed.nextIdx;
                }

                if (!tokens[p] || tokens[p].type !== 'ident' || tokens[p].value !== 'from' || !tokens[p + 1] || tokens[p + 1].type !== 'string') {
                    throw new Error(`Malformed import statement in ${filename}`);
                }
                const specRaw = tokens[p + 1].raw;
                const endIdx = skipOptionalImportAttributesAndSemi(tokens, p + 2);
                const stmtEnd = tokens[endIdx - 1].end;

                if (!defaultIdent && !nsIdent && namedSpecs.length === 0) {
                    // Elide empty named imports (such as `import { type Foo } from './types'`
                    // after stripTypeScriptTypes erases type-only specifiers), matching esbuild.
                } else if (!defaultIdent && nsIdent && namedSpecs.length === 0) {
                    hoistedModuleOps.push(`const ${nsIdent} = require(${specRaw});`);
                } else {
                    const tmp = allocateHelperIdent('__nekoImp');
                    const lines = [`const ${tmp} = require(${specRaw});`];
                    if (defaultIdent) {
                        lines.push(`const ${defaultIdent} = (${tmp} && ${tmp}.__esModule ? ${tmp}.default : ${tmp});`);
                    }
                    if (nsIdent) {
                        lines.push(`const ${nsIdent} = ${tmp};`);
                    }
                    for (const { first, second } of namedSpecs) {
                        if (first === 'default') {
                            lines.push(`const ${second} = (${tmp} && ${tmp}.__esModule ? ${tmp}.default : ${tmp});`);
                        } else {
                            lines.push(`const ${second} = ${tmp}[${JSON.stringify(first)}];`);
                        }
                    }
                    hoistedModuleOps.push(lines.join(' '));
                }

                edits.push({
                    start: tok.start,
                    end: stmtEnd,
                    replacement: preserveNewlines(source, tok.start, stmtEnd),
                });
                idx = endIdx - 1;
                continue;
            }
        }

        if (atTopLevel && !isPropertyAccess && tok.type === 'ident' && tok.value === 'export') {
            hasEsmSyntax = true;
            const nextTok = tokens[idx + 1];
            if (!nextTok) {
                throw new Error(`Unexpected trailing "export" in ${filename}`);
            }

            // 1. export * [as ns] from 'spec'
            if (nextTok.type === 'punct' && nextTok.value === '*') {
                let p = idx + 2;
                let nsAlias = null;
                if (tokens[p] && tokens[p].type === 'ident' && tokens[p].value === 'as') {
                    if (!isNameToken(tokens[p + 1])) {
                        throw new Error(`Malformed "export * as" in ${filename}`);
                    }
                    nsAlias = tokens[p + 1].value;
                    p += 2;
                }
                if (!tokens[p] || tokens[p].type !== 'ident' || tokens[p].value !== 'from' || !tokens[p + 1] || tokens[p + 1].type !== 'string') {
                    throw new Error(`Malformed "export *" in ${filename}`);
                }
                const specRaw = tokens[p + 1].raw;
                const endIdx = skipOptionalImportAttributesAndSemi(tokens, p + 2);
                const stmtEnd = tokens[endIdx - 1].end;
                const tmp = allocateHelperIdent('__nekoRe');
                if (nsAlias !== null) {
                    hoistedModuleOps.push(
                        `const ${tmp} = require(${specRaw}); `
                        + `Object.defineProperty(exports, ${JSON.stringify(nsAlias)}, { enumerable: true, configurable: true, get: function() { return ${tmp}; } });`
                    );
                } else {
                    hoistedModuleOps.push(
                        `const ${tmp} = require(${specRaw}); `
                        + `Object.keys(${tmp}).forEach(function(__k) { `
                        + `if (__k !== 'default' && __k !== '__esModule' && !Object.prototype.hasOwnProperty.call(exports, __k)) { `
                        + `Object.defineProperty(exports, __k, { enumerable: true, configurable: true, get: function() { return ${tmp}[__k]; } }); `
                        + `} });`
                    );
                }
                edits.push({
                    start: tok.start,
                    end: stmtEnd,
                    replacement: preserveNewlines(source, tok.start, stmtEnd),
                });
                idx = endIdx - 1;
                continue;
            }

            // 2. export { a, b as c } [from 'spec']
            if (nextTok.type === 'punct' && nextTok.value === '{') {
                const parsed = parseNamedSpecifierList(tokens, idx + 1);
                let p = parsed.nextIdx;
                if (tokens[p] && tokens[p].type === 'ident' && tokens[p].value === 'from' && tokens[p + 1] && tokens[p + 1].type === 'string') {
                    const specRaw = tokens[p + 1].raw;
                    const endIdx = skipOptionalImportAttributesAndSemi(tokens, p + 2);
                    const stmtEnd = tokens[endIdx - 1].end;
                    if (parsed.specs.length > 0) {
                        const tmp = allocateHelperIdent('__nekoRe');
                        const lines = [`const ${tmp} = require(${specRaw});`];
                        for (const { first, second } of parsed.specs) {
                            if (first === 'default') {
                                lines.push(
                                    `Object.defineProperty(exports, ${JSON.stringify(second)}, { enumerable: true, configurable: true, get: function() { return ${tmp} && ${tmp}.__esModule ? ${tmp}.default : ${tmp}; } });`
                                );
                            } else {
                                lines.push(
                                    `Object.defineProperty(exports, ${JSON.stringify(second)}, { enumerable: true, configurable: true, get: function() { return ${tmp}[${JSON.stringify(first)}]; } });`
                                );
                            }
                        }
                        hoistedModuleOps.push(lines.join(' '));
                    }
                    edits.push({
                        start: tok.start,
                        end: stmtEnd,
                        replacement: preserveNewlines(source, tok.start, stmtEnd),
                    });
                    idx = endIdx - 1;
                    continue;
                }
                if (tokens[p] && tokens[p].type === 'punct' && tokens[p].value === ';') {
                    p += 1;
                }
                const stmtEnd = tokens[p - 1].end;
                for (const { first, second } of parsed.specs) {
                    localExportBindings.push({ exported: second, local: first });
                }
                edits.push({
                    start: tok.start,
                    end: stmtEnd,
                    replacement: preserveNewlines(source, tok.start, stmtEnd),
                });
                idx = p - 1;
                continue;
            }

            // 3. export default ...
            if (nextTok.type === 'ident' && nextTok.value === 'default') {
                const afterDefault = tokens[idx + 2];
                let namedDecl = null;
                let anonDeclInsertAfterIdx = -1;
                if (
                    afterDefault
                    && afterDefault.type === 'ident'
                    && afterDefault.value === 'async'
                    && tokens[idx + 3]
                    && tokens[idx + 3].type === 'ident'
                    && tokens[idx + 3].value === 'function'
                    && tokens[idx + 3].startLine === afterDefault.endLine
                ) {
                    const hasStar = Boolean(tokens[idx + 4] && tokens[idx + 4].type === 'punct' && tokens[idx + 4].value === '*');
                    const nameIdx = hasStar ? idx + 5 : idx + 4;
                    if (tokens[nameIdx] && tokens[nameIdx].type === 'ident') {
                        namedDecl = tokens[nameIdx].value;
                    } else {
                        anonDeclInsertAfterIdx = hasStar ? idx + 4 : idx + 3;
                    }
                } else if (afterDefault && afterDefault.type === 'ident' && afterDefault.value === 'function') {
                    const hasStar = Boolean(tokens[idx + 3] && tokens[idx + 3].type === 'punct' && tokens[idx + 3].value === '*');
                    const nameIdx = hasStar ? idx + 4 : idx + 3;
                    if (tokens[nameIdx] && tokens[nameIdx].type === 'ident') {
                        namedDecl = tokens[nameIdx].value;
                    } else {
                        anonDeclInsertAfterIdx = hasStar ? idx + 3 : idx + 2;
                    }
                } else if (afterDefault && afterDefault.type === 'ident' && afterDefault.value === 'class') {
                    if (
                        tokens[idx + 3]
                        && tokens[idx + 3].type === 'ident'
                        && tokens[idx + 3].value !== 'extends'
                    ) {
                        namedDecl = tokens[idx + 3].value;
                    } else {
                        anonDeclInsertAfterIdx = idx + 2;
                    }
                }

                if (namedDecl) {
                    edits.push({
                        start: tok.start,
                        end: afterDefault.start,
                        replacement: preserveNewlines(source, tok.start, afterDefault.start),
                    });
                    localExportBindings.push({ exported: 'default', local: namedDecl });
                    idx += 1;
                } else if (anonDeclInsertAfterIdx !== -1) {
                    const anonName = allocateUniqueIdent(source, '__nekoDefaultExport', usedIdents);
                    const insertAfterTok = tokens[anonDeclInsertAfterIdx];
                    edits.push({
                        start: tok.start,
                        end: afterDefault.start,
                        replacement: preserveNewlines(source, tok.start, afterDefault.start),
                    });
                    edits.push({
                        start: insertAfterTok.end,
                        end: insertAfterTok.end,
                        replacement: ` ${anonName}`,
                    });
                    localExportBindings.push({ exported: 'default', local: anonName });
                    idx = anonDeclInsertAfterIdx;
                } else {
                    edits.push({
                        start: tok.start,
                        end: nextTok.end,
                        replacement: 'exports.default =',
                    });
                    idx += 1;
                }
                continue;
            }

            // 4. export [async] function [*] Name / export class Name
            if (
                nextTok.type === 'ident'
                && (nextTok.value === 'function' || nextTok.value === 'class' || nextTok.value === 'async')
            ) {
                let nameIdx = idx + 2;
                if (nextTok.value === 'async') {
                    if (!tokens[idx + 2] || tokens[idx + 2].type !== 'ident' || tokens[idx + 2].value !== 'function') {
                        throw new Error(`Malformed "export async" declaration in ${filename}`);
                    }
                    nameIdx = idx + 3;
                }
                if (tokens[nameIdx] && tokens[nameIdx].type === 'punct' && tokens[nameIdx].value === '*') {
                    nameIdx += 1;
                }
                if (!tokens[nameIdx] || tokens[nameIdx].type !== 'ident') {
                    throw new Error(`Expected declaration name after "export ${nextTok.value}" in ${filename}`);
                }
                localExportBindings.push({ exported: tokens[nameIdx].value, local: tokens[nameIdx].value });
                edits.push({
                    start: tok.start,
                    end: nextTok.start,
                    replacement: preserveNewlines(source, tok.start, nextTok.start),
                });
                continue;
            }

            // 5. export const / let / var ...
            if (
                nextTok.type === 'ident'
                && (nextTok.value === 'const' || nextTok.value === 'let' || nextTok.value === 'var')
            ) {
                const declaredNames = extractExportedVarDeclNames(tokens, idx + 2);
                for (const name of declaredNames) {
                    localExportBindings.push({ exported: name, local: name });
                }
                edits.push({
                    start: tok.start,
                    end: nextTok.start,
                    replacement: preserveNewlines(source, tok.start, nextTok.start),
                });
                continue;
            }

            throw new Error(`Unsupported export form "export ${nextTok.value}" in ${filename}`);
        }

        // Update nesting depths for non-rewritten tokens
        if (tok.type === 'template_head' || (tok.type === 'punct' && tok.value === '{')) {
            braceDepth += 1;
        } else if (tok.type === 'template_tail' || (tok.type === 'punct' && tok.value === '}')) {
            braceDepth = Math.max(0, braceDepth - 1);
        } else if (tok.type === 'punct' && tok.value === '(') {
            parenDepth += 1;
        } else if (tok.type === 'punct' && tok.value === ')') {
            parenDepth = Math.max(0, parenDepth - 1);
        } else if (tok.type === 'punct' && tok.value === '[') {
            bracketDepth += 1;
        } else if (tok.type === 'punct' && tok.value === ']') {
            bracketDepth = Math.max(0, bracketDepth - 1);
        }
    }

    if (!hasEsmSyntax && edits.length === 0) {
        return source;
    }

    // Apply edits from end to start so earlier offsets remain exact.
    let body = source;
    for (let i = edits.length - 1; i >= 0; i -= 1) {
        const { start, end, replacement } = edits[i];
        body = body.slice(0, start) + replacement + body.slice(end);
    }

    if (!hasEsmSyntax) {
        return body;
    }

    const preamble = [
        '"use strict";',
        'Object.defineProperty(exports, "__esModule", { value: true });',
    ];
    const seenExports = new Set();
    for (const { exported, local } of localExportBindings) {
        if (seenExports.has(exported)) continue;
        seenExports.add(exported);
        preamble.push(
            `Object.defineProperty(exports, ${JSON.stringify(exported)}, { enumerable: true, configurable: true, get: function() { return ${local}; } });`
        );
    }
    for (const line of hoistedModuleOps) {
        preamble.push(line);
    }
    return `${preamble.join('\n')}\n${body}`;
}


function endsWithNumericLiteral(text) {
    if (!text) return false;
    let idx = text.length - 1;
    if (!/[0-9a-fA-Fn_]/i.test(text[idx])) return false;
    while (idx >= 0 && COMPACT_WORD_CHAR_RE.test(text[idx])) {
        idx -= 1;
    }
    const startIdx = idx + 1;
    if (startIdx >= text.length) return false;
    const firstCh = text[startIdx];
    return firstCh >= '0' && firstCh <= '9';
}


function compactErasedTypeSpans(original, stripped) {
    if (original.length !== stripped.length) {
        return stripped;
    }
    const len = stripped.length;
    let out = '';
    let i = 0;
    while (i < len) {
        if (stripped[i] === ' ' && original[i] !== ' ' && original[i] !== '\t') {
            let spanEnd = i;
            let lastReplaced = i;
            while (spanEnd < len && stripped[spanEnd] === ' ') {
                if (original[spanEnd] !== ' ' && original[spanEnd] !== '\t') {
                    lastReplaced = spanEnd;
                }
                spanEnd += 1;
            }
            const erasedEnd = lastReplaced + 1;
            const nextCh = erasedEnd < len ? stripped[erasedEnd] : '';
            if (COMPACT_TIGHT_FOLLOW_CHARS.has(nextCh)) {
                let trimmed = out;
                while (trimmed.endsWith(' ')) {
                    const prevIdx = trimmed.length - 2;
                    if (prevIdx < 0 || trimmed[prevIdx] === '\n' || trimmed[prevIdx] === '\r') break;
                    trimmed = trimmed.slice(0, -1);
                }
                out = trimmed;
            } else if (nextCh === ' ' && out.endsWith(' ')) {
                const prevIdx = out.length - 2;
                if (prevIdx >= 0 && out[prevIdx] !== '\n' && out[prevIdx] !== '\r' && out[prevIdx] !== ' ') {
                    out = out.slice(0, -1);
                }
            }
            const prevOutCh = out.length > 0 ? out[out.length - 1] : '';
            if (
                prevOutCh
                && nextCh
                && (
                    (COMPACT_WORD_CHAR_RE.test(prevOutCh) && COMPACT_WORD_CHAR_RE.test(nextCh))
                    || (prevOutCh === nextCh && '+-/<>=&|!.'.includes(prevOutCh))
                    || (nextCh === '.' && endsWithNumericLiteral(out))
                )
            ) {
                out += ' ';
            }
            i = erasedEnd;
            continue;
        }
        out += stripped[i];
        i += 1;
    }
    return out;
}


const NODE_TS_TRANSFORM_SUPPORT_CACHE = new WeakMap();


function parseNodeMajorVersion(versionString) {
    const match = /^v?(\d+)/.exec(String(versionString || ''));
    return match ? Number(match[1]) : null;
}


function supportsNodeTypeScriptTransform(options = {}) {
    const stripFn = options.stripTypeScriptTypes !== undefined
        ? options.stripTypeScriptTypes
        : nodeModule.stripTypeScriptTypes;
    if (typeof stripFn !== 'function') {
        return false;
    }
    const versionSource = options.nodeVersion !== undefined
        ? options.nodeVersion
        : process.versions.node;
    const major = parseNodeMajorVersion(versionSource);
    // Node 26 removed `mode: 'transform'` from `module.stripTypeScriptTypes`
    // while keeping `mode: 'strip'` for erasable TypeScript. Avoid calling the
    // removed transform mode altogether on Node >= 26.
    if (major !== null && major >= 26) {
        return false;
    }
    const useCache = options.nodeVersion === undefined;
    if (useCache && NODE_TS_TRANSFORM_SUPPORT_CACHE.has(stripFn)) {
        return NODE_TS_TRANSFORM_SUPPORT_CACHE.get(stripFn);
    }
    let supported = false;
    try {
        const out = stripFn('enum __NekoTsTransformProbe { A = 1 }', { mode: 'transform' });
        supported = typeof out === 'string' && out.length > 0;
    } catch (_) {
        supported = false;
    }
    if (useCache) {
        NODE_TS_TRANSFORM_SUPPORT_CACHE.set(stripFn, supported);
    }
    return supported;
}


function transpileTsWithNodeBuiltin(source, filename, options = {}) {
    const { format, loader, esbuildError } = options;
    const stripFn = options.stripTypeScriptTypes !== undefined
        ? options.stripTypeScriptTypes
        : nodeModule.stripTypeScriptTypes;
    if (loader === 'tsx' || typeof stripFn !== 'function') {
        throw esbuildError;
    }
    let stripped;
    try {
        // Prefer in-place type erasure so source formatting, quotes, and line
        // structure remain identical for both runtime execution and static regex tests.
        stripped = compactErasedTypeSpans(
            source,
            stripFn(source, { mode: 'strip' })
        );
    } catch (err) {
        if (err && err.code === 'ERR_UNSUPPORTED_TYPESCRIPT_SYNTAX') {
            // Fall back to transform mode only on Node runtimes that still support it
            // (Node 22.13-25.x). Node 26+ removed `mode: 'transform'` while keeping
            // `mode: 'strip'` for erasable TypeScript.
            if (!supportsNodeTypeScriptTransform({
                stripTypeScriptTypes: stripFn,
                nodeVersion: options.nodeVersion,
            })) {
                const nodeVer = options.nodeVersion !== undefined
                    ? String(options.nodeVersion)
                    : process.versions.node;
                const esbuildDetail = esbuildError && esbuildError.message
                    ? ` (${esbuildError.message})`
                    : '';
                throw new Error(
                    `Non-erasable TypeScript syntax in ${filename} cannot be transpiled without "esbuild" `
                    + `on Node ${nodeVer} because module.stripTypeScriptTypes does not support mode "transform"`
                    + `${esbuildDetail}`
                );
            }
            stripped = stripFn(source, { mode: 'transform' });
        } else {
            throw err;
        }
    }
    if (format === 'esm') {
        return stripped;
    }
    if (format === 'cjs') {
        return transformStrippedEsmToCjs(stripped, filename);
    }
    throw new Error(
        `Unsupported transpile format ${JSON.stringify(format)} for Node built-in fallback (${filename})`
    );
}


function transpileTsSource(source, filename, options = {}) {
    const ext = path.extname(filename).toLowerCase();
    const loader = ext === '.tsx' ? 'tsx' : 'ts';
    const format = options.format || 'cjs';
    let esbuild = null;
    let esbuildError = null;
    try {
        esbuild = resolveEsbuild(options);
    } catch (err) {
        esbuildError = err;
    }
    if (esbuild) {
        // A suite can start hundreds of isolated windows from the same files.
        // Reuse only the generated text. Each VM still runs its own module
        // wrapper and owns its own exports in contextModuleCaches.
        const key = format + ':' + filename;
        const cached = transformCache.get(key);
        if (cached && cached.compiler === esbuild && cached.source === source) {
            return cached.code;
        }
        const result = esbuild.transformSync(source, {
            loader,
            format,
            target: 'es2020',
            sourcefile: filename,
        });
        if (typeof source === 'string') {
            transformCache.set(key, { compiler: esbuild, source, code: result.code });
        }
        return result.code;
    }
    return transpileTsWithNodeBuiltin(source, filename, {
        format,
        loader,
        esbuildError,
        stripTypeScriptTypes: options.stripTypeScriptTypes,
        nodeVersion: options.nodeVersion,
    });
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
    const repoRoot = path.resolve(options.repoRoot || REPO_ROOT);
    const migrated = loadDomainDirectoryPartPaths(directory, options);
    const resolvedDir = path.isAbsolute(directory)
        ? path.resolve(directory)
        : path.resolve(repoRoot, directory);
    const manifestPaths = loadManifestPartPaths(resolvedDir);
    if (migrated !== null) {
        const remainingPaths = manifestPaths !== null
            ? manifestPaths
            : loadRemainingUnmigratedDiskJsParts(
                resolvedDir,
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
    const partPaths = fs.readdirSync(resolvedDir)
        .filter((name) => name.endsWith('.js'))
        .sort()
        .map((name) => path.join(resolvedDir, name));
    if (partPaths.length === 0) {
        throw new Error(`no JavaScript parts found under ${resolvedDir}`);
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
        .map((partPath) => {
            const text = fs.readFileSync(partPath, 'utf8');
            if (!options.stripTypes || !isTypeScriptPath(partPath)) return text;
            // Slices executed by node:vm need JS with the original comments and
            // marker positions, even when esbuild is available in node_modules.
            return transpileTsWithNodeBuiltin(text, partPath, {
                format: 'esm', loader: 'ts',
                esbuildError: new Error('Reading typed source fragments requires node:module.stripTypeScriptTypes'),
            });
        })
        .join('\n');
    if (options.contractView === false) return source;
    // Match tests/static_app_parts.py for identifier-level assertions only.
    return source
        .replace(/\brequireBinding\(\s*I\s*,\s*(['"])([A-Za-z_$][\w$]*)\1\s*\)/g, '$2')
        .replace(/\bI\.([A-Za-z_$][\w$]*)\s*=\s*async function\s+\1\s*\(/g, 'async function $1(')
        .replace(/\bI\.([A-Za-z_$][\w$]*)\s*=\s*function\s+\1\s*\(/g, 'function $1(')
        .replace(/^(\s*)I\.([A-Za-z_$][\w$]*)\s*=/gm, '$1var $2 =')
        .replace(/\bI\./g, '');
}


// The VM and revision fixtures use the workspace source from the checkout
// under test, even when Node could resolve another checkout's npm symlinks.
function sharedSourcePath(specifier) {
    const match = /^@neko\/(shared-contracts|shared-yui-guide)(?:\/(.*))?$/s.exec(specifier);
    if (!match) return null;
    const [, workspace, subpath = 'index.ts'] = match;
    if (subpath.split(/[\\/]/).some(part => !part || part === '.' || part === '..')
        || path.win32.isAbsolute(subpath)) {
        throw new Error(`module import ${JSON.stringify(specifier)} escapes allowed root (frontend/${workspace})`);
    }
    return path.posix.join('frontend', workspace, subpath);
}


function resolveRelativeModuleFile(fromFile, specifier, repoRoot) {
    let basePath;
    let allowedRoot = repoRoot;
    const shared = sharedSourcePath(specifier);
    if (shared) {
        basePath = path.resolve(repoRoot, shared);
        allowedRoot = path.join(repoRoot, ...shared.split('/').slice(0, 2));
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
        if (path.extname(resolvedKey) === '.json') {
            const data = JSON.parse(fs.readFileSync(resolvedKey, 'utf8'));
            cache.set(resolvedKey, { exports: data });
            return data;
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


// Use the same module cache and the same WindowProxy as the VM under test.
// The host context is private to the app-shell bundle in production.
function chatHostContext(context, initial) {
    const sandbox = vm.isContext(context) ? context : vm.createContext(context);
    const host = runMigratedPartInContext('frontend/app-shell/src/chat-host/context.ts', sandbox);
    return host.getChatHostContext(vm.runInContext('window', sandbox), initial);
}

function initChatHostInContext(context) {
    const sandbox = vm.isContext(context) ? context : vm.createContext(context);
    const hostModule = (name) => runMigratedPartInContext(
        'frontend/app-shell/src/chat-host/' + name + '.ts', sandbox,
    );
    const parts = hostModule('index').initChatHostCoreDomain();
    hostModule('surface').initChatHostSurfaceDomain();
    hostModule('interactions').initChatHostFeaturesDomain();
    hostModule('resize-drag-and-api').initResizeDragAndApi();
    return parts;
}

module.exports = {
    chatHostContext,
    initChatHostInContext,
    domainSourcePaths,
    jsPartPaths,
    readJsParts,
    runJsPartsInNewContext,
    loadDomainSourcesManifest,
    resolveEsbuild,
    sharedSourcePath,
    supportsNodeTypeScriptTransform,
    transpileTsSource,
    resolveMigratedPartPath,
    readMigratedPartSource,
    runMigratedPartInContext,
};
