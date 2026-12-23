/**
 * Avatar UI Popup Config - 三套头像系统的弹窗配置
 * 所有通用逻辑由 AvatarPopupMixin（avatar-ui-popup.js）提供
 * 此文件仅包含各系统的差异化配置和回调
 *
 * 注意：此文件可能在 VRMManager / MMDManager 定义之前加载，
 * 因此 VRM 和 MMD 段落使用 typeof 守卫 + 延迟注册模式。
 */

// 动画时长常量（由 avatar-ui-popup.js 中定义，此处仅引用）
// AVATAR_POPUP_ANIMATION_DURATION_MS 已在 avatar-ui-popup.js 中声明

// 设置弹窗打开与状态变更时的同步代理（优先订阅并读取 NekoSettingsStore，无 store 时回退到全局状态）
// Live2D / VRM / MMD 共用同一实现，仅 prefix 不同；函数体保持自包含以兼容隔离单测按函数块提取执行。
function createSettingsPopupShowSync(prefix) {
    let lastPopup = null;
    let lastContext = null;

    // [idSuffix, storeKey, globalKey, scope('doc'|'popup'), mode]
    // mode: 'direct' | 'allowInterrupt' | 'proactiveVision' | 'defaultTrue'
    const SYNC_SPECS = [
        ['merge-messages', 'mergeMessagesEnabled', 'mergeMessagesEnabled', 'doc', 'direct'],
        ['focus-mode', 'allowInterrupt', 'focusModeEnabled', 'doc', 'allowInterrupt'],
        ['avatar-reaction-bubble', 'avatarReactionBubbleEnabled', 'avatarReactionBubbleEnabled', 'doc', 'direct'],
        ['focus-cognition', 'focusCognitionEnabled', 'focusCognitionEnabled', 'doc', 'direct'],
        ['auto-memory-recall', 'autoMemoryRecallEnabled', 'autoMemoryRecallEnabled', 'doc', 'direct'],
        ['slop-filter', 'slopFilterEnabled', 'slopFilterEnabled', 'doc', 'direct'],
        ['visit-enabled', 'visitEnabled', 'visitEnabled', 'doc', 'direct'],
        ['visit-voice', 'visitVoiceEnabled', 'visitVoiceEnabled', 'doc', 'direct'],
        ['proactive-chat', 'proactiveChatEnabled', 'proactiveChatEnabled', 'popup', 'direct'],
        ['proactive-vision', 'proactiveVisionEnabled', 'proactiveVisionEnabled', 'popup', 'proactiveVision'],
        ['capture-self-ui-mask', 'captureSelfUiMaskEnabled', 'captureSelfUiMaskEnabled', 'popup', 'defaultTrue']
    ];

    const SYNC_KEYS = new Set([
        'mouseTrackingEnabled',
        'activityContextPromptEnabled',
        'privacyMode',
        'theme',
        'palette',
        'paletteOptions'
    ]);
    for (let i = 0; i < SYNC_SPECS.length; i++) {
        SYNC_KEYS.add(SYNC_SPECS[i][1]);
        SYNC_KEYS.add(SYNC_SPECS[i][2]);
    }
    const shouldSyncForDetail = (detail) => {
        if (!detail || !detail.key) return true;
        if (SYNC_KEYS.has(detail.key)) return true;
        if (typeof window !== 'undefined' && Array.isArray(window.CHAT_MODE_CONFIG)) {
            for (let i = 0; i < window.CHAT_MODE_CONFIG.length; i++) {
                const cfg = window.CHAT_MODE_CONFIG[i];
                if (cfg && cfg.globalVarName === detail.key) return true;
            }
        }
        return false;
    };

    const getStore = () => (typeof window !== 'undefined' && window.NekoSettingsStore ? window.NekoSettingsStore : null);
    const readStoreValue = (settingsStore, key) => {
        if (!settingsStore || !key) return undefined;
        if (typeof settingsStore.has === 'function' && !settingsStore.has(key)) return undefined;
        if (typeof settingsStore.getDisplayState === 'function') {
            return settingsStore.getDisplayState(key).value;
        }
        return typeof settingsStore.get === 'function' ? settingsStore.get(key) : undefined;
    };

    const syncSettingsPopup = (popup, context) => {
        if (!popup) return;
        const settingsStore = getStore();
        // 快捷面板使用声明式控件，直接交由其内部 _nkQuickSync 与 NekoSettingsStore 对齐
        if (typeof popup._nkQuickSync === 'function') {
            popup._nkQuickSync();
        }
        // 守卫打在原始值上（反转在守卫之后做）：全局尚未初始化时保持
        // checkbox 创建期的默认态，避免 undefined 被反转成 true 强写
        const syncCheckbox = (cb, rawValue, inverted) => {
            if (!cb || typeof rawValue === 'undefined') return;
            cb.checked = inverted ? !rawValue : !!rawValue;
            if (typeof cb.updateStyle === 'function') cb.updateStyle();
        };

        const AVATAR_PREFIX_RE = /^(live2d|vrm|mmd|pngtuber)-/;
        const belongsToOtherAvatar = (el, stopRoot) => {
            let cur = el;
            while (cur && cur !== stopRoot) {
                const id = typeof cur.id === 'string' ? cur.id : '';
                if (id) {
                    const match = AVATAR_PREFIX_RE.exec(id);
                    if (match) return match[1] !== prefix;
                }
                if (cur.dataset && typeof cur.dataset.avatarPrefix === 'string' && cur.dataset.avatarPrefix) {
                    return cur.dataset.avatarPrefix !== prefix;
                }
                cur = cur.parentElement || null;
            }
            return false;
        };

        const queryByDataSetting = (root, storeKey, filterOtherAvatars) => {
            const attrSelector = `[data-neko-setting="${storeKey}"]`;
            if (!filterOtherAvatars) {
                return root.querySelector(attrSelector);
            }
            if (typeof root.querySelectorAll === 'function') {
                const nodes = root.querySelectorAll(attrSelector);
                let fallbackUnprefixed = null;
                for (let i = 0; i < nodes.length; i += 1) {
                    const node = nodes[i];
                    if (!node || belongsToOtherAvatar(node, root)) continue;
                    if (typeof node.id === 'string' && node.id.indexOf(`${prefix}-`) === 0) {
                        return node;
                    }
                    if (!fallbackUnprefixed) fallbackUnprefixed = node;
                }
                return fallbackUnprefixed;
            }
            const single = root.querySelector(attrSelector);
            if (!single || belongsToOtherAvatar(single, root)) return null;
            return single;
        };

        const queryControl = (root, idSelector, storeKey, preferAttr) => {
            if (!root || typeof root.querySelector !== 'function') return null;
            const filterOtherAvatars = typeof document !== 'undefined' && root === document;
            if (preferAttr && storeKey) {
                const byAttr = queryByDataSetting(root, storeKey, filterOtherAvatars);
                if (byAttr) return byAttr;
            }
            const byId = root.querySelector(idSelector);
            if (byId) return byId;
            if (!preferAttr && storeKey) {
                return queryByDataSetting(root, storeKey, filterOtherAvatars);
            }
            return null;
        };

        for (let i = 0; i < SYNC_SPECS.length; i++) {
            const [idSuffix, storeKey, globalKey, scope, mode] = SYNC_SPECS[i];
            const selector = `#${prefix}-${idSuffix}`;
            const cb = scope === 'popup'
                ? queryControl(popup, selector, storeKey, true)
                : (typeof document !== 'undefined' ? queryControl(document, selector, storeKey, false) : null);
            if (!cb) continue;

            const storeValue = readStoreValue(settingsStore, storeKey);
            if (typeof storeValue !== 'undefined') {
                if (mode === 'allowInterrupt') {
                    // allowInterrupt 在 store 中已为正向值；仅当旧控件显式声明 data-neko-inverted="false" 才取反
                    syncCheckbox(cb, storeValue, !!(cb.dataset && cb.dataset.nekoInverted === 'false'));
                } else if (mode === 'proactiveVision') {
                    syncCheckbox(cb, storeValue, !(cb.dataset && cb.dataset.nekoInverted === 'false'));
                } else {
                    syncCheckbox(cb, storeValue, false);
                }
                continue;
            }

            const rawGlobal = window[globalKey];
            if (mode === 'allowInterrupt') {
                syncCheckbox(cb, rawGlobal, true);
            } else if (mode === 'proactiveVision') {
                syncCheckbox(cb, rawGlobal, !(cb.dataset && cb.dataset.nekoInverted === 'false'));
            } else if (mode === 'defaultTrue') {
                syncCheckbox(cb, typeof rawGlobal === 'undefined' ? undefined : rawGlobal !== false, false);
            } else {
                syncCheckbox(cb, rawGlobal, false);
            }
        }

        // Same source as the checkbox at creation: each avatar type's own
        // getMouseTrackingState (MMD reads its cursorFollow, not the global).
        const mouseTrackingStoreValue = readStoreValue(settingsStore, 'mouseTrackingEnabled');
        const mouseTracking = context && typeof context._getMouseTrackingState === 'function'
            ? context._getMouseTrackingState()
            : (typeof mouseTrackingStoreValue !== 'undefined' ? mouseTrackingStoreValue : window.mouseTrackingEnabled);
        // The switch lives in the animation settings side panel, which is
        // appended to document.body, not to the popup.
        const doc = typeof document !== 'undefined' ? document : null;
        syncCheckbox(queryControl(doc, `#${prefix}-mouse-tracking-toggle`, 'mouseTrackingEnabled', false), mouseTracking, false);

        const contextPrompt = queryControl(doc, `#${prefix}-activity-context-prompt`, 'activityContextPromptEnabled', false);
        const activityValue = readStoreValue(settingsStore, 'activityContextPromptEnabled');
        const resolvedActivity = typeof activityValue !== 'undefined'
            ? activityValue
            : (typeof window.activityContextPromptEnabled === 'undefined' ? undefined : window.activityContextPromptEnabled !== false);
        if (contextPrompt && typeof resolvedActivity !== 'undefined') {
            contextPrompt.checked = resolvedActivity !== false;
            if (typeof window.updateChatModeStyle === 'function') {
                requestAnimationFrame(() => window.updateChatModeStyle(contextPrompt));
            }
        }
        if (window.CHAT_MODE_CONFIG) {
            window.CHAT_MODE_CONFIG.forEach(config => {
                const cb = queryControl(doc, `#${prefix}-proactive-${config.mode}-chat`, config.globalVarName, false);
                const storeModeValue = readStoreValue(settingsStore, config.globalVarName);
                const resolvedMode = typeof storeModeValue !== 'undefined' ? storeModeValue : window[config.globalVarName];
                if (cb && typeof resolvedMode !== 'undefined') {
                    cb.checked = !!resolvedMode;
                    if (typeof window.updateChatModeStyle === 'function') {
                        requestAnimationFrame(() => window.updateChatModeStyle(cb));
                    }
                }
            });
        }
    };

    const syncIfVisible = () => {
        const popup = (lastPopup && lastPopup.isConnected !== false)
            ? lastPopup
            : (typeof document !== 'undefined' && typeof document.getElementById === 'function'
                ? document.getElementById(`${prefix}-popup-settings`)
                : null);
        if (!popup || !popup.style || popup.style.display !== 'flex' || popup._hideTimeoutId) {
            return;
        }
        syncSettingsPopup(popup, lastContext);
    };

    const ensureStoreSubscription = () => {
        const currentStore = getStore();
        if (!currentStore || typeof currentStore.subscribe !== 'function') return;
        const subscriptions = createSettingsPopupShowSync._storeSubscriptions
            || (createSettingsPopupShowSync._storeSubscriptions = Object.create(null));
        const existing = subscriptions[prefix];
        if (existing && existing.store === currentStore && existing.syncFn === syncIfVisible) {
            return;
        }
        if (existing && typeof existing.off === 'function') {
            try { existing.off(); } catch (_) {}
        }
        const off = currentStore.subscribe((detail) => {
            if (!shouldSyncForDetail(detail)) return;
            syncIfVisible();
        });
        subscriptions[prefix] = { store: currentStore, syncFn: syncIfVisible, off };
    };

    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        const handlers = createSettingsPopupShowSync._hydratedSyncHandlers
            || (createSettingsPopupShowSync._hydratedSyncHandlers = Object.create(null));
        const previousHandler = handlers[prefix];
        if (previousHandler && typeof window.removeEventListener === 'function') {
            window.removeEventListener('neko:conversation-settings-hydrated', previousHandler);
        }
        const onHydrated = () => {
            ensureStoreSubscription();
            syncIfVisible();
        };
        handlers[prefix] = onHydrated;
        window.addEventListener('neko:conversation-settings-hydrated', onHydrated);
    }

    ensureStoreSubscription();

    return function(popup, buttonId) {
        if (buttonId !== 'settings') return;
        lastPopup = popup;
        lastContext = this;
        ensureStoreSubscription();
        syncSettingsPopup(popup, this);
    };
}

