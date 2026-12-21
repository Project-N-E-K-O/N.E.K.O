/** Decode GIF timing and choose, restart and release return artwork. */

import {
    _NEKO_IDLE_RETURN_GIF_DURATION_CACHE,
    _NEKO_IDLE_RETURN_GIF_PLAYBACK_SOURCE_CACHE,
    _getNekoCatAppearanceDurationMs,
    _getNekoCatAppearanceUrl,
} from '../../floating-controls/cat-resources';
import { _NEKO_IDLE_RETURN_GIF_DURATION_FALLBACK_MS, _NEKO_IDLE_TIER_CAT1 } from '../../floating-controls/constants';
import { avatarBaseState } from '../../floating-controls/state';
import {
    _getNekoIdleCat1ActiveVisualActionProfile,
    _getNekoIdleCat1EatActionAssetUrl,
    _getNekoIdleCat1VisualActionAssetUrl,
    _getNekoIdleVisualActionTier,
    _isNekoIdleCat1EatActionActive,
    _isNekoIdleCat1PlayActionActive,
    _isNekoIdleCat1PlaygroundMoveActive,
    _isNekoIdleCat1StretchActionActive,
    _isNekoIdleCat1VisualActionActive,
} from '../actions/action-state';
import {
    _getNekoIdleCat1StretchAssetUrl,
    _getNekoIdleReturnAssetUrl,
    _getNekoIdleReturnAssetVersionSuffix,
    _normalizeNekoIdleReturnTier,
    _pickNekoIdleReturnDragAssetUrl,
} from '../interaction/assets-and-sound';
import { _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW } from './return-controls';

export function _readUint16LittleEndian(bytes?: any, offset?: any) {
    if (!bytes || offset < 0 || offset + 1 >= bytes.length) return 0;
    return bytes[offset] | (bytes[offset + 1] << 8);
}

export function _writeUint16LittleEndian(bytes?: any, offset?: any, value?: any) {
    if (!bytes || offset < 0 || offset + 1 >= bytes.length) return;
    const normalized = Math.max(0, Math.min(0xffff, Math.round(Number(value) || 0)));
    bytes[offset] = normalized & 0xff;
    bytes[offset + 1] = (normalized >> 8) & 0xff;
}

export function _parseGifDurationMs(bytes?: any) {
    if (!bytes || bytes.length < 14) return 0;
    const isGif = bytes[0] === 0x47 && bytes[1] === 0x49 && bytes[2] === 0x46;
    if (!isGif) return 0;

    let offset = 13;
    const packed = bytes[10];
    if (packed & 0x80) {
        offset += 3 * (1 << ((packed & 0x07) + 1));
    }

    let totalMs = 0;
    let frameCount = 0;
    let pendingDelayCs = 0;

    while (offset < bytes.length) {
        const blockId = bytes[offset++];
        if (blockId === 0x3b) break;

        if (blockId === 0x21) {
            const label = bytes[offset++];
            if (label === 0xf9 && bytes[offset] === 0x04) {
                pendingDelayCs = _readUint16LittleEndian(bytes, offset + 2);
                offset += 6;
                continue;
            }

            while (offset < bytes.length) {
                const size = bytes[offset++];
                if (size === 0) break;
                offset += size;
            }
            continue;
        }

        if (blockId === 0x2c) {
            if (offset + 8 >= bytes.length) break;
            const imagePacked = bytes[offset + 8];
            offset += 9;
            if (imagePacked & 0x80) {
                offset += 3 * (1 << ((imagePacked & 0x07) + 1));
            }
            offset += 1; // LZW minimum code size
            while (offset < bytes.length) {
                const size = bytes[offset++];
                if (size === 0) break;
                offset += size;
            }
            frameCount += 1;
            totalMs += Math.max(20, pendingDelayCs * 10);
            pendingDelayCs = 0;
            continue;
        }

        break;
    }

    return frameCount > 0 ? totalMs : 0;
}

