import type { AppShellRegistry } from '@neko/shared-contracts';

type PreviewAction =
    | { kind: 'focus_chat'; taskId: string }
    | { kind: 'open_power_detail'; detailRef: { page: string } };
interface PreviewLabels {
    replyLabel?: string;
    detailLabel?: string;
    tasksLabel?: string;
    statusLabels?: Record<string, string> | null;
}
interface PreviewMessage extends PreviewLabels {
    key?: string;
    text?: string;
    tasks_preview?: unknown[];
    chatLabel?: string;
    closeLabel?: string;
    previewOpen?: boolean;
    dark?: boolean;
    previewSide: string;
    shadowInset?: number;
    tailOffset: number;
    openId: number;
    closeId?: number;
}
interface PreviewViewOptions {
    onGesture: (name: string) => void;
    onAction?: ((action: PreviewAction) => void) | null;
}
interface DesktopPreview {
    gesture(name: string, detail?: Record<string, number>): void;
    action?(action: PreviewAction): void;
    onMessage(listener: (message: PreviewMessage) => void): void;
}

declare const window: Window & {
    t?: (key: string) => string;
    createNekoMinimizedMessageView?: (options: PreviewViewOptions) => unknown;
    nekoMinimizedMessagePreview?: DesktopPreview;
};

export const MINIMIZED_MESSAGE_VIEW_DOMAIN = 'minimized-message-view' as const;

export function registerMinimizedMessageViewDomain(registry: AppShellRegistry): void {
    registry.registerDomain(MINIMIZED_MESSAGE_VIEW_DOMAIN, { init: initMinimizedMessageView });
}