// ═══════════════════════════════════════════════════════
// Live2D（HTML 静态加载时已可用）
// ═══════════════════════════════════════════════════════

if (typeof Live2DManager !== 'undefined') {
    AvatarPopupMixin.apply(Live2DManager.prototype, 'live2d', {
        animationDurationMs: AVATAR_POPUP_ANIMATION_DURATION_MS,
        characterMenuItems: [
            { id: 'general', label: '通用设置', labelKey: 'settings.menu.general', icon: '/static/icons/live2d_settings_icon.png', action: 'navigate', url: '/character_card_manager' },
            { id: 'emote-maker', label: '表情包制作', labelKey: 'settings.menu.emoteMaker', icon: '/static/icons/emoji_icon.png', action: 'navigate', url: '/emote_maker' },
            { id: 'live2d-manage', label: '模型管理', labelKey: 'settings.menu.modelSettings', icon: '/static/icons/character_icon.png', action: 'navigate', urlBase: '/model_manager' },
            { id: 'voice-clone', label: '声音克隆', labelKey: 'settings.menu.voiceClone', icon: '/static/icons/voice_clone_icon.png', action: 'navigate', url: '/voice_clone' }
        ],
        onMouseTrackingToggle: function(enabled) {
            window.mouseTrackingEnabled = enabled;
            if (window.live2dManager && typeof window.live2dManager.setMouseTrackingEnabled === 'function') {
                window.live2dManager.setMouseTrackingEnabled(enabled);
            }
            console.log(`[Live2D] 跟踪鼠标切换: enabled=${enabled}`);
        },
        getMouseTrackingState: function() {
            return window.mouseTrackingEnabled !== false;
        },
        overrides: {
            _onPopupShow: createSettingsPopupShowSync('live2d')
        }
    });
}

