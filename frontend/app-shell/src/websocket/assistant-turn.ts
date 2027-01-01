import type { WsFrame, Payload, WebSocketEnvironment } from './types';

export function createAssistantTurn(
    env: WebSocketEnvironment,
) {
    const { window, S } = env;

    const USER_ACTIVITY_CANCEL_GRACE_MS = 700;

    let _pendingUserActivityCancelTimer = 0;
    let _pendingUserActivityCancelTurnId: string | null = null;

    function normalizeAssistantTurnId(turnId: unknown) {
        if (turnId === undefined || turnId === null || turnId === '') {
            return null;
        }
        return String(turnId);
    }

    function resolveAssistantRequestId(requestId: unknown, responseMeta: Payload | undefined) {
        var meta = responseMeta && typeof responseMeta === 'object' ? responseMeta : {};
        return normalizeAssistantTurnId(
            requestId
            || meta.request_id
            || meta.requestId
            || meta.interaction_id
            || meta.interactionId
        );
    }

    function isVisitAssistantMirrorResponse(response: WsFrame) {
        var metadata = response && response.metadata;
        if (!metadata || typeof metadata !== 'object') {
            metadata = response && response.meta;
        }
        if (!metadata || typeof metadata !== 'object' || metadata.source !== 'neko_visit') {
            return false;
        }
        var kind = String(metadata.kind || '');
        var sessionId = String(metadata.session_id || '');
        var mirror = metadata.mirror && typeof metadata.mirror === 'object'
            ? metadata.mirror : {};
        return !!sessionId
            && ['visit_direct_invite_question', 'visit_line', 'visit_ritual', 'visit_debrief'].indexOf(kind) >= 0
            && mirror.kind === kind
            && String(mirror.session_id || '') === sessionId;
    }

    function allocateAssistantTurnId(serverTurnId: unknown) {
        var normalized = normalizeAssistantTurnId(serverTurnId);
        if (normalized) {
            return normalized;
        }
        S.assistantTurnSeq = (S.assistantTurnSeq || 0) + 1;
        return 'local-' + S.assistantTurnSeq;
    }

    function emitAssistantLifecycleEvent(eventName: string, detail: Payload) {
        window.dispatchEvent(new CustomEvent(eventName, {
            detail: Object.assign({
                timestamp: Date.now()
            }, detail || {})
        }));
    }

    function getRenderableAssistantChunkText(text: string) {
        return String(text || '')
            .replace(/\[play_music:[^\]]*(\]|$)/g, '')
            .trim();
    }

    function getAssistantDisplayName() {
        var name = '';
        try {
            name = (window.__NEKO_TUTORIAL_ASSISTANT_NAME_OVERRIDE__
                || (window.lanlan_config && window.lanlan_config.lanlan_name)
                || window._currentCatgirl
                || window.currentCatgirl
                || '');
        } catch (_) {}
        return String(name || '').trim() || 'Neko';
    }

    function appendAssistantStatusMessage(text: string) {
        var cleanText = getRenderableAssistantChunkText(text);
        if (!cleanText) return false;

        var timeStr = (typeof window.getCurrentTimeString === 'function')
            ? window.getCurrentTimeString()
            : new Date().toLocaleTimeString('en-US', {
                hour12: false,
                hour: '2-digit',
                minute: '2-digit',
                second: '2-digit'
            });
        var assistantName = getAssistantDisplayName();
        var messageId = 'assistant-status-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8);
        var appendedToReact = false;

        if (window.reactChatWindowHost && typeof window.reactChatWindowHost.appendMessage === 'function') {
            try {
                var avatarUrl = '';
                if (window.appChatAvatar && typeof window.appChatAvatar.getCurrentAvatarDataUrl === 'function') {
                    avatarUrl = window.appChatAvatar.getCurrentAvatarDataUrl() || '';
                }
                window.reactChatWindowHost.appendMessage({
                    id: messageId,
                    role: 'assistant',
                    author: assistantName,
                    time: timeStr,
                    createdAt: Date.now(),
                    avatarLabel: assistantName ? String(assistantName).slice(0, 1).toUpperCase() : undefined,
                    avatarUrl: avatarUrl || undefined,
                    blocks: [{ type: 'text', text: cleanText }],
                    status: 'failed'
                });
                appendedToReact = true;
            } catch (reactAppendError) {
                console.warn('[WS] failed to append assistant status to React chat:', reactAppendError);
            }
        }

        if (appendedToReact) {
            if (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.setTurnBubbles === 'function') {
                window.AssistantTurnPipeline.setTurnBubbles([{
                    dataset: { reactChatMessageId: messageId, reactChatMessageStatus: 'failed' },
                    parentNode: null,
                    isConnected: true,
                    textContent: '[' + timeStr + '] \u{1F380} ' + cleanText,
                    nodeType: 1
                }]);
            }
            return true;
        }

        return false;
    }

    function websocketTraceEnabled() {
        return window.NEKO_DEBUG_BUBBLE_LIFECYCLE === true;
    }

    function logAssistantLifecycle(label: string, extra?: Payload) {
        if (!websocketTraceEnabled()) {
            return;
        }
        console.log('[WSTrace]', label, Object.assign({
            assistantTurnId: S.assistantTurnId,
            pendingTurnServerId: S.assistantPendingTurnServerId,
            assistantTurnAwaitingBubble: S.assistantTurnAwaitingBubble,
            assistantTurnCompletedId: S.assistantTurnCompletedId,
            assistantSpeechActiveTurnId: S.assistantSpeechActiveTurnId,
            currentPlayingSpeechId: S.currentPlayingSpeechId,
            pendingAudioMetaQueue: S.pendingAudioChunkMetaQueue.length,
            incomingAudioBlobQueue: S.incomingAudioBlobQueue.length
        }, extra || {}));
    }

    function clearPendingAssistantTurnStart() {
        S.assistantPendingTurnServerId = null;
        S.assistantTurnAwaitingBubble = false;
        // 同时清掉 submit-to-first-chunk 空窗 marker。本函数被所有 turn-end /
        // response_discarded / socket_close / user_activity_cancel 路径调用，
        // 等于把 marker 接进了完整的 turn 生命周期收尾。
        S.pendingTextTurnSubmitAt = 0;
        notifyStickerTurnState();
    }

    function clearPendingRollbackForRequest(requestId: unknown) {
        if (window.reactChatWindowHost && typeof window.reactChatWindowHost.clearPendingRollbackDraft === 'function') {
            window.reactChatWindowHost.clearPendingRollbackDraft(requestId);
        }
        if (requestId && window._lastSubmittedRequestId === requestId) {
            window._lastSubmittedText = '';
            window._lastSubmittedRequestId = '';
            notifyStickerTurnState();
        }
    }

    function isNewUserIcebreakerMirrorTurnEnd(response: WsFrame) {
        var meta = response && response.meta;
        if (!meta || typeof meta !== 'object') return false;
        if (meta.source === 'new_user_icebreaker' || meta.kind === 'new_user_icebreaker') {
            return true;
        }
        var event = meta.event;
        return !!(event && typeof event === 'object' && event.source === 'new_user_icebreaker');
    }

    // turn-end / turn end agent_callback 两条路径共用的 realistic/structured
    // buffer 收尾：标 bubble 为 sent、设 _assistantTurnEndSealed 让 adapter 在
    // 后续 chunk 来时新建气泡而非追加到封口气泡（封口气泡的 React
    // StreamingText 在 status sent→streaming 切换时重 mount，追加文字会视觉
    // 丢失，详见 adapter 里的 _assistantTurnEndSealed 注释）、清 pending music、
    // structured 流 drop 掉残余 buffer（自己有 renderer），realistic 流把
    // 残余 trim 后 enqueue。
    // 之前两边各写一份导致这次 PR 修 agent_callback `return` 时才发现行为不
    // 一致；抽成共享 helper 防止下次又单边演进。
    function flushRealisticBufferOnTurnEnd() {
        var endingTurnId = resolveAssistantLifecycleTurnId();
        if (endingTurnId) {
            emitAssistantLifecycleEvent('neko-assistant-turn-ending', {
                turnId: endingTurnId,
                source: 'turn_end_flush'
            });
        }
        var pipeline = window.AssistantTurnPipeline;
        if (pipeline && typeof pipeline.flushAndSealTurnEnd === 'function') {
            pipeline.flushAndSealTurnEnd(endingTurnId || null);
        }
        flushPendingPartialPolicyStatus(false);
    }

    function hasPendingRealisticOutputBacklog() {
        var pipeline = window.AssistantTurnPipeline;
        if (pipeline && typeof pipeline.hasPendingOutputBacklog === 'function') {
            return !!pipeline.hasPendingOutputBacklog();
        }
        return false;
    }

    function normalizePartialPolicyRequestId(requestId: unknown) {
        if (requestId === undefined || requestId === null) return '';
        var normalized = String(requestId).trim();
        return normalized || '';
    }

    function clearPendingPartialPolicyStatus() {
        var pending = S._pendingPartialPolicyNotice;
        if (pending && pending.timer) {
            clearTimeout(pending.timer);
        }
        S._pendingPartialPolicyNotice = null;
    }

    function clearPendingPartialPolicyStatusForRequest(requestId: unknown) {
        var normalizedRequestId = normalizePartialPolicyRequestId(requestId);
        if (!normalizedRequestId) {
            return;
        }
        if (normalizePartialPolicyRequestId(S.assistantTurnRequestId) === normalizedRequestId) {
            S.assistantTurnRequestId = null;
        }
        var pending = S._pendingPartialPolicyNotice;
        if (!pending || !pending.requestId || pending.requestId !== normalizedRequestId) {
            return;
        }
        clearPendingPartialPolicyStatus();
    }

    function flushPendingPartialPolicyStatus(forceOnVersionMismatch?: boolean) {
        var pending = S._pendingPartialPolicyNotice;
        if (!pending || !pending.text) {
            S._pendingPartialPolicyNotice = null;
            return false;
        }
        var pipeline = window.AssistantTurnPipeline;
        var currentVersion = (pipeline && typeof pipeline.getVersion === 'function')
            ? pipeline.getVersion()
            : 0;
        if (currentVersion !== pending.version && !forceOnVersionMismatch) {
            clearPendingPartialPolicyStatus();
            return false;
        }
        if (hasPendingRealisticOutputBacklog()) {
            return false;
        }
        clearPendingPartialPolicyStatus();
        appendAssistantStatusMessage(pending.text);
        return true;
    }

    function schedulePartialPolicyStatusMessage(text: string, requestId: unknown) {
        if (!text) return;
        clearPendingPartialPolicyStatus();
        if (!hasPendingRealisticOutputBacklog()) {
            appendAssistantStatusMessage(text);
            return;
        }
        var pipeline = window.AssistantTurnPipeline;
        var version = (pipeline && typeof pipeline.getVersion === 'function')
            ? pipeline.getVersion()
            : 0;
        var ownerRequestId = normalizePartialPolicyRequestId(requestId)
            || normalizePartialPolicyRequestId(S.assistantTurnRequestId)
            || '';
        var scheduleCheckTimer = function () {
            var pending = S._pendingPartialPolicyNotice;
            if (!pending || pending.version !== version) {
                return;
            }
            var livePipeline = window.AssistantTurnPipeline;
            var liveVersion = (livePipeline && typeof livePipeline.getVersion === 'function')
                ? livePipeline.getVersion()
                : 0;
            if (liveVersion !== version) {
                clearPendingPartialPolicyStatus();
                return;
            }
            if (hasPendingRealisticOutputBacklog()) {
                pending.timer = setTimeout(scheduleCheckTimer, 5000);
                return;
            }
            flushPendingPartialPolicyStatus(false);
        };
        var timer = setTimeout(scheduleCheckTimer, 30000);
        S._pendingPartialPolicyNotice = {
            text: text,
            version: version,
            requestId: ownerRequestId,
            timer: timer
        };
    }

    function clearPendingUserActivityCancel() {
        if (_pendingUserActivityCancelTimer) {
            clearTimeout(_pendingUserActivityCancelTimer);
            _pendingUserActivityCancelTimer = 0;
        }
        _pendingUserActivityCancelTurnId = null;
    }

    function hasBufferedAssistantAudioForTurn(turnId: unknown) {
        var normalizedTurnId = normalizeAssistantTurnId(turnId);
        if (!normalizedTurnId) {
            return false;
        }

        if (S.scheduledSources.some(function (source: Payload) {
            return normalizeAssistantTurnId(source && source._nekoAssistantTurnId) === normalizedTurnId;
        })) {
            return true;
        }

        if (S.audioBufferQueue.some(function (item: Payload) {
            return normalizeAssistantTurnId(item && item.turnId) === normalizedTurnId;
        })) {
            return true;
        }

        return S.incomingAudioBlobQueue.some(function (item: Payload) {
            return item &&
                !item.shouldSkip &&
                item.epoch === S.incomingAudioEpoch &&
                normalizeAssistantTurnId(item.turnId) === normalizedTurnId;
        });
    }

    function hasPendingAssistantAudioHeaderForTurn(turnId: unknown) {
        var normalizedTurnId = normalizeAssistantTurnId(turnId);
        if (!normalizedTurnId) {
            return false;
        }

        return S.pendingAudioChunkMetaQueue.some(function (item: Payload) {
            return item &&
                !item.shouldSkip &&
                item.epoch === S.incomingAudioEpoch &&
                normalizeAssistantTurnId(item.turnId) === normalizedTurnId;
        });
    }

    function resolveAssistantLifecycleTurnId(turnId?: unknown) {
        return normalizeAssistantTurnId(
            turnId ||
            S.assistantTurnId ||
            S.assistantPendingTurnServerId ||
            S.assistantTurnCompletedId ||
            S.assistantSpeechActiveTurnId
        );
    }

    // 一轮 AI 文本说完后的统一收尾：情感分析 + 字幕翻译。
    // 'turn end'（用户发起）与 'turn end agent_callback'（主动消息 / 热切换回调）
    // 两条路径共用，避免 emotion / 字幕逻辑再像以前那样在两个分支间悄悄走样
    // ——旧版 agent_callback 分支漏掉了 emotion 分析，导致主动消息时头像表情僵住，
    // 且这类用户在 telemetry 上表现为「有 galgame_options 调用却从无 emotion 调用」。
    // 保留的分支差异：
    //   - reactions：proactive 轮关闭；
    //   - proactive 调度：仅 'turn end' 分支 reschedule，agent_callback 不排，
    //     防止 proactive 自己触发下一条 proactive。
    // emotion 本身是只读的（仅向头像推一条表情，不触发对话 / 记忆 / 再投递），
    // 没有自触发风险，因此 proactive 轮也应当照常触发。
    function finalizeAssistantTurn(assistantTurnId: unknown, options?: Payload) {
        // A read-only terminal only displays: emotion analysis (and the
        // reaction it adds) is the controller's request. Its subtitles are
        // finished as on the controller; translating them writes nothing (the
        // page lock lets /api/translate through). (Inline check: static tests
        // run this function on its own.)
        var readonlyTerminal = !!(window.nekoTerminalControl && window.nekoTerminalControl.isReadonly());
        options = options || {};
        var reactionTarget: unknown | null = null;
        if (!readonlyTerminal) {
            reactionTarget = options.enableReactions !== false ? S.messageReactionTarget : null;
            S.messageReactionTarget = null;
        }

        var pipeline = window.AssistantTurnPipeline;
        var turnSnap = (pipeline && typeof pipeline.getSnapshot === 'function')
            ? pipeline.getSnapshot()
            : null;
        var activeBubble = (pipeline && typeof pipeline.getActiveBubble === 'function')
            ? pipeline.getActiveBubble()
            : null;
        var bufferedFullText = (turnSnap && typeof turnSnap.fullText === 'string')
            ? turnSnap.fullText
            : '';
        var fallbackFromBubble = (activeBubble &&
            activeBubble.nodeType === Node.ELEMENT_NODE &&
            activeBubble.isConnected &&
            typeof activeBubble.textContent === 'string')
            ? activeBubble.textContent.replace(/^\[\d{2}:\d{2}:\d{2}\] \u{1F380} /u, '')
            : '';

        var fullText = (bufferedFullText && bufferedFullText.trim()) ? bufferedFullText : fallbackFromBubble;

        // Strip stray [play_music:] tags before emotion analysis / subtitle translation.
        // Playback is requested only through the toolkit tool (music_command).
        fullText = fullText.replace(/\[play_music:[^\]]*(\]|$)/g, '').trim();

        var isSpokenSplit = !!(turnSnap && turnSnap.spokenSplit === true);
        var rawSpokenText = typeof window.getAssistantTurnSpokenText === 'function'
            ? window.getAssistantTurnSpokenText()
            : ((turnSnap && typeof turnSnap.spokenText === 'string')
                ? turnSnap.spokenText.replace(/\[play_music:[^\]]*(\]|$)/g, '').trim()
                : '');
        var spokenText = typeof rawSpokenText === 'string'
            ? rawSpokenText.replace(/\[play_music:[^\]]*(\]|$)/g, '').trim()
            : '';
        var subtitleText = isSpokenSplit ? spokenText : fullText;
        var emotionText = fullText || subtitleText;

        if (!emotionText && !subtitleText) {
            return;
        }

        // Emotion analysis (5s timeout)
        if (!readonlyTerminal) setTimeout(async function () {
            try {
                var emotionPromise = (typeof window.analyzeEmotion === 'function' && emotionText)
                    ? window.analyzeEmotion(emotionText)
                    : Promise.resolve(null);
                var timeoutPromise = new Promise(function (_, reject2) {
                    setTimeout(function () { reject2(new Error('情感分析超时')); }, 5000);
                });
                var emotionResult = await Promise.race([emotionPromise, timeoutPromise]);
                if (emotionResult && emotionResult.emotion) {
                    if (typeof window.applyMessageReactionFromEmotion === 'function') {
                        try { window.applyMessageReactionFromEmotion(reactionTarget, emotionResult); } catch (_) { }
                        // The emoji may come after the avatar emotion; collect it without holding the avatar.
                        if (reactionTarget && emotionResult.reaction_pending
                                && typeof window.fetchEmotionReaction === 'function') {
                            window.fetchEmotionReaction(emotionResult.reaction_pending).then(function (reaction: Payload) {
                                if (!reaction) return;
                                try {
                                    window.applyMessageReactionFromEmotion(reactionTarget, {
                                        emotion: emotionResult.emotion,
                                        confidence: emotionResult.confidence,
                                        reaction: reaction
                                    });
                                } catch (_) { }
                            });
                        }
                    }
                    console.log(window.t('console.emotionAnalysisComplete'), emotionResult);
                    if (typeof window.applyEmotion === 'function') window.applyEmotion(emotionResult.emotion);
                    if (assistantTurnId) {
                        emitAssistantLifecycleEvent('neko-assistant-emotion-ready', {
                            turnId: assistantTurnId,
                            emotion: emotionResult.emotion,
                            source: 'emotion_analysis'
                        });
                    }
                }
            } catch (emotionError) {
                if (emotionError && typeof emotionError === 'object'
                    && 'message' in emotionError && emotionError.message === '情感分析超时') {
                    console.warn(window.t('console.emotionAnalysisTimeout'));
                } else {
                    console.warn(window.t('console.emotionAnalysisFailed'));
                }
            }
        }, 100);

        // Frontend subtitle finalization: subtitle.js 内部根据开关决定是否
        // 真正发请求；不需要的语言会保留流式累积的原文，不会清空字幕。
        // 结构化 turn 收尾为 [markdown] 占位，跳过翻译链路。
        if (turnSnap && turnSnap.isStructured && !(isSpokenSplit && subtitleText)) {
            if (typeof window.finalizeSubtitleAsStructured === 'function') {
                try { window.finalizeSubtitleAsStructured(); } catch (_) {}
            }
            return;
        }
        if (!subtitleText) {
            return;
        }
        (async function () {
            try {
                if (typeof window.translateAndShowSubtitle === 'function') {
                    await window.translateAndShowSubtitle(subtitleText);
                }
            } catch {
                // Neither the subtitle nor an upstream error may be copied to the console.
                console.error(window.t('console.translationProcessFailed'));
                if (window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1') {
                    console.warn(window.t('console.translationUnavailable'));
                }
            }
        })();
    }

    function ensureAssistantTurnStarted(source: string, serverTurnId: unknown, responseMeta: Payload | undefined, requestId: unknown) {
        if (S.assistantTurnId) {
            if (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.setTurnId === 'function') {
                window.AssistantTurnPipeline.setTurnId(S.assistantTurnId);
            }
            clearPendingAssistantTurnStart();
            logAssistantLifecycle('ensureAssistantTurnStarted:reuse_existing', {
                source: source || 'visible_assistant_bubble',
                serverTurnId: normalizeAssistantTurnId(serverTurnId)
            });
            return S.assistantTurnId;
        }
        if (!S.assistantTurnAwaitingBubble && serverTurnId === undefined) {
            logAssistantLifecycle('ensureAssistantTurnStarted:skip', {
                source: source || 'visible_assistant_bubble'
            });
            return null;
        }

        S.assistantTurnId = allocateAssistantTurnId(
            serverTurnId === undefined ? S.assistantPendingTurnServerId : serverTurnId
        );
        if (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.setTurnId === 'function') {
            window.AssistantTurnPipeline.setTurnId(S.assistantTurnId);
        }
        S.assistantTurnStartedAt = Date.now();
        S.messageReactionTarget = typeof window.captureMessageReactionTarget === 'function'
            && !(responseMeta && (responseMeta.passthrough
                || ['proactive', 'agent_callback', 'game_route', 'new_user_icebreaker'].indexOf(responseMeta.source) >= 0))
            ? window.captureMessageReactionTarget(resolveAssistantRequestId(requestId, responseMeta)) : null;
        clearPendingAssistantTurnStart();
        emitAssistantLifecycleEvent('neko-assistant-turn-start', {
            turnId: S.assistantTurnId,
            requestId: resolveAssistantRequestId(requestId, responseMeta),
            source: source || 'visible_assistant_bubble',
            meta: responseMeta
        });
        logAssistantLifecycle('ensureAssistantTurnStarted:emitted', {
            source: source || 'visible_assistant_bubble',
            serverTurnId: normalizeAssistantTurnId(serverTurnId),
            turnId: S.assistantTurnId
        });
        return S.assistantTurnId;
    }

    function emitAssistantSpeechCancel(source: string, icebreakerRequestId?: string) {
        var currentTurnId = resolveAssistantLifecycleTurnId();
        S.assistantSpeechActiveTurnId = null;
        logAssistantLifecycle('emitAssistantSpeechCancel', {
            source: source,
            turnId: currentTurnId
        });
        emitAssistantLifecycleEvent('neko-assistant-speech-cancel', {
            ...(currentTurnId ? { turnId: currentTurnId } : {}),
            source,
            ...(icebreakerRequestId ? { icebreakerRequestId } : {})
        });
    }

    function notifyStickerTurnState() {
        try {
            window.dispatchEvent(new CustomEvent('neko-sticker-turn-state'));
        } catch (_) { /* noop */ }
    }

    function handleStickerDeferred(reason: string, requestId: unknown) {
        if (requestId && window.appButtons && typeof window.appButtons.markTextSubmissionRefused === 'function') {
            window.appButtons.markTextSubmissionRefused(requestId);
        }
        notifyStickerTurnState();
        if (reason === 'voice_session_active' && typeof window.showStatusToast === 'function') {
            window.showStatusToast(
                window.t ? window.t('chat.stickerDisabledInVoice') : 'Stickers are paused during voice calls',
                3000
            );
        }
    }

    function applyUserActivityCancel(interruptedSpeechId: unknown, source: string, icebreakerRequestId?: string) {
        clearPendingUserActivityCancel();
        if (S.socket && S.isSwitchingCatgirl) {
            S.socket._nekoDroppedTurnTerminal = true;
        }
        // A queued clip can also emit a cancel below. Keep the handoff identity
        // on this call only, even when the old turn has already been cleared.
        emitAssistantSpeechCancel(source || 'user_activity', icebreakerRequestId);
        S.assistantTurnId = null;
        S.activeAudioSpeechGenerationId = null;
        if (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.setTurnId === 'function') {
            window.AssistantTurnPipeline.setTurnId(null);
        }
        clearPendingAssistantTurnStart();
        notifyStickerTurnState();
        S.interruptedSpeechId = interruptedSpeechId || null;
        S.pendingDecoderReset = true;
        S.skipNextAudioBlob = false;
        S.incomingAudioEpoch += 1;
        S.incomingAudioBlobQueue = [];
        S.pendingAudioChunkMetaQueue = [];

        if (typeof window.clearAudioQueueWithoutDecoderReset === 'function') {
            window.clearAudioQueueWithoutDecoderReset(icebreakerRequestId);
        }
    }

    function shouldDelayUserActivityCancel(turnId: unknown) {
        var normalizedTurnId = normalizeAssistantTurnId(turnId);
        if (!normalizedTurnId) {
            return false;
        }

        if (normalizeAssistantTurnId(S.assistantSpeechActiveTurnId) === normalizedTurnId) {
            return false;
        }

        if (hasBufferedAssistantAudioForTurn(normalizedTurnId)) {
            return false;
        }

        if (hasPendingAssistantAudioHeaderForTurn(normalizedTurnId)) {
            return true;
        }

        return normalizeAssistantTurnId(S.assistantTurnCompletedId) === normalizedTurnId;
    }

    function scheduleUserActivityCancel(turnId: unknown, interruptedSpeechId: unknown, icebreakerRequestId?: string) {
        clearPendingUserActivityCancel();

        var normalizedTurnId = normalizeAssistantTurnId(turnId);
        if (!normalizedTurnId) {
            applyUserActivityCancel(interruptedSpeechId, 'user_activity', icebreakerRequestId);
            return;
        }

        _pendingUserActivityCancelTurnId = normalizedTurnId;
        logAssistantLifecycle('scheduleUserActivityCancel:scheduled', {
            turnId: normalizedTurnId,
            delayMs: USER_ACTIVITY_CANCEL_GRACE_MS
        });
        _pendingUserActivityCancelTimer = window.setTimeout(function () {
            var pendingTurnId = _pendingUserActivityCancelTurnId;
            _pendingUserActivityCancelTimer = 0;
            _pendingUserActivityCancelTurnId = null;

            if (!pendingTurnId || pendingTurnId !== normalizedTurnId) {
                logAssistantLifecycle('scheduleUserActivityCancel:skip_turn_mismatch', {
                    turnId: normalizedTurnId
                });
                return;
            }

            if (normalizeAssistantTurnId(S.assistantSpeechActiveTurnId) === pendingTurnId ||
                hasBufferedAssistantAudioForTurn(pendingTurnId)) {
                logAssistantLifecycle('scheduleUserActivityCancel:skip_audio_resumed', {
                    turnId: pendingTurnId
                });
                return;
            }

            applyUserActivityCancel(interruptedSpeechId, 'user_activity_delayed', icebreakerRequestId);
        }, USER_ACTIVITY_CANCEL_GRACE_MS);
    }

    function clearAssistantLifecycleOnDisconnect(source: string) {
        clearPendingUserActivityCancel();
        var rawDisconnectedTurnId = S.assistantTurnId
            || S.assistantPendingTurnServerId
            || S.assistantSpeechActiveTurnId;
        var disconnectedTurnId = rawDisconnectedTurnId ? String(rawDisconnectedTurnId).trim() : '';
        if (source !== 'session_ended_by_server' && window.AssistantTurnPipeline) {
            if (typeof window.AssistantTurnPipeline.flushAndSettleOnDisconnect === 'function') {
                // Flush already-received sentences & trailing buffer to chat history
                // before stopping any sleeping realistic queue worker on socket_close,
                // without latching suppressAssistantStreamUntilNextSession.
                window.AssistantTurnPipeline.flushAndSettleOnDisconnect(source || 'socket_close');
            } else if (typeof window.AssistantTurnPipeline.stopOutputOnSessionEnd === 'function') {
                window.AssistantTurnPipeline.stopOutputOnSessionEnd(source || 'socket_close');
            }
        }
        emitAssistantSpeechCancel(source || 'socket_close');
        try {
            window.dispatchEvent(new CustomEvent('neko:websocket-disconnected', {
                detail: {
                    source: source || 'socket_close',
                    turnId: disconnectedTurnId || null
                }
            }));
        } catch (_) {}
        S.assistantSpeechActiveTurnId = null;
        S.assistantTurnId = null;
        if (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.setTurnId === 'function') {
            window.AssistantTurnPipeline.setTurnId(null);
        }
        window.assistantReplyCurrentTurnId = null;
        S.assistantTurnRequestId = null;
        S.assistantTurnCompletedId = null;
        S.assistantTurnSettledId = null;
        S.assistantTurnCompletionSource = null;
        clearPendingAssistantTurnStart();
        S.currentPlayingSpeechId = null;
        S.activeAudioSpeechGenerationId = null;
        S.currentPlayingSpeechCorrelationId = '';
        S.interruptedSpeechId = null;
        S.pendingDecoderReset = false;
        S.skipNextAudioBlob = false;
        S.incomingAudioEpoch += 1;
        S.incomingAudioBlobQueue = [];
        S.pendingAudioChunkMetaQueue = [];
        logAssistantLifecycle('clearAssistantLifecycleOnDisconnect', {
            source: source || 'socket_close'
        });
        notifyStickerTurnState();
    }

    function stopAssistantTextOutputOnSessionEnd(source: string) {
        S.suppressAssistantStreamUntilNextSession = true;
        if (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.stopOutputOnSessionEnd === 'function') {
            window.AssistantTurnPipeline.stopOutputOnSessionEnd(source || 'session_end');
        }
        window.assistantReplyCurrentTurnId = null;
        S.assistantTurnRequestId = null;
        clearPendingPartialPolicyStatus();
        logAssistantLifecycle('stopAssistantTextOutputOnSessionEnd', {
            source: source || 'session_end'
        });
    }

    if (typeof window.addEventListener === 'function') {
        window.addEventListener('neko-assistant-turn-start', clearPendingUserActivityCancel);
        window.addEventListener('neko-assistant-speech-start', clearPendingUserActivityCancel);
        window.addEventListener('neko-assistant-speech-cancel', clearPendingUserActivityCancel);
        window.addEventListener('neko-realistic-queue-idle', function () {
            flushPendingPartialPolicyStatus(false);
        });
    }

    return {
        clearAssistantLifecycleOnDisconnect, ensureAssistantTurnStarted,
        clearPendingAssistantTurnStart, isVisitAssistantMirrorResponse, resolveAssistantRequestId,
        normalizeAssistantTurnId, getRenderableAssistantChunkText, clearPendingUserActivityCancel,
        logAssistantLifecycle, emitAssistantSpeechCancel, clearPendingPartialPolicyStatus,
        appendAssistantStatusMessage, resolveAssistantLifecycleTurnId, shouldDelayUserActivityCancel,
        scheduleUserActivityCancel, applyUserActivityCancel, notifyStickerTurnState,
        handleStickerDeferred, emitAssistantLifecycleEvent, clearPendingRollbackForRequest,
        schedulePartialPolicyStatusMessage, clearPendingPartialPolicyStatusForRequest,
        flushRealisticBufferOnTurnEnd, finalizeAssistantTurn, isNewUserIcebreakerMirrorTurnEnd,
        stopAssistantTextOutputOnSessionEnd,
    };
}
