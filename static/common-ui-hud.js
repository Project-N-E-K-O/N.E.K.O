/**
 * Live2D UI HUD - Agent任务HUD组件
 * 包含任务面板、任务卡片、HUD拖拽功能
 */

window.AgentHUD = window.AgentHUD || {};

// /chat and /chat_full also run in browsers. Only native Chat mirrors must
// leave the task/plugin HUD to Pet (or the standalone AgentHUD page).
window.AgentHUD.isNativeChatMirror = function () {
    const body = document.body;
    return !!(body && !body.classList.contains('agent-hud-standalone-page') &&
        !body.classList.contains('neko-pet-mode') &&
        body.classList.contains('electron-chat-window') && (
            window.nekoChatWindow || body.classList.contains('neko-electron-runtime') ||
            /Electron/i.test(navigator.userAgent || '')
        ));
};

function suppressAgentHudInChatMirror() {
    if (!window.AgentHUD.isNativeChatMirror()) return false;
    const hud = document.getElementById('agent-task-hud');
    // Handle a late runtime marker as well as an ordinary native startup.
    if (hud) {
        if (window.NekoPluginViews && window.NekoPluginViews.hasContent()) window.NekoPluginViews.clear();
        if (window.AgentHUD._view) {
            window.AgentHUD._view.destroy();
            window.AgentHUD._view = null;
        }
        hud.remove();
    }
    if (window.AgentHUD._updateRafId) cancelAnimationFrame(window.AgentHUD._updateRafId);
    if (window.AgentHUD._hideTimeout) clearTimeout(window.AgentHUD._hideTimeout);
    if (window.AgentHUD._lingerTimer) clearTimeout(window.AgentHUD._lingerTimer);
    if (window.AgentHUD._noticeTimer) clearInterval(window.AgentHUD._noticeTimer);
    window.AgentHUD._noticeTimer = null;
    window.AgentHUD._notices = null;
    window.AgentHUD._updateRafId = null;
    window.AgentHUD._hideTimeout = null;
    window.AgentHUD._lingerTimer = null;
    return true;
}

var PLUGIN_DASHBOARD_REDIRECT_URL = '/api/agent/user_plugin/dashboard';
const AGENT_TASK_HUD_COLLAPSED_KEY = 'agent-task-hud-collapsed-v2';
const AGENT_TASK_HUD_VISIBLE_KEY = 'neko-agent-taskhud-visible';
let _agentHudCsrfToken = '';

async function _getAgentHudMutationHeaders(forceRefresh) {
    try {
        const security = window.nekoLocalMutationSecurity;
        if (security && typeof security.getMutationHeaders === 'function') {
            if (forceRefresh && typeof security.refreshToken === 'function') {
                await security.refreshToken();
            }
            const headers = await security.getMutationHeaders();
            if (headers && typeof headers === 'object') {
                if (typeof headers['X-CSRF-Token'] === 'string' && headers['X-CSRF-Token']) {
                    _agentHudCsrfToken = headers['X-CSRF-Token'];
                }
                return headers;
            }
        }
    } catch (_) { /* fall back to page_config */ }
    if (forceRefresh) _agentHudCsrfToken = '';
    if (_agentHudCsrfToken) {
        return { 'X-CSRF-Token': _agentHudCsrfToken };
    }
    try {
        const resp = await fetch('/api/config/page_config', { cache: 'no-store' });
        const cfg = resp.ok ? await resp.json() : null;
        const token = cfg && cfg.autostart_csrf_token;
        if (typeof token === 'string' && token) {
            _agentHudCsrfToken = token;
            return { 'X-CSRF-Token': token };
        }
    } catch (_) { /* guarded POST will surface rejection */ }
    return {};
}

async function _agentHudMutationFetch(url, options) {
    async function send(forceRefresh) {
        const csrfHeaders = await _getAgentHudMutationHeaders(forceRefresh);
        return fetch(url, Object.assign({}, options, {
            headers: Object.assign({}, (options && options.headers) || {}, csrfHeaders),
        }));
    }
    const response = await send(false);
    if (response.status !== 403 || typeof response.clone !== 'function') return response;
    try {
        const payload = await response.clone().json();
        if (!payload || payload.error_code !== 'csrf_validation_failed') return response;
    } catch (_) {
        return response;
    }
    return send(true);
}

// [ARCHIVED / ALPHA] 完整「节能模式」已整体归档并移除入口（桌面端默认关闭、仅 alpha flag 启用），
// 「节能探身」在贴边探身裁剪期间仍复用此处悬浮窗抑制逻辑，兼容代码保留不清理。
// 桌面版的节能模式 / 节能探身（N.E.K.O.-PC，Windows/macOS）正把桌宠窗口裁到模型附近：这时不显示任务悬浮窗
// （owner 2026-11-26 定；离模型远的悬浮窗本来也会被裁掉）。裁剪期间壳才挂
// __nekoNiriPetPhysicalCrop；__nekoLive2DPeekHostStage 只在 Windows/macOS 的壳里有，用来和 Linux
// 上常开的物理裁剪分开。没有 isActive 就当没在裁剪（和 avatar-popup-common.js 同一口径）。
function isPetPowerSaveCropActive() {
    try {
        const crop = window.__nekoNiriPetPhysicalCrop;
        if (!crop || !window.__nekoLive2DPeekHostStage) return false;
        return typeof crop.isActive === 'function' && crop.isActive() === true;
    } catch (_) {
        return false;
    }
}
window.AgentHUD.isPetPowerSaveCropActive = isPetPowerSaveCropActive;

function isAgentTaskHudVisiblePreferenceEnabled() {
    try {
        return localStorage.getItem(AGENT_TASK_HUD_VISIBLE_KEY) !== 'false';
    } catch (_) {
        return true;
    }
}

function setAgentTaskHudVisiblePreferenceEnabled(enabled) {
    try {
        localStorage.setItem(AGENT_TASK_HUD_VISIBLE_KEY, enabled ? 'true' : 'false');
    } catch (_) {}
}

// 悬浮窗显不显示由 agent 进程记着（喵能力界面「设置 → 内置能力」里改，app/agent_task_hud.py），
// 跟着状态快照的 task_hud_visible 过来；本地存储只是它的镜像，让同步读偏好的老代码照旧工作。
// options.ifUnset：后端还没存过值时才写（补交本页以前的设置用），不会盖掉用户在这期间做的选择。
window.AgentHUD.saveTaskHudPreference = function (visible, options) {
    try {
        const command = { command: 'set_task_hud_visible', value: !!visible };
        if (options && options.ifUnset === true) command.if_unset = true;
        const url = '/api/agent/command';
        const body = JSON.stringify(command);
        const security = window.nekoLocalMutationSecurity;
        const cachedToken = (
            security && typeof security.peekCachedToken === 'function'
                ? security.peekCachedToken()
                : ''
        ) || _agentHudCsrfToken || '';
        // Sync fast path when token is already cached OR when nekoLocalMutationSecurity is absent
        // (preserving synchronous fetch dispatch + zero extra page_config calls in unit harnesses,
        // while still refreshing & retrying once if the backend returns 403 csrf_validation_failed).
        if (cachedToken || !security || typeof security.getMutationHeaders !== 'function') {
            const headers = cachedToken
                ? { 'Content-Type': 'application/json', 'X-CSRF-Token': cachedToken }
                : { 'Content-Type': 'application/json' };
            return fetch(url, { method: 'POST', headers: headers, body: body })
                .then(async function (r) {
                    if (r && r.status === 403 && typeof r.clone === 'function') {
                        let shouldRetryCsrf = false;
                        try {
                            const errPayload = await r.clone().json();
                            shouldRetryCsrf = Boolean(errPayload && errPayload.error_code === 'csrf_validation_failed');
                        } catch (_) { /* keep original 403 */ }
                        if (shouldRetryCsrf) {
                            const csrfHeaders = await _getAgentHudMutationHeaders(true);
                            const retryResp = await fetch(url, {
                                method: 'POST',
                                headers: Object.assign({ 'Content-Type': 'application/json' }, csrfHeaders),
                                body: body,
                            });
                            return !!(retryResp && retryResp.ok);
                        }
                    }
                    return !!(r && r.ok);
                })
                .catch(function () { return false; });
        }
        return _agentHudMutationFetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: body
        }).then(function (r) { return !!(r && r.ok); }).catch(function () { return false; });
    } catch (_) {
        return Promise.resolve(false);
    }
};

let agentTaskHudPreferenceHandedIn = false;
// 后端一直存不上（比如配置目录只读）时，不要每份快照都再发一次。
const AGENT_TASK_HUD_HAND_IN_TRIES = 3;
let agentTaskHudPreferenceHandInTries = 0;
// 本页最后照着做的值。本地存储是同源页面共用的，另一页先写了同一个值，本页的复选框和悬浮窗也还得自己改。
let agentTaskHudPreferenceApplied = null;

// 返回 true 表示本页照着新值改了。
window.AgentHUD.syncTaskHudPreference = function (value) {
    if (typeof value !== 'boolean') {
        // 后端还没记过：本地关过的（以前在小面板里关的）交给后端一次，喵能力界面上才看得到它是关的。
        // 没交上（请求失败）就等下一份快照再交，最多交 AGENT_TASK_HUD_HAND_IN_TRIES 次。
        if (value === null && !agentTaskHudPreferenceHandedIn
            && agentTaskHudPreferenceHandInTries < AGENT_TASK_HUD_HAND_IN_TRIES
            && !isAgentTaskHudVisiblePreferenceEnabled()) {
            agentTaskHudPreferenceHandedIn = true;
            agentTaskHudPreferenceHandInTries += 1;
            window.AgentHUD.saveTaskHudPreference(false, { ifUnset: true }).then(function (ok) {
                if (!ok) agentTaskHudPreferenceHandedIn = false;
            });
        }
        return false;
    }
    // 复选框每次都对一遍：小面板里点了却没改动后端时，它可能和后端的值不一样。
    ['live2d', 'vrm', 'mmd', 'pngtuber'].forEach(function (prefix) {
        const checkbox = document.getElementById(`${prefix}-agent-taskhud`);
        if (checkbox && checkbox.checked !== value) {
            checkbox.checked = value;
            if (typeof checkbox._updateStyle === 'function') checkbox._updateStyle();
        }
    });
    if (agentTaskHudPreferenceApplied === value && isAgentTaskHudVisiblePreferenceEnabled() === value) return false;
    agentTaskHudPreferenceApplied = value;
    if (isAgentTaskHudVisiblePreferenceEnabled() !== value) setAgentTaskHudVisiblePreferenceEnabled(value);
    if (typeof window.checkAndToggleTaskHUD === 'function') {
        window.checkAndToggleTaskHUD();
    } else if (!value && typeof window.AgentHUD.hideAgentTaskHUD === 'function') {
        window.AgentHUD.hideAgentTaskHUD();
    }
    return true;
};

function appendPluginDashboardOpenerOrigin(url) {
    const target = new URL(url, document.baseURI || window.location.href);
    if (window.location && window.location.origin) {
        target.searchParams.set('yui_opener_origin', window.location.origin);
    }
    return target.toString();
}

function getPluginDashboardRedirectUrl() {
    return appendPluginDashboardOpenerOrigin(PLUGIN_DASHBOARD_REDIRECT_URL);
}

var PLUGIN_DASHBOARD_WINDOW_NAME = 'neko_plugin_dashboard';
// 事务所是另一扇窗：名字和大小同 frontend/plugin-manager/src/utils/openAgency.ts，桌面壳也按这个名字认它
var AGENCY_WINDOW_NAME = 'neko_agency';
var POWER_DASHBOARD_HANDSHAKE_TIMEOUT_MS = 8000;
// 两扇窗各记一份：readyOrigin、readyWindow 是报过到的那扇；pending* 是还在载入的那扇，等它报到再告诉它去哪
var _powerLinks = {};
[PLUGIN_DASHBOARD_WINDOW_NAME, AGENCY_WINDOW_NAME].forEach(function (name) {
    _powerLinks[name] = { readyOrigin: '', readyWindow: null, pendingRef: null, pendingWindow: null, pendingAt: 0 };
});

var ALLOWED_POWER_PAGES = {
    'model-api': true,
    knowledge: true,
    commission: true,
    familiar: true,
    agency: true,
    plugin: true
};
var ALLOWED_POWER_TABS = {
    overview: true,
    trace: true,
    diff: true,
    plan: true,
    artifacts: true,
    familiars: true,
    activity: true,
    rules: true,
    notes: true,
    reviews: true,
    preferences: true
};