// ═══════════════════════════════════════════════════════
// VRM（动态加载，可能尚不存在）
// ═══════════════════════════════════════════════════════

const _vrmPopupConfig = {
    animationDurationMs: AVATAR_POPUP_ANIMATION_DURATION_MS,
    characterMenuItems: [
        { id: 'general', label: '通用设置', labelKey: 'settings.menu.general', icon: '/static/icons/live2d_settings_icon.png', action: 'navigate', url: '/character_card_manager' },
        { id: 'emote-maker', label: '表情包制作', labelKey: 'settings.menu.emoteMaker', icon: '/static/icons/emoji_icon.png', action: 'navigate', url: '/emote_maker' },
        { id: 'vrm-manage', label: '模型管理', labelKey: 'settings.menu.modelSettings', icon: '/static/icons/character_icon.png', action: 'navigate', urlBase: '/model_manager' },
        { id: 'voice-clone', label: '声音克隆', labelKey: 'settings.menu.voiceClone', icon: '/static/icons/voice_clone_icon.png', action: 'navigate', url: '/voice_clone' }
    ],
    onQualityChange: function(quality) {
        const followLevel = quality === 'high' ? 'medium' : 'low';
        window.cursorFollowPerformanceLevel = followLevel;
        if (window.vrmManager && typeof window.vrmManager.setCursorFollowPerformance === 'function') {
            window.vrmManager.setCursorFollowPerformance(followLevel);
        }
        window.dispatchEvent(new CustomEvent('neko-cursor-follow-performance-changed', { detail: { level: followLevel } }));
    },
    onMouseTrackingToggle: function(enabled) {
        window.mouseTrackingEnabled = enabled;
        if (window.vrmManager && typeof window.vrmManager.setMouseTrackingEnabled === 'function') {
            window.vrmManager.setMouseTrackingEnabled(enabled);
        }
        console.log(`[VRM] 跟踪鼠标已${enabled ? '开启' : '关闭'}`);
    },
    getMouseTrackingState: function() {
        return window.mouseTrackingEnabled !== false;
    },
    overrides: {
        _onPopupShow: createSettingsPopupShowSync('vrm')
    }
};

