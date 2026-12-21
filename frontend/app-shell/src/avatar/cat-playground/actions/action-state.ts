/** Action profiles, current playback state, cancellation timers and yarn visibility. */

import {
    _getNekoCatAppearanceDurationMs,
    _getNekoCatAppearanceUrl,
    _getNekoCatVoiceUrl,
    isNekoIdleCatAudioEnabled,
} from '../../floating-controls/cat-resources';
import {
    _NEKO_IDLE_CAT1_EAT_ASSET_SLOTS,
    _NEKO_IDLE_CAT1_NATIVE_YARN_VISIBLE_SIZE_PX,
    _NEKO_IDLE_CAT1_PLAY_YARN_RELEASE_SIZE_PX,
    _NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS,
    _NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS,
    _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS,
    _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_FALLBACK_VISIBLE_MS,
    _NEKO_IDLE_THOUGHT_BUBBLE_VISIBLE_MS,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_CAT2,
    _NEKO_IDLE_TIER_CAT3,
    _NEKO_IDLE_TIER_NONE,
} from '../../floating-controls/constants';
import { _forEachNekoIdleReturnButton, _getNekoIdleReturnContainerFromButton } from '../drag/return-controls';
import {
    _getNekoIdleCurrentCharacterName,
    _getNekoIdleReactChatMinimizedShell,
} from '../idle-journey-and-presentation';
import {
    _getNekoIdleCat1VisualActionAssetUrlForSlot,
    _getNekoIdleThoughtBubbleBgAssetUrl,
    _getNekoIdleThoughtBubbleItemAssetUrl,
    _isNekoIdleCat1NativeWaylandSelfBallRuntime,
    _normalizeNekoIdleReturnTier,
    _pickNekoIdleThoughtBubbleBgAsset,
    _pickNekoIdleThoughtBubbleItemAssetUrl,
    _prepareNekoIdleSound,
    _setNekoIdleThoughtBubbleFocusable,
    _startNekoIdleSound,
    _stopNekoIdleSoundAudio,
} from '../interaction/assets-and-sound';

export function _pickNekoIdleCat1EatActionAssetUrl() {
    const slotIndex = Math.floor(Math.random() * _NEKO_IDLE_CAT1_EAT_ASSET_SLOTS.length);
    return _getNekoCatAppearanceUrl(_NEKO_IDLE_CAT1_EAT_ASSET_SLOTS[slotIndex], { random: false });
}

export function _getNekoIdleCat1EatActionState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleCat1EatActionState) {
        button.__nekoIdleCat1EatActionState = {
            active: false,
            token: 0,
            timer: 0,
            audioTimer: 0,
            entryTimer: 0,
            entryPlaybackToken: 0,
            sourceLoadCleanup: null,
            audio: null,
            fadeFrame: 0,
            fadeToken: 0,
            assetUrl: '',
            resumeJourney: false,
            catMindActionId: '',
            catMindRunId: '',
            catMindStartedAt: 0,
            catMindSource: '',
            catMindRequestId: '',
            catMindTier: _NEKO_IDLE_TIER_NONE,
            catMindResultReported: false
        };
    }
    return button.__nekoIdleCat1EatActionState;
}

export function _getNekoIdleCat1EatActionAssetUrl(button?: any) {
    const state = button && button.__nekoIdleCat1EatActionState;
    return state && state.active ? state.assetUrl : '';
}

export function _isNekoIdleCat1EatActionActive(button?: any) {
    const state = button && button.__nekoIdleCat1EatActionState;
    return !!(state && state.active);
}

export function _isAnyNekoIdleCat1EatActionActive() {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = _isNekoIdleCat1EatActionActive(button);
    });
    return active;
}

export function _clearNekoIdleCat1EatActionTimers(state?: any) {
    if (!state) return;
    if (state.sourceLoadCleanup) {
        state.sourceLoadCleanup();
        state.sourceLoadCleanup = null;
    }
    if (state.entryTimer) {
        clearTimeout(state.entryTimer);
        state.entryTimer = 0;
    }
    if (state.timer) {
        clearTimeout(state.timer);
        state.timer = 0;
    }
    if (state.audioTimer) {
        clearTimeout(state.audioTimer);
        state.audioTimer = 0;
    }
}

export function _shouldResumeNekoIdleJourneyAfterActionTakeover(art?: any, journey?: any) {
    return !!(journey &&
        journey.profile &&
        journey.substate === journey.profile.walkingSubstate &&
        (!journey.paused || (art && art.__nekoIdleHoverPausedJourney === true)));
}

