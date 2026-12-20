import type {
    FastHeartbeatState,
    ForegroundTrackerState,
    PromptFetchOptions,
    PromptRequest,
    PromptShared,
    PromptToolOptions,
    PromptTools,
} from './prompt-types';

interface DisplayRequest extends PromptRequest {
    key: string;
    priority: number;
    sequence: number;
    revision: number;
    settled: boolean;
    promise: Promise<unknown>;
    resolve(value: unknown): void;
    reject(reason: unknown): void;
}

interface MutationSecurity {
    getMutationHeaders(): Promise<Record<string, string>>;
    peekCachedToken?(): string;
    refreshToken?(options?: { freshOnly?: boolean }): Promise<string>;
}

declare const window: Window & {
    nekoPromptShared?: PromptShared;
    nekoLocalMutationSecurity?: MutationSecurity;
    __nekoStorageLocationStartupBarrier?: Promise<{ canContinue?: boolean } | undefined>;
    logTutorialFlow?(step: string, payload: Record<string, unknown>): void;
};

export function init(): void {
    'use strict';

    const FLOW_LOG_PREFIX_FALLBACK = '[PromptFlow]';
    const PROMPT_DISPLAY_BATCH_WINDOW_MS = 80;

    function createPromptDisplayCoordinator(defaultBatchWindowMs: number) {
        const queuedRequests: DisplayRequest[] = [];
        const keyedRequests = new Map<string, DisplayRequest>();
        let activeRequest: DisplayRequest | null = null;
        let drainTimer: ReturnType<typeof setTimeout> | null = null;
        let drainInProgress = false;
        let nextSequence = 1;
        let queueVersion = 0;

        function normalizePriority(value: unknown) {
            const number = Number(value);
            return Number.isFinite(number) ? number : 0;
        }

        function normalizeDelay(value: unknown) {
            const number = Number(value);
            return Number.isFinite(number) && number >= 0 ? number : 0;
        }

        function clearRequestKey(request: DisplayRequest) {
            if (!request || !request.key) {
                return;
            }
            if (keyedRequests.get(request.key) === request) {
                keyedRequests.delete(request.key);
            }
        }

        function bumpQueueVersion() {
            queueVersion += 1;
        }

        function settleRequest(request: DisplayRequest, method: "resolve" | "reject", value: unknown) {
            if (!request || request.settled) {
                return;
            }
            request.settled = true;
            clearRequestKey(request);
            request[method](value);
        }

        function removeQueuedRequest(request: DisplayRequest) {
            const index = queuedRequests.indexOf(request);
            if (index < 0) {
                return false;
            }
            queuedRequests.splice(index, 1);
            bumpQueueVersion();
            return true;
        }

        function sortQueuedRequests() {
            queuedRequests.sort(function (left, right) {
                if (right.priority !== left.priority) {
                    return right.priority - left.priority;
                }
                return left.sequence - right.sequence;
            });
        }

        function peekNextRequest() {
            if (!queuedRequests.length) {
                return null;
            }
            sortQueuedRequests();
            return queuedRequests[0] || null;
        }

        function isRequestCurrentAfterGuard(request: DisplayRequest, revisionSnapshot: number, versionSnapshot: number) {
            if (!request || request.settled || request.revision !== revisionSnapshot) {
                return false;
            }

            if (queueVersion !== versionSnapshot && peekNextRequest() !== request) {
                return false;
            }

            return true;
        }

        function scheduleDrain(delayMs?: number) {
            if (activeRequest || drainTimer || !queuedRequests.length) {
                return;
            }

            const waitMs = normalizeDelay(
                typeof delayMs === 'number'
                    ? delayMs
                    : defaultBatchWindowMs
            );
            drainTimer = setTimeout(function () {
                drainTimer = null;
                void drainQueue();
            }, waitMs);
        }

        async function drainQueue() {
            if (activeRequest || drainInProgress) {
                return;
            }

            drainInProgress = true;
            try {
                while (!activeRequest && queuedRequests.length) {
                    const nextRequest = peekNextRequest();
                    if (!nextRequest) {
                        return;
                    }

                    const versionBeforeCheck = queueVersion;
                    const revisionBeforeCheck = nextRequest.revision;
                    let canDisplay = true;
                    try {
                        if (typeof nextRequest.shouldDisplay === 'function') {
                            canDisplay = await nextRequest.shouldDisplay();
                        }
                    } catch (error) {
                        removeQueuedRequest(nextRequest);
                        settleRequest(nextRequest, 'reject', error);
                        continue;
                    }

                    // Re-run arbitration after async guards so stale guard results
                    // cannot authorize a newer request revision or skip a higher-priority
                    // request that arrived while the guard was in flight.
                    if (!isRequestCurrentAfterGuard(nextRequest, revisionBeforeCheck, versionBeforeCheck)) {
                        continue;
                    }

                    if (!removeQueuedRequest(nextRequest)) {
                        continue;
                    }
                    if (!canDisplay) {
                        settleRequest(nextRequest, 'resolve', null);
                        continue;
                    }

                    activeRequest = nextRequest;
                    try {
                        const result = await nextRequest.display();
                        settleRequest(nextRequest, 'resolve', result);
                    } catch (error) {
                        settleRequest(nextRequest, 'reject', error);
                    } finally {
                        activeRequest = null;
                    }
                }
            } finally {
                drainInProgress = false;
                if (queuedRequests.length) {
                    scheduleDrain(0);
                }
            }
        }

        function requestPromptDisplay(options: PromptRequest) {
            const requestOptions = options || {};
            if (typeof requestOptions.display !== 'function') {
                return Promise.reject(new Error('prompt_display_handler_required'));
            }

            const key = typeof requestOptions.key === 'string' && requestOptions.key
                ? requestOptions.key
                : '';
            if (key) {
                const existingRequest = keyedRequests.get(key);
                if (existingRequest) {
                    if (!existingRequest.settled && existingRequest !== activeRequest) {
                        existingRequest.priority = normalizePriority(requestOptions.priority);
                        existingRequest.revision += 1;
                        existingRequest.shouldDisplay = requestOptions.shouldDisplay;
                        existingRequest.display = requestOptions.display;
                        bumpQueueVersion();
                        scheduleDrain(0);
                    }
                    return existingRequest.promise;
                }
            }

            let resolvePromise!: (value: unknown) => void;
            let rejectPromise!: (reason: unknown) => void;
            const request: DisplayRequest = {
                key: key,
                priority: normalizePriority(requestOptions.priority),
                sequence: nextSequence++,
                revision: 1,
                shouldDisplay: requestOptions.shouldDisplay,
                display: requestOptions.display,
                settled: false,
                promise: new Promise(function (resolve, reject) {
                    resolvePromise = resolve;
                    rejectPromise = reject;
                }),
                resolve: resolvePromise,
                reject: rejectPromise,
            };

            if (key) {
                keyedRequests.set(key, request);
            }
            queuedRequests.push(request);
            bumpQueueVersion();
            scheduleDrain();
            return request.promise;
        }

        return {
            requestPromptDisplay: requestPromptDisplay,
        };
    }

    const promptDisplayCoordinator = createPromptDisplayCoordinator(PROMPT_DISPLAY_BATCH_WINDOW_MS);

    // ---------------------------------------------------------------------
    // Local-mutation CSRF security helper.
    //
    // Backend `_validate_local_mutation_request` (main_routers/system_router.py)
    // rejects POSTs to /api/(tutorial|autostart)-prompt/* without a valid
    // X-CSRF-Token header. The token is shipped to the page via the
    // `autostart_csrf_token` field of /api/config/page_config.
    //
    // Contract exercised by tests/frontend/test_home_prompt_flow.py:
    //   - On first mutation, read the token after the storage startup barrier.
    //   - If the server responds 403 with `error_code: 'csrf_validation_failed'`,
    //     refetch /api/config/page_config once, pick up the fresh token, and
    //     retry the original request once only when the refresh gives a token.
    //     Subsequent requests reuse the refreshed token.
    // ---------------------------------------------------------------------
    const CSRF_HEADER_NAME = 'X-CSRF-Token';
    const PAGE_CONFIG_URL = '/api/config/page_config';
    let pageUnloadStarted = false;

    function markPageUnloadStarted() {
        pageUnloadStarted = true;
    }

    window.addEventListener('beforeunload', markPageUnloadStarted, true);
    window.addEventListener('pagehide', markPageUnloadStarted, true);

    function extractAutostartCsrfToken(source: { autostart_csrf_token?: unknown } | null) {
        if (!source || typeof source !== 'object') {
            return '';
        }
        const token = source.autostart_csrf_token;
        return typeof token === 'string' ? token : '';
    }

    function createLocalMutationSecurity() {
        let cachedToken = '';
        let refreshPromise: Promise<string> | null = null;

        function resolveCharacterNameParam() {
            try {
                const urlParams = new URLSearchParams(window.location.search);
                const name = urlParams.get('lanlan_name') || '';
                return name ? ('?lanlan_name=' + encodeURIComponent(name)) : '';
            } catch (_) {
                return '';
            }
        }

        const TOKEN_REQUEST_TIMEOUT_MS = 10000;

        async function fetchPageConfigToken() {
            // Storage selection owns startup; unrelated renderer readiness does not.
            const storageBarrier = window.__nekoStorageLocationStartupBarrier;
            if (storageBarrier && typeof storageBarrier.then === 'function') {
                try {
                    const decision = await storageBarrier;
                    if (decision?.canContinue === false) return '';
                } catch (_) {
                    return '';
                }
            }

            const controller = typeof AbortController === 'function' ? new AbortController() : null;
            let timer;
            const deadline = new Promise<string>(resolve => {
                timer = setTimeout(() => {
                    resolve('');
                    controller?.abort();
                }, TOKEN_REQUEST_TIMEOUT_MS);
            });
            const request = (async () => {
                try {
                    const response = await fetch(PAGE_CONFIG_URL + resolveCharacterNameParam(), {
                        cache: 'no-store',
                        signal: controller?.signal,
                    });
                    return response.ok ? extractAutostartCsrfToken(await response.json()) : '';
                } catch (_) {
                    return '';
                }
            })();
            try {
                return await Promise.race([request, deadline]);
            } finally {
                clearTimeout(timer);
            }
        }

        async function getToken() {
            if (refreshPromise) return (await refreshPromise) || cachedToken;
            return cachedToken || refreshToken();
        }

        async function refreshToken({ freshOnly = false } = {}) {
            if (!refreshPromise) {
                // Bootstrap and explicit refresh share the same direct read.
                refreshPromise = fetchPageConfigToken().then(token => {
                    if (token) cachedToken = token;
                    return token;
                }).finally(() => {
                    refreshPromise = null;
                });
            }
            const token = await refreshPromise;
            return freshOnly ? token : token || cachedToken;
        }

        function peekCachedToken() {
            return cachedToken || '';
        }

        async function getMutationHeaders() {
            const token = await getToken();
            const headers: Record<string, string> = {};
            if (token) {
                headers[CSRF_HEADER_NAME] = token;
            }
            return headers;
        }

        return {
            getMutationHeaders: getMutationHeaders,
            peekCachedToken: peekCachedToken,
            refreshToken: refreshToken,
        };
    }

    if (!window.nekoLocalMutationSecurity) {
        window.nekoLocalMutationSecurity = createLocalMutationSecurity();
    }

    function createPromptTools(options?: PromptToolOptions): PromptTools {
        const toolOptions = options || {};
        const flowPrefix = typeof toolOptions.flowPrefix === 'string' && toolOptions.flowPrefix
            ? toolOptions.flowPrefix
            : FLOW_LOG_PREFIX_FALLBACK;
        const loggerName = typeof toolOptions.loggerName === 'string' && toolOptions.loggerName
            ? toolOptions.loggerName
            : 'Prompt';

        function shortToken(value: unknown, length?: number) {
            if (!value) return 'none';
            const sliceLength = typeof length === 'number' && Number.isFinite(length) && length > 0 ? length : 8;
            return String(value).slice(0, sliceLength);
        }

        function describeTarget(target: unknown) {
            if (!(target instanceof Element)) {
                return 'unknown';
            }
            const tag = target.tagName ? target.tagName.toLowerCase() : 'unknown';
            const id = target.id ? ('#' + target.id) : '';
            const className = typeof target.className === 'string'
                ? target.className.trim().split(/\s+/).filter(Boolean).slice(0, 2).join('.')
                : '';
            return tag + id + (className ? ('.' + className) : '');
        }

        function logFlow(step: string, details?: Record<string, unknown>) {
            const payload = details || {};
            if (
                window.universalTutorialManager
                && typeof window.universalTutorialManager.logTutorialFlow === 'function'
            ) {
                window.universalTutorialManager.logTutorialFlow(step, payload);
                return;
            }
            if (typeof window.logTutorialFlow === 'function') {
                window.logTutorialFlow(step, payload);
                return;
            }
            console.log(flowPrefix + ' ' + step, payload);
        }

        function translate(key: string, fallback?: string) {
            // window.safeT 仅按 typeof === 'string' 判断，i18next 缺 key 时
            // 会把原始 key 作为字符串返回。这里显式检测 key-literal 回退，
            // 保证 call site 给的中文 fallback 能真正生效。
            const fallbackText = typeof fallback === 'string' ? fallback : key;
            if (typeof window.t === 'function') {
                const translated = window.t(key);
                if (translated && typeof translated === 'string' && translated !== key) {
                    return translated;
                }
            }
            return fallbackText;
        }

        function normalizeMs(value: unknown) {
            const number = Number(value);
            return Number.isFinite(number) && number > 0 ? number : 0;
        }

        function isMutationMethod(method: string) {
            const upper = String(method || 'GET').toUpperCase();
            return upper !== 'GET' && upper !== 'HEAD' && upper !== 'OPTIONS';
        }

        async function mergeMutationHeaders(headers: Record<string, string>, method: string) {
            if (!isMutationMethod(method)) {
                return headers;
            }
            const helper = window.nekoLocalMutationSecurity;
            if (!helper || typeof helper.getMutationHeaders !== 'function') {
                return headers;
            }
            try {
                const extra = await helper.getMutationHeaders();
                if (extra && typeof extra === 'object') {
                    return Object.assign({}, headers, extra);
                }
            } catch (error) {
                console.warn(
                    '[' + loggerName + '] getMutationHeaders failed, sending request without CSRF header:',
                    error
                );
            }
            return headers;
        }

        async function readCsrfFailureMarker(response: Response) {
            // We need to inspect the 403 body without consuming it for callers.
            // Callers never receive the raw Response for failed requests
            // (requestJson just throws), so it is safe to read the body here.
            try {
                const cloned = typeof response.clone === 'function' ? response.clone() : response;
                const body = await cloned.json();
                if (body && body.error_code === 'csrf_validation_failed') {
                    return true;
                }
            } catch (_) {
                // Not JSON, not our structured rejection — fall through.
            }
            return false;
        }

        async function buildHttpError(response: Response) {
            const status = Number(response && response.status) || 0;
            const error = new Error('HTTP ' + status) as Error & { status: number; code: string; responseBody?: unknown };
            error.status = status;
            error.code = status ? ('http_' + status) : '';
            try {
                const cloned = typeof response.clone === 'function' ? response.clone() : response;
                const body = await cloned.json();
                if (body && typeof body === 'object') {
                    if (body.error) {
                        error.message = String(body.error);
                    }
                    if (body.error_code) {
                        error.code = String(body.error_code);
                    }
                    error.responseBody = body;
                }
            } catch (_) {
                // Best-effort structured error enrichment only.
            }
            return error;
        }

        function isUnloadContext() {
            return pageUnloadStarted || document.visibilityState === 'hidden';
        }

        async function requestJson<T = unknown>(url: string, options?: PromptFetchOptions): Promise<T> {
            const requestOptions = options || {};
            const hasJsonBody = Object.prototype.hasOwnProperty.call(requestOptions, 'json');
            const method = requestOptions.method || 'GET';
            const baseHeaders = Object.assign({}, requestOptions.headers);
            if (hasJsonBody && !baseHeaders['Content-Type']) {
                baseHeaders['Content-Type'] = 'application/json';
            }

            const body = hasJsonBody ? JSON.stringify(requestOptions.json || {}) : requestOptions.body;

            async function sendOnce(headers: Record<string, string>) {
                return fetch(url, {
                    method: method,
                    headers: headers,
                    body: body,
                    keepalive: !!requestOptions.keepalive,
                    cache: requestOptions.cache,
                });
            }

            const headersWithCsrf = await mergeMutationHeaders(baseHeaders, method);
            let response = await sendOnce(headersWithCsrf);

            if (
                response.status === 403
                && isMutationMethod(method)
                && window.nekoLocalMutationSecurity
                && typeof window.nekoLocalMutationSecurity.refreshToken === 'function'
                && await readCsrfFailureMarker(response)
            ) {
                const token = await window.nekoLocalMutationSecurity.refreshToken({ freshOnly: true });
                if (token) {
                    const retryHeaders = Object.assign({}, headersWithCsrf, { [CSRF_HEADER_NAME]: token });
                    response = await sendOnce(retryHeaders);
                }
            }

            if (!response.ok) {
                throw await buildHttpError(response);
            }
            return response.json();
        }

        async function fireAndForgetJson(url: string, payload: unknown) {
            let beaconPayload = payload || {};
            try {
                const helper = window.nekoLocalMutationSecurity;
                if (helper) {
                    let token = '';
                    if (typeof helper.peekCachedToken === 'function') {
                        token = helper.peekCachedToken();
                    }
                    if (!token && !isUnloadContext() && typeof helper.getMutationHeaders === 'function') {
                        const headers = await helper.getMutationHeaders();
                        token = headers && headers[CSRF_HEADER_NAME];
                    }
                    if (token) {
                        beaconPayload = Object.assign({}, beaconPayload, { _csrf_token: token });
                    }
                }
            } catch (error) {
                console.warn('[' + loggerName + '] getMutationHeaders for sendBeacon failed:', error);
            }

            const body = JSON.stringify(beaconPayload);
            try {
                if (navigator.sendBeacon && typeof Blob === 'function') {
                    const queued = navigator.sendBeacon(
                        url,
                        new Blob([body], { type: 'application/json' })
                    );
                    if (queued) {
                        return Promise.resolve({ ok: true, beaconQueued: true });
                    }
                }
            } catch (error) {
                console.warn('[' + loggerName + '] sendBeacon failed:', error);
            }
            return requestJson(url, {
                method: 'POST',
                json: payload,
                keepalive: true,
            });
        }

        function isForegroundActive() {
            if (document.visibilityState !== 'visible') return false;
            if (typeof document.hasFocus === 'function') {
                try {
                    return document.hasFocus();
                } catch (_) {
                    return true;
                }
            }
            return true;
        }

        function attachForegroundTracker(state: ForegroundTrackerState) {
            function syncForegroundWindow() {
                const now = Date.now();
                if (isForegroundActive()) {
                    if (state.foregroundStartedAt === null) {
                        state.foregroundStartedAt = now;
                        return;
                    }
                    state.pendingForegroundMs += Math.max(0, now - state.foregroundStartedAt);
                    state.foregroundStartedAt = now;
                    return;
                }
                if (state.foregroundStartedAt !== null) {
                    state.pendingForegroundMs += Math.max(0, now - state.foregroundStartedAt);
                    state.foregroundStartedAt = null;
                }
            }

            function consumeForegroundDelta() {
                syncForegroundWindow();
                const delta = state.pendingForegroundMs;
                state.pendingForegroundMs = 0;
                return delta;
            }

            return {
                syncForegroundWindow: syncForegroundWindow,
                consumeForegroundDelta: consumeForegroundDelta,
            };
        }

        function createFastHeartbeatScheduler(state: FastHeartbeatState, sendHeartbeat: () => void, delayMs: number) {
            const scheduleDelay = normalizeMs(delayMs);
            return function scheduleFastHeartbeat() {
                if (!state.initialized) return;
                if (state.fastHeartbeatTimer) return;
                state.fastHeartbeatTimer = setTimeout(function () {
                    state.fastHeartbeatTimer = null;
                    void sendHeartbeat();
                }, scheduleDelay);
            };
        }

        function isPromptOverlayTarget(target: unknown) {
            if (!(target instanceof Element)) {
                return false;
            }
            return Boolean(target.closest('.modal-overlay'));
        }

        function isWeakHomePointerTarget(target: unknown) {
            if (!(target instanceof Element) || isPromptOverlayTarget(target)) {
                return false;
            }

            return Boolean(target.closest(
                'button, a[href], summary, [role="button"], [data-home-action]'
            ));
        }

        function isWeakHomeFocusTarget(target: unknown) {
            if (!(target instanceof Element) || isPromptOverlayTarget(target)) {
                return false;
            }

            return Boolean(target.closest('input, select, textarea, [contenteditable="true"]'));
        }

        function isWeakHomeChangeTarget(target: unknown) {
            if (!(target instanceof Element) || isPromptOverlayTarget(target)) {
                return false;
            }

            return Boolean(target.closest('input, select, textarea'));
        }

        return {
            shortToken: shortToken,
            describeTarget: describeTarget,
            logFlow: logFlow,
            translate: translate,
            normalizeMs: normalizeMs,
            requestJson: requestJson,
            fireAndForgetJson: fireAndForgetJson,
            attachForegroundTracker: attachForegroundTracker,
            createFastHeartbeatScheduler: createFastHeartbeatScheduler,
            requestPromptDisplay: promptDisplayCoordinator.requestPromptDisplay,
            isWeakHomePointerTarget: isWeakHomePointerTarget,
            isWeakHomeFocusTarget: isWeakHomeFocusTarget,
            isWeakHomeChangeTarget: isWeakHomeChangeTarget,
        };
    }

    window.nekoPromptShared = Object.assign({}, window.nekoPromptShared, {
        createPromptTools: createPromptTools,
    });
}