if (typeof VRMManager !== 'undefined') {
    AvatarPopupMixin.apply(VRMManager.prototype, 'vrm', _vrmPopupConfig);
} else {
    // VRM 模块尚未加载，等 vrm-modules-ready 事件后再注入
    window.addEventListener('vrm-modules-ready', () => {
        if (typeof VRMManager !== 'undefined' && !VRMManager.prototype.createPopup) {
            AvatarPopupMixin.apply(VRMManager.prototype, 'vrm', _vrmPopupConfig);
        }
    }, { once: true });
}

// ═══════════════════════════════════════════════════════
// MMD（动态加载，可能尚不存在）
// ═══════════════════════════════════════════════════════

// 向后兼容的全局函数
function createMMDPopup(parentElement, items, options = {}) {
    const popup = document.createElement('div');
    popup.className = 'mmd-popup';
    items.forEach(item => {
        const el = document.createElement('div');
        el.className = 'mmd-popup-item';
        el.textContent = item.label;
        if (item.selected) el.classList.add('selected');
        el.addEventListener('click', (e) => {
            e.stopPropagation();
            if (item.onClick) item.onClick();
            hideMMDPopup(popup);
        });
        popup.appendChild(el);
    });
    parentElement.style.position = 'relative';
    parentElement.appendChild(popup);
    return popup;
}
function showMMDPopup(popup) {
    if (!popup) return;
    if (popup._hideTimer) { clearTimeout(popup._hideTimer); popup._hideTimer = null; }
    popup.style.display = 'flex';
    requestAnimationFrame(() => { popup.classList.add('visible'); });
}
function hideMMDPopup(popup) {
    if (!popup) return;
    popup.classList.remove('visible');
    popup._hideTimer = setTimeout(() => { popup.style.display = 'none'; }, AVATAR_POPUP_ANIMATION_DURATION_MS);
}
window.createMMDPopup = createMMDPopup;
window.showMMDPopup = showMMDPopup;
window.hideMMDPopup = hideMMDPopup;

