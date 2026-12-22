/**
 * Avatar UI Popup Mixin - 统一的弹出框组件库
 * 为 MMD/VRM/Live2D 提供通用的弹窗逻辑
 *
 * 使用方式：
 *   AvatarPopupMixin.apply(XXXManager.prototype, 'xxx', { options });
 */

// 常量
const AVATAR_POPUP_ANIMATION_DURATION_MS = 200;
const AVATAR_POPUP_HOVER_COLLAPSE_DELAY_MS = 260;
const AVATAR_POPUP_HOVER_BRIDGE_GRACE_MS = 900;
const AVATAR_POPUP_HOVER_RECHECK_MS = 90;
const AVATAR_POPUP_HOVER_BRIDGE_PADDING_PX = 18;
const AVATAR_CHARACTER_MANAGER_WINDOW_WIDTH = 1240;
const AVATAR_CHARACTER_MANAGER_WINDOW_HEIGHT = 940;

// Proactive chat / vision interval defaults are owned by app-state.js (window.appConst).
// These literals are display-only fallbacks for pages that don't load app-state.js and
// must match it (guarded by tests/unit/test_proactive_interval_defaults_static.py).
const AVATAR_POPUP_FALLBACK_PROACTIVE_CHAT_INTERVAL = 15;
const AVATAR_POPUP_FALLBACK_PROACTIVE_VISION_INTERVAL = 10;

function getAvatarPopupDefaultInterval(constKey, fallback) {
    const value = window.appConst ? window.appConst[constKey] : undefined;
    return Number.isFinite(value) ? value : fallback;
}

function isAvatarFramedSettingsWindowUrl(finalUrl) {
    return typeof finalUrl === 'string'
        && (
            finalUrl.startsWith('/character_card_manager')
            || finalUrl.startsWith('/chara_manager')
            || finalUrl.startsWith('/api_key')
            || finalUrl.startsWith('/voice_identity')
            || finalUrl.startsWith('/memory_browser')
            || finalUrl.startsWith('/emote_maker')
            || finalUrl.startsWith('/settings/theme-packages')
        );
}

function buildAvatarCenteredWindowFeatures(width, height) {
    const availableWidth = Math.max(1, Number(window.screen && (window.screen.availWidth || window.screen.width)) || width);
    const availableHeight = Math.max(1, Number(window.screen && (window.screen.availHeight || window.screen.height)) || height);
    const windowWidth = Math.min(width, Math.max(720, availableWidth - 80));
    const windowHeight = Math.min(height, Math.max(560, availableHeight - 80));
    // 居中走 core 公共 helper：多显示器下叠加当前屏幕偏移，避免副屏弹窗跳回主屏。
    if (typeof window.buildCenteredPopupFeatures === 'function') {
        return window.buildCenteredPopupFeatures(windowWidth, windowHeight);
    }
    const left = Math.max(0, Math.floor((availableWidth - windowWidth) / 2));
    const top = Math.max(0, Math.floor((availableHeight - windowHeight) / 2));
    return `width=${windowWidth},height=${windowHeight},left=${left},top=${top},menubar=no,toolbar=no,location=no,status=no,resizable=yes,scrollbars=yes`;
}

function buildAvatarFullscreenWindowFeatures() {
    const screenRef = window.screen || {};
    const width = Math.max(720, Math.floor(Number(screenRef.availWidth || screenRef.width) || 1280));
    const height = Math.max(560, Math.floor(Number(screenRef.availHeight || screenRef.height) || 900));
    const left = Number.isFinite(screenRef.availLeft) ? screenRef.availLeft : 0;
    const top = Number.isFinite(screenRef.availTop) ? screenRef.availTop : 0;
    return `width=${width},height=${height},left=${left},top=${top},menubar=no,toolbar=no,location=no,status=no,resizable=yes,scrollbars=yes`;
}

function getAvatarNavigationWindowFeatures(finalUrl) {
    if (isAvatarFramedSettingsWindowUrl(finalUrl)) {
        return buildAvatarCenteredWindowFeatures(
            AVATAR_CHARACTER_MANAGER_WINDOW_WIDTH,
            AVATAR_CHARACTER_MANAGER_WINDOW_HEIGHT
        );
    }
    return undefined;
}

// 声纹运行模式在进程启动时固定；拿不到状态时保留入口，由后端拒绝写操作。
// off 模式下仍有已存声纹或过滤请求时保留入口，让用户能关闭过滤或删除声纹。
function hideAvatarVoiceIdentityEntryWhenDisabled(menuItem) {
    if (!menuItem || typeof fetch !== 'function') return;
    fetch('/api/voice-identity/status', { cache: 'no-store' })
        .then(response => (response.ok ? response.json() : null))
        .then(status => {
            if (
                status
                && status.runtime_mode === 'off'
                && status.has_profile !== true
                && status.requested_enabled !== true
            ) {
                menuItem.style.display = 'none';
            }
        })
        .catch(() => { });
}

// 本地截图保存开关：仅在后端确认当前为本机直连（/api/screenshot/available）时显示，
// 远程 / 代理部署保持隐藏，不展示不可用或未知状态的开关。
const SCREENSHOT_LOCAL_SAVE_ENTRY_ATTR = 'data-neko-screenshot-local-save-entry';
const SCREENSHOT_LOCAL_SAVE_STORAGE_SYNC_KEY = 'nekoScreenshotLocalSaveSync';
const SCREENSHOT_LOCAL_SAVE_TIMEOUT_MS = 15000;

const screenshotLocalSaveState = {
    available: false,
    enabled: false,
    hydrated: false,
    saving: false,
    pendingRefreshAfterSave: false,
    mutationSeq: 0,
    refreshSeq: 0,
    refreshPromise: null
};

function getScreenshotLocalSaveEntries() {
    if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') {
        return [];
    }
    return Array.from(document.querySelectorAll(`[${SCREENSHOT_LOCAL_SAVE_ENTRY_ATTR}]`));
}

function syncScreenshotLocalSaveEntry(entry) {
    if (!entry) return;
    // 声明式控件（avatar-ui-menu.js 的 checkCell）由 NekoSettingsStore 与自身 _nkSync 管理显隐与禁用态，
    // 绝不向其写入旧内联样式（opacity/cursor/tabIndex/display），避免双 Tab 停靠或旧状态闪隐。
    if (typeof entry._nkSync === 'function') {
        entry._nkSync();
        return;
    }
    const isVisible = screenshotLocalSaveState.available === true;
    const isChecked = isVisible && screenshotLocalSaveState.enabled === true;
    const isSaving = screenshotLocalSaveState.saving === true;
    entry.style.display = isVisible ? '' : 'none';
    const checkbox = typeof entry.querySelector === 'function'
        ? entry.querySelector('input[type="checkbox"]')
        : null;
    if (checkbox) {
        checkbox.checked = isChecked;
        checkbox.disabled = isSaving;
    }
    entry.setAttribute('aria-disabled', isSaving ? 'true' : 'false');
    entry.setAttribute('tabIndex', isSaving ? '-1' : '0');
    entry.style.opacity = isSaving ? '0.5' : '1';
    const cursor = isSaving ? 'default' : 'pointer';
    entry.style.cursor = cursor;
    if (typeof entry.querySelector === 'function') {
        const indicator = entry.querySelector('[role="presentation"]');
        const label = entry.querySelector('label');
        if (indicator) indicator.style.cursor = cursor;
        if (label) label.style.cursor = cursor;
    }
    if (typeof entry._nekoUpdateSettingsToggleStyle === 'function') {
        entry._nekoUpdateSettingsToggleStyle();
    } else if (checkbox && typeof checkbox.updateStyle === 'function') {
        checkbox.updateStyle();
    }
}

function syncScreenshotLocalSaveEntries() {
    getScreenshotLocalSaveEntries().forEach(syncScreenshotLocalSaveEntry);
}

let emittingScreenshotLocalSaveEvent = false;
let subscribedPopupScreenshotStore = null;
let unsubscribePopupScreenshotStore = null;

function getPageSettingsStoreForPopup() {
    const settingsStore = typeof window !== 'undefined' ? window.NekoSettingsStore : null;
    if (!settingsStore || settingsStore.provider !== 'page') return null;
    return settingsStore;
}

function ensurePopupScreenshotStoreSubscription(settingsStore) {
    if (!settingsStore || typeof settingsStore.subscribe !== 'function') return;
    if (subscribedPopupScreenshotStore === settingsStore) return;
    if (typeof unsubscribePopupScreenshotStore === 'function') {
        try { unsubscribePopupScreenshotStore(); } catch (_) {}
    }
    subscribedPopupScreenshotStore = settingsStore;
    unsubscribePopupScreenshotStore = settingsStore.subscribe((detail) => {
        if (detail && detail.key && detail.key !== 'screenshotLocalSave') return;
        if (getPageSettingsStoreForPopup() !== settingsStore) return;
        syncScreenshotLocalSaveStateFromStore(settingsStore);
        syncScreenshotLocalSaveEntries();
        const isStillPending = screenshotLocalSaveState.saving
            || (typeof settingsStore.isPending === 'function' && settingsStore.isPending('screenshotLocalSave') === true);
        if (
            screenshotLocalSaveState.pendingRefreshAfterSave === true
            && !isStillPending
        ) {
            screenshotLocalSaveState.pendingRefreshAfterSave = false;
            void refreshScreenshotLocalSaveToggles({ force: true });
        }
    });
}

function syncScreenshotLocalSaveStateFromStore(settingsStore) {
    if (!settingsStore) return;
    const display = typeof settingsStore.getDisplayState === 'function'
        ? settingsStore.getDisplayState('screenshotLocalSave')
        : {
            available: typeof settingsStore.isAvailable === 'function' && settingsStore.isAvailable('screenshotLocalSave'),
            value: typeof settingsStore.get === 'function' && settingsStore.get('screenshotLocalSave') === true,
            pending: typeof settingsStore.isPending === 'function' && settingsStore.isPending('screenshotLocalSave')
        };
    screenshotLocalSaveState.available = display.available === true;
    screenshotLocalSaveState.enabled = screenshotLocalSaveState.available && display.value === true;
    screenshotLocalSaveState.saving = display.pending === true;
    screenshotLocalSaveState.hydrated = true;
}

function notifyScreenshotLocalSaveChanged(enabled) {
    const normalized = enabled === true;
    emittingScreenshotLocalSaveEvent = true;
    try {
        if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
            try {
                window.dispatchEvent(new CustomEvent('neko-screenshot-local-save-changed', {
                    detail: { enabled: normalized }
                }));
            } catch (_) { /* ignore */ }
        }
    } finally {
        emittingScreenshotLocalSaveEvent = false;
    }
    try {
        if (typeof localStorage !== 'undefined' && localStorage && typeof localStorage.setItem === 'function') {
            localStorage.setItem(
                SCREENSHOT_LOCAL_SAVE_STORAGE_SYNC_KEY,
                JSON.stringify({ enabled: normalized, ts: Date.now() })
            );
        }
    } catch (_) { /* ignore storage quota or privacy restrictions */ }
}

function refreshScreenshotLocalSaveToggles(options) {
    const settingsStore = getPageSettingsStoreForPopup();
    if (settingsStore && typeof settingsStore.refreshScreenshotLocalSave === 'function') {
        ensurePopupScreenshotStoreSubscription(settingsStore);
        const isPendingSave = screenshotLocalSaveState.saving
            || (typeof settingsStore.isPending === 'function' && settingsStore.isPending('screenshotLocalSave') === true);
        if (isPendingSave) {
            screenshotLocalSaveState.pendingRefreshAfterSave = true;
            return Promise.resolve(screenshotLocalSaveState);
        }
        return Promise.resolve(settingsStore.refreshScreenshotLocalSave())
            .then(() => {
                syncScreenshotLocalSaveStateFromStore(settingsStore);
                syncScreenshotLocalSaveEntries();
                return screenshotLocalSaveState;
            })
            .catch(() => screenshotLocalSaveState);
    }
    // 非 page provider（如独立设置窗 / desktop provider）严格 fail-closed，不绕过 store 发 GET。
    if (typeof window !== 'undefined' && window.NekoSettingsStore) {
        return Promise.resolve(screenshotLocalSaveState);
    }
    if (typeof fetch !== 'function') {
        return Promise.resolve(screenshotLocalSaveState);
    }
    if (screenshotLocalSaveState.saving) {
        screenshotLocalSaveState.pendingRefreshAfterSave = true;
        return Promise.resolve(screenshotLocalSaveState);
    }
    const force = !!(options && options.force === true);
    if (!force && screenshotLocalSaveState.refreshPromise) {
        return screenshotLocalSaveState.refreshPromise;
    }

    const seqAtStart = screenshotLocalSaveState.mutationSeq;
    const reqSeq = ++screenshotLocalSaveState.refreshSeq;
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const timer = controller
        ? setTimeout(() => { controller.abort(); }, SCREENSHOT_LOCAL_SAVE_TIMEOUT_MS)
        : null;

    const inFlight = fetch('/api/screenshot/available', {
        credentials: 'same-origin',
        cache: 'no-store',
        signal: controller ? controller.signal : undefined
    })
        .then((response) => {
            if (!response || !response.ok) return null;
            return response.json().catch(() => null);
        })
        .then((parsed) => {
            if (!parsed || typeof parsed !== 'object') return screenshotLocalSaveState;
            if (
                screenshotLocalSaveState.saving
                || screenshotLocalSaveState.mutationSeq !== seqAtStart
                || screenshotLocalSaveState.refreshSeq !== reqSeq
            ) {
                return screenshotLocalSaveState;
            }
            screenshotLocalSaveState.available = parsed.available === true;
            screenshotLocalSaveState.enabled = screenshotLocalSaveState.available && parsed.enabled === true;
            screenshotLocalSaveState.hydrated = true;
            syncScreenshotLocalSaveEntries();
            return screenshotLocalSaveState;
        })
        .catch(() => screenshotLocalSaveState)
        .finally(() => {
            if (timer) clearTimeout(timer);
            if (screenshotLocalSaveState.refreshPromise === inFlight) {
                screenshotLocalSaveState.refreshPromise = null;
            }
        });

    screenshotLocalSaveState.refreshPromise = inFlight;
    return inFlight;
}

function showScreenshotLocalSaveUpdateFailedToast() {
    if (typeof window === 'undefined' || typeof window.showStatusToast !== 'function') return;
    const fallback = '保存截图到本地设置更新失败，请稍后重试';
    const message = typeof window.t === 'function'
        ? window.t('settings.toggles.screenshotLocalSaveFailed', fallback)
        : fallback;
    window.showStatusToast(message, 3000);
}

function updateScreenshotLocalSaveSetting(nextEnabled) {
    const settingsStore = getPageSettingsStoreForPopup();
    if (settingsStore && typeof settingsStore.set === 'function') {
        ensurePopupScreenshotStoreSubscription(settingsStore);
        syncScreenshotLocalSaveStateFromStore(settingsStore);
        if (screenshotLocalSaveState.saving || !screenshotLocalSaveState.available) {
            syncScreenshotLocalSaveEntries();
            return Promise.resolve(false);
        }
        const targetEnabled = nextEnabled === true;
        screenshotLocalSaveState.pendingRefreshAfterSave = false;
        screenshotLocalSaveState.saving = true;
        screenshotLocalSaveState.enabled = targetEnabled;
        syncScreenshotLocalSaveEntries();
        return Promise.resolve(settingsStore.set('screenshotLocalSave', targetEnabled))
            .then((result) => {
                syncScreenshotLocalSaveStateFromStore(settingsStore);
                if (result && result.ok === true) {
                    return true;
                }
                if (!result || result.stale !== true) {
                    showScreenshotLocalSaveUpdateFailedToast();
                }
                return false;
            })
            .catch(() => {
                syncScreenshotLocalSaveStateFromStore(settingsStore);
                showScreenshotLocalSaveUpdateFailedToast();
                return false;
            })
            .finally(() => {
                const shouldRefresh = screenshotLocalSaveState.pendingRefreshAfterSave === true;
                screenshotLocalSaveState.pendingRefreshAfterSave = false;
                syncScreenshotLocalSaveStateFromStore(settingsStore);
                screenshotLocalSaveState.saving = false;
                syncScreenshotLocalSaveEntries();
                if (shouldRefresh) {
                    void refreshScreenshotLocalSaveToggles({ force: true });
                }
            });
    }
    if (typeof fetch !== 'function' || screenshotLocalSaveState.saving || !screenshotLocalSaveState.available) {
        syncScreenshotLocalSaveEntries();
        return Promise.resolve(false);
    }

    const targetEnabled = nextEnabled === true;
    const previousEnabled = screenshotLocalSaveState.enabled;
    screenshotLocalSaveState.mutationSeq += 1;
    screenshotLocalSaveState.pendingRefreshAfterSave = false;
    screenshotLocalSaveState.saving = true;
    screenshotLocalSaveState.enabled = targetEnabled;
    syncScreenshotLocalSaveEntries();

    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const timer = controller
        ? setTimeout(() => { controller.abort(); }, SCREENSHOT_LOCAL_SAVE_TIMEOUT_MS)
        : null;

    return fetch('/api/screenshot/settings', {
        method: 'POST',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: targetEnabled }),
        signal: controller ? controller.signal : undefined
    })
        .then((response) => {
            return response.json()
                .catch(() => null)
                .then((parsed) => ({ response, parsed }));
        })
        .then(({ response, parsed }) => {
            if (response && response.ok && parsed && parsed.success === true) {
                screenshotLocalSaveState.available = true;
                screenshotLocalSaveState.enabled = typeof parsed.enabled === 'boolean'
                    ? parsed.enabled
                    : targetEnabled;
                screenshotLocalSaveState.hydrated = true;
                notifyScreenshotLocalSaveChanged(screenshotLocalSaveState.enabled);
                return true;
            }
            screenshotLocalSaveState.enabled = previousEnabled;
            if (response && response.status === 403 && parsed && parsed.error === 'local_access_required') {
                screenshotLocalSaveState.available = false;
            }
            showScreenshotLocalSaveUpdateFailedToast();
            return false;
        })
        .catch(() => {
            screenshotLocalSaveState.enabled = previousEnabled;
            showScreenshotLocalSaveUpdateFailedToast();
            return false;
        })
        .finally(() => {
            if (timer) clearTimeout(timer);
            const shouldRefresh = screenshotLocalSaveState.pendingRefreshAfterSave === true;
            screenshotLocalSaveState.pendingRefreshAfterSave = false;
            screenshotLocalSaveState.saving = false;
            syncScreenshotLocalSaveEntries();
            if (shouldRefresh) {
                void refreshScreenshotLocalSaveToggles({ force: true });
            }
        });
}

if (typeof window !== 'undefined') {
    window.nekoScreenshotLocalSaveSettings = Object.freeze({
        ENTRY_ATTR: SCREENSHOT_LOCAL_SAVE_ENTRY_ATTR,
        STORAGE_SYNC_KEY: SCREENSHOT_LOCAL_SAVE_STORAGE_SYNC_KEY,
        refresh: refreshScreenshotLocalSaveToggles,
        setEnabled: updateScreenshotLocalSaveSetting,
        getState: () => ({
            available: screenshotLocalSaveState.available,
            enabled: screenshotLocalSaveState.enabled,
            hydrated: screenshotLocalSaveState.hydrated,
            saving: screenshotLocalSaveState.saving
        })
    });
    if (typeof window.addEventListener === 'function') {
        window.addEventListener('neko-avatar-popup-opening', (event) => {
            const detail = event && event.detail;
            if (detail && detail.buttonId === 'settings' && getScreenshotLocalSaveEntries().length > 0) {
                const settingsStore = getPageSettingsStoreForPopup();
                if (settingsStore) {
                    ensurePopupScreenshotStoreSubscription(settingsStore);
                    syncScreenshotLocalSaveStateFromStore(settingsStore);
                }
                syncScreenshotLocalSaveEntries();
                void refreshScreenshotLocalSaveToggles({ force: true });
            }
        });
        window.addEventListener('storage', (event) => {
            if (!event || event.key !== SCREENSHOT_LOCAL_SAVE_STORAGE_SYNC_KEY) {
                return;
            }
            const settingsStore = getPageSettingsStoreForPopup();
            if (settingsStore) {
                // 若本窗口存在在途写入（无论来自声明式勾选格、旧开关或外部 store.set，也无论设置窗此刻是否仍打开），
                // app-settings-store.js 会跳过本次 storage 探测；此处登记待对账标记，待在途写入落定
                // （特别是 HTTP 500 回滚）后补发唯一一次 /api/screenshot/available 刷新。
                const isPendingSave = screenshotLocalSaveState.saving
                    || (typeof settingsStore.isPending === 'function' && settingsStore.isPending('screenshotLocalSave') === true);
                if (isPendingSave) {
                    ensurePopupScreenshotStoreSubscription(settingsStore);
                    screenshotLocalSaveState.pendingRefreshAfterSave = true;
                } else if (getScreenshotLocalSaveEntries().length > 0) {
                    ensurePopupScreenshotStoreSubscription(settingsStore);
                }
                return;
            }
            // 非 page provider（如独立设置窗 / desktop provider）严格 fail-closed，不绕过 store 发 GET。
            if (typeof window !== 'undefined' && window.NekoSettingsStore) {
                return;
            }
            if (getScreenshotLocalSaveEntries().length === 0) {
                return;
            }
            void refreshScreenshotLocalSaveToggles({ force: true });
        });
        window.addEventListener('neko-screenshot-local-save-changed', (event) => {
            if (emittingScreenshotLocalSaveEvent) return;
            const detail = event && event.detail;
            if (!detail || typeof detail.enabled !== 'boolean') return;
            const anyStore = typeof window !== 'undefined' ? window.NekoSettingsStore : null;
            if (anyStore) {
                // 非 page provider（如独立设置窗 / desktop provider）严格 fail-closed，绝不凭跨源事件误标 available=true。
                const pageStore = getPageSettingsStoreForPopup();
                if (!pageStore) return;
                syncScreenshotLocalSaveStateFromStore(pageStore);
                syncScreenshotLocalSaveEntries();
                return;
            }
            screenshotLocalSaveState.available = true;
            screenshotLocalSaveState.enabled = detail.enabled === true;
            screenshotLocalSaveState.hydrated = true;
            syncScreenshotLocalSaveEntries();
        });
    }
}

function clearAvatarSidePanelHoverState(panel) {
    if (!panel) return;
    if (panel._collapseTimeout) { clearTimeout(panel._collapseTimeout); panel._collapseTimeout = null; }
    if (panel._hoverCollapseTimer) { clearTimeout(panel._hoverCollapseTimer); panel._hoverCollapseTimer = null; }
    if (panel._visibilitySettledTimer) { clearTimeout(panel._visibilitySettledTimer); panel._visibilitySettledTimer = null; }
    if (typeof panel._stopHoverPointerTracking === 'function') panel._stopHoverPointerTracking();
}

function applyAvatarSidePanelTransform(panel, motion = 'none') {
    if (window.AvatarPopupUI && typeof window.AvatarPopupUI.applySidePanelTransform === 'function') {
        window.AvatarPopupUI.applySidePanelTransform(panel, motion);
        return;
    }
    panel.style.transform = motion && motion !== 'none' ? motion : 'none';
}

function getAvatarSidePanelExitMotion(panel) {
    if (panel && panel.dataset && panel.dataset.placement === 'above') return 'translateY(6px)';
    if (panel && panel.dataset && panel.dataset.placement === 'compact') return 'none';
    if (panel && panel.dataset && panel.dataset.goDown === 'true') return 'translateY(-6px)';
    return panel && panel.dataset && panel.dataset.goLeft === 'true'
        ? 'translateX(6px)'
        : 'translateX(-6px)';
}

if (typeof window !== 'undefined') {
    window.clearAvatarSidePanelHoverState = clearAvatarSidePanelHoverState;
}

/**
 * 注入指定前缀的 CSS 样式
 */
