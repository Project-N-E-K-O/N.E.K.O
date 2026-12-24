import type { WebSocketServices } from '../services';
import type { WsHandlers } from '../types';

export function createSessionHandlers(services: WebSocketServices) {
    const { window, S } = services;
    const { clearLocalAsrPreparingNotice, removeExternalAsrPreview } = services.voice;
    const { stopAssistantTextOutputOnSessionEnd, clearAssistantLifecycleOnDisconnect } = services.assistant;
    const {
        patchSessionControls, textSendButton, textInputBox, screenshotButton, showAutoCloseMicToast,
        resetVoiceUiAfterAutoClose,
    } = services.controls;

    return {
        // -------- session_preparing --------
        session_preparing(response) {
            if (window.sessionStartNotificationIsRetired(response)
                    || !window.sessionStartNotificationAnswersPending(response)) return;
            console.log(window.t('console.sessionPreparingReceived'), response.input_mode);
            if (response.input_mode !== 'text') {
                if (typeof window.isNekoGoodbyeModeActive === 'function'
                        && window.isNekoGoodbyeModeActive()) {
                    if (typeof window.hideVoicePreparingToast === 'function') window.hideVoicePreparingToast();
                    return;
                }
                var preparingMessage = window.t ? window.t('app.voiceSystemPreparing') : '语音系统准备中，请稍候...';
                if (typeof window.showVoicePreparingToast === 'function') window.showVoicePreparingToast(preparingMessage);
            }
        },

        // -------- session_started --------
        session_started(response) {
            if (window.sessionStartNotificationIsRetired(response)) return;
            if (response.input_mode !== 'text'
                    && typeof window.isNekoGoodbyeModeActive === 'function'
                    && window.isNekoGoodbyeModeActive()) {
                console.log('[App] ignore stale audio session_started while goodbye is active');
                if (typeof window.teardownScreenSharing === 'function') window.teardownScreenSharing();
                if (typeof window.cancelPendingSessionStart === 'function') {
                    window.cancelPendingSessionStart('Voice start cancelled by goodbye');
                } else {
                    S.voiceStartPending = false;
                    window.isMicStarting = false;
                    S.sessionStartedResolver = null;
                    S.sessionStartedRejecter = null;
                }
                S.isTextSessionActive = false;
                S.voiceChatActive = false;
                if (window.sessionTimeoutId) {
                    clearTimeout(window.sessionTimeoutId);
                    window.sessionTimeoutId = null;
                }
                if (typeof window.hideVoicePreparingToast === 'function') window.hideVoicePreparingToast();
                if (S.socket && S.socket.readyState === WebSocket.OPEN) {
                    S._suppressCharacterLeft = true;
                    S.socket.send(JSON.stringify({ action: 'end_session' }));
                }
                return;
            }
            // 跨模式 ack 守卫：用户点的麦/文本启动正在 await session_started 时
            // （resolver 还在 + _pendingSessionStartMode 记着请求模式），若到达的
            // input_mode 与用户请求的不一致，这条 ack 属于并发的后台会话——典型是
            // proactive / greeting 自起的 text 会话（它也是一次正常 start_session，
            // 完成时会发 session_started(text)）。绝不能用它去 resolve 用户的 audio
            // 启动 promise 或翻转 voiceChatActive/isTextSessionActive，否则用户点了
            // 语音却被 text ack 收口 → 开麦但后端是 text 会话、UI 错配。直接忽略，
            // 用户那次启动的真正 ack（后端跨模式撞车会等 in-flight 落定后改起本模式
            // 会话再发，见 core.py start_session）随后到达时按下方正常流程收口。
            // 注意要求 resolver 仍在：无 pending 启动时（如 chat.html 子窗口纯靠
            // session_started 同步 hide 自己的输入框）不拦，维持多窗口原行为。
            if (S._pendingSessionStartMode
                    && S.sessionStartedResolver
                    && response.input_mode !== S._pendingSessionStartMode) {
                console.log('[App] ignore cross-mode session_started', response.input_mode,
                    'while pending', S._pendingSessionStartMode);
                // 但麦克风必须先停。text session 把麦克风路由钉成 blocked，
                // 而这条早退原本会让"用户在 A 点麦、B 同时发文本"这种多窗口
                // 时序里，A 明明收到了 text session_started 却因为自己有
                // audio 启动在途而直接 return，麦克风一直开着往一条已死的
                // 路由上传。停麦是幂等的，且只在本窗口确实在录音时才做。
                // Cancel an in-flight start first: S.isRecording is still
                // false while getUserMedia()/addModule() are awaiting, so
                // the stopRecording() below cannot reach that case and the
                // pending start would complete and re-claim the revoked lease.
                if (response.input_mode === 'text' && typeof window.invalidatePendingMicStart === 'function') window.invalidatePendingMicStart();
                if (response.input_mode === 'text'
                    && S.isRecording === true
                    && typeof window.stopRecording === 'function') {
                    console.log('[App] text session installed; stopping the microphone (cross-mode)');
                    window.stopRecording({ notifyServer: false });
                }
                return;
            }
            // 请求标识守卫：这条 ack 是不是在回应**本窗口**那次启动。
            //
            // 模式守卫拦不住同模式的串台：抢麦的窗口会把 voice socket 换成
            // 自己的，于是别人那次 audio start 的 ack 经 fan-out 落到本窗口。
            // 本窗口据此清超时、resolve、按 ack 里的 blocked 路由直接
            // abortVoiceStartForBlockedRoute()——而真正回应本窗口的那条 ack
            // （带着重跑后的路由）到达时，麦克风流程早就放弃了。
            //
            // 只 gate「收口」（清超时 + resolve），不 gate 下面的 UI 同步：
            // 后端确实起了一个会话，文本框显隐、停麦这些对本窗口照样成立。
            // 内部路径没有请求标识时仍同步会话 UI，但不能收口本窗口
            // 在途的用户请求：同模式的旧内部启动也可能迟到。
            //
            // 主判据是 resolver 而不是标识本身：清 resolver 的地方有十来处，
            // 指望每一处都记得连标识一起清是靠不住的，漏一处就会留下一个陈旧
            // 标识，让本窗口从此把所有别人的 ack 都判成「不是我的」，连
            // blocked latch 和准备中提示都不再处理（Codex P2）。没有 resolver
            // 在等 = 本窗口没有启动在途 = 任何 ack 都按旧行为处理。
            var _ackAnswersThisWindow = !S.sessionStartedResolver
                || !S._pendingSessionStartRequestId
                || response.request_id === S._pendingSessionStartRequestId;
            if (!_ackAnswersThisWindow) {
                console.log('[App] session_started answers another start',
                    response.request_id, 'pending', S._pendingSessionStartRequestId);
            }
            console.log(window.t('console.sessionStartedReceived'), response.input_mode);
            S.suppressAssistantStreamUntilNextSession = false;
            S.isTextSessionActive = response.input_mode === 'text';
            S.voiceChatActive = response.input_mode !== 'text';
            if (response.session_epoch != null) {
                S.voiceSessionEpoch = response.session_epoch;
            }
            // The session acknowledgement is the authoritative route
            // for this session. Clear stale independent-ASR state when
            // a new native realtime session replaces an old ASR one.
            if (_ackAnswersThisWindow
                    && response.input_mode !== 'text'
                    && (response.microphone_route === 'native'
                        || response.microphone_route === 'independent')) {
                S.independentAsrActive = response.microphone_route === 'independent';
                if (response.microphone_route === 'native'
                        && window.appAudioCapture
                        && typeof window.appAudioCapture.resetVoiceInputRecoveryState === 'function') {
                    window.appAudioCapture.resetVoiceInputRecoveryState();
                }
            }
            if (_ackAnswersThisWindow) S.voiceStartPending = false;
            // NOTE: the fail-closed latch is deliberately NOT cleared
            // here. lifecycle.py runs _start_independent_asr_if_enabled
            // BEFORE send_session_started, so this ack always arrives
            // AFTER the current session's route verdict -- clearing
            // here would wipe a latch that verdict just set. It is
            // re-armed on user intent instead, next to
            // _pendingSessionStartMode = 'audio'.
            //
            // The ack now carries the SETTLED route, which covers the
            // case the status-driven latch structurally cannot: a
            // window that never received the ASR_INDEPENDENT_* verdict
            // at all -- either because it went to a different socket,
            // or because a competing lease claim fenced the failing
            // start so no status was ever emitted. Without this, such a
            // window opens the microphone onto a route that discards
            // every frame, with no status and no recovery path.
            //
            // SET-ONLY, never cleared, on purpose: the latch is
            // deliberately sticky (see tearDownBlockedVoiceRoute --
            // BLOCKED is never re-sent, so the game-exit resume path
            // relies on it surviving), and clearing it from an ack
            // would undo that. Guarded on the field being present so an
            // older backend keeps exactly today's behaviour.
            // Gated on the request guard as well (CodeRabbit): the latch
            // is set-only, so a blocked verdict belonging to ANOTHER
            // window's start would stick, and this window's own healthy
            // ack could not clear it -- the microphone would refuse to
            // open even though the route re-decision succeeded. A window
            // with no start pending still latches: that is the case with
            // no other channel to learn the verdict from.
            if (_ackAnswersThisWindow
                    && response.input_mode !== 'text'
                    && response.microphone_route === 'blocked') {
                S.voiceInputRouteBlocked = true;
            }

            // 文本 session 装好后麦克风必须停：mic lease 只由前端持有，
            // 后端任何 session 生命周期路径都不会重置它，而文本 session
            // 把麦克风路由钉死在 blocked（asr_runtime.py
            // _start_independent_asr_if_enabled 对非 audio 的 input_mode
            // 直接 return）。留着录音的话每一帧 PCM 都会被 ingress 接收、
            // 跑完整条降噪/VAD 流水线，然后在路由处静默丢弃——没有状态、
            // 没有恢复路径，用户必须手动关开麦克风。用户刚刚显式选择了打字，
            // 以最近一次显式动作为准停掉录音，比在 ingress 里反向重建
            // audio session 更安全（不会和 start_session 撕重建打架）。
            // Same window as the cross-mode branch above: a start still
            // inside getUserMedia()/addModule() has not set S.isRecording
            // yet, so only this reaches it. One line on purpose -- the
            // multi-line `if (response.input_mode === 'text'` opener is
            // the anchor test_text_session_start_stops_an_active_microphone
            // slices on, and must stay unique to the teardown guard below.
            if (response.input_mode === 'text' && typeof window.invalidatePendingMicStart === 'function') window.invalidatePendingMicStart();
            if (response.input_mode === 'text'
                && S.isRecording === true
                && typeof window.stopRecording === 'function') {
                console.log('[App] text session installed; stopping the microphone');
                // notifyServer:false is load-bearing. The default path
                // sends pause_session, which websocket_router.py maps to
                // an UNGATED end_session() — and the session it would end
                // is the text session the backend acknowledged one line
                // above. app-buttons.js is still awaiting this very ack
                // (the resolve fires 500 ms later, below) and only then
                // sends the queued user text, so the teardown wins the
                // race: CHARACTER_LEFT is pushed and the message either
                // rebuilds a whole new session or lands mid-teardown.
                // Nothing is given up by suppressing it — active_session_
                // is_idle, the only other thing pause_session sets, has no
                // reader in production. Capture teardown does not need the
                // server either: stopRecording stops the tracks, closes the
                // AudioContext and revokes the mic lease (refreshMicLease
                // still emits lease_sync owner:"none"/engaged:false, which
                // is how the backend learns the audio route is released)
                // regardless of this flag; it only gates the pause_session
                // send. stopMicCapture is NOT usable here — it rejects the
                // in-flight text-start promise with 'Session aborted' and
                // still sends pause_session, losing the message outright.
                window.stopRecording({ notifyServer: false });
            }

            // Multi-window 文本框对偶 hide：每个 webview（index.html 主窗口、
            // chat.html 子窗口）都通过自己的 ws 收到 session_started，借此
            // 各自 hide 自己的 #text-input-area，不依赖
            // startMicCapture/syncVoiceChatComposerHidden 的 BroadcastChannel
            // 链路。原来 hide 只挂在主窗口 startMicCapture 上：
            //   - chat.html 子窗口无麦按钮永不调 startMicCapture
            //   - reload 后某些 audio session 启动路径不走 startMicCapture
            //   - BroadcastChannel 在 reload init 时序窗口里错过事件
            // 都会让子窗口的 #text-input-area 始终可见可输入，用户在
            // audio session 中打字 → 后端 start_session(text) → 撕重建
            // → 撞 PR #1176 修的 race（"neko 已离开"）。本路径与下方
            // session_ended_by_server 1844-1846 的 unhide 对偶，移动端
            // 维持原来"不 hide"设计（UI 上手机屏小希望保留文本框可见）。
            var _tiaStarted = document.getElementById('text-input-area');
            if (_tiaStarted) {
                if (response.input_mode === 'text') {
                    _tiaStarted.classList.remove('hidden');
                } else if (!window.appUtils || !window.appUtils.isMobile()) {
                    _tiaStarted.classList.add('hidden');
                }
            }
            if (typeof window.syncVoiceChatComposerHidden === 'function') {
                var _shouldHide = response.input_mode !== 'text'
                    && (!window.appUtils || !window.appUtils.isMobile());
                window.syncVoiceChatComposerHidden(_shouldHide);
            }

            // 立即清掉启动超时：匹配的 ack 已到（已过上方 mode 守卫），若拖到下面
            // 500ms 后才清，贴近 15s deadline 的 ack（如 14.8s，尤其跨模式等待+重启
            // 链路）会被先一步触发的超时误 reject + end_session，把后端已接受的会话
            // 打断（Codex P2）。resolve 仍延后做（留时间收尾 UI），但超时此刻就拆。
            if (_ackAnswersThisWindow && S.sessionStartedResolver && window.sessionTimeoutId) {
                clearTimeout(window.sessionTimeoutId);
                window.sessionTimeoutId = null;
            }

            // Capture the pending start THIS ack belongs to. The resolve
            // is deferred 500ms (to let the UI settle) but the slot is
            // shared, and on mobile the composer stays visible during an
            // audio session -- see _shouldHide above -- so the user can
            // send text inside that window. app-buttons.js then installs
            // a NEW resolver + mode for the text start, and this old
            // audio timer would resolve that promise, clear its timeout
            // and let the queued message go out before the backend has
            // acknowledged the text session at all (Codex P2). Resolve
            // only if the slot still holds the very start we acked.
            var _ackedResolver = _ackAnswersThisWindow ? S.sessionStartedResolver : null;
            var _ackedClaimSeq = window.sessionStartClaimSeq();
            setTimeout(function () {
                // Not gated on the resolver: a window with no pending
                // start (chat.html) still has to drop the banner. Gated
                // on the request guard, though -- a window still waiting
                // for ITS ack must keep showing "preparing".
                if (_ackAnswersThisWindow && !window.sessionStartsSince(_ackedClaimSeq)
                        && typeof window.hideVoicePreparingToast === 'function') {
                    window.hideVoicePreparingToast({ keepLocalAsrNotice: true });
                }
                if (!_ackedResolver) return;
                if (S.sessionStartedResolver === _ackedResolver) {
                    // Still ours: release the shared slot and its timer.
                    if (window.sessionTimeoutId) {
                        clearTimeout(window.sessionTimeoutId);
                        window.sessionTimeoutId = null;
                    }
                    S.sessionStartedResolver = null;
                    S.sessionStartedRejecter = null;
                    S._pendingSessionStartMode = null;
                    S._pendingSessionStartRequestId = null;
                }
                // Settle OUR promise either way, INCLUDING when the slot
                // has moved on (Codex P2). Its timeout was already
                // cleared when this ack arrived, so nothing else will
                // ever settle it -- the identity guard alone left the
                // mic-button handler suspended at `await
                // sessionStartPromise` forever, with isMicStarting true
                // and the button stuck active/disabled after the text
                // session succeeded.
                //
                // Resolve rather than reject: the backend really did
                // acknowledge this audio session, so resolving is the
                // truthful outcome, and the downstream guards
                // (ensureVoiceStartCurrent, then the
                // S.voiceInputRouteBlocked check before startMicCapture)
                // are what decide whether the mic should still open.
                // Rejecting would instead run the handler's catch, which
                // clears S.sessionStartedResolver / Rejecter /
                // _pendingSessionStartMode unconditionally and would
                // therefore tear down the NEWER start's slot -- the very
                // cross-start damage this guard exists to stop.
                if (response.duplex_handoff === true && response.input_mode === 'audio') {
                    _ackedResolver(response.input_mode, true);
                } else {
                    _ackedResolver(response.input_mode);
                }
            }, 500);

            // 语音模式：session 开始 5 秒内无 transcription，启动 proactive chat 计时器
            if (response.input_mode !== 'text' && S.proactiveChatEnabled && !S.gameRouteActive) {
                if (S._voiceSessionInitialTimer) {
                    clearTimeout(S._voiceSessionInitialTimer);
                }
                S._voiceSessionInitialTimer = setTimeout(function () {
                    S._voiceSessionInitialTimer = null;
                    if (S.isRecording && S.proactiveChatEnabled) {
                        console.log('[ProactiveChat] Session 开始 5 秒无 transcription，启动计时器');
                        if (typeof window.scheduleProactiveChat === 'function') window.scheduleProactiveChat();
                    }
                }, 5000);
            }
        },

        // -------- session_failed --------
        session_failed(response) {
            if (window.sessionStartNotificationIsRetired(response)
                    || !window.sessionStartNotificationAnswersPending(response)) return;
            console.log(window.t('console.sessionFailedReceived'), response.input_mode);
            // 跨模式 fail 守卫（与上方 session_started 守卫对偶）：用户的启动正在
            // await 时，并发的后台会话（如 proactive 自起的 text）若启动失败会发
            // session_failed(text)。它不该 reject 用户那次 audio 启动——后端跨模式
            // 撞车会等 in-flight 落定后改起 audio（见 core.py start_session），用户的
            // 真正 ack 随后到达。模式不一致就忽略这条 fail。session_failed 一定带
            // input_mode（见后端 send_session_failed），故 mismatch 判定可靠。
            if (S._pendingSessionStartMode
                    && S.sessionStartedRejecter
                    && response.input_mode
                    && response.input_mode !== S._pendingSessionStartMode) {
                console.log('[App] ignore cross-mode session_failed', response.input_mode,
                    'while pending', S._pendingSessionStartMode);
                return;
            }
            if (typeof clearLocalAsrPreparingNotice === 'function') {
                clearLocalAsrPreparingNotice({ force: true });
            }
            S.voiceChatActive = false;
            S.voiceStartPending = false;
            if (window.sessionTimeoutId) {
                clearTimeout(window.sessionTimeoutId);
                window.sessionTimeoutId = null;
            }
            if (S.sessionStartedRejecter) {
                S.sessionStartedRejecter(new Error(response.message || (window.t ? window.t('app.sessionFailed') : 'Session启动失败')));
            } else {
                // Fallback: reset UI when Promise already consumed
                if (window.nekoSessionControl && typeof window.nekoSessionControl.patch === 'function') {
                    window.nekoSessionControl.patch({
                        mic: { active: false, recording: false, disabled: false },
                        mute: { disabled: true },
                        screen: { disabled: true },
                        stop: { disabled: true },
                        reset: { disabled: false }
                    }, 'session-failed-fallback');
                }
                if (typeof window.syncFloatingMicButtonState === 'function') window.syncFloatingMicButtonState(false);
                if (typeof window.syncFloatingScreenButtonState === 'function') window.syncFloatingScreenButtonState(false);
                window.isMicStarting = false;
                S.voiceChatActive = false;
                S.isSwitchingMode = false;
                var _tia = document.getElementById('text-input-area');
                if (_tia) _tia.classList.remove('hidden');
                if (typeof window.syncVoiceChatComposerHidden === 'function') window.syncVoiceChatComposerHidden(false);
            }
            S.sessionStartedResolver = null;
            S.sessionStartedRejecter = null;
            S._pendingSessionStartMode = null;
            S._pendingSessionStartRequestId = null;
        },

        // -------- session_ended_by_server --------
        session_ended_by_server(response, _thisSocket) {
            console.log('[App] Session ended by server, input_mode:', response.input_mode);
            if (_thisSocket && S.isSwitchingCatgirl) {
                _thisSocket._nekoDroppedTurnTerminal = true;
            }
            window.dispatchEvent(new CustomEvent('neko:session-ended-by-server', { detail: response }));
            removeExternalAsrPreview();
            // The server ended the session, so the independent-ASR route is
            // gone with it; reset the flags even when S.isRecording is already
            // false (paused mic) and the stopRecording() below won't run.
            S.independentAsrActive = false;
            S.independentAsrProvider = '';
            S.isTextSessionActive = false;
            S.voiceChatActive = false;
            S.voiceStartPending = false;
            if (typeof window.teardownScreenSharing === 'function') window.teardownScreenSharing();
            stopAssistantTextOutputOnSessionEnd('session_ended_by_server');
            clearAssistantLifecycleOnDisconnect('session_ended_by_server');

            if (S.sessionStartedRejecter) {
                try { S.sessionStartedRejecter(new Error('Session ended by server')); } catch (_e2) { }
            }
            S.sessionStartedResolver = null;
            S.sessionStartedRejecter = null;
            S._pendingSessionStartMode = null;
            S._pendingSessionStartRequestId = null;

            if (window.sessionTimeoutId) {
                clearTimeout(window.sessionTimeoutId);
                window.sessionTimeoutId = null;
            }

            if (S.isRecording) {
                // notifyServer:false — the server ALREADY ended this
                // session, so pause_session is pure noise; worse, sent
                // from a superseded recorder socket it is not a
                // voice-path message, so the router treats it as a
                // character switch, closes the socket, and the 3 s
                // auto-reconnect re-steals the session identity from
                // the window that legitimately owns it.
                if (typeof window.stopRecording === 'function') window.stopRecording({ notifyServer: false });
            }

            (async function () {
                if (typeof window.clearAudioQueue === 'function') await window.clearAudioQueue();
            })();

            clearLocalAsrPreparingNotice({ force: true });

            // Restore UI to idle state
            patchSessionControls({
                mic: { active: false, recording: false, disabled: false },
                screen: { active: false, disabled: true },
                mute: { disabled: true },
                stop: { disabled: true },
                reset: { disabled: true },
                returnSession: { disabled: true }
            }, 'session-ended-by-server');
            var _ts = textSendButton(); if (_ts) _ts.disabled = false;
            var _ti = textInputBox(); if (_ti) _ti.disabled = false;
            var _ss = screenshotButton(); if (_ss) _ss.disabled = false;

            var _tia2 = document.getElementById('text-input-area');
            if (_tia2) _tia2.classList.remove('hidden');
            window.isMicStarting = false;
            if (typeof window.syncVoiceChatComposerHidden === 'function') window.syncVoiceChatComposerHidden(false);

            if (typeof window.syncFloatingMicButtonState === 'function') window.syncFloatingMicButtonState(false);
            if (typeof window.syncFloatingScreenButtonState === 'function') window.syncFloatingScreenButtonState(false);

            S.isSwitchingMode = false;
        },

        // -------- reload_page --------
        reload_page(response) {
            console.log(window.t('console.reloadPageReceived'), response.message);
            var reloadMsg = window.translateStatusMessage ? window.translateStatusMessage(response.message) : response.message;
            if (typeof window.showStatusToast === 'function') {
                window.showStatusToast(reloadMsg || (window.t ? window.t('app.configUpdated') : '配置已更新，页面即将刷新'), 3000);
            }
            // 后端在发 reload_page 之前已经 end_session，前端 2.5s 后才真
            // reload。这 2.5s 内 isTextSessionActive 若残留 true，用户敲
            // 文字会绕过 start_session action 直接送 stream_data，错过
            // websocket_router 的 reset_session_start_circuit 守卫，触发
            // 后端"未指定 ↔ 免费 音色切换后概率连接失败"那条路径。
            S.isTextSessionActive = false;
            setTimeout(function () {
                console.log(window.t('console.reloadPageStarting'));
                if (window.closeAllSettingsWindows) window.closeAllSettingsWindows();
                window.location.reload();
            }, 2500);
        },

        // -------- auto_close_mic --------
        auto_close_mic(response) {
            console.log(window.t('console.autoCloseMicReceived'));
            S.voiceStartPending = false;
            window.isMicStarting = false;
            showAutoCloseMicToast(response);

            Promise.resolve(resetVoiceUiAfterAutoClose({ keepSwitchingMode: true })).then(function () {
                showAutoCloseMicToast(response);
            }, function (error) {
                console.warn('[App] auto_close_mic cleanup failed:', error);
                showAutoCloseMicToast(response);
            });
        },
    } satisfies WsHandlers;
}
