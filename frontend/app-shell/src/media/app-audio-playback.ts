/**
 * app-audio-playback.ts — Audio playback, scheduling, lip-sync & speaker volume
 *
 * Extracted from the monolithic app.js.
 * Exposes functions via  window.appAudioPlayback  (mod)  and backward-compatible
 * window.xxx globals where the rest of the code expects them.
 *
 * Dependencies (must be loaded first):
 *   - app-state.js           → window.appState  (S), window.appConst (C), window.appUtils
 *   - ogg-opus-decoder-wrapper.js → resetOggOpusDecoder(), decodeOggOpusChunk()
 */
import type {
    AudioPlayback, DecodedAudio, DecoderIdentity, IncomingAudio, InputId, LegacyManagers, LipSyncSession,
    MouthModel, MuteSync, PlaybackHost, PlayerContext, ScheduledSource, SpeechPlaybackState, StreamHeader,
    TurnId, VolumeChannel, VolumeSpec,
} from './audio-playback-contract';

declare const window: Omit<Window, keyof PlaybackHost> & PlaybackHost;
declare function resetOggOpusDecoder(): Promise<void>;
declare function invalidateOggOpusDecoder(): void;
declare function decodeOggOpusChunk(bytes: Uint8Array, identity: DecoderIdentity): Promise<DecodedAudio | null>;
declare function flushOggOpusDecoder(identity: DecoderIdentity): Promise<DecodedAudio | null>;

type CloseReason = 'completed' | 'error' | 'fallback';
type TurnEvent = Event & { detail?: { turnId?: InputId; source?: string; icebreakerRequestId?: string } };
type VolumeEvent = Event & { detail?: { channel: string; settled?: boolean } };
type FinalizeOptions = { force?: boolean; lipSyncOwner?: object };

interface PlaybackObservation {
    id: string;
    turnId: string;
    socket: WebSocket | null;
    closeReason: CloseReason | null;
}
interface ClosedObservation {
    turnId: string;
    epoch: number;
    reason: CloseReason;
}
interface SettledSpeech {
    speechId: string;
    turnId: string;
    epoch: number;
    completionSource: string | null;
}