const _NEKO_IDLE_CAT1_VISUAL_ACTION_PROFILES: any = Object.freeze({
    happy: Object.freeze({
        key: 'happy',
        slot: 'action.cat1.happy',
        capability: 'cat1_happy',
        requestName: 'requestCat1Happy',
        className: 'is-cat1-happy',
        layout: 'normal',
        startedReason: 'cat1-happy-action',
        cancelledReason: 'cat1-happy-action-cancelled',
        finishedReason: 'cat1-happy-action-finished'
    }),
    touch: Object.freeze({
        key: 'touch',
        slot: 'action.cat1.touch',
        capability: 'cat1_touch',
        requestName: 'requestCat1Touch',
        className: 'is-cat1-touching',
        layout: 'normal',
        startedReason: 'cat1-touch-action',
        cancelledReason: 'cat1-touch-action-cancelled',
        finishedReason: 'cat1-touch-action-finished'
    }),
    cosplay1: Object.freeze({
        key: 'cosplay1',
        slot: 'action.cat1.cosplay_1',
        capability: 'cat1_cosplay_1',
        requestName: 'requestCat1Cosplay1',
        className: 'is-cat1-cosplay-1',
        layout: 'normal',
        startedReason: 'cat1-cosplay-1-action',
        cancelledReason: 'cat1-cosplay-1-action-cancelled',
        finishedReason: 'cat1-cosplay-1-action-finished'
    }),
    change: Object.freeze({
        key: 'change', slot: 'action.cat1.change', capability: 'cat1_change',
        requestName: 'requestCat1Change', layout: 'normal',
        startedReason: 'cat1-change-action', cancelledReason: 'cat1-change-action-cancelled',
        finishedReason: 'cat1-change-action-finished'
    }),
    cosplay2: Object.freeze({
        key: 'cosplay2', slot: 'action.cat1.cosplay_2', capability: 'cat1_cosplay_2',
        requestName: 'requestCat1Cosplay2', layout: 'normal',
        startedReason: 'cat1-cosplay-2-action', cancelledReason: 'cat1-cosplay-2-action-cancelled',
        finishedReason: 'cat1-cosplay-2-action-finished'
    }),
    eat2: Object.freeze({
        key: 'eat2', slot: 'action.cat1.eat_2', capability: 'cat1_eat_2',
        requestName: 'requestCat1Eat2', layout: 'normal',
        startedReason: 'cat1-eat-2-action', cancelledReason: 'cat1-eat-2-action-cancelled',
        finishedReason: 'cat1-eat-2-action-finished'
    }),
    eat3: Object.freeze({
        key: 'eat3', slot: 'action.cat1.eat_3', capability: 'cat1_eat_3',
        requestName: 'requestCat1Eat3', layout: 'normal',
        startedReason: 'cat1-eat-3-action', cancelledReason: 'cat1-eat-3-action-cancelled',
        finishedReason: 'cat1-eat-3-action-finished'
    }),
    laugh: Object.freeze({
        key: 'laugh', slot: 'action.cat1.laugh', capability: 'cat1_laugh',
        requestName: 'requestCat1Laugh', layout: 'normal',
        startedReason: 'cat1-laugh-action', cancelledReason: 'cat1-laugh-action-cancelled',
        finishedReason: 'cat1-laugh-action-finished'
    }),
    lionDance: Object.freeze({
        key: 'lionDance', slot: 'action.cat1.lion_dance', capability: 'cat1_lion_dance',
        requestName: 'requestCat1LionDance', layout: 'tall-bottom',
        startedReason: 'cat1-lion-dance-action', cancelledReason: 'cat1-lion-dance-action-cancelled',
        finishedReason: 'cat1-lion-dance-action-finished'
    }),
    love1: Object.freeze({
        key: 'love1', slot: 'action.cat1.love_1', capability: 'cat1_love_1',
        requestName: 'requestCat1Love1', layout: 'normal',
        startedReason: 'cat1-love-1-action', cancelledReason: 'cat1-love-1-action-cancelled',
        finishedReason: 'cat1-love-1-action-finished'
    }),
    mouse: Object.freeze({
        key: 'mouse', slot: 'action.cat1.mouse', capability: 'cat1_mouse',
        requestName: 'requestCat1Mouse', layout: 'wide-centered',
        startedReason: 'cat1-mouse-action', cancelledReason: 'cat1-mouse-action-cancelled',
        finishedReason: 'cat1-mouse-action-finished'
    }),
    banana: Object.freeze({
        key: 'banana', slot: 'action.cat1.banana', capability: 'cat1_banana',
        requestName: 'requestCat1Banana', layout: 'wide-centered', waitForArt: true,
        startedReason: 'cat1-banana-action', cancelledReason: 'cat1-banana-action-cancelled',
        finishedReason: 'cat1-banana-action-finished'
    }),
    catnip1: Object.freeze({
        key: 'catnip1', slot: 'action.cat1.catnip_1', capability: 'cat1_catnip_1',
        requestName: 'requestCat1Catnip1', layout: 'normal', waitForArt: true,
        startedReason: 'cat1-catnip-1-action', cancelledReason: 'cat1-catnip-1-action-cancelled',
        finishedReason: 'cat1-catnip-1-action-finished'
    }),
    catnip2: Object.freeze({
        key: 'catnip2', slot: 'action.cat1.catnip_2', capability: 'cat1_catnip_2',
        requestName: 'requestCat1Catnip2', layout: 'normal', waitForArt: true,
        startedReason: 'cat1-catnip-2-action', cancelledReason: 'cat1-catnip-2-action-cancelled',
        finishedReason: 'cat1-catnip-2-action-finished'
    }),
    cry: Object.freeze({
        key: 'cry', slot: 'action.cat1.cry', capability: 'cat1_cry',
        requestName: 'requestCat1Cry', layout: 'normal', waitForArt: true,
        startedReason: 'cat1-cry-action', cancelledReason: 'cat1-cry-action-cancelled',
        finishedReason: 'cat1-cry-action-finished'
    }),
    ninjutsu: Object.freeze({
        key: 'ninjutsu', slot: 'action.cat1.ninjutsu', capability: 'cat1_ninjutsu',
        requestName: 'requestCat1Ninjutsu', layout: 'wide-centered', waitForArt: true,
        startedReason: 'cat1-ninjutsu-action', cancelledReason: 'cat1-ninjutsu-action-cancelled',
        finishedReason: 'cat1-ninjutsu-action-finished'
    }),
    wag1: Object.freeze({
        key: 'wag1', slot: 'action.cat1.wag_1', capability: 'cat1_wag_1',
        requestName: 'requestCat1Wag1', layout: 'normal', waitForArt: true,
        startedReason: 'cat1-wag-1-action', cancelledReason: 'cat1-wag-1-action-cancelled',
        finishedReason: 'cat1-wag-1-action-finished'
    }),
    wag2: Object.freeze({
        key: 'wag2', slot: 'action.cat1.wag_2', capability: 'cat1_wag_2',
        requestName: 'requestCat1Wag2', layout: 'normal', waitForArt: true,
        startedReason: 'cat1-wag-2-action', cancelledReason: 'cat1-wag-2-action-cancelled',
        finishedReason: 'cat1-wag-2-action-finished'
    }),
    oiia: Object.freeze({
        key: 'oiia', slot: 'action.cat1.oiia', capability: 'cat1_oiia',
        requestName: 'requestCat1Oiia', layout: 'normal', repeatCount: 3,
        sound: Object.freeze({ slot: 'cat1.oiia', volume: 0.12, startDelayMs: 510 }),
        startedReason: 'cat1-oiia-action', cancelledReason: 'cat1-oiia-action-cancelled',
        finishedReason: 'cat1-oiia-action-finished'
    }),
    wave: Object.freeze({
        key: 'wave', slot: 'action.cat1.wave', capability: 'cat1_wave',
        requestName: 'requestCat1Wave', layout: 'normal',
        startedReason: 'cat1-wave-action', cancelledReason: 'cat1-wave-action-cancelled',
        finishedReason: 'cat1-wave-action-finished'
    }),
    sad: Object.freeze({
        key: 'sad', slot: 'action.cat1.sad', capability: 'cat1_sad',
        requestName: 'requestCat1Sad', layout: 'normal',
        startedReason: 'cat1-sad-action', cancelledReason: 'cat1-sad-action-cancelled',
        finishedReason: 'cat1-sad-action-finished'
    }),
    hiss: Object.freeze({
        key: 'hiss', slot: 'action.cat1.hiss', capability: 'cat1_hiss',
        requestName: 'requestCat1Hiss', layout: 'normal', startedOnPlayback: true,
        interaction: Object.freeze({
            replaceMenuReason: 'cat1-hiss-preempt',
            onPlaybackStarted: () => window.nekoCatMind?.confirmCatHissPlayback?.()
        }),
        sound: Object.freeze({ slot: 'cat1.hiss', volume: 0.12, startDelayMs: 0 }),
        startedReason: 'cat1-hiss-action', cancelledReason: 'cat1-hiss-action-cancelled',
        finishedReason: 'cat1-hiss-action-finished'
    }),
    sad2: Object.freeze({
        key: 'sad2', slot: 'action.cat1.sad_2', capability: 'cat1_sad_2',
        requestName: 'requestCat1Sad2', layout: 'normal', waitForArt: true,
        startedReason: 'cat1-sad-2-action', cancelledReason: 'cat1-sad-2-action-cancelled',
        finishedReason: 'cat1-sad-2-action-finished'
    }),
    scared: Object.freeze({
        key: 'scared', slot: 'action.cat1.scared', capability: 'cat1_scared',
        requestName: 'requestCat1Scared', layout: 'normal',
        startedReason: 'cat1-scared-action', cancelledReason: 'cat1-scared-action-cancelled',
        finishedReason: 'cat1-scared-action-finished'
    }),
    stroke: Object.freeze({
        key: 'stroke', slot: 'action.cat1.stroke', capability: 'cat1_stroke',
        requestName: 'requestCat1Stroke', layout: 'normal',
        startedReason: 'cat1-stroke-action', cancelledReason: 'cat1-stroke-action-cancelled',
        finishedReason: 'cat1-stroke-action-finished'
    }),
    wagging: Object.freeze({
        key: 'wagging', slot: 'action.cat1.wagging', capability: 'cat1_wagging',
        requestName: 'requestCat1Wagging', layout: 'normal',
        startedReason: 'cat1-wagging-action', cancelledReason: 'cat1-wagging-action-cancelled',
        finishedReason: 'cat1-wagging-action-finished'
    })
});

