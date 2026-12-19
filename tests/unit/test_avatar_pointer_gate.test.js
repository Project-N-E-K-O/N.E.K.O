'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const PROJECT_ROOT = path.resolve(__dirname, '../..');
const ANCHOR_SOURCE = fs.readFileSync(
    path.join(PROJECT_ROOT, 'static/avatar/avatar-3d-ui-anchor.js'),
    'utf8'
);
const DRAG_SOURCE = fs.readFileSync(
    path.join(PROJECT_ROOT, 'static/avatar/avatar-ui-drag.js'),
    'utf8'
);
const INDEX_CSS = fs.readFileSync(
    path.join(PROJECT_ROOT, 'static/css/index.css'),
    'utf8'
);

// ---------------------------------------------------------------------------
// Minimal real-stylesheet CSS cascade evaluator for `pointer-events`
// Parses static/css/index.css plus injected <style> rules (e.g. avatar-ui-drag.js)
// so tests assert real computed `pointer-events` rather than synthetic clicks.
// ---------------------------------------------------------------------------

function stripCssComments(css) {
    return css.replace(/\/\*[\s\S]*?\*\//g, '');
}

function parsePointerEventsRules(cssText) {
    const cleaned = stripCssComments(cssText);
    const rules = [];
    let order = 0;

    function scanBlock(text) {
        let i = 0;
        while (i < text.length) {
            const openIdx = text.indexOf('{', i);
            if (openIdx === -1) break;
            const header = text.slice(i, openIdx).trim();
            let depth = 1;
            let j = openIdx + 1;
            while (j < text.length && depth > 0) {
                if (text[j] === '{') depth++;
                else if (text[j] === '}') depth--;
                j++;
            }
            const body = text.slice(openIdx + 1, j - 1);
            i = j;

            if (!header) continue;
            if (header.startsWith('@media') || header.startsWith('@supports')) {
                // Skip narrow-screen media overrides; evaluate default desktop stylesheet rules.
                continue;
            }
            if (header.startsWith('@')) continue;

            const decls = body.split(';');
            for (const rawDecl of decls) {
                const colonIdx = rawDecl.indexOf(':');
                if (colonIdx === -1) continue;
                const prop = rawDecl.slice(0, colonIdx).trim().toLowerCase();
                if (prop !== 'pointer-events') continue;
                let val = rawDecl.slice(colonIdx + 1).trim();
                const important = /!important\s*$/i.test(val);
                if (important) {
                    val = val.replace(/!important\s*$/i, '').trim();
                }
                const selectors = header.split(',').map((s) => s.trim()).filter(Boolean);
                for (const selector of selectors) {
                    rules.push({
                        selector,
                        value: val.toLowerCase(),
                        important,
                        specificity: computeSpecificity(selector),
                        order: order++
                    });
                }
            }
        }
    }

    scanBlock(cleaned);
    return rules;
}

function computeSpecificity(selector) {
    const parts = selector.trim().split(/\s+/).filter((t) => t && t !== '>');
    let a = 0;
    let b = 0;
    let c = 0;
    for (const part of parts) {
        if (part === '*') continue;
        // Strip :not(...) wrapper and count inner tokens simply
        const normalized = part.replace(/:not\(([^)]+)\)/g, ' $1');
        const idMatches = normalized.match(/#[a-zA-Z0-9_-]+/g);
        if (idMatches) a += idMatches.length;
        const attrMatches = normalized.match(/\[[^\]]+\]/g);
        if (attrMatches) b += attrMatches.length;
        const withoutAttrs = normalized.replace(/\[[^\]]+\]/g, '');
        const classMatches = withoutAttrs.match(/\.[a-zA-Z0-9_-]+/g);
        if (classMatches) b += classMatches.length;
        const pseudoMatches = withoutAttrs.match(/:[a-zA-Z0-9_-]+/g);
        if (pseudoMatches) b += pseudoMatches.length;
        const tagMatch = withoutAttrs.match(/^[a-zA-Z][a-zA-Z0-9-]*/);
        if (tagMatch) c += 1;
    }
    return a * 10000 + b * 100 + c;
}

function matchesCompound(el, compound) {
    if (!el) return false;
    let rest = compound.trim();
    if (!rest || rest === '*') return true;

    // Handle :not(...)
    const notMatches = [];
    rest = rest.replace(/:not\(([^)]+)\)/g, (_, inner) => {
        notMatches.push(inner.trim());
        return '';
    });
    for (const neg of notMatches) {
        if (matchesCompound(el, neg)) return false;
    }

    // Handle attribute selectors [attr], [attr="v"], [attr^="v"], [attr$="v"]
    const attrRegex = /\[([a-zA-Z0-9_-]+)(?:([\^$*]?=)["']?([^"'\]]*)["']?)?\]/g;
    let m;
    while ((m = attrRegex.exec(rest)) !== null) {
        const [, attrName, op, expected] = m;
        const actual = el.getAttribute(attrName);
        if (op === undefined) {
            if (actual === null) return false;
        } else if (op === '=') {
            if (actual !== expected) return false;
        } else if (op === '^=') {
            if (actual === null || !actual.startsWith(expected)) return false;
        } else if (op === '$=') {
            if (actual === null || !actual.endsWith(expected)) return false;
        } else if (op === '*=') {
            if (actual === null || !actual.includes(expected)) return false;
        }
    }
    rest = rest.replace(attrRegex, '');

    // Ignore pseudo-classes like :hover/:focus-visible for static baseline check
    if (/:(?:hover|active|focus|focus-visible|disabled)/.test(rest)) {
        return false;
    }

    const tagMatch = rest.match(/^([a-zA-Z][a-zA-Z0-9-]*)/);
    if (tagMatch) {
        if (el.tagName.toLowerCase() !== tagMatch[1].toLowerCase()) return false;
        rest = rest.slice(tagMatch[1].length);
    }

    const idMatches = rest.match(/#([a-zA-Z0-9_-]+)/g) || [];
    for (const token of idMatches) {
        if (el.id !== token.slice(1)) return false;
    }

    const classMatches = rest.match(/\.([a-zA-Z0-9_-]+)/g) || [];
    for (const token of classMatches) {
        if (!el.classList.contains(token.slice(1))) return false;
    }

    return true;
}

function matchesSelector(el, selector) {
    // Support descendant (' ') and direct child ('>') combinators
    const tokens = [];
    const regex = /\s*(>)\s*|\s+/g;
    let lastIdx = 0;
    let match;
    const trimmed = selector.trim();
    while ((match = regex.exec(trimmed)) !== null) {
        const part = trimmed.slice(lastIdx, match.index).trim();
        if (part) tokens.push({ type: 'compound', value: part });
        tokens.push({ type: 'comb', value: match[1] ? '>' : ' ' });
        lastIdx = regex.lastIndex;
    }
    const tail = trimmed.slice(lastIdx).trim();
    if (tail) tokens.push({ type: 'compound', value: tail });
    if (tokens.length === 0) return false;

    let idx = tokens.length - 1;
    if (!matchesCompound(el, tokens[idx].value)) return false;
    idx--;

    let current = el;
    while (idx >= 0) {
        const comb = tokens[idx].value;
        idx--;
        const targetCompound = tokens[idx].value;
        idx--;

        if (comb === '>') {
            current = current.parentElement;
            if (!current || !matchesCompound(current, targetCompound)) return false;
        } else {
            let anc = current.parentElement;
            let matched = false;
            while (anc) {
                if (matchesCompound(anc, targetCompound)) {
                    current = anc;
                    matched = true;
                    break;
                }
                anc = anc.parentElement;
            }
            if (!matched) return false;
        }
    }
    return true;
}

function createFakeStyle(onWrite) {
    const props = new Map();
    const priorities = new Map();

    const styleApi = {
        setProperty(name, value, priority) {
            const key = String(name).toLowerCase();
            const val = String(value);
            const prio = priority === 'important' ? 'important' : '';
            if (onWrite) onWrite(key, val, prio);
            if (!val) {
                props.delete(key);
                priorities.delete(key);
            } else {
                props.set(key, val);
                if (prio) priorities.set(key, prio);
                else priorities.delete(key);
            }
        },
        getPropertyValue(name) {
            return props.get(String(name).toLowerCase()) || '';
        },
        getPropertyPriority(name) {
            return priorities.get(String(name).toLowerCase()) || '';
        },
        removeProperty(name) {
            const key = String(name).toLowerCase();
            const prev = props.get(key) || '';
            if (onWrite) onWrite(key, '', '');
            props.delete(key);
            priorities.delete(key);
            return prev;
        }
    };

    const camelToKebab = (prop) => prop.replace(/[A-Z]/g, (ch) => '-' + ch.toLowerCase());

    return new Proxy(styleApi, {
        get(target, prop) {
            if (prop in target) return target[prop];
            if (typeof prop === 'symbol') return undefined;
            return props.get(camelToKebab(prop)) || '';
        },
        set(target, prop, value) {
            if (typeof prop === 'symbol') return true;
            const key = camelToKebab(prop);
            const strVal = value === undefined || value === null ? '' : String(value);
            if (onWrite) onWrite(key, strVal, '');
            if (strVal === '') {
                props.delete(key);
                priorities.delete(key);
            } else {
                props.set(key, strVal);
                priorities.delete(key);
            }
            return true;
        }
    });
}

function createFakeElement(tagName, { id = '', className = '', attrs = {}, onStyleWrite = null, rect = null } = {}) {
    const attrMap = new Map();
    const classSet = new Set(String(className || '').split(/\s+/).filter(Boolean));
    const children = [];

    if (id) attrMap.set('id', id);
    for (const [k, v] of Object.entries(attrs)) {
        attrMap.set(k, String(v));
    }

    const el = {
        tagName: String(tagName || 'DIV').toUpperCase(),
        parentElement: null,
        children,
        isConnected: true,
        dataset: {},
        style: createFakeStyle(onStyleWrite),
        get id() {
            return attrMap.get('id') || '';
        },
        set id(v) {
            if (v) attrMap.set('id', String(v));
            else attrMap.delete('id');
        },
        get className() {
            return Array.from(classSet).join(' ');
        },
        set className(v) {
            classSet.clear();
            for (const token of String(v || '').split(/\s+/).filter(Boolean)) {
                classSet.add(token);
            }
        },
        classList: {
            add(...tokens) { tokens.forEach((t) => classSet.add(t)); },
            remove(...tokens) { tokens.forEach((t) => classSet.delete(t)); },
            contains(token) { return classSet.has(token); },
            toggle(token, force) {
                if (force === undefined) {
                    if (classSet.has(token)) { classSet.delete(token); return false; }
                    classSet.add(token); return true;
                }
                if (force) { classSet.add(token); return true; }
                classSet.delete(token); return false;
            }
        },
        getAttribute(name) {
            if (name === 'class') return el.className;
            return attrMap.has(name) ? attrMap.get(name) : null;
        },
        setAttribute(name, value) {
            if (name === 'class') { el.className = value; return; }
            attrMap.set(name, String(value));
        },
        removeAttribute(name) {
            if (name === 'class') { classSet.clear(); return; }
            attrMap.delete(name);
        },
        hasAttribute(name) {
            if (name === 'class') return classSet.size > 0;
            return attrMap.has(name);
        },
        appendChild(child) {
            child.parentElement = el;
            children.push(child);
            return child;
        },
        remove() {
            if (el.parentElement && Array.isArray(el.parentElement.children)) {
                const idx = el.parentElement.children.indexOf(el);
                if (idx >= 0) el.parentElement.children.splice(idx, 1);
                el.parentElement = null;
            }
        },
        addEventListener() {},
        removeEventListener() {},
        querySelector() { return null; },
        querySelectorAll() { return []; },
        getBoundingClientRect() {
            if (typeof rect === 'function') return rect();
            return rect || { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 };
        }
    };
    return el;
}

function computePointerEvents(el, ruleList) {
    let cur = el;
    while (cur) {
        let best = null;
        // 1. Stylesheet rules matching `cur`
        for (const rule of ruleList) {
            if (!matchesSelector(cur, rule.selector)) continue;
            const candidate = {
                important: rule.important ? 1 : 0,
                inline: 0,
                specificity: rule.specificity,
                order: rule.order,
                value: rule.value
            };
            if (!best || compareCandidates(candidate, best) > 0) {
                best = candidate;
            }
        }
        // 2. Inline style on `cur`
        const inlineVal = cur.style.getPropertyValue('pointer-events');
        if (inlineVal) {
            const inlinePrio = cur.style.getPropertyPriority('pointer-events') === 'important' ? 1 : 0;
            const candidate = {
                important: inlinePrio,
                inline: 1,
                specificity: 0,
                order: Number.MAX_SAFE_INTEGER,
                value: inlineVal.toLowerCase()
            };
            if (!best || compareCandidates(candidate, best) > 0) {
                best = candidate;
            }
        }
        if (best && best.value !== 'inherit') {
            return best.value;
        }
        cur = cur.parentElement;
    }
    return 'auto';
}

function compareCandidates(a, b) {
    if (a.important !== b.important) return a.important - b.important;
    if (a.inline !== b.inline) return a.inline - b.inline;
    if (a.specificity !== b.specificity) return a.specificity - b.specificity;
    return a.order - b.order;
}

function createGateSandbox({ loadDrag = false } = {}) {
    const html = createFakeElement('html');
    const head = createFakeElement('head');
    const body = createFakeElement('body');
    html.appendChild(head);
    html.appendChild(body);

    const injectedStyles = [];
    const byId = new Map();

    const document = {
        documentElement: html,
        head,
        body,
        createElement(tag) {
            const el = createFakeElement(tag);
            if (tag.toLowerCase() === 'style') {
                el.textContent = '';
            }
            return el;
        },
        getElementById(id) {
            return byId.get(id) || null;
        },
        querySelectorAll() {
            return [];
        }
    };
    const origHeadAppend = head.appendChild.bind(head);
    head.appendChild = (node) => {
        origHeadAppend(node);
        if (node.id) byId.set(node.id, node);
        if (node.tagName === 'STYLE') injectedStyles.push(node);
        return node;
    };

    const windowObj = {
        document,
        innerWidth: 1280,
        innerHeight: 720,
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent() {}
    };
    windowObj.window = windowObj;

    const ctx = vm.createContext({
        window: windowObj,
        document,
        console,
        Live2DManager: function Live2DManager() {},
        performance: { now: () => 0 },
        setTimeout,
        clearTimeout,
        requestAnimationFrame: () => 1,
        cancelAnimationFrame: () => {}
    });

    vm.runInContext(ANCHOR_SOURCE, ctx, { filename: 'avatar-3d-ui-anchor.js' });
    if (loadDrag) {
        vm.runInContext(DRAG_SOURCE, ctx, { filename: 'avatar-ui-drag.js' });
    }

    const getRules = () => {
        const extraCss = injectedStyles.map((s) => s.textContent || '').join('\n');
        return parsePointerEventsRules(INDEX_CSS + '\n' + extraCss);
    };

    return { window: windowObj, ctx, document, html, head, body, getRules, byId };
}