function injectPopupStyles(prefix) {
    const styleId = `${prefix}-popup-styles`;
    if (document.getElementById(styleId)) return;

    const style = document.createElement('style');
    style.id = styleId;

    const commonCss = `
        .${prefix}-popup {
            position: absolute;
            left: 100%;
            top: 0;
            margin-left: 8px;
            z-index: 100001;
            background: var(--neko-popup-bg, rgba(255, 255, 255, 0.65));
            backdrop-filter: saturate(180%) blur(20px);
            border: var(--neko-popup-border, 1px solid rgba(255, 255, 255, 0.18));
            border-radius: 8px;
            padding: 8px;
            box-shadow: var(--neko-popup-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 8px 16px rgba(0,0,0,0.08), 0 16px 32px rgba(0,0,0,0.04));
            display: none;
            flex-direction: column;
            gap: 6px;
            min-width: 180px;
            max-height: 200px;
            overflow-y: auto;
            pointer-events: auto; /* Declarative baseline: body.neko-model-dragging and [data-neko-pe-blocked="true"] override via !important */
            opacity: 0;
            transform: translateX(-10px);
            transition: opacity 0.2s cubic-bezier(0.1, 0.9, 0.2, 1), transform 0.2s cubic-bezier(0.1, 0.9, 0.2, 1);
            -webkit-user-select: none;
            -moz-user-select: none;
            -ms-user-select: none;
            user-select: none;
        }
        .${prefix}-popup.is-positioning {
            pointer-events: none !important;
        }
        /* 移动端宽度兜底：弹窗自然宽度超窄屏时贴边收敛（Electron Pet 小窗同受益，无副作用） */
        @media (max-width: 768px) {
            .${prefix}-popup {
                max-width: calc(100vw - 32px);
            }
        }
        .${prefix}-popup.${prefix}-popup-settings {
            max-height: 70vh;
        }
        .${prefix}-popup.${prefix}-popup-agent {
            max-height: calc(100vh - 120px);
            overflow-y: auto;
        }
        .${prefix}-popup.visible {
            display: flex;
            opacity: 1;
            transform: translateX(0);
        }
        /* 弹窗滚动条 - 透明背景 */
        .${prefix}-popup::-webkit-scrollbar {
            width: 6px;
        }
        .${prefix}-popup::-webkit-scrollbar-track {
            background: transparent;
        }
        .${prefix}-popup::-webkit-scrollbar-thumb {
            background: rgba(128, 128, 128, 0.6);
            border-radius: 3px;
        }
        .${prefix}-popup::-webkit-scrollbar-thumb:hover {
            background: rgba(128, 128, 128, 0.8);
        }
        .${prefix}-popup-item {
            display: flex;
            align-items: center;
            gap: 8px;
            padding: 6px 8px;
            cursor: pointer;
            border-radius: 6px;
            transition: background 0.2s ease;
            font-size: 13px;
            white-space: nowrap;
            -webkit-user-select: none;
            -moz-user-select: none;
            -ms-user-select: none;
            user-select: none;
        }
        .${prefix}-popup-item:hover {
            background: rgba(68, 183, 254, 0.08);
        }
        .${prefix}-popup-item.selected {
            background: rgba(68, 183, 254, 0.1);
        }
        .${prefix}-toggle-item {
            display: flex;
            align-items: center;
            gap: 8px;
            padding: 6px 8px;
            cursor: pointer;
            border-radius: 6px;
            transition: background 0.2s ease, opacity 0.2s ease;
            font-size: 13px;
            white-space: nowrap;
            -webkit-user-select: none;
            -moz-user-select: none;
            -ms-user-select: none;
            user-select: none;
        }
        .${prefix}-toggle-item:focus-within {
            outline: 2px solid var(--neko-popup-accent, #44b7fe);
            outline-offset: 2px;
        }
        .${prefix}-toggle-item[aria-disabled="true"] {
            opacity: 0.5;
            cursor: default;
        }
        .${prefix}-toggle-indicator {
            width: 20px;
            height: 20px;
            border-radius: 50%;
            border: 2px solid var(--neko-popup-indicator-border, #ccc);
            background-color: transparent;
            cursor: pointer;
            flex-shrink: 0;
            transition: all 0.2s ease;
            position: relative;
            display: flex;
            align-items: center;
            justify-content: center;
        }
        .${prefix}-toggle-indicator[aria-checked="true"] {
            background-color: var(--neko-popup-accent, #44b7fe);
            border-color: var(--neko-popup-accent, #44b7fe);
        }
        .${prefix}-toggle-checkmark {
            color: #fff;
            font-size: 13px;
            font-weight: bold;
            line-height: 1;
            opacity: 0;
            transition: opacity 0.2s ease;
            pointer-events: none;
            user-select: none;
        }
        .${prefix}-toggle-indicator[aria-checked="true"] .${prefix}-toggle-checkmark {
            opacity: 1;
        }
        .${prefix}-toggle-item.${prefix}-toggle-item-slider {
            gap: 12px;
        }
        .${prefix}-toggle-item-slider .${prefix}-toggle-label {
            flex: 1 1 auto;
            min-width: 0;
        }
        .${prefix}-toggle-indicator.${prefix}-toggle-slider {
            box-sizing: border-box;
            width: 36px;
            min-width: 36px;
            height: 20px;
            border-width: 1px;
            border-radius: 999px;
            background-color: var(--neko-popup-accent-bg, rgba(42, 123, 196, 0.05));
            overflow: visible;
            transition: background-color 0.2s ease, border-color 0.2s ease;
        }
        .${prefix}-toggle-slider .${prefix}-toggle-thumb {
            position: absolute;
            top: 1px;
            left: 1px;
            width: 16px;
            height: 16px;
            border-radius: 50%;
            background: #fff;
            box-shadow: 0 1px 3px rgba(15, 23, 42, 0.24);
            opacity: 1;
            transform: translateX(0);
            transition: transform 0.2s ease, box-shadow 0.2s ease;
        }
        .${prefix}-toggle-slider[aria-checked="true"] .${prefix}-toggle-thumb {
            transform: translateX(16px);
        }
        .${prefix}-toggle-label {
            cursor: pointer;
            user-select: none;
            font-size: 13px;
            color: var(--neko-popup-text, #333);
        }
        .${prefix}-toggle-item:hover:not([aria-disabled="true"]) {
            background: var(--neko-popup-hover, rgba(68, 183, 254, 0.1));
        }
        .${prefix}-toggle-item.${prefix}-toggle-item-static:hover:not([aria-disabled="true"]) {
            background: var(--neko-popup-hover, rgba(68, 183, 254, 0.1)) !important;
        }
        .${prefix}-toggle-item.${prefix}-toggle-item-static .${prefix}-toggle-indicator[aria-checked="true"] {
            background-color: var(--neko-popup-accent, #44b7fe);
            border-color: var(--neko-popup-accent, #44b7fe);
        }
        .${prefix}-settings-menu-item {
            display: flex;
            align-items: center;
            gap: 8px;
            padding: 8px 12px;
            cursor: pointer;
            border-radius: 6px;
            transition: background 0.2s ease;
            font-size: 13px;
            white-space: nowrap;
            color: var(--neko-popup-text, #333);
            pointer-events: auto;
            position: relative;
            z-index: 100002;
            -webkit-user-select: none;
            -moz-user-select: none;
            -ms-user-select: none;
            user-select: none;
        }
        .${prefix}-settings-menu-item:hover {
            background: var(--neko-popup-hover, rgba(68, 183, 254, 0.1));
        }
        .${prefix}-settings-separator {
            height: 1px;
            background: var(--neko-popup-separator, rgba(0, 0, 0, 0.1));
            margin: 4px 0;
        }
        .${prefix}-agent-status {
            font-size: 12px;
            color: var(--neko-popup-accent, #2a7bc4);
            padding: 6px 8px;
            border-radius: 4px;
            background: var(--neko-popup-accent-bg, rgba(42, 123, 196, 0.05));
            margin-bottom: 8px;
            min-height: 20px;
            text-align: center;
        }
        /* 间隔输入框：隐藏 number 自带的上下步进按钮，避免遮挡数字 */
        .${prefix}-interval-input::-webkit-inner-spin-button,
        .${prefix}-interval-input::-webkit-outer-spin-button {
            -webkit-appearance: none;
            margin: 0;
        }
        .${prefix}-interval-input {
            -moz-appearance: textfield;
            appearance: textfield;
        }
        /* 间隔输入框：抑制获得焦点时浏览器自带的粗边框/外圈；焦点态下划线用
           强调色，给键盘用户可见的焦点指示（常态保持灰色细下划线） */
        .${prefix}-interval-input:focus,
        .${prefix}-interval-input:focus-visible {
            outline: none !important;
            box-shadow: none !important;
            border: none !important;
            border-bottom: 1px solid var(--neko-popup-accent, #44b7fe) !important;
        }
        /* 拖动模型期间禁用弹窗和侧面板及其所有子元素的 pointer-events */
        body.neko-model-dragging .${prefix}-popup,
        body.neko-model-dragging .${prefix}-popup *,
        body.neko-model-dragging [data-neko-sidepanel],
        body.neko-model-dragging [data-neko-sidepanel] * {
            pointer-events: none !important;
        }
    `;

    // VRM 额外的 CSS 变量
    const vrmCss = prefix === 'vrm' ? `
        :root {
            --neko-popup-selected-bg: rgba(68, 183, 254, 0.1);
            --neko-popup-selected-hover: rgba(68, 183, 254, 0.15);
            --neko-popup-hover-subtle: rgba(68, 183, 254, 0.08);
        }
    ` : '';

    style.textContent = vrmCss + commonCss;
    document.head.appendChild(style);
}

/**
 * 创建弹出框（按 buttonId 区分类型）
 */
function createPopup(manager, prefix, buttonId) {
    // 幂等守卫：同 ID 弹窗已存在时直接复用，避免销毁按钮闭包引用的原节点及其侧面板
    const existingPopup = document.getElementById(`${prefix}-popup-${buttonId}`);
    if (existingPopup) {
        return existingPopup;
    }

    const popup = document.createElement('div');
    popup.id = `${prefix}-popup-${buttonId}`;
    popup.className = `${prefix}-popup`;

    // 【维护注意】拖动模型期间必须跳过 stopPropagation，
    //  否则 pointerup/mouseup 无法冒泡到 window/document 的 drag-end handler，
    //  导致拖动状态永远无法结束（「粘手」bug）。
    const stopEventPropagation = (e) => {
        if (document.body.classList.contains('neko-model-dragging')) return;
        e.stopPropagation();
    };
    ['pointerdown', 'pointermove', 'pointerup', 'mousedown', 'mousemove', 'mouseup', 'touchstart', 'touchmove', 'touchend'].forEach(evt => {
        popup.addEventListener(evt, stopEventPropagation, true);
    });
    popup.addEventListener('click', stopEventPropagation);

    if (buttonId === 'mic') {
        popup.setAttribute('data-legacy-id', `${prefix}-mic-popup`);
        // The audio renderer owns the voice menu's width, including callers
        // that create the popup without this shared factory.
        popup.style.maxHeight = '420px';
        popup.style.flexDirection = 'row';
        popup.style.gap = '0';
        popup.style.overflowY = 'hidden';
    } else if (buttonId === 'screen') {
        popup.style.width = '360px';
        popup.style.maxHeight = '400px';
        popup.style.overflowX = 'hidden';
        popup.style.overflowY = 'auto';
    } else if (buttonId === 'agent') {
        popup.classList.add(`${prefix}-popup-agent`);
        popup.style.gap = '0';
        popup.style.cursor = 'pointer';
        window.AgentHUD._createAgentPopupContent.call(manager, popup);
    } else if (buttonId === 'settings') {
        popup.classList.add(`${prefix}-popup-settings`);
        popup.style.gap = '0';
        popup.style.cursor = 'pointer';
        manager._createSettingsPopupContent(popup);
    }

    return popup;
}

/**
 * 最终化弹窗关闭状态
 */
function finalizePopupClosedState(popup) {
    if (!popup) return;
    popup.style.left = '';
    popup.style.right = '';
    popup.style.top = '';
    popup.style.transform = '';
    popup.style.opacity = '';
    popup.style.marginLeft = '';
    popup.style.marginRight = '';
    popup.style.display = 'none';
    delete popup.dataset.opensLeft;
    popup._hideTimeoutId = null;
}

/**
 * 创建设置弹窗内容（通用）
 */
// 设置弹窗用哪一套：'quick' 新的快捷面板，'legacy' 原来的多级菜单。
// 新手教程（第三、四天那几幕）还在找、还在操作原来的侧面板（character-settings、animation-settings、
// 间隔那几个），教程进行中照旧用原来那一套，等教程改到新界面再拿掉这条路
function settingsPopupLayout() {
    if (window.isInTutorial === true) return 'legacy';
    return window.NekoAvatarMenu && typeof window.NekoAvatarMenu.buildQuickPanel === 'function' ? 'quick' : 'legacy';
}

// 弹窗是页面加载时建好的，教程可能晚于那时才开始（结束也一样）：每次打开前看一眼，套数不对就整个重建。
// 原来那一套的侧面板挂在 body 上，按归属一并拆掉
function isSettingsPopupLayoutStale(popup) {
    return !!popup && !!popup.dataset.nekoSettingsLayout
        && popup.dataset.nekoSettingsLayout !== settingsPopupLayout();
}

function syncSettingsPopupLayout(manager, prefix, popup) {
    if (!isSettingsPopupLayoutStale(popup)) return;
    if (popup.id) {
        document.querySelectorAll(`[data-neko-sidepanel-owner="${popup.id}"]`).forEach((panel) => {
            if (window.AvatarPopupUI && typeof window.AvatarPopupUI.unregisterSidePanel === 'function') {
                window.AvatarPopupUI.unregisterSidePanel(panel);
            }
            panel.remove();
        });
    }
    while (popup.firstChild) popup.removeChild(popup.firstChild);
    createSettingsPopupContent(manager, prefix, popup);
}

function createSettingsPopupContent(manager, prefix, popup) {
    // 首页用新的快捷面板（static/avatar/avatar-ui-menu.js）：喵能力、三行常用设置加一组磁贴，其余设置在「设置」窗口里。
    // 没加载那个模块的页面、以及新手教程进行中，仍走下面原来的多级菜单（见 settingsPopupLayout）。
    const layout = settingsPopupLayout();
    popup.dataset.nekoSettingsLayout = layout;
    if (layout === 'quick') {
        window.NekoAvatarMenu.buildQuickPanel(manager, prefix, popup);
        return;
    }

    // 1. 对话设置按钮
    const chatSettingsBtn = manager._createSettingsMenuButton({
        label: window.t ? window.t('settings.toggles.chatSettings') : '对话设置',
        labelKey: 'settings.toggles.chatSettings'
    });
    popup.appendChild(chatSettingsBtn);

    const chatSidePanel = manager._createChatSettingsSidePanel(popup);
    chatSidePanel._anchorElement = chatSettingsBtn;
    chatSidePanel._popupElement = popup;
    manager._attachSidePanelHover(chatSettingsBtn, chatSidePanel);

    // 2. 动画设置按钮
    const animSettingsBtn = manager._createSettingsMenuButton({
        label: window.t ? window.t('settings.toggles.animationSettings') : '动画设置',
        labelKey: 'settings.toggles.animationSettings'
    });
    popup.appendChild(animSettingsBtn);

    const animSidePanel = manager._createAnimationSettingsSidePanel();
    animSidePanel._anchorElement = animSettingsBtn;
    animSidePanel._popupElement = popup;
    manager._attachSidePanelHover(animSettingsBtn, animSidePanel);

    // 2.5 猫咪设置（自动变猫 / 重力猫猫 / 猫猫音效）：浏览器部署的独立入口，
    // 与桌面壳聚合设置页「通用 → 猫咪」分组共用状态层
    const catSettingsBtn = manager._createSettingsMenuButton({
        label: window.t ? window.t('settings.toggles.catSettings') : '猫咪设置',
        labelKey: 'settings.toggles.catSettings'
    });
    popup.appendChild(catSettingsBtn);

    const catSidePanel = manager._createCatSettingsSidePanel(popup);
    catSidePanel._anchorElement = catSettingsBtn;
    catSidePanel._popupElement = popup;
    manager._attachSidePanelHover(catSettingsBtn, catSidePanel);

    // 3. 角色设置按钮已移至分隔线下方（在 _createSettingsMenuItems 中创建）

    // 4. 串门、主动搭话和自主视觉：三个滑块连续排列。
    // 串门整行同时仍是二级设置面板的悬停入口；发布总闸开启后才显示。
    const visitSettingsToggle = manager._createSettingsToggleItem({
        id: 'visit-enabled',
        label: window.t ? window.t('visit.settings.groupTitle') : '串门',
        labelKey: 'visit.settings.groupTitle',
        tooltipKey: 'visit.settings.enabledTooltip',
        storageKey: 'visitEnabled',
        controlStyle: 'slider'
    });
    visitSettingsToggle.style.display = 'none';
    visitSettingsToggle.setAttribute('data-neko-visit-settings-entry', '');
    popup.appendChild(visitSettingsToggle);

    const visitSidePanel = manager._createVisitSettingsSidePanel(popup);
    visitSidePanel._anchorElement = visitSettingsToggle;
    visitSidePanel._popupElement = popup;
    manager._attachSidePanelHover(visitSettingsToggle, visitSidePanel);
    if (window.nekoVisitSettings && typeof window.nekoVisitSettings.revealEntries === 'function') {
        void window.nekoVisitSettings.revealEntries();
    }

    const settingsToggles = [
        { id: 'proactive-chat', label: window.t ? window.t('settings.toggles.proactiveChat') : '主动搭话', labelKey: 'settings.toggles.proactiveChat', storageKey: 'proactiveChatEnabled', hasInterval: true, intervalKey: 'proactiveChatInterval', defaultInterval: getAvatarPopupDefaultInterval('DEFAULT_PROACTIVE_CHAT_INTERVAL', AVATAR_POPUP_FALLBACK_PROACTIVE_CHAT_INTERVAL), controlStyle: 'slider' },
        { id: 'proactive-vision', label: window.t ? window.t('settings.toggles.proactiveVision') : '隐私模式', labelKey: 'settings.toggles.proactiveVision', tooltipKey: 'settings.toggles.proactiveVisionTooltip', storageKey: 'proactiveVisionEnabled', hasInterval: true, intervalKey: 'proactiveVisionInterval', defaultInterval: getAvatarPopupDefaultInterval('DEFAULT_PROACTIVE_VISION_INTERVAL', AVATAR_POPUP_FALLBACK_PROACTIVE_VISION_INTERVAL), inverted: true, controlStyle: 'slider' },
        { id: 'capture-self-ui-mask', label: window.t ? window.t('settings.toggles.captureSelfUiMask') : '截图遮住聊天记录', labelKey: 'settings.toggles.captureSelfUiMask', tooltipKey: 'settings.toggles.captureSelfUiMaskTooltip', storageKey: 'captureSelfUiMaskEnabled', controlStyle: 'slider' },
        { id: 'screenshot-local-save', label: window.t ? window.t('settings.toggles.screenshotLocalSave') : '保存截图到本地', labelKey: 'settings.toggles.screenshotLocalSave', tooltipKey: 'settings.toggles.screenshotLocalSaveTooltip', controlStyle: 'slider' }
    ];

    settingsToggles.forEach(toggle => {
        const toggleItem = manager._createSettingsToggleItem(toggle);
        if (toggle.id === 'screenshot-local-save') {
            toggleItem.setAttribute(SCREENSHOT_LOCAL_SAVE_ENTRY_ATTR, '');
            syncScreenshotLocalSaveEntry(toggleItem);
            void refreshScreenshotLocalSaveToggles();
        }
        popup.appendChild(toggleItem);

        if (toggle.hasInterval) {
            const sidePanel = manager._createIntervalControl(toggle);
            sidePanel._anchorElement = toggleItem;
            sidePanel._popupElement = popup;

            if (toggle.id === 'proactive-chat') {
                const AUTH_I18N_KEY = 'settings.menu.mediaCredentials';
                const AUTH_FALLBACK_LABEL = '配置媒体凭证';
                const authLink = document.createElement('div');
                Object.assign(authLink.style, {
                    display: 'flex', alignItems: 'center', gap: '4px',
                    padding: '6px 10px', marginLeft: '0', fontSize: '12px',
                    color: 'var(--neko-popup-text, #333)', cursor: 'pointer',
                    borderRadius: '6px', transition: 'background 0.2s ease', width: '100%', boxSizing: 'border-box'
                });

                const authIcon = document.createElement('img');
                authIcon.src = '/static/icons/cookies_icon.png';
                authIcon.alt = '';
                Object.assign(authIcon.style, { width: '16px', height: '16px', objectFit: 'contain', flexShrink: '0' });
                authLink.appendChild(authIcon);

                const authLabel = document.createElement('span');
                authLabel.textContent = window.t ? window.t(AUTH_I18N_KEY) : AUTH_FALLBACK_LABEL;
                authLabel.setAttribute('data-i18n', AUTH_I18N_KEY);
                Object.assign(authLabel.style, { fontSize: '12px', userSelect: 'none' });
                authLink.appendChild(authLabel);

                authLink.addEventListener('mouseenter', () => { authLink.style.background = 'var(--neko-popup-hover, rgba(68,183,254,0.1))'; });
                authLink.addEventListener('mouseleave', () => { authLink.style.background = 'transparent'; });
                let isOpening = false;
                authLink.addEventListener('click', (e) => {
                    e.stopPropagation();
                    if (isOpening) return;
                    isOpening = true;
                    if (typeof window.openOrFocusWindow === 'function') {
                        window.openOrFocusWindow('/api/auth/page', 'neko_auth-page');
                    } else {
                        window.open('/api/auth/page', 'neko_auth-page');
                    }
                    setTimeout(() => { isOpening = false; }, 500);
                });
                sidePanel.appendChild(authLink);
            }

            manager._attachSidePanelHover(toggleItem, sidePanel);
        }
    });

    // 6. 桌面端添加导航菜单
    if (!window.isMobileWidth || !window.isMobileWidth()) {
        const separator = document.createElement('div');
        separator.className = `${prefix}-settings-separator`;
        popup.appendChild(separator);

        manager._createSettingsMenuItems(popup);
    }
}

/**
 * 将菜单锚点 ID 标准化：trim、小写、去非法字符，再拼 ${prefix}-menu-${id}。
 */
function createMenuAnchorId(prefix, rawId) {
    if (!rawId) return '';
    var sanitized = String(rawId)
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9_-]/g, '-')
        .replace(/-+/g, '-')
        .replace(/^[-]+|[-]+$/g, '');
    return sanitized ? `${prefix}-menu-${sanitized}` : '';
}

function markAvatarPopupActionElement(el, type) {
    if (!el || typeof el.setAttribute !== 'function') return el;
    el.setAttribute('data-neko-avatar-popup-action', type || 'menu');
    return el;
}

function setAvatarPopupActionDebugMetadata(el, item, source) {
    if (!el || !item || typeof el.setAttribute !== 'function') return el;
    try {
        if (item.id) el.setAttribute('data-neko-avatar-popup-item-id', String(item.id));
        if (item.action) el.setAttribute('data-neko-avatar-popup-item-action', String(item.action));
        if (item.url || item.urlBase) el.setAttribute('data-neko-avatar-popup-url', String(item.url || item.urlBase));
        if (source) el.setAttribute('data-neko-avatar-popup-source', String(source));
    } catch (_) {}
    return el;
}

