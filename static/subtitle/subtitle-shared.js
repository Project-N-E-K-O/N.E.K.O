(function() {
    'use strict';

    if (window.nekoSubtitleShared) {
        return;
    }

    var SETTINGS_EVENT = 'neko-subtitle-settings-change';
    var RENDER_EVENT = 'neko-subtitle-render-state';
    var SETTINGS_SYNC_BUS_TOPIC = 'settings-sync';
    var SUBTITLE_BUS_SYNC_KIND = 'subtitle-settings';
    var SUBTITLE_SYNC_META_KEY = 'neko_subtitle_sync_meta_v1';
    var SUBTITLE_SYNC_META_KEY_PREFIX = 'neko_subtitle_sync_meta_v1:';
    var SUBTITLE_WRITER_ID = (Date.now().toString(36) + Math.random().toString(36).slice(2, 10));
    var SUBTITLE_META_RETRY_DELAYS_MS = [100, 500, 1500];
    var lastSubtitleWriteId = 0;
    var knownSubtitleKeyWrites = Object.create(null);
    var persistedSubtitleKeyWrites = Object.create(null);
    var pendingSubtitleMetaRetries = Object.create(null);
    var subtitleMetaRetryTimer = null;
    var STORE_NOTIFIED_KEYS = [
        'subtitleEnabled',
        'userLanguage',
        'subtitleOpacity',
        'subtitleFontSize',
        'subtitleColorScheme',
        'subtitleDanmakuMode'
    ];
    var boundCrossWindowBus = null;
    var unsubscribeCrossWindowBus = null;
    var crossWindowBusDomReadyBound = false;
    var DEFAULT_BACKGROUND_OPACITY = 25;
    var DEFAULT_PANEL_BOUNDS = { width: 655, height: 109 };
    var MIN_SUBTITLE_CONTROL_SCALE = 1;
    var MAX_SUBTITLE_CONTROL_SCALE = 2;
    var DEFAULT_SUBTITLE_FONT_SIZE = 26;
    var SUBTITLE_FONT_SIZE_OPTIONS = [16, 21, 26, 34, 44];
    var DEFAULT_SUBTITLE_COLOR_SCHEME = 'default';
    var SUBTITLE_COLOR_SCHEME_OPTIONS = ['default', 'red', 'orange', 'yellow', 'green', 'blue', 'indigo', 'violet'];
    // Keep the three 22px controls and the corner decorations inside the panel,
    // with comfortable vertical space around the controls.
    var MIN_PANEL_WIDTH = 228;
    var MIN_PANEL_HEIGHT = 40;
    var DEFAULT_TRANSLATION_LANGUAGE = 'zh';
    var DEFAULT_UI_LOCALE = 'zh-CN';
    var CONTROLS_HIDE_DELAY_MS = 600;
    var PANEL_TEXT_HORIZONTAL_RESERVE = 110;
    var AUTO_SCROLL_DELAY_MS = 120;
    var AUTO_SCROLL_SPEED_PX_PER_SECOND = 90;
    var AUTO_SCROLL_USER_OVERRIDE_MS = 2500;
    var SETTINGS_KEYS = {
        subtitleEnabled: 'subtitleEnabled',
        userLanguage: 'userLanguage',
        subtitleOpacity: 'subtitleOpacity',
        subtitlePanelBounds: 'subtitlePanelBounds',
        subtitlePanelPosition: 'subtitlePanelPosition',
        subtitlePanelLocked: 'subtitlePanelLocked',
        subtitleInteractionPassthrough: 'subtitleInteractionPassthrough',
        subtitleDanmakuMode: 'subtitleDanmakuMode',
        subtitleFontSize: 'subtitleFontSize',
        subtitleColorScheme: 'subtitleColorScheme'
    };
    var UI_KEY_MAP = {
        settingsBtn: 'subtitle.settings.settingsBtn',
        lockPosition: 'subtitle.settings.lockPosition',
        unlockPosition: 'subtitle.settings.unlockPosition',
        closePanel: 'subtitle.settings.closePanel',
        targetLang: 'subtitle.settings.targetLang',
        opacity: 'subtitle.settings.opacity',
        fontSize: 'subtitle.settings.fontSize',
        fontSizeSmall: 'subtitle.settings.fontSizeSmall',
        fontSizeSmaller: 'subtitle.settings.fontSizeSmaller',
        fontSizeDefault: 'subtitle.settings.fontSizeDefault',
        fontSizeLarger: 'subtitle.settings.fontSizeLarger',
        fontSizeLarge: 'subtitle.settings.fontSizeLarge',
        colorScheme: 'subtitle.settings.colorScheme',
        colorSchemeDefault: 'subtitle.settings.colorSchemeDefault',
        colorSchemeRed: 'subtitle.settings.colorSchemeRed',
        colorSchemeOrange: 'subtitle.settings.colorSchemeOrange',
        colorSchemeYellow: 'subtitle.settings.colorSchemeYellow',
        colorSchemeGreen: 'subtitle.settings.colorSchemeGreen',
        colorSchemeBlue: 'subtitle.settings.colorSchemeBlue',
        colorSchemeIndigo: 'subtitle.settings.colorSchemeIndigo',
        colorSchemeViolet: 'subtitle.settings.colorSchemeViolet',
        danmakuMode: 'subtitle.settings.danmakuMode',
        emptyHint: 'subtitle.display.emptyHint'
    };
    var LOCK_ICON_PATH = 'M7 10V7a5 5 0 0110 0v3h1a1 1 0 011 1v9a1 1 0 01-1 1H6a1 1 0 01-1-1v-9a1 1 0 011-1h1zm2 0h6V7a3 3 0 00-6 0v3z';
    var UNLOCK_ICON_PATH = 'M12 17a2 2 0 100-4 2 2 0 000 4zm6-7h-8V7a3 3 0 015.64-1.44 1 1 0 001.73-1A5 5 0 008 7v3H6a1 1 0 00-1 1v9a1 1 0 001 1h12a1 1 0 001-1v-9a1 1 0 00-1-1z';
    var UI_FALLBACK = {
        'zh-CN': {
            emptyHint: '暂无翻译内容'
        },
        'zh-TW': {
            emptyHint: '暫無翻譯內容'
        },
        en: {
            emptyHint: 'No translation yet'
        },
        es: {
            emptyHint: 'Sin traducción todavía'
        },
        pt: {
            emptyHint: 'Sem tradução ainda'
        },
        ja: {
            emptyHint: '翻訳はまだありません'
        },
        ko: {
            emptyHint: '아직 번역이 없습니다'
        },
        ru: {
            emptyHint: 'Перевода пока нет'
        }
    };

    var settingsState = null;
    var committedSettingsState = null;
    var renderState = null;

    function clonePanelPosition(position) {
        if (!position) return null;
        return {
            left: position.left,
            top: position.top,
            coordinateSpace: position.coordinateSpace
        };
    }

    function clonePanelBounds(bounds) {
        if (!bounds) return null;
        return {
            width: bounds.width,
            height: bounds.height
        };
    }

    function clone(obj) {
        var next = Object.assign({}, obj);
        if (obj && hasOwn(obj, 'subtitlePanelPosition')) {
            next.subtitlePanelPosition = clonePanelPosition(obj.subtitlePanelPosition);
        }
        if (obj && hasOwn(obj, 'subtitlePanelBounds')) {
            next.subtitlePanelBounds = clonePanelBounds(obj.subtitlePanelBounds);
        }
        return next;
    }

    function hasOwn(obj, key) {
        return Object.prototype.hasOwnProperty.call(obj, key);
    }

    function getLocalStorage() {
        try {
            if (typeof window !== 'undefined' && window && window.localStorage) {
                return window.localStorage;
            }
        } catch (_) {}
        try {
            if (typeof localStorage !== 'undefined' && localStorage) {
                return localStorage;
            }
        } catch (_) {}
        return null;
    }

    function normalizeTranslationLanguageCode(lang) {
        if (!lang) return DEFAULT_TRANSLATION_LANGUAGE;
        var value = String(lang).trim().toLowerCase();
        if (value.indexOf('ja') === 0) return 'ja';
        if (value.indexOf('en') === 0) return 'en';
        if (value.indexOf('ko') === 0) return 'ko';
        if (value.indexOf('ru') === 0) return 'ru';
        if (value.indexOf('es') === 0) return 'es';
        if (value.indexOf('pt') === 0) return 'pt';
        return 'zh';
    }

    function normalizeUiLocale(locale) {
        if (!locale) return DEFAULT_UI_LOCALE;
        var value = String(locale).trim();
        var lower = value.toLowerCase();
        if (lower.indexOf('zh') === 0) {
            if (/(tw|hk|hant)/i.test(value)) {
                return 'zh-TW';
            }
            return 'zh-CN';
        }
        if (lower.indexOf('ja') === 0) return 'ja';
        if (lower.indexOf('ko') === 0) return 'ko';
        if (lower.indexOf('ru') === 0) return 'ru';
        if (lower.indexOf('es') === 0) return 'es';
        if (lower.indexOf('pt') === 0) return 'pt';
        if (lower.indexOf('en') === 0) return 'en';
        return DEFAULT_UI_LOCALE;
    }

    function clampOpacity(value) {
        var number = parseInt(value, 10);
        if (!isFinite(number)) return DEFAULT_BACKGROUND_OPACITY;
        return Math.max(0, Math.min(100, number));
    }

    function normalizeSubtitleFontSize(value) {
        var number = parseInt(value, 10);
        if (!isFinite(number)) return DEFAULT_SUBTITLE_FONT_SIZE;
        for (var i = 0; i < SUBTITLE_FONT_SIZE_OPTIONS.length; i += 1) {
            if (number === SUBTITLE_FONT_SIZE_OPTIONS[i]) {
                return number;
            }
        }
        return DEFAULT_SUBTITLE_FONT_SIZE;
    }

    function normalizeSubtitleColorScheme(value) {
        var scheme = String(value || '').trim().toLowerCase();
        for (var i = 0; i < SUBTITLE_COLOR_SCHEME_OPTIONS.length; i += 1) {
            if (scheme === SUBTITLE_COLOR_SCHEME_OPTIONS[i]) {
                return scheme;
            }
        }
        return DEFAULT_SUBTITLE_COLOR_SCHEME;
    }

    function formatAlpha(value) {
        return String(Math.round(value * 100) / 100);
    }

    function normalizePanelPosition(position) {
        var value = position;
        if (!value) return null;
        if (typeof value === 'string') {
            try {
                value = JSON.parse(value);
            } catch (_) {
                return null;
            }
        }
        if (!value || typeof value !== 'object') return null;
        var rawLeft = hasOwn(value, 'left') ? value.left : value.x;
        var rawTop = hasOwn(value, 'top') ? value.top : value.y;
        var left = Number(rawLeft);
        var top = Number(rawTop);
        if (!isFinite(left) || !isFinite(top)) return null;
        return {
            left: Math.max(0, left),
            top: Math.max(0, top),
            coordinateSpace: 'viewport'
        };
    }

    function samePanelPosition(a, b) {
        if (!a && !b) return true;
        if (!a || !b) return false;
        return a.left === b.left &&
            a.top === b.top &&
            a.coordinateSpace === b.coordinateSpace;
    }

    function normalizePanelBounds(bounds) {
        var value = bounds;
        if (!value) return null;
        if (typeof value === 'string') {
            try {
                value = JSON.parse(value);
            } catch (_) {
                return null;
            }
        }
        if (!value || typeof value !== 'object') return null;
        var rawWidth = hasOwn(value, 'width') ? value.width : value.w;
        var rawHeight = hasOwn(value, 'height') ? value.height : value.h;
        var width = Number(rawWidth);
        var height = Number(rawHeight);
        if (!isFinite(width) || !isFinite(height)) return null;
        return {
            width: Math.max(MIN_PANEL_WIDTH, Math.round(width)),
            height: Math.max(MIN_PANEL_HEIGHT, Math.round(height))
        };
    }

    function getPanelBounds(bounds) {
        return normalizePanelBounds(bounds) || clonePanelBounds(DEFAULT_PANEL_BOUNDS);
    }

    function samePanelBounds(a, b) {
        if (!a && !b) return true;
        if (!a || !b) return false;
        return a.width === b.width && a.height === b.height;
    }

    function normalizePanelState(state) {
        var value = String(state || '').trim().toLowerCase();
        if (value === 'controls' || value === 'settings') return value;
        return 'clean';
    }

    function getCurrentUiLocale() {
        var source = '';
        try {
            if (window.i18next && window.i18next.language) {
                source = window.i18next.language;
            } else if (window.localStorage) {
                source = localStorage.getItem('i18nextLng') || '';
            }
        } catch (_) {}
        if (!source && document && document.documentElement) {
            source = document.documentElement.lang || '';
        }
        if (!source && navigator) {
            source = navigator.language || navigator.userLanguage || '';
        }
        return normalizeUiLocale(source);
    }

    function ensureSettingsState() {
        if (settingsState) {
            return settingsState;
        }
        settingsState = {
            subtitleEnabled: false,
            userLanguage: DEFAULT_TRANSLATION_LANGUAGE,
            subtitleOpacity: DEFAULT_BACKGROUND_OPACITY,
            subtitlePanelBounds: clonePanelBounds(DEFAULT_PANEL_BOUNDS),
            subtitlePanelPosition: null,
            subtitlePanelLocked: false,
            subtitleInteractionPassthrough: false,
            subtitleDanmakuMode: false,
            subtitleFontSize: DEFAULT_SUBTITLE_FONT_SIZE,
            subtitleColorScheme: DEFAULT_SUBTITLE_COLOR_SCHEME,
            uiLocale: getCurrentUiLocale()
        };
        try {
            var storage = getLocalStorage();
            var initialMeta = readSubtitleSyncMetaFromStorage();
            var readBootRaw = function (settingKey) {
                return readCanonicalRawSettingValue(settingKey, storage, initialMeta).value;
            };
            settingsState.subtitleEnabled = readBootRaw('subtitleEnabled') === 'true';
            settingsState.userLanguage = normalizeTranslationLanguageCode(readBootRaw('userLanguage') || DEFAULT_TRANSLATION_LANGUAGE);
            settingsState.subtitleOpacity = clampOpacity(readBootRaw('subtitleOpacity'));
            settingsState.subtitlePanelBounds = getPanelBounds(readBootRaw('subtitlePanelBounds'));
            settingsState.subtitlePanelPosition = normalizePanelPosition(readBootRaw('subtitlePanelPosition'));
            var storedLocked = readBootRaw('subtitlePanelLocked');
            var storedPassthrough = readBootRaw('subtitleInteractionPassthrough');
            if (storedLocked !== null) {
                settingsState.subtitlePanelLocked = storedLocked === 'true';
            }
            if (storedPassthrough !== null) {
                settingsState.subtitleInteractionPassthrough = storedPassthrough !== 'false';
            } else {
                settingsState.subtitleInteractionPassthrough = settingsState.subtitlePanelLocked;
            }
            settingsState.subtitleDanmakuMode = readBootRaw('subtitleDanmakuMode') === 'true';
            settingsState.subtitleFontSize = normalizeSubtitleFontSize(readBootRaw('subtitleFontSize'));
            settingsState.subtitleColorScheme = normalizeSubtitleColorScheme(readBootRaw('subtitleColorScheme'));
            seedSubtitleSyncMetaFromStorage(initialMeta);
        } catch (_) {}
        committedSettingsState = clone(settingsState);
        return settingsState;
    }

    function ensureRenderState() {
        if (renderState) {
            return renderState;
        }
        var current = ensureSettingsState();
        renderState = {
            text: '',
            visible: false,
            subtitleEnabled: current.subtitleEnabled,
            userLanguage: current.userLanguage,
            uiLocale: current.uiLocale,
            subtitleOpacity: current.subtitleOpacity,
            subtitlePanelBounds: clonePanelBounds(current.subtitlePanelBounds),
            subtitlePanelPosition: clonePanelPosition(current.subtitlePanelPosition),
            subtitlePanelLocked: current.subtitlePanelLocked,
            subtitleInteractionPassthrough: current.subtitleInteractionPassthrough,
            subtitleDanmakuMode: current.subtitleDanmakuMode,
            subtitleFontSize: current.subtitleFontSize,
            subtitleColorScheme: current.subtitleColorScheme,
            subtitlePanelState: 'clean'
        };
        return renderState;
    }

    function writeSettingsToStorage(nextState, changedKeys) {
        var results = Object.create(null);
        if (!Array.isArray(changedKeys) || !changedKeys.length) {
            return results;
        }
        var storage = getLocalStorage();
        for (var i = 0; i < changedKeys.length; i += 1) {
            var key = changedKeys[i];
            if (!hasOwn(SETTINGS_KEYS, key)) continue;
            if (!storage) {
                results[key] = false;
                continue;
            }
            var storageKey = SETTINGS_KEYS[key];
            var serialized = serializeSubtitleSettingForStorage(key, nextState[key]);
            try {
                if (serialized === null) {
                    storage.removeItem(storageKey);
                } else {
                    storage.setItem(storageKey, serialized);
                }
                results[key] = true;
            } catch (_) {
                results[key] = false;
            }
        }
        return results;
    }

    function syncAppState(nextState, changedKeys) {
        if (!window.appState) return;
        if (changedKeys.indexOf('subtitleEnabled') !== -1) {
            window.appState.subtitleEnabled = nextState.subtitleEnabled;
        }
        if (changedKeys.indexOf('userLanguage') !== -1) {
            window.appState.userLanguage = nextState.userLanguage;
        }
    }

    function buildEventKeyWriteTokens(changedKeys, source, options, localWriteToken) {
        var tokens = null;
        var optTokens = options && options.syncWriteTokens && typeof options.syncWriteTokens === 'object'
            ? options.syncWriteTokens
            : null;
        var optSingleToken = normalizeSubtitleWriteToken(options && options.syncWriteToken);
        for (var i = 0; i < changedKeys.length; i += 1) {
            var key = changedKeys[i];
            if (!hasOwn(SETTINGS_KEYS, key)) continue;
            var raw = null;
            if (optTokens && hasOwn(optTokens, key)) {
                raw = optTokens[key];
            } else if (optSingleToken) {
                raw = optSingleToken;
            } else if (localWriteToken) {
                raw = localWriteToken;
            }
            var norm = normalizeSubtitleWriteToken(raw);
            if (norm) {
                if (!tokens) tokens = {};
                tokens[key] = { writeId: norm.writeId, writerId: norm.writerId };
            }
        }
        return tokens;
    }

    function dispatchSettingsChange(nextState, changedKeys, source, keyWriteTokens) {
        var detail = {
            state: clone(nextState),
            changedKeys: changedKeys.slice(),
            source: source || ''
        };
        if (keyWriteTokens && typeof keyWriteTokens === 'object') {
            detail.keyWriteTokens = keyWriteTokens;
        }
        window.dispatchEvent(new CustomEvent(SETTINGS_EVENT, {
            detail: detail
        }));
    }

    function updateRenderState(patch, options) {
        var current = ensureRenderState();
        var next = clone(current);
        var changedKeys = [];
        var keys = [
            'text', 'visible', 'subtitleEnabled', 'userLanguage', 'uiLocale',
            'subtitleOpacity', 'subtitlePanelBounds',
            'subtitlePanelPosition', 'subtitlePanelLocked',
            'subtitleInteractionPassthrough', 'subtitleDanmakuMode', 'subtitleFontSize',
            'subtitleColorScheme', 'subtitlePanelState'
        ];
        var i;

        for (i = 0; i < keys.length; i++) {
            var key = keys[i];
            if (!hasOwn(patch, key)) continue;
            var value = patch[key];
            if (key === 'text') value = String(value || '');
            if (key === 'visible') value = !!value;
            if (key === 'subtitleEnabled') value = !!value;
            if (key === 'userLanguage') value = normalizeTranslationLanguageCode(value);
            if (key === 'uiLocale') value = normalizeUiLocale(value);
            if (key === 'subtitleOpacity') value = clampOpacity(value);
            if (key === 'subtitlePanelBounds') value = getPanelBounds(value);
            if (key === 'subtitlePanelPosition') value = normalizePanelPosition(value);
            if (key === 'subtitlePanelLocked') value = !!value;
            if (key === 'subtitleInteractionPassthrough') value = value !== false;
            if (key === 'subtitleDanmakuMode') value = !!value;
            if (key === 'subtitleFontSize') value = normalizeSubtitleFontSize(value);
            if (key === 'subtitleColorScheme') value = normalizeSubtitleColorScheme(value);
            if (key === 'subtitlePanelState') value = normalizePanelState(value);
            var changed = key === 'subtitlePanelPosition'
                ? !samePanelPosition(next[key], value)
                : (key === 'subtitlePanelBounds' ? !samePanelBounds(next[key], value) : next[key] !== value);
            if (changed) {
                next[key] = value;
                changedKeys.push(key);
            }
        }

        if (!changedKeys.length) {
            return clone(current);
        }

        renderState = next;
        window.dispatchEvent(new CustomEvent(RENDER_EVENT, {
            detail: {
                state: clone(next),
                changedKeys: changedKeys,
                source: options && options.source ? options.source : ''
            }
        }));
        return clone(next);
    }

    function persistAppSettingsSyncToStorage(next, acceptedKeys, tokensByKey, diskTokensByKey, authKeys) {
        if (!Array.isArray(acceptedKeys) || !acceptedKeys.length) return;
        var storageMeta = readSubtitleSyncMetaFromStorage();
        var syncPersistKeys = [];
        var syncPersistSet = Object.create(null);
        var metaEntries = {};
        var metaCandidateKeys = [];
        for (var i = 0; i < acceptedKeys.length; i += 1) {
            var pKey = acceptedKeys[i];
            if (!hasOwn(SETTINGS_KEYS, pKey)) continue;
            var isAuth = !!(authKeys && authKeys[pKey]);
            var keyToken = tokensByKey ? tokensByKey[pKey] : null;
            var diskToken = diskTokensByKey ? diskTokensByKey[pKey] : null;
            if (isAuth) {
                if (!incomingSubtitleLegacyKeyMatchesStorage(pKey, next[pKey])
                    || !canonicalSubtitleKeyMatchesStorage(pKey, next[pKey], storageMeta)) {
                    syncPersistKeys.push(pKey);
                    syncPersistSet[pKey] = true;
                    if (diskToken && diskToken.writeId > lastSubtitleWriteId) {
                        lastSubtitleWriteId = diskToken.writeId;
                    }
                    metaEntries[pKey] = mintSubtitleWriteToken();
                    metaCandidateKeys.push(pKey);
                }
            } else if (keyToken) {
                if (!(diskToken && subtitleTokensEqual(diskToken, keyToken))) {
                    if (!incomingSubtitleLegacyKeyMatchesStorage(pKey, next[pKey])) {
                        syncPersistKeys.push(pKey);
                        syncPersistSet[pKey] = true;
                        metaEntries[pKey] = keyToken;
                        metaCandidateKeys.push(pKey);
                    } else if (subtitleTokenOutranks(keyToken, diskToken)) {
                        metaEntries[pKey] = keyToken;
                        metaCandidateKeys.push(pKey);
                    }
                }
            } else if (!diskToken && !incomingSubtitleLegacyKeyMatchesStorage(pKey, next[pKey])) {
                syncPersistKeys.push(pKey);
                syncPersistSet[pKey] = true;
            }
        }
        var writeResults = syncPersistKeys.length > 0
            ? writeSettingsToStorage(next, syncPersistKeys)
            : Object.create(null);
        if (metaCandidateKeys.length > 0) {
            var committedMeta = {};
            var hasCommittedMeta = false;
            for (var j = 0; j < metaCandidateKeys.length; j += 1) {
                var mKey = metaCandidateKeys[j];
                if (!syncPersistSet[mKey] || writeResults[mKey] === true) {
                    committedMeta[mKey] = metaEntries[mKey];
                    hasCommittedMeta = true;
                }
            }
            if (hasCommittedMeta) {
                writeSubtitleSyncMetaEntriesToStorage(committedMeta, next);
            }
        }
    }

    function persistSubtitleBusSyncToStorage(next, patch, options, fallbackKeys) {
        var candidateKeys = Array.isArray(options && options.persistKeys)
            ? options.persistKeys
            : (Array.isArray(fallbackKeys) && fallbackKeys.length ? fallbackKeys : Object.keys(patch || {}));
        var metaOnlyCandidates = Array.isArray(options && options.metaOnlyKeys)
            ? options.metaOnlyKeys
            : [];
        var busPersistKeys = [];
        for (var i = 0; i < candidateKeys.length; i += 1) {
            var k = candidateKeys[i];
            if (hasOwn(SETTINGS_KEYS, k) && !incomingSubtitleLegacyKeyMatchesStorage(k, next[k])) {
                busPersistKeys.push(k);
            }
        }
        var writeResults = busPersistKeys.length > 0
            ? writeSettingsToStorage(next, busPersistKeys)
            : Object.create(null);
        var writeToken = normalizeSubtitleWriteToken(options && options.syncWriteToken);
        if (!writeToken) return;
        var metaCommitKeys = [];
        var metaCommitSet = Object.create(null);
        for (var j = 0; j < busPersistKeys.length; j += 1) {
            var pKey = busPersistKeys[j];
            if (writeResults[pKey] === true && !metaCommitSet[pKey]) {
                metaCommitSet[pKey] = true;
                metaCommitKeys.push(pKey);
            }
        }
        for (var m = 0; m < metaOnlyCandidates.length; m += 1) {
            var mKey = metaOnlyCandidates[m];
            if (
                hasOwn(SETTINGS_KEYS, mKey)
                && !metaCommitSet[mKey]
                && incomingSubtitleLegacyKeyMatchesStorage(mKey, next[mKey])
            ) {
                metaCommitSet[mKey] = true;
                metaCommitKeys.push(mKey);
            }
        }
        if (metaCommitKeys.length > 0) {
            writeSubtitleSyncMetaToStorage(metaCommitKeys, writeToken, next);
        }
    }

    function isTransientSubtitlePreviewUpdate(shouldPersist, source) {
        if (shouldPersist) return false;
        return source === 'subtitle-web-danmaku-maintain'
            || source === 'subtitle-web-danmaku-layout'
            || source === 'subtitle-web-danmaku-restore'
            || source === 'subtitle-danmaku-maintain'
            || source === 'subtitle-danmaku-avatar-layout'
            || source === 'subtitle-danmaku-restore';
    }

    function updateSettings(patch, options) {
        var current = ensureSettingsState();
        var next = clone(current);
        var changedKeys = [];
        var source = options && options.source ? options.source : '';
        var shouldPersist = !options || options.persist !== false;
        var effectivePatch = patch && typeof patch === 'object' ? patch : {};
        var acceptedAppSyncKeys = [];
        var appSyncTokens = Object.create(null);
        var appSyncDiskTokens = Object.create(null);
        var appSyncAuthKeys = Object.create(null);

        if (source === 'app-settings-sync') {
            var filteredPatch = {};
            var storageMeta = readSubtitleSyncMetaFromStorage();
            var rawKeys = Object.keys(effectivePatch);
            var globalServerAuth = !!(options && options.serverAuthoritative === true);
            var authKeyList = Array.isArray(options && options.serverAuthoritativeKeys)
                ? options.serverAuthoritativeKeys
                : null;
            var perKeyTokens = options && options.syncWriteTokens && typeof options.syncWriteTokens === 'object'
                ? options.syncWriteTokens
                : null;
            var fallbackToken = normalizeSubtitleWriteToken(options && options.syncWriteToken);
            for (var rIdx = 0; rIdx < rawKeys.length; rIdx += 1) {
                var rKey = rawKeys[rIdx];
                if (!hasOwn(SETTINGS_KEYS, rKey)) {
                    filteredPatch[rKey] = effectivePatch[rKey];
                    continue;
                }
                var isServerAuth = globalServerAuth || (!!authKeyList && authKeyList.indexOf(rKey) !== -1);
                var rawKeyToken = perKeyTokens && hasOwn(perKeyTokens, rKey)
                    ? perKeyTokens[rKey]
                    : fallbackToken;
                var keyToken = normalizeSubtitleWriteToken(rawKeyToken);
                var memToken = knownSubtitleKeyWrites[rKey];
                var diskToken = storageMeta.keyWrites[rKey];
                if (!isServerAuth) {
                    if (keyToken) {
                        if (subtitleTokenOutranks(memToken, keyToken)
                            || subtitleTokenOutranks(diskToken, keyToken)) {
                            continue;
                        }
                        appSyncTokens[rKey] = keyToken;
                    } else if (memToken || diskToken) {
                        continue;
                    }
                } else {
                    appSyncAuthKeys[rKey] = true;
                }
                appSyncDiskTokens[rKey] = diskToken || null;
                filteredPatch[rKey] = effectivePatch[rKey];
                acceptedAppSyncKeys.push(rKey);
            }
            effectivePatch = filteredPatch;
        }

        var uiLocale = hasOwn(effectivePatch, 'uiLocale')
            ? normalizeUiLocale(effectivePatch.uiLocale)
            : (options && options.refreshUiLocale ? getCurrentUiLocale() : current.uiLocale);

        if (hasOwn(effectivePatch, 'subtitleEnabled')) {
            next.subtitleEnabled = !!effectivePatch.subtitleEnabled;
        }
        if (hasOwn(effectivePatch, 'userLanguage')) {
            next.userLanguage = normalizeTranslationLanguageCode(effectivePatch.userLanguage);
        }
        if (hasOwn(effectivePatch, 'subtitleOpacity')) {
            next.subtitleOpacity = clampOpacity(effectivePatch.subtitleOpacity);
        }
        if (hasOwn(effectivePatch, 'subtitlePanelBounds')) {
            next.subtitlePanelBounds = getPanelBounds(effectivePatch.subtitlePanelBounds);
        }
        if (hasOwn(effectivePatch, 'subtitlePanelPosition')) {
            next.subtitlePanelPosition = normalizePanelPosition(effectivePatch.subtitlePanelPosition);
        }
        var isRemoteSyncSource = source === 'subtitle-bus-sync'
            || source === 'subtitle-storage-sync'
            || source === 'app-settings-sync';
        if (hasOwn(effectivePatch, 'subtitlePanelLocked') || hasOwn(effectivePatch, 'subtitleInteractionPassthrough')) {
            var hasPanelLocked = hasOwn(effectivePatch, 'subtitlePanelLocked');
            var hasInteractionPassthrough = hasOwn(effectivePatch, 'subtitleInteractionPassthrough');
            if (hasPanelLocked) {
                next.subtitlePanelLocked = !!effectivePatch.subtitlePanelLocked;
            }
            if (hasInteractionPassthrough) {
                next.subtitleInteractionPassthrough = effectivePatch.subtitleInteractionPassthrough !== false;
            } else if (hasPanelLocked && !isRemoteSyncSource) {
                next.subtitleInteractionPassthrough = next.subtitlePanelLocked;
            }
        }
        if (hasOwn(effectivePatch, 'subtitleDanmakuMode')) {
            next.subtitleDanmakuMode = !!effectivePatch.subtitleDanmakuMode;
        }
        if (hasOwn(effectivePatch, 'subtitleFontSize')) {
            next.subtitleFontSize = normalizeSubtitleFontSize(effectivePatch.subtitleFontSize);
        }
        if (hasOwn(effectivePatch, 'subtitleColorScheme')) {
            next.subtitleColorScheme = normalizeSubtitleColorScheme(effectivePatch.subtitleColorScheme);
        }
        next.uiLocale = uiLocale;

        var keys = [
            'subtitleEnabled', 'userLanguage', 'subtitleOpacity',
            'subtitlePanelBounds', 'subtitlePanelPosition',
            'subtitlePanelLocked', 'subtitleInteractionPassthrough',
            'subtitleDanmakuMode', 'subtitleFontSize', 'subtitleColorScheme', 'uiLocale'
        ];
        for (var i = 0; i < keys.length; i++) {
            var key = keys[i];
            var changed = key === 'subtitlePanelPosition'
                ? !samePanelPosition(next[key], current[key])
                : (key === 'subtitlePanelBounds' ? !samePanelBounds(next[key], current[key]) : next[key] !== current[key]);
            if (changed) {
                changedKeys.push(key);
            }
        }

        if (source === 'app-settings-sync' && acceptedAppSyncKeys.length > 0) {
            for (var ak = 0; ak < acceptedAppSyncKeys.length; ak += 1) {
                var aKey = acceptedAppSyncKeys[ak];
                var aToken = appSyncTokens[aKey];
                if (aToken) {
                    if (subtitleTokenOutranks(aToken, knownSubtitleKeyWrites[aKey])) {
                        knownSubtitleKeyWrites[aKey] = aToken;
                    }
                    if (aToken.writeId > lastSubtitleWriteId) {
                        lastSubtitleWriteId = aToken.writeId;
                    }
                }
            }
        }

        var appSaveMetaEntries = null;
        if (source === 'app-settings-save') {
            var saveTokensEarly = options && options.syncWriteTokens && typeof options.syncWriteTokens === 'object'
                ? options.syncWriteTokens
                : null;
            var saveFallbackEarly = normalizeSubtitleWriteToken(options && options.syncWriteToken);
            var savePatchKeys = Object.keys(effectivePatch);
            for (var psk = 0; psk < savePatchKeys.length; psk += 1) {
                var psKey = savePatchKeys[psk];
                if (!hasOwn(SETTINGS_KEYS, psKey)) continue;
                var rawPsTok = saveTokensEarly && hasOwn(saveTokensEarly, psKey)
                    ? saveTokensEarly[psKey]
                    : saveFallbackEarly;
                var normPsTok = normalizeSubtitleWriteToken(rawPsTok);
                if (!normPsTok) continue;
                if (subtitleTokenOutranks(knownSubtitleKeyWrites[psKey], normPsTok)) {
                    continue;
                }
                if (subtitleTokenOutranks(normPsTok, knownSubtitleKeyWrites[psKey])) {
                    knownSubtitleKeyWrites[psKey] = normPsTok;
                }
                if (normPsTok.writeId > lastSubtitleWriteId) {
                    lastSubtitleWriteId = normPsTok.writeId;
                }
                if (!appSaveMetaEntries) appSaveMetaEntries = {};
                appSaveMetaEntries[psKey] = normPsTok;
            }
        }

        if (!isTransientSubtitlePreviewUpdate(shouldPersist, source)) {
            if (!committedSettingsState) {
                committedSettingsState = clone(current);
            }
            for (var ck = 0; ck < keys.length; ck += 1) {
                var cKey = keys[ck];
                if (!hasOwn(SETTINGS_KEYS, cKey)) continue;
                if (hasOwn(effectivePatch, cKey) || changedKeys.indexOf(cKey) !== -1) {
                    committedSettingsState[cKey] = cloneSubtitleSettingValue(cKey, next[cKey]);
                }
            }
        }

        if (!changedKeys.length) {
            if (shouldPersist) {
                if (source === 'app-settings-sync') {
                    persistAppSettingsSyncToStorage(
                        next,
                        acceptedAppSyncKeys,
                        appSyncTokens,
                        appSyncDiskTokens,
                        appSyncAuthKeys
                    );
                } else if (source === 'subtitle-bus-sync') {
                    persistSubtitleBusSyncToStorage(next, effectivePatch, options, null);
                } else if (source === 'app-settings-save' && appSaveMetaEntries) {
                    var unchangedSaveMetaSnapshot = readSubtitleSyncMetaFromStorage();
                    var matchedSaveMeta = {};
                    var hasMatchedSaveMeta = false;
                    var asmKeys = Object.keys(appSaveMetaEntries);
                    for (var am = 0; am < asmKeys.length; am += 1) {
                        var asmKey = asmKeys[am];
                        var asmToken = appSaveMetaEntries[asmKey];
                        var asmDiskToken = unchangedSaveMetaSnapshot.keyWrites[asmKey];
                        if (incomingSubtitleLegacyKeyMatchesStorage(asmKey, next[asmKey])
                            && subtitleTokenOutranks(asmToken, asmDiskToken)) {
                            matchedSaveMeta[asmKey] = asmToken;
                            hasMatchedSaveMeta = true;
                        }
                    }
                    if (hasMatchedSaveMeta) {
                        writeSubtitleSyncMetaEntriesToStorage(matchedSaveMeta, next);
                    }
                }
            }
            return clone(current);
        }

        settingsState = next;
        var writeToken = null;
        var persistedBusKeys = null;
        if (source === 'app-settings-sync') {
            if (shouldPersist) {
                persistAppSettingsSyncToStorage(
                    next,
                    acceptedAppSyncKeys,
                    appSyncTokens,
                    appSyncDiskTokens,
                    appSyncAuthKeys
                );
            }
        } else if (source === 'subtitle-bus-sync') {
            if (shouldPersist) {
                persistSubtitleBusSyncToStorage(next, effectivePatch, options, changedKeys);
            }
        } else if (source === 'app-settings-save') {
            if (shouldPersist) {
                var saveWriteResults = writeSettingsToStorage(next, changedKeys);
                var saveTokens = options && options.syncWriteTokens && typeof options.syncWriteTokens === 'object'
                    ? options.syncWriteTokens
                    : null;
                var saveFallbackToken = normalizeSubtitleWriteToken(options && options.syncWriteToken);
                var saveMetaEntries = {};
                var hasSaveMetaEntries = false;
                var mintedSaveToken = null;
                for (var sk = 0; sk < changedKeys.length; sk += 1) {
                    var sKey = changedKeys[sk];
                    if (!hasOwn(SETTINGS_KEYS, sKey)) continue;
                    var rawSaveTok = saveTokens && hasOwn(saveTokens, sKey)
                        ? saveTokens[sKey]
                        : saveFallbackToken;
                    var normSaveTok = normalizeSubtitleWriteToken(rawSaveTok);
                    if (!normSaveTok) {
                        if (!mintedSaveToken) mintedSaveToken = mintSubtitleWriteToken();
                        normSaveTok = mintedSaveToken;
                    }
                    if (subtitleTokenOutranks(normSaveTok, knownSubtitleKeyWrites[sKey])) {
                        knownSubtitleKeyWrites[sKey] = normSaveTok;
                    }
                    if (normSaveTok.writeId > lastSubtitleWriteId) {
                        lastSubtitleWriteId = normSaveTok.writeId;
                    }
                    if (saveWriteResults[sKey] === true) {
                        saveMetaEntries[sKey] = normSaveTok;
                        hasSaveMetaEntries = true;
                    }
                }
                if (appSaveMetaEntries) {
                    var unchangedChangedSaveMeta = readSubtitleSyncMetaFromStorage();
                    var unchangedSaveKeys = Object.keys(appSaveMetaEntries);
                    for (var usk = 0; usk < unchangedSaveKeys.length; usk += 1) {
                        var uKey = unchangedSaveKeys[usk];
                        if (hasOwn(saveWriteResults, uKey)) continue;
                        var uToken = appSaveMetaEntries[uKey];
                        var uDiskToken = unchangedChangedSaveMeta.keyWrites[uKey];
                        if (incomingSubtitleLegacyKeyMatchesStorage(uKey, next[uKey])
                            && subtitleTokenOutranks(uToken, uDiskToken)) {
                            saveMetaEntries[uKey] = uToken;
                            hasSaveMetaEntries = true;
                        }
                    }
                }
                if (hasSaveMetaEntries) {
                    writeSubtitleSyncMetaEntriesToStorage(saveMetaEntries, next);
                }
            }
        } else if (shouldPersist) {
            writeToken = mintSubtitleWriteToken();
            var localWriteResults = writeSettingsToStorage(next, changedKeys);
            var succeededLocalKeys = [];
            for (var lk = 0; lk < changedKeys.length; lk += 1) {
                var lKey = changedKeys[lk];
                if (!hasOwn(SETTINGS_KEYS, lKey)) continue;
                if (localWriteResults[lKey] === true) {
                    if (subtitleTokenOutranks(writeToken, knownSubtitleKeyWrites[lKey])) {
                        knownSubtitleKeyWrites[lKey] = writeToken;
                    }
                    succeededLocalKeys.push(lKey);
                }
            }
            persistedBusKeys = succeededLocalKeys;
            if (succeededLocalKeys.length > 0) {
                writeSubtitleSyncMetaToStorage(succeededLocalKeys, writeToken, next);
            }
        }
        var delegateAppStateToAppSettings = (
            (source === 'subtitle-bus-sync' || source === 'subtitle-storage-sync')
            && typeof window.saveNEKOSettings === 'function'
        );
        if (source !== 'app-settings-sync' && !delegateAppStateToAppSettings) {
            syncAppState(next, changedKeys);
        }
        if (source === 'subtitle-bus-sync' || source === 'subtitle-storage-sync') {
            if (delegateAppStateToAppSettings) {
                var nonAppSharedKeys = [];
                for (var nk = 0; nk < changedKeys.length; nk += 1) {
                    if (changedKeys[nk] !== 'subtitleEnabled' && changedKeys[nk] !== 'userLanguage') {
                        nonAppSharedKeys.push(changedKeys[nk]);
                    }
                }
                if (nonAppSharedKeys.length > 0) {
                    notifySettingsStoreExternal(nonAppSharedKeys);
                }
            } else {
                notifySettingsStoreExternal(changedKeys);
            }
        } else if (shouldPersist && source !== 'app-settings-save' && source !== 'app-settings-sync') {
            if (Array.isArray(persistedBusKeys) && persistedBusKeys.length > 0) {
                publishSubtitleSettingsOverBus(next, persistedBusKeys, writeToken);
            }
        }
        updateRenderState({
            subtitleEnabled: next.subtitleEnabled,
            userLanguage: next.userLanguage,
            uiLocale: next.uiLocale,
            subtitleOpacity: next.subtitleOpacity,
            subtitlePanelBounds: next.subtitlePanelBounds,
            subtitlePanelPosition: next.subtitlePanelPosition,
            subtitlePanelLocked: next.subtitlePanelLocked,
            subtitleInteractionPassthrough: next.subtitleInteractionPassthrough,
            subtitleDanmakuMode: next.subtitleDanmakuMode,
            subtitleFontSize: next.subtitleFontSize,
            subtitleColorScheme: next.subtitleColorScheme
        }, { source: source || 'subtitle-settings' });
        if (!options || options.silent !== true) {
            var eventTokenKeys = persistedBusKeys !== null ? persistedBusKeys : changedKeys;
            var eventKeyWriteTokens = buildEventKeyWriteTokens(eventTokenKeys, source, options, writeToken);
            dispatchSettingsChange(next, changedKeys, source, eventKeyWriteTokens);
        }
        return clone(next);
    }

    function seedKnownWriteTokens(tokens) {
        if (!tokens || typeof tokens !== 'object') return;
        var keys = Object.keys(tokens);
        for (var i = 0; i < keys.length; i += 1) {
            var key = keys[i];
            if (!hasOwn(SETTINGS_KEYS, key)) continue;
            var norm = normalizeSubtitleWriteToken(tokens[key]);
            if (!norm) continue;
            if (subtitleTokenOutranks(norm, knownSubtitleKeyWrites[key])) {
                knownSubtitleKeyWrites[key] = norm;
            }
            if (norm.writeId > lastSubtitleWriteId) {
                lastSubtitleWriteId = norm.writeId;
            }
        }
    }

    function getLatestWriteId() {
        var latest = (typeof lastSubtitleWriteId === 'number' && isFinite(lastSubtitleWriteId) && lastSubtitleWriteId > 0)
            ? lastSubtitleWriteId
            : 0;
        var memKeys = Object.keys(knownSubtitleKeyWrites);
        for (var i = 0; i < memKeys.length; i += 1) {
            var mToken = knownSubtitleKeyWrites[memKeys[i]];
            if (mToken && typeof mToken.writeId === 'number' && isFinite(mToken.writeId) && mToken.writeId > latest) {
                latest = mToken.writeId;
            }
        }
        var storageMeta = readSubtitleSyncMetaFromStorage();
        var diskKeys = Object.keys(storageMeta.keyWrites);
        for (var j = 0; j < diskKeys.length; j += 1) {
            var dToken = storageMeta.keyWrites[diskKeys[j]];
            if (dToken && typeof dToken.writeId === 'number' && isFinite(dToken.writeId) && dToken.writeId > latest) {
                latest = dToken.writeId;
            }
        }
        return latest;
    }

    function nextSubtitleWriteId() {
        var now = 0;
        try { now = Date.now(); } catch (_) { now = 0; }
        var floor = getLatestWriteId();
        lastSubtitleWriteId = now > floor ? now : floor + 1;
        return lastSubtitleWriteId;
    }

    function mintSubtitleWriteToken() {
        return {
            writeId: nextSubtitleWriteId(),
            writerId: SUBTITLE_WRITER_ID
        };
    }

    function normalizeSubtitleWriteToken(token) {
        if (!token || typeof token !== 'object') return null;
        if (typeof token.writeId !== 'number' || !isFinite(token.writeId) || token.writeId < 0) {
            return null;
        }
        return {
            writeId: Math.floor(token.writeId),
            writerId: typeof token.writerId === 'string' ? token.writerId : ''
        };
    }

    function subtitleTokenOutranks(candidate, current) {
        if (!candidate) return false;
        if (!current) return true;
        if (candidate.writeId > current.writeId) return true;
        if (candidate.writeId < current.writeId) return false;
        return (candidate.writerId || '') > (current.writerId || '');
    }

    function subtitleTokensEqual(left, right) {
        return !!left && !!right
            && left.writeId === right.writeId
            && (left.writerId || '') === (right.writerId || '');
    }

    function parseSubtitleSyncEntryKey(storageKey) {
        if (typeof storageKey !== 'string' || storageKey.indexOf(SUBTITLE_SYNC_META_KEY_PREFIX) !== 0) {
            return null;
        }
        var settingKey = storageKey.slice(SUBTITLE_SYNC_META_KEY_PREFIX.length);
        return hasOwn(SETTINGS_KEYS, settingKey) ? settingKey : null;
    }

    function parseSubtitleSyncEntryRaw(key, raw) {
        if (!raw || typeof raw !== 'string' || !hasOwn(SETTINGS_KEYS, key)) return null;
        try {
            var parsed = JSON.parse(raw);
            if (!parsed || typeof parsed !== 'object') return null;
            var token = normalizeSubtitleWriteToken(parsed.token);
            if (!token) return null;
            var entry = {
                token: token,
                hasValue: false,
                value: null
            };
            if (hasOwn(parsed, 'value')) {
                var rawVal = parsed.value;
                if (typeof rawVal === 'string' || (rawVal === null && key === 'subtitlePanelPosition')) {
                    entry.hasValue = true;
                    entry.value = rawVal;
                }
            }
            return entry;
        } catch (_) {
            return null;
        }
    }

    function readLegacySubtitleSyncMetaMapFromStorage(storage) {
        var result = {
            keyWrites: Object.create(null),
            keyValues: Object.create(null)
        };
        try {
            var resolvedStorage = storage || getLocalStorage();
            if (!resolvedStorage) {
                return result;
            }
            var raw = resolvedStorage.getItem(SUBTITLE_SYNC_META_KEY);
            if (!raw) return result;
            var parsed = JSON.parse(raw);
            var keyWrites = parsed && parsed.keyWrites;
            if (!keyWrites || typeof keyWrites !== 'object') return result;
            var keyValues = parsed.keyValues && typeof parsed.keyValues === 'object'
                ? parsed.keyValues
                : null;
            var keys = Object.keys(keyWrites);
            for (var i = 0; i < keys.length; i += 1) {
                var key = keys[i];
                if (!hasOwn(SETTINGS_KEYS, key)) continue;
                var normalized = normalizeSubtitleWriteToken(keyWrites[key]);
                if (normalized) {
                    result.keyWrites[key] = normalized;
                    if (keyValues && hasOwn(keyValues, key)) {
                        var rawVal = keyValues[key];
                        if (typeof rawVal === 'string' || (rawVal === null && key === 'subtitlePanelPosition')) {
                            result.keyValues[key] = rawVal;
                        }
                    }
                }
            }
        } catch (_) {}
        return result;
    }

    function resolveParsedSubtitleSyncEntry(key, perKeyEntry, legacyMeta) {
        var legacyToken = legacyMeta.keyWrites[key] || null;
        var legacyHasValue = !!(legacyToken && hasOwn(legacyMeta.keyValues, key));
        var legacyValue = legacyHasValue ? legacyMeta.keyValues[key] : null;
        if (perKeyEntry && legacyToken) {
            if (subtitleTokenOutranks(legacyToken, perKeyEntry.token)) {
                return {
                    token: legacyToken,
                    hasValue: legacyHasValue,
                    value: legacyValue
                };
            }
            if (!perKeyEntry.hasValue && legacyHasValue && subtitleTokensEqual(perKeyEntry.token, legacyToken)) {
                return {
                    token: perKeyEntry.token,
                    hasValue: true,
                    value: legacyValue
                };
            }
            return perKeyEntry;
        }
        if (perKeyEntry) return perKeyEntry;
        if (legacyToken) {
            return {
                token: legacyToken,
                hasValue: legacyHasValue,
                value: legacyValue
            };
        }
        return null;
    }

    function resolveSubtitleSyncEntry(key, rawPerKey, legacyMeta) {
        return resolveParsedSubtitleSyncEntry(key, parseSubtitleSyncEntryRaw(key, rawPerKey), legacyMeta);
    }

    function readSubtitleSyncEntryFromStorage(key, storage, legacyMeta) {
        if (!hasOwn(SETTINGS_KEYS, key)) return null;
        var resolvedStorage = storage || getLocalStorage();
        if (!resolvedStorage) return null;
        var rawPerKey = null;
        try {
            rawPerKey = resolvedStorage.getItem(SUBTITLE_SYNC_META_KEY_PREFIX + key);
        } catch (_) {
            rawPerKey = null;
        }
        var legacy = legacyMeta || readLegacySubtitleSyncMetaMapFromStorage(resolvedStorage);
        return resolveSubtitleSyncEntry(key, rawPerKey, legacy);
    }

    function readSubtitleSyncMetaFromStorage(storage, legacyMeta) {
        var result = {
            keyWrites: Object.create(null),
            keyValues: Object.create(null)
        };
        var resolvedStorage = storage || getLocalStorage();
        if (!resolvedStorage) {
            return result;
        }
        var legacy = legacyMeta || readLegacySubtitleSyncMetaMapFromStorage(resolvedStorage);
        var keys = Object.keys(SETTINGS_KEYS);
        for (var i = 0; i < keys.length; i += 1) {
            var key = keys[i];
            var entry = readSubtitleSyncEntryFromStorage(key, resolvedStorage, legacy);
            if (!entry) continue;
            result.keyWrites[key] = entry.token;
            if (entry.hasValue) {
                result.keyValues[key] = entry.value;
            }
        }
        return result;
    }

    function seedSubtitleSyncMetaFromStorage(metaSnapshot) {
        var meta = metaSnapshot || readSubtitleSyncMetaFromStorage();
        var keys = Object.keys(meta.keyWrites);
        for (var i = 0; i < keys.length; i += 1) {
            var key = keys[i];
            var token = meta.keyWrites[key];
            if (subtitleTokenOutranks(token, knownSubtitleKeyWrites[key])) {
                knownSubtitleKeyWrites[key] = token;
            }
            if (token.writeId > lastSubtitleWriteId) {
                lastSubtitleWriteId = token.writeId;
            }
        }
    }

    function isWriteTokenOutranked(key, token) {
        if (!hasOwn(SETTINGS_KEYS, key)) return false;
        var normalized = normalizeSubtitleWriteToken(token);
        var memToken = knownSubtitleKeyWrites[key];
        var diskEntry = readSubtitleSyncEntryFromStorage(key);
        var diskToken = diskEntry ? diskEntry.token : null;
        if (!normalized) {
            return !!(memToken || diskToken);
        }
        return subtitleTokenOutranks(memToken, normalized)
            || subtitleTokenOutranks(diskToken, normalized);
    }

    function cloneSubtitleSettingValue(key, value) {
        if (key === 'subtitlePanelPosition') return clonePanelPosition(value);
        if (key === 'subtitlePanelBounds') return clonePanelBounds(value);
        return value;
    }

    function sameSubtitleSettingValue(key, left, right) {
        if (key === 'subtitlePanelPosition') return samePanelPosition(left, right);
        if (key === 'subtitlePanelBounds') return samePanelBounds(left, right);
        return left === right;
    }

    function clearSubtitleMetaRetryTimerIfEmpty() {
        var remaining = Object.keys(pendingSubtitleMetaRetries);
        if (!remaining.length && subtitleMetaRetryTimer !== null) {
            try { clearTimeout(subtitleMetaRetryTimer); } catch (_) {}
            subtitleMetaRetryTimer = null;
        }
    }

    function scheduleSubtitleMetaRetry() {
        if (subtitleMetaRetryTimer !== null) return;
        var keys = Object.keys(pendingSubtitleMetaRetries);
        if (!keys.length) return;
        var minAttempts = SUBTITLE_META_RETRY_DELAYS_MS.length;
        for (var i = 0; i < keys.length; i += 1) {
            var entry = pendingSubtitleMetaRetries[keys[i]];
            if (entry && entry.attempts < minAttempts) {
                minAttempts = entry.attempts;
            }
        }
        if (minAttempts >= SUBTITLE_META_RETRY_DELAYS_MS.length) {
            return;
        }
        var delayMs = SUBTITLE_META_RETRY_DELAYS_MS[minAttempts];
        subtitleMetaRetryTimer = setTimeout(flushPendingSubtitleMetaRetries, delayMs);
        if (subtitleMetaRetryTimer && typeof subtitleMetaRetryTimer.unref === 'function') {
            subtitleMetaRetryTimer.unref();
        }
    }

    function flushPendingSubtitleMetaRetries() {
        subtitleMetaRetryTimer = null;
        var keys = Object.keys(pendingSubtitleMetaRetries);
        if (!keys.length) return;
        var current = settingsState;
        var committed = committedSettingsState || current;
        var currentMeta = readSubtitleSyncMetaFromStorage();
        var retryEntries = {};
        var retryExpected = {};
        var retryKeys = [];
        for (var i = 0; i < keys.length; i += 1) {
            var key = keys[i];
            var entry = pendingSubtitleMetaRetries[key];
            if (!entry || !entry.token) {
                delete pendingSubtitleMetaRetries[key];
                continue;
            }
            var diskToken = currentMeta.keyWrites[key];
            if (diskToken && !subtitleTokenOutranks(entry.token, diskToken)) {
                delete pendingSubtitleMetaRetries[key];
                continue;
            }
            var memToken = knownSubtitleKeyWrites[key];
            if (memToken && subtitleTokenOutranks(memToken, entry.token)) {
                delete pendingSubtitleMetaRetries[key];
                continue;
            }
            if (!committed || !hasOwn(committed, key) || !sameSubtitleSettingValue(key, committed[key], entry.expectedValue)) {
                delete pendingSubtitleMetaRetries[key];
                continue;
            }
            if (!incomingSubtitleLegacyKeyMatchesStorage(key, entry.expectedValue)) {
                delete pendingSubtitleMetaRetries[key];
                continue;
            }
            retryEntries[key] = entry.token;
            retryExpected[key] = entry.expectedValue;
            retryKeys.push(key);
        }
        if (!retryKeys.length) {
            return;
        }
        var res = writeSubtitleSyncMetaEntriesToStorage(retryEntries, retryExpected, {
            scheduleRetry: false,
            fromRetry: true
        });
        if (!res.ok) {
            var failedRetryKeys = res.failedKeys;
            for (var j = 0; j < failedRetryKeys.length; j += 1) {
                var rKey = failedRetryKeys[j];
                var rEntry = pendingSubtitleMetaRetries[rKey];
                if (!rEntry) continue;
                rEntry.attempts += 1;
                if (rEntry.attempts >= SUBTITLE_META_RETRY_DELAYS_MS.length) {
                    if (typeof console !== 'undefined' && console && typeof console.warn === 'function') {
                        console.warn('[subtitle-shared] 字幕同步元数据落盘重试已耗尽，放弃提交:', rKey, rEntry.token);
                    }
                    delete pendingSubtitleMetaRetries[rKey];
                }
            }
        }
        scheduleSubtitleMetaRetry();
    }

    function writeSubtitleSyncMetaEntriesToStorage(tokenByKey, expectedValues, options) {
        if (!tokenByKey || typeof tokenByKey !== 'object') {
            return { ok: true, failedKeys: [], persisted: false };
        }
        var entryKeys = Object.keys(tokenByKey);
        if (!entryKeys.length) {
            return { ok: true, failedKeys: [], persisted: false };
        }
        var normalizedEntries = {};
        var validKeys = [];
        for (var i = 0; i < entryKeys.length; i += 1) {
            var key = entryKeys[i];
            if (!hasOwn(SETTINGS_KEYS, key)) continue;
            var norm = normalizeSubtitleWriteToken(tokenByKey[key]);
            if (!norm) continue;
            normalizedEntries[key] = norm;
            validKeys.push(key);
            if (subtitleTokenOutranks(norm, knownSubtitleKeyWrites[key])) {
                knownSubtitleKeyWrites[key] = norm;
            }
            if (norm.writeId > lastSubtitleWriteId) {
                lastSubtitleWriteId = norm.writeId;
            }
        }
        if (!validKeys.length) {
            return { ok: true, failedKeys: [], persisted: false };
        }
        var storage = getLocalStorage();
        var failedKeys = [];
        var persisted = false;
        var firstErr = null;
        if (!storage) {
            firstErr = new Error('localStorage unavailable');
            failedKeys = validKeys.slice();
        } else {
            var legacyMeta = readLegacySubtitleSyncMetaMapFromStorage(storage);
            for (var k = 0; k < validKeys.length; k += 1) {
                var kName = validKeys[k];
                var incomingToken = normalizedEntries[kName];
                var entryStorageKey = SUBTITLE_SYNC_META_KEY_PREFIX + kName;
                try {
                    var rawExisting = storage.getItem(entryStorageKey);
                    var currentEntry = resolveSubtitleSyncEntry(kName, rawExisting, legacyMeta);
                    var currentToken = currentEntry ? currentEntry.token : null;
                    if (subtitleTokenOutranks(incomingToken, currentToken)) {
                        var payload = {
                            token: {
                                writeId: incomingToken.writeId,
                                writerId: incomingToken.writerId
                            }
                        };
                        var hasResolvedVal = false;
                        var resolvedVal = null;
                        if (expectedValues && hasOwn(expectedValues, kName)) {
                            hasResolvedVal = true;
                            resolvedVal = expectedValues[kName];
                        } else if (settingsState && hasOwn(settingsState, kName)) {
                            hasResolvedVal = true;
                            resolvedVal = settingsState[kName];
                        }
                        if (hasResolvedVal) {
                            var serializedVal = serializeSubtitleSettingForStorage(kName, resolvedVal);
                            if (typeof serializedVal === 'string' || (serializedVal === null && kName === 'subtitlePanelPosition')) {
                                payload.value = serializedVal;
                            } else {
                                hasResolvedVal = false;
                            }
                        }
                        // Each subtitle setting commits to its own atomic per-key record
                        // (neko_subtitle_sync_meta_v1:<key>) so concurrent cross-window saves
                        // to different settings never overwrite each other's saved values.
                        storage.setItem(entryStorageKey, JSON.stringify(payload));
                        persisted = true;
                        var prevPersisted = persistedSubtitleKeyWrites[kName];
                        if (!prevPersisted || subtitleTokenOutranks(incomingToken, prevPersisted.token)) {
                            persistedSubtitleKeyWrites[kName] = {
                                token: { writeId: incomingToken.writeId, writerId: incomingToken.writerId },
                                hasValue: hasResolvedVal,
                                expectedValue: hasResolvedVal ? cloneSubtitleSettingValue(kName, resolvedVal) : null
                            };
                        }
                        if (
                            pendingSubtitleMetaRetries[kName]
                            && !subtitleTokenOutranks(pendingSubtitleMetaRetries[kName].token, incomingToken)
                        ) {
                            delete pendingSubtitleMetaRetries[kName];
                        }
                    } else if (
                        pendingSubtitleMetaRetries[kName]
                        && !subtitleTokenOutranks(pendingSubtitleMetaRetries[kName].token, currentToken)
                    ) {
                        delete pendingSubtitleMetaRetries[kName];
                    }
                } catch (err) {
                    if (!firstErr) firstErr = err;
                    failedKeys.push(kName);
                }
            }
        }
        if (!failedKeys.length) {
            clearSubtitleMetaRetryTimerIfEmpty();
            return { ok: true, failedKeys: [], persisted: persisted };
        }
        var fromRetry = !!(options && options.fromRetry === true);
        var shouldScheduleRetry = !(options && options.scheduleRetry === false);
        if (!fromRetry && typeof console !== 'undefined' && console && typeof console.warn === 'function') {
            if (shouldScheduleRetry) {
                console.warn('[subtitle-shared] 字幕同步元数据落盘失败，已安排有界重试:', failedKeys, firstErr);
            } else {
                console.warn('[subtitle-shared] 字幕同步元数据落盘失败（跳过重试）:', failedKeys, firstErr);
            }
        }
        if (shouldScheduleRetry) {
            for (var f = 0; f < failedKeys.length; f += 1) {
                var fKey = failedKeys[f];
                var fToken = normalizedEntries[fKey];
                var existingRetry = pendingSubtitleMetaRetries[fKey];
                if (existingRetry && subtitleTokenOutranks(existingRetry.token, fToken)) {
                    continue;
                }
                var expectedVal;
                if (expectedValues && hasOwn(expectedValues, fKey)) {
                    expectedVal = cloneSubtitleSettingValue(fKey, expectedValues[fKey]);
                } else if (settingsState && hasOwn(settingsState, fKey)) {
                    expectedVal = cloneSubtitleSettingValue(fKey, settingsState[fKey]);
                } else {
                    continue;
                }
                pendingSubtitleMetaRetries[fKey] = {
                    token: { writeId: fToken.writeId, writerId: fToken.writerId },
                    expectedValue: expectedVal,
                    attempts: 0
                };
            }
            scheduleSubtitleMetaRetry();
        }
        clearSubtitleMetaRetryTimerIfEmpty();
        return { ok: false, failedKeys: failedKeys, persisted: persisted };
    }

    function writeSubtitleSyncMetaToStorage(keys, token, expectedValues) {
        var normalizedToken = normalizeSubtitleWriteToken(token);
        if (!normalizedToken || !Array.isArray(keys) || !keys.length) {
            return { ok: true, failedKeys: [], persisted: false };
        }
        var entries = {};
        for (var i = 0; i < keys.length; i += 1) {
            entries[keys[i]] = normalizedToken;
        }
        return writeSubtitleSyncMetaEntriesToStorage(entries, expectedValues);
    }

    function notifySettingsStoreExternal(changedKeys) {
        var store = window.NekoSettingsStore;
        if (!store || typeof store.notifyExternalChange !== 'function') return;
        for (var i = 0; i < changedKeys.length; i += 1) {
            var key = changedKeys[i];
            if (STORE_NOTIFIED_KEYS.indexOf(key) !== -1) {
                try { store.notifyExternalChange(key); } catch (_) {}
            }
        }
    }

    function normalizeIncomingSubtitlePatch(rawPatch) {
        var normalized = {};
        if (!rawPatch || typeof rawPatch !== 'object') return normalized;
        if (hasOwn(rawPatch, 'subtitleEnabled')) {
            normalized.subtitleEnabled = !!rawPatch.subtitleEnabled;
        }
        if (hasOwn(rawPatch, 'userLanguage')) {
            normalized.userLanguage = normalizeTranslationLanguageCode(rawPatch.userLanguage);
        }
        if (hasOwn(rawPatch, 'subtitleOpacity')) {
            normalized.subtitleOpacity = clampOpacity(rawPatch.subtitleOpacity);
        }
        if (hasOwn(rawPatch, 'subtitlePanelBounds')) {
            normalized.subtitlePanelBounds = getPanelBounds(rawPatch.subtitlePanelBounds);
        }
        if (hasOwn(rawPatch, 'subtitlePanelPosition')) {
            normalized.subtitlePanelPosition = normalizePanelPosition(rawPatch.subtitlePanelPosition);
        }
        if (hasOwn(rawPatch, 'subtitlePanelLocked')) {
            normalized.subtitlePanelLocked = !!rawPatch.subtitlePanelLocked;
        }
        if (hasOwn(rawPatch, 'subtitleInteractionPassthrough')) {
            normalized.subtitleInteractionPassthrough = rawPatch.subtitleInteractionPassthrough !== false;
        }
        if (hasOwn(rawPatch, 'subtitleDanmakuMode')) {
            normalized.subtitleDanmakuMode = !!rawPatch.subtitleDanmakuMode;
        }
        if (hasOwn(rawPatch, 'subtitleFontSize')) {
            normalized.subtitleFontSize = normalizeSubtitleFontSize(rawPatch.subtitleFontSize);
        }
        if (hasOwn(rawPatch, 'subtitleColorScheme')) {
            normalized.subtitleColorScheme = normalizeSubtitleColorScheme(rawPatch.subtitleColorScheme);
        }
        return normalized;
    }

    function serializeSubtitleSettingForStorage(key, value) {
        if (key === 'subtitleEnabled' || key === 'subtitlePanelLocked'
            || key === 'subtitleInteractionPassthrough' || key === 'subtitleDanmakuMode') {
            return String(!!value);
        }
        if (key === 'subtitleOpacity' || key === 'subtitleFontSize') {
            return String(value);
        }
        if (key === 'subtitlePanelBounds' || key === 'subtitlePanelPosition') {
            return value ? JSON.stringify(value) : null;
        }
        return String(value);
    }

    function readCanonicalRawSettingValue(key, storage, storageMeta) {
        if (!hasOwn(SETTINGS_KEYS, key)) {
            return { ok: false, value: null, fromMeta: false };
        }
        if (storageMeta) {
            if (storageMeta.keyWrites[key] && hasOwn(storageMeta.keyValues, key)) {
                return { ok: true, value: storageMeta.keyValues[key], fromMeta: true };
            }
        } else {
            var entry = readSubtitleSyncEntryFromStorage(key, storage);
            if (entry && entry.hasValue) {
                return { ok: true, value: entry.value, fromMeta: true };
            }
        }
        try {
            var resolvedStorage = storage || getLocalStorage();
            if (!resolvedStorage) {
                return { ok: false, value: null, fromMeta: false };
            }
            return { ok: true, value: resolvedStorage.getItem(SETTINGS_KEYS[key]), fromMeta: false };
        } catch (_) {
            return { ok: false, value: null, fromMeta: false };
        }
    }

    function incomingSubtitleLegacyKeyMatchesStorage(key, normalizedValue) {
        try {
            var storage = getLocalStorage();
            if (!storage) return false;
            var storageKey = SETTINGS_KEYS[key];
            if (!storageKey) return true;
            var expected = serializeSubtitleSettingForStorage(key, normalizedValue);
            var actual = storage.getItem(storageKey);
            if (expected === null) {
                return actual === null;
            }
            return actual === expected;
        } catch (_) {
            return false;
        }
    }

    function canonicalSubtitleKeyMatchesStorage(key, normalizedValue, storageMeta) {
        try {
            var storage = getLocalStorage();
            if (!storage) return false;
            if (!SETTINGS_KEYS[key]) return true;
            var canonical = readCanonicalRawSettingValue(key, storage, storageMeta);
            if (!canonical.ok) return false;
            var expected = serializeSubtitleSettingForStorage(key, normalizedValue);
            if (expected === null) {
                return canonical.value === null;
            }
            return canonical.value === expected;
        } catch (_) {
            return false;
        }
    }

    function applyCrossWindowSubtitleSyncUpdate(patch, updateOptions, advancedSharedTokens) {
        var currentBefore = ensureSettingsState();
        var sharedBefore = {
            subtitleEnabled: currentBefore.subtitleEnabled,
            userLanguage: currentBefore.userLanguage
        };
        var updatedAfter = updateSettings(patch, updateOptions);
        if (!advancedSharedTokens) return updatedAfter;
        var advancedKeys = Object.keys(advancedSharedTokens);
        if (!advancedKeys.length) return updatedAfter;
        var tokenOnlySharedKeys = [];
        var tokenOnlyTokens = {};
        for (var i = 0; i < advancedKeys.length; i += 1) {
            var key = advancedKeys[i];
            if (key !== 'subtitleEnabled' && key !== 'userLanguage') continue;
            if (sharedBefore[key] === updatedAfter[key]) {
                tokenOnlySharedKeys.push(key);
                tokenOnlyTokens[key] = advancedSharedTokens[key];
            }
        }
        if (tokenOnlySharedKeys.length > 0) {
            dispatchSettingsChange(
                updatedAfter,
                tokenOnlySharedKeys,
                updateOptions && updateOptions.source,
                tokenOnlyTokens
            );
        }
        return updatedAfter;
    }

    function handleCrossWindowSubtitleSync(envelope) {
        var payload = envelope && envelope.payload;
        if (!payload || typeof payload !== 'object' || payload.kind !== SUBTITLE_BUS_SYNC_KIND) {
            return;
        }
        if (payload.persist === false) {
            return;
        }
        var incomingToken = normalizeSubtitleWriteToken(payload.meta);
        if (incomingToken && incomingToken.writerId && incomingToken.writerId === SUBTITLE_WRITER_ID) {
            return;
        }
        var rawPatch = payload.patch;
        if (!rawPatch || typeof rawPatch !== 'object') {
            return;
        }
        var normalizedPatch = normalizeIncomingSubtitlePatch(rawPatch);
        var normalizedKeys = Object.keys(normalizedPatch);
        if (!normalizedKeys.length) return;

        var storageMeta = readSubtitleSyncMetaFromStorage();
        var effectivePatch = {};
        var effectiveKeys = [];
        var persistKeys = [];
        var metaOnlyKeys = [];
        for (var i = 0; i < normalizedKeys.length; i += 1) {
            var key = normalizedKeys[i];
            var memToken = knownSubtitleKeyWrites[key];
            var diskToken = storageMeta.keyWrites[key];
            if (incomingToken) {
                if (subtitleTokenOutranks(memToken, incomingToken)) {
                    continue;
                }
                if (subtitleTokenOutranks(diskToken, incomingToken)) {
                    continue;
                }
                effectivePatch[key] = normalizedPatch[key];
                effectiveKeys.push(key);
                // 同分区共享 localStorage 已含相同 token（isSameDiskToken）时绝不补写磁盘：
                // 1) 每个设置键的版本与值已在独立原子键 neko_subtitle_sync_meta_v1:<key> 成对落盘，
                //    新窗冷启与 storage 事件均直接读取权威值，无需回写遗留键修复撕裂；
                // 2) 若无 Bus 窗口（如独立 /subtitle）正处于 Step-1 写遗留键与 Step-2 写元数据之间，
                //    同 token 补写会把其未完成的更高版本新值倒滚覆盖。
                // 仅在 incomingToken 严格领先 diskToken（或磁盘尚无元数据）时落盘；值与遗留键已相同时
                // 仅单调提交该键的原子元数据而不重复写遗留键。
                var isSameDiskToken = !!(diskToken && subtitleTokensEqual(diskToken, incomingToken));
                if (!isSameDiskToken) {
                    if (!incomingSubtitleLegacyKeyMatchesStorage(key, normalizedPatch[key])) {
                        persistKeys.push(key);
                    } else if (subtitleTokenOutranks(incomingToken, diskToken)) {
                        metaOnlyKeys.push(key);
                    }
                }
            } else {
                if (memToken || diskToken) {
                    continue;
                }
                effectivePatch[key] = normalizedPatch[key];
                effectiveKeys.push(key);
                if (!incomingSubtitleLegacyKeyMatchesStorage(key, normalizedPatch[key])) {
                    persistKeys.push(key);
                }
            }
        }
        if (!effectiveKeys.length) return;
        var advancedBusSharedTokens = null;
        if (incomingToken) {
            if (incomingToken.writeId > lastSubtitleWriteId) {
                lastSubtitleWriteId = incomingToken.writeId;
            }
            for (var j = 0; j < effectiveKeys.length; j += 1) {
                var eKey = effectiveKeys[j];
                if (subtitleTokenOutranks(incomingToken, knownSubtitleKeyWrites[eKey])) {
                    knownSubtitleKeyWrites[eKey] = incomingToken;
                    if (eKey === 'subtitleEnabled' || eKey === 'userLanguage') {
                        if (!advancedBusSharedTokens) advancedBusSharedTokens = {};
                        advancedBusSharedTokens[eKey] = {
                            writeId: incomingToken.writeId,
                            writerId: incomingToken.writerId
                        };
                    }
                }
            }
        }
        applyCrossWindowSubtitleSyncUpdate(effectivePatch, {
            persist: persistKeys.length > 0 || metaOnlyKeys.length > 0,
            persistKeys: persistKeys,
            metaOnlyKeys: metaOnlyKeys,
            syncWriteToken: incomingToken,
            source: 'subtitle-bus-sync'
        }, advancedBusSharedTokens);
    }

    function connectCrossWindowBus(explicitBus) {
        var candidate = explicitBus || (
            window.nekoCrossWindowBus && typeof window.nekoCrossWindowBus.subscribe === 'function'
                ? window.nekoCrossWindowBus
                : null
        );
        if (!candidate) {
            if (
                !crossWindowBusDomReadyBound
                && typeof document !== 'undefined'
                && document
                && document.readyState === 'loading'
                && typeof document.addEventListener === 'function'
            ) {
                crossWindowBusDomReadyBound = true;
                document.addEventListener('DOMContentLoaded', function () {
                    connectCrossWindowBus();
                }, { once: true });
            }
            return null;
        }
        if (candidate === boundCrossWindowBus) {
            return boundCrossWindowBus;
        }
        if (typeof unsubscribeCrossWindowBus === 'function') {
            try { unsubscribeCrossWindowBus(); } catch (_) {}
            unsubscribeCrossWindowBus = null;
        }
        try {
            unsubscribeCrossWindowBus = candidate.subscribe(SETTINGS_SYNC_BUS_TOPIC, handleCrossWindowSubtitleSync);
            boundCrossWindowBus = candidate;
        } catch (_) {
            boundCrossWindowBus = null;
            unsubscribeCrossWindowBus = null;
        }
        return boundCrossWindowBus;
    }

    function publishSubtitleSettingsOverBus(nextState, changedKeys, writeToken) {
        var bus = connectCrossWindowBus();
        if (!bus || typeof bus.publish !== 'function') return;
        var patch = {};
        var count = 0;
        for (var i = 0; i < changedKeys.length; i += 1) {
            var key = changedKeys[i];
            if (!hasOwn(SETTINGS_KEYS, key)) continue;
            patch[key] = key === 'subtitlePanelPosition'
                ? clonePanelPosition(nextState[key])
                : (key === 'subtitlePanelBounds' ? clonePanelBounds(nextState[key]) : nextState[key]);
            count += 1;
        }
        if (!count) return;
        var payload = {
            kind: SUBTITLE_BUS_SYNC_KIND,
            persist: true,
            patch: patch
        };
        if (writeToken) {
            payload.meta = {
                writeId: writeToken.writeId,
                writerId: writeToken.writerId
            };
        }
        try {
            bus.publish(SETTINGS_SYNC_BUS_TOPIC, payload, { targetScope: 'others' });
        } catch (_) {}
    }

    function getStorageSyncPatch(evt) {
        var key = evt && evt.key;
        var value = evt ? evt.newValue : null;
        var patch = {};
        if (!key) return patch;
        if (key === SETTINGS_KEYS.subtitleEnabled) {
            patch.subtitleEnabled = value === 'true';
        } else if (key === SETTINGS_KEYS.userLanguage) {
            patch.userLanguage = value || DEFAULT_TRANSLATION_LANGUAGE;
        } else if (key === SETTINGS_KEYS.subtitleOpacity) {
            patch.subtitleOpacity = clampOpacity(value);
        } else if (key === SETTINGS_KEYS.subtitlePanelBounds) {
            patch.subtitlePanelBounds = getPanelBounds(value);
        } else if (key === SETTINGS_KEYS.subtitlePanelPosition) {
            patch.subtitlePanelPosition = normalizePanelPosition(value);
        } else if (key === SETTINGS_KEYS.subtitlePanelLocked) {
            patch.subtitlePanelLocked = value === 'true';
        } else if (key === SETTINGS_KEYS.subtitleInteractionPassthrough) {
            patch.subtitleInteractionPassthrough = value !== 'false';
        } else if (key === SETTINGS_KEYS.subtitleDanmakuMode) {
            patch.subtitleDanmakuMode = value === 'true';
        } else if (key === SETTINGS_KEYS.subtitleFontSize) {
            patch.subtitleFontSize = normalizeSubtitleFontSize(value);
        } else if (key === SETTINGS_KEYS.subtitleColorScheme) {
            patch.subtitleColorScheme = normalizeSubtitleColorScheme(value);
        }
        return patch;
    }

    function readStorageValue(storageKey) {
        try {
            var storage = getLocalStorage();
            if (!storage) {
                return { ok: false, value: null };
            }
            return { ok: true, value: storage.getItem(storageKey) };
        } catch (_) {
            return { ok: false, value: null };
        }
    }

    function syncSettingsFromStorage(evt) {
        var storage = getLocalStorage();
        if (!evt || (evt.storageArea && evt.storageArea !== storage)) return;
        var entryMetaKey = parseSubtitleSyncEntryKey(evt.key);
        if (entryMetaKey) {
            if (evt.newValue === null || !storage) return;
            var rawPerKey = null;
            try {
                rawPerKey = storage.getItem(SUBTITLE_SYNC_META_KEY_PREFIX + entryMetaKey);
            } catch (_) {
                return;
            }
            var perKeyEntry = parseSubtitleSyncEntryRaw(entryMetaKey, rawPerKey);
            if (!perKeyEntry) return;
            var legacyEntryMeta = readLegacySubtitleSyncMetaMapFromStorage(storage);
            var entryDisk = resolveParsedSubtitleSyncEntry(entryMetaKey, perKeyEntry, legacyEntryMeta);
            var entryDiskToken = entryDisk.token;
            if (entryDiskToken.writerId && entryDiskToken.writerId === SUBTITLE_WRITER_ID) {
                return;
            }
            var entryMemToken = knownSubtitleKeyWrites[entryMetaKey];
            if (entryMemToken) {
                if (subtitleTokenOutranks(entryMemToken, entryDiskToken)) {
                    var persistedRec = persistedSubtitleKeyWrites[entryMetaKey];
                    if (
                        persistedRec
                        && persistedRec.hasValue
                        && subtitleTokensEqual(persistedRec.token, entryMemToken)
                    ) {
                        var repairEntries = {};
                        var repairValues = {};
                        repairEntries[entryMetaKey] = entryMemToken;
                        repairValues[entryMetaKey] = persistedRec.expectedValue;
                        writeSubtitleSyncMetaEntriesToStorage(repairEntries, repairValues, {
                            scheduleRetry: false
                        });
                    }
                    return;
                }
                if (subtitleTokensEqual(entryMemToken, entryDiskToken)) {
                    return;
                }
            }
            var entryRawValue;
            if (entryDisk.hasValue) {
                entryRawValue = entryDisk.value;
            } else {
                var entryLive = readStorageValue(SETTINGS_KEYS[entryMetaKey]);
                if (!entryLive.ok) return;
                entryRawValue = entryLive.value;
            }
            if (entryRawValue === null && entryMetaKey !== 'subtitlePanelPosition') return;
            var entryPatch = getStorageSyncPatch({ key: SETTINGS_KEYS[entryMetaKey], newValue: entryRawValue });
            if (!hasOwn(entryPatch, entryMetaKey)) return;
            knownSubtitleKeyWrites[entryMetaKey] = entryDiskToken;
            if (entryDiskToken.writeId > lastSubtitleWriteId) {
                lastSubtitleWriteId = entryDiskToken.writeId;
            }
            var entryTokenCopy = { writeId: entryDiskToken.writeId, writerId: entryDiskToken.writerId };
            var entryStorageTokens = {};
            entryStorageTokens[entryMetaKey] = entryTokenCopy;
            var advancedEntrySharedTokens = null;
            if (entryMetaKey === 'subtitleEnabled' || entryMetaKey === 'userLanguage') {
                advancedEntrySharedTokens = {};
                advancedEntrySharedTokens[entryMetaKey] = entryTokenCopy;
            }
            var appliedEntryPatch = {};
            appliedEntryPatch[entryMetaKey] = entryPatch[entryMetaKey];
            applyCrossWindowSubtitleSyncUpdate(appliedEntryPatch, {
                persist: false,
                source: 'subtitle-storage-sync',
                syncWriteTokens: entryStorageTokens
            }, advancedEntrySharedTokens);
            return;
        }
        if (evt.key === SUBTITLE_SYNC_META_KEY) {
            if (evt.newValue === null || !storage) return;
            var legacyMapOnDisk = readLegacySubtitleSyncMetaMapFromStorage(storage);
            var legacyMapKeys = Object.keys(legacyMapOnDisk.keyWrites);
            if (!legacyMapKeys.length) return;
            var metaSnapshot = readSubtitleSyncMetaFromStorage(storage, legacyMapOnDisk);
            var metaPatch = {};
            var metaEffectiveKeys = [];
            var metaStorageTokens = {};
            var advancedMetaSharedTokens = null;
            for (var mk = 0; mk < legacyMapKeys.length; mk += 1) {
                var mKey = legacyMapKeys[mk];
                var mDiskToken = metaSnapshot.keyWrites[mKey];
                if (!mDiskToken) continue;
                if (mDiskToken.writerId && mDiskToken.writerId === SUBTITLE_WRITER_ID) {
                    continue;
                }
                var mMemToken = knownSubtitleKeyWrites[mKey];
                if (mMemToken && (subtitleTokenOutranks(mMemToken, mDiskToken) || subtitleTokensEqual(mMemToken, mDiskToken))) {
                    continue;
                }
                var mLiveDisk = readCanonicalRawSettingValue(mKey, storage, metaSnapshot);
                if (!mLiveDisk.ok) continue;
                if (mLiveDisk.value === null && mKey !== 'subtitlePanelPosition') continue;
                var mLivePatch = getStorageSyncPatch({ key: SETTINGS_KEYS[mKey], newValue: mLiveDisk.value });
                if (!hasOwn(mLivePatch, mKey)) continue;
                knownSubtitleKeyWrites[mKey] = mDiskToken;
                if (mDiskToken.writeId > lastSubtitleWriteId) {
                    lastSubtitleWriteId = mDiskToken.writeId;
                }
                metaStorageTokens[mKey] = { writeId: mDiskToken.writeId, writerId: mDiskToken.writerId };
                if (mKey === 'subtitleEnabled' || mKey === 'userLanguage') {
                    if (!advancedMetaSharedTokens) advancedMetaSharedTokens = {};
                    advancedMetaSharedTokens[mKey] = metaStorageTokens[mKey];
                }
                metaPatch[mKey] = mLivePatch[mKey];
                metaEffectiveKeys.push(mKey);
            }
            if (!metaEffectiveKeys.length) return;
            applyCrossWindowSubtitleSyncUpdate(metaPatch, {
                persist: false,
                source: 'subtitle-storage-sync',
                syncWriteTokens: metaStorageTokens
            }, advancedMetaSharedTokens);
            return;
        }
        var rawPatch = getStorageSyncPatch(evt);
        var patchKeys = Object.keys(rawPatch);
        if (!patchKeys.length) return;
        var storageMeta = readSubtitleSyncMetaFromStorage(storage);
        var effectivePatch = {};
        var effectiveKeys = [];
        var storageTokens = {};
        var advancedStorageSharedTokens = null;
        var hasStorageTokens = false;
        var hasStorageArea = !!storage && evt.storageArea === storage;
        for (var i = 0; i < patchKeys.length; i += 1) {
            var key = patchKeys[i];
            var diskToken = storageMeta.keyWrites[key];
            var memToken = knownSubtitleKeyWrites[key];
            if (diskToken) {
                if (diskToken.writerId && diskToken.writerId === SUBTITLE_WRITER_ID) {
                    continue;
                }
                if (memToken && (subtitleTokenOutranks(memToken, diskToken) || subtitleTokensEqual(memToken, diskToken))) {
                    continue;
                }
            } else if (memToken) {
                // Invariant: once this window holds a versioned write token for `key`,
                // reject untokened value-key storage events so a Step-1 value write or
                // stale unversioned writer cannot roll back a newer versioned write;
                // normal pages always load subtitle-shared.js + app-settings-store.js and
                // propagate versioned updates via Step-2 neko_subtitle_sync_meta_v1:<key> / Bus.
                continue;
            }

            var nextValue = rawPatch[key];
            if (diskToken) {
                var canonicalDisk = readCanonicalRawSettingValue(key, storage, storageMeta);
                if (canonicalDisk.ok && (canonicalDisk.fromMeta || canonicalDisk.value !== evt.newValue)) {
                    var canonicalPatch = getStorageSyncPatch({ key: evt.key, newValue: canonicalDisk.value });
                    if (!hasOwn(canonicalPatch, key)) continue;
                    nextValue = canonicalPatch[key];
                }
            } else if (hasStorageArea) {
                var liveDisk = readStorageValue(evt.key);
                if (liveDisk.ok && liveDisk.value !== evt.newValue) {
                    var livePatch = getStorageSyncPatch({ key: evt.key, newValue: liveDisk.value });
                    if (!hasOwn(livePatch, key)) continue;
                    nextValue = livePatch[key];
                }
            }

            if (diskToken) {
                if (subtitleTokenOutranks(diskToken, knownSubtitleKeyWrites[key])) {
                    knownSubtitleKeyWrites[key] = diskToken;
                    if (key === 'subtitleEnabled' || key === 'userLanguage') {
                        if (!advancedStorageSharedTokens) advancedStorageSharedTokens = {};
                        advancedStorageSharedTokens[key] = {
                            writeId: diskToken.writeId,
                            writerId: diskToken.writerId
                        };
                    }
                }
                if (diskToken.writeId > lastSubtitleWriteId) {
                    lastSubtitleWriteId = diskToken.writeId;
                }
                storageTokens[key] = { writeId: diskToken.writeId, writerId: diskToken.writerId };
                hasStorageTokens = true;
            }
            effectivePatch[key] = nextValue;
            effectiveKeys.push(key);
        }
        if (!effectiveKeys.length) return;
        applyCrossWindowSubtitleSyncUpdate(effectivePatch, {
            persist: false,
            source: 'subtitle-storage-sync',
            syncWriteTokens: hasStorageTokens ? storageTokens : null
        }, advancedStorageSharedTokens);
    }

    window.addEventListener('storage', syncSettingsFromStorage);

    function getSettings() {
        return clone(ensureSettingsState());
    }

    function getRenderState() {
        return clone(ensureRenderState());
    }

    function subscribeToWindowEvent(eventName, listener, immediateState, immediateDetail) {
        function handler(evt) {
            if (!evt || !evt.detail) return;
            listener(evt.detail.state, evt.detail);
        }
        window.addEventListener(eventName, handler);
        if (immediateState) {
            listener(immediateState, immediateDetail || { changedKeys: [], source: 'init' });
        }
        return function unsubscribe() {
            window.removeEventListener(eventName, handler);
        };
    }

    function subscribeSettings(listener, options) {
        return subscribeToWindowEvent(
            SETTINGS_EVENT,
            listener,
            options && options.immediate === false ? null : getSettings(),
            { changedKeys: [], source: 'init' }
        );
    }

    function subscribeRenderState(listener, options) {
        return subscribeToWindowEvent(
            RENDER_EVENT,
            listener,
            options && options.immediate === false ? null : getRenderState(),
            { changedKeys: [], source: 'init' }
        );
    }

    function getUiText(key, uiLocale) {
        var i18nKey = UI_KEY_MAP[key];
        if (!i18nKey || typeof window.t !== 'function') {
            return '';
        }
        try {
            var params = uiLocale ? { lng: normalizeUiLocale(uiLocale) } : {};
            var translated = window.t(i18nKey, params);
            if (typeof translated === 'string' && translated && translated !== i18nKey) {
                return translated;
            }
        } catch (_) {}
        return '';
    }

    function applyUiTextAttribute(element, attribute, key, uiLocale) {
        if (!element) return;
        var translated = getUiText(key, uiLocale);
        if (translated) {
            element.setAttribute(attribute, translated);
        }
    }

    function getUiFallbackText(key, uiLocale) {
        var locale = normalizeUiLocale(uiLocale || ensureSettingsState().uiLocale || getCurrentUiLocale());
        var dictionary = UI_FALLBACK[locale] || UI_FALLBACK[DEFAULT_UI_LOCALE];
        return dictionary[key] || UI_FALLBACK[DEFAULT_UI_LOCALE][key] || key;
    }

    function query(root, selector) {
        if (!root) return null;
        if (typeof root.querySelector === 'function') {
            return root.querySelector(selector);
        }
        if (root.document && typeof root.document.querySelector === 'function') {
            return root.document.querySelector(selector);
        }
        return null;
    }

    function queryAll(root, selector) {
        if (!root) return [];
        if (typeof root.querySelectorAll === 'function') {
            return Array.prototype.slice.call(root.querySelectorAll(selector));
        }
        if (root.document && typeof root.document.querySelectorAll === 'function') {
            return Array.prototype.slice.call(root.document.querySelectorAll(selector));
        }
        return [];
    }

    function getSubtitleRefs(root) {
        return {
            display: query(root, '#subtitle-display'),
            scroll: query(root, '#subtitle-scroll'),
            text: query(root, '#subtitle-text'),
            panelControls: query(root, '#subtitle-panel-controls'),
            lockBtn: query(root, '#subtitle-lock-btn'),
            settingsBtn: query(root, '#subtitle-settings-btn'),
            closeBtn: query(root, '#subtitle-close-btn'),
            settingsPanel: query(root, '#subtitle-settings-panel'),
            settingsTitle: query(root, '.subtitle-settings-title'),
            labels: root && typeof root.querySelectorAll === 'function' ? root.querySelectorAll('.subtitle-settings-label') : [],
            langSelect: query(root, '#subtitle-lang-select'),
            opacitySlider: query(root, '#subtitle-opacity-slider'),
            opacityValue: query(root, '#subtitle-opacity-value'),
            fontSizeSelect: query(root, '#subtitle-font-size-select'),
            colorSchemeSelect: query(root, '#subtitle-color-scheme-select'),
            danmakuModeBtn: query(root, '#subtitle-danmaku-mode-btn'),
            resizeHandles: queryAll(root, '.subtitle-resize-edge')
        };
    }

    function isDarkThemeActive() {
        return !!(
            document.documentElement &&
            document.documentElement.getAttribute('data-theme') === 'dark'
        );
    }

    function applyBackgroundOpacity(display, opacity) {
        if (!display) return;
        var opacityValue = clampOpacity(opacity);
        var alpha = opacityValue / 100;
        display.style.removeProperty('background');
        display.style.setProperty('--subtitle-panel-alpha', String(alpha));
        display.style.setProperty('--subtitle-panel-soft-alpha', formatAlpha(alpha));
        display.style.setProperty('--subtitle-panel-soft-mid-alpha', formatAlpha(alpha));
        display.style.setProperty('--subtitle-panel-soft-edge-alpha', formatAlpha(alpha));
        display.dataset.subtitleBackgroundOpacity = String(opacityValue);
    }

    function getSubtitleControlScale(bounds) {
        var resolved = getPanelBounds(bounds);
        var widthRatio = resolved.width / DEFAULT_PANEL_BOUNDS.width;
        var heightRatio = resolved.height / DEFAULT_PANEL_BOUNDS.height;
        var scale = Math.max(widthRatio, heightRatio);
        scale = Math.max(MIN_SUBTITLE_CONTROL_SCALE, Math.min(MAX_SUBTITLE_CONTROL_SCALE, scale));
        return formatAlpha(scale);
    }

    function applySubtitleControlScale(display, bounds) {
        var controlScale = getSubtitleControlScale(bounds);
        if (!display) return controlScale;
        display.dataset.subtitleControlScale = controlScale;
        display.style.setProperty('--subtitle-control-scale', controlScale);
        return controlScale;
    }

    function applySubtitlePanelBounds(display, bounds, options) {
        var resolved = getPanelBounds(bounds);
        var rendered = resolved;
        if (options && options.host === 'web') {
            var viewportWidth = Math.max(1, Math.floor(Number(window.innerWidth) || resolved.width));
            var viewportHeight = Math.max(1, Math.floor(Number(window.innerHeight) || resolved.height));
            rendered = {
                width: Math.min(resolved.width, viewportWidth),
                height: Math.min(resolved.height, viewportHeight)
            };
        }
        var fontSize = normalizeSubtitleFontSize(options && hasOwn(options, 'fontSize')
            ? options.fontSize
            : getSettings().subtitleFontSize);
        if (!display) return resolved;
        display.dataset.subtitlePanelWidth = String(rendered.width);
        display.dataset.subtitlePanelHeight = String(rendered.height);
        display.style.width = rendered.width + 'px';
        display.style.height = rendered.height + 'px';
        display.style.minWidth = Math.min(MIN_PANEL_WIDTH, rendered.width) + 'px';
        display.style.minHeight = Math.min(MIN_PANEL_HEIGHT, rendered.height) + 'px';
        display.style.maxHeight = 'none';
        display.style.fontSize = fontSize + 'px';
        display.dataset.subtitleFontSize = String(fontSize);
        display.style.setProperty('--subtitle-font-size', fontSize + 'px');
        display.style.setProperty('--subtitle-panel-width', rendered.width + 'px');
        display.style.setProperty('--subtitle-panel-height', rendered.height + 'px');
        applySubtitleControlScale(display, rendered);
        display.style.setProperty('--subtitle-content-max-height', Math.max(24, rendered.height - 24) + 'px');
        if (!options || options.host !== 'window') {
            display.style.setProperty('--subtitle-max-width', rendered.width + 'px');
        }
        return resolved;
    }

    function isDanmakuBoundaryPunctuation(ch) {
        return ',，.。!！?？;；:：、…'.indexOf(ch) !== -1;
    }

    function isDanmakuClosingPunctuation(ch) {
        return '"\'”’）)]}》」』】'.indexOf(ch) !== -1;
    }

    function splitSubtitleDanmakuSegments(text) {
        var normalized = String(text || '').replace(/\s+/g, ' ').trim();
        var segments = [];
        var start = 0;
        var punctuationCount = 0;
        var i;
        var end;
        var segment;

        if (!normalized) return segments;

        for (i = 0; i < normalized.length; i += 1) {
            if (!isDanmakuBoundaryPunctuation(normalized.charAt(i))) continue;
            punctuationCount += 1;
            if (punctuationCount < 2) continue;

            end = i + 1;
            while (end < normalized.length && isDanmakuClosingPunctuation(normalized.charAt(end))) {
                end += 1;
            }
            segment = normalized.slice(start, end).trim();
            if (segment) segments.push(segment);
            start = end;
            i = end - 1;
            punctuationCount = 0;
        }

        segment = normalized.slice(start).trim();
        if (segment) segments.push(segment);
        return segments;
    }

    function clearSubtitleDanmakuText(refs) {
        var display = refs && refs.display;
        var scroll = refs && refs.scroll;
        var layer = scroll && scroll.querySelector ? scroll.querySelector('.subtitle-danmaku-layer') : null;
        if (layer && layer.parentNode) {
            layer.parentNode.removeChild(layer);
        }
        if (scroll && scroll.classList) {
            scroll.classList.remove('subtitle-danmaku-scroll');
        }
        if (display && display.dataset) {
            delete display.dataset.subtitleDanmakuActive;
            delete display.dataset.subtitleDanmakuCount;
        }
    }

    function isSubtitleDanmakuScrollActive(scroll) {
        var display;
        if (!scroll) return false;
        if (scroll.classList && scroll.classList.contains('subtitle-danmaku-scroll')) {
            return true;
        }
        display = scroll.closest ? scroll.closest('#subtitle-display') : null;
        return !!(display && display.dataset && display.dataset.subtitleDanmakuActive === 'true');
    }

    function resetSubtitleDanmakuScroll(scroll) {
        if (!scroll) return 0;
        cancelSubtitleAutoScroll(scroll);
        scroll.scrollTop = 0;
        if (scroll.dataset) {
            scroll.dataset.subtitleScrollable = 'false';
        }
        return 0;
    }

    function renderSubtitleDanmakuText(refs, text, options) {
        var display = refs && refs.display;
        var scroll = refs && refs.scroll;
        var enabled = !!(options && options.enabled);
        var segments = enabled ? splitSubtitleDanmakuSegments(text) : [];
        var layer;
        var laneCount;
        var lanes;
        var i;
        var segment;
        var item;
        var lane;
        var duration;
        var delay;

        if (!display || !scroll || !enabled || !segments.length) {
            clearSubtitleDanmakuText(refs);
            return segments;
        }

        layer = scroll.querySelector ? scroll.querySelector('.subtitle-danmaku-layer') : null;
        if (!layer) {
            layer = document.createElement('div');
            layer.className = 'subtitle-danmaku-layer';
            layer.setAttribute('aria-hidden', 'true');
            scroll.appendChild(layer);
        }
        layer.textContent = '';
        laneCount = Math.min(2, Math.max(1, segments.length));
        lanes = [];

        for (i = 0; i < laneCount; i += 1) {
            lane = document.createElement('div');
            lane.className = 'subtitle-danmaku-lane';
            lane.dataset.subtitleDanmakuLane = String(i);
            lane.style.setProperty('--subtitle-danmaku-top', ((i + 0.5) * 100 / laneCount) + '%');
            layer.appendChild(lane);
            lanes.push({
                element: lane,
                textLength: 0,
                itemCount: 0
            });
        }

        for (i = 0; i < segments.length; i += 1) {
            segment = segments[i];
            lane = i % laneCount;
            item = document.createElement('span');
            item.className = 'subtitle-danmaku-item nk-voice';
            item.textContent = segment;
            item.dataset.subtitleDanmakuIndex = String(i);
            item.dataset.subtitleDanmakuLane = String(lane);
            lanes[lane].element.appendChild(item);
            lanes[lane].textLength += segment.length;
            lanes[lane].itemCount += 1;
        }

        for (i = 0; i < lanes.length; i += 1) {
            duration = Math.max(8, Math.min(20, 8 + lanes[i].textLength * 0.12 + lanes[i].itemCount * 0.8));
            delay = i * 1.4;
            lanes[i].element.style.setProperty('--subtitle-danmaku-duration', duration.toFixed(2) + 's');
            lanes[i].element.style.setProperty('--subtitle-danmaku-delay', '-' + (delay % duration).toFixed(2) + 's');
        }

        scroll.classList.add('subtitle-danmaku-scroll');
        display.dataset.subtitleDanmakuActive = 'true';
        display.dataset.subtitleDanmakuCount = String(segments.length);
        resetSubtitleDanmakuScroll(scroll);
        return segments;
    }

    function getSubtitleScrollNode(target) {
        if (target && typeof target.scrollTop === 'number' &&
            typeof target.scrollHeight === 'number') {
            return target;
        }
        if (target && target.scroll) return target.scroll;
        return query(document, '#subtitle-scroll');
    }

    function getSubtitleScrollMax(scroll) {
        if (!scroll) return 0;
        return Math.max(0, (scroll.scrollHeight || 0) - (scroll.clientHeight || 0));
    }

    function isSubtitleScrollScrollable(scroll) {
        return getSubtitleScrollMax(scroll) > 1;
    }

    function updateSubtitleScrollState(target) {
        var scroll = getSubtitleScrollNode(target);
        if (!scroll || !scroll.dataset) return false;
        if (isSubtitleDanmakuScrollActive(scroll)) {
            resetSubtitleDanmakuScroll(scroll);
            return false;
        }
        var scrollable = isSubtitleScrollScrollable(scroll);
        scroll.dataset.subtitleScrollable = scrollable ? 'true' : 'false';
        return scrollable;
    }

    function cancelSubtitleAutoScroll(target) {
        var scroll = getSubtitleScrollNode(target);
        var state = scroll && scroll._nekoSubtitleAutoScroll;
        if (!state) return;
        if (state.timerId !== null && typeof state.timerId !== 'undefined') {
            clearTimeout(state.timerId);
        }
        if (state.frameId !== null && typeof state.frameId !== 'undefined') {
            cancelAnimationFrame(state.frameId);
        }
        scroll._nekoSubtitleAutoScroll = null;
    }

    function scrollSubtitleToBottom(target) {
        var scroll = getSubtitleScrollNode(target);
        if (!scroll) return 0;
        if (isSubtitleDanmakuScrollActive(scroll)) {
            return resetSubtitleDanmakuScroll(scroll);
        }
        cancelSubtitleAutoScroll(scroll);
        updateSubtitleScrollState(scroll);
        scroll.scrollTop = getSubtitleScrollMax(scroll);
        return scroll.scrollTop;
    }

    function requestSubtitleAutoScroll(target, options) {
        var scroll = getSubtitleScrollNode(target);
        if (!scroll) return 0;
        if (isSubtitleDanmakuScrollActive(scroll)) {
            return resetSubtitleDanmakuScroll(scroll);
        }
        if (!updateSubtitleScrollState(scroll)) {
            cancelSubtitleAutoScroll(scroll);
            scroll.scrollTop = 0;
            return 0;
        }

        var lastUserScrollAt = Number(scroll._nekoSubtitleLastUserScrollAt) || 0;
        if (!(options && options.force) &&
            lastUserScrollAt &&
            Date.now() - lastUserScrollAt < AUTO_SCROLL_USER_OVERRIDE_MS) {
            return scroll.scrollTop;
        }

        var maxScrollTop = getSubtitleScrollMax(scroll);
        if (scroll.scrollTop >= maxScrollTop - 1) {
            return scroll.scrollTop;
        }

        var activeState = scroll._nekoSubtitleAutoScroll;
        var speed = Math.max(1, Number(options && options.speedPixelsPerSecond) || AUTO_SCROLL_SPEED_PX_PER_SECOND);
        if (activeState) {
            activeState.speed = speed;
            return scroll.scrollTop;
        }

        var delayMs = Math.max(0, Number(options && options.delayMs));
        if (!Number.isFinite(delayMs)) {
            delayMs = AUTO_SCROLL_DELAY_MS;
        }

        var state = {
            frameId: null,
            timerId: null,
            lastTimestamp: 0,
            speed: speed
        };
        scroll._nekoSubtitleAutoScroll = state;

        function step(timestamp) {
            if (scroll._nekoSubtitleAutoScroll !== state) return;
            if (isSubtitleDanmakuScrollActive(scroll)) {
                resetSubtitleDanmakuScroll(scroll);
                return;
            }
            if (!updateSubtitleScrollState(scroll)) {
                cancelSubtitleAutoScroll(scroll);
                return;
            }
            var targetTop = getSubtitleScrollMax(scroll);
            if (scroll.scrollTop >= targetTop - 1) {
                scroll.scrollTop = targetTop;
                cancelSubtitleAutoScroll(scroll);
                return;
            }
            if (!state.lastTimestamp) {
                state.lastTimestamp = timestamp || 0;
                state.frameId = requestAnimationFrame(step);
                return;
            }
            var elapsedMs = Math.max(0, Math.min(120, (timestamp || 0) - state.lastTimestamp));
            state.lastTimestamp = timestamp || state.lastTimestamp;
            var distance = state.speed * elapsedMs / 1000;
            scroll.scrollTop = Math.min(targetTop, scroll.scrollTop + distance);
            state.frameId = requestAnimationFrame(step);
        }

        state.timerId = setTimeout(function() {
            if (scroll._nekoSubtitleAutoScroll !== state) return;
            state.timerId = null;
            state.frameId = requestAnimationFrame(step);
        }, delayMs);

        return scroll.scrollTop;
    }

    function getWheelScrollDelta(e, scroll) {
        if (!e) return 0;
        var delta = Number(e.deltaY) || 0;
        if (!delta && e.shiftKey) {
            delta = Number(e.deltaX) || 0;
        }
        if (!delta) return 0;
        if (e.deltaMode === 1) {
            delta *= 32;
        } else if (e.deltaMode === 2) {
            delta *= Math.max(1, scroll && scroll.clientHeight ? scroll.clientHeight : 1);
        }
        return delta;
    }

    function attachSubtitleScroll(refs) {
        var scroll = refs && refs.scroll;
        if (!scroll) return function() {};
        var mutationObserver = null;
        var resizeObserver = null;
        var scheduleUpdateId = null;

        function scheduleScrollStateUpdate() {
            if (scheduleUpdateId !== null) return;
            scheduleUpdateId = setTimeout(function() {
                scheduleUpdateId = null;
                updateSubtitleScrollState(scroll);
            }, 0);
        }

        var onWheel = function(e) {
            if (!updateSubtitleScrollState(scroll)) return;
            var delta = getWheelScrollDelta(e, scroll);
            if (!delta) return;
            var maxScrollTop = getSubtitleScrollMax(scroll);
            var nextScrollTop = Math.max(0, Math.min(maxScrollTop, scroll.scrollTop + delta));
            if (Math.abs(nextScrollTop - scroll.scrollTop) < 1) return;
            cancelSubtitleAutoScroll(scroll);
            scroll._nekoSubtitleLastUserScrollAt = Date.now();
            scroll.scrollTop = nextScrollTop;
            if (e.preventDefault) e.preventDefault();
            if (e.stopPropagation) e.stopPropagation();
        };

        updateSubtitleScrollState(scroll);
        if (window.MutationObserver) {
            mutationObserver = new MutationObserver(scheduleScrollStateUpdate);
            mutationObserver.observe(scroll, {
                childList: true,
                characterData: true,
                subtree: true
            });
        }
        if (window.ResizeObserver) {
            resizeObserver = new ResizeObserver(scheduleScrollStateUpdate);
            resizeObserver.observe(scroll);
        }
        scroll.addEventListener('wheel', onWheel, { passive: false });
        return function() {
            if (scheduleUpdateId !== null) {
                clearTimeout(scheduleUpdateId);
                scheduleUpdateId = null;
            }
            cancelSubtitleAutoScroll(scroll);
            if (mutationObserver) mutationObserver.disconnect();
            if (resizeObserver) resizeObserver.disconnect();
            scroll.removeEventListener('wheel', onWheel, { passive: false });
        };
    }

    function applySettingsToUi(refs, state, options) {
        if (!refs || !refs.display) return;
        var host = options && options.host ? options.host : 'web';
        var passthroughEnabled = state.subtitleInteractionPassthrough !== false;
        refs.display.dataset.subtitlePanelLocked = state.subtitlePanelLocked ? 'true' : 'false';
        refs.display.dataset.subtitleInteractionPassthrough = passthroughEnabled ? 'true' : 'false';
        refs.display.dataset.subtitleColorScheme = normalizeSubtitleColorScheme(state.subtitleColorScheme);
        if (!refs.display.dataset.subtitlePanelState) {
            refs.display.dataset.subtitlePanelState = 'clean';
        }
        applyBackgroundOpacity(refs.display, state.subtitleOpacity);
        applySubtitlePanelBounds(refs.display, state.subtitlePanelBounds, {
            host: host,
            fontSize: state.subtitleFontSize
        });
        if (host === 'web') {
            applyWebPanelPosition(refs, state.subtitlePanelPosition);
        }
        if (refs.langSelect) {
            refs.langSelect.value = state.userLanguage;
        }
        if (refs.opacitySlider) {
            refs.opacitySlider.value = String(state.subtitleOpacity);
            if (refs.opacitySlider.style && typeof refs.opacitySlider.style.setProperty === 'function') {
                refs.opacitySlider.style.setProperty('--p', state.subtitleOpacity + '%');
            }
        }
        if (refs.opacityValue) {
            refs.opacityValue.textContent = state.subtitleOpacity + '%';
        }
        if (refs.fontSizeSelect) {
            refs.fontSizeSelect.value = String(normalizeSubtitleFontSize(state.subtitleFontSize));
        }
        if (refs.colorSchemeSelect) {
            var resolvedScheme = normalizeSubtitleColorScheme(state.subtitleColorScheme);
            refs.colorSchemeSelect.value = resolvedScheme;
            if (refs.colorSchemeSelect.parentElement &&
                refs.colorSchemeSelect.parentElement.classList &&
                refs.colorSchemeSelect.parentElement.classList.contains('subtitle-select-wrap')) {
                refs.colorSchemeSelect.parentElement.dataset.subtitleColorScheme = resolvedScheme;
            }
        }
        if (refs.danmakuModeBtn) {
            refs.danmakuModeBtn.checked = !!state.subtitleDanmakuMode;
            if (!state.subtitleDanmakuMode &&
                window.NekoUI &&
                typeof window.NekoUI.cancelFlash === 'function' &&
                refs.danmakuModeBtn.classList &&
                refs.danmakuModeBtn.classList.contains('is-just-lit')) {
                window.NekoUI.cancelFlash(refs.danmakuModeBtn);
            }
        }
    }

    function applyUiLabels(refs, state) {
        if (!refs) return;
        var locale = state && state.uiLocale ? state.uiLocale : getCurrentUiLocale();
        if (refs.labels && refs.labels.length) {
            refs.labels.forEach(function(label) {
                var key = label && label.dataset ? label.dataset.subtitleLabel : '';
                if (!key) return;
                var text = getUiText(key, locale);
                if (!text) return;
                var textNode = label.querySelector ? label.querySelector('.subtitle-settings-label-text') : null;
                if (textNode) {
                    textNode.textContent = text;
                } else {
                    label.textContent = text;
                }
            });
        }
        if (refs.settingsTitle) {
            var titleKey = refs.settingsTitle.dataset ? (refs.settingsTitle.dataset.subtitleTitle || 'settingsBtn') : 'settingsBtn';
            var titleText = getUiText(titleKey, locale);
            if (titleText) {
                refs.settingsTitle.textContent = titleText;
            }
        }
        if (refs.settingsBtn) {
            applyUiTextAttribute(refs.settingsBtn, 'title', 'settingsBtn', locale);
            applyUiTextAttribute(refs.settingsBtn, 'aria-label', 'settingsBtn', locale);
        }
        if (refs.lockBtn) {
            var lockKey = state && state.subtitlePanelLocked ? 'unlockPosition' : 'lockPosition';
            applyUiTextAttribute(refs.lockBtn, 'title', lockKey, locale);
            applyUiTextAttribute(refs.lockBtn, 'aria-label', lockKey, locale);
        }
        if (refs.closeBtn) {
            applyUiTextAttribute(refs.closeBtn, 'title', 'closePanel', locale);
            applyUiTextAttribute(refs.closeBtn, 'aria-label', 'closePanel', locale);
        }
        if (refs.langSelect) {
            applyUiTextAttribute(refs.langSelect, 'title', 'targetLang', locale);
        }
        if (refs.opacitySlider) {
            applyUiTextAttribute(refs.opacitySlider, 'title', 'opacity', locale);
        }
        if (refs.fontSizeSelect) {
            applyUiTextAttribute(refs.fontSizeSelect, 'title', 'fontSize', locale);
            Array.prototype.forEach.call(refs.fontSizeSelect.options || [], function(option) {
                var key = option && option.dataset ? option.dataset.subtitleFontSizeLabel : '';
                if (!key) return;
                var text = getUiText(key, locale);
                if (text) option.textContent = text;
            });
        }
        if (refs.colorSchemeSelect) {
            applyUiTextAttribute(refs.colorSchemeSelect, 'title', 'colorScheme', locale);
            Array.prototype.forEach.call(refs.colorSchemeSelect.options || [], function(option) {
                var key = option && option.dataset ? option.dataset.subtitleColorSchemeLabel : '';
                if (!key) return;
                var text = getUiText(key, locale);
                if (text) option.textContent = text;
            });
        }
        if (refs.danmakuModeBtn) {
            applyUiTextAttribute(refs.danmakuModeBtn, 'title', 'danmakuMode', locale);
            applyUiTextAttribute(refs.danmakuModeBtn, 'aria-label', 'danmakuMode', locale);
        }
        if (refs.text) {
            var placeholderLocale = normalizeUiLocale(state && state.userLanguage ? state.userLanguage : locale);
            refs.text.setAttribute('data-subtitle-placeholder', getUiFallbackText('emptyHint', placeholderLocale));
        }
    }

    function applyLockButtonIcon(lockBtn, locked) {
        if (!lockBtn) return;
        var svg = lockBtn.querySelector ? lockBtn.querySelector('svg') : null;
        var path = svg && svg.querySelector ? svg.querySelector('path') : null;
        if (!svg) {
            svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
            svg.setAttribute('viewBox', '0 0 24 24');
            svg.setAttribute('fill', 'currentColor');
            svg.setAttribute('width', '14');
            svg.setAttribute('height', '14');
            svg.setAttribute('aria-hidden', 'true');
            lockBtn.appendChild(svg);
        }
        if (!path) {
            path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
            svg.appendChild(path);
        }
        lockBtn.dataset.subtitleLockIcon = locked ? 'locked' : 'unlocked';
        path.setAttribute('d', locked ? LOCK_ICON_PATH : UNLOCK_ICON_PATH);
    }

    function measureSubtitleLayout(options) {
        options = options || {};
        var text = String(options.text || '');
        var mode = options.mode || 'window';
        var bounds = getPanelBounds(options.panelBounds);
        var baseFont = options.baseFont || DEFAULT_SUBTITLE_FONT_SIZE;
        var minFont = options.minFont || 12;
        var targetTextEl = options.textEl || (typeof document !== 'undefined' ? document.getElementById('subtitle-text') : null);
        var computedText = (targetTextEl && typeof window !== 'undefined' && typeof window.getComputedStyle === 'function')
            ? window.getComputedStyle(targetTextEl)
            : null;
        var fontFamily = options.fontFamily
            || (computedText && computedText.fontFamily)
            || 'var(--nk-font-voice-hand, "Noto Sans SC", system-ui, sans-serif)';
        var fontWeight = options.fontWeight
            || (computedText && computedText.fontWeight)
            || '400';
        var maxWidth = options.maxWidth || bounds.width;
        var minHeight = options.minHeight || bounds.height;
        var maxHeight = options.maxHeight || Math.max(minHeight, options.availableHeight || bounds.height);
        var width = mode === 'window' ? maxWidth : (options.availableWidth || maxWidth);
        var node;
        var fontSize = baseFont;
        var finalHeight = minHeight;

        if (!document.body) {
            return { width: width, height: minHeight, fontSize: baseFont };
        }
        if (!text.trim()) {
            return { width: width, height: minHeight, fontSize: baseFont };
        }

        node = document.createElement(mode === 'window' ? 'div' : 'span');
        node.style.position = 'absolute';
        node.style.visibility = 'hidden';
        node.style.left = '-9999px';
        node.style.top = '-9999px';
        node.style.boxSizing = 'border-box';
        node.style.display = 'block';
        node.style.fontSize = baseFont + 'px';
        node.style.fontWeight = String(fontWeight);
        node.style.lineHeight = '1.5';
        node.style.fontFamily = fontFamily;
        node.style.whiteSpace = 'nowrap';
        if (mode === 'window') {
            node.style.padding = '12px 86px 12px 24px';
        }
        node.textContent = text;
        document.body.appendChild(node);

        if (mode === 'window') {
            width = Math.max(MIN_PANEL_WIDTH, Math.min(node.offsetWidth + 8, maxWidth));
            node.style.width = width + 'px';
        } else {
            width = Math.max(0, options.availableWidth || Math.max(0, maxWidth - PANEL_TEXT_HORIZONTAL_RESERVE));
            node.style.maxWidth = width + 'px';
            node.style.width = width + 'px';
        }
        node.style.whiteSpace = 'normal';
        node.style.overflowWrap = 'break-word';

        while (fontSize > minFont) {
            var overflowHeight = mode === 'window'
                ? node.offsetHeight + 60
                : node.offsetHeight;
            if (overflowHeight <= maxHeight) {
                break;
            }
            fontSize -= 1;
            node.style.fontSize = fontSize + 'px';
        }

        finalHeight = mode === 'window'
            ? Math.max(minHeight, Math.min(maxHeight, node.offsetHeight + 60))
            : Math.max(minHeight, node.offsetHeight);
        document.body.removeChild(node);

        return {
            width: mode === 'window' ? width : maxWidth,
            height: finalHeight,
            fontSize: fontSize
        };
    }

    function clampPanelPosition(refs, position) {
        if (!refs || !refs.display || !position) return null;
        var rect = refs.display.getBoundingClientRect ? refs.display.getBoundingClientRect() : null;
        var state = getSettings();
        var bounds = getPanelBounds(state.subtitlePanelBounds);
        var targetWidth = Number(refs.display.dataset ? refs.display.dataset.subtitlePanelWidth : 0);
        var targetHeight = Number(refs.display.dataset ? refs.display.dataset.subtitlePanelHeight : 0);
        var width = (Number.isFinite(targetWidth) && targetWidth > 0 ? targetWidth : 0) ||
            refs.display.offsetWidth || (rect ? rect.width : 0) || Math.min(bounds.width, window.innerWidth);
        var height = (Number.isFinite(targetHeight) && targetHeight > 0 ? targetHeight : 0) ||
            refs.display.offsetHeight || (rect ? rect.height : 0) || bounds.height;
        var maxX = Math.max(0, window.innerWidth - width);
        var maxY = Math.max(0, window.innerHeight - height);
        return {
            left: Math.max(0, Math.min(Number(position.left) || 0, maxX)),
            top: Math.max(0, Math.min(Number(position.top) || 0, maxY)),
            coordinateSpace: 'viewport'
        };
    }

    function clearWebPanelPosition(refs) {
        if (!refs || !refs.display) return;
        refs.display.style.left = '';
        refs.display.style.top = '';
        refs.display.style.bottom = '';
        refs.display.style.transform = '';
        refs.display.style.animation = '';
        delete refs.display.dataset.subtitlePositioned;
    }

    function applyWebPanelPosition(refs, position) {
        if (!refs || !refs.display) return null;
        var clamped = clampPanelPosition(refs, position);
        if (!clamped) {
            clearWebPanelPosition(refs);
            return null;
        }
        refs.display.style.left = clamped.left + 'px';
        refs.display.style.top = clamped.top + 'px';
        refs.display.style.bottom = 'auto';
        refs.display.style.transform = 'none';
        refs.display.style.animation = 'none';
        refs.display.dataset.subtitlePositioned = 'true';
        return clamped;
    }

    function attachWebDrag(refs) {
        if (!refs.display) return function() {};

        var isDragging = false;
        var pendingDrag = false;
        var currentPosition = null;
        var startX = 0;
        var startY = 0;
        var initialX = 0;
        var initialY = 0;

        function isPanelLocked() {
            return !!getSettings().subtitlePanelLocked;
        }

        function canStartDrag(target) {
            if (isPanelLocked()) return false;
            if (target && target.dataset && target.dataset.resizeDir) return false;
            if (refs.settingsPanel && refs.settingsPanel.contains(target)) return false;
            if (refs.panelControls && refs.panelControls.contains(target)) return false;
            if (refs.settingsBtn && refs.settingsBtn.contains(target)) return false;
            return true;
        }

        function handleMouseMove(e) {
            if (!pendingDrag && !isDragging) return;
            e.preventDefault();
            if (isPanelLocked()) {
                handleMouseUp();
                return;
            }

            var dx = e.clientX - startX;
            var dy = e.clientY - startY;
            if (!isDragging) {
                if (Math.abs(dx) < 4 && Math.abs(dy) < 4) return;
                isDragging = true;
                pendingDrag = false;
                refs.display.style.animation = 'none';
                refs.display.style.transition = 'none';
                refs.display.classList.add('dragging');
                refs.display.style.transform = 'none';
                refs.display.style.left = initialX + 'px';
                refs.display.style.top = initialY + 'px';
                refs.display.style.bottom = 'auto';
            }

            currentPosition = applyWebPanelPosition(refs, {
                left: initialX + dx,
                top: initialY + dy,
                coordinateSpace: 'viewport'
            });
        }

        function handleMouseUp() {
            if (!pendingDrag && !isDragging) return;
            var shouldPersist = isDragging && currentPosition;
            pendingDrag = false;
            isDragging = false;
            document.body.style.userSelect = '';
            refs.display.classList.remove('dragging');
            refs.display.style.transition = '';
            document.removeEventListener('mousemove', handleMouseMove);
            document.removeEventListener('mouseup', handleMouseUp);
            if (shouldPersist) {
                updateSettings({ subtitlePanelPosition: currentPosition }, { source: 'subtitle-ui-drag' });
            }
        }

        function beginDrag(e) {
            if (!canStartDrag(e.target)) return;
            if (typeof e.button === 'number' && e.button !== 0) return;
            pendingDrag = true;
            document.body.style.userSelect = 'none';
            var rect = refs.display.getBoundingClientRect();
            startX = e.clientX;
            startY = e.clientY;
            initialX = rect.left;
            initialY = rect.top;
            currentPosition = null;
            document.addEventListener('mousemove', handleMouseMove);
            document.addEventListener('mouseup', handleMouseUp);
        }

        function beginTouchDrag(e) {
            if (!e.touches || !e.touches.length) return;
            var touch = e.touches[0];
            beginDrag({
                target: e.target,
                button: 0,
                clientX: touch.clientX,
                clientY: touch.clientY
            });
        }

        function handleTouchMove(e) {
            if (!e.touches || !e.touches.length) return;
            var touch = e.touches[0];
            handleMouseMove({
                preventDefault: function() { e.preventDefault(); },
                clientX: touch.clientX,
                clientY: touch.clientY
            });
        }

        function fitPanelToViewport() {
            var state = getSettings();
            applySubtitlePanelBounds(refs.display, state.subtitlePanelBounds, {
                host: 'web',
                fontSize: state.subtitleFontSize
            });
            if (!state.subtitlePanelPosition) return;
            var clamped = applyWebPanelPosition(refs, state.subtitlePanelPosition);
            if (clamped && !samePanelPosition(clamped, state.subtitlePanelPosition)) {
                updateSettings({ subtitlePanelPosition: clamped }, { source: 'subtitle-ui-position-clamp' });
            }
        }

        function onDisplayMouseDown(e) {
            beginDrag(e);
        }

        function onDisplayTouchStart(e) {
            if (!canStartDrag(e.target)) return;
            beginTouchDrag(e);
        }

        fitPanelToViewport();
        refs.display.addEventListener('mousedown', onDisplayMouseDown);
        refs.display.addEventListener('touchstart', onDisplayTouchStart, { passive: false });
        document.addEventListener('touchmove', handleTouchMove, { passive: false });
        document.addEventListener('touchend', handleMouseUp);
        document.addEventListener('touchcancel', handleMouseUp);
        window.addEventListener('resize', fitPanelToViewport);
        window.addEventListener('orientationchange', fitPanelToViewport);

        return function detachWebDrag() {
            handleMouseUp();
            refs.display.removeEventListener('mousedown', onDisplayMouseDown);
            refs.display.removeEventListener('touchstart', onDisplayTouchStart, { passive: false });
            document.removeEventListener('touchmove', handleTouchMove, { passive: false });
            document.removeEventListener('touchend', handleMouseUp);
            document.removeEventListener('touchcancel', handleMouseUp);
            window.removeEventListener('resize', fitPanelToViewport);
            window.removeEventListener('orientationchange', fitPanelToViewport);
            document.removeEventListener('mousemove', handleMouseMove);
            document.removeEventListener('mouseup', handleMouseUp);
        };
    }

    function attachWindowDrag(refs, options) {
        var api = options && options.api;
        if (!refs.display || !api) return function() {};

        var isDragging = false;

        function isPanelLocked() {
            return !!getSettings().subtitlePanelLocked;
        }

        function isLinuxSubtitleHost() {
            return document.body && document.body.classList.contains('subtitle-linux-host');
        }

        function bounceBackIfNeeded() {
            try {
                if (isLinuxSubtitleHost()) return;
                if (typeof window.screenX !== 'number') return;
                var margin = 30;
                var x = window.screenX;
                var y = window.screenY;
                var width = window.outerWidth;
                var height = window.outerHeight;
                var moved = false;

                if (!width || !height) return;
                if (x < 0) { x = 0; moved = true; }
                if (y < 0) { y = 0; moved = true; }
                if (x + width - margin > screen.availWidth) {
                    x = Math.max(0, screen.availWidth - width);
                    moved = true;
                }
                if (y + height - margin > screen.availHeight) {
                    y = Math.max(0, screen.availHeight - height);
                    moved = true;
                }
                if (moved) window.moveTo(x, y);
            } catch (_) {}
        }

        function canStartDrag(target) {
            if (isPanelLocked()) return false;
            if (target && target.dataset && target.dataset.resizeDir) return false;
            if (refs.settingsPanel && refs.settingsPanel.contains(target)) return false;
            if (refs.panelControls && refs.panelControls.contains(target)) return false;
            if (refs.settingsBtn && refs.settingsBtn.contains(target)) return false;
            return true;
        }

        function startDrag(e) {
            if (!canStartDrag(e.target)) return;
            isDragging = true;
            if (typeof api.dragStart === 'function') {
                api.dragStart();
            }
            if (e.preventDefault) e.preventDefault();
        }

        function stopDrag() {
            if (!isDragging) return;
            isDragging = false;
            if (typeof api.dragStop === 'function') {
                api.dragStop();
            }
            bounceBackIfNeeded();
        }

        function onDisplayMouseDown(e) {
            startDrag(e);
        }

        function onDisplayTouchStart(e) {
            startDrag(e);
        }

        refs.display.addEventListener('mousedown', onDisplayMouseDown);
        refs.display.addEventListener('touchstart', onDisplayTouchStart, { passive: false });
        document.addEventListener('mouseup', stopDrag);
        document.addEventListener('touchend', stopDrag);
        document.addEventListener('touchcancel', stopDrag);
        window.addEventListener('focus', bounceBackIfNeeded);
        window.addEventListener('resize', bounceBackIfNeeded);

        return function detachWindowDrag() {
            stopDrag();
            refs.display.classList.remove('dragging');
            refs.display.removeEventListener('mousedown', onDisplayMouseDown);
            refs.display.removeEventListener('touchstart', onDisplayTouchStart, { passive: false });
            document.removeEventListener('mouseup', stopDrag);
            document.removeEventListener('touchend', stopDrag);
            document.removeEventListener('touchcancel', stopDrag);
            window.removeEventListener('focus', bounceBackIfNeeded);
            window.removeEventListener('resize', bounceBackIfNeeded);
        };
    }

    function getResizeCursor(dir) {
        if (dir === 'n' || dir === 's') return 'ns-resize';
        if (dir === 'e' || dir === 'w') return 'ew-resize';
        if (dir === 'ne' || dir === 'sw') return 'nesw-resize';
        return 'nwse-resize';
    }

    function calculateResizeBounds(start, dir, clientX, clientY, limits) {
        var dx = clientX - start.x;
        var dy = clientY - start.y;
        var left = start.left;
        var top = start.top;
        var width = start.width;
        var height = start.height;

        if (dir.indexOf('e') !== -1) {
            width = Math.max(MIN_PANEL_WIDTH, start.width + dx);
        }
        if (dir.indexOf('s') !== -1) {
            height = Math.max(MIN_PANEL_HEIGHT, start.height + dy);
        }
        if (dir.indexOf('w') !== -1) {
            width = Math.max(MIN_PANEL_WIDTH, start.width - dx);
            left = start.left + start.width - width;
        }
        if (dir.indexOf('n') !== -1) {
            height = Math.max(MIN_PANEL_HEIGHT, start.height - dy);
            top = start.top + start.height - height;
        }

        if (limits && limits.clampToViewport) {
            if (left < 0) {
                width = Math.max(MIN_PANEL_WIDTH, width + left);
                left = 0;
            }
            if (top < 0) {
                height = Math.max(MIN_PANEL_HEIGHT, height + top);
                top = 0;
            }
            if (left + width > limits.width) {
                width = Math.max(MIN_PANEL_WIDTH, limits.width - left);
            }
            if (top + height > limits.height) {
                height = Math.max(MIN_PANEL_HEIGHT, limits.height - top);
            }
        }

        return {
            bounds: getPanelBounds({ width: width, height: height }),
            position: {
                left: Math.max(0, Math.round(left)),
                top: Math.max(0, Math.round(top)),
                coordinateSpace: 'viewport'
            }
        };
    }

    function attachPanelResize(refs, options) {
        if (!refs.display || !refs.resizeHandles || !refs.resizeHandles.length) {
            return function() {};
        }

        var api = options && options.api;
        var host = options && options.host ? options.host : 'web';
        var windowEdgeInset = host === 'window' ? Math.max(0, Number(options && options.windowEdgeInset) || 0) : 0;
        var resizeState = null;

        function isPanelLocked() {
            return !!getSettings().subtitlePanelLocked;
        }

        function getStartMetrics(e, dir) {
            var rect = refs.display.getBoundingClientRect();
            var bounds = getPanelBounds({
                width: rect.width || refs.display.offsetWidth,
                height: rect.height || refs.display.offsetHeight
            });
            if (host === 'window') {
                return {
                    dir: dir,
                    x: e.clientX,
                    y: e.clientY,
                    left: typeof window.screenX === 'number' ? window.screenX : 0,
                    top: typeof window.screenY === 'number' ? window.screenY : 0,
                    width: bounds.width,
                    height: bounds.height
                };
            }
            return {
                dir: dir,
                x: e.clientX,
                y: e.clientY,
                left: rect.left,
                top: rect.top,
                width: bounds.width,
                height: bounds.height
            };
        }

        function applyResize(result, persist) {
            applySubtitlePanelBounds(refs.display, result.bounds, { host: host });
            if (host === 'web') {
                applyWebPanelPosition(refs, result.position);
            } else if (api) {
                if (typeof api.setPosition === 'function' &&
                    (resizeState.dir.indexOf('n') !== -1 || resizeState.dir.indexOf('w') !== -1)) {
                    api.setPosition(result.position.left, result.position.top);
                }
                if (typeof api.setSize === 'function') {
                    api.setSize(
                        result.bounds.width + windowEdgeInset * 2,
                        result.bounds.height + windowEdgeInset * 2,
                        {
                            panelBounds: result.bounds
                        }
                    );
                }
            }
            if (!persist) return;
            var patch = { subtitlePanelBounds: result.bounds };
            if (host === 'web') {
                patch.subtitlePanelPosition = result.position;
            }
            var nextState = updateSettings(patch, { source: 'subtitle-ui-resize' });
            if (typeof options.propagateSetting === 'function') {
                options.propagateSetting({
                    type: 'bounds',
                    value: result.bounds,
                    patch: { subtitlePanelBounds: result.bounds },
                    state: nextState
                });
            }
        }

        function updateResize(clientX, clientY, persist) {
            if (!resizeState) return;
            resizeState.lastX = clientX;
            resizeState.lastY = clientY;
            var result = calculateResizeBounds(resizeState, resizeState.dir, clientX, clientY, {
                clampToViewport: host === 'web',
                width: window.innerWidth,
                height: window.innerHeight
            });
            applyResize(result, persist);
        }

        function onMove(e) {
            if (!resizeState) return;
            e.preventDefault();
            updateResize(e.clientX, e.clientY, false);
        }

        function onTouchMove(e) {
            if (!resizeState || !e.touches || !e.touches.length) return;
            e.preventDefault();
            updateResize(e.touches[0].clientX, e.touches[0].clientY, false);
        }

        function endResize(e) {
            if (!resizeState) return;
            var clientX = e && typeof e.clientX === 'number' ? e.clientX : resizeState.lastX;
            var clientY = e && typeof e.clientY === 'number' ? e.clientY : resizeState.lastY;
            if ((typeof clientX !== 'number' || typeof clientY !== 'number') &&
                e && e.changedTouches && e.changedTouches.length) {
                clientX = e.changedTouches[0].clientX;
                clientY = e.changedTouches[0].clientY;
            }
            if (typeof clientX !== 'number') clientX = resizeState.x;
            if (typeof clientY !== 'number') clientY = resizeState.y;
            document.body.style.userSelect = '';
            document.body.style.cursor = '';
            refs.display.classList.remove('resizing');
            refs.display.style.transition = '';
            updateResize(clientX, clientY, true);
            resizeState = null;
            document.removeEventListener('mousemove', onMove);
            document.removeEventListener('mouseup', endResize);
            document.removeEventListener('touchmove', onTouchMove, { passive: false });
            document.removeEventListener('touchend', endResize);
            document.removeEventListener('touchcancel', endResize);
        }

        function beginResize(e, dir) {
            if (isPanelLocked()) return;
            if (typeof e.button === 'number' && e.button !== 0) return;
            resizeState = getStartMetrics(e, dir);
            resizeState.lastX = resizeState.x;
            resizeState.lastY = resizeState.y;
            refs.display.classList.add('resizing');
            refs.display.style.transition = 'none';
            document.body.style.userSelect = 'none';
            document.body.style.cursor = getResizeCursor(dir);
            if (e.preventDefault) e.preventDefault();
            if (e.stopPropagation) e.stopPropagation();
            document.addEventListener('mousemove', onMove);
            document.addEventListener('touchmove', onTouchMove, { passive: false });
            document.addEventListener('mouseup', endResize);
            document.addEventListener('touchend', endResize);
            document.addEventListener('touchcancel', endResize);
        }

        refs.resizeHandles.forEach(function(handle) {
            var dir = handle.dataset.resizeDir || 'se';
            var onMouseDown = function(e) { beginResize(e, dir); };
            var onTouchStart = function(e) {
                if (!e.touches || !e.touches.length) return;
                beginResize({
                    target: e.target,
                    button: 0,
                    clientX: e.touches[0].clientX,
                    clientY: e.touches[0].clientY,
                    preventDefault: function() { e.preventDefault(); },
                    stopPropagation: function() { e.stopPropagation(); }
                }, dir);
            };
            handle.addEventListener('mousedown', onMouseDown);
            handle.addEventListener('touchstart', onTouchStart, { passive: false });
            handle._nekoSubtitleResizeCleanup = function() {
                handle.removeEventListener('mousedown', onMouseDown);
                handle.removeEventListener('touchstart', onTouchStart, { passive: false });
            };
        });

        return function detachPanelResize() {
            if (resizeState) {
                endResize({
                    clientX: resizeState.lastX,
                    clientY: resizeState.lastY
                });
            } else {
                document.body.style.userSelect = '';
                document.body.style.cursor = '';
                refs.display.classList.remove('resizing');
                refs.display.style.transition = '';
            }
            refs.resizeHandles.forEach(function(handle) {
                if (typeof handle._nekoSubtitleResizeCleanup === 'function') {
                    handle._nekoSubtitleResizeCleanup();
                    delete handle._nekoSubtitleResizeCleanup;
                }
            });
            document.removeEventListener('mousemove', onMove);
            document.removeEventListener('mouseup', endResize);
            document.removeEventListener('touchmove', onTouchMove, { passive: false });
            document.removeEventListener('touchend', endResize);
            document.removeEventListener('touchcancel', endResize);
        };
    }

    function initSubtitleUI(options) {
        options = options || {};
        var refs = getSubtitleRefs(options.root || document);
        var cleanupFns = [];
        var state = getSettings();
        var controlsHideTimer = null;
        var panelState = normalizePanelState((getRenderState() || {}).subtitlePanelState);
        var externalSettingsOpen = false;

        if (!refs.display) {
            return null;
        }

        // 独立字幕窗口与设置窗口和其它独立页面一样异步加载统一 i18next。
        // settingsState 可能在 i18next 完成前已由模板默认 lang 创建；挂载时先与
        // 当前权威语言对齐，避免错过此前已发生的 languageChanged 事件。
        var mountedUiLocale = getCurrentUiLocale();
        if (mountedUiLocale !== state.uiLocale) {
            state = updateSettings({ uiLocale: mountedUiLocale }, {
                persist: false,
                source: 'subtitle-ui-locale-init'
            });
        }

        function notifyPanelStateChanged(source) {
            if (typeof options.onSettingsApplied === 'function') {
                options.onSettingsApplied(getSettings(), refs, {
                    changedKeys: ['subtitlePanelState'],
                    source: source || 'subtitle-ui-panel-state'
                });
            }
        }

        function applyPanelState(nextState, source) {
            var previousState = panelState;
            panelState = normalizePanelState(nextState);
            refs.display.dataset.subtitlePanelState = panelState;
            if (refs.panelControls) {
                refs.panelControls.setAttribute('aria-hidden', panelState === 'clean' ? 'true' : 'false');
            }
            if (refs.settingsBtn) {
                refs.settingsBtn.setAttribute('aria-expanded', panelState === 'settings' ? 'true' : 'false');
            }
            if (previousState === panelState && source !== 'subtitle-ui-init') {
                return;
            }
            updateRenderState({ subtitlePanelState: panelState }, {
                source: source || 'subtitle-ui-panel-state'
            });
            notifyPanelStateChanged(source);
        }

        function clearControlsHideTimer() {
            if (controlsHideTimer) {
                clearTimeout(controlsHideTimer);
                controlsHideTimer = null;
            }
        }

        function isInlineSettingsOpen() {
            return !!(refs.settingsPanel && !refs.settingsPanel.classList.contains('hidden'));
        }

        function isSettingsOpen() {
            return externalSettingsOpen || isInlineSettingsOpen();
        }

        function hasFocusWithinPanel() {
            return !!(document.activeElement && refs.display.contains(document.activeElement));
        }

        function blurFocusWithinPanel() {
            var active = document.activeElement;
            if (active && refs.display.contains(active) && typeof active.blur === 'function') {
                active.blur();
            }
        }

        function isPointInsidePanel(e) {
            if (!e || !refs.display || typeof refs.display.getBoundingClientRect !== 'function') return false;
            var x = Number(e.clientX);
            var y = Number(e.clientY);
            if (!Number.isFinite(x) || !Number.isFinite(y)) return false;
            var rect = refs.display.getBoundingClientRect();
            return rect.width > 0 && rect.height > 0 &&
                x >= rect.left && x <= rect.right &&
                y >= rect.top && y <= rect.bottom;
        }

        function showControls(source) {
            clearControlsHideTimer();
            if (panelState !== 'settings') {
                applyPanelState('controls', source || 'subtitle-ui-controls');
            }
        }

        function scheduleClean(source) {
            clearControlsHideTimer();
            if (isSettingsOpen()) return;
            controlsHideTimer = setTimeout(function() {
                controlsHideTimer = null;
                if (isSettingsOpen()) return;
                if (panelPointerInside) return;
                if (refs.display.matches && refs.display.matches(':hover')) return;
                if (hasFocusWithinPanel()) return;
                applyPanelState('clean', source || 'subtitle-ui-clean');
            }, CONTROLS_HIDE_DELAY_MS);
        }

        function openSettings(source) {
            if (typeof options.openExternalSettings === 'function') {
                clearControlsHideTimer();
                externalSettingsOpen = true;
                applyPanelState('settings', source || 'subtitle-ui-settings-open');
                options.openExternalSettings(getSettings(), refs, {
                    source: source || 'subtitle-ui-settings-open'
                });
                if (refs.settingsBtn && typeof refs.settingsBtn.blur === 'function') {
                    refs.settingsBtn.blur();
                }
                return;
            }
            if (!refs.settingsPanel) return;
            clearControlsHideTimer();
            refs.settingsPanel.classList.remove('hidden');
            applyPanelState('settings', source || 'subtitle-ui-settings-open');
        }

        function closeSettings(source, nextPanelState) {
            var wasExternalSettingsOpen = externalSettingsOpen;
            if (wasExternalSettingsOpen && typeof options.closeExternalSettings === 'function') {
                externalSettingsOpen = false;
                options.closeExternalSettings({
                    source: source || 'subtitle-ui-settings-close'
                });
            } else {
                externalSettingsOpen = false;
            }
            if (refs.settingsPanel) {
                refs.settingsPanel.classList.add('hidden');
            }
            applyPanelState(nextPanelState || 'controls', source || 'subtitle-ui-settings-close');
            blurFocusWithinPanel();
            if (wasExternalSettingsOpen && nextPanelState !== 'clean') {
                scheduleClean(source || 'subtitle-ui-settings-close');
            }
        }

        function hasHostCloseBridge() {
            return !!(options.api && typeof options.api.changeSettings === 'function');
        }

        function hideLocalPanelAfterClose(source) {
            refs.display.classList.remove('show');
            refs.display.classList.add('hidden');
            updateRenderState({
                visible: false,
                subtitleEnabled: false
            }, {
                source: source || 'subtitle-ui-close-local'
            });
        }

        function applyState(nextState, detail) {
            applySettingsToUi(refs, nextState, options);
            applyUiLabels(refs, nextState);
            if (!refs.display.dataset.subtitlePanelState) {
                refs.display.dataset.subtitlePanelState = panelState;
            }
            if (refs.lockBtn) {
                refs.lockBtn.setAttribute('aria-pressed', nextState.subtitlePanelLocked ? 'true' : 'false');
                applyLockButtonIcon(refs.lockBtn, !!nextState.subtitlePanelLocked);
            }
            if (typeof options.onSettingsApplied === 'function') {
                options.onSettingsApplied(nextState, refs, detail || { changedKeys: [], source: 'init' });
            }
        }

        function wrapSelectControl(selectEl, extraClass) {
            if (!selectEl || !selectEl.parentElement || !document.createElement) return;
            var parent = selectEl.parentElement;
            if (parent.classList && parent.classList.contains('subtitle-select-wrap')) {
                if (extraClass) parent.classList.add(extraClass);
                return;
            }
            if (!parent.classList || !parent.classList.contains('subtitle-settings-row')) return;
            var wrap = document.createElement('span');
            wrap.className = extraClass ? ('subtitle-select-wrap ' + extraClass) : 'subtitle-select-wrap';
            parent.insertBefore(wrap, selectEl);
            wrap.appendChild(selectEl);
        }

        function enhanceSubtitleControls() {
            if (refs.text && refs.text.classList) {
                refs.text.classList.add('nk-voice');
            }
            if (refs.settingsPanel && refs.settingsPanel.classList) {
                refs.settingsPanel.classList.add('nk-glass--sky');
            }
            wrapSelectControl(refs.langSelect, '');
            wrapSelectControl(refs.fontSizeSelect, '');
            wrapSelectControl(refs.colorSchemeSelect, 'subtitle-select-wrap--color');
            if (refs.opacitySlider && window.NekoUI && typeof window.NekoUI.enhanceSlider === 'function') {
                window.NekoUI.enhanceSlider(refs.opacitySlider);
            }
            if (refs.danmakuModeBtn && window.NekoUI && refs.danmakuModeBtn.classList) {
                refs.danmakuModeBtn.classList.add('nk-switch');
                refs.danmakuModeBtn.setAttribute('role', 'switch');
            }
        }

        enhanceSubtitleControls();
        applyState(state, { changedKeys: [], source: 'init' });
        applyPanelState(panelState, 'subtitle-ui-init');
        cleanupFns.push(attachSubtitleScroll(refs));
        cleanupFns.push(subscribeSettings(applyState, { immediate: false }));

        function setPanelLocked(nextLocked, source) {
            var locked = !!nextLocked;
            var nextState = updateSettings({
                subtitlePanelLocked: locked,
                subtitleInteractionPassthrough: locked
            }, {
                source: source || 'subtitle-ui-lock'
            });
            if (typeof options.propagateSetting === 'function') {
                options.propagateSetting({
                    type: 'lock',
                    value: locked,
                    patch: {
                        subtitlePanelLocked: locked,
                        subtitleInteractionPassthrough: locked
                    },
                    state: nextState
                });
            }
            return nextState;
        }

        var observedThemeDark = isDarkThemeActive();
        var applyThemeStateIfChanged = function(source) {
            var nextThemeDark = isDarkThemeActive();
            if (nextThemeDark === observedThemeDark) return;
            observedThemeDark = nextThemeDark;
            applyState(getSettings(), { changedKeys: ['theme'], source: source });
        };
        var onThemeChanged = function() {
            applyThemeStateIfChanged('subtitle-ui-theme-event');
        };
        window.addEventListener('neko-theme-changed', onThemeChanged);
        cleanupFns.push(function() {
            window.removeEventListener('neko-theme-changed', onThemeChanged);
        });
        if (window.MutationObserver && document.documentElement) {
            var themeObserver = new MutationObserver(function(mutations) {
                for (var i = 0; i < mutations.length; i += 1) {
                    if (mutations[i].attributeName === 'data-theme') {
                        applyThemeStateIfChanged('subtitle-ui-theme-attribute');
                        break;
                    }
                }
            });
            themeObserver.observe(document.documentElement, {
                attributes: true,
                attributeFilter: ['data-theme']
            });
            cleanupFns.push(function() {
                themeObserver.disconnect();
            });
        }

        var refreshUiLocale = function(nextLocale, source) {
            var resolvedLocale = nextLocale || getCurrentUiLocale();
            var currentLocale = getSettings().uiLocale;
            var nextState = updateSettings({ uiLocale: resolvedLocale }, {
                persist: false,
                source: source || 'subtitle-ui-locale'
            });
            if (currentLocale === nextState.uiLocale) {
                applyState(nextState, {
                    changedKeys: ['uiLocale'],
                    source: source || 'subtitle-ui-locale'
                });
            }
        };
        var onLocaleChanged = function() {
            refreshUiLocale(null, 'subtitle-ui-localechange');
        };
        window.addEventListener('localechange', onLocaleChanged);
        cleanupFns.push(function() {
            window.removeEventListener('localechange', onLocaleChanged);
        });

        var panelPointerInside = false;

        if (refs.display) {
            var onPanelPointerEnter = function() {
                panelPointerInside = true;
                showControls('subtitle-ui-pointerenter');
            };
            var onPanelPointerLeave = function() {
                panelPointerInside = false;
                scheduleClean('subtitle-ui-pointerleave');
            };
            var onDocumentMouseMove = function(e) {
                if (refs.display.classList.contains('hidden')) return;
                var inside = isPointInsidePanel(e);
                if (inside) {
                    panelPointerInside = true;
                    showControls('subtitle-ui-mousemove');
                    return;
                }
                if (panelPointerInside || panelState === 'controls') {
                    panelPointerInside = false;
                    scheduleClean('subtitle-ui-mousemove-leave');
                }
            };
            var onPanelClick = function(e) {
                if (refs.settingsPanel && refs.settingsPanel.contains(e.target)) return;
                if (refs.panelControls && refs.panelControls.contains(e.target)) return;
                showControls('subtitle-ui-click');
            };
            var onPanelFocusIn = function() {
                showControls('subtitle-ui-focusin');
            };
            var onPanelFocusOut = function() {
                setTimeout(function() {
                    if (!hasFocusWithinPanel()) {
                        scheduleClean('subtitle-ui-focusout');
                    }
                }, 0);
            };
            var onPanelKeyDown = function(e) {
                if (e.key !== 'Escape') return;
                if (isSettingsOpen()) {
                    closeSettings('subtitle-ui-escape-settings', 'controls');
                    e.stopPropagation();
                    return;
                }
                if (panelState !== 'clean') {
                    applyPanelState('clean', 'subtitle-ui-escape-clean');
                    e.preventDefault();
                }
            };

            refs.display.addEventListener('pointerenter', onPanelPointerEnter);
            refs.display.addEventListener('pointerleave', onPanelPointerLeave);
            document.addEventListener('mousemove', onDocumentMouseMove, true);
            refs.display.addEventListener('click', onPanelClick);
            refs.display.addEventListener('focusin', onPanelFocusIn);
            refs.display.addEventListener('focusout', onPanelFocusOut);
            refs.display.addEventListener('keydown', onPanelKeyDown);
            cleanupFns.push(function() {
                refs.display.removeEventListener('pointerenter', onPanelPointerEnter);
                refs.display.removeEventListener('pointerleave', onPanelPointerLeave);
                document.removeEventListener('mousemove', onDocumentMouseMove, true);
                refs.display.removeEventListener('click', onPanelClick);
                refs.display.removeEventListener('focusin', onPanelFocusIn);
                refs.display.removeEventListener('focusout', onPanelFocusOut);
                refs.display.removeEventListener('keydown', onPanelKeyDown);
            });
        }

        if (refs.lockBtn) {
            var onLockClick = function(e) {
                e.stopPropagation();
                showControls('subtitle-ui-lock');
                var nextLocked = !getSettings().subtitlePanelLocked;
                setPanelLocked(nextLocked, 'subtitle-ui-lock');
                blurFocusWithinPanel();
            };
            refs.lockBtn.addEventListener('click', onLockClick);
            cleanupFns.push(function() {
                refs.lockBtn.removeEventListener('click', onLockClick);
            });
        }

        if (refs.closeBtn) {
            var onCloseClick = function(e) {
                e.stopPropagation();
                closeSettings('subtitle-ui-close', 'clean');
                if (typeof options.onClose === 'function') {
                    options.onClose();
                } else if (typeof options.propagateSetting === 'function') {
                    var nextState = updateSettings({ subtitleEnabled: false }, { source: 'subtitle-ui-close' });
                    options.propagateSetting({
                        type: 'toggle',
                        value: false,
                        patch: { subtitleEnabled: false },
                        state: nextState
                    });
                    if (!hasHostCloseBridge()) {
                        hideLocalPanelAfterClose('subtitle-ui-close-fallback');
                    }
                } else {
                    updateSettings({ subtitleEnabled: false }, { source: 'subtitle-ui-close' });
                    hideLocalPanelAfterClose('subtitle-ui-close-fallback');
                }
            };
            refs.closeBtn.addEventListener('click', onCloseClick);
            cleanupFns.push(function() {
                refs.closeBtn.removeEventListener('click', onCloseClick);
            });
        }

        if (refs.settingsBtn) {
            var onSettingsClick = function(e) {
                e.stopPropagation();
                if (externalSettingsOpen) {
                    closeSettings('subtitle-ui-panel', 'controls');
                } else if (typeof options.openExternalSettings === 'function') {
                    openSettings('subtitle-ui-panel');
                } else if (isSettingsOpen()) {
                    closeSettings('subtitle-ui-panel', 'controls');
                } else {
                    openSettings('subtitle-ui-panel');
                }
            };
            var onDocumentDown = function(e) {
                if (!isSettingsOpen()) return;
                if (refs.settingsPanel && refs.settingsPanel.contains(e.target)) return;
                if (refs.settingsBtn && refs.settingsBtn.contains(e.target)) return;
                closeSettings('subtitle-ui-panel-outside', 'clean');
            };
            refs.settingsBtn.addEventListener('click', onSettingsClick);
            document.addEventListener('mousedown', onDocumentDown);
            cleanupFns.push(function() {
                refs.settingsBtn.removeEventListener('click', onSettingsClick);
                document.removeEventListener('mousedown', onDocumentDown);
            });
        }

        if (refs.langSelect) {
            var onLanguageSelect = function() {
                var nextLanguage = normalizeTranslationLanguageCode(refs.langSelect.value);
                var nextState = updateSettings({ userLanguage: nextLanguage }, { source: 'subtitle-ui-language' });
                if (typeof options.propagateSetting === 'function') {
                    options.propagateSetting({
                        type: 'language',
                        value: nextLanguage,
                        patch: { userLanguage: nextLanguage },
                        state: nextState
                    });
                }
                if (typeof options.onLanguageChange === 'function') {
                    options.onLanguageChange(nextLanguage, nextState);
                }
            };
            refs.langSelect.addEventListener('change', onLanguageSelect);
            cleanupFns.push(function() {
                refs.langSelect.removeEventListener('change', onLanguageSelect);
            });
        }

        if (refs.opacitySlider) {
            var onOpacityInput = function() {
                var nextOpacity = clampOpacity(refs.opacitySlider.value);
                var nextState = updateSettings({ subtitleOpacity: nextOpacity }, { source: 'subtitle-ui-opacity' });
                if (typeof options.propagateSetting === 'function') {
                    options.propagateSetting({
                        type: 'opacity',
                        value: nextOpacity,
                        patch: { subtitleOpacity: nextOpacity },
                        state: nextState
                    });
                }
            };
            refs.opacitySlider.addEventListener('input', onOpacityInput);
            cleanupFns.push(function() {
                refs.opacitySlider.removeEventListener('input', onOpacityInput);
            });
        }

        if (refs.fontSizeSelect) {
            var onFontSizeSelect = function() {
                var nextFontSize = normalizeSubtitleFontSize(refs.fontSizeSelect.value);
                var nextState = updateSettings({ subtitleFontSize: nextFontSize }, { source: 'subtitle-ui-font-size' });
                if (typeof options.propagateSetting === 'function') {
                    options.propagateSetting({
                        type: 'fontSize',
                        value: nextFontSize,
                        patch: { subtitleFontSize: nextFontSize },
                        state: nextState
                    });
                }
            };
            refs.fontSizeSelect.addEventListener('change', onFontSizeSelect);
            cleanupFns.push(function() {
                refs.fontSizeSelect.removeEventListener('change', onFontSizeSelect);
            });
        }

        if (refs.colorSchemeSelect) {
            var onColorSchemeSelect = function() {
                var nextColorScheme = normalizeSubtitleColorScheme(refs.colorSchemeSelect.value);
                var nextState = updateSettings({ subtitleColorScheme: nextColorScheme }, { source: 'subtitle-ui-color-scheme' });
                if (typeof options.propagateSetting === 'function') {
                    options.propagateSetting({
                        type: 'colorScheme',
                        value: nextColorScheme,
                        patch: { subtitleColorScheme: nextColorScheme },
                        state: nextState
                    });
                }
            };
            refs.colorSchemeSelect.addEventListener('change', onColorSchemeSelect);
            cleanupFns.push(function() {
                refs.colorSchemeSelect.removeEventListener('change', onColorSchemeSelect);
            });
        }

        if (refs.danmakuModeBtn) {
            var onDanmakuModeChange = function() {
                var nextDanmakuMode = !!refs.danmakuModeBtn.checked;
                if (nextDanmakuMode && window.NekoUI && typeof window.NekoUI.flash === 'function') {
                    window.NekoUI.flash(refs.danmakuModeBtn);
                }
                var nextState = updateSettings({ subtitleDanmakuMode: nextDanmakuMode }, { source: 'subtitle-ui-danmaku-mode' });
                if (typeof options.propagateSetting === 'function') {
                    options.propagateSetting({
                        type: 'danmakuMode',
                        value: nextDanmakuMode,
                        patch: { subtitleDanmakuMode: nextDanmakuMode },
                        state: nextState
                    });
                }
            };
            refs.danmakuModeBtn.addEventListener('change', onDanmakuModeChange);
            cleanupFns.push(function() {
                refs.danmakuModeBtn.removeEventListener('change', onDanmakuModeChange);
            });
        }

        if (options.windowInteractions === 'external') {
            refs.display.dataset.subtitleWindowInteractions = 'external';
        } else {
            cleanupFns.push(attachPanelResize(refs, options));
            cleanupFns.push(options.host === 'window' ? attachWindowDrag(refs, options) : attachWebDrag(refs));
        }

        return {
            refs: refs,
            applyCurrentState: function() {
                applyState(getSettings(), { changedKeys: [], source: 'manual' });
            },
            closeSettingsForExternalInteraction: function(nextPanelState) {
                closeSettings('subtitle-ui-external-interaction', nextPanelState || 'controls');
            },
            destroy: function() {
                clearControlsHideTimer();
                while (cleanupFns.length) {
                    var fn = cleanupFns.pop();
                    if (typeof fn === 'function') fn();
                }
            }
        };
    }

    ensureSettingsState();
    ensureRenderState();
    connectCrossWindowBus();

    window.nekoSubtitleShared = {
        SETTINGS_EVENT: SETTINGS_EVENT,
        RENDER_EVENT: RENDER_EVENT,
        connectCrossWindowBus: connectCrossWindowBus,
        seedKnownWriteTokens: seedKnownWriteTokens,
        getLatestWriteId: getLatestWriteId,
        isWriteTokenOutranked: isWriteTokenOutranked,
        getSettings: getSettings,
        updateSettings: updateSettings,
        getRenderState: getRenderState,
        updateRenderState: updateRenderState,
        subscribeSettings: subscribeSettings,
        subscribeRenderState: subscribeRenderState,
        normalizeTranslationLanguageCode: normalizeTranslationLanguageCode,
        normalizeSubtitleFontSize: normalizeSubtitleFontSize,
        normalizeSubtitleColorScheme: normalizeSubtitleColorScheme,
        normalizeUiLocale: normalizeUiLocale,
        getCurrentUiLocale: getCurrentUiLocale,
        getUiText: getUiText,
        applyBackgroundOpacity: applyBackgroundOpacity,
        applySubtitleControlScale: applySubtitleControlScale,
        measureSubtitleLayout: measureSubtitleLayout,
        getPanelBounds: getPanelBounds,
        applySubtitlePanelBounds: applySubtitlePanelBounds,
        splitSubtitleDanmakuSegments: splitSubtitleDanmakuSegments,
        renderSubtitleDanmakuText: renderSubtitleDanmakuText,
        clearSubtitleDanmakuText: clearSubtitleDanmakuText,
        scrollSubtitleToBottom: scrollSubtitleToBottom,
        requestSubtitleAutoScroll: requestSubtitleAutoScroll,
        cancelSubtitleAutoScroll: cancelSubtitleAutoScroll,
        initSubtitleUI: initSubtitleUI
    };
})();
