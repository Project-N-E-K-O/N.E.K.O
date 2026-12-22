/**
 * frontend/app-shell/src/interpage/guide-message-relay.ts
 * CrossWindowBus channel adapter, central broadcast message dispatcher,
 * standalone chat interaction shield, compact chat prepare/restore lifecycle,
 * and cross-window idle activity relay.
 *
 * Strictly zero top-level side effects.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { blockGuideInteraction, setGuideCaptureListeners } from '@neko/shared-yui-guide/interaction';
import type {
    DesktopGuideLease,
    InterpageChannelLike,
    InterpageRuntime,
} from './bootstrap-resources-and-model-reload';

const LEGACY_EXTERNAL_CHILD_ACTIONS: Readonly<Record<string, true>> = Object.freeze({
    catgirl_switched: true,
    catgirl_switch_recovery_state: true,
    catgirl_switch_recovery_retry_superseded: true
});

const YUI_GUIDE_STANDALONE_INTERACTION_SHIELD_EVENTS: readonly string[] = Object.freeze([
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
]);

const YUI_GUIDE_COMPACT_CHAT_HOST_RETRY_DELAY_MS = 50;
// 主页面等待 ready 的上限是 4.5 秒；最多重试 4 秒，为明确失败回执预留传输时间。
const YUI_GUIDE_COMPACT_CHAT_HOST_RETRY_LIMIT = 80;
const YUI_GUIDE_COMPACT_CHAT_PREPARE_TIMEOUT_MS = 4500;
const TUTORIAL_LEASE_TTL_MS = 30000;
const TUTORIAL_RELEASE_ACK_TIMEOUT_MS = 1000;
const TUTORIAL_LEASE_RENEW_MS = TUTORIAL_LEASE_TTL_MS / 2;
const TUTORIAL_RENEW_RETRY_MS = [1000, 3000] as const;
const YUI_GUIDE_AVATAR_TOOL_CLICK_RETRY_DELAY_MS = 50;
const YUI_GUIDE_AVATAR_TOOL_CLICK_MAX_RETRIES = 40;
const YUI_GUIDE_AVATAR_TOOL_CLICK_MAX_WAIT_MS = 2000;
const YUI_GUIDE_AVATAR_TOOL_CLICK_OPEN_PROMISE_TIMEOUT_MS = 30000;
const YUI_GUIDE_AVATAR_TOOL_CLICK_DEFERRED_OPEN_TIMEOUT_MS = 10000;
const YUI_GUIDE_AVATAR_TOOL_CLICK_MAX_REOPENS = 4;
const YUI_GUIDE_AVATAR_TOOL_CLICK_DEDUP_TTL_MS = 5000;
const YUI_GUIDE_AVATAR_TOOL_MUTATION_ATTRIBUTES: readonly string[] = Object.freeze([
    'disabled',
    'aria-disabled',
    'hidden',
    'aria-hidden',
    'data-hang-editing',
    'data-compact-tool-editing',
    'class',
    'style'
]);

type AvatarToolClickWaiterStage =
    | 'opening'
    | 'waiting-for-deferred-open'
    | 'waiting-for-host-open'
    | 'waiting-for-button';

interface AvatarToolClickWaiter {
    id: number;
    dedupKey: string;
    message: Record<string, any> | null | undefined;
    reason: string;
    tutorialRunId: string;
    startEpoch: number;
    startInvalidationEpoch: number;
    startLifecycleRunId: string;
    stage: AvatarToolClickWaiterStage;
    deferredReason: string;
    openInvoked: boolean;
    openedEventSeen: boolean;
    modelManagerUnhiddenEventSeen: boolean;
    clicking: boolean;
    settled: boolean;
    buttonRetryCount: number;
    buttonWaitDeadlineAt: number;
    openDeadlineAt: number;
    deferredDeadlineAt: number;
    reopenCount: number;
    retryTimerId: number;
    deferredTimeoutId: number;
    openedEventListener: ((event: any) => void) | null;
    modelManagerHiddenListener: ((event: any) => void) | null;
    domObserver: MutationObserver | null;
}

export function initGuideMessageRelay(rt: InterpageRuntime): void {
    rt.yuiGuideCompactChatPrepareRequestId = '';
    rt.yuiGuideCompactChatPrepareWasCollapsed = false;
    rt.yuiGuideCompactChatRestoreRequestId = '';
    const yuiGuideAvatarToolClickCompletedKeys: Record<string, true> = Object.create(null);
    let activeAvatarToolClickWaiter: AvatarToolClickWaiter | null = null;
    let nextAvatarToolClickWaiterId = 0;

    function isStandaloneChatPage(): boolean {
        const pathname = (window.location && window.location.pathname) || '';
        return pathname === '/chat' || pathname === '/chat/' || pathname === '/chat_full' || pathname === '/chat_full/';
    }
    rt.isStandaloneChatPage = isStandaloneChatPage;

    function postScopedOwnerAvatar(scope: Record<string, any>): void {
        const preview = window.appChatAvatar?.getScopedOwnerPreview?.(scope);
        if (!preview) return;
        rt.postYuiGuideMessageToChat('avatar_updated', {
            lanlan_name: scope.name,
            dataUrl: preview.dataUrl,
            modelType: preview.modelType,
            avatar_scope: scope,
            avatar_source: 'pet'
        });
    }

    function requestScopedOwnerAvatar(scope: Record<string, any>): void {
        if (window.appChatAvatar?.hasCurrentModelAvatar?.()) return;
        rt.postYuiGuideMessageToPet('request_avatar', {
            lanlan_name: scope.name,
            avatar_scope: scope,
            avatar_source: 'chat'
        });
    }

    window.addEventListener('neko:avatar-scope-committed', function (event: any) {
        const scope = event.detail;
        if (!scope?.name) return;
        if (isStandaloneChatPage()) {
            requestScopedOwnerAvatar(scope);
        } else {
            // Follower-first: the original request may have arrived while Pet
            // still had the previous character. A committed same-key owner
            // can supply its already-valid portrait without another capture.
            postScopedOwnerAvatar(scope);
        }
    });

    window.addEventListener('neko:avatar-scope-restored', function (event: any) {
        const scope = event.detail;
        if (!scope?.name) return;
        if (isStandaloneChatPage()) requestScopedOwnerAvatar(scope);
        else postScopedOwnerAvatar(scope);
    });

    function createInterpageCrossWindowChannel(): InterpageChannelLike | null {
        const bus = (typeof rt.getCrossWindowBus === 'function' ? rt.getCrossWindowBus() : null)
            || (
                window.nekoCrossWindowBus
                && typeof window.nekoCrossWindowBus.publish === 'function'
                && typeof window.nekoCrossWindowBus.subscribe === 'function'
                    ? window.nekoCrossWindowBus
                    : null
            );

        if (!bus) {
            if (typeof BroadcastChannel !== 'undefined') {
                return new BroadcastChannel('neko_page_channel') as unknown as InterpageChannelLike;
            }
            return null;
        }

        const topic = rt.INTERPAGE_BUS_TOPIC || 'interpage';
        const listeners = new Set<(event: any) => void>();
        let closed = false;
        let legacyChildChannel: BroadcastChannel | null = null;

        function dispatchToListeners(data: any, envelope: any) {
            if (closed || !data || typeof data !== 'object') return;
            const eventObj = { data: data, envelope: envelope || null };
            if (typeof adapter.onmessage === 'function') {
                try {
                    adapter.onmessage(eventObj);
                } catch (err) {
                    console.warn('[CrossWindowBus] interpage onmessage failed:', err);
                }
            }
            Array.from(listeners).forEach(function (fn) {
                try {
                    fn(eventObj);
                } catch (err) {
                    console.warn('[CrossWindowBus] interpage listener failed:', err);
                }
            });
        }

        let busUnsubscribe = bus.subscribe(topic, function (envelope) {
            if (!envelope || typeof envelope !== 'object') return;
            dispatchToListeners(envelope.payload, envelope);
        }) || null;

        // External management pages (character_card_manager, memory_browser,
        // model_manager, voice_clone) still communicate on neko_page_channel.
        // Mirror only the 3 child-page-consumed actions outward with a tag that
        // main-window peers skip on receive so main windows never double-deliver.
        if (typeof BroadcastChannel !== 'undefined') {
            try {
                legacyChildChannel = new BroadcastChannel('neko_page_channel');
                legacyChildChannel.onmessage = function (event) {
                    const data = event && event.data;
                    if (!data || typeof data !== 'object') return;
                    if (data.__nekoBusMirrored === true) return;
                    dispatchToListeners(data, null);
                };
            } catch (_) {
                legacyChildChannel = null;
            }
        }

        let pendingCloseTimer: ReturnType<typeof setTimeout> | null = null;
        let unloadBound = false;
        function handleAdapterUnload() {
            adapter.close?.();
        }

        const adapter: InterpageChannelLike = {
            name: topic,
            onmessage: null,
            addEventListener: function (type: string, handler: (event: any) => void) {
                if (closed || type !== 'message' || typeof handler !== 'function') return;
                listeners.add(handler);
            },
            removeEventListener: function (type: string, handler: (event: any) => void) {
                if (type !== 'message' || typeof handler !== 'function') return;
                listeners.delete(handler);
            },
            postMessage: function (payload: Record<string, any>, options?: Record<string, any>) {
                if (closed || !payload || typeof payload !== 'object') {
                    return { ok: false, reason: 'bus-destroyed' };
                }
                const opts = options && typeof options === 'object' ? options : {};
                const result = bus.publish(topic, payload, {
                    targetScope: opts.targetScope || 'others'
                });
                const accepted = (result as unknown) !== false
                    && !(result && typeof result === 'object' && result.ok === false);
                const transientFailure = !accepted
                    && typeof rt.isTransientYuiGuidePublishFailure === 'function'
                    && rt.isTransientYuiGuidePublishFailure(result);
                const isClearAction = payload.action === 'yui_guide_clear_chat_messages'
                    || payload.action === 'yui_guide_tutorial_lifecycle_ended';
                const isTrackedStreamUpdate = !accepted
                    && transientFailure
                    && !isClearAction
                    && typeof rt.hasPendingYuiGuideChatReplayMessage === 'function'
                    && rt.hasPendingYuiGuideChatReplayMessage(payload);
                if (
                    typeof rt.recordPendingYuiGuideChatReplay === 'function'
                    && (accepted || isClearAction || isTrackedStreamUpdate)
                ) {
                    rt.recordPendingYuiGuideChatReplay(payload);
                }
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
            postLargeLocalBroadcastFallback: function (payload: Record<string, any>) {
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

        if (rt.yuiGuideInterpageResources && typeof rt.yuiGuideInterpageResources.addEventListener === 'function') {
            rt.yuiGuideInterpageResources.addEventListener(window, 'pagehide', function (event: any) {
                if (event && event.persisted) return;
                // Defer close to unload / next macrotask (not a microtask, which
                // native browser pagehide can drain between individual listeners)
                // so listeners-and-api.ts still publishes compact-surface-unavailable.
                if (!unloadBound && typeof window.addEventListener === 'function') {
                    try {
                        window.addEventListener('unload', handleAdapterUnload, { once: true });
                        unloadBound = true;
                    } catch (_) {}
                }
                if (pendingCloseTimer === null) {
                    pendingCloseTimer = setTimeout(function () {
                        pendingCloseTimer = null;
                        adapter.close?.();
                    }, 0);
                }
            });
        }
        return adapter;
    }

    try {
        rt.nekoBroadcastChannel = createInterpageCrossWindowChannel();
        if (rt.nekoBroadcastChannel) {
            console.log('[CrossWindowBus] 主页面跨窗通道已初始化');

            rt.handleNekoBroadcastMessage = async function (event: { data?: any; envelope?: any }) {
                const message = event.data;
                if (!message || !message.action) {
                    return;
                }

                // Distinct renames can share one millisecond. Let the switch handler
                // deduplicate by role, predecessor and revision, including retries.
                const stampedSwitch = message.action === 'catgirl_renamed'
                    || (
                        message.action === 'catgirl_switched'
                        && Number.isSafeInteger(message.switch_revision)
                        && message.switch_revision > 0
                    );
                const switchRecoverySync = message.action === 'request_catgirl_switch_recovery_state'
                    || message.action === 'catgirl_switch_recovery_state'
                    || message.action === 'catgirl_switch_recovery_retry'
                    || message.action === 'catgirl_switch_recovery_retry_superseded';
                const scopedAvatar = message.avatar_scope != null
                    && (message.action === 'request_avatar' || message.action === 'avatar_updated');
                if (
                    !stampedSwitch && !switchRecoverySync && !scopedAvatar
                    && !rt.isIcebreakerBridgeAction(message.action)
                    && !rt.shouldBypassYuiGuideMessageDedup(message.action, message)
                    && rt.isDuplicateMessage(
                        message.action,
                        message.timestamp,
                        message.lifecycleSequence
                    )
                ) {
                    if (message.action === 'yui_guide_prepare_compact_chat') {
                        observeLegacyGuide(message, event.envelope);
                    }
                    console.log('[BroadcastChannel] 跳过重复消息:', message.action);
                    return;
                }

                if (message.action === 'yui_guide_compact_chat_heartbeat') {
                    rt.noteYuiGuideHeartbeat(message);
                    return;
                }
                if (rt.isYuiGuideLifecycleStartAction(message.action) && !rt.openYuiGuidePcOverlayLifecycle(message)) {
                    return;
                }
                if (
                    rt.yuiGuidePcOverlayLifecycleClosed
                    && rt.isYuiGuideLifecycleScopedAction(message.action)
                ) {
                    return;
                }
                if (!rt.isYuiGuideMessageForCurrentLifecycle(message)) {
                    return;
                }

                if (
                    message.action !== 'yui_guide_tutorial_lifecycle_ended'
                    && rt.isYuiGuideLifecycleScopedAction(message.action)
                    && rt.isYuiGuidePcOverlayRunEnded(message.tutorialRunId)
                ) {
                    rt.clearYuiGuidePcOverlayBridgeState('stale-after-lifecycle-ended', message.tutorialRunId || '');
                    return;
                }

                if (!rt.isHighVolumeBroadcastChannelAction(message.action)) {
                    console.log('[BroadcastChannel] 收到消息:', message.action);
                }

                switch (event.data.action) {
                    case 'motion_lifecycle': {
                        const motionDetail = event.data.detail && typeof event.data.detail === 'object'
                            ? event.data.detail : {};
                        const motionCurrentName = rt.getCurrentCharacterName();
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
                        await rt.handleModelReload(event.data?.lanlan_name, event.data?.reloadOptions);
                        break;
                    case 'reload_model_parameters':
                        await rt.handleReloadModelParametersMessage(event.data);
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
                        rt.handleModelManagerWindowState(event.data);
                        break;
                    case 'memory_edited':
                        await rt.handleMemoryEdited(event.data.catgirl_name);
                        break;
                    case 'request_voice_chat_active':
                    case 'voice_chat_active': {
                        // 来自另一个窗口的语音对话状态变更，同步本地 React composer 隐藏状态
                        // 校验 lanlan_name：多角色场景下避免串状态
                        rt.handleVoiceChatComposerHiddenMessage(event.data);
                        break;
                    }
                    case 'goodbye_chat_composer_hidden': {
                        rt.handleGoodbyeChatComposerHiddenMessage(event.data, 'broadcast');
                        break;
                    }
                    case 'request_goodbye_chat_composer_hidden': {
                        rt.handleGoodbyeChatComposerHiddenMessage(event.data, 'broadcast-request');
                        break;
                    }
                    case 'cat_local_text_submit': {
                        rt.handleGoodbyeChatComposerHiddenMessage(event.data, 'broadcast-submit');
                        break;
                    }
                    case 'idle_activity': {
                        const idleCurrentName = rt.getCurrentCharacterName();
                        if (event.data.lanlan_name && (!idleCurrentName || event.data.lanlan_name !== idleCurrentName)) break;
                        dispatchCrossWindowIdleActivity({
                            source: event.data.source || 'interaction',
                            kind: event.data.kind === 'conversation' ? 'conversation' : 'interaction',
                            via: 'broadcast-channel',
                            timestamp: event.data.timestamp || Date.now()
                        });
                        break;
                    }
                    case 'idle_return_ball_state': {
                        const idleReturnCurrentName = rt.getCurrentCharacterName();
                        if (event.data.lanlan_name && (!idleReturnCurrentName || event.data.lanlan_name !== idleReturnCurrentName)) break;
                        dispatchIdleReturnBallState(event.data);
                        break;
                    }
                    case 'idle_chat_minimized_state': {
                        const idleChatCurrentName = rt.getCurrentCharacterName();
                        if (event.data.lanlan_name && (!idleChatCurrentName || event.data.lanlan_name !== idleChatCurrentName)) break;
                        dispatchIdleChatMinimizedState(event.data);
                        break;
                    }
                    case 'idle_chat_compact_surface_state': {
                        const compactSurfaceCurrentName = rt.getCurrentCharacterName();
                        if (event.data.lanlan_name && (!compactSurfaceCurrentName || event.data.lanlan_name !== compactSurfaceCurrentName)) break;
                        dispatchIdleChatCompactSurfaceState(event.data);
                        break;
                    }
                    case 'idle_cat1_compact_mirror_state': {
                        const cat1MirrorCurrentName = rt.getCurrentCharacterName();
                        if (event.data.lanlan_name && (!cat1MirrorCurrentName || event.data.lanlan_name !== cat1MirrorCurrentName)) break;
                        dispatchIdleCat1CompactMirrorState(event.data);
                        break;
                    }
                    case 'idle_cat1_play_yarn_visibility': {
                        const cat1PlayYarnCurrentName = rt.getCurrentCharacterName();
                        if (event.data.lanlan_name && (!cat1PlayYarnCurrentName || event.data.lanlan_name !== cat1PlayYarnCurrentName)) break;
                        dispatchIdleCat1PlayYarnVisibility(event.data);
                        break;
                    }
                    case 'idle_cat1_playground_yarn_request': {
                        const cat1PlaygroundYarnCurrentName = rt.getCurrentCharacterName();
                        if (event.data.lanlan_name && (!cat1PlaygroundYarnCurrentName || event.data.lanlan_name !== cat1PlaygroundYarnCurrentName)) break;
                        dispatchIdleCat1PlaygroundYarnRequest(event.data);
                        break;
                    }
                    case 'idle_cat1_playground_yarn_activate': {
                        const cat1PlaygroundYarnActivateCurrentName = rt.getCurrentCharacterName();
                        if (event.data.lanlan_name && (!cat1PlaygroundYarnActivateCurrentName || event.data.lanlan_name !== cat1PlaygroundYarnActivateCurrentName)) break;
                        dispatchIdleCat1PlaygroundYarnActivate(event.data);
                        break;
                    }
                    case 'idle_chat_pair_move_bounds': {
                        const pairMoveChatCurrentName = rt.getCurrentCharacterName();
                        if (event.data.lanlan_name && (!pairMoveChatCurrentName || event.data.lanlan_name !== pairMoveChatCurrentName)) break;
                        dispatchIdleChatPairMoveBounds(event.data);
                        break;
                    }
                    case 'voice_config_switching': {
                        rt.handleVoiceConfigSwitchingMessage(event.data);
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
                        rt.handleIcebreakerBridgeData(event.data);
                        break;
                    }
                    case 'yui_guide_append_chat_message': {
                        rt.appendYuiGuideChatMessage(event.data.message);
                        break;
                    }
                    case 'yui_guide_update_chat_message': {
                        rt.updateYuiGuideChatMessage(event.data.messageId, event.data.patch);
                        break;
                    }
                    case 'yui_guide_clear_chat_messages': {
                        rt.clearYuiGuideChatMessages();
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
                                identity: { name: currentName, revision: 0 }
                            };
                        }
                        break;
                    }
                    case 'tutorial_chat_identity_override': {
                        rt.applyTutorialChatIdentityOverride(event.data);
                        break;
                    }
                    case 'request_tutorial_chat_identity': {
                        if (isStandaloneChatPage()) break;
                        if (window.__NEKO_TUTORIAL_CHAT_IDENTITY_OVERRIDE__) {
                            rt.postYuiGuideMessageToChat(
                                'tutorial_chat_identity_override',
                                window.__NEKO_TUTORIAL_CHAT_IDENTITY_OVERRIDE__
                            );
                        }
                        break;
                    }
                    case 'request_avatar': {
                        // 仅 Pet 主窗口（/index）应答，Chat 窗口不回传
                        if (isStandaloneChatPage()) break;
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
                                rt.postYuiGuideMessageToChat('avatar_updated', {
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
                        rt._isRelayingYuiGuideHandoffSent = true;
                        try {
                            window.dispatchEvent(new CustomEvent('neko:yui-guide:handoff-sent', {
                                detail: event.data.detail || {}
                            }));
                        } finally {
                            rt._isRelayingYuiGuideHandoffSent = false;
                        }
                        break;
                    }
                    case 'yui_guide_set_chat_buttons_disabled': {
                        if (!isStandaloneChatPage() || !document.body) break;
                        applyYuiGuideChatLockState(event.data.disabled !== false);
                        break;
                    }
                    case 'yui_guide_set_chat_input_locked': {
                        if (!isStandaloneChatPage() || !document.body) break;
                        applyYuiGuideChatInputLocked(event.data.locked === true, event.data.reason || '');
                        break;
                    }
                    case 'yui_guide_set_compact_chat_fixed_layout': {
                        if (!isStandaloneChatPage()) break;
                        applyYuiGuideCompactChatFixedLayout(event.data.fixed === true);
                        observeLegacyGuide(message, event.envelope);
                        break;
                    }
                    case 'yui_guide_prepare_compact_chat': {
                        if (!isStandaloneChatPage()) break;
                        // 固定教程布局前先完成原生毛球到胶囊的展开，并把启动前形态回传给主页。
                        prepareYuiGuideCompactChatSurface(event.data);
                        observeLegacyGuide(message, event.envelope);
                        break;
                    }
                    case 'yui_guide_restore_compact_chat': {
                        if (!isStandaloneChatPage()) break;
                        // 教程结束后的形态恢复必须由胶囊窗口执行，主页没有原生窗口状态。
                        restoreYuiGuideCompactChatSurface(event.data);
                        break;
                    }
                    case 'yui_guide_set_chat_cursor':
                    case 'yui_guide_drag_chat_cursor': {
                        if (!isStandaloneChatPage() || !document.body) break;
                        const cursorRunId = rt.getYuiGuidePcOverlayRunIdFromMessage(event.data);
                        relayYuiGuideChatCommand(Object.assign({}, event.data, {
                            pcOverlayRunId: cursorRunId
                        }));
                        break;
                    }
                    case 'yui_guide_set_compact_history_open': {
                        if (!isStandaloneChatPage() || !document.body) break;
                        applyYuiGuideCompactHistoryOpen(event.data.open === true, event.data.reason || '');
                        break;
                    }
                    case 'yui_guide_set_chat_spotlight': {
                        if (!isStandaloneChatPage() || !document.body) break;
                        const preserveSpotlightDuringResistance = event.data.preserveDuringResistance === true;
                        const spotlightRunId = rt.getYuiGuidePcOverlayRunIdFromMessage(event.data);
                        rt.applyYuiGuideChatSpotlight(event.data.kind || '', {
                            variant: typeof event.data.variant === 'string' ? event.data.variant : '',
                            preserveDuringResistance: preserveSpotlightDuringResistance,
                            pcOverlayRunId: spotlightRunId
                        });
                        rt.scheduleYuiGuideChatInputSpotlightRetry(event.data.kind || '', spotlightRunId);
                        break;
                    }
                    case 'yui_guide_set_avatar_tool_menu_open': {
                        if (!isStandaloneChatPage() || !document.body) break;
                        applyYuiGuideAvatarToolMenuOpen(event.data.open === true, event.data.reason || '');
                        break;
                    }
                    case 'yui_guide_click_avatar_tool_button': {
                        if (!isStandaloneChatPage()) break;
                        handleYuiGuideClickAvatarToolButtonCommand(event.data);
                        break;
                    }
                    case 'yui_guide_set_compact_tool_drawer_open':
                    case 'yui_guide_set_compact_tool_fan_open': {
                        if (!isStandaloneChatPage() || !document.body) break;
                        applyYuiGuideCompactToolDrawerOpen(event.data.open === true, event.data.reason || '');
                        break;
                    }
                    case 'yui_guide_chat_ready': {
                        if (isStandaloneChatPage()) break;
                        if (typeof rt.replayPendingYuiGuideChatMessages === 'function') {
                            rt.replayPendingYuiGuideChatMessages();
                        }
                        window.dispatchEvent(new CustomEvent('neko:yui-guide:external-chat-ready', {
                            detail: {
                                timestamp: event.data.timestamp || Date.now()
                            }
                        }));
                        break;
                    }
                    case 'yui_guide_compact_chat_ready': {
                        if (isStandaloneChatPage()) break;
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
                        if (!isStandaloneChatPage() || !document.body) break;
                        if (typeof rt.resetAppliedYuiGuideChatMessageIds === 'function') {
                            rt.resetAppliedYuiGuideChatMessageIds();
                        }
                        rt.clearYuiGuidePcOverlayBridgeState(event.data.reason || '', event.data.tutorialRunId || '');
                        break;
                    }
                    case 'request_avatar_capture': {
                        if (isStandaloneChatPage()) break;
                        const captureCharacterName = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
                        if (event.data.lanlan_name && (!captureCharacterName || event.data.lanlan_name !== captureCharacterName)) break;
                        const captureRequestId = event.data.requestId || '';
                        const captureMode = event.data.captureMode || 'avatar';
                        const includeSource = !!event.data.includeSourceDataUrl;
                        if (window.avatarPortrait && typeof window.avatarPortrait.capture === 'function') {
                            const captureOptions = captureMode === 'character_reference'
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
                            window.avatarPortrait.capture(captureOptions).then(function (result: any) {
                                const capturePayload = {
                                    requestId: captureRequestId,
                                    dataUrl: result.dataUrl || '',
                                    modelType: result.modelType || '',
                                    sourceDataUrl: captureOptions.includeSourceDataUrl ? (result.sourceDataUrl || '') : '',
                                    cropRectPixels: result.cropRectPixels || null
                                };
                                const sent = rt.postYuiGuideMessageToChat('avatar_capture_result', capturePayload, { skipNativeRelay: true });
                                if (!sent) {
                                    // Preserve oversized manual-crop / character-reference binary
                                    // captures in pure Web & legacy Electron via same-partition
                                    // BroadcastChannel without relaxing CrossWindowBus's 512 KiB IPC limit.
                                    const electronBusActive = typeof rt.isElectronCrossWindowBusActive === 'function'
                                        && rt.isElectronCrossWindowBusActive();
                                    let deliveredFallback = false;
                                    if (
                                        !electronBusActive
                                        && rt.nekoBroadcastChannel
                                        && typeof rt.nekoBroadcastChannel.postLargeLocalBroadcastFallback === 'function'
                                    ) {
                                        deliveredFallback = rt.nekoBroadcastChannel.postLargeLocalBroadcastFallback(
                                            Object.assign({
                                                action: 'avatar_capture_result',
                                                timestamp: Date.now()
                                            }, capturePayload)
                                        );
                                    }
                                    // In Electron IPC mode (or when no local BC exists), fail fast
                                    // with an explicit error instead of silently stripping a manual-crop
                                    // sourceDataUrl (which would skip the cropper and auto-apply preview)
                                    // or hanging the caller for 15 seconds.
                                    if (!deliveredFallback) {
                                        rt.postYuiGuideMessageToChat('avatar_capture_result', {
                                            requestId: captureRequestId,
                                            error: true,
                                            reason: capturePayload.sourceDataUrl ? 'source-payload-too-large' : 'payload-too-large'
                                        }, { skipNativeRelay: true });
                                    }
                                }
                            }).catch(function (err: unknown) {
                                console.error('[BroadcastChannel] avatar capture failed:', err);
                                rt.postYuiGuideMessageToChat('avatar_capture_result', {
                                    requestId: captureRequestId,
                                    error: true
                                });
                            });
                        } else {
                            rt.postYuiGuideMessageToChat('avatar_capture_result', {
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

    let yuiGuideStandaloneInteractionShield: (HTMLElement & { __yuiGuideStandaloneInteractionShieldInstalled?: boolean }) | null = null;
    let yuiGuideStandaloneInteractionShieldBlocker: ((event: any) => void) | null = null;
    let yuiGuideStandaloneGlobalInteractionShieldInstalled = false;

    function isYuiGuideStandaloneSkipTarget(target: any): boolean {
        const element = target && typeof target.closest === 'function'
            ? target
            : target && target.parentElement && typeof target.parentElement.closest === 'function'
                ? target.parentElement
                : null;
        return !!(
            element
            && element.closest('#neko-tutorial-skip-btn, [data-yui-skip-control], [data-yui-emergency-exit]')
        );
    }

    function isYuiGuideStandaloneMovementEvent(event: any): boolean {
        return !!(
            event
            && (
                event.type === 'pointermove'
                || event.type === 'mousemove'
                || event.type === 'touchmove'
            )
        );
    }

    function blockYuiGuideStandaloneInteraction(event: any): void {
        if (!event || isYuiGuideStandaloneSkipTarget(event.target || null)) {
            return;
        }
        if (isYuiGuideStandaloneMovementEvent(event)) {
            return;
        }
        blockGuideInteraction(event);
    }

    function setYuiGuideStandaloneGlobalInteractionShieldEnabled(enabled: boolean): void {
        const shouldEnable = enabled === true;
        if (shouldEnable && yuiGuideStandaloneGlobalInteractionShieldInstalled) {
            return;
        }
        if (!shouldEnable && !yuiGuideStandaloneGlobalInteractionShieldInstalled) {
            return;
        }
        if (!yuiGuideStandaloneInteractionShieldBlocker) {
            yuiGuideStandaloneInteractionShieldBlocker = blockYuiGuideStandaloneInteraction;
        }
        setGuideCaptureListeners(
            window, YUI_GUIDE_STANDALONE_INTERACTION_SHIELD_EVENTS,
            yuiGuideStandaloneInteractionShieldBlocker, shouldEnable,
        );
        yuiGuideStandaloneGlobalInteractionShieldInstalled = shouldEnable;
    }

    function ensureYuiGuideStandaloneInteractionShield() {
        if (yuiGuideStandaloneInteractionShield && yuiGuideStandaloneInteractionShield.isConnected) {
            return yuiGuideStandaloneInteractionShield;
        }
        if (!document.body) {
            return null;
        }

        let shield = document.getElementById('yui-guide-standalone-interaction-shield') as (HTMLElement & {
            __yuiGuideStandaloneInteractionShieldInstalled?: boolean;
        }) | null;
        if (!shield) {
            shield = document.createElement('div') as HTMLElement & {
                __yuiGuideStandaloneInteractionShieldInstalled?: boolean;
            };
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
            setGuideCaptureListeners(
                shield, YUI_GUIDE_STANDALONE_INTERACTION_SHIELD_EVENTS,
                yuiGuideStandaloneInteractionShieldBlocker, true,
            );
            shield.__yuiGuideStandaloneInteractionShieldInstalled = true;
        }
        yuiGuideStandaloneInteractionShield = shield;
        return shield;
    }

    function setYuiGuideStandaloneInteractionShieldEnabled(enabled: boolean): void {
        const shouldEnable = enabled === true;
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

        const shield = ensureYuiGuideStandaloneInteractionShield();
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

    function applyYuiGuideChatLockState(disabled?: boolean): void {
        if (!document.body) {
            return;
        }

        const locked = disabled !== false;
        document.body.classList.remove('yui-guide-chat-buttons-disabled');
        setYuiGuideStandaloneInteractionShieldEnabled(locked);

        const activeElement = document.activeElement as HTMLElement | null;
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

    function invokeYuiGuideExternalChatOpen(tutorialLease?: { leaseId: string; cancelled: boolean }): {
        invoked: boolean;
        hostMissing: boolean;
        threw: boolean;
        promise: Promise<any> | null;
        value: any;
    } {
        const host = getReactChatWindowHost();
        if (!host || typeof host.openWindow !== 'function') {
            return {
                invoked: false,
                hostMissing: true,
                threw: false,
                promise: null,
                value: undefined
            };
        }
        try {
            const result = tutorialLease
                ? host.openWindow({ source: 'tutorial', tutorialLease })
                : host.openWindow({ source: 'tutorial' });
            const promise = result && typeof result.then === 'function' ? result : null;
            return {
                invoked: true,
                hostMissing: false,
                threw: false,
                promise: promise,
                value: promise ? undefined : result
            };
        } catch (error) {
            console.warn('[YuiGuide] Failed to open external chat host:', error);
            return {
                invoked: false,
                hostMissing: false,
                threw: true,
                promise: null,
                value: undefined
            };
        }
    }

    function ensureYuiGuideExternalChatExpanded(): boolean {
        return invokeYuiGuideExternalChatOpen().invoked;
    }

    function markYuiGuideAvatarToolClickCompleted(dedupKey: string): void {
        if (!dedupKey) return;
        yuiGuideAvatarToolClickCompletedKeys[dedupKey] = true;
        rt.yuiGuideInterpageResources.setTimeout(function () {
            delete yuiGuideAvatarToolClickCompletedKeys[dedupKey];
        }, YUI_GUIDE_AVATAR_TOOL_CLICK_DEDUP_TTL_MS);
    }

    function buildYuiGuideAvatarToolClickDedupKey(
        message: Record<string, any> | null | undefined,
    ): string {
        if (!message || message.bypassDedup === true || !message.timestamp) {
            return '';
        }
        let dedupKey = 'yui_guide_click_avatar_tool_button_' + message.timestamp;
        const sequence = Number(message.lifecycleSequence);
        if (Number.isSafeInteger(sequence) && sequence > 0) {
            dedupKey += '_' + sequence;
        }
        if (typeof message.tutorialRunId === 'string' && message.tutorialRunId) {
            dedupKey += '_' + message.tutorialRunId;
        }
        return dedupKey;
    }

    function isYuiGuideAvatarToolClickEntryValid(
        message: Record<string, any> | null | undefined,
    ): boolean {
        if (
            !isStandaloneChatPage()
            || (rt.yuiGuideInterpageResources
                && typeof rt.yuiGuideInterpageResources.isDestroyed === 'function'
                && rt.yuiGuideInterpageResources.isDestroyed())
            || rt.yuiGuidePcOverlayLifecycleClosed
            || !rt.isYuiGuideMessageForCurrentLifecycle(message)
            || rt.isYuiGuidePcOverlayRunEnded(message && message.tutorialRunId)
        ) {
            return false;
        }
        return true;
    }

    function isYuiGuideAvatarToolClickLifecycleValid(waiter: AvatarToolClickWaiter): boolean {
        if (!isYuiGuideAvatarToolClickEntryValid(waiter.message)) {
            return false;
        }
        const currentInvalidationEpoch = typeof rt.getYuiGuidePcOverlayLifecycleInvalidationEpoch === 'function'
            ? rt.getYuiGuidePcOverlayLifecycleInvalidationEpoch()
            : 0;
        if (currentInvalidationEpoch !== waiter.startInvalidationEpoch) {
            return false;
        }
        const currentEpoch = typeof rt.getYuiGuidePcOverlayLifecycleEpoch === 'function'
            ? rt.getYuiGuidePcOverlayLifecycleEpoch()
            : 0;
        if (currentEpoch === waiter.startEpoch) {
            return true;
        }
        const currentLifecycleRunId = typeof rt.getYuiGuidePcOverlayLifecycleRunId === 'function'
            ? rt.getYuiGuidePcOverlayLifecycleRunId()
            : '';
        // Protect clicks queued on a cold-started /chat page (epoch 0) when the
        // initial lifecycle_started arrives and bumps epoch 0 -> 1 for the same run.
        if (
            waiter.startEpoch === 0
            && currentEpoch === 1
            && (
                !waiter.tutorialRunId
                || !currentLifecycleRunId
                || waiter.tutorialRunId === currentLifecycleRunId
            )
        ) {
            return true;
        }
        // Also allow an unbound cold-start lifecycle to bind its first canonical
        // tutorialRunId when it matches the queued click's tutorialRunId.
        if (
            !waiter.startLifecycleRunId
            && !!waiter.tutorialRunId
            && currentLifecycleRunId === waiter.tutorialRunId
        ) {
            return true;
        }
        return false;
    }

    function classifyAvatarToolOpenResult(resolved: any): {
        kind: 'opened' | 'deferred' | 'host-pending' | 'failed';
        deferredReason: string;
    } {
        if (!resolved || typeof resolved !== 'object') {
            return { kind: 'opened', deferredReason: '' };
        }
        if (resolved.cancelled === true || resolved.error) {
            return { kind: 'failed', deferredReason: '' };
        }
        if (resolved.opened === false) {
            if (typeof resolved.deferred === 'string' && resolved.deferred) {
                return { kind: 'deferred', deferredReason: resolved.deferred };
            }
            if (resolved.delegatedToHost === true && resolved.accepted === true) {
                return { kind: 'host-pending', deferredReason: '' };
            }
            return { kind: 'failed', deferredReason: '' };
        }
        return { kind: 'opened', deferredReason: '' };
    }

    function isChatOverlayRevealedInDom(): boolean {
        if (typeof document === 'undefined') {
            return false;
        }
        const bodyHasOpenClass = !!(
            document.body
            && document.body.classList
            && typeof document.body.classList.contains === 'function'
            && document.body.classList.contains('react-chat-window-open')
        );
        if (!bodyHasOpenClass) {
            return false;
        }
        const overlay = typeof document.getElementById === 'function'
            ? document.getElementById('react-chat-window-overlay')
            : null;
        return !overlay || (overlay as HTMLElement).hidden !== true;
    }

    function detachAvatarToolClickWaiterResources(waiter: AvatarToolClickWaiter): void {
        if (waiter.retryTimerId) {
            rt.yuiGuideInterpageResources.clearTimeout(waiter.retryTimerId);
            waiter.retryTimerId = 0;
        }
        if (waiter.deferredTimeoutId) {
            rt.yuiGuideInterpageResources.clearTimeout(waiter.deferredTimeoutId);
            waiter.deferredTimeoutId = 0;
        }
        if (waiter.openedEventListener) {
            if (typeof window.removeEventListener === 'function') {
                window.removeEventListener('react-chat-window:opened', waiter.openedEventListener);
            }
            waiter.openedEventListener = null;
        }
        if (waiter.modelManagerHiddenListener) {
            if (typeof window.removeEventListener === 'function') {
                window.removeEventListener(
                    'neko:main-ui-hidden-by-model-manager-changed',
                    waiter.modelManagerHiddenListener,
                );
            }
            waiter.modelManagerHiddenListener = null;
        }
        if (waiter.domObserver) {
            try {
                waiter.domObserver.disconnect();
            } catch (_) {}
            waiter.domObserver = null;
        }
    }

    function disposeAvatarToolClickWaiter(waiter: AvatarToolClickWaiter | null): void {
        if (!waiter || waiter.settled) {
            return;
        }
        waiter.settled = true;
        detachAvatarToolClickWaiterResources(waiter);
        if (activeAvatarToolClickWaiter === waiter) {
            activeAvatarToolClickWaiter = null;
        }
    }

    function cancelPendingYuiGuideAvatarToolClick(): void {
        if (activeAvatarToolClickWaiter) {
            disposeAvatarToolClickWaiter(activeAvatarToolClickWaiter);
        }
    }

    function reconcilePendingYuiGuideAvatarToolClickOnLifecycleChange(): void {
        if (!activeAvatarToolClickWaiter) {
            return;
        }
        if (!isYuiGuideAvatarToolClickLifecycleValid(activeAvatarToolClickWaiter)) {
            disposeAvatarToolClickWaiter(activeAvatarToolClickWaiter);
        }
    }

    function attachAvatarToolOpenedListener(
        waiter: AvatarToolClickWaiter,
        handler: (event: any) => void,
    ): void {
        if (waiter.openedEventListener && typeof window.removeEventListener === 'function') {
            window.removeEventListener('react-chat-window:opened', waiter.openedEventListener);
            waiter.openedEventListener = null;
        }
        if (typeof window.addEventListener !== 'function') {
            return;
        }
        waiter.openedEventListener = handler;
        window.addEventListener('react-chat-window:opened', handler);
    }

    function attachAvatarToolMutationObserver(
        waiter: AvatarToolClickWaiter,
        targets: Array<{ target: Node | null | undefined; options: MutationObserverInit }>,
        callback: () => void,
    ): void {
        if (waiter.domObserver) {
            try {
                waiter.domObserver.disconnect();
            } catch (_) {}
            waiter.domObserver = null;
        }
        const ObserverCtor = typeof (window as any).MutationObserver === 'function'
            ? (window as any).MutationObserver
            : (typeof MutationObserver === 'function' ? MutationObserver : null);
        if (!ObserverCtor) {
            return;
        }
        let observer: MutationObserver;
        try {
            observer = new ObserverCtor(function () {
                callback();
            });
        } catch (_) {
            return;
        }
        let observedAny = false;
        for (let index = 0; index < targets.length; index += 1) {
            const entry = targets[index];
            if (!entry || !entry.target) {
                continue;
            }
            try {
                observer.observe(entry.target, entry.options);
                observedAny = true;
            } catch (_) {}
        }
        if (observedAny) {
            waiter.domObserver = observer;
        } else {
            try {
                observer.disconnect();
            } catch (_) {}
        }
    }

    function tryCompleteAvatarToolClickWaiter(waiter: AvatarToolClickWaiter): boolean {
        if (waiter.settled || activeAvatarToolClickWaiter !== waiter || waiter.clicking) {
            return false;
        }
        if (waiter.dedupKey && yuiGuideAvatarToolClickCompletedKeys[waiter.dedupKey]) {
            disposeAvatarToolClickWaiter(waiter);
            return true;
        }
        if (!isYuiGuideAvatarToolClickLifecycleValid(waiter)) {
            disposeAvatarToolClickWaiter(waiter);
            return false;
        }
        if (typeof rt.isMainUIHiddenByModelManager === 'function' && rt.isMainUIHiddenByModelManager()) {
            return false;
        }
        waiter.clicking = true;
        let clicked = false;
        try {
            clicked = rt.clickYuiGuideAvatarToolButton(waiter.reason);
        } catch (error) {
            console.warn('[YuiGuide] Failed to click avatar tool button:', error);
            clicked = false;
        } finally {
            waiter.clicking = false;
        }
        if (!clicked) {
            return false;
        }
        markYuiGuideAvatarToolClickCompleted(waiter.dedupKey);
        disposeAvatarToolClickWaiter(waiter);
        return true;
    }

    function scheduleAvatarToolButtonRetry(waiter: AvatarToolClickWaiter): void {
        if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
            return;
        }
        if (waiter.retryTimerId) {
            rt.yuiGuideInterpageResources.clearTimeout(waiter.retryTimerId);
            waiter.retryTimerId = 0;
        }
        waiter.retryTimerId = rt.yuiGuideInterpageResources.setTimeout(function () {
            waiter.retryTimerId = 0;
            if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
                return;
            }
            if (!isYuiGuideAvatarToolClickLifecycleValid(waiter)) {
                disposeAvatarToolClickWaiter(waiter);
                return;
            }
            if (Date.now() >= waiter.buttonWaitDeadlineAt) {
                disposeAvatarToolClickWaiter(waiter);
                return;
            }
            if (!waiter.openInvoked) {
                const lateHost = getReactChatWindowHost();
                if (lateHost && typeof lateHost.openWindow === 'function') {
                    startAvatarToolOpenForWaiter(waiter);
                    return;
                }
            }
            if (tryCompleteAvatarToolClickWaiter(waiter)) {
                return;
            }
            waiter.buttonRetryCount += 1;
            if (
                waiter.buttonRetryCount >= YUI_GUIDE_AVATAR_TOOL_CLICK_MAX_RETRIES
                || Date.now() >= waiter.buttonWaitDeadlineAt
            ) {
                disposeAvatarToolClickWaiter(waiter);
                return;
            }
            scheduleAvatarToolButtonRetry(waiter);
        }, YUI_GUIDE_AVATAR_TOOL_CLICK_RETRY_DELAY_MS);
    }

    function enterAvatarToolButtonWaitStage(waiter: AvatarToolClickWaiter): boolean {
        if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
            return false;
        }
        if (!isYuiGuideAvatarToolClickLifecycleValid(waiter)) {
            disposeAvatarToolClickWaiter(waiter);
            return false;
        }
        detachAvatarToolClickWaiterResources(waiter);
        waiter.stage = 'waiting-for-button';
        if (tryCompleteAvatarToolClickWaiter(waiter)) {
            return true;
        }
        if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
            return false;
        }
        waiter.buttonRetryCount = 0;
        waiter.buttonWaitDeadlineAt = Date.now() + YUI_GUIDE_AVATAR_TOOL_CLICK_MAX_WAIT_MS;
        const onWakeup = function () {
            if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
                return;
            }
            if (!isYuiGuideAvatarToolClickLifecycleValid(waiter)) {
                disposeAvatarToolClickWaiter(waiter);
                return;
            }
            if (Date.now() >= waiter.buttonWaitDeadlineAt) {
                disposeAvatarToolClickWaiter(waiter);
                return;
            }
            tryCompleteAvatarToolClickWaiter(waiter);
        };
        attachAvatarToolOpenedListener(waiter, onWakeup);
        const observeRoot = typeof document !== 'undefined' ? (document.body as unknown as Node) : null;
        attachAvatarToolMutationObserver(
            waiter,
            observeRoot
                ? [{
                    target: observeRoot,
                    options: {
                        childList: true,
                        subtree: true,
                        attributes: true,
                        attributeFilter: YUI_GUIDE_AVATAR_TOOL_MUTATION_ATTRIBUTES.slice()
                    }
                }]
                : [],
            onWakeup,
        );
        scheduleAvatarToolButtonRetry(waiter);
        return false;
    }

    function armAvatarToolOpenTimeout(waiter: AvatarToolClickWaiter): boolean {
        if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
            return false;
        }
        if (waiter.deferredTimeoutId) {
            rt.yuiGuideInterpageResources.clearTimeout(waiter.deferredTimeoutId);
            waiter.deferredTimeoutId = 0;
        }
        const now = Date.now();
        const baseDeadline = now + YUI_GUIDE_AVATAR_TOOL_CLICK_OPEN_PROMISE_TIMEOUT_MS;
        // Reopen probes triggered inside an active deferred wait inherit the
        // existing deferred deadline so repeated unhide probes never extend it.
        const effectiveDeadline = waiter.deferredDeadlineAt > 0
            ? Math.min(baseDeadline, waiter.deferredDeadlineAt)
            : baseDeadline;
        waiter.openDeadlineAt = effectiveDeadline;
        const remainingMs = effectiveDeadline - now;
        if (remainingMs <= 0) {
            disposeAvatarToolClickWaiter(waiter);
            return false;
        }
        waiter.deferredTimeoutId = rt.yuiGuideInterpageResources.setTimeout(function () {
            waiter.deferredTimeoutId = 0;
            if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
                return;
            }
            disposeAvatarToolClickWaiter(waiter);
        }, remainingMs);
        return true;
    }

    function armAvatarToolDeferredTimeout(waiter: AvatarToolClickWaiter): boolean {
        if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
            return false;
        }
        if (waiter.deferredTimeoutId) {
            rt.yuiGuideInterpageResources.clearTimeout(waiter.deferredTimeoutId);
            waiter.deferredTimeoutId = 0;
        }
        const now = Date.now();
        if (!waiter.deferredDeadlineAt) {
            waiter.deferredDeadlineAt = now + YUI_GUIDE_AVATAR_TOOL_CLICK_DEFERRED_OPEN_TIMEOUT_MS;
        }
        const remainingMs = waiter.deferredDeadlineAt - now;
        if (remainingMs <= 0) {
            disposeAvatarToolClickWaiter(waiter);
            return false;
        }
        waiter.deferredTimeoutId = rt.yuiGuideInterpageResources.setTimeout(function () {
            waiter.deferredTimeoutId = 0;
            if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
                return;
            }
            disposeAvatarToolClickWaiter(waiter);
        }, remainingMs);
        return true;
    }

    function enterAvatarToolDeferredOpenWaitStage(
        waiter: AvatarToolClickWaiter,
        stage: 'waiting-for-deferred-open' | 'waiting-for-host-open',
        deferredReason: string,
    ): void {
        if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
            return;
        }
        if (!isYuiGuideAvatarToolClickLifecycleValid(waiter)) {
            disposeAvatarToolClickWaiter(waiter);
            return;
        }
        detachAvatarToolClickWaiterResources(waiter);
        waiter.stage = stage;
        waiter.deferredReason = deferredReason;
        const onDeferredOpenReady = function () {
            if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
                return;
            }
            if (!isYuiGuideAvatarToolClickLifecycleValid(waiter)) {
                disposeAvatarToolClickWaiter(waiter);
                return;
            }
            if (waiter.deferredDeadlineAt > 0 && Date.now() >= waiter.deferredDeadlineAt) {
                disposeAvatarToolClickWaiter(waiter);
                return;
            }
            if (typeof rt.isMainUIHiddenByModelManager === 'function' && rt.isMainUIHiddenByModelManager()) {
                return;
            }
            enterAvatarToolButtonWaitStage(waiter);
        };
        attachAvatarToolOpenedListener(waiter, function () {
            waiter.openedEventSeen = true;
            onDeferredOpenReady();
        });
        if (
            stage === 'waiting-for-deferred-open'
            && deferredReason === 'model-manager-hidden'
            && typeof window.addEventListener === 'function'
        ) {
            // When the chat overlay was already visible (overlay.hidden === false)
            // before Model Manager hid main UI via CSS, launchCoordinator's
            // emitOpenedTransitionOnce(wasHidden=false) will not emit
            // react-chat-window:opened on unhide. Re-probing openWindow on
            // hidden:false joins any in-flight bootPromise or resolves { opened: true }.
            const onModelManagerHiddenChanged = function (event: any) {
                if (!event || !event.detail || event.detail.hidden !== false) {
                    return;
                }
                if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
                    return;
                }
                if (!isYuiGuideAvatarToolClickLifecycleValid(waiter)) {
                    disposeAvatarToolClickWaiter(waiter);
                    return;
                }
                if (typeof rt.isMainUIHiddenByModelManager === 'function' && rt.isMainUIHiddenByModelManager()) {
                    return;
                }
                if (
                    waiter.reopenCount >= YUI_GUIDE_AVATAR_TOOL_CLICK_MAX_REOPENS
                    || (waiter.deferredDeadlineAt > 0 && Date.now() >= waiter.deferredDeadlineAt)
                ) {
                    disposeAvatarToolClickWaiter(waiter);
                    return;
                }
                waiter.reopenCount += 1;
                startAvatarToolOpenForWaiter(waiter);
            };
            waiter.modelManagerHiddenListener = onModelManagerHiddenChanged;
            window.addEventListener('neko:main-ui-hidden-by-model-manager-changed', onModelManagerHiddenChanged);
        }
        if (
            (stage === 'waiting-for-deferred-open' && deferredReason === 'model-pending')
            || stage === 'waiting-for-host-open'
        ) {
            const observeTargets: Array<{ target: Node | null | undefined; options: MutationObserverInit }> = [];
            if (typeof document !== 'undefined') {
                if (document.body) {
                    observeTargets.push({
                        target: document.body as unknown as Node,
                        options: { attributes: true, attributeFilter: ['class'] }
                    });
                }
                const overlay = typeof document.getElementById === 'function'
                    ? document.getElementById('react-chat-window-overlay')
                    : null;
                if (overlay) {
                    observeTargets.push({
                        target: overlay as unknown as Node,
                        options: { attributes: true, attributeFilter: ['hidden'] }
                    });
                }
            }
            attachAvatarToolMutationObserver(waiter, observeTargets, function () {
                if (isChatOverlayRevealedInDom()) {
                    onDeferredOpenReady();
                }
            });
        }
        armAvatarToolDeferredTimeout(waiter);
    }

    function handleAvatarToolOpenOutcome(waiter: AvatarToolClickWaiter, resolved: any): boolean {
        if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
            return false;
        }
        if (waiter.dedupKey && yuiGuideAvatarToolClickCompletedKeys[waiter.dedupKey]) {
            disposeAvatarToolClickWaiter(waiter);
            return true;
        }
        if (!isYuiGuideAvatarToolClickLifecycleValid(waiter)) {
            disposeAvatarToolClickWaiter(waiter);
            return false;
        }
        const activeOpenDeadlineAt = waiter.deferredDeadlineAt > 0
            ? (waiter.openDeadlineAt > 0
                ? Math.min(waiter.openDeadlineAt, waiter.deferredDeadlineAt)
                : waiter.deferredDeadlineAt)
            : waiter.openDeadlineAt;
        if (activeOpenDeadlineAt > 0 && Date.now() >= activeOpenDeadlineAt) {
            disposeAvatarToolClickWaiter(waiter);
            return false;
        }
        const outcome = classifyAvatarToolOpenResult(resolved);
        if (outcome.kind === 'failed') {
            disposeAvatarToolClickWaiter(waiter);
            return false;
        }
        if (outcome.kind === 'opened') {
            return enterAvatarToolButtonWaitStage(waiter);
        }
        if (outcome.kind === 'host-pending') {
            if (waiter.openedEventSeen) {
                return enterAvatarToolButtonWaitStage(waiter);
            }
            enterAvatarToolDeferredOpenWaitStage(waiter, 'waiting-for-host-open', '');
            return false;
        }
        if (
            waiter.openedEventSeen
            && !(typeof rt.isMainUIHiddenByModelManager === 'function' && rt.isMainUIHiddenByModelManager())
        ) {
            return enterAvatarToolButtonWaitStage(waiter);
        }
        if (
            outcome.deferredReason === 'model-manager-hidden'
            && waiter.modelManagerUnhiddenEventSeen
            && !(typeof rt.isMainUIHiddenByModelManager === 'function' && rt.isMainUIHiddenByModelManager())
            && waiter.reopenCount < YUI_GUIDE_AVATAR_TOOL_CLICK_MAX_REOPENS
        ) {
            waiter.reopenCount += 1;
            return startAvatarToolOpenForWaiter(waiter);
        }
        if (outcome.deferredReason === 'model-pending' && isChatOverlayRevealedInDom()) {
            return enterAvatarToolButtonWaitStage(waiter);
        }
        enterAvatarToolDeferredOpenWaitStage(waiter, 'waiting-for-deferred-open', outcome.deferredReason);
        return false;
    }

    function startAvatarToolOpenForWaiter(waiter: AvatarToolClickWaiter): boolean {
        if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
            return false;
        }
        detachAvatarToolClickWaiterResources(waiter);
        waiter.stage = 'opening';
        waiter.openDeadlineAt = 0;
        waiter.openedEventSeen = false;
        waiter.modelManagerUnhiddenEventSeen = false;
        waiter.deferredReason = '';
        attachAvatarToolOpenedListener(waiter, function () {
            waiter.openedEventSeen = true;
        });
        if (typeof window.addEventListener === 'function') {
            const onOpeningModelManagerHiddenChanged = function (event: any) {
                if (event && event.detail && event.detail.hidden === false) {
                    waiter.modelManagerUnhiddenEventSeen = true;
                }
            };
            waiter.modelManagerHiddenListener = onOpeningModelManagerHiddenChanged;
            window.addEventListener(
                'neko:main-ui-hidden-by-model-manager-changed',
                onOpeningModelManagerHiddenChanged,
            );
        }
        const openResult = invokeYuiGuideExternalChatOpen();
        if (waiter.settled || activeAvatarToolClickWaiter !== waiter) {
            if (openResult.promise && typeof openResult.promise.catch === 'function') {
                openResult.promise.catch(function () {});
            }
            return false;
        }
        if (openResult.invoked) {
            waiter.openInvoked = true;
        }
        if (openResult.promise) {
            if (!armAvatarToolOpenTimeout(waiter)) {
                if (typeof openResult.promise.catch === 'function') {
                    openResult.promise.catch(function () {});
                }
                return false;
            }
            openResult.promise.then(
                function (resolved: any) {
                    handleAvatarToolOpenOutcome(waiter, resolved);
                },
                function () {
                    if (!waiter.settled && activeAvatarToolClickWaiter === waiter) {
                        disposeAvatarToolClickWaiter(waiter);
                    }
                },
            );
            return false;
        }
        if (openResult.threw) {
            const clicked = tryCompleteAvatarToolClickWaiter(waiter);
            if (!clicked) {
                disposeAvatarToolClickWaiter(waiter);
            }
            return clicked;
        }
        if (openResult.hostMissing) {
            return enterAvatarToolButtonWaitStage(waiter);
        }
        return handleAvatarToolOpenOutcome(waiter, openResult.value);
    }

    function handleYuiGuideClickAvatarToolButtonCommand(
        message: Record<string, any> | null | undefined,
    ): boolean {
        if (!isYuiGuideAvatarToolClickEntryValid(message)) {
            return false;
        }
        const dedupKey = buildYuiGuideAvatarToolClickDedupKey(message);
        if (dedupKey && yuiGuideAvatarToolClickCompletedKeys[dedupKey]) {
            return true;
        }
        const reason = message && typeof message.reason === 'string' ? message.reason : '';
        if (activeAvatarToolClickWaiter) {
            if (!isYuiGuideAvatarToolClickLifecycleValid(activeAvatarToolClickWaiter)) {
                disposeAvatarToolClickWaiter(activeAvatarToolClickWaiter);
            } else if (dedupKey && activeAvatarToolClickWaiter.dedupKey === dedupKey) {
                if (activeAvatarToolClickWaiter.clicking) {
                    return true;
                }
                if (reason) {
                    activeAvatarToolClickWaiter.reason = reason;
                }
                if (
                    activeAvatarToolClickWaiter.stage === 'opening'
                    || activeAvatarToolClickWaiter.stage === 'waiting-for-host-open'
                ) {
                    return true;
                }
                if (activeAvatarToolClickWaiter.stage === 'waiting-for-button') {
                    tryCompleteAvatarToolClickWaiter(activeAvatarToolClickWaiter);
                    return true;
                }
                // Replay arrived while waiting for a deferred open: tear down the
                // prior deferred listener cleanly and re-probe openWindow once.
                disposeAvatarToolClickWaiter(activeAvatarToolClickWaiter);
            } else {
                // Intentional latest-command-wins supersede: a distinct command
                // (different dedupKey or bypassDedup: true) replaces any older
                // pending waiter so stale queued clicks cannot stack or double-toggle.
                disposeAvatarToolClickWaiter(activeAvatarToolClickWaiter);
            }
        }
        nextAvatarToolClickWaiterId += 1;
        const waiter: AvatarToolClickWaiter = {
            id: nextAvatarToolClickWaiterId,
            dedupKey: dedupKey,
            message: message,
            reason: reason,
            tutorialRunId: message && typeof message.tutorialRunId === 'string' ? message.tutorialRunId : '',
            startEpoch: typeof rt.getYuiGuidePcOverlayLifecycleEpoch === 'function'
                ? rt.getYuiGuidePcOverlayLifecycleEpoch()
                : 0,
            startInvalidationEpoch: typeof rt.getYuiGuidePcOverlayLifecycleInvalidationEpoch === 'function'
                ? rt.getYuiGuidePcOverlayLifecycleInvalidationEpoch()
                : 0,
            startLifecycleRunId: typeof rt.getYuiGuidePcOverlayLifecycleRunId === 'function'
                ? rt.getYuiGuidePcOverlayLifecycleRunId()
                : '',
            stage: 'opening',
            deferredReason: '',
            openInvoked: false,
            openedEventSeen: false,
            modelManagerUnhiddenEventSeen: false,
            clicking: false,
            settled: false,
            buttonRetryCount: 0,
            buttonWaitDeadlineAt: 0,
            openDeadlineAt: 0,
            deferredDeadlineAt: 0,
            reopenCount: 0,
            retryTimerId: 0,
            deferredTimeoutId: 0,
            openedEventListener: null,
            modelManagerHiddenListener: null,
            domObserver: null
        };
        activeAvatarToolClickWaiter = waiter;
        return startAvatarToolOpenForWaiter(waiter);
    }

    // Both guide types use the same desktop slot. The lease object also guards
    // callbacks from a previous run, including native replies delivered after a skip.
    let activeGuide: (DesktopGuideLease & {
        invalidate(): void;
        heartbeat(message: Record<string, any>): void;
    }) | null = null;
    rt.noteYuiGuideHeartbeat = message => activeGuide?.heartbeat(message);
    // Only an accepted legacy preparation gets a slot. The native copy
    // may arrive first; only the matching IPC copy can supply its sender.
    let legacyOwner: {
        requestId: string; runId: string; senderId?: number; sequence: number;
    } | undefined;

    let yuiRelease: Promise<boolean> | undefined;
    rt.releaseYuiGuideCompactChatLease = () => {
        legacyOwner = undefined;
        return activeGuide?.kind === 'yui' ? activeGuide.release() : yuiRelease ?? Promise.resolve(true);
    };
    rt.cancelDesktopGuideChat = () => {
        legacyOwner = undefined;
        activeGuide?.invalidate();
        rt.yuiGuideCompactChatPrepareRequestId = '';
    };

    rt.prepareClickGuideChat = (runId, signal) => new Promise(resolve => {
        const host = getReactChatWindowHost();
        if (!runId || signal.aborted || !host?.getShellState?.()?.authoritativeSnapshotActive) return resolve(null);
        void prepareDesktopGuideChat(host, runId, 'click', resolve, signal);
    });

    function observeLegacyGuide(message: Record<string, any>, envelope?: Record<string, any>) {
        const owner = legacyOwner;
        if (!owner || owner.runId !== message.tutorialRunId || owner.requestId !== rt.yuiGuideCompactChatPrepareRequestId
            || envelope?.senderRole !== 'pet' || !Number.isSafeInteger(envelope.senderId)
            || !Number.isSafeInteger(envelope.msgId) || !rt.isElectronCrossWindowBusActive()) return;
        if (message.action === 'yui_guide_prepare_compact_chat') {
            if (owner.senderId !== undefined || message.requestId !== owner.requestId || message.ownerHeartbeat === true) return;
            owner.senderId = envelope.senderId;
            owner.sequence = envelope.msgId;
        } else if (owner.senderId === envelope.senderId && envelope.msgId > owner.sequence
            && typeof message.fixed === 'boolean') {
            owner.sequence = envelope.msgId;
            // Old homes unlock the layout before restore/end. Closing here also
            // cancels cold-host retries and prevents a late open from posting ready.
            if (!message.fixed) rt.clearYuiGuidePcOverlayBridgeState('home-layout-released', owner.runId);
        }
    }

    async function prepareDesktopGuideChat(
        host: NonNullable<Window['reactChatWindowHost']>,
        requestId: string,
        kind: DesktopGuideLease['kind'],
        onReady: (lease: DesktopGuideLease | null, nativeCollapsed?: boolean) => void,
        signal?: AbortSignal,
        ownerRunId = '',
    ): Promise<void> {
        if (activeGuide) return onReady(null);
        const resources = rt.yuiGuideInterpageResources;
        const leaseId = 'tutorial:' + requestId;
        const authorization = { leaseId, cancelled: false };
        let releasing: Promise<boolean> | undefined;
        let pending = true;
        let requested = false;
        let lastGrant = 0;
        let cancelChange: (() => void) | undefined;
        let timer = 0;
        const loss = new AbortController();
        let lastHeartbeat = 0;
        let renewedThrough = 0;
        function heartbeat(message: Record<string, any>) {
            if (ownerRunId && message.tutorialRunId === ownerRunId && message.requestId === requestId
                && Number.isSafeInteger(message.sequence) && message.sequence > lastHeartbeat) {
                lastHeartbeat = message.sequence;
            }
        }
        const lease = { kind, lost: loss.signal, release, setPresentation, invalidate, heartbeat };
        activeGuide = lease;

        // Both transports share this release. The seven-day guide can send
        // its final lifecycle event before either immediate attempt settles.
        async function confirmRelease(): Promise<boolean> {
            if (!requested) return true;
            const delays = kind === 'yui' && !pending ? [0, 0, 1000] : [0, 0];
            for (const delay of delays) {
                if (delay) {
                    if (resources.isDestroyed() || Date.now() + delay >= lastGrant + TUTORIAL_LEASE_TTL_MS) return false;
                    await new Promise<void>(resolve => resources.setTimeout(resolve, delay));
                    if (activeGuide || host !== window.reactChatWindowHost
                        || rt.yuiGuideCompactChatPrepareRequestId !== requestId
                        || Date.now() >= lastGrant + TUTORIAL_LEASE_TTL_MS) return false;
                    const state = host.getShellState?.();
                    if (!state?.authoritativeSnapshotActive || state.ownerLease?.owner !== 'tutorial'
                        || state.ownerLease.leaseId !== leaseId) return false;
                }
                let timeout = 0;
                try {
                    const release = host.releaseLease?.('tutorial', { leaseId });
                    const reply = release && 'promise' in release
                        ? await Promise.race([release.promise, new Promise<null>(resolve => {
                            timeout = resources.setTimeout(() => resolve(null), TUTORIAL_RELEASE_ACK_TIMEOUT_MS);
                        })]) : release;
                    if (reply?.accepted === true || reply?.reason === 'lease-id-mismatch') return true;
                } catch {
                    // Check the current owner before retrying a rejected transport promise.
                } finally {
                    if (timeout) resources.clearTimeout(timeout);
                }
                if (host !== window.reactChatWindowHost) return false;
                const owner = host.getShellState?.()?.ownerLease;
                if (owner?.owner === 'tutorial' && owner.leaseId !== leaseId) return true;
            }
            return false;
        }
        function release(): Promise<boolean> {
            if (releasing) return releasing;
            authorization.cancelled = true;
            activeGuide = null;
            cancelChange?.();
            resources.clearTimeout(timer);
            if (kind === 'yui' && legacyOwner?.requestId === requestId) legacyOwner = undefined;
            signal?.removeEventListener('abort', release);
            releasing = confirmRelease();
            if (kind === 'yui') yuiRelease = releasing;
            if (pending && kind === 'click') onReady(null);
            return releasing;
        }
        function invalidate() {
            if (activeGuide !== lease) return;
            void release();
            // The click runner may already be waiting on a step after its ready
            // promise resolved. Only the holder of this particular lease is notified.
            loss.abort();
            // Withdrawal is only for involuntary loss after ready. Normal restore
            // and replacement already came from the home page.
            if (kind === 'yui' && !pending && rt.yuiGuideCompactChatPrepareRequestId === requestId) {
                rt.applyYuiGuideCompactChatFixedLayout(false);
                onReady(null);
            }
        }
        function ownsPresentation() {
            const state = host.getShellState?.();
            return activeGuide === lease && host === window.reactChatWindowHost && state?.authoritativeSnapshotActive === true
                && state.ownerLease?.owner === 'tutorial' && state.ownerLease.leaseId === leaseId
                && !state.suppressions.includes('drawing-guess') && !state.suppressions.includes('user-closed');
        }
        async function setPresentation(desiredPresentation: 'expanded' | 'minimized') {
            // The click guide demonstrates folding using this same temporary slot.
            // Never reacquire a lease that the desktop has since revoked.
            const sentAt = Date.now();
            if (!host.acquireLease || (requested && (!ownsPresentation()
                || sentAt >= lastGrant + TUTORIAL_LEASE_TTL_MS))) {
                if (!pending) invalidate();
                return false;
            }
            requested = true;
            cancelChange?.();
            const grant = host.acquireLease({ owner: 'tutorial', leaseId, desiredPresentation });
            let result;
            if (!pending && 'promise' in grant) {
                // Preparation already has a timeout. Later demonstration steps need
                // their own deadline: a renewal does not acknowledge a mode change.
                const deadline = Math.min(sentAt + YUI_GUIDE_COMPACT_CHAT_PREPARE_TIMEOUT_MS,
                    lastGrant + TUTORIAL_LEASE_TTL_MS);
                let cancel!: () => void;
                const cancelled = new Promise<null>(resolve => { cancel = () => resolve(null); });
                cancelChange = cancel;
                const timeout = resources.setTimeout(invalidate, Math.max(0, deadline - Date.now()));
                try {
                    result = await Promise.race([grant.promise, cancelled]);
                    if (!result || cancelChange !== cancel) return false;
                    if (Date.now() >= deadline) {
                        invalidate();
                        return false;
                    }
                } finally {
                    resources.clearTimeout(timeout);
                    if (cancelChange === cancel) cancelChange = undefined;
                }
            } else {
                result = 'promise' in grant ? await grant.promise : grant;
            }
            if (!ownsPresentation()) {
                if (!pending) invalidate();
                return false;
            }
            if (result.accepted !== true) return false;
            lastGrant = Math.max(lastGrant, sentAt);
            if (!pending) scheduleRenewal();
            return true;
        }
        function scheduleRenewal() {
            // A confirmed presentation change supersedes any in-flight renewal.
            resources.clearTimeout(timer);
            const delay = Math.max(0, lastGrant + TUTORIAL_LEASE_RENEW_MS - Date.now());
            timer = resources.setTimeout(renew, delay);
        }
        async function renew(attempt = 0) {
            if (activeGuide !== lease) return;
            const sentAt = Date.now();
            const deadline = lastGrant + TUTORIAL_LEASE_TTL_MS;
            if (!ownsPresentation() || sentAt >= deadline) return invalidate();
            // The host can still grant renewals after home has exited. Require
            // fresh proof per interval, not per retry of one renewal.
            if (ownerRunId && attempt === 0) {
                if (lastHeartbeat === renewedThrough) {
                    invalidate();
                    if (rt.getYuiGuidePcOverlayLifecycleRunId() === ownerRunId
                        && rt.yuiGuideCompactChatPrepareRequestId === requestId) {
                        rt.clearYuiGuidePcOverlayBridgeState('home-heartbeat-lost', ownerRunId);
                    }
                    return;
                }
                renewedThrough = lastHeartbeat;
            }
            // A dropped reply cannot leave a local owner behind after the host TTL.
            const expiry = timer = resources.setTimeout(invalidate, deadline - sentAt);
            let result;
            try {
                result = await host.renewLease?.('tutorial', leaseId);
            } catch (error) {
                result = { accepted: false, error };
            }
            if (activeGuide !== lease || timer !== expiry) return;
            if (!ownsPresentation()) return invalidate();
            if (result?.accepted === true) {
                lastGrant = sentAt;
                return scheduleRenewal();
            }
            if (result?.error == null || result.reason) return invalidate();
            // Retry transport failures only inside the last confirmed grant.
            // If retries run out, leave the original expiry armed.
            const wait = TUTORIAL_RENEW_RETRY_MS[attempt];
            if (wait !== undefined && Date.now() + wait < deadline) {
                resources.clearTimeout(expiry);
                timer = resources.setTimeout(() => renew(attempt + 1), wait);
            }
        }
        function finish(ready: boolean, nativeCollapsed = false) {
            if (!pending || activeGuide !== lease) return;
            pending = false;
            resources.clearTimeout(timer);
            if (ready) scheduleRenewal();
            else release();
            onReady(ready ? lease : null, nativeCollapsed);
        }

        signal?.addEventListener('abort', release, { once: true });
        const prepareDeadline = Date.now() + YUI_GUIDE_COMPACT_CHAT_PREPARE_TIMEOUT_MS;
        timer = resources.setTimeout(() => finish(false), YUI_GUIDE_COMPACT_CHAT_PREPARE_TIMEOUT_MS);
        try {
            if (!host.releaseLease || !host.renewLease) return finish(false);
            // The page bus can outrun the native relay that lifts an earlier
            // close. Only watch for it, within the timeout above. The lease and
            // the open request must never undo a close the desktop still holds.
            for (;;) {
                const suppressions = host.getShellState?.()?.suppressions;
                if (suppressions?.includes('drawing-guess')) return finish(false);
                if (!suppressions?.includes('user-closed')) break;
                await new Promise<void>(resolve => resources.setTimeout(resolve, YUI_GUIDE_COMPACT_CHAT_HOST_RETRY_DELAY_MS));
                if (activeGuide !== lease) return;
                // Late timers run in due order, so this can wake before the timeout.
                if (Date.now() >= prepareDeadline) return finish(false);
            }
            if (!await setPresentation('expanded')) return finish(false);
            if (activeGuide !== lease) return;

            const bridge = window.nekoChatWindow;
            const preparation = bridge?.prepareExpandedForTutorial
                ? bridge.prepareExpandedForTutorial()
                : bridge?.ensureExpandedForTutorial?.();
            const open = invokeYuiGuideExternalChatOpen(authorization);
            const [native, opened] = await Promise.all([preparation, open.promise ?? open.value]);
            if (activeGuide !== lease) return;
            const state = host.getShellState?.();
            const nativeReady = !bridge?.prepareExpandedForTutorial || native?.ready === true;
            // A busy carrier can reach compact after an accepted open reply.
            // Only a confirmed native transition may supersede that early snapshot.
            const openConfirmed = opened?.opened === true
                || (native?.ready === true && opened?.response?.accepted === true);
            finish(nativeReady && openConfirmed && !opened?.cancelled && opened?.accepted !== false
                && ownsPresentation() && state?.visible === true && state.surfaceMode === 'compact',
                native?.wasCollapsed === true);
        } catch {
            finish(false);
        }
    }

    function prepareYuiGuideCompactChatSurface(
        message: Record<string, any> | null | undefined,
        hostRetryAttempt?: number,
    ): boolean {
        const requestId = message && message.requestId ? String(message.requestId) : '';
        // The full renderer also receives the broadcast. Only /chat owns the native capsule.
        if (!requestId || window.location.pathname.startsWith('/chat_full')) return false;

        const retryAttempt = Number.isFinite(Number(hostRetryAttempt))
            ? Math.max(0, Number(hostRetryAttempt))
            : 0;
        if (retryAttempt > 0) {
            if (
                rt.yuiGuideCompactChatPrepareRequestId !== requestId
                || rt.yuiGuideCompactChatRestoreRequestId === requestId
                || rt.yuiGuidePcOverlayLifecycleClosed
                || !rt.isYuiGuideMessageForCurrentLifecycle(message)
            ) {
                // 新教程、结束消息或新 requestId 已接管时，旧 host 重试不得再展开聊天窗。
                return false;
            }
        } else if (rt.yuiGuideCompactChatPrepareRequestId === requestId) {
            // 同一请求可能同时经 BroadcastChannel 与原生 relay 到达；只保留一条准备/重试链。
            return true;
        } else {
            // Cold /chat can receive the queued prepare before lifecycle_started.
            if (message?.tutorialRunId && !rt.getYuiGuidePcOverlayLifecycleRunId()
                && !rt.openYuiGuidePcOverlayLifecycle(message)) {
                return false;
            }
            rt.releaseYuiGuideCompactChatLease();
            yuiRelease = undefined;
            rt.yuiGuideCompactChatPrepareRequestId = requestId;
            if (!activeGuide && message?.tutorialRunId && message.ownerHeartbeat !== true
                && rt.isElectronCrossWindowBusActive()) {
                legacyOwner = { requestId, runId: message.tutorialRunId, sequence: 0 };
            }
            // host 尚未安装时无法读取折叠态；先清空旧请求快照，准备成功后再记录真实状态。
            rt.yuiGuideCompactChatPrepareWasCollapsed = false;
        }

        const host = getReactChatWindowHost();
        const nativeBridge = window.nekoChatWindow || null;
        const hasReadyHost = !!(
            host
            && typeof host.openWindow === 'function'
            && typeof host.getChatSurfaceMode === 'function'
        );
        const hasNativePreparation = !!(
            nativeBridge
            && (hasReadyHost || !window.__NEKO_DESKTOP_RUNTIME__)
            && (
                typeof nativeBridge.prepareExpandedForTutorial === 'function'
                || typeof nativeBridge.ensureExpandedForTutorial === 'function'
            )
        );
        if (!hasNativePreparation && !hasReadyHost) {
            if (retryAttempt < YUI_GUIDE_COMPACT_CHAT_HOST_RETRY_LIMIT) {
                // /chat 会先加载 interpage relay、后安装 React host；在主页面握手超时内等待，
                // 不能把“host 尚未安装”当成胶囊已经展开。
                rt.yuiGuideInterpageResources.setTimeout(function () {
                    prepareYuiGuideCompactChatSurface(message, retryAttempt + 1);
                }, YUI_GUIDE_COMPACT_CHAT_HOST_RETRY_DELAY_MS);
                return true;
            }
            legacyOwner = undefined;
            rt.postYuiGuideMessageToPet('yui_guide_compact_chat_ready', {
                requestId: requestId,
                ready: false,
                wasCollapsed: false,
                timestamp: Date.now()
            });
            return false;
        }

        const hostMode = host && typeof host.getChatSurfaceMode === 'function'
            ? host.getChatSurfaceMode()
            : '';
        const wasCollapsed = hostMode === 'minimized'
            || !!(nativeBridge && typeof nativeBridge.isCollapsed === 'function' && nativeBridge.isCollapsed());

        // 主页超时后已无法收到 ready 回执；按 request 保存真实初始形态，后续取消请求
        // 才能只恢复原本的毛球，而不把原本展开的胶囊错误折叠。
        rt.yuiGuideCompactChatPrepareWasCollapsed = wasCollapsed;
        if (host?.getShellState?.()?.authoritativeSnapshotActive) {
            // Restore is derived from the base presentation and remaining leases.
            // A second native minimize could overwrite a newer user choice.
            rt.yuiGuideCompactChatRestoreRequestId = requestId;
            const tutorialRunId = rt.getYuiGuidePcOverlayLifecycleRunId();
            const ownerRunId = message?.ownerHeartbeat === true ? tutorialRunId : '';
            void prepareDesktopGuideChat(host, requestId, 'yui', (lease, nativeCollapsed) => {
                const posted = rt.postYuiGuideMessageToPet('yui_guide_compact_chat_ready', {
                    requestId, tutorialRunId, ready: !!lease, ownerHeartbeat: !!ownerRunId,
                    wasCollapsed: wasCollapsed || nativeCollapsed === true,
                    timestamp: Date.now()
                }, { bypassDedup: !lease, onAsyncFailure: () => { void lease?.release(); } });
                if (!posted) lease?.release();
            }, undefined, ownerRunId);
            return true;
        }

        let nativePreparation: any = null;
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
        const hostExpanded = ensureYuiGuideExternalChatExpanded();
        if (!hasNativePreparation && !hostExpanded) {
            // host 已安装但同步展开失败时必须明确回执失败，不能让 null 被当成成功。
            rt.postYuiGuideMessageToPet('yui_guide_compact_chat_ready', {
                requestId: requestId,
                ready: false,
                wasCollapsed: wasCollapsed,
                timestamp: Date.now()
            });
            return false;
        }

        Promise.resolve(nativePreparation).then(function (result: any) {
            const nativeResult = result && typeof result === 'object' ? result : {};
            rt.postYuiGuideMessageToPet('yui_guide_compact_chat_ready', {
                requestId: requestId,
                ready: nativeResult.ready !== false,
                wasCollapsed: nativeResult.wasCollapsed === true || wasCollapsed,
                timestamp: Date.now()
            });
        }).catch(function (error) {
            console.warn('[YuiGuide] Native compact chat preparation failed:', error);
            rt.postYuiGuideMessageToPet('yui_guide_compact_chat_ready', {
                requestId: requestId,
                ready: false,
                wasCollapsed: wasCollapsed,
                timestamp: Date.now()
            });
        });
        return true;
    }

    function restoreYuiGuideCompactChatSurface(message: Record<string, any> | null | undefined): boolean | Promise<boolean> {
        if (!message) return false;
        const requestId = message.requestId ? String(message.requestId) : '';
        // restore 必须属于当前最近一次 prepare；快速重启教程时，旧 run 的迟到恢复
        // 不能把新教程刚展开的胶囊重新折叠。新版恢复消息始终携带 requestId。
        if (!requestId || rt.yuiGuideCompactChatPrepareRequestId !== requestId) {
            return false;
        }
        if (rt.yuiGuideCompactChatRestoreRequestId === requestId) {
            return rt.releaseYuiGuideCompactChatLease();
        }
        // Even a restore with no collapse snapshot cancels any outstanding host retry.
        rt.yuiGuideCompactChatRestoreRequestId = requestId;
        let shouldRestoreCollapsed = message.wasCollapsed === true;
        if (message.restoreFromPrepareSnapshot === true) {
            // 超时恢复只信任当前 prepare 在聊天窗捕获的真实状态；主页的未知状态不能
            // 保守地当成毛球，否则原本展开的胶囊也会被错误折叠。
            shouldRestoreCollapsed = rt.yuiGuideCompactChatPrepareWasCollapsed === true;
        }
        if (!shouldRestoreCollapsed) return false;

        const nativeBridge = window.nekoChatWindow || null;
        if (nativeBridge && typeof nativeBridge.restoreCollapsedAfterTutorial === 'function') {
            try {
                nativeBridge.restoreCollapsedAfterTutorial();
                return true;
            } catch (error) {
                console.warn('[YuiGuide] Failed to restore native collapsed chat surface:', error);
            }
        }

        const host = getReactChatWindowHost();
        if (host && typeof host.setChatSurfaceMode === 'function') {
            // 旧版桌面桥及浏览器环境没有原生恢复 API，仍通过现有 surface 状态机折叠。
            host.setChatSurfaceMode('minimized');
            return true;
        }
        return false;
    }

    function relayYuiGuideChatCommand(data: Record<string, any> | null | undefined): void {
        const detail = data && typeof data === 'object' ? Object.assign({}, data) : {};
        window.dispatchEvent(new CustomEvent('neko:tutorial-overlay-relay', { detail: detail }));
        if (window.parent && window.parent !== window) {
            try {
                window.parent.postMessage({
                    action: '__nekoTutorialOverlayRelay',
                    detail: detail
                }, window.location.origin);
            } catch (_) {
                // Parent relay is best-effort; the local DOM event is the primary path.
            }
        }
    }

    function applyYuiGuideChatInputLocked(locked: boolean, reason?: string): void {
        const host = getReactChatWindowHost();
        if (host && typeof host.setHomeTutorialInputLocked === 'function') {
            host.setHomeTutorialInputLocked(locked === true, reason || 'externalized-chat-guide');
        }
    }

    function applyYuiGuideCompactChatFixedLayout(fixed: boolean): void {
        if (!document.body) {
            return;
        }
        document.body.classList.toggle('yui-guide-compact-chat-fixed', fixed === true);
    }

    function applyYuiGuideCompactHistoryOpen(open: boolean, reason?: string): void {
        const host = getReactChatWindowHost();
        if (host && typeof host.setCompactHistoryOpen === 'function') {
            host.setCompactHistoryOpen(open === true, reason || 'external-yui-guide');
        }
    }

    function applyYuiGuideAvatarToolMenuOpen(open: boolean, reason?: string): void {
        const host = getReactChatWindowHost();
        if (host && typeof host.setAvatarToolMenuOpen === 'function') {
            host.setAvatarToolMenuOpen(open === true, reason || 'externalized-chat-guide');
        }
    }

    function applyYuiGuideCompactToolDrawerOpen(open: boolean, reason?: string): void {
        const host = getReactChatWindowHost();
        const command = host?.setCompactToolDrawerOpen ?? host?.setCompactToolFanOpen;
        if (typeof command === 'function') {
            command.call(host, open === true, reason || 'externalized-chat-guide');
        }
    }

    function dispatchCrossWindowIdleActivity(detail?: Record<string, any>): void {
        window.dispatchEvent(new CustomEvent('neko:cross-window-user-activity', {
            detail: Object.assign({
                source: '',
                kind: 'interaction',
                via: 'broadcast-channel',
                timestamp: Date.now()
            }, detail || {})
        }));
    }

    function dispatchIdleReturnBallState(detail?: Record<string, any>): void {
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

    function dispatchIdleChatMinimizedState(detail?: Record<string, any>): boolean {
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

    function dispatchIdleChatCompactSurfaceState(detail?: Record<string, any>): void {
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

    function dispatchIdleCat1CompactMirrorState(detail?: Record<string, any>): void {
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

    function dispatchIdleCat1PlayYarnVisibility(detail?: Record<string, any>): void {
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

    function dispatchIdleCat1PlaygroundYarnRequest(detail?: Record<string, any>): void {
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

    function dispatchIdleCat1PlaygroundYarnActivate(detail?: Record<string, any>): void {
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

    function dispatchIdleChatPairMoveBounds(detail?: Record<string, any>): void {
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

    function broadcastCrossWindowIdleActivity(source: string, kind?: string): void {
        if (!isStandaloneChatPage()) return;

        const now = Date.now();
        if (now - rt._lastCrossWindowIdleActivityAt < rt.CROSS_WINDOW_IDLE_ACTIVITY_MIN_INTERVAL_MS) {
            return;
        }
        rt._lastCrossWindowIdleActivityAt = now;

        const payload = {
            action: 'idle_activity',
            source: source || 'interaction',
            kind: kind === 'conversation' ? 'conversation' : 'interaction',
            lanlan_name: rt.getCurrentCharacterName(),
            timestamp: now
        };

        rt.postInterpageMessage(payload, { openerFallback: true });
    }

    function bindStandaloneChatIdleActivityRelay(): void {
        if (!isStandaloneChatPage()) return;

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

    bindStandaloneChatIdleActivityRelay();

    rt.applyYuiGuideChatLockState = applyYuiGuideChatLockState;
    rt.ensureYuiGuideExternalChatExpanded = ensureYuiGuideExternalChatExpanded;
    rt.handleYuiGuideClickAvatarToolButtonCommand = handleYuiGuideClickAvatarToolButtonCommand;
    rt.cancelPendingYuiGuideAvatarToolClick = cancelPendingYuiGuideAvatarToolClick;
    rt.reconcilePendingYuiGuideAvatarToolClickOnLifecycleChange = reconcilePendingYuiGuideAvatarToolClickOnLifecycleChange;
    rt.prepareYuiGuideCompactChatSurface = prepareYuiGuideCompactChatSurface;
    rt.restoreYuiGuideCompactChatSurface = restoreYuiGuideCompactChatSurface;
    rt.applyYuiGuideChatInputLocked = applyYuiGuideChatInputLocked;
    rt.applyYuiGuideCompactChatFixedLayout = applyYuiGuideCompactChatFixedLayout;
    rt.applyYuiGuideCompactHistoryOpen = applyYuiGuideCompactHistoryOpen;
    rt.applyYuiGuideAvatarToolMenuOpen = applyYuiGuideAvatarToolMenuOpen;
    rt.applyYuiGuideCompactToolDrawerOpen = applyYuiGuideCompactToolDrawerOpen;
    rt.dispatchCrossWindowIdleActivity = dispatchCrossWindowIdleActivity;
}
