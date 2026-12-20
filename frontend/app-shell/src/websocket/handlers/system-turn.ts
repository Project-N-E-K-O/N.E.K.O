import type { WebSocketServices } from '../services';
import type { WsHandlers } from '../types';

export function createSystemTurnHandlers(services: WebSocketServices) {
    const { window, S } = services;
    const {
        clearPendingRollbackForRequest, clearPendingPartialPolicyStatusForRequest,
        clearPendingAssistantTurnStart, logAssistantLifecycle, flushRealisticBufferOnTurnEnd,
        ensureAssistantTurnStarted, resolveAssistantLifecycleTurnId, emitAssistantLifecycleEvent,
        resolveAssistantRequestId, notifyStickerTurnState, finalizeAssistantTurn,
        isVisitAssistantMirrorResponse, isNewUserIcebreakerMirrorTurnEnd,
    } = services.assistant;

    return {
        // -------- system turn abandoned --------
        // The reply to this request was interrupted: release only what was
        // held for that request (rollback draft, last-submitted marker,
        // deferred partial policy notice).
        // Never seal a bubble here; the interrupting turn owns the current one.
        system(response) {
            if (response.data === 'turn abandoned') {
                clearPendingRollbackForRequest(response.request_id);
                clearPendingPartialPolicyStatusForRequest(response.request_id);

            // -------- system turn end (agent_callback — no proactive chat) --------
            } else if (response.data === 'turn end agent_callback') {
                if (S.suppressAssistantStreamUntilNextSession) {
                    console.log('[App] discard assistant turn_end after session ended by server');
                    clearPendingRollbackForRequest(response.request_id);
                    clearPendingAssistantTurnStart();
                    return;
                }
                clearPendingRollbackForRequest(response.request_id);
                console.log('[WS] turn end (agent_callback) - skipping proactive chat schedule');
                logAssistantLifecycle('ws:turn_end_agent_callback:received');
                try {
                    flushRealisticBufferOnTurnEnd();
                } catch (e3) {
                    console.warn('[WS] turn end agent_callback flush failed:', e3);
                }
                if (!S.assistantTurnId && S.assistantTurnAwaitingBubble) {
                    ensureAssistantTurnStarted(
                        'turn_end_agent_callback_fallback',
                        undefined,
                        response.meta,
                        response.request_id
                    );
                }
                var agentCallbackTurnId = resolveAssistantLifecycleTurnId();
                if (agentCallbackTurnId) {
                    logAssistantLifecycle('ws:turn_end_agent_callback:emit', {
                        turnId: agentCallbackTurnId
                    });
                    emitAssistantLifecycleEvent('neko-assistant-turn-end', {
                        turnId: agentCallbackTurnId,
                        requestId: resolveAssistantRequestId(response.request_id, response.meta),
                        source: 'turn_end_agent_callback',
                        meta: response.meta
                    });
                } else {
                    logAssistantLifecycle('ws:turn_end_agent_callback:clear_pending');
                }
                clearPendingAssistantTurnStart();
                S.assistantTurnRequestId = null;
                notifyStickerTurnState();

                // 主动消息 / 热切换回调也产生了 AI 文本（来自 send_character_response），
                // 与正常 'turn end' 走同一套收尾（emotion + 字幕）。不在此调
                // scheduleProactiveChat（见上方
                // "skipping proactive chat schedule"），防 proactive 自触发。
                finalizeAssistantTurn(agentCallbackTurnId, { enableReactions: false });

            // -------- system turn end --------
            } else if (response.data === 'turn end') {
                if (S.suppressAssistantStreamUntilNextSession
                        && !isVisitAssistantMirrorResponse(response)) {
                    console.log('[App] discard assistant turn_end after session ended by server');
                    clearPendingRollbackForRequest(response.request_id);
                    clearPendingAssistantTurnStart();
                    return;
                }
                clearPendingRollbackForRequest(response.request_id);
                console.log(window.t('console.turnEndReceived'));
                logAssistantLifecycle('ws:turn_end:received');
                // Flush remaining buffer
                try {
                    flushRealisticBufferOnTurnEnd();
                } catch (e3) {
                    console.warn(window.t('console.turnEndFlushFailed'), e3);
                }
                if (!S.assistantTurnId && S.assistantTurnAwaitingBubble) {
                    ensureAssistantTurnStarted(
                        'turn_end_fallback',
                        undefined,
                        response.meta,
                        response.request_id
                    );
                }
                var assistantTurnId = resolveAssistantLifecycleTurnId();
                if (assistantTurnId) {
                    logAssistantLifecycle('ws:turn_end:emit', {
                        turnId: assistantTurnId
                    });
                    emitAssistantLifecycleEvent('neko-assistant-turn-end', {
                        turnId: assistantTurnId,
                        requestId: resolveAssistantRequestId(response.request_id, response.meta),
                        source: 'turn_end',
                        meta: response.meta
                    });
                } else {
                    logAssistantLifecycle('ws:turn_end:clear_pending');
                }
                clearPendingAssistantTurnStart();
                S.assistantTurnRequestId = null;
                notifyStickerTurnState();

                // Emotion analysis & subtitle on turn completion —— 与
                // agent_callback 路径共用 finalizeAssistantTurn；正常轮启用 music。
                //
                // 破冰 mirror TTS 的 turn_end 只表示语音播报链路结束；破冰文案
                // 已在 icebreaker runtime 用 subtitleBridge 精确 finalize。这里
                // 若再走普通聊天 finalizeAssistantTurn，会用 Gemini buffer /
                // 当前聊天气泡的旧文本二次翻译，覆盖破冰字幕。
                if (!isNewUserIcebreakerMirrorTurnEnd(response)) {
                    finalizeAssistantTurn(assistantTurnId);
                }

                // AI turn_end 后只 reschedule，不 reset backoff。
                // 理由：turn_end 无法区分"用户发话引发的 turn"和"proactive 自己引发的 turn"，
                // 如果一律 reset 会让 proactive 自己的 turn 把退避清零 → 指数退避形同虚设。
                // 用户真的说话时会由 sendTextPayload / 录音开关等路径单独 reset，
                // 不依赖 turn_end。语音模式本来就不退避，只是"从 turn end 开始算下一个间隔"。
                var hasChatMode = (typeof window.hasAnyChatModeEnabled === 'function') ? window.hasAnyChatModeEnabled() : false;
                if (S.proactiveChatEnabled && hasChatMode) {
                    if (typeof window.scheduleProactiveChat === 'function') {
                        window.scheduleProactiveChat();
                    }
                }
            }
        },
    } satisfies WsHandlers;
}