function normalizePowerDetailRef(ref) {
    if (!ref || typeof ref !== 'object') return null;
    const page = typeof ref.page === 'string' ? ref.page.trim() : '';
    if (!page || !ALLOWED_POWER_PAGES[page]) return null;
    const normalized = { page };
    if (typeof ref.commission === 'string' && ref.commission.trim()) {
        normalized.commission = ref.commission.trim();
    }
    if (typeof ref.familiar === 'string' && ref.familiar.trim()) {
        normalized.familiar = ref.familiar.trim();
    }
    if (typeof ref.plugin === 'string' && ref.plugin.trim()) {
        normalized.plugin = ref.plugin.trim();
    }
    if (typeof ref.project === 'string' && ref.project.trim()) {
        normalized.project = ref.project.trim();
    }
    if (typeof ref.tab === 'string' && ALLOWED_POWER_TABS[ref.tab.trim()]) {
        normalized.tab = ref.tab.trim();
    }
    return normalized;
}

function buildPluginDashboardUrl(ref) {
    const target = new URL(PLUGIN_DASHBOARD_REDIRECT_URL, document.baseURI || window.location.href);
    if (window.location && window.location.origin) {
        target.searchParams.set('yui_opener_origin', window.location.origin);
    }
    const normalized = normalizePowerDetailRef(ref);
    if (normalized) {
        target.searchParams.set('page', normalized.page);
        if (normalized.commission) target.searchParams.set('commission', normalized.commission);
        if (normalized.familiar) target.searchParams.set('familiar', normalized.familiar);
        if (normalized.plugin) target.searchParams.set('plugin', normalized.plugin);
        if (normalized.project) target.searchParams.set('project', normalized.project);
        if (normalized.tab) target.searchParams.set('tab', normalized.tab);
    }
    return target.toString();
}

function setPendingPowerRef(link, ref, targetWindow) {
    link.pendingRef = ref || null;
    link.pendingWindow = ref ? targetWindow : null;
    link.pendingAt = ref ? Date.now() : 0;
}

function invalidatePowerHandshake(windowName) {
    const link = _powerLinks[windowName];
    link.readyOrigin = '';
    link.readyWindow = null;
    setPendingPowerRef(link, null);
}

window.addEventListener('message', function (event) {
    try {
        if (!event || !event.data) return;
        const msgType = event.data.type;
        if (msgType === 'neko:power_dashboard_unloading') {
            Object.keys(_powerLinks).forEach(function (name) {
                const link = _powerLinks[name];
                if (!link.readyWindow || event.source !== link.readyWindow || event.origin !== link.readyOrigin) return;
                link.readyOrigin = '';
                link.readyWindow = null;
                if (link.pendingWindow === event.source) setPendingPowerRef(link, null);
            });
            return;
        }
        if (msgType !== 'neko:power_dashboard_ready') return;
        const name = Object.keys(_powerLinks).find(function (each) {
            const known = window._openedWindows && window._openedWindows[each];
            return known && !known.closed && event.source === known;
        });
        if (!name) return;
        const link = _powerLinks[name];
        const opened = window._openedWindows[name];
        if (typeof event.origin === 'string' && event.origin && event.origin !== 'null') {
            link.readyOrigin = event.origin;
            link.readyWindow = opened;
            if (link.pendingRef && link.pendingWindow === opened && typeof opened.postMessage === 'function') {
                const pendingRef = link.pendingRef;
                setPendingPowerRef(link, null);
                try {
                    opened.postMessage({ type: 'neko:navigate_power', ref: pendingRef }, event.origin);
                } catch (_) { /* ignore */ }
            }
        }
    } catch (_) { /* ignore */ }
});

function buildPluginDashboardWindowFeatures() {
    const width = Math.min(1280, Math.round(screen.width * 0.8));
    const height = Math.min(900, Math.round(screen.height * 0.8));
    const left = Math.max(0, Math.floor((screen.width - width) / 2));
    const top = Math.max(0, Math.floor((screen.height - height) / 2));
    return `width=${width},height=${height},left=${left},top=${top},menubar=no,toolbar=no,location=no,status=no,resizable=yes,scrollbars=yes`;
}

function buildAgencyWindowFeatures() {
    const across = Number(screen.availWidth || screen.width) || 1440;
    const down = Number(screen.availHeight || screen.height) || 900;
    const width = Math.round(Math.max(960, Math.min(1440, across * 0.85)));
    const height = Math.round(Math.max(640, Math.min(900, down * 0.85)));
    const left = (Number(screen.availLeft) || 0) + Math.max(0, Math.round((across - width) / 2));
    const top = (Number(screen.availTop) || 0) + Math.max(0, Math.round((down - height) / 2));
    return `popup,width=${width},height=${height},left=${left},top=${top}`;
}

// 锤子按钮：打开喵能力界面（插件服务的 /ui/，和小面板里「管理面板」是同一个窗口）。
// 无参时窗口已经开着只把它叫到前面（navigateOnReuse: false）：不重新载入、不改大小；
// 传入结构化深链 ref 时，若当前开窗者持有未关闭句柄且已知控制台 origin，走跨源 postMessage 无刷新切路由并聚焦，
// 否则拼接 /api/agent/user_plugin/dashboard?... 直接打开。
// ref.page 是 'agency' 时打开的是事务所那扇窗：带 familiar 就去那只使魔的对话；不带就是「只说打开事务所」，
// 已经开着时停在正在看的那一页、只叫到前面（重新载入会丢掉没发出去的话）。
// 和控制台一样必须走主服务的跳转地址：桌面壳只给它开出来的窗口挂上窗口按钮和「叫回来」。
window.AgentHUD.openPowerWindow = function (ref) {
    const normalizedRef = normalizePowerDetailRef(ref);
    const toAgency = !!normalizedRef && normalizedRef.page === 'agency';
    const windowName = toAgency ? AGENCY_WINDOW_NAME : PLUGIN_DASHBOARD_WINDOW_NAME;
    const link = _powerLinks[windowName];
    const features = toAgency ? buildAgencyWindowFeatures() : buildPluginDashboardWindowFeatures();
    const existingWindow = window._openedWindows && window._openedWindows[windowName];

    if (normalizedRef && !(toAgency && !normalizedRef.familiar)) {
        if (existingWindow && !existingWindow.closed) {
            if (link.pendingWindow === existingWindow && link.readyWindow !== existingWindow) {
                const pendingAgeMs = Date.now() - link.pendingAt;
                if (link.pendingAt > 0 && pendingAgeMs >= 0 && pendingAgeMs < POWER_DASHBOARD_HANDSHAKE_TIMEOUT_MS) {
                    // Dashboard window is still booting and has not yet sent neko:power_dashboard_ready.
                    // Update the pending target so the handshake listener delivers the latest ref once mounted.
                    link.pendingRef = normalizedRef;
                    if (typeof window.requestOpenedWindowRestore === 'function') {
                        window.requestOpenedWindowRestore(existingWindow);
                    }
                    try {
                        existingWindow.focus();
                    } catch (_) {}
                    return existingWindow;
                }
                // Handshake timed out (e.g. error page or non-loopback origin): clear stale pending state
                // and fall through to URL navigation below to self-heal.
                setPendingPowerRef(link, null);
            }
            // Only navigate via postMessage after the matching window has completed its
            // neko:power_dashboard_ready handshake, so messages are never dropped while loading.
            if (link.readyOrigin && link.readyWindow === existingWindow && typeof existingWindow.postMessage === 'function') {
                try {
                    setPendingPowerRef(link, null);
                    existingWindow.postMessage({ type: 'neko:navigate_power', ref: normalizedRef }, link.readyOrigin);
                    if (typeof window.requestOpenedWindowRestore === 'function') {
                        window.requestOpenedWindowRestore(existingWindow);
                    }
                    existingWindow.focus();
                    return existingWindow;
                } catch (_) { /* Fall back to URL navigation below. */ }
            }
        }
        const deepUrl = buildPluginDashboardUrl(normalizedRef);
        invalidatePowerHandshake(windowName);
        let deepOpened = null;
        if (typeof window.openOrFocusWindow === 'function') {
            deepOpened = window.openOrFocusWindow(deepUrl, windowName, features, {
                navigateOnReuse: true,
                preserveGeometryOnReuse: true
            });
        } else if (existingWindow && !existingWindow.closed) {
            try {
                existingWindow.location.href = deepUrl;
                deepOpened = existingWindow;
            } catch (_) {
                deepOpened = window.open(deepUrl, windowName, features);
            }
        } else {
            deepOpened = window.open(deepUrl, windowName, features);
        }
        if (deepOpened) {
            if (!window._openedWindows) window._openedWindows = {};
            setPendingPowerRef(link, normalizedRef, deepOpened);
            window._openedWindows[windowName] = deepOpened;
            try {
                deepOpened.focus();
            } catch (_) {}
        }
        return deepOpened;
    }

    setPendingPowerRef(link, null);
    const targetUrl = toAgency
        ? buildPluginDashboardUrl(normalizedRef)
        : new URL(getPluginDashboardRedirectUrl(), document.baseURI || window.location.href).toString();
    let openedWindow = null;
    if (typeof window.openOrFocusWindow === 'function') {
        openedWindow = window.openOrFocusWindow(targetUrl, windowName, features, {
            navigateOnReuse: false,
            preserveGeometryOnReuse: true
        });
    } else if (existingWindow && !existingWindow.closed) {
        openedWindow = existingWindow;
    } else {
        openedWindow = window.open(targetUrl, windowName, features);
    }
    if (openedWindow) {
        if (!window._openedWindows) {
            window._openedWindows = {};
        }
        if (window._openedWindows[windowName] !== openedWindow) {
            invalidatePowerHandshake(windowName);
        }
        window._openedWindows[windowName] = openedWindow;
        try {
            openedWindow.focus();
        } catch (_) {}
    }
    return openedWindow;
};

window.addEventListener('neko:open-power-detail', function (event) {
    try {
        const ref = event && event.detail ? event.detail : null;
        if (ref && window.AgentHUD && typeof window.AgentHUD.openPowerWindow === 'function') {
            window.AgentHUD.openPowerWindow(ref);
        }
    } catch (_) { /* ignore */ }
});

function appendCacheBuster(url) {
    var separator = typeof url === 'string' && url.indexOf('?') >= 0 ? '&' : '?';
    return `${url}${separator}v=${Date.now()}`;
}

function isStandaloneAgentHudPage() {
    try {
        return !!(document.body && document.body.classList.contains('agent-hud-standalone-page'));
    } catch (_) {
        return false;
    }
}

function isAgentHudSuppressedByGoodbye() {
    if (isStandaloneAgentHudPage()) return false;
    try {
        if (typeof window.isNekoGoodbyeResourceSuspendingOrSuspended === 'function' &&
            window.isNekoGoodbyeResourceSuspendingOrSuspended()) {
            return true;
        }
        if (typeof window.isNekoGoodbyeModeActive === 'function' && window.isNekoGoodbyeModeActive()) {
            return true;
        }
    } catch (_) { /* ignore */ }
    return false;
}

function setAgentHudDraggingState(active) {
    try {
        if (document.body) {
            document.body.classList.toggle('neko-agent-hud-dragging', !!active);
        }
        window.dispatchEvent(new CustomEvent('neko-agent-hud-drag-state', {
            detail: { dragging: !!active }
        }));
    } catch (_) {}
}

/**
 * 精简 AI 生成的冗长任务描述为用户友好的短文本
 * 例: "设置一个15分钟后的一次性提醒，内容为'起来活动'" → "15分钟后 起来活动"
 * 例: "打开浏览器搜索今天的天气" → "搜索今天的天气"
 */
