// 允许的来源列表
const ALLOWED_ORIGINS = [window.location.origin];
const MINIMAX_PREFIX_MAX_LENGTH = 10;
let workshopReferenceFile = null;
let workshopReferenceAudioUrl = '';
let providerTouchedByUser = false;
let suppressProviderTouchedTracking = false;
let activeVoicePreviewNotice = null;
// 防止并发应用音色的可重入守卫
let isApplyingVoice = false;
const VOICE_CLONE_PROVIDER_REGISTRY_KEYS = Object.freeze({
    cosyvoice: 'qwen',
    cosyvoice_intl: 'qwen_intl',
    minimax: 'minimax',
    minimax_intl: 'minimax_intl',
    elevenlabs: 'elevenlabs',
    mimo: 'mimo',
    vllm_omni: 'vllm_omni',
    doubao_tts: 'doubao_tts',
    glm_tts: 'glm',
});
const VOICE_CLONE_RESTRICTED_REGISTRY_KEYS = new Set([
    'qwen_intl',
    'minimax_intl',
    'elevenlabs',
]);
const VOICE_CLONE_PROVIDER_KEY_FIELDS = Object.freeze([
    ['cosyvoice', 'assistApiKeyQwen'],
    ['cosyvoice_intl', 'assistApiKeyQwenIntl'],
    ['minimax', 'assistApiKeyMinimax'],
    ['minimax_intl', 'assistApiKeyMinimaxIntl'],
    ['elevenlabs', 'assistApiKeyElevenlabs'],
    ['mimo', 'assistApiKeyMimo'],
    ['doubao_tts', 'assistApiKeyDoubaoTts'],
    ['glm_tts', 'assistApiKeyGlm'],
]);
const voiceCloneProviderRestrictionState = {
    loaded: false,
    loadingPromise: null,
    isMainlandChinaUser: false,
    apiKeyRegistry: {},
    ttsProviders: {},
};
const voiceCloneApiConfigState = {
    loaded: false,
    loadingPromise: null,
    cfg: null,
    isLocalTts: false,
};
const VOICE_CLONE_LOADER_FETCH_TIMEOUT_MS = 5000;
const VOICE_CLONE_LOADER_FETCH_ATTEMPTS = 3;
const VOICE_CLONE_LOADER_FETCH_BACKOFF_MS = 250;
function sleepVoiceCloneLoaderRetry(ms) {
    return new Promise(resolve => setTimeout(resolve, ms));
}

async function fetchVoiceCloneLoaderResponse(url, options = {}) {
    let lastError = null;
    for (let attempt = 1; attempt <= VOICE_CLONE_LOADER_FETCH_ATTEMPTS; attempt += 1) {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), VOICE_CLONE_LOADER_FETCH_TIMEOUT_MS);
        try {
            const response = await fetch(url, {
                ...options,
                signal: controller.signal,
            });
            if (response.ok || response.status < 500 || attempt >= VOICE_CLONE_LOADER_FETCH_ATTEMPTS) {
                return response;
            }
            lastError = new Error(`API returned ${response.status}`);
        } catch (error) {
            lastError = error;
            if (attempt >= VOICE_CLONE_LOADER_FETCH_ATTEMPTS) break;
        } finally {
            clearTimeout(timeoutId);
        }
        await sleepVoiceCloneLoaderRetry(VOICE_CLONE_LOADER_FETCH_BACKOFF_MS * attempt);
    }
    throw lastError || new Error('请求失败');
}

async function fetchVoiceCloneLoaderJson(url, options = {}) {
    const response = await fetchVoiceCloneLoaderResponse(url, options);
    let data = null;
    try {
        data = await response.json();
    } catch (error) {
        if (response.ok) {
            throw error;
        }
    }
    if (!response.ok) {
        throw new Error(`API returned ${response.status}`);
    }
    return data;
}

const VOICE_CLONE_KEY_BOOK_SKIP_PROVIDERS = new Set(['vllm_omni']);
const VOICE_CLONE_MIMO_TOKEN_PLAN_KEY_FIELD = 'assistApiKeyMimoTokenPlan';
const VOICE_CLONE_MIMO_TOKEN_PLAN_PROVIDER_KEY = 'mimo_token_plan';
const VOICE_CLONE_MIMO_ACTIVE_PROVIDER_KEY = 'mimo_active';

function resolveVoiceCloneKeyBookProviderKey(provider, cfg = voiceCloneApiConfigState.cfg) {
    const raw = typeof provider === 'string' && provider.trim()
        ? provider.trim()
        : ((document.getElementById('voiceProvider') || {}).value || '').trim();
    if (!raw || VOICE_CLONE_KEY_BOOK_SKIP_PROVIDERS.has(raw)) {
        return '';
    }
    if (raw === 'mimo') {
        if (!cfg) {
            return VOICE_CLONE_MIMO_ACTIVE_PROVIDER_KEY;
        }
        return getActiveMimoKeyField(cfg) === VOICE_CLONE_MIMO_TOKEN_PLAN_KEY_FIELD
            ? VOICE_CLONE_MIMO_TOKEN_PLAN_PROVIDER_KEY
            : 'mimo';
    }
    const registryKey = getVoiceCloneProviderRegistryKey(raw);
    return registryKey && !VOICE_CLONE_KEY_BOOK_SKIP_PROVIDERS.has(registryKey)
        ? registryKey
        : '';
}

function buildApiKeySettingsUrl(focusKeyBook, providerKey = '') {
    if (!focusKeyBook) return '/api_key';
    const normalizedProvider = typeof providerKey === 'string' ? providerKey.trim() : '';
    if (!normalizedProvider) return '/api_key?focus=key_book';
    return `/api_key?focus=key_book&provider=${encodeURIComponent(normalizedProvider)}`;
}

let apiKeyBookFocusRequestSeq = 0;

function createApiKeyBookFocusRequestId() {
    apiKeyBookFocusRequestSeq += 1;
    return `kb-focus-${Date.now().toString(36)}-${apiKeyBookFocusRequestSeq}-${Math.random().toString(36).slice(2, 8)}`;
}

function notifyApiSettingsKeyBookFocus(win, providerKey = '') {
    if (!win) return;
    const normalizedProvider = typeof providerKey === 'string' ? providerKey.trim() : '';
    const requestId = createApiKeyBookFocusRequestId();
    const payload = normalizedProvider
        ? { type: 'focus_api_key_book', providerKey: normalizedProvider, requestId }
        : { type: 'focus_api_key_book', requestId };
    [250, 800, 1500].forEach(delay => {
        setTimeout(() => {
            try {
                win.postMessage(payload, window.location.origin);
            } catch (_) { }
        }, delay);
    });
}

// 打开API设置页（带弹窗拦截回退）
let noApiModalHideEpoch = 0;
function openApiSettings(options = {}) {
    const safeOptions = (options && typeof options === 'object'
        && !(typeof Event !== 'undefined' && options instanceof Event))
        ? options
        : {};
    const focusKeyBook = !!safeOptions.focusKeyBook;
    const triggerButton = safeOptions.triggerButton || null;
    const explicitProviderKey = typeof safeOptions.providerKey === 'string'
        ? safeOptions.providerKey.trim()
        : '';
    const providerKey = focusKeyBook
        ? (explicitProviderKey && !VOICE_CLONE_KEY_BOOK_SKIP_PROVIDERS.has(explicitProviderKey)
            ? explicitProviderKey
            : (typeof safeOptions.provider === 'string'
                ? resolveVoiceCloneKeyBookProviderKey(safeOptions.provider)
                : ''))
        : '';
    const url = buildApiKeySettingsUrl(focusKeyBook, providerKey);
    const windowName = 'neko_api_key';
    const features = typeof window.buildApiKeySettingsWindowFeatures === 'function'
        ? window.buildApiKeySettingsWindowFeatures()
        : undefined;
    const win = typeof window.openOrFocusWindow === 'function'
        ? window.openOrFocusWindow(url, windowName, features)
        : window.open(url, windowName, features);
    if (win) {
        const modal = document.getElementById('noApiModal');
        if (modal && modal.style.display !== 'none') {
            const hideEpoch = ++noApiModalHideEpoch;
            const modalPrimaryBtn = triggerButton && modal.contains(triggerButton)
                ? triggerButton
                : modal.querySelector('.no-api-modal-btn.is-just-lit');
            const hideModalNow = () => {
                if (hideEpoch !== noApiModalHideEpoch) return;
                modal.style.display = 'none';
            };
            if (modalPrimaryBtn && window.NekoUI && typeof window.NekoUI.waitFlash === 'function') {
                window.NekoUI.waitFlash(modalPrimaryBtn).then(hideModalNow, hideModalNow);
            } else {
                hideModalNow();
            }
        }
        if (typeof win.focus === 'function') {
            try {
                win.focus();
            } catch (_) {}
        }
        if (focusKeyBook) {
            notifyApiSettingsKeyBookFocus(win, providerKey);
        }
    } else {
        location.href = url;
    }
}

function openApiSettingsKeyBook(options = {}) {
    const safeOptions = (options && typeof options === 'object'
        && !(typeof Event !== 'undefined' && options instanceof Event)
        && !('target' in options && 'type' in options))
        ? options
        : {};
    const explicitProviderKey = typeof safeOptions.providerKey === 'string' ? safeOptions.providerKey.trim() : '';
    const providerKey = explicitProviderKey
        ? (VOICE_CLONE_KEY_BOOK_SKIP_PROVIDERS.has(explicitProviderKey) ? '' : explicitProviderKey)
        : resolveVoiceCloneKeyBookProviderKey(safeOptions.provider);
    openApiSettings({
        ...safeOptions,
        focusKeyBook: true,
        providerKey,
    });
}

// 安全地解析 fetch 响应：当后端/反向代理返回 HTML（404/502/504/网关错误等）时
// 不应抛出 "Unexpected token '<', '<html>...' is not valid JSON"，而应返回带状态码的可读错误。
async function safeReadResponse(res) {
    const contentType = (res.headers.get('content-type') || '').toLowerCase();
    // 识别 application/json 以及 RFC 6839 的结构化后缀（如 application/problem+json,
    // application/vnd.api+json 等），它们都是合法 JSON。
    const isJsonContentType = contentType.includes('application/json') || /\+json(\s*;|\s*$)/.test(contentType);
    if (isJsonContentType) {
        try {
            return { data: await res.json(), nonJson: false, text: '' };
        } catch (_) {
            // Content-Type 声明 JSON 但解析失败，落到文本分支
        }
    }
    let text = '';
    try { text = await res.text(); } catch (_) { text = ''; }
    return { data: null, nonJson: true, text };
}

function buildNonJsonError(res, text) {
    // 去除 HTML 标签并截断，避免把整段 HTML 报告给用户
    const snippet = text
        ? text.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 120)
        : '';
    if (window.t) {
        if (res.status === 404) {
            return window.t('voice.serverRouteNotFound', { status: res.status });
        }
        return window.t('voice.serverNonJsonError', {
            status: res.status,
            snippet: snippet || res.statusText || ''
        });
    }
    if (res.status === 404) {
        return `接口未找到 (HTTP 404)，请确认服务端已正确部署并重启`;
    }
    return `服务端返回了非JSON响应 (HTTP ${res.status})${snippet ? ': ' + snippet : ''}`;
}

// 把后端错误响应体转成可读消息：
// 只有在 errors.<code> 翻译确实存在时才使用 i18n，否则回退到响应自带文案，
// 避免 i18next 的「缺失 key 回退成 key 本身」行为把 "errors.XXX_UNKNOWN" 直接丢给用户。
function resolveBackendErrorMsg(data, status) {
    if (data && data.code && window.t) {
        const i18nKey = 'errors.' + data.code;
        const translated = window.t(i18nKey, data.details || {});
        if (translated && translated !== i18nKey) {
            return translated;
        }
    }
    return (data && (data.detail || data.message || data.error)) || `API returned ${status}`;
}

function normalizeVoicePreviewLanguage(rawLanguage) {
    const current = String(rawLanguage || '').trim().toLowerCase();
    if (!current || current === 'auto') return 'zh-CN';
    if (current === 'tchinese' || current.startsWith('zh-tw') || current.startsWith('zh-hk') || current.includes('hant')) return 'zh-TW';
    if (current === 'schinese' || current.startsWith('zh')) return 'zh-CN';
    if (current === 'english' || current.startsWith('en')) return 'en';
    if (current === 'japanese' || current.startsWith('ja')) return 'ja';
    if (current === 'koreana' || current === 'korean' || current.startsWith('ko')) return 'ko';
    if (current === 'russian' || current.startsWith('ru')) return 'ru';
    if (current === 'spanish' || current === 'latam' || current.startsWith('es')) return 'es';
    if (current === 'portuguese' || current === 'brazilian' || current.startsWith('pt')) return 'pt';
    return 'en';
}

function voiceCloneI18n(key, fallback) {
    return VoiceDisplayUtils.t(key, fallback);
}

function getNativeProviderShortName(provider) {
    return VoiceDisplayUtils.providerShortName(provider, {
        freeKey: 'voice.providerFreeApi',
        freeFallback: 'Free API',
    });
}

function getNativeVoiceProviderLabel(nativeEntries) {
    if (!Array.isArray(nativeEntries)) return '';
    for (const [, voiceData] of nativeEntries) {
        const provider = voiceData && String(voiceData.provider || '').trim();
        const configuredLabel = voiceData && String(voiceData.provider_label || '').trim();
        // Configured presets share the Custom API source label without losing
        // the provider key that owns preview and synthesis behavior.
        // 配置音色共用“自定义 API”来源名，provider key 仍负责试听与合成路由。
        if (VoiceDisplayUtils.isKnownProvider(configuredLabel)) {
            return getNativeProviderShortName(configuredLabel);
        }
        if (VoiceDisplayUtils.isKnownProvider(provider)) {
            return getNativeProviderShortName(provider);
        }
        const label = configuredLabel || provider;
        if (label) return String(label);
    }
    return '';
}

function formatNativeVoiceLabel(nativeEntries) {
    const providerLabel = getNativeVoiceProviderLabel(nativeEntries);
    if (providerLabel) {
        return window.t
            ? window.t('voice.nativePresetLabel', { provider: providerLabel })
            : providerLabel + ' 原生音色';
    }
    return window.t ? window.t('voice.nativePresetLabelGeneric') : '原生预设音色';
}

function getNativeVoiceDisplayName(voiceId, voiceData) {
    return VoiceDisplayUtils.nativeVoiceDisplayName(voiceId, voiceData);
}

function getVoicePreviewLanguage() {
    const candidates = [
        window.i18n && window.i18n.language,
        window.localStorage && window.localStorage.getItem('i18nextLng'),
        document.documentElement && document.documentElement.lang,
        navigator.language,
        window.localStorage && window.localStorage.getItem('locale')
    ];

    for (let index = 0; index < candidates.length; index += 1) {
        const candidate = String(candidates[index] || '').trim();
        if (candidate && candidate.toLowerCase() !== 'auto') {
            return normalizeVoicePreviewLanguage(candidate);
        }
    }
    return 'zh-CN';
}

function appendVoiceApplyStatus(resultDiv, message, className = '') {
    if (!resultDiv) return;
    if (resultDiv.textContent || resultDiv.childNodes.length) {
        resultDiv.appendChild(document.createElement('br'));
    }
    const statusSpan = document.createElement('span');
    if (className) statusSpan.className = className;
    statusSpan.textContent = message;
    resultDiv.appendChild(statusSpan);
}

function notifyVoiceIdUpdated(voiceId, characterName, sessionRestarted) {
    const payload = { type: 'voice_id_updated', voice_id: voiceId, lanlan_name: characterName, session_restarted: sessionRestarted };
    if (window.parent !== window) {
        try { window.parent.postMessage(payload, window.location.origin); } catch (e) { }
    }
    if (window.opener && !window.opener.closed) {
        try { window.opener.postMessage(payload, window.location.origin); } catch (e) { }
    }
}

function createVoiceConfigSwitchOpId(characterName) {
    return 'voice-config-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8) + '-' + (characterName || 'current');
}

function notifyVoiceConfigSwitching(characterName, active, opId) {
    const payload = {
        action: 'voice_config_switching',
        type: 'voice_config_switching',
        active: !!active,
        op_id: opId || '',
        lanlan_name: characterName || '',
        timestamp: Date.now()
    };

    if (typeof BroadcastChannel !== 'undefined') {
        try {
            const channel = new BroadcastChannel('neko_page_channel');
            channel.postMessage(payload);
            setTimeout(() => channel.close(), 1000);
        } catch (_) { /* 跨窗口同步失败时继续走 postMessage 兜底 */ }
    }

    if (window.nekoElectronVoiceConfigSwitching && typeof window.nekoElectronVoiceConfigSwitching.send === 'function') {
        try { window.nekoElectronVoiceConfigSwitching.send(payload); } catch (_) { }
    }

    if (window.parent !== window) {
        try { window.parent.postMessage(payload, window.location.origin); } catch (_) { }
    }
    if (window.opener && !window.opener.closed) {
        try { window.opener.postMessage(payload, window.location.origin); } catch (_) { }
    }
}

