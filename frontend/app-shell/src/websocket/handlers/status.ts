import type { WebSocketServices } from '../services';
import type { WsHandlers } from '../types';

export function createStatusHandlers(
    services: WebSocketServices,
    ensureWebSocketOpen: (timeoutMs?: number) => Promise<void>,
) {
    const { window, S } = services;
    const { VISIT_STATUS_TOAST_KEYS, _showVisitStatus } = services.visit;
    const {
        handleStickerDeferred, emitAssistantLifecycleEvent, resolveAssistantLifecycleTurnId,
        clearPendingRollbackForRequest, notifyStickerTurnState, clearPendingPartialPolicyStatus,
        appendAssistantStatusMessage, schedulePartialPolicyStatusMessage,
    } = services.assistant;
    const {
        tearDownBlockedVoiceRoute, independentAsrFailureToastText, clearLocalAsrPreparingNotice,
        setGameVoiceTranscriptionState, removeExternalAsrPreview, independentAsrReasonToastText,
        GAME_VOICE_TRANSCRIPTION_MODES,
    } = services.voice;
    const {
        rememberEndedGameRouteIdentity, advanceGameRouteStateRevision,
        isRecentlyEndedGameRouteIdentity,
    } = services.gameRoutes;
    const { patchSessionControls, textSendButton, textInputBox, screenshotButton } = services.controls;

    return {
        // -------- status --------
        status(response, _thisSocket) {
            var statusCode = null;
            var statusPayload = null;
            var statusDetails = null;
            try {
                statusPayload = JSON.parse(response.message);
                if (statusPayload && statusPayload.code) statusCode = statusPayload.code;
                if (statusPayload && statusPayload.details && typeof statusPayload.details === 'object') {
                    statusDetails = statusPayload.details;
                }
            } catch (_) { }

            if (statusCode && Object.prototype.hasOwnProperty.call(VISIT_STATUS_TOAST_KEYS, statusCode)) {
                _showVisitStatus(statusCode, statusDetails || {}, _thisSocket);
                return;
            }

            if (statusCode === 'GEMINI_DUPLEX_TOOLS_DEFERRED') {
                window.showStatusToast?.(window.t('errors.GEMINI_DUPLEX_TOOLS_DEFERRED'), 5000);
                return;
            }

            if (statusCode === 'sticker_queued') {
                return;
            }
            if (statusCode === 'sticker_deferred') {
                handleStickerDeferred(
                    statusDetails && statusDetails.reason,
                    (statusDetails && statusDetails.request_id) || response.request_id
                );
                return;
            }

            if (['ASR_RECOVERY_STARTED', 'ASR_RECOVERY_READY', 'ASR_RECOVERY_FAILED',
                'ASR_TURN_INCOMPLETE'].includes(statusCode)) {
                if (_thisSocket !== S.socket) return;
                window.appAudioCapture?.handleAutomaticRecoveryStatus(statusCode, statusDetails);
                return;
            }

            if (statusCode === 'ASR_INPUT_CONNECTING'
                || statusCode === 'ASR_INPUT_DELIVERY_FAILED'
                || statusCode === 'ASR_INPUT_DELIVERY_UNCERTAIN') {
                var deliveryMessages: Record<string, [string, string]> = {
                    ASR_INPUT_CONNECTING: ['microphone.inputConnecting', 'Connecting speech recognition. Your audio is waiting to be sent.'],
                    ASR_INPUT_DELIVERY_FAILED: ['microphone.inputDeliveryFailed', 'Your speech could not be delivered completely. Restart voice input and say it again.'],
                    ASR_INPUT_DELIVERY_UNCERTAIN: ['microphone.inputDeliveryUncertain', 'Speech delivery was interrupted. Some audio may have been received; it will not be resent automatically.']
                };
                var deliveryMessage = deliveryMessages[statusCode];
                if (typeof window.showStatusToast === 'function') {
                    window.showStatusToast(
                        window.t ? window.t(deliveryMessage[0]) : deliveryMessage[1],
                        statusCode === 'ASR_INPUT_CONNECTING' ? 3000 : 6000
                    );
                }
                return;
            }

            if (statusCode === 'ASR_LIFECYCLE_STATE') {
                if (statusDetails?.recovery_id != null) {
                    if (_thisSocket !== S.socket) return;
                    const accepted = statusDetails.state === 'blocked'
                        ? window.appAudioCapture?.handleAutomaticRecoveryBlocked(statusDetails)
                        : window.appAudioCapture?.matchesAutomaticRecoveryOperation(statusDetails);
                    if (!accepted) return;
                }
                var lifecycleState = (statusDetails && statusDetails.state) || '';
                var allowedLifecycleStates = [
                    'off', 'local_listen', 'prewarming', 'active',
                    'draining', 'warm_idle', 'deep_sleep', 'backoff',
                    'blocked', 'suspended'
                ];
                if (allowedLifecycleStates.indexOf(lifecycleState) !== -1) {
                    S.voiceInputLifecycleState = lifecycleState;
                    document.documentElement.setAttribute(
                        'data-voice-input-state',
                        lifecycleState
                    );
                    window.dispatchEvent(new CustomEvent(
                        'voice-input-lifecycle-changed',
                        { detail: statusDetails }
                    ));
                    // Hard-failure cleanup. The runtime's
                    // _handle_independent_asr_error (main_logic/asr_client/
                    // runtime.py) is the only BLOCKED emitter, and it always
                    // broadcasts lifecycle BLOCKED before the fatal status
                    // code. That code set is open-ended and mostly NOT
                    // ASR_INDEPENDENT_-prefixed (ASR_ENDPOINTING_FAILED,
                    // ASR_BLOCKED_ENDPOINTING, ASR_AUDIO_ORDERING_FAILED,
                    // ASR_PROVIDER_FINAL_TIMEOUT, provider-specific codes...),
                    // so derive the independent-ASR failure teardown from
                    // BLOCKED instead of enumerating fatal codes. Start-path
                    // failures (ASR_INDEPENDENT_PROVIDER_UNAVAILABLE /
                    // ASR_INDEPENDENT_FAILED before READY) never emit
                    // BLOCKED and keep their per-code toasts below; a
                    // prefixed fatal code after BLOCKED re-shows the same
                    // fallback text, which the toast renders as one message.
                    if (lifecycleState === 'blocked') {
                        tearDownBlockedVoiceRoute();
                        if (typeof window.showStatusToast === 'function') {
                            var blockedReason = statusDetails && statusDetails.reason;
                            window.showStatusToast(
                                independentAsrFailureToastText(blockedReason),
                                blockedReason ? 8000 : 5000
                            );
                        }
                    }
                    if (lifecycleState === 'deep_sleep' || lifecycleState === 'off'
                            || lifecycleState === 'warm_idle') {
                        clearLocalAsrPreparingNotice();
                    }
                }
                return;
            }

            if (statusCode === 'VOICE_IDENTITY_CONTROL_RESULT') {
                if (window.nekoVoiceCaptureReadiness) window.nekoVoiceCaptureReadiness.controlResult(statusDetails, _thisSocket);
                return;
            }
            if (statusCode === 'VOICE_INPUT_PREVIEW_BUSY') {
                if (typeof window.showStatusToast === 'function') window.showStatusToast(window.t('voiceIdentity.inputPreviewBusy'), 5000);
                return;
            }
            if (statusCode === 'VOICE_SESSION_ACTIVATION_STATE') {
                if (window.nekoVoiceCaptureReadiness && !window.nekoVoiceCaptureReadiness.activationStatus(statusDetails, _thisSocket)) return;
                var activationState = (statusDetails && statusDetails.state) || '';
                var allowedActivationStates = [
                    'disabled', 'preparing', 'waiting', 'verifying',
                    'replaying', 'active', 'unavailable', 'closed'
                ];
                if (allowedActivationStates.indexOf(activationState) !== -1) {
                    var activationIdentity = [
                        statusDetails.session_id,
                        statusDetails.microphone_generation,
                        statusDetails.route_generation,
                        statusDetails.profile_revision,
                        statusDetails.permission_revision
                    ].join(':');
                    var activationRevision = Number(statusDetails.revision) || 0;
                    if (S.voiceSessionActivationIdentity === activationIdentity
                        && activationRevision <= (S.voiceSessionActivationRevision || 0)) {
                        return;
                    }
                    var previousActivationState = S.voiceSessionActivationState || '';
                    S.voiceSessionActivationIdentity = activationIdentity;
                    S.voiceSessionActivationRevision = activationRevision;
                    S.voiceSessionActivationState = activationState;
                    document.documentElement.setAttribute(
                        'data-voice-session-activation-state',
                        activationState
                    );
                    window.dispatchEvent(new CustomEvent(
                        'voice-session-activation-changed',
                        { detail: statusDetails }
                    ));
                    if (previousActivationState !== activationState
                        && S.isRecording === true
                        && typeof window.showStatusToast === 'function') {
                        if (activationState === 'waiting') {
                            window.showStatusToast(
                                window.t ? window.t('voiceIdentity.sessionWaiting') : 'Waiting for your voice to activate the conversation.',
                                2500
                            );
                        } else if (activationState === 'active') {
                            window.showStatusToast(
                                window.t ? window.t('voiceIdentity.sessionActive') : 'Voice conversation activated.',
                                2500
                            );
                        } else if (activationState === 'unavailable') {
                            window.showStatusToast(
                                window.t ? window.t('voiceIdentity.sessionUnavailable') : 'Voice activation is unavailable. Standby audio will not be uploaded.',
                                5000
                            );
                        }
                    }
                }
                return;
            }

            if (statusCode === 'VOICE_INPUT_READY') {
                window.dispatchEvent(new CustomEvent('voice-input-recovery-ready', { detail: statusDetails || {} }));
                return;
            }
            if (statusCode === 'VOICE_INPUT_RECOVERY_FAILED') {
                window.dispatchEvent(new CustomEvent('voice-input-recovery-failed', { detail: statusDetails || {} }));
                return;
            }
            if (statusCode === 'VOICE_INPUT_LEASE_RESYNC_REQUIRED') {
                // 仅采集中的窗口重发 lease 快照；非采集窗口忽略，避免多窗口互相覆盖
                if (S.isRecording === true
                    && window.appAudioCapture
                    && typeof window.appAudioCapture.sendVoiceInputControlState === 'function') {
                    window.appAudioCapture.sendVoiceInputControlState(true);
                }
                return;
            }

            if (statusCode === 'ASR_AUDIO_PREPROCESSING_FAILED') {
                // Same class of failure as BLOCKED and the terminal
                // ASR_INDEPENDENT_* codes: the backend pins the route
                // to blocked for the rest of the session. But this code
                // rides neither channel — _fail_voice_input_pipeline
                // never reaches _handle_independent_asr_error (the only
                // BLOCKED emitter) and the code carries no
                // ASR_INDEPENDENT_ prefix — so without this branch it
                // is the one status that says "route dead" while the
                // microphone keeps running.
                tearDownBlockedVoiceRoute();
                if (typeof window.showStatusToast === 'function') {
                    window.showStatusToast(
                        window.t ? window.t('microphone.audioPreprocessingFailed') : 'Microphone audio processing failed. Voice input has stopped for this session. Please start a new voice session.',
                        5000
                    );
                }
                return;
            }

            if (statusCode && statusCode.indexOf('ASR_INDEPENDENT_') === 0) {
                var statusSessionEpoch = statusDetails && statusDetails.session_epoch;
                if (statusSessionEpoch != null
                        && S.voiceSessionEpoch != null
                        && Number(statusSessionEpoch) < Number(S.voiceSessionEpoch)) {
                    return;
                }
                if (statusCode === 'ASR_INDEPENDENT_FAILED'
                        || statusCode === 'ASR_INDEPENDENT_PROVIDER_UNAVAILABLE') {
                    var statusLeaseGeneration = statusDetails && statusDetails.lease_generation;
                    if (statusLeaseGeneration == null
                            || S.voiceInputCurrentLeaseGeneration == null
                            || Number(statusLeaseGeneration)
                                !== Number(S.voiceInputCurrentLeaseGeneration)) {
                        return;
                    }
                }
                var asrProvider = (statusDetails && statusDetails.provider) || '';
                S.independentAsrProvider = asrProvider;
                if (statusSessionEpoch != null) {
                    S.voiceSessionEpoch = statusSessionEpoch;
                }
                if (statusCode === 'ASR_INDEPENDENT_READY') {
                    clearLocalAsrPreparingNotice({ preserveVoiceToast: true });
                    var wasIndependentAsrActive = S.independentAsrActive === true;
                    S.independentAsrActive = true;
                    S.voiceInputRouteBlocked = false;
                    if (S.gameRouteActive === true) {
                        setGameVoiceTranscriptionState({
                            transcription_mode: 'independent_asr',
                            provider: asrProvider,
                            ready: true,
                            reason: 'asr_ready'
                        });
                    }
                    // Background reconnect/warm-idle wake only refreshes
                    // routing. Recovery has its own VOICE_INPUT_READY toast.
                    if (!wasIndependentAsrActive && typeof window.showStatusToast === 'function') {
                        window.showStatusToast(
                            window.t ? window.t('microphone.independentAsrActive', { providerKey: asrProvider || 'unknown' }) : ('Independent ASR active: ' + asrProvider),
                            3000
                        );
                    }
                    return;
                }
                if (statusCode === 'ASR_INDEPENDENT_DISABLED') {
                    removeExternalAsrPreview();
                    S.independentAsrActive = false;
                    // Healthy native route: nothing is fail-closed.
                    S.voiceInputRouteBlocked = false;
                    if (S.gameRouteActive === true) {
                        setGameVoiceTranscriptionState({
                            transcription_mode: 'native_core',
                            provider: asrProvider || S.coreApiProvider || '',
                            ready: true,
                            reason: 'native_ready'
                        });
                    }
                    return;
                }
                if (statusCode === 'ASR_INDEPENDENT_INJECTION_FAILED') {
                    return;
                }
                if (statusCode === 'ASR_INDEPENDENT_PREPARING') {
                    var preparingText = statusDetails
                        && statusDetails.reason === 'ASR_LOCAL_MODEL_RELOADING'
                        ? (window.t ? window.t('microphone.localAsrReloading') : 'Reloading the local speech recognition model, please wait.')
                        : (window.t ? window.t('microphone.localAsrPreparing') : 'Preparing local speech recognition. Please wait.');
                    S.localAsrPreparingMessage = preparingText;
                    if (typeof window.showVoicePreparingToast === 'function') {
                        window.showVoicePreparingToast(preparingText);
                    }
                    return;
                }
                if (statusCode === 'ASR_INDEPENDENT_PREPARED') {
                    var hadPreparingNotice = Boolean(S.localAsrPreparingMessage);
                    clearLocalAsrPreparingNotice({ preserveVoiceToast: true });
                    if (hadPreparingNotice && typeof window.showStatusToast === 'function') {
                        window.showStatusToast(
                            window.t ? window.t('microphone.localAsrReady') : 'Local speech recognition is ready.',
                            3000
                        );
                    }
                    return;
                }
                if (statusCode === 'ASR_INDEPENDENT_DEPENDENCY_MISSING') {
                    tearDownBlockedVoiceRoute();
                    if (typeof window.showStatusToast === 'function') {
                        window.showStatusToast(
                            window.t ? window.t('microphone.localAsrDependencyMissing') : 'Local speech recognition needs faster-whisper, which is not installed. Voice input has stopped for this session. Install it, or turn off local speech recognition, then start a new voice session.',
                            5000
                        );
                    }
                    return;
                }
                // Terminal startup failure. Same fail-closed state as a
                // runtime BLOCKED, but no lifecycle event is ever emitted
                // for it, so run the same teardown here. The per-code
                // toasts below already say the right thing.
                tearDownBlockedVoiceRoute();
                if (typeof window.showStatusToast === 'function') {
                    var reasonToastText = independentAsrReasonToastText(
                        statusDetails && statusDetails.reason
                    );
                    if (reasonToastText) {
                        window.showStatusToast(reasonToastText, 8000);
                        return;
                    }
                    if (statusCode === 'ASR_INDEPENDENT_PROVIDER_UNAVAILABLE') {
                        window.showStatusToast(
                            window.t
                                ? window.t('microphone.independentAsrProviderUnavailable', { providerKey: asrProvider || 'unknown' })
                                : ((asrProvider || 'ASR') + ' is temporarily unavailable. Voice input has stopped for this session. It did not switch to another speech recognition service. Please start a new voice session later.'),
                            5000
                        );
                        return;
                    }
                    window.showStatusToast(
                        window.t ? window.t('microphone.independentAsrFallback') : 'Independent ASR unavailable. Voice input has stopped for this session. Check the independent ASR configuration, then start a new voice session.',
                        5000
                    );
                }
                return;
            }

            if (statusCode === 'TTS_CONNECTION_FAILED') {
                emitAssistantLifecycleEvent('neko-assistant-speech-unavailable', {
                    turnId: resolveAssistantLifecycleTurnId(response.turn_id),
                    code: statusCode,
                    details: statusDetails || null,
                    source: 'tts_status'
                });
            }

            if (statusCode === 'GAME_ROUTE_ENDED') {
                var shouldResumeAudio = !!(statusDetails && statusDetails.should_resume_external_on_exit);
                var realtimeRestore = statusDetails && statusDetails.realtime_restore;
                var wasRecording = !!S.isRecording;
                // Stale-event guard: a delayed GAME_ROUTE_ENDED for a previous
                // session can arrive AFTER /route/start has finalized that one
                // and activated a new session_id. Without this check the handler
                // would unconditionally clear S.gameRoute* state and tear down
                // the freshly-activated STT gate. We keep an empty current
                // session_id permissive (legacy fallback) so events that
                // genuinely lack a session_id still process.
                var endedSessionId = (statusDetails && statusDetails.session_id) || '';
                var currentSessionId = S.gameRouteSessionId || '';
                var endedRouteInstanceId = (statusDetails && statusDetails.sdk_route_instance_id) || '';
                var currentRouteInstanceId = S.gameRouteInstanceId || '';
                if (endedSessionId && currentSessionId && endedSessionId !== currentSessionId) {
                    console.log(`[GameVoiceSTT] 忽略过期的 GAME_ROUTE_ENDED | ended_session=${endedSessionId} current_session=${currentSessionId}`);
                    // Ignoring the event for OUR state is right; forgetting the
                    // identity is not. GAME_ROUTE_ENDED is only ever emitted from
                    // route finalize, so the identity in this payload is provably
                    // a dead route -- and without a tombstone a late STT gate for
                    // it can strand S.gameRouteActive = true after the current
                    // route also ends, which suppresses proactive chat and
                    // auto-goodbye until a full open/close cycle or a reload.
                    // The payload's OWN identity only: `|| current...` would
                    // tombstone the live route.
                    rememberEndedGameRouteIdentity(
                        (statusDetails && statusDetails.game_type) || '',
                        endedSessionId,
                        endedRouteInstanceId
                    );
                    return;
                }
                if (
                    (endedRouteInstanceId || currentRouteInstanceId)
                    && endedRouteInstanceId !== currentRouteInstanceId
                ) {
                    console.log(`[GameVoiceSTT] 忽略过期的 GAME_ROUTE_ENDED | ended_route=${endedRouteInstanceId} current_route=${currentRouteInstanceId}`);
                    if (endedSessionId) {
                        rememberEndedGameRouteIdentity(
                            (statusDetails && statusDetails.game_type) || '',
                            endedSessionId,
                            endedRouteInstanceId
                        );
                    }
                    return;
                }
                advanceGameRouteStateRevision();
                rememberEndedGameRouteIdentity(
                    (statusDetails && statusDetails.game_type) || S.gameRouteGameType || '',
                    endedSessionId || currentSessionId,
                    endedRouteInstanceId || currentRouteInstanceId
                );
                S.gameRouteActive = false;
                S.gameRouteGameType = '';
                S.gameRouteCharacterName = '';
                S.gameRouteSessionId = '';
                S.gameRouteInstanceId = '';
                setGameVoiceTranscriptionState({
                    transcription_mode: 'unavailable',
                    provider: '',
                    ready: false,
                    reason: 'route_inactive'
                });
                console.log(`[GameVoiceSTT] 游戏语音路由已结束 | resume=${shouldResumeAudio} recording=${wasRecording} realtime_restore=${realtimeRestore && realtimeRestore.ok === false ? realtimeRestore.reason : 'ok'}`);
                if (realtimeRestore && realtimeRestore.attempted && realtimeRestore.ok === false) {
                    console.warn('[GameVoiceSTT] 游戏退出后 Realtime 恢复未确认:', realtimeRestore.reason || 'unknown');
                }
                if (typeof window.stopGameVoiceSttGate === 'function') {
                    window.stopGameVoiceSttGate({ restoreOrdinaryMic: false });
                } else {
                    S.gameVoiceSttGateActive = false;
                    S.gameVoiceSttGameType = '';
                    S.gameVoiceSttSessionId = '';
                }
                if (shouldResumeAudio && wasRecording && !S.isMicMuted
                    && S.voiceInputRouteBlocked !== true) {
                    var micPipelineAlive = !!(S.stream && S.audioContext && S.workletNode);
                    if (!micPipelineAlive && typeof window.startMicCapture === 'function') {
                        Promise.resolve(window.startMicCapture()).catch(function (error) {
                            console.warn('[GameVoiceSTT] 游戏退出后恢复普通语音采集失败:', error);
                        });
                    }
                }
                if (S.proactiveChatWasStoppedByGameRoute && S.proactiveChatEnabled && typeof window.scheduleProactiveChat === 'function') {
                    window.scheduleProactiveChat();
                }
                S.proactiveChatWasStoppedByGameRoute = false;
                return;
            }

            if (statusCode === 'GAME_VOICE_STT_GATE_ACTIVE') {
                var incomingSttGameType = (statusDetails && statusDetails.game_type) || '';
                var incomingSttSessionId = (statusDetails && statusDetails.session_id) || '';
                var incomingSttRouteInstanceId = (
                    statusDetails && statusDetails.sdk_route_instance_id
                ) || '';
                var currentSttGameType = S.gameRouteGameType || '';
                var currentSttSessionId = S.gameRouteSessionId || '';
                var currentSttRouteInstanceId = S.gameRouteInstanceId || '';
                var staleSttGate = (
                    S.gameRouteActive === true && (
                        (incomingSttGameType && currentSttGameType
                            && incomingSttGameType !== currentSttGameType)
                        || (incomingSttSessionId && currentSttSessionId
                            && incomingSttSessionId !== currentSttSessionId)
                        || ((incomingSttRouteInstanceId || currentSttRouteInstanceId)
                            && incomingSttRouteInstanceId !== currentSttRouteInstanceId)
                    )
                ) || (
                    S.gameRouteActive !== true
                    && isRecentlyEndedGameRouteIdentity(
                        incomingSttGameType,
                        incomingSttSessionId,
                        incomingSttRouteInstanceId
                    )
                );
                if (staleSttGate) {
                    console.warn('[GameVoiceSTT] 忽略迟到的语音门禁状态:', statusDetails);
                    return;
                }
                var sttProvider = (statusDetails && statusDetails.stt_provider) || 'browser';
                var transcriptionMode = (statusDetails && statusDetails.transcription_mode) || (
                    sttProvider === 'realtime' ? 'backend_pending' : 'browser_fallback'
                );
                if (GAME_VOICE_TRANSCRIPTION_MODES.indexOf(transcriptionMode) === -1) {
                    transcriptionMode = 'unavailable';
                }
                var transcriptionProvider = (statusDetails && statusDetails.provider) || '';
                var transcriptionReady = !!(statusDetails && statusDetails.ready === true);
                advanceGameRouteStateRevision();
                S.gameRouteActive = true;
                S.gameRouteGameType = incomingSttGameType;
                S.gameRouteCharacterName = (statusDetails && statusDetails.lanlan_name) || '';
                S.gameRouteSessionId = incomingSttSessionId;
                S.gameRouteInstanceId = incomingSttRouteInstanceId || S.gameRouteInstanceId || '';
                S.gameVoiceSttGameType = incomingSttGameType;
                S.gameVoiceSttSessionId = incomingSttSessionId;
                // The route-resolution status may have arrived before
                // this game-takeover edge. Preserve that authoritative
                // verdict rather than regressing to backend_pending.
                if (transcriptionMode === 'backend_pending') {
                    if (S.independentAsrActive === true) {
                        transcriptionMode = 'independent_asr';
                        transcriptionProvider = S.independentAsrProvider || transcriptionProvider;
                        transcriptionReady = true;
                    } else if (
                        S.independentAsrProvider
                        && S.voiceInputRouteBlocked !== true
                    ) {
                        transcriptionMode = 'native_core';
                        transcriptionProvider = S.independentAsrProvider || S.coreApiProvider || transcriptionProvider;
                        transcriptionReady = true;
                    }
                }
                setGameVoiceTranscriptionState({
                    transcription_mode: transcriptionMode,
                    provider: transcriptionProvider,
                    ready: transcriptionReady,
                    reason: transcriptionReady ? 'route_ready' : 'route_resolving'
                });
                console.log(`[GameVoiceSTT] 游戏语音接管已激活 | game=${S.gameVoiceSttGameType} mode=${transcriptionMode} provider=${transcriptionProvider || sttProvider} ready=${transcriptionReady} recording=${!!S.isRecording} muted=${!!S.isMicMuted}`);
                if (S._voiceSessionInitialTimer) {
                    clearTimeout(S._voiceSessionInitialTimer);
                    S._voiceSessionInitialTimer = null;
                }
                if (typeof window.stopProactiveChatSchedule === 'function') {
                    S.proactiveChatWasStoppedByGameRoute = !!S.proactiveChatEnabled;
                    window.stopProactiveChatSchedule();
                }
                if (['backend_pending', 'native_core', 'independent_asr'].indexOf(transcriptionMode) !== -1) {
                    if (typeof window.stopGameVoiceSttGate === 'function') {
                        window.stopGameVoiceSttGate();
                    } else {
                        S.gameVoiceSttGateActive = false;
                    }
                    console.log(`[GameVoiceSTT] 使用宿主后台转写 | mode=${transcriptionMode} provider=${transcriptionProvider || 'resolving'}；继续发送普通麦克风音频，普通回复由后端丢弃`);
                    return;
                }
                S.gameVoiceSttGateActive = true;
                if (typeof window.startGameVoiceSttGate === 'function') {
                    window.startGameVoiceSttGate();
                } else {
                    console.warn('[GameVoiceSTT] startGameVoiceSttGate unavailable');
                }
                return;
            }

            if (statusCode === 'GAME_ROUTE_MEDIA_SKIPPED') {
                return;
            }

            if (statusCode === 'THEATER_SESSION_ACTIVE') {
                // 服务端兜底拒绝了普通语音启动（session_failed 已先行复位启动状态），
                // 或拒绝了普通文字/图片/头像互动；复用前端剧场守卫的同一文案，不显示原始错误码。
                var declinedInput = statusDetails && statusDetails.input_type;
                var declinedOrdinaryChat = !!declinedInput && declinedInput !== 'audio';
                if (typeof window.showStatusToast === 'function') {
                    window.showStatusToast(
                        declinedOrdinaryChat
                            ? (window.t ? window.t('theater.chatUnavailable') : '小剧场演绎期间暂不支持普通对话')
                            : (window.t ? window.t('theater.voiceUnavailable') : '小剧场演绎期间暂不支持语音对话'),
                        3500
                    );
                }
                return;
            }

            var isGoodbyeActive = (window.live2dManager && window.live2dManager._goodbyeClicked) || (window.vrmManager && window.vrmManager._goodbyeClicked) || (window.mmdManager && window.mmdManager._goodbyeClicked);
            if (statusCode === 'CHARACTER_LEFT') {
                window.dispatchEvent(new CustomEvent('neko:character-left', { detail: response }));
            }
            if ((S.isSwitchingMode || isGoodbyeActive || S._suppressCharacterLeft) && (statusCode === 'CHARACTER_LEFT' || response.message.includes('已离开'))) {
                S._suppressCharacterLeft = false;
                console.log(window.t('console.modeSwitchingIgnoreLeft'));
                return;
            }

            var criticalErrorCodes = ['SESSION_START_CRITICAL', 'MEMORY_SERVER_CRASHED', 'API_KEY_REJECTED', 'API_RATE_LIMIT_SESSION', 'ERROR_1007_ARREARS', 'AGENT_QUOTA_EXCEEDED', 'RESPONSE_TIMEOUT', 'CONNECTION_TIMEOUT', 'API_POLICY_VIOLATION', 'API_POLICY_VIOLATION_PARTIAL'];
            var isCriticalError = statusCode && criticalErrorCodes.indexOf(statusCode) !== -1;
            if (isCriticalError) {
                console.log(window.t('console.seriousErrorHidePreparing'));
                if (typeof window.hideVoicePreparingToast === 'function') window.hideVoicePreparingToast();
            }

            var translatedMessage = window.translateStatusMessage ? window.translateStatusMessage(response.message) : response.message;
            if (!statusCode && response.message_key === 'companionSession.gameHandbook.hintNotSaved') {
                try {
                    // Read only the active locale. The global translator may fall back to
                    // Chinese when this window's bundle or key is missing.
                    const locale = window.i18n;
                    const retryText = locale?.language
                        && locale.getResource?.(locale.language, 'translation', response.message_key);
                    if (typeof retryText === 'string' && retryText.trim() && retryText !== response.message_key) {
                        translatedMessage = retryText;
                    }
                } catch (_) {
                    // The original text remains available while locale resources load.
                }
            }

            var policyViolationCodes = ['API_POLICY_VIOLATION', 'API_POLICY_VIOLATION_PARTIAL'];
            var isPolicyViolation = statusCode && policyViolationCodes.indexOf(statusCode) !== -1;
            // TTS 水印提示需要更长显示时间和更高优先级，避免被后续消息覆盖
            var stickyInfoCodes = ['TTS_WATERMARK_DETECTED'];
            var isStickyInfo = statusCode && stickyInfoCodes.indexOf(statusCode) !== -1;
            var highPriorityInfoCodes = ['FREE_API_AUTO_CLOSE_VOICE'];
            var isHighPriorityInfo = statusCode && highPriorityInfoCodes.indexOf(statusCode) !== -1;
            var summaryAlertCodes = [
                'MEMORY_SUMMARY_CONFIG_ERROR',
                'MEMORY_SUMMARY_FAILED_REPEATEDLY',
                'MEMORY_SUMMARY_HARD_CAP_TRIMMED'
            ];
            var isSummaryAlert = statusCode && summaryAlertCodes.indexOf(statusCode) !== -1;
            if (isHighPriorityInfo) {
                S._lastAutoCloseMicToastAt = Date.now();
            }

            if (typeof window.showStatusToast === 'function') window.showStatusToast(
                translatedMessage,
                (isPolicyViolation || isStickyInfo || isSummaryAlert) ? 8000 : (isHighPriorityInfo ? 7000 : 4000),
                {
                    important: isCriticalError,
                    priority: isStickyInfo ? 50 : (isHighPriorityInfo ? 80 : undefined),
                    kind: window.statusMessageKind ? window.statusMessageKind(response.message) : undefined
                }
            );

            if (isPolicyViolation && translatedMessage) {
                if (statusCode === 'API_POLICY_VIOLATION') {
                    S.pendingTextTurnSubmitAt = 0;
                    clearPendingRollbackForRequest(response.request_id);
                    notifyStickerTurnState();
                    clearPendingPartialPolicyStatus();
                    appendAssistantStatusMessage(translatedMessage);
                } else {
                    schedulePartialPolicyStatusMessage(translatedMessage, response.request_id);
                }
            }

            if (statusCode === 'CHARACTER_DISCONNECTED') {
                if (S.isRecording === false && !S.isTextSessionActive) {
                    if (typeof window.showStatusToast === 'function') {
                        window.showStatusToast(window.t ? window.t('app.catgirlResting', { name: window.lanlan_config.lanlan_name }) : (window.lanlan_config.lanlan_name + '正在打盹...'), 5000);
                    }
                } else if (S.isTextSessionActive) {
                    if (typeof window.showStatusToast === 'function') {
                        window.showStatusToast(window.t ? window.t('app.textChatting') : '正在文本聊天中...', 5000);
                    }
                } else {
                    // Recording mode: stop and auto-restart
                    if (typeof window.stopRecording === 'function') window.stopRecording();
                    if (typeof window.syncFloatingMicButtonState === 'function') window.syncFloatingMicButtonState(false);
                    if (typeof window.syncFloatingScreenButtonState === 'function') window.syncFloatingScreenButtonState(false);

                    if (S.socket && S.socket.readyState === WebSocket.OPEN) {
                        S.socket.send(JSON.stringify({ action: 'end_session' }));
                    }
                    if (typeof window.hideLive2d === 'function') window.hideLive2d();

                    patchSessionControls({
                        mic: { disabled: true },
                        mute: { disabled: true },
                        screen: { disabled: true },
                        stop: { disabled: true },
                        reset: { disabled: true },
                        returnSession: { disabled: true }
                    }, 'disconnect-restart-pending');

                    // Snapshot the voice-start intent this restart is acting on --
                    // HERE, where the restart is decided, not inside the callback
                    // 7.5s later. A goodbye or avatar drop during the delay goes
                    // through cancelPendingSessionStart and bumps the epoch, and a
                    // snapshot taken afterwards would read that cancellation as its
                    // own starting point and restart anyway (codex P2). Nothing
                    // between here and the callback moves the epoch on its own: the
                    // three cancelPendingSessionStart callers are all user actions.
                    //
                    // Unlike the mic-button flow this path has no
                    // ensureVoiceStartCurrent, and ownership alone cannot see an
                    // ABA -- see voiceStartEpochIsCurrent.
                    var restartVoiceEpoch = S.voiceSessionStartEpoch;
                    // ...and the claim count with it. Until the callback claims, it
                    // has no owner token to compare against, and a whole text
                    // session can be started AND finished inside the 7.5s: by the
                    // time we look, its resolver is gone, and text never moves the
                    // epoch. Only the claim count still remembers it (codex P2).
                    var restartClaimSeq = window.sessionStartClaimSeq();

                    setTimeout(async function () {
                        var restartStartOwner: unknown | null = null;
                        var openingMicrophone = false;

                        // Every point where this flow resumes from an await asks the
                        // same question, and asking only part of it is how round
                        // after round of this bug survived: ownership cannot see a
                        // cancel-and-clear (the slot is back to empty), and the
                        // epoch cannot see a TEXT takeover (text starts never mint
                        // one). Returns true when this restart must stand down.
                        //
                        // Before the claim there is no owner token to compare
                        // against, so the snapshot taken at scheduling time stands
                        // in: it catches a text session that both started and
                        // finished during the delay, which leaves nothing else
                        // behind. After the claim the owner's own sequence carries
                        // the same fact.
                        function restartMustStandDown() {
                            var owned = !!restartStartOwner;
                            var takenOver = owned
                                ? window.sessionStartSuperseded(restartStartOwner)
                                : window.sessionStartsSince(restartClaimSeq);
                            if (takenOver
                                    || (S._pendingSessionStartMode
                                        && S._pendingSessionStartMode !== 'audio')) {
                                // Cancellation outranks the takeover: goodbye, avatar
                                // drop and character switch are the later intent and
                                // have already unwound and re-dressed the UI, so
                                // unwinding again would re-enable the mic button and
                                // unhide the composer on top of theirs (codex P2).
                                // The claim sequence cannot see it -- a cancellation
                                // clears the slot without claiming -- so it is asked
                                // here, ahead of the unwind, rather than at the end.
                                if (!window.voiceStartEpochIsCurrent(restartVoiceEpoch)) {
                                    return true;
                                }
                                // The unwind is global -- it bumps the mic
                                // generation and clears window.isMicStarting -- so
                                // running it while the newer AUDIO start (a mic
                                // press inside the ack window) is still acquiring
                                // media makes that start abandon capture and fail
                                // its own ensureVoiceStartCurrent, leaving a
                                // backend-accepted session with the mic closed
                                // (greptile P1). That start is already driving this
                                // UI; a text start is not, so there it still runs.
                                var byAudio = owned
                                    ? window.supersededByAudioStart(restartStartOwner)
                                    : window.audioStartsSince(restartClaimSeq);
                                if (!byAudio) {
                                    // Committed capture must be stopped BEFORE the
                                    // unwind: the unwind clears S.isRecording without
                                    // touching the stream, and the text
                                    // session_started teardown is gated on that very
                                    // flag, so the hardware microphone would stay
                                    // live (codex P1). notifyServer:false -- the
                                    // newer start owns the socket.
                                    if (S.isRecording === true
                                            && typeof window.stopRecording === 'function') {
                                        window.stopRecording({ notifyServer: false });
                                    }
                                    if (typeof window.abortVoiceStartForBlockedRoute === 'function') {
                                        window.abortVoiceStartForBlockedRoute();
                                    }
                                }
                                return true;
                            }
                            // Quietly: the cancel lever has already unwound the UI,
                            // and a newer mic start is driving it.
                            return !window.voiceStartEpochIsCurrent(restartVoiceEpoch);
                        }

                        try {
                            // BEFORE claiming anything. The first check used to sit
                            // after claim + start_session + ack, so a goodbye, an
                            // avatar drop or a mic press during the 7.5s delay was
                            // answered by taking the slot from whoever it belonged
                            // to, asking the backend for a session, and only then
                            // walking away -- without ending it (codex P2).
                            if (restartMustStandDown()) return;

                            var sessionStartPromise = new Promise(function (resolve, reject) {
                                // Owner token for every release in this
                                // flow; see claimSessionStart in
                                // app-state.js.
                                restartStartOwner = window.claimSessionStart('audio', (_mode: string, handoff = false) => {
                                    resolve(handoff === true);
                                }, reject);
                                // Re-arm the fail-closed latch on user
                                // intent, strictly before start_session
                                // goes out and therefore before any
                                // route verdict for it can arrive.
                                S.voiceInputRouteBlocked = false;
                                if (window.sessionTimeoutId) {
                                    clearTimeout(window.sessionTimeoutId);
                                    window.sessionTimeoutId = null;
                                }
                            });
                            // Consume the rejection up front. claimSessionStart settles the start it
                            // displaces, and that can land while this flow is still inside
                            // ensureWebSocketOpen -- before it reaches the await, and possibly before a
                            // stand-down returns without ever awaiting at all. Without a handler on the
                            // promise itself a routine takeover surfaces as an unhandledrejection and
                            // the health diagnostics log it as a runtime error. `await` below still sees
                            // the rejection: this attaches a handler, it does not swallow one.
                            sessionStartPromise.catch(function () { });

                            // The pre-claim check does not cover the reconnect below:
                            // a text send or a mic press inside it takes the slot,
                            // and sending anyway hands the backend a stale audio
                            // start_session, overwrites the shared timeout handle
                            // and leaves this flow awaiting a promise whose resolver
                            // is no longer installed -- its own owner-gated timeout
                            // returns early, so nothing settles it and no later
                            // stand-down runs. Hence the check between the two lines
                            // that follow (codex P2).
                            await ensureWebSocketOpen();
                            if (restartMustStandDown()) return;
                            S.socket.send(JSON.stringify({
                                action: 'start_session',
                                input_type: 'audio',
                                request_id: window.sessionStartRequestId(restartStartOwner)
                            }));

                            window.sessionTimeoutId = setTimeout(function () {
                                // Only for the start this timer was armed for.
                                // A displaced start is settled by claimSessionStart:
                                // the flow that displaces us clears the shared
                                // window.sessionTimeoutId in its own claim setup, so
                                // this callback would not run to do it anyway.
                                if (!window.sessionStartIsCurrent(restartStartOwner)) return;
                                if (S.sessionStartedRejecter) {
                                    var rejecter = S.sessionStartedRejecter;
                                    window.releaseSessionStart(restartStartOwner);
                                    window.sessionTimeoutId = null;

                                    if (S.socket && S.socket.readyState === WebSocket.OPEN) {
                                        S.socket.send(JSON.stringify({
                                            action: 'end_session',
                                            failed_start_request_id: window.sessionStartRequestId(restartStartOwner)
                                        }));
                                        console.log(window.t('console.autoRestartTimeoutEndSession'));
                                    }
                                    var timeoutMsg = (window.t && window.t('app.sessionTimeout')) || '\u542F\u52A8\u8D85\u65F6\uFF0C\u670D\u52A1\u5668\u53EF\u80FD\u7E41\u5FD9\uFF0C\u8BF7\u7A0D\u540E\u624B\u52A8\u91CD\u8BD5';
                                    rejecter(new Error(timeoutMsg));
                                }
                            }, 15000);

                            const duplexHandoff = await sessionStartPromise;

                            // Same takeover check as the mic-button flow
                            // (app-buttons.js): on mobile the composer stays
                            // visible during an audio session, so the user can
                            // send text inside the ack's 500ms settle window.
                            // The ack timer then leaves _pendingSessionStartMode
                            // owned by that newer text start and settles this
                            // promise anyway, and none of the guards below can
                            // see it -- the text ack changes neither
                            // voiceSessionStartEpoch nor isMicStarting, and never
                            // sets voiceInputRouteBlocked. This automatic restart
                            // would otherwise reclaim a lease onto the text
                            // session's blocked route (Codex P2).
                            //
                            // Ownership first, mode second, for the same reason as
                            // app-buttons.js: a newer AUDIO start (a mic press
                            // inside the ack window) passes `mode !== 'audio'`, and
                            // this restart would then open the microphone on top of
                            // it. Neither test subsumes the other -- the disconnect
                            // cleanup nulls the resolver but leaves the mode set --
                            // and neither sees a cancel-and-clear, which is why
                            // restartMustStandDown also asks the epoch.
                            if (restartMustStandDown()) return;

                            if (typeof window.showCurrentModel === 'function') await window.showCurrentModel();

                            // The SAME full question again, not just the epoch: this
                            // await is wide open, the disconnect path never disabled
                            // the mobile composer, and a text send inside it claims
                            // the slot without minting a voice epoch. An epoch-only
                            // recheck passes and this stale restart then opens the
                            // microphone on top of the text session and reports
                            // "restart complete" (codex P2).
                            if (restartMustStandDown()) return;

                            if (S.voiceInputRouteBlocked === true) {
                                // The rebuilt session came back fail-closed (independent
                                // ASR was enabled and failed to start). Its status ALWAYS
                                // precedes this ack — lifecycle.py runs
                                // _start_independent_asr_if_enabled before
                                // send_session_started — so this latch is THIS session's
                                // own verdict, and startMicCapture would refuse silently.
                                // Reporting "restart complete", lighting the floating mic
                                // and leaving the button row disabled would claim a live
                                // voice call with no microphone and no way back: the
                                // restart disabled mute/screen/stop/reset/return above and
                                // nothing here re-enables them. Fixed at the caller rather
                                // than inside startMicCapture, because the toast and the
                                // button row are outside it — moving the unwind there
                                // would not fix this.
                                if (typeof window.abortVoiceStartForBlockedRoute === 'function') {
                                    window.abortVoiceStartForBlockedRoute();
                                }
                                patchSessionControls({
                                    mute: { disabled: true },
                                    screen: { disabled: true },
                                    stop: { disabled: true },
                                    reset: { disabled: false },
                                    returnSession: { disabled: false }
                                }, 'disconnect-restart-blocked-route');
                                if (typeof window.syncFloatingMicButtonState === 'function') {
                                    window.syncFloatingMicButtonState(false);
                                }
                                // Let the ASR failure toast stand as the explanation.
                                return;
                            }
                            var microphoneStarted = false;
                            openingMicrophone = true;
                            if (typeof window.startMicCapture === 'function') {
                                microphoneStarted = await window.startMicCapture();
                            }
                            if (microphoneStarted !== true) {
                                // startMicCapture uses false for a benign
                                // ownership cancellation. The backend has
                                // already accepted this restart, though, so
                                // route the cancellation through the common
                                // unwind below instead of reporting success
                                // with no committed microphone pipeline.
                                var microphoneStartCancelled: Error & {microphoneStartCancelled?: boolean} = new Error('Microphone start cancelled');
                                microphoneStartCancelled.microphoneStartCancelled = true;
                                throw microphoneStartCancelled;
                            }
                            openingMicrophone = false;
                            let shareFailed = false;
                            if (S.screenCaptureStream != null && typeof window.startScreenSharing === 'function') {
                                try {
                                    await window.startScreenSharing();
                                    // The capture module also handles native permission failures
                                    // locally. A cached preview stream alone is not a live share.
                                    shareFailed = duplexHandoff === true && window.isManualScreenSharing?.() === false;
                                } catch (error) {
                                    // The recorder is already committed. A failed screen restart
                                    // cannot unwind the other window's continuing voice session.
                                    if (restartMustStandDown() || (duplexHandoff && !S.isRecording)) return;
                                    if (!duplexHandoff) throw error;
                                    shareFailed = true;
                                }
                            }

                            // The capture awaits are the last wide-open window, and
                            // the dual of the mic-button flow's post-getUserMedia
                            // check: a text takeover invalidates an in-flight mic
                            // start, but that cancellation path RETURNS rather than
                            // throws, so without this the restart lights the
                            // floating controls and reports "restart complete" over
                            // the text session (codex P2).
                            // The server can end the session while the share picker is open.
                            // Its cancellation resolves normally without changing the claim.
                            if (restartMustStandDown() || (duplexHandoff && !S.isRecording)) return;

                            if (window.live2dManager && window.live2dManager._floatingButtons) {
                                if (typeof window.syncFloatingMicButtonState === 'function') window.syncFloatingMicButtonState(true);
                                if (shareFailed || S.screenCaptureStream != null) {
                                    window.syncFloatingScreenButtonState?.(!shareFailed);
                                }
                            }

                            if (shareFailed) {
                                window.showStatusToast?.(window.t('errors.GEMINI_DUPLEX_SCREEN_RESUME_FAILED'), 5000);
                            } else if (typeof window.showStatusToast === 'function') {
                                window.showStatusToast(window.t ? window.t('app.restartComplete', { name: window.lanlan_config.lanlan_name }) : ('重启完成，' + window.lanlan_config.lanlan_name + '回来了！'), 4000);
                            }
                        } catch (error) {
                            var isMicrophoneStartCancelled = !!(
                                error && typeof error === 'object'
                                && 'microphoneStartCancelled' in error && error.microphoneStartCancelled
                            );
                            if (!isMicrophoneStartCancelled) {
                                console.error(window.t('console.restartError'), error);
                            }

                            // Only tear down THIS restart's slot.
                            if (window.sessionStartIsCurrent(restartStartOwner)) {
                                if (window.sessionTimeoutId) {
                                    clearTimeout(window.sessionTimeoutId);
                                    window.sessionTimeoutId = null;
                                }
                                window.releaseSessionStart(restartStartOwner);
                            }

                            // A takeover during any await above -- including one
                            // that caused this very error, and including
                            // ensureWebSocketOpen rejecting before the claim -- means
                            // everything below lands on somebody else: end_session
                            // would kill their session, and the failure toast plus
                            // the global recording/UI teardown would rewrite the
                            // state they are driving (codex P2). Gating the slot
                            // release alone left all of that unguarded.
                            if (restartMustStandDown()) return;

                            // Screen sharing can fail after microphone capture committed.
                            // Release the local tracks before resetting the recording flag,
                            // without sending an unscoped pause to the server.
                            if (S.isRecording && typeof window.stopRecording === 'function') {
                                window.stopRecording({ notifyServer: false });
                            }
                            if (S.socket && S.socket.readyState === WebSocket.OPEN) {
                                S.socket.send(JSON.stringify({
                                    action: 'end_session',
                                    failed_start_request_id: window.sessionStartRequestId(restartStartOwner),
                                    ...(openingMicrophone ? { capture_failed: true } : {})
                                }));
                                console.log(window.t('console.autoRestartFailedEndSession'));
                            }

                            if (typeof window.hideVoicePreparingToast === 'function') window.hideVoicePreparingToast();
                            if (!isMicrophoneStartCancelled
                                    && typeof window.showStatusToast === 'function') {
                                const reason = error && typeof error === 'object' && 'message' in error
                                    ? error.message : String(error ?? '');
                                window.showStatusToast(window.t ? window.t('app.restartFailed', { error: reason }) : ('重启失败: ' + reason), 5000);
                            }

                            patchSessionControls({
                                mic: { recording: false, active: false },
                                screen: { active: false }
                            }, 'disconnect-restart-failed-clear');

                            S.isRecording = false;
                            S.voiceChatActive = false;
                            S.voiceStartPending = false;
                            window.isRecording = false;
                            // 必须在 syncVoiceChatComposerHidden(false) 之前清掉，
                            // 否则 shouldKeepVoiceComposerHidden() 还会按"启动中"判定要求隐藏，
                            // 重启失败的输入栏会被新守卫再次压回去。
                            window.isMicStarting = false;

                            if (typeof window.syncFloatingMicButtonState === 'function') window.syncFloatingMicButtonState(false);
                            if (typeof window.syncFloatingScreenButtonState === 'function') window.syncFloatingScreenButtonState(false);

                            patchSessionControls({
                                mic: { disabled: false },
                                reset: { disabled: false },
                                mute: { disabled: true },
                                screen: { disabled: true },
                                stop: { disabled: true }
                            }, 'disconnect-restart-failed-controls');
                            var ts2 = textSendButton(); if (ts2) ts2.disabled = false;
                            var ti2 = textInputBox(); if (ti2) ti2.disabled = false;
                            var ss2 = screenshotButton(); if (ss2) ss2.disabled = false;

                            var tia = document.getElementById('text-input-area');
                            if (tia) tia.classList.remove('hidden');
                            if (typeof window.syncVoiceChatComposerHidden === 'function') window.syncVoiceChatComposerHidden(false);
                        }
                    }, 7500);
                }
            }
        },
    } satisfies WsHandlers;
}
