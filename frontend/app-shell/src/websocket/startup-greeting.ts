import type { Payload, WebSocketEnvironment } from './types';
import type { createConversationSettings } from './conversation-settings';

export function createStartupGreeting(
    env: WebSocketEnvironment, settings: ReturnType<typeof createConversationSettings>,
) {
    const { window, S } = env;
    const { getConversationLanguageForCurrentCharacter, getExplicitConversationLanguageForCurrentCharacter } = settings;

    const GREETING_CHECK_RETRY_BASE_MS = 800;
    const GREETING_CHECK_RETRY_MAX_MS = 5000;
    const STARTUP_GREETING_RELEASE_FALLBACK_MS = 65000;
    const STARTUP_GREETING_RELEASE_EVENT = 'neko:startup-greeting-release';
    const AFTER_CHAT_REASON = 'yui15-after-chat';
    // Every cat-form return keeps the same minimum dwell time. Cat Mind
    // activity never bypasses this return-conversation gate.
    const CAT_GREETING_SILENT_BELOW_SECONDS = 180;
    const NEW_USER_ICEBREAKER_STORAGE_KEY = 'neko.new_user_icebreaker.v1';
    const NEW_USER_ICEBREAKER_BLOCKING_WINDOW_MS = 2 * 60 * 60 * 1000;

    function readNewUserIcebreakerStore() {
        try {
            if (typeof localStorage === 'undefined') return null;
            var raw = localStorage.getItem(NEW_USER_ICEBREAKER_STORAGE_KEY);
            if (!raw) return null;
            var parsed = JSON.parse(raw);
            return parsed && typeof parsed === 'object' ? parsed : null;
        } catch (_) {
            return null;
        }
    }

    function hasCompletedNewUserIcebreaker() {
        var store = readNewUserIcebreakerStore();
        var days = store && typeof store.days === 'object' ? store.days : null;
        var finalDay = days && days['7'];
        return !!(finalDay && finalDay.completed === true);
    }

    function isRecentNewUserIcebreakerEntry(entry: Payload) {
        if (!entry || typeof entry !== 'object') return false;
        var timestamps = [
            Number(entry.triggeredAt || 0),
            Number(entry.updatedAt || 0),
            Number(entry.completedAt || 0),
            Number(entry.endedAt || 0)
        ].filter(function (value) {
            return Number.isFinite(value) && value > 0;
        });
        if (!timestamps.length) return false;
        var latest = Math.max.apply(Math, timestamps);
        return Date.now() - latest <= NEW_USER_ICEBREAKER_BLOCKING_WINDOW_MS;
    }

    function isNewUserIcebreakerEntryBlocking(entry: Payload) {
        return !!(entry && entry.completed !== true && isRecentNewUserIcebreakerEntry(entry));
    }

    function isNewUserIcebreakerStorePeriodActive() {
        var store = readNewUserIcebreakerStore();
        var days = store && typeof store.days === 'object' ? store.days : null;
        if (!days) return false;
        if (hasCompletedNewUserIcebreaker()) return false;
        for (var day = 1; day <= 7; day += 1) {
            var entry = days[String(day)];
            // Leaving the seat does not complete the lesson, but it does
            // release the greeting when no live session owns it.
            if (day === 1 && (entry?.seatSkipped === true || entry?.seatInterrupted === true)) continue;
            if (isNewUserIcebreakerEntryBlocking(entry)) {
                return true;
            }
        }
        return false;
    }

    function isNewUserIcebreakerActiveForGreeting() {
        if (window.newUserIcebreaker && typeof window.newUserIcebreaker.getActiveSession === 'function') {
            try {
                if (window.newUserIcebreaker.getActiveSession()) return true;
            } catch (_) {}
        }
        try {
            var state = window.NekoNewUserIcebreakerState;
            if (state && typeof state.isPeriodActive === 'function') {
                if (state.isPeriodActive()) return true;
            }
        } catch (_) {}
        return isNewUserIcebreakerStorePeriodActive();
    }

    function isNewUserIcebreakerPeriodActive() {
        return isNewUserIcebreakerActiveForGreeting();
    }

    function isNewUserIcebreakerBlockingGreeting(_reason: string) {
        return isNewUserIcebreakerActiveForGreeting();
    }

    // ========================  Greeting check (after model loaded)  ========================
    // 需要 WS 已连接 AND 模型已加载 两个条件同时满足才发送，
    // 无论哪个先就绪都由后到的那个触发。
    function _isElementVisible(el: HTMLElement) {
        if (!el || el.hidden) return false;
        var style = window.getComputedStyle ? window.getComputedStyle(el) : null;
        if (style && (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0')) {
            return false;
        }
        var rect = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
        return !rect || rect.width > 0 || rect.height > 0;
    }
    function _hasVisibleGreetingBlocker(selectors: string[]) {
        for (var i = 0; i < selectors.length; i += 1) {
            var nodes = document.querySelectorAll<HTMLElement>(selectors[i]);
            for (var j = 0; j < nodes.length; j += 1) {
                if (_isElementVisible(nodes[j])) return true;
            }
        }
        return false;
    }
    function _isGreetingCheckBlocked() {
        if (!S.socket || S.socket.readyState !== WebSocket.OPEN) return true;
        if (S.isRecording || S.isPlaying) return true;
        if (S.assistantTurnId && S.assistantTurnId !== S.assistantTurnCompletedId) return true;
        if (S.assistantTurnAwaitingBubble || S.assistantSpeechActiveTurnId) return true;
        return _hasVisibleGreetingBlocker([
            '#prominent-notice-overlay',
            '.modal-overlay',
            '.modal-dialog',
            '#storage-location-overlay',
            '.storage-location-modal'
        ]);
    }
    function _resetGreetingCheckRetry(clearTimer: boolean) {
        S._greetingCheckRetryDelay = 0;
        if (clearTimer && S._greetingCheckRetryTimer) {
            clearTimeout(S._greetingCheckRetryTimer);
            S._greetingCheckRetryTimer = 0;
        }
    }
    function _scheduleGreetingCheckRetry() {
        if (S._greetingCheckRetryTimer) {
            clearTimeout(S._greetingCheckRetryTimer);
        }
        var delay = Number(S._greetingCheckRetryDelay) || GREETING_CHECK_RETRY_BASE_MS;
        S._greetingCheckRetryDelay = Math.min(delay * 2, GREETING_CHECK_RETRY_MAX_MS);
        S._greetingCheckRetryTimer = setTimeout(function () {
            S._greetingCheckRetryTimer = 0;
            _sendGreetingCheckIfReady();
        }, delay);
    }
    function _markGreetingCheckPending(isSwitch: boolean, reason: string) {
        S._greetingCheckPending = true;
        S._greetingCheckIsSwitch = !!isSwitch;
        S._greetingCheckReason = reason || '';
    }

    function consumeStartupGreetingReleasedDetail() {
        try {
            const detail = window.__NEKO_STARTUP_GREETING_RELEASED__;
            if (detail && detail.released === true) {
                delete window.__NEKO_STARTUP_GREETING_RELEASED__;
            }
            return detail && detail.released === true ? detail : null;
        } catch (_) {
            return null;
        }
    }

    function hasStartupGreetingReleaseProducer() {
        try {
            if (window.universalTutorialManager) {
                return true;
            }
        } catch (_) {}
        try {
            return !!document.querySelector('script[src*="/static/tutorial/core/universal-manager.js"],script[src*="tutorial/core/universal-manager.js"]');
        } catch (_) {
            return false;
        }
    }

    function isStartupTutorialActiveForGreeting() {
        try {
            // The finale owns the stage without locking the ordinary manager.
            if (window.NekoYui15?.active === true) return true;
            var manager = window.universalTutorialManager || null;
            if (manager && manager.isTutorialRunning === true) return true;
            if (manager && manager.activeAvatarFloatingGuideRound) return true;
            if (document.body && document.body.classList && document.body.classList.contains('yui-taking-over')) {
                return true;
            }
        } catch (_) {}
        return false;
    }

    function scheduleStartupGreetingReleaseFallback() {
        if (S._startupGreetingReleaseFallbackTimer) {
            clearTimeout(S._startupGreetingReleaseFallbackTimer);
        }
        S._startupGreetingReleaseFallbackTimer = setTimeout(function () {
            S._startupGreetingReleaseFallbackTimer = 0;
            if (S._startupGreetingReleasePending) {
                if (isStartupTutorialActiveForGreeting()) {
                    scheduleStartupGreetingReleaseFallback();
                    return;
                }
                releaseStartupGreetingCheck('startup-greeting-release-timeout');
            }
        }, STARTUP_GREETING_RELEASE_FALLBACK_MS);
    }

    function sendStartupGreetingReleaseRequest(reason: string) {
        const released = consumeStartupGreetingReleasedDetail();
        if (released) {
            releaseStartupGreetingCheck(released.reason || 'startup-greeting-release');
            return;
        }
        if (!hasStartupGreetingReleaseProducer()) {
            releaseStartupGreetingCheck(reason || 'startup-greeting-no-release-producer');
            return;
        }
        S._startupGreetingReleasePending = true;
        S._startupGreetingReleaseReason = reason || 'ws-open';
        scheduleStartupGreetingReleaseFallback();
    }

    function releaseStartupGreetingCheck(reason: string) {
        if (!S._startupGreetingReleasePending && !S._greetingCheckPending) {
            return;
        }
        S._startupGreetingReleasePending = false;
        S._startupGreetingReleaseReason = '';
        if (S._startupGreetingReleaseFallbackTimer) {
            clearTimeout(S._startupGreetingReleaseFallbackTimer);
            S._startupGreetingReleaseFallbackTimer = 0;
        }
        if (reason) {
            S._greetingCheckReason = reason;
        }
        _sendGreetingCheckIfReady();
    }

    // Completion releases the startup gate before the native composer is
    // restored. Wait for the actual handoff, not an arbitrary playback delay.
    function deferForAfterChat() {
        if (S._greetingCheckIsSwitch) return false;
        const chat = window.Yui15AfterChat;
        if (chat?.suppressGreeting === true || chat?.presented === true) S._greetingCheckReason = AFTER_CHAT_REASON;
        if (chat?.pending !== true || S._greetingCheckReason === AFTER_CHAT_REASON) return false;
        if (!S._greetingCheckRetryTimer) {
            S._greetingCheckRetryTimer = setTimeout(() => {
                S._greetingCheckRetryTimer = 0;
                // A long tray visit must not block session setup indefinitely
                // or introduce a second voice while the scene is still open.
                if (S._greetingCheckPending && !S._greetingCheckIsSwitch && window.Yui15AfterChat?.pending === true) {
                    S._greetingCheckReason = AFTER_CHAT_REASON;
                }
                _sendGreetingCheckIfReady();
            }, STARTUP_GREETING_RELEASE_FALLBACK_MS);
        }
        return true;
    }

    function _deferGreetingCheckForNewUserIcebreaker() {
        if (!S._greetingCheckIsSwitch && S._greetingCheckReason === AFTER_CHAT_REASON) return false;
        if (!isNewUserIcebreakerBlockingGreeting(S._greetingCheckReason)) return false;
        _scheduleGreetingCheckRetry();
        console.log('[greeting_check] deferred by active new-user icebreaker');
        return true;
    }
    function _sendGreetingCheckIfReady() {
        if (!S._greetingCheckPending || !S._modelReady) {
            if (!S._greetingCheckPending) _resetGreetingCheckRetry(true);
            return;
        }
        if (S.conversationLanguageHydrated !== true) {
            return;
        }
        if (S._startupGreetingReleasePending) {
            return;
        }
        if (deferForAfterChat()) return;
        if (_deferGreetingCheckForNewUserIcebreaker()) {
            return;
        }
        if (_isGreetingCheckBlocked()) {
            _scheduleGreetingCheckRetry();
            return;
        }
        try {
            if (S.socket && S.socket.readyState === WebSocket.OPEN) {
                // UI locale and conversation locale are independent.  Hydration
                // above resolves the durable per-character preference; only a
                // character with no explicit choice falls back to the UI locale.
                var greetingLang = getConversationLanguageForCurrentCharacter();
                var explicitGreetingLang = typeof getExplicitConversationLanguageForCurrentCharacter === 'function'
                    ? getExplicitConversationLanguageForCurrentCharacter()
                    : '';
                var greetingIsSwitch = !!S._greetingCheckIsSwitch;
                var greetingReason = S._greetingCheckReason || (greetingIsSwitch ? 'character-switch' : 'ws-open');
                var greetingMessage: Payload = {
                    action: 'greeting_check',
                    is_switch: greetingIsSwitch,
                    render_language: greetingLang,
                    reason: greetingReason
                };
                if (explicitGreetingLang) greetingMessage.language = explicitGreetingLang;
                S.socket.send(JSON.stringify(greetingMessage));
                S._greetingCheckPending = false;
                S._greetingCheckIsSwitch = false;
                S._greetingCheckReason = '';
                _resetGreetingCheckRetry(true);
                console.log('[greeting_check] sent, is_switch=' + greetingIsSwitch + ', reason=' + greetingReason);
            }
        } catch (e) {
            console.warn('[greeting_check] send failed:', e);
            _scheduleGreetingCheckRetry();
        }
    }
    function _onModelReady() {
        S._modelReady = true;
        _sendGreetingCheckIfReady();
    }
    // Live2D
    var _origOnModelLoaded: Function | null = null;
    function _hookLive2dModelLoaded() {
        if (window.live2dManager && typeof window.live2dManager.onModelLoaded === 'function') {
            if (window.live2dManager.onModelLoaded._greetingHooked) return;
            _origOnModelLoaded = window.live2dManager.onModelLoaded;
        }
        var prevCb = _origOnModelLoaded;
        var hookedFn: (() => void) & { _greetingHooked?: boolean } = function (this: unknown) {
            if (prevCb) prevCb.apply(this, arguments);
            _onModelReady();
        };
        hookedFn._greetingHooked = true;
        if (window.live2dManager) window.live2dManager.onModelLoaded = hookedFn;
    }
    // 延迟 hook：live2dManager 可能还没创建
    if (window.live2dManager) _hookLive2dModelLoaded();
    else window.addEventListener('DOMContentLoaded', function () { setTimeout(_hookLive2dModelLoaded, 500); });
    // VRM / MMD
    window.addEventListener('vrm-model-loaded', _onModelReady);
    window.addEventListener('mmd-model-loaded', _onModelReady);

    window.addEventListener('neko:new-user-icebreaker-ended', function () {
        _sendGreetingCheckIfReady();
    });

    window.addEventListener('neko:yui15-after-chat-settled', _sendGreetingCheckIfReady);

    window.addEventListener(STARTUP_GREETING_RELEASE_EVENT, function (event: CustomEvent) {
        var detail = event && event.detail ? event.detail : {};
        if (detail.released === false) {
            return;
        }
        releaseStartupGreetingCheck(detail.reason || 'startup-greeting-release');
    });

    // 从猫咪形态变回猫娘（请她回来）时，按猫咪停留时长 + tier 请求一次专属问候。
    // 与 greeting_check 对偶，但走独立 action，时长由 app-auto-goodbye 测量传入。
    // 变回不重连 WS，所以这里直接在事件触发时发；若无连接则静默放弃（普通 greeting
    // 会在下次 WS 重连时按对话 gap 兜底）。
    window.addEventListener('neko:cat-greeting-check', function (event: CustomEvent) {
        var detail = (event && event.detail && typeof event.detail === 'object') ? event.detail : {};
        if (!S.socket || S.socket.readyState !== WebSocket.OPEN) {
            return;
        }
        var durationSeconds = Number(detail.durationSeconds) || 0;
        var catMemorySummary = detail.catMemorySummary && typeof detail.catMemorySummary === 'object' &&
            !Array.isArray(detail.catMemorySummary)
            ? detail.catMemorySummary
            : null;
        if (durationSeconds < CAT_GREETING_SILENT_BELOW_SECONDS) {
            return;
        }
        var catLang = getConversationLanguageForCurrentCharacter();
        var explicitCatLang = typeof getExplicitConversationLanguageForCurrentCharacter === 'function'
            ? getExplicitConversationLanguageForCurrentCharacter()
            : '';
        try {
            var catGreetingMessage: Payload = {
                action: 'cat_greeting_check',
                cat_duration_seconds: durationSeconds,
                tier: detail.tier || '',
                was_auto: !!detail.wasAuto,
                render_language: catLang
            };
            if (explicitCatLang) catGreetingMessage.language = explicitCatLang;
            if (catMemorySummary) {
                catGreetingMessage.cat_memory_summary = catMemorySummary;
            }
            S.socket.send(JSON.stringify(catGreetingMessage));
            console.log('[cat_greeting_check] sent, duration=' + durationSeconds + 's tier=' + (detail.tier || '-') +
                ' was_auto=' + (!!detail.wasAuto));
        } catch (e) {
            console.warn('[cat_greeting_check] send failed:', e);
        }
    });

    return {
        _sendGreetingCheckIfReady, _resetGreetingCheckRetry, _markGreetingCheckPending,
        sendStartupGreetingReleaseRequest, isNewUserIcebreakerPeriodActive,
    };
}
