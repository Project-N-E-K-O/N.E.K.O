/**
 * Read-only terminal page lock.
 *
 * When several terminals (tabs, /chat_full, the desktop shell) are connected
 * to the same character, only one controls input; the others are read-only.
 * A read-only terminal locks the whole page with one mechanism instead of
 * per-entry rules: capture-phase listeners on `window` cancel every user
 * action whose target is not on a tiny allow list, so buttons, settings and
 * plugin UI added upstream later are locked too.
 *
 * Loaded as the first script in <head> so its listeners run before every
 * other capture listener on `window`. Until lock() is called (only after the
 * backend says "read-only") every listener returns immediately, and fetch /
 * XMLHttpRequest / sendBeacon stay the original functions: a single terminal
 * behaves exactly as before. The same holds for the capture calls
 * (getUserMedia / getDisplayMedia), refused only while locked, and for
 * showAlert / HTMLDialogElement.showModal, changed only while locked.
 *
 * Exposes window.nekoReadonlyLock = { lock, unlock, isLocked }.
 */
import type * as T from './terminal-types';
import type { FoundationWindow } from './window';

declare const window: FoundationWindow;

export function initAppReadonlyLock(): void {
    if (window.nekoReadonlyLock) return;

    var LOCK_CLASS = 'neko-readonly-locked';
    var ALLOW_ATTR = 'data-neko-readonly-allow';
    // The input-area buttons become "get control" while read-only; the
    // terminal-control module handles their clicks. Matched by selector so
    // the React chat bundle does not need rebuilding.
    var ALLOW_SELECTOR = '[' + ALLOW_ATTR + '], #textSendButton, [id$="-btn-mic"], '
        + '.send-button-circle, [data-compact-hit-region-id="input:tool-toggle"], '
        // Startup notices (changelog, notices, survey) cover the page until
        // closed, so closing one is allowed. What that sends the server is
        // still blocked below; a notice remembered as seen in this browser's
        // storage stays closed on the other pages too. The survey allows only
        // its skip button: answers would be lost to the blocked submit.
        + '#prominent-notice-overlay, #survey-modal-overlay button[type="button"]';
    // A confirm / alert dialog already open when the page locks covers it the
    // same way; answering it is local too. Only those are allowed (marked in
    // lock()), and alerts opened later (see the dialog guard below); any other
    // dialog opened later stays locked like everything else.
    var DIALOG_SELECTOR = '.modal-overlay';
    // Chat history: scroll, select and copy text, but no clicks.
    var HISTORY_SELECTOR = '.message-list, .message-list-shell, #chatContainer, #chat-container';
    var BLOCKED_EVENTS = [
        'pointerdown', 'mousedown', 'touchstart', 'click', 'dblclick', 'contextmenu',
        'keydown', 'beforeinput', 'paste', 'drop', 'dragstart', 'submit', 'wheel'
    ];
    var HISTORY_PASS_EVENTS: Record<string, boolean> = { wheel: true, pointerdown: true, mousedown: true, touchstart: true };
    var TOAST_INTERVAL_MS = 4000;

    var locked = false;
    var allowedDialogs: Element[] = [];
    var lastToastAt = 0;
    var styleInstalled = false;
    var originals: T.WriteOriginals | null = null;
    var loggedBlockedWrites: Record<string, boolean> = Object.create(null);

    function closestMatch(target: EventTarget | null, selector: string) {
        var node = target as Element | null;
        if (node && node.nodeType !== 1) node = node.parentElement;
        if (!node || typeof node.closest !== 'function') return null;
        try { return node.closest(selector); } catch (_) { return null; }
    }

    function isAllowedKey(event: T.InputEvent) {
        var key = event.key || '';
        var mod = event.ctrlKey || event.metaKey;
        if (mod && (key === 'c' || key === 'C' || key === 'Insert')) return true; // copy
        if (key === 'F5' || (mod && (key === 'r' || key === 'R'))) return true; // reload
        if (key === 'F12' || (mod && event.shiftKey && (key === 'i' || key === 'I'))) return true; // devtools
        // Moving focus, so keyboard users can reach the "get control" button.
        // Typing, pasting and activating anything else stay blocked.
        if (key === 'Tab' && !mod && !event.altKey) return true;
        return false;
    }

    function showLockedHint(event: T.InputEvent) {
        var eventType = event.type;
        // The terminal-control module shows a card with a "get control" button
        // (in the desktop pet window: a hint, and a second click asks).
        var control = window.nekoTerminalControl;
        if (control && typeof control.showLockedPrompt === 'function') {
            // false: left to this toast.
            try { if (control.showLockedPrompt(eventType, event) !== false) return; } catch (_) { /* fall back to the toast */ }
        }
        var now = Date.now();
        if (now - lastToastAt < TOAST_INTERVAL_MS) return;
        lastToastAt = now;
        var text = (typeof window.t === 'function')
            ? window.t('terminalControl.lockedHint', { defaultValue: '可通过语音按钮或聊天栏获取焦点' })
            : '可通过语音按钮或聊天栏获取焦点';
        if (typeof window.showStatusToast === 'function') {
            try { window.showStatusToast(text, 2500); } catch (_) { /* noop */ }
        }
    }

    function onUserEvent(event: T.InputEvent) {
        if (!locked) return;
        var target = event.target;
        if (closestMatch(target, ALLOW_SELECTOR)) return;
        if (event.type === 'keydown' && isAllowedKey(event)) return;
        if (HISTORY_PASS_EVENTS[event.type] && closestMatch(target, HISTORY_SELECTOR)) return;
        if (event.cancelable) event.preventDefault();
        event.stopImmediatePropagation();
        if (event.type === 'click' || event.type === 'keydown' || event.type === 'touchstart') {
            showLockedHint(event);
        }
    }

    BLOCKED_EVENTS.forEach(function (type) {
        var passiveSensitive = type === 'touchstart' || type === 'wheel';
        window.addEventListener(type, onUserEvent, passiveSensitive
            ? { capture: true, passive: false }
            : true);
    });

    function installStyle() {
        if (styleInstalled) return;
        styleInstalled = true;
        var style = document.createElement('style');
        style.id = 'neko-readonly-lock-style';
        // iframes (plugin cards, plugin views) do not bubble their events to
        // this window; turning off their pointer events locks them all.
        style.textContent = 'html.' + LOCK_CLASS + ' iframe { pointer-events: none !important; }';
        (document.head || document.documentElement).appendChild(style);
    }

    // ---- Write-request guard (second line of defence) --------------------
    // The lock only stops user actions. Requests the page sends on its own
    // (playtime reports, activity signals, requests triggered by copied
    // messages) would still write to the shared backend, so while locked
    // same-origin requests other than GET/HEAD fail like a network error.

    // POSTs that only compute and write nothing. Subtitle translation (its
    // result is cached): a read-only page shows the controller's subtitles.
    var COMPUTE_ONLY_PATHS = ['/api/translate'];

    function isSameOriginWrite(method: string, url: string | URL | Request) {
        var m = String(method || 'GET').toUpperCase();
        if (m === 'GET' || m === 'HEAD') return false;
        try {
            var target = new URL(String(url), window.location.href);
            return target.origin === window.location.origin
                && COMPUTE_ONLY_PATHS.indexOf(target.pathname) === -1;
        } catch (_) {
            return false;
        }
    }

    function noteBlockedWrite(method: string, url: string | URL | Request) {
        var path = String(url);
        try { path = new URL(path, window.location.href).pathname; } catch (_) { /* keep raw */ }
        var key = String(method || '').toUpperCase() + ' ' + path;
        if (loggedBlockedWrites[key]) return;
        loggedBlockedWrites[key] = true;
        console.info('[readonly-terminal] blocked write request while read-only:', key);
    }

    function installWriteGuard() {
        if (originals) return;
        originals = {
            fetch: window.fetch,
            xhrOpen: window.XMLHttpRequest && window.XMLHttpRequest.prototype.open,
            xhrSend: window.XMLHttpRequest && window.XMLHttpRequest.prototype.send,
            sendBeacon: navigator.sendBeacon
        };
        if (typeof originals.fetch === 'function') {
            window.fetch = function (input, init) {
                var method = (init && init.method) || (input && typeof input === 'object' && 'method' in input && input.method) || 'GET';
                var url = (input && typeof input === 'object' && 'url' in input) ? input.url : input;
                if (isSameOriginWrite(method, url)) {
                    noteBlockedWrite(method, url);
                    return Promise.reject(new TypeError('Failed to fetch (read-only terminal)'));
                }
                return originals!.fetch.apply(this, arguments as T.ForwardedArgs<Window['fetch']>);
            };
        }
        if (originals.xhrOpen && originals.xhrSend) {
            window.XMLHttpRequest.prototype.open = function (this: T.GuardedRequest, method: string, url: string | URL | Request) {
                this.__nekoReadonlyRequest = { method: method, url: url };
                return originals!.xhrOpen!.apply(this, arguments as T.ForwardedArgs<XMLHttpRequest['open']>);
            };
            window.XMLHttpRequest.prototype.send = function (this: T.GuardedRequest) {
                var request = this.__nekoReadonlyRequest;
                if (request && isSameOriginWrite(request.method, request.url)) {
                    noteBlockedWrite(request.method, request.url);
                    var xhr = this;
                    setTimeout(function () {
                        try { xhr.dispatchEvent(new Event('error')); } catch (_) { /* noop */ }
                        try { xhr.dispatchEvent(new Event('loadend')); } catch (_) { /* noop */ }
                    }, 0);
                    return undefined;
                }
                return originals!.xhrSend!.apply(this, arguments as T.ForwardedArgs<XMLHttpRequest['send']>);
            };
        }
        if (typeof originals.sendBeacon === 'function') {
            navigator.sendBeacon = function (url) {
                if (isSameOriginWrite('POST', url)) {
                    noteBlockedWrite('BEACON', url);
                    return false;
                }
                return originals!.sendBeacon.apply(navigator, arguments as T.ForwardedArgs<Navigator['sendBeacon']>);
            };
        }
    }

    function removeWriteGuard() {
        if (!originals) return;
        if (typeof originals.fetch === 'function') window.fetch = originals.fetch;
        if (originals.xhrOpen) window.XMLHttpRequest.prototype.open = originals.xhrOpen;
        if (originals.xhrSend) window.XMLHttpRequest.prototype.send = originals.xhrSend;
        if (typeof originals.sendBeacon === 'function') navigator.sendBeacon = originals.sendBeacon;
        originals = null;
    }

    // ---- Capture guard ----------------------------------------------------
    // Microphone, camera and screen capture all start at these two calls, so
    // while locked no feature, present or added later, starts one: the call
    // fails as if the user had refused permission, a case callers already
    // handle. A capture asked for before the page locked is left to the code
    // that asked for it (the screen share checks the role when it arrives).

    var CAPTURE_CALLS: T.CaptureName[] = ['getUserMedia', 'getDisplayMedia'];
    var captureOriginals: T.CaptureOriginals | null = null;

    function refusedCapture() {
        try {
            return new DOMException('Read-only terminal', 'NotAllowedError');
        } catch (_) {
            var error = new Error('Read-only terminal');
            error.name = 'NotAllowedError';
            return error;
        }
    }

    function installCaptureGuard() {
        var devices: Partial<MediaDevices> = navigator.mediaDevices;
        if (captureOriginals || !devices) return;
        const installed: T.CaptureOriginals = {};
        captureOriginals = installed;
        CAPTURE_CALLS.forEach(function (name) {
            if (typeof devices[name] !== 'function') return;
            installed[name] = {
                fn: devices[name],
                own: Object.prototype.hasOwnProperty.call(devices, name)
            };
            devices[name] = function () {
                if (!loggedBlockedWrites['capture ' + name]) {
                    loggedBlockedWrites['capture ' + name] = true;
                    console.info('[readonly-terminal] refused capture while read-only:', name);
                }
                return Promise.reject(refusedCapture());
            };
        });
    }

    function removeCaptureGuard() {
        if (!captureOriginals) return;
        var devices: Partial<MediaDevices> = navigator.mediaDevices;
        const installed = captureOriginals;
        (Object.keys(installed) as T.CaptureName[]).forEach(function (name) {
            var original = installed[name]!;
            try {
                if (original.own) devices[name] = original.fn;
                else delete devices[name];
            } catch (_) { /* noop */ }
        });
        captureOriginals = null;
    }

    // ---- Dialogs opened while locked ---------------------------------------
    // An alert opened while locked (a notice from a copied message) only
    // tells something: closing it answers nothing, so it can be closed like
    // the dialogs already open at lock time. Confirm and prompt dialogs opened
    // later stay locked: their answer may change settings.
    // A decision prompt (autostart, screen-sharing suggestion) prepared while
    // the page had control can arrive after it lost it. It keeps Tab inside
    // itself and cannot be closed, so a keyboard could not reach the card: it
    // opens once the page has control again.
    // A native <dialog> opened with showModal() makes the rest of the page
    // inert, card included, and its own buttons are locked: one asked for
    // while locked opens once the page has control again.

    var dialogOriginals: T.DialogOriginals | null = null;
    var deferredModals: HTMLDialogElement[] = [];
    var deferredPrompts: Array<() => void> = [];

    function openDialogOverlays(): HTMLElement[] {
        try {
            return Array.prototype.slice.call(document.querySelectorAll(DIALOG_SELECTOR));
        } catch (_) {
            return [];
        }
    }

    function allowDialog(overlay: HTMLElement) {
        if (overlay.hasAttribute(ALLOW_ATTR)) return;
        overlay.setAttribute(ALLOW_ATTR, '');
        allowedDialogs.push(overlay);
    }

    function installDialogGuard() {
        if (dialogOriginals) return;
        dialogOriginals = {};
        var showAlert = window.showAlert;
        if (typeof showAlert === 'function') {
            dialogOriginals.showAlert = { fn: showAlert, own: Object.prototype.hasOwnProperty.call(window, 'showAlert') };
            window.showAlert = function () {
                var before = openDialogOverlays();
                var result = showAlert!.apply(this, arguments as T.ForwardedArgs<NonNullable<T.TerminalGlobals['showAlert']>>);
                openDialogOverlays().forEach(function (overlay) {
                    if (before.indexOf(overlay) === -1) allowDialog(overlay);
                });
                return result;
            };
        }
        var showDecisionPrompt = window.showDecisionPrompt;
        if (typeof showDecisionPrompt === 'function') {
            dialogOriginals.showDecisionPrompt = {
                fn: showDecisionPrompt,
                own: Object.prototype.hasOwnProperty.call(window, 'showDecisionPrompt')
            };
            window.showDecisionPrompt = function () {
                var self = this;
                var args = arguments as T.ForwardedArgs<NonNullable<T.TerminalGlobals['showDecisionPrompt']>>;
                return new Promise(function (resolve, reject) {
                    deferredPrompts.push(function () {
                        try { resolve(showDecisionPrompt!.apply(self, args)); } catch (error) { reject(error); }
                    });
                });
            };
        }
        var proto = window.HTMLDialogElement && window.HTMLDialogElement.prototype;
        if (proto && typeof proto.showModal === 'function' && typeof proto.close === 'function') {
            var close = proto.close;
            dialogOriginals.dialog = { proto: proto, showModal: proto.showModal, close: close };
            proto.showModal = function () {
                if (deferredModals.indexOf(this) === -1) deferredModals.push(this);
            };
            proto.close = function () {
                // Given up before it opened: it must not open later.
                var index = deferredModals.indexOf(this);
                if (index !== -1) deferredModals.splice(index, 1);
                return close.apply(this, arguments as T.ForwardedArgs<HTMLDialogElement['close']>);
            };
        }
    }

    function removeDialogGuard() {
        if (!dialogOriginals) return;
        var saved = dialogOriginals;
        dialogOriginals = null;
        if (saved.showAlert) {
            try {
                if (saved.showAlert.own) window.showAlert = saved.showAlert.fn;
                else delete window.showAlert;
            } catch (_) { /* noop */ }
        }
        if (saved.showDecisionPrompt) {
            try {
                if (saved.showDecisionPrompt.own) window.showDecisionPrompt = saved.showDecisionPrompt.fn;
                else delete window.showDecisionPrompt;
            } catch (_) { /* noop */ }
        }
        if (saved.dialog) {
            saved.dialog.proto.showModal = saved.dialog.showModal;
            saved.dialog.proto.close = saved.dialog.close;
        }
        var pending = deferredModals;
        deferredModals = [];
        pending.forEach(function (dialog) {
            if (!dialog.isConnected || dialog.open) return;
            try { dialog.showModal(); } catch (_) { /* noop */ }
        });
        var prompts = deferredPrompts;
        deferredPrompts = [];
        prompts.forEach(function (open) { open(); });
    }

    function lock() {
        if (locked) return;
        locked = true;
        installStyle();
        document.documentElement.classList.add(LOCK_CLASS);
        // A focused input could still receive IME composition text.
        try {
            var active = document.activeElement as HTMLElement | null;
            if (active && active !== document.body && typeof active.blur === 'function') active.blur();
        } catch (_) { /* noop */ }
        allowOpenDialogs();
        closeNativeDialogs();
        installWriteGuard();
        installCaptureGuard();
        installDialogGuard();
    }

    function unlock() {
        if (!locked) return;
        locked = false;
        document.documentElement.classList.remove(LOCK_CLASS);
        allowedDialogs.forEach(function (overlay) {
            try { overlay.removeAttribute(ALLOW_ATTR); } catch (_) { /* noop */ }
        });
        allowedDialogs = [];
        removeWriteGuard();
        removeCaptureGuard();
        removeDialogGuard();
    }

    function allowOpenDialogs() {
        openDialogOverlays().forEach(allowDialog);
    }

    // A native <dialog> opened with showModal() sits in the browser's top
    // layer above the card and makes the rest of the page inert, so a locked
    // page could only be reloaded. The ones on these pages (profile sync,
    // chat sync settings) only clean up locally on close: close them.
    function closeNativeDialogs() {
        try {
            Array.prototype.forEach.call(document.querySelectorAll('dialog[open]'), function (dialog: HTMLDialogElement) {
                try { dialog.close(); } catch (_) { /* noop */ }
            });
        } catch (_) { /* noop */ }
    }

    window.nekoReadonlyLock = {
        lock: lock,
        unlock: unlock,
        isLocked: function () { return locked; }
    };
}
