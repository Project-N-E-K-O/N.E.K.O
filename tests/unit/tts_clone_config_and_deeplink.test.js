'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');
const API_SETTINGS_JS = fs.readFileSync(path.join(ROOT, 'static', 'js', 'api_key_settings.js'), 'utf8');
const API_SETTINGS_HTML = fs.readFileSync(path.join(ROOT, 'templates', 'api_key_settings.html'), 'utf8');
const VOICE_CLONE_JS = fs.readFileSync(path.join(ROOT, 'static', 'js', 'voice_clone.js'), 'utf8');
const VOICE_CLONE_HTML = fs.readFileSync(path.join(ROOT, 'templates', 'voice_clone.html'), 'utf8');

function sliceBetween(source, startMarker, endMarker) {
    const start = source.indexOf(startMarker);
    assert.notEqual(start, -1, `missing start marker: ${startMarker}`);
    const end = source.indexOf(endMarker, start + startMarker.length);
    assert.notEqual(end, -1, `missing end marker: ${endMarker}`);
    return source.slice(start, end);
}

function makeMockClassList() {
    const classes = new Set();
    return {
        add(...names) { names.forEach(n => classes.add(n)); },
        remove(...names) { names.forEach(n => classes.delete(n)); },
        contains(name) { return classes.has(name); },
    };
}

function makeMockEl(id = '', tagName = 'DIV') {
    const attrs = {};
    const listeners = {};
    const el = {
        id,
        tagName,
        value: '',
        textContent: '',
        placeholder: '',
        disabled: false,
        hidden: false,
        style: { display: '' },
        dataset: {},
        classList: makeMockClassList(),
        options: [],
        children: [],
        parentElement: null,
        scrollCalls: [],
        focusedCount: 0,
        selectedCount: 0,
        set innerHTML(v) {
            if (v === '') {
                this.options = [];
                this.children = [];
            }
        },
        appendChild(child) {
            child.parentElement = this;
            this.children.push(child);
            if (child.tagName === 'OPTION') this.options.push(child);
            return child;
        },
        setAttribute(k, v) { attrs[k] = String(v); },
        getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
        removeAttribute(k) { delete attrs[k]; },
        hasAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k); },
        addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
        removeEventListener(type, fn) {
            listeners[type] = (listeners[type] || []).filter(item => item !== fn);
        },
        dispatchEvent(ev) { (listeners[ev.type] || []).forEach(fn => fn(ev)); },
        closest(selector) {
            const wantRow = selector.includes('.key-book-row') || selector.includes('.field-row');
            if (wantRow && this._closestRow) return this._closestRow;
            return null;
        },
        scrollIntoView(opts) { this.scrollCalls.push(opts); },
        focus(opts) {
            this.focusedCount += 1;
            this._lastFocusOpts = opts;
            if (this._doc) this._doc.activeElement = this;
        },
        select() { this.selectedCount += 1; },
    };
    return el;
}

