(function () {
    'use strict';

    var SOURCE = 'new_user_icebreaker';
    var ICEBREAKER_API_BASE = '/api/icebreaker';
    var STORAGE_KEY = 'neko.new_user_icebreaker.v1';
    var ICEBREAKER_BRIDGE_STORAGE_KEY = 'neko_new_user_icebreaker_bridge_event';
    var SCRIPT_URL = '/static/tutorial/icebreaker/icebreaker_scripts.json';
    var LOCALE_BASE_URL = '/static/tutorial/icebreaker/locales/';
    var TRIGGER_WINDOW_MS = 2 * 60 * 1000;
    var PERSISTED_END_WINDOW_MS = 15 * 60 * 1000;
    var TUTORIAL_IDLE_RETRY_MS = 500;
    var RESTORE_READ_TIMEOUT_MS = 12000;
    var MAX_INTERRUPTED_SESSION_AGE_MS = 2 * 60 * 60 * 1000;
    var CHOICE_PROMPT_REVEAL_MIN_DELAY_MS = 700;
    var CHOICE_PROMPT_REVEAL_MAX_DELAY_MS = 1400;
    var CHOICE_PROMPT_REVEAL_SPEECH_RATIO = 0.18;
    var TTS_REQUEST_MAX_WAIT_MS = 12000;
    var assistantLoading = window.NekoIcebreakerAssistantLoading;
    var freeTextRuntime = window.NekoIcebreakerFreeTextRuntime;
    var FREE_TEXT_TOPIC_ON_TOPIC = freeTextRuntime && freeTextRuntime.TOPIC_ON_TOPIC || 'on_topic';
    var FREE_TEXT_TOPIC_SOFT_DERAIL = freeTextRuntime && freeTextRuntime.TOPIC_SOFT_DERAIL || 'soft_derail';
    var FREE_TEXT_TOPIC_HARD_EXIT = freeTextRuntime && freeTextRuntime.TOPIC_HARD_EXIT || 'hard_exit';
    var activeSession = null;
    // One local scene spans the questions, replies and the pauses between them.
    // Its signal never enters the stored session or any chat/IPC payload.
    var seatScene = null;
    var seatRevision = 0;
    // Reuse the saved owner id to distinguish the game from the former naming prompt.
    var CANDY_SESSION_PREFIX = 'icebreaker-day1-candy-';
    // Carry a forced preview through a managed page rebuild in the existing
    // owner id. A restored ordinary game remains eligible for conversation.
    var CANDY_PREVIEW_SUFFIX = '-preview';
    var confirmedCandyEnds = new WeakSet();
    // Only a freshly started day one owns a seat reaction. Never persist or
    // broadcast this state: restoring a prompt must not replay a performance.
    var seatReactions = new WeakMap();
    var firstSeatPrompts = new WeakSet();
    var pendingStartDay = '';
    var pendingGuideEndStateDay = '';
    var pendingGuideEndState = null;
    var day1TrayWait = null;
    var pendingGuideEndStartPromise = null;
    var restoreSessionPromise = null;
    var scriptPromise = null;
    var localePromises = Object.create(null);
    var icebreakerSortKeySeq = 0;
    var icebreakerBridgeTimestampSeq = 0;
    var contextAppendPromise = Promise.resolve();
    var freeTextState = freeTextRuntime && typeof freeTextRuntime.createRuntimeStateStore === 'function'
        ? freeTextRuntime.createRuntimeStateStore()
        : null;

    function safeJsonParse(raw, fallback) {
        if (!raw) return fallback;
        try {
            return JSON.parse(raw);
        } catch (_) {
            return fallback;
        }
    }

    function readStore() {
        try {
            return safeJsonParse(window.localStorage.getItem(STORAGE_KEY), { version: 1, days: {} });
        } catch (_) {
            return { version: 1, days: {} };
        }
    }

    function writeStore(store) {
        try {
            window.localStorage.setItem(STORAGE_KEY, JSON.stringify(store || { version: 1, days: {} }));
        } catch (_) {}
    }

    function markDay(day, patch) {
        var key = String(day || '');
        if (!key) return;
        var store = readStore();
        if (!store || typeof store !== 'object') store = { version: 1, days: {} };
        if (!store.days || typeof store.days !== 'object') store.days = {};
        var previous = store.days[key];
        store.days[key] = Object.assign({}, previous || {}, patch || {});
        if (!store.days[key].pendingNodeId) delete store.days[key].pendingSeatMessageId;
        if (previous && patch?.sessionId && previous.sessionId !== patch.sessionId) {
            delete store.days[key].seatSkipped;
            delete store.days[key].seatInterrupted;
        }
        writeStore(store);
    }

    function isDayCompleted(day) {
        var store = readStore();
        var entry = store && store.days ? store.days[String(day || '')] : null;
        return !!(entry && entry.completed);
    }

    function isPeriodActive() {
        return !!(activeSession || pendingStartDay || pendingGuideEndStateDay || restoreSessionPromise);
    }

    function fetchJson(url) {
        return fetch(url, { credentials: 'same-origin', cache: 'no-store' }).then(function (response) {
            if (!response.ok) throw new Error('HTTP ' + response.status);
            return response.json();
        });
    }

    function waitForRestoreRead(promise, fallback, label) {
        return new Promise(function (resolve) {
            var settled = false;
            var timeoutId = window.setTimeout(function () {
                if (settled) return;
                settled = true;
                console.warn('[NewUserIcebreaker] restore read timed out:', label);
                resolve(fallback);
            }, RESTORE_READ_TIMEOUT_MS);
            Promise.resolve(promise).then(function (value) {
                if (settled) return;
                settled = true;
                window.clearTimeout(timeoutId);
                resolve(value);
            }, function (error) {
                if (settled) return;
                settled = true;
                window.clearTimeout(timeoutId);
                console.warn('[NewUserIcebreaker] restore read failed:', label, error);
                resolve(fallback);
            });
        });
    }

    function getPageConfigUrl() {
        var characterName = resolveCharacterName();
        var suffix = characterName ? ('?lanlan_name=' + encodeURIComponent(characterName)) : '';
        return '/api/config/page_config' + suffix;
    }

    function getLocalMutationHeaders() {
        var headers = { 'Content-Type': 'application/json' };
        var security = window.nekoLocalMutationSecurity;
        if (security && typeof security.getMutationHeaders === 'function') {
            return Promise.resolve(security.getMutationHeaders()).then(function (mutationHeaders) {
                return Object.assign(headers, mutationHeaders || {});
            }).catch(function () {
                return headers;
            });
        }
        return fetch(getPageConfigUrl(), {
            credentials: 'same-origin',
            cache: 'no-store'
        }).then(function (response) {
            if (!response.ok) return headers;
            return response.json();
        }).then(function (config) {
            if (config && typeof config.autostart_csrf_token === 'string' && config.autostart_csrf_token) {
                headers['X-CSRF-Token'] = config.autostart_csrf_token;
            }
            return headers;
        }).catch(function () {
            return headers;
        });
    }

    function refreshLocalMutationHeaders() {
        var security = window.nekoLocalMutationSecurity;
        if (security && typeof security.refreshToken === 'function') {
            return Promise.resolve(security.refreshToken()).then(function () {
                return getLocalMutationHeaders();
            }).catch(function () {
                return getLocalMutationHeaders();
            });
        }
        return getLocalMutationHeaders();
    }

    function postIcebreakerRoute(path, session, extraBody) {
        if (!session || !session.sessionId) return Promise.resolve(false);
        var body = Object.assign({
            lanlan_name: resolveSessionCharacterName(session),
            session_id: String(session.sessionId || '')
        }, conversationLanguagePayload(session), session.storyFields, extraBody || {});

        let sentAt;
        function parseRouteResponse(response) {
            if (!response.ok) throw new Error('HTTP ' + response.status);
            return response.json().then(function (data) {
                if (session.storyFields && path === '/route/start') {
                    const state = data?.state;
                    const accepted = data?.ok === true && !data.skipped && state?.icebreaker_active === true &&
                        state.session_id === session.sessionId && state.lanlan_name === session.lanlanName;
                    if (accepted && Number.isSafeInteger(data.remaining_ms)) {
                        session.storyDeadline = sentAt + data.remaining_ms;
                    }
                    return accepted;
                }
                if (session.storyFields && path === '/route/end') {
                    return data?.ok === true && !data.skipped && data.state?.icebreaker_active === false;
                }
                // Reconciliation may release a stale route without a successful
                // end receipt. Only a real acknowledgement can offer new chat.
                if (path === '/route/end' && data?.ok === true && !data.skipped &&
                    data.state?.icebreaker_active !== true && session.dayConfig?.nodes[session.nodeId]?.clip === 1604) {
                    confirmedCandyEnds.add(session);
                }
                return !!(data && data.ok);
            });
        }

        return getLocalMutationHeaders().then(function (headers) {
            sentAt = Date.now();
            return fetch(ICEBREAKER_API_BASE + path, {
                method: 'POST',
                headers: headers,
                credentials: 'same-origin',
                ...(session.storyFields && path === '/route/end' ? {keepalive:true} : {}),
                body: JSON.stringify(body)
            }).then(parseRouteResponse);
        }).catch(function (error) {
            console.warn('[NewUserIcebreaker] route lifecycle request failed:', path, error);
            return false;
        });
    }

    function startIcebreakerRoute(session) {
        return postIcebreakerRoute('/route/start', session, {
            source: SOURCE
        });
    }

    function clearPendingStartDay(dayKey) {
        if (pendingStartDay === dayKey) {
            pendingStartDay = '';
        }
    }

    function clearPendingGuideEndStateDay(dayKey) {
        if (pendingGuideEndStateDay === dayKey) {
            pendingGuideEndStateDay = '';
        }
        if (pendingGuideEndState && String(pendingGuideEndState.day || '') === dayKey) {
            pendingGuideEndState = null;
            day1TrayWait?.framing?.abort();
            day1TrayWait = null;
        }
    }

    function markPendingStartFromEndState(endState) {
        var dayKey = String(endState && endState.day || '');
        if (dayKey) {
            // Only the live home guide owns this exact object. Persisted end
            // states and manually replayed tutorials never receive extra time.
            if (pendingGuideEndState !== endState) {
                day1TrayWait?.framing?.abort();
                day1TrayWait = null;
                if (dayKey === '1' && endState === window.avatarFloatingGuideEndState
                    && (endState.source === 'auto' || endState.source === 'manual_reset')
                    && endState.endedAt > 0) {
                    day1TrayWait = {
                        endState: endState,
                        character: resolveCharacterName(),
                        switchAttempt: window.appState?._switchAttemptCounter || 0,
                        pausedMs: 0
                    };
                }
            }
            pendingGuideEndStateDay = dayKey;
            pendingGuideEndState = endState;
        }
        return dayKey;
    }

    function invalidateTrayWait() {
        if (day1TrayWait) {
            day1TrayWait.cancelled = true;
            day1TrayWait.framing?.abort();
        }
    }

    function canResumeTrayWait(wait) {
        if (!wait || wait !== day1TrayWait || wait.cancelled || wait.endState !== pendingGuideEndState
            || wait.endState !== window.avatarFloatingGuideEndState || !wait.character
            || wait.character !== resolveCharacterName() || activeSession) return false;
        var state = window.appState || {};
        var since = wait.endState.endedAt;
        if (Date.now() > getEndStateTriggerDeadline(wait.endState) || state.isSwitchingCatgirl
            || (state._switchAttemptCounter || 0) !== wait.switchAttempt
            || state.isRecording || window.lastUserInputTime >= since || state.userRecentSpeechTime >= since
            || state.pendingTextTurnSubmitAt >= since) return false;
        var day = readStore()?.days?.['1'];
        return !day?.started && !day?.completed;
    }

    function dispatchIcebreakerEnded(reason) {
        try {
            window.dispatchEvent(new CustomEvent('neko:new-user-icebreaker-ended', {
                detail: { reason: reason || 'complete' }
            }));
        } catch (_) {}
    }

    // The pet alone can claim this handoff. Never put guesses, drafts or the
    // user's hiding action in this event or on the cross-window bridge.
    function offerCandyChat(session, branch) {
        if (!confirmedCandyEnds.delete(session) || session.sessionId.endsWith(CANDY_PREVIEW_SUFFIX) ||
            activeSession || seatUnavailable() || session.lanlanName !== resolveCharacterName()) return false;
        try {
            const event = new CustomEvent('neko:yui15-candy-chat', {
                cancelable: true,
                detail: { branch, sessionId: session.sessionId, lanlanName: session.lanlanName }
            });
            window.dispatchEvent(event);
            return event.defaultPrevented;
        } catch (_) { return false; }
    }

    function dispatchIcebreakerGalgameHandoff(session, message) {
        if (!session || !message || !message.id) return;
        var detail = {
            sessionId: String(session.sessionId || ''),
            messageId: String(message.id),
            lanlanName: resolveSessionCharacterName(session)
        };
        try {
            window.dispatchEvent(new CustomEvent('neko:icebreaker-galgame-handoff', {
                detail: detail
            }));
        } catch (_) {}
        broadcastIcebreaker(null, {
            action: 'icebreaker_galgame_handoff',
            detail: detail,
            lanlan_name: detail.lanlanName
        });
    }

    function endIcebreakerRoute(session, reason) {
        if (!session || session.routeEnded) return Promise.resolve(false);
        session.routeEnded = true;
        // Keep a successful reveal on screen until its receipt. Cancellation
        // and ordinary off-topic exits still retire the scene immediately.
        if (!seatScene?.returning) endSeatScene(session);
        clearFreeTextRuntimeStateForSession(session);
        return postIcebreakerRoute('/route/end', session, {
            reason: reason || 'icebreaker_complete',
            postgameProactive: { enabled: false }
        }).then(function (ended) {
            if (!ended) session.routeEnded = false;
            return ended;
        });
    }

    function reconcileIcebreakerRouteEnd(session, reason, canRetry) {
        return loadIcebreakerRouteStateForRestore(resolveSessionCharacterName(session)).then(function (result) {
            var state = result && result.state;
            var stillActive = !!(
                result
                && result.loaded
                && state
                && state.icebreaker_active === true
                && String(state.session_id || '') === String(session.sessionId || '')
            );
            if (result && result.loaded && state && state.icebreaker_active !== true) return true;
            if (!result?.loaded && canRetry && activeSession === session && seatScene?.session === session && seatScene.returning) {
                // Release the UI now. One delayed cleanup uses only the original
                // route identity, so a late success cannot hand off or end a successor.
                var owner = { sessionId: session.sessionId, lanlanName: session.lanlanName };
                window.setTimeout(function () {
                    void postIcebreakerRoute('/route/end', owner, {
                        reason: 'icebreaker_seat_interrupted', postgameProactive: { enabled: false }
                    });
                }, 1500);
            }
            if (!stillActive || !canRetry) return false;
            return endIcebreakerRoute(session, reason).then(function (ended) {
                return ended || reconcileIcebreakerRouteEnd(session, reason, false);
            });
        });
    }

    function endIcebreakerRouteForCompletion(session, reason) {
        // Skip/interrupt may race the outstanding end. Retire the scene
        // immediately without issuing another request for the same owner.
        if (session.routeEnded && seatScene?.session === session) {
            endSeatScene(session);
            return Promise.resolve(false);
        }
        return endIcebreakerRoute(session, reason).then(function (ended) {
            return ended || reconcileIcebreakerRouteEnd(session, reason, true);
        });
    }

    function endIcebreakerRouteOnPageExit(reason) {
        seatRevision++;
        var session = activeSession;
        if (!session || !session.sessionId) return;
        // A posted end may still be awaiting acknowledgement. Revoke this
        // renderer's waiting prompt even if no second end request is needed.
        if (session.dayConfig?.nodes[session.nodeId]?.clip) {
            // A rebuild can resume an open question, never one the player
            // already left while its reply or character switch was pending.
            if (session.seatReleaseDecided) recordSeatExit(session, false);
            deactivateInactiveIcebreakerSession(session);
        } else if (!session.routeEnded) {
            clearChoicePrompt();
            clearFreeTextRuntimeStateForSession(session);
        }
        if (session.routeEnded) return;
        session.routeEnded = true;
        var body = Object.assign({
            lanlan_name: resolveSessionCharacterName(session),
            session_id: String(session.sessionId || ''),
            reason: reason || 'icebreaker_page_exit',
            postgameProactive: { enabled: false }
        }, conversationLanguagePayload(session), session.storyFields);
        try {
            var security = window.nekoLocalMutationSecurity;
            if (security && typeof security.peekCachedToken === 'function') {
                var token = security.peekCachedToken();
                if (token) {
                    body._csrf_token = token;
                }
            }
        } catch (_) {}
        var rawBody = JSON.stringify(body);
        try {
            if (navigator.sendBeacon && typeof Blob === 'function') {
                if (navigator.sendBeacon(
                    ICEBREAKER_API_BASE + '/route/end',
                    new Blob([rawBody], { type: 'application/json' })
                )) {
                    return;
                }
            }
        } catch (error) {
            console.warn('[NewUserIcebreaker] route lifecycle beacon failed:', error);
        }
        try {
            fetch(ICEBREAKER_API_BASE + '/route/end', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'same-origin',
                keepalive: true,
                body: rawBody
            }).catch(function (error) {
                console.warn('[NewUserIcebreaker] route lifecycle keepalive failed:', error);
            });
        } catch (error) {
            console.warn('[NewUserIcebreaker] route lifecycle keepalive threw:', error);
        }
    }

    function loadScripts() {
        if (!scriptPromise) {
            scriptPromise = fetchJson(SCRIPT_URL);
        }
        return scriptPromise;
    }

    function loadScriptsForRestore() {
        return waitForRestoreRead(fetchJson(SCRIPT_URL), null, 'scripts');
    }

    function normalizeLocale(locale) {
        var value = String(locale || '').trim();
        if (!value) return 'zh-CN';
        var lower = value.toLowerCase();
        if (lower === 'zh' || lower === 'zh-cn' || lower === 'zh-hans') return 'zh-CN';
        if (lower === 'zh-tw' || lower === 'zh-hk' || lower === 'zh-hant') return 'zh-TW';
        if (lower.indexOf('ja') === 0) return 'ja';
        if (lower.indexOf('ko') === 0) return 'ko';
        if (lower.indexOf('ru') === 0) return 'ru';
        if (lower.indexOf('es') === 0) return 'es';
        if (lower.indexOf('pt') === 0) return 'pt';
        if (lower.indexOf('en') === 0) return 'en';
        return value;
    }

    function currentLocale() {
        try {
            if (window.i18next && window.i18next.language) {
                return normalizeLocale(window.i18next.language);
            }
        } catch (_) {}
        try {
            var stored = window.localStorage.getItem('i18nextLng');
            if (stored) return normalizeLocale(stored);
        } catch (_) {}
        try {
            if (window.navigator && window.navigator.language) {
                return normalizeLocale(window.navigator.language);
            }
        } catch (_) {}
        return 'zh-CN';
    }

    function explicitConversationLocale(session) {
        try {
            if (typeof window.getExplicitConversationLanguagePreference === 'function') {
                var preferred = window.getExplicitConversationLanguagePreference(resolveSessionCharacterName(session));
                return preferred ? normalizeLocale(preferred) : '';
            }
        } catch (_) {}
        return '';
    }

    function conversationLanguagePayload(session) {
        var payload = {};
        var explicitLanguage = explicitConversationLocale(session);
        var renderLanguage = (!session?.routeEnded && seatScripts.get(session)?.lang) || currentLocale();
        if (explicitLanguage) payload.i18n_language = explicitLanguage;
        if (renderLanguage) payload.render_language = renderLanguage;
        return payload;
    }

    function loadLocale(locale) {
        var normalized = normalizeLocale(locale);
        if (!localePromises[normalized]) {
            localePromises[normalized] = fetchJson(LOCALE_BASE_URL + encodeURIComponent(normalized) + '.json')
                .catch(function () {
                    if (normalized === 'zh-CN') return {};
                    return loadLocale('zh-CN');
                });
        }
        return localePromises[normalized];
    }

    function loadLocaleForRestore(locale) {
        var normalized = normalizeLocale(locale);
        var localePromise = fetchJson(LOCALE_BASE_URL + encodeURIComponent(normalized) + '.json')
            .catch(function (error) {
                if (normalized === 'zh-CN') throw error;
                return fetchJson(LOCALE_BASE_URL + 'zh-CN.json');
            });
        return waitForRestoreRead(localePromise, null, 'locale');
    }

    function getText(localeData, key) {
        if (!key) return '';
        return String((localeData && localeData[key]) || '');
    }

    function estimateSpeechDurationMs(text) {
        var value = String(text || '');
        if (!value) return 0;
        return Math.min(9000, Math.max(1400, value.length * 120));
    }

    // 选项揭示延迟：让选项按钮在 assistant 台词上屏、开始播放之后再露出，避免选项与
    // 台词同时蹦出。注意这只是「视觉」延迟——choicePrompt 仍会立刻下发给 chat host 完成
    // 输入路由绑定（host 据此把间隙内的自由文本判为 icebreaker free-text 而非普通聊天），
    // 真正延后的只是按钮的可见性（host 按 revealDelayMs 计时露出）。延迟若改回「扣住
    // choicePrompt 不下发」会重新打开间隙内输入落到普通聊天的窗口。
    function computeChoicePromptRevealDelay(text) {
        var speechDuration = estimateSpeechDurationMs(text);
        return Math.min(
            CHOICE_PROMPT_REVEAL_MAX_DELAY_MS,
            Math.max(CHOICE_PROMPT_REVEAL_MIN_DELAY_MS, speechDuration * CHOICE_PROMPT_REVEAL_SPEECH_RATIO)
        );
    }

    function resolveCharacterName() {
        try {
            return (window.appState && window.appState.lanlan_name)
                || (window.lanlan_config && window.lanlan_config.lanlan_name)
                || window._currentCatgirl
                || window.currentCatgirl
                || '';
        } catch (_) {
            return '';
        }
    }

    function resolveSessionCharacterName(session) {
        return String((session && session.lanlanName) || resolveCharacterName() || '');
    }

    function isManagedDesktopReload() {
        try {
            return window.__NEKO_MULTI_WINDOW__ === true
                && window.__NEKO_MANAGED_WINDOW_REBUILD__ === true;
        } catch (_) {
            return false;
        }
    }

    function resolveAuthor() {
        return resolveCharacterName() || 'N.E.K.O';
    }

    function loadIcebreakerRouteStateForRestore(characterName) {
        var suffix = characterName ? ('?lanlan_name=' + encodeURIComponent(characterName)) : '';
        var statePromise = fetchJson(ICEBREAKER_API_BASE + '/route/state' + suffix).then(function (data) {
            return {
                loaded: !!(data && data.ok === true),
                state: data && data.ok === true && data.state && typeof data.state === 'object'
                    ? data.state
                    : null
            };
        });
        return waitForRestoreRead(statePromise, { loaded: false, state: null }, 'route state');
    }

    function startIcebreakerRouteForRestore(session) {
        return startIcebreakerRoute(session).then(function (started) {
            if (started) return true;
            return loadIcebreakerRouteStateForRestore(resolveSessionCharacterName(session)).then(function (result) {
                var state = result && result.state;
                return !!(
                    result
                    && result.loaded
                    && state
                    && state.icebreaker_active === true
                    && String(state.session_id || '') === String(session.sessionId || '')
                );
            });
        });
    }

    function waitForPageConfigForRestore() {
        var ready = window.pageConfigReady;
        if (!ready || typeof ready.then !== 'function') return Promise.resolve(true);
        return waitForRestoreRead(
            Promise.resolve(ready).then(function () { return true; }),
            false,
            'page config'
        );
    }

    function waitForStorageStartupDecisionForRestore() {
        var storageLocation = window.appStorageLocation;
        if (!storageLocation || typeof storageLocation.waitUntilMainUiAllowed !== 'function') {
            return Promise.resolve(true);
        }
        return Promise.resolve(storageLocation.waitUntilMainUiAllowed()).then(function (decision) {
            return !decision || decision.canContinue !== false;
        }).catch(function (error) {
            console.warn('[NewUserIcebreaker] storage startup wait failed:', error);
            return false;
        });
    }

    function findRestorableDaySnapshot(routeState, scripts, characterName) {
        var store = readStore();
        var days = store && store.days && typeof store.days === 'object' ? store.days : {};
        var state = routeState && typeof routeState === 'object' ? routeState : {};
        var routeActive = state.icebreaker_active === true;
        var routeSessionId = String(state.session_id || '');
        var currentCharacterName = String(characterName || '');
        var best = null;

        if (!currentCharacterName) return null;

        Object.keys(days).forEach(function (day) {
            var entry = days[day];
            var dayConfig = scripts && scripts.days ? scripts.days[day] : null;
            var nodeId = String((entry && entry.nodeId) || '');
            if (day === '1' && scripts?.firstSeat?.nodes[nodeId]?.clip) dayConfig = scripts.firstSeat;
            var entryCharacterName = String((entry && entry.lanlanName) || '');
            var updatedAt = Number((entry && entry.updatedAt) || 0);
            if (!entry || entry.started !== true || entry.completed === true || entry.seatSkipped === true
                || entry.seatInterrupted === true) return;
            if (!dayConfig || !dayConfig.nodes || !dayConfig.nodes[nodeId]) return;
            if (entryCharacterName && entryCharacterName !== currentCharacterName) return;
            var matchesActiveRoute = routeActive
                && !!routeSessionId
                && String(entry.sessionId || '') === routeSessionId;
            if (!entryCharacterName && !matchesActiveRoute) return;
            if (routeActive && !matchesActiveRoute) return;
            if (!matchesActiveRoute && (
                !Number.isFinite(updatedAt)
                || updatedAt <= 0
                || Date.now() - updatedAt > MAX_INTERRUPTED_SESSION_AGE_MS
            )) return;
            var candidate = {
                day: day,
                dayConfig: dayConfig,
                entry: entry,
                nodeId: nodeId,
                matchesActiveRoute: matchesActiveRoute
            };
            if (
                !best
                || (candidate.matchesActiveRoute && !best.matchesActiveRoute)
                || (
                    candidate.matchesActiveRoute === best.matchesActiveRoute
                    && Number(entry.updatedAt || 0) > Number(best.entry.updatedAt || 0)
                )
            ) {
                best = candidate;
            }
        });
        return best;
    }

    function hasIncompleteStoredSession(characterName) {
        var store = readStore();
        var days = store && store.days && typeof store.days === 'object' ? store.days : {};
        var expectedCharacterName = String(characterName || '');
        return Object.keys(days).some(function (day) {
            var entry = days[day];
            return !!(
                entry
                && entry.started === true
                && entry.completed !== true
                && entry.seatSkipped !== true && entry.seatInterrupted !== true
                && entry.sessionId
                && entry.nodeId
                && (!expectedCharacterName || !entry.lanlanName || String(entry.lanlanName) === expectedCharacterName)
            );
        });
    }

    function makeIcebreakerSessionId(day, config) {
        var prefix = day === '1' && config?.root === 'seat-1601'
            ? CANDY_SESSION_PREFIX : 'icebreaker-day' + String(day || '') + '-';
        return prefix + Date.now() + '-' + Math.random().toString(36).slice(2, 8);
    }

    function discardUnrestorableRoute(routeState, reason) {
        var state = routeState && typeof routeState === 'object' ? routeState : {};
        var characterName = String(state.lanlan_name || resolveCharacterName() || '');
        // An active route without a matching local snapshot may belong to a newer
        // renderer. Its ownership cannot be proven here, so do not clear or end it.
        if (state.icebreaker_active === true) return Promise.resolve(false);
        broadcastIcebreakerClearChoicePromptSource(SOURCE, reason || 'icebreaker_restore_unavailable', characterName);
        return Promise.resolve(false);
    }

    function restoreInterruptedSession(startupBarrier) {
        if (!isManagedDesktopReload()) return Promise.resolve(false);
        if (activeSession) return Promise.resolve(true);
        if (restoreSessionPromise) return restoreSessionPromise;
        var revision = seatRevision;
        var restoringSession;
        var restoreLocale;
        restoreSessionPromise = Promise.resolve(startupBarrier).then(function (barrierReady) {
            if (barrierReady === false || activeSession) return false;
            return waitForStorageStartupDecisionForRestore();
        }).then(function (canContinue) {
            if (!canContinue || activeSession) return null;
            return waitForPageConfigForRestore().then(function (configReady) {
                if (!configReady || activeSession) return null;
                var configuredCharacterName = resolveCharacterName();
                if (!configuredCharacterName || !hasIncompleteStoredSession(configuredCharacterName)) return null;
                restoreLocale = currentLocale();
                return Promise.all([
                    loadIcebreakerRouteStateForRestore(configuredCharacterName),
                    loadScriptsForRestore(),
                    loadLocaleForRestore(restoreLocale),
                    Promise.resolve(configuredCharacterName)
                ]);
            });
        }).then(async function (results) {
            if (!results) return !!activeSession;
            var routeResult = results[0];
            var scripts = results[1];
            var localeData = results[2];
            if (!routeResult.loaded || !scripts || !localeData) return false;
            var configuredCharacterName = String(results[3] || '');
            if (!configuredCharacterName || resolveCharacterName() !== configuredCharacterName) return false;
            var restoreCharacterName = configuredCharacterName;
            var snapshot = findRestorableDaySnapshot(routeResult.state, scripts, restoreCharacterName);
            if (!snapshot) {
                return discardUnrestorableRoute(routeResult.state, 'icebreaker_restore_unavailable');
            }

            var characterName = String(
                restoreCharacterName
                || snapshot.entry.lanlanName
                || ''
            );
            if (!characterName) {
                return discardUnrestorableRoute(routeResult.state, 'icebreaker_restore_missing_lanlan');
            }
            if (snapshot.dayConfig === scripts.firstSeat &&
                !String(snapshot.entry.sessionId).startsWith(CANDY_SESSION_PREFIX)) {
                // The old seat label was local. Never restore it as a hiding
                // place or touch a different session's prompt or chat history.
                var old = { sessionId: snapshot.entry.sessionId, lanlanName: characterName };
                clearChoicePrompt(old);
                if (snapshot.matchesActiveRoute) await endIcebreakerRoute(old, 'icebreaker_scene_retired');
                return false;
            }
            if (!buildPromptOptions(snapshot.dayConfig.nodes[snapshot.nodeId], localeData).length) {
                return discardUnrestorableRoute(routeResult.state, 'icebreaker_restore_missing_locale');
            }

            // 恢复时换一个 session id 并重新激活 route。浏览器普通 reload 的旧页面可能
            // 还有迟到的 /route/end；新 id 能让后端把它判为 stale，避免刚恢复就被旧请求关掉。
            var session = {
                day: snapshot.day,
                dayConfig: snapshot.dayConfig,
                localeData: localeData,
                nodeId: snapshot.nodeId,
                lanlanName: characterName,
                sessionId: makeIcebreakerSessionId(snapshot.day, snapshot.dayConfig)
            };
            if (snapshot.dayConfig === scripts.firstSeat && String(snapshot.entry.sessionId).endsWith(CANDY_PREVIEW_SUFFIX)) {
                session.sessionId += CANDY_PREVIEW_SUFFIX;
            }
            if (snapshot.dayConfig.nodes[snapshot.nodeId].clip) {
                // A desktop rebuild can resume after today's lesson has
                // already completed, so no scheduler will load the handoff.
                const [prepared] = await Promise.all([
                    prepareSeat(restoreLocale),
                    snapshot.dayConfig === scripts.firstSeat && !session.sessionId.endsWith(CANDY_PREVIEW_SUFFIX)
                        ? Promise.resolve().then(() => window.NekoYui15?.prepareAfterChat?.()).catch(() => {})
                        : null
                ]);
                if (!prepared) return false;
                seatScripts.set(session, prepared);
            }
            if (activeSession || characterName !== resolveCharacterName()) return false;
            return startIcebreakerRouteForRestore(session).then(function (started) {
                if (!started) return false;
                restoringSession = session;
                if (!activateSession(session, revision)) {
                    return endIcebreakerRoute(session, 'icebreaker_start_cancelled').then(function () { return false; });
                }
                broadcastIcebreakerClearChoicePromptSource(SOURCE, 'icebreaker_session_restore', characterName);
                clearPendingGuideEndStateDay(String(session.day || ''));
                // A rebuild can race either the reaction or the context receipt.
                // Retry an unacknowledged line with its original identity.
                var pendingSeatLine = snapshot.dayConfig === scripts.firstSeat &&
                    session.dayConfig.nodes[session.nodeId].clip === 1604 &&
                    snapshot.entry.pendingNodeId === session.nodeId;
                if (pendingSeatLine) {
                    const saved = snapshot.entry.pendingSeatMessageId;
                    session.hidingLineId = typeof saved === 'string' && /^icebreaker-assistant-\d{1,16}-[a-z0-9]{6}$/.test(saved)
                        ? saved : makeMessageId('icebreaker-assistant');
                }
                markDay(session.day, {
                    started: true,
                    completed: false,
                    lanlanName: session.lanlanName,
                    sessionId: session.sessionId,
                    nodeId: session.nodeId,
                    pendingNodeId: pendingSeatLine ? session.nodeId : '',
                    pendingSeatMessageId: session.hidingLineId,
                    updatedAt: Date.now()
                });
                var presentationPromise = pendingSeatLine
                    ? deliverNode(session.nodeId)
                    : setChoicePrompt(session.dayConfig.nodes[session.nodeId], session.localeData, 0);
                return presentationPromise.then(function (presented) {
                    if (activeSession !== session) return false;
                    if (presented) return true;
                    clearChoicePrompt();
                    if (activeSession === session) activeSession = null;
                    return endIcebreakerRoute(session, 'icebreaker_restore_presentation_failed').then(function () {
                        return false;
                    });
                });
            });
        }).catch(function (error) {
            if (restoringSession && seatScene?.session === restoringSession) interruptSeat();
            console.warn('[NewUserIcebreaker] session restore failed:', error);
            return false;
        }).then(function (restored) {
            restoreSessionPromise = null;
            return restored;
        });
        return restoreSessionPromise;
    }

    function makeIcebreakerApiError(reason, payload) {
        var normalizedReason = String(reason || 'icebreaker_api_error');
        var error = new Error(normalizedReason);
        error.reason = normalizedReason;
        error.payload = payload || null;
        return error;
    }

    function isIcebreakerRouteInactiveError(error) {
        var reason = String((error && error.reason) || (error && error.message) || '');
        return reason === 'route_not_active'
            || reason === 'stale_session'
            || reason === 'session_id_mismatch'
            || reason === 'missing_session_id';
    }

    function deactivateInactiveIcebreakerSession(session) {
        if (!session || activeSession !== session) return;
        endSeatScene(session);
        session.choiceInFlight = false;
        session.freeTextInFlight = false;
        clearChoicePrompt();
        clearFreeTextRuntimeStateForSession(session);
        activeSession = null;
    }

    function resolveAssistantAvatarUrl() {
        try {
            if (window.appChatAvatar && typeof window.appChatAvatar.getCurrentAvatarDataUrl === 'function') {
                return window.appChatAvatar.getCurrentAvatarDataUrl() || '';
            }
        } catch (_) {}
        return '';
    }

    function waitForChatHost(timeoutMs) {
        var deadline = Date.now() + (Number.isFinite(timeoutMs) ? timeoutMs : 4000);
        return new Promise(function (resolve, reject) {
            function tick() {
                var host = window.reactChatWindowHost;
                if (host && typeof host.appendMessage === 'function') {
                    resolve(host);
                    return;
                }
                if (Date.now() >= deadline) {
                    reject(new Error('react_chat_host_unavailable'));
                    return;
                }
                window.setTimeout(tick, 80);
            }
            tick();
        });
    }

    function makeMessageId(prefix) {
        // Fractions such as 0.5 have a single base-36 digit. Keep the
        // suffix stable so the speech handover can identify this request.
        return prefix + '-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8).padEnd(6, '0');
    }

    function nextIcebreakerSortKey() {
        icebreakerSortKeySeq = Math.max(icebreakerSortKeySeq + 1, Date.now());
        return icebreakerSortKeySeq;
    }

    function nextIcebreakerBridgeTimestamp() {
        icebreakerBridgeTimestampSeq = Math.max(icebreakerBridgeTimestampSeq + 1, Date.now());
        return icebreakerBridgeTimestampSeq;
    }

    function getBroadcastChannel() {
        try {
            var interpage = window.NekoInterpage || window.nekoInterpage || window.appInterpage;
            var channel = interpage && interpage.nekoBroadcastChannel;
            return channel && typeof channel.postMessage === 'function' ? channel : null;
        } catch (_) {
            return null;
        }
    }

    function shouldRenderIcebreakerOnLocalChatHost() {
        try {
            var path = String((window.location && window.location.pathname) || '');
            if (window.__NEKO_MULTI_WINDOW__ === true && !/^\/chat(?:\/|$)/.test(path)) {
                return false;
            }
        } catch (_) {}
        return true;
    }

    function broadcastIcebreaker(action, payload) {
        var message = Object.assign({
            action: action,
            lanlan_name: resolveSessionCharacterName(activeSession),
            timestamp: nextIcebreakerBridgeTimestamp()
        }, payload || {});
        var channel = getBroadcastChannel();
        if (channel) {
            try {
                channel.postMessage(message);
            } catch (error) {
                console.warn('[NewUserIcebreaker] broadcast failed:', action, error);
            }
        }
        // A re-opened pair can contain the interpreter's answer to typed
        // text. Keep transient scenes off disk, even for a single event tick.
        if (!message.message?.icebreaker?.seatLocal && !message.prompt?.story &&
            !message.sessionId?.startsWith('icebreaker-yui15-')) {
            try {
                window.localStorage.setItem(ICEBREAKER_BRIDGE_STORAGE_KEY, JSON.stringify(message));
                window.setTimeout(function () {
                    try {
                        window.localStorage.removeItem(ICEBREAKER_BRIDGE_STORAGE_KEY);
                    } catch (_) {}
                }, 0);
            } catch (error) {
                console.warn('[NewUserIcebreaker] storage bridge failed:', action, error);
            }
        }
        try {
            var electronBridge = window.nekoElectronIcebreakerBridge;
            if (electronBridge && typeof electronBridge.send === 'function') {
                electronBridge.send(message);
            }
        } catch (error) {
            console.warn('[NewUserIcebreaker] Electron bridge failed:', action, error);
        }
    }

    function broadcastIcebreakerAppendMessage(message) {
        broadcastIcebreaker(null, {
            action: 'icebreaker_append_chat_message',
            message: message
        });
    }

    function broadcastIcebreakerChoicePrompt(prompt) {
        broadcastIcebreaker(null, {
            action: 'icebreaker_set_choice_prompt',
            prompt: prompt
        });
    }

    function broadcastIcebreakerClearChoicePrompt(sessionId, retryRequestId) {
        broadcastIcebreaker(null, {
            action: 'icebreaker_clear_choice_prompt',
            sessionId: sessionId,
            ...(retryRequestId ? {retryRequestId} : {})
        });
    }

    function broadcastIcebreakerClearChoicePromptSource(source, reason, characterName) {
        broadcastIcebreaker(null, {
            action: 'icebreaker_clear_choice_prompt_source',
            source: source || SOURCE,
            reason: reason || 'icebreaker_source_reset',
            lanlan_name: String(characterName || resolveSessionCharacterName(activeSession))
        });
    }

    function appendLlmContext(role, text, meta) {
        // The hiding action stays in the UI. The selected final line tells
        // the story in context. Only a released ordinary turn sends the text.
        if (meta?.seatLocal) return Promise.resolve(true);
        var cleanRole = String(role || '').trim();
        var cleanText = String(text || '').trim();
        if ((cleanRole !== 'assistant' && cleanRole !== 'user') || !cleanText) return Promise.resolve(false);
        var currentSession = activeSession || {};
        var extra = meta && typeof meta === 'object' ? meta : {};
        var body = Object.assign({
            lanlan_name: resolveSessionCharacterName(currentSession),
            role: cleanRole,
            text: cleanText,
            session_id: String(currentSession.sessionId || ''),
            request_id: String(extra.requestId || ''),
            event: {
                kind: 'icebreaker-context',
                source: SOURCE,
                day: String(extra.day || currentSession.day || ''),
                node_id: String(extra.nodeId || currentSession.nodeId || ''),
                choice: String(extra.choice || ''),
                voice_key: String(extra.voiceKey || ''),
                handoff: extra.handoff === true,
                fallback: String(extra.fallback || ''),
                free_text: extra.freeText === true,
                request_id: String(extra.requestId || '')
            }
        }, conversationLanguagePayload(currentSession));
        function parseContextResponse(response) {
            if (!response.ok) throw new Error('HTTP ' + response.status);
            return response.json().then(function (data) {
                if (data && data.skipped === 'stale_session') {
                    throw makeIcebreakerApiError('stale_session', data);
                }
                return !!(data && data.ok);
            });
        }

        function postContextWithHeaders(headers, allowRetry) {
            return fetch(ICEBREAKER_API_BASE + '/context', {
                method: 'POST',
                headers: headers,
                credentials: 'same-origin',
                body: JSON.stringify(body)
            }).then(function (response) {
                if (allowRetry && response.status === 403) {
                    return response.clone().json().catch(function () {
                        return null;
                    }).then(function (errorBody) {
                        if (errorBody && errorBody.error_code === 'csrf_validation_failed') {
                            return refreshLocalMutationHeaders().then(function (nextHeaders) {
                                return postContextWithHeaders(nextHeaders, false);
                            });
                        }
                        return parseContextResponse(response);
                    });
                }
                return parseContextResponse(response);
            });
        }

        contextAppendPromise = contextAppendPromise.catch(function () {}).then(function () {
            return getLocalMutationHeaders().then(function (headers) {
                if (currentSession.seatSkipped) return false;
                return postContextWithHeaders(headers, true);
            }).catch(function (error) {
                if (isIcebreakerRouteInactiveError(error)) {
                    throw error;
                }
                console.warn('[NewUserIcebreaker] append LLM context failed:', error);
                return false;
            });
        }).catch(function (error) {
            if (isIcebreakerRouteInactiveError(error)) {
                throw error;
            }
            console.warn('[NewUserIcebreaker] append LLM context failed:', error);
            return false;
        });
        // A failed context write can still display a bubble. Drop only the
        // optional reaction and leave the existing append/choice flow alone.
        if (seatReactions.has(currentSession)) {
            contextAppendPromise.then(function (recorded) {
                if (!recorded) seatReactions.delete(currentSession);
            }, function () { seatReactions.delete(currentSession); });
        }
        return contextAppendPromise;
    }

    // 把用户在破冰里点的「有效选项」追加进后端持久化选项池（/api/icebreaker/choice）。
    // 这条独立于 appendLlmContext：后者写的是临时会话上下文，这里写的是跨会话留存、
    // 当前不喂模型也不进记忆的独立信号，纯 fire-and-forget，失败只告警不阻断教程流。
    function recordChoiceToPool(meta) {
        var info = meta && typeof meta === 'object' ? meta : {};
        var nodeId = String(info.nodeId || '').trim();
        var choice = String(info.choice || '').trim();
        if (!nodeId || !choice) return Promise.resolve(false);
        // 用 session 起始钉死的角色快照，而非点击时现取 resolveCharacterName()：若中途换了
        // 当前角色，选项仍归属到 /route/start 激活的那个角色，避免把后半段路径写到错角色
        // 名下（正是这个 per-角色池要避免的串味）。同步取值，防 activeSession 在 await 中被清。
        var characterName = String((activeSession && activeSession.lanlanName) || resolveCharacterName() || '');
        var body = {
            lanlan_name: characterName,
            session_id: String(info.sessionId || (activeSession && activeSession.sessionId) || ''),
            day: String(info.day || (activeSession && activeSession.day) || ''),
            node_id: nodeId,
            choice: choice,
            label: String(info.label || ''),
            handoff: info.handoff === true,
            completed: info.completed === true,
            seq: Number(info.seq) || 0
        };

        function parseChoiceResponse(response) {
            if (!response.ok) throw new Error('HTTP ' + response.status);
            return response.json().then(function (data) {
                if (data && data.skipped === 'stale_session') {
                    throw makeIcebreakerApiError('stale_session', data);
                }
                return !!(data && data.ok);
            });
        }

        // 与 /context 同款：缓存的 local-mutation token 过期（如后端重启而页面常驻）时，
        // 403 csrf_validation_failed 不当普通失败丢弃，刷新 token 后重试一次，避免静默漏记。
        function postChoiceWithHeaders(headers, allowRetry) {
            return fetch(ICEBREAKER_API_BASE + '/choice', {
                method: 'POST',
                headers: headers,
                credentials: 'same-origin',
                // keepalive：让本请求挺过页面卸载（reload/close），与 endIcebreakerRouteOnPageExit
                // 用 beacon/keepalive 发 /route/end 对称，避免点完即关页时浏览器取消普通 fetch 致丢记。
                // body 仅 ~200 字节，远低于 keepalive 的 64KB 上限。
                keepalive: true,
                body: JSON.stringify(body)
            }).then(function (response) {
                if (allowRetry && response.status === 403) {
                    return response.clone().json().catch(function () {
                        return null;
                    }).then(function (errorBody) {
                        if (errorBody && errorBody.error_code === 'csrf_validation_failed') {
                            return refreshLocalMutationHeaders().then(function (nextHeaders) {
                                return postChoiceWithHeaders(nextHeaders, false);
                            });
                        }
                        return parseChoiceResponse(response);
                    });
                }
                return parseChoiceResponse(response);
            });
        }

        return getLocalMutationHeaders().then(function (headers) {
            return postChoiceWithHeaders(headers, true);
        }).catch(function (error) {
            if (isIcebreakerRouteInactiveError(error)) {
                throw error;
            }
            console.warn('[NewUserIcebreaker] record choice to pool failed:', error);
            return false;
        });
    }

    // Also defined in app-interpage for the standalone chat bridge path.
    function getIcebreakerMessageText(message) {
        var blocks = message && Array.isArray(message.blocks) ? message.blocks : [];
        for (var i = 0; i < blocks.length; i++) {
            if (blocks[i] && blocks[i].type === 'text') {
                var text = String(blocks[i].text || '').trim();
                if (text) return text;
            }
        }
        return '';
    }

    function syncIcebreakerAssistantCompactCaption(role, message) {
        if (role !== 'assistant' || message.icebreaker?.storySessionId) return;
        var line = getIcebreakerMessageText(message);
        if (!line) return;
        var turnId = String((message && (message.turnId || message.id)) || makeMessageId('icebreaker-turn'));
        var detail = {
            turnId: turnId,
            segmentId: turnId + ':icebreaker',
            text: line,
            source: SOURCE
        };
        try {
            // A local recording supplies its own face and lips. Starting a model turn
            // here leaves both the avatar and its bubble waiting for a network reply.
            const meta = message.icebreaker;
            const clip = meta?.seatClip;
            const recordedSeat = Number.isInteger(clip) && clip >= 1601 && clip <= 1606
                && meta.source === SOURCE && meta.day === '1'
                && meta.nodeId === 'seat-' + clip && meta.voiceKey === '0-' + clip;
            if (recordedSeat && meta.seatSessionId?.startsWith(CANDY_SESSION_PREFIX)) {
                emitSeatScene('neko:yui15-seat-caption', {message});
                return;
            }
            if (!recordedSeat) {
                window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
                    detail: {
                        turnId: turnId,
                        source: SOURCE
                    }
                }));
            }
            window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
                detail: detail
            }));
        } catch (error) {
            console.warn('[NewUserIcebreaker] compact caption sync failed:', error);
        }
    }

    function finalizeIcebreakerAssistantSubtitleTranslation(role, message) {
        if (role !== 'assistant') return;
        var line = getIcebreakerMessageText(message);
        if (!line) return;
        try {
            var bridge = window.subtitleBridge;
            if (!bridge || typeof bridge.finalizeTurnWithTranslation !== 'function') {
                return;
            }
            if (typeof bridge.beginTurn === 'function') {
                bridge.beginTurn({ latch: false });
            }
            var result = bridge.finalizeTurnWithTranslation(line);
            if (result && typeof result.catch === 'function') {
                result.catch(function (error) {
                    console.warn('[NewUserIcebreaker] subtitle translation failed:', error);
                });
            }
        } catch (error) {
            console.warn('[NewUserIcebreaker] subtitle translation failed:', error);
        }
    }

    function waitForIcebreakerChatHostMounted(host) {
        return new Promise(function (resolve) {
            var attempts = 0;
            function checkMounted() {
                var isMounted = false;
                try {
                    isMounted = !!(host && typeof host.isMounted === 'function' && host.isMounted());
                } catch (_) {}
                if (isMounted || attempts >= 100) {
                    window.setTimeout(resolve, 0);
                    return;
                }
                attempts += 1;
                window.setTimeout(checkMounted, 50);
            }
            checkMounted();
        });
    }

    function showIcebreakerAssistantFakeLoading(session) {
        if (!assistantLoading || typeof assistantLoading.showAssistantFakeLoading !== 'function') {
            return Promise.resolve(false);
        }
        return assistantLoading.showAssistantFakeLoading({
            session: session,
            source: SOURCE,
            getActiveSession: function () { return activeSession; },
            shouldRender: shouldRenderIcebreakerOnLocalChatHost,
            waitForChatHost: waitForChatHost,
            waitForMounted: waitForIcebreakerChatHostMounted
        });
    }

    function appendAssistantChatMessage(text, meta, session) {
        var targetSession = session || activeSession;
        return showIcebreakerAssistantFakeLoading(targetSession).then(function () {
            if (targetSession && activeSession !== targetSession) return null;
            return appendChatMessage('assistant', text, meta);
        }).then(function (message) {
            if (targetSession && activeSession !== targetSession) return null;
            return message;
        });
    }

    function didAppendChatMessage(message) {
        return !!message;
    }

    function appendChatMessage(role, text, meta) {
        var messageText = String(text || '').trim();
        if (!messageText) return Promise.resolve(null);
        var message = {
            id: meta?.seatClip === 1604 && meta.requestId
                ? meta.requestId : makeMessageId(role === 'user' ? 'icebreaker-user' : 'icebreaker-assistant'),
            role: role,
            author: role === 'user' ? '你' : resolveAuthor(),
            time: '',
            createdAt: Date.now(),
            blocks: [{ type: 'text', text: messageText }],
            status: 'sent',
            sortKey: nextIcebreakerSortKey(),
            avatarLabel: role === 'assistant' ? resolveAuthor() : undefined,
            avatarUrl: role === 'assistant' ? resolveAssistantAvatarUrl() : undefined,
            actions: undefined,
            icebreaker: Object.assign({ source: SOURCE }, meta || {})
        };
        var sender = activeSession;
        if ((role === 'user' || meta?.seatClip) && sender?.sessionId?.startsWith(CANDY_SESSION_PREFIX)) {
            message.icebreaker.seatSessionId = sender.sessionId;
        }
        broadcastIcebreakerAppendMessage(message);
        return appendLlmContext(role, messageText, meta || {}).then(function () {
            if (sender?.seatSkipped) return null;
            if (!shouldRenderIcebreakerOnLocalChatHost()) {
                // In desktop multi-window mode the standalone /chat page renders the
                // bubble/caption, but the pet page remains the subtitle translation
                // owner. Finalize here so the translation panel is populated.
                finalizeIcebreakerAssistantSubtitleTranslation(role, message);
                return message;
            }
            var chatHost = null;
            return waitForChatHost(30000).then(function (host) {
                if (sender?.seatSkipped || (sender?.storyFields && activeSession !== sender)) return null;
                chatHost = host;
                if (!sender?.storyFields && typeof host.openWindow === 'function') {
                    host.openWindow({ source: 'tutorial' });
                }
                return host.appendMessage(message);
            }).then(function (result) {
                if (!result) return result;
                return waitForIcebreakerChatHostMounted(chatHost).then(function () {
                    if (sender?.seatSkipped || (sender?.storyFields && activeSession !== sender)) return null;
                    syncIcebreakerAssistantCompactCaption(role, message);
                    finalizeIcebreakerAssistantSubtitleTranslation(role, message);
                    // Some local hosts acknowledge with true, not a message.
                    return role === 'assistant' && message.icebreaker.seatSessionId ? message : result;
                });
            });
        }).catch(function (error) {
            if (isIcebreakerRouteInactiveError(error)) {
                throw error;
            }
            console.warn('[NewUserIcebreaker] append message failed:', error);
            return null;
        });
    }

    // /speak acknowledges a queue write, not completion at the speakers.
    // Ignore gaps between chunks and other turns. The existing request
    // deadline and the owner's abort signal bound this wait.
    function waitForSeatSpeechEnd(session, id, since, signal) {
        if (signal.aborted) return false;
        return new Promise(resolve => {
            function finish() {
                window.removeEventListener('neko-speech-playback-state', changed);
                signal.removeEventListener('abort', finish);
                resolve(!signal.aborted);
            }
            function changed({detail}) {
                if (detail?.speechId !== id || detail.ended !== true || detail.active || detail.updatedAt < since) return;
                finish();
                if (detail.reason === 'speech_cancel' && activeSession === session && !session.storyFields) interruptSeat();
            }
            window.addEventListener('neko-speech-playback-state', changed);
            signal.addEventListener('abort', finish, {once: true});
            // Short or cached audio can finish before /speak returns.
            const last = window.NekoSpeechPlaybackState;
            if (last?.updatedAt >= since) changed({detail: last});
        });
    }

    function speakViaProjectTts(text, voiceKey, signal, requestId) {
        var line = String(text || '').trim();
        if (!line) return Promise.resolve(false);
        var requestSession = activeSession;
        var requestedAt = Date.now();
        var sessionId = requestSession && requestSession.sessionId ? requestSession.sessionId : '';
        var body = Object.assign({
            lanlan_name: resolveSessionCharacterName(requestSession),
            line: line,
            request_id: requestId || makeMessageId('icebreaker-tts'),
            session_id: sessionId,
            mirror_text: false,
            emit_turn_end: true,
            interrupt_audio: true,
            event: {
                kind: 'icebreaker-line',
                source: SOURCE,
                voice_key: String(voiceKey || '')
            }
        }, conversationLanguagePayload(requestSession), requestSession?.storyFields,
            requestSession?.storyFields ? {path: requestSession.nodeId} : {});
        // The speech handover can interrupt the previous line before the
        // request resolves. Share only this request's existing correlation ID.
        playSeatReaction(requestSession, body.request_id);
        // Mirror speech has no chat bubble to establish an assistant turn.
        // Its WS header may arrive on either side of the HTTP response.
        let confirm;
        if (signal && (requestSession?.storyFields || seatScene?.speech === signal)) {
            confirm = window.appAudioPlayback?.expectIcebreakerSpeech?.(signal, body.request_id);
        }
        return getLocalMutationHeaders().then(function (headers) {
            var requestOptions = {
                method: 'POST',
                headers: headers,
                credentials: 'same-origin',
                body: JSON.stringify(body)
            };
            if (signal) requestOptions.signal = signal;
            return fetch(ICEBREAKER_API_BASE + '/speak', requestOptions);
        }).then(function (response) {
            if (!response.ok) throw new Error('HTTP ' + response.status);
            return response.json();
        }).then(function (data) {
            if (data && data.skipped === 'stale_session') {
                confirm?.(null);
                return false;
            }
            if (signal && (requestSession?.storyFields || seatScene?.speech === signal && seatScene.session === requestSession)) {
                if (signal.aborted || activeSession !== requestSession || !data?.ok || !data.audio_sent ||
                    typeof data.speech_id !== 'string' || !data.speech_id.trim()) {
                    confirm?.(null);
                    return false;
                }
                const ended = waitForSeatSpeechEnd(requestSession, data.speech_id, requestedAt, signal);
                confirm?.(data.speech_id);
                return ended;
            }
            confirm?.(null);
            return !!(data && data.ok);
        }).catch(function (error) {
            confirm?.(null);
            if (error && error.name === 'AbortError') return false;
            console.warn('[NewUserIcebreaker] project TTS failed:', error);
            return false;
        });
    }

    function waitForTtsRequest(text, voiceKey) {
        return new Promise(function (resolve) {
            var settled = false;
            var controller = typeof AbortController === 'function' ? new AbortController() : null;
            var owner = seatScene?.responding ? seatScene.controller.signal : null;
            if (owner && controller) seatScene.speech = controller.signal;
            // Without audio, useSpeechRevealTicker waits 700ms then shows
            // eight characters a second. Leave the last word up for a beat.
            var readBy = owner ? Date.now() + Math.min(9000, 700 + Array.from(text).length * 125 + 300) : 0;
            function cancel() {
                if (controller) controller.abort();
                finish();
            }
            var timeoutId = window.setTimeout(function () { cancel(); }, TTS_REQUEST_MAX_WAIT_MS);
            owner?.addEventListener('abort', cancel, {once: true});
            function finish() {
                if (settled) return;
                settled = true;
                owner?.removeEventListener('abort', cancel);
                window.clearTimeout(timeoutId);
                resolve();
            }
            try {
                Promise.resolve(
                    speakViaProjectTts(text, voiceKey, controller ? controller.signal : undefined)
                ).then(function (heard) {
                    var remaining = readBy - Date.now();
                    if (!heard && !settled && remaining > 0) {
                        window.clearTimeout(timeoutId);
                        timeoutId = window.setTimeout(finish, remaining);
                    } else finish();
                }).catch(function () {
                    finish();
                });
            } catch (error) {
                console.warn('[NewUserIcebreaker] project TTS failed:', error);
                finish();
            }
        });
    }

    function speakLine(text, voiceKey) {
        var speechDurationPromise = new Promise(function (resolve) {
            window.setTimeout(resolve, estimateSpeechDurationMs(text));
        });
        var ttsRequestPromise = waitForTtsRequest(text, voiceKey);
        return Promise.all([speechDurationPromise, ttsRequestPromise]).then(function () {});
    }

    function applyAssistantTextEmotion(text) {
        var line = String(text || '').trim();
        if (!line) return;
        try {
            if (window.appWebSocket && typeof window.appWebSocket.applyAssistantTextEmotion === 'function') {
                window.appWebSocket.applyAssistantTextEmotion(line, { source: SOURCE });
            }
        } catch (error) {
            console.warn('[NewUserIcebreaker] assistant text emotion failed:', error);
        }
    }

    function buildPromptOptions(node, localeData) {
        return (Array.isArray(node && node.options) ? node.options : []).map(function (option) {
            return {
                choice: String(option.id || ''),
                label: getText(localeData, option.labelKey)
            };
        }).filter(function (option) {
            return option.choice && option.label;
        });
    }

    function findOptionByChoice(node, choice) {
        if (freeTextRuntime && typeof freeTextRuntime.findOptionByChoice === 'function') {
            return freeTextRuntime.findOptionByChoice(node, choice);
        }
        return null;
    }

    function normalizeFreeTextInterpretation(data) {
        if (freeTextRuntime && typeof freeTextRuntime.normalizeInterpretation === 'function') {
            return freeTextRuntime.normalizeInterpretation(data);
        }
        return { action: 'respond_and_keep_options', choice: '', reply: '', topicState: FREE_TEXT_TOPIC_ON_TOPIC };
    }

    function clearFreeTextRuntimeStateForSession(session) {
        if (freeTextState && typeof freeTextState.clearForSession === 'function') {
            freeTextState.clearForSession(session);
        }
    }

    function getRecentFreeTextTurns(session, nodeId) {
        return freeTextState && typeof freeTextState.getRecentTurns === 'function'
            ? freeTextState.getRecentTurns(session, nodeId)
            : [];
    }

    function recordFreeTextTurn(session, turn, nodeId) {
        if (freeTextState && typeof freeTextState.recordTurn === 'function') {
            freeTextState.recordTurn(session, turn, nodeId);
        }
    }

    function getFreeTextDerailStreak(session, nodeId) {
        return freeTextState && typeof freeTextState.getDerailStreak === 'function'
            ? freeTextState.getDerailStreak(session, nodeId)
            : 0;
    }

    function setFreeTextDerailStreak(session, nodeId, value) {
        if (freeTextState && typeof freeTextState.setDerailStreak === 'function') {
            freeTextState.setDerailStreak(session, nodeId, value);
        }
    }

    function postIcebreakerJson(path, body) {
        function parseJsonResponse(response) {
            return response.json().catch(function () {
                return null;
            }).then(function (data) {
                if (!response.ok) {
                    throw makeIcebreakerApiError(
                        (data && (data.reason || data.error_code)) || ('HTTP ' + response.status),
                        data
                    );
                }
                return data;
            });
        }

        function postWithHeaders(headers, allowRetry) {
            return fetch(ICEBREAKER_API_BASE + path, {
                method: 'POST',
                headers: headers,
                credentials: 'same-origin',
                body: JSON.stringify(body || {})
            }).then(function (response) {
                if (allowRetry && response.status === 403) {
                    return response.clone().json().catch(function () {
                        return null;
                    }).then(function (errorBody) {
                        if (errorBody && errorBody.error_code === 'csrf_validation_failed') {
                            return refreshLocalMutationHeaders().then(function (nextHeaders) {
                                return postWithHeaders(nextHeaders, false);
                            });
                        }
                        return parseJsonResponse(response);
                    });
                }
                return parseJsonResponse(response);
            });
        }

        return getLocalMutationHeaders().then(function (headers) {
            return postWithHeaders(headers, true);
        });
    }

    function interpretFreeTextWithLlm(session, text, snapshot) {
        var info = snapshot && typeof snapshot === 'object' ? snapshot : {};
        var bodyNodeId = String(info.nodeId || (session && session.nodeId) || '');
        var node = session && session.dayConfig && session.dayConfig.nodes
            ? session.dayConfig.nodes[bodyNodeId]
            : null;
        var localeData = info.localeData || (session && session.localeData) || {};
        var body = Object.assign({
            lanlan_name: String((session && session.lanlanName) || resolveCharacterName() || ''),
            session_id: String(info.sessionId || (session && session.sessionId) || ''),
            day: String(info.day || (session && session.day) || ''),
            node_id: bodyNodeId,
            assistant_line: node?.clip ? seatScripts.get(session).lines[node.clip].text : getText(localeData, node && node.lineKey),
            options: buildPromptOptions(node, localeData),
            user_text: String(text || ''),
            free_text_derail_streak: getFreeTextDerailStreak(session, bodyNodeId),
            recent_free_text_turns: getRecentFreeTextTurns(session, bodyNodeId),
            request_id: String(info.requestId || '')
        }, conversationLanguagePayload(session), session.storyFields, session.storyFields ? {path: bodyNodeId} : {});
        return postIcebreakerJson('/free-text/interpret', body).then(function (data) {
            if (data && data.skipped === 'stale_session') {
                throw makeIcebreakerApiError('stale_session', data);
            }
            if (!data || data.ok !== true) {
                throw makeIcebreakerApiError((data && data.reason) || 'free_text_interpreter_failed', data);
            }
            // An old interpreter can still return a seat label on a mixed-version install.
            if (node?.clip === 1604 && data.seat_name) return fallbackFreeTextInterpretation(info);
            return normalizeFreeTextInterpretation(data);
        });
    }

    function fallbackFreeTextInterpretation(snapshot) {
        var fallback = (snapshot && snapshot.fallback) || {};
        var localeData = (snapshot && snapshot.localeData) || {};
        return {
            action: 'respond_and_keep_options',
            choice: '',
            reply: getText(localeData, fallback.redirectKey),
            topicState: FREE_TEXT_TOPIC_SOFT_DERAIL
        };
    }

    function setChoicePrompt(node, localeData, revealDelayMs, waitingForSeat, playback) {
        var prompt = {
            sessionId: activeSession.sessionId,
            gameType: SOURCE,
            options: waitingForSeat ? [] : buildPromptOptions(node, localeData),
            revealDelayMs: revealDelayMs > 0 ? revealDelayMs : 0
        };
        if (node.story) {
            prompt.story = node.story;
            if (node.story.ending) prompt.seatStage = 'waiting';
        }
        if (node.clip === 1601 || node.clip === 1604) {
            // A failed append can give the question back to the same player.
            if (!waitingForSeat && !activeSession.releasedByFreeText) delete activeSession.seatReleaseDecided;
            prompt.seatStage = waitingForSeat ? 'waiting' : 'question';
        }
        // Keep the invitation hint one-shot. The hiding question also needs
        // the write button and action placeholder, including after a reload.
        if (node.clip === 1604 && !waitingForSeat) prompt.day1SeatHint = 'hide';
        if (firstSeatPrompts.delete(activeSession) && (node.clip === 1601 || node.lineKey === 'day1.1.line')) {
            prompt.day1SeatHint = 'reply';
            try {
                if ((node.clip === 1601 || seatReactions.has(activeSession)) && window.NekoFaceBridge?.presenceReady === true
                    && window.NekoSettingsStore?.get?.('live2dPresenceEnabled') !== false
                    && !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
                    prompt.day1SeatHint = 'seat';
                }
            } catch (_) { /* A missing presentation layer must not block the prompt. */ }
        }
        var owner = node.clip && seatScene;
        if (owner?.retryRequestId && prompt.seatStage === 'question') {
            prompt.retryRequestId = owner.retryRequestId;
            delete owner.retryRequestId;
        }
        if (owner) owner.prompt = prompt;
        function current() {
            if (node.story) return activeSession?.sessionId === prompt.sessionId &&
                activeSession.dayConfig.nodes[activeSession.nodeId] === node;
            return !owner || (seatScene === owner && owner.prompt === prompt && seatCurrent(owner.session));
        }
        function publish(payload) {
            broadcastIcebreakerChoicePrompt(payload);
            if (!shouldRenderIcebreakerOnLocalChatHost()) {
                return Promise.resolve(window.__NEKO_MULTI_WINDOW__ === true);
            }
            return waitForChatHost(30000).then(function (host) {
                if (!current() || !host || typeof host.setIcebreakerChoicePrompt !== 'function') return false;
                host.setIcebreakerChoicePrompt(payload);
                return true;
            }).catch(function (error) {
                console.warn('[NewUserIcebreaker] set choice prompt failed:', error);
                return false;
            });
        }
        // Bind text input now. Audio can still be loading or playing, and
        // an early answer owns the next prompt even if it revisits this node.
        var deadline = Date.now() + prompt.revealDelayMs;
        if (owner) owner.playingQuestion = playback && { playback, deadline };
        var bound = publish(prompt);
        if (playback && owner) {
            Promise.all([bound, playback]).then(function ([ready, finished]) {
                if (owner.prompt === prompt) owner.playingQuestion = null;
                if (ready && finished && current() && Date.now() < deadline) {
                    return publish({ ...prompt, revealDelayMs: 0 });
                }
            }).catch(function () { /* The host still owns the fallback timer. */ });
        }
        return bound;
    }

    // Keep drafts local between questions and through the final voice and
    // route acknowledgement, including in a rebuilt compact chat.
    function consumeChoicePrompt(node, localeData) {
        if (node.clip === 1601 || node.clip === 1604) void setChoicePrompt(node, localeData, 0, true);
        else clearChoicePrompt();
    }

    function clearChoicePrompt(session = activeSession, retryRequestId) {
        if (!session || !session.sessionId) return;
        var sessionId = session.sessionId;
        broadcastIcebreakerClearChoicePrompt(sessionId, retryRequestId);
        if (!shouldRenderIcebreakerOnLocalChatHost()) return;
        waitForChatHost(1200).then(function (host) {
            if (host && typeof host.clearIcebreakerChoicePrompt === 'function') {
                if (retryRequestId) host.clearIcebreakerChoicePrompt(sessionId, {retryRequestId});
                else host.clearIcebreakerChoicePrompt(sessionId);
            }
        }).catch(function () {});
    }

    function isIcebreakerBlockerVisible(el) {
        if (!el || el.hidden) return false;
        var style = null;
        try {
            style = window.getComputedStyle ? window.getComputedStyle(el) : null;
        } catch (_) {}
        if (style && (
            style.display === 'none'
            || style.visibility === 'hidden'
            || style.opacity === '0'
        )) {
            return false;
        }
        var rect = null;
        try {
            rect = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
        } catch (_) {}
        return !rect || rect.width > 0 || rect.height > 0;
    }

    function hasVisibleTutorialBlocker(selectors) {
        try {
            for (var i = 0; i < selectors.length; i += 1) {
                var nodes = document.querySelectorAll(selectors[i]);
                for (var j = 0; j < nodes.length; j += 1) {
                    if (isIcebreakerBlockerVisible(nodes[j])) return true;
                }
            }
        } catch (_) {}
        return false;
    }

    function isDay1SystrayIntroBlockingIcebreaker() {
        try {
            if (document.body && document.body.classList.contains('neko-day1-systray-intro-open')) {
                return true;
            }
        } catch (_) {}
        return hasVisibleTutorialBlocker([
            '#neko-day1-systray-intro-modal',
            '.neko-day1-systray-intro-modal'
        ]);
    }

    function isTutorialBlockingIcebreaker() {
        try {
            if (window.__NEKO_TUTORIAL_STARTUP_SETTLED__ === false) return true;
            if (window.isInTutorial || window.isNekoHomeTutorialPending === true) return true;
        } catch (_) {}
        try {
            var manager = window.universalTutorialManager;
            if (manager && (
                manager.isTutorialRunning
                || manager._teardownPromise
                || manager.activeAvatarFloatingGuideRound
            )) {
                return true;
            }
        } catch (_) {}
        if (isDay1SystrayIntroBlockingIcebreaker()) return true;
        return hasVisibleTutorialBlocker([
            '#neko-tutorial-skip-btn',
            '#home-avatar-floating-guide-player',
            '.home-avatar-floating-guide-player',
            '.yui-guide-overlay',
            '.yui-guide-stage'
        ]);
    }

    // The compact first meeting uses the same route, composer, and session id as
    // the old tree. Only the two questions are resumable. A reload never replays audio.
    var seatPlayback = new WeakMap();
    var seatScripts = new WeakMap();

    function seatCurrent(session) {
        return activeSession === session && !session.routeEnded && !session.releasedByFreeText
            && session.lanlanName === resolveCharacterName() && !window.appState?.isSwitchingCatgirl;
    }

    function stopSeat(session) {
        var controller = seatPlayback.get(session);
        if (!controller) return;
        seatPlayback.delete(session);
        controller.abort();
    }

    function emitSeatScene(type, detail) {
        try {
            window.dispatchEvent(new CustomEvent(type, { detail }));
        } catch (_) { /* An optional backdrop cannot block the conversation. */ }
    }

    function endSeatScene(session) {
        if (!seatScene || seatScene.session !== session) return;
        var controller = seatScene.controller;
        seatScene = null;
        stopSeat(session);
        controller.abort();
        emitSeatScene('neko:yui15-seat-end', { signal: controller.signal });
    }

    function seatUnavailable() {
        return window.nekoWindowRole?.leaving || window.appState?.isSwitchingCatgirl
            || window.appState?.isRecording || window.appState?.voiceChatActive
            || window.nekoTerminalControl?.isReadonly?.() || window.nekoTerminalControl?.isHandoverPending?.()
            || window.nekoTheaterRuntime?.isActive?.() || window.nekoTheaterRuntime?.blocksOrdinaryChat?.();
    }

    function activateSession(session, revision) {
        var clip = session.dayConfig.nodes[session.nodeId]?.clip;
        var seat = clip === 1601 || clip === 1604;
        // A late /route/start must not repaint after reset, exit or takeover.
        if (seat && (revision !== seatRevision || session.lanlanName !== resolveCharacterName() || seatUnavailable())) return false;
        endSeatScene(activeSession);
        activeSession = session;
        if (seat) {
            var controller = seatScripts.get(session).controller;
            seatScene = { session, controller };
            var signal = controller.signal;
            emitSeatScene('neko:yui15-seat-start', { signal, clip, skip: () => skipSeat(signal) });
        }
        return activeSession === session;
    }

    // A late choice or exit must not overwrite another character's session.
    function updateStoredSeat(session, patch) {
        var store = readStore();
        var entry = store?.days?.['1'];
        if (entry?.sessionId !== session.sessionId || entry.lanlanName !== session.lanlanName
            || entry.started !== true || entry.completed === true || !session.dayConfig.nodes[entry.nodeId]?.clip) return;
        Object.assign(entry, patch);
        writeStore(store);
    }

    // A deliberate exit releases the persisted wait without inventing a completion.
    function recordSeatExit(session, skipped) {
        updateStoredSeat(session, skipped ? {seatSkipped: true} : {seatInterrupted: true});
    }

    function skipSeat(signal) {
        var session = activeSession;
        if (!session || seatScene?.session !== session || seatScene.controller.signal !== signal
            || signal.aborted || (!seatCurrent(session) && !seatScene.responding && !seatScene.returning)) return false;

        // Retire ownership before aborting the actor or notifying any listeners.
        // A late answer and an old button must never act on a successor.
        activeSession = null;
        seatRevision++;
        session.seatSkipped = true;
        clearPendingGuideEndStateDay(session.day);
        clearPendingStartDay(session.day);
        recordSeatExit(session, true);
        clearChoicePrompt(session);
        // The local abort also stops the current clip. No reply, handoff, or
        // greeting trigger: skipping this scene isn't a conversation turn.
        endIcebreakerRouteForCompletion(session, 'icebreaker_seat_skipped').catch(function () {});
        return true;
    }

    function interruptSeat() {
        invalidateTrayWait();
        seatRevision++;
        var session = activeSession;
        if (!session?.dayConfig?.nodes[session.nodeId]?.clip) return;
        recordSeatExit(session, false);
        stopSeat(session);
        clearChoicePrompt();
        activeSession = null;
        endIcebreakerRouteForCompletion(session, 'icebreaker_seat_interrupted').catch(function () {});
        dispatchIcebreakerEnded('interrupted');
    }

    async function prepareSeat(locale) {
        // Only the six recorded lines belong to this meeting. Keep them out
        // of persisted session state and independent of later UI changes.
        const controller = new AbortController();
        const bank = await window.NekoYui15.prepareSeat(locale, controller.signal);
        const lines = {};
        for (const id of [1601, 1602, 1603, 1604, 1605, 1606]) {
            const line = bank?.lines ? bank.lines['0-' + id] : window.NekoYui15.getLine(id);
            if (!line?.text) return null;
            lines[id] = line;
        }
        return {controller, lang: bank?.lang || locale, lines};
    }

    async function playSeat(session, clip, messageId) {
        stopSeat(session);
        if (!seatCurrent(session)) return false;
        var controller = new AbortController();
        seatPlayback.set(session, controller);
        var played;
        const cues = seatScripts.get(session).lines[clip].cues || [];
        let index = -1;
        function caption(next, waiting = false) {
            index = next;
            emitSeatScene('neko:yui15-seat-cue', {
                sessionId: session.sessionId, messageId, clip, index, text: cues[index]?.[1] || '',
                ...(waiting ? {waiting: true} : {})
            });
        }
        controller.signal.addEventListener('abort', () => caption(-1), {once: true});
        function onTime(t) {
            // The player can report zero before the audio has even loaded.
            if (!(t > 0) || played !== undefined || controller.signal.aborted || !seatCurrent(session)) return;
            let next = index;
            while (next + 1 < cues.length && cues[next + 1][0] <= t) next++;
            if (next !== index) caption(next);
        }
        try {
            played = await window.NekoYui15.playSeat(clip, { signal: controller.signal, onTime });
        } catch (_) {
            played = false;
        } finally {
            if (seatPlayback.get(session) === controller) {
                // The player has released the audio. Keep only the question's
                // last caption until an answer or teardown calls stopSeat.
                if (played && (clip === 1601 || clip === 1604) && cues.length && seatCurrent(session)) {
                    caption(cues.length - 1, true);
                } else {
                    seatPlayback.delete(session);
                    caption(-1);
                }
            }
        }
        // An early answer stops only the current clip. An interruption from the
        // renderer itself (voice takeover, character switch) stops the scene.
        if (controller.signal.aborted || activeSession !== session) return false;
        if (played === false || !seatCurrent(session)) {
            interruptSeat();
            return false;
        }
        return true;
    }

    async function seatLine(session, clip) {
        // The answer is already recorded. A rollback resumes its reaction
        // instead of prompting for another choice at the same node.
        var nodeId = session.nodeId;
        if (window.appState?.isSwitchingCatgirl) await window.appCharacter?.waitForSwitchSettlement?.();
        if (!continueSeatReply(session, nodeId)) return null;
        var line = seatScripts.get(session).lines[clip];
        var message = await appendChatMessage('assistant', line.text, {
            day: '1', nodeId: 'seat-' + clip, voiceKey: '0-' + clip, seatClip: clip,
            handoff: clip === 1605 || clip === 1606
        });
        if (window.appState?.isSwitchingCatgirl) await window.appCharacter?.waitForSwitchSettlement?.();
        if (!message || !continueSeatReply(session, nodeId)) return null;
        return await playSeat(session, clip, message.id) ? message : null;
    }

    async function finishSeatRoute(session, reason) {
        const owner = seatScene?.session === session ? seatScene : null;
        if (owner) owner.returning = true;
        const ended = await endIcebreakerRouteForCompletion(session, reason);
        if (activeSession !== session) return false;
        if (!ended) {
            recordSeatExit(session, false);
            deactivateInactiveIcebreakerSession(session);
            dispatchIcebreakerEnded('interrupted');
            return false;
        }
        if (owner) {
            const signal = owner.controller.signal;
            if (seatScene !== owner || signal.aborted) return false;
            let fade;
            window.NekoYui15Chat?.returning?.(560);
            emitSeatScene('neko:yui15-seat-exit', { signal, waitUntil(task) { fade = task; } });
            if (fade) await Promise.resolve(fade).catch(() => {});
        }
        if (activeSession !== session) return false;
        // Off-topic replies have already dismissed the scene, but their
        // completion and ordinary chat handoff still belong to the old role.
        if (window.appState?.isSwitchingCatgirl) await window.appCharacter?.waitForSwitchSettlement?.();
        if (activeSession !== session || (owner && (seatScene !== owner || owner.controller.signal.aborted))) return false;
        if (session.lanlanName !== resolveCharacterName() || window.appState?.isSwitchingCatgirl) {
            interruptSeat();
            return false;
        }
        endSeatScene(session);
        clearChoicePrompt(session);
        return true;
    }

    async function finishSeat(session, clip) {
        if (clip !== 1605 && clip !== 1606) return false;
        // Both buttons and interpreted choices have committed to an ending.
        // Do not restore the question during playback or the end receipt.
        session.seatReleaseDecided = true;
        const message = await seatLine(session, clip);
        if (!message || !await finishSeatRoute(session, 'icebreaker_handoff')) return false;
        if (activeSession !== session) return false;
        markDay(session.day, {
            started: true, completed: true, completedAt: Date.now(), lanlanName: session.lanlanName,
            sessionId: session.sessionId, nodeId: 'seat-' + clip, pendingNodeId: ''
        });
        activeSession = null;
        if (!offerCandyChat(session, clip === 1605 ? 'cushion' : 'ear')) {
            dispatchIcebreakerGalgameHandoff(session, message);
        }
        dispatchIcebreakerEnded('handoff');
        return true;
    }

    function prepareSeatReaction(session, previousNodeId, nodeId) {
        var seat = seatReactions.get(session);
        if (!seat || seat.nodeId || previousNodeId !== '1' || !session.choiceSeq) return;
        if (nodeId !== '1A' && nodeId !== '1B') return;
        seat.nodeId = nodeId;
        seat.pending = true;
    }

    function playSeatReaction(session, requestId) {
        var seat = seatReactions.get(session);
        if (!seat || !seat.pending) return;
        seat.pending = false;
        var kind = seat.nodeId === '1A' ? 'invite' : 'cushion';
        function isCurrent() {
            if (activeSession === session && seatReactions.get(session) === seat
                && session.nodeId === seat.nodeId && !session.routeEnded && !session.releasedByFreeText
                && session.lanlanName && resolveCharacterName() === session.lanlanName) return true;
            seatReactions.delete(session);
            return false;
        }
        // The pet page owns both routes, including choices relayed by /chat.
        // Never wait for a model, animation, or audio before binding the prompt.
        try {
            if (!isCurrent()) return;
            var result = window.NekoFaceBridge?.playIcebreakerReaction?.(kind, isCurrent, requestId);
            if (result && typeof result.catch === 'function') result.catch(function () {});
        } catch (_) { /* The optional renderer cannot interrupt the conversation. */ }
    }

    function deliverNode(nodeId) {
        if (!activeSession) return Promise.resolve(false);
        var session = activeSession;
        var previousNodeId = session.nodeId;
        var localeData = session.localeData;
        var dayConfig = session.dayConfig;
        var node = dayConfig && dayConfig.nodes ? dayConfig.nodes[nodeId] : null;
        if (!node) return Promise.resolve(false);
        session.nodeId = nodeId;
        var line = node.clip && seatScripts.get(session).lines[node.clip];
        var text = line ? line.text : getText(localeData, node.lineKey);
        var append = line ? appendChatMessage('assistant', text, {
            day: session.day, nodeId: nodeId, voiceKey: '0-' + node.clip, seatClip: node.clip,
            ...(node.clip === 1604 ? { requestId: session.hidingLineId } : {})
        }) : appendAssistantChatMessage(text, {
            day: session.day, nodeId: nodeId, voiceKey: node.voiceKey || ''
        }, session);
        return append.then(async function (message) {
            if (activeSession !== session || session.nodeId !== nodeId) return false;
            if (!didAppendChatMessage(message)) {
                if (activeSession === session && session.nodeId === nodeId) {
                    session.nodeId = previousNodeId;
                }
                return false;
            }
            markDay(session.day, {
                started: true,
                completed: false,
                lanlanName: session.lanlanName,
                sessionId: session.sessionId,
                nodeId: nodeId,
                pendingNodeId: '',
                updatedAt: Date.now()
            });
            if (line) {
                // The message can land during a switch. On rollback, play it
                // and bind the question once, without appending a second copy.
                if (window.appState?.isSwitchingCatgirl) await window.appCharacter?.waitForSwitchSettlement?.();
                if (!continueSeatReply(session, nodeId)) return false;
                // Normally playSeat resolves on media ended (or the silent
                // clock). Leave room for its two-second watchdog and one IPC hop
                // if the player disappears before it can release the options.
                var fallback = Math.ceil(line.duration * 1000) + 2500;
                return setChoicePrompt(node, localeData, fallback, false, playSeat(session, node.clip, message.id));
            }
            applyAssistantTextEmotion(text);
            prepareSeatReaction(session, previousNodeId, nodeId);
            speakLine(text, node.voiceKey || '');
            // 立刻下发 choicePrompt 绑定输入路由；按钮可见性由 host 按 revealDelayMs 延后。
            return setChoicePrompt(node, localeData, computeChoicePromptRevealDelay(text)).then(function () {
                return true;
            });
        });
    }

    function completeWithHandoff(option) {
        var session = activeSession;
        if (!session) return Promise.resolve(false);
        var text = getText(session.localeData, option.handoffKey);
        var day = session.day;
        var nodeId = session.nodeId;
        var sessionId = session.sessionId;
        var handoffSpeechPromise = Promise.resolve(false);
        var handoffDelivered = false;
        var handoffMessage = null;
        return appendAssistantChatMessage(text, {
            day: day,
            nodeId: nodeId,
            voiceKey: option.handoffVoiceKey || '',
            handoff: true
        }, session).then(function (message) {
            if (!didAppendChatMessage(message)) return false;
            handoffDelivered = true;
            handoffMessage = message;
            clearChoicePrompt();
            applyAssistantTextEmotion(text);
            handoffSpeechPromise = speakLine(text, option.handoffVoiceKey || '');
            return endIcebreakerRouteForCompletion(session, 'icebreaker_handoff');
        }).then(function (routeEnded) {
            if (!handoffDelivered || routeEnded !== true) return false;
            markDay(day, {
                started: true,
                completed: true,
                completedAt: Date.now(),
                lanlanName: session.lanlanName,
                sessionId: sessionId,
                nodeId: nodeId,
                pendingNodeId: ''
            });
            return Promise.resolve(handoffSpeechPromise).catch(function () {}).then(function () {
                return true;
            });
        }).then(function (completed) {
            if (!completed) return false;
            if (activeSession === session) {
                activeSession = null;
            }
            dispatchIcebreakerGalgameHandoff(session, handoffMessage);
            dispatchIcebreakerEnded('handoff');
            return true;
        });
    }

    function advanceWithChoice(session, option, choice, label, choiceNodeId) {
        if (!session || activeSession !== session || !option) return Promise.resolve(null);
        // Both the localized button and an interpreted action select exactly
        // one recorded ending. Neither is a persistent preference.
        var clip = session.dayConfig.nodes[choiceNodeId]?.clip;
        // The user-message receipt may have arrived during a switch. Do not
        // persist a choice that the restored question would let them replace.
        if (clip && !seatCurrent(session)) return Promise.resolve(false);
        if (clip === 1604) return finishSeat(session, option.ending);
        var isHandoffChoice = !!option.handoffKey;
        setFreeTextDerailStreak(session, choiceNodeId, 0);
        // seq 是 session 内自增步序，让消费侧按点击顺序还原路径，不受 fire-and-forget
        // 写入到达顺序被网络打乱的影响；收尾前 completeWithHandoff 会 await 这些写入。
        var choicePayload = {
            day: session.day,
            sessionId: session.sessionId,
            nodeId: choiceNodeId,
            choice: choice,
            label: label,
            handoff: isHandoffChoice,
            completed: isHandoffChoice,
            seq: (session.choiceSeq = (session.choiceSeq || 0) + 1)
        };
        var choiceWritePromise = recordChoiceToPool(choicePayload).then(function (recorded) {
            if (recorded === true || activeSession !== session) return recorded;
            // 同一 session/node/choice 在后端按身份去重；重试同一 payload 不会重复落池，
            // 也避免让用户为了暂态写入失败再次发送同一条聊天消息。
            return recordChoiceToPool(choicePayload);
        });
        return Promise.resolve(choiceWritePromise).then(function (recorded) {
            if (recorded !== true || activeSession !== session) return false;
            if (option.reaction) {
                // Advance just the durable cursor after the choice receipt.
                // The live node still owns its reaction until playback ends.
                if (clip === 1601 && session.dayConfig.nodes[option.next]?.clip === 1604) {
                    const next = option.next;
                    session.hidingLineId = makeMessageId('icebreaker-assistant');
                    updateStoredSeat(session, {
                        nodeId: next, pendingNodeId: next, pendingSeatMessageId: session.hidingLineId, updatedAt: Date.now()
                    });
                }
                return seatLine(session, option.reaction).then(function (message) {
                    return message && activeSession === session ? deliverNode(option.next) : false;
                });
            }
            if (option.next) return deliverNode(option.next);
            if (option.handoffKey) return completeWithHandoff(option);
            return false;
        });
    }

    // Daily desktop episodes share the real icebreaker composer, free-text
    // interpreter and project TTS. A tap is role play, never a durable choice.
    // Only the server resolves the confirmed edge for the next ordinary turn.
    async function startStory(config) {
        const {fields, signal, rows} = config;
        if (signal.aborted || activeSession || seatUnavailable() ||
            fields.lanlan_name !== resolveCharacterName()) return false;
        const session = {
            day: fields.day, sessionId: fields.session_id, lanlanName: fields.lanlan_name,
            storyFields: fields, nodeId: 'root', dayConfig: {nodes: {}}, localeData: {}
        };
        let ready = false, receipt, timer, expiryTimer, speech, submitting, retry, ended = false;
        let mounting, queued, turn = 0, edited = false;
        const current = () => !ended && !signal.aborted && activeSession === session && config.current()
            && (session.storyDeadline === undefined || Date.now() < session.storyDeadline);
        const stamp = () => {
            clearTimeout(timer);
            timer = window.setTimeout(() => finish('icebreaker_story_idle'), 45000);
        };
        function onStoryActivity({detail}) {
            if (!ready || submitting || !current() || detail?.sessionId !== session.sessionId) return;
            const story = session.dayConfig.nodes[session.nodeId]?.story;
            if (!story || story.ending || detail.storyNode !== story.node || detail.storyTurn !== story.turn) return;
            edited = true;
            stamp();
        }
        function quiet() {
            speech?.abort();
            speech = null;
            config.voicing(false);
        }
        function finish(reason = 'icebreaker_story_interrupted') {
            if (ended) return;
            ended = true;
            window.removeEventListener('neko:yui15-story-activity', onStoryActivity);
            signal.removeEventListener('abort', cancel);
            clearTimeout(timer);
            clearTimeout(expiryTimer);
            quiet();
            const owned = activeSession === session;
            if (owned) activeSession = null;
            clearFreeTextRuntimeStateForSession(session);

            // Free typing must not race the server's last edge. A quick
            // Enter after the last line needs the very context we just chose.
            // Don't strand a composer if the page goes away or the peer stalls.
            let closed = false;
            function release() {
                if (closed) return;
                closed = true;
                signal.removeEventListener('abort', release);
                clearTimeout(timer);
                if (owned) clearChoicePrompt(session, retry);
                config.end(reason, edited);
                if (ready) dispatchIcebreakerEnded(reason);
            }
            if (!receipt || session.routeEnded) return release();
            const closing = endIcebreakerRouteForCompletion(session, reason);
            if (signal.aborted || !owned || reason === 'icebreaker_story_expired') return release();
            signal.addEventListener('abort', release, {once:true});
            timer = window.setTimeout(release, 2500);
            closing.then(release, release);
        }
        function cancel() { finish(); }
        function append(role, text, meta) {
            if (!current()) return false;
            return appendChatMessage(role, text, {
                day: session.day, nodeId: session.nodeId, storyNode: session.nodeId,
                storySessionId: session.sessionId, seatLocal: true, ...meta
            });
        }
        function perform(line, pose) {
            const controller = speech = new AbortController();
            const id = makeMessageId('icebreaker-tts');
            const valid = () => current() && speech === controller && !controller.signal.aborted;
            applyAssistantTextEmotion(line);
            try { window.NekoFaceBridge?.playStoryReaction?.(pose, valid, id); }
            catch (_) { /* Missing motion never blocks a reply. */ }
            // Check again at every reply. A mute between turns should
            // prevent even the synthesis request, not just silence playback.
            const voice = window.appVolume?.voice;
            const settings = window.NekoSettingsStore;
            if (config.silent || window.appState?.speakerMuted || voice?.isSilent?.() ||
                voice?.isMuted?.() || voice?.get?.() === 0 || settings?.get?.('disableTts') === true ||
                settings?.get?.('speakerMuted') === true || settings?.get?.('speakerVolume') === 0) {
                return Promise.resolve();
            }
            config.voicing(true);
            const deadline = window.setTimeout(() => controller.abort(), TTS_REQUEST_MAX_WAIT_MS);
            return speakViaProjectTts(line, '', controller.signal, id).finally(() => {
                clearTimeout(deadline);
                if (speech === controller) config.voicing(false);
            });
        }
        async function present(path, row, terminal) {
            if (!current() || !row || (path !== 'root' && !row.line)) return finish();
            const previous = session.nodeId;
            // The interpreter can reopen the same pair with a fresh reply.
            // Distinguish its actual paint from a delayed acknowledgement.
            turn++;
            session.nodeId = path;
            const line = row.line || '';
            if (terminal) {
                // Keep the final reply in the same readable panel. In a
                // compact window the normal one-line ticker would crop it.
                const node = {story:{day:session.day, node:previous, turn, line, mode:'open', ending:true}};
                session.dayConfig.nodes[path] = node;
                if (!await setChoicePrompt(node, session.localeData, 0, true) || !current()) return finish();
            } else {
                const node = {lineKey: path, options: []};
                session.localeData[path] = line;
                for (const [index, id] of ['A', 'B'].entries()) {
                    const labelKey = path + '.' + id;
                    const label = row.replies?.[index];
                    if (!label) return finish();
                    session.localeData[labelKey] = label;
                    node.options.push({id, labelKey});
                }
                session.dayConfig.nodes[path] = node;
                node.story = {day: session.day, node: path, turn, line, mode: path === 'root' ? config.mode : 'open'};
                mounting = node;
                const painted = config.mounted(path, turn);
                if (!await setChoicePrompt(node, session.localeData, 0) || !await painted || !current()) return finish();
                if (!ready) {
                    ready = true;
                    config.ready();
                }
                stamp();
                submitting = null;
            }
            // D13 and D15 just spoke the actual last line. A custom hiding
            // place has already received its own answer in the sofa scene.
            const repeat = row === rows.root && config.alreadySaid;
            if (!repeat && (!line || !await append('assistant', line, {handoff: !!terminal}))) return finish();
            if (!current()) return;
            mounting = null;
            if (queued) {
                const {detail, typed} = queued;
                queued = null;
                void session.respond(detail, typed);
                return;
            }
            if (repeat) return;
            const playing = perform(line, row.pose);
            if (!terminal) return;
            // Keep the last reaction long enough to read in text-only mode.
            // A normal end preserves already queued audio. An interruption
            // during synthesis cancels only this scene's speech.
            await Promise.all([playing, new Promise(resolve => {
                const delay = window.setTimeout(resolve, Math.max(2200, Math.min(3600, estimateSpeechDurationMs(line))));
                signal.addEventListener('abort', () => { clearTimeout(delay); resolve(); }, {once:true});
            })]);
            if (current()) finish(terminal);
        }
        async function answer(detail, typed) {
            const node = session.dayConfig.nodes[session.nodeId];
            if (!current() || !node || detail.sessionId !== session.sessionId ||
                detail.storyNode !== node.story.node ||
                detail.storyTurn !== undefined && detail.storyTurn !== node.story.turn) return;
            if (!typed && detail.choice === 'dismiss') return finish('icebreaker_story_dismissed');
            if (node.story.ending || queued) return;
            let choice = typed ? '' : detail.choice;
            const option = node.options.find(item => item.id === choice);
            const text = typed ? String(detail.text || '').trim() : getText(session.localeData, option?.labelKey);
            if (!text || !typed && detail.label && text !== detail.label) return;
            // A fast hit can beat the cross-window paint acknowledgement.
            // Hold just this node's first input, and never speak over it.
            if (mounting === node) {
                queued = {detail, typed};
                if (typed) retry = detail.requestId;
                return;
            }
            if (!ready || submitting) return;
            submitting = detail;
            edited = false;
            quiet();
            stamp();
            let decision;
            if (typed) {
                retry = detail.requestId;
                decision = await interpretFreeTextWithLlm(session, text, {requestId: detail.requestId});
                if (!current()) return;
                choice = decision.action === 'choose' ? decision.choice : '';
                if (!choice && !decision.reply) return finish('icebreaker_story_unavailable');
                recordFreeTextTurn(session, {userText: text, ...decision}, session.nodeId);
                setFreeTextDerailStreak(session, session.nodeId,
                    decision.topicState === FREE_TEXT_TOPIC_SOFT_DERAIL ? 1 : 0);
            }
            const next = (session.nodeId === 'root' ? '' : session.nodeId) + choice;
            if (choice) {
                if (!rows[next]) return finish();
                const ack = await postIcebreakerJson('/tutorial-chat/step', {...fields, path: next});
                if (!current() || !ack?.ok || ack.character_uid !== fields.character_uid ||
                    ack.lanlan_name !== fields.lanlan_name || ack.path !== next) return finish();
            }
            retry = null;
            if (!await append('user', text, {choice, freeText: typed, requestId: detail.requestId || ''}) ||
                !current()) return finish();
            if (choice) return present(next, rows[next], next.length === 3 ? 'icebreaker_handoff' : '');
            // A detour gets a new reply and the same pair. A change of topic
            // returns the ordinary composer, without another scripted question.
            const release = decision.action === 'release' || decision.reply === node.story.line;
            return present(session.nodeId, {...rows[session.nodeId], line: decision.reply, pose: 'listen'},
                release ? 'icebreaker_free_text_release' : '');
        }

        session.respond = (detail, typed) => answer(detail, typed).catch(() => finish('icebreaker_story_unavailable'));
        signal.addEventListener('abort', cancel, {once:true});
        receipt = await startIcebreakerRoute(session);
        if (!receipt || ended || !config.current() || activeSession) {
            if (receipt) void endIcebreakerRoute(session, 'icebreaker_start_cancelled');
            signal.removeEventListener('abort', cancel);
            return false;
        }
        activeSession = session;
        // A late receipt or a suspended window must not re-enable expired choices.
        if (session.storyDeadline !== undefined) {
            const remaining = session.storyDeadline - Date.now();
            if (remaining <= 0) {
                finish('icebreaker_story_expired');
                return false;
            }
            expiryTimer = window.setTimeout(() => finish('icebreaker_story_expired'), remaining);
        }
        window.addEventListener('neko:yui15-story-activity', onStoryActivity);
        await present('root', rows.root);
        return ready;
    }

    function handleChoice(detail) {
        if (!activeSession || !detail) return;
        if (activeSession.storyFields) return activeSession.respond(detail, false);
        if (detail.sessionId && detail.sessionId !== activeSession.sessionId) return;
        var session = activeSession;
        if (session.choiceInFlight || session.freeTextInFlight) return;
        var node = session.dayConfig.nodes[session.nodeId];
        if (!node || !Array.isArray(node.options)) return;
        var choice = String(detail.choice || '');
        var option = node.options.find(function (candidate) {
            return String(candidate.id || '') === choice;
        });
        if (!option) return;
        var label = getText(session.localeData, option.labelKey);
        if (!node.clip) label = detail.option?.label || label;
        else if (!seatCurrent(session) || (detail.option?.label && detail.option.label !== label)) return;
        stopSeat(session);
        session.choiceInFlight = true;
        consumeChoicePrompt(node, session.localeData);
        // 叶子节点的选项带 handoffKey（无 next）即这天的收尾选择；中间节点带 next。
        // 本次选择所属节点：deliverNode 之后 session.nodeId 会被改写，先快照下来。
        var choiceNodeId = session.nodeId;
        appendChatMessage('user', label, {
            day: session.day,
            nodeId: session.nodeId,
            choice: choice,
            ...(node.clip === 1604 ? {seatLocal: true} : {})
        }).then(function (message) {
            if (!message) {
                if (activeSession === session) {
                    session.choiceInFlight = false;
                    setChoicePrompt(node, session.localeData);
                }
                return null;
            }
            if (activeSession !== session) {
                return null;
            }
            // 仅在用户消息被接受后才写池：appendChatMessage 返回 null（host 渲染超时）会回滚到
            // 原节点，此刻不能留下一条用户可能改选的幻影选项（handoff 还会误标 completed）。
            return advanceWithChoice(session, option, choice, label, choiceNodeId);
        }).then(function (result) {
            if (activeSession === session) {
                session.choiceInFlight = false;
                if (result === false) {
                    setChoicePrompt(node, session.localeData);
                }
            }
            return result;
        }).catch(function (error) {
            console.warn('[NewUserIcebreaker] choice handling failed:', error);
            if (isIcebreakerRouteInactiveError(error)) {
                deactivateInactiveIcebreakerSession(session);
                return null;
            }
            if (activeSession === session) {
                session.choiceInFlight = false;
                setChoicePrompt(node, session.localeData);
            }
        });
    }

    // The prompt has already been consumed. A failed switch can return to
    // the same character, so the settled event alone cannot clear this wait.
    function continueSeatReply(session, nodeId) {
        if (activeSession !== session || session.nodeId !== nodeId) return false;
        if (seatCurrent(session)) return true;
        interruptSeat();
        return false;
    }

    async function applyFreeTextInterpretation(session, interpretation, snapshot) {
        if (!session || activeSession !== session) return Promise.resolve(null);
        var info = snapshot && typeof snapshot === 'object' ? snapshot : {};
        var day = String(info.day || session.day || '');
        var nodeId = String(info.nodeId || session.nodeId || '');
        var sessionId = String(info.sessionId || session.sessionId || '');
        var localeData = info.localeData || session.localeData || {};
        var fallback = info.fallback || (session.dayConfig && session.dayConfig.fallback) || {};
        var currentNode = session.dayConfig && session.dayConfig.nodes
            ? session.dayConfig.nodes[nodeId]
            : null;
        var decision = normalizeFreeTextInterpretation(interpretation);
        // A typed choice, release or clarification belongs to the original
        // question. Let a rollback restore its composer before continuing.
        if (currentNode?.clip && window.appState?.isSwitchingCatgirl) {
            await window.appCharacter?.waitForSwitchSettlement?.();
        }
        if (currentNode?.clip && !continueSeatReply(session, nodeId)) return null;
        if (decision.action === 'choose' && currentNode) {
            var option = findOptionByChoice(currentNode, decision.choice);
            if (option) {
                setFreeTextDerailStreak(session, nodeId, 0);
                if (currentNode.clip !== 1604) recordFreeTextTurn(session, {
                    userText: info.userText,
                    action: 'choose',
                    choice: decision.choice,
                    topicState: FREE_TEXT_TOPIC_ON_TOPIC
                }, nodeId);
                if (!currentNode.clip) consumeChoicePrompt(currentNode, localeData);
                session.choiceInFlight = true;
                // A typed action selects a branch, but no canned button was clicked.
                // Keep the original words in chat only, outside the persistent choice pool.
                var label = currentNode.clip ? '' : getText(localeData, option.labelKey);
                return advanceWithChoice(session, option, decision.choice, label, nodeId).then(function (result) {
                    if (activeSession === session) {
                        session.choiceInFlight = false;
                        if (result === false) {
                            setChoicePrompt(currentNode, localeData);
                        }
                    }
                    return result;
                }).catch(function (error) {
                    if (isIcebreakerRouteInactiveError(error)) {
                        throw error;
                    }
                    console.warn('[NewUserIcebreaker] interpreted choice failed:', error);
                    if (activeSession === session) {
                        session.choiceInFlight = false;
                        setChoicePrompt(currentNode, localeData);
                    }
                    return null;
                });
            }
            decision = {
                action: 'respond_and_keep_options',
                choice: '',
                reply: decision.reply,
                topicState: decision.topicState
            };
        }

        if (decision.action === 'respond_and_keep_options'
            && decision.topicState === FREE_TEXT_TOPIC_SOFT_DERAIL
            && getFreeTextDerailStreak(session, nodeId) >= 1) {
            decision = {
                action: 'release',
                choice: '',
                reply: '',
                topicState: FREE_TEXT_TOPIC_SOFT_DERAIL
            };
        }

        if (decision.action === 'release') {
            // A window rebuild can happen during either context write. Keep
            // releasedByFreeText for the later, acknowledged handoff.
            if (currentNode?.clip) session.seatReleaseDecided = true;
            // Only the final decision can release a local hiding reply, including
            // the second failed clarification. Preserve user → assistant order.
            if (currentNode?.clip === 1604) {
                await appendLlmContext('user', info.userText, {
                    day, nodeId, freeText: true, requestId: info.requestId
                });
                if (window.appState?.isSwitchingCatgirl) await window.appCharacter?.waitForSwitchSettlement?.();
                if (!continueSeatReply(session, nodeId)) return null;
            }
            // A different hiding place can still be part of the game. Let the
            // existing reply tell it, without choosing a recorded discovery.
            const responseScene = currentNode?.clip === 1604 && decision.topicState === FREE_TEXT_TOPIC_ON_TOPIC &&
                decision.reply && seatScene?.session === session && seatCurrent(session) ? seatScene : null;
            if (responseScene) {
                seatScene.responding = true;
                emitSeatScene('neko:yui15-seat-response', {signal: seatScene.controller.signal});
                if (!continueSeatReply(session, nodeId)) return false;
            } else {
                endSeatScene(session);
            }
            var releaseText = decision.reply || getText(localeData, fallback.releaseKey);
            var releaseVoiceKey = fallback.releaseVoiceKey || '';
            var releaseMessage = null;
            recordFreeTextTurn(session, {
                userText: info.userText,
                action: 'release',
                topicState: decision.topicState,
                reply: releaseText
            }, nodeId);
            var releaseAppend = releaseText ? appendAssistantChatMessage(releaseText, {
                day: day,
                nodeId: nodeId,
                voiceKey: releaseVoiceKey,
                fallback: 'release',
                freeText: true,
                requestId: info.requestId || ''
            }, session).then(function (message) {
                if (!didAppendChatMessage(message)) return false;
                releaseMessage = message;
                return true;
            }) : Promise.resolve(activeSession === session);
            return releaseAppend.then(function (didAppendRelease) {
                if (activeSession !== session) return false;
                if (!didAppendRelease) {
                    if (currentNode?.clip) interruptSeat();
                    return false;
                }
                session.releasedByFreeText = true;
                setFreeTextDerailStreak(session, nodeId, 0);
                if (!currentNode?.clip) clearChoicePrompt();
                clearFreeTextRuntimeStateForSession(session);
                return Promise.resolve().then(function () {
                    if (!releaseText || activeSession !== session) return null;
                    return speakLine(releaseText, releaseVoiceKey);
                }).catch(function () {}).then(function () {
                    if (activeSession !== session) return false;
                    if (currentNode?.clip) return finishSeatRoute(session, 'icebreaker_free_text_release');
                    return endIcebreakerRoute(session, 'icebreaker_free_text_release');
                });
            }).then(function (completed) {
                if (!completed) return false;
                markDay(day, {
                    started: true,
                    completed: true,
                    completedAt: Date.now(),
                    sessionId: sessionId,
                    nodeId: nodeId,
                    releasedByFreeText: true
                });
                if (activeSession === session) {
                    activeSession = null;
                }
                // An audio watchdog may have released the stage without a
                // playback end. A completed silent reading still qualifies.
                const claimed = releaseMessage && responseScene && !responseScene.speech?.aborted &&
                    offerCandyChat(session, 'other');
                if (releaseMessage && !claimed) {
                    dispatchIcebreakerGalgameHandoff(session, releaseMessage);
                }
                dispatchIcebreakerEnded('free_text_release');
                return true;
            });
        }

        var replyText = decision.reply || getText(localeData, fallback.redirectKey);
        if (!replyText) {
            return currentNode ? setChoicePrompt(currentNode, localeData) : Promise.resolve(null);
        }
        recordFreeTextTurn(session, {
            userText: info.userText,
            action: 'respond_and_keep_options',
            topicState: decision.topicState,
            reply: replyText
        }, nodeId);
        return appendAssistantChatMessage(replyText, {
            day: day,
            nodeId: nodeId,
            fallback: 'respond_and_keep_options',
            freeText: true,
            requestId: info.requestId || ''
        }, session).then(function (message) {
            if (!didAppendChatMessage(message)) {
                if (currentNode?.clip && seatCurrent(session)) return setChoicePrompt(currentNode, localeData);
                return null;
            }
            if (decision.topicState === FREE_TEXT_TOPIC_SOFT_DERAIL) {
                setFreeTextDerailStreak(session, nodeId, 1);
            } else {
                setFreeTextDerailStreak(session, nodeId, 0);
            }
            applyAssistantTextEmotion(replyText);
            speakLine(replyText, '');
            if (activeSession !== session) return null;
            currentNode = session.dayConfig && session.dayConfig.nodes
                ? session.dayConfig.nodes[nodeId]
                : null;
            if (!currentNode) return null;
            return setChoicePrompt(currentNode, localeData, computeChoicePromptRevealDelay(replyText));
        });
    }

    function handleFreeText(detail) {
        if (!activeSession || !detail) return;
        if (activeSession.storyFields) return activeSession.respond(detail, true);
        var session = activeSession;
        if (detail.sessionId && detail.sessionId !== session.sessionId) return;
        var text = String(detail.text || '').trim();
        if (!text) return;
        if (session.releasedByFreeText) return;
        if (session.freeTextInFlight || session.choiceInFlight) return;
        if (session.dayConfig.nodes[session.nodeId]?.clip && !seatCurrent(session)) {
            // Only the pet may know about the switch. On rollback the sending
            // composer can recover its own draft using just this request id.
            if (seatScene?.session === session && window.appState?.isSwitchingCatgirl
                && detail.sessionId === session.sessionId && typeof detail.requestId === 'string') {
                seatScene.retryRequestId = detail.requestId;
            }
            return;
        }
        stopSeat(session);
        session.freeTextInFlight = true;
        var day = session.day;
        var nodeId = session.nodeId;
        var sessionId = session.sessionId;
        var localeData = session.localeData;
        var fallback = (session.dayConfig && session.dayConfig.fallback) || {};
        var requestId = detail.requestId || '';

        var node = session.dayConfig.nodes[nodeId];
        if (node?.clip) consumeChoicePrompt(node, localeData);
        var hiding = node?.clip === 1604;
        return appendChatMessage('user', text, {
            day: day,
            nodeId: nodeId,
            freeText: true,
            requestId: requestId,
            ...(hiding ? {seatLocal: true} : {})
        }).then(function (message) {
            if (!message) {
                if (activeSession === session) {
                    var restoreNode = session.dayConfig && session.dayConfig.nodes
                        ? session.dayConfig.nodes[nodeId]
                        : null;
                    if (restoreNode) setChoicePrompt(restoreNode, localeData);
                }
                return null;
            }
            if (activeSession !== session) {
                return null;
            }
            return interpretFreeTextWithLlm(session, text, {
                day: day,
                nodeId: nodeId,
                sessionId: sessionId,
                localeData: localeData,
                fallback: fallback,
                userText: text,
                requestId: requestId
            }).catch(function (error) {
                if (isIcebreakerRouteInactiveError(error)) {
                    throw error;
                }
                console.warn('[NewUserIcebreaker] free-text interpreter failed:', error);
                return fallbackFreeTextInterpretation({
                    localeData: localeData,
                    fallback: fallback
                });
            }).then(function (interpretation) {
                if (activeSession !== session || session.nodeId !== nodeId) return null;
                return applyFreeTextInterpretation(session, interpretation, {
                    day: day,
                    nodeId: nodeId,
                    sessionId: sessionId,
                    localeData: localeData,
                    fallback: fallback,
                    userText: text,
                    requestId: requestId
                });
            });
        }).then(function (result) {
            if (activeSession === session) {
                session.freeTextInFlight = false;
            }
            return result;
        }).catch(function (error) {
            console.warn('[NewUserIcebreaker] free-text handling failed:', error);
            if (activeSession === session) {
                if (isIcebreakerRouteInactiveError(error)) {
                    deactivateInactiveIcebreakerSession(session);
                    return null;
                }
                session.freeTextInFlight = false;
                var currentNode = session.dayConfig && session.dayConfig.nodes
                    ? session.dayConfig.nodes[nodeId]
                    : null;
                if (currentNode) setChoicePrompt(currentNode, localeData);
            }
            return null;
        });
    }

    function canStartFromEndState(endState, scripts) {
        if (!endState || endState.ended !== true) return false;
        if (endState.isAngryExit) return false;
        var outcome = String(endState.outcome || endState.rawReason || '');
        if (outcome !== 'complete') return false;
        var endedAt = Number(endState.endedAt || 0);
        if (endedAt && Date.now() > getEndStateTriggerDeadline(endState)) return false;
        var day = String(endState.day || '');
        if (!day || !scripts || !scripts.days || !scripts.days[day]) return false;
        if (isDayCompleted(day)) return false;
        return true;
    }

    function readPersistedAvatarGuideState() {
        var stateApi = window.NekoSevenDayTutorialState || null;
        return stateApi ? stateApi.loadState() : {};
    }

    function resolveRecentPersistedEndState() {
        var state = readPersistedAvatarGuideState();
        if (!state || typeof state !== 'object') return null;
        if (state.lastEndState && typeof state.lastEndState === 'object') {
            var persistedLastEndState = Object.assign({}, state.lastEndState);
            var lastEndedAt = Number(persistedLastEndState.endedAt || 0);
            if (lastEndedAt && Date.now() - lastEndedAt <= PERSISTED_END_WINDOW_MS) {
                return persistedLastEndState;
            }
        }
        var updatedAtMs = Date.parse(String(state.updatedAt || ''));
        if (!Number.isFinite(updatedAtMs) || Date.now() - updatedAtMs > PERSISTED_END_WINDOW_MS) {
            return null;
        }
        var skipped = Array.isArray(state.skippedRounds) ? state.skippedRounds.map(Number) : [];
        var completed = Array.isArray(state.completedRounds) ? state.completedRounds.map(Number) : [];
        var candidates = skipped.concat(completed).filter(function (round) {
            return Number.isInteger(round) && round >= 1 && round <= 7;
        });
        if (!candidates.length) return null;
        var day = Math.max.apply(Math, candidates);
        var skippedDay = skipped.indexOf(day) !== -1;
        return {
            day: day,
            ended: true,
            outcome: skippedDay ? 'skip' : 'complete',
            rawReason: skippedDay ? 'skip' : 'complete',
            isAngryExit: false,
            completed: !skippedDay,
            skipped: skippedDay,
            source: 'persisted_avatar_floating_guide_state',
            endedAt: updatedAtMs
        };
    }

    function startForDay(day, options) {
        var force = !!(options && options.force);
        var dayKey = String(day || '');
        if (!force && pendingStartDay === dayKey) return Promise.resolve(false);
        if (restoreSessionPromise) {
            return restoreSessionPromise.then(function (restored) {
                if (!force && restored && activeSession && String(activeSession.day || '') === dayKey) return true;
                if (!force && activeSession) return false;
                return startForDay(dayKey, options);
            });
        }
        var createdSession = null;
        var revision = seatRevision;
        var reactionsAtStart = seatReactions;
        pendingStartDay = dayKey;
        var firstSeat = dayKey === '1' && !!window.NekoYui15;
        var locale = currentLocale();
        return Promise.all([loadScripts(), loadLocale(locale), firstSeat ? prepareSeat(locale) : true]).then(function (results) {
            if (activeSession && !force) return false;
            var scripts = results[0];
            var localeData = results[1];
            var dayConfig = firstSeat ? scripts?.firstSeat : scripts?.days?.[dayKey];
            if (!results[2] || !dayConfig || !dayConfig.root || !dayConfig.nodes) return false;
            if (!force && isDayCompleted(dayKey)) return false;
            if (!force && firstSeat) {
                var previous = readStore()?.days?.[dayKey];
                if (previous?.seatSkipped && previous.lanlanName === resolveCharacterName()) return false;
            }
            // Scripts and translations may finish loading after the user moved on.
            if (options?.trayWait && !canResumeTrayWait(options.trayWait)) return false;
            var nextSession = {
                day: dayKey,
                dayConfig: dayConfig,
                localeData: localeData || {},
                nodeId: dayConfig.root,
                // 钉死本 session 的角色：后续选项写入用这个快照而非现取，避免中途换角色串味。
                lanlanName: resolveCharacterName(),
                sessionId: makeIcebreakerSessionId(dayKey, dayConfig)
            };
            if (firstSeat) seatScripts.set(nextSession, results[2]);
            if (firstSeat && (force || options?.replay)) nextSession.sessionId += CANDY_PREVIEW_SUFFIX;
            createdSession = nextSession;
            // A tutorial reset during script/locale loading invalidates the old map.
            if (firstSeat && !force && !readStore()?.days?.[dayKey]?.started) firstSeatPrompts.add(nextSession);
            if (dayKey === '1' && dayConfig.root === '1') {
                reactionsAtStart.set(nextSession, { nodeId: '', pending: false });
                if (!force && !readStore()?.days?.[dayKey]?.started) firstSeatPrompts.add(nextSession);
            }
            return startIcebreakerRoute(nextSession).then(function (started) {
                if (!started) return false;
                if ((options?.trayWait && !canResumeTrayWait(options.trayWait)) || !activateSession(nextSession, revision)) {
                    if (nextSession.seatSkipped) return true;
                    return endIcebreakerRoute(nextSession, 'icebreaker_start_cancelled').then(function () { return false; });
                }
                clearPendingGuideEndStateDay(dayKey);
                return deliverNode(dayConfig.root).then(function (delivered) {
                    if (delivered || nextSession.seatSkipped) return true;
                    if (activeSession === nextSession) {
                        activeSession = null;
                    }
                    return endIcebreakerRoute(nextSession, 'icebreaker_start_append_failed').then(function () {
                        return false;
                    });
                });
            });
        }).then(function (result) {
            clearPendingStartDay(dayKey);
            return result;
        }).catch(function (error) {
            console.warn('[NewUserIcebreaker] start failed:', error);
            if (isIcebreakerRouteInactiveError(error) && createdSession) {
                deactivateInactiveIcebreakerSession(createdSession);
            } else if (createdSession && seatScene?.session === createdSession) {
                interruptSeat();
            }
            clearPendingStartDay(dayKey);
            return false;
        });
    }

    function startFromEndState(endState) {
        return loadScripts().then(function (scripts) {
            if (!canStartFromEndState(endState, scripts)) {
                return false;
            }
            if (day1TrayWait?.endState === endState && day1TrayWait.cancelled) return false;
            var wait = day1TrayWait?.endState === endState && day1TrayWait.pausedMs ? day1TrayWait : null;
            if (wait && !canResumeTrayWait(wait)) return false;
            return startForDay(String(endState.day || ''), {
                force: false, trayWait: wait, replay: endState.replay === true || endState.source === 'manual'
            });
        });
    }

    function getEndStateTriggerDeadline(endState) {
        var endedAt = Number(endState && endState.endedAt || 0);
        var pausedMs = day1TrayWait?.endState === endState ? day1TrayWait.pausedMs : 0;
        return (endedAt || Date.now()) + TRIGGER_WINDOW_MS + pausedMs;
    }

    function startFromEndStateWhenTutorialIdle(endState) {
        if (!endState) return Promise.resolve(false);
        if (isTutorialBlockingIcebreaker()) {
            // The Day 1 systray intro is a user-controlled modal; keep the guide end state until it closes.
            if (!isDay1SystrayIntroBlockingIcebreaker() && Date.now() >= getEndStateTriggerDeadline(endState)) return Promise.resolve(false);
            return new Promise(function (resolve) {
                window.setTimeout(resolve, TUTORIAL_IDLE_RETRY_MS);
            }).then(function () {
                return startFromEndStateWhenTutorialIdle(endState);
            });
        }
        return Promise.resolve(startFromEndState(endState));
    }

    function attemptStartFromGuideEndState(endState, pendingDay) {
        if (!endState) return Promise.resolve(false);
        var dayKey = String(pendingDay || endState.day || '');
        if (activeSession) return Promise.resolve(true);
        if (pendingGuideEndState !== endState) return Promise.resolve(true);
        if (dayKey && String(pendingGuideEndState.day || '') !== dayKey) return Promise.resolve(true);
        if (pendingGuideEndStartPromise) return pendingGuideEndStartPromise;
        pendingGuideEndStartPromise = startFromEndStateWhenTutorialIdle(endState).then(function (started) {
            if (!started) {
                clearPendingGuideEndStateDay(pendingDay);
                dispatchIcebreakerEnded('start_failed');
            }
            return started;
        }).catch(function (error) {
            console.warn('[NewUserIcebreaker] deferred start failed:', error);
            clearPendingGuideEndStateDay(pendingDay);
            dispatchIcebreakerEnded('start_failed');
            return false;
        }).then(function (started) {
            pendingGuideEndStartPromise = null;
            return started;
        });
        return pendingGuideEndStartPromise;
    }

    function synthesizeEndStateFromEvent(eventType, detail) {
        var normalizedDetail = detail && typeof detail === 'object' ? detail : {};
        var day = normalizedDetail.day;
        var outcome = '';
        if (eventType === 'neko:avatar-floating-guide-complete') {
            outcome = 'complete';
        } else if (eventType === 'neko:tutorial-completed' && normalizedDetail.page === 'home') {
            outcome = 'complete';
        }
        if (!day || !outcome) return null;
        var rawReason = String(normalizedDetail.rawReason || normalizedDetail.reason || outcome || '').trim().toLowerCase();
        if (!rawReason) rawReason = outcome;
        return {
            day: day,
            ended: true,
            outcome: outcome,
            rawReason: rawReason,
            isAngryExit: rawReason === 'angry_exit',
            completed: outcome === 'complete',
            skipped: outcome === 'skip',
            source: eventType || 'tutorial_event',
            endedAt: Date.now()
        };
    }

    function resolveLatestEndState(detail, eventType) {
        var normalizedDetail = detail && typeof detail === 'object' ? detail : {};
        return normalizedDetail.endState
            || synthesizeEndStateFromEvent(eventType, normalizedDetail)
            || window.avatarFloatingGuideEndState
            || normalizedDetail;
    }

    function handleGuideEndEvent(event) {
        var detail = event && event.detail ? event.detail : {};
        var eventType = event && event.type ? String(event.type) : '';
        var endState = resolveLatestEndState(detail, eventType);
        // Only the live first meeting continues at the couch. Later lessons
        // have their own endings, and a replay never starts a conversation.
        if (detail.yui15 && (detail.replay || Number(endState?.day) !== 1 || !window.NekoYui15)) return;
        if (
            !endState
            || endState.isAngryExit === true
            || String(endState.outcome || endState.rawReason || '') !== 'complete'
        ) {
            return;
        }
        var pendingDay = markPendingStartFromEndState(endState);
        var wait = day1TrayWait;
        if (detail.yui15 && wait && !wait.framing && window.Yui15Seat?.prepare && canResumeTrayWait(wait)) {
            // Both completion events run in one task. Let the previous chat
            // placement close before taking the meeting's separate position.
            wait.framing = new AbortController();
            Promise.resolve().then(function () {
                if (!wait.framing.signal.aborted && canResumeTrayWait(wait)) {
                    window.Yui15Seat.prepare(wait.framing.signal);
                }
            }).catch(function () { wait.framing.abort(); });
        }
        window.setTimeout(function () {
            attemptStartFromGuideEndState(endState, pendingDay);
        }, 500);
    }

    function bootstrapFromRecentEndState() {
        // 不从「教程已经结束」的历史启动新破冰；只恢复本地明确保存为
        // started-but-incomplete 的破冰节点。旧 route 可能已被 pagehide 提前结束，
        // 因此它只用于优先匹配节点，不能作为是否恢复的硬前提。
        if (!isManagedDesktopReload() || !hasIncompleteStoredSession()) return false;
        var tutorialIdlePromise = new Promise(function (resolve) {
            window.setTimeout(resolve, TUTORIAL_IDLE_RETRY_MS);
        }).then(function waitForTutorialIdle() {
            if (!isTutorialBlockingIcebreaker()) return true;
            return new Promise(function (resolve) {
                window.setTimeout(resolve, TUTORIAL_IDLE_RETRY_MS);
            }).then(waitForTutorialIdle);
        });
        return restoreInterruptedSession(tutorialIdlePromise);
    }

    window.addEventListener('neko:avatar-floating-guide-complete', handleGuideEndEvent);
    window.addEventListener('neko:tutorial-completed', handleGuideEndEvent);
    window.addEventListener('neko:day1-systray-intro-closed', function (event) {
        if (!pendingGuideEndState) return;
        var detail = event && event.detail;
        var wait = day1TrayWait;
        // Pause only for time actually spent in this guide's modal, and only
        // if the modal opened while the original trigger was still fresh.
        if (wait && !wait.pausedMs && detail?.source === 'day1_systray_intro'
            && detail.endState === wait.endState && detail.openedAt >= wait.endState.endedAt
            && detail.openedAt <= wait.endState.endedAt + TRIGGER_WINDOW_MS) {
            wait.pausedMs = Math.max(0, Date.now() - detail.openedAt);
        }
        attemptStartFromGuideEndState(pendingGuideEndState, String(pendingGuideEndState.day || ''));
    });
    window.addEventListener('neko:avatar-interaction-sent', invalidateTrayWait);
    window.addEventListener('neko:tutorial-started', invalidateTrayWait);
    window.addEventListener('neko-assistant-turn-start', invalidateTrayWait);
    window.addEventListener('neko:cross-window-user-activity', function (event) {
        if (event.detail?.kind === 'conversation') invalidateTrayWait();
    });
    window.addEventListener('pagehide', function () {
        invalidateTrayWait();
        endIcebreakerRouteOnPageExit('icebreaker_pagehide');
    });
    window.addEventListener('beforeunload', function () {
        invalidateTrayWait();
        endIcebreakerRouteOnPageExit('icebreaker_beforeunload');
    });
    window.addEventListener('unload', function () {
        endIcebreakerRouteOnPageExit('icebreaker_unload');
    });
    window.addEventListener('neko:icebreaker-choice-selected', function (event) {
        handleChoice(event && event.detail);
    });
    window.addEventListener('neko:icebreaker-free-text-submitted', function (event) {
        handleFreeText(event && event.detail);
    });
    // Per-clip lifetime checks do not run while waiting for a reply.
    window.addEventListener('neko:voice-session-started', interruptSeat);
    window.addEventListener('neko:tutorial-started', interruptSeat);
    window.addEventListener('neko:yui15-finale-started', interruptSeat);
    window.addEventListener('neko:theater-before-draft', interruptSeat);
    window.addEventListener('neko:yui15-seat-interrupt', interruptSeat);
    ['neko:theater-stage', 'neko:action-scope-changed'].forEach(function (type) {
        window.addEventListener(type, function () {
            if (seatScene && seatUnavailable()) interruptSeat();
        });
    });
    window.addEventListener('neko-character-switch-settled', function () {
        invalidateTrayWait();
        var session = activeSession;
        if (!session) return;
        // A spoken reply owns completion even before the route ends or
        // after an off-topic reply has dismissed the seat scene.
        if (session.lanlanName === resolveCharacterName() &&
            (session.releasedByFreeText || (seatScene?.session === session && seatScene.returning))) return;
        if (!seatCurrent(session)) return interruptSeat();
        // A failed switch can restore a composer snapshot taken after it
        // consumed an answer but before the question could be rebound.
        if (seatScene?.session !== session || !seatScene.prompt || seatScene.returning || seatScene.responding
            || session.choiceInFlight || session.freeTextInFlight) return;
        var node = session.dayConfig.nodes[session.nodeId];
        if (node?.clip === 1601 || node?.clip === 1604) {
            // A question may still be speaking. Reuse its original reveal clock.
            var playing = seatScene.playingQuestion;
            var delay = playing ? playing.deadline - Date.now() : 0;
            void setChoicePrompt(node, session.localeData, delay, false, playing?.playback);
        }
    });
    window.addEventListener('neko-assistant-turn-start', function (event) {
        // Each displayed icebreaker line also announces its own compact caption.
        if (event.detail?.source !== SOURCE) interruptSeat();
    });
    window.addEventListener('neko:new-user-icebreaker-reset', function () {
        interruptSeat();
        seatReactions = new WeakMap();
        broadcastIcebreakerClearChoicePromptSource(SOURCE, 'new-user-icebreaker-reset');
    });
    // 立即占用恢复协调槽；真正读取/展示仍会等待教程空闲和页面配置。
    bootstrapFromRecentEndState();

    window.newUserIcebreaker = {
        start: function (day) {
            return startForDay(day || 1, { force: true });
        },
        startFromEndState: startFromEndState,
        startStory,
        speak: speakViaProjectTts,
        getActiveSession: function () {
            if (activeSession?.storyFields) {
                const {sessionId, lanlanName, day, nodeId} = activeSession;
                return {sessionId, lanlanName, day, nodeId};
            }
            return activeSession ? Object.assign({}, activeSession) : null;
        }
    };

    window.NekoNewUserIcebreakerState = {
        readStore: readStore,
        hasCompletedDay: isDayCompleted,
        isPeriodActive: isPeriodActive
    };
})();
