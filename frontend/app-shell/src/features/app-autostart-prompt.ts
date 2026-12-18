import type { AutostartProvider, AutostartStatus } from './app-autostart-provider';
import type { PromptFetchOptions, PromptShared, PromptWindow } from './prompt-types';

interface PromptServerState {
    status?: string;
    autostart_enabled?: boolean;
    completed_at?: number;
    deferred_until?: number;
    can_never_remind?: boolean;
}
interface PromptResponse {
    state?: PromptServerState;
    already_acknowledged?: boolean;
    should_prompt?: boolean;
    prompt_reason?: string;
    prompt_token?: string;
}
interface PromptDecision {
    decision: 'never' | 'later' | 'accept';
    prompt_token: string;
    autostart_provider?: string;
    result?: 'enabled' | 'approval_pending' | 'failed';
    error?: string;
}
interface HeartbeatBatch {
    foregroundDelta: number;
    homeInteractionsDelta: number;
    chatTurnsDelta: number;
    voiceSessionsDelta: number;
    heartbeatToken: string | null;
}
type Capability = Pick<AutostartStatus, 'supported' | 'enabled' | 'authoritative' | 'provider'>;
interface StatusOptions {
    source?: string;
    silent?: boolean;
    maxAgeMs?: number;
    force?: boolean;
    invalidateAuthoritative?: boolean;
}
declare const window: Window & typeof globalThis & PromptWindow & {
    nekoAutostartProvider?: AutostartProvider;
    nekoPromptShared?: PromptShared;
    appAutostartPrompt?: { init(): void };
    __NEKO_TUTORIAL_STARTUP_SETTLED__?: boolean;
    CharacterPersonalityOnboarding?: {
        whenSettled(): Promise<void>;
        overlay?: HTMLElement;
        pendingResumeAfterTutorial?: boolean;
    };
    i18next?: { language?: string };
};

