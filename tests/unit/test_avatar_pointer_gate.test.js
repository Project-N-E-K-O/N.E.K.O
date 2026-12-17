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
    const checkedFiles = [
        'static/app/app-ui/model-display.js',
        'static/vrm/vrm-core.js',
        'static/mmd/mmd-core.js',
        'static/tutorial/core/universal-manager.js',
        'static/tutorial/yui-guide/director/avatar-rounds.js'
    ];
    for (const rel of checkedFiles) {
        const src = fs.readFileSync(path.join(PROJECT_ROOT, rel), 'utf8');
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
            resolveToolbarHeight: (_el, est) => buttonsContainer._nkToolbarSize.height || est,
            getToolbarScale: () => 1,
            resolveToolbarLeft: (_el, box) => box.right + 12,
            getToolbarLockReserve: () => 40,
            resolveLockIconPosition: () => ({ left: state.bounds.right + 12, top: state.bounds.bottom - 40 })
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
