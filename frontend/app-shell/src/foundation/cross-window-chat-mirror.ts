/**
 * Cross-window React chat mirror bus.
 *
 * Mirrors reactChatWindowHost append/update calls, recommendation snapshots,
 * and listening-context probes across windows:
 *   - Unified CrossWindowBus (`window.nekoCrossWindowBus`, topic: `'chat-mirror'`):
 *     - Electron (PC-PR-3 `window.nekoDesktopHost.bus`): relays via main-process
 *       IPC so isolated partitions such as `persist:neko-full-chat` stay in sync
 *       within the strict 512 KiB pure-JSON ceiling.
 *     - Pure Web: multiplexes over `BroadcastChannel('neko:cross-window-bus-v1')`
 *       (or same-origin `opener.postMessage` fallback).
 *   - Legacy Electron fallback (without `nekoDesktopHost.bus`): relays via
 *     `window.nekoElectronMusicBridge` (`chat_mirror` events on
 *     `neko:electron-music-bridge`) so older desktop shells keep working.
 *   - Standalone no-bus fallback: `BroadcastChannel('neko_chat_ui_mirror')`.
 *
 * Before publishing across windows, all inline `data:` URLs (custom avatars,
 * screenshots, image attachments) are stripped and replaced with same-origin
 * HTTP URLs or lightweight reference keys so wire payloads stay strictly <= 512 KiB.
 *
 * Public globals preserved for all callers (app-proactive.js,
 * app-recommendations.js, avatar-listening-context.js, music_ui.js):
 *   - window.__nekoBroadcastChatMirror(payload)
 *   - window.__nekoMirrorChatAppend(host, message)
 *   - window.__nekoMirrorChatUpdate(host, messageId, patch)
 */
import type * as M from './messaging-types';
import type { FoundationWindow } from './window';

declare const window: FoundationWindow;

