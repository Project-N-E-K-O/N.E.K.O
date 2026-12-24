/* Delete-modal focus trapping and overlay precedence for model_manager. */
(function (root) {
    'use strict';

    function createModelManagerDeleteModalFocus(deps = {}) {
        const doc = deps.document || root.document;
        const deleteModalTriggerMap = new WeakMap();

        function hasTopLevelOverlayModal() {
            return Boolean(doc.querySelector('.modal-overlay'));
        }

        function getDeleteModalFocusables(modal) {
            if (!modal || typeof modal.querySelectorAll !== 'function') return [];
            const selector = 'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';
            return Array.from(modal.querySelectorAll(selector)).filter((el) => {
                if (!el || el.hidden || el.getAttribute('aria-hidden') === 'true') return false;
                if (typeof el.getClientRects === 'function' && el.getClientRects().length === 0) return false;
                return true;
            });
        }

        function focusDeleteModal(modal) {
            if (!modal) return;
            const focusables = getDeleteModalFocusables(modal);
            const target = focusables[0] || modal.querySelector?.('.mm-modal-card') || modal;
            if (target && typeof target.focus === 'function') {
                target.focus({ preventScroll: true });
            }
        }

        function ensureDeleteModalFocus(modal) {
            if (!modal || !modal.classList?.contains('show') || hasTopLevelOverlayModal()) return;
            const active = doc.activeElement;
            if (active && modal.contains(active) && !active.disabled) return;
            focusDeleteModal(modal);
        }

        function openDeleteModalFocus(modal, fallbackTrigger) {
            if (!modal) return;
            const active = doc.activeElement;
            if (!deleteModalTriggerMap.has(modal)) {
                const trigger = (active && active !== doc.body && !modal.contains(active))
                    ? active
                    : (fallbackTrigger || null);
                if (trigger) deleteModalTriggerMap.set(modal, trigger);
            }
            focusDeleteModal(modal);
        }

        function closeDeleteModalFocus(modal, fallbackTrigger, wasOpen = true) {
            if (!modal) return;
            const savedTrigger = deleteModalTriggerMap.get(modal) || fallbackTrigger || null;
            deleteModalTriggerMap.delete(modal);
            if (!wasOpen || hasTopLevelOverlayModal()) return;
            const candidates = [savedTrigger, fallbackTrigger];
            for (const el of candidates) {
                if (
                    el
                    && el.isConnected !== false
                    && !el.disabled
                    && typeof el.focus === 'function'
                ) {
                    el.focus({ preventScroll: true });
                    return;
                }
            }
        }

        function syncDeleteModalFocusAfterConfirm(modal) {
            if (!modal || !modal.classList?.contains('show')) return;
            ensureDeleteModalFocus(modal);
        }

        function bindDeleteModalKeydown(getModalEntries) {
            const onKeydown = (e) => {
                // 共享二次确认/提示弹窗（common_dialogs .modal-overlay）在最顶层时，由它独占 Escape 与 Tab
                if (hasTopLevelOverlayModal()) return;
                const entries = typeof getModalEntries === 'function' ? getModalEntries() : [];
                const activeDeleteModal = entries.find((entry) => entry && entry.modal?.classList.contains('show'));
                if (!activeDeleteModal) return;

                if (e.key === 'Escape') {
                    e.preventDefault();
                    activeDeleteModal.hide();
                    return;
                }
                if (e.key === 'Tab') {
                    const focusables = getDeleteModalFocusables(activeDeleteModal.modal);
                    if (!focusables.length) {
                        e.preventDefault();
                        focusDeleteModal(activeDeleteModal.modal);
                        return;
                    }
                    const first = focusables[0];
                    const last = focusables[focusables.length - 1];
                    const active = doc.activeElement;
                    if (!activeDeleteModal.modal.contains(active)) {
                        e.preventDefault();
                        (e.shiftKey ? last : first).focus({ preventScroll: true });
                    } else if (e.shiftKey && active === first) {
                        e.preventDefault();
                        last.focus({ preventScroll: true });
                    } else if (!e.shiftKey && active === last) {
                        e.preventDefault();
                        first.focus({ preventScroll: true });
                    }
                }
            };
            doc.addEventListener('keydown', onKeydown);
            return () => doc.removeEventListener('keydown', onKeydown);
        }

        return {
            hasTopLevelOverlayModal,
            getDeleteModalFocusables,
            focusDeleteModal,
            ensureDeleteModalFocus,
            openDeleteModalFocus,
            closeDeleteModalFocus,
            syncDeleteModalFocusAfterConfirm,
            bindDeleteModalKeydown,
        };
    }

    root.createModelManagerDeleteModalFocus = createModelManagerDeleteModalFocus;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createModelManagerDeleteModalFocus };
    }
})(typeof window !== 'undefined' ? window : globalThis);
