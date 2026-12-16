/**
 * 设置的读写层。
 *
 * 设置窗口里每一行「读哪个值、写的时候还要做什么」原来散在各行自己的函数里，桌面壳的设置窗又照着
 * 这些函数在壳里另抄了一份（往这个页面里执行脚本来读写）。这里把它们收到一处：
 *
 *   NekoSettingsStore.get(key)            读当前值（同步）。不认识的键、这台环境里没有的功能，返回 undefined
 *   NekoSettingsStore.set(key, value)     写，并做完这一项该有的副作用。返回 Promise<{ ok }>
 *   NekoSettingsStore.preview(key, value) 拖动途中的预览（音量、不透明度）：只让画面跟着变，不保存
 *   NekoSettingsStore.isAvailable(key)    这一项在这台环境里能不能用（比如没装重力猫猫的页面）
 *   NekoSettingsStore.read()              整份快照。包含要问后端才知道的几项（关闭语音播报、线路支不支持独立识别）
 *   NekoSettingsStore.subscribe(fn)       有值变了就调 fn({ key, value, ok })
 *
 * 界面只认这一层，不直接碰 window 上的全局变量。这样同一份设置界面可以有两种「值从哪来」：
 *   - 她所在的页面里：下面这份「页面里直接读写」（provider 是 page）
 *   - 桌面端的独立设置窗口里：通过壳的接口读写（独立设置窗口的启动脚本调 use() 换进来）
 *
 * 键名和桌面壳 pet-preference-actions.js 的 PET_PREF_KEYS 一致，多出来的是内置设置页有、壳的设置窗没有的几项。
 * 每一项写的时候做的事，照的是页面里原来那一行（旧开关项的点击处理、设置窗口各行的 set）的做法。
 */
