/**
 * Official mini-game -> host voice-session control bridge.
 *
 * Mini-games may request the existing N.E.K.O microphone session to start or
 * stop, but they never own microphone capture themselves. The host page keeps
 * ownership of MicLease, provider routing, teardown, and the SessionControlStore
 * voice start flow; this module only carries bounded same-origin control messages.
 */
interface VoiceRoute {
    active: boolean;
    gameType: string;
    sessionId: string;
    routeInstanceId: string;
}
interface VoiceRequest {
    message_id?: string;
    storage_nonce?: string;
    sender_id?: string;
    request_id?: string;
    game_type?: string;
    session_id?: string;
    sdk_route_instance_id?: string;
    action?: string;
    type?: string;
}
interface StateUpdate {
    active?: boolean;
    available?: boolean;
    starting?: boolean;
    ok?: boolean;
    reason?: string;
    request_id?: string;
}
interface StartReceipt {
    origin: 'game_voice_control';
    accepted: boolean;
    voiceStartEpoch: number | null;
    captureToken: unknown;
    committed: boolean;
    outcome: string;
}
interface StartAttempt {
    attribution: 'none' | 'already_active' | 'observed' | 'command';
    receipt: StartReceipt | null;
    issued: boolean;
}
interface VoiceState {
    gameRouteActive?: boolean;
    gameRouteGameType?: string;
    gameRouteCharacterName?: string;
    gameRouteSessionId?: string;
    gameRouteInstanceId?: string;
    gameVoiceTranscriptionMode?: string;
    gameVoiceTranscriptionProvider?: string;
    gameVoiceTranscriptionReady?: boolean;
    gameVoiceTranscriptionReason?: string;
    voiceInputRouteBlocked?: boolean;
    voiceStartPending?: boolean;
    voiceSessionStartEpoch?: number;
    isMicMuted?: boolean;
    isRecording?: boolean;
}
type DetailHandler = (event: Event & { detail?: Record<string, string> }) => void;
declare const window: Window & {
    appState: VoiceState;
    CustomEvent: typeof CustomEvent;
    isMicStarting?: boolean;
    nekoSessionControl?: {
        hasAction?(action: string): boolean;
        isMicActive?(): boolean;
        canStartVoice?(): boolean;
        startVoice?(options: { reason: string }): unknown;
    };
    stopMicCapture?(): unknown;
    micStartTokenOwnsLiveCapture?(token: unknown): boolean;
    hostMicrophoneCaptureLive?(): boolean;
    hostMicrophoneCaptureReopening?(): boolean;
    offerVoiceStartReceipt?(receipt: StartReceipt | null): void;
};

