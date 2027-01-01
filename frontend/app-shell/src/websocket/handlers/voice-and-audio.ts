import type { WebSocketServices } from '../services';
import type { WsHandlers } from '../types';

export function createVoiceAndAudioHandlers(services: WebSocketServices) {
    const { window, S, C } = services;
    const { removeExternalAsrPreview, upsertExternalAsrPreview } = services.voice;
    const {
        resolveAssistantRequestId, resolveAssistantLifecycleTurnId, shouldDelayUserActivityCancel,
        logAssistantLifecycle, scheduleUserActivityCancel, applyUserActivityCancel,
        ensureAssistantTurnStarted, notifyStickerTurnState,
    } = services.assistant;
    const { patchSessionControls, screenshotButton } = services.controls;

    return {
        // -------- user_transcript_preview (independent ASR only) --------
        user_transcript_preview(response) {
            var externalPreviewText = String(response.text || '');
            var externalPreviewTurnId = String(response.asr_turn_id || '');
            if (externalPreviewText === '') {
                // 空 text 是后端的 preview-clear 信号（asr_runtime.py
                // _send_core_asr_preview_clear）：空 final 结束的轮次不会注入
                // user_transcript，唯有显式清除才能撤掉流式预览气泡；真实
                // partial 后端保证非空，不会误触发。
                // Codex P2：final 走 transcript dispatcher 的独立 worker，
                // 可能排在下一轮 partial 之后才回调，于是上一轮的清除会抹掉
                // 新一轮的气泡。按 asr_turn_id 配对：只有清除信号指向的轮次
                // 仍是屏幕上这个气泡时才移除；过期的清除直接忽略。任一侧缺
                // id（旧后端 / 轮次未 prepare）时退回无条件移除的老行为。
                var displayedPreview = S.externalAsrPreviewMessage;
                var displayedPreviewTurnId = displayedPreview
                    ? String(displayedPreview.asrTurnId || '')
                    : '';
                if (!externalPreviewTurnId || !displayedPreviewTurnId ||
                    externalPreviewTurnId === displayedPreviewTurnId) {
                    removeExternalAsrPreview();
                }
            } else {
                S.externalAsrPreviewMessage = upsertExternalAsrPreview(externalPreviewText);
                if (S.externalAsrPreviewMessage) {
                    S.externalAsrPreviewMessage.asrTurnId = externalPreviewTurnId;
                }
            }
        },

        // -------- user_transcript --------
        user_transcript(response) {
            // user_transcript 不带轮次身份（由 main_logic/core/turn.py 发出），
            // 这里无法配对，只能保持无条件移除；迟到 final 误删新一轮气泡的情况
            // 由后端在 user_transcript 之后补发该轮 preview 复原
            // （asr_runtime.py _restore_core_asr_preview_after_final）。
            removeExternalAsrPreview();
            var normalizedVoiceTranscript = String(response.text || '').trim();
            if (normalizedVoiceTranscript) {
                window.dispatchEvent(new CustomEvent('neko:user-voice-content-received', {
                    detail: {
                        requestId: resolveAssistantRequestId(response.request_id, response.meta),
                        text: normalizedVoiceTranscript,
                        source: String(response.source || 'voice'),
                        gameType: String(response.game_type || ''),
                        sessionId: String(response.session_id || ''),
                        routeInstanceId: String(response.sdk_route_instance_id || '')
                    }
                }));
            }
            // 语音转写也属于用户首次输入；这里只标记，成就仍等 AI 首次可见回复时触发
            if (window.appChat && typeof window.appChat.isFirstUserInput === 'function' && window.appChat.isFirstUserInput()) {
                window.appChat.markFirstUserInput();
                console.log(window.t('console.userFirstInputDetected'));
            }

            // 收到 transcription，清除 session 初始 5 秒计时器
            if (S._voiceSessionInitialTimer) {
                clearTimeout(S._voiceSessionInitialTimer);
                S._voiceSessionInitialTimer = null;
            }
            // 真用户语音到达 → 等同于一次"用户输入"：清退避级别 +
            // 复位语音模式无回复计数。否则连续被 preempt / 长时间没
            // 回应都不会复位 _voiceProactiveNoResponseCount，10 轮后
            // 主动搭话会被永久关闭，即使用户其实一直在讲话。
            // 跨窗口通过 BroadcastChannel 广播，让 leader 同步。
            if (typeof window.resetProactiveChatBackoff === 'function') {
                window.resetProactiveChatBackoff();
            }
            var now = Date.now();
            var shouldMerge = S.isRecording &&
                S.lastVoiceUserMessage &&
                S.lastVoiceUserMessage.isConnected &&
                (now - S.lastVoiceUserMessageTime) < C.VOICE_TRANSCRIPT_MERGE_WINDOW;

            if (shouldMerge) {
                S.lastVoiceUserMessage.textContent += response.text;
                S.lastVoiceUserMessageTime = now;
            } else {
                if (typeof window.appendMessage === 'function') {
                    window.appendMessage(response.text, 'user', true);
                }
            }
        },

        // -------- user_activity --------
        user_activity(response) {
            window.nekoActions?.input();
            const requestId = response.icebreaker_request_id;
            const icebreakerRequestId = typeof requestId === 'string' && requestId.trim() ? requestId : undefined;
            var userActivityTurnId = resolveAssistantLifecycleTurnId();
            if (shouldDelayUserActivityCancel(userActivityTurnId)) {
                logAssistantLifecycle('user_activity:delay_cancel', {
                    turnId: userActivityTurnId,
                    interruptedSpeechId: response.interrupted_speech_id || null
                });
                scheduleUserActivityCancel(userActivityTurnId, response.interrupted_speech_id || null, icebreakerRequestId);
            } else {
                logAssistantLifecycle('user_activity:immediate_cancel', {
                    turnId: userActivityTurnId,
                    interruptedSpeechId: response.interrupted_speech_id || null
                });
                applyUserActivityCancel(response.interrupted_speech_id || null, 'user_activity', icebreakerRequestId);
            }
        },

        // -------- audio_chunk --------
        audio_chunk(response) {
            if (window.DEBUG_AUDIO) {
                console.log(window.t('console.audioChunkHeaderReceived'), response);
            }
            var speechId = response.speech_id;
            var shouldSkip = false;
            var speechCorrelationId = String(response.sdk_speech_correlation_id || '');
            if (speechCorrelationId.indexOf('theater_speech_') === 0) {
                var theaterRuntime = window.nekoTheaterRuntime;
                shouldSkip = !theaterRuntime ||
                    typeof theaterRuntime.allowsSpeechCorrelation !== 'function' ||
                    !theaterRuntime.allowsSpeechCorrelation(speechCorrelationId);
            }
            if (!shouldSkip && !S.assistantTurnId && S.assistantTurnAwaitingBubble) {
                ensureAssistantTurnStarted(
                    'audio_chunk_header_fallback',
                    response.turn_id,
                    response.meta,
                    response.request_id
                );
            }
            var playbackGain = Number(response.playback_gain);
            if (!Number.isFinite(playbackGain)) playbackGain = 1;
            playbackGain = Math.max(0, Math.min(2, playbackGain));

            if (speechId && ((S.interruptedSpeechId && speechId === S.interruptedSpeechId) ||
                (window.appAudioPlayback &&
                    typeof window.appAudioPlayback.isAssistantSpeechInterrupted === 'function' &&
                    window.appAudioPlayback.isAssistantSpeechInterrupted(speechId)))) {
                if (window.DEBUG_AUDIO) {
                    console.log(window.t('console.discardInterruptedAudio'), speechId);
                }
                shouldSkip = true;
            } else if (!shouldSkip && speechId && speechId !== S.currentPlayingSpeechId) {
                if (S.pendingDecoderReset) {
                    console.log(window.t('console.newConversationResetDecoder'), speechId);
                    S.decoderResetPromise = (async function () {
                        if (typeof window.resetOggOpusDecoder === 'function') {
                            await window.resetOggOpusDecoder();
                        }
                        S.pendingDecoderReset = false;
                    })();
                } else {
                    S.pendingDecoderReset = false;
                }
                S.currentPlayingSpeechId = speechId;
                S.activeAudioSpeechGenerationId = speechId;
                S.currentPlayingSpeechCorrelationId = String(
                    response.sdk_speech_correlation_id || ''
                );
                S.interruptedSpeechId = null;
                notifyStickerTurnState();
            } else if (!shouldSkip && speechId && response.sdk_speech_correlation_id) {
                S.currentPlayingSpeechCorrelationId = String(
                    response.sdk_speech_correlation_id
                );
                if (!S.activeAudioSpeechGenerationId) {
                    S.activeAudioSpeechGenerationId = speechId;
                    notifyStickerTurnState();
                }
            }

            S.pendingAudioChunkMetaQueue.push({
                speechId: speechId || S.currentPlayingSpeechId || null,
                turnId: resolveAssistantLifecycleTurnId(response.turn_id),
                shouldSkip: shouldSkip,
                playbackGain: playbackGain,
                epoch: S.incomingAudioEpoch,
                receivedAt: Date.now()
            });
            logAssistantLifecycle('ws:audio_chunk_header', {
                speechId: speechId || S.currentPlayingSpeechId || null,
                turnId: resolveAssistantLifecycleTurnId(response.turn_id),
                shouldSkip: shouldSkip,
                playbackGain: playbackGain,
                epoch: S.incomingAudioEpoch
            });
            if (window.appAudioPlayback &&
                typeof window.appAudioPlayback.schedulePendingAudioMetaStallCheck === 'function') {
                window.appAudioPlayback.schedulePendingAudioMetaStallCheck();
            }
            // 记下 speech_id 属于哪一轮：随后的 audio_done 只带 speech_id，
            // 音频通道上从来没有服务端权威的 turn_id。
            if (!shouldSkip && window.appAudioPlayback &&
                typeof window.appAudioPlayback.rememberAssistantAudioSpeechTurn === 'function') {
                window.appAudioPlayback.rememberAssistantAudioSpeechTurn(
                    speechId || S.currentPlayingSpeechId || null,
                    resolveAssistantLifecycleTurnId(response.turn_id),
                    response.audio_done_timeout_ms
                );
            }
            S.skipNextAudioBlob = false;
        },

        // -------- audio_done（本 speech 的音频流已关闭，权威结束信号）--------
        // 后端 TTS worker / realtime provider 看得到"这一轮不会再有音频"，
        // 前端看不到（阵间空档和真结束同构）。收到即可放行收尾；漏发时
        // 由 app-audio-playback 的 give-up 计时器兜底。
        audio_done(response) {
            logAssistantLifecycle('ws:audio_done', {
                speechId: response.speech_id || null
            });
            if (!response.speech_id || S.activeAudioSpeechGenerationId === response.speech_id) {
                S.activeAudioSpeechGenerationId = null;
            }
            notifyStickerTurnState();
            // 按 speech_id 的附加派发（串门 pacer 据此判一行的结束标记，
            // docs/design/visit-infrastructure.md §4.5 visit_speech_progress）；播放器逻辑不变
            try {
                window.dispatchEvent(new CustomEvent('neko-audio-stream-closed', {
                    detail: { speechId: response.speech_id || null }
                }));
            } catch (_) { /* noop */ }
            if (window.appAudioPlayback &&
                typeof window.appAudioPlayback.noteAssistantAudioStreamClosed === 'function') {
                window.appAudioPlayback.noteAssistantAudioStreamClosed(response.speech_id);
            }
        },

        // -------- game_route_speech_cancel --------
        // Route teardown may happen after the backend has finished
        // producing audio while the browser still has decoded or
        // scheduled chunks. The correlation id is request-unique: a
        // delayed cancel cannot clear newer ordinary/game speech.
        game_route_speech_cancel(response) {
            var cancelledCorrelationId = String(
                response.sdk_speech_correlation_id || ''
            );
            if (
                cancelledCorrelationId
                && cancelledCorrelationId === S.currentPlayingSpeechCorrelationId
            ) {
                logAssistantLifecycle('ws:game_route_speech_cancel', {
                    speechId: S.currentPlayingSpeechId || null,
                    correlationId: cancelledCorrelationId
                });
                applyUserActivityCancel(
                    S.currentPlayingSpeechId || null,
                    'game_route_end'
                );
            }
        },

        // -------- cozy_audio --------
        cozy_audio(response) {
            console.log(window.t('console.newAudioHeaderReceived'));
            var isNewMsg = response.isNewMessage || false;
            if (isNewMsg) {
                (async function () {
                    if (typeof window.clearAudioQueue === 'function') await window.clearAudioQueue();
                })();
            }
            if (response.format === 'base64') {
                if (typeof window.handleBase64Audio === 'function') {
                    window.handleBase64Audio(response.audioData, isNewMsg);
                }
            }
        },

        // -------- screen_share_error --------
        screen_share_error(response) {
            var translatedMsg = window.translateStatusMessage ? window.translateStatusMessage(response.message) : response.message;
            if (typeof window.showStatusToast === 'function') window.showStatusToast(translatedMsg, 4000, { kind: 'error' });

            if (typeof window.teardownScreenSharing === 'function') window.teardownScreenSharing();

            if (S.screenCaptureStream) {
                S.screenCaptureStream.getTracks().forEach(function (track: MediaStreamTrack) { track.stop(); });
                S.screenCaptureStream = null;
            }

            if (S.isRecording) {
                patchSessionControls({
                    mic: { disabled: true },
                    mute: { disabled: false },
                    screen: { disabled: false },
                    stop: { disabled: true },
                    reset: { disabled: false }
                }, 'screen-share-error');
            } else if (S.isTextSessionActive) {
                var ss = screenshotButton(); if (ss) ss.disabled = false;
            }
        },
    } satisfies WsHandlers;
}
