/* Copyright 2025-2026 Project N.E.K.O. Team; SPDX-License-Identifier: Apache-2.0 */
// Speech-recognition (ASR) slot in Per-Feature Models.
//
// "Follow the voice model provider" leaves recognition to the Core as before.
// Any other choice overrides the Core's recognition on every Core, the free one
// included, for both the live microphone and voice messages; a failure stops
// with an error instead of falling back to another service. The choices come
// from /api/config/api_providers (asr_slot_vendors), never from this file.
//
// Loaded after api_key_settings.js and uses its helpers (getRealKey,
// syncKeyFromBook, setSecretInputValue, Key Book links, the model picker).
// api_key_settings.js calls the entry points below through typeof guards.

const ASR_SLOT_FOLLOW_CORE = 'follow_core';
const ASR_SLOT_CUSTOM_VENDOR = 'custom';
const ASR_SLOT_DEFAULT_TRANSPORT = 'request';
const ASR_SLOT_TRANSCRIPTIONS_PATH = '/audio/transcriptions';
const ASR_SLOT_TEST_TIMEOUT_MS = 70000;

// No prototype: a saved provider named like an Object property ('constructor')
// must read as unknown, not as a registered vendor.
let _asrSlotVendors = Object.create(null);
// The values the page loaded, so a save can tell whether the custom endpoint
// moved while its saved key is still masked.
let _asrSlotSaved = { url: '', transport: '' };
let _asrSlotTestGeneration = 0;
// The request the shown (or pending) test result answers; '' when none.
let _asrSlotTestSignature = '';
let _asrSlotStaleResultListening = false;

function asrSlotText(key, fallback, params = null) {
    if (window.t) {
        const translated = window.t(key, { ...(params || {}), defaultValue: fallback });
        if (translated && translated !== key) return translated;
    }
    return String(fallback).replace(/\{\{\s*(\w+)\s*\}\}/g, (_, name) => (
        params && name in params ? String(params[name]) : ''
    ));
}

function asrSlotElement(id) {
    return document.getElementById(id);
}

function asrSlotVendorLabel(vendor) {
    if (vendor === ASR_SLOT_CUSTOM_VENDOR) {
        return asrSlotText('api.customModelProviderCustom', '自定义');
    }
    const translationKey = `api.assistProviderNames.${vendor}`;
    const translated = window.t ? window.t(translationKey) : '';
    if (translated && translated !== translationKey) return translated;
    const providers = typeof _assistApiProviders === 'object' && _assistApiProviders ? _assistApiProviders : {};
    return (Object.hasOwn(providers, vendor) && providers[vendor] && providers[vendor].name) || vendor;
}

// Inside a sentence: the label without its trailing note, e.g. "Qwen (recommended)" -> "Qwen".
function asrSlotShortVendorLabel(vendor) {
    const label = asrSlotVendorLabel(vendor);
    return label.replace(/\s*[（(][^（()）]*[)）]\s*$/, '') || label;
}

// What the server counts as whitespace: Python's str.isspace(), which its
// strip() and its URL check use. JS \s and trim() differ on two characters,
// U+0085 (Python only) and U+FEFF (JS only), so everything the page checks or
// sends as the slot URL is trimmed and checked with this set instead.
const SERVER_WHITESPACE = '\\t\\n\\v\\f\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000';
const SERVER_TRIM = new RegExp(`^[${SERVER_WHITESPACE}]+|[${SERVER_WHITESPACE}]+$`, 'g');
const SERVER_REFUSED_URL_CHAR = new RegExp(`[${SERVER_WHITESPACE}\\u0000-\\u001f\\u007f]`);

/** The value as the server's str.strip() leaves it. */
function trimLikeServer(value) {
    return String(value || '').replace(SERVER_TRIM, '');
}

/**
 * The request URL a custom endpoint resolves to, or '' when it is unusable.
 * Mirrors main_logic/asr_client/slot.py normalize_custom_asr_url: an absolute
 * http(s) URL with a host and a valid port; a base URL gets
 * /v1/audio/transcriptions, a /v1-style path gets /audio/transcriptions.
 */
