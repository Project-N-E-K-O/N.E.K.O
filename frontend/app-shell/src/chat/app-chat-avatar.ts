/**
 * app-chat-avatar.ts — 聊天框内的当前头像预览
 * 依赖：avatar-portrait.js
 */
import type {
    AvatarCrop, AvatarCropResult, AvatarPopupOptions, AvatarScope, AvatarSummary,
    ChatAvatar, ChatAvatarEditor, ChatAvatarState, FollowerRecovery,
} from './avatar-contracts';

interface AvatarPreview extends AvatarSummary {
    captureIdentity?: AvatarScope | null;
    ipcIdentity?: AvatarScope | null;
    ownsIpcIdentity?: () => boolean;
    displayOnly?: boolean;
}

interface FollowerModel {
    name: string;
    revision: number;
    pageRevision: number;
    attempt: number;
    type: string;
    key: string;
    onTypeChange?: FollowerRecovery;
    typeOnlyAttempt?: number;
    lookup?: Promise<void> | null;
}

interface PngtuberIdentity {
    idle_image?: string;
    talking_image?: string;
    layered_metadata?: unknown;
    metadata?: string;
}

interface ModelConfig {
    lanlan_name?: string;
    switch_revision?: number;
    model_type?: string;
    live3d_sub_type?: string;
    model_path?: string;
    pngtuber?: PngtuberIdentity;
    vrm?: string;
    mmd?: string;
}

interface CardDropUpdate {
    name?: string;
    dataUrl?: string;
    characterReferenceDataUrl?: string;
    modelKey?: string;
    modelType?: string;
    modelRevision?: number;
}

type CardDropOptions = Pick<CardDropUpdate, 'modelKey' | 'modelType'> & { scheduleReference?: boolean };
type PreviewStatus = { rememberModel?: boolean; background?: boolean };
type PortraitRect = Partial<AvatarCrop> & { width?: number; height?: number };
type CropperSession = { finish(accepted: boolean): void };

interface CaptureResult {
    dataUrl: string;
    modelType?: string;
    sourceDataUrl?: string;
    cropRectPixels?: PortraitRect;
}

interface CaptureMessage extends Partial<CaptureResult> {
    action: string;
    requestId: string;
    error?: boolean | string;
    reason?: string;
}

interface CropSource {
    sourceDataUrl: string;
    cropRectPixels?: PortraitRect | null;
    sourceWidth: number;
    sourceHeight: number;
    modelType?: string;
    cacheKey: string;
    modelRevision: number;
}

type CropperOptions = Partial<Pick<CropSource, 'modelType' | 'cacheKey' | 'modelRevision'>> & {
    onStatus?(message: string): void;
    recaptureFn?(): Promise<CropSource>;
};
type CropDrag = { startX: number; startY: number; ox: number; oy: number } & (
    | { type: 'resize'; osize: number; handle: string }
    | { type: 'move' }
);

interface AvatarElements {
    avatarPreviewButton?: HTMLElement | null;
    avatarPreviewHeaderButton?: HTMLElement | null;
    chatAvatarPreviewCard?: HTMLElement | null;
    chatAvatarPreviewStatus?: HTMLElement | null;
    chatAvatarPreviewNote?: HTMLElement | null;
    chatAvatarPreviewImageShell?: HTMLElement | null;
    chatAvatarPreviewImage?: HTMLImageElement | null;
    chatAvatarPreviewPlaceholder?: HTMLElement | null;
    chatAvatarPreviewRefreshButton?: HTMLButtonElement | null;
    chatAvatarPreviewCloseButton?: HTMLElement | null;
}

// The Pet owns model rendering. Chat and full-chat hosts can receive the same
// portrait over IPC or a broadcast channel without loading any local renderer.
interface AvatarHost extends Pick<Window, 'location' | 'innerWidth' | 'innerHeight' |
    'requestAnimationFrame' | 'cancelAnimationFrame' | 'setTimeout' |
    'addEventListener' | 'removeEventListener' | 'dispatchEvent'> {
    AbortSignal?: typeof AbortSignal;
    appState: {
        dom: AvatarElements;
        _switchAttemptCounter?: number;
        _currentSwitchAttemptId?: number;
        _committedChatScopeAttempt?: number;
        _committedChatScopeRevision?: number;
        _pendingCatgirlSwitch?: { newCatgirl: string; switchRevision?: number };
        isSwitchingCatgirl?: boolean;
    };
    appChatAvatar?: ChatAvatar;
    appChatAvatarState?: ChatAvatarState;
    appChatAvatarEditor: ChatAvatarEditor;
    appInterpage?: { nekoBroadcastChannel?: BroadcastChannel };
    safeT?(key: string, fallback: string): string;
    t?(key: string, fallback: string): string;
    showStatusToast?(message: string, duration: number): void;
    // `lanlan_config` / `lanlan_config.lanlan_name` are legacy names for the current
    // character's config and name. The desktop shell reads them, so they stay as they are.
    lanlan_config: ModelConfig;
    avatarPortrait?: {
        normalizeModelType?(): string;
        capture?(options: {
            width: number; height: number; padding: number; shape: string;
            radius?: number; background: string; cropMode?: string;
            includeDataUrl: boolean; includeSourceDataUrl?: boolean;
        }): Promise<CaptureResult>;
    };
    pngtuberManager?: { config?: PngtuberIdentity };
    vrmManager?: { currentModel?: { url?: string } };
    vrmModel?: string;
    mmdManager?: { currentModel?: { url?: string } };
    mmdModel?: string;
    live2dManager?: {
        _lastLoadedModelPath?: string;
        onModelLoaded?(model: unknown, modelPath: string): void;
    };
    cubism4Model?: string;
    __NEKO_MULTI_WINDOW__?: boolean;
    __nekoRequestCharacterReference?(): void;
    __nekoRequestAvatarPreview?(): void;
    restorePendingIpcAvatar?(): void;
    __nekoPendingTutorialChatIdentity?: { active: boolean; avatarDataUrl?: string; modelType?: string };
}

declare const window: AvatarHost;
declare const lanlan_config: ModelConfig;

