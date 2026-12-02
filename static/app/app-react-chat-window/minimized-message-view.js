(function () {
    'use strict';

    function createView({ onGesture, onAction }) {
        const frame = document.createElement('section');
        frame.className = 'message-bubble-assistant neko-minimized-message-frame';
        frame.inert = true;
        frame.innerHTML = `
            <button class="icon-button neko-minimized-message-close" type="button"></button>
            <div class="neko-minimized-tasks" hidden></div>
            <div class="neko-minimized-message-copy" tabindex="0"><div class="message-block-text"></div></div>`;
        const tasksWrap = frame.querySelector('.neko-minimized-tasks');
        const copy = frame.querySelector('.neko-minimized-message-copy');
        const textBlock = copy.firstElementChild;
        const close = frame.querySelector('.neko-minimized-message-close');
        let messageKey;
        let lastTasksSignature = '';
        let visibilityAnimation;

        function emitAction(payload) {
            if (typeof onAction === 'function') {
                onAction(payload);
            }
        }

        function renderTasks(tasks, labels) {
            const list = Array.isArray(tasks) ? tasks.slice(0, 3) : [];
            const signature = JSON.stringify({ list, labels });
            if (signature === lastTasksSignature) return;
            lastTasksSignature = signature;
            tasksWrap.textContent = '';
            if (!list.length) {
                tasksWrap.hidden = true;
                frame.removeAttribute('data-has-tasks');
                return;
            }
            tasksWrap.hidden = false;
            frame.setAttribute('data-has-tasks', 'true');
            if (labels.tasksLabel) {
                const heading = document.createElement('div');
                heading.className = 'neko-minimized-tasks-heading';
                heading.textContent = labels.tasksLabel;
                tasksWrap.appendChild(heading);
            }
            list.forEach(item => {
                if (!item || typeof item !== 'object') return;
                const row = document.createElement('div');
                row.className = 'neko-minimized-task-item';
                const status = typeof item.status === 'string' ? item.status : 'running';
                row.dataset.status = status;

                const dot = document.createElement('span');
                dot.className = 'neko-minimized-task-dot';
                dot.dataset.status = status;
                dot.setAttribute('aria-hidden', 'true');
                row.appendChild(dot);

                const body = document.createElement('div');
                body.className = 'neko-minimized-task-body';
                const headline = document.createElement('div');
                headline.className = 'neko-minimized-task-headline';
                const fam = typeof item.familiar_title === 'string' ? item.familiar_title.trim() : '';
                const title = typeof item.title === 'string' ? item.title.trim() : '';
                const line = typeof item.line === 'string' ? item.line.trim() : '';
                const primaryText = [fam ? '[' + fam + ']' : '', title && title !== fam ? title : '', line].filter(Boolean).join(' · ');
                headline.textContent = primaryText || fam || title || item.id || '';
                headline.title = headline.textContent;
                body.appendChild(headline);
                row.appendChild(body);

                const actions = document.createElement('div');
                actions.className = 'neko-minimized-task-actions';
                if (status === 'waiting_user') {
                    const replyBtn = document.createElement('button');
                    replyBtn.type = 'button';
                    replyBtn.className = 'neko-minimized-task-btn neko-minimized-task-btn-primary';
                    replyBtn.dataset.previewAction = 'focus_chat';
                    replyBtn.textContent = labels.replyLabel || '回复';
                    replyBtn.addEventListener('click', event => {
                        event.stopPropagation();
                        emitAction({ kind: 'focus_chat', taskId: item.id ? String(item.id) : '' });
                    });
                    actions.appendChild(replyBtn);
                }
                const detailRef = item.detail_ref && typeof item.detail_ref === 'object' && item.detail_ref.page
                    ? item.detail_ref
                    : null;
                if (detailRef) {
                    const detailBtn = document.createElement('button');
                    detailBtn.type = 'button';
                    detailBtn.className = 'neko-minimized-task-btn';
                    detailBtn.dataset.previewAction = 'open_power_detail';
                    detailBtn.textContent = (labels.detailLabel || '详文') + ' ↗';
                    detailBtn.addEventListener('click', event => {
                        event.stopPropagation();
                        emitAction({ kind: 'open_power_detail', detailRef });
                    });
                    actions.appendChild(detailBtn);
                }
                if (actions.childNodes.length) {
                    row.appendChild(actions);
                }
                tasksWrap.appendChild(row);
            });
        }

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
                const tasksHeight = tasksWrap.hidden ? 0 : tasksWrap.offsetHeight;
                const copyHeight = copy.hidden ? 0 : textBlock.offsetHeight;
                return Math.min(parseFloat(style.maxHeight), Math.ceil(edgeHeight + tasksHeight + copyHeight));
            },
            observeLayout(onLayout) {
                const observer = new ResizeObserver(onLayout);
                observer.observe(tasksWrap);
                observer.observe(textBlock);
            },
            escape() {
                if (isOpen()) onGesture('dismiss');
            },
            update(next) {
                const safeNext = next && typeof next === 'object' ? next : {};
                renderTasks(safeNext.tasks_preview, {
                    replyLabel: safeNext.replyLabel || '',
                    detailLabel: safeNext.detailLabel || '',
                    tasksLabel: safeNext.tasksLabel || '',
                });
                const nextText = typeof safeNext.text === 'string' ? safeNext.text : '';
                const hasText = nextText.length > 0;
                copy.hidden = !hasText;
                frame.toggleAttribute('data-has-text', hasText);
                const scrollTop = messageKey === safeNext.key ? copy.scrollTop : 0;
                messageKey = safeNext.key;
                if (textBlock.textContent !== nextText) textBlock.textContent = nextText;
                copy.scrollTop = scrollTop;
                frame.setAttribute('aria-label', safeNext.chatLabel || '');
                close.setAttribute('aria-label', safeNext.closeLabel || '');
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
        const view = createView({
            onGesture: gesture => desktop.gesture(gesture),
            onAction: payload => {
                if (desktop && typeof desktop.action === 'function') {
                    desktop.action(payload);
                }
            },
        });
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
