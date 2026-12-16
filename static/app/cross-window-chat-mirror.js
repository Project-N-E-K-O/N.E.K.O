/**
 * Cross-window React chat mirror bus.
 *
 * Mirrors reactChatWindowHost append/update calls, recommendation snapshots,
 * and listening-context probes across windows:
 *   - Electron: relays via window.nekoElectronMusicBridge (`chat_mirror` events
 *     on `neko:electron-music-bridge`) so isolated partitions such as
 *     `persist:neko-full-chat` stay in sync.
 *   - Web: falls back to BroadcastChannel('neko_chat_ui_mirror').
 *
 * Public globals preserved for all callers (app-proactive.js,
 * app-recommendations.js, avatar-listening-context.js, music_ui.js):
 *   - window.__nekoBroadcastChatMirror(payload)
 *   - window.__nekoMirrorChatAppend(host, message)
 *   - window.__nekoMirrorChatUpdate(host, messageId, patch)
 */
(function () {
    'use strict';

    if (window.__nekoCrossWindowChatMirrorInstalled) {
        return;
    }
    window.__nekoCrossWindowChatMirrorInstalled = true;

    const CHAT_MIRROR_CHANNEL_NAME = 'neko_chat_ui_mirror';
    const ELECTRON_BRIDGE_EVENT_NAME = 'neko:electron-music-bridge';
    const CHAT_MIRROR_SENDER_ID = (Date.now().toString(36) + Math.random().toString(36).slice(2, 10));

    // Resolve at event time. This script runs before page configuration and
    // avatar identity arrive, and both can change without a page reload.
    const roleScoped = window.document?.documentElement?.getAttribute?.('data-neko-role-runtime') === '1';
    const visibleIds = new Map();
    let switchedAt = 0;
    let committedEpoch = 0;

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
    function differentPageRole(name) {
        const page = window.lanlan_config?.lanlan_name;
        const pin = window.nekoWindowRole?.pinnedName;
        return name && ((page && page !== name) || (pin && pin !== name));
    }

    function changedOwner(id, identity) {
        const previous = visibleIds.get(id);
        return previous && (differentPageRole(previous.name)
            || (identity && (identity.uid !== previous.uid || identity.identityEpoch !== previous.identityEpoch)));
    }

    function belongsHere(data, identity, fromPeer = false) {
        if (!identity || !data || (data.character && data.character !== identity.name)) return false;
        const matches = msg => !msg?.author || msg.role === 'user' || msg.author === identity.name;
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
        while (visibleIds.size > 512) visibleIds.delete(visibleIds.keys().next().value);
        return true;
    }

    function prepareMirror(data) {
        if (!roleScoped) return data;
        const identity = currentIdentity();
        if (!belongsHere(data, identity)) return null;
        return { ...data, mirrorRole: { uid: identity.uid, name: identity.name, at: Date.now() } };
    }

    function getElectronBridge() {
        const bridge = window.nekoElectronMusicBridge;
        return (bridge && typeof bridge.send === 'function') ? bridge : null;
    }

    function applyChatMirror(data) {
        if (!data || typeof data !== 'object') return;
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

    let chatMirrorChannel = null;
    try {
        // 有 Electron IPC 桥时走主进程中继（覆盖跨 partition 窗口），不再打开冗余 BroadcastChannel。
        if (typeof BroadcastChannel !== 'undefined' && !getElectronBridge()) {
            chatMirrorChannel = new BroadcastChannel(CHAT_MIRROR_CHANNEL_NAME);
            chatMirrorChannel.onmessage = (event) => {
                const data = event && event.data;
                if (!data || typeof data !== 'object') return;
                if (!data.sender || data.sender === CHAT_MIRROR_SENDER_ID) return;
                applyChatMirror(data);
            };
        }
    } catch (e) {
        console.log('[Chat Mirror] chat mirror channel 不可用:', e);
    }

    function onElectronBridgeEvent(e) {
        const event = e && e.detail;
        if (!event || typeof event !== 'object') return;
        if (event.type !== 'chat_mirror') return;
        const sender = event.sender;
        if (!sender || sender === CHAT_MIRROR_SENDER_ID) return;
        applyChatMirror(Object.assign({}, event.payload || {}, { sender: sender }));
    }

    if (typeof window.addEventListener === 'function') {
        window.addEventListener(ELECTRON_BRIDGE_EVENT_NAME, onElectronBridgeEvent);
        if (roleScoped) {
            window.addEventListener('chat-avatar-display-updated', ({ detail }) => {
                if (detail?.reason === 'identity') committedEpoch = detail.identityEpoch;
            });
            window.addEventListener('neko-character-switch-settled', () => {
                switchedAt = Date.now();
            });
        }
        window.addEventListener('pagehide', (event) => {
            if (event && event.persisted) return;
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

    const sendMirror = (payload) => {
        const bridge = getElectronBridge();
        if (bridge) {
            try {
                bridge.send({
                    sender: CHAT_MIRROR_SENDER_ID,
                    type: 'chat_mirror',
                    payload: payload || {},
                    ts: Date.now()
                });
            } catch (_) { /* ignore */ }
            return;
        }
        if (!chatMirrorChannel) return;
        try {
            chatMirrorChannel.postMessage(
                Object.assign({ sender: CHAT_MIRROR_SENDER_ID, ts: Date.now() }, payload)
            );
        } catch (_) { /* ignore */ }
    };

    // 对外暴露的"本地 append + 广播镜像"两合一 helper —— 供 app-proactive.js、
    // app-recommendations.js、music_ui.js 等在需要跨窗口同步 React chat 时调用。
    const broadcastChatMirror = (data) => {
        const payload = prepareMirror(data);
        if (payload) sendMirror(payload);
    };

    const mirrorHostAppend = (host, message) => {
        if (!message) return;
        // The local React host is usable before the cross-window identity is ready.
        const payload = prepareMirror({ type: 'append', message });
        if (!payload && message.role !== 'user' && differentPageRole(message.author)) return;
        if (host && typeof host.appendMessage === 'function') {
            host.appendMessage(message);
        }
        if (payload) sendMirror(payload);
    };

    const mirrorHostUpdate = (host, messageId, patch) => {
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
})();
