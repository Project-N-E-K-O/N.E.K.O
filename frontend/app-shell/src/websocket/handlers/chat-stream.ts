import type { WebSocketServices } from '../services';
import type { Payload, WsFrame, WsHandlers } from '../types';

type FaceOrigin = 'chat' | 'avatar' | 'proactive' | 'system' | 'mirror' | 'other';

// 镜像也会经 send_character_response 拿到 chat 标记。两个元数据入口都要检查，
// 但对表情层只公布来源枚举，不转发原始记录、控制器事件或身份信息。
function faceOrigin(response: WsFrame<'assistant_response'>): FaceOrigin | undefined {
    const metadata = [response.meta, response.metadata];
    if (metadata.some(m => m?.mirror || m?.game_route || m?.source === 'game_route'
            || m?.source === 'neko_visit')) return 'mirror';
    if (metadata.some(m => m?.passthrough || m?.kind === 'new_user_icebreaker')) return 'other';
    // 后台回调经角色口吻转述时也可能有 chat 原文。只认这一分片携带的来源。
    if ('assistant_initiated' in response && response.assistant_initiated === true) return 'proactive';

    // 旧服务端和仅口播的摘要分片可能没有来源。不能凭消息类型推断是聊天。
    const proof = 'chat_original_source' in response ? response.chat_original_source : undefined;
    const origin = proof && typeof proof === 'object' && 'origin' in proof ? proof.origin : undefined;
    if (metadata.some(m => m?.source != null && m.source !== origin)) return 'other';
    if (origin === 'chat' || origin === 'avatar' || origin === 'proactive' || origin === 'system') return origin;
    return proof === undefined ? undefined : 'other';
}

