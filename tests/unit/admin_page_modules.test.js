// Run each page's real classic-script sequence before DOMContentLoaded. A missing
// factory, eager read of an uninitialized setting or new undeclared global fails here.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');

function loadPage(name, modules) {
    const template = fs.readFileSync(path.join(ROOT, 'templates', name + '.html'), 'utf8');
    const scripts = [];
    const prefix = '/static/js/' + name;
    for (const [tag, src] of template.matchAll(/<script\b[^>]*\bsrc="([^"]+)"[^>]*>/g)) {
        const url = src.split('?')[0];
        if (url !== prefix + '.js' && !url.startsWith(prefix + '/')) continue;
        assert.match(src, /\?v=\{\{\s*static_asset_version\b/);
        assert.doesNotMatch(tag, /\s(?:async|defer)\b|\btype="module"/);
        scripts.push(url);
    }
    assert.deepEqual(scripts, [...modules.map(file => prefix + '/' + file), prefix + '.js']);

    const elements = new Map();
    const listeners = new Map();
    const document = {
        readyState: 'loading',
        getElementById: id => elements.get(id) || null,
        addEventListener() {},
        querySelectorAll: () => [],
    };
    for (const id of ['api-key-form', 'save-memory-btn', 'clear-memory-btn']) {
        elements.set(id, { addEventListener() {} });
    }
    const ctx = vm.createContext({
        document, location: { origin: 'http://neko.test', href: 'http://neko.test/' + name },
        console, setInterval() {}, setTimeout() {}, clearTimeout() {},
        addEventListener: (type, cb) => listeners.set(type, cb),
    });
    ctx.window = ctx;
    for (const url of scripts) {
        const text = fs.readFileSync(path.join(ROOT, url), 'utf8');
        vm.runInContext(text, ctx, { filename: url, timeout: 2000 });
    }
    return { ctx, document, elements, listeners };
}

function apiSettings() {
    return loadPage('api_key_settings', [
        'provider-dropdowns.js', 'model-panels.js', 'tooltips.js', 'connectivity-indicators.js',
    ]);
}

test('API settings keeps classic entry points for the template, ASR and model picker', () => {
    const { ctx } = apiSettings();
    for (const key of ['toggleModelConfig', 'navigateToCustomModelConfig', 'syncProviderSelectDropdowns',
        'initProviderSelectDropdown', 'fitProviderSelectDropdownMenu', 'initTooltips', 'updateLightStatus']) {
        assert.equal(typeof ctx[key], 'function', key);
    }
    assert.equal(ctx.navigateToCustomModelConfig('unknown'), false);
});

test('connectivity summary and error text follow the active language without HTML insertion', () => {
    const { ctx, elements } = apiSettings();
    const translations = {
        'api.decisionModelConfig': 'Decision',
        'connectivity.status.connected': 'Connected',
        'api.modelId': 'Model',
        'connectivity.error.test': 'Check the configuration',
    };
    ctx.t = key => translations[key] || key;
    elements.set('decisionModelId', { value: ' example ' });
    const light = {
        dataset: { modelType: 'decision', tooltipLabel: ctx.getCustomModelDisplayLabel('decision') },
        classList: { contains: name => name === 'connectivity-summary-light' },
        setAttribute(key, value) { this[key] = value; },
    };
    ctx.updateLightStatus(light, 'connected');
    assert.equal(light.title, 'Decision Connected\nModel: example');
    assert.equal(light['aria-label'], light.title);
    const error = { style: {} };
    ctx.updateErrorMessage(error, 'test', 'unused');
    assert.equal(error.textContent, 'Check the configuration');
    ctx.updateErrorMessage(error, 'unknown', '<strong>detail</strong>');
    assert.equal(error.textContent, '<strong>detail</strong>');
    assert.equal(error.innerHTML, undefined);
    ctx.updateErrorMessage(error, null);
    assert.equal(error.textContent, '');
    assert.equal(error.style.display, 'none');
});

test('API help chooses the roomier side and clamps its arrow and width to the viewport', () => {
    const { ctx } = apiSettings();
    ctx.innerHeight = 400;
    ctx.innerWidth = 500;
    const tooltip = {
        getBoundingClientRect: () => ({ width: 120, height: 90 }),
        setAttribute(key, value) { this[key] = value; },
        style: {
            removeProperty(key) { delete this[key]; },
            setProperty(key, value) { this[key] = value; },
        },
    };
    ctx.positionTooltip({ getBoundingClientRect: () => ({ left: 0, width: 12, top: 15, bottom: 27 }) }, tooltip);
    assert.equal(tooltip['data-position'], 'bottom');
    assert.equal(tooltip.style.left, '20px');
    assert.equal(tooltip.style['--arrow-left'], '15px');
    ctx.positionTooltip({ getBoundingClientRect: () => ({ left: 468, width: 16, top: 375, bottom: 391 }) }, tooltip);
    assert.equal(tooltip['data-position'], 'top');
    assert.equal(tooltip.style.left, '360px');
    assert.equal(tooltip.style['--arrow-left'], '105px');
});

function memoryBrowser() {
    return loadPage('memory_browser', [
        'row-transitions.js', 'sheet.js', 'toggle-settings.js', 'tutorial-settings.js', 'import-form.js',
    ]);
}

test('memory page keeps its legacy bridge and safe sheet rendering for dependent panels', () => {
    const { ctx, document } = memoryBrowser();
    assert.equal(ctx._memoryHasUnsavedChanges, false);
    for (const key of ['resetClickGuide', 'showTutorialResetNotice', 'closeMemoryBrowser']) {
        assert.equal(typeof ctx[key], 'function', key);
    }
    document.createElement = name => ({ name });
    const node = ctx.nekoMemorySheet.element('span', 'name', '<img src="invalid">');
    assert.equal(node.textContent, '<img src="invalid">');
    assert.equal(node.innerHTML, undefined);
});

test('toggle saves honor the current storage lock and confirm uncertain writes with one read', async () => {
    const { ctx, document } = memoryBrowser();
    const requests = [];
    let blocked = true;
    ctx.AbortController = AbortController;
    ctx.console = { error() {} };
    ctx.fetch = async (_endpoint, { method = 'GET' }) => {
        requests.push(method);
        const reply = method === 'POST' ? {} : { enabled: true };
        return { ok: true, json: async () => reply };
    };
    const api = ctx.createMemoryBrowserToggleSettings({
        window: ctx, document, isLocationLimited: () => blocked, isMemoryStorageLimited: () => blocked,
    });
    const setting = { id: 'review', phase: 'ready', enabled: false };
    await api.saveMemoryToggleConfig(setting, true);
    assert.deepEqual(requests, []);
    blocked = false;
    await api.saveMemoryToggleConfig(setting, true);
    assert.deepEqual(requests, ['POST', 'GET']);
    assert.equal(setting.enabled, true);
    assert.equal(setting.saveFailed, false);
    assert.equal(setting.phase, 'ready');
});

test('late tutorial persona replies cannot overwrite a newer panel title', async () => {
    const { ctx, document } = memoryBrowser();
    const pending = [];
    const titles = [];
    ctx.fetch = () => new Promise(resolve => pending.push(resolve));
    const api = ctx.createMemoryBrowserTutorialSettings({
        window: ctx, document, translate: (_key, _default, { name }) => name,
        setElementText: (_id, text) => titles.push(text),
    });
    const first = api.refreshTutorialPersonaName();
    const next = api.refreshTutorialPersonaName();
    pending[1]({ json: async () => ({ current_catgirl: 'second' }) });
    await next;
    pending[0]({ json: async () => ({ current_catgirl: 'first' }) });
    await first;
    assert.deepEqual(titles, ['second']);
});

test('import form follows the active character, keeps inputs frozen and snapshots the chosen target', async () => {
    const { ctx, document, elements } = memoryBrowser();
    let current = '';
    const trigger = {};
    const input = { files: [{ name: 'memo.md', size: 4, text: async () => 'test' }] };
    const button = { querySelector: () => null };
    elements.set('external-memory-files', input);
    elements.set('external-memory-import-btn', button);
    elements.set('memory-import-trigger', trigger);
    const visits = [];
    const api = ctx.createMemoryBrowserImportForm({
        window: ctx, document, getCurrentCatName: () => current,
        syncVisitMemoryTrigger: () => visits.push(current), setElementText() {}, translate: key => key,
    });
    api.updateExternalImportButton();
    assert.equal(trigger.disabled, true);
    current = 'first';
    api.updateExternalImportButton();
    assert.equal(trigger.disabled, false);
    assert.equal(button.disabled, false);
    ctx._memoryImportInProgress = true;
    api.freezeExternalImportChoices(true);
    const payload = api.buildExternalImportPayload(current);
    current = 'second';
    api.updateExternalImportButton();
    assert.equal(button.disabled, true);
    assert.equal(input.disabled, true);
    assert.deepEqual(visits, ['', 'first', 'second']);
    assert.equal((await payload).character_name, 'first');
    api.freezeExternalImportChoices(false);
    assert.equal(input.disabled, false);
    input.files.push({ name: 'other.zip', size: 1 });
    await assert.rejects(api.buildExternalImportPayload(current), /externalImportZipOnly/);
});

test('pagehide retires a pending exit animation before it can change the restored rows', async () => {
    const { ctx, document, elements } = memoryBrowser();
    elements.set('memory-chat-edit', { querySelector: () => null });
    ctx.Element = class { animate() {} };
    let release;
    const finished = new Promise(resolve => { release = resolve; });
    let repaints = 0;
    let completed = 0;
    const row = { classList: { add() {} }, animate: () => ({ finished, cancel: release }) };
    const api = ctx.createMemoryBrowserRowTransitions({
        window: ctx, document, renderChatEdit: () => { repaints++; },
    });
    assert.equal(api.getMemoryChatRowKey(row), api.getMemoryChatRowKey(row));
    assert.notEqual(api.getMemoryChatRowKey(row), api.getMemoryChatRowKey({}));
    api.exitChatItems([row], () => { completed++; });
    assert.equal(api.isExiting(), true);
    api.teardownMemoryRowExit();
    await new Promise(setImmediate);
    assert.equal(api.isExiting(), false);
    assert.equal(repaints, 1);
    assert.equal(completed, 0);
});