async function saveVoiceIdToCurrentCharacter(voiceId) {
    const characterNameInput = document.getElementById('lanlan_name');
    const characterName = (characterNameInput && characterNameInput.value ? characterNameInput.value : '').trim();
    if (!characterName) {
        throw new Error(window.t ? window.t('voice.noCurrentCharacterForApply') : '未找到当前角色，无法应用音色');
    }

    const switchOpId = createVoiceConfigSwitchOpId(characterName);
    notifyVoiceConfigSwitching(characterName, true, switchOpId);
    let resp;
    try {
        resp = await fetch(`/api/characters/catgirl/voice_id/${encodeURIComponent(characterName)}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ voice_id: voiceId })
        });
    } finally {
        notifyVoiceConfigSwitching(characterName, false, switchOpId);
    }
    const { data, nonJson, text } = await safeReadResponse(resp);
    if (!resp.ok) {
        if (data && (data.error || data.detail)) {
            throw new Error(data.error || data.detail);
        }
        throw new Error(buildNonJsonError(resp, text));
    }
    if (nonJson) {
        throw new Error(buildNonJsonError(resp, text));
    }
    if (!data || data.success === false) {
        throw new Error((data && data.error) || (window.t ? window.t('common.unknownError') : '未知错误'));
    }
    notifyVoiceIdUpdated(voiceId, characterName, data.session_restarted);
    return { lanlanName: characterName, result: data };
}

async function getCurrentCharacterVoiceId() {
    const characterNameInput = document.getElementById('lanlan_name');
    const characterName = (characterNameInput && characterNameInput.value ? characterNameInput.value : '').trim();
    if (!characterName) return '';

    const resp = await fetchVoiceCloneLoaderResponse('/api/characters', { cache: 'no-store' });
    const { data, nonJson, text } = await safeReadResponse(resp);
    if (!resp.ok) {
        if (data && (data.error || data.detail)) {
            throw new Error(data.error || data.detail);
        }
        throw new Error(buildNonJsonError(resp, text));
    }
    if (nonJson) {
        throw new Error(buildNonJsonError(resp, text));
    }

    const catgirls = data && data['猫娘'];
    const currentCatgirl = catgirls && catgirls[characterName];
    if (!currentCatgirl || typeof currentCatgirl !== 'object') return '';
    return String(currentCatgirl.voice_id || '').trim();
}

function markSelectedVoiceItem(item, selected) {
    if (!item) return;
    item.classList.toggle('selected', !!selected);
    item.setAttribute('aria-pressed', selected ? 'true' : 'false');
}

async function applyVoiceToCurrentCharacter(voiceId, displayName, item) {
    if (!voiceId) return;
    if (isApplyingVoice) return;
    isApplyingVoice = true;

    const resultDiv = document.getElementById('result');
    const refreshBtn = document.getElementById('refresh-voices-btn');
    const voiceItems = document.querySelectorAll('.voice-list-item');
    const previousSelectedVoiceIds = new Set(
        Array.from(voiceItems)
            .filter(node => node.classList.contains('selected'))
            .map(node => node.dataset.voiceId || '')
            .filter(Boolean)
    );

    voiceItems.forEach(node => {
        node.classList.remove('applying', 'selected');
        node.setAttribute('aria-pressed', 'false');
    });
    if (item) item.classList.add('applying');
    if (refreshBtn) refreshBtn.disabled = true;

    if (resultDiv) {
        resultDiv.className = 'result';
        resultDiv.textContent = window.t ? window.t('voice.applyingVoice', { name: displayName || voiceId }) : `正在应用音色「${displayName || voiceId}」...`;
    }

    try {
        const { result } = await saveVoiceIdToCurrentCharacter(voiceId);
        if (item) {
            item.classList.remove('applying');
            markSelectedVoiceItem(item, true);
            window.VoiceStage?.pulseWave();
        }
        if (resultDiv) {
            resultDiv.className = 'result';
            resultDiv.textContent = window.t ? window.t('voice.applyVoiceSuccess', { name: displayName || voiceId }) : `已将音色「${displayName || voiceId}」应用到当前角色`;
            const statusText = result.session_restarted
                ? (window.t ? window.t('voice.pageWillRefresh') : '当前页面即将自动刷新以应用新语音')
                : (window.t ? window.t('voice.voiceWillTakeEffect') : '新语音将在下次对话时生效');
            appendVoiceApplyStatus(resultDiv, statusText);
        }
    } catch (e) {
        if (item) item.classList.remove('applying');
        voiceItems.forEach(node => markSelectedVoiceItem(node, previousSelectedVoiceIds.has(node.dataset.voiceId || '')));
        const errorMsg = e?.message || e?.toString() || (window.t ? window.t('common.unknownError') : '未知错误');
        if (resultDiv) {
            resultDiv.className = 'result error';
            resultDiv.textContent = window.t ? window.t('voice.applyVoiceFailed', { error: errorMsg }) : `应用音色失败：${errorMsg}`;
        }
    } finally {
        isApplyingVoice = false;
        if (refreshBtn) refreshBtn.disabled = false;
    }
}

function parseVoiceRegisterError(errorObj) {
    const errorCode = errorObj?.code;
    const errorMsg = errorObj?.message || errorObj?.error || errorObj || '';
    let displayError = errorMsg;
    let shouldFlash = false;

    if (errorCode === 'PREFIX_INVALID') {
        displayError = window.t ? window.t('voice.prefixShouldBeEnglishLetterAndNumber') : '前缀应为英文字母和数字';
        shouldFlash = true;
    } else if (errorCode === 'VOICE_DESIGN_PREFIX_INVALID') {
        const prefixMax = Number(errorObj?.details?.max);
        if (prefixMax > 0) {
            displayError = window.t
                ? window.t('voice.designPrefixInvalid', { max: prefixMax })
                : `前缀必须是 1-${prefixMax} 个字符，只能包含英文字母和数字，不能包含下划线或空格`;
        } else {
            displayError = window.t
                ? window.t('voice.prefixShouldBeEnglishLetterAndNumber')
                : '前缀应为英文字母和数字';
        }
        shouldFlash = true;
    } else if (errorCode === 'INVALID_API_KEY') {
        displayError = window.t ? window.t('voice.invalidApiKeyProvided') : '提供的API密钥无效';
        shouldFlash = true;
    } else {
        const lowerMsg = errorMsg.toLowerCase();
        if (lowerMsg.includes('prefix should be') && lowerMsg.includes('english letter and number')) {
            displayError = window.t ? window.t('voice.prefixShouldBeEnglishLetterAndNumber') : '前缀应为英文字母和数字';
            shouldFlash = true;
        } else if (lowerMsg.includes('invalid api-key provided')) {
            displayError = window.t ? window.t('voice.invalidApiKeyProvided') : '提供的API密钥无效';
            shouldFlash = true;
        }
    }

    return { displayError, shouldFlash };
}

function isMiniMaxProvider(provider) {
    return provider === 'minimax' || provider === 'minimax_intl';
}

function isDoubaoTtsProvider(provider) {
    return provider === 'doubao_tts';
}

function isDoubaoSpeakerId(value) {
    return /^S_[A-Za-z0-9]+$/.test(String(value || '').trim());
}

function getVoiceCloneProviderKeyField(provider) {
    const entry = VOICE_CLONE_PROVIDER_KEY_FIELDS.find(([providerKey]) => providerKey === provider);
    return entry ? entry[1] : '';
}

// MiMo 的可用凭据在普通 key 或 Token Plan key 两个字段之一——但**不是 OR**：后端
// get_tts_api_key('mimo') 严格按「assistApi=='mimo' 且 useMimoTokenPlan」二选一取其中一个
// （token plan 激活取 assistApiKeyMimoTokenPlan，否则取 assistApiKeyMimo）。前端可用性判定必须
// 镜像同一条规则，否则会出现「OR 判定有 key 但后端取的是另一个空字段 → 上传后 400」的假阳性
// （Codex review #1851）。
function getActiveMimoKeyField(cfg) {
    const tokenPlanActive = String((cfg && cfg.assistApi) || '').trim().toLowerCase() === 'mimo'
        && !!(cfg && cfg.useMimoTokenPlan);
    return tokenPlanActive ? VOICE_CLONE_MIMO_TOKEN_PLAN_KEY_FIELD : 'assistApiKeyMimo';
}

function cfgHasDoubaoTtsKey(cfg) {
    return !!(cfg && cfg.assistApiKeyDoubaoTts);
}

function cfgHasCloneProviderKey(cfg, provider) {
    if (!cfg || typeof cfg !== 'object') return false;
    if (provider === 'mimo') {
        return !!cfg[getActiveMimoKeyField(cfg)];
    }
    if (provider === 'doubao_tts') {
        return cfgHasDoubaoTtsKey(cfg);
    }
    const fieldName = getVoiceCloneProviderKeyField(provider);
    return !!(fieldName && cfg[fieldName]);
}

function getVoiceCloneProviderRegistryKey(provider) {
    return VOICE_CLONE_PROVIDER_REGISTRY_KEYS[provider] || provider;
}

function isLocalVoiceCloneServerConfigured(cfg) {
    if (!cfg || typeof cfg !== 'object') return false;
    if (String(cfg.ttsModelProvider || '').trim().toLowerCase() === 'vllm_omni') return false;
    const ttsUrl = String(cfg.ttsModelUrl || '').trim();
    return !!(cfg.enableCustomApi && (ttsUrl.startsWith('ws://') || ttsUrl.startsWith('wss://')));
}

async function loadVoiceCloneApiConfigState(options = {}) {
    const force = !!(options && options.force);
    if (voiceCloneApiConfigState.loaded && !force) {
        return voiceCloneApiConfigState;
    }
    if (voiceCloneApiConfigState.loadingPromise && !force) {
        return voiceCloneApiConfigState.loadingPromise;
    }

    voiceCloneApiConfigState.loadingPromise = (async () => {
        const cfg = await fetchVoiceCloneLoaderJson('/api/config/core_api');
        if (!cfg || cfg.success === false) {
            throw new Error((cfg && cfg.error) || 'core_api config unavailable');
        }
        voiceCloneApiConfigState.cfg = cfg;
        voiceCloneApiConfigState.isLocalTts = isLocalVoiceCloneServerConfigured(cfg);
        voiceCloneApiConfigState.loaded = true;
        return voiceCloneApiConfigState;
    })().finally(() => {
        voiceCloneApiConfigState.loadingPromise = null;
    });

    return voiceCloneApiConfigState.loadingPromise;
}

async function ensureVoiceCloneApiConfigState(options = {}) {
    try {
        await loadVoiceCloneApiConfigState(options);
    } catch (error) {
        console.warn('检查克隆API Key失败:', error);
        voiceCloneApiConfigState.cfg = null;
        voiceCloneApiConfigState.isLocalTts = false;
        voiceCloneApiConfigState.loaded = false;
    }
    return voiceCloneApiConfigState;
}

function getConfiguredTtsProviderLabel(provider) {
    const normalizedProvider = String(provider || '').trim().toLowerCase();
    const translationKeyByProvider = {
        follow_core: 'api.customModelProviderFollowCore',
        follow_assist: 'api.customModelProviderFollowAssist',
        follow_conversation: 'api.customModelProviderFollowConversation',
        follow_memory: 'api.customModelProviderFollowSummary',
        custom: 'api.customModelProviderCustom',
        vllm_omni: 'api.providerNames.vllm_omni',
    };
    const translationKey = translationKeyByProvider[normalizedProvider]
        || `api.assistProviderNames.${normalizedProvider}`;
    if (window.t) {
        const translated = window.t(translationKey);
        if (translated && translated !== translationKey) return translated;
    }
    return normalizedProvider || voiceCloneI18n('voice.providerUnknown', 'Other');
}

function isVoiceCloneConfigFlagEnabled(value) {
    if (typeof value === 'string') {
        return ['true', '1', 'yes', 'on'].includes(value.trim().toLowerCase());
    }
    return typeof value === 'number' ? value !== 0 : value === true;
}

function getVllmOmniCloneConfigurationWarning(cfg) {
    if (!cfg || typeof cfg !== 'object') {
        return window.t
            ? window.t('voice.vllmCloneConfigurationUnavailableWarning')
            : 'The active TTS setting could not be read. The sample will still be saved locally, but configure vLLM-Omni in API Settings before previewing or using this voice.';
    }
    const configuredProvider = String((cfg && cfg.ttsModelProvider) || '').trim().toLowerCase();
    const providerLabel = getConfiguredTtsProviderLabel(configuredProvider);
    const customApiEnabled = isVoiceCloneConfigFlagEnabled(cfg.enableCustomApi);

    if (isVoiceCloneConfigFlagEnabled(cfg.disableTts)) {
        return window.t
            ? window.t('voice.vllmCloneTtsDisabledWarning', { provider: providerLabel })
            : `The current TTS setting is "${providerLabel}", but TTS is globally disabled. The sample will still be saved locally; enable TTS and configure vLLM-Omni before previewing or using this voice.`;
    }
    if (!customApiEnabled) {
        return window.t
            ? window.t('voice.vllmCloneCustomApiDisabledWarning', { provider: providerLabel })
            : `The current TTS setting is "${providerLabel}" and Per-Feature Models is off. The sample will still be saved locally, but turn on Per-Feature Models and switch Text-to-Speech to vLLM-Omni before previewing or using this voice.`;
    }
    if (configuredProvider !== 'vllm_omni') {
        return window.t
            ? window.t('voice.vllmCloneInactiveProviderWarning', { provider: providerLabel })
            : `The current TTS setting is "${providerLabel}", not vLLM-Omni. The sample will still be saved locally, but switch TTS to vLLM-Omni before previewing or using this voice.`;
    }
    return '';
}

function appendVllmOmniCloneConfigurationWarning(resultDiv, warning) {
    if (!resultDiv || !warning) return;
    const warningEl = document.createElement('span');
    warningEl.className = 'vllm-omni-clone-configuration-warning';
    warningEl.style.color = 'var(--warning-color, #a66d00)';
    warningEl.style.fontSize = '0.9em';
    warningEl.textContent = warning;
    resultDiv.appendChild(document.createElement('br'));
    resultDiv.appendChild(warningEl);
}

function hasVoiceCloneProviderApi(provider) {
    if (provider === 'vllm_omni') return true;
    if (voiceCloneApiConfigState.isLocalTts) return true;
    return cfgHasCloneProviderKey(voiceCloneApiConfigState.cfg, provider);
}

async function checkVoiceCloneMainlandChinaUser() {
    let data = null;
    try {
        data = await fetchVoiceCloneLoaderJson('/api/config/steam_language', {
            method: 'GET',
            headers: { 'Content-Type': 'application/json' }
        });
    } catch (error) {
        console.warn('声音克隆地区检测失败，使用受限服务商策略:', error);
        return true;
    }

    if (data && data.is_mainland_china === true) {
        return true;
    }

    const ipCountry = String((data && data.ip_country) || '').trim().toUpperCase();
    if (data && data.success === true && ipCountry && ipCountry !== 'CN') {
        return false;
    }

    return true;
}

async function loadVoiceCloneProviderRestrictionState() {
    if (voiceCloneProviderRestrictionState.loaded) {
        return voiceCloneProviderRestrictionState;
    }
    if (voiceCloneProviderRestrictionState.loadingPromise) {
        return voiceCloneProviderRestrictionState.loadingPromise;
    }

    voiceCloneProviderRestrictionState.loadingPromise = (async () => {
        const [isMainlandChinaUser, providersData] = await Promise.all([
            checkVoiceCloneMainlandChinaUser(),
            fetchVoiceCloneLoaderJson('/api/config/api_providers').catch(() => null)
        ]);
        let apiKeyRegistry = {};
        const ttsProviders = {};
        if (providersData && providersData.success) {
            apiKeyRegistry = providersData.api_key_registry || {};
            if (Array.isArray(providersData.tts_providers)) {
                providersData.tts_providers.forEach(meta => {
                    if (!meta || !meta.key) return;
                    ttsProviders[meta.key] = meta;
                    (meta.aliases || []).forEach(alias => {
                        ttsProviders[alias] = meta;
                    });
                });
            }
        }
        voiceCloneProviderRestrictionState.isMainlandChinaUser = !!isMainlandChinaUser;
        voiceCloneProviderRestrictionState.apiKeyRegistry = apiKeyRegistry;
        voiceCloneProviderRestrictionState.ttsProviders = ttsProviders;
        voiceCloneProviderRestrictionState.loaded = true;
        return voiceCloneProviderRestrictionState;
    })().finally(() => {
        voiceCloneProviderRestrictionState.loadingPromise = null;
    });

    return voiceCloneProviderRestrictionState.loadingPromise;
}

async function ensureVoiceCloneProviderRestrictionsLoaded() {
    try {
        await loadVoiceCloneProviderRestrictionState();
    } catch (error) {
        console.warn('声音克隆服务商地区配置加载失败，使用默认显示策略:', error);
    }
    return voiceCloneProviderRestrictionState;
}

function isVoiceCloneProviderRestricted(provider) {
    if (!voiceCloneProviderRestrictionState.isMainlandChinaUser) return false;
    const registryKey = getVoiceCloneProviderRegistryKey(provider);
    const entry = voiceCloneProviderRestrictionState.apiKeyRegistry[registryKey];
    if (entry && Object.prototype.hasOwnProperty.call(entry, 'restricted')) {
        return entry.restricted === true;
    }
    return VOICE_CLONE_RESTRICTED_REGISTRY_KEYS.has(registryKey);
}

function getFirstAvailableVoiceCloneProviderValue(providerSelect) {
    if (!providerSelect) return '';
    const options = Array.from(providerSelect.options || []);
    const availableOption = options.find(option => !option.disabled && !option.hidden && option.style.display !== 'none');
    return availableOption ? availableOption.value : '';
}

function applyVoiceCloneProviderRestrictions(providerSelect) {
    if (!providerSelect) return false;
    const previousValue = providerSelect.value;
    Array.from(providerSelect.options || []).forEach(option => {
        const restricted = isVoiceCloneProviderRestricted(option.value);
        option.disabled = restricted;
        option.hidden = restricted;
        option.style.display = restricted ? 'none' : '';
    });

    const selectedOption = providerSelect.options[providerSelect.selectedIndex];
    if (selectedOption && !selectedOption.disabled && !selectedOption.hidden && selectedOption.style.display !== 'none') {
        syncVoiceCloneSelectDropdowns(providerSelect, { rebuild: true });
        return false;
    }

    const fallbackValue = getFirstAvailableVoiceCloneProviderValue(providerSelect);
    if (fallbackValue) {
        providerSelect.value = fallbackValue;
    }
    syncVoiceCloneSelectDropdowns(providerSelect, { rebuild: true });
    return providerSelect.value !== previousValue;
}

const voiceCloneSelectControls = new WeakMap();

function getVoiceCloneDropdownPlaceholder(select) {
    const defaultText = '请选择服务商';
    const fallbackText = window.t ? window.t('api.providerSelectPlaceholder', defaultText) : defaultText;
    if (!select) return fallbackText;

    const field = voiceCloneSelectControls.get(select)?.trigger ?? select;
    const label = field.labels?.[0];
    const labelText = label ? label.textContent?.trim() : '';
    return labelText || fallbackText;
}

function isVoiceCloneDropdownOptionVisible(option) {
    return !!option && !option.hidden && option.style.display !== 'none';
}

function getVoiceCloneDropdownOptions(select) {
    if (!select) return [];
    return Array.from(select.options)
        .filter(isVoiceCloneDropdownOptionVisible)
        .map(option => ({
            value: option.value,
            label: option.textContent,
            disabled: !!option.disabled,
        }));
}

function decorateVoiceCloneSelectMenu(entry) {
    if (!entry) return;
    const { select, wrapper, trigger } = entry;
    const menus = Array.from(wrapper.querySelectorAll('.nk-select__menu'));
    let openMenu = null;
    const visibleOptions = getVoiceCloneDropdownOptions(select);

    menus.forEach(menuEl => {
        const isLeaving = !!menuEl.inert || menuEl.classList.contains('nk-surface-leave');
        if (isLeaving) {
            if (select.id && menuEl.id === `${select.id}-menu`) {
                menuEl.removeAttribute('id');
            }
            menuEl.classList.remove('api-provider-dropdown-menu');
            return;
        }
        openMenu = menuEl;
        menuEl.classList.add('api-provider-dropdown-menu');
        if (select.id) {
            menuEl.id = `${select.id}-menu`;
        }
        const optionButtons = Array.from(menuEl.querySelectorAll('.nk-select__option'));
        optionButtons.forEach((btn, index) => {
            const item = visibleOptions[index];
            btn.classList.add('api-provider-dropdown-option');
            if (item) {
                btn.dataset.value = item.value;
                const isSelected = item.value === select.value;
                btn.classList.toggle('selected', isSelected);
                btn.setAttribute('aria-selected', isSelected ? 'true' : 'false');
                if (item.disabled) {
                    btn.disabled = true;
                    btn.setAttribute('aria-disabled', 'true');
                }
            }
        });
    });

    const isOpen = !!openMenu && trigger.getAttribute('aria-expanded') === 'true';
    wrapper.classList.toggle('open', isOpen);
}

function closeVoiceCloneSelectDropdown(wrapper) {
    if (!wrapper) return;
    const trigger = wrapper.querySelector('.api-provider-dropdown-trigger');
    if (trigger && trigger.getAttribute('aria-expanded') === 'true') {
        trigger.click();
    } else {
        wrapper.classList.remove('open');
    }
}

function closeAllVoiceCloneSelectDropdowns(exceptWrapper = null) {
    document.querySelectorAll('.api-provider-dropdown.open').forEach(wrapper => {
        if (wrapper !== exceptWrapper) {
            closeVoiceCloneSelectDropdown(wrapper);
        }
    });
}

function syncVoiceCloneSelectDropdowns(targetSelect = null, { rebuild = false } = {}) {
    const selects = targetSelect
        ? [targetSelect]
        : Array.from(document.querySelectorAll('.api-provider-select[data-dropdown-enhanced="true"]'));

    selects.forEach(select => {
        if (!select) return;
        const entry = voiceCloneSelectControls.get(select);
        if (!entry) return;

        const { wrapper, trigger, valueEl, control } = entry;
        const placeholder = getVoiceCloneDropdownPlaceholder(select);
        trigger.setAttribute('aria-label', placeholder);

        const nextOptions = getVoiceCloneDropdownOptions(select);
        const nextOptionsKey = JSON.stringify(nextOptions);
        if (rebuild && nextOptionsKey !== entry.optionsKey) {
            entry.optionsKey = nextOptionsKey;
            control.setOptions(nextOptions);
        }

        const selectedOption = select.options[select.selectedIndex] || null;
        const hasVisibleSelected = Boolean(selectedOption && isVoiceCloneDropdownOptionVisible(selectedOption));
        control.setValue(hasVisibleSelected ? select.value : '');
        if (!hasVisibleSelected && valueEl) {
            valueEl.textContent = placeholder;
        }
        if (valueEl) {
            valueEl.classList.toggle('placeholder', !hasVisibleSelected);
        }

        control.setDisabled(!!select.disabled);
        wrapper.classList.toggle('disabled', !!select.disabled);
        decorateVoiceCloneSelectMenu(entry);
    });
}

function initVoiceCloneSelectDropdown(select) {
    if (!select || select.dataset.dropdownEnhanced === 'true' || !select.parentNode) return;
    if (!window.NekoUI || typeof window.NekoUI.createSelect !== 'function') return;

    const wrapper = document.createElement('div');
    wrapper.className = 'api-provider-dropdown';
    wrapper.setAttribute('data-nk-menu-host', '');

    select.parentNode.insertBefore(wrapper, select);
    wrapper.appendChild(select);

    const initialOptions = getVoiceCloneDropdownOptions(select);
    const placeholder = getVoiceCloneDropdownPlaceholder(select);
    const control = window.NekoUI.createSelect({
        options: initialOptions,
        value: select.value,
        placeholder,
        ariaLabel: placeholder,
        disabled: !!select.disabled,
        className: 'api-provider-dropdown-trigger',
        onChange(nextValue) {
            if (select.disabled) return;
            const matched = Array.from(select.options).find(option => option.value === nextValue);
            if (!matched || matched.disabled || !isVoiceCloneDropdownOptionVisible(matched)) return;
            if (select.value !== nextValue) {
                select.value = nextValue;
                select.dispatchEvent(new Event('change', { bubbles: true }));
            }
            syncVoiceCloneSelectDropdowns(select);
        }
    });

    const trigger = control.element;
    const valueEl = trigger.querySelector('.nk-select__value');
    const arrowEl = trigger.querySelector('.nk-select__arrow');
    if (valueEl) valueEl.classList.add('api-provider-dropdown-current');
    if (arrowEl) arrowEl.classList.add('api-provider-dropdown-arrow');
    if (select.id) {
        trigger.id = `${select.id}-dropdown-trigger`;
        trigger.setAttribute('aria-controls', `${select.id}-menu`);
    }

    wrapper.appendChild(trigger);
    // Route label activation to the visible button, never the 1px native select.
    if (trigger.id) {
        for (const label of Array.from(select.labels)) {
            label.htmlFor = trigger.id;
        }
    }
    const description = select.getAttribute('aria-describedby');
    if (description) trigger.setAttribute('aria-describedby', description);
    select.tabIndex = -1;
    select.setAttribute('aria-hidden', 'true');
    select.classList.add('is-enhanced');
    select.dataset.dropdownEnhanced = 'true';

    const entry = {
        select,
        wrapper,
        trigger,
        valueEl,
        control,
        optionsKey: JSON.stringify(initialOptions),
    };
    voiceCloneSelectControls.set(select, entry);

    wrapper.addEventListener('click', () => {
        closeAllVoiceCloneSelectDropdowns(wrapper);
    }, true);

    trigger.addEventListener('click', () => decorateVoiceCloneSelectMenu(entry));
    trigger.addEventListener('keydown', event => {
        if (event.key === 'ArrowDown') {
            decorateVoiceCloneSelectMenu(entry);
        }
    });

    const wrapperObserver = new MutationObserver(() => decorateVoiceCloneSelectMenu(entry));
    wrapperObserver.observe(wrapper, { childList: true });
    wrapperObserver.observe(trigger, { attributes: true, attributeFilter: ['aria-expanded'] });

    select.addEventListener('change', () => syncVoiceCloneSelectDropdowns(select));

    const selectObserver = new MutationObserver(() => {
        syncVoiceCloneSelectDropdowns(select, { rebuild: true });
    });
    selectObserver.observe(select, {
        childList: true,
        subtree: true,
        characterData: true,
        attributes: true,
        attributeFilter: ['disabled', 'hidden', 'style', 'label', 'value', 'selected']
    });

    syncVoiceCloneSelectDropdowns(select, { rebuild: true });
}

function initVoiceCloneSelectDropdowns() {
    document.querySelectorAll('.api-provider-select').forEach(initVoiceCloneSelectDropdown);
    syncVoiceCloneSelectDropdowns(null, { rebuild: true });
}

async function initVoiceCloneProviderRestrictions() {
    await ensureVoiceCloneProviderRestrictionsLoaded();
    const providerSelect = document.getElementById('voiceProvider');
    const changed = applyVoiceCloneProviderRestrictions(providerSelect);
    if (changed && providerSelect) {
        suppressProviderTouchedTracking = true;
        providerSelect.dispatchEvent(new Event('change'));
        suppressProviderTouchedTracking = false;
    }
    if (providerSelect && typeof updateVoiceSourceForProvider === 'function') {
        updateVoiceSourceForProvider(providerSelect.value);
    }
    return voiceCloneProviderRestrictionState;
}

function getPreferredCloneProviderFromConfig(cfg) {
    if (!cfg || typeof cfg !== 'object') return '';
    for (const [provider] of VOICE_CLONE_PROVIDER_KEY_FIELDS) {
        if (cfgHasCloneProviderKey(cfg, provider) && !isVoiceCloneProviderRestricted(provider)) {
            return provider;
        }
    }
    return '';
}

function hasUsableCloneApiFromConfig(cfg, isLocalTts) {
    if (isLocalTts) return true;
    if (!cfg || typeof cfg !== 'object') return false;
    // vLLM-Omni 是本地服务，无需 API key；只要配置了 ttsModelUrl 即可克隆。
    const vllmUrl = (cfg.ttsModelUrl || cfg.TTS_MODEL_URL || '').trim();
    if (vllmUrl) return true;
    return VOICE_CLONE_PROVIDER_KEY_FIELDS.some(([provider]) => (
        cfgHasCloneProviderKey(cfg, provider) && !isVoiceCloneProviderRestricted(provider)
    ));
}

function updateVoiceCloneProviderNoticeText(noticeDiv, provider) {
    const span = noticeDiv ? noticeDiv.querySelector('span') : null;
    if (!span) return;

    const keyMap = {
        'cosyvoice_intl': 'voice.alibabaIntlApiRequired',
        'minimax': 'voice.minimaxApiRequired',
        'minimax_intl': 'voice.minimaxIntlApiRequired',
        'elevenlabs': 'voice.elevenlabsApiRequired',
        'mimo': 'voice.mimoApiRequired',
        'vllm_omni': 'voice.vllmOmniNotice',
        'doubao_tts': 'voice.doubaoTtsApiRequired',
        'glm_tts': 'voice.glmTtsApiRequired',
    };
    const fallbackMap = {
        'cosyvoice_intl': '请先在 API 管理簿中填写阿里国际版 API Key',
        'elevenlabs': '请先在 API 管理簿中填写 ElevenLabs API Key',
        'mimo': '请先在 API 管理簿中填写 MiMo API Key',
        'vllm_omni': '本地 vLLM-Omni 服务，无需 API Key',
        'doubao_tts': 'Please save a Doubao Speech (Volcengine) API Key in the API Key Book.',
        'glm_tts': '请先在 API 管理簿中填写智谱 GLM API Key',
    };
    const i18nKey = keyMap[provider] || 'voice.alibabaApiRequired';
    span.setAttribute('data-i18n', i18nKey);
    if (window.t) {
        const translated = window.t(i18nKey);
        span.textContent = (translated && translated !== i18nKey) ? translated : (fallbackMap[provider] || translated);
    } else if (fallbackMap[provider]) {
        span.textContent = fallbackMap[provider];
    }
    // 若 window.t 不可用，保留 HTML 中的原始文本，不覆盖
}

async function refreshVoiceCloneProviderNotice(providerSelect, noticeDiv) {
    if (!providerSelect || !noticeDiv) return;
    updateVoiceCloneProviderNoticeText(noticeDiv, providerSelect.value);
    noticeDiv.style.display = 'none';
    await ensureVoiceCloneApiConfigState();
    const provider = providerSelect.value || 'cosyvoice';
    updateVoiceCloneProviderNoticeText(noticeDiv, provider);
    noticeDiv.style.display = hasVoiceCloneProviderApi(provider) ? 'none' : '';
}

let prefixErrorTimer = null;

function setPrefixFieldErrorState(prefixInput, invalid, options = {}) {
    if (!prefixInput) return;
    const prefixHint = document.getElementById('prefixHint');
    if (prefixErrorTimer) {
        clearTimeout(prefixErrorTimer);
        prefixErrorTimer = null;
    }
    const wasInvalid = prefixInput.classList.contains('is-error');
    prefixInput.classList.toggle('is-error', Boolean(invalid));
    prefixInput.setAttribute('aria-invalid', invalid ? 'true' : 'false');
    if (prefixHint) {
        prefixHint.classList.toggle('is-error', Boolean(invalid));
    }
    if (invalid && (options.flash || !wasInvalid)) {
        prefixInput.classList.remove('input-error-flash');
        void prefixInput.offsetWidth;
        prefixInput.classList.add('input-error-flash');
    } else if (!invalid) {
        prefixInput.classList.remove('input-error-flash');
    }
    if (invalid && options.temporaryMs > 0) {
        prefixErrorTimer = setTimeout(() => {
            prefixInput.classList.remove('is-error', 'input-error-flash');
            prefixInput.setAttribute('aria-invalid', 'false');
            if (prefixHint) prefixHint.classList.remove('is-error');
            prefixErrorTimer = null;
        }, options.temporaryMs);
    }
}

function sanitizeMiniMaxPrefix(prefix) {
    return String(prefix || '')
        .replace(/[^0-9a-z]/gi, '')
        .slice(0, MINIMAX_PREFIX_MAX_LENGTH);
}

function isCosyVoiceProvider(provider) {
    return provider === 'cosyvoice' || provider === 'cosyvoice_intl';
}

function isCosyVoicePrefixInvalid(provider, trimmedValue) {
    if (!trimmedValue || !isCosyVoiceProvider(provider)) return false;
    return !/^[0-9a-zA-Z]{1,10}$/.test(trimmedValue);
}

function isVoiceDesignPrefixInvalid(provider, trimmedValue) {
    if (!trimmedValue) return false;
    const designConstraints = getVoiceDesignMetadata(provider);
    const prefixMax = Number(designConstraints.prefix_max);
    const prefixPattern = String(designConstraints.prefix_pattern || '');
    if (prefixMax > 0 && trimmedValue.length > prefixMax) {
        return true;
    }
    if (prefixPattern) {
        try {
            if (!new RegExp(prefixPattern).test(trimmedValue)) {
                return true;
            }
        } catch (error) {
            console.warn('Invalid Voice Design prefix pattern in provider metadata:', error);
        }
    }
    return false;
}

function normalizePrefixInputForProvider(options = {}) {
    const prefixInput = document.getElementById('prefix');
    const provider = (document.getElementById('voiceProvider') || {}).value || 'cosyvoice';
    if (!prefixInput) {
        return '';
    }

    updatePrefixFieldForProvider(provider);
    const rawValue = prefixInput.value;
    const trimmedValue = rawValue.trim();

    if (isMiniMaxProvider(provider)) {
        prefixInput.maxLength = MINIMAX_PREFIX_MAX_LENGTH;
        const sanitized = sanitizeMiniMaxPrefix(trimmedValue);
        const hadInvalidChars = rawValue.length > 0 && rawValue !== sanitized;
        if (trimmedValue !== sanitized || prefixInput.value !== sanitized) {
            prefixInput.value = sanitized;
        }
        if (hadInvalidChars && options.fromInput) {
            setPrefixFieldErrorState(prefixInput, true, { flash: true, temporaryMs: 1800 });
        } else {
            setPrefixFieldErrorState(prefixInput, false);
        }
        return sanitized;
    }

    prefixInput.removeAttribute('maxlength');

    if (currentVoiceSource === 'design') {
        const invalid = isVoiceDesignPrefixInvalid(provider, trimmedValue);
        if (options.fromInput) {
            if (!invalid) setPrefixFieldErrorState(prefixInput, false);
        } else {
            setPrefixFieldErrorState(prefixInput, invalid, { flash: Boolean(options.fromBlur && invalid) });
        }
        return trimmedValue;
    }

    if (isDoubaoTtsProvider(provider)) {
        const invalid = trimmedValue.length > 0 && !isDoubaoSpeakerId(trimmedValue);
        if (options.fromInput) {
            if (!invalid) setPrefixFieldErrorState(prefixInput, false);
        } else {
            setPrefixFieldErrorState(prefixInput, invalid, { flash: Boolean(options.fromBlur && invalid) });
        }
        return trimmedValue;
    }

    if (isCosyVoiceProvider(provider)) {
        const invalid = isCosyVoicePrefixInvalid(provider, trimmedValue);
        setPrefixFieldErrorState(prefixInput, invalid, { flash: Boolean((options.fromInput || options.fromBlur) && invalid) });
        return trimmedValue;
    }

    setPrefixFieldErrorState(prefixInput, false);
    return trimmedValue;
}

function setI18nText(element, key, fallback) {
    if (!element) return;
    element.setAttribute('data-i18n', key);
    element.textContent = voiceCloneI18n(key, fallback);
}

function setI18nPlaceholder(element, key, fallback) {
    if (!element) return;
    element.setAttribute('data-i18n-placeholder', key);
    element.placeholder = voiceCloneI18n(key, fallback);
}

function updatePrefixFieldForProvider(provider) {
    const prefixInput = document.getElementById('prefix');
    if (!prefixInput) return;
    const row = prefixInput.closest('.field-row');
    const registerText = document.querySelector('.register-voice-btn .register-text');
    const prefixLabel = document.getElementById('prefixLabel')
        || (row ? row.querySelector('label[data-i18n="voice.stagePrefix"], label[data-i18n="voice.doubaoSpeakerIdLabel"]') : null);
    let prefixHint = document.getElementById('prefixHint');
    if (!prefixHint && row) {
        prefixHint = document.createElement('label');
        prefixHint.id = 'prefixHint';
        prefixHint.className = 'hint';
        row.insertBefore(prefixHint, prefixInput);
    }
    if (prefixHint) {
        prefixInput.setAttribute('aria-describedby', 'prefixHint');
    }

    const doubaoGuideBtn = document.getElementById('doubaoGuideTrigger');
    if (isDoubaoTtsProvider(provider)) {
        prefixInput.removeAttribute('maxlength');
        setI18nText(prefixLabel, 'voice.doubaoSpeakerIdLabel', '豆包 Speaker ID（必填）');
        setI18nText(prefixHint, 'voice.doubaoSpeakerIdNote', '覆盖已有 S_ 音色');
        setI18nPlaceholder(prefixInput, 'voice.doubaoSpeakerIdPlaceholder', '例如：S_xeC2CDp72');
        if (doubaoGuideBtn) doubaoGuideBtn.hidden = false;
        return;
    }

    if (doubaoGuideBtn) doubaoGuideBtn.hidden = true;
    setI18nText(prefixLabel, 'voice.stagePrefix', '音色前缀');
    setI18nText(prefixHint, 'voice.customPrefixNote', '只能包含英文字母和数字，不能包含空格等符号');
    setI18nPlaceholder(prefixInput, 'voice.voiceIdPlaceholder', '1-10 个字符，仅限英文字母和数字');
    setI18nText(registerText, 'voice.register', 'Register Voice');
}

function guessAudioMimeType(filename) {
    return /\.mp3$/i.test(filename || '') ? 'audio/mpeg' : 'audio/wav';
}

function getEffectiveAudioFile() {
    const fileInput = document.getElementById('audioFile');
    if (fileInput && fileInput.files && fileInput.files.length) {
        return fileInput.files[0];
    }
    return workshopReferenceFile;
}

function setWorkshopVoiceSourceStatus(message, isError = false) {
    const statusEl = document.getElementById('workshopVoiceSourceStatus');
    if (!statusEl) return;
    statusEl.textContent = message || '';
    statusEl.style.display = message ? 'block' : 'none';
    statusEl.classList.toggle('error', !!message && isError);
}

function revokeWorkshopReferenceAudioUrl() {
    if (workshopReferenceAudioUrl) {
        URL.revokeObjectURL(workshopReferenceAudioUrl);
        workshopReferenceAudioUrl = '';
    }
}

function applyWorkshopProviderHint(providerHint) {
    const providerSelect = document.getElementById('voiceProvider');
    if (!providerSelect || !providerHint) return;
    if (providerTouchedByUser) return;
    if (isVoiceCloneProviderRestricted(providerHint)) return;
    if (providerSelect.value !== 'cosyvoice') return;

    suppressProviderTouchedTracking = true;
    providerSelect.value = providerHint;
    providerSelect.dispatchEvent(new Event('change'));
    suppressProviderTouchedTracking = false;
}

window.addEventListener('beforeunload', revokeWorkshopReferenceAudioUrl);

// 关闭页面函数
function closeVoiceClonePage() {
    if (window.opener) {
        // 如果是通过 window.open() 打开的，直接关闭
        window.close();
    } else if (window.parent && window.parent !== window) {
        // 如果在 iframe 中，通知父窗口关闭
        window.parent.postMessage({ type: 'close_voice_clone' }, window.location.origin);
    } else {
        // 否则尝试关闭窗口
        // 注意：如果是用户直接访问的页面，浏览器可能不允许关闭
        // 在这种情况下，可以尝试返回上一页或显示提示
        if (window.history.length > 1) {
            window.history.back();
        } else {
            window.close();
            // 如果 window.close() 失败（页面仍然存在），可以显示提示
            setTimeout(() => {
                if (!window.closed) {
                    // 窗口未能关闭，返回主页
                    window.location.href = '/';
                }
            }, 100);
        }
    }
}

// 更新文件选择显示。语言包加载失败时 localechange 也会来一次，
// 那时的 window.t 没有译文，要把默认文案一起传进去，否则显示的是键名
function updateFileDisplay() {
    const fileInput = document.getElementById('audioFile');
    const fileNameDisplay = document.getElementById('fileNameDisplay');
    if (!fileInput || !fileNameDisplay) {
        return; // 如果元素不存在，直接返回
    }
    if (fileInput.files.length > 0) {
        fileNameDisplay.textContent = fileInput.files[0].name;
    } else if (workshopReferenceFile) {
        const fallbackSuffix = '（创意工坊预载入）';
        const workshopPreloadedSuffix = window.t ? window.t('voice.workshopPreloaded', fallbackSuffix) : fallbackSuffix;
        fileNameDisplay.textContent = `${workshopReferenceFile.name}${workshopPreloadedSuffix}`;
    } else {
        const fallbackText = '未选择文件';
        fileNameDisplay.textContent = window.t ? window.t('voice.noFileSelected', fallbackText) : fallbackText;
    }
}

// 监听文件选择变化
document.addEventListener('DOMContentLoaded', () => {
    initVoiceCloneSelectDropdowns();
    initVoiceCloneProviderRestrictions().catch(error => {
        console.warn('初始化声音克隆服务商地区过滤失败:', error);
    });
    const audioFile = document.getElementById('audioFile');
    if (audioFile) {
        audioFile.addEventListener('change', updateFileDisplay);
    } else {
        console.error('未找到 audioFile 元素');
    }
});

// 更新文件选择按钮的 data-text 属性（用于文字描边效果）
function updateFileButtonText() {
    const fileText = document.querySelector('.file-text');
    if (fileText) {
        const text = fileText.textContent || fileText.innerText;
        fileText.setAttribute('data-text', text);
    }
}

// 更新注册音色按钮的 data-text 属性（用于文字描边效果）
function updateRegisterButtonText() {
    const registerText = document.querySelector('.register-text');
    if (registerText) {
        const text = registerText.textContent || registerText.innerText;
        registerText.setAttribute('data-text', text);
    }
}

// 语言包到位或切换语言后重画脚本写进去的文字。
// 本脚本执行时 window.i18n 还没有（i18n 要等语言包加载完才挂上去），所以只能听 localechange
window.addEventListener('localechange', () => {
    // 选了文件时显示的是文件名，不用译；重写会抹掉裁剪后加上的「[已裁剪]」标记
    if (!document.getElementById('audioFile')?.files?.length) updateFileDisplay();
    updateFileButtonText();
    updateRegisterButtonText();
    syncVoiceCloneSelectDropdowns(null, { rebuild: true });
});

// 使用 MutationObserver 监听文字内容变化
const fileTextObserver = new MutationObserver(function (mutations) {
    mutations.forEach(function (mutation) {
        if (mutation.type === 'childList' || mutation.type === 'characterData') {
            updateFileButtonText();
        }
    });
});

const registerTextObserver = new MutationObserver(function (mutations) {
    mutations.forEach(function (mutation) {
        if (mutation.type === 'childList' || mutation.type === 'characterData') {
            updateRegisterButtonText();
        }
    });
});

// 页面加载时更新文件选择显示
// 如果 i18next 已经初始化完成，立即更新
if (window.i18n && window.i18n.isInitialized) {
    updateFileDisplay();
    updateFileButtonText();
    updateRegisterButtonText();
    const fileText = document.querySelector('.file-text');
    if (fileText) {
        fileTextObserver.observe(fileText, {
            childList: true,
            characterData: true,
            subtree: true
        });
    }
    const registerText = document.querySelector('.register-text');
    if (registerText) {
        registerTextObserver.observe(registerText, {
            childList: true,
            characterData: true,
            subtree: true
        });
    }
} else {
    // 延迟更新，等待 i18next 初始化
    setTimeout(() => {
        updateFileDisplay();
        updateFileButtonText();
        updateRegisterButtonText();
        const fileText = document.querySelector('.file-text');
        if (fileText) {
            fileTextObserver.observe(fileText, {
                childList: true,
                characterData: true,
                subtree: true
            });
        }
        const registerText = document.querySelector('.register-text');
        if (registerText) {
            registerTextObserver.observe(registerText, {
                childList: true,
                characterData: true,
                subtree: true
            });
        }
    }, 500);
}

// 页面加载时获取 lanlan_name
(async function initCharacterName() {
    // Electron白屏修复
    if (document.body) {
        void document.body.offsetHeight;
        const currentOpacity = document.body.style.opacity || '1';
        document.body.style.opacity = '0.99';
        requestAnimationFrame(() => {
            document.body.style.opacity = currentOpacity;
        });
    }

    const characterNameInput = document.getElementById('lanlan_name');

    try {
        // 优先从 URL 获取 lanlan_name
        const urlParams = new URLSearchParams(window.location.search);
        let characterName = urlParams.get('lanlan_name') || "";

        // 如果 URL 中没有，从 API 获取
        if (!characterName) {
            const data = await fetchVoiceCloneLoaderJson('/api/config/page_config');
            if (data.success) {
                characterName = data.lanlan_name || "";
            }
        }

        // 设置到隐藏字段
        if (characterNameInput) {
            characterNameInput.value = characterName;
        }
        // lanlan_name 就绪后再刷新音色列表，确保当前音色选中态正确
        if (typeof loadVoices === 'function') {
            try { await loadVoices(); } catch (_) { /* 静默忽略二次加载错误 */ }
        }
    } catch (error) {
        console.error('获取 lanlan_name 失败:', error);
        if (characterNameInput) {
            characterNameInput.value = "";
        }
    }

    await initVoiceCloneProviderRestrictions();

    const apiConfigState = await ensureVoiceCloneApiConfigState({ force: true });
    const cfg = apiConfigState.cfg;
    if (cfg) {
        const hasCloneApi = hasUsableCloneApiFromConfig(cfg, apiConfigState.isLocalTts);
        const preferredProvider = getPreferredCloneProviderFromConfig(cfg);
        const providerSelect = document.getElementById('voiceProvider');
        if (!providerTouchedByUser && preferredProvider && providerSelect && providerSelect.value === 'cosyvoice') {
            suppressProviderTouchedTracking = true;
            providerSelect.value = preferredProvider;
            providerSelect.dispatchEvent(new Event('change'));
            suppressProviderTouchedTracking = false;
        }
        if (!hasCloneApi) {
            const modal = document.getElementById('noApiModal');
            if (modal) {
                noApiModalHideEpoch += 1;
                modal.style.display = 'flex';
            }
        }
        await refreshVoiceCloneProviderNotice(
            document.getElementById('voiceProvider'),
            document.getElementById('provider-notice')
        );
    }

    await initWorkshopVoiceReference();
})();

// 服务商切换时更新提示横幅
document.addEventListener('DOMContentLoaded', function initProviderSwitch() {
    const providerSelect = document.getElementById('voiceProvider');
    const noticeDiv = document.getElementById('provider-notice');
    const prefixInput = document.getElementById('prefix');
    if (!providerSelect || !noticeDiv) return;

    noticeDiv.setAttribute('role', 'button');
    noticeDiv.setAttribute('tabindex', '0');
    noticeDiv.style.cursor = 'pointer';
    noticeDiv.addEventListener('click', () => openApiSettingsKeyBook());
    noticeDiv.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            openApiSettingsKeyBook();
        }
    });

    providerSelect.addEventListener('change', () => {
        if (!suppressProviderTouchedTracking) {
            providerTouchedByUser = true;
        }
        refreshVoiceCloneProviderNotice(providerSelect, noticeDiv);
        normalizePrefixInputForProvider();
        updateCloneMethodForProvider(providerSelect.value);
        updateRefTextRowForProvider(providerSelect.value);
        updateVoiceSourceForProvider(providerSelect.value);
    });
    if (prefixInput) {
        prefixInput.addEventListener('input', () => {
            normalizePrefixInputForProvider({ fromInput: true });
        });
        prefixInput.addEventListener('blur', () => {
            normalizePrefixInputForProvider({ fromBlur: true });
        });
    }
    refreshVoiceCloneProviderNotice(providerSelect, noticeDiv);
    normalizePrefixInputForProvider();
    updateCloneMethodForProvider(providerSelect.value);
    updateRefTextRowForProvider(providerSelect.value);
    updateVoiceSourceForProvider(providerSelect.value);
});

// 当前克隆方式
let currentCloneMethod = 'file';
let currentVoiceSource = 'clone';

function isVoiceDesignSupportedProvider(provider) {
    const meta = voiceCloneProviderRestrictionState.ttsProviders[provider];
    return !!(meta && Array.isArray(meta.capabilities) && meta.capabilities.includes('design'));
}

function getVoiceDesignMetadata(provider) {
    const meta = voiceCloneProviderRestrictionState.ttsProviders[provider];
    return meta && meta.voice_design ? meta.voice_design : {};
}

function isVoiceDesignLanguageSupportedProvider(provider) {
    const languageHints = getVoiceDesignMetadata(provider).language_hints;
    return Array.isArray(languageHints) && languageHints.length > 0;
}

function isElevenLabsProvider(provider) {
    return provider === 'elevenlabs';
}

function setVoiceCloneI18nText(element, key, fallback, options = null) {
    if (!element) return;
    element.setAttribute('data-i18n', key);
    if (options) {
        element.setAttribute('data-i18n-options', JSON.stringify(options));
    } else {
        element.removeAttribute('data-i18n-options');
    }
    const text = window.t ? window.t(key, options || undefined) : fallback;
    element.textContent = text && text !== key ? text : fallback;
}

function updateRefLanguageForVoiceSource(provider) {
    const row = document.getElementById('refLanguageRow');
    const label = document.getElementById('refLanguageLabel');
    const hint = document.getElementById('refLanguageHint');
    const select = document.getElementById('refLanguage');
    if (!row || !select) return;

    const designLanguageMode = currentVoiceSource === 'design' && isVoiceDesignLanguageSupportedProvider(provider);
    if (currentVoiceSource === 'design' && !designLanguageMode) {
        row.style.display = 'none';
        row.inert = true;
        return;
    }

    const warnTip = document.getElementById('refLanguageWarnTip');
    row.style.display = '';
    row.inert = false;
    if (designLanguageMode) {
        const languageHints = getVoiceDesignMetadata(provider).language_hints;
        setVoiceCloneI18nText(label, 'voice.designLanguage', '音色语言倾向');
        setVoiceCloneI18nText(hint, 'voice.designLanguageNote', '目前支持中文和英文。');
        if (warnTip) warnTip.hidden = true;
        Array.from(select.options).forEach(option => {
            const allowed = languageHints.includes(option.value);
            option.hidden = !allowed;
            option.disabled = !allowed;
        });
        if (!languageHints.includes(select.value)) {
            select.value = languageHints[0];
            select.dispatchEvent(new Event('change', { bubbles: true }));
        }
        if (typeof syncVoiceCloneSelectDropdowns === 'function') {
            syncVoiceCloneSelectDropdowns(select, { rebuild: true });
        }
    } else {
        setVoiceCloneI18nText(label, 'voice.remote.ref_language', '参考语言');
        setVoiceCloneI18nText(hint, 'voice.refLanguageNote', '选择上传音频的语种');
        if (warnTip) warnTip.hidden = false;
        Array.from(select.options).forEach(option => {
            option.hidden = false;
            option.disabled = false;
        });
        if (typeof syncVoiceCloneSelectDropdowns === 'function') {
            syncVoiceCloneSelectDropdowns(select, { rebuild: true });
        }
    }
}

function updateVoiceDesignHint(provider) {
    const hint = document.getElementById('voiceDesignHint');
    if (!hint) return;

    if (isElevenLabsProvider(provider)) {
        const constraints = getVoiceDesignMetadata(provider);
        const promptMin = Number(constraints.prompt_min);
        const promptMax = Number(constraints.prompt_max);
        if (Number.isFinite(promptMin) && promptMin > 0 && Number.isFinite(promptMax) && promptMax >= promptMin) {
            setVoiceCloneI18nText(
                hint,
                'voice.designHintElevenlabs',
                `Describe only the voice, not the character personality. ElevenLabs requires ${promptMin}-${promptMax} characters.`,
                { min: promptMin, max: promptMax }
            );
            return;
        }
    }

    setVoiceCloneI18nText(
        hint,
        'voice.designHint',
        'Describe only the voice, not the character personality. Previews use the same template as Voice Cloning.'
    );
}

// MiMo 只支持本地文件克隆：它把参考样本存在本地、不走 /voice_clone_direct（后端
// valid_providers 不含 mimo，直链会直接 TTS_PROVIDER_INVALID）。选中 MiMo 时禁用直链方式。
function isDirectLinkUnsupportedProvider(provider) {
    // glm_tts 已支持直链（后端 /voice_clone_direct 下载音频后走两步注册），不再禁用。
    return provider === 'mimo' || provider === 'vllm_omni' || provider === 'doubao_tts';
}

function updateCloneMethodForProvider(provider) {
    const btnDirectLinkClone = document.getElementById('btnDirectLinkClone');
    const disabled = isDirectLinkUnsupportedProvider(provider);
    if (btnDirectLinkClone) {
        btnDirectLinkClone.disabled = disabled;
        btnDirectLinkClone.classList.toggle('disabled', disabled);
        btnDirectLinkClone.setAttribute('aria-disabled', disabled ? 'true' : 'false');
        btnDirectLinkClone.title = disabled
            ? (window.t ? window.t('voice.directLinkUnsupported') : '当前服务商暂不支持直链克隆，请上传本地文件')
            : '';
    }
    // 当前在直链方式但切到了不支持直链的 provider → 强制回退到本地文件
    if (disabled && currentCloneMethod === 'directlink') {
        switchCloneMethod('file');
    }
}

// vLLM-Omni 克隆需要参考音频原文（ref_text），其它 provider 不需要。
// 选中 vllm_omni 时显示 ref_text 输入区，其它 provider 时隐藏。
function updateRegisterButtonForVoiceSource() {
    const registerText = document.querySelector('.register-text');
    if (!registerText) return;
    const i18nKey = currentVoiceSource === 'design' ? 'voice.generateVoice' : 'voice.register';
    const fallback = currentVoiceSource === 'design' ? 'Generate Voice' : 'Register Voice';
    const text = window.t ? window.t(i18nKey) : fallback;
    registerText.setAttribute('data-i18n', i18nKey);
    registerText.textContent = text && text !== i18nKey ? text : fallback;
    registerText.setAttribute('data-text', registerText.textContent);
}

function switchVoiceSource(source) {
    const provider = (document.getElementById('voiceProvider') || {}).value || 'cosyvoice';
    if (source === 'design' && !isVoiceDesignSupportedProvider(provider)) {
        source = 'clone';
    }
    currentVoiceSource = source === 'design' ? 'design' : 'clone';

    const btnClone = document.getElementById('btnVoiceSourceClone');
    const btnDesign = document.getElementById('btnVoiceSourceDesign');
    const cloneMethodRow = document.getElementById('cloneMethodRow');
    const fileCloneSection = document.getElementById('fileCloneSection');
    const directLinkCloneSection = document.getElementById('directLinkCloneSection');
    const voiceDesignSection = document.getElementById('voiceDesignSection');

    if (btnClone) {
        btnClone.classList.toggle('active', currentVoiceSource === 'clone');
        btnClone.setAttribute('aria-selected', currentVoiceSource === 'clone' ? 'true' : 'false');
        btnClone.setAttribute('tabindex', currentVoiceSource === 'clone' ? '0' : '-1');
    }
    if (btnDesign) {
        btnDesign.classList.toggle('active', currentVoiceSource === 'design');
        btnDesign.setAttribute('aria-selected', currentVoiceSource === 'design' ? 'true' : 'false');
        btnDesign.setAttribute('tabindex', currentVoiceSource === 'design' ? '0' : '-1');
    }

    if (currentVoiceSource === 'design') {
        if (cloneMethodRow) { cloneMethodRow.style.display = 'none'; cloneMethodRow.inert = true; }
        if (fileCloneSection) { fileCloneSection.style.display = 'none'; fileCloneSection.inert = true; }
        if (directLinkCloneSection) { directLinkCloneSection.style.display = 'none'; directLinkCloneSection.inert = true; }
        if (voiceDesignSection) { voiceDesignSection.style.display = 'block'; voiceDesignSection.inert = false; }
    } else {
        if (cloneMethodRow) { cloneMethodRow.style.display = ''; cloneMethodRow.inert = false; }
        if (voiceDesignSection) { voiceDesignSection.style.display = 'none'; voiceDesignSection.inert = true; }
        switchCloneMethod(currentCloneMethod);
    }
    normalizePrefixInputForProvider();
    updateRegisterButtonForVoiceSource();
    updateRefLanguageForVoiceSource(provider);
    updateVoiceDesignHint(provider);
}

function updateVoiceSourceForProvider(provider) {
    const sourceRow = document.getElementById('voiceSourceRow');
    const btnDesign = document.getElementById('btnVoiceSourceDesign');
    const supported = isVoiceDesignSupportedProvider(provider);
    if (sourceRow) {
        sourceRow.style.display = supported ? '' : 'none';
        sourceRow.inert = !supported;
    }
    if (btnDesign) {
        btnDesign.disabled = !supported;
        btnDesign.hidden = !supported;
        btnDesign.style.display = supported ? '' : 'none';
        btnDesign.setAttribute('aria-disabled', supported ? 'false' : 'true');
    }
    if (!supported && currentVoiceSource === 'design') {
        switchVoiceSource('clone');
    } else {
        switchVoiceSource(currentVoiceSource);
    }
}

function updateRefTextRowForProvider(provider) {
    const refTextRow = document.getElementById('vllmRefTextRow');
    if (refTextRow) {
        const showRefText = provider === 'vllm_omni';
        refTextRow.style.display = showRefText ? '' : 'none';
        refTextRow.inert = !showRefText;
    }
}

// 切换克隆方式
function switchCloneMethod(method) {
    // 防御：不支持直链的 provider（MiMo）被选中时，无视直链切换请求
    if (method === 'directlink') {
        const providerSelect = document.getElementById('voiceProvider');
        if (providerSelect && isDirectLinkUnsupportedProvider(providerSelect.value)) {
            method = 'file';
        }
    }
    currentCloneMethod = method;
    const btnFileClone = document.getElementById('btnFileClone');
    const btnDirectLinkClone = document.getElementById('btnDirectLinkClone');
    const fileCloneSection = document.getElementById('fileCloneSection');
    const directLinkCloneSection = document.getElementById('directLinkCloneSection');

    if (!btnFileClone || !btnDirectLinkClone || !fileCloneSection || !directLinkCloneSection) {
        console.warn('克隆方式切换：部分DOM元素未找到');
        return;
    }

    if (currentVoiceSource === 'design') {
        fileCloneSection.style.display = 'none';
        fileCloneSection.inert = true;
        directLinkCloneSection.style.display = 'none';
        directLinkCloneSection.inert = true;
        return;
    }

    if (method === 'file') {
        btnFileClone.classList.add('active');
        btnFileClone.setAttribute('aria-selected', 'true');
        btnFileClone.setAttribute('tabindex', '0');
        btnDirectLinkClone.classList.remove('active');
        btnDirectLinkClone.setAttribute('aria-selected', 'false');
        btnDirectLinkClone.setAttribute('tabindex', '-1');
        fileCloneSection.style.display = '';
        fileCloneSection.inert = false;
        directLinkCloneSection.style.display = 'none';
        directLinkCloneSection.inert = true;
    } else {
        btnFileClone.classList.remove('active');
        btnFileClone.setAttribute('aria-selected', 'false');
        btnFileClone.setAttribute('tabindex', '-1');
        btnDirectLinkClone.classList.add('active');
        btnDirectLinkClone.setAttribute('aria-selected', 'true');
        btnDirectLinkClone.setAttribute('tabindex', '0');
        fileCloneSection.style.display = 'none';
        fileCloneSection.inert = true;
        directLinkCloneSection.style.display = 'block';
        directLinkCloneSection.inert = false;
    }
}

async function initWorkshopVoiceReference() {
    const urlParams = new URLSearchParams(window.location.search);
    const workshopItemId = urlParams.get('workshop_item_id');
    const source = urlParams.get('source');
    if (!workshopItemId || source !== 'workshop') {
        return;
    }

    const sourceCard = document.getElementById('workshopVoiceSource');
    const sourceTitle = document.getElementById('workshopVoiceSourceTitle');
    const sourceMeta = document.getElementById('workshopVoiceSourceMeta');
    const previewAudio = document.getElementById('workshopVoicePreview');
    const t = (key, fallback, options) => window.t ? window.t(key, options) : fallback;
    const workshopSourceTitleText = t('voice.workshopSourceTitle', 'Workshop Reference Voice');
    if (!sourceCard || !sourceTitle || !sourceMeta || !previewAudio) {
        return;
    }

    sourceCard.style.display = 'block';
    sourceTitle.textContent = workshopSourceTitleText;
    sourceMeta.textContent = '';
    setWorkshopVoiceSourceStatus(t('voice.workshopSourceLoading', 'Loading workshop reference voice...'));

    try {
        const manifestResponse = await fetchVoiceCloneLoaderResponse(`/api/steam/workshop/voice-reference/${encodeURIComponent(workshopItemId)}`);
        const manifestData = await manifestResponse.json();
        if (!manifestResponse.ok) {
            throw new Error(manifestData.error || `HTTP ${manifestResponse.status}`);
        }
        if (!manifestData.available || !manifestData.manifest) {
            throw new Error(t('voice.workshopSourceUnavailable', 'This workshop item has no available reference voice.'));
        }

        const audioResponse = await fetchVoiceCloneLoaderResponse(`/api/steam/workshop/voice-reference/${encodeURIComponent(workshopItemId)}/audio`);
        if (!audioResponse.ok) {
            const errorData = await audioResponse.json().catch(() => ({}));
            throw new Error(errorData.error || `HTTP ${audioResponse.status}`);
        }

        const manifest = manifestData.manifest;
        const audioBlob = await audioResponse.blob();
        workshopReferenceFile = new File(
            [audioBlob],
            manifest.reference_audio,
            { type: audioBlob.type || guessAudioMimeType(manifest.reference_audio) }
        );
        revokeWorkshopReferenceAudioUrl();
        workshopReferenceAudioUrl = URL.createObjectURL(audioBlob);

        sourceTitle.textContent = manifestData.title || manifest.display_name || workshopSourceTitleText;
        sourceMeta.textContent = t('voice.workshopSourceMeta', 'Sample: {{sample}} | Prefix: {{prefix}} | Language: {{language}}', {
            sample: manifest.display_name || manifest.reference_audio,
            prefix: manifest.prefix,
            language: manifest.ref_language
        });
        previewAudio.src = workshopReferenceAudioUrl;
        previewAudio.style.display = 'block';
        setWorkshopVoiceSourceStatus(t('voice.workshopSourceReady', 'Reference voice preloaded. Submission will use the file upload clone flow.'));

        switchCloneMethod('file');
        const prefixInput = document.getElementById('prefix');
        const refLanguageSelect = document.getElementById('refLanguage');
        if (prefixInput) prefixInput.value = manifest.prefix || '';
        if (refLanguageSelect) {
            refLanguageSelect.value = manifest.ref_language || 'ch';
            refLanguageSelect.dispatchEvent(new Event('change'));
        }
        applyWorkshopProviderHint(manifest.provider_hint);
        updateFileDisplay();
    } catch (error) {
        workshopReferenceFile = null;
        revokeWorkshopReferenceAudioUrl();
        sourceTitle.textContent = workshopSourceTitleText;
        sourceMeta.textContent = '';
        previewAudio.removeAttribute('src');
        previewAudio.style.display = 'none';
        setWorkshopVoiceSourceStatus(error?.message || t('voice.workshopSourceLoadFailed', 'Failed to load workshop reference voice'), true);
        updateFileDisplay();
    }
}

function setFormDisabled(disabled) {
    if (disabled) window.VoiceStage?.pauseLocal?.();
    const audioFile = document.getElementById('audioFile');
    const directLinkUrl = document.getElementById('directLinkUrl');
    const voiceDesignPrompt = document.getElementById('voiceDesignPrompt');
    const refLanguage = document.getElementById('refLanguage');
    const prefix = document.getElementById('prefix');
    const voiceProvider = document.getElementById('voiceProvider');
    const vllmRefText = document.getElementById('vllmRefText');
    if (audioFile) audioFile.disabled = disabled;
    if (directLinkUrl) directLinkUrl.disabled = disabled;
    if (voiceDesignPrompt) voiceDesignPrompt.disabled = disabled;
    if (refLanguage) refLanguage.disabled = disabled;
    if (prefix) prefix.disabled = disabled;
    if (voiceProvider) voiceProvider.disabled = disabled;
    if (vllmRefText) vllmRefText.disabled = disabled;
    // 禁用所有按钮
    const buttons = document.querySelectorAll('button');
    if (buttons && buttons.length > 0) {
        buttons.forEach(btn => {
            if (btn) btn.disabled = disabled;
        });
    }
    // 重新启用时恢复「按 provider 的方法可用性」策略：上面的全局启用会把 MiMo 的直链禁用
    // 状态冲掉，若不重新触发 provider change，MiMo 下直链按钮会变回可点（与策略不一致）。
    if (!disabled && typeof updateCloneMethodForProvider === 'function') {
        updateCloneMethodForProvider(voiceProvider ? voiceProvider.value : '');
    }
    if (!disabled && typeof updateVoiceSourceForProvider === 'function') {
        updateVoiceSourceForProvider(voiceProvider ? voiceProvider.value : '');
    }
}

async function registerVoice() {
    const fileInput = document.getElementById('audioFile');
    const directLinkUrl = document.getElementById('directLinkUrl');
    const refLanguage = document.getElementById('refLanguage').value;
    const resultDiv = document.getElementById('result');

    // 清空现有内容并重置类名
    resultDiv.textContent = '';
    resultDiv.className = 'result';

    const effectiveAudioFile = getEffectiveAudioFile();
    const providerSelect = document.getElementById('voiceProvider');
    await ensureVoiceCloneProviderRestrictionsLoaded();
    applyVoiceCloneProviderRestrictions(providerSelect);
    const provider = (providerSelect || {}).value || 'cosyvoice';
    const prefix = normalizePrefixInputForProvider();
    const designPromptEl = document.getElementById('voiceDesignPrompt');
    const designPrompt = designPromptEl ? designPromptEl.value.trim() : '';
    const validateDoubaoSpeakerId = () => {
        if (provider !== 'doubao_tts') {
            return false;
        }
        if (isDoubaoSpeakerId(prefix)) return false;
        resultDiv.textContent = window.t
            ? window.t('voice.doubaoSpeakerIdRequired')
            : '豆包声音复刻需要填写 S_ 开头的 Speaker ID';
        resultDiv.className = 'result error';
        return true;
    };
    const validateCosyVoicePrefix = () => {
        if (!isCosyVoicePrefixInvalid(provider, prefix)) return false;
        const prefixInput = document.getElementById('prefix');
        setPrefixFieldErrorState(prefixInput, true, { flash: true });
        resultDiv.textContent = window.t
            ? window.t('voice.prefixFormatError')
            : '前缀格式错误：请使用 1-10 个英文字母或数字，不能包含下划线或空格';
        resultDiv.className = 'result error';
        return true;
    };

    // 根据克隆方式验证输入
    if (currentVoiceSource === 'design') {
        if (!isVoiceDesignSupportedProvider(provider)) {
            resultDiv.textContent = window.t ? window.t('voice.designProviderUnsupported') : 'Voice Design is not available for the selected provider.';
            resultDiv.className = 'result error';
            return;
        }
        if (!prefix) {
            resultDiv.textContent = window.t ? window.t('voice.pleaseEnterPrefix') : '请填写自定义前缀';
            resultDiv.className = 'result error';
            return;
        }
        const designConstraints = getVoiceDesignMetadata(provider);
        const prefixMax = Number(designConstraints.prefix_max);
        if (isVoiceDesignPrefixInvalid(provider, prefix)) {
            resultDiv.textContent = window.t
                ? window.t('voice.designPrefixInvalid', { max: prefixMax })
                : `The prefix must be 1-${prefixMax} characters using only English letters and numbers, with no underscores or spaces.`;
            resultDiv.className = 'result error';
            return;
        }
        if (!designPrompt) {
            resultDiv.textContent = window.t ? window.t('voice.pleaseEnterDesignPrompt') : 'Please describe the voice you want to design.';
            resultDiv.className = 'result error';
            return;
        }
        const promptMin = Number(designConstraints.prompt_min);
        const promptMax = Number(designConstraints.prompt_max);
        if (promptMin > 0 && designPrompt.length < promptMin) {
            const key = isElevenLabsProvider(provider)
                ? 'voice.designPromptTooShortElevenlabs'
                : 'voice.designPromptTooShort';
            resultDiv.textContent = window.t
                ? window.t(key, { min: promptMin })
                : `Voice description must be at least ${promptMin} characters.`;
            resultDiv.className = 'result error';
            return;
        }
        if (promptMax > 0 && designPrompt.length > promptMax) {
            const key = isElevenLabsProvider(provider)
                ? 'voice.designPromptTooLongElevenlabs'
                : 'voice.designPromptTooLong';
            resultDiv.textContent = window.t
                ? window.t(key, { max: promptMax })
                : `Voice description must be at most ${promptMax} characters.`;
            resultDiv.className = 'result error';
            return;
        }
    } else if (currentCloneMethod === 'file') {
        // 先检查文件
        if (!effectiveAudioFile) {
            resultDiv.textContent = window.t ? window.t('voice.pleaseUploadFile') : '请选择音频文件';
            resultDiv.className = 'result error';
            return;
        }
        // 再检查前缀
        if (!prefix) {
            resultDiv.textContent = window.t ? window.t('voice.pleaseEnterPrefix') : '请填写自定义前缀';
            resultDiv.className = 'result error';
            return;
        }
        if (validateDoubaoSpeakerId()) {
            return;
        }
        if (validateCosyVoicePrefix()) {
            return;
        }
        // vLLM-Omni 必须填写参考音频原文
        if (provider === 'vllm_omni') {
            const refTextEl = document.getElementById('vllmRefText');
            const refTextVal = refTextEl ? refTextEl.value.trim() : '';
            if (!refTextVal) {
                resultDiv.textContent = window.t ? window.t('voice.vllmRefTextRequired') : '请填写参考音频原文（vLLM-Omni 克隆必填）';
                resultDiv.className = 'result error';
                return;
            }
            if (refTextVal.length > 100) {
                resultDiv.textContent = window.t ? window.t('voice.vllmRefTextTooLong') : 'vLLM-Omni 参考音频原文过长，请控制在 100 字以内';
                resultDiv.className = 'result error';
                return;
            }
        }
    } else {
        // 直链克隆
        const url = directLinkUrl.value.trim();
        // 先检查URL
        if (!url) {
            resultDiv.textContent = window.t ? window.t('voice.pleaseEnterDirectLink') : '请输入音频直链URL';
            resultDiv.className = 'result error';
            return;
        }
        // 再检查前缀
        if (!prefix) {
            resultDiv.textContent = window.t ? window.t('voice.pleaseEnterPrefix') : '请填写自定义前缀';
            resultDiv.className = 'result error';
            return;
        }
        if (validateDoubaoSpeakerId()) {
            return;
        }
        if (validateCosyVoicePrefix()) {
            return;
        }
        // 验证URL格式
        if (!url.startsWith('http://') && !url.startsWith('https://')) {
            resultDiv.textContent = window.t ? window.t('voice.invalidDirectLink') : '请输入有效的HTTP/HTTPS链接';
            resultDiv.className = 'result error';
            return;
        }
    }

    // Lock the form before refreshing configuration. The refresh can retry for
    // several seconds, and keeping inputs active would allow concurrent uploads
    // or a request assembled from values edited during that wait.
    setFormDisabled(true);

    let vllmOmniConfigurationWarning = '';
    if (currentVoiceSource === 'clone' && provider === 'vllm_omni') {
        // This is informational only: an inline vLLM-Omni clone can be saved
        // locally before its TTS endpoint is configured. Refresh the setting so
        // the notice reflects the active TTS route instead of a stale page cache.
        await ensureVoiceCloneApiConfigState({ force: true });
        vllmOmniConfigurationWarning = getVllmOmniCloneConfigurationWarning(
            voiceCloneApiConfigState.cfg
        );
    }

    resultDiv.textContent = currentVoiceSource === 'design'
        ? (window.t ? window.t('voice.generatingVoice') : 'Generating voice, please wait...')
        : (window.t ? window.t('voice.registering') : '正在注册声音，请稍后！');
    resultDiv.className = 'result';
    appendVllmOmniCloneConfigurationWarning(resultDiv, vllmOmniConfigurationWarning);

    // 根据克隆方式选择API端点和参数
    let requestOptions;
    let apiUrl = '';
    if (currentVoiceSource === 'design') {
        requestOptions = {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                provider: provider,
                prefix: prefix,
                voice_prompt: designPrompt,
                ref_language: refLanguage,
                i18n_language: getVoicePreviewLanguage()
            })
        };
        apiUrl = '/api/characters/voice_design';
    } else if (currentCloneMethod === 'file') {
        // 本地文件克隆
        const formData = new FormData();
        formData.append('file', effectiveAudioFile, effectiveAudioFile.name);
        formData.append('ref_language', refLanguage);
        formData.append('prefix', prefix);
        formData.append('provider', provider);
        if (provider === 'vllm_omni') {
            const refTextEl = document.getElementById('vllmRefText');
            formData.append('ref_text', refTextEl ? refTextEl.value.trim() : '');
        }
        requestOptions = {
            method: 'POST',
            body: formData
        };
        apiUrl = '/api/characters/voice_clone';
    } else {
        // 直链克隆
        requestOptions = {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                direct_link: directLinkUrl.value.trim(),
                ref_language: refLanguage,
                prefix: prefix,
                provider: provider
            })
        };
        apiUrl = '/api/characters/voice_clone_direct';
    }

    fetch(apiUrl, requestOptions)
        .then(async res => {
            const { data, nonJson, text } = await safeReadResponse(res);
            if (!res.ok) {
                if (data) {
                    // 从响应体中提取详细错误信息（优先已翻译的 errors.<code>，缺失则回退到 message/detail/error）
                    const error = new Error(resolveBackendErrorMsg(data, res.status));
                    // Voice Design needs code/details to render provider-specific constraints.
                    // Keep the user-facing message too, so Voice Clone's existing errors stay unchanged.
                    error.voiceRegisterError = data;
                    throw error;
                }
                // 后端/网关返回了 HTML（如 404/502/504），构造可读错误而不是 "Unexpected token '<'"
                throw new Error(buildNonJsonError(res, text));
            }
            if (nonJson) {
                // 状态码 2xx 但响应体不是 JSON——不应发生，但仍优雅处理
                throw new Error(buildNonJsonError(res, text));
            }
            return data;
        })
        .then(data => {
            if (data.voice_id) {
                if (data.reused) {
                    resultDiv.textContent = window.t ? window.t('voice.reusedExisting', { voiceId: data.voice_id }) : '已复用现有音色，跳过上传。voice_id: ' + data.voice_id;
                } else if (data.local_save_failed) {
                    // 部分成功：音色注册成功但本地保存失败
                    resultDiv.innerHTML = '';
                    const partialMsg = document.createElement('span');
                    partialMsg.className = 'voice-local-save-failed';
                    partialMsg.style.color = 'orange';
                    partialMsg.textContent = window.t ? window.t('voice.registerSuccessButSaveFailed') : '音色注册成功，但本地保存失败';
                    resultDiv.appendChild(partialMsg);
                    resultDiv.appendChild(document.createElement('br'));
                    
                    const voiceIdLabel = document.createElement('span');
                    voiceIdLabel.textContent = 'voice_id: ';
                    resultDiv.appendChild(voiceIdLabel);
                    
                    const voiceIdCode = document.createElement('code');
                    voiceIdCode.style.background = '#f0f0f0';
                    voiceIdCode.style.padding = '2px 6px';
                    voiceIdCode.style.borderRadius = '4px';
                    voiceIdCode.style.userSelect = 'all';
                    voiceIdCode.textContent = data.voice_id;
                    resultDiv.appendChild(voiceIdCode);
                    
                    resultDiv.appendChild(document.createElement('br'));
                    const copyHint = document.createElement('span');
                    copyHint.style.fontSize = '12px';
                    copyHint.style.color = '#666';
                    copyHint.textContent = window.t ? window.t('voice.pleaseCopyVoiceId') : '请复制上面的voice_id手动保存';
                    resultDiv.appendChild(copyHint);
                    appendVllmOmniCloneConfigurationWarning(resultDiv, vllmOmniConfigurationWarning);
                    
                    setFormDisabled(false);
                    return;
                } else {
                    resultDiv.textContent = window.t ? window.t('voice.registerSuccess', { voiceId: data.voice_id }) : '注册成功！voice_id: ' + data.voice_id;
                }
                appendVllmOmniCloneConfigurationWarning(resultDiv, vllmOmniConfigurationWarning);
                // 刷新音色列表
                setTimeout(() => {
                    if (typeof loadVoices === 'function') {
                        loadVoices();
                    }
                }, 1000);
                // 自动更新voice_id到后端
                const characterName = document.getElementById('lanlan_name').value;
                if (characterName) {
                    saveVoiceIdToCurrentCharacter(data.voice_id).then(({ result: res }) => {
                        const successMsg = document.createElement('span');
                        successMsg.textContent = (window.t ? window.t('voice.voiceIdSaved') : 'voice_id已自动保存到角色');
                        resultDiv.appendChild(document.createElement('br'));
                        resultDiv.appendChild(successMsg);

                        // 如果session被结束，页面会自动刷新
                        const statusSpan = document.createElement('span');
                        statusSpan.style.color = 'blue';
                        if (res.session_restarted) {
                            statusSpan.textContent = (window.t ? window.t('voice.pageWillRefresh') : '当前页面即将自动刷新以应用新语音');
                        } else {
                            statusSpan.textContent = (window.t ? window.t('voice.voiceWillTakeEffect') : '新语音将在下次对话时生效');
                        }
                        resultDiv.appendChild(document.createElement('br'));
                        resultDiv.appendChild(statusSpan);
                    }).catch(e => {
                        // e 可能携带 safeReadResponse/buildNonJsonError 构造的可读错误
                        // （含 HTTP 状态和正文摘要），必须拼进最终提示，否则诊断信息被吞。
                        const saveErrorMsg = e?.message || e?.toString() || (window.t ? window.t('common.unknownError') : '未知错误');
                        const base = window.t ? window.t('voice.voiceIdSaveRequestError') : 'voice_id自动保存请求出错';
                        const errorSpan = document.createElement('span');
                        errorSpan.className = 'error';
                        errorSpan.textContent = saveErrorMsg ? `${base}: ${saveErrorMsg}` : base;
                        resultDiv.appendChild(document.createElement('br'));
                        resultDiv.appendChild(errorSpan);
                    });
                }
            } else {
                // Keep structured API fields such as code/details for Voice Design validation errors.
                const errorObj = data && typeof data === 'object'
                    ? data
                    : (window.t ? window.t('common.unknownError') : '未知错误');
                const { displayError, shouldFlash } = parseVoiceRegisterError(errorObj);
                resultDiv.textContent = window.t ? window.t('voice.registerFailed', { error: displayError }) : '注册失败：' + displayError;
                resultDiv.className = 'result error';
                if (shouldFlash) {
                    resultDiv.classList.add('error-flash');
                }
            }
            setFormDisabled(false);
        })
        .catch(err => {
            const errorObj = err?.voiceRegisterError
                ? { ...err.voiceRegisterError, message: err.message }
                : (err?.message || err?.toString() || (window.t ? window.t('common.unknownError') : '未知错误'));
            const { displayError, shouldFlash } = parseVoiceRegisterError(errorObj);
            resultDiv.textContent = window.t ? window.t('voice.requestError', { error: displayError }) : '请求出错：' + displayError;
            resultDiv.className = 'result error';
            if (shouldFlash) {
                resultDiv.classList.add('error-flash');
            }
            setFormDisabled(false);
        });
}

// 监听API Key变更事件
window.addEventListener('message', function (event) {
    if (!ALLOWED_ORIGINS.includes(event.origin)) return;
    if (event.data.type === 'api_key_changed') {
        // API Key已更改，可以在这里添加其他需要的处理逻辑
        console.log('API Key已更改，音色注册页面已收到通知');
        ensureVoiceCloneApiConfigState({ force: true }).then(() => {
            refreshVoiceCloneProviderNotice(
                document.getElementById('voiceProvider'),
                document.getElementById('provider-notice')
            );
        });
        // 刷新音色列表
        loadVoices();
    }
});

function showVoicePreviewErrorNotice(message, options = {}) {
    const returnButton = options && options.triggerButton ? options.triggerButton
        : (document.activeElement instanceof HTMLElement ? document.activeElement : null);
    const returnVoiceId = options && options.voiceId ? String(options.voiceId) : '';
    if (activeVoicePreviewNotice) {
        activeVoicePreviewNotice.dispose();
    }

    const backdrop = document.createElement('div');
    backdrop.className = 'voice-preview-notice-backdrop';

    const card = document.createElement('div');
    card.className = 'voice-preview-notice-card';
    card.setAttribute('role', 'alertdialog');
    card.setAttribute('aria-modal', 'true');
    card.setAttribute('aria-labelledby', 'voice-preview-notice-title');
    card.setAttribute('aria-describedby', 'voice-preview-notice-message');

    const header = document.createElement('div');
    header.className = 'voice-preview-notice-header';

    const mark = document.createElement('span');
    mark.className = 'voice-preview-notice-mark';
    mark.setAttribute('aria-hidden', 'true');
    // 图标走登记表（static/avatar/avatar-ui-icons.js，模板里先加载）；没加载到时只留圆底
    if (window.NekoIcons && typeof window.NekoIcons.create === 'function') {
        mark.appendChild(window.NekoIcons.create('warning'));
    }

    const title = document.createElement('h3');
    title.className = 'voice-preview-notice-title';
    title.id = 'voice-preview-notice-title';
    title.textContent = window.t ? window.t('voice.preview') : 'Preview';

    const body = document.createElement('div');
    body.className = 'voice-preview-notice-body';

    const messageEl = document.createElement('p');
    messageEl.className = 'voice-preview-notice-message';
    messageEl.id = 'voice-preview-notice-message';
    messageEl.textContent = String(message || '');

    const actions = document.createElement('div');
    actions.className = 'voice-preview-notice-actions';

    const okButton = document.createElement('button');
    okButton.type = 'button';
    okButton.className = 'voice-preview-notice-ok nk-btn nk-btn--primary';
    okButton.textContent = window.t ? window.t('common.ok') : 'OK';

    header.appendChild(mark);
    header.appendChild(title);
    body.appendChild(messageEl);
    actions.appendChild(okButton);
    card.appendChild(header);
    card.appendChild(body);
    card.appendChild(actions);
    backdrop.appendChild(card);

    let closed = false;
    let cleaned = false;

    function restorePreviewNoticeFocus() {
        const canFocus = (el) => Boolean(
            el && el.isConnected && !el.disabled && !el.hidden
            && typeof el.focus === 'function'
            && (!el.closest || !el.closest('[inert]'))
        );
        if (canFocus(returnButton)) {
            returnButton.focus();
            return;
        }
        if (returnVoiceId) {
            const list = document.getElementById('voice-list-container');
            if (list && typeof list.querySelectorAll === 'function') {
                const items = Array.from(list.querySelectorAll('.voice-list-item'));
                const matched = items.find(node => node.dataset && node.dataset.voiceId === returnVoiceId);
                if (matched) {
                    const replacementBtn = matched.querySelector('.voice-preview-btn');
                    if (canFocus(replacementBtn)) {
                        replacementBtn.focus();
                        return;
                    }
                    if (canFocus(matched)) {
                        matched.focus();
                        return;
                    }
                }
            }
        }
        const listHeading = document.getElementById('voice-list-heading')
            || (typeof document.querySelector === 'function' ? document.querySelector('.voice-list-header-title') : null);
        if (listHeading && typeof listHeading.getAttribute === 'function'
            && listHeading.getAttribute('tabindex') === null
            && typeof listHeading.setAttribute === 'function') {
            listHeading.setAttribute('tabindex', '-1');
        }
        const previewBtns = typeof document.querySelectorAll === 'function'
            ? Array.from(document.querySelectorAll('#voice-list-container .voice-preview-btn:not(:disabled)'))
            : (typeof document.querySelector === 'function'
                ? [document.querySelector('#voice-list-container .voice-preview-btn:not(:disabled)')]
                : []);
        const listItems = typeof document.querySelectorAll === 'function'
            ? Array.from(document.querySelectorAll('#voice-list-container .voice-list-item'))
            : (typeof document.querySelector === 'function'
                ? [document.querySelector('#voice-list-container .voice-list-item')]
                : []);
        const fallbacks = [
            ...previewBtns,
            ...listItems,
            document.getElementById('refresh-voices-btn'),
            listHeading,
        ];
        for (const candidate of fallbacks) {
            if (canFocus(candidate)) {
                candidate.focus();
                return;
            }
        }
    }

    function cleanup(shouldRestoreFocus = true) {
        if (cleaned) return;
        cleaned = true;
        document.removeEventListener('keydown', onKeydown, true);
        if (backdrop.parentNode) {
            backdrop.parentNode.removeChild(backdrop);
        }
        if (activeVoicePreviewNotice && activeVoicePreviewNotice.backdrop === backdrop) {
            activeVoicePreviewNotice = null;
        }
        if (shouldRestoreFocus) {
            restorePreviewNoticeFocus();
        }
    }

    async function close(triggerButton) {
        if (closed) return;
        closed = true;
        if (triggerButton && window.NekoUI && typeof window.NekoUI.waitFlash === 'function') {
            await window.NekoUI.waitFlash(triggerButton);
        }
        if (cleaned) return;
        const reducedMotion = typeof window.matchMedia === 'function'
            && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        if (reducedMotion || !backdrop.isConnected) {
            cleanup();
            return;
        }
        backdrop.classList.add('is-closing');
        let hasLeaveAnimation = false;
        try {
            const style = window.getComputedStyle(backdrop);
            const names = String(style.animationName || '')
                .split(',')
                .map(part => part.trim())
                .filter(part => part && part !== 'none');
            const durations = String(style.animationDuration || '')
                .split(',')
                .map(part => {
                    const value = parseFloat(part);
                    if (!Number.isFinite(value)) return 0;
                    return /ms\s*$/.test(part.trim()) ? value : value * 1000;
                });
            hasLeaveAnimation = names.length > 0 && durations.some(ms => ms > 0);
        } catch (_) {
            hasLeaveAnimation = false;
        }
        if (!hasLeaveAnimation) {
            cleanup();
            return;
        }
        if (window.NekoUI && typeof window.NekoUI.playLeave === 'function') {
            window.NekoUI.playLeave(backdrop, cleanup, { className: 'is-closing' });
        } else {
            const onLeaveEnd = event => {
                if (event.target !== backdrop) return;
                backdrop.removeEventListener('animationend', onLeaveEnd);
                backdrop.removeEventListener('animationcancel', onLeaveEnd);
                cleanup();
            };
            backdrop.addEventListener('animationend', onLeaveEnd);
            backdrop.addEventListener('animationcancel', onLeaveEnd);
            window.setTimeout(cleanup, 300);
        }
    }

    function dispose() {
        closed = true;
        cleanup(false);
    }

    function onKeydown(event) {
        if (event.key === 'Tab') {
            event.preventDefault();
            event.stopPropagation();
            okButton.focus();
            return;
        }
        if (event.key === 'Escape' || event.key === 'Enter') {
            event.preventDefault();
            event.stopPropagation();
            close();
        }
    }

    okButton.addEventListener('click', () => close(okButton));
    backdrop.addEventListener('click', event => {
        if (event.target === backdrop) close();
    });
    document.addEventListener('keydown', onKeydown, true);
    document.body.appendChild(backdrop);
    activeVoicePreviewNotice = { backdrop, dispose };
    window.setTimeout(() => okButton.focus(), 0);
}

const activeVoicePreviewSessions = new Map();
const voicePreviewOriginalButtonContents = new WeakMap();

function setVoicePreviewButtonState(btn, state) {
    if (!btn) return;
    const prevState = btn.dataset.previewState || 'idle';
    const applyState = (mutate) => {
        if (window.NekoUI && typeof window.NekoUI.smoothInlineSize === 'function') {
            window.NekoUI.smoothInlineSize(btn, mutate);
        } else {
            mutate();
        }
    };

    if (state === 'idle') {
        if (window.NekoUI && typeof window.NekoUI.cancelFlash === 'function') {
            window.NekoUI.cancelFlash(btn);
        } else if (btn.classList && typeof btn.classList.remove === 'function') {
            btn.classList.remove('is-just-lit', 'is-just-unlit');
        }
        applyState(() => {
            const originalContent = voicePreviewOriginalButtonContents.get(btn);
            if (originalContent !== undefined) {
                btn.innerHTML = originalContent;
                voicePreviewOriginalButtonContents.delete(btn);
            }
            btn.disabled = false;
            delete btn.dataset.previewState;
        });
        return;
    }

    applyState(() => {
        if (!voicePreviewOriginalButtonContents.has(btn)) {
            voicePreviewOriginalButtonContents.set(btn, btn.innerHTML);
        }
        // 这两态的图标在 ::before 上（voice_clone.css），这里只放字；字包一层 span 和平时一样对齐
        const stateLabel = document.createElement('span');
        stateLabel.textContent = state === 'playing'
            ? (window.t ? window.t('voice.previewing') : '正在预览')
            : (window.t ? window.t('voice.loading') : '...');
        btn.replaceChildren(stateLabel);
        btn.disabled = true;
        btn.dataset.previewState = state;
    });
    if (state === 'playing' && prevState !== 'playing' && window.NekoUI && typeof window.NekoUI.flash === 'function') {
        window.NekoUI.flash(btn);
    }
}

function attachVoicePreviewButton(voiceId, btn) {
    const session = activeVoicePreviewSessions.get(String(voiceId));
    if (!session) return;
    session.buttons.add(btn);
    setVoicePreviewButtonState(btn, session.state);
}

function updateVoicePreviewSessionState(session, state) {
    if (activeVoicePreviewSessions.get(session.voiceId) !== session) return;
    session.state = state;
    session.buttons.forEach(btn => setVoicePreviewButtonState(btn, state));
}

function finishVoicePreviewSession(session) {
    if (activeVoicePreviewSessions.get(session.voiceId) !== session) return;
    activeVoicePreviewSessions.delete(session.voiceId);
    if (session.controller) session.controller.abort();
    if (session.audio) {
        const audio = session.audio;
        session.audio = null;
        audio.pause();
        audio.removeAttribute('src');
        audio.load();
    }
    session.buttons.forEach(btn => setVoicePreviewButtonState(btn, 'idle'));
    session.buttons.clear();
}

function voicePreviewCacheIdentity(options) {
    return options.origin === 'import'
        ? JSON.stringify([options.overwrite_operation_id || '', options.overwrite_status || '', options.remote_revision || ''])
        : '';
}

// Preview owns its response until the complete body arrives. Do not swallow a
// transport/abort error here: the attempt deadline and cancellation cover it too.
async function readVoicePreviewResponse(response) {
    const text = await response.text();
    const contentType = (response.headers.get('content-type') || '').toLowerCase();
    if (contentType.includes('application/json') || /\+json(\s*;|\s*$)/.test(contentType)) {
        try { return { data: JSON.parse(text), nonJson: false, text: '' }; }
        catch (_) { /* Keep malformed JSON available for the existing diagnostic. */ }
    }
    return { data: null, nonJson: true, text };
}

async function playPreview(voiceId, btn, options = {}) {
    if (btn.disabled) return;

    const voiceIdKey = String(voiceId);
    const cacheIdentity = voicePreviewCacheIdentity(options);
    const existingSession = activeVoicePreviewSessions.get(voiceIdKey);
    if (existingSession && existingSession.cacheIdentity === cacheIdentity) {
        attachVoicePreviewButton(voiceIdKey, btn);
        return;
    }
    if (existingSession) finishVoicePreviewSession(existingSession);
    const session = {
        voiceId: voiceIdKey,
        cacheIdentity,
        imported: options.origin === 'import',
        controller: null,
        audio: null,
        state: 'loading',
        buttons: new Set(),
    };
    activeVoicePreviewSessions.set(voiceIdKey, session);
    attachVoicePreviewButton(voiceIdKey, btn);

    try {
        const storageKey = `voice_preview_${voiceId}`;
        const previewLanguage = getVoicePreviewLanguage();
        let cachedPreview = null;
        try { cachedPreview = localStorage.getItem(storageKey); }
        catch (error) { console.warn('Failed to read preview from localStorage:', error); }
        let audioSrc = '';
        if (cachedPreview) {
            try {
                const cachedData = JSON.parse(cachedPreview);
                if (
                    cachedData
                    && cachedData.version === (cacheIdentity ? 3 : 2)
                    && (!cacheIdentity || cachedData.cacheIdentity === cacheIdentity)
                    && cachedData.language === previewLanguage
                    && typeof cachedData.audioSrc === 'string'
                    && cachedData.audioSrc
                ) {
                    audioSrc = cachedData.audioSrc;
                }
            } catch (_) {
                // 旧版缓存没有语言信息，忽略并重新生成，避免切换语言后继续播放旧试听。
            }
        }

        if (!audioSrc) {
            // 如果本地没有缓存，则从服务器获取
            // 导入音色使用本地 UUID，不能只靠远端 ID 的 clone 字样判断。
            const voiceSource = String(options.source || '').trim().toLowerCase();
            const isCloneVoice = voiceSource === 'clone'
                || (typeof voiceId === 'string' && voiceId.includes('-clone-'));
            const isDesignVoice = voiceSource === 'design'
                || (typeof voiceId === 'string' && voiceId.includes('-design-'));
            const isRealtimeRegisteredVoice = isCloneVoice || isDesignVoice;
            const ttsTimeoutMs = isRealtimeRegisteredVoice ? 30_000 : 5_000;
            const ttsMaxAttempts = isRealtimeRegisteredVoice ? 2 : 3;
            let lastTtsError = null;
            let response = null;
            let result = null;
            for (let attempt = 1; attempt <= ttsMaxAttempts; attempt += 1) {
                if (activeVoicePreviewSessions.get(voiceIdKey) !== session) return;
                response = null;
                const ctrl = new AbortController();
                session.controller = ctrl;
                const tid = setTimeout(() => ctrl.abort(), ttsTimeoutMs);
                try {
                    response = await fetch(
                        `/api/characters/voice_preview?voice_id=${encodeURIComponent(voiceId)}&language=${encodeURIComponent(previewLanguage)}`,
                        { signal: ctrl.signal }
                    );
                    if (activeVoicePreviewSessions.get(voiceIdKey) !== session) return;
                    result = await readVoicePreviewResponse(response);
                    if (activeVoicePreviewSessions.get(voiceIdKey) !== session) return;
                    ctrl.signal.throwIfAborted();
                    if (response.ok || response.status < 500 || attempt >= ttsMaxAttempts) break;
                    lastTtsError = new Error(`API returned ${response.status}`);
                } catch (error) {
                    response = null;
                    result = null;
                    if (activeVoicePreviewSessions.get(voiceIdKey) !== session) return;
                    lastTtsError = (voiceSource === 'design' && error && error.name === 'AbortError')
                        ? new Error(window.t ? window.t('voice.previewTimeout') : '试听生成超时，请稍后重试')
                        : error;
                    if (attempt >= ttsMaxAttempts) break;
                } finally {
                    // Abort also releases an unread/failed body before another attempt.
                    ctrl.abort();
                    clearTimeout(tid);
                    if (session.controller === ctrl) session.controller = null;
                }
                if (activeVoicePreviewSessions.get(voiceIdKey) !== session) return;
                await sleepVoiceCloneLoaderRetry(VOICE_CLONE_LOADER_FETCH_BACKOFF_MS * attempt);
            }
            if (!response) throw lastTtsError || new Error('请求失败');
            const { data, nonJson, text } = result;
            if (activeVoicePreviewSessions.get(voiceIdKey) !== session) return;
            if (!response.ok) {
                if (data && (data.error || data.detail)) {
                    throw new Error(data.error || data.detail);
                }
                throw new Error(buildNonJsonError(response, text));
            }
            if (nonJson) {
                throw new Error(buildNonJsonError(response, text));
            }

            if (data.success && data.audio) {
                audioSrc = `data:${data.mime_type || 'audio/mpeg'};base64,${data.audio}`;
                // 保存到 localStorage
                try {
                    localStorage.setItem(storageKey, JSON.stringify({
                        version: cacheIdentity ? 3 : 2,
                        ...(cacheIdentity ? { cacheIdentity } : {}),
                        language: previewLanguage,
                        audioSrc
                    }));
                } catch (e) {
                    console.warn('Failed to save preview to localStorage:', e);
                    // localStorage 可能满了，但我们仍然可以播放这一次生成的音频
                }
            } else {
                const _errMsg = resolveBackendErrorMsg(data, response.status) || 'Failed to get preview';
                throw new Error(_errMsg);
            }
        }

        if (audioSrc && activeVoicePreviewSessions.get(voiceIdKey) === session) {
            const audio = new Audio(audioSrc);
            session.audio = audio;
            window.VoiceStage?.watchPreview(audio, session.buttons);
            let playbackFinished = false;
            const restorePreviewButton = () => {
                if (playbackFinished) return;
                playbackFinished = true;
                finishVoicePreviewSession(session);
            };

            audio.addEventListener('ended', restorePreviewButton, { once: true });
            audio.addEventListener('error', restorePreviewButton, { once: true });

            try {
                await audio.play();
            } catch (e) {
                if (activeVoicePreviewSessions.get(voiceIdKey) !== session) return;
                restorePreviewButton();
                console.error('Audio play error:', e);
                const errorMsg = e?.message || e?.toString();
                showVoicePreviewErrorNotice(
                    window.t ? window.t('voice.playFailed', { error: errorMsg }) : '播放失败: ' + errorMsg,
                    { triggerButton: btn, voiceId: voiceIdKey }
                );
                return;
            }

            if (!playbackFinished) {
                updateVoicePreviewSessionState(session, 'playing');
            }
        }
    } catch (error) {
        if (activeVoicePreviewSessions.get(voiceIdKey) !== session) return;
        console.error('Preview error:', error);
        const errorMsg = error?.message || error?.toString();
        showVoicePreviewErrorNotice(
            window.t ? window.t('voice.previewFailed', { error: errorMsg }) : '预览失败: ' + errorMsg,
            { triggerButton: btn, voiceId: voiceIdKey }
        );
        finishVoicePreviewSession(session);
    }
}

// 加载音色列表
let voiceListLoadGeneration = 0;

// 列表行里的操作按钮：登记表图标（static/avatar/avatar-ui-icons.js，模板里先加载；没加载到时只出字）
// 加一段 <span> 字（span 才吃得到 .nk-btn > span 的字高裁切，图标和字才对得齐）
function fillVoiceActionButton(btn, iconName, text) {
    if (window.NekoIcons && typeof window.NekoIcons.create === 'function') {
        btn.appendChild(window.NekoIcons.create(iconName, { className: 'nk-icon--xs' }));
    }
    const label = document.createElement('span');
    label.textContent = text;
    btn.appendChild(label);
}

async function loadVoices() {
    const generation = ++voiceListLoadGeneration;
    const container = document.getElementById('voice-list-container');
    const refreshBtn = document.getElementById('refresh-voices-btn');
    const externalRefreshStatus = document.getElementById('voice-list-refresh-status');

    if (!container) return;

    const setExternalRefreshStatus = (visible) => {
        if (!externalRefreshStatus) return;
        if (visible) {
            const label = externalRefreshStatus.querySelector('span') || externalRefreshStatus;
            label.textContent = window.t ? window.t('voice.loading') : '加载中...';
            externalRefreshStatus.hidden = false;
        } else {
            externalRefreshStatus.hidden = true;
        }
    };

    const applyVoiceListSwap = (buildList) => {
        const mutate = () => {
            buildList();
            window.VoiceStage?.decorateList(container);
        };
        if (window.NekoUI && typeof window.NekoUI.smoothSwap === 'function') {
            window.NekoUI.smoothSwap(container, mutate, { content: container });
        } else {
            mutate();
        }
    };

    const hasRenderedItems = Boolean(
        typeof container.querySelector === 'function'
        && container.querySelector('.voice-list-item, .voice-list-empty')
    );
    const leave = hasRenderedItems && window.NekoUI && typeof window.NekoUI.beginSwapLeave === 'function'
        ? window.NekoUI.beginSwapLeave(container)
        : null;

    if (leave) {
        // 旧列表淡出并锁交互期间，在离场容器之外展示轻柔的加载提示，避免慢接口下长时间面对空白区。
        setExternalRefreshStatus(true);
    } else {
        setExternalRefreshStatus(false);
        if (window.NekoUI && typeof window.NekoUI.clearSwapLeave === 'function') {
            window.NekoUI.clearSwapLeave(container);
        }
        // 首次空载或无动效环境：显示加载状态
        const loadingText = window.t ? window.t('voice.loading') : '加载中...';
        container.textContent = '';
        const loadingDiv = document.createElement('div');
        loadingDiv.style.textAlign = 'center';
        loadingDiv.style.color = 'var(--nk-ink-3)';
        loadingDiv.style.padding = '20px';
        loadingDiv.id = 'voice-list-loading';
        const loadingSpan = document.createElement('span');
        loadingSpan.textContent = loadingText;
        loadingDiv.appendChild(loadingSpan);
        container.appendChild(loadingDiv);
    }

    if (refreshBtn) refreshBtn.disabled = true;

    let swapped = false;
    try {
        const currentVoiceId = await getCurrentCharacterVoiceId().catch(error => {
            console.warn('获取当前角色音色失败:', error);
            return '';
        });
        if (generation !== voiceListLoadGeneration) return;
        const response = await fetchVoiceCloneLoaderResponse('/api/characters/voices');
        const { data, nonJson, text } = await safeReadResponse(response);
        if (generation !== voiceListLoadGeneration) return;
        if (!response.ok) {
            if (data && (data.error || data.detail)) {
                throw new Error(data.error || data.detail);
            }
            throw new Error(buildNonJsonError(response, text));
        }
        if (nonJson) {
            throw new Error(buildNonJsonError(response, text));
        }

        for (const session of activeVoicePreviewSessions.values()) {
            if (!session.imported) continue;
            const voice = data.voices && data.voices[session.voiceId];
            if (!voice || voice.availability === 'unavailable' ||
                voicePreviewCacheIdentity(voice) !== session.cacheIdentity) {
                finishVoicePreviewSession(session);
            }
        }

        if (leave) {
            await leave.done;
            if (generation !== voiceListLoadGeneration) return;
        }

        if ((!data.voices || Object.keys(data.voices).length === 0) &&
            (!data.free_voices || Object.keys(data.free_voices).length === 0) &&
            (!data.pinned_voices || data.pinned_voices.length === 0) &&
            (!data.native_voices || Object.keys(data.native_voices).length === 0)) {
            applyVoiceListSwap(() => {
                const noVoicesText = window.t ? window.t('voice.noVoices') : '暂无已注册音色';
                container.textContent = '';
                const emptyDiv = document.createElement('div');
                emptyDiv.className = 'voice-list-empty';
                const emptySpan = document.createElement('span');
                emptySpan.textContent = noVoicesText;
                emptyDiv.appendChild(emptySpan);
                container.appendChild(emptyDiv);
            });
            swapped = true;
            return;
        }

        applyVoiceListSwap(() => {
        // 清空容器
        container.textContent = '';

        // 置顶音色（海外免费 free_intl：yui + default）。永远排在列表最上面，
        // 展示名按 i18n_key 本地化；支持预览与点击应用，不可删除。
        if (Array.isArray(data.pinned_voices) && data.pinned_voices.length > 0) {
            data.pinned_voices.forEach((pin) => {
                const voiceId = pin && pin.voice_id;
                if (!voiceId) return;
                const item = document.createElement('div');
                item.className = 'voice-list-item';
                item.dataset.voiceId = voiceId;
                item.style.opacity = '0.85';
                item.tabIndex = 0;
                item.setAttribute('role', 'button');
                markSelectedVoiceItem(item, voiceId === currentVoiceId);

                const displayName = (window.t && pin.i18n_key)
                    ? window.t(pin.i18n_key)
                    : (pin.prefix || voiceId);

                const infoDiv = document.createElement('div');
                infoDiv.className = 'voice-info';
                const nameDiv = document.createElement('div');
                nameDiv.className = 'voice-name';
                nameDiv.textContent = displayName;
                infoDiv.appendChild(nameDiv);
                const idDiv = document.createElement('div');
                idDiv.className = 'voice-id';
                idDiv.textContent = `ID: ${voiceId}`;
                infoDiv.appendChild(idDiv);

                const voiceActions = document.createElement('div');
                voiceActions.className = 'voice-actions';
                const previewBtn = document.createElement('button');
                previewBtn.className = 'voice-preview-btn';
                previewBtn.classList.add('nk-btn', 'nk-btn--tonal', 'nk-btn--sm');
                const previewText = window.t ? window.t('voice.preview') : '预览';
                fillVoiceActionButton(previewBtn, 'media-play', previewText);
                attachVoicePreviewButton(voiceId, previewBtn);
                previewBtn.onclick = (event) => {
                    event.stopPropagation();
                    playPreview(voiceId, previewBtn);
                };
                voiceActions.appendChild(previewBtn);

                item.appendChild(infoDiv);
                item.appendChild(voiceActions);
                item.setAttribute('aria-label', window.t ? window.t('voice.applyVoiceAria', { name: displayName }) : `应用音色 ${displayName}`);
                item.addEventListener('click', (event) => {
                    if (event.target && event.target.closest('.voice-actions')) return;
                    applyVoiceToCurrentCharacter(voiceId, displayName, item);
                });
                item.addEventListener('keydown', (event) => {
                    if (event.target !== item) return;
                    if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault();
                        applyVoiceToCurrentCharacter(voiceId, displayName, item);
                    }
                });
                container.appendChild(item);
            });
        }

        // 按创建时间排序（如果有）
        const voicesArray = Object.entries(data.voices).map(([voiceId, voiceData]) => ({
            voiceId,
            ...voiceData
        }));

        // 如果有创建时间，按时间倒序排列
        voicesArray.sort((a, b) => {
            if (a.created_at && b.created_at) {
                return new Date(b.created_at) - new Date(a.created_at);
            }
            return 0;
        });

        // 创建音色列表项
        voicesArray.forEach(({ voiceId, prefix, display_name, remote_voice_id, created_at, source, provider, origin, can_overwrite, availability, overwrite_status, overwrite_operation_id, remote_revision }) => {
            const item = document.createElement('div');
            item.className = 'voice-list-item';
            item.dataset.voiceId = voiceId;
            item.tabIndex = 0;
            item.setAttribute('role', 'button');
            item.setAttribute('aria-label', window.t ? window.t('voice.applyVoiceAria', { name: display_name || prefix || remote_voice_id || voiceId }) : `应用音色 ${display_name || prefix || remote_voice_id || voiceId}`);
            markSelectedVoiceItem(item, voiceId === currentVoiceId);

            const voiceName = display_name || prefix || remote_voice_id || voiceId;
            const displayName = voiceName.length > 30 ? voiceName.substring(0, 30) + '...' : voiceName;

            let dateStr = '';
            if (created_at) {
                try {
                    const date = new Date(created_at);
                    // 使用 i18n locale，回退到 navigator.language，最后回退到 'en-US'
                    const locale = (window.i18n && window.i18n.language) || navigator.language || 'en-US';
                    dateStr = date.toLocaleString(locale, {
                        year: 'numeric',
                        month: '2-digit',
                        day: '2-digit',
                        hour: '2-digit',
                        minute: '2-digit'
                    });
                } catch (e) {
                    // 忽略日期解析错误
                }
            }

            const voiceActions = document.createElement('div');
            voiceActions.className = 'voice-actions';

            const previewBtn = document.createElement('button');
            previewBtn.className = 'voice-preview-btn';
            previewBtn.classList.add('nk-btn', 'nk-btn--tonal', 'nk-btn--sm');
            const previewText = window.t ? window.t('voice.preview') : '预览';
            fillVoiceActionButton(previewBtn, 'media-play', previewText);
            const previewOptions = { source, provider, origin, overwrite_status, overwrite_operation_id, remote_revision };
            const previousPreview = activeVoicePreviewSessions.get(String(voiceId));
            if (previousPreview && previousPreview.cacheIdentity !== voicePreviewCacheIdentity(previewOptions)) {
                finishVoicePreviewSession(previousPreview);
            }
            attachVoicePreviewButton(voiceId, previewBtn);
            previewBtn.onclick = (event) => {
                event.stopPropagation();
                playPreview(voiceId, previewBtn, previewOptions);
            };

            const deleteBtn = document.createElement('button');
            deleteBtn.className = 'voice-delete-btn nk-btn nk-btn--danger nk-btn--sm';
            const deleteText = window.t ? window.t('voice.delete') : '删除';
            fillVoiceActionButton(deleteBtn, 'trash', deleteText);
            deleteBtn.onclick = (event) => {
                event.stopPropagation();
                deleteVoice(voiceId, displayName);
            };

            voiceActions.appendChild(previewBtn);
            voiceActions.appendChild(deleteBtn);

            const available = !availability || availability === 'available';
            if (!available) {
                previewBtn.disabled = true;
                item.setAttribute('aria-disabled', 'true');
            }
            const updatePending = overwrite_status === 'processing' || overwrite_status === 'unknown';
            if (can_overwrite === true && availability === 'available' && !updatePending && window.RemoteVoiceManager) {
                const overwriteBtn = document.createElement('button');
                overwriteBtn.type = 'button';
                overwriteBtn.className = 'voice-preview-btn nk-btn nk-btn--secondary nk-btn--sm';
                overwriteBtn.textContent = window.t ? window.t('voice.remote.overwrite') : 'Overwrite voice';
                overwriteBtn.onclick = event => {
                    event.stopPropagation();
                    window.RemoteVoiceManager.openOverwrite(voiceId, { provider, remote_voice_id });
                };
                voiceActions.appendChild(overwriteBtn);
            }
            if (updatePending && availability === 'available' && window.RemoteVoiceManager) {
                const statusBtn = document.createElement('button');
                statusBtn.type = 'button'; statusBtn.className = 'voice-preview-btn nk-btn nk-btn--secondary nk-btn--sm';
                statusBtn.textContent = window.t ? window.t('voice.remote.refreshStatus') : 'Refresh update status';
                statusBtn.onclick = event => {
                    event.stopPropagation();
                    window.RemoteVoiceManager.openStatus(voiceId, { provider, remote_voice_id });
                };
                voiceActions.appendChild(statusBtn);
            }

            const infoDiv = document.createElement('div');
            infoDiv.className = 'voice-info';

            const nameDiv = document.createElement('div');
            nameDiv.className = 'voice-name';
            nameDiv.textContent = displayName;
            infoDiv.appendChild(nameDiv);

            const idDiv = document.createElement('div');
            idDiv.className = 'voice-id';
            idDiv.textContent = `ID: ${remote_voice_id || voiceId}`;
            infoDiv.appendChild(idDiv);

            if (!available) {
                const unavailableDiv = document.createElement('div');
                unavailableDiv.className = 'remote-voice-warning';
                unavailableDiv.textContent = window.t ? window.t('voice.remote.unavailable') : 'Unavailable with the current configuration';
                infoDiv.appendChild(unavailableDiv);
            }

            if (dateStr) {
                const dateDiv = document.createElement('div');
                dateDiv.className = 'voice-date';
                dateDiv.textContent = dateStr;
                infoDiv.appendChild(dateDiv);
            }

            item.appendChild(infoDiv);
            item.appendChild(voiceActions);
            item.addEventListener('click', (event) => {
                if (event.target && event.target.closest('.voice-actions')) return;
                if (available) applyVoiceToCurrentCharacter(voiceId, displayName, item);
            });
            item.addEventListener('keydown', (event) => {
                if (event.target !== item) return;
                if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    if (available) applyVoiceToCurrentCharacter(voiceId, displayName, item);
                }
            });

            container.appendChild(item);
        });

        // 渲染免费预设音色（不可删除，放在最后）
        if (data.free_voices && Object.keys(data.free_voices).length > 0) {
            // 用户注册音色与预设音色之间的分隔线
            if (voicesArray.length > 0) {
                const divider = document.createElement('div');
                divider.className = 'voice-list-divider';
                const freeLabel = window.t ? window.t('voice.freePresetLabel') : '免费预设音色';
                divider.textContent = freeLabel;
                container.appendChild(divider);
            }

            Object.entries(data.free_voices).forEach(([voiceKey, voiceId]) => {
                const item = document.createElement('div');
                item.className = 'voice-list-item';
                item.dataset.voiceId = voiceId;
                item.style.opacity = '0.85';
                item.tabIndex = 0;
                item.setAttribute('role', 'button');
                markSelectedVoiceItem(item, voiceId === currentVoiceId);

                const infoDiv = document.createElement('div');
                infoDiv.className = 'voice-info';

                const nameDiv = document.createElement('div');
                nameDiv.className = 'voice-name';
                // 使用 i18n 翻译键获取显示名称
                const displayName = window.t ? window.t(`voice.freeVoice.${voiceKey}`) : voiceKey;
                nameDiv.textContent = displayName;
                // 添加预设标签
                const badge = document.createElement('span');
                badge.style.cssText = 'margin-left: 8px; font-size: 10px; padding: 1px 6px; border-radius: 8px; background: rgba(100,180,255,0.25); color: #7ac4ff;';
                badge.textContent = window.t ? window.t('voice.freePresetBadge') : '预设';
                nameDiv.appendChild(badge);
                infoDiv.appendChild(nameDiv);

                const idDiv = document.createElement('div');
                idDiv.className = 'voice-id';
                idDiv.textContent = `ID: ${voiceId}`;
                infoDiv.appendChild(idDiv);

                const voiceActions = document.createElement('div');
                voiceActions.className = 'voice-actions';

                const previewBtn = document.createElement('button');
                previewBtn.className = 'voice-preview-btn';
                previewBtn.classList.add('nk-btn', 'nk-btn--tonal', 'nk-btn--sm');
                const previewText = window.t ? window.t('voice.preview') : '预览';
                fillVoiceActionButton(previewBtn, 'media-play', previewText);
                attachVoicePreviewButton(voiceId, previewBtn);
                previewBtn.onclick = (event) => {
                    event.stopPropagation();
                    playPreview(voiceId, previewBtn);
                };
                voiceActions.appendChild(previewBtn);

                item.appendChild(infoDiv);
                item.appendChild(voiceActions);
                item.setAttribute('aria-label', window.t ? window.t('voice.applyVoiceAria', { name: displayName }) : `应用音色 ${displayName}`);
                item.addEventListener('click', (event) => {
                    if (event.target && event.target.closest('.voice-actions')) return;
                    applyVoiceToCurrentCharacter(voiceId, displayName, item);
                });
                item.addEventListener('keydown', (event) => {
                    if (event.target !== item) return;
                    if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault();
                        applyVoiceToCurrentCharacter(voiceId, displayName, item);
                    }
                });

                container.appendChild(item);
            });
        }

        // 渲染当前 Realtime Provider 的原生音色（由后端按 core_api_type 注入）
        // 去重范围：自定义注册音色 + 免费预设音色 ID，避免冲突时列表里重复条目和多重选中态。
        // 自定义/免费音色优先保留，与 _has_custom_tts 的路由优先级一致。
        if (data.native_voices && Object.keys(data.native_voices).length > 0) {
            const renderedVoiceIds = new Set(voicesArray.map((v) => String(v.voiceId).toLowerCase()));
            if (data.free_voices) {
                Object.values(data.free_voices).forEach((id) => {
                    if (id) renderedVoiceIds.add(String(id).toLowerCase());
                });
            }
            const nativeEntries = Object.entries(data.native_voices)
                .filter(([voiceId]) => !renderedVoiceIds.has(String(voiceId).toLowerCase()));
            if (nativeEntries.length > 0) {
                const hasPriorContent = voicesArray.length > 0
                    || (data.free_voices && Object.keys(data.free_voices).length > 0);
                if (hasPriorContent) {
                    const divider = document.createElement('div');
                    divider.className = 'voice-list-divider';
                    divider.textContent = formatNativeVoiceLabel(nativeEntries);
                    container.appendChild(divider);
                }

                nativeEntries.forEach(([voiceId, voiceData]) => {
                    const item = document.createElement('div');
                    item.className = 'voice-list-item';
                    item.dataset.voiceId = voiceId;
                    item.style.opacity = '0.85';
                    item.tabIndex = 0;
                    item.setAttribute('role', 'button');
                    markSelectedVoiceItem(item, voiceId === currentVoiceId);

                    const infoDiv = document.createElement('div');
                    infoDiv.className = 'voice-info';

                    const nameDiv = document.createElement('div');
                    nameDiv.className = 'voice-name';
                    const displayName = getNativeVoiceDisplayName(voiceId, voiceData);
                    nameDiv.textContent = displayName;
                    const badge = document.createElement('span');
                    badge.style.cssText = 'margin-left: 8px; font-size: 10px; padding: 1px 6px; border-radius: 8px; background: rgba(140,120,220,0.25); color: #b8a4ff;';
                    badge.textContent = window.t ? window.t('voice.nativePresetBadge') : '原生';
                    nameDiv.appendChild(badge);
                    infoDiv.appendChild(nameDiv);

                    const idDiv = document.createElement('div');
                    idDiv.className = 'voice-id';
                    idDiv.textContent = `ID: ${voiceId}`;
                    infoDiv.appendChild(idDiv);

                    const voiceActions = document.createElement('div');
                    voiceActions.className = 'voice-actions';

                    const previewBtn = document.createElement('button');
                    previewBtn.className = 'voice-preview-btn';
                    previewBtn.classList.add('nk-btn', 'nk-btn--tonal', 'nk-btn--sm');
                    const previewText = window.t ? window.t('voice.preview') : '预览';
                    fillVoiceActionButton(previewBtn, 'media-play', previewText);
                    attachVoicePreviewButton(voiceId, previewBtn);
                    previewBtn.onclick = (event) => {
                        event.stopPropagation();
                        playPreview(voiceId, previewBtn);
                    };
                    voiceActions.appendChild(previewBtn);

                    item.appendChild(infoDiv);
                    item.appendChild(voiceActions);
                    item.setAttribute('aria-label', window.t ? window.t('voice.applyVoiceAria', { name: displayName }) : `应用音色 ${displayName}`);
                    item.addEventListener('click', (event) => {
                        if (event.target && event.target.closest('.voice-actions')) return;
                        applyVoiceToCurrentCharacter(voiceId, displayName, item);
                    });
                    item.addEventListener('keydown', (event) => {
                        if (event.target !== item) return;
                        if (event.key === 'Enter' || event.key === ' ') {
                            event.preventDefault();
                            applyVoiceToCurrentCharacter(voiceId, displayName, item);
                        }
                    });

                    // Provider 原生音色：支持预览和点击应用，不支持删除

                    container.appendChild(item);
                });
            }
        }
        });
        swapped = true;

    } catch (error) {
        if (generation !== voiceListLoadGeneration) return;
        console.error('加载音色列表失败:', error);
        if (leave) {
            await leave.done;
            if (generation !== voiceListLoadGeneration) return;
        }
        applyVoiceListSwap(() => {
            const loadErrorText = window.t ? window.t('voice.loadError') : '加载失败，请稍后重试';
            container.textContent = '';
            const errorDiv = document.createElement('div');
            errorDiv.className = 'voice-list-empty';
            errorDiv.style.color = 'var(--nk-danger)';
            const errorSpan = document.createElement('span');
            errorSpan.textContent = loadErrorText;
            errorDiv.appendChild(errorSpan);
            container.appendChild(errorDiv);
        });
        swapped = true;
    } finally {
        if (generation === voiceListLoadGeneration) {
            setExternalRefreshStatus(false);
        }
        if (!swapped && generation === voiceListLoadGeneration) {
            if (leave) leave.cancel();
            else if (window.NekoUI && typeof window.NekoUI.clearSwapLeave === 'function') {
                window.NekoUI.clearSwapLeave(container);
            }
        }
        if (refreshBtn && generation === voiceListLoadGeneration) refreshBtn.disabled = false;
    }
}

// 删除音色
async function deleteVoice(voiceId, voiceName) {
    const confirmMsg = window.t
        ? window.t('voice.confirmDelete', { name: voiceName })
        : `确定要删除音色"${voiceName}"吗？此操作不可恢复。`;

    if (!confirm(confirmMsg)) {
        return;
    }

    const container = document.getElementById('voice-list-container');
    const refreshBtn = document.getElementById('refresh-voices-btn');

    if (!container) return;

    // 禁用刷新按钮
    if (refreshBtn) refreshBtn.disabled = true;

    if (window.NekoUI && typeof window.NekoUI.clearSwapLeave === 'function') {
        window.NekoUI.clearSwapLeave(container);
    }

    // 显示删除中状态
    container.textContent = '';
    const deletingDiv = document.createElement('div');
    deletingDiv.style.textAlign = 'center';
    deletingDiv.style.color = '#999';
    deletingDiv.style.padding = '20px';
    const deletingSpan = document.createElement('span');
    deletingSpan.textContent = window.t ? window.t('voice.deleting') : '删除中...';
    deletingDiv.appendChild(deletingSpan);
    container.appendChild(deletingDiv);

    try {
        const response = await fetch(`/api/characters/voices/${encodeURIComponent(voiceId)}`, {
            method: 'DELETE',
            headers: { 'Content-Type': 'application/json' }
        });

        const { data: parsed, nonJson, text } = await safeReadResponse(response);
        if (!response.ok && !parsed) {
            // 后端/网关返回了 HTML（如 404/502），抛出可读错误
            throw new Error(buildNonJsonError(response, text));
        }
        if (nonJson) {
            throw new Error(buildNonJsonError(response, text));
        }
        const data = parsed || {};

        if (response.ok && data.success) {
            const session = activeVoicePreviewSessions.get(String(voiceId));
            if (session) finishVoicePreviewSession(session);
            // 删除本地缓存的预览音频
            localStorage.removeItem(`voice_preview_${voiceId}`);
            
            // 删除成功，刷新列表
            await loadVoices();
            // 显示成功消息
            const resultDiv = document.getElementById('result');
            if (resultDiv) {
                resultDiv.textContent = window.t
                    ? window.t('voice.deleteSuccess', { name: voiceName })
                    : `音色"${voiceName}"已成功删除`;
                resultDiv.className = 'result';
                // 3秒后清除消息
                setTimeout(() => {
                    resultDiv.textContent = '';
                }, 3000);
            }
        } else {
            // 删除失败，重新加载列表以恢复事件处理器
            const errorMsg = data.code === 'OPERATION_IN_PROGRESS'
                ? (window.t ? window.t('voice.remote.operationInProgress') : '音色操作尚未完成，请先刷新状态')
                : data.error || (window.t ? window.t('voice.deleteFailed') : '删除失败');
            alert(errorMsg);
            await loadVoices();
        }
    } catch (error) {
        console.error('删除音色失败:', error);
        const errorMsg = window.t
            ? window.t('voice.deleteError', { error: error.message })
            : `删除失败: ${error.message}`;
        alert(errorMsg);
        // 重新加载列表以恢复事件处理器
        await loadVoices();
    } finally {
        if (refreshBtn) refreshBtn.disabled = false;
    }
}

function setDoubaoGuideLinkStatus(message, href) {
    const statusEl = document.getElementById('doubaoGuideLinkStatus');
    if (!statusEl) return;
    const textEl = statusEl.querySelector('.doubao-guide-link-status-text');
    const urlEl = statusEl.querySelector('.doubao-guide-link-url');
    if (!message) {
        if (textEl) textEl.textContent = '';
        if (urlEl) urlEl.textContent = '';
        statusEl.hidden = true;
        return;
    }
    if (textEl) textEl.textContent = message;
    if (urlEl) urlEl.textContent = href || '';
    statusEl.hidden = false;
}

function openDoubaoGuideModal(triggerBtn) {
    const dialog = document.getElementById('doubaoGuideModal');
    if (!dialog) return;
    dialog._openEpoch = (dialog._openEpoch || 0) + 1;
    dialog._closingWithFlashEpoch = null;
    dialog._returnFocus = triggerBtn || document.activeElement;
    setDoubaoGuideLinkStatus('', '');
    const confirmBtn = document.getElementById('doubaoGuideConfirm');
    if (confirmBtn && typeof confirmBtn.removeAttribute === 'function') {
        confirmBtn.removeAttribute('aria-disabled');
    }
    if (!dialog._backdropBound) {
        dialog._backdropBound = true;
        dialog.addEventListener('click', (event) => {
            if (event.target === dialog) closeDoubaoGuideModal();
        });
        dialog.addEventListener('close', () => {
            dialog._openEpoch = (dialog._openEpoch || 0) + 1;
            dialog._closingWithFlashEpoch = null;
            const btn = document.getElementById('doubaoGuideConfirm');
            if (btn && typeof btn.removeAttribute === 'function') {
                btn.removeAttribute('aria-disabled');
            }
            const target = dialog._returnFocus;
            if (target && target.isConnected && typeof target.focus === 'function') {
                target.focus({ preventScroll: true });
            }
        });
    }
    if (window.NekoUI && typeof window.NekoUI.highlightActionRefs === 'function') {
        window.NekoUI.highlightActionRefs(dialog);
    }
    if (typeof dialog.showModal === 'function' && !dialog.open) {
        dialog.showModal();
    } else {
        dialog.setAttribute('open', '');
    }
}

async function closeDoubaoGuideModal(triggerBtn) {
    const dialog = document.getElementById('doubaoGuideModal');
    if (!dialog) return;
    const openEpoch = dialog._openEpoch || 0;
    if (triggerBtn && window.NekoUI && typeof window.NekoUI.waitFlash === 'function') {
        if (dialog._closingWithFlashEpoch === openEpoch) return;
        dialog._closingWithFlashEpoch = openEpoch;
        if (typeof triggerBtn.setAttribute === 'function') {
            triggerBtn.setAttribute('aria-disabled', 'true');
        }
        try {
            await window.NekoUI.waitFlash(triggerBtn);
        } finally {
            if (dialog._closingWithFlashEpoch === openEpoch) {
                dialog._closingWithFlashEpoch = null;
                if (typeof triggerBtn.removeAttribute === 'function') {
                    triggerBtn.removeAttribute('aria-disabled');
                }
            }
        }
        if ((dialog._openEpoch || 0) !== openEpoch) return;
    }
    if (typeof dialog.close === 'function' && dialog.open) {
        dialog.close();
    } else if (typeof dialog.removeAttribute === 'function') {
        dialog.removeAttribute('open');
        dialog._openEpoch = (dialog._openEpoch || 0) + 1;
        dialog._closingWithFlashEpoch = null;
    }
}

function openDoubaoConsoleLink(event, link) {
    const href = link && link.href ? link.href : 'https://console.volcengine.com/speech';
    const shell = window.electronShell;
    if (shell && typeof shell.openExternal === 'function') {
        if (event) event.preventDefault();
        const dialog = document.getElementById('doubaoGuideModal');
        const openEpoch = dialog ? (dialog._openEpoch || 0) : 0;
        setDoubaoGuideLinkStatus('', '');
        (async () => {
            let opened = false;
            try {
                const result = await shell.openExternal(href);
                opened = !(result && result.success === false);
            } catch (error) {
                console.warn('Failed to open Doubao console via electronShell:', error);
                opened = false;
            }
            if (opened) return;
            if (dialog && (dialog._openEpoch || 0) !== openEpoch) return;
            const message = window.t
                ? window.t('api.openExternalLinkFailed')
                : '无法在系统浏览器中打开链接。';
            setDoubaoGuideLinkStatus(message, href);
        })();
        return false;
    }
    return true;
}

// 页面加载时自动加载音色列表
(async function initVoiceList() {
    // 等待 i18n 初始化完成
    const waitForI18n = () => {
        if (window.i18n && window.i18n.isInitialized && typeof window.t === 'function') {
            // 确保页面文本已更新
            if (typeof window.updatePageTexts === 'function') {
                window.updatePageTexts();
            }
            if (window.NekoUI && typeof window.NekoUI.highlightActionRefs === 'function') {
                window.NekoUI.highlightActionRefs(document);
            }
            // 等待页面完全加载后再加载音色列表
            setTimeout(loadVoices, 500);
        } else {
            // 继续等待
            setTimeout(waitForI18n, 100);
        }
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', waitForI18n);
    } else {
        waitForI18n();
    }
})();
