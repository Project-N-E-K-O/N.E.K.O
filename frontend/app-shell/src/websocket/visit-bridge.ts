import type { Payload, WebSocketEnvironment } from './types';
import type { createConversationSettings } from './conversation-settings';

export function createVisitBridge(
    env: WebSocketEnvironment, settings: ReturnType<typeof createConversationSettings>,
) {
    const { window, S } = env;
    const { getWebSocketCharacterName } = settings;

    // ========================  串门：visit_bind 与状态码  ========================

    // §4.5 status.code 全集：每个码一条 8 语提示（static/locales 的 visit.status.<code>）。
    // 键必须是线上原样的大写常量（tests/unit/test_visit_chat_static.py 钉住与设计稿集合相等）。
    var VISIT_STATUS_TOAST_KEYS: Record<string, string> = {
        VISIT_E_UNAUTHORIZED: 'visit.status.VISIT_E_UNAUTHORIZED',
        VISIT_VOICE_UNAVAILABLE: 'visit.status.VISIT_VOICE_UNAVAILABLE',
        VISIT_INPUT_REFUSED_AWAY: 'visit.status.VISIT_INPUT_REFUSED_AWAY',
        VISIT_INPUT_REFUSED_WRAPUP: 'visit.wrapUp.toastRefused',
        VISIT_INPUT_REFUSED_NOT_READY: 'visit.status.VISIT_INPUT_REFUSED_NOT_READY',
        VISIT_INPUT_REFUSED_RATE: 'visit.status.VISIT_INPUT_REFUSED_RATE',
        VISIT_INPUT_REFUSED_SOURCE: 'visit.status.VISIT_INPUT_REFUSED_SOURCE',
        VISIT_E_BUSY: 'visit.status.VISIT_E_BUSY',
        VISIT_RECALL_ALREADY: 'visit.wrapUp.recallAlready',
        VISIT_TTS_FALLBACK: 'visit.stream.ttsFallback',
        VISIT_UNSUPPORTED_ON_THIS_MACHINE: 'visit.status.VISIT_UNSUPPORTED_ON_THIS_MACHINE',
        VISIT_LOGIN_REQUIRED: 'visit.status.VISIT_LOGIN_REQUIRED',
        VISIT_BANNED: 'visit.status.VISIT_BANNED',
        VISIT_QUOTA_EXCEEDED: 'visit.status.VISIT_QUOTA_EXCEEDED',
        VISIT_CONCURRENCY_LIMIT: 'visit.status.VISIT_CONCURRENCY_LIMIT',
        VISIT_TIER_NOT_ENTITLED: 'visit.status.VISIT_TIER_NOT_ENTITLED',
        VISIT_FORGET_IN_PROGRESS: 'visit.status.VISIT_FORGET_IN_PROGRESS',
        VISIT_UPLOAD_BACKLOG: 'visit.status.VISIT_UPLOAD_BACKLOG',
        VISIT_CROSS_REGION_UNSUPPORTED: 'visit.status.VISIT_CROSS_REGION_UNSUPPORTED',
        VISIT_INVITE_INVALID: 'visit.status.VISIT_INVITE_INVALID',
        VISIT_SERVERS_UNREACHABLE: 'visit.status.VISIT_SERVERS_UNREACHABLE',
        VISIT_PROTO_MISMATCH: 'visit.status.VISIT_PROTO_MISMATCH',
        VISIT_PEER_IDENTITY_REJECTED: 'visit.status.VISIT_PEER_IDENTITY_REJECTED',
        VISIT_PEER_LOST: 'visit.status.VISIT_PEER_LOST',
        VISIT_RELAY_LOST: 'visit.status.VISIT_RELAY_LOST',
        VISIT_KICKED: 'visit.status.VISIT_KICKED',
        VISIT_INTERRUPTED_LAST_TIME: 'visit.status.VISIT_INTERRUPTED_LAST_TIME',
        VISIT_MEMORY_RETRY_LATER: 'visit.status.VISIT_MEMORY_RETRY_LATER'
    };

    function _dispatchVisitBound(detail: Payload) {
        try {
            window.dispatchEvent(new CustomEvent('neko-visit-bound', { detail: detail }));
        } catch (_) { /* noop */ }
    }

    // CSRF token 与本机 HTTP 变更端点同一个：nekoLocalMutationSecurity 只对外给 getMutationHeaders / refreshToken
    async function _visitCsrfToken(refresh: boolean) {
        var security = window.nekoLocalMutationSecurity;
        if (security) {
            try {
                if (refresh && typeof security.refreshToken === 'function') await security.refreshToken();
                if (typeof security.getMutationHeaders === 'function') {
                    var headers = await security.getMutationHeaders();
                    var token = headers && headers['X-CSRF-Token'];
                    if (typeof token === 'string' && token) return token;
                }
            } catch (_) { /* fall through to direct same-origin refresh */ }
        }
        // index.html 里主 WebSocket 可能比公共安全 helper 更早连上；后端重启后
        // helper 也可能仍握着旧 token。直接同源读取一次，避免 display bind
        // 永久未授权，后续 pending 帧无法驱动 Pet 窗创建传输 iframe。
        try {
            var response = await fetch('/api/config/page_config', { cache: 'no-store' });
            if (!response.ok) return '';
            var data = await response.json();
            return data && typeof data.autostart_csrf_token === 'string'
                ? data.autostart_csrf_token : '';
        } catch (_) {
            return '';
        }
    }

    /**
     * display socket 每次连上后第一件事：{action:'visit_bind', csrf_token}（token 与本机 HTTP 变更端点
     * 同一个，§4.5；index.html 与 chat.html 都发）。发出之后交给 visit-chat.js 读一次 state，
     * 再派发 neko-visit-bound（pacer 据此决定回报给哪条连接、这一场是否在进行）。
     */
    async function _sendVisitBind(socket: WebSocket, forceRefresh?: boolean) {
        var token = '';
        // 首次取不到（page_config 一时没回来）：刷新后再试，最多 3 次、间隔递增；连接已换就作罢
        for (var attempt = 0; attempt < 3 && !token; attempt++) {
            if (attempt > 0) await new Promise(function (resolve) { setTimeout(resolve, 1000 * attempt); });
            if (S.socket !== socket || socket.readyState !== WebSocket.OPEN) return;
            token = await _visitCsrfToken(forceRefresh === true || attempt > 0);
        }
        if (!token || S.socket !== socket || socket.readyState !== WebSocket.OPEN) return;
        var desktopRuntime = window.nekoDesktopRuntime;
        var desktopRunId = desktopRuntime && typeof desktopRuntime.id === 'string'
            && desktopRuntime.id.length > 0 && desktopRuntime.id.length <= 128
            ? desktopRuntime.id : '';
        try {
            socket.send(JSON.stringify({ action: 'visit_bind', csrf_token: token,
                desktop_run_id: desktopRunId || undefined }));
        } catch (_) {
            return;
        }
        if (window.nekoVisitChat && typeof window.nekoVisitChat.afterBind === 'function') {
            window.nekoVisitChat.afterBind(socket, getWebSocketCharacterName());
        } else {
            _dispatchVisitBound({ socket: socket });
        }
    }

    // bind 被拒（不带 request_id 的未授权）：后端重启换了 CSRF token 而页面还开着时，缓存的旧 token 会被拒。
    // 每条连接刷新一次 token 再重发一次 bind；仍被拒（非本机访问等）就不再试
    var _visitBindRefreshed = typeof WeakSet === 'function' ? new WeakSet() : null;

    function _retryVisitBindAfterRefusal(socket: WebSocket) {
        if (!socket || !_visitBindRefreshed || _visitBindRefreshed.has(socket)) return;
        _visitBindRefreshed.add(socket);
        void _sendVisitBind(socket, true);
    }

    function _showVisitStatus(code: string, details: Payload, socket: WebSocket) {
        if (code === 'VISIT_E_UNAUTHORIZED' && details && details.reason === 'bind_refused') {
            // 只认 bind 自己被拒：未 bind 连接上的屏幕帧 / 播放进度被拒不占这条连接唯一一次重试
            _retryVisitBindAfterRefusal(socket || S.socket);
        }
        var verdict = true;
        if (window.nekoVisitChat && typeof window.nekoVisitChat.handleStatus === 'function') {
            try { verdict = window.nekoVisitChat.handleStatus(code, details); } catch (_) { verdict = true; }
        }
        if (verdict === false || typeof window.showStatusToast !== 'function') return;
        var key = VISIT_STATUS_TOAST_KEYS[code];
        var text = typeof verdict === 'string' && verdict ? verdict : (window.t ? window.t(key) : '');
        if (!text || text === key) text = code;
        window.showStatusToast(text, 5000);
    }

    // 多窗口的 chat 跟随窗只渲染台词与芯片，不建访客 iframe（Pet 窗也带多窗口标记，必须看路径）
    function _isVisitChatFollowerWindow() {
        return window.__NEKO_MULTI_WINDOW__ === true
            && /^\/chat(?:_full)?(?:\/|$)/.test(window.location.pathname || '');
    }

    return {
        _sendVisitBind, _isVisitChatFollowerWindow, VISIT_STATUS_TOAST_KEYS, _showVisitStatus,
    };
}
