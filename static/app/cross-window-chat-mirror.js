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

    function getElectronBridge() {
        const bridge = window.nekoElectronMusicBridge;
        return (bridge && typeof bridge.send === 'function') ? bridge : null;
    }

    function applyChatMirror(data) {
        if (!data || typeof data !== 'object') return;
        if (data.target && data.target !== CHAT_MIRROR_SENDER_ID) return;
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

    const broadcastChatMirror = (payload) => {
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
    const mirrorHostAppend = (host, message) => {
        if (!message) return;
        if (host && typeof host.appendMessage === 'function') {
            host.appendMessage(message);
        }
        broadcastChatMirror({ type: 'append', message: message });
    };

    const mirrorHostUpdate = (host, messageId, patch) => {
        if (!messageId) return;
        if (host && typeof host.updateMessage === 'function') {
            host.updateMessage(messageId, patch || {});
        }
        broadcastChatMirror({ type: 'update', messageId: messageId, patch: patch || {} });
    };

    window.__nekoBroadcastChatMirror = broadcastChatMirror;
    window.__nekoMirrorChatAppend = mirrorHostAppend;
    window.__nekoMirrorChatUpdate = mirrorHostUpdate;
})();
