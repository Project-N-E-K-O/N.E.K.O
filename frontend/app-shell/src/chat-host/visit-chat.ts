/**
 * visit-chat.ts — 串门的聊天面（docs/design/visit-infrastructure.md §5 PR-12 / PR-14 前端监听；
 * §4.5 display socket、§4.6 本机 HTTP、§3.6.6 纯文本台词）。
 *
 * index.html 与 chat.html 都在宿主 API 前初始化。Electron 多窗口时 Pet 窗也是 index.html 且带
 * __NEKO_MULTI_WINDOW__：那里不画任何串门界面（聊天窗才是用户看的那一页），只有 chat 跟随窗
 * （路径 /chat、/chat_full）或单窗口的 index.html 画。
 *
 * 管的事：
 * - 串门状态（visit_state_change / visit_invite）→ compact 输入框上方的串门工具条
 *   （React 的 visitBar 属性）、输入框禁用与占位文字；空闲时不显示旧发起入口，好友邀请到达时
 *   只显示「拒绝 / 接受」，串门建立后再显示当前阶段可用的交互；
 * - 亲人打字：按阶段先拦（邀请等待 / 接待确认 / 收尾 / guest 侧不发、文字留在输入框），
 *   发出去的句子先出一个本地气泡，后端拒绝（status 带回 request_id）时标「未送达」，文字只在
 *   输入框自提交后没再编辑时恢复；收件人开关决定 source（对方猫娘 / 自家猫娘）；
 * - 台词拼接：Map<line_id, {clauses[], ...}>，visit_line_delta 按 i 落位、缺片留「…」不补洞，
 *   visit_line{final} 全文覆盖，visit_line_abort 立即截断，20 s 没有新片又没有 final 就本地截断；
 *   台词块一律 {type:'text', text, plain_text:true}（不走 Markdown、不加载远程图片）；
 * - 确认框：出门前先调邀请预览（只读、不消耗邀请码），确认框只显示对端显示名 + 6 位短码 +
 *   跨区提示，不出现任何技术数字；host 的接待确认（60 s）；
 * - 结束后该场系统消息的折叠区：查看详情（云端用量与双方转录，逐页翻）、导出转录、举报；
 * - 「回家汇报」芯片（PR-14 前端）：react-chat-window:action 的 visit_debrief_choice →
 *   POST /api/visit/debrief/choice，按响应与 visit_debrief 状态帧置灰按钮、追加状态；块渲染后
 *   回 visit_debrief_chip_ack。
 *
 * 不碰 WebSocket 本身（帧由 app-websocket.js 转进来、发帧走 appState.socket），不用 rAF。
 * 写进页面的文字一律 textContent，不拼 HTML。
 */
import { getChatHostContext, requireBinding, requireHostFields } from './context';
import { createVisitInvitations } from './visit-chat-invitations';
import { createVisitMessages } from './visit-chat-messages';

import type {
    AudioSubmission, BoundDetail, CatIntent, CatPointer, CatPose, CatWorld, ChatAction, ChatBlocksFrame,
    ChatHost, ChatMessage, ConfirmOptions, DebriefAck, EndedFrame, VisitChatContext, VisitError,
    VisitFrame, VisitLineFrame, VisitMode, VisitResponse, VisitSide, VisitSnapshot, VisitStateFrame,
    VisitStatusDetails, VisitTyping, VisitWindow, PendingInvitation, Recipient,
} from './visit-chat-types';
export type { VisitResponse } from './visit-chat-types';

type CatActionResult = false | { ok: true; seq: number | null };
type CatUpdateResult = false | { ok: true };
type StaleCursor<Key extends string> = { ok: false; stale: true } & Record<Key, number | null>;
type CatPoseResult = CatUpdateResult | StaleCursor<'current_motion_id'>;
type CatIntentResult = CatUpdateResult | StaleCursor<'current_intent_id'> | { ok: false; status: number };
type CatWorldResult = CatUpdateResult | StaleCursor<'current_world_seq'>;

type VisitMessages = ReturnType<typeof createVisitMessages>;
type VisitInvitations = ReturnType<typeof createVisitInvitations>;
type VisitChatApi = Pick<VisitInvitations,
    'joinWithCode' | 'joinDirect' | 'presentDirectInvitation' | 'pollDirectInvitations'
    | 'createInviteCode' | 'createDirectInvitation'> & {
    handleFrame(frame: VisitFrame): void;
    handleStatus(code: string, details: VisitStatusDetails): boolean | string;
    handleChatBlocks(response: ChatBlocksFrame): boolean;
    applyState(snapshot: VisitSnapshot, stale?: boolean): void;
    afterBind(socket: WebSocket, catgirl: string): Promise<void>;
    isActive(): boolean;
    getState(): {
        visitId: string; active: boolean; phase: string; ready: boolean;
        side: VisitSide | ''; inviteExpiresAt: number; targetUserId: string;
    };
    cancelDirectInvitation(id: string): Promise<boolean>;
    requestCatAction(id: string, kind: string): Promise<CatActionResult>;
    requestCatPose(id: string, phase: string, pose: CatPose): Promise<CatPoseResult>;
    requestCatWorldIntent(payload: CatIntent): Promise<CatIntentResult>;
    requestCatWorldPointer(payload: CatPointer): Promise<CatUpdateResult>;
    requestCatWorldState(payload: CatWorld): Promise<CatWorldResult>;
    endCatVisitForModelReturn(id: string): Promise<boolean | 'unknown'>;
    confirmCatVisitEnded(id: string): Promise<boolean>;
    submitAudioTranscript: VisitChatContext['submitVisitAudioTranscript'];
    _test: Pick<VisitMessages, 'assembleClauses' | 'buildTranscriptText' | 'relayCleanIsEmpty'
        | 'openDetails' | 'exportTranscript' | 'onDebriefAction'>
        & Pick<VisitInvitations, 'normalizeInviteCode' | 'joinWithCode' | 'joinDirect'
            | 'presentDirectInvitation' | 'pollDirectInvitations' | 'onDirectInviteAction' | 'startInvite'>
        & {
            cancelDirectInvitation(id: string): Promise<boolean>;
            state(): {
                visit: ReturnType<typeof blankVisit>;
                pending: VisitMessages['pendingLocal'];
                lines: VisitMessages['lines'];
            };
            dialogs(): VisitDialog[];
        };
};

declare const window: VisitWindow & {
    nekoVisitChat?: VisitChatApi;
    nekoVisitCatWorldApi?: {
        sendIntent: VisitChatApi['requestCatWorldIntent'];
        sendPointer: VisitChatApi['requestCatWorldPointer'];
        sendState: VisitChatApi['requestCatWorldState'];
    };
};
export type DialogLine = string | { text: string; tone?: string };
export interface DialogButton {
    id: string;
    label: string;
    variant?: string;
    disabled?: boolean;
    onClick?: (dialog: VisitDialog) => void;
}
export interface VisitDialog {
    root: HTMLElement;
    result: Promise<string | null>;
    closed: boolean;
    close(value?: string | null): void;
    setLines(lines: DialogLine[]): void;
    setButtons(buttons: DialogButton[]): void;
}
interface DialogSpec {
    title?: string;
    ariaLabel?: string;
    body?: HTMLElement;
    lines?: DialogLine[];
    buttons?: DialogButton[];
    dismissible?: boolean;
}

function blankVisit() {
    return {
        visitId: null as string | null, side: null as VisitSide | null, phase: null as string | null,
        visitMode: 'model' as VisitMode,
        peerName: '', peerShortId: '', peerHumanLabel: '',
        inviteCode: '', inviteExpiresAt: 0, targetUserId: '', crossRegion: false,
        peerHidden: false, reconnecting: false, cancelRequested: false, endingSoonAt: 0,
        recipient: 'guest_cat' as Recipient, ownName: '',
        // 这一场真的开始过（见过 active / wrap_up）：结束时才留查看详情 / 导出 / 举报
        everStarted: false
    };
}

// Session fields are read at delivery time. Character switches and a late
// state snapshot can both replace the current visit while an await is pending.
interface VisitSession {
    readonly visit: ReturnType<typeof blankVisit>;
    readonly stateFrameSeq: number;
    releaseEnabled: boolean;
    visitStateKnown: boolean;
    pendingDirectInvitation: PendingInvitation | null;
    previewedPeer: { visitId: string; name: string; shortCode: string; crossRegion: boolean } | null;
    lastEnded: { visitId: string; side?: string | null } | null;
    peerAvatarUrl: string;
    typing: VisitTyping | null;
}

export interface VisitPorts {
    session: VisitSession;
    window: VisitWindow;
    WAITING_PHASES: Array<string | null>;
    VISIT_ID_RE: RegExp;
    endedVisitIds: string[];
    now(): number;
    getHost(): ChatHost | null;
    render(): void;
    currentCatgirl(): string;
    isUiWindow(): boolean;
    toast(message: string, duration?: number): void;
    t(key: string, fallback?: string, params?: Record<string, unknown>): string;
    api<T extends object = VisitError>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<VisitResponse<T>>;
    bodyCode(result: VisitResponse): string;
    openDialog(spec: DialogSpec): VisitDialog;
}