(function () {
    'use strict';

    if (typeof window === 'undefined' || window.NekoSettingsStore) return;

    const CHANGE_EVENT = 'neko:settings-changed';
    const SCREENSHOT_LOCAL_SAVE_STORAGE_SYNC_KEY = 'nekoScreenshotLocalSaveSync';
    const hasOwn = (obj, key) => !!obj && typeof obj === 'object' && Object.prototype.hasOwnProperty.call(obj, key);

    const appState = () => window.appState || {};
    const bool = (value, fallback) => (typeof value === 'boolean' ? value : fallback);
    const num = (value, fallback) => {
        const next = Number(value);
        return Number.isFinite(next) ? next : fallback;
    };
    const has = (owner, name) => !!owner && typeof owner[name] === 'function';
    const call = (name, ...args) => (typeof window[name] === 'function' ? window[name](...args) : undefined);
    const emit = (name, detail) => window.dispatchEvent(new CustomEvent(name, { detail }));

    // 权威内存状态源：所有设置键（含 31 个旧 window.* 双向 shim 与 appState 共享键）的单一内存槽。
    // canonicalState 仅记录已被显式初始化、加载或写入的键，未写入的键在旧 window.* getter 上保持 undefined，
    // 避免独立设置窗（shellProvider）等裸页误以为页面全局已被写入。
    const WINDOW_SHIM_KEYS = Object.freeze([
        'activityContextPromptEnabled',
        'proactiveChatEnabled',
        'proactiveVisionEnabled',
        'proactiveVisionChatEnabled',
        'proactiveNewsChatEnabled',
        'proactiveCommunityChatEnabled',
        'proactiveVideoChatEnabled',
        'proactivePersonalChatEnabled',
        'proactiveMusicEnabled',
        'proactiveMemeEnabled',
        'proactiveTheaterInviteEnabled',
        'mergeMessagesEnabled',
        'focusModeEnabled',
        'focusCognitionEnabled',
        'autoMemoryRecallEnabled',
        'proactiveChatInterval',
        'proactiveVisionInterval',
        'avatarReactionBubbleEnabled',
        'slopFilterEnabled',
        'captureSelfUiMaskEnabled',
        'visitEnabled',
        'visitVoiceEnabled',
        'renderQuality',
        'targetFrameRate',
        'textGuardMaxLength',
        'mouseTrackingEnabled',
        'live2dFullscreenTrackingEnabled',
        'humanoidLocalTrackingEnabled',
        'lockedHoverFadeEnabled',
        'forgeDropEffectsEnabled',
        'modelClickShakeEnabled'
    ]);

    const WINDOW_STATE_SYNC_KEYS = new Set([
        'activityContextPromptEnabled',
        'proactiveChatEnabled',
        'proactiveVisionEnabled',
        'proactiveVisionChatEnabled',
        'proactiveNewsChatEnabled',
        'proactiveCommunityChatEnabled',
        'proactiveVideoChatEnabled',
        'proactivePersonalChatEnabled',
        'proactiveMusicEnabled',
        'proactiveMemeEnabled',
        'proactiveTheaterInviteEnabled',
        'mergeMessagesEnabled',
        'focusModeEnabled',
        'focusCognitionEnabled',
        'autoMemoryRecallEnabled',
        'proactiveChatInterval',
        'proactiveVisionInterval',
        'avatarReactionBubbleEnabled',
        'slopFilterEnabled',
        'captureSelfUiMaskEnabled',
        'visitEnabled',
        'visitVoiceEnabled',
        'renderQuality',
        'targetFrameRate',
        'textGuardMaxLength'
    ]);

    const canonicalState = Object.create(null);
    let boundAppState = null;
    const boundAppStateKeys = new Set();

    function readCanonical(key) {
        if (hasOwn(canonicalState, key)) return canonicalState[key];
        const S = window.appState;
        if (S && !(S === boundAppState && boundAppStateKeys.has(key)) && hasOwn(S, key)) {
            return S[key];
        }
        return undefined;
    }

    function writeCanonical(key, value, syncAppState) {
        canonicalState[key] = value;
        if (syncAppState) {
            const S = window.appState;
            if (S && !(S === boundAppState && boundAppStateKeys.has(key))) {
                S[key] = value;
            }
        }
    }

    function installWindowShims() {
        WINDOW_SHIM_KEYS.forEach((key) => {
            const desc = Object.getOwnPropertyDescriptor(window, key);
            if (desc && desc.configurable === false) return;
            if (hasOwn(window, key)) {
                const existing = window[key];
                if (existing !== undefined && !hasOwn(canonicalState, key)) {
                    canonicalState[key] = existing;
                }
                try { delete window[key]; } catch (_) {}
            }
            const syncToAppState = WINDOW_STATE_SYNC_KEYS.has(key);
            Object.defineProperty(window, key, {
                get: () => readCanonical(key),
                set: (value) => { writeCanonical(key, value, syncToAppState); },
                configurable: true,
                enumerable: true
            });
        });
    }

    const STATE_ONLY_STORE_KEYS = Object.freeze([
        'noiseReductionEnabled',
        'independentAsrEnabled',
        'voiceInputResourceOptimizationEnabled',
        'independentAsrProviderPreference',
        'textGuardMaxLength'
    ]);

    function bindAppState(stateObj, keys) {
        if (!stateObj || typeof stateObj !== 'object' || !Array.isArray(keys)) return false;
        if (boundAppState !== stateObj) {
            boundAppState = stateObj;
            boundAppStateKeys.clear();
        }
        keys.forEach((key) => {
            if (typeof key !== 'string' || !key) return;
            const desc = Object.getOwnPropertyDescriptor(stateObj, key);
            if (desc && desc.configurable === false) return;
            if (!hasOwn(canonicalState, key) && hasOwn(stateObj, key)) {
                canonicalState[key] = stateObj[key];
            }
            boundAppStateKeys.add(key);
            Object.defineProperty(stateObj, key, {
                get: () => canonicalState[key],
                set: (value) => { canonicalState[key] = value; },
                configurable: true,
                enumerable: true
            });
        });
        return true;
    }

    function autoBindExistingAppState() {
        const S = window.appState;
        if (!S || typeof S !== 'object') return;
        const candidateKeys = Array.from(WINDOW_STATE_SYNC_KEYS).concat(STATE_ONLY_STORE_KEYS);
        const existingKeys = candidateKeys.filter((key) => hasOwn(S, key));
        if (window.appConst && existingKeys.indexOf('textGuardMaxLength') === -1) {
            existingKeys.push('textGuardMaxLength');
        }
        if (existingKeys.length > 0) {
            bindAppState(S, existingKeys);
        }
    }

    installWindowShims();
    autoBindExistingAppState();

    // 水合闸门 + 显式脏键集：未水合窗口只广播 explicitDirtyKeys，绝不用启动默认值整包覆盖服务端或他窗。
    let hydrated = false;
    const explicitDirtyKeys = new Set();
    let persistenceBridge = null;

    // 每键单调乐观锁：严禁使用裸 pendingKeys: Set，避免快速连点（关→开）时旧 Promise 迟到误回滚第 2 次点击。
    const pendingOps = new Map();
    const keySeqCounters = new Map();
    let providerGeneration = 0;

    function nextOpSeq(key) {
        const next = (keySeqCounters.get(key) || 0) + 1;
        keySeqCounters.set(key, next);
        return next;
    }

    function isCurrentOp(key, seq, gen) {
        if (gen !== providerGeneration) return false;
        const current = pendingOps.get(key);
        return !!current && current.seq === seq;
    }

    function markExplicitDirty(key) {
        if (typeof key !== 'string' || !key) return;
        explicitDirtyKeys.add(key);
        if (key === 'allowInterrupt') explicitDirtyKeys.add('focusModeEnabled');
        else if (key === 'privacyMode') explicitDirtyKeys.add('proactiveVisionEnabled');
    }

    // 她现在是哪种形象：和 live2d-init.js 的 _getActiveModelType 同一套判断，只是认不出来时给空串（不硬猜成 Live2D）
    function avatarKind() {
        const cfg = window.lanlan_config;
        if (!cfg || typeof cfg !== 'object') return '';
        const type = String(cfg.model_type || '').toLowerCase();
        if (type === 'live3d') {
            const sub = String(cfg.live3d_sub_type || '').toLowerCase();
            return sub === 'vrm' || sub === 'mmd' ? sub : '';
        }
        if (type === 'vrm') return 'vrm';
        return type === 'live2d' ? 'live2d' : '';
    }
    // 串门的发布总闸：visit-settings.js 探过后端、明确说开着才算。没加载那个模块的页面一律不可用
    const visitReleased = () => has(window.nekoVisitSettings, 'isReleased') && window.nekoVisitSettings.isReleased() === true;

    // 本地截图保存：远端 / 代理部署保持隐藏（available=false），仅在后端 /api/screenshot/available 确认本机直连后显示
    const screenshotLocalSaveCache = {
        available: false,
        enabled: false,
        hydrated: false,
        refreshSeq: 0
    };
    let emittingScreenshotEvent = false;
    let screenshotLocalSaveBroadcastPending = false;

    // 统一串行化后端异步写入（screenshotLocalSave / memoryAutoReview / memoryStrong / disableTts）：
    // 1. 同键写入严格按调用顺序串行发送，已被更新请求取代的排队项跳过发 POST，防止服务端乱序落盘；
    // 2. 已在服务端落盘成功的旧请求始终诚实更新 committed cache（即使后续请求已排队），
    //    避免新请求失败后缓存停在连点前的旧值；
    // 3. 遇到网络/超时不确定失败（status === 0）或前置不确定写入后再遇失败，自动重读服务端真值对账。
    const backendWriteTails = new Map();
    const backendWriteUncertain = new Set();

    function enqueueSerializedBackendWrite(key, isCurrent, performWrite, reconcileFromServer, onCurrentFail) {
        const prevTail = backendWriteTails.get(key) || Promise.resolve();
        const runWrite = () => {
            if (!isCurrent()) return false;
            return Promise.resolve().then(performWrite).then((outcome) => {
                if (outcome && outcome.ok) {
                    backendWriteUncertain.delete(key);
                    if (typeof outcome.commit === 'function') outcome.commit();
                    if (!isCurrent()) return false;
                    if (typeof outcome.onCurrentCommit === 'function') outcome.onCurrentCommit();
                    return true;
                }
                if (outcome && outcome.terminal) {
                    backendWriteUncertain.delete(key);
                    if (typeof outcome.onTerminal === 'function') outcome.onTerminal();
                    return false;
                }
                const hadPriorUncertain = backendWriteUncertain.has(key);
                const status = outcome && typeof outcome.status === 'number' ? outcome.status : 0;
                if (status === 0) {
                    backendWriteUncertain.add(key);
                }
                if (!isCurrent()) return false;
                const finishFail = () => {
                    if (isCurrent() && typeof onCurrentFail === 'function') onCurrentFail();
                    return false;
                };
                if ((hadPriorUncertain || status === 0) && typeof reconcileFromServer === 'function') {
                    return Promise.resolve(reconcileFromServer(isCurrent)).then(finishFail, finishFail);
                }
                return finishFail();
            }, () => {
                backendWriteUncertain.add(key);
                if (!isCurrent()) return false;
                const finishFail = () => {
                    if (isCurrent() && typeof onCurrentFail === 'function') onCurrentFail();
                    return false;
                };
                if (typeof reconcileFromServer === 'function') {
                    return Promise.resolve(reconcileFromServer(isCurrent)).then(finishFail, finishFail);
                }
                return finishFail();
            });
        };
        const chained = prevTail.then(runWrite, runWrite);
        backendWriteTails.set(key, chained.then(() => {}, () => {}));
        return chained;
    }

    function reconcileScreenshotLocalSaveFromServer(isCurrent) {
        const reqSeq = ++screenshotLocalSaveCache.refreshSeq;
        return getJson('/api/screenshot/available', 5000, {
            credentials: 'same-origin',
            cache: 'no-store'
        }).then((probe) => {
            if (!isCurrent() || screenshotLocalSaveCache.refreshSeq !== reqSeq) {
                return false;
            }
            if (probe.ok && probe.data && typeof probe.data === 'object') {
                const prevEnabled = screenshotLocalSaveCache.enabled;
                const prevAvailable = screenshotLocalSaveCache.available;
                screenshotLocalSaveCache.available = probe.data.available === true;
                screenshotLocalSaveCache.enabled = screenshotLocalSaveCache.available && probe.data.enabled === true;
                screenshotLocalSaveCache.hydrated = true;
                backendWriteUncertain.delete('screenshotLocalSave');
                if (screenshotLocalSaveCache.available && (!prevAvailable || screenshotLocalSaveCache.enabled !== prevEnabled)) {
                    screenshotLocalSaveBroadcastPending = true;
                }
            }
            return false;
        }, () => false);
    }

    function reconcileMemoryConfigFromServer(key, url, isCurrent) {
        return getJson(url).then((probe) => {
            if (!isCurrent()) return false;
            if (probe.ok && probe.data && typeof probe.data.enabled === 'boolean') {
                backendCache[key] = probe.data.enabled;
                backendWriteUncertain.delete(key);
            }
            return false;
        }, () => false);
    }

    function reconcileDisableTtsFromServer(isCurrent) {
        return getJson('/api/config/core_api').then((probe) => {
            if (!isCurrent()) return false;
            if (probe.ok && probe.data && typeof probe.data.disableTts === 'boolean') {
                backendCache.disableTts = probe.data.disableTts;
                backendWriteUncertain.delete('disableTts');
            }
            return false;
        }, () => false);
    }

    function readLegacyScreenshotLocalSaveState() {
        const legacy = window.nekoScreenshotLocalSaveSettings;
        if (!has(legacy, 'getState')) return null;
        try {
            const state = legacy.getState();
            return state && typeof state === 'object' ? state : null;
        } catch (_) {
            return null;
        }
    }

    function isScreenshotLocalSaveAvailable() {
        if (screenshotLocalSaveCache.hydrated) {
            return screenshotLocalSaveCache.available === true;
        }
        const legacy = readLegacyScreenshotLocalSaveState();
        return !!(legacy && legacy.available === true);
    }

    function getScreenshotLocalSaveEnabled() {
        if (screenshotLocalSaveCache.hydrated) {
            return screenshotLocalSaveCache.available === true && screenshotLocalSaveCache.enabled === true;
        }
        const legacy = readLegacyScreenshotLocalSaveState();
        return !!(legacy && legacy.available === true && legacy.enabled === true);
    }

    function emitScreenshotLocalSaveChanged(enabled) {
        const normalized = enabled === true;
        emittingScreenshotEvent = true;
        try {
            emit('neko-screenshot-local-save-changed', { enabled: normalized });
        } finally {
            emittingScreenshotEvent = false;
        }
        try {
            if (typeof localStorage !== 'undefined' && localStorage && typeof localStorage.setItem === 'function') {
                localStorage.setItem(
                    SCREENSHOT_LOCAL_SAVE_STORAGE_SYNC_KEY,
                    JSON.stringify({ enabled: normalized, ts: Date.now() })
                );
            }
        } catch (_) {}
    }

    function refreshScreenshotLocalSave() {
        const reqSeq = ++screenshotLocalSaveCache.refreshSeq;
        const opSeqAtStart = keySeqCounters.get('screenshotLocalSave') || 0;
        return getJson('/api/screenshot/available', 5000, {
            credentials: 'same-origin',
            cache: 'no-store'
        }).then((result) => {
            if (!result.ok || !result.data || typeof result.data !== 'object') {
                return getScreenshotLocalSaveEnabled();
            }
            if (
                pendingOps.has('screenshotLocalSave')
                || (keySeqCounters.get('screenshotLocalSave') || 0) !== opSeqAtStart
                || screenshotLocalSaveCache.refreshSeq !== reqSeq
            ) {
                return getScreenshotLocalSaveEnabled();
            }
            screenshotLocalSaveCache.available = result.data.available === true;
            screenshotLocalSaveCache.enabled = screenshotLocalSaveCache.available && result.data.enabled === true;
            screenshotLocalSaveCache.hydrated = true;
            return screenshotLocalSaveCache.enabled;
        });
    }

    // 存盘。页面还没准备好（没有 saveNEKOSettings）时，写入只改了内存，不能报成功
    function save() {
        if (typeof window.saveNEKOSettings !== 'function') return false;
        window.saveNEKOSettings();
        return true;
    }

    // 设置窗口打开时把当前形象的管理器交进来：画质、跟踪鼠标这两项要通知它。没交（独立窗口里）就只发事件
    let boundManager = null;

    // 一个布尔值统一落在 canonicalState 并通过 window.* / appState 双向同步、改完存盘的那一类
    function flag(name, defaultOn, afterSet) {
        return {
            get: () => bool(readCanonical(name), defaultOn ? appState()[name] !== false : appState()[name] === true),
            set: (value) => {
                const next = value === true;
                writeCanonical(name, next, true);
                const saved = save();
                if (typeof afterSet === 'function') afterSet(next);
                return saved;
            }
        };
    }

    // 她可以聊的话题：开着的那一项刚打开时，重排一次搭话的计时
    function chatMode(name, defaultOn) {
        return flag(name, defaultOn, (next) => {
            if (next && readCanonical('proactiveChatEnabled')) call('resetProactiveChatBackoff');
        });
    }

    function interval(name, fallback, afterSet) {
        return {
            get: () => num(readCanonical(name), num(appState()[name], fallback)),
            set: (value) => {
                const next = Number(value);
                if (!Number.isFinite(next)) return false;
                writeCanonical(name, next, true);
                const saved = save();
                if (typeof afterSet === 'function') afterSet(next);
                return saved;
            }
        };
    }

    // 由别的模块自己保管的开关（独立的本地存储，不走对话设置的保存）
    function moduleFlag(owner, getter, setter, fallback) {
        return {
            available: () => has(owner(), setter),
            get: () => (has(owner(), getter) ? owner()[getter]() === true : fallback),
            set: (value) => {
                if (!has(owner(), setter)) return false;
                owner()[setter](value === true);
                return true;
            }
        };
    }

    // 两条音量（她的声音、系统音效），读写口在播放模块
    const channel = (name) => (window.appVolume && window.appVolume[name]) || null;
    function volume(name, fallbackGetter, fallbackSetter, fallbackMax) {
        const limit = () => { const c = channel(name); return c ? c.max : fallbackMax; };
        const clamp = (value) => Math.max(0, Math.min(limit(), Number(value)));
        return {
            available: () => !!channel(name) || typeof window[fallbackSetter] === 'function',
            get: () => { const c = channel(name); return c ? c.get() : num(call(fallbackGetter), 100); },
            preview: (value) => { const c = channel(name); if (c && Number.isFinite(Number(value))) c.preview(clamp(value)); },
            set: (value) => {
                if (!Number.isFinite(Number(value))) return false;
                const c = channel(name);
                if (c) { c.commit(clamp(value)); return true; }
                if (typeof window[fallbackSetter] !== 'function') return false;
                window[fallbackSetter](clamp(value));
                return true;
            }
        };
    }
    function muted(name) {
        return {
            available: () => !!channel(name),
            get: () => { const c = channel(name); return c ? c.isMuted() === true : false; },
            set: (value) => { const c = channel(name); if (!c) return false; c.setMuted(value === true); return true; }
        };
    }

    const subtitle = () => window.nekoSubtitleShared;
    const subtitleSettings = () => (has(subtitle(), 'getSettings') ? (subtitle().getSettings() || {}) : {});
    function subtitleLook(key, read, normalize) {
        return {
            available: () => has(subtitle(), 'updateSettings'),
            get: () => read(subtitleSettings()),
            set: (value) => {
                if (!has(subtitle(), 'updateSettings')) return false;
                const patch = {};
                patch[key] = normalize(value);
                subtitle().updateSettings(patch);
                return true;
            }
        };
    }

    const widget = () => window.nekoWidgetMode;
    // 配色的登记表（static/theme-manager.js）。老页面、没加载那个脚本的页面上没有
    const palettes = () => {
        const theme = window.nekoTheme;
        return theme && theme.palettes && typeof theme.palettes.current === 'function' ? theme.palettes : null;
    };
    // 开机自启：桌面壳给页面留了一个口（window.nekoAutostart，经 app-autostart-provider.js 包了一层）。浏览器里它会回答「不支持」
    const autostart = () => {
        const provider = window.nekoAutostartProvider;
        return provider && typeof provider.getStatus === 'function' && typeof provider.enable === 'function' ? provider : null;
    };
    const autostartStatus = () => (autostart() && typeof autostart().getCachedStatus === 'function' ? autostart().getCachedStatus() : null);
    const opacity = () => window.NekoUiOpacityPreferences;
    function opacityOf(target) {
        return {
            available: () => has(opacity(), 'get') && has(opacity(), 'set'),
            get: () => (has(opacity(), 'get') ? opacity().get(target) : undefined),
            preview: (value) => { if (has(opacity(), 'apply')) opacity().apply(target, value); },
            set: (value) => { if (!has(opacity(), 'set')) return false; opacity().set(target, value); return true; }
        };
    }

    // 独立语音识别这一组：通话进行中改的要到下一次通话才生效，先把「这通电话实际走的是哪条识别」记下来再改，
    // 改完存本地、把同步到服务器的那一步挂出来（开语音会话前会等它）。和语音面板原来的做法一样
    const supportsIndependentAsr = () => {
        const cached = appState().coreApiSupportsIndependentAsr;
        return typeof cached === 'boolean' ? cached : null;
    };
    const persistVoice = () => {
        if (typeof window.persistVoiceSettingChange === 'function') window.persistVoiceSettingChange();
        else if (window.appSettings && typeof window.appSettings.saveSettings === 'function') window.appSettings.saveSettings();
        else return save();
        return true;
    };
    const markVoicePending = (activeRoute) => call('markVoiceSettingsPending', activeRoute);

    let qualityTimer = null;
    let backendCache = {};

    const DEFS = {
        // ── 对话 ──
        proactiveChatEnabled: flag('proactiveChatEnabled', true, (next) => {
            if (next) {
                call('resetProactiveChatBackoff');
                // 「看屏幕」也要这个开关开着才会用到屏幕流：关的时候流已经放掉了，这里重新去要
                call('acquireProactiveVisionAfterUserEnable');
            } else {
                call('stopProactiveChatSchedule');
            }
        }),
        proactiveChatInterval: interval('proactiveChatInterval', 15, () => call('resetProactiveChatBackoff')),
        proactiveVisionChatEnabled: chatMode('proactiveVisionChatEnabled', false),
        proactiveNewsChatEnabled: chatMode('proactiveNewsChatEnabled', false),
        proactiveCommunityChatEnabled: chatMode('proactiveCommunityChatEnabled', false),
        proactiveVideoChatEnabled: chatMode('proactiveVideoChatEnabled', true),
        proactivePersonalChatEnabled: chatMode('proactivePersonalChatEnabled', false),
        proactiveMusicEnabled: chatMode('proactiveMusicEnabled', true),
        proactiveMemeEnabled: chatMode('proactiveMemeEnabled', true),
        proactiveTheaterInviteEnabled: chatMode('proactiveTheaterInviteEnabled', true),
        mergeMessagesEnabled: flag('mergeMessagesEnabled', false),
        // 「允许打断」存的是反过来的那个值（专注模式 = 不许打断）
        allowInterrupt: {
            get: () => !bool(readCanonical('focusModeEnabled'), appState().focusModeEnabled === true),
            set: (value) => {
                const focus = value !== true;
                writeCanonical('focusModeEnabled', focus, true);
                return save();
            }
        },
        textGuardMaxLength: {
            get: () => {
                const value = readCanonical('textGuardMaxLength');
                return (value === null || value === undefined) ? num(appState().textGuardMaxLength, 300) : num(value, 300);
            },
            set: (value) => {
                const next = Number(value) || 0;
                writeCanonical('textGuardMaxLength', next, true);
                return save();
            }
        },
        focusCognitionEnabled: flag('focusCognitionEnabled', true),
        autoMemoryRecallEnabled: flag('autoMemoryRecallEnabled', true),
        slopFilterEnabled: flag('slopFilterEnabled', true),
        activityContextPromptEnabled: flag('activityContextPromptEnabled', true),

        // ── 隐私 ──
        // 「看屏幕」。壳那边叫 privacyMode，是反过来的同一个值，两个键都认
        proactiveVisionEnabled: {
            get: () => bool(readCanonical('proactiveVisionEnabled'), appState().proactiveVisionEnabled !== false),
            set: (value) => {
                const enabled = value === true;
                writeCanonical('proactiveVisionEnabled', enabled, true);
                const saved = save();
                if (enabled) {
                    call('acquireProactiveVisionAfterUserEnable');
                    call('resetProactiveChatBackoff');
                    if (window.isRecording && call('canProactiveVisionRunDuringSpeech') === true) call('startProactiveVisionDuringSpeech');
                } else {
                    call('releaseProactiveVisionStream');
                    if (!readCanonical('proactiveChatEnabled')) call('stopProactiveChatSchedule');
                    call('stopProactiveVisionDuringSpeech');
                }
                return saved;
            }
        },
        privacyMode: {
            get: () => !DEFS.proactiveVisionEnabled.get(),
            set: (value) => DEFS.proactiveVisionEnabled.set(value !== true)
        },
        proactiveVisionInterval: interval('proactiveVisionInterval', 15),
        captureSelfUiMaskEnabled: flag('captureSelfUiMaskEnabled', true),
        screenshotLocalSave: {
            settlesLater: true,
            available: () => isScreenshotLocalSaveAvailable(),
            get: () => getScreenshotLocalSaveEnabled(),
            set: (value, ctx) => {
                if (!isScreenshotLocalSaveAvailable()) return false;
                const targetEnabled = value === true;
                const isCurrent = ctx && typeof ctx.isCurrent === 'function' ? ctx.isCurrent : () => true;
                return enqueueSerializedBackendWrite(
                    'screenshotLocalSave',
                    isCurrent,
                    () => postJson('/api/screenshot/settings', { enabled: targetEnabled }, true).then((result) => {
                        if (result.ok) {
                            const settledEnabled = (result.data && typeof result.data.enabled === 'boolean')
                                ? result.data.enabled
                                : targetEnabled;
                            return {
                                ok: true,
                                commit: () => {
                                    screenshotLocalSaveCache.refreshSeq++;
                                    screenshotLocalSaveCache.available = true;
                                    screenshotLocalSaveCache.enabled = settledEnabled;
                                    screenshotLocalSaveCache.hydrated = true;
                                    screenshotLocalSaveBroadcastPending = true;
                                },
                                onCurrentCommit: () => {
                                    screenshotLocalSaveBroadcastPending = false;
                                    emitScreenshotLocalSaveChanged(settledEnabled);
                                }
                            };
                        }
                        if (result.status === 403 && result.data && result.data.error === 'local_access_required') {
                            return {
                                ok: false,
                                terminal: true,
                                onTerminal: () => {
                                    screenshotLocalSaveCache.refreshSeq++;
                                    screenshotLocalSaveCache.available = false;
                                    screenshotLocalSaveCache.enabled = false;
                                    screenshotLocalSaveCache.hydrated = true;
                                    screenshotLocalSaveBroadcastPending = false;
                                }
                            };
                        }
                        return { ok: false, status: result.status };
                    }),
                    reconcileScreenshotLocalSaveFromServer,
                    () => {
                        if (screenshotLocalSaveBroadcastPending && screenshotLocalSaveCache.available) {
                            screenshotLocalSaveBroadcastPending = false;
                            emitScreenshotLocalSaveChanged(screenshotLocalSaveCache.enabled);
                        }
                    }
                );
            }
        },
        rememberScreenWindow: {
            available: () => typeof window.setScreenSourceTitleMatchEnabled === 'function',
            get: () => call('isScreenSourceTitleMatchEnabled') === true,
            set: (value) => {
                if (typeof window.setScreenSourceTitleMatchEnabled !== 'function') return false;
                window.setScreenSourceTitleMatchEnabled(value === true);
                return true;
            }
        },

        // ── 形象 ──
        // 只读：她现在是哪种形象（'live2d' / 'vrm' / 'mmd'）。设置窗口按它决定放「全屏跟踪」还是「局部跟踪」；
        // 独立设置窗里没有形象的前缀，只能靠它。不是这三种（纸片形象、还没配置）时不可用
        avatarKind: {
            readOnly: true,
            available: () => !!avatarKind(),
            get: () => avatarKind() || undefined
        },
        avatarReactionBubbleEnabled: flag('avatarReactionBubbleEnabled', true, (next) => {
            emit('neko-avatar-reaction-bubble-setting-changed', { enabled: next, timestamp: Date.now() });
        }),
        mouseTrackingEnabled: {
            get: () => (has(boundManager, '_getMouseTrackingState')
                ? boundManager._getMouseTrackingState() !== false
                : readCanonical('mouseTrackingEnabled') !== false),
            set: (value) => {
                const enabled = value === true;
                if (has(boundManager, '_onMouseTrackingToggle')) {
                    // 各形象自己的回调负责写全局变量、通知模型
                    boundManager._onMouseTrackingToggle(enabled);
                } else {
                    writeCanonical('mouseTrackingEnabled', enabled, false);
                    if (has(window.live2dManager, 'setMouseTrackingEnabled')) window.live2dManager.setMouseTrackingEnabled(enabled);
                    if (has(window.vrmManager, 'setMouseTrackingEnabled')) window.vrmManager.setMouseTrackingEnabled(enabled);
                    const mmdFollow = window.mmdManager && window.mmdManager.cursorFollow;
                    if (has(mmdFollow, 'setEnabled')) mmdFollow.setEnabled(enabled);
                }
                return save();
            }
        },
        live2dFullscreenTrackingEnabled: {
            get: () => readCanonical('live2dFullscreenTrackingEnabled') === true,
            set: (value) => {
                const enabled = value === true;
                writeCanonical('live2dFullscreenTrackingEnabled', enabled, false);
                if (has(window.live2dManager, 'setFullscreenTrackingEnabled')) window.live2dManager.setFullscreenTrackingEnabled(enabled);
                return save();
            }
        },
        humanoidLocalTrackingEnabled: {
            get: () => readCanonical('humanoidLocalTrackingEnabled') === true,
            set: (value) => {
                const enabled = value === true;
                writeCanonical('humanoidLocalTrackingEnabled', enabled, false);
                const vrmFollow = window.vrmManager && window.vrmManager._cursorFollow;
                const mmdFollow = window.mmdManager && window.mmdManager.cursorFollow;
                if (has(vrmFollow, 'setLocalTrackingEnabled')) vrmFollow.setLocalTrackingEnabled(enabled);
                if (has(mmdFollow, 'setLocalTrackingEnabled')) mmdFollow.setLocalTrackingEnabled(enabled);
                return save();
            }
        },
        lockedHoverFadeEnabled: {
            get: () => readCanonical('lockedHoverFadeEnabled') !== false,
            set: (value) => {
                const enabled = value === true;
                writeCanonical('lockedHoverFadeEnabled', enabled, false);
                const saved = save();
                // 关掉时马上让正淡着的她恢复；打开不用通知，下次悬停自然生效
                if (!enabled) emit('neko-locked-hover-fade-changed', { enabled });
                return saved;
            }
        },
        modelClickShakeEnabled: {
            get: () => (has(window.NekoAvatarClickShake, 'isEnabled')
                ? window.NekoAvatarClickShake.isEnabled() !== false
                : readCanonical('modelClickShakeEnabled') !== false),
            set: (value) => {
                writeCanonical('modelClickShakeEnabled', value === true, false);
                return save();
            }
        },
        renderQuality: {
            get: () => readCanonical('renderQuality') || appState().renderQuality || 'medium',
            set: (value) => {
                writeCanonical('renderQuality', value, true);
                const saved = save();
                // 防抖：连续切换画质只重载一次模型
                if (qualityTimer) clearTimeout(qualityTimer);
                qualityTimer = setTimeout(() => {
                    qualityTimer = null;
                    const currentQuality = readCanonical('renderQuality');
                    emit('neko-render-quality-changed', { quality: currentQuality });
                    if (has(boundManager, '_onQualityChange')) boundManager._onQualityChange(currentQuality);
                }, 300);
                return saved;
            }
        },
        targetFrameRate: {
            get: () => num(readCanonical('targetFrameRate'), num(appState().targetFrameRate, 60)),
            set: (value) => {
                const fps = Number(value);
                if (!Number.isFinite(fps)) return false;
                writeCanonical('targetFrameRate', fps, true);
                // 先派发再保存：串门取帧期间的临时帧率由这个事件撤掉，保存时才存用户新选的值
                emit('neko-frame-rate-changed', { fps });
                return save();
            }
        },
        autoCatEnabled: moduleFlag(() => window.nekoAutoGoodbye, 'isAutoCatEnabled', 'setAutoCatEnabled', true),
        gravityCatEnabled: moduleFlag(() => window.nekoIdleCat1Playground, 'isGravityCatEnabled', 'setGravityCatEnabled', false),
        catAudioEnabled: moduleFlag(() => window.nekoIdleCatAudio, 'isEnabled', 'setEnabled', true),
        yarnMass: {
            available: () => has(window.nekoIdleCat1Playground, 'getYarnMass') && has(window.nekoIdleCat1Playground, 'setYarnMass'),
            get: () => (has(window.nekoIdleCat1Playground, 'getYarnMass') ? Number(window.nekoIdleCat1Playground.getYarnMass()) : undefined),
            preview: (value) => { if (has(window.nekoIdleCat1Playground, 'setYarnMass')) window.nekoIdleCat1Playground.setYarnMass(value); },
            set: (value) => {
                if (!has(window.nekoIdleCat1Playground, 'setYarnMass')) return false;
                window.nekoIdleCat1Playground.setYarnMass(value);
                return true;
            }
        },
        // 贴边探身：状态存在后端，点了以后要等它答复（别处改了也会发 neko:widget-mode-state-changed）
        edgePeekEnabled: {
            available: () => has(widget(), 'isEnabled') && has(widget(), 'setEnabled'),
            settlesLater: true,
            get: () => (has(widget(), 'isEnabled') ? widget().isEnabled() === true : false),
            set: (value) => {
                if (!has(widget(), 'setEnabled')) return false;
                return Promise.resolve(widget().setEnabled(value === true)).then((ok) => ok !== false);
            }
        },
        edgePeekStealthEnabled: {
            available: () => has(widget(), 'isStealthEnabled') && has(widget(), 'setStealthEnabled'),
            settlesLater: true,
            get: () => (has(widget(), 'isStealthEnabled') ? widget().isStealthEnabled() === true : false),
            set: (value) => {
                if (!has(widget(), 'setStealthEnabled')) return false;
                return Promise.resolve(widget().setStealthEnabled(value === true)).then((ok) => ok !== false);
            }
        },

        // ── 语音 ──
        speakerVolume: volume('voice', 'getSpeakerVolume', 'setSpeakerVolume', 200),
        speakerMuted: muted('voice'),
        sfxVolume: volume('sfx', 'getSfxVolume', 'setSfxVolume', 100),
        sfxMuted: muted('sfx'),
        spatialAudioEnabled: {
            get: () => (has(window.appSpatialAudio, 'getEnabled')
                ? window.appSpatialAudio.getEnabled() !== false
                : appState().spatialAudioEnabled !== false),
            set: (value) => {
                if (has(window.appSpatialAudio, 'setEnabled')) { window.appSpatialAudio.setEnabled(value === true); return true; }
                appState().spatialAudioEnabled = value === true;
                return true;
            }
        },
        microphoneGainDb: {
            available: () => typeof window.setMicrophoneGain === 'function',
            get: () => num(appState().microphoneGainDb, 0),
            set: (value) => {
                const next = Number(value);
                if (!Number.isFinite(next) || typeof window.setMicrophoneGain !== 'function') return false;
                window.setMicrophoneGain(next);
                return true;
            }
        },
        selectedMicrophoneId: {
            available: () => typeof window.selectMicrophone === 'function',
            get: () => appState().selectedMicrophoneId || '',
            set: (value) => {
                if (typeof window.selectMicrophone !== 'function') return false;
                return Promise.resolve(window.selectMicrophone(value ? value : null)).then(() => true);
            }
        },
        // 「系统默认」在这一层是空串（界面上的那一项）；页面里存的是 'default'
        selectedSpeakerId: {
            available: () => typeof window.selectSpeakerDevice === 'function',
            get: () => { const id = appState().selectedSpeakerId; return id && id !== 'default' ? id : ''; },
            set: (value) => {
                if (typeof window.selectSpeakerDevice !== 'function') return false;
                return Promise.resolve(window.selectSpeakerDevice(value && value !== 'default' ? value : 'default')).then((applied) => applied !== false);
            }
        },
        noiseReductionEnabled: {
            get: () => appState().noiseReductionEnabled !== false,
            set: (value) => {
                appState().noiseReductionEnabled = value === true;
                if (typeof window.saveNoiseReductionSetting === 'function') { window.saveNoiseReductionSetting(); return true; }
                return persistVoice();
            }
        },
        // 免费线路自带识别，用不上独立识别这几项：线路明确说不支持时不写，保住用户原来选的值
        independentAsrEnabled: {
            get: () => appState().independentAsrEnabled === true,
            set: (value) => {
                if (supportsIndependentAsr() === false) return false;
                const S = appState();
                const activeRoute = S.voiceChatActive === true
                    ? (S.independentAsrActive === true || (S.voiceInputLifecycleState === 'blocked' && S.independentAsrEnabled === true))
                    : null;
                S.independentAsrEnabled = value === true;
                markVoicePending(activeRoute);
                return persistVoice();
            }
        },
        voiceInputResourceOptimizationEnabled: {
            get: () => appState().voiceInputResourceOptimizationEnabled !== false,
            set: (value) => {
                appState().voiceInputResourceOptimizationEnabled = value === true;
                markVoicePending();
                return persistVoice();
            }
        },
        // 用哪种独立识别：'auto'，或者本地识别 'faster_whisper'
        independentAsrProviderPreference: {
            get: () => (appState().independentAsrProviderPreference === 'faster_whisper' ? 'faster_whisper' : 'auto'),
            set: (value) => {
                appState().independentAsrProviderPreference = value === 'faster_whisper' ? 'faster_whisper' : 'auto';
                markVoicePending();
                return persistVoice();
            }
        },
        // 只读：独立语音识别那张卡要看的几样状态（这条线路用不用得上、AI 服务里有没有单独指定、通话里的情况）
        asrState: {
            readOnly: true,
            get: () => {
                const S = appState();
                const slotActive = S.asrSlotActive === true;
                return {
                    supported: supportsIndependentAsr(),
                    slotActive,
                    slotUnavailable: slotActive && !!S.asrSlotAvailability && S.asrSlotAvailability !== 'implemented',
                    callActive: S.voiceChatActive === true,
                    pendingNextCall: S.voiceChatActive === true && S.voiceSettingsPendingUntilEpoch !== null && S.voiceSettingsPendingUntilEpoch !== undefined,
                    blockedThisCall: S.voiceInputLifecycleState === 'blocked',
                    localAsrAvailable: S.localAsrAvailable === true
                };
            }
        },

        // ── 字幕 ──
        subtitleEnabled: {
            get: () => bool(
                hasOwn(appState(), 'subtitleEnabled') ? appState().subtitleEnabled : readCanonical('subtitleEnabled'),
                subtitleSettings().subtitleEnabled === true
            ),
            set: (value) => {
                const enabled = value === true;
                writeCanonical('subtitleEnabled', enabled, true);
                if (has(subtitle(), 'updateSettings')) subtitle().updateSettings({ subtitleEnabled: enabled });
                if (has(window.subtitleBridge, 'setSubtitleEnabled')) window.subtitleBridge.setSubtitleEnabled(enabled);
                return save();
            }
        },
        // 字幕翻译成哪种语言
        userLanguage: {
            get: () => (hasOwn(appState(), 'userLanguage') ? appState().userLanguage : readCanonical('userLanguage'))
                || subtitleSettings().userLanguage
                || 'zh',
            set: (value) => {
                writeCanonical('userLanguage', value, true);
                if (has(subtitle(), 'updateSettings')) subtitle().updateSettings({ userLanguage: value });
                if (has(window.subtitleBridge, 'setUserLanguage')) window.subtitleBridge.setUserLanguage(value);
                return save();
            }
        },
        subtitleOpacity: subtitleLook('subtitleOpacity', (s) => num(s.subtitleOpacity, 95), (v) => Number(v)),
        subtitleFontSize: subtitleLook('subtitleFontSize', (s) => num(s.subtitleFontSize, 26), (v) => Number(v)),
        subtitleColorScheme: subtitleLook('subtitleColorScheme', (s) => s.subtitleColorScheme || 'default', (v) => v),
        subtitleDanmakuMode: subtitleLook('subtitleDanmakuMode', (s) => s.subtitleDanmakuMode === true, (v) => v === true),

        // ── 外观 ──
        theme: {
            available: () => !!window.nekoTheme,
            get: () => (window.nekoTheme && window.nekoTheme.isDark() ? 'dark' : 'light'),
            set: (value) => {
                if (!window.nekoTheme) return false;
                if (window.nekoTheme.isDark() !== (value === 'dark')) window.nekoTheme.toggle();
                return true;
            }
        },
        // 配色：晴窗、星辉……登记表在 static/theme-manager.js（window.nekoTheme.palettes）。
        // theme 只说日夜；palette 说的是具体哪一套，换它的时候要换底会连带把日夜换掉
        palette: {
            available: () => !!palettes(),
            get: () => (palettes() ? palettes().current() : undefined),
            set: (value) => !!palettes() && palettes().set(value) === true
        },
        // 设置里那一行列哪几套：放出的配色，按登记的先后。[{ id, base, labelKey, label }]
        paletteOptions: {
            readOnly: true,
            available: () => !!palettes(),
            get: () => (palettes() ? palettes().list() : [])
        },
        menuOpacity: opacityOf('floatingMenu'),
        chatOpacity: opacityOf('chat'),

        // ── 喵能力 ──
        // 只管她身边的面板里出不出「喵能力」那一行，不动总开关
        powerEntryHidden: moduleFlag(() => window.nekoPowerEntry, 'isHidden', 'setHidden', false),

        // ── 喵宇宙 ──
        communityEntryHidden: moduleFlag(() => window.nekoCommunityEntry, 'isHidden', 'setHidden', false),
        forgeDropEffectsEnabled: {
            get: () => readCanonical('forgeDropEffectsEnabled') !== false,
            set: (value) => {
                const enabled = value === true;
                writeCanonical('forgeDropEffectsEnabled', enabled, false);
                const saved = save();
                emit('neko-forge-drop-effects-changed', { enabled });
                return saved;
            }
        },
        // 串门这两项只在发布总闸开着时可用：设置窗口按这个决定显不显示串门那张卡
        //（独立设置窗不加载串门模块，靠壳从她页面读来的「可不可用」）
        visitEnabled: Object.assign(flag('visitEnabled', false, (next) => {
            if (has(window.nekoVisitSettings, 'onVisitEnabledChanged')) window.nekoVisitSettings.onVisitEnabledChanged(next);
        }), { available: visitReleased }),
        visitVoiceEnabled: Object.assign(flag('visitVoiceEnabled', true), { available: visitReleased }),
        visitCrop: {
            available: () => has(window.nekoVisitSettings, 'getCrop') && has(window.nekoVisitSettings, 'setCrop'),
            get: () => (has(window.nekoVisitSettings, 'getCrop') ? window.nekoVisitSettings.getCrop() : undefined),
            set: (value) => {
                if (!has(window.nekoVisitSettings, 'setCrop')) return false;
                window.nekoVisitSettings.setCrop(value);
                return true;
            }
        },

        // ── 桌面 ──
        // 开和关都要等桌面壳答复；在浏览器里不能用（autostartSupported 是 false）
        autostartEnabled: {
            settlesLater: true,
            available: () => !!autostart(),
            get: () => { const status = autostartStatus(); return !!status && status.supported !== false && status.enabled === true; },
            set: (value) => {
                const provider = autostart();
                if (!provider) return false;
                const want = value === true;
                if (!want && typeof provider.disable !== 'function') return false;
                return Promise.resolve(want ? provider.enable() : provider.disable())
                    .then((result) => !!result && result.ok !== false && (result.enabled === true) === want);
            }
        },
        // 只读：这台环境里开机自启能不能用。还没问到是 null
        autostartSupported: {
            readOnly: true,
            get: () => { const status = autostartStatus(); return status ? status.supported !== false : null; }
        },

        // ── 要问后端才知道的 ──
        // 关闭语音播报：读要等 read()；写优先走不重置页面的那个接口，后端还没有它时退回整份配置的接口
        disableTts: {
            get: () => backendCache.disableTts,
            set: (value, ctx) => postTtsMute(value === true, ctx)
        },
        memoryAutoReview: {
            get: () => backendCache.memoryAutoReview,
            set: (value, ctx) => {
                const next = value === true;
                const isCurrent = ctx && typeof ctx.isCurrent === 'function' ? ctx.isCurrent : () => true;
                return enqueueSerializedBackendWrite(
                    'memoryAutoReview',
                    isCurrent,
                    () => postJson('/api/memory/review_config', { enabled: next }, true).then((result) => (
                        result.ok
                            ? { ok: true, commit: () => { backendCache.memoryAutoReview = next; } }
                            : { ok: false, status: result.status }
                    )),
                    (checkCurrent) => reconcileMemoryConfigFromServer('memoryAutoReview', '/api/memory/review_config', checkCurrent)
                );
            }
        },
        memoryStrong: {
            get: () => backendCache.memoryStrong,
            set: (value, ctx) => {
                const next = value === true;
                const isCurrent = ctx && typeof ctx.isCurrent === 'function' ? ctx.isCurrent : () => true;
                return enqueueSerializedBackendWrite(
                    'memoryStrong',
                    isCurrent,
                    () => postJson('/api/memory/powerful_memory_config', { enabled: next }, true).then((result) => (
                        result.ok
                            ? { ok: true, commit: () => { backendCache.memoryStrong = next; } }
                            : { ok: false, status: result.status }
                    )),
                    (checkCurrent) => reconcileMemoryConfigFromServer('memoryStrong', '/api/memory/powerful_memory_config', checkCurrent)
                );
            }
        }
    };

    // ── 和后端说话 ──

    function withTimeout(ms) {
        const controller = typeof AbortController === 'function' ? new AbortController() : null;
        const timer = controller ? setTimeout(() => controller.abort(), ms) : null;
        return { signal: controller ? controller.signal : undefined, done: () => { if (timer) clearTimeout(timer); } };
    }

    function mutationHeaders() {
        const security = window.nekoLocalMutationSecurity;
        if (!security || typeof security.getMutationHeaders !== 'function') return Promise.resolve({});
        return Promise.resolve(security.getMutationHeaders()).then((headers) => headers || {}).catch(() => ({}));
    }

    function postJson(url, body, requireSuccess) {
        const guard = withTimeout(5000);
        return mutationHeaders().then((extra) => fetch(url, {
            method: 'POST',
            headers: Object.assign({ 'Content-Type': 'application/json', Accept: 'application/json' }, extra),
            credentials: 'same-origin',
            body: JSON.stringify(body),
            signal: guard.signal
        })).then((response) => response.json().catch(() => ({})).then((data) => {
            if (!response.ok || !data) return { ok: false, status: response.status, data };
            return { ok: requireSuccess ? data.success === true : data.success !== false, status: response.status, data };
        })).catch(() => ({ ok: false, status: 0, data: null })).finally(guard.done);
    }

    function getJson(url, ms, extraOptions) {
        const guard = withTimeout(ms || 3000);
        const options = Object.assign({ headers: { Accept: 'application/json' }, signal: guard.signal }, extraOptions || {});
        return Promise.resolve().then(() => fetch(url, options))
            .then((response) => response.json().catch(() => null).then((data) => ({ ok: response.ok, status: response.status, data })))
            .catch(() => ({ ok: false, status: 0, data: null }))
            .finally(guard.done);
    }

    // /api/config/core_api 答复里识别相关的几样落进 appState：和 app-websocket.js 的 publishCoreApiCapability 同一套归一化
    //（那个函数不在的页面才用这里）
    function hydrateAsrCapability(data) {
        const S = appState();
        if (!window.appState) return;
        const boolOrNull = (value) => (typeof value === 'boolean' ? value : null);
        S.coreApiSupportsIndependentAsr = boolOrNull(data.supportsIndependentAsr);
        S.localAsrAvailable = boolOrNull(data.localAsrAvailable);
        S.asrSlotActive = boolOrNull(data.asrSlotActive);
        S.asrSlotProvider = S.asrSlotActive && typeof data.asrSlotProvider === 'string' ? data.asrSlotProvider : '';
        S.asrSlotAvailability = S.asrSlotActive && typeof data.asrSlotAvailability === 'string' ? data.asrSlotAvailability : '';
    }

    function postTtsMute(mutedNow, ctx) {
        const isCurrent = ctx && typeof ctx.isCurrent === 'function' ? ctx.isCurrent : () => true;
        return enqueueSerializedBackendWrite(
            'disableTts',
            isCurrent,
            () => postJson('/api/config/tts_mute', { muted: mutedNow }, true).then((result) => {
                if (result.ok) {
                    return { ok: true, commit: () => { backendCache.disableTts = mutedNow; } };
                }
                // 404、405：后端还没有这个接口。别的失败（校验没过、存不进去）不换路，如实报失败
                if (result.status !== 404 && result.status !== 405) {
                    return { ok: false, status: result.status };
                }
                return postJson('/api/config/core_api', { disableTts: mutedNow }, false).then((fallback) => (
                    fallback.ok
                        ? { ok: true, commit: () => { backendCache.disableTts = mutedNow; } }
                        : { ok: false, status: fallback.status }
                ));
            }),
            reconcileDisableTtsFromServer
        );
    }

    // ── 页面里直接读写（provider: page） ──

    const pageProvider = {
        name: 'page',
        keys: () => Object.keys(DEFS),
        has: (key) => Object.prototype.hasOwnProperty.call(DEFS, key),
        isAvailable: (key) => {
            const def = DEFS[key];
            if (!def) return false;
            return typeof def.available === 'function' ? def.available() === true : true;
        },
        settlesLater: (key) => !!(DEFS[key] && DEFS[key].settlesLater),
        get: (key) => {
            const def = DEFS[key];
            if (!def) return undefined;
            try { return def.get(); } catch (_) { return undefined; }
        },
        preview: (key, value) => {
            const def = DEFS[key];
            if (def && typeof def.preview === 'function') def.preview(value);
        },
        set: (key, value, ctx) => {
            const def = DEFS[key];
            if (!def || def.readOnly || typeof def.set !== 'function') return Promise.resolve(false);
            let result;
            try { result = def.set(value, ctx); } catch (_) { return Promise.resolve(false); }
            // 各项的写法返回三种东西：true / false；一个 Promise；或者和后端说话的 { ok }。只有明确的 false 算失败
            const succeeded = (outcome) => (outcome && typeof outcome === 'object' ? outcome.ok !== false : outcome !== false);
            return Promise.resolve(result).then(succeeded, () => false);
        },
        read: () => {
            const snapshot = { available: typeof window.saveNEKOSettings === 'function', provider: 'page' };
            Object.keys(DEFS).forEach((key) => { snapshot[key] = pageProvider.get(key); });
            const memory = (key, url) => {
                const opSeqAtStart = keySeqCounters.get(key) || 0;
                return getJson(url).then((result) => {
                    if (pendingOps.has(key) || (keySeqCounters.get(key) || 0) !== opSeqAtStart) {
                        snapshot[key] = getDisplayValue(key);
                        return;
                    }
                    if (result.ok && result.data && typeof result.data.enabled === 'boolean') {
                        backendCache[key] = result.data.enabled;
                        snapshot[key] = result.data.enabled;
                    } else {
                        snapshot[key] = null;
                    }
                });
            };
            // 识别能力（线路支不支持独立识别、本地识别装没装、AI 服务里的识别槽位）整份强制刷新一次，
            // 和原来打开识别面板时一样：初次探测失败、或者这个窗口错过了一次配置重载，打开设置就能补回来
            const refreshesCapability = typeof window.refreshCoreApiCapability === 'function';
            const ttsOpSeqAtStart = keySeqCounters.get('disableTts') || 0;
            const core = getJson('/api/config/core_api').then((result) => {
                if (!result.ok || !result.data) return;
                if (typeof result.data.disableTts === 'boolean') {
                    if (!pendingOps.has('disableTts') && (keySeqCounters.get('disableTts') || 0) === ttsOpSeqAtStart) {
                        backendCache.disableTts = result.data.disableTts;
                        snapshot.disableTts = result.data.disableTts;
                    } else {
                        snapshot.disableTts = getDisplayValue('disableTts');
                    }
                }
                // 页面有统一的能力刷新（app-websocket.js）时由它管识别那几样；没有才自己把答复里相关的都落进去
                if (!refreshesCapability) hydrateAsrCapability(result.data);
            });
            const capability = refreshesCapability
                ? Promise.resolve().then(() => window.refreshCoreApiCapability({ force: true })).catch(() => {})
                : Promise.resolve();
            const asr = Promise.all([core, capability]).then(() => {
                snapshot.asrState = pageProvider.get('asrState');
            }, () => {});
            const startup = autostart()
                ? Promise.resolve(autostart().getStatus()).then(() => {
                    snapshot.autostartEnabled = getDisplayValue('autostartEnabled');
                    snapshot.autostartSupported = pageProvider.get('autostartSupported');
                }).catch(() => {})
                : Promise.resolve();
            const screenshot = refreshScreenshotLocalSave().then(() => {
                snapshot.screenshotLocalSave = getDisplayValue('screenshotLocalSave');
            }, () => {});
            return Promise.all([
                memory('memoryAutoReview', '/api/memory/review_config'),
                memory('memoryStrong', '/api/memory/powerful_memory_config'),
                asr,
                startup,
                screenshot
            ]).then(() => snapshot, () => snapshot);
        }
    };

    // ── 对外 ──

    let provider = pageProvider;
    const listeners = new Set();
    const noticeListeners = new Set();

    function rawGet(key) {
        return provider.get(key);
    }

    function get(key) {
        return rawGet(key);
    }

    function getDisplayValue(key) {
        const pendingOp = pendingOps.get(key);
        return pendingOp ? pendingOp.optimisticValue : rawGet(key);
    }

    function getDisplayState(key) {
        const pendingOp = pendingOps.get(key);
        return {
            value: pendingOp ? pendingOp.optimisticValue : rawGet(key),
            pending: !!pendingOp,
            available: provider.isAvailable(key)
        };
    }

    function notify(detail) {
        listeners.forEach((listener) => { try { listener(detail); } catch (_) {} });
        emit(CHANGE_EVENT, detail);
    }

    function set(key, value) {
        const activeProvider = provider;
        const gen = providerGeneration;
        const def = activeProvider === pageProvider ? DEFS[key] : null;
        const writable = activeProvider === pageProvider
            ? (!!def && !def.readOnly && typeof def.set === 'function' && activeProvider.isAvailable(key))
            : (typeof activeProvider.has !== 'function' || activeProvider.has(key));

        if (!writable) {
            return Promise.resolve(false).then(() => {
                notify({ key, value: get(key), requested: value, ok: false });
                return { ok: false };
            });
        }

        const seq = nextOpSeq(key);
        const existingOp = pendingOps.get(key);
        const baseValue = existingOp ? existingOp.baseValue : rawGet(key);
        const addedDirtyKeys = existingOp ? existingOp.addedDirtyKeys : [];
        const op = { seq, optimisticValue: value, baseValue, addedDirtyKeys };
        pendingOps.set(key, op);

        if (activeProvider === pageProvider) {
            const keysToMark = [key];
            if (key === 'allowInterrupt') keysToMark.push('focusModeEnabled');
            else if (key === 'privacyMode') keysToMark.push('proactiveVisionEnabled');
            keysToMark.forEach((dirtyKey) => {
                if (!explicitDirtyKeys.has(dirtyKey)) {
                    explicitDirtyKeys.add(dirtyKey);
                    addedDirtyKeys.push(dirtyKey);
                }
            });
        }

        const opContext = {
            seq,
            baseValue,
            isCurrent: () => isCurrentOp(key, seq, gen)
        };

        let rawOutcome;
        try {
            rawOutcome = activeProvider.set(key, value, opContext);
        } catch (_) {
            rawOutcome = Promise.resolve(false);
        }

        const settle = (succeeded) => {
            // stale: true 表示本次调用已被同一键更新的请求取代，并非本次写入报错；
            // 调用方看到 result.stale === true 时应静默忽略，不要将其当作失败提示用户。
            if (!isCurrentOp(key, seq, gen)) {
                return { ok: false, stale: true };
            }
            pendingOps.delete(key);
            if (!succeeded && activeProvider === pageProvider && op.addedDirtyKeys.length > 0) {
                op.addedDirtyKeys.forEach((dirtyKey) => explicitDirtyKeys.delete(dirtyKey));
            }
            const result = { ok: succeeded };
            notify({ key, value: rawGet(key), requested: value, ok: result.ok });
            return result;
        };

        return Promise.resolve(rawOutcome).then(
            (ok) => settle(ok === true),
            () => settle(false)
        );
    }

    // 跨窗同步出站水合闸门：未水合窗只广播 explicitDirtyKeys，绝不带启动默认值整包覆盖服务端或他窗
    function buildSyncPayload(requestedKeys) {
        const candidateKeys = Array.isArray(requestedKeys)
            ? requestedKeys
            : WINDOW_SHIM_KEYS.concat([
                'noiseReductionEnabled',
                'independentAsrEnabled',
                'voiceInputResourceOptimizationEnabled',
                'independentAsrProviderPreference',
                'subtitleEnabled',
                'userLanguage'
            ]);
        const values = {};
        const dirtyList = Array.from(explicitDirtyKeys);
        const S = window.appState;
        candidateKeys.forEach((key) => {
            if (typeof key !== 'string' || !key) return;
            if (!hydrated && !explicitDirtyKeys.has(key)) return;
            if (S && !(S === boundAppState && boundAppStateKeys.has(key)) && hasOwn(S, key)) {
                values[key] = S[key];
            } else if (hasOwn(canonicalState, key)) {
                values[key] = canonicalState[key];
            } else if (provider === pageProvider && pageProvider.has(key) && !(DEFS[key] && DEFS[key].readOnly)) {
                const current = get(key);
                if (current !== undefined) values[key] = current;
            }
        });
        return {
            hydrated: hydrated === true,
            explicitDirtyKeys: dirtyList,
            values
        };
    }

    // 跨窗同步入站水合闸门：源窗未水合时仅采纳其 explicitDirtyKeys，且绝不覆盖本窗 pendingOps 在途键
    function applyExternalSync(packet) {
        const appliedKeys = [];
        const skippedKeys = [];
        if (!packet || typeof packet !== 'object' || !packet.values || typeof packet.values !== 'object') {
            return { appliedKeys, skippedKeys };
        }
        const sourceHydrated = packet.hydrated === true;
        const allowedKeys = sourceHydrated
            ? null
            : new Set(Array.isArray(packet.explicitDirtyKeys) ? packet.explicitDirtyKeys : []);
        const incomingKeys = Object.keys(packet.values);
        incomingKeys.forEach((key) => {
            if (!sourceHydrated && !allowedKeys.has(key)) {
                skippedKeys.push(key);
                return;
            }
            if (pendingOps.has(key)) {
                skippedKeys.push(key);
                return;
            }
            if (key === 'allowInterrupt') {
                if (pendingOps.has('focusModeEnabled')) {
                    skippedKeys.push(key);
                    return;
                }
                writeCanonical('focusModeEnabled', packet.values[key] !== true, true);
                appliedKeys.push(key);
                return;
            }
            if (key === 'privacyMode') {
                if (pendingOps.has('proactiveVisionEnabled')) {
                    skippedKeys.push(key);
                    return;
                }
                writeCanonical('proactiveVisionEnabled', packet.values[key] !== true, true);
                appliedKeys.push(key);
                return;
            }
            if (key === 'focusModeEnabled' && pendingOps.has('allowInterrupt')) {
                skippedKeys.push(key);
                return;
            }
            if (key === 'proactiveVisionEnabled' && pendingOps.has('privacyMode')) {
                skippedKeys.push(key);
                return;
            }
            const def = DEFS[key];
            if (def && def.readOnly) {
                skippedKeys.push(key);
                return;
            }
            const isCanonicalWindowKey = WINDOW_SHIM_KEYS.indexOf(key) !== -1;
            const isStateKey = boundAppStateKeys.has(key)
                || key === 'noiseReductionEnabled'
                || key === 'independentAsrEnabled'
                || key === 'voiceInputResourceOptimizationEnabled'
                || key === 'independentAsrProviderPreference'
                || key === 'subtitleEnabled'
                || key === 'userLanguage';
            if (!isCanonicalWindowKey && !isStateKey) {
                skippedKeys.push(key);
                return;
            }
            writeCanonical(key, packet.values[key], WINDOW_STATE_SYNC_KEYS.has(key) || isStateKey);
            appliedKeys.push(key);
        });
        if (provider === pageProvider && appliedKeys.length > 0) {
            appliedKeys.forEach((key) => {
                const notifyKey = key === 'focusModeEnabled' ? 'allowInterrupt' : key;
                notify({ key: notifyKey, value: getDisplayValue(notifyKey), ok: true, external: true });
                if (key === 'proactiveVisionEnabled') {
                    notify({ key: 'privacyMode', value: getDisplayValue('privacyMode'), ok: true, external: true });
                }
            });
        }
        return { appliedKeys, skippedKeys };
    }

    // 有几项的值是别的模块管的，它们变了会发自己的事件：转成读写层的「变了」，界面只用听一处。
    // 对话设置从服务器、别的窗口同步过来以后哪几项变了说不准，按「全部重画」处理
    [
        ['neko:autostart-status-changed', ['autostartEnabled', 'autostartSupported']],
        ['neko:widget-mode-state-changed', ['edgePeekEnabled', 'edgePeekStealthEnabled']],
        ['neko:core-api-capability-changed', ['asrState']],
        ['neko-power-entry-visibility-changed', ['powerEntryHidden']],
        // 串门的发布总闸探完了：串门那几项「可不可用」变了
        ['neko-visit-availability-changed', ['visitEnabled', 'visitVoiceEnabled']],
        // 配色换了（日夜一换配色也跟着换）、登记表多了一套
        ['neko-palette-changed', ['palette', 'paletteOptions', 'theme']],
        ['neko:conversation-settings-hydrated', [null]]
    ].forEach(([type, keys]) => {
        window.addEventListener(type, () => {
            if (type === 'neko:conversation-settings-hydrated') {
                hydrated = true;
            }
            if (provider !== pageProvider) return;
            keys.forEach((key) => notify({ key, value: key ? getDisplayValue(key) : undefined, ok: true, external: true }));
        });
    });

    window.addEventListener('neko-screenshot-local-save-changed', (event) => {
        if (provider !== pageProvider || emittingScreenshotEvent) return;
        const detail = event && event.detail;
        if (detail && typeof detail.enabled === 'boolean' && !pendingOps.has('screenshotLocalSave')) {
            screenshotLocalSaveCache.refreshSeq++;
            screenshotLocalSaveCache.available = true;
            screenshotLocalSaveCache.enabled = detail.enabled === true;
            screenshotLocalSaveCache.hydrated = true;
        }
        notify({ key: 'screenshotLocalSave', value: getDisplayValue('screenshotLocalSave'), ok: true, external: true });
    });

    // 跨窗口截图本地保存变更：只作为重新探测触发器，不凭跨窗口消息直接将本窗口标记为可用
    window.addEventListener('storage', (event) => {
        if (provider !== pageProvider) return;
        if (!event || event.key !== SCREENSHOT_LOCAL_SAVE_STORAGE_SYNC_KEY) return;
        if (pendingOps.has('screenshotLocalSave')) return;
        const genAtStart = providerGeneration;
        const seqAtStart = keySeqCounters.get('screenshotLocalSave') || 0;
        refreshScreenshotLocalSave().then(() => {
            if (
                provider !== pageProvider
                || genAtStart !== providerGeneration
                || pendingOps.has('screenshotLocalSave')
                || (keySeqCounters.get('screenshotLocalSave') || 0) !== seqAtStart
            ) {
                return;
            }
            notify({ key: 'screenshotLocalSave', value: getDisplayValue('screenshotLocalSave'), ok: true, external: true });
        }, () => {});
    });

    window.NekoSettingsStore = {
        CHANGE_EVENT,
        WINDOW_SHIM_KEYS,
        get provider() { return provider.name; },
        get hydrated() { return hydrated; },
        keys: () => provider.keys(),
        has: (key) => provider.has(key),
        isAvailable: (key) => provider.isAvailable(key),
        settlesLater: (key) => (typeof provider.settlesLater === 'function' ? provider.settlesLater(key) === true : false),
        get,
        getDisplayState,
        isPending: (key) => pendingOps.has(key),
        getPendingKeys: () => Array.from(pendingOps.keys()),
        getPendingOp: (key) => {
            const op = pendingOps.get(key);
            return op ? { seq: op.seq, optimisticValue: op.optimisticValue, baseValue: op.baseValue } : null;
        },
        isHydrated: () => hydrated === true,
        markHydrated: (flag) => { hydrated = flag !== false; },
        getExplicitDirtyKeys: () => Array.from(explicitDirtyKeys),
        markExplicitDirty,
        clearExplicitDirtyKeys: (keys) => {
            if (Array.isArray(keys)) keys.forEach((k) => explicitDirtyKeys.delete(k));
            else explicitDirtyKeys.clear();
        },
        buildSyncPayload,
        applyExternalSync,
        refreshScreenshotLocalSave,
        bindAppState,
        bindPersistenceBridge: (bridge) => { persistenceBridge = bridge || null; },
        getPersistenceBridge: () => persistenceBridge,
        requestDebouncedSave: (options) => {
            if (persistenceBridge && typeof persistenceBridge.scheduleDebouncedSave === 'function') {
                persistenceBridge.scheduleDebouncedSave(options);
                return true;
            }
            return save();
        },
        flushSave: () => {
            if (persistenceBridge && typeof persistenceBridge.flushDebouncedSave === 'function') {
                return persistenceBridge.flushDebouncedSave();
            }
            return false;
        },
        preview: (key, value) => { if (typeof provider.preview === 'function') provider.preview(key, value); },
        set,
        read: () => {
            const genAtStart = providerGeneration;
            const seqAtStart = new Map(keySeqCounters);
            const pendingAtStart = new Set(pendingOps.keys());
            return Promise.resolve(provider.read()).then((snapshot) => {
                if (snapshot && typeof snapshot === 'object' && genAtStart === providerGeneration) {
                    const touched = new Set(pendingAtStart);
                    pendingOps.forEach((_, key) => touched.add(key));
                    keySeqCounters.forEach((seq, key) => {
                        if (seq !== (seqAtStart.get(key) || 0)) touched.add(key);
                    });
                    touched.forEach((key) => {
                        snapshot[key] = getDisplayValue(key);
                    });
                }
                return snapshot;
            });
        },
        subscribe: (listener) => {
            listeners.add(listener);
            return () => listeners.delete(listener);
        },
        // 不是「改一个值」的事（恢复默认模型、登录、保存一组快捷键、重启）：来源提供了才能做，没提供的界面不显示。
        // 返回 Promise<{ ok, ... }>，多出来的字段是这件事自己的答复（比如冲突的是哪个键）
        canRun: (action) => typeof provider.canRun === 'function' && provider.canRun(action) === true,
        run: (action, payload) => {
            if (typeof provider.run !== 'function') return Promise.resolve({ ok: false });
            let outcome;
            try { outcome = provider.run(action, payload); } catch (_) { return Promise.resolve({ ok: false }); }
            return Promise.resolve(outcome).then(
                (answer) => (answer && typeof answer === 'object' ? { ...answer, ok: answer.ok !== false } : { ok: answer !== false }),
                () => ({ ok: false })
            );
        },
        // 来源那边说的一次性的话（保存端口后探测自定义地址不通、重启没成）：不是哪个键的值，只转给在听的界面。
        // notice 是 { type, ... }；没人在听就丢掉，不攒着
        notifyNotice: (notice) => {
            if (!notice || typeof notice !== 'object' || typeof notice.type !== 'string') return;
            noticeListeners.forEach((listener) => { try { listener(notice); } catch (_) {} });
        },
        onNotice: (listener) => {
            if (typeof listener !== 'function') return () => {};
            noticeListeners.add(listener);
            return () => { noticeListeners.delete(listener); };
        },
        // 别处改了值（别的窗口、她自己改的设置），告诉界面重画
        notifyExternalChange: (key) => notify({ key: key || null, value: key ? getDisplayValue(key) : undefined, ok: true, external: true }),
        bindManager: (manager) => { boundManager = manager || null; },
        // 换一种「值从哪来」。next 的样子和上面的 pageProvider 一样：name、keys、has、isAvailable、get、set、read
        //（preview、settlesLater 可以没有；canRun、run 有了才能做「不是改一个值」的那些事）
        use: (next) => {
            providerGeneration += 1;
            pendingOps.clear();
            provider = next || pageProvider;
            notify({ key: null, ok: true, external: true });
        },
        pageProvider
    };
})();
