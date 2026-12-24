/** Resolve tier and mood assets, prepare sounds and handle playback lifetimes. */

import { _getNekoCatAppearanceUrl, isNekoIdleCatAudioEnabled } from '../../floating-controls/cat-resources';
import {
    _NEKO_GOODBYE_IDLE_APPEARANCE_ATTR,
    _NEKO_GOODBYE_IDLE_APPEARANCE_BALL,
    _NEKO_GOODBYE_IDLE_APPEARANCE_CAT,
    _NEKO_IDLE_CAT1_QUESTION_MARK_ASSET_URL,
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
} from '../../floating-controls/constants';
import { avatarBaseState } from '../../floating-controls/state';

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

export const _NEKO_IDLE_CAT1_HOVER_ASSET_SLOTS = Object.freeze([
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

export function _getNekoIdleCat1QuestionMarkAssetUrl() {
    return `${_NEKO_IDLE_CAT1_QUESTION_MARK_ASSET_URL}${_getNekoIdleReturnAssetVersionSuffix()}`;
}
