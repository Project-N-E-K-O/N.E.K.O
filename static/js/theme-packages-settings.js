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
    const liquidGlassSyncStorageKey = liquidGlassStorageKey + '.sync';
    const liquidGlassChannel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('neko:liquid-glass') : null;
    if (liquidGlassInput) {
        let lastLiquidGlassPreference = null;
        let storedLiquidGlassPreference = null;
        let liquidGlassOverride = null;
        let liquidGlassOperation = null;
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
            liquidGlassOperation = null;
            storeLiquidGlass(enabled, persist);
        }

        function nextLiquidGlassOperationId() {
            return globalThis.crypto?.randomUUID?.()
                ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
        }

        function isLiquidGlassSyncMessage(message) {
            return message && typeof message === 'object'
                && ['set', 'rollback'].includes(message.type)
                && typeof message.operationId === 'string'
                && (typeof message.enabled === 'boolean'
                    || (message.type === 'rollback' && message.enabled === null))
                && (message.type !== 'rollback' || typeof message.failedEnabled === 'boolean');
        }

        function readLiquidGlassSyncMessage() {
            try {
                const message = JSON.parse(localStorage.getItem(liquidGlassSyncStorageKey) ?? 'null');
                return isLiquidGlassSyncMessage(message) ? message : null;
            } catch {
                return null;
            }
        }

        function publishLiquidGlassMessage(message) {
            if (message.type === 'rollback') {
                const current = readLiquidGlassSyncMessage();
                // Do not replace a newer selection's storage metadata with a
                // late failure from an older operation.
                if (current && current.operationId !== message.operationId) {
                    liquidGlassChannel?.postMessage(message);
                    return;
                }
            }
            liquidGlassChannel?.postMessage(message);
            try {
                localStorage.setItem(liquidGlassSyncStorageKey, JSON.stringify(message));
            } catch {
                // Restricted hosts still synchronize through BroadcastChannel.
            }
        }

        function applyLiquidGlassMessage(message) {
            if (!isLiquidGlassSyncMessage(message)) return;
            if (message.type === 'set') {
                liquidGlassOperation = { operationId: message.operationId, enabled: message.enabled };
                applyLiquidGlassLocal(message.enabled);
                return;
            }
            // A failure belongs only to the selection that created it. A later
            // toggle in this tab (or a newer sync message) must survive it.
            if (liquidGlassOperation?.operationId !== message.operationId) return;
            if (liquidGlassOverride !== liquidGlassOperation.enabled) return;
            const rollback = typeof message.enabled === 'boolean'
                ? message.enabled : remoteLiquidGlassPreference;
            liquidGlassOperation = null;
            liquidGlassOverride = null;
            if (typeof rollback === 'boolean') {
                applyLiquidGlassRemote(rollback, { persist: false });
            } else {
                void refreshLiquidGlass({ persist: false });
            }
            updateStatus(status, 'failed');
        }

        async function flushLiquidGlassWrites() {
            if (liquidGlassSaving) return;
            liquidGlassSaving = true;
            try {
                while (pendingLiquidGlassWrite !== null) {
                    const { enabled, write, operationId } = pendingLiquidGlassWrite;
                    pendingLiquidGlassWrite = null;
                    try {
                        await request('/webgl', {
                            method: 'PUT', type: 'application/json',
                            body: JSON.stringify({ webgl_enabled: enabled }),
                            keepalive: true,
                            isCurrent: () => write === liquidGlassWrite,
                        });
                        remoteLiquidGlassPreference = enabled;
                        if (write === liquidGlassWrite
                            && liquidGlassOperation?.operationId === operationId) {
                            liquidGlassOverride = null;
                            liquidGlassOperation = null;
                        }
                    } catch (error) {
                        if (error?.message === 'stale') continue;
                        const isCurrent = write === liquidGlassWrite
                            && liquidGlassOperation?.operationId === operationId;
                        // The cached value can predate another partition's
                        // write. Re-read the backend before deciding what the
                        // failed optimistic selection should roll back to.
                        let rollback = await reconcileRemote();
                        if (rollback === null) rollback = remoteLiquidGlassPreference;
                        if (isCurrent && write === liquidGlassWrite
                            && liquidGlassOperation?.operationId === operationId) {
                            liquidGlassOverride = null;
                            liquidGlassOperation = null;
                            if (typeof rollback === 'boolean') {
                                applyLiquidGlassRemote(rollback, { persist: false });
                            }
                            updateStatus(status, 'failed');
                        }
                        // Peers that still show this operation need the same
                        // rollback. They ignore it if they already moved on.
                        // Never persist the old value: that storage event could
                        // erase a newer selection in another tab.
                        publishLiquidGlassMessage({
                            type: 'rollback', operationId, enabled: rollback, failedEnabled: enabled,
                        });
                    }
                }
            } finally {
                liquidGlassSaving = false;
            }
        }

        async function reconcileRemote() {
            const write = liquidGlassWrite;
            try {
                const state = await request('/webgl');
                if (write !== liquidGlassWrite || remoteWebglSeen
                    || typeof state?.webgl_enabled !== 'boolean') return null;
                remoteLiquidGlassPreference = state.webgl_enabled;
                return state.webgl_enabled;
            } catch {
                return null;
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
                        try {
                            await request('/webgl?only_if_unconfigured=1', {
                                method: 'PUT', type: 'application/json', keepalive: true,
                                body: JSON.stringify({ webgl_enabled: storedLiquidGlassPreference }),
                                isCurrent: () => write === liquidGlassWrite,
                            });
                        } catch (error) {
                            if (error?.message !== 'changed') throw error;
                            // Another tab configured the backend after our GET.
                            // Its value wins; never overwrite it with the stale
                            // per-partition migration preference.
                            const remote = await reconcileRemote();
                            if (write === liquidGlassWrite && !remoteWebglSeen && remote !== null) {
                                applyLiquidGlassRemote(remote, { persist });
                            }
                            return;
                        }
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
            const operationId = nextLiquidGlassOperationId();
            liquidGlassOperation = { operationId, enabled };
            applyLiquidGlassLocal(enabled);
            const message = { type: 'set', operationId, enabled };
            if (liquidGlassChannel) {
                // Keep the string protocol for chat and older settings tabs.
                // New settings tabs process the structured message second so
                // they retain the operation id needed for rollback.
                liquidGlassChannel.postMessage(enabled ? 'on' : 'off');
            }
            publishLiquidGlassMessage(message);
            // Serialize writes and keep only the newest pending intent. This
            // prevents a slow earlier PUT from overwriting a rapid off→on→off.
            pendingLiquidGlassWrite = { enabled, write, operationId };
            void flushLiquidGlassWrites();
        });
        liquidGlassChannel?.addEventListener('message', event => {
            if (event.data === 'on' || event.data === 'off') {
                liquidGlassOperation = null;
                applyLiquidGlassLocal(event.data === 'on');
            } else {
                applyLiquidGlassMessage(event.data);
            }
        });
        window.addEventListener('storage', event => {
            if (event.key === liquidGlassSyncStorageKey) {
                if (!event.newValue) return;
                try {
                    applyLiquidGlassMessage(JSON.parse(event.newValue));
                } catch {
                    // Ignore malformed messages from other versions.
                }
                return;
            }
            if (event.key !== liquidGlassStorageKey) return;
            const enabled = (event.newValue ?? '1') !== '0';
            const message = readLiquidGlassSyncMessage();
            if (message && (message.enabled === enabled
                || (message.type === 'rollback' && message.failedEnabled === enabled))) {
                applyLiquidGlassMessage(message);
            }
            else {
                liquidGlassOperation = null;
                applyLiquidGlassLocal(enabled);
            }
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