function normalizeCustomAsrUrl(rawUrl) {
    const url = trimLikeServer(rawUrl);
    // Like the server: whitespace and ASCII control characters (NUL, DEL...)
    // are refused, although URL() would quietly percent-encode them.
    if (!url || SERVER_REFUSED_URL_CHAR.test(url)) return '';
    // URL() accepts "http:///v1" (host "v1") and an empty port; check the
    // authority by hand first so the result matches the server.
    const authority = /^https?:\/\/(?:[^/?#@]*@)?(\[[^\]/?#]+\]|[^/?#:@[\]]+)(?::(\d*))?(?=[/?#]|$)/i.exec(url);
    if (!authority) return '';
    // An empty port ("host:") means the default one, as on the server.
    if (authority[2]) {
        const port = Number(authority[2]);
        if (!Number.isInteger(port) || port < 1 || port > 65535) return '';
    }
    let parts;
    try {
        parts = new URL(url);
    } catch (_) {
        return '';
    }
    let path = parts.pathname.replace(/\/+$/, '');
    if (!path.toLowerCase().endsWith(ASR_SLOT_TRANSCRIPTIONS_PATH)) {
        path = (path || '/v1') + ASR_SLOT_TRANSCRIPTIONS_PATH;
    }
    const userinfo = parts.username
        ? `${parts.username}${parts.password ? ':' + parts.password : ''}@`
        : '';
    return `${parts.protocol}//${userinfo}${parts.host}${path}${parts.search}`;
}

// What sameAsrEndpoint compares. URL() has already folded the scheme and host
// case and dropped a default port; like utils/http/url.py endpoint_identity,
// one trailing dot on a DNS name is the same host (only one: "host.." is not).
function asrEndpointIdentity(rawUrl) {
    const normalized = normalizeCustomAsrUrl(rawUrl);
    if (!normalized) return trimLikeServer(rawUrl);
    const parts = new URL(normalized);
    const userinfo = parts.username
        ? `${parts.username}${parts.password ? ':' + parts.password : ''}@`
        : '';
    const host = parts.hostname.replace(/\.$/, '');
    const port = parts.port ? `:${parts.port}` : '';
    return `${parts.protocol}//${userinfo}${host}${port}${parts.pathname}${parts.search}`;
}

function sameAsrEndpoint(left, right) {
    const a = asrEndpointIdentity(left);
    return Boolean(a) && a === asrEndpointIdentity(right);
}

function asrMaskedKey() {
    return typeof MASKED_SECRET_SENTINEL === 'string' ? MASKED_SECRET_SENTINEL : '__NEKO_SECRET_MASKED__';
}

function isMaskedAsrKey(value) {
    return value === asrMaskedKey();
}

// A named vendor's key is its Key Book entry, including one typed there but
// not saved yet. Some vendors have no Key Book field at all (restricted ones
// are not rendered for mainland users) though a saved slot can still name
// them: that can only mean the saved key, so send the mask. A field the user
// cleared stays empty.
function asrSlotVendorKey(vendor) {
    const bookKey = syncKeyFromBook(vendor);
    return bookKey === null ? asrMaskedKey() : bookKey;
}

function populateAsrSlotVendors(vendors) {
    const list = Array.isArray(vendors)
        ? vendors.filter(entry => entry && typeof entry.key === 'string' && entry.key)
        : [];
    _asrSlotVendors = Object.create(null);
    list.forEach(entry => { _asrSlotVendors[entry.key] = entry; });
    const select = asrSlotElement('asrModelProvider');
    if (!select) return;
    const previous = select.value;
    select.replaceChildren();
    appendModelProviderOption(select, ASR_SLOT_FOLLOW_CORE, 'api.customModelProviderFollowCore', '跟随语音模型供应商');
    list.forEach(entry => {
        const restricted = !!isProviderRestricted(entry.key);
        // Keep a saved restricted choice visible without offering it.
        if (restricted && entry.key !== previous) return;
        appendAsrSlotOption(select, entry.key, restricted);
    });
    if (previous && previous !== ASR_SLOT_FOLLOW_CORE && !_asrSlotVendors[previous]) {
        appendAsrSlotOption(select, previous, !!isProviderRestricted(previous));
    }
    select.value = previous || ASR_SLOT_FOLLOW_CORE;
    if (!select.dataset.asrSlotChangeAttached) {
        select.addEventListener('change', () => onAsrSlotProviderChange());
        select.dataset.asrSlotChangeAttached = 'true';
    }
    updateAsrSlotHint();
}

function appendAsrSlotOption(select, vendor, disabled) {
    const option = document.createElement('option');
    option.value = vendor;
    option.textContent = asrSlotVendorLabel(vendor);
    option.disabled = disabled;
    select.appendChild(option);
    return option;
}

function updateAsrSlotHint() {
    const hint = asrSlotElement('asr-slot-hint');
    const select = asrSlotElement('asrModelProvider');
    if (!hint || !select) return;
    const vendor = select.value || ASR_SLOT_FOLLOW_CORE;
    const key = asrSlotElement('asrModelApiKey');
    if (key) {
        key.placeholder = vendor === ASR_SLOT_CUSTOM_VENDOR || !_asrSlotVendors[vendor]
            ? asrSlotText('api.asrSlot.keyPlaceholderCustom', '自建服务没有设置 Key 时可以留空')
            : asrSlotText('api.asrSlot.keyPlaceholderKeyBook', '使用 API 管理簿里该服务商的 Key');
    }
    if (vendor === ASR_SLOT_FOLLOW_CORE) {
        hint.textContent = asrSlotText(
            'api.asrSlot.hintFollow',
            '识别方式和以前一样：由语音模型供应商和麦克风面板的设置决定。'
        );
        hint.hidden = false;
        return;
    }
    // A chosen service needs no routing notes; a custom endpoint still gets
    // the address rules it has to follow.
    const text = vendor === ASR_SLOT_CUSTOM_VENDOR
        ? asrSlotText(
            'api.asrSlot.hintCustom',
            '自定义端点需要兼容 OpenAI 的 /v1/audio/transcriptions 接口，地址填到 /v1 或只填主机和端口都可以。'
        )
        : '';
    hint.textContent = text;
    hint.hidden = !text;
}

function onAsrSlotProviderChange({ loading = false } = {}) {
    const select = asrSlotElement('asrModelProvider');
    const url = asrSlotElement('asrModelUrl');
    const model = asrSlotElement('asrModelId');
    const key = asrSlotElement('asrModelApiKey');
    if (!select || !url || !model || !key) return;
    const vendor = select.value || ASR_SLOT_FOLLOW_CORE;
    const meta = _asrSlotVendors[vendor];
    const follow = vendor === ASR_SLOT_FOLLOW_CORE;
    const custom = vendor === ASR_SLOT_CUSTOM_VENDOR;
    const fields = asrSlotElement('asr-endpoint-fields');
    if (fields) fields.style.display = follow ? 'none' : '';
    if (!loading) {
        // A key never follows a provider change: it belongs to the endpoint it
        // was entered for.
        url.value = custom ? '' : (meta?.default_url || '');
        model.value = meta?.default_model || '';
        setSecretInputValue('asrModelApiKey', '');
        hideAsrSlotStatus();
    }
    if (follow || (meta && !custom)) {
        // Named vendors use their fixed endpoint and their Key Book key.
        url.value = follow ? '' : (meta.default_url || '');
        if (follow) model.value = '';
        else if (!model.value) model.value = meta.default_model || '';
        setSecretInputValue('asrModelApiKey', '');
    }
    const known = follow || !!meta;
    url.readOnly = known && !custom;
    key.disabled = known && !custom;
    if (meta && !custom && !follow) {
        ensureKeyBookLink(key, vendor);
    } else {
        removeKeyBookLink(key);
    }
    clearAsrSlotTestResult();
    updateAsrSlotHint();
    syncProviderSelectDropdowns(select);
    refreshAsrModelPicker();
}

// The ASR card is outside MODEL_TYPES, so none of the per-slot listeners in
// api_key_settings.js refresh its model picker. Every path that changes what
// resolveAsrModelPickerRequest reads (provider, URL, key) calls this instead.
// Key Book edits already refresh every picker through invalidateModelLists.
function refreshAsrModelPicker() {
    if (typeof scheduleModelIdHintsRefresh === 'function') scheduleModelIdHintsRefresh(['asr']);
}

function loadAsrSlotSettings(data) {
    const select = asrSlotElement('asrModelProvider');
    if (!select || !data) return;
    // The server reads the provider case-insensitively (and saves it lower-case).
    const provider = String(data.asrModelProvider || '').trim().toLowerCase() || ASR_SLOT_FOLLOW_CORE;
    if (!Array.from(select.options).some(option => option.value === provider)) {
        appendAsrSlotOption(select, provider, !!isProviderRestricted(provider));
    }
    select.value = provider;
    asrSlotElement('asrModelUrl').value = data.asrModelUrl || '';
    asrSlotElement('asrModelId').value = data.asrModelId || '';
    setSecretInputValue('asrModelApiKey', data.asrModelApiKey || '');
    _asrSlotSaved = {
        url: data.asrModelUrl || '',
        transport: String(data.asrModelTransport || '').trim(),
    };
    if (provider === ASR_SLOT_FOLLOW_CORE || _asrSlotVendors[provider]) {
        onAsrSlotProviderChange({ loading: true });
    } else {
        updateAsrSlotHint();
        refreshAsrModelPicker();
    }
    renderAsrSlotStatus(data);
}

function asrSlotTransport(vendor) {
    const meta = _asrSlotVendors[vendor];
    if (!meta) return _asrSlotSaved.transport;
    const transports = Array.isArray(meta.transports) ? meta.transports : [];
    if (transports.includes(_asrSlotSaved.transport)) return _asrSlotSaved.transport;
    return transports[0] || ASR_SLOT_DEFAULT_TRANSPORT;
}

function asrSlotSettingsPayload() {
    const select = asrSlotElement('asrModelProvider');
    if (!select) return {};
    const vendor = select.value || ASR_SLOT_FOLLOW_CORE;
    const known = vendor === ASR_SLOT_FOLLOW_CORE || Object.hasOwn(_asrSlotVendors, vendor);
    const read = id => {
        const value = asrSlotElement(id).value;
        // Unknown providers (metadata missing) round-trip verbatim.
        if (!known) return value;
        return id === 'asrModelUrl' ? trimLikeServer(value) : value.trim();
    };
    return {
        asrModelProvider: vendor,
        asrModelTransport: vendor === ASR_SLOT_FOLLOW_CORE
            ? (_asrSlotSaved.transport || ASR_SLOT_DEFAULT_TRANSPORT)
            : asrSlotTransport(vendor),
        asrModelUrl: read('asrModelUrl'),
        asrModelId: read('asrModelId'),
        asrModelApiKey: getRealKey(asrSlotElement('asrModelApiKey')),
    };
}

/**
 * Whether this save leaves the slot able to run. With the master switch off
 * the slot does not run and its card is hidden, so the server does not check
 * that it could run either (main_routers/config_router/core_config.py).
 * A page without the switch saves it off (saveApiKey sends false), so it
 * reads as off here too.
 */
function asrSlotRunsAfterSave() {
    const toggle = document.getElementById('enableCustomApi');
    return !!(toggle && toggle.checked);
}

/** A localized reason the server would reject the slot, or null. */
function validateAsrSlotSettings() {
    const select = asrSlotElement('asrModelProvider');
    if (!select || select.value !== ASR_SLOT_CUSTOM_VENDOR) return null;
    const url = asrSlotElement('asrModelUrl').value;
    // A retained key stays paired with its address whatever the switch says.
    if (asrSlotRunsAfterSave() && !normalizeCustomAsrUrl(url)) {
        return asrSlotText(
            'api.asrSlot.invalidUrl',
            '语音识别的 API URL 需要是 http:// 或 https:// 开头的完整地址，例如 http://192.168.1.5:8081'
        );
    }
    const key = getRealKey(asrSlotElement('asrModelApiKey'));
    // An unchanged address (even an empty or half-filled draft) keeps the key
    // where it was; the server compares the same way, without blanks.
    const urlUnchanged = trimLikeServer(url) === trimLikeServer(_asrSlotSaved.url);
    if (isMaskedAsrKey(key) && !urlUnchanged && !sameAsrEndpoint(_asrSlotSaved.url, url)) {
        return asrSlotText(
            'api.asrSlot.keyRetype',
            '语音识别的地址改了，已保存的 Key 不会带到新地址。请重新填写 Key，或清空它。'
        );
    }
    return null;
}

function resetAsrSlotSettings() {
    const select = asrSlotElement('asrModelProvider');
    if (!select) return;
    select.value = ASR_SLOT_FOLLOW_CORE;
    onAsrSlotProviderChange();
}

function resolveAsrModelPickerRequest() {
    const select = asrSlotElement('asrModelProvider');
    const vendor = select ? select.value : '';
    if (!vendor) return { reason: 'noProvider' };
    if (vendor === ASR_SLOT_FOLLOW_CORE) return { reason: 'follow' };
    if (vendor === ASR_SLOT_CUSTOM_VENDOR) {
        return buildCustomModelListRequest(
            trimLikeServer(asrSlotElement('asrModelUrl').value),
            getRealKey(asrSlotElement('asrModelApiKey')),
            'asr'
        );
    }
    if (!_asrSlotVendors[vendor]) return { reason: 'unsupported' };
    const request = buildProviderModelListRequest(vendor, asrSlotVendorKey(vendor));
    if (request.body) request.body.model_type = 'asr';
    return request;
}

// ---- saved-state warning --------------------------------------------------

function renderAsrSlotStatus(data) {
    const box = asrSlotElement('asr-slot-status');
    if (!box) return;
    const availability = data && data.asrSlotActive ? data.asrSlotAvailability : null;
    let text = '';
    if (availability === 'missing_credentials') {
        text = asrSlotText(
            'api.asrSlot.statusMissingKey',
            '已保存的语音识别还没有可用的 Key，开启语音时会报错。请在 API 管理簿里填写 {{provider}} 的 Key。',
            { provider: asrSlotShortVendorLabel(data.asrSlotProvider || '') }
        );
    } else if (availability === 'misconfigured') {
        text = asrSlotText(
            'api.asrSlot.statusMisconfigured',
            '已保存的语音识别配置无效，开启语音时会报错。请重新选择服务商或修改地址。'
        );
    }
    box.textContent = text;
    box.hidden = !text;
}

function hideAsrSlotStatus() {
    const box = asrSlotElement('asr-slot-status');
    if (!box) return;
    box.textContent = '';
    box.hidden = true;
}

// ---- connectivity test ----------------------------------------------------

const ASR_SLOT_TEST_ERRORS = {
    auth_failed: 'API Key 无效或已过期',
    rate_limited: '请求过于频繁，请稍后再试',
    timeout: '请求超时',
    invalid_response: '返回的不是可识别的转写结果',
    rejected: '服务拒绝了这次识别请求，请检查 URL 和模型 ID',
    server_error: '识别服务已连通，但处理请求时出错，请查看服务端日志',
    connection_refused: '无法连接到识别服务，请检查 URL 是否可达',
    missing_params: '请填写 http(s) 开头的 API URL',
    key_required: '还没有可用的 Key',
    unsupported: '该服务商不支持语音识别',
    backend_unavailable: '无法连接到本地服务',
    config_unreadable: '配置文件读取失败，请检查 core_config.json',
    unknown: '识别请求失败',
};

function asrSlotTestErrorText(result) {
    const code = result && Object.hasOwn(ASR_SLOT_TEST_ERRORS, result.error_code) ? result.error_code : 'unknown';
    return asrSlotText(`api.asrSlot.error.${code}`, ASR_SLOT_TEST_ERRORS[code]);
}

function setAsrSlotTestResult(text, state) {
    const result = asrSlotElement('asrSlotTestResult');
    if (!result) return;
    result.textContent = text;
    result.dataset.state = state || '';
    result.style.color = state === 'ok' ? 'var(--nk-ok)' : (state === 'failed' ? 'var(--nk-warn)' : '');
}

function clearAsrSlotTestResult() {
    _asrSlotTestGeneration += 1;
    _asrSlotTestSignature = '';
    const button = asrSlotElement('asrSlotTestBtn');
    if (button) button.disabled = false;
    setAsrSlotTestResult('', '');
}

function asrSlotTestRequestBody() {
    const vendor = asrSlotElement('asrModelProvider').value;
    const custom = vendor === ASR_SLOT_CUSTOM_VENDOR;
    return {
        provider_key: vendor,
        url: custom ? trimLikeServer(asrSlotElement('asrModelUrl').value) : '',
        // A masked value means the saved key.
        api_key: custom
            ? getRealKey(asrSlotElement('asrModelApiKey'))
            : asrSlotVendorKey(vendor),
        model: asrSlotElement('asrModelId').value.trim(),
    };
}

function asrSlotTestRequestSignature() {
    return asrSlotElement('asrModelProvider') ? JSON.stringify(asrSlotTestRequestBody()) : '';
}

// A result belongs to the request that produced it. A vendor's key lives in
// the Key Book, outside this card, and can also be written there from other
// key inputs, so compare the request itself instead of listening to fields.
function dropStaleAsrSlotTestResult() {
    if (_asrSlotTestSignature && asrSlotTestRequestSignature() !== _asrSlotTestSignature) {
        clearAsrSlotTestResult();
    }
}

function onAsrSlotKeyBookSynced(event) {
    // Only the selected vendor's own Key Book write can change the request.
    // A language switch rebuilds the Key Book empty and restores it one
    // vendor at a time: another vendor's write can arrive while this one is
    // still empty, and comparing then would drop a result that still holds.
    const providerKey = event && event.detail && event.detail.providerKey;
    const select = asrSlotElement('asrModelProvider');
    if (providerKey && select && providerKey !== select.value) return;
    dropStaleAsrSlotTestResult();
}

async function testAsrSlotConnectivity() {
    const select = asrSlotElement('asrModelProvider');
    const button = asrSlotElement('asrSlotTestBtn');
    if (!select || select.value === ASR_SLOT_FOLLOW_CORE) return;
    if (select.value === ASR_SLOT_CUSTOM_VENDOR && !normalizeCustomAsrUrl(asrSlotElement('asrModelUrl').value)) {
        // Nothing is sent, but the hint still answers this request: fixing the
        // address makes it stale like any other result.
        _asrSlotTestSignature = asrSlotTestRequestSignature();
        setAsrSlotTestResult(asrSlotText(
            'api.asrSlot.invalidUrl',
            '语音识别的 API URL 需要是 http:// 或 https:// 开头的完整地址，例如 http://192.168.1.5:8081'
        ), 'failed');
        return;
    }
    const generation = ++_asrSlotTestGeneration;
    const signature = asrSlotTestRequestSignature();
    _asrSlotTestSignature = signature;
    if (button) button.disabled = true;
    setAsrSlotTestResult(asrSlotText('api.asrSlot.testing', '正在测试…'), 'testing');
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), ASR_SLOT_TEST_TIMEOUT_MS) : null;
    let result;
    try {
        const response = await fetch('/api/config/test_asr_connectivity', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: signature,
            signal: controller ? controller.signal : undefined,
        });
        result = response.ok ? await response.json() : { success: false, error_code: 'backend_unavailable' };
    } catch (error) {
        result = { success: false, error_code: error && error.name === 'AbortError' ? 'timeout' : 'backend_unavailable' };
    } finally {
        if (timer) clearTimeout(timer);
    }
    if (generation !== _asrSlotTestGeneration) return;
    // Changed without an event on the way (a key written programmatically).
    if (asrSlotTestRequestSignature() !== signature) {
        clearAsrSlotTestResult();
        return;
    }
    if (button) button.disabled = false;
    if (result && result.success) {
        setAsrSlotTestResult(asrSlotText('api.asrSlot.testOk', '连接成功，可以识别'), 'ok');
    } else {
        setAsrSlotTestResult(asrSlotText(
            'api.asrSlot.testFailed', '测试失败：{{error}}', { error: asrSlotTestErrorText(result) }
        ), 'failed');
    }
}