window.AgentHUD._shortenDesc = function (desc) {
    if (!desc) return desc;
    let s = desc.trim();
    // 去掉开头的冗余动词
    s = s.replace(/^(请|帮我?|帮忙|设置一个?|创建一个?|添加一个?|发送一[条个]?|执行|进行|打开|启动|调用|运行)\s*/, '');
    // 去掉"的一次性提醒"
    s = s.replace(/的一次性提醒/g, '');
    // "，内容为'xxx'" → " xxx"
    s = s.replace(/[，,]\s*(内容[为是]|提醒内容[为是])\s*['""\u2018\u2019\u201C\u201D「」]?/g, ' ');
    // "提醒用户" → ""
    s = s.replace(/提醒用户/g, '');
    // 去掉引号
    s = s.replace(/['""\u2018\u2019\u201C\u201D「」]/g, '');
    // 去掉尾部的"的提醒"
    s = s.replace(/[的地得]?提醒$/, '');
    s = s.trim().replace(/^[，,。.、\s]+|[，,。.、\s]+$/g, '');
    return s.slice(0, 50) || desc.slice(0, 50);
};

window.AgentHUD.TERMINAL_LINGER_MS = 25000;

window.AgentHUD.isStickyTerminalTask = function (task) {
    if (!task || typeof task !== 'object') return false;
    const status = task.status;
    if (status === 'failed' || status === 'blocked') return true;
    if (status === 'completed') {
        if (task.familiar && task.familiar.leveled) return true;
        if (task.has_artifacts === true) return true;
    }
    return false;
};

window.AgentHUD._resolveCommissionRef = function (task) {
    if (!task || typeof task !== 'object') return null;
    const direct = normalizePowerDetailRef(task.commission_ref);
    if (direct) return direct;
    const rawType = task.type || task.source || '';
    const hasFamiliarContext = rawType === 'task_agent'
        || Boolean(task.familiar && typeof task.familiar === 'object')
        || task.has_plan === true
        || task.has_artifacts === true;
    if (!hasFamiliarContext || !task.id) return null;
    const ref = {
        page: 'commission',
        commission: String(task.id),
        tab: (task.has_plan === true || (task.question && task.question.plan_approval === true)) ? 'plan' : 'overview'
    };
    if (task.familiar && typeof task.familiar.session_id === 'string' && task.familiar.session_id.trim()) {
        ref.familiar = task.familiar.session_id.trim();
    }
    return ref;
};

// 点小窗里的一件差事去哪：有使魔在办的，去事务所里那只使魔的对话，和控制台里点使魔卡片一样；
// 还没定谁来办的、插件直接办的，没有对话可去，照旧打开控制台的委托详情。
// （替频道带话的使魔不在事务所里，它不领委托，小窗里也就没有它的差事。）
window.AgentHUD._resolveTaskTarget = function (task) {
    const ref = this._resolveCommissionRef(task);
    return ref && ref.page === 'commission' && ref.familiar ? { page: 'agency', familiar: ref.familiar } : ref;
};

window.AgentHUD._notifyTaskSnapshotChanged = function (tasks) {
    try {
        if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
            window.dispatchEvent(new CustomEvent('neko:agent-tasks-updated', {
                detail: { tasks: Array.isArray(tasks) ? tasks : [] }
            }));
        }
    } catch (_) { /* ignore */ }
};

window.AgentHUD.dismissTerminalTask = function (taskId) {
    if (!taskId) return false;
    const id = String(taskId);
    // 收走的这一件记一分钟：后端的终态推送、收走前就发出的进度和快照可能比「停下」请求的回复晚到，
    // 晚到的那些不再把它加回来（app-websocket.js 的 isLateWordOfDismissedTask 认这张表）
    const now = Date.now();
    if (!window._agentDismissedTaskIds) window._agentDismissedTaskIds = new Map();
    window._agentDismissedTaskIds.forEach((entry, key) => { if (!(entry && entry.until > now)) window._agentDismissedTaskIds.delete(key); });
    window._agentDismissedTaskIds.set(id, { at: now, until: now + 60000 });
    if (window._agentTaskRemoveTimers && window._agentTaskRemoveTimers.has(id)) {
        clearTimeout(window._agentTaskRemoveTimers.get(id));
        window._agentTaskRemoveTimers.delete(id);
    }
    if (window._agentTaskMap && typeof window._agentTaskMap.delete === 'function') {
        window._agentTaskMap.delete(id);
    }
    if (this._taskFirstSeen) delete this._taskFirstSeen[id];
    if (this._taskStatusById) delete this._taskStatusById[id];
    if (this._taskTerminalAt) delete this._taskTerminalAt[id];
    const remaining = window._agentTaskMap && typeof window._agentTaskMap.values === 'function'
        ? Array.from(window._agentTaskMap.values())
        : [];
    this.updateAgentTaskHUD({
        success: true,
        tasks: remaining,
        total_count: remaining.length,
        running_count: remaining.filter(t => t.status === 'running' || t.status === 'waiting_user').length,
        queued_count: remaining.filter(t => t.status === 'queued').length,
        completed_count: remaining.filter(t => t.status === 'completed').length,
        failed_count: remaining.filter(t => t.status === 'failed').length,
        timestamp: new Date().toISOString()
    });
    if (typeof window.checkAndToggleTaskHUD === 'function') {
        window.checkAndToggleTaskHUD();
    }
    return true;
};

window.AgentHUD._getTaskRawDesc = function (task) {
    const params = task && task.params ? task.params : {};
    return params.description || params.instruction || '';
};

const AGENT_HUD_MISSING_UI_NOTICE_SENTINEL = '__NEKO_UI_NOTICE_MISSING__';

function _renderAgentHudUiNoticePart(part, depth) {
    if (depth > 8) return '';
    if (typeof part === 'string') return part;
    if (!part || typeof part !== 'object' || Array.isArray(part)) return '';
    if (Array.isArray(part.parts)) {
        const joiner = typeof part.joiner === 'string' ? part.joiner : '';
        return part.parts.map(function (child) {
            return _renderAgentHudUiNoticePart(child, depth + 1);
        }).join(joiner);
    }
    if (typeof part.key === 'string' && part.key.trim()) {
        const key = part.key.trim();
        const rawParams = part.params && typeof part.params === 'object' && !Array.isArray(part.params)
            ? part.params
            : null;
        let resolved = null;
        if (rawParams) {
            resolved = {};
            Object.keys(rawParams).forEach(function (k) {
                const v = rawParams[k];
                resolved[k] = (v && typeof v === 'object')
                    ? _renderAgentHudUiNoticePart(v, depth + 1)
                    : (v == null ? '' : v);
            });
        }
        // 有的翻译函数会把参数填好，有的不填，留到下面补。参数的值里自己带着 {…}（比如任务标题）时，
        // 先放一个记号，等下面那一遍换成原文，值里的 {…} 就不会被当成占位符。
        const given = resolved ? Object.assign({}, resolved) : null;
        Object.keys(given || {}).forEach(function (k) {
            if (typeof given[k] === 'string' && given[k].includes('{')) given[k] = '\uE000' + k + '\uE000';
        });
        const arg = resolved
            ? Object.assign({}, given, { defaultValue: AGENT_HUD_MISSING_UI_NOTICE_SENTINEL })
            : AGENT_HUD_MISSING_UI_NOTICE_SENTINEL;
        let translated = '';
        try {
            if (typeof window.safeT === 'function') {
                const fromSafe = window.safeT(key, arg);
                if (typeof fromSafe === 'string' && fromSafe && fromSafe !== key && fromSafe !== AGENT_HUD_MISSING_UI_NOTICE_SENTINEL) {
                    translated = fromSafe;
                }
            }
            if (!translated && typeof window.t === 'function') {
                const fromT = window.t(key, resolved ? arg : undefined);
                if (typeof fromT === 'string' && fromT && fromT !== key && fromT !== AGENT_HUD_MISSING_UI_NOTICE_SENTINEL) {
                    translated = fromT;
                }
            }
        } catch (_) {
            translated = '';
        }
        if (translated) {
            if (resolved) {
                translated = translated.replace(/\{\{([a-zA-Z0-9_]+)\}\}|\{([a-zA-Z0-9_]+)\}|\uE000([a-zA-Z0-9_]+)\uE000/g, function (match, dbl, sgl, held) {
                    const name = dbl || sgl || held || '';
                    return Object.prototype.hasOwnProperty.call(resolved, name)
                        ? (resolved[name] == null ? '' : String(resolved[name]))
                        : match;
                });
            }
            return translated;
        }
        return typeof part.fallback === 'string' ? part.fallback : '';
    }
    return typeof part.fallback === 'string' ? part.fallback : '';
}

window.AgentHUD._renderUiNotice = function (notice, opts) {
    if (!notice || typeof notice !== 'object') return '';
    const excludePrefix = Boolean(opts && opts.excludePrefix);
    if (typeof window.translateUiNotice === 'function') {
        try {
            const arg = excludePrefix && Object.prototype.hasOwnProperty.call(notice, 'prefix_text')
                ? Object.assign({}, notice, { prefix_text: '' })
                : notice;
            const custom = window.translateUiNotice(arg);
            if (typeof custom === 'string' && custom.trim()) return custom.trim();
        } catch (_) { /* fall through to built-in renderer */ }
    }
    const uiBody = Array.isArray(notice.parts)
        ? notice.parts.map(function (child) { return _renderAgentHudUiNoticePart(child, 1); }).join('')
        : _renderAgentHudUiNoticePart(notice, 0);
    const uiPrefix = (!excludePrefix && typeof notice.prefix_text === 'string') ? notice.prefix_text : '';
    const uiJoiner = typeof notice.joiner === 'string' ? notice.joiner : '\n\n';
    const combined = uiPrefix && uiBody ? (uiPrefix + uiJoiner + uiBody) : (uiBody || uiPrefix);
    return typeof combined === 'string' ? combined.trim() : '';
};

window.AgentHUD._resolveTaskOutcomeText = function (task) {
    if (!task || typeof task !== 'object') return { text: '', extraTooltip: '' };
    const rawBrief = typeof task.outcome_brief === 'string' ? task.outcome_brief.trim() : '';
    const notice = task.ui_notice && typeof task.ui_notice === 'object' ? task.ui_notice : null;
    const noticeBody = notice ? this._renderUiNotice(notice, { excludePrefix: true }) : '';
    const hadPrefix = Boolean(
        notice && (notice.has_prefix === true || (typeof notice.prefix_text === 'string' && notice.prefix_text.trim()))
    );
    if (!noticeBody) return { text: rawBrief, extraTooltip: '' };
    if (!hadPrefix) return { text: noticeBody, extraTooltip: '' };
    const isFailureLike = task.status === 'failed' || task.status === 'blocked';
    if (isFailureLike) {
        return {
            text: noticeBody,
            extraTooltip: rawBrief && rawBrief !== noticeBody ? rawBrief : ''
        };
    }
    return {
        text: rawBrief || noticeBody,
        extraTooltip: rawBrief && noticeBody && rawBrief !== noticeBody ? noticeBody : ''
    };
};

// 缓存当前显示器边界信息（多屏幕支持）
let cachedDisplayHUD = {
    x: 0,
    y: 0,
    width: window.innerWidth,
    height: window.innerHeight
};

// 旧版悬浮窗存的位置是面板左上角（{left: '123px', top: '45px', ...}），新版读它时用这个把像素数解出来；
// 不是像素的（'50%'、'auto'）就用 fallback。
function getAgentHudPixelCoordinate(value, fallback) {
    const normalized = typeof value === 'string' ? value.trim().toLowerCase() : '';
    const numeric = parseFloat(normalized);
    if (normalized.endsWith('px') && Number.isFinite(numeric)) {
        return numeric;
    }
    const safeFallback = Number(fallback);
    return Number.isFinite(safeFallback) ? safeFallback : 0;
}

// 更新显示器边界信息
async function updateDisplayBounds(centerX, centerY) {
    if (!window.electronScreen || !window.electronScreen.getAllDisplays) {
        // 非 Electron 环境，使用窗口大小
        cachedDisplayHUD = {
            x: 0,
            y: 0,
            width: window.innerWidth,
            height: window.innerHeight
        };
        return;
    }

    try {
        const displays = await window.electronScreen.getAllDisplays();
        if (!displays || displays.length === 0) {
            // 没有显示器信息，使用窗口大小
            cachedDisplayHUD = {
                x: 0,
                y: 0,
                width: window.innerWidth,
                height: window.innerHeight
            };
            return;
        }

        // 如果提供了中心点坐标，找到包含该点的显示器
        if (typeof centerX === 'number' && typeof centerY === 'number') {
            for (const display of displays) {
                if (centerX >= display.x && centerX < display.x + display.width &&
                    centerY >= display.y && centerY < display.y + display.height) {
                    cachedDisplayHUD = {
                        x: display.x,
                        y: display.y,
                        width: display.width,
                        height: display.height
                    };
                    return;
                }
            }
        }

        // 否则使用主显示器或第一个显示器
        const primaryDisplay = displays.find(d => d.primary) || displays[0];
        cachedDisplayHUD = {
            x: primaryDisplay.x,
            y: primaryDisplay.y,
            width: primaryDisplay.width,
            height: primaryDisplay.height
        };
    } catch (error) {
        console.warn('Failed to update display bounds:', error);
        // 失败时使用窗口大小
        cachedDisplayHUD = {
            x: 0,
            y: 0,
            width: window.innerWidth,
            height: window.innerHeight
        };
    }
}

// 将 updateDisplayBounds 暴露到全局，确保其他脚本或模块可以调用（兼容不同加载顺序）
try {
    if (typeof window !== 'undefined') window.updateDisplayBounds = updateDisplayBounds;
} catch (e) {
    // 忽略不可用的全局对象情形
}

// 创建Agent弹出框内容
window.AgentHUD._createAgentPopupContent = function (popup) {
    popup.style.gap = '0';
    const avatarPrefix = this && typeof this._avatarPrefix === 'string' && this._avatarPrefix
        ? this._avatarPrefix
        : 'live2d';

    // 添加状态显示栏 - Fluent Design
    const statusDiv = document.createElement('div');
    statusDiv.id = `${avatarPrefix}-agent-status`;
    Object.assign(statusDiv.style, {
        fontSize: '12px',
        color: 'var(--neko-popup-accent, #2a7bc4)',
        padding: '6px 8px',
        borderRadius: '4px',
        background: 'var(--neko-popup-accent-bg, rgba(42, 123, 196, 0.05))',
        marginBottom: '0',
        minHeight: '20px',
        textAlign: 'center'
    });
    // 【状态机】初始显示"查询中..."，由状态机更新
    statusDiv.textContent = window.t ? window.t('settings.toggles.checking') : '查询中...';
    statusDiv.setAttribute('data-i18n', 'settings.toggles.checking');
    popup.appendChild(statusDiv);

    // 【状态机严格控制】Agent 能力开关默认禁用，title显示查询中
    // 只有状态机检测到可用性后才逐个恢复交互；悬浮窗显示偏好不依赖后端状态。
    const agentToggles = [
        {
            id: 'agent-master',
            label: window.t ? window.t('settings.toggles.agentMaster') : 'Agent总开关',
            labelKey: 'settings.toggles.agentMaster',
            initialDisabled: true,
            initialTitle: window.t ? window.t('settings.toggles.checking') : '查询中...',
            controlStyle: 'slider'
        },
        {
            id: 'agent-taskhud',
            label: window.t ? window.t('settings.toggles.showTaskHud') : '显示悬浮窗',
            labelKey: 'settings.toggles.showTaskHud',
            initialDisabled: false,
            controlStyle: 'slider',
            separatorAfter: true
        },
        {
            id: 'agent-keyboard',
            label: window.t ? window.t('settings.toggles.keyboardControl') : '键鼠控制',
            labelKey: 'settings.toggles.keyboardControl',
            initialDisabled: true,
            initialTitle: window.t ? window.t('settings.toggles.checking') : '查询中...',
            controlStyle: 'slider'
        },
        {
            id: 'agent-browser',
            label: window.t ? window.t('settings.toggles.browserUse') : 'Browser Control',
            labelKey: 'settings.toggles.browserUse',
            initialDisabled: true,
            initialTitle: window.t ? window.t('settings.toggles.checking') : '查询中...',
            controlStyle: 'slider'
        },
        {
            id: 'agent-user-plugin',
            label: window.t ? window.t('settings.toggles.userPlugin') : '用户插件',
            labelKey: 'settings.toggles.userPlugin',
            initialDisabled: true,
            initialTitle: window.t ? window.t('settings.toggles.checking') : '查询中...',
            controlStyle: 'slider'
        }
    ];

    agentToggles.forEach(toggle => {
        const toggleItem = this._createToggleItem(toggle, popup);
        popup.appendChild(toggleItem);

        if (toggle.id === 'agent-taskhud') {
            const taskHudCheckbox = toggleItem.querySelector(`#${avatarPrefix}-agent-taskhud`);
            if (taskHudCheckbox) {
                taskHudCheckbox.checked = isAgentTaskHudVisiblePreferenceEnabled();
                if (typeof taskHudCheckbox._updateStyle === 'function') {
                    taskHudCheckbox._updateStyle();
                }
                // 本页不先改：只交给后端。存上以后后端推来的状态快照会把每个页面（包括这个复选框）
                // 改过来（syncTaskHudPreference）。本地存储和悬浮窗只跟着快照变，请求的回复不碰它们，
                // 所以连点几下、回复早到晚到都改不乱。
                taskHudCheckbox.addEventListener('change', () => {
                    window.AgentHUD.saveTaskHudPreference(taskHudCheckbox.checked).then((saved) => {
                        if (saved) return;
                        // 没存上：复选框退回本页现在生效的值。
                        const inEffect = isAgentTaskHudVisiblePreferenceEnabled();
                        if (taskHudCheckbox.checked === inEffect) return;
                        taskHudCheckbox.checked = inEffect;
                        if (typeof taskHudCheckbox._updateStyle === 'function') {
                            taskHudCheckbox._updateStyle();
                        }
                    });
                });
            }
            // 桌面版的节能模式 / 节能探身把桌宠窗口裁到模型附近时不显示悬浮窗（isPetPowerSaveCropActive）：开关下面说一句。
            // 平时藏着，裁剪期间由 agent_ui_v2.js 打开（面板每次打开都会 render，裁剪状态变了也刷新）。
            const cropNote = document.createElement('div');
            cropNote.id = `${avatarPrefix}-agent-taskhud-crop-note`;
            cropNote.hidden = true;
            cropNote.setAttribute('data-i18n', 'settings.toggles.taskHudHiddenByPowerSave');
            cropNote.textContent = window.t
                ? window.t('settings.toggles.taskHudHiddenByPowerSave')
                : '节能裁剪期间不显示悬浮窗';
            Object.assign(cropNote.style, {
                fontSize: '11px',
                lineHeight: '1.4',
                color: 'var(--neko-popup-text-sub, #888)',
                padding: '0 12px 6px'
            });
            popup.appendChild(cropNote);
        }

        if (toggle.separatorAfter) {
            const separator = document.createElement('div');
            separator.className = `${avatarPrefix}-settings-separator`;
            separator.setAttribute('aria-hidden', 'true');
            popup.appendChild(separator);
        }

        // 侧边快捷入口（用户插件管理面板）
        if (toggle.id === 'agent-user-plugin' && typeof this._createSidePanelContainer === 'function') {
            document.querySelectorAll(`[data-neko-sidepanel-type="${toggle.id}-actions"]`).forEach((element) => {
                if (element && typeof element.remove === 'function') {
                    element.remove();
                }
            });
            const existingSidePanelById = document.getElementById(`${toggle.id}-actions`);
            if (existingSidePanelById && typeof existingSidePanelById.remove === 'function') {
                existingSidePanelById.remove();
            }
            const sidePanel = this._createSidePanelContainer();
            sidePanel.id = `${toggle.id}-actions`;
            sidePanel.setAttribute('data-neko-sidepanel-type', `${toggle.id}-actions`);
            sidePanel.style.flexDirection = 'column';
            sidePanel.style.alignItems = 'stretch';
            sidePanel.style.gap = '4px';
            sidePanel.style.padding = '6px 10px';
            sidePanel._anchorElement = toggleItem;
            sidePanel._popupElement = popup;

            const configBtn = document.createElement('div');
            const actionConfig = {
                actionId: 'management-panel',
                labelKey: 'settings.toggles.pluginManagementPanel',
                labelFallback: '管理面板',
                icon: 'gear',
                iconText: '⚙',
                url: getPluginDashboardRedirectUrl,
                windowName: 'neko_plugin_dashboard',
                forceReloadOnReuse: true
            };
            const existingActionButton = document.getElementById(`neko-sidepanel-action-${toggle.id}-${actionConfig.actionId}`);
            if (existingActionButton && typeof existingActionButton.remove === 'function') {
                existingActionButton.remove();
            }
            configBtn.id = `neko-sidepanel-action-${toggle.id}-${actionConfig.actionId}`;
            configBtn.setAttribute('data-neko-sidepanel-action', actionConfig.actionId);
            configBtn.setAttribute('data-neko-sidepanel-toggle', toggle.id);
            Object.assign(configBtn.style, {
                display: 'flex',
                alignItems: 'center',
                gap: '6px',
                padding: '5px 8px',
                cursor: 'pointer',
                borderRadius: '6px',
                fontSize: '12px',
                whiteSpace: 'nowrap',
                color: 'var(--neko-popup-text, #333)',
                transition: 'background 0.15s ease'
            });
            // 行首齿轮、行尾外链记号走图标登记表（gear、external）；登记表没加载时退回字符
            const hudIcons = window.NekoIcons && typeof window.NekoIcons.create === 'function' ? window.NekoIcons : null;
            let configIcon;
            if (hudIcons) {
                configIcon = hudIcons.create(actionConfig.icon, { className: 'nk-icon--xs' });
                configIcon.style.display = 'block';
            } else {
                configIcon = document.createElement('span');
                configIcon.textContent = actionConfig.iconText;
                configIcon.style.fontSize = '13px';
            }
            const configLabel = document.createElement('span');
            configLabel.setAttribute('data-i18n', actionConfig.labelKey);
            configLabel.style.userSelect = 'none';
            configBtn.setAttribute('data-i18n-title', actionConfig.labelKey);
            const updateConfigI18n = () => {
                const translated = window.t ? window.t(actionConfig.labelKey) : actionConfig.labelFallback;
                configLabel.textContent = translated;
                configBtn.title = translated;
                configBtn.setAttribute('aria-label', translated);
            };
            configLabel._updateLabelText = updateConfigI18n;
            updateConfigI18n();
            let configArrow;
            if (hudIcons) {
                configArrow = hudIcons.create('external', { className: 'nk-icon--xs' });
                configArrow.style.display = 'block';
            } else {
                configArrow = document.createElement('span');
                configArrow.textContent = '↗';
                configArrow.style.fontSize = '11px';
            }
            configArrow.style.marginLeft = 'auto';
            configArrow.style.opacity = '0.5';
            configBtn.appendChild(configIcon);
            configBtn.appendChild(configLabel);
            configBtn.appendChild(configArrow);

            configBtn.addEventListener('mouseenter', () => {
                configBtn.style.background = 'var(--neko-popup-hover, rgba(68,183,254,0.1))';
            });
            configBtn.addEventListener('mouseleave', () => {
                configBtn.style.background = 'transparent';
            });

            let isOpening = false;
            configBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                if (isOpening) return;
                isOpening = true;
                const features = buildPluginDashboardWindowFeatures();
                const rawUrl = typeof actionConfig.url === 'function'
                    ? actionConfig.url()
                    : actionConfig.url;
                const absoluteUrl = new URL(rawUrl, document.baseURI || window.location.href).toString();
                const targetUrl = actionConfig.forceReloadOnReuse
                    ? appendCacheBuster(absoluteUrl)
                    : absoluteUrl;
                const existingWindow = window._openedWindows && window._openedWindows[actionConfig.windowName];
                const isDashboardWindow = actionConfig.windowName === PLUGIN_DASHBOARD_WINDOW_NAME;
                if (isDashboardWindow && actionConfig.forceReloadOnReuse) {
                    invalidatePowerHandshake(PLUGIN_DASHBOARD_WINDOW_NAME);
                }
                let openedWindow = null;
                if (actionConfig.forceReloadOnReuse && existingWindow && !existingWindow.closed) {
                    try {
                        existingWindow.location.replace(targetUrl);
                    } catch (_) {
                        existingWindow.location.href = targetUrl;
                    }
                    if (typeof window.requestOpenedWindowRestore === 'function') {
                        window.requestOpenedWindowRestore(existingWindow);
                    }
                    existingWindow.focus();
                    openedWindow = existingWindow;
                } else if (typeof window.openOrFocusWindow === 'function') {
                    openedWindow = window.openOrFocusWindow(targetUrl, actionConfig.windowName, features, {
                        navigateOnReuse: !!actionConfig.forceReloadOnReuse
                    });
                } else {
                    openedWindow = window.open(targetUrl, actionConfig.windowName, features);
                }
                if (openedWindow) {
                    if (!window._openedWindows) {
                        window._openedWindows = {};
                    }
                    if (isDashboardWindow && window._openedWindows[actionConfig.windowName] !== openedWindow) {
                        invalidatePowerHandshake(PLUGIN_DASHBOARD_WINDOW_NAME);
                    }
                    window._openedWindows[actionConfig.windowName] = openedWindow;
                    try {
                        openedWindow.focus();
                    } catch (_) {}
                }
                setTimeout(() => { isOpening = false; }, 500);
            });

            sidePanel.appendChild(configBtn);
            document.body.appendChild(sidePanel);
            this._attachSidePanelHover(toggleItem, sidePanel);
        }

    });
};

// 创建 Agent 任务 HUD
// ---------------------------------------------------------------------------------------------
// 任务悬浮窗：样子和动效在 static/agent-hud/agent-hud-view.js（window.NekoHudView），样式在 static/css/agent-task-hud.css，
// 设计定稿是 docs/design/ui-overhaul/experiments/agent-hud/ 那个体验页（2026-12-09）。这里是它和页面其余部分之间的那一层：
// 把 window._agentTaskMap 里的任务换成悬浮窗认的差事（toHudTask），把回答、停下、去详文这些要发请求的事接到后端，
// 管显不显示（开关、告别、节能裁剪、聊天窗镜像、教程、插件内容），记位置和收起状态。对外的函数名全部照旧。
// #agent-task-hud 是一个 position: fixed 的外框，盒子大小跟着看得见的零件走（桌面壳按它的盒子认可点区域）；
// 收起时是一排小猫坐在窗台上，展开时是面板。没有差事时整个不出现。

const AGENT_TASK_HUD_POSITION_KEY = 'agent-task-hud-position';
const AGENT_HUD_ROLES = ['boss', 'worker', 'scout', 'inspector', 'planner', 'general', 'messenger'];
// 悬浮窗里的字：agent.taskHud.<key>；没有翻译时用悬浮窗自己的中文兜底
function agentHudWords(key, vars) {
    if (typeof window.t !== 'function') return '';
    const full = 'agent.taskHud.' + key;
    try {
        const said = vars ? window.t(full, vars) : window.t(full);
        return typeof said === 'string' && said && said !== full ? said : '';
    } catch (_) {
        return '';
    }
}

// 位置：新版记的是星的位置和面板的宽 {v: 2, x, y, w}。旧版记的是面板左上角 {left: '123px', top: '45px', ...}：
// 星在面板左边往里 30px、上沿往下 3px 的地方，照这个换过来；旧版没拖过（right / transform 那种）就当没存过，用默认位置
function loadAgentHudPlace() {
    let parsed = null;
    try { parsed = JSON.parse(localStorage.getItem(AGENT_TASK_HUD_POSITION_KEY) || 'null'); } catch (_) { parsed = null; }
    if (!parsed || typeof parsed !== 'object') return {};
    if (parsed.v === 2) {
        const out = {};
        if (Number.isFinite(parsed.x) && Number.isFinite(parsed.y)) { out.x = parsed.x; out.y = parsed.y; }
        if (Number.isFinite(parsed.w)) out.w = parsed.w;
        return out;
    }
    const left = getAgentHudPixelCoordinate(parsed.left, NaN);
    const top = getAgentHudPixelCoordinate(parsed.top, NaN);
    if (!Number.isFinite(left) || !Number.isFinite(top)) return {};
    return { x: left + 30, y: top + 3 };
}
function saveAgentHudPlace(place) {
    try {
        localStorage.setItem(AGENT_TASK_HUD_POSITION_KEY, JSON.stringify({ v: 2, x: Math.round(place.x), y: Math.round(place.y), w: Math.round(place.w) }));
    } catch (error) {
        console.warn('Failed to save position to localStorage:', error);
    }
}

function isAgentTaskTerminalStatus(status) {
    return status === 'completed' || status === 'failed' || status === 'cancelled' || status === 'blocked';
}

// 一件任务 → 悬浮窗里的一件差事（形状见 agent-hud-view.js 开头）
window.AgentHUD._toHudTask = function (task) {
    const status = task.status;
    const type = task.type || task.source || '';
    const params = task.params || {};
    const plugin = type === 'user_plugin' || type === 'plugin_direct';
    const familiar = task.familiar && typeof task.familiar === 'object' ? task.familiar : null;
    const kind = plugin ? 'plugin' : ((type === 'task' && !familiar) ? 'none' : 'familiar');
    const preset = familiar ? String(familiar.preset || '') : '';
    const role = AGENT_HUD_ROLES.indexOf(preset) >= 0 ? preset : 'general';
    const typeWord = (key, fallback) => agentHudWords(key) || fallback;
    let who = '';
    if (plugin) who = params.plugin_name || params.plugin_id || typeWord('typeUserPlugin', '用户插件');
    else if (type === 'computer_use') who = typeWord('typeComputerUse', '键鼠控制');
    else if (type === 'browser_use') who = typeWord('typeBrowserUse', '浏览器控制');
    else if (familiar || type === 'task_agent') {
        const roleName = AGENT_HUD_ROLES.indexOf(preset) >= 0 ? agentHudWords('roles.' + preset) : '';
        who = roleName || typeWord('typeTaskAgent', '使魔');
    }
    const rawDesc = this._getTaskRawDesc(task);
    const title = (rawDesc ? this._shortenDesc(rawDesc) : '') || who || typeWord('typeTask', '委托');
    const underWay = status === 'running' || status === 'queued' || status === 'waiting_user';
    const asks = window.NekoPowerAsk;
    if (!this._answeredQuestions) this._answeredQuestions = new Set();
    if (!this._subAskOpen) this._subAskOpen = {};
    // 问话：等回话时带着的那一句。在这里答过、后端还没把它撤掉的，当作已经接着办了
    const question = status === 'waiting_user' && task.question && typeof task.question === 'object' && asks ? task.question : null;
    const questionId = question ? String(question.id || '') : '';
    const answered = !!(question && this._answeredQuestions.has(task.id + '|' + questionId));
    let ask = null;
    if (question && !answered) {
        // 换了一句问话时按钮先停一下：由视图按它上次真正画出来的那一问来比（agent-hud-view.js 的 askNodeFor）
        const detailRef = this._resolveCommissionRef(task);
        ask = { qid: questionId, question, taskId: task.id, detailRef, noNote: type === 'user_plugin' };
    }
    let viewStatus = { running: 'running', queued: 'queued', completed: 'done', failed: 'failed', blocked: 'blocked', cancelled: 'cancelled' }[status] || 'running';
    if (status === 'waiting_user') viewStatus = answered ? 'running' : 'ask';
    // 它派出去的使魔在等你回话：挂在这一行下面，一只一行；展开哪只由你点（没点过就是先问的那只）
    let subs = null, openSub = 0;
    const subList = (underWay && asks && Array.isArray(task.sub_questions) ? task.sub_questions : []).filter((item) =>
        item && typeof item === 'object' && item.id && item.question && typeof item.question === 'object'
        && !this._answeredQuestions.has(String(item.id) + '|' + String(item.question.id || '')));
    if (subList.length) {
        subs = subList.map((item) => {
            const qid = String(item.question.id || '');
            const name = typeof item.name === 'string' ? item.name.trim() : '';
            const itemTitle = typeof item.title === 'string' ? item.title.trim() : '';
            // 子使魔深链必须绑定子委托 item.id（优先读 item.commission_ref，绝不绑外层 task.id）
            const subDetailRef = normalizePowerDetailRef(item.commission_ref) || {
                page: 'commission',
                commission: String(item.id),
                tab: (item.question.plan_approval === true || Boolean(item.question.plan_text)) ? 'plan' : 'overview'
            };
            return {
                id: String(item.id),
                role: 'general',
                who: name || itemTitle || typeWord('typeTaskAgent', '使魔'),
                title: name && itemTitle !== name ? itemTitle : '',
                ask: { qid, question: item.question, taskId: item.id, detailRef: subDetailRef, noNote: false, parentId: task.id }
            };
        });
        const ids = subs.map((s) => s.id);
        const before = this._subAskOpen[task.id];
        openSub = before && ids.indexOf(before) !== -1 ? ids.indexOf(before) : 0;
        this._subAskOpen[task.id] = ids[openSub];
    }
    // 第三行：在办的是阶段汇报（task.milestone，使魔自己的一两句）；结束了是结果；补的那句没送到时写在这里，留一会儿就撤
    let note = '', noteTone = '', noteTitle = '';
    if (viewStatus === 'running' && typeof task.milestone === 'string') note = task.milestone.trim();
    if (isAgentTaskTerminalStatus(status)) {
        // 结果：鼠标移上去还看得到另一半（ui_notice 和 outcome_brief 里没显示的那一个）
        const outcome = this._resolveTaskOutcomeText(task);
        note = outcome.text || '';
        noteTitle = [note, outcome.extraTooltip].filter(Boolean).join(String.fromCharCode(10));
    }
    if (this._askNotices && this._askNotices[task.id]) { note = this._askNotices[task.id]; noteTone = 'danger'; }
    const doing = typeof task.doing === 'string' ? task.doing.trim() : '';
    const out = {
        id: String(task.id),
        kind, role, who, title,
        whoFull: familiar ? this._familiarName(task) : who,
        status: viewStatus,
        startTime: status === 'running' || (status === 'waiting_user' && answered) ? (task.start_time || '') : '',
        endedAt: Number(task.terminal_at) || (this._taskTerminalAt && this._taskTerminalAt[task.id]) || 0,
        doing,
        note, noteTone, noteTitle,
        detail: !!this._resolveCommissionRef(task),
        ask,
        subs,
        openSub
    };
    if (plugin && typeof task.step === 'number' && typeof task.step_total === 'number' && task.step_total > 0) out.steps = [task.step, task.step_total];
    if (plugin && typeof task.progress === 'number' && task.progress >= 0) out.progress = task.progress;
    if (status === 'completed' && familiar && familiar.leveled) {
        const reached = Number(familiar.reached), level = Number(familiar.level);
        out.level = Number.isInteger(reached) && reached >= 1 ? reached : (Number.isInteger(level) && level >= 1 ? level : null);
    }
    return out;
};

// 问话那一块：NekoPowerAsk.render 画的那一块（look: 'nk'，样式库的按钮和输入框）。回答点下去先告诉悬浮窗（点亮、锁住），
// 请求有了结果再告诉它（送到了：等亮完就收起；没送到：退回原样，问话那一块自己写出为什么）
window.AgentHUD._makeHudAsk = function (entry) {
    const asks = window.NekoPowerAsk;
    const a = entry.ask;
    if (!asks || typeof asks.render !== 'function' || !a) return null;
    const view = () => this._view;
    return asks.render({
        taskId: a.taskId,
        question: a.question,
        detailRef: a.detailRef,
        hideDetail: !a.detailRef,
        // 插件直接办的事没有使魔能收「补一句」
        noNote: a.noNote,
        look: 'nk',
        onGive: (button, input) => {
            const v = view();
            return v ? v.answerStart(entry.key, button, input) : true;
        },
        onResult: (result) => {
            const ok = !!(result && result.ok);
            if (ok) {
                if (!this._answeredQuestions) this._answeredQuestions = new Set();
                this._answeredQuestions.add(String(a.taskId) + '|' + String(a.qid));
                // 只记最近几百条：问话的编号不会重复，记太多没用
                if (this._answeredQuestions.size > 400) this._answeredQuestions.delete(this._answeredQuestions.values().next().value);
            }
            const v = view();
            if (v) v.answerEnd(entry.key, ok);
        },
        // 没送到的那句写在外层任务的那一行上：这一块在任务接着干的那一刻就撤掉了
        onNoteLost: (said) => this._noteLost(a.parentId || a.taskId, said)
    });
};

window.AgentHUD._hudViewOptions = function () {
    const self = this;
    const taskOf = (id) => (self._activeTaskById && self._activeTaskById.get(String(id))) || (window._agentTaskMap && window._agentTaskMap.get(id)) || null;
    let collapsed = false;
    try { collapsed = localStorage.getItem(AGENT_TASK_HUD_COLLAPSED_KEY) === 'true'; } catch (_) { }
    return {
        standalone: isStandaloneAgentHudPage(),
        startOpen: !collapsed,
        words: agentHudWords,
        storage: {
            load: loadAgentHudPlace,
            save: saveAgentHudPlace,
            clear() { try { localStorage.removeItem(AGENT_TASK_HUD_POSITION_KEY); } catch (_) { } }
        },
        makeAsk: (entry) => self._makeHudAsk(entry),
        onAnswered: () => self._hudTasksNow(),
        onOpenDetail: (vt) => {
            const task = taskOf(vt.id);
            const ref = task ? self._resolveTaskTarget(task) : null;
            if (ref) self.openPowerWindow(ref);
        },
        onOpenPower: () => self.openPowerWindow(),
        onOpenSub: (vt, sub) => {
            if (!self._subAskOpen) self._subAskOpen = {};
            self._subAskOpen[vt.id] = sub.id;
            self._rerenderHud();
        },
        onStop: (vt) => self._stopHudTask(vt),
        onStopAll: () => self._stopAllHudTasks(),
        onToggle: (open) => {
            try { localStorage.setItem(AGENT_TASK_HUD_COLLAPSED_KEY, String(!open)); } catch (_) { }
            const hud = document.getElementById('agent-task-hud');
            if (hud) hud.dataset.agentHudCollapsed = String(!open);
            if (window.NekoPluginViews) window.NekoPluginViews.syncHud();
        },
        onDragState: (on) => setAgentHudDraggingState(on),
        onPresence: () => {
            // 引擎自己的「露出来」那一下（星亮、窗台伸出去、猫探出来）接着就播，外框这边不再另播
            self._inHudPresence = true;
            try { self._applyHudPresence(); } finally { self._inHudPresence = false; }
        }
    };
};

// 关开关、告别时藏起，再打开时露出：不做透明度过渡（夜里深色的玻璃浮在浅色桌面上，淡入淡出中间会发灰）。
// 藏起：外框照展开的反方向裁回星那一格——先竖着收到星那一行，再横着收进星里——星再缩掉；露出反过来。
// 时长跟着最后一件差事没了时收回星里那一下走。省算力裁剪那条路立刻藏起：窗口正在被裁。系统开了「减少动效」也直接到位
window.AgentHUD._stopHudSwing = function () {
    (this._hudSwing || []).forEach((a) => { try { a.cancel(); } catch (_) { } });
    this._hudSwing = null;
    const hud = document.getElementById('agent-task-hud');
    if (hud && hud.classList) hud.classList.remove('is-leaving');
};
window.AgentHUD._swingHud = function (hud, leaving, done) {
    this._stopHudSwing();
    const view = this._view;
    const star = hud.querySelector('.nkm-star');
    if (!view || view.isReduced() || typeof hud.animate !== 'function' || !star || hud.style.display === 'none') return false;
    const hr = hud.getBoundingClientRect();
    const sr = star.getBoundingClientRect();
    if (!hr.width || !sr.width) return false;
    const tk = view.tokens();
    const d = Math.max(1, tk.bub || 0);
    const D = d * 1.3;
    const px = (v) => Math.round(v) + 'px';
    const T = sr.top - hr.top, R = hr.right - sr.right, B = hr.bottom - sr.bottom, L = sr.left - hr.left;
    // 四边多留 40px：投影和星的光不被裁掉；收成一条时两头是圆的，最后收成星那一点
    const full = 'inset(-40px -40px -40px -40px round 40px)';
    const band = `inset(${px(T)} -40px ${px(B)} -40px round 14px)`;
    const point = `inset(${px(T)} ${px(R)} ${px(B)} ${px(L)} round 14px)`;
    let anims;
    if (leaving) {
        hud.classList.add('is-leaving');
        anims = [
            hud.animate([{ clipPath: full }, { clipPath: band, offset: .45 }, { clipPath: point }], { duration: D, easing: tk.ease, fill: 'forwards' }),
            star.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'scale(.6)' }], { duration: d, easing: tk.ease, fill: 'forwards', delay: D * .7 })
        ];
    } else {
        anims = [
            star.animate([{ opacity: 0, transform: 'scale(.6)' }, { opacity: 1, transform: 'none' }], { duration: d, easing: tk.ease, fill: 'backwards' }),
            hud.animate([{ clipPath: point }, { clipPath: band, offset: .55 }, { clipPath: full }], { duration: D, easing: tk.ease, fill: 'backwards', delay: d * .3 })
        ];
    }
    this._hudSwing = anims;
    Promise.all(anims.map((a) => a.finished)).then(() => {
        if (this._hudSwing !== anims) return;
        if (done) done();
        this._stopHudSwing();
    }).catch(() => { });
    return true;
};