const _mmdPopupConfig = {
    animationDurationMs: AVATAR_POPUP_ANIMATION_DURATION_MS,
    characterMenuItems: [
        { id: 'general', label: '通用设置', labelKey: 'settings.menu.general', icon: '/static/icons/live2d_settings_icon.png', action: 'navigate', url: '/character_card_manager' },
        { id: 'emote-maker', label: '表情包制作', labelKey: 'settings.menu.emoteMaker', icon: '/static/icons/emoji_icon.png', action: 'navigate', url: '/emote_maker' },
        { id: 'mmd-manage', label: '模型管理', labelKey: 'settings.menu.modelSettings', icon: '/static/icons/character_icon.png', action: 'navigate', urlBase: '/model_manager' },
        { id: 'voice-clone', label: '声音克隆', labelKey: 'settings.menu.voiceClone', icon: '/static/icons/voice_clone_icon.png', action: 'navigate', url: '/voice_clone' }
    ],
    sidePanelContainerLayout: {
        alignItems: 'stretch',
        flexDirection: 'column',
        flexWrap: 'nowrap',
        width: 'max-content'
    },
    onMouseTrackingToggle: function(enabled) {
        window.mouseTrackingEnabled = enabled;
        if (this.cursorFollow) {
            this.cursorFollow.setEnabled(enabled);
        }
        console.log(`[MMD] 跟踪鼠标已${enabled ? '开启' : '关闭'}`);
    },
    getMouseTrackingState: function() {
        // Before the model (and its cursorFollow) is loaded, show the saved
        // global setting instead of "off".
        return this.cursorFollow ? this.cursorFollow.enabled : window.mouseTrackingEnabled !== false;
    },
    // Same show-time refresh as Live2D / VRM: a setting changed in another
    // window must not leave a stale checkbox here.
    overrides: {
        _onPopupShow: createSettingsPopupShowSync('mmd')
    }
};

if (typeof MMDManager !== 'undefined') {
    AvatarPopupMixin.apply(MMDManager.prototype, 'mmd', _mmdPopupConfig);
} else {
    // MMD 模块尚未加载，等 mmd-modules-ready 事件后再注入
    window.addEventListener('mmd-modules-ready', () => {
        if (typeof MMDManager !== 'undefined' && !MMDManager.prototype.createPopup) {
            AvatarPopupMixin.apply(MMDManager.prototype, 'mmd', _mmdPopupConfig);
        }
    }, { once: true });
}