export function initVisitChat(): void {
    window.reactChatWindowHost = window.reactChatWindowHost || {};
    // The shared context is populated in stages. This domain installs its
    // composer callbacks before exposing the public API to other windows.
    const I = getChatHostContext(window);

    var RECONNECT_POLL_MS = 5000;
    var VISIT_ID_RE = /^[A-Za-z0-9_-]{22}$/;
    var DEBRIEF_ACTION = 'visit_debrief_choice';
    var ENDED_ACTION = 'visit_ended_more';
    var DETAILS_ACTION = 'visit_details';
    var EXPORT_ACTION = 'visit_export';
    var REPORT_ACTION = 'visit_report';
    var DIRECT_INVITE_ACTION = 'visit_direct_invite_decision'; // legacy persisted bubbles only
    // 进行中的阶段（不含 ending：后端已交还输入，亲人恢复普通聊天）
    const WAITING_PHASES: Array<string | null> = ['pending', 'invite_ready', 'joining', 'awaiting_accept'];
    var OWNED_PHASES = WAITING_PHASES.concat(['active', 'wrap_up']);
    const START_FAILURE_CODES: Record<string, string> = {
        quota_exceeded: 'VISIT_QUOTA_EXCEEDED',
        login_required: 'VISIT_LOGIN_REQUIRED',
        banned: 'VISIT_BANNED',
        concurrency_limit: 'VISIT_CONCURRENCY_LIMIT',
        tier_not_entitled: 'VISIT_TIER_NOT_ENTITLED',
        cross_region_unsupported: 'VISIT_CROSS_REGION_UNSUPPORTED',
        servers_unreachable: 'VISIT_SERVERS_UNREACHABLE',
        unsupported: 'VISIT_UNSUPPORTED_ON_THIS_MACHINE',
        invite_invalid: 'VISIT_INVITE_INVALID',
        invite_expired: 'VISIT_INVITE_INVALID',
        busy: 'VISIT_E_BUSY',
        peer_lost: 'VISIT_PEER_LOST',
        proto_mismatch: 'VISIT_PROTO_MISMATCH',
        peer_identity_rejected: 'VISIT_PEER_IDENTITY_REJECTED',
        peer_blocked: 'VISIT_PEER_IDENTITY_REJECTED',
        relay_lost: 'VISIT_RELAY_LOST',
        local_page_lost: 'VISIT_RELAY_LOST',
        kicked: 'VISIT_KICKED'
    };
    // Retain terminal setup errors across ended resetting the visible visit,
    // including when WebSocket failure arrives before POST /rooms returns.
    var startFailures = new Map<string, { code: string; details: VisitStatusDetails }>();

    // ── 小工具 ──────────────────────────────────────────────────────

    function acquireForceInteractiveLease() {
        if (typeof window.__nekoAcquireForceInteractiveLease !== 'function') {
            window.__nekoAcquireForceInteractiveLease = function () {
                var state = window.__nekoForceInteractiveLeaseState;
                if (!state || typeof state.count !== 'number') {
                    state = { count: 0, restore: false };
                    window.__nekoForceInteractiveLeaseState = state;
                }
                if (state.count === 0) {
                    state.restore = window.__nekoForceInteractive === true;
                    try { window.__nekoForceInteractive = true; } catch (_) { /* 普通浏览器无需处理 */ }
                }
                state.count += 1;
                var released = false;
                return function () {
                    if (released) return;
                    released = true;
                    state!.count = Math.max(0, state!.count - 1);
                    if (state!.count === 0) {
                        try { window.__nekoForceInteractive = state!.restore; } catch (_) { /* noop */ }
                    }
                };
            };
        }
        return window.__nekoAcquireForceInteractiveLease();
    }

    function t(key: string, fallback?: string, params?: Record<string, unknown>): string {
        var text = '';
        if (typeof window.t === 'function') {
            try { text = (window.t as (key: string, params: Record<string, unknown>) => string)(key, params || {}); } catch (_) { text = ''; }
        }
        if (typeof text !== 'string' || !text || text === key) text = fallback || key;
        if (params) {
            Object.keys(params).forEach(function (name) {
                text = text.split('{{' + name + '}}').join(String(params[name]));
            });
        }
        return text;
    }

    function now() {
        return Date.now();
    }

    function currentCatgirl() {
        var cfg = window.lanlan_config;
        return cfg && typeof cfg.lanlan_name === 'string' ? cfg.lanlan_name : '';
    }

    function isChatFollowerPath() {
        var pathname = (window.location && window.location.pathname) || '';
        return /^\/chat(?:_full)?(?:\/|$)/.test(pathname);
    }

    // 画串门界面的页：单窗口 index.html，或多窗口的 chat 跟随窗（Pet 窗也带多窗口标记，必须看路径）
    function isUiWindow() {
        return window.__NEKO_MULTI_WINDOW__ !== true || isChatFollowerPath();
    }

    function getHost() {
        return window.reactChatWindowHost || null;
    }

    function toast(message: string, duration?: number) {
        if (!message) return;
        if (typeof window.showStatusToast === 'function') window.showStatusToast(message, duration || 4000);
    }

    var compactGeometryRefreshTimer: ReturnType<typeof setTimeout> | 0 = 0;
    var catModelReturnProbe = { visitId: '', catgirl: '' };

    function render() {
        if (typeof I.renderWindow === 'function') I.renderWindow();
        // visitBar is rendered by React into the compact choice portal. Its
        // visual state can change without resizing the base composer, so the
        // transparent Electron window may otherwise keep the previous native
        // mouse island and let these visible buttons click through to the app
        // behind it. Refresh once now and once after React commits the portal.
        refreshCompactGeometry();
    }

    function sendSocketFrame(frame: DebriefAck) {
        var S = window.appState;
        var socket = S && S.socket;
        if (!socket || socket.readyState !== 1) return false;
        try {
            socket.send(JSON.stringify(frame));
            return true;
        } catch (_) {
            return false;
        }
    }

    function userSwitchOn() {
        var value = typeof window.visitEnabled !== 'undefined'
            ? window.visitEnabled
            : (window.appState && window.appState.visitEnabled);
        return value === true;
    }

    // ── 本机 HTTP（回环 + CSRF；读端点同样带 token）─────────────────────

    var fallbackCsrfToken = '';

    async function fallbackMutationHeaders(forceRefresh: boolean): Promise<Record<string, string>> {
        if (fallbackCsrfToken && forceRefresh !== true) {
            return { 'X-CSRF-Token': fallbackCsrfToken };
        }
        try {
            var response = await fetch('/api/config/page_config', { cache: 'no-store' });
            if (!response.ok) return {};
            var data: { autostart_csrf_token?: unknown } | null = await response.json();
            var token = data && data.autostart_csrf_token;
            if (typeof token !== 'string' || !token) return {};
            fallbackCsrfToken = token;
            return { 'X-CSRF-Token': token };
        } catch (_) {
            return {};
        }
    }

    async function mutationHeaders(forceRefresh: boolean): Promise<Record<string, string>> {
        var security = window.nekoLocalMutationSecurity;
        if (security && typeof security.getMutationHeaders === 'function') {
            try {
                if (forceRefresh === true && typeof security.refreshToken === 'function') {
                    await security.refreshToken();
                }
                var headers = await security.getMutationHeaders();
                if (headers && typeof headers['X-CSRF-Token'] === 'string'
                        && headers['X-CSRF-Token']) return headers;
            } catch (_) { /* 拿不到：后端 403，按失败处理 */ }
        }
        // 独立聊天窗、后端刚重启或脚本加载顺序变化时，公共 helper 可能暂时
        // 还没建立。串门不能因此静默等到邀请码超时，直接从同源 page_config
        // 补取一次当前进程的 token。
        return fallbackMutationHeaders(forceRefresh === true);
    }

    async function isStaleCsrf(response: Response) {
        if (!response || response.status !== 403) return false;
        try {
            var body: { error_code?: unknown } | null = await response.clone().json();
            return !!(body && body.error_code === 'csrf_validation_failed');
        } catch (_) {
            return false;
        }
    }

    async function api<T extends object = VisitError>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<VisitResponse<T>> {
        var send = async function () {
            var headers = Object.assign({}, await mutationHeaders(false));
            var init: RequestInit = { method: method, cache: 'no-store', headers: headers, signal: signal };
            if (body !== undefined) {
                headers['Content-Type'] = 'application/json';
                init.body = JSON.stringify(body);
            }
            return fetch(path, init);
        };
        var response: Response;
        try {
            response = await send();
            if (await isStaleCsrf(response)) {
                // 后端重启会换 token；无论公共 helper 是否已加载，都强制刷新，
                // 然后只重放一次原请求。
                var refreshed = await mutationHeaders(true);
                var retryHeaders = Object.assign({}, refreshed);
                var retryInit: RequestInit = { method: method, cache: 'no-store', headers: retryHeaders, signal: signal };
                if (body !== undefined) {
                    retryHeaders['Content-Type'] = 'application/json';
                    retryInit.body = JSON.stringify(body);
                }
                response = await fetch(path, retryInit);
            }
        } catch (_) {
            return { status: 0, body: null };
        }
        // HTTP status and per-field checks remain authoritative. A failed
        // request can return an error body or no JSON at all.
        var parsed: VisitResponse<T>['body'] = null;
        try { parsed = await response.json(); } catch (_) { parsed = null; }
        return { status: response.status, body: parsed };
    }

    function bodyCode(result: VisitResponse) {
        var body = result && result.body;
        if (!body || typeof body !== 'object') return '';
        return String(body.code || body.error || body.reason || '');
    }

    // ── 对话框（宿主 DOM；Electron 透明窗里要登记成命中区）─────────────

    const openDialogs: VisitDialog[] = [];

    function makeButton(label: string, variant: string | undefined, onClick: () => void) {
        var btn = document.createElement('button');
        btn.type = 'button';
        // 没写种类的是取消、关闭、婉拒：幽灵钮
        btn.className = 'visit-dialog-btn nk-btn nk-btn--' + (variant || 'ghost');
        var labelNode = document.createElement('span');
        labelNode.textContent = label;
        btn.appendChild(labelNode);
        btn.addEventListener('click', function (event) {
            event.stopPropagation();
            onClick();
        });
        return btn;
    }

    /**
     * spec: {title, lines:[string|{text, tone}], body?:Node, buttons:[{id,label,variant}], dismissible}
     * → {root, close(result), setLines(lines), setButtons(buttons), result: Promise}
     */
    // Electron compact 窗口的命中区按 DOM 收集：裸 DOM 对话框开 / 关后要通知它重算，否则新按钮点不到、关掉后留一块透明命中区
    function refreshCompactGeometry() {
        function dispatch() {
            try {
                window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
            } catch (_) { /* 非 compact 窗口没有几何桥 */ }
        }
        dispatch();
        if (compactGeometryRefreshTimer) return;
        compactGeometryRefreshTimer = setTimeout(function () {
            compactGeometryRefreshTimer = 0;
            dispatch();
        }, 0);
    }

    function openDialog(spec: DialogSpec): VisitDialog {
        var returnFocus = document.activeElement as HTMLElement | null;
        var overlay = document.createElement('div');
        overlay.className = 'visit-dialog-overlay';
        var dialog = document.createElement('div');
        dialog.className = 'visit-dialog nk-popup nk-glass--sky nk-surface-enter';
        // 进场动画里卡片有一小段位移，停稳以后再量一次命中区
        dialog.addEventListener('animationend', function (event) {
            if (event.target === dialog && !handle.closed) refreshCompactGeometry();
        });
        dialog.setAttribute('role', 'dialog');
        dialog.setAttribute('aria-modal', 'true');
        // 宿主页弹窗在 React 根之外：登记成 Electron 透明窗的原生命中岛（与小剧场弹窗同一套）
        dialog.setAttribute('data-compact-geometry-owner', 'surface');
        dialog.setAttribute('data-compact-geometry-item', 'visitDialog');
        var titleText = spec.title || '';
        if (titleText) {
            var head = document.createElement('div');
            head.className = 'nk-popup__head';
            var star = document.createElement('i');
            star.className = 'nk-star nk-star--mark';
            star.setAttribute('aria-hidden', 'true');
            head.appendChild(star);
            var title = document.createElement('div');
            title.className = 'visit-dialog-title nk-popup__title';
            title.textContent = titleText;
            head.appendChild(title);
            dialog.appendChild(head);
        }
        dialog.setAttribute('aria-label', spec.ariaLabel || titleText || '');
        var linesBox = document.createElement('div');
        linesBox.className = 'visit-dialog-lines';
        // 要说的话和表单放在同一张卡片里，太长时只有卡片里滚动
        var content = document.createElement('div');
        content.className = 'visit-dialog-content nk-card nk-popup__body';
        content.appendChild(linesBox);
        if (spec.body) content.appendChild(spec.body);
        dialog.appendChild(content);
        var actions = document.createElement('div');
        actions.className = 'visit-dialog-actions nk-popup__foot';
        dialog.appendChild(actions);
        overlay.appendChild(dialog);

        let settle: (value: string | null) => void;
        const handle: VisitDialog = {
            root: dialog,
            closed: false,
            result: new Promise(function (resolve) { settle = resolve; }),
            close: function (value) {
                if (handle.closed) return;
                handle.closed = true;
                if (typeof document.removeEventListener === 'function') document.removeEventListener('keydown', onKeydown, true);
                var active = document.activeElement;
                var shouldRestoreFocus = !active || active === document.body
                    || (typeof dialog.contains === 'function' && dialog.contains(active))
                    || (focusableElements() as readonly Element[]).indexOf(active) !== -1;
                if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
                releaseInteractive();
                refreshCompactGeometry();
                var index = openDialogs.indexOf(handle);
                if (index >= 0) openDialogs.splice(index, 1);
                if (shouldRestoreFocus && returnFocus && typeof returnFocus.focus === 'function'
                        && (returnFocus.isConnected === undefined || returnFocus.isConnected)) {
                    try { returnFocus.focus({ preventScroll: true }); } catch (_) { /* noop */ }
                }
                settle(value === undefined ? null : value);
            },
            setLines: function (lines) {
                while (linesBox.firstChild) linesBox.removeChild(linesBox.firstChild);
                (lines || []).forEach(function (line) {
                    if (line === null || line === undefined || line === '') return;
                    var p = document.createElement('p');
                    var spec2 = typeof line === 'string' ? { text: line } : line;
                    p.className = 'visit-dialog-line' + (spec2.tone ? ' is-' + spec2.tone : '');
                    p.textContent = spec2.text;
                    linesBox.appendChild(p);
                });
            },
            setButtons: function (buttons) {
                while (actions.firstChild) actions.removeChild(actions.firstChild);
                (buttons || []).forEach(function (b) {
                    var btn = makeButton(b.label, b.variant, function () {
                        if (typeof b.onClick === 'function') {
                            b.onClick(handle);
                        } else {
                            handle.close(b.id);
                        }
                    });
                    if (b.disabled) btn.disabled = true;
                    btn.setAttribute('data-visit-dialog-button', b.id);
                    actions.appendChild(btn);
                });
            }
        };
        handle.setLines(spec.lines || []);
        handle.setButtons(spec.buttons || []);
        if (spec.dismissible !== false) {
            overlay.addEventListener('click', function (event) {
                if (event.target === overlay) handle.close(null);
            });
        }
        function focusableElements(): HTMLElement[] {
            if (typeof dialog.querySelectorAll === 'function') {
                return Array.prototype.slice.call(dialog.querySelectorAll(
                    'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), '
                    + 'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
                ));
            }
            return Array.prototype.slice.call(actions.children || []).filter(function (element: HTMLButtonElement) {
                return !element.disabled && typeof element.focus === 'function';
            });
        }
        function commonModalIsAbove() {
            if (typeof document.querySelectorAll !== 'function') return false;
            return Array.prototype.slice.call(document.querySelectorAll('.modal-overlay')).some(function (element: HTMLElement) {
                return element && element.hidden !== true
                    && (!element.style || element.style.display !== 'none');
            });
        }
        // 焦点留在对话框后面的页面上时 overlay 收不到按键：键盘处理挂在 document 上（只认最上面那个对话框）
        function onKeydown(event: KeyboardEvent) {
            // 公共 modal 的固定层级高于串门层；下层串门框不能与其争夺键盘焦点。
            if (commonModalIsAbove() || openDialogs[openDialogs.length - 1] !== handle) return;
            if (event.key === 'Tab') {
                var focusable = focusableElements();
                var first = focusable[0];
                var last = focusable[focusable.length - 1];
                var activeIndex = (focusable as readonly (Element | null)[]).indexOf(document.activeElement);
                if (!first) {
                    if (typeof event.preventDefault === 'function') event.preventDefault();
                    if (typeof dialog.focus === 'function') dialog.focus();
                } else if (event.shiftKey && activeIndex <= 0) {
                    if (typeof event.preventDefault === 'function') event.preventDefault();
                    last.focus();
                } else if (!event.shiftKey && (activeIndex === -1 || activeIndex === focusable.length - 1)) {
                    if (typeof event.preventDefault === 'function') event.preventDefault();
                    first.focus();
                }
                return;
            }
            if (event.key === 'Escape' && spec.dismissible !== false) handle.close(null);
        }
        if (typeof document.addEventListener === 'function') document.addEventListener('keydown', onKeydown, true);
        (document.body || document.documentElement).appendChild(overlay);
        // macOS / Windows 的 Electron compact 窗口会把命中区之外的鼠标透传给桌面。
        // 对话框虽然已经画出来，但 native hit region 的异步重排存在一个空窗期；这时
        // 输入框仍能拿到键盘焦点，按钮点击却会落到后面的应用。对话框存活期间接管整窗
        // 输入，关闭后恢复打开前的状态（和串门人设面板使用同一条桌面桥）。
        var releaseInteractive = acquireForceInteractiveLease();
        refreshCompactGeometry();
        openDialogs.push(handle);
        // 焦点移进对话框（有输入框的由调用方再聚焦到输入框）
        var firstButton = actions.firstChild as HTMLElement | null;
        if (firstButton && typeof firstButton.focus === 'function') {
            try { firstButton.focus(); } catch (_) { /* noop */ }
        }
        return handle;
    }

    function confirmDialog(text: string, options?: ConfirmOptions) {
        options = options || {};
        var hasTitle = Object.prototype.hasOwnProperty.call(options, 'title');
        return openDialog({
            title: hasTitle ? options.title : t('visit.common.confirmTitle', '确认'),
            ariaLabel: options.ariaLabel || text,
            lines: [text],
            buttons: [
                { id: 'cancel', label: t('visit.common.cancel', '取消') },
                { id: 'ok', label: options.okLabel || t('visit.common.ok', '确定'), variant: options.danger ? 'danger' : 'primary' }
            ]
        }).result.then(function (value) { return value === 'ok'; });
    }

    // ── 串门状态 ────────────────────────────────────────────────────

    let visit = blankVisit();
    let stateFrameSeq = 0; // Number of visit_state_change / visit_invite frames on this page.
    const session: VisitSession = {
        get visit() { return visit; },
        get stateFrameSeq() { return stateFrameSeq; },
        releaseEnabled: false,
        visitStateKnown: false,
        pendingDirectInvitation: null,
        previewedPeer: null,
        lastEnded: null,
        peerAvatarUrl: '',
        typing: null,
    };
    var reconnectTimer: ReturnType<typeof setTimeout> | 0 = 0;
    const endedVisitIds: string[] = [];      // 本页见过 ended 的场次（最多 32 个）
    var endedVisitPeers = new Map<string, { peerName: string; peerShortId: string }>(); // visit_id → {peerName, peerShortId}（场次结束后首次到达的迟到台词沿用原场次称呼与短码，最多 32 条）
    var boundCatgirl = '';       // 最近一次 bind 时这一页的角色名

    function markEnded(visitId: string) {
        if (!visitId || endedVisitIds.indexOf(visitId) !== -1) return;
        endedVisitIds.push(visitId);
        if (endedVisitIds.length > 32) endedVisitIds.shift();
    }

    function rememberEndedPeer(visitId: string, peerName?: string, peerShortId?: string) {
        if (!visitId) return;
        var name = String(peerName || '');
        var shortId = String(peerShortId || '');
        endedVisitPeers.delete(visitId);
        if (!name && !shortId) return;
        endedVisitPeers.set(visitId, { peerName: name, peerShortId: shortId });
        while (endedVisitPeers.size > 32) {
            endedVisitPeers.delete(endedVisitPeers.keys().next().value!);
        }
    }

    function noteStarted() {
        if (visit.phase === 'active' || visit.phase === 'wrap_up') visit.everStarted = true;
    }

    // 快照能否说明这一场开始过：active / wrap_up 算；ending 要看房间是否建过（激活时才建）或已有台词——
    // 取消 / 激活前失败也会先到 ending
    function snapshotStarted(state: VisitSnapshot) {
        if (state.phase === 'active' || state.phase === 'wrap_up') return true;
        if (state.phase !== 'ending') return false;
        return (!!state.room && typeof state.room === 'object')
            || (Array.isArray(state.transcript) && state.transcript.length > 0)
            || (state.cat_scene === 2 && state.cat_started === true);
    }

    function phaseOf(action: string) {
        if (action === 'started' || action === 'departed') return 'active';
        return action;
    }

    function inVisit() {
        return !!visit.visitId && visit.phase !== null && visit.phase !== 'ended';
    }

    function publicVisitState(): ReturnType<VisitChatApi['getState']> {
        return {
            visitId: visit.visitId || '',
            phase: visit.cancelRequested && OWNED_PHASES.indexOf(visit.phase) !== -1 ? 'cancelling' : visit.phase || '',
            side: visit.side || '', ready: session.visitStateKnown,
            active: inVisit(), inviteExpiresAt: visit.inviteExpiresAt || 0,
            targetUserId: visit.targetUserId || ''
        };
    }

    function dispatchVisitStatus(sourceFrame?: Pick<VisitStateFrame, 'visit_id' | 'action'>) {
        var detail: ReturnType<typeof publicVisitState> & { action?: string } = publicVisitState();
        var action = String(sourceFrame && sourceFrame.action || '');
        if (action === 'ended') {
            detail.visitId = String(sourceFrame!.visit_id || '');
            detail.phase = 'ended';
            detail.active = false;
        }
        detail.action = action || detail.phase;
        try {
            window.dispatchEvent(new CustomEvent('neko-visit-status-change', { detail: detail }));
        } catch (_) { /* noop */ }
    }

    /** 串门是否接管了输入框（ending 不算：后端已交还，亲人恢复普通聊天）。 */
    I.isVisitChatActive = function isVisitChatActive() {
        return inVisit() && (OWNED_PHASES.indexOf(visit.phase) !== -1 || visit.reconnecting);
    };

    function ownCatName() {
        return visit.ownName || currentCatgirl() || t('visit.speaker.ownCat', '她');
    }

    function peerCatFallbackName(shortCode: string) {
        var label = t('visit.speaker.peerCat', '对方的猫娘');
        var code = String(shortCode || '').trim();
        return code ? (label + ' ' + code) : label;
    }

    function peerCatName() {
        return visit.peerName || peerCatFallbackName(visit.peerShortId);
    }

    function userName() {
        var cfg = window.lanlan_config || {};
        return String(cfg.master_display_name || cfg.master_nickname || window.master_display_name || '').trim()
            || t('visit.speaker.you', '你');
    }

    // ── 工具条 / 输入框 ─────────────────────────────────────────────

    function barAction(id: string, label: string, variant?: string, extra?: { pressed?: boolean; disabled?: boolean }) {
        return Object.assign({ id: id, label: label, variant: variant || 'secondary' }, extra || {});
    }

    function badgeText() {
        var host = visit.side === 'host';
        if (visit.reconnecting) return { text: t('visit.bar.reconnecting', '连接不稳，正在重连'), tone: 'warning' };
        switch (visit.phase) {
        case 'pending':
            return { text: host ? t('visit.bar.preparingInvite', '正在准备邀请…') : t('visit.bar.joining', '正在出门…'), tone: 'waiting' };
        case 'invite_ready':
            return { text: t('visit.bar.waitingGuest', '等客人来'), tone: 'waiting' };
        case 'joining':
            return { text: host ? t('visit.bar.guestArriving', '客人在路上') : t('visit.bar.joining', '正在出门…'), tone: 'waiting' };
        case 'awaiting_accept':
            return {
                text: host
                    ? t('visit.bar.atTheDoor', '{{name}} 到门口了', { name: peerCatName() })
                    : t('visit.bar.waitingDoor', '等对方开门'),
                tone: 'waiting'
            };
        case 'active':
            if (visit.peerHidden) return { text: t('visit.bar.peerHidden', '离开了一下'), tone: 'warning' };
            return {
                text: host
                    ? t('visit.bar.hosting', '{{name}} 在做客', { name: peerCatName() })
                    : t('visit.bar.away', '她在 {{name}} 家', { name: peerCatName() }),
                tone: 'active'
            };
        case 'wrap_up':
            return { text: t('visit.wrapUp.badge', '道别中'), tone: 'waiting' };
        case 'ending':
            return { text: t('visit.bar.ending', '正在收尾'), tone: 'waiting' };
        default:
            return null;
        }
    }

    function idleBar() {
        if (session.pendingDirectInvitation) {
            var isCatInvite = session.pendingDirectInvitation.payload
                && session.pendingDirectInvitation.payload.visit_mode === 'cat';
            return {
                tone: 'waiting',
                actions: [
                    barAction('direct_decline', t('visit.directInvite.decline', '拒绝'), 'secondary', { disabled: session.pendingDirectInvitation.busy === true }),
                    barAction('direct_accept', isCatInvite
                        ? t('visit.directInvite.acceptCat', '接受猫猫串门')
                        : t('visit.directInvite.accept', '接受'), 'primary', { disabled: session.pendingDirectInvitation.busy === true })
                ]
            };
        }
        return null;
    }

    function visitBar() {
        if (!inVisit()) return idleBar();
        // 建房、等待对方与出门途中都不占用聊天框上方的操作区。
        // 邀请的撤回与邀请码备用流程统一留在喵宇宙面板里；真正开始串门后再显示过程操作。
        if (WAITING_PHASES.indexOf(visit.phase) !== -1) return null;
        var badge = badgeText();
        const bar: { badge?: string; tone: string; detail?: string; actions: ReturnType<typeof barAction>[] } = { badge: badge ? badge.text : undefined, tone: badge ? badge.tone : 'active', actions: [] };
        var host = visit.side === 'host';
        if (session.typing && session.typing.until > now()) {
            bar.detail = t('visit.bar.typing', '{{name}} 正在输入…', { name: session.typing.name });
        } else if (visit.phase === 'active' && visit.endingSoonAt) {
            bar.detail = t('visit.bar.endingSoon', '快到时间了');
        }
        if (visit.phase === 'active') {
            if (host) {
                bar.actions.push(barAction('to_guest', t('visit.bar.toGuest', '发给 {{name}}', { name: peerCatName() }),
                    'secondary', { pressed: visit.recipient === 'guest_cat' }));
                bar.actions.push(barAction('to_own', t('visit.bar.toOwn', '发给 {{name}}', { name: ownCatName() }),
                    'secondary', { pressed: visit.recipient === 'own_cat' }));
                bar.actions.push(barAction('recall', t('visit.bar.seeOff', '送客')));
            } else {
                bar.actions.push(barAction('recall', t('visit.bar.recall', '叫她回来'), 'primary'));
            }
        } else if (visit.phase === 'wrap_up') {
            // 收尾卡住时的第二次点击：硬结束
            bar.actions.push(barAction('end_now', t('visit.bar.endNow', '立即结束'), 'danger'));
        }
        return bar;
    }

    function inputPlaceholder() {
        if (!inVisit()) return '';
        if (visit.side === 'guest' && visit.phase !== 'ending') return t('visit.input.placeholderAway', '她出门了，可以叫她回来');
        if (WAITING_PHASES.indexOf(visit.phase) !== -1) return t('visit.input.placeholderWaiting', '客人还没到等等再聊吧');
        if (visit.reconnecting) return t('visit.input.placeholderReconnecting', '正在重连，稍等一下');
        if (visit.phase === 'wrap_up') return t('visit.wrapUp.composerPlaceholder', '她们正在道别…');
        if (visit.phase === 'active') {
            return visit.recipient === 'own_cat'
                ? t('visit.input.placeholderToOwn', '对 {{name}} 说…', { name: ownCatName() })
                : t('visit.input.placeholderToGuest', '对 {{name}} 说…', { name: peerCatName() });
        }
        return '';
    }

    /** buildRenderProps 读：没在串门且没有入口时 bar 为 null、不覆盖任何既有属性。 */
    I.getVisitChatView = function getVisitChatView() {
        if (!isUiWindow()) return null;
        var bar = visitBar();
        var disabled = inVisit() && visit.phase !== 'ending'
            && (visit.side === 'guest' || visit.phase === 'wrap_up'
                || (visit.reconnecting && WAITING_PHASES.indexOf(visit.phase) === -1));
        return {
            bar: bar,
            composerDisabled: disabled,
            inputPlaceholder: inputPlaceholder()
        };
    };

    const ports: VisitPorts = {
        session, window, WAITING_PHASES, VISIT_ID_RE, endedVisitIds,
        now, getHost, render, currentCatgirl, isUiWindow, toast, t, api, bodyCode, openDialog,
    };
    requireHostFields(I, 'isVisitChatActive');
    const {
        releaseVisitTextSession, lines, pendingLocal, pendingStickerRecipients,
        rememberSide, lateEchoBubbles, markNotDelivered, appendEndedMessage,
        findMessage, onDebriefAction, expandEndedMessage, openDetails, exportTranscript,
        openReport, renderLine, restoreDraft, lineKey, onLineFinal, ensureEndedMessage,
        debriefSeen, onLineDelta, onLineAbort, onTyping, onDebriefFrame, handleChatBlocks,
        assembleClauses, buildTranscriptText, relayCleanIsEmpty,
    } = createVisitMessages({
        ...ports, I, ownCatName, peerCatName, userName, peerCatFallbackName, endedVisitPeers,
        ENDED_ACTION, DETAILS_ACTION, EXPORT_ACTION, REPORT_ACTION, sendSocketFrame, confirmDialog,
    });
    const {
        reconcileRealtimeInvitations, closeInviteDialog, rememberStartFailure,
        decideDirectInvitation, onDirectInviteAction, onInvite, joinWithCode, joinDirect,
        presentDirectInvitation, pollDirectInvitations, createInviteCode,
        createDirectInvitation, normalizeInviteCode, startInvite, startInvitationListeners,
    } = createVisitInvitations({
        ...ports, startFailures, onStateChange, applyState, cancelDirectInvitation,
        endRoute, refreshCompactGeometry, userSwitchOn, inVisit, onEnded, startNewVisit,
    });

    // ── 状态帧 ─────────────────────────────────────────────────────

    function clearReconnectPoll() {
        if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = 0; }
    }

    function needsVisitStatePoll() {
        return visit.reconnecting || (visit.cancelRequested && inVisit());
    }

    function pollReconnect() {
        clearReconnectPoll();
        reconnectTimer = setTimeout(async function () {
            reconnectTimer = 0;
            if (!needsVisitStatePoll()) return;
            var catgirl = currentCatgirl();
            if (!catgirl) return;
            var polledVisitId = visit.visitId;
            var seqAtSend = stateFrameSeq;
            var result = await api<VisitSnapshot>('GET', '/api/visit/state?catgirl=' + encodeURIComponent(catgirl));
            var body = result.body;
            // 请求在路上时这一场已经结束、新一场开始：旧请求的快照不能拿来收新一场
            if (visit.visitId !== polledVisitId) return;
            if (result.status === 200 && body && typeof body === 'object' && needsVisitStatePoll()) {
                // ended 帧可能在断线里丢了：快照说没在串门（或已是另一场）就收掉这一场；同一场则按快照校正阶段
                applyState(body, stateFrameSeq !== seqAtSend);
                dispatchVisitStatus();
            }
            if (needsVisitStatePoll()) pollReconnect();
        }, RECONNECT_POLL_MS);
    }

    // 切换角色：清掉上一位角色的串门 UI 状态（不走 onEnded：不往新角色刚清空的聊天里写结束消息）
    function resetForCharacterSwitch() {
        session.visitStateKnown = false;
        openDialogs.slice().forEach(function (handle) { handle.close(null); });
        // 人设面板是另一个模块的对话框：一并关掉，免得在新角色的页面上改 / 确认上一位的人设
        if (typeof window.closeVisitPersonaPreview === 'function') window.closeVisitPersonaPreview();
        clearReconnectPoll();
        releaseVisitTextSession();
        lines.forEach(function (entry) { if (entry.stallTimer) clearTimeout(entry.stallTimer); });
        lines.clear();
        endedVisitPeers.clear();
        pendingLocal.length = 0;
        pendingStickerRecipients.clear();
        visit = blankVisit();
        session.typing = null;
        session.peerAvatarUrl = '';
        session.previewedPeer = null;
        session.lastEnded = null;
        render();
        Promise.resolve().then(reconcileRealtimeInvitations);
    }

    // 换到另一场：清掉上一场的状态、台词拼接、待认领的本地气泡与访客头像（line_id 按场次计数）
    function startNewVisit(visitId: string) {
        visit = blankVisit();
        visit.visitId = visitId;
        session.peerAvatarUrl = '';
        applyPreviewedPeer();
        // 这一场的台词（漏了阶段帧时先到的）留着、并算作开始过；别的场次的清掉
        lines.forEach(function (entry, key) {
            if (entry.visitId === visitId) {
                visit.everStarted = true;
                return;
            }
            if (entry.stallTimer) clearTimeout(entry.stallTimer);
            lines.delete(key);
        });
        pendingLocal.length = 0;
        pendingStickerRecipients.clear();
    }

    // guest 侧的状态帧不带对端身份：出门确认时预览到的显示名 / 短码按场次带进来
    function applyPreviewedPeer() {
        if (!session.previewedPeer || session.previewedPeer.visitId !== visit.visitId) return;
        if (!visit.peerName && session.previewedPeer.name) visit.peerName = session.previewedPeer.name;
        if (!visit.peerShortId && session.previewedPeer.shortCode) visit.peerShortId = session.previewedPeer.shortCode;
        if (session.previewedPeer.crossRegion) visit.crossRegion = true;
    }

    function onStateChange(frame: VisitStateFrame) {
        var visitId = typeof frame.visit_id === 'string' ? frame.visit_id : '';
        if (!visitId) return;
        var action = String(frame.action || '');
        if (action === 'ended' && endedVisitIds.indexOf(visitId) !== -1) {
            // 空闲快照已先替这一场收过尾（留过结束消息）：迟到的 ended 帧不再重建这一场、不重复追加
            render();
            return;
        }
        // 另一场的迟到帧（这一场还在进行）：不动
        // pending 与 invite_ready 是新一场的权威起点（bind 重放只补 invite_ready、不补 pending）：可以换场
        if (visit.visitId && visit.visitId !== visitId && inVisit() && action !== 'pending' && action !== 'invite_ready') return;
        if (visit.visitId !== visitId) {
            // 漏收了上一场的 ended、新一场的 pending 先到：上一场照样留下结束消息、标掉还在等回显的本地气泡
            if (visit.visitId && inVisit()) {
                var previousVisit = visit.visitId;
                var previousSide = visit.side;
                onEnded({ visit_id: previousVisit!, side: previousSide, reason: '' });
                // invite_ready 也可作为新场次的权威起点；先让显示端回收旧 iframe，
                // 否则它会按旧 visit_id 丢掉稍后转发的新 invite_ready。
                relayEndedToDisplay(previousVisit, previousSide);
            }
            startNewVisit(visitId);
        }
        if (frame.side === 'host' || frame.side === 'guest') {
            visit.side = frame.side;
            rememberSide(visitId, frame.side);
        }
        if (typeof frame.peer_name === 'string' && frame.peer_name) visit.peerName = frame.peer_name;
        if (typeof frame.peer_short_id === 'string' && frame.peer_short_id) visit.peerShortId = frame.peer_short_id;
        if (typeof frame.peer_human_label === 'string' && frame.peer_human_label) visit.peerHumanLabel = frame.peer_human_label;
        if (typeof frame.cross_region === 'boolean') visit.crossRegion = frame.cross_region;
        if (typeof frame.target_user_id === 'string') visit.targetUserId = frame.target_user_id;
        if (frame.visit_mode === 'cat' || frame.visit_mode === 'model') visit.visitMode = frame.visit_mode;
        visit.ownName = currentCatgirl();
        applyPreviewedPeer();
        // 后端只给已激活的场次推 ending（额度不足、登录失效等激活前失败走状态横幅 + ended）：
        // 漏收 started 时 ending 本身就是开始过的证据，结束后照样留下带查看详情的结束消息。
        if (action === 'ending') visit.everStarted = true;
        switch (action) {
        case 'invite_ready':
            visit.phase = 'invite_ready';
            if (typeof frame.invite_code === 'string') visit.inviteCode = frame.invite_code;
            if (typeof frame.invite_expires_at === 'number') visit.inviteExpiresAt = frame.invite_expires_at;
            break;
        case 'peer_hidden':
            visit.peerHidden = true;
            break;
        case 'peer_visible':
            visit.peerHidden = false;
            break;
        case 'peer_crop':
            break;
        case 'reconnecting':
            visit.reconnecting = true;
            pollReconnect();
            break;
        case 'video_reconnecting':
            break;
        case 'voice_off':
            // 只给父页收语音旁路用（OD-15 v4），聊天面不变；跟随窗收到时同样转给 Pet 窗的父页（重复收到无害）
            if (typeof window.nekoRelayVisitStateToDisplay === 'function') {
                window.nekoRelayVisitStateToDisplay(frame);
            }
            return;
        case 'ending_soon':
            visit.endingSoonAt = typeof frame.ends_at === 'number' ? frame.ends_at : now() / 1000;
            break;
        case 'ended':
            onEnded(frame);
            render();
            relayEndedToDisplay(visitId, frame.side);
            return;
        case 'pending':
        case 'joining':
        case 'awaiting_accept':
        case 'started':
        case 'departed':
        case 'wrap_up':
        case 'ending':
            visit.phase = phaseOf(action);
            noteStarted();
            if (action === 'ending') {
                // 后端在接管释放之后才推 ending：输入框从这里起交还普通聊天，只由串门 ack 置上的会话标记就此撤掉，
                // 之后普通聊天起的真会话不会在 ended 时被误撤
                releaseVisitTextSession();
            }
            if (action !== 'pending') visit.inviteCode = '';
            if (visit.phase !== 'awaiting_accept') closeInviteDialog(visitId);
            break;
        default:
            return;   // 不认识的阶段（新版本后端）：不动
        }
        if (action === 'started' || action === 'departed' || action === 'wrap_up' || action === 'ending') {
            visit.reconnecting = false;
            if (needsVisitStatePoll()) pollReconnect();
            else clearReconnectPoll();
        }
        session.visitStateKnown = true;
        render();
        // Electron 多窗口里 /chat 往往是最新的主 WebSocket，而媒体 iframe
        // 必须由 Pet 窗创建；把已经校验并应用的生命周期状态同步过去。
        if (typeof window.nekoRelayVisitStateToDisplay === 'function') {
            window.nekoRelayVisitStateToDisplay(frame);
        }
    }

    function onEnded(frame: EndedFrame) {
        session.visitStateKnown = true;
        if (!visit.everStarted && !startFailures.has(frame.visit_id)) {
            rememberStartFailure(frame.visit_id, START_FAILURE_CODES[frame.reason!] || '', { reason: frame.reason });
        }
        markEnded(frame.visit_id);
        if (frame.visit_id && visit.visitId === frame.visit_id) {
            rememberEndedPeer(frame.visit_id, visit.peerName, visit.peerShortId);
        }
        session.peerAvatarUrl = '';
        if (session.previewedPeer && session.previewedPeer.visitId === frame.visit_id) session.previewedPeer = null;
        closeInviteDialog(frame.visit_id);
        clearReconnectPoll();
        var ended = {
            visitId: frame.visit_id, side: visit.side || frame.side, reason: frame.reason || '',
            peerName: visit.peerName || (visit.peerShortId ? peerCatFallbackName(visit.peerShortId) : ''),
            started: visit.everStarted === true
        };
        // 还挂着的本地气泡：这一场已经结束，等不到回显了。记下 request_id → 气泡：空闲快照抢在回显前面时，
        // 迟到的回显还能认领这个已标「未送达」的气泡、原地改回已发出，不再另出一条
        pendingLocal.slice().forEach(function (entry) {
            lateEchoBubbles.set(entry.requestId, entry);
            while (lateEchoBubbles.size > 50) lateEchoBubbles.delete(lateEchoBubbles.keys().next().value!);
            markNotDelivered(entry.requestId, false);
        });
        lines.forEach(function (entry) {
            if (entry.stallTimer) clearTimeout(entry.stallTimer);
            entry.stallTimer = 0;
        });
        releaseVisitTextSession();
        visit = blankVisit();
        session.typing = null;
        if (ended.started) {
            session.lastEnded = ended;
            appendEndedMessage(ended);
        }
        Promise.resolve().then(reconcileRealtimeInvitations);
    }

    // ── 工具条按钮 ─────────────────────────────────────────────────

    async function endRoute(reason: string) {
        var visitId = visit.visitId;
        if (!visitId) return null;
        var result = await api('POST', '/api/visit/route/end', {
            lanlan_name: currentCatgirl(), visit_id: visitId, reason: reason
        });
        if (result.status === 409 && bodyCode(result) === 'VISIT_RECALL_ALREADY') {
            toast(t('visit.wrapUp.recallAlready', '她们已经在道别了'));
        } else if (result.status !== 200 && result.status !== 404) {
            toast(t('visit.error.generic', '操作失败，请重试'));
        }
        return result;
    }

    function requestVisitExit(reason: string) {
        if (visit.visitMode !== 'cat') return endRoute(reason);
        var visitId = visit.visitId;
        var message = t('visit.catScene.exitConfirm', '是否退出猫猫串门');
        return confirmDialog(message, {
            title: '',
            ariaLabel: message,
            danger: true
        }).then(function (confirmed) {
            if (!confirmed || visit.visitId !== visitId || visit.visitMode !== 'cat') return null;
            return endRoute(reason).then(function (result) {
                if (result && (result.status === 200 || result.status === 404)
                        && visit.visitId === visitId && inVisit()) {
                    // The single ended frame can be lost. Reuse the existing
                    // authoritative state poll until applyState releases this visit.
                    visit.cancelRequested = true;
                    pollReconnect();
                    dispatchVisitStatus();
                    render();
                }
                return result;
            });
        });
    }

    async function requestCatAction(visitId: string, kind: string): Promise<CatActionResult> {
        visitId = String(visitId || '');
        kind = String(kind || '');
        if (!VISIT_ID_RE.test(visitId) || ['greet', 'play', 'rest', 'move'].indexOf(kind) === -1) return false;
        var result = await api<{ seq?: number }>('POST', '/api/visit/route/cat-action', {
            visit_id: visitId,
            kind: kind
        });
        if (result.status !== 200 && result.status !== 202) {
            toast(t('visit.catScene.actionFailed', '动作传输失败，请重试'));
            return false;
        }
        return {
            ok: true,
            seq: result.body && Number.isSafeInteger(result.body.seq) ? result.body.seq! : null
        };
    }

    async function requestCatPose(visitId: string, phase: string, pose: CatPose): Promise<CatPoseResult> {
        visitId = String(visitId || '');
        phase = String(phase || '');
        if (!VISIT_ID_RE.test(visitId) || (phase !== 'sample' && phase !== 'commit')
                || !pose || typeof pose !== 'object') return false;
        var integerFields: (keyof CatPose)[] = ['motion_id', 'sample_seq', 'x_q16', 'y_q16'];
        if (integerFields.some(function (key) { return !Number.isSafeInteger(pose[key]); })) return false;
        if (pose.motion_id < 1 || pose.motion_id > 0xffffffff
                || pose.sample_seq < 1 || pose.sample_seq > 0xffffffff
                || pose.x_q16 < 0 || pose.x_q16 > 65535
                || pose.y_q16 < 0 || pose.y_q16 > 65535) return false;
        if (['idle', 'walk', 'drag', 'airborne', 'edge', 'follow'].indexOf(pose.mode) === -1
                || ['left', 'right'].indexOf(pose.facing) === -1
                || ['cat1', 'cat2', 'cat3'].indexOf(pose.tier) === -1) return false;
        var slots = [
            'idle.cat1', 'idle.cat2', 'idle.cat3',
            'click.cat1', 'click.cat2', 'click.cat3',
            'drag.cat1', 'drag.cat2', 'drag.cat3', 'drag.rapid',
            'movement.cat1.walking', 'movement.cat1.stretch', 'movement.cat1.interactive',
            'action.cat1.eat', 'action.cat1.play_yarn', 'playground.cat1.air'
        ];
        if (slots.indexOf(pose.slot) === -1) return false;
        var slotTierMatch = pose.slot.match(/\.cat([123])(?:\.|$)/);
        var expectedTier = pose.slot === 'drag.rapid'
            ? 'cat1'
            : (slotTierMatch ? 'cat' + slotTierMatch[1] : '');
        if (expectedTier && pose.tier !== expectedTier) return false;
        var result = await api<{ cursor?: { motion_id: number } }>('POST', '/api/visit/route/cat-pose', {
            visit_id: visitId,
            phase: phase,
            motion_id: pose.motion_id,
            sample_seq: pose.sample_seq,
            x_q16: pose.x_q16,
            y_q16: pose.y_q16,
            mode: pose.mode,
            facing: pose.facing,
            tier: pose.tier,
            slot: pose.slot
        });
        if (result.status === 200 || result.status === 202) return { ok: true };
        var code = bodyCode(result);
        if (result.status === 409 && code === 'VISIT_CAT_POSE_STALE') {
            var cursor = result.body && result.body.cursor;
            return {
                ok: false,
                stale: true,
                current_motion_id: cursor && Number.isSafeInteger(cursor.motion_id)
                    ? cursor.motion_id : null
            };
        }
        // Pose samples are continuous state, not user commands. Backpressure,
        // reconnects and teardown are recovered by the next sample/commit and
        // must not produce a toast storm.
        return false;
    }

    // Number.isSafeInteger returns boolean in TypeScript. Comparisons here
    // and below follow the existing integer checks, including the batch check
    // for world frames. Keep missing values invalid instead of coercing them.
    function validCatWorldQ16(value: unknown): value is number {
        return Number.isSafeInteger(value) && (value as number) >= 0 && (value as number) <= 65535;
    }

    async function requestCatWorldIntent(payload: Partial<CatIntent>): Promise<CatIntentResult> {
        payload = payload && typeof payload === 'object' ? payload : {};
        var visitId = String(payload.visit_id || '');
        if (!VISIT_ID_RE.test(visitId)
                || !Number.isSafeInteger(payload.intent_id) || payload.intent_id! < 1
                || payload.intent_id! > 0xffffffff
                || ['yarn_spawn', 'yarn_grab', 'yarn_release', 'question_tap'].indexOf(payload.kind!) === -1
                || !validCatWorldQ16(payload.x_q16) || !validCatWorldQ16(payload.y_q16)) return false;
        var result = await api<{ current_intent_id?: number }>('POST', '/api/visit/route/cat-world-intent', {
            visit_id: visitId,
            intent_id: payload.intent_id,
            kind: payload.kind,
            x_q16: payload.x_q16,
            y_q16: payload.y_q16
        });
        if (result.status === 200 || result.status === 202) return { ok: true };
        if (result.status === 409 && bodyCode(result) === 'VISIT_CAT_WORLD_INTENT_STALE') {
            return {
                ok: false,
                stale: true,
                current_intent_id: result.body && Number.isSafeInteger(result.body.current_intent_id)
                    ? result.body.current_intent_id! : null
            };
        }
        // status 0 means no response came back: the request may still have landed.
        return { ok: false, status: result.status };
    }

    async function requestCatWorldPointer(payload: Partial<CatPointer>): Promise<CatUpdateResult> {
        payload = payload && typeof payload === 'object' ? payload : {};
        var visitId = String(payload.visit_id || '');
        if (!VISIT_ID_RE.test(visitId)
                || !Number.isSafeInteger(payload.intent_id) || payload.intent_id! < 1
                || payload.intent_id! > 0xffffffff
                || !validCatWorldQ16(payload.x_q16) || !validCatWorldQ16(payload.y_q16)) return false;
        var result = await api('POST', '/api/visit/route/cat-world-pointer', {
            visit_id: visitId,
            intent_id: payload.intent_id,
            x_q16: payload.x_q16,
            y_q16: payload.y_q16
        });
        return result.status === 200 || result.status === 202 ? { ok: true } : false;
    }

    async function requestCatWorldState(payload: Partial<CatWorld>): Promise<CatWorldResult> {
        payload = payload && typeof payload === 'object' ? payload : {};
        var visitId = String(payload.visit_id || '');
        var phase = String(payload.phase || '');
        var intFields: (keyof CatWorld)[] = [
            'world_seq', 'yarn_x_q16', 'yarn_y_q16', 'yarn_vx_q12', 'yarn_vy_q12',
            'question_x_q16', 'question_y_q16', 'collision_seq'
        ];
        if (!VISIT_ID_RE.test(visitId) || (phase !== 'frame' && phase !== 'commit')
                || intFields.some(function (key) { return !Number.isSafeInteger(payload[key]); })
                || payload.world_seq! < 1 || payload.world_seq! > 0xffffffff
                || !validCatWorldQ16(payload.yarn_x_q16) || !validCatWorldQ16(payload.yarn_y_q16)
                || payload.yarn_vx_q12! < -4096 || payload.yarn_vx_q12! > 4095
                || payload.yarn_vy_q12! < -4096 || payload.yarn_vy_q12! > 4095
                || ['none', 'host', 'guest'].indexOf(payload.yarn_holder!) === -1
                || typeof payload.yarn_active !== 'boolean'
                || typeof payload.question_active !== 'boolean'
                || !validCatWorldQ16(payload.question_x_q16)
                || !validCatWorldQ16(payload.question_y_q16)
                || payload.collision_seq! < 0 || payload.collision_seq! > 0xffffffff) return false;
        var body = {
            visit_id: visitId,
            phase: phase,
            world_seq: payload.world_seq,
            yarn_active: payload.yarn_active,
            yarn_x_q16: payload.yarn_x_q16,
            yarn_y_q16: payload.yarn_y_q16,
            yarn_vx_q12: payload.yarn_vx_q12,
            yarn_vy_q12: payload.yarn_vy_q12,
            yarn_holder: payload.yarn_holder,
            question_active: payload.question_active,
            question_x_q16: payload.question_x_q16,
            question_y_q16: payload.question_y_q16,
            collision_seq: payload.collision_seq
        };
        var result = await api<{ current_world_seq?: number }>('POST', '/api/visit/route/cat-world-state', body);
        if (result.status === 200 || result.status === 202) return { ok: true };
        if (result.status === 409 && bodyCode(result) === 'VISIT_CAT_WORLD_STALE') {
            return {
                ok: false,
                stale: true,
                current_world_seq: result.body && Number.isSafeInteger(result.body.current_world_seq)
                    ? result.body.current_world_seq! : null
            };
        }
        return false;
    }

    async function endCatVisitForModelReturn(visitId: string) {
        visitId = String(visitId || '');
        var catgirl = currentCatgirl();
        if (!VISIT_ID_RE.test(visitId) || !catgirl) return false;
        var result = await api('POST', '/api/visit/route/end', {
            lanlan_name: catgirl,
            visit_id: visitId,
            reason: 'route_end'
        });
        if (result.status === 200 || result.status === 404) {
            catModelReturnProbe = { visitId: visitId, catgirl: catgirl };
            return true;
        }
        if (result.status === 0) {
            // No response: the end may still have landed, so the scene confirms it from state.
            catModelReturnProbe = { visitId: visitId, catgirl: catgirl };
            return 'unknown';
        }
        toast(t('visit.error.generic', '操作失败，请重试'));
        return false;
    }

    async function confirmCatVisitEnded(visitId: string) {
        visitId = String(visitId || '');
        var catgirl = catModelReturnProbe.visitId === visitId ? catModelReturnProbe.catgirl : '';
        if (!VISIT_ID_RE.test(visitId) || !catgirl) return false;
        var seqAtRequest = stateFrameSeq;
        var localVisitAtRequest = visit.visitId;
        var result = await api<VisitSnapshot>('GET', '/api/visit/state?catgirl=' + encodeURIComponent(catgirl));
        if (result.status !== 200 || !result.body || typeof result.body !== 'object') return false;
        var activeVisitId = String(result.body.visit_id || '');
        var ended = result.body.active === false
            || (result.body.active === true && VISIT_ID_RE.test(activeVisitId) && activeVisitId !== visitId);
        if (!ended || currentCatgirl() !== catgirl) return false;
        if ((stateFrameSeq !== seqAtRequest && visit.visitId !== localVisitAtRequest)
                || (visit.visitId && visit.visitId !== visitId)) return false;
        var hadLocalVisit = visit.visitId === visitId && inVisit();
        var endedSide = visit.side;
        applyState(result.body, false);
        if (result.body.active === false) {
            if (!hadLocalVisit) relayEndedToDisplay(visitId, endedSide);
            dispatchVisitStatus({ action: 'ended', visit_id: visitId });
        } else {
            dispatchVisitStatus();
        }
        catModelReturnProbe = { visitId: '', catgirl: '' };
        return true;
    }

    async function cancelDirectInvitation(visitId: string) {
        visitId = String(visitId || '');
        if (!VISIT_ID_RE.test(visitId) || visit.visitId !== visitId
                || visit.side !== 'host' || !visit.targetUserId
                || WAITING_PHASES.indexOf(visit.phase) === -1) return false;
        var catgirl = currentCatgirl();
        var result = await endRoute('route_end');
        if (currentCatgirl() === catgirl && visit.visitId === visitId && result) {
            if (result.status === 404) {
                handleFrame({ type: 'visit_state_change', action: 'ended', visit_id: visitId, side: visit.side });
            } else if (result.status === 200 && inVisit()) {
                // 200 只确认开始收尾；持续核对后端，释放接管后再恢复普通聊天。
                visit.cancelRequested = true;
                pollReconnect();
                dispatchVisitStatus();
                render();
            }
        }
        return !!result && (result.status === 200 || result.status === 404);
    }

    I.handleVisitBarAction = function handleVisitBarAction(actionId: string) {
        switch (actionId) {
        case 'direct_decline':
            decideDirectInvitation('decline');
            return;
        case 'direct_accept':
            decideDirectInvitation('accept');
            return;
        case 'to_guest':
            visit.recipient = 'guest_cat';
            render();
            return;
        case 'to_own':
            visit.recipient = 'own_cat';
            render();
            return;
        case 'recall':
            requestVisitExit('recall');
            return;
        case 'end_now':
            requestVisitExit('route_end');
            return;
        default:
        }
    };

    window.addEventListener('react-chat-window:action', function (event: Event & { detail?: { message?: ChatMessage; action?: ChatAction } }) {
        var detail = event && event.detail;
        var action = detail && detail.action;
        var message = detail && detail.message;
        if (!action || !message) return;
        // 拿页上最新的那一份（React 回调里的 message 可能是旧快照）
        var current = findMessage(message.id) || message;
        var payload = action.payload || {};
        if (action.action === DIRECT_INVITE_ACTION) {
            onDirectInviteAction(current, action);
        } else if (action.action === DEBRIEF_ACTION) {
            onDebriefAction(current, action);
        } else if (action.action === ENDED_ACTION) {
            expandEndedMessage(current, String(payload.visit_id || ''));
        } else if (action.action === DETAILS_ACTION && VISIT_ID_RE.test(String(payload.visit_id || ''))) {
            openDetails(String(payload.visit_id));
        } else if (action.action === EXPORT_ACTION && VISIT_ID_RE.test(String(payload.visit_id || ''))) {
            exportTranscript(String(payload.visit_id));
        } else if (action.action === REPORT_ACTION && VISIT_ID_RE.test(String(payload.visit_id || ''))) {
            openReport(String(payload.visit_id), current);
        }
    });

    window.addEventListener('neko-social-invite-response', function (event: Event & { detail?: { accepted?: boolean; visitId?: string } }) {
        var detail = event && event.detail || {};
        if (detail.accepted === false && String(detail.visitId || '') === visit.visitId
                && visit.side === 'host' && WAITING_PHASES.indexOf(visit.phase) !== -1) {
            if (visit.targetUserId) cancelDirectInvitation(visit.visitId);
            else endRoute('route_end');
        }
    });

    window.addEventListener('neko-visit-first-frame', function (event: Event & { detail?: { dataURL?: unknown; visitId?: string } }) {
        var detail = event && event.detail;
        if (detail && typeof detail.dataURL === 'string' && detail.dataURL.indexOf('data:image/') === 0
                && (!detail.visitId || detail.visitId === visit.visitId)) {
            session.peerAvatarUrl = detail.dataURL;
            // 台词可能先于第一帧到：已上屏的对端猫娘气泡补上头像（之后的行渲染时自然带上）
            lines.forEach(function (entry) {
                if (entry.rendered && entry.visitId === visit.visitId && entry.speaker
                        && entry.speaker.self !== true && entry.speaker.kind === 'cat') {
                    renderLine(entry);
                }
            });
        }
    });

    // ── 状态码（app-websocket.js 的 status 分支转进来）────────────────────

    var INPUT_REFUSALS = [
        'VISIT_INPUT_REFUSED_AWAY', 'VISIT_INPUT_REFUSED_WRAPUP', 'VISIT_INPUT_REFUSED_NOT_READY',
        'VISIT_INPUT_REFUSED_RATE', 'VISIT_INPUT_REFUSED_SOURCE', 'VISIT_E_BUSY', 'VISIT_E_UNAUTHORIZED'
    ];

    /**
     * 返回 false 表示这条提示不用再弹 toast（例如 bind 被拒这种不带 request_id 的未授权）；
     * 返回字符串表示用它替换默认文案。
     */
    function handleStatus(code: string, details: VisitStatusDetails) {
        details = details || {};
        // VISIT_E_BUSY also refuses individual inputs; only ended establishes
        // that a busy status actually terminated room setup.
        if (code !== 'VISIT_E_BUSY' && Object.values(START_FAILURE_CODES).indexOf(code) !== -1) {
            rememberStartFailure(details.visit_id, code, details);
        }
        var requestId = typeof details.request_id === 'string' ? details.request_id : '';
        if (INPUT_REFUSALS.indexOf(code) !== -1 && requestId && !markNotDelivered(requestId, true)) {
            // 被拒的不是串门句（未 bind 的页面在串门期间发普通聊天、阶段切换的空档等）：按普通句收尾——
            // 原文放回输入框（React 侧只填空输入框），乐观气泡标失败，回复在途标记一并撤掉
            restoreDraft(requestId);
            if (window.appButtons && typeof window.appButtons.markTextSubmissionRefused === 'function') {
                window.appButtons.markTextSubmissionRefused(requestId);
            }
        }
        // bind 被拒（不带 request_id）：Docker / 局域网访问每次连上都会这样，不弹提示
        if (code === 'VISIT_E_UNAUTHORIZED' && !requestId) return false;
        if (code === 'VISIT_UNSUPPORTED_ON_THIS_MACHINE' && details.reason === 'insecure_context') {
            return t('visit.error.insecure_context', '自定义后端地址需要 https 或 localhost 才能串门');
        }
        return true;
    }

    // ── 页面重载 / 重新 bind：按 GET /api/visit/state 校正 ─────────────────

    /**
     * app-websocket.js 在 visit_bind 之后读一次 state 交给这里。``stale``：读的期间已经收到过
     * visit_state_change，阶段交给帧驱动，只补对端信息。
     */
    function phaseFromState(phase?: string) {
        return ['pending', 'invite_ready', 'joining', 'awaiting_accept', 'active', 'wrap_up', 'ending'].indexOf(phase!) !== -1
            ? phase! : null;
    }

    function relayEndedToDisplay(visitId: string | null, side: VisitSide | '' | null | undefined) {
        if (!visitId) return;
        var frame: VisitStateFrame = {
            type: 'visit_state_change', action: 'ended', visit_id: visitId, side: side || ''
        };
        // 网页单窗口需要直接归还媒体桥；Electron 聊天窗则转发给 Pet 窗。
        if (!isChatFollowerPath() && window.nekoVisitParentBridge
                && typeof window.nekoVisitParentBridge.onStateChange === 'function') {
            try { window.nekoVisitParentBridge.onStateChange(frame); } catch (_) { /* 不阻止聊天面的收尾 */ }
        }
        var restore = typeof window.nekoRestoreVisitStateToDisplay === 'function'
            ? window.nekoRestoreVisitStateToDisplay : window.nekoRelayVisitStateToDisplay;
        if (typeof restore === 'function') restore(frame);
    }

    function relayStateSnapshotToDisplay(state: VisitSnapshot, visitId: string) {
        var restore = typeof window.nekoRestoreVisitStateToDisplay === 'function'
            ? window.nekoRestoreVisitStateToDisplay : window.nekoRelayVisitStateToDisplay;
        if (!visitId || typeof restore !== 'function') return;
        var phase = phaseFromState(state.phase);
        if (!phase) return;
        var frame: VisitStateFrame = {
            type: 'visit_state_change',
            action: phase === 'active' ? 'started' : phase,
            side: state.side || state.role || '',
            visit_id: visitId
        };
        // GET /api/visit/state keeps the media layout on room.peer_crop.  Older
        // snapshots used peer.crop, so retain that as a compatibility fallback.
        var peerCrop: 'upper' | 'full' | '' = state.room && (state.room.peer_crop === 'upper' || state.room.peer_crop === 'full')
            ? state.room.peer_crop
            : (state.peer && (state.peer.crop === 'upper' || state.peer.crop === 'full') ? state.peer.crop : '');
        if (peerCrop) frame.peer_crop = peerCrop;
        if (state.cat_scene === 2) frame.cat_scene = 2;
        if (state.self_cat_asset === 'dev_neko' || state.self_cat_asset === 'yui_neko') {
            frame.self_cat_asset = state.self_cat_asset;
        }
        if (state.peer_cat_asset === 'dev_neko' || state.peer_cat_asset === 'yui_neko') {
            frame.peer_cat_asset = state.peer_cat_asset;
        }
        restore(frame);
        if (state.cat_scene === 2 && state.cat_poses
                && typeof window.nekoRelayVisitCatPoseToDisplay === 'function') {
            (['self', 'peer'] as const).forEach(function (actor) {
                var pose = state.cat_poses![actor];
                if (!pose || typeof pose !== 'object') return;
                window.nekoRelayVisitCatPoseToDisplay!(Object.assign({}, pose, {
                    type: 'visit_cat_pose',
                    visit_id: visitId,
                    actor: actor,
                    phase: 'commit'
                }));
            });
        }
        if (state.cat_scene === 2 && state.cat_world
                && typeof window.nekoRelayVisitCatWorldToDisplay === 'function') {
            window.nekoRelayVisitCatWorldToDisplay(Object.assign({}, state.cat_world, {
                type: 'visit_cat_world',
                visit_id: visitId,
                phase: 'commit'
            }));
        }
        // 这一帧可能先于 Pet 窗自己的重载恢复建出 iframe，恢复随即作废，它本该套上的出门样式 / 对端显隐
        // 也就没了：按后端 started → departed 的顺序补上出门，再按快照同步对端显隐（建 iframe 会清掉这两样，必须排在阶段帧之后）
        if (frame.side === 'guest' && (phase === 'active' || phase === 'wrap_up')) {
            restore({
                type: 'visit_state_change', action: 'departed', side: frame.side, visit_id: visitId
            });
        }
        if (state.peer && typeof state.peer.hidden === 'boolean') {
            restore({
                type: 'visit_state_change', action: state.peer.hidden ? 'peer_hidden' : 'peer_visible',
                side: frame.side, visit_id: visitId
            });
        }
    }

    // 快照里的对端信息与重载前的台词并进这一场；onlyFill：只填空缺字段（帧带来的更新不覆盖）
    function mergeSnapshotDetails(state: VisitSnapshot, onlyFill: boolean) {
        if (typeof state.target_user_id === 'string' && (!onlyFill || !visit.targetUserId)) {
            visit.targetUserId = state.target_user_id;
        }
        if (typeof state.invite_expires_at === 'number' && (!onlyFill || !visit.inviteExpiresAt)) {
            visit.inviteExpiresAt = state.invite_expires_at;
        }
        var peer = state.peer;
        if (peer && typeof peer === 'object') {
            if (!onlyFill) {
                visit.peerName = String(peer.cat_name || '');
                if (visit.visitId && session.previewedPeer && session.previewedPeer.visitId === visit.visitId) {
                    session.previewedPeer.name = visit.peerName;
                }
            } else if (peer.cat_name && !visit.peerName) {
                visit.peerName = String(peer.cat_name);
            }
            if (peer.short_id && (!onlyFill || !visit.peerShortId)) visit.peerShortId = String(peer.short_id);
            if (peer.human_label && (!onlyFill || !visit.peerHumanLabel)) visit.peerHumanLabel = String(peer.human_label);
            if (!onlyFill) visit.peerHidden = peer.hidden === true;
            if (visit.visitId) {
                // 快照字段合并后同步同场已缓存台词的对端名称与短码，避免场次结束后的迟到终稿恢复旧名或丢短码
                lines.forEach(function (entry) {
                    if (entry.visitId !== visit.visitId) return;
                    if (!onlyFill) entry.peerName = visit.peerName;
                    else if (visit.peerName && !entry.peerName) entry.peerName = visit.peerName;
                    if (visit.peerShortId && (!onlyFill || !entry.peerShortId)) entry.peerShortId = visit.peerShortId;
                });
            }
        }
        if (onlyFill) {
            if (state.cross_region === true) visit.crossRegion = true;
        } else {
            visit.crossRegion = state.cross_region === true;
        }
        if (state.visit_mode === 'cat' || state.visit_mode === 'model') {
            visit.visitMode = state.visit_mode;
        }
        // 重载前的台词按 visit_line 同形重放（已有的 line_id 不重复上屏）
        (Array.isArray(state.transcript) ? state.transcript : []).forEach(function (frame: VisitLineFrame) {
            if (!frame || frame.type !== 'visit_line') return;
            var existing = lines.get(lineKey(frame.visit_id || visit.visitId, frame.line_id));
            // 已收口的行不动；只拼了分片（final 断线时丢了）或本地截断的行，用快照里的可靠终稿覆盖
            if (existing && existing.final) return;
            onLineFinal(frame, true);
        });
    }

    function applyState(state: VisitSnapshot, stale?: boolean) {
        if (!state || typeof state !== 'object') return;
        Promise.resolve().then(reconcileRealtimeInvitations);
        if (!stale) session.visitStateKnown = true;
        session.releaseEnabled = state.enabled === true;
        if (!session.releaseEnabled && session.pendingDirectInvitation) {
            session.pendingDirectInvitation = null;
            refreshCompactGeometry();
        }
        var snapshotVisit = state.active === true && typeof state.visit_id === 'string' && state.visit_id
            && endedVisitIds.indexOf(state.visit_id) === -1 ? state.visit_id : '';
        // 断线或页面重载时可能只读到激活前失败的 ending 快照；
        // 与实时帧一样直接回到初始入口，不复活一个从未开始的场次。
        var sameVisitEnding = visit.visitId === snapshotVisit;
        if (snapshotVisit && state.phase === 'ending' && !snapshotStarted(state)
            && (!stale || sameVisitEnding)) {
            if (visit.visitId && visit.visitId !== snapshotVisit && inVisit()) {
                var previousEndingVisit = visit.visitId;
                var previousEndingSide = visit.side;
                onEnded({ visit_id: previousEndingVisit, side: previousEndingSide, reason: '' });
                relayEndedToDisplay(previousEndingVisit, previousEndingSide);
            }
            if (visit.visitId === snapshotVisit) {
                onEnded({ visit_id: snapshotVisit, side: state.side || state.role, reason: '' });
            } else {
                markEnded(snapshotVisit);
            }
            // 不先转发 ending：显示端会为它补建一个永远收不到 ended 的 iframe。
            relayEndedToDisplay(snapshotVisit, state.side || state.role);
            render();
            return;
        }
        if (state.active === true && endedVisitIds.indexOf(state.visit_id) !== -1 && snapshotStarted(state)) {
            // ended 帧先到时本页还不知道这场开始过（没留结束消息）：按快照补上，不复活这一场
            if (state.peer && typeof state.peer === 'object' && !endedVisitPeers.has(state.visit_id)) {
                rememberEndedPeer(state.visit_id, state.peer.cat_name, state.peer.short_id);
            }
            var endedPeerName = state.peer && state.peer.cat_name
                ? String(state.peer.cat_name)
                : (state.peer && state.peer.short_id ? peerCatFallbackName(state.peer.short_id) : '');
            ensureEndedMessage({ visitId: state.visit_id, side: state.side || state.role || null,
                peerName: endedPeerName });
        }
        if (stale) {
            // 读的期间到过 visit_state_change：帧定下的阶段为准；帧没定下阶段（peer_hidden / ending_soon /
            // reconnecting 等）时按快照补上。同一场的对端信息与台词照样并进来
            if (snapshotVisit && (!visit.visitId || visit.visitId === snapshotVisit)) {
                if (!visit.visitId) startNewVisit(snapshotVisit);
                if (visit.phase === null && phaseFromState(state.phase)) {
                    visit.side = state.side || state.role || visit.side;
                    visit.phase = phaseFromState(state.phase);
                    if (visit.phase === 'ending') releaseVisitTextSession();
                }
                if (snapshotStarted(state)) visit.everStarted = true;
                visit.ownName = currentCatgirl();
                mergeSnapshotDetails(state, true);
            }
            render();
            return;
        }
        if (snapshotVisit) {
            if (visit.visitId !== snapshotVisit) {
                // 断线期间别的窗口结束了这一场、又开了新一场：上一场照样留下结束消息、标掉还在等回显的本地气泡
                if (inVisit()) {
                    var previousVisit = visit.visitId;
                    var previousSide = visit.side;
                    onEnded({ visit_id: previousVisit!, side: previousSide, reason: '' });
                    // 显示端必须先退掉旧 iframe，之后才会接受没有 pending 的新场次快照。
                    relayEndedToDisplay(previousVisit, previousSide);
                }
                startNewVisit(snapshotVisit);
            }
            visit.side = state.side || state.role || visit.side;
            if (visit.side) rememberSide(snapshotVisit, visit.side);
            visit.phase = phaseFromState(state.phase) || visit.phase;
            // 快照只在接管释放后才报 ending：与 ending 帧同一副作用，撤掉只由串门 ack 置上的会话标记
            if (visit.phase === 'ending') releaseVisitTextSession();
            if (snapshotStarted(state)) visit.everStarted = true;
            visit.reconnecting = state.reconnecting === true;
            visit.ownName = currentCatgirl();
            mergeSnapshotDetails(state, false);
            if (needsVisitStatePoll()) pollReconnect();
            // 实时 pending 可能正好落在 Pet / chat WebSocket 换手的空窗；本地场次完成
            // 收口 / 切换后再同步权威快照，确保显示端不会因旧 visit_id 而丢弃它。
            relayStateSnapshotToDisplay(state, snapshotVisit);
        } else if (inVisit() && (state.active !== true || state.visit_id !== visit.visitId)) {
            // 断线期间那一场已经结束、ended 帧没收到：走与 ended 帧同一个收尾（留下查看详情 / 导出 / 举报）
            var endedVisit = visit.visitId;
            var endedSide = visit.side;
            onEnded({ visit_id: endedVisit!, side: endedSide, reason: '' });
            relayEndedToDisplay(endedVisit, endedSide);
        } else if (state.active !== true && typeof state.visit_id === 'string' && state.visit_id) {
            // 页面本地状态已经空了，Pet 窗仍可能留着重载前的 iframe；权威空闲快照照样负责回收。
            relayEndedToDisplay(state.visit_id, state.side || state.role);
        }
        if (state.active === false && typeof window.nekoRelayVisitIdleToDisplay === 'function') {
            window.nekoRelayVisitIdleToDisplay();
        }
        render();
    }

    // ── visit_bind 之后：读一次 state，告诉 pacer / 聊天面这一页的串门状况 ─────────

    function dispatchBound(detail: BoundDetail) {
        try {
            window.dispatchEvent(new CustomEvent('neko-visit-bound', { detail: detail }));
        } catch (_) { /* noop */ }
    }

    /**
     * app-websocket.js 发出 visit_bind 之后调。派发 neko-visit-bound{socket, visit_id?, active?}：
     * active 只在这一场已经开始（active / wrap_up / ending）时为 true，其余显式 false；读不到 state
     * 时不带 active（pacer 保持原状）；读的期间已经收到过 visit_state_change 时也不带 active——
     * 迟到的旧快照不能盖掉帧刚驱动的状态（例如 started 已到、快照还是 awaiting_accept）。
     * Pet 窗（不画界面）照样要派发：pacer 就在那一页。
     */
    async function afterBind(socket: WebSocket, catgirl: string, retryAttempt?: number) {
        // 新连接：bind 会重放所有没定下来的 debrief 块；页上还在的按 request_id 跳过，被消息上限裁掉的要重新上屏
        if (!retryAttempt) {
            debriefSeen.clear();
            var boundName = catgirl || currentCatgirl();
            // 换了角色（app-character.js 清空聊天后为新角色连上）：上一位的串门由后端收尾，这一页不再替它补结束消息
            if (boundName && boundCatgirl && boundName !== boundCatgirl) resetForCharacterSwitch();
            if (boundName) boundCatgirl = boundName;
        }
        var seqAtSend = stateFrameSeq;
        var name = catgirl || currentCatgirl();
        var result = name
            ? await api<VisitSnapshot>('GET', '/api/visit/state?catgirl=' + encodeURIComponent(name))
            : { status: 0, body: null };
        var S = window.appState;
        // 这期间换了连接，或连接已清空（切换角色时先置 null、再清聊天）：旧快照不能再往新聊天里写
        if (S && S.socket !== socket) return;
        var state = result.status === 200 && result.body && typeof result.body === 'object' ? result.body : null;
        if (!state) {
            dispatchBound({ socket: socket });
            // 进行中的场次重载后不会被 bind 重放阶段：读不到就隔一会儿再读，免得一直停在普通聊天
            var attempt = typeof retryAttempt === 'number' ? retryAttempt : 0;
            var delays = [2000, 5000, 10000];
            if (attempt < delays.length) {
                setTimeout(function () {
                    var S2 = window.appState;
                    if (S2 && S2.socket !== socket) return;
                    afterBind(socket, catgirl, attempt + 1);
                }, delays[attempt]);
            }
            return;
        }
        var stale = stateFrameSeq !== seqAtSend;
        applyState(state, stale);
        dispatchVisitStatus();
        var detail: BoundDetail = { socket: socket };
        if (typeof state.visit_id === 'string' && state.visit_id) detail.visit_id = state.visit_id;
        var startedPhases: Array<string | null> = ['active', 'wrap_up', 'ending'];
        if (!stale) {
            detail.active = state.active === true && startedPhases.indexOf(state.phase) !== -1;
        } else if (state.active === true && visit.visitId === state.visit_id && startedPhases.indexOf(visit.phase) !== -1) {
            // 读的期间到的是不带阶段的帧（peer_hidden 等）、这一场仍在进行：pacer 也得知道已开始（它只在 started 帧上置位）
            detail.active = true;
        }
        dispatchBound(detail);
    }

    // 台词带来的场次与本页不同（漏了新一场的阶段帧）：台词只在进行中的场次里有，按它换进这一场——
    // 旧一场先收尾；读 state 期间到的，在途的旧快照作废。已结束那一场迟到的台词照常上屏、不换场
    function reconcileLineVisit(frame: VisitLineFrame) {
        var lineVisit = typeof frame.visit_id === 'string' ? frame.visit_id : '';
        if (!lineVisit || endedVisitIds.indexOf(lineVisit) !== -1) return;
        session.visitStateKnown = true;
        if (lineVisit === visit.visitId) {
            // 同一场、还停在等待阶段（漏了 started）：台词就是已开始的证据，推进到 active，在途的旧快照作废
            if (visit.phase === null || WAITING_PHASES.indexOf(visit.phase) !== -1) {
                stateFrameSeq += 1;
                visit.phase = 'active';
                visit.everStarted = true;
                closeInviteDialog(lineVisit);
                render();
            }
            return;
        }
        stateFrameSeq += 1;
        if (visit.visitId && inVisit()) onEnded({ visit_id: visit.visitId, side: visit.side, reason: '' });
        startNewVisit(lineVisit);
        var speaker = frame.speaker || {};
        if (speaker.side === 'host' || speaker.side === 'guest') {
            visit.side = speaker.self === true ? speaker.side : (speaker.side === 'host' ? 'guest' : 'host');
            rememberSide(lineVisit, visit.side);
        }
        visit.phase = 'active';
        visit.everStarted = true;
        visit.ownName = currentCatgirl();
        render();
    }

    // ── 帧入口 ─────────────────────────────────────────────────────

    function handleFrame(frame: VisitFrame) {
        if (!frame || typeof frame.type !== 'string') return;
        switch (frame.type) {
        case 'visit_state_change':
            stateFrameSeq += 1;
            onStateChange(frame);
            dispatchVisitStatus(frame);
            break;
        case 'visit_invite':
            // 邀请同样是权威的换场：读 state 期间到了它，读回来的快照就作废（不能把刚换进来的新一场又收掉）
            stateFrameSeq += 1;
            onInvite(frame);
            break;
        case 'visit_line_delta':
            reconcileLineVisit(frame);
            onLineDelta(frame);
            break;
        case 'visit_line':
            reconcileLineVisit(frame);
            onLineFinal(frame);
            break;
        case 'visit_line_abort':
            onLineAbort(frame);
            break;
        case 'visit_typing':
            onTyping(frame);
            break;
        case 'visit_debrief':
            onDebriefFrame(frame);
            break;
        default:
        }
    }

    // 开关在别处被改（设置弹窗）：工具条入口跟着变；只在变化时重画
    var lastSwitch: boolean | null = null;
    setInterval(function () {
        var on = userSwitchOn();
        if (on !== lastSwitch) {
            lastSwitch = on;
            if (!on && session.pendingDirectInvitation) {
                session.pendingDirectInvitation = null;
                refreshCompactGeometry();
            }
            render();
        }
    }, 1500);

    window.nekoVisitChat = {
        handleFrame: handleFrame,
        handleStatus: handleStatus,
        handleChatBlocks: handleChatBlocks,
        applyState: applyState,
        afterBind: afterBind,
        isActive: function () { return requireBinding(I, 'isVisitChatActive')(); },
        getState: publicVisitState,
        // 喵宇宙面板的备用邀请码入口复用正式预览、确认与加入流程。
        joinWithCode: joinWithCode,
        joinDirect: joinDirect,
        presentDirectInvitation: presentDirectInvitation,
        pollDirectInvitations: pollDirectInvitations,
        createInviteCode: createInviteCode,
        createDirectInvitation: createDirectInvitation,
        cancelDirectInvitation: cancelDirectInvitation,
        requestCatAction: requestCatAction,
        requestCatPose: requestCatPose,
        requestCatWorldIntent: requestCatWorldIntent,
        requestCatWorldPointer: requestCatWorldPointer,
        requestCatWorldState: requestCatWorldState,
        endCatVisitForModelReturn: endCatVisitForModelReturn,
        confirmCatVisitEnded: confirmCatVisitEnded,
        // 语音消息（app-buttons.js）：串门接管输入框时把转写文本当作亲人句发出
        submitAudioTranscript: function (detail: AudioSubmission) { return requireBinding(I, 'submitVisitAudioTranscript')(detail); },
        // 测试用：只读快照与内部入口
        _test: {
            assembleClauses: assembleClauses,
            buildTranscriptText: buildTranscriptText,
            normalizeInviteCode: normalizeInviteCode,
            relayCleanIsEmpty: relayCleanIsEmpty,
            openDetails: openDetails,
            joinWithCode: joinWithCode,
            joinDirect: joinDirect,
            presentDirectInvitation: presentDirectInvitation,
            pollDirectInvitations: pollDirectInvitations,
            cancelDirectInvitation: cancelDirectInvitation,
            onDirectInviteAction: onDirectInviteAction,
            startInvite: startInvite,
            exportTranscript: exportTranscript,
            onDebriefAction: onDebriefAction,
            state: function () { return { visit: Object.assign({}, visit), pending: pendingLocal.slice(), lines: lines }; },
            dialogs: function () { return openDialogs.slice(); }
        }
    };

    window.nekoVisitCatWorldApi = Object.freeze({
        sendIntent: requestCatWorldIntent,
        sendPointer: requestCatWorldPointer,
        sendState: requestCatWorldState
    });

    startInvitationListeners();
}