const _NEKO_IDLE_SLEEP_VISUAL_ACTION_PROFILES: any = Object.freeze({
    cat2Back1_1: Object.freeze({
        key: 'cat2Back1_1', slot: 'action.cat2.back1_1', capability: 'cat2_back1_1',
        requestName: 'requestCat2Back1_1', tier: 'cat2', terminalTier: 'cat1',
        layout: 'wide-125-centered',
        startedReason: 'cat2-back1-1-action', cancelledReason: 'cat2-back1-1-action-cancelled',
        finishedReason: 'cat2-back1-1-action-finished'
    }),
    cat2Turn1: Object.freeze({
        key: 'cat2Turn1', slot: 'action.cat2.turn_1', capability: 'cat2_turn_1',
        requestName: 'requestCat2Turn1', tier: 'cat2',
        layout: 'wide-centered',
        startedReason: 'cat2-turn-1-action', cancelledReason: 'cat2-turn-1-action-cancelled',
        finishedReason: 'cat2-turn-1-action-finished'
    }),
    cat3Turn2: Object.freeze({
        key: 'cat3Turn2', slot: 'action.cat3.turn_2', capability: 'cat3_turn_2',
        requestName: 'requestCat3Turn2', tier: 'cat3',
        layout: 'normal',
        startedReason: 'cat3-turn-2-action', cancelledReason: 'cat3-turn-2-action-cancelled',
        finishedReason: 'cat3-turn-2-action-finished'
    }),
    cat3Back1_1: Object.freeze({
        key: 'cat3Back1_1', slot: 'action.cat3.back1_1', capability: 'cat3_back1_1',
        requestName: 'requestCat3Back1_1', tier: 'cat3', terminalTier: 'cat1',
        layout: 'normal',
        startedReason: 'cat3-back1-1-action', cancelledReason: 'cat3-back1-1-action-cancelled',
        finishedReason: 'cat3-back1-1-action-finished'
    }),
    cat3Back1_2: Object.freeze({
        key: 'cat3Back1_2', slot: 'action.cat3.back1_2', capability: 'cat3_back1_2',
        requestName: 'requestCat3Back1_2', tier: 'cat3', terminalTier: 'cat1',
        layout: 'normal',
        startedReason: 'cat3-back1-2-action', cancelledReason: 'cat3-back1-2-action-cancelled',
        finishedReason: 'cat3-back1-2-action-finished'
    })
});

