import type { WebSocketServices } from '../services';
import type { ChatSocket, WsFrame, WsHandlers } from '../types';

export function createVisitAndSettingsHandlers(services: WebSocketServices) {
    const { window } = services;
    const { clearPendingRollbackForRequest } = services.assistant;
    const { _isVisitChatFollowerWindow } = services.visit;

    let _lastAppliedUiLanguageRevision: number | null = null;
    let _lastAppliedUiLanguageFallbackRevision: number | null = null;
    const lastHandback = new WeakMap<ChatSocket, string>();

    // 串门帧（§4.5 全部 visit_* 下行）：交给聊天面；visit_state_change 另交父页取帧桥
    function handleVisitFrame(response: WsFrame, socket: ChatSocket) {
        if (response.type === 'visit_state_change') {
            if (!_isVisitChatFollowerWindow() && window.nekoVisitParentBridge
                    && typeof window.nekoVisitParentBridge.onStateChange === 'function') {
                try { window.nekoVisitParentBridge.onStateChange(response); } catch (_) { /* noop */ }
            }
            // A page opened during a visit could not subscribe to the studio.
            // Input returns at ending, or directly at ended on an early exit.
            const id = response.visit_id;
            if ((response.action === 'ending' || response.action === 'ended')
                    && typeof id === 'string' && id && lastHandback.get(socket) !== id
                    && socket === services.S.socket) {
                lastHandback.set(socket, id);
                if (!window.__nekoLifeSurface && !services.S.isSwitchingCatgirl) services.life.sync(socket);
            }
        }
        if (window.nekoVisitChat && typeof window.nekoVisitChat.handleFrame === 'function') {
            window.nekoVisitChat.handleFrame(response);
        }
    }

    return {
        // Local management frames never become chat, status toasts or model input.
        browser_pairing(response) {
            if (response.prompt && response.request_id) {
                window.appButtons?.finishPairingPrompt?.(response.request_id);
                clearPendingRollbackForRequest(response.request_id);
            }
            window.nekoBrowserPairing?.receive(response);
        },

        // Input control plus the active connection's optional role-action scope.
        terminal_control(response, socket) {
            const readonly = window.nekoTerminalControl?.isReadonly();
            if (window.nekoTerminalControl) window.nekoTerminalControl.receive(response);
            // A reconnect may promote a locked terminal without resending the
            // regular chat handshake. Restore only its local studio subscription.
            if (readonly && !window.nekoTerminalControl?.isReadonly()) services.life.sync(socket);
            if (window.nekoTerminalControl?.isReadonly() || response.event === 'handover_pending') {
                window.nekoBrowserPairing?.reset();
                if (window.nekoTerminalControl?.isReadonly()) services.life.reset();
            }
        },

        life_surface(response, socket) {
            services.life.receive(response, socket);
        },

        // Read-only terminals skip their own emotion analysis and get the
        // controller's result instead (only they receive this frame).
        emotion(response) {
            if (!window.nekoTerminalControl?.isReadonly()) return;
            if (response.emotion && typeof window.applyEmotion === 'function') window.applyEmotion(response.emotion);
        },

        // UI activity is independent of assistant turns, voice and tutorial state.
        role_action_state(response) {
            window.nekoActions?.receive(response.lanlan_name, response.quiet);
        },

        reviewed_input_activity(response) {
            window.appProactive?.receiveReviewedInputActivity?.(response);
        },

        // Persistent display resources do not belong to the assistant stream
        // or model-preview IPC pipeline; invalidate even while a turn is gated.
        chat_avatar_changed(response) {
            window.appChatAvatarState?.onBackendChanged(response);
        },

        // The user's own avatar; same rules as above.
        user_avatar_changed() {
            void window.appUserAvatar?.refresh();
        },

        conversation_settings_changed(response) {
            window.appSettings?.refreshFromServer?.(response);
            if (typeof response.ui_language === 'string' && response.ui_language.trim()
                    && typeof window.changeLanguage === 'function') {
                const incomingUiLangRev = Number.isInteger(response.ui_language_revision)
                    ? response.ui_language_revision!
                    : null;
                let shouldApplyUiLang = false;
                if (incomingUiLangRev !== null) {
                    shouldApplyUiLang = _lastAppliedUiLanguageRevision === null
                        || incomingUiLangRev > _lastAppliedUiLanguageRevision;
                    if (shouldApplyUiLang) {
                        _lastAppliedUiLanguageRevision = incomingUiLangRev;
                    }
                } else {
                    const incomingRevision = Number.isInteger(response.revision)
                        ? response.revision
                        : null;
                    shouldApplyUiLang = incomingRevision === null
                        || _lastAppliedUiLanguageFallbackRevision === null
                        || incomingRevision >= _lastAppliedUiLanguageFallbackRevision;
                    if (shouldApplyUiLang && incomingRevision !== null) {
                        _lastAppliedUiLanguageFallbackRevision = incomingRevision;
                    }
                }
                if (shouldApplyUiLang) {
                    Promise.resolve(window.changeLanguage(response.ui_language.trim())).catch((err) => {
                        console.warn('[WS] Failed to apply broadcast ui_language:', err);
                    });
                }
            }
        },

        plugin_view(response) {
            if (window.NekoPluginViews) window.NekoPluginViews.receive(response.view);
        },

        // 喵能力的委托在问用户：聊天窗里出一张能直接作答的卡片；没带问题的是「不等了」，卡片收起。
        nekopower_question(response) {
            if (window.NekoPowerAsk) window.NekoPowerAsk.receive(response);
        },

        task_outcome_stage(response) {
            var stageHandler = typeof window.handleReactTaskOutcomeStage === 'function'
                ? window.handleReactTaskOutcomeStage
                : (typeof window.stageReactTaskOutcome === 'function'
                    ? window.stageReactTaskOutcome
                    : (window.appChat && typeof window.appChat.handleTaskOutcomeStage === 'function'
                        ? window.appChat.handleTaskOutcomeStage
                        : (window.appChat && typeof window.appChat.stageReactTaskOutcome === 'function'
                            ? window.appChat.stageReactTaskOutcome
                            : null)));
            if (stageHandler) stageHandler(response);
        },

        task_outcome_commit(response) {
            var commitHandler = typeof window.handleReactTaskOutcomeCommit === 'function'
                ? window.handleReactTaskOutcomeCommit
                : (typeof window.commitReactTaskOutcome === 'function'
                    ? window.commitReactTaskOutcome
                    : (window.appChat && typeof window.appChat.handleTaskOutcomeCommit === 'function'
                        ? window.appChat.handleTaskOutcomeCommit
                        : (window.appChat && typeof window.appChat.commitReactTaskOutcome === 'function'
                            ? window.appChat.commitReactTaskOutcome
                            : null)));
            if (commitHandler) commitHandler(response);
        },

        chat_blocks(response) {
            // NOT gated on suppressAssistantStreamUntilNextSession.
            // That latch stops a finished session's ASSISTANT stream
            // from continuing to write into chat. A chat_blocks frame
            // is a system post that claims no assistant identity and
            // opens no turn, and `ai_behavior="blind"` is explicitly
            // allowed to render with no model session at all — so
            // gating it on model-session state discarded plugin
            // notifications that never depended on a session, and they
            // were gone for good if the user never started another
            // one (Codex).
            // 串门芯片 / 预览块 / 失败块：按 request_id 去重，渲染后回 visit_debrief_chip_ack
            if (window.nekoVisitChat && typeof window.nekoVisitChat.handleChatBlocks === 'function'
                    && window.nekoVisitChat.handleChatBlocks(response)) {
                return;
            }
            if (typeof window.appendReactChatBlocks === 'function') {
                window.appendReactChatBlocks(response);
            }
        },

        chat_sync_history_changed(response) {
            document.dispatchEvent(new Event('neko:chat-sync-history-changed'));
            if (window.nekoChatSync && typeof window.nekoChatSync.notifyMediaChanged === 'function') {
                window.nekoChatSync.notifyMediaChanged().catch(function () {});
            }
            if (typeof response.memoryEditedName === 'string') {
                // The refresh ends the session; only the controller does that.
                if (!(window.nekoTerminalControl && window.nekoTerminalControl.isReadonly()) && window.nekoChatSync && typeof window.nekoChatSync.requestMemoryRefresh === 'function') {
                    window.nekoChatSync.requestMemoryRefresh(response.memoryEditedName);
                }
                try {
                    if (typeof BroadcastChannel !== 'undefined') {
                        const channel = new BroadcastChannel('neko_page_channel');
                        channel.postMessage({ action: 'recent_memory_changed', catgirl_name: response.memoryEditedName });
                        channel.close();
                    }
                } catch (error) {
                    console.warn('[ChatSync] Recent-memory refresh channel unavailable', error);
                }
            }
        },

        visit_state_change: handleVisitFrame,
        visit_invite: handleVisitFrame,
        visit_line: handleVisitFrame,
        visit_line_delta: handleVisitFrame,
        visit_line_abort: handleVisitFrame,
        visit_typing: handleVisitFrame,
        visit_debrief: handleVisitFrame,
    } satisfies WsHandlers;
}
