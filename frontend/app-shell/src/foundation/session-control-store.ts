/**
 * Session control state store (`window.nekoSessionControl`).
 *
 * Replaces the hidden `#sidebar` DOM buttons (`#micButton`, `#muteButton`,
 * `#screenButton`, `#stopButton`, `#resetSessionButton`, `#returnSessionButton`)
 * as the single source of truth for voice/screen/session control state and
 * explicit action dispatch across both `index.html` and `chat.html`.
 *
 * Transition contract (WEB-PR-1a -> WEB-PR-2a):
 * - Works identically with or without `#sidebar` DOM nodes present.
 * - While legacy `#sidebar` buttons remain in templates, every state mutation
 *   is mirrored one-way to those DOM elements' `.disabled` / `.classList`
 *   attributes so unmigrated peripheral consumers keep reading accurate state.
 * - Explicit action methods (`startVoice`, `resetSession`, etc.) invoke
 *   registered JS handlers directly without synthetic `.click()` calls.
 */
declare global {
    interface Window {
        nekoReadSessionScreenSharing?: () => boolean;
    }
}

export function initSessionControlStore() {
    var ACTIONS = Object.freeze({
        START_VOICE: 'startVoice',
        STOP_VOICE: 'stopVoice',
        START_SCREEN_SHARE: 'startScreenShare',
        STOP_SCREEN_SHARE: 'stopScreenShare',
        RESET_SESSION: 'resetSession',
        RETURN_SESSION: 'returnSession'
    });

    var ACTION_TO_CONTROL = Object.freeze({
        startVoice: 'mic',
        stopVoice: 'mute',
        startScreenShare: 'screen',
        stopScreenShare: 'stop',
        resetSession: 'reset',
        returnSession: 'returnSession'
    });

    var CONTROL_DOM_SPEC = Object.freeze({
        mic: Object.freeze({ id: 'micButton', classes: Object.freeze(['active', 'recording']) }),
        mute: Object.freeze({ id: 'muteButton', classes: Object.freeze(['active', 'recording']) }),
        screen: Object.freeze({ id: 'screenButton', classes: Object.freeze(['active']) }),
        stop: Object.freeze({ id: 'stopButton', classes: Object.freeze(['active', 'recording']) }),
        reset: Object.freeze({ id: 'resetSessionButton', classes: Object.freeze([]) }),
        returnSession: Object.freeze({ id: 'returnSessionButton', classes: Object.freeze([]) })
    });

    type ControlKey = keyof typeof CONTROL_DOM_SPEC;
    type ControlState = { disabled: boolean; active?: boolean; recording?: boolean };
    type SessionState = Record<ControlKey, ControlState>;
    type SessionPatch = Partial<Record<ControlKey, Partial<ControlState>>>;
    type SessionSnapshot = ReturnType<typeof snapshotState>;
    type Meta = Record<string, unknown>;
    type SessionSubscriber = (next: SessionSnapshot, previous: SessionSnapshot, changed: string[], meta: Meta) => void;
    type ScreenSubscriber = (sharing: boolean, state: SessionSnapshot, meta: Meta) => void;
    interface ActionOptions extends Record<string, unknown> {
        reason?: string;
        force?: boolean;
        forceEnable?: boolean;
        requestControlOnReadonly?: boolean;
        prePatch?: SessionPatch;
    }
    type SessionHandler = (options: ActionOptions) => void;
    type SessionGuard = (name: string, options: ActionOptions, state: SessionSnapshot) => unknown;
    interface SessionHost {
        document?: Document;
        nekoTerminalControl?: {
            canExecuteSessionAction?(name: string, options: ActionOptions): boolean;
            isReadonly?(): boolean;
            requestControl?(): void;
        };
        nekoReadonlyLock?: { isLocked(): boolean };
        nekoSessionControl?: ReturnType<typeof createSessionControlStore>;
        createSessionControlStore?: typeof createSessionControlStore;
        nekoReadSessionScreenSharing?: () => boolean;
    }
    interface StoreOptions {
        mirrorDom?: boolean;
        enforceTerminalControl?: boolean;
        hydrateFromDom?: boolean;
        document?: Document | null;
        window?: SessionHost | null;
    }
    interface SessionNotification {
        nextSnapshot: SessionSnapshot;
        prevSnapshot: SessionSnapshot;
        changedFields: string[];
        metaObj: Meta;
    }
    const root = (typeof window !== 'undefined' ? window : globalThis) as SessionHost;
    const CONTROL_KEYS = Object.freeze(Object.keys(CONTROL_DOM_SPEC) as ControlKey[]);

    function createDefaultState() {
        return {
            mic: { disabled: false, active: false, recording: false },
            mute: { disabled: true, active: false, recording: false },
            screen: { disabled: true, active: false },
            stop: { disabled: true, active: false, recording: false },
            reset: { disabled: false },
            returnSession: { disabled: false }
        };
    }

    function resolveDocument(docOption?: Document | null) {
        if (docOption !== undefined) {
            return docOption;
        }
        if (root && root.document) {
            return root.document;
        }
        if (typeof document !== 'undefined') {
            return document;
        }
        return null;
    }

    function readElementById(doc: Document | null, id: string) {
        if (!doc || typeof doc.getElementById !== 'function') {
            return null;
        }
        try {
            return (doc.getElementById(id) || null) as HTMLButtonElement | null;
        } catch (_) {
            return null;
        }
    }

    function hydrateStateFromDom(state: SessionState, doc: Document | null) {
        for (var i = 0; i < CONTROL_KEYS.length; i += 1) {
            var key = CONTROL_KEYS[i];
            var spec = CONTROL_DOM_SPEC[key];
            var el = readElementById(doc, spec.id);
            if (!el) continue;
            if (typeof el.disabled === 'boolean') {
                state[key].disabled = el.disabled;
            }
            if (el.classList && typeof el.classList.contains === 'function') {
                for (var j = 0; j < spec.classes.length; j += 1) {
                    var cls = spec.classes[j] as 'active' | 'recording';
                    state[key][cls] = !!el.classList.contains(cls);
                }
            }
        }
    }

    function mirrorControlToDom(doc: Document | null, controlKey: ControlKey, slot: ControlState) {
        var spec = CONTROL_DOM_SPEC[controlKey];
        if (!spec) return;
        var el = readElementById(doc, spec.id);
        if (!el) return;

        var targetDisabled = !!slot.disabled;
        if (el.disabled !== targetDisabled) {
            el.disabled = targetDisabled;
        }

        var classList = el.classList;
        if (!classList) return;
        for (var i = 0; i < spec.classes.length; i += 1) {
            var cls = spec.classes[i] as 'active' | 'recording';
            var wantClass = !!slot[cls];
            var hasClass = typeof classList.contains === 'function'
                ? !!classList.contains(cls)
                : null;
            if (wantClass) {
                if (hasClass !== true && typeof classList.add === 'function') {
                    classList.add(cls);
                }
            } else if (hasClass !== false && typeof classList.remove === 'function') {
                classList.remove(cls);
            }
        }
    }

    function snapshotState(state: SessionState, seq: number) {
        return {
            seq: seq,
            mic: {
                disabled: !!state.mic.disabled,
                active: !!state.mic.active,
                recording: !!state.mic.recording
            },
            mute: {
                disabled: !!state.mute.disabled,
                active: !!state.mute.active,
                recording: !!state.mute.recording
            },
            screen: {
                disabled: !!state.screen.disabled,
                active: !!state.screen.active
            },
            stop: {
                disabled: !!state.stop.disabled,
                active: !!state.stop.active,
                recording: !!state.stop.recording
            },
            reset: {
                disabled: !!state.reset.disabled
            },
            returnSession: {
                disabled: !!state.returnSession.disabled
            },
            voiceActive: !!(state.mic.active || state.mic.recording),
            voiceRecording: !!state.mic.recording,
            screenSharing: !!state.screen.active
        };
    }

    function normalizeMeta(meta?: string | Meta) {
        if (typeof meta === 'string') {
            return { reason: meta };
        }
        if (meta && typeof meta === 'object') {
            return Object.assign({}, meta);
        }
        return { reason: '' };
    }

    function createSessionControlStore(options?: StoreOptions) {
        var opts = options && typeof options === 'object' ? options : {};
        var mirrorDom = opts.mirrorDom !== false;
        var enforceTerminalControl = opts.enforceTerminalControl !== false;
        var hasCustomDoc = Object.prototype.hasOwnProperty.call(opts, 'document');
        var customDoc = hasCustomDoc ? opts.document : undefined;
        var hasCustomWindow = Object.prototype.hasOwnProperty.call(opts, 'window');
        var customWindow = hasCustomWindow ? opts.window : undefined;

        var state: SessionState = createDefaultState();
        var seq = 0;
        var actions: Record<string, { handler: SessionHandler } | undefined> = Object.create(null);
        var actionGuards: SessionGuard[] = [];
        var listeners: SessionSubscriber[] = [];
        var screenShareListeners: ScreenSubscriber[] = [];
        var notificationQueue: SessionNotification[] = [];
        var isNotifying = false;

        function getDoc() {
            if (!mirrorDom) return null;
            return resolveDocument(customDoc);
        }

        function getHostWindow() {
            return hasCustomWindow ? customWindow : root;
        }

        if (mirrorDom && opts.hydrateFromDom !== false) {
            hydrateStateFromDom(state, getDoc());
        }

        function syncControlKeysToDom(keys: readonly ControlKey[]) {
            var doc = getDoc();
            if (!doc) return;
            for (var i = 0; i < keys.length; i += 1) {
                var key = keys[i];
                if (state[key]) {
                    mirrorControlToDom(doc, key, state[key]);
                }
            }
        }

        function syncToDom() {
            syncControlKeysToDom(CONTROL_KEYS);
        }

        function getState() {
            return snapshotState(state, seq);
        }

        function flushNotifications() {
            if (isNotifying) return;
            isNotifying = true;
            try {
                while (notificationQueue.length > 0) {
                    var entry = notificationQueue.shift()!;
                    var snapshotListeners = listeners.slice();
                    for (var i = 0; i < snapshotListeners.length; i += 1) {
                        try {
                            snapshotListeners[i](
                                snapshotState(entry.nextSnapshot, entry.nextSnapshot.seq),
                                snapshotState(entry.prevSnapshot, entry.prevSnapshot.seq),
                                entry.changedFields.slice(),
                                Object.assign({}, entry.metaObj)
                            );
                        } catch (err) {
                            if (typeof console !== 'undefined' && typeof console.error === 'function') {
                                console.error('[SessionControlStore] subscriber error:', err);
                            }
                        }
                    }

                    if (entry.changedFields.indexOf('screen.active') !== -1 && screenShareListeners.length > 0) {
                        var shareSnapshotListeners = screenShareListeners.slice();
                        for (var j = 0; j < shareSnapshotListeners.length; j += 1) {
                            try {
                                var shareSnap = snapshotState(entry.nextSnapshot, entry.nextSnapshot.seq);
                                shareSnapshotListeners[j](
                                    shareSnap.screenSharing,
                                    shareSnap,
                                    Object.assign({}, entry.metaObj)
                                );
                            } catch (shareErr) {
                                if (typeof console !== 'undefined' && typeof console.error === 'function') {
                                    console.error('[SessionControlStore] screenShare subscriber error:', shareErr);
                                }
                            }
                        }
                    }
                }
            } finally {
                isNotifying = false;
            }
        }

        function enqueueNotification(nextSnapshot: SessionSnapshot, prevSnapshot: SessionSnapshot, changedFields: string[], metaObj: Meta) {
            notificationQueue.push({
                nextSnapshot: nextSnapshot,
                prevSnapshot: prevSnapshot,
                changedFields: changedFields,
                metaObj: metaObj
            });
            flushNotifications();
        }

        function patch(updates: SessionPatch, meta?: string | Meta) {
            if (!updates || typeof updates !== 'object') {
                return false;
            }
            var metaObj = normalizeMeta(meta);

            var prevSnapshot = null;
            var changedFields = [];
            var touchedControls: ControlKey[] = [];

            for (var i = 0; i < CONTROL_KEYS.length; i += 1) {
                var controlKey = CONTROL_KEYS[i];
                var controlPatch = updates[controlKey];
                if (!controlPatch || typeof controlPatch !== 'object') continue;

                touchedControls.push(controlKey);
                var slot = state[controlKey];
                var propNames = Object.keys(slot) as Array<keyof typeof slot>;
                for (var j = 0; j < propNames.length; j += 1) {
                    var prop = propNames[j];
                    if (!Object.prototype.hasOwnProperty.call(controlPatch, prop)) continue;
                    if (controlPatch[prop] === undefined) continue;
                    var nextValue = !!controlPatch[prop];
                    if (slot[prop] !== nextValue) {
                        if (!prevSnapshot) {
                            prevSnapshot = snapshotState(state, seq);
                        }
                        slot[prop] = nextValue;
                        changedFields.push(controlKey + '.' + prop);
                    }
                }
            }

            if (touchedControls.length > 0) {
                syncControlKeysToDom(touchedControls);
            }

            if (changedFields.length === 0) {
                return false;
            }

            seq += 1;
            var nextSnapshot = snapshotState(state, seq);
            enqueueNotification(nextSnapshot, prevSnapshot!, changedFields, metaObj);
            return true;
        }

        function reset(meta?: string | Meta) {
            return patch(createDefaultState(), meta || 'reset');
        }

        function setMicState(partial: Partial<ControlState>, meta?: string | Meta) {
            return patch({ mic: partial }, meta);
        }

        function setMuteState(partial: Partial<ControlState>, meta?: string | Meta) {
            return patch({ mute: partial }, meta);
        }

        function setScreenState(partial: Partial<ControlState>, meta?: string | Meta) {
            return patch({ screen: partial }, meta);
        }

        function setStopState(partial: Partial<ControlState>, meta?: string | Meta) {
            return patch({ stop: partial }, meta);
        }

        function setResetState(partial: Partial<ControlState>, meta?: string | Meta) {
            return patch({ reset: partial }, meta);
        }

        function setReturnSessionState(partial: Partial<ControlState>, meta?: string | Meta) {
            return patch({ returnSession: partial }, meta);
        }

        function subscribe(listener: SessionSubscriber) {
            if (typeof listener !== 'function') {
                return function noop() {};
            }
            listeners.push(listener);
            var active = true;
            return function unsubscribe() {
                if (!active) return;
                active = false;
                var idx = listeners.indexOf(listener);
                if (idx !== -1) {
                    listeners.splice(idx, 1);
                }
            };
        }

        function subscribeScreenSharing(listener: ScreenSubscriber) {
            if (typeof listener !== 'function') {
                return function noop() {};
            }
            screenShareListeners.push(listener);
            var active = true;
            return function unsubscribe() {
                if (!active) return;
                active = false;
                var idx = screenShareListeners.indexOf(listener);
                if (idx !== -1) {
                    screenShareListeners.splice(idx, 1);
                }
            };
        }

        function registerAction(actionName: string, handler: SessionHandler) {
            if (!Object.prototype.hasOwnProperty.call(ACTION_TO_CONTROL, actionName)) {
                throw new Error('Unknown session control action: ' + String(actionName));
            }
            if (typeof handler !== 'function') {
                throw new Error('Session control action handler must be a function: ' + String(actionName));
            }
            var entry = { handler: handler };
            actions[actionName] = entry;
            return function unregister() {
                if (actions[actionName] === entry) {
                    delete actions[actionName];
                }
            };
        }

        function unregisterAction(actionName: string, handler?: SessionHandler) {
            if (!Object.prototype.hasOwnProperty.call(ACTION_TO_CONTROL, actionName)) {
                return false;
            }
            var entry = actions[actionName];
            if (!entry) {
                return false;
            }
            if (handler !== undefined && entry.handler !== handler) {
                return false;
            }
            delete actions[actionName];
            return true;
        }

        function hasAction(actionName: string) {
            return !!(actions[actionName] && typeof actions[actionName].handler === 'function');
        }

        function addActionGuard(guard: SessionGuard) {
            if (typeof guard !== 'function') {
                return function noop() {};
            }
            actionGuards.push(guard);
            var active = true;
            return function removeGuard() {
                if (!active) return;
                active = false;
                var idx = actionGuards.indexOf(guard);
                if (idx !== -1) {
                    actionGuards.splice(idx, 1);
                }
            };
        }

        function removeActionGuard(guard: SessionGuard) {
            var idx = actionGuards.indexOf(guard);
            if (idx === -1) return false;
            actionGuards.splice(idx, 1);
            return true;
        }

        function runActionGuards(actionName: string, triggerOpts: ActionOptions) {
            if (enforceTerminalControl) {
                var hostWin = getHostWindow();
                if (hostWin) {
                    var tc = hostWin.nekoTerminalControl;
                    if (tc) {
                        try {
                            if (typeof tc.canExecuteSessionAction === 'function') {
                                if (tc.canExecuteSessionAction(actionName, triggerOpts) === false) {
                                    return false;
                                }
                            } else if (typeof tc.isReadonly === 'function' && tc.isReadonly()) {
                                return false;
                            }
                        } catch (tcErr) {
                            if (typeof console !== 'undefined' && typeof console.error === 'function') {
                                console.error('[SessionControlStore] terminal control guard error:', tcErr);
                            }
                            return false;
                        }
                    }
                    var lock = hostWin.nekoReadonlyLock;
                    if (lock && typeof lock.isLocked === 'function') {
                        try {
                            if (lock.isLocked()) {
                                return false;
                            }
                        } catch (lockErr) {
                            if (typeof console !== 'undefined' && typeof console.error === 'function') {
                                console.error('[SessionControlStore] readonly lock guard error:', lockErr);
                            }
                            return false;
                        }
                    }
                }
            }

            if (actionGuards.length > 0) {
                var snapshotGuards = actionGuards.slice();
                var stateSnap = getState();
                for (var i = 0; i < snapshotGuards.length; i += 1) {
                    try {
                        if (snapshotGuards[i](actionName, triggerOpts, stateSnap) === false) {
                            return false;
                        }
                    } catch (guardErr) {
                        if (typeof console !== 'undefined' && typeof console.error === 'function') {
                            console.error('[SessionControlStore] action guard error:', guardErr);
                        }
                        return false;
                    }
                }
            }

            return true;
        }

        function triggerAction(actionName: string, triggerOptions?: ActionOptions) {
            var controlKey = ACTION_TO_CONTROL[actionName as keyof typeof ACTION_TO_CONTROL];
            if (!controlKey) {
                return false;
            }
            var triggerOpts = triggerOptions && typeof triggerOptions === 'object' ? triggerOptions : {};
            var entry = actions[actionName];
            var handler = entry && entry.handler;
            if (typeof handler !== 'function') {
                return false;
            }
            // Explicit user-initiated readonly control request (e.g. Electron voice
            // hotkey while in goodbye+readonly mode where mic.disabled === true) must
            // reach terminal control before the disabled short-circuit, while still
            // refusing voice startup and mutating zero state.
            if (enforceTerminalControl
                    && actionName === ACTIONS.START_VOICE
                    && triggerOpts.requestControlOnReadonly === true) {
                var roHostWin = getHostWindow();
                var roTc = roHostWin && roHostWin.nekoTerminalControl;
                if (roTc && typeof roTc.isReadonly === 'function') {
                    var isReadonlyTerminal = false;
                    try {
                        isReadonlyTerminal = !!roTc.isReadonly();
                    } catch (roErr) {
                        if (typeof console !== 'undefined' && typeof console.error === 'function') {
                            console.error('[SessionControlStore] readonly check error:', roErr);
                        }
                        return false;
                    }
                    if (isReadonlyTerminal) {
                        try {
                            if (typeof roTc.canExecuteSessionAction === 'function') {
                                roTc.canExecuteSessionAction(actionName, triggerOpts);
                            } else if (typeof roTc.requestControl === 'function') {
                                roTc.requestControl();
                            }
                        } catch (reqErr) {
                            if (typeof console !== 'undefined' && typeof console.error === 'function') {
                                console.error('[SessionControlStore] readonly control request error:', reqErr);
                            }
                        }
                        return false;
                    }
                }
            }
            if (state[controlKey].disabled && triggerOpts.force !== true && triggerOpts.forceEnable !== true) {
                return false;
            }
            if (!runActionGuards(actionName, triggerOpts)) {
                return false;
            }

            var preUpdates: SessionPatch | null = null;
            if (triggerOpts.prePatch && typeof triggerOpts.prePatch === 'object') {
                preUpdates = Object.assign({}, triggerOpts.prePatch);
            }
            if (triggerOpts.forceEnable === true) {
                preUpdates = preUpdates || {};
                preUpdates[controlKey] = Object.assign({}, preUpdates[controlKey], { disabled: false });
            }
            if (preUpdates) {
                patch(preUpdates, triggerOpts.reason || (actionName + ':force-enable'));
                entry = actions[actionName];
                handler = entry && entry.handler;
                if (typeof handler !== 'function') {
                    return false;
                }
            }

            handler(triggerOpts);
            return true;
        }

        function startVoice(triggerOptions?: ActionOptions) {
            return triggerAction(ACTIONS.START_VOICE, triggerOptions);
        }

        function stopVoice(triggerOptions?: ActionOptions) {
            return triggerAction(ACTIONS.STOP_VOICE, triggerOptions);
        }

        function startScreenShare(triggerOptions?: ActionOptions) {
            return triggerAction(ACTIONS.START_SCREEN_SHARE, triggerOptions);
        }

        function stopScreenShare(triggerOptions?: ActionOptions) {
            return triggerAction(ACTIONS.STOP_SCREEN_SHARE, triggerOptions);
        }

        function resetSession(triggerOptions?: ActionOptions) {
            return triggerAction(ACTIONS.RESET_SESSION, triggerOptions);
        }

        function returnSession(triggerOptions?: ActionOptions) {
            return triggerAction(ACTIONS.RETURN_SESSION, triggerOptions);
        }

        return {
            ACTIONS: ACTIONS,
            getState: getState,
            patch: patch,
            reset: reset,
            syncToDom: syncToDom,
            setMicState: setMicState,
            setMuteState: setMuteState,
            setScreenState: setScreenState,
            setStopState: setStopState,
            setResetState: setResetState,
            setReturnSessionState: setReturnSessionState,
            subscribe: subscribe,
            subscribeScreenSharing: subscribeScreenSharing,
            registerAction: registerAction,
            unregisterAction: unregisterAction,
            hasAction: hasAction,
            addActionGuard: addActionGuard,
            removeActionGuard: removeActionGuard,
            triggerAction: triggerAction,
            startVoice: startVoice,
            stopVoice: stopVoice,
            startScreenShare: startScreenShare,
            stopScreenShare: stopScreenShare,
            resetSession: resetSession,
            returnSession: returnSession,
            isMicActive: function () { return !!state.mic.active; },
            isMicRecording: function () { return !!state.mic.recording; },
            isMicDisabled: function () { return !!state.mic.disabled; },
            isMuteDisabled: function () { return !!state.mute.disabled; },
            isScreenSharing: function () { return !!state.screen.active; },
            isScreenDisabled: function () { return !!state.screen.disabled; },
            isStopDisabled: function () { return !!state.stop.disabled; },
            isResetDisabled: function () { return !!state.reset.disabled; },
            isReturnSessionDisabled: function () { return !!state.returnSession.disabled; },
            canStartVoice: function () { return hasAction(ACTIONS.START_VOICE) && !state.mic.disabled; },
            isReady: function () { return true; }
        };
    }

    // Resolve the current store on each read. A reconnected desktop window
    // can replace the store or still expose the earlier snapshot-only API.
    function readSessionScreenSharing(): boolean {
        try {
            const control = root.nekoSessionControl;
            if (typeof control?.isScreenSharing === 'function') {
                return Boolean(control.isScreenSharing());
            }
            const state = control?.getState?.();
            return Boolean(state?.screenSharing || state?.screen?.active);
        } catch {
            return false;
        }
    }

    if (root) {
        root.nekoReadSessionScreenSharing = readSessionScreenSharing;
        root.createSessionControlStore = createSessionControlStore;
        if (!root.nekoSessionControl) {
            root.nekoSessionControl = createSessionControlStore();
        }
    }

    return { ACTIONS, createSessionControlStore };
}