export function init(): void {
    'use strict';

    const mod = {} as ChatAvatar;
    const S = window.appState;

    let isCapturing = false;
    let pendingAutoCapture = false;
    let activeCaptureToken = 0;
    let activeCaptureCardVisible = false;
    // A startup IPC thumbnail has no request ID. Keep manual crop feedback
    // tied to this popup, role and model even after its source request settles.
    let manualPreview: {
        token: number;
        modelRevision: number;
        identity: AvatarScope;
        sourceRequested: boolean;
    } | null = null;
    let cachedPreview: AvatarPreview | null = null;
    let cachedCharacterReference: AvatarSummary & { modelRevision: number } | null = null;
    let pendingCharacterReference: Promise<string> | null = null;
    let pendingCharacterReferenceCacheKey = '';
    let pendingCharacterReferenceRevision = 0;
    let characterReferenceRetryTimer: ReturnType<typeof setTimeout> | null = null;
    let characterReferenceRetryAttempts = 0;
    let characterReferenceRetryCacheKey = '';
    let autoCaptureTimer: ReturnType<typeof setTimeout> | null = null;
    let lastScheduledCacheKey = '';
    let cardDropModelRevision = Date.now();
    let pngtuberModelLoading = false;
    let pngtuberModelLoadToken = 0;
    // 多窗口模式：由 IPC 从 Pet 窗口注入的头像（/chat 页面无本地模型）
    let externalAvatarDataUrl = '';
    let externalAvatarModelType = '';
    let externalAvatarPreview: AvatarPreview | null = null;
    let committedBroadcastAvatarScope: AvatarScope | null = null;
    let restoredOwnerBroadcastScope: { scope: AvatarScope; pageRevision?: number; attempt?: number } | null = null;
    let followerCommittedModel: FollowerModel | null = null;
    // 新手教程期间的临时头像覆盖：只驻留内存，不写入用户角色头像缓存。
    let tutorialAvatarOverrideDataUrl = '';
    let tutorialAvatarOverrideModelType = '';
    // Retain model feedback while the popup displays a custom avatar or draft.
    let modelPreviewStatus = '';

    const STORAGE_PREFIX = 'neko_avatar:';
    const CHARACTER_REFERENCE_CAPTURE_OPTIONS = {
        width: 768,
        height: 1024,
        padding: 0.08,
        shape: 'square',
        background: 'transparent',
        cropMode: 'portrait',
        includeDataUrl: true
    };
    const CHARACTER_REFERENCE_RETRY_LIMIT = 30;
    const CHARACTER_REFERENCE_RETRY_BASE_MS = 1200;
    const CHARACTER_REFERENCE_RETRY_MAX_MS = 8000;

    function translateLabel(key: string, fallback: string) {
        if (typeof window.safeT === 'function') {
            return window.safeT(key, fallback);
        }
        if (typeof window.t === 'function') {
            return window.t(key, fallback);
        }
        return fallback;
    }

    function getErrorMessage(error: unknown) {
        const message = (error as { message?: string } | null)?.message;
        return message || String(error || '');
    }

    // ——— per-character localStorage ———

    function getCurrentCharacterKey() {
        var name = window.lanlan_config && window.lanlan_config.lanlan_name;
        return name ? STORAGE_PREFIX + name : '';
    }

    function saveToStorage(preview: AvatarPreview) {
        // A capture can finish after a mirrored IPC portrait arrives.
        if (isCardDropIdentityFollowerWindow()) return;
        var key = getCurrentCharacterKey();
        if (!key) return;
        try {
            localStorage.setItem(key, JSON.stringify({
                dataUrl: preview.dataUrl,
                modelType: preview.modelType,
                capturedAt: preview.capturedAt,
                cacheKey: preview.cacheKey || ''
            }));
        } catch (_) { /* quota exceeded — 静默失败 */ }
    }

    function loadFromStorage(): AvatarPreview | null {
        var key = getCurrentCharacterKey();
        if (!key) return null;
        try {
            var raw = localStorage.getItem(key);
            if (!raw) return null;
            const parsed: AvatarSummary | null = JSON.parse(raw);
            const storedKey = parsed?.cacheKey;
            const cacheKey = parsed?.modelType === 'vrm' && typeof storedKey === 'string' && storedKey.startsWith('vrm:')
                ? vrmCacheKey(storedKey.slice(4)) : storedKey;
            if (parsed?.dataUrl && cacheKey && cacheKey === getCurrentModelCacheKey()) {
                return { ...parsed, cacheKey };
            }
        } catch (_) { /* 损坏数据 — 忽略 */ }
        return null;
    }

    /** 清除已不存在的角色的头像缓存（fire-and-forget） */
    function purgeOrphanedAvatars() {
        // 清理旧版单 key 缓存
        try { localStorage.removeItem('neko_chat_avatar_cache'); } catch (_) {}

        fetch('/api/characters')
            .then(function (res) { return res.json(); })
            .then(function (data) {
                var validNames = new Set();
                var catgirls = data && data['\u732b\u5a18'];  // 猫娘
                if (catgirls && typeof catgirls === 'object') {
                    Object.keys(catgirls).forEach(function (n) { validNames.add(n); });
                }
                for (var i = localStorage.length - 1; i >= 0; i--) {
                    var k = localStorage.key(i);
                    if (k && k.indexOf(STORAGE_PREFIX) === 0) {
                        var charName = k.slice(STORAGE_PREFIX.length);
                        if (!validNames.has(charName)) {
                            localStorage.removeItem(k);
                        }
                    }
                }
            })
            .catch(function () { /* 静默失败 */ });
    }

    function normalizeModelLabel(modelType: string) {
        const type = String(modelType || '').toLowerCase();
        if (type === 'pngtuber') return 'PNGTuber';
        if (type === 'vrm') return 'VRM';
        if (type === 'mmd') return 'MMD';
        return 'Live2D';
    }

    // 当前打开弹窗的触发按钮（用于定位 + 激活态）
    let activeTrigger: HTMLElement | null = null;

    function clearTriggerActive() {
        if (activeTrigger) {
            activeTrigger.classList.remove('is-active');
        }
        activeTrigger = null;
    }

    /**
     * 计算并设置弹窗相对触发按钮的位置。
     * 默认在按钮下方右对齐；空间不足时翻转到上方；始终限制在视口内。
     */
    function positionPopupNearTrigger(popup: HTMLElement, trigger?: HTMLElement | null) {
        const margin = 8;
        const viewportW = window.innerWidth;
        const viewportH = window.innerHeight;

        // 把弹窗移到不可见区域做精准尺寸测量，临时关闭 transform 以便 offsetWidth 反映真实布局尺寸
        popup.style.left = '-9999px';
        popup.style.top = '-9999px';
        popup.style.transform = 'none';
        popup.style.transformOrigin = '';

        const popupW = popup.offsetWidth || 320;
        const popupH = popup.offsetHeight || 220;

        // 恢复 transform：is-visible 切换时才播放动画；此时清回空字符串，让 CSS 规则生效
        popup.style.transform = '';

        let anchorRect = null;
        if (trigger && typeof trigger.getBoundingClientRect === 'function') {
            anchorRect = trigger.getBoundingClientRect();
        }

        // 无触发按钮（例如通过 API 直接调用）：居中显示
        if (!anchorRect || (anchorRect.width === 0 && anchorRect.height === 0)) {
            const left = Math.max(margin, Math.round((viewportW - popupW) / 2));
            const top = Math.max(margin, Math.round((viewportH - popupH) / 2));
            popup.style.left = left + 'px';
            popup.style.top = top + 'px';
            popup.style.transformOrigin = 'center center';
            return;
        }

        // 优先：按钮下方右对齐
        let top = anchorRect.bottom + margin;
        let openUpward = false;
        if (top + popupH > viewportH - margin && anchorRect.top - margin - popupH >= margin) {
            top = anchorRect.top - margin - popupH;
            openUpward = true;
        }
        top = Math.max(margin, Math.min(top, viewportH - popupH - margin));

        let left = anchorRect.right - popupW;
        left = Math.max(margin, Math.min(left, viewportW - popupW - margin));

        popup.style.left = left + 'px';
        popup.style.top = top + 'px';
        popup.style.transformOrigin = openUpward ? 'bottom right' : 'top right';
    }

    // 退场过渡 fallback（略大于 CSS 里 opacity/transform transition 的最长时长 0.18s）
    const HIDE_TRANSITION_FALLBACK_MS = 220;
    let pendingHideTimer: number | null = null;
    let pendingHideHandler: (() => void) | null = null;
    let pendingShowRaf: number | null = null;

    function cancelPendingShow() {
        if (pendingShowRaf) {
            window.cancelAnimationFrame(pendingShowRaf);
            pendingShowRaf = null;
        }
    }

    function cancelPendingHide(card: HTMLElement) {
        if (pendingHideTimer) {
            clearTimeout(pendingHideTimer);
            pendingHideTimer = null;
        }
        if (card && pendingHideHandler) {
            card.removeEventListener('transitionend', pendingHideHandler);
        }
        pendingHideHandler = null;
    }

    function setPreviewVisible(visible: boolean, trigger?: HTMLElement | null) {
        const card = S.dom.chatAvatarPreviewCard;
        if (!card) return;

        if (visible) {
            // 进场前把可能残留的退场监听清干净，避免刚打开又被 finalize 为 hidden
            cancelPendingHide(card);
            // 也清掉可能排队但尚未执行的进场 rAF，确保 is-visible 只被加一次
            cancelPendingShow();

            // 切换触发按钮的激活态
            if (activeTrigger && activeTrigger !== trigger) {
                activeTrigger.classList.remove('is-active');
            }
            activeTrigger = trigger || activeTrigger || null;
            if (activeTrigger) {
                activeTrigger.classList.add('is-active');
            }

            card.hidden = false;
            positionPopupNearTrigger(card, activeTrigger);
            // 触发进入动画（下一帧应用 is-visible）
            pendingShowRaf = window.requestAnimationFrame(function () {
                pendingShowRaf = null;
                // 守卫：如果这一帧之前已被切换到隐藏状态，就不要再加回 is-visible
                if (card.hidden) return;
                card.classList.add('is-visible');
                const upload = document.getElementById('chat-avatar-upload');
                if (upload && !cropperState && !window.appChatAvatarEditor?.getState().editing) upload.focus();
            });
        } else {
            window.appChatAvatarEditor?.cancel();
            // A running capture still finishes and caches in the background; it just stops driving the popup.
            activeCaptureCardVisible = false;
            const resumeAuto = manualPreviewOwnsPopup() && !hasUsableCachedPreview();
            manualPreview = null;
            if (resumeAuto) scheduleAutoCapture('manual-preview-closed');
            // 已经隐藏或正在隐藏 → 幂等退出
            if (card.hidden) return;
            if (pendingHideHandler) return;
            // 关键：关闭时先取消任何尚未执行的进场 rAF，否则它会把 is-visible 加回来
            cancelPendingShow();
            closeCropperIfOpen();

            card.classList.remove('is-visible');
            const previousTrigger = activeTrigger;
            clearTriggerActive();
            if (previousTrigger && typeof previousTrigger.focus === 'function') previousTrigger.focus();

            const finalizeHide = function () {
                if (pendingHideTimer) {
                    clearTimeout(pendingHideTimer);
                    pendingHideTimer = null;
                }
                card.removeEventListener('transitionend', finalizeHide);
                pendingHideHandler = null;
                // 可能在等待过渡期间又被重新打开；若已重新可见则不要强制 hidden
                if (!card.classList.contains('is-visible')) {
                    card.hidden = true;
                }
            };

            pendingHideHandler = finalizeHide;
            card.addEventListener('transitionend', finalizeHide);
            pendingHideTimer = window.setTimeout(finalizeHide, HIDE_TRANSITION_FALLBACK_MS);
        }
    }

    function setLoadingState(loading: boolean) {
        const legacyButton = S.dom.avatarPreviewButton;
        const headerButton = S.dom.avatarPreviewHeaderButton;
        const refreshButton = S.dom.chatAvatarPreviewRefreshButton;
        [legacyButton, headerButton].forEach(function (btn) {
            if (!btn) return;
            btn.classList.toggle('is-loading', loading);
            if (loading) {
                btn.setAttribute('aria-busy', 'true');
            } else {
                btn.removeAttribute('aria-busy');
            }
        });
        if (refreshButton) {
            refreshButton.disabled = loading;
        }
    }

    function setPreviewStatus(text: string, options: PreviewStatus = {}) {
        if (options.rememberModel !== false) modelPreviewStatus = text;
        // Background model progress is remembered but never replaces an open cropper's title.
        if (options.background && cropperState) return;
        if (S.dom.chatAvatarPreviewStatus) {
            const candidate = window.appChatAvatarEditor?.getCandidateDataUrl();
            const custom = window.appChatAvatarState?.getDataUrl();
            S.dom.chatAvatarPreviewStatus.textContent = !cropperState && candidate
                ? translateLabel('chatAvatar.custom.ready', '图片待保存')
                : !cropperState && custom && !window.appChatAvatarEditor?.getState().editing
                    ? translateLabel('chatAvatar.custom.custom', '自定义头像') : text;
        }
    }

    function setPreviewNote(text: string) {
        if (S.dom.chatAvatarPreviewNote) {
            S.dom.chatAvatarPreviewNote.textContent = text;
        }
    }

    function setPreviewImage(dataUrl: string) {
        // Candidate previews belong only to this popup; persisted display avatars never enter model caches.
        const candidate = window.appChatAvatarEditor?.getCandidateDataUrl();
        const custom = window.appChatAvatarState?.getDataUrl();
        dataUrl = tutorialAvatarOverrideDataUrl
            || candidate
            || custom
            || dataUrl;
        // Keep the model note intact for restore/cancel; backend editing errors
        // are rendered independently in chat-avatar-custom-status.
        if (S.dom.chatAvatarPreviewNote) S.dom.chatAvatarPreviewNote.hidden = !!(candidate || custom);
        const image = S.dom.chatAvatarPreviewImage;
        const placeholder = S.dom.chatAvatarPreviewPlaceholder;
        const shell = S.dom.chatAvatarPreviewImageShell;
        if (!image || !placeholder || !shell) return;

        if (dataUrl) {
            image.src = dataUrl;
            image.hidden = false;
            placeholder.hidden = true;
            shell.classList.remove('is-empty');
            return;
        }

        image.hidden = true;
        image.removeAttribute('src');
        placeholder.hidden = false;
        shell.classList.add('is-empty');
    }

    function getCurrentModelType() {
        if (typeof window.avatarPortrait?.normalizeModelType === 'function') {
            return window.avatarPortrait.normalizeModelType();
        }
        return modelTypeFromConfig(window.lanlan_config);
    }

    function modelTypeFromConfig(config: ModelConfig) {
        const modelType = String(config?.model_type || '').toLowerCase();
        if (modelType === 'pngtuber') return 'pngtuber';
        if (modelType === 'live3d') {
            const subType = String(config.live3d_sub_type || '').toLowerCase();
            if (subType === 'mmd') return 'mmd';
            if (subType === 'vrm') return 'vrm';
        }
        if (modelType === 'vrm') return 'vrm';
        if (modelType === 'mmd') return 'mmd';
        return 'live2d';
    }

    function getCurrentModelCacheKey() {
        const modelType = getCurrentModelType();
        if (followerCommittedModel) {
            return followerCommittedModel.name === window.lanlan_config?.lanlan_name &&
                followerCommittedModel.type === modelType && followerCommittedModel.key
                ? followerCommittedModel.key : modelType + ':';
        }
        if (modelType === 'pngtuber') {
            const runtimeConfig = window.pngtuberManager?.config;
            return runtimeConfig ? pngtuberCacheKey(runtimeConfig, true) : pngtuberCacheKey(window.lanlan_config?.pngtuber);
        }
        if (modelType === 'vrm') {
            return vrmCacheKey(
                window.vrmManager?.currentModel?.url ||
                window.vrmModel ||
                window.lanlan_config?.vrm ||
                ''
            );
        }
        if (modelType === 'mmd') {
            return 'mmd:' + String(
                window.mmdManager?.currentModel?.url ||
                window.mmdModel ||
                window.lanlan_config?.mmd ||
                ''
            );
        }
        return 'live2d:' + String(
            window.live2dManager?._lastLoadedModelPath ||
            window.cubism4Model ||
            ''
        );
    }

    function vrmCacheKey(value: unknown) {
        const path = String(value || '');
        // Only reconcile the five characters Python quote escapes and encodeURIComponent leaves raw.
        // Do not parse or rewrite URL syntax or use the cache key to load a model.
        const local = /^\/(?:user_vrm|static\/vrm|workshop)\//.test(path) &&
            !/[?#\\]|%(?![\da-f]{2})|%2f|%5c|\/(?:\.|%2e){1,2}(?:\/|$)/i.test(path);
        return 'vrm:' + (local ? path.replace(/[!'()*]/g, char =>
            '%' + char.charCodeAt(0).toString(16).toUpperCase()) : path);
    }

    function pngtuberCacheKey(config?: PngtuberIdentity, rendererNormalized = false) {
        const imageIdentity = rendererNormalized ? normalizeModelIdentityPart : pngtuberIdentityPath;
        const idleImage = imageIdentity(config?.idle_image);
        const layered = config?.layered_metadata;
        let layeredMetadata = normalizeModelIdentityPart(layered);
        if (!rendererNormalized && (!layered || typeof layered === 'string')) {
            // Chat does not load the renderer: match its path rules only for raw identity fields.
            const metadataPath = pngtuberIdentityPath(layered || (idleImage && config?.metadata));
            const directory = idleImage.split('/').slice(0, -1).join('/');
            layeredMetadata = metadataPath && directory && !metadataPath.startsWith('/') && !/^https?:\/\//i.test(metadataPath)
                ? directory + '/' + metadataPath : metadataPath;
        }
        const identity = {
            layeredMetadata,
            idleImage,
            talkingImage: imageIdentity(config?.talking_image) || idleImage
        };
        return 'pngtuber:' + (Object.values(identity).some(Boolean) ? JSON.stringify(identity) : '');
    }

    function pngtuberIdentityPath(value: unknown) {
        const path = typeof value === 'string' ? value.trim() : '';
        return path === 'undefined' || path === 'null' ? '' : path.replace(/\\/g, '/');
    }

    function normalizeModelIdentityPart(value: unknown) {
        if (value === undefined || value === null) return '';
        if (value && typeof value === 'object') {
            try {
                return JSON.stringify(value, function (_key, nestedValue) {
                    if (!nestedValue || typeof nestedValue !== 'object' || Array.isArray(nestedValue)) {
                        return nestedValue;
                    }
                    return Object.keys(nestedValue).sort().reduce(function (sorted: Record<string, unknown>, key) {
                        sorted[key] = nestedValue[key];
                        return sorted;
                    }, {});
                });
            } catch (_) {}
        }
        return String(value || '');
    }

    function appendCardDropModelIdentity(body: CardDropUpdate, options: CardDropOptions = {}) {
        const modelType = options.modelType || getCurrentModelType();
        const modelKey = Object.prototype.hasOwnProperty.call(options, 'modelKey')
            ? String(options.modelKey || '')
            : getCurrentModelCacheKey();
        if (modelType) {
            body.modelType = modelType;
            body.modelKey = modelKey && !modelKey.endsWith(':') ? modelKey : '';
            body.modelRevision = cardDropModelRevision;
        }
        return body;
    }

    function isCardDropIdentityFollowerWindow() {
        const pathname = String(window.location?.pathname || '');
        return /^\/chat(?:_full)?(?:\/|$)/.test(pathname);
    }

    function getFollowerPreviewIdentity(modelKey: string): AvatarScope | null {
        const {lanlan_name: name, switch_revision: revision} = window.lanlan_config || {};
        return isCardDropIdentityFollowerWindow() && name ? {name, revision: revision || 0, modelKey} : null;
    }

    function advanceCardDropModelRevision() {
        cardDropModelRevision = Math.max(cardDropModelRevision + 1, Date.now());
    }

    function hasUsableCachedPreview() {
        return !!(
            cachedPreview &&
            cachedPreview.dataUrl &&
            cachedPreview.cacheKey &&
            cachedPreview.cacheKey === getCurrentModelCacheKey() &&
            getExternalAvatarScope(cachedPreview) !== 'stale'
        );
    }

    function getExternalAvatarScope(preview: Pick<AvatarPreview, 'captureIdentity' | 'ipcIdentity' | 'ownsIpcIdentity'> | null) {
        if (preview?.ownsIpcIdentity && !preview.ownsIpcIdentity()) return 'stale';
        const scope = preview?.ipcIdentity || preview?.captureIdentity;
        if (!scope) return 'unverified';
        const config = window.lanlan_config;
        if (scope.name !== config?.lanlan_name || scope.revision !== (config.switch_revision || 0)) return 'stale';
        if (scope.modelKey.endsWith(':')) return 'unverified';
        return scope.modelKey === getCurrentModelCacheKey() ? 'current' : 'stale';
    }

    function modelPreviewForDisplay(currentOnly = false) {
        const cacheScope = getExternalAvatarScope(cachedPreview);
        if (cachedPreview?.dataUrl && (cacheScope === 'current' || (!currentOnly && cacheScope === 'unverified'))) {
            return cachedPreview;
        }
        const scope = getExternalAvatarScope(externalAvatarPreview);
        // Same-model reloads may invalidate the capture cache without changing the IPC owner.
        if (scope === 'current') return externalAvatarPreview;
        return loadFromStorage() || (!currentOnly && scope === 'unverified' ? externalAvatarPreview : null);
    }

    function isRasterImageDataUrl(value: unknown): value is string {
        return typeof value === 'string' && /^data:image\/(?:png|jpe?g|webp);/i.test(value);
    }

    function getCharacterReferenceCacheKey() {
        return getCurrentModelCacheKey() + ':card-drop-character-reference:v1';
    }

    function getActiveCharacterName() {
        return (typeof lanlan_config !== 'undefined' && lanlan_config.lanlan_name)
            ? lanlan_config.lanlan_name
            : '';
    }

    function hasUsableCachedCharacterReference() {
        var cacheKey = getCharacterReferenceCacheKey();
        return !!(
            cachedCharacterReference &&
            cachedCharacterReference.cacheKey === cacheKey &&
            cachedCharacterReference.modelRevision === cardDropModelRevision &&
            isRasterImageDataUrl(cachedCharacterReference.dataUrl)
        );
    }

    function ensureCharacterReferenceRetryCacheKey(cacheKey: string) {
        var revisionCacheKey = (cacheKey || '') + ':' + cardDropModelRevision;
        if (characterReferenceRetryCacheKey === revisionCacheKey) return;
        characterReferenceRetryCacheKey = revisionCacheKey;
        characterReferenceRetryAttempts = 0;
        if (characterReferenceRetryTimer) {
            clearTimeout(characterReferenceRetryTimer);
            characterReferenceRetryTimer = null;
        }
    }

    function postCharacterReferenceToCardDrop(characterReferenceDataUrl: string, captureRevision: number) {
        if (!characterReferenceDataUrl) return Promise.resolve(false);
        if (captureRevision !== cardDropModelRevision) return Promise.resolve(false);
        var _nekoName = getActiveCharacterName();
        var referenceBody = appendCardDropModelIdentity({
            characterReferenceDataUrl: characterReferenceDataUrl
        });
        referenceBody.modelRevision = captureRevision;
        if (_nekoName) referenceBody.name = _nekoName;
        return fetch('/api/card-drop/active-character', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(referenceBody)
        }).then(function (response) {
            if (!response.ok) {
                console.warn(
                    '[chat-avatar] card-drop character reference sync returned HTTP',
                    response.status
                );
                return false;
            }
            return response.json()
                .then(function (payload) {
                    return !(payload && (payload.ok === false || payload.stale === true));
                })
                .catch(function () {
                    return true;
                });
        }).catch(function (err) {
            console.warn('[chat-avatar] card-drop character reference sync failed:', err);
            return false;
        });
    }

    function queueCharacterReferenceRetry(reason: string) {
        var modelCacheKey = getCurrentModelCacheKey();
        if (!modelCacheKey || modelCacheKey.endsWith(':')) return;
        var cacheKey = getCharacterReferenceCacheKey();
        ensureCharacterReferenceRetryCacheKey(cacheKey);
        if (characterReferenceRetryAttempts >= CHARACTER_REFERENCE_RETRY_LIMIT) {
            console.warn('[chat-avatar] card-drop character reference sync gave up:', reason || 'retry-limit');
            return;
        }
        if (characterReferenceRetryTimer) return;
        var delay = Math.min(
            CHARACTER_REFERENCE_RETRY_MAX_MS,
            CHARACTER_REFERENCE_RETRY_BASE_MS * Math.max(1, characterReferenceRetryAttempts)
        );
        characterReferenceRetryTimer = setTimeout(function () {
            characterReferenceRetryTimer = null;
            syncCharacterReferenceToCardDrop(reason || 'retry');
        }, delay);
    }

    function syncCharacterReferenceToCardDrop(reason: string) {
        var modelCacheKey = getCurrentModelCacheKey();
        if (!modelCacheKey || modelCacheKey.endsWith(':')) return Promise.resolve(false);
        var cacheKey = getCharacterReferenceCacheKey();
        var captureRevision = cardDropModelRevision;
        ensureCharacterReferenceRetryCacheKey(cacheKey);
        characterReferenceRetryAttempts += 1;
        return captureCharacterReferenceDataUrl(captureRevision)
            .then(function (characterReferenceDataUrl) {
                if (!characterReferenceDataUrl) {
                    queueCharacterReferenceRetry(reason || 'empty-capture');
                    return false;
                }
                return postCharacterReferenceToCardDrop(characterReferenceDataUrl, captureRevision)
                    .then(function (posted) {
                        if (posted) {
                            characterReferenceRetryAttempts = 0;
                            if (characterReferenceRetryTimer) {
                                clearTimeout(characterReferenceRetryTimer);
                                characterReferenceRetryTimer = null;
                            }
                            return true;
                        }
                        queueCharacterReferenceRetry(reason || 'post-failed');
                        return false;
                    });
            });
    }

    function scheduleCharacterReferenceSync(reason: string) {
        var modelCacheKey = getCurrentModelCacheKey();
        if (!modelCacheKey || modelCacheKey.endsWith(':')) return;
        var cacheKey = getCharacterReferenceCacheKey();
        ensureCharacterReferenceRetryCacheKey(cacheKey);
        if (characterReferenceRetryTimer) return;
        characterReferenceRetryTimer = setTimeout(function () {
            characterReferenceRetryTimer = null;
            syncCharacterReferenceToCardDrop(reason || 'scheduled');
        }, hasUsableCachedCharacterReference() ? 0 : 240);
    }

    function rememberCharacterReferenceResult(result: CaptureResult | null, cacheKey: string, captureRevision: number) {
        var dataUrl = result && result.dataUrl ? result.dataUrl : '';
        if (result && isRasterImageDataUrl(dataUrl)) {
            cachedCharacterReference = {
                cacheKey: cacheKey,
                dataUrl: dataUrl,
                modelType: result.modelType || getCurrentModelType(),
                modelRevision: captureRevision,
                capturedAt: Date.now()
            };
            return dataUrl;
        }
        return '';
    }

    function captureCharacterReferenceViaBroadcast(): Promise<CaptureResult | null> {
        return new Promise(function (resolve) {
            const bc = window.appInterpage?.nekoBroadcastChannel;
            if (!bc) {
                resolve(null);
                return;
            }
            var requestId = 'char_ref_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8);
            var finished = false;
            let timerId: ReturnType<typeof setTimeout> | null = null;
            function cleanup() {
                bc?.removeEventListener('message', onMessage);
                if (timerId) { clearTimeout(timerId); timerId = null; }
            }
            function finish(result: CaptureResult | null) {
                if (finished) return;
                finished = true;
                cleanup();
                resolve(result || null);
            }
            function onMessage(event: MessageEvent<CaptureMessage>) {
                if (!event.data || event.data.action !== 'avatar_capture_result') return;
                if (event.data.requestId !== requestId) return;
                if (event.data.error) {
                    finish(null);
                    return;
                }
                finish({
                    dataUrl: event.data.dataUrl || '',
                    modelType: event.data.modelType || ''
                });
            }
            bc.addEventListener('message', onMessage);
            timerId = setTimeout(function () { finish(null); }, 15000);
            bc.postMessage({
                action: 'request_avatar_capture',
                requestId: requestId,
                captureMode: 'character_reference',
                lanlan_name: (window.lanlan_config && window.lanlan_config.lanlan_name) || '',
                timestamp: Date.now()
            });
        });
    }

    function captureCharacterReferenceViaIpc(): Promise<CaptureResult | null> {
        return new Promise(function (resolve) {
            var finished = false;
            let timerId: ReturnType<typeof setTimeout> | null = null;
            function cleanup() {
                window.removeEventListener('neko:character-reference-ipc-result', onResult);
                if (timerId) { clearTimeout(timerId); timerId = null; }
            }
            function finish(result: CaptureResult | null) {
                if (finished) return;
                finished = true;
                cleanup();
                resolve(result || null);
            }
            function onResult(event: Event) {
                const detail = (event as CustomEvent<CaptureResult>).detail;
                if (detail && detail.dataUrl) {
                    finish({ dataUrl: detail.dataUrl, modelType: detail.modelType || '' });
                    return;
                }
                finish(null);
            }
            window.addEventListener('neko:character-reference-ipc-result', onResult);
            timerId = setTimeout(function () { finish(null); }, 15000);
            try {
                window.__nekoRequestCharacterReference!();
            } catch (_) {
                finish(null);
            }
        });
    }

    function captureCharacterReferenceDataUrl(captureRevision: number): Promise<string> {
        if (pngtuberModelLoading && getCurrentModelType() === 'pngtuber') {
            return Promise.resolve('');
        }
        var cacheKey = getCharacterReferenceCacheKey();
        captureRevision = Number.isFinite(captureRevision)
            ? captureRevision
            : cardDropModelRevision;
        if (
            cachedCharacterReference &&
            cachedCharacterReference.cacheKey === cacheKey &&
            cachedCharacterReference.modelRevision === captureRevision &&
            isRasterImageDataUrl(cachedCharacterReference.dataUrl)
        ) {
            return Promise.resolve(cachedCharacterReference.dataUrl);
        }
        if (
            pendingCharacterReference &&
            pendingCharacterReferenceCacheKey === cacheKey &&
            pendingCharacterReferenceRevision === captureRevision
        ) {
            return pendingCharacterReference;
        }

        var capturePromise = Promise.resolve()
            .then(function () {
                if (window.avatarPortrait && typeof window.avatarPortrait.capture === 'function') {
                    return window.avatarPortrait.capture(CHARACTER_REFERENCE_CAPTURE_OPTIONS);
                }
                if (window.__NEKO_MULTI_WINDOW__) {
                    if (typeof window.__nekoRequestCharacterReference === 'function') {
                        return captureCharacterReferenceViaIpc().then(function (result) {
                            return result || captureCharacterReferenceViaBroadcast();
                        });
                    }
                    return captureCharacterReferenceViaBroadcast();
                }
                return null;
            })
            .then(function (result) {
                if (getCharacterReferenceCacheKey() !== cacheKey) return '';
                if (cardDropModelRevision !== captureRevision) return '';
                return rememberCharacterReferenceResult(result, cacheKey, captureRevision);
            })
            .catch(function (err) {
                console.warn('[chat-avatar] card-drop character reference capture failed:', err);
                return '';
            })
            .finally(function () {
                if (pendingCharacterReference === capturePromise) {
                    pendingCharacterReference = null;
                    pendingCharacterReferenceCacheKey = '';
                    pendingCharacterReferenceRevision = 0;
                }
            });
        pendingCharacterReference = capturePromise;
        pendingCharacterReferenceCacheKey = cacheKey;
        pendingCharacterReferenceRevision = captureRevision;
        return capturePromise;
    }

    /**
     * 把当前头像 dataUrl、全身角色参考图和猫娘名同步到主服务的角色快照（非关键，静默失败）。
     * 社区卡片的原生委托链路会通过 canonical card-drop 路由读取该快照。
     *
     * 只把有值的字段塞进 body：服务端的 POST handler 用 in-payload 语义区分
     * "省略字段（不动）" vs "显式空串（清空）"，所以不要无脑发空串，避免把
     * 上一次同步过来的猫娘名覆盖掉。当 dataUrl 暂不可用但 name 仍有效时，
     * 仍然走一次 name-only 同步。
     */
    function syncAvatarToCardDrop(dataUrl: string, options: CardDropOptions = {}) {
        // /chat and /chat_full mirror an owner page and never host model runtimes.
        // Keeping them read-only avoids late follower writes reverting Pet state.
        if (isCardDropIdentityFollowerWindow()) return;
        var _nekoName = getActiveCharacterName();
        if (!dataUrl && !_nekoName) return;
        const body: CardDropUpdate = {};
        if (dataUrl) body.dataUrl = dataUrl;
        if (_nekoName) body.name = _nekoName;
        appendCardDropModelIdentity(body, options);
        fetch('/api/card-drop/active-character', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        }).catch(function () { /* 本地角色快照同步失败时静默 */ });

        if (options.scheduleReference !== false) {
            scheduleCharacterReferenceSync('avatar-sync');
        }
    }

    function publishPreview(preview: AvatarPreview) {
        if (preview.displayOnly) return;
        saveToStorage(preview);
        syncAvatarToCardDrop(preview.dataUrl);
    }

    function isCaptureRoleCurrent(captureIdentity: AvatarScope | null) {
        return !isCardDropIdentityFollowerWindow() || getExternalAvatarScope({ captureIdentity }) === 'current';
    }

    function applyPreviewResult(result: CaptureResult, cacheKey: string, captureRevision: number, captureIdentity: AvatarScope | null) {
        if (!isCaptureRoleCurrent(captureIdentity)) return false;
        if (
            !cacheKey ||
            cacheKey !== getCurrentModelCacheKey() ||
            captureRevision !== cardDropModelRevision ||
            (pngtuberModelLoading && getCurrentModelType() === 'pngtuber')
        ) {
            pendingAutoCapture = true;
            return false;
        }
        cachedPreview = {
            cacheKey,
            dataUrl: result.dataUrl,
            modelType: result.modelType || getCurrentModelType(),
            capturedAt: Date.now(),
            captureIdentity
        };
        publishPreview(cachedPreview);

        setPreviewImage(cachedPreview.dataUrl);
        setPreviewStatus(
            translateLabel('chat.avatarPreviewReady', '头像已更新') + ' · ' + normalizeModelLabel(cachedPreview.modelType),
            { background: true }
        );
        setPreviewNote(translateLabel('chat.avatarPreviewReadyHint', '这是从当前模型画布实时提取的头像预览。'));
        window.dispatchEvent(new CustomEvent('chat-avatar-preview-updated', {
            detail: {
                cacheKey: cachedPreview.cacheKey,
                dataUrl: cachedPreview.dataUrl,
                modelType: cachedPreview.modelType,
                capturedAt: cachedPreview.capturedAt
            }
        }));
    }

    /** 仅清内存，让 scheduleAutoCapture 不被跳过；持久化缓存会按角色 + 模型 key 校验 */
    function invalidateCachedPreview() {
        cachedPreview = null;
        lastScheduledCacheKey = '';
    }

    /**
     * 从 Pet 窗口（Electron 多窗口模式）通过 IPC 请求头像预览。
     */
    function captureAvatarPreviewViaIpc(): Promise<CaptureResult> {
        return new Promise(function (resolve, reject) {
            var finished = false;
            let timerId: ReturnType<typeof setTimeout> | null = null;
            function cleanup() {
                window.removeEventListener('neko:avatar-preview-ipc-result', onResult);
                if (timerId) { clearTimeout(timerId); timerId = null; }
            }
            function onResult(event: Event) {
                if (finished) return;
                finished = true;
                cleanup();
                const detail = (event as CustomEvent<CaptureResult>).detail;
                if (detail && detail.dataUrl) {
                    resolve({ dataUrl: detail.dataUrl, modelType: detail.modelType || '' });
                } else {
                    reject(new Error(translateLabel('chat.avatarPreviewFailed', '生成头像失败')));
                }
            }
            window.addEventListener('neko:avatar-preview-ipc-result', onResult);
            timerId = setTimeout(function () {
                if (finished) return;
                finished = true;
                cleanup();
                reject(new Error(translateLabel('chat.avatarPreviewFailed', '生成头像失败')));
            }, 10000);
            try {
                window.__nekoRequestAvatarPreview!();
            } catch (err) {
                if (!finished) {
                    finished = true;
                    cleanup();
                    reject(err);
                }
            }
        });
    }

    function cropSourceUnavailable() {
        return translateLabel('chat.avatarPreviewCropSourceUnavailable', '未获取到原图，无法手动裁剪。');
    }

    class CropSourceError extends Error {
        constructor(tooLarge = false) {
            super(tooLarge
                ? translateLabel('chat.avatarPreviewCropSourceTooLarge', '原图过大，无法手动裁剪。')
                : cropSourceUnavailable());
        }
    }

    /**
     * 通过 BroadcastChannel 请求 Pet 窗口执行带源数据的截取。
     */
    function captureAvatarPreviewViaBroadcast(includeSourceDataUrl: boolean): Promise<CaptureResult> {
        return new Promise(function (resolve, reject) {
            const bc = window.appInterpage?.nekoBroadcastChannel;
            if (!bc) {
                reject(includeSourceDataUrl ? new CropSourceError() : new Error('BroadcastChannel unavailable'));
                return;
            }
            const requestId = 'cap_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8);
            let finished = false;
            function finish(data?: CaptureMessage) {
                if (finished) return;
                finished = true;
                bc?.removeEventListener('message', onMessage);
                clearTimeout(timerId);
                if (!data || data.error) {
                    reject(includeSourceDataUrl
                        ? new CropSourceError(data?.reason === 'source-payload-too-large')
                        : new Error(translateLabel('chat.avatarPreviewFailed', '生成头像失败')));
                    return;
                }
                resolve({
                    dataUrl: data.dataUrl || '',
                    modelType: data.modelType || '',
                    sourceDataUrl: data.sourceDataUrl,
                    cropRectPixels: data.cropRectPixels,
                });
            }
            function onMessage(event: MessageEvent<CaptureMessage>) {
                if (event.data?.action === 'avatar_capture_result' && event.data.requestId === requestId) {
                    finish(event.data);
                }
            }
            const timerId = setTimeout(() => finish(), 15000);
            try {
                bc.addEventListener('message', onMessage);
                // Native BroadcastChannel returns void. The interpage bus can
                // explicitly reject delivery, in which case no reply will arrive.
                const sent: unknown = bc.postMessage({
                    action: 'request_avatar_capture',
                    requestId,
                    includeSourceDataUrl,
                    lanlan_name: window.lanlan_config?.lanlan_name || '',
                    timestamp: Date.now()
                });
                if (sent === false || (sent && typeof sent === 'object' && 'ok' in sent && sent.ok === false)) {
                    finish();
                }
            } catch {
                finish();
            }
        });
    }

    async function captureAvatarPreview(opts?: { includeSourceDataUrl?: boolean }): Promise<CaptureResult & { previewOnly?: boolean }> {
        const extra = opts || {};
        if (window.avatarPortrait && typeof window.avatarPortrait.capture === 'function') {
            return window.avatarPortrait.capture({
                width: 320,
                height: 320,
                padding: 0.035,
                shape: 'rounded',
                radius: 40,
                background: 'rgba(255, 255, 255, 0.96)',
                includeDataUrl: true,
                includeSourceDataUrl: !!extra.includeSourceDataUrl
            });
        }
        if (window.__NEKO_MULTI_WINDOW__) {
            // IPC carries a thumbnail only. Use it for normal previews and older
            // shells without a source channel, never to retry a failed crop request.
            const wantSource = !!extra.includeSourceDataUrl;
            if (typeof window.__nekoRequestAvatarPreview === 'function'
                && (!wantSource || !window.appInterpage?.nekoBroadcastChannel)) {
                const preview = await captureAvatarPreviewViaIpc();
                return { ...preview, previewOnly: wantSource };
            }
            return captureAvatarPreviewViaBroadcast(wantSource);
        }
        throw new Error(translateLabel('chat.avatarPreviewUnavailable', '头像预览功能尚未就绪。'));
    }

    // ═══════════════════════════════════════════════════════════════
    // Manual Avatar Cropper (inline in popup)
    // ═══════════════════════════════════════════════════════════════

    let cropperState: CropperSession | null = null;

    function measureImageDataUrl(dataUrl: string): Promise<{ w: number; h: number }> {
        return new Promise(function (resolve) {
            var tmp = new Image();
            tmp.onload = function () { resolve({ w: tmp.naturalWidth || 640, h: tmp.naturalHeight || 640 }); };
            tmp.onerror = function () { resolve({ w: 640, h: 640 }); };
            tmp.src = dataUrl;
        });
    }

    function getCropperElements() {
        const popup = S.dom.chatAvatarPreviewCard;
        const wrap = document.getElementById('avatar-cropper-wrap');
        const img = document.getElementById('avatar-cropper-img') as HTMLImageElement | null;
        const svgMask = document.getElementById('avatar-cropper-mask');
        const cropBox = document.getElementById('avatar-cropper-box');
        const retakeBtn = document.getElementById('avatar-cropper-retake') as HTMLButtonElement | null;
        const cancelBtn = document.getElementById('avatar-cropper-cancel');
        const saveBtn = document.getElementById('avatar-cropper-save') as HTMLButtonElement | null;
        if (!popup || !wrap || !img || !svgMask || !cropBox || !cancelBtn || !saveBtn) return null;
        return { popup, wrap, img, svgMask, cropBox, retakeBtn, cancelBtn, saveBtn };
    }

    function openAvatarCropper(
        sourceDataUrl: string, defaultCropRect: PortraitRect | null, sourceWidth: number,
        sourceHeight: number, options: CropperOptions = {},
    ): Promise<AvatarCropResult | null> {
        closeCropperIfOpen();
        return new Promise(function (resolve) {
            const elements = getCropperElements();
            if (!elements) {
                resolve(null);
                return;
            }
            const { popup, wrap, img, svgMask, cropBox, retakeBtn, cancelBtn, saveBtn } = elements;

            var currentSourceDataUrl = sourceDataUrl;
            var currentDefaultCropRect = defaultCropRect;
            var currentSourceWidth = sourceWidth;
            var currentSourceHeight = sourceHeight;
            var currentModelType = options.modelType || getCurrentModelType();
            var currentCacheKey = options.cacheKey || getCurrentModelCacheKey();
            var currentModelRevision = options.modelRevision || cardDropModelRevision;
            var recaptureFn = typeof options.recaptureFn === 'function' ? options.recaptureFn : null;
            let displayW: number, displayH: number, scaleRatio: number;
            var crop = { x: 0, y: 0, size: 0 };
            var MIN_SIZE = 40;
            var settled = false;
            let drag: CropDrag | null = null;
            var recapturing = false;
            let session: CropperSession | null = null;

            function setCropperStatus(status: string, statusOptions?: PreviewStatus) {
                setPreviewStatus(status, statusOptions);
                options.onStatus?.(status);
            }

            function initLayout() {
                // 计算可用宽度：需扣除控制面板宽度、弹窗 padding/border
                // popup max-width: calc(100vw - 24px)
                var controlsEl = popup.querySelector<HTMLElement>('.avatar-cropper-controls');
                var controlsWidth = controlsEl ? controlsEl.offsetWidth : 0;
                var areaEl = wrap.parentElement;
                var areaGap = areaEl ? (parseFloat(getComputedStyle(areaEl).gap) || 0) : 0;
                var popupStyle = getComputedStyle(popup);
                var popupChrome = [popupStyle.paddingLeft, popupStyle.paddingRight, popupStyle.borderLeftWidth, popupStyle.borderRightWidth]
                    .reduce(function (sum, value) { return sum + (parseFloat(value) || 0); }, 0);
                var popupContentW = window.innerWidth - 24 - popupChrome;
                var maxW = Math.min(360, popupContentW - controlsWidth - areaGap);
                if (maxW < MIN_SIZE) maxW = MIN_SIZE;
                var maxH = Math.max(1, Math.min(360, window.innerHeight - 180));
                var aspect = currentSourceWidth / currentSourceHeight;
                if (aspect >= 1) {
                    displayW = Math.min(maxW, currentSourceWidth);
                    displayH = Math.round(displayW / aspect);
                    if (displayH > maxH) { displayH = maxH; displayW = Math.round(displayH * aspect); }
                } else {
                    displayH = Math.min(maxH, currentSourceHeight);
                    displayW = Math.round(displayH * aspect);
                    if (displayW > maxW) { displayW = maxW; displayH = Math.round(displayW / aspect); }
                }
                displayW = Math.max(1, displayW);
                displayH = Math.max(1, displayH);
                MIN_SIZE = Math.min(40, displayW, displayH);
                scaleRatio = currentSourceWidth / displayW;
                img.style.width = displayW + 'px';
                img.style.height = displayH + 'px';
                wrap.style.width = displayW + 'px';
                wrap.style.height = displayH + 'px';

                if (currentDefaultCropRect) {
                    var rX = currentDefaultCropRect.x || 0;
                    var rY = currentDefaultCropRect.y || 0;
                    var rW = currentDefaultCropRect.width || currentDefaultCropRect.size || 0;
                    var rH = currentDefaultCropRect.height || currentDefaultCropRect.size || 0;
                    if (rW > rH) { rX += Math.round((rW - rH) / 2); rW = rH; }
                    else if (rH > rW) { rY += Math.round((rH - rW) / 2); rH = rW; }
                    crop.size = Math.round(rW / scaleRatio);
                    crop.x = Math.round(rX / scaleRatio);
                    crop.y = Math.round(rY / scaleRatio);
                } else {
                    crop.size = Math.round(Math.min(displayW, displayH) * 0.7);
                    crop.x = Math.round((displayW - crop.size) / 2);
                    crop.y = Math.round((displayH - crop.size) / 2);
                }
                clampCrop();
                renderCrop();
            }

            function applySource(next: CropSource) {
                currentSourceDataUrl = next.sourceDataUrl;
                currentDefaultCropRect = next.cropRectPixels || null;
                currentSourceWidth = next.sourceWidth || currentSourceWidth || 640;
                currentSourceHeight = next.sourceHeight || currentSourceHeight || 640;
                currentModelType = next.modelType || currentModelType || getCurrentModelType();
                currentCacheKey = next.cacheKey || currentCacheKey || getCurrentModelCacheKey();
                currentModelRevision = next.modelRevision || currentModelRevision;
                drag = null;
                img.src = currentSourceDataUrl;
                initLayout();
                positionPopupNearTrigger(popup, activeTrigger);
            }

            function clampCrop() {
                crop.size = Math.max(MIN_SIZE, Math.min(crop.size, displayW, displayH));
                crop.x = Math.max(0, Math.min(crop.x, displayW - crop.size));
                crop.y = Math.max(0, Math.min(crop.y, displayH - crop.size));
            }

            function renderCrop() {
                cropBox.style.left = crop.x + 'px';
                cropBox.style.top = crop.y + 'px';
                cropBox.style.width = crop.size + 'px';
                cropBox.style.height = crop.size + 'px';
                var w = displayW, h = displayH;
                var cx = crop.x, cy = crop.y, cs = crop.size;
                svgMask.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
                svgMask.innerHTML =
                    '<defs><mask id="__acm">' +
                    '<rect width="' + w + '" height="' + h + '" fill="white"/>' +
                    '<rect x="' + cx + '" y="' + cy + '" width="' + cs + '" height="' + cs + '" fill="black"/>' +
                    '</mask></defs>' +
                    '<rect width="' + w + '" height="' + h + '" fill="rgba(0,0,0,0.5)" mask="url(#__acm)"/>';
            }

            function onPointerDown(e: PointerEvent) {
                const target = e.target as HTMLElement;
                const h = target.dataset && target.dataset.handle;
                if (h) {
                    e.preventDefault();
                    e.stopPropagation();
                    drag = { startX: e.clientX, startY: e.clientY, ox: crop.x, oy: crop.y, osize: crop.size, type: 'resize', handle: h };
                } else if (cropBox.contains(e.target as Node) || e.target === cropBox) {
                    e.preventDefault();
                    drag = { startX: e.clientX, startY: e.clientY, ox: crop.x, oy: crop.y, type: 'move' };
                }
            }

            function onPointerMove(e: PointerEvent) {
                if (!drag) return;
                var dx = e.clientX - drag.startX;
                var dy = e.clientY - drag.startY;
                if (drag.type === 'move') {
                    crop.x = drag.ox + dx;
                    crop.y = drag.oy + dy;
                } else {
                    var hh = drag.handle;
                    var ldx, ldy;
                    if (hh === 'br')      { ldx =  dx; ldy =  dy; }
                    else if (hh === 'tl') { ldx = -dx; ldy = -dy; }
                    else if (hh === 'tr') { ldx =  dx; ldy = -dy; }
                    else                  { ldx = -dx; ldy =  dy; }
                    var delta = Math.max(ldx, ldy);
                    crop.size = drag.osize + delta;
                    if (hh === 'tl' || hh === 'bl') { crop.x = drag.ox - delta; }
                    if (hh === 'tl' || hh === 'tr') { crop.y = drag.oy - delta; }
                }
                clampCrop();
                renderCrop();
            }

            function onPointerUp() { drag = null; }

            function onWheel(e: WheelEvent) {
                if (!cropBox.contains(e.target as Node) && e.target !== cropBox) return;
                e.preventDefault();
                var step = Math.round(crop.size * 0.08);
                if (step < 4) step = 4;
                var delta = e.deltaY > 0 ? -step : step;
                var oldSize = crop.size;
                var newSize = Math.max(MIN_SIZE, Math.min(oldSize + delta, displayW, displayH));
                if (newSize === oldSize) return;
                var centerX = crop.x + oldSize / 2;
                var centerY = crop.y + oldSize / 2;
                crop.size = newSize;
                crop.x = Math.round(centerX - newSize / 2);
                crop.y = Math.round(centerY - newSize / 2);
                clampCrop();
                renderCrop();
            }

            function cleanup() {
                document.removeEventListener('pointermove', onPointerMove);
                document.removeEventListener('pointerup', onPointerUp);
                wrap.removeEventListener('pointerdown', onPointerDown);
                wrap.removeEventListener('wheel', onWheel);
                if (retakeBtn) retakeBtn.removeEventListener('click', onRetake);
                if (cancelBtn) cancelBtn.removeEventListener('click', onCancel);
                if (saveBtn) saveBtn.removeEventListener('click', onSave);
                if (controlsEl) controlsEl.removeEventListener('click', onCtrlAction);
                if (cropperState === session) {
                    popup.classList.remove('is-cropping');
                    cropperState = null;
                }
            }

            function finish(accepted: boolean) {
                if (settled) return;
                settled = true;
                cleanup();
                if (accepted) {
                    const sourceSize = Math.max(1, Math.min(Math.round(crop.size * scaleRatio), currentSourceWidth, currentSourceHeight));
                    resolve({
                        cropRect: {
                            x: Math.max(0, Math.min(Math.round(crop.x * scaleRatio), currentSourceWidth - sourceSize)),
                            y: Math.max(0, Math.min(Math.round(crop.y * scaleRatio), currentSourceHeight - sourceSize)),
                            size: sourceSize
                        },
                        sourceDataUrl: currentSourceDataUrl,
                        modelType: currentModelType,
                        cacheKey: currentCacheKey,
                        modelRevision: currentModelRevision
                    });
                } else {
                    resolve(null);
                }
            }

            function onCancel() { finish(false); }
            function onSave() { finish(true); }

            async function onRetake() {
                if (!recaptureFn || recapturing || settled) return;
                recapturing = true;
                if (retakeBtn) retakeBtn.disabled = true;
                if (saveBtn) saveBtn.disabled = true;
                setCropperStatus(translateLabel('chat.avatarCropRetaking', '正在重新拍照...'));
                setPreviewNote(translateLabel('chat.avatarPreviewCardNote', '将基于当前显示中的 Live2D / VRM / MMD 模型生成头像。'));
                try {
                    var next = await recaptureFn();
                    if (settled) return;
                    if (!next || !next.sourceDataUrl) {
                        throw new Error(translateLabel('chat.avatarPreviewFailed', '生成头像失败'));
                    }
                    applySource(next);
                    setCropperStatus(translateLabel('chat.avatarPreviewCropping', '请调整裁剪区域'));
                } catch (error) {
                    if (!settled) {
                        // The preview note is hidden while the cropper is open.
                        setCropperStatus(error instanceof CropSourceError
                            ? error.message : translateLabel('chat.avatarPreviewFailed', '生成头像失败'));
                        setPreviewNote(getErrorMessage(error));
                    }
                } finally {
                    recapturing = false;
                    if (!settled) {
                        if (retakeBtn) retakeBtn.disabled = false;
                        if (saveBtn) saveBtn.disabled = false;
                    }
                }
            }

            var MOVE_STEP = 10;
            var SIZE_STEP_RATIO = 0.1;

            function onCtrlAction(e: Event) {
                const btn = (e.target as HTMLElement).closest<HTMLElement>('[data-crop-action]');
                if (!btn) return;
                var action = btn.dataset.cropAction;
                var sizeStep = Math.max(6, Math.round(crop.size * SIZE_STEP_RATIO));
                switch (action) {
                    case 'up':    crop.y -= MOVE_STEP; break;
                    case 'down':  crop.y += MOVE_STEP; break;
                    case 'left':  crop.x -= MOVE_STEP; break;
                    case 'right': crop.x += MOVE_STEP; break;
                    case 'center':
                        crop.x = Math.round((displayW - crop.size) / 2);
                        crop.y = Math.round((displayH - crop.size) / 2);
                        break;
                    case 'bigger': {
                        var oldS = crop.size;
                        var newS = Math.max(MIN_SIZE, Math.min(oldS + sizeStep, displayW, displayH));
                        if (newS !== oldS) {
                            crop.x -= Math.round((newS - oldS) / 2);
                            crop.y -= Math.round((newS - oldS) / 2);
                            crop.size = newS;
                        }
                        break;
                    }
                    case 'smaller': {
                        var oldS2 = crop.size;
                        var newS2 = Math.max(MIN_SIZE, Math.min(oldS2 - sizeStep, displayW, displayH));
                        if (newS2 !== oldS2) {
                            crop.x += Math.round((oldS2 - newS2) / 2);
                            crop.y += Math.round((oldS2 - newS2) / 2);
                            crop.size = newS2;
                        }
                        break;
                    }
                }
                clampCrop();
                renderCrop();
            }

            var controlsEl = popup.querySelector<HTMLElement>('.avatar-cropper-controls');

            img.src = currentSourceDataUrl;
            wrap.addEventListener('pointerdown', onPointerDown);
            wrap.addEventListener('wheel', onWheel, { passive: false });
            document.addEventListener('pointermove', onPointerMove);
            document.addEventListener('pointerup', onPointerUp);
            if (retakeBtn) {
                retakeBtn.disabled = false;
                retakeBtn.hidden = !recaptureFn;
                retakeBtn.addEventListener('click', onRetake);
            }
            cancelBtn.addEventListener('click', onCancel);
            saveBtn.disabled = false;
            saveBtn.addEventListener('click', onSave);
            if (controlsEl) controlsEl.addEventListener('click', onCtrlAction);

            popup.classList.add('is-cropping');
            setCropperStatus(translateLabel('chat.avatarCropperTitle', '调整头像裁剪区域'), {
                rememberModel: !window.appChatAvatarEditor?.getState().editing
            });

            session = { finish: finish };
            cropperState = session;

            requestAnimationFrame(function () {
                if (settled || cropperState !== session) return;
                initLayout();
                positionPopupNearTrigger(popup, activeTrigger);
                if (typeof saveBtn.focus === 'function') saveBtn.focus();
            });
        });
    }

    function closeCropperIfOpen() {
        if (cropperState && cropperState.finish) {
            cropperState.finish(false);
        }
    }

    function cropSourceToAvatar(
        sourceDataUrl: string, cropRect: AvatarCrop, options: { preserveTransparency?: boolean; size?: number } = {},
    ): Promise<string> {
        return new Promise(function (resolve, reject) {
            var img = new Image();
            img.onload = function () {
                try {
                    var canvas = document.createElement('canvas');
                    const size = options.size || 320;
                    canvas.width = size;
                    canvas.height = size;
                    const ctx = canvas.getContext('2d');
                    if (!ctx) throw new Error('avatar_canvas_unavailable');
                    ctx.beginPath();
                    var r = size / 8;
                    var w = size, h = size;
                    ctx.moveTo(r, 0);
                    ctx.arcTo(w, 0, w, h, r);
                    ctx.arcTo(w, h, 0, h, r);
                    ctx.arcTo(0, h, 0, 0, r);
                    ctx.arcTo(0, 0, w, 0, r);
                    ctx.closePath();
                    ctx.clip();
                    if (!options.preserveTransparency) {
                        ctx.fillStyle = 'rgba(255, 255, 255, 0.96)';
                        ctx.fillRect(0, 0, size, size);
                    }
                    ctx.drawImage(img,
                        cropRect.x, cropRect.y, cropRect.size, cropRect.size,
                        0, 0, size, size
                    );
                    resolve(canvas.toDataURL('image/png'));
                } catch (err) {
                    reject(err);
                }
            };
            img.onerror = function () { reject(new Error('Failed to load source image')); };
            img.src = sourceDataUrl;
        });
    }

    function manualPreviewOwnsPopup() {
        return manualPreview !== null && manualPreview.token === activeCaptureToken &&
            manualPreview.modelRevision === cardDropModelRevision &&
            getExternalAvatarScope({ captureIdentity: manualPreview.identity }) !== 'stale';
    }

    async function renderAvatarPreview(options: AvatarPopupOptions = {}) {
        const forceRefresh = options.forceRefresh === true;
        const showCard = options.showCard !== false;
        const silent = options.silent === true;
        const trigger = options.trigger || null;
        const manualCrop = options.manualCrop === true;
        // A cold-start timer may have been queued before the user requested a crop.
        if (!showCard && silent && manualPreviewOwnsPopup()) return;

        // The popup and upload controls remain available while a model is still loading.
        if (showCard) setPreviewVisible(true, trigger);
        // The popup always shows the backend record: an uncertain save may have landed after its
        // confirmation read, and its best-effort notification may never have arrived.
        if (showCard && window.appChatAvatarState) {
            window.appChatAvatarState.refresh('popup-open').catch(function () {});
        }
        if (showCard && !forceRefresh && (window.appChatAvatarState?.getDataUrl() || window.appChatAvatarEditor?.getState().editing)) {
            setPreviewImage(mod.getCurrentAvatarDataUrl());
            window.appChatAvatarEditor?.update();
            return;
        }

        if (pngtuberModelLoading && getCurrentModelType() === 'pngtuber') {
            pendingAutoCapture = true;
            return;
        }

        if (isCapturing) {
            if (showCard) {
                setPreviewVisible(true, trigger);
                activeCaptureCardVisible = true;
            }
            if (!showCard && silent) {
                pendingAutoCapture = true;
            }
            return;
        }

        if (!forceRefresh && cachedPreview && hasUsableCachedPreview()) {
            if (showCard) {
                setPreviewVisible(true, trigger);
            }
            setPreviewImage(cachedPreview.dataUrl);
            setPreviewStatus(
                translateLabel('chat.avatarPreviewReady', '头像已更新') + ' · ' + normalizeModelLabel(cachedPreview.modelType)
            );
            setPreviewNote(translateLabel('chat.avatarPreviewCachedHint', '已显示当前模型的缓存头像，点击刷新可重新生成。'));
            return;
        }

        isCapturing = true;
        const token = ++activeCaptureToken;
        activeCaptureCardVisible = showCard;
        let cacheKey = getCurrentModelCacheKey();
        let captureIdentity = getFollowerPreviewIdentity(cacheKey);
        const captureRevision = cardDropModelRevision;
        manualPreview = manualCrop && showCard && captureIdentity && window.__NEKO_MULTI_WINDOW__ && !window.avatarPortrait?.capture
            ? { token, modelRevision: captureRevision, identity: captureIdentity, sourceRequested: true } : null;
        const previewAtCaptureStart = cachedPreview;
        const prevCachedPreview = previewAtCaptureStart ? Object.assign({}, previewAtCaptureStart) : null;
        if (showCard) {
            setPreviewVisible(true, trigger);
        }
        setLoadingState(true);
        let captureStatus = forceRefresh
            ? translateLabel('chat.avatarPreviewRefreshing', '正在刷新当前头像...')
            : translateLabel('chat.avatarPreviewGenerating', '正在生成当前头像...');
        setPreviewStatus(captureStatus, { background: !showCard });
        setPreviewNote(translateLabel('chat.avatarPreviewCardNote', '将基于当前显示中的 Live2D / VRM / MMD 模型生成头像。'));

        function settleStaleFollowerCapture() {
            // Do not replace a newer popup action or owner portrait feedback.
            if (!captureIdentity || token !== activeCaptureToken || modelPreviewStatus !== captureStatus) return;
            const preview = modelPreviewForDisplay(true);
            setPreviewImage(preview?.dataUrl || '');
            setPreviewStatus(preview
                ? translateLabel('chat.avatarPreviewReady', '头像已更新') + ' · ' + normalizeModelLabel(preview.modelType)
                : translateLabel('chat.avatarPreviewCardStatus', '点击上方按钮生成当前模型头像'),
                { background: !activeCaptureCardVisible });
        }

        function isStaleCropCapture(revision = cardDropModelRevision, retry = false) {
            if (token !== activeCaptureToken) return true;
            const roleCurrent = isCaptureRoleCurrent(captureIdentity);
            if (revision === cardDropModelRevision && roleCurrent) return false;
            if (retry && roleCurrent) pendingAutoCapture = true;
            settleStaleFollowerCapture();
            return true;
        }

        try {
            if (window.__NEKO_MULTI_WINDOW__ === true && captureIdentity && cacheKey.endsWith(':')) {
                // Join the committed lookup or seed it from a cold, idle page.
                // Config may already name the optimistic target of a different switch.
                const model = followerCommittedModel;
                const bootstrapIdentity = captureIdentity;
                const bootstrapAttempt = S._switchAttemptCounter;
                const signal = window.AbortSignal?.timeout?.(5000);
                const matchesModel = model && model.name === bootstrapIdentity.name &&
                    model.pageRevision === (window.lanlan_config.switch_revision ?? 0) && model.type === getCurrentModelType();
                if (S.isSwitchingCatgirl && (!matchesModel || model.attempt !== S._currentSwitchAttemptId)) {
                    // A same-role receipt queued behind the actual commit may own the newer page stamp.
                    // Wait for its authoritative scope instead of promoting it from the popup.
                    const queued = S._pendingCatgirlSwitch;
                    if (S._committedChatScopeAttempt !== S._currentSwitchAttemptId ||
                        queued?.newCatgirl !== bootstrapIdentity.name || queued.switchRevision !== bootstrapIdentity.revision) {
                        settleStaleFollowerCapture();
                        return;
                    }
                    await waitForFollowerScope(bootstrapIdentity, signal);
                } else {
                    if (model && !matchesModel) {
                        settleStaleFollowerCapture();
                        return;
                    }
                    // A cold desktop chat page (including one carrying a startup switch_revision or
                    // restored after an initial failed switch) has no local renderer to react to
                    // reload_model. Verify its named type under the current attempt fence.
                    const coldFollower = !model && !S._committedChatScopeAttempt && !S.isSwitchingCatgirl;
                    await mod.onCharacterScopeCommitted(
                        bootstrapIdentity.name, model?.revision ?? bootstrapIdentity.revision, true, signal, undefined, coldFollower
                    );
                }
                cacheKey = getCurrentModelCacheKey();
                captureIdentity = getFollowerPreviewIdentity(cacheKey);
                if (token !== activeCaptureToken || captureRevision !== cardDropModelRevision ||
                    captureIdentity?.name !== bootstrapIdentity.name || captureIdentity.revision !== bootstrapIdentity.revision ||
                    S._switchAttemptCounter !== bootstrapAttempt) {
                    settleStaleFollowerCapture();
                    return;
                }
                if (!isCaptureRoleCurrent(captureIdentity)) {
                    throw new Error(translateLabel('chat.avatarPreviewUnavailable', '头像预览功能尚未就绪。'));
                }
                if (manualPreview?.token === token) manualPreview.identity = captureIdentity;
            }
            if (manualPreview?.token === token) {
                // Legacy shells can only return thumbnails. Keep showing those
                // replies in arrival order without clearing the crop warning.
                manualPreview.sourceRequested = !!window.appInterpage?.nekoBroadcastChannel;
            }
            const result = await captureAvatarPreview({ includeSourceDataUrl: manualCrop });
            if (token !== activeCaptureToken) return;
            if (!isCaptureRoleCurrent(captureIdentity)) {
                settleStaleFollowerCapture();
                return;
            }
            if (captureRevision !== cardDropModelRevision) {
                pendingAutoCapture = true;
                return;
            }

            if (manualCrop && !result.previewOnly) {
                if (!result.sourceDataUrl) throw new CropSourceError();
                var srcDims = await measureImageDataUrl(result.sourceDataUrl);
                if (isStaleCropCapture(captureRevision)) return;
                setLoadingState(false);
                var defRect = result.cropRectPixels || null;

                async function recaptureCropperSource() {
                    var freshCacheKey = getCurrentModelCacheKey();
                    var freshRevision = cardDropModelRevision;
                    var fresh = await captureAvatarPreview({ includeSourceDataUrl: true });
                    if (freshRevision !== cardDropModelRevision || !isCaptureRoleCurrent(captureIdentity)) {
                        throw new Error(translateLabel('chat.avatarPreviewFailed', '生成头像失败'));
                    }
                    if (!fresh || !fresh.sourceDataUrl) throw new CropSourceError();
                    var dims = await measureImageDataUrl(fresh.sourceDataUrl);
                    if (token !== activeCaptureToken || freshRevision !== cardDropModelRevision ||
                        !isCaptureRoleCurrent(captureIdentity)) {
                        throw new Error(translateLabel('chat.avatarPreviewFailed', '生成头像失败'));
                    }
                    return {
                        sourceDataUrl: fresh.sourceDataUrl,
                        cropRectPixels: fresh.cropRectPixels || null,
                        sourceWidth: dims.w,
                        sourceHeight: dims.h,
                        modelType: fresh.modelType || getCurrentModelType(),
                        cacheKey: freshCacheKey || getCurrentModelCacheKey(),
                        modelRevision: freshRevision
                    };
                }

                var userCrop = await openAvatarCropper(result.sourceDataUrl, defRect, srcDims.w, srcDims.h, {
                    modelType: result.modelType || getCurrentModelType(),
                    cacheKey: cacheKey,
                    modelRevision: captureRevision,
                    onStatus: status => { captureStatus = status; },
                    recaptureFn: recaptureCropperSource
                });
                if (isStaleCropCapture()) return;

                if (userCrop) {
                    // The cropper may have replaced the opening capture with a current retake.
                    const cropRevision = userCrop.modelRevision || captureRevision;
                    if (isStaleCropCapture(cropRevision, true)) return;
                    var croppedDataUrl = await cropSourceToAvatar(userCrop.sourceDataUrl, userCrop.cropRect);
                    if (isStaleCropCapture(cropRevision, true)) return;
                    applyPreviewResult(
                        { dataUrl: croppedDataUrl, modelType: userCrop.modelType || result.modelType },
                        userCrop.cacheKey || cacheKey,
                        cropRevision,
                        captureIdentity
                    );
                } else {
                    if (captureRevision !== cardDropModelRevision) {
                        cachedPreview = null;
                        pendingAutoCapture = true;
                        setPreviewImage('');
                    } else if (prevCachedPreview) {
                        cachedPreview = prevCachedPreview;
                        setPreviewImage(prevCachedPreview.dataUrl);
                        setPreviewStatus(
                            translateLabel('chat.avatarPreviewReady', '头像已更新') + ' · ' + normalizeModelLabel(prevCachedPreview.modelType)
                        );
                    } else {
                        setPreviewImage('');
                        setPreviewStatus(translateLabel('chat.avatarPreviewCardStatus', '点击上方按钮生成当前模型头像'));
                    }
                    setPreviewNote(translateLabel('chat.avatarPreviewCropCancelled', '已取消手动裁剪，保持原头像不变。'));
                }
            } else {
                applyPreviewResult(result, cacheKey, captureRevision, captureIdentity);
                if (result.previewOnly) setPreviewNote(cropSourceUnavailable());
            }
        } catch (error) {
            if (token !== activeCaptureToken) return;
            if (error instanceof CropSourceError && isStaleCropCapture(captureRevision)) return;
            // A fallback request may fail after IPC filled this same popup.
            // The model cache key alone can be shared by different characters.
            // For the Pet owner the late IPC completion can satisfy this capture.
            // Followers keep their committed fallback below but still report the failed refresh.
            if (!isCardDropIdentityFollowerWindow() && !manualCrop && captureRevision === cardDropModelRevision
                && cachedPreview !== previewAtCaptureStart
                && cachedPreview?.ownsIpcIdentity?.() && hasUsableCachedPreview()) {
                if (showCard || activeCaptureCardVisible) {
                    setPreviewImage(cachedPreview.dataUrl);
                    setPreviewStatus(
                        translateLabel('chat.avatarPreviewReady', '头像已更新') + ' · ' + normalizeModelLabel(cachedPreview.modelType)
                    );
                    setPreviewNote(translateLabel('chat.avatarPreviewCachedHint', '已显示当前模型的缓存头像，点击刷新可重新生成。'));
                }
                return;
            }

            if (showCard || activeCaptureCardVisible) {
                // A local capture may mask a still-valid portrait from the Pet owner.
                const fallback = isCardDropIdentityFollowerWindow()
                    ? [modelPreviewForDisplay(), externalAvatarPreview]
                        .find(preview => !preview?.captureIdentity && getExternalAvatarScope(preview) === 'current')
                    : null;
                const failed = translateLabel('chat.avatarPreviewFailed', '生成头像失败');
                // A rejected manual crop must leave an existing local preview visible,
                // even if an older portrait from the owner is still available.
                const previous = error instanceof CropSourceError && hasUsableCachedPreview() ? cachedPreview : fallback;
                setPreviewImage(previous?.dataUrl || '');
                setPreviewStatus(previous ? failed + ' · ' + normalizeModelLabel(previous.modelType) : failed,
                    { background: !showCard });
                setPreviewNote(getErrorMessage(error));
            }
            if (!silent && typeof window.showStatusToast === 'function') {
                window.showStatusToast(
                    translateLabel('chat.avatarPreviewFailed', '生成头像失败') + ': ' + getErrorMessage(error),
                    4500
                );
            }
        } finally {
            if (token === activeCaptureToken) {
                isCapturing = false;
                activeCaptureCardVisible = false;
                setLoadingState(false);
                if (pendingAutoCapture) {
                    pendingAutoCapture = false;
                    scheduleAutoCapture('pending-retry');
                }
            }
        }
    }

    function scheduleAutoCapture(reason: string) {
        if (pngtuberModelLoading && getCurrentModelType() === 'pngtuber') {
            pendingAutoCapture = true;
            return;
        }
        const cacheKey = getCurrentModelCacheKey();
        if (!cacheKey || cacheKey.endsWith(':')) {
            return;
        }
        if (cachedPreview && hasUsableCachedPreview()) {
            if (!cachedPreview.displayOnly) scheduleCharacterReferenceSync(reason || 'cached-preview');
            return;
        }
        if (lastScheduledCacheKey === cacheKey && isCapturing) {
            pendingAutoCapture = true;
            return;
        }

        lastScheduledCacheKey = cacheKey;
        if (autoCaptureTimer) {
            clearTimeout(autoCaptureTimer);
        }

        autoCaptureTimer = setTimeout(function () {
            autoCaptureTimer = null;
            window.requestAnimationFrame(function () {
                window.requestAnimationFrame(function () {
                    renderAvatarPreview({
                        forceRefresh: true,
                        silent: true,
                        showCard: false,
                        reason: reason || 'model-loaded'
                    }).catch(function (error) {
                        console.warn('[app-chat-avatar] 自动缓存头像失败:', error);
                    });
                });
            });
        }, 180);
    }

    function handleModelLoaded(reason: string) {
        advanceCardDropModelRevision();
        if (cachedPreview && hasUsableCachedPreview()) {
            // 不同猫娘可能复用同一模型/cache key；即使头像无需重抓，也要把当前名称
            // 和缓存预览重新同步到 card-drop 角色快照。该函数内部也会安排参考图同步。
            if (!cachedPreview.displayOnly) syncAvatarToCardDrop(cachedPreview.dataUrl);
            return;
        }
        // 头像捕获失败或尚未完成时，也先同步已知角色名，避免社区卡片流程
        // 因角色快照缺少名称而跳过真实记忆加载。
        syncAvatarToCardDrop('');
        invalidateCachedPreview();
        scheduleAutoCapture(reason);
    }

    function handleModelLoading() {
        pngtuberModelLoading = true;
        if (autoCaptureTimer) {
            clearTimeout(autoCaptureTimer);
            autoCaptureTimer = null;
        }
        advanceCardDropModelRevision();
        invalidateCachedPreview();
        setPreviewImage('');
        syncAvatarToCardDrop('', {
            scheduleReference: false,
            modelType: 'pngtuber',
            modelKey: ''
        });
    }

    function bindModelLoadListeners() {
        const previousOnModelLoaded = window.live2dManager && typeof window.live2dManager.onModelLoaded === 'function'
            ? window.live2dManager.onModelLoaded
            : null;

        if (window.live2dManager) {
            window.live2dManager.onModelLoaded = function (model, modelPath) {
                if (previousOnModelLoaded) {
                    previousOnModelLoaded.call(window.live2dManager, model, modelPath);
                }
                handleModelLoaded('live2d-model-loaded');
            };
        }

        window.addEventListener('vrm-model-loaded', function () {
            handleModelLoaded('vrm-model-loaded');
        });

        window.addEventListener('mmd-model-loaded', function () {
            handleModelLoaded('mmd-model-loaded');
        });

        window.addEventListener('pngtuber-model-loading', function (event) {
            const loadToken = Number((event as CustomEvent<{ loadToken?: number }>).detail?.loadToken) || 0;
            if (loadToken < pngtuberModelLoadToken) return;
            if (loadToken === pngtuberModelLoadToken && pngtuberModelLoading) return;
            pngtuberModelLoadToken = loadToken;
            handleModelLoading();
        });

        window.addEventListener('pngtuber-model-loaded', function (event) {
            const loadToken = Number((event as CustomEvent<{ loadToken?: number }>).detail?.loadToken) || 0;
            if (loadToken !== pngtuberModelLoadToken) return;
            pngtuberModelLoading = false;
            handleModelLoaded('pngtuber-model-loaded');
        });

        window.addEventListener('pngtuber-model-load-finished', function (event) {
            const loadToken = Number((event as CustomEvent<{ loadToken?: number }>).detail?.loadToken) || 0;
            if (loadToken !== pngtuberModelLoadToken) return;
            pngtuberModelLoading = false;
        });
    }

    function handleOutsidePointer(event: Event) {
        const card = S.dom.chatAvatarPreviewCard;
        if (!card || card.hidden) return;
        if (card.contains(event.target as Node)) return;
        // 点在任一已注册的触发按钮上 → 由触发按钮自己处理（点击切换）
        for (const trigger of triggerButtons) {
            if (trigger && trigger.contains(event.target as Node)) return;
        }
        setPreviewVisible(false);
    }

    function handleEscapeKey(event: KeyboardEvent) {
        if (event.key !== 'Escape') return;
        const card = S.dom.chatAvatarPreviewCard;
        if (!card || card.hidden) return;
        event.preventDefault();
        // Keep the chat window's own Escape handling away from a key aimed at this popup only.
        const active = document.activeElement;
        if ((event.target && card.contains(event.target as Node)) || (active && card.contains(active))) {
            event.stopImmediatePropagation();
        }
        setPreviewVisible(false);
    }

    // 捕获模式下 scroll 会被文档内任意滚动容器触发（聊天消息列表、设置面板等），
    // 用 rAF 合并到每帧最多一次布局计算，避免频繁 getBoundingClientRect 触发回流。
    let viewportChangeRaf: number | null = null;
    function handleViewportChange() {
        if (viewportChangeRaf) return;
        viewportChangeRaf = window.requestAnimationFrame(function () {
            viewportChangeRaf = null;
            const card = S.dom.chatAvatarPreviewCard;
            if (!card || card.hidden || !activeTrigger) return;
            positionPopupNearTrigger(card, activeTrigger);
        });
    }

    // 已绑定的触发按钮集合（供外点击判断使用）
    const triggerButtons = new Set<HTMLElement>();

    function bindTriggerButton(button?: HTMLElement | null) {
        if (!button || triggerButtons.has(button)) return;
        triggerButtons.add(button);
        button.addEventListener('click', function (event) {
            event.stopPropagation();
            const card = S.dom.chatAvatarPreviewCard;
            // 同一触发按钮再次点击 → 关闭弹窗
            if (card && !card.hidden && activeTrigger === button) {
                setPreviewVisible(false);
                return;
            }
            renderAvatarPreview({ trigger: button });
        });
    }

    mod.init = function init() {
        S.dom.avatarPreviewButton = document.getElementById('avatarPreviewButton');
        S.dom.avatarPreviewHeaderButton = document.getElementById('avatarPreviewHeaderButton');
        // 保留旧字段名 chatAvatarPreviewCard 以兼容其他代码；实际指向新弹窗元素。
        S.dom.chatAvatarPreviewCard = document.getElementById('chat-avatar-preview-popup');
        S.dom.chatAvatarPreviewStatus = document.getElementById('chat-avatar-preview-status');
        S.dom.chatAvatarPreviewNote = document.getElementById('chat-avatar-preview-note');
        S.dom.chatAvatarPreviewImageShell = document.getElementById('chat-avatar-preview-image-shell');
        S.dom.chatAvatarPreviewImage = document.getElementById('chat-avatar-preview-image') as HTMLImageElement | null;
        S.dom.chatAvatarPreviewPlaceholder = document.getElementById('chat-avatar-preview-placeholder');
        S.dom.chatAvatarPreviewRefreshButton = document.getElementById('chatAvatarPreviewRefreshButton') as HTMLButtonElement | null;
        S.dom.chatAvatarPreviewCloseButton = document.getElementById('chatAvatarPreviewCloseButton');
        window.appChatAvatarState?.initialize();
        window.appChatAvatarEditor?.initialize();

        // —— 数据层：不管有无预览 UI 都执行（chat.html 没有预览卡片但仍需头像数据） ——

        // 头像数据优先级：IPC 刚注入的内存缓存 > localStorage > 空态
        //   1) 模块加载时 __nekoPendingAvatar 被消费后，cachedPreview 会被预先填好，
        //      那才是 Pet 窗口当前的实时头像，比 localStorage 里上次会话的数据更新。
        //   2) 否则退回读取当前角色的持久化头像。
        //   3) 都没有，则进入等待态。
        var stored = loadFromStorage();
        if (getExternalAvatarScope(cachedPreview) === 'stale') cachedPreview = null;
        if (cachedPreview && cachedPreview.dataUrl) {
            // Rebind the preview to its available model config after startup.
            // A follower's IPC portrait remains display-only after init as well.
            cachedPreview.cacheKey = getCurrentModelCacheKey();
            publishPreview(cachedPreview);
            setPreviewImage(cachedPreview.dataUrl);
            setPreviewStatus(
                translateLabel('chat.avatarPreviewReady', '头像已更新') + ' · ' + normalizeModelLabel(cachedPreview.modelType)
            );
            setPreviewNote(translateLabel('chat.avatarPreviewReadyHint', '这是从当前模型画布实时提取的头像预览。'));
        } else if (stored) {
            cachedPreview = { ...stored, ipcIdentity: getFollowerPreviewIdentity(stored.cacheKey) };
            syncAvatarToCardDrop(cachedPreview.dataUrl);
            setPreviewImage(cachedPreview.dataUrl);
            setPreviewStatus(
                translateLabel('chat.avatarPreviewReady', '头像已更新') + ' · ' + normalizeModelLabel(cachedPreview.modelType)
            );
            setPreviewNote(translateLabel('chat.avatarPreviewCachedHint', '已显示当前模型的缓存头像，点击刷新可重新生成。'));
            window.dispatchEvent(new CustomEvent('chat-avatar-preview-updated', {
                detail: {
                    dataUrl: cachedPreview.dataUrl,
                    modelType: cachedPreview.modelType,
                    capturedAt: cachedPreview.capturedAt,
                    source: 'storage'
                }
            }));
        } else {
            cachedPreview = null;
            // 首次运行没有缓存头像时，角色身份不应被头像捕获阻塞。
            syncAvatarToCardDrop('');
            setPreviewImage('');
            setPreviewStatus(translateLabel('chat.avatarPreviewWaiting', '等待当前模型头像缓存生成'));
            setPreviewNote(translateLabel('chat.avatarPreviewCardNote', '将基于当前显示中的 Live2D / VRM / MMD 模型生成头像。'));
        }

        bindModelLoadListeners();
        scheduleAutoCapture('init');

        // 清理已删除角色的残留头像（不阻塞初始化）
        purgeOrphanedAvatars();

        // —— UI 层：独立弹窗绑定 ——
        // 弹窗 DOM 在 chat.html / index.html 中都存在；避免重复绑定。
        const popup = S.dom.chatAvatarPreviewCard;
        const refreshButton = S.dom.chatAvatarPreviewRefreshButton;
        const closeButton = S.dom.chatAvatarPreviewCloseButton;

        if (!popup || !refreshButton || !closeButton) {
            return;
        }

        // 触发按钮：老版 index.html 聊天面板内的按钮 + 新版 React 聊天头部按钮
        bindTriggerButton(S.dom.avatarPreviewButton);
        bindTriggerButton(S.dom.avatarPreviewHeaderButton);

        refreshButton.addEventListener('click', function () {
            renderAvatarPreview({ forceRefresh: true, trigger: activeTrigger, manualCrop: true });
        });

        closeButton.addEventListener('click', function () {
            setPreviewVisible(false);
        });

        document.addEventListener('pointerdown', handleOutsidePointer, true);
        document.addEventListener('keydown', handleEscapeKey, true);
        window.addEventListener('resize', handleViewportChange);
        window.addEventListener('scroll', handleViewportChange, true);
    };

    /**
     * 外部 API：允许其他模块（如 React 聊天窗口）手动打开弹窗。
     * @param {HTMLElement} [trigger] - 触发按钮，用于定位
     * @param {Object} [options]
     */
    mod.showPopup = function showPopup(trigger, options) {
        const opts = Object.assign({ trigger: trigger || null }, options || {});
        return renderAvatarPreview(opts);
    };

    mod.hidePopup = function hidePopup() {
        setPreviewVisible(false);
    };

    /**
     * 外部 API：让其他脚本追加触发按钮（例如动态生成的 DOM）。
     */
    mod.registerTrigger = function registerTrigger(button) {
        bindTriggerButton(button);
    };

    mod.getCachedPreview = function getCachedPreview() {
        return cachedPreview ? {
            cacheKey: cachedPreview.cacheKey,
            dataUrl: cachedPreview.dataUrl,
            modelType: cachedPreview.modelType,
            capturedAt: cachedPreview.capturedAt
        } : null;
    };

    mod.getCurrentAvatarDataUrl = function getCurrentAvatarDataUrl() {
        if (tutorialAvatarOverrideDataUrl) return tutorialAvatarOverrideDataUrl;
        const custom = window.appChatAvatarState?.getDataUrl();
        if (custom) return custom;
        return mod.getModelAvatarDataUrl();
    };

    function isCurrentBroadcastAvatarModel(scope: AvatarScope | null): scope is AvatarScope {
        return !!scope && scope.name === window.lanlan_config?.lanlan_name &&
            scope.modelKey === getCurrentModelCacheKey();
    }

    function getCommittedBroadcastAvatarScope() {
        const scope = committedBroadcastAvatarScope;
        if (!isCurrentBroadcastAvatarModel(scope)) return null;
        const pageRevision = window.lanlan_config.switch_revision;
        if (scope.revision === pageRevision) return scope;
        const restored = restoredOwnerBroadcastScope;
        return restored?.scope === scope && restored.pageRevision === pageRevision &&
            restored.attempt === S._switchAttemptCounter ? scope : null;
    }

    function isCommittedBroadcastAvatarScope(scope: AvatarScope | null) {
        const current = getCommittedBroadcastAvatarScope();
        return !!current && scope?.name === current.name && scope.revision === current.revision &&
            scope.modelKey === current.modelKey;
    }

    function waitForFollowerModelLookup(lookup: Promise<void>, signal?: AbortSignal): Promise<void> {
        if (!signal) return lookup;
        if (signal.aborted) return Promise.resolve();
        // A popup's timeout stops waiting, not the lookup shared with switch recovery.
        return new Promise(resolve => {
            const finish = () => {
                signal.removeEventListener('abort', finish);
                resolve();
            };
            signal.addEventListener('abort', finish, { once: true });
            lookup.then(finish, finish);
        });
    }

    function waitForFollowerScope(identity: AvatarScope, signal?: AbortSignal): Promise<void> {
        if (signal?.aborted) return Promise.resolve();
        return new Promise(resolve => {
            const deadline = setTimeout(finish, 5000);
            function finish() {
                clearTimeout(deadline);
                window.removeEventListener('neko:avatar-scope-committed', onScope);
                signal?.removeEventListener('abort', finish);
                resolve();
            }
            function onScope(event: Event) {
                const { name, revision } = (event as CustomEvent<AvatarScope>).detail;
                if (name === identity.name && revision === identity.revision) finish();
            }
            window.addEventListener('neko:avatar-scope-committed', onScope);
            signal?.addEventListener('abort', finish, { once: true });
        });
    }

    // Observe the character commit, not the early configuration/revision assignment.
    // The Pet and its follower can finish the same switch in either order.
    mod.onCharacterScopeCommitted = function (name, revision, refreshFollowerModel = false, signal,
        onFollowerModelTypeChanged, refreshFollowerTypeOnly = false) {
        const config = window.lanlan_config;
        if (!name || name !== config?.lanlan_name) return;
        if (isCardDropIdentityFollowerWindow() && (refreshFollowerModel ||
            (followerCommittedModel?.name === name && !followerCommittedModel.key &&
                followerCommittedModel.revision !== revision))) {
            // Chat has no renderer to update its bootstrap key. Resolve the same named
            // page configuration used at startup, without delaying the character commit.
            const previous = followerCommittedModel;
            const type = getCurrentModelType();
            const attempt = S._switchAttemptCounter || 0;
            // An IPC bootstrap omits the revision; rollback restores the same unstamped scope as 0.
            const pageRevision = config.switch_revision ?? 0;
            const isSwitchCommit = S.isSwitchingCatgirl && S._committedChatScopeAttempt === attempt &&
                S._currentSwitchAttemptId === attempt;
            const committedPageRevision = S._committedChatScopeRevision ?? pageRevision;
            const lookupPageRevision = revision || (isSwitchCommit ? committedPageRevision : pageRevision);
            if (lookupPageRevision !== pageRevision) {
                // A queued receipt may advance the page before this role commits. Keep the committed
                // page revision for rollback without turning an unstamped receipt into a stamped one.
                if (isSwitchCommit && lookupPageRevision === committedPageRevision) {
                    followerCommittedModel = {name, revision, pageRevision: lookupPageRevision, attempt, type, key: ''};
                }
                return;
            }
            const samePendingModel = previous?.name === name && previous.type === type && !previous.key;
            const sameReceipt = samePendingModel && previous.revision === revision && previous.pageRevision === pageRevision;
            if (sameReceipt && previous.attempt === attempt && previous.lookup) {
                if (onFollowerModelTypeChanged) previous.onTypeChange = onFollowerModelTypeChanged;
                if (refreshFollowerTypeOnly) previous.typeOnlyAttempt = attempt;
                return waitForFollowerModelLookup(previous.lookup, signal);
            }
            // A newer stamped receipt for the same role can supersede the request, not its recovery intent.
            const carryIntent = sameReceipt || (samePendingModel && revision > 0 && revision >= previous.revision);
            const onTypeChange = onFollowerModelTypeChanged || (carryIntent ? previous.onTypeChange : undefined);
            const typeOnlyAttempt = refreshFollowerTypeOnly ? attempt : (carryIntent ? previous.typeOnlyAttempt : undefined);
            // Legacy receipts have no ordering stamp even when the page inherited one.
            const model: FollowerModel = {name, revision, pageRevision, attempt, type, key: '', onTypeChange, typeOnlyAttempt};
            followerCommittedModel = model;
            const lookupSignal = window.AbortSignal?.timeout?.(5000);
            model.lookup = fetch('/api/config/page_config?lanlan_name=' + encodeURIComponent(name), {
                cache: 'no-store', signal: lookupSignal
            })
                .then(response => response.ok ? response.json() : null)
                .then((data: (ModelConfig & { success?: boolean }) | null) => {
                    const currentConfig = window.lanlan_config;
                    if (!data?.success || data.lanlan_name !== name || model !== followerCommittedModel ||
                        currentConfig?.lanlan_name !== name || getCurrentModelType() !== model.type ||
                        (currentConfig.switch_revision ?? 0) !== model.pageRevision ||
                        (S._switchAttemptCounter || 0) !== model.attempt) return;
                    const reportedType = String(data.model_type || '').toLowerCase();
                    const subType = String(data.live3d_sub_type || '').toLowerCase();
                    const hasValidType = ['live2d', 'vrm', 'mmd', 'pngtuber'].includes(reportedType)
                        || (reportedType === 'live3d' && ['vrm', 'mmd'].includes(subType));
                    const resolvedType = modelTypeFromConfig(data);
                    const typeChanged = resolvedType !== model.type;
                    if (typeChanged) {
                        // Recover only from a verified, current response with a real type change.
                        if (!hasValidType) return;
                        const recover = model.onTypeChange;
                        model.onTypeChange = undefined;
                        if (recover) return recover(revision);
                        // An unstamped role switch can already be under way without changing the page revision.
                        if (model.typeOnlyAttempt !== (S._switchAttemptCounter || 0)) return;
                    }
                    const path = typeof data.model_path === 'string' ? data.model_path.trim() : '';
                    const key = resolvedType === 'pngtuber' ? pngtuberCacheKey(data.pngtuber)
                        : resolvedType === 'vrm' ? vrmCacheKey(path) : resolvedType + ':' + path;
                    if (key.endsWith(':')) return;
                    const previousDataUrl = mod.getCurrentAvatarDataUrl();
                    if (typeChanged) {
                        currentConfig.model_type = reportedType;
                        currentConfig.live3d_sub_type = reportedType === 'live3d' ? subType : '';
                        model.type = resolvedType;
                    }
                    model.key = key;
                    model.onTypeChange = undefined;
                    const dataUrl = mod.getCurrentAvatarDataUrl();
                    // Existing replies may have rendered before this stored portrait became usable.
                    if (dataUrl && dataUrl !== previousDataUrl) {
                        window.dispatchEvent(new CustomEvent('chat-avatar-display-updated', {
                            detail: { dataUrl, modelType: model.type, source: 'follower-model-key' }
                        }));
                    }
                    mod.onCharacterScopeCommitted(name, revision);
                }).catch(() => { /* No verified model identity; do not request with the bootstrap key. */ })
                .finally(() => { model.lookup = null; });
            return waitForFollowerModelLookup(model.lookup, signal);
        }
        const modelKey = getCurrentModelCacheKey();
        if (!Number.isSafeInteger(revision) ||
            revision <= 0 || revision !== config.switch_revision || !modelKey || modelKey.endsWith(':')) return;
        const scope = { name, revision, modelKey };
        if (isCommittedBroadcastAvatarScope(scope)) return;
        committedBroadcastAvatarScope = scope;
        restoredOwnerBroadcastScope = null;
        window.dispatchEvent(new CustomEvent('neko:avatar-scope-committed', { detail: { ...scope } }));
    };

    mod.resumeRestoredFollowerAvatar = function () {
        const model = followerCommittedModel;
        const {lanlan_name: name, switch_revision: restoredRevision} = window.lanlan_config || {};
        const pageRevision = restoredRevision ?? 0;
        const attempt = S._switchAttemptCounter || 0;
        const isRestoredModel = () => model && model === followerCommittedModel &&
            model.name === name && model.pageRevision === pageRevision && model.type === getCurrentModelType() &&
            name === window.lanlan_config?.lanlan_name && pageRevision === (window.lanlan_config.switch_revision ?? 0) &&
            (S._switchAttemptCounter || 0) === attempt;
        if (!model || !name || !isCardDropIdentityFollowerWindow() || !isRestoredModel()) return;
        if (model.key) {
            // The key can already be ready while the newer attempt discarded Pet's portrait.
            // Retry only an existing exact scope; never turn an unstamped model into a stamped one.
            const scope = getCommittedBroadcastAvatarScope();
            if (scope && scope.revision === model.revision) {
                window.dispatchEvent(new CustomEvent('neko:avatar-scope-restored', { detail: { ...scope } }));
            }
            return;
        }
        // Any prior full-recovery callback belongs to the switch attempt before this rollback.
        model.onTypeChange = undefined;
        const refreshTypeOnly = !!model.revision || (!pageRevision && model.typeOnlyAttempt === model.attempt);
        model.attempt = attempt;
        const refresh = () => mod.onCharacterScopeCommitted(name, model.revision, true, undefined, undefined, refreshTypeOnly);
        const pending = model.lookup;
        const lookup = refresh();
        // A response discarded just before the rollback can still be in its final microtask.
        return pending && lookup ? lookup.then(() => { if (isRestoredModel() && !model.key) return refresh(); }) : lookup;
    };

    mod.resumeRestoredOwnerAvatar = function () {
        const scope = committedBroadcastAvatarScope;
        if (isCardDropIdentityFollowerWindow() || !isCurrentBroadcastAvatarModel(scope)) return;
        // Pet keeps its latest observed page revision even when the prior model is restored.
        // Permit only the last committed model and only until another attempt or revision takes over.
        restoredOwnerBroadcastScope = {
            scope, pageRevision: window.lanlan_config.switch_revision, attempt: S._switchAttemptCounter
        };
        window.dispatchEvent(new CustomEvent('neko:avatar-scope-restored', { detail: { ...scope } }));
    };

    mod.getScopedOwnerPreview = function (scope) {
        if (isCardDropIdentityFollowerWindow() || !isCommittedBroadcastAvatarScope(scope) ||
            !cachedPreview || !hasUsableCachedPreview() || cachedPreview.displayOnly || !isRasterImageDataUrl(cachedPreview.dataUrl) ||
            cachedPreview.modelType !== getCurrentModelType()) return null;
        return mod.getCachedPreview();
    };

    mod.setScopedExternalAvatar = function (dataUrl, modelType, scope) {
        if (!isCardDropIdentityFollowerWindow() || !isCommittedBroadcastAvatarScope(scope) ||
            !isRasterImageDataUrl(dataUrl) || modelType !== getCurrentModelType()) return;
        if (externalAvatarPreview && getExternalAvatarScope(externalAvatarPreview) === 'current' &&
            externalAvatarPreview.dataUrl === dataUrl && externalAvatarPreview.modelType === modelType) return;
        applyExternalAvatar(dataUrl, modelType);
    };

    // The model avatar alone: never the tutorial override or the persisted custom image.
    mod.getModelAvatarDataUrl = function getModelAvatarDataUrl() {
        return modelPreviewForDisplay()?.dataUrl || '';
    };

    mod.hasCurrentModelAvatar = function () {
        return !!modelPreviewForDisplay(true);
    };

    mod.getCurrentAvatarModelType = function getCurrentAvatarModelType() {
        if (tutorialAvatarOverrideDataUrl) return tutorialAvatarOverrideModelType || getCurrentModelType();
        return modelPreviewForDisplay()?.modelType || getCurrentModelType();
    };

    mod.setTutorialAvatarOverride = function setTutorialAvatarOverride(dataUrl, modelType) {
        tutorialAvatarOverrideDataUrl = dataUrl || '';
        tutorialAvatarOverrideModelType = modelType || '';
        window.dispatchEvent(new CustomEvent('chat-avatar-display-updated', {
            detail: {
                dataUrl: tutorialAvatarOverrideDataUrl,
                modelType: tutorialAvatarOverrideModelType,
                source: 'tutorial_override'
            }
        }));
    };

    mod.clearTutorialAvatarOverride = function clearTutorialAvatarOverride() {
        if (!tutorialAvatarOverrideDataUrl && !tutorialAvatarOverrideModelType) return;
        tutorialAvatarOverrideDataUrl = '';
        tutorialAvatarOverrideModelType = '';
        window.dispatchEvent(new CustomEvent('chat-avatar-display-updated', {
            detail: {
                dataUrl: mod.getCurrentAvatarDataUrl(),
                modelType: mod.getCurrentAvatarModelType(),
                source: 'tutorial_override_clear'
            }
        }));
    };

    /**
     * 多窗口模式：由 preload / IPC 调用，设置从 Pet 窗口获取的头像
     * @param {string} dataUrl - base64 data URL
     * @param {string} [modelType] - 'live2d' | 'vrm' | 'mmd' | 'pngtuber'
     */
    mod.setExternalAvatar = function setExternalAvatar(dataUrl, modelType, options) {
        // Uncorrelated thumbnails may fill an empty preview but cannot replace a
        // manual result. Committed owner updates above have their own scope check.
        if (dataUrl && !options?.isCurrentIdentity && manualPreview?.sourceRequested &&
            manualPreviewOwnsPopup() && hasUsableCachedPreview()) return;
        applyExternalAvatar(dataUrl, modelType, options);
    };

    const applyExternalAvatar: ChatAvatar['setExternalAvatar'] = (dataUrl, modelType, { displayOnly = false, isCurrentIdentity } = {}) => {
        externalAvatarDataUrl = dataUrl || '';
        externalAvatarModelType = modelType || '';
        externalAvatarPreview = null;

        // 把 IPC 注入的头像合并进 cachedPreview，让 renderAvatarPreview 的快路径直接命中，
        // 避免弹窗打开时再发一次 IPC（可能超时 → 用户看到失败态）。
        if (externalAvatarDataUrl) {
            const { lanlan_name: name, switch_revision: revision } = window.lanlan_config || {};
            const key = getCurrentModelCacheKey();
            const follower = isCardDropIdentityFollowerWindow();
            cachedPreview = {
                ownsIpcIdentity: isCurrentIdentity || (name ? () => {
                    const current = window.lanlan_config;
                    return current?.lanlan_name === name && current.switch_revision === revision;
                } : undefined),
                cacheKey: key,
                dataUrl: externalAvatarDataUrl,
                modelType: externalAvatarModelType || getCurrentModelType(),
                capturedAt: Date.now(),
                // Chat followers may show the owner window's portrait but do not own its cache.
                displayOnly: displayOnly || follower,
                ipcIdentity: getFollowerPreviewIdentity(key),
            };
            externalAvatarPreview = cachedPreview;
            publishPreview(cachedPreview);
        }

        // 如果弹窗已打开且本地没有本窗口可采集的模型，就直接把 IPC 数据显示出来。
        const card = S.dom && S.dom.chatAvatarPreviewCard;
        const hasLocalPortrait = !!(window.avatarPortrait && typeof window.avatarPortrait.capture === 'function');
        if (externalAvatarDataUrl && card && !card.hidden && !hasLocalPortrait) {
            setPreviewImage(externalAvatarDataUrl);
            if (!manualPreviewOwnsPopup()) {
                setPreviewStatus(
                    translateLabel('chat.avatarPreviewReady', '头像已更新') + ' · ' + normalizeModelLabel(externalAvatarModelType),
                    { background: true }
                );
                setPreviewNote(translateLabel('chat.avatarPreviewReadyHint', '这是从当前模型画布实时提取的头像预览。'));
            }
        }
        window.dispatchEvent(new CustomEvent('chat-avatar-preview-updated', {
            detail: { dataUrl: externalAvatarDataUrl, modelType: externalAvatarModelType, source: 'ipc' }
        }));
    };

    mod.getExternalAvatar = function getExternalAvatar() {
        return externalAvatarDataUrl ? { dataUrl: externalAvatarDataUrl, modelType: externalAvatarModelType } : null;
    };

    mod.refreshDisplayedAvatar = function () {
        setPreviewImage(mod.getCurrentAvatarDataUrl());
        const status = S.dom.chatAvatarPreviewStatus;
        if (status && !cropperState) {
            if (window.appChatAvatarEditor?.getCandidateDataUrl()) {
                status.textContent = translateLabel('chatAvatar.custom.ready', '图片待保存');
            } else if (!window.appChatAvatarEditor?.getState().editing) {
                status.textContent = window.appChatAvatarState?.getDataUrl()
                    ? translateLabel('chatAvatar.custom.custom', '自定义头像')
                    : modelPreviewStatus || status.textContent;
            }
        }
    };
    mod.cancelModelPreviewCapture = function () {
        const wasCapturing = isCapturing;
        ++activeCaptureToken;
        isCapturing = false;
        activeCaptureCardVisible = false;
        setLoadingState(false);
        closeCropperIfOpen();
        // The retired capture never caches its result, so capture the model again silently.
        if (wasCapturing) scheduleAutoCapture('retired-capture');
    };
    mod.openUploadCropper = function (source) {
        return openAvatarCropper(source.url, null, source.width, source.height, {});
    };
    mod.closeUploadCropper = closeCropperIfOpen;
    mod.normalizeUploadCrop = function (url, crop, size) {
        return cropSourceToAvatar(url, crop, { preserveTransparency: true, size: size });
    };
    mod.chooseAvatarFile = function (file) { return window.appChatAvatarEditor.chooseFile(file); };
    mod.saveCustomAvatar = function () { return window.appChatAvatarEditor.save(); };
    mod.cancelCustomEdit = function () { return window.appChatAvatarEditor.cancel(); };
    mod.restoreModelAvatar = function () { return window.appChatAvatarEditor.restore(); };
    mod.getCustomEditState = function () { return window.appChatAvatarEditor.getState(); };

    window.appChatAvatar = mod;
    window.restorePendingIpcAvatar?.();
    if (window.__nekoPendingTutorialChatIdentity) {
        if (window.__nekoPendingTutorialChatIdentity.active) {
            mod.setTutorialAvatarOverride(
                window.__nekoPendingTutorialChatIdentity.avatarDataUrl,
                window.__nekoPendingTutorialChatIdentity.modelType
            );
        } else {
            mod.clearTutorialAvatarOverride();
        }
        delete window.__nekoPendingTutorialChatIdentity;
    }
}