function dispatchAvatarPopupLifecycleEvent(eventName, buttonId, popup, prefix) {
    if (!eventName || typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
    try {
        window.dispatchEvent(new CustomEvent(eventName, {
            detail: {
                buttonId: buttonId || '',
                popupId: popup && popup.id ? popup.id : '',
                prefix: prefix || ''
            }
        }));
    } catch (_) {}
    dispatchAvatarOverlayVisibilityChanged(prefix);
}

function setAvatarPopupPointerBlocked(element, reason, blocked, options) {
    if (!element) return;
    if (window.NekoPointerGate && typeof window.NekoPointerGate.setElementBlocked === 'function') {
        window.NekoPointerGate.setElementBlocked(element, reason, blocked, options);
        return;
    }
    if (blocked) {
        if (typeof element.setAttribute === 'function') element.setAttribute('data-neko-pe-blocked', 'true');
        if (element.style) element.style.pointerEvents = 'none';
    } else {
        if (typeof element.removeAttribute === 'function') element.removeAttribute('data-neko-pe-blocked');
        if (element.style && typeof element.style.getPropertyValue === 'function' &&
            typeof element.style.removeProperty === 'function' &&
            element.style.getPropertyValue('pointer-events') === 'none') {
            element.style.removeProperty('pointer-events');
        }
    }
}

function dispatchAvatarOverlayVisibilityChanged(prefix) {
    if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
    const detail = { prefix: prefix || '' };
    try {
        window.dispatchEvent(new CustomEvent('neko-avatar-overlay-visibility-changed', { detail }));
    } catch (_) {}
    try {
        window.dispatchEvent(new CustomEvent('neko:popup-visibility-changed', { detail }));
    } catch (_) {}
}

function dispatchAvatarSidePanelVisibilityChanged(sidePanel) {
    const ownerId = sidePanel && typeof sidePanel.getAttribute === 'function'
        ? (sidePanel.getAttribute('data-neko-sidepanel-owner') || '')
        : '';
    const popupMarkerIndex = ownerId.indexOf('-popup-');
    const prefix = popupMarkerIndex > 0 ? ownerId.slice(0, popupMarkerIndex) : '';
    dispatchAvatarOverlayVisibilityChanged(prefix);
}

function scheduleAvatarSidePanelVisibilitySettled(sidePanel, visibilityRevision) {
    if (!sidePanel) return;
    if (sidePanel._visibilitySettledTimer) clearTimeout(sidePanel._visibilitySettledTimer);
    sidePanel._visibilitySettledTimer = setTimeout(() => {
        sidePanel._visibilitySettledTimer = null;
        if (sidePanel._visibilityRevision !== visibilityRevision) return;
        dispatchAvatarSidePanelVisibilityChanged(sidePanel);
    }, AVATAR_POPUP_ANIMATION_DURATION_MS);
}

function dispatchAvatarPopupNavigateEvent(item, finalUrl, windowName, source) {
    if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
    try {
        window.dispatchEvent(new CustomEvent('neko-avatar-popup-navigate', {
            detail: {
                itemId: item && item.id ? String(item.id) : '',
                action: item && item.action ? String(item.action) : '',
                url: finalUrl ? String(finalUrl) : '',
                windowName: windowName ? String(windowName) : '',
                source: source ? String(source) : ''
            }
        }));
    } catch (_) {}
}

/**
 * 创建设置菜单按钮
 */
function createSettingsMenuButton(manager, prefix, config) {
    const btn = document.createElement('div');
    btn.className = `${prefix}-settings-menu-item`;
    btn.tabIndex = 0;
    btn.setAttribute('role', 'button');
    markAvatarPopupActionElement(btn, 'settings-menu');
    setAvatarPopupActionDebugMetadata(btn, config, 'settings-button');
    var btnAnchorId = createMenuAnchorId(prefix, config && config.id);
    if (btnAnchorId) btn.id = btnAnchorId;
    Object.assign(btn.style, {
        justifyContent: 'space-between'
    });

    const leftWrapper = document.createElement('div');
    Object.assign(leftWrapper.style, {
        display: 'flex',
        alignItems: 'center',
        gap: '8px'
    });

    let iconImg = null;
    if (config.icon) {
        iconImg = document.createElement('img');
        iconImg.src = config.icon;
        iconImg.alt = config.label || '';
        Object.assign(iconImg.style, {
            width: '24px',
            height: '24px',
            objectFit: 'contain',
            flexShrink: '0'
        });
        leftWrapper.appendChild(iconImg);
    }

    const label = document.createElement('span');
    label.textContent = config.label;
    if (config.labelKey) label.setAttribute('data-i18n', config.labelKey);
    Object.assign(label.style, {
        userSelect: 'none',
        fontSize: '13px'
    });
    leftWrapper.appendChild(label);

    btn.appendChild(leftWrapper);

    const arrow = document.createElement('span');
    arrow.textContent = '›';
    Object.assign(arrow.style, {
        fontSize: '16px',
        color: 'var(--neko-popup-text-sub, #999)',
        lineHeight: '1',
        flexShrink: '0'
    });
    btn.appendChild(arrow);

    if (config.labelKey) {
        btn._updateLabelText = () => {
            if (window.t) {
                label.textContent = window.t(config.labelKey);
                if (iconImg) {
                    iconImg.alt = window.t(config.labelKey);
                }
            }
        };
    }

    btn.addEventListener('mouseenter', () => {
        btn.style.background = 'var(--neko-popup-hover, rgba(68,183,254,0.1))';
    });
    btn.addEventListener('mouseleave', () => {
        btn.style.background = 'transparent';
    });

    return btn;
}

/**
 * 创建对话设置侧边面板
 */
function createChatSettingsSidePanel(manager, prefix, popup) {
    const container = manager._createSidePanelContainer();
    container.setAttribute('data-neko-sidepanel-type', 'chat-settings');
    container.style.flexDirection = 'column';
    container.style.alignItems = 'stretch';
    container.style.gap = '0';
    container.style.width = '200px';
    container.style.minWidth = '0';
    container.style.padding = '4px 4px';

    const chatToggles = [
        { id: 'merge-messages', label: window.t ? window.t('settings.toggles.mergeMessages') : '合并消息', labelKey: 'settings.toggles.mergeMessages', alwaysTinted: true },
        { id: 'focus-mode', label: window.t ? window.t('settings.toggles.allowInterrupt') : '允许打断', labelKey: 'settings.toggles.allowInterrupt', storageKey: 'focusModeEnabled', inverted: true, alwaysTinted: true },
        { id: 'avatar-reaction-bubble', label: window.t ? window.t('settings.toggles.avatarReactionBubble') : '表情气泡', labelKey: 'settings.toggles.avatarReactionBubble', storageKey: 'avatarReactionBubbleEnabled', alwaysTinted: true },
        { id: 'focus-cognition', label: window.t ? window.t('settings.toggles.focusCognition') : '凝神模式', labelKey: 'settings.toggles.focusCognition', tooltipKey: 'settings.toggles.focusCognitionTooltip', storageKey: 'focusCognitionEnabled', alwaysTinted: true },
        { id: 'auto-memory-recall', label: window.t ? window.t('settings.toggles.autoMemoryRecall') : '自动想起记忆', labelKey: 'settings.toggles.autoMemoryRecall', tooltipKey: 'settings.toggles.autoMemoryRecallTooltip', storageKey: 'autoMemoryRecallEnabled', alwaysTinted: true },
        { id: 'slop-filter', label: window.t ? window.t('settings.toggles.slopFilter') : '自然表达', labelKey: 'settings.toggles.slopFilter', tooltipKey: 'settings.toggles.slopFilterTooltip', storageKey: 'slopFilterEnabled', alwaysTinted: true },
    ];

    chatToggles.forEach(toggle => {
        const toggleItem = manager._createSettingsToggleItem(toggle);
        container.appendChild(toggleItem);
        if (typeof toggleItem._nekoUpdateSettingsToggleStyle === 'function') {
            toggleItem._nekoUpdateSettingsToggleStyle();
        }
    });

    // 字数限制滑动条
    const textGuardContainer = manager._createTextGuardSlider();
    textGuardContainer.style.marginTop = '12px';
    container.appendChild(textGuardContainer);

    document.body.appendChild(container);
    return container;
}

/**
 * 创建串门设置侧边面板：出声开关 + 构图 / 档位 / 人设入口。
 * visitEnabled 已提升为主菜单的串门总开关；串门记忆开关是隐藏配置，不在这里出现（OD-09 v3）。
 */
function createVisitSettingsSidePanel(manager, prefix, popup) {
    const container = manager._createSidePanelContainer();
    container.setAttribute('data-neko-sidepanel-type', 'visit-settings');
    container.style.flexDirection = 'column';
    container.style.alignItems = 'stretch';
    container.style.gap = '0';
    container.style.width = '220px';
    container.style.minWidth = '0';
    container.style.padding = '4px 4px';

    const visitToggles = [
        { id: 'visit-voice', label: window.t ? window.t('visit.settings.voice') : '串门时出声', labelKey: 'visit.settings.voice', tooltipKey: 'visit.settings.voiceTooltip', storageKey: 'visitVoiceEnabled', alwaysTinted: true },
    ];

    visitToggles.forEach(toggle => {
        const toggleItem = manager._createSettingsToggleItem(toggle);
        container.appendChild(toggleItem);
        if (typeof toggleItem._nekoUpdateSettingsToggleStyle === 'function') {
            toggleItem._nekoUpdateSettingsToggleStyle();
        }
    });

    if (window.nekoVisitSettings && typeof window.nekoVisitSettings.appendPanelExtras === 'function') {
        window.nekoVisitSettings.appendPanelExtras(container, manager);
    }

    document.body.appendChild(container);
    return container;
}

/**
 * 创建猫咪设置侧边面板：自动变猫 / 重力猫猫 / 猫猫音效三个猫形态开关。
 * 状态层与桌面壳聚合设置页「通用 → 猫咪」分组共用同一组 localStorage 键，
 * 双入口互相同步；浏览器部署（无 N.E.K.O.-PC 桌面壳）以本面板为唯一入口。
 */
function createCatSettingsSidePanel(manager, prefix, popup) {
    const container = manager._createSidePanelContainer();
    container.setAttribute('data-neko-sidepanel-type', 'cat-settings');
    container.style.flexDirection = 'column';
    container.style.alignItems = 'stretch';
    container.style.gap = '0';
    container.style.width = '200px';
    container.style.minWidth = '0';
    container.style.padding = '4px 4px';

    const catToggles = [
        { id: 'auto-cat', label: window.t ? window.t('settings.toggles.autoCat') : '自动变猫', labelKey: 'settings.toggles.autoCat', tooltipKey: 'settings.toggles.autoCatTooltip', alwaysTinted: true },
        { id: 'gravity-cat', label: window.t ? window.t('settings.toggles.gravityCat') : '重力猫猫', labelKey: 'settings.toggles.gravityCat', tooltipKey: 'settings.toggles.gravityCatTooltip', alwaysTinted: true },
        { id: 'cat-audio', label: window.t ? window.t('settings.toggles.catAudio') : '猫猫音效', labelKey: 'settings.toggles.catAudio', tooltipKey: 'settings.toggles.catAudioTooltip', alwaysTinted: true },
    ];

    catToggles.forEach(toggle => {
        const toggleItem = manager._createSettingsToggleItem(toggle);
        container.appendChild(toggleItem);
        if (typeof toggleItem._nekoUpdateSettingsToggleStyle === 'function') {
            toggleItem._nekoUpdateSettingsToggleStyle();
        }
    });

    // Yarn ball weight slider: physics mass of the Playground yarn ball, grouped
    // with Gravity Cat. Applies live and persists through the playground state
    // layer (localStorage), so a missing value keeps the original default mass.
    const yarnMassHost = window.nekoIdleCat1Playground;
    let syncYarnMassDisplay = null;
    if (yarnMassHost && typeof yarnMassHost.getYarnMass === 'function'
        && typeof yarnMassHost.setYarnMass === 'function') {
        const yarnMassLabelText = window.t ? window.t('settings.toggles.yarnMass') : '毛线球重量';
        const yarnMassWrap = document.createElement('div');
        Object.assign(yarnMassWrap.style, {
            display: 'flex',
            flexDirection: 'column',
            gap: '4px',
            padding: '6px 10px 4px',
            userSelect: 'none',
            WebkitUserSelect: 'none'
        });

        const yarnMassLabelRow = document.createElement('div');
        Object.assign(yarnMassLabelRow.style, {
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: '8px'
        });

        const yarnMassLabel = document.createElement('span');
        yarnMassLabel.textContent = yarnMassLabelText;
        yarnMassLabel.setAttribute('data-i18n', 'settings.toggles.yarnMass');
        Object.assign(yarnMassLabel.style, {
            fontSize: '12px',
            color: 'var(--neko-popup-text, #333)',
            flexShrink: '0'
        });

        const yarnMassValue = document.createElement('span');
        Object.assign(yarnMassValue.style, {
            fontSize: '12px',
            color: 'var(--neko-popup-active, #2a7bc4)',
            fontWeight: '500',
            minWidth: '36px',
            textAlign: 'right'
        });

        yarnMassLabelRow.appendChild(yarnMassLabel);
        yarnMassLabelRow.appendChild(yarnMassValue);

        const yarnMassSlider = document.createElement('input');
        yarnMassSlider.type = 'range';
        // Keep in sync with _NEKO_IDLE_CAT1_YARN_MASS_SETTING_MIN/MAX in idle-playground.js.
        yarnMassSlider.min = '0.2';
        yarnMassSlider.max = '5';
        yarnMassSlider.step = '0.05';
        yarnMassSlider.id = `${prefix}-yarn-mass`;
        yarnMassSlider.setAttribute('aria-label', yarnMassLabelText);
        yarnMassSlider.setAttribute('data-i18n-aria', 'settings.toggles.yarnMass');
        Object.assign(yarnMassSlider.style, {
            width: '100%',
            margin: '0',
            cursor: 'pointer',
            accentColor: 'var(--neko-popup-accent, #44b7fe)'
        });

        syncYarnMassDisplay = () => {
            const current = Number(yarnMassHost.getYarnMass());
            yarnMassSlider.value = String(current);
            yarnMassValue.textContent = current.toFixed(2);
        };
        yarnMassSlider.addEventListener('input', () => {
            const next = Number(yarnMassHost.setYarnMass(Number.parseFloat(yarnMassSlider.value)));
            yarnMassValue.textContent = next.toFixed(2);
        });

        yarnMassWrap.appendChild(yarnMassLabelRow);
        yarnMassWrap.appendChild(yarnMassSlider);
        container.appendChild(yarnMassWrap);
        syncYarnMassDisplay();
        // Another window may change the weight while this panel is open; the
        // storage event only fires in the other windows, so re-read on it. The
        // listener drops itself once the slider has left the document.
        if (typeof window.addEventListener === 'function') {
            const onYarnMassStorage = (event) => {
                if (yarnMassSlider.isConnected === false) {
                    window.removeEventListener('storage', onYarnMassStorage);
                    return;
                }
                // Same key as the playground state layer; null means storage.clear().
                const key = event ? event.key : null;
                if (key !== null && key !== undefined && key !== 'neko.gravityCat.yarnMass') return;
                syncYarnMassDisplay();
            };
            window.addEventListener('storage', onYarnMassStorage);
        }
    }

    // 双入口同步：弹层 DOM 在页面加载时只创建一次，桌面壳聚合设置页回写状态层后
    // （N.E.K.O.-PC petPreference 管线），复选框会停留在创建时的旧值。展开面板时
    // 重读三个 getter 再刷样式，保证两个入口看到同一份状态。
    const syncCheckedStates = () => {
        [
            ['auto-cat', window.nekoAutoGoodbye, 'isAutoCatEnabled'],
            ['gravity-cat', window.nekoIdleCat1Playground, 'isGravityCatEnabled'],
            ['cat-audio', window.nekoIdleCatAudio, 'isEnabled'],
        ].forEach(([toggleId, host, getterName]) => {
            if (!host || typeof host[getterName] !== 'function') return;
            const checkbox = container.querySelector(`#${prefix}-${toggleId}`);
            if (!checkbox) return;
            const nextChecked = host[getterName]() === true;
            if (checkbox.checked !== nextChecked) {
                checkbox.checked = nextChecked;
            }
            const toggleItem = checkbox.closest(`.${prefix}-toggle-item`);
            if (toggleItem && typeof toggleItem._nekoUpdateSettingsToggleStyle === 'function') {
                toggleItem._nekoUpdateSettingsToggleStyle();
            }
        });
    };
    const originalExpand = container._expand;
    container._expand = () => {
        syncCheckedStates();
        if (syncYarnMassDisplay) syncYarnMassDisplay();
        originalExpand();
    };

    document.body.appendChild(container);
    return container;
}

/**
 * 创建字数限制滑动条
 */
function createTextGuardSlider(manager, prefix) {
    const container = document.createElement('div');
    Object.assign(container.style, {
        display: 'flex',
        flexDirection: 'column',
        gap: '4px',
        padding: '4px 0',
        userSelect: 'none',
        WebkitUserSelect: 'none'
    });

    // 标签和数值行
    const labelRow = document.createElement('div');
    Object.assign(labelRow.style, {
        display: 'flex',
        justifyContent: 'space-between',
        alignItems: 'center',
        gap: '8px'
    });

    const label = document.createElement('span');
    label.textContent = window.t ? window.t('settings.toggles.textGuardMaxLength') : '回复字数限制';
    label.setAttribute('data-i18n', 'settings.toggles.textGuardMaxLength');
    Object.assign(label.style, {
        fontSize: '12px',
        color: 'var(--neko-popup-text, #333)',
        flexShrink: '0',
        userSelect: 'none',
        WebkitUserSelect: 'none'
    });

    const valueDisplay = document.createElement('span');
    Object.assign(valueDisplay.style, {
        fontSize: '12px',
        color: 'var(--neko-popup-active, #2a7bc4)',
        fontWeight: '500',
        minWidth: '60px',
        textAlign: 'right',
        userSelect: 'none',
        WebkitUserSelect: 'none'
    });

    labelRow.appendChild(label);
    labelRow.appendChild(valueDisplay);

    // 滑动条行
    const sliderRow = document.createElement('div');
    Object.assign(sliderRow.style, {
        display: 'flex',
        alignItems: 'center',
        gap: '8px',
        width: '100%'
    });

    const slider = document.createElement('input');
    slider.type = 'range';
    // 滑动条位置：0-10 对应 100-1100（每档 100 tokens），11 对应无限制
    // 默认值 300 tokens = (300-100)/100 = 2
    slider.min = '0';
    slider.max = '11';
    slider.step = '1';

    // 当前值转换：数值 -> 滑动条位置
    const currentValue = typeof window.textGuardMaxLength !== 'undefined' ? window.textGuardMaxLength : 300;
    let currentPosition;
    if (currentValue === 0 || currentValue === null || currentValue === undefined) {
        currentPosition = 11; // 无限制
    } else {
        // 找到最接近的档位：100 + position * 100
        currentPosition = Math.min(10, Math.max(0, Math.round((currentValue - 100) / 100)));
    }
    slider.value = currentPosition;

    Object.assign(slider.style, {
        flex: '1',
        height: '4px',
        cursor: 'pointer',
        accentColor: 'var(--neko-popup-accent, #44b7fe)'
    });

    // 更新显示文本
    const updateDisplay = (position) => {
        if (parseInt(position) === 11) {
            const unlimitedText = (typeof window.t === 'function') ? window.t('settings.toggles.unlimited') : '无限制';
            valueDisplay.textContent = unlimitedText;
            valueDisplay.setAttribute('data-i18n', 'settings.toggles.unlimited');
        } else {
            const value = 100 + parseInt(position) * 100;
            // 单位从"字"切到 token：UI label 用独立的 i18n key（locale 文件已同步）。
            const unit = (typeof window.t === 'function') ? window.t('settings.toggles.tokens') : 'tokens';
            valueDisplay.textContent = `${value} ${unit}`;
            valueDisplay.removeAttribute('data-i18n');
        }
    };

    updateDisplay(currentPosition);

    slider.addEventListener('input', () => {
        const position = parseInt(slider.value);
        updateDisplay(position);
    });

    slider.addEventListener('change', () => {
        const position = parseInt(slider.value);
        let value;
        if (position === 11) {
            value = 0; // 0 表示无限制
        } else {
            value = 100 + position * 100;
        }
        window.textGuardMaxLength = value;
        if (typeof window.saveNEKOSettings === 'function') window.saveNEKOSettings();
        console.log(`[TextGuard] 回复 token 上限已设置为 ${value === 0 ? '无限制' : value + ' tokens'}`);
    });

    slider.addEventListener('click', (e) => e.stopPropagation());
    slider.addEventListener('mousedown', (e) => e.stopPropagation());

    sliderRow.appendChild(slider);

    // 底部提示（仅对文本回复有效）
    const noteRow = document.createElement('div');
    Object.assign(noteRow.style, {
        fontSize: '10px',
        color: '#888',
        lineHeight: '1.4',
        marginTop: '0',
        userSelect: 'none',
        WebkitUserSelect: 'none'
    });
    const noteText = (typeof window.t === 'function')
        ? window.t('settings.toggles.textGuardNote')
        : '仅对文本回复有效，不影响语音对话';
    noteRow.textContent = noteText;

    container.appendChild(labelRow);
    container.appendChild(sliderRow);
    container.appendChild(noteRow);

    return container;
}

/**
 * 创建角色设置侧边面板
 */
function createCharacterSettingsSidePanel(manager, prefix) {
    const container = manager._createSidePanelContainer();
    container.setAttribute('data-neko-sidepanel-type', 'character-settings');
    container.style.flexDirection = 'column';
    container.style.alignItems = 'stretch';
    container.style.gap = '2px';
    container.style.width = '160px';
    container.style.minWidth = '0';
    container.style.padding = '4px 8px';

    const items = manager._characterMenuItems || [];
    items.forEach(item => {
        const menuItem = manager._createSidePanelMenuItem(item);
        container.appendChild(menuItem);
    });

    document.body.appendChild(container);
    return container;
}

/**
 * 创建侧边面板菜单项
 */
function createSidePanelMenuItem(manager, prefix, item) {
    const menuItem = document.createElement('div');
    menuItem.id = `${prefix}-sidepanel-${item.id}`;
    menuItem.setAttribute('role', 'button');
    menuItem.tabIndex = 0;
    menuItem.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter' && event.key !== ' ') return;
        event.preventDefault();
        event.stopPropagation();
        menuItem.click();
    });
    markAvatarPopupActionElement(menuItem, 'sidepanel-menu');
    setAvatarPopupActionDebugMetadata(menuItem, item, 'sidepanel-menu');
    Object.assign(menuItem.style, {
        display: 'flex',
        alignItems: 'center',
        gap: '6px',
        padding: '6px 8px',
        cursor: 'pointer',
        borderRadius: '6px',
        transition: 'background 0.2s ease',
        fontSize: '12px',
        whiteSpace: 'nowrap',
        color: 'var(--neko-popup-text, #333)'
    });

    if (item.icon) {
        const iconImg = document.createElement('img');
        iconImg.src = item.icon;
        iconImg.alt = item.label || '';
        Object.assign(iconImg.style, {
            width: '16px',
            height: '16px',
            objectFit: 'contain',
            flexShrink: '0'
        });
        menuItem.appendChild(iconImg);
    }

    const labelText = document.createElement('span');
    labelText.textContent = (item.labelKey && window.t) ? window.t(item.labelKey) : (item.label || '');
    if (item.labelKey) {
        labelText.setAttribute('data-i18n', item.labelKey);
    }
    Object.assign(labelText.style, {
        userSelect: 'none',
        fontSize: '12px'
    });
    menuItem.appendChild(labelText);

    if (item.labelKey) {
        menuItem._updateLabelText = () => {
            if (window.t) {
                labelText.textContent = window.t(item.labelKey);
                if (item.icon && menuItem.querySelector('img')) {
                    menuItem.querySelector('img').alt = window.t(item.labelKey);
                }
            }
        };
    }

    menuItem.addEventListener('mouseenter', () => {
        menuItem.style.background = 'var(--neko-popup-hover, rgba(68,183,254,0.1))';
    });
    menuItem.addEventListener('mouseleave', () => {
        menuItem.style.background = 'transparent';
    });

    let isOpening = false;

    // 打开模型管理子窗口；主页面模型由统一遮挡状态接口决定是否显示。
    function openModelManagerWindow(url, name, feat) {
        let childWin;
        if (typeof window.openOrFocusWindow === 'function') {
            childWin = window.openOrFocusWindow(url, name, feat);
        } else {
            childWin = window.open(url, name, feat);
        }
        return childWin;
    }

    menuItem.addEventListener('click', (e) => {
        e.stopPropagation();
        if (isOpening) return;

        if (item.action === 'navigate') {
            let finalUrl = item.url || item.urlBase;
            let windowName = `neko_${item.id}`;
            let features;

            if ((item.id === `${prefix}-manage` || item.id === 'live2d-manage' || item.id === 'vrm-manage' || item.id === 'mmd-manage') && item.urlBase) {
                const characterName = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
                finalUrl = `${item.urlBase}?lanlan_name=${encodeURIComponent(characterName)}`;
                isOpening = true;
                windowName = `neko_${item.id}_${encodeURIComponent(characterName || 'default')}`;
                features = buildAvatarFullscreenWindowFeatures();
                dispatchAvatarPopupNavigateEvent(item, finalUrl, windowName, 'sidepanel-model-manager');
                openModelManagerWindow(finalUrl, windowName, features);
                setTimeout(() => { isOpening = false; }, 500);
            } else if (item.id === 'voice-clone' && item.url) {
                const characterName = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
                const characterNameForKey = characterName || 'default';
                finalUrl = `${item.url}?lanlan_name=${encodeURIComponent(characterName)}`;
                windowName = `neko_voice_clone_${encodeURIComponent(characterNameForKey)}`;

                const width = 700;
                const height = 750;
                const left = Math.max(0, Math.floor((screen.width - width) / 2));
                const top = Math.max(0, Math.floor((screen.height - height) / 2));
                features = `width=${width},height=${height},left=${left},top=${top},menubar=no,toolbar=no,location=no,status=no,resizable=yes,scrollbars=yes`;

                isOpening = true;
                dispatchAvatarPopupNavigateEvent(item, finalUrl, windowName, 'sidepanel-voice-clone');
                if (typeof window.openOrFocusWindow === 'function') {
                    window.openOrFocusWindow(finalUrl, windowName, features);
                } else {
                    window.open(finalUrl, windowName, features);
                }
                setTimeout(() => { isOpening = false; }, 500);
            } else if (item.url) {
                if (isAvatarFramedSettingsWindowUrl(finalUrl)) {
                    if (typeof finalUrl === 'string' && (finalUrl.startsWith('/character_card_manager') || finalUrl.startsWith('/chara_manager'))) {
                        windowName = 'neko_chara_manager';
                    } else if (typeof finalUrl === 'string' && finalUrl.startsWith('/api_key')) {
                        windowName = 'neko_api_key';
                    } else if (typeof finalUrl === 'string' && finalUrl.startsWith('/voice_identity')) {
                        windowName = 'neko_voice_identity';
                    } else if (typeof finalUrl === 'string' && finalUrl.startsWith('/memory_browser')) {
                        windowName = 'neko_memory_browser';
                    } else if (typeof finalUrl === 'string' && finalUrl.startsWith('/emote_maker')) {
                        windowName = 'neko_emote_maker';
                    }
                    features = getAvatarNavigationWindowFeatures(finalUrl);
                }
                isOpening = true;
                dispatchAvatarPopupNavigateEvent(item, finalUrl, windowName, 'sidepanel-navigate');
                if (finalUrl.startsWith('/voice_identity') && window.nekoVoiceEnrollment) {
                    Promise.resolve().then(() => window.nekoVoiceEnrollment.open({ operationId: window.crypto.randomUUID() })).catch(() => {
                        if (typeof window.showStatusToast === 'function') window.showStatusToast(window.t ? window.t('voiceIdentity.inputReason_capture_owner_unavailable') : 'Unable to contact the microphone window.', 5000);
                    }).finally(() => { isOpening = false; });
                    return;
                }
                if (typeof window.openOrFocusWindow === 'function') {
                    window.openOrFocusWindow(finalUrl, windowName, features);
                } else {
                    window.open(finalUrl, windowName, features);
                }
                setTimeout(() => { isOpening = false; }, 500);
            }
        }
    });

    return menuItem;
}

