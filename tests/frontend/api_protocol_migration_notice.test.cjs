// The settings page posts back only the protocol-migration notices the user has
// not seen yet: a notice inside the hidden custom-API section stays saved.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/api_key_settings.js'), 'utf8');

function sourceBetween(startMarker, endMarker) {
    const start = source.indexOf(startMarker);
    const end = source.indexOf(endMarker, start + startMarker.length);
    assert.ok(start >= 0 && end > start, `missing source range ${startMarker}`);
    return source.slice(start, end);
}

function createContext(visibleSlots) {
    const elements = new Map();
    const makeElement = (tag) => {
        const el = {
            tagName: tag, id: '', className: '', style: {}, attributes: {}, children: [], textContent: '',
            listeners: {}, parent: null,
        };
        el.setAttribute = (name, value) => { el.attributes[name] = value; };
        el.addEventListener = (name, fn) => { el.listeners[name] = fn; };
        el.appendChild = (child) => {
            child.parent = el;
            el.children.push(child);
            if (child.id) elements.set(child.id, child);
            return child;
        };
        el.remove = () => { elements.delete(el.id); };
        el.querySelector = (sel) => el.children.find(c => sel === `.${c.className}`) || null;
        el.getClientRects = () => {
            let node = el;
            while (node && !node.rowSlot) node = node.parent;
            return node && visibleSlots.has(node.rowSlot) ? [{}] : [];
        };
        return el;
    };
    for (const slot of ['conversation', 'memory']) {
        const row = makeElement('div');
        row.id = `${slot}ModelApiProtocolRow`;
        row.rowSlot = slot;
        elements.set(row.id, row);
    }
    const document = {
        getElementById: id => elements.get(id) || null,
        createElement: tag => makeElement(tag),
    };
    const context = vm.createContext({
        document,
        window: { t: key => key },
        API_PROTOCOL_MODEL_TYPES: ['conversation', 'memory'],
        translateOr: (key, fallback) => fallback,
        _assistApiProviders: { deepseek: {}, kimi: {} },
        getProviderInfo: () => null,
    });
    vm.runInContext([
        sourceBetween('let _apiProtocolMigrationNotices = [];', '// The protocol a custom text slot picked'),
        'globalThis.api = { applyApiProtocolMigrationNotices, apiProtocolMigrationNoticesPayload };',
    ].join('\n'), context);
    return { api: context.api, el: id => elements.get(id) };
}

const plain = value => JSON.parse(JSON.stringify(value));
const NOTICES = [{ slot: 'conversation', provider: 'deepseek' }, { slot: 'memory', provider: 'kimi' }];

test('no notices loaded: the save posts nothing about them', () => {
    const { api } = createContext(new Set(['conversation']));
    api.applyApiProtocolMigrationNotices([]);
    assert.deepEqual(plain(api.apiProtocolMigrationNoticesPayload()), {});
});

test('a notice the user saw is cleared, one in a hidden section is kept', () => {
    const { api } = createContext(new Set(['conversation']));
    api.applyApiProtocolMigrationNotices(NOTICES);
    assert.deepEqual(plain(api.apiProtocolMigrationNoticesPayload()), {
        apiProtocolMigrationNotices: [{ slot: 'memory', provider: 'kimi' }],
    });
});

test('all hidden: every notice is kept', () => {
    const { api } = createContext(new Set());
    api.applyApiProtocolMigrationNotices(NOTICES);
    assert.deepEqual(plain(api.apiProtocolMigrationNoticesPayload()), { apiProtocolMigrationNotices: NOTICES });
});

test('a dismissed notice is cleared', () => {
    const { api, el } = createContext(new Set());
    api.applyApiProtocolMigrationNotices(NOTICES);
    const box = el('memoryApiProtocolMigrationNotice');
    box.children.find(c => c.tagName === 'button').listeners.click();
    assert.deepEqual(plain(api.apiProtocolMigrationNoticesPayload()), {
        apiProtocolMigrationNotices: [{ slot: 'conversation', provider: 'deepseek' }],
    });
});
