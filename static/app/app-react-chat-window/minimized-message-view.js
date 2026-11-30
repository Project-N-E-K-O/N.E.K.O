(function () {
    'use strict';

    function createView({ onGesture }) {
        const frame = document.createElement('section');
        frame.className = 'message-bubble-assistant neko-minimized-message-frame';
        frame.inert = true;
        frame.innerHTML = `
            <button class="icon-button neko-minimized-message-close" type="button"></button>
            <div class="neko-minimized-message-copy" tabindex="0"><div class="message-block-text"></div></div>`;
        const copy = frame.querySelector('.neko-minimized-message-copy');
        const textBlock = copy.firstElementChild;
        const close = frame.querySelector('.neko-minimized-message-close');
        let messageKey;
        let visibilityAnimation;

        function isOpen() {
            return frame.hasAttribute('data-preview-open');
        }

        function setOpen(open) {
            if (open === isOpen()) return Promise.resolve(false);
            const style = getComputedStyle(frame);
            const start = { opacity: style.opacity, transform: style.transform };
            visibilityAnimation?.cancel();
            frame.toggleAttribute('data-preview-open', open);
            frame.inert = !open;
            if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return Promise.resolve(true);
            const end = { opacity: style.opacity, transform: style.transform };
            visibilityAnimation = frame.animate([start, end], {
                duration: open ? 110 : 90,
                easing: open ? 'cubic-bezier(0.16, 1, 0.3, 1)' : 'cubic-bezier(0.3, 0.3, 0.6, 1)',
            });
            return visibilityAnimation.finished.then(() => true, () => false);
        }

        close.addEventListener('click', () => onGesture('dismiss'));
        frame.addEventListener('pointerenter', event => {
            if (event.pointerType === 'mouse') onGesture('hover');
        });
        frame.addEventListener('pointerleave', event => {
            if (event.pointerType === 'mouse' && !frame.contains(document.activeElement)) onGesture('leave');
        });
        frame.addEventListener('focusin', () => onGesture('hover'));
        frame.addEventListener('focusout', event => {
            if (!frame.contains(event.relatedTarget) && !frame.matches(':hover')) onGesture('leave');
        });

        return {
            frame,
            isOpen,
            setOpen,
            setPlacement(side, tailOffset) {
                frame.dataset.previewSide = side;
                frame.style.setProperty('--message-tail-offset', tailOffset + 'px');
            },
            preferredHeight() {
                const style = getComputedStyle(frame);
                const edgeHeight = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom)
                    + parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
                return Math.min(parseFloat(style.maxHeight), Math.ceil(edgeHeight + textBlock.offsetHeight));
            },
            observeLayout(onLayout) {
                const observer = new ResizeObserver(onLayout);
                observer.observe(textBlock);
            },
            escape() {
                if (isOpen()) onGesture('dismiss');
            },
            update(next) {
                const scrollTop = messageKey === next.key ? copy.scrollTop : 0;
                messageKey = next.key;
                if (textBlock.textContent !== next.text) textBlock.textContent = next.text;
                copy.scrollTop = scrollTop;
                frame.setAttribute('aria-label', next.chatLabel);
                close.setAttribute('aria-label', next.closeLabel);
            },
        };
    }

    window.createNekoMinimizedMessageView = createView;

    const desktop = window.nekoMinimizedMessagePreview;
    if (desktop) {
        let hasMessage = false;
        let lastHeight = 0;
        let pendingOpenId = 0;
        function reportLayout() {
            if (!hasMessage) return;
            const height = view.preferredHeight();
            if (height === lastHeight) return;
            lastHeight = height;
            desktop.gesture('layout', { height });
        }
        const view = createView({ onGesture: gesture => desktop.gesture(gesture) });
        document.body.appendChild(view.frame);
        view.observeLayout(reportLayout);
        desktop.onMessage(message => {
            const open = message.previewOpen !== false;
            document.documentElement.dataset.theme = message.dark ? 'dark' : 'light';
            document.body.dataset.previewSide = message.previewSide;
            if (Number.isFinite(message.shadowInset)) {
                document.body.style.setProperty('--message-preview-shadow-inset', message.shadowInset + 'px');
            }
            view.setPlacement(message.previewSide, message.tailOffset);
            view.update(message);
            hasMessage = true;
            reportLayout();
            if (open !== view.isOpen()) {
                void view.setOpen(open).then(finished => {
                    if (finished && message.closeId) desktop.gesture('closed', { closeId: message.closeId });
                });
            }
            const openId = open ? message.openId : 0;
            if (openId === pendingOpenId) return;
            pendingOpenId = openId;
            if (openId) {
                requestAnimationFrame(() => {
                    if (pendingOpenId === openId && view.isOpen()) desktop.gesture('present', { openId });
                });
            }
        });
        window.addEventListener('keydown', event => { if (event.key === 'Escape') view.escape(); });
        window.addEventListener('blur', () => {
            if (!document.hasFocus()) desktop.gesture('blur');
        });
    }
})();