export const _NEKO_IDLE_VISUAL_ACTION_PROFILES: any = Object.freeze({
    ..._NEKO_IDLE_CAT1_VISUAL_ACTION_PROFILES,
    ..._NEKO_IDLE_SLEEP_VISUAL_ACTION_PROFILES
});

const _NEKO_IDLE_CAT1_RANDOM_VISUAL_ACTION_KEYS = Object.freeze([
    'happy',
    'touch',
    'laugh',
    'love1',
    'wagging',
    'banana',
    'ninjutsu',
    'oiia'
]);

export function _pickNekoIdleRandomVisualActionKey(tier?: any) {
    const roll = Math.max(0, Math.min(0.999999999999, Number(Math.random()) || 0));
    if (tier === _NEKO_IDLE_TIER_CAT2) return roll < 0.8 ? 'cat2Turn1' : 'cat2Back1_1';
    if (tier === _NEKO_IDLE_TIER_CAT3) {
        if (roll < 0.8) return 'cat3Turn2';
        return roll < 0.9 ? 'cat3Back1_1' : 'cat3Back1_2';
    }
    if (tier !== _NEKO_IDLE_TIER_CAT1) return '';
    const index = Math.floor(roll * _NEKO_IDLE_CAT1_RANDOM_VISUAL_ACTION_KEYS.length);
    return _NEKO_IDLE_CAT1_RANDOM_VISUAL_ACTION_KEYS[index] || '';
}

export function _getNekoIdleCat1VisualActionProfile(actionKey?: any) {
    return _NEKO_IDLE_VISUAL_ACTION_PROFILES[actionKey] || null;
}

// Explicit previews have no interaction source or gameplay effects.
export function _getNekoIdleVisualActionInteraction(profile?: any, options?: any) {
    return options.interaction === 'contextmenu' || options.interaction === 'recovery'
        ? profile.interaction : null;
}

export function _getNekoIdleVisualActionTier(profile?: any) {
    return profile && profile.tier ? profile.tier : _NEKO_IDLE_TIER_CAT1;
}

export function _getNekoIdleVisualActionTerminalTier(profile?: any) {
    return profile && profile.terminalTier
        ? profile.terminalTier
        : _getNekoIdleVisualActionTier(profile);
}

export function _getNekoIdleCat1VisualActionState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleCat1VisualActionState) {
        button.__nekoIdleCat1VisualActionState = {
            active: false,
            actionKey: '',
            token: 0,
            timer: 0,
            entryTimer: 0,
            entryPlaybackToken: 0,
            sourceLoadCleanup: null,
            audio: null,
            audioStartTimer: 0,
            resumeJourney: false,
            presentationOnTerminal: null
        };
    }
    // Keep the original happy state handle stable for callers that started using
    // the first visual action before the shared single-cycle runner existed.
    button.__nekoIdleCat1HappyActionState = button.__nekoIdleCat1VisualActionState;
    return button.__nekoIdleCat1VisualActionState;
}

