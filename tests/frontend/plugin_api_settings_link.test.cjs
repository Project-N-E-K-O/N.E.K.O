// API 设置页的「Plugin API 设置」入口必须走应用内窗口（neko_plugin_dashboard），
// 不能被 target="_blank" 外链拦截器甩给系统浏览器（electronShell.openExternal）。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const PROJECT_ROOT = path.resolve(__dirname, '..', '..');
const SOURCE_PATH = path.join(PROJECT_ROOT, 'static', 'js', 'api_key_settings.js');
const TEMPLATE_PATH = path.join(PROJECT_ROOT, 'templates', 'api_key_settings.html');
const SETTINGS_URL = 'http://127.0.0.1:50111/api_key';
const source = fs.readFileSync(SOURCE_PATH, 'utf8');
const template = fs.readFileSync(TEMPLATE_PATH, 'utf8');

function sourceBetween(startMarker, endMarker) {
    const start = source.indexOf(startMarker);
    const end = source.indexOf(endMarker, start + startMarker.length);
    assert.notEqual(start, -1, `missing start marker: ${startMarker}`);
    assert.notEqual(end, -1, `missing end marker: ${endMarker}`);
    return source.slice(start, end);
}

// 载入 openPluginApiSettingsInApp + DOMContentLoaded 注册块，并触发 DOMContentLoaded。
const BOOT_SLICE = sourceBetween(
    'function openPluginApiSettingsInApp(',
    'function resolveCoreApiKeyForSave(',
);

function createLink({ id = null, href = null, inAppWindow = false, dialogStatus = null }) {
    const url = href === null ? null : new URL(href, SETTINGS_URL);
    return {
        id,
        dataset: inAppWindow ? { inAppWindow: 'true' } : {},
        href: url?.href,
        origin: url?.origin,
        protocol: url?.protocol,
        listeners: {},
        addEventListener(type, callback) {
            (this.listeners[type] ||= []).push(callback);
        },
        closest(selector) {
            if (selector === '#api-quick-start-dialog[open]' && dialogStatus) {
                return { querySelector: selector => selector === '#api-quick-start-link-status' ? dialogStatus : null };
            }
            return url && selector === 'a[target="_blank"][href]' ? this : null;
        },
        click(document, { type = 'click', button = 0, target = this } = {}) {
            const event = {
                type,
                button,
                target,
                defaultPrevented: false,
                preventDefault() { this.defaultPrevented = true; },
            };
            for (const node of [this, document]) {
                (node.listeners[type] || []).forEach(callback => callback(event));
            }
            return event;
        },
    };
}

function createStubWindow({ electronShell = null, openOrFocusWindow = null } = {}) {
    const openCalls = [];
    const win = {
        location: new URL(SETTINGS_URL),
        openCalls,
        open(url, name, features) {
            const opened = {
                closed: false,
                focusCalls: 0,
                messages: [],
                postMessage(message, target) { this.messages.push([message.type, target]); },
                location: {
                    href: '',
                    replace(target) { this.href = target; },
                },
                focus() { this.focusCalls += 1; },
            };
            openCalls.push({ url, name, features, window: opened });
            return opened;
        },
    };
    if (electronShell) win.electronShell = electronShell;
    if (openOrFocusWindow) win.openOrFocusWindow = openOrFocusWindow;
    return win;
}

function bootPage({ elements = new Map(), windowStub } = {}) {
    const win = windowStub || createStubWindow();
    const statuses = [];
    const context = vm.createContext({
        console,
        URL,
        showStatus: (message, type, { target }) => statuses.push({ message, type, target }),
        screen: { width: 1920, height: 1080 },
        document: {
            baseURI: SETTINGS_URL,
            listeners: {},
            addEventListener(type, callback) {
                (this.listeners[type] ||= []).push(callback);
            },
            getElementById: id => elements.get(id) || null,
        },
        window: win,
    });
    vm.runInContext(BOOT_SLICE, context, { filename: SOURCE_PATH });
    (context.document.listeners.DOMContentLoaded || []).forEach(callback => callback());
    return { document: context.document, win, statuses };
}

