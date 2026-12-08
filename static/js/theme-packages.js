(() => {
    const stylesheet = document.getElementById('neko-theme-package');
    if (!stylesheet) return;
    const channelName = 'neko:theme-package';
    let revision = 0;
    let effectListeners;
    let pointerFrame = 0;
    let scrollTimer = 0;
    let litSurface;
    const root = document.documentElement;
    const pointerMotion = matchMedia('(prefers-reduced-motion: no-preference) and (any-pointer: fine)');

    function clearLight() {
        litSurface?.style.removeProperty('--chat-theme-pointer-x');
        litSurface?.style.removeProperty('--chat-theme-pointer-y');
        litSurface = null;
    }

    function syncEffects() {
        effectListeners?.abort();
        cancelAnimationFrame(pointerFrame);
        clearTimeout(scrollTimer);
        root.removeAttribute('data-neko-theme-scrolling');
        clearLight();
        const style = getComputedStyle(root);
        effectListeners = new AbortController();
        const { signal } = effectListeners;
        if (pointerMotion.matches && style.getPropertyValue('--chat-theme-pointer-light').trim() === '1') {
            document.addEventListener('pointermove', event => {
                if (event.pointerType === 'touch') return;
                const surface = event.target.closest?.('.chat-body, .compact-chat-surface-frame');
                cancelAnimationFrame(pointerFrame);
                pointerFrame = requestAnimationFrame(() => {
                    if (surface !== litSurface) clearLight();
                    if (!surface) return;
                    const { left, top, width, height } = surface.getBoundingClientRect();
                    if (!width || !height) return;
                    const percent = (offset, dimension) => Math.max(0, Math.min(100, offset * 100 / dimension));
                    litSurface = surface;
                    surface.style.setProperty('--chat-theme-pointer-x', percent(event.clientX - left, width) + '%');
                    surface.style.setProperty('--chat-theme-pointer-y', percent(event.clientY - top, height) + '%');
                });
            }, { passive: true, signal });
        }
        if (['--nts-glass-filter', '--nts-panel-glass-blur', '--nts-bubble-glass-filter'].some(key => {
            const filter = style.getPropertyValue(key).trim();
            return filter && filter !== 'none';
        })) {
            document.addEventListener('scroll', event => {
                if (!event.target.matches?.('.message-list, .compact-export-history-scroll')) return;
                root.setAttribute('data-neko-theme-scrolling', '');
                clearTimeout(scrollTimer);
                scrollTimer = setTimeout(() => root.removeAttribute('data-neko-theme-scrolling'), 160);
            }, { capture: true, passive: true, signal });
        }
    }

    function refresh() {
        stylesheet.href = '/api/theme-packages/active.css?v=' + Date.now() + '-' + ++revision;
    }
    stylesheet.addEventListener('load', syncEffects);
    new MutationObserver(syncEffects).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
    pointerMotion.addEventListener('change', syncEffects);
    syncEffects();
    // Settings and Electron auxiliary pages keep their existing Broadcast-
    // Channel/storage path. Ordinary browser pages use SSE, while Electron
    // full chat subscribes to both so cross-partition installs still refresh.
    const isThemeSettings = document.getElementById('theme-selection') !== null;
    const isElectronFullChat = location.pathname === '/chat_full' && window.nekoChatWindow;
    const isElectron = typeof window.nekoChatWindow !== 'undefined'
        || document.body?.classList.contains('neko-electron-runtime');
    const useSelectionEvents = !isThemeSettings && (!isElectron || isElectronFullChat)
        && typeof EventSource === 'function';
    if (useSelectionEvents) {
        const changes = new EventSource('/api/theme-packages/changes');
        changes.addEventListener('selection', refresh);
    }
    if (isThemeSettings || isElectron || !useSelectionEvents) {
        if (typeof BroadcastChannel === 'function') {
            const channel = new BroadcastChannel(channelName);
            channel.addEventListener('message', refresh);
        } else {
            window.addEventListener('storage', event => {
                if (event.key === channelName) refresh();
            });
        }
    }
    window.addEventListener('pageshow', event => {
        if (event.persisted) refresh();
    });
})();