window.AgentHUD.createAgentTaskHUD = function () {
    if (suppressAgentHudInChatMirror()) return null;
    // 如果已存在则不重复创建；上次没建成画面（脚本还没到、建的时候出错）的空外框，这次补建
    const existing = document.getElementById('agent-task-hud');
    if (existing) {
        if (!this._view && window.NekoHudView && typeof window.NekoHudView.create === 'function' && window.NekoUI) {
            // 上次建到一半出错时，外框里可能已经挂上了半个画面：先清掉，不留两份
            existing.replaceChildren();
            try {
                this._view = window.NekoHudView.create(existing, this._hudViewOptions());
            } catch (error) {
                console.error('[AgentHUD] create view failed:', error);
                this._view = null;
            }
            // 补建出来的画面是空的：把已经记着的差事交给它（只调了显示入口、没有新的任务更新时也看得到）
            if (this._view && this._activeTasks && this._activeTasks.length) this._view.setTasks(this._hudTasksNow(), { instant: true });
            if (this._view && window.NekoPluginViews) window.NekoPluginViews.syncHud();
        }
        return existing;
    }
    const hud = document.createElement('div');
    hud.id = 'agent-task-hud';
    hud.style.display = 'none';
    hud.style.opacity = '0';
    hud.setAttribute('role', 'region');
    hud.setAttribute('aria-label', agentHudWords('panelTitle') || '喵能力');
    let collapsed = false;
    try { collapsed = localStorage.getItem(AGENT_TASK_HUD_COLLAPSED_KEY) === 'true'; } catch (_) { }
    hud.dataset.agentHudCollapsed = String(collapsed);
    document.body.appendChild(hud);
    if (window.NekoHudView && typeof window.NekoHudView.create === 'function' && window.NekoUI) {
        try {
            this._view = window.NekoHudView.create(hud, this._hudViewOptions());
        } catch (error) {
            console.error('[AgentHUD] create view failed:', error);
            this._view = null;
        }
    }
    if (window.NekoPluginViews) window.NekoPluginViews.syncHud();
    return hud;
};