export function initMinimizedMessageView(): void {
    function createView({ onGesture, onAction }: PreviewViewOptions) {
        const frame = document.createElement('section');
        frame.className = 'neko-minimized-message-frame';
        frame.inert = true;
        frame.innerHTML = `
            <button class="nk-winbtn neko-minimized-message-close" type="button"></button>
            <div class="neko-minimized-tasks" hidden></div>
            <div class="neko-minimized-message-copy" tabindex="0"><div class="message-block-text"></div></div>`;
        const tasksWrap = frame.querySelector<HTMLElement>('.neko-minimized-tasks')!;
        const copy = frame.querySelector<HTMLElement>('.neko-minimized-message-copy')!;
        const textBlock = copy.firstElementChild as HTMLElement;
        const close = frame.querySelector<HTMLButtonElement>('.neko-minimized-message-close')!;
        // 关闭叉走图标登记表（x）；登记表没加载时由样式表里的蒙版画（见 minimized-chat-message.css）
        if (window.NekoIcons && typeof window.NekoIcons.create === 'function') {
            close.appendChild(window.NekoIcons.create('x'));
        }
        let messageKey: string | undefined;
        let lastTasksSignature = '';
        let visibilityAnimation: Animation | undefined;

        const STATUS_FALLBACKS: Record<string, [string, string]> = {
            waiting_user: ['agent.taskHud.statusWaitingUser', '等你回话'],
            running: ['agent.taskHud.statusRunning', '运行中'],
            queued: ['agent.taskHud.statusQueued', '队列中'],
            completed: ['agent.taskHud.statusCompleted', '已完成'],
            failed: ['agent.taskHud.statusFailed', '失败'],
            blocked: ['agent.taskHud.statusBlocked', '卡住了'],
            cancelled: ['agent.taskHud.statusCancelled', '已取消'],
        };

        function resolveStatusLabel(status: string, labels: PreviewLabels) {
            if (labels && labels.statusLabels && typeof labels.statusLabels[status] === 'string' && labels.statusLabels[status].trim()) {
                return labels.statusLabels[status].trim();
            }
            const entry = STATUS_FALLBACKS[status];
            if (entry) {
                if (typeof window.t === 'function') {
                    try {
                        const translated = window.t(entry[0]);
                        if (typeof translated === 'string' && translated && translated !== entry[0]) return translated;
                    } catch (_) { /* ignore */ }
                }
                return entry[1];
            }
            return status;
        }

        function emitAction(payload: PreviewAction) {
            if (typeof onAction === 'function') {
                onAction(payload);
            }
        }

        function renderTasks(tasks: unknown, labels: PreviewLabels) {
            const list = Array.isArray(tasks) ? tasks.slice(0, 3) : [];
            const canAct = typeof onAction === 'function';
            const signature = JSON.stringify({ list, labels, canAct });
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
                const statusLabel = resolveStatusLabel(status, labels);
                row.dataset.status = status;

                const dot = document.createElement('span');
                dot.className = 'neko-minimized-task-dot';
                dot.dataset.status = status;
                dot.setAttribute('aria-hidden', 'true');
                row.appendChild(dot);

                const body = document.createElement('div');
                body.className = 'neko-minimized-task-body';
                const statusSr = document.createElement('span');
                statusSr.className = 'neko-minimized-task-status-sr';
                statusSr.textContent = statusLabel;
                body.appendChild(statusSr);
                const headline = document.createElement('div');
                headline.className = 'neko-minimized-task-headline';
                const fam = typeof item.familiar_title === 'string' ? item.familiar_title.trim() : '';
                const title = typeof item.title === 'string' ? item.title.trim() : '';
                const line = typeof item.line === 'string' ? item.line.trim() : '';
                const primaryText = [fam ? '[' + fam + ']' : '', title && title !== fam ? title : '', line].filter(Boolean).join(' · ');
                const displayHeadline = primaryText || fam || title || item.id || '';
                headline.textContent = displayHeadline;
                headline.title = displayHeadline;
                row.setAttribute('aria-label', [statusLabel, displayHeadline].filter(Boolean).join(' · '));
                body.appendChild(headline);
                row.appendChild(body);

                if (canAct) {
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
                        // 行尾「去外面看」的记号走图标登记表（external）；登记表没加载时退回字符
                        if (window.NekoIcons && typeof window.NekoIcons.create === 'function') {
                            detailBtn.textContent = labels.detailLabel || '详文';
                            detailBtn.appendChild(window.NekoIcons.create('external', { className: 'nk-icon--xs' }));
                        } else {
                            detailBtn.textContent = (labels.detailLabel || '详文') + ' ↗';
                        }
                        detailBtn.addEventListener('click', event => {
                            event.stopPropagation();
                            emitAction({ kind: 'open_power_detail', detailRef });
                        });
                        actions.appendChild(detailBtn);
                    }
                    if (actions.childNodes.length) {
                        row.appendChild(actions);
                    }
                }
                tasksWrap.appendChild(row);
            });
        }

        // A long message scrolls inside the bubble; fade its bottom edge until the end is reached
        // so a cut-off line reads as "there is more" instead of a clipped bubble.
        function syncCopyOverflow() {
            const hidden = copy.hidden ? 0 : copy.scrollHeight - copy.clientHeight;
            frame.toggleAttribute('data-copy-overflow', hidden > 1);
            frame.toggleAttribute('data-copy-at-end', hidden <= 1 || copy.scrollTop >= hidden - 1);
        }
        copy.addEventListener('scroll', syncCopyOverflow, { passive: true });

        function isOpen() {
            return frame.hasAttribute('data-preview-open');
        }

        function setOpen(open: boolean) {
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
            if (!frame.contains(event.relatedTarget as Node | null) && !frame.matches(':hover')) onGesture('leave');
        });

        return {
            frame,
            isOpen,
            setOpen,
            // tailOffset: where the tail should point, from the bubble's left outer edge.
            // Call it after the bubble has its final width: the far edge's distance is taken from it.
            setPlacement(side: string, tailOffset: number) {
                frame.dataset.previewSide = side;
                frame.style.setProperty('--message-tail-offset', tailOffset + 'px');
                frame.style.setProperty('--message-tail-offset-end', (frame.offsetWidth - tailOffset) + 'px');
            },
            // Shrink the bubble to its widest line. CSS alone keeps a wrapped (and balanced)
            // paragraph as wide as the max width, leaving a gap beside every line.
            fitWidth() {
                frame.style.removeProperty('--message-fit-inline-size');
                if (copy.hidden || !tasksWrap.hidden || typeof document.createRange !== 'function') return;
                const range = document.createRange();
                range.selectNodeContents(textBlock);
                // The open animation scales the frame; layout sizes are unscaled.
                const scale = frame.offsetWidth ? frame.getBoundingClientRect().width / frame.offsetWidth : 0;
                if (!(scale > 0)) return;
                let left = Infinity;
                let right = -Infinity;
                const lineTops = new Set();
                for (const rect of range.getClientRects()) {
                    if (!rect.width) continue;
                    left = Math.min(left, rect.left);
                    right = Math.max(right, rect.right);
                    lineTops.add(Math.round(rect.top / scale));
                }
                if (lineTops.size < 2) return;
                frame.style.setProperty('--message-fit-inline-size', Math.ceil((right - left) / scale) + 'px');
            },
            preferredHeight() {
                const style = getComputedStyle(frame);
                const edgeHeight = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom)
                    + parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
                const tasksHeight = tasksWrap.hidden ? 0 : tasksWrap.offsetHeight;
                const copyHeight = copy.hidden ? 0 : textBlock.offsetHeight;
                const rowGap = tasksHeight && copyHeight ? parseFloat(style.rowGap) || 0 : 0;
                const closeStyle = getComputedStyle(close);
                const closeHeight = close.offsetHeight + parseFloat(closeStyle.marginTop) + parseFloat(closeStyle.marginBottom);
                const contentHeight = Math.max(tasksHeight + rowGap + copyHeight, closeHeight || 0);
                // The desktop window caps the bubble at 100% of itself, which would cap the height
                // reported to the shell at the current window height; the shared cap lives in a variable.
                const maxHeight = parseFloat(style.getPropertyValue?.('--message-max-block-size')) || parseFloat(style.maxHeight);
                return Math.min(maxHeight, Math.ceil(edgeHeight + contentHeight));
            },
            syncCopyOverflow,
            observeLayout(onLayout: ResizeObserverCallback) {
                const observer = new ResizeObserver(onLayout);
                observer.observe(tasksWrap);
                observer.observe(textBlock);
            },
            escape() {
                if (isOpen()) onGesture('dismiss');
            },
            update(next: Partial<PreviewMessage>) {
                const safeNext: Partial<PreviewMessage> = next && typeof next === 'object' ? next : {};
                renderTasks(safeNext.tasks_preview, {
                    replyLabel: safeNext.replyLabel || '',
                    detailLabel: safeNext.detailLabel || '',
                    tasksLabel: safeNext.tasksLabel || '',
                    statusLabels: safeNext.statusLabels && typeof safeNext.statusLabels === 'object' ? safeNext.statusLabels : null,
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
        let previewSide = 'above';
        let tailOffset = 0;
        // The shell gives the window a fixed width; the bubble sits inside it at its own width,
        // shifted so the tail lands on the ball (tailOffset is measured from the content edge).
        function placeInWindow() {
            const body = document.body;
            const bodyStyle = getComputedStyle(body);
            const available = body.clientWidth - parseFloat(bodyStyle.paddingLeft) - parseFloat(bodyStyle.paddingRight);
            const width = view.frame.offsetWidth;
            const left = Math.max(0, Math.min(tailOffset - width / 2, available - width));
            view.frame.style.marginInlineStart = left + 'px';
            view.setPlacement(previewSide, tailOffset - left);
        }
        function reportLayout() {
            if (!hasMessage) return;
            view.fitWidth();
            placeInWindow();
            view.syncCopyOverflow();
            const height = view.preferredHeight();
            if (height === lastHeight) return;
            lastHeight = height;
            desktop!.gesture('layout', { height });
        }
        const canDispatchActions = typeof desktop.action === 'function';
        const view = createView({
            onGesture: gesture => desktop.gesture(gesture),
            onAction: canDispatchActions ? payload => desktop.action!(payload) : null,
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
            previewSide = message.previewSide;
            tailOffset = Number.isFinite(message.tailOffset) ? message.tailOffset : 0;
            view.setPlacement(previewSide, tailOffset);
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
        // The shell resizes the window to the reported height; the visible part of a long message changes with it.
        window.addEventListener('resize', () => view.syncCopyOverflow());
        window.addEventListener('keydown', event => { if (event.key === 'Escape') view.escape(); });
        window.addEventListener('blur', () => {
            if (!document.hasFocus()) desktop.gesture('blur');
        });
    }
}