export function _getNekoIdleCat1ActiveVisualActionProfile(button?: any) {
    const state = button && button.__nekoIdleCat1VisualActionState;
    return state && state.active
        ? _getNekoIdleCat1VisualActionProfile(state.actionKey)
        : null;
}

export function _isNekoIdleCat1VisualActionActive(button?: any, actionKey: any = '') {
    const state = button && button.__nekoIdleCat1VisualActionState;
    return !!(state && state.active && (!actionKey || state.actionKey === actionKey));
}

export function _isAnyNekoIdleCat1VisualActionActive(exceptButton: any = null) {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = button !== exceptButton && _isNekoIdleCat1VisualActionActive(button);
    });
    return active;
}

export function _getNekoIdleCat1VisualActionAssetUrl(button?: any) {
    const profile = _getNekoIdleCat1ActiveVisualActionProfile(button);
    if (!profile) return '';
    return button.__nekoIdleCat1VisualActionState.assetUrl || _getNekoIdleCat1VisualActionAssetUrlForSlot(profile.slot);
}

export function _finishNekoIdleVisualActionTierTransition(profile?: any) {
    if (!profile ||
        _getNekoIdleVisualActionTerminalTier(profile) === _getNekoIdleVisualActionTier(profile)) {
        return true;
    }
    const autoGoodbye = typeof window !== 'undefined' ? window.nekoAutoGoodbye : null;
    if (_getNekoIdleVisualActionTerminalTier(profile) !== _NEKO_IDLE_TIER_CAT1 ||
        !autoGoodbye || typeof autoGoodbye.demoteVisualTierToCat1 !== 'function') {
        return false;
    }
    // The cat woke up on its own: the chat window must not treat this demotion
    // as the user coming back, so it gets its own source.
    return autoGoodbye.demoteVisualTierToCat1(
        'cat-sleep-wake-demotion',
        profile.finishedReason
    ) === true;
}

export function _startNekoIdleCat1VisualActionSoundCycle(state?: any, sound?: any) {
    const src = _getNekoCatVoiceUrl(sound.slot);
    if (!src) return false;
    const audio = _prepareNekoIdleSound(state, src, sound.volume);
    if (!audio || state.audio !== audio) return false;
    if (isNekoIdleCatAudioEnabled()) {
        _startNekoIdleSound(state, audio, { retryOnNotAllowed: true });
    } else {
        _stopNekoIdleSoundAudio(state);
    }
    return true;
}

export function _scheduleNekoIdleCat1VisualActionSound(state?: any, sound?: any, token?: any, startedAt?: any, cycleMs?: any, repeatCount?: any, canContinue?: any, initialCycle: any = 0) {
    if (initialCycle >= repeatCount) return;
    const { slot, volume, startDelayMs } = sound;
    const src = _getNekoCatVoiceUrl(slot);
    if (!src) return;

    const scheduleAt = (time?: any, callback?: any) => {
        const delayMs = Math.max(0, time - Date.now());
        if (delayMs <= 0) {
            if (!state.active || state.token !== token) return;
            if (canContinue && !canContinue()) return;
            callback();
            return;
        }
        state.audioStartTimer = setTimeout(() => {
            if (!state.active || state.token !== token) return;
            if (canContinue && !canContinue()) return;
            state.audioStartTimer = 0;
            callback();
        }, delayMs);
    };
    const prepareCycle = (cycle?: any) => {
        // The image loops on its own, so keep every cue anchored to its first load.
        const cycleStart = startedAt + cycle * cycleMs;
        const audio = _prepareNekoIdleSound(state, src, volume);
        scheduleAt(cycleStart + startDelayMs, () => {
            if (audio && state.audio === audio) {
                if (isNekoIdleCatAudioEnabled()) {
                    _startNekoIdleSound(state, audio);
                } else {
                    _stopNekoIdleSoundAudio(state);
                }
            }
            if (cycle + 1 < repeatCount) {
                scheduleAt(cycleStart + cycleMs, () => prepareCycle(cycle + 1));
            }
        });
    };
    if (initialCycle > 0) {
        scheduleAt(startedAt + initialCycle * cycleMs, () => prepareCycle(initialCycle));
    } else {
        prepareCycle(0);
    }
}

export function _getNekoIdleCat1HappyActionState(button?: any) {
    return _getNekoIdleCat1VisualActionState(button);
}

export function _isNekoIdleCat1HappyActionActive(button?: any) {
    return _isNekoIdleCat1VisualActionActive(button, 'happy');
}

export function _isAnyNekoIdleCat1HappyActionActive() {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = _isNekoIdleCat1HappyActionActive(button);
    });
    return active;
}

export function _getNekoIdleCat1TouchActionState(button?: any) {
    return _getNekoIdleCat1VisualActionState(button);
}

export function _isNekoIdleCat1TouchActionActive(button?: any) {
    return _isNekoIdleCat1VisualActionActive(button, 'touch');
}

export function _getNekoIdleCat1Cosplay1ActionState(button?: any) {
    return _getNekoIdleCat1VisualActionState(button);
}

export function _isNekoIdleCat1Cosplay1ActionActive(button?: any) {
    return _isNekoIdleCat1VisualActionActive(button, 'cosplay1');
}

