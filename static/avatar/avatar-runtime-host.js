/**
 * Unified AvatarRuntimeHost for Live2D / VRM / MMD / PNGTuber runtimes.
 *
 * Responsibilities:
 * - Own a single monotonic `switchToken` for last-writer-wins avatar switching
 *   without serializing behind hung loaders (e.g., stuck VRM GLTFLoader).
 * - Enforce a symmetric `AvatarAdapter` + `AvatarFramePacingContract` across
 *   all four avatar runtimes.
 * - Provide unified `forActive`, `forEachAdapter`, `getCaptureDrawable`,
 *   `getFloatingAnchor`, and `subscribe` entry points.
 * - Dispatch the unified `neko:avatar-floating-buttons-ready` event while
 *   preserving the legacy `live2d-floating-buttons-ready` compatibility alias
 *   without double-firing.
 *
 * Invariants:
 * - Zero `requestAnimationFrame` / `setInterval` loops of its own.
 * - Zero inline `style.pointerEvents` mutations.
 */
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) {
        module.exports = api;
    }
    if (root) {
        root.AVATAR_RUNTIME_KINDS = api.AVATAR_KINDS;
        root.createAvatarRuntimeHost = api.createAvatarRuntimeHost;
        if (!root.AvatarRuntimeHost) {
            root.AvatarRuntimeHost = api.createAvatarRuntimeHost({
                window: root,
                document: root.document || null
            });
        }
    }
})(typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : this), function () {
    'use strict';

    const AVATAR_KINDS = Object.freeze(['live2d', 'vrm', 'mmd', 'pngtuber']);
    const AVATAR_KIND_SET = new Set(AVATAR_KINDS);
    // Normalized gaze (positive Y is up). A break stays quiet without
    // pretending that the character is still working on a manuscript.
    const DESK = Object.freeze({ x: -0.24, y: -0.48, idleSpeed: 0.5 });
    const BREAK = Object.freeze({ x: -0.32, y: -0.09, idleSpeed: 0.5 });
    const WORK_MOTION_CHECK = Object.freeze({ forWorkPose: true });

    const REQUIRED_FRAME_PACING_METHODS = Object.freeze([
        '_enterIdleTickMode',
        '_exitIdleTickMode',
        '_hasRenderActivity',
        'boostInteractiveFPS'
    ]);

    const REQUIRED_ADAPTER_METHODS = Object.freeze([
        'getManager',
        'isMounted',
        'mount',
        'unmount',
        'pauseRendering',
        'resumeRendering',
        'cleanupUI',
        'setLocked',
        'isLocked',
        'getCaptureDrawable',
        'getFloatingAnchor'
    ]);

    function isThenable(value) {
        return value !== null
            && (typeof value === 'object' || typeof value === 'function')
            && typeof value.then === 'function';
    }

    function normalizeAvatarKind(rawKind, rawSubType) {
        const kind = typeof rawKind === 'string' ? rawKind.trim().toLowerCase() : '';
        if (!kind) return null;
        if (AVATAR_KIND_SET.has(kind)) return kind;
        if (kind === 'live3d') {
            const sub = typeof rawSubType === 'string' ? rawSubType.trim().toLowerCase() : '';
            return sub === 'mmd' ? 'mmd' : 'vrm';
        }
        return null;
    }

    function validateAdapter(adapter) {
        if (!adapter || typeof adapter !== 'object') {
            throw new TypeError('[AvatarRuntimeHost] Adapter must be a non-null object');
        }
        if (!AVATAR_KIND_SET.has(adapter.kind)) {
            throw new TypeError(`[AvatarRuntimeHost] Unsupported adapter kind: ${String(adapter.kind)}`);
        }
        if (typeof adapter.containerId !== 'string' || !adapter.containerId.trim()) {
            throw new TypeError(`[AvatarRuntimeHost] Adapter "${adapter.kind}" must provide a non-empty containerId`);
        }
        if (typeof adapter.prefix !== 'string' || !adapter.prefix.trim()) {
            throw new TypeError(`[AvatarRuntimeHost] Adapter "${adapter.kind}" must provide a non-empty prefix`);
        }
        if (!('_idleTickMode' in adapter)) {
            throw new TypeError(`[AvatarRuntimeHost] Adapter "${adapter.kind}" missing frame-pacing property "_idleTickMode"`);
        }
        if (!('_idleTickFps' in adapter)) {
            throw new TypeError(`[AvatarRuntimeHost] Adapter "${adapter.kind}" missing frame-pacing property "_idleTickFps"`);
        }
        for (const methodName of REQUIRED_FRAME_PACING_METHODS) {
            if (typeof adapter[methodName] !== 'function') {
                throw new TypeError(`[AvatarRuntimeHost] Adapter "${adapter.kind}" missing frame-pacing method "${methodName}()"`);
            }
        }
        for (const methodName of REQUIRED_ADAPTER_METHODS) {
            if (typeof adapter[methodName] !== 'function') {
                throw new TypeError(`[AvatarRuntimeHost] Adapter "${adapter.kind}" missing required method "${methodName}()"`);
            }
        }
    }

    function dispatchWindowEvent(win, eventName, detail) {
        if (!win || typeof win.dispatchEvent !== 'function') return;
        let event = null;
        if (typeof win.CustomEvent === 'function') {
            event = detail !== undefined ? new win.CustomEvent(eventName, { detail }) : new win.CustomEvent(eventName);
        } else if (typeof CustomEvent === 'function') {
            event = detail !== undefined ? new CustomEvent(eventName, { detail }) : new CustomEvent(eventName);
        } else {
            event = { type: eventName, detail };
        }
        win.dispatchEvent(event);
    }

    function createAvatarRuntimeHost(options = {}) {
        const win = options.window || (typeof window !== 'undefined' ? window : null);
        const doc = options.document || (win && win.document) || (typeof document !== 'undefined' ? document : null);

        const adapters = new Map();
        const listeners = new Set();
        const inFlightByKind = new Map();
        const adapterSupersededTokenByKind = new Map();

        let switchToken = 0;
        let activeKind = null;
        let activeMeta = null;
        let latestRequestedKind = null;
        let isDestroyed = false;
        let suppressLegacyBridge = false;
        const pendingExternalLegacySuppressTokens = [];

        function emit(payload) {
            if (listeners.size === 0) return;
            const snapshot = Array.from(listeners);
            for (const listener of snapshot) {
                try {
                    listener(payload);
                } catch (err) {
                    console.warn('[AvatarRuntimeHost] subscriber error:', err);
                }
            }
        }

        function safeCall(fn, label) {
            try {
                return fn();
            } catch (err) {
                console.warn(`[AvatarRuntimeHost] ${label} failed:`, err);
                return undefined;
            }
        }

        function getOrderedAdapters() {
            const ordered = [];
            for (const kind of AVATAR_KINDS) {
                const adapter = adapters.get(kind);
                if (adapter) ordered.push(adapter);
            }
            for (const [kind, adapter] of adapters.entries()) {
                if (!AVATAR_KIND_SET.has(kind)) ordered.push(adapter);
            }
            return ordered;
        }

        function resolveMountedKind(excludeKind = null) {
            for (const adapter of getOrderedAdapters()) {
                if (excludeKind && adapter.kind === excludeKind) continue;
                const mounted = safeCall(() => adapter.isMounted(), `${adapter.kind}.isMounted`);
                if (mounted) return adapter.kind;
            }
            return null;
        }

        function getActiveKind() {
            if (activeKind && adapters.has(activeKind)) {
                const activeAdapter = adapters.get(activeKind);
                if (safeCall(() => activeAdapter.isMounted(), `${activeKind}.isMounted`)) {
                    return activeKind;
                }
                const mountedKind = resolveMountedKind();
                if (mountedKind) {
                    return mountedKind;
                }
                if (activeMeta && activeMeta.prepareOnly === true) {
                    return activeKind;
                }
                return null;
            }
            return resolveMountedKind();
        }

        function getActiveAdapter() {
            const kind = getActiveKind();
            return kind ? (adapters.get(kind) || null) : null;
        }

        function getActiveManager() {
            const adapter = getActiveAdapter();
            return adapter ? (safeCall(() => adapter.getManager(), `${adapter.kind}.getManager`) || null) : null;
        }

        // Read only this window's current role. Nothing to save or restore,
        // even when the user changes tracking preferences during work.
        function getWorkPose(manager) {
            const surface = win?.__nekoLifeSurface;
            if (surface?.mode !== 'work' || isDestroyed || !surface.lanlan_name || win.nekoWindowRole?.leaving
                || win.appState?.isSwitchingCatgirl || surface.lanlan_name !== win.lanlan_config?.lanlan_name
                || win.isInTutorial || win.nekoYuiGuideFaceForwardLock
                || doc?.body?.classList?.contains?.('neko-game-active')
                || doc?.body?.classList?.contains?.('neko-gal-curtain-on')) return null;
            if (manager) {
                if (activeKind && adapters.get(activeKind)?.getManager() !== manager) return null;
                if (manager._embed || manager._renderingPaused || manager._isDraggingModel || manager.currentModel?.dragging
                    || manager.isDragging || manager.interaction?.isDragging || manager._dragState
                    || manager._touchZoomState || manager._parameterEditingMode || manager._currentClickEffectId
                    || manager.hasActiveActionMotion?.(manager.currentModel, WORK_MOTION_CHECK)
                    || (manager.animation?.vrmaIsPlaying && !manager.animation.isIdleAnimation)
                    || manager.animationModule?.isPaused || manager._currentAnimationMode === 'dance'
                    || manager.layeredTransientSlots?.length || manager.layeredAssetActionActive
                    || manager.layeredStateReturnTimer) return null;
                if (!win.NekoFaceBridge?.holding && manager.isAvatarPerformanceCapabilityLocked?.('lookAt')) return null;
            }
            return surface.working === true ? DESK : BREAK;
        }

        function registerAdapter(adapter) {
            validateAdapter(adapter);
            if (isDestroyed) {
                return function noopUnregister() {};
            }
            const previousAdapter = adapters.get(adapter.kind);
            adapters.set(adapter.kind, adapter);
            if (previousAdapter && previousAdapter !== adapter) {
                adapterSupersededTokenByKind.delete(adapter.kind);
                if (activeKind === adapter.kind) {
                    activeKind = null;
                    activeMeta = null;
                }
                if (latestRequestedKind === adapter.kind) {
                    latestRequestedKind = activeKind || null;
                }
            }
            emit({
                type: 'adapter-registered',
                kind: adapter.kind,
                adapter
            });
            return function unregisterAdapter() {
                if (adapters.get(adapter.kind) === adapter) {
                    adapters.delete(adapter.kind);
                    adapterSupersededTokenByKind.delete(adapter.kind);
                    if (activeKind === adapter.kind) {
                        activeKind = null;
                        activeMeta = null;
                    }
                    if (latestRequestedKind === adapter.kind) {
                        latestRequestedKind = activeKind || null;
                    }
                    emit({
                        type: 'adapter-unregistered',
                        kind: adapter.kind
                    });
                }
            };
        }

        function hasAdapter(kind) {
            const normalized = normalizeAvatarKind(kind);
            return normalized ? adapters.has(normalized) : false;
        }

        function getAdapter(kind) {
            const normalized = normalizeAvatarKind(kind);
            return normalized ? (adapters.get(normalized) || null) : null;
        }

        function listRegisteredKinds() {
            return getOrderedAdapters().map((adapter) => adapter.kind);
        }

        function isInFlight(kind) {
            const set = inFlightByKind.get(kind);
            return Boolean(set && set.size > 0);
        }

        function addInFlight(kind, token) {
            let set = inFlightByKind.get(kind);
            if (!set) {
                set = new Set();
                inFlightByKind.set(kind, set);
            }
            set.add(token);
        }

        function removeInFlight(kind, token) {
            const set = inFlightByKind.get(kind);
            if (!set) return;
            set.delete(token);
            if (set.size === 0) {
                inFlightByKind.delete(kind);
            }
        }

        function checkStale(options) {
            if (isDestroyed) {
                return true;
            }
            if (options && options.guard && typeof options.guard.isStale === 'function' && options.guard.isStale()) {
                return true;
            }
            if (options && typeof options.isStale === 'function' && options.isStale()) {
                return true;
            }
            return false;
        }

        function unmountOthers(targetKind, reason = 'switch', unmountOptions = {}) {
            if (isDestroyed) {
                return { stale: true };
            }
            const normalizedTarget = normalizeAvatarKind(targetKind);
            const forceAllOthers = unmountOptions.forceAllOthers !== false;
            const others = getOrderedAdapters().filter((adapter) => adapter.kind !== normalizedTarget);
            let hasError = false;
            let firstError = null;
            const recordError = (err) => {
                if (!hasError) {
                    hasError = true;
                    firstError = err;
                }
            };
            const finishRun = () => {
                if (checkStale(unmountOptions)) {
                    return { stale: true };
                }
                if (hasError) {
                    throw firstError;
                }
                return { stale: false };
            };

            function runStep(index) {
                for (let i = index; i < others.length; i += 1) {
                    if (checkStale(unmountOptions)) {
                        return { stale: true };
                    }
                    const adapter = others[i];
                    if (adapters.get(adapter.kind) !== adapter) {
                        continue;
                    }
                    const wasActive = activeKind === adapter.kind;
                    const wasMounted = Boolean(safeCall(() => adapter.isMounted(), `${adapter.kind}.isMounted`));
                    const wasInFlight = isInFlight(adapter.kind);
                    if (!forceAllOthers && !wasActive && !wasMounted && !wasInFlight) {
                        continue;
                    }
                    adapterSupersededTokenByKind.delete(adapter.kind);
                    const invokeUnmountHook = (hookName) => {
                        const hook = unmountOptions && typeof unmountOptions[hookName] === 'function'
                            ? unmountOptions[hookName]
                            : null;
                        if (!hook) return;
                        try {
                            hook(adapter.kind, reason);
                        } catch (hookErr) {
                            console.warn(`[AvatarRuntimeHost] ${hookName}("${adapter.kind}", "${reason}") failed:`, hookErr);
                        }
                    };
                    let res;
                    invokeUnmountHook('onBeforeAdapterUnmount');
                    try {
                        res = adapter.unmount(reason, {
                            nextKind: normalizedTarget,
                            token: unmountOptions.guard ? unmountOptions.guard.token : switchToken,
                            isStale: () => checkStale(unmountOptions) || adapters.get(adapter.kind) !== adapter
                        });
                    } catch (err) {
                        console.warn(`[AvatarRuntimeHost] unmount("${adapter.kind}", "${reason}") failed:`, err);
                        invokeUnmountHook('onAfterAdapterUnmount');
                        recordError(err);
                        continue;
                    }
                    const finalizeItem = () => {
                        const staleNow = checkStale(unmountOptions);
                        const adapterCurrent = adapters.get(adapter.kind) === adapter;
                        if (!staleNow && adapterCurrent && activeKind === adapter.kind) {
                            activeKind = null;
                            activeMeta = null;
                        }
                        if (!isDestroyed
                            && adapterCurrent
                            && (wasActive || wasMounted || wasInFlight)
                            && (!staleNow || (activeKind !== adapter.kind && latestRequestedKind !== adapter.kind))) {
                            emit({
                                type: 'unmounted',
                                kind: adapter.kind,
                                reason,
                                nextKind: normalizedTarget
                            });
                        }
                    };
                    if (isThenable(res)) {
                        return res.then(
                            () => {
                                invokeUnmountHook('onAfterAdapterUnmount');
                                finalizeItem();
                                if (checkStale(unmountOptions)) {
                                    return { stale: true };
                                }
                                return runStep(i + 1);
                            },
                            (err) => {
                                console.warn(`[AvatarRuntimeHost] async unmount("${adapter.kind}", "${reason}") failed:`, err);
                                invokeUnmountHook('onAfterAdapterUnmount');
                                recordError(err);
                                if (checkStale(unmountOptions)) {
                                    return { stale: true };
                                }
                                return runStep(i + 1);
                            }
                        );
                    }
                    invokeUnmountHook('onAfterAdapterUnmount');
                    finalizeItem();
                }
                return finishRun();
            }

            return runStep(0);
        }

        function createGuard(token, kind, expectedAdapter) {
            const isAdapterCurrent = () => !expectedAdapter || adapters.get(kind) === expectedAdapter;
            return Object.freeze({
                token,
                kind,
                isStale() {
                    return isDestroyed || token !== switchToken || !isAdapterCurrent();
                },
                assertCurrent() {
                    if (isDestroyed || token !== switchToken || !isAdapterCurrent()) {
                        const err = new Error(`Avatar switch ${token} superseded by ${switchToken}`);
                        err.name = 'AvatarSwitchSuperseded';
                        throw err;
                    }
                }
            });
        }

        function cleanupStaleWinner(adapter, token, targetKind) {
            const currentAdapter = adapters.get(targetKind) || null;
            if (currentAdapter === adapter && latestRequestedKind === targetKind) {
                return;
            }
            if (currentAdapter === adapter && adapterSupersededTokenByKind.get(targetKind) === switchToken) {
                return;
            }
            if (currentAdapter && currentAdapter !== adapter) {
                return;
            }
            try {
                const res = adapter.unmount('stale-switch', {
                    token,
                    supersededBy: switchToken,
                    nextKind: latestRequestedKind,
                    isStale: () => {
                        const activeNow = adapters.get(targetKind) || null;
                        return (activeNow === adapter && (
                            latestRequestedKind === targetKind
                            || adapterSupersededTokenByKind.get(targetKind) === switchToken
                        )) || Boolean(activeNow && activeNow !== adapter);
                    }
                });
                if (isThenable(res)) {
                    res.catch((err) => {
                        console.warn(`[AvatarRuntimeHost] stale cleanup("${targetKind}") failed:`, err);
                    });
                }
            } catch (err) {
                console.warn(`[AvatarRuntimeHost] stale cleanup("${targetKind}") failed:`, err);
            }
        }

        function retirePendingOthers(exceptKind) {
            for (const other of getOrderedAdapters()) {
                if (!other || other.kind === exceptKind) continue;
                if (typeof other.retirePendingCommit === 'function') {
                    safeCall(() => other.retirePendingCommit(), `${other.kind}.retirePendingCommit`);
                }
            }
        }

        function activate(spec = {}) {
            const targetKind = normalizeAvatarKind(spec.kind || spec.modelType, spec.subType || spec.live3dSubType);
            if (isDestroyed) {
                return Promise.resolve({
                    ok: false,
                    stale: true,
                    token: switchToken,
                    kind: targetKind,
                    reason: 'destroyed'
                });
            }
            if (!targetKind) {
                return Promise.resolve({
                    ok: false,
                    stale: false,
                    token: switchToken,
                    kind: null,
                    reason: 'invalid-kind'
                });
            }

            const token = ++switchToken;
            latestRequestedKind = targetKind;
            adapterSupersededTokenByKind.delete(targetKind);
            const adapter = adapters.get(targetKind) || null;
            const guard = createGuard(token, targetKind, adapter);
            const previousKind = getActiveKind();
            const unmountReason = spec.unmountReason || (spec.prepareOnly === true ? 'switch-pending-commit' : 'switch');
            const rollbackRequestedKindIfCurrent = () => {
                if (isDestroyed || switchToken !== token || latestRequestedKind !== targetKind) {
                    return;
                }
                latestRequestedKind = (activeKind && adapters.has(activeKind))
                    ? activeKind
                    : resolveMountedKind(targetKind);
                if (adapter && latestRequestedKind !== targetKind && safeCall(() => adapter.isMounted(), `${targetKind}.isMounted`)) {
                    cleanupStaleWinner(adapter, token, targetKind);
                }
            };

            emit({
                type: 'switch-start',
                token,
                kind: targetKind,
                previousKind,
                spec
            });

            if (!adapter) {
                const handleMissingUnmountError = (err) => {
                    if (guard.isStale()) {
                        return {
                            ok: false,
                            stale: true,
                            token,
                            kind: targetKind,
                            error: err
                        };
                    }
                    rollbackRequestedKindIfCurrent();
                    emit({
                        type: 'switch-error',
                        token,
                        kind: targetKind,
                        phase: 'unmount',
                        error: err,
                        spec
                    });
                    throw err;
                };
                let unmountRes;
                try {
                    unmountRes = unmountOthers(targetKind, unmountReason, {
                        guard,
                        forceAllOthers: spec.forceUnmountOthers !== false
                    });
                } catch (err) {
                    try {
                        return Promise.resolve(handleMissingUnmountError(err));
                    } catch (rethrown) {
                        return Promise.reject(rethrown);
                    }
                }
                const finishMissing = () => {
                    const stale = guard.isStale();
                    if (!stale) {
                        rollbackRequestedKindIfCurrent();
                    }
                    return {
                        ok: false,
                        stale,
                        token,
                        kind: targetKind,
                        reason: 'unregistered-adapter'
                    };
                };
                return isThenable(unmountRes)
                    ? unmountRes.then(finishMissing, handleMissingUnmountError)
                    : Promise.resolve(finishMissing());
            }

            addInFlight(targetKind, token);

            const finishStale = (result, adapterReportedStale = false) => {
                removeInFlight(targetKind, token);
                if (adapterReportedStale) {
                    // 适配器自行报告过期（例如直接 loadPNGTuberAvatar / VRMManager.loadModel 推进了各自
                    // 加载令牌但尚未推进宿主 switchToken）：记录当前 switchToken 下的适配器接管标记以阻止
                    // 更早同类型过期切换误杀在途/已挂载的直接加载，并在宿主仍指向本令牌时重算 latestRequestedKind。
                    if (!isDestroyed && switchToken === token) {
                        adapterSupersededTokenByKind.set(targetKind, switchToken);
                        if (latestRequestedKind === targetKind) {
                            latestRequestedKind = (activeKind && adapters.has(activeKind))
                                ? activeKind
                                : resolveMountedKind();
                        }
                    }
                } else {
                    cleanupStaleWinner(adapter, token, targetKind);
                }
                return {
                    ok: false,
                    stale: true,
                    token,
                    kind: targetKind,
                    result
                };
            };

            const commitMountResult = (result) => {
                const guardStale = guard.isStale();
                if (guardStale || (result && result.stale === true)) {
                    return finishStale(result, !guardStale);
                }
                removeInFlight(targetKind, token);
                if (result && result.aborted === true) {
                    rollbackRequestedKindIfCurrent();
                    return {
                        ok: false,
                        stale: false,
                        aborted: true,
                        token,
                        kind: targetKind,
                        adapter,
                        manager: safeCall(() => adapter.getManager(), `${targetKind}.getManager`) || null,
                        result
                    };
                }
                if (spec.prepareOnly !== true && spec.skipLoad !== true && result && result.mounted === false) {
                    rollbackRequestedKindIfCurrent();
                    const manager = safeCall(() => adapter.getManager(), `${targetKind}.getManager`) || null;
                    emit({
                        type: 'switch-failed',
                        token,
                        kind: targetKind,
                        previousKind,
                        adapter,
                        manager,
                        result,
                        spec
                    });
                    return {
                        ok: false,
                        stale: false,
                        failed: true,
                        token,
                        kind: targetKind,
                        adapter,
                        manager,
                        result
                    };
                }
                activeKind = targetKind;
                activeMeta = {
                    token,
                    modelPath: spec.modelPath || '',
                    source: spec.source || 'activate',
                    prepareOnly: Boolean(spec.prepareOnly)
                };
                if (spec.prepareOnly !== true && spec.skipLoad !== true) {
                    retirePendingOthers(targetKind);
                }
                const manager = safeCall(() => adapter.getManager(), `${targetKind}.getManager`) || null;
                emit({
                    type: 'activated',
                    token,
                    kind: targetKind,
                    previousKind,
                    adapter,
                    manager,
                    result,
                    spec
                });
                return {
                    ok: true,
                    stale: false,
                    token,
                    kind: targetKind,
                    adapter,
                    manager,
                    result
                };
            };

            const runMount = () => {
                if (guard.isStale()) {
                    removeInFlight(targetKind, token);
                    return Promise.resolve({
                        ok: false,
                        stale: true,
                        token,
                        kind: targetKind
                    });
                }
                let mountRes;
                try {
                    mountRes = adapter.mount(spec, guard);
                } catch (err) {
                    removeInFlight(targetKind, token);
                    if (guard.isStale()) {
                        cleanupStaleWinner(adapter, token, targetKind);
                        return Promise.resolve({
                            ok: false,
                            stale: true,
                            token,
                            kind: targetKind,
                            error: err
                        });
                    }
                    rollbackRequestedKindIfCurrent();
                    emit({
                        type: 'switch-error',
                        token,
                        kind: targetKind,
                        error: err,
                        spec
                    });
                    return Promise.reject(err);
                }
                if (isThenable(mountRes)) {
                    return mountRes.then(
                        (resolved) => commitMountResult(resolved),
                        (err) => {
                            removeInFlight(targetKind, token);
                            if (guard.isStale()) {
                                cleanupStaleWinner(adapter, token, targetKind);
                                return {
                                    ok: false,
                                    stale: true,
                                    token,
                                    kind: targetKind,
                                    error: err
                                };
                            }
                            rollbackRequestedKindIfCurrent();
                            emit({
                                type: 'switch-error',
                                token,
                                kind: targetKind,
                                error: err,
                                spec
                            });
                            throw err;
                        }
                    );
                }
                return Promise.resolve(commitMountResult(mountRes));
            };

            const handleUnmountError = (err) => {
                removeInFlight(targetKind, token);
                if (guard.isStale()) {
                    return {
                        ok: false,
                        stale: true,
                        token,
                        kind: targetKind,
                        error: err
                    };
                }
                rollbackRequestedKindIfCurrent();
                emit({
                    type: 'switch-error',
                    token,
                    kind: targetKind,
                    phase: 'unmount',
                    error: err,
                    spec
                });
                throw err;
            };

            let unmountStep;
            try {
                unmountStep = unmountOthers(targetKind, unmountReason, {
                    guard,
                    forceAllOthers: spec.forceUnmountOthers !== false
                });
            } catch (err) {
                try {
                    return Promise.resolve(handleUnmountError(err));
                } catch (rethrown) {
                    return Promise.reject(rethrown);
                }
            }
            if (isThenable(unmountStep)) {
                return unmountStep.then(() => runMount(), handleUnmountError);
            }
            return runMount();
        }

        async function deactivate(kind, reason = 'deactivate') {
            if (isDestroyed) return false;
            const targetKind = kind ? normalizeAvatarKind(kind) : getActiveKind();
            if (!targetKind) return false;
            const adapter = adapters.get(targetKind);
            if (!adapter) return false;
            const token = ++switchToken;
            adapterSupersededTokenByKind.delete(targetKind);
            const isAdapterCurrent = () => adapters.get(targetKind) === adapter;
            if (latestRequestedKind === targetKind) {
                latestRequestedKind = null;
            }
            try {
                const res = adapter.unmount(reason, {
                    token,
                    nextKind: null,
                    isStale: () => isDestroyed || switchToken !== token || !isAdapterCurrent()
                });
                if (isThenable(res)) await res;
            } catch (err) {
                if (!isDestroyed && switchToken === token && isAdapterCurrent() && activeKind === targetKind && latestRequestedKind === null) {
                    latestRequestedKind = targetKind;
                }
                console.warn(`[AvatarRuntimeHost] deactivate("${targetKind}", "${reason}") failed:`, err);
                throw err;
            }
            const adapterCurrent = isAdapterCurrent();
            const isCurrent = !isDestroyed && switchToken === token && adapterCurrent;
            if (isCurrent && activeKind === targetKind) {
                activeKind = null;
                activeMeta = null;
            }
            if (!isDestroyed && (isCurrent || (adapterCurrent && activeKind !== targetKind && latestRequestedKind !== targetKind))) {
                emit({
                    type: 'unmounted',
                    kind: targetKind,
                    reason,
                    nextKind: null
                });
            }
            return isCurrent;
        }

        function markActive(kind, meta = {}) {
            const normalized = normalizeAvatarKind(kind);
            if (isDestroyed || !normalized || !adapters.has(normalized)) return false;
            const previousKind = activeKind;
            const token = ++switchToken;
            adapterSupersededTokenByKind.delete(normalized);
            activeKind = normalized;
            activeMeta = Object.assign({
                token,
                source: 'markActive'
            }, meta);
            latestRequestedKind = normalized;
            if (!activeMeta.prepareOnly) {
                retirePendingOthers(normalized);
            }
            if (previousKind !== normalized) {
                const adapter = adapters.get(normalized);
                emit({
                    type: 'active-synced',
                    token,
                    kind: normalized,
                    previousKind,
                    adapter,
                    manager: safeCall(() => adapter.getManager(), `${normalized}.getManager`) || null,
                    meta: activeMeta
                });
            }
            return true;
        }

        function forActive(fn) {
            if (typeof fn !== 'function') return undefined;
            const adapter = getActiveAdapter();
            if (!adapter) return undefined;
            const manager = safeCall(() => adapter.getManager(), `${adapter.kind}.getManager`) || null;
            return fn(adapter, manager);
        }

        function forEachAdapter(fn) {
            if (typeof fn !== 'function') return [];
            const results = [];
            for (const adapter of getOrderedAdapters()) {
                const manager = safeCall(() => adapter.getManager(), `${adapter.kind}.getManager`) || null;
                results.push(fn(adapter, manager));
            }
            return results;
        }

        function getCaptureDrawable(captureOptions = {}) {
            const requestedKind = captureOptions && captureOptions.kind
                ? normalizeAvatarKind(captureOptions.kind, captureOptions.subType)
                : null;
            const adapter = requestedKind ? (adapters.get(requestedKind) || null) : getActiveAdapter();
            if (!adapter) return null;
            const manager = safeCall(() => adapter.getManager(), `${adapter.kind}.getManager`) || null;
            const drawable = safeCall(() => adapter.getCaptureDrawable(captureOptions), `${adapter.kind}.getCaptureDrawable`);
            if (!drawable) return null;
            const anchor = safeCall(() => adapter.getFloatingAnchor(captureOptions), `${adapter.kind}.getFloatingAnchor`) || null;
            return {
                kind: adapter.kind,
                element: drawable,
                manager,
                bounds: anchor
            };
        }

        function getFloatingAnchor(anchorOptions = {}) {
            const requestedKind = anchorOptions && anchorOptions.kind
                ? normalizeAvatarKind(anchorOptions.kind, anchorOptions.subType)
                : null;
            const adapter = requestedKind ? (adapters.get(requestedKind) || null) : getActiveAdapter();
            if (!adapter) return null;
            const manager = safeCall(() => adapter.getManager(), `${adapter.kind}.getManager`) || null;
            const bounds = safeCall(() => adapter.getFloatingAnchor(anchorOptions), `${adapter.kind}.getFloatingAnchor`) || null;
            if (!bounds) return null;
            return {
                kind: adapter.kind,
                bounds,
                manager
            };
        }

        function subscribe(listener) {
            if (typeof listener !== 'function') {
                throw new TypeError('[AvatarRuntimeHost] subscribe listener must be a function');
            }
            if (isDestroyed) {
                return function noopUnsubscribe() {};
            }
            listeners.add(listener);
            return function unsubscribe() {
                listeners.delete(listener);
            };
        }

        function resolveFloatingButtonsDetail(kind, manager) {
            const normalized = normalizeAvatarKind(kind)
                || getActiveKind()
                || latestRequestedKind
                || normalizeAvatarKind(
                    win && win.lanlan_config && win.lanlan_config.model_type,
                    win && win.lanlan_config && win.lanlan_config.live3d_sub_type
                )
                || 'live2d';
            const adapter = adapters.get(normalized) || null;
            const resolvedManager = manager
                || (adapter ? safeCall(() => adapter.getManager(), `${adapter.kind}.getManager`) : null)
                || null;
            return {
                kind: normalized,
                manager: resolvedManager,
                adapter
            };
        }

        function emitFloatingButtonsReady(kind, manager, eventOptions = {}) {
            const detail = resolveFloatingButtonsDetail(kind, manager);
            dispatchWindowEvent(win, 'neko:avatar-floating-buttons-ready', detail);
            if (eventOptions && eventOptions.skipLegacy === true) {
                return detail;
            }
            const previousSuppress = suppressLegacyBridge;
            suppressLegacyBridge = true;
            try {
                dispatchWindowEvent(win, 'live2d-floating-buttons-ready', detail);
            } finally {
                suppressLegacyBridge = previousSuppress;
            }
            return detail;
        }

        function notifyFloatingButtonsReady(kind, manager, eventOptions = {}) {
            const detail = resolveFloatingButtonsDetail(kind, manager);
            dispatchWindowEvent(win, 'neko:avatar-floating-buttons-ready', detail);
            if (eventOptions && eventOptions.expectLegacyEvent === true) {
                const token = { consumed: false };
                pendingExternalLegacySuppressTokens.push(token);
                Promise.resolve().then(() => {
                    if (!token.consumed) {
                        const idx = pendingExternalLegacySuppressTokens.indexOf(token);
                        if (idx >= 0) pendingExternalLegacySuppressTokens.splice(idx, 1);
                    }
                });
            }
            return detail;
        }

        function handleLegacyFloatingButtonsReady(event) {
            if (suppressLegacyBridge) return;
            if (pendingExternalLegacySuppressTokens.length > 0) {
                const token = pendingExternalLegacySuppressTokens.shift();
                if (token) token.consumed = true;
                return;
            }
            const eventDetail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            const detail = resolveFloatingButtonsDetail(
                eventDetail && eventDetail.kind,
                eventDetail && eventDetail.manager
            );
            dispatchWindowEvent(win, 'neko:avatar-floating-buttons-ready', Object.assign({}, detail, {
                bridgedFromLegacy: true
            }));
        }

        if (win && typeof win.addEventListener === 'function') {
            win.addEventListener('live2d-floating-buttons-ready', handleLegacyFloatingButtonsReady);
        }

        function destroy() {
            isDestroyed = true;
            switchToken += 1;
            if (win && typeof win.removeEventListener === 'function') {
                win.removeEventListener('live2d-floating-buttons-ready', handleLegacyFloatingButtonsReady);
            }
            adapters.clear();
            listeners.clear();
            inFlightByKind.clear();
            adapterSupersededTokenByKind.clear();
            pendingExternalLegacySuppressTokens.length = 0;
            activeKind = null;
            activeMeta = null;
            latestRequestedKind = null;
        }

        return {
            AVATAR_KINDS,
            REQUIRED_FRAME_PACING_METHODS,
            REQUIRED_ADAPTER_METHODS,
            normalizeAvatarKind,
            registerAdapter,
            hasAdapter,
            getAdapter,
            listRegisteredKinds,
            activate,
            deactivate,
            unmountOthers,
            markActive,
            getActiveKind,
            getLatestRequestedKind: () => latestRequestedKind,
            getActiveAdapter,
            getActiveManager,
            getWorkPose,
            getActiveMeta: () => (activeMeta ? Object.assign({}, activeMeta) : null),
            getSwitchToken: () => switchToken,
            forActive,
            forEachAdapter,
            getCaptureDrawable,
            getFloatingAnchor,
            subscribe,
            emitFloatingButtonsReady,
            notifyFloatingButtonsReady,
            destroy,
            _getDocument: () => doc
        };
    }

    return {
        AVATAR_KINDS,
        REQUIRED_FRAME_PACING_METHODS,
        REQUIRED_ADAPTER_METHODS,
        normalizeAvatarKind,
        createAvatarRuntimeHost
    };
});
