/**
 * frontend/app-shell/src/avatar/cat-playground/idle-assets-and-question.ts
 * Migrated 1:1 from static/avatar/avatar-ui-buttons/idle-assets-and-question.js (Track 1B-C4b).
 * Strictly zero top-level side effects: runtime initialization runs only when
 * `initIdleAssetsAndQuestion()` executes via `window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-base')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { avatarBaseState } from '../floating-controls/state';
import {
    _cancelNekoIdleCat1VisualAction,
    _clearNekoIdleThoughtBubble,
    _getNekoIdleCat1VisualActionProfile,
    _getNekoIdleVisualActionTier,
    _isAnyNekoIdleCat1IndependentActionActive,
    _isNekoIdleCat1EatActionActive,
    _isNekoIdleCat1IndependentActionActive,
    _isNekoIdleCat1PlayActionActive,
    _isNekoIdleCat1PlaygroundMoveActive,
    _isNekoIdleCat1StretchActionActive,
    _isNekoIdleCat1VisualActionActive,
    _isNekoIdleDesktopWindowInteractionActionActive,
    _pickNekoIdleRandomVisualActionKey,
    _playNekoIdleCat1AmbientSound,
    _playNekoIdleCat1EatAction,
    _playNekoIdleCat1PlayAction,
    _playNekoIdleCat1VisualAction,
    _playNekoIdleSleepSound,
    _syncNekoIdleCat1AmbientSoundForTier,
    _syncNekoIdleSleepSoundForTier,
} from './idle-actions-and-audio';
import {
    _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW,
    _forEachNekoIdleReturnButton,
    _getNekoIdleReturnButtonFromArt,
    _getNekoIdleReturnContainerFromButton,
    _isAnyNekoIdleReturnDragActionActive,
    _isNekoIdleCat1EdgePeekActive,
    _isNekoIdleCat1SettledOnMinimizedSide,
    _isNekoIdleCompactSurfaceDragging,
    _isNekoIdleReturnDragActionActive,
} from './idle-drag-and-subactions';
import {
    _canNekoIdleCat1MoveSoloWithExpandedChat,
    _canScheduleNekoIdleCat1PairMove,
    _getNekoIdleCat1PairMoveChatTarget,
    _getNekoIdleDesktopChatMinimizedRect,
    _getNekoIdleReactChatMinimizedShell,
    _getNekoIdleVisibleElementRect,
    _hasNekoIdleCat1MoveVectorSpace,
    _hasNekoIdleCat1PlaygroundMoveSpace,
    _normalizeNekoIdleScreenRect,
    _startNekoIdleCat1PairMove,
    _syncNekoIdleReturnCurrentArt,
} from './idle-journey-and-presentation';
import {
    _clearNekoIdleCat1PlaygroundPointerListeners,
    _createNekoIdleCat1PlaygroundQuestionBlockClone,
    _getNekoIdleCat1PlaygroundYarnTarget,
    _isNekoIdleCat1PlaygroundCatPresentationStable,
    _isNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
    _releaseNekoIdleCat1PlaygroundDropLifecycle,
    _setNekoIdleCat1PlaygroundBodyPosition,
    _stopNekoIdleCat1PlaygroundPhysics,
} from './idle-playground';
import {
    _NEKO_CAT_IDLE_OBSERVATION_SOURCE_EVENT,
    _NEKO_CAT_MIND_ACTION_IDS,
    _NEKO_CAT_MIND_ACTION_REQUEST_EVENT,
    _NEKO_CAT_MIND_ACTION_RESULTS,
    _NEKO_CAT_MIND_ACTION_RESULT_EVENT,
    _NEKO_GOODBYE_IDLE_APPEARANCE_ATTR,
    _NEKO_GOODBYE_IDLE_APPEARANCE_BALL,
    _NEKO_GOODBYE_IDLE_APPEARANCE_CAT,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX,
    _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_CLICK_EVENT,
    _NEKO_IDLE_CAT1_QUESTION_MARK_ASSET_URL,
    _NEKO_IDLE_CAT1_QUESTION_MARK_KEY_SEQUENCE,
    _NEKO_IDLE_CAT1_QUESTION_MARK_VISIBLE_MS,
    _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
    _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX,
    _NEKO_IDLE_RETURN_DEFAULT_Z_INDEX,
    _NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS,
    _NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_ITEM_ASSET_URLS,
    _NEKO_IDLE_THOUGHT_BUBBLE_POP_ASSET_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_ASSET_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_VISIBLE_MS,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_CAT2,
    _NEKO_IDLE_TIER_CAT3,
    _NEKO_IDLE_TIER_NONE,
} from '../floating-controls/constants';
import {
    _getActiveNekoIdleReturnTier,
    _getNekoCatAppearanceUrl,
    _nekoIdleCat1AmbientSoundState,
    _nekoIdleCat1QuestionMarkKeyboardState,
    _nekoIdleSleepSoundState,
    isNekoIdleCatAudioEnabled,
} from '../floating-controls/core';
export function _logNekoIdleReturnDragDebug(stage?: any, detail?: any) {
    try {
        const enabled = window.__NEKO_IDLE_RETURN_DRAG_DEBUG === true ||
            (window.localStorage && window.localStorage.getItem('nekoIdleReturnDragDebug') === '1');
        if (!enabled || !window.console || typeof window.console.debug !== 'function') return;
        window.console.debug('[NekoIdleReturnDrag]', stage, detail || {});
    } catch (_: any) {}
}


export function _getNekoIdleReturnAssetVersionSuffix() {
    return avatarBaseState.returnAssetVersion
        ? `?v=${encodeURIComponent(avatarBaseState.returnAssetVersion)}`
        : '';
}


export function _normalizeNekoIdleReturnTier(tier?: any) {
    if (tier === _NEKO_IDLE_TIER_CAT2 || tier === _NEKO_IDLE_TIER_CAT3 || tier === _NEKO_IDLE_TIER_NONE) {
        return tier;
    }
    return _NEKO_IDLE_TIER_CAT1;
}


export function _normalizeNekoGoodbyeIdleAppearance(mode?: any) {
    return mode === _NEKO_GOODBYE_IDLE_APPEARANCE_BALL
        ? _NEKO_GOODBYE_IDLE_APPEARANCE_BALL
        : _NEKO_GOODBYE_IDLE_APPEARANCE_CAT;
}


export function _getNekoGoodbyeIdleAppearance() {
    try {
        if (typeof window.getNekoGoodbyeIdleAppearance === 'function') {
            return _normalizeNekoGoodbyeIdleAppearance(window.getNekoGoodbyeIdleAppearance());
        }
    } catch (_: any) {}
    return _normalizeNekoGoodbyeIdleAppearance(window.__nekoGoodbyeIdleAppearance);
}


export function _setNekoGoodbyeIdleAppearanceForButton(button?: any, mode?: any) {
    if (!button) return;
    const appearance = _normalizeNekoGoodbyeIdleAppearance(mode);
    button.setAttribute(_NEKO_GOODBYE_IDLE_APPEARANCE_ATTR, appearance);
    const container = button.closest('[id$="-return-button-container"]');
    if (container) {
        container.setAttribute(_NEKO_GOODBYE_IDLE_APPEARANCE_ATTR, appearance);
    }
}


export function _isNekoGoodbyeIdleBallButton(button?: any) {
    if (!button) return false;
    const container = button.closest('[id$="-return-button-container"]');
    const raw = (container && container.getAttribute(_NEKO_GOODBYE_IDLE_APPEARANCE_ATTR)) ||
        button.getAttribute(_NEKO_GOODBYE_IDLE_APPEARANCE_ATTR) ||
        _getNekoGoodbyeIdleAppearance();
    return _normalizeNekoGoodbyeIdleAppearance(raw) === _NEKO_GOODBYE_IDLE_APPEARANCE_BALL;
}


export function _isNekoNativeReturnBallDragDisabled() {
    const runtime: any = window.__NEKO_DESKTOP_RUNTIME__ || {};
    return !!(
        window.__NEKO_DISABLE_NATIVE_RETURN_BALL_DRAG__ ||
        runtime.disableNativeReturnBallDrag
    );
}


export function _isNekoDesktopLinuxRuntime() {
    const runtime: any = window.__NEKO_DESKTOP_RUNTIME__ || {};
    return !!(
        runtime.isLinux ||
        runtime.isLinuxX11 ||
        runtime.platform === 'linux'
    );
}


export function _isNekoIdleCat1NativeWaylandRuntime() {
    const runtime: any = window.__NEKO_DESKTOP_RUNTIME__ || {};
    return window.__NEKO_MULTI_WINDOW__ === true && runtime.isWayland === true;
}


export function _isNekoIdleCat1NativeWaylandSelfBallRuntime() {
    const runtime: any = window.__NEKO_DESKTOP_RUNTIME__ || {};
    return _isNekoIdleCat1NativeWaylandRuntime() && runtime.isNiriWayland !== true;
}


// Resolve after the owner has picked its normal slot. Never re-roll a
// random asset, start a runner, or turn a missing override into a rejection.
export function _resolveNekoCatMoodAsset(normal?: any, tier?: any, pose?: any) {
    const registry = window.NekoCatResourceRegistry;
    const appearance = window.nekoCatMind?.getAppearanceState?.();
    if (!normal || !appearance || !registry?.resolveStateAppearanceUrl) return normal;
    const variant = registry.resolveStateAppearanceUrl(appearance.name, tier, pose, () => normal,
        { random: false, sadVariant: appearance.sadVariant });
    if (!variant || variant === normal) return normal;
    const a = registry.getAppearanceVisibleInsets(normal);
    const b = registry.getAppearanceVisibleInsets(variant);
    if (!a || !b) return normal;
    // Registered idle variants share the idle support hull.
    if (pose === 'idle' && registry.getStatePoseBaseUrl?.(variant)) return variant;
    if (['left', 'right', 'top', 'bottom'].some((key: any) => a[key] !== b[key])) return normal;
    if (pose !== 'idle' && (!registry.getAppearanceDurationMs(normal) ||
        registry.getAppearanceDurationMs(normal) !== registry.getAppearanceDurationMs(variant))) return normal;
    return variant;
}


export function _getNekoIdleReturnAssetUrl(tier?: any, button?: any) {
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    const versionSuffix = _getNekoIdleReturnAssetVersionSuffix();
    const slot = normalizedTier === _NEKO_IDLE_TIER_CAT2 ? 'idle.cat2' :
        (normalizedTier === _NEKO_IDLE_TIER_CAT3 ? 'idle.cat3' : 'idle.cat1');
    const normal = _getNekoCatAppearanceUrl(slot, { random: false });
    const src = _resolveNekoCatMoodAsset(normal, normalizedTier, 'idle');
    const url = src ? `${src}${versionSuffix}` : '';
    if (button?.__nekoFailedIdleMoodSrc && normalizedTier === _NEKO_IDLE_TIER_CAT1) {
        if (url === button.__nekoFailedIdleMoodSrc) return normal + versionSuffix;
        button.__nekoFailedIdleMoodSrc = '';
    }
    return url;
}


const _NEKO_IDLE_CAT1_HOVER_ASSET_SLOTS = Object.freeze([
    'click.cat1', 'action.cat1.wag_1', 'action.cat1.wag_2'
]);


export function _getNekoIdleReturnClickAssetUrl(tier?: any, options: any = {}, selection: any = null) {
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    const versionSuffix = _getNekoIdleReturnAssetVersionSuffix();

    const getDefault = () => {
        let slot = normalizedTier === _NEKO_IDLE_TIER_CAT2 ? 'click.cat2' :
            (normalizedTier === _NEKO_IDLE_TIER_CAT3 ? 'click.cat3' : 'click.cat1');
        if (normalizedTier === _NEKO_IDLE_TIER_CAT1 && options.userInitiated === true) {
            const slots = _NEKO_IDLE_CAT1_HOVER_ASSET_SLOTS;
            slot = slots[Math.floor(Math.random() * slots.length)];
        }
        const url = _getNekoCatAppearanceUrl(slot, { random: false });
        return url ? url + versionSuffix : '';
    };
    // Draw from the happy pool only if no variant exists or its image fails to load.
    const mood = window.nekoCatMind?.getAppearanceState?.();
    const variant = mood && window.NekoCatResourceRegistry?.resolveStateAppearanceUrl?.(
        mood.name, normalizedTier, 'hover', () => '', { random: false });
    if (!variant) return getDefault();
    if (selection) selection.fallback = getDefault;
    return variant + versionSuffix;
}


export function _getNekoIdleCat1WalkingAssetUrl() {
    const src = _resolveNekoCatMoodAsset(_getNekoCatAppearanceUrl('movement.cat1.walking', { random: false }), 'cat1', 'walking');
    return src ? `${src}${_getNekoIdleReturnAssetVersionSuffix()}` : '';
}


export function _getNekoIdleCat1StretchAssetUrl() {
    const src = _resolveNekoCatMoodAsset(_getNekoCatAppearanceUrl('movement.cat1.stretch', { random: false }), 'cat1', 'stretch');
    return src ? `${src}${_getNekoIdleReturnAssetVersionSuffix()}` : '';
}


export function _getNekoIdleCat1VisualActionAssetUrlForSlot(slot?: any) {
    const src = _getNekoCatAppearanceUrl(slot, { random: false });
    return src ? `${src}${_getNekoIdleReturnAssetVersionSuffix()}` : '';
}


export function _getNekoIdleCat1HappyAssetUrl() {
    return _getNekoIdleCat1VisualActionAssetUrlForSlot('action.cat1.happy');
}


export function _getNekoIdleCat1TouchAssetUrl() {
    return _getNekoIdleCat1VisualActionAssetUrlForSlot('action.cat1.touch');
}


export function _getNekoIdleCat1Cosplay1AssetUrl() {
    return _getNekoIdleCat1VisualActionAssetUrlForSlot('action.cat1.cosplay_1');
}


export function _getNekoIdleCat1InteractiveAssetUrl() {
    const src = _getNekoCatAppearanceUrl('movement.cat1.interactive', { random: false });
    return src ? `${src}${_getNekoIdleReturnAssetVersionSuffix()}` : '';
}


export function _getNekoIdleReturnDragAssetUrl(tier?: any) {
    const urls = avatarBaseState.returnDragAssetUrlsByTier[_normalizeNekoIdleReturnTier(tier)] || null;
    const src = urls && urls[0] ? urls[0] : '';
    return src ? `${src}${_getNekoIdleReturnAssetVersionSuffix()}` : '';
}


export function _pickNekoIdleReturnDragAssetUrl(tier?: any) {
    const urls = avatarBaseState.returnDragAssetUrlsByTier[_normalizeNekoIdleReturnTier(tier)] || null;
    if (!urls || !urls.length) return '';
    const src = _resolveNekoCatMoodAsset(urls[Math.floor(Math.random() * urls.length)] || urls[0] || '',
        _normalizeNekoIdleReturnTier(tier), 'drag');
    return src ? `${src}${_getNekoIdleReturnAssetVersionSuffix()}` : '';
}


export function _getNekoIdleSleepSoundConfig(tier?: any) {
    return avatarBaseState.sleepSoundByTier[_normalizeNekoIdleReturnTier(tier)] || null;
}


export function _buildNekoIdleSoundUrl(src?: any) {
    return src ? src + _getNekoIdleReturnAssetVersionSuffix() : '';
}


export function _pickNekoIdleThoughtBubbleBgAsset(tier?: any) {
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    const roll = Math.random();
    const useSleeping = (normalizedTier === _NEKO_IDLE_TIER_CAT2 && roll < 1 / 3) ||
        (normalizedTier === _NEKO_IDLE_TIER_CAT3 && roll < 2 / 3);
    return {
        assetUrl: useSleeping ? _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_ASSET_URL : _NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL,
        visibleMs: _NEKO_IDLE_THOUGHT_BUBBLE_VISIBLE_MS,
        sleeping: useSleeping
    };
}


export function _getNekoIdleThoughtBubbleBgAssetUrl(assetUrl?: any, restartToken: any = 0) {
    const normalizedAssetUrl = assetUrl || _NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL;
    const baseUrl = `${normalizedAssetUrl}${_getNekoIdleReturnAssetVersionSuffix()}`;
    const normalizedToken = Math.max(0, Number(restartToken) || 0);
    if (!normalizedToken) return baseUrl;
    const separator = baseUrl.includes('?') ? '&' : '?';
    return `${baseUrl}${separator}restart=${encodeURIComponent(String(normalizedToken))}`;
}


export function _preloadNekoIdleThoughtBubblePopAsset() {
    if (avatarBaseState.thoughtBubblePopPreloadImage || typeof window === 'undefined' || typeof window.Image !== 'function') return;
    try {
        const img = new window.Image();
        img.decoding = 'async';
        img.src = _getNekoIdleThoughtBubbleBgAssetUrl(_NEKO_IDLE_THOUGHT_BUBBLE_POP_ASSET_URL);
        avatarBaseState.thoughtBubblePopPreloadImage = img;
    } catch (_: any) {}
}


export function _getNekoIdleThoughtBubbleItemAssetUrl(assetUrl?: any) {
    const normalizedUrl = assetUrl || _NEKO_IDLE_THOUGHT_BUBBLE_ITEM_ASSET_URLS[0] || '';
    return normalizedUrl ? `${normalizedUrl}${_getNekoIdleReturnAssetVersionSuffix()}` : '';
}


export function _pickNekoIdleThoughtBubbleItemAssetUrl(previousAssetUrl: any = '') {
    const urls = _NEKO_IDLE_THOUGHT_BUBBLE_ITEM_ASSET_URLS;
    if (!urls || !urls.length) return '';
    const availableUrls = urls.length > 1 && previousAssetUrl
        ? urls.filter((url?: any) => url !== previousAssetUrl)
        : urls;
    return availableUrls[Math.floor(Math.random() * availableUrls.length)] || availableUrls[0] || urls[0] || '';
}


export function _setNekoIdleThoughtBubbleFocusable(button?: any, focusable?: any) {
    const bubble = button && button.querySelector('.neko-idle-thought-bubble');
    if (!bubble) return;
    bubble.tabIndex = focusable ? 0 : -1;
}


export function _isNekoIdleThoughtBubbleEventTarget(event?: any) {
    const target = event && event.target;
    return !!(target && typeof target.closest === 'function' && target.closest('.neko-idle-thought-bubble'));
}


export function _isNekoIdleThoughtBubbleEventHit(button?: any, event?: any) {
    if (!button || !event) return false;
    if (_isNekoIdleThoughtBubbleEventTarget(event)) return true;
    if (!button.classList.contains(_NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS)) return false;
    const bubble = button.querySelector('.neko-idle-thought-bubble');
    if (!bubble || typeof bubble.getBoundingClientRect !== 'function') return false;
    const clientX = Number(event.clientX);
    const clientY = Number(event.clientY);
    if (!Number.isFinite(clientX) || !Number.isFinite(clientY)) return false;
    const rect = bubble.getBoundingClientRect();
    return clientX >= rect.left && clientX <= rect.right && clientY >= rect.top && clientY <= rect.bottom;
}


export function _stopNekoIdleSoundAudio(state?: any) {
    if (state && typeof state.audioRetryCleanup === 'function') {
        const cleanup = state.audioRetryCleanup;
        state.audioRetryCleanup = null;
        try { cleanup(); } catch (_: any) {}
    }
    if (state && state.fadeFrame) {
        if (typeof state.fadeFrame === 'function') {
            try { state.fadeFrame(); } catch (_: any) {}
        } else {
            cancelAnimationFrame(state.fadeFrame);
        }
        state.fadeFrame = 0;
    }
    if (state) {
        state.fadeToken = (state.fadeToken || 0) + 1;
    }
    const audio = state && state.audio;
    if (state) state.audio = null;
    if (!audio) return;
    try {
        audio.pause();
        audio.currentTime = 0;
    } catch (_: any) {}
}


export function _fadeOutNekoIdleSoundAudio(state?: any, durationMs?: any, { stopAtEnd = true }: any = {}) {
    if (state && typeof state.audioRetryCleanup === 'function') {
        const cleanup = state.audioRetryCleanup;
        state.audioRetryCleanup = null;
        try { cleanup(); } catch (_: any) {}
    }
    const audio = state && state.audio;
    if (!state || !audio) return;

    if (state.fadeFrame) {
        if (typeof state.fadeFrame === 'function') {
            try { state.fadeFrame(); } catch (_: any) {}
        } else {
            cancelAnimationFrame(state.fadeFrame);
        }
        state.fadeFrame = 0;
    }
    const token = (state.fadeToken || 0) + 1;
    state.fadeToken = token;
    const startAt = typeof performance !== 'undefined' && typeof performance.now === 'function'
        ? performance.now()
        : Date.now();
    const startVolume = Math.max(0, Math.min(1, Number(audio.volume) || 0));
    const fadeMs = Math.max(0, Number(durationMs) || 0);

    if (fadeMs <= 0 || startVolume <= 0) {
        if (stopAtEnd) _stopNekoIdleSoundAudio(state);
        return;
    }

    const scheduleFrame = (cb?: any) => {
        const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
        if (pacing && typeof pacing.requestPacedFrame === 'function') {
            return pacing.requestPacedFrame(cb);
        }
        return requestAnimationFrame(cb);
    };

    const step = (timestamp?: any) => {
        if (state.fadeToken !== token || state.audio !== audio) return;
        const now = Number.isFinite(Number(timestamp)) ? Number(timestamp) : Date.now();
        const progress = Math.min(1, Math.max(0, (now - startAt) / fadeMs));
        try {
            audio.volume = Math.max(0, startVolume * (1 - progress));
        } catch (_: any) {}
        if (progress >= 1 || audio.paused || audio.ended) {
            state.fadeFrame = 0;
            if (stopAtEnd) _stopNekoIdleSoundAudio(state);
            return;
        }
        state.fadeFrame = scheduleFrame(step);
    };

    state.fadeFrame = scheduleFrame(step);
    return () => {
        if (state.fadeToken !== token) return;
        if (state.fadeFrame) {
            if (typeof state.fadeFrame === 'function') {
                try { state.fadeFrame(); } catch (_: any) {}
            } else {
                cancelAnimationFrame(state.fadeFrame);
            }
        }
        state.fadeFrame = 0;
        state.fadeToken += 1;
        if (state.audio === audio) audio.volume = startVolume;
    };
}


// 系统音效音量（设置 › 语音）：0–1 的倍数，静音时是 0，这时和关了猫猫音效一样不播。
// 没有播放模块的页面（模型管理等预览页）没有这个入口，按原音量播
export function _readNekoIdleSfxGain() {
    const sfxGain = typeof window.getSfxGain === 'function' ? Number(window.getSfxGain()) : 1;
    return Number.isFinite(sfxGain) ? Math.max(0, Math.min(1, sfxGain)) : 1;
}


export function _prepareNekoIdleSound(state?: any, src?: any, volume?: any) {
    if (!state || !src) return null;
    const sfxGain = _readNekoIdleSfxGain();
    if (!isNekoIdleCatAudioEnabled() || sfxGain <= 0) {
        _stopNekoIdleSoundAudio(state);
        return null;
    }

    _stopNekoIdleSoundAudio(state);
    try {
        const audio: any = new window.Audio(_buildNekoIdleSoundUrl(src));
        audio.preload = 'auto';
        audio.__nekoIdleBaseVolume = Math.max(0, Math.min(1, Number(volume) || 0.2));
        audio.volume = audio.__nekoIdleBaseVolume * sfxGain;
        state.audio = audio;
        audio.addEventListener('ended', () => {
            if (state.audio === audio) {
                state.audio = null;
            }
        }, { once: true });
        return audio;
    } catch (_: any) {
        state.audio = null;
        return null;
    }
}


export function _startNekoIdleSound(state?: any, audio?: any, options: any = {}) {
    if (!audio || state.audio !== audio) return null;
    if (typeof state.audioRetryCleanup === 'function') {
        const cleanup = state.audioRetryCleanup;
        state.audioRetryCleanup = null;
        try { cleanup(); } catch (_: any) {}
    }
    // 准备和真正开播之间可能隔了一会儿（动作先摆姿势再出声），这期间音效音量可能改过：按现在的算
    const sfxGain = _readNekoIdleSfxGain();
    if (sfxGain <= 0) {
        _stopNekoIdleSoundAudio(state);
        return null;
    }
    if (typeof audio.__nekoIdleBaseVolume === 'number') audio.volume = audio.__nekoIdleBaseVolume * sfxGain;
    const allowAutoplayRetry = !!(options && options.retryOnNotAllowed === true);
    try {
        const playResult = audio.play();
        if (playResult && typeof playResult.then === 'function') {
            const playStarted = playResult.then(() => audio);
            playStarted.catch(() => {});
            audio.__nekoIdlePlayStarted = playStarted;
        } else {
            audio.__nekoIdlePlayStarted = null;
        }
        if (playResult && typeof playResult.catch === 'function') {
            playResult.catch((err?: any) => {
                if (typeof console !== 'undefined' && typeof console.warn === 'function') {
                    console.warn(
                        '[NekoIdleSound] audio.play() rejected:',
                        err && err.name ? err.name : err,
                        err && err.message ? err.message : ''
                    );
                }
                if (allowAutoplayRetry &&
                    err && err.name === 'NotAllowedError' &&
                    state.audio === audio &&
                    !audio.__nekoIdleAutoplayRetried &&
                    typeof window !== 'undefined' &&
                    typeof window.addEventListener === 'function') {
                    audio.__nekoIdleAutoplayRetried = true;
                    const onGesture = () => {
                        if (state.audioRetryCleanup === cleanup) {
                            state.audioRetryCleanup = null;
                        }
                        cleanup();
                        if (state.audio !== audio || !isNekoIdleCatAudioEnabled()) return;
                        _startNekoIdleSound(state, audio);
                    };
                    const cleanup = () => {
                        if (typeof window.removeEventListener === 'function') {
                            window.removeEventListener('pointerdown', onGesture, true);
                        }
                    };
                    state.audioRetryCleanup = cleanup;
                    window.addEventListener('pointerdown', onGesture, { once: true, capture: true });
                    return;
                }
                if (state.audio === audio) {
                    state.audio = null;
                }
                try {
                    audio.dispatchEvent(new Event('error'));
                } catch (_: any) {}
            });
        }
        return audio;
    } catch (_: any) {
        state.audio = null;
        return null;
    }
}


export function _playNekoIdleSound(state?: any, src?: any, volume?: any) {
    return _startNekoIdleSound(state, _prepareNekoIdleSound(state, src, volume));
}



export function _runAfterNekoIdleSoundStarted(state?: any, audio?: any, callback?: any) {
    if (!state || !audio || typeof callback !== 'function') return;

    const run = () => {
        if (state.audio !== audio || audio.paused || audio.ended) return;
        callback(audio);
    };
    const playStarted = audio.__nekoIdlePlayStarted;
    if (playStarted && typeof playStarted.then === 'function') {
        playStarted.then(run).catch(() => {});
        return;
    }
    run();
}


// Cat Mind owns scheduling; this file remains the capability/read-only provider
// and the sole adapter from an accepted request to the existing runners.
export function _getNekoCatMindActionRequestEventName() {
    try {
        const name = window.NekoCatMindContract && window.NekoCatMindContract.EVENT_NAMES && window.NekoCatMindContract.EVENT_NAMES.ACTION_REQUEST;
        if (typeof name === 'string' && name) return name;
    } catch (_: any) {}
    return _NEKO_CAT_MIND_ACTION_REQUEST_EVENT;
}


export function _getNekoCatMindActionResultEventName() {
    try {
        const name = window.NekoCatMindContract && window.NekoCatMindContract.EVENT_NAMES && window.NekoCatMindContract.EVENT_NAMES.ACTION_RESULT;
        if (typeof name === 'string' && name) return name;
    } catch (_: any) {}
    return _NEKO_CAT_MIND_ACTION_RESULT_EVENT;
}


export function _nextNekoCatMindActionRunId(actionId?: any) {
    avatarBaseState.catMindActionRunSequence += 1;
    return `${actionId || 'action'}:${avatarBaseState.catMindActionRunSequence}`;
}


export function _beginNekoCatMindStateAction(state?: any, actionId?: any, tier?: any, detail: any = {}) {
    if (!state || !actionId) return null;
    state.catMindActionId = actionId;
    state.catMindRunId = _nextNekoCatMindActionRunId(actionId);
    state.catMindStartedAt = Number.isFinite(Number(detail.timestamp)) ? Number(detail.timestamp) : Date.now();
    state.catMindSource = detail.source || 'avatar-ui-buttons';
    state.catMindRequestId = detail.requestId || '';
    state.catMindTier = _normalizeNekoIdleReturnTier(tier);
    state.catMindResultReported = false;
    return { actionId: state.catMindActionId, runId: state.catMindRunId, requestId: state.catMindRequestId,
        startedAt: state.catMindStartedAt, source: state.catMindSource, tier: state.catMindTier };
}


export function _clearNekoCatMindStateAction(state?: any) {
    if (!state) return;
    state.catMindActionId = '';
    state.catMindRunId = '';
    state.catMindStartedAt = 0;
    state.catMindSource = '';
    state.catMindRequestId = '';
    state.catMindTier = _NEKO_IDLE_TIER_NONE;
    state.catMindResultReported = false;
}


export function _dispatchNekoCatMindActionResult(actionId?: any, result?: any, detail: any = {}) {
    if (!actionId || !result || typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return false;
    const endedAt = Number.isFinite(Number(detail.timestamp)) ? Number(detail.timestamp) : Date.now();
    const startedAt = Number(detail.startedAt);
    const durationMs = Number.isFinite(detail.durationMs) && detail.durationMs >= 0
        ? detail.durationMs
        : Number.isFinite(startedAt) && startedAt > 0 ? Math.max(0, endedAt - startedAt) : 0;
    const payload: any = {
        actionId, result, source: detail.source || 'avatar-ui-buttons',
        tier: _normalizeNekoIdleReturnTier(detail.tier), timestamp: endedAt,
        reason: detail.reason || result,
        detail: _sanitizeNekoCatIdleObservationDetail(Object.assign({}, detail.detail || {}, {
            runId: detail.runId || '', requestId: detail.requestId || '',
            durationMs
        }))
    };
    try {
        window.dispatchEvent(new CustomEvent(_getNekoCatMindActionResultEventName(), { detail: payload }));
        return true;
    } catch (_: any) { return false; }
}


export function _reportNekoCatMindStateActionResult(state?: any, result?: any, detail: any = {}) {
    if (!state || !state.catMindActionId || state.catMindResultReported) return false;
    const runId = state.catMindRunId;
    state.catMindResultReported = true;
    const reported = _dispatchNekoCatMindActionResult(state.catMindActionId, result, Object.assign({}, detail, {
        source: detail.source || state.catMindSource, tier: detail.tier || state.catMindTier,
        runId: detail.runId || state.catMindRunId, requestId: detail.requestId || state.catMindRequestId,
        startedAt: detail.startedAt || state.catMindStartedAt
    }));
    if (state.catMindRunId === runId) _clearNekoCatMindStateAction(state);
    return reported;
}


export function _isNekoCatMindStateActionRunCurrent(state?: any, run?: any, audio: any = null) {
    return !!(state && run && run.actionId && run.runId && state.catMindActionId === run.actionId &&
        state.catMindRunId === run.runId && (!audio || !state.audio || state.audio === audio));
}


export function _reportNekoCatMindStateActionRunResult(state?: any, run?: any, audio?: any, result?: any, detail: any = {}) {
    if (!_isNekoCatMindStateActionRunCurrent(state, run, audio)) return false;
    return _reportNekoCatMindStateActionResult(state, result, Object.assign({
        source: run.source, tier: run.tier, runId: run.runId, requestId: run.requestId, startedAt: run.startedAt
    }, detail));
}


export function _notifyNekoCatMindRunnerAccepted(options?: any, run?: any) {
    try { if (options && typeof options.onAccepted === 'function' && run && run.runId) options.onAccepted(run); } catch (_: any) {}
}

export function _notifyNekoCatMindRunnerStarted(options?: any, run?: any) {
    try { if (options && typeof options.onStarted === 'function' && run && run.runId) return options.onStarted(run); } catch (_: any) {}
}

export function _getNekoCatMindCancelResult(reason?: any, finishedReason?: any) {
    if (finishedReason && reason === finishedReason) return _NEKO_CAT_MIND_ACTION_RESULTS.DONE;
    return /drag|return|tier|container|cat-to-model/.test(String(reason || ''))
        ? _NEKO_CAT_MIND_ACTION_RESULTS.INTERRUPTED : _NEKO_CAT_MIND_ACTION_RESULTS.CANCELLED;
}


export function _makeNekoCatMindProviderDecision(allowed?: any, reason?: any, detail: any = {}) {
    return { allowed: allowed === true, reason: reason || (allowed ? 'allowed' : 'rejected'), detail };
}

// The registry is the single source of action-resource dependencies.  Keep this
// read-only and side-effect free so Cat Mind, manual actions, and local actions
// can share the same preflight without changing runner lifecycle state.
export function _getNekoCatActionResourceCapability(actionId?: any) {
    let registry: any = null;
    try {
        registry = typeof window !== 'undefined' ? window.NekoCatResourceRegistry : null;
    } catch (_: any) {}
    if (!registry || typeof registry.getActionCapabilities !== 'function') {
        return { available: false, reason: 'resource_registry_unavailable', actionId, capability: null };
    }
    let capability: any = null;
    try {
        capability = registry.getActionCapabilities(actionId);
    } catch (_: any) {
        return { available: false, reason: 'resource_registry_error', actionId, capability: null };
    }
    if (!capability || capability.available !== true) {
        return {
            available: false,
            reason: capability && capability.reason ? capability.reason : 'resource_unavailable',
            actionId,
            capability: capability || null
        };
    }
    return { available: true, reason: 'allowed', actionId, capability };
}

export function _isNekoCatActionResourceAvailable(actionId?: any) {
    return _getNekoCatActionResourceCapability(actionId).available === true;
}


export function _getNekoCatMindActionTier(actionId?: any) {
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM) return _NEKO_IDLE_TIER_CAT2;
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM) return _NEKO_IDLE_TIER_CAT3;
    return _NEKO_IDLE_TIER_CAT1;
}


export function _getNekoCatMindActionPresentationCapability(actionId?: any) {
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK) return 'idle-feedback';
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_EAT_SNACK) return 'eat';
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE) return 'small-move';
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN) return 'play';
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM) return 'visual-actions';
    return undefined;
}


export function _attachNekoCatMindProviderDiagnostics(actionId?: any, decision?: any, context: any = {}) {
    const result = decision && typeof decision === 'object' ? decision : _makeNekoCatMindProviderDecision(false, 'provider_rejected');
    const tier = _getNekoCatMindActionTier(actionId);
    const button = context.button || _findNekoCatMindVisibleButtonForTier(tier);
    const container = _getNekoIdleReturnContainerFromButton(button);
    const journey = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const profile = journey && journey.profile ? journey.profile : _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    const playgroundMove = actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE &&
        _isNekoIdleCat1PlaygroundDropActive(button);
    const playgroundYarnAction = _isNekoIdleCat1PlaygroundDropActive(button) &&
        (playgroundMove || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN);
    let chatTarget: any = null;
    if (playgroundYarnAction) {
        const target = _getNekoIdleCat1PlaygroundYarnTarget(button);
        if (target && target.distance <= profile.target.exitDistancePx) {
            const yarn = target.yarnBody;
            chatTarget = { mode: 'playground', rect: { left: yarn.x, top: yarn.y,
                width: yarn.width, height: yarn.height } };
        }
    } else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN) {
        try { chatTarget = _getNekoIdleCat1PairMoveChatTarget(); } catch (_: any) { chatTarget = null; }
    }
    const body = playgroundMove && button.__nekoIdleCat1PlaygroundDropState.bodies.get('cat');
    const catRect = playgroundMove
        ? (body ? { left: body.x, top: body.y, width: body.width, height: body.height } : null)
        : (container && container.getBoundingClientRect ? container.getBoundingClientRect() : null);
    const chatRect = chatTarget && chatTarget.rect;
    const pairMove = profile.pairMove || {};
    const minUsableDistancePx = Math.max(1, Number(pairMove.minUsableDistancePx) || _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX);
    const maxDistancePx = Math.max(1, Number(pairMove.maxDistancePx) || _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX);
    let smallMoveSoloAvailable = false;
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE && !chatTarget) {
        try { smallMoveSoloAvailable = playgroundMove ? !!body : _canNekoIdleCat1MoveSoloWithExpandedChat(); } catch (_: any) { smallMoveSoloAvailable = false; }
    }
    const catGeometryKnown = !!(catRect && catRect.width > 0 && catRect.height > 0);
    const chatGeometryKnown = !!(chatRect && chatRect.width > 0 && chatRect.height > 0);
    const geometryKnown = catGeometryKnown && (chatTarget ? chatGeometryKnown : smallMoveSoloAvailable);
    const art = button && button.querySelector ? button.querySelector('.neko-idle-return-art') : null;
    let playYarnCapability = false;
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN) {
        try { playYarnCapability = _canNekoCatMindControlPlayYarn(button); } catch (_: any) { playYarnCapability = false; }
    }
    const facts: any = {
        tier: _getActiveNekoIdleReturnTier(), buttonFound: !!button, returnBallVisible: _isNekoCatMindButtonContainerVisible(button),
        hasArt: !!art,
        returnBallDragBlocking: _isNekoIdleReturnDragActionBlocking(button) || _isAnyNekoIdleReturnDragActionBlocking(),
        edgePeekActive: tier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1EdgePeekActive(button),
        returnPending: _isNekoCatMindReturnPending(button) || _isAnyNekoCatMindReturnPending(),
        transitionActive: _isNekoCatMindTransitionActive(button), compactSurfaceDragging: _isNekoIdleCompactSurfaceDragging(),
        cat1PositionPresentationBusy: tier === _NEKO_IDLE_TIER_CAT1 && _isNekoCatMindCat1PositionBusy(button),
        independentActionActive: _isAnyNekoIdleCat1IndependentActionActive(_getNekoCatMindActionPresentationCapability(actionId)) || _isNekoCatMindAudioActionActive(),
        audioEnabled: isNekoIdleCatAudioEnabled(), ambientAudioActive: !!_nekoIdleCat1AmbientSoundState.active,
        playYarnCapability,
        sleepTierMatches: actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK
            ? _nekoIdleSleepSoundState.tier === tier : null,
        nearChat: actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN
            ? _isNekoCatMindCat1NearChat(button) : null,
        smallMove: actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE ? {
            mode: chatTarget ? (chatTarget.mode || '') : (smallMoveSoloAvailable ? 'solo' : ''),
            chatTargetAvailable: !!chatTarget, soloAvailable: smallMoveSoloAvailable, geometryKnown,
            vectorSpaceAvailable: geometryKnown && (playgroundMove
                ? _hasNekoIdleCat1PlaygroundMoveSpace(button, maxDistancePx, minUsableDistancePx)
                : _hasNekoIdleCat1MoveVectorSpace(catRect, chatTarget ? chatRect : null, maxDistancePx, minUsableDistancePx)),
            minUsableDistancePx, maxDistancePx
        } : null,
        journey: journey ? { exists: true, paused: !!journey.paused, substate: journey.substate || '',
            idleSubstate: profile.idleSubstate || '', actionSettled: !!journey.actionSettled,
            targetKind: journey.targetKind || '', pairMoveActive: !!(journey.pairMovePlan || journey.pairMoveFrame),
            pendingWalk: !!(journey.pendingWalkTimer || journey.pendingWalkReady || journey.frame) } : { exists: false }
    };
    const checks = [
        { id: 'known_action', passed: Object.values(_NEKO_CAT_MIND_ACTION_IDS).includes(actionId) },
        { id: 'return_ball_drag_free', passed: !facts.returnBallDragBlocking }, { id: 'return_not_pending', passed: !facts.returnPending },
        { id: 'edge_peek_inactive', passed: !facts.edgePeekActive },
        { id: 'transition_idle', passed: !facts.transitionActive }, { id: 'no_independent_action', passed: !facts.independentActionActive },
        { id: 'compact_surface_idle', passed: !facts.compactSurfaceDragging }, { id: 'return_ball_visible', passed: facts.returnBallVisible }
    ];
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_EAT_SNACK ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM) {
        checks.push({ id: 'return_art_ready', passed: facts.hasArt });
    }
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING) {
        checks.push({ id: 'audio_enabled', passed: facts.audioEnabled }, { id: 'ambient_audio_active', passed: facts.ambientAudioActive });
    }
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN) {
        checks.push({ id: 'near_chat', passed: facts.nearChat === true }, { id: 'play_yarn_capability', passed: facts.playYarnCapability });
    }
    if (facts.smallMove) {
        const moveJourney = facts.journey || {};
        checks.push({ id: 'journey_settled_idle', passed: playgroundMove
                ? _isNekoIdleCat1PlaygroundCatPresentationStable(button) && !moveJourney.pairMoveActive
                : moveJourney.exists && !moveJourney.paused && !moveJourney.pairMoveActive && !moveJourney.pendingWalk && moveJourney.substate === moveJourney.idleSubstate && moveJourney.actionSettled },
            { id: 'not_compact_top_edge', passed: playgroundMove || moveJourney.targetKind !== _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE },
            { id: 'move_surface_available', passed: facts.smallMove.chatTargetAvailable || facts.smallMove.soloAvailable },
            { id: 'near_chat_or_solo', passed: facts.smallMove.soloAvailable || facts.nearChat === true },
            { id: 'small_move_geometry_known', passed: facts.smallMove.geometryKnown }, { id: 'move_vector_space', passed: facts.smallMove.vectorSpaceAvailable });
    }
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK) {
        checks.push({ id: 'audio_enabled', passed: facts.audioEnabled }, { id: 'sleep_tier_matches', passed: facts.tier === tier }, { id: 'sleep_audio_active', passed: facts.sleepTierMatches === true });
    }
    const resourceCapability = context.resourceCapability || _getNekoCatActionResourceCapability(actionId);
    return _makeNekoCatMindProviderDecision(result.allowed === true, result.reason, Object.assign({}, result.detail || {}, {
        actionId, facts, checks, resourceCapability,
        failedCheck: result.allowed ? '' : result.reason || 'provider_rejected'
    }));
}

export function _isNekoCatMindButtonContainerVisible(button?: any) {
    const container = _getNekoIdleReturnContainerFromButton(button);
    return !!(container && container.style.display !== 'none');
}

export function _findNekoCatMindVisibleButtonForTier(tier?: any) {
    let found: any = null;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (!found && _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) === _normalizeNekoIdleReturnTier(tier) &&
            _isNekoCatMindButtonContainerVisible(button)) found = button;
    });
    return found;
}

export function _isNekoIdleReturnPending(button?: any, releasedButton: any = null) {
    const container = button && _getNekoIdleReturnContainerFromButton(button);
    return !!(container && ((button !== releasedButton && container.getAttribute('data-neko-return-click-suppressed') === 'true') ||
        container.getAttribute('data-neko-model-cat-transitioning') === 'cat-to-model'));
}

export function _isAnyNekoIdleReturnPending(releasedButton: any = null) {
    let pending = false;
    // Ignore only this release's synthetic click guard, never a return transition.
    _forEachNekoIdleReturnButton((button?: any) => { pending ||= _isNekoIdleReturnPending(button, releasedButton); });
    return pending;
}

export function _isNekoCatMindReturnPending(button?: any) {
    return _isNekoIdleReturnPending(button);
}

export function _isAnyNekoCatMindReturnPending() {
    return _isAnyNekoIdleReturnPending();
}

export function _isNekoIdleReturnDragActionBlocking(button?: any) {
    const container = button && _getNekoIdleReturnContainerFromButton(button);
    const dragging = container && container.getAttribute('data-dragging');
    return dragging === 'pending' || dragging === 'true' || _isNekoIdleReturnDragActionActive(button);
}

export function _isAnyNekoIdleReturnDragActionBlocking() {
    let blocking = false;
    _forEachNekoIdleReturnButton((button?: any) => { blocking = blocking || _isNekoIdleReturnDragActionBlocking(button); });
    return blocking;
}

export function _isNekoIdlePresentationTransitionActive(button?: any) {
    if (window.NekoCatArtInput?.isLifting?.(button)) return true;
    const container = button && _getNekoIdleReturnContainerFromButton(button);
    const shell = typeof document !== 'undefined' && typeof document.getElementById === 'function'
        ? document.getElementById('react-chat-window-shell') : null;
    return !!((container && container.getAttribute('data-neko-model-cat-transitioning') &&
        container.getAttribute('data-neko-model-cat-transitioning') !== 'false') ||
        (typeof window.isNekoModelCatTransitionActive === 'function' && window.isNekoModelCatTransitionActive()) ||
        (shell && (shell.classList.contains('is-collapsing') || shell.classList.contains('is-expanding'))));
}

export function _isNekoCatMindTransitionActive(button?: any) {
    return _isNekoIdlePresentationTransitionActive(button);
}

export function _isNekoCatMindChatTransitionActive() {
    return _isNekoCatMindTransitionActive(null);
}

export function _isNekoCatMindCat1NearChat(button?: any) {
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        const target = _getNekoIdleCat1PlaygroundYarnTarget(button);
        return !!(target && target.distance <= _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX);
    }
    const journey = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!journey) return false;
    const profile = journey.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    return _isNekoIdleCat1SettledOnMinimizedSide(journey, profile);
}

export function _canNekoCatMindControlPlayYarn(button?: any) {
    const currentButton = button || _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1);
    if (_isNekoIdleCat1PlaygroundDropActive(currentButton)) {
        const target = _getNekoIdleCat1PlaygroundYarnTarget(currentButton);
        return !!(target && target.distance <= _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX);
    }
    return !!(_getNekoIdleReactChatMinimizedShell() || (_getNekoIdleDesktopChatMinimizedRect() && typeof window.dispatchEvent === 'function'));
}

export function _evaluateNekoCatMindActionProvider(actionId?: any, context: any = {}) {
    if (actionId && typeof actionId === 'object') { context = actionId; actionId = context.actionId; }
    const tier = _getNekoCatMindActionTier(actionId);
    const button = context.button || _findNekoCatMindVisibleButtonForTier(tier);
    const facts: any = { tier: _getActiveNekoIdleReturnTier(), buttonFound: !!button,
        returnBallVisible: _isNekoCatMindButtonContainerVisible(button), returnPending: _isAnyNekoCatMindReturnPending(),
        transitionActive: _isNekoCatMindTransitionActive(button), compactSurfaceDragging: _isNekoIdleCompactSurfaceDragging(),
        cat1PositionPresentationBusy: tier === _NEKO_IDLE_TIER_CAT1 && _isNekoCatMindCat1PositionBusy(button),
        independentActionActive: _isAnyNekoIdleCat1IndependentActionActive(_getNekoCatMindActionPresentationCapability(actionId)) || _isNekoCatMindAudioActionActive(),
        edgePeekActive: tier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1EdgePeekActive(button),
        audioEnabled: isNekoIdleCatAudioEnabled(),
        nearChat: _isNekoCatMindCat1NearChat(button) };
    let reason = '';
    if (!button) reason = 'missing_button';
    else if (facts.tier !== tier) reason = 'tier_mismatch';
    else if (_isNekoIdleReturnDragActionBlocking(button) || _isAnyNekoIdleReturnDragActionBlocking()) reason = 'return_ball_drag_active';
    else if (facts.compactSurfaceDragging) reason = 'compact_surface_dragging';
    else if (facts.returnPending) reason = 'return_pending';
    else if (facts.transitionActive) reason = 'transition_active';
    else if (facts.cat1PositionPresentationBusy) reason = 'cat1_position_presentation_busy';
    else if (facts.independentActionActive) reason = 'active_independent_action';
    else if (!facts.returnBallVisible) reason = 'return_ball_not_visible';
    else if (facts.edgePeekActive) reason = 'edge_peek_active';
    else if ((actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_EAT_SNACK ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM) &&
        !button.querySelector('.neko-idle-return-art')) reason = 'missing_art';
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN && !facts.nearChat) reason = 'near_chat_unavailable';
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN && !_canNekoCatMindControlPlayYarn(button)) reason = 'play_yarn_unavailable';
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE &&
        ((!_isNekoIdleCat1PlaygroundDropActive(button) && !button.__nekoIdleCat1Journey) ||
            !_canScheduleNekoIdleCat1PairMove(button, button.__nekoIdleCat1Journey))) reason = 'small_move_unavailable';
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING && (!facts.audioEnabled || !_nekoIdleCat1AmbientSoundState.active)) reason = facts.audioEnabled ? 'ambient_inactive' : 'audio_disabled';
    else if ((actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK) &&
        (!facts.audioEnabled || _nekoIdleSleepSoundState.tier !== tier)) reason = facts.audioEnabled ? 'sleep_feedback_inactive' : 'audio_disabled';
    else if (!Object.values(_NEKO_CAT_MIND_ACTION_IDS).includes(actionId)) reason = 'unknown_action';
    return _makeNekoCatMindProviderDecision(!reason, reason || 'allowed', { actionId, facts });
}


export function _dryRunNekoCatMindCat1ButtonProvider(actionId?: any, button?: any) {
    if (!button) return _makeNekoCatMindProviderDecision(false, 'missing_button');
    if (_isNekoIdleReturnDragActionBlocking(button) || _isAnyNekoIdleReturnDragActionBlocking()) return _makeNekoCatMindProviderDecision(false, 'return_ball_drag_active');
    if (_isNekoIdleCompactSurfaceDragging()) return _makeNekoCatMindProviderDecision(false, 'compact_surface_dragging');
    if (_isNekoCatMindReturnPending(button) || _isAnyNekoCatMindReturnPending()) return _makeNekoCatMindProviderDecision(false, 'return_pending');
    if (_isNekoCatMindTransitionActive(button)) return _makeNekoCatMindProviderDecision(false, 'transition_active');
    const capability = _getNekoCatMindActionPresentationCapability(actionId);
    if (_isNekoIdleCat1IndependentActionActive(button, capability) || _isAnyNekoIdleCat1IndependentActionActive(capability) || _isNekoCatMindAudioActionActive()) return _makeNekoCatMindProviderDecision(false, 'active_independent_action');
    return _evaluateNekoCatMindActionProvider(actionId, { button });
}

export function _dryRunNekoCatMindSocialPingProvider(context: any = {}) {
    if (_isNekoIdleCompactSurfaceDragging()) return _makeNekoCatMindProviderDecision(false, 'compact_surface_dragging');
    const decision = _dryRunNekoCatMindCat1ButtonProvider(_NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING, context.button || _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1));
    return decision.allowed ? _evaluateNekoCatMindActionProvider(_NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING, context) : decision;
}

export function _dryRunNekoCatMindPlayYarnProvider(context: any = {}) {
    if (_isNekoIdleCompactSurfaceDragging()) return _makeNekoCatMindProviderDecision(false, 'compact_surface_dragging');
    if (_isNekoCatMindChatTransitionActive()) return _makeNekoCatMindProviderDecision(false, 'transition_active');
    const button = context.button || _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1);
    const decision = _dryRunNekoCatMindCat1ButtonProvider(_NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN, button);
    if (!decision.allowed) return decision;
    if (!_isNekoCatMindCat1NearChat(button)) return _makeNekoCatMindProviderDecision(false, 'near_chat_unavailable');
    if (!_canNekoCatMindControlPlayYarn(button)) return _makeNekoCatMindProviderDecision(false, 'play_yarn_unavailable');
    return _evaluateNekoCatMindActionProvider(_NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN, context);
}

export function _dryRunNekoCatMindSmallMoveProvider(context: any = {}) {
    return _evaluateNekoCatMindActionProvider(_NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE, context);
}

export function _dryRunNekoCatMindSleepFeedbackProvider(actionId?: any, context: any = {}) {
    if (_isNekoIdleCompactSurfaceDragging()) return _makeNekoCatMindProviderDecision(false, 'compact_surface_dragging');
    if (_isNekoCatMindAudioActionActive()) return _makeNekoCatMindProviderDecision(false, 'active_independent_action');
    if (_isAnyNekoCatMindReturnPending()) return _makeNekoCatMindProviderDecision(false, 'return_pending');
    if (_isNekoCatMindTransitionActive()) return _makeNekoCatMindProviderDecision(false, 'transition_active');
    return _evaluateNekoCatMindActionProvider(actionId, context);
}

export function _dryRunNekoCatMindActionProvider(actionId?: any, context: any = {}) {
    if (actionId && typeof actionId === 'object') { context = actionId; actionId = context.actionId; }
    const normalizedActionId = typeof actionId === 'string' ? actionId : '';
    const resourceCapability = _getNekoCatActionResourceCapability(normalizedActionId);
    if (!resourceCapability.available) {
        return _attachNekoCatMindProviderDiagnostics(normalizedActionId,
            _makeNekoCatMindProviderDecision(false, resourceCapability.reason, {
                actionId: normalizedActionId, resourceCapability
            }), Object.assign({}, context, { resourceCapability }));
    }
    context = Object.assign({}, context, { resourceCapability });
    let decision: any;
    if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_EAT_SNACK) decision = _dryRunNekoCatMindCat1ButtonProvider(normalizedActionId, context.button || _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1));
    else if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_IDLE_RANDOM) decision = _dryRunNekoCatMindCat1ButtonProvider(normalizedActionId, context.button || _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1));
    else if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM ||
        normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM) decision = _evaluateNekoCatMindActionProvider(normalizedActionId, context);
    else if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING) decision = _dryRunNekoCatMindSocialPingProvider(context);
    else if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN) decision = _dryRunNekoCatMindPlayYarnProvider(context);
    else if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE) decision = _dryRunNekoCatMindSmallMoveProvider(context);
    else if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK || normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK) decision = _dryRunNekoCatMindSleepFeedbackProvider(normalizedActionId, context);
    else decision = _makeNekoCatMindProviderDecision(false, 'unknown_action', { actionId: normalizedActionId });
    return _attachNekoCatMindProviderDiagnostics(normalizedActionId, decision, context);
}


export function _acknowledgeNekoCatMindActionRequest(request?: any, status?: any, detail: any = {}) {
    try {
        return !!(window.nekoCatMind && typeof window.nekoCatMind.acknowledgeActionRequest === 'function' &&
            window.nekoCatMind.acknowledgeActionRequest({ requestId: request.requestId, actionId: request.actionId,
                status, reason: detail.reason || status, runId: detail.runId || '', timestamp: Date.now() }) === true);
    } catch (_: any) { return false; }
}


export function _playNekoCatMindVisualAction(button?: any, actionId?: any, actionKey?: any, defaultSource?: any, options: any = {}) {
    const profile = _getNekoIdleCat1VisualActionProfile(actionKey);
    const tier = _getNekoIdleVisualActionTier(profile);
    if (!button || !profile || tier !== _getNekoCatMindActionTier(actionId) ||
        (tier === _NEKO_IDLE_TIER_CAT1 && _isNekoCatMindCat1PositionBusy(button))) return false;
    const startedAt = Date.now();
    const run: any = {
        actionId,
        runId: _nextNekoCatMindActionRunId(actionId),
        requestId: options.requestId || '',
        startedAt,
        source: options.source || defaultSource,
        tier
    };
    let resultReported = false;
    const playgroundRun = _isNekoIdleCat1PlaygroundDropActive(button);
    let acceptedReported = !playgroundRun;
    let playbackStarted = false;
    let startedReported = false;
    let pendingTerminal: any = null;
    const reportTerminal = (result?: any, detail: any = {}) => {
        if (resultReported) return;
        if (!acceptedReported) {
            if (!pendingTerminal) pendingTerminal = { result, detail };
            return;
        }
        resultReported = true;
        _dispatchNekoCatMindActionResult(run.actionId, result, {
            source: run.source,
            tier: run.tier,
            runId: run.runId,
            requestId: run.requestId,
            startedAt: run.startedAt,
            durationMs: playgroundRun && !playbackStarted ? 0 : undefined,
            reason: detail.reason || result,
            detail: { actionKey }
        });
    };
    const reportPlaybackStarted = () => {
        if (!acceptedReported || !playbackStarted || startedReported || resultReported) return;
        if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'visual-actions', {
            allowPending: true, allowOwnedActionTransition: true
        })) {
            _cancelNekoIdleCat1VisualAction(button, { reason: 'playground-unstable' });
            return;
        }
        startedReported = true;
        if (_notifyNekoCatMindRunnerStarted(options, run) === false && !resultReported) {
            _cancelNekoIdleCat1VisualAction(button, { reason: 'playground-visual-start-rejected', animate: false });
        }
    };
    const accepted = _playNekoIdleCat1VisualAction(button, actionKey, {
        onPlaybackStarted: playgroundRun ? () => {
            if (playbackStarted) return;
            playbackStarted = true;
            run.startedAt = Date.now();
            reportPlaybackStarted();
        } : undefined,
        onTerminal: reportTerminal
    });
    if (!accepted) return false;
    _notifyNekoCatMindRunnerAccepted(options, run);
    if (playgroundRun) {
        acceptedReported = true;
        if (pendingTerminal) reportTerminal(pendingTerminal.result, pendingTerminal.detail);
        else reportPlaybackStarted();
    } else {
        _notifyNekoCatMindRunnerStarted(options, run);
    }
    return true;
}


export function _playNekoCatMindIdleRandomVisualAction(button?: any, options: any = {}) {
    const tier = options.tier || _NEKO_IDLE_TIER_CAT1;
    if (!button || (tier === _NEKO_IDLE_TIER_CAT1 && _isNekoCatMindCat1PositionBusy(button))) return false;
    const actionKey = _pickNekoIdleRandomVisualActionKey(tier);
    const actionId = tier === _NEKO_IDLE_TIER_CAT2 ? _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM :
        tier === _NEKO_IDLE_TIER_CAT3 ? _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM :
            _NEKO_CAT_MIND_ACTION_IDS.CAT1_IDLE_RANDOM;
    return _playNekoCatMindVisualAction(
        button,
        actionId,
        actionKey,
        tier + '-idle-random-runner',
        options
    );
}


export function _runNekoCatMindActionRequest(request?: any) {
    if (!request || request.source !== 'cat_mind' || !request.requestId || !request.actionId || !request.tier) return;
    const actionId = request.actionId;
    const expectedTier = _getNekoCatMindActionTier(actionId);
    if (request.tier !== expectedTier) { _acknowledgeNekoCatMindActionRequest(request, 'rejected', { reason: 'request_tier_mismatch' }); return; }
    const provider = _dryRunNekoCatMindActionProvider(actionId, { source: 'cat-mind-action-adapter' });
    if (!provider.allowed) { _acknowledgeNekoCatMindActionRequest(request, 'rejected', { reason: provider.reason }); return; }
    let bound = false;
    const options: any = { source: 'cat_mind', requestId: request.requestId,
        onAccepted(run?: any) { bound = _acknowledgeNekoCatMindActionRequest(request, 'accepted', { reason: 'runner_accepted', runId: run && run.runId }) || bound; },
        onStarted(run?: any) { return _acknowledgeNekoCatMindActionRequest(request, 'started', { reason: 'runner_started', runId: run && run.runId }); } };
    const button = _findNekoCatMindVisibleButtonForTier(expectedTier);
    let accepted = false;
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_EAT_SNACK) accepted = _playNekoIdleCat1EatAction(button, options);
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM) accepted = _playNekoCatMindIdleRandomVisualAction(button, { ...options, tier: expectedTier });
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE) accepted = _startNekoIdleCat1PairMove(button, options);
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN) accepted = _playNekoIdleCat1PlayAction(button, options);
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING) accepted = _playNekoIdleCat1AmbientSound(_nekoIdleCat1AmbientSoundState.token, options);
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK) accepted = _playNekoIdleSleepSound(expectedTier, _nekoIdleSleepSoundState.token, options);
    if (!accepted && !bound) _acknowledgeNekoCatMindActionRequest(request, 'rejected', { reason: 'runner_not_started' });
}

export function _isNekoCatMindAudioActionActive() {
    return !!(_nekoIdleCat1AmbientSoundState.catMindActionId || _nekoIdleSleepSoundState.catMindActionId);
}

export function _getNekoCatMindYarnRuntimeGateSnapshot() {
    try {
        const adapter = typeof window !== 'undefined' ? window.NekoCatMindYarnObservationAdapter : null;
        const snapshot = adapter && typeof adapter.getGateSnapshot === 'function'
            ? adapter.getGateSnapshot()
            : null;
        return {
            yarnDragActive: !!(snapshot && snapshot.yarnDragActive),
            yarnSettling: !!(snapshot && snapshot.yarnSettling),
        };
    } catch (_: any) {
        return { yarnDragActive: false, yarnSettling: false };
    }
}

export function _isNekoIdleCat1PositionStateMoving(state?: any, allowUnsettledIdle: any = false) {
    if (state.paused || state.frame || state.pendingWalkTimer || state.pendingWalkReady ||
        state.pairMovePlan || state.pairMoveFrame) return true;
    if (!state.profile) return true;
    return state.substate !== state.profile.idleSubstate || (!allowUnsettledIdle && state.actionSettled !== true);
}

export function _isNekoIdleCat1PositionPresentationBusy(button?: any) {
    if (_isNekoIdleCat1PlaygroundDropActive(button)) return _isNekoIdleCat1PlaygroundMoveActive(button) ||
        !_isNekoIdleCat1PlaygroundCatPresentationStable(button);
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!state) return false;
    if (state.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE) return true;
    return _isNekoIdleCat1PositionStateMoving(state);
}

// Cat Mind only yields while the cat is moving or unsettled. A settled compact
// top-edge perch is a resting spot that the social-ping reaction is built for;
// desktop-window interactions still treat that perch as occupied (see above).
export function _isNekoCatMindCat1PositionBusy(button?: any) {
    if (_isNekoIdleCat1PlaygroundDropActive(button)) return _isNekoIdleCat1PlaygroundMoveActive(button) ||
        !_isNekoIdleCat1PlaygroundCatPresentationStable(button);
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!state) return false;
    return _isNekoIdleCat1PositionStateMoving(state);
}

let _nekoCatMindRestSuspended = false;


export function _isNekoCatMindResting(tier?: any) {
    if (_nekoCatMindRestSuspended || document.hidden) return false;
    const button = _findNekoCatMindVisibleButtonForTier(tier);
    if (!button || button.isConnected === false) return false;
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!container || container.isConnected === false || container.getAttribute('data-neko-return-visible') === 'false' ||
        !_getNekoIdleVisibleElementRect(container) || _isNekoIdleReturnPending(button) ||
        _isNekoIdleReturnDragActionBlocking(button) || _isNekoIdlePresentationTransitionActive(button) ||
        _isNekoIdleCat1EatActionActive(button) || _isNekoIdleCat1PlayActionActive(button) ||
        _isNekoIdleCat1StretchActionActive(button) || _isNekoIdleCat1VisualActionActive(button)) return false;
    const gravity = window.NekoDesktopWindowGravity;
    if (gravity?.isMoving?.(button) || (gravity?.isActive?.(button) && gravity.getState().pointerHeld)) return false;
    const journey = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
    if (journey && (journey.pairMovePlan || journey.walkActivity || journey.playgroundJourney ||
        journey.compactTopEdgeDropAnimationTimer || (journey.profile && journey.substate === journey.profile.walkingSubstate))) return false;
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        return _isNekoIdleCat1PlaygroundCatPresentationStable(button, { allowOwnedHoverTransition: true });
    }
    if (window.NekoDesktopWindowTopEdgePerch?.isActive?.(button)) {
        return window.NekoDesktopWindowTopEdgePerch.getState().phase === 'perched';
    }
    return !_isNekoIdleDesktopWindowInteractionActionActive(button) && !_isNekoIdleCat1EdgePeekActive(button);
}


export function _watchNekoCatMindRest(changed?: any) {
    avatarBaseState.catMindRestChanged = changed;
    _nekoCatMindRestSuspended = false;
    const suspend = () => { _nekoCatMindRestSuspended = true; changed(); };
    const resume = () => { _nekoCatMindRestSuspended = false; changed(); };
    const listeners = [
        [document, 'visibilitychange', changed], [document, 'freeze', suspend], [document, 'resume', resume],
        [window, 'pagehide', suspend], [window, 'pageshow', resume],
        [window, 'neko:desktop-window-gravity-motion', changed],
        [window, 'neko:idle-cat1-playground-state', changed],
        [window, 'neko:return-ball-manual-move', changed]
    ];
    listeners.forEach(([target, name, listener]: any) => target.addEventListener?.(name, listener));
    // A container may be hidden by inline styles. Ignore per-frame position
    // writes without consulting layout or opening an extra decision tick.
    const visibleStyles: any = new WeakMap();
    const styleChanged = (element: any) => {
        const { display, visibility, opacity } = element.style;
        const visible = display !== 'none' && visibility !== 'hidden' && (!opacity || Number(opacity) > 0.01);
        if (visibleStyles.get(element) === visible) return false;
        visibleStyles.set(element, visible);
        return true;
    };
    const observer = typeof MutationObserver === 'function' ? new MutationObserver((records: any) => {
        if (records.some((record: any) => record.attributeName !== 'style' || styleChanged(record.target))) changed();
    }) : null;
    if (observer) _forEachNekoIdleReturnButton((button?: any) => {
        const container = _getNekoIdleReturnContainerFromButton(button);
        observer.observe(button, { attributeFilter: ['class', 'data-neko-idle-tier'] });
        if (!container) return;
        styleChanged(container);
        observer.observe(container, { attributeFilter: [
            'class', 'style', 'hidden', 'data-dragging', 'data-neko-return-visible',
            'data-neko-return-click-suppressed', 'data-neko-model-cat-transitioning'
        ] });
    });
    return () => {
        observer?.disconnect();
        listeners.forEach(([target, name, listener]: any) => target.removeEventListener?.(name, listener));
        avatarBaseState.catMindRestChanged = null;
    };
}


export function _getNekoCatMindRuntimeGateSnapshot() {
    const tier = _getActiveNekoIdleReturnTier(); const button = _findNekoCatMindVisibleButtonForTier(tier);
    const yarnGate = _getNekoCatMindYarnRuntimeGateSnapshot();
    return Object.freeze({ returnPending: _isAnyNekoCatMindReturnPending(), dragPending: _isAnyNekoIdleReturnDragActionBlocking(), dragging: _isAnyNekoIdleReturnDragActionActive(),
        edgePeekActive: tier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1EdgePeekActive(button),
        transitionActive: _isNekoCatMindTransitionActive(button), activeIndependentAction: _isAnyNekoIdleCat1IndependentActionActive('idle-feedback') || _isNekoCatMindAudioActionActive(),
        cat1PositionPresentationBusy: tier === _NEKO_IDLE_TIER_CAT1 && _isNekoCatMindCat1PositionBusy(button),
        returnBallVisible: !!button, validCatRuntime: tier !== _NEKO_IDLE_TIER_NONE, chatSurfaceDragging: _isNekoIdleCompactSurfaceDragging(),
        yarnDragActive: yarnGate.yarnDragActive, yarnSettling: yarnGate.yarnSettling, tier });
}

export function _sanitizeNekoCatIdleObservationDetail(detail: any = {}) {
    const result: any = {};
    Object.keys(detail || {}).forEach((key?: any) => {
        if (key === 'button' || key === 'container' || key === 'target' || key === 'originalEvent') return;
        const value = detail[key];
        if (value === null || value === undefined || typeof value === 'string' || typeof value === 'boolean') result[key] = value;
        else if (typeof value === 'number') result[key] = Number.isFinite(value) ? value : null;
    });
    return result;
}

export function _dispatchNekoCatIdleObservationSource(type?: any, detail: any = {}) {
    if (!type || typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return false;
    try {
        window.dispatchEvent(new CustomEvent(_NEKO_CAT_IDLE_OBSERVATION_SOURCE_EVENT, { detail: {
            type, source: detail.source || 'avatar-ui-buttons', tier: _normalizeNekoIdleReturnTier(detail.tier),
            timestamp: Number.isFinite(Number(detail.timestamp)) ? Number(detail.timestamp) : Date.now(),
            detail: _sanitizeNekoCatIdleObservationDetail(detail)
        }}));
        return true;
    } catch (_: any) { return false; }
}

export function _clearNekoIdleThoughtBubbleForTier(tier?: any, poppingAudio: any = null) {
    _forEachNekoIdleReturnButton((button?: any) => {
        if (poppingAudio && button.__nekoIdleThoughtBubblePop?.audio === poppingAudio) return;
        if (_normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) === _normalizeNekoIdleReturnTier(tier)) {
            _clearNekoIdleThoughtBubble(button);
        }
    });
}


export function _getNekoIdleCat1QuestionMarkAssetUrl() {
    return `${_NEKO_IDLE_CAT1_QUESTION_MARK_ASSET_URL}${_getNekoIdleReturnAssetVersionSuffix()}`;
}


export function _getNekoIdleCat1QuestionMarkLayerAssetUrl() {
    try {
        return new URL(_getNekoIdleCat1QuestionMarkAssetUrl(), window.location.href).href;
    } catch (_: any) {
        return _getNekoIdleCat1QuestionMarkAssetUrl();
    }
}


export function _getNekoIdleCat1QuestionMarkState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleCat1QuestionMarkState) {
        button.__nekoIdleCat1QuestionMarkState = {
            active: false,
            token: 0,
            timer: 0,
            mark: null
        };
    }
    return button.__nekoIdleCat1QuestionMarkState;
}


export function _ensureNekoIdleCat1QuestionMarkElement(button?: any) {
    if (!button) return null;
    const state = _getNekoIdleCat1QuestionMarkState(button);
    if (!state) return null;
    let mark = state.mark && state.mark.isConnected ? state.mark : null;
    if (!mark) {
        mark = document.createElement('span');
        mark.className = 'neko-idle-cat1-question-mark';
        mark.setAttribute('aria-hidden', 'true');
        Object.assign(mark.style, {
            position: 'fixed',
            left: '0',
            top: '0',
            width: '72px',
            height: '72px',
            minWidth: '38px',
            minHeight: '38px',
            transform: 'translate(-50%, -100%) scale(0.96)',
            opacity: '0',
            visibility: 'hidden',
            pointerEvents: 'auto',
            cursor: 'pointer',
            zIndex: _NEKO_IDLE_RETURN_DEFAULT_Z_INDEX,
            transition: 'opacity 180ms ease, transform 180ms ease, visibility 0s linear 180ms'
        });
        mark.addEventListener('click', (event?: any) => {
            _handleNekoIdleCat1QuestionMarkClick(button, event);
        });
        const img = document.createElement('img');
        img.className = 'neko-idle-cat1-question-mark-art';
        img.alt = '';
        img.draggable = false;
        img.src = _getNekoIdleCat1QuestionMarkAssetUrl();
        Object.assign(img.style, {
            width: '100%',
            height: '100%',
            display: 'block',
            objectFit: 'contain',
            pointerEvents: 'none',
            userSelect: 'none'
        });
        mark.appendChild(img);
        document.body.appendChild(mark);
        state.mark = mark;
    }
    const img = mark.querySelector('.neko-idle-cat1-question-mark-art');
    if (img) {
        const src = _getNekoIdleCat1QuestionMarkAssetUrl();
        if (img.getAttribute('src') !== src) img.setAttribute('src', src);
    }
    return mark;
}


export function _positionNekoIdleCat1QuestionMark(mark?: any, button?: any) {
    if (!mark || !button || typeof button.getBoundingClientRect !== 'function') return false;
    const rect = button.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return false;
    const size = Math.round(Math.max(38, Math.min(96, Math.max(rect.width, rect.height) * 0.42)));
    const left = Math.round(rect.left + rect.width * 0.52);
    const top = Math.round(rect.top + rect.height * 0.08);
    mark.style.width = `${size}px`;
    mark.style.height = `${size}px`;
    mark.style.left = `${left}px`;
    mark.style.top = `${top}px`;
    return true;
}


export function _getNekoIdleCat1QuestionMarkScreenRect(mark?: any) {
    if (!mark) return null;
    const styleLeft = parseFloat(mark.style.left);
    const styleTop = parseFloat(mark.style.top);
    const styleWidth = parseFloat(mark.style.width);
    const styleHeight = parseFloat(mark.style.height);
    if (![styleLeft, styleTop, styleWidth, styleHeight].every(Number.isFinite) ||
        styleWidth <= 0 || styleHeight <= 0) {
        return null;
    }
    const screenX = Number(window.screenX);
    const screenY = Number(window.screenY);
    const offsetX = Number.isFinite(screenX) ? screenX : 0;
    const offsetY = Number.isFinite(screenY) ? screenY : 0;
    return {
        left: Math.round(offsetX + styleLeft - styleWidth / 2),
        top: Math.round(offsetY + styleTop - styleHeight),
        width: Math.round(styleWidth),
        height: Math.round(styleHeight)
    };
}


export function _dispatchNekoIdleCat1QuestionMarkLayer(button?: any, active?: any, reason?: any) {
    const state = button && button.__nekoIdleCat1QuestionMarkState;
    const mark = state && state.mark && state.mark.isConnected ? state.mark : null;
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-question-mark-layer', {
            detail: {
                active: !!active,
                reason: reason || '',
                assetUrl: _getNekoIdleCat1QuestionMarkLayerAssetUrl(),
                screenRect: active ? _getNekoIdleCat1QuestionMarkScreenRect(mark) : null,
                visibleMs: _NEKO_IDLE_CAT1_QUESTION_MARK_VISIBLE_MS
            }
        }));
    } catch (_: any) {}
}


export function _dispatchNekoIdleCat1PlaygroundEntryRequest(_button?: any, source?: any) {
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-playground-entry-request', {
            detail: {
                source: source || 'question-mark',
                trigger: 'cat1-question-mark',
                timestamp: Date.now()
            }
        }));
    } catch (_: any) {}
}


export function _dispatchNekoIdleCat1PlaygroundQuestionBlockClick(element?: any) {
    const rect = element && typeof element.getBoundingClientRect === 'function'
        ? element.getBoundingClientRect()
        : null;
    try {
        window.dispatchEvent(new CustomEvent(_NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_CLICK_EVENT, {
            detail: {
                source: 'cat1-playground',
                bodyId: 'question-block',
                timestamp: Date.now(),
                rect: rect ? {
                    left: rect.left,
                    top: rect.top,
                    width: rect.width,
                    height: rect.height
                } : null
            }
        }));
    } catch (_: any) {}
}


export function _restoreNekoIdleCat1PlaygroundStartPositions(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    const starts = state && state.start && state.start.bodies ? state.start.bodies : null;
    if (!state || !state.bodies || !starts) return false;
    let restored = false;
    ['cat', 'yarn', 'desktop-yarn'].forEach((id?: any) => {
        const body = state.bodies.get(id);
        const start = starts[id];
        if (!body || !start) return;
        body.vx = 0;
        body.vy = 0;
        body.dragging = false;
        body.grounded = false;
        _setNekoIdleCat1PlaygroundBodyPosition(body, start.x, start.y, { force: true });
        restored = true;
    });
    return restored;
}


export function _handleNekoIdleCat1PlaygroundQuestionBlockCloneClick(button?: any, element?: any, event?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (event) {
        try { event.preventDefault(); } catch (_: any) {}
        try { event.stopPropagation(); } catch (_: any) {}
    }
    if (state && (state.draggingBodyId || state.suppressClickBodyId === 'question-block')) return true;
    _dispatchNekoIdleCat1PlaygroundQuestionBlockClick(element);
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        _stopNekoIdleCat1PlaygroundPhysics(button);
        _clearNekoIdleCat1PlaygroundPointerListeners(button);
        _restoreNekoIdleCat1PlaygroundStartPositions(button);
        _releaseNekoIdleCat1PlaygroundDropLifecycle(button, 'question-block-click', {
            preserveThoughtBubbleInput: true
        });
        _syncNekoIdleReturnCurrentArt(button);
        const tier = button.getAttribute('data-neko-idle-tier');
        _syncNekoIdleSleepSoundForTier(tier);
        _syncNekoIdleCat1AmbientSoundForTier(tier);
    }
    return true;
}


export function _storeNekoIdleCat1PlaygroundQuestionBlockClone(button?: any, element?: any) {
    if (!button) return null;
    const previous = button.__nekoIdleCat1PlaygroundQuestionBlockClone;
    if (previous && previous !== element && previous.parentNode) {
        try { previous.parentNode.removeChild(previous); } catch (_: any) {}
    }
    button.__nekoIdleCat1PlaygroundQuestionBlockClone = element && element.isConnected ? element : null;
    return button.__nekoIdleCat1PlaygroundQuestionBlockClone;
}


export function _clearNekoIdleCat1PlaygroundQuestionBlockClone(button?: any) {
    _storeNekoIdleCat1PlaygroundQuestionBlockClone(button, null);
}


export function _consumeNekoIdleCat1PlaygroundQuestionBlockClone(button?: any) {
    const element = button && button.__nekoIdleCat1PlaygroundQuestionBlockClone;
    if (button) button.__nekoIdleCat1PlaygroundQuestionBlockClone = null;
    return element && element.isConnected ? element : null;
}


export function _createNekoIdleCat1PlaygroundQuestionBlockCloneFromMark(button?: any) {
    const state = button && button.__nekoIdleCat1QuestionMarkState;
    const mark = state && state.mark && state.mark.isConnected ? state.mark : null;
    if (!mark || typeof mark.getBoundingClientRect !== 'function') return null;
    return _createNekoIdleCat1PlaygroundQuestionBlockClone(mark.getBoundingClientRect(), button);
}


export function _createNekoIdleCat1PlaygroundQuestionBlockCloneFromScreenRect(screenRect?: any, button?: any) {
    const normalized = _normalizeNekoIdleScreenRect(screenRect);
    if (!normalized) return null;
    const screenLeft = Number.isFinite(Number(window.screenX)) ? Number(window.screenX) : 0;
    const screenTop = Number.isFinite(Number(window.screenY)) ? Number(window.screenY) : 0;
    return _createNekoIdleCat1PlaygroundQuestionBlockClone({
        left: normalized.left - screenLeft,
        top: normalized.top - screenTop,
        width: normalized.width,
        height: normalized.height
    }, button);
}


export function _handleNekoIdleCat1QuestionMarkClick(button?: any, event?: any) {
    if (event) {
        try { event.preventDefault(); } catch (_: any) {}
        try { event.stopPropagation(); } catch (_: any) {}
    }
    _storeNekoIdleCat1PlaygroundQuestionBlockClone(
        button,
        _createNekoIdleCat1PlaygroundQuestionBlockCloneFromMark(button)
    );
    _clearNekoIdleCat1QuestionMark(button);
    _dispatchNekoIdleCat1PlaygroundEntryRequest(button, 'question-mark');
}


export function _clearNekoIdleCat1QuestionMark(button?: any) {
    const state = button && button.__nekoIdleCat1QuestionMarkState;
    if (!state) return;
    state.token += 1;
    state.active = false;
    if (state.timer) {
        clearTimeout(state.timer);
        state.timer = 0;
    }
    const mark = state.mark;
    _dispatchNekoIdleCat1QuestionMarkLayer(button, false, 'clear');
    if (mark) {
        mark.style.opacity = '0';
        mark.style.visibility = 'hidden';
        mark.style.transform = 'translate(-50%, -100%) scale(0.96)';
        mark.style.transition = 'opacity 180ms ease, transform 180ms ease, visibility 0s linear 180ms';
        if (mark.parentNode) {
            mark.parentNode.removeChild(mark);
        }
    }
    state.mark = null;
}


export function _showNekoIdleCat1QuestionMark(button?: any) {
    if (!button) return false;
    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) return false;
    const state = _getNekoIdleCat1QuestionMarkState(button);
    const mark = _ensureNekoIdleCat1QuestionMarkElement(button);
    if (!state || !mark) return false;
    if (!_positionNekoIdleCat1QuestionMark(mark, button)) {
        state.token += 1;
        state.active = false;
        if (state.timer) {
            clearTimeout(state.timer);
            state.timer = 0;
        }
        if (mark.parentNode) {
            mark.parentNode.removeChild(mark);
        }
        state.mark = null;
        return false;
    }
    if (state.timer) {
        clearTimeout(state.timer);
        state.timer = 0;
    }
    state.active = true;
    state.token += 1;
    const token = state.token;
    mark.style.transition = 'opacity 180ms ease, transform 180ms ease, visibility 0s';
    mark.style.transform = 'translate(-50%, -100%) scale(1)';
    if (!window.__NEKO_MULTI_WINDOW__) {
        mark.style.visibility = 'visible';
        mark.style.opacity = '1';
    } else {
        mark.style.visibility = 'hidden';
        mark.style.opacity = '0';
    }
    _dispatchNekoIdleCat1QuestionMarkLayer(button, true, 'show');
    state.timer = setTimeout(() => {
        const latestState = button.__nekoIdleCat1QuestionMarkState;
        if (!latestState || !latestState.active || latestState.token !== token) return;
        _clearNekoIdleCat1QuestionMark(button);
    }, _NEKO_IDLE_CAT1_QUESTION_MARK_VISIBLE_MS);
    return true;
}


export function _resetNekoIdleCat1QuestionMarkKeyboardProgress() {
    _nekoIdleCat1QuestionMarkKeyboardState.progress = 0;
}


export function _isNekoIdleCat1QuestionMarkKeyboardEditableTarget(target?: any) {
    if (!target || typeof Element === 'undefined' || !(target instanceof Element)) return false;
    if ((target as HTMLElement).isContentEditable) return true;
    return !!(typeof target.closest === 'function' &&
        target.closest('input, textarea, select, [contenteditable="true"], [contenteditable="plaintext-only"]'));
}


export function _normalizeNekoIdleCat1QuestionMarkKeyboardKey(event?: any) {
    if (!event) return '';
    const code = typeof event.code === 'string' ? event.code : '';
    if (code === 'ArrowUp' ||
        code === 'ArrowDown' ||
        code === 'ArrowLeft' ||
        code === 'ArrowRight' ||
        code === 'KeyA' ||
        code === 'KeyB') {
        return code;
    }

    const key = typeof event.key === 'string' ? event.key : '';
    if (key === 'ArrowUp' || key === 'Up') return 'ArrowUp';
    if (key === 'ArrowDown' || key === 'Down') return 'ArrowDown';
    if (key === 'ArrowLeft' || key === 'Left') return 'ArrowLeft';
    if (key === 'ArrowRight' || key === 'Right') return 'ArrowRight';
    const lowerKey = key.toLowerCase();
    if (lowerKey === 'a') return 'KeyA';
    if (lowerKey === 'b') return 'KeyB';
    return '';
}


export function _handleNekoIdleCat1QuestionMarkKeyboardEvent(event?: any) {
    const state = _nekoIdleCat1QuestionMarkKeyboardState;
    if (!state.button) return false;
    if (_isNekoIdleCat1QuestionMarkKeyboardEditableTarget(event && event.target)) return false;

    const normalizedKey = _normalizeNekoIdleCat1QuestionMarkKeyboardKey(event);
    if (!normalizedKey) return false;

    const expectedKey = _NEKO_IDLE_CAT1_QUESTION_MARK_KEY_SEQUENCE[state.progress];
    if (normalizedKey !== expectedKey) {
        state.progress = normalizedKey === _NEKO_IDLE_CAT1_QUESTION_MARK_KEY_SEQUENCE[0] ? 1 : 0;
        return false;
    }

    state.progress += 1;
    if (state.progress < _NEKO_IDLE_CAT1_QUESTION_MARK_KEY_SEQUENCE.length) return false;

    _resetNekoIdleCat1QuestionMarkKeyboardProgress();
    return _showNekoIdleCat1QuestionMark(state.button);
}


export function _setNekoIdleCat1QuestionMarkKeyboardTarget(button?: any) {
    const state = _nekoIdleCat1QuestionMarkKeyboardState;
    if (button && state.button === button && state.listening) return;

    state.button = button || null;
    _resetNekoIdleCat1QuestionMarkKeyboardProgress();

    if (state.button) {
        if (!state.listening) {
            document.addEventListener('keydown', _handleNekoIdleCat1QuestionMarkKeyboardEvent, true);
            state.listening = true;
        }
        return;
    }

    if (state.listening) {
        document.removeEventListener('keydown', _handleNekoIdleCat1QuestionMarkKeyboardEvent, true);
        state.listening = false;
    }
}


export function _normalizeNekoIdleCat1QuestionMarkKeyboardAssetPath(src?: any) {
    if (!src) return '';
    try {
        return new URL(src, window.location.href).pathname;
    } catch (_: any) {
        return String(src || '').split(/[?#]/)[0];
    }
}


export function _isNekoIdleCat1QuestionMarkKeyboardDefaultAsset(src?: any) {
    const base = window.NekoCatResourceRegistry?.getStatePoseBaseUrl?.(src);
    const normalizedPath = _normalizeNekoIdleCat1QuestionMarkKeyboardAssetPath(base || src);
    if (!normalizedPath) return false;
    return normalizedPath === _normalizeNekoIdleCat1QuestionMarkKeyboardAssetPath(_getNekoCatAppearanceUrl('idle.cat1', { random: false })) ||
        _NEKO_IDLE_CAT1_HOVER_ASSET_SLOTS.some((slot?: any) => normalizedPath ===
            _normalizeNekoIdleCat1QuestionMarkKeyboardAssetPath(_getNekoCatAppearanceUrl(slot, { random: false })));
}


export function _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button?: any) {
    if (!button) {
        _setNekoIdleCat1QuestionMarkKeyboardTarget(null);
        return;
    }
    const art = button.querySelector('.neko-idle-return-art');
    if (!art) {
        if (_nekoIdleCat1QuestionMarkKeyboardState.button === button) {
            _setNekoIdleCat1QuestionMarkKeyboardTarget(null);
        }
        return;
    }
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    const src = art.getAttribute('src') || '';
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt(art, tier, src);
}


export function _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt(art?: any, tier?: any, src?: any) {
    const button = _getNekoIdleReturnButtonFromArt(art);
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    const enabled = !!(button &&
        normalizedTier === _NEKO_IDLE_TIER_CAT1 &&
        _isNekoIdleCat1QuestionMarkKeyboardDefaultAsset(src) &&
        !_isNekoIdleReturnDragActionActive(button) &&
        !_isNekoIdleCat1IndependentActionActive(button) &&
        !_isNekoIdleCat1PlaygroundEntryOrDropActive(button) &&
        !_isNekoIdleCat1EdgePeekActive(button));

    if (enabled) {
        _setNekoIdleCat1QuestionMarkKeyboardTarget(button);
        return;
    }
    if (_nekoIdleCat1QuestionMarkKeyboardState.button === button || !button) {
        _setNekoIdleCat1QuestionMarkKeyboardTarget(null);
    }
}

export function initIdleAssetsAndQuestion(): void {
    if (typeof window !== 'undefined') {
        window.NekoCatMindActionProviders = Object.freeze({ ACTION_IDS: _NEKO_CAT_MIND_ACTION_IDS, RESULTS: _NEKO_CAT_MIND_ACTION_RESULTS,
            isResting: _isNekoCatMindResting, watchRest: _watchNekoCatMindRest,
            dryRun: _dryRunNekoCatMindActionProvider, getRuntimeGateSnapshot: _getNekoCatMindRuntimeGateSnapshot });
        window.addEventListener(_getNekoCatMindActionRequestEventName(), function (event?: any) {
            _runNekoCatMindActionRequest(event && event.detail);
        });
    }
}
