(() => {
    'use strict';
    const uiTheme = new URLSearchParams(location.search).get('ui_theme');
    if (uiTheme === 'light' || uiTheme === 'dark') document.documentElement.dataset.theme = uiTheme;
    for (const action of ['minimize', 'maximize']) {
        const button = document.querySelector(`[data-neko-window-control="${action}"]`);
        button.hidden = typeof window.nekoWindowControl?.[action] !== 'function';
    }
    const api = '/api/theme-packages';
    const byId = name => document.getElementById('theme-' + name);
    const selection = byId('selection');
    const fileInput = byId('file');
    const preview = byId('preview');
    const apply = byId('apply');
    const effects = byId('effects');
    const retry = byId('retry');
    const install = byId('install');
    const cancel = byId('cancel');
    const status = byId('status');
    const importStatus = byId('import-status');
    const t = key => window.t?.('themePackages.' + key) ?? key;
    const channelName = 'neko:theme-package';
    const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel(channelName) : null;
    // Liquid Glass (WebGL) switch: independent of Apply. Same-partition tabs
    // update optimistically; the backend preference + SSE cross Electron's
    // isolated /chat_full partition and survive restarts.
    const liquidGlassInput = byId('liquid-glass');
    const liquidGlassStorageKey = 'neko.liquidGlass.webgl';
    const liquidGlassChannel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('neko:liquid-glass') : null;
    if (liquidGlassInput) {
        let lastLiquidGlassPreference = null;
        let storedLiquidGlassPreference = null;
        let liquidGlassOverride = null;
        let liquidGlassWrite = 0;
        let liquidGlassSaving = false;
        let pendingLiquidGlassWrite = null;
        let remoteWebglSeen = false;
        let remoteLiquidGlassPreference = null;

        function storeLiquidGlass(enabled, persist = true) {
            lastLiquidGlassPreference = enabled;
            liquidGlassInput.checked = enabled;
            if (persist) {
                try {
                    localStorage.setItem(liquidGlassStorageKey, enabled ? '1' : '0');
                } catch {
                    // Restricted hosts still keep the in-memory preference + backend state.
                }
            }
        }

        function applyLiquidGlassLocal(enabled) {
            liquidGlassOverride = enabled;
            storeLiquidGlass(enabled);
        }

        function applyLiquidGlassRemote(enabled, { persist = true } = {}) {
            // Always remember the confirmed backend value, even while an
            // optimistic local toggle is pending. Otherwise a failed write can
            // roll the UI back to null and then revive a stale enabled state.
            remoteLiquidGlassPreference = enabled;
            // Ignore an older snapshot while a same-partition toggle is waiting
            // for its PUT/SSE round trip; the matching event clears the override.
            if (liquidGlassOverride !== null && liquidGlassOverride !== enabled) return;
            liquidGlassOverride = null;
            storeLiquidGlass(enabled, persist);
        }

        async function flushLiquidGlassWrites() {
            if (liquidGlassSaving) return;
            liquidGlassSaving = true;
            try {
                while (pendingLiquidGlassWrite !== null) {
                    const { enabled, write } = pendingLiquidGlassWrite;
                    pendingLiquidGlassWrite = null;
                    try {
                        await request('/webgl', {
                            method: 'PUT', type: 'application/json',
                            body: JSON.stringify({ webgl_enabled: enabled }),
                            keepalive: true,
                            isCurrent: () => write === liquidGlassWrite,
                        });
                        remoteLiquidGlassPreference = enabled;
                        if (write === liquidGlassWrite) liquidGlassOverride = null;
                    } catch {
                        // Only the newest failed write controls rollback. An
                        // older request finishing late must not undo a newer
                        // selection that is already queued or confirmed.
                        if (write === liquidGlassWrite) {
                            liquidGlassOverride = null;
                            if (remoteLiquidGlassPreference === null) await refreshLiquidGlass({ persist: false });
                            else applyLiquidGlassRemote(remoteLiquidGlassPreference, { persist: false });
                            // Roll back only this settings tab. Persisting the
                            // old value here would emit a storage event and
                            // erase the other tabs' still-optimistic choice.
                            updateStatus(status, 'failed');
                        }
                    }
                }
            } finally {
                liquidGlassSaving = false;
            }
        }

        async function refreshLiquidGlass({ persist = true } = {}) {
            const write = liquidGlassWrite;
            try {
                const state = await request('/webgl');
                if (write === liquidGlassWrite && typeof state?.webgl_enabled === 'boolean') {
                    // A live SSE snapshot is newer than this in-flight GET.
                    if (remoteWebglSeen) return;
                    if (state.webgl_configured === false && storedLiquidGlassPreference !== null
                        && liquidGlassOverride === null) {
                        // Migrate the previous release's per-partition switch.
                        await request('/webgl', {
                            method: 'PUT', type: 'application/json', keepalive: true,
                            body: JSON.stringify({ webgl_enabled: storedLiquidGlassPreference }),
                            isCurrent: () => write === liquidGlassWrite,
                        });
                        if (write === liquidGlassWrite && !remoteWebglSeen) {
                            applyLiquidGlassRemote(storedLiquidGlassPreference, { persist });
                        }
                    } else {
                        applyLiquidGlassRemote(state.webgl_enabled, { persist });
                    }
                }
            } catch {
                // The theme list has its own retry UI; keep the last known toggle.
            }
        }

        if (lastLiquidGlassPreference === null) {
            try {
                const stored = localStorage.getItem(liquidGlassStorageKey);
                storedLiquidGlassPreference = stored === null ? null : stored !== '0';
                lastLiquidGlassPreference = storedLiquidGlassPreference ?? true;
            } catch {
                lastLiquidGlassPreference = true;
            }
        }
        liquidGlassInput.checked = lastLiquidGlassPreference;
        liquidGlassInput.addEventListener('change', async () => {
            const enabled = liquidGlassInput.checked;
            const write = ++liquidGlassWrite;
            applyLiquidGlassLocal(enabled);
            if (liquidGlassChannel) liquidGlassChannel.postMessage(enabled ? 'on' : 'off');
            // Serialize writes and keep only the newest pending intent. This
            // prevents a slow earlier PUT from overwriting a rapid off→on→off.
            pendingLiquidGlassWrite = { enabled, write };
            void flushLiquidGlassWrites();
        });
        liquidGlassChannel?.addEventListener('message', event => {
            if (event.data === 'on') applyLiquidGlassLocal(true);
            if (event.data === 'off') applyLiquidGlassLocal(false);
        });
        window.addEventListener('storage', event => {
            if (event.key !== liquidGlassStorageKey) return;
            applyLiquidGlassLocal((event.newValue ?? '1') !== '0');
        });
        // Same-partition browser tabs synchronize through BroadcastChannel and
        // storage. Only Electron needs SSE: its /chat_full window uses a
        // separate storage partition that cannot observe either channel.
        const electronHost = !!(window.electronShell
            && typeof window.electronShell.openExternal === 'function');
        if (electronHost && typeof EventSource === 'function') {
            let source = null;
            const connect = () => {
                source?.close();
                source = new EventSource(api + '/changes');
                source.addEventListener('webgl', event => {
                    try {
                        const state = JSON.parse(event.data);
                        if (typeof state.webgl_enabled === 'boolean') {
                            // The unconfigured default must not preempt migration of
                            // the previous release's explicit localStorage choice.
                            if (state.webgl_configured === false && storedLiquidGlassPreference !== null) return;
                            remoteWebglSeen = true;
                            applyLiquidGlassRemote(state.webgl_enabled);
                        }
                    } catch {
                        // Ignore malformed events; the next snapshot/change reconciles.
                    }
                });
            };
            const disconnect = () => {
                source?.close();
                source = null;
            };
            connect();
            window.addEventListener('pagehide', disconnect);
            window.addEventListener('pageshow', event => {
                if (event.persisted) connect();
            });
        }
        refreshLiquidGlass();
    }
    let candidate = null;
    let busy = false;
    let ready = false;
    let active = '';
    let activeEffects = false;
    let installedDigest = null;
    let refreshQueued = false;

    function hasPendingChanges() {
        return selection.value !== active || effects.checked !== activeEffects;
    }

    function syncControls() {
        const pending = ready && hasPendingChanges();
        const canSelectTheme = ready && selection.options.length > 1;
        byId('controls').hidden = !canSelectTheme;
        byId('apply-footer').hidden = !canSelectTheme && !status.dataset.message;
        byId('pending').hidden = !pending;
        selection.disabled = busy || !ready;
        apply.disabled = busy || !pending;
        apply.hidden = !canSelectTheme;
        effects.disabled = busy || !ready || !selection.value;
        retry.hidden = ready || busy;
        cancel.disabled = install.disabled = busy || !candidate;
        fileInput.disabled = busy;
    }

    function updateStatus(target, key) {
        target.dataset.message = key;
        target.textContent = key ? t(key) : '';
        target.dataset.tone = !key ? '' : ['installed', 'applied'].includes(key) ? 'success' : 'error';
    }

    function updateActiveLabel() {
        const option = Array.from(selection.options).find(item => item.value === active);
        byId('active-name').textContent = option?.text ?? '';
        byId('active').hidden = !ready || !option;
    }

    async function request(path, options = {}) {
        const headers = {};
        if (options.method) {
            const config = await fetch('/api/config/page_config', { cache: 'no-store' });
            const token = (await config.json()).autostart_csrf_token;
            if (!config.ok || !token) throw Error('failed');
            // A newer toggle may have arrived while the CSRF request was in
            // flight. Do not send the older value after it and overwrite the
            // newer selection on the backend.
            if (options.isCurrent && !options.isCurrent()) throw Error('stale');
            headers['X-CSRF-Token'] = token;
            headers['Content-Type'] = options.type;
        }
        const response = await fetch(api + path, {
            method: options.method, body: options.body, headers, cache: 'no-store',
            keepalive: options.keepalive,
        });
        if (options.isCurrent && !options.isCurrent()) throw Error('stale');
        if (!response.ok) {
            const { error } = await response.json().catch(() => ({}));
            throw Error(['invalid', 'tooLarge', 'newer', 'changed'].includes(error) ? error : 'failed');
        }
        const result = response.status === 204 ? null : await response.json();
        if (options.isCurrent && !options.isCurrent()) throw Error('stale');
        return result;
    }

    async function run(operation, target = status) {
        if (busy) return;
        busy = true;
        if (target) updateStatus(target, '');
        syncControls();
        try {
            await operation();
        } catch (error) {
            const key = ['invalid', 'tooLarge', 'newer', 'changed'].includes(error.message) ? error.message : 'failed';
            updateStatus(target ?? status, key);
        } finally {
            busy = false;
            if (refreshQueued) await refreshSettings();
            else syncControls();
        }
    }

    async function refresh() {
        refreshQueued = false;
        let state;
        try {
            state = await request('');
            if (!Array.isArray(state?.packages)) throw Error('failed');
        } catch {
            ready = false;
            updateActiveLabel();
            updateStatus(status, 'failed');
            return;
        }
        const previous = selection.value;
        const previousEffects = effects.checked;
        const hasOption = value => value === '' || state.packages.some(item => item.sha256 === value);
        const selectInstalled = installedDigest !== null && hasOption(installedDigest);
        const keepPending = !selectInstalled && hasPendingChanges() && hasOption(previous);
        selection.replaceChildren(new Option(t('default'), ''));
        for (const item of state.packages) {
            selection.add(new Option(item.author ? item.name + ' · ' + item.author : item.name, item.sha256));
        }
        active = state.active ?? '';
        activeEffects = state.effects_enabled;
        const currentChoice = keepPending ? previous : active;
        selection.value = selectInstalled ? installedDigest : currentChoice;
        effects.checked = selection.value !== '' && (keepPending ? previousEffects : selection.value === active && activeEffects);
        installedDigest = null;
        if (!ready && status.dataset.message === 'failed') updateStatus(status, '');
        ready = true;
        updateActiveLabel();
    }

    function refreshSettings() {
        if (busy) refreshQueued = true;
        else return run(refresh, null);
    }

    function updateSample(mode, colors) {
        const sample = byId('preview-' + mode);
        sample.removeAttribute('style');
        for (const [name, value] of Object.entries(colors)) {
            sample.style.setProperty(name, value);
        }
        sample.classList.toggle('has-themed-send', Boolean(colors['--nts-send-bg'] || colors['--nts-send-text']));
        const hasColors = sample.style.length > 0;
        sample.parentElement.hidden = !hasColors;
        return hasColors;
    }

    function closePreview() {
        candidate = null;
        preview.hidden = true;
    }

    fileInput.addEventListener('change', () => run(async () => {
        closePreview();
        const file = fileInput.files[0];
        fileInput.value = '';
        if (!file) return;
        if (file.size > 8 * 1024 * 1024) throw Error('tooLarge');
        const data = await request('/preview', { method: 'POST', type: 'application/zip', body: file });
        candidate = { file, sha256: data.sha256 };
        const name = byId('preview-name');
        name.textContent = data.name;
        byId('preview-author').textContent = data.author;
        byId('preview-attribution').hidden = !data.author;
        const description = byId('preview-description');
        description.textContent = data.description;
        description.hidden = !data.description;
        byId('preview-compatibility').hidden = !data.ignored_fields;
        const hasLight = updateSample('light', data.preview[0]);
        const hasDark = updateSample('dark', data.preview[1]);
        byId('preview-modes').hidden = !hasLight && !hasDark;
        preview.hidden = false;
        preview.scrollIntoView({ block: 'nearest' });
        name.focus({ preventScroll: true });
    }, importStatus));
    cancel.addEventListener('click', () => {
        closePreview();
        updateStatus(importStatus, '');
        syncControls();
        fileInput.focus();
    });
    install.addEventListener('click', async () => {
        if (!candidate) return;
        await run(async () => {
            const { sha256, file } = candidate;
            await request('/install?sha256=' + encodeURIComponent(sha256), {
                method: 'POST', type: 'application/zip', body: file,
            });
            installedDigest = sha256;
            closePreview();
            updateStatus(importStatus, 'installed');
            await refresh();
        }, importStatus);
        if (!candidate) {
            const target = apply.disabled ? fileInput : apply;
            (ready ? target : retry).focus();
        }
    });
    function selectionEdited() {
        updateStatus(status, '');
        syncControls();
    }
    selection.addEventListener('change', () => {
        effects.checked = selection.value !== '' && selection.value === active && activeEffects;
        selectionEdited();
    });
    effects.addEventListener('change', selectionEdited);
    apply.addEventListener('click', () => run(async () => {
        const next = selection.value || null;
        const effectsEnabled = !!next && effects.checked;
        await request('/active', {
            method: 'PUT', type: 'application/json', body: JSON.stringify({ sha256: next, effects_enabled: effectsEnabled }),
        });
        active = next ?? '';
        activeEffects = effectsEnabled;
        updateActiveLabel();
        if (channel) channel.postMessage('selected');
        else localStorage.setItem(channelName, String(Date.now()));
        updateStatus(status, 'applied');
    }));
    retry.addEventListener('click', refreshSettings);
    if (channel) {
        channel.addEventListener('message', event => {
            if (event.data === 'selected') refreshSettings();
        });
    } else {
        window.addEventListener('storage', event => {
            if (event.key === channelName) refreshSettings();
        });
    }
    window.addEventListener('localechange', () => {
        if (selection.options.length) selection.options[0].text = t('default');
        updateActiveLabel();
        for (const target of [status, importStatus]) updateStatus(target, target.dataset.message || '');
    });
    refreshSettings();
})();