export function _patchGifDelayRate(bytes?: any, rate?: any) {
    if (!bytes || bytes.length < 14) return null;
    const isGif = bytes[0] === 0x47 && bytes[1] === 0x49 && bytes[2] === 0x46;
    if (!isGif) return null;

    const playbackRate = Math.max(1, Number(rate) || 1);
    const patched = new Uint8Array(bytes);
    let offset = 13;
    const packed = patched[10];
    if (packed & 0x80) {
        offset += 3 * (1 << ((packed & 0x07) + 1));
    }

    let changed = false;
    while (offset < patched.length) {
        const blockId = patched[offset++];
        if (blockId === 0x3b) break;

        if (blockId === 0x21) {
            const label = patched[offset++];
            if (label === 0xf9 && patched[offset] === 0x04) {
                const delayOffset = offset + 2;
                const originalDelayCs = _readUint16LittleEndian(patched, delayOffset);
                if (originalDelayCs > 0) {
                    const nextDelayCs = Math.max(2, Math.round(originalDelayCs / playbackRate));
                    if (nextDelayCs !== originalDelayCs) {
                        _writeUint16LittleEndian(patched, delayOffset, nextDelayCs);
                        changed = true;
                    }
                }
                offset += 6;
                continue;
            }

            while (offset < patched.length) {
                const size = patched[offset++];
                if (size === 0) break;
                offset += size;
            }
            continue;
        }

        if (blockId === 0x2c) {
            if (offset + 8 >= patched.length) break;
            const imagePacked = patched[offset + 8];
            offset += 9;
            if (imagePacked & 0x80) {
                offset += 3 * (1 << ((imagePacked & 0x07) + 1));
            }
            offset += 1;
            while (offset < patched.length) {
                const size = patched[offset++];
                if (size === 0) break;
                offset += size;
            }
            continue;
        }

        break;
    }
    return changed ? patched : null;
}

export function _normalizeNekoIdleGifPlaybackRate(rate?: any) {
    const value = Number(rate);
    if (!Number.isFinite(value) || value <= 1.02) return 1;
    return Math.max(1, Math.min(1.5, Math.round(value * 10) / 10));
}

export function _getNekoIdleGifPlaybackSource(src?: any, rate?: any) {
    const playbackRate = _normalizeNekoIdleGifPlaybackRate(rate);
    if (!src || playbackRate <= 1) return Promise.resolve(src || '');
    const cacheKey = `${src}@@${playbackRate}`;
    if (_NEKO_IDLE_RETURN_GIF_PLAYBACK_SOURCE_CACHE.has(cacheKey)) {
        return _NEKO_IDLE_RETURN_GIF_PLAYBACK_SOURCE_CACHE.get(cacheKey);
    }

    const sourcePromise = (async () => {
        try {
            if (typeof fetch !== 'function' || typeof Blob === 'undefined' || typeof URL === 'undefined') {
                return src;
            }
            const response = await fetch(src, { cache: 'force-cache' });
            if (!response || !response.ok) return src;
            const buffer = await response.arrayBuffer();
            const patched = _patchGifDelayRate(new Uint8Array(buffer), playbackRate);
            if (!patched) return src;
            return URL.createObjectURL(new Blob([patched], { type: 'image/gif' }));
        } catch (_: any) {
            return src;
        }
    })();

    _NEKO_IDLE_RETURN_GIF_PLAYBACK_SOURCE_CACHE.set(cacheKey, sourcePromise);
    return sourcePromise;
}

export function _getNekoIdleGifDurationMs(src?: any) {
    if (!src || typeof fetch !== 'function') return Promise.resolve(_NEKO_IDLE_RETURN_GIF_DURATION_FALLBACK_MS);
    if (_NEKO_IDLE_RETURN_GIF_DURATION_CACHE.has(src)) {
        return _NEKO_IDLE_RETURN_GIF_DURATION_CACHE.get(src);
    }

    let durationPromise: any = null;
    const clearFailedCache = () => {
        if (_NEKO_IDLE_RETURN_GIF_DURATION_CACHE.get(src) === durationPromise) {
            _NEKO_IDLE_RETURN_GIF_DURATION_CACHE.delete(src);
        }
    };
    durationPromise = (async () => {
        try {
            const response = await fetch(src, { cache: 'force-cache' });
            if (!response || !response.ok) {
                clearFailedCache();
                return _NEKO_IDLE_RETURN_GIF_DURATION_FALLBACK_MS;
            }
            const buffer = await response.arrayBuffer();
            const durationMs = _parseGifDurationMs(new Uint8Array(buffer));
            if (durationMs > 0) return durationMs;
            clearFailedCache();
            return _NEKO_IDLE_RETURN_GIF_DURATION_FALLBACK_MS;
        } catch (_: any) {
            clearFailedCache();
            return _NEKO_IDLE_RETURN_GIF_DURATION_FALLBACK_MS;
        }
    })();

    _NEKO_IDLE_RETURN_GIF_DURATION_CACHE.set(src, durationPromise);
    return durationPromise;
}

export function _getNekoIdleAnimationDurationMs(src?: any) {
    const registeredDurationMs = typeof _getNekoCatAppearanceDurationMs === 'function'
        ? _getNekoCatAppearanceDurationMs(src)
        : 0;
    return registeredDurationMs > 0
        ? Promise.resolve(registeredDurationMs)
        : _getNekoIdleGifDurationMs(src);
}

