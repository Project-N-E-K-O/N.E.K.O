import type { AppShellRegistry } from '@neko/shared-contracts';
import { createYarnThread, THREAD_FEEL, type YarnThread } from './minimized-yarn-thread';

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
interface PreviewBall {
    /** The ball's picture, when this page draws the ball; it turns while the yarn runs. */
    picture?: HTMLElement | null;
    /** The unread star is on its shoulder. */
    unread?: boolean;
    /** A helper's mark (a question, a paw...) is on its top right. */
    marked?: boolean;
}
interface PreviewViewOptions {
    onGesture: (name: string) => void;
    onAction?: ((action: PreviewAction) => void) | null;
    getBall?: (() => PreviewBall) | null;
}
interface WordSplitter {
    segment(text: string): Iterable<{ segment: string; isWordLike?: boolean }>;
}
interface PreviewPlacement {
    /** Center of the ball, from the bubble's top left corner. Without it the ball is taken to sit right beside the bubble. */
    ballX?: number;
    ballY?: number;
    ballRadius?: number;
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
    function createView({ onGesture, onAction, getBall }: PreviewViewOptions) {
        const frame = document.createElement('section');
        frame.className = 'neko-minimized-message-frame';
        frame.inert = true;
        // The frame itself is clear: it holds the glass cards (her words, her helpers) and keeps room for the
        // yarn that ties them to the ball, so every host can keep measuring this one box.
        frame.innerHTML = `
            <div class="neko-minimized-pack">
                <div class="neko-minimized-card neko-minimized-card-copy">
                    <div class="neko-minimized-message-copy" tabindex="0"><div class="message-block-text"></div></div>
                    <i class="neko-minimized-scroll-thumb" aria-hidden="true"></i>
                </div>
                <div class="neko-minimized-card neko-minimized-card-tasks">
                    <div class="neko-minimized-tasks" role="group" hidden></div>
                </div>
                <button class="nk-winbtn neko-minimized-message-close" type="button"></button>
            </div>`;
        const pack = frame.querySelector<HTMLElement>('.neko-minimized-pack');
        const copyCard = frame.querySelector<HTMLElement>('.neko-minimized-card-copy');
        const tasksCard = frame.querySelector<HTMLElement>('.neko-minimized-card-tasks');
        const thumb = frame.querySelector<HTMLElement>('.neko-minimized-scroll-thumb');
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
        let thread: YarnThread | null = null;
        if (pack && typeof document.createElementNS === 'function') thread = createYarnThread(frame, pack);
        // Placing the bubble again where it already is must not cut the yarn's motion short.
        let arrangedAs = '';
        // While it moves the text is scaled and tilted and cannot be measured; measure again once it is still.
        let fittedFor = '';
        let fitPostponed = false;
        let onLayoutChange: (() => void) | null = null;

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

        // The marks the task panel hangs on her helpers (static/css/agent-task-hud.css): a question, a paw, an exclamation.
        function createMark(status: string) {
            const mark = document.createElement('span');
            mark.className = 'neko-minimized-task-mark';
            mark.dataset.status = status;
            mark.setAttribute('aria-hidden', 'true');
            const glyph = status === 'waiting_user' ? 'question'
                : status === 'failed' || status === 'blocked' ? 'exclaim'
                    : status === 'cancelled' ? 'x' : '';
            if (glyph && window.NekoIcons && typeof window.NekoIcons.create === 'function') {
                mark.appendChild(window.NekoIcons.create(glyph, { className: 'nk-icon--bold' }));
            } else if (glyph) {
                // Linux 的预览窗口只加载两个脚本，没有图标登记表：退回字符
                mark.textContent = glyph === 'question' ? '?' : glyph === 'exclaim' ? '!' : '×';
            }
            return mark;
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
            if (labels.tasksLabel) tasksWrap.setAttribute('aria-label', labels.tasksLabel);
            else tasksWrap.removeAttribute('aria-label');
            list.forEach(item => {
                if (!item || typeof item !== 'object') return;
                const row = document.createElement('div');
                row.className = 'neko-minimized-task-item';
                const status = typeof item.status === 'string' ? item.status : 'running';
                const statusLabel = resolveStatusLabel(status, labels);
                row.dataset.status = status;
                row.appendChild(createMark(status));

                const body = document.createElement('div');
                body.className = 'neko-minimized-task-body';
                const statusSr = document.createElement('span');
                statusSr.className = 'neko-minimized-task-status-sr';
                statusSr.textContent = statusLabel;
                body.appendChild(statusSr);
                const text = (value: unknown) => (typeof value === 'string' ? value.trim() : '');
                const who = text(item.familiar_title);
                const title = text(item.title);
                const headlineText = [who, title === who ? '' : title].filter(Boolean).join(' · ') || text(item.id) || statusLabel;
                // What she is asked, what is being done, how it went; the state itself when there is nothing to add.
                const detailText = text(item.line) || statusLabel;
                for (const [className, value] of [
                    ['neko-minimized-task-headline', headlineText],
                    ['neko-minimized-task-detail', detailText],
                ]) {
                    const line = document.createElement('div');
                    line.className = className;
                    line.textContent = value;
                    line.title = value;
                    body.appendChild(line);
                }
                row.setAttribute('aria-label', [statusLabel, headlineText, text(item.line)].filter(Boolean).join(' · '));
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
                        detailBtn.className = 'neko-minimized-task-more';
                        detailBtn.dataset.previewAction = 'open_power_detail';
                        detailBtn.setAttribute('aria-label', labels.detailLabel || '详文');
                        detailBtn.title = labels.detailLabel || '详文';
                        // 行尾「去外面看」只留记号，走图标登记表（external）；登记表没加载时退回字符
                        if (window.NekoIcons && typeof window.NekoIcons.create === 'function') {
                            detailBtn.appendChild(window.NekoIcons.create('external'));
                        } else {
                            detailBtn.textContent = '↗';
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

        // A long message scrolls inside its card. Whichever end still has words fades out, and a thin mark
        // on the right tells how far along it is.
        function syncCopyOverflow() {
            // The rows scroll only when the window is too low for them: a scrolling box would cut off the glow around the button.
            frame.toggleAttribute('data-tasks-overflow', !tasksWrap.hidden && tasksWrap.scrollHeight - tasksWrap.clientHeight > 1);
            const hidden = copy.hidden ? 0 : copy.scrollHeight - copy.clientHeight;
            const overflows = hidden > 1;
            frame.toggleAttribute('data-copy-overflow', overflows);
            frame.toggleAttribute('data-copy-at-start', !overflows || copy.scrollTop <= 1);
            frame.toggleAttribute('data-copy-at-end', !overflows || copy.scrollTop >= hidden - 1);
            if (!thumb || !overflows) return;
            const length = Math.max(22, copy.clientHeight * copy.clientHeight / copy.scrollHeight);
            thumb.style.height = length + 'px';
            thumb.style.top = copy.offsetTop + (copy.clientHeight - length) * (copy.scrollTop / hidden) + 'px';
        }
        copy.addEventListener('scroll', syncCopyOverflow, { passive: true });

        function isOpen() {
            return frame.hasAttribute('data-preview-open');
        }

        function reducedMotion() {
            return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        }

        function setOpen(open: boolean) {
            if (open === isOpen()) return Promise.resolve(false);
            const style = getComputedStyle(frame);
            const start = { opacity: style.opacity };
            visibilityAnimation?.cancel();
            frame.toggleAttribute('data-preview-open', open);
            frame.inert = !open;
            if (reducedMotion()) {
                thread?.stop();
                return Promise.resolve(true);
            }
            if (thread?.canPlay()) {
                const ball = getBall?.() || {};
                return thread.play(open ? 'open' : 'close', { fromStar: ball.unread === true, ball: ball.picture }).then(there => {
                    if (there && open && fitPostponed) onLayoutChange?.();
                    return there;
                });
            }
            const end = { opacity: style.opacity };
            visibilityAnimation = frame.animate([start, end], {
                duration: open ? 110 : 90,
                easing: open ? 'cubic-bezier(0.16, 1, 0.3, 1)' : 'cubic-bezier(0.3, 0.3, 0.6, 1)',
            });
            return visibilityAnimation.finished.then(() => true, () => false);
        }

        // Keep a word on one line: a break between the two characters of a word reads as a stumble.
        // The text itself is unchanged, so copying it gives the same characters.
        let wordSplitter: WordSplitter | null | undefined;
        function writeText(text: string) {
            if (textBlock.textContent === text) return;
            textBlock.textContent = text;
            if (!/[\u3400-\u9fff]/.test(text) || typeof document.createDocumentFragment !== 'function') return;
            if (wordSplitter === undefined) {
                // Newer than this project's TypeScript library setting; browsers without it break lines as usual.
                const Splitter = (Intl as unknown as {
                    Segmenter?: new (locale: string, options: { granularity: 'word' }) => WordSplitter;
                }).Segmenter;
                wordSplitter = typeof Splitter === 'function' ? new Splitter('zh', { granularity: 'word' }) : null;
            }
            if (!wordSplitter) return;
            const words = document.createDocumentFragment();
            let plain = '';
            const flush = () => {
                if (plain) words.append(plain);
                plain = '';
            };
            for (const { segment, isWordLike } of wordSplitter.segment(text)) {
                if (!isWordLike || segment.length < 2 || segment.length > 6 || !/^[\u3400-\u9fff]+$/.test(segment)) {
                    plain += segment;
                    continue;
                }
                flush();
                const word = document.createElement('span');
                word.className = 'neko-minimized-word';
                word.textContent = segment;
                words.append(word);
            }
            flush();
            textBlock.textContent = '';
            textBlock.append(words);
        }

        const px = (value: string | undefined) => parseFloat(value || '') || 0;
        // What a card adds around what is written on it.
        function cardEdges(card: HTMLElement | null) {
            if (!card) return 0;
            const style = getComputedStyle(card);
            return px(style.paddingTop) + px(style.paddingBottom) + px(style.borderTopWidth) + px(style.borderBottomWidth);
        }

        // Each card sits over (or under) the ball as far as the frame lets it, and the yarn is drawn to the nearest one.
        function arrangeCards(side: string, tailOffset: number, placement: PreviewPlacement) {
            const shown = [
                tasksWrap.hidden ? null : { card: tasksCard, content: tasksWrap },
                copy.hidden ? null : { card: copyCard, content: copy },
            ].filter((entry): entry is { card: HTMLElement; content: HTMLElement } => Boolean(entry && entry.card));
            for (const { card } of shown) {
                const left = Math.max(0, Math.min(tailOffset - card.offsetWidth / 2, frame.offsetWidth - card.offsetWidth));
                // A relative offset, not a margin: a margin would widen the frame it is measured against.
                card.style.left = left + 'px';
            }
            const top = side === 'below' ? shown[0] : shown[shown.length - 1];
            if (top && close.parentNode !== top.card) top.card.appendChild(close);
            if (!thread) return;
            const radius = placement.ballRadius ?? 18.7;
            const beside = radius + THREAD_FEEL.gap - px(getComputedStyle(frame).getPropertyValue?.('--message-yarn-room'));
            const ball = {
                x: placement.ballX ?? tailOffset,
                y: placement.ballY ?? (side === 'below' ? -beside : frame.offsetHeight + beside),
            };
            const avoidMark = getBall?.().marked === true;
            const arrangement = JSON.stringify([
                side, ball, radius, avoidMark, frame.offsetHeight,
                shown.map(({ card }) => [card.className, card.style.left, card.offsetWidth, card.offsetHeight]),
            ]);
            if (arrangement === arrangedAs) return;
            arrangedAs = arrangement;
            thread.layout({ side: side === 'below' ? 'below' : 'above', ball, ballRadius: radius, avoidMark, cards: shown });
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
            // tailOffset: where the ball is, from the frame's left edge.
            // Call it after the bubble has its final size: the yarn is drawn to the edge of the nearest card.
            setPlacement(side: string, tailOffset: number, placement: PreviewPlacement = {}) {
                frame.dataset.previewSide = side;
                frame.style.setProperty('--message-tail-offset', tailOffset + 'px');
                arrangeCards(side, tailOffset, placement);
            },
            // Shrink her card to its widest line. CSS alone keeps a wrapped (and balanced)
            // paragraph as wide as the max width, leaving a gap beside every line.
            fitWidth() {
                const fitFor = `${frame.style.getPropertyValue?.('--message-available-inline-size') || ''}|${textBlock.textContent}`;
                if (thread?.moving()) {
                    if (fitFor === fittedFor) {
                        fitPostponed = true;
                        return;
                    }
                    thread.stop();
                }
                fittedFor = fitFor;
                fitPostponed = false;
                frame.style.removeProperty('--message-fit-inline-size');
                if (copy.hidden || typeof document.createRange !== 'function') return;
                const range = document.createRange();
                range.selectNodeContents(textBlock);
                // The open animation scales the cards; layout sizes are unscaled.
                const scale = textBlock.offsetWidth ? textBlock.getBoundingClientRect().width / textBlock.offsetWidth : 0;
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
                const own = (name: string) => px(style.getPropertyValue?.(name));
                // Their full height, also while a low window makes them scroll.
                const tasksHeight = tasksWrap.hidden ? 0
                    : Math.max(tasksWrap.offsetHeight, tasksWrap.scrollHeight) + cardEdges(tasksCard);
                const copyHeight = copy.hidden ? 0
                    : Math.min(textBlock.offsetHeight, px(getComputedStyle(copy).maxHeight) || Infinity) + cardEdges(copyCard);
                const joint = tasksHeight && copyHeight ? THREAD_FEEL.joint : 0;
                // The desktop window caps the bubble at 100% of itself, which would cap the height
                // reported to the shell at the current window height; the shared cap lives in a variable.
                const maxHeight = own('--message-max-block-size') || px(style.maxHeight) || Infinity;
                return Math.min(maxHeight, Math.ceil(own('--message-yarn-room') + tasksHeight + joint + copyHeight));
            },
            syncCopyOverflow,
            observeLayout(onLayout: () => void) {
                onLayoutChange = onLayout;
                const observer = new ResizeObserver(() => onLayout());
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
                if (copyCard) copyCard.hidden = !hasText;
                if (tasksCard) tasksCard.hidden = tasksWrap.hidden;
                frame.toggleAttribute('data-has-text', hasText);
                const scrollTop = messageKey === safeNext.key ? copy.scrollTop : 0;
                messageKey = safeNext.key;
                writeText(nextText);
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
            // The ball is in a window of its own, just past this one's edge: run the yarn to that edge.
            const radius = 21;
            const edge = (previewSide === 'below' ? parseFloat(bodyStyle.paddingTop) : parseFloat(bodyStyle.paddingBottom)) || 0;
            const beyond = edge + radius - 4;
            view.setPlacement(previewSide, tailOffset - left, {
                ballRadius: radius,
                ballY: previewSide === 'below' ? -beyond : view.frame.offsetHeight + beyond,
            });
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
                // A resize can cut the closing motion short; it is closed all the same. Only being opened again calls it off.
                void view.setOpen(open).then(() => {
                    if (!view.isOpen() && message.closeId) desktop.gesture('closed', { closeId: message.closeId });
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
        window.addEventListener('resize', () => {
            if (hasMessage) placeInWindow();
            view.syncCopyOverflow();
        });
        window.addEventListener('keydown', event => { if (event.key === 'Escape') view.escape(); });
        // The shell only hands this window the focus when the bubble was opened with the keyboard or a long press.
        window.addEventListener('focus', () => { view.frame.dataset.pinned = 'true'; });
        window.addEventListener('blur', () => {
            view.frame.dataset.pinned = 'false';
            if (!document.hasFocus()) desktop.gesture('blur');
        });
    }
}