/**
 * 创建设置链接项（可展开/折叠）
 */
function createSettingsLinkItem(manager, prefix, item, popup) {
    const linkItem = document.createElement('div');
    linkItem.id = `${prefix}-link-${item.id}`;
    markAvatarPopupActionElement(linkItem, 'settings-link');
    Object.assign(linkItem.style, {
        display: 'none',
        alignItems: 'center',
        gap: '6px',
        padding: '0 12px 0 44px',
        fontSize: '12px',
        color: 'var(--neko-popup-text, #333)',
        height: '0',
        overflow: 'hidden',
        opacity: '0',
        cursor: 'pointer',
        borderRadius: '6px',
        transition: 'height 0.2s ease, opacity 0.2s ease, padding 0.2s ease, background 0.2s ease'
    });

    if (item.icon) {
        const iconImg = document.createElement('img');
        iconImg.src = item.icon;
        iconImg.alt = item.label || '';
        Object.assign(iconImg.style, {
            width: '16px',
            height: '16px',
            objectFit: 'contain',
            flexShrink: '0'
        });
        linkItem.appendChild(iconImg);
    }

    const labelSpan = document.createElement('span');
    labelSpan.textContent = (item.labelKey && window.t) ? window.t(item.labelKey) : (item.label || '');
    if (item.labelKey) {
        labelSpan.setAttribute('data-i18n', item.labelKey);
    }
    Object.assign(labelSpan.style, {
        flexShrink: '0',
        fontSize: '11px',
        userSelect: 'none'
    });
    linkItem.appendChild(labelSpan);

    if (item.labelKey) {
        linkItem._updateLabelText = () => {
            if (window.t) {
                labelSpan.textContent = window.t(item.labelKey);
                if (item.icon && linkItem.querySelector('img')) {
                    linkItem.querySelector('img').alt = window.t(item.labelKey);
                }
            }
        };
    }

    linkItem.addEventListener('mouseenter', () => {
        linkItem.style.background = 'var(--neko-popup-hover, rgba(68,183,254,0.1))';
    });
    linkItem.addEventListener('mouseleave', () => {
        linkItem.style.background = 'transparent';
    });

    let isOpening = false;
    linkItem.addEventListener('click', (e) => {
        e.stopPropagation();
        if (isOpening) return;
        if (item.action === 'navigate' && item.url) {
            isOpening = true;
            if (typeof window.openOrFocusWindow === 'function') {
                window.openOrFocusWindow(item.url, `neko_${item.id}`);
            } else {
                window.open(item.url, `neko_${item.id}`);
            }
            setTimeout(() => { isOpening = false; }, 500);
        }
    });

    linkItem._expand = () => {
        linkItem.style.display = 'flex';
        if (linkItem._expandTimeout) {
            clearTimeout(linkItem._expandTimeout);
            linkItem._expandTimeout = null;
        }
        if (linkItem._collapseTimeout) {
            clearTimeout(linkItem._collapseTimeout);
            linkItem._collapseTimeout = null;
        }
        requestAnimationFrame(() => {
            const targetHeight = linkItem.scrollHeight || 28;
            linkItem.style.height = targetHeight + 'px';
            linkItem.style.opacity = '1';
            linkItem.style.padding = '4px 12px 4px 44px';
            linkItem._expandTimeout = setTimeout(() => {
                if (linkItem.style.opacity === '1') {
                    linkItem.style.height = 'auto';
                }
                linkItem._expandTimeout = null;
            }, manager._animationDurationMs);
        });
    };

    linkItem._collapse = () => {
        if (linkItem._expandTimeout) {
            clearTimeout(linkItem._expandTimeout);
            linkItem._expandTimeout = null;
        }
        if (linkItem._collapseTimeout) {
            clearTimeout(linkItem._collapseTimeout);
            linkItem._collapseTimeout = null;
        }
        linkItem.style.height = linkItem.scrollHeight + 'px';
        requestAnimationFrame(() => {
            linkItem.style.height = '0';
            linkItem.style.opacity = '0';
            linkItem.style.padding = '0 12px 0 44px';
            linkItem._collapseTimeout = setTimeout(() => {
                if (linkItem.style.opacity === '0') {
                    linkItem.style.display = 'none';
                }
                linkItem._collapseTimeout = null;
            }, manager._animationDurationMs);
        });
    };

    return linkItem;
}

/**
 * 创建动画设置侧边面板
 */
function createAnimationSettingsSidePanel(manager, prefix) {
    const container = manager._createSidePanelContainer();
    container.setAttribute('data-neko-sidepanel-type', 'animation-settings');
    container.style.flexDirection = 'column';
    container.style.alignItems = 'stretch';
    container.style.gap = '0';
    container.style.width = '200px';
    container.style.minWidth = '0';
    container.style.padding = '10px 14px 2px';

    const LABEL_STYLE = { width: '36px', flexShrink: '0', fontSize: '12px', color: 'var(--neko-popup-text, #333)' };
    const VALUE_STYLE = { width: '36px', flexShrink: '0', textAlign: 'right', fontSize: '12px', color: 'var(--neko-popup-text, #333)' };
    const SLIDER_STYLE = { flex: '1', minWidth: '0', height: '4px', cursor: 'pointer', accentColor: 'var(--neko-popup-accent, #44b7fe)' };

    // 画质滑动条
    const qualityRow = document.createElement('div');
    Object.assign(qualityRow.style, { display: 'flex', alignItems: 'center', gap: '8px', width: '100%' });

    const qualityLabel = document.createElement('span');
    qualityLabel.textContent = window.t ? window.t('settings.toggles.renderQuality') : '画质';
    qualityLabel.setAttribute('data-i18n', 'settings.toggles.renderQuality');
    Object.assign(qualityLabel.style, LABEL_STYLE);

    const qualitySlider = document.createElement('input');
    qualitySlider.type = 'range';
    qualitySlider.min = '0';
    qualitySlider.max = '2';
    qualitySlider.step = '1';
    const qualityMap = { 'low': 0, 'medium': 1, 'high': 2 };
    const qualityNames = ['low', 'medium', 'high'];
    qualitySlider.value = qualityMap[window.renderQuality || 'medium'] ?? 1;
    Object.assign(qualitySlider.style, SLIDER_STYLE);

    const qualityLabelKeys = ['settings.toggles.renderQualityLow', 'settings.toggles.renderQualityMedium', 'settings.toggles.renderQualityHigh'];
    const qualityDefaults = ['低', '中', '高'];
    const qualityValue = document.createElement('span');
    const curQIdx = parseInt(qualitySlider.value, 10);
    qualityValue.textContent = window.t ? window.t(qualityLabelKeys[curQIdx]) : qualityDefaults[curQIdx];
    qualityValue.setAttribute('data-i18n', qualityLabelKeys[curQIdx]);
    Object.assign(qualityValue.style, VALUE_STYLE);

    qualitySlider.addEventListener('input', () => {
        const idx = parseInt(qualitySlider.value, 10);
        qualityValue.textContent = window.t ? window.t(qualityLabelKeys[idx]) : qualityDefaults[idx];
        qualityValue.setAttribute('data-i18n', qualityLabelKeys[idx]);
    });
    let _qualityChangeTimer = null;
    qualitySlider.addEventListener('change', () => {
        const idx = parseInt(qualitySlider.value, 10);
        const quality = qualityNames[idx];
        window.renderQuality = quality;
        if (typeof window.saveNEKOSettings === 'function') window.saveNEKOSettings();
        // 防抖：避免快速连续切换画质触发多次模型重载
        if (_qualityChangeTimer) clearTimeout(_qualityChangeTimer);
        _qualityChangeTimer = setTimeout(() => {
            _qualityChangeTimer = null;
            window.dispatchEvent(new CustomEvent('neko-render-quality-changed', { detail: { quality: window.renderQuality } }));
            // 调用系统特定的回调
            if (typeof manager._onQualityChange === 'function') {
                manager._onQualityChange(window.renderQuality);
            }
        }, 300);
    });
    qualitySlider.addEventListener('click', (e) => e.stopPropagation());
    qualitySlider.addEventListener('mousedown', (e) => e.stopPropagation());

    qualityRow.appendChild(qualityLabel);
    qualityRow.appendChild(qualitySlider);
    qualityRow.appendChild(qualityValue);
    container.appendChild(qualityRow);

    // 帧率滑动条
    const fpsRow = document.createElement('div');
    Object.assign(fpsRow.style, { display: 'flex', alignItems: 'center', gap: '8px', width: '100%' });

    const fpsLabel = document.createElement('span');
    fpsLabel.textContent = window.t ? window.t('settings.toggles.frameRate') : '帧率';
    fpsLabel.setAttribute('data-i18n', 'settings.toggles.frameRate');
    Object.assign(fpsLabel.style, LABEL_STYLE);

    const fpsSlider = document.createElement('input');
    fpsSlider.type = 'range';
    fpsSlider.min = '0';
    fpsSlider.max = '3';
    fpsSlider.step = '1';
    const fpsValues = [30, 45, 60, 0];
    const curFps = typeof window.targetFrameRate === 'number' ? window.targetFrameRate : 60;
    fpsSlider.value = curFps === 0 ? '3' : curFps >= 60 ? '2' : curFps >= 45 ? '1' : '0';
    Object.assign(fpsSlider.style, SLIDER_STYLE);

    const fpsLabelKeys = ['settings.toggles.frameRateLow', 'settings.toggles.frameRateMedium', 'settings.toggles.frameRateHigh', 'settings.toggles.frameRateUnlimited'];
    const fpsDefaults = ['30fps', '45fps', '60fps', 'VSync'];
    const fpsValue = document.createElement('span');
    const curFIdx = parseInt(fpsSlider.value, 10);
    fpsValue.textContent = window.t ? window.t(fpsLabelKeys[curFIdx]) : fpsDefaults[curFIdx];
    fpsValue.setAttribute('data-i18n', fpsLabelKeys[curFIdx]);
    Object.assign(fpsValue.style, VALUE_STYLE);

    fpsSlider.addEventListener('input', () => {
        const idx = parseInt(fpsSlider.value, 10);
        fpsValue.textContent = window.t ? window.t(fpsLabelKeys[idx]) : fpsDefaults[idx];
        fpsValue.setAttribute('data-i18n', fpsLabelKeys[idx]);
    });
    fpsSlider.addEventListener('change', () => {
        const idx = parseInt(fpsSlider.value, 10);
        window.targetFrameRate = fpsValues[idx];
        // 先派发再保存：串门取帧期间的临时帧率（nekoTargetFrameRateHold）由这个事件撤掉，保存时才存用户新选的值
        window.dispatchEvent(new CustomEvent('neko-frame-rate-changed', { detail: { fps: fpsValues[idx] } }));
        if (typeof window.saveNEKOSettings === 'function') window.saveNEKOSettings();
    });
    fpsSlider.addEventListener('click', (e) => e.stopPropagation());
    fpsSlider.addEventListener('mousedown', (e) => e.stopPropagation());

    fpsRow.appendChild(fpsLabel);
    fpsRow.appendChild(fpsSlider);
    fpsRow.appendChild(fpsValue);
    container.appendChild(fpsRow);

    // ── 跟踪相关开关（统一三行间距） ──
    const trackingRow = document.createElement('div');
    Object.assign(trackingRow.style, { display: 'flex', flexDirection: 'column', alignItems: 'stretch', gap: '0', width: '100%', marginTop: '0' });

    const trackingToggleRowStyle = {
        display: 'flex',
        alignItems: 'center',
        gap: '6px',
        cursor: 'pointer',
        width: '100%',
        padding: '8px 12px',
        borderRadius: '6px',
        boxSizing: 'border-box',
        transition: 'background 0.2s ease'
    };
    const updateTrackingToggleRowBackground = (row, checked) => {
        if (!row) return;
        const hovered = row.matches(':hover');
        row.style.background = hovered
            ? (checked
                ? 'var(--neko-popup-selected-hover, rgba(68,183,254,0.15))'
                : 'var(--neko-popup-hover-subtle, rgba(68,183,254,0.08))')
            : 'transparent';
    };
    const bindTrackingToggleRowHover = (row, getChecked) => {
        if (!row || typeof getChecked !== 'function') return;
        row.addEventListener('mouseenter', () => updateTrackingToggleRowBackground(row, getChecked()));
        row.addEventListener('mouseleave', () => updateTrackingToggleRowBackground(row, getChecked()));
    };

    // 鼠标跟踪复选框
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.id = `${prefix}-mouse-tracking-toggle`;
    checkbox.style.display = 'none';
    checkbox.checked = typeof manager._getMouseTrackingState === 'function' ? manager._getMouseTrackingState() : true;

    const { indicator, updateStyle: updateIndicatorStyle } = manager._createCheckIndicator();
    Object.assign(indicator.style, { width: '20px', height: '20px', flexShrink: '0' });

    let trackingClickArea = null;
    const updateRowStyle = () => {
        const isChecked = checkbox.checked;
        updateIndicatorStyle(isChecked);
        updateTrackingToggleRowBackground(trackingClickArea, isChecked);
    };
    checkbox.updateStyle = updateRowStyle;
    updateRowStyle();
    // Looked up at call time: updateStyle is replaced below once the switch
    // and the mode row exist.
    checkbox.addEventListener('change', () => checkbox.updateStyle());

    const label = document.createElement('span');
    label.textContent = window.t ? window.t('settings.toggles.mouseTracking') : '跟踪鼠标';
    label.setAttribute('data-i18n', 'settings.toggles.mouseTracking');
    Object.assign(label.style, { userSelect: 'none', fontSize: '12px', whiteSpace: 'nowrap' });

    // 鼠标跟踪点击区域（左半部分）
    trackingClickArea = document.createElement('div');
    Object.assign(trackingClickArea.style, trackingToggleRowStyle);
    trackingClickArea.appendChild(checkbox);
    trackingClickArea.appendChild(indicator);
    trackingClickArea.appendChild(label);
    bindTrackingToggleRowHover(trackingClickArea, () => checkbox.checked);
    updateRowStyle();

    const handleTrackingChange = () => {
        const enabled = !checkbox.checked;
        checkbox.checked = enabled;
        checkbox.updateStyle();
        // 必须先跑回调写 window.mouseTrackingEnabled，再 save——saveSettings 是从该
        // 全局变量读值落盘的，顺序反了会把切换前的旧值持久化（刷新后看着像被重置）
        if (typeof manager._onMouseTrackingToggle === 'function') {
            manager._onMouseTrackingToggle(enabled);
        }
        if (typeof window.saveNEKOSettings === 'function') window.saveNEKOSettings();
    };

    trackingClickArea.addEventListener('click', (e) => {
        e.stopPropagation();
        handleTrackingChange();
    });
    trackingClickArea.setAttribute('role', 'switch');
    trackingClickArea.setAttribute('aria-checked', String(checkbox.checked));
    trackingClickArea.tabIndex = 0;
    trackingClickArea.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            e.stopPropagation();
            handleTrackingChange();
        }
    });

    // 全屏/局部跟踪复选框（右半部分）
    const supportsTrackingModeToggle = prefix === 'live2d' || prefix === 'vrm' || prefix === 'mmd';
    const modeCheckbox = document.createElement('input');
    modeCheckbox.type = 'checkbox';
    modeCheckbox.style.display = 'none';

    const { indicator: modeIndicator, updateStyle: updateModeIndicatorStyle } = manager._createCheckIndicator();
    Object.assign(modeIndicator.style, { width: '20px', height: '20px', flexShrink: '0' });

    const updateTrackingModeToggleState = () => {
        if (!modeClickArea || !supportsTrackingModeToggle) return;
        const isEnabled = checkbox.checked;
        modeClickArea.style.opacity = isEnabled ? '1' : '0.4';
        modeClickArea.style.pointerEvents = isEnabled ? 'auto' : 'none';
        modeClickArea.tabIndex = isEnabled ? 0 : -1;
    };

    let modeClickArea = null;
    const updateModeRowStyle = () => {
        updateModeIndicatorStyle(modeCheckbox.checked);
        updateTrackingToggleRowBackground(modeClickArea, modeCheckbox.checked);
    };

    const getTrackingModeState = () => {
        if (prefix === 'live2d') {
            return window.live2dFullscreenTrackingEnabled === true;
        } else if (prefix === 'vrm' || prefix === 'mmd') {
            return window.humanoidLocalTrackingEnabled === true;
        }
        return false;
    };
    modeCheckbox.checked = getTrackingModeState();
    modeCheckbox.updateStyle = updateModeRowStyle;
    updateModeRowStyle();

    const modeLabel = document.createElement('span');
    if (prefix === 'live2d') {
        modeLabel.textContent = window.t ? window.t('settings.toggles.fullscreenTracking') : '全屏跟踪';
        modeLabel.setAttribute('data-i18n', 'settings.toggles.fullscreenTracking');
    } else if (prefix === 'vrm' || prefix === 'mmd') {
        modeLabel.textContent = window.t ? window.t('settings.toggles.localTracking') : '局部跟踪';
        modeLabel.setAttribute('data-i18n', 'settings.toggles.localTracking');
    }
    Object.assign(modeLabel.style, { userSelect: 'none', fontSize: '12px', whiteSpace: 'nowrap' });

    modeClickArea = document.createElement('div');
    Object.assign(modeClickArea.style, trackingToggleRowStyle);
    modeClickArea.appendChild(modeCheckbox);
    modeClickArea.appendChild(modeIndicator);
    modeClickArea.appendChild(modeLabel);
    bindTrackingToggleRowHover(modeClickArea, () => modeCheckbox.checked);
    updateModeRowStyle();

    // 初始化跟踪模式按钮状态
    updateTrackingModeToggleState();

    // Popup re-sync (createSettingsPopupShowSync) sets checkbox.checked and
    // calls updateStyle: keep the switch's aria-checked and the mode row's
    // enabled state in step with it, as handleTrackingChange does.
    checkbox.updateStyle = () => {
        updateRowStyle();
        trackingClickArea.setAttribute('aria-checked', String(checkbox.checked));
        updateTrackingModeToggleState();
    };

    const handleModeChange = () => {
        if (checkbox.checked !== true) return;
        const enabled = !modeCheckbox.checked;
        modeCheckbox.checked = enabled;
        updateModeRowStyle();
        modeClickArea.setAttribute('aria-checked', String(enabled));

        if (prefix === 'live2d') {
            window.live2dFullscreenTrackingEnabled = enabled;
            if (window.live2dManager && typeof window.live2dManager.setFullscreenTrackingEnabled === 'function') {
                window.live2dManager.setFullscreenTrackingEnabled(enabled);
            }
        } else if (prefix === 'vrm' || prefix === 'mmd') {
            window.humanoidLocalTrackingEnabled = enabled;
            if (prefix === 'vrm' && window.vrmManager && window.vrmManager._cursorFollow && typeof window.vrmManager._cursorFollow.setLocalTrackingEnabled === 'function') {
                window.vrmManager._cursorFollow.setLocalTrackingEnabled(enabled);
            } else if (prefix === 'mmd' && window.mmdManager && window.mmdManager.cursorFollow && typeof window.mmdManager.cursorFollow.setLocalTrackingEnabled === 'function') {
                window.mmdManager.cursorFollow.setLocalTrackingEnabled(enabled);
            }
        }

        if (typeof window.saveNEKOSettings === 'function') window.saveNEKOSettings();
    };

    modeClickArea.addEventListener('click', (e) => {
        e.stopPropagation();
        handleModeChange();
    });
    modeClickArea.setAttribute('role', 'switch');
    modeClickArea.setAttribute('aria-checked', String(modeCheckbox.checked));
    modeClickArea.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            e.stopPropagation();
            if (checkbox.checked === true) handleModeChange();
        }
    });

    trackingRow.appendChild(trackingClickArea);
    if (supportsTrackingModeToggle) {
        trackingRow.appendChild(modeClickArea);
    }
    container.appendChild(trackingRow);

    // ── 取消隐藏（锁定悬停淡化）开关 ──
    const hoverFadeRow = document.createElement('div');
    Object.assign(hoverFadeRow.style, trackingToggleRowStyle);

    const hoverFadeCheckbox = document.createElement('input');
    hoverFadeCheckbox.type = 'checkbox';
    hoverFadeCheckbox.style.display = 'none';
    hoverFadeCheckbox.checked = window.lockedHoverFadeEnabled !== false; // 默认开启

    const { indicator: hoverFadeIndicator, updateStyle: updateHoverFadeIndicatorStyle } = manager._createCheckIndicator();
    Object.assign(hoverFadeIndicator.style, { width: '20px', height: '20px', flexShrink: '0' });

    const updateHoverFadeRowStyle = () => {
        updateHoverFadeIndicatorStyle(hoverFadeCheckbox.checked);
        updateTrackingToggleRowBackground(hoverFadeRow, hoverFadeCheckbox.checked);
        hoverFadeRow.setAttribute('aria-checked', String(hoverFadeCheckbox.checked));
    };
    hoverFadeCheckbox.updateStyle = updateHoverFadeRowStyle;
    updateHoverFadeRowStyle();

    const hoverFadeLabel = document.createElement('span');
    hoverFadeLabel.textContent = window.t ? window.t('settings.toggles.lockedHoverFade') : '锁定悬停淡化';
    hoverFadeLabel.setAttribute('data-i18n', 'settings.toggles.lockedHoverFade');
    Object.assign(hoverFadeLabel.style, { userSelect: 'none', fontSize: '12px', flex: '1' });

    hoverFadeRow.appendChild(hoverFadeCheckbox);
    hoverFadeRow.appendChild(hoverFadeIndicator);
    hoverFadeRow.appendChild(hoverFadeLabel);
    Object.assign(hoverFadeRow.style, { cursor: 'pointer' });
    bindTrackingToggleRowHover(hoverFadeRow, () => hoverFadeCheckbox.checked);
    updateHoverFadeRowStyle();

    const handleHoverFadeChange = () => {
        const enabled = !hoverFadeCheckbox.checked;
        hoverFadeCheckbox.checked = enabled;
        window.lockedHoverFadeEnabled = enabled;
        updateHoverFadeRowStyle();
        if (typeof window.saveNEKOSettings === 'function') window.saveNEKOSettings();
        // 如果关闭，立即移除当前的淡化效果
        if (!enabled) {
            window.dispatchEvent(new CustomEvent('neko-locked-hover-fade-changed', { detail: { enabled } }));
        }
    };

    hoverFadeRow.addEventListener('click', (e) => {
        e.stopPropagation();
        handleHoverFadeChange();
    });
    hoverFadeRow.setAttribute('role', 'switch');
    hoverFadeRow.setAttribute('aria-checked', String(hoverFadeCheckbox.checked));
    hoverFadeRow.tabIndex = 0;
    hoverFadeRow.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            e.stopPropagation();
            handleHoverFadeChange();
        }
    });

    trackingRow.appendChild(hoverFadeRow);

    // ── 点击模型原地颤动反馈开关 ──
    const clickShakeRow = document.createElement('div');
    Object.assign(clickShakeRow.style, trackingToggleRowStyle);

    const clickShakeCheckbox = document.createElement('input');
    clickShakeCheckbox.type = 'checkbox';
    clickShakeCheckbox.style.display = 'none';
    // 以颤动模块的判定为准：没加载 app-settings.js 的页面也能读到已存的设置；默认开启
    const isClickShakeEnabled = () => (window.NekoAvatarClickShake
        ? window.NekoAvatarClickShake.isEnabled()
        : window.modelClickShakeEnabled !== false);
    clickShakeCheckbox.checked = isClickShakeEnabled();

    const {
        indicator: clickShakeIndicator,
        updateStyle: updateClickShakeIndicatorStyle
    } = manager._createCheckIndicator();
    Object.assign(clickShakeIndicator.style, { width: '20px', height: '20px', flexShrink: '0' });

    const updateClickShakeRowStyle = () => {
        updateClickShakeIndicatorStyle(clickShakeCheckbox.checked);
        updateTrackingToggleRowBackground(clickShakeRow, clickShakeCheckbox.checked);
        clickShakeRow.setAttribute('aria-checked', String(clickShakeCheckbox.checked));
    };
    clickShakeCheckbox.updateStyle = updateClickShakeRowStyle;

    const clickShakeLabel = document.createElement('span');
    clickShakeLabel.textContent = window.t ? window.t('settings.toggles.modelClickShake') : '点击颤动反馈';
    clickShakeLabel.setAttribute('data-i18n', 'settings.toggles.modelClickShake');
    Object.assign(clickShakeLabel.style, { userSelect: 'none', fontSize: '12px', flex: '1' });

    clickShakeRow.appendChild(clickShakeCheckbox);
    clickShakeRow.appendChild(clickShakeIndicator);
    clickShakeRow.appendChild(clickShakeLabel);
    bindTrackingToggleRowHover(clickShakeRow, () => clickShakeCheckbox.checked);
    updateClickShakeRowStyle();

    const handleClickShakeChange = () => {
        // 按实际值切换：别的窗口改过设置时，面板显示可能还没刷新
        const enabled = !isClickShakeEnabled();
        clickShakeCheckbox.checked = enabled;
        window.modelClickShakeEnabled = enabled;
        updateClickShakeRowStyle();
        if (typeof window.saveNEKOSettings === 'function') window.saveNEKOSettings();
    };

    clickShakeRow.addEventListener('click', (e) => {
        e.stopPropagation();
        handleClickShakeChange();
    });
    clickShakeRow.setAttribute('role', 'switch');
    clickShakeRow.tabIndex = 0;
    clickShakeRow.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            e.stopPropagation();
            handleClickShakeChange();
        }
    });

    trackingRow.appendChild(clickShakeRow);

    // ── 锻造券掉落动画与音效开关 ──
    const forgeDropEffectsRow = document.createElement('div');
    Object.assign(forgeDropEffectsRow.style, trackingToggleRowStyle);

    const forgeDropEffectsCheckbox = document.createElement('input');
    forgeDropEffectsCheckbox.type = 'checkbox';
    forgeDropEffectsCheckbox.style.display = 'none';
    forgeDropEffectsCheckbox.checked = window.forgeDropEffectsEnabled !== false;

    const {
        indicator: forgeDropEffectsIndicator,
        updateStyle: updateForgeDropEffectsIndicatorStyle
    } = manager._createCheckIndicator();
    Object.assign(forgeDropEffectsIndicator.style, { width: '20px', height: '20px', flexShrink: '0' });

    const updateForgeDropEffectsRowStyle = () => {
        updateForgeDropEffectsIndicatorStyle(forgeDropEffectsCheckbox.checked);
        updateTrackingToggleRowBackground(forgeDropEffectsRow, forgeDropEffectsCheckbox.checked);
        forgeDropEffectsRow.setAttribute('aria-checked', String(forgeDropEffectsCheckbox.checked));
    };
    forgeDropEffectsCheckbox.updateStyle = updateForgeDropEffectsRowStyle;

    const forgeDropEffectsLabel = document.createElement('span');
    forgeDropEffectsLabel.textContent = window.t
        ? window.t('settings.toggles.forgeDropEffects')
        : '掉券动画与音效';
    forgeDropEffectsLabel.setAttribute('data-i18n', 'settings.toggles.forgeDropEffects');
    Object.assign(forgeDropEffectsLabel.style, { userSelect: 'none', fontSize: '12px', flex: '1' });

    forgeDropEffectsRow.appendChild(forgeDropEffectsCheckbox);
    forgeDropEffectsRow.appendChild(forgeDropEffectsIndicator);
    forgeDropEffectsRow.appendChild(forgeDropEffectsLabel);
    bindTrackingToggleRowHover(forgeDropEffectsRow, () => forgeDropEffectsCheckbox.checked);
    updateForgeDropEffectsRowStyle();

    const handleForgeDropEffectsChange = () => {
        const enabled = !forgeDropEffectsCheckbox.checked;
        forgeDropEffectsCheckbox.checked = enabled;
        window.forgeDropEffectsEnabled = enabled;
        updateForgeDropEffectsRowStyle();
        if (typeof window.saveNEKOSettings === 'function') window.saveNEKOSettings();
        window.dispatchEvent(new CustomEvent('neko-forge-drop-effects-changed', { detail: { enabled } }));
    };

    forgeDropEffectsRow.addEventListener('click', (e) => {
        e.stopPropagation();
        handleForgeDropEffectsChange();
    });
    forgeDropEffectsRow.setAttribute('role', 'switch');
    forgeDropEffectsRow.tabIndex = 0;
    forgeDropEffectsRow.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            e.stopPropagation();
            handleForgeDropEffectsChange();
        }
    });

    trackingRow.appendChild(forgeDropEffectsRow);

    // ── 隐藏喵宇宙入口（只收起按钮栏里的喵宇宙按钮）──
    // 状态归 window.nekoCommunityEntry 管；与桌面端设置页「通用 → 喵宇宙」共用同一份偏好。
    const communityEntryRow = document.createElement('div');
    Object.assign(communityEntryRow.style, trackingToggleRowStyle);

    const communityEntryCheckbox = document.createElement('input');
    communityEntryCheckbox.type = 'checkbox';
    communityEntryCheckbox.id = `${prefix}-community-entry-hidden`;
    // 由文件级的单个监听器按这个标记同步勾选状态（见 syncCommunityEntryToggles），面板本身不挂 window 监听器
    communityEntryCheckbox.setAttribute('data-neko-community-entry-toggle', '');
    communityEntryCheckbox.style.display = 'none';
    communityEntryCheckbox.checked = !!(window.nekoCommunityEntry && window.nekoCommunityEntry.isHidden());

    const {
        indicator: communityEntryIndicator,
        updateStyle: updateCommunityEntryIndicatorStyle
    } = manager._createCheckIndicator();
    Object.assign(communityEntryIndicator.style, { width: '20px', height: '20px', flexShrink: '0' });

    const updateCommunityEntryRowStyle = () => {
        updateCommunityEntryIndicatorStyle(communityEntryCheckbox.checked);
        updateTrackingToggleRowBackground(communityEntryRow, communityEntryCheckbox.checked);
        communityEntryRow.setAttribute('aria-checked', String(communityEntryCheckbox.checked));
    };
    communityEntryCheckbox.updateStyle = updateCommunityEntryRowStyle;

    const communityEntryLabel = document.createElement('span');
    communityEntryLabel.textContent = window.t
        ? window.t('settings.toggles.hideCommunityEntry')
        : '隐藏喵宇宙入口';
    communityEntryLabel.setAttribute('data-i18n', 'settings.toggles.hideCommunityEntry');
    Object.assign(communityEntryLabel.style, { userSelect: 'none', fontSize: '12px', flex: '1' });

    communityEntryRow.appendChild(communityEntryCheckbox);
    communityEntryRow.appendChild(communityEntryIndicator);
    communityEntryRow.appendChild(communityEntryLabel);
    bindTrackingToggleRowHover(communityEntryRow, () => communityEntryCheckbox.checked);
    updateCommunityEntryRowStyle();

    const handleCommunityEntryChange = () => {
        if (!window.nekoCommunityEntry || typeof window.nekoCommunityEntry.setHidden !== 'function') return;
        communityEntryCheckbox.checked = window.nekoCommunityEntry.setHidden(!communityEntryCheckbox.checked);
        updateCommunityEntryRowStyle();
    };

    communityEntryRow.addEventListener('click', (e) => {
        e.stopPropagation();
        handleCommunityEntryChange();
    });
    communityEntryRow.setAttribute('role', 'switch');
    communityEntryRow.tabIndex = 0;
    communityEntryRow.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            e.stopPropagation();
            handleCommunityEntryChange();
        }
    });

    trackingRow.appendChild(communityEntryRow);

    // 面板只建一次；每次展开前按实际值刷新点击颤动开关
    const originalExpand = container._expand;
    container._expand = () => {
        clickShakeCheckbox.checked = isClickShakeEnabled();
        updateClickShakeRowStyle();
        originalExpand();
    };

    document.body.appendChild(container);
    return container;
}