const PLUGIN_LINK_HREF = '/api/agent/user_plugin/dashboard?page=model-api';

test('template marks the Plugin API link as an in-app window entry', () => {
    assert.match(template, /id="plugin-api-settings-link"/);
    assert.match(template, /data-in-app-window="true"/);
    assert.ok(
        template.includes(`href="${PLUGIN_LINK_HREF}"`),
        'Plugin API anchor should keep the dashboard model-api href',
    );
});

test('external links that open in a new tab omit the referrer', () => {
    const settingsOrigin = new URL(SETTINGS_URL).origin;
    const newTabLinks = Array.from(template.matchAll(/<a\b[^>]*\starget="_blank"[^>]*>/gi), ([link]) => link);
    const externalLinks = newTabLinks.filter(link => {
        if (/\sid="chatgpt-authorization"/i.test(link)) return true;
        const href = link.match(/\shref="([^"]+)"/i)?.[1];
        if (!href) return false;
        const url = new URL(href, SETTINGS_URL);
        return url.origin !== settingsOrigin && ['http:', 'https:'].includes(url.protocol);
    });
    assert.ok(externalLinks.length > 0);
    for (const link of externalLinks) {
        const rel = link.match(/\srel="([^"]+)"/i)?.[1];
        assert.ok(rel?.split(/\s+/).includes('noreferrer'), link);
    }
});

test('Plugin API link opens the in-app dashboard window instead of the system browser', () => {
    const externalCalls = [];
    const pluginLink = createLink({ id: 'plugin-api-settings-link', href: PLUGIN_LINK_HREF, inAppWindow: true });
    const externalLink = createLink({ href: 'https://myaccount.console.aliyun.com/overview' });
    const elements = new Map([['plugin-api-settings-link', pluginLink]]);
    const { document, win } = bootPage({
        elements,
        windowStub: createStubWindow({
            electronShell: { openExternal: url => externalCalls.push(url) },
        }),
    });

    assert.ok(pluginLink.click(document).defaultPrevented, 'anchor default navigation should be prevented');
    assert.deepEqual(externalCalls, [], 'Plugin API entry must not go through shell.openExternal');
    assert.equal(win.openCalls.length, 1);

    const call = win.openCalls[0];
    assert.equal(call.name, 'neko_plugin_dashboard');
    const url = new URL(call.url);
    assert.equal(url.pathname, '/api/agent/user_plugin/dashboard');
    assert.equal(url.searchParams.get('page'), 'model-api');
    assert.equal(url.searchParams.get('yui_opener_origin'), 'http://127.0.0.1:50111');
    assert.ok(url.searchParams.get('v'), 'cache buster should be present');
    assert.match(call.features, /width=\d+,height=\d+/);
    assert.equal(win._openedWindows.neko_plugin_dashboard, call.window);
    assert.equal(call.window.focusCalls, 1);

    // 普通外链仍走系统浏览器
    assert.ok(externalLink.click(document).defaultPrevented);
    assert.deepEqual(externalCalls, ['https://myaccount.console.aliyun.com/overview']);
    assert.equal(win.openCalls.length, 1, 'external link must not open an in-app window');
});

test('middle-click on the contents of an external link inserted after initialization uses the system browser', () => {
    const externalCalls = [];
    const { document, win } = bootPage({
        windowStub: createStubWindow({
            electronShell: { openExternal: url => externalCalls.push(url) },
        }),
    });
    const href = 'https://docs.qq.com/aio/tutorial';
    const link = createLink({ href });
    const target = { closest: selector => link.closest(selector) };

    assert.equal(link.click(document, { type: 'auxclick', button: 2, target }).defaultPrevented, false);
    assert.ok(link.click(document, { type: 'auxclick', button: 1, target }).defaultPrevented);
    assert.deepEqual(externalCalls, [href]);
    assert.equal(win.openCalls.length, 0);
});

