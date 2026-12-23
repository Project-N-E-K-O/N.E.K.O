/**
 * Multi-terminal input control (frontend side of main_routers/terminal_control.py).
 *
 * Several terminals (browser tabs, /chat_full, the desktop shell) may connect
 * to the same character. One terminal controls input; the others are
 * read-only, locked by app-readonly-lock.js, and can ask for control.
 *
 * A single controller gets no role frame. With the role runtime enabled
 * it receives a connection-local scope for action confirmations.
 * Its click listener returns at once while this terminal is in control and no
 * handover is pending.
 *
 * Loaded in <head> right after app-readonly-lock.js (before app-websocket.js
 * builds the WS URL, and before any other capture listener on `window`).
 *
 * Exposes window.nekoTerminalControl.
 */
import type * as T from './terminal-types';
import type { FoundationWindow } from './window';

declare const window: FoundationWindow;

interface HandoverCheck {
    id: number;
    phase: T.CheckPhase;
    aborted: boolean;
}

export function initAppTerminalControl(): void {
    if (window.nekoTerminalControl) return;

    var CONTROL: 'terminal_control' = 'terminal_control';
    var TID_KEY = 'neko_terminal_tid';
    var ID_PATTERN = /^[A-Za-z0-9-]{1,64}$/;
    // Input-area buttons: "get control" while read-only. Keep in sync with
    // ALLOW_SELECTOR in app-readonly-lock.js.
    var INPUT_SELECTOR = '#textSendButton, [id$="-btn-mic"], .send-button-circle, '
        + '[data-compact-hit-region-id="input:tool-toggle"]';
    var SEND_SELECTOR = '#textSendButton, .send-button-circle';
    var MIC_SELECTOR = '[id$="-btn-mic"]';
    var COMPOSER_SELECTOR = '#textInputBox, .composer-input';
    // Goodbye return-session starts are gated programmatically via
    // canExecuteSessionAction('returnSession') on SessionControlStore.
    // (The return ball on the model only clears the goodbye state, which the
    // backend still accepts while handing over, so it is left alone.)
    var MEMORY_DIALOG_ID = 'memory-unsaved-switch-dialog';
    // The model manager's save button (templates/model_manager.html).
    var MODEL_SAVE_BUTTON_ID = 'save-position-btn';
    var SHUTDOWN_BEACON_PATH = '/api/beacon/shutdown';
    var TOAST_MS = 3000;
    var QUEUE_TOAST_MS = 4000;
    var REQUEST_RESET_MS = 10000;
    var SAVE_WAIT_MS = 15000;
    var POLL_MS = 300;
    var ROLE_CONFIRM_DEFAULT_MS = 5000; // confirmRole() called without a time limit
    var CARD_ID = 'neko-terminal-queue-card';

    // ---- Identity (WS URL query) -------------------------------------------

    function newId() {
        try {
            if (window.crypto && typeof window.crypto.randomUUID === 'function') return window.crypto.randomUUID();
        } catch (_) { /* fall back below */ }
        var hex = '';
        for (var i = 0; i < 32; i += 1) hex += Math.floor(Math.random() * 16).toString(16);
        return hex.slice(0, 8) + '-' + hex.slice(8, 12) + '-' + hex.slice(12, 16) + '-'
            + hex.slice(16, 20) + '-' + hex.slice(20);
    }

    function loadTid() {
        try {
            var stored = window.sessionStorage.getItem(TID_KEY);
            if (stored && ID_PATTERN.test(stored)) return stored;
            var created = newId();
            window.sessionStorage.setItem(TID_KEY, created);
            return created;
        } catch (_) {
            return newId();
        }
    }

    // tid survives a refresh (sessionStorage); pid is new on every page load.
    var tid = loadTid();
    var pid = newId();

    // The tid in the socket URL. A new tid from the backend (a duplicated tab)
    // is used from the next connection on: while the socket is open, a stale
    // reconnect must build the same URL, or app-websocket.js's same-URL check
    // opens a second socket beside it.
    var urlTid = tid;

    function urlQuery() {
        var socket = appState().socket;
        if (!socket || socket.readyState !== WebSocket.OPEN) urlTid = tid;
        // Query parameters without the leading '?': the socket URL already
        // carries its own (caps=...), these are appended with '&'.
        return 'tid=' + urlTid + '&pid=' + pid;
    }

    // ---- State -------------------------------------------------------------

    var role: T.TerminalRole = 'controller';
    var handoverPending = false;
    var queueState: T.QueueState | 'requesting' | null = null; // null | 'requesting' | 'queued' | 'confirming'
    // Set by "cancel": a queue frame already on its way belongs to the request
    // the backend has just dropped (it tells only queued pages where they
    // stand), until this page asks again.
    var requestCancelled = false;
    var requestResetTimer: ReturnType<typeof setTimeout> | 0 = 0;
    var activeCheck: HandoverCheck | null = null;
    var syncPending = false;
    // ``role`` is only a default until a role frame comes on the connection:
    // a read-only page is told on admission, a controller only when it asks.
    var roleKnownOn: WebSocket | null = null; // the socket a role frame last came on
    var roleWaiters: Array<(known: boolean) => void> = [];
    // Separate from the page stamp used for ordinary composer state. Keep the
    // value only for the connection that received it, never on the page URL.
    let actionTarget: { socket: WebSocket; scope: string } | null = null;

    function actionScope(): string {
        const socket = appState().socket;
        return role === 'controller' && socket && socket.readyState === WebSocket.OPEN
            && actionTarget?.socket === socket ? actionTarget.scope : '';
    }

    function notifyScopeChange() {
        // Local invalidation only. Consumers read the current scope on demand.
        if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
            window.dispatchEvent(new CustomEvent('neko:action-scope-changed'));
        }
    }
    var modelSnapshot: Promise<string | null> | null = null; // Promise of the model key read when this page was locked
    // The last check on gaining control could not be done (the config read or
    // the reload failed): the model on screen may not match the backend's.
    var modelUnverified = false;

    function tr(key: string, fallback: string) {
        if (typeof window.t === 'function') {
            try {
                var text = window.t('terminalControl.' + key, { defaultValue: fallback });
                if (text && text !== 'terminalControl.' + key) return text;
            } catch (_) { /* use fallback */ }
        }
        return fallback;
    }

    function toast(key: string, fallback: string, ms?: number) {
        toastText(tr(key, fallback), ms);
    }

    function toastText(text: string, ms?: number) {
        if (typeof window.showStatusToast !== 'function') return;
        try { window.showStatusToast(text, ms || TOAST_MS); } catch (_) { /* noop */ }
    }

    function appState() {
        return window.appState || {};
    }

    // The desktop shell's chat windows borrow the pet window's socket and get
    // its frames forwarded. They lock themselves but leave checks, handshakes
    // and child windows to the pet window (same test as app-websocket.js).
    function isShellChatWindow() {
        return window.__NEKO_MULTI_WINDOW__ === true
            && /^\/chat(?:_full)?(?:\/|$)/.test(window.location.pathname || '');
    }

    function sendControl<Op extends keyof T.CommandFields>(op: Op, fields?: T.CommandFields[Op]) {
        var socket = appState().socket;
        if (!socket || socket.readyState !== WebSocket.OPEN) return false;
        var message: T.ControlCommand = { action: CONTROL, op: op };
        if (fields) {
            Object.keys(fields).forEach(function (key) { message[key] = (fields as Record<string, string | number | boolean>)[key]; });
        }
        try {
            socket.send(JSON.stringify(message));
            return true;
        } catch (_) {
            return false;
        }
    }

    function notifyProactive() {
        var proactive = window.appProactive;
        if (proactive && typeof proactive.onTerminalControlChanged === 'function') {
            try { proactive.onTerminalControlChanged(); } catch (_) { /* noop */ }
        }
    }

    function closest<E extends Element>(target: EventTarget | null, selector: string) {
        var node = target as Element | null;
        if (node && node.nodeType !== 1) node = node.parentElement;
        if (!node || typeof node.closest !== 'function') return null;
        try { return node.closest<E>(selector); } catch (_) { return null; }
    }

    // ---- Input-area buttons ------------------------------------------------

    function relabel(button: HTMLButtonElement) {
        if (!button) return;
        // The React send button is disabled while the input is empty, and a
        // locked page cannot type, so it would never fire a click. Enable it
        // while read-only (the input cannot change, so React leaves it alone)
        // and put the disabled state back on unlock.
        if (button.disabled && button.matches(SEND_SELECTOR)) {
            button.setAttribute('data-neko-terminal-was-disabled', '');
            button.disabled = false;
        }
        if (button.hasAttribute('data-neko-terminal-relabelled')) return;
        button.setAttribute('data-neko-terminal-relabelled', '');
        button.setAttribute('data-neko-terminal-orig-title', button.getAttribute('title') || '');
        button.setAttribute('data-neko-terminal-orig-aria', button.getAttribute('aria-label') || '');
        var label = tr('requestControl', '获取焦点');
        button.setAttribute('title', label);
        button.setAttribute('aria-label', label);
    }

    function relabelAll() {
        try { document.querySelectorAll<HTMLButtonElement>(INPUT_SELECTOR).forEach(relabel); } catch (_) { /* noop */ }
    }

    function restoreLabels() {
        try {
            document.querySelectorAll<HTMLButtonElement>('[data-neko-terminal-was-disabled]').forEach(function (button) {
                button.removeAttribute('data-neko-terminal-was-disabled');
                button.disabled = true;
            });
            document.querySelectorAll('[data-neko-terminal-relabelled]').forEach(function (button) {
                var title = button.getAttribute('data-neko-terminal-orig-title');
                var aria = button.getAttribute('data-neko-terminal-orig-aria');
                if (title) button.setAttribute('title', title); else button.removeAttribute('title');
                if (aria) button.setAttribute('aria-label', aria); else button.removeAttribute('aria-label');
                button.removeAttribute('data-neko-terminal-relabelled');
                button.removeAttribute('data-neko-terminal-orig-title');
                button.removeAttribute('data-neko-terminal-orig-aria');
            });
        } catch (_) { /* noop */ }
    }

    function voiceActive() {
        var S = appState();
        return !!(S.voiceChatActive || S.isRecording || S.voiceStartPending || window.isMicStarting);
    }

    // While a handover is pending only starting a new turn is blocked; stop,
    // mute and ending a voice session keep working.
    function startsNewTurn(button: HTMLButtonElement) {
        if (button.matches(SEND_SELECTOR)) return true;
        if (button.matches(MIC_SELECTOR)) return !voiceActive();
        return false;
    }

    // Programmatic gate for SessionControlStore actions: mirrors onInputCapture
    // so JS-triggered actions (`startVoice`, `resetSession`, `returnSession`, ...)
    // cannot bypass readonly lock or handover-pending protection. Programmatic
    // callers are refused silently while read-only (never auto-calling
    // requestControl(false) to avoid hijacking focus from the active terminal),
    // while explicit user-initiated voice triggers (e.g. Electron global hotkey
    // toggleVoiceSession -> live2d-mic-toggle) opt in via
    // `requestControlOnReadonly: true` to preserve baseline control-request UX.
    function canExecuteSessionAction(actionName: string, options?: T.ActionOptions) {
        var silent = !!(options && options.silent === true);
        if (role === 'readonly') {
            if (actionName === 'startVoice' && options && options.requestControlOnReadonly === true) {
                requestControl(false);
            }
            return false;
        }
        if (!handoverPending) return true;
        if (actionName === 'startVoice') {
            if (!voiceActive()) {
                if (!silent) toast('handoverBlocked', '即将交给其他终端');
                return false;
            }
            return true;
        }
        if (actionName === 'returnSession') {
            if (!silent) toast('handoverBlocked', '即将交给其他终端');
            return false;
        }
        return true;
    }

    function onInputCapture(event: T.InputEvent) {
        if (role !== 'readonly' && !handoverPending) return;
        if (role === 'readonly') {
            var target = closest<HTMLButtonElement>(event.target, INPUT_SELECTOR);
            if (!target) return;
            relabel(target);
            if (event.type === 'click') {
                if (event.cancelable) event.preventDefault();
                requestControl(false);
            }
            // Down events only stop here (no preventDefault) so the click still fires.
            event.stopImmediatePropagation();
            return;
        }
        if (event.type === 'click') {
            // The backend drops a new session start until the handover is
            // done: say why here instead of letting it time out.
            var button = closest<HTMLButtonElement>(event.target, INPUT_SELECTOR);
            if (!button || !startsNewTurn(button)) return;
        } else if (event.type === 'keydown') {
            if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
            if (!closest(event.target, COMPOSER_SELECTOR)) return;
        } else {
            return;
        }
        if (event.cancelable) event.preventDefault();
        event.stopImmediatePropagation();
        toast('handoverBlocked', '即将交给其他终端');
    }

    ['click', 'pointerdown', 'mousedown', 'touchstart', 'keydown'].forEach(function (type) {
        window.addEventListener(type, onInputCapture, type === 'touchstart' ? { capture: true, passive: true } : true);
    });
    // Buttons added or re-disabled after the lock (floating mic, React
    // re-render) are relabelled too, batched by a short timer (not
    // requestAnimationFrame, which never runs in a background tab).
    var buttonObserver: MutationObserver | null = null;
    var relabelQueued = false;

    function watchButtons(on: boolean) {
        if (!on) {
            if (buttonObserver) buttonObserver.disconnect();
            buttonObserver = null;
            return;
        }
        if (buttonObserver || typeof MutationObserver !== 'function' || !document.body) return;
        buttonObserver = new MutationObserver(function () {
            if (relabelQueued) return;
            relabelQueued = true;
            setTimeout(function () {
                relabelQueued = false;
                if (role === 'readonly') relabelAll();
            }, 100);
        });
        buttonObserver.observe(document.body, {
            childList: true, subtree: true, attributes: true, attributeFilter: ['disabled']
        });
    }

    // ---- Queue card ----------------------------------------------------------

    function installCardStyle() {
        if (document.getElementById(CARD_ID + '-style')) return;
        var style = document.createElement('style');
        style.id = CARD_ID + '-style';
        // Only what must hold even without a stylesheet: where the card sits and
        // that it is above everything. The look is in static/css/home-notices.css.
        style.textContent = [
            '#' + CARD_ID + ' {',
            '  position: fixed; left: 50%; top: calc(env(safe-area-inset-top, 0px) + 16px);',
            // Shown as a popover: the browser's top layer, above any z-index,
            // so no full-page layer (one the lock blocks, now or added later)
            // can cover it. The z-index is for browsers without popovers.
            // right / bottom / margin / height / overflow undo the popover defaults.
            '  right: auto; bottom: auto; margin: 0; height: auto; overflow: visible;',
            '  transform: translateX(-50%); z-index: 2147483647;',
            '  width: min(380px, calc(100vw - 28px)); box-sizing: border-box; pointer-events: auto;',
            '}',
            '#' + CARD_ID + '[hidden] { display: none; }'
        ].join('\n');
        (document.head || document.documentElement).appendChild(style);
    }

    // The desktop pet window only takes clicks on the areas its shell lists,
    // and this card is not one of them: there the shell's chat window shows it.
    function cardShownHere() {
        return !(window.__NEKO_MULTI_WINDOW__ === true && !isShellChatWindow());
    }

    // The desktop chat window is transparent outside the areas it reports to
    // its shell. The card lives outside the React root, so it registers as an
    // island the way the theater dialog does, and asks for a recount.
    function refreshCompactGeometry() {
        try {
            window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
        } catch (_) { /* noop */ }
    }

    function setCardHidden(card: HTMLElement, hidden: boolean) {
        if (card.hidden === hidden) return;
        if (hidden) setCardOnTop(card, false);
        card.hidden = hidden;
        if (!hidden) setCardOnTop(card, true);
        refreshCompactGeometry();
    }

    // The top layer stacks in the order things enter it: showing the card
    // again puts it above anything that entered after it.
    function setCardOnTop(card: HTMLElement, onTop: boolean) {
        if (typeof card.showPopover !== 'function') return;
        try {
            if (card.matches(':popover-open')) card.hidePopover();
            if (onTop) card.showPopover();
        } catch (_) { /* stays a fixed layer with the highest z-index */ }
    }

    // The desktop chat window's size is its shell's and changes with its state,
    // so "top centre of the window" lands in different places. In the compact
    // chat bar the card sits on the bar instead (below it when there is no room
    // above), the way the bar's own choice popups do. Elsewhere: the stylesheet.
    var CARD_GAP = 12;
    function compactSurfaceRect() {
        if (!isShellChatWindow()) return null;
        // Access the chat host exclusively through its public API.
        var host = window.reactChatWindowHost;
        try {
            if (!host || typeof host.getCompactSurfaceBaseRect !== 'function'
                    || typeof host.isDesktopHomeCompactSurfaceRoute !== 'function'
                    || !host.isDesktopHomeCompactSurfaceRoute()
                    || host.getChatSurfaceMode() !== 'compact') return null;
            var rect = host.getCompactSurfaceBaseRect();
            return rect && rect.width > 0 && rect.height > 0 ? rect : null;
        } catch (_) {
            return null;
        }
    }

    function placeCard() {
        var card = document.getElementById(CARD_ID);
        if (!card || card.hidden) return;
        var bar = compactSurfaceRect();
        var left = '';
        var top = '';
        if (bar) {
            var box = card.getBoundingClientRect();
            var maxLeft = Math.max(8, window.innerWidth - box.width - 8);
            var maxTop = Math.max(8, window.innerHeight - box.height - 8);
            var y = bar.top - CARD_GAP - box.height;
            if (y < 8) y = Math.min(bar.top + bar.height + CARD_GAP, maxTop);
            left = Math.round(Math.min(Math.max(bar.left + (bar.width - box.width) / 2, 8), maxLeft)) + 'px';
            top = Math.round(y) + 'px';
        }
        if (card.style.left === left && card.style.top === top) return;
        card.style.left = left;
        card.style.top = top;
        card.style.transform = left ? 'none' : '';
        refreshCompactGeometry();
    }

    function ensureCard() {
        const existing = document.getElementById(CARD_ID);
        if (existing) return existing;
        installCardStyle();
        const card = document.createElement('div');
        card.id = CARD_ID;
        card.className = CARD_ID + ' nk-popup nk-popup--sm nk-glass--sky';
        card.hidden = true;
        if (typeof card.showPopover === 'function') card.setAttribute('popover', 'manual');
        card.setAttribute('role', 'status');
        card.setAttribute('data-neko-readonly-allow', '');
        card.setAttribute('data-compact-geometry-owner', 'surface');
        card.setAttribute('data-compact-geometry-item', 'terminalControlCard');
        card.innerHTML = '<div class="neko-tq-line">'
            + '<span class="neko-notice-mark" aria-hidden="true"></span>'
            + '<div class="neko-tq-text"></div>'
            + '<button type="button" class="neko-tq-hide nk-popup__close"></button>'
            + '</div>'
            + '<div class="neko-tq-actions nk-popup__foot">'
            + '<button type="button" class="neko-tq-cancel nk-btn nk-btn--ghost nk-btn--sm"></button>'
            + '<button type="button" class="neko-tq-take nk-btn nk-btn--primary nk-btn--sm"></button>'
            + '</div>';
        card.querySelector<HTMLElement>('.neko-tq-hide')!.addEventListener('click', function () { setCardHidden(card, true); });
        card.querySelector<HTMLElement>('.neko-tq-cancel')!.addEventListener('click', cancelRequest);
        // Locked prompt: ask for control; queue card: take control now.
        card.querySelector<HTMLElement>('.neko-tq-take')!.addEventListener('click', function () {
            requestControl(card.getAttribute('data-mode') !== 'locked');
        });
        (document.body || document.documentElement).appendChild(card);
        return card;
    }

    // 左边那颗圆记号：只读是锁，排队是钟，要交给别的终端是交接；登记表没加载时是样式表画的粉肉垫
    var CARD_ICONS: Record<'queue' | 'locked' | 'handover', string> = { queue: 'clock', locked: 'lock', handover: 'swap' };

    function setCardMark(mark: HTMLElement, name: string) {
        var icons = window.NekoIcons;
        if (!icons || typeof icons.create !== 'function') return;
        mark.textContent = '';
        mark.setAttribute('data-kind', 'info');
        mark.appendChild(icons.create(name));
    }

    // Returns false when no card can be shown here (the desktop pet window).
    function fillCard(mode: 'queue' | 'locked' | 'handover', text: string, takeLabel?: string) {
        if (!cardShownHere()) return false;
        var card = ensureCard();
        card.setAttribute('data-mode', mode);
        var hide = card.querySelector<HTMLElement>('.neko-tq-hide')!;
        // 收起的叉走图标登记表（x）；登记表没加载时退回字符
        var icons = window.NekoIcons;
        if (icons && typeof icons.create === 'function') {
            if (!hide.querySelector('svg')) {
                hide.textContent = '';
                hide.appendChild(icons.create('x'));
            }
        } else {
            hide.textContent = '×';
        }
        hide.setAttribute('aria-label', tr('hideCard', '收起'));
        setCardMark(card.querySelector<HTMLElement>('.neko-notice-mark')!, CARD_ICONS[mode]);
        card.querySelector<HTMLElement>('.neko-tq-text')!.textContent = text;
        var cancel = card.querySelector<HTMLElement>('.neko-tq-cancel')!;
        cancel.textContent = tr('cancelQueue', '取消排队');
        cancel.hidden = mode !== 'queue';
        var take = card.querySelector<HTMLElement>('.neko-tq-take')!;
        take.textContent = takeLabel || '';
        take.hidden = !takeLabel;
        // Already shown: its size and buttons may have changed, so the
        // desktop chat window recounts its clickable areas all the same, and
        // it goes back on top of whatever was shown above it meanwhile.
        if (!card.hidden) {
            setCardOnTop(card, true);
            refreshCompactGeometry();
        }
        setCardHidden(card, false);
        placeCard();
        return true;
    }

    var queueToastAt = 0;

    // ``repeat``: shown again for a click, not for news from the backend.
    function showQueueCard(state: T.QueueState, repeat?: boolean) {
        var unchanged = queueState === state;
        queueState = state;
        clearTimeout(requestResetTimer);
        // While the controller is asked about unsaved changes, taking control at
        // once is refused (the backend waits for its answer), so no button.
        var text = state === 'confirming'
            ? tr('confirming', '等待对方确认（对方有未保存的修改，需要对方处理后才能交接）')
            : tr('queued', '排队中，对方说完这一轮就交给你');
        if (!fillCard('queue', text, state === 'confirming' ? '' : tr('takeNow', '立即获取'))) {
            // The desktop pet window: at least say where the request stands,
            // but not again for every click while the last toast is up.
            var now = Date.now();
            if (repeat && unchanged && now - queueToastAt < QUEUE_TOAST_MS) return;
            queueToastAt = now;
            toastText(text, QUEUE_TOAST_MS);
        }
    }

    // Shown by the page lock when a blocked action is tried: the input-area
    // buttons look unchanged, so the hint itself carries the way out.
    // Returns false when this page leaves the hint to the page lock's toast.
    function showLockedPrompt(eventType: string, event?: T.InputEvent) {
        if (role !== 'readonly') return;
        if (queueState === 'queued' || queueState === 'confirming') {
            showQueueCard(queueState, true);
            return;
        }
        // The answer (queued, or control itself) comes within moments and
        // says more than a hint would now.
        if (queueState === 'requesting') return;
        if (!cardShownHere()) return confirmInPetWindow(eventType, event);
        fillCard('locked', tr('becameReadonly', '焦点在其他终端，此终端只读'), tr('requestControl', '获取焦点'));
    }

    // The desktop pet window shows no card: its shell takes clicks only on the
    // model, its own buttons and elements it lists. A blocked click there says
    // so, and a second one while that is shown asks for control. Two clicks,
    // because an idle controller hands over at once: a stray click on the
    // model must not take control from the terminal being used.
    var PET_CONFIRM_MS = 3000;
    // A tap counts at its touchstart: the lock cancels that, so most browsers
    // send no click for it; where one still comes this soon, it is the same tap.
    var TAP_CLICK_MS = 800;
    var petHintAt = 0;
    var lastTapAt = 0;

    function confirmInPetWindow(eventType: string, event?: T.InputEvent) {
        var now = Date.now();
        if (eventType === 'touchstart') {
            // Each finger of a pinch starts a touch of its own: only the
            // first one is a tap.
            if (event && event.touches && event.touches.length > 1) return;
            lastTapAt = now;
        } else if (eventType !== 'click') {
            return false;
        } else if (lastTapAt && now - lastTapAt < TAP_CLICK_MS) {
            return;
        }
        if (petHintAt && now - petHintAt < PET_CONFIRM_MS) {
            petHintAt = 0;
            requestControl(false);
            return;
        }
        petHintAt = now;
        toast('clickAgainToRequest', '焦点在其他终端，再点一次获取焦点', PET_CONFIRM_MS);
    }

    function hideQueueCard() {
        queueState = null;
        clearTimeout(requestResetTimer);
        var card = document.getElementById(CARD_ID);
        if (card) setCardHidden(card, true);
    }

    function requestControl(takeNow: boolean) {
        if (role !== 'readonly') return;
        if (!takeNow && (queueState === 'queued' || queueState === 'confirming')) {
            showQueueCard(queueState, true);
            return;
        }
        if (!takeNow && queueState === 'requesting') return;
        if (!sendControl(takeNow ? 'take_now' : 'request')) {
            // No connection (server down, reconnecting): say so, the way
            // sending a message does, instead of doing nothing.
            toastText(window.t ? window.t('app.websocketNotConnected') : 'WebSocket未连接！', 4000);
            return;
        }
        requestCancelled = false;
        if (!queueState) {
            queueState = 'requesting';
            clearTimeout(requestResetTimer);
            // No answer at all (socket trouble): let the next click ask again.
            requestResetTimer = setTimeout(function () {
                if (queueState === 'requesting') queueState = null;
            }, REQUEST_RESET_MS);
        }
    }

    function cancelRequest() {
        requestCancelled = true;
        sendControl('cancel');
        hideQueueCard();
    }

    var DENIED_TEXT: Record<T.Denial, [string, string]> = {
        busy: ['deniedBusy', '对方终端正在进行任务，暂时不能切换'],
        declined: ['deniedDeclined', '对方暂不切换'],
        theater: ['deniedTheater', '对方正在进行小剧场，结束后再申请'],
        game: ['deniedGame', '对方正在进行小游戏，结束后再申请'],
        visit: ['deniedVisit', '对方正在串门，结束后再申请'],
        another_request: ['deniedAnotherRequest', '已有其他终端在申请，请稍后再试']
    };

    function onDenied(reason: T.Denial) {
        hideQueueCard();
        var text = DENIED_TEXT[reason] || DENIED_TEXT.declined;
        toast(text[0], text[1], 4000);
    }

    // ---- Child windows -------------------------------------------------------

    function isClosed(win: T.SettingsWindow) {
        try { return !win || !!win.closed; } catch (_) { return true; }
    }

    function windowsIn(table: T.WindowTable | undefined, out: T.SettingsWindow[]) {
        if (!table || typeof table !== 'object') return;
        Object.keys(table).forEach(function (key) {
            var win = table[key];
            if (win && typeof win === 'object' && win !== window && !isClosed(win) && out.indexOf(win) < 0) {
                out.push(win);
            }
        });
    }

    // Windows this page opened (three tables) plus one level below them;
    // children come first so they are closed before their opener.
    function collectChildWindows() {
        var tops: T.SettingsWindow[] = [];
        windowsIn(window._openedWindows, tops);
        windowsIn(window._openSettingsWindows, tops);
        if (window.live2dManager) windowsIn(window.live2dManager._openSettingsWindows, tops);
        var children: T.SettingsWindow[] = [];
        tops.forEach(function (win) {
            try {
                windowsIn(win._openedWindows, children);
                windowsIn(win._openSettingsWindows, children);
            } catch (_) { /* cross-origin */ }
        });
        return children.filter(function (win) { return tops.indexOf(win) < 0; }).concat(tops);
    }

    function isBusyWindow(win: T.SettingsWindow) {
        try {
            if (win._memoryImportInProgress) return true;
            return typeof win.isModelManagerSettingsWaiting === 'function' && !!win.isModelManagerSettingsWaiting();
        } catch (_) {
            return false;
        }
    }

    function modelManagerUnsaved(win: T.SettingsWindow) {
        try {
            if (win.hasUnsavedChanges !== true) return false;
            if (!win.document || !win.document.getElementById(MODEL_SAVE_BUTTON_ID)) return false;
            // Same check as the model manager's back button: unchanged settings are not unsaved.
            if (win._savedModelSnapshot && !win._modelManagerParameterEditedSinceSave
                    && typeof win.snapshotsEqual === 'function' && typeof win.captureSettingsSnapshot === 'function') {
                try {
                    if (win.snapshotsEqual(win._savedModelSnapshot, win.captureSettingsSnapshot())) return false;
                } catch (_) { /* treat as unsaved */ }
            }
            return true;
        } catch (_) {
            return false;
        }
    }

    function memoryUnsaved(win: T.SettingsWindow) {
        try {
            return win._memoryHasUnsavedChanges === true && typeof win.closeMemoryBrowser === 'function';
        } catch (_) {
            return false;
        }
    }

    function hasUnsavedEdits(win: T.SettingsWindow) {
        return memoryUnsaved(win) || modelManagerUnsaved(win);
    }

    // Closing the API key page or the character manager makes them send the
    // shutdown beacon; with --open-browser the server would quit. Swallow only
    // that one beacon; every other beacon goes through.
    function closeWindowQuietly(win: T.SettingsWindow) {
        try {
            var nav = win.navigator;
            var original: T.FilteredBeacon = nav && nav.sendBeacon;
            if (typeof original === 'function' && !original.__nekoShutdownFilter) {
                var filtered: T.FilteredBeacon = function (url: string | URL) {
                    try {
                        if (new URL(String(url), win.location.href).pathname === SHUTDOWN_BEACON_PATH) return true;
                    } catch (_) { /* pass through */ }
                    return original.apply(nav, arguments as T.ForwardedArgs<T.FilteredBeacon>);
                };
                filtered.__nekoShutdownFilter = true;
                nav.sendBeacon = filtered;
            }
        } catch (_) { /* cross-origin: close anyway */ }
        try { win.close(); } catch (_) { /* noop */ }
    }

    function tidyChildWindows(skipBusy: boolean) {
        collectChildWindows().forEach(function (win) {
            if (skipBusy && (isBusyWindow(win) || hasUnsavedEdits(win))) return;
            closeWindowQuietly(win);
        });
    }

    function delay(ms: number) {
        return new Promise<void>(function (resolve) { setTimeout(resolve, ms); });
    }

    async function resolveModelManager(win: T.SettingsWindow, check: HandoverCheck) {
        try { win.focus(); } catch (_) { /* noop */ }
        var save = false;
        try {
            save = await win.showConfirm!(
                tr('unsavedPrompt', '有其他终端申请焦点，有未保存的设置。保存后切换吗？'),
                tr('unsavedTitle', '切换终端'),
                { okText: tr('save', '保存并切换'), cancelText: tr('dontSave', '暂不切换') }
            );
        } catch (_) {
            save = false;
        }
        if (check.aborted || !save) return false;
        try { win.document.getElementById(MODEL_SAVE_BUTTON_ID)!.click(); } catch (_) { return false; }
        var deadline = Date.now() + SAVE_WAIT_MS;
        while (Date.now() < deadline) {
            await delay(POLL_MS);
            if (check.aborted || isClosed(win)) return false;
            if (!modelManagerUnsaved(win) && !isBusyWindow(win)) {
                closeWindowQuietly(win);
                return true;
            }
        }
        toast('saveFailed', '保存未完成，暂不切换', 4000);
        return false;
    }

    // The memory browser's own close path asks Save / Discard / Cancel.
    function resolveMemoryBrowser(win: T.SettingsWindow, check: HandoverCheck) {
        try { win.focus(); } catch (_) { /* noop */ }
        try { win.closeMemoryBrowser!(); } catch (_) { return Promise.resolve(false); }
        return new Promise<boolean>(function (resolve) {
            var dismissedPolls = 0;
            var timer = setInterval(function () {
                if (check.aborted) { clearInterval(timer); resolve(false); return; }
                if (isClosed(win)) { clearInterval(timer); resolve(true); return; }
                var dialogOpen = false;
                try {
                    var dialog = win.document.getElementById(MEMORY_DIALOG_ID);
                    dialogOpen = !!dialog && !dialog.hidden;
                } catch (_) { /* treat as dismissed */ }
                if (dialogOpen) { dismissedPolls = 0; return; }
                dismissedPolls += 1;
                if (dismissedPolls < 3) return;
                clearInterval(timer);
                // Dialog gone, window still open: Cancel / Esc keeps the edits.
                // Saved but the window could not close: nothing unsaved is left.
                resolve(!memoryUnsaved(win));
            }, POLL_MS);
        });
    }

    async function runCheck(check: HandoverCheck): Promise<T.CheckAnswer | null> {
        if (collectChildWindows().some(isBusyWindow)) return 'busy';
        // Collected again after each window: while one window asks, the user
        // may edit another one, and those edits must be asked about too before
        // the windows are closed. A resolved window is closed or has nothing
        // unsaved left, so this ends unless the user keeps editing.
        var confirming = false;
        for (;;) {
            var unsaved = collectChildWindows().filter(function (w) {
                return !isClosed(w) && hasUnsavedEdits(w);
            });
            if (!unsaved.length) break;
            // Another window may have started importing while the last one
            // asked: closing it now would cut the import short.
            if (collectChildWindows().some(isBusyWindow)) return 'busy';
            if (!confirming) {
                replyCheck(check, 'confirming');
                confirming = true;
            }
            var win = unsaved[0];
            var ok = memoryUnsaved(win)
                ? await resolveMemoryBrowser(win, check)
                : await resolveModelManager(win, check);
            if (check.aborted) return null;
            if (!ok) return 'declined';
        }
        if (check.phase === 'final') {
            if (collectChildWindows().some(isBusyWindow)) return 'busy';
            // A page this module does not know can refuse to close the
            // standard way (beforeunload, as the host's editor pages guard
            // unsaved edits and running tasks). The desktop app then keeps it
            // open without asking; a browser asks the user inside close()
            // itself, and that dialog blocks this page until it is answered.
            // So "confirming" goes out before any window is closed: the
            // backend then waits for the answer instead of taking the silence
            // for "ok". Windows that close at once answer "ok" right after.
            var closing = collectChildWindows();
            if (closing.length && !confirming) replyCheck(check, 'confirming');
            tidyChildWindows(false);
            var refused = await windowsStillOpen(closing, check);
            if (check.aborted) return null;
            if (refused.length) {
                try { refused[0].focus(); } catch (_) { /* noop */ }
                toast('childWindowRefused', '有窗口还有未保存的修改或正在进行的任务，处理后才能切换', 4000);
                return 'declined';
            }
        }
        return 'ok';
    }

    // Counted in polls, not by the clock: the first wait lasts as long as the
    // user takes to answer a browser's leave dialog.
    var CLOSE_POLLS = 10;
    var CLOSE_POLL_MS = 100;

    async function windowsStillOpen(windows: T.SettingsWindow[], check: HandoverCheck) {
        for (var polls = 0; ; polls += 1) {
            var open = windows.filter(function (win: T.SettingsWindow) { return !isClosed(win); });
            if (!open.length || check.aborted || polls >= CLOSE_POLLS) return open;
            await delay(CLOSE_POLL_MS);
        }
    }

    function replyCheck(check: HandoverCheck, answer: T.CheckAnswer) {
        sendControl('check_reply', { check_id: check.id, answer: answer });
    }

    function abortCheck() {
        if (activeCheck) activeCheck.aborted = true;
        activeCheck = null;
    }

    function onCheck(message: T.CheckFrame) {
        if (isShellChatWindow() || role !== 'controller') return;
        abortCheck();
        var check: HandoverCheck = { id: message.check_id, phase: message.phase, aborted: false };
        activeCheck = check;
        runCheck(check).then(function (answer) {
            if (check.aborted || !answer) return;
            if (activeCheck === check) activeCheck = null;
            replyCheck(check, answer);
        }, function (error: unknown) {
            console.warn('[terminal-control] handover check failed:', error);
            if (check.aborted) return;
            if (activeCheck === check) activeCheck = null;
            replyCheck(check, 'ok');
        });
    }

    function onCheckCancel(message: T.CancelFrame) {
        if (activeCheck && activeCheck.id === message.check_id) abortCheck();
    }

    // When the controller is idle (or the requester took control at once) the
    // switch follows within a second; announcing "after this turn" would only
    // flash. Show it only if the handover is still pending after a moment.
    var PENDING_TOAST_DELAY_MS = 1500;
    var HANDOVER_TOAST_REPEAT_MS = 4000;
    var pendingToastTimer: ReturnType<typeof setTimeout> | 0 = 0;

    function setHandoverPending(value: boolean) {
        if (!value) {
            clearTimeout(pendingToastTimer);
            pendingToastTimer = 0;
            hideHandoverCard();
        }
        if (handoverPending === value) return;
        handoverPending = value;
        notifyProactive();
    }

    function announceHandoverPending() {
        clearTimeout(pendingToastTimer);
        pendingToastTimer = setTimeout(showHandoverNotice, PENDING_TOAST_DELAY_MS);
    }

    function showHandoverNotice() {
        pendingToastTimer = 0;
        if (role !== 'controller' || !handoverPending) return;
        if (appState().isRecording) {
            // The microphone looks open, but the backend drops what is
            // said until the handover is done: say so for as long as it
            // lasts, not in a toast that is gone after a few seconds.
            if (fillCard('handover', tr('handoverBlocked', '即将交给其他终端'))) return;
            // The desktop pet window shows no card: repeat the toast until
            // the handover ends (setHandoverPending(false) clears the timer).
            toast('handoverBlocked', '即将交给其他终端', HANDOVER_TOAST_REPEAT_MS);
            pendingToastTimer = setTimeout(showHandoverNotice, HANDOVER_TOAST_REPEAT_MS);
            return;
        }
        toast('handoverPending', '有其他终端在等待，这一轮说完后将交出焦点', 4000);
    }

    function hideHandoverCard() {
        var card = document.getElementById(CARD_ID);
        if (card && card.getAttribute('data-mode') === 'handover') setCardHidden(card, true);
    }

    // ---- Role changes ----------------------------------------------------------

    function stopLocalInput() {
        var S = appState();
        // A microphone still starting (permission prompt, device opening) has
        // not set S.isRecording yet: cancel it, or it would start capturing
        // after the page is locked and the user could not turn it off.
        try {
            if (typeof window.invalidatePendingMicStart === 'function') window.invalidatePendingMicStart();
        } catch (_) { /* noop */ }
        try {
            if (typeof window.cancelPendingSessionStart === 'function') {
                window.cancelPendingSessionStart('Terminal became read-only');
            }
        } catch (_) { /* noop */ }
        try {
            if (S.isRecording && typeof window.stopRecording === 'function') window.stopRecording({ notifyServer: false });
        } catch (_) { /* noop */ }
        try { if (typeof window.teardownScreenSharing === 'function') window.teardownScreenSharing(); } catch (_) { /* noop */ }
        // A screen stream kept for proactive vision would stay open (and the
        // system keep showing the capture) with every button that stops it
        // locked: release it. This page picks its screen again once it gets
        // control back.
        try {
            var capture = S.screenCaptureStream;
            if (capture) {
                S.screenCaptureStream = null;
                S.screenCaptureStreamLastUsed = null;
                if (S.screenCaptureStreamIdleTimer) {
                    clearTimeout(S.screenCaptureStreamIdleTimer);
                    S.screenCaptureStreamIdleTimer = null;
                }
                if (typeof capture.getTracks === 'function') {
                    capture.getTracks().forEach(function (track: MediaStreamTrack) {
                        try { track.stop(); } catch (_) { /* noop */ }
                    });
                }
            }
        } catch (_) { /* noop */ }
        // A screenshot being cropped covers the page, and the lock would block
        // every way to close it: cancel it, which also stops its screen stream.
        try {
            if (window.appCrop && typeof window.appCrop.cancel === 'function') window.appCrop.cancel();
        } catch (_) { /* noop */ }
        try { if (typeof window.clearAudioQueue === 'function') window.clearAudioQueue(); } catch (_) { /* noop */ }
        S.isTextSessionActive = false;
        S.voiceChatActive = false;
        S.voiceStartPending = false;
        // A read-only terminal shows what the controller shows; a latch left by
        // our own session ending must not hide the mirrored replies.
        S.suppressAssistantStreamUntilNextSession = false;
        window.isMicStarting = false;
        // The voice session ended with the handover, but the backend does not
        // tell this page so: put the buttons back to idle the way a session
        // ended by the server does (session_ended_by_server, app-websocket.js).
        // The microphone button stays disabled while recording, and left so it
        // would ignore every click once control comes back. In goodbye mode the
        // buttons are the goodbye ones and stay as they are.
        var goodbye = false;
        try {
            goodbye = typeof window.isNekoGoodbyeModeActive === 'function' && !!window.isNekoGoodbyeModeActive();
        } catch (_) { /* treat as not in goodbye mode */ }
        var sessionControl = window.nekoSessionControl;
        if (sessionControl && typeof sessionControl.patch === 'function') {
            var demotePatch: T.SessionPatch = {
                mic: goodbye
                    ? { active: false, recording: false }
                    : { active: false, recording: false, disabled: false },
                screen: goodbye
                    ? { active: false }
                    : { active: false, disabled: true }
            };
            if (!goodbye) {
                // Disabled as session_ended_by_server leaves them, the session
                // buttons (goodbye / return) included: there is no session now.
                demotePatch.mute = { disabled: true };
                demotePatch.stop = { disabled: true };
                demotePatch.reset = { disabled: true };
                demotePatch.returnSession = { disabled: true };
            }
            sessionControl.patch(demotePatch, 'terminal-control-demote');
        }
        try {
            if (typeof window.syncVoiceChatComposerHidden === 'function') window.syncVoiceChatComposerHidden(false);
            if (typeof window.syncFloatingMicButtonState === 'function') window.syncFloatingMicButtonState(false);
            if (typeof window.syncFloatingScreenButtonState === 'function') window.syncFloatingScreenButtonState(false);
        } catch (_) { /* noop */ }
    }

    function hasModelHost() {
        return !isShellChatWindow() && typeof window.handleModelReload === 'function';
    }

    async function fetchModelKey() {
        var name = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
        var url = name ? '/api/config/page_config?lanlan_name=' + encodeURIComponent(name) : '/api/config/page_config';
        try {
            var response = await fetch(url);
            var data: T.PageConfig = await response.json();
            if (!data || !data.success) return null;
            // The look saved with the model too (VRM lighting, PNGTuber
            // settings): a change to it alone also needs the reload.
            return [data.model_type || '', data.live3d_sub_type || '', data.model_path || '',
                JSON.stringify(data.lighting || null), JSON.stringify(data.pngtuber || null)].join('|');
        } catch (_) {
            return null;
        }
    }

    // The model manager on the controller only notifies its own main page;
    // remember the model when locking and reload on promotion only if it changed.
    // The snapshot belongs to this read-only period: a promotion that comes
    // before its request returns waits for it instead of skipping the check.
    function snapshotModel() {
        if (!hasModelHost()) return;
        // An unverified model counts as unknown, so the next promotion reloads
        // even if the backend's model does not change in between.
        modelSnapshot = modelUnverified ? Promise.resolve(null) : fetchModelKey();
    }

    async function reloadModelIfChanged() {
        var pending = modelSnapshot;
        modelSnapshot = null;
        if (!pending || !hasModelHost()) return;
        var before = await pending;
        var now = role === 'controller' ? await fetchModelKey() : null;
        if (role !== 'controller') {
            // Locked again before the check ran: the page still shows the
            // model of this snapshot, so it is the one to compare next time.
            modelSnapshot = pending;
            return;
        }
        if (!now) {
            modelUnverified = true;
            return;
        }
        // Unverified: a reload still running when this page was locked again
        // failed afterwards, so the snapshot may hold a model never shown.
        if (now === before && !modelUnverified) return;
        // Changed, or the old model is unknown (its request failed): reload once.
        var name = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
        try {
            // Without throwOnError the helper reports a failure itself and
            // returns normally, which would clear the flag below.
            var reloaded = await window.handleModelReload(name, { throwOnError: true });
            // false: it joined a reload that failed, or was superseded by a
            // newer one. Neither shows this model for sure, so check again.
            modelUnverified = reloaded === false;
        } catch (error) {
            modelUnverified = true;
            console.warn('[terminal-control] model reload after gaining control failed:', error);
        }
    }

    function becomeReadonly() {
        var wasController = role !== 'readonly';
        role = 'readonly';
        actionTarget = null;
        notifyScopeChange();
        abortCheck();
        setHandoverPending(false);
        if (window.nekoReadonlyLock) window.nekoReadonlyLock.lock();
        relabelAll();
        watchButtons(true);
        if (!wasController) return;
        stopLocalInput();
        // Normally the final handover check already closed them; this covers a
        // handover we could not be asked about (for example after a reconnect).
        if (!isShellChatWindow()) tidyChildWindows(true);
        snapshotModel();
        toast('becameReadonly', '焦点在其他终端，此终端只读', 4000);
        notifyProactive();
    }

    function becomeController(alreadyGreeted: boolean) {
        if (role === 'controller') return;
        role = 'controller';
        if (actionScope()) notifyScopeChange();
        hideQueueCard();
        if (window.nekoReadonlyLock) window.nekoReadonlyLock.unlock();
        watchButtons(false);
        restoreLabels();
        if (!isShellChatWindow()) {
            // onopen's handshake was ignored while read-only; send it again
            // unless this connection was admitted as controller anyway.
            if (!alreadyGreeted && typeof window.nekoResendConnectHandshake === 'function') {
                try { window.nekoResendConnectHandshake(); } catch (error) {
                    console.warn('[terminal-control] handshake resend failed:', error);
                }
            }
            reloadModelIfChanged();
        }
        toast('gainedControl', '已获取焦点');
        notifyProactive();
    }

    function onRole(message: T.RoleFrame) {
        roleKnownOn = appState().socket || null;
        var waiters = roleWaiters;
        roleWaiters = [];
        waiters.forEach(function (settle) { settle(true); });
        if (typeof message.tid === 'string' && ID_PATTERN.test(message.tid)) {
            // A duplicated tab shares sessionStorage; the backend gave it a new tid.
            tid = message.tid;
            try { window.sessionStorage.setItem(TID_KEY, tid); } catch (_) { /* noop */ }
        }
        var greeted = syncPending;
        syncPending = false;
        if (message.role === 'readonly') becomeReadonly();
        else if (message.role === 'controller') becomeController(greeted);
    }

    function receive(message: T.TerminalFrame) {
        if (!message || typeof message !== 'object') return;
        switch (message.event) {
            case 'action_scope': {
                const socket = appState().socket;
                if (!socket || socket.readyState !== WebSocket.OPEN || isShellChatWindow()) break;
                // A formerly read-only tab may reconnect alone and receive
                // the new scope just before the role reply to its sync.
                if (role === 'readonly' && roleKnownOn === socket) break;
                if (typeof message.action_scope !== 'string' || !message.action_scope) break;
                if (actionTarget?.socket === socket && actionTarget.scope === message.action_scope) break;
                actionTarget = { socket, scope: message.action_scope };
                if (role === 'controller') notifyScopeChange();
                break;
            }
            case 'role':
                onRole(message);
                break;
            case 'check':
                onCheck(message);
                break;
            case 'check_cancel':
                onCheckCancel(message);
                break;
            case 'handover_pending':
                // Already known: the copy sent to a chat window opened later
                // reaches its pet window too, on the same connection.
                if (role !== 'controller' || handoverPending) break;
                setHandoverPending(true);
                announceHandoverPending();
                break;
            case 'handover_cleared':
                setHandoverPending(false);
                break;
            case 'queue':
                if (message.state === 'cancelled') {
                    // Withdrawn, here or in the other window of the desktop
                    // app (its card). A request asked again since is kept.
                    if (queueState === 'queued' || queueState === 'confirming') hideQueueCard();
                    // Frames come in order: whatever follows belongs to a new
                    // request, possibly asked in the other window.
                    requestCancelled = false;
                    break;
                }
                if (role === 'readonly' && !requestCancelled) {
                    showQueueCard(message.state === 'confirming' ? 'confirming' : 'queued');
                }
                break;
            case 'denied':
                // An answer already on its way to a request withdrawn here.
                // It ends that request (no cancel acknowledgement follows), so
                // what comes next belongs to a new one, maybe from the other window.
                if (requestCancelled) {
                    requestCancelled = false;
                    break;
                }
                onDenied(message.reason);
                break;
            default:
                break;
        }
    }

    // A reconnect keeps the read-only state (no unlock during the 3 s gap).
    // The new connection may have become the controller without any frame
    // (single terminal left), so a locked page asks for its role once.
    window.addEventListener('voice-input-socket-open', function () {
        if (actionTarget?.socket !== appState().socket) actionTarget = null;
        // A check or a handover belongs to the connection it came on. The old
        // one's close may have been skipped (a character switch replaces it
        // first), so clear them here too; the backend says them again on this
        // connection when they still apply.
        abortCheck();
        setHandoverPending(false);
        if (role !== 'readonly') {
            // Someone is waiting to know this connection's role (see
            // confirmRole): a plain sync is answered whatever the role.
            if (roleWaiters.length) sendControl('sync');
            // A shell chat window opened after its pet window was told it is
            // read-only never saw that frame: ask once. The backend answers
            // only a read-only connection, so a controller (and a single
            // terminal) gets nothing.
            else if (isShellChatWindow()) sendControl('sync', { initial: true });
            return;
        }
        // The backend forgot the queue place with the old socket, whose close
        // may have been skipped (a character switch replaces it first). A page
        // that is still queued is told so again on this connection.
        hideQueueCard();
        requestCancelled = false;
        syncPending = true;
        sendControl('sync');
    });
    window.addEventListener('neko:websocket-disconnected', function (event: Event & { detail?: { source?: string } }) {
        if (!event || !event.detail || event.detail.source !== 'socket_close') return;
        actionTarget = null;
        // The backend forgets checks, handover state and our queue place with the socket.
        abortCheck();
        setHandoverPending(false);
        hideQueueCard();
        syncPending = false;
    });
    // The chat bar moved (drag, another screen) or changed size: the card follows.
    ['resize', 'neko:desktop-compact-layout-change', 'neko:compact-surface-height-change'].forEach(function (type) {
        window.addEventListener(type, placeCard);
    });

    // Resolves true once the backend has said this connection's role, false
    // after ``timeoutMs`` without it (no connection yet). Asking costs one
    // "sync" frame, and only when nobody has said it on this connection.
    function confirmRole(timeoutMs?: number) {
        var socket = appState().socket;
        if (socket && socket === roleKnownOn) return Promise.resolve(true);
        return new Promise<boolean>(function (resolve) {
            var timer: ReturnType<typeof setTimeout> | 0 = 0;
            var settle = function (known: boolean) {
                if (!timer) return;
                clearTimeout(timer);
                timer = 0;
                var index = roleWaiters.indexOf(settle);
                if (index >= 0) roleWaiters.splice(index, 1);
                resolve(known);
            };
            timer = setTimeout(function () { settle(false); },
                timeoutMs! > 0 ? timeoutMs : ROLE_CONFIRM_DEFAULT_MS);
            roleWaiters.push(settle);
            // Not open yet: asked when it opens (voice-input-socket-open).
            sendControl('sync');
        });
    }

    // A page shares its composer state (voice, goodbye, cat chat) with its
    // other windows over BroadcastChannel. In a browser every page is a
    // terminal of its own, so a state stamped by another page is not this
    // one's. The desktop shell's windows are one terminal and keep sharing.
    function stampPage<M extends object>(message: M & T.PageStamp) {
        if (message && typeof message === 'object') message.terminal_pid = pid;
        return message;
    }

    function fromOtherTerminal(message: T.PageStamp) {
        if (window.__NEKO_MULTI_WINDOW__ === true) return false;
        var sender = message && message.terminal_pid;
        return typeof sender === 'string' && sender !== pid;
    }

    window.nekoTerminalControl = {
        urlQuery: urlQuery,
        actionScope: actionScope,
        stampPage: stampPage,
        fromOtherTerminal: fromOtherTerminal,
        receive: receive,
        isReadonly: function () { return role === 'readonly'; },
        isHandoverPending: function () { return handoverPending; },
        canExecuteSessionAction: canExecuteSessionAction,
        confirmRole: confirmRole,
        // Proactive chat: neither a read-only terminal nor a controller about
        // to hand over may lead.
        blocksProactive: function () { return role === 'readonly' || handoverPending; },
        requestControl: function () { requestControl(false); },
        showLockedPrompt: showLockedPrompt
    };
}
