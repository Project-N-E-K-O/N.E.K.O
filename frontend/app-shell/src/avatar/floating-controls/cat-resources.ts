/** Resolve page-local cat assets and keep per-window playback and audio preferences. */

import { _NEKO_IDLE_CAT_AUDIO_ENABLED_STORAGE_KEY, _NEKO_IDLE_TIER_NONE } from './constants';
import { getCatResourceRegistry } from './state';

export const _NEKO_IDLE_RETURN_GIF_DURATION_CACHE: any = new Map();

export const _NEKO_IDLE_RETURN_GIF_PLAYBACK_SOURCE_CACHE: any = new Map();

export function _getNekoCatAppearanceUrl(slot?: any, options?: any) {
    const result = getCatResourceRegistry() && getCatResourceRegistry().getAppearance(slot, options);
    return result && result.available ? result.url : '';
}

export function _getNekoCatVoiceUrl(slot?: any, options?: any) {
    const result = getCatResourceRegistry() && getCatResourceRegistry().getVoice(slot, options);
    return result && result.available ? result.url : '';
}

export function _getNekoCatAppearanceUrls(slot?: any) {
    const result = getCatResourceRegistry() && getCatResourceRegistry().getAppearance(slot, { random: false });
    return result && result.available ? result.urls : [];
}

export function _getNekoCatAppearanceDurationMs(assetUrl?: any) {
    if (!getCatResourceRegistry() ||
        typeof getCatResourceRegistry().getAppearanceDurationMs !== 'function') return 0;
    const durationMs = Number(getCatResourceRegistry().getAppearanceDurationMs(assetUrl));
    return Number.isFinite(durationMs) && durationMs > 0 ? durationMs : 0;
}

export function _getNekoCatVoiceUrls(slot?: any) {
    const result = getCatResourceRegistry() && getCatResourceRegistry().getVoice(slot, { random: false });
    return result && result.available ? result.urls : [];
}

export function _isNekoCatAppearanceWideArtUrl(slot?: any, assetUrl?: any) {
    const normalizedAssetUrl = String(assetUrl || '').split(/[?#]/, 1)[0];
    if (!normalizedAssetUrl) return false;
    const result = getCatResourceRegistry() && getCatResourceRegistry().getAppearance(slot, { random: false });
    if (!result || !result.available || !result.metadata || result.metadata.wideArt !== true) return false;
    const urls = Array.isArray(result.urls) ? result.urls : [];
    return urls.some((url?: any) => String(url || '').split(/[?#]/, 1)[0] === normalizedAssetUrl);
}

export const _nekoIdleSleepSoundState: any = {
    tier: _NEKO_IDLE_TIER_NONE,
    timer: 0,
    token: 0,
    intervalStartedAt: 0,
    audio: null
};

export const _nekoIdleCat1AmbientSoundState: any = {
    active: false,
    timer: 0,
    token: 0,
    intervalStartedAt: 0,
    audio: null
};

export const _nekoIdleCat1QuestionMarkKeyboardState: any = {
    button: null,
    progress: 0,
    listening: false
};

export const _nekoIdleCat1DragSoundState: any = {
    audio: null,
    fadeFrame: 0,
    fadeToken: 0
};

export const _nekoIdleCat1RapidDragSoundState: any = {
    audio: null,
    fadeFrame: 0,
    fadeToken: 0
};

let _nekoIdleCatAudioEnabledMemory = true;

export function isNekoIdleCatAudioEnabled() {
    try {
        const enabled = window.localStorage.getItem(_NEKO_IDLE_CAT_AUDIO_ENABLED_STORAGE_KEY) !== 'false';
        _nekoIdleCatAudioEnabledMemory = enabled;
        return enabled;
    } catch (_: any) {
        return _nekoIdleCatAudioEnabledMemory;
    }
}

export function writeIdleCatAudioPreference(enabled: boolean): void {
    _nekoIdleCatAudioEnabledMemory = enabled;
    try {
        window.localStorage.setItem(_NEKO_IDLE_CAT_AUDIO_ENABLED_STORAGE_KEY, enabled ? 'true' : 'false');
    } catch (_: any) {}
}