export function _buildNekoIdleAnimationRestartUrl(src?: any, playbackToken?: any) {
    if (!src || !playbackToken) return src || '';
    try {
        const url = new URL(src, window.location.href);
        if (!/\/static\/assets\/cat-resources\/appearance\/.+\.(?:gif|webp)$/i.test(url.pathname)) {
            return src;
        }
        url.searchParams.set('entry', String(playbackToken));
        return url.href;
    } catch (_: any) {
        return src;
    }
}

export function _isNekoIdleAnimationRestartUrlForSource(candidateSrc?: any, baseSrc?: any, playbackToken: any = null) {
    if (!candidateSrc || !baseSrc) return false;
    try {
        const candidate = new URL(candidateSrc, window.location.href);
        const base = new URL(baseSrc, window.location.href);
        if (playbackToken !== null && playbackToken !== undefined &&
            candidate.searchParams.get('entry') !== String(playbackToken)) {
            return false;
        }
        candidate.searchParams.delete('entry');
        base.searchParams.delete('entry');
        return candidate.href === base.href;
    } catch (_: any) {
        return playbackToken === null || playbackToken === undefined
            ? candidateSrc === baseSrc
            : candidateSrc === _buildNekoIdleAnimationRestartUrl(baseSrc, playbackToken);
    }
}

export function _cleanupNekoIdleArtTransition(art?: any) {
    if (!art) return;
    if (art.__nekoIdleTransitionTimer) {
        clearTimeout(art.__nekoIdleTransitionTimer);
        art.__nekoIdleTransitionTimer = 0;
    }
    if (typeof art.__nekoIdleTransitionPreloadCancel === 'function') {
        try { art.__nekoIdleTransitionPreloadCancel(); } catch (_: any) {}
    }
    art.__nekoIdleTransitionPreloadCancel = null;
    if (art.__nekoIdleTransitionPreload) {
        art.__nekoIdleTransitionPreload.onload = null;
        art.__nekoIdleTransitionPreload.onerror = null;
        try { art.__nekoIdleTransitionPreload.removeAttribute('src'); } catch (_: any) {}
    }
    art.__nekoIdleTransitionPreload = null;
    if (art.__nekoIdleTransitionNext) {
        // 丢弃过渡临时 <img> 前先清空 src，让 Blink 立即释放动画资源的解码帧缓存
        // （MEM_MAPPED 共享内存）。否则每次 idle 美术过渡都 createElement 一个新 <img>
        // 播 cat-idle 动画时，removeChild 后解码缓冲不及时回收，长期累积撑高 committed。
        try { art.__nekoIdleTransitionNext.removeAttribute('src'); } catch (_: any) {}
        if (art.__nekoIdleTransitionNext.parentNode) {
            art.__nekoIdleTransitionNext.parentNode.removeChild(art.__nekoIdleTransitionNext);
        }
    }
    art.__nekoIdleTransitionNext = null;
    art.__nekoIdleTransitionTo = '';

    const button = art.closest('.neko-idle-return-btn');
    if (button) {
        button.classList.remove('is-tier-transitioning');
    }
}

export function _clearNekoIdleGifPlaybackSource(art?: any) {
    if (!art) return;
    art.__nekoIdleGifPlaybackToken = (art.__nekoIdleGifPlaybackToken || 0) + 1;
    art.__nekoIdleGifPlaybackBaseSrc = '';
    art.__nekoIdleGifPlaybackRate = 1;
}

export function _clearNekoIdleHoverPlayback(art?: any) {
    if (!art) return;
    if (art.__nekoIdleHoverTimer) {
        clearTimeout(art.__nekoIdleHoverTimer);
        art.__nekoIdleHoverTimer = 0;
    }
    art.__nekoIdleHoverToken = (art.__nekoIdleHoverToken || 0) + 1;
    art.__nekoIdleHoverSrc = '';
    art.__nekoIdleHoverFallback = null;
    art.__nekoIdleHoverTier = '';
    art.__nekoIdleHoverStartedAt = 0;
    art.__nekoIdleHoverPausedJourney = false;
}

export function _applyNekoIdleGifPlaybackRate(art?: any, baseSrc?: any, rate?: any) {
    if (!art || !baseSrc) return;
    const playbackRate = _normalizeNekoIdleGifPlaybackRate(rate);
    if (playbackRate <= 1) {
        _clearNekoIdleGifPlaybackSource(art);
        if ((art.getAttribute('src') || '') !== baseSrc) {
            art.src = baseSrc;
        }
        return;
    }

    if (art.__nekoIdleGifPlaybackBaseSrc === baseSrc &&
        art.__nekoIdleGifPlaybackRate === playbackRate) {
        return;
    }

    const token = (art.__nekoIdleGifPlaybackToken || 0) + 1;
    art.__nekoIdleGifPlaybackToken = token;
    art.__nekoIdleGifPlaybackBaseSrc = baseSrc;
    art.__nekoIdleGifPlaybackRate = playbackRate;
    _getNekoIdleGifPlaybackSource(baseSrc, playbackRate).then((nextSrc?: any) => {
        if ((art.__nekoIdleGifPlaybackToken || 0) !== token) return;
        if (art.__nekoIdleGifPlaybackBaseSrc !== baseSrc) return;
        if (art.__nekoIdleGifPlaybackRate !== playbackRate) return;
        if (!nextSrc || (art.getAttribute('src') || '') === nextSrc) return;
        art.src = nextSrc;
    });
}