export function _getNekoIdleCat1StretchActionState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleCat1StretchActionState) {
        button.__nekoIdleCat1StretchActionState = {
            active: false,
            token: 0,
            timer: 0,
            entryTimer: 0,
            entryPlaybackToken: 0,
            sourceLoadCleanup: null,
            audio: null,
            fadeFrame: 0,
            fadeToken: 0,
            resumeJourney: false,
            presentationOnTerminal: null
        };
    }
    return button.__nekoIdleCat1StretchActionState;
}

export function _isNekoIdleCat1StretchActionActive(button?: any) {
    const state = button && button.__nekoIdleCat1StretchActionState;
    return !!(state && state.active);
}

export function _isAnyNekoIdleCat1StretchActionActive() {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = _isNekoIdleCat1StretchActionActive(button);
    });
    return active;
}

// Reuse the runner's actual playback boundary and duration. Loading and
// the stretch final hold do not add work, and cancellation consumes it once.
let _nekoCatPlaybackSequence = 0;

export function _beginNekoCatMindPlaybackActivity(state?: any, src?: any, startedAt?: any) {
    state.playbackActivity = {
        startedAt,
        activityId: state.catMindRunId || `cat1-playback:${startedAt}:${++_nekoCatPlaybackSequence}`,
        durationMs: typeof _getNekoCatAppearanceDurationMs === 'function' ? _getNekoCatAppearanceDurationMs(src) : 0
    };
}

export function _takeNekoCatMindPlaybackActivity(state?: any) {
    const activity = state.playbackActivity;
    state.playbackActivity = null;
    if (!activity) return { playbackProgress: 0 };
    const elapsed = Math.max(0, Date.now() - activity.startedAt);
    return {
        activityId: activity.activityId,
        startedAt: activity.startedAt,
        playbackProgress: activity.durationMs > 0 ? Math.min(1, elapsed / activity.durationMs) : 0
    };
}

export function _getNekoIdleCat1PlayActionState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleCat1PlayActionState) {
        button.__nekoIdleCat1PlayActionState = {
            active: false,
            token: 0,
            timer: 0,
            audioTimer: 0,
            audio: null,
            fadeFrame: 0,
            fadeToken: 0,
            resumeJourney: false,
            yarnShell: null,
            yarnHidden: false,
            entryTimer: 0,
            entryPlaybackToken: 0,
            sourceLoadCleanup: null,
            playgroundYarnControl: null,
            playbackStarted: false,
            presentationOnTerminal: null,
            catMindActionId: '',
            catMindRunId: '',
            catMindStartedAt: 0,
            catMindSource: '',
            catMindRequestId: '',
            catMindTier: _NEKO_IDLE_TIER_NONE,
            catMindResultReported: false
        };
    }
    return button.__nekoIdleCat1PlayActionState;
}

export function _isNekoIdleCat1PlayActionActive(button?: any) {
    const state = button && button.__nekoIdleCat1PlayActionState;
    return !!(state && state.active);
}

export function _isAnyNekoIdleCat1PlayActionActive() {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = _isNekoIdleCat1PlayActionActive(button);
    });
    return active;
}

export function _isNekoIdleDesktopWindowTopEdgeActionActive(button?: any) {
    const desktopTopEdge = typeof window !== 'undefined'
        ? window.NekoDesktopWindowTopEdgePerch
        : null;
    return !!(desktopTopEdge
        && typeof desktopTopEdge.isActive === 'function'
        && desktopTopEdge.isActive(button));
}

export function _isNekoIdleDesktopWindowEdgePeekActionActive(button?: any) {
    const desktopEdgePeek = typeof window !== 'undefined'
        ? window.NekoDesktopWindowEdgePeek
        : null;
    return !!(desktopEdgePeek
        && typeof desktopEdgePeek.isActive === 'function'
        && desktopEdgePeek.isActive(button));
}

export function _isNekoIdleDesktopWindowDoorWalkActionActive(button?: any) {
    const desktopDoorWalk = typeof window !== 'undefined'
        ? window.NekoDesktopWindowDoorWalk
        : null;
    return !!(desktopDoorWalk
        && typeof desktopDoorWalk.isActive === 'function'
        && desktopDoorWalk.isActive(button));
}

export function _isNekoIdleDesktopWindowInteractionActionActive(button?: any) {
    const desktopInteractions = typeof window !== 'undefined'
        ? window.NekoDesktopWindowInteractions
        : null;
    const presentationActive = desktopInteractions
        && typeof desktopInteractions.isActive === 'function'
        ? desktopInteractions.isActive(button)
        : (_isNekoIdleDesktopWindowTopEdgeActionActive(button)
            || _isNekoIdleDesktopWindowEdgePeekActionActive(button));
    return presentationActive
        || _isNekoIdleDesktopWindowDoorWalkActionActive(button);
}

export function _isNekoIdleCat1PlaygroundMoveActive(button?: any) {
    const playground = button && button.__nekoIdleCat1PlaygroundDropState;
    const journey = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const plan = journey && journey.pairMovePlan;
    const approach = journey && journey.playgroundJourney;
    return !!(playground && playground.active &&
        ((plan && plan.playgroundState === playground && plan.playgroundToken === playground.token) ||
            (approach && approach.playgroundState === playground && approach.playgroundToken === playground.token)));
}