// 插件内容挂在哪：页签挂在面板的标题下面，内容在列表的位置（插件页选中时列表让位）。app-plugin-views.js 用
window.AgentHUD.pluginMounts = function () {
    const view = this._view;
    if (!view || !view.slots) return null;
    return {
        tabs: view.slots.tabs,
        content: view.slots.content,
        setContentMode: (on) => view.setContentMode(on),
        setPresence: (on) => { this._hudPluginPresent = !!on; this._applyHudPresence(); }
    };
};

// 外框露不露出来：允许显示（show 过、没被 hide），而且悬浮窗里有东西（差事、插件内容，或者教程要指着它）
window.AgentHUD._applyHudPresence = function () {
    const hud = document.getElementById('agent-task-hud');
    const view = this._view;
    if (!hud || !view) return;
    view.setPresence(!!(this._hudAllowed && (this._hudForced || this._hudPluginPresent)));
    const want = !!this._hudAllowed && view.isShown();
    if (want) {
        if (this._hideTimeout) { clearTimeout(this._hideTimeout); this._hideTimeout = null; }
        if (this._hudSwing && hud.classList.contains('is-leaving')) this._stopHudSwing();   // 正收回星里时又要它：停在原样
        const wasHidden = hud.style.display === 'none';
        hud.style.display = 'flex';
        hud.style.opacity = '1';
        if (wasHidden) {
            view.relayout();
            if (!this._inHudPresence) this._swingHud(hud, false);
        }
    } else if (hud.style.display !== 'none' && !view.isShown()) {
        hud.style.display = 'none';
        hud.style.opacity = '0';
    }
};

