(() => {
    'use strict';
    const api = '/api/theme-packages';
    const byId = name => document.getElementById('theme-' + name);
    const selection = byId('selection');
    const fileInput = byId('file');
    const preview = byId('preview');
    const apply = byId('apply');
    const effects = byId('effects');
    const retry = byId('retry');
    const install = byId('install');
    const status = byId('status');
    const t = key => window.t?.('themePackages.' + key) ?? key;
    const channelName = 'neko:theme-package';
    const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel(channelName) : null;
    let candidate = null;
    let busy = false;
    let ready = false;
    let statusKey = '';
    let active = '';
    let activeEffects = false;

    function syncEffects() {
        effects.checked = selection.value !== '' && selection.value === active && activeEffects;
        effects.disabled = busy || !ready || !selection.value;
    }

    function updateStatus(key) {
        statusKey = key;
        status.textContent = key ? t(key) : '';
    }

    async function request(path, options = {}) {
        const headers = {};
        if (options.method) {
            const config = await fetch('/api/config/page_config', { cache: 'no-store' });
            const token = (await config.json()).autostart_csrf_token;
            if (!config.ok || !token) throw Error('failed');
            headers['X-CSRF-Token'] = token;
            headers['Content-Type'] = options.type;
        }
        const response = await fetch(api + path, {
            method: options.method, body: options.body, headers, cache: 'no-store',
        });
        if (!response.ok) {
            const { error } = await response.json().catch(() => ({}));
            throw Error(['invalid', 'tooLarge', 'newer', 'changed'].includes(error) ? error : 'failed');
        }
        return response.status === 204 ? null : response.json();
    }

    async function run(operation) {
        if (busy) return;
        busy = true;
        selection.disabled = apply.disabled = effects.disabled = install.disabled = fileInput.disabled = retry.disabled = true;
        updateStatus('');
        try {
            await operation();
        } catch (error) {
            updateStatus(['invalid', 'tooLarge', 'newer', 'changed'].includes(error.message) ? error.message : 'failed');
        } finally {
            busy = false;
            selection.disabled = apply.disabled = !ready;
            effects.disabled = !ready || !selection.value;
            retry.hidden = ready;
            retry.disabled = false;
            install.disabled = !candidate;
            fileInput.disabled = false;
        }
    }

    async function refresh(preferred = null) {
        const state = await request('');
        selection.replaceChildren(new Option(t('default'), ''));
        for (const item of state.packages) {
            selection.add(new Option(item.author ? item.name + ' · ' + item.author : item.name, item.sha256));
        }
        active = state.active ?? '';
        activeEffects = state.effects_enabled;
        selection.value = preferred ?? active;
        ready = true;
        syncEffects();
    }

    function swatches(mode, colors) {
        const container = byId('preview-' + mode);
        container.replaceChildren();
        for (const value of Object.values(colors)) {
            const swatch = document.createElement('span');
            swatch.className = 'swatch';
            swatch.style.backgroundColor = value;
            swatch.setAttribute('aria-hidden', 'true');
            container.append(swatch);
        }
        container.parentElement.hidden = !container.childElementCount;
    }

    fileInput.addEventListener('change', () => run(async () => {
        candidate = null;
        preview.hidden = true;
        const file = fileInput.files[0];
        if (!file) return;
        if (file.size > 8 * 1024 * 1024) throw Error('tooLarge');
        const data = await request('/preview', { method: 'POST', type: 'application/zip', body: file });
        candidate = { file, sha256: data.sha256 };
        byId('preview-name').textContent = data.name;
        byId('preview-author').textContent = data.author || '—';
        const description = byId('preview-description');
        description.textContent = data.description;
        description.hidden = !data.description;
        byId('preview-compatibility').hidden = !data.ignored_fields;
        swatches('light', data.preview[0]);
        swatches('dark', data.preview[1]);
        preview.hidden = false;
    }));
    install.addEventListener('click', () => run(async () => {
        if (!candidate) return;
        const { sha256, file } = candidate;
        await request('/install?sha256=' + encodeURIComponent(sha256), {
            method: 'POST', type: 'application/zip', body: file,
        });
        preview.hidden = true;
        candidate = null;
        fileInput.value = '';
        await refresh(sha256);
        updateStatus('installed');
    }));
    selection.addEventListener('change', syncEffects);
    apply.addEventListener('click', () => run(async () => {
        const next = selection.value || null;
        const effectsEnabled = !!next && effects.checked;
        await request('/active', {
            method: 'PUT', type: 'application/json', body: JSON.stringify({ sha256: next, effects_enabled: effectsEnabled }),
        });
        active = next ?? '';
        activeEffects = effectsEnabled;
        if (channel) channel.postMessage('selected');
        else localStorage.setItem(channelName, String(Date.now()));
        updateStatus('applied');
    }));
    retry.addEventListener('click', () => run(refresh));
    window.addEventListener('localechange', () => {
        if (selection.options.length) selection.options[0].text = t('default');
        updateStatus(statusKey);
    });
    run(refresh);
})();