export function init(): void {
    'use strict';

    const mod = {} as AudioPlayback;
    const S = window.appState;
    const C = window.appConst;
    let audioReceiveSequence = 0;
    const audioStreamHeaders = new Map<string, StreamHeader>();
    let cancelIncomingAudioReceive: (() => void) | null = null;
    // 正在解码的那一项（出队之后、解码完成之前它不在任何队列里）；只给
    // pendingAudioCountForSpeech 这类只读查询看，播放逻辑不读它
    let processingAudioBlobItem: IncomingAudio | null = null;
    const DEFAULT_SPEAKER_DEVICE_ID = C.DEFAULT_SPEAKER_DEVICE_ID || 'default';
    const SELECTED_SPEAKER_STORAGE_KEY = 'neko_selected_speaker';
    let audioPlayerContextSetupPromise: Promise<string | null> | null = null;
    let speakerTransitionPromise: Promise<unknown> = Promise.resolve();
    let localSpeakerPreferenceRevision = 0;
    // Local guide cancellation outlives a successor speech, but not its socket.
    // Keep only identities, never audio; terminal signals release open producers.
    const locallyInterruptedSpeeches = new WeakMap<WebSocket, Set<string>>();

    function normalizeAssistantPlaybackGain(value: unknown) {
        var gain = Number(value);
        if (!Number.isFinite(gain)) return 1;
        return Math.max(0, Math.min(2, gain));
    }

    function normalizeSpeakerDeviceId(deviceId: unknown) {
        return typeof deviceId === 'string' && deviceId.length > 0
            ? deviceId
            : DEFAULT_SPEAKER_DEVICE_ID;
    }

    function notifySpeakerDeviceChanged(reason: string) {
        window.dispatchEvent(new CustomEvent('neko:speaker-device-changed', {
            detail: {
                selectedDeviceId: normalizeSpeakerDeviceId(S.selectedSpeakerId),
                effectiveDeviceId: normalizeSpeakerDeviceId(S.effectiveSpeakerId),
                selectedDeviceAvailable: S.selectedSpeakerAvailable !== false,
                reason: reason || 'change'
            }
        }));
    }

    function persistSelectedSpeaker(deviceId: string) {
        var normalized = normalizeSpeakerDeviceId(deviceId);
        try {
            if (normalized === DEFAULT_SPEAKER_DEVICE_ID) {
                localStorage.removeItem(SELECTED_SPEAKER_STORAGE_KEY);
            } else {
                localStorage.setItem(SELECTED_SPEAKER_STORAGE_KEY, normalized);
            }
        } catch (error) {
            // Storage can be unavailable in restricted webviews. The current
            // session must keep the successfully routed device even then.
            console.warn('[Audio] 保存播放设备设置失败:', error);
        }
    }

    function getContextEffectiveSpeakerId(context: PlayerContext, fallbackDeviceId: string) {
        if (context && typeof context.sinkId === 'string') {
            return normalizeSpeakerDeviceId(context.sinkId);
        }
        return normalizeSpeakerDeviceId(fallbackDeviceId);
    }

    async function applySpeakerDeviceToContext(context: PlayerContext, deviceId: string) {
        if (!context) return false;
        var normalized = normalizeSpeakerDeviceId(deviceId);
        if (typeof context.setSinkId !== 'function') {
            if (normalized === DEFAULT_SPEAKER_DEVICE_ID) return false;
            var unsupportedError = new Error('Audio output device selection is not supported');
            unsupportedError.name = 'NotSupportedError';
            throw unsupportedError;
        }
        if (
            context.sinkId === normalized
            || (
                normalized === DEFAULT_SPEAKER_DEVICE_ID
                && context.sinkId === ''
            )
        ) return true;
        await context.setSinkId(normalized);
        return true;
    }

    function enqueueSpeakerTransition<T>(operation: () => Promise<T>) {
        var task = speakerTransitionPromise.catch(function () {
            // A failed transition must not poison later selections or recovery.
        }).then(operation);
        speakerTransitionPromise = task.catch(function () {
            // Keep exactly one bounded tail promise; callers still receive the
            // current task's result or error.
        });
        return task;
    }

    async function fallbackToDefaultSpeaker(context: PlayerContext, error: unknown, reason: string, defaultAlreadyFailed?: boolean) {
        console.warn('[Audio] 播放设备不可用，回退到系统默认播放设备:', error);
        if (normalizeSpeakerDeviceId(S.selectedSpeakerId) !== DEFAULT_SPEAKER_DEVICE_ID) {
            S.selectedSpeakerAvailable = false;
        }
        var fallbackError = defaultAlreadyFailed ? error : null;
        if (!fallbackError) {
            try {
                await applySpeakerDeviceToContext(context, DEFAULT_SPEAKER_DEVICE_ID);
            } catch (applyError) {
                fallbackError = applyError;
            }
        }
        if (fallbackError) {
            console.warn('[Audio] 应用系统默认播放设备失败:', fallbackError);
            S.effectiveSpeakerId = getContextEffectiveSpeakerId(
                context,
                S.effectiveSpeakerId
            );
            notifySpeakerDeviceChanged((reason || 'fallback') + '-failed');
            return S.effectiveSpeakerId;
        }
        S.effectiveSpeakerId = DEFAULT_SPEAKER_DEVICE_ID;
        // Keep selectedSpeakerId and its localStorage entry intact. A temporary
        // device outage must not erase the user's preferred output.
        notifySpeakerDeviceChanged(reason || 'fallback');
        return DEFAULT_SPEAKER_DEVICE_ID;
    }

    async function ensureAudioPlayerContext() {
        if (S.audioPlayerContext) {
            if (audioPlayerContextSetupPromise) {
                await audioPlayerContextSetupPromise;
            }
            await speakerTransitionPromise;
            return S.audioPlayerContext;
        }

        var AudioContextConstructor = window.AudioContext || window.webkitAudioContext;
        var context = new AudioContextConstructor();
        S.audioPlayerContext = context;
        if (typeof window.syncAudioGlobals === 'function') {
            window.syncAudioGlobals();
        }

        var preferredDeviceId = normalizeSpeakerDeviceId(S.selectedSpeakerId);
        var initialDeviceId = S.selectedSpeakerAvailable === false
            ? DEFAULT_SPEAKER_DEVICE_ID
            : preferredDeviceId;
        var setupPromise = enqueueSpeakerTransition(async function () {
            if (S.audioPlayerContext !== context) return null;
            try {
                await applySpeakerDeviceToContext(context, initialDeviceId);
                S.effectiveSpeakerId = initialDeviceId;
                return initialDeviceId;
            } catch (error) {
                return fallbackToDefaultSpeaker(
                    context,
                    error,
                    'context-fallback',
                    initialDeviceId === DEFAULT_SPEAKER_DEVICE_ID
                );
            }
        }).finally(function () {
            if (audioPlayerContextSetupPromise === setupPromise) {
                audioPlayerContextSetupPromise = null;
            }
        });
        audioPlayerContextSetupPromise = setupPromise;
        await setupPromise;
        return S.audioPlayerContext;
    }

    async function selectSpeakerDevice(deviceId: string) {
        var normalized = normalizeSpeakerDeviceId(deviceId);
        if (audioPlayerContextSetupPromise) {
            await audioPlayerContextSetupPromise;
        }
        return enqueueSpeakerTransition(async function () {
            var previousDeviceId = normalizeSpeakerDeviceId(S.selectedSpeakerId);
            var previousDeviceAvailable = S.selectedSpeakerAvailable;
            var previousEffectiveDeviceId = normalizeSpeakerDeviceId(S.effectiveSpeakerId);
            S.selectedSpeakerId = normalized;
            S.selectedSpeakerAvailable = true;

            try {
                if (S.audioPlayerContext) {
                    await applySpeakerDeviceToContext(S.audioPlayerContext, normalized);
                    S.effectiveSpeakerId = normalized;
                } else if (normalized !== DEFAULT_SPEAKER_DEVICE_ID) {
                    var AudioContextConstructor = window.AudioContext || window.webkitAudioContext;
                    if (
                        !AudioContextConstructor
                        || !AudioContextConstructor.prototype
                        || typeof AudioContextConstructor.prototype.setSinkId !== 'function'
                    ) {
                        var unsupportedError = new Error('Audio output device selection is not supported');
                        unsupportedError.name = 'NotSupportedError';
                        throw unsupportedError;
                    }
                }

                persistSelectedSpeaker(normalized);
                localSpeakerPreferenceRevision += 1;
                notifySpeakerDeviceChanged('selection');
                return true;
            } catch (error) {
                S.selectedSpeakerId = previousDeviceId;
                S.selectedSpeakerAvailable = previousDeviceAvailable;
                if (S.audioPlayerContext) {
                    try {
                        await applySpeakerDeviceToContext(
                            S.audioPlayerContext,
                            previousEffectiveDeviceId
                        );
                        S.effectiveSpeakerId = previousEffectiveDeviceId;
                    } catch (restoreError) {
                        S.effectiveSpeakerId = getContextEffectiveSpeakerId(
                            S.audioPlayerContext,
                            S.effectiveSpeakerId
                        );
                        console.warn('[Audio] 恢复原播放设备失败:', restoreError);
                    }
                }
                notifySpeakerDeviceChanged('selection-failed');
                throw error;
            }
        });
    }

    async function loadSelectedSpeaker() {
        var saved = null;
        try {
            saved = localStorage.getItem(SELECTED_SPEAKER_STORAGE_KEY);
        } catch (error) {
            console.warn('[Audio] 读取播放设备设置失败，使用系统默认播放设备:', error);
        }
        var savedDeviceId = normalizeSpeakerDeviceId(saved);
        if (audioPlayerContextSetupPromise) {
            await audioPlayerContextSetupPromise;
        }
        return enqueueSpeakerTransition(async function () {
            S.selectedSpeakerId = savedDeviceId;
            S.selectedSpeakerAvailable = savedDeviceId === DEFAULT_SPEAKER_DEVICE_ID
                ? true
                : null;
            if (!S.audioPlayerContext) return S.selectedSpeakerId;
            try {
                await applySpeakerDeviceToContext(
                    S.audioPlayerContext,
                    savedDeviceId
                );
                S.effectiveSpeakerId = savedDeviceId;
                S.selectedSpeakerAvailable = true;
            } catch (error) {
                await fallbackToDefaultSpeaker(
                    S.audioPlayerContext,
                    error,
                    'load-fallback',
                    savedDeviceId === DEFAULT_SPEAKER_DEVICE_ID
                );
            }
            return S.selectedSpeakerId;
        });
    }

    async function reconcileSelectedSpeakerDevices(devices: MediaDeviceInfo[]) {
        if (S.audioPlayerContext && audioPlayerContextSetupPromise) {
            await audioPlayerContextSetupPromise;
        }
        var outputDevices = Array.isArray(devices)
            ? devices.filter(function (device) { return device && device.kind === 'audiooutput'; })
            : [];
        return enqueueSpeakerTransition(async function () {
            var preferredDeviceId = normalizeSpeakerDeviceId(S.selectedSpeakerId);
            var preferredAvailable = preferredDeviceId === DEFAULT_SPEAKER_DEVICE_ID
                || outputDevices.some(function (device) {
                    return device.deviceId === preferredDeviceId;
                });
            S.selectedSpeakerAvailable = preferredAvailable;
            var targetDeviceId = preferredAvailable
                ? preferredDeviceId
                : DEFAULT_SPEAKER_DEVICE_ID;

            if (!S.audioPlayerContext) {
                S.effectiveSpeakerId = DEFAULT_SPEAKER_DEVICE_ID;
                notifySpeakerDeviceChanged(
                    preferredAvailable ? 'devices-checked' : 'device-missing'
                );
                return preferredAvailable;
            }

            var currentSinkId = getContextEffectiveSpeakerId(
                S.audioPlayerContext,
                S.effectiveSpeakerId
            );
            if (
                targetDeviceId === normalizeSpeakerDeviceId(S.effectiveSpeakerId)
                && targetDeviceId === currentSinkId
            ) {
                // devicechange still re-enumerates and verifies existence. Avoid a
                // redundant setSinkId only after that verification succeeds.
                notifySpeakerDeviceChanged('devices-checked');
                return preferredAvailable;
            }

            try {
                await applySpeakerDeviceToContext(S.audioPlayerContext, targetDeviceId);
                S.effectiveSpeakerId = targetDeviceId;
                notifySpeakerDeviceChanged(
                    preferredAvailable ? 'device-restored' : 'device-missing'
                );
            } catch (error) {
                await fallbackToDefaultSpeaker(
                    S.audioPlayerContext,
                    error,
                    preferredAvailable ? 'device-restore-fallback' : 'device-missing',
                    targetDeviceId === DEFAULT_SPEAKER_DEVICE_ID
                );
                return false;
            }
            return preferredAvailable;
        });
    }

    window.addEventListener('storage', function (event) {
        if (event.key !== SELECTED_SPEAKER_STORAGE_KEY) return;
        var eventDeviceId = normalizeSpeakerDeviceId(event.newValue);
        var localRevisionAtArrival = localSpeakerPreferenceRevision;
        Promise.resolve(audioPlayerContextSetupPromise).then(function () {
            return enqueueSpeakerTransition(async function () {
                // A local selection that completed after this event arrived is
                // authoritative for this window. It will not receive a storage
                // event for its own write, so an older queued event must not
                // route back over it.
                if (localRevisionAtArrival !== localSpeakerPreferenceRevision) {
                    return;
                }
                var deviceId = eventDeviceId;
                try {
                    // Storage events may be delivered after newer writes. Read
                    // the value at transaction time instead of trusting the
                    // event snapshot captured before queued routes completed.
                    deviceId = normalizeSpeakerDeviceId(
                        localStorage.getItem(SELECTED_SPEAKER_STORAGE_KEY)
                    );
                } catch (error) {
                    console.warn('[Audio] 读取跨窗口播放设备设置失败:', error);
                }
                S.selectedSpeakerId = deviceId;
                S.selectedSpeakerAvailable = deviceId === DEFAULT_SPEAKER_DEVICE_ID
                    ? true
                    : null;
                if (S.audioPlayerContext) {
                    try {
                        await applySpeakerDeviceToContext(S.audioPlayerContext, deviceId);
                        S.effectiveSpeakerId = deviceId;
                        S.selectedSpeakerAvailable = true;
                        notifySpeakerDeviceChanged('storage');
                    } catch (error) {
                        await fallbackToDefaultSpeaker(
                            S.audioPlayerContext,
                            error,
                            'storage-fallback',
                            deviceId === DEFAULT_SPEAKER_DEVICE_ID
                        );
                    }
                } else {
                    notifySpeakerDeviceChanged('storage');
                }
            });
        }).catch(function (error) {
            console.warn('[Audio] 同步播放设备设置失败:', error);
        });
    });

    function normalizeAssistantTurnId(turnId: InputId) {
        if (turnId === undefined || turnId === null || turnId === '') {
            return null;
        }
        return String(turnId);
    }

    const ASSISTANT_TURN_COMPLETION_FALLBACK_MS = 700;
    const ASSISTANT_AUDIO_HEADER_STALL_MS = 1800;
    // 最后兜底：如果 turn-end 包压根没到（server 漏发 / packet 掉），
    // maybeFinalizeAssistantSpeech 永远 skip_completion_mismatch，
    // S.isPlaying / S.assistantSpeechActiveTurnId 没人清，proactive gate
    // 和 mic focus gate 都会卡死。此处守门：所有音频队列空了且 flag
    // 还粘着，30s 后强制 cancel 收尾。比 ASSISTANT_TURN_COMPLETION_FALLBACK_MS
    // 长一个数量级——前者覆盖正常 race，后者覆盖 server 漏包。
    const STUCK_SPEAKING_FALLBACK_MS = 30000;
    // 权威 audio_done 迟迟不来时的有界放弃时长。必须是独立计时器，不能复用
    // scheduleAssistantTurnCompletionFallback：后者 fire 前有 hasAssistantSpeechActivity
    // 守卫，会把"speech 仍 active 但已 drained、正在等 audio_done"误判成还在说话
    // 而跳过收尾。默认沿用短等待，有独立收尾预算的音频流以音频头为准。
    const ASSISTANT_AUDIO_STREAM_CLOSE_GIVEUP_MS = 700;
    let _assistantTurnCompletionFallbackTimer = 0;
    let _assistantTurnCompletionFallbackTurnId: string | null = null;
    let _audioStreamCloseGiveUpTimer = 0;
    let _audioStreamCloseGiveUpTurnId: string | null = null;
    let _pendingAudioMetaStallTimer = 0;
    let _stuckSpeakingFallbackTimer = 0;
    const SPEECH_PLAYBACK_STATE_KEY = 'neko_speech_playback_state';
    const SPEECH_PLAYBACK_CHANNEL_NAME = 'neko_speech_playback_channel';
    const SPEECH_PLAYBACK_STATE_HEARTBEAT_MS = 200;
    let _speechPlaybackChannel: BroadcastChannel | false | null = null;
    let _speechPlaybackStateHeartbeatTimer: ReturnType<typeof setTimeout> | 0 = 0;
    let _speechMouthBins: Uint8Array<ArrayBuffer> | null = null;
    let _speechMouthWave: Uint8Array<ArrayBuffer> | null = null;

    function captureSpeechMouthFrame(state: SpeechPlaybackState) {
        // Sample the existing speech analyser, never the microphone or game
        // BGM. Reuse the 200ms bridge heartbeat and at most 512 scratch bytes.
        const analyser = S.globalAnalyser;
        if (!state.active || !state.correlationId || state.audioContextState !== 'running'
            || state.remainingSeconds <= 0.05 || !S.scheduledSources.length
            || state.audioContextTime < state.playbackStartAudioTime || !analyser) {
            _speechMouthBins = null;
            _speechMouthWave = null;
            return null;
        }
        const count = Math.min(256, Number(analyser.frequencyBinCount));
        const rate = Number(analyser.context?.sampleRate || S.audioPlayerContext?.sampleRate);
        if (!Number.isInteger(count) || count < 16 || (count & (count - 1)) !== 0
            || !Number.isFinite(rate) || rate <= 0) return null;
        try {
            if (_speechMouthBins?.length !== count) _speechMouthBins = new Uint8Array(count);
            if (!_speechMouthWave) _speechMouthWave = new Uint8Array(256);
            analyser.getByteFrequencyData(_speechMouthBins);
            analyser.getByteTimeDomainData(_speechMouthWave);
            let sum = 0;
            for (const byte of _speechMouthWave) sum += ((byte - 128) / 128) ** 2;
            return {
                bins: Array.from(_speechMouthBins),
                // Only low-frequency bins are sent; preserve their actual Hz
                // spacing when the receiving renderer reads this snapshot.
                sampleRate: rate * count / analyser.frequencyBinCount,
                rms: Math.min(1, Math.sqrt(sum / _speechMouthWave.length)),
            };
        } catch (_) { return null; }
    }

    function getSpeechPlaybackChannel() {
        if (_speechPlaybackChannel !== null) {
            return _speechPlaybackChannel;
        }
        _speechPlaybackChannel = false;
        try {
            if (typeof BroadcastChannel !== 'undefined') {
                _speechPlaybackChannel = new BroadcastChannel(SPEECH_PLAYBACK_CHANNEL_NAME);
            }
        } catch (err) {
            _speechPlaybackChannel = false;
            if (window.DEBUG_AUDIO) {
                console.warn('[Audio] playback BroadcastChannel init failed:', err);
            }
        }
        return _speechPlaybackChannel || null;
    }

    function clearSpeechPlaybackStateHeartbeat() {
        if (_speechPlaybackStateHeartbeatTimer) {
            clearTimeout(_speechPlaybackStateHeartbeatTimer);
            _speechPlaybackStateHeartbeatTimer = 0;
        }
    }

    function scheduleSpeechPlaybackStateHeartbeat() {
        if (_speechPlaybackStateHeartbeatTimer) {
            return;
        }
        _speechPlaybackStateHeartbeatTimer = setTimeout(function () {
            _speechPlaybackStateHeartbeatTimer = 0;
            publishSpeechPlaybackState('heartbeat');
        }, SPEECH_PLAYBACK_STATE_HEARTBEAT_MS);
    }

    function publishSpeechPlaybackState(reason: string, patch?: Partial<SpeechPlaybackState>) {
        var audioTime = S.audioPlayerContext ? S.audioPlayerContext.currentTime : 0;
        var scheduledEnd = patch && typeof patch.scheduledEndAudioTime === 'number' && Number.isFinite(patch.scheduledEndAudioTime)
            ? patch.scheduledEndAudioTime
            : (S.nextChunkTime || 0);
        var remaining = Math.max(0, scheduledEnd - audioTime);
        var pendingAudioWork = (
            S.pendingAudioChunkMetaQueue.length > 0 ||
            S.incomingAudioBlobQueue.length > 0 ||
            !!S.pendingDecoderReset ||
            !!S.decoderResetPromise ||
            !!S.isProcessingIncomingAudioBlob
        );
        var state: SpeechPlaybackState = Object.assign({
            type: 'speech_playback_state',
            active: remaining > 0.05 || S.scheduledSources.length > 0 || S.audioBufferQueue.length > 0 || pendingAudioWork,
            ended: false,
            speechId: S.currentPlayingSpeechId || null,
            correlationId: S.currentPlayingSpeechCorrelationId || '',
            turnId: S.assistantSpeechActiveTurnId || S.assistantTurnId || null,
            playbackTurnId: S.assistantSpeechPlaybackTurnId || null,
            playbackStartAudioTime: Number.isFinite(S.assistantSpeechPlaybackStartAudioTime) ? S.assistantSpeechPlaybackStartAudioTime : 0,
            playbackEndAudioTime: Number.isFinite(S.assistantSpeechPlaybackEndAudioTime) ? S.assistantSpeechPlaybackEndAudioTime : 0,
            scheduledEndAudioTime: scheduledEnd,
            audioContextTime: audioTime,
            audioContextState: S.audioPlayerContext ? S.audioPlayerContext.state : '',
            remainingSeconds: remaining,
            updatedAt: Date.now(),
            reason: reason || 'update',
            source: 'audio_playback'
        }, patch || {});

        if (!state.active) {
            state.remainingSeconds = 0;
        }
        state.mouthFrame = captureSpeechMouthFrame(state);

        window.NekoSpeechPlaybackState = state;
        try {
            localStorage.setItem(SPEECH_PLAYBACK_STATE_KEY, JSON.stringify(state));
        } catch (_) { /* noop */ }

        var channel = getSpeechPlaybackChannel();
        if (channel) {
            try { channel.postMessage(state); } catch (_) { /* noop */ }
        }

        if (state.active) {
            scheduleSpeechPlaybackStateHeartbeat();
        } else {
            clearSpeechPlaybackStateHeartbeat();
        }
        try {
            window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
                detail: state
            }));
        } catch (_) { /* noop */ }
        return state;
    }

    function audioTraceEnabled() {
        return window.NEKO_DEBUG_BUBBLE_LIFECYCLE === true;
    }

    function logAudioLifecycle(label: string, extra?: object) {
        if (!audioTraceEnabled()) {
            return;
        }
        console.log('[AudioTrace]', label, Object.assign({
            assistantTurnId: S.assistantTurnId,
            pendingTurnServerId: S.assistantPendingTurnServerId,
            assistantTurnCompletedId: S.assistantTurnCompletedId,
            assistantTurnCompletionSource: S.assistantTurnCompletionSource,
            assistantSpeechActiveTurnId: S.assistantSpeechActiveTurnId,
            assistantSpeechStartedTurnId: S.assistantSpeechStartedTurnId,
            currentPlayingSpeechId: S.currentPlayingSpeechId,
            scheduledSources: S.scheduledSources.length,
            audioBufferQueue: S.audioBufferQueue.length,
            pendingAudioMetaQueue: S.pendingAudioChunkMetaQueue.length,
            incomingAudioBlobQueue: S.incomingAudioBlobQueue.length,
            isPlaying: S.isPlaying
        }, extra || {}));
    }

    function emitAssistantSpeechLifecycleEvent(eventName: string, detail: object) {
        window.dispatchEvent(new CustomEvent(eventName, {
            detail: Object.assign({
                timestamp: Date.now()
            }, detail || {})
        }));
    }

    // Report REAL audio playback boundaries to the backend so the proactive
    // inject gate keys off actual playback (queue drained) rather than the
    // realtime API's response.done (generation finished while audio is still
    // buffered/playing). Rides the same ws as every other action, including
    // the Electron chat.html WSProxy/IPC bridge → Pet real ws. readyState
    // may be undefined on a proxy socket — send anyway (try/catch guards).
    // These IDs describe this page's observed playback attempts only. They do
    // not replace the server turn ID or claim a reply association.
    function newPlaybackObservationId() {
        try {
            if (window.crypto && typeof window.crypto.randomUUID === 'function') {
                return window.crypto.randomUUID();
            }
        } catch (_) { /* Fall back when the browser denies secure randomness. */ }
        return Date.now().toString(36) + '-' + Math.random().toString(36).slice(2) + '-' + Math.random().toString(36).slice(2);
    }
    const playbackPresenterId = newPlaybackObservationId();
    let playbackObservation: PlaybackObservation | null = null;
    let playbackClosedObservation: ClosedObservation | null = null;
    let fallbackSettledSpeech: SettledSpeech | null = null;

    function sendVoicePlaybackSignal(action: 'voice_play_start' | 'voice_play_end', turnId: TurnId, stopReason?: string) {
        try {
            var sock = S.socket;
            if (sock && typeof sock.send === 'function' &&
                (sock.readyState === 1 || typeof sock.readyState === 'undefined')) {
                sock.send(JSON.stringify({
                    action: action,
                    turnId: turnId || null,
                    source: 'audio_playback',
                    presenterId: playbackPresenterId,
                    ...(playbackObservation && playbackObservation.turnId === turnId && playbackObservation.socket === sock
                        ? { presentationId: playbackObservation.id } : {}),
                    ...(stopReason ? { stopReason: stopReason } : {})
                }));
            }
        } catch (_) { /* noop — best-effort signal */ }
    }

    var AVATAR_LEGACY_MANAGER_KEYS: Record<string, keyof LegacyManagers> = {
        live2d: 'live2dManager',
        vrm: 'vrmManager',
        mmd: 'mmdManager',
        pngtuber: 'pngtuberManager'
    };

    function getAvatarHost() {
        return window.AvatarRuntimeHost || null;
    }

    function getAvatarAdapter(kind: string) {
        var host = getAvatarHost();
        if (!host || typeof host.getAdapter !== 'function') return null;
        return host.getAdapter(kind) || null;
    }

    function getAvatarManager(kind: string) {
        var normalized = String(kind || '').trim().toLowerCase();
        var adapter = getAvatarAdapter(normalized);
        if (adapter && typeof adapter.getManager === 'function') {
            var manager = adapter.getManager();
            if (manager) return manager;
        }
        var legacyKey = AVATAR_LEGACY_MANAGER_KEYS[normalized];
        return legacyKey ? (window[legacyKey] || null) : null;
    }

    function resolveLipSyncRuntime(kind: string) {
        var host = getAvatarHost();
        if (host && typeof host.forActive === 'function') {
            var activeManager = host.forActive(function (adapter, mgr) {
                if (!adapter || adapter.kind !== kind) return null;
                return mgr || (typeof adapter.getManager === 'function' ? adapter.getManager() : null);
            });
            if (activeManager) return activeManager;
        }
        return getAvatarManager(kind);
    }

    function getActiveAvatarModelType() {
        // 优先按当前可见容器判断，避免 Live2D 全局引用残留时抢走 VRM/MMD 的口型同步。
        var vrmContainer = document.getElementById('vrm-container');
        if (vrmContainer && vrmContainer.style.display !== 'none' && !vrmContainer.classList.contains('hidden')) {
            return 'vrm';
        }

        var mmdContainer = document.getElementById('mmd-container');
        if (mmdContainer && mmdContainer.style.display !== 'none' && !mmdContainer.classList.contains('hidden')) {
            return 'mmd';
        }

        var pngtuberContainer = document.getElementById('pngtuber-container');
        if (pngtuberContainer && pngtuberContainer.style.display !== 'none' && !pngtuberContainer.classList.contains('hidden')) {
            return 'pngtuber';
        }

        var live2dContainer = document.getElementById('live2d-container');
        if (live2dContainer && live2dContainer.style.display !== 'none'
            && !live2dContainer.classList.contains('hidden')
            && !live2dContainer.classList.contains('minimized')) {
            return 'live2d';
        }

        var host = getAvatarHost();
        var hostKind = host && typeof host.getActiveKind === 'function' ? host.getActiveKind() : null;
        if (hostKind === 'vrm' || hostKind === 'mmd' || hostKind === 'pngtuber') {
            return hostKind;
        }

        var cfg = window.lanlan_config || {};
        var modelType = String(cfg.model_type || '').toLowerCase();
        if (modelType === 'pngtuber') {
            return 'pngtuber';
        }
        if (modelType === 'live3d') {
            var subType = String(cfg.live3d_sub_type || '').toLowerCase();
            if (subType === 'vrm' || subType === 'mmd') {
                return subType;
            }
        }
        if (modelType === 'vrm' || modelType === 'mmd') {
            return modelType;
        }
        return hostKind || 'live2d';
    }

    function clearPendingAudioMetaStallTimer() {
        if (_pendingAudioMetaStallTimer) {
            clearTimeout(_pendingAudioMetaStallTimer);
            _pendingAudioMetaStallTimer = 0;
        }
    }

    function pruneStalledPendingAudioMetaQueue(nowMs: number) {
        var currentTimeMs = Number.isFinite(nowMs) ? nowMs : Date.now();
        if (!Array.isArray(S.pendingAudioChunkMetaQueue) || S.pendingAudioChunkMetaQueue.length === 0) {
            return [];
        }

        var retained: typeof S.pendingAudioChunkMetaQueue = [];
        var removed: typeof S.pendingAudioChunkMetaQueue = [];
        S.pendingAudioChunkMetaQueue.forEach(function (item) {
            if (!item) {
                return;
            }

            if (item.shouldSkip) {
                removed.push(item);
                return;
            }

            if (item.epoch !== S.incomingAudioEpoch ||
                !Number.isFinite(item.receivedAt)) {
                retained.push(item);
                return;
            }

            if (currentTimeMs - item.receivedAt >= ASSISTANT_AUDIO_HEADER_STALL_MS) {
                removed.push(item);
                return;
            }

            retained.push(item);
        });

        if (removed.length === 0) {
            return removed;
        }

        S.pendingAudioChunkMetaQueue = retained;
        if (removed.some(function (item) { return item && item.speechId && item.speechId === S.currentPlayingSpeechId; }) &&
            S.scheduledSources.length === 0 &&
            S.audioBufferQueue.length === 0 &&
            S.incomingAudioBlobQueue.length === 0 &&
            !S.assistantSpeechActiveTurnId) {
            S.currentPlayingSpeechId = null;
            S.currentPlayingSpeechCorrelationId = '';
        }

        logAudioLifecycle('pruneStalledPendingAudioMetaQueue:removed', {
            removedCount: removed.length,
            stallMs: ASSISTANT_AUDIO_HEADER_STALL_MS,
            turnIds: removed.map(function (item) { return item && item.turnId ? String(item.turnId) : null; }),
            speechIds: removed.map(function (item) { return item && item.speechId ? String(item.speechId) : null; })
        });
        return removed;
    }

    function schedulePendingAudioMetaStallCheck() {
        clearPendingAudioMetaStallTimer();

        var nextDueAt = 0;
        S.pendingAudioChunkMetaQueue.forEach(function (item) {
            if (!item ||
                item.shouldSkip ||
                item.epoch !== S.incomingAudioEpoch ||
                !Number.isFinite(item.receivedAt)) {
                return;
            }

            var dueAt = item.receivedAt + ASSISTANT_AUDIO_HEADER_STALL_MS;
            if (!nextDueAt || dueAt < nextDueAt) {
                nextDueAt = dueAt;
            }
        });

        if (!nextDueAt) {
            return;
        }

        _pendingAudioMetaStallTimer = window.setTimeout(function () {
            _pendingAudioMetaStallTimer = 0;
            var removed = pruneStalledPendingAudioMetaQueue(Date.now());
            if (removed.length > 0) {
                var candidateTurnId = null;
                removed.some(function (item) {
                    candidateTurnId = resolveAssistantAudioTurnId(item && item.turnId, item && item.speechId);
                    return !!candidateTurnId;
                });
                if (candidateTurnId) {
                    maybeFinalizeAssistantSpeech(candidateTurnId);
                } else {
                    maybeFinalizeAssistantSpeech();
                }
            }
            schedulePendingAudioMetaStallCheck();
        }, Math.max(0, nextDueAt - Date.now()));
    }

    function dispatchAssistantSpeechStart(turnId: InputId) {
        var normalizedTurnId = normalizeAssistantTurnId(turnId);
        // 新 chunk 入队 = 真实音频活动，无论是不是同一 turn 都要撤掉 stuck watchdog。
        // 否则 choppy stream 里：第一段播完 arm 表 → 第二段到来仍是同一 turn 早 return →
        // 表不撤 → 30s 到点时如果刚好在第 N 段间隙 → 误 fire cancel。
        if (normalizedTurnId) {
            clearStuckSpeakingFallback();
            // 新一阵音频到了 = 上一次"队列空了"不是流结束。撤掉正在跑的
            // give-up，等这阵放完时再重新排，否则它会在播放中途强制收尾。
            clearAudioStreamCloseGiveUp();
        }
        if (!normalizedTurnId || S.assistantSpeechActiveTurnId === normalizedTurnId) {
            return;
        }
        S.assistantSpeechActiveTurnId = normalizedTurnId;
        S.assistantSpeechStartedTurnId = normalizedTurnId;
        clearAssistantTurnCompletionFallback();
        logAudioLifecycle('dispatchAssistantSpeechStart', {
            turnId: normalizedTurnId
        });
        emitAssistantSpeechLifecycleEvent('neko-assistant-speech-start', {
            turnId: normalizedTurnId,
            source: 'audio_playback'
        });
        playbackObservation = {
            id: newPlaybackObservationId(), turnId: normalizedTurnId, socket: S.socket,
            closeReason: playbackClosedObservation && playbackClosedObservation.turnId === normalizedTurnId &&
                playbackClosedObservation.epoch === S.incomingAudioEpoch ? playbackClosedObservation.reason : null
        };
        sendVoicePlaybackSignal('voice_play_start', normalizedTurnId);
    }

    function dispatchAssistantSpeechEnd(turnId: InputId) {
        var normalizedTurnId = normalizeAssistantTurnId(turnId);
        if (!normalizedTurnId || S.assistantSpeechActiveTurnId !== normalizedTurnId) {
            logAudioLifecycle('dispatchAssistantSpeechEnd:skip', {
                turnId: normalizedTurnId
            });
            return;
        }
        S.assistantSpeechActiveTurnId = null;
        if (S.assistantSpeechPlaybackTurnId === normalizedTurnId) {
            S.assistantSpeechPlaybackTurnId = null;
            S.assistantSpeechPlaybackStartAudioTime = 0;
            S.assistantSpeechPlaybackEndAudioTime = 0;
        }
        clearStuckSpeakingFallback();
        logAudioLifecycle('dispatchAssistantSpeechEnd', {
            turnId: normalizedTurnId
        });
        emitAssistantSpeechLifecycleEvent('neko-assistant-speech-end', {
            turnId: normalizedTurnId,
            source: 'audio_playback'
        });
        // 放空一次只报 active: false，分不出是两阵音频之间的空档还是真说完了；
        // 真说完了在这里补报一次，聊天条和头边的字据此收尾。
        publishSpeechPlaybackState('speech_end', {
            active: false,
            ended: true,
            turnId: normalizedTurnId,
            playbackTurnId: normalizedTurnId,
            scheduledEndAudioTime: S.audioPlayerContext ? S.audioPlayerContext.currentTime : 0
        });
        var reason = playbackObservation && playbackObservation.turnId === normalizedTurnId
            ? (playbackObservation.closeReason || 'unknown') : 'unknown';
        sendVoicePlaybackSignal('voice_play_end', normalizedTurnId, reason);
        if (playbackObservation && playbackObservation.turnId === normalizedTurnId) playbackObservation = null;
    }

    function resolveAssistantSpeechCancelTurnId() {
        pruneStalledPendingAudioMetaQueue(Date.now());
        schedulePendingAudioMetaStallCheck();
        var normalizedTurnId = normalizeAssistantTurnId(S.assistantSpeechActiveTurnId);
        if (normalizedTurnId) {
            return normalizedTurnId;
        }

        var scheduledTurnId = null;
        S.scheduledSources.some(function (source) {
            scheduledTurnId = normalizeAssistantTurnId(source && source._nekoAssistantTurnId);
            return !!scheduledTurnId;
        });
        if (scheduledTurnId) {
            return scheduledTurnId;
        }

        var queuedTurnId = null;
        S.audioBufferQueue.some(function (item) {
            queuedTurnId = resolveAssistantAudioTurnId(item && item.turnId, item && item.speechId);
            return !!queuedTurnId;
        });
        if (queuedTurnId) {
            return queuedTurnId;
        }

        var pendingMetaTurnId = null;
        S.pendingAudioChunkMetaQueue.some(function (item) {
            if (!item || item.shouldSkip) {
                return false;
            }
            pendingMetaTurnId = resolveAssistantAudioTurnId(item.turnId, item.speechId);
            return !!pendingMetaTurnId;
        });
        if (pendingMetaTurnId) {
            return pendingMetaTurnId;
        }

        var incomingBlobTurnId = null;
        S.incomingAudioBlobQueue.some(function (item) {
            if (!item || item.shouldSkip) {
                return false;
            }
            incomingBlobTurnId = resolveAssistantAudioTurnId(item.turnId, item.speechId);
            return !!incomingBlobTurnId;
        });
        return incomingBlobTurnId;
    }

    function dispatchAssistantSpeechCancel(source: string, icebreakerRequestId?: string) {
        var normalizedTurnId = resolveAssistantSpeechCancelTurnId();
        if (!normalizedTurnId) {
            logAudioLifecycle('dispatchAssistantSpeechCancel:skip', {
                source: source || 'audio_playback'
            });
            return;
        }
        S.assistantSpeechActiveTurnId = null;
        S.assistantSpeechPlaybackTurnId = null;
        S.assistantSpeechPlaybackStartAudioTime = 0;
        S.assistantSpeechPlaybackEndAudioTime = 0;
        clearStuckSpeakingFallback();
        logAudioLifecycle('dispatchAssistantSpeechCancel', {
            turnId: normalizedTurnId,
            source: source || 'audio_playback'
        });
        emitAssistantSpeechLifecycleEvent('neko-assistant-speech-cancel', {
            turnId: normalizedTurnId,
            source: source || 'audio_playback',
            ...(icebreakerRequestId ? { icebreakerRequestId } : {})
        });
        // Cancel/interruption also means audio playback has stopped → open
        // the proactive gate (same as a natural end).
        sendVoicePlaybackSignal('voice_play_end', normalizedTurnId,
            source === 'stuck_speaking_fallback' ? 'fallback' : 'canceled');
        if (playbackObservation && playbackObservation.turnId === normalizedTurnId) playbackObservation = null;
    }

    function clearAssistantTurnCompletionFallback() {
        if (_assistantTurnCompletionFallbackTimer) {
            clearTimeout(_assistantTurnCompletionFallbackTimer);
            _assistantTurnCompletionFallbackTimer = 0;
        }
        _assistantTurnCompletionFallbackTurnId = null;
    }

    function clearStuckSpeakingFallback() {
        if (_stuckSpeakingFallbackTimer) {
            clearTimeout(_stuckSpeakingFallbackTimer);
            _stuckSpeakingFallbackTimer = 0;
        }
    }

    function clearAudioStreamCloseGiveUp() {
        if (_audioStreamCloseGiveUpTimer) {
            clearTimeout(_audioStreamCloseGiveUpTimer);
            _audioStreamCloseGiveUpTimer = 0;
        }
        _audioStreamCloseGiveUpTurnId = null;
    }

    // 把"本轮音频流已关闭"的记录连同 speech_id 映射一起清掉。挂在
    // clearAssistantTurnCompletion 上，于是 turn-start / speech-cancel /
    // clearAudioQueue / 正常收尾 四条路径都会走到。
    function resetAssistantAudioStreamClose() {
        clearAudioStreamCloseGiveUp();
        audioStreamHeaders.clear();
        playbackClosedObservation = null;
        S.assistantAudioStreamClosedTurnId = null;
        S.assistantAudioStreamClosedEpoch = -1;
        S.assistantAudioTurnBySpeechId = {};
    }

    function isAssistantAudioStreamClosed(turnId: InputId) {
        var normalizedTurnId = normalizeAssistantTurnId(turnId);
        if (!normalizedTurnId) {
            return false;
        }
        // 打断会推 epoch。此后才到达的 audio_done 属于上一世代，作废——
        // 否则它会去收尾一个已经被取消的轮（#1566 的镜像 bug）。
        if (S.assistantAudioStreamClosedEpoch !== S.incomingAudioEpoch) {
            return false;
        }
        return normalizeAssistantTurnId(S.assistantAudioStreamClosedTurnId) === normalizedTurnId;
    }

    // A story /speak request has no mirrored text turn. Its HTTP response
    // authenticates the speech id, but only a real WS header opens the stream.
    // Both transports may win, including audio_done before the HTTP response.
    const STORY_SPEECH = 'icebreaker_speech';
    interface StorySpeech {
        signal: AbortSignal;
        requestId?: string;
        socket: WebSocket | null;
        character: string | undefined;
        confirmed?: string;
        header?: string;
        release(): void;
    }
    let storySpeech: StorySpeech | null = null;

    function currentStorySpeech() {
        const pending = storySpeech;
        if (pending && (pending.signal.aborted || pending.socket !== S.socket || pending.character !== S.lanlan_name
            || S.isSwitchingCatgirl || S.assistantTurnId || S.assistantPendingTurnServerId
            || (pending.header && (S.currentPlayingSpeechId !== pending.header || !hasAssistantAudioHeader(pending.header))))) {
            pending.release();
            return null;
        }
        return pending;
    }

    function bindStorySpeech() {
        // HTTP can win the race against this request's own user_activity.
        // Only evaluate turn ownership once the actual WS header has arrived.
        if (!storySpeech?.header || !storySpeech.confirmed) return;
        const pending = currentStorySpeech();
        const sid = pending?.confirmed;
        if (!pending || !sid || !pending.header) return;
        const header = audioStreamHeaders.get(sid);
        if (pending.header !== sid || header?.speechId !== sid || header.epoch !== S.incomingAudioEpoch
            || S.currentPlayingSpeechId !== sid || isAssistantSpeechInterrupted(sid)
            || resolveAssistantAudioTurnId(null, sid) !== sid) {
            pending.release();
            return;
        }
        S.assistantTurnCompletedId = sid;
        S.assistantTurnCompletionSource = STORY_SPEECH;
        maybeFinalizeAssistantSpeech(sid);
    }

    function expectIcebreakerSpeech(signal: AbortSignal, requestId?: string) {
        storySpeech?.release();
        const pending: StorySpeech = {
            signal, requestId, socket: S.socket, character: S.lanlan_name,
            release() {
                if (storySpeech !== pending) return;
                storySpeech = null;
                signal.removeEventListener('abort', pending.release);
                // A rejected or aborted HTTP request can leave an accepted
                // header behind. Retire only this speech's fallback mapping.
                const sid = pending.header;
                if (sid && audioStreamHeaders.get(sid)?.speechId === sid) {
                    audioStreamHeaders.delete(sid);
                    if (S.assistantAudioTurnBySpeechId[sid] === sid) delete S.assistantAudioTurnBySpeechId[sid];
                    if (S.assistantAudioStreamClosedTurnId === sid) {
                        S.assistantAudioStreamClosedTurnId = null;
                        S.assistantAudioStreamClosedEpoch = -1;
                    }
                    if (playbackClosedObservation?.turnId === sid) playbackClosedObservation = null;
                }
                if (pending.header && S.assistantTurnCompletedId === pending.header
                    && S.assistantTurnCompletionSource === STORY_SPEECH) {
                    S.assistantTurnCompletedId = null;
                    S.assistantTurnCompletionSource = null;
                }
            }
        };
        if (!signal.aborted) {
            storySpeech = pending;
            signal.addEventListener('abort', pending.release, { once: true });
        }
        return (speechId: string | null) => {
            if (storySpeech !== pending || pending.confirmed) return;
            if (typeof speechId !== 'string' || !speechId.trim()) return pending.release();
            pending.confirmed = speechId;
            bindStorySpeech();
        };
    }

    // audio_done 按 speech_id 对账，所以在音频头到达时记下当时解析出的 turnId。
    function rememberAssistantAudioSpeechTurn(speechId: InputId, turnId: InputId, audioDoneTimeoutMs?: number) {
        var sid = normalizeAssistantTurnId(speechId);
        var normalizedTurnId = normalizeAssistantTurnId(turnId);
        const pending = currentStorySpeech();
        if (pending && sid) {
            if ((pending.header && pending.header !== sid) || (pending.confirmed && pending.confirmed !== sid)
                || (normalizedTurnId && normalizedTurnId !== pending.header) || isAssistantSpeechInterrupted(sid)) {
                pending.release();
            } else if (!normalizedTurnId && resolveAssistantAudioTurnId(null, sid) === sid) {
                pending.header = normalizedTurnId = sid;
            }
        }
        if (!sid || !normalizedTurnId) {
            return;
        }
        if (!S.assistantAudioTurnBySpeechId || typeof S.assistantAudioTurnBySpeechId !== 'object') {
            S.assistantAudioTurnBySpeechId = {};
        }
        audioReceiveSequence += 1;
        S.assistantAudioTurnBySpeechId[sid] = normalizedTurnId;
        audioStreamHeaders.set(normalizedTurnId, {
            speechId: sid, epoch: S.incomingAudioEpoch, sequence: audioReceiveSequence,
            audioDoneTimeoutMs: audioDoneTimeoutMs
        });

        // If the timeout already settled this speech, restore its text-end
        // marker so late audio can settle when it drains.
        if (fallbackSettledSpeech && fallbackSettledSpeech.speechId === sid &&
            fallbackSettledSpeech.turnId === normalizedTurnId &&
            fallbackSettledSpeech.epoch === S.incomingAudioEpoch) {
            S.assistantTurnCompletedId = normalizedTurnId;
            S.assistantTurnCompletionSource = fallbackSettledSpeech.completionSource;
            S.assistantTurnSettledId = null;
            fallbackSettledSpeech = null;
        }

        // 宣告关闭之后又收到本轮的音频头 = 那条 audio_done 已经过期。
        // 音频头和 audio_done 走同一条 ws、严格按序，所以这是"后端说完了却
        // 又发来音频"的确凿证据，不是猜测。omni 原生通路会遇到：它的
        // response.audio.done 是 per-response 的，而一轮里可能有第二个带音频
        // 的 response（工具调用后的续答）。作废后重新等下一条 audio_done，
        // 等不到就走 give-up。
        if (isAssistantAudioStreamClosed(normalizedTurnId)) {
            playbackClosedObservation = null;
            if (playbackObservation && playbackObservation.turnId === normalizedTurnId) {
                playbackObservation.closeReason = null;
            }
            logAudioLifecycle('rememberAssistantAudioSpeechTurn:reopen_after_close', {
                speechId: sid,
                turnId: normalizedTurnId
            });
            S.assistantAudioStreamClosedTurnId = null;
            S.assistantAudioStreamClosedEpoch = -1;
        }
        if (pending?.header === sid) bindStorySpeech();
    }

    function hasAssistantAudioHeader(turnId: InputId) {
        const id = normalizeAssistantTurnId(turnId);
        var header = id && audioStreamHeaders.get(id);
        return !!header && header.epoch === S.incomingAudioEpoch;
    }

    // 后端权威信号：该 speech_id 的音频流已关闭，之后不会再有属于它的 chunk。
    function noteAssistantAudioStreamClosed(speechId: InputId) {
        var sid = normalizeAssistantTurnId(speechId);
        var interrupted = S.socket && locallyInterruptedSpeeches.get(S.socket);
        if (sid && S.socket && interrupted && interrupted.delete(sid)) {
            if (interrupted.size === 0) locallyInterruptedSpeeches.delete(S.socket);
            // A cancelled producer's completion belongs to no current playback.
            return false;
        }
        var mapped = (sid && S.assistantAudioTurnBySpeechId)
            ? S.assistantAudioTurnBySpeechId[sid]
            : null;
        var turnId = normalizeAssistantTurnId(mapped);
        if (!turnId) {
            // 没见过这个 sid 的音频头 = 本机从没播过它的音频，这条信号跟当前
            // 正在放的那一轮毫无关系。回落到"当前轮"会把别人的结束信号安到
            // 正在说话的轮头上，重造一次提前收尾——后端确实存在零音频也发信号
            // 的轮（整轮 TTS 文本被标点过滤成空）。宁可忽略走 give-up。
            logAudioLifecycle('noteAssistantAudioStreamClosed:skip_unknown_speech', {
                speechId: sid
            });
            return false;
        }

        enqueueAssistantAudioStreamClose(sid, turnId, false);
        return true;
    }

    function enqueueAssistantAudioStreamClose(speechId: TurnId, turnId: string, force: boolean) {
        const header = audioStreamHeaders.get(turnId);
        if (header && header.epoch !== S.incomingAudioEpoch) return;
        S.incomingAudioBlobQueue.push({
            kind: 'audio_done', speechId: speechId, turnId: turnId,
            epoch: S.incomingAudioEpoch, receiveSequence: header ? header.sequence : null,
            force: force
        });
        if (!S.isProcessingIncomingAudioBlob) void processIncomingAudioBlobQueue();
    }
    // 等 audio_done 的有界放弃。刻意不加 hasAssistantSpeechActivity 守卫：
    // 这里要兜的就是"speech 还挂着 active、队列已空、只差信号"这个状态。
    function scheduleAudioStreamCloseGiveUp(turnId: InputId) {
        var normalizedTurnId = normalizeAssistantTurnId(turnId);
        if (!normalizedTurnId) {
            return;
        }
        if (_audioStreamCloseGiveUpTimer && _audioStreamCloseGiveUpTurnId === normalizedTurnId) {
            return;
        }
        clearAudioStreamCloseGiveUp();
        clearStuckSpeakingFallback();

        _audioStreamCloseGiveUpTurnId = normalizedTurnId;
        const announcedTimeout = audioStreamHeaders.get(normalizedTurnId)?.audioDoneTimeoutMs;
        const delayMs = typeof announcedTimeout === 'number' && Number.isFinite(announcedTimeout) && announcedTimeout > ASSISTANT_AUDIO_STREAM_CLOSE_GIVEUP_MS
            ? announcedTimeout : ASSISTANT_AUDIO_STREAM_CLOSE_GIVEUP_MS;
        logAudioLifecycle('audioStreamCloseGiveUp:armed', {
            turnId: normalizedTurnId,
            delayMs: delayMs
        });
        _audioStreamCloseGiveUpTimer = window.setTimeout(function () {
            var pendingTurnId = _audioStreamCloseGiveUpTurnId;
            _audioStreamCloseGiveUpTimer = 0;
            _audioStreamCloseGiveUpTurnId = null;

            if (!pendingTurnId || S.assistantTurnCompletedId !== pendingTurnId) {
                logAudioLifecycle('audioStreamCloseGiveUp:skip_completion_mismatch', {
                    turnId: pendingTurnId || normalizedTurnId
                });
                return;
            }
            logAudioLifecycle('audioStreamCloseGiveUp:fire', {
                turnId: pendingTurnId
            });
            // The deadline only substitutes for the missing close signal.
            // Deliver the decoder tail through the receive queue before the
            // usual source/onended gate can settle this turn.
            if (!isAssistantTurnPlaybackDrained(pendingTurnId)) return;
            const header = audioStreamHeaders.get(pendingTurnId);
            enqueueAssistantAudioStreamClose(header ? header.speechId : null, pendingTurnId, true);
        }, delayMs);
    }

    // 4 个队列 + 3 个 in-flight async flag，覆盖所有"音频还在路上"的状态。
    // - 4 queue 对齐 isAssistantTurnPlaybackDrained（少查 pendingAudioChunkMetaQueue
    //   会在 header 到了 blob 还没到的窗口里误判空）
    // - 3 async flag 对齐 publishSpeechPlaybackState:86-92 的 pendingAudioWork：
    //   processIncomingAudioBlobQueue 会先 shift 出 blob 再 await handleAudioBlob，
    //   shift 之后 incomingAudioBlobQueue.length 是 0 但解码还在跑；decoder reset
    //   同理是个 Promise 在 flight。这些都属于"未真正 idle"，arm watchdog 就是误伤。
    // filter shouldSkip 是因为上游可能 mark 跳过项。
    function _hasPendingAudioWork() {
        var pendingMeta = S.pendingAudioChunkMetaQueue.some(function (item) {
            return item && !item.shouldSkip;
        });
        return (
            S.scheduledSources.length > 0 ||
            S.audioBufferQueue.length > 0 ||
            pendingMeta ||
            S.incomingAudioBlobQueue.length > 0 ||
            !!S.pendingDecoderReset ||
            !!S.decoderResetPromise ||
            !!S.isProcessingIncomingAudioBlob
        );
    }

    // 兜底：所有音频队列空了且 isPlaying / assistantSpeechActiveTurnId 还粘着
    // → STUCK_SPEAKING_FALLBACK_MS 后强制走 cancel 路径收尾。
    // 触发点是 source.onended（最后一段音频刚播完，maybeFinalizeAssistantSpeech
    // 因为没收到 turn-end 而 skip 的那一刻），fire 时再 re-check 一次，
    // 期间如果新音频进来或正常 finalize 走完，会被 clearStuckSpeakingFallback 撤掉。
    function maybeArmStuckSpeakingFallback() {
        if (_stuckSpeakingFallbackTimer || _audioStreamCloseGiveUpTimer) return;
        var flagsSet = !!(S.isPlaying || S.assistantSpeechActiveTurnId);
        if (_hasPendingAudioWork() || !flagsSet) return;

        logAudioLifecycle('stuckSpeakingFallback:armed', {
            isPlaying: S.isPlaying,
            assistantSpeechActiveTurnId: S.assistantSpeechActiveTurnId,
            assistantTurnId: S.assistantTurnId,
            assistantTurnCompletedId: S.assistantTurnCompletedId,
            delayMs: STUCK_SPEAKING_FALLBACK_MS
        });

        _stuckSpeakingFallbackTimer = window.setTimeout(function () {
            _stuckSpeakingFallbackTimer = 0;
            var hasPending = _hasPendingAudioWork();
            var flagsStillSet = !!(S.isPlaying || S.assistantSpeechActiveTurnId);
            if (hasPending || !flagsStillSet) {
                logAudioLifecycle('stuckSpeakingFallback:skip_resolved', {
                    hasPendingAudioWork: hasPending,
                    flagsStillSet: flagsStillSet
                });
                return;
            }
            var snapshot = {
                isPlaying: S.isPlaying,
                assistantSpeechActiveTurnId: S.assistantSpeechActiveTurnId,
                assistantTurnId: S.assistantTurnId,
                assistantTurnCompletedId: S.assistantTurnCompletedId,
                assistantTurnStartedAt: S.assistantTurnStartedAt,
                scheduledSources: S.scheduledSources.length,
                audioBufferQueue: S.audioBufferQueue.length,
                pendingAudioChunkMetaQueue: S.pendingAudioChunkMetaQueue.length,
                incomingAudioBlobQueue: S.incomingAudioBlobQueue.length,
                pendingDecoderReset: !!S.pendingDecoderReset,
                decoderResetPromise: !!S.decoderResetPromise,
                isProcessingIncomingAudioBlob: !!S.isProcessingIncomingAudioBlob
            };
            console.warn('[Audio] sticky speaking flag detected, force-resetting via cancel after ' +
                STUCK_SPEAKING_FALLBACK_MS + 'ms with empty queues', snapshot);
            logAudioLifecycle('stuckSpeakingFallback:fire', snapshot);
            // 走 cancel 通道：dispatchAssistantSpeechCancel 会清 assistantSpeechActiveTurnId
            // 并 dispatch neko-assistant-speech-cancel，下方 handler 会清 isPlaying。
            try { dispatchAssistantSpeechCancel('stuck_speaking_fallback'); } catch (_) { /* noop */ }
            // 双保险：上面任一步没把 isPlaying 抹掉就强清。
            if (S.isPlaying) {
                S.isPlaying = false;
            }
            if (S.assistantSpeechActiveTurnId) {
                S.assistantSpeechActiveTurnId = null;
            }
            clearActiveAudioSpeechGeneration();
        }, STUCK_SPEAKING_FALLBACK_MS);
    }

    function clearActiveAudioSpeechGeneration(expectedSpeechId?: InputId) {
        if (!S.activeAudioSpeechGenerationId) return;
        if (expectedSpeechId && S.activeAudioSpeechGenerationId !== expectedSpeechId) return;
        S.activeAudioSpeechGenerationId = null;
        try { window.dispatchEvent(new CustomEvent('neko-sticker-turn-state')); } catch (_) { /* noop */ }
    }

    function clearAssistantTurnCompletion() {
        clearAssistantTurnCompletionFallback();
        resetAssistantAudioStreamClose();
        fallbackSettledSpeech = null;
        S.assistantTurnCompletedId = null;
        S.assistantTurnCompletionSource = null;
        S.assistantSpeechStartedTurnId = null;
        // settled 标记随完成状态一起清：turn-start / speech-cancel / clearAudioQueue
        // 都经由本函数，等于把 settledId 接进完整的 turn 生命周期收尾。
        // maybeFinalizeAssistantSpeech 在调用本函数之后再设 settledId（见那里），
        // 所以"干净收尾"路径的 settledId 不会被这里误清。
        S.assistantTurnSettledId = null;
    }

    function scheduleAssistantTurnCompletionFallback(turnId: InputId, source?: string) {
        var normalizedTurnId = normalizeAssistantTurnId(turnId);
        clearAssistantTurnCompletionFallback();
        if (!normalizedTurnId) {
            return;
        }

        _assistantTurnCompletionFallbackTurnId = normalizedTurnId;
        logAudioLifecycle('scheduleAssistantTurnCompletionFallback:scheduled', {
            turnId: normalizedTurnId,
            source: source || null,
            delayMs: ASSISTANT_TURN_COMPLETION_FALLBACK_MS
        });
        _assistantTurnCompletionFallbackTimer = window.setTimeout(function () {
            var fallbackTurnId = _assistantTurnCompletionFallbackTurnId;
            _assistantTurnCompletionFallbackTimer = 0;
            _assistantTurnCompletionFallbackTurnId = null;

            if (!fallbackTurnId || S.assistantTurnCompletedId !== fallbackTurnId) {
                logAudioLifecycle('scheduleAssistantTurnCompletionFallback:skip_completion_mismatch', {
                    turnId: fallbackTurnId || normalizedTurnId
                });
                return;
            }
            if (hasAssistantSpeechActivity(fallbackTurnId)) {
                logAudioLifecycle('scheduleAssistantTurnCompletionFallback:skip_activity_resumed', {
                    turnId: fallbackTurnId
                });
                return;
            }

            logAudioLifecycle('scheduleAssistantTurnCompletionFallback:fire', {
                turnId: fallbackTurnId
            });
            maybeFinalizeAssistantSpeech(fallbackTurnId);
        }, ASSISTANT_TURN_COMPLETION_FALLBACK_MS);
    }

    function resolveAssistantAudioTurnId(turnId: InputId, speechId?: InputId) {
        return normalizeAssistantTurnId(
            turnId ||
            S.assistantTurnId ||
            S.assistantPendingTurnServerId ||
            S.assistantTurnCompletedId ||
            S.assistantSpeechActiveTurnId ||
            speechId
        );
    }

    function isAssistantTurnPlaybackDrained(turnId: InputId) {
        pruneStalledPendingAudioMetaQueue(Date.now());
        schedulePendingAudioMetaStallCheck();
        var normalizedTurnId = normalizeAssistantTurnId(turnId);
        if (!normalizedTurnId) {
            return false;
        }

        // 四个队列之外还有一段真空洞：processIncomingAudioBlobQueue 先 shift 出队
        // 再 await 解码，那期间 chunk 不在任何队列里，只有 processingAudioBlobTurnId
        // 证明它属于本轮。不查 pendingDecoderReset —— 它是打断时 latch 的意图标记，
        // 会一直粘到下一条音频 header 才清，拿它当"音频在路上"会把纯文本轮判成
        // 永不 drained（settledId 不置位 → 切语音干等 15s 的老毛病复发）。
        // decoderResetPromise 的等待发生在同一个循环内，已被本标志覆盖。
        if (S.isProcessingIncomingAudioBlob &&
            normalizeAssistantTurnId(S.processingAudioBlobTurnId) === normalizedTurnId) {
            return false;
        }

        var hasScheduledSource = S.scheduledSources.some(function (source) {
            return normalizeAssistantTurnId(source && source._nekoAssistantTurnId) === normalizedTurnId;
        });
        if (hasScheduledSource) {
            return false;
        }

        var hasQueuedBuffer = S.audioBufferQueue.some(function (item) {
            return resolveAssistantAudioTurnId(item && item.turnId, item && item.speechId) === normalizedTurnId;
        });
        if (hasQueuedBuffer) {
            return false;
        }

        var hasPendingMeta = S.pendingAudioChunkMetaQueue.some(function (item) {
            return item &&
                !item.shouldSkip &&
                item.epoch === S.incomingAudioEpoch &&
                resolveAssistantAudioTurnId(item.turnId, item.speechId) === normalizedTurnId;
        });
        if (hasPendingMeta) {
            return false;
        }

        return !S.incomingAudioBlobQueue.some(function (item) {
            return item &&
                !item.shouldSkip &&
                item.epoch === S.incomingAudioEpoch &&
                resolveAssistantAudioTurnId(item.turnId, item.speechId) === normalizedTurnId;
        });
    }

    function hasAssistantSpeechActivity(turnId: InputId) {
        var normalizedTurnId = normalizeAssistantTurnId(turnId);
        if (!normalizedTurnId) {
            return false;
        }

        if (normalizeAssistantTurnId(S.assistantSpeechActiveTurnId) === normalizedTurnId) {
            return true;
        }

        return !isAssistantTurnPlaybackDrained(normalizedTurnId);
    }

    function stopActiveLipSync() {
        // 清理创建时的 Live2D owner，不依赖已可能切换的当前模型类型。
        if (_live2dLipSyncSession) {
            stopLipSync(_live2dLipSyncSession.model, _live2dLipSyncSession.owner);
            return;
        }
        var activeModelType = getActiveAvatarModelType();
        var activeManager = activeModelType !== 'live2d' ? resolveLipSyncRuntime(activeModelType) : null;
        if (activeModelType === 'vrm' && activeManager && activeManager.currentModel && activeManager.animation) {
            if (typeof activeManager.animation.stopLipSync === 'function') {
                activeManager.animation.stopLipSync();
            }
            S.lipSyncActive = false;
        } else if (activeModelType === 'mmd' && activeManager && activeManager.currentModel && activeManager.animationModule) {
            if (typeof activeManager.animationModule.stopLipSync === 'function') {
                activeManager.animationModule.stopLipSync();
                console.log('[Audio] MMD 口型同步已停止');
            }
            S.lipSyncActive = false;
        } else if (activeModelType === 'pngtuber' && activeManager) {
            if (typeof activeManager.stopLipSync === 'function') {
                activeManager.stopLipSync();
            }
            S.lipSyncActive = false;
        } else if (window.LanLan1 && window.LanLan1.live2dModel) {
            stopLipSync(window.LanLan1.live2dModel);
        } else {
            S.lipSyncActive = false;
        }
    }

    function maybeFinalizeAssistantSpeech(turnId?: InputId, options?: FinalizeOptions) {
        var force = !!(options && options.force);
        var normalizedTurnId = normalizeAssistantTurnId(
            turnId || S.assistantSpeechActiveTurnId || S.assistantTurnCompletedId
        );
        if ((options && options.lipSyncOwner !== undefined &&
            ((_live2dLipSyncSession && _live2dLipSyncSession.owner !== options.lipSyncOwner) ||
             (S.assistantSpeechActiveTurnId && S.assistantSpeechActiveTurnId !== normalizedTurnId))) ||
            (_live2dLipSyncSession && _live2dLipSyncSession.turnId &&
             _live2dLipSyncSession.turnId !== normalizedTurnId)) {
            return false;
        }
        logAudioLifecycle('maybeFinalizeAssistantSpeech:enter', {
            requestedTurnId: normalizedTurnId,
            force: force
        });
        if (!normalizedTurnId || S.assistantTurnCompletedId !== normalizedTurnId) {
            logAudioLifecycle('maybeFinalizeAssistantSpeech:skip_completion_mismatch', {
                requestedTurnId: normalizedTurnId
            });
            return false;
        }
        if (S.assistantTurnCompletionSource === STORY_SPEECH) {
            // Ordinary speech can time out an absent audio_done after a gap.
            // A story has its own abort deadline and needs a real close.
            const pending = currentStorySpeech();
            if (pending?.header !== normalizedTurnId || S.currentPlayingSpeechId !== normalizedTurnId
                || !isAssistantAudioStreamClosed(normalizedTurnId)) return false;
        }
        if (!isAssistantTurnPlaybackDrained(normalizedTurnId)) {
            logAudioLifecycle('maybeFinalizeAssistantSpeech:skip_not_drained', {
                requestedTurnId: normalizedTurnId
            });
            return false;
        }
        // 队列空了只说明"此刻手里没有音频"。本轮真的放过音频时，这既可能是
        // 阵间空档也可能是流结束，两者在前端完全同构 —— 凭它收尾就是 #1566：
        // 口型停一下又重启、emotion/字幕早触发、后来的尾音成了孤儿（completedId
        // 已被清，没人再收尾）→ isPlaying 卡到 30s 看门狗。等后端的 audio_done，
        // 或等 give-up 计时器到点（force）。
        if (!force &&
            (normalizeAssistantTurnId(S.assistantSpeechStartedTurnId) === normalizedTurnId ||
                hasAssistantAudioHeader(normalizedTurnId)) &&
            !isAssistantAudioStreamClosed(normalizedTurnId)) {
            scheduleAudioStreamCloseGiveUp(normalizedTurnId);
            logAudioLifecycle('maybeFinalizeAssistantSpeech:await_audio_done', {
                requestedTurnId: normalizedTurnId
            });
            return false;
        }

        stopActiveLipSync();
        S.isPlaying = false;
        dispatchAssistantSpeechEnd(normalizedTurnId);
        var completionSource = S.assistantTurnCompletionSource;
        if (completionSource === STORY_SPEECH) storySpeech?.release();
        const header = audioStreamHeaders.get(normalizedTurnId);
        const timedOut = isAssistantAudioStreamClosed(normalizedTurnId) &&
            playbackClosedObservation?.reason === 'fallback';
        clearAssistantTurnCompletion();
        if (timedOut && header) {
            fallbackSettledSpeech = {
                speechId: header.speechId, turnId: normalizedTurnId, epoch: header.epoch,
                completionSource: completionSource
            };
        }
        // 这一轮已干净收尾。clearAssistantTurnCompletion 刚把 completedId 清成 null，
        // 但 assistantTurnId 仍指向本轮（要等下条用户消息才清），若不标记 settled，
        // isAssistantTextResponseInFlight 会一直把"已说完的轮"误判成在路上 → 切语音
        // 干等 15s。这里在清空之后再标 settled，记下"turnId 这轮已收尾"。
        S.assistantTurnSettledId = normalizedTurnId;
        if (header && header.speechId) {
            clearActiveAudioSpeechGeneration(header.speechId);
        }
        logAudioLifecycle('maybeFinalizeAssistantSpeech:completed', {
            requestedTurnId: normalizedTurnId,
            completionSource: completionSource
        });

        if (completionSource !== 'turn_end_agent_callback' && S.isRecording && S.proactiveChatEnabled) {
            if (typeof window.scheduleProactiveChat === 'function') {
                console.log('[ProactiveChat] AI 音频播放完成，重新调度计时器');
                window.scheduleProactiveChat();
            }
        }
        return true;
    }

    let _assistantSpeechLifecycleEventsBound = false;

    function bindAssistantSpeechLifecycleEvents() {
        if (_assistantSpeechLifecycleEventsBound) {
            return;
        }
        _assistantSpeechLifecycleEventsBound = true;

        window.addEventListener('pagehide', function () {
            storySpeech?.release();
            if (_live2dLipSyncSession) {
                stopLipSync(_live2dLipSyncSession.model, _live2dLipSyncSession.owner);
            }
        });

        window.addEventListener('neko-assistant-turn-start', function () {
            storySpeech?.release();
            clearAssistantTurnCompletion();
            logAudioLifecycle('event:turn-start');
        });

        window.addEventListener('neko-assistant-turn-end', function (event: TurnEvent) {
            var turnId = normalizeAssistantTurnId(event.detail && event.detail.turnId);
            var source = event.detail && event.detail.source;
            var speechStartedForTurn = normalizeAssistantTurnId(S.assistantSpeechStartedTurnId) === turnId;
            logAudioLifecycle('event:turn-end', {
                turnId: turnId,
                source: source,
                speechStartedForTurn: speechStartedForTurn
            });
            if (!turnId) {
                return;
            }
            storySpeech?.release();
            // Some flows only emit the agent callback turn-end before audio drains.
            S.assistantTurnCompletedId = turnId;
            S.assistantTurnCompletionSource = source || null;
            if (!hasAssistantSpeechActivity(turnId)) {
                // A short Opus stream can keep all PCM until flush. An accepted
                // header still owns audio, even before the first playable buffer.
                if (hasAssistantAudioHeader(turnId)) {
                    maybeFinalizeAssistantSpeech(turnId);
                    return;
                }
                if (!speechStartedForTurn) {
                    clearAssistantTurnCompletionFallback();
                    logAudioLifecycle('event:turn-end:await_late_speech_start', {
                        turnId: turnId,
                        source: source
                    });
                    return;
                }
                logAudioLifecycle('event:turn-end:defer_finalize_until_speech', {
                    turnId: turnId,
                    source: source
                });
                scheduleAssistantTurnCompletionFallback(turnId, source);
                return;
            }
            maybeFinalizeAssistantSpeech(turnId);
        });

        window.addEventListener('neko-assistant-speech-cancel', function (event: TurnEvent) {
            // The request's own handoff clears old audio before its first
            // header. A subsequent interruption cancels this request as well.
            const pending = storySpeech;
            if (pending && (pending.header || !pending.requestId ||
                event.detail?.icebreakerRequestId !== pending.requestId)) pending.release();
            const cancelledTurnId = normalizeAssistantTurnId(event.detail && event.detail.turnId);
            if (_live2dLipSyncSession && _live2dLipSyncSession.turnId && cancelledTurnId &&
                _live2dLipSyncSession.turnId !== cancelledTurnId) return;
            const cancelHeader = cancelledTurnId ? audioStreamHeaders.get(cancelledTurnId) : null;
            if (cancelHeader && cancelHeader.speechId) {
                clearActiveAudioSpeechGeneration(cancelHeader.speechId);
            } else if (!cancelledTurnId) {
                clearActiveAudioSpeechGeneration();
            }
            clearAssistantTurnCompletion();
            clearStuckSpeakingFallback();
            // [BUGFIX] 切换猫娘后语音模式 mic 永远 skip=focus 的根因：
            // 原来只清 turn-tracking 标志，S.isPlaying 留在 true。
            // 切换瞬间 emitAssistantSpeechCancel('character_switch') 被调，
            // 但 S.isPlaying 没人重置，mic workletNode.onmessage 里 focus
            // 模式把每一帧音频都 skip 掉，sent 永远是 0。
            // 这里强制重置 isPlaying，并把 turn-bound 的音频状态一起收尾，
            // 和正常 maybeFinalizeAssistantSpeech 的清理对齐。
            if (S.isPlaying) {
                S.isPlaying = false;
            }
            S.audioStartTime = 0;
            publishSpeechPlaybackState('speech_cancel', {
                active: false,
                ended: true,
                speechId: S.currentPlayingSpeechId || null,
                turnId: S.assistantSpeechActiveTurnId || S.assistantTurnId || null,
                scheduledEndAudioTime: S.audioPlayerContext ? S.audioPlayerContext.currentTime : 0,
                remainingSeconds: 0
            });
            try { stopActiveLipSync(); } catch (_e) { /* ignore */ }
        });
    }

    // ======================== Lip-sync smoothing (module-local) ========================
    let _lastMouthOpen = 0;
    let _lipSyncSkipCounter = 0;
    const LIP_SYNC_EVERY_N_FRAMES = 2;

    // ======================== Audio queue management ========================

    function releaseAssistantPlaybackGraph(source: ScheduledSource) {
        if (!source) return;
        try { source.disconnect(); } catch (_) { /* noop */ }
        try { source._nekoPlaybackGainNode?.disconnect(); } catch (_) { /* noop */ }
        try { source._nekoPlaybackLimiterNode?.disconnect(); } catch (_) { /* noop */ }
        source._nekoPlaybackGainNode = null;
        source._nekoPlaybackLimiterNode = null;
    }

    function invalidateIncomingAudioReceives() {
        // Release the sole receive loop even if a Blob/device/reset wait is
        // still pending. Its raw work retains the existing epoch/owner fences.
        if (cancelIncomingAudioReceive) cancelIncomingAudioReceive();
        cancelIncomingAudioReceive = null;
    }

    /**
     * clearAudioQueue — stop all scheduled sources, empty the buffer queue
     * and reset the OGG Opus decoder.
     */
    async function clearAudioQueue() {
        storySpeech?.release();
        // Invalidate in-flight Blob/decode work before synchronous cancellation callbacks.
        S.incomingAudioEpoch += 1;
        invalidateIncomingAudioReceives();
        audioStreamHeaders.clear();
        dispatchAssistantSpeechCancel('clear_audio_queue');
        clearActiveAudioSpeechGeneration();
        clearAssistantTurnCompletion();
        clearPendingAudioMetaStallTimer();
        clearScheduleAudioChunksTimer();
        S.scheduledSources.forEach(function (source) {
            try { source.stop(); } catch (_) { /* noop */ }
            releaseAssistantPlaybackGraph(source);
        });
        stopActiveLipSync();
        S.scheduledSources = [];
        S.audioBufferQueue = [];
        S.pendingAudioChunkMetaQueue = [];
        S.incomingAudioBlobQueue = [];
        S.processingAudioBlobTurnId = null;
        S.isPlaying = false;
        S.audioStartTime = 0;
        S.nextChunkTime = 0;
        publishSpeechPlaybackState('clear_audio_queue', {
            active: false,
            ended: true,
            speechId: null,
            turnId: null,
            scheduledEndAudioTime: S.audioPlayerContext ? S.audioPlayerContext.currentTime : 0,
            remainingSeconds: 0
        });

        await resetOggOpusDecoder();
    }

    /**
     * clearAudioQueueWithoutDecoderReset — same as clearAudioQueue but does NOT
     * synchronously reset/free the decoder. Retire its generation immediately;
     * physical disposal waits for its current owner to finish.
     */
    function clearAudioQueueWithoutDecoderReset(icebreakerRequestId?: string) {
        if (storySpeech && (storySpeech.header || !icebreakerRequestId ||
            icebreakerRequestId !== storySpeech.requestId)) storySpeech.release();
        // Invalidate in-flight Blob/decode work before synchronous cancellation callbacks.
        S.incomingAudioEpoch += 1;
        invalidateIncomingAudioReceives();
        audioStreamHeaders.clear();
        // Retire cached tail/parser state as well as in-flight output. A later
        // speech can arrive without the websocket's user_activity reset latch.
        if (typeof invalidateOggOpusDecoder === 'function') invalidateOggOpusDecoder();
        dispatchAssistantSpeechCancel('clear_audio_queue_without_decoder_reset', icebreakerRequestId);
        clearActiveAudioSpeechGeneration();
        clearAssistantTurnCompletion();
        clearPendingAudioMetaStallTimer();
        clearScheduleAudioChunksTimer();
        S.scheduledSources.forEach(function (source) {
            try { source.stop(); } catch (_) { /* noop */ }
            releaseAssistantPlaybackGraph(source);
        });
        stopActiveLipSync();
        S.scheduledSources = [];
        S.audioBufferQueue = [];
        S.pendingAudioChunkMetaQueue = [];
        S.incomingAudioBlobQueue = [];
        S.processingAudioBlobTurnId = null;
        S.isPlaying = false;
        S.audioStartTime = 0;
        S.nextChunkTime = 0;
        publishSpeechPlaybackState('clear_audio_queue_without_decoder_reset', {
            active: false,
            ended: true,
            speechId: null,
            turnId: null,
            scheduledEndAudioTime: S.audioPlayerContext ? S.audioPlayerContext.currentTime : 0,
            remainingSeconds: 0
        });
        // Physical decoder cleanup is deferred; its cached tail is retired.
    }

    function isAssistantSpeechInterrupted(speechId: string) {
        var interrupted = S.socket && locallyInterruptedSpeeches.get(S.socket);
        return !!speechId && (speechId === S.interruptedSpeechId ||
            !!(interrupted && interrupted.has(speechId)));
    }

    function clearLocalAssistantSpeechInterruptions(socket: WebSocket | null) {
        if (socket) locallyInterruptedSpeeches.delete(socket);
    }

    // A local handoff must retire accepted audio, including its first chunk
    // before playback starts. WebSocket headers reject later chunks by speech;
    // the epoch fences blob reads/decodes that already crossed an await.
    function interruptCurrentAssistantSpeech() {
        if (!S.isPlaying) {
            var turnId = normalizeAssistantTurnId(S.processingAudioBlobTurnId) ||
                resolveAssistantSpeechCancelTurnId();
            if (!turnId || isAssistantTurnPlaybackDrained(turnId)) return false;
        }
        S.interruptedSpeechId = S.currentPlayingSpeechId || null;
        var speechTurnId = S.interruptedSpeechId && S.assistantAudioTurnBySpeechId[S.interruptedSpeechId];
        if (S.socket && S.interruptedSpeechId && !isAssistantAudioStreamClosed(speechTurnId)) {
            var interrupted = locallyInterruptedSpeeches.get(S.socket);
            if (!interrupted) {
                interrupted = new Set();
                locallyInterruptedSpeeches.set(S.socket, interrupted);
            }
            interrupted.add(S.interruptedSpeechId);
        }
        S.pendingDecoderReset = true;
        S.skipNextAudioBlob = false;
        S.incomingAudioEpoch += 1;
        clearAudioQueueWithoutDecoderReset();
        return true;
    }

    // ======================== Global analyser initialisation ========================

    function initializeGlobalAnalyser() {
        if (S.audioPlayerContext) {
            if (S.audioPlayerContext.state === 'suspended') {
                S.audioPlayerContext.resume().catch(function (err) {
                    console.warn('[Audio] resume() failed:', err);
                });
            }
            if (!S.globalAnalyser) {
                try {
                    S.globalAnalyser = S.audioPlayerContext.createAnalyser();
                    S.globalAnalyser.fftSize = 2048;
                    // 频域平滑由这里统一定，不由某个消费者中途改写。
                    //
                    // 这个节点是共享的：Live2D 与 PNGTuber 的口型循环读时域
                    // (getByteTimeDomainData)，五元音共振峰分析器与 MMD 的旧单通道
                    // getLipSyncValue 读频域 (getByteFrequencyData)。按 WebAudio 规范
                    // smoothingTimeConstant 只作用于频域读取，两个时域消费者不受影响。
                    //
                    // 默认值 0.8 对元音判别太钝：实测把它降到 0.5 能让元音切换的响应
                    // 从 4-8 帧回到 2-3 帧（@60fps，约省 42ms），而日语音节本身才
                    // 120-200ms。保留 0.5 而非更激进的值，是仍要压住相邻 bin 间的
                    // 峰值抖动，避免嘴部颤动。
                    S.globalAnalyser.smoothingTimeConstant = 0.5;
                    // Audio graph:
                    //   source -> analyser -> spatialPanner -> spatialDistanceGain -> speakerGain -> destination
                    // spatialPanner / spatialDistanceGain 始终存在；当空间音频关闭时
                    // pan=0 / gain=1 形成 transparent passthrough，避免动态切换图结构。
                    S.spatialPannerNode = S.audioPlayerContext.createStereoPanner();
                    S.spatialPannerNode.pan.value = 0;
                    S.spatialDistanceGainNode = S.audioPlayerContext.createGain();
                    S.spatialDistanceGainNode.gain.value = 1;

                    S.speakerGainNode = S.audioPlayerContext.createGain();
                    S.speakerGainNode.gain.value = voiceChannel.gain();

                    S.globalAnalyser.connect(S.spatialPannerNode);
                    S.spatialPannerNode.connect(S.spatialDistanceGainNode);
                    S.spatialDistanceGainNode.connect(S.speakerGainNode);
                    S.speakerGainNode.connect(S.audioPlayerContext.destination);
                    console.log('[Audio] 全局分析器、空间音频与扬声器增益节点已创建并连接');

                    if (window.appSpatialAudio && typeof window.appSpatialAudio.attach === 'function') {
                        window.appSpatialAudio.attach();
                    }
                } catch (e) {
                    console.error('[Audio] 创建分析器失败:', e);
                    // 任意节点构造失败时，把整条链路上的 ref 全部 null 掉，
                    // 让 scheduleAudioChunks 的 hasAnalyser=!!globalAnalyser 路径
                    // 退化为 source.connect(destination) 直连，避免把音频灌进
                    // 一个未连接到 destination 的 dangling analyser 而静音。
                    S.globalAnalyser = null;
                    S.spatialPannerNode = null;
                    S.spatialDistanceGainNode = null;
                    S.speakerGainNode = null;
                }
            }
            // Always sync global references (even when no new nodes were created)
            window.syncAudioGlobals();

            if (window.DEBUG_AUDIO) {
                console.debug('[Audio] globalAnalyser 状态:', !!S.globalAnalyser);
            }
        } else {
            if (window.DEBUG_AUDIO) {
                console.warn('[Audio] audioPlayerContext 未初始化，无法创建分析器');
            }
        }
    }

    // ======================== Lip-sync ========================

    // 定时器驱动时的取消句柄（rAF 驱动时用 S.animationFrameId）
    let _lipSyncPacedCancel: (() => void) | null = null;
    let _live2dLipSyncSession: LipSyncSession | null = null;

    // 取消已排的口型同步帧：rAF / 定时器两种驱动都覆盖
    function cancelLipSyncFrame() {
        if (S.animationFrameId) {
            cancelAnimationFrame(S.animationFrameId);
            S.animationFrameId = null;
        }
        if (_lipSyncPacedCancel) {
            try { _lipSyncPacedCancel(); } catch (_) {}
            _lipSyncPacedCancel = null;
        }
    }

    // 排下一帧：Electron Pet 里渲染后端切到定时器驱动时，本循环也走定时器（周期同渲染
    // tick），否则这条 rAF 链会单独把 Blink 主帧顶回显示器刷新率。返回是否为定时器驱动。
    function scheduleLipSyncFrame(animate: () => void) {
        const pacing = window.nekoFramePacing;
        if (pacing && typeof pacing.requestPacedFrame === 'function' &&
            typeof pacing.currentTimerTickFps === 'function' && pacing.currentTimerTickFps() != null) {
            S.animationFrameId = null;
            _lipSyncPacedCancel = pacing.requestPacedFrame(animate);
            return true;
        }
        _lipSyncPacedCancel = null;
        S.animationFrameId = requestAnimationFrame(animate);
        return false;
    }

    function startLipSync(model: MouthModel, analyser: AnalyserNode | null, turnId?: InputId) {
        console.log('[LipSync] 开始口型同步', { hasModel: !!model, hasAnalyser: !!analyser });
        if (!analyser || getActiveAvatarModelType() !== 'live2d') return null;
        if (_live2dLipSyncSession) {
            stopLipSync(_live2dLipSyncSession.model, _live2dLipSyncSession.owner);
        }
        cancelLipSyncFrame();
        const owner = {};
        const bridge = window.LanLan1;
        const usesOwnership = !!(bridge && typeof bridge.beginLipSync === 'function');
        if (bridge && typeof bridge.beginLipSync === 'function' && !bridge.beginLipSync(owner)) return null;
        const session = { owner: owner, bridge: bridge, model: model,
            usesOwnership: usesOwnership,
            turnId: normalizeAssistantTurnId(turnId || S.assistantSpeechActiveTurnId || S.assistantTurnId),
            epoch: S.incomingAudioEpoch };
        _live2dLipSyncSession = session;

        _lastMouthOpen = 0;
        _lipSyncSkipCounter = 0;

        const activeAnalyser = analyser;
        var dataArray = new Uint8Array(activeAnalyser.fftSize);

        function animate() {
            if (_live2dLipSyncSession !== session) return;
            if (session.epoch !== S.incomingAudioEpoch || getActiveAvatarModelType() !== 'live2d') {
                stopLipSync(model, owner);
                return;
            }
            const pacedByTimer = scheduleLipSyncFrame(animate);

            // 定时器驱动时周期已经是渲染 tick（≤ 配置帧率），不再隔帧；rAF 驱动才按
            // LIP_SYNC_EVERY_N_FRAMES 隔帧采样
            if (!pacedByTimer && ++_lipSyncSkipCounter < LIP_SYNC_EVERY_N_FRAMES) return;
            _lipSyncSkipCounter = 0;

            try {
                activeAnalyser.getByteTimeDomainData(dataArray);
            } catch (error) {
                stopLipSync(model, owner);
                console.warn('[LipSync] 音频采样失败，释放口型控制:', error);
                return;
            }

            var sum = 0;
            for (var i = 0; i < dataArray.length; i++) {
                var val = (dataArray[i] - 128) / 128;
                sum += val * val;
            }
            var rms = Math.sqrt(sum / dataArray.length);

            var mouthOpen = Math.min(1, rms * 10);
            mouthOpen = _lastMouthOpen * 0.5 + mouthOpen * 0.5;
            _lastMouthOpen = mouthOpen;

            if (bridge && typeof bridge.setMouth === 'function') {
                if (usesOwnership && bridge.setMouth(mouthOpen, owner) === false) {
                    stopLipSync(model, owner);
                } else if (!usesOwnership) {
                    bridge.setMouth(mouthOpen);
                }
            }
        }

        animate();
        return _live2dLipSyncSession === session ? owner : null;
    }

    function stopLipSync(model?: MouthModel, owner?: object) {
        const session = _live2dLipSyncSession;
        if (owner !== undefined && (!session || session.owner !== owner)) return false;
        _live2dLipSyncSession = null;
        console.log('[LipSync] 停止口型同步');
        cancelLipSyncFrame();
        if (session && session.usesOwnership && session.bridge) {
            session.bridge.endLipSync(session.owner);
        } else if (window.LanLan1 && typeof window.LanLan1.setMouth === 'function') {
            window.LanLan1.setMouth(0);
        } else if (model && model.internalModel && model.internalModel.coreModel) {
            // Fallback
            try { model.internalModel.coreModel.setParameterValueById("ParamMouthOpenY", 0); } catch (_) { /* noop */ }
        }
        S.lipSyncActive = false;
        return true;
    }

    // ======================== Audio chunk scheduling ========================

    // 取消调度链待触发的下一拍（中断/清队列路径用，让停链意图显式化）
    function clearScheduleAudioChunksTimer() {
        if (S.scheduleAudioChunksTimer) {
            clearTimeout(S.scheduleAudioChunksTimer);
            S.scheduleAudioChunksTimer = null;
        }
    }

    function scheduleAudioChunks() {
        if (S.scheduleAudioChunksRunning) return;
        S.scheduleAudioChunksRunning = true;
        // 单飞行：外部直接调用时吞掉已排队的下一拍，避免并存多条 25ms 自续链
        // （旧实现的定时器 id 不保存、无条件自续，每次外部触发都会多叠一条永动链）。
        clearScheduleAudioChunksTimer();

        try {
            var scheduleAheadTime = 5;

            initializeGlobalAnalyser();
            // If init still failed, fall back to connecting sources directly to destination
            if (!S.audioPlayerContext) return;
            const hasAnalyser = !!S.globalAnalyser;

            // Pre-schedule all chunks within the lookahead window.
            // 只在有 chunk 可 schedule 时才 clamp nextChunkTime，
            // 避免空转循环中把 nextChunkTime 无谓前推——对于 qwen-tts 等
            // server_commit 模式 provider，服务端在韵律边界有天然的处理间隙
            // （200-300ms），空转 clamp 会把这个间隙转化为用户可感知的停顿。
            while (S.nextChunkTime < S.audioPlayerContext.currentTime + scheduleAheadTime) {
                if (S.audioBufferQueue.length > 0) {
                    // Clamp: 防止 stale nextChunkTime 导致多个 chunk 被 schedule 到过去
                    // （Web Audio 会同时播放过去时刻的 source），只在真正要 schedule 时才修正。
                    if (S.nextChunkTime < S.audioPlayerContext.currentTime) {
                        S.nextChunkTime = S.audioPlayerContext.currentTime;
                    }
                    var item = S.audioBufferQueue.shift();
                    if (!item) break;
                    var nextBuffer = item.buffer;
                    if (window.DEBUG_AUDIO) {
                        console.log('ctx', S.audioPlayerContext.sampleRate,
                            'buf', nextBuffer.sampleRate);
                    }

                    var source: ScheduledSource = S.audioPlayerContext.createBufferSource();
                    source.buffer = nextBuffer;
                    source._nekoAssistantTurnId = resolveAssistantAudioTurnId(item.turnId, item.speechId);
                    var playbackGain = normalizeAssistantPlaybackGain(item.playbackGain);
                    var playbackGainNode = S.audioPlayerContext.createGain();
                    playbackGainNode.gain.value = playbackGain;
                    source._nekoPlaybackGainNode = playbackGainNode;
                    source.connect(playbackGainNode);
                    var playbackTailNode: AudioNode = playbackGainNode;
                    if (playbackGain > 1 && typeof S.audioPlayerContext.createDynamicsCompressor === 'function') {
                        // Boosted game speech gets a per-source peak limiter so 2x gain
                        // remains usable without altering the user's global speaker mix.
                        var limiter = S.audioPlayerContext.createDynamicsCompressor();
                        limiter.threshold.value = -3;
                        limiter.knee.value = 0;
                        limiter.ratio.value = 20;
                        limiter.attack.value = 0.003;
                        limiter.release.value = 0.1;
                        source._nekoPlaybackLimiterNode = limiter;
                        playbackGainNode.connect(limiter);
                        playbackTailNode = limiter;
                    }
                    if (hasAnalyser && S.globalAnalyser) {
                        playbackTailNode.connect(S.globalAnalyser);
                    } else {
                        playbackTailNode.connect(S.audioPlayerContext.destination);
                    }

                    if (source._nekoAssistantTurnId) {
                        dispatchAssistantSpeechStart(source._nekoAssistantTurnId);
                    }

                    var startedLipSyncOwner = null;
                    var activeModelType = hasAnalyser ? getActiveAvatarModelType() : null;
                    if (_live2dLipSyncSession && activeModelType !== 'live2d') {
                        stopLipSync(_live2dLipSyncSession.model, _live2dLipSyncSession.owner);
                    }
                    var lipSyncTurnChanged = _live2dLipSyncSession && _live2dLipSyncSession.turnId &&
                        source._nekoAssistantTurnId && _live2dLipSyncSession.turnId !== source._nekoAssistantTurnId;
                    if (hasAnalyser && S.globalAnalyser && (!S.lipSyncActive || lipSyncTurnChanged)) {
                        var activeLipSyncManager = activeModelType && activeModelType !== 'live2d'
                            ? resolveLipSyncRuntime(activeModelType)
                            : null;
                        if (window.DEBUG_AUDIO) {
                            var debugVrmManager = getAvatarManager('vrm');
                            var debugMmdManager = getAvatarManager('mmd');
                            console.log('[Audio] 尝试启动口型同步:', {
                                activeModelType: activeModelType,
                                hasAvatarController: !!window.LanLan1,
                                hasLive2dModel: !!(window.LanLan1 && window.LanLan1.live2dModel),
                                hasVrmManager: !!debugVrmManager,
                                hasVrmModel: !!(debugVrmManager && debugVrmManager.currentModel),
                                hasMmdManager: !!debugMmdManager,
                                hasMmdCurrentModel: !!(debugMmdManager && debugMmdManager.currentModel),
                                hasMmdAnimationModule: !!(debugMmdManager && debugMmdManager.animationModule),
                                hasAnalyser: hasAnalyser
                            });
                        }
                        if (activeModelType === 'vrm' && activeLipSyncManager && activeLipSyncManager.currentModel && activeLipSyncManager.animation) {
                            if (typeof activeLipSyncManager.animation.startLipSync === 'function') {
                                activeLipSyncManager.animation.startLipSync(S.globalAnalyser);
                                S.lipSyncActive = true;
                            }
                        } else if (activeModelType === 'mmd' && activeLipSyncManager && activeLipSyncManager.currentModel && activeLipSyncManager.animationModule) {
                            if (typeof activeLipSyncManager.animationModule.startLipSync === 'function') {
                                activeLipSyncManager.animationModule.startLipSync(S.globalAnalyser);
                                S.lipSyncActive = true;
                                console.log('[Audio] MMD 口型同步已启动');
                            }
                        } else if (activeModelType === 'pngtuber' && activeLipSyncManager) {
                            if (typeof activeLipSyncManager.startLipSync === 'function') {
                                activeLipSyncManager.startLipSync(S.globalAnalyser);
                                S.lipSyncActive = true;
                                console.log('[Audio] PNGTuber lip sync started');
                            }
                        } else if (window.LanLan1 && window.LanLan1.live2dModel) {
                            startedLipSyncOwner = startLipSync(window.LanLan1.live2dModel, S.globalAnalyser,
                                source._nekoAssistantTurnId);
                            S.lipSyncActive = !!startedLipSyncOwner;
                        } else {
                            if (window.DEBUG_AUDIO) {
                                console.warn('[Audio] 无法启动口型同步：没有可用的模型');
                            }
                        }
                    }

                    var scheduledStartTime = S.nextChunkTime;
                    var scheduledEndTime = scheduledStartTime + nextBuffer.duration;
                    if (source._nekoAssistantTurnId) {
                        if (S.assistantSpeechPlaybackTurnId !== source._nekoAssistantTurnId ||
                            !Number.isFinite(S.assistantSpeechPlaybackStartAudioTime) ||
                            S.assistantSpeechPlaybackStartAudioTime <= 0 ||
                            scheduledStartTime < S.assistantSpeechPlaybackStartAudioTime) {
                            S.assistantSpeechPlaybackTurnId = source._nekoAssistantTurnId;
                            S.assistantSpeechPlaybackStartAudioTime = scheduledStartTime;
                        }
                        S.assistantSpeechPlaybackEndAudioTime = Math.max(
                            Number.isFinite(S.assistantSpeechPlaybackEndAudioTime) ? S.assistantSpeechPlaybackEndAudioTime : 0,
                            scheduledEndTime
                        );
                    }

                    source._nekoSpeechId = normalizeAssistantTurnId(item.speechId);
                    source._nekoScheduledEndAudioTime = scheduledEndTime;
                    source._nekoLipSyncOwner = _live2dLipSyncSession && _live2dLipSyncSession.owner;
                    source._nekoAudioEpoch = S.incomingAudioEpoch;
                    // Precise time scheduling. 只回收这个失败 source 刚创建的口型权限。
                    try {
                        source.start(scheduledStartTime);
                    } catch (error) {
                        if (startedLipSyncOwner) stopLipSync(window.LanLan1?.live2dModel, startedLipSyncOwner);
                        releaseAssistantPlaybackGraph(source);
                        throw error;
                    }

                    // On-ended callback: handle lip sync stop & cleanup
                    source.onended = (function (src: ScheduledSource) {
                        return function () {
                            var index = S.scheduledSources.indexOf(src);
                            if (index !== -1) {
                                S.scheduledSources.splice(index, 1);
                            }
                            releaseAssistantPlaybackGraph(src);
                            // 已取消的 source 仍可能迟到 onended；不得收尾接管它的新语音。
                            if (src._nekoAudioEpoch !== S.incomingAudioEpoch ||
                                (src._nekoLipSyncOwner &&
                                 ((_live2dLipSyncSession && _live2dLipSyncSession.owner !== src._nekoLipSyncOwner) ||
                                  (S.assistantSpeechActiveTurnId && S.assistantSpeechActiveTurnId !== src._nekoAssistantTurnId)))) return;
                            publishSpeechPlaybackState('source_ended', {
                                active: S.scheduledSources.length > 0 || S.audioBufferQueue.length > 0 || S.incomingAudioBlobQueue.length > 0,
                                speechId: S.currentPlayingSpeechId || src._nekoSpeechId || null,
                                turnId: src._nekoAssistantTurnId || null
                            });
                            var finalized = maybeFinalizeAssistantSpeech(src._nekoAssistantTurnId,
                                src._nekoLipSyncOwner ? { lipSyncOwner: src._nekoLipSyncOwner } : undefined);
                            // 兜底：finalize 没走通（多半是 turn-end 没到），队列已空但 flag 还粘着 → 30s 后强制收尾。
                            if (!finalized) {
                                maybeArmStuckSpeakingFallback();
                            }
                        };
                    })(source);

                    // Update next chunk time
                    S.nextChunkTime = scheduledEndTime;

                    S.scheduledSources.push(source);
                    publishSpeechPlaybackState('chunk_scheduled', {
                        active: true,
                        speechId: normalizeAssistantTurnId(item.speechId) || S.currentPlayingSpeechId || null,
                        turnId: source._nekoAssistantTurnId || null,
                        playbackTurnId: S.assistantSpeechPlaybackTurnId || null,
                        playbackStartAudioTime: S.assistantSpeechPlaybackStartAudioTime || 0,
                        playbackEndAudioTime: S.assistantSpeechPlaybackEndAudioTime || scheduledEndTime,
                        scheduledEndAudioTime: S.nextChunkTime,
                        // 本块的真开播时刻与时长（串门 pacer 按它换算已播时长；纯加字段）
                        chunkStartAudioTime: scheduledStartTime,
                        chunkDurationSec: nextBuffer.duration
                    });
                } else {
                    break;
                }
            }

            // 只在仍有工作时自续（复用 _hasPendingAudioWork：含 meta 队列、解码中的
            // blob、decoder reset 等 in-flight 状态，避免解码窗口期误停链）；
            // 完全空闲时停链，由 handleAudioBlob 在新音频到达时重新拉起。
            // 旧实现无条件自续，首次播放后循环以 40Hz 永久空转（且可叠加多条链）。
            if (_hasPendingAudioWork()) {
                S.scheduleAudioChunksTimer = setTimeout(scheduleAudioChunks, 25);
            }

        } finally {
            S.scheduleAudioChunksRunning = false;
        }
    }

    // ======================== Audio blob handling ========================

    async function handleAudioBlob(blob: Blob, expectedEpoch?: number, speechId?: InputId, turnId?: InputId, playbackGain?: number) {
        if (expectedEpoch === undefined) expectedEpoch = S.incomingAudioEpoch;

        var arrayBuffer = await blob.arrayBuffer();
        if (expectedEpoch !== S.incomingAudioEpoch) {
            return;
        }
        if (!arrayBuffer || arrayBuffer.byteLength === 0) {
            console.warn('收到空的音频数据，跳过处理');
            return;
        }

        const player = await ensureAudioPlayerContext();
        if (expectedEpoch !== S.incomingAudioEpoch) {
            return;
        }

        if (player.state === 'suspended') {
            await player.resume();
            if (expectedEpoch !== S.incomingAudioEpoch) {
                return;
            }
        }

        // Detect OGG format (magic number "OggS" = 0x4F 0x67 0x67 0x53)
        var header = new Uint8Array(arrayBuffer, 0, 4);
        var isOgg = header[0] === 0x4F && header[1] === 0x67 && header[2] === 0x67 && header[3] === 0x53;

        var float32Data;
        var sampleRate = 48000;

        if (isOgg) {
            // OGG OPUS: decode with WASM streaming decoder
            try {
                var result = await decodeOggOpusChunk(new Uint8Array(arrayBuffer), { epoch: expectedEpoch, speechId: speechId, playbackGain: playbackGain });
                if (expectedEpoch !== S.incomingAudioEpoch) {
                    return;
                }
                if (!result) {
                    // Not enough data yet
                    return;
                }
                float32Data = result.float32Data;
                sampleRate = result.sampleRate;
            } catch (e) {
                console.error('OGG OPUS 解码失败:', e);
                return;
            }
        } else {
            // PCM Int16: direct conversion
            var int16Array = new Int16Array(arrayBuffer);
            float32Data = new Float32Array(int16Array.length);
            for (var i = 0; i < int16Array.length; i++) {
                float32Data[i] = int16Array[i] / 32768.0;
            }
        }

        queueDecodedAssistantAudio(float32Data, sampleRate, expectedEpoch, speechId, turnId, playbackGain);
    }

    function queueDecodedAssistantAudio(float32Data: Float32Array<ArrayBuffer>, sampleRate: number, expectedEpoch: number, speechId: InputId, turnId: InputId, playbackGain?: number) {
        if (!float32Data || float32Data.length === 0) {
            return;
        }
        if (expectedEpoch !== S.incomingAudioEpoch) {
            return;
        }

        if (!S.audioPlayerContext) throw new Error('Missing audio context for decoded audio');
        var audioBuffer = S.audioPlayerContext.createBuffer(1, float32Data.length, sampleRate);
        audioBuffer.copyToChannel(float32Data, 0);

        var bufferObj = {
            seq: S.seqCounter++,
            buffer: audioBuffer,
            turnId: resolveAssistantAudioTurnId(turnId, speechId),
            speechId: normalizeAssistantTurnId(speechId),
            playbackGain: normalizeAssistantPlaybackGain(playbackGain)
        };
        S.audioBufferQueue.push(bufferObj);

        var j = S.audioBufferQueue.length - 1;
        while (j > 0 && S.audioBufferQueue[j].seq < S.audioBufferQueue[j - 1].seq) {
            var tmp = S.audioBufferQueue[j];
            S.audioBufferQueue[j] = S.audioBufferQueue[j - 1];
            S.audioBufferQueue[j - 1] = tmp;
            j--;
        }

        if (!S.isPlaying) {
            var gap = (S.seqCounter <= 1) ? 0.03 : 0;
            S.nextChunkTime = Math.max(
                S.audioPlayerContext.currentTime + gap,
                S.nextChunkTime
            );
            S.isPlaying = true;
            scheduleAudioChunks();
        } else if (!S.scheduleAudioChunksTimer && !S.scheduleAudioChunksRunning) {
            // isPlaying=true 但调度链已因队列见底而停止（流式间隙）：
            // 新 chunk 到达时必须重新拉起，否则后续音频永远不会被调度。
            scheduleAudioChunks();
        }
    }

    // ======================== Incoming audio blob queue ========================

    function enqueueIncomingAudioBlob(blob: Blob) {
        pruneStalledPendingAudioMetaQueue(Date.now());
        var meta = null;
        while (S.pendingAudioChunkMetaQueue.length > 0) {
            meta = S.pendingAudioChunkMetaQueue.shift();
            if (!meta) {
                continue;
            }
            if (meta.shouldSkip) {
                logAudioLifecycle('enqueueIncomingAudioBlob:discard_skip_meta', {
                    turnId: meta.turnId || null,
                    speechId: meta.speechId || null
                });
                meta = null;
                continue;
            }
            break;
        }
        schedulePendingAudioMetaStallCheck();
        if (!meta) {
            logAudioLifecycle('enqueueIncomingAudioBlob:missing_meta');
            if (window.DEBUG_AUDIO) {
                console.warn('[Audio] 收到无匹配 header 的音频 blob，已丢弃');
            }
            return;
        }
        if (!meta.speechId) {
            logAudioLifecycle('enqueueIncomingAudioBlob:missing_speech_id', {
                turnId: meta.turnId || null
            });
            if (window.DEBUG_AUDIO) {
                console.warn('[Audio] 收到 speechId 为空的音频 blob，已丢弃');
            }
            return;
        }
        logAudioLifecycle('enqueueIncomingAudioBlob', {
            turnId: meta.turnId || null,
            speechId: meta.speechId,
            shouldSkip: !!meta.shouldSkip
        });
        S.incomingAudioBlobQueue.push({
            blob: blob,
            shouldSkip: !!meta.shouldSkip,
            speechId: meta.speechId,
            turnId: resolveAssistantAudioTurnId(meta.turnId, meta.speechId),
            playbackGain: normalizeAssistantPlaybackGain(meta.playbackGain),
            epoch: meta.epoch
        });
        if (!S.isProcessingIncomingAudioBlob) {
            void processIncomingAudioBlobQueue();
        }
    }

    async function processIncomingAudioBlobQueue() {
        if (S.isProcessingIncomingAudioBlob) return;
        S.isProcessingIncomingAudioBlob = true;

        try {
            while (S.incomingAudioBlobQueue.length > 0) {
                var item = S.incomingAudioBlobQueue.shift();
                S.processingAudioBlobTurnId = null;
                processingAudioBlobItem = null;
                if (!item) continue;
                if (item.epoch !== S.incomingAudioEpoch) {
                    continue;
                }

                if (item.shouldSkip) {
                    logAudioLifecycle('processIncomingAudioBlobQueue:skip_item', {
                        turnId: item.turnId || null,
                        speechId: item.speechId
                    });
                    if (window.DEBUG_AUDIO) {
                        console.log('[Audio] 跳过被打断的音频 blob', item.speechId);
                    }
                    continue;
                }

                // 出队之后、解码完成之前这个 chunk 不在任何队列里。记下它属于哪一轮，
                // 让 isAssistantTurnPlaybackDrained 看得见这段空洞。
                S.processingAudioBlobTurnId = item.turnId || null;
                processingAudioBlobItem = item;
                // One cancellation callback per current wait. Completed packets
                // must not accumulate reactions on an unresolved epoch promise.
                const cancellation = new Promise<void>(resolve => { cancelIncomingAudioReceive = resolve; });
                if (item.kind === 'audio_done') {
                    const beforeFlush = audioStreamHeaders.get(item.turnId);
                    if (item.force && (!beforeFlush ? item.receiveSequence !== null
                        : beforeFlush.sequence !== item.receiveSequence)) continue;
                    var closeError = false;
                    try {
                        var tail = typeof flushOggOpusDecoder === 'function'
                            ? await Promise.race([
                                flushOggOpusDecoder({epoch: item.epoch, speechId: item.speechId}), cancellation
                            ]) : null;
                        if (tail && item.epoch === S.incomingAudioEpoch) {
                            queueDecodedAssistantAudio(tail.float32Data, tail.sampleRate, item.epoch,
                                item.speechId, item.turnId, tail.playbackGain);
                        }
                    } catch (error) {
                        console.error('Ogg Opus final flush failed:', error);
                        closeError = true;
                    }
                    // A later accepted header reopens the stream before this task can finish.
                    const latestHeader = audioStreamHeaders.get(item.turnId);
                    const stillClosed = latestHeader
                        ? latestHeader.sequence === item.receiveSequence && latestHeader.speechId === item.speechId
                        : item.receiveSequence === null;
                    if (item.epoch === S.incomingAudioEpoch && stillClosed) {
                        S.assistantAudioStreamClosedTurnId = item.turnId;
                        S.assistantAudioStreamClosedEpoch = item.epoch;
                        // A synthetic close is a fallback, never proof of natural completion.
                        const closeReason: CloseReason = closeError ? 'error' : (item.force ? 'fallback' : 'completed');
                        playbackClosedObservation = { turnId: item.turnId, epoch: item.epoch, reason: closeReason };
                        if (playbackObservation && playbackObservation.turnId === item.turnId) {
                            playbackObservation.closeReason = closeReason;
                        }
                    }
                    continue;
                }


                if (S.decoderResetPromise) {
                    var resetTask = S.decoderResetPromise;
                    try {
                        await Promise.race([resetTask, cancellation]);
                    } catch (e) {
                        console.warn('等待 OGG OPUS 解码器重置失败:', e);
                    } finally {
                        // Only clear current task; avoid overwriting a newly-set promise
                        if (S.decoderResetPromise === resetTask) {
                            S.decoderResetPromise = null;
                        }
                    }
                }
                if (item.epoch !== S.incomingAudioEpoch) {
                    continue;
                }

                try {
                    await Promise.race([
                        handleAudioBlob(item.blob, item.epoch, item.speechId, item.turnId, item.playbackGain),
                        cancellation
                    ]);
                } catch (error) {
                    if (item.epoch === S.incomingAudioEpoch) {
                        console.error('Audio blob processing failed:', error);
                    }
                }
                if (item.epoch !== S.incomingAudioEpoch) continue;
                logAudioLifecycle('processIncomingAudioBlobQueue:handled', {
                    turnId: item.turnId || null,
                    speechId: item.speechId
                });
            }
        } finally {
            cancelIncomingAudioReceive = null;
            S.processingAudioBlobTurnId = null;
            processingAudioBlobItem = null;
            S.isProcessingIncomingAudioBlob = false;
            maybeFinalizeAssistantSpeech();
            schedulePendingAudioMetaStallCheck();
            if (S.incomingAudioBlobQueue.length > 0) {
                void processIncomingAudioBlobQueue();
            }
        }
    }

    // ======================== Volume channels ========================
    // 两条对称的音量通道：她的声音（voice，0–200%）和系统音效（sfx，0–100%）。
    // 每条有「音量」和「静音」两个值，各存各的：静音时音量数值留着，取消静音回到原来的大小。
    // 界面上的音量条（快捷面板、设置窗口、语音面板）都通过 window.appVolume 读写；谁改了都会发
    // neko:volume-changed，别处跟着重画。别的窗口改了（桌面端是多窗口），靠 storage 事件跟过来。

    var VOLUME_CHANGED_EVENT = 'neko:volume-changed';

    function createVolumeChannel(spec: VolumeSpec): VolumeChannel {
        function gain() {
            return S[spec.mutedField] === true ? 0 : S[spec.volumeField] / 100;
        }

        function save() {
            try {
                localStorage.setItem(spec.volumeKey, String(S[spec.volumeField]));
                localStorage.setItem(spec.mutedKey, S[spec.mutedField] === true ? '1' : '0');
            } catch (err) {
                console.error('保存音量设置失败 (' + spec.name + '):', err);
            }
        }

        function load() {
            var volume = spec.fallback;
            var muted = false;
            try {
                var saved = localStorage.getItem(spec.volumeKey);
                if (saved !== null) {
                    var parsed = parseInt(saved, 10);
                    if (!isNaN(parsed) && parsed >= 0 && parsed <= spec.max) volume = parsed;
                    else console.warn('无效的音量值 ' + saved + ' (' + spec.name + ')，使用默认值 ' + spec.fallback + '%');
                }
                muted = localStorage.getItem(spec.mutedKey) === '1';
            } catch (err) {
                console.error('加载音量设置失败 (' + spec.name + '):', err);
            }
            S[spec.volumeField] = volume;
            S[spec.mutedField] = muted;
            spec.apply();
        }

        // settled === false：还在拖动途中（没松手）。界面靠它分清「停下来的音量」和「路过的音量」
        function notify(settled?: boolean) {
            try {
                window.dispatchEvent(new CustomEvent(VOLUME_CHANGED_EVENT, {
                    detail: { channel: spec.name, settled: settled !== false }
                }));
            } catch (_) {}
        }

        // 停稳了（松手、点了静音）：通道自己还有后续要做的事时在这里做（她的声音要告诉后端）
        function settled() {
            if (typeof spec.onSettled === 'function') spec.onSettled();
        }

        // persist === false：拖动途中，只让声音跟着变，不写存储
        function setVolume(volume: number, persist?: boolean) {
            var next = Math.round(Number(volume));
            if (!(next >= 0 && next <= spec.max)) return false;
            S[spec.volumeField] = next;
            spec.apply();
            if (persist !== false) save();
            notify(persist !== false);
            if (persist !== false) settled();
            return true;
        }

        function setMuted(muted: boolean) {
            S[spec.mutedField] = muted === true;
            spec.apply();
            save();
            notify();
            settled();
        }

        return {
            name: spec.name,
            max: spec.max,
            base: spec.base,
            knee: spec.knee,
            volumeKey: spec.volumeKey,
            mutedKey: spec.mutedKey,
            gain: gain,
            save: save,
            load: load,
            notify: notify,
            get: function () { return S[spec.volumeField]; },
            // 听不见：静音着，或者音量是 0
            isSilent: function () { return S[spec.mutedField] === true || !(S[spec.volumeField] > 0); },
            preview: function (volume) { setVolume(volume, false); },
            commit: function (volume) { setVolume(volume, true); },
            setVolume: setVolume,
            isMuted: function () { return S[spec.mutedField] === true; },
            setMuted: setMuted,
            // 返回一个取消订阅的函数
            subscribe: function (listener) {
                var handler = function (event: VolumeEvent) {
                    if (event && event.detail && event.detail.channel === spec.name) listener(event.detail.settled !== false);
                };
                window.addEventListener(VOLUME_CHANGED_EVENT, handler);
                return function () { window.removeEventListener(VOLUME_CHANGED_EVENT, handler); };
            }
        };
    }

    function applySpeakerOutputGain() {
        if (!S.speakerGainNode) return;
        S.speakerGainNode.gain.setTargetAtTime(voiceChannel.gain(), S.speakerGainNode.context.currentTime, 0.05);
    }

    // ---- 她的声音听不见的时候，让后端也停掉语音合成 ----
    // 静音（点喇叭，或者音量拖到 0）只是前端把输出压到 0；后端不知道的话照样为每句回复合成语音。
    // 接口 POST /api/config/tts_mute {muted}：后端只把值记下来，冷却 5 秒后在下一个轮次边界停掉或恢复合成，
    // 不刷新页面、不打断对话（冷却在后端，所以连点几下这里照发，后端不会来回切）。
    // 它记的是和 AI 服务页「关闭语音播报」同一个开关，所以这里**只撤销自己打开的那一次**：
    //   - 变成听不见时先问后端现在的值。已经关着（用户在别处关的）就不动它，也不记账
    //   - 是这里把它关掉的才记一笔（本地存储，几个窗口共用）；重新听得见时，记过账才去恢复
    // 反过来不做：后端关着播报不等于界面静音。语音通话里模型自己的声音不走语音合成，
    // 把「关闭语音播报」当成静音会把那一路声音也压掉。
    // 后端没有这个接口（旧版本）或者请求失败：什么都不记，下次状态变化、下次打开页面再试。
    var TTS_MUTE_ENDPOINT = '/api/config/tts_mute';
    var TTS_MUTE_OWNED_KEY = 'neko_tts_muted_by_volume';

    // deps: isSilent()，request(method, body) 返回 Promise（成功给 { muted }，失败给 null），getOwned() / setOwned(bool)
    function createTtsMuteSync(deps: MuteSync) {
        var chain: Promise<void | null> = Promise.resolve();
        function step(): Promise<void | null> | null {
            var silent = deps.isSilent() === true;
            var owned = deps.getOwned() === true;
            if (silent && !owned) {
                return deps.request('GET').then(function (current) {
                    if (!current || current.muted === true) return null;
                    // 等应答的工夫又听得见了：不关
                    if (deps.isSilent() !== true) return null;
                    return deps.request('POST', { muted: true }).then(function (saved) {
                        if (!saved) return null;
                        deps.setOwned(true);
                        // 请求在路上时别的窗口取消了静音：那边看到还没记账就没去恢复，这里记完账再对一次
                        return deps.isSilent() === true ? null : step();
                    });
                });
            }
            if (!silent && owned) {
                return deps.request('POST', { muted: false }).then(function (saved) {
                    if (saved) deps.setOwned(false);
                });
            }
            return null;
        }
        // 一个接一个地做：上一次的请求没回来，下一次不抢跑
        return function sync() {
            chain = chain.then(step).catch(function () {});
            return chain;
        };
    }

    function requestTtsMute(method: 'GET' | 'POST', body?: { muted: boolean }): Promise<{ muted: boolean } | null> {
        var headers: Record<string, string> = { Accept: 'application/json' };
        var security = window.nekoLocalMutationSecurity;
        var ready = body && security && typeof security.getMutationHeaders === 'function'
            ? Promise.resolve(security.getMutationHeaders()).catch(function () { return null; })
            : Promise.resolve(null);
        return ready.then(function (extra) {
            var options: RequestInit = { method: method, headers: headers, credentials: 'same-origin' };
            if (body) {
                headers['Content-Type'] = 'application/json';
                if (extra) Object.assign(headers, extra);
                options.body = JSON.stringify(body);
            }
            return fetch(TTS_MUTE_ENDPOINT, options);
        }).then(function (response) {
            return response && response.ok ? response.json() : null;
        }).then(function (data) {
            return data && data.success === true && typeof data.muted === 'boolean' ? data : null;
        }).catch(function () { return null; });
    }

    var syncTtsMute = createTtsMuteSync({
        isSilent: function () { return voiceChannel.isSilent(); },
        request: requestTtsMute,
        getOwned: function () {
            try { return localStorage.getItem(TTS_MUTE_OWNED_KEY) === '1'; } catch (_) { return false; }
        },
        setOwned: function (owned) {
            try {
                if (owned) localStorage.setItem(TTS_MUTE_OWNED_KEY, '1');
                else localStorage.removeItem(TTS_MUTE_OWNED_KEY);
            } catch (_) {}
        }
    });

    var voiceChannel = createVolumeChannel({
        name: 'voice',
        volumeField: 'speakerVolume', mutedField: 'speakerMuted',
        volumeKey: 'neko_speaker_volume', mutedKey: 'neko_speaker_muted',
        max: C.MAX_SPEAKER_VOLUME, base: C.DEFAULT_SPEAKER_VOLUME, knee: C.SPEAKER_VOLUME_KNEE_RATIO,
        fallback: C.DEFAULT_SPEAKER_VOLUME,
        apply: applySpeakerOutputGain,
        onSettled: function () { syncTtsMute(); }
    });

    // 系统音效没有常驻的音频节点：每个音效在开始播的那一刻读一次 window.getSfxGain()
    var sfxChannel = createVolumeChannel({
        name: 'sfx',
        volumeField: 'sfxVolume', mutedField: 'sfxMuted',
        volumeKey: 'neko_sfx_volume', mutedKey: 'neko_sfx_muted',
        max: C.MAX_SFX_VOLUME, base: C.MAX_SFX_VOLUME, knee: 1,
        fallback: C.DEFAULT_SFX_VOLUME,
        apply: function () {}
    });

    function saveSpeakerVolumeSetting() { voiceChannel.save(); }
    function loadSpeakerVolumeSetting() { voiceChannel.load(); }
    function saveSfxVolumeSetting() { sfxChannel.save(); }
    function loadSfxVolumeSetting() { sfxChannel.load(); }

    // 别的窗口改了音量：读回来，让这个窗口的声音和界面都跟上
    window.addEventListener('storage', function (event) {
        [voiceChannel, sfxChannel].forEach(function (channel) {
            if (event.key !== channel.volumeKey && event.key !== channel.mutedKey) return;
            channel.load();
            channel.notify();
        });
    });

    // ======================== Read-only queries ========================

    /**
     * 该 speech_id 还没排进播放时间线的音频块数（只读）：音频头已到、blob 未到的
     * meta，待解码 / 解码中的 blob，待 flush 解码器尾段的 audio_done，已解码待排程
     * 的 buffer。串门 pacer 用它判「这一行确实没有尾块了」（docs/design/
     * visit-infrastructure.md §5 PR-13）：结束标记到达时尾块可能还在异步解码。
     */
    function pendingAudioCountForSpeech(speechId: InputId) {
        var sid = normalizeAssistantTurnId(speechId);
        if (!sid) return 0;
        var epoch = S.incomingAudioEpoch;
        var count = 0;
        var matches = function (item: { shouldSkip?: boolean; speechId: TurnId } | null) {
            return !!item && !item.shouldSkip && normalizeAssistantTurnId(item.speechId) === sid;
        };
        S.pendingAudioChunkMetaQueue.forEach(function (item) {
            if (matches(item) && item.epoch === epoch) count += 1;
        });
        S.incomingAudioBlobQueue.forEach(function (item) {
            if (matches(item) && item.epoch === epoch) count += 1;
        });
        if (processingAudioBlobItem && matches(processingAudioBlobItem) && processingAudioBlobItem.epoch === epoch) count += 1;
        // 已解码的 buffer 不带世代：清队列时整队清空，留在队里的都属当前世代
        S.audioBufferQueue.forEach(function (item) {
            if (matches(item)) count += 1;
        });
        return count;
    }

    // ======================== Window-level backward-compat exports ========================

    // 界面上的音量条不用在这里一条条去改：它们订阅了通道，setVolume 发的事件会让它们重画
    window.setSpeakerVolume = function (vol) { voiceChannel.setVolume(vol, true); };
    window.getSpeakerVolume = function () { return voiceChannel.get(); };
    window.setSfxVolume = function (vol) { sfxChannel.setVolume(vol, true); };
    window.getSfxVolume = function () { return sfxChannel.get(); };
    // 各个音效开始播的时候乘上它：0–1，静音时是 0
    window.getSfxGain = function () { return sfxChannel.gain(); };
    window.appVolume = { voice: voiceChannel, sfx: sfxChannel };

    // ======================== External voice taps (visit voice relay) ========================

    /**
     * Mono MediaStream of the assistant TTS output, taken right after the
     * analyser: per-speech playback gain applies, the user's speaker volume /
     * spatial panning do not (they shape what this machine hears, not what is
     * sent). Resolves null when the analyser chain cannot be built. The caller
     * owns the returned handle and must close() it.
     */
    async function openAssistantVoiceTap() {
        var context = await ensureAudioPlayerContext();
        initializeGlobalAnalyser();
        const analyser = S.globalAnalyser;
        if (!context || !analyser || typeof context.createMediaStreamDestination !== 'function') return null;
        var destination = context.createMediaStreamDestination();
        destination.channelCount = 1;
        analyser.connect(destination);
        return {
            stream: destination.stream,
            close: function () {
                try {
                    analyser.disconnect(destination);
                } catch (_) {
                    // Already disconnected.
                }
                destination.stream.getTracks().forEach(function (track) { track.stop(); });
            }
        };
    }

    /**
     * Play an external audio track (a visit peer's voice) through the speaker
     * gain, so the speaker volume, mute and output device apply. It joins after
     * the analyser: it never drives this model's lip sync and never reaches
     * openAssistantVoiceTap (no echo back to the peer). Resolves a handle with
     * stop(), or null when it cannot be routed.
     */
    async function playExternalVoiceTrack(track: MediaStreamTrack) {
        var context = await ensureAudioPlayerContext();
        initializeGlobalAnalyser();
        if (!context || !track || typeof window.MediaStream !== 'function') return null;
        var source = context.createMediaStreamSource(new window.MediaStream([track]));
        source.connect(S.speakerGainNode || context.destination);
        return {
            stop: function () {
                try {
                    source.disconnect();
                } catch (_) {
                    // Already disconnected.
                }
            }
        };
    }

    // ======================== Module exports ========================

    mod.clearAudioQueue = clearAudioQueue;
    mod.clearAudioQueueWithoutDecoderReset = clearAudioQueueWithoutDecoderReset;
    mod.interruptCurrentAssistantSpeech = interruptCurrentAssistantSpeech;
    mod.isAssistantSpeechInterrupted = isAssistantSpeechInterrupted;
    mod.clearLocalAssistantSpeechInterruptions = clearLocalAssistantSpeechInterruptions;
    mod.initializeGlobalAnalyser = initializeGlobalAnalyser;
    mod.openAssistantVoiceTap = openAssistantVoiceTap;
    mod.playExternalVoiceTrack = playExternalVoiceTrack;
    mod.startLipSync = startLipSync;
    mod.stopLipSync = stopLipSync;
    mod.scheduleAudioChunks = scheduleAudioChunks;
    mod.normalizeAssistantPlaybackGain = normalizeAssistantPlaybackGain;
    mod.handleAudioBlob = handleAudioBlob;
    mod.enqueueIncomingAudioBlob = enqueueIncomingAudioBlob;
    mod.processIncomingAudioBlobQueue = processIncomingAudioBlobQueue;
    mod.schedulePendingAudioMetaStallCheck = schedulePendingAudioMetaStallCheck;
    mod.expectIcebreakerSpeech = expectIcebreakerSpeech;
    mod.rememberAssistantAudioSpeechTurn = rememberAssistantAudioSpeechTurn;
    mod.noteAssistantAudioStreamClosed = noteAssistantAudioStreamClosed;
    mod.pendingAudioCountForSpeech = pendingAudioCountForSpeech;
    mod.getActiveAvatarModelType = getActiveAvatarModelType;
    mod.ensureAudioPlayerContext = ensureAudioPlayerContext;
    mod.applySpeakerDeviceToContext = applySpeakerDeviceToContext;
    mod.selectSpeakerDevice = selectSpeakerDevice;
    mod.loadSelectedSpeaker = loadSelectedSpeaker;
    mod.reconcileSelectedSpeakerDevices = reconcileSelectedSpeakerDevices;
    mod.saveSpeakerVolumeSetting = saveSpeakerVolumeSetting;
    mod.loadSpeakerVolumeSetting = loadSpeakerVolumeSetting;
    mod.saveSfxVolumeSetting = saveSfxVolumeSetting;
    mod.loadSfxVolumeSetting = loadSfxVolumeSetting;

    bindAssistantSpeechLifecycleEvents();

    // Backward-compatible window globals so existing callers keep working
    window.clearAudioQueue = clearAudioQueue;
    window.clearAudioQueueWithoutDecoderReset = clearAudioQueueWithoutDecoderReset;
    window.initializeGlobalAnalyser = initializeGlobalAnalyser;
    window.startLipSync = startLipSync;
    window.stopLipSync = stopLipSync;
    window.scheduleAudioChunks = scheduleAudioChunks;
    window.handleAudioBlob = handleAudioBlob;
    window.enqueueIncomingAudioBlob = enqueueIncomingAudioBlob;
    window.processIncomingAudioBlobQueue = processIncomingAudioBlobQueue;
    window.schedulePendingAudioMetaStallCheck = schedulePendingAudioMetaStallCheck;
    window.ensureAudioPlayerContext = ensureAudioPlayerContext;
    window.selectSpeakerDevice = selectSpeakerDevice;
    window.loadSelectedSpeaker = loadSelectedSpeaker;
    window.reconcileSelectedSpeakerDevices = reconcileSelectedSpeakerDevices;
    window.saveSpeakerVolumeSetting = saveSpeakerVolumeSetting;
    window.loadSpeakerVolumeSetting = loadSpeakerVolumeSetting;
    window.saveSfxVolumeSetting = saveSfxVolumeSetting;
    window.loadSfxVolumeSetting = loadSfxVolumeSetting;

    // 两条通道一加载就读一次存着的值：有的页面（桌面端的聊天窗）不走 app-settings 的那遍初始化
    voiceChannel.load();
    sfxChannel.load();
    // 页面开着以后对一次账：上次静音着就关了页面，或者后端重装过，这里和后端可能对不上。
    // 等页面加载完再做（取写接口要用的校验头那个模块这时才就绪）
    mod.createTtsMuteSync = createTtsMuteSync;
    window.addEventListener('load', function () { setTimeout(syncTtsMute, 3000); }, { once: true });

    window.appAudioPlayback = mod;
}
