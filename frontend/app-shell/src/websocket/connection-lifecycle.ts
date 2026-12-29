import type { Payload } from './types';
import type { WebSocketServices } from './services';
import { createMessageDispatcher } from './message-dispatcher';

export function initConnectionLifecycle(services: WebSocketServices): void {
    const { window, mod, S, C } = services;
    const {
        SETTINGS_SYNC_GATE_TIMEOUT_MS, waitForConversationLanguageHydration, getWebSocketCharacterName,
        refreshCoreApiCapability, getExplicitConversationLanguageForCurrentCharacter,
        getConversationLanguageForCurrentCharacter, hydrateConversationLanguage,
        syncProactiveVisionConsent, _syncClearedLanguageToBackend, _syncRenderLanguageToBackend,
    } = services.settings;
    const { cancelPendingMusicCommand } = services.music;
    const { _sendVisitBind } = services.visit;
    const {
        mergeActiveTasksSnapshot, scheduleAgentTaskReconciliation, emitAgentTasksUpdated,
    } = services.agentTasks;
    const {
        isGoodbyeUiSuppressed, patchSessionControls, textSendButton, textInputBox, screenshotButton,
    } = services.controls;
    const { announceCaptureBridgeStatus, reannounceCaptureBridgeWhenReady } = services.captureCodec;
    const {
        _resetGreetingCheckRetry, _markGreetingCheckPending, _sendGreetingCheckIfReady,
        sendStartupGreetingReleaseRequest,
    } = services.greeting;
    const { syncGameWindowStateOnWsConnect } = services.gameRoutes;
    const { removeExternalAsrPreview, clearLocalAsrPreparingNotice } = services.voice;
    const {
        clearAssistantLifecycleOnDisconnect, ensureAssistantTurnStarted,
        clearPendingAssistantTurnStart,
    } = services.assistant;
    const dispatchMessage = createMessageDispatcher(services, ensureWebSocketOpen);

    let _characterNameWaitAttempts = 0;
    let _characterNameWaitLastLogAt = 0;
    // ========================  Convenience helpers  ========================

    /** Check whether the WebSocket is open */
    mod.isOpen = function () {
        return S.socket && S.socket.readyState === WebSocket.OPEN;
    };

    /**
     * Wait for the WebSocket to reach OPEN state.
     *   - Already OPEN  -> resolves immediately
     *   - CONNECTING     -> waits via addEventListener('open')
     *   - CLOSED/CLOSING -> cancels queued auto-reconnect, calls connectWebSocket(), waits
     * @param {number} timeoutMs  timeout in ms (default 5000)
     * @returns {Promise<void>}
     */
    function ensureWebSocketOpen(timeoutMs = 5000) {
        // Settings-sync gate: toggling independent ASR publishes its in-flight
        // settings POST as S.pendingSettingsSyncPromise (app-audio-capture.js).
        // Every start_session send awaits ensureWebSocketOpen() first, and the
        // backend reads the SERVER-persisted independentAsrEnabled value at
        // session start (asr_runtime.py _start_independent_asr_if_enabled), so
        // waiting here closes the race where the first voice session after the
        // toggle silently used the previous route. The wait is bounded and the
        // gated promise never rejects (syncSettingsToServer swallows errors).
        var pendingSync = S.pendingSettingsSyncPromise;
        if (pendingSync && typeof pendingSync.then === 'function') {
            return Promise.race([
                pendingSync.catch(function () { /* gate must never reject */ }),
                new Promise(function (resolve) { setTimeout(resolve, SETTINGS_SYNC_GATE_TIMEOUT_MS); })
            ]).then(function () {
                return ensureWebSocketOpenNow(timeoutMs);
            }).then(waitForConversationLanguageHydration);
        }
        return ensureWebSocketOpenNow(timeoutMs).then(waitForConversationLanguageHydration);
    }

    function ensureWebSocketOpenNow(timeoutMs: number) {
        return new Promise<void>(function (resolve, reject) {
            if (S.socket && S.socket.readyState === WebSocket.OPEN) {
                return resolve();
            }

            var settled = false;
            var timer: ReturnType<typeof setTimeout> | null = null;
            var characterNameWaitTimer: ReturnType<typeof setTimeout> | null = null;
            var socketPollTimer: ReturnType<typeof setTimeout> | null = null;

            var clearAutoReconnectTimer = function () {
                if (S.autoReconnectTimeoutId) {
                    clearTimeout(S.autoReconnectTimeoutId);
                    S.autoReconnectTimeoutId = null;
                }
            };

            var settle = function (error?: Error) {
                if (settled) return;
                settled = true;
                if (timer) { clearTimeout(timer); timer = null; }
                if (characterNameWaitTimer) { clearTimeout(characterNameWaitTimer); characterNameWaitTimer = null; }
                if (socketPollTimer) { clearTimeout(socketPollTimer); socketPollTimer = null; }
                clearAutoReconnectTimer();
                // 这次 ensureWebSocketOpen 已结束，归零退避状态，避免下次调用继承旧 attempts
                // 让退避一上来又是 ~2s 的 stale 节奏。
                _characterNameWaitAttempts = 0;
                _characterNameWaitLastLogAt = 0;
                if (error) reject(error);
                else resolve();
            };

            // Timeout
            timer = setTimeout(function () {
                settle(new Error(window.t ? window.t('app.websocketNotConnectedError') : 'WebSocket未连接'));
            }, timeoutMs);

            // Attach listener to current or future socket
            var attachOpenListener = function (ws: WebSocket) {
                if (!ws || settled) return;
                if (ws.readyState === WebSocket.OPEN) {
                    settle(); return;
                }
                if (ws.readyState === WebSocket.CONNECTING) {
                    ws.addEventListener('open', function () { settle(); }, { once: true });
                    ws.addEventListener('error', function () { /* wait for new socket */ }, { once: true });
                    return;
                }
                // CLOSING / CLOSED -- fall through to polling
            };

            if (S.socket && S.socket.readyState === WebSocket.CONNECTING) {
                attachOpenListener(S.socket);
            } else if (S.isSwitchingCatgirl) {
                // 切换期间 handleCatgirlSwitch 独家负责新建 socket（close → sleep → connect）。
                // 如果这里也发起 connectWebSocket，会和 handleCatgirlSwitch 的 connect 双重重连：
                // 前一个新 socket 被后一个覆盖变成孤儿，polling 被迫重绑，5s 超时即报
                // "WebSocket not connected"。改为仅靠下面的 polling 等新 socket 就位。
            } else {
                // socket does not exist or CLOSED/CLOSING -> rebuild
                clearAutoReconnectTimer();
                var connectWhenCharacterNameReady = function () {
                    if (settled) return;
                    if (getWebSocketCharacterName() !== null) {
                        connectWebSocket();
                        return;
                    }
                    _characterNameWaitAttempts += 1;
                    var waitNow = Date.now();
                    if (!_characterNameWaitLastLogAt || waitNow - _characterNameWaitLastLogAt >= 5000) {
                        console.warn('[WebSocket] lanlan_name not ready, waiting for page config');
                        _characterNameWaitLastLogAt = waitNow;
                    }
                    characterNameWaitTimer = setTimeout(function () {
                        characterNameWaitTimer = null;
                        connectWhenCharacterNameReady();
                    }, Math.min(3000, 500 + Math.min(_characterNameWaitAttempts, 6) * 250));
                };
                connectWhenCharacterNameReady();
            }

            // Polling fallback: track socket reference; re-attach when replaced
            var lastAttachedWs: WebSocket | null = null;
            var scheduleSocketPoll = function (delay: number) {
                if (settled) return;
                socketPollTimer = setTimeout(function () {
                    socketPollTimer = null;
                    waitForNewSocket();
                }, delay);
            };
            var waitForNewSocket = function () {
                if (settled) return;
                if (S.socket) {
                    if (S.socket !== lastAttachedWs) {
                        lastAttachedWs = S.socket;
                        attachOpenListener(S.socket);
                    }
                    if (!settled) {
                        scheduleSocketPoll(S.socket.readyState === WebSocket.CONNECTING ? 200 : 50);
                    }
                } else {
                    scheduleSocketPoll(50);
                }
            };
            scheduleSocketPoll(10);
        });
    }
    mod.ensureWebSocketOpen = ensureWebSocketOpen;
    mod.refreshCoreApiCapability = refreshCoreApiCapability;

    // ========================  connectWebSocket  ========================

    // Stamp the frontend's authoritative independent-ASR toggle onto every
    // outgoing start_session payload. The bounded settings-sync gate in
    // ensureWebSocketOpen() is best-effort only: when the settings POST fails
    // or is still in flight past the bound, the backend would read a stale
    // persisted independentAsrEnabled at session start. Carrying the toggle in
    // the start_session handshake lets the backend override that read for this
    // session (websocket_router -> asr_runtime.set_independent_asr_handshake).
    // Wrapping send() at socket creation is the single seam that covers every
    // start_session send site, including the ones in app-buttons.js.
    //
    // Hydration gate, two parts, BOTH required (Codex P2). S.settingsHydrated
    // means "some authoritative settings event happened" — but it also flips on
    // any unrelated user preference change (settings popup, subtitle toggle,
    // chat-window translate toggle), which says nothing about the ASR value.
    // S.independentAsrAuthoritative is the per-key half: set only by a merged
    // server GET, an explicit independent-ASR toggle, or a cross-window ASR
    // flip. Before both hold — fresh browser profile, an early start_session
    // racing the still-pending GET, or a permanently failing GET plus one
    // unrelated setting change — S.independentAsrEnabled is just the boot
    // default false, and stamping it would override the
    // backend's persisted true. Omit the field instead: websocket_router
    // forwards an absent field as None and set_independent_asr_handshake
    // falls back to the persisted setting (pinned by
    // test_start_session_handshake_missing_falls_back_to_persisted). If the
    // GET fails permanently the field simply stays omitted and the backend's
    // persisted value keeps governing — the correct fallback.
    //
    // Core capability is intentionally NOT folded into this payload. Another
    // window may switch to a capable Core while this window still has a stale
    // false capability cache. The handshake always carries the authoritative
    // user preference; the backend applies the current Core capability as the
    // final routing guard.
    function attachStartSessionHandshake(ws: WebSocket) {
        var rawSend = ws.send.bind(ws);
        ws.send = function (data) {
            if (typeof data === 'string' && /start_session|pause_session|end_session/.test(data)) {
                try {
                    var msg = JSON.parse(data);
                    var handshakeStamped = false;
                    if (msg && ['start_session', 'pause_session', 'end_session'].indexOf(msg.action) !== -1) {
                        // Low-frequency diagnostics: send only bundled script names and
                        // line numbers, never a full stack, URL, or user message.
                        try {
                            var sites = String(new Error().stack || '')
                                // Keep the server's app-*.js allowlist when the contact point is in a versioned shell bundle.
                                .replace(/neko-(pet|chat)-shell\.iife\.js(?:\?v=[\w.-]+)?(?=:\d+:\d+)/g, 'app-$1-shell.js')
                                .match(/app-[a-z-]+\.js:\d{1,6}:\d{1,6}/g);
                            if (sites) {
                                msg.lifecycle_trace = sites.slice(0, 4).join(';');
                                handshakeStamped = true;
                            }
                        } catch (_) { /* Diagnostics must not prevent sending. */ }
                    }
                    if (msg && msg.action === 'start_session' && S.settingsHydrated === true && S.independentAsrAuthoritative === true) {
                        msg.independent_asr_enabled = S.independentAsrEnabled === true;
                        handshakeStamped = true;
                    }
                    if (msg && msg.action === 'start_session' && S.settingsHydrated === true && S.voiceInputResourceOptimizationAuthoritative === true) {
                        msg.voice_input_resource_optimization_enabled = S.voiceInputResourceOptimizationEnabled !== false;
                        handshakeStamped = true;
                    }
                    if (msg && msg.action === 'start_session' && S.settingsHydrated === true
                            && S.independentAsrProviderPreferenceAuthoritative === true) {
                        msg.independent_asr_provider_preference =
                            S.independentAsrProviderPreference === 'faster_whisper'
                                ? 'faster_whisper' : 'auto';
                        handshakeStamped = true;
                    }
                    if (msg && msg.action === 'start_session') {
                        var explicitLanguage = typeof getExplicitConversationLanguageForCurrentCharacter === 'function'
                            ? getExplicitConversationLanguageForCurrentCharacter()
                            : '';
                        var renderLanguage = typeof getConversationLanguageForCurrentCharacter === 'function'
                            ? getConversationLanguageForCurrentCharacter()
                            : '';
                        if (explicitLanguage) {
                            msg.language = explicitLanguage;
                            handshakeStamped = true;
                        }
                        if (renderLanguage) {
                            msg.render_language = renderLanguage;
                            handshakeStamped = true;
                        }
                    }
                    if (handshakeStamped) {
                        data = JSON.stringify(msg);
                    }
                } catch (e) {
                    // Non-JSON text frames pass through untouched.
                }
            }
            return rawSend(data);
        };
    }

    // Pull the backend VMC state after the chat socket connects, so a page that
    // missed the one-shot vmc_state_changed broadcast still starts sampling.
    // The status probe is a plain fetch on purpose: calling into the lazy
    // facade would pull in the full sender on every VRM page, defeating the
    // loader's "no VMC work until someone enables it" contract. Only a backend
    // that reports enabled is worth waking the sender for.
    var _vmcConnectSyncRetryArmed = false;

    function _syncVmcStateOnConnect() {
        if (!window.vrmVmcSender
            || typeof window.vrmVmcSender.syncStatusFromBackend !== 'function') {
            // vrm-vmc-loader.js 要等 three-ready 之后才开始拉取，聊天 WS 的
            // onopen 有可能先到。此时不能直接放弃：本次连接周期会永远错过
            // 恢复窗口。挂一次性监听，等 VRM 模块就绪事件再补一次探测。
            // 非 VRM 页面不会加载门面，事件也不会来，监听器随页面闲置。
            //
            // 标志是模块级的，监听器也只挂一份：门面是全局单例，重连期间
            // 再挂一份只会对同一个门面重复探测，并让 once 监听器随重连累积。
            // 待补的那一次探测由已挂的监听器负责，因此这里直接返回。
            if (!_vmcConnectSyncRetryArmed) {
                _vmcConnectSyncRetryArmed = true;
                var retryWhenFacadeReady = function () {
                    // 先清标志再重入：若门面仍未就绪，重入会重新挂一次监听，
                    // 否则这条恢复路径在本页面剩余生命周期内彻底失效。
                    _vmcConnectSyncRetryArmed = false;
                    window.removeEventListener('vrm-modules-ready', retryWhenFacadeReady);
                    window.removeEventListener('vrm-modules-failed', retryWhenFacadeReady);
                    _syncVmcStateOnConnect();
                };
                window.addEventListener('vrm-modules-ready', retryWhenFacadeReady, { once: true });
                window.addEventListener('vrm-modules-failed', retryWhenFacadeReady, { once: true });
            }
            return;
        }
        fetch('/api/vmc/status', { credentials: 'same-origin' })
            .then(function (response) {
                return response.ok ? response.json() : null;
            })
            .then(function (data) {
                if (!data || data.success === false || data.enabled !== true) return;
                // Already sampling: syncStatusFromBackend() is idempotent, but
                // skipping avoids a redundant status round-trip per reconnect.
                if (window.__NEKO_VMC_ACTIVE__ === true) return;
                return window.vrmVmcSender.syncStatusFromBackend();
            })
            .catch(function (error) {
                console.warn('[VMC] connect-time state sync failed:', error);
            });
    }

    function connectWebSocket() {
        const currentCharacterName = getWebSocketCharacterName();
        // 进入 connectWebSocket 即意味着"当前已经在主动重连"，排队中的 auto-reconnect 不再需要。
        // 切换档案时 Chat 窗口曾出现这样的 stale 序列：handleCatgirlSwitch 刚 connect 的新代理被
        // 旧 WS 生命周期的 CLOSED IPC 误触发 close，onclose 排了一个 3s auto-reconnect；紧接着
        // READY IPC 让代理变 OPEN 恢复正常，但 3s 到期后这个 stale 定时器又跑一次 connectWebSocket，
        // 产出一个永远停在 CONNECTING 的僵尸代理，直接复现 "Start failed: WebSocket not connected"。
        if (S.autoReconnectTimeoutId) {
            clearTimeout(S.autoReconnectTimeoutId);
            S.autoReconnectTimeoutId = null;
        }
        // 仅在字段未注入（null）时退避等待；空串是合法"当前没有角色"，按下面正常 encode 走。
        if (currentCharacterName === null) {
            _characterNameWaitAttempts += 1;
            var waitNow = Date.now();
            if (!_characterNameWaitLastLogAt || waitNow - _characterNameWaitLastLogAt >= 5000) {
                console.warn('[WebSocket] lanlan_name not injected yet, waiting for page config');
                _characterNameWaitLastLogAt = waitNow;
            }
            S.autoReconnectTimeoutId = setTimeout(
                connectWebSocket,
                Math.min(3000, 500 + Math.min(_characterNameWaitAttempts, 6) * 250)
            );
            return;
        }
        _characterNameWaitAttempts = 0;
        _characterNameWaitLastLogAt = 0;
        const role = window.nekoWindowRole;
        if (role?.pinnedName && (!role.pinnedUid || !currentCharacterName || role.leaving)) return;
        var protocol = window.location.protocol === 'https:' ? 'wss' : 'ws';
        // 对 lanlan_name 做 percent-encode：WebSocket.url 会把非 ASCII 字符（中文角色名）
        // 编成 %XX，下面幂等守卫用 S.socket.url === wsUrl 比对，两侧编码口径必须一致，
        // 否则中文名时守卫永远失败、造不出真正的幂等。
        var wsUrl = protocol + '://' + window.location.host + '/ws/' + encodeURIComponent(currentCharacterName) + '?caps=task_outcome,spoken_delta';
        if (role?.pinnedName) wsUrl += '&character_uid=' + encodeURIComponent(role.pinnedUid);
        // Terminal identity (tid/pid) for multi-terminal input control; fixed per
        // page load so the idempotency check below still compares equal URLs.
        if (window.nekoTerminalControl) wsUrl += '&' + window.nekoTerminalControl.urlQuery();

        // 幂等兜底：如果当前 socket 已经 OPEN 且指向同一个 URL，说明有 stale 路径
        // （比如 Chat 窗口里被误触发 onclose 排队的 auto-reconnect）到了这一步。
        // 此时再 new WebSocket 等同于主动造一个僵尸 socket：旧的 OPEN 失去引用、
        // 新的在 CONNECTING 里干等（Chat 代理不会再收 READY）。直接跳过即可。
        if (S.socket && S.socket.readyState === WebSocket.OPEN && S.socket.url === wsUrl) {
            return;
        }
        if (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.clearSpokenState === 'function') {
            window.AssistantTurnPipeline.clearSpokenState();
        }
        // A queued proactive/plugin dispatch belongs to the connection and
        // character that created it. Invalidate both asynchronous playback
        // stages before replacing that scope.
        if (typeof window.cancelPendingMusicMediaReady === 'function') {
            window.cancelPendingMusicMediaReady();
        }
        if (typeof window.cancelQueuedMusicDispatch === 'function') {
            window.cancelQueuedMusicDispatch();
        }
        // A toolkit play of the old connection may still be waiting out the
        // cross-window arbitration timers (handleMusicCommandResponse).
        cancelPendingMusicCommand();

        S._conversationLanguageHydration = hydrateConversationLanguage(currentCharacterName);
        // 新连接重置模型就绪标志，等待模型重新加载
        S._modelReady = false;

        console.log(window.t('console.websocketConnecting'), currentCharacterName, window.t('console.websocketUrl'), wsUrl);
        window.nekoBrowserPairing?.reset();
        services.life.reset();
        S.socket = new WebSocket(wsUrl);
        if (window.nekoVoiceCaptureReadiness) window.nekoVoiceCaptureReadiness.reset();
        attachStartSessionHandshake(S.socket);
        var _thisSocket = S.socket; // 闭包捕获，供 onclose 判断是否已被替换

        // ---- onopen ----
        S.socket.onopen = function () {
            if (S.socket !== _thisSocket) return;
            services.life.sync(_thisSocket);
            // Discard cached builtin activity from any previous connection so a task whose
            // `ended` event was missed while disconnected cannot be resurrected after reconnect,
            // then restore any currently active occupations from the backend snapshot without
            // overwriting fresher live WebSocket events.
            window._agentBuiltinActivity = {};
            window._agentBuiltinActivities = Object.create(null);
            window._agentBuiltinActivitySeen = Object.create(null);
            window._agentBuiltinActivityEpoch = (window._agentBuiltinActivityEpoch || 0) + 1;
            const agentWarmupEpoch = window._agentBuiltinActivityEpoch;
            // A desktop proxy may reopen in place. The character can also change
            // before the socket is replaced, while an old response is in flight.
            const isCurrentAgentWarmup = () => S.socket === _thisSocket
                && _thisSocket.readyState === WebSocket.OPEN
                && window._agentBuiltinActivityEpoch === agentWarmupEpoch
                && getWebSocketCharacterName() === currentCharacterName;
            if (typeof fetch === 'function') {
                fetch('/api/agent/builtin/activity')
                    .then(function (r) { return r && r.ok ? r.json() : null; })
                    .then(function (payload) {
                        if (!isCurrentAgentWarmup()) return;
                        if (!payload || !Array.isArray(payload.activity)) return;
                        var seen = window._agentBuiltinActivitySeen || Object.create(null);
                        payload.activity.forEach(function (item: Payload) {
                            if (!item || !item.group || item.state !== 'started') return;
                            if (seen[item.group]) return;
                            if (item.commission_id != null && seen[item.group + '\0' + String(item.commission_id)]) return;
                            if (!window._agentBuiltinActivity) window._agentBuiltinActivity = {};
                            if (!window._agentBuiltinActivities) window._agentBuiltinActivities = Object.create(null);
                            if (item.group === 'browser') {
                                var groupMap = window._agentBuiltinActivities[item.group];
                                if (!groupMap) {
                                    groupMap = Object.create(null);
                                    window._agentBuiltinActivities[item.group] = groupMap;
                                }
                                if (item.commission_id != null) {
                                    groupMap[item.commission_id] = item;
                                }
                            }
                            if (!window._agentBuiltinActivity[item.group]) {
                                window._agentBuiltinActivity[item.group] = item;
                            }
                        });
                    })
                    .catch(function () { });
            }
            // 连接断开期间挂起的问话不会补发：连上时读一次现在还在等的。
            if (window.NekoPowerAsk) { try { window.NekoPowerAsk.sync(); } catch (_) {} }
            // session_ended_by_server latches suppressAssistantStreamUntilNextSession
            // so late chunks of the ended session are dropped; only session_started
            // used to clear it. A fresh socket (reconnect, or the character switch
            // path that sets _pendingGreetingSwitch) can be served by a text session
            // the backend reuses without sending session_started — e.g. the greeting
            // on an existing OmniOfflineClient — so its replies would be dropped
            // forever. Clear the latch here: the old socket's late frames are already
            // rejected by the `S.socket !== _thisSocket` guard in onmessage, and on
            // the same socket (no new onopen) the latch still holds until
            // session_started.
            S.suppressAssistantStreamUntilNextSession = false;
            if (window.nekoReplyTail) window.nekoReplyTail.reset();
            announceReplyTailCapability();
            if (window.appSettings) syncProactiveVisionConsent();
            console.log(window.t('console.websocketConnected'));
            // The state module publishes read errors; reconnect must remain usable.
            window.appChatAvatarState?.refresh('reconnect')?.catch?.(() => {});
            void window.appUserAvatar?.refresh();

            if (S._conversationLanguageClearPending) {
                var pendingLanguageClear = S._conversationLanguageClearPending;
                if (pendingLanguageClear.characterName === getWebSocketCharacterName()) {
                    _syncClearedLanguageToBackend(
                        getConversationLanguageForCurrentCharacter(),
                        pendingLanguageClear.characterName
                    );
                } else {
                    S._conversationLanguageClearPending = null;
                }
            }

            window.dispatchEvent(new CustomEvent('voice-input-socket-open', {
                detail: { socket: _thisSocket }
            }));

            // 串门：先 visit_bind（index.html 与 chat.html 都发；未绑定的连接收不到任何串门消息）
            void _sendVisitBind(_thisSocket);

            // Recover a VMC enable that happened while this page was away.
            // vmc_state_changed is a one-shot broadcast, so a plugin enabling
            // VMC before the page loaded (or during a reconnect gap) would
            // otherwise leave the UDP sender running with no frame source.
            _syncVmcStateOnConnect();

            // Warm up Agent snapshot once websocket is ready.
            Promise.all([
                fetch('/api/agent/health').then(function (r) { return r.ok; }).catch(function () { return false; }),
                fetch('/api/agent/flags').then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }),
                fetch('/api/agent/state').then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; })
            ]).then(function (results) {
                if (!isCurrentAgentWarmup()) return;
                var healthOk = results[0];
                var flagsResp = results[1];
                var stateResp = results[2];

                if (flagsResp && flagsResp.success) {
                    window._agentStatusSnapshot = {
                        server_online: !!healthOk,
                        analyzer_enabled: !!flagsResp.analyzer_enabled,
                        flags: flagsResp.agent_flags || {},
                        agent_api_gate: flagsResp.agent_api_gate || {},
                        capabilities: (window._agentStatusSnapshot && window._agentStatusSnapshot.capabilities) || {},
                        updated_at: new Date().toISOString()
                    };
                    if (window.agentStateMachine && typeof window.agentStateMachine.updateCache === 'function') {
                        var warmFlags = flagsResp.agent_flags || {};
                        warmFlags.agent_enabled = !!flagsResp.analyzer_enabled;
                        window.agentStateMachine.updateCache(!!healthOk, warmFlags);
                    }
                }
                // Restore active tasks from state snapshot (covers page refresh / reconnect)
                if (stateResp && stateResp.success && stateResp.snapshot) {
                    const curName = currentCharacterName;
                    var activeTasks = stateResp.snapshot.active_tasks || [];
                    var filteredTasks = curName
                        ? activeTasks.filter(function (t: Payload) { return !t.lanlan_name || t.lanlan_name === curName; })
                        : activeTasks;
                    mergeActiveTasksSnapshot(filteredTasks, curName);
                    scheduleAgentTaskReconciliation();
                    var tasks = Array.from(window._agentTaskMap.values());
                    var hasRunning = tasks.some(function (t) { return t.status === 'running' || t.status === 'queued' || t.status === 'waiting_user'; });
                    if (tasks.length > 0 && window.AgentHUD && typeof window.AgentHUD.updateAgentTaskHUD === 'function') {
                        window.AgentHUD.showAgentTaskHUD();
                        window.AgentHUD.updateAgentTaskHUD({
                            success: true, tasks: tasks,
                            running_count: tasks.filter(function (t) { return t.status === 'running' || t.status === 'waiting_user'; }).length,
                            queued_count: tasks.filter(function (t) { return t.status === 'queued'; }).length,
                        });
                        if (hasRunning && !window._agentTaskTimeUpdateInterval && !isGoodbyeUiSuppressed()) {
                            window._agentTaskTimeUpdateInterval = setInterval(function () {
                                if (typeof window.updateTaskRunningTimes === 'function') window.updateTaskRunningTimes();
                            }, 1000);
                        }
                    } else if (typeof window.checkAndToggleTaskHUD === 'function') {
                        window.checkAndToggleTaskHUD();
                    } else if (window.AgentHUD && typeof window.AgentHUD.hideAgentTaskHUD === 'function') {
                        window.AgentHUD.hideAgentTaskHUD();
                    }
                    emitAgentTasksUpdated();
                }
            }).catch(function () { });

            // Capture bridge: tell the backend whether this renderer can
            // service window-level captures through the active desktop host.
            // The backend uses this to fail /api/capture/health fast when
            // no desktop renderer is available (e.g. running in a plain
            // browser tab), which matters for the galgame OCR fallback path
            // on Linux pure-Wayland where MSS / PyAutoGUI can't see other
            // windows.
            // Note: intentionally broadcast for all renderers; non-desktop
            // environments send available=false and the backend ignores them.
            if (!announceCaptureBridgeStatus(_thisSocket)) {
                // Tauri injects its bridge after navigation. Re-announce for a
                // bounded window so a late bridge does not require reconnecting.
                reannounceCaptureBridgeWhenReady(_thisSocket, 0);
            }

            // Start heartbeat
            if (S.heartbeatInterval) {
                clearInterval(S.heartbeatInterval);
            }
            S.heartbeatInterval = setInterval(function () {
                if (S.socket && S.socket.readyState === WebSocket.OPEN) {
                    S.socket.send(JSON.stringify({ action: 'ping' }));
                }
            }, C.HEARTBEAT_INTERVAL);
            console.log(window.t('console.heartbeatStarted'));

            // ── 首次连接 / 切换角色：标记 greeting 意图，若模型已就绪则立即发送 ──
            var goodbyeActiveOnOpen = false;
            var goodbyeSyncOnOpen = null;
            try {
                var pendingGoodbyeState = window.__nekoGoodbyeSilentState;
                if (pendingGoodbyeState && pendingGoodbyeState.pending === true) {
                    goodbyeSyncOnOpen = {
                        active: !!pendingGoodbyeState.active,
                        reason: pendingGoodbyeState.reason || (pendingGoodbyeState.active ? 'goodbye' : 'return')
                    };
                }
                goodbyeActiveOnOpen = (typeof window.isNekoGoodbyeModeActive === 'function')
                    ? window.isNekoGoodbyeModeActive()
                    : !!((window.live2dManager && window.live2dManager._goodbyeClicked)
                        || (window.vrmManager && window.vrmManager._goodbyeClicked)
                        || (window.mmdManager && window.mmdManager._goodbyeClicked));
                if (!goodbyeSyncOnOpen && goodbyeActiveOnOpen) {
                    goodbyeSyncOnOpen = {
                        active: true,
                        reason: 'ws-open-goodbye'
                    };
                }
                if (!goodbyeSyncOnOpen && pendingGoodbyeState && pendingGoodbyeState.active === true) {
                    goodbyeSyncOnOpen = {
                        active: true,
                        reason: 'ws-open-goodbye-from-sync'
                    };
                }
                if (goodbyeSyncOnOpen && _thisSocket && _thisSocket.readyState === WebSocket.OPEN) {
                    _thisSocket.send(JSON.stringify({
                        action: 'goodbye_state',
                        active: !!goodbyeSyncOnOpen.active,
                        reason: goodbyeSyncOnOpen.reason
                    }));
                    window.__nekoGoodbyeSilentState = {
                        active: !!goodbyeSyncOnOpen.active,
                        reason: goodbyeSyncOnOpen.reason,
                        pending: false,
                        updatedAt: Date.now()
                    };
                }
            } catch (_) {
                goodbyeActiveOnOpen = false;
            }
            _resetGreetingCheckRetry(true);
            if (goodbyeActiveOnOpen || (goodbyeSyncOnOpen && goodbyeSyncOnOpen.active)) {
                S._greetingCheckPending = false;
                S._greetingCheckIsSwitch = false;
                S._greetingCheckReason = '';
                S._pendingGreetingSwitch = false;
            } else {
                var isGreetingSwitchOnOpen = !!S._pendingGreetingSwitch;
                var greetingReasonOnOpen = S._greetingCheckReason || (isGreetingSwitchOnOpen ? 'character-switch' : 'ws-open');
                _markGreetingCheckPending(isGreetingSwitchOnOpen, greetingReasonOnOpen);
                S._pendingGreetingSwitch = false;
                if (isGreetingSwitchOnOpen || S._startupGreetingReleaseGateUsed) {
                    _sendGreetingCheckIfReady();
                } else {
                    S._startupGreetingReleaseGateUsed = true;
                    sendStartupGreetingReleaseRequest('ws-open');
                }
            }

            // ── game-window-state 重连兜底（codex P2）──
            // game_window_state_change 是 edge-triggered WS 事件——只在 activate
            // / finalize 那一瞬推。WS 在 game 期间断开 + 期间 close 事件丢失 →
            // _gameWindowActive 卡在 true，UI 永远停在收缩态。onopen 同时覆盖
            // 首次连接和重连，主动查 /api/game/route/active 拿当前权威状态，
            // dispatch 对应 CustomEvent 让既有 listener 走正常 minimize / restore
            // 路径。idempotent：active=true + 已 minimize → _gameMinimizeForGame
            // 早返回；active=false + 无 snap → _gameRestoreAfterGame 早返回。
            syncGameWindowStateOnWsConnect();
        };

        // ---- onmessage ----
        S.socket.onmessage = function (event: MessageEvent) {
            dispatchMessage(event, _thisSocket);
        };


        // ---- onclose ----
        S.socket.onclose = function (event: CloseEvent) {
            // Stale onclose guard: background-tab throttling (or async scheduling) can
            // delay an old socket's onclose until after a replacement connectWebSocket()
            // has already run onopen and started a new session. In that case the mutations
            // below (heartbeat clear, recording/session reset, button state, audio queue)
            // would corrupt the live new session. Skip everything when this socket is stale.
            if (S.socket !== _thisSocket) {
                console.log('[WS] stale onclose skipped (socket already replaced)');
                return;
            }
            window._agentBuiltinActivity = {};
            window._agentBuiltinActivities = Object.create(null);
            window._agentBuiltinActivitySeen = Object.create(null);
            window._agentBuiltinActivityEpoch = (window._agentBuiltinActivityEpoch || 0) + 1;
            window.nekoBrowserPairing?.reset();
            services.life.reset();
            console.log(window.t('console.websocketClosed'));
            if (window.nekoVoiceCaptureReadiness) window.nekoVoiceCaptureReadiness.disconnected();
            removeExternalAsrPreview();
            // Socket teardown ends the backend ASR route; drop the route flags so
            // the mic settings hint stops reporting independent ASR as active. A
            // reconnected session re-emits ASR_INDEPENDENT_* statuses on start.
            S.independentAsrActive = false;
            S.independentAsrProvider = '';
            clearAssistantLifecycleOnDisconnect('socket_close');
            if (window.appAudioPlayback &&
                typeof window.appAudioPlayback.clearLocalAssistantSpeechInterruptions === 'function') {
                window.appAudioPlayback.clearLocalAssistantSpeechInterruptions(_thisSocket);
            }

            // Clear heartbeat
            if (S.heartbeatInterval) {
                clearInterval(S.heartbeatInterval);
                S.heartbeatInterval = null;
                console.log(window.t('console.heartbeatStopped'));
            }

            // Reset text session state
            if (S.isTextSessionActive) {
                S.isTextSessionActive = false;
                console.log(window.t('console.websocketDisconnectedResetText'));
            }
            S.voiceChatActive = false;
            S.voiceStartPending = false;

            // Reset voice recording state & resources
            if (S.isRecording || window.isMicStarting) {
                console.log('WebSocket断开时重置语音录制状态');
                S.isRecording = false;
                window.isRecording = false;
                window.isMicStarting = false;
                if (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.clearActiveBubble === 'function') {
                    window.AssistantTurnPipeline.clearActiveBubble();
                }
                S.lastVoiceUserMessage = null;
                S.lastVoiceUserMessageTime = 0;

                if (typeof window.stopSilenceDetection === 'function') window.stopSilenceDetection();
                S.inputAnalyser = null;

                if (S.stream) {
                    S.stream.getTracks().forEach(function (track: MediaStreamTrack) { track.stop(); });
                    S.stream = null;
                }

                if (S.audioContext && S.audioContext.state !== 'closed') {
                    S.audioContext.close();
                    S.audioContext = null;
                    S.workletNode = null;
                }
            }

            // Reset mode switching flag
            if (S.isSwitchingMode) {
                console.log('WebSocket断开时重置模式切换标志');
                S.isSwitchingMode = false;
            }

            // Clean up session Promise
            if (S.sessionStartedResolver || S.sessionStartedRejecter) {
                console.log('WebSocket断开时清理session Promise');
                if (S.sessionStartedRejecter) {
                    try { S.sessionStartedRejecter(new Error('WebSocket连接断开')); } catch (_e3) { }
                }
                S.sessionStartedResolver = null;
                S.sessionStartedRejecter = null;
            }

            if (window.sessionTimeoutId) {
                clearTimeout(window.sessionTimeoutId);
                window.sessionTimeoutId = null;
            }

            // Clear audio queue
            (async function () {
                if (typeof window.clearAudioQueue === 'function') await window.clearAudioQueue();
            })();

            clearLocalAsrPreparingNotice({ force: true });

            // Reset button states
            patchSessionControls({
                mic: { active: false, recording: false, disabled: false },
                screen: { active: false, disabled: true },
                mute: { disabled: true },
                stop: { disabled: true },
                reset: { disabled: true },
                returnSession: { disabled: true }
            }, 'socket-onclose');
            var _ts2 = textSendButton(); if (_ts2) _ts2.disabled = false;
            var _ti2 = textInputBox(); if (_ti2) _ti2.disabled = false;
            var _ss2 = screenshotButton(); if (_ss2) _ss2.disabled = false;

            var _tia3 = document.getElementById('text-input-area');
            if (_tia3) _tia3.classList.remove('hidden');
            if (typeof window.syncVoiceChatComposerHidden === 'function') window.syncVoiceChatComposerHidden(false);

            if (typeof window.syncFloatingMicButtonState === 'function') window.syncFloatingMicButtonState(false);
            if (typeof window.syncFloatingScreenButtonState === 'function') window.syncFloatingScreenButtonState(false);

            // Auto-reconnect: skip if switching neko OR this socket was already
            // replaced by a newer connectWebSocket() call (prevents reconnect storm
            // when the old socket's onclose fires after the switch completes).
            if (!S.isSwitchingCatgirl && S.socket === _thisSocket) {
                if (event?.code === 4409 && role?.pinnedName) {
                    const stillClosed = () => !S.isSwitchingCatgirl && S.socket === _thisSocket;
                    S.autoReconnectTimeoutId = setTimeout(async () => {
                        S.autoReconnectTimeoutId = null;
                        if (stillClosed() && !await role.recover(stillClosed) && stillClosed()) connectWebSocket();
                    }, 3000);
                } else {
                    S.autoReconnectTimeoutId = setTimeout(connectWebSocket, 3000);
                }
            }
        };

        // ---- onerror ----
        S.socket.onerror = function (error: Event) {
            console.error(window.t('console.websocketError'), error);
        };
    }
    mod.connectWebSocket = connectWebSocket;
    mod.ensureAssistantTurnStarted = ensureAssistantTurnStarted;
    mod.clearPendingAssistantTurnStart = clearPendingAssistantTurnStart;

    // ========================  Exported methods  ========================

    mod.sendBrowserPairing = function (op: string, requestId: string, pairingId?: string) {
        if (!S.socket || S.socket.readyState !== WebSocket.OPEN
                || window.nekoTerminalControl?.isReadonly()) return false;
        try {
            const message: Payload = { action: 'browser_pairing', op: op, request_id: requestId };
            if (op === 'forget') message.pairing_id = pairingId;
            S.socket.send(JSON.stringify(message));
            return true;
        } catch (_) {
            return false;
        }
    };

    /** Send raw JSON action over WebSocket */
    mod.send = function (payload) {
        if (S.socket && S.socket.readyState === WebSocket.OPEN) {
            S.socket.send(typeof payload === 'string' ? payload : JSON.stringify(payload));
        }
    };

    /** Stop heartbeat (e.g. before intentional disconnect) */
    mod.stopHeartbeat = function () {
        if (S.heartbeatInterval) {
            clearInterval(S.heartbeatInterval);
            S.heartbeatInterval = null;
        }
    };

    /** Cancel any pending auto-reconnect timer */
    mod.cancelAutoReconnect = function () {
        if (S.autoReconnectTimeoutId) {
            clearTimeout(S.autoReconnectTimeoutId);
            S.autoReconnectTimeoutId = null;
        }
    };

    // ========================  Backward-compat globals  ========================
    window.connectWebSocket = connectWebSocket;
    window.ensureWebSocketOpen = ensureWebSocketOpen;
    window.refreshCoreApiCapability = refreshCoreApiCapability;
    window.ensureAssistantTurnStarted = ensureAssistantTurnStarted;
    window.clearPendingAssistantTurnStart = clearPendingAssistantTurnStart;

    // ========================  Reply-tail capability  ========================
    // Kept out of the handshake section that static harnesses evaluate alone.
    function announceReplyTailCapability() {
        var socket = S.socket;
        if (!window.nekoReplyTail || window.__nekoReplyTailPresentationVersion !== 1
                || !socket || socket.readyState !== WebSocket.OPEN || socket._replyTailVersion === 1) return;
        socket.send(JSON.stringify({ action: 'reply_tail_capabilities', version: 1 }));
        socket._replyTailVersion = 1;
    }
    window.addEventListener('neko-reply-tail-presentation', announceReplyTailCapability);

    // Called by app-terminal-control.js when this terminal gains control after
    // being read-only: the backend ignored the handshake onopen sent then.
    // Sends what onopen sends, through the same helpers, except where noted
    // below (render language, goodbye state); no greeting.
    window.nekoResendConnectHandshake = function nekoResendConnectHandshake() {
        // A greeting check marked while read-only and not sent yet (model not
        // ready, retry pending) would greet in the middle of the conversation
        // this page now joins: drop it, as goodbye mode does on open.
        S._greetingCheckPending = false;
        S._greetingCheckIsSwitch = false;
        S._greetingCheckReason = '';
        _resetGreetingCheckRetry(true);
        var socket = S.socket;
        if (!socket || socket.readyState !== WebSocket.OPEN) return;
        // Same order as onopen. The proactive vision consent matters most: the
        // backend still holds the previous controller's value, and this page
        // registers its own screen capture just below.
        if (window.appSettings) syncProactiveVisionConsent();
        var pendingLanguageClear = S._conversationLanguageClearPending;
        if (pendingLanguageClear && pendingLanguageClear.characterName === getWebSocketCharacterName()) {
            _syncClearedLanguageToBackend(
                getConversationLanguageForCurrentCharacter(),
                pendingLanguageClear.characterName
            );
        } else {
            S._conversationLanguageClearPending = null;
            // Unlike onopen: the backend still renders in the previous
            // controller's page language until this page's next start_session.
            _syncRenderLanguageToBackend(getConversationLanguageForCurrentCharacter());
        }
        void _sendVisitBind(socket);
        services.life.sync(socket);
        _syncVmcStateOnConnect();
        // A game may have started or ended while this page was read-only.
        syncGameWindowStateOnWsConnect();
        if (!announceCaptureBridgeStatus(socket)) reannounceCaptureBridgeWhenReady(socket, 0);
        if (window.appAudioCapture && typeof window.appAudioCapture.sendVoiceInputControlState === 'function') {
            window.appAudioCapture.sendVoiceInputControlState(true);
        }
        // The goodbye state is deliberately not sent, unlike onopen. This page's
        // goodbye state dates from before it was read-only (or from its own idle
        // timer): the previous controller may have called the character back
        // since, and sending it would put her back to sleep for everyone. The
        // backend keeps the state the previous controller left.
    };

    // ========================  Export module  ========================
}
