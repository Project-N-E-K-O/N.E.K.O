/**
 * i18next 初始化文件
 * 使用成熟的 i18next 库管理本地化文本
 * 优先使用 Steam 客户端语言设置，其次是浏览器设置
 * 包含本地文件加载、检查和容错机制
 * 
 * 使用方式：
 * 在 HTML 的 <head> 中引入：
 * <script src="/static/i18n-i18next.js"></script>
 * 
 * 此脚本会自动：
 * 1. 加载本地 i18next 库（从 /static/libs/）
 * 2. 检查依赖加载状态
 * 3. 处理加载失败容错（重新加载或降级方案）
 * 4. 从配置覆盖 / Steam API 获取语言设置
 * 5. 初始化 i18next
 */

(function () {
    'use strict';

    // 如果已经初始化过，直接返回
    if (window.i18nInitialized) {
        return;
    }
    window.i18nInitialized = true;

    // The classic Ogg Opus bundle exports its decoder, but also writes its
    // private factory to a top-level "var t". Restore the translator before
    // page startup can call that factory for a chat status message. When no
    // translation has loaded yet, leave t unset for the app's normal fallback.
    let pageTranslator = window.t;
    function restoreTranslator(event) {
        const script = event.target;
        if (script?.tagName === 'SCRIPT'
            && script.getAttribute('src')?.split('?')[0] === '/static/libs/ogg-opus-decoder.min.js') {
            window.t = pageTranslator;
        }
    }
    // Resource loads reach document in capture, not window. All three hosts
    // include the decoder as a parser-blocking script before DOMContentLoaded.
    document.addEventListener?.('load', restoreTranslator, true);
    document.addEventListener?.('DOMContentLoaded', () => {
        document.removeEventListener?.('load', restoreTranslator, true);
    }, { once: true });

    // 支持的语言列表
    const SUPPORTED_LANGUAGES = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt'];

    // locale 资源版本（用于 cache-busting，避免客户端长期缓存旧语言包导致新增 key 不生效）
    const LOCALE_VERSION = '2026-12-23-theater-cast-model-write-confirmation-merge';
    function initDecorativeImageDragGuard() {
        const markImage = (img) => {
            if (!(img instanceof HTMLImageElement)) return;
            img.draggable = false;
            img.setAttribute('draggable', 'false');
        };

        const markImages = (root = document) => {
            if (root instanceof HTMLImageElement) {
                markImage(root);
                return;
            }
            if (!root.querySelectorAll) return;
            root.querySelectorAll('img').forEach(markImage);
        };

        const start = () => {
            markImages(document);

            document.addEventListener('dragstart', (event) => {
                const target = event.target;
                if (target instanceof HTMLImageElement) {
                    event.preventDefault();
                }
            }, true);

            const observer = new MutationObserver((mutations) => {
                mutations.forEach((mutation) => {
                    mutation.addedNodes.forEach((node) => {
                        if (node instanceof Element) {
                            markImages(node);
                        }
                    });
                });
            });
            observer.observe(document.documentElement, { childList: true, subtree: true });
        };

        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', start, { once: true });
        } else {
            start();
        }
    }

    initDecorativeImageDragGuard();

    function getLanguageFromQuery() {
        try {
            const params = new URLSearchParams(window.location.search || '');
            const queryLanguage = normalizeSupportedLanguageCode(params.get('ui_lang') || params.get('lang'));
            if (queryLanguage) {
                return queryLanguage;
            }
        } catch (error) {
            console.warn('[i18n] 解析 URL 语言参数失败:', error);
        }
        return '';
    }

    function normalizeSupportedLanguageCode(rawLanguage) {
        const value = String(rawLanguage || '').trim();
        if (!value) {
            return '';
        }
        if (SUPPORTED_LANGUAGES.includes(value)) {
            return value;
        }
        const lower = value.toLowerCase();
        const langCode = lower.split('-')[0];
        if (langCode === 'en') return 'en';
        if (langCode === 'ja') return 'ja';
        if (langCode === 'ko') return 'ko';
        if (langCode === 'ru') return 'ru';
        if (langCode === 'es') return 'es';
        if (langCode === 'pt') return 'pt';
        if (langCode === 'zh') {
            if (/(tw|hk|hant)/i.test(value)) {
                return 'zh-TW';
            }
            return 'zh-CN';
        }
        return '';
    }

    const CONVERSATION_LANGUAGE_STORAGE_PREFIX = 'nekoConversationLanguage:';
    const CONVERSATION_LANGUAGE_UNTRUSTED_STORAGE_PREFIX = 'nekoConversationLanguageUntrusted:';
    const conversationLanguageMemory = new Map();
    const conversationLanguageUntrustedMemory = new Set();
    const conversationLanguageRevisionByStorageKey = new Map();
    let conversationLanguageRevisionClock = 0;
    let conversationLanguageClearAllRevision = 0;
    const NATIVE_LANGUAGE_OPTIONS = Object.freeze([
        Object.freeze({ code: 'zh-CN', label: '简体中文' }),
        Object.freeze({ code: 'zh-TW', label: '繁體中文' }),
        Object.freeze({ code: 'en', label: 'English' }),
        Object.freeze({ code: 'ja', label: '日本語' }),
        Object.freeze({ code: 'ko', label: '한국어' }),
        Object.freeze({ code: 'ru', label: 'Русский' }),
        Object.freeze({ code: 'es', label: 'Español' }),
        Object.freeze({ code: 'pt', label: 'Português' })
    ]);

    function resolveConversationLanguageCharacterName(characterName) {
        const explicit = String(characterName || '').trim();
        if (explicit) return explicit;
        try {
            return String(
                (window.lanlan_config && window.lanlan_config.lanlan_name)
                || (window.appState && window.appState.lanlan_name)
                || window._currentCatgirl
                || window.currentCatgirl
                || ''
            ).trim();
        } catch (_) {
            return '';
        }
    }

    function conversationLanguageStorageKey(characterName) {
        const name = resolveConversationLanguageCharacterName(characterName);
        return name ? CONVERSATION_LANGUAGE_STORAGE_PREFIX + encodeURIComponent(name) : '';
    }

    function conversationLanguageUntrustedStorageKey(characterName) {
        const name = resolveConversationLanguageCharacterName(characterName);
        return name ? CONVERSATION_LANGUAGE_UNTRUSTED_STORAGE_PREFIX + encodeURIComponent(name) : '';
    }

    function bumpConversationLanguagePreferenceRevisionByStorageKey(storageKey) {
        if (!storageKey) return conversationLanguageClearAllRevision;
        const revision = ++conversationLanguageRevisionClock;
        conversationLanguageRevisionByStorageKey.set(storageKey, revision);
        return revision;
    }

    function getConversationLanguagePreferenceRevision(characterName) {
        const storageKey = conversationLanguageStorageKey(characterName);
        if (!storageKey) return conversationLanguageClearAllRevision;
        return Math.max(
            conversationLanguageClearAllRevision,
            conversationLanguageRevisionByStorageKey.get(storageKey) || 0
        );
    }

    function getCachedConversationLanguagePreference(characterName) {
        const storageKey = conversationLanguageStorageKey(characterName);
        if (!storageKey) return '';
        try {
            const stored = localStorage.getItem(storageKey);
            const normalizedStored = normalizeSupportedLanguageCode(stored);
            if (normalizedStored) {
                conversationLanguageMemory.set(storageKey, normalizedStored);
                return normalizedStored;
            }
        } catch (_) { /* fall back to the live per-page preference below */ }
        return normalizeSupportedLanguageCode(conversationLanguageMemory.get(storageKey));
    }

    function isConversationLanguagePreferenceUntrusted(characterName) {
        const untrustedKey = conversationLanguageUntrustedStorageKey(characterName);
        if (!untrustedKey) return false;
        try {
            if (localStorage.getItem(untrustedKey) === '1') return true;
        } catch (_) { /* use the in-page marker when storage is unavailable */ }
        return conversationLanguageUntrustedMemory.has(untrustedKey);
    }

    // Standalone mini-game pages do not load the main websocket bundle, so
    // keep their per-page fallback caches coherent here. A missing durable key
    // cannot invalidate memory inside the getter itself: browsers may allow
    // reads while rejecting writes, and that in-page choice must remain usable
    // until an explicit cross-document storage event arrives.
    if (typeof window.addEventListener === 'function') {
        window.addEventListener('storage', function (event) {
            if (event && event.key === null) {
                conversationLanguageMemory.clear();
                conversationLanguageUntrustedMemory.clear();
                conversationLanguageRevisionByStorageKey.clear();
                conversationLanguageClearAllRevision = ++conversationLanguageRevisionClock;
                return;
            }
            const key = String(event && event.key || '');
            if (key.startsWith(CONVERSATION_LANGUAGE_STORAGE_PREFIX)) {
                const language = normalizeSupportedLanguageCode(event && event.newValue);
                if (language) conversationLanguageMemory.set(key, language);
                else conversationLanguageMemory.delete(key);
                bumpConversationLanguagePreferenceRevisionByStorageKey(key);
                return;
            }
            if (key.startsWith(CONVERSATION_LANGUAGE_UNTRUSTED_STORAGE_PREFIX)) {
                if (event && event.newValue === '1') {
                    conversationLanguageUntrustedMemory.add(key);
                } else {
                    conversationLanguageUntrustedMemory.delete(key);
                }
            }
        });
    }

    window.NEKO_NATIVE_LANGUAGE_OPTIONS = NATIVE_LANGUAGE_OPTIONS;
    window.getCachedConversationLanguagePreference = getCachedConversationLanguagePreference;
    window.getConversationLanguagePreferenceRevision = getConversationLanguagePreferenceRevision;
    window.getExplicitConversationLanguagePreference = function (characterName) {
        const cachedLanguage = getCachedConversationLanguagePreference(characterName);
        if (!cachedLanguage || isConversationLanguagePreferenceUntrusted(characterName)) return '';
        return cachedLanguage;
    };
    window.getConversationLanguagePreference = function (characterName) {
        const explicitLanguage = window.getExplicitConversationLanguagePreference(characterName);
        if (explicitLanguage) return explicitLanguage;

        // A failed server hydration can keep the last local value for rendering,
        // but the untrusted marker prevents consumers from treating it as durable.
        const cachedLanguage = getCachedConversationLanguagePreference(characterName);
        if (cachedLanguage) return cachedLanguage;

        const liveUiLanguage = normalizeSupportedLanguageCode(
            (window.i18next && window.i18next.language)
            || (window.i18n && window.i18n.language)
            || ''
        );
        return liveUiLanguage || getBrowserLanguage();
    };
    window.markConversationLanguagePreferenceUntrusted = function (characterName) {
        const untrustedKey = conversationLanguageUntrustedStorageKey(characterName);
        if (!untrustedKey) return false;
        try {
            localStorage.setItem(untrustedKey, '1');
            conversationLanguageUntrustedMemory.delete(untrustedKey);
        } catch (_) {
            conversationLanguageUntrustedMemory.add(untrustedKey);
        }
        return true;
    };
    window.setConversationLanguagePreference = function (language, characterName, options = {}) {
        const normalized = normalizeSupportedLanguageCode(language);
        if (!normalized) return false;
        const name = resolveConversationLanguageCharacterName(characterName);
        const storageKey = conversationLanguageStorageKey(name);
        const untrustedKey = conversationLanguageUntrustedStorageKey(name);
        if (!storageKey) return false;
        conversationLanguageMemory.set(storageKey, normalized);
        conversationLanguageUntrustedMemory.delete(untrustedKey);
        bumpConversationLanguagePreferenceRevisionByStorageKey(storageKey);
        let persisted = false;
        try {
            localStorage.setItem(storageKey, normalized);
            persisted = true;
        } catch (_) { /* keep the live event usable without storage */ }
        if (persisted) {
            try {
                localStorage.removeItem(untrustedKey);
            } catch (_) { /* the in-page trusted state is still updated */ }
        }
        if (options.dispatch !== false) {
            window.dispatchEvent(new CustomEvent('neko:conversation-language-changed', {
                detail: {
                    language: normalized,
                    character_name: name,
                    source: options.source || 'local'
                }
            }));
        }
        return true;
    };
    window.clearConversationLanguagePreference = function (characterName, options = {}) {
        const name = resolveConversationLanguageCharacterName(characterName);
        const storageKey = conversationLanguageStorageKey(name);
        const untrustedKey = conversationLanguageUntrustedStorageKey(name);
        if (!storageKey) return false;
        conversationLanguageMemory.delete(storageKey);
        conversationLanguageUntrustedMemory.delete(untrustedKey);
        bumpConversationLanguagePreferenceRevisionByStorageKey(storageKey);
        try {
            localStorage.removeItem(storageKey);
        } catch (_) { /* the in-memory cache is still invalidated */ }
        try {
            localStorage.removeItem(untrustedKey);
        } catch (_) { /* the in-page marker is still invalidated */ }
        if (options.dispatch !== false) {
            window.dispatchEvent(new CustomEvent('neko:conversation-language-cleared', {
                detail: {
                    character_name: name,
                    source: options.source || 'local'
                }
            }));
        }
        return true;
    };

    // 获取浏览器语言（同步，作为 fallback）
    function getBrowserLanguage() {
        const queryLanguage = getLanguageFromQuery();
        if (queryLanguage) {
            return queryLanguage;
        }

        // 1. 检查 localStorage
        let savedLanguage = '';
        try {
            savedLanguage = localStorage.getItem('i18nextLng') || '';
        } catch (_) { /* continue with the browser locale */ }
        if (savedLanguage && SUPPORTED_LANGUAGES.includes(savedLanguage)) {
            return savedLanguage;
        }

        // 2. 检查浏览器语言设置
        const browserLanguage = navigator.language || navigator.userLanguage;
        if (browserLanguage) {
            const normalized = normalizeSupportedLanguageCode(browserLanguage);
            if (normalized) {
                return normalized;
            }
        }

        // 3. 默认返回中文
        return 'zh-CN';
    }

    // 从后端获取语言设置（异步）：同一请求携带手工 UI 覆盖和 Steam 语言
    async function getServerLanguagePreferences() {
        try {
            const response = await fetch('/api/config/steam_language', {
                method: 'GET',
                headers: { 'Content-Type': 'application/json' },
                cache: 'no-store',
                // 设置超时，避免阻塞太久
                signal: AbortSignal.timeout(2000)
            });

            if (!response.ok) {
                console.log('[i18n] Steam 语言 API 响应异常:', response.status);
                return { uiLanguage: null, steamLanguage: null };
            }

            const data = await response.json();
            console.log('[i18n] Steam API 返回语言设置:', data);

            const uiLanguage = normalizeSupportedLanguageCode(data && data.uiLanguage);
            if (uiLanguage) {
                console.log('[i18n] 使用 uiLanguage 覆盖语言:', uiLanguage);
            }

            let steamLanguage = null;
            if (data.success && data.i18n_language && SUPPORTED_LANGUAGES.includes(data.i18n_language)) {
                steamLanguage = data.i18n_language;
            }

            if (!steamLanguage) {
                console.log('[i18n] Steam 语言 API 返回无效数据，回退到浏览器设置');
            }
            return { uiLanguage, steamLanguage };
        } catch (error) {
            // 可能是超时或网络错误，静默处理
            console.log('[i18n] 无法从 Steam 获取语言设置，使用浏览器设置:', error.message);
            return { uiLanguage: null, steamLanguage: null };
        }
    }

    // 服务端 uiLanguage 强制覆盖；生效时本窗口不跟随其他窗口写入的 i18nextLng。
    let serverUiLanguageOverride = null;
    let pendingInterfaceLanguage = '';

    // 获取初始语言：uiLanguage 强制覆盖 > URL 参数 > Steam 设置 > localStorage / 浏览器设置 > 默认中文
    async function getInitialLanguage() {
        const serverLanguages = await getServerLanguagePreferences();
        serverUiLanguageOverride = serverLanguages.uiLanguage || null;
        // A desktop selection made during this request is newer than the startup snapshot.
        if (pendingInterfaceLanguage) return pendingInterfaceLanguage;
        if (serverLanguages.uiLanguage) {
            return serverLanguages.uiLanguage;
        }

        const queryLanguage = getLanguageFromQuery();
        if (queryLanguage) {
            localStorage.setItem('i18nextLng', queryLanguage);
            return queryLanguage;
        }

        // 1. 尝试从 Steam API 获取语言
        if (serverLanguages.steamLanguage) {
            // 保存到 localStorage，下次可以直接使用
            localStorage.setItem('i18nextLng', serverLanguages.steamLanguage);
            return serverLanguages.steamLanguage;
        }

        // 2. 回退到浏览器语言
        return getBrowserLanguage();
    }

    // 先使用同步方式获取初始语言（用于快速显示）
    let INITIAL_LANGUAGE = getBrowserLanguage();

    // i18next 只能初始化一次：再 init 一次会换掉资源仓库，正在加载的资源写进旧仓库，
    // 页面会一直停在回退状态。initI18next / initI18nextWithoutBackend 进来先占位。
    let i18nInitStarted = false;
    function claimI18nInit(source) {
        if (i18nInitStarted) {
            console.warn('[i18n] 初始化已经开始，忽略重复调用:', source);
            return false;
        }
        i18nInitStarted = true;
        return true;
    }

    // 是否已到终态：正常函数已导出（exportNormalFunctions），或已导出最终回退。
    // 10 秒安全网的临时回退不算终态；30 秒最终期限只在还没到终态时生效。
    let i18nInitSettled = false;
    let initialLocaleNoticePending = false;

    function releaseInitialLocaleNotice() {
        if (!initialLocaleNoticePending) return;
        initialLocaleNoticePending = false;
        window.dispatchEvent(new CustomEvent('localechange'));
    }

    function applyInterfaceLanguage(language, duringInit = false) {
        const failed = () => {
            console.warn('[i18n] Failed to apply the desktop interface language');
            // First-read consumers (e.g. toast windows) still need a ready signal.
            if (duringInit) releaseInitialLocaleNotice();
        };
        try {
            Promise.resolve(window.changeLanguage(language)).catch(failed);
        } catch (_) {
            failed();
        }
    }

    // A game pre-opened as about:blank keeps its native opener and has no
    // preload, even after navigation. Listen only to this same-origin opener.
    // The relay contains no character names and never feeds back into IPC.
    const OPENER_LANGUAGE_EVENT = 'neko:opener-interface-language';

    function canUseDesktopLanguage(target) {
        return target && !target.closed && target.top === target
            && (target.location.protocol === 'https:' || target.location.protocol === 'http:')
            && target.location.origin === window.location.origin
            && !/^\/feed(?:\/|$)/.test(target.location.pathname);
    }

    function hasLanguageBridge(target) {
        return target.dispatchEvent(new target.CustomEvent('neko:has-interface-language-bridge', {
            cancelable: true
        })) === false;
    }

    function followDesktopOpener() {
        const opener = window.opener;
        if (!opener) return;
        let listening = false;

        function canFollow() {
            try {
                return window.opener === opener && canUseDesktopLanguage(window)
                    && canUseDesktopLanguage(opener) && !hasLanguageBridge(window) && hasLanguageBridge(opener);
            } catch (_) { return false; } // The opener may have navigated away.
        }

        function onLanguage(event) {
            const language = event.detail;
            if (!SUPPORTED_LANGUAGES.includes(language) || !canFollow()) return;
            if (language === (pendingInterfaceLanguage || _latestRequestedLanguage || window.i18n?.language)) return;
            receiveInterfaceLanguage(language);
        }

        function attach() {
            if (listening || !canFollow()) return;
            opener.addEventListener(OPENER_LANGUAGE_EVENT, onLanguage);
            listening = true;
        }

        attach();
        if (!listening) return;
        window.addEventListener('pagehide', () => {
            try { opener.removeEventListener(OPENER_LANGUAGE_EVENT, onLanguage); } catch (_) { /* navigated */ }
            listening = false;
        });
        window.addEventListener('pageshow', attach);
    }

    function onInterfaceLanguage(event) {
        if (/^\/feed(?:\/|$)/.test(window.location.pathname)) return;
        // Isolated preload worlds can pass plain strings across the DOM boundary.
        if (!event.cancelable || event.defaultPrevented || typeof event.detail !== 'string') return;
        let payload;
        try {
            payload = JSON.parse(event.detail);
        } catch (_) {
            return;
        }
        if (!payload || typeof payload !== 'object' || Array.isArray(payload)
            || !SUPPORTED_LANGUAGES.includes(payload.language)
            || (payload.characterName != null && typeof payload.characterName !== 'string')
            || Object.keys(payload).some(key => key !== 'language' && key !== 'characterName')) return;

        // Ack ownership synchronously so preload never invokes a second fallback.
        event.preventDefault();
        const { language } = payload;
        const name = payload.characterName?.trim();
        try { localStorage.setItem('i18nextLng', language); } catch (_) { /* storage may be disabled */ }
        if (name) {
            try {
                window.setConversationLanguagePreference(language, name, { source: 'interface-language' });
            } catch (_) {
                console.warn('[i18n] Failed to update the character language preference');
            }
        }
        if (canUseDesktopLanguage(window) && hasLanguageBridge(window)) {
            window.dispatchEvent(new CustomEvent(OPENER_LANGUAGE_EVENT, { detail: language }));
        }
        receiveInterfaceLanguage(language);
    }

    function receiveInterfaceLanguage(language) {
        if (typeof window.changeLanguage === 'function') {
            applyInterfaceLanguage(language);
            return;
        }

        // Do not call the raw library until it has a resource store. Keep only the
        // latest UI request, while each character preference above is independent.
        pendingInterfaceLanguage = language;
        INITIAL_LANGUAGE = language;
        if (i18nInitSettled && window.i18n?.isInitialized === false) {
            window.i18n.language = language;
            document.documentElement.lang = language;
            window.dispatchEvent(new CustomEvent('localechange', {
                detail: { language, source: 'interface-language' }
            }));
        }
    }

    function notifyInitialLanguageReady() {
        const language = pendingInterfaceLanguage;
        pendingInterfaceLanguage = '';
        if (language && language !== i18next.language) {
            // languageChanged publishes localechange once the new strings are ready.
            initialLocaleNoticePending = true;
            applyInterfaceLanguage(language, true);
        } else {
            window.dispatchEvent(new CustomEvent('localechange'));
        }
    }

    if (typeof window.addEventListener === 'function') {
        window.addEventListener('neko:interface-language', onInterfaceLanguage);
        followDesktopOpener();
    }

    // ==================== CDN 动态加载 ====================

    /**
     * 动态加载脚本
     */
    function loadScript(src, onLoad, onError) {
        // 检查是否已经存在 script 标签
        const existingScript = document.querySelector(`script[src="${src}"]`);
        if (existingScript) {
            // 注意：不立即调用 onLoad，因为之前的加载可能失败
            // 实际的可用性由下游的依赖检查（checkDependencies）来验证
            console.log(`[i18n] Script tag for ${src} already exists, skipping duplicate load`);
            console.log(`[i18n] Note: Actual availability will be checked by checkDependencies`);
            return;
        }

        const script = document.createElement('script');
        script.src = src;
        script.onload = onLoad || function () { };
        script.onerror = onError || function () {
            console.error(`[i18n] 加载脚本失败: ${src}`);
        };
        document.head.appendChild(script);
    }

    // 加载 i18next 核心库（使用本地文件）
    loadScript(
        '/static/libs/i18next.min.js',
        null,
        function () {
            console.error('[i18n] 加载 i18next 失败');
        }
    );

    // 加载 i18next HTTP Backend（使用本地文件）
    loadScript(
        '/static/libs/i18nextHttpBackend.min.js',
        null,
        function () {
            console.error('[i18n] 加载 i18nextHttpBackend 失败');
        }
    );

    // ==================== CDN 加载检查和容错机制 ====================

    /**
     * 检查 CDN 依赖并初始化 i18next
     */
    function checkDependenciesAndInit() {
        const i18nextLoaded = typeof i18next !== 'undefined';
        const backendLoaded = typeof i18nextHttpBackend !== 'undefined';

        if (i18nextLoaded && backendLoaded) {
            console.log('[i18n] ✅ 所有依赖库已加载');
            // 依赖已加载，直接初始化
            initI18next();
        } else {
            // 依赖未加载，尝试重新加载本地文件或使用降级方案
            console.error('[i18n] ⚠️ 依赖库未完全加载，尝试重新加载本地文件...');

            // 如果 i18nextHttpBackend 未加载，尝试重新加载本地文件
            if (!backendLoaded) {
                loadScript(
                    '/static/libs/i18nextHttpBackend.min.js',
                    function () {
                        console.log('[i18n] ✅ 本地文件加载成功');
                        // 再次检查并初始化
                        setTimeout(() => {
                            if (typeof i18nextHttpBackend !== 'undefined') {
                                initI18next();
                            } else {
                                initI18nextWithoutBackend();
                            }
                        }, 100);
                    },
                    function () {
                        console.error('[i18n] ❌ 本地文件加载失败，使用降级方案');
                        initI18nextWithoutBackend();
                    }
                );
            } else if (!i18nextLoaded) {
                // i18next 未加载，无法继续
                console.error('[i18n] ❌ i18next 核心库未加载，无法初始化');
                exportFallbackFunctions();
            } else {
                // 其他情况，使用降级方案
                initI18nextWithoutBackend();
            }
        }
    }

    /**
     * 等待依赖加载并初始化
     */
    function waitForDependenciesAndInit() {
        let checkCount = 0;
        const maxChecks = 50; // 最多检查 5 秒

        function checkDependencies() {
            checkCount++;

            const i18nextLoaded = typeof i18next !== 'undefined';
            const backendLoaded = typeof i18nextHttpBackend !== 'undefined';

            if (i18nextLoaded && backendLoaded) {
                console.log('[i18n] ✅ 所有依赖库已加载');
                initI18next();
            } else if (checkCount < maxChecks) {
                // 继续等待
                setTimeout(checkDependencies, 100);
            } else {
                // 超时，使用容错机制
                checkDependenciesAndInit();
            }
        }

        // 开始检查
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', checkDependencies);
        } else {
            checkDependencies();
        }

        // 安全网：10秒后强制初始化（即使依赖未加载）
        setTimeout(function () {
            if (typeof window.t === 'undefined' && i18nInitStarted) {
                // 初始化已经开始、只是还没完成（比如资源加载慢）：不能再 init 一次。
                // 第二次 init 会换掉 i18next 的资源仓库，第一次加载到的资源写进旧仓库，
                // 页面就一直停在回退状态。先给临时的回退函数（不派发 localechange），
                // 初始化完成后会被正常函数替换。
                console.warn('[i18n] ⚠️ 10秒后初始化仍未完成，先使用回退函数，继续等待');
                exportFallbackFunctions({ temporary: true });
                return;
            }
            if (typeof window.t === 'undefined') {
                const i18nextAvailable = typeof i18next !== 'undefined';
                const backendAvailable = typeof i18nextHttpBackend !== 'undefined';
                console.warn('[i18n] ⚠️ 10秒后仍未初始化，强制初始化', {
                    i18next: i18nextAvailable,
                    backend: backendAvailable
                });
                if (i18nextAvailable) {
                    if (backendAvailable) {
                        initI18next();
                    } else {
                        initI18nextWithoutBackend();
                    }
                } else {
                    exportFallbackFunctions();
                }
            }
        }, 10000);

        // 最终期限：30 秒后仍未到终态（比如翻译文件请求一直不返回，backend 没有超时），
        // 走最终回退并派发 localechange，让只等这一次信号的地方（toast.html 排队的提示等）
        // 不再无限等待。之后如果资源到了，finalizeInit 仍会换成正常函数。
        setTimeout(function () {
            if (i18nInitSettled) {
                // A desktop selection can still be waiting for a second resource
                // bundle. Unblock startup consumers without discarding working i18next.
                releaseInitialLocaleNotice();
                return;
            }
            console.error('[i18n] Initialization did not finish within 30s, using fallback functions');
            exportFallbackFunctions();
        }, 30000);
    }

    // 诊断函数
    window.diagnoseI18n = function () {
        console.log('=== i18next 诊断信息 ===');
        console.log('1. i18next 是否存在:', typeof i18next !== 'undefined');
        console.log('2. window.t 是否存在:', typeof window.t === 'function');
        console.log('3. window.i18n 是否存在:', typeof window.i18n !== 'undefined');

        if (typeof i18next !== 'undefined') {
            console.log('4. i18next.isInitialized:', i18next.isInitialized);
            console.log('5. 当前语言:', i18next.language);
            console.log('6. 支持的语言:', i18next.options?.supportedLngs);
            console.log('7. 已加载的资源:', Object.keys(i18next.store?.data || {}));

            // 检查资源内容
            const currentLang = i18next.language;
            const hasResource = i18next.hasResourceBundle(currentLang, 'translation');
            console.log('8. 资源是否存在:', hasResource);

            if (hasResource) {
                const resource = i18next.getResourceBundle(currentLang, 'translation');
                console.log('9. 资源键数量:', Object.keys(resource || {}).length);

                // 测试几个常见的翻译键
                const testKeys = ['app.title', 'voiceControl.startVoice', 'chat.title'];
                console.log('10. 测试翻译键:');
                testKeys.forEach(key => {
                    const value = resource?.[key] || (() => {
                        // 尝试嵌套访问
                        const parts = key.split('.');
                        let obj = resource;
                        for (const part of parts) {
                            if (obj && typeof obj === 'object') {
                                obj = obj[part];
                            } else {
                                obj = undefined;
                                break;
                            }
                        }
                        return obj;
                    })();
                    const translated = i18next.t(key);
                    console.log(`   "${key}": 资源中=${value !== undefined ? '存在' : '不存在'}, 翻译结果="${translated}"`);
                });
            } else {
                console.error('8. 资源不存在！');
            }
        } else {
            console.error('4. i18next 未加载！请检查 CDN 是否成功加载。');
        }

        // 检查页面上的 data-i18n 元素
        const elements = document.querySelectorAll('[data-i18n]');
        console.log(`11. 页面上的 data-i18n 元素数量: ${elements.length}`);
        if (elements.length > 0) {
            console.log('12. 前3个元素:');
            Array.from(elements).slice(0, 3).forEach((el, i) => {
                const key = el.getAttribute('data-i18n');
                const text = el.textContent;
                const translated = typeof window.t === 'function' ? window.t(key) : 'N/A';
                console.log(`   元素 ${i + 1}: key="${key}", text="${text}", 翻译="${translated}"`);
            });
        }

        console.log('=== 诊断完成 ===');
    };

    // 测试翻译函数
    window.testTranslation = function (key) {
        console.log(`测试翻译键: ${key}`);
        if (typeof window.t === 'function') {
            const result = window.t(key);
            console.log(`结果: ${result}`);
            return result;
        } else {
            console.error('window.t 函数不存在');
            return null;
        }
    };

    /**
     * 不使用 HTTP Backend，手动加载翻译文件
     */
    async function initI18nextWithoutBackend() {
        if (!claimI18nInit('initI18nextWithoutBackend')) return;
        return runI18nextInitWithoutBackend();
    }

    async function runI18nextInitWithoutBackend() {
        console.log('[i18n] 开始手动加载翻译文件...');

        if (typeof i18next === 'undefined') {
            console.error('[i18n] ❌ i18next 核心库未加载，无法初始化');
            exportFallbackFunctions();
            return;
        }

        try {
            // 并行执行：获取 Steam 语言设置 + 加载翻译文件
            const [steamLang, ...langResults] = await Promise.all([
                getInitialLanguage(),  // 异步获取语言（优先 Steam）
                ...SUPPORTED_LANGUAGES.map(async (lang) => {
                    try {
                        const response = await fetch(`/static/locales/${lang}.json?v=${encodeURIComponent(LOCALE_VERSION)}`);
                        if (response.ok) {
                            const translations = await response.json();
                            console.log(`[i18n] ✅ ${lang} 翻译文件加载成功`);
                            return { lang, translations };
                        } else {
                            console.warn(`[i18n] ⚠️ ${lang} 翻译文件不存在或加载失败: ${response.status}`);
                            return null;
                        }
                    } catch (error) {
                        console.warn(`[i18n] ⚠️ ${lang} 翻译文件加载出错:`, error);
                        return null;
                    }
                })
            ]);

            // 使用获取到的语言设置
            INITIAL_LANGUAGE = pendingInterfaceLanguage || steamLang;
            console.log(`[i18n] 使用语言: ${INITIAL_LANGUAGE}`);

            // 构建资源对象
            const resources = {};
            langResults.forEach(result => {
                if (result) {
                    resources[result.lang] = {
                        translation: result.translations
                    };
                }
            });

            // 确保至少有一个语言资源
            if (Object.keys(resources).length === 0) {
                throw new Error('没有可用的翻译文件');
            }

            // 初始化 i18next
            i18next.init({
                lng: INITIAL_LANGUAGE,
                fallbackLng: 'zh-CN', // 默认回退到中文
                supportedLngs: SUPPORTED_LANGUAGES,
                ns: ['translation'],
                defaultNS: 'translation',
                resources: resources,
                detection: {
                    order: [],
                    caches: []
                },
                interpolation: {
                    escapeValue: false
                },
                debug: false
            }, function (err, t) {
                if (err) {
                    console.error('[i18n] 初始化失败:', err);
                    exportFallbackFunctions();
                    return;
                }

                console.log('[i18n] ✅ 初始化成功（手动加载模式）');
                // 设置 HTML lang 属性，用于 CSS 语言特定样式
                document.documentElement.lang = i18next.language;
                exportNormalFunctions();
                updatePageTexts();
                notifyInitialLanguageReady();
            });
        } catch (error) {
            console.error('[i18n] 手动加载翻译文件失败:', error);
            exportFallbackFunctions();
        }
    }

    /**
     * 回退 t() 用的默认文案：第二个参数是字符串时就是它；是带 defaultValue 的对象时，
     * 按 i18next 的写法替换 {{name}}、{{ name }}、{{- name}}、{{a.b}}，找不到的变量原样保留。
     * 没有默认文案时返回 null。
     */
    function fallbackDefaultText(params) {
        if (typeof params === 'string') return params;
        if (!params || typeof params.defaultValue !== 'string') return null;
        return params.defaultValue.replace(/\{\{\s*-?\s*([\w.]+)\s*\}\}/g, function (match, name) {
            let value = params;
            for (const part of name.split('.')) {
                value = value === null || value === undefined ? undefined : value[part];
            }
            return value === null || value === undefined ? match : String(value);
        });
    }

    /**
     * 导出降级函数（当初始化失败时使用）
     *
     * temporary: true 只给 10 秒安全网用——初始化还在进行，只先让 window.t 有定义。
     * - 不动 window.i18n / updatePageTexts / updateLive2DDynamicTexts：初始化完成前它们
     *   本来就是未定义，调用方按未定义处理；而好几处只用 `if (window.i18n)` 判断就直接调
     *   window.i18n.on / .t（memory_browser.js、voice_clone.js、watch-together），换成没有
     *   方法的空对象会直接报错。
     * - 不派发 localechange：好几处等待方把第一次 localechange 当成「i18n 已到终态」，
     *   收到就不再刷新（static/app/app.js 拉更新日志的语言、toast.html、theme-studio），
     *   要等真正完成（finalizeInit）或真正失败（再调一次本函数）时的那一次。
     */
    function exportFallbackFunctions(options = {}) {
        const temporary = options.temporary === true;
        if (temporary) {
            console.warn('[i18n] Using temporary fallback functions while initialization is still running');
        } else {
            console.warn('[i18n] Using fallback functions due to initialization failure');
        }

        pageTranslator = window.t = function (key, params = {}) {
            // 回退时没有翻译资源：调用方给了默认文案就用默认文案，和 i18next.t 一样，
            // 第二个参数可以是字符串，也可以是带 defaultValue 的对象（支持 {{变量}}）。
            // 没给默认文案才返回 key。
            const defaultText = fallbackDefaultText(params);
            if (defaultText !== null) return defaultText;
            console.warn('[i18n] Fallback t() called with key:', key);
            return key;
        };

        if (temporary) return;
        i18nInitSettled = true;
        if (pendingInterfaceLanguage) document.documentElement.lang = pendingInterfaceLanguage;

        window.i18n = {
            isInitialized: false,
            language: INITIAL_LANGUAGE,
            store: { data: {} }
        };

        window.updatePageTexts = function () {
            console.warn('[i18n] Fallback updatePageTexts() called - no-op');
        };

        window.updateLive2DDynamicTexts = function () {
            console.warn('[i18n] Fallback updateLive2DDynamicTexts() called - no-op');
        };

        // 通知所有 localechange 监听者（与正常初始化路径一致）
        window.dispatchEvent(new CustomEvent('localechange'));
    }

    /**
     * 初始化 i18next（使用 HTTP Backend）
     */
    async function initI18next() {
        if (!claimI18nInit('initI18next')) return;

        if (typeof i18next === 'undefined') {
            console.error('[i18n] ❌ i18next 核心库未加载，无法初始化');
            exportFallbackFunctions();
            return;
        }

        if (typeof i18nextHttpBackend === 'undefined') {
            console.warn('[i18n] ⚠️ i18nextHttpBackend 未加载，使用手动加载方式');
            // 已经占过位，直接走内部实现，别被自己的占位挡住
            return runI18nextInitWithoutBackend();
        }

        try {
            // 获取语言设置（优先 Steam API）。放在 try 里：它会写 localStorage，存储被禁用时
            // 会抛错，不能让已经占位的初始化悄悄中断。
            const language = await getInitialLanguage();
            INITIAL_LANGUAGE = pendingInterfaceLanguage || language;

            // 初始化 i18next
            console.log('[i18n] 开始初始化 i18next...');

            i18next
                .use(i18nextHttpBackend)
                .init({
                    lng: INITIAL_LANGUAGE,
                    fallbackLng: 'zh-CN', // 默认回退到中文
                    supportedLngs: SUPPORTED_LANGUAGES,
                    ns: ['translation'],
                    defaultNS: 'translation',
                    backend: {
                        loadPath: `/static/locales/{{lng}}.json?v=${encodeURIComponent(LOCALE_VERSION)}`,
                        parse: function (data) {
                            try {
                                return JSON.parse(data);
                            } catch (e) {
                                console.error('[i18n] 解析翻译文件失败:', e);
                                throw e;
                            }
                        }
                    },
                    detection: {
                        order: [],
                        caches: []
                    },
                    interpolation: {
                        escapeValue: false
                    },
                    debug: false
                }, function (err, t) {
                    if (err) {
                        console.error('[i18n] Initialization failed:', err);
                        exportFallbackFunctions();
                        return;
                    }

                    console.log('[i18n] ✅ 初始化成功！');
                    console.log('[i18n] 当前语言:', i18next.language);

                    // 防止重复初始化的标志
                    let initialized = false;

                    // 统一的初始化完成函数，确保只执行一次
                    const finalizeInit = () => {
                        if (initialized) return;
                        initialized = true;
                        // 设置 HTML lang 属性，用于 CSS 语言特定样式
                        document.documentElement.lang = i18next.language;
                        exportNormalFunctions();
                        updatePageTexts();
                        notifyInitialLanguageReady();
                    };

                    // 确保资源已经加载
                    const checkResources = () => {
                        const lang = i18next.language;
                        if (i18next.hasResourceBundle(lang, 'translation')) {
                            finalizeInit();
                        } else {
                            // 如果资源还没加载，等待一下再试
                            setTimeout(() => {
                                if (i18next.hasResourceBundle(lang, 'translation')) {
                                    finalizeInit();
                                } else {
                                    // 只初始化一次时，回调在资源加载完（或出错）之后才触发，
                                    // 走到这里说明当前语言的资源确实不在 store 里。
                                    console.error('[i18n] 翻译资源加载失败，使用回退函数');
                                    exportFallbackFunctions();
                                }
                            }, 100);
                        }
                    };

                    // 监听资源加载完成事件
                    const loadedHandler = function (loaded) {
                        if (loaded && i18next.hasResourceBundle(i18next.language, 'translation')) {
                            finalizeInit();
                            // 移除事件监听器，防止内存泄漏
                            i18next.off('loaded', loadedHandler);
                        }
                    };
                    i18next.on('loaded', loadedHandler);

                    checkResources();
                });
        } catch (error) {
            console.error('[i18n] Fatal error during initialization:', error);
            exportFallbackFunctions();
        }
    }

    // ==================== 启动初始化流程 ====================

    // 等待依赖加载并初始化
    waitForDependenciesAndInit();

    /**
     * 解析 providerKey 并设置 provider 参数
     * @param {object} params - 翻译参数对象
     * @returns {object} 修改后的参数对象
     */
    function resolveProviderName(params) {
        if (!params || !params.providerKey) return params;

        try {
            const resources = i18next.getResourceBundle(i18next.language, 'translation');
            const providerNames = resources?.api?.providerNames || {};
            params.provider = providerNames[params.providerKey] || params.providerKey;
        } catch (error) {
            console.warn('[i18n] Failed to resolve providerKey:', error);
            params.provider = params.providerKey;
        }

        return params;
    }

    let _languageChangeInFlight = false;
    let _languageChangeTail = Promise.resolve();
    let _languageChangeRequestSeq = 0;
    let _latestRequestedLanguage = null;

    function enqueueLanguageChange(lng) {
        const reqSeq = ++_languageChangeRequestSeq;
        _latestRequestedLanguage = lng;
        const runCurrent = () => {
            if (reqSeq !== _languageChangeRequestSeq) {
                return Promise.resolve(i18next.t ? i18next.t.bind(i18next) : undefined);
            }
            let settleTail;
            const stepTail = new Promise((resolve) => { settleTail = resolve; });
            _languageChangeInFlight = true;
            _languageChangeTail = stepTail;
            let result;
            try {
                result = Promise.resolve(i18next.changeLanguage(lng));
            } catch (err) {
                result = Promise.reject(err);
            }
            return result.finally(() => {
                if (reqSeq === _languageChangeRequestSeq) {
                    _languageChangeInFlight = false;
                    _latestRequestedLanguage = null;
                }
                settleTail();
            });
        };
        if (!_languageChangeInFlight) {
            return runCurrent();
        }
        const next = _languageChangeTail.then(runCurrent, runCurrent);
        _languageChangeTail = next.catch(() => { });
        return next;
    }

    /**
     * 同源独立窗口（自定义道具编辑器）收不到主窗口派发的 localechange，只能靠
     * i18nextLng 的 storage 事件跟随主窗口语言。这是编辑器页面的显式选择：其他
     * 页面有自己的语言入口，启动时也会写 i18nextLng，若都跟随会被任意窗口带着
     * 切换语言；服务端 uiLanguage 覆盖生效时同样不跟随。
     */
    function followCrossWindowLanguage(event) {
        if (event.key !== 'i18nextLng' || !event.newValue) return;
        if (serverUiLanguageOverride) return;
        if (!document.body || !document.body.classList.contains('avatar-tool-editor-page')) return;
        const language = normalizeSupportedLanguageCode(event.newValue);
        if (!language) return;
        if (language === i18next.language
            && (_latestRequestedLanguage === null || _latestRequestedLanguage === language)) {
            return;
        }
        enqueueLanguageChange(language).catch((err) => {
            console.warn('[i18n] Failed to follow cross-window language:', err);
        });
    }

    /**
     * 导出正常函数（初始化成功后使用）
     */
    function exportNormalFunctions() {
        i18nInitSettled = true;
        // 导出翻译函数
        pageTranslator = window.t = function (key, params = {}) {
            if (!key) return '';

            // 处理 providerKey 参数（与现有代码兼容）
            resolveProviderName(params);

            return i18next.t(key, params);
        };

        // 导出 i18next 实例
        window.i18n = i18next;

        // 导出更新函数
        window.updatePageTexts = updatePageTexts;
        window.updateLive2DDynamicTexts = updateLive2DDynamicTexts;
        window.translateStatusMessage = translateStatusMessage;
        window.statusMessageKind = statusMessageKind;

        // 监听语言变化（用于更新文本）
        i18next.on('languageChanged', (lng) => {
            // 保存语言选择到 localStorage
            try { localStorage.setItem('i18nextLng', lng); } catch (_) { /* render even without storage */ }
            // 更新 HTML lang 属性，用于 CSS 语言特定样式
            document.documentElement.lang = lng;
            initialLocaleNoticePending = false;
            updatePageTexts();
            updateLive2DDynamicTexts();
            window.dispatchEvent(new CustomEvent('localechange'));
        });

        window.addEventListener('storage', followCrossWindowLanguage);

        // 导出语言切换函数
        window.changeLanguage = function (lng) {
            if (!SUPPORTED_LANGUAGES.includes(lng)) {
                console.warn(`[i18n] 不支持的语言: ${lng}，支持的语言: ${SUPPORTED_LANGUAGES.join(', ')}`);
                return Promise.reject(new Error(`不支持的语言: ${lng}`));
            }
            return enqueueLanguageChange(lng);
        };

        // 确保在 DOM 加载完成后更新文本
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', function () {
                updatePageTexts();
                updateLive2DDynamicTexts();
            });
        } else {
            updatePageTexts();
            updateLive2DDynamicTexts();
        }

        console.log('[i18n] Normal functions exported successfully');
    }

    /**
     * Write a plain-text translation into a [data-i18n] element.
     *
     * Assigning textContent drops every child element, so markup such as the
     * Steam Workshop agreement link would turn into plain text. When the
     * element has child elements and its own (direct) non-blank text node,
     * only that first text node is replaced and the children are kept.
     * Elements without children, or whose text lives only inside children,
     * keep the previous textContent behaviour. Only the first own text node
     * is translated, so markup must not split one key's sentence across
     * several text nodes. Keys used on elements with children must not have
     * an empty translation or one with <br>/<img> (the HTML branch rewrites
     * innerHTML) in any locale, or the children are lost again.
     */
    function setI18nPlainText(element, text) {
        if (element.children && element.children.length > 0) {
            const hasNonActionRefChild = Array.from(element.children).some(
                child => !(child.classList && child.classList.contains('nk-action-ref'))
            );
            if (!hasNonActionRefChild) {
                element.textContent = text;
                return;
            }
            const ownTextNode = Array.from(element.childNodes).find(node => (
                node.nodeType === 3 && node.nodeValue.trim() !== ''
            ));
            if (ownTextNode) {
                const original = ownTextNode.nodeValue;
                const leading = original.match(/^\s*/)[0];
                const trailing = original.slice(leading.length).match(/\s*$/)[0];
                ownTextNode.nodeValue = leading + text + trailing;
                return;
            }
        }
        element.textContent = text;
    }

    /**
     * 更新页面文本的函数
     */
    function updatePageTexts() {
        if (!i18next.isInitialized) {
            console.warn('[i18n] i18next not initialized yet, skipping updatePageTexts');
            return;
        }

        // 检查资源是否已加载
        if (!i18next.hasResourceBundle(i18next.language, 'translation')) {
            console.warn('[i18n] Translation resources not loaded yet, skipping updatePageTexts');
            return;
        }

        // 更新所有带有 data-i18n 属性的元素
        const elements = document.querySelectorAll('[data-i18n]');
        elements.forEach(element => {
            const key = element.getAttribute('data-i18n');
            let params = {};

            // 兼容两种参数属性：
            // - data-i18n-params: 当前规范
            // - data-i18n-options: 历史用法（例如创意工坊分页）
            const paramsAttr = element.hasAttribute('data-i18n-params')
                ? 'data-i18n-params'
                : (element.hasAttribute('data-i18n-options') ? 'data-i18n-options' : null);

            if (paramsAttr) {
                try {
                    params = JSON.parse(element.getAttribute(paramsAttr));
                } catch (e) {
                    console.warn(`[i18n] Failed to parse params for ${key}:`, e);
                }
            }

            // 处理 providerKey 参数
            resolveProviderName(params);

            const text = i18next.t(key, params);

            if (text === key) {
                // 只在开发模式下显示警告，避免控制台噪音
                if (i18next.options.debug) {
                    console.warn(`[i18n] Translation key not found: ${key}`);
                }
            }

            // 特殊处理 title 标签
            if (element.tagName === 'TITLE') {
                document.title = text;
                return;
            }

            // 如果元素有 data-text 属性，也更新它（用于 CSS attr() 显示）
            if (element.hasAttribute('data-text')) {
                element.setAttribute('data-text', text);
            }

            // 如果翻译文本包含 HTML 标签（如 <br>、<img> 等），使用 innerHTML，否则使用 textContent
            // data-i18n-plain：参数里带外来文字（文件名、报错原文）的元素，一律按纯文本写
            if (!element.hasAttribute('data-i18n-plain')
                && (text.includes('<br>') || text.includes('<BR>') || text.includes('<br/>') || text.includes('<img>') || text.includes('<IMG>') || text.includes('<img '))) {
                // 安全过滤：仅允许 <br> 和 <img> 标签，且 <img> 仅允许安全属性
                const tempDiv = document.createElement('div');
                tempDiv.innerHTML = text;
                
                // 递归清理节点
                const sanitize = (node) => {
                    const children = Array.from(node.childNodes);
                    children.forEach(child => {
                        if (child.nodeType === 1) { // Element node
                            const tagName = child.tagName.toUpperCase();
                            if (tagName !== 'BR' && tagName !== 'IMG') {
                                // 不允许的标签，替换为其文本内容
                                const textNode = document.createTextNode(child.textContent);
                                node.replaceChild(textNode, child);
                            } else if (tagName === 'IMG') {
                                // 检查属性
                                Array.from(child.attributes).forEach(attr => {
                                    const attrName = attr.name.toLowerCase();
                                    if (attrName === 'src') {
                                        // 验证协议，防止 javascript: 和 data: 等潜在危险协议
                                        // 使用正则匹配，处理可能存在的空白字符（如制表符、换行符等）
                                        const val = attr.value.trim().toLowerCase();
                                        const blockedProtocols = /^(javascript|data|vbscript|file):/i;
                                        if (blockedProtocols.test(val.replace(/[\x00-\x20\s]/g, ''))) {
                                            child.removeAttribute(attrName);
                                        }
                                    } else if (attrName !== 'alt' && attrName !== 'class') {
                                        // 仅允许 alt, class 属性 (移除 style 属性以防注入)
                                        child.removeAttribute(attrName);
                                    }
                                    // 移除所有事件处理器
                                    if (attrName.startsWith('on')) {
                                        child.removeAttribute(attrName);
                                    }
                                });
                            }
                            sanitize(child);
                        }
                    });
                };
                
                sanitize(tempDiv);
                element.innerHTML = tempDiv.innerHTML;
            } else {
                setI18nPlainText(element, text);
            }
        });

        // 更新所有带有 data-i18n-placeholder 属性的元素
        document.querySelectorAll('[data-i18n-placeholder]').forEach(element => {
            const key = element.getAttribute('data-i18n-placeholder');
            const text = i18next.t(key, {});
            if (text && text !== key) {
                element.placeholder = text;
            }
        });

        // 更新所有带有 data-i18n-title 属性的元素
        document.querySelectorAll('[data-i18n-title]').forEach(element => {
            const key = element.getAttribute('data-i18n-title');
            const text = i18next.t(key, {});
            if (text && text !== key) {
                element.title = text;
            }
        });

        // 更新所有带有 data-i18n-alt 属性的元素
        document.querySelectorAll('[data-i18n-alt]').forEach(element => {
            const key = element.getAttribute('data-i18n-alt');
            const text = i18next.t(key, {});
            if (text && text !== key) {
                element.alt = text;
            }
        });

        // 更新所有带有 data-i18n-aria 属性的元素
        document.querySelectorAll('[data-i18n-aria]').forEach(element => {
            const key = element.getAttribute('data-i18n-aria');
            const text = i18next.t(key, {});
            if (text && text !== key) {
                element.setAttribute('aria-label', text);
            }
        });

        // 译文替换会通过 textContent 清除既有 .nk-action-ref 子节点，更新完立即补回操作名高亮
        if (typeof window !== 'undefined' && window.NekoUI && typeof window.NekoUI.highlightActionRefs === 'function') {
            window.NekoUI.highlightActionRefs(document);
        }
    }

    /**
     * 更新 Live2D 动态文本
     */
    function updateLive2DDynamicTexts() {
        // 更新浮动按钮的标题（包括 .floating-btn, .live2d-floating-btn 和 .vrm-floating-btn）
        const buttons = document.querySelectorAll('.floating-btn, .live2d-floating-btn, .vrm-floating-btn');
        buttons.forEach(btn => {
            const titleKey = btn.getAttribute('data-i18n-title');
            if (titleKey) {
                btn.title = i18next.t(titleKey);
            }
        });

        // 更新设置菜单项
        const menuItems = document.querySelectorAll('[data-i18n-label]');
        menuItems.forEach(item => {
            const labelKey = item.getAttribute('data-i18n-label');
            if (labelKey) {
                const label = item.querySelector('label');
                if (label) {
                    label.textContent = i18next.t(labelKey);
                }
            }
        });

        // 更新动态创建的标签
        // _updateLabelText 是附加在父容器（toggleItem 或 menuItem）上的，不是直接在 [data-i18n] 元素上
        // 查找所有可能包含 _updateLabelText 的容器元素
        // 方法1：查找所有 live2d-popup, vrm-popup 和 shared-popup 内的直接子 div（toggleItem 和 menuItem）
        const popups = document.querySelectorAll('.live2d-popup, .vrm-popup, .shared-popup');
        popups.forEach(popup => {
            // 查找 popup 的直接子 div 元素
            Array.from(popup.children).forEach(child => {
                if (child.tagName === 'DIV' && child._updateLabelText && typeof child._updateLabelText === 'function') {
                    child._updateLabelText();
                }
            });
        });

        // 方法2：也检查是否有直接附加在元素上的 _updateLabelText（向后兼容）
        document.querySelectorAll('[data-i18n]').forEach(element => {
            if (element._updateLabelText && typeof element._updateLabelText === 'function') {
                element._updateLabelText();
            }
        });
    }

    /**
     * 判断一条状态消息是否属于「API Key 被拒绝」。
     *
     * translateStatusMessage 会对所有输入先调用本函数，结构化错误对象
     * （{code, details}）也包括在内：命中则直接返回 API_KEY_REJECTED，
     * 未命中才按 code 走 errors.<code> 翻译。
     *
     * @param {string|object} message - 错误文本或结构化错误对象
     * @returns {boolean}
     */
    function looksLikeApiKeyRejected(message) {
        var parts = [];
        if (typeof message === 'string') {
            parts.push(message);
        } else if (message && typeof message === 'object') {
            parts.push(message.code || '', message.message || '');
            if (message.details && typeof message.details === 'object') {
                parts.push(
                    message.details.error || '',
                    message.details.msg || '',
                    message.details.error_type || ''
                );
            }
        }
        var text = parts.join(' ').toLowerCase();
        return text.indexOf('incorrect api key') !== -1 ||
            text.indexOf('incorect api key') !== -1 ||
            text.indexOf('invalid_api_key') !== -1 ||
            text.indexOf('invalid api key') !== -1 ||
            (
                text.indexOf('authenticationerror') !== -1 &&
                (
                    text.indexOf('api key') !== -1 ||
                    text.indexOf('invalid_api_key') !== -1 ||
                    text.indexOf('invalid api key') !== -1 ||
                    text.indexOf('incorrect api key') !== -1 ||
                    text.indexOf('incorect api key') !== -1
                )
            );
    }

    // 哪些状态码算出错、哪些算提醒：提示条左边那颗记号按这个挑（showStatusToast 的 kind）。
    // 没列的（正在刷新、切换角色这类平常话）不给种类，用默认的肉垫。
    const STATUS_KIND_BY_CODE = {
        error: [
            'API_ARREARS', 'API_QUOTA_TIME', 'API_ACCESS_DENIED', 'API_RATE_LIMIT', 'API_RATE_LIMIT_SESSION',
            'API_KEY_REJECTED', 'API_1008_FALLBACK', 'API_UNKNOWN_ERROR', 'AGENT_QUOTA_EXCEEDED',
            'CONNECTION_REFUSED', 'CONNECTION_CLOSED_ABNORMAL', 'CONNECTION_TIMEOUT', 'RESPONSE_TIMEOUT',
            'SESSION_START_CRITICAL', 'SESSION_START_FAILED', 'INTERNAL_UPDATE_FAILED', 'SERVER_ERROR',
            'ERROR_1011_MIC_CHECK', 'ERROR_1007_ARREARS', 'LLM_CONNECTION_FAILED', 'LLM_CONNECTION_EXHAUSTED',
            'LLM_NO_RESPONSE', 'TEXT_GEN_ERROR', 'TEXT_GEN_ERROR_AFTER_PARTIAL', 'TTS_CONNECTION_FAILED',
            'MEMORY_SERVER_NOT_RUNNING', 'MEMORY_SERVER_CRASHED', 'MEMORY_WRITE_FAILED'
        ],
        warn: [
            'API_POLICY_VIOLATION', 'API_POLICY_VIOLATION_PARTIAL', 'API_IDLE_TIMEOUT', 'IMAGE_BLOCKED',
            'LIVE_PLAINTEXT_CONNECTION', 'TURN_IMAGES_TRIMMED', 'SERVER_BUSY_THROTTLE', 'UPSTREAM_SERVER_BUSY', 'ASR_INGRESS_BACKPRESSURE',
            'ASR_MULTIMODAL_TURN_FAILED', 'LEGACY_VISION_DEPRECATED', 'CHAT_MODEL_IMAGE_UNSUPPORTED',
            'CHAT_MODEL_IMAGE_SKIPPED', 'NO_USER_MESSAGE', 'LLM_RETRY', 'LLM_UPSTREAM_ERROR',
            'TTS_RECONNECTING', 'TTS_WATERMARK_DETECTED', 'MEMORY_SERVER_COOLDOWN', 'MEMORY_WRITE_PENDING',
            'MEMORY_WRITE_UNKNOWN', 'MEMORY_SUMMARY_CONFIG_ERROR', 'MEMORY_SUMMARY_FAILED_REPEATEDLY',
            'MEMORY_SUMMARY_HARD_CAP_TRIMMED'
        ]
    };

    /**
     * @param {string|object} message 和 translateStatusMessage 收的是同一个东西：{code, details} 或它的 JSON 字符串
     * @returns {'error'|'warn'|undefined}
     */
    function statusMessageKind(message) {
        let payload = message;
        if (typeof payload === 'string') {
            try { payload = JSON.parse(payload); } catch (e) { /* 旧式的纯文字，往下只认密钥被拒 */ }
        }
        // 和 translateStatusMessage 同一个判断：话翻成了「密钥无效」，记号就得是出错
        if (looksLikeApiKeyRejected(payload)) return 'error';
        const code = payload && typeof payload === 'object' ? payload.code : '';
        return Object.keys(STATUS_KIND_BY_CODE).find((kind) => STATUS_KIND_BY_CODE[kind].includes(code));
    }

    function translateStatusMessage(message) {
        // Attempt to parse JSON strings into objects
        if (typeof message === 'string') {
            try {
                const parsed = JSON.parse(message);
                if (parsed && typeof parsed === 'object') {
                    message = parsed;
                }
            } catch (e) {
                // Not valid JSON, keep as string
            }
        }

        if (looksLikeApiKeyRejected(message)) {
            return i18next.t('errors.API_KEY_REJECTED');
        }

        // Support structured error objects: {"code": "XXX", "details": {...}}
        if (message && typeof message === 'object') {
            if (message.code && typeof message.code === 'string') {
                const details = (message.details && typeof message.details === 'object')
                    ? message.details
                    : {};
                let translated = i18next.t(`errors.${message.code}`, details);
                if (
                    message.code === 'API_POLICY_VIOLATION' ||
                    message.code === 'API_POLICY_VIOLATION_PARTIAL'
                ) {
                    const reasonTokens = [];
                    const ignoredReasons = {
                        STOP: true,
                        NONE: true,
                        NULL: true,
                        FINISH_REASON_UNSPECIFIED: true,
                        BLOCK_REASON_UNSPECIFIED: true,
                        BLOCKED_REASON_UNSPECIFIED: true,
                        TURN_COMPLETE_REASON_UNSPECIFIED: true
                    };
                    [details.block_reason, details.finish_reason].forEach(function (raw) {
                        if (raw == null) return;
                        const cleaned = String(raw)
                            .replace(/^(?:FinishReason|BlockedReason|TurnCompleteReason)\./, '')
                            .trim();
                        if (!cleaned || ignoredReasons[cleaned.toUpperCase()]) return;
                        const duplicate = reasonTokens.some(function (existing) {
                            return existing.toLowerCase() === cleaned.toLowerCase();
                        });
                        if (!duplicate) reasonTokens.push(cleaned);
                    });
                    if (reasonTokens.length > 0) {
                        translated += ' [' + reasonTokens.join(' / ') + ']';
                    }
                }
                return translated;
            }
            if (message.message) {
                message = message.message;
            } else {
                return String(message);
            }
        }

        // Plain string passthrough (legacy)
        return message || '';
    }

})();
