/** Static material viewport. Chat, avatars and their connections stay in Pet. */
(function () {
    'use strict';
    if (!window.nekoCanvasHost || typeof window.nekoCanvasHost.getState !== 'function') return;
    const version = new URLSearchParams(window.location.search).get('version') || '1';
    window.__NEKO_REACT_CHAT_ASSET_VERSION__ = version;
    const asset = path => `${path}?v=${encodeURIComponent(version)}`;
    const script = path => new Promise((resolve, reject) => {
        const element = document.createElement('script');
        element.src = asset(path);
        element.onload = resolve;
        element.onerror = reject;
        document.head.append(element);
    });
    const stylesheet = path => new Promise((resolve, reject) => {
        const element = document.createElement('link');
        element.rel = 'stylesheet'; element.href = asset(path); element.onload = resolve; element.onerror = reject;
        document.head.append(element);
    });
    const documentState = window.nekoCanvasHost.getState().catch(() => null);
    Promise.all([script('/static/i18n-i18next.js'), script('/static/theme-manager.js'),
        script('/static/react/neko-chat/neko-chat-window.iife.js'),
        stylesheet('/static/css/dark-mode.css'), stylesheet('/static/react/neko-chat/neko-chat-window.css')])
        .then(() => script('/static/app/app-canvas-host.js'))
        .catch(() => {
            const status = document.getElementById('neko-canvas-status');
            const translated = typeof window.t === 'function' ? window.t('canvas.hostFailed') : '';
            if (status) status.textContent = translated && translated !== 'canvas.hostFailed' ? translated : 'Canvas could not change state.';
            if (typeof window.nekoCanvasHost.ready === 'function') {
                void documentState.then(state => state && window.nekoCanvasHost.ready({ ready: false,
                    documentEpoch: state.documentEpoch, error: 'viewport_load_failed' })).catch(() => {});
            }
        });
})();
