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

    const appState = () => window.appState || {};
    const bool = (value, fallback) => (typeof value === 'boolean' ? value : fallback);
    const num = (value, fallback) => {
        const next = Number(value);
        return Number.isFinite(next) ? next : fallback;
    };
    const has = (owner, name) => !!owner && typeof owner[name] === 'function';
    const call = (name, ...args) => (typeof window[name] === 'function' ? window[name](...args) : undefined);
    const emit = (name, detail) => window.dispatchEvent(new CustomEvent(name, { detail }));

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

    // 聊天栏打字特效的样式名单，第一项是默认（与 app-settings.js 的 _CHAT_TYPING_EFFECT_STYLES 一致）
    const CHAT_TYPING_EFFECT_STYLES = ['glow-line', 'starburst', 'combo', 'paw', 'notes'];
    const chatTypingEffectStyle = (value) => (CHAT_TYPING_EFFECT_STYLES.indexOf(value) !== -1 ? value : CHAT_TYPING_EFFECT_STYLES[0]);

    // 存盘。页面还没准备好（没有 saveNEKOSettings）时，写入只改了内存，不能报成功
    function save() {
        if (typeof window.saveNEKOSettings !== 'function') return false;
        window.saveNEKOSettings();
        return true;
    }

    // 设置窗口打开时把当前形象的管理器交进来：画质、跟踪鼠标这两项要通知它。没交（独立窗口里）就只发事件
    let boundManager = null;

    // 一个布尔值同时放在 window 和 appState 上、改完存盘的那一类
    function flag(name, defaultOn, afterSet) {
        return {
            get: () => bool(window[name], defaultOn ? appState()[name] !== false : appState()[name] === true),
            set: (value) => {
                const next = value === true;
                window[name] = next;
                appState()[name] = next;
                const saved = save();
                if (typeof afterSet === 'function') afterSet(next);
                return saved;
            }
        };
    }

    // 她可以聊的话题：开着的那一项刚打开时，重排一次搭话的计时
    function chatMode(name, defaultOn) {
        return flag(name, defaultOn, (next) => {
            if (next && window.proactiveChatEnabled) call('resetProactiveChatBackoff');
        });
    }

    function interval(name, fallback, afterSet) {
        return {
            get: () => num(window[name], num(appState()[name], fallback)),
            set: (value) => {
                const next = Number(value);
                if (!Number.isFinite(next)) return false;
                window[name] = next;
                appState()[name] = next;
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
        proactiveMiniGameInviteEnabled: chatMode('proactiveMiniGameInviteEnabled', true),
        proactiveTheaterInviteEnabled: chatMode('proactiveTheaterInviteEnabled', true),
        mergeMessagesEnabled: flag('mergeMessagesEnabled', false),
        // 「允许打断」存的是反过来的那个值（专注模式 = 不许打断）
        allowInterrupt: {
            get: () => !bool(window.focusModeEnabled, appState().focusModeEnabled === true),
            set: (value) => {
                const focus = value !== true;
                window.focusModeEnabled = focus;
                appState().focusModeEnabled = focus;
                return save();
            }
        },
        textGuardMaxLength: {
            get: () => {
                const value = window.textGuardMaxLength;
                return (value === null || value === undefined) ? num(appState().textGuardMaxLength, 300) : num(value, 300);
            },
            set: (value) => {
                const next = Number(value) || 0;
                window.textGuardMaxLength = next;
                appState().textGuardMaxLength = next;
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
            get: () => bool(window.proactiveVisionEnabled, appState().proactiveVisionEnabled !== false),
            set: (value) => {
                const enabled = value === true;
                window.proactiveVisionEnabled = enabled;
                appState().proactiveVisionEnabled = enabled;
                const saved = save();
                if (enabled) {
                    call('acquireProactiveVisionAfterUserEnable');
                    call('resetProactiveChatBackoff');
                    if (window.isRecording && call('canProactiveVisionRunDuringSpeech') === true) call('startProactiveVisionDuringSpeech');
                } else {
                    call('releaseProactiveVisionStream');
                    if (!window.proactiveChatEnabled) call('stopProactiveChatSchedule');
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
        // 聊天栏打字特效：默认关。样式名单与 app-settings.js 的 _CHAT_TYPING_EFFECT_STYLES 一致，第一项是默认
        chatTypingEffectEnabled: flag('chatTypingEffectEnabled', false),
        chatTypingEffectStyle: {
            get: () => chatTypingEffectStyle(appState().chatTypingEffectStyle),
            set: (value) => {
                appState().chatTypingEffectStyle = chatTypingEffectStyle(value);
                return save();
            }
        },
        avatarReactionBubbleEnabled: flag('avatarReactionBubbleEnabled', true, (next) => {
            emit('neko-avatar-reaction-bubble-setting-changed', { enabled: next, timestamp: Date.now() });
        }),
        mouseTrackingEnabled: {
            get: () => (has(boundManager, '_getMouseTrackingState')
                ? boundManager._getMouseTrackingState() !== false
                : window.mouseTrackingEnabled !== false),
            set: (value) => {
                const enabled = value === true;
                if (has(boundManager, '_onMouseTrackingToggle')) {
                    // 各形象自己的回调负责写全局变量、通知模型
                    boundManager._onMouseTrackingToggle(enabled);
                } else {
                    window.mouseTrackingEnabled = enabled;
                    if (has(window.live2dManager, 'setMouseTrackingEnabled')) window.live2dManager.setMouseTrackingEnabled(enabled);
                    if (has(window.vrmManager, 'setMouseTrackingEnabled')) window.vrmManager.setMouseTrackingEnabled(enabled);
                    const mmdFollow = window.mmdManager && window.mmdManager.cursorFollow;
                    if (has(mmdFollow, 'setEnabled')) mmdFollow.setEnabled(enabled);
                }
                return save();
            }
        },
        live2dFullscreenTrackingEnabled: {
            get: () => window.live2dFullscreenTrackingEnabled === true,
            set: (value) => {
                const enabled = value === true;
                window.live2dFullscreenTrackingEnabled = enabled;
                if (has(window.live2dManager, 'setFullscreenTrackingEnabled')) window.live2dManager.setFullscreenTrackingEnabled(enabled);
                return save();
            }
        },
        humanoidLocalTrackingEnabled: {
            get: () => window.humanoidLocalTrackingEnabled === true,
            set: (value) => {
                const enabled = value === true;
                window.humanoidLocalTrackingEnabled = enabled;
                const vrmFollow = window.vrmManager && window.vrmManager._cursorFollow;
                const mmdFollow = window.mmdManager && window.mmdManager.cursorFollow;
                if (has(vrmFollow, 'setLocalTrackingEnabled')) vrmFollow.setLocalTrackingEnabled(enabled);
                if (has(mmdFollow, 'setLocalTrackingEnabled')) mmdFollow.setLocalTrackingEnabled(enabled);
                return save();
            }
        },
        lockedHoverFadeEnabled: {
            get: () => window.lockedHoverFadeEnabled !== false,
            set: (value) => {
                const enabled = value === true;
                window.lockedHoverFadeEnabled = enabled;
                const saved = save();
                // 关掉时马上让正淡着的她恢复；打开不用通知，下次悬停自然生效
                if (!enabled) emit('neko-locked-hover-fade-changed', { enabled });
                return saved;
            }
        },
        modelClickShakeEnabled: {
            get: () => (has(window.NekoAvatarClickShake, 'isEnabled')
                ? window.NekoAvatarClickShake.isEnabled() !== false
                : window.modelClickShakeEnabled !== false),
            set: (value) => {
                window.modelClickShakeEnabled = value === true;
                return save();
            }
        },
        renderQuality: {
            get: () => window.renderQuality || appState().renderQuality || 'medium',
            set: (value) => {
                window.renderQuality = value;
                appState().renderQuality = value;
                const saved = save();
                // 防抖：连续切换画质只重载一次模型
                if (qualityTimer) clearTimeout(qualityTimer);
                qualityTimer = setTimeout(() => {
                    qualityTimer = null;
                    emit('neko-render-quality-changed', { quality: window.renderQuality });
                    if (has(boundManager, '_onQualityChange')) boundManager._onQualityChange(window.renderQuality);
                }, 300);
                return saved;
            }
        },
        targetFrameRate: {
            get: () => num(window.targetFrameRate, num(appState().targetFrameRate, 60)),
            set: (value) => {
                const fps = Number(value);
                if (!Number.isFinite(fps)) return false;
                window.targetFrameRate = fps;
                appState().targetFrameRate = fps;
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
            get: () => bool(appState().subtitleEnabled, subtitleSettings().subtitleEnabled === true),
            set: (value) => {
                const enabled = value === true;
                appState().subtitleEnabled = enabled;
                if (has(subtitle(), 'updateSettings')) subtitle().updateSettings({ subtitleEnabled: enabled });
                if (has(window.subtitleBridge, 'setSubtitleEnabled')) window.subtitleBridge.setSubtitleEnabled(enabled);
                return save();
            }
        },
        // 字幕翻译成哪种语言
        userLanguage: {
            get: () => appState().userLanguage || subtitleSettings().userLanguage || 'zh',
            set: (value) => {
                appState().userLanguage = value;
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

        // ── 喵宇宙 ──
        communityEntryHidden: moduleFlag(() => window.nekoCommunityEntry, 'isHidden', 'setHidden', false),
        forgeDropEffectsEnabled: {
            get: () => window.forgeDropEffectsEnabled !== false,
            set: (value) => {
                const enabled = value === true;
                window.forgeDropEffectsEnabled = enabled;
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
            set: (value) => postTtsMute(value === true)
        },
        memoryAutoReview: {
            get: () => backendCache.memoryAutoReview,
            set: (value) => postJson('/api/memory/review_config', { enabled: value === true }, true)
        },
        memoryStrong: {
            get: () => backendCache.memoryStrong,
            set: (value) => postJson('/api/memory/powerful_memory_config', { enabled: value === true }, true)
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
            if (!response.ok || !data) return { ok: false, status: response.status };
            return { ok: requireSuccess ? data.success === true : data.success !== false, status: response.status, data };
        })).catch(() => ({ ok: false, status: 0 })).finally(guard.done);
    }

    function getJson(url, ms) {
        const guard = withTimeout(ms || 3000);
        return fetch(url, { headers: { Accept: 'application/json' }, signal: guard.signal })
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

    function postTtsMute(mutedNow) {
        return postJson('/api/config/tts_mute', { muted: mutedNow }, true).then((result) => {
            if (result.ok) { backendCache.disableTts = mutedNow; return true; }
            // 404、405：后端还没有这个接口。别的失败（校验没过、存不进去）不换路，如实报失败
            if (result.status !== 404 && result.status !== 405) return false;
            return postJson('/api/config/core_api', { disableTts: mutedNow }, false).then((fallback) => {
                if (fallback.ok) backendCache.disableTts = mutedNow;
                return fallback.ok;
            });
        });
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
        set: (key, value) => {
            const def = DEFS[key];
            if (!def || def.readOnly || typeof def.set !== 'function') return Promise.resolve(false);
            let result;
            try { result = def.set(value); } catch (_) { return Promise.resolve(false); }
            // 各项的写法返回三种东西：true / false；一个 Promise；或者和后端说话的 { ok }。只有明确的 false 算失败
            const succeeded = (outcome) => (outcome && typeof outcome === 'object' ? outcome.ok !== false : outcome !== false);
            return Promise.resolve(result).then(succeeded, () => false);
        },
        read: () => {
            const snapshot = { available: typeof window.saveNEKOSettings === 'function', provider: 'page' };
            Object.keys(DEFS).forEach((key) => { snapshot[key] = pageProvider.get(key); });
            const memory = (key, url) => getJson(url).then((result) => {
                if (result.ok && result.data && typeof result.data.enabled === 'boolean') {
                    backendCache[key] = result.data.enabled;
                    snapshot[key] = result.data.enabled;
                } else {
                    snapshot[key] = null;
                }
            });
            // 识别能力（线路支不支持独立识别、本地识别装没装、AI 服务里的识别槽位）整份强制刷新一次，
            // 和原来打开识别面板时一样：初次探测失败、或者这个窗口错过了一次配置重载，打开设置就能补回来
            const refreshesCapability = typeof window.refreshCoreApiCapability === 'function';
            const core = getJson('/api/config/core_api').then((result) => {
                if (!result.ok || !result.data) return;
                if (typeof result.data.disableTts === 'boolean') {
                    backendCache.disableTts = result.data.disableTts;
                    snapshot.disableTts = result.data.disableTts;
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
                    snapshot.autostartEnabled = pageProvider.get('autostartEnabled');
                    snapshot.autostartSupported = pageProvider.get('autostartSupported');
                }).catch(() => {})
                : Promise.resolve();
            return Promise.all([
                memory('memoryAutoReview', '/api/memory/review_config'),
                memory('memoryStrong', '/api/memory/powerful_memory_config'),
                asr,
                startup
            ]).then(() => snapshot, () => snapshot);
        }
    };

    // ── 对外 ──

    let provider = pageProvider;
    const listeners = new Set();
    const noticeListeners = new Set();

    function notify(detail) {
        listeners.forEach((listener) => { try { listener(detail); } catch (_) {} });
        emit(CHANGE_EVENT, detail);
    }

    function set(key, value) {
        return Promise.resolve(provider.set(key, value)).then((ok) => {
            const result = { ok: ok === true };
            notify({ key, value: provider.get(key), requested: value, ok: result.ok });
            return result;
        }, () => {
            notify({ key, value: provider.get(key), requested: value, ok: false });
            return { ok: false };
        });
    }

    // 有几项的值是别的模块管的，它们变了会发自己的事件：转成读写层的「变了」，界面只用听一处。
    // 对话设置从服务器、别的窗口同步过来以后哪几项变了说不准，按「全部重画」处理
    [
        ['neko:autostart-status-changed', ['autostartEnabled', 'autostartSupported']],
        ['neko:widget-mode-state-changed', ['edgePeekEnabled', 'edgePeekStealthEnabled']],
        ['neko:core-api-capability-changed', ['asrState']],
        // 串门的发布总闸探完了：串门那几项「可不可用」变了
        ['neko-visit-availability-changed', ['visitEnabled', 'visitVoiceEnabled']],
        // 配色换了（日夜一换配色也跟着换）、登记表多了一套
        ['neko-palette-changed', ['palette', 'paletteOptions', 'theme']],
        ['neko:conversation-settings-hydrated', [null]],
        // 聊天栏打字特效：别的窗口同步过来时 app-settings.js 发的（跨窗口那条路不发上面的 hydrated）
        ['neko-chat-typing-effect-changed', ['chatTypingEffectEnabled', 'chatTypingEffectStyle']]
    ].forEach(([type, keys]) => {
        window.addEventListener(type, () => {
            if (provider !== pageProvider) return;
            keys.forEach((key) => notify({ key, value: key ? provider.get(key) : undefined, ok: true, external: true }));
        });
    });

    window.NekoSettingsStore = {
        CHANGE_EVENT,
        get provider() { return provider.name; },
        keys: () => provider.keys(),
        has: (key) => provider.has(key),
        isAvailable: (key) => provider.isAvailable(key),
        settlesLater: (key) => (typeof provider.settlesLater === 'function' ? provider.settlesLater(key) === true : false),
        get: (key) => provider.get(key),
        preview: (key, value) => { if (typeof provider.preview === 'function') provider.preview(key, value); },
        set,
        read: () => Promise.resolve(provider.read()),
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
        notifyExternalChange: (key) => notify({ key: key || null, value: key ? provider.get(key) : undefined, ok: true, external: true }),
        bindManager: (manager) => { boundManager = manager || null; },
        // 换一种「值从哪来」。next 的样子和上面的 pageProvider 一样：name、keys、has、isAvailable、get、set、read
        //（preview、settlesLater 可以没有；canRun、run 有了才能做「不是改一个值」的那些事）
        use: (next) => {
            provider = next || pageProvider;
            notify({ key: null, ok: true, external: true });
        },
        pageProvider
    };
})();
