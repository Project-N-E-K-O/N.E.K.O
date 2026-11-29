const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/asr_slot_settings.js'), 'utf8');
const MASK = '__NEKO_SECRET_MASKED__';

const VENDORS = [
    { key: 'openai', default_url: 'https://api.openai.com/v1/audio/transcriptions', default_model: 'gpt-transcribe', url_editable: false, key_source: 'key_book', transports: ['request'] },
    { key: 'qwen', default_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions', default_model: 'qwen3-asr-flash', url_editable: false, key_source: 'key_book', transports: ['request'] },
    { key: 'custom', default_url: '', default_model: '', url_editable: true, key_source: 'slot', transports: ['request'] },
];

function element(extra = {}) {
    return {
        value: '', textContent: '', hidden: false, disabled: false, readOnly: false, placeholder: '',
        dataset: {}, style: {}, listeners: {},
        addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
        ...extra,
    };
}

function selectElement() {
    return element({
        options: [],
        appendChild(option) { this.options.push(option); return option; },
        replaceChildren() { this.options = []; },
    });
}

function setup({ restricted = [], book = {}, fetchResult = { success: true }, fetchGate = null, masterSwitch = true } = {}) {
    const elements = {
        asrModelProvider: selectElement(),
        asrModelUrl: element(), asrModelId: element(), asrModelApiKey: element(),
        'asr-endpoint-fields': element(), 'asr-slot-hint': element(), 'asr-slot-status': element({ hidden: true }),
        asrSlotTestBtn: element(), asrSlotTestResult: element(),
        enableCustomApi: element({ checked: true }),
    };
    if (!masterSwitch) delete elements.enableCustomApi;
    const calls = { keyBookLinks: [], removedLinks: 0, fetches: [], pickerRefreshes: [] };
    const documentListeners = {};
    const context = vm.createContext({
        URL, AbortController, setTimeout, clearTimeout, JSON, Array, Object, Number, String,
        window: { addEventListener() {} },
        document: {
            readyState: 'complete',
            addEventListener(type, fn) { (documentListeners[type] ||= []).push(fn); },
            getElementById: id => elements[id] || null,
            createElement: () => ({}),
        },
        MASKED_SECRET_SENTINEL: MASK,
        _assistApiProviders: { openai: { name: 'OpenAI' }, qwen: { name: 'Qwen' } },
        appendModelProviderOption: (select, value) => select.appendChild({ value, textContent: value }),
        isProviderRestricted: key => restricted.includes(key),
        setSecretInputValue: (id, value) => { elements[id].value = value; },
        getRealKey: input => input.value,
        syncProviderSelectDropdowns: () => {},
        ensureKeyBookLink: (input, vendor) => calls.keyBookLinks.push(vendor),
        removeKeyBookLink: () => { calls.removedLinks += 1; },
        // A vendor missing from `book` has no Key Book field on the page.
        syncKeyFromBook: vendor => (Object.hasOwn(book, vendor) ? book[vendor] : null),
        buildCustomModelListRequest: (url, apiKey, modelType) => ({ body: { url, api_key: apiKey, model_type: modelType } }),
        buildProviderModelListRequest: (provider, apiKey) => ({ body: { provider_key: provider, api_key: apiKey } }),
        scheduleModelIdHintsRefresh: types => calls.pickerRefreshes.push(types),
        fetch: async (url, init) => {
            calls.fetches.push({ url, body: JSON.parse(init.body) });
            if (fetchGate) await fetchGate;
            return { ok: true, json: async () => fetchResult };
        },
    });
    vm.runInContext(source, context);
    context.populateAsrSlotVendors(VENDORS);
    // An event anywhere on the page, after the field's own handlers ran.
    const fireOnPage = (type, detail) => (documentListeners[type] || []).forEach(fn => fn({ type, detail }));
    return { elements, context, calls, fireOnPage };
}

const typeInto = (env, id) => (env.elements[id].listeners.input || []).forEach(fn => fn({ type: 'input' }));

const plain = value => JSON.parse(JSON.stringify(value));
const choose = (env, vendor) => {
    env.elements.asrModelProvider.value = vendor;
    env.context.onAsrSlotProviderChange();
};

test('dropdown offers follow, the served vendors in order, and hides restricted ones', () => {
    const { elements } = setup({ restricted: ['openai'] });
    assert.deepEqual(elements.asrModelProvider.options.map(o => o.value), ['follow_core', 'qwen', 'custom']);
});

test('a saved restricted or unknown choice is kept but not offered', () => {
    const env = setup({ restricted: ['openai'] });
    env.context.loadAsrSlotSettings({ asrModelProvider: 'openai', asrModelId: 'gpt-transcribe' });
    assert.equal(env.context.asrSlotSettingsPayload().asrModelProvider, 'openai');
    assert.equal(env.elements.asrModelProvider.options.find(o => o.value === 'openai').disabled, true);
    env.context.loadAsrSlotSettings({ asrModelProvider: 'future', asrModelUrl: ' https://x.example ', asrModelTransport: 'stream' });
    env.context.populateAsrSlotVendors(VENDORS);
    assert.deepEqual(plain(env.context.asrSlotSettingsPayload()), {
        asrModelProvider: 'future', asrModelTransport: 'stream',
        asrModelUrl: ' https://x.example ', asrModelId: '', asrModelApiKey: '',
    });
});

test('a vendor uses its fixed endpoint, default model and Key Book key', () => {
    const env = setup();
    env.elements.asrModelApiKey.value = 'typed-for-custom';
    choose(env, 'qwen');
    const { elements, context, calls } = env;
    assert.equal(elements.asrModelUrl.readOnly, true);
    assert.equal(elements.asrModelApiKey.disabled, true);
    assert.deepEqual(calls.keyBookLinks, ['qwen']);
    assert.deepEqual(plain(context.asrSlotSettingsPayload()), {
        asrModelProvider: 'qwen', asrModelTransport: 'request',
        asrModelUrl: VENDORS[1].default_url, asrModelId: 'qwen3-asr-flash', asrModelApiKey: '',
    });
    assert.equal(elements['asr-endpoint-fields'].style.display, '');
});

test('only follow and a custom endpoint show a hint', () => {
    const env = setup();
    const hint = env.elements['asr-slot-hint'];
    choose(env, 'follow_core');
    assert.equal(hint.hidden, false);
    assert.match(hint.textContent, /以前一样/);
    for (const vendor of ['qwen', 'openai']) {
        choose(env, vendor);
        assert.equal(hint.hidden, true, vendor);
        assert.equal(hint.textContent, '', vendor);
    }
    choose(env, 'custom');
    assert.equal(hint.hidden, false);
    assert.match(hint.textContent, /\/v1\/audio\/transcriptions/);
    assert.ok(!hint.textContent.includes('\n'));
    choose(env, 'follow_core');
    assert.equal(hint.hidden, false);
});

test('follow hides the fields and saves them empty', () => {
    const env = setup();
    env.context.loadAsrSlotSettings({ asrModelProvider: 'custom', asrModelUrl: 'http://lan:8081', asrModelApiKey: MASK, asrModelTransport: 'request' });
    choose(env, 'follow_core');
    assert.equal(env.elements['asr-endpoint-fields'].style.display, 'none');
    assert.deepEqual(plain(env.context.asrSlotSettingsPayload()), {
        asrModelProvider: 'follow_core', asrModelTransport: 'request',
        asrModelUrl: '', asrModelId: '', asrModelApiKey: '',
    });
    env.context.loadAsrSlotSettings({ asrModelProvider: 'custom' });
    env.context.resetAsrSlotSettings();
    assert.equal(env.context.asrSlotSettingsPayload().asrModelProvider, 'follow_core');
});

test('a custom endpoint keeps its masked key only at the saved address', () => {
    const env = setup();
    env.context.loadAsrSlotSettings({ asrModelProvider: 'custom', asrModelUrl: 'http://lan-box:8081/v1', asrModelId: 'gigaam-v3', asrModelApiKey: MASK });
    assert.equal(env.elements.asrModelUrl.readOnly, false);
    assert.equal(env.elements.asrModelApiKey.disabled, false);
    assert.equal(env.context.asrSlotSettingsPayload().asrModelApiKey, MASK);
    assert.equal(env.context.validateAsrSlotSettings(), null);
    // Same endpoint, other spelling: still the saved key.
    env.elements.asrModelUrl.value = 'http://LAN-BOX:8081/v1/audio/transcriptions/';
    assert.equal(env.context.validateAsrSlotSettings(), null);
    env.elements.asrModelUrl.value = 'http://other-box:8081/v1';
    assert.match(env.context.validateAsrSlotSettings(), /Key/);
    env.elements.asrModelApiKey.value = 'new-key';
    assert.equal(env.context.validateAsrSlotSettings(), null);
    env.elements.asrModelUrl.value = 'lan-box:8081';
    assert.match(env.context.validateAsrSlotSettings(), /http/);
});

test('a half-filled custom URL only blocks a save that runs the slot', () => {
    // The master switch hides the whole card; an error about a field the
    // user cannot see must not block turning the switch off.
    const env = setup();
    env.context.loadAsrSlotSettings({ asrModelProvider: 'custom', asrModelUrl: '', asrModelId: '', asrModelApiKey: '' });
    env.elements.asrModelUrl.value = '192.168.1.5:8081';
    assert.match(env.context.validateAsrSlotSettings(), /http/);
    env.elements.enableCustomApi.checked = false;
    assert.equal(env.context.validateAsrSlotSettings(), null);

    // A saved key still cannot follow a new address with the switch off.
    env.context.loadAsrSlotSettings({ asrModelProvider: 'custom', asrModelUrl: 'http://lan-box:8081/v1', asrModelId: 'gigaam-v3', asrModelApiKey: MASK });
    env.elements.asrModelUrl.value = 'http://other-box:8081/v1';
    assert.match(env.context.validateAsrSlotSettings(), /Key/);
});

test('a page without the master switch checks the slot as saveApiKey saves it: off', () => {
    const env = setup({ masterSwitch: false });
    env.context.loadAsrSlotSettings({ asrModelProvider: 'custom', asrModelUrl: '', asrModelId: '', asrModelApiKey: '' });
    env.elements.asrModelUrl.value = '192.168.1.5:8081';
    assert.equal(env.context.validateAsrSlotSettings(), null);
});

test('a half-filled draft with its key saves again until its URL changes', () => {
    // Saved with the switch off: the address is not usable yet, but leaving
    // it as it was moves the key nowhere.
    const env = setup();
    env.elements.enableCustomApi.checked = false;
    env.context.loadAsrSlotSettings({ asrModelProvider: 'custom', asrModelUrl: '192.168.1.5:8081', asrModelId: '', asrModelApiKey: MASK });
    assert.equal(env.context.validateAsrSlotSettings(), null);
    env.elements.asrModelUrl.value = '192.168.1.5:9090';
    assert.match(env.context.validateAsrSlotSettings(), /Key/);

    // An empty address is a draft too: unchanged, it keeps the key.
    env.context.loadAsrSlotSettings({ asrModelProvider: 'custom', asrModelUrl: '', asrModelId: '', asrModelApiKey: MASK });
    assert.equal(env.context.validateAsrSlotSettings(), null);
    env.elements.asrModelUrl.value = 'lan-box:8081';
    assert.match(env.context.validateAsrSlotSettings(), /Key/);
});

test('an unknown provider named like an Object property is kept as it was saved', () => {
    // The page lower-cases a saved provider, as the server does.
    for (const provider of ['constructor', '__proto__']) {
        const env = setup();
        const saved = {
            asrModelProvider: provider, asrModelTransport: 'stream',
            asrModelUrl: 'https://x.example/v1', asrModelId: 'm1', asrModelApiKey: MASK,
        };
        env.context.loadAsrSlotSettings(saved);
        env.context.populateAsrSlotVendors(VENDORS);
        const options = env.elements.asrModelProvider.options.filter(o => o.value === provider);
        assert.deepEqual(options.map(o => o.textContent), [provider], provider);
        assert.equal(env.elements.asrModelUrl.readOnly, false, provider);
        assert.equal(env.elements.asrModelApiKey.disabled, false, provider);
        assert.deepEqual(plain(env.context.asrSlotSettingsPayload()), saved, provider);
    }
});

test('a custom URL is trimmed, checked and sent as the server strips it', () => {
    const env = setup();
    env.context.loadAsrSlotSettings({ asrModelProvider: 'custom', asrModelUrl: '', asrModelId: '', asrModelApiKey: '' });
    // U+0085 is whitespace to the server only: trimmed off, the URL is fine.
    env.elements.asrModelUrl.value = '\u0085http://lan-box:8081/v1\u0085';
    assert.equal(env.context.validateAsrSlotSettings(), null);
    assert.equal(env.context.asrSlotSettingsPayload().asrModelUrl, 'http://lan-box:8081/v1');
    assert.equal(env.context.asrSlotTestRequestBody().url, 'http://lan-box:8081/v1');
    // U+FEFF is whitespace to JS only: the server keeps it and refuses the URL.
    env.elements.asrModelUrl.value = '\ufeffhttp://lan-box:8081/v1';
    assert.match(env.context.validateAsrSlotSettings(), /http/);
    assert.equal(env.context.asrSlotSettingsPayload().asrModelUrl, '\ufeffhttp://lan-box:8081/v1');
});

test('a saved provider is matched the way the server reads it', () => {
    const env = setup();
    env.context.loadAsrSlotSettings({ asrModelProvider: ' CUSTOM ', asrModelUrl: 'lan-box:8081', asrModelId: '', asrModelApiKey: '' });
    assert.equal(env.elements.asrModelProvider.value, 'custom');
    assert.equal(env.elements.asrModelProvider.options.filter(o => o.value.toLowerCase() === 'custom').length, 1);
    // Known as custom, so its URL is checked before saving.
    assert.match(env.context.validateAsrSlotSettings(), /http/);
});

test('a masked key follows the same endpoint rule as the server', () => {
    // utils/http/url.py endpoint_identity: one trailing dot on a DNS name is
    // the same host, a default port is no port; anything else is another one.
    const env = setup();
    env.context.loadAsrSlotSettings({ asrModelProvider: 'custom', asrModelUrl: 'http://asr.example:8081/v1', asrModelId: 'gigaam-v3', asrModelApiKey: MASK });
    for (const same of ['http://asr.example.:8081/v1', 'http://ASR.Example.:8081/v1/']) {
        env.elements.asrModelUrl.value = same;
        assert.equal(env.context.validateAsrSlotSettings(), null, same);
    }
    for (const other of ['http://asr.example..:8081/v1', 'http://asr.example.:8082/v1', 'http://asr.example.:8081/v2', 'http://asr.example.:8081/v1?tenant=b']) {
        env.elements.asrModelUrl.value = other;
        assert.match(env.context.validateAsrSlotSettings(), /Key/, other);
    }
    env.context.loadAsrSlotSettings({ asrModelProvider: 'custom', asrModelUrl: 'https://asr.example/v1', asrModelId: 'gigaam-v3', asrModelApiKey: MASK });
    env.elements.asrModelUrl.value = 'https://asr.example.:443/v1';
    assert.equal(env.context.validateAsrSlotSettings(), null);
});

test('model picker asks the server for ASR-tagged models', () => {
    const env = setup({ book: { openai: 'book-key' } });
    assert.equal(env.context.resolveAsrModelPickerRequest().reason, 'follow');
    choose(env, 'openai');
    assert.deepEqual(plain(env.context.resolveAsrModelPickerRequest()), {
        body: { provider_key: 'openai', api_key: 'book-key', model_type: 'asr' },
    });
    choose(env, 'custom');
    env.elements.asrModelUrl.value = ' http://lan:8081 ';
    env.elements.asrModelApiKey.value = 'k';
    assert.deepEqual(plain(env.context.resolveAsrModelPickerRequest()), {
        body: { url: 'http://lan:8081', api_key: 'k', model_type: 'asr' },
    });
});

test('saved availability shows a warning until the slot is edited', () => {
    const env = setup();
    env.context.loadAsrSlotSettings({ asrModelProvider: 'qwen', asrSlotActive: true, asrSlotProvider: 'qwen', asrSlotAvailability: 'missing_credentials' });
    const box = env.elements['asr-slot-status'];
    assert.equal(box.hidden, false);
    assert.match(box.textContent, /Qwen/);
    choose(env, 'openai');
    assert.equal(box.hidden, true);
    env.context.loadAsrSlotSettings({ asrModelProvider: 'qwen', asrSlotActive: true, asrSlotAvailability: 'implemented' });
    assert.equal(box.hidden, true);
});

test('test button sends the vendor Key Book key or the custom endpoint', async () => {
    const env = setup({ book: { qwen: 'book-key' }, fetchResult: { success: false, error_code: 'auth_failed' } });
    choose(env, 'qwen');
    await env.context.testAsrSlotConnectivity();
    assert.deepEqual(env.calls.fetches.at(-1), {
        url: '/api/config/test_asr_connectivity',
        body: { provider_key: 'qwen', url: '', api_key: 'book-key', model: 'qwen3-asr-flash' },
    });
    assert.equal(env.elements.asrSlotTestResult.dataset.state, 'failed');
    assert.match(env.elements.asrSlotTestResult.textContent, /API Key/);

    choose(env, 'custom');
    env.elements.asrModelUrl.value = 'no-scheme:8081';
    await env.context.testAsrSlotConnectivity();
    assert.equal(env.calls.fetches.length, 1, 'an unusable URL is not sent');
    env.elements.asrModelUrl.value = 'http://lan:8081';
    env.elements.asrModelId.value = 'gigaam-v3';
    await env.context.testAsrSlotConnectivity();
    assert.deepEqual(env.calls.fetches.at(-1).body, { provider_key: 'custom', url: 'http://lan:8081', api_key: '', model: 'gigaam-v3' });
});

test('a vendor without a Key Book field tests and lists models with its saved key', async () => {
    // Mainland users get no Key Book field for restricted vendors, yet a slot
    // saved earlier can still name one.
    const book = { qwen: '' };
    const env = setup({ restricted: ['openai'], book, fetchResult: { success: true } });
    env.context.loadAsrSlotSettings({ asrModelProvider: 'openai', asrModelId: 'gpt-transcribe' });
    await env.context.testAsrSlotConnectivity();
    assert.equal(env.calls.fetches.at(-1).body.api_key, MASK);
    assert.equal(env.context.resolveAsrModelPickerRequest().body.api_key, MASK);

    // A field that is there but cleared is an empty key, not the saved one.
    choose(env, 'qwen');
    await env.context.testAsrSlotConnectivity();
    assert.equal(env.calls.fetches.at(-1).body.api_key, '');
    assert.equal(env.context.resolveAsrModelPickerRequest().body.api_key, '');

    // A typed or masked field is sent as it is.
    for (const value of ['typed-key', MASK]) {
        book.qwen = value;
        await env.context.testAsrSlotConnectivity();
        assert.equal(env.calls.fetches.at(-1).body.api_key, value);
        assert.equal(env.context.resolveAsrModelPickerRequest().body.api_key, value);
    }
});

test('the address hint goes away once the address is fixed', () => {
    const env = setup();
    choose(env, 'custom');
    const result = env.elements.asrSlotTestResult;
    env.elements.asrModelUrl.value = 'no-scheme:8081';
    env.context.testAsrSlotConnectivity();
    assert.equal(result.dataset.state, 'failed');
    assert.match(result.textContent, /http/);

    // The request trims the address, so a trailing space keeps the hint.
    env.elements.asrModelUrl.value = 'no-scheme:8081 ';
    typeInto(env, 'asrModelUrl');
    assert.equal(result.dataset.state, 'failed');

    env.elements.asrModelUrl.value = 'http://lan:8081';
    typeInto(env, 'asrModelUrl');
    assert.equal(result.dataset.state, '');
    assert.equal(result.textContent, '');
    assert.equal(env.calls.fetches.length, 0);
});

test('a test result that arrives after the slot changed is dropped', async () => {
    const env = setup({ fetchResult: { success: true } });
    choose(env, 'openai');
    const pending = env.context.testAsrSlotConnectivity();
    choose(env, 'qwen');
    await pending;
    assert.equal(env.elements.asrSlotTestResult.textContent, '');
});

// The ASR card is outside MODEL_TYPES, so nothing else refreshes its picker.
test('every change the ASR model picker depends on refreshes that picker', () => {
    const env = setup();
    const refreshedSince = mark => env.calls.pickerRefreshes.length > mark;
    let mark = env.calls.pickerRefreshes.length;

    env.context.loadAsrSlotSettings({ asrModelProvider: 'follow_core' });
    assert.ok(refreshedSince(mark), 'loading the saved slot');
    assert.equal(env.context.resolveAsrModelPickerRequest().reason, 'follow');

    mark = env.calls.pickerRefreshes.length;
    choose(env, 'qwen');
    assert.ok(refreshedSince(mark), 'follow -> named vendor');
    assert.ok(env.context.resolveAsrModelPickerRequest().body);

    choose(env, 'custom');
    mark = env.calls.pickerRefreshes.length;
    env.elements.asrModelUrl.value = 'http://lan:8081';
    typeInto(env, 'asrModelUrl');
    assert.ok(refreshedSince(mark), 'typing the custom URL');
    mark = env.calls.pickerRefreshes.length;
    env.elements.asrModelApiKey.value = 'k';
    typeInto(env, 'asrModelApiKey');
    assert.ok(refreshedSince(mark), 'typing the custom key');

    mark = env.calls.pickerRefreshes.length;
    env.context.resetAsrSlotSettings();
    assert.ok(refreshedSince(mark), 'resetting to follow');

    mark = env.calls.pickerRefreshes.length;
    env.context.loadAsrSlotSettings({ asrModelProvider: 'retired_vendor' });
    assert.ok(refreshedSince(mark), 'loading a provider the server no longer lists');

    // Only the ASR picker: the other slots keep their own refresh rules.
    assert.deepEqual(plain(env.calls.pickerRefreshes), env.calls.pickerRefreshes.map(() => ['asr']));
});

test('a test result goes away when the Key Book key it used changes', async () => {
    const book = { qwen: 'key-1' };
    const env = setup({ book, fetchResult: { success: true } });
    choose(env, 'qwen');
    await env.context.testAsrSlotConnectivity();
    const result = env.elements.asrSlotTestResult;
    assert.equal(result.dataset.state, 'ok');

    // Unrelated edits elsewhere on the page keep it.
    env.fireOnPage('input');
    env.fireOnPage('change');
    assert.equal(result.dataset.state, 'ok');

    book.qwen = 'key-2';
    env.fireOnPage('input');
    assert.equal(result.textContent, '');
    assert.equal(result.dataset.state, '');
});

test('a key written into the Key Book from code clears the result it made stale', async () => {
    // The Core key reaches the Key Book only after a debounce, through
    // syncKeyToBook: the input event fires while the book still holds the
    // old key, and the write itself fires none, only neko:key-book-synced.
    const book = { qwen: 'key-1', openai: 'key-o' };
    const env = setup({ book, fetchResult: { success: true } });
    choose(env, 'qwen');
    await env.context.testAsrSlotConnectivity();
    const result = env.elements.asrSlotTestResult;
    assert.equal(result.dataset.state, 'ok');

    env.fireOnPage('input');  // typing in the Core key field, not synced yet
    assert.equal(result.dataset.state, 'ok');
    book.openai = 'key-o2';   // another vendor's key synced: not this result's
    env.fireOnPage('neko:key-book-synced', { providerKey: 'openai' });
    assert.equal(result.dataset.state, 'ok');

    book.qwen = 'key-2';
    env.fireOnPage('neko:key-book-synced', { providerKey: 'qwen' });
    assert.equal(result.textContent, '');
    assert.equal(result.dataset.state, '');
});

test('a language switch restoring the Key Book keeps a result that still holds', async () => {
    // The switch rebuilds the Key Book empty and restores it vendor by
    // vendor; another vendor's restore arrives while this one is still empty.
    const book = { qwen: 'key-q', openai: 'key-o' };
    const env = setup({ book, fetchResult: { success: true } });
    choose(env, 'openai');
    await env.context.testAsrSlotConnectivity();
    const result = env.elements.asrSlotTestResult;
    assert.equal(result.dataset.state, 'ok');

    book.qwen = '';
    book.openai = '';
    book.qwen = 'key-q';
    env.fireOnPage('neko:key-book-synced', { providerKey: 'qwen' });
    assert.equal(result.dataset.state, 'ok');
    book.openai = 'key-o';
    env.fireOnPage('neko:key-book-synced', { providerKey: 'openai' });
    assert.equal(result.dataset.state, 'ok');

    // The selected vendor's key really changed: the result is stale.
    book.openai = 'key-o2';
    env.fireOnPage('neko:key-book-synced', { providerKey: 'openai' });
    assert.equal(result.dataset.state, '');
});

test('typing that leaves the request unchanged keeps the result and a pending answer', async () => {
    const env = setup({ book: { qwen: 'key-1' }, fetchResult: { success: true } });
    choose(env, 'qwen');
    await env.context.testAsrSlotConnectivity();
    const result = env.elements.asrSlotTestResult;
    assert.equal(result.dataset.state, 'ok');

    // The request trims the model, so a trailing space is the same request.
    env.elements.asrModelId.value += ' ';
    typeInto(env, 'asrModelId');
    assert.equal(result.dataset.state, 'ok');

    let release;
    const gated = setup({
        book: { qwen: 'key-1' }, fetchResult: { success: true },
        fetchGate: new Promise(resolve => { release = resolve; }),
    });
    choose(gated, 'qwen');
    const pending = gated.context.testAsrSlotConnectivity();
    gated.elements.asrModelId.value += ' ';
    typeInto(gated, 'asrModelId');
    release();
    await pending;
    assert.equal(gated.elements.asrSlotTestResult.dataset.state, 'ok');

    // A different model is a different request.
    env.elements.asrModelId.value = 'qwen3-asr-flash-2026';
    typeInto(env, 'asrModelId');
    assert.equal(result.dataset.state, '');
    assert.equal(result.textContent, '');
});

test('a test answer for a key that changed while it was pending is dropped', async () => {
    let release;
    const fetchGate = new Promise(resolve => { release = resolve; });
    const book = { qwen: 'key-1' };
    const env = setup({ book, fetchResult: { success: true }, fetchGate });
    choose(env, 'qwen');
    const pending = env.context.testAsrSlotConnectivity();
    // Written without any event, as syncKeyToBook does for another key input.
    book.qwen = 'key-2';
    release();
    await pending;
    assert.equal(env.elements.asrSlotTestResult.textContent, '');
    assert.equal(env.elements.asrSlotTestBtn.disabled, false);
});