/**
 * 「隐藏喵宇宙入口」在桌面端设置页或其他窗口改动时，同步所有现存设置面板里的勾选。
 * 只挂一个文件级监听器、每次现查 DOM：面板被移除后不会被监听器引用住。
 */
function syncCommunityEntryToggles(event) {
    const hidden = !!(event && event.detail && event.detail.hidden === true);
    document.querySelectorAll('input[data-neko-community-entry-toggle]').forEach((checkbox) => {
        checkbox.checked = hidden;
        if (typeof checkbox.updateStyle === 'function') checkbox.updateStyle();
    });
}
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function'
    && !window.__nekoCommunityEntryToggleSyncInstalled) {
    window.__nekoCommunityEntryToggleSyncInstalled = true;
    window.addEventListener('neko-community-entry-visibility-changed', syncCommunityEntryToggles);
}

/**
 * 创建侧边面板容器（公共基础样式）
 */
function createSidePanelContainer(manager, prefix, options = {}) {
    const container = document.createElement('div');
    container.setAttribute('data-neko-sidepanel', '');
    const getInteractionGuardDelay = () => {
        const sidePanelType = container.getAttribute('data-neko-sidepanel-type') || '';
        if (sidePanelType === 'agent-user-plugin-actions') {
            return 220;
        }
        return 0;
    };
    container._getInteractionGuardDelay = getInteractionGuardDelay;
    Object.assign(container.style, {
        position: 'fixed',
        display: 'none',
        alignItems: options.alignItems || 'center',
        flexDirection: options.flexDirection || 'row',
        gap: '6px',
        padding: '6px 12px',
        fontSize: '12px',
        color: 'var(--neko-popup-text, #333)',
        opacity: '0',
        zIndex: '100001',
        background: 'var(--neko-popup-bg, rgba(255,255,255,0.65))',
        backdropFilter: 'saturate(180%) blur(20px)',
        border: 'var(--neko-popup-border, 1px solid rgba(255,255,255,0.18))',
        borderRadius: '8px',
        boxShadow: 'var(--neko-popup-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 8px 16px rgba(0,0,0,0.08), 0 16px 32px rgba(0,0,0,0.04))',
        transition: 'opacity 0.2s cubic-bezier(0.1, 0.9, 0.2, 1), transform 0.2s cubic-bezier(0.1, 0.9, 0.2, 1)',
        transform: 'translateX(-6px)',
        cursor: 'pointer',
        flexWrap: options.flexWrap || 'wrap',
        width: options.width || 'auto',
        maxWidth: '300px'
    });
    setAvatarPopupPointerBlocked(container, 'sidepanel-hidden', true);

    const stopEventPropagation = (e) => {
        if (document.body.classList.contains('neko-model-dragging')) return;
        e.stopPropagation();
    };
    ['pointerdown', 'pointermove', 'pointerup', 'mousedown', 'mousemove', 'mouseup', 'touchstart', 'touchmove', 'touchend'].forEach(evt => {
        container.addEventListener(evt, stopEventPropagation, true);
    });
    container.addEventListener('click', stopEventPropagation);

    const positionContainerFromAnchor = () => {
        const anchor = container._anchorElement;
        if (!anchor) {
            return false;
        }
        const anchorRect = anchor.getBoundingClientRect();
        if (!anchorRect || anchorRect.width <= 0 || anchorRect.height <= 0) {
            return false;
        }

        if (
            container.dataset.nekoNestedSidePanel !== 'true'
            && window.AvatarPopupUI
            && typeof window.AvatarPopupUI.positionSidePanel === 'function'
        ) {
            window.AvatarPopupUI.positionSidePanel(container, anchor);
        }
        const hasPositionStyles = !!(container.style.left || container.style.right || container.style.top);
        if (container.dataset.niriPhysicalCropPositioned === 'true' && hasPositionStyles) {
            return true;
        }

        const rect = container.getBoundingClientRect();
        const horizontalGap = rect
            ? Math.max(0, anchorRect.left - rect.right, rect.left - anchorRect.right)
            : Infinity;
        const verticalGap = rect
            ? Math.max(0, anchorRect.top - rect.bottom, rect.top - anchorRect.bottom)
            : Infinity;
        const nearAnchor = (
            horizontalGap <= Math.max(420, rect.width + anchorRect.width + 80)
            && verticalGap <= Math.max(220, rect.height + anchorRect.height + 80)
        );
        if (
            rect
            && rect.width > 0
            && rect.height > 0
            && rect.right > 0
            && rect.bottom > 0
            && rect.left < window.innerWidth
            && rect.top < window.innerHeight
            && nearAnchor
            && hasPositionStyles
        ) {
            return true;
        }

        const edgeMargin = 8;
        const gap = 12;
        const panelW = container.offsetWidth || rect.width || 180;
        const panelH = container.offsetHeight || rect.height || 40;
        const nestedPrefersRight = container.dataset.nekoNestedSidePanel === 'true'
            && anchorRect.right + gap + panelW <= window.innerWidth - edgeMargin;
        const placeLeft = !nestedPrefersRight && anchorRect.left >= (window.innerWidth / 2);
        let left = placeLeft
            ? anchorRect.left - gap - panelW
            : anchorRect.right + gap;
        let top = anchorRect.top;

        left = Math.max(edgeMargin, Math.min(left, window.innerWidth - edgeMargin - panelW));
        top = Math.max(edgeMargin, Math.min(top, window.innerHeight - 60 - panelH));
        container.style.left = `${left}px`;
        container.style.right = 'auto';
        container.style.top = `${top}px`;
        container.dataset.goDown = 'false';
        container.dataset.goLeft = String(placeLeft);
        applyAvatarSidePanelTransform(container, placeLeft ? 'translateX(6px)' : 'translateX(-6px)');
        return true;
    };

    container._expand = () => {
        const alreadyVisible = container.style.display === 'flex' && container.style.opacity !== '0';
        const visibilityRevision = (container._visibilityRevision || 0) + 1;
        container._visibilityRevision = visibilityRevision;
        if (container._expandFrameId) {
            cancelAnimationFrame(container._expandFrameId);
            container._expandFrameId = null;
        }
        if (container._collapseTimeout) { clearTimeout(container._collapseTimeout); container._collapseTimeout = null; }
        if (container._interactionGuardTimer) { clearTimeout(container._interactionGuardTimer); container._interactionGuardTimer = null; }
        if (container._visibilitySettledTimer) { clearTimeout(container._visibilitySettledTimer); container._visibilitySettledTimer = null; }

        container.style.display = 'flex';
        setAvatarPopupPointerBlocked(container, 'sidepanel-hidden', false);
        setAvatarPopupPointerBlocked(container, 'sidepanel-guard', !alreadyVisible, alreadyVisible ? { clearLegacyInlineNone: true } : undefined);
        if (!alreadyVisible) {
            const savedTransition = container.style.transition;
            container.style.transition = 'none';
            container.style.opacity = '0';
            container.style.left = '';
            container.style.right = '';
            container.style.top = '';
            container.style.transform = '';
            void container.offsetHeight;
            container.style.transition = savedTransition;
        }
        const positioned = positionContainerFromAnchor();
        if (!positioned) {
            container.style.opacity = '0';
            container.style.display = 'none';
            setAvatarPopupPointerBlocked(container, 'sidepanel-guard', false);
            setAvatarPopupPointerBlocked(container, 'sidepanel-hidden', true);
            container._visibilityRevision = visibilityRevision + 1;
            dispatchAvatarSidePanelVisibilityChanged(container);
            return false;
        }

        container._expandFrameId = requestAnimationFrame(() => {
            container._expandFrameId = null;
            if (container._visibilityRevision !== visibilityRevision || container.style.display === 'none') {
                return;
            }
            container.style.opacity = '1';
            applyAvatarSidePanelTransform(container, 'none');
            dispatchAvatarSidePanelVisibilityChanged(container);
            scheduleAvatarSidePanelVisibilitySettled(container, visibilityRevision);
            if (alreadyVisible) {
                setAvatarPopupPointerBlocked(container, 'sidepanel-guard', false, { clearLegacyInlineNone: true });
                return;
            }
            const interactionGuardDelay = getInteractionGuardDelay();
            if (interactionGuardDelay > 0) {
                container._interactionGuardTimer = setTimeout(() => {
                    setAvatarPopupPointerBlocked(container, 'sidepanel-guard', false, { clearLegacyInlineNone: true });
                    container._interactionGuardTimer = null;
                }, interactionGuardDelay);
            } else {
                setAvatarPopupPointerBlocked(container, 'sidepanel-guard', false, { clearLegacyInlineNone: true });
            }
        });
        return true;
    };

    container._collapse = () => {
        if (container.style.display === 'none') return;
        container._visibilityRevision = (container._visibilityRevision || 0) + 1;
        const visibilityRevision = container._visibilityRevision;
        if (container._expandFrameId) {
            cancelAnimationFrame(container._expandFrameId);
            container._expandFrameId = null;
        }
        if (container._collapseTimeout) { clearTimeout(container._collapseTimeout); container._collapseTimeout = null; }
        if (container._interactionGuardTimer) { clearTimeout(container._interactionGuardTimer); container._interactionGuardTimer = null; }
        if (container._visibilitySettledTimer) { clearTimeout(container._visibilitySettledTimer); container._visibilitySettledTimer = null; }
        setAvatarPopupPointerBlocked(container, 'sidepanel-guard', false);
        setAvatarPopupPointerBlocked(container, 'sidepanel-hidden', true);
        container.style.opacity = '0';
        applyAvatarSidePanelTransform(container, getAvatarSidePanelExitMotion(container));
        dispatchAvatarSidePanelVisibilityChanged(container);
        container._collapseTimeout = setTimeout(() => {
            if (container._visibilityRevision === visibilityRevision && container.style.opacity === '0') {
                container.style.display = 'none';
                dispatchAvatarSidePanelVisibilityChanged(container);
            }
            container._collapseTimeout = null;
        }, AVATAR_POPUP_ANIMATION_DURATION_MS);
    };

    if (window.AvatarPopupUI && window.AvatarPopupUI.registerSidePanel) {
        window.AvatarPopupUI.registerSidePanel(container);
    }

    return container;
}

/**
 * 附加侧边面板悬停逻辑
 */
function attachSidePanelHover(manager, prefix, anchorEl, sidePanel) {
    const popupEl = sidePanel._popupElement || null;
    const ownerId = popupEl && popupEl.id ? popupEl.id : '';
    let lastPointerPosition = null;
    let isPointerTracking = false;
    const isTutorialHoverDisabled = () => {
        if (window.isInTutorial !== true) {
            return false;
        }

        const sidePanelType = sidePanel && typeof sidePanel.getAttribute === 'function'
            ? (sidePanel.getAttribute('data-neko-sidepanel-type') || '')
            : '';

        return [
            'agent-user-plugin-actions',
            'chat-settings',
            'animation-settings',
            'cat-settings',
            'visit-settings',
            'interval-proactive-chat',
            'interval-proactive-vision',
            'character-settings'
        ].includes(sidePanelType);
    };

    if (ownerId) sidePanel.setAttribute('data-neko-sidepanel-owner', ownerId);

    const rememberPointerPosition = (event) => {
        if (!event || typeof event.clientX !== 'number' || typeof event.clientY !== 'number') return;
        lastPointerPosition = { x: event.clientX, y: event.clientY };
    };

    // 指针离开整个窗口（或窗口失焦）后不会再有 pointermove。清掉记录的位置，
    // 下一次复查就能收起，不必把过渡宽限走完。
    const forgetPointerOnWindowExit = (event) => {
        if (event.type === 'blur' || !event.relatedTarget) lastPointerPosition = null;
    };

    const startPointerTracking = () => {
        if (isPointerTracking) return;
        document.addEventListener('mousemove', rememberPointerPosition, true);
        document.addEventListener('pointermove', rememberPointerPosition, true);
        document.addEventListener('mouseout', forgetPointerOnWindowExit, true);
        window.addEventListener('blur', forgetPointerOnWindowExit);
        isPointerTracking = true;
    };

    const stopPointerTracking = () => {
        if (!isPointerTracking) return;
        document.removeEventListener('mousemove', rememberPointerPosition, true);
        document.removeEventListener('pointermove', rememberPointerPosition, true);
        document.removeEventListener('mouseout', forgetPointerOnWindowExit, true);
        window.removeEventListener('blur', forgetPointerOnWindowExit);
        isPointerTracking = false;
    };
    sidePanel._stopHoverPointerTracking = stopPointerTracking;

    const isHoveringAnchorOrPanel = () => {
        return anchorEl.matches(':hover, :focus-visible') || sidePanel.matches(':hover, :focus-visible')
            || Boolean(sidePanel.querySelector(':focus-visible'));
    };

    const isPointerInTransferBridge = () => {
        if (!lastPointerPosition || sidePanel.style.display === 'none') return false;
        const anchorRect = anchorEl.getBoundingClientRect();
        const panelRect = sidePanel.getBoundingClientRect();
        if (!anchorRect || !panelRect || panelRect.width <= 0 || panelRect.height <= 0) return false;

        const padding = AVATAR_POPUP_HOVER_BRIDGE_PADDING_PX;
        const left = Math.min(anchorRect.left, panelRect.left) - padding;
        const right = Math.max(anchorRect.right, panelRect.right) + padding;
        const top = Math.min(anchorRect.top, panelRect.top) - padding;
        const bottom = Math.max(anchorRect.bottom, panelRect.bottom) + padding;
        return lastPointerPosition.x >= left
            && lastPointerPosition.x <= right
            && lastPointerPosition.y >= top
            && lastPointerPosition.y <= bottom;
    };

    const collapseWithDelay = (delay = AVATAR_POPUP_HOVER_COLLAPSE_DELAY_MS) => {
        if (isTutorialHoverDisabled()) {
            if (sidePanel._hoverCollapseTimer) {
                clearTimeout(sidePanel._hoverCollapseTimer);
                sidePanel._hoverCollapseTimer = null;
            }
            stopPointerTracking();
            return;
        }
        const interactionGuardDelay = typeof sidePanel._getInteractionGuardDelay === 'function'
            ? sidePanel._getInteractionGuardDelay()
            : 0;
        const normalizedDelay = interactionGuardDelay > 0
            ? Math.max(delay, interactionGuardDelay) + 80
            : delay;
        if (sidePanel._hoverCollapseTimer) { clearTimeout(sidePanel._hoverCollapseTimer); sidePanel._hoverCollapseTimer = null; }
        startPointerTracking();
        // 锚点或面板上的 :hover 直接取消收起。过渡缝（锚点和面板包围盒外加
        // 18px）只再维持一小段，方便从按钮移到面板；停在缝里超过这段就收起。
        // 光标停在按钮或面板上时不靠这段宽限续命。
        const bridgeGraceStartedAt = Date.now();
        const attemptCollapse = () => {
            sidePanel._hoverCollapseTimer = null;
            if (!sidePanel.isConnected || sidePanel.style.display === 'none' || isTutorialHoverDisabled()) {
                stopPointerTracking();
                return;
            }
            if (isHoveringAnchorOrPanel()) {
                stopPointerTracking();
                return;
            }
            if (
                isPointerInTransferBridge()
                && Date.now() - bridgeGraceStartedAt < AVATAR_POPUP_HOVER_BRIDGE_GRACE_MS
            ) {
                sidePanel._hoverCollapseTimer = setTimeout(attemptCollapse, AVATAR_POPUP_HOVER_RECHECK_MS);
                return;
            }
            sidePanel._collapse();
            stopPointerTracking();
        };
        sidePanel._hoverCollapseTimer = setTimeout(attemptCollapse, normalizedDelay);
    };

    const expandPanel = () => {
        if (isTutorialHoverDisabled()) return;
        if (window.AvatarPopupUI && window.AvatarPopupUI.collapseOtherSidePanels) {
            window.AvatarPopupUI.collapseOtherSidePanels(sidePanel);
        }
        void document.body.offsetHeight;
        if (sidePanel._hoverCollapseTimer) { clearTimeout(sidePanel._hoverCollapseTimer); sidePanel._hoverCollapseTimer = null; }
        stopPointerTracking();
        sidePanel._expand();
    };
    const collapsePanel = (e) => {
        if (isTutorialHoverDisabled()) return;
        rememberPointerPosition(e);
        const target = e.relatedTarget;
        if (!target || (!anchorEl.contains(target) && !sidePanel.contains(target))) collapseWithDelay();
    };

    anchorEl.addEventListener('mouseenter', expandPanel);
    const focusPanel = () => {
        expandPanel();
        if (isTutorialHoverDisabled()) return;
        sidePanel.querySelector('button, input, select, a[href], [tabindex="0"]')?.focus();
    };
    anchorEl.addEventListener('keydown', (event) => {
        if (event.target !== anchorEl || !['Enter', ' ', 'ArrowRight'].includes(event.key)) return;
        if (event.key !== 'ArrowRight' && anchorEl.getAttribute('role') === 'switch') return;
        event.preventDefault();
        event.stopImmediatePropagation();
        focusPanel();
    }, true);
    sidePanel.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape') return;
        event.preventDefault();
        event.stopPropagation();
        sidePanel._collapse();
        anchorEl.focus();
    });
    anchorEl.addEventListener('focusout', collapsePanel);
    sidePanel.addEventListener('focusout', collapsePanel);
    anchorEl.addEventListener('mousemove', rememberPointerPosition);
    anchorEl.addEventListener('mouseleave', collapsePanel);
    sidePanel.addEventListener('mouseenter', () => {
        expandPanel();
        if (manager.interaction) {
            manager.interaction._isMouseOverButtons = true;
            if (manager.interaction._hideButtonsTimer) { clearTimeout(manager.interaction._hideButtonsTimer); manager.interaction._hideButtonsTimer = null; }
        }
    });
    sidePanel.addEventListener('mouseleave', (e) => {
        collapsePanel(e);
        if (manager.interaction) manager.interaction._isMouseOverButtons = false;
    });
    sidePanel.addEventListener('mousemove', rememberPointerPosition);

    if (popupEl) {
        popupEl.addEventListener('mouseleave', (e) => {
            rememberPointerPosition(e);
            const target = e.relatedTarget;
            if (!target || (!anchorEl.contains(target) && !sidePanel.contains(target))) collapseWithDelay();
        });
        popupEl.addEventListener('mousemove', rememberPointerPosition);
    }
}

