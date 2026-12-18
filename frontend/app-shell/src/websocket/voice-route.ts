import type { Payload, WebSocketEnvironment } from './types';

export function createVoiceRoute(
    env: WebSocketEnvironment,
) {
    const { window, S, mod } = env;

    // preview.asrTurnId 记录“屏幕上这个预览气泡属于哪一轮独立 ASR”。后端的
    // final 经 transcript dispatcher 的独立 worker 回调，可能排在下一轮
    // partial 之后才到达；带上轮次 id，过期轮次的清除信号才能被识别成 no-op。
    // 后端未带 id（旧后端 / 轮次尚未 prepare）时保持空串 = 老的无条件移除语义。
    function upsertExternalAsrPreview(text: string) {
        var host = window.reactChatWindowHost;
        if (!host || typeof host.appendMessage !== 'function' ||
            typeof host.updateMessage !== 'function') {
            return null;
        }
        var cleanText = String(text || '');
        var preview = S.externalAsrPreviewMessage;
        var existingId = preview && preview.dataset
            ? preview.dataset.reactChatMessageId
            : '';
        if (existingId) {
            host.updateMessage(existingId, {
                blocks: [{ type: 'text', text: cleanText }],
                status: 'streaming'
            });
            preview.textContent = cleanText;
            return preview;
        }

        var messageId = 'external-asr-preview-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8);
        host.appendMessage({
            id: messageId,
            role: 'user',
            author: '',
            time: (typeof window.getCurrentTimeString === 'function')
                ? window.getCurrentTimeString()
                : '',
            createdAt: Date.now(),
            blocks: [{ type: 'text', text: cleanText }],
            status: 'streaming'
        });
        return {
            dataset: { reactChatMessageId: messageId },
            parentNode: null,
            isConnected: true,
            textContent: cleanText,
            asrTurnId: '',
            nodeType: 1
        };
    }

    function removeExternalAsrPreview() {
        var preview = S.externalAsrPreviewMessage;
        if (!preview) return;
        var messageId = preview.dataset && preview.dataset.reactChatMessageId;
        var host = window.reactChatWindowHost;
        if (messageId && host && typeof host.removeMessage === 'function') {
            host.removeMessage(messageId);
        }
        if (preview.parentNode && typeof preview.parentNode.removeChild === 'function') {
            preview.parentNode.removeChild(preview);
        }
        if (S.lastVoiceUserMessage === preview) {
            S.lastVoiceUserMessage = null;
            S.lastVoiceUserMessageTime = 0;
        }
        S.externalAsrPreviewMessage = null;
    }
    window.removeExternalAsrPreview = removeExternalAsrPreview;

    var GAME_VOICE_TRANSCRIPTION_MODES = [
        'backend_pending',
        'native_core',
        'independent_asr',
        'browser_fallback',
        'unavailable'
    ];

    /**
     * Publish the actual host-owned transcription route to mini-game bridges.
     *
     * This is capability-based on purpose. Games must not infer their voice
     * behavior from a free/paid label, and they never receive microphone PCM.
     */
    function setGameVoiceTranscriptionState(next: Payload) {
        next = next && typeof next === 'object' ? next : {};
        var mode = String(next.transcription_mode || next.mode || 'unavailable');
        if (GAME_VOICE_TRANSCRIPTION_MODES.indexOf(mode) === -1) {
            mode = 'unavailable';
        }
        var provider = String(next.provider || '');
        var ready = next.ready === true;
        var reason = String(next.reason || '');
        var changed = S.gameVoiceTranscriptionMode !== mode
            || S.gameVoiceTranscriptionProvider !== provider
            || S.gameVoiceTranscriptionReady !== ready
            || S.gameVoiceTranscriptionReason !== reason;
        S.gameVoiceTranscriptionMode = mode;
        S.gameVoiceTranscriptionProvider = provider;
        S.gameVoiceTranscriptionReady = ready;
        S.gameVoiceTranscriptionReason = reason;
        if (changed) {
            window.dispatchEvent(new CustomEvent(
                'neko-game-voice-transcription-state-change',
                {
                    detail: {
                        capture_owner: 'host',
                        transcription_mode: mode,
                        provider: provider,
                        ready: ready,
                        reason: reason
                    }
                }
            ));
        }
        return {
            capture_owner: 'host',
            transcription_mode: mode,
            provider: provider,
            ready: ready,
            reason: reason
        };
    }
    mod.setGameVoiceTranscriptionState = setGameVoiceTranscriptionState;

    function setBlockedGameVoiceTranscriptionState() {
        setGameVoiceTranscriptionState({
            transcription_mode: 'unavailable',
            provider: S.independentAsrProvider || S.coreApiProvider || '',
            ready: false,
            reason: 'route_blocked'
        });
    }

    // Fail-closed voice-route teardown, shared by the two ways a route dies:
    // a runtime failure (ASR_LIFECYCLE_STATE blocked) and a STARTUP failure
    // (terminal ASR_INDEPENDENT_* codes). Startup failures can never emit
    // BLOCKED -- IndependentAsrRuntime.start cannot reach the only emitter --
    // so before this was shared they showed a toast and left the hardware
    // microphone running for the whole session.
    function independentAsrReasonToastText(reason: string) {
        var t = window.t;
        if (reason === 'ASR_LOCAL_MODEL_LOAD_FAILED') {
            return t ? t('microphone.localAsrModelLoadFailed') : 'The local speech recognition model failed to load. Voice input has stopped for this session. The first use downloads the model from HuggingFace; if it cannot be reached, set the HF_ENDPOINT environment variable (for example https://hf-mirror.com) and restart, or turn off local speech recognition.';
        }
        if (reason === 'ASR_LOCAL_DEPENDENCY_MISSING') {
            return t ? t('microphone.localAsrDependencyMissing') : 'Local speech recognition needs faster-whisper, which is not installed. Voice input has stopped for this session. Install it, or turn off local speech recognition, then start a new voice session.';
        }
        if (reason === 'ASR_PROVIDER_WARMUP_TIMEOUT') {
            return t ? t('microphone.localAsrWarmupTimeout') : 'The local speech recognition model took too long to get ready. Voice input has stopped for this session. The first use downloads the model from HuggingFace; if the connection is slow or blocked, set the HF_ENDPOINT environment variable (for example https://hf-mirror.com) and restart, or turn off local speech recognition.';
        }
        if (reason === 'ASR_PROVIDER_QUEUE_TIMEOUT') {
            return t ? t('microphone.localAsrQueueTimeout') : 'Local speech recognition waited too long in line. Voice input has stopped for this session. An earlier recognition may still be running; start a new voice session in a moment, or turn off local speech recognition if this keeps happening.';
        }
        return '';
    }

    function independentAsrFailureToastText(reason: string) {
        var t = window.t;
        return independentAsrReasonToastText(reason)
            || (t ? t('microphone.independentAsrFallback') : 'Independent ASR unavailable. Voice input has stopped for this session. Check the independent ASR configuration, then start a new voice session.');
    }

    function clearLocalAsrPreparingNotice(options?: Payload) {
        var hadLocalNotice = Boolean(S.localAsrPreparingMessage);
        S.localAsrPreparingMessage = null;
        if (!hadLocalNotice && !(options && options.force)) {
            return;
        }
        if (options && options.preserveVoiceToast
                && (S.voiceStartPending === true || S._pendingSessionStartMode)) {
            return;
        }
        if (typeof window.hideVoicePreparingToast === 'function') {
            window.hideVoicePreparingToast();
        }
    }

    function tearDownBlockedVoiceRoute() {
        clearLocalAsrPreparingNotice({ force: true });
        removeExternalAsrPreview();
        S.independentAsrActive = false;
        // Set the sticky bit before publishing. The host bridge reacts
        // synchronously to the event and otherwise normalizes an active-but-
        // unavailable route back to backend_pending for one misleading frame.
        S.voiceInputRouteBlocked = true;
        setBlockedGameVoiceTranscriptionState();
        // Sticky: the teardown below is skipped while
        // the game STT gate owns the hardware, and
        // BLOCKED is never re-sent, so the game-exit
        // resume path would otherwise reopen the mic
        // onto a route that is still fail-closed.
        // The route is now fail-closed. _handle_core_asr_failure
        // (main_logic/core/asr_runtime.py) pins the microphone
        // route to "blocked" and nothing re-arms it inside this
        // session -- only a new start_session, or a hot swap that
        // also changes core_api_type. canUploadOrdinaryMicFrame()
        // consults the mic lease and mute/focus only, never the
        // lifecycle state, so without this the browser keeps the
        // hardware microphone (and its OS indicator) open and
        // keeps uploading PCM that the backend decodes, denoises
        // and VADs before dropping it -- while this very toast
        // says voice input has stopped. An audio session never
        // gets VOICE_INPUT_BLOCKED_TEXT_SESSION either, so this
        // event is the only signal that exists.
        //
        // stopMicCapture rather than bare stopRecording: it is
        // the only path that restores the whole non-recording UI
        // (mic/mute/screen buttons, floating button state, the
        // text input area, the volume readout). The user is not
        // otherwise stranded -- the 闭麦 button is bound to
        // stopMicCapture -- but leaving that UI claiming a live
        // voice session is the same lie as the open mic.
        //
        // Guarded twice: only the capturing window acts, and
        // never while the game STT gate holds the microphone,
        // where the ordinary uplink is already released and a
        // teardown would kill working game voice.
        //
        // Delivery contract, corrected: an earlier version of
        // this comment claimed a per-window broadcast that does
        // not exist. send_status targets the CURRENT socket,
        // and sync_message_queue feeds cross_server (memory
        // ingest and turn checks), not app windows. Mic
        // control-plane codes are therefore additionally pushed to
        // the socket holding the voice lease (notify.py
        // _send_to_voice_owner), which is how a recorder
        // superseded by a newer chat window receives this at all.
        if (S.isRecording === true
            && S.gameVoiceSttGateActive !== true) {
            console.log('[App] independent ASR blocked; stopping the microphone');
            if (typeof window.stopMicCapture === 'function') {
                Promise.resolve(window.stopMicCapture({ normalEnd: false })).catch(function (micTeardownErr) {
                    console.warn('[App] blocked-ASR microphone teardown failed:', micTeardownErr);
                });
            } else if (typeof window.stopRecording === 'function') {
                window.stopRecording();
            }
        }
    }

    return {
        removeExternalAsrPreview, clearLocalAsrPreparingNotice, upsertExternalAsrPreview,
        tearDownBlockedVoiceRoute, independentAsrFailureToastText, setGameVoiceTranscriptionState,
        independentAsrReasonToastText, GAME_VOICE_TRANSCRIPTION_MODES,
    };
}
