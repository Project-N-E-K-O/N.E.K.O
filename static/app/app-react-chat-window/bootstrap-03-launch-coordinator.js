/**
 * app-react-chat-window/bootstrap-03-launch-coordinator.js
 * Unique openWindow coordinator mediating all 6+ concurrent launch sources.
 *
 * Priority lattice:
 *   auto:0 < interpage:1 < nekopower-ask:2 < audio:3 < theater:4 < tutorial:5 < user:6
 *
 * Invariants:
 * - While `bootPromise` is in flight (`bootPhase === 'booting'`), concurrent
 *   `openWindow` calls monotonically upgrade and coalesce into one merged intent
 *   (lower priority `auto` can never downgrade an explicit caller or drop
 *   `desiredCompactState`).
 * - Monotonic `launchGeneration` invalidates any in-flight `booting` or `ready`
 *   async continuation if `closeWindow()` runs before it completes, preventing
 *   zombie reopen races and protecting subsequent launches.
 * - When an explicit open beats `auto` on a reloaded folded same-window chat,
 *   expands straight into the bar while preserving theater `input` state and
 *   cancelling `initialMinimized` without detouring through ball mode (#4889).
 * - Once `bootPhase === 'ready'`, late `auto` calls (e.g. legacy desktop
 *   `_tryAutoOpen({ auto: true })`) are idempotent no-ops.
 * - `refetchGalgameOptionsAfterOpen()` runs strictly once per `hidden -> open`
 *   transition, never on repeated open calls while already visible.
 * - When Electron authoritative snapshots are enabled (`supportsSurfaceSnapshot`),
 *   closes the first-frame snapshot gap via eager listener + `getLatestSnapshot()`
 *   + `get-snapshot` fallback, dispatches `request-open`, and NEVER optimistically
 *   reveals `overlay.hidden` or fires `opened` / `refetchGalgameOptionsAfterOpen()`
 *   before an authoritative `visible: true` snapshot converges.
 *
 * Classic global script; loaded after bootstrap-02-shell-state-machine.js and
 * before bootstrap-state-and-geometry.js (listed in parts-manifest.json).
 */