/**
 * 创建时间间隔控件
 */
function createIntervalControl(manager, prefix, toggle) {
    const container = document.createElement('div');
    container.className = `${prefix}-interval-control-${toggle.id}`;
    container.setAttribute('data-neko-sidepanel', '');
    container.setAttribute('data-neko-sidepanel-type', `interval-${toggle.id}`);
    Object.assign(container.style, {
        position: 'fixed',
        display: 'none',
        alignItems: 'stretch',
        flexDirection: 'column',
        gap: toggle.id === 'proactive-chat' ? '0' : '6px',
        padding: toggle.id === 'proactive-chat' ? '10px 10px 1px' : '6px 12px',
        fontSize: '12px',
        color: 'var(--neko-popup-text, #333)',
        opacity: '0',
        zIndex: '100001',
        background: 'var(--neko-popup-bg, rgba(255,255,255,0.65))',
        backdropFilter: 'saturate(180%) blur(20px)',
        border: 'var(--neko-popup-border, 1px solid rgba(255,255,255,0.18))',
        borderRadius: '8px',
        boxShadow: 'var(--neko-popup-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 8px 16px rgba(0,0,0,0.08), 0 16px 32px rgba(0,0,0,0.04))',
        transition: 'opacity 0.2s cubic-bezier(0.1, 0.9, 0.2, 1), transform 0.2s cubic-bezier(0.1, 0.9, 0.2, 1)',
        transform: 'translateX(-6px)',
        cursor: 'pointer',
        flexWrap: 'nowrap',
        width: 'max-content',
        maxWidth: 'min(320px, calc(100vw - 24px))'
    });
    setAvatarPopupPointerBlocked(container, 'sidepanel-hidden', true);

    const stopEventPropagation = (e) => {
        if (document.body.classList.contains('neko-model-dragging')) return;
        e.stopPropagation();
    };
    ['pointerdown', 'pointermove', 'pointerup', 'mousedown', 'mousemove', 'mouseup', 'touchstart', 'touchmove', 'touchend'].forEach(evt => {
        container.addEventListener(evt, stopEventPropagation, true);
    });
    container.addEventListener('click', stopEventPropagation);

    const sliderRow = document.createElement('div');
    Object.assign(sliderRow.style, {
        display: 'flex',
        alignItems: 'center',
        gap: '4px',
        width: 'auto',
        marginBottom: toggle.id === 'proactive-chat' ? '8px' : '0'
    });

    const labelKey = toggle.id === 'proactive-chat' ? 'settings.interval.chatIntervalBase' : 'settings.interval.visionInterval';
    const defaultLabel = toggle.id === 'proactive-chat' ? '最低间隔' : '感知间隔';
    const labelText = document.createElement('span');
    labelText.textContent = window.t ? window.t(labelKey) : defaultLabel;
    labelText.setAttribute('data-i18n', labelKey);
    Object.assign(labelText.style, { flexShrink: '0', fontSize: '12px' });

    const slider = document.createElement('input');
    slider.type = 'range';
    slider.id = `${prefix}-${toggle.id}-interval`;
    const minVal = toggle.id === 'proactive-chat' ? 10 : 5;
    slider.min = minVal;
    slider.max = '120';
    slider.step = '5';
    let currentValue = typeof window[toggle.intervalKey] !== 'undefined' ? window[toggle.intervalKey] : toggle.defaultInterval;
    // 后端契约接受 1..3600 秒（utils/preferences.py），预设也会写入低于 UI 默认
    // 下限的合法值（如 frequent 预设 5s，见 main_routers/proactive_router.py）。
    // 滑条边界始终由当前值重新推导而非单向放宽：值超出默认边界时按契约放宽如实
    // 显示，绝不钳制或改写运行时/持久化配置——否则打开设置面板就会把服务端配
    // 置的值静默改回 UI 边界；值回到默认边界内则收回默认边界——否则先填 600 再
    // 改回 100，滑条会一直停在 [10,600]。
    const syncSliderToValue = (numericValue) => {
        if (!Number.isFinite(numericValue)) return;
        slider.min = String(Math.max(1, Math.min(minVal, numericValue)));
        slider.max = String(Math.max(120, Math.min(3600, numericValue)));
        // 契约接受任意 1..3600 整数，值不在 5s 步进格点上（如 121、47）时浏览器
        // 会把 slider.value 吸附到最近格点，显示与滑块再度分叉；此时改用 1s 步进
        // 让该值可被精确表示。按格点值正常保持 5s 拖动手感。
        const sliderShownValue = Math.min(Math.max(numericValue, Number(slider.min)), Number(slider.max));
        slider.step = (sliderShownValue - Number(slider.min)) % 5 === 0 ? '5' : '1';
        slider.value = String(numericValue);
    };
    const numericValue = Number(currentValue);
    if (Number.isFinite(numericValue)) syncSliderToValue(numericValue);
    slider.value = currentValue;
    Object.assign(slider.style, { width: '60px', height: '4px', cursor: 'pointer', accentColor: 'var(--neko-popup-accent, #44b7fe)' });

    // 主动搭话间隔的数值改为可输入框：滑条上限 120s，允许直接键入更大的值
    // （后端契约上限 3600s，见 utils/preferences.py），但不允许低于 10s。
    // 感知间隔保持只读数值展示。
    const intervalEditable = toggle.id === 'proactive-chat';
    const valueDisplay = document.createElement(intervalEditable ? 'input' : 'span');
    if (intervalEditable) {
        valueDisplay.type = 'number';
        valueDisplay.className = `${prefix}-interval-input`;
        valueDisplay.id = `${prefix}-${toggle.id}-interval-input`;
        valueDisplay.min = String(minVal);
        valueDisplay.max = '3600';
        valueDisplay.step = '1';
        valueDisplay.value = currentValue;
        Object.assign(valueDisplay.style, {
            width: '36px',
            textAlign: 'left',
            fontFamily: 'monospace',
            fontSize: '12px',
            flexShrink: '0',
            padding: '0 2px',
            color: 'inherit',
            background: 'transparent',
            border: 'none',
            borderBottom: '1px solid rgba(128,128,128,0.4)',
            outline: 'none'
        });
    } else {
        valueDisplay.textContent = `${currentValue}s`;
        Object.assign(valueDisplay.style, { minWidth: '26px', textAlign: 'right', fontFamily: 'monospace', fontSize: '12px', flexShrink: '0' });
    }
    const valueSuffix = intervalEditable ? document.createElement('span') : null;
    if (valueSuffix) {
        valueSuffix.textContent = 's';
        Object.assign(valueSuffix.style, { fontSize: '12px', flexShrink: '0' });
    }

    const applyIntervalValue = (value) => {
        window[toggle.intervalKey] = value;
        if (typeof window.saveNEKOSettings === 'function') window.saveNEKOSettings();
        console.log(`${toggle.id} 间隔已设置为 ${value} 秒`);
        // 间隔变更后立即重排定时器，让新间隔马上生效
        if (toggle.id === 'proactive-chat' && typeof window.resetProactiveChatBackoff === 'function') {
            window.resetProactiveChatBackoff();
        }
    };

    const commitIntervalInput = () => {
        // 用 valueAsNumber + 整数校验而非 parseInt：type=number 允许 1e2 这类
        // 指数输入（parseInt 会解析成 1），12.5 这类小数也不该被静默截断
        const parsed = valueDisplay.valueAsNumber;
        let value;
        if (Number.isInteger(parsed)) {
            // 用户主动键入的数值：按需求钳到 [下限 10s, 契约上限 3600s]
            value = Math.min(3600, Math.max(minVal, parsed));
        } else {
            // 非法/清空/小数输入：回退为当前生效值并原样显示，不走过界钳制——
            // 当前值可能是低于 UI 下限的合法预设值（如 frequent 预设 5s），回退
            // 后与当前值相等走下方 no-op，不会把预设改写并持久化
            value = Number(window[toggle.intervalKey]);
            if (!Number.isFinite(value)) value = minVal;
        }
        valueDisplay.value = String(value);
        if (Number(value) === Number(window[toggle.intervalKey])) return;
        syncSliderToValue(value);
        applyIntervalValue(value);
    };

    slider.addEventListener('input', () => {
        const text = `${parseInt(slider.value, 10)}`;
        if (intervalEditable) valueDisplay.value = text;
        else valueDisplay.textContent = `${text}s`;
    });
    slider.addEventListener('change', () => {
        const value = parseInt(slider.value, 10);
        // 松手后同样按当前值重推滑条边界，拖回 120 以内时 max 收回默认值
        syncSliderToValue(value);
        applyIntervalValue(value);
    });
    if (intervalEditable) {
        valueDisplay.addEventListener('change', commitIntervalInput);
        valueDisplay.addEventListener('keydown', (e) => {
            // 输入框获得焦点时拦截按键冒泡，避免触发全局快捷键
            e.stopPropagation();
            if (e.key === 'Enter') {
                commitIntervalInput();
                valueDisplay.blur();
            }
        });
    }
    slider.addEventListener('click', (e) => e.stopPropagation());
    slider.addEventListener('mousedown', (e) => e.stopPropagation());

    sliderRow.appendChild(labelText);
    sliderRow.appendChild(slider);
    sliderRow.appendChild(valueDisplay);
    if (valueSuffix) sliderRow.appendChild(valueSuffix);
    container.appendChild(sliderRow);

    if (toggle.id === 'proactive-chat') {
        if (typeof window.createChatModeToggles === 'function') {
            const chatModesContainer = window.createChatModeToggles(prefix);
            container.appendChild(chatModesContainer);
        }
    }

    container._expand = () => {
        if (container.style.display === 'flex' && container.style.opacity !== '0') return;
        const visibilityRevision = (container._visibilityRevision || 0) + 1;
        container._visibilityRevision = visibilityRevision;
        if (container._expandFrameId) {
            cancelAnimationFrame(container._expandFrameId);
            container._expandFrameId = null;
        }
        if (container._collapseTimeout) { clearTimeout(container._collapseTimeout); container._collapseTimeout = null; }
        if (container._visibilitySettledTimer) { clearTimeout(container._visibilitySettledTimer); container._visibilitySettledTimer = null; }

        container.style.display = 'flex';
        setAvatarPopupPointerBlocked(container, 'sidepanel-hidden', false);
        setAvatarPopupPointerBlocked(container, 'sidepanel-guard', true);
        const savedTransition = container.style.transition;
        container.style.transition = 'none';
        container.style.opacity = '0';
        container.style.left = '';
        container.style.right = '';
        container.style.top = '';
        container.style.transform = '';
        void container.offsetHeight;
        container.style.transition = savedTransition;

        const anchor = container._anchorElement;
        if (anchor && window.AvatarPopupUI && window.AvatarPopupUI.positionSidePanel) {
            window.AvatarPopupUI.positionSidePanel(container, anchor);
        }

        container._expandFrameId = requestAnimationFrame(() => {
            container._expandFrameId = null;
            if (container._visibilityRevision !== visibilityRevision || container.style.display === 'none') {
                return;
            }
            setAvatarPopupPointerBlocked(container, 'sidepanel-guard', false, { clearLegacyInlineNone: true });
            container.style.opacity = '1';
            applyAvatarSidePanelTransform(container, 'none');
            dispatchAvatarSidePanelVisibilityChanged(container);
            scheduleAvatarSidePanelVisibilitySettled(container, visibilityRevision);
        });
    };

    container._collapse = () => {
        if (container.style.display === 'none') return;
        container._visibilityRevision = (container._visibilityRevision || 0) + 1;
        const visibilityRevision = container._visibilityRevision;
        if (container._expandFrameId) {
            cancelAnimationFrame(container._expandFrameId);
            container._expandFrameId = null;
        }
        if (container._collapseTimeout) { clearTimeout(container._collapseTimeout); container._collapseTimeout = null; }
        if (container._visibilitySettledTimer) { clearTimeout(container._visibilitySettledTimer); container._visibilitySettledTimer = null; }
        setAvatarPopupPointerBlocked(container, 'sidepanel-guard', false);
        setAvatarPopupPointerBlocked(container, 'sidepanel-hidden', true);
        container.style.opacity = '0';
        applyAvatarSidePanelTransform(container, getAvatarSidePanelExitMotion(container));
        dispatchAvatarSidePanelVisibilityChanged(container);
        container._collapseTimeout = setTimeout(() => {
            if (container._visibilityRevision === visibilityRevision && container.style.opacity === '0') {
                container.style.display = 'none';
                dispatchAvatarSidePanelVisibilityChanged(container);
            }
            container._collapseTimeout = null;
        }, AVATAR_POPUP_ANIMATION_DURATION_MS);
    };

    if (window.AvatarPopupUI && window.AvatarPopupUI.registerSidePanel) {
        window.AvatarPopupUI.registerSidePanel(container);
    }

    document.body.appendChild(container);
    return container;
}

/**
 * 创建圆形指示器和对勾
 */
function createCheckIndicator(manager, prefix) {
    const indicator = document.createElement('div');
    Object.assign(indicator.style, {
        width: '20px',
        height: '20px',
        borderRadius: '50%',
        border: '2px solid var(--neko-popup-indicator-border, #ccc)',
        backgroundColor: 'transparent',
        cursor: 'pointer',
        flexShrink: '0',
        transition: 'all 0.2s ease',
        position: 'relative',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center'
    });

    const checkmark = document.createElement('div');
    checkmark.textContent = '✓';
    Object.assign(checkmark.style, {
        color: '#fff',
        fontSize: '13px',
        fontWeight: 'bold',
        lineHeight: '1',
        opacity: '0',
        transition: 'opacity 0.2s ease',
        pointerEvents: 'none',
        userSelect: 'none'
    });
    indicator.appendChild(checkmark);

    const updateStyle = (checked) => {
        if (checked) {
            indicator.style.backgroundColor = 'var(--neko-popup-accent, #44b7fe)';
            indicator.style.borderColor = 'var(--neko-popup-accent, #44b7fe)';
            checkmark.style.opacity = '1';
        } else {
            indicator.style.backgroundColor = 'transparent';
            indicator.style.borderColor = 'var(--neko-popup-indicator-border, #ccc)';
            checkmark.style.opacity = '0';
        }
    };

    return { indicator, updateStyle };
}

/**
 * 创建Agent开关项
 */
function createToggleItem(manager, prefix, toggle, popup) {
    const usesSliderControl = toggle.controlStyle === 'slider';
    const toggleItem = document.createElement('div');
    toggleItem.className = `${prefix}-toggle-item`;
    if (usesSliderControl) {
        toggleItem.classList.add(`${prefix}-toggle-item-slider`);
    }
    toggleItem.id = `${prefix}-toggle-${toggle.id}`;
    markAvatarPopupActionElement(toggleItem, 'toggle');
    toggleItem.setAttribute('role', 'switch');
    toggleItem.setAttribute('tabIndex', toggle.initialDisabled ? '-1' : '0');
    toggleItem.setAttribute('aria-checked', 'false');
    toggleItem.setAttribute('aria-disabled', toggle.initialDisabled ? 'true' : 'false');

    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.id = `${prefix}-${toggle.id}`;
    Object.assign(checkbox.style, {
        position: 'absolute',
        opacity: '0',
        width: '1px',
        height: '1px',
        overflow: 'hidden'
    });
    checkbox.setAttribute('aria-hidden', 'true');

    if (toggle.initialDisabled) {
        checkbox.disabled = true;
        checkbox.title = window.t ? window.t('settings.toggles.checking') : '查询中...';
        checkbox.setAttribute('data-i18n-title', 'settings.toggles.checking');
    }

    const indicator = document.createElement('div');
    indicator.className = `${prefix}-toggle-indicator`;
    if (usesSliderControl) {
        indicator.classList.add(`${prefix}-toggle-slider`);
    }
    indicator.setAttribute('role', 'presentation');
    indicator.setAttribute('aria-hidden', 'true');

    const checkmark = document.createElement('div');
    checkmark.className = `${prefix}-toggle-checkmark`;
    if (usesSliderControl) {
        checkmark.classList.add(`${prefix}-toggle-thumb`);
    }
    checkmark.textContent = usesSliderControl ? '' : '✓';
    indicator.appendChild(checkmark);

    const label = document.createElement('label');
    label.className = `${prefix}-toggle-label`;
    label.innerText = toggle.label;
    if (toggle.labelKey) label.setAttribute('data-i18n', toggle.labelKey);
    label.htmlFor = `${prefix}-${toggle.id}`;
    toggleItem.setAttribute('aria-label', toggle.label);

    const updateLabelText = () => {
        if (toggle.labelKey && window.t) {
            label.innerText = window.t(toggle.labelKey);
            toggleItem.setAttribute('aria-label', window.t(toggle.labelKey));
        }
    };
    if (toggle.labelKey) {
        toggleItem._updateLabelText = updateLabelText;
    }

    const updateIndicatorStyle = (checked) => {
        if (!usesSliderControl) return;
        const activeColor = 'var(--neko-popup-accent, #44b7fe)';
        indicator.style.backgroundColor = checked
            ? activeColor
            : 'var(--neko-popup-accent-bg, rgba(42, 123, 196, 0.05))';
        indicator.style.borderColor = checked
            ? activeColor
            : 'var(--neko-popup-indicator-border, #ccc)';
        checkmark.style.opacity = '1';
    };

    const updateStyle = () => {
        const isChecked = checkbox.checked;
        toggleItem.setAttribute('aria-checked', isChecked ? 'true' : 'false');
        indicator.setAttribute('aria-checked', isChecked ? 'true' : 'false');
        updateIndicatorStyle(isChecked);
    };

    const updateDisabledStyle = () => {
        const disabled = checkbox.disabled;
        toggleItem.setAttribute('aria-disabled', disabled ? 'true' : 'false');
        toggleItem.setAttribute('tabIndex', disabled ? '-1' : '0');
        toggleItem.style.opacity = disabled ? '0.5' : '1';
        const cursor = disabled ? 'default' : 'pointer';
        [toggleItem, label, indicator].forEach(el => { el.style.cursor = cursor; });
    };

    const updateTitle = () => {
        const title = checkbox.title || '';
        toggleItem.title = title;
        label.title = title;
    };

    checkbox.addEventListener('change', updateStyle);
    updateStyle();
    updateDisabledStyle();
    updateTitle();

    const disabledObserver = new MutationObserver(() => {
        updateDisabledStyle();
        updateTitle();
    });
    disabledObserver.observe(checkbox, { attributes: true, attributeFilter: ['disabled', 'title'] });

    toggleItem.appendChild(checkbox);
    if (usesSliderControl) {
        toggleItem.appendChild(label);
        toggleItem.appendChild(indicator);
    } else {
        toggleItem.appendChild(indicator);
        toggleItem.appendChild(label);
    }
    checkbox._updateStyle = () => {
        updateStyle();
        updateDisabledStyle();
        updateTitle();
    };

    const handleToggle = (e) => {
        if (checkbox.disabled) return;
        if (checkbox._processing) {
            if (Date.now() - (checkbox._processingTime || 0) < 500) { e?.preventDefault(); return; }
        }
        checkbox._processing = true;
        checkbox._processingTime = Date.now();
        checkbox.checked = !checkbox.checked;
        checkbox.dispatchEvent(new Event('change', { bubbles: true }));
        updateStyle();
        setTimeout(() => checkbox._processing = false, 500);
        e?.preventDefault();
        e?.stopPropagation();
    };

    toggleItem.addEventListener('keydown', (e) => {
        if (checkbox.disabled) return;
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            handleToggle(e);
        }
    });

    [toggleItem, indicator, label].forEach(el => el.addEventListener('click', (e) => {
        if (e.target !== checkbox) handleToggle(e);
    }));

    return toggleItem;
}

// 向后兼容旧开关（教程旧布局 / 预览页 / 旧单测）与 NekoSettingsStore 的键映射：
// 已加载 NekoSettingsStore 时读写与业务副作用全部委托给 store，避免在 popup 层重复执行副作用。
const LEGACY_TOGGLE_STORE_KEYS = Object.freeze({
    'merge-messages': { key: 'mergeMessagesEnabled', invertFromToggle: false },
    'focus-mode': { key: 'allowInterrupt', invertFromToggle: true },
    'avatar-reaction-bubble': { key: 'avatarReactionBubbleEnabled', invertFromToggle: false },
    'focus-cognition': { key: 'focusCognitionEnabled', invertFromToggle: false },
    'auto-memory-recall': { key: 'autoMemoryRecallEnabled', invertFromToggle: false },
    'slop-filter': { key: 'slopFilterEnabled', invertFromToggle: false },
    'visit-enabled': { key: 'visitEnabled', invertFromToggle: false },
    'visit-voice': { key: 'visitVoiceEnabled', invertFromToggle: false },
    'proactive-chat': { key: 'proactiveChatEnabled', invertFromToggle: false },
    'proactive-vision': { key: 'proactiveVisionEnabled', invertFromToggle: false },
    'capture-self-ui-mask': { key: 'captureSelfUiMaskEnabled', invertFromToggle: false },
    'screenshot-local-save': { key: 'screenshotLocalSave', invertFromToggle: false },
    'fullscreen-tracking': { key: 'live2dFullscreenTrackingEnabled', invertFromToggle: false },
    'auto-cat': { key: 'autoCatEnabled', invertFromToggle: false },
    'gravity-cat': { key: 'gravityCatEnabled', invertFromToggle: false },
    'cat-audio': { key: 'catAudioEnabled', invertFromToggle: false }
});

function getLegacyToggleStoreBinding(toggle) {
    if (!toggle || !toggle.id) return null;
    const spec = LEGACY_TOGGLE_STORE_KEYS[toggle.id];
    if (!spec) return null;
    const settingsStore = typeof window !== 'undefined' ? window.NekoSettingsStore : null;
    if (!settingsStore || typeof settingsStore.has !== 'function' || !settingsStore.has(spec.key)) {
        return null;
    }
    if (typeof settingsStore.isAvailable === 'function' && !settingsStore.isAvailable(spec.key)) {
        return null;
    }
    return {
        store: settingsStore,
        key: spec.key,
        invert: spec.invertFromToggle ? !toggle.inverted : !!toggle.inverted
    };
}

/**
 * 创建设置开关项（向后兼容入口：供新手教程旧布局、预览页与旧单测使用）
 */
