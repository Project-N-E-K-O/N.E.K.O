/**
 * Unified CrossWindowBus (Track 1A WEB-PR-6).
 *
 * Single cross-window messaging primitive for Pet (/), Compact (/chat), and
 * isolated-partition Full Chat (/chat_full, persist:neko-full-chat):
 *   - Electron (window.nekoDesktopHost.bus available): relays through main-process
 *     IPC (neko:cross-window-bus-publish / neko:cross-window-bus-deliver),
 *     byte-for-byte aligned with N.E.K.O.-PC PC-PR-3 chat-surface-protocol v1.
 *   - Pure Web / legacy desktop fallback: multiplexes all topics over a single
 *     BroadcastChannel('neko:cross-window-bus-v1'), falling back to same-origin
 *     window.opener.postMessage when BroadcastChannel is unavailable.
 *
 * Hard non-blocking invariants (aligned with PC-PR-3 B7.1):
 *   - Synchronous pure-JSON inspection + strict 512 KiB UTF-8 ceiling BEFORE any
 *     IPC / BroadcastChannel / postMessage call (rejects ArrayBuffer, TypedArray,
 *     Map, Set, RegExp, Error, Promise, Blob, Date, functions, symbols, circular
 *     refs, non-plain prototypes, and >524,288-byte payloads).
 *   - Monotonic msgId + unique senderId + targetScope ('all'|'pet'|'chat'|'others')
 *     with guaranteed zero self-loopback.
 *
 * The shell registers this domain without starting any transports.
 */
import type * as M from './messaging-types';

interface BusSubscription {
    topic: string | null;
    handler: M.BusHandler;
}

type JsonCheck = { ok: true; value: M.JsonValue | undefined } | { ok: false; reason: M.JsonFailure };