export function init(): void {
    'use strict';

    const HEARTBEAT_INTERVAL_MS = 15000;
    const FAST_HEARTBEAT_DELAY_MS = 1200;
    const TUTORIAL_GATE_FALLBACK_MS = 15000;
    const TUTORIAL_GATE_QUIET_MS = 200;
    const AUTOSTART_STATUS_MAX_AGE_MS = HEARTBEAT_INTERVAL_MS;
    const AUTOSTART_PROMPT_COORDINATION_KEY = 'home-autostart-prompt';
    const AUTOSTART_PROMPT_PRIORITY = 100;
    const AUTOSTART_PROMPT_VOICE_BASE_URL = '/static/autostart_prompt_voices/';
    const AUTOSTART_PROMPT_VOICE_LANGUAGES: Record<string, string> = {
        'zh': 'zh-CN',
        'zh-cn': 'zh-CN',
        'zh-hans': 'zh-CN',
        'cn': 'zh-CN',
        'zh-tw': 'zh-TW',
        'zh-hant': 'zh-TW',
        'tw': 'zh-TW',
        'en': 'en',
        'ko': 'ko',
        'ko-kr': 'ko',
        'ru': 'ru',
        'ru-ru': 'ru',
    };

    const promptShared = window.nekoPromptShared;
    if (!promptShared || typeof promptShared.createPromptTools !== 'function') {
        console.error('[AutostartPrompt] prompt helpers unavailable');
        window.appAutostartPrompt = {
            init: function () { },
        };
        return;
    }

    const promptTools = promptShared.createPromptTools({
        flowPrefix: '[AutostartPromptFlow]',
        loggerName: 'AutostartPrompt',
    });

    const mod = {} as { init(): void };
    const state = {
        initialized: false,
        heartbeatTimer: null as ReturnType<typeof setInterval> | null,
        fastHeartbeatTimer: null as ReturnType<typeof setTimeout> | null,
        requestInFlight: false,
        pendingHeartbeatAfterFlight: false,
        pendingHeartbeatBatch: null as HeartbeatBatch | null,
        promptOpen: false,
        lastPromptTokenSeen: null as string | null,
        pendingForegroundMs: 0,
        foregroundStartedAt: null as number | null,
        pendingWeakHomeInteractions: 0,
        pendingChatTurns: 0,
        pendingVoiceSessions: 0,
        deferredUntil: 0,
        canNeverRemind: false,
        autostartEnabled: false,
        autostartSupported: true,
        autostartStatusLoaded: false,
        autostartStatusRequestInFlight: null as Promise<Capability> | null,
        autostartStatusAuthoritative: false,
        autostartProvider: '',
        autostartStatusUpdatedAt: 0,
        pendingDecisionPayload: null as PromptDecision | null,
        foregroundTrackingReady: false,
        foregroundGateStarted: false,
        foregroundTrackingBlockedHeartbeat: false,
    };

    const shortPromptToken = promptTools.shortToken;
    const describeTarget = promptTools.describeTarget;
    const logFlow = promptTools.logFlow;
    const translate = promptTools.translate;
    const normalizeMs = promptTools.normalizeMs;
    const requestJson: (url: string, options?: PromptFetchOptions) => Promise<PromptResponse> = promptTools.requestJson;
    const requestPromptDisplay = promptTools.requestPromptDisplay;
    const isWeakHomePointerTarget = promptTools.isWeakHomePointerTarget;
    const isWeakHomeFocusTarget = promptTools.isWeakHomeFocusTarget;
    const isWeakHomeChangeTarget = promptTools.isWeakHomeChangeTarget;
    const foregroundTracker = promptTools.attachForegroundTracker(state);
    const syncForegroundWindowNow = foregroundTracker.syncForegroundWindow;
    const consumeForegroundDeltaNow = foregroundTracker.consumeForegroundDelta;

    function syncForegroundWindow() {
        if (!state.foregroundTrackingReady) {
            return;
        }
        syncForegroundWindowNow();
    }

    function consumeForegroundDelta() {
        if (!state.foregroundTrackingReady) {
            state.pendingForegroundMs = 0;
            state.foregroundStartedAt = null;
            state.foregroundTrackingBlockedHeartbeat = true;
            return 0;
        }
        return consumeForegroundDeltaNow();
    }

    function createHeartbeatToken() {
        if (window.crypto && typeof window.crypto.randomUUID === 'function') {
            return window.crypto.randomUUID();
        }
        return 'heartbeat-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
    }

    function buildAutostartCapabilitySnapshot() {
        return {
            supported: state.autostartSupported,
            enabled: state.autostartEnabled,
            authoritative: state.autostartStatusAuthoritative,
            provider: state.autostartProvider,
        };
    }

    function isAutostartStatusFresh(maxAgeMs: number) {
        if (!state.autostartStatusLoaded || state.autostartStatusUpdatedAt <= 0) {
            return false;
        }
        return (Date.now() - state.autostartStatusUpdatedAt) < maxAgeMs;
    }

    function getAutostartProvider() {
        const provider = window.nekoAutostartProvider;
        if (
            provider
            && typeof provider.getStatus === 'function'
            && typeof provider.enable === 'function'
        ) {
            return provider;
        }
        return null;
    }

    function applyServerState(serverState: PromptServerState, source: string) {
        if (!serverState || typeof serverState !== 'object') {
            return;
        }

        const previous = {
            autostartEnabled: state.autostartEnabled,
            deferredUntil: state.deferredUntil,
            canNeverRemind: state.canNeverRemind,
        };
        const status = serverState.status ? String(serverState.status).toLowerCase() : '';
        const serverAutostartEnabled = serverState.autostart_enabled === true;
        const completedAt = normalizeMs(serverState.completed_at);

        state.deferredUntil = normalizeMs(serverState.deferred_until);
        state.canNeverRemind = serverState.can_never_remind === true;
        if (!state.autostartStatusAuthoritative) {
            state.autostartEnabled = serverAutostartEnabled || status === 'completed' || completedAt > 0;
        }

        const changed = previous.autostartEnabled !== state.autostartEnabled
            || previous.deferredUntil !== state.deferredUntil
            || previous.canNeverRemind !== state.canNeverRemind;

        if (changed || source === 'initial-state') {
            logFlow('state-sync', {
                source: source || 'unknown',
                status: status || null,
                autostartEnabled: state.autostartEnabled,
                deferredUntil: state.deferredUntil || 0,
                canNeverRemind: state.canNeverRemind,
            });
        }
    }

    function applyAutostartCapabilityState(response: Capability) {
        state.autostartStatusLoaded = true;
        state.autostartSupported = response && response.supported !== false;
        state.autostartEnabled = !!(response && response.enabled);
        state.autostartStatusAuthoritative = !!(response && response.authoritative);
        state.autostartProvider = response && response.provider ? String(response.provider) : '';
        state.autostartStatusUpdatedAt = Date.now();
    }

    function isTransientError(value: unknown) {
        const error = value as { status?: number; code?: string; message?: string } | null;
        const status = Number(error && error.status);
        if (Number.isFinite(status)) {
            if (status >= 500) {
                return true;
            }
            if (status >= 400 && status <= 499) {
                return false;
            }
        }

        const code = String((error && error.code) || '').toLowerCase();
        if (
            code === 'timeout'
            || code === 'network_error'
            || code === 'networkerror'
            || code === 'failed_to_fetch'
            || code === 'aborterror'
        ) {
            return true;
        }
        if (/^http_4\d\d$/.test(code)) {
            return false;
        }
        if (/^http_5\d\d$/.test(code)) {
            return true;
        }

        const message = String((error && error.message) || error || '').toLowerCase();
        if (!message) {
            return false;
        }
        if (
            message.includes('failed to fetch')
            || message.includes('networkerror')
            || message.includes('network request failed')
            || message.includes('load failed')
            || message.includes('timeout')
            || message.includes('timed out')
            || message.includes('econnreset')
            || message.includes('econnrefused')
            || message.includes('eai_again')
            || message.includes('offline')
        ) {
            return true;
        }
        const httpStatusMatch = message.match(/\bhttp\s+(\d{3})\b/i);
        if (httpStatusMatch) {
            const httpStatus = Number(httpStatusMatch[1]);
            if (httpStatus >= 500) {
                return true;
            }
            if (httpStatus >= 400 && httpStatus <= 499) {
                return false;
            }
        }
        return false;
    }

    let autostartChangedListenerInstalled = false;

    function handleAutostartStatusChanged(event: Event & { detail?: AutostartStatus }) {
        const detail = event && event.detail;
        if (
            detail
            && typeof detail === 'object'
            && 'enabled' in detail
            && 'supported' in detail
            && 'provider' in detail
        ) {
            applyAutostartCapabilityState(detail);
            logFlow('autostart-status', {
                source: 'shell-event',
                provider: detail.provider,
                authoritative: !!detail.authoritative,
                supported: state.autostartSupported,
                enabled: state.autostartEnabled,
                platform: detail.platform,
                mechanism: detail.mechanism,
            });
            scheduleFastHeartbeat();
            return;
        }
        // detail 不完整：仅清零时间戳，下一次 ensureAutostartStatusFresh 会重新 poll。
        state.autostartStatusUpdatedAt = 0;
        scheduleFastHeartbeat();
    }

    async function postDecision(payload: PromptDecision) {
        try {
            const response = await requestJson('/api/autostart-prompt/decision', {
                method: 'POST',
                json: payload,
            });
            state.pendingDecisionPayload = null;
            if (response && response.state) {
                applyServerState(response.state, 'decision');
            }
            logFlow('decision', {
                decision: payload && payload.decision,
                result: payload && payload.result,
                token: shortPromptToken(payload && payload.prompt_token),
                status: response && response.state ? response.state.status : null,
            });
        } catch (error) {
            if (isTransientError(error)) {
                state.pendingDecisionPayload = payload || null;
                scheduleFastHeartbeat();
                console.warn('[AutostartPrompt] failed to persist decision, will retry:', error);
                return;
            }
            console.warn('[AutostartPrompt] failed to persist decision permanently; not retrying:', error);
        }
    }

    async function postShownAck(promptToken: string) {
        if (!promptToken) return;
        try {
            const response = await requestJson('/api/autostart-prompt/shown', {
                method: 'POST',
                json: { prompt_token: promptToken },
            });
            if (response && response.state) {
                applyServerState(response.state, 'shown');
            }
            logFlow('shown', {
                token: shortPromptToken(promptToken),
                alreadyAcknowledged: !!(response && response.already_acknowledged),
            });
        } catch (error) {
            console.warn('[AutostartPrompt] failed to ack prompt shown:', error);
        }
    }

    async function loadInitialServerState() {
        try {
            const response = await requestJson('/api/autostart-prompt/state', {
                cache: 'no-store',
            });
            if (response && response.state) {
                applyServerState(response.state, 'initial-state');
            }
        } catch (error) {
            console.warn('[AutostartPrompt] failed to load initial state:', error);
        }
    }

    async function loadAutostartStatus(options?: StatusOptions) {
        const requestOptions = options || {};

        if (state.autostartStatusRequestInFlight) {
            return state.autostartStatusRequestInFlight;
        }

        const provider = getAutostartProvider();
        if (!provider) {
            // Provider script 没加载（CSP / 网络失败等降级路径）：稳定落到 unsupported，
            // 避免 heartbeat 继续带着默认 autostartSupported=true 请求 prompt token。
            const unsupported = {
                ok: true,
                supported: false,
                enabled: false,
                authoritative: true,
                provider: 'neko-pc',
                mechanism: 'desktop-bridge-unavailable',
            };
            applyAutostartCapabilityState(unsupported);
            return Promise.resolve(unsupported);
        }

        const requestIssuedAt = Date.now();
        const request = provider.getStatus().then(function (response) {
            // shell 事件 (neko:autostart-status-changed) 可能在 IPC 期间把
            // state.autostartStatusUpdatedAt 推进到 requestIssuedAt 之后。
            // 这时该响应相对 shell 快照已经过期，直接丢弃避免把旧 enabled 回写覆盖新状态。
            if (requestIssuedAt < state.autostartStatusUpdatedAt) {
                logFlow('autostart-status', {
                    source: requestOptions.source || 'unknown',
                    droppedAsStale: true,
                });
                return buildAutostartCapabilitySnapshot();
            }
            applyAutostartCapabilityState(response);
            logFlow('autostart-status', {
                source: requestOptions.source || 'unknown',
                provider: response && response.provider,
                authoritative: !!(response && response.authoritative),
                supported: state.autostartSupported,
                enabled: state.autostartEnabled,
                platform: response && response.platform,
                mechanism: response && response.mechanism,
            });
            return response;
        }).catch(function (error) {
            if (!requestOptions.silent) {
                console.warn('[AutostartPrompt] failed to load autostart status:', error);
            }
            throw error;
        }).finally(function () {
            if (state.autostartStatusRequestInFlight === request) {
                state.autostartStatusRequestInFlight = null;
            }
        });

        state.autostartStatusRequestInFlight = request;
        return request;
    }

    async function ensureAutostartStatusFresh(options?: StatusOptions) {
        const requestOptions = options || {};
        const maxAgeMs = normalizeMs(requestOptions.maxAgeMs) || AUTOSTART_STATUS_MAX_AGE_MS;
        if (!requestOptions.force && isAutostartStatusFresh(maxAgeMs)) {
            return buildAutostartCapabilitySnapshot();
        }

        try {
            return await loadAutostartStatus(requestOptions);
        } catch (error) {
            if (requestOptions.invalidateAuthoritative !== false) {
                state.autostartStatusAuthoritative = false;
            }
            throw error;
        }
    }

    async function getAutostartStatusForHeartbeat() {
        try {
            const response = await ensureAutostartStatusFresh({
                source: 'heartbeat',
                silent: true,
            });
            return {
                supported: response && response.supported !== false,
                enabled: !!(response && response.enabled),
                authoritative: !!(response && response.authoritative),
                provider: response && response.provider ? String(response.provider) : state.autostartProvider,
            };
        } catch (_) {
            return {
                supported: state.autostartSupported,
                enabled: state.autostartEnabled,
                authoritative: false,
                provider: state.autostartProvider,
            };
        }
    }

    async function enableAutostart() {
        const provider = getAutostartProvider();
        if (!provider) {
            throw new Error('autostart_provider_unavailable');
        }

        const response = await provider.enable();
        applyAutostartCapabilityState(response);
        logFlow('autostart-enabled', {
            provider: response && response.provider,
            authoritative: !!(response && response.authoritative),
            enabled: state.autostartEnabled,
            platform: response && response.platform,
            mechanism: response && response.mechanism,
        });
        return response;
    }

    async function sendHeartbeat() {
        if (!state.initialized) return;
        if (state.requestInFlight) {
            state.pendingHeartbeatAfterFlight = true;
            return;
        }

        state.requestInFlight = true;
        let activeBatch = null;
        let usingRetryBatch = false;

        try {
            const autostartStatus = await getAutostartStatusForHeartbeat();
            if (
                !autostartStatus.authoritative
                && !autostartStatus.supported
                && !autostartStatus.enabled
            ) {
                return;
            }

            const retryBatch = state.pendingHeartbeatBatch;
            if (retryBatch) {
                activeBatch = retryBatch;
                usingRetryBatch = true;
            } else {
                const foregroundDelta = consumeForegroundDelta();
                const homeInteractionsDelta = state.pendingWeakHomeInteractions;
                const chatTurnsDelta = state.pendingChatTurns;
                const voiceSessionsDelta = state.pendingVoiceSessions;
                const hasReplaySensitiveDelta = (
                    foregroundDelta > 0
                    || homeInteractionsDelta > 0
                    || chatTurnsDelta > 0
                    || voiceSessionsDelta > 0
                );
                activeBatch = {
                    foregroundDelta: foregroundDelta,
                    homeInteractionsDelta: homeInteractionsDelta,
                    chatTurnsDelta: chatTurnsDelta,
                    voiceSessionsDelta: voiceSessionsDelta,
                    heartbeatToken: hasReplaySensitiveDelta ? createHeartbeatToken() : '',
                };
                if (hasReplaySensitiveDelta) {
                    state.pendingWeakHomeInteractions = 0;
                    state.pendingChatTurns = 0;
                    state.pendingVoiceSessions = 0;
                    state.pendingHeartbeatBatch = activeBatch;
                }
            }

            const payload: Record<string, number | string | boolean> = {
                foreground_ms_delta: activeBatch.foregroundDelta,
                home_interactions_delta: activeBatch.homeInteractionsDelta,
                chat_turns_delta: activeBatch.chatTurnsDelta,
                voice_sessions_delta: activeBatch.voiceSessionsDelta,
                autostart_enabled: autostartStatus.enabled,
                autostart_supported: autostartStatus.supported,
                autostart_status_authoritative: autostartStatus.authoritative,
                autostart_provider: autostartStatus.provider,
            };

            // 只在真有 replay-sensitive delta 时带 heartbeat_token：
            // 断线/超时/响应解析失败时前端将未确认批次保留在 state.pendingHeartbeatBatch 中，
            // 重试时发送完全相同的 delta 与 heartbeat_token（同时新产生的增量继续留在 pending*），
            // 后端按 token 幂等 dedupe，避免同一批 foreground_ms 被阈值重复计入而误弹自启动提示。
            if (activeBatch.heartbeatToken) {
                payload.heartbeat_token = activeBatch.heartbeatToken;
            }

            if (state.pendingDecisionPayload) {
                const pendingPayload = state.pendingDecisionPayload;
                await postDecision(pendingPayload);
            }

            const data = await requestJson('/api/autostart-prompt/heartbeat', {
                method: 'POST',
                json: payload,
            });
            if (state.pendingHeartbeatBatch === activeBatch) {
                state.pendingHeartbeatBatch = null;
            }
            if (usingRetryBatch) {
                syncForegroundWindow();
                if (
                    state.pendingForegroundMs > 0
                    || state.pendingWeakHomeInteractions > 0
                    || state.pendingChatTurns > 0
                    || state.pendingVoiceSessions > 0
                ) {
                    state.pendingHeartbeatAfterFlight = true;
                }
            }
            if (data && data.state) {
                applyServerState(data.state, 'heartbeat');
            }
            logFlow('heartbeat', {
                foregroundMsDelta: activeBatch.foregroundDelta,
                weakHomeInteractionsDelta: activeBatch.homeInteractionsDelta,
                chatTurnsDelta: activeBatch.chatTurnsDelta,
                voiceSessionsDelta: activeBatch.voiceSessionsDelta,
                shouldPrompt: !!(data && data.should_prompt),
                reason: data && data.prompt_reason,
                token: shortPromptToken(data && data.prompt_token),
                autostartEnabled: state.autostartEnabled,
                provider: autostartStatus.provider || null,
                authoritative: autostartStatus.authoritative,
            });
            if (data && data.should_prompt) {
                try {
                    await waitForAutostartPromptGate().catch(function (error) {
                        console.warn('[AutostartPrompt] prompt gate failed, showing prompt anyway:', error);
                    });
                    await maybeShowPrompt(data.prompt_token);
                } catch (error) {
                    console.warn('[AutostartPrompt] prompt display failed:', error);
                }
            }
        } catch (error) {
            console.warn('[AutostartPrompt] heartbeat failed:', error);
        } finally {
            state.requestInFlight = false;
            if (state.pendingHeartbeatAfterFlight) {
                state.pendingHeartbeatAfterFlight = false;
                scheduleFastHeartbeat();
            }
        }
    }

    const scheduleFastHeartbeat = promptTools.createFastHeartbeatScheduler(
        state,
        sendHeartbeat,
        FAST_HEARTBEAT_DELAY_MS
    );

    function beginForegroundTrackingAfterGate() {
        if (state.foregroundTrackingReady) {
            return;
        }
        state.pendingForegroundMs = 0;
        state.foregroundStartedAt = null;
        state.foregroundTrackingReady = true;
        syncForegroundWindowNow();
        logFlow('foreground-gate-settled', {});
        if (state.foregroundTrackingBlockedHeartbeat) {
            state.foregroundTrackingBlockedHeartbeat = false;
            scheduleFastHeartbeat();
        }
    }

    function hasActiveTutorialSurface() {
        return !!document.querySelector([
            '.yui-guide-overlay',
            '.yui-guide-stage',
            '.driver-overlay',
            '.driver-popover',
            '#neko-day1-systray-intro-modal',
        ].join(', '));
    }

    function isTutorialBusy() {
        const manager = window.universalTutorialManager || null;
        return window.isNekoHomeTutorialPending === true
            || window.isNekoClickGuideActive === true
            || window.isInTutorial === true
            || !!(manager && (
                manager.isTutorialRunning
                || manager.activeAvatarFloatingGuideRound
                || manager.pendingTutorialStartSource
                || manager._pendingI18nStart
                || manager._teardownPromise
            ))
            || hasActiveTutorialSurface();
    }

    function waitForTutorialStartupBarrier() {
        return new Promise<void>((resolve) => {
            let moduleUnavailableFallbackExpired = false;
            let quietSince = 0;
            let pollTimer: ReturnType<typeof setInterval> | undefined;
            let fallbackTimer: ReturnType<typeof setTimeout> | undefined;
            let done = false;

            const finish = function () {
                if (done) {
                    return;
                }
                done = true;
                clearInterval(pollTimer);
                clearTimeout(fallbackTimer);
                window.removeEventListener('neko:startup-greeting-release', check);
                window.removeEventListener('neko:day1-systray-intro-closed', check);
                resolve();
            };
            const check = function () {
                if (done) {
                    return;
                }
                const startupState = window.__NEKO_TUTORIAL_STARTUP_SETTLED__;
                const tutorialModuleLoaded = typeof startupState === 'boolean';
                const tutorialDecisionPending = tutorialModuleLoaded
                    ? startupState !== true
                    : !moduleUnavailableFallbackExpired;
                if (tutorialDecisionPending || isTutorialBusy()) {
                    quietSince = 0;
                    return;
                }
                const now = Date.now();
                if (!quietSince) {
                    quietSince = now;
                    return;
                }
                if (now - quietSince >= TUTORIAL_GATE_QUIET_MS) {
                    finish();
                }
            };

            window.addEventListener('neko:startup-greeting-release', check);
            window.addEventListener('neko:day1-systray-intro-closed', check);
            pollTimer = setInterval(check, 50);
            fallbackTimer = setTimeout(function () {
                moduleUnavailableFallbackExpired = true;
                check();
            }, TUTORIAL_GATE_FALLBACK_MS);
            check();
        });
    }

    async function waitForAutostartPromptPrerequisites() {
        const AUTOSTART_GATE_FALLBACK_MS = 15000;
        if (typeof window.waitForStorageLocationStartupBarrier === 'function') {
            await window.waitForStorageLocationStartupBarrier();
        }

        const onboarding = window.CharacterPersonalityOnboarding;
        if (onboarding && typeof onboarding.whenSettled === 'function') {
            const settled = await Promise.race([
                onboarding.whenSettled().then(() => true),
                new Promise((resolve) => setTimeout(() => resolve(false), AUTOSTART_GATE_FALLBACK_MS)),
            ]);
            if (!settled) {
                const overlayActive = (onboarding.overlay && !onboarding.overlay.hidden)
                    || onboarding.pendingResumeAfterTutorial;
                if (overlayActive) {
                    await onboarding.whenSettled();
                }
            }
        }
    }

    async function waitForAutostartPromptGate() {
        // Register first so a release emitted while another startup gate is
        // pending cannot be missed.
        const tutorialStartupBarrier = waitForTutorialStartupBarrier();
        try {
            await waitForAutostartPromptPrerequisites();
        } finally {
            await tutorialStartupBarrier;
        }
    }

    function startForegroundTrackingGate() {
        if (state.foregroundGateStarted) {
            return;
        }
        state.foregroundGateStarted = true;
        void waitForAutostartPromptPrerequisites()
            .catch(function (error) {
                console.warn('[AutostartPrompt] foreground gate failed, starting timer anyway:', error);
            })
            .finally(beginForegroundTrackingAfterGate);
    }

    function isPromptSuppressedLocally() {
        return state.autostartEnabled
            || state.deferredUntil > Date.now();
    }

    function noteWeakHomeInteraction(source: string, target: EventTarget | null) {
        state.pendingWeakHomeInteractions += 1;
        logFlow('weak-action', {
            source: source,
            target: describeTarget(target),
            pendingWeakHomeInteractions: state.pendingWeakHomeInteractions,
        });
        scheduleFastHeartbeat();
    }

    async function handlePromptAcceptance(promptToken: string) {
        try {
            const response = await enableAutostart();
            if (response && response.requires_approval) {
                await postDecision({
                    decision: 'accept',
                    result: 'approval_pending',
                    autostart_provider: response && response.provider,
                    prompt_token: promptToken,
                });
                if (typeof window.showStatusToast === 'function') {
                    window.showStatusToast(
                        translate(
                            'autostartPrompt.requiresApproval',
                            '需要先在系统设置里批准开机自启动，批准后会自动生效'
                        ),
                        3500
                    );
                }
                scheduleFastHeartbeat();
                return;
            }
            if (!response || response.enabled !== true) {
                throw new Error(
                    response && response.error
                        ? response.error
                        : 'autostart_enable_failed'
                );
            }
            await postDecision({
                decision: 'accept',
                result: 'enabled',
                autostart_provider: response && response.provider,
                prompt_token: promptToken,
            });
            scheduleFastHeartbeat();
        } catch (error) {
            const detail = error as { message?: string } | null;
            const message = detail && detail.message ? detail.message : String(error);
            console.warn('[AutostartPrompt] failed to enable autostart:', error);
            await postDecision({
                decision: 'accept',
                result: 'failed',
                error: message,
                prompt_token: promptToken,
            });

            if (typeof window.showStatusToast === 'function') {
                window.showStatusToast(
                    translate(
                        'autostartPrompt.enableFailed',
                        '暂时无法开启开机自启动，请稍后再试'
                    ),
                    3500
                );
            }
        }
    }

    async function canShowPrompt(promptToken: string) {
        if (state.promptOpen) {
            return false;
        }
        if (isTutorialBusy()) {
            return false;
        }
        if (!promptToken) {
            return false;
        }
        if (promptToken === state.lastPromptTokenSeen) {
            return false;
        }
        try {
            await ensureAutostartStatusFresh({
                source: 'prompt-check',
                silent: true,
            });
        } catch (_) {
            return false;
        }
        if (!state.autostartSupported || isPromptSuppressedLocally() || isTutorialBusy()) {
            return false;
        }
        return typeof window.showDecisionPrompt === 'function';
    }

    function normalizeAutostartPromptVoiceLanguage(rawLanguage: string | null) {
        const normalized = String(rawLanguage || '').trim().toLowerCase().replace(/_/g, '-');
        if (!normalized) {
            return '';
        }
        if (AUTOSTART_PROMPT_VOICE_LANGUAGES[normalized]) {
            return AUTOSTART_PROMPT_VOICE_LANGUAGES[normalized];
        }
        const primary = normalized.split('-')[0];
        return AUTOSTART_PROMPT_VOICE_LANGUAGES[primary] || '';
    }

    function getAutostartPromptLanguage() {
        if (window.i18next && typeof window.i18next.language === 'string') {
            return normalizeAutostartPromptVoiceLanguage(window.i18next.language);
        }
        try {
            const storedLanguage = window.localStorage.getItem('i18nextLng');
            if (storedLanguage) {
                return normalizeAutostartPromptVoiceLanguage(storedLanguage);
            }
        } catch (_) {
            // ignore
        }
        if (window.navigator && typeof window.navigator.language === 'string') {
            return normalizeAutostartPromptVoiceLanguage(window.navigator.language);
        }
        return '';
    }

    function getAutostartPromptVoiceUrl() {
        const language = getAutostartPromptLanguage();
        if (!language) {
            return '';
        }
        return new URL(
            AUTOSTART_PROMPT_VOICE_BASE_URL + encodeURIComponent(language) + '.mp3',
            window.location.origin
        ).href;
    }

    function startAutostartPromptVoice() {
        const voiceUrl = getAutostartPromptVoiceUrl();
        if (!voiceUrl || typeof window.Audio !== 'function') {
            return null;
        }

        let audio = null;
        let stopped = false;
        try {
            audio = new window.Audio(voiceUrl);
            audio.preload = 'auto';
            const playResult = audio.play();
            if (playResult && typeof playResult.catch === 'function') {
                playResult.catch(() => { });
            }
        } catch (_) {
            return null;
        }

        return {
            stop: function () {
                if (stopped || !audio) {
                    return;
                }
                stopped = true;
                try {
                    audio.pause();
                } catch (_) {
                    // ignore
                }
                try {
                    audio.currentTime = 0;
                } catch (_) {
                    // ignore
                }
            }
        };
    }

    async function showPrompt(promptToken: string) {
        state.promptOpen = true;
        let promptVoice: ReturnType<typeof startAutostartPromptVoice> = null;
        const buttons = [
            {
                value: 'later',
                text: translate('autostartPrompt.later', '以后提醒'),
                variant: 'secondary'
            },
            {
                value: 'accept',
                text: translate('autostartPrompt.startNow', '开启自启动'),
                variant: 'primary'
            }
        ];
        if (state.canNeverRemind) {
            buttons.push({
                value: 'never',
                text: translate('autostartPrompt.never', '不再提示'),
                variant: 'link'
            });
        }
        const stopPromptVoice = function () {
            if (promptVoice && typeof promptVoice.stop === 'function') {
                promptVoice.stop();
            }
            promptVoice = null;
        };
        logFlow('prompt-open', { token: shortPromptToken(promptToken) });
        try {
            const decision = await window.showDecisionPrompt({
                skin: 'autostart-retention',
                title: translate('autostartPrompt.title', '要不要让 N.E.K.O. 开机自动启动？'),
                message: translate(
                    'autostartPrompt.message',
                    '下次开机，N.E.K.O. 会自动准备好。'
                ),
                dismissValue: null,
                closeOnClickOutside: false,
                closeOnEscape: false,
                onShown: function (modal) {
                    stopPromptVoice();
                    if (isTutorialBusy()) {
                        if (modal && typeof modal.close === 'function') {
                            modal.close(null);
                        }
                        return;
                    }
                    state.lastPromptTokenSeen = promptToken;
                    promptVoice = startAutostartPromptVoice();
                    return postShownAck(promptToken);
                },
                onResolve: stopPromptVoice,
                buttons: buttons
            });

            if (decision === 'never') {
                await postDecision({ decision: 'never', prompt_token: promptToken });
                return;
            }
            if (decision === 'later') {
                await postDecision({ decision: 'later', prompt_token: promptToken });
                return;
            }
            if (decision === 'accept') {
                await handlePromptAcceptance(promptToken);
            }
        } finally {
            stopPromptVoice();
            state.promptOpen = false;
        }
    }

    async function maybeShowPrompt(promptToken?: string) {
        if (!promptToken) {
            return;
        }

        await requestPromptDisplay({
            key: AUTOSTART_PROMPT_COORDINATION_KEY,
            priority: AUTOSTART_PROMPT_PRIORITY,
            shouldDisplay: function () {
                return canShowPrompt(promptToken);
            },
            display: function () {
                if (isTutorialBusy()) {
                    return null;
                }
                return showPrompt(promptToken);
            },
        });
    }

    function bindEvents() {
        document.addEventListener('visibilitychange', syncForegroundWindow);
        window.addEventListener('focus', syncForegroundWindow);
        window.addEventListener('blur', syncForegroundWindow);
        document.addEventListener('pointerdown', function (event) {
            if (state.promptOpen) {
                return;
            }
            if (isWeakHomePointerTarget(event.target)) {
                noteWeakHomeInteraction('pointer', event.target);
            }
        }, true);
        document.addEventListener('focusin', function (event) {
            if (state.promptOpen) {
                return;
            }
            if (isWeakHomeFocusTarget(event.target)) {
                noteWeakHomeInteraction('focus', event.target);
            }
        }, true);
        document.addEventListener('change', function (event) {
            if (state.promptOpen) {
                return;
            }
            if (isWeakHomeChangeTarget(event.target)) {
                noteWeakHomeInteraction('change', event.target);
            }
        }, true);

        window.addEventListener('neko:user-content-sent', function () {
            state.pendingChatTurns += 1;
            logFlow('strong-action', {
                type: 'chat_turn',
                pendingChatTurns: state.pendingChatTurns,
            });
            scheduleFastHeartbeat();
        });

        window.addEventListener('neko:voice-session-started', function () {
            state.pendingVoiceSessions += 1;
            logFlow('strong-action', {
                type: 'voice_session',
                pendingVoiceSessions: state.pendingVoiceSessions,
            });
            scheduleFastHeartbeat();
        });

        if (!autostartChangedListenerInstalled) {
            autostartChangedListenerInstalled = true;
            window.addEventListener('neko:autostart-status-changed', handleAutostartStatusChanged);
        }

        window.addEventListener('beforeunload', syncForegroundWindow);
    }

    mod.init = function init() {
        if (state.initialized) return;

        state.initialized = true;
        syncForegroundWindow();
        startForegroundTrackingGate();
        bindEvents();

        state.heartbeatTimer = setInterval(function () {
            void sendHeartbeat();
        }, HEARTBEAT_INTERVAL_MS);

        void Promise.allSettled([
            loadInitialServerState(),
            ensureAutostartStatusFresh({ source: 'init', silent: true }),
        ]).finally(function () {
            void sendHeartbeat();
        });
    };

    window.appAutostartPrompt = mod;
}
