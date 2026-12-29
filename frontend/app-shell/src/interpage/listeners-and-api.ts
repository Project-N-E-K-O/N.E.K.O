/**
 * frontend/app-shell/src/interpage/listeners-and-api.ts
 * Final interpage wiring: channel message binding, pagehide/pageshow/DOM
 * relays, postMessage/storage fallbacks, resetToDefaultModel, public
 * window.appInterpage + backward-compatible window globals, and app-shell
 * domain registration (`interpage`).
 *
 * Strictly zero top-level side effects: all runtime initialization happens
 * exclusively inside `initInterpageDomain()`, triggered by
 * `<script src="/static/dist/app-shell/init.js" data-init-domain="interpage">`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import type { AppShellRegistry } from '@neko/shared-contracts';
import {
    createInterpageRuntime,
    initBootstrapResourcesAndModelReload,
    type InterpageRuntime,
} from './bootstrap-resources-and-model-reload';
import { initComposerVoiceSync } from './composer-voice-sync';
import { initCrossWindowBroadcastAndBridge } from './cross-window-broadcast-and-bridge';
import { initGuideMessageRelay } from './guide-message-relay';
import { initGuideOverlay } from './guide-overlay';
import { initGuideTargets } from './guide-targets';

export const INTERPAGE_DOMAIN = 'interpage' as const;

export const INTERPAGE_REQUIRED_GLOBALS: readonly string[] = Object.freeze([
    'appState',
    'nekoCrossWindowBus',
    'YuiGuideCommon',
]);

const DEFAULT_LIVE2D_MODEL_NAME = 'yui-lolita';
const GOODBYE_COMPOSER_REQUEST_RETRY_DELAYS_MS: readonly number[] = Object.freeze([
    100,
    300,
    700,
    1500,
    3000,
    5000,
]);

export function initListenersAndApi(rt: InterpageRuntime): void {
    // Bind icebreaker Electron/storage listeners and drain preload queue now
    // that `isStandaloneChatPage` and `nekoBroadcastChannel` are initialized.
    if (typeof rt.bindIcebreakerBridgeRuntime === 'function') {
        rt.bindIcebreakerBridgeRuntime();
    }

    // Bind cross-window relay handlers only after all lifecycle helpers across
    // the interpage modules are initialized.
    if (rt.nekoBroadcastChannel && typeof rt.handleNekoBroadcastMessage === 'function') {
        rt.nekoBroadcastChannel.onmessage = rt.handleNekoBroadcastMessage;
    }
    rt.yuiGuideInterpageResources.addEventListener(
        window,
        'neko:tutorial-overlay-relay',
        rt.handleYuiGuideRelayedCustomEvent
    );
    rt.yuiGuideInterpageResources.addEventListener(
        window,
        'message',
        rt.handleYuiGuideRelayedWindowMessage
    );

    function cleanupAppInterpageTransientResources(): void {
        let compactSurfaceTerminalPosted = true;
        if (typeof rt.isStandaloneChatPage === 'function' && rt.isStandaloneChatPage()) {
            compactSurfaceTerminalPosted = rt.postIdleChatCompactSurfaceUnavailable('pagehide') !== false;
        }
        rt.cancelDesktopGuideChat();
        rt.clearYuiGuideChatFlushTimer();
        rt.clearIcebreakerBridgeFlushTimer();
        if (typeof rt.cancelPendingYuiGuideAvatarToolClick === 'function') {
            rt.cancelPendingYuiGuideAvatarToolClick();
        }
        // A failed terminal deliberately retains the last positive heartbeat so
        // its next tick can retry the unavailable state.
        if (compactSurfaceTerminalPosted) rt.stopIdleChatCompactSurfaceHeartbeat();
        rt.clearYuiGuideChatSpotlightTracking();
    }

    rt.yuiGuideInterpageResources.addEventListener(window, 'pagehide', cleanupAppInterpageTransientResources);

    function restoreIdleChatCompactSurfaceAfterPageShow(evt: any): void {
        if (!evt || evt.persisted !== true || !rt.isStandaloneChatPage()) return;
        if (document.hidden || !rt.isIdleChatSurfaceAvailable()) return;
        const chatHost = window.reactChatWindowHost;
        if (chatHost && typeof chatHost.republishCompactSurfaceLayoutChange === 'function') {
            chatHost.republishCompactSurfaceLayoutChange('pageshow-persisted');
        }
        if (chatHost && typeof chatHost.scheduleCompactMinimizeBallTracking === 'function') {
            chatHost.scheduleCompactMinimizeBallTracking();
        }
    }

    rt.yuiGuideInterpageResources.addEventListener(window, 'pageshow', restoreIdleChatCompactSurfaceAfterPageShow);

    rt.yuiGuideInterpageResources.addEventListener(window, 'neko:yui-guide:handoff-sent', function (evt: any) {
        if (rt._isRelayingYuiGuideHandoffSent) return;
        rt.postInterpageMessage({
            action: 'handoff_sent',
            detail: evt.detail || {},
            timestamp: Date.now()
        });
    });

    // =====================================================================
    // Cross-window avatar forwarding via BroadcastChannel
    // =====================================================================

    // Pet 窗口（/index）捕获头像后，通过 BC 广播给 Chat 窗口
    rt.yuiGuideInterpageResources.addEventListener(window, 'chat-avatar-preview-updated', function (evt: any) {
        // A follower's refresh is display-only, including on the shared broadcast channel.
        if (rt.isStandaloneChatPage()) return;
        // source === 'ipc' 表示此事件来自 BC 注入（setExternalAvatar），不回传避免循环
        const eventSource = evt.detail && evt.detail.source;
        if (eventSource === 'ipc' || eventSource === 'tutorial_override' || eventSource === 'tutorial_override_clear') return;
        const dataUrl = evt.detail && evt.detail.dataUrl;
        if (!dataUrl) return;
        rt.postYuiGuideMessageToChat('avatar_updated', {
            lanlan_name: (window.lanlan_config && window.lanlan_config.lanlan_name) || '',
            dataUrl: dataUrl,
            modelType: (evt.detail && evt.detail.modelType) || ''
        });
    });

    function relayIdleChatMinimizedState(evt: any): void {
        const detail = evt && evt.detail && typeof evt.detail === 'object' ? evt.detail : null;
        if (!detail || detail.via === 'broadcast-channel') return;
        const sourceUpdatedAt = Number(detail.timestamp);
        const lifecycleSequence = Number(detail.lifecycleSequence);
        if (
            !Number.isFinite(sourceUpdatedAt) || sourceUpdatedAt <= 0
            || !Number.isSafeInteger(lifecycleSequence) || lifecycleSequence <= 0
        ) return;
        if (
            detail.available !== false
            && typeof rt.canResumeIdleChatCompactSurfaceLifecycle === 'function'
            && !rt.canResumeIdleChatCompactSurfaceLifecycle(detail)
        ) return;
        const payload = Object.assign({
            action: 'idle_chat_minimized_state',
            source: 'chat-window',
            lanlan_name: rt.getCurrentCharacterName(),
            timestamp: Date.now()
        }, detail);
        if (!rt.postInterpageMessage(payload)) return;
        let compactSurfaceWasUnavailable = false;
        if (detail.available !== false && typeof rt.resumeIdleChatCompactSurfaceLifecycle === 'function') {
            compactSurfaceWasUnavailable = rt.resumeIdleChatCompactSurfaceLifecycle(detail) === true;
        }
        if (compactSurfaceWasUnavailable && detail.minimized !== true) {
            const chatHost = window.reactChatWindowHost;
            if (chatHost && typeof chatHost.republishCompactSurfaceLayoutChange === 'function') {
                chatHost.republishCompactSurfaceLayoutChange('native-availability-restored');
            }
            if (chatHost && typeof chatHost.scheduleCompactMinimizeBallTracking === 'function') {
                chatHost.scheduleCompactMinimizeBallTracking();
            }
        }
    }

    rt.yuiGuideInterpageResources.addEventListener(window, 'neko:idle-chat-minimized-state', relayIdleChatMinimizedState);

    rt.yuiGuideInterpageResources.addEventListener(window, 'neko:compact-surface-layout-change', function (evt: any) {
        const detail = evt && evt.detail && typeof evt.detail === 'object' ? evt.detail : null;
        rt.postIdleChatCompactSurfaceState(detail);
    });

    // Chat 窗口初始化时，向 Pet 窗口请求当前已缓存的头像
    if (rt.isStandaloneChatPage()) {
        rt.yuiGuideInterpageResources.addEventListener(document, 'visibilitychange', function () {
            if (document.hidden || !rt.isIdleChatSurfaceAvailable()) {
                // hidden 页面仍会被 Electron 的 backgroundThrottling:false 定时唤醒；
                // 先广播终止态，再停掉 compact 顶边坐标心跳。
                rt.postIdleChatCompactSurfaceUnavailable('visibility-hidden');
                return;
            }
            const chatHost = window.reactChatWindowHost;
            if (chatHost && typeof chatHost.republishCompactSurfaceLayoutChange === 'function') {
                // 生命周期恢复不是几何变化；显式重发一次，不能让相同 snapshot 的去重吞掉 available:true。
                chatHost.republishCompactSurfaceLayoutChange('visibility-visible');
            }
            if (chatHost && typeof chatHost.scheduleCompactMinimizeBallTracking === 'function') {
                chatHost.scheduleCompactMinimizeBallTracking();
            }
        });
        let goodbyeComposerRequestRetryIndex = 0;
        let goodbyeComposerRequestTimer = 0;
        const postAvatarRequest = function () {
            // Use the same applied name that the avatar_updated receiver checks.
            const name = window.lanlan_config?.lanlan_name;
            if (!name || window.appState?.isSwitchingCatgirl) return;
            rt.postYuiGuideMessageToPet('request_avatar', { lanlan_name: name });
        };
        const scheduleGoodbyeComposerRequest = function (delayMs?: number) {
            rt.yuiGuideInterpageResources.clearTimeout(goodbyeComposerRequestTimer);
            goodbyeComposerRequestTimer = rt.yuiGuideInterpageResources.setTimeout(function () {
                goodbyeComposerRequestTimer = 0;
                postGoodbyeComposerRequest();
            }, Math.max(0, delayMs || 0));
        };
        const postGoodbyeComposerRequest = function () {
            if (rt.requestGoodbyeChatComposerHiddenState('standalone-chat-state-request')) {
                goodbyeComposerRequestRetryIndex = 0;
                return;
            }
            if (goodbyeComposerRequestRetryIndex < GOODBYE_COMPOSER_REQUEST_RETRY_DELAYS_MS.length) {
                scheduleGoodbyeComposerRequest(
                    GOODBYE_COMPOSER_REQUEST_RETRY_DELAYS_MS[goodbyeComposerRequestRetryIndex++]
                );
            }
        };
        const postStandaloneChatStateRequests = function () {
            postAvatarRequest();
            rt.requestVoiceChatComposerHiddenState();
            scheduleGoodbyeComposerRequest(0);
        };
        if (
            rt.nekoBroadcastChannel
            || rt.getGoodbyeChatComposerHiddenElectronBridge()
            || rt.getVoiceChatComposerHiddenElectronBridge()
        ) {
            // Tray reload can deliver config-injected before the character check finishes.
            // A cached Pet portrait may be the only update while the model loads.
            if (window.pageConfigReady && !window.lanlan_config?.lanlan_name) {
                const attempt = window.appState?._switchAttemptCounter || 0;
                window.pageConfigReady.then(function () {
                    if ((window.appState?._switchAttemptCounter || 0) !== attempt) return;
                    if (!window.appChatAvatar?.getModelAvatarDataUrl?.()) postAvatarRequest();
                }, function () { /* No confirmed character to request. */ });
            } else {
                postAvatarRequest();
            }
            rt.requestVoiceChatComposerHiddenState();
            postGoodbyeComposerRequest();
            rt.postYuiGuideMessageToPet('request_tutorial_chat_identity');
            rt.postYuiGuideMessageToPet('yui_guide_chat_ready', {
                supportsTutorialLease: !window.location.pathname.startsWith('/chat_full')
            });
            rt.yuiGuideInterpageResources.setTimeout(rt.drainPendingYuiGuideChatBridgeQueue, 0);
            // 配置注入后重新请求头像、语音与 goodbye 输入栏状态。
            rt.yuiGuideInterpageResources.addEventListener(window, 'neko:config-injected', postStandaloneChatStateRequests);
            rt.yuiGuideInterpageResources.addEventListener(window, 'neko:request-goodbye-chat-composer-hidden-state', function () {
                scheduleGoodbyeComposerRequest(0);
            });
            rt.yuiGuideInterpageResources.addEventListener(window, 'focus', function () {
                rt.requestVoiceChatComposerHiddenState();
                scheduleGoodbyeComposerRequest(0);
            });
            rt.yuiGuideInterpageResources.addEventListener(document, 'visibilitychange', function () {
                if (!document.hidden) {
                    rt.requestVoiceChatComposerHiddenState();
                    scheduleGoodbyeComposerRequest(0);
                }
            });
        }
    }

    // =====================================================================
    // postMessage listeners (fallback for memory_edited & model_saved)
    // =====================================================================

    // Memory-edited from iframe (postMessage fallback)
    window.addEventListener('message', async function (event) {
        // Security: same-origin check
        if (event.origin !== window.location.origin) {
            console.warn('[Security] 拒绝来自不同源的 memory_edited 消息:', event.origin);
            return;
        }

        if (event.data && event.data.type === 'memory_edited') {
            await rt.handleMemoryEdited(event.data.catgirl_name);
        }
    });

    // Model-saved / reload_model / window geometry from model_manager (postMessage fallback)
    window.addEventListener('message', async function (event: any) {
        // Security: same-origin check
        if (event.origin !== window.location.origin) {
            console.warn('[Security] 拒绝来自不同源的消息:', event.origin);
            return;
        }

        // Verify source is a known window (opener or child)
        if (event.source && event.source !== window.opener && !event.source.parent) {
            console.warn('[Security] 拒绝来自未知窗口的消息');
            return;
        }

        if (
            event.data
            && (
                event.data.action === 'model_saved'
                || event.data.action === 'reload_model'
                || event.data.action === 'reload_model_parameters'
                || event.data.action === 'model_manager_window_state'
            )
        ) {
            // Deduplicate: same message arrives via both BC and postMessage
            if (
                !rt.shouldBypassYuiGuideMessageDedup(event.data.action, event.data)
                && rt.isDuplicateMessage(event.data.action, event.data.timestamp)
            ) {
                console.log('[Model] 跳过重复 postMessage:', event.data.action);
                return;
            }
            if (event.data.action === 'reload_model_parameters') {
                await rt.handleReloadModelParametersMessage(event.data);
                return;
            }
            if (event.data.action === 'model_manager_window_state') {
                rt.handleModelManagerWindowState(event.data);
                return;
            }
            console.log('[Model] 通过 postMessage 收到模型重载通知');
            await rt.handleModelReload(event.data?.lanlan_name, event.data?.reloadOptions);
        }
    });

    // 参数编辑器在 BroadcastChannel 不可用时使用 localStorage 触发跨窗口消息。
    window.addEventListener('storage', async function (event) {
        if (event.key !== 'nekopage_message' || !event.newValue) return;
        let message: any;
        try {
            message = JSON.parse(event.newValue);
        } catch (_) {
            return;
        }
        if (
            !message
            || (
                message.action !== 'reload_model_parameters'
                && message.action !== 'model_manager_window_state'
            )
        ) return;
        if (rt.isDuplicateMessage(message.action, message.timestamp)) return;
        if (message.action === 'model_manager_window_state') {
            rt.handleModelManagerWindowState(message);
            return;
        }
        await rt.handleReloadModelParametersMessage(message);
    });

    // 音色应用页的后备通道：没有 BroadcastChannel 时使用 postMessage 同步准备态
    window.addEventListener('message', function (event) {
        if (event.origin !== window.location.origin) {
            console.warn('[Security] 拒绝来自不同源的音色切换消息:', event.origin);
            return;
        }
        const data = event.data || {};
        if (data.action !== 'voice_config_switching' && data.type !== 'voice_config_switching') {
            return;
        }
        rt.handleVoiceConfigSwitchingMessage(data);
    });

    window.addEventListener('neko:electron-goodbye-chat-composer-hidden', function (event: any) {
        rt.handleGoodbyeChatComposerHiddenMessage((event && event.detail) || {}, 'electron-ipc');
    });

    window.addEventListener('neko:electron-voice-chat-composer-hidden', function (event: any) {
        rt.handleVoiceChatComposerHiddenMessage((event && event.detail) || {});
    });

    window.addEventListener('neko:config-injected', function (event: any) {
        const detail = (event && event.detail) || {};
        const characterName = rt.getCurrentCharacterName() || detail.lanlan_name || '';
        rt.consumePendingVoiceChatComposerHiddenMessage(characterName);
        rt.consumePendingGoodbyeChatComposerHiddenMessage(characterName);
    });

    window.addEventListener('message', function (event) {
        if (event.origin !== window.location.origin) {
            console.warn('[Security] 拒绝来自不同源的 idle_activity 消息:', event.origin);
            return;
        }
        const data = event.data || {};
        if (data.action !== 'idle_activity' && data.type !== 'idle_activity') {
            return;
        }
        if (rt.isDuplicateMessage('idle_activity', data.timestamp)) {
            return;
        }
        const idleCurrentName = rt.getCurrentCharacterName();
        if (data.lanlan_name && (!idleCurrentName || data.lanlan_name !== idleCurrentName)) {
            return;
        }
        rt.dispatchCrossWindowIdleActivity({
            source: data.source || 'interaction',
            kind: data.kind === 'conversation' ? 'conversation' : 'interaction',
            via: 'post-message',
            timestamp: data.timestamp || Date.now()
        });
    });

    // N.E.K.O.-PC 多窗口兜底：由 Electron 主进程广播音色切换准备态
    window.addEventListener('neko:electron-voice-config-switching', function (event: any) {
        rt.handleVoiceConfigSwitchingMessage((event && event.detail) || {});
    });

    // =====================================================================
    // Reset current avatar to the built-in default Live2D model
    //
    // Triggered from the Electron tray "Advanced Settings → Reset to Default
    // Avatar" menu via the `reset-to-default-model` IPC. Persists the change
    // through the standard PUT /api/characters/catgirl/l2d/<name> endpoint so
    // the choice survives a reload, then triggers handleModelReload to swap
    // the current MMD/VRM/Live2D model live.
    // =====================================================================
    let _resetToDefaultModelInFlight = false;

    async function resetToDefaultModel(): Promise<{ success: boolean; error?: string }> {
        if (_resetToDefaultModelInFlight) {
            console.log('[Model] resetToDefaultModel 已在执行中，忽略重复请求');
            return { success: false, error: 'already_in_flight' };
        }
        _resetToDefaultModelInFlight = true;

        const characterName = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
        try {
            // Fail-fast when there is no character context. This happens if the
            // tray IPC fires before `neko:config-injected`, or on a sub-window
            // that never received the injection. Without lanlan_name we cannot
            // PUT the persistence change, and handleModelReload('') would
            // simply re-fetch the unchanged config — masking a no-op as success.
            if (!characterName) {
                console.warn('[Model] resetToDefaultModel: 当前没有 lanlan_name，无法持久化默认模型设置');
                throw new Error('missing_lanlan_name');
            }

            async function ensureReturnedFromGoodbye(): Promise<void> {
                // 标准回来链会恢复 Electron Pet 的完整 viewport、解除资源暂停并
                // 清掉 goodbye 标志。无条件调用还能加入一条已经开始、但 manager
                // 标志恰好已清除的 return lifecycle。
                if (window.appUi && typeof window.appUi.returnFromGoodbye === 'function') {
                    const returnedFromGoodbye = await window.appUi.returnFromGoodbye({
                        source: 'reset-to-default-model',
                        retryViewportRestore: true
                    });
                    if (!returnedFromGoodbye) {
                        throw new Error('goodbye_return_failed');
                    }
                    return;
                }

                const visibleReturnContainer = document.querySelector(
                    '[id$="-return-button-container"][data-neko-return-visible="true"]'
                );
                const goodbyeActive = typeof window.isNekoGoodbyeModeActive === 'function'
                    ? window.isNekoGoodbyeModeActive()
                    : !!(
                        (window.live2dManager && window.live2dManager._goodbyeClicked)
                        || (window.vrmManager && window.vrmManager._goodbyeClicked)
                        || (window.mmdManager && window.mmdManager._goodbyeClicked)
                    );
                const returnTransitionActive = typeof window.isNekoModelCatTransitionActive === 'function'
                    && window.isNekoModelCatTransitionActive();
                if (goodbyeActive || visibleReturnContainer || returnTransitionActive) {
                    throw new Error('goodbye_return_unavailable');
                }
            }

            // 直接热重载会移除唯一可见的回来控件，却把新的 Live2D 留在
            // 160x160 carrier 外。持久化前先完整回来。
            await ensureReturnedFromGoodbye();

            // Persist the change so that future reloads keep the default avatar.
            const putUrl = '/api/characters/catgirl/l2d/' + encodeURIComponent(characterName);
            const putResp = await fetch(putUrl, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    model_type: 'live2d',
                    live2d: DEFAULT_LIVE2D_MODEL_NAME,
                    live2d_idle_animation: null
                })
            });
            if (!putResp.ok) {
                let errText = '';
                try { errText = await putResp.text(); } catch (_) {}
                throw new Error('HTTP ' + putResp.status + (errText ? (': ' + errText) : ''));
            }

            // Trigger the live model swap. handleModelReload re-fetches the
            // page_config, so it will pick up the freshly-saved default Live2D
            // model and recycle the VRM/MMD overlays as needed.
            // suppressToast: this caller owns the success/failure toast.
            // throwOnError: handleModelReload's own catch swallows errors; we
            // need them surfaced so the reset doesn't report success after a
            // failed hot-swap.
            const reloadOpts = { suppressToast: true, throwOnError: true };
            if (typeof rt.handleModelReload === 'function') {
                await rt.handleModelReload(characterName, reloadOpts);
            } else if (typeof window.handleModelReload === 'function') {
                await window.handleModelReload(characterName, reloadOpts);
            } else {
                console.warn('[Model] handleModelReload 不可用，跳过热切换');
            }

            try {
                if (typeof window.showStatusToast === 'function') {
                    window.showStatusToast(
                        (window.t && window.t('model.resetToDefaultSuccess')) || '已恢复默认模型',
                        3000
                    );
                }
            } catch (_) {}

            return { success: true };
        } catch (e: any) {
            console.error('[Model] 恢复默认模型失败:', e);
            try {
                if (typeof window.showStatusToast === 'function') {
                    window.showStatusToast(
                        (window.t && window.t('model.resetToDefaultFailed')) || '恢复默认模型失败',
                        4000
                    );
                }
            } catch (_) {}
            return { success: false, error: (e && e.message) || String(e) };
        } finally {
            _resetToDefaultModelInFlight = false;
        }
    }

    // =====================================================================
    // Public API
    // =====================================================================

    rt.mod.nekoBroadcastChannel = rt.nekoBroadcastChannel;
    rt.mod.prepareClickGuideChat = rt.prepareClickGuideChat;
    rt.mod.handleModelReload = rt.handleModelReload;
    rt.mod.resetToDefaultModel = resetToDefaultModel;
    rt.mod.handleHideMainUI = rt.handleHideMainUI;
    rt.mod.handleShowMainUI = rt.handleShowMainUI;
    rt.mod.isMainUIHiddenByModelManager = rt.isMainUIHiddenByModelManager;
    rt.mod.handleMemoryEdited = rt.handleMemoryEdited;
    rt.mod.cleanupLive2DOverlayUI = rt.cleanupLive2DOverlayUI;
    rt.mod.cleanupVRMOverlayUI = rt.cleanupVRMOverlayUI;
    rt.mod.cleanupMMDOverlayUI = rt.cleanupMMDOverlayUI;
    rt.mod.cleanupPNGTuberOverlayUI = rt.cleanupPNGTuberOverlayUI;
    rt.mod.syncVoiceChatComposerHidden = rt.syncVoiceChatComposerHidden;
    rt.mod.shouldKeepVoiceComposerHidden = rt.shouldKeepVoiceComposerHidden;
    rt.mod.applyVoiceComposerHiddenFromActive = rt.applyVoiceComposerHiddenFromActive;
    rt.mod.postVoiceChatComposerHiddenElectron = rt.postVoiceChatComposerHiddenElectron;
    rt.mod.handleVoiceChatComposerHiddenMessage = rt.handleVoiceChatComposerHiddenMessage;
    rt.mod.requestVoiceChatComposerHiddenState = rt.requestVoiceChatComposerHiddenState;
    rt.mod.consumePendingVoiceChatComposerHiddenMessage = rt.consumePendingVoiceChatComposerHiddenMessage;
    rt.mod.applyGoodbyeChatComposerHidden = rt.applyGoodbyeChatComposerHidden;
    rt.mod.postGoodbyeChatComposerHiddenElectron = rt.postGoodbyeChatComposerHiddenElectron;
    rt.mod.handleGoodbyeChatComposerHiddenMessage = rt.handleGoodbyeChatComposerHiddenMessage;
    rt.mod.postGoodbyeChatComposerHiddenState = rt.postGoodbyeChatComposerHiddenState;
    rt.mod.requestGoodbyeChatComposerHiddenState = rt.requestGoodbyeChatComposerHiddenState;
    rt.mod.postCatLocalTextSubmit = rt.postCatLocalTextSubmit;
    rt.mod.postIcebreakerBridgeEvent = rt.postIcebreakerBridgeEvent;
    rt.mod.postIcebreakerChoiceSelected = rt.postIcebreakerChoiceSelected;
    rt.mod.postIcebreakerFreeTextSubmitted = rt.postIcebreakerFreeTextSubmitted;
    rt.mod.isVoiceConfigSwitching = rt.isVoiceConfigSwitching;
    rt.mod.waitForVoiceConfigSwitchReady = rt.waitForVoiceConfigSwitchReady;
    rt.mod.applyTutorialChatIdentityOverride = rt.applyTutorialChatIdentityOverride;

    // Backward-compatible window globals
    window.handleModelReload = rt.handleModelReload;
    window.resetToDefaultModel = resetToDefaultModel;
    window.handleHideMainUI = rt.handleHideMainUI;
    window.handleShowMainUI = rt.handleShowMainUI;
    window.isMainUIHiddenByModelManager = rt.isMainUIHiddenByModelManager;
    window.cleanupLive2DOverlayUI = rt.cleanupLive2DOverlayUI;
    window.cleanupVRMOverlayUI = rt.cleanupVRMOverlayUI;
    window.cleanupMMDOverlayUI = rt.cleanupMMDOverlayUI;
    window.cleanupPNGTuberOverlayUI = rt.cleanupPNGTuberOverlayUI;
    window.syncVoiceChatComposerHidden = rt.syncVoiceChatComposerHidden;
    window.shouldKeepVoiceComposerHidden = rt.shouldKeepVoiceComposerHidden;
    window.applyGoodbyeChatComposerHidden = rt.applyGoodbyeChatComposerHidden;
    window.postGoodbyeChatComposerHiddenState = rt.postGoodbyeChatComposerHiddenState;
    window.requestGoodbyeChatComposerHiddenState = rt.requestGoodbyeChatComposerHiddenState;
    window.postCatLocalTextSubmit = rt.postCatLocalTextSubmit;
    window.isVoiceConfigSwitching = rt.isVoiceConfigSwitching;
    window.waitForVoiceConfigSwitchReady = rt.waitForVoiceConfigSwitchReady;

    window.appInterpage = window.appInterpage || {};
    Object.assign(window.appInterpage, rt.mod);
}

export function initInterpageDomain(): InterpageRuntime {
    const rt = createInterpageRuntime();
    initBootstrapResourcesAndModelReload(rt);
    initComposerVoiceSync(rt);
    initCrossWindowBroadcastAndBridge(rt);
    initGuideMessageRelay(rt);
    initGuideOverlay(rt);
    initGuideTargets(rt);
    initListenersAndApi(rt);
    return rt;
}

export function registerInterpageDomain(registry: AppShellRegistry): void {
    registry.registerDomain(INTERPAGE_DOMAIN, {
        requiresGlobals: INTERPAGE_REQUIRED_GLOBALS,
        init: () => {
            initInterpageDomain();
        },
    });
}
