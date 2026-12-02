(() => {
    const stylesheet = document.getElementById('neko-theme-package');
    if (!stylesheet) return;
    const channelName = 'neko:theme-package';
    let revision = 0;
    function refresh() {
        stylesheet.href = '/api/theme-packages/active.css?v=' + Date.now() + '-' + ++revision;
    }
    if (typeof BroadcastChannel === 'function') {
        const channel = new BroadcastChannel(channelName);
        channel.addEventListener('message', refresh);
    } else {
        window.addEventListener('storage', event => {
            if (event.key === channelName) refresh();
        });
    }
    window.addEventListener('pageshow', event => {
        if (event.persisted) refresh();
    });
})();