export function initCrossWindowBus(): void {
    const global: M.BusRuntime = typeof window !== 'undefined' ? window : globalThis;

    if (global.__nekoCrossWindowBusInstalled && global.nekoCrossWindowBus) {
        return;
    }

    var PROTOCOL_VERSION = 1;
    // Hard serialization ceiling matching PC-PR-3 CROSS_WINDOW_BUS_MAX_BYTES (512 KiB).
    var MAX_BYTES = 512 * 1024;
    var MAX_TOPIC_LEN = 128;
    var MAX_JSON_DEPTH = 64;
    var BROADCAST_CHANNEL_NAME = 'neko:cross-window-bus-v1';
    var BUS_DOM_EVENT = 'neko:cross-window-bus-message';
    var POST_MESSAGE_MARKER: '__nekoCrossWindowBusV1' = '__nekoCrossWindowBusV1';

    var TARGET_SCOPE = Object.freeze({
        ALL: 'all',
        PET: 'pet',
        CHAT: 'chat',
        OTHERS: 'others'
    });
    var TARGET_SCOPE_VALUES: readonly string[] = Object.freeze([
        TARGET_SCOPE.ALL,
        TARGET_SCOPE.PET,
        TARGET_SCOPE.CHAT,
        TARGET_SCOPE.OTHERS
    ]);

    var RENDERER_ROLE = Object.freeze({
        PET: 'pet',
        COMPACT_CHAT: 'compact-chat',
        FULL_CHAT: 'full-chat'
    });

    var UNSUPPORTED_TAG_SET: Record<string, boolean> = Object.freeze({
        '[object ArrayBuffer]': true,
        '[object SharedArrayBuffer]': true,
        '[object DataView]': true,
        '[object Map]': true,
        '[object Set]': true,
        '[object WeakMap]': true,
        '[object WeakSet]': true,
        '[object RegExp]': true,
        '[object Error]': true,
        '[object Promise]': true,
        '[object Blob]': true,
        '[object Date]': true,
        '[object File]': true
    });

    function hasControlChar(text: string) {
        for (var i = 0; i < text.length; i += 1) {
            var code = text.charCodeAt(i);
            if (code <= 0x1f || code === 0x7f) {
                return true;
            }
        }
        return false;
    }

    function utf8ByteLength(str: string) {
        if (typeof str !== 'string') {
            return 0;
        }
        if (typeof Buffer !== 'undefined' && typeof Buffer.byteLength === 'function') {
            return Buffer.byteLength(str, 'utf8');
        }
        if (typeof TextEncoder !== 'undefined') {
            return new TextEncoder().encode(str).length;
        }
        var bytes = 0;
        for (var i = 0; i < str.length; i += 1) {
            var code = str.charCodeAt(i);
            if (code <= 0x7f) {
                bytes += 1;
            } else if (code <= 0x7ff) {
                bytes += 2;
            } else if (code >= 0xd800 && code <= 0xdbff) {
                if (i + 1 < str.length) {
                    var next = str.charCodeAt(i + 1);
                    if (next >= 0xdc00 && next <= 0xdfff) {
                        bytes += 4;
                        i += 1;
                        continue;
                    }
                }
                bytes += 3;
            } else {
                bytes += 3;
            }
        }
        return bytes;
    }

    function isPlainObjectProto(value: object): value is Record<string, unknown> {
        var proto: object | null = Object.getPrototypeOf(value);
        if (proto === null || proto === Object.prototype) {
            return true;
        }
        // Cross-realm plain objects (e.g. iframe / Node vm sandboxes) have a
        // root Object.prototype whose own prototype is null.
        return Object.getPrototypeOf(proto) === null
            && proto.constructor
            && proto.constructor.name === 'Object';
    }

    function cloneJsonSafePayload(value: unknown, seen?: WeakSet<object>, depth?: number): JsonCheck {
        var activeSeen = seen || new WeakSet<object>();
        var currentDepth = depth || 0;
        if (currentDepth > MAX_JSON_DEPTH) {
            return { ok: false, reason: 'unserializable-payload' };
        }
        if (value === null || value === undefined) {
            return { ok: true, value: value };
        }
        var valueType = typeof value;
        if (valueType === 'boolean' || valueType === 'string') {
            return { ok: true, value: value as boolean | string };
        }
        if (valueType === 'number') {
            return { ok: true, value: Number.isFinite(value) ? value as number : null };
        }
        if (valueType === 'bigint' || valueType === 'function' || valueType === 'symbol') {
            return { ok: false, reason: 'unsupported-payload-type' };
        }
        if (valueType !== 'object') {
            return { ok: false, reason: 'unsupported-payload-type' };
        }
        if (activeSeen.has(value)) {
            return { ok: false, reason: 'unserializable-payload' };
        }
        var tag = Object.prototype.toString.call(value);
        if (
            UNSUPPORTED_TAG_SET[tag]
            || ArrayBuffer.isView(value)
            || value instanceof ArrayBuffer
            || (typeof SharedArrayBuffer !== 'undefined' && value instanceof SharedArrayBuffer)
            || value instanceof Map
            || value instanceof Set
            || value instanceof WeakMap
            || value instanceof WeakSet
            || value instanceof RegExp
            || value instanceof Error
            || value instanceof Promise
            || (typeof Blob !== 'undefined' && value instanceof Blob)
        ) {
            return { ok: false, reason: 'unsupported-payload-type' };
        }

        activeSeen.add(value);
        if (Array.isArray(value)) {
            var arrSnapshot = new Array<M.JsonValue>(value.length);
            for (var i = 0; i < value.length; i += 1) {
                var itemValue: unknown;
                try {
                    itemValue = value[i];
                } catch (_) {
                    activeSeen.delete(value);
                    return { ok: false, reason: 'unserializable-payload' };
                }
                var itemCheck = cloneJsonSafePayload(itemValue, activeSeen, currentDepth + 1);
                if (!itemCheck.ok) {
                    activeSeen.delete(value);
                    return itemCheck;
                }
                arrSnapshot[i] = itemCheck.value === undefined ? null : itemCheck.value;
            }
            activeSeen.delete(value);
            return { ok: true, value: arrSnapshot };
        }

        if (!isPlainObjectProto(value)) {
            activeSeen.delete(value);
            return { ok: false, reason: 'unsupported-payload-type' };
        }

        // Build a null-prototype snapshot with pure data properties so JSON.stringify
        // never executes uninspected toJSON hooks or re-invokes getters.
        var objSnapshot: Record<string, M.JsonValue> = Object.create(null);
        var keys = Object.keys(value);
        for (var k = 0; k < keys.length; k += 1) {
            var propKey = keys[k];
            var propValue: unknown;
            try {
                propValue = value[propKey];
            } catch (_) {
                activeSeen.delete(value);
                return { ok: false, reason: 'unserializable-payload' };
            }
            var propCheck = cloneJsonSafePayload(propValue, activeSeen, currentDepth + 1);
            if (!propCheck.ok) {
                activeSeen.delete(value);
                return propCheck;
            }
            if (propCheck.value !== undefined) {
                objSnapshot[propKey] = propCheck.value;
            }
        }
        activeSeen.delete(value);
        return { ok: true, value: objSnapshot };
    }

    function validateCrossWindowBusMessage(raw: M.BusCandidate, maxBytes: number): M.ValidationResult {
        var ceiling = Number.isFinite(Number(maxBytes)) && Number(maxBytes) > 0
            ? Math.floor(Number(maxBytes))
            : MAX_BYTES;
        if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
            return { ok: false, reason: 'invalid-message' };
        }
        if (raw.protocolVersion !== undefined && raw.protocolVersion !== PROTOCOL_VERSION) {
            return { ok: false, reason: 'unsupported-protocol-version' };
        }
        if (typeof raw.topic !== 'string' || raw.topic.length > MAX_TOPIC_LEN) {
            return { ok: false, reason: 'invalid-topic' };
        }
        var topic = raw.topic.trim();
        if (!topic || hasControlChar(topic)) {
            return { ok: false, reason: 'invalid-topic' };
        }
        var targetScope = raw.targetScope === undefined ? TARGET_SCOPE.OTHERS : raw.targetScope;
        if (typeof targetScope !== 'string' || TARGET_SCOPE_VALUES.indexOf(targetScope) === -1) {
            return { ok: false, reason: 'invalid-target-scope' };
        }
        var normalizedPayload = raw.payload === undefined ? null : raw.payload;
        var safetyCheck = cloneJsonSafePayload(normalizedPayload);
        if (!safetyCheck.ok) {
            return { ok: false, reason: safetyCheck.reason };
        }
        var serialized: string;
        try {
            serialized = JSON.stringify({
                topic: topic,
                targetScope: targetScope,
                payload: safetyCheck.value
            });
        } catch (_) {
            return { ok: false, reason: 'unserializable-payload' };
        }
        if (typeof serialized !== 'string') {
            return { ok: false, reason: 'unserializable-payload' };
        }
        var byteLength = utf8ByteLength(serialized);
        if (byteLength > ceiling) {
            return {
                ok: false,
                reason: 'payload-too-large',
                byteLength: byteLength,
                maxBytes: ceiling
            };
        }
        var safePayload: M.JsonValue = null;
        try {
            safePayload = (JSON.parse(serialized) as { payload: M.JsonValue }).payload;
        } catch (_) {
            return { ok: false, reason: 'unserializable-payload' };
        }
        return {
            ok: true,
            topic: topic,
            targetScope: targetScope as M.TargetScope,
            payload: safePayload,
            byteLength: byteLength
        };
    }

    function generateSenderId(win: M.BusRuntime) {
        try {
            if (win && win.crypto && typeof win.crypto.randomUUID === 'function') {
                return 'bus-' + win.crypto.randomUUID();
            }
        } catch (_) {}
        return 'bus-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
    }

    function resolveWindowOrigin(win: M.BusRuntime) {
        try {
            var origin = win && win.location && typeof win.location.origin === 'string'
                ? win.location.origin
                : '';
            if (origin && origin !== 'null') {
                return origin;
            }
        } catch (_) {}
        return '';
    }

    function resolveRendererRole(win: M.BusRuntime): M.RendererRole {
        try {
            var pathname = (win && win.location && typeof win.location.pathname === 'string')
                ? win.location.pathname
                : '';
            if (/^\/chat_full(?:\/|$)/.test(pathname)) {
                return RENDERER_ROLE.FULL_CHAT;
            }
            if (/^\/chat(?:\/|$)/.test(pathname)) {
                var body = win && win.document && win.document.body;
                if (body && typeof body.getAttribute === 'function' && body.getAttribute('data-chat-host-kind') === 'full') {
                    return RENDERER_ROLE.FULL_CHAT;
                }
                return RENDERER_ROLE.COMPACT_CHAT;
            }
        } catch (_) {}
        return RENDERER_ROLE.PET;
    }

    function matchesTargetScope(targetScope: string, role: string) {
        if (!targetScope || targetScope === TARGET_SCOPE.ALL || targetScope === TARGET_SCOPE.OTHERS) {
            return true;
        }
        if (targetScope === TARGET_SCOPE.PET) {
            return role === RENDERER_ROLE.PET;
        }
        if (targetScope === TARGET_SCOPE.CHAT) {
            return role === RENDERER_ROLE.COMPACT_CHAT || role === RENDERER_ROLE.FULL_CHAT;
        }
        return false;
    }

    function resolveHostBus(win: M.BusRuntime) {
        try {
            var host = win && win.nekoDesktopHost;
            var bus = host && host.bus;
            if (bus && typeof bus.publish === 'function' && typeof bus.subscribe === 'function') {
                return bus;
            }
        } catch (_) {}
        return null;
    }

    function createCrossWindowBus(options?: M.BusOptions): M.CrossWindowBus {
        var opts = options && typeof options === 'object' ? options : {};
        var win = opts.window || global;
        var maxBytes = Number.isFinite(Number(opts.maxBytes)) && Number(opts.maxBytes) > 0
            ? Math.floor(Number(opts.maxBytes))
            : MAX_BYTES;
        var channelName = typeof opts.channelName === 'string' && opts.channelName.trim()
            ? opts.channelName.trim()
            : BROADCAST_CHANNEL_NAME;
        var senderId = typeof opts.senderId === 'string' && opts.senderId.trim()
            ? opts.senderId.trim()
            : generateSenderId(win);

        var subscribers = new Set<BusSubscription>();
        var peerWindows = new Set<Window>();
        var localMsgSeq = 0;
        var destroyed = false;
        var transportMode: M.Transport = 'none';
        var hostBus: M.HostBus | null = null;
        var hostBusUnsubscribe: (() => void) | null = null;
        var broadcastChannel: BroadcastChannel | null = null;
        var windowMessageBound = false;
        var pagehideBound = false;
        var unloadBound = false;
        var pendingDestroyTimer: number | ReturnType<typeof setTimeout> | null = null;

        function getCurrentRole() {
            if (typeof opts.role === 'string' && opts.role) {
                return opts.role;
            }
            return resolveRendererRole(win);
        }

        function getCurrentOrigin() {
            if (typeof opts.origin === 'string') {
                return opts.origin;
            }
            return resolveWindowOrigin(win);
        }

        function dispatchDomEvent(envelope: M.BusEnvelope) {
            try {
                if (win && typeof win.dispatchEvent === 'function' && typeof win.CustomEvent === 'function') {
                    win.dispatchEvent(new win.CustomEvent(BUS_DOM_EVENT, { detail: envelope }));
                }
            } catch (_) {}
        }

        function deliverEnvelope(envelope: M.BusEnvelope | undefined, fromHostIpc: boolean) {
            if (destroyed || !envelope || typeof envelope !== 'object') {
                return;
            }
            if (envelope.protocolVersion !== undefined && envelope.protocolVersion !== PROTOCOL_VERSION) {
                return;
            }
            var topic = typeof envelope.topic === 'string' ? envelope.topic.trim() : '';
            if (!topic || topic.length > MAX_TOPIC_LEN || hasControlChar(topic)) {
                return;
            }
            // Guarantee zero self-loopback even if a transport echoes messages back.
            if (envelope.senderId !== undefined && envelope.senderId === senderId) {
                return;
            }
            var expectedOrigin = getCurrentOrigin();
            if (expectedOrigin && typeof envelope.origin === 'string' && envelope.origin && envelope.origin !== expectedOrigin) {
                return;
            }
            if (!fromHostIpc && envelope.targetScope !== undefined && !matchesTargetScope(envelope.targetScope, getCurrentRole())) {
                return;
            }
            var list = Array.from(subscribers);
            for (var i = 0; i < list.length; i += 1) {
                var sub = list[i];
                if (sub.topic && sub.topic !== topic) {
                    continue;
                }
                try {
                    sub.handler(envelope);
                } catch (_) {}
            }
            // In Electron IPC mode common-bridges.js already dispatches the DOM event.
            if (!fromHostIpc) {
                dispatchDomEvent(envelope);
            }
        }

        function handleBroadcastChannelMessage(event: MessageEvent<M.BusEnvelope>) {
            var envelope = event && event.data;
            deliverEnvelope(envelope, false);
        }

        function registerPeerWindow(peerWin: Window) {
            if (destroyed || !peerWin || peerWin === win) {
                return false;
            }
            try {
                if (peerWin.closed || typeof peerWin.postMessage !== 'function') {
                    return false;
                }
            } catch (_) {
                return false;
            }
            peerWindows.add(peerWin);
            return true;
        }

        function handleWindowMessage(event: MessageEvent<M.WindowPacket>) {
            if (destroyed || !event) {
                return;
            }
            var expectedOrigin = getCurrentOrigin();
            if (!expectedOrigin || event.origin !== expectedOrigin) {
                return;
            }
            var packet = event.data;
            if (!packet || typeof packet !== 'object' || packet[POST_MESSAGE_MARKER] !== true) {
                return;
            }
            if (event.source) {
                registerPeerWindow(event.source as Window);
            }
            deliverEnvelope(packet.envelope, false);
        }

        function handleUnload() {
            api.destroy();
        }

        function handlePageHide(event: PageTransitionEvent) {
            if (event && event.persisted) {
                return;
            }
            // In native browser-fired pagehide, microtask checkpoints can drain
            // after each individual listener returns. Defer destruction to unload
            // and a macrotask so later-registered pagehide listeners (interpage
            // terminal state & theater speech allowlist withdrawal) can still
            // publish their final messages before the bus closes.
            if (!unloadBound && win && typeof win.addEventListener === 'function') {
                try {
                    win.addEventListener('unload', handleUnload, { once: true });
                    unloadBound = true;
                } catch (_) {}
            }
            if (pendingDestroyTimer === null) {
                var scheduleTimer = (win && typeof win.setTimeout === 'function')
                    ? win.setTimeout
                    : (typeof setTimeout === 'function' ? setTimeout : null);
                if (scheduleTimer) {
                    pendingDestroyTimer = scheduleTimer(function () {
                        pendingDestroyTimer = null;
                        api.destroy();
                    }, 0);
                } else {
                    api.destroy();
                }
            }
        }

        function bindWindowMessageListener() {
            if (windowMessageBound || !win || typeof win.addEventListener !== 'function') {
                return;
            }
            try {
                win.addEventListener('message', handleWindowMessage);
                windowMessageBound = true;
            } catch (_) {}
        }

        function initTransport() {
            hostBus = opts.hostBus !== undefined ? opts.hostBus : resolveHostBus(win);
            if (hostBus && typeof hostBus.publish === 'function' && typeof hostBus.subscribe === 'function') {
                transportMode = 'electron-ipc';
                try {
                    hostBusUnsubscribe = hostBus.subscribe(function (envelope: M.BusEnvelope) {
                        deliverEnvelope(envelope, true);
                    });
                } catch (_) {
                    hostBusUnsubscribe = null;
                }
                return;
            }

            var BroadcastChannelCtor = opts.BroadcastChannel !== undefined
                ? opts.BroadcastChannel
                : (win && win.BroadcastChannel) || (typeof BroadcastChannel !== 'undefined' ? BroadcastChannel : undefined);

            if (typeof BroadcastChannelCtor === 'function') {
                try {
                    broadcastChannel = new BroadcastChannelCtor(channelName) as BroadcastChannel;
                    if (typeof broadcastChannel.addEventListener === 'function') {
                        broadcastChannel.addEventListener('message', handleBroadcastChannelMessage);
                    } else {
                        broadcastChannel.onmessage = handleBroadcastChannelMessage;
                    }
                    transportMode = 'broadcast-channel';
                    bindWindowMessageListener();
                    return;
                } catch (_) {
                    broadcastChannel = null;
                }
            }

            var hasOpener = false;
            try {
                hasOpener = !!(win && win.opener && !win.opener.closed && typeof win.opener.postMessage === 'function');
            } catch (_) {
                hasOpener = false;
            }
            if (hasOpener || (win && typeof win.addEventListener === 'function')) {
                bindWindowMessageListener();
                transportMode = hasOpener ? 'post-message' : (windowMessageBound ? 'post-message' : 'none');
                return;
            }
            transportMode = 'none';
        }

        function publish(topic: string, payload: unknown, publishOptions?: M.PublishOptions): M.PublishResult {
            if (destroyed) {
                return {
                    ok: false,
                    reason: 'bus-destroyed',
                    transport: 'none'
                };
            }
            var pubOpts = publishOptions && typeof publishOptions === 'object' ? publishOptions : {};
            var validated = validateCrossWindowBusMessage({
                protocolVersion: PROTOCOL_VERSION,
                topic: topic,
                targetScope: pubOpts.targetScope,
                payload: payload
            }, maxBytes);
            if (!validated.ok) {
                var failResult: M.ValidationFailure & { transport: M.Transport } = {
                    ok: false,
                    reason: validated.reason,
                    transport: transportMode
                };
                if (validated.byteLength !== undefined) {
                    failResult.byteLength = validated.byteLength;
                }
                if (validated.maxBytes !== undefined) {
                    failResult.maxBytes = validated.maxBytes;
                }
                return failResult;
            }

            if (transportMode === 'electron-ipc' && hostBus) {
                try {
                    var ack = Promise.resolve(hostBus.publish(
                        validated.topic,
                        validated.payload,
                        { targetScope: validated.targetScope }
                    )).catch(function () {
                        return { ok: false, reason: 'ipc-publish-failed' };
                    });
                    return {
                        ok: true,
                        byteLength: validated.byteLength,
                        transport: 'electron-ipc',
                        ack: ack
                    };
                } catch (_) {
                    return {
                        ok: false,
                        reason: 'ipc-publish-failed',
                        transport: 'electron-ipc'
                    };
                }
            }

            localMsgSeq += 1;
            var msgId = localMsgSeq;
            var envelope: M.BusEnvelope = {
                protocolVersion: PROTOCOL_VERSION,
                msgId: msgId,
                topic: validated.topic,
                targetScope: validated.targetScope,
                senderRole: getCurrentRole(),
                senderId: senderId,
                origin: getCurrentOrigin(),
                timestamp: Date.now(),
                payload: validated.payload
            };

            if (transportMode === 'broadcast-channel' && broadcastChannel) {
                try {
                    broadcastChannel.postMessage(envelope);
                    return {
                        ok: true,
                        msgId: msgId,
                        byteLength: validated.byteLength,
                        transport: 'broadcast-channel'
                    };
                } catch (_) {
                    // Fall through to opener.postMessage if BroadcastChannel failed.
                }
            }

            var targetWindows: Window[] = [];
            if (pubOpts.targetWindow) {
                targetWindows.push(pubOpts.targetWindow);
            } else {
                try {
                    if (win && win.opener && !win.opener.closed && typeof win.opener.postMessage === 'function') {
                        targetWindows.push(win.opener);
                    }
                } catch (_) {}
                peerWindows.forEach(function (peer) {
                    try {
                        if (!peer || peer === win || peer.closed || typeof peer.postMessage !== 'function') {
                            peerWindows.delete(peer);
                            return;
                        }
                        if (targetWindows.indexOf(peer) === -1) {
                            targetWindows.push(peer);
                        }
                    } catch (_) {
                        peerWindows.delete(peer);
                    }
                });
            }
            var liveTargets: Window[] = [];
            for (var t = 0; t < targetWindows.length; t += 1) {
                var candidate = targetWindows[t];
                try {
                    if (candidate && candidate !== win && !candidate.closed && typeof candidate.postMessage === 'function') {
                        liveTargets.push(candidate);
                    }
                } catch (_) {}
            }
            if (liveTargets.length > 0) {
                var targetOrigin = getCurrentOrigin();
                if (!targetOrigin) {
                    return {
                        ok: false,
                        reason: 'untrusted-origin',
                        transport: 'post-message'
                    };
                }
                var packet: M.WindowPacket = {};
                packet[POST_MESSAGE_MARKER] = true;
                packet.envelope = envelope;
                var sentCount = 0;
                for (var idx = 0; idx < liveTargets.length; idx += 1) {
                    try {
                        liveTargets[idx].postMessage(packet, targetOrigin);
                        sentCount += 1;
                    } catch (_) {}
                }
                if (sentCount > 0) {
                    return {
                        ok: true,
                        msgId: msgId,
                        byteLength: validated.byteLength,
                        transport: 'post-message'
                    };
                }
                return {
                    ok: false,
                    reason: 'post-message-failed',
                    transport: 'post-message'
                };
            }

            return {
                ok: false,
                reason: 'transport-unavailable',
                transport: transportMode
            };
        }

        function subscribe(topicOrHandler: string | M.BusHandler, maybeHandler?: M.BusHandler) {
            if (destroyed) {
                return function noopUnsubscribe() {};
            }
            var entry: BusSubscription | null = null;
            if (typeof topicOrHandler === 'function') {
                entry = { topic: null, handler: topicOrHandler };
            } else if (typeof topicOrHandler === 'string' && typeof maybeHandler === 'function') {
                var trimmedTopic = topicOrHandler.trim();
                if (!trimmedTopic || trimmedTopic.length > MAX_TOPIC_LEN || hasControlChar(trimmedTopic)) {
                    return function noopUnsubscribe() {};
                }
                entry = { topic: trimmedTopic, handler: maybeHandler };
            }
            if (!entry) {
                return function noopUnsubscribe() {};
            }
            const subscription = entry;
            subscribers.add(subscription);
            var active = true;
            return function unsubscribe() {
                if (!active) {
                    return;
                }
                active = false;
                subscribers.delete(subscription);
            };
        }

        function getTransportMode(): M.Transport {
            return destroyed ? 'none' : transportMode;
        }

        function destroy() {
            if (destroyed) {
                return;
            }
            destroyed = true;
            transportMode = 'none';
            subscribers.clear();
            peerWindows.clear();
            if (pendingDestroyTimer !== null) {
                try {
                    var cancelTimer = (win && typeof win.clearTimeout === 'function')
                        ? win.clearTimeout
                        : (typeof clearTimeout === 'function' ? clearTimeout : null);
                    if (cancelTimer) cancelTimer(pendingDestroyTimer);
                } catch (_) {}
                pendingDestroyTimer = null;
            }
            if (typeof hostBusUnsubscribe === 'function') {
                try { hostBusUnsubscribe(); } catch (_) {}
                hostBusUnsubscribe = null;
            }
            hostBus = null;
            if (broadcastChannel) {
                try {
                    if (typeof broadcastChannel.removeEventListener === 'function') {
                        broadcastChannel.removeEventListener('message', handleBroadcastChannelMessage);
                    }
                    broadcastChannel.onmessage = null;
                    if (typeof broadcastChannel.close === 'function') {
                        broadcastChannel.close();
                    }
                } catch (_) {}
                broadcastChannel = null;
            }
            if (windowMessageBound && win && typeof win.removeEventListener === 'function') {
                try { win.removeEventListener('message', handleWindowMessage); } catch (_) {}
                windowMessageBound = false;
            }
            if (pagehideBound && win && typeof win.removeEventListener === 'function') {
                try { win.removeEventListener('pagehide', handlePageHide); } catch (_) {}
                pagehideBound = false;
            }
            if (unloadBound && win && typeof win.removeEventListener === 'function') {
                try { win.removeEventListener('unload', handleUnload); } catch (_) {}
                unloadBound = false;
            }
        }

        initTransport();

        if (opts.autoBindPageHide !== false && win && typeof win.addEventListener === 'function') {
            try {
                win.addEventListener('pagehide', handlePageHide);
                pagehideBound = true;
            } catch (_) {}
        }

        var api: M.CrossWindowBus = {
            PROTOCOL_VERSION: PROTOCOL_VERSION,
            MAX_BYTES: maxBytes,
            MAX_TOPIC_LEN: MAX_TOPIC_LEN,
            BROADCAST_CHANNEL_NAME: channelName,
            BUS_DOM_EVENT: BUS_DOM_EVENT,
            TARGET_SCOPE: TARGET_SCOPE,
            RENDERER_ROLE: RENDERER_ROLE,
            publish: publish,
            subscribe: subscribe,
            registerPeerWindow: registerPeerWindow,
            getTransportMode: getTransportMode,
            getSenderId: function () { return senderId; },
            getRole: getCurrentRole,
            validateMessage: function (raw: unknown) { return validateCrossWindowBusMessage(raw as M.BusCandidate, maxBytes); },
            utf8ByteLength: utf8ByteLength,
            destroy: destroy
        };

        return api;
    }

    global.__nekoCrossWindowBusInstalled = true;
    global.createNekoCrossWindowBus = createCrossWindowBus;
    global.nekoCrossWindowBus = createCrossWindowBus({ window: global });
}