export function _clearNekoIdleCat1PlayActionTimers(state?: any) {
    if (!state) return;
    if (state.sourceLoadCleanup) {
        state.sourceLoadCleanup();
        state.sourceLoadCleanup = null;
    }
    if (state.entryTimer) {
        clearTimeout(state.entryTimer);
        state.entryTimer = 0;
    }
    if (state.timer) {
        clearTimeout(state.timer);
        state.timer = 0;
    }
    if (state.audioTimer) {
        clearTimeout(state.audioTimer);
        state.audioTimer = 0;
    }
}

export function _normalizeNekoIdleRectForMessage(rect?: any) {
    if (!rect) return null;
    const left = Math.round(Number(rect.left));
    const top = Math.round(Number(rect.top));
    const width = Math.round(Number(rect.width));
    const height = Math.round(Number(rect.height));
    if (![left, top, width, height].every(Number.isFinite) || width <= 0 || height <= 0) return null;
    return {
        left,
        top,
        width,
        height,
        right: Math.round(Number.isFinite(Number(rect.right)) ? Number(rect.right) : left + width),
        bottom: Math.round(Number.isFinite(Number(rect.bottom)) ? Number(rect.bottom) : top + height)
    };
}

export function _getNekoIdleScreenOffset() {
    const x = Number.isFinite(Number(window.screenX)) ? Number(window.screenX) : Number(window.screenLeft);
    const y = Number.isFinite(Number(window.screenY)) ? Number(window.screenY) : Number(window.screenTop);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    return { x, y };
}

export function _getNekoIdleCat1PlayYarnReleasePayload(button?: any, state?: any, reason?: any) {
    const payload: any = {
        releaseDrag: true,
        releaseReason: reason || 'cat1-play-action-finished'
    };
    const container = _getNekoIdleReturnContainerFromButton(button);
    const rect = container && typeof container.getBoundingClientRect === 'function'
        ? container.getBoundingClientRect()
        : null;
    if (!rect || rect.width <= 0 || rect.height <= 0) return payload;

    // 原生 Wayland bridge 接收 58px 可见矩形，并在 Chat preload 中转换回
    // 88px 输入锚点；继续发送最终目标，避免只解除隐藏却留在上一次 pair-move 位置。
    const ballSize = _isNekoIdleCat1NativeWaylandSelfBallRuntime()
        ? _NEKO_IDLE_CAT1_NATIVE_YARN_VISIBLE_SIZE_PX
        : _NEKO_IDLE_CAT1_PLAY_YARN_RELEASE_SIZE_PX;
    const gap = 12;
    const facingRight = state && typeof state.releaseFacingRight === 'boolean'
        ? state.releaseFacingRight
        : !!(button && button.classList && button.classList.contains('is-cat1-facing-right'));
    const left = facingRight ? rect.right + gap : rect.left - ballSize - gap;
    const top = rect.top + rect.height * 0.58 - ballSize / 2;
    const maxLeft = Math.max(0, window.innerWidth - ballSize);
    const maxTop = Math.max(0, window.innerHeight - ballSize);
    const targetRect = _normalizeNekoIdleRectForMessage({
        left: Math.max(0, Math.min(left, maxLeft)),
        top: Math.max(0, Math.min(top, maxTop)),
        width: ballSize,
        height: ballSize
    });
    if (!targetRect) return payload;
    payload.targetRect = targetRect;

    const screenOffset = _getNekoIdleScreenOffset();
    if (screenOffset) {
        payload.targetScreenRect = _normalizeNekoIdleRectForMessage({
            left: targetRect.left + screenOffset.x,
            top: targetRect.top + screenOffset.y,
            width: targetRect.width,
            height: targetRect.height
        });
    }
    return payload;
}

export function _postNekoIdleCat1PlayYarnVisibilityState(hidden?: any, detail: any = {}) {
    const message = Object.assign({}, detail && typeof detail === 'object' ? detail : {}, {
        action: 'idle_cat1_play_yarn_visibility',
        source: 'pet-window',
        lanlan_name: _getNekoIdleCurrentCharacterName(),
        hidden: !!hidden,
        timestamp: Date.now()
    });
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-play-yarn-visibility', {
            detail: Object.assign({ via: 'local' }, message)
        }));
    } catch (_: any) {}
    const channel = window.appInterpage && window.appInterpage.nekoBroadcastChannel;
    if (!channel || typeof channel.postMessage !== 'function') return;
    try {
        channel.postMessage(message);
    } catch (error: any) {
        if (typeof console !== 'undefined' && console.warn) {
            console.warn('[NekoIdleCat1] play yarn visibility postMessage failed:', error && error.message ? error.message : error);
        }
    }
}