// ===========================================================================
// Suite 1: NekoPointerGate + Real CSS Cascade
// ===========================================================================

test('avatar runtimes do not introduce new inline pointer overrides', () => {
    // Existing locks and preview controls can be retired independently. Only their
    // exact statements are exempt, so a new writer cannot use another file’s quota.
    const legacy = new Map([
        ['avatar/avatar-3d-ui-anchor.js', [
            ["el.style.setProperty('pointer-events', 'auto', '');", 1],
        ]],
        ['avatar/avatar-popup-common.js', [
            ["panel.style.pointerEvents = 'none';", 1],
        ]],
        ['avatar/avatar-ui-menu.js', [
            ["control.input.style.pointerEvents = 'none';", 2],
        ]],
        ['avatar/avatar-ui-popup.js', [
            ["if (element.style) element.style.pointerEvents = 'none';", 1],
            ["modeClickArea.style.pointerEvents = isEnabled ? 'auto' : 'none';", 1],
        ]],
        ['live2d/live2d-core.js', [
            ["container.style.pointerEvents = locked ? 'none' : 'auto';", 1],
        ]],
        ['live2d/live2d-init.js', [
            ["live2dCanvasForPngtuber.style.pointerEvents = 'none';", 1],
            ["canvas.style.pointerEvents = 'none';", 1],
            ["canvas.style.pointerEvents = '';", 1],
        ]],
        ['live2d/live2d-interaction.js', [
            ["canvas.style.pointerEvents = 'none';", 1],
            ["if (canvas.style.pointerEvents === 'none') canvas.style.pointerEvents = snapshot.pointerEvents || '';", 1],
            ["if (edgeCanvas.style.pointerEvents === 'none') edgeCanvas.style.pointerEvents = this._edgePeekInputSnapshot.pointerEvents || '';", 1],
        ]],
        ['live2d/live2d-ui-buttons.js', [
            ["element.style.setProperty('pointer-events', 'none', 'important');", 1],
            ["container.style.pointerEvents = 'auto';", 4],
            ["container.style.pointerEvents = this.isLocked ? 'none' : 'auto';", 2],
        ]],
        ['mmd/mmd-core.js', [
            ["container.style.setProperty('pointer-events', 'auto');", 1],
            ["canvas.style.setProperty('pointer-events', 'auto');", 1],
        ]],
        ['mmd/mmd-init.js', [
            ["mmdCanvas.style.pointerEvents = 'none';", 1],
            ["mmdCanvas.style.pointerEvents = 'auto';", 1],
        ]],
        ['pngtuber-core.js', [
            ["this.container.style.pointerEvents = modelManagerPage ? 'auto' : 'none';", 1],
            ["this.image.style.pointerEvents = pointerEvents;", 2],
            ["this.image.style.pointerEvents = this.isLocked ? 'none' : 'auto';", 2],
            ["if (this.image) this.image.style.pointerEvents = 'auto';", 1],
            ["if (lockIcon.style) lockIcon.style.pointerEvents = 'none';", 1],
            ["this.container.style.pointerEvents = isModelManagerPage() ? 'auto' : 'none';", 1],
        ]],
        ['vrm/vrm-core.js', [
            ["this.manager.container.style.setProperty('pointer-events', 'auto');", 1],
            ["canvas.style.setProperty('pointer-events', 'auto');", 1],
        ]],
    ]);
    const root = path.join(PROJECT_ROOT, 'static');
    const files = ['pngtuber-core.js'];
    for (const dir of ['live2d', 'vrm', 'mmd', 'avatar']) {
        for (const file of fs.readdirSync(path.join(root, dir), { recursive: true })) {
            if (file.endsWith('.js')) files.push(dir + '/' + file.replaceAll('\\', '/'));
        }
    }
    for (const file of files) {
        const remaining = new Map(legacy.get(file) || []);
        const source = fs.readFileSync(path.join(root, file), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
        const writes = /\bstyle\s*(?:\.\s*pointerEvents|\[\s*['"]pointerEvents['"]\s*\])\s*=(?!=)|\bstyle\s*\.\s*setProperty\s*\(\s*['"]pointer-events['"]/g;
        for (const match of source.matchAll(writes)) {
            const start = source.lastIndexOf('\n', match.index) + 1;
            const end = source.indexOf('\n', match.index);
            const statement = source.slice(start, end === -1 ? undefined : end).trim();
            if (statement.startsWith('//')) continue;
            const count = remaining.get(statement) || 0;
            assert.ok(count > 0, file + ' must use NekoPointerGate or CSS: ' + statement);
            remaining.set(statement, count - 1);
        }
    }
});

for (const kind of ['vrm', 'mmd']) {
    test(kind + ' scene setup leaves the main avatar container click-through and respects preview hosts', async () => {
        const { window: win, body, byId, ctx, getRules } = createGateSandbox();
        const container = createFakeElement('div', { id: kind + '-container' });
        const canvas = createFakeElement('canvas', { id: kind + '-canvas' });
        body.appendChild(container);
        container.appendChild(canvas);
        byId.set(container.id, container);
        byId.set(canvas.id, canvas);
        const file = path.join(PROJECT_ROOT, 'static', kind, kind + '-core.js');
        vm.runInContext(fs.readFileSync(file, 'utf8'), ctx, { filename: file });
        // Both cores set up the host before allocating any scene or WebGL resources.
        const stop = new Error('stop before scene allocation');
        win.THREE = {
            WebGLRenderer: class {}, Scene: class {}, PerspectiveCamera: class {},
            Clock: class { constructor() { throw stop; } },
            PCFSoftShadowMap: 1, SRGBColorSpace: 'srgb',
        };
        const core = Object.create(win[kind.toUpperCase() + 'Core'].prototype);
        core.manager = {};
        const init = (options = {}) => assert.rejects(
            kind === 'vrm' ? core.init(canvas.id, container.id, null, options)
                : core.init(canvas.id, container.id, options),
            error => error === stop,
        );
        container.style.pointerEvents = 'none';
        await init({ embed: true });
        assert.equal(container.style.pointerEvents, 'none', 'the embed owner keeps control');
        await init();
        assert.equal(container.style.pointerEvents, 'auto', 'standalone previews retain their input');

        container.setAttribute('data-neko-avatar-passthrough', '');
        await init();
        assert.equal(container.style.pointerEvents, '', 'release stale preview styles on the main surface');
        assert.equal(computePointerEvents(container, getRules()), 'none');
        canvas.style.pointerEvents = 'auto';
        win.NekoPointerGate.blockElement(canvas, 'tutorial');
        assert.equal(computePointerEvents(canvas, getRules()), 'none');
        win.NekoPointerGate.unblockElement(canvas, 'tutorial');
        assert.equal(computePointerEvents(canvas, getRules()), 'auto');
        assert.equal(computePointerEvents(container, getRules()), 'none');
    });
}

test('VRM recovery releases old inline suppression without lifting tutorial or goodbye blocks', () => {
    const { body, window: { NekoPointerGate: gate }, getRules } = createGateSandbox();
    const canvas = createFakeElement('canvas', { id: 'vrm-canvas' });
    body.appendChild(canvas);
    const source = fs.readFileSync(path.join(PROJECT_ROOT, 'static/vrm/vrm-init.js'), 'utf8');
    const unlock = source.slice(source.indexOf('function restoreVrmCanvasInput('), source.indexOf('const restoreVrmFloatingButtonsIfNeeded'));
    const window = { vrmManager: { canvas, interaction: { setLocked() {} } } };
    vm.runInNewContext(unlock, { window });
    canvas.style.pointerEvents = 'none';
    gate.blockElement(canvas, 'tutorial');
    gate.blockElement(canvas, 'goodbye');
    window.forceUnlockVRM();
    assert.equal(canvas.style.getPropertyValue('pointer-events'), '');
    assert.equal(computePointerEvents(canvas, getRules()), 'none');
    gate.unblockElement(canvas, 'tutorial');
    assert.equal(computePointerEvents(canvas, getRules()), 'none');
    gate.unblockElement(canvas, 'goodbye');
    assert.equal(computePointerEvents(canvas, getRules()), 'auto');
});

test('NekoPointerGate: real CSS cascade keeps desktop floor none and controls auto without inline styles', () => {
    const { body, getRules } = createGateSandbox({ loadDrag: true });
    const rules = getRules();

    // Floor: html, body { pointer-events: none; }
    assert.equal(computePointerEvents(body, rules), 'none');

    // Static interactive controls resolve to `auto` with zero inline pointer-events
    const controls = [
        createFakeElement('div', { id: 'live2d-lock-icon' }),
        createFakeElement('div', { id: 'vrm-lock-icon' }),
        createFakeElement('div', { id: 'mmd-lock-icon' }),
        createFakeElement('div', { id: 'pngtuber-lock-icon' }),
        createFakeElement('button', { className: 'live2d-trigger-btn' }),
        createFakeElement('button', { className: 'vrm-trigger-btn' }),
        createFakeElement('button', { className: 'mmd-trigger-btn' }),
        createFakeElement('button', { className: 'pngtuber-trigger-btn' }),
        createFakeElement('div', { id: 'vrm-popup-settings', className: 'vrm-popup' }),
        createFakeElement('div', { id: 'mmd-popup-settings', className: 'mmd-popup' }),
        createFakeElement('div', { id: 'pngtuber-popup-settings', className: 'pngtuber-popup' }),
        createFakeElement('div', { attrs: { 'data-neko-sidepanel': 'true' } }),
        createFakeElement('div', { attrs: { 'data-neko-interactive': 'true' } }),
        createFakeElement('div', { id: 'vrm-floating-buttons' }),
        createFakeElement('div', { id: 'mmd-floating-buttons' })
    ];

    for (const el of controls) {
        body.appendChild(el);
        assert.equal(el.style.getPropertyValue('pointer-events'), '', 'no inline pointer-events needed');
        assert.equal(
            computePointerEvents(el, rules),
            'auto',
            `static control ${el.id || el.className} must compute to pointer-events: auto`
        );
    }
});

test('NekoPointerGate: overlapping multi-source element & scope blocks stay none until the very last source releases', () => {
    const { window: win, body, getRules } = createGateSandbox({ loadDrag: true });
    const gate = win.NekoPointerGate;
    const drag = win.DragHelpers;
    const rules = getRules();

    const lockIcon = createFakeElement('div', { id: 'vrm-lock-icon' });
    const innerBtn = createFakeElement('button', { className: 'vrm-trigger-btn' });
    lockIcon.appendChild(innerBtn);
    body.appendChild(lockIcon);

    assert.equal(computePointerEvents(lockIcon, rules), 'auto');
    assert.equal(computePointerEvents(innerBtn, rules), 'auto');

    // Phase A: element-level tokens ALONE (no body scope active) must block via
    // [data-neko-pe-blocked="true"] and descendant rule [data-neko-pe-blocked="true"] *
    gate.blockElement(lockIcon, 'yui-guide-preparing');
    gate.blockElement(lockIcon, 'overlap');
    gate.blockElement(lockIcon, 'goodbye');
    assert.deepEqual(Array.from(gate.getElementBlockReasons(lockIcon)), ['goodbye', 'overlap', 'yui-guide-preparing']);
    assert.equal(computePointerEvents(lockIcon, rules), 'none');
    assert.equal(computePointerEvents(innerBtn, rules), 'none');

    // Phase B: layer 2 page-level drag scope reasons on top
    drag.disableButtonPointerEvents('drag-a');
    drag.disableButtonPointerEvents('drag-b');
    assert.deepEqual(Array.from(gate.getScopeReasons('neko-model-dragging')), ['drag-a', 'drag-b']);

    // Interleaved release 1: overlap clears, still blocked by goodbye + yui-guide-preparing + drag
    gate.unblockElement(lockIcon, 'overlap');
    assert.equal(lockIcon.getAttribute('data-neko-pe-blocked'), 'true');
    assert.equal(computePointerEvents(lockIcon, rules), 'none');

    // Interleaved release 2: drag-a and drag-b BOTH release -> body.neko-model-dragging removed,
    // yet remaining element tokens (goodbye + yui-guide-preparing) STILL keep computed style `none`!
    drag.restoreButtonPointerEvents('drag-a');
    assert.equal(body.classList.contains('neko-model-dragging'), true);
    drag.restoreButtonPointerEvents('drag-b');
    assert.equal(body.classList.contains('neko-model-dragging'), false);
    assert.equal(computePointerEvents(lockIcon, rules), 'none');
    assert.equal(computePointerEvents(innerBtn, rules), 'none');

    // Interleaved release 3: yui-guide-preparing clears, goodbye still holds element block
    gate.unblockElement(lockIcon, 'yui-guide-preparing');
    assert.equal(lockIcon.getAttribute('data-neko-pe-blocked'), 'true');
    assert.equal(computePointerEvents(lockIcon, rules), 'none');

    // Interleaved release 4: re-acquire drag-c, clear final element token `goodbye` ->
    // element attributes vanish, yet body.neko-model-dragging (drag-c) still blocks via stylesheet
    drag.disableButtonPointerEvents('drag-c');
    gate.unblockElement(lockIcon, 'goodbye');
    assert.equal(lockIcon.hasAttribute('data-neko-pe-blocked'), false);
    assert.equal(lockIcon.hasAttribute('data-neko-pe-reasons'), false);
    assert.equal(computePointerEvents(lockIcon, rules), 'none');

    // Interleaved release 5: final drag-c releases -> computes cleanly back to `auto`
    drag.restoreButtonPointerEvents('drag-c');
    assert.equal(body.classList.contains('neko-model-dragging'), false);
    assert.equal(computePointerEvents(lockIcon, rules), 'auto');
    assert.equal(computePointerEvents(innerBtn, rules), 'auto');

    // Regression check: removeProperty('pointer-events') CANNOT drop back to html,body none
    lockIcon.style.removeProperty('pointer-events');
    assert.equal(computePointerEvents(lockIcon, rules), 'auto');
});

test('NekoPointerGate: scope idempotency and legacy inline none self-heal only after last token clears', () => {
    const { window: win, body, getRules } = createGateSandbox({ loadDrag: true });
    const gate = win.NekoPointerGate;
    const rules = getRules();

    // Repeated acquireScope with identical reason is idempotent
    gate.acquireScope('neko-live2d-peek', 'peek');
    gate.acquireScope('neko-live2d-peek', 'peek');
    assert.deepEqual(Array.from(gate.getScopeReasons('neko-live2d-peek')), ['peek']);
    gate.releaseScope('neko-live2d-peek', 'peek');
    assert.equal(body.classList.contains('neko-live2d-peek'), false);

    // Legacy inline pointer-events: none (e.g. from untouched avatar-popup-common.js)
    const sidePanel = createFakeElement('div', { attrs: { 'data-neko-sidepanel': 'true' } });
    body.appendChild(sidePanel);
    sidePanel.style.pointerEvents = 'none';
    gate.blockElement(sidePanel, 'sidepanel-hidden');
    gate.blockElement(sidePanel, 'sidepanel-guard');

    // Releasing only one reason must NOT clear legacy inline none yet
    gate.unblockElement(sidePanel, 'sidepanel-hidden', { clearLegacyInlineNone: true });
    assert.equal(sidePanel.style.getPropertyValue('pointer-events'), 'none');
    assert.equal(computePointerEvents(sidePanel, rules), 'none');

    // Releasing the final reason clears legacy inline none and restores static CSS `auto`
    gate.unblockElement(sidePanel, 'sidepanel-guard', { clearLegacyInlineNone: true });
    assert.equal(sidePanel.style.getPropertyValue('pointer-events'), '');
    assert.equal(computePointerEvents(sidePanel, rules), 'auto');
});

test('NekoPointerGate: CSS cascade overrides inline auto and downgrades residual auto !important without losing auto on release', () => {
    const { window: win, body, getRules } = createGateSandbox({ loadDrag: true });
    const gate = win.NekoPointerGate;
    const rules = getRules();

    // Case A: normal inline pointer-events: auto (canvases/containers)
    const vrmCanvas = createFakeElement('canvas', { id: 'vrm-canvas' });
    body.appendChild(vrmCanvas);
    vrmCanvas.style.setProperty('pointer-events', 'auto');
    assert.equal(computePointerEvents(vrmCanvas, rules), 'auto');

    gate.blockElement(vrmCanvas, 'goodbye');
    assert.equal(computePointerEvents(vrmCanvas, rules), 'none');
    gate.unblockElement(vrmCanvas, 'goodbye', { clearLegacyInlineNone: true });
    assert.equal(vrmCanvas.style.getPropertyValue('pointer-events'), 'auto');
    assert.equal(computePointerEvents(vrmCanvas, rules), 'auto');

    // Case B: defensive downgrade of residual inline pointer-events: auto !important
    const legacyCanvas = createFakeElement('canvas', { id: 'mmd-canvas' });
    body.appendChild(legacyCanvas);
    legacyCanvas.style.setProperty('pointer-events', 'auto', 'important');
    assert.equal(legacyCanvas.style.getPropertyPriority('pointer-events'), 'important');

    gate.blockElement(legacyCanvas, 'goodbye');
    assert.equal(legacyCanvas.style.getPropertyValue('pointer-events'), 'auto');
    assert.equal(legacyCanvas.style.getPropertyPriority('pointer-events'), '');
    assert.equal(computePointerEvents(legacyCanvas, rules), 'none');

    gate.unblockElement(legacyCanvas, 'goodbye', { clearLegacyInlineNone: true });
    assert.equal(legacyCanvas.style.getPropertyValue('pointer-events'), 'auto');
    assert.equal(computePointerEvents(legacyCanvas, rules), 'auto');

    // Static guard: migrated avatar/tutorial callers must not pin inline auto !important
    const { readMigratedPartSource } = require(path.join(PROJECT_ROOT, 'static/app-part-test-utils.cjs'));
    const checkedFiles = [
        'static/app/app-ui/model-display.js',
        'static/vrm/vrm-core.js',
        'static/mmd/mmd-core.js',
        'static/tutorial/core/universal-manager.js',
        'static/tutorial/yui-guide/director/avatar-rounds.js'
    ];
    for (const rel of checkedFiles) {
        const src = rel.startsWith('static/app/app-ui/')
            ? readMigratedPartSource(rel, { repoRoot: PROJECT_ROOT })
            : fs.readFileSync(path.join(PROJECT_ROOT, rel), 'utf8');
        assert.equal(
            /\.style\.setProperty\(\s*['"]pointer-events['"]\s*,\s*['"]auto['"]\s*,\s*['"]important['"]\s*\)/.test(src),
            false,
            `${rel} must not pin inline pointer-events: auto !important`
        );
    }
});

// ===========================================================================
// Suite 2: NekoAvatar3DUIAnchor (VRM & MMD Symmetric Dirty-Flag Controller)
// ===========================================================================

function createAnchorHarness({
    prefix = 'vrm',
    enableHoverFade = false,
    useFramePacing = true,
    backendIdleTick = false,
    backendIdleFps = 20,
    initialBounds = { left: 400, right: 600, top: 120, bottom: 520 },
    overlayVisible = false,
    lockOverlapped = false
} = {}) {
    let nowValue = 1000;
    const counts = {
        canvasBcr: 0,
        lockBcr: 0,
        modelBounds: 0,
        computedStyle: 0,
        styleWrites: 0,
        raf: 0,
        pacedFrames: 0,
        timeouts: 0
    };

    const windowListeners = new Map();
    const documentListeners = new Map();
    const vvListeners = new Map();
    let rafIdSeq = 10;
    const pendingRaf = new Map();
    let pacedSeq = 100;
    const pendingPaced = new Map();
    let timerSeq = 1000;
    const pendingTimers = new Map();

    const body = createFakeElement('body');
    const canvasEl = createFakeElement('canvas', {
        rect: () => {
            counts.canvasBcr++;
            return { left: 0, top: 0, right: 1280, bottom: 720, width: 1280, height: 720 };
        }
    });
    const buttonsContainer = createFakeElement('div', {
        id: `${prefix}-floating-buttons`,
        onStyleWrite: () => { counts.styleWrites++; }
    });
    buttonsContainer._nkToolbarSize = { width: 70, height: 228 };
    buttonsContainer.offsetWidth = 70;
    buttonsContainer.offsetHeight = 228;
    const resizeObservers = [];
    class MockResizeObserver {
        constructor(cb) {
            this._cb = cb;
            this.targets = new Set();
            this.disconnected = false;
            resizeObservers.push(this);
        }
        observe(target) {
            this.targets.add(target);
        }
        disconnect() {
            this.disconnected = true;
            this.targets.clear();
        }
        trigger(entries) {
            if (this.disconnected) return;
            this._cb(entries || []);
        }
    }
    const fadeContainer = createFakeElement('div', {
        id: `${prefix}-container`,
        onStyleWrite: () => { counts.styleWrites++; }
    });
    const state = {
        bounds: { ...initialBounds },
        overlayVisible,
        lockOverlapped,
        locked: true,
        isMobile: false,
        lockRect: { left: 520, top: 380, right: 552, bottom: 412, width: 32, height: 32 },
        mousePos: { x: 500, y: 300 },
        mouseTs: Date.now(),
        hovered: false,
        nearModel: false,
        suppressed: false,
        metrics: null
    };
    const lockIcon = createFakeElement('div', {
        id: `${prefix}-lock-icon`,
        onStyleWrite: () => { counts.styleWrites++; },
        rect: () => {
            counts.lockBcr++;
            return { ...state.lockRect };
        }
    });
    body.appendChild(buttonsContainer);
    body.appendChild(fadeContainer);
    body.appendChild(lockIcon);

    const byId = new Map([
        [buttonsContainer.id, buttonsContainer],
        [fadeContainer.id, fadeContainer],
        [lockIcon.id, lockIcon]
    ]);

    const addListenerTo = (map, evt, fn) => {
        if (!map.has(evt)) map.set(evt, new Set());
        map.get(evt).add(fn);
    };
    const removeListenerFrom = (map, evt, fn) => {
        const s = map.get(evt);
        if (s) s.delete(fn);
    };
    const emitTo = (map, evt, payload = {}) => {
        const s = map.get(evt);
        if (!s) return;
        for (const fn of Array.from(s)) fn(payload);
    };

    const visualViewport = {
        addEventListener: (e, fn) => addListenerTo(vvListeners, e, fn),
        removeEventListener: (e, fn) => removeListenerFrom(vvListeners, e, fn)
    };

    const windowObj = {
        innerWidth: 1280,
        innerHeight: 720,
        visualViewport,
        isMobileWidth: () => state.isMobile,
        isNekoYuiGuideFloatingToolbarSuppressed: () => state.suppressed,
        AvatarPopupUI: {
            hasVisibleOverlay: () => state.overlayVisible,
            isRectOverlappedByVisibleOverlay: () => state.lockOverlapped,
            resolveToolbarHeight: (el, est) => {
                if (el && el.offsetWidth > 0 && el.offsetHeight > 0) {
                    el._nkToolbarSize = { width: el.offsetWidth, height: el.offsetHeight };
                }
                return (el && el._nkToolbarSize && el._nkToolbarSize.height) || est;
            },
            getToolbarScale: () => 1,
            resolveToolbarLeft: (_el, box) => box.right + 12,
            getToolbarLockReserve: () => 40,
            resolveLockIconPosition: () => {
                if (buttonsContainer.offsetWidth > 0 && buttonsContainer.offsetHeight > 0) {
                    buttonsContainer._nkToolbarSize = {
                        width: buttonsContainer.offsetWidth,
                        height: buttonsContainer.offsetHeight
                    };
                }
                const h = (buttonsContainer._nkToolbarSize && buttonsContainer._nkToolbarSize.height) || 0;
                const hostTop = Number.parseFloat(buttonsContainer.style.top);
                if (h > 0 && Number.isFinite(hostTop)) {
                    return { left: state.bounds.right + 12, top: hostTop + h + 8 };
                }
                return { left: state.bounds.right + 12, top: state.bounds.bottom - 40 };
            }
        },
        getComputedStyle: () => {
            counts.computedStyle++;
            return { display: 'flex', visibility: 'visible', opacity: '1' };
        },
        addEventListener: (e, fn) => addListenerTo(windowListeners, e, fn),
        removeEventListener: (e, fn) => removeListenerFrom(windowListeners, e, fn),
        dispatchEvent(evt) {
            emitTo(windowListeners, evt.type || evt, evt);
        }
    };
    if (useFramePacing) {
        windowObj.nekoFramePacing = {
            currentTimerTickFps: () => (backendIdleTick ? backendIdleFps : null),
            requestPacedFrame(cb) {
                counts.pacedFrames++;
                const id = pacedSeq++;
                pendingPaced.set(id, cb);
                return () => { pendingPaced.delete(id); };
            }
        };
    }
    windowObj.window = windowObj;

    const document = {
        body,
        hidden: false,
        getElementById: (id) => byId.get(id) || null,
        querySelectorAll: () => [],
        addEventListener: (e, fn) => addListenerTo(documentListeners, e, fn),
        removeEventListener: (e, fn) => removeListenerFrom(documentListeners, e, fn)
    };
    windowObj.document = document;

    const ctx = vm.createContext({
        window: windowObj,
        document,
        console,
        ResizeObserver: MockResizeObserver,
        navigator: { userAgent: 'Mozilla/5.0' },
        performance: { now: () => nowValue },
        setTimeout(fn, delay) {
            counts.timeouts++;
            const id = timerSeq++;
            pendingTimers.set(id, { fn, delay: Number(delay) || 0, due: nowValue + (Number(delay) || 0) });
            return id;
        },
        clearTimeout(id) {
            pendingTimers.delete(id);
        },
        requestAnimationFrame(fn) {
            counts.raf++;
            const id = rafIdSeq++;
            pendingRaf.set(id, fn);
            return id;
        },
        cancelAnimationFrame(id) {
            pendingRaf.delete(id);
        }
    });

    vm.runInContext(ANCHOR_SOURCE, ctx, { filename: 'avatar-3d-ui-anchor.js' });

    const modelRoot = {
        position: { x: 0, y: 0, z: 0 },
        quaternion: { x: 0, y: 0, z: 0, w: 1 },
        scale: { x: 1, y: 1, z: 1 }
    };
    const camera = {
        position: { x: 0, y: 1.2, z: 3 },
        quaternion: { x: 0, y: 0, z: 0, w: 1 },
        zoom: 1,
        fov: 35,
        aspect: 16 / 9
    };
    const coreObj = {
        _idleTickMode: backendIdleTick,
        _idleTickFps: backendIdleFps
    };
    const manager = {
        camera,
        renderer: { domElement: canvasEl },
        _idleTickMode: backendIdleTick,
        _idleTickFps: backendIdleFps,
        core: coreObj,
        _isInReturnState: false,
        _snapUIPosition: true,
        _uiWindowHandlers: [],
        getModelScreenBounds() {
            counts.modelBounds++;
            return { ...state.bounds };
        }
    };

    const controller = windowObj.NekoAvatar3DUIAnchor.createController({
        manager,
        prefix,
        getModelRoot: () => modelRoot,
        getLockIcon: () => lockIcon,
        isLocked: () => state.locked,
        getVisibleButtonCount: () => 4,
        getTickSource: () => (prefix === 'mmd' ? manager.core : manager),
        getMousePos: () => state.mousePos,
        getMousePosTs: () => state.mouseTs,
        isButtonsHovered: () => state.hovered,
        shouldShowLockIcon: () => state.locked,
        onMetricsUpdate: (m) => { state.metrics = m; },
        onNearModelChange: (v) => { state.nearModel = v; },
        getNearModel: () => state.nearModel,
        enableHoverFade
    });

    function runOneScheduledFrame() {
        if (pendingPaced.size > 0) {
            const [id, fn] = pendingPaced.entries().next().value;
            pendingPaced.delete(id);
            fn();
            return 'paced';
        }
        if (pendingRaf.size > 0) {
            const [id, fn] = pendingRaf.entries().next().value;
            pendingRaf.delete(id);
            fn();
            return 'raf';
        }
        // Check idle loop timeout
        if (manager._uiLoopIdleTimeout && pendingTimers.has(manager._uiLoopIdleTimeout)) {
            const id = manager._uiLoopIdleTimeout;
            const entry = pendingTimers.get(id);
            pendingTimers.delete(id);
            nowValue = Math.max(nowValue, entry.due);
            entry.fn();
            return 'timer';
        }
        return null;
    }

    function resetCounts() {
        for (const k of Object.keys(counts)) counts[k] = 0;
    }

    function advanceTime(ms) {
        nowValue += ms;
    }

    return {
        window: windowObj,
        document,
        manager,
        controller,
        buttonsContainer,
        fadeContainer,
        lockIcon,
        modelRoot,
        camera,
        state,
        counts,
        pendingTimers,
        resizeObservers,
        runOneScheduledFrame,
        resetCounts,
        advanceTime,
        emitWindow: (evt, payload) => emitTo(windowListeners, evt, payload),
        emitDocument: (evt, payload) => emitTo(documentListeners, evt, payload),
        emitVisualViewport: (evt, payload) => emitTo(vvListeners, evt, payload)
    };
}

for (const prefix of ['vrm', 'mmd']) {
    test(`NekoAvatar3DUIAnchor (${prefix}): steady-state executes 0 getBoundingClientRect, 0 getComputedStyle, 0 style writes and goes dormant`, () => {
        const h = createAnchorHarness({ prefix, enableHoverFade: prefix === 'mmd' });

        // Initial frame settles layout via requestPacedFrame (never bare rAF)
        assert.equal(h.controller.isFrameScheduled(), true);
        assert.equal(h.counts.pacedFrames, 1);
        assert.equal(h.counts.raf, 0);
        assert.equal(h.runOneScheduledFrame(), 'paced');

        // Layout settled, metrics populated, lock icon uses declarative gate (zero inline pointer-events)
        assert.ok(h.state.metrics);
        assert.equal(h.lockIcon.style.getPropertyValue('pointer-events'), '');
        assert.equal(h.controller.isFrameScheduled(), false, 'controller must go dormant when settled');

        // Steady-state zero-reflow proof: reset counters & invoke steady tick
        h.resetCounts();
        h.controller.tick();
        assert.equal(h.counts.canvasBcr, 0, 'steady state must perform 0 canvas getBoundingClientRect calls');
        assert.equal(h.counts.lockBcr, 0, 'steady state must perform 0 lockIcon getBoundingClientRect calls');
        assert.equal(h.counts.modelBounds, 0, 'steady state must perform 0 getModelScreenBounds calls');
        assert.equal(h.counts.computedStyle, 0, 'steady state must perform 0 getComputedStyle calls');
        assert.equal(h.counts.styleWrites, 0, 'steady state must perform 0 inline style writes');
        assert.equal(h.controller.isFrameScheduled(), false);

        // Frame-pacing invariant #4: synthetic pointermove with identical coordinates must NOT wake controller
        h.emitWindow('pointermove', { clientX: 500, clientY: 300 });
        assert.equal(h.runOneScheduledFrame(), 'paced'); // records initial coordinate (500, 300)
        assert.equal(h.controller.isFrameScheduled(), false);
        h.resetCounts();
        h.emitWindow('pointermove', { clientX: 500, clientY: 300 });
        h.emitWindow('mousemove', { clientX: 500, clientY: 300 });
        assert.equal(h.controller.isFrameScheduled(), false, 'unchanged pointer coords must not wake dormant loop');
        assert.equal(h.counts.pacedFrames, 0);
        assert.equal(h.counts.raf, 0);
    });

    test(`NekoAvatar3DUIAnchor (${prefix}): >0.5px projection threshold ignores sub-0.5px jitter and lerps significant moves`, () => {
        const h = createAnchorHarness({ prefix, enableHoverFade: prefix === 'mmd' });
        h.runOneScheduledFrame(); // settle initial
        const settledLeft = h.buttonsContainer.style.left;

        // Sub-0.5px jitter: markDirty('pose') reads bounds, rejects <=0.5px delta, writes 0 styles
        h.resetCounts();
        h.state.bounds = { left: 400.2, right: 600.2, top: 120.1, bottom: 520.1 };
        h.controller.markDirty('pose');
        h.advanceTime(800); // past settle window
        h.runOneScheduledFrame();
        assert.equal(h.buttonsContainer.style.left, settledLeft, 'sub-0.5px delta must not rewrite toolbar position');
        assert.equal(h.counts.styleWrites, 0, 'sub-0.5px jitter must cause 0 style writes');
        assert.equal(h.controller.isFrameScheduled(), false);

        // Significant >0.5px move: wakes lerp across paced frames, then settles back to dormant
        h.resetCounts();
        h.state.bounds = { left: 460, right: 660, top: 140, bottom: 540 };
        h.controller.markDirty('pose');
        let frames = 0;
        while (h.controller.isFrameScheduled() && frames < 100) {
            h.advanceTime(50);
            assert.equal(h.runOneScheduledFrame(), 'paced');
            frames++;
        }
        assert.ok(frames > 1 && frames < 100, `lerp should converge cleanly in bounded frames (got ${frames})`);
        assert.notEqual(h.buttonsContainer.style.left, settledLeft);
        assert.equal(h.counts.raf, 0, 'all lerp frames must route through nekoFramePacing, never bare rAF');
        assert.equal(h.controller.isFrameScheduled(), false, 'must return to dormant after lerp settles');
    });

    test(`NekoAvatar3DUIAnchor (${prefix}): event-driven wake updates overlay overlap gate & falls back to backend idle timer`, () => {
        const h = createAnchorHarness({
            prefix,
            enableHoverFade: prefix === 'mmd',
            useFramePacing: false,
            backendIdleTick: true,
            backendIdleFps: 20
        });
        // Without nekoFramePacing and with backend _idleTickMode=true, schedules via timer (~50ms), 0 rAF
        assert.equal(h.counts.raf, 0, 'timer idle mode must schedule 0 bare rAF');
        assert.ok(h.manager._uiLoopIdleTimeout, 'idle timeout handle must be tracked on manager');
        assert.equal(h.runOneScheduledFrame(), 'timer');
        assert.equal(h.counts.raf, 0);

        // Popup opens overlapping lock icon -> neko:popup-visibility-changed wakes and blocks via NekoPointerGate
        h.state.overlayVisible = true;
        h.state.lockOverlapped = true;
        h.emitWindow('neko:popup-visibility-changed', {});
        assert.equal(h.controller.isFrameScheduled(), true);
        assert.equal(h.runOneScheduledFrame(), 'timer');
        assert.equal(h.lockIcon.getAttribute('data-neko-pe-blocked'), 'true');
        assert.equal(h.lockIcon.getAttribute('data-neko-pe-reasons'), 'overlap');
        assert.equal(h.lockIcon.style.opacity, '0.3');

        // Popup closes -> overlay event unblocks lock icon declaratively
        h.state.overlayVisible = false;
        h.state.lockOverlapped = false;
        h.emitWindow('neko-avatar-overlay-visibility-changed', {});
        assert.equal(h.runOneScheduledFrame(), 'timer');
        assert.equal(h.lockIcon.hasAttribute('data-neko-pe-blocked'), false);
        assert.equal(h.lockIcon.style.getPropertyValue('pointer-events'), '');

        // visualViewport.resize wakes layout refresh
        h.resetCounts();
        h.emitVisualViewport('resize', {});
        assert.equal(h.controller.isFrameScheduled(), true);
        assert.equal(h.runOneScheduledFrame(), 'timer');
        assert.equal(h.counts.canvasBcr, 1, 'visualViewport.resize must refresh cached canvas rect');
        assert.equal(h.counts.raf, 0);

        // Cleanup via synthetic _uiWindowHandlers entry (used by AvatarButtonMixin.cleanupFloatingButtons)
        assert.ok(h.manager._uiWindowHandlers.length >= 1);
        for (const entry of h.manager._uiWindowHandlers) {
            entry.target.removeEventListener(entry.event, entry.handler, entry.options);
        }
        assert.equal(h.controller.isStopped(), true);
        h.emitWindow('resize', {});
        assert.equal(h.controller.isFrameScheduled(), false, 'stopped controller must ignore subsequent events');
    });
}

test('NekoAvatar3DUIAnchor: MMD hover-fade mirrors opacity to lockIcon and null _uiUpdateLoopId self-stops', () => {
    const h = createAnchorHarness({ prefix: 'mmd', enableHoverFade: true });
    h.runOneScheduledFrame();

    // Move mouse near model while locked and press Ctrl -> fadeContainer & lockIcon dim to 0.12
    h.state.mousePos = { x: 450, y: 260 };
    h.state.mouseTs = Date.now();
    h.emitWindow('keydown', { ctrlKey: true, metaKey: false });
    assert.equal(h.runOneScheduledFrame(), 'paced');
    assert.equal(h.fadeContainer.style.opacity, '0.12');
    assert.equal(h.lockIcon.style.opacity, '0.12');

    // Simulating external vrm-manager cleanupModel() nulling _uiUpdateLoopId self-stops cleanly
    h.manager._uiUpdateLoopId = null;
    h.controller.markDirty('layout');
    assert.equal(h.controller.isStopped(), true);
    assert.equal(h.controller.isFrameScheduled(), false);
});

test('NekoAvatar3DUIAnchor: self-heals cleared desktop left/top, releases pointerInteracting on cancel/blur/hide, and preserves dormancy', () => {
    const h = createAnchorHarness({ prefix: 'vrm', enableHoverFade: false });
    h.state.locked = false;
    h.runOneScheduledFrame();
    assert.equal(h.controller.isFrameScheduled(), false);
    assert.ok(Number.isFinite(parseFloat(h.buttonsContainer.style.left)));

    // 1. Clearing left/top (as 100ms responsive reset does) must self-heal on next hover wake
    h.buttonsContainer.style.left = '';
    h.buttonsContainer.style.top = '';
    h.lockIcon.style.left = '';
    h.lockIcon.style.top = '';
    h.state.mousePos = { x: 500, y: 300 };
    h.state.mouseTs = Date.now();
    h.controller.markDirty('mouse');
    assert.equal(h.runOneScheduledFrame(), 'paced');
    assert.ok(Number.isFinite(parseFloat(h.buttonsContainer.style.left)), 'desktop left must self-heal');
    assert.ok(Number.isFinite(parseFloat(h.buttonsContainer.style.top)), 'desktop top must self-heal');
    assert.equal(h.buttonsContainer.style.display, 'flex');

    // 2. pointerdown -> pointercancel / blur / visibilitychange(hidden) must clear pointerInteracting
    for (const release of [
        () => h.emitWindow('pointercancel', {}),
        () => h.emitWindow('blur', {}),
        () => { h.document.hidden = true; h.emitDocument('visibilitychange', {}); h.document.hidden = false; }
    ]) {
        h.emitWindow('pointerdown', {});
        assert.equal(h.runOneScheduledFrame(), 'paced');
        assert.equal(h.controller.isFrameScheduled(), true, 'active pointerdown keeps controller awake');
        release();
        h.advanceTime(1200); // past POST_INTERACTION_SETTLE_MS
        assert.equal(h.runOneScheduledFrame(), 'paced');
        assert.equal(h.controller.isFrameScheduled(), false, 'release must restore dormancy');
    }

    // 3. Dormant blur / visibilitychange(hidden) must NOT spuriously wake the loop
    h.resetCounts();
    h.emitWindow('blur', {});
    h.document.hidden = true;
    h.emitDocument('visibilitychange', {});
    h.document.hidden = false;
    assert.equal(h.controller.isFrameScheduled(), false, 'dormant blur/hide must not wake controller');
    assert.equal(h.counts.pacedFrames, 0);
});

test('NekoAvatar3DUIAnchor: schedules mouseStaleTimer across pointermove->mousemove ordering, flushes when dormant, wakes on model-loaded, and invalidates cachedLockRect on mobile resize', () => {
    const h = createAnchorHarness({ prefix: 'vrm', enableHoverFade: false });
    h.state.locked = false;
    h.state.mousePos = null;
    h.state.mouseTs = 0;
    h.runOneScheduledFrame();
    assert.equal(h.controller.isFrameScheduled(), false);
    assert.equal(h.pendingTimers.size, 0);

    // 1. Real Chromium/Electron order: pointermove arrives before mousemove sets mouseTs
    h.emitWindow('pointermove', { clientX: 500, clientY: 300 });
    assert.equal(h.pendingTimers.size, 0);
    h.state.mousePos = { x: 500, y: 300 };
    h.state.mouseTs = Date.now();
    h.controller.markDirty('mouse');
    h.emitWindow('mousemove', { clientX: 500, clientY: 300 });
    assert.ok(h.pendingTimers.size >= 1, 'markDirty("mouse") must schedule mouseStaleTimer');
    assert.equal(h.runOneScheduledFrame(), 'paced');
    assert.equal(h.buttonsContainer.style.display, 'flex');

    // Firing the mouseStaleTimer after mouse expires hides desktop toolbar and returns to dormant
    h.state.mouseTs = Date.now() - 2000;
    const staleEntry = Array.from(h.pendingTimers.values())[0];
    h.pendingTimers.clear();
    staleEntry.fn();
    assert.equal(h.controller.isFrameScheduled(), true);
    assert.equal(h.runOneScheduledFrame(), 'paced');
    assert.equal(h.buttonsContainer.style.display, 'none');
    assert.equal(h.controller.isFrameScheduled(), false);

    // 2. flushNow() while dormant must immediately recompute Day 4 lock icon safe-area clamp
    h.state.locked = true;
    h.window.getNekoYuiGuideLockIconMaxTop = () => 120;
    h.manager._updateFloatingButtonsPositionNow();
    assert.ok(parseFloat(h.lockIcon.style.top) <= 120, `flushNow must clamp lock top <= 120 (got ${h.lockIcon.style.top})`);

    // 3. vrm-model-loaded wakes dormant anchor
    assert.equal(h.controller.isFrameScheduled(), false);
    h.emitWindow('vrm-model-loaded', {});
    assert.equal(h.controller.isFrameScheduled(), true);
    h.runOneScheduledFrame();

    // 4. Desktop -> Mobile resize invalidates desktop cachedLockRect and measures real mobile lock rect
    assert.ok(h.controller.getCachedLockRect() && h.controller.getCachedLockRect().left > 500);
    h.resetCounts();
    h.state.isMobile = true;
    h.window.innerWidth = 390;
    h.window.innerHeight = 844;
    h.state.lockRect = { left: 320, top: 640, right: 352, bottom: 672, width: 32, height: 32 };
    h.emitWindow('resize', {});
    assert.equal(h.runOneScheduledFrame(), 'paced');
    assert.equal(h.counts.lockBcr, 1, 'mobile resize must re-measure lockIcon.getBoundingClientRect()');
    assert.equal(h.controller.getCachedLockRect().left, 320, 'mobile cachedLockRect must reflect mobile rect, not stale desktop left');
});

test('Live2D yui-guide-preparing gate: guide reveal and Live2D restore both release token even if dataset flag cleared early', () => {
    const sb = createGateSandbox();
    const win = sb.window;
    const gate = win.NekoPointerGate;
    const live2dUiSource = fs.readFileSync(path.join(PROJECT_ROOT, 'static/live2d/live2d-ui-buttons.js'), 'utf8');
    const helperStart = live2dUiSource.indexOf('function setLive2DControlPointerBlocked(');
    const helperEnd = live2dUiSource.indexOf('Live2DManager.prototype.setupHTMLLockIcon =', helperStart);
    const avatarRoundsSource = fs.readFileSync(path.join(PROJECT_ROOT, 'static/tutorial/yui-guide/director/avatar-rounds.js'), 'utf8');

    const directorMethods = {};
    win.__YuiGuideDirector = {
        extendDirector(methods) {
            Object.assign(directorMethods, methods);
        }
    };
    const ctx = vm.createContext({
        window: win,
        document: sb.document,
        console: { log() {}, warn() {}, error() {} }
    });
    vm.runInContext(
        `${live2dUiSource.slice(helperStart, helperEnd)}
        window.__testHide = hideYuiGuideLive2DPreparingButtonStyles;
        window.__testRestore = restoreYuiGuideLive2DPreparingButtonStyles;`,
        ctx,
        { filename: 'live2d-ui-buttons-helpers.js' }
    );
    vm.runInContext(avatarRoundsSource, ctx, { filename: 'avatar-rounds.js' });

    // (a) Day 6 guide reveals toolbar before Live2D 300ms cleanup interval runs
    const toolbar = createFakeElement('div', { id: 'live2d-floating-buttons', className: 'live2d-floating-buttons' });
    const childBtn = createFakeElement('button', { id: 'live2d-btn-agent', className: 'live2d-floating-btn' });
    toolbar.appendChild(childBtn);
    sb.body.appendChild(toolbar);
    const rules = sb.getRules();

    win.__testHide(toolbar);
    assert.equal(toolbar.dataset.yuiGuideForcedHidden, 'true');
    assert.equal(gate.isElementBlocked(toolbar, 'yui-guide-preparing'), true);
    assert.equal(computePointerEvents(toolbar, rules), 'none', 'preparing block must disable toolbar pointer-events');
    assert.equal(computePointerEvents(childBtn, rules), 'none', 'preparing block must cascade pointer-events: none to toolbar buttons');

    const director = Object.assign(Object.create(directorMethods), {
        setAvatarFloatingToolbarVisible() {},
        getAvatarFloatingBaseTarget: () => toolbar
    });
    assert.equal(director.revealAvatarFloatingToolbarForGuideInteraction('day6'), true);
    assert.equal(toolbar.dataset.yuiGuideForcedHidden, undefined);
    assert.equal(gate.isElementBlocked(toolbar, 'yui-guide-preparing'), false, 'guide reveal must immediately release yui-guide-preparing');
    assert.equal(toolbar.hasAttribute('data-neko-pe-blocked'), false);
    assert.equal(computePointerEvents(toolbar, rules), 'auto', 'revealed toolbar must compute pointer-events: auto');
    assert.equal(computePointerEvents(childBtn, rules), 'auto', 'revealed toolbar child button must compute pointer-events: auto');

    // Concurrent unrelated token (e.g. goodbye) must remain intact on guide reveal
    win.__testHide(toolbar);
    gate.blockElement(toolbar, 'goodbye');
    director.revealAvatarFloatingToolbarForGuideInteraction('day6');
    assert.equal(gate.isElementBlocked(toolbar, 'yui-guide-preparing'), false);
    assert.equal(gate.isElementBlocked(toolbar, 'goodbye'), true);
    assert.equal(computePointerEvents(childBtn, rules), 'none', 'unrelated goodbye block must still keep child button blocked');
    gate.unblockElement(toolbar, 'goodbye');
    assert.equal(computePointerEvents(childBtn, rules), 'auto');

    // (b) Even if an external caller deleted dataset.yuiGuideForcedHidden directly,
    // restoreYuiGuideLive2DPreparingButtonStyles must still release the lingering token
    win.__testHide(toolbar);
    delete toolbar.dataset.yuiGuideForcedHidden;
    assert.equal(gate.isElementBlocked(toolbar, 'yui-guide-preparing'), true);
    assert.equal(computePointerEvents(childBtn, rules), 'none');
    win.__testRestore(toolbar);
    assert.equal(gate.isElementBlocked(toolbar, 'yui-guide-preparing'), false, 'Live2D restore must release lingering yui-guide-preparing even when dataset flag was already cleared');
    assert.equal(toolbar.hasAttribute('data-neko-pe-blocked'), false);
    assert.equal(computePointerEvents(childBtn, rules), 'auto', 'Live2D restore must restore computed pointer-events: auto on toolbar buttons');
});

test('Goodbye return completion releases vrm-canvas and live2d-canvas goodbye blocks even while fade timers are active', async () => {
    const sb = createGateSandbox();
    const win = sb.window;
    const gate = win.NekoPointerGate;
    const { readMigratedPartSource, runMigratedPartInContext } = require(path.join(PROJECT_ROOT, 'static/app-part-test-utils.cjs'));
    const surfaceSource = readMigratedPartSource('static/app/app-ui/surface-floating-controls.js', {
        repoRoot: PROJECT_ROOT,
        transpile: true
    });

    const vrmCanvas = createFakeElement('canvas', { id: 'vrm-canvas' });
    const live2dCanvas = createFakeElement('canvas', { id: 'live2d-canvas' });
    const vrmContainer = createFakeElement('div', { id: 'vrm-container' });
    vrmContainer.offsetWidth = 64;
    vrmContainer.getBoundingClientRect = () => ({ left: 500, top: 300, width: 200, height: 300 });
    vrmCanvas.style.visibility = 'hidden';
    live2dCanvas.style.visibility = 'hidden';

    gate.blockElement(vrmCanvas, 'goodbye');
    gate.blockElement(live2dCanvas, 'goodbye');
    assert.equal(gate.isElementBlocked(vrmCanvas, 'goodbye'), true);
    assert.equal(gate.isElementBlocked(live2dCanvas, 'goodbye'), true);

    const elements = new Map([
        ['vrm-canvas', vrmCanvas],
        ['live2d-canvas', live2dCanvas],
        ['vrm-container', vrmContainer]
    ]);
    const doc = {
        body: sb.body,
        documentElement: sb.html,
        getElementById: id => elements.get(id) || null,
        querySelector: () => null,
        querySelectorAll: () => []
    };
    const model = { destroyed: false };
    const vrmManager = { currentModel: model, config: {}, getCurrentModel: () => model, setLocked() {} };
    Object.assign(win, {
        document: doc,
        appUi: {},
        innerWidth: 1280,
        innerHeight: 720,
        screenX: 0,
        screenY: 0,
        lanlan_config: { model_type: 'vrm', lanlan_name: 'test' },
        vrmManager,
        _vrmCanvasFadeInId: 101,
        _returnFadeTimer: 202,
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent: () => true,
        setTimeout,
        clearTimeout,
        t: k => k,
        showStatusToast() {}
    });
    class CustomEvent {
        constructor(type, options = {}) { this.type = type; this.detail = options.detail; }
    }
    const ctx = vm.createContext({
        window: win,
        document: doc,
        CustomEvent,
        setTimeout,
        clearTimeout,
        console: { log() {}, warn() {}, error() {} },
        getComputedStyle: el => el.style,
        lanlan_config: win.lanlan_config,
        isGoodbyeRuntimeActive: () => false
    });
    for (const name of ['micButton', 'screenButton', 'textSendButton', 'textInputBox',
        'screenshotButton', 'resetSessionButton', 'muteButton', 'stopButton']) {
        ctx[name] = { disabled: false, classList: { remove() {} } };
    }
    const rt = { mod: {}, S: {} };
    runMigratedPartInContext('static/app/app-ui/surface-floating-controls.js', ctx, { repoRoot: PROJECT_ROOT }).initSurfaceFloatingControls(rt);
    const I = rt;
    I.publishCatLocalActive = () => {};
    I.restoreGoodbyeResourceSuspend = () => {};
    I.hideReturnBallContainer = () => {};
    I.ensureMultiWindowReturnBallDrag = () => {};
    I.getVisibleIdleReturnBallContainer = () => null;
    I.isNekoModelCatTransitionActive = () => false;
    I.ensureModelViewportReadyBeforeShowCurrentModel = async () => ({ ready: true });
    I.showCurrentModel = async () => true;
    I.shouldAnimateModelCatTransition = () => true;
    I.settleReturnedModelBounds = async () => {};

    const start = surfaceSource.indexOf('function restoreReturnBallAfterBlockedModelViewport(event)');
    assert.ok(start >= 0, 'canonical return handler start found');
    const endMatch = /window\.addEventListener\(\s*['"]live2d-return-click['"]\s*,\s*handleReturnClick\s*\);/.exec(
        surfaceSource.slice(start),
    );
    assert.ok(endMatch, 'canonical return handler slice found');
    const end = start + endMatch.index;
    vm.runInContext(
        `${surfaceSource.slice(start, end)}\nwindow.handleReturnClick = handleReturnClick;`,
        Object.assign(ctx, { rt })
    );

    await win.handleReturnClick(new CustomEvent('vrm-return-click'));
    assert.equal(gate.isElementBlocked(vrmCanvas, 'goodbye'), false, 'vrm-canvas goodbye block must clear even while _vrmCanvasFadeInId is active');
    assert.equal(gate.isElementBlocked(live2dCanvas, 'goodbye'), false, 'live2d-canvas goodbye block must clear even while _returnFadeTimer is active');
    assert.equal(vrmCanvas.hasAttribute('data-neko-pe-blocked'), false);
    assert.equal(live2dCanvas.hasAttribute('data-neko-pe-blocked'), false);
    // Fade-managed visibility must still stay untouched while fade timers are active
    assert.equal(vrmCanvas.style.visibility, 'hidden');
    assert.equal(live2dCanvas.style.visibility, 'hidden');
});

test('Goodbye pointer blocks clear on character-switch event (neko:goodbye-state-cleared), showCurrentModel, showLive2d, and prepareModelReturnContainer', async () => {
    const sb = createGateSandbox();
    const win = sb.window;
    const gate = win.NekoPointerGate;
    const rules = sb.getRules();
    const { runMigratedPartInContext } = require(path.join(PROJECT_ROOT, 'static/app-part-test-utils.cjs'));

    const live2dContainer = createFakeElement('div', { id: 'live2d-container' });
    const live2dCanvas = createFakeElement('canvas', { id: 'live2d-canvas' });
    live2dContainer.appendChild(live2dCanvas);
    const vrmContainer = createFakeElement('div', { id: 'vrm-container' });
    const vrmCanvas = createFakeElement('canvas', { id: 'vrm-canvas' });
    vrmContainer.appendChild(vrmCanvas);
    const mmdContainer = createFakeElement('div', { id: 'mmd-container' });
    const mmdCanvas = createFakeElement('canvas', { id: 'mmd-canvas' });
    mmdContainer.appendChild(mmdCanvas);
    const pngtuberContainer = createFakeElement('div', { id: 'pngtuber-container' });
    pngtuberContainer.style.setProperty('pointer-events', 'none', 'important');
    const pngtuberImage = createFakeElement('img', { className: 'pngtuber-image' });
    pngtuberContainer.appendChild(pngtuberImage);
    pngtuberContainer.querySelector = (sel) => (sel === '.pngtuber-image' ? pngtuberImage : null);

    const vrmPopup = createFakeElement('div', { id: 'vrm-popup-settings', className: 'vrm-popup' });
    const live2dPopup = createFakeElement('div', { id: 'live2d-popup-settings', className: 'live2d-popup' });

    for (const el of [live2dContainer, vrmContainer, mmdContainer, pngtuberContainer, vrmPopup, live2dPopup]) {
        sb.body.appendChild(el);
    }
    const byId = new Map([
        ['live2d-container', live2dContainer],
        ['live2d-canvas', live2dCanvas],
        ['vrm-container', vrmContainer],
        ['vrm-canvas', vrmCanvas],
        ['mmd-container', mmdContainer],
        ['mmd-canvas', mmdCanvas],
        ['pngtuber-container', pngtuberContainer],
        ['vrm-popup-settings', vrmPopup],
        ['live2d-popup-settings', live2dPopup]
    ]);
    const windowListeners = new Map();
    const doc = {
        body: sb.body,
        documentElement: sb.html,
        getElementById: (id) => byId.get(id) || null,
        querySelector: () => null,
        querySelectorAll: (sel) => {
            if (sel === '[id^="vrm-popup-"]') return [vrmPopup];
            if (sel === '[id^="live2d-popup-"]') return [live2dPopup];
            return [];
        }
    };
    class CustomEvent {
        constructor(type, options = {}) { this.type = type; this.detail = options.detail; }
    }
    Object.assign(win, {
        document: doc,
        appUi: {},
        innerWidth: 1280,
        innerHeight: 720,
        lanlan_config: { model_type: 'vrm', lanlan_name: 'Alice' },
        addEventListener(evt, fn) {
            if (!windowListeners.has(evt)) windowListeners.set(evt, new Set());
            windowListeners.get(evt).add(fn);
        },
        removeEventListener(evt, fn) {
            if (windowListeners.has(evt)) windowListeners.get(evt).delete(fn);
        },
        dispatchEvent(evt) {
            const set = windowListeners.get(evt.type || evt);
            if (set) for (const fn of Array.from(set)) fn(evt);
            return true;
        },
        setTimeout,
        clearTimeout,
        t: (k) => k,
        showStatusToast() {}
    });
    const ctx = vm.createContext({
        window: win,
        document: doc,
        CustomEvent,
        setTimeout,
        clearTimeout,
        console: { log() {}, warn() {}, error() {} },
        getComputedStyle: (el) => el.style,
        lanlan_config: win.lanlan_config,
        fetch: async () => ({ ok: false })
    });
    for (const name of ['micButton', 'screenButton', 'textSendButton', 'textInputBox',
        'screenshotButton', 'resetSessionButton', 'muteButton', 'stopButton']) {
        ctx[name] = { disabled: false, classList: { remove() {} } };
    }
    const rt = { mod: {}, S: {} };
    runMigratedPartInContext('static/app/app-ui/return-transitions.js', ctx, { repoRoot: PROJECT_ROOT }).initReturnTransitions(rt);
    runMigratedPartInContext('static/app/app-ui/model-display.js', ctx, { repoRoot: PROJECT_ROOT }).initModelDisplay(rt);
    runMigratedPartInContext('static/app/app-ui/surface-floating-controls.js', ctx, { repoRoot: PROJECT_ROOT }).initSurfaceFloatingControls(rt);
    const I = rt;
    I.ensureModelViewportReadyBeforeShowCurrentModel = async () => ({ ready: true });
    I.ensureActiveModelOverlayControls = () => ({ floatingButtons: null, lockIcon: null });
    I.consumeModelReturnEnterRect = () => null;

    const blockAllForGoodbye = () => {
        for (const el of [live2dCanvas, vrmContainer, vrmCanvas, mmdContainer, mmdCanvas, pngtuberContainer, pngtuberImage, vrmPopup, live2dPopup]) {
            gate.blockElement(el, 'goodbye');
        }
    };

    // 1. Character switch dispatches neko:goodbye-state-cleared -> clears all goodbye blocks,
    // preserves unrelated tokens, and preserves #pngtuber-container passthrough
    blockAllForGoodbye();
    gate.blockElement(mmdCanvas, 'custom-lock');
    // Simulate stale inline pointerEvents='auto' left by an older character switch:
    // while 'goodbye' token is still held, CSS [data-neko-pe-blocked="true"] keeps them 'none'.
    vrmContainer.style.pointerEvents = 'auto';
    vrmCanvas.style.pointerEvents = 'auto';
    live2dCanvas.style.pointerEvents = 'auto';
    assert.equal(computePointerEvents(vrmContainer, rules), 'none');
    assert.equal(computePointerEvents(vrmCanvas, rules), 'none');
    assert.equal(computePointerEvents(live2dCanvas, rules), 'none');
    assert.equal(computePointerEvents(pngtuberImage, rules), 'none');

    win.dispatchEvent(new CustomEvent('neko:goodbye-state-cleared', { detail: { reason: 'character-switch' } }));
    for (const el of [live2dCanvas, vrmContainer, vrmCanvas, mmdContainer, pngtuberContainer, pngtuberImage, vrmPopup, live2dPopup]) {
        assert.equal(gate.isElementBlocked(el, 'goodbye'), false, `${el.id || el.className} goodbye token must clear on character switch`);
    }
    assert.equal(computePointerEvents(vrmContainer, rules), 'auto');
    assert.equal(computePointerEvents(vrmCanvas, rules), 'auto');
    assert.equal(computePointerEvents(live2dCanvas, rules), 'auto');
    assert.equal(computePointerEvents(pngtuberContainer, rules), 'none', '#pngtuber-container must preserve passthrough pointer-events: none');
    assert.equal(computePointerEvents(pngtuberImage, rules), 'auto', '.pngtuber-image must become clickable again');
    assert.equal(gate.isElementBlocked(mmdCanvas, 'goodbye'), false);
    assert.equal(gate.isElementBlocked(mmdCanvas, 'custom-lock'), true, 'unrelated token must survive goodbye clear');
    gate.unblockElement(mmdCanvas, 'custom-lock');

    // 2. showCurrentModel clears goodbye blocks right when resetting _goodbyeClicked (even if fetch fails)
    blockAllForGoodbye();
    win.vrmManager = { _goodbyeClicked: false, currentModel: null };
    await I.showCurrentModel();
    assert.equal(gate.isElementBlocked(vrmContainer, 'goodbye'), false, 'showCurrentModel must clear vrm-container goodbye token');
    assert.equal(gate.isElementBlocked(vrmCanvas, 'goodbye'), false, 'showCurrentModel must clear vrm-canvas goodbye token');
    assert.equal(gate.isElementBlocked(live2dCanvas, 'goodbye'), false, 'showCurrentModel must clear live2d-canvas goodbye token');

    // 3. Direct showLive2d clears goodbye blocks even on fast path
    blockAllForGoodbye();
    live2dContainer.style.display = 'block';
    I.showLive2d();
    assert.equal(gate.isElementBlocked(live2dCanvas, 'goodbye'), false, 'showLive2d must clear live2d-canvas goodbye token');

    // 4. prepareModelReturnContainer({ clearPointerEvents: true }) clears goodbye on both VRM and PNGTuber containers
    gate.blockElement(vrmContainer, 'goodbye');
    gate.blockElement(pngtuberContainer, 'goodbye');
    I.prepareModelReturnContainer(vrmContainer, null, { clearPointerEvents: true });
    I.prepareModelReturnContainer(pngtuberContainer, null, { clearPointerEvents: true });
    assert.equal(gate.isElementBlocked(vrmContainer, 'goodbye'), false);
    assert.equal(gate.isElementBlocked(pngtuberContainer, 'goodbye'), false);
    assert.equal(computePointerEvents(pngtuberContainer, rules), 'none');
    assert.equal(computePointerEvents(pngtuberImage, rules), 'auto');
});

test('NekoAvatar3DUIAnchor: repositions lock icon on neko-community-entry-visibility-changed and ResizeObserver without steady-state polling', () => {
    const h = createAnchorHarness({ prefix: 'vrm', enableHoverFade: false });
    let layoutWidth = 70;
    let layoutHeight = 280;
    Object.defineProperty(h.buttonsContainer, 'offsetWidth', {
        configurable: true,
        get: () => (h.buttonsContainer.style.display === 'none' || h.buttonsContainer.style.display === '' ? 0 : layoutWidth)
    });
    Object.defineProperty(h.buttonsContainer, 'offsetHeight', {
        configurable: true,
        get: () => (h.buttonsContainer.style.display === 'none' || h.buttonsContainer.style.display === '' ? 0 : layoutHeight)
    });
    h.state.locked = false;
    h.state.nearModel = true;
    h.state.hovered = true;
    h.buttonsContainer._nkToolbarSize = { width: 70, height: 280 };
    let frames = 0;
    while (h.controller.isFrameScheduled() && frames < 100) {
        h.advanceTime(50);
        h.runOneScheduledFrame();
        frames++;
    }
    assert.equal(h.buttonsContainer.style.display, 'flex', 'unlocked visible toolbar must render with display:flex');
    assert.equal(h.controller.isFrameScheduled(), false, 'must settle dormant after initial layout');

    const initialLockTop = parseFloat(h.lockIcon.style.top);
    assert.ok(Number.isFinite(initialLockTop));

    // (a) Visible toolbar shrinks when community entry is hidden from another window
    layoutHeight = 220;
    h.emitWindow('neko-community-entry-visibility-changed', { detail: { hidden: true } });
    assert.equal(h.controller.isFrameScheduled(), true, 'community entry visibility event must wake layout');
    frames = 0;
    while (h.controller.isFrameScheduled() && frames < 100) {
        h.advanceTime(50);
        h.runOneScheduledFrame();
        frames++;
    }
    const shrunkLockTop = parseFloat(h.lockIcon.style.top);
    assert.equal(h.buttonsContainer._nkToolbarSize.height, 220, 'visible toolbar must remeasure to 220px');
    assert.ok(shrunkLockTop < initialLockTop - 20, `lock icon must move up when toolbar shrinks (${initialLockTop} -> ${shrunkLockTop})`);
    assert.equal(h.controller.isFrameScheduled(), false, 'must return to dormant after reposition settles');

    // (b) ResizeObserver with unchanged dimensions must NOT wake dormant controller
    assert.ok(h.resizeObservers.length >= 1, 'buttonsContainer must attach ResizeObserver');
    const ro = h.resizeObservers[h.resizeObservers.length - 1];
    h.resetCounts();
    ro.trigger([{ contentRect: { width: 70, height: 220 } }]);
    assert.equal(h.controller.isFrameScheduled(), false, 'same-size ResizeObserver callback must not wake controller');
    assert.equal(h.counts.pacedFrames, 0);

    // (c) ResizeObserver with actual height change wakes layout and repositions lock icon
    layoutHeight = 160;
    ro.trigger([{ contentRect: { width: 70, height: 160 } }]);
    assert.equal(h.controller.isFrameScheduled(), true, 'real toolbar resize must wake layout');
    frames = 0;
    while (h.controller.isFrameScheduled() && frames < 100) {
        h.advanceTime(50);
        h.runOneScheduledFrame();
        frames++;
    }
    const smallerLockTop = parseFloat(h.lockIcon.style.top);
    assert.equal(h.buttonsContainer._nkToolbarSize.height, 160, 'visible toolbar must remeasure to 160px on ResizeObserver');
    assert.ok(smallerLockTop < shrunkLockTop - 20, `lock icon must track ResizeObserver shrink (${shrunkLockTop} -> ${smallerLockTop})`);
    assert.equal(h.controller.isFrameScheduled(), false);

    // (d) Event while toolbar is hidden (locked -> display:none, offsetHeight=0) keeps cached size intact until shown
    h.state.locked = true;
    h.state.nearModel = false;
    h.state.hovered = false;
    h.controller.markDirty('lock');
    frames = 0;
    while (h.controller.isFrameScheduled() && frames < 100) {
        h.advanceTime(50);
        h.runOneScheduledFrame();
        frames++;
    }
    assert.equal(h.buttonsContainer.style.display, 'none', 'locked non-tutorial toolbar must hide');
    assert.equal(h.buttonsContainer.offsetHeight, 0, 'hidden toolbar reports offsetHeight === 0');
    layoutHeight = 240;
    h.emitWindow('neko-community-entry-visibility-changed', { detail: { hidden: false } });
    h.runOneScheduledFrame();
    assert.equal(h.buttonsContainer._nkToolbarSize.height, 160, 'hidden toolbar invalidation must preserve cached size so locked icon does not jump');
    h.controller.stop();
    assert.equal(ro.disconnected, true, 'stop() must disconnect ResizeObserver');
});

test('NekoAvatar3DUIAnchor: hidden toolbar invalidated by community-entry event remeasures and repositions lock icon upon next reveal', () => {
    const h = createAnchorHarness({ prefix: 'vrm', enableHoverFade: false });
    let layoutWidth = 70;
    let layoutHeight = 280;
    Object.defineProperty(h.buttonsContainer, 'offsetWidth', {
        configurable: true,
        get: () => (h.buttonsContainer.style.display === 'none' || h.buttonsContainer.style.display === '' ? 0 : layoutWidth)
    });
    Object.defineProperty(h.buttonsContainer, 'offsetHeight', {
        configurable: true,
        get: () => (h.buttonsContainer.style.display === 'none' || h.buttonsContainer.style.display === '' ? 0 : layoutHeight)
    });
    h.state.locked = false;
    h.state.nearModel = true;
    h.state.hovered = true;
    h.buttonsContainer._nkToolbarSize = { width: 70, height: 280 };
    let frames = 0;
    while (h.controller.isFrameScheduled() && frames < 100) {
        h.advanceTime(50);
        h.runOneScheduledFrame();
        frames++;
    }
    assert.equal(h.buttonsContainer.style.display, 'flex');
    const initialLockTop = parseFloat(h.lockIcon.style.top);
    assert.equal(h.buttonsContainer._nkToolbarSize.height, 280);

    // Hide toolbar while unlocked (mouse moves far away -> display:none, offsetHeight === 0)
    h.state.mousePos = { x: 10, y: 10 };
    h.state.mouseTs = Date.now();
    h.state.nearModel = false;
    h.state.hovered = false;
    h.controller.markDirty('mouse');
    frames = 0;
    while (h.controller.isFrameScheduled() && frames < 100) {
        h.advanceTime(50);
        h.runOneScheduledFrame();
        frames++;
    }
    assert.equal(h.buttonsContainer.style.display, 'none');
    assert.equal(h.buttonsContainer.offsetHeight, 0);

    // While hidden, community entry hides and underlying toolbar layout shrinks to 190px
    layoutHeight = 190;
    h.emitWindow('neko-community-entry-visibility-changed', { detail: { hidden: true } });
    frames = 0;
    while (h.controller.isFrameScheduled() && frames < 100) {
        h.advanceTime(50);
        h.runOneScheduledFrame();
        frames++;
    }
    assert.equal(h.buttonsContainer._nkToolbarSize.height, 280, 'cached toolbar size must stay 280 while still hidden');
    assert.equal(h.controller.isFrameScheduled(), false);

    // Mouse returns near model (dirty.mouse only -> needsLayoutPass is false on frame 1):
    // frame 1 transitions display none->flex and toolbarSizeStale must schedule the follow-up
    // remeasure pass (avatar-3d-ui-anchor.js:1222-1229)
    h.state.mousePos = { x: 500, y: 300 };
    h.state.mouseTs = Date.now();
    h.state.nearModel = true;
    h.controller.markDirty('mouse');
    assert.equal(h.controller.isFrameScheduled(), true);
    h.advanceTime(50);
    h.runOneScheduledFrame();
    assert.equal(h.buttonsContainer.style.display, 'flex', 'first reveal frame must display toolbar');
    assert.equal(h.controller.isFrameScheduled(), true, 'toolbarSizeStale must schedule follow-up remeasure frame on hidden->visible transition');

    frames = 0;
    while (h.controller.isFrameScheduled() && frames < 100) {
        h.advanceTime(50);
        h.runOneScheduledFrame();
        frames++;
    }
    assert.equal(h.buttonsContainer._nkToolbarSize.height, 190, 'follow-up pass after reveal must remeasure toolbar height to 190px');
    const repositionedLockTop = parseFloat(h.lockIcon.style.top);
    assert.ok(
        repositionedLockTop < initialLockTop - 40,
        `lock icon must move up to match newly measured 190px height (${initialLockTop} -> ${repositionedLockTop})`
    );
    assert.equal(h.controller.isFrameScheduled(), false, 'must settle dormant once remeasure and reposition complete');
    h.controller.stop();
});

for (const kind of ['vrm', 'mmd']) {
    test(`VRM/MMD symmetric (${kind}): hidden lock icon ignores stale cachedLockRect while visible lock icon keeps 8px expand tolerance`, () => {
        const isVrm = kind === 'vrm';
        const src = fs.readFileSync(
            path.join(PROJECT_ROOT, isVrm ? 'static/vrm/vrm-ui-buttons.js' : 'static/mmd/mmd-ui-buttons.js'),
            'utf8'
        );
        const lockIcon = createFakeElement('div', { id: `${kind}-lock-icon` });
        const buttonsContainer = createFakeElement('div', { id: `${kind}-floating-buttons` });
        const win = {
            innerWidth: 1280,
            innerHeight: 720,
            location: { pathname: '/' },
            isMobileWidth: () => false,
            isInTutorial: false,
            lanlan_config: { model_type: 'live3d', live3d_sub_type: kind },
            NekoAvatar3DUIAnchor: {
                createController(cfg) {
                    const ctrl = {
                        markDirty() {},
                        stop() {},
                        getCachedLockRect: () => ({ left: 100, top: 100, right: 132, bottom: 132 })
                    };
                    cfg.manager._uiUpdateLoopId = 1;
                    cfg.manager._uiAnchorController = ctrl;
                    return ctrl;
                }
            },
            addEventListener() {},
            removeEventListener() {},
            dispatchEvent() {}
        };
        win.window = win;
        const doc = {
            body: createFakeElement('body'),
            getElementById: (id) => (id === lockIcon.id ? lockIcon : id === buttonsContainer.id ? buttonsContainer : null),
            createElement: (tag) => createFakeElement(tag),
            querySelectorAll: () => [],
            addEventListener() {},
            removeEventListener() {}
        };
        function Mgr() {
            this._uiWindowHandlers = [];
            this._floatingButtons = {};
            this.currentModel = {};
            this.isLocked = false;
            this.interaction = { checkLocked: () => false };
        }
        const ctx = vm.createContext({
            window: win,
            document: doc,
            console: { log() {}, warn() {}, error() {} },
            CustomEvent: class CustomEvent { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
            setTimeout: () => 1,
            clearTimeout() {},
            requestAnimationFrame: () => 1,
            [isVrm ? 'VRMManager' : 'MMDManager']: Mgr,
            AvatarButtonMixin: {
                apply(proto) {
                    proto.setupFloatingButtonsBase = function () {
                        this._floatingButtonsContainer = buttonsContainer;
                        return buttonsContainer;
                    };
                    proto.syncResponsiveButtonVisibility = function () {};
                    proto.getDefaultButtonConfigs = function () { return []; };
                    proto.createReturnButton = function () { return createFakeElement('div'); };
                    proto._addReturnButtonBreathingAnimation = function () {};
                    proto._syncButtonStatesWithGlobalState = function () {};
                    proto.closeAllPopups = function () {};
                }
            }
        });
        vm.runInContext(src, ctx, { filename: `${kind}-ui-buttons.js` });

        const mgr = new Mgr();
        mgr.setupFloatingButtons();
        const lockKey = isVrm ? '_vrmLockIcon' : '_mmdLockIcon';
        const mouseKey = isVrm ? '_vrmMousePos' : '_mmdMousePos';
        const mouseTsKey = isVrm ? '_vrmMousePosTs' : '_mmdMousePosTs';
        const centerXKey = isVrm ? '_vrmModelCenterX' : '_mmdModelCenterX';
        const centerYKey = isVrm ? '_vrmModelCenterY' : '_mmdModelCenterY';
        const heightKey = isVrm ? '_vrmModelScreenHeight' : '_mmdModelScreenHeight';
        const shouldShow = isVrm ? mgr._shouldShowVrmLockIcon : mgr._shouldShowMmdLockIcon;

        mgr[lockKey] = lockIcon;
        mgr[centerXKey] = 900;
        mgr[centerYKey] = 500;
        mgr[heightKey] = 120;
        mgr[mousePosKeyCompat(kind)] = { x: 116, y: 116 };
        mgr[mouseKey] = { x: 116, y: 116 };
        mgr[mouseTsKey] = Date.now();

        // Hidden lock icon (display:none / visibility:hidden / opacity:0) must NOT resurrect from stale cachedLockRect
        lockIcon.style.display = 'none';
        lockIcon.style.visibility = 'hidden';
        lockIcon.style.opacity = '0';
        assert.equal(shouldShow(), false, `${kind}: display:none lock icon must ignore stale cachedLockRect`);

        lockIcon.style.display = 'block';
        lockIcon.style.visibility = 'hidden';
        lockIcon.style.opacity = '';
        assert.equal(shouldShow(), false, `${kind}: visibility:hidden lock icon must ignore stale cachedLockRect`);

        lockIcon.style.visibility = 'visible';
        lockIcon.style.opacity = '0';
        assert.equal(shouldShow(), false, `${kind}: opacity:0 lock icon must ignore stale cachedLockRect`);

        // Visible lock icon preserves 8px expanded hover tolerance
        lockIcon.style.opacity = '';
        mgr[mouseKey] = { x: 138, y: 116 }; // 6px past right=132 -> within 8px expand
        assert.equal(shouldShow(), true, `${kind}: visible lock icon must keep 8px expanded hover rect`);
        mgr[mouseKey] = { x: 145, y: 116 }; // 13px past right=132 -> outside
        assert.equal(shouldShow(), false, `${kind}: cursor outside 8px expand and far from model must not show lock icon`);

        // Hidden lock icon still wakes when cursor approaches model center
        lockIcon.style.display = 'none';
        mgr[mouseKey] = { x: 900, y: 500 };
        assert.equal(shouldShow(), true, `${kind}: approaching model must still wake hidden lock icon`);
    });
}

function mousePosKeyCompat(kind) {
    return kind === 'vrm' ? '_vrmMousePos' : '_mmdMousePos';
}

test('Model manager loads avatar-3d-ui-anchor before VRM/MMD buttons and missing anchor suppresses floating-buttons-ready while remaining retryable', () => {
    // 1. Model manager runtime-loaders manifest ordering
    const loaderSrc = fs.readFileSync(path.join(PROJECT_ROOT, 'static/js/model_manager/runtime-loaders.js'), 'utf8');
    const vrmBlock = loaderSrc.slice(loaderSrc.indexOf('const vrmModules = ['), loaderSrc.indexOf('const failedModules', loaderSrc.indexOf('const vrmModules = [')));
    const mmdBlock = loaderSrc.slice(loaderSrc.indexOf('const mmdModules = ['), loaderSrc.indexOf('const failedModules', loaderSrc.indexOf('const mmdModules = [')));
    assert.ok(
        vrmBlock.indexOf('/static/avatar/avatar-3d-ui-anchor.js') !== -1 &&
        vrmBlock.indexOf('/static/avatar/avatar-3d-ui-anchor.js') < vrmBlock.indexOf('/static/vrm/vrm-ui-buttons.js'),
        'vrmModules in model_manager/runtime-loaders.js must load avatar-3d-ui-anchor.js before vrm-ui-buttons.js'
    );
    assert.ok(
        mmdBlock.indexOf('/static/avatar/avatar-3d-ui-anchor.js') !== -1 &&
        mmdBlock.indexOf('/static/avatar/avatar-3d-ui-anchor.js') < mmdBlock.indexOf('/static/mmd/mmd-ui-buttons.js'),
        'mmdModules in model_manager/runtime-loaders.js must load avatar-3d-ui-anchor.js before mmd-ui-buttons.js'
    );

    // 2. Both VRM and MMD suppress ready when NekoAvatar3DUIAnchor is missing and emit once retried after anchor loads
    for (const kind of ['vrm', 'mmd']) {
        const isVrm = kind === 'vrm';
        const src = fs.readFileSync(
            path.join(PROJECT_ROOT, isVrm ? 'static/vrm/vrm-ui-buttons.js' : 'static/mmd/mmd-ui-buttons.js'),
            'utf8'
        );
        const readyCalls = [];
        const buttonsContainer = createFakeElement('div', { id: `${kind}-floating-buttons` });
        const win = {
            innerWidth: 1280,
            innerHeight: 720,
            location: { pathname: '/' },
            isMobileWidth: () => false,
            lanlan_config: { model_type: 'live3d', live3d_sub_type: kind },
            AvatarRuntimeHost: {
                emitFloatingButtonsReady(k, m) { readyCalls.push({ kind: k, manager: m }); }
            },
            addEventListener() {},
            removeEventListener() {},
            dispatchEvent(evt) { readyCalls.push({ kind: evt.detail && evt.detail.kind, type: evt.type }); }
        };
        win.window = win;
        const doc = {
            body: createFakeElement('body'),
            getElementById: (id) => (id === buttonsContainer.id ? buttonsContainer : null),
            createElement: (tag) => createFakeElement(tag),
            querySelectorAll: () => [],
            addEventListener() {},
            removeEventListener() {}
        };
        function Mgr() {
            this._uiWindowHandlers = [];
            this._floatingButtons = {};
            this.currentModel = {};
        }
        const ctx = vm.createContext({
            window: win,
            document: doc,
            console: { log() {}, warn() {}, error() {} },
            CustomEvent: class CustomEvent { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
            setTimeout: () => 1,
            clearTimeout() {},
            requestAnimationFrame: () => 1,
            [isVrm ? 'VRMManager' : 'MMDManager']: Mgr,
            AvatarButtonMixin: {
                apply(proto) {
                    proto.setupFloatingButtonsBase = function () {
                        this._floatingButtonsContainer = buttonsContainer;
                        return buttonsContainer;
                    };
                    proto.syncResponsiveButtonVisibility = function () {};
                    proto.getDefaultButtonConfigs = function () { return []; };
                    proto.createReturnButton = function () { return createFakeElement('div'); };
                    proto._addReturnButtonBreathingAnimation = function () {};
                    proto._syncButtonStatesWithGlobalState = function () {};
                    proto.closeAllPopups = function () {};
                }
            }
        });
        vm.runInContext(src, ctx, { filename: `${kind}-ui-buttons.js` });

        const mgr = new Mgr();
        assert.equal(mgr._startUIUpdateLoop(), false, `${kind}: _startUIUpdateLoop must return false when anchor missing`);
        mgr.setupFloatingButtons();
        assert.equal(readyCalls.length, 0, `${kind}: setupFloatingButtons must NOT emit ready when anchor missing`);
        assert.equal(mgr._uiUpdateLoopId, undefined, `${kind}: failed start must leave _uiUpdateLoopId unset for retry`);

        // Retry after anchor loads
        win.NekoAvatar3DUIAnchor = {
            createController(cfg) {
                const ctrl = { markDirty() {}, stop() {} };
                cfg.manager._uiUpdateLoopId = 1;
                cfg.manager._uiAnchorController = ctrl;
                return ctrl;
            }
        };
        mgr.setupFloatingButtons();
        assert.equal(readyCalls.length, 1, `${kind}: retry after anchor loads must emit ready once`);
        assert.equal(readyCalls[0].kind, kind);
        assert.equal(mgr._startUIUpdateLoop(), true, `${kind}: already-running _startUIUpdateLoop must return true`);
    }
});

test('Tutorial skip/exit clears yui-guide-preparing token on live2d-floating-buttons via both clearTutorialLive2dPreparingStyles and tutorialProtectionTimer exit', () => {
    const sb = createGateSandbox({ loadDrag: true });
    const gate = sb.window.NekoPointerGate;
    const rules = sb.getRules();
    const toolbar = createFakeElement('div', { id: 'live2d-floating-buttons' });
    sb.body.appendChild(toolbar);

    // 1. Extract and execute clearTutorialLive2dPreparingStyles() from static/tutorial/core/universal-manager.js
    const umSrc = fs.readFileSync(path.join(PROJECT_ROOT, 'static/tutorial/core/universal-manager.js'), 'utf8');
    const fnStart = umSrc.indexOf('    clearTutorialLive2dPreparingStyles() {');
    const fnEnd = umSrc.indexOf('    restoreTutorialLive2dDisplayState(', fnStart);
    assert.ok(fnStart !== -1 && fnEnd > fnStart, 'clearTutorialLive2dPreparingStyles must exist in universal-manager.js');
    const methodSrc = umSrc.slice(fnStart, fnEnd);

    const umWin = {
        NekoPointerGate: gate,
        nekoYuiGuideAvatarCornerPeekActive: false
    };
    const umDoc = {
        body: sb.body,
        getElementById: (id) => (id === 'live2d-floating-buttons' ? toolbar : null)
    };
    const umCtx = vm.createContext({ window: umWin, document: umDoc });
    const umHelper = vm.runInContext(`({ ${methodSrc} })`, umCtx);

    // Simulate user skipping tutorial while toolbar holds yui-guide-preparing + legacy inline styles
    toolbar.dataset.yuiGuideForcedHidden = 'true';
    toolbar.style.setProperty('display', 'none', 'important');
    toolbar.style.setProperty('visibility', 'hidden', 'important');
    toolbar.style.setProperty('opacity', '0', 'important');
    toolbar.style.setProperty('pointer-events', 'none', 'important');
    gate.blockElement(toolbar, 'yui-guide-preparing');
    assert.equal(computePointerEvents(toolbar, rules), 'none');

    umHelper.clearTutorialLive2dPreparingStyles();
    assert.equal(toolbar.dataset.yuiGuideForcedHidden, undefined, 'skip exit must clear yuiGuideForcedHidden');
    assert.equal(gate.isElementBlocked(toolbar, 'yui-guide-preparing'), false, 'skip exit must release yui-guide-preparing token');
    assert.equal(toolbar.hasAttribute('data-neko-pe-blocked'), false, 'toolbar must not remain blocked when no other token exists');
    assert.equal(computePointerEvents(toolbar, rules), 'auto', 'toolbar must be clickable again after tutorial skip');

    // Unrelated blocker token (e.g. live2d-peek) must survive skip exit, and releasing it later must yield auto
    toolbar.dataset.yuiGuideForcedHidden = 'true';
    toolbar.style.setProperty('pointer-events', 'none', 'important');
    gate.blockElement(toolbar, 'yui-guide-preparing');
    gate.blockElement(toolbar, 'live2d-peek');
    umHelper.clearTutorialLive2dPreparingStyles();
    assert.equal(gate.isElementBlocked(toolbar, 'yui-guide-preparing'), false);
    assert.equal(gate.isElementBlocked(toolbar, 'live2d-peek'), true, 'unrelated live2d-peek token must survive tutorial skip cleanup');
    assert.equal(computePointerEvents(toolbar, rules), 'none');
    gate.unblockElement(toolbar, 'live2d-peek');
    assert.equal(computePointerEvents(toolbar, rules), 'auto', 'clearing legacy inline none during skip lets subsequent unrelated unblock restore auto');

    // Inline `pointer-events: auto !important` (e.g. from yui-stage.js showAvatarMotionFloatingButtons)
    // must be downgraded to non-important `auto` so body.neko-model-dragging can still suppress it.
    toolbar.style.setProperty('pointer-events', 'auto', 'important');
    umHelper.clearTutorialLive2dPreparingStyles();
    assert.equal(toolbar.style.getPropertyValue('pointer-events'), 'auto');
    assert.equal(toolbar.style.getPropertyPriority('pointer-events'), '', 'clearTutorialLive2dPreparingStyles must downgrade auto !important to normal auto');
    assert.equal(computePointerEvents(toolbar, rules), 'auto');
    gate.acquireScope('neko-model-dragging', 'drag-test', sb.body);
    assert.equal(computePointerEvents(toolbar, rules), 'none', 'body.neko-model-dragging must suppress toolbar after auto !important downgrade');
    gate.releaseScope('neko-model-dragging', 'drag-test', sb.body);
    assert.equal(computePointerEvents(toolbar, rules), 'auto');

    // 2. Verify live2d-ui-buttons.js tutorialProtectionTimer also releases yui-guide-preparing when window.isInTutorial flips false
    const live2dSrc = fs.readFileSync(path.join(PROJECT_ROOT, 'static/live2d/live2d-ui-buttons.js'), 'utf8');
    const intervals = new Map();
    let intervalSeq = 1;
    let clearedIntervals = 0;
    const l2dToolbar = createFakeElement('div', { id: 'live2d-floating-buttons' });
    const l2dCanvas = createFakeElement('canvas', { id: 'live2d-canvas' });
    const l2dChatRoot = createFakeElement('div', { id: 'react-chat-window-root' });
    sb.body.appendChild(l2dToolbar);
    sb.body.appendChild(l2dCanvas);
    sb.body.appendChild(l2dChatRoot);
    const l2dWin = {
        innerWidth: 1280,
        innerHeight: 720,
        isInTutorial: true,
        nekoYuiGuideLive2dPreparing: true,
        isNekoYuiGuideFloatingToolbarSuppressed: () => false,
        NekoPointerGate: gate,
        isMobileWidth: () => false,
        getComputedStyle: (el) => ({ display: el.style.display || 'none' }),
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent() {}
    };
    l2dWin.window = l2dWin;
    const l2dDoc = {
        body: sb.body,
        getElementById: (id) => {
            if (id === 'live2d-floating-buttons') return l2dToolbar;
            if (id === 'live2d-canvas') return l2dCanvas;
            if (id === 'react-chat-window-root') return l2dChatRoot;
            return null;
        },
        querySelectorAll: () => [],
        createElement: (tag) => createFakeElement(tag),
        addEventListener() {},
        removeEventListener() {}
    };
    function L2DMgr() {
        this._uiWindowHandlers = [];
        this._floatingButtons = {};
        this.pixi_app = { ticker: { add() {}, remove() {} } };
    }
    const l2dCtx = vm.createContext({
        window: l2dWin,
        document: l2dDoc,
        console: { log() {}, warn() {}, error() {} },
        CustomEvent: class CustomEvent { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
        setTimeout: () => 1,
        clearTimeout() {},
        setInterval: (cb) => {
            const id = intervalSeq++;
            intervals.set(id, cb);
            return id;
        },
        clearInterval: (id) => {
            if (intervals.delete(id)) clearedIntervals++;
        },
        isMobileWidth: () => false,
        getComputedStyle: l2dWin.getComputedStyle,
        Live2DManager: L2DMgr,
        AvatarButtonMixin: {
            apply(proto) {
                proto._avatarButtonOptions = { popupPrefix: 'live2d' };
                proto.setupFloatingButtonsBase = function () {
                    this._floatingButtonsContainer = l2dToolbar;
                    return l2dToolbar;
                };
                proto.syncResponsiveButtonVisibility = function () {};
                proto.getDefaultButtonConfigs = function () { return []; };
                proto.createButtonElement = function () {
                    return { btnWrapper: createFakeElement('div'), btn: createFakeElement('button'), imgOff: createFakeElement('img'), imgOn: createFakeElement('img') };
                };
                proto.createReturnButton = function () { return createFakeElement('div'); };
                proto._addReturnButtonBreathingAnimation = function () {};
                proto._syncButtonStatesWithGlobalState = function () {};
                proto.closeAllPopups = function () {};
            }
        }
    });
    vm.runInContext(live2dSrc, l2dCtx, { filename: 'live2d-ui-buttons.js' });
    const l2dMgr = new L2DMgr();
    l2dMgr.setupFloatingButtons({ getBounds: () => ({ x: 0, y: 0, width: 200, height: 300 }) });
    const protectionTick = intervals.get(l2dMgr.tutorialProtectionTimer);
    assert.equal(typeof protectionTick, 'function', 'tutorialProtectionTimer must be scheduled');

    // First tick while preparing acquires yui-guide-preparing
    protectionTick();
    assert.equal(gate.isElementBlocked(l2dToolbar, 'yui-guide-preparing'), true);

    // Tutorial exits directly without calling clearTutorialLive2dPreparingStyles
    l2dWin.nekoYuiGuideLive2dPreparing = false;
    l2dWin.isInTutorial = false;
    protectionTick();
    assert.equal(gate.isElementBlocked(l2dToolbar, 'yui-guide-preparing'), false, 'tutorialProtectionTimer exit must release yui-guide-preparing before stopping');
    assert.equal(l2dToolbar.hasAttribute('data-neko-pe-blocked'), false);
    assert.equal(computePointerEvents(l2dToolbar, rules), 'auto');
    assert.equal(clearedIntervals, 1, 'tutorialProtectionTimer must still clear itself after cleanup');
});

test('Model manager runtime-loaders isolates optional avatar-3d-ui-anchor load failures without blocking VRM/MMD preview, while required module failures still fail', async () => {
    const loaderSrc = fs.readFileSync(path.join(PROJECT_ROOT, 'static/js/model_manager/runtime-loaders.js'), 'utf8');

    async function runLoaderScenario(shouldFailSrc) {
        const events = [];
        const warnings = [];
        const errors = [];
        const appendedScripts = [];
        const win = {
            THREE: {},
            addEventListener() {},
            removeEventListener() {},
            dispatchEvent(evt) { events.push({ type: evt.type, detail: evt.detail }); }
        };
        win.window = win;
        const doc = {
            querySelector(sel) {
                const match = /^script\[src\^="([^"]+)"\]$/.exec(sel);
                if (!match) return null;
                return appendedScripts.find(s => s.src.startsWith(match[1])) || null;
            },
            createElement() {
                return { src: '', onload: null, onerror: null };
            },
            body: {
                appendChild(script) {
                    appendedScripts.push(script);
                    queueMicrotask(() => {
                        const base = script.src.split('?')[0];
                        if (shouldFailSrc(base)) {
                            if (typeof script.onerror === 'function') script.onerror();
                        } else if (typeof script.onload === 'function') {
                            script.onload();
                        }
                    });
                }
            }
        };
        const ctx = vm.createContext({
            window: win,
            document: doc,
            console: {
                log() {},
                warn(...args) { warnings.push(args.join(' ')); },
                error(...args) { errors.push(args.join(' ')); }
            },
            CustomEvent: class CustomEvent { constructor(t, o) { this.type = t; this.detail = o && o.detail; } }
        });
        vm.runInContext(loaderSrc, ctx, { filename: 'runtime-loaders.js' });
        for (let i = 0; i < 60; i++) {
            await new Promise(r => setImmediate(r));
            const types = new Set(events.map(e => e.type));
            if ((types.has('vrm-modules-ready') || types.has('vrm-modules-failed')) &&
                (types.has('mmd-modules-ready') || types.has('mmd-modules-failed'))) {
                break;
            }
        }
        return { win, events, warnings, errors };
    }

    // (a) Optional avatar-3d-ui-anchor.js fails -> both VRM and MMD preview chains still emit ready
    const optFail = await runLoaderScenario(base => base === '/static/avatar/avatar-3d-ui-anchor.js');
    const optTypes = optFail.events.map(e => e.type);
    assert.ok(optTypes.includes('vrm-modules-ready'), 'anchor script failure must not block vrm-modules-ready');
    assert.ok(optTypes.includes('mmd-modules-ready'), 'anchor script failure must not block mmd-modules-ready');
    assert.ok(!optTypes.includes('vrm-modules-failed'), 'anchor script failure must not emit vrm-modules-failed');
    assert.ok(!optTypes.includes('mmd-modules-failed'), 'anchor script failure must not emit mmd-modules-failed');
    assert.equal(optFail.win.mmdModuleLoaded, true);
    assert.ok(optFail.warnings.some(w => w.includes('avatar-3d-ui-anchor.js')), 'optional anchor failure must still log warning');

    // (b) Required core modules fail -> both chains still emit failed events with the failing module
    const reqFail = await runLoaderScenario(base => base === '/static/vrm/vrm-core.js' || base === '/static/mmd/mmd-core.js');
    const vrmFailEvt = reqFail.events.find(e => e.type === 'vrm-modules-failed');
    const mmdFailEvt = reqFail.events.find(e => e.type === 'mmd-modules-failed');
    assert.ok(vrmFailEvt && vrmFailEvt.detail.failedModules.includes('/static/vrm/vrm-core.js'), 'required VRM module failure must emit vrm-modules-failed');
    assert.ok(mmdFailEvt && mmdFailEvt.detail.failedModules.includes('/static/mmd/mmd-core.js'), 'required MMD module failure must emit mmd-modules-failed');
    assert.equal(reqFail.win.mmdModuleLoaded, false);
});

test('clearGoodbyePointerBlocks preserves locked Live2D inline pointer-events: none across showCurrentModel while clearing genuine goodbye blocks', async () => {
    const sb = createGateSandbox();
    const gate = sb.window.NekoPointerGate;
    const rules = sb.getRules();

    const live2dContainer = createFakeElement('div', { id: 'live2d-container' });
    const live2dCanvas = createFakeElement('canvas', { id: 'live2d-canvas' });
    live2dContainer.appendChild(live2dCanvas);
    const vrmContainer = createFakeElement('div', { id: 'vrm-container' });
    const vrmCanvas = createFakeElement('canvas', { id: 'vrm-canvas' });
    vrmContainer.appendChild(vrmCanvas);
    const mmdContainer = createFakeElement('div', { id: 'mmd-container' });
    const mmdCanvas = createFakeElement('canvas', { id: 'mmd-canvas' });
    mmdContainer.appendChild(mmdCanvas);
    const pngtuberContainer = createFakeElement('div', { id: 'pngtuber-container' });
    const pngtuberImage = createFakeElement('img', { className: 'pngtuber-image' });
    pngtuberContainer.appendChild(pngtuberImage);
    const live2dPopup = createFakeElement('div', { id: 'live2d-popup-settings', className: 'live2d-popup' });
    sb.body.appendChild(live2dContainer);
    sb.body.appendChild(vrmContainer);
    sb.body.appendChild(mmdContainer);
    sb.body.appendChild(pngtuberContainer);
    sb.body.appendChild(live2dPopup);

    pngtuberContainer.querySelector = (sel) => (sel === '.pngtuber-image' ? pngtuberImage : null);

    const byId = new Map([
        ['live2d-canvas', live2dCanvas],
        ['vrm-container', vrmContainer],
        ['vrm-canvas', vrmCanvas],
        ['mmd-container', mmdContainer],
        ['mmd-canvas', mmdCanvas],
        ['pngtuber-container', pngtuberContainer],
        ['live2d-popup-settings', live2dPopup]
    ]);

    const listeners = new Map();
    const win = {
        NekoPointerGate: gate,
        appUi: {},
        appState: {},
        appConst: {},
        appUtils: {},
        lanlan_config: { lanlan_name: 'neko' },
        live2dManager: { _goodbyeClicked: false, isLocked: true },
        vrmManager: { _goodbyeClicked: false, currentModel: null },
        mmdManager: { _goodbyeClicked: false, currentModel: null },
        pngtuberManager: { _goodbyeClicked: false },
        innerWidth: 1280,
        innerHeight: 720,
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(fn);
        },
        removeEventListener() {},
        dispatchEvent(evt) {
            const list = listeners.get(evt.type) || [];
            list.forEach((fn) => fn(evt));
        }
    };
    win.window = win;

    const doc = {
        body: sb.body,
        getElementById: (id) => byId.get(id) || null,
        querySelector: () => null,
        querySelectorAll: (sel) => {
            if (sel === '[id^="live2d-popup-"]') return [live2dPopup];
            return [];
        },
        addEventListener() {},
        removeEventListener() {}
    };

    const { runMigratedPartInContext } = require(path.join(PROJECT_ROOT, 'static/app-part-test-utils.cjs'));
    let fetchCalls = 0;
    const ctx = vm.createContext({
        window: win,
        document: doc,
        lanlan_config: win.lanlan_config,
        console: { log() {}, warn() {}, error() {} },
        setTimeout,
        clearTimeout,
        requestAnimationFrame: (cb) => setTimeout(cb, 0),
        cancelAnimationFrame: clearTimeout,
        CustomEvent: class CustomEvent { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
        fetch: async () => {
            fetchCalls += 1;
            return { ok: false, json: async () => ({}) };
        }
    });
    const rt = { mod: {}, S: {} };
    runMigratedPartInContext('static/app/app-ui/surface-floating-controls.js', ctx, { repoRoot: PROJECT_ROOT }).initSurfaceFloatingControls(rt);
    runMigratedPartInContext('static/app/app-ui/model-display.js', ctx, { repoRoot: PROJECT_ROOT }).initModelDisplay(rt);

    const I = rt;
    I.ensureModelViewportReadyBeforeShowCurrentModel = async () => ({ ready: true });

    // (a) Live2D locked (inline pointer-events: none written by live2d-interaction.js:1216, NO 'goodbye' token)
    //     + non-goodbye inline none on vrm-canvas, .pngtuber-image, popup
    live2dCanvas.style.pointerEvents = 'none';
    vrmCanvas.style.pointerEvents = 'none';
    pngtuberImage.style.pointerEvents = 'none';
    live2dPopup.style.pointerEvents = 'none';
    pngtuberContainer.style.setProperty('pointer-events', 'none', 'important');

    // Run showCurrentModel() cancelling right after clearGoodbyePointerBlocks() (or via neko:goodbye-state-cleared)
    let checks = 0;
    await I.showCurrentModel({
        isCurrent: () => {
            checks += 1;
            // True for initial guard + viewport ready, false right after fetch so showLive2d does not overwrite
            return checks <= 2;
        }
    });
    assert.equal(fetchCalls, 1, 'showCurrentModel must reach fetch after clearGoodbyePointerBlocks');
    assert.equal(live2dCanvas.style.getPropertyValue('pointer-events'), 'none', 'locked live2d-canvas inline pointer-events: none must survive showCurrentModel');
    assert.equal(computePointerEvents(live2dCanvas, rules), 'none', 'locked live2d-canvas must remain click-through');
    assert.equal(vrmCanvas.style.getPropertyValue('pointer-events'), 'none', 'non-goodbye vrm-canvas inline none must survive');
    assert.equal(pngtuberImage.style.getPropertyValue('pointer-events'), 'none', 'non-goodbye .pngtuber-image inline none must survive');
    assert.equal(live2dPopup.style.getPropertyValue('pointer-events'), 'none', 'non-goodbye popup inline none must survive');

    // Dispatching neko:goodbye-state-cleared must also preserve non-goodbye inline none
    win.dispatchEvent({ type: 'neko:goodbye-state-cleared' });
    assert.equal(live2dCanvas.style.getPropertyValue('pointer-events'), 'none', 'locked live2d-canvas must survive neko:goodbye-state-cleared');

    // (b) Genuine goodbye flow: elements holding 'goodbye' token + legacy inline none MUST be cleared on return,
    //     while #pngtuber-container root passthrough and unrelated tokens (e.g. sidepanel-guard) remain intact.
    I.setGoodbyePointerBlocked(live2dCanvas, true);
    I.setGoodbyePointerBlocked(pngtuberContainer, true);
    I.setGoodbyePointerBlocked(pngtuberImage, true);
    I.setGoodbyePointerBlocked(live2dPopup, true);
    gate.blockElement(live2dPopup, 'sidepanel-guard');
    assert.equal(gate.isElementBlocked(live2dCanvas, 'goodbye'), true);

    I.clearGoodbyePointerBlocks();
    assert.equal(gate.isElementBlocked(live2dCanvas, 'goodbye'), false, 'genuine goodbye token must be cleared on live2d-canvas');
    assert.equal(live2dCanvas.hasAttribute('data-neko-pe-blocked'), false);
    assert.equal(live2dCanvas.style.getPropertyValue('pointer-events'), '', 'legacy inline none must be cleared when live2d-canvas held goodbye');
    assert.equal(gate.isElementBlocked(pngtuberImage, 'goodbye'), false);
    assert.equal(pngtuberImage.style.getPropertyValue('pointer-events'), '', 'legacy inline none must be cleared when .pngtuber-image held goodbye');
    assert.equal(computePointerEvents(pngtuberImage, rules), 'auto');

    // Active unlocked live2d-canvas (inline auto) blocked by goodbye must return to auto on clearGoodbyePointerBlocks
    live2dCanvas.style.pointerEvents = 'auto';
    I.setGoodbyePointerBlocked(live2dCanvas, true);
    assert.equal(computePointerEvents(live2dCanvas, rules), 'none');
    I.clearGoodbyePointerBlocks();
    assert.equal(live2dCanvas.style.getPropertyValue('pointer-events'), 'auto');
    assert.equal(computePointerEvents(live2dCanvas, rules), 'auto');
    assert.equal(gate.isElementBlocked(pngtuberContainer, 'goodbye'), false);
    assert.equal(pngtuberContainer.style.getPropertyValue('pointer-events'), 'none', '#pngtuber-container root passthrough must remain none');
    assert.equal(pngtuberContainer.style.getPropertyPriority('pointer-events'), 'important', '#pngtuber-container root passthrough priority must remain important');
    assert.equal(gate.isElementBlocked(live2dPopup, 'goodbye'), false, 'popup goodbye token must be cleared');
    assert.equal(gate.isElementBlocked(live2dPopup, 'sidepanel-guard'), true, 'unrelated popup sidepanel-guard token must survive clearGoodbyePointerBlocks');
    assert.equal(live2dPopup.style.getPropertyValue('pointer-events'), 'none', 'inline none must not be cleared while another token still blocks popup');

    // (c) Fallback mode without window.NekoPointerGate: locked live2d-canvas without data-neko-pe-blocked survives;
    //     goodbye-blocked live2d-canvas with data-neko-pe-blocked="true" is cleared.
    win.NekoPointerGate = null;
    live2dCanvas.style.pointerEvents = 'none';
    I.clearGoodbyePointerBlocks();
    assert.equal(live2dCanvas.style.getPropertyValue('pointer-events'), 'none', 'fallback mode must preserve locked live2d-canvas without goodbye marker');
    I.setGoodbyePointerBlocked(live2dCanvas, true);
    assert.equal(live2dCanvas.getAttribute('data-neko-pe-blocked'), 'true');
    I.clearGoodbyePointerBlocks();
    assert.equal(live2dCanvas.getAttribute('data-neko-pe-blocked'), null);
    assert.equal(live2dCanvas.style.getPropertyValue('pointer-events'), '', 'fallback mode must clear goodbye inline none when goodbye marker was present');
});
