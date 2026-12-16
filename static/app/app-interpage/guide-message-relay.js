/**
 * app-interpage/guide-message-relay.js
 * Inter-page / cross-tab communication.
 *
 * Handles BroadcastChannel dispatch, postMessage listeners, model hot-reload, UI commands, and overlay cleanup.
 * Dependencies loaded before these parts:
 * - app-state.js -> window.appState, window.appConst
 * Runtime dependencies available by the time handlers fire:
 * - window.showStatusToast
 * - window.stopMicCapture / window.clearAudioQueue
 * - window.live2dManager / window.vrmManager
 * - initLive2DModel / initVRMModel globals
 * Load all parts in filename order; this is a classic global script (no import/export).
 */
(function () {
    'use strict';

    window.appInterpage = window.appInterpage || {};
    const I = window.__appInterpageParts || (window.__appInterpageParts = {});

    // Hoisted in the former single-file IIFE. Keep it available before the
    // BroadcastChannel setup and eager standalone relay binding below.
    I.isStandaloneChatPage = function isStandaloneChatPage() {
        var pathname = (window.location && window.location.pathname) || '';
        return pathname === '/chat' || pathname === '/chat/' || pathname === '/chat_full' || pathname === '/chat_full/';
    };

    function postScopedOwnerAvatar(scope) {
        const preview = window.appChatAvatar?.getScopedOwnerPreview?.(scope);
        if (!preview) return;
        I.postYuiGuideMessageToChat('avatar_updated', {
            lanlan_name: scope.name,
            dataUrl: preview.dataUrl,
            modelType: preview.modelType,
            avatar_scope: scope,
            avatar_source: 'pet'
        });
    }

    function requestScopedOwnerAvatar(scope) {
        if (window.appChatAvatar?.hasCurrentModelAvatar?.()) return;
        I.postYuiGuideMessageToPet('request_avatar', {
            lanlan_name: scope.name,
            avatar_scope: scope,
            avatar_source: 'chat'
        });
    }

    window.addEventListener('neko:avatar-scope-committed', function (event) {
        const scope = event.detail;
        if (!scope?.name) return;
        if (I.isStandaloneChatPage()) {
            requestScopedOwnerAvatar(scope);
        } else {
            // Follower-first: the original request may have arrived while Pet
            // still had the previous character. A committed same-key owner
            // can supply its already-valid portrait without another capture.
            postScopedOwnerAvatar(scope);
        }
    });

    window.addEventListener('neko:avatar-scope-restored', function (event) {
        const scope = event.detail;
        if (!scope?.name) return;
        if (I.isStandaloneChatPage()) requestScopedOwnerAvatar(scope);
        else postScopedOwnerAvatar(scope);
    });

    var LEGACY_EXTERNAL_CHILD_ACTIONS = Object.freeze({
        catgirl_switched: true,
        catgirl_switch_recovery_state: true,
        catgirl_switch_recovery_retry_superseded: true
    });

    function createInterpageCrossWindowChannel() {
        var bus = (typeof I.getCrossWindowBus === 'function' ? I.getCrossWindowBus() : null)
            || (window.nekoCrossWindowBus
                && typeof window.nekoCrossWindowBus.publish === 'function'
                && typeof window.nekoCrossWindowBus.subscribe === 'function'
                ? window.nekoCrossWindowBus
                : null);

        if (!bus) {
            if (typeof BroadcastChannel !== 'undefined') {
                return new BroadcastChannel('neko_page_channel');
            }
            return null;
        }

        var topic = I.INTERPAGE_BUS_TOPIC || 'interpage';
        var listeners = new Set();
        var closed = false;
        var legacyChildChannel = null;

        function dispatchToListeners(data, envelope) {
            if (closed || !data || typeof data !== 'object') return;
            var eventObj = { data: data, envelope: envelope || null };
            if (typeof adapter.onmessage === 'function') {
                try { adapter.onmessage(eventObj); } catch (err) {
                    console.warn('[CrossWindowBus] interpage onmessage failed:', err);
                }
            }
            Array.from(listeners).forEach(function (fn) {
                try { fn(eventObj); } catch (err) {
                    console.warn('[CrossWindowBus] interpage listener failed:', err);
                }
            });
        }

        var busUnsubscribe = bus.subscribe(topic, function (envelope) {
            if (!envelope || typeof envelope !== 'object') return;
            dispatchToListeners(envelope.payload, envelope);
        });

        // External management pages (character_card_manager, memory_browser,
        // model_manager, voice_clone) still communicate on neko_page_channel.
        // Mirror only the 3 child-page-consumed actions outward with a tag that
        // main-window peers skip on receive so main windows never double-deliver.
        if (typeof BroadcastChannel !== 'undefined') {
            try {
                legacyChildChannel = new BroadcastChannel('neko_page_channel');
                legacyChildChannel.onmessage = function (event) {
                    var data = event && event.data;
                    if (!data || typeof data !== 'object') return;
                    if (data.__nekoBusMirrored === true) return;
                    dispatchToListeners(data, null);
                };
            } catch (_) {
                legacyChildChannel = null;
            }
        }

        var pendingCloseTimer = null;
        var unloadBound = false;
        function handleAdapterUnload() {
            adapter.close();
        }

        var adapter = {
            name: topic,
            onmessage: null,
            addEventListener: function (type, handler) {
                if (closed || type !== 'message' || typeof handler !== 'function') return;
                listeners.add(handler);
            },
            removeEventListener: function (type, handler) {
                if (type !== 'message' || typeof handler !== 'function') return;
                listeners.delete(handler);
            },
            postMessage: function (payload, options) {
                if (closed || !payload || typeof payload !== 'object') {
                    return { ok: false, reason: 'bus-destroyed' };
                }
                if (typeof I.recordPendingYuiGuideChatReplay === 'function') {
                    I.recordPendingYuiGuideChatReplay(payload);
                }
                var opts = options && typeof options === 'object' ? options : {};
                var result = bus.publish(topic, payload, {
                    targetScope: opts.targetScope || 'others'
                });
                if (
                    result
                    && result.ok === true
                    && legacyChildChannel
                    && typeof payload.action === 'string'
                    && LEGACY_EXTERNAL_CHILD_ACTIONS[payload.action]
                ) {
                    try {
                        legacyChildChannel.postMessage(Object.assign({}, payload, {
                            __nekoBusMirrored: true
                        }));
                    } catch (_) {}
                }
                return result;
            },
            postLargeLocalBroadcastFallback: function (payload) {
                if (closed || !legacyChildChannel || !payload || typeof payload !== 'object') {
                    return false;
                }
                try {
                    legacyChildChannel.postMessage(payload);
                    return true;
                } catch (_) {
                    return false;
                }
            },
            close: function () {
                if (closed) return;
                closed = true;
                if (pendingCloseTimer !== null) {
                    try { clearTimeout(pendingCloseTimer); } catch (_) {}
                    pendingCloseTimer = null;
                }
                if (unloadBound && typeof window.removeEventListener === 'function') {
                    try { window.removeEventListener('unload', handleAdapterUnload); } catch (_) {}
                    unloadBound = false;
                }
                adapter.onmessage = null;
                listeners.clear();
                if (typeof busUnsubscribe === 'function') {
                    try { busUnsubscribe(); } catch (_) {}
                    busUnsubscribe = null;
                }
                if (legacyChildChannel) {
                    try { legacyChildChannel.close(); } catch (_) {}
                    legacyChildChannel = null;
                }
            }
        };

        if (I.yuiGuideInterpageResources && typeof I.yuiGuideInterpageResources.addEventListener === 'function') {
            I.yuiGuideInterpageResources.addEventListener(window, 'pagehide', function (event) {
                if (event && event.persisted) return;
                // Defer close to unload / next macrotask (not a microtask, which
                // native browser pagehide can drain between individual listeners)
                // so listeners-and-api.js still publishes compact-surface-unavailable.
                if (!unloadBound && typeof window.addEventListener === 'function') {
                    try {
                        window.addEventListener('unload', handleAdapterUnload, { once: true });
                        unloadBound = true;
                    } catch (_) {}
                }
                if (pendingCloseTimer === null) {
                    pendingCloseTimer = setTimeout(function () {
                        pendingCloseTimer = null;
                        adapter.close();
                    }, 0);
                }
            });
        }
        return adapter;
    }

    try {
        I.nekoBroadcastChannel = createInterpageCrossWindowChannel();
        if (I.nekoBroadcastChannel) {
            console.log('[CrossWindowBus] 主页面跨窗通道已初始化');

            I.handleNekoBroadcastMessage = async function (event) {
                var message = event.data;
                if (!message || !message.action) {
                    return;
                }

                // Distinct renames can share one millisecond. Let the switch handler
                // deduplicate by role, predecessor and revision, including retries.
                var stampedSwitch = message.action === 'catgirl_renamed'
                    || (message.action === 'catgirl_switched'
                        && Number.isSafeInteger(message.switch_revision)
                        && message.switch_revision > 0);
                var switchRecoverySync = message.action === 'request_catgirl_switch_recovery_state'
                    || message.action === 'catgirl_switch_recovery_state'
                    || message.action === 'catgirl_switch_recovery_retry'
                    || message.action === 'catgirl_switch_recovery_retry_superseded';
                const scopedAvatar = message.avatar_scope != null
                    && (message.action === 'request_avatar' || message.action === 'avatar_updated');
                if (
                    !stampedSwitch && !switchRecoverySync && !scopedAvatar &&
                    !I.isIcebreakerBridgeAction(message.action)
                    &&
                    !I.shouldBypassYuiGuideMessageDedup(message.action, message)
                    && I.isDuplicateMessage(
                        message.action,
                        message.timestamp,
                        message.lifecycleSequence
                    )
                ) {
                    console.log('[BroadcastChannel] 跳过重复消息:', message.action);
                    return;
                }

                if (I.isYuiGuideLifecycleStartAction(message.action)) {
                    I.openYuiGuidePcOverlayLifecycle(message);
                }
                if (
                    I.yuiGuidePcOverlayLifecycleClosed
                    && I.isYuiGuideLifecycleScopedAction(message.action)
                ) {
                    return;
                }
                if (!I.isYuiGuideMessageForCurrentLifecycle(message)) {
                    return;
                }

                if (
                    message.action !== 'yui_guide_tutorial_lifecycle_ended'
                    && I.isYuiGuideLifecycleScopedAction(message.action)
                    && I.isYuiGuidePcOverlayRunEnded(message.tutorialRunId)
                ) {
                    I.clearYuiGuidePcOverlayBridgeState('stale-after-lifecycle-ended', message.tutorialRunId || '');
                    return;
                }

                if (!I.isHighVolumeBroadcastChannelAction(message.action)) {
                    console.log('[BroadcastChannel] 收到消息:', message.action);
                }

                switch (event.data.action) {
                    case 'motion_lifecycle': {
                        var motionDetail = event.data.detail && typeof event.data.detail === 'object'
                            ? event.data.detail : {};
                        var motionCurrentName = I.getCurrentLanlanName();
                        if (
                            motionDetail.lanlan_name
                            && (!motionCurrentName || motionDetail.lanlan_name !== motionCurrentName)
                        ) break;
                        window.dispatchEvent(new CustomEvent('neko:motion-lifecycle-relay', {
                            detail: event.data
                        }));
                        break;
                    }
                    case 'reload_model':
                        await I.handleModelReload(event.data?.lanlan_name, event.data?.reloadOptions);
                        break;
                    case 'reload_model_parameters':
                        await I.handleReloadModelParametersMessage(event.data);
                        break;
                    case 'catgirl_renamed':
                    case 'catgirl_switched': {
                        // 兜底：character_card_manager 切角色后用 BroadcastChannel 通知主窗口热切换。
                        // 后端的 catgirl_switched WebSocket 只送到有活跃 session 的连接，
                        // 主窗口未启动 session 时会沉默；这里独立兜底。handleCatgirlSwitch 自带去重。
                        const newCatgirl = event.data.new_catgirl || '';
                        const oldCatgirl = event.data.old_catgirl || '';
                        if (!newCatgirl) break;
                        // Do not dedupe by character name here. The central switch handler also
                        // owns in-flight last-intent capture and missing-model recovery, so an
                        // entry-point name check can discard the very event needed to recover.
                        if (typeof window.handleCatgirlSwitch === 'function') {
                            window.handleCatgirlSwitch(newCatgirl, oldCatgirl, {
                                ...(message.action === 'catgirl_renamed' ? { rename: message } : {}),
                                switchRevision: Number.isSafeInteger(event.data.switch_revision)
                                    ? event.data.switch_revision
                                    : 0
                            });
                        }
                        break;
                    }
                    case 'catgirl_switch_recovery_retry': {
                        const retryCatgirl = event.data.catgirl_name || event.data.new_catgirl || '';
                        if (!retryCatgirl) break;
                        if (typeof window.handleCatgirlSwitch === 'function') {
                            window.handleCatgirlSwitch(retryCatgirl, retryCatgirl, {
                                switchRevision: Number.isSafeInteger(event.data.switch_revision)
                                    ? event.data.switch_revision
                                    : 0,
                                recoveryRetry: true,
                                retryId: typeof event.data.retry_id === 'string' ? event.data.retry_id : ''
                            });
                        }
                        break;
                    }
                    case 'request_catgirl_switch_recovery_state': {
                        window.appCharacter?.publishCurrentModelRecoveryState?.();
                        break;
                    }
                    case 'model_manager_window_state':
                        I.handleModelManagerWindowState(event.data);
                        break;
                    case 'memory_edited':
                        await I.handleMemoryEdited(event.data.catgirl_name);
                        break;
                    case 'request_voice_chat_active':
                    case 'voice_chat_active': {
                        // 来自另一个窗口的语音对话状态变更，同步本地 React composer 隐藏状态
                        // 校验 lanlan_name：多角色场景下避免串状态
                        I.handleVoiceChatComposerHiddenMessage(event.data);
                        break;
                    }
                    case 'goodbye_chat_composer_hidden': {
                        I.handleGoodbyeChatComposerHiddenMessage(event.data, 'broadcast');
                        break;
                    }
                    case 'request_goodbye_chat_composer_hidden': {
                        I.handleGoodbyeChatComposerHiddenMessage(event.data, 'broadcast-request');
                        break;
                    }
                    case 'cat_local_text_submit': {
                        I.handleGoodbyeChatComposerHiddenMessage(event.data, 'broadcast-submit');
                        break;
                    }
                    case 'idle_activity': {
                        var idleCurrentName = I.getCurrentLanlanName();
                        if (event.data.lanlan_name && (!idleCurrentName || event.data.lanlan_name !== idleCurrentName)) break;
                        I.dispatchCrossWindowIdleActivity({
                            source: event.data.source || 'interaction',
                            kind: event.data.kind === 'conversation' ? 'conversation' : 'interaction',
                            via: 'broadcast-channel',
                            timestamp: event.data.timestamp || Date.now()
                        });
                        break;
                    }
                    case 'idle_return_ball_state': {
                        var idleReturnCurrentName = I.getCurrentLanlanName();
                        if (event.data.lanlan_name && (!idleReturnCurrentName || event.data.lanlan_name !== idleReturnCurrentName)) break;
                        dispatchIdleReturnBallState(event.data);
                        break;
                    }
                    case 'idle_chat_minimized_state': {
                        var idleChatCurrentName = I.getCurrentLanlanName();
                        if (event.data.lanlan_name && (!idleChatCurrentName || event.data.lanlan_name !== idleChatCurrentName)) break;
                        dispatchIdleChatMinimizedState(event.data);
                        break;
                    }
                    case 'idle_chat_compact_surface_state': {
                        var compactSurfaceCurrentName = I.getCurrentLanlanName();
                        if (event.data.lanlan_name && (!compactSurfaceCurrentName || event.data.lanlan_name !== compactSurfaceCurrentName)) break;
                        dispatchIdleChatCompactSurfaceState(event.data);
                        break;
                    }
                    case 'idle_cat1_compact_mirror_state': {
                        var cat1MirrorCurrentName = I.getCurrentLanlanName();
                        if (event.data.lanlan_name && (!cat1MirrorCurrentName || event.data.lanlan_name !== cat1MirrorCurrentName)) break;
                        dispatchIdleCat1CompactMirrorState(event.data);
                        break;
                    }
                    case 'idle_cat1_play_yarn_visibility': {
                        var cat1PlayYarnCurrentName = I.getCurrentLanlanName();
                        if (event.data.lanlan_name && (!cat1PlayYarnCurrentName || event.data.lanlan_name !== cat1PlayYarnCurrentName)) break;
                        dispatchIdleCat1PlayYarnVisibility(event.data);
                        break;
                    }
                    case 'idle_cat1_playground_yarn_request': {
                        var cat1PlaygroundYarnCurrentName = I.getCurrentLanlanName();
                        if (event.data.lanlan_name && (!cat1PlaygroundYarnCurrentName || event.data.lanlan_name !== cat1PlaygroundYarnCurrentName)) break;
                        dispatchIdleCat1PlaygroundYarnRequest(event.data);
                        break;
                    }
                    case 'idle_cat1_playground_yarn_activate': {
                        var cat1PlaygroundYarnActivateCurrentName = I.getCurrentLanlanName();
                        if (event.data.lanlan_name && (!cat1PlaygroundYarnActivateCurrentName || event.data.lanlan_name !== cat1PlaygroundYarnActivateCurrentName)) break;
                        dispatchIdleCat1PlaygroundYarnActivate(event.data);
                        break;
                    }
                    case 'idle_chat_pair_move_bounds': {
                        var pairMoveChatCurrentName = I.getCurrentLanlanName();
                        if (event.data.lanlan_name && (!pairMoveChatCurrentName || event.data.lanlan_name !== pairMoveChatCurrentName)) break;
                        dispatchIdleChatPairMoveBounds(event.data);
                        break;
                    }
                    case 'voice_config_switching': {
                        I.handleVoiceConfigSwitchingMessage(event.data);
                        break;
                    }
                    case 'icebreaker_append_chat_message':
                    case 'icebreaker_set_choice_prompt':
                    case 'icebreaker_clear_choice_prompt':
                    case 'icebreaker_clear_choice_prompt_source':
                    case 'icebreaker_reset_session_state':
                    case 'icebreaker_galgame_handoff':
                    case 'icebreaker_choice_selected':
                    case 'icebreaker_free_text_submitted': {
                        I.handleIcebreakerBridgeData(event.data);
                        break;
                    }
                    case 'yui_guide_append_chat_message': {
                        I.appendYuiGuideChatMessage(event.data.message);
                        break;
                    }
                    case 'yui_guide_update_chat_message': {
                        I.updateYuiGuideChatMessage(event.data.messageId, event.data.patch);
                        break;
                    }
                    case 'yui_guide_clear_chat_messages': {
                        I.clearYuiGuideChatMessages();
                        break;
                    }
                    case 'avatar_updated': {
                        // 从 Pet 窗口接收头像数据，注入到 Chat 窗口
                        // 校验 lanlan_name：多角色场景下避免串头像
                        // 本地角色名未就绪时也跳过，等 config 注入后由 request_avatar 回填
                        const currentName = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
                        if (!currentName || event.data.lanlan_name !== currentName) break;
                        const incomingDataUrl = event.data.dataUrl || '';
                        const incomingModelType = event.data.modelType || '';
                        if (event.data.avatar_scope != null) {
                            if (event.data.avatar_source === 'pet' && event.data.lanlan_name === currentName) {
                                window.appChatAvatar?.setScopedExternalAvatar?.(
                                    incomingDataUrl, incomingModelType, event.data.avatar_scope
                                );
                            }
                            break;
                        }
                        if (window.appChatAvatar && typeof window.appChatAvatar.setExternalAvatar === 'function') {
                            window.appChatAvatar.setExternalAvatar(incomingDataUrl, incomingModelType);
                        } else if (incomingDataUrl && !window.__nekoPendingAvatar?.identity?.revision) {
                            // This relay does not carry server ordering evidence.
                            window.__nekoPendingAvatar = {
                                dataUrl: incomingDataUrl,
                                modelType: incomingModelType,
                                identity: { name: currentName, revision: 0 },
                            };
                        }
                        break;
                    }
                    case 'tutorial_chat_identity_override': {
                        I.applyTutorialChatIdentityOverride(event.data);
                        break;
                    }
                    case 'request_tutorial_chat_identity': {
                        if (I.isStandaloneChatPage()) break;
                        if (window.__NEKO_TUTORIAL_CHAT_IDENTITY_OVERRIDE__) {
                            I.postYuiGuideMessageToChat(
                                'tutorial_chat_identity_override',
                                window.__NEKO_TUTORIAL_CHAT_IDENTITY_OVERRIDE__
                            );
                        }
                        break;
                    }
                    case 'request_avatar': {
                        // 仅 Pet 主窗口（/index）应答，Chat 窗口不回传
                        if (I.isStandaloneChatPage()) break;
                        // 校验 lanlan_name：与 avatar_updated 对称，本地名未就绪或不匹配时不回包
                        const reqCurrentName = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
                        if (event.data.lanlan_name && (!reqCurrentName || event.data.lanlan_name !== reqCurrentName)) break;
                        if (event.data.avatar_scope != null) {
                            if (event.data.avatar_source === 'chat' && event.data.lanlan_name === reqCurrentName) {
                                postScopedOwnerAvatar(event.data.avatar_scope);
                            }
                            break;
                        }
                        if (window.appChatAvatar && typeof window.appChatAvatar.getCachedPreview === 'function') {
                            const cached = window.appChatAvatar.getCachedPreview();
                            if (cached && cached.dataUrl) {
                                I.postYuiGuideMessageToChat('avatar_updated', {
                                    lanlan_name: (window.lanlan_config && window.lanlan_config.lanlan_name) || '',
                                    dataUrl: cached.dataUrl,
                                    modelType: cached.modelType || ''
                                });
                            }
                        }
                        break;
                    }
                    case 'handoff_consumed': {
                        // 目标页面消费了 handoff token，转发为 DOM 事件
                        window.dispatchEvent(new CustomEvent('neko:yui-guide:handoff-consumed', {
                            detail: event.data.detail || {}
                        }));
                        break;
                    }
                    case 'handoff_sent': {
                        // 其他标签页发出了 handoff-sent，转发为本地 DOM 事件
                        I._isRelayingYuiGuideHandoffSent = true;
                        try {
                            window.dispatchEvent(new CustomEvent('neko:yui-guide:handoff-sent', {
                                detail: event.data.detail || {}
                            }));
                        } finally {
                            I._isRelayingYuiGuideHandoffSent = false;
                        }
                        break;
                    }
                    case 'yui_guide_set_chat_buttons_disabled': {
                        if (!I.isStandaloneChatPage() || !document.body) break;
                        I.applyYuiGuideChatLockState(event.data.disabled !== false);
                        break;
                    }
                    case 'yui_guide_set_chat_input_locked': {
                        if (!I.isStandaloneChatPage() || !document.body) break;
                        I.applyYuiGuideChatInputLocked(event.data.locked === true, event.data.reason || '');
                        break;
                    }
                    case 'yui_guide_set_compact_chat_fixed_layout': {
                        if (!I.isStandaloneChatPage() || !document.body) break;
                        I.applyYuiGuideCompactChatFixedLayout(event.data.fixed === true);
                        break;
                    }
                    case 'yui_guide_prepare_compact_chat': {
                        if (!I.isStandaloneChatPage()) break;
                        // 固定教程布局前先完成原生毛球到胶囊的展开，并把启动前形态回传给主页。
                        I.prepareYuiGuideCompactChatSurface(event.data);
                        break;
                    }
                    case 'yui_guide_restore_compact_chat': {
                        if (!I.isStandaloneChatPage()) break;
                        // 教程结束后的形态恢复必须由胶囊窗口执行，主页没有原生窗口状态。
                        I.restoreYuiGuideCompactChatSurface(event.data);
                        break;
                    }
                    case 'yui_guide_set_chat_cursor':
                    case 'yui_guide_drag_chat_cursor': {
                        if (!I.isStandaloneChatPage() || !document.body) break;
                        var cursorRunId = I.getYuiGuidePcOverlayRunIdFromMessage(event.data);
                        relayYuiGuideChatCommand(Object.assign({}, event.data, {
                            pcOverlayRunId: cursorRunId
                        }));
                        break;
                    }
                    case 'yui_guide_set_compact_history_open': {
                        if (!I.isStandaloneChatPage() || !document.body) break;
                        I.applyYuiGuideCompactHistoryOpen(event.data.open === true, event.data.reason || '');
                        break;
                    }
                    case 'yui_guide_set_chat_spotlight': {
                        if (!I.isStandaloneChatPage() || !document.body) break;
                        var preserveSpotlightDuringResistance = event.data.preserveDuringResistance === true;
                        var spotlightRunId = I.getYuiGuidePcOverlayRunIdFromMessage(event.data);
                        I.applyYuiGuideChatSpotlight(event.data.kind || '', {
                            variant: typeof event.data.variant === 'string' ? event.data.variant : '',
                            preserveDuringResistance: preserveSpotlightDuringResistance,
                            pcOverlayRunId: spotlightRunId
                        });
                        I.scheduleYuiGuideChatInputSpotlightRetry(event.data.kind || '', spotlightRunId);
                        break;
                    }
                    case 'yui_guide_set_avatar_tool_menu_open': {
                        if (!I.isStandaloneChatPage() || !document.body) break;
                        I.applyYuiGuideAvatarToolMenuOpen(event.data.open === true, event.data.reason || '');
                        break;
                    }
                    case 'yui_guide_set_compact_tool_fan_open': {
                        if (!I.isStandaloneChatPage() || !document.body) break;
                        I.applyYuiGuideCompactToolFanOpen(event.data.open === true, event.data.reason || '');
                        break;
                    }
                    case 'yui_guide_rotate_compact_tool_wheel': {
                        if (!I.isStandaloneChatPage() || !document.body) break;
                        I.applyYuiGuideCompactToolWheelRotate(event.data);
                        break;
                    }
                    case 'yui_guide_set_compact_tool_wheel_index': {
                        if (!I.isStandaloneChatPage() || !document.body) break;
                        I.applyYuiGuideCompactToolWheelIndex(event.data);
                        break;
                    }
                    case 'yui_guide_chat_ready': {
                        if (I.isStandaloneChatPage()) break;
                        if (typeof I.replayPendingYuiGuideChatMessages === 'function') {
                            I.replayPendingYuiGuideChatMessages();
                        }
                        window.dispatchEvent(new CustomEvent('neko:yui-guide:external-chat-ready', {
                            detail: {
                                timestamp: event.data.timestamp || Date.now()
                            }
                        }));
                        break;
                    }
                    case 'yui_guide_compact_chat_ready': {
                        if (I.isStandaloneChatPage()) break;
                        // requestId 由本轮教程生成，主页据此忽略上一轮迟到的展开回执。
                        window.dispatchEvent(new CustomEvent('neko:yui-guide:compact-chat-ready', {
                            detail: event.data
                        }));
                        break;
                    }
                    case 'yui_guide_request_termination': {
                        window.dispatchEvent(new CustomEvent('neko:yui-guide:remote-termination-request', {
                            detail: {
                                sourcePage: event.data.sourcePage || '',
                                targetPage: event.data.targetPage || '',
                                reason: event.data.reason || 'skip',
                                tutorialReason: event.data.tutorialReason || 'skip',
                                timestamp: event.data.timestamp || Date.now()
                            }
                        }));
                        break;
                    }
                    case 'yui_guide_tutorial_lifecycle_ended': {
                        if (!I.isStandaloneChatPage() || !document.body) break;
                        if (typeof I.resetAppliedYuiGuideChatMessageIds === 'function') {
                            I.resetAppliedYuiGuideChatMessageIds();
                        }
                        I.clearYuiGuidePcOverlayBridgeState(event.data.reason || '', event.data.tutorialRunId || '');
                        break;
                    }
                    case 'request_avatar_capture': {
                        if (I.isStandaloneChatPage()) break;
                        var captureLanlanName = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
                        if (event.data.lanlan_name && (!captureLanlanName || event.data.lanlan_name !== captureLanlanName)) break;
                        var captureRequestId = event.data.requestId || '';
                        var captureMode = event.data.captureMode || 'avatar';
                        var includeSource = !!event.data.includeSourceDataUrl;
                        if (window.avatarPortrait && typeof window.avatarPortrait.capture === 'function') {
                            var captureOptions = captureMode === 'character_reference'
                                ? {
                                    width: 768, height: 1024, padding: 0.08,
                                    shape: 'square',
                                    background: 'transparent',
                                    cropMode: 'portrait',
                                    includeDataUrl: true,
                                    includeSourceDataUrl: false
                                }
                                : {
                                    width: 320, height: 320, padding: 0.035,
                                    shape: 'rounded', radius: 40,
                                    background: 'rgba(255, 255, 255, 0.96)',
                                    includeDataUrl: true,
                                    includeSourceDataUrl: includeSource
                                };
                            window.avatarPortrait.capture(captureOptions).then(function (result) {
                                var capturePayload = {
                                    requestId: captureRequestId,
                                    dataUrl: result.dataUrl || '',
                                    modelType: result.modelType || '',
                                    sourceDataUrl: captureOptions.includeSourceDataUrl ? (result.sourceDataUrl || '') : '',
                                    cropRectPixels: result.cropRectPixels || null
                                };
                                var sent = I.postYuiGuideMessageToChat('avatar_capture_result', capturePayload, { skipNativeRelay: true });
                                if (!sent) {
                                    // Preserve oversized manual-crop / character-reference binary
                                    // captures in pure Web & legacy Electron via same-partition
                                    // BroadcastChannel without relaxing CrossWindowBus's 512 KiB IPC limit.
                                    var electronBusActive = typeof I.isElectronCrossWindowBusActive === 'function'
                                        && I.isElectronCrossWindowBusActive();
                                    var deliveredFallback = false;
                                    if (
                                        !electronBusActive
                                        && I.nekoBroadcastChannel
                                        && typeof I.nekoBroadcastChannel.postLargeLocalBroadcastFallback === 'function'
                                    ) {
                                        deliveredFallback = I.nekoBroadcastChannel.postLargeLocalBroadcastFallback(
                                            Object.assign({
                                                action: 'avatar_capture_result',
                                                timestamp: Date.now()
                                            }, capturePayload)
                                        );
                                    }
                                    // In Electron IPC mode (or when no local BC exists), retry
                                    // without the optional large sourceDataUrl, or fail fast
                                    // instead of hanging the caller for 15 seconds.
                                    if (!deliveredFallback && capturePayload.sourceDataUrl) {
                                        deliveredFallback = I.postYuiGuideMessageToChat('avatar_capture_result', {
                                            requestId: captureRequestId,
                                            dataUrl: capturePayload.dataUrl,
                                            modelType: capturePayload.modelType,
                                            sourceDataUrl: '',
                                            cropRectPixels: capturePayload.cropRectPixels
                                        }, { skipNativeRelay: true });
                                    }
                                    if (!deliveredFallback) {
                                        I.postYuiGuideMessageToChat('avatar_capture_result', {
                                            requestId: captureRequestId,
                                            error: true
                                        }, { skipNativeRelay: true });
                                    }
                                }
                            }).catch(function (err) {
	                                console.error('[BroadcastChannel] avatar capture failed:', err);
	                                I.postYuiGuideMessageToChat('avatar_capture_result', {
	                                    requestId: captureRequestId,
	                                    error: true
	                                });
	                            });
	                        } else {
	                            I.postYuiGuideMessageToChat('avatar_capture_result', {
	                                requestId: captureRequestId,
	                                error: true
	                            });
	                        }
                        break;
                    }
                }
            };
        }
    } catch (e) {
        console.log('[BroadcastChannel] 初始化失败，将使用 postMessage 后备方案:', e);
    }

    bindStandaloneChatIdleActivityRelay();

    var yuiGuideStandaloneInteractionShield = null;
    var yuiGuideStandaloneInteractionShieldBlocker = null;
    var yuiGuideStandaloneGlobalInteractionShieldInstalled = false;
    var yuiGuideStandaloneInteractionShieldEvents = [
        'pointerdown',
        'pointerup',
        'pointermove',
        'mousedown',
        'mouseup',
        'mousemove',
        'click',
        'dblclick',
        'contextmenu',
        'touchstart',
        'touchmove',
        'touchend',
        'wheel',
        'dragstart'
    ];

    function isYuiGuideStandaloneSkipTarget(target) {
        var element = target && typeof target.closest === 'function'
            ? target
            : target && target.parentElement && typeof target.parentElement.closest === 'function'
            ? target.parentElement
            : null;
        return !!(
            element
            && element.closest('#neko-tutorial-skip-btn, [data-yui-skip-control], [data-yui-emergency-exit]')
        );
    }

    function isYuiGuideStandaloneMovementEvent(event) {
        return !!(
            event
            && (
                event.type === 'pointermove'
                || event.type === 'mousemove'
                || event.type === 'touchmove'
            )
        );
    }

    function blockYuiGuideStandaloneInteraction(event) {
        if (!event || isYuiGuideStandaloneSkipTarget(event.target || null)) {
            return;
        }
        if (isYuiGuideStandaloneMovementEvent(event)) {
            return;
        }
        if (event.isTrusted === false) {
            return;
        }
        if (typeof event.preventDefault === 'function' && event.cancelable !== false) {
            event.preventDefault();
        }
        if (typeof event.stopImmediatePropagation === 'function') {
            event.stopImmediatePropagation();
        }
        if (typeof event.stopPropagation === 'function') {
            event.stopPropagation();
        }
    }

    function setYuiGuideStandaloneGlobalInteractionShieldEnabled(enabled) {
        var shouldEnable = enabled === true;
        if (shouldEnable && yuiGuideStandaloneGlobalInteractionShieldInstalled) {
            return;
        }
        if (!shouldEnable && !yuiGuideStandaloneGlobalInteractionShieldInstalled) {
            return;
        }
        if (!yuiGuideStandaloneInteractionShieldBlocker) {
            yuiGuideStandaloneInteractionShieldBlocker = blockYuiGuideStandaloneInteraction;
        }
        yuiGuideStandaloneInteractionShieldEvents.forEach(function (type) {
            var options = type.indexOf('touch') === 0 || type === 'wheel'
                ? { capture: true, passive: false }
                : true;
            if (shouldEnable) {
                window.addEventListener(type, yuiGuideStandaloneInteractionShieldBlocker, options);
            } else {
                window.removeEventListener(type, yuiGuideStandaloneInteractionShieldBlocker, options);
            }
        });
        yuiGuideStandaloneGlobalInteractionShieldInstalled = shouldEnable;
    }

    function ensureYuiGuideStandaloneInteractionShield() {
        if (yuiGuideStandaloneInteractionShield && yuiGuideStandaloneInteractionShield.isConnected) {
            return yuiGuideStandaloneInteractionShield;
        }
        if (!document.body) {
            return null;
        }

        var shield = document.getElementById('yui-guide-standalone-interaction-shield');
        if (!shield) {
            shield = document.createElement('div');
            shield.id = 'yui-guide-standalone-interaction-shield';
            shield.setAttribute('aria-hidden', 'true');
            shield.setAttribute('data-yui-cursor-hidden', 'true');
            shield.style.position = 'fixed';
            shield.style.inset = '0';
            shield.style.zIndex = '2147483001';
            shield.style.background = 'transparent';
            shield.style.pointerEvents = 'auto';
            shield.style.touchAction = 'none';
            shield.style.userSelect = 'none';
            document.body.appendChild(shield);
        }

        if (!yuiGuideStandaloneInteractionShieldBlocker) {
            yuiGuideStandaloneInteractionShieldBlocker = blockYuiGuideStandaloneInteraction;
        }
        if (!shield.__yuiGuideStandaloneInteractionShieldInstalled) {
            yuiGuideStandaloneInteractionShieldEvents.forEach(function (type) {
                var options = type.indexOf('touch') === 0 || type === 'wheel'
                    ? { capture: true, passive: false }
                    : true;
                shield.addEventListener(type, yuiGuideStandaloneInteractionShieldBlocker, options);
            });
            shield.__yuiGuideStandaloneInteractionShieldInstalled = true;
        }
        yuiGuideStandaloneInteractionShield = shield;
        return shield;
    }

    function setYuiGuideStandaloneInteractionShieldEnabled(enabled) {
        var shouldEnable = enabled === true;
        if (!shouldEnable) {
            if (yuiGuideStandaloneInteractionShield) {
                yuiGuideStandaloneInteractionShield.hidden = true;
                yuiGuideStandaloneInteractionShield.style.pointerEvents = 'none';
            }
            if (document.body) {
                document.body.classList.remove('yui-guide-standalone-input-shield-active');
            }
            setYuiGuideStandaloneGlobalInteractionShieldEnabled(false);
            return;
        }

        var shield = ensureYuiGuideStandaloneInteractionShield();
        if (!shield) {
            return;
        }
        shield.hidden = false;
        shield.style.pointerEvents = 'auto';
        if (document.body) {
            document.body.classList.add('yui-guide-standalone-input-shield-active');
        }
        setYuiGuideStandaloneGlobalInteractionShieldEnabled(true);
    }

    I.applyYuiGuideChatLockState = function applyYuiGuideChatLockState(disabled) {
        if (!document.body) {
            return;
        }

        var locked = disabled !== false;
        document.body.classList.remove('yui-guide-chat-buttons-disabled');
        setYuiGuideStandaloneInteractionShieldEnabled(locked);

        var activeElement = document.activeElement;
        if (
            locked
            && activeElement
            && typeof activeElement.closest === 'function'
            && activeElement.closest('#react-chat-window-shell, #text-input-area')
            && typeof activeElement.blur === 'function'
        ) {
            activeElement.blur();
        }
    }

    function getReactChatWindowHost() {
        return window.reactChatWindowHost || null;
    }

    var YUI_GUIDE_COMPACT_CHAT_HOST_RETRY_DELAY_MS = 50;
    // 主页面等待 ready 的上限是 4.5 秒；最多重试 4 秒，为明确失败回执预留传输时间。
    var YUI_GUIDE_COMPACT_CHAT_HOST_RETRY_LIMIT = 80;

    I.ensureYuiGuideExternalChatExpanded = function ensureYuiGuideExternalChatExpanded() {
        var host = getReactChatWindowHost();
        if (!host || typeof host.openWindow !== 'function') {
            return false;
        }
        try {
            host.openWindow();
            return true;
        } catch (error) {
            console.warn('[YuiGuide] Failed to open external chat host:', error);
            return false;
        }
    }

    I.prepareYuiGuideCompactChatSurface = function prepareYuiGuideCompactChatSurface(message, hostRetryAttempt) {
        var requestId = message && message.requestId ? String(message.requestId) : '';
        if (!requestId) return false;

        var retryAttempt = Number.isFinite(Number(hostRetryAttempt))
            ? Math.max(0, Number(hostRetryAttempt))
            : 0;
        if (retryAttempt > 0) {
            if (
                I.yuiGuideCompactChatPrepareRequestId !== requestId
                || I.yuiGuidePcOverlayLifecycleClosed
                || !I.isYuiGuideMessageForCurrentLifecycle(message)
            ) {
                // 新教程、结束消息或新 requestId 已接管时，旧 host 重试不得再展开聊天窗。
                return false;
            }
        } else if (I.yuiGuideCompactChatPrepareRequestId === requestId) {
            // 同一请求可能同时经 BroadcastChannel 与原生 relay 到达；只保留一条准备/重试链。
            return true;
        } else {
            I.yuiGuideCompactChatPrepareRequestId = requestId;
            // host 尚未安装时无法读取折叠态；先清空旧请求快照，准备成功后再记录真实状态。
            I.yuiGuideCompactChatPrepareWasCollapsed = false;
        }

        var host = getReactChatWindowHost();
        var nativeBridge = window.nekoChatWindow || null;
        var hasNativePreparation = !!(
            nativeBridge
            && (
                typeof nativeBridge.prepareExpandedForTutorial === 'function'
                || typeof nativeBridge.ensureExpandedForTutorial === 'function'
            )
        );
        var hasReadyHost = !!(
            host
            && typeof host.openWindow === 'function'
            && typeof host.getChatSurfaceMode === 'function'
        );
        if (!hasNativePreparation && !hasReadyHost) {
            if (retryAttempt < YUI_GUIDE_COMPACT_CHAT_HOST_RETRY_LIMIT) {
                // /chat 会先加载 interpage relay、后安装 React host；在主页面握手超时内等待，
                // 不能把“host 尚未安装”当成胶囊已经展开。
                I.yuiGuideInterpageResources.setTimeout(function () {
                    I.prepareYuiGuideCompactChatSurface(message, retryAttempt + 1);
                }, YUI_GUIDE_COMPACT_CHAT_HOST_RETRY_DELAY_MS);
                return true;
            }
            I.postYuiGuideMessageToPet('yui_guide_compact_chat_ready', {
                requestId: requestId,
                ready: false,
                wasCollapsed: false,
                timestamp: Date.now()
            });
            return false;
        }

        var hostMode = host && typeof host.getChatSurfaceMode === 'function'
            ? host.getChatSurfaceMode()
            : '';
        var wasCollapsed = hostMode === 'minimized'
            || !!(nativeBridge && typeof nativeBridge.isCollapsed === 'function' && nativeBridge.isCollapsed());

        // 主页超时后已无法收到 ready 回执；按 request 保存真实初始形态，后续取消请求
        // 才能只恢复原本的毛球，而不把原本展开的胶囊错误折叠。
        I.yuiGuideCompactChatPrepareWasCollapsed = wasCollapsed;

        var nativePreparation = null;
        if (nativeBridge && typeof nativeBridge.prepareExpandedForTutorial === 'function') {
            try {
                nativePreparation = nativeBridge.prepareExpandedForTutorial();
            } catch (error) {
                // 同步调用失败与 Promise reject 语义一致，必须显式回执失败，
                // 否则 null 会被后续 Promise.resolve 当成成功准备完成。
                nativePreparation = { ready: false };
                console.warn('[YuiGuide] Failed to prepare native compact chat surface:', error);
            }
        } else if (nativeBridge && typeof nativeBridge.ensureExpandedForTutorial === 'function') {
            try {
                nativeBridge.ensureExpandedForTutorial();
            } catch (_) {
                // 旧桥接同步失败时同样不能向教程误报胶囊已经准备完成。
                nativePreparation = { ready: false };
            }
        }

        // 浏览器和旧版桌面桥仍需同步 React 自己的 minimized 状态；新版桌面桥会在
        // 原生展开完成后再次把 host 对齐到 compact，因此这一步是幂等的。
        var hostExpanded = I.ensureYuiGuideExternalChatExpanded();
        if (!hasNativePreparation && !hostExpanded) {
            // host 已安装但同步展开失败时必须明确回执失败，不能让 null 被当成成功。
            I.postYuiGuideMessageToPet('yui_guide_compact_chat_ready', {
                requestId: requestId,
                ready: false,
                wasCollapsed: wasCollapsed,
                timestamp: Date.now()
            });
            return false;
        }

        Promise.resolve(nativePreparation).then(function (result) {
            var nativeResult = result && typeof result === 'object' ? result : {};
            I.postYuiGuideMessageToPet('yui_guide_compact_chat_ready', {
                requestId: requestId,
                ready: nativeResult.ready !== false,
                wasCollapsed: nativeResult.wasCollapsed === true || wasCollapsed,
                timestamp: Date.now()
            });
        }).catch(function (error) {
            console.warn('[YuiGuide] Native compact chat preparation failed:', error);
            I.postYuiGuideMessageToPet('yui_guide_compact_chat_ready', {
                requestId: requestId,
                ready: false,
                wasCollapsed: wasCollapsed,
                timestamp: Date.now()
            });
        });
        return true;
    };

    I.restoreYuiGuideCompactChatSurface = function restoreYuiGuideCompactChatSurface(message) {
        if (!message) return false;
        var requestId = message.requestId ? String(message.requestId) : '';
        // restore 必须属于当前最近一次 prepare；快速重启教程时，旧 run 的迟到恢复
        // 不能把新教程刚展开的胶囊重新折叠。新版恢复消息始终携带 requestId。
        if (!requestId || I.yuiGuideCompactChatPrepareRequestId !== requestId) {
            return false;
        }
        var shouldRestoreCollapsed = message.wasCollapsed === true;
        if (message.restoreFromPrepareSnapshot === true) {
            // 超时恢复只信任当前 prepare 在聊天窗捕获的真实状态；主页的未知状态不能
            // 保守地当成毛球，否则原本展开的胶囊也会被错误折叠。
            shouldRestoreCollapsed = I.yuiGuideCompactChatPrepareWasCollapsed === true;
        }
        if (!shouldRestoreCollapsed) return false;
        if (requestId && I.yuiGuideCompactChatRestoreRequestId === requestId) {
            return true;
        }
        // BroadcastChannel 与原生 relay 可能各送一次；恢复动画同样只允许启动一次。
        I.yuiGuideCompactChatRestoreRequestId = requestId;

        var nativeBridge = window.nekoChatWindow || null;
        if (nativeBridge && typeof nativeBridge.restoreCollapsedAfterTutorial === 'function') {
            try {
                nativeBridge.restoreCollapsedAfterTutorial();
                return true;
            } catch (error) {
                console.warn('[YuiGuide] Failed to restore native collapsed chat surface:', error);
            }
        }

        var host = getReactChatWindowHost();
        if (host && typeof host.setChatSurfaceMode === 'function') {
            // 旧版桌面桥及浏览器环境没有原生恢复 API，仍通过现有 surface 状态机折叠。
            host.setChatSurfaceMode('minimized');
            return true;
        }
        return false;
    };

    function relayYuiGuideChatCommand(data) {
        var detail = data && typeof data === 'object' ? Object.assign({}, data) : {};
        window.dispatchEvent(new CustomEvent('neko:tutorial-overlay-relay', { detail: detail }));
        if (window.parent && window.parent !== window) {
            try {
                window.parent.postMessage({
                    action: '__nekoTutorialOverlayRelay',
                    detail: detail
                }, window.location.origin);
            } catch (e) {
                // Parent relay is best-effort; the local DOM event is the primary path.
            }
        }
    }

    I.applyYuiGuideChatInputLocked = function applyYuiGuideChatInputLocked(locked, reason) {
        var host = getReactChatWindowHost();
        if (host && typeof host.setHomeTutorialInputLocked === 'function') {
            host.setHomeTutorialInputLocked(locked === true, reason || 'externalized-chat-guide');
        }
    }

    I.applyYuiGuideCompactChatFixedLayout = function applyYuiGuideCompactChatFixedLayout(fixed) {
        if (!document.body) {
            return;
        }
        document.body.classList.toggle('yui-guide-compact-chat-fixed', fixed === true);
    }

    I.applyYuiGuideCompactHistoryOpen = function applyYuiGuideCompactHistoryOpen(open, reason) {
        var host = getReactChatWindowHost();
        if (host && typeof host.setCompactHistoryOpen === 'function') {
            host.setCompactHistoryOpen(open === true, reason || 'external-yui-guide');
        }
    }

    I.applyYuiGuideAvatarToolMenuOpen = function applyYuiGuideAvatarToolMenuOpen(open, reason) {
        var host = getReactChatWindowHost();
        if (host && typeof host.setAvatarToolMenuOpen === 'function') {
            host.setAvatarToolMenuOpen(open === true, reason || 'externalized-chat-guide');
        }
    }

    I.applyYuiGuideCompactToolFanOpen = function applyYuiGuideCompactToolFanOpen(open, reason) {
        var host = getReactChatWindowHost();
        if (host && typeof host.setCompactToolFanOpen === 'function') {
            host.setCompactToolFanOpen(open === true, reason || 'externalized-chat-guide');
        }
    }

    I.applyYuiGuideCompactToolWheelRotate = function applyYuiGuideCompactToolWheelRotate(payload) {
        var host = getReactChatWindowHost();
        if (!host || typeof host.rotateCompactToolWheel !== 'function') return;
        host.rotateCompactToolWheel(payload && payload.direction, payload && payload.stepCount, {
            reason: payload && payload.reason,
            forceFast: !payload || payload.forceFast !== false
        });
    }

    I.applyYuiGuideCompactToolWheelIndex = function applyYuiGuideCompactToolWheelIndex(payload) {
        var host = getReactChatWindowHost();
        if (!host || typeof host.setCompactToolWheelIndex !== 'function') return;
        host.setCompactToolWheelIndex(payload && payload.index, payload && payload.reason);
    }

    I.dispatchCrossWindowIdleActivity = function dispatchCrossWindowIdleActivity(detail) {
        window.dispatchEvent(new CustomEvent('neko:cross-window-user-activity', {
            detail: Object.assign({
                source: '',
                kind: 'interaction',
                via: 'broadcast-channel',
                timestamp: Date.now()
            }, detail || {})
        }));
    }

    function dispatchIdleReturnBallState(detail) {
        window.dispatchEvent(new CustomEvent('neko:idle-return-ball-state', {
            detail: Object.assign({
                action: 'idle_return_ball_state',
                source: '',
                reason: '',
                visible: false,
                tier: 'none',
                screenRect: null,
                timestamp: Date.now()
            }, detail || {})
        }));
    }

    function dispatchIdleChatMinimizedState(detail) {
        // The desktop shell republishes the effective minimized target through
        // preload after applying native window bounds and display scaling. The
        // renderer BroadcastChannel copy still carries the Web shell's 51px
        // geometry, so accepting both would create two competing authorities.
        if (window.__NEKO_DESKTOP_RUNTIME__) return false;
        window.dispatchEvent(new CustomEvent('neko:idle-chat-minimized-state', {
            detail: Object.assign({
                action: 'idle_chat_minimized_state',
                source: '',
                reason: '',
                available: true,
                minimized: false,
                screenRect: null,
                timestamp: Date.now(),
                via: 'broadcast-channel'
            }, detail || {}, {
                via: 'broadcast-channel'
            })
        }));
        return true;
    }

    function dispatchIdleChatCompactSurfaceState(detail) {
        window.dispatchEvent(new CustomEvent('neko:idle-chat-compact-surface-state', {
            detail: Object.assign({
                action: 'idle_chat_compact_surface_state',
                source: '',
                reason: '',
                available: true,
                visible: false,
                screenRect: null,
                timestamp: Date.now(),
                via: 'broadcast-channel'
            }, detail || {}, {
                via: 'broadcast-channel'
            })
        }));
    }

    function dispatchIdleCat1CompactMirrorState(detail) {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-compact-mirror-state', {
            detail: Object.assign({
                action: 'idle_cat1_compact_mirror_state',
                source: '',
                reason: '',
                active: false,
                surfaceScreenRect: null,
                anchorRatio: null,
                catRect: null,
                timestamp: Date.now(),
                via: 'broadcast-channel'
            }, detail || {}, {
                via: 'broadcast-channel'
            })
        }));
    }

    function dispatchIdleCat1PlayYarnVisibility(detail) {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-play-yarn-visibility', {
            detail: Object.assign({
                action: 'idle_cat1_play_yarn_visibility',
                source: '',
                hidden: false,
                timestamp: Date.now(),
                via: 'broadcast-channel'
            }, detail || {}, {
                via: 'broadcast-channel'
            })
        }));
    }

    function dispatchIdleCat1PlaygroundYarnRequest(detail) {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-playground-yarn-request', {
            detail: Object.assign({
                action: 'idle_cat1_playground_yarn_request',
                reason: 'cat1-playground-entry',
                source: '',
                trigger: 'cat1-question-mark',
                timestamp: Date.now(),
                via: 'broadcast-channel'
            }, detail || {}, {
                via: 'broadcast-channel'
            })
        }));
    }

    function dispatchIdleCat1PlaygroundYarnActivate(detail) {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-playground-yarn-activate', {
            detail: Object.assign({
                action: 'idle_cat1_playground_yarn_activate',
                activationId: detail && detail.activationId ? detail.activationId : '',
                reason: 'cat1-playground-yarn-click',
                source: '',
                trigger: 'yarn-click',
                timestamp: Date.now(),
                via: 'broadcast-channel'
            }, detail || {}, {
                via: 'broadcast-channel'
            })
        }));
    }

    function dispatchIdleChatPairMoveBounds(detail) {
        window.dispatchEvent(new CustomEvent('neko:idle-chat-pair-move-bounds', {
            detail: Object.assign({
                action: 'idle_chat_pair_move_bounds',
                source: '',
                screenRect: null,
                timestamp: Date.now(),
                via: 'broadcast-channel'
            }, detail || {}, {
                via: 'broadcast-channel'
            })
        }));
    }

    function broadcastCrossWindowIdleActivity(source, kind) {
        if (!I.isStandaloneChatPage()) return;

        var now = Date.now();
        if (now - I._lastCrossWindowIdleActivityAt < I.CROSS_WINDOW_IDLE_ACTIVITY_MIN_INTERVAL_MS) {
            return;
        }
        I._lastCrossWindowIdleActivityAt = now;

        var payload = {
            action: 'idle_activity',
            source: source || 'interaction',
            kind: kind === 'conversation' ? 'conversation' : 'interaction',
            lanlan_name: I.getCurrentLanlanName(),
            timestamp: now
        };

        I.postInterpageMessage(payload, { openerFallback: true });
    }

    function bindStandaloneChatIdleActivityRelay() {
        if (!I.isStandaloneChatPage()) return;

        document.addEventListener('pointerdown', function () {
            broadcastCrossWindowIdleActivity('pointerdown');
        }, true);
        document.addEventListener('keydown', function () {
            broadcastCrossWindowIdleActivity('keydown');
        }, true);
        document.addEventListener('touchstart', function () {
            broadcastCrossWindowIdleActivity('touchstart');
        }, { capture: true, passive: true });
        document.addEventListener('wheel', function () {
            broadcastCrossWindowIdleActivity('wheel');
        }, { capture: true, passive: true });
        window.addEventListener('neko:user-content-sent', function () {
            broadcastCrossWindowIdleActivity('user-content-sent', 'conversation');
        });
        window.addEventListener('neko:voice-session-started', function () {
            broadcastCrossWindowIdleActivity('voice-session-started', 'conversation');
        });
    }

    Object.assign(window.appInterpage, I.mod || {});
})();
