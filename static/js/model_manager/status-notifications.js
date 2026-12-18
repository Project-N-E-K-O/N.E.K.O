/* Model status, transient notifications and MMD loading-session ownership. */
(function (root) {
    'use strict';

    function createModelManagerStatusNotifications({
        window = root, document = window.document, t, getCurrentModelInfo,
    }) {
        const statusDiv = document.getElementById('status');

        const ensureStatusDom = () => {
            if (!statusDiv) return { dot: null, textSpan: null };
            let currentSpan = document.getElementById('status-text');
            let dot = statusDiv.querySelector('.nk-status-dot');
            if (!currentSpan || !dot) {
                const fallbackText = (currentSpan ? currentSpan.textContent : statusDiv.textContent) || '正在初始化...';
                statusDiv.replaceChildren();
                dot = document.createElement('span');
                dot.className = 'nk-status-dot nk-status-dot--ok';
                dot.setAttribute('aria-hidden', 'true');
                const icon = document.createElement('img');
                icon.src = '/static/icons/reminder_icon.png?v=1';
                icon.alt = '';
                icon.className = 'reminder-icon';
                currentSpan = document.createElement('span');
                currentSpan.id = 'status-text';
                currentSpan.textContent = fallbackText;
                statusDiv.append(dot, icon, currentSpan);
            }
            return { dot, textSpan: currentSpan };
        };

        let statusResetTimer = null;

        const setStatusDotTone = (tone) => {
            const { dot } = ensureStatusDom();
            let normalizedTone = 'ok';
            if (tone === 'error') {
                normalizedTone = 'error';
            } else if (tone === 'warn' || tone === 'warning') {
                normalizedTone = 'warning';
            } else if (tone === 'neutral') {
                normalizedTone = 'neutral';
            }
            if (statusDiv) {
                statusDiv.dataset.tone = normalizedTone;
            }
            if (!dot) return;
            dot.classList.remove('nk-status-dot--ok', 'nk-status-dot--warn', 'nk-status-dot--error', 'nk-status-dot--primary');
            if (normalizedTone === 'error') {
                dot.classList.add('nk-status-dot--error');
            } else if (normalizedTone === 'warning') {
                dot.classList.add('nk-status-dot--warn');
            } else if (normalizedTone === 'neutral') {
                // 保留基础 .nk-status-dot 中性色
            } else {
                dot.classList.add('nk-status-dot--ok');
            }
        };

        // 初始化状态文本（保留状态圆点结构，全程用 textContent 避免 HTML 注入，同时推进状态序列号作废旧定时回退）
        const updateStatusText = (text, tone) => {
            if (statusResetTimer) {
                window.clearTimeout(statusResetTimer);
                statusResetTimer = null;
            }
            window._nekoModelManagerStatusSeq = (window._nekoModelManagerStatusSeq || 0) + 1;
            const { textSpan } = ensureStatusDom();
            const safeText = String(text ?? '');
            if (textSpan) {
                textSpan.textContent = safeText;
                textSpan.title = safeText;
            }
            if (tone) {
                setStatusDotTone(tone);
            }
        };

        function markMMDCanvasLoadingSession(canvas, loadingSessionId) {
            if (!canvas) return;
            canvas.dataset.mmdLoadingSessionId = String(loadingSessionId);
            canvas.style.display = 'block';
            canvas.style.visibility = 'hidden';
            canvas.style.pointerEvents = 'none';
        }

        function restoreMMDCanvasForLoadingSession(canvas, loadingSessionId) {
            if (!canvas) return false;
            if (canvas.dataset.mmdLoadingSessionId !== String(loadingSessionId)) {
                return false;
            }
            delete canvas.dataset.mmdLoadingSessionId;
            canvas.style.visibility = 'visible';
            canvas.style.pointerEvents = 'auto';
            return true;
        }

        function isMMDLoadingSessionActive(canvas, loadingSessionId) {
            return !!canvas && canvas.dataset.mmdLoadingSessionId === String(loadingSessionId);
        }

        let modelManagerToastTimer = null;
        let modelManagerToastCleanupTimer = null;

        const showModelManagerToast = (message, duration = 2600, variant = 'info') => {
            const text = String(message || '').trim();
            let toast = document.getElementById('model-manager-toast');
            if (!toast) {
                toast = document.createElement('div');
                toast.id = 'model-manager-toast';
                toast.setAttribute('role', 'status');
                toast.setAttribute('aria-live', 'polite');
                const icon = document.createElement('span');
                icon.className = 'model-manager-toast-icon';
                const content = document.createElement('span');
                content.className = 'model-manager-toast-text';
                toast.appendChild(icon);
                toast.appendChild(content);
                document.body.appendChild(toast);
            }

            if (modelManagerToastTimer) {
                window.clearTimeout(modelManagerToastTimer);
                modelManagerToastTimer = null;
            }
            if (modelManagerToastCleanupTimer) {
                window.clearTimeout(modelManagerToastCleanupTimer);
                modelManagerToastCleanupTimer = null;
            }

            if (!text) {
                toast.classList.remove('is-visible');
                toast.classList.add('is-hiding');
                modelManagerToastCleanupTimer = window.setTimeout(() => {
                    toast.style.display = 'none';
                    modelManagerToastCleanupTimer = null;
                }, 240);
                return;
            }

            toast.className = `model-manager-toast model-manager-toast-${variant || 'info'}`;
            const content = toast.querySelector('.model-manager-toast-text');
            if (content) content.textContent = text;
            toast.style.display = 'flex';
            toast.classList.remove('is-hiding');
            void toast.offsetWidth;
            toast.classList.add('is-visible');

            if (duration > 0) {
                modelManagerToastTimer = window.setTimeout(() => {
                    toast.classList.remove('is-visible');
                    toast.classList.add('is-hiding');
                    modelManagerToastCleanupTimer = window.setTimeout(() => {
                        toast.style.display = 'none';
                        modelManagerToastCleanupTimer = null;
                    }, 240);
                }, duration);
            }
        };

        function scheduleStatusReset(duration, stillCurrent) {
            const statusSeq = window._nekoModelManagerStatusSeq;
            statusResetTimer = window.setTimeout(() => {
                statusResetTimer = null;
                if (window._nekoModelManagerStatusSeq !== statusSeq || (stillCurrent && !stillCurrent())) return;
                const model = getCurrentModelInfo();
                if (model) {
                    updateStatusText(t('live2d.currentModel', `当前模型: ${model.name}`, { model: model.name }), 'ok');
                }
            }, duration);
        }

        function showStatus(msg, duration = 0, tone = 'ok') {
            updateStatusText(msg, tone);
            if (duration > 0) scheduleStatusReset(duration);
        }

        function showStatusForMMDLoadingSession(canvas, loadingSessionId, message, timeout) {
            const stillCurrent = () => isMMDLoadingSessionActive(canvas, loadingSessionId);
            if (!stillCurrent()) return false;
            showStatus(message);
            if (timeout > 0) scheduleStatusReset(timeout, stillCurrent);
            return true;
        }

        return {
            ensureStatusDom, showStatus, showModelManagerToast,
            markMMDCanvasLoadingSession, restoreMMDCanvasForLoadingSession, showStatusForMMDLoadingSession,
        };
    }

    root.createModelManagerStatusNotifications = createModelManagerStatusNotifications;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createModelManagerStatusNotifications };
    }
})(typeof window !== 'undefined' ? window : globalThis);