function buildApiSettingsHarness({
    isMainlandChinaUser = false,
    apiKeyRegistry = null,
    assistApiProviders = null,
    keyBookApiProviders = null,
    ttsProviders = null,
    search = '',
    hash = '',
    translations = {},
} = {}) {
    const elements = new Map();
    const doc = {
        activeElement: null,
        getElementById(id) { return elements.get(id) || null; },
        createElement(tag) { return makeMockEl('', String(tag).toUpperCase()); },
    };
    const register = (id, tag = 'DIV') => {
        const el = makeMockEl(id, tag);
        el._doc = doc;
        elements.set(id, el);
        return el;
    };

    const MODEL_TYPES = ['conversation', 'tts'];
    for (const mt of MODEL_TYPES) {
        register(`${mt}ModelProvider`, 'SELECT');
        register(`${mt}ModelUrl`, 'INPUT');
        register(`${mt}ModelId`, 'INPUT');
        register(`${mt}ModelApiKey`, 'INPUT');
    }
    register('ttsVoiceId', 'INPUT');
    register('coreApiSelect', 'SELECT').value = 'free';
    register('assistApiSelect', 'SELECT').value = 'qwen';
    register('key-book-section', 'DIV');
    const keyBookOptions = register('key-book-options', 'DIV');
    keyBookOptions.style.display = 'none';
    register('key-book-toggle-btn', 'BUTTON');
    register('tts-clone-providers-hint-text', 'SPAN');
    register('tts-clone-providers-keybook-btn', 'BUTTON');
    const useMimoTokenPlan = register('useMimoTokenPlan', 'INPUT');
    useMimoTokenPlan.checked = false;
    register('mimoTokenPlanKeyInput', 'INPUT');

    const defaultRegistry = apiKeyRegistry || {
        qwen: { config_field: 'assistApiKeyQwen', restricted: false },
        qwen_intl: { config_field: 'assistApiKeyQwenIntl', restricted: true },
        minimax: { config_field: 'assistApiKeyMinimax', restricted: false },
        minimax_intl: { config_field: 'assistApiKeyMinimaxIntl', restricted: true },
        elevenlabs: { config_field: 'assistApiKeyElevenlabs', restricted: true },
        doubao_tts: { config_field: 'assistApiKeyDoubaoTts', restricted: false },
        glm: { config_field: 'assistApiKeyGlm', restricted: false },
        mimo: { config_field: 'assistApiKeyMimo', restricted: false },
        deepseek: { config_field: 'assistApiKeyDeepseek', restricted: false },
        qwen_token_plan: { config_field: 'assistApiKeyQwenTokenPlan', restricted: false },
        overseas_tts_only: { config_field: 'assistApiKeyOverseasTtsOnly', restricted: true },
    };

    const defaultAssist = assistApiProviders || {
        free: { is_free_version: true, name: 'Free' },
        qwen: { name: 'Alibaba Bailian', openrouter_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', conversation_model: 'qwen3.8-flash' },
        minimax: { name: 'MiniMax', openrouter_url: 'https://api.minimaxi.com/v1', conversation_model: 'MiniMax-M3.1-Flash' },
        minimax_intl: { name: 'MiniMax Intl', openrouter_url: 'https://api.minimax.io/v1', conversation_model: 'MiniMax-M3.1-Flash' },
        mimo: { name: 'MiMo', openrouter_url: 'https://api.xiaomimimo.com/v1', conversation_model: 'mimo-v2.6-flash' },
        deepseek: { name: 'DeepSeek', openrouter_url: 'https://api.deepseek.com/v1', conversation_model: 'deepseek-chat' },
        vllm_omni: { name: 'vLLM-Omni', openrouter_url: 'ws://localhost:8091/v1', tts_default_model: 'Qwen3-TTS', tts_default_voice: 'default' },
        kimi: { name: 'Kimi', openrouter_url: 'https://api.moonshot.cn/v1', conversation_model: 'kimi-k3' },
    };

    const defaultKeyBook = keyBookApiProviders || {
        doubao_tts: { key: 'doubao_tts', name: 'Doubao Speech', openrouter_url: 'https://openspeech.bytedance.com', tts_config_visible: false },
        qwen_token_plan: { key: 'qwen_token_plan', name: 'Alibaba Token Plan', openrouter_url: 'https://token-plan.cn-beijing.maas.aliyuncs.com' },
    };

    const defaultTts = ttsProviders || {
        custom: { key: 'custom', aliases: [], tts_dropdown_only: false, tts_config_visible: false, editable_endpoint: true },
        gptsovits: { key: 'gptsovits', aliases: [], tts_dropdown_only: true, tts_config_visible: true, editable_endpoint: true },
        vllm_omni: { key: 'vllm_omni', aliases: [], tts_dropdown_only: true, tts_config_visible: true, editable_endpoint: true },
        qwen_token_plan: { key: 'qwen_token_plan', aliases: [], tts_dropdown_only: true, tts_config_visible: true, editable_endpoint: true },
        deepseek: { key: 'deepseek', aliases: [], tts_dropdown_only: false, tts_config_visible: true, editable_endpoint: false },
        mimo: { key: 'mimo', aliases: [], tts_dropdown_only: false, tts_config_visible: true, editable_endpoint: false },
        minimax: { key: 'minimax', aliases: ['minimax_intl'], tts_dropdown_only: false, tts_config_visible: false, editable_endpoint: false },
        elevenlabs: { key: 'elevenlabs', aliases: [], tts_dropdown_only: false, tts_config_visible: false, editable_endpoint: false },
        cosyvoice: { key: 'cosyvoice', aliases: [], tts_dropdown_only: false, tts_config_visible: false, editable_endpoint: false },
        doubao_tts: { key: 'doubao_tts', aliases: [], tts_dropdown_only: true, tts_config_visible: false, editable_endpoint: false },
        glm_tts: { key: 'glm_tts', aliases: [], tts_dropdown_only: true, tts_config_visible: false, editable_endpoint: false },
        overseas_tts_only: { key: 'overseas_tts_only', aliases: [], tts_dropdown_only: true, tts_config_visible: true, editable_endpoint: true },
    };

    const windowObj = {
        location: { search, hash, origin: 'http://localhost:48911' },
        t: key => (Object.prototype.hasOwnProperty.call(translations, key) ? translations[key] : key),
        apiKeySettingsInitialized: false,
    };

    const addKeyBookInput = (providerKey, { hidden = false } = {}) => {
        const row = makeMockEl(`row_${providerKey}`, 'DIV');
        row.style.display = hidden ? 'none' : '';
        const input = register(`keyBookInput_${providerKey}`, 'INPUT');
        input._closestRow = row;
        return { input, row };
    };

    const context = vm.createContext({
        document: doc,
        window: windowObj,
        console: { log() {}, warn() {}, error() {}, debug() {}, info() {}, dir() {}, trace() {}, group() {}, groupEnd() {} },
        URLSearchParams,
        Array,
        Object,
        Set,
        String,
        Boolean,
        MIMO_TOKEN_PLAN_PROVIDER_KEY: 'mimo_token_plan',
        MIMO_ACTIVE_PROVIDER_KEY: 'mimo_active',
        MODEL_TYPES,
        MODEL_DEFAULT_PROVIDER: { conversation: 'follow_assist', tts: 'follow_assist' },
        FOLLOW_OPTIONS_BY_TYPE: {},
        FOLLOW_OPTION_LABELS: {},
        isMainlandChinaUser,
        _isLoadingSavedConfig: false,
        _loadedGptSovitsState: 'none',
        _customTtsDraft: null,
        _clearMigratedTtsSlotKeyOnSave: false,
        setTimeout: null,
        clearTimeout: null,
        _apiKeyRegistry: defaultRegistry,
        _coreApiProviders: {},
        _assistApiProviders: defaultAssist,
        _keyBookApiProviders: defaultKeyBook,
        _ttsProviders: defaultTts,
        ensureApiProtocolRow() {},
        updateApiProtocolVisibility() {},
        syncProviderSelectDropdowns() {},
        scheduleModelIdHintsRefresh() {},
        followedModelType() { return ''; },
        applyFixedModelProviderUi() { return false; },
        getEffectiveAssistUrl(pk, profile) { return (profile && profile.openrouter_url) || ''; },
        getProviderCoreUrl() { return ''; },
        getProviderOpenrouterUrl(pk, profile) { return (profile && profile.openrouter_url) || ''; },
        getEffectiveAssistKey(pk) { return pk === 'qwen' ? 'sk-qwen-from-book' : ''; },
        getEffectiveAssistProviderKey(pk) { return pk; },
        getRealKey(input) { return input.dataset.realKey !== undefined ? input.dataset.realKey : input.value; },
        setMaskedInput(input, value) {
            input.dataset.realKey = value || '';
            input.value = value ? 'sk-***' : '';
        },
        ensureKeyBookLink() {},
        removeKeyBookLink() {},
        updateTtsProviderFieldVisibility() {},
        setModelIdFieldHidden() {},
        onCustomModelProviderChangeCalls: [],
        addEventListener() {},
    });

    const timers = new Map();
    let nextTimerId = 1;
    context.setTimeout = (fn, delay) => {
        const id = nextTimerId++;
        timers.set(id, { fn, delay });
        return id;
    };
    context.clearTimeout = (id) => {
        timers.delete(id);
    };
    const flushTimers = () => {
        const pending = Array.from(timers.entries());
        timers.clear();
        pending.forEach(([, item]) => item.fn());
    };

    const snippets = [
        sliceBetween(API_SETTINGS_JS, 'function isMimoAssistSelected(', 'function getMimoTokenPlanUrl('),
        sliceBetween(API_SETTINGS_JS, 'function isProviderRestricted(', 'const statusHideTimers'),
        sliceBetween(API_SETTINGS_JS, 'let _pendingKeyBookFocus =', 'function syncKeyFromBook('),
        sliceBetween(API_SETTINGS_JS, 'function getDefaultProviderForModelType(', 'function getProviderType('),
        sliceBetween(API_SETTINGS_JS, 'function populateModelProviderDropdowns(', '/**\n * 当自定义模型的服务商选择变化时'),
        sliceBetween(API_SETTINGS_JS, 'function onCustomModelProviderChange(', '/**\n * 按所选 TTS provider 切换字段可见性'),
        sliceBetween(API_SETTINGS_JS, 'function updateTtsCloneProvidersHint(', '// 语言切换时同步更新教程文档链接'),
    ];
    vm.runInContext(snippets.join('\n\n'), context, { filename: 'api_key_settings_subset.js' });
    windowObj.expandAndScrollToKeyBook = context.expandAndScrollToKeyBook;

    const loadLoopSnippet = sliceBetween(
        API_SETTINGS_JS,
        '            _isLoadingSavedConfig = true;\n            MODEL_TYPES.forEach(mt => {',
        '            _isLoadingSavedConfig = false;'
    );

    const runSavedProviderLoad = (data) => {
        context._testData = data;
        const urlEl = doc.getElementById('ttsModelUrl');
        const idEl = doc.getElementById('ttsModelId');
        const keyEl = doc.getElementById('ttsModelApiKey');
        urlEl.value = data.ttsModelUrl || '';
        idEl.value = data.ttsModelId || '';
        keyEl.dataset.realKey = data.ttsModelApiKey || '';
        keyEl.value = data.ttsModelApiKey || '';
        vm.runInContext(`
            (function(data) {
                ${loadLoopSnippet}
                _isLoadingSavedConfig = false;
            })(_testData);
        `, context);
    };

    return { context, doc, windowObj, elements, addKeyBookInput, runSavedProviderLoad, timers, flushTimers };
}

test('populateModelProviderDropdowns hides clone-only TTS providers (including minimax_intl alias) and restricted registry-only TTS providers', () => {
    // Overseas user: elevenlabs/minimax_intl are NOT region-restricted, yet must still stay out of #ttsModelProvider.
    const globalH = buildApiSettingsHarness({ isMainlandChinaUser: false });
    globalH.context.populateModelProviderDropdowns();

    const globalTtsValues = globalH.doc.getElementById('ttsModelProvider').options.map(o => o.value);
    const globalChatValues = globalH.doc.getElementById('conversationModelProvider').options.map(o => o.value);

    for (const hidden of ['elevenlabs', 'cosyvoice', 'minimax', 'minimax_intl', 'doubao_tts', 'glm_tts']) {
        assert.ok(!globalTtsValues.includes(hidden), `hidden clone provider ${hidden} leaked into #ttsModelProvider`);
    }
    for (const visible of ['follow_core', 'follow_assist', 'gptsovits', 'vllm_omni', 'qwen_token_plan', 'deepseek', 'mimo', 'overseas_tts_only', 'custom']) {
        assert.ok(globalTtsValues.includes(visible), `expected visible TTS option ${visible} missing`);
    }
    assert.equal(globalTtsValues.filter(v => v === 'custom').length, 1, 'custom option must not be duplicated');
    // minimax and minimax_intl remain available as LLM providers for conversation.
    assert.ok(globalChatValues.includes('minimax'));
    assert.ok(globalChatValues.includes('minimax_intl'));

    // Mainland China user: restricted registry-only TTS provider must also be omitted.
    const cnH = buildApiSettingsHarness({ isMainlandChinaUser: true });
    cnH.context.populateModelProviderDropdowns();
    const cnTtsValues = cnH.doc.getElementById('ttsModelProvider').options.map(o => o.value);
    assert.ok(!cnTtsValues.includes('overseas_tts_only'), 'restricted registry-only TTS provider leaked to mainland CN');
    assert.ok(!cnTtsValues.includes('elevenlabs'));
    assert.ok(!cnTtsValues.includes('minimax'));
    assert.ok(!cnTtsValues.includes('minimax_intl'));
    assert.ok(cnTtsValues.includes('gptsovits'));
    assert.ok(cnTtsValues.includes('qwen_token_plan'));
});

test('saved hidden clone-only TTS providers fall back to follow_assist (never custom) and overwrite stale credentials, while saved custom stays custom', () => {
    for (const hiddenProvider of ['elevenlabs', 'cosyvoice', 'minimax', 'minimax_intl', 'doubao_tts', 'glm_tts']) {
        const h = buildApiSettingsHarness({ isMainlandChinaUser: false });
        h.context.populateModelProviderDropdowns();
        h.runSavedProviderLoad({
            ttsModelProvider: hiddenProvider,
            ttsModelUrl: `https://stale.${hiddenProvider}.example/v1`,
            ttsModelId: 'stale-model',
            ttsModelApiKey: `sk-stale-${hiddenProvider}`,
        });

        const ttsSel = h.doc.getElementById('ttsModelProvider');
        const ttsUrl = h.doc.getElementById('ttsModelUrl');
        const ttsKey = h.doc.getElementById('ttsModelApiKey');

        assert.equal(ttsSel.value, 'follow_assist', `${hiddenProvider} must fall back to follow_assist, not custom`);
        assert.equal(ttsUrl.value, 'https://dashscope.aliyuncs.com/compatible-mode/v1');
        assert.equal(ttsKey.dataset.realKey, 'sk-qwen-from-book');
        assert.equal(vm.runInContext('_clearMigratedTtsSlotKeyOnSave', h.context), true);

        // User explicitly switching TTS provider afterwards clears the migration-clear flag.
        ttsSel.value = 'custom';
        h.context.onCustomModelProviderChange('tts', true);
        assert.equal(vm.runInContext('_clearMigratedTtsSlotKeyOnSave', h.context), false);
    }

    // Regression guard: _ttsProviders.custom has tts_config_visible=false to avoid duplicate <option>;
    // a legitimately saved ttsModelProvider='custom' MUST stay 'custom' and preserve user credentials!
    const customH = buildApiSettingsHarness({ isMainlandChinaUser: false });
    customH.context.populateModelProviderDropdowns();
    customH.runSavedProviderLoad({
        ttsModelProvider: 'custom',
        ttsModelUrl: 'http://127.0.0.1:8880/v1/audio/speech',
        ttsModelId: 'kokoro',
        ttsModelApiKey: 'sk-my-custom-tts',
    });
    assert.equal(customH.doc.getElementById('ttsModelProvider').value, 'custom');
    assert.equal(customH.doc.getElementById('ttsModelUrl').value, 'http://127.0.0.1:8880/v1/audio/speech');
    assert.equal(customH.doc.getElementById('ttsModelApiKey').dataset.realKey, 'sk-my-custom-tts');
    assert.equal(vm.runInContext('_clearMigratedTtsSlotKeyOnSave', customH.context), false);

    // Save-payload contract: save_button_down clears payload.ttsModelApiKey only while still on
    // the auto-migrated default provider.
    const saveSnippet = sliceBetween(
        API_SETTINGS_JS,
        '    if (_clearMigratedTtsSlotKeyOnSave && selectedTtsProvider === getDefaultProviderForModelType(\'tts\')) {',
        '    if (gptsovitsEnabled) {'
    );
    assert.ok(saveSnippet.includes("payload.ttsModelApiKey = '';"));
});

test('TTS panel clone-provider hint adapts by region and wires Key Book shortcut cleanly', () => {
    // Template contract: note sits inside #tts-model-content with .ai-note and .nk-btn--secondary.
    const ttsContent = sliceBetween(API_SETTINGS_HTML, '<div id="tts-model-content" class="model-content">', '<div id="tts-standard-fields">');
    assert.ok(ttsContent.includes('id="tts-clone-providers-hint"'));
    assert.ok(ttsContent.includes('class="ai-note tts-clone-providers-hint"'));
    assert.ok(ttsContent.includes('id="tts-clone-providers-keybook-btn"'));
    assert.ok(ttsContent.includes('class="nk-btn nk-btn--secondary nk-btn--sm"'));
    assert.ok(ttsContent.includes('onclick="expandAndScrollToKeyBook()"'));

    const translations = {
        'api.ttsCloneProvidersHintGlobal': 'Global hint mentioning ElevenLabs, Alibaba Bailian, MiniMax, Doubao Speech, Zhipu GLM.',
        'api.ttsCloneProvidersHintMainland': 'Mainland hint mentioning Alibaba Bailian, MiniMax, Doubao Speech, Zhipu GLM.',
        'api.ttsCloneProvidersOpenKeyBook': 'Open API Key Book',
    };

    const globalH = buildApiSettingsHarness({ isMainlandChinaUser: false, translations });
    globalH.context.updateTtsCloneProvidersHint();
    assert.equal(globalH.doc.getElementById('tts-clone-providers-hint-text').getAttribute('data-i18n'), 'api.ttsCloneProvidersHintGlobal');
    assert.ok(globalH.doc.getElementById('tts-clone-providers-hint-text').textContent.includes('ElevenLabs'));
    assert.equal(globalH.doc.getElementById('tts-clone-providers-keybook-btn').textContent, 'Open API Key Book');

    const cnH = buildApiSettingsHarness({ isMainlandChinaUser: true, translations });
    cnH.context.updateTtsCloneProvidersHint();
    assert.equal(cnH.doc.getElementById('tts-clone-providers-hint-text').getAttribute('data-i18n'), 'api.ttsCloneProvidersHintMainland');
    assert.ok(!cnH.doc.getElementById('tts-clone-providers-hint-text').textContent.includes('ElevenLabs'));

    // Fail-safe: mainland user with empty registry still omits ElevenLabs.
    const cnEmptyH = buildApiSettingsHarness({ isMainlandChinaUser: true, apiKeyRegistry: {}, translations });
    cnEmptyH.context.updateTtsCloneProvidersHint();
    assert.equal(cnEmptyH.doc.getElementById('tts-clone-providers-hint-text').getAttribute('data-i18n'), 'api.ttsCloneProvidersHintMainland');
});

test('api_key_settings.js deep-link parsing, restricted fallback, and message deferral work cleanly', () => {
    const h = buildApiSettingsHarness({
        isMainlandChinaUser: false,
        search: '?focus=key_book&provider=elevenlabs',
    });
    assert.equal(h.context.shouldFocusKeyBookFromLocation(), true);
    assert.equal(h.context.getKeyBookFocusProviderFromLocation(), 'elevenlabs');

    const { input: elInput, row: elRow } = h.addKeyBookInput('elevenlabs');
    h.context.expandAndScrollToKeyBook({ providerKey: 'elevenlabs' });
    assert.equal(h.doc.getElementById('key-book-options').style.display, 'block');
    assert.equal(elRow.scrollCalls.length, 1);
    assert.equal(elInput.focusedCount, 1);
    assert.equal(elInput.selectedCount, 1);

    // Repeating focus while already active must not re-select and clobber typing.
    h.context.expandAndScrollToKeyBook({ providerKey: 'elevenlabs' });
    assert.equal(elInput.focusedCount, 1);
    assert.equal(elInput.selectedCount, 1);

    // Hash with query string (?provider=...) is also supported.
    const hashH = buildApiSettingsHarness({ hash: '#key-book?provider=doubao_tts' });
    assert.equal(hashH.context.shouldFocusKeyBookFromLocation(), true);
    assert.equal(hashH.context.getKeyBookFocusProviderFromLocation(), 'doubao_tts');

    // Restricted or hidden input safely falls back to scrolling #key-book-section without focusing hidden field.
    const cnH = buildApiSettingsHarness({ isMainlandChinaUser: true });
    const { input: hiddenInput } = cnH.addKeyBookInput('elevenlabs', { hidden: true });
    cnH.context.expandAndScrollToKeyBook({ providerKey: 'elevenlabs' });
    assert.equal(hiddenInput.focusedCount, 0);
    assert.equal(cnH.doc.getElementById('key-book-section').scrollCalls.length, 1);

    // Thread 1: pre-init pending A ('qwen') superseded by B ('elevenlabs') after inputs render must
    // clear pending A AND prevent post-init scheduleInitialKeyBookFocus (even with ?focus=key_book&provider=qwen)
    // from reverting focus back to A.
    const raceH = buildApiSettingsHarness({
        isMainlandChinaUser: false,
        search: '?focus=key_book&provider=qwen',
    });
    const raceCalls = [];
    raceH.windowObj.expandAndScrollToKeyBook = opts => raceCalls.push({ ...opts });
    raceH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', provider: 'qwen', requestId: 'req-A' });
    assert.equal(raceCalls.length, 0);
    assert.deepEqual(
        { ...vm.runInContext('_pendingKeyBookFocus', raceH.context) },
        { requested: true, providerKey: 'qwen', requestId: 'req-A' }
    );
    // Key Book renders before initializePage finishes; newer request B arrives and executes immediately.
    raceH.addKeyBookInput('elevenlabs');
    raceH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', providerKey: 'elevenlabs', requestId: 'req-B' });
    assert.deepEqual(raceCalls, [{ providerKey: 'elevenlabs' }]);
    assert.deepEqual(
        { ...vm.runInContext('_pendingKeyBookFocus', raceH.context) },
        { requested: false, providerKey: '', requestId: '' }
    );
    // Post-init replay must NOT overwrite B back to A or URL's qwen.
    raceH.windowObj.apiKeySettingsInitialized = true;
    raceH.context.scheduleInitialKeyBookFocus();
    raceH.flushTimers();
    assert.deepEqual(raceCalls, [{ providerKey: 'elevenlabs' }]);

    // Thread 8: late staggered 800ms/1500ms retries of superseded req-A must also be ignored
    // so focus stays on B even after #keyBookInput_qwen is rendered.
    raceH.addKeyBookInput('qwen');
    raceH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', provider: 'qwen', requestId: 'req-A' });
    assert.deepEqual(raceCalls, [{ providerKey: 'elevenlabs' }], 'late retry of superseded req-A must be ignored');

    // Thread 8 (timer window): if req-A was moved into the 80ms initial timer and req-B supersedes it,
    // late retries of req-A are ALSO invalidated.
    const schedSupH = buildApiSettingsHarness({ isMainlandChinaUser: false });
    const schedSupCalls = [];
    schedSupH.windowObj.expandAndScrollToKeyBook = opts => schedSupCalls.push({ ...opts });
    schedSupH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', provider: 'qwen', requestId: 'sched-A' });
    schedSupH.windowObj.apiKeySettingsInitialized = true;
    schedSupH.context.scheduleInitialKeyBookFocus();
    schedSupH.addKeyBookInput('elevenlabs');
    schedSupH.addKeyBookInput('qwen');
    schedSupH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', provider: 'elevenlabs', requestId: 'sched-B' });
    schedSupH.flushTimers();
    schedSupH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', provider: 'qwen', requestId: 'sched-A' });
    assert.deepEqual(schedSupCalls, [{ providerKey: 'elevenlabs' }], 'superseded scheduled req-A retry must be ignored');

    // Pre-init retry with the SAME requestId must NOT mark itself completed prematurely.
    const samePreH = buildApiSettingsHarness({ isMainlandChinaUser: false });
    const samePreCalls = [];
    samePreH.windowObj.expandAndScrollToKeyBook = opts => samePreCalls.push({ ...opts });
    samePreH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', provider: 'qwen', requestId: 'same-pre' });
    samePreH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', provider: 'qwen', requestId: 'same-pre' });
    samePreH.addKeyBookInput('qwen');
    samePreH.windowObj.apiKeySettingsInitialized = true;
    samePreH.context.scheduleInitialKeyBookFocus();
    samePreH.flushTimers();
    assert.deepEqual(samePreCalls, [{ providerKey: 'qwen' }]);

    // Thread 1 (timer cancellation): if scheduleInitialKeyBookFocus already queued an 80ms timer for A,
    // a newer request B arriving before 80ms cancels that timer so A never fires later.
    const timerRaceH = buildApiSettingsHarness({
        isMainlandChinaUser: false,
        search: '?focus=key_book&provider=qwen',
    });
    const timerRaceCalls = [];
    timerRaceH.windowObj.expandAndScrollToKeyBook = opts => timerRaceCalls.push({ ...opts });
    timerRaceH.windowObj.apiKeySettingsInitialized = true;
    timerRaceH.context.scheduleInitialKeyBookFocus();
    assert.equal(timerRaceH.timers.size, 1);
    timerRaceH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', providerKey: 'elevenlabs', requestId: 'req-cancel' });
    assert.equal(timerRaceH.timers.size, 0, 'stale initial focus timer must be cancelled');
    timerRaceH.flushTimers();
    assert.deepEqual(timerRaceCalls, [{ providerKey: 'elevenlabs' }]);

    // Thread 3: staggered retries carrying the same requestId are ignored after completion so they never
    // steal focus after the user clicks another input; a new click with a fresh requestId executes normally.
    const dedupH = buildApiSettingsHarness({ isMainlandChinaUser: false });
    const { input: elField } = dedupH.addKeyBookInput('elevenlabs');
    const { input: qwenField } = dedupH.addKeyBookInput('qwen');
    dedupH.windowObj.apiKeySettingsInitialized = true;
    dedupH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', providerKey: 'elevenlabs', requestId: 'click-1' });
    assert.equal(dedupH.doc.activeElement, elField);
    assert.equal(elField.focusedCount, 1);
    // User moves focus to another input before the 800ms / 1500ms retries arrive.
    qwenField.focus();
    assert.equal(dedupH.doc.activeElement, qwenField);
    dedupH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', providerKey: 'elevenlabs', requestId: 'click-1' });
    dedupH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', providerKey: 'elevenlabs', requestId: 'click-1' });
    assert.equal(dedupH.doc.activeElement, qwenField, 'duplicate retries must not steal focus');
    assert.equal(elField.focusedCount, 1);
    // A brand-new click has a fresh requestId and DOES refocus elevenlabs.
    dedupH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', providerKey: 'elevenlabs', requestId: 'click-2' });
    assert.equal(dedupH.doc.activeElement, elField);
    assert.equal(elField.focusedCount, 2);

    // Pre-init deferral preserves slow-load delivery once Key Book finishes rendering, then deduplicates later retries.
    const slowH = buildApiSettingsHarness({ isMainlandChinaUser: false });
    slowH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', providerKey: 'elevenlabs', requestId: 'slow-1' });
    const { input: slowEl } = slowH.addKeyBookInput('elevenlabs');
    const { input: slowQwen } = slowH.addKeyBookInput('qwen');
    slowH.windowObj.apiKeySettingsInitialized = true;
    slowH.context.scheduleInitialKeyBookFocus();
    slowH.flushTimers();
    assert.equal(slowH.doc.activeElement, slowEl);
    slowQwen.focus();
    slowH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', providerKey: 'elevenlabs', requestId: 'slow-1' });
    assert.equal(slowH.doc.activeElement, slowQwen, 'post-replay retry with same requestId must be ignored');

    // Pre-init deferral for mimo_token_plan: #mimoTokenPlanKeyInput exists in static HTML but its row
    // starts hidden (display:none) and disabled before loadCurrentApiKey() runs updateMimoTokenPlanControls().
    // A focus message arriving pre-init MUST defer until the row is revealed, then focus #mimoTokenPlanKeyInput
    // and deduplicate subsequent retries.
    const tpH = buildApiSettingsHarness({
        isMainlandChinaUser: false,
        search: '?focus=key_book&provider=mimo_token_plan',
    });
    assert.equal(tpH.context.getKeyBookFocusProviderFromLocation(), 'mimo_token_plan');
    const tpRow = makeMockEl('mimoTokenPlanKeyRow', 'DIV');
    tpRow.style.display = 'none';
    const tpInput = tpH.doc.getElementById('mimoTokenPlanKeyInput');
    tpInput._closestRow = tpRow;
    tpInput.disabled = true;
    tpH.context.handleFocusApiKeyBookMessage({
        type: 'focus_api_key_book',
        providerKey: 'mimo_token_plan',
        requestId: 'mimo-tp-1',
    });
    assert.equal(tpInput.focusedCount, 0, 'hidden pre-init mimoTokenPlanKeyInput must defer instead of firing prematurely');
    assert.deepEqual(
        { ...vm.runInContext('_pendingKeyBookFocus', tpH.context) },
        { requested: true, providerKey: 'mimo_token_plan', requestId: 'mimo-tp-1' }
    );
    // Simulate loadCurrentApiKey() -> updateMimoTokenPlanControls() revealing the Token Plan input.
    tpRow.style.display = 'flex';
    tpInput.disabled = false;
    tpH.windowObj.apiKeySettingsInitialized = true;
    tpH.context.scheduleInitialKeyBookFocus();
    tpH.flushTimers();
    assert.equal(tpH.doc.activeElement, tpInput);
    assert.equal(tpInput.focusedCount, 1);
    assert.equal(tpRow.scrollCalls.length, 1);
    // Staggered retry with same requestId must not steal focus after user clicks elsewhere.
    const { input: otherField } = tpH.addKeyBookInput('qwen');
    otherField.focus();
    tpH.context.handleFocusApiKeyBookMessage({
        type: 'focus_api_key_book',
        providerKey: 'mimo_token_plan',
        requestId: 'mimo-tp-1',
    });
    assert.equal(tpH.doc.activeElement, otherField);

    // Thread 11: a second overlapping scheduleInitialKeyBookFocus() call while pending req-B's 80ms timer
    // is still active must NOT cancel req-B's timer or mark req-B as completed via the URL fallback branch.
    const overlapH = buildApiSettingsHarness({
        isMainlandChinaUser: false,
        search: '?focus=key_book&provider=qwen',
    });
    const overlapCalls = [];
    overlapH.windowObj.expandAndScrollToKeyBook = opts => overlapCalls.push({ ...opts });
    overlapH.context.handleFocusApiKeyBookMessage({ type: 'focus_api_key_book', providerKey: 'elevenlabs', requestId: 'overlap-B' });
    overlapH.windowObj.apiKeySettingsInitialized = true;
    overlapH.context.scheduleInitialKeyBookFocus();
    assert.equal(overlapH.timers.size, 1);
    // Second scheduleInitialKeyBookFocus() while timer is active must preserve overlap-B.
    overlapH.context.scheduleInitialKeyBookFocus();
    assert.equal(overlapH.timers.size, 1);
    assert.equal(
        vm.runInContext('_completedKeyBookFocusRequestIds.has("overlap-B")', overlapH.context),
        false,
        'overlapping scheduleInitialKeyBookFocus must not mark unexecuted pending request as completed'
    );
    overlapH.flushTimers();
    assert.deepEqual(overlapCalls, [{ providerKey: 'elevenlabs' }]);

    // Thread 12 (pre-init mimo_active): even if #keyBookInput_mimo is already rendered by loadApiProviders()
    // before loadCurrentApiKey() populates #useMimoTokenPlan, providerKey='mimo_active' must defer until init
    // finishes, then resolve to 'mimo_token_plan' (before api_key_home.js screen selection) and focus
    // #mimoTokenPlanKeyInput.
    const activeMimoH = buildApiSettingsHarness({
        isMainlandChinaUser: false,
        search: '?focus=key_book&provider=mimo_active',
    });
    const { input: ordinaryMimoInput } = activeMimoH.addKeyBookInput('mimo');
    const activeTpRow = makeMockEl('mimoTokenPlanKeyRow', 'DIV');
    activeTpRow.style.display = 'none';
    const activeTpInput = activeMimoH.doc.getElementById('mimoTokenPlanKeyInput');
    activeTpInput._closestRow = activeTpRow;
    activeTpInput.disabled = true;
    const dispatchedProviders = [];
    const realExpand = activeMimoH.context.expandAndScrollToKeyBook;
    activeMimoH.windowObj.expandAndScrollToKeyBook = opts => {
        dispatchedProviders.push(opts && opts.providerKey ? opts.providerKey : '');
        return realExpand(opts);
    };
    activeMimoH.context.handleFocusApiKeyBookMessage({
        type: 'focus_api_key_book',
        providerKey: 'mimo_active',
        requestId: 'mimo-active-1',
    });
    assert.equal(ordinaryMimoInput.focusedCount, 0, 'pre-init mimo_active must defer even when #keyBookInput_mimo exists');
    assert.equal(activeTpInput.focusedCount, 0);
    // Simulate loadCurrentApiKey() finishing with MiMo Token Plan enabled.
    activeMimoH.doc.getElementById('assistApiSelect').value = 'mimo';
    activeMimoH.doc.getElementById('useMimoTokenPlan').checked = true;
    activeTpRow.style.display = 'flex';
    activeTpInput.disabled = false;
    activeMimoH.windowObj.apiKeySettingsInitialized = true;
    activeMimoH.context.scheduleInitialKeyBookFocus();
    activeMimoH.flushTimers();
    assert.deepEqual(dispatchedProviders, ['mimo_token_plan']);
    assert.equal(activeMimoH.doc.activeElement, activeTpInput);
    assert.equal(ordinaryMimoInput.focusedCount, 0);

    // Explicit providerKey='mimo' (used by api_key_settings.js's own { useTokenPlan: false } Key Book links)
    // must STILL target #keyBookInput_mimo even while MiMo Token Plan is active.
    activeMimoH.windowObj.expandAndScrollToKeyBook({ providerKey: 'mimo' });
    assert.equal(activeMimoH.doc.activeElement, ordinaryMimoInput);
    assert.equal(ordinaryMimoInput.focusedCount, 1);

    // Thread 12 (URL-only fallback without postMessage, e.g. popup-blocked location.href):
    // ?focus=key_book&provider=mimo_active resolves to mimo_token_plan when active, or mimo when inactive.
    const urlActiveH = buildApiSettingsHarness({
        isMainlandChinaUser: false,
        search: '?focus=key_book&provider=mimo_active',
    });
    const urlTpRow = makeMockEl('mimoTokenPlanKeyRow', 'DIV');
    urlTpRow.style.display = 'flex';
    const urlTpInput = urlActiveH.doc.getElementById('mimoTokenPlanKeyInput');
    urlTpInput._closestRow = urlTpRow;
    urlTpInput.disabled = false;
    urlActiveH.doc.getElementById('assistApiSelect').value = 'mimo';
    urlActiveH.doc.getElementById('useMimoTokenPlan').checked = true;
    urlActiveH.windowObj.apiKeySettingsInitialized = true;
    urlActiveH.context.scheduleInitialKeyBookFocus();
    urlActiveH.flushTimers();
    assert.equal(urlActiveH.doc.activeElement, urlTpInput);

    const inactiveMimoH = buildApiSettingsHarness({ isMainlandChinaUser: false });
    const { input: inactiveMimoInput } = inactiveMimoH.addKeyBookInput('mimo');
    inactiveMimoH.doc.getElementById('assistApiSelect').value = 'mimo';
    inactiveMimoH.doc.getElementById('useMimoTokenPlan').checked = false;
    inactiveMimoH.windowObj.apiKeySettingsInitialized = true;
    inactiveMimoH.context.handleFocusApiKeyBookMessage({
        type: 'focus_api_key_book',
        providerKey: 'mimo_active',
        requestId: 'mimo-inactive-1',
    });
    assert.equal(inactiveMimoH.doc.activeElement, inactiveMimoInput);
});

test('initializePage guards against concurrent DOMContentLoaded + load invocations and resets on failure', async () => {
    const initSnippet = sliceBetween(
        API_SETTINGS_JS,
        'let _apiKeySettingsInitializing = false;',
        '// 页面加载完成后开始初始化'
    );
    const makeInitContext = ({ failLoadProviders = false } = {}) => {
        let releaseI18n;
        const i18nPromise = new Promise(resolve => { releaseI18n = resolve; });
        let initBodyStarts = 0;
        let scheduleFocusCalls = 0;
        const win = { apiKeySettingsInitialized: false, addEventListener() {} };
        const ctx = vm.createContext({
            window: win,
            document: { getElementById() { return null; } },
            console: { log() {}, warn() {}, error() {} },
            Promise,
            setTimeout: fn => { fn(); return 1; },
            MODEL_TYPES: [],
            isMainlandChinaUser: false,
            initProviderSelectDropdowns() { initBodyStarts += 1; },
            initModelIdPickers() {},
            waitForI18n() { return i18nPromise; },
            checkMainlandChinaUser: async () => false,
            loadApiProviders: async () => !failLoadProviders,
            loadCurrentApiKey: async () => {},
            initTooltips() {},
            updateAssistApiRecommendation() {},
            initConnectivityLights() {},
            toggleCustomApi() {},
            scheduleInitialKeyBookFocus() { scheduleFocusCalls += 1; },
            showStatus() {},
        });
        vm.runInContext(initSnippet, ctx, { filename: 'api_key_settings_init.js' });
        return {
            ctx,
            win,
            releaseI18n,
            getInitBodyStarts: () => initBodyStarts,
            getScheduleFocusCalls: () => scheduleFocusCalls,
        };
    };

    // Concurrent calls while first initializePage() is awaiting must coalesce into one run.
    const h = makeInitContext();
    const p1 = h.ctx.initializePage();
    const p2 = h.ctx.initializePage();
    assert.equal(h.getInitBodyStarts(), 1);
    h.releaseI18n(true);
    await Promise.all([p1, p2]);
    assert.equal(h.win.apiKeySettingsInitialized, true);
    assert.equal(h.getInitBodyStarts(), 1);
    assert.equal(h.getScheduleFocusCalls(), 1);
    // Subsequent call after completion also stays a no-op.
    await h.ctx.initializePage();
    assert.equal(h.getInitBodyStarts(), 1);

    // On failure, finally resets _apiKeySettingsInitializing so a retry can run.
    const failH = makeInitContext({ failLoadProviders: true });
    const fp1 = failH.ctx.initializePage();
    failH.releaseI18n(true);
    await fp1;
    assert.equal(failH.win.apiKeySettingsInitialized, false);
    assert.equal(vm.runInContext('_apiKeySettingsInitializing', failH.ctx), false);
    await failH.ctx.initializePage();
    assert.equal(failH.getInitBodyStarts(), 2);

    // Load fallback checks both initialized and initializing flags.
    assert.ok(API_SETTINGS_JS.includes('if (!window.apiKeySettingsInitialized && !_apiKeySettingsInitializing)'));
});

test('voice_clone.js maps every provider to Key Book, avoids bogus vllm_omni keybook link, and excludes vllm_omni from local WS detection', () => {
    const opened = [];
    const posted = [];
    const scheduled = [];
    const voiceSelect = makeMockEl('voiceProvider', 'SELECT');
    const modal = makeMockEl('noApiModal', 'DIV');
    modal.style.display = 'none';

    const doc = {
        getElementById(id) {
            if (id === 'voiceProvider') return voiceSelect;
            if (id === 'noApiModal') return modal;
            return null;
        },
    };
    const win = {
        location: { origin: 'http://localhost:48911' },
        buildApiKeySettingsWindowFeatures: () => 'width=1240,height=940',
        openOrFocusWindow(url, name, features) {
            opened.push({ url, name, features });
            return {
                focus() {},
                postMessage(payload, origin) { posted.push({ payload, origin }); },
            };
        },
    };
    const context = vm.createContext({
        document: doc,
        window: win,
        location: { href: '' },
        setTimeout(fn, delay) { scheduled.push({ fn, delay }); return scheduled.length; },
        Event: class MockEvent {},
        Set,
        Object,
        String,
        Date,
        Math,
        encodeURIComponent,
        voiceCloneApiConfigState: { loaded: false, loadingPromise: null, cfg: null, isLocalTts: false },
    });

    const vcSnippets = [
        sliceBetween(VOICE_CLONE_JS, 'const VOICE_CLONE_PROVIDER_REGISTRY_KEYS =', 'const VOICE_CLONE_RESTRICTED_REGISTRY_KEYS'),
        sliceBetween(VOICE_CLONE_JS, 'const VOICE_CLONE_KEY_BOOK_SKIP_PROVIDERS =', '// 安全地解析 fetch 响应'),
        sliceBetween(VOICE_CLONE_JS, 'function getActiveMimoKeyField(', 'function cfgHasDoubaoTtsKey('),
        sliceBetween(VOICE_CLONE_JS, 'function getVoiceCloneProviderRegistryKey(', 'async function loadVoiceCloneApiConfigState('),
    ];
    vm.runInContext(vcSnippets.join('\n\n'), context, { filename: 'voice_clone_subset.js' });

    const expectedMapping = {
        elevenlabs: 'elevenlabs',
        cosyvoice: 'qwen',
        cosyvoice_intl: 'qwen_intl',
        minimax: 'minimax',
        minimax_intl: 'minimax_intl',
        // Before voiceCloneApiConfigState.cfg loads (cfg === null), mimo defers to 'mimo_active'
        // so api_key_settings.js resolves Token Plan vs ordinary MiMo after loading config.
        mimo: 'mimo_active',
        doubao_tts: 'doubao_tts',
        glm_tts: 'glm',
        vllm_omni: '',
    };

    const seenRequestIds = new Set();
    for (const [provider, expectedKey] of Object.entries(expectedMapping)) {
        opened.length = 0;
        posted.length = 0;
        scheduled.length = 0;
        voiceSelect.value = provider;
        context.openApiSettingsKeyBook();
        assert.equal(opened.length, 1);
        assert.equal(opened[0].name, 'neko_api_key');
        assert.equal(
            opened[0].url,
            expectedKey ? `/api_key?focus=key_book&provider=${expectedKey}` : '/api_key?focus=key_book',
            `unexpected URL for ${provider}`
        );
        scheduled.forEach(item => item.fn());
        assert.equal(posted.length, 3);
        const firstPayload = { ...posted[0].payload };
        assert.equal(typeof firstPayload.requestId, 'string');
        assert.ok(firstPayload.requestId.length > 0);
        assert.ok(!seenRequestIds.has(firstPayload.requestId), 'each click must mint a unique requestId');
        seenRequestIds.add(firstPayload.requestId);
        // All 3 staggered retries for a single click share the same requestId.
        assert.equal(posted[1].payload.requestId, firstPayload.requestId);
        assert.equal(posted[2].payload.requestId, firstPayload.requestId);
        assert.deepEqual(
            firstPayload,
            expectedKey
                ? { type: 'focus_api_key_book', providerKey: expectedKey, requestId: firstPayload.requestId }
                : { type: 'focus_api_key_book', requestId: firstPayload.requestId }
        );
    }

    // Passing a DOM click Event as first arg to openApiSettingsKeyBook must still use #voiceProvider.
    opened.length = 0;
    voiceSelect.value = 'elevenlabs';
    context.openApiSettingsKeyBook({ type: 'click', target: {} });
    assert.equal(opened[0].url, '/api_key?focus=key_book&provider=elevenlabs');

    // MiMo Token Plan active (assistApi === 'mimo' && useMimoTokenPlan === true) must route to mimo_token_plan,
    // MiMo normal (Token Plan off or another assistApi) must stay on 'mimo',
    // and pre-load (cfg === null) must emit 'mimo_active' so api_key_settings.js resolves the active input.
    assert.equal(
        context.resolveVoiceCloneKeyBookProviderKey('mimo', null),
        'mimo_active'
    );
    assert.equal(
        context.resolveVoiceCloneKeyBookProviderKey('mimo', { assistApi: 'mimo', useMimoTokenPlan: false }),
        'mimo'
    );
    assert.equal(
        context.resolveVoiceCloneKeyBookProviderKey('mimo', { assistApi: 'qwen', useMimoTokenPlan: true }),
        'mimo'
    );
    assert.equal(
        context.resolveVoiceCloneKeyBookProviderKey('mimo', { assistApi: 'mimo', useMimoTokenPlan: true }),
        'mimo_token_plan'
    );
    assert.equal(
        context.resolveVoiceCloneKeyBookProviderKey('elevenlabs', { assistApi: 'mimo', useMimoTokenPlan: true }),
        'elevenlabs'
    );

    // End-to-end openApiSettingsKeyBook() reads default voiceCloneApiConfigState.cfg.
    opened.length = 0;
    posted.length = 0;
    scheduled.length = 0;
    context.voiceCloneApiConfigState.cfg = { assistApi: 'mimo', useMimoTokenPlan: true };
    voiceSelect.value = 'mimo';
    context.openApiSettingsKeyBook();
    assert.equal(opened[0].url, '/api_key?focus=key_book&provider=mimo_token_plan');
    scheduled.forEach(item => item.fn());
    assert.equal(posted[0].payload.providerKey, 'mimo_token_plan');

    // Switching Token Plan off returns to ordinary 'mimo' Key Book input.
    opened.length = 0;
    context.voiceCloneApiConfigState.cfg = { assistApi: 'mimo', useMimoTokenPlan: false };
    context.openApiSettingsKeyBook();
    assert.equal(opened[0].url, '/api_key?focus=key_book&provider=mimo');

    // isLocalVoiceCloneServerConfigured must NOT false-positive on vllm_omni ws:// endpoints.
    assert.equal(context.isLocalVoiceCloneServerConfigured({
        enableCustomApi: true,
        ttsModelProvider: 'vllm_omni',
        ttsModelUrl: 'ws://localhost:8091/v1',
    }), false);
    assert.equal(context.isLocalVoiceCloneServerConfigured({
        enableCustomApi: true,
        ttsModelProvider: 'custom',
        ttsModelUrl: 'ws://localhost:9000/tts',
    }), true);

    // Template entry points wire both header button and #noApiModal primary button to openApiSettingsKeyBook.
    assert.ok(VOICE_CLONE_HTML.includes('onclick="openApiSettingsKeyBook()"'));
    assert.ok(VOICE_CLONE_HTML.includes('onclick="openApiSettingsKeyBook({ triggerButton: this })"'));
    // ElevenLabs fallback notice points to Key Book.
    assert.ok(VOICE_CLONE_JS.includes("'elevenlabs': 'voice.elevenlabsApiRequired'"));
    assert.ok(VOICE_CLONE_JS.includes("API 管理簿中填写 ElevenLabs API Key"));
});

test('text redrawn on localechange stays readable when the locale pack failed to load', () => {
    const read = (...parts) => fs.readFileSync(path.join(ROOT, 'static', ...parts), 'utf8').replace(/\r\n/g, '\n');
    const i18n = read('i18n-i18next.js');
    const window = {};
    const nodes = {
        audioFile: { files: [] },
        fileNameDisplay: { textContent: '' },
    };
    const context = vm.createContext({
        window,
        console: { warn() {} },
        document: { getElementById: id => nodes[id] || null, querySelector: () => null },
        workshopReferenceFile: null,
    });
    // 用真正的降级版 window.t：没有译文，只认调用方给的默认文案
    vm.runInContext(sliceBetween(i18n, 'function fallbackDefaultText(', '/**'), context);
    vm.runInContext(sliceBetween(i18n.slice(i18n.indexOf('function exportFallbackFunctions(')), 'window.t = function', 'if (temporary)'), context);
    assert.equal(window.t('voice.noFileSelected'), 'voice.noFileSelected');

    vm.runInContext(sliceBetween(VOICE_CLONE_JS, 'function updateFileDisplay()', '// 监听文件选择变化'), context);
    context.updateFileDisplay();
    assert.equal(nodes.fileNameDisplay.textContent, '未选择文件');
    context.workshopReferenceFile = { name: 'demo.wav' };
    context.updateFileDisplay();
    assert.equal(nodes.fileNameDisplay.textContent, 'demo.wav（创意工坊预载入）');

    vm.runInContext(sliceBetween(VOICE_CLONE_JS, 'function getVoiceCloneDropdownPlaceholder(', 'function isVoiceCloneDropdownOptionVisible('), context);
    assert.equal(context.getVoiceCloneDropdownPlaceholder(null), '请选择服务商');
    vm.runInContext(sliceBetween(read('js', 'api_key_settings', 'provider-dropdowns.js'), 'function getProviderDropdownPlaceholder(', 'function closeProviderSelectDropdown('), context);
    assert.equal(context.getProviderDropdownPlaceholder(null), '请选择服务商');
});

test('voice_clone.js leaves the chosen file name alone on localechange so the trimmed marker survives', () => {
    const listeners = {};
    const audioFile = { files: [] };
    const calls = [];
    const context = vm.createContext({
        window: { addEventListener(type, fn) { listeners[type] = fn; } },
        document: { getElementById: id => (id === 'audioFile' ? audioFile : null) },
        updateFileDisplay: () => calls.push('display'),
        updateFileButtonText() {},
        updateRegisterButtonText() {},
        syncVoiceCloneSelectDropdowns: () => calls.push('selects'),
    });
    const block = sliceBetween(VOICE_CLONE_JS.replace(/\r\n/g, '\n'), "window.addEventListener('localechange', () => {", '\n});');
    vm.runInContext(`${block}\n});`, context);
    listeners.localechange();
    assert.deepEqual(calls.splice(0), ['display', 'selects']);
    audioFile.files = [{ name: 'trimmed.wav' }];
    listeners.localechange();
    assert.deepEqual(calls, ['selects']);
});