export function createChatStreamHandlers(services: WebSocketServices) {
    const { window, S } = services;
    const {
        isVisitAssistantMirrorResponse, resolveAssistantRequestId, normalizeAssistantTurnId,
        getRenderableAssistantChunkText, ensureAssistantTurnStarted, clearPendingUserActivityCancel,
        logAssistantLifecycle, emitAssistantSpeechCancel, clearPendingAssistantTurnStart,
        clearPendingPartialPolicyStatus, appendAssistantStatusMessage,
    } = services.assistant;

    return {
        // 所有厂商的助手回复流都走这个类型。
        assistant_response(response) {
            // 串门期间普通会话可能已关闭，但邀请询问、自家猫娘台词、回家仪式语
            // 和复盘语都通过正式助手消息链路送达。仅按完整的服务端 mirror 身份
            // 放行这些串门回复；suppression 锁不解除，其他迟到回复仍会被丢弃。
            if (S.suppressAssistantStreamUntilNextSession
                    && !isVisitAssistantMirrorResponse(response)) {
                console.log('[App] discard assistant chunk after session ended by server');
                return;
            }
            var isNewMessage = response.isNewMessage || false;
            // 表情层（static/live2d/face）按句理解要读的文字；只派发，不改原有流程。
            // 回合建立之后再派发，带上确定的回合 ID（没有 turn_id 的回复会在这里生成 local-*）
            var dispatchFaceText = function (turnId: unknown) {
                if (typeof response.text !== 'string' || !response.text) return;
                // 串门台词已经在 visit_line_delta 口型链路演过，聊天栏镜像不再进表情时间轴
                var meta = response.meta !== undefined ? response.meta : response.metadata;
                if (meta?.kind === 'visit_line' && isVisitAssistantMirrorResponse(response)) return;
                try {
                    const origin = faceOrigin(response);
                    window.dispatchEvent(new CustomEvent('neko-assistant-text-delta', {
                        detail: {
                            text: response.text,
                            turnId: turnId || null,
                            isNewMessage: isNewMessage,
                            ttsEnabled: response.tts_enabled !== false,
                            uiEnabled: response.ui_enabled !== false,
                            ...(origin !== undefined ? { origin } : {})
                        }
                    }));
                } catch (_) { }
            };
            var hasStreamRoutingMeta = typeof response.ui_enabled === 'boolean'
                || typeof response.tts_enabled === 'boolean'
                || typeof response.tts_cutover === 'boolean'
                || Array.isArray(response.delivery_ids);
            var isTtsOnlyChunk = response.ui_enabled === false && response.tts_enabled === true;
            if (isTtsOnlyChunk) {
                dispatchFaceText(S.assistantTurnId || normalizeAssistantTurnId(response.turn_id));
                if (typeof window.appendMessage === 'function') {
                    window.appendMessage(response.text, 'assistant', false, {
                        ui_enabled: response.ui_enabled,
                        tts_enabled: response.tts_enabled,
                        tts_cutover: response.tts_cutover,
                        turn_id: response.turn_id,
                        delivery_ids: response.delivery_ids
                    });
                }
                return;
            }
            // Ordinary responses historically expose lifecycle metadata as
            // `meta`, while mirror responses (including game dialogue) use
            // `metadata`. Preserve the legacy field when present, but let
            // mirror turns carry their session identity into turn-start.
            var assistantResponseMeta = response.meta !== undefined
                ? response.meta
                : response.metadata;
            var hasStructuredResponseBlocks = Array.isArray(response.blocks)
                && response.blocks.length > 0;
            // 串门台词已在 visit_line_delta 口型链路播放，聊天栏镜像不再重演。
            var usesVisitMouth = assistantResponseMeta?.kind === 'visit_line'
                && isVisitAssistantMirrorResponse(response);
            if (response.metadata && response.metadata.game_route) {
                var gameMeta = response.metadata.game_route;
                var gameEvent = gameMeta.event || {};
                console.log(`[GameMirror] 主聊天栏收到游戏台词 | game=${gameMeta.game_type || '-'} session=${gameMeta.session_id || '-'} kind=${gameEvent.kind || '-'} round=${gameEvent.round || '-'} source=${response.metadata.source || '-'}`);
            }
            // adapter 用 startNewSegment 抽象统一把每段独立 utterance 处理
            // （path A: isNewMessage=true 多 response item；path B: turn_end
            // 后的 late continuation, sealed && !isNewMessage）。lifecycle
            // 这边也对偶：两条路径都重置 assistantTurn lifecycle 并 emit
            // 新的 neko-assistant-turn-start，让 avatar-reaction-bubble /
            // subtitle / audio-playback 等 listeners 都拿到独立通知。
            //
            // path B 尤其关键：avatar-reaction-bubble 的 handleTurnEnd 在
            // text-only 段会 schedule fallback hide 定时器，没新 turn-start
            // 取消的话 seg2 typing 期间表情气泡会被隐掉。
            var turnPipelineSnap = (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.getSnapshot === 'function')
                ? window.AssistantTurnPipeline.getSnapshot()
                : null;
            var sealedContinuation = !isNewMessage && !!(turnPipelineSnap && turnPipelineSnap.endSealed);
            if (isNewMessage) {
                // voice chat 中，AI 新消息到来时若上一条人类消息为纯空白则替换为 ...
                // 仅 isNewMessage 走这条 voice-msg fix，sealed continuation
                // 是同 dialog turn 延续，无新用户语音消息要修。
                if (S.lastVoiceUserMessage && S.lastVoiceUserMessage.isConnected &&
                    !S.lastVoiceUserMessage.textContent.trim()) {
                    S.lastVoiceUserMessage.textContent = '...';
                }
                S.lastVoiceUserMessage = null;
                S.lastVoiceUserMessageTime = 0;
            }
            var assistantResponseRequestId = resolveAssistantRequestId(response.request_id, assistantResponseMeta);
            if (isNewMessage || sealedContinuation) {
                S.assistantTurnId = null;
                if (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.setTurnId === 'function') {
                    window.AssistantTurnPipeline.setTurnId(null);
                }
                S.assistantTurnRequestId = assistantResponseRequestId || null;
                S.assistantPendingTurnServerId = normalizeAssistantTurnId(response.turn_id);
                S.assistantTurnAwaitingBubble = true;
            } else if (!S.assistantTurnRequestId && assistantResponseRequestId) {
                S.assistantTurnRequestId = assistantResponseRequestId;
            }
            if (!S.assistantTurnId
                    && S.assistantTurnAwaitingBubble
                    && (getRenderableAssistantChunkText(response.text)
                        || hasStructuredResponseBlocks)) {
                // 桌面壳 forge-dropper 按字符串精确匹配 assistant_response_first_chunk /
                // assistant_response_visible_bubble 这两个来源标签，决定能否掉落。
                ensureAssistantTurnStarted(
                    'assistant_response_first_chunk',
                    response.turn_id,
                    assistantResponseMeta,
                    response.request_id
                );
            }
            dispatchFaceText(S.assistantTurnId || normalizeAssistantTurnId(response.turn_id));
            var createdVisibleBubble = false;
            if (typeof window.appendMessage === 'function') {
                if (hasStructuredResponseBlocks && !hasStreamRoutingMeta) {
                    createdVisibleBubble = window.appendMessage(
                        response.text,
                        'assistant',
                        isNewMessage,
                        { blocks: response.blocks }
                    ) === true;
                } else if (hasStructuredResponseBlocks || hasStreamRoutingMeta || usesVisitMouth) {
                    var appendOpts: Payload = {};
                    if (usesVisitMouth) appendOpts.skipMutedLipSync = true;
                    if (hasStructuredResponseBlocks) appendOpts.blocks = response.blocks;
                    if (typeof response.ui_enabled === 'boolean') appendOpts.ui_enabled = response.ui_enabled;
                    if (typeof response.tts_enabled === 'boolean') appendOpts.tts_enabled = response.tts_enabled;
                    if (typeof response.tts_cutover === 'boolean') appendOpts.tts_cutover = response.tts_cutover;
                    if (response.turn_id) appendOpts.turn_id = response.turn_id;
                    if (Array.isArray(response.delivery_ids)) appendOpts.delivery_ids = response.delivery_ids;
                    createdVisibleBubble = window.appendMessage(
                        response.text,
                        'assistant',
                        isNewMessage,
                        appendOpts
                    ) === true;
                } else {
                    createdVisibleBubble = window.appendMessage(response.text, 'assistant', isNewMessage) === true;
                }
            }
            if (createdVisibleBubble && response.request_id) {
                if (window.reactChatWindowHost && typeof window.reactChatWindowHost.clearPendingRollbackDraft === 'function') {
                    window.reactChatWindowHost.clearPendingRollbackDraft(response.request_id);
                }
                if (window._lastSubmittedRequestId === response.request_id) {
                    window._lastSubmittedText = '';
                    window._lastSubmittedRequestId = '';
                }
            }
            if (!S.assistantTurnId && S.assistantTurnAwaitingBubble && createdVisibleBubble) {
                ensureAssistantTurnStarted(
                    'assistant_response_visible_bubble',
                    response.turn_id,
                    assistantResponseMeta,
                    response.request_id
                );
            }
            if (response.turn_id) {
                window.assistantReplyCurrentTurnId = response.turn_id;
                // 如果有暂存的主动搭话附件，立即展示
                if (window.appProactive && typeof window.appProactive._flushProactiveAttachments === 'function') {
                    window.appProactive._flushProactiveAttachments(response.turn_id);
                }
            }
        },

        // -------- response_discarded --------
        response_discarded(response, _thisSocket) {
            clearPendingUserActivityCancel();
            window.invalidatePendingMusicSearch();
            if (S.suppressAssistantStreamUntilNextSession) {
                logAssistantLifecycle('response_discarded_suppressed_after_session_end', {
                    reason: response.reason,
                    willRetry: !!response.will_retry
                });
                return;
            }
            if (!response.will_retry) {
                var pipelineTurnId = (window.AssistantTurnPipeline
                    && typeof window.AssistantTurnPipeline.getSnapshot === 'function')
                    ? (window.AssistantTurnPipeline.getSnapshot().turnId || null)
                    : null;
                var rawCancelledTurnId = S.assistantTurnId
                    || S.assistantPendingTurnServerId
                    || S.assistantSpeechActiveTurnId
                    || pipelineTurnId;
                var cancelledTurnId = rawCancelledTurnId ? String(rawCancelledTurnId).trim() : '';
                if (cancelledTurnId) {
                    S.assistantTurnSettledId = cancelledTurnId;
                }
                if (_thisSocket && S.isSwitchingCatgirl) {
                    _thisSocket._nekoDroppedTurnTerminal = true;
                }
                try {
                    window.dispatchEvent(new CustomEvent('neko:assistant-response-cancelled', {
                        detail: {
                            reason: response.reason || 'response-discarded',
                            requestId: resolveAssistantRequestId(response.request_id, response.meta),
                            turnId: cancelledTurnId || null
                        }
                    }));
                } catch (_) {}
            }
            emitAssistantSpeechCancel('response_discarded');
            S.assistantTurnId = null;
            S.assistantTurnRequestId = null;
            clearPendingAssistantTurnStart();
            // will_retry 时后端会再发一次 LLM 请求，对外仍然是"这一轮还在跑"——
            // 但上面的 clearPendingAssistantTurnStart 已经把 awaitingBubble /
            // pendingTextTurnSubmitAt 都清零了。重新写一次时间戳，让
            // isAssistantTextResponseInFlight() 在 retry 的下一个 first-chunk
            // 到来前保持 true，否则切语音那条等待循环会过早 resolve 然后
            // end_session 把 retry 的 LLM 流又掐掉。
            if (response.will_retry) {
                S.pendingTextTurnSubmitAt = Date.now();
            }
            var attempt = response.attempt || 0;
            var maxAttempts = response.max_attempts || 0;
            console.log('[Discard] AI回复被丢弃 reason=' + response.reason + ' attempt=' + attempt + '/' + maxAttempts + ' retry=' + response.will_retry);

            clearPendingPartialPolicyStatus();
            if (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.discardCurrentTurn === 'function') {
                window.AssistantTurnPipeline.discardCurrentTurn();
            }
            window.assistantReplyCurrentTurnId = null;

            // 推进 epoch 并清空入站音频队列，防止在途 TTS blob 被消费播放
            S.incomingAudioEpoch += 1;
            S.incomingAudioBlobQueue = [];
            S.pendingAudioChunkMetaQueue = [];

            (async function () {
                if (typeof window.clearAudioQueue === 'function') await window.clearAudioQueue();
            })();

            // Check the discard code:
            //   RESPONSE_TOO_LONG          — reroll exhausted with no recoverable
            //                                sentence-end. UI rolls back the user's
            //                                input so they can retry.
            //   RESPONSE_LENGTH_TRUNCATED  — reroll exhausted but text was salvaged
            //                                by truncating to the last sentence-end;
            //                                the truncated text arrives via the
            //                                normal assistant_response stream, so we
            //                                must NOT rollback the input here.
            var _isResponseTooLong = false;
            var _isLengthTruncated = false;
            var _discardErrorCode = '';
            if (!response.will_retry && response.message) {
                try {
                    var _pdm = typeof response.message === 'string' ? JSON.parse(response.message) : response.message;
                    if (_pdm && typeof _pdm.code === 'string') {
                        _discardErrorCode = _pdm.code;
                        if (_pdm.code === 'RESPONSE_TOO_LONG') _isResponseTooLong = true;
                        else if (_pdm.code === 'RESPONSE_LENGTH_TRUNCATED') _isLengthTruncated = true;
                    }
                } catch (_) { /* ignore */ }
            }

            if (_isResponseTooLong) {
                // Suppress toast — backend sends cute text via assistant_response
                // Only rollback user input here
                if (window.reactChatWindowHost && typeof window.reactChatWindowHost.rollbackLastDraft === 'function') {
                    window.reactChatWindowHost.rollbackLastDraft(response.request_id);
                }
                var legacyInput = document.getElementById('textInputBox') as HTMLInputElement | null;
                if (legacyInput && !legacyInput.value &&
                    response.request_id && window._lastSubmittedRequestId === response.request_id &&
                    window._lastSubmittedText) {
                    legacyInput.value = window._lastSubmittedText;
                    window._lastSubmittedText = '';
                    window._lastSubmittedRequestId = '';
                }
            } else if (_isLengthTruncated) {
                // Suppress toast / error bubble. Keep the user's input cleared
                // (truncated answer is a valid completion, no retry needed).
                if (window.reactChatWindowHost && typeof window.reactChatWindowHost.clearPendingRollbackDraft === 'function') {
                    window.reactChatWindowHost.clearPendingRollbackDraft(response.request_id);
                }
                if (response.request_id && window._lastSubmittedRequestId === response.request_id) {
                    window._lastSubmittedText = '';
                    window._lastSubmittedRequestId = '';
                }
            } else {
                if (!response.will_retry) {
                    if (window.reactChatWindowHost && typeof window.reactChatWindowHost.clearPendingRollbackDraft === 'function') {
                        window.reactChatWindowHost.clearPendingRollbackDraft(response.request_id);
                    }
                    if (response.request_id && window._lastSubmittedRequestId === response.request_id) {
                        window._lastSubmittedText = '';
                        window._lastSubmittedRequestId = '';
                    }
                }
                var translatedDiscardMsg = (!response.will_retry && response.message && window.translateStatusMessage)
                    ? window.translateStatusMessage(response.message)
                    : response.message;
                var _isPolicyDiscard = _discardErrorCode === 'API_POLICY_VIOLATION'
                    || _discardErrorCode === 'API_POLICY_VIOLATION_PARTIAL';
                if (_isPolicyDiscard && translatedDiscardMsg) {
                    if (typeof window.hideVoicePreparingToast === 'function') window.hideVoicePreparingToast();
                    if (typeof window.showStatusToast === 'function') {
                        window.showStatusToast(translatedDiscardMsg, 8000, { important: true, kind: 'warn' });
                    }
                } else {
                    var retryMsg = window.t ? window.t('console.aiRetrying') : '猫娘链接出现异常，校准中…';
                    var failMsg = window.t ? window.t('console.aiFailed') : '猫娘链接出现异常';
                    if (typeof window.showStatusToast === 'function') {
                        window.showStatusToast(response.will_retry ? retryMsg : failMsg, 2500, { kind: response.will_retry ? 'warn' : 'error' });
                    }
                }

                if (!response.will_retry && response.message) {
                    appendAssistantStatusMessage(translatedDiscardMsg);
                }
            }
        },
    } satisfies WsHandlers;
}