// 显示任务 HUD
window.AgentHUD.showAgentTaskHUD = function (options = {}) {
    if (suppressAgentHudInChatMirror()) return;
    const ignoreVisibilityPreference = options.ignoreVisibilityPreference === true;
    const taskHiddenByPreference = (!ignoreVisibilityPreference && !isAgentTaskHudVisiblePreferenceEnabled());
    const hasPluginContent = !!(window.NekoPluginViews && window.NekoPluginViews.hasContent());
    if (isAgentHudSuppressedByGoodbye() || isPetPowerSaveCropActive() || (taskHiddenByPreference && !hasPluginContent)) {
        this.hideAgentTaskHUD({ instant: isPetPowerSaveCropActive() });
        return;
    }

    // 清除任何正在进行的隐藏动画定时器，防止闪现后立刻消失
    if (this._hideTimeout) {
        clearTimeout(this._hideTimeout);
        this._hideTimeout = null;
    }

    let hud = document.getElementById('agent-task-hud');
    // 外框在、画面没建成（上次脚本还没到、建的时候出错）：createAgentTaskHUD 会补建
    if (!hud || !this._view) {
        hud = this.createAgentTaskHUD();
    }
    if (!hud) return;
    this._hudAllowed = true;
    // 越过「显示悬浮窗」开关叫它出来的（教程、插件内容）：没有差事也露出来，教程要指着它
    // （插件内容叫它出来时带 byPluginContent：它留不留由插件页在不在决定，关掉最后一页就撤，不占教程的这一项）
    if (ignoreVisibilityPreference && options.byPluginContent !== true) this._hudForced = true;
    if (!this._view) {
        // 悬浮窗的脚本没加载上：外框照旧显示（没有内容），别处判断它显没显示时照旧
        hud.style.display = 'flex';
        hud.style.opacity = '1';
        return;
    }
    this._applyHudPresence();
};

window.AgentHUD.expandAgentTaskHUD = function () {
    if (suppressAgentHudInChatMirror()) return false;
    const hud = document.getElementById('agent-task-hud');
    if (!hud) return false;
    try { localStorage.setItem(AGENT_TASK_HUD_COLLAPSED_KEY, 'false'); } catch (_) {}
    hud.dataset.agentHudCollapsed = 'false';
    if (this._view) {
        this._view.open();
        return true;
    }
    return false;
};

// 隐藏任务 HUD
// options.instant：立刻藏起，不播收回星里那一下（省算力裁剪那条路）
window.AgentHUD.hideAgentTaskHUD = function (options = {}) {
    const hud = document.getElementById('agent-task-hud');
    if (!hud) {
        // HUD 不存在时无需创建再隐藏，直接返回
        return;
    }

    // The tooltip lives on document.body, so hide it explicitly when the HUD fades.
    if (window.NekoTooltip && typeof window.NekoTooltip.hide === 'function') {
        window.NekoTooltip.hide();
    }
    this._hudAllowed = false;
    this._hudForced = false;
    // 正拖着的时候被藏起来：壳认的「正在拖」一定要撤掉，不然整个桌宠窗口会一直吃鼠标
    if (document.body && document.body.classList && document.body.classList.contains('neko-agent-hud-dragging')) {
        setAgentHudDraggingState(false);
    }

    // 已经在收回星里了（开关关着时，差事每更新一次都会走到这里）：让它收完，不从头再来；要立刻藏起的照旧往下走
    if (!options.instant && this._hudSwing && hud.classList && hud.classList.contains('is-leaving')) return;

    // 已经处于隐藏状态时跳过重复操作
    if (hud.style.display === 'none') {
        if (this._view) this._view.setPresence(false);
        return;
    }

    // 如果之前有正在等待的隐藏定时器，先清理掉
    if (this._hideTimeout) {
        clearTimeout(this._hideTimeout);
        this._hideTimeout = null;
    }
    const finish = () => {
        if (this._hideTimeout) { clearTimeout(this._hideTimeout); this._hideTimeout = null; }
        if (this._hudAllowed) return;   // 收的时候又被叫出来了
        hud.style.opacity = '0';
        hud.style.display = 'none';
        if (this._view) this._view.setPresence(false);
    };
    if (options.instant || !this._swingHud(hud, true, finish)) {
        this._stopHudSwing();
        finish();
        return;
    }
    // 动画万一没播完（页面切到后台等），也按时收掉
    this._hideTimeout = setTimeout(finish, 1500);
};

// 省算力裁剪开始就藏起悬浮窗；结束了按平时的规则重新判断要不要显示（任务、开关、插件内容）。
// 壳每次应用裁剪状态（进入、更新、退出）都派发这个事件，这里只在「裁不裁」变了时动。
window.AgentHUD._petPowerSaveCropWasActive = isPetPowerSaveCropActive();
window.AgentHUD.onPetPowerSaveCropStateApplied = function () {
    const active = isPetPowerSaveCropActive();
    if (active === this._petPowerSaveCropWasActive) return;
    this._petPowerSaveCropWasActive = active;
    if (active) {
        this.hideAgentTaskHUD({ instant: true });
        return;
    }
    if (typeof window.checkAndToggleTaskHUD === 'function') window.checkAndToggleTaskHUD();
    // 开关已关、还有任务在办或在等回话时，checkAndToggleTaskHUD 什么都不做（它当悬浮窗本来就开着），
    // 可悬浮窗刚被裁剪藏起：这里自己叫回来。「显示悬浮窗」开关和告别模式由 showAgentTaskHUD 把关。
    const taskMap = window._agentTaskMap;
    const underWay = !!(taskMap && typeof taskMap.values === 'function') && Array.from(taskMap.values()).some(task =>
        task && (task.status === 'running' || task.status === 'queued' || task.status === 'waiting_user'));
    const hasPluginContent = !!(window.NekoPluginViews && typeof window.NekoPluginViews.hasContent === 'function'
        && window.NekoPluginViews.hasContent());
    if (underWay || hasPluginContent) this.showAgentTaskHUD();
};
window.addEventListener('neko:niri-pet-physical-crop-state-applied', () => {
    window.AgentHUD.onPetPowerSaveCropStateApplied();
});

// 更新任务 HUD 内容
window.AgentHUD.updateAgentTaskHUD = function (tasksData) {
    // Cache latest snapshot so deferred re-render won't use stale closure data.
    this._latestTasksData = tasksData;
    // Always publish snapshot to ball badge aggregator even when page-in HUD is
    // suppressed (goodbye/cat form, power-save crop, or native Chat mirror).
    this._notifyTaskSnapshotChanged(tasksData && Array.isArray(tasksData.tasks) ? tasksData.tasks : []);
    if (suppressAgentHudInChatMirror()) return;
    if (isAgentHudSuppressedByGoodbye()) {
        if (this._updateRafId) {
            cancelAnimationFrame(this._updateRafId);
            this._updateRafId = null;
        }
        this.hideAgentTaskHUD();
        return;
    }

    // RAF throttle: coalesce rapid-fire WebSocket updates into a single frame
    if (this._updateRafId) return;
    this._updateRafId = requestAnimationFrame(() => {
        this._updateRafId = null;
        this._doUpdateAgentTaskHUD();
    });
};

