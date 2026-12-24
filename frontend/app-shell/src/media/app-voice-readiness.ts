interface OwnerState {
    socket: WebSocket | null;
    isRecording: boolean;
    stream?: MediaStream | null;
    voiceSessionActivationIdentity: string;
    voiceSessionActivationRevision: number;
    voiceSessionActivationState: string;
}
interface CaptureIdentity { sessionId: string; revision: string }
interface CaptureRegistration extends CaptureIdentity { recording: boolean }
interface PreviewRequest extends Partial<CaptureIdentity> {
    operationId: string;
    event?: string;
    token?: string;
}
interface PreviewResult extends Partial<CaptureIdentity> {
    stopped: boolean;
    token?: string;
    ttl_seconds?: number;
    physicalStopped?: boolean;
    noise_reduction_enabled?: boolean;
    isolationDenied?: boolean;
    reason?: string;
}
type Child = Window & { nekoBeforeWindowClose?(): Promise<void> };
interface Isolation {
    operationId: string;
    token: string | null;
    expiry: number | null;
    child?: Child;
    releaseWaiters?: Set<() => void>;
    releasePending?: Promise<void> | null;
}
interface Activation {
    session_id: string;
    revision: number;
    state: string;
    reason?: string;
    microphone_generation: number;
    route_generation: number;
    profile_revision: number;
    permission_revision: number;
}
type ControlEvent = 'preview_begin' | 'preview_end' | 'activation_retry';
interface ControlResult {
    event: ControlEvent;
    request_id: string;
    ok: boolean;
    reason?: string;
    token?: string;
    ttl_seconds?: number;
    noise_reduction_enabled?: boolean;
}
type ControlError = Error & { voiceControlConfirmed?: boolean };
interface PendingControl {
    socket: WebSocket;
    event: ControlEvent;
    resolve(details: ControlResult): void;
    reject(error: Error): void;
    timeout: number;
}
interface EnrollmentBridge {
    onStopCapture(handler: (request: PreviewRequest) => Promise<PreviewResult>): void;
    onOpen(handler: (request: CaptureIdentity & { url: string }) => void): void;
    registerCapture(current: CaptureRegistration): Promise<{ accepted: boolean }>;
    close?(): Promise<{ closed: boolean }>;
}
interface VoiceReadinessHost extends Window {
    t?(key: string): string;
    nekoMicrophoneInput?: { operationId(): string };
    nekoVoiceEnrollment?: EnrollmentBridge;
    createVoiceCaptureReadiness(state: OwnerState, stop: () => Promise<void>): {
        register(recording: boolean): Promise<CaptureRegistration>;
        prepareCapture(): Promise<void>;
        reset(): void;
        controlResult(details: ControlResult, sourceSocket: WebSocket): void;
        activationStatus(details: Activation, sourceSocket: WebSocket): boolean;
        blocked(): boolean;
        disconnected(): void;
        stopped(): void;
    };
}

declare const window: VoiceReadinessHost;