function createSettingsToggleItem(manager, prefix, toggle) {
    const usesSliderControl = toggle.controlStyle === 'slider';
    const toggleItem = document.createElement('div');
    toggleItem.className = `${prefix}-toggle-item`;
    markAvatarPopupActionElement(toggleItem, 'settings-toggle');
    if (toggle.alwaysTinted) {
        toggleItem.classList.add(`${prefix}-toggle-item-static`);
    }
    if (usesSliderControl) {
        toggleItem.classList.add(`${prefix}-toggle-item-slider`);
    }
    toggleItem.id = `${prefix}-toggle-${toggle.id}`;
    toggleItem.setAttribute('role', 'switch');
    toggleItem.setAttribute('tabIndex', '0');
    toggleItem.setAttribute('aria-checked', 'false');
    toggleItem.setAttribute('aria-label', toggle.label);
    if (toggle.tooltipKey) {
        const tooltipText = window.t ? window.t(toggle.tooltipKey) : '';
        if (tooltipText) toggleItem.title = tooltipText;
        toggleItem.setAttribute('data-i18n-title', toggle.tooltipKey);
    }
    Object.assign(toggleItem.style, {
        padding: '8px 12px'
    });

    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.id = `${prefix}-${toggle.id}`;
    Object.assign(checkbox.style, {
        position: 'absolute',
        width: '1px',
        height: '1px',
        padding: '0',
        margin: '-1px',
        overflow: 'hidden',
        clip: 'rect(0, 0, 0, 0)',
        whiteSpace: 'nowrap',
        border: '0'
    });
    checkbox.setAttribute('aria-hidden', 'true');
    checkbox.setAttribute('tabindex', '-1');
    // 这个开关是不是反着显示的（checked = 底层值取反）。弹窗打开时的同步逻辑按它对齐，不再写死在同步代码里。
    checkbox.dataset.nekoInverted = toggle.inverted ? 'true' : 'false';
    if (toggle && toggle.id && LEGACY_TOGGLE_STORE_KEYS[toggle.id]) {
        checkbox.dataset.nekoSetting = LEGACY_TOGGLE_STORE_KEYS[toggle.id].key;
    }

    const initialStoreBinding = getLegacyToggleStoreBinding(toggle);
    if (initialStoreBinding) {
        const rawStoreValue = typeof initialStoreBinding.store.getDisplayState === 'function'
            ? initialStoreBinding.store.getDisplayState(initialStoreBinding.key).value
            : initialStoreBinding.store.get(initialStoreBinding.key);
        if (typeof rawStoreValue === 'boolean') {
            checkbox.checked = initialStoreBinding.invert ? !rawStoreValue : rawStoreValue;
        }
    } else if (toggle.id === 'merge-messages') {
        if (typeof window.mergeMessagesEnabled !== 'undefined') {
            checkbox.checked = window.mergeMessagesEnabled;
        }
    } else if (toggle.id === 'focus-mode' && typeof window.focusModeEnabled !== 'undefined') {
        checkbox.checked = toggle.inverted ? !window.focusModeEnabled : window.focusModeEnabled;
    } else if (toggle.id === 'avatar-reaction-bubble' && typeof window.avatarReactionBubbleEnabled !== 'undefined') {
        checkbox.checked = window.avatarReactionBubbleEnabled;
    } else if (toggle.id === 'focus-cognition' && typeof window.focusCognitionEnabled !== 'undefined') {
        checkbox.checked = window.focusCognitionEnabled;
    } else if (toggle.id === 'auto-memory-recall' && typeof window.autoMemoryRecallEnabled !== 'undefined') {
        checkbox.checked = window.autoMemoryRecallEnabled;
    } else if (toggle.id === 'slop-filter' && typeof window.slopFilterEnabled !== 'undefined') {
        checkbox.checked = window.slopFilterEnabled;
    } else if (toggle.id === 'visit-enabled' && typeof window.visitEnabled !== 'undefined') {
        checkbox.checked = window.visitEnabled;
    } else if (toggle.id === 'visit-voice' && typeof window.visitVoiceEnabled !== 'undefined') {
        checkbox.checked = window.visitVoiceEnabled;
    } else if (toggle.id === 'proactive-chat' && typeof window.proactiveChatEnabled !== 'undefined') {
        checkbox.checked = window.proactiveChatEnabled;
    } else if (toggle.id === 'proactive-vision' && typeof window.proactiveVisionEnabled !== 'undefined') {
        checkbox.checked = toggle.inverted ? !window.proactiveVisionEnabled : window.proactiveVisionEnabled;
    } else if (toggle.id === 'capture-self-ui-mask' && typeof window.captureSelfUiMaskEnabled !== 'undefined') {
        checkbox.checked = window.captureSelfUiMaskEnabled !== false;
    } else if (toggle.id === 'screenshot-local-save') {
        checkbox.checked = screenshotLocalSaveState.available === true && screenshotLocalSaveState.enabled === true;
    } else if (toggle.id === 'fullscreen-tracking' && typeof window.live2dFullscreenTrackingEnabled !== 'undefined') {
        checkbox.checked = window.live2dFullscreenTrackingEnabled;
    } else if (toggle.id === 'auto-cat' && window.nekoAutoGoodbye && typeof window.nekoAutoGoodbye.isAutoCatEnabled === 'function') {
        checkbox.checked = window.nekoAutoGoodbye.isAutoCatEnabled();
    } else if (toggle.id === 'gravity-cat' && window.nekoIdleCat1Playground
        && typeof window.nekoIdleCat1Playground.isGravityCatEnabled === 'function') {
        checkbox.checked = window.nekoIdleCat1Playground.isGravityCatEnabled();
    } else if (toggle.id === 'cat-audio' && window.nekoIdleCatAudio && typeof window.nekoIdleCatAudio.isEnabled === 'function') {
        checkbox.checked = window.nekoIdleCatAudio.isEnabled();
    }

    const indicator = document.createElement('div');
    indicator.className = `${prefix}-toggle-indicator`;
    if (usesSliderControl) {
        indicator.classList.add(`${prefix}-toggle-slider`);
    }
    indicator.setAttribute('role', 'presentation');
    indicator.setAttribute('aria-hidden', 'true');

    const checkmark = document.createElement('div');
    checkmark.className = `${prefix}-toggle-checkmark`;
    if (usesSliderControl) {
        checkmark.classList.add(`${prefix}-toggle-thumb`);
    }
    checkmark.setAttribute('aria-hidden', 'true');
    checkmark.textContent = usesSliderControl ? '' : '✓';
    indicator.appendChild(checkmark);

    const updateIndicatorStyle = (checked) => {
        if (usesSliderControl) {
            const activeColor = 'var(--neko-popup-accent, #44b7fe)';
            indicator.style.backgroundColor = checked
                ? activeColor
                : 'var(--neko-popup-accent-bg, rgba(42, 123, 196, 0.05))';
            indicator.style.borderColor = checked
                ? activeColor
                : 'var(--neko-popup-indicator-border, #ccc)';
            checkmark.style.opacity = '1';
            return;
        }
        if (checked) {
            const activeColor = 'var(--neko-popup-accent, #44b7fe)';
            indicator.style.backgroundColor = activeColor;
            indicator.style.borderColor = activeColor;
            checkmark.style.opacity = '1';
        } else {
            indicator.style.backgroundColor = 'transparent';
            indicator.style.borderColor = 'var(--neko-popup-indicator-border, #ccc)';
            checkmark.style.opacity = '0';
        }
    };

    const label = document.createElement('label');
    label.className = `${prefix}-toggle-label`;
    label.innerText = toggle.label;
    if (toggle.labelKey) {
        label.setAttribute('data-i18n', toggle.labelKey);
    }
    label.style.cursor = 'pointer';
    label.style.userSelect = 'none';
    label.style.fontSize = '13px';
    label.style.color = 'var(--neko-popup-text, #333)';
    label.style.display = 'flex';
    label.style.alignItems = 'center';
    label.style.lineHeight = '1';
    label.style.height = '20px';

    const updateDependentToggleState = () => {
        if (!toggle.dependsOnToggleId) {
            return true;
        }
        const dependencyId = `${prefix}-${toggle.dependsOnToggleId}`;
        const parent = toggleItem.parentElement;
        const dependencyCheckbox = (parent && parent.querySelector(`#${dependencyId}`)) ||
            document.getElementById(dependencyId);
        const dependencyChecked = !!(dependencyCheckbox && dependencyCheckbox.checked && !dependencyCheckbox.disabled);
        checkbox.disabled = !dependencyChecked;
        toggleItem.setAttribute('aria-disabled', dependencyChecked ? 'false' : 'true');
        toggleItem.setAttribute('tabIndex', dependencyChecked ? '0' : '-1');
        toggleItem.style.opacity = dependencyChecked ? '1' : '0.5';
        const cursor = dependencyChecked ? 'pointer' : 'default';
        [toggleItem, indicator, label].forEach(el => { el.style.cursor = cursor; });
        return dependencyChecked;
    };

    const updateStyle = () => {
        const enabledByDependency = updateDependentToggleState();
        const isInteractive = enabledByDependency && !checkbox.disabled;
        const isChecked = checkbox.checked;
        const hovered = typeof toggleItem.matches === 'function' && toggleItem.matches(':hover');
        toggleItem.setAttribute('aria-checked', isChecked ? 'true' : 'false');
        indicator.setAttribute('aria-checked', isChecked ? 'true' : 'false');
        updateIndicatorStyle(isChecked);
        toggleItem.style.background = isInteractive && hovered
            ? (isChecked
                ? 'var(--neko-popup-selected-hover, rgba(68,183,254,0.15))'
                : 'var(--neko-popup-hover-subtle, rgba(68,183,254,0.08))')
            : 'transparent';
    };

    toggleItem._nekoUpdateSettingsToggleStyle = updateStyle;
    updateStyle();

    toggleItem.appendChild(checkbox);
    if (usesSliderControl) {
        toggleItem.appendChild(label);
        toggleItem.appendChild(indicator);
    } else {
        toggleItem.appendChild(indicator);
        toggleItem.appendChild(label);
    }

    toggleItem.addEventListener('mouseenter', () => {
        updateStyle();
    });
    toggleItem.addEventListener('mouseleave', () => {
        updateStyle();
    });

    const handleToggleChange = (isChecked) => {
        updateStyle();

        if (toggle.id === 'screenshot-local-save') {
            void updateScreenshotLocalSaveSetting(isChecked);
            return;
        }

        const activeStoreBinding = getLegacyToggleStoreBinding(toggle);
        if (activeStoreBinding && typeof activeStoreBinding.store.set === 'function') {
            const storeValue = activeStoreBinding.invert ? !isChecked : isChecked;
            const pending = activeStoreBinding.store.set(activeStoreBinding.key, storeValue);
            if (pending && typeof pending.then === 'function') {
                pending.then(() => {
                    const settled = typeof activeStoreBinding.store.getDisplayState === 'function'
                        ? activeStoreBinding.store.getDisplayState(activeStoreBinding.key).value
                        : activeStoreBinding.store.get(activeStoreBinding.key);
                    if (typeof settled === 'boolean') {
                        checkbox.checked = activeStoreBinding.invert ? !settled : settled;
                        updateStyle();
                    }
                }, () => {});
            }
            return;
        }

        if (toggle.id === 'merge-messages') {
            window.mergeMessagesEnabled = isChecked;
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
        } else if (toggle.id === 'focus-mode') {
            const actualValue = toggle.inverted ? !isChecked : isChecked;
            window.focusModeEnabled = actualValue;
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
        } else if (toggle.id === 'avatar-reaction-bubble') {
            window.avatarReactionBubbleEnabled = isChecked;
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
            window.dispatchEvent(new CustomEvent('neko-avatar-reaction-bubble-setting-changed', {
                detail: {
                    enabled: isChecked,
                    timestamp: Date.now()
                }
            }));
        } else if (toggle.id === 'focus-cognition') {
            // 凝神（cognition focus）的 per-user 总开关。关掉后端就进不了 focus
            // （core.py `_focus_inline_decision` 读 focusCognitionEnabled gate），
            // 思考气泡随之不再出现；master 情绪读不受影响。
            window.focusCognitionEnabled = isChecked;
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
        } else if (toggle.id === 'auto-memory-recall') {
            // 文字对话回复前自动想起相关记忆（被动注入）。关掉后后端不再发记忆
            // 检索（main_logic/turn_context.py 读 autoMemoryRecallEnabled），
            // recall_memory 工具不受影响。
            window.autoMemoryRecallEnabled = isChecked;
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
        } else if (toggle.id === 'slop-filter') {
            // 自然表达（slop reduction）总开关。关掉后端 _params 不再改写历史
            // （utils/slop_filter.py 读 slopFilterEnabled gate）。promptOnly，
            // 不影响用户看到的原文。
            window.slopFilterEnabled = isChecked;
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
        } else if (toggle.id === 'visit-enabled') {
            window.visitEnabled = isChecked;
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
            if (window.nekoVisitSettings && typeof window.nekoVisitSettings.onVisitEnabledChanged === 'function') {
                window.nekoVisitSettings.onVisitEnabledChanged(isChecked);
            }
        } else if (toggle.id === 'visit-voice') {
            window.visitVoiceEnabled = isChecked;
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
        } else if (toggle.id === 'proactive-chat') {
            window.proactiveChatEnabled = isChecked;
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
            if (isChecked && typeof window.resetProactiveChatBackoff === 'function') {
                window.resetProactiveChatBackoff();
            } else if (!isChecked && typeof window.stopProactiveChatSchedule === 'function') {
                window.stopProactiveChatSchedule();
            }
            // Proactive vision (voice-call viewing, text-chat screenshots) needs
            // this switch too; acquire the stream on this click, since it was
            // released when the switch went off and later captures never prompt.
            if (isChecked && typeof window.acquireProactiveVisionAfterUserEnable === 'function') {
                window.acquireProactiveVisionAfterUserEnable();
            }
        } else if (toggle.id === 'capture-self-ui-mask') {
            // Read by app-capture-mask.js on every frame; other windows pick
            // it up through the shared settings snapshot (storage event).
            window.captureSelfUiMaskEnabled = isChecked;
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
        } else if (toggle.id === 'screenshot-local-save') {
            void updateScreenshotLocalSaveSetting(isChecked);
        } else if (toggle.id === 'proactive-vision') {
            const visionEnabled = toggle.inverted ? !isChecked : isChecked;
            window.proactiveVisionEnabled = visionEnabled;
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
            if (visionEnabled) {
                // Same click entry as the two switches: it prefetches the screen
                // stream only when something will use it (speech heartbeat or
                // text-chat screenshots), skips an open manual-share picker or
                // a pending acquisition, and sends a frame once it arrives.
                if (typeof window.acquireProactiveVisionAfterUserEnable === 'function') {
                    window.acquireProactiveVisionAfterUserEnable();
                }
                if (typeof window.resetProactiveChatBackoff === 'function') {
                    window.resetProactiveChatBackoff();
                }
                if (typeof window.isRecording !== 'undefined' && window.isRecording
                    && typeof window.canProactiveVisionRunDuringSpeech === 'function'
                    && window.canProactiveVisionRunDuringSpeech() === true) {
                    if (typeof window.startProactiveVisionDuringSpeech === 'function') {
                        window.startProactiveVisionDuringSpeech();
                    }
                }
            } else {
                if (typeof window.releaseProactiveVisionStream === 'function') {
                    window.releaseProactiveVisionStream();
                }
                if (typeof window.stopProactiveChatSchedule === 'function') {
                    if (!window.proactiveChatEnabled) {
                        window.stopProactiveChatSchedule();
                    }
                }
                if (typeof window.stopProactiveVisionDuringSpeech === 'function') {
                    window.stopProactiveVisionDuringSpeech();
                }
            }
        } else if (toggle.id === 'fullscreen-tracking') {
            window.live2dFullscreenTrackingEnabled = isChecked;
            if (window.live2dManager && typeof window.live2dManager.setFullscreenTrackingEnabled === 'function') {
                window.live2dManager.setFullscreenTrackingEnabled(isChecked);
            }
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
        } else if (toggle.id === 'auto-cat') {
            // 「自动变猫」开关：开=启用自动 idle 变猫（默认）。状态由 app-auto-goodbye 自管（独立 localStorage），
            // 不走 saveNEKOSettings 的 server-sync 对话设置管线。
            if (window.nekoAutoGoodbye && typeof window.nekoAutoGoodbye.setAutoCatEnabled === 'function') {
                window.nekoAutoGoodbye.setAutoCatEnabled(isChecked);
            }
        } else if (toggle.id === 'gravity-cat') {
            if (window.nekoIdleCat1Playground
                && typeof window.nekoIdleCat1Playground.setGravityCatEnabled === 'function') {
                window.nekoIdleCat1Playground.setGravityCatEnabled(isChecked);
            }
        } else if (toggle.id === 'cat-audio') {
            if (window.nekoIdleCatAudio && typeof window.nekoIdleCatAudio.setEnabled === 'function') {
                window.nekoIdleCatAudio.setEnabled(isChecked);
            }
        }
    };

    const refreshDependentToggles = () => {
        const parent = toggleItem.parentElement;
        if (!parent) return;
        parent.querySelectorAll(`.${prefix}-toggle-item`).forEach((candidate) => {
            if (!candidate || candidate === toggleItem) return;
            if (typeof candidate._nekoUpdateSettingsToggleStyle === 'function') {
                candidate._nekoUpdateSettingsToggleStyle();
            }
        });
    };

    const performToggle = () => {
        if (checkbox.disabled) {
            return;
        }

        if (checkbox._processing) {
            const elapsed = Date.now() - (checkbox._processingTime || 0);
            if (elapsed < 500) {
                return;
            }
        }

        checkbox._processing = true;
        checkbox._processingTime = Date.now();

        const newChecked = !checkbox.checked;
        checkbox.checked = newChecked;
        handleToggleChange(newChecked);
        refreshDependentToggles();
        checkbox.dispatchEvent(new Event('change', { bubbles: true }));

        const clearProcessing = () => {
            checkbox._processing = false;
            checkbox._processingTime = null;
        };
        setTimeout(clearProcessing, 500);
    };

    toggleItem.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            performToggle();
        }
    });

    toggleItem.addEventListener('click', (e) => {
        if (e.target !== checkbox) {
            e.preventDefault();
            e.stopPropagation();
            performToggle();
        }
    });

    indicator.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        performToggle();
    });

    label.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        performToggle();
    });

    checkbox.updateStyle = updateStyle;

    return toggleItem;
}

/**
 * 创建菜单项
 */
function createMenuItem(manager, prefix, config) {
    const menuItem = document.createElement('div');
    menuItem.className = `${prefix}-popup-item`;
    markAvatarPopupActionElement(menuItem, 'popup-menu');
    menuItem.textContent = config.label;
    if (config.selected) menuItem.classList.add('selected');

    menuItem.addEventListener('click', (e) => {
        e.stopPropagation();
        if (config.onClick) config.onClick();
    });

    return menuItem;
}

/**
 * 应用mixin到Manager原型
 */