// Local fallback: mark tasks cancelled in the shared task map and re-render.
// The HUD is purely event-driven; when the backend is wedged (the very
// situation the user is cancelling out of) its task_update(cancelled) events
// may never arrive, leaving cards stuck on "running" forever. The cancel
// click handlers below call this after reaching the server so the UI always
// converges. Backend events for the same tasks merge idempotently in
// app-websocket.js.
window.AgentHUD._markTasksCancelledLocally = function (taskIds, status) {
    const map = window._agentTaskMap;
    if (!map || typeof map.forEach !== 'function' || map.size === 0) return;
    if (!window._agentTaskRemoveTimers) window._agentTaskRemoveTimers = new Map();
    const ids = Array.isArray(taskIds) ? new Set(taskIds) : null;
    // Optional status override: when the backend reports the task already
    // reached a different terminal state, mirror it instead of "cancelled".
    const terminalStatus = status || 'cancelled';
    const now = Date.now();
    let changed = false;
    map.forEach((t, id) => {
        if (!t || (ids && !ids.has(id))) return;
        if (t.status !== 'running' && t.status !== 'queued' && t.status !== 'waiting_user') return;
        const updatedTask = Object.assign({}, t, { status: terminalStatus, terminal_at: now });
        map.set(id, updatedTask);
        changed = true;
        // Schedule the same 25s map removal as the websocket event path —
        // sticky terminal tasks (failed/blocked/leveled/artifacts) stay until dismissed.
        // If the backend's own terminal event arrives later, app-websocket
        // clears this timer and installs its own (idempotent handoff).
        if (window._agentTaskRemoveTimers.has(id)) {
            clearTimeout(window._agentTaskRemoveTimers.get(id));
            window._agentTaskRemoveTimers.delete(id);
        }
        if (this.isStickyTerminalTask(updatedTask)) return;
        window._agentTaskRemoveTimers.set(id, setTimeout(() => {
            window._agentTaskRemoveTimers.delete(id);
            const current = window._agentTaskMap && window._agentTaskMap.get(id);
            if (!current || current.status !== terminalStatus) return;
            window._agentTaskMap.delete(id);
            const remaining = Array.from(window._agentTaskMap.values());
            window.AgentHUD.updateAgentTaskHUD({
                success: true,
                tasks: remaining,
                total_count: remaining.length,
                running_count: remaining.filter(t2 => t2.status === 'running' || t2.status === 'waiting_user').length,
                queued_count: remaining.filter(t2 => t2.status === 'queued').length,
                completed_count: remaining.filter(t2 => t2.status === 'completed').length,
                failed_count: remaining.filter(t2 => t2.status === 'failed').length,
                timestamp: new Date().toISOString()
            });
        }, 25000));
    });
    if (!changed) return;
    const tasks = Array.from(map.values());
    this.updateAgentTaskHUD({
        success: true,
        tasks: tasks,
        total_count: tasks.length,
        running_count: tasks.filter(t => t.status === 'running' || t.status === 'waiting_user').length,
        queued_count: tasks.filter(t => t.status === 'queued').length,
        completed_count: tasks.filter(t => t.status === 'completed').length,
        failed_count: tasks.filter(t => t.status === 'failed').length,
        timestamp: new Date().toISOString()
    });
};

// Internal: actual HUD update logic (called via RAF throttle)
window.AgentHUD._doUpdateAgentTaskHUD = function () {
    if (suppressAgentHudInChatMirror()) return;
    if (isAgentHudSuppressedByGoodbye()) {
        this.hideAgentTaskHUD();
        return;
    }
    const tasksData = this._latestTasksData;
    if (!tasksData) return;

    if (!document.getElementById('agent-task-hud') || !this._view) {
        // HUD not yet created (or its frame was left without a view) — create it now so incoming tasks can render
        if (typeof window.AgentHUD.createAgentTaskHUD === 'function') {
            window.AgentHUD.createAgentTaskHUD();
        }
        if (!document.getElementById('agent-task-hud')) return;
    }

    // Show running/queued tasks + recently completed/cancelled tasks (linger 25s) + sticky terminal tasks
    if (!this._taskFirstSeen) this._taskFirstSeen = {};
    if (!this._taskStatusById) this._taskStatusById = {};
    if (!this._taskTerminalAt) this._taskTerminalAt = {};
    const now = Date.now();
    const MIN_DISPLAY_MS = 25000; // non-sticky terminal tasks linger for 25 seconds
    const previousStatus = Object.assign({}, this._taskStatusById);

    // Track first-seen and terminal-at timestamps
    (tasksData.tasks || []).forEach(t => {
        if (!t.id) return;
        if (!this._taskFirstSeen[t.id]) this._taskFirstSeen[t.id] = now;
        this._taskStatusById[t.id] = t.status;
        // Record when a task first transitions to terminal status
        const isTerminal = isAgentTaskTerminalStatus(t.status);
        if (isTerminal && !this._taskTerminalAt[t.id]) {
            this._taskTerminalAt[t.id] = now;
        } else if (!isTerminal && this._taskTerminalAt[t.id]) {
            // blocked 的委托可以接着办；回到在办时清掉旧的结束时间，
            // 否则它再次结束时会被当成早就过了展示期。
            delete this._taskTerminalAt[t.id];
        }
    });

    // Show running/queued/waiting_user tasks + sticky terminal tasks (failed/blocked/leveled/artifacts)
    // + non-sticky terminal tasks still within the 25s linger window.
    const activeTasks = (tasksData.tasks || []).filter(t => {
        if (t.status === 'running' || t.status === 'queued' || t.status === 'waiting_user') return true;
        if (this.isStickyTerminalTask(t)) return true;
        const termAt = this._taskTerminalAt[t.id];
        if (termAt && (now - termAt) < MIN_DISPLAY_MS) return true;
        return false;
    });

    // Schedule a deferred re-render to clean up non-sticky lingering rows after they expire
    const lingeringTasks = activeTasks.filter(t =>
        t.status !== 'running' && t.status !== 'queued' && t.status !== 'waiting_user' && !this.isStickyTerminalTask(t)
    );
    if (lingeringTasks.length > 0) {
        // Reset timer so newly arrived terminal tasks get a full linger window
        if (this._lingerTimer) clearTimeout(this._lingerTimer);
        this._lingerTimer = setTimeout(() => {
            this._lingerTimer = null;
            if (window._agentTaskMap) {
                const snapshot = {
                    tasks: Array.from(window._agentTaskMap.values()),
                    running_count: 0,
                    queued_count: 0
                };
                snapshot.tasks.forEach(t => {
                    if (t.status === 'running' || t.status === 'waiting_user') snapshot.running_count++;
                    if (t.status === 'queued') snapshot.queued_count++;
                });
                window.AgentHUD.updateAgentTaskHUD(snapshot);
            }
        }, MIN_DISPLAY_MS);
    }

    // Auto-show HUD when there are active tasks (handles race with checkAndToggleTaskHUD)
    if (activeTasks.length > 0) {
        const hud = document.getElementById('agent-task-hud');
        // 有差事了：教程那种「没有差事也露出来」不再需要，差事都结束时照常退场
        this._hudForced = false;
        if (hud && (hud.style.display === 'none' || hud.style.opacity === '0' || !this._hudAllowed)) {
            if (typeof window.AgentHUD.showAgentTaskHUD === 'function') {
                window.AgentHUD.showAgentTaskHUD();
            }
        }
    }

    // Clean up old cache entries (older than 60s since terminal or first seen, skipping currently active/sticky tasks)
    const activeCacheIds = new Set(activeTasks.map(t => t.id));
    for (const tid in this._taskFirstSeen) {
        if (activeCacheIds.has(tid)) continue;
        const terminalAt = this._taskTerminalAt[tid];
        const cleanupBase = terminalAt || this._taskFirstSeen[tid];
        if (!cleanupBase || now - cleanupBase <= 60000) continue;
        delete this._taskFirstSeen[tid];
        delete this._taskStatusById[tid];
        delete this._taskTerminalAt[tid];
    }
    // 行不在了的那件，上一次展开的是哪只也不用再记着了。
    [this._subAskOpen].forEach(kept => {
        if (kept) Object.keys(kept).forEach(taskId => { if (!activeCacheIds.has(taskId)) delete kept[taskId]; });
    });

    // 先后由悬浮窗自己按要紧程度排；这里照到达的先后交过去（同样要紧的先来的在前）
    this._activeTasks = activeTasks;
    this._activeTaskById = new Map(activeTasks.map(t => [String(t.id), t]));
    const view = this._view;
    if (view) {
        view.setTasks(this._hudTasksNow());
        // 刚办完的那一件：收起着的时候，它的猫说一句结果，几秒后自己收回去
        if (!view.isOpen()) {
            activeTasks.forEach(t => {
                if (t.status !== 'completed' || !previousStatus[t.id] || previousStatus[t.id] === 'completed') return;
                const said = this._resolveTaskOutcomeText(t).text || agentHudWords('lineDone') || '办完了';
                view.say(String(t.id), said);
            });
        }
        this._applyHudPresence();
    }
    if (window.NekoPluginViews) window.NekoPluginViews.syncHud();
};

// 此刻的差事（悬浮窗认的形状），加上正要说的那一句
window.AgentHUD._hudTasksNow = function () {
    return (this._activeTasks || []).map(t => this._toHudTask(t)).concat(this._hudNoticesNow());
};
window.AgentHUD._rerenderHud = function () {
    if (this._view) this._view.setTasks(this._hudTasksNow());
};

// ===== 只给悬浮窗的一句话 =====
// 插件推给 HUD 的、程序自己的提醒（磁盘快满）：主服务认定用户在别处看不到的才带着来历过来（character_runtime.py 的
// _hud_notice_source），不弹提示条，也不经过她。收起着时它自己冒一句再收回，展开着时列表里多一行，
// 没有差事时悬浮窗出来说一句再收走（样子在 agent-hud-view.js）。这里只管说哪一句、说多久：
// - 一次只说一句。同一来历只留最新的：正说着时来了新的，说完这一句再说最新的那句，中间的跳过
// - 话多的插件一分钟最多自己冒出来三次，再来的先存着最新一句，到点再说；展开着的面板里不受这个限制
// - 鼠标停在上面时不计时；气泡被别的占着（鼠标指着别的猫、正在回答问话）时也不计时
// - 「显示悬浮窗」关着就不留；暂时看不到（变成猫、桌宠贴边探身、喵能力关着）时等着，十分钟还没机会说就算了
const HUD_NOTICE_SAY_MS = 4000;
const HUD_NOTICE_SAY_MAX_MS = 12000;
const HUD_NOTICE_CHAR_MS = 110;
const HUD_NOTICE_KEPT = 4;
const HUD_NOTICE_POPS = 3;
const HUD_NOTICE_POPS_MS = 60000;
const HUD_NOTICE_WAIT_MS = 600000;
const HUD_NOTICE_HOLD_MAX_MS = 60000;   // 鼠标一直停着也最多停住这么久（桌面壳里鼠标去了别的窗口，页面收不到它离开）；看不到的时间不算
const HUD_NOTICE_TICK_MS = 250;

// 一句话要多久看得完：汉字、假名、谚文一个算一个，字母算小半个
function hudNoticeSayMs(text) {
    let n = 0;
    for (const ch of text) n += ch.codePointAt(0) > 0x2e7f || (ch >= '\u1100' && ch <= '\u11ff') ? 1 : .45;
    return Math.min(HUD_NOTICE_SAY_MAX_MS, Math.max(HUD_NOTICE_SAY_MS, Math.round(n * HUD_NOTICE_CHAR_MS)));
}
const hudNoticeId = (n) => 'notice:' + n.key;