export function init(): void {
    const root = window;
    root.createVoiceCaptureReadiness = function (S, stop) {
        const makeId = () => root.nekoMicrophoneInput ? root.nekoMicrophoneInput.operationId() : root.crypto.randomUUID();
        let socket: WebSocket | null = null;
        let localSession = makeId();
        let revision = 0;
        let isolation: Isolation | null = null;
        let activation: Activation | null = null;
        const retiredSessions = new Set<string>();
        const waiting = new Map<string, PendingControl>();
        const children = new Set<Child>();
        const closingChildren = new WeakSet<Child>();
        const bridge = root.nekoVoiceEnrollment;
        let panel: HTMLElement | null = null;
        let mark: HTMLSpanElement;
        let label: HTMLSpanElement;
        let retry: HTMLButtonElement;
        let restart: HTMLButtonElement;
        let restartRequired = false;
        let retryOperation: object | null = null;
        function clearIsolation(owned: Isolation | null) {
            if (!owned) return;
            if (owned.expiry !== null) root.clearTimeout(owned.expiry);
            owned.expiry = null;
            if (isolation === owned) isolation = null;
            if (owned.releaseWaiters) {
                owned.releaseWaiters.forEach(resolve => resolve());
                owned.releaseWaiters.clear();
            }
        }
        function boundIsolation(owned: Isolation, milliseconds: number) {
            if (owned.expiry !== null) root.clearTimeout(owned.expiry);
            owned.expiry = root.setTimeout(() => clearIsolation(owned), milliseconds);
        }
        async function releasePreview(owned: Isolation | null, token: string) {
            if (owned && owned.releasePending) return owned.releasePending;
            const releasing = control('preview_end', { token }).then(() => clearIsolation(owned));
            if (owned) owned.releasePending = releasing;
            try { await releasing; }
            finally { if (owned && owned.releasePending === releasing) owned.releasePending = null; }
        }
        async function compensatePreview(details: Pick<ControlResult, 'request_id' | 'token' | 'ttl_seconds'>) {
            if (!details.token) return;
            const owned = isolation && isolation.operationId === details.request_id ? isolation : null;
            if (owned) {
                owned.token = details.token;
                boundIsolation(owned, Math.max(1, Math.min(60, Number(details.ttl_seconds) || 60)) * 1000);
            }
            try { await releasePreview(owned, details.token); }
            catch (_) { /* The matching ticket expiry bounds an uncertain release. */ }
        }
        function t(key: string, fallback: string) { const text = root.t && root.t(key); return text && text !== key ? text : fallback; }
        function reset() {
            if (activation && activation.session_id) retiredSessions.add(activation.session_id);
            if (retiredSessions.size > 32) retiredSessions.delete(retiredSessions.values().next().value!);
            activation = null;
            restartRequired = false;
            retryOperation = null;
            if (retry) retry.disabled = false;
            S.voiceSessionActivationIdentity = '';
            S.voiceSessionActivationRevision = 0;
            S.voiceSessionActivationState = '';
            document.documentElement.removeAttribute('data-voice-session-activation-state');
            render();
        }
        // 左边那颗圆记号跟着状态走；登记表没加载时是样式表画的粉肉垫
        function paintMark() {
            if (!activation || !window.NekoIcons || typeof window.NekoIcons.create !== 'function') return;
            const [kind, icon] = restartRequired || activation.state === 'unavailable' ? ['warn', 'warning']
                : activation.state === 'active' ? ['success', 'check-circle']
                    : activation.state === 'waiting' ? ['info', 'wave'] : ['busy', 'spinner'];
            if (mark.getAttribute('data-kind') === kind) return;
            mark.textContent = '';
            mark.setAttribute('data-kind', kind);
            mark.appendChild(window.NekoIcons.create(icon));
        }
        function render() {
            if (!panel) return;
            panel.hidden = !activation || S.isRecording !== true || ['disabled', 'closed'].includes(activation.state);
            if (!activation) return;
            label.textContent = t('voiceIdentity.activation_' + activation.state, activation.state);
            if (activation.state === 'waiting') {
                const waitingHints: Record<string, [string, string]> = {
                    speech_too_short: ['voiceIdentity.activationHint_speech_too_short', 'Not enough speech. Say a longer, complete sentence.'],
                    owner_not_confirmed: ['voiceIdentity.activationHint_owner_not_confirmed', 'Voice did not match. Keep speaking naturally; verification will continue.'],
                    verification_insufficient: ['voiceIdentity.activationHint_verification_insufficient', 'This audio could not be verified. Keep speaking naturally to try again.']
                };
                const hint = activation.reason && Object.prototype.hasOwnProperty.call(waitingHints, activation.reason) && waitingHints[activation.reason];
                if (hint) label.textContent = t(hint[0], hint[1]);
            }
            if (activation.reason && activation.state === 'unavailable') label.textContent += ' — ' + t('voiceIdentity.activationReason_' + activation.reason, t('voiceIdentity.activationRepair', 'Check resources and retry voice activation.'));
            if (restartRequired) label.textContent = t('voiceIdentity.activationRestartRequired', 'Close and reopen the microphone to start a new voice session.');
            paintMark();
            retry.hidden = restartRequired || activation.state !== 'unavailable';
            restart.hidden = true;
            retry.textContent = t('voiceIdentity.activationRetry', 'Retry activation');
            restart.textContent = t('voiceIdentity.activationRestart', 'Restart voice session');
        }
        function mount() {
            panel = document.createElement('aside');
            panel.className = 'voice-session-readiness nk-glass--sky';
            panel.hidden = true;
            panel.setAttribute('aria-label', t('voiceIdentity.activationTitle', 'Voice activation'));
            mark = document.createElement('span'); mark.className = 'neko-notice-mark'; mark.setAttribute('aria-hidden', 'true');
            label = document.createElement('span'); label.className = 'voice-session-readiness__text'; label.setAttribute('role', 'status'); label.setAttribute('aria-live', 'polite');
            retry = document.createElement('button'); retry.type = 'button'; retry.className = 'nk-btn nk-btn--secondary nk-btn--sm'; retry.textContent = t('voiceIdentity.activationRetry', 'Retry activation');
            retry.addEventListener('click', async () => {
                if (!activation || !S.isRecording || restartRequired) return;
                const current = activation;
                const requestSocket = S.socket;
                const ownedRetry = {};
                retryOperation = ownedRetry;
                retry.disabled = true;
                try { await control('activation_retry', { ...current }); } catch (failure) { if (retryOperation === ownedRetry && S.socket === requestSocket && S.isRecording && activation && activation.session_id === current.session_id && activation.microphone_generation === current.microphone_generation) {
                    const error = failure as ControlError;
                    restartRequired = error.message === 'voice_session_restart_required' || (!error.voiceControlConfirmed && error.message === 'voice_control_timeout');
                    render();
                    label.textContent = restartRequired ? t('voiceIdentity.activationRestartRequired', 'Close and reopen the microphone to start a new voice session.') : t('voiceIdentity.activationRetryFailed', 'Retry failed. Check the connection and resources.');
                } }
                finally { if (retryOperation === ownedRetry) { retryOperation = null; retry.disabled = false; } }
            });
            restart = document.createElement('button'); restart.type = 'button'; restart.className = 'nk-btn nk-btn--secondary nk-btn--sm'; restart.hidden = true;
            panel.append(mark, label, retry, restart);
            document.body.appendChild(panel);
        }
        async function register(recording: boolean) {
            if (socket !== S.socket) {
                socket = S.socket; localSession = makeId(); revision = 0;
                reset();
            }
            const current = { sessionId: localSession, revision: String(++revision), recording };
            if (bridge) {
                const result = await bridge.registerCapture(current);
                if (!result || result.accepted !== true || socket !== S.socket) throw new Error('capture_owner_unavailable');
            }
            return current;
        }
        async function prepareCapture() {
            const atSocket = S.socket;
            if (bridge && typeof bridge.close === 'function') {
                const result = await bridge.close();
                if (!result || result.closed !== true) throw new Error('capture_owner_unavailable');
            } else {
                const closedPages = await Promise.allSettled([...children].map(async child => {
                    if (!child.closed) {
                        closingChildren.add(child);
                        let timer: number | undefined;
                        try {
                            await Promise.race([
                                typeof child.nekoBeforeWindowClose === 'function' ? child.nekoBeforeWindowClose() : Promise.resolve(),
                                new Promise((_, reject) => {
                                    timer = root.setTimeout(() => reject(new Error('voice_control_timeout')), 13000);
                                })
                            ]);
                        } finally {
                            root.clearTimeout(timer);
                            child.close();
                        }
                    }
                }));
                let failure: { reason: unknown } | undefined = closedPages.find(result => result.status === 'rejected');
                // postMessage may have queued the token without the child ever
                // receiving it. Only release after its bound page is closed,
                // sharing any release already started by that page.
                try {
                    if (isolation && isolation.child && isolation.child.closed && isolation.token) {
                        await releasePreview(isolation, isolation.token);
                    }
                    // Older desktop bridges close their bound page when an idle
                    // registration advances the capture revision.
                    if (bridge) await register(false);
                } catch (error) {
                    if (!failure) failure = { reason: error };
                }
                if (failure) throw failure.reason;
            }
            if (isolation) {
                const owned = isolation;
                const waiters = owned.releaseWaiters || (owned.releaseWaiters = new Set());
                let releaseWaiter: (() => void) | undefined;
                let timer: number | undefined;
                try {
                    await new Promise<void>((resolve, reject) => {
                        releaseWaiter = resolve;
                        waiters.add(resolve);
                        timer = root.setTimeout(() => reject(new Error('voice_control_timeout')), 13000);
                    });
                } finally {
                    root.clearTimeout(timer);
                    if (releaseWaiter) waiters.delete(releaseWaiter);
                }
            }
            if (atSocket !== S.socket) throw new Error('capture_owner_unavailable');
            for (const child of children) if (child.closed) children.delete(child);
        }
        function control(event: ControlEvent, extra: object, requestId?: string): Promise<ControlResult> {
            const ownerSocket = S.socket;
            if (!ownerSocket || ownerSocket.readyState !== 1) return Promise.reject(new Error('capture_owner_unavailable'));
            const id = requestId || makeId();
            return new Promise((resolve, reject) => {
                // Begin can consume the outer 5s budget and finish one
                // shielded 5s close before reporting its terminal result.
                const timeoutMs = event === 'activation_retry' ? 45000 : event === 'preview_begin' ? 13000 : 8000;
                const timeout = root.setTimeout(() => { waiting.delete(id); reject(new Error('voice_control_timeout')); }, timeoutMs);
                waiting.set(id, { socket: ownerSocket, event, resolve, reject, timeout });
                try { ownerSocket.send(JSON.stringify({ action: 'voice_identity_control', event, request_id: id, ...(extra || {}) })); }
                catch (error) { root.clearTimeout(timeout); waiting.delete(id); reject(error); }
            });
        }
        function controlResult(details: ControlResult, sourceSocket: WebSocket) {
            const pending = details && waiting.get(details.request_id);
            // Electron fans a server acknowledgement out to multiple windows.
            // Only the window still waiting for its own late begin may release
            // that ticket. Unrelated or already-accepted replies are not orphans.
            if (!pending && details && details.event === 'preview_begin' && details.ok === true && details.token && sourceSocket === S.socket
                && isolation && isolation.operationId === details.request_id && isolation.token === null) {
                compensatePreview(details);
                return;
            }
            if (!pending || pending.socket !== sourceSocket || sourceSocket !== S.socket || pending.event !== details.event) return;
            waiting.delete(details.request_id); root.clearTimeout(pending.timeout);
            // Claim before resolving: duplicate replies may arrive before the
            // awaiting prepare continuation has had a chance to store its token.
            if (details.ok === true && details.event === 'preview_begin' && isolation && isolation.operationId === details.request_id) isolation.token = details.token || null;
            if (details.ok === true) pending.resolve(details); else {
                const error: ControlError = new Error(details.reason || 'voice_control_failed');
                error.voiceControlConfirmed = true;
                pending.reject(error);
            }
        }
        async function prepare(request: PreviewRequest, child?: Child): Promise<PreviewResult> {
            if (request.event === 'release') {
                // Release owns its token even when a newer local operation has
                // replaced it; the server matches the token without touching the
                // successor. Never discard an old cleanup because a flag changed.
                const owned = isolation && request.operationId === isolation.operationId && request.token === isolation.token ? isolation : null;
                if (request.token) await releasePreview(owned, request.token);
                if (isolation && request.operationId === isolation.operationId && request.token === isolation.token) {
                    clearIsolation(isolation);
                }
                return { stopped: true, sessionId: request.sessionId || localSession, revision: request.revision || String(revision) };
            }
            if (request.sessionId && (request.sessionId !== localSession || request.revision !== String(revision))) throw new Error('capture_cancelled');
            if (isolation) throw new Error('capture_owner_busy');
            const atSocket = S.socket;
            const identity = { sessionId: localSession, revision: String(revision) };
            const owned: Isolation = { operationId: request.operationId, token: null, expiry: null, child };
            isolation = owned;
            // A lost begin/release acknowledgement must never leave the client
            // permanently fenced. This includes the begin response budget and
            // the maximum server ticket lifetime; expiry never restarts input.
            boundIsolation(owned, 73000);
            // Stop fences pending microphone setup and tears down the graph before
            // asking the server to seal and drain its common PCM input route.
            let beginSent = false;
            let physicalStopped = false;
            try {
                await stop();
                const hasLiveTrack = S.stream && typeof S.stream.getAudioTracks === 'function' && S.stream.getAudioTracks().some(track => track.readyState === 'live');
                if (isolation !== owned || atSocket !== S.socket || identity.sessionId !== localSession || identity.revision !== String(revision) || S.isRecording || hasLiveTrack) throw new Error('capture_cancelled');
                physicalStopped = true;
                beginSent = true;
                const result = await control('preview_begin', {}, request.operationId);
                if (isolation !== owned || atSocket !== S.socket || identity.sessionId !== localSession || identity.revision !== String(revision) || !result.token || !result.ttl_seconds || !(result.ttl_seconds > 0 && result.ttl_seconds <= 60)) {
                    if (result.token) compensatePreview(result);
                    throw new Error('capture_cancelled');
                }
                owned.token = result.token;
                boundIsolation(owned, result.ttl_seconds * 1000);
                return { ...identity, stopped: true, physicalStopped: true, token: result.token, ttl_seconds: result.ttl_seconds, noise_reduction_enabled: result.noise_reduction_enabled };
            } catch (failure) {
                const error = failure as ControlError;
                if (!beginSent || error.voiceControlConfirmed) clearIsolation(owned);
                const hasLiveTrack = S.stream && typeof S.stream.getAudioTracks === 'function' && S.stream.getAudioTracks().some(track => track.readyState === 'live');
                if (physicalStopped && atSocket === S.socket && identity.sessionId === localSession && identity.revision === String(revision) && !S.isRecording && !hasLiveTrack) {
                    // Plain data survives contextBridge; custom Error fields do
                    // not. A confirmed denial means this attempt received no
                    // server ticket; a timeout must retain its uncertain fence.
                    return { ...identity, stopped: false, physicalStopped: true,
                        isolationDenied: error.voiceControlConfirmed === true, reason: error.message };
                }
                throw error;
            }
        }
        function activationStatus(details: Activation, sourceSocket: WebSocket) {
            if (!details || sourceSocket !== S.socket || S.isRecording !== true || restartRequired || retiredSessions.has(details.session_id)) return false;
            if (!['disabled', 'preparing', 'waiting', 'verifying', 'replaying', 'active', 'unavailable', 'closed'].includes(details.state)) return false;
            if (activation) {
                if (details.session_id !== activation.session_id) {
                    // A session transition must be signalled by preparing. A late
                    // old active/unavailable notification cannot claim the new mic.
                    if (details.state !== 'preparing') return false;
                    retiredSessions.add(activation.session_id);
                    if (retiredSessions.size > 32) retiredSessions.delete(retiredSessions.values().next().value!);
                } else {
                    const generations = ['microphone_generation', 'route_generation', 'profile_revision', 'permission_revision'] as const;
                    const previous = activation;
                    if (generations.some(key => Number(details[key]) < Number(previous[key]))) return false;
                    const sameGeneration = generations.every(key => details[key] === previous[key]);
                    if (sameGeneration && Number(details.revision) <= Number(activation.revision)) return false;
                }
            }
            activation = { ...details };
            if (details.state !== 'unavailable') restartRequired = false;
            render(); return true;
        }
        if (bridge) {
            bridge.onStopCapture(prepare);
            bridge.onOpen(request => {
                if (request.sessionId !== localSession || request.revision !== String(revision)) return;
                const child = root.open(request.url, 'neko-voice-enrollment');
                if (child) children.add(child);
            });
            register(false).catch(() => {});
        }
        root.addEventListener('message', async event => {
            if (event.origin !== root.location.origin || !event.source || !event.data || typeof event.data.operationId !== 'string') return;
            const child = event.source as Child;
            if (event.data.type === 'neko-voice-enrollment-release' && children.has(child)) {
                prepare({ ...event.data, event: 'release' }).catch(() => {});
                return;
            }
            if (event.data.type === 'neko-voice-enrollment-opened' && child.opener === root) {
                children.add(child);
                return;
            }
            if (child.opener !== root || event.data.type !== 'neko-voice-enrollment-prepare') return;
            if (child.closed || closingChildren.has(child)) return;
            children.add(child);
            if (children.size > 32) children.delete(children.values().next().value!);
            let result: PreviewResult;
            try { result = await prepare(event.data, child); } catch (_) { result = { stopped: false }; }
            // The page can close while preview_begin is still in flight. Its
            // opener must release that late ticket instead of handing it to a
            // page that can no longer acknowledge or clean it up.
            if (child.closed || closingChildren.has(child)) {
                if (result.token) await compensatePreview({ request_id: event.data.operationId, token: result.token, ttl_seconds: result.ttl_seconds });
                return;
            }
            child.postMessage({ type: 'neko-voice-enrollment-stopped', operationId: event.data.operationId, ...result }, root.location.origin);
        });
        root.addEventListener('localechange', render);
        if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount, { once: true }); else mount();
        return {
            register, prepareCapture, reset, controlResult, activationStatus,
            blocked: () => !!isolation || restartRequired,
            disconnected: () => { reset(); waiting.forEach(p => { root.clearTimeout(p.timeout); p.reject(new Error('capture_owner_unavailable')); }); waiting.clear(); },
            stopped: () => { reset(); if (bridge && !isolation) register(false).catch(() => {}); }
        };
    };
}