(function () {
    'use strict';

    window.reactChatWindowHost = window.reactChatWindowHost || {};
    var I = window.__appReactChatWindowParts || (window.__appReactChatWindowParts = {});

    var LAUNCH_SOURCE_PRIORITY = Object.freeze({
        'auto': 0,
        'interpage': 1,
        'nekopower-ask': 2,
        'audio': 3,
        'theater': 4,
        'tutorial': 5,
        'user': 6
    });

    var COMPACT_CHAT_STATES = ['default', 'options', 'input'];

    function isDomEventLike(value) {
        if (!value || typeof value !== 'object') return false;
        return typeof value.preventDefault === 'function' || typeof value.stopPropagation === 'function';
    }

    function normalizeDesiredCompactState(value) {
        return COMPACT_CHAT_STATES.indexOf(value) >= 0 ? value : null;
    }

    function normalizeLaunchIntent(options) {
        if (!options || typeof options !== 'object' || isDomEventLike(options)) {
            return {
                source: 'user',
                priority: LAUNCH_SOURCE_PRIORITY.user,
                requireExpanded: true,
                auto: false,
                desiredCompactState: null,
                mergeCount: 1
            };
        }

        var source = '';
        if (
            typeof options.source === 'string'
            && Object.prototype.hasOwnProperty.call(LAUNCH_SOURCE_PRIORITY, options.source)
        ) {
            source = options.source;
        } else if (options.auto === true) {
            source = 'auto';
        } else {
            source = 'user';
        }

        var priority = LAUNCH_SOURCE_PRIORITY[source];
        var requireExpanded = source === 'auto'
            ? options.requireExpanded === true
            : options.requireExpanded !== false;

        return {
            source: source,
            priority: priority,
            requireExpanded: requireExpanded,
            auto: !requireExpanded,
            desiredCompactState: normalizeDesiredCompactState(options.desiredCompactState),
            mergeCount: 1
        };
    }

    function mergeLaunchIntents(current, incoming) {
        if (!current) return incoming;
        if (!incoming) return current;

        var winner = incoming.priority >= current.priority ? incoming : current;
        var requireExpanded = !!(current.requireExpanded || incoming.requireExpanded);
        var desiredCompactState = current.desiredCompactState;
        if (
            incoming.desiredCompactState
            && (incoming.priority >= current.priority || !current.desiredCompactState)
        ) {
            desiredCompactState = incoming.desiredCompactState;
        }

        return {
            source: winner.source,
            priority: winner.priority,
            requireExpanded: requireExpanded,
            auto: !requireExpanded,
            desiredCompactState: desiredCompactState,
            mergeCount: (current.mergeCount || 1) + (incoming.mergeCount || 1)
        };
    }

    function createChatWindowLaunchCoordinator(config) {
        var opts = config && typeof config === 'object' ? config : {};
        var bootPhase = 'idle'; // 'idle' | 'booting' | 'ready'
        var bootPromise = null;
        var bootAttemptId = 0;
        var pendingIntent = null;
        var inFlightBootIntent = null;
        var pendingLocalCloseTokens = [];
        var localCloseGroupSeq = 0;
        var launchGeneration = 0;
        var initialMinimizedHandled = false;
        var pendingDeferredIntent = null;
        var lastResolvedIntent = null;
        var openTransitionsCount = 0;

        function getMachine() {
            return opts.shellStateMachine || I.shellStateMachine;
        }

        function getDesktopChatSurface() {
            if (typeof opts.getDesktopChatSurface === 'function') {
                return opts.getDesktopChatSurface();
            }
            try {
                return window.nekoDesktopHost && window.nekoDesktopHost.chatSurface
                    ? window.nekoDesktopHost.chatSurface
                    : null;
            } catch (_) {
                return null;
            }
        }

        function isElectronChatWindow() {
            if (typeof opts.isElectronChatWindow === 'function') return !!opts.isElectronChatWindow();
            return typeof I.isElectronChatWindow === 'function' ? !!I.isElectronChatWindow() : false;
        }

        function isSameWindowHost() {
            if (typeof opts.isSameWindowChatHost === 'function') return !!opts.isSameWindowChatHost();
            return typeof I.isSameWindowChatHost === 'function' ? !!I.isSameWindowChatHost() : false;
        }

        function isMainUIHiddenByModelManager() {
            if (typeof opts.isMainUIHiddenByModelManager === 'function') {
                return !!opts.isMainUIHiddenByModelManager();
            }
            try {
                if (typeof window.isMainUIHiddenByModelManager === 'function') {
                    return !!window.isMainUIHiddenByModelManager();
                }
            } catch (_) {}
            return !!(document.body && document.body.classList.contains('neko-main-ui-hidden-by-model-manager'));
        }

        function getOverlay() {
            if (typeof opts.getOverlay === 'function') return opts.getOverlay();
            return typeof I.getOverlay === 'function' ? I.getOverlay() : null;
        }

        function getShell() {
            if (typeof opts.getShell === 'function') return opts.getShell();
            return typeof I.getShell === 'function' ? I.getShell() : null;
        }

        function getSameWindowChatApi() {
            if (typeof opts.getSameWindowChatApi === 'function') return opts.getSameWindowChatApi();
            return typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
        }

        function getMinimizedSize() {
            if (typeof opts.getMinimizedSize === 'function') return opts.getMinimizedSize();
            return Number.isFinite(I.MINIMIZED_SIZE) ? I.MINIMIZED_SIZE : 58;
        }

        function prewarmUserDisplayName() {
            if (typeof opts.prewarmUserDisplayName === 'function') {
                opts.prewarmUserDisplayName();
            } else if (typeof I.prewarmUserDisplayName === 'function') {
                I.prewarmUserDisplayName();
            }
        }

        function ensureBundleLoaded() {
            if (typeof opts.ensureBundleLoaded === 'function') {
                return Promise.resolve(opts.ensureBundleLoaded());
            }
            if (typeof I.ensureBundleLoaded === 'function') {
                return Promise.resolve(I.ensureBundleLoaded());
            }
            return Promise.resolve();
        }

        function isMounted() {
            if (typeof opts.isMounted === 'function') return !!opts.isMounted();
            return !!I.mounted;
        }

        function mountWindow() {
            if (typeof opts.mountWindow === 'function') return !!opts.mountWindow();
            return typeof I.mountWindow === 'function' ? !!I.mountWindow() : false;
        }

        function showToast(text, duration) {
            if (typeof opts.showToast === 'function') {
                opts.showToast(text, duration);
            } else if (typeof I.showToast === 'function') {
                I.showToast(text, duration);
            }
        }

        function getI18nText(key, fallback) {
            if (typeof opts.getI18nText === 'function') return opts.getI18nText(key, fallback);
            if (typeof I.getI18nText === 'function') return I.getI18nText(key, fallback);
            return fallback;
        }

        function dispatchHostEvent(name, detail) {
            if (typeof opts.dispatchHostEvent === 'function') {
                opts.dispatchHostEvent(name, detail);
            } else if (typeof I.dispatchHostEvent === 'function') {
                I.dispatchHostEvent(name, detail);
            }
        }

        function dispatchWindowOpened() {
            if (typeof opts.dispatchWindowOpened === 'function') {
                opts.dispatchWindowOpened();
                return;
            }
            if (typeof window.dispatchEvent === 'function' && typeof Event === 'function') {
                window.dispatchEvent(new Event('react-chat-window:opened'));
            }
        }

        function refetchGalgameOptionsAfterOpen() {
            if (typeof opts.refetchGalgameOptionsAfterOpen === 'function') {
                opts.refetchGalgameOptionsAfterOpen();
            } else if (typeof I.refetchGalgameOptionsAfterOpen === 'function') {
                I.refetchGalgameOptionsAfterOpen();
            }
        }

        function syncChatSurfaceModeUI() {
            if (typeof opts.syncChatSurfaceModeUI === 'function') {
                opts.syncChatSurfaceModeUI();
            } else if (typeof I.syncChatSurfaceModeUI === 'function') {
                I.syncChatSurfaceModeUI();
            }
        }

        function syncCompactSurfaceAnchor() {
            if (typeof opts.syncCompactSurfaceAnchor === 'function') {
                opts.syncCompactSurfaceAnchor();
            } else if (typeof I.syncCompactSurfaceAnchor === 'function') {
                I.syncCompactSurfaceAnchor();
            }
        }

        function seedCompactSurfaceAnchorForRender() {
            if (typeof opts.seedCompactSurfaceAnchorForRender === 'function') {
                opts.seedCompactSurfaceAnchorForRender();
            } else if (typeof I.seedCompactSurfaceAnchorForRender === 'function') {
                I.seedCompactSurfaceAnchorForRender();
            }
        }

        function scheduleCompactMinimizeBallTracking() {
            if (typeof opts.scheduleCompactMinimizeBallTracking === 'function') {
                opts.scheduleCompactMinimizeBallTracking();
            } else if (typeof I.scheduleCompactMinimizeBallTracking === 'function') {
                I.scheduleCompactMinimizeBallTracking();
            }
        }

        function scheduleMobileContentLayout() {
            if (typeof opts.scheduleMobileContentLayout === 'function') {
                opts.scheduleMobileContentLayout();
            } else if (typeof I.scheduleMobileContentLayout === 'function') {
                I.scheduleMobileContentLayout();
            }
        }

        function restoreFullPosition() {
            if (typeof opts.restoreFullPosition === 'function') {
                opts.restoreFullPosition();
            } else if (typeof I.restoreFullPosition === 'function') {
                I.restoreFullPosition();
            }
        }

        function shouldDelayCompactSurfaceOpenForModel() {
            if (typeof opts.shouldDelayCompactSurfaceOpenForModel === 'function') {
                return !!opts.shouldDelayCompactSurfaceOpenForModel();
            }
            return typeof I.shouldDelayCompactSurfaceOpenForModel === 'function'
                ? !!I.shouldDelayCompactSurfaceOpenForModel()
                : false;
        }

        function setCompactSurfacePendingModelOpen(pending) {
            if (typeof opts.setCompactSurfacePendingModelOpen === 'function') {
                opts.setCompactSurfacePendingModelOpen(pending);
            } else {
                I.compactSurfacePendingModelOpen = !!pending;
            }
        }

        function setChatSurfaceMode(mode, transitionOptions) {
            if (typeof opts.setChatSurfaceMode === 'function') {
                return opts.setChatSurfaceMode(mode, transitionOptions);
            }
            if (typeof I.setChatSurfaceMode === 'function') {
                return I.setChatSurfaceMode(mode, transitionOptions);
            }
            return mode;
        }

        function setCompactChatState(nextState) {
            if (typeof opts.setCompactChatState === 'function') {
                return opts.setCompactChatState(nextState);
            }
            if (typeof I.setCompactChatState === 'function') {
                return I.setCompactChatState(nextState);
            }
            if (I.state) I.state.compactChatState = nextState;
            return nextState;
        }

        function resetCompactChatState() {
            if (typeof opts.resetCompactChatState === 'function') {
                opts.resetCompactChatState();
            } else if (typeof I.resetCompactChatState === 'function') {
                I.resetCompactChatState();
            }
        }

        function applyMinimizedShellState(minimized, transitionOptions) {
            if (typeof opts.applyMinimizedShellState === 'function') {
                opts.applyMinimizedShellState(minimized, transitionOptions);
            } else if (typeof I.applyMinimizedShellState === 'function') {
                I.applyMinimizedShellState(minimized, transitionOptions);
            }
        }

        function isShellMinimized() {
            if (typeof opts.isShellMinimized === 'function') return !!opts.isShellMinimized();
            return typeof I.isShellMinimized === 'function' ? !!I.isShellMinimized() : false;
        }

        function isTheaterPresentationActive() {
            if (typeof opts.isTheaterPresentationActive === 'function') return !!opts.isTheaterPresentationActive();
            return typeof I.isTheaterPresentationActive === 'function' ? !!I.isTheaterPresentationActive() : false;
        }

        function isAuthoritativeCloseTeardownOwed() {
            if (typeof opts.isAuthoritativeCloseTeardownOwed === 'function') {
                return !!opts.isAuthoritativeCloseTeardownOwed();
            }
            return typeof I.isAuthoritativeCloseTeardownOwed === 'function'
                ? !!I.isAuthoritativeCloseTeardownOwed()
                : false;
        }

        function setSameWindowMinimizedTargetOverride(target) {
            if (typeof opts.setSameWindowMinimizedTargetOverride === 'function') {
                opts.setSameWindowMinimizedTargetOverride(target);
            } else {
                I.sameWindowMinimizedTargetOverride = target;
            }
        }

        // First-frame authoritative snapshot closure (B3):
        // 1) eager listener attached on machine bootstrap -> 2) synchronous getLatestSnapshot() ->
        // 3) fallback get-snapshot invoke when no snapshot has been received yet.
        function ensureAuthoritativeSnapshotSynced() {
            var machine = getMachine();
            if (!machine || typeof machine.isAuthoritativeSnapshotDriven !== 'function' || !machine.isAuthoritativeSnapshotDriven()) {
                return null;
            }
            if (typeof machine.attachAuthoritativeSnapshotBridge === 'function') {
                machine.attachAuthoritativeSnapshotBridge(opts.eventTarget || window);
            }
            var chatSurface = getDesktopChatSurface();
            if (chatSurface && typeof chatSurface.getLatestSnapshot === 'function') {
                var cached = null;
                try {
                    cached = chatSurface.getLatestSnapshot();
                } catch (_) {}
                if (cached && typeof cached === 'object') {
                    machine.applyAuthoritativeSnapshot(cached);
                    return Promise.resolve(cached);
                }
            }
            if (machine.getState().lastSnapshotSeq >= 0) {
                return Promise.resolve(null);
            }
            if (typeof machine.dispatchAuthoritativeCommand === 'function') {
                return machine.dispatchAuthoritativeCommand({
                    protocolVersion: 1,
                    clientSeq: machine.nextClientSeq(),
                    rendererSession: machine.getRendererSession(),
                    kind: 'get-snapshot'
                });
            }
            return Promise.resolve(null);
        }

        function handleSameWindowInitialMinimized(intent) {
            if (initialMinimizedHandled) return false;
            initialMinimizedHandled = true;
            var machine = getMachine();
            if (!isSameWindowHost() || (machine && machine.isMinimized())) return false;

            var machineState = machine ? machine.getState() : null;
            var flag = typeof opts.getSameWindowFlag === 'function'
                ? opts.getSameWindowFlag()
                : window.__NEKO_SAME_WINDOW_CHAT__;
            var wantsInitialMinimized = !!(
                (machineState && machineState.initialMinimized === true)
                || (flag && flag.initialMinimized === true)
            );
            if (!wantsInitialMinimized) return false;

            if (intent.requireExpanded) {
                // Explicit open beat auto-open on a reloaded ball: expand straight into bar
                // without detouring through ball mode, preserving theater input state and
                // avoiding audio-message collapse lockouts (#4889).
                var sameWindowApi = getSameWindowChatApi();
                if (sameWindowApi) {
                    try {
                        if (typeof sameWindowApi.cancelInitialMinimized === 'function') {
                            sameWindowApi.cancelInitialMinimized();
                        }
                    } catch (_) {}
                    try {
                        if (typeof sameWindowApi.prepareExpand === 'function') {
                            sameWindowApi.prepareExpand();
                        }
                    } catch (_) {}
                }
                syncCompactSurfaceAnchor();
                dispatchHostEvent('chat-surface-mode-change', {
                    mode: 'compact',
                    previousMode: 'minimized',
                    desktopBallAlreadyTakenOver: false
                });
                return true;
            }

            // Pure auto-open on a reloaded folded chat: draw ball centered inside the ball-sized view.
            var size = getMinimizedSize();
            var viewportW = typeof opts.getViewportWidth === 'function' ? opts.getViewportWidth() : window.innerWidth;
            var viewportH = typeof opts.getViewportHeight === 'function' ? opts.getViewportHeight() : window.innerHeight;
            setSameWindowMinimizedTargetOverride({
                width: size,
                height: size,
                left: Math.max(0, Math.round((viewportW - size) / 2)),
                top: Math.max(0, Math.round((viewportH - size) / 2))
            });
            setChatSurfaceMode('minimized', {
                skipShellCollapseAnimation: true,
                sameWindowInitialMinimized: true
            });
            setSameWindowMinimizedTargetOverride(null);
            return true;
        }

        function emitOpenedTransitionOnce(wasHidden) {
            if (!wasHidden) return;
            openTransitionsCount += 1;
            dispatchWindowOpened();
            refetchGalgameOptionsAfterOpen();
        }

        function applyOpenWithIntent(intent, expectedGeneration) {
            if (expectedGeneration !== undefined && expectedGeneration !== launchGeneration) {
                return { opened: false, cancelled: true, reason: 'stale-generation', intent: intent };
            }
            var machine = getMachine();
            var overlay = getOverlay();
            if (!overlay) {
                return { opened: false, reason: 'no-overlay', intent: intent };
            }

            if (!isElectronChatWindow() && isMainUIHiddenByModelManager()) {
                pendingDeferredIntent = mergeLaunchIntents(pendingDeferredIntent, intent);
                return { opened: false, deferred: 'model-manager-hidden', intent: pendingDeferredIntent };
            }

            var wasHidden = !!overlay.hidden;
            var wasMinimized = !!((machine && machine.isMinimized()) || isShellMinimized());
            var authoritative = !!(machine && machine.isAuthoritativeSnapshotDriven());

            if (authoritative) {
                if (!isMounted() && !mountWindow()) {
                    showToast(getI18nText('chat.reactWindowMountFailed', '聊天框挂载失败'), 3000);
                    return { opened: false, reason: 'mount-failed', intent: intent };
                }
                initialMinimizedHandled = true;
                // ChatSurfaceCommandV1: request-open.source uses the launch-source enum
                // ('auto'|'user'|'theater'|'tutorial'|'nekopower-ask'|'audio'|'interpage'),
                // distinct from request-surface-mode.source.
                var openCmd = {
                    protocolVersion: 1,
                    clientSeq: machine.nextClientSeq(),
                    rendererSession: machine.getRendererSession(),
                    kind: 'request-open',
                    source: intent.source,
                    requireExpanded: intent.requireExpanded
                };
                if (intent.desiredCompactState) {
                    openCmd.desiredCompactState = intent.desiredCompactState;
                }
                // Hard invariant (v3 §3.2): never optimistically reveal overlay.hidden or emit
                // opened/refetchGalgameOptionsAfterOpen before authoritative snapshot reports visible:true.
                lastResolvedIntent = intent;
                var cmdPromise = machine.dispatchAuthoritativeCommand(openCmd);
                return {
                    opened: true,
                    delegatedToHost: true,
                    wasHidden: wasHidden,
                    intent: intent,
                    command: openCmd,
                    promise: cmdPromise
                };
            }

            if (wasMinimized && isSameWindowHost() && getShell()) {
                if (!isMounted() && !mountWindow()) {
                    showToast(getI18nText('chat.reactWindowMountFailed', '聊天框挂载失败'), 3000);
                    return { opened: false, reason: 'mount-failed', intent: intent };
                }
                // Already folded into a ball before first open; consume initialMinimized so a
                // later auto-open after user expansion cannot fold the bar back down.
                initialMinimizedHandled = true;
                overlay.hidden = false;
                if (document.body && document.body.classList) {
                    document.body.classList.add('react-chat-window-open');
                }
                if (machine && typeof machine.setVisible === 'function') machine.setVisible(true);

                if (intent.auto) {
                    syncChatSurfaceModeUI();
                } else {
                    var targetRestorable = machine
                        ? machine.getLastRestorableSurfaceMode()
                        : 'compact';
                    var expandOpts = { source: intent.source };
                    if (intent.desiredCompactState) {
                        expandOpts.desiredCompactState = intent.desiredCompactState;
                    }
                    setChatSurfaceMode(targetRestorable, expandOpts);
                }

                lastResolvedIntent = intent;
                emitOpenedTransitionOnce(wasHidden);
                return { opened: true, wasHidden: wasHidden, intent: intent };
            }

            if (wasMinimized) {
                // Non-same-window minimized restore: reset logical surface BEFORE mountWindow()
                // so React mounts the restorable surface instead of the blank minimized body.
                var restoredMode = machine ? machine.getLastRestorableSurfaceMode() : 'compact';
                if (machine) {
                    machine.commitLocalSurfaceMode(restoredMode, {
                        source: 'open-from-minimized',
                        preserveRestorable: true
                    });
                }
                if (intent.desiredCompactState && restoredMode === 'compact') {
                    setCompactChatState(intent.desiredCompactState);
                } else if (!(restoredMode === 'compact' && isTheaterPresentationActive())) {
                    resetCompactChatState();
                }
            } else if (
                intent.desiredCompactState
                && machine
                && machine.getSurfaceMode() === 'compact'
            ) {
                setCompactChatState(intent.desiredCompactState);
            }

            if (machine && machine.getSurfaceMode() === 'compact') {
                seedCompactSurfaceAnchorForRender();
            }

            if ((wasHidden || wasMinimized || !isMounted()) && !mountWindow()) {
                showToast(getI18nText('chat.reactWindowMountFailed', '聊天框挂载失败'), 3000);
                return { opened: false, reason: 'mount-failed', intent: intent };
            }

            if (wasMinimized) {
                overlay.hidden = false;
                if (document.body && document.body.classList) {
                    document.body.classList.add('react-chat-window-open');
                }
                if (machine && typeof machine.setVisible === 'function') machine.setVisible(true);
                applyMinimizedShellState(false);
                scheduleMobileContentLayout();
            } else {
                if (shouldDelayCompactSurfaceOpenForModel()) {
                    setCompactSurfacePendingModelOpen(true);
                    overlay.hidden = true;
                    if (document.body && document.body.classList) {
                        document.body.classList.remove('react-chat-window-open');
                    }
                    return { opened: false, deferred: 'model-pending', intent: intent };
                }
                overlay.hidden = false;
                if (document.body && document.body.classList) {
                    document.body.classList.add('react-chat-window-open');
                }
                if (machine && typeof machine.setVisible === 'function') machine.setVisible(true);
                var currentMode = machine ? machine.getSurfaceMode() : 'compact';
                if (currentMode === 'compact') {
                    syncCompactSurfaceAnchor();
                    scheduleCompactMinimizeBallTracking();
                    handleSameWindowInitialMinimized(intent);
                } else if (currentMode === 'full') {
                    restoreFullPosition();
                }
                scheduleMobileContentLayout();
            }

            lastResolvedIntent = intent;
            emitOpenedTransitionOnce(wasHidden);
            return { opened: true, wasHidden: wasHidden, intent: intent };
        }

        function intentNeedsUpgrade(inFlight, incoming) {
            if (!inFlight || !incoming) return false;
            if (incoming.source === 'auto') return false;
            if (incoming.priority > inFlight.priority) return true;
            if (incoming.requireExpanded && !inFlight.requireExpanded) return true;
            if (incoming.desiredCompactState && incoming.desiredCompactState !== inFlight.desiredCompactState) return true;
            return false;
        }

        function removeLocalCloseToken(token) {
            var idx = pendingLocalCloseTokens.indexOf(token);
            if (idx >= 0) {
                pendingLocalCloseTokens.splice(idx, 1);
            }
        }

        function markLocalCloseTokensReopened() {
            for (var i = 0; i < pendingLocalCloseTokens.length; i += 1) {
                pendingLocalCloseTokens[i].hasOpenAfter = true;
            }
        }

        function resolveAuthoritativeOpenOutcome(result, response, expectedGeneration, machine) {
            if (expectedGeneration !== launchGeneration) {
                return {
                    opened: false,
                    cancelled: true,
                    reason: 'stale-generation',
                    delegatedToHost: true,
                    intent: result.intent,
                    command: result.command,
                    response: response
                };
            }
            var accepted = !(response && response.accepted === false);
            var machineState = machine && typeof machine.getState === 'function' ? machine.getState() : null;
            var appliedVisible = !!(
                machineState
                && machineState.authoritativeSnapshotActive
                && machineState.lastSnapshotSeq >= 0
                && machineState.visible === true
            );
            var opened = accepted && appliedVisible;
            return Object.assign({}, result, {
                opened: opened,
                accepted: accepted,
                response: response
            });
        }

        function openWindow(options) {
            var intent = normalizeLaunchIntent(options);

            if (!isElectronChatWindow() && isMainUIHiddenByModelManager()) {
                pendingDeferredIntent = mergeLaunchIntents(pendingDeferredIntent, intent);
                return Promise.resolve({ opened: false, deferred: 'model-manager-hidden', intent: pendingDeferredIntent });
            }

            var overlay = getOverlay();
            if (!overlay) {
                return Promise.resolve({ opened: false, reason: 'no-overlay', intent: intent });
            }

            if (pendingDeferredIntent) {
                intent = mergeLaunchIntents(pendingDeferredIntent, intent);
                pendingDeferredIntent = null;
            }

            if (bootPhase === 'booting' && bootPromise) {
                if (intent.source !== 'auto') {
                    markLocalCloseTokensReopened();
                }
                if (!inFlightBootIntent) {
                    pendingIntent = mergeLaunchIntents(pendingIntent, intent);
                } else if (pendingIntent) {
                    if (intent.source !== 'auto') {
                        pendingIntent = mergeLaunchIntents(pendingIntent, intent);
                    }
                } else if (intentNeedsUpgrade(inFlightBootIntent, intent)) {
                    pendingIntent = mergeLaunchIntents(inFlightBootIntent, intent);
                }
                return bootPromise;
            }

            var machine = getMachine();
            if (bootPhase === 'ready') {
                var legacySeparateWindowMinimized = !!(
                    isElectronChatWindow()
                    && !isSameWindowHost()
                    && !(machine && machine.isAuthoritativeSnapshotDriven())
                    && !overlay.hidden
                    && machine
                    && machine.isMinimized()
                );
                // `auto` is strictly a one-shot page-startup trigger (app-chat-adapter.js on load
                // + Electron preload _tryAutoOpen on DOMContentLoaded). Once `bootPhase === 'ready'`,
                // any late `auto` is an idempotent no-op and must not reopen a chat the user already closed.
                if (intent.source === 'auto' && intent.auto && !legacySeparateWindowMinimized) {
                    return Promise.resolve({
                        opened: false,
                        ignored: true,
                        reason: 'already-ready-auto',
                        bootPhase: bootPhase,
                        intent: intent
                    });
                }
                var readyGen = launchGeneration;
                markLocalCloseTokensReopened();
                prewarmUserDisplayName();
                return ensureBundleLoaded()
                    .then(function () {
                        if (readyGen !== launchGeneration) {
                            return { opened: false, cancelled: true, reason: 'stale-generation', intent: intent };
                        }
                        var result = applyOpenWithIntent(intent, readyGen);
                        if (result.delegatedToHost && result.promise) {
                            return result.promise.then(function (response) {
                                return resolveAuthoritativeOpenOutcome(result, response, readyGen, getMachine());
                            });
                        }
                        return result;
                    })
                    .catch(function (error) {
                        if (readyGen !== launchGeneration) {
                            return { opened: false, cancelled: true, reason: 'stale-generation', intent: intent };
                        }
                        if (typeof console !== 'undefined' && typeof console.error === 'function') {
                            console.error('[ReactChatWindow] open failed:', error);
                        }
                        showToast(getI18nText('chat.reactWindowLoadFailed', '聊天框资源加载失败'), 3500);
                        return { opened: false, error: error, intent: intent };
                    });
            }

            bootPhase = 'booting';
            bootAttemptId += 1;
            var thisAttemptId = bootAttemptId;
            pendingIntent = intent;
            inFlightBootIntent = null;
            var bootGen = launchGeneration;
            markLocalCloseTokensReopened();
            prewarmUserDisplayName();

            var snapshotSyncPromise = ensureAuthoritativeSnapshotSynced();
            var readyGate = snapshotSyncPromise
                ? Promise.all([ensureBundleLoaded(), snapshotSyncPromise])
                : ensureBundleLoaded();

            function finalizeBootAttempt(outcome) {
                if (thisAttemptId === bootAttemptId) {
                    inFlightBootIntent = null;
                    bootPromise = null;
                    if (outcome && outcome.opened) {
                        bootPhase = 'ready';
                    } else if (openTransitionsCount > 0) {
                        bootPhase = 'ready';
                    } else if (bootPhase === 'booting') {
                        bootPhase = 'idle';
                    }
                }
                return outcome;
            }

            function runAuthoritativeBootIntent(nextIntent) {
                if (bootGen !== launchGeneration || thisAttemptId !== bootAttemptId) {
                    return Promise.resolve({ opened: false, cancelled: true, reason: 'stale-generation', intent: nextIntent });
                }
                inFlightBootIntent = nextIntent;
                var result = applyOpenWithIntent(nextIntent, bootGen);
                if (!result.opened) {
                    return Promise.resolve(finalizeBootAttempt(result));
                }
                if (result.delegatedToHost && result.promise) {
                    return result.promise.then(function (response) {
                        if (bootGen !== launchGeneration || thisAttemptId !== bootAttemptId) {
                            return {
                                opened: false,
                                cancelled: true,
                                reason: 'stale-generation',
                                delegatedToHost: true,
                                intent: result.intent,
                                command: result.command,
                                response: response
                            };
                        }
                        if (pendingIntent) {
                            var upgradedIntent = pendingIntent;
                            pendingIntent = null;
                            return runAuthoritativeBootIntent(upgradedIntent);
                        }
                        var outcome = resolveAuthoritativeOpenOutcome(result, response, bootGen, getMachine());
                        return finalizeBootAttempt(outcome);
                    });
                }
                return Promise.resolve(finalizeBootAttempt(result));
            }

            bootPromise = readyGate
                .then(function () {
                    if (bootGen !== launchGeneration || thisAttemptId !== bootAttemptId) {
                        return { opened: false, cancelled: true, reason: 'stale-generation' };
                    }
                    var resolvedIntent = pendingIntent || intent;
                    pendingIntent = null;
                    return runAuthoritativeBootIntent(resolvedIntent);
                })
                .catch(function (error) {
                    if (bootGen !== launchGeneration || thisAttemptId !== bootAttemptId) {
                        return { opened: false, cancelled: true, reason: 'stale-generation' };
                    }
                    pendingIntent = null;
                    inFlightBootIntent = null;
                    bootPromise = null;
                    bootPhase = 'idle';
                    if (typeof console !== 'undefined' && typeof console.error === 'function') {
                        console.error('[ReactChatWindow] open failed:', error);
                    }
                    showToast(getI18nText('chat.reactWindowLoadFailed', '聊天框资源加载失败'), 3500);
                    return { opened: false, error: error };
                });

            return bootPromise;
        }

        function notifyClosed(reason, notifyOptions) {
            var closeOpts = notifyOptions && typeof notifyOptions === 'object' ? notifyOptions : {};
            launchGeneration += 1;
            bootAttemptId += 1;
            pendingDeferredIntent = null;
            pendingIntent = null;
            inFlightBootIntent = null;
            bootPromise = null;
            if (bootPhase === 'booting') {
                bootPhase = openTransitionsCount > 0 ? 'ready' : 'idle';
            }
            var machine = getMachine();
            if (!machine) return;
            if (
                closeOpts.skipHostCommand !== true
                && typeof machine.isAuthoritativeSnapshotDriven === 'function'
                && machine.isAuthoritativeSnapshotDriven()
                && typeof machine.dispatchAuthoritativeCommand === 'function'
            ) {
                var tailToken = pendingLocalCloseTokens.length > 0
                    ? pendingLocalCloseTokens[pendingLocalCloseTokens.length - 1]
                    : null;
                var groupId = (tailToken && !tailToken.hasOpenAfter)
                    ? tailToken.groupId
                    : (localCloseGroupSeq += 1);
                var closeToken = {
                    groupId: groupId,
                    hasOpenAfter: false,
                    consumed: false,
                    settledWithoutSnapshot: false
                };
                pendingLocalCloseTokens.push(closeToken);
                Promise.resolve(machine.dispatchAuthoritativeCommand({
                    protocolVersion: 1,
                    clientSeq: machine.nextClientSeq(),
                    rendererSession: machine.getRendererSession(),
                    kind: 'request-close',
                    reason: reason === 'programmatic' ? 'programmatic' : 'user'
                })).then(function (response) {
                    var rejected = !!(response && response.accepted === false);
                    var hasSnapshot = !!(
                        response && typeof response === 'object'
                        && ((response.snapshot && typeof response.snapshot === 'object')
                            || (typeof response.seq === 'number' && response.protocolVersion === 1))
                    );
                    var overlayNow = getOverlay();
                    var overlayHidden = !overlayNow || !!overlayNow.hidden;
                    var closeTeardownOwed = isAuthoritativeCloseTeardownOwed();
                    if (rejected || hasSnapshot || (overlayHidden && !closeTeardownOwed)) {
                        removeLocalCloseToken(closeToken);
                    } else {
                        closeToken.settledWithoutSnapshot = true;
                    }
                }).catch(function () {
                    removeLocalCloseToken(closeToken);
                });
                return;
            }
            if (typeof machine.setVisible === 'function') {
                machine.setVisible(false);
            }
        }

        function notifyAuthoritativeHideTeardown() {
            if (pendingLocalCloseTokens.length > 0) {
                var groupId = pendingLocalCloseTokens[0].groupId;
                var remaining = [];
                for (var i = 0; i < pendingLocalCloseTokens.length; i += 1) {
                    var token = pendingLocalCloseTokens[i];
                    if (token.groupId === groupId) {
                        token.consumed = true;
                    } else {
                        remaining.push(token);
                    }
                }
                pendingLocalCloseTokens = remaining;
                return;
            }
            notifyClosed('programmatic', { skipHostCommand: true });
        }

        function notifyDeferredModelReveal() {
            if (bootPhase === 'idle') {
                bootPhase = 'ready';
            }
            openTransitionsCount += 1;
        }

        function notifyAuthoritativeVisibleOpened(wasHidden) {
            // Only advance idle -> ready here; when bootPhase === 'booting', keep the active
            // bootPromise in charge so concurrent opens still merge into pendingIntent in causal order.
            if (wasHidden && bootPhase === 'idle') {
                bootPhase = 'ready';
            }
            if (pendingLocalCloseTokens.length > 0) {
                pendingLocalCloseTokens = pendingLocalCloseTokens.filter(function (token) {
                    return !token.settledWithoutSnapshot;
                });
            }
            emitOpenedTransitionOnce(wasHidden);
        }

        function handleModelManagerHiddenChange(hidden) {
            if (isElectronChatWindow()) return false;
            if (hidden || !pendingDeferredIntent) return false;
            var resumed = pendingDeferredIntent;
            pendingDeferredIntent = null;
            openWindow({
                source: resumed.source,
                requireExpanded: resumed.requireExpanded,
                desiredCompactState: resumed.desiredCompactState
            });
            return true;
        }

        function getState() {
            return {
                bootPhase: bootPhase,
                launchGeneration: launchGeneration,
                initialMinimizedHandled: initialMinimizedHandled,
                pendingIntent: pendingIntent ? Object.assign({}, pendingIntent) : null,
                lastResolvedIntent: lastResolvedIntent ? Object.assign({}, lastResolvedIntent) : null,
                pendingDeferredIntent: pendingDeferredIntent ? Object.assign({}, pendingDeferredIntent) : null,
                pendingOpenAfterModelManagerHidden: !!pendingDeferredIntent,
                openTransitionsCount: openTransitionsCount
            };
        }

        return {
            LAUNCH_SOURCE_PRIORITY: LAUNCH_SOURCE_PRIORITY,
            normalizeLaunchIntent: normalizeLaunchIntent,
            mergeLaunchIntents: mergeLaunchIntents,
            openWindow: openWindow,
            notifyClosed: notifyClosed,
            notifyAuthoritativeHideTeardown: notifyAuthoritativeHideTeardown,
            notifyDeferredModelReveal: notifyDeferredModelReveal,
            notifyAuthoritativeVisibleOpened: notifyAuthoritativeVisibleOpened,
            handleModelManagerHiddenChange: handleModelManagerHiddenChange,
            getState: getState
        };
    }

    I.LAUNCH_SOURCE_PRIORITY = LAUNCH_SOURCE_PRIORITY;
    I.normalizeLaunchIntent = normalizeLaunchIntent;
    I.mergeLaunchIntents = mergeLaunchIntents;
    I.createChatWindowLaunchCoordinator = createChatWindowLaunchCoordinator;
    I.launchCoordinator = createChatWindowLaunchCoordinator();
})();