const AvatarPopupMixin = {
    apply: function (ManagerProto, prefix, options = {}) {
        ManagerProto._avatarPrefix = prefix;
        ManagerProto._animationDurationMs = options.animationDurationMs || AVATAR_POPUP_ANIMATION_DURATION_MS;

        // 注入CSS
        injectPopupStyles(prefix);

        // 核心方法
        ManagerProto.createPopup = function (buttonId) {
            return createPopup(this, prefix, buttonId);
        };

        ManagerProto._createSettingsPopupContent = function (popup) {
            return createSettingsPopupContent(this, prefix, popup);
        };

        ManagerProto._createSettingsMenuButton = function (config) {
            return createSettingsMenuButton(this, prefix, config);
        };

        ManagerProto._createChatSettingsSidePanel = function (popup) {
            return createChatSettingsSidePanel(this, prefix, popup);
        };

        ManagerProto._createVisitSettingsSidePanel = function (popup) {
            return createVisitSettingsSidePanel(this, prefix, popup);
        };

        ManagerProto._createCatSettingsSidePanel = function (popup) {
            return createCatSettingsSidePanel(this, prefix, popup);
        };

        ManagerProto._createAnimationSettingsSidePanel = function () {
            return createAnimationSettingsSidePanel(this, prefix);
        };

        ManagerProto._createTextGuardSlider = function () {
            return createTextGuardSlider(this, prefix);
        };

        ManagerProto._createSidePanelContainer = function (panelOptions = {}) {
            return createSidePanelContainer(this, prefix, options.sidePanelContainerLayout || panelOptions);
        };

        ManagerProto._attachSidePanelHover = function (anchorEl, sidePanel) {
            return attachSidePanelHover(this, prefix, anchorEl, sidePanel);
        };

        ManagerProto._createIntervalControl = function (toggle) {
            return createIntervalControl(this, prefix, toggle);
        };

        ManagerProto._createCheckIndicator = function () {
            return createCheckIndicator(this, prefix);
        };

        ManagerProto._createToggleItem = function (toggle, popup) {
            return createToggleItem(this, prefix, toggle, popup);
        };

        ManagerProto._createSettingsToggleItem = function (toggle) {
            return createSettingsToggleItem(this, prefix, toggle);
        };

        ManagerProto._createMenuItem = function (item, isSubmenuItem = false) {
            const menuItem = document.createElement('div');
            menuItem.className = `${prefix}-settings-menu-item`;
            menuItem.setAttribute('role', 'button');
            menuItem.tabIndex = 0;
            markAvatarPopupActionElement(menuItem, isSubmenuItem ? 'settings-submenu' : 'settings-menu');
            setAvatarPopupActionDebugMetadata(menuItem, item, isSubmenuItem ? 'settings-submenu' : 'settings-menu');
            var itemAnchorId = createMenuAnchorId(prefix, item && item.id);
            if (itemAnchorId) menuItem.id = itemAnchorId;
            Object.assign(menuItem.style, {
                display: 'flex',
                alignItems: 'center',
                gap: '8px',
                padding: isSubmenuItem ? '6px 12px 6px 36px' : '8px 12px',
                cursor: 'pointer',
                borderRadius: '6px',
                transition: 'background 0.2s ease',
                fontSize: isSubmenuItem ? '12px' : '13px',
                whiteSpace: 'nowrap',
                color: 'var(--neko-popup-text, #333)'
            });

            if (item.icon) {
                const iconImg = document.createElement('img');
                iconImg.src = item.icon;
                iconImg.alt = '';
                iconImg.setAttribute('aria-hidden', 'true');
                Object.assign(iconImg.style, {
                    width: isSubmenuItem ? '18px' : '24px',
                    height: isSubmenuItem ? '18px' : '24px',
                    objectFit: 'contain',
                    flexShrink: '0'
                });
                menuItem.appendChild(iconImg);
            }

            const labelText = document.createElement('span');
            labelText.textContent = (item.labelKey && window.t) ? window.t(item.labelKey) : (item.label || '');
            if (item.labelKey) labelText.setAttribute('data-i18n', item.labelKey);
            Object.assign(labelText.style, {
                display: 'flex',
                alignItems: 'center',
                lineHeight: '1',
                height: isSubmenuItem ? '18px' : '24px'
            });
            menuItem.appendChild(labelText);

            if (item.labelKey) {
                menuItem._updateLabelText = () => {
                    if (window.t) {
                        labelText.textContent = window.t(item.labelKey);
                    }
                };
            }

            menuItem.addEventListener('mouseenter', () => menuItem.style.background = 'var(--neko-popup-hover, rgba(68, 183, 254, 0.1))');
            menuItem.addEventListener('mouseleave', () => menuItem.style.background = 'transparent');

            let isOpening = false;

            menuItem.addEventListener('keydown', (e) => {
                if (e.key !== 'Enter' && e.key !== ' ') return;
                e.preventDefault();
                menuItem.click();
            });

            menuItem.addEventListener('click', (e) => {
                e.stopPropagation();

                if (isOpening) {
                    return;
                }

                if (item.action === 'navigate') {
                    let finalUrl = item.url || item.urlBase;
                    let windowName = `neko_${item.id}`;
                    let features;

                    if ((item.id === `${prefix}-manage` || item.id === 'live2d-manage') && item.urlBase) {
                        const characterName = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
                        finalUrl = `${item.urlBase}?lanlan_name=${encodeURIComponent(characterName)}`;
                        dispatchAvatarPopupNavigateEvent(item, finalUrl, windowName, 'settings-model-manager');
                        window.location.href = finalUrl;
                    } else if (item.id === 'voice-clone' && item.url) {
                        const characterName = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
                        const characterNameForKey = characterName || 'default';
                        finalUrl = `${item.url}?lanlan_name=${encodeURIComponent(characterName)}`;
                        windowName = `neko_voice_clone_${encodeURIComponent(characterNameForKey)}`;

                        const width = 700, height = 750;
                        const left = Math.max(0, Math.floor((screen.width - width) / 2));
                        const top = Math.max(0, Math.floor((screen.height - height) / 2));
                        features = `width=${width},height=${height},left=${left},top=${top},menubar=no,toolbar=no,location=no,status=no,resizable=yes,scrollbars=yes`;

                        isOpening = true;
                        dispatchAvatarPopupNavigateEvent(item, finalUrl, windowName, 'settings-voice-clone');
                        if (typeof window.openOrFocusWindow === 'function') {
                            window.openOrFocusWindow(finalUrl, windowName, features);
                        } else {
                            window.open(finalUrl, windowName, features);
                        }
                        setTimeout(() => { isOpening = false; }, 500);
                    } else {
                        if (isAvatarFramedSettingsWindowUrl(finalUrl)) {
                            if (typeof finalUrl === 'string' && (finalUrl.startsWith('/character_card_manager') || finalUrl.startsWith('/chara_manager'))) {
                                windowName = 'neko_chara_manager';
                            } else if (typeof finalUrl === 'string' && finalUrl.startsWith('/api_key')) {
                                windowName = 'neko_api_key';
                            } else if (typeof finalUrl === 'string' && finalUrl.startsWith('/voice_identity')) {
                                windowName = 'neko_voice_identity';
                            } else if (typeof finalUrl === 'string' && finalUrl.startsWith('/memory_browser')) {
                                windowName = 'neko_memory_browser';
                            } else if (typeof finalUrl === 'string' && finalUrl.startsWith('/emote_maker')) {
                                windowName = 'neko_emote_maker';
                            } else if (typeof finalUrl === 'string' && finalUrl.startsWith('/settings/theme-packages')) {
                                windowName = 'neko_theme_packages';
                            }
                            features = getAvatarNavigationWindowFeatures(finalUrl);
                        }

                        isOpening = true;
                        dispatchAvatarPopupNavigateEvent(item, finalUrl, windowName, 'settings-navigate');
                        if (finalUrl.startsWith('/voice_identity') && window.nekoVoiceEnrollment) {
                            Promise.resolve().then(() => window.nekoVoiceEnrollment.open({ operationId: window.crypto.randomUUID() })).catch(() => {
                                if (typeof window.showStatusToast === 'function') window.showStatusToast(window.t ? window.t('voiceIdentity.inputReason_capture_owner_unavailable') : 'Unable to contact the microphone window.', 5000);
                            }).finally(() => { isOpening = false; });
                            return;
                        }
                        if (typeof window.openOrFocusWindow === 'function') {
                            window.openOrFocusWindow(finalUrl, windowName, features);
                        } else {
                            window.open(finalUrl, windowName, features);
                        }
                        setTimeout(() => { isOpening = false; }, 500);
                    }
                }
            });

            return menuItem;
        };

        // 引导模式下阻止关闭设置弹窗，防止用户误触打断 yui-guide 引导流程
        // （showPopup 切换关闭与 closePopupById 两条路径共用）
        function isTutorialGuardedSettingsClose(buttonId) {
            if (window.isInTutorial === true && buttonId === 'settings') {
                console.log(`[${prefix}] 引导中：阻止关闭设置弹出框`);
                return true;
            }
            return false;
        }

        ManagerProto.isSettingsPopupLayoutStale = function (popup) {
            return isSettingsPopupLayoutStale(popup);
        };

        // 新增的核心方法
        ManagerProto.showPopup = function (buttonId, popup) {
            const isVisible = popup.style.display === 'flex' && !popup._hideTimeoutId;
            const popupUi = window.AvatarPopupUI || null;
            if (typeof popup._showToken !== 'number') popup._showToken = 0;

            if (buttonId === 'agent' && !isVisible) {
                window.dispatchEvent(new CustomEvent('neko-popup-opening'));
            }

            // 面板开着、但套数不对（开着的时候教程开始或结束了）：不关，按打开走一遍，重建内容并重新定位
            const relayout = isVisible && buttonId === 'settings' && isSettingsPopupLayoutStale(popup);
            if (isVisible && !relayout) {
                if (isTutorialGuardedSettingsClose(buttonId)) return;

                // 关闭弹窗
                popup._showToken += 1;
                dispatchAvatarPopupLifecycleEvent('neko-avatar-popup-closing', buttonId, popup, prefix);
                popup.style.opacity = '0';
                const closingOpensLeft = popup.dataset.opensLeft === 'true';
                popup.style.transform = closingOpensLeft ? 'translateX(10px)' : 'translateX(-10px)';
                if (typeof this.updateSeparatePopupTriggerIcon === 'function') {
                    this.updateSeparatePopupTriggerIcon(buttonId, false);
                }
                if (buttonId === 'agent') window.dispatchEvent(new CustomEvent('neko-popup-closed'));

                // 关闭该 popup 所属的所有侧面板
                const closingPopupId = popup.id;
                if (closingPopupId) {
                    document.querySelectorAll(`[data-neko-sidepanel-owner="${closingPopupId}"]`).forEach(panel => {
                        clearAvatarSidePanelHoverState(panel);
                        panel.style.transition = 'none';
                        panel.style.opacity = '0';
                        panel.style.display = 'none';
                        panel.style.transition = '';
                    });
                }

                const hasSeparatePopupTrigger = this._buttonConfigs && this._buttonConfigs.find(c => c.id === buttonId && c.separatePopupTrigger);
                if (!hasSeparatePopupTrigger && typeof this.setButtonActive === 'function') {
                    this.setButtonActive(buttonId, false);
                }

                const hideTimeoutId = setTimeout(() => {
                    finalizePopupClosedState(popup);
                    dispatchAvatarPopupLifecycleEvent('neko-avatar-popup-closed', buttonId, popup, prefix);
                }, this._animationDurationMs);
                popup._hideTimeoutId = hideTimeoutId;
            } else {
                // 打开弹窗
                const showToken = popup._showToken + 1;
                popup._showToken = showToken;
                if (popup._hideTimeoutId) {
                    clearTimeout(popup._hideTimeoutId);
                    popup._hideTimeoutId = null;
                }

                this.closeAllPopupsExcept(buttonId);
                if (buttonId === 'settings') syncSettingsPopupLayout(this, prefix, popup);
                // Self-heal goodbye block token and any legacy inline pointer-events: none
                // without clearing unrelated NekoPointerGate reasons or writing inline auto.
                setAvatarPopupPointerBlocked(popup, 'goodbye', false, { clearLegacyInlineNone: true });
                popup.style.display = 'flex';
                popup.style.opacity = '0';
                popup.style.visibility = 'visible';
                popup.classList.add('is-positioning');
                dispatchAvatarPopupLifecycleEvent('neko-avatar-popup-opening', buttonId, popup, prefix);
                if (typeof this.updateSeparatePopupTriggerIcon === 'function') {
                    this.updateSeparatePopupTriggerIcon(buttonId, true);
                }

                const hasSeparatePopupTrigger = this._buttonConfigs && this._buttonConfigs.find(c => c.id === buttonId && c.separatePopupTrigger);
                if (!hasSeparatePopupTrigger && typeof this.setButtonActive === 'function') {
                    this.setButtonActive(buttonId, true);
                }

                // 预加载图片后定位
                const images = popup.querySelectorAll('img');
                Promise.all(Array.from(images).map(img => img.complete ? Promise.resolve() : new Promise(r => { img.onload = img.onerror = r; setTimeout(r, 100); }))).then(() => {
                    if (popup._showToken !== showToken || popup.style.display !== 'flex') return;
                    void popup.offsetHeight;
                    requestAnimationFrame(() => {
                        if (popup._showToken !== showToken || popup.style.display !== 'flex') return;
                        if (popupUi && typeof popupUi.positionPopup === 'function') {
                            const pos = popupUi.positionPopup(popup, {
                                buttonId,
                                buttonPrefix: `${prefix}-btn-`,
                                triggerPrefix: `${prefix}-trigger-icon-`,
                                rightMargin: 20,
                                bottomMargin: 60,
                                topMargin: 8,
                                gap: 8,
                                // 移动端不为侧面板预留宽度：侧面板此时向下展开（goDown），
                                // 右侧预留 320px 会让 opensLeft 误判把弹窗推出屏幕左缘。
                                // 快捷面板（data-nk-quick）没有侧面板，也不预留，否则她在屏幕中间时面板会被挤到她身上。
                                sidePanelWidth: (buttonId === 'agent'
                                    || (buttonId === 'settings' && !popup.querySelector('[data-nk-quick]')))
                                    && !(typeof window.isMobileWidth === 'function' && window.isMobileWidth()) ? 320 : 0
                            });
                            popup.dataset.opensLeft = String(!!(pos && pos.opensLeft));
                            popup.style.transform = pos && pos.opensLeft ? 'translateX(10px)' : 'translateX(-10px)';
                        }
                        if (popup._showToken !== showToken || popup.style.display !== 'flex') return;
                        popup.style.visibility = 'visible';
                        popup.style.opacity = '1';
                        popup.classList.remove('is-positioning');
                        dispatchAvatarPopupLifecycleEvent('neko-avatar-popup-opened', buttonId, popup, prefix);
                        if (typeof this.updateSeparatePopupTriggerIcon === 'function') {
                            this.updateSeparatePopupTriggerIcon(buttonId);
                        }
                        requestAnimationFrame(() => {
                            if (popup._showToken !== showToken || popup.style.display !== 'flex') return;
                            popup.style.transform = 'translateX(0)';
                        });
                    });
                });
            }

            // 允许系统特定的钩子
            if (typeof this._onPopupShow === 'function') {
                this._onPopupShow(popup, buttonId);
            }
        };

        ManagerProto.closePopupById = function (buttonId) {
            if (!buttonId) return false;
            if (isTutorialGuardedSettingsClose(buttonId)) return false;

            const popup = document.getElementById(`${prefix}-popup-${buttonId}`);
            if (!popup || popup.style.display !== 'flex') return false;

            if (buttonId === 'agent') window.dispatchEvent(new CustomEvent('neko-popup-closed'));
            popup._showToken = (popup._showToken || 0) + 1;
            if (popup._hideTimeoutId) { clearTimeout(popup._hideTimeoutId); popup._hideTimeoutId = null; }

            dispatchAvatarPopupLifecycleEvent('neko-avatar-popup-closing', buttonId, popup, prefix);
            popup.style.opacity = '0';
            const closeOpensLeft = popup.dataset.opensLeft === 'true';
            popup.style.transform = closeOpensLeft ? 'translateX(10px)' : 'translateX(-10px)';

            // 关闭侧面板
            const popupId = popup.id;
            if (popupId) {
                document.querySelectorAll(`[data-neko-sidepanel-owner="${popupId}"]`).forEach(panel => {
                    clearAvatarSidePanelHoverState(panel);
                    panel.style.transition = 'none';
                    panel.style.opacity = '0';
                    panel.style.display = 'none';
                    panel.style.transition = '';
                });
            }

            if (typeof this.updateSeparatePopupTriggerIcon === 'function') {
                this.updateSeparatePopupTriggerIcon(buttonId, false);
            }

            popup._hideTimeoutId = setTimeout(() => {
                finalizePopupClosedState(popup);
                dispatchAvatarPopupLifecycleEvent('neko-avatar-popup-closed', buttonId, popup, prefix);
            }, this._animationDurationMs);

            const hasSeparatePopupTrigger = this._buttonConfigs && this._buttonConfigs.find(c => c.id === buttonId && c.separatePopupTrigger);
            if (!hasSeparatePopupTrigger && typeof this.setButtonActive === 'function') {
                this.setButtonActive(buttonId, false);
            }
            return true;
        };

        ManagerProto.closeAllPopupsExcept = function (currentButtonId) {
            document.querySelectorAll(`[id^="${prefix}-popup-"]`).forEach(popup => {
                const popupId = popup.id.replace(`${prefix}-popup-`, '');
                if (popupId !== currentButtonId && popup.style.display === 'flex') this.closePopupById(popupId);
            });
        };

        ManagerProto.closeAllPopups = function () {
            this.closeAllPopupsExcept(null);
        };

        ManagerProto.closeAllSettingsWindows = function (exceptUrl = null) {
            if (!this._openSettingsWindows) return;
            this._windowCheckTimers = this._windowCheckTimers || {};
            Object.keys(this._openSettingsWindows).forEach(url => {
                if (exceptUrl && url === exceptUrl) return;
                if (this._windowCheckTimers[url]) {
                    clearTimeout(this._windowCheckTimers[url]);
                    delete this._windowCheckTimers[url];
                }
                try { if (this._openSettingsWindows[url] && !this._openSettingsWindows[url].closed) this._openSettingsWindows[url].close(); } catch (_) { }
                delete this._openSettingsWindows[url];
            });
        };

        ManagerProto._createSettingsMenuItems = function (popup) {
            // 角色设置按钮（带侧边面板）
            if (this._characterMenuItems && this._characterMenuItems.length > 0) {
                const charSettingsBtn = this._createSettingsMenuButton({
                    id: 'character',
                    label: window.t ? window.t('settings.menu.characterSettings') : '角色设置',
                    labelKey: 'settings.menu.characterSettings',
                    icon: '/static/icons/character_icon.png'
                });
                popup.appendChild(charSettingsBtn);
                const charSidePanel = this._createCharacterSettingsSidePanel();
                charSidePanel._anchorElement = charSettingsBtn;
                charSidePanel._popupElement = popup;
                this._attachSidePanelHover(charSettingsBtn, charSidePanel);
            }

            const settingsItems = [
                { id: 'api-keys', label: window.t ? window.t('settings.menu.apiKeys') : 'AI 服务', labelKey: 'settings.menu.apiKeys', icon: '/static/icons/api_key_icon.png', action: 'navigate', url: '/api_key' },
            { id: 'voice-identity', label: window.t ? window.t('settings.menu.voiceIdentity') : '声纹身份', labelKey: 'settings.menu.voiceIdentity', icon: '/static/icons/voice_clone_icon.png', action: 'navigate', url: '/voice_identity' },
                { id: 'memory', label: window.t ? window.t('settings.menu.memoryBrowser') : '记忆浏览', labelKey: 'settings.menu.memoryBrowser', icon: '/static/icons/memory_icon.png', action: 'navigate', url: '/memory_browser' },
            ];

            if (document.getElementById('neko-theme-package')) {
                settingsItems.push({ id: 'theme-packages', label: window.t ? window.t('themePackages.title') : '主题包', labelKey: 'themePackages.title', icon: '/static/favicon.ico', action: 'navigate', url: '/settings/theme-packages' });
            }
            settingsItems.forEach(item => {
                const menuItem = this._createMenuItem(item);
                popup.appendChild(menuItem);
                if (item.id === 'voice-identity') {
                    hideAvatarVoiceIdentityEntryWhenDisabled(menuItem);
                }
            });
        };

        ManagerProto.renderScreenSourceList = async function (popup) {
            if (!popup) return false;
            if (typeof window.renderFloatingScreenSourceList === 'function') {
                return window.renderFloatingScreenSourceList(popup);
            }
            const popupId = popup.id;
            const isPopupAvailable = () => {
                if (!popup || !popup.isConnected) return false;
                if (popupId && document.getElementById(popupId) !== popup) return false;
                return popup.style.display === 'flex' && popup.style.opacity !== '0';
            };
            if (!isPopupAvailable()) return false;
            popup.innerHTML = '';

            const desktopProvider = typeof window.getDesktopCaptureProvider === 'function'
                ? window.getDesktopCaptureProvider()
                : null;
            if (!desktopProvider || typeof desktopProvider.getSources !== 'function') {
                const noElectron = document.createElement('div');
                noElectron.textContent = window.t ? window.t('app.screenSource.notAvailable') : '屏幕捕获不可用';
                Object.assign(noElectron.style, { padding: '12px', fontSize: '13px', color: 'var(--neko-popup-text-sub, #666)', textAlign: 'center' });
                popup.appendChild(noElectron);
                return true;
            }

            const loading = document.createElement('div');
            loading.textContent = window.t ? window.t('app.screenSource.loading') : '加载中...';
            Object.assign(loading.style, { padding: '12px', fontSize: '13px', color: 'var(--neko-popup-text-sub, #666)', textAlign: 'center' });
            popup.appendChild(loading);

            try {
                const sources = await desktopProvider.getSources({ types: ['window', 'screen'] });
                if (!isPopupAvailable()) return false;
                popup.innerHTML = '';

                if (!sources || sources.length === 0) {
                    const noSrc = document.createElement('div');
                    noSrc.textContent = window.t ? window.t('app.screenSource.noSources') : '未找到可用源';
                    Object.assign(noSrc.style, { padding: '12px', fontSize: '13px', color: 'var(--neko-popup-text-sub, #666)', textAlign: 'center' });
                    popup.appendChild(noSrc);
                    return true;
                }

                const screens = sources.filter(s => s.id.startsWith('screen:'));
                const windows = sources.filter(s => s.id.startsWith('window:'));

                const createGrid = (title, items) => {
                    if (items.length === 0) return;
                    const header = document.createElement('div');
                    header.textContent = title;
                    Object.assign(header.style, { fontSize: '12px', fontWeight: '600', padding: '4px 8px', color: 'var(--neko-popup-text-sub, #666)' });
                    popup.appendChild(header);

                    const grid = document.createElement('div');
                    Object.assign(grid.style, { display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '8px', padding: '6px' });

                    items.forEach((source, index) => {
                        const displayName = typeof window.getScreenSourceDisplayName === 'function'
                            ? window.getScreenSourceDisplayName(source, index)
                            : source.name;
                        const option = document.createElement('div');
                        option.className = 'screen-source-option';
                        option.dataset.sourceId = source.id;
                        const isSelected = window.appState && source.id === window.appState.selectedScreenSourceId;
                        Object.assign(option.style, {
                            display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '4px',
                            padding: '6px', borderRadius: '6px', cursor: 'pointer',
                            border: '2px solid ' + (isSelected ? '#4f8cff' : 'transparent'),
                            background: isSelected ? 'var(--neko-popup-selected-bg, rgba(68,183,254,0.1))' : 'transparent',
                            transition: 'background 0.15s ease, border-color 0.15s ease'
                        });
                        if (isSelected) option.classList.add('selected');

                        const thumb = document.createElement('img');
                        if (source.thumbnail) {
                            thumb.src = source.thumbnail;
                        }
                        Object.assign(thumb.style, { width: '90px', height: '56px', objectFit: 'contain', borderRadius: '4px', background: 'rgba(0,0,0,0.05)' });
                        thumb.onerror = () => { thumb.style.display = 'none'; };

                        const name = document.createElement('div');
                        name.textContent = displayName || source.name || '';
                        if (source.name) {
                            name.title = source.name;
                            option.title = source.name;
                        }
                        Object.assign(name.style, {
                            fontSize: '11px', textAlign: 'center', maxWidth: '90px',
                            overflow: 'hidden', textOverflow: 'ellipsis', display: '-webkit-box',
                            WebkitLineClamp: '2', WebkitBoxOrient: 'vertical', lineHeight: '1.3'
                        });

                        option.appendChild(thumb);
                        option.appendChild(name);

                        option.addEventListener('mouseenter', () => {
                            if (!option.classList.contains('selected')) {
                                option.style.background = 'rgba(68, 183, 254, 0.1)';
                            }
                        });
                        option.addEventListener('mouseleave', () => {
                            if (!option.classList.contains('selected')) {
                                option.style.background = 'transparent';
                            }
                        });
                        option.addEventListener('click', (e) => {
                            e.stopPropagation();
                            if (typeof window.selectScreenSource === 'function') {
                                window.selectScreenSource(
                                    source.id,
                                    source.name,
                                    displayName,
                                    source.id.startsWith('screen:') ? index : null
                                );
                            }
                        });

                        grid.appendChild(option);
                    });

                    popup.appendChild(grid);
                };

                createGrid(window.t ? window.t('app.screenSource.screens') : '屏幕', screens);
                createGrid(window.t ? window.t('app.screenSource.windows') : '窗口', windows);
                return true;
            } catch (err) {
                if (!isPopupAvailable()) return false;
                popup.innerHTML = '';
                const errDiv = document.createElement('div');
                errDiv.textContent = window.t ? window.t('app.screenSource.loadFailed') : '获取屏幕源失败';
                Object.assign(errDiv.style, { padding: '12px', fontSize: '13px', color: '#ff4d4f', textAlign: 'center' });
                popup.appendChild(errDiv);
                return true;
            }
        };

        ManagerProto.renderMicList = async function (popup) {
            if (!popup) return;
            popup.innerHTML = '';

            const t = window.t || ((k, opt) => k);

            try {
                const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
                stream.getTracks().forEach(track => track.stop());

                const devices = await navigator.mediaDevices.enumerateDevices();
                const audioInputs = devices.filter(device => device.kind === 'audioinput');

                if (audioInputs.length === 0) {
                    const noDev = document.createElement('div');
                    noDev.textContent = window.t ? window.t('microphone.noDevices') : '未检测到麦克风';
                    Object.assign(noDev.style, { padding: '8px', fontSize: '13px', color: 'var(--neko-popup-text-sub, #666)' });
                    popup.appendChild(noDev);
                    return;
                }

                const addOption = (label, deviceId) => {
                    const btn = document.createElement('div');
                    btn.textContent = label;
                    Object.assign(btn.style, {
                        padding: '8px 12px', cursor: 'pointer', fontSize: '13px',
                        borderRadius: '6px', transition: 'background 0.2s',
                        color: 'var(--neko-popup-text, #333)'
                    });

                    btn.addEventListener('mouseenter', () => btn.style.background = 'var(--neko-popup-hover, rgba(68, 183, 254, 0.1))');
                    btn.addEventListener('mouseleave', () => btn.style.background = 'transparent');

                    btn.addEventListener('click', async (e) => {
                        e.stopPropagation();
                        if (deviceId) {
                            try {
                                const response = await fetch('/api/characters/set_microphone', {
                                    method: 'POST',
                                    headers: { 'Content-Type': 'application/json' },
                                    body: JSON.stringify({ microphone_id: deviceId })
                                });

                                if (!response.ok) {
                                    let errorMessage = `HTTP ${response.status}: ${response.statusText}`;
                                    try {
                                        const errorData = await response.json();
                                        errorMessage = errorData.error || errorData.message || errorMessage;
                                    } catch {
                                        try {
                                            const errorText = await response.text();
                                            if (errorText) errorMessage = errorText;
                                        } catch { }
                                    }
                                    if (window.showStatusToast) {
                                        const message = window.t ? window.t('microphone.switchFailed', { error: errorMessage }) : `切换麦克风失败: ${errorMessage}`;
                                        window.showStatusToast(message, 3000);
                                    } else {
                                        console.error('[UI] 切换麦克风失败:', errorMessage);
                                    }
                                    return;
                                }
                                if (window.showStatusToast) {
                                    const message = window.t ? window.t('microphone.switched') : '已切换麦克风 (下一次录音生效)';
                                    window.showStatusToast(message, 2000);
                                }
                            } catch (e) {
                                console.error('[UI] 切换麦克风时发生网络错误:', e);
                                if (window.showStatusToast) {
                                    const message = window.t ? window.t('microphone.networkError') : '切换麦克风失败：网络错误';
                                    window.showStatusToast(message, 3000);
                                }
                            }
                        }
                    });
                    popup.appendChild(btn);
                };

                audioInputs.forEach((device, index) => {
                    const deviceLabel = device.label || (window.t ? window.t('microphone.deviceLabel', { index: index + 1 }) : `麦克风 ${index + 1}`);
                    addOption(deviceLabel, device.deviceId);
                });

            } catch (e) {
                console.error('获取麦克风失败', e);
                const errDiv = document.createElement('div');
                errDiv.textContent = window.t ? window.t('microphone.accessFailed') : '无法访问麦克风';
                popup.appendChild(errDiv);
            }
        };

        // 新增方法连接
        ManagerProto._createCharacterSettingsSidePanel = function () {
            return createCharacterSettingsSidePanel(this, prefix);
        };

        ManagerProto._createSidePanelMenuItem = function (item) {
            return createSidePanelMenuItem(this, prefix, item);
        };

        ManagerProto._createSettingsLinkItem = function (item, popup) {
            return createSettingsLinkItem(this, prefix, item, popup);
        };

        // 存储字符菜单项配置
        if (options.characterMenuItems) {
            ManagerProto._characterMenuItems = options.characterMenuItems;
        }

        // 存储回调函数
        if (options.onQualityChange) {
            ManagerProto._onQualityChange = options.onQualityChange;
        }
        if (options.onMouseTrackingToggle) {
            ManagerProto._onMouseTrackingToggle = options.onMouseTrackingToggle;
        }
        if (options.getMouseTrackingState) {
            ManagerProto._getMouseTrackingState = options.getMouseTrackingState;
        }

        // 允许系统特定的覆盖
        if (options.overrides) {
            Object.assign(ManagerProto, options.overrides);
        }
    }
};

window.AvatarPopupMixin = AvatarPopupMixin;

// 给「设置」窗口（avatar-ui-menu.js）用的两个零件：这两处的显示条件由后端状态决定，逻辑只留在本文件一份。
window.NekoAvatarPopupParts = {
    // 「保存截图到本地」：只在本机直连时显示，开关状态跟后端同步
    attachScreenshotLocalSaveEntry(toggleItem) {
        if (!toggleItem) return;
        toggleItem.setAttribute(SCREENSHOT_LOCAL_SAVE_ENTRY_ATTR, '');
        syncScreenshotLocalSaveEntry(toggleItem);
        void refreshScreenshotLocalSaveToggles();
    },
    // 「声纹身份」：功能关闭且没有录过声纹时隐藏入口
    hideVoiceIdentityEntryWhenDisabled: hideAvatarVoiceIdentityEntryWhenDisabled
};