// source：{ kind: 'plugin' | 'system', id, name }。返回 true 表示收下了（不等于已经露出来）；排满了、轮不上它就是 false
window.AgentHUD.showNotice = function (source, text) {
    const said = typeof text === 'string' ? text.trim() : '';
    if (!said || !source || typeof source !== 'object') return false;
    if (suppressAgentHudInChatMirror() || isStandaloneAgentHudPage()) return false;
    if (!isAgentTaskHudVisiblePreferenceEnabled()) return false;
    const kind = source.kind === 'plugin' ? 'plugin' : 'system';
    const key = kind + ':' + String(source.id || '');
    if (!this._notices) this._notices = [];
    const list = this._notices;
    const notice = {
        key, kind, who: String(source.name || ''), text: said, at: Date.now(),
        left: hudNoticeSayMs(said), rowLeft: this.TERMINAL_LINGER_MS, said: false, speaking: false, out: 0, seen: 0, next: null
    };
    const at = list.findIndex((n) => n.key === key);
    if (at < 0) list.push(notice);
    else if (list[at].speaking) list[at].next = notice;
    else list[at] = notice;
    if (list.length > HUD_NOTICE_KEPT) {
        // 先挤掉最早的插件那句；程序自己的提醒（磁盘满了）留着。别的都动不得时，挤掉的就是刚来的这一句
        let drop = list.findIndex((n) => !n.speaking && n.kind === 'plugin');
        if (drop < 0) drop = list.findIndex((n) => !n.speaking);
        if (drop >= 0 && list.splice(drop, 1)[0] === notice) return false;
    }
    this._noticeTick();
    if (!this._noticeTimer && this._notices.length) this._noticeTimer = setInterval(() => this._noticeTick(), HUD_NOTICE_TICK_MS);
    return true;
};

// 面板开着：每一句都占一行。收起着或者没有差事：只有正在说的那一句
window.AgentHUD._hudNoticesNow = function () {
    const view = this._view;
    const open = !!view && view.isShown() && view.isOpen();
    return (this._notices || []).filter((n) => open || n.speaking).map((n) => {
        const who = n.who || (n.kind === 'plugin' ? agentHudWords('typeUserPlugin') || '用户插件' : agentHudWords('panelTitle') || '喵能力');
        const late = Date.now() - n.at > 60000;
        return {
            id: hudNoticeId(n), kind: 'notice', source: n.kind, role: '', who, whoFull: who, title: n.text, status: 'note',
            icon: n.kind === 'plugin' ? 'puzzle' : 'bolt',
            when: late ? new Date(n.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '',
            startTime: '', doing: '', note: '', detail: false, speaking: n.speaking
        };
    });
};

window.AgentHUD._noticeTick = function () {
    const now = Date.now();
    const passed = Math.min(1000, Math.max(0, now - (this._noticeTickAt || now)));
    this._noticeTickAt = now;
    // 十分钟从上次看得到它的时候算起，还没露过面就从收到时算。排在后面的新一句按自己的时间算，不跟着前一句走
    const fresh = (n) => !!n && now - (n.seen || n.at) < HUD_NOTICE_WAIT_MS;
    let list = (this._notices || []).map((n) => {
        if (!fresh(n.next)) n.next = null;
        return fresh(n) ? n : n.next;
    }).filter(Boolean);
    if (!isAgentTaskHudVisiblePreferenceEnabled()) list = [];
    if (list.length && (!this._view || !document.getElementById('agent-task-hud'))) this.createAgentTaskHUD();
    const view = this._view;
    const open = !!view && view.isShown() && view.isOpen();
    if (view && this._hudAllowed && !document.hidden) {
        const counts = !view.isHeld();
        if (open) {
            // 画在列表里了才计时（插件内容占着列表、列表先不换时看不见）。有差事在就和办完的差事留得一样久，没有就说完即收
            const working = (this._activeTasks || []).length > 0;
            list.forEach((n) => {
                if (n.next) { Object.assign(n, n.next); }
                n.speaking = false;
                if (!view.isSaying(hudNoticeId(n), n.text)) return;
                n.seen = now;
                n.out += passed;
                if (!counts && n.out <= HUD_NOTICE_HOLD_MAX_MS) return;
                n.left -= passed;
                n.rowLeft -= passed;
                if (n.left <= 0) n.said = true;
            });
            list = list.filter((n) => (working ? n.rowLeft : n.left) > 0);
        } else {
            if (!this._noticePops) this._noticePops = new Map();
            const pops = this._noticePops;
            pops.forEach((times, key) => {
                const recent = times.filter((t) => now - t < HUD_NOTICE_POPS_MS);
                if (recent.length) pops.set(key, recent); else pops.delete(key);
            });
            list = list.filter((n) => !n.said);   // 展开着时已经看过的，收起后不再说一遍
            const talking = list.find((n) => n.speaking);
            if (talking) {
                // 气泡让给了别的（先说办完的结果、正在回答问话、鼠标指着别的猫）就看不到它，这段时间什么都不算
                if (view.isSaying(hudNoticeId(talking), talking.text)) {
                    talking.seen = now;
                    talking.out += passed;
                    if (counts) talking.left -= passed;
                }
                if (talking.left <= 0 || talking.out > HUD_NOTICE_HOLD_MAX_MS) {
                    list = list.filter((n) => n !== talking).concat(talking.next ? [talking.next] : []);
                }
            }
            if (!list.some((n) => n.speaking)) {
                const turn = list.find((n) => (pops.get(n.key) || []).length < HUD_NOTICE_POPS);
                if (turn) {
                    turn.speaking = true;
                    turn.out = 0;
                    pops.set(turn.key, (pops.get(turn.key) || []).concat(now));
                }
            }
        }
    }
    this._notices = list;
    if (!list.length && this._noticeTimer) { clearInterval(this._noticeTimer); this._noticeTimer = null; }
    // 露着的有变化才重画
    const shown = this._hudNoticesNow().map((n) => [n.id, n.title, n.when, n.speaking].join('|')).join('||');
    if (shown === (this._noticesShown || '')) return;
    this._noticesShown = shown;
    if (!view) return;
    this._rerenderHud();
    this._applyHudPresence();
};

// 每秒刷新一次已用时间（app-agent.js 的 updateTaskRunningTimes 调）
window.AgentHUD.tickTaskTimes = function () {
    if (this._view) this._view.tick();
};

// 「停下这件事」：已经结束的就是「知道了，收走」；在办的先请后端停下，停下了这一行收掉
window.AgentHUD._stopHudTask = async function (vt) {
    const id = vt && vt.id;
    if (!id) return false;
    if (vt.kind === 'notice') {
        // 这一行可能是旧的（同下）：同一来历已经换成新的一句了，就不收走没看过的那句
        if ((this._notices || []).some((n) => hudNoticeId(n) === id && n.text !== vt.title)) {
            this._rerenderHud();
            return false;
        }
        this._notices = (this._notices || []).filter((n) => hudNoticeId(n) !== id);
        this._noticeTick();
        return true;
    }
    if (['done', 'failed', 'blocked', 'cancelled'].indexOf(vt.status) !== -1) {
        // 这一行可能是旧的（等回答结果时悬浮窗先不换行）：它其实又在办了，就不收走，按现在的样子重画
        const current = window._agentTaskMap && window._agentTaskMap.get(id);
        if (current && ['queued', 'running', 'waiting_user'].indexOf(current.status) !== -1) {
            this._rerenderHud();
            return false;
        }
        this.dismissTerminalTask(id);
        return true;
    }
    // 同一件的停下请求还在路上（中途重画出来的新按钮又被点了）：等同一个请求，不再发第二个
    if (!this._stoppingTasks) this._stoppingTasks = new Map();
    if (this._stoppingTasks.has(id)) return this._stoppingTasks.get(id);
    const asked = this._cancelHudTask(id);
    this._stoppingTasks.set(id, asked);
    asked.finally(() => { if (this._stoppingTasks.get(id) === asked) this._stoppingTasks.delete(id); });
    return asked;
};
window.AgentHUD._cancelHudTask = async function (id) {
    try {
        const r = await _agentHudMutationFetch(`/api/agent/tasks/${encodeURIComponent(id)}/cancel`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' }
        });
        // 2xx → the backend handled the cancel (marking locally is an
        // idempotent fallback for when its event can't arrive);
        // 404 → the backend no longer tracks this task, the row is an
        // orphan (e.g. left behind by an earlier end_all) — clear it;
        // 504 → proxy timed out AFTER forwarding, the cancel did land.
        // Anything else (502 connect error, 501 remote block) means the
        // request never reached the tool server — keep the row and
        // re-enable the button for retry.
        if (r.ok || r.status === 404 || r.status === 504) {
            // "task is not active" (200 + success:false) means the task
            // hit a different terminal state right before the click —
            // mirror that status instead of faking "cancelled", and leave
            // the row up so its result can still be read.
            let realStatus = null;
            if (r.ok) {
                try {
                    const body = await r.json();
                    if (body && body.success === false
                        && ['completed', 'failed', 'cancelled', 'blocked'].indexOf(body.status) !== -1) {
                        realStatus = body.status;
                    }
                } catch (_) { /* empty or non-JSON body */ }
            }
            if (window.AgentHUD._markTasksCancelledLocally) {
                window.AgentHUD._markTasksCancelledLocally([id], realStatus || undefined);
            }
            if (!realStatus || realStatus === 'cancelled') this.dismissTerminalTask(id);
            return true;
        }
        return false;
    } catch (err) {
        console.error('[AgentHUD] Cancel task failed:', err);
        // Network-level failure: the request never reached the server.
        // Re-enable the button so the user can retry.
        return false;
    }
};

// 「全部停下」：先问一句，再请后端把在办的都停下
window.AgentHUD._stopAllHudTasks = async function () {
    const msg = window.t ? window.t('agent.taskHud.cancelConfirm') : '确定要终止所有正在进行的任务吗？';
    const title = agentHudWords('stopAll') || (window.t ? window.t('agent.taskHud.cancelAll') : '终止所有任务');
    const confirmed = typeof window.showConfirm === 'function' ? await window.showConfirm(msg, title, { danger: true }) : true;
    if (!confirmed) return false;
    try {
        const r = await _agentHudMutationFetch('/api/agent/admin/control', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ action: 'end_all' })
        });
        // 2xx → end_all ran; 504 → the proxy timed out AFTER forwarding,
        // so the tool server keeps executing end_all to completion.
        // Either way the backend registry ends up cleared — apply the
        // terminal state locally in case its task_update events never
        // arrive (stuck dispatch). Other failures (500 connect error,
        // 501 remote block) mean the request never landed: don't lie.
        if (r.ok || r.status === 504) {
            if (window.AgentHUD._markTasksCancelledLocally) {
                window.AgentHUD._markTasksCancelledLocally();
            }
            return true;
        }
    } catch (err) {
        console.error('[AgentHUD] Cancel all tasks failed:', err);
    }
    return false;
};

// 「补的那句没送到」：写在这件任务那一行的第三行，留一会儿就撤。
window.AgentHUD._noteLost = function (taskId, said) {
    if (!this._askNotices) this._askNotices = {};
    this._askNotices[taskId] = said;
    setTimeout(() => {
        if (this._askNotices[taskId] !== said) return;
        delete this._askNotices[taskId];
        this._rerenderHud();
    }, 15000);
    this._rerenderHud();
};

// 办这件事的使魔的全称：职能加名片标题（task.familiar：后端从台账里数出来的职能、名片标题）。
// 悬浮窗那一行里只写职能（地方小），全称放在鼠标移上去的提示里。没有它的任务（插件、还没分到使魔的委托）照旧只写「使魔」。
window.AgentHUD._familiarName = function (task) {
    // 缺译时 window.t 原样返回键名（是个真值），所以和行里的简称一样走 agentHudWords 的回退
    const base = agentHudWords('typeTaskAgent') || '使魔';
    const familiar = task && task.familiar;
    if (!familiar || typeof familiar !== 'object') return base;
    const preset = String(familiar.preset || '');
    const role = (/^[a-z_]+$/.test(preset) ? agentHudWords('roles.' + preset) : '') || base;
    const title = String(familiar.title || '').trim();
    return title ? role + ' "' + title + '"' : role;
};

// ===== i18n 就绪 / 语言切换后重译任务 HUD =====
// 悬浮窗里的字（标题、状态那句、按钮）是建的时候用 window.t 写进去的，没有 data-i18n，i18n 的 updatePageTexts() 不会重译它们。
// HUD 可能在 i18n 初始化完成前就抢先建好（启动时后端恢复了上次的任务），语言切换时也一样：
// 这里监听 localechange（i18n 初始化完成及语言切换时派发），把整块按当前语言重建一遍（问话那一块也重画）。
window.AgentHUD.refreshHudI18n = function () {
    if (typeof window.t !== 'function') return;
    // 仅当 i18n 真正解析出翻译（而非降级返回 key）时才重译，避免把兜底文案覆盖成 key。
    const titleText = window.t('agent.taskHud.panelTitle');
    if (!titleText || titleText === 'agent.taskHud.panelTitle') return;
    const hud = document.getElementById('agent-task-hud');
    if (hud) hud.setAttribute('aria-label', titleText);
    if (!this._view) return;
    this._view.relayout(true);
    if (this._activeTasks || (this._notices && this._notices.length)) this._rerenderHud();
};

window.addEventListener('localechange', function () {
    try {
        if (window.AgentHUD && typeof window.AgentHUD.refreshHudI18n === 'function') {
            window.AgentHUD.refreshHudI18n();
        }
    } catch (_) { /* ignore */ }
});