test('external links use native anchor navigation in a browser', () => {
    const { document, win } = bootPage();
    const link = createLink({ href: 'https://chatgpt.com/settings/usage' });

    assert.equal(link.click(document).defaultPrevented, false);
    assert.equal(link.click(document, { type: 'auxclick', button: 1 }).defaultPrevented, false);
    assert.equal(win.openCalls.length, 0);
});

test('Electron leaves same-origin links, other protocols, and canceled clicks to their own handlers', () => {
    const externalCalls = [];
    const { document, win } = bootPage({
        windowStub: createStubWindow({
            electronShell: { openExternal: url => externalCalls.push(url) },
        }),
    });
    for (const href of ['/voice_clone', 'mailto:support@example.com']) {
        assert.equal(createLink({ href }).click(document).defaultPrevented, false);
    }
    const handledLink = createLink({ href: 'https://example.com' });
    handledLink.addEventListener('click', event => event.preventDefault());
    assert.ok(handledLink.click(document).defaultPrevented);
    assert.deepEqual(externalCalls, []);
    assert.equal(win.openCalls.length, 0);
});

test('Electron shows a status message when opening the system browser fails', async () => {
    const dialogStatus = {};
    const failures = [
        { openExternal: async () => ({ success: false }), target: dialogStatus },
        { openExternal: async () => { throw new Error('IPC failed'); }, target: undefined },
    ];

    for (const { openExternal, target } of failures) {
        const { document, win, statuses } = bootPage({
            windowStub: createStubWindow({ electronShell: { openExternal } }),
        });
        win.t = key => key;
        const link = createLink({ href: 'https://example.com', dialogStatus: target });
        assert.ok(link.click(document).defaultPrevented);
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(statuses, [{ message: 'api.openExternalLinkFailed', type: 'error', target }]);
        assert.equal(win.openCalls.length, 0);
    }
});

test('middle-clicking the Plugin API entry reuses and reloads the tracked dashboard window', () => {
    const pluginLink = createLink({ id: 'plugin-api-settings-link', href: PLUGIN_LINK_HREF, inAppWindow: true });
    const elements = new Map([['plugin-api-settings-link', pluginLink]]);
    const { document, win } = bootPage({ elements });

    assert.equal(pluginLink.click(document, { type: 'auxclick', button: 2 }).defaultPrevented, false);
    assert.equal(win.openCalls.length, 0);
    pluginLink.click(document);
    const first = win.openCalls[0].window;
    assert.ok(pluginLink.click(document, { type: 'auxclick', button: 1 }).defaultPrevented);

    assert.equal(win.openCalls.length, 1, 'second click must not open another window');
    assert.ok(first.location.href, 'tracked window should be reloaded in place');
    const reloaded = new URL(first.location.href);
    assert.equal(reloaded.searchParams.get('page'), 'model-api');
    assert.ok(reloaded.searchParams.get('v'), 'reload should carry a cache buster');
    // 控制台不同源，消息不能限定成本页的来源；桌面端里光靠 focus() 叫不动它。
    assert.deepEqual(first.messages.at(-1), ['neko:restore-window', '*']);
    assert.equal(first.messages.length, 2);
});

test('openOrFocusWindow is preferred when common_dialogs.js is loaded', () => {
    const focusCalls = [];
    const pluginLink = createLink({ id: 'plugin-api-settings-link', href: PLUGIN_LINK_HREF, inAppWindow: true });
    const elements = new Map([['plugin-api-settings-link', pluginLink]]);
    const { document, win } = bootPage({
        elements,
        windowStub: createStubWindow({
            openOrFocusWindow: (url, name, features, options) => {
                focusCalls.push({ url, name, features, options });
                return { closed: false, focus() {}, location: { replace() {} } };
            },
        }),
    });

    pluginLink.click(document);
    assert.equal(win.openCalls.length, 0);
    assert.equal(focusCalls.length, 1);
    assert.equal(focusCalls[0].name, 'neko_plugin_dashboard');
    // options 对象诞生于 vm realm，原型不同，逐字段断言而非 deepEqual
    assert.equal(focusCalls[0].options.navigateOnReuse, true);
    assert.equal(new URL(focusCalls[0].url).searchParams.get('page'), 'model-api');
});