export function _getNekoIdleReturnCurrentArtUrl(button?: any, tier?: any) {
    const normalizedTier = _normalizeNekoIdleReturnTier(tier || (button && button.getAttribute('data-neko-idle-tier')));
    const playground = button && button.__nekoIdleCat1PlaygroundDropState;
    const playgroundActive = !!(playground && playground.active && !playground.released);
    if (playgroundActive && playground.draggingBodyId === 'cat') {
        return _getNekoIdleReturnDragActionAssetUrl(button, normalizedTier);
    }
    if (normalizedTier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1PlayActionActive(button)) {
        return button.__nekoIdleCat1PlayActionState.assetUrl || avatarBaseState.playAssetUrl;
    }
    if (normalizedTier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1EatActionActive(button)) {
        return _getNekoIdleCat1EatActionAssetUrl(button);
    }
    if (_isNekoIdleCat1VisualActionActive(button)) {
        const visualProfile = _getNekoIdleCat1ActiveVisualActionProfile(button);
        if (visualProfile && _getNekoIdleVisualActionTier(visualProfile) === normalizedTier) {
            return _getNekoIdleCat1VisualActionAssetUrl(button);
        }
    }
    if (normalizedTier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1StretchActionActive(button)) {
        return _getNekoIdleCat1StretchAssetUrl();
    }
    if (normalizedTier === _NEKO_IDLE_TIER_CAT1 && playgroundActive &&
        _isNekoIdleCat1PlaygroundMoveActive(button)) {
        const state = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
        if (!state.playgroundJourney || state.substate === state.profile.walkingSubstate) {
            return state.profile.assets.walking();
        }
    }
    if (playgroundActive) {
        const body = playground.bodies.get('cat');
        const airborne = body ? !body.grounded : playground.phase === 'dropping';
        if (airborne) {
            return _getNekoCatAppearanceUrl(`playground.${normalizedTier}.air`, { random: false }) ||
                _getNekoIdleReturnAssetUrl(normalizedTier, button);
        }
        return _getNekoIdleReturnAssetUrl(normalizedTier, button);
    }
    return normalizedTier === _NEKO_IDLE_TIER_CAT1
        ? _getNekoIdleCat1ArtSource(button)
        : _getNekoIdleReturnAssetUrl(normalizedTier, button);
}

export function _getNekoIdleCat1RapidDragAssetUrl(button?: any, tier?: any) {
    if (_normalizeNekoIdleReturnTier(tier) !== _NEKO_IDLE_TIER_CAT1) return '';
    const state = button && button.__nekoIdleReturnDragActionState;
    if (!state || !state.active || !state.rapidActive || !avatarBaseState.rapidDragAssetUrl) return '';
    return `${avatarBaseState.rapidDragAssetUrl}${_getNekoIdleReturnAssetVersionSuffix()}`;
}

export function _getNekoIdleReturnDragActionAssetUrl(button?: any, tier?: any) {
    if (!button) return '';
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    const rapidSrc = _getNekoIdleCat1RapidDragAssetUrl(button, normalizedTier);
    const cachedDragSrc = button.__nekoIdleReturnDragAssetTier === normalizedTier
        ? button.__nekoIdleReturnDragAssetUrl
        : '';
    const dragSrc = rapidSrc || cachedDragSrc || _pickNekoIdleReturnDragAssetUrl(normalizedTier);
    if (!dragSrc) return '';
    if (!rapidSrc) {
        button.__nekoIdleReturnDragAssetUrl = dragSrc;
        button.__nekoIdleReturnDragAssetTier = normalizedTier;
    }
    return dragSrc;
}

export function _getNekoIdleCat1ArtSource(button?: any) {
    const profile = _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    if (_isNekoIdleCat1VisualActionActive(button)) {
        return _getNekoIdleCat1VisualActionAssetUrl(button);
    }
    if (_isNekoIdleCat1StretchActionActive(button)) {
        return _getNekoIdleCat1StretchAssetUrl();
    }
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!state) return profile.assets.idle(button);
    if (state.substate === profile.walkingSubstate) {
        return profile.assets.walking();
    }
    return profile.assets.idle(button);
}