export function initCrossWindowChatMirror(): void {
    if (window.__nekoCrossWindowChatMirrorInstalled) {
        return;
    }
    window.__nekoCrossWindowChatMirrorInstalled = true;

    const CHAT_MIRROR_TOPIC = 'chat-mirror';
    const CHAT_MIRROR_CHANNEL_NAME = 'neko_chat_ui_mirror';
    const ELECTRON_BRIDGE_EVENT_NAME = 'neko:electron-music-bridge';
    const MAX_WIRE_BYTES = 512 * 1024;
    const CHAT_MIRROR_SENDER_ID = (Date.now().toString(36) + Math.random().toString(36).slice(2, 10));

    const AVATAR_DATA_URL_KEYS: Record<string, boolean> = Object.freeze({
        avatarUrl: true,
        baseAvatarUrl: true,
        avatarDataUrl: true,
    });
    const MEDIA_DATA_URL_KEYS: Record<string, boolean> = Object.freeze({
        url: true,
        src: true,
        dataUrl: true,
        data_url: true,
        imageUrl: true,
        image_url: true,
        thumbnailUrl: true,
        cover: true,
    });
    const FALLBACK_HTTP_URL_KEYS = ['httpUrl', 'proxyUrl', 'remoteUrl', 'sourceUrl', 'fallbackUrl'];

    // Resolve at event time. This script runs before page configuration and
    // avatar identity arrive, and both can change without a page reload.
    const roleScoped = window.document?.documentElement?.getAttribute?.('data-neko-role-runtime') === '1';
    const visibleIds = new Map<string, M.AvatarIdentity>();
    let switchedAt = 0;
    let committedEpoch = 0;

    function isInlineDataUrl(value: unknown): value is string {
        return typeof value === 'string'
            && /^\s*data:(?:[\w.+-]+\/[\w.+-]+(?:;[^,\s]*)*|;base64),/i.test(value);
    }

    function isSafeHttpOrRelativeUrl(value: unknown): value is string {
        return typeof value === 'string' && /^(?:\/(?!\/)|https?:\/\/)/i.test(value.trim());
    }

    function extractDataUrlMime(dataUrl: string) {
        const match = /^\s*data:([^;,\s]+)/i.exec(String(dataUrl || ''));
        return match && match[1] ? match[1].toLowerCase() : 'application/octet-stream';
    }

    function buildAvatarRef(sourceObj: Record<string, unknown>): M.AvatarRef {
        if (sourceObj && sourceObj.role === 'user') {
            return { kind: 'user-avatar-ref' };
        }
        const identity = window.appChatAvatarState?.getIdentity?.() || null;
        const record = window.appChatAvatarState?.getRecord?.() || null;
        const explicitUid = (sourceObj && (sourceObj.characterUid || sourceObj.character_uid)) || '';
        const author = (sourceObj && typeof sourceObj.author === 'string') ? sourceObj.author.trim() : '';
        const currentName = (identity && typeof identity.name === 'string' && identity.name)
            || (window.lanlan_config && typeof window.lanlan_config.lanlan_name === 'string' && window.lanlan_config.lanlan_name)
            || '';
        if (!explicitUid && author && currentName && author !== currentName) {
            return {
                kind: 'local-avatar-cache',
                author: author,
            };
        }
        const uid = explicitUid || (identity && identity.uid) || '';
        const revision = (!explicitUid || (identity && identity.uid === explicitUid))
            && record && typeof record.revision === 'string'
            ? record.revision
            : '';
        if (uid) {
            const url = '/api/characters/by-uid/' + encodeURIComponent(String(uid)) + '/chat-avatar'
                + (revision ? '?rev=' + encodeURIComponent(revision) : '');
            const ref: Extract<M.AvatarRef, {kind: 'character-chat-avatar'}> = {
                kind: 'character-chat-avatar',
                url: url,
                uid: String(uid),
            };
            if (revision) ref.revision = revision;
            return ref;
        }
        return {
            kind: 'local-avatar-cache',
            author: author,
        };
    }

    function findFallbackHttpUrl(obj: object) {
        if (!obj || typeof obj !== 'object') return '';
        for (let i = 0; i < FALLBACK_HTTP_URL_KEYS.length; i += 1) {
            const candidate = (obj as Record<string, unknown>)[FALLBACK_HTTP_URL_KEYS[i]];
            if (isSafeHttpOrRelativeUrl(candidate)) {
                return candidate.trim();
            }
        }
        return '';
    }

    function buildAttachmentRef(obj: Record<string, unknown>, fieldName: string, dataUrl: string, indexHint: number): M.AttachmentRef {
        const rawKey = (obj && (obj.attachmentKey || obj.attachmentId || obj.attachment_id || obj.id))
            || ('inline-' + fieldName + '-' + String(indexHint));
        return {
            kind: 'attachment-ref',
            key: String(rawKey),
            mimeType: extractDataUrlMime(dataUrl),
        };
    }

    function sanitizeWireValue(value: unknown, indexHint: number, depth: number): M.JsonValue | undefined {
        if (depth > 32) return undefined;
        if (value === null || value === undefined) return value;
        const valueType = typeof value;
        if (valueType === 'boolean' || valueType === 'number') return value as boolean | number;
        if (valueType === 'string') {
            if (isInlineDataUrl(value)) {
                return {
                    kind: 'attachment-ref',
                    key: 'inline-item-' + String(indexHint),
                    mimeType: extractDataUrlMime(value),
                };
            }
            return value as string;
        }
        if (valueType !== 'object') return undefined;
        if (Array.isArray(value)) {
            const next: M.JsonValue[] = [];
            for (let i = 0; i < value.length; i += 1) {
                const sanitizedItem = sanitizeWireValue(value[i], i, depth + 1);
                if (sanitizedItem !== undefined) {
                    next.push(sanitizedItem);
                }
            }
            return next;
        }
        const out: Record<string, M.JsonValue> = {};
        const keys = Object.keys(value);
        for (let i = 0; i < keys.length; i += 1) {
            const key = keys[i];
            const prop = (value as Record<string, unknown>)[key];
            if (prop === undefined) continue;
            if (typeof prop === 'string') {
                if (AVATAR_DATA_URL_KEYS[key] && isInlineDataUrl(prop)) {
                    if (!out.avatarRef) {
                        out.avatarRef = buildAvatarRef(value as Record<string, unknown>);
                    }
                    continue;
                }
                if (MEDIA_DATA_URL_KEYS[key] && isInlineDataUrl(prop)) {
                    const fallbackUrl = findFallbackHttpUrl(value);
                    if (fallbackUrl) {
                        out[key] = fallbackUrl;
                    } else if (!out.attachmentRef) {
                        out.attachmentRef = buildAttachmentRef(value as Record<string, unknown>, key, prop, indexHint);
                    }
                    continue;
                }
                out[key] = prop;
                continue;
            }
            const sanitizedProp = sanitizeWireValue(prop, i, depth + 1);
            if (sanitizedProp !== undefined) {
                out[key] = sanitizedProp;
            }
        }
        return out;
    }

    function sanitizeMirrorPayloadForWire(payload: M.MirrorPayload) {
        if (!payload || typeof payload !== 'object') return {};
        return sanitizeWireValue(payload, 0, 0) || {};
    }

    function resolveLocalAvatarFromRef(avatarRef: M.AvatarRef | undefined, role?: string) {
        if (!avatarRef || typeof avatarRef !== 'object' || role === 'user' || avatarRef.kind === 'user-avatar-ref') {
            return '';
        }
        try {
            if (avatarRef.kind === 'character-chat-avatar') {
                if (!avatarRef.uid) return '';
                const state = window.appChatAvatarState;
                const identity = state && typeof state.getIdentity === 'function' ? state.getIdentity() : null;
                if (!identity || identity.uid !== avatarRef.uid) return '';
                if (typeof state!.getDataUrl === 'function') {
                    const customUrl = state!.getDataUrl();
                    if (customUrl) return customUrl;
                }
                if (window.appChatAvatar && typeof window.appChatAvatar.getCurrentAvatarDataUrl === 'function') {
                    return window.appChatAvatar.getCurrentAvatarDataUrl() || '';
                }
                return '';
            }
            if (avatarRef.kind === 'local-avatar-cache') {
                const author = typeof avatarRef.author === 'string' ? avatarRef.author.trim() : '';
                const identity = window.appChatAvatarState?.getIdentity?.() || null;
                const currentName = (identity && typeof identity.name === 'string' && identity.name)
                    || (window.lanlan_config && typeof window.lanlan_config.lanlan_name === 'string' && window.lanlan_config.lanlan_name)
                    || '';
                if (author && (!currentName || author !== currentName)) {
                    return '';
                }
                if (window.appChatAvatar && typeof window.appChatAvatar.getCurrentAvatarDataUrl === 'function') {
                    return window.appChatAvatar.getCurrentAvatarDataUrl() || '';
                }
            }
        } catch (_) {}
        return '';
    }

    function hydrateMessageEntry(entry: M.MirrorEntry): M.MirrorEntry {
        if (!entry || typeof entry !== 'object') return entry;
        let cloned: M.MirrorEntry | null = null;
        if (entry.avatarRef) {
            cloned = Object.assign({}, entry);
            if (!cloned.avatarUrl) {
                const resolvedAvatar = resolveLocalAvatarFromRef(cloned.avatarRef, cloned.role);
                if (resolvedAvatar) {
                    cloned.avatarUrl = resolvedAvatar;
                }
            }
            delete cloned.avatarRef;
        }
        const target = cloned || entry;
        if (Array.isArray(target.blocks)) {
            let blocksChanged = false;
            const hasResolver = typeof window.__nekoResolveMirrorAttachment === 'function';
            const hydratedBlocks = target.blocks.map(function (block: M.MirrorBlock) {
                if (!block || typeof block !== 'object' || block.url || !block.attachmentRef) return block;
                if (hasResolver) {
                    try {
                        const resolvedUrl = window.__nekoResolveMirrorAttachment!(block.attachmentRef);
                        if (typeof resolvedUrl === 'string' && resolvedUrl.trim()) {
                            blocksChanged = true;
                            const nextBlock = Object.assign({}, block, { url: resolvedUrl.trim() });
                            delete nextBlock.attachmentRef;
                            return nextBlock;
                        }
                    } catch (_) {}
                }
                // frontend/react-neko-chat/src/message-schema.ts requires image &
                // sticker blocks to carry a non-empty url; degrade unresolved
                // inline-only attachmentRefs to a schema-valid text placeholder
                // so Zod never rejects or drops the entire mirrored message.
                if (block.type === 'image' || block.type === 'sticker') {
                    blocksChanged = true;
                    const label = (typeof block.alt === 'string' && block.alt.trim())
                        || (typeof block.label === 'string' && block.label.trim())
                        || 'Image';
                    return {
                        type: 'text',
                        text: '[' + label + ']',
                    };
                }
                return block;
            });
            if (blocksChanged) {
                cloned = cloned || Object.assign({}, entry);
                cloned.blocks = hydratedBlocks;
            }
        }
        return cloned || entry;
    }

    function hydrateMirroredData(data: M.MirrorPayload) {
        if (!data || typeof data !== 'object') return data;
        let next = data;
        if (data.message && typeof data.message === 'object') {
            const hydratedMessage = hydrateMessageEntry(data.message);
            if (hydratedMessage !== data.message) {
                next = Object.assign({}, next, { message: hydratedMessage });
            }
        }
        if (data.patch && typeof data.patch === 'object') {
            const hydratedPatch = hydrateMessageEntry(data.patch);
            if (hydratedPatch !== data.patch) {
                next = Object.assign({}, next, { patch: hydratedPatch });
            }
        }
        if (Array.isArray(data.messages)) {
            let changed = false;
            const hydratedMessages = data.messages.map(function (msg: M.MirrorEntry) {
                const hydrated = hydrateMessageEntry(msg);
                if (hydrated !== msg) changed = true;
                return hydrated;
            });
            if (changed) {
                next = Object.assign({}, next, { messages: hydratedMessages });
            }
        }
        return next;
    }

    function measureWireBytes(value: unknown) {
        try {
            const serialized = JSON.stringify(value);
            if (typeof serialized !== 'string') return Infinity;
            const bus = getCrossWindowBus();
            if (bus && typeof bus.utf8ByteLength === 'function') {
                return bus.utf8ByteLength(serialized);
            }
            if (typeof Buffer !== 'undefined' && typeof Buffer.byteLength === 'function') {
                return Buffer.byteLength(serialized, 'utf8');
            }
            if (typeof TextEncoder !== 'undefined') {
                return new TextEncoder().encode(serialized).length;
            }
            return serialized.length * 3;
        } catch (_) {
            return Infinity;
        }
    }

    function currentIdentity() {
        const name = window.lanlan_config?.lanlan_name;
        const pin = window.nekoWindowRole?.pinnedName;
        const identity = window.appChatAvatarState?.getIdentity?.();
        if (window.appState?.isSwitchingCatgirl || !name || (pin && pin !== name)
            || !identity?.uid || identity.name !== name) return null;
        return identity;
    }

    // Epochs are local to each window. Only the stable UID and current name
    // travel with a mirror. A patch without an author belongs to its append.
    function differentPageRole(name?: string) {
        const page = window.lanlan_config?.lanlan_name;
        const pin = window.nekoWindowRole?.pinnedName;
        return name && ((page && page !== name) || (pin && pin !== name));
    }

    function changedOwner(id: string, identity: M.AvatarIdentity | null) {
        const previous = visibleIds.get(id);
        return previous && (differentPageRole(previous.name)
            || (identity && (identity.uid !== previous.uid || identity.identityEpoch !== previous.identityEpoch)));
    }

    function belongsHere(data: M.MirrorPayload, identity: M.AvatarIdentity | null, fromPeer = false): identity is M.AvatarIdentity {
        if (!identity || !data || (data.character && data.character !== identity.name)) return false;
        const matches = (msg?: M.MirrorEntry) => !msg?.author || msg.role === 'user' || msg.author === identity.name;
        if (!matches(data.message) || !matches(data.patch)) return false;
        if (Array.isArray(data.messages) && !data.messages.every(matches)) return false;
        if (data.type === 'update') {
            const owner = visibleIds.get(data.messageId);
            if (!owner) return false;
            // Local callbacks belong to the exact original epoch. A peer can
            // keep updating a retained card across a rollback, but not a commit.
            if (!fromPeer) return !changedOwner(data.messageId, identity);
            return owner.uid === identity.uid && owner.name === identity.name
                && owner.identityEpoch >= committedEpoch;
        }
        if (data.type === 'append' && data.message?.id) visibleIds.set(data.message.id, identity);
        if (data.type === 'recommendation_snapshot' && Array.isArray(data.messages)) {
            for (const message of data.messages.slice(-128)) if (message?.id) visibleIds.set(message.id, identity);
        }
        while (visibleIds.size > 512) visibleIds.delete(visibleIds.keys().next().value!);
        return true;
    }

    function prepareMirror(data: M.MirrorPayload): M.MirrorPayload | null {
        if (!roleScoped) return data;
        const identity = currentIdentity();
        if (!belongsHere(data, identity)) return null;
        return { ...data, mirrorRole: { uid: identity.uid, name: identity.name, at: Date.now() } };
    }

    function getCrossWindowBus() {
        const bus = window.nekoCrossWindowBus;
        return (bus && typeof bus.publish === 'function' && typeof bus.subscribe === 'function') ? bus : null;
    }

    function isElectronCrossWindowBus(bus: M.CrossWindowBus | null) {
        return !!(bus && typeof bus.getTransportMode === 'function' && bus.getTransportMode() === 'electron-ipc');
    }

    function getElectronBridge() {
        const bridge = window.nekoElectronMusicBridge;
        return (bridge && typeof bridge.send === 'function') ? bridge : null;
    }

    function applyChatMirror(rawData: M.MirrorPayload) {
        if (!rawData || typeof rawData !== 'object') return;
        const data = hydrateMirroredData(rawData);
        if (data.target && data.target !== CHAT_MIRROR_SENDER_ID) return;
        if (roleScoped) {
            const role = data.mirrorRole;
            const identity = currentIdentity();
            if (!role || !identity || role.uid !== identity.uid || role.name !== identity.name
                || !Number.isFinite(role.at) || role.at < switchedAt || !belongsHere(data, identity, true)) return;
        } else if (data.mirrorRole) {
            return;
        }
        if (data.type === 'listening_context_request' || data.type === 'listening_context_response') {
            window.dispatchEvent(new CustomEvent('neko:listening-context', { detail: data }));
            return;
        }
        if (
            data.type === 'recommendation_request'
            || data.type === 'recommendation_snapshot'
            || data.type === 'recommendation_reset'
        ) {
            window.dispatchEvent(new CustomEvent('neko:chat-mirror', { detail: data }));
            return;
        }
        const host = window.reactChatWindowHost;
        if (!host) return;
        try {
            if (data.type === 'append' && typeof host.appendMessage === 'function' && data.message) {
                host.appendMessage(data.message);
            } else if (data.type === 'update' && typeof host.updateMessage === 'function' && data.messageId) {
                host.updateMessage(data.messageId, data.patch || {});
            } else {
                return;
            }
            window.dispatchEvent(new CustomEvent('neko:chat-mirror', { detail: data }));
        } catch (e) {
            console.warn('[Chat Mirror] 镜像 React chat 消息失败:', e);
        }
    }

    const activeBus = getCrossWindowBus();
    const useElectronBus = isElectronCrossWindowBus(activeBus);
    const useLegacyElectronBridge = !useElectronBus && !!getElectronBridge();
    const useUnifiedBus = !!(activeBus && !useLegacyElectronBridge);

    let busUnsubscribe: (() => void) | null = null;
    let chatMirrorChannel: BroadcastChannel | null = null;

    if (useUnifiedBus) {
        busUnsubscribe = activeBus.subscribe(CHAT_MIRROR_TOPIC, (envelope: M.BusEnvelope) => {
            const data = envelope && envelope.payload as M.MirrorPayload | undefined;
            if (!data || typeof data !== 'object') return;
            if (!data.sender || data.sender === CHAT_MIRROR_SENDER_ID) return;
            applyChatMirror(data);
        });
    } else if (!useLegacyElectronBridge) {
        try {
            if (typeof BroadcastChannel !== 'undefined') {
                chatMirrorChannel = new BroadcastChannel(CHAT_MIRROR_CHANNEL_NAME);
                chatMirrorChannel.onmessage = (event: MessageEvent<M.MirrorPayload>) => {
                    const data = event && event.data;
                    if (!data || typeof data !== 'object') return;
                    if (!data.sender || data.sender === CHAT_MIRROR_SENDER_ID) return;
                    applyChatMirror(data);
                };
            }
        } catch (e) {
            console.log('[Chat Mirror] chat mirror channel 不可用:', e);
        }
    }

    function onElectronBridgeEvent(e: Event & { detail?: M.MirrorBridgeEvent }) {
        if (useElectronBus) return;
        const event = e && e.detail;
        if (!event || typeof event !== 'object') return;
        if (event.type !== 'chat_mirror') return;
        const sender = event.sender;
        if (!sender || sender === CHAT_MIRROR_SENDER_ID) return;
        applyChatMirror(Object.assign({}, event.payload || {}, { sender: sender }));
    }

    if (typeof window.addEventListener === 'function') {
        if (!useElectronBus) {
            window.addEventListener(ELECTRON_BRIDGE_EVENT_NAME, onElectronBridgeEvent);
        }
        if (roleScoped) {
            window.addEventListener('chat-avatar-display-updated', ({ detail }: Event & { detail?: { reason: string; identityEpoch: number } }) => {
                if (detail?.reason === 'identity') committedEpoch = detail.identityEpoch;
            });
            window.addEventListener('neko-character-switch-settled', () => {
                switchedAt = Date.now();
            });
        }
        window.addEventListener('pagehide', (event: PageTransitionEvent) => {
            if (event && event.persisted) return;
            try {
                if (typeof busUnsubscribe === 'function') {
                    busUnsubscribe();
                    busUnsubscribe = null;
                }
            } catch (_) { /* ignore */ }
            try {
                if (chatMirrorChannel) {
                    chatMirrorChannel.close();
                    chatMirrorChannel = null;
                }
            } catch (_) { /* ignore */ }
            try {
                if (typeof window.removeEventListener === 'function') {
                    window.removeEventListener(ELECTRON_BRIDGE_EVENT_NAME, onElectronBridgeEvent);
                }
            } catch (_) { /* ignore */ }
        });
    }

    const sendMirror = (payload: M.MirrorPayload) => {
        const sanitizedPayload = sanitizeMirrorPayloadForWire(payload);
        if (useUnifiedBus) {
            const busPayload = Object.assign({ sender: CHAT_MIRROR_SENDER_ID, ts: Date.now() }, sanitizedPayload);
            try {
                const res = activeBus.publish(CHAT_MIRROR_TOPIC, busPayload, { targetScope: 'others' });
                if (res && res.ok === false) {
                    console.warn('[Chat Mirror] CrossWindowBus rejected mirror payload:', res.reason);
                }
            } catch (_) { /* ignore */ }
            return;
        }
        const bridge = getElectronBridge();
        if (bridge) {
            const bridgeEnvelope: Parameters<typeof bridge.send>[0] = {
                sender: CHAT_MIRROR_SENDER_ID,
                type: 'chat_mirror',
                payload: sanitizedPayload,
                ts: Date.now()
            };
            if (measureWireBytes(bridgeEnvelope) > MAX_WIRE_BYTES) {
                console.warn('[Chat Mirror] Legacy Electron bridge payload exceeded 512 KiB limit; dropped.');
                return;
            }
            try {
                bridge.send(bridgeEnvelope);
            } catch (_) { /* ignore */ }
            return;
        }
        if (!chatMirrorChannel) return;
        const channelMessage = Object.assign({ sender: CHAT_MIRROR_SENDER_ID, ts: Date.now() }, sanitizedPayload);
        if (measureWireBytes(channelMessage) > MAX_WIRE_BYTES) {
            console.warn('[Chat Mirror] Fallback BroadcastChannel payload exceeded 512 KiB limit; dropped.');
            return;
        }
        try {
            chatMirrorChannel.postMessage(channelMessage);
        } catch (_) { /* ignore */ }
    };

    // 对外暴露的"本地 append + 广播镜像"两合一 helper —— 供 app-proactive.js、
    // app-recommendations.js、music_ui.js 等在需要跨窗口同步 React chat 时调用。
    const broadcastChatMirror = (data: M.MirrorPayload) => {
        const payload = prepareMirror(data);
        if (payload) sendMirror(payload);
    };

    const mirrorHostAppend = (host: M.MirrorHost | null, message: M.MirrorEntry) => {
        if (!message) return;
        // The local React host is usable before the cross-window identity is ready.
        const payload = prepareMirror({ type: 'append', message });
        if (!payload && message.role !== 'user' && differentPageRole(message.author)) return;
        if (host && typeof host.appendMessage === 'function') {
            host.appendMessage(message);
        }
        if (payload) sendMirror(payload);
    };

    const mirrorHostUpdate = (host: M.MirrorHost | null, messageId: string, patch: M.MirrorEntry) => {
        if (!messageId) return;
        const payload = prepareMirror({ type: 'update', messageId, patch: patch || {} });
        if (!payload && changedOwner(messageId, currentIdentity())) return;
        if (host && typeof host.updateMessage === 'function') {
            host.updateMessage(messageId, patch || {});
        }
        if (payload) sendMirror(payload);
    };

    window.__nekoBroadcastChatMirror = broadcastChatMirror;
    window.__nekoMirrorChatAppend = mirrorHostAppend;
    window.__nekoMirrorChatUpdate = mirrorHostUpdate;
}
