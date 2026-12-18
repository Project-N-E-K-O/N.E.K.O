/* Recent memory row identity, cancellable exit and reflow animations. */
(function (root) {
    'use strict';

    function createMemoryBrowserRowTransitions({
        window = root, document = window.document, renderChatEdit,
    }) {
        let memoryRowExitInProgress = false;
        let memoryRowExitTimer = 0;
        let memoryRowExitOperationId = 0;
        const memoryRowAnimations = new Set();
        const memoryChatRowKeys = new WeakMap();
        let memoryChatRowKeySequence = 0;
        const MEMORY_ROW_EXIT_MS = 160;
        const MEMORY_ROW_REFLOW_MS = 240;
        const MEMORY_ROW_EXIT_STAGGER_MS = 40;
        const MEMORY_ROW_EXIT_MAX_STAGGER_MS = 400;
        const MEMORY_ROW_EXIT_FALLBACK_MS = 260;

        function setMemoryRowDeleteButtonsEnabled(enabled) {
            document.querySelectorAll('#memory-chat-edit .recent-act').forEach(btn => {
                btn.disabled = !enabled;
            });
        }

        function teardownMemoryRowExit() {
            const editor = document.getElementById('memory-chat-edit');
            const hadPendingExit = memoryRowExitInProgress || Boolean(
                editor && editor.querySelector('.chat-item.is-exit-ready, .chat-item.is-reflowing')
            );
            memoryRowExitOperationId += 1;
            if (memoryRowExitTimer) {
                window.clearTimeout(memoryRowExitTimer);
                memoryRowExitTimer = 0;
            }
            memoryRowAnimations.forEach(animation => animation.cancel());
            memoryRowAnimations.clear();
            memoryRowExitInProgress = false;
            if (hadPendingExit && editor) {
                // pagehide may enter the back-forward cache instead of destroying the page.
                // Re-render from the already-updated chatData so cancelled animations cannot
                // leave restored rows invisible or permanently pointer-blocked.
                renderChatEdit();
            }
            setMemoryRowDeleteButtonsEnabled(true);
        }

        function getMemoryChatRowKey(message) {
            if (!message || typeof message !== 'object') return '';
            if (!memoryChatRowKeys.has(message)) {
                memoryChatRowKeySequence += 1;
                memoryChatRowKeys.set(message, `memory-row-${memoryChatRowKeySequence}`);
            }
            return memoryChatRowKeys.get(message);
        }

        function trackMemoryRowAnimation(animation) {
            memoryRowAnimations.add(animation);
            animation.finished.then(
                () => memoryRowAnimations.delete(animation),
                () => memoryRowAnimations.delete(animation)
            );
            return animation;
        }

        function captureMemoryRowPositions(excludedItems) {
            const excluded = new Set(excludedItems || []);
            const positions = new Map();
            document.querySelectorAll('#memory-chat-edit [data-chat-row-key]').forEach(item => {
                if (excluded.has(item)) return;
                const key = item.getAttribute('data-chat-row-key');
                // 日子来回交错时，同一天的标题不止一个，分不清谁是谁：这几个不参加补位的动画
                positions.set(key, positions.has(key) ? null : item.getBoundingClientRect().top);
            });
            return positions;
        }

        function animateMemoryRowReflow(previousPositions) {
            if (!previousPositions || !previousPositions.size || !window.Element.prototype.animate) return [];
            const animations = [];
            document.querySelectorAll('#memory-chat-edit [data-chat-row-key]').forEach(item => {
                const key = item.getAttribute('data-chat-row-key');
                if (!Number.isFinite(previousPositions.get(key))) return;
                const deltaY = previousPositions.get(key) - item.getBoundingClientRect().top;
                if (Math.abs(deltaY) < 0.5) return;
                item.classList.add('is-reflowing');
                const animation = trackMemoryRowAnimation(item.animate([
                    { transform: `translateY(${deltaY}px)` },
                    { transform: 'translateY(0)' }
                ], {
                    duration: MEMORY_ROW_REFLOW_MS,
                    easing: 'cubic-bezier(0.2, 0, 0, 1)'
                }));
                animation.finished.then(
                    () => item.classList.remove('is-reflowing'),
                    () => item.classList.remove('is-reflowing')
                );
                animations.push(animation);
            });
            return animations;
        }

        function exitChatItems(items, onComplete, options) {
            const targets = (items || []).filter(Boolean);
            const config = options && typeof options === 'object' ? options : {};
            if (!targets.length) {
                if (typeof onComplete === 'function') onComplete();
                return;
            }

            const reduceMotion = window.matchMedia
                && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
            if (reduceMotion) {
                if (typeof onComplete === 'function') onComplete();
                return;
            }

            memoryRowExitInProgress = true;
            setMemoryRowDeleteButtonsEnabled(false);
            const operationId = ++memoryRowExitOperationId;
            const previousPositions = captureMemoryRowPositions(targets);
            const batchExit = config.batch === true || targets.length > 1;
            const batchStaggerSpan = batchExit
                ? Math.min(
                    (targets.length - 1) * MEMORY_ROW_EXIT_STAGGER_MS,
                    MEMORY_ROW_EXIT_MAX_STAGGER_MS
                )
                : 0;
            let reflowStarted = false;
            let finished = false;

            const finish = () => {
                if (finished || operationId !== memoryRowExitOperationId) return;
                finished = true;
                if (memoryRowExitTimer) {
                    window.clearTimeout(memoryRowExitTimer);
                }
                memoryRowExitTimer = 0;
                memoryRowExitInProgress = false;
                setMemoryRowDeleteButtonsEnabled(true);
            };

            const beginReflow = () => {
                if (reflowStarted || operationId !== memoryRowExitOperationId) return;
                reflowStarted = true;
                if (memoryRowExitTimer) window.clearTimeout(memoryRowExitTimer);
                memoryRowExitTimer = 0;
                if (typeof onComplete === 'function') onComplete();
                setMemoryRowDeleteButtonsEnabled(false);
                const reflowAnimations = animateMemoryRowReflow(previousPositions);
                if (!reflowAnimations.length) {
                    finish();
                    return;
                }
                Promise.allSettled(reflowAnimations.map(animation => animation.finished)).then(finish);
                memoryRowExitTimer = window.setTimeout(finish, MEMORY_ROW_REFLOW_MS + 80);
            };

            if (!window.Element.prototype.animate) {
                beginReflow();
                return;
            }

            const exitAnimations = targets.map((item, index) => {
                const delay = batchExit
                    ? (index / Math.max(1, targets.length - 1)) * batchStaggerSpan
                    : 0;
                item.classList.add('is-exit-ready', 'is-leaving');
                // 气泡朝说它的那一侧收起来（从哪个角收由样式表定）
                return trackMemoryRowAnimation(item.animate([
                    { opacity: 1, transform: 'scale(1)' },
                    { opacity: 0, transform: 'scale(0.86)' }
                ], {
                    duration: MEMORY_ROW_EXIT_MS,
                    delay,
                    easing: 'cubic-bezier(0.4, 0, 1, 1)',
                    fill: 'forwards'
                }));
            });
            Promise.allSettled(exitAnimations.map(animation => animation.finished)).then(beginReflow);
            memoryRowExitTimer = window.setTimeout(
                beginReflow,
                MEMORY_ROW_EXIT_FALLBACK_MS + batchStaggerSpan
            );
        }

        return {
            teardownMemoryRowExit, getMemoryChatRowKey, exitChatItems,
            isExiting: () => memoryRowExitInProgress,
        };
    }

    root.createMemoryBrowserRowTransitions = createMemoryBrowserRowTransitions;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createMemoryBrowserRowTransitions };
    }
})(typeof window !== 'undefined' ? window : globalThis);
