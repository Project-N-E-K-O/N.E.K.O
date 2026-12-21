/* Memory toggle loading, repair and save acknowledgement. */
(function (root) {
    'use strict';

    function createMemoryBrowserToggleSettings({
        window = root, document = window.document, translate, isLocationLimited, isMemoryStorageLimited,
    }) {
        const MEMORY_TOGGLE_REQUEST_TIMEOUT_MS = 30000;

        function renderMemoryToggle(setting) {
            const checkbox = document.getElementById(`${setting.id}-toggle-checkbox`);
            if (!checkbox) return;
            const limited = isLocationLimited();
            const busy = setting.phase === 'loading' || setting.phase === 'saving';
            const disabled = isMemoryStorageLimited() || setting.phase !== 'ready';
            const retry = document.getElementById(`${setting.id}-toggle-retry`);
            const repair = document.getElementById(`${setting.id}-toggle-repair`);
            if (busy && (document.activeElement === checkbox || document.activeElement === retry
                || (repair && repair.contains(document.activeElement)))) {
                setting.restoreFocus = true;
            }
            checkbox.disabled = disabled;
            checkbox.checked = !limited && (setting.phase === 'saving'
                ? setting.pendingEnabled : setting.enabled === true);
            checkbox.setAttribute('aria-busy', String(busy));
            const row = checkbox.closest('.memory-setting');
            if (row) row.classList.toggle('is-disabled', disabled);

            let statusKey = '';
            if (!limited) {
                if (setting.phase === 'error') statusKey = setting.repairable
                    ? 'memory.invalidToggleValue' : 'common.loadFailed';
                else if (setting.phase !== 'ready') statusKey = 'common.loading';
                else if (setting.saveFailed) statusKey = 'memory.saveFailedGeneral';
            }
            const valueKey = checkbox.checked ? 'memory.enabled' : 'memory.disabled';
            const statusFallback = statusKey === 'common.loading' ? '加载中...'
                : statusKey === 'common.loadFailed' ? '加载失败'
                : statusKey === 'memory.invalidToggleValue' ? '此设置的值无效，请选择开启或关闭来修复' : '保存失败';
            const textKey = setting.phase === 'ready' || limited ? valueKey
                : setting.repairable && setting.phase === 'error' ? 'common.loadFailed' : statusKey;
            const text = document.getElementById(`${setting.id}-toggle-text`);
            if (text) {
                text.setAttribute('data-i18n', textKey);
                text.textContent = translate(textKey, textKey === valueKey
                    ? (checkbox.checked ? '已开启' : '已关闭')
                    : textKey === 'common.loadFailed' ? '加载失败' : statusFallback);
            }
            const status = document.getElementById(`${setting.id}-toggle-status`);
            if (status) {
                status.hidden = !statusKey;
                if (statusKey) {
                    status.setAttribute('data-i18n', statusKey);
                    status.textContent = translate(statusKey, statusFallback);
                } else {
                    status.removeAttribute('data-i18n');
                    status.textContent = '';
                }
                status.parentElement.hidden = !statusKey;
                // 说明和状态占的是同一行：有状态要说的时候，说明让开
                const hint = document.getElementById(`${setting.id}-toggle-hint`);
                if (hint) hint.hidden = !!statusKey;
            }
            if (retry) retry.hidden = isMemoryStorageLimited() || setting.phase !== 'error';
            if (repair) repair.hidden = isMemoryStorageLimited() || setting.phase !== 'error' || !setting.repairable;
            if (!busy && setting.restoreFocus) {
                setting.restoreFocus = false;
                const target = setting.phase === 'error' ? retry : checkbox;
                const panel = checkbox.closest('.memory-aux-panel');
                if (document.activeElement === document.body && panel && !panel.hidden
                    && target && !target.disabled && !target.hidden && !isMemoryStorageLimited()) {
                    target.focus();
                }
            }
        }

        async function requestMemoryToggleConfig(setting, options = {}) {
            const controller = new window.AbortController();
            const timeout = window.setTimeout(() => controller.abort(), MEMORY_TOGGLE_REQUEST_TIMEOUT_MS);
            try {
                const resp = await window.fetch(setting.endpoint, { ...options, signal: controller.signal });
                // Keep the deadline active until the response body has also been read.
                const data = await resp.json();
                if (!resp.ok) {
                    const error = new Error(`Config request failed: ${resp.status}`);
                    error.repairable = resp.status === 503 && data && data.code === 'invalid_memory_setting';
                    throw error;
                }
                return data;
            } finally {
                window.clearTimeout(timeout);
            }
        }

        async function loadMemoryToggleConfig(setting) {
            if (isMemoryStorageLimited() || setting.phase === 'loading' || setting.phase === 'saving') return;
            setting.phase = 'loading';
            setting.repairable = false;
            renderMemoryToggle(setting);
            try {
                const data = await requestMemoryToggleConfig(setting);
                if (typeof data.enabled !== 'boolean') throw new Error('Invalid config value');
                setting.enabled = data.enabled;
                // A recovery read can confirm the requested value despite a lost save response.
                setting.saveFailed = setting.saveFailed && data.enabled !== setting.pendingEnabled;
                setting.phase = 'ready';
            } catch (error) {
                console.error('[MemoryBrowser] Failed to load setting:', setting.endpoint, error);
                setting.phase = 'error';
                setting.repairable = error.repairable === true;
            }
            renderMemoryToggle(setting);
        }

        async function saveMemoryToggleConfig(setting, enabled) {
            // Unknown legacy values require an explicit repair choice instead of a guessed toggle.
            const canRepair = setting.phase === 'error' && setting.repairable;
            if (isMemoryStorageLimited() || (setting.phase !== 'ready' && !canRepair)) {
                renderMemoryToggle(setting);
                return;
            }
            setting.pendingEnabled = enabled;
            setting.phase = 'saving';
            setting.repairable = false;
            setting.saveFailed = false;
            renderMemoryToggle(setting);
            try {
                const data = await requestMemoryToggleConfig(setting, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled })
                });
                if (data.success !== true || typeof data.enabled !== 'boolean') {
                    throw new Error('Config save was not confirmed');
                }
                setting.enabled = data.enabled;
                setting.phase = 'ready';
                renderMemoryToggle(setting);
            } catch (error) {
                console.error('[MemoryBrowser] Failed to save setting:', setting.endpoint, error);
                // A missing acknowledgement does not tell us whether the write happened.
                setting.saveFailed = true;
                setting.phase = 'idle';
                await loadMemoryToggleConfig(setting);
            }
        }

        return {
            renderMemoryToggle, loadMemoryToggleConfig, saveMemoryToggleConfig,
        };
    }

    root.createMemoryBrowserToggleSettings = createMemoryBrowserToggleSettings;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createMemoryBrowserToggleSettings };
    }
})(typeof window !== 'undefined' ? window : globalThis);
