/** One host activation bridge; only its material viewport mounts the renderer. */
(function () {
    'use strict';
    function init() {
        const host = window.nekoCanvasHost;
        const api = window.NekoChatWindow;
        const root = document.getElementById('neko-canvas-root');
        if (!host || typeof host.getState !== 'function' || typeof host.subscribe !== 'function'
                || typeof host.setActive !== 'function') return;
        let disposed = false;
        let revision = 0;
        let latestState = null;
        let mounted = false;
        let readySent = false;
        let failureSent = false;
        let documentEpoch;
        let statusReport = null;
        let reportedError;
        function ready(error) {
            if (error) { fail(); return; }
            if (disposed || readySent || typeof host.ready !== 'function') return;
            readySent = true;
            void host.ready({ ready: true, documentEpoch }).catch(report);
        }
        const supportedLanguages = ['en', 'zh-CN', 'zh-TW', 'ja', 'ko', 'es', 'pt', 'ru'];
        const report = (error = 'viewport_load_failed') => {
            if (disposed) return;
            // Thrown host operations (ready, changeLanguage) must not suppress a later viewport load failure.
            const key = typeof error === 'string' ? error : 'host_operation_failed';
            if (reportedError === key) return;
            reportedError = key;
            const translated = window.t ? window.t('canvas.hostFailed') : '';
            const message = translated && translated !== 'canvas.hostFailed' ? translated : 'Canvas could not change state.';
            if (typeof window.showStatusToast === 'function') window.showStatusToast(message, 4000);
            else {
                const status = document.getElementById('neko-canvas-status');
                if (status) {
                    const node = document.createTextNode(message);
                    status.replaceChildren(node);
                    statusReport = { element: status, node, message };
                }
            }
        };
        const fail = () => {
            if (disposed) return;
            report();
            if (root && !readySent && !failureSent && typeof host.ready === 'function') {
                failureSent = true;
                void host.ready({ ready: false, error: 'viewport_load_failed', documentEpoch }).catch(() => {});
            }
        };
        function clearReport(state) {
            if (state.error) return;
            reportedError = undefined;
            if (state.ready !== true || !statusReport) return;
            const { element, node, message } = statusReport;
            // Another writer may have replaced even an identical message.
            if (node.parentNode === element && node.textContent === message) element.removeChild(node);
            statusReport = null;
        }
        function render(state) {
            if (disposed || !state || typeof state.active !== 'boolean') return;
            latestState = state;
            if (state.error) report(state.error);
            if (state.context !== 'viewport') { clearReport(state); return; }
            if (documentEpoch === undefined) documentEpoch = state.documentEpoch;
            if (!root || typeof api?.mountCanvasSurface !== 'function' || typeof api.unmountCanvasSurface !== 'function') { fail(); return; }
            if (supportedLanguages.includes(state.language) && document.documentElement.lang !== state.language
                    && typeof window.changeLanguage === 'function') {
                void window.changeLanguage(state.language).catch(report);
            }
            try { api.mountCanvasSurface(root, state, ready); mounted = true; }
            catch (_) { fail(); return; }
            clearReport(state);
        }
        function refreshLocale() { if (latestState) render(latestState); }
        const unsubscribe = host.subscribe(state => { revision += 1; render(state); });
        const initialRevision = revision;
        // The PC pet-canvas preload owns __nekoCanvasActive and the
        // neko:canvas-state-changed event; this script only mounts material UI.
        host.getState().then(state => { if (revision === initialRevision) render(state); }).catch(fail);
        function dispose() {
            if (disposed) return;
            disposed = true;
            unsubscribe();
            window.removeEventListener('localechange', refreshLocale);
            window.removeEventListener('pagehide', dispose);
            window.dispatchEvent(new CustomEvent('neko:canvas-gesture', { detail: { active: false } }));
            if (mounted) api.unmountCanvasSurface(root);
        }
        window.addEventListener('localechange', refreshLocale);
        window.addEventListener('pagehide', dispose);
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
    else init();
})();