export function _setNekoIdleCat1PlayYarnHidden(state?: any, hidden?: any, detail: any = {}) {
    if (!state) return;
    if (hidden) {
        if (state.yarnHidden) return;
        const shell = _getNekoIdleReactChatMinimizedShell();
        if (shell) {
            shell.setAttribute('data-neko-cat1-play-hidden', 'true');
            state.yarnShell = shell;
        }
        state.yarnHidden = true;
        _postNekoIdleCat1PlayYarnVisibilityState(true);
        return;
    }
    const shell = state.yarnShell;
    state.yarnShell = null;
    const wasHidden = state.yarnHidden;
    state.yarnHidden = false;
    if (shell && shell.isConnected) {
        shell.removeAttribute('data-neko-cat1-play-hidden');
    }
    if (wasHidden) {
        _postNekoIdleCat1PlayYarnVisibilityState(false, detail);
    }
}

export function _takeNekoIdleThoughtBubblePop(button?: any) {
    const pop = button.__nekoIdleThoughtBubblePop;
    button.__nekoIdleThoughtBubblePop = null;
    return pop;
}

export function _clearNekoIdleThoughtBubble(button?: any) {
    if (!button) return;
    _takeNekoIdleThoughtBubblePop(button)?.cancelFade?.();
    if (button.__nekoIdleThoughtBubbleTimer) {
        clearTimeout(button.__nekoIdleThoughtBubbleTimer);
        button.__nekoIdleThoughtBubbleTimer = 0;
    }
    button.__nekoIdleThoughtBubbleTimerToken = (button.__nekoIdleThoughtBubbleTimerToken || 0) + 1;
    button.__nekoIdleThoughtBubbleTier = '';
    button.__nekoIdleThoughtBubbleDebugKey = '';
    button.__nekoIdleThoughtBubbleAudio = null;
    button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS);
    button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS);
    button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS);
    _setNekoIdleThoughtBubbleFocusable(button, false);
}

export function _getNekoIdleAudioRemainingMs(audio?: any) {
    if (!audio) return 0;
    const durationMs = Number(audio.duration) * 1000;
    if (!Number.isFinite(durationMs) || durationMs <= 0) return 0;
    const currentMs = Math.max(0, Number(audio.currentTime) * 1000 || 0);
    return Math.max(0, Math.round(durationMs - currentMs));
}

export function _getNekoIdleThoughtBubbleVisibleMs(bubbleConfig?: any, audio?: any) {
    if (!bubbleConfig || !bubbleConfig.sleeping) {
        return Math.max(0, Number(bubbleConfig && bubbleConfig.visibleMs) || _NEKO_IDLE_THOUGHT_BUBBLE_VISIBLE_MS);
    }
    if (audio) return _getNekoIdleAudioRemainingMs(audio) || _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_FALLBACK_VISIBLE_MS;
    return _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_FALLBACK_VISIBLE_MS;
}

export function _restartNekoIdleThoughtBubbleArt(button?: any, tier?: any) {
    if (!button) {
        return {
            assetUrl: _NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL,
            visibleMs: _NEKO_IDLE_THOUGHT_BUBBLE_VISIBLE_MS,
            sleeping: false
        };
    }
    _takeNekoIdleThoughtBubblePop(button)?.cancelFade?.();
    const bubbleConfig = _pickNekoIdleThoughtBubbleBgAsset(tier);
    button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS);
    button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS);
    _setNekoIdleThoughtBubbleFocusable(button, false);
    button.classList.toggle(_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS, !!bubbleConfig.sleeping);
    // cache-bust 用有界的 1/2 交替：相邻两次 URL 不同足以让浏览器重载、重启 GIF 动画从头播，
    // 同时把唯一 URL 总数钉死在每个 asset 最多 2 个。此前用单调递增 token（…?restart=N，N 永增）
    // 会让每次待机气泡的图都是全新 URL，Chromium 按 URL 缓存解码位图（~2MB/张，mapped 共享内存、
    // 不计入进程私有提交），猫咪待机数日后累积到 10G+ committed —— 「挂机久了已提交内存暴涨」的根因。
    button.__nekoIdleThoughtBubbleRestartToken = ((button.__nekoIdleThoughtBubbleRestartToken || 0) % 2) + 1;
    const bg = button.querySelector('.neko-idle-thought-bubble-bg');
    if (bg) {
        bg.src = _getNekoIdleThoughtBubbleBgAssetUrl(bubbleConfig.assetUrl, button.__nekoIdleThoughtBubbleRestartToken);
    }
    const item = button.querySelector('.neko-idle-thought-bubble-item');
    if (item) {
        const itemAssetUrl = _pickNekoIdleThoughtBubbleItemAssetUrl(button.__nekoIdleThoughtBubbleItemAssetUrl);
        button.__nekoIdleThoughtBubbleItemAssetUrl = itemAssetUrl;
        item.src = _getNekoIdleThoughtBubbleItemAssetUrl(itemAssetUrl);
    }
    try {
        void button.offsetWidth;
    } catch (_: any) {}
    return bubbleConfig;
}

export function _dispatchNekoIdleThoughtBubblePop(button?: any, detail: any = {}) {
    if (!button || typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
    const container = _getNekoIdleReturnContainerFromButton(button);
    window.dispatchEvent(new CustomEvent('neko:thought-bubble-pop', {
        detail: {
            button,
            container,
            tier: _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')),
            previousTier: button.__nekoIdleThoughtBubbleTier || '',
            source: detail.source || 'click',
            originalEvent: detail.originalEvent || null
        }
    }));
}