function initAsrSlotSettings() {
    const button = asrSlotElement('asrSlotTestBtn');
    if (button && !button.dataset.asrSlotTestAttached) {
        button.addEventListener('click', () => { testAsrSlotConnectivity(); });
        button.dataset.asrSlotTestAttached = 'true';
    }
    ['asrModelUrl', 'asrModelId', 'asrModelApiKey'].forEach(id => {
        const input = asrSlotElement(id);
        if (input && !input.dataset.asrSlotInputAttached) {
            input.addEventListener('input', () => {
                // Only a different request makes the result stale: a trailing
                // space the request trims away keeps it (and a pending answer).
                dropStaleAsrSlotTestResult();
                hideAsrSlotStatus();
                refreshAsrModelPicker();
            });
            input.dataset.asrSlotInputAttached = 'true';
        }
    });
    if (!_asrSlotStaleResultListening) {
        // Bubbling listeners run after the field's own handlers have stored the new key.
        document.addEventListener('input', dropStaleAsrSlotTestResult);
        document.addEventListener('change', dropStaleAsrSlotTestResult);
        // Keys written into the Key Book from code (the Core key, after its
        // debounce) fire no input event.
        document.addEventListener('neko:key-book-synced', onAsrSlotKeyBookSynced);
        _asrSlotStaleResultListening = true;
    }
    updateAsrSlotHint();
}

if (typeof window !== 'undefined' && typeof document !== 'undefined' && document.addEventListener) {
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initAsrSlotSettings);
    } else {
        initAsrSlotSettings();
    }
    window.addEventListener('localechange', () => {
        const select = asrSlotElement('asrModelProvider');
        if (!select) return;
        Array.from(select.options).forEach(option => {
            if (option.value !== ASR_SLOT_FOLLOW_CORE) option.textContent = asrSlotVendorLabel(option.value);
        });
        updateAsrSlotHint();
        syncProviderSelectDropdowns(select, { rebuild: true });
    });
}