export function init(): void {
    'use strict';

    var CHANNEL_NAME = 'neko_game_voice_control_channel';
    var STORAGE_KEY = 'neko_game_voice_control_message';
    var WINDOW_EVENT = 'neko-game-voice-control-message';
    var STATE_POLL_INTERVAL_MS = 250;
    var COMMAND_TIMEOUT_MS = 12000;
    var senderId = 'host-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 9);
    var S = window.appState;
    var disposed = false;
    var commandInFlight = false;
    var stateTimer: ReturnType<typeof setInterval> | null = null;
    var lastStateFingerprint = '';
    var storageHandler: ((event: StorageEvent) => void) | null = null;
    var windowEventHandler: DetailHandler | null = null;
    var gameWindowStateHandler: DetailHandler | null = null;
    var transcriptionStateHandler: DetailHandler | null = null;
    var voiceTranscriptHandler: DetailHandler | null = null;
    var channel: BroadcastChannel | null = null;
    var seenMessageIds = new Set<string>();
    var seenMessageOrder: string[] = [];

    if (!S) {
        console.warn('[GameVoiceControl] appState unavailable; host bridge not started');
        return;
    }

    function currentRoute(): VoiceRoute {
        return {
            active: S.gameRouteActive === true,
            gameType: String(S.gameRouteGameType || ''),
            sessionId: String(S.gameRouteSessionId || ''),
            routeInstanceId: String(S.gameRouteInstanceId || '')
        };
    }

    function currentVoiceState(extra: StateUpdate = {}, routeOverride?: VoiceRoute) {
        var route = routeOverride || currentRoute();
        var sessionControl = window.nekoSessionControl;
        var hasVoiceStartControl = !!(
            sessionControl
            && typeof sessionControl.hasAction === 'function'
            && sessionControl.hasAction('startVoice')
        );
        var active = S.isRecording === true;
        var starting = !active && (S.voiceStartPending === true || window.isMicStarting === true);
        var transcriptionMode = String(S.gameVoiceTranscriptionMode || 'unavailable');
        var transcriptionProvider = String(S.gameVoiceTranscriptionProvider || '');
        var transcriptionReady = active && S.gameVoiceTranscriptionReady === true;
        var transcriptionReason = String(S.gameVoiceTranscriptionReason || '');
        if ((active || starting) && transcriptionMode === 'unavailable' && S.voiceInputRouteBlocked !== true) {
            transcriptionMode = 'backend_pending';
            transcriptionProvider = '';
            transcriptionReady = false;
            transcriptionReason = 'route_resolving';
        }
        if (!route.active || (!active && !starting)) {
            transcriptionMode = 'unavailable';
            transcriptionProvider = '';
            transcriptionReady = false;
            transcriptionReason = route.active ? 'voice_inactive' : 'route_inactive';
        }
        return Object.assign({
            type: 'game_voice_control_state',
            sender_id: senderId,
            timestamp: Date.now(),
            available: route.active && hasVoiceStartControl && typeof window.stopMicCapture === 'function',
            route_active: route.active,
            game_type: route.gameType,
            session_id: route.sessionId,
            sdk_route_instance_id: route.routeInstanceId,
            active: active,
            starting: starting,
            muted: S.isMicMuted === true,
            busy: commandInFlight,
            capture_owner: 'host',
            transcription_mode: transcriptionMode,
            provider: transcriptionProvider,
            ready: transcriptionReady,
            transcription_reason: transcriptionReason
        }, extra || {});
    }

    function postMessage<T extends { type: string; message_id?: string }>(payload: T, ephemeral?: boolean) {
        if (disposed) return false;
        var messageId = String(payload && payload.message_id || (
            'voice-message-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 9)
        ));
        var message = Object.assign({}, payload || {}, {
            message_id: messageId,
            storage_nonce: messageId
        });
        var posted = false;
        if (channel) {
            try {
                channel.postMessage(message);
                posted = true;
            } catch (error) {
                console.warn('[GameVoiceControl] BroadcastChannel post failed; falling back:', error);
                try { channel.close(); } catch (_) { /* unusable channel */ }
                channel = null;
            }
        }
        var serialized = '';
        try {
            serialized = JSON.stringify(message);
            localStorage.setItem(STORAGE_KEY, serialized);
            if (ephemeral) {
                localStorage.removeItem(STORAGE_KEY);
                posted = true;
            } else {
                setTimeout(function () {
                    try {
                        if (localStorage.getItem(STORAGE_KEY) === serialized) {
                            localStorage.removeItem(STORAGE_KEY);
                        }
                    } catch (_) {}
                }, 0);
                posted = true;
            }
        } catch (error) {
            if (!posted) console.warn('[GameVoiceControl] state transport unavailable:', error);
        }
        try {
            if (typeof window.dispatchEvent === 'function' && typeof window.CustomEvent === 'function') {
                window.dispatchEvent(new window.CustomEvent(WINDOW_EVENT, {
                    detail: serialized ? JSON.parse(serialized) : Object.assign({}, message)
                }));
                posted = true;
            }
        } catch (error) {
            if (!posted) console.warn('[GameVoiceControl] same-document transport unavailable:', error);
        }
        return posted;
    }

    function broadcastState(extra: StateUpdate, force: boolean, routeOverride?: VoiceRoute) {
        var state = currentVoiceState(extra, routeOverride);
        var fingerprint = JSON.stringify([
            state.available,
            state.route_active,
            state.game_type,
            state.session_id,
            state.sdk_route_instance_id,
            state.active,
            state.starting,
            state.muted,
            state.busy,
            state.capture_owner,
            state.transcription_mode,
            state.provider,
            state.ready,
            state.transcription_reason,
            state.ok,
            state.reason,
            state.request_id
        ]);
        if (!force && fingerprint === lastStateFingerprint) return state;
        lastStateFingerprint = fingerprint;
        postMessage(state);
        return state;
    }

    function routeMatches(request: VoiceRequest) {
        var route = currentRoute();
        if (!route.active) return false;
        if (String(request.game_type || '') !== route.gameType) return false;
        var requestedSessionId = String(request.session_id || '');
        if (requestedSessionId && route.sessionId && requestedSessionId !== route.sessionId) return false;
        // The route generation is REQUIRED here, not merely compared when both
        // sides happen to have one. It is what keeps a non-SDK route (soccer /
        // badminton never mint one) out of voice control, and it is minted from
        // crypto on every runtime.start(), so a stale window cannot carry the
        // live one. It is not a secret and makes no claim to be: the same
        // unauthenticated GET /api/game/route/active that the page reads its
        // identity from returns it, which is exactly why a reloaded host
        // recovers without asking anyone for anything.
        var requestedRouteInstanceId = String(request.sdk_route_instance_id || '');
        if (!route.routeInstanceId || !requestedRouteInstanceId) return false;
        return requestedRouteInstanceId === route.routeInstanceId;
    }

    function routeSnapshotIsCurrent(snapshot: VoiceRoute) {
        var route = currentRoute();
        return route.active === true
            && snapshot
            && route.gameType === snapshot.gameType
            && route.sessionId === snapshot.sessionId
            && route.routeInstanceId === snapshot.routeInstanceId;
    }

    // The host may have updated this flag while a start command was awaiting settlement.
    function isRecordingNow(): boolean {
        return S.isRecording === true;
    }

    function voiceStartSettled() {
        var sessionControl = window.nekoSessionControl;
        var micActive = !!(
            sessionControl
            && typeof sessionControl.isMicActive === 'function'
            && sessionControl.isMicActive()
        );
        return S.isRecording === true || (
            S.voiceStartPending !== true
            && window.isMicStarting !== true
            && !micActive
        );
    }

    function voiceStopSettled() {
        return S.isRecording !== true
            && S.voiceStartPending !== true
            && window.isMicStarting !== true;
    }

    async function waitFor(predicate: () => boolean, timeoutMs: number) {
        var deadline = Date.now() + timeoutMs;
        while (!disposed && Date.now() < deadline) {
            if (predicate()) return true;
            await new Promise(function (resolve) { setTimeout(resolve, 50); });
        }
        return predicate();
    }

    // Per-command start attribution. `attribution` says how this command
    // relates to the host start it reports on:
    //  * 'command'        -- the host accepted a start this command issued;
    //  * 'observed'       -- a start was already in flight (typically the
    //                        user's own press); this command only waited on it;
    //  * 'already_active' -- capture was already running, nothing was started;
    //  * 'none'           -- no start was issued or accepted (stop, or the host
    //                        refused the press).
    // Only a 'command' start carries a receipt, and only the host writes to it
    // (app-buttons.js / app-audio-capture.js): whether it was accepted, the
    // capture generation it ran under, whether that capture ever committed,
    // and how the start finally ended. The receipt is local to this command,
    // so a later start cannot overwrite what this one reports.
    function createStartAttempt(): StartAttempt {
        return { attribution: 'none', receipt: null, issued: false };
    }

    function createStartReceipt(): StartReceipt {
        return {
            origin: 'game_voice_control',
            accepted: false,
            voiceStartEpoch: null,
            captureToken: null,
            committed: false,
            outcome: 'pending'
        };
    }

    function startReceiptOutcome(attempt: StartAttempt) {
        if (!attempt || attempt.attribution !== 'command') {
            return attempt && attempt.issued ? 'not_started' : 'not_applicable';
        }
        var receipt = attempt.receipt;
        if (!receipt) return 'unknown';
        if (receipt.outcome !== 'pending') return receipt.outcome;
        // The handler settles the receipt before it clears the lifecycle
        // flags on its success and failure paths. A start that is no longer
        // the current lifecycle without having settled stood down (text
        // takeover, blocked route, goodbye): report it as cancelled. While it
        // IS still current the result is genuinely unknown -- the host may
        // still commit after this reply -- and must not be reported as final.
        var lifecycleOpen = S.voiceSessionStartEpoch === receipt.voiceStartEpoch
            && (S.voiceStartPending === true || window.isMicStarting === true);
        return lifecycleOpen ? 'pending' : 'cancelled';
    }

    function startReport(attempt: StartAttempt) {
        var receipt = attempt && attempt.attribution === 'command' ? attempt.receipt : null;
        var committed = !!(receipt && receipt.committed === true);
        var captureLive = committed
            && typeof window.micStartTokenOwnsLiveCapture === 'function'
            && window.micStartTokenOwnsLiveCapture(receipt!.captureToken) === true;
        // The host snapshot asks the capture module whether a pipeline is
        // actually live: during a device switch S.isRecording stays true while
        // the old graph is gone and the new one has not committed. That window
        // is a restart, so it reads as starting, not as active.
        var hostActive = typeof window.hostMicrophoneCaptureLive === 'function'
            ? window.hostMicrophoneCaptureLive() === true
            : S.isRecording === true;
        return {
            start_attribution: attempt ? attempt.attribution : 'none',
            start_outcome: startReceiptOutcome(attempt),
            start_committed: committed,
            start_capture_live: captureLive,
            host_capture_active: hostActive,
            host_capture_starting: !hostActive
                && (S.voiceStartPending === true
                    || window.isMicStarting === true
                    || (typeof window.hostMicrophoneCaptureReopening === 'function'
                        && window.hostMicrophoneCaptureReopening() === true))
        };
    }

    async function startOfficialVoiceSession(attempt: StartAttempt) {
        if (S.isRecording === true) {
            attempt.attribution = 'already_active';
            return true;
        }
        if (S.voiceStartPending === true || window.isMicStarting === true) {
            // Someone else's start. Only observed: nothing on the route-exit
            // path may treat it as this command's.
            attempt.attribution = 'observed';
            await waitFor(voiceStartSettled, COMMAND_TIMEOUT_MS);
            return isRecordingNow();
        }
        // A start was needed from here on; if none gets accepted the outcome
        // is 'not_started', not 'not_applicable'.
        attempt.issued = true;
        var sessionControl = window.nekoSessionControl;
        if (!sessionControl
                || typeof sessionControl.startVoice !== 'function'
                || (typeof sessionControl.canStartVoice === 'function' && !sessionControl.canStartVoice())) {
            return false;
        }
        var receipt = createStartReceipt();
        var canAttribute = typeof window.offerVoiceStartReceipt === 'function';
        if (canAttribute) window.offerVoiceStartReceipt!(receipt);
        var startResult;
        try {
            startResult = sessionControl.startVoice({ reason: 'game_voice_control' });
        } finally {
            // startVoice() dispatches synchronously and the handler takes the
            // receipt before its first await; clear an untaken one so it can
            // never attach to a later, unrelated press.
            if (canAttribute) window.offerVoiceStartReceipt!(null);
        }
        if (startResult === false) {
            return false;
        }
        if (!canAttribute) {
            attempt.attribution = 'command';
        } else if (receipt.accepted === true) {
            attempt.attribution = 'command';
            attempt.receipt = receipt;
        }
        // For a start this command issued, wait for its own receipt to settle
        // too, not just for capture to commit: the handler still awaits after
        // the commit (proactive vision, the stand-down checks) and can stand
        // down there. Replying on the commit alone would answer 'started'
        // with start_outcome 'pending' for a start that may yet be cancelled.
        // Still bounded by the same deadline, after which the reply says
        // 'pending' explicitly.
        await waitFor(function () {
            return voiceStartSettled()
                && (!attempt.receipt || startReceiptOutcome(attempt) !== 'pending');
        }, COMMAND_TIMEOUT_MS);
        return isRecordingNow();
    }

    async function stopOfficialVoiceSession() {
        if (voiceStopSettled()) return true;
        if (typeof window.stopMicCapture !== 'function') return false;
        await Promise.resolve(window.stopMicCapture());
        await waitFor(voiceStopSettled, COMMAND_TIMEOUT_MS);
        return voiceStopSettled();
    }

    async function handleRequest(request: VoiceRequest | null | undefined) {
        if (disposed || !request || request.type !== 'game_voice_control_request') return;
        if (request.sender_id === senderId) return;
        var action = String(request.action || 'query');
        var requestId = String(request.request_id || '');
        if (!['query', 'start', 'stop', 'toggle'].includes(action)) return;

        if (!routeMatches(request)) {
            broadcastState({
                ok: false,
                reason: 'route_mismatch',
                request_id: requestId,
                available: false,
                active: false,
                starting: false
            }, true, {
                active: false,
                gameType: String(request.game_type || ''),
                sessionId: String(request.session_id || ''),
                routeInstanceId: String(request.sdk_route_instance_id || '')
            });
            return;
        }
        var acceptedRoute = currentRoute();
        if (action === 'query') {
            broadcastState({ ok: true, reason: 'state', request_id: requestId }, true, acceptedRoute);
            return;
        }
        if (commandInFlight) {
            broadcastState({ ok: false, reason: 'busy', request_id: requestId }, true);
            return;
        }

        commandInFlight = true;
        broadcastState({ ok: true, reason: 'working', request_id: requestId }, true, acceptedRoute);
        var startAttempt = createStartAttempt();
        try {
            var voiceWasActive = S.isRecording === true
                || S.voiceStartPending === true
                || window.isMicStarting === true;
            var effectiveAction = action === 'toggle'
                ? (voiceWasActive ? 'stop' : 'start')
                : action;
            var ok = effectiveAction === 'start'
                ? await startOfficialVoiceSession(startAttempt)
                : await stopOfficialVoiceSession();
            if (!routeSnapshotIsCurrent(acceptedRoute)) {
                // The microphone is process-global, and this module does not own
                // it -- the host page owns MicLease, teardown and the micButton
                // flow (see the header). A superseded command therefore only
                // releases what IT opened, and only when nothing took over:
                //
                //  * never re-start. `voiceWasActive` was sampled before this
                //    command ran and carries no attribution, so "restoring" it
                //    could switch the microphone on for a route that ended and
                //    a user who never asked.
                //  * never stop on a route -> route handoff. The replacement
                //    route (or the user) may be mid-utterance on that capture,
                //    and tearing it down loses what they were saying with no
                //    transcript and nothing logged.
                // Nothing is torn down here at all. Two narrower attempts both
                // failed on the same rock: this module cannot tell "the capture
                // I started" from "a capture something else now owns", because
                // the microphone is process-global and no capture identity is
                // exposed to the bridge.
                //  * stopping whenever the mic ended up on killed a replacement
                //    route's (or the user's) live capture mid-utterance;
                //  * stopping only what this command clicked, and only once no
                //    route remained, still killed ordinary chat capture -- route
                //    exit resumes it via startMicCapture() in app-websocket.js,
                //    so "no route" does not mean "no owner".
                // The host page owns MicLease, teardown and the micButton flow
                // (see the header); a command whose route is gone reports and
                // stops there. A microphone left on is visible in the UI and the
                // host's own route-exit path decides its fate.
                //
                // The report keeps three things apart. The ROUTE fields stay
                // what they were (ok/available/active/starting false): the old
                // route is gone and must not look usable. What THIS command's
                // start did -- attribution, whether its own capture committed,
                // whether that capture is still the live one, and how the start
                // ended (possibly still pending) -- comes from its own receipt.
                // The HOST capture fields are a snapshot of the process-global
                // microphone, whoever owns it. So "route_superseded" no longer
                // implies "nothing was started" when the command's capture in
                // fact committed after the route ended.
                broadcastState(Object.assign(startReport(startAttempt), {
                    ok: false,
                    reason: 'route_superseded',
                    request_id: requestId,
                    available: false,
                    active: false,
                    starting: false
                }), true, {
                    active: false,
                    gameType: acceptedRoute.gameType,
                    sessionId: acceptedRoute.sessionId,
                    routeInstanceId: acceptedRoute.routeInstanceId
                });
                return;
            }
            var report = startReport(startAttempt);
            var reason = ok ? (effectiveAction === 'start' ? 'started' : 'stopped') : (effectiveAction + '_failed');
            if (
                !ok
                && effectiveAction === 'start'
                && (report.start_outcome === 'pending'
                    || (report.start_attribution === 'observed' && report.host_capture_starting)
                    // A host without receipt support: attributed, untracked.
                    || (report.start_outcome === 'unknown' && report.host_capture_starting))
            ) {
                // The wait ran out while the host is still starting. That is
                // an unknown result, not a failure: the capture may still
                // commit after this reply, and the state stream will say so.
                reason = 'start_pending';
            }
            broadcastState(Object.assign(report, {
                ok: ok,
                reason: reason,
                request_id: requestId
            }), true, acceptedRoute);
        } catch (error) {
            console.warn('[GameVoiceControl] host command failed:', error);
            broadcastState(Object.assign(startReport(startAttempt), {
                ok: false,
                reason: 'command_failed',
                request_id: requestId
            }), true, acceptedRoute);
        } finally {
            commandInFlight = false;
            broadcastState({}, true);
        }
    }

    function acceptMessage(message: VoiceRequest | null | undefined) {
        var messageId = String(message && (message.message_id || message.storage_nonce) || '');
        if (messageId) {
            if (seenMessageIds.has(messageId)) return;
            seenMessageIds.add(messageId);
            seenMessageOrder.push(messageId);
            while (seenMessageOrder.length > 128) {
                seenMessageIds.delete(seenMessageOrder.shift()!);
            }
        }
        void handleRequest(message);
    }

    try {
        if (typeof BroadcastChannel === 'function') {
            channel = new BroadcastChannel(CHANNEL_NAME);
            channel.onmessage = function (event) { acceptMessage(event && event.data); };
        }
    } catch (error) {
        channel = null;
        console.warn('[GameVoiceControl] BroadcastChannel unavailable; using localStorage fallback:', error);
    }

    // Always listen to the fallback path. Different Electron webviews can
    // disagree about BroadcastChannel availability during reload; listening
    // on both sides keeps that partial-failure case usable without posting the
    // same command twice.
    storageHandler = function (event) {
        if (!event || event.key !== STORAGE_KEY || !event.newValue) return;
        try { acceptMessage(JSON.parse(event.newValue)); }
        catch (_) {}
    };
    window.addEventListener('storage', storageHandler);
    windowEventHandler = function (event) {
        acceptMessage(event && event.detail);
    };
    window.addEventListener(WINDOW_EVENT, windowEventHandler);

    // app-websocket's reconnect reconciliation dispatches this event from an
    // authoritative /api/game/route/active read. Mirror it into appState so a
    // host page reloaded after the game opened can still accept voice control.
    gameWindowStateHandler = function (event) {
        var detail = event && event.detail ? event.detail : {};
        var action = String(detail.action || '');
        var incomingSessionId = String(detail.sessionId || '');
        var incomingRouteInstanceId = String(detail.routeInstanceId || '');
        if (action === 'opened') {
            S.gameRouteActive = true;
            S.gameRouteGameType = String(detail.gameType || '');
            S.gameRouteCharacterName = String(detail.lanlanName || '');
            S.gameRouteSessionId = incomingSessionId;
            S.gameRouteInstanceId = incomingRouteInstanceId;
        } else if (action === 'closed') {
            var currentSessionId = String(S.gameRouteSessionId || '');
            if (incomingSessionId && currentSessionId && incomingSessionId !== currentSessionId) return;
            var currentRouteInstanceId = String(S.gameRouteInstanceId || '');
            if (
                incomingRouteInstanceId
                && currentRouteInstanceId
                && incomingRouteInstanceId !== currentRouteInstanceId
            ) return;
            var closingRoute = {
                active: false,
                gameType: String(detail.gameType || S.gameRouteGameType || ''),
                sessionId: incomingSessionId || currentSessionId,
                routeInstanceId: incomingRouteInstanceId || currentRouteInstanceId
            };
            S.gameRouteActive = false;
            broadcastState({
                available: false,
                active: false,
                starting: false,
                reason: 'route_closed'
            }, true, {
                active: false,
                gameType: closingRoute.gameType,
                sessionId: closingRoute.sessionId,
                routeInstanceId: closingRoute.routeInstanceId
            });
            S.gameRouteGameType = '';
            S.gameRouteCharacterName = '';
            S.gameRouteSessionId = '';
            S.gameRouteInstanceId = '';
        } else {
            return;
        }
        if (action === 'opened') broadcastState({}, true);
    };
    window.addEventListener('neko-game-window-state-change', gameWindowStateHandler);

    transcriptionStateHandler = function () {
        broadcastState({}, true);
    };
    window.addEventListener(
        'neko-game-voice-transcription-state-change',
        transcriptionStateHandler
    );

    // app-websocket emits this only for a non-empty final transcript. Relay
    // the normalized host result to the active game session; games never see
    // provider responses or microphone audio through this bridge.
    voiceTranscriptHandler = function (event) {
        var route = currentRoute();
        var detail = event && event.detail ? event.detail : {};
        var transcript = String(detail.text || '').trim();
        if (!route.active || !transcript) return;
        var sourceGameType = String(detail.gameType || '');
        var sourceSessionId = String(detail.sessionId || '');
        var sourceRouteInstanceId = String(detail.routeInstanceId || '');
        if (!sourceGameType || !sourceSessionId) return;
        if (sourceGameType !== route.gameType || sourceSessionId !== route.sessionId) return;
        if (route.routeInstanceId && sourceRouteInstanceId !== route.routeInstanceId) return;
        postMessage({
            type: 'game_voice_transcript',
            sender_id: senderId,
            timestamp: Date.now(),
            game_type: route.gameType,
            session_id: route.sessionId,
            sdk_route_instance_id: route.routeInstanceId,
            request_id: String(detail.requestId || ''),
            source: String(detail.source || 'voice'),
            text: transcript
        }, true);
    };
    window.addEventListener('neko:user-voice-content-received', voiceTranscriptHandler);

    function dispose() {
        if (disposed) return;
        disposed = true;
        if (stateTimer) {
            clearInterval(stateTimer);
            stateTimer = null;
        }
        if (storageHandler) {
            window.removeEventListener('storage', storageHandler);
            storageHandler = null;
        }
        if (windowEventHandler) {
            window.removeEventListener(WINDOW_EVENT, windowEventHandler);
            windowEventHandler = null;
        }
        if (gameWindowStateHandler) {
            window.removeEventListener('neko-game-window-state-change', gameWindowStateHandler);
            gameWindowStateHandler = null;
        }
        if (transcriptionStateHandler) {
            window.removeEventListener(
                'neko-game-voice-transcription-state-change',
                transcriptionStateHandler
            );
            transcriptionStateHandler = null;
        }
        if (voiceTranscriptHandler) {
            window.removeEventListener('neko:user-voice-content-received', voiceTranscriptHandler);
            voiceTranscriptHandler = null;
        }
        if (channel) {
            channel.onmessage = null;
            try { channel.close(); } catch (_) {}
            channel = null;
        }
        seenMessageIds.clear();
        seenMessageOrder.length = 0;
        window.removeEventListener('pagehide', dispose);
        window.removeEventListener('beforeunload', dispose);
    }

    stateTimer = setInterval(function () { broadcastState({}, false); }, STATE_POLL_INTERVAL_MS);
    window.addEventListener('pagehide', dispose);
    window.addEventListener('beforeunload', dispose);
    broadcastState({}, true);
}
