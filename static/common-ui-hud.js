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
        !body.classList.contains('lanlan-pet-mode') &&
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
        if (window.AgentHUD._cleanupDragging) {
            window.AgentHUD._cleanupDragging();
            window.AgentHUD._cleanupDragging = null;
        }
        hud.remove();
    }
    if (window.AgentHUD._updateRafId) cancelAnimationFrame(window.AgentHUD._updateRafId);
    if (window.AgentHUD._hideTimeout) clearTimeout(window.AgentHUD._hideTimeout);
    if (window.AgentHUD._lingerTimer) clearTimeout(window.AgentHUD._lingerTimer);
    window.AgentHUD._updateRafId = null;
    window.AgentHUD._hideTimeout = null;
    window.AgentHUD._lingerTimer = null;
    return true;
}

var PLUGIN_DASHBOARD_REDIRECT_URL = '/api/agent/user_plugin/dashboard';
const STANDALONE_HUD_POSITION = Object.freeze({
    top: '0',
    left: '0',
    right: 'auto',
    transform: 'none'
});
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

// 悬浮窗显不显示由 agent 进程记着（喵能力界面「使魔运行时 → 内置能力」里改，app/agent_task_hud.py），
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
var POWER_DASHBOARD_HANDSHAKE_TIMEOUT_MS = 8000;
var _powerDashboardReadyOrigin = '';
var _powerDashboardReadyWindow = null;
var _pendingPowerDetailRef = null;
var _pendingPowerDetailWindow = null;
var _pendingPowerDetailAt = 0;

var ALLOWED_POWER_PAGES = {
    'model-api': true,
    knowledge: true,
    commission: true,
    familiar: true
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
        if (normalized.project) target.searchParams.set('project', normalized.project);
        if (normalized.tab) target.searchParams.set('tab', normalized.tab);
    }
    return target.toString();
}

function invalidatePowerDashboardHandshake(targetWindow) {
    if (!targetWindow || _powerDashboardReadyWindow === targetWindow) {
        _powerDashboardReadyOrigin = '';
        _powerDashboardReadyWindow = null;
    }
    if (!targetWindow || _pendingPowerDetailWindow === targetWindow) {
        _pendingPowerDetailRef = null;
        _pendingPowerDetailWindow = null;
        _pendingPowerDetailAt = 0;
    }
}

function resolvePowerDashboardOrigin(existingWindow) {
    // Only navigate via postMessage after the matching window has completed its
    // neko:power_dashboard_ready handshake, so messages are never dropped while loading.
    if (_powerDashboardReadyOrigin && _powerDashboardReadyWindow === existingWindow) {
        return _powerDashboardReadyOrigin;
    }
    return '';
}

window.addEventListener('message', function (event) {
    try {
        if (!event || !event.data) return;
        const msgType = event.data.type;
        if (msgType === 'neko:power_dashboard_unloading') {
            if (_powerDashboardReadyWindow
                && event.source === _powerDashboardReadyWindow
                && event.origin === _powerDashboardReadyOrigin) {
                invalidatePowerDashboardHandshake(event.source);
            }
            return;
        }
        if (msgType !== 'neko:power_dashboard_ready') return;
        const opened = window._openedWindows && window._openedWindows[PLUGIN_DASHBOARD_WINDOW_NAME];
        if (!opened || opened.closed || event.source !== opened) return;
        if (typeof event.origin === 'string' && event.origin && event.origin !== 'null') {
            _powerDashboardReadyOrigin = event.origin;
            _powerDashboardReadyWindow = opened;
            if (_pendingPowerDetailRef && _pendingPowerDetailWindow === opened
                && typeof opened.postMessage === 'function') {
                const pendingRef = _pendingPowerDetailRef;
                _pendingPowerDetailRef = null;
                _pendingPowerDetailWindow = null;
                _pendingPowerDetailAt = 0;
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

// 锤子按钮：打开喵能力界面（插件服务的 /ui/，和小面板里「管理面板」是同一个窗口）。
// 无参时窗口已经开着只把它叫到前面（navigateOnReuse: false）：不重新载入、不改大小；
// 传入结构化深链 ref 时，若当前开窗者持有未关闭句柄且已知控制台 origin，走跨源 postMessage 无刷新切路由并聚焦，
// 否则拼接 /api/agent/user_plugin/dashboard?... 直接打开。
window.AgentHUD.openPowerWindow = function (ref) {
    const normalizedRef = normalizePowerDetailRef(ref);
    const features = buildPluginDashboardWindowFeatures();
    const existingWindow = window._openedWindows && window._openedWindows[PLUGIN_DASHBOARD_WINDOW_NAME];

    if (normalizedRef) {
        if (existingWindow && !existingWindow.closed) {
            if (_pendingPowerDetailWindow === existingWindow && _powerDashboardReadyWindow !== existingWindow) {
                const pendingAgeMs = Date.now() - _pendingPowerDetailAt;
                if (_pendingPowerDetailAt > 0 && pendingAgeMs >= 0 && pendingAgeMs < POWER_DASHBOARD_HANDSHAKE_TIMEOUT_MS) {
                    // Dashboard window is still booting and has not yet sent neko:power_dashboard_ready.
                    // Update the pending target so the handshake listener delivers the latest ref once mounted.
                    _pendingPowerDetailRef = normalizedRef;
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
                _pendingPowerDetailRef = null;
                _pendingPowerDetailWindow = null;
                _pendingPowerDetailAt = 0;
            }
            const dashboardOrigin = resolvePowerDashboardOrigin(existingWindow);
            if (dashboardOrigin && typeof existingWindow.postMessage === 'function') {
                try {
                    _pendingPowerDetailRef = null;
                    _pendingPowerDetailWindow = null;
                    _pendingPowerDetailAt = 0;
                    existingWindow.postMessage({ type: 'neko:navigate_power', ref: normalizedRef }, dashboardOrigin);
                    if (typeof window.requestOpenedWindowRestore === 'function') {
                        window.requestOpenedWindowRestore(existingWindow);
                    }
                    existingWindow.focus();
                    return existingWindow;
                } catch (_) { /* Fall back to URL navigation below. */ }
            }
        }
        const deepUrl = buildPluginDashboardUrl(normalizedRef);
        invalidatePowerDashboardHandshake();
        let deepOpened = null;
        if (typeof window.openOrFocusWindow === 'function') {
            deepOpened = window.openOrFocusWindow(deepUrl, PLUGIN_DASHBOARD_WINDOW_NAME, features, {
                navigateOnReuse: true,
                preserveGeometryOnReuse: true
            });
        } else if (existingWindow && !existingWindow.closed) {
            try {
                existingWindow.location.href = deepUrl;
                deepOpened = existingWindow;
            } catch (_) {
                deepOpened = window.open(deepUrl, PLUGIN_DASHBOARD_WINDOW_NAME, features);
            }
        } else {
            deepOpened = window.open(deepUrl, PLUGIN_DASHBOARD_WINDOW_NAME, features);
        }
        if (deepOpened) {
            if (!window._openedWindows) window._openedWindows = {};
            _pendingPowerDetailRef = normalizedRef;
            _pendingPowerDetailWindow = deepOpened;
            _pendingPowerDetailAt = Date.now();
            window._openedWindows[PLUGIN_DASHBOARD_WINDOW_NAME] = deepOpened;
            try {
                deepOpened.focus();
            } catch (_) {}
        }
        return deepOpened;
    }

    _pendingPowerDetailRef = null;
    _pendingPowerDetailWindow = null;
    _pendingPowerDetailAt = 0;
    const targetUrl = new URL(getPluginDashboardRedirectUrl(), document.baseURI || window.location.href).toString();
    let openedWindow = null;
    if (typeof window.openOrFocusWindow === 'function') {
        openedWindow = window.openOrFocusWindow(targetUrl, PLUGIN_DASHBOARD_WINDOW_NAME, features, {
            navigateOnReuse: false,
            preserveGeometryOnReuse: true
        });
    } else if (existingWindow && !existingWindow.closed) {
        openedWindow = existingWindow;
    } else {
        openedWindow = window.open(targetUrl, PLUGIN_DASHBOARD_WINDOW_NAME, features);
    }
    if (openedWindow) {
        if (!window._openedWindows) {
            window._openedWindows = {};
        }
        if (window._openedWindows[PLUGIN_DASHBOARD_WINDOW_NAME] !== openedWindow) {
            invalidatePowerDashboardHandshake();
        }
        window._openedWindows[PLUGIN_DASHBOARD_WINDOW_NAME] = openedWindow;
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
        const arg = resolved
            ? Object.assign({}, resolved, { defaultValue: AGENT_HUD_MISSING_UI_NOTICE_SENTINEL })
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
                const fromT = window.t(key, resolved ? Object.assign({}, resolved, { defaultValue: AGENT_HUD_MISSING_UI_NOTICE_SENTINEL }) : undefined);
                if (typeof fromT === 'string' && fromT && fromT !== key && fromT !== AGENT_HUD_MISSING_UI_NOTICE_SENTINEL) {
                    translated = fromT;
                }
            }
        } catch (_) {
            translated = '';
        }
        if (translated) {
            if (resolved) {
                translated = translated.replace(/\{\{([a-zA-Z0-9_]+)\}\}|\{([a-zA-Z0-9_]+)\}/g, function (match, dbl, sgl) {
                    const name = dbl || sgl || '';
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

// New cards and differential updates share this path so the visible text and
// tooltip source cannot drift apart while task_update events reuse DOM nodes.
window.AgentHUD._syncTaskDescriptionRow = function (card, task, isRunning) {
    if (!card) return;
    const rawDesc = this._getTaskRawDesc(task);
    const shortDesc = rawDesc ? window.AgentHUD._shortenDesc(rawDesc) : '';
    const doingText = typeof task.doing === 'string' ? task.doing.trim() : '';
    const resolvedOutcome = this._resolveTaskOutcomeText(task);
    const outcomeText = resolvedOutcome.text;
    const isTerminal = task.status === 'completed' || task.status === 'failed' || task.status === 'blocked' || task.status === 'cancelled';

    let displayMode = 'desc';
    let displayText = shortDesc;
    let tooltipText = rawDesc;
    if (isRunning && doingText) {
        displayMode = 'doing';
        displayText = doingText;
        tooltipText = rawDesc && rawDesc !== doingText ? `${rawDesc}\n${doingText}` : doingText;
    } else if (isTerminal && outcomeText) {
        displayMode = 'outcome';
        displayText = outcomeText;
        const tooltipParts = [];
        if (rawDesc && rawDesc !== outcomeText) tooltipParts.push(rawDesc);
        tooltipParts.push(outcomeText);
        if (resolvedOutcome.extraTooltip && resolvedOutcome.extraTooltip !== rawDesc) {
            tooltipParts.push(resolvedOutcome.extraTooltip);
        }
        tooltipText = tooltipParts.join('\n');
    }

    let descRow = card.querySelector('.task-card-desc');

    if (!displayText) {
        if (descRow) {
            if (window.NekoTooltip && typeof window.NekoTooltip.destroyFor === 'function') {
                window.NekoTooltip.destroyFor(descRow);
            }
            descRow.removeAttribute('title');
            descRow.remove();
        }
        return;
    }

    if (!descRow) {
        descRow = document.createElement('div');
        descRow.className = 'task-card-desc';
        Object.assign(descRow.style, {
            color: 'var(--neko-popup-text-sub, #888)',
            fontSize: '11px',
            lineHeight: '1.35',
            marginTop: '3px',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            whiteSpace: 'nowrap'
        });
        const progressRow = card.querySelector('.task-progress-row');
        const askRow = card.querySelector('.task-ask');
        if (progressRow) {
            card.insertBefore(descRow, progressRow);
        } else if (askRow) {
            card.insertBefore(descRow, askRow);
        } else {
            card.appendChild(descRow);
        }
    }

    if (displayMode === 'outcome') {
        descRow.style.whiteSpace = 'normal';
        descRow.style.display = '-webkit-box';
        descRow.style.webkitBoxOrient = 'vertical';
        descRow.style.webkitLineClamp = '2';
        descRow.style.color = 'var(--neko-popup-text, #444)';
    } else {
        descRow.style.display = 'block';
        descRow.style.whiteSpace = 'nowrap';
        descRow.style.webkitLineClamp = '';
        descRow.style.color = displayMode === 'doing'
            ? 'var(--neko-popup-text, #444)'
            : 'var(--neko-popup-text-sub, #888)';
    }
    descRow.dataset.displayMode = displayMode;

    const cacheKey = `${displayMode}:${displayText}:${tooltipText}`;
    if (descRow.dataset.rawDesc !== cacheKey) {
        descRow.textContent = displayText;
        descRow.dataset.rawDesc = cacheKey;
        // Bind only the description text, not the whole card, so cancel and drag
        // targets keep their existing pointer behavior.
        if (window.NekoTooltip && typeof window.NekoTooltip.attach === 'function') {
            window.NekoTooltip.attach(descRow, { text: tooltipText || displayText });
        } else {
            descRow.title = tooltipText || displayText;
        }
    }

    const expectedMargin = isRunning ? '3px' : '0';
    if (descRow.style.marginBottom !== expectedMargin) {
        descRow.style.marginBottom = expectedMargin;
    }
};

// The latest milestone the familiar reported while it works on (task.milestone, its own one
// or two sentences): one line under what it is doing, until the task is over. The words are
// the familiar's, in the language of the commission, so the row carries no label of its own.
window.AgentHUD._syncTaskMilestoneRow = function (card, task) {
    if (!card) return;
    const isTerminal = task.status === 'completed' || task.status === 'failed' || task.status === 'blocked' || task.status === 'cancelled';
    const text = (!isTerminal && typeof task.milestone === 'string') ? task.milestone.trim() : '';
    let row = card.querySelector('.task-card-milestone');
    if (!text) {
        if (row) row.remove();
        return;
    }
    if (!row) {
        row = document.createElement('div');
        row.className = 'task-card-milestone';
        Object.assign(row.style, {
            color: 'var(--neko-popup-text-sub, #888)',
            fontSize: '11px',
            lineHeight: '1.35',
            marginTop: '2px',
            marginBottom: '3px',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            whiteSpace: 'nowrap'
        });
    }
    // Placed on every sync, not only when made: what the familiar is doing may come after the
    // milestone did, and its row is put before the progress row, above this one.
    const descRow = card.querySelector('.task-card-desc');
    if (descRow && descRow.parentNode === card) {
        if (descRow.nextSibling !== row) card.insertBefore(row, descRow.nextSibling);
    } else {
        const before = card.querySelector('.task-progress-row') || card.querySelector('.task-ask');
        if (before && before.parentNode === card) {
            if (row.nextSibling !== before) card.insertBefore(row, before);
        } else if (row.parentNode !== card) {
            card.appendChild(row);
        }
    }
    const shown = `🚩 ${text}`;
    if (row.textContent !== shown) {
        row.textContent = shown;
        row.title = text;
    }
};

// 缓存当前显示器边界信息（多屏幕支持）
let cachedDisplayHUD = {
    x: 0,
    y: 0,
    width: window.innerWidth,
    height: window.innerHeight
};

function getAgentHudViewportBounds() {
    return {
        left: 0,
        top: 0,
        width: Math.max(1, Math.round(Number(window.innerWidth) || 1)),
        height: Math.max(1, Math.round(Number(window.innerHeight) || 1))
    };
}

function clampAgentHudViewportPosition(left, top, width, height) {
    const viewport = getAgentHudViewportBounds();
    const safeWidth = Math.max(1, Number(width) || 1);
    const safeHeight = Math.max(1, Number(height) || 1);
    const maxLeft = Math.max(viewport.left, viewport.left + viewport.width - safeWidth);
    const maxTop = Math.max(viewport.top, viewport.top + viewport.height - safeHeight);
    return {
        left: Math.max(viewport.left, Math.min(Number(left) || 0, maxLeft)),
        top: Math.max(viewport.top, Math.min(Number(top) || 0, maxTop))
    };
}

function getAgentHudPixelCoordinate(value, fallback) {
    const normalized = typeof value === 'string' ? value.trim().toLowerCase() : '';
    const numeric = parseFloat(normalized);
    if (normalized.endsWith('px') && Number.isFinite(numeric)) {
        return numeric;
    }
    const safeFallback = Number(fallback);
    return Number.isFinite(safeFallback) ? safeFallback : 0;
}

function clampAgentHudElementToViewport(hud, options = {}) {
    if (!hud) return null;
    const rect = hud.getBoundingClientRect();
    const currentLeft = getAgentHudPixelCoordinate(hud.style.left, rect.left);
    const currentTop = getAgentHudPixelCoordinate(hud.style.top, rect.top);
    const clamped = clampAgentHudViewportPosition(currentLeft, currentTop, rect.width, rect.height);
    hud.style.left = clamped.left + 'px';
    hud.style.top = clamped.top + 'px';
    hud.style.right = 'auto';
    hud.style.transform = 'none';

    if (options.persist) {
        try {
            localStorage.setItem('agent-task-hud-position', JSON.stringify({
                left: hud.style.left,
                top: hud.style.top,
                right: hud.style.right,
                transform: hud.style.transform
            }));
        } catch (error) {
            console.warn('Failed to save position to localStorage:', error);
        }
    }
    return clamped;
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
                icon: '⚙',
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
            const configIcon = document.createElement('span');
            configIcon.textContent = actionConfig.icon;
            configIcon.style.fontSize = '13px';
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
            const configArrow = document.createElement('span');
            configArrow.textContent = '↗';
            configArrow.style.marginLeft = 'auto';
            configArrow.style.opacity = '0.5';
            configArrow.style.fontSize = '11px';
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
                    invalidatePowerDashboardHandshake();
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
                        invalidatePowerDashboardHandshake();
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

// 创建 Agent 任务 HUD（屏幕正中右侧）
window.AgentHUD.createAgentTaskHUD = function () {
    if (suppressAgentHudInChatMirror()) return null;
    // 如果已存在则不重复创建
    if (document.getElementById('agent-task-hud')) {
        return document.getElementById('agent-task-hud');
    }

    if (this._cleanupDragging) {
        this._cleanupDragging();
        this._cleanupDragging = null;
    }

    const hud = document.createElement('div');
    hud.id = 'agent-task-hud';

    // 获取保存的位置或使用默认位置
    const standaloneAgentHud = isStandaloneAgentHudPage();
    const savedPos = standaloneAgentHud ? null : localStorage.getItem('agent-task-hud-position');
    let position = { top: '50%', right: '20px', transform: 'translateY(-50%)' };

    if (standaloneAgentHud) {
        position = STANDALONE_HUD_POSITION;
    }

    if (!standaloneAgentHud && savedPos) {
        try {
            const parsed = JSON.parse(savedPos);
            position = {
                top: parsed.top || '50%',
                left: parsed.left || null,
                right: parsed.right || '20px',
                transform: parsed.transform || 'translateY(-50%)'
            };
        } catch (e) {
            console.warn('Failed to parse saved position:', e);
        }
    }

    Object.assign(hud.style, {
        position: 'fixed',
        width: standaloneAgentHud ? '100%' : '320px',
        maxHeight: standaloneAgentHud ? '100vh' : '60vh',
        height: standaloneAgentHud ? '100%' : '',
        background: 'var(--neko-popup-bg, rgba(255, 255, 255, 0.65))',
        backdropFilter: 'saturate(180%) blur(20px)',
        WebkitBackdropFilter: 'saturate(180%) blur(20px)',
        borderRadius: '8px',
        padding: '0',
        border: 'var(--neko-popup-border, 1px solid rgba(255, 255, 255, 0.18))',
        boxShadow: 'var(--neko-popup-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 8px 16px rgba(0,0,0,0.08), 0 16px 32px rgba(0,0,0,0.04))',
        color: 'var(--neko-popup-text, #333)',
        fontFamily: "'Segoe UI', 'SF Pro Display', -apple-system, sans-serif",
        fontSize: '13px',
        zIndex: '9999',
        display: 'none',
        flexDirection: 'column',
        gap: '12px',
        pointerEvents: 'auto',
        overflowY: 'auto',
        transition: 'opacity 0.4s cubic-bezier(0.16, 1, 0.3, 1), transform 0.4s cubic-bezier(0.16, 1, 0.3, 1), box-shadow 0.3s ease, width 0.4s cubic-bezier(0.16, 1, 0.3, 1), padding 0.4s ease, max-height 0.4s ease',
        cursor: standaloneAgentHud ? 'default' : 'move',
        userSelect: 'none',
        willChange: 'transform, width',
        contain: 'layout style paint'
    });

    // 应用保存的位置
    if (position.top) hud.style.top = position.top;
    if (position.left) hud.style.left = position.left;
    if (position.right) hud.style.right = position.right;
    if (position.transform) hud.style.transform = position.transform;

    // HUD 标题栏
    const header = document.createElement('div');
    header.id = 'agent-task-hud-header';
    Object.assign(header.style, {
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        padding: '12px 16px',
        margin: '0',
        backgroundColor: 'var(--neko-hud-header-bg, rgba(255, 255, 255, 0.85))',
        borderTopLeftRadius: '8px',
        borderTopRightRadius: '8px',
        borderBottom: '1px solid var(--neko-popup-separator, rgba(0, 0, 0, 0.08))',
        touchAction: 'none',
        transition: 'padding 0.4s ease, margin 0.4s ease, border-color 0.4s ease, border-radius 0.4s ease, background-color 0.4s ease'
    });

    const title = document.createElement('div');
    title.id = 'agent-task-hud-title';
    title.innerHTML = `<span style="color: var(--neko-popup-accent, #2a7bc4); margin-right: 8px;">⚡</span>${window.t ? window.t('agent.taskHud.title') : 'Agent 任务'}`;
    Object.assign(title.style, {
        fontWeight: '600',
        fontSize: '15px',
        color: 'var(--neko-popup-text, #333)',
        transition: 'width 0.3s ease, opacity 0.3s ease',
        overflow: 'hidden',
        whiteSpace: 'nowrap'
    });

    // 统计信息
    const stats = document.createElement('div');
    stats.id = 'agent-task-hud-stats';
    Object.assign(stats.style, {
        display: 'flex',
        gap: '12px',
        fontSize: '11px'
    });
    stats.innerHTML = `
        <span style="color: var(--neko-popup-accent, #2a7bc4);" title="${window.t ? window.t('agent.taskHud.running') : '运行中'}">● <span id="hud-running-count">0</span></span>
        <span style="color: var(--neko-popup-text-sub, #666);" title="${window.t ? window.t('agent.taskHud.queued') : '队列中'}">◐ <span id="hud-queued-count">0</span></span>
    `;

    // 右侧容器（stats + minimize）
    const headerRight = document.createElement('div');
    Object.assign(headerRight.style, {
        display: 'flex',
        alignItems: 'center',
        gap: '8px',
        flexShrink: '0'
    });

    // 最小化按钮
    const minimizeBtn = document.createElement('div');
    minimizeBtn.id = 'agent-task-hud-minimize';
    minimizeBtn.innerHTML = '▼';
    Object.assign(minimizeBtn.style, {
        width: '22px',
        height: '22px',
        borderRadius: '6px',
        background: 'var(--neko-popup-accent-bg, rgba(42, 123, 196, 0.12))',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        fontSize: '10px',
        fontWeight: 'bold',
        color: 'var(--neko-popup-accent, #2a7bc4)',
        cursor: 'pointer',
        transition: 'all 0.2s ease',
        flexShrink: '0'
    });
    minimizeBtn.title = window.t ? window.t('agent.taskHud.minimize') : '折叠/展开';

    // 终止按钮
    const cancelBtn = document.createElement('div');
    cancelBtn.id = 'agent-task-hud-cancel';
    cancelBtn.innerHTML = '✕';
    Object.assign(cancelBtn.style, {
        width: '22px',
        height: '22px',
        borderRadius: '6px',
        background: 'var(--neko-popup-error-bg, rgba(220, 53, 69, 0.12))',
        display: 'none',
        alignItems: 'center',
        justifyContent: 'center',
        fontSize: '11px',
        fontWeight: 'bold',
        color: 'var(--neko-popup-error, #dc3545)',
        cursor: 'pointer',
        transition: 'all 0.2s ease',
        flexShrink: '0'
    });
    cancelBtn.title = window.t ? window.t('agent.taskHud.cancelAll') : '终止所有任务';
    cancelBtn.addEventListener('click', async (e) => {
        e.stopPropagation();
        const msg = window.t ? window.t('agent.taskHud.cancelConfirm') : '确定要终止所有正在进行的任务吗？';
        const title = window.t ? window.t('agent.taskHud.cancelAll') : '终止所有任务';
        const confirmed = await window.showConfirm(msg, title, { danger: true });
        if (!confirmed) return;
        try {
            cancelBtn.style.opacity = '0.5';
            cancelBtn.style.pointerEvents = 'none';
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
            }
        } catch (err) {
            console.error('[AgentHUD] Cancel all tasks failed:', err);
        } finally {
            cancelBtn.style.opacity = '1';
            cancelBtn.style.pointerEvents = 'auto';
        }
    });

    headerRight.appendChild(stats);
    headerRight.appendChild(cancelBtn);
    headerRight.appendChild(minimizeBtn);
    header.appendChild(title);
    header.appendChild(headerRight);
    hud.appendChild(header);

    // 任务列表容器
    const taskList = document.createElement('div');
    taskList.id = 'agent-task-list';
    Object.assign(taskList.style, {
        display: 'flex',
        flexDirection: 'column',
        gap: '8px',
        padding: '0 16px 16px 16px',
        maxHeight: 'calc(60vh - 80px)',
        overflowY: 'auto',
        transition: 'max-height 0.3s ease, opacity 0.3s ease, padding 0.3s ease',
        contain: 'layout style'
    });

    // 整体折叠逻辑 (key v2: reset stale collapsed state)
    const applyHudCollapsed = (collapsed) => {
        hud.dataset.agentHudCollapsed = String(collapsed);
        if (!collapsed && hud.style.display !== 'none') {
            // Check edge collision for smooth unfolding direction towards the left
            const rect = hud.getBoundingClientRect();
            if (hud.style.left && hud.style.left !== 'auto') {
                const currentLeft = parseFloat(hud.style.left) || rect.left;
                if (currentLeft + 320 > window.innerWidth) {
                    // It will overflow right. Convert left anchor to right anchor
                    const currentRight = window.innerWidth - rect.right;
                    if (window.innerWidth - currentRight - 320 > 0) {
                        hud.style.right = currentRight + 'px';
                        hud.style.left = 'auto'; // let it expand to the left
                    } else {
                        hud.style.left = '0px';
                        hud.style.right = 'auto';
                    }
                }
            }
        }

        if (collapsed) {
            hud.style.width = 'auto';
            hud.style.gap = '0'; 
            
            header.style.padding = '12px 16px';
            header.style.backgroundColor = 'var(--neko-hud-header-bg, rgba(255, 255, 255, 0.85))';
            header.style.borderBottom = 'none';
            header.style.justifyContent = 'center';
            header.style.borderRadius = '8px'; // round all corners
            
            title.style.display = 'none';
            stats.style.display = 'flex';
            taskList.style.display = 'none'; 
            taskList.style.opacity = '0';
            minimizeBtn.style.transform = 'rotate(-90deg)';
        } else {
            hud.style.width = standaloneAgentHud ? '100%' : '320px';
            hud.style.gap = '12px'; 
            
            header.style.padding = '12px 16px';
            header.style.backgroundColor = 'var(--neko-hud-header-bg, rgba(255, 255, 255, 0.85))';
            header.style.borderBottom = '1px solid var(--neko-popup-separator, rgba(0, 0, 0, 0.08))';
            header.style.justifyContent = 'space-between';
            header.style.borderRadius = '8px 8px 0 0'; // round only top corners
            
            title.style.display = '';
            stats.style.display = 'flex';
            taskList.style.display = 'flex'; 
            taskList.style.maxHeight = 'calc(60vh - 80px)';
            taskList.style.opacity = '1';
            taskList.style.overflowY = 'auto';
            minimizeBtn.style.transform = 'rotate(0deg)';
        }
        if (window.NekoPluginViews) window.NekoPluginViews.syncHud();
    };

    // Default: expanded
    let hudCollapsed = false;
    try { hudCollapsed = localStorage.getItem(AGENT_TASK_HUD_COLLAPSED_KEY) === 'true'; } catch (_) { }
    applyHudCollapsed(hudCollapsed);

    minimizeBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        hudCollapsed = !hudCollapsed;
        applyHudCollapsed(hudCollapsed);
        try { localStorage.setItem(AGENT_TASK_HUD_COLLAPSED_KEY, String(hudCollapsed)); } catch (_) { }
    });

    hud._setAgentTaskHudCollapsed = (collapsed) => {
        hudCollapsed = collapsed === true;
        applyHudCollapsed(hudCollapsed);
        try { localStorage.setItem(AGENT_TASK_HUD_COLLAPSED_KEY, String(hudCollapsed)); } catch (_) { }
    };

    // 空状态提示
    const emptyState = document.createElement('div');
    emptyState.id = 'agent-task-empty';

    // 空状态容器
    const emptyContent = document.createElement('div');
    emptyContent.textContent = window.t ? window.t('agent.taskHud.noTasks') : '暂无活动任务';
    Object.assign(emptyContent.style, {
        textAlign: 'center',
        color: 'var(--neko-popup-text-sub, #64748b)',
        padding: '20px',
        fontSize: '12px',
        transition: 'all 0.3s ease'
    });

    // 设置空状态容器样式
    Object.assign(emptyState.style, {
        position: 'relative',
        transition: 'all 0.3s ease'
    });

    emptyState.appendChild(emptyContent);
    taskList.appendChild(emptyState);

    hud.appendChild(taskList);

    document.body.appendChild(hud);

    // 添加拖拽功能
    this._setupDragging(hud);
    if (window.NekoPluginViews) window.NekoPluginViews.syncHud();

    return hud;
};

// 设置空状态折叠功能 (已移除, 之前的 empty-state triangle 不再使用)
window.AgentHUD._setupCollapseFunctionality = function (emptyState, collapseButton, emptyContent) {
    // Legacy function, kept for signature compatibility if referenced
};

// 显示任务 HUD
window.AgentHUD.showAgentTaskHUD = function (options = {}) {
    if (suppressAgentHudInChatMirror()) return;
    const ignoreVisibilityPreference = options.ignoreVisibilityPreference === true;
    console.log('[AgentHUD][TimeoutTrace] showAgentTaskHUD called. Current timeout ID:', this._hideTimeout);
    const taskHiddenByPreference = (!ignoreVisibilityPreference && !isAgentTaskHudVisiblePreferenceEnabled());
    const hasPluginContent = !!(window.NekoPluginViews && window.NekoPluginViews.hasContent());
    if (isAgentHudSuppressedByGoodbye() || isPetPowerSaveCropActive() || (taskHiddenByPreference && !hasPluginContent)) {
        this.hideAgentTaskHUD();
        return;
    }
    
    // 清除任何正在进行的隐藏动画定时器，防止闪现后立刻消失
    if (this._hideTimeout) {
        console.log('[AgentHUD][TimeoutTrace] Clearing timeout ID:', this._hideTimeout);
        clearTimeout(this._hideTimeout);
        this._hideTimeout = null;
    }

    let hud = document.getElementById('agent-task-hud');
    if (!hud) {
        hud = this.createAgentTaskHUD();
    }
    hud.style.display = 'flex';
    hud.style.opacity = '1';
    const standaloneAgentHud = isStandaloneAgentHudPage();
    const savedPos = standaloneAgentHud ? null : localStorage.getItem('agent-task-hud-position');
    if (standaloneAgentHud) {
        hud.style.left = STANDALONE_HUD_POSITION.left;
        hud.style.top = STANDALONE_HUD_POSITION.top;
        hud.style.right = STANDALONE_HUD_POSITION.right;
        hud.style.transform = STANDALONE_HUD_POSITION.transform;
    } else if (savedPos) {
        try {
            const parsed = JSON.parse(savedPos);
            if (parsed.top) hud.style.top = parsed.top;
            if (parsed.left) hud.style.left = parsed.left;
            if (parsed.right) hud.style.right = parsed.right;
            if (parsed.transform) hud.style.transform = parsed.transform;
        } catch (e) {
            hud.style.transform = 'translateY(-50%) translateX(0)';
        }
        clampAgentHudElementToViewport(hud, { persist: true });
    } else {
        hud.style.transform = 'translateY(-50%) translateX(0)';
    }
};

// 隐藏任务 HUD
window.AgentHUD.expandAgentTaskHUD = function () {
    if (suppressAgentHudInChatMirror()) return false;
    const hud = document.getElementById('agent-task-hud');
    if (!hud) return false;
    if (typeof hud._setAgentTaskHudCollapsed === 'function') {
        hud._setAgentTaskHudCollapsed(false);
        return true;
    }
    try { localStorage.setItem(AGENT_TASK_HUD_COLLAPSED_KEY, 'false'); } catch (_) {}
    return false;
};

window.AgentHUD.hideAgentTaskHUD = function () {
    const hud = document.getElementById('agent-task-hud');
    if (!hud) {
        // HUD 不存在时无需创建再隐藏，直接返回
        return;
    }

    // The tooltip lives on document.body, so hide it explicitly when the HUD fades.
    if (window.NekoTooltip && typeof window.NekoTooltip.hide === 'function') {
        window.NekoTooltip.hide();
    }

    // 已经处于隐藏状态时跳过重复操作
    if (hud.style.display === 'none') {
        return;
    }

    console.log('[AgentHUD] hideAgentTaskHUD: starting fade out');
    hud.style.opacity = '0';
    const standaloneAgentHud = isStandaloneAgentHudPage();
    const savedPos = standaloneAgentHud ? null : localStorage.getItem('agent-task-hud-position');
    if (standaloneAgentHud) {
        hud.style.left = STANDALONE_HUD_POSITION.left;
        hud.style.top = STANDALONE_HUD_POSITION.top;
        hud.style.right = STANDALONE_HUD_POSITION.right;
        hud.style.transform = STANDALONE_HUD_POSITION.transform;
    } else if (!savedPos) {
        hud.style.transform = 'translateY(-50%) translateX(20px)';
    }

    // 如果之前有正在等待的隐藏定时器，先清理掉
    if (this._hideTimeout) {
        clearTimeout(this._hideTimeout);
    }

    this._hideTimeout = setTimeout(() => {
        hud.style.display = 'none';
        this._hideTimeout = null;
    }, 300);
};

// 省算力裁剪开始就藏起悬浮窗；结束了按平时的规则重新判断要不要显示（任务、开关、插件内容）。
// 壳每次应用裁剪状态（进入、更新、退出）都派发这个事件，这里只在「裁不裁」变了时动。
window.AgentHUD._petPowerSaveCropWasActive = isPetPowerSaveCropActive();
window.AgentHUD.onPetPowerSaveCropStateApplied = function () {
    const active = isPetPowerSaveCropActive();
    if (active === this._petPowerSaveCropWasActive) return;
    this._petPowerSaveCropWasActive = active;
    if (active) {
        this.hideAgentTaskHUD();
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

    const taskList = document.getElementById('agent-task-list');
    const emptyState = document.getElementById('agent-task-empty');
    const runningCount = document.getElementById('hud-running-count');
    const queuedCount = document.getElementById('hud-queued-count');
    const cancelBtn = document.getElementById('agent-task-hud-cancel');

    if (!taskList) {
        // HUD not yet created — create it now so incoming tasks can render
        if (typeof window.AgentHUD.createAgentTaskHUD === 'function') {
            window.AgentHUD.createAgentTaskHUD();
        }
        const retryList = document.getElementById('agent-task-list');
        if (!retryList) return;
        // Re-call with the now-created HUD
        return this._doUpdateAgentTaskHUD();
    }

    // 更新统计数据
    if (runningCount) runningCount.textContent = tasksData.running_count || 0;
    if (queuedCount) queuedCount.textContent = tasksData.queued_count || 0;

    // Show running/queued tasks + recently completed/cancelled tasks (linger 25s) + sticky terminal tasks
    if (!this._taskFirstSeen) this._taskFirstSeen = {};
    if (!this._taskStatusById) this._taskStatusById = {};
    if (!this._taskTerminalAt) this._taskTerminalAt = {};
    const now = Date.now();
    const MIN_DISPLAY_MS = 25000; // non-sticky terminal tasks linger for 25 seconds

    // Track first-seen and terminal-at timestamps
    (tasksData.tasks || []).forEach(t => {
        if (!t.id) return;
        if (!this._taskFirstSeen[t.id]) this._taskFirstSeen[t.id] = now;
        this._taskStatusById[t.id] = t.status;
        // Record when a task first transitions to terminal status
        const isTerminal = t.status === 'completed' || t.status === 'failed' || t.status === 'cancelled' || t.status === 'blocked';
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

    // Schedule a deferred re-render to clean up non-sticky lingering cards after they expire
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
        if (hud && (hud.style.display === 'none' || hud.style.opacity === '0')) {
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

    if (cancelBtn) {
        const hasCancelable = activeTasks.some(t => t.status === 'running' || t.status === 'queued' || t.status === 'waiting_user');
        cancelBtn.style.display = hasCancelable ? 'flex' : 'none';
    }

    // 显示/隐藏空状态（保留折叠状态）
    if (emptyState) {
        if (activeTasks.length === 0) {
            // 没有任务时显示空状态
            emptyState.style.display = 'block';
            emptyState.style.visibility = 'visible';
        } else {
            // 有任务时隐藏空状态，但保留折叠状态
            emptyState.style.display = 'none';
            emptyState.style.visibility = 'hidden';
        }
    }

    // 排序：前台任务（使魔在办的 task_agent / computer_use）优先，插件任务沉底
    const _taskSortPriority = (t) => {
        if (t.type === 'task_agent' || t.type === 'computer_use' || t.type === 'browser_use') return 0;
        // user_plugin / plugin_direct / task（刚登记、还没决定谁来办）→ 沉底
        return 2;
    };
    activeTasks.sort((a, b) => _taskSortPriority(a) - _taskSortPriority(b));

    // --- Differential DOM update: avoid full rebuild to prevent backdrop-filter recomposite flicker ---
    const activeIds = new Set(activeTasks.map(t => t.id));
    const existingCards = taskList.querySelectorAll('.task-card');
    const existingById = new Map();
    existingCards.forEach(card => {
        const tid = card.dataset.taskId;
        if (tid && activeIds.has(tid)) {
            existingById.set(tid, card);
        } else {
            const descRow = card.querySelector('.task-card-desc');
            if (descRow && window.NekoTooltip && typeof window.NekoTooltip.destroyFor === 'function') {
                window.NekoTooltip.destroyFor(descRow);
            }
            card.remove(); // remove cards no longer active
        }
    });

    // Build the desired card order, reusing/updating existing cards
    const desired = [];
    activeTasks.forEach(task => {
        const existing = existingById.get(task.id);
        desired.push(existing ? (this._updateTaskCard(existing, task) || existing) : this._createTaskCard(task));
        // 它派出去的使魔在等你回话：挂在卡片下方，跟着卡片走。
        const below = this._syncSubAsks(task);
        if (below) desired.push(below);
    });
    // 卡片不在了的那一块也拿掉；它下面上一次展开的是哪只、各只上一次问的是哪条，也不用再记着了。
    if (this._subAskBlocks) this._subAskBlocks.forEach((block, taskId) => {
        if (desired.indexOf(block) !== -1) return;
        block.remove();
        this._subAskBlocks.delete(taskId);
    });
    [this._subAskOpen, this._subAskedBy].forEach(kept => {
        if (kept) Object.keys(kept).forEach(taskId => { if (!activeIds.has(taskId)) delete kept[taskId]; });
    });

    // 只挪位置不对的卡片：已经站在该站的位置上的不动。把卡片挪走再插回会让卡片里正在打字的输入框
    // 丢掉焦点（输入法也会被打断），哪怕只是别的任务新来了一张卡。空状态留在最前面。
    let next = emptyState && emptyState.parentNode === taskList ? emptyState.nextSibling : taskList.firstChild;
    desired.forEach(card => {
        if (card === next) {
            next = next.nextSibling;
        } else {
            taskList.insertBefore(card, next);
        }
    });
    if (window.NekoPluginViews) window.NekoPluginViews.syncHud();
};

// 等用户回话的任务：卡片里直接显示它问的话，带按钮和小输入框（static/app/app-nekopower-ask.js）。
// 同一个问题不重画（输入框里打到一半的字不能丢）；换了问题才换，按钮先停一小会儿，免得点到新问题上。
window.AgentHUD._syncTaskAsk = function (card, task) {
    if (!card) return;
    const asks = window.NekoPowerAsk;
    const question = task.status === 'waiting_user' && task.question && typeof task.question === 'object' && asks ? task.question : null;
    const shown = card.querySelector('.task-ask');
    this._syncTaskAskNotice(card, task.id);
    if (!question) {
        if (shown) shown.remove();
        return;
    }
    const questionId = String(question.id || '');
    if (shown && shown.dataset.questionId === questionId) return;
    if (shown) shown.remove();
    // 这件任务上一次问的是哪条：中间画过一帧「运行中」、卡片上已经没有问话了，换成下一条时照样先停一下。
    if (!this._askedByTask) this._askedByTask = {};
    const last = this._askedByTask[task.id];
    this._askedByTask[task.id] = questionId;
    const detailRef = this._resolveCommissionRef(task);
    card.appendChild(asks.render({
        taskId: task.id,
        question: question,
        detailRef: detailRef,
        hideDetail: !detailRef,
        // 插件直接办的事没有使魔能收「补一句」。
        noNote: task.type === 'user_plugin',
        settle: Boolean(shown) || (last !== undefined && last !== questionId),
        onNoteLost: (said) => this._noteLost(task.id, said)
    }));
};

// 「补的那句没送到」：写在这件任务的卡片上，留一会儿就撤；这件任务下一次更新时卡片照着画。
window.AgentHUD._noteLost = function (taskId, said) {
    if (!this._askNotices) this._askNotices = {};
    this._askNotices[taskId] = said;
    setTimeout(() => {
        if (this._askNotices[taskId] !== said) return;
        delete this._askNotices[taskId];
        const here = document.querySelector('.task-card[data-task-id="' + String(taskId).replace(/"/g, '') + '"] .task-ask-notice');
        if (here) here.remove();
    }, 15000);
    // 只画这句提示，不碰卡片上现在挂着的问话：这件任务可能已经问了下一条，里面还有打到一半的字。
    const live = document.querySelector('.task-card[data-task-id="' + String(taskId).replace(/"/g, '') + '"]');
    if (live) this._syncTaskAskNotice(live, taskId);
};

// 使魔自己派出去的使魔（子使魔、孙使魔）在等你回话：HUD 不单列它们，它们问的话（`sub_questions`，先问的在前）
// 用一条连线挂在外层任务卡下方，不画进卡片里。每只一行，写明是谁在问；先问的那只展开作答框，其余收成一行，
// 点哪行开哪行。作答框就是任务卡里那个（NekoPowerAsk.render），回答打到那只使魔自己的编号上。
// 收起的只是藏起来：里面打到一半的字还在。
const AGENT_HUD_SUB_ASK_LINE = '1.5px solid var(--neko-popup-accent, #2a7bc4)';
window.AgentHUD._syncSubAsks = function (task) {
    if (!this._subAskBlocks) this._subAskBlocks = new Map();
    if (!this._subAskOpen) this._subAskOpen = {};
    if (!this._subAskedBy) this._subAskedBy = {};
    // 外层任务已经结束（它派出去的那几只正被一并停下）：不再挂出能作答的问话。
    const underWay = task.status === 'running' || task.status === 'queued' || task.status === 'waiting_user';
    const list = (underWay && window.NekoPowerAsk && Array.isArray(task.sub_questions) ? task.sub_questions : []).filter(item =>
        item && typeof item === 'object' && item.id && item.question && typeof item.question === 'object');
    let block = this._subAskBlocks.get(task.id);
    if (!list.length) {
        if (block) block.remove();
        this._subAskBlocks.delete(task.id);
        // 上一次展开的是哪只留着：答完、空了一下、下一只才冒出来时，它照样是顶上来的那只，按钮先停一下。
        return null;
    }
    if (!block) {
        block = document.createElement('div');
        block.className = 'task-sub-asks';
        block.dataset.taskId = task.id;
        Object.assign(block.style, { display: 'flex', flexDirection: 'column', gap: '6px', margin: '-2px 0 0 20px' });
        // 在这里按下去，既不拖动 HUD，也不算点了卡片。
        ['mousedown', 'touchstart', 'pointerdown', 'click'].forEach(name => block.addEventListener(name, event => event.stopPropagation()));
        this._subAskBlocks.set(task.id, block);
    }
    block._task = task;
    const ids = list.map(item => String(item.id));
    const before = this._subAskOpen[task.id];
    // 展开哪只：你点开的那只；它不问了（或者还没点过），就是先问的那只。
    const open = before && ids.indexOf(before) !== -1 ? before : ids[0];
    // 展开的那只答完走了、下一只顶了上来：按钮先停一下，免得接着点到新问题上。
    const switched = Boolean(before) && before !== open;
    this._subAskOpen[task.id] = open;
    const rows = new Map();
    Array.from(block.children).forEach(row => {
        if (ids.indexOf(row.dataset.subId) === -1) row.remove();
        else rows.set(row.dataset.subId, row);
    });
    // 只挪站错位置的行（跟任务卡一样：挪走再插回，行里正在打字的输入框会丢焦点）。
    let next = block.firstChild;
    list.forEach((item, index) => {
        const id = String(item.id);
        const row = rows.get(id) || this._createSubAskRow(task.id, id);
        this._fillSubAskRow(row, task, item, id === open, switched && id === open, index === list.length - 1);
        if (row === next) next = next.nextSibling;
        else block.insertBefore(row, next);
    });
    return block;
};

window.AgentHUD._createSubAskRow = function (taskId, subId) {
    const row = document.createElement('div');
    row.className = 'task-sub-ask';
    row.dataset.subId = subId;
    Object.assign(row.style, {
        position: 'relative', borderRadius: '6px', padding: '4px 8px 6px', fontSize: '12px',
        border: '1px solid var(--neko-popup-accent-border, rgba(42, 123, 196, 0.25))',
        background: 'var(--neko-popup-bg, rgba(255, 255, 255, 0.6))'
    });
    // 连线：从上面（外层卡片，或上一行）下来，拐进这一行的标题；下面还有行时竖线接着往下走。
    const link = document.createElement('span');
    link.className = 'task-sub-ask-link';
    link.setAttribute('aria-hidden', 'true');
    Object.assign(link.style, {
        position: 'absolute', left: '-13px', top: '-7px', width: '11px', height: '19px', opacity: '0.6',
        borderLeft: AGENT_HUD_SUB_ASK_LINE, borderBottom: AGENT_HUD_SUB_ASK_LINE, borderBottomLeftRadius: '5px', pointerEvents: 'none'
    });
    const trunk = document.createElement('span');
    trunk.className = 'task-sub-ask-trunk';
    trunk.setAttribute('aria-hidden', 'true');
    // 停在这一行的下沿，下一行的拐角线从那里接着画：两段叠在一起，半透明会叠出深色的一截。
    Object.assign(trunk.style, { position: 'absolute', left: '-13px', top: '12px', bottom: '-1px', opacity: '0.6', borderLeft: AGENT_HUD_SUB_ASK_LINE, pointerEvents: 'none' });
    const head = document.createElement('button');
    head.type = 'button';
    head.className = 'task-sub-ask-head';
    Object.assign(head.style, {
        display: 'flex', alignItems: 'center', gap: '6px', width: '100%', minWidth: '0', padding: '0', margin: '0',
        border: 'none', background: 'transparent', font: 'inherit', color: 'inherit', textAlign: 'left'
    });
    const who = document.createElement('span');
    who.className = 'task-sub-ask-who';
    Object.assign(who.style, {
        flex: '1', minWidth: '0', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
        fontSize: '11px', color: 'var(--neko-popup-text-sub, #666)'
    });
    const badge = document.createElement('span');
    badge.className = 'task-sub-ask-badge';
    Object.assign(badge.style, {
        flexShrink: '0', fontSize: '10px', padding: '0 6px', borderRadius: '10px',
        color: 'var(--neko-popup-accent, #2a7bc4)', background: 'var(--neko-popup-accent-bg, rgba(42, 123, 196, 0.12))'
    });
    const mark = document.createElement('span');
    mark.className = 'task-sub-ask-mark';
    mark.setAttribute('aria-hidden', 'true');
    Object.assign(mark.style, { flexShrink: '0', width: '10px', fontSize: '10px', color: 'var(--neko-popup-text-sub, #888)' });
    head.appendChild(who);
    head.appendChild(badge);
    head.appendChild(mark);
    head.addEventListener('click', () => {
        if (this._subAskOpen[taskId] === subId) return;
        this._subAskOpen[taskId] = subId;
        const block = this._subAskBlocks.get(taskId);
        if (block && block._task) this._syncSubAsks(block._task);
    });
    row.appendChild(link);
    row.appendChild(trunk);
    row.appendChild(head);
    return row;
};

window.AgentHUD._fillSubAskRow = function (row, task, item, open, switched, last) {
    const question = item.question;
    const questionId = String(question.id || '');
    const title = typeof item.title === 'string' ? item.title.trim() : '';
    const name = typeof item.name === 'string' ? item.name.trim() : '';
    // 谁在问：它在办的事（派它的使魔交代的那句），和派它的使魔怎么叫它。
    const label = [title, name !== title ? name : ''].filter(Boolean).join(' · ')
        || (window.t ? window.t('agent.taskHud.typeTaskAgent') : '使魔');
    const who = row.querySelector('.task-sub-ask-who');
    if (who.textContent !== label) {
        who.textContent = label;
        who.title = label;
    }
    const waits = window.t ? window.t('agent.taskHud.statusWaitingUser') : '等你回话';
    const badge = row.querySelector('.task-sub-ask-badge');
    if (badge.textContent !== waits) badge.textContent = waits;
    row.querySelector('.task-sub-ask-mark').textContent = open ? '▾' : '▸';
    const head = row.querySelector('.task-sub-ask-head');
    head.setAttribute('aria-expanded', open ? 'true' : 'false');
    head.style.cursor = open ? 'default' : 'pointer';
    row.querySelector('.task-sub-ask-trunk').style.display = last ? 'none' : '';
    row.dataset.open = open ? 'true' : 'false';

    let box = row.querySelector('.task-ask');
    if (box && box.dataset.questionId !== questionId) {
        box.remove();
        box = null;
    }
    // 这只上一次问的是哪条：问完接着干、又问了下一条，这一行重新冒出来时照样先停一下。按外层任务记，卡片不在了就清。
    const askedUnder = this._subAskedBy[task.id] || (this._subAskedBy[task.id] = {});
    const lastAsked = askedUnder[item.id];
    askedUnder[item.id] = questionId;
    if (!box) {
        if (!open) return;
        // 子使魔深链必须绑定子委托 item.id（优先读 item.commission_ref，绝不绑外层 task.id）。
        const subDetailRef = normalizePowerDetailRef(item.commission_ref) || {
            page: 'commission',
            commission: String(item.id),
            tab: (question && (question.plan_approval === true || Boolean(question.plan_text))) ? 'plan' : 'overview'
        };
        row.appendChild(window.NekoPowerAsk.render({
            taskId: item.id,
            question: question,
            detailRef: subDetailRef,
            settle: switched || (lastAsked !== undefined && lastAsked !== questionId),
            // 没送到的那句写在外层任务的卡片上：这一行在它接着干的那一刻就撤掉了。
            onNoteLost: (said) => this._noteLost(task.id, said)
        }));
        return;
    }
    const shown = box.style.display !== 'none';
    box.style.display = open ? '' : 'none';
    // 收起时就画好了的，里面可能有打到一半的字，不重画：让它自己的按钮停一下（键盘、回车也发不出去）。
    if (open && !shown && switched) box.settle();
};

// 「补的那句没送到」写在任务卡上、问话外面：问话在任务接着干的那一刻就撤掉了，可能比这句话还早。
window.AgentHUD._syncTaskAskNotice = function (card, taskId) {
    if (!this._askNotices) this._askNotices = {};
    const noticed = this._askNotices[taskId];
    let notice = card.querySelector('.task-ask-notice');
    if (noticed && !notice) {
        notice = document.createElement('div');
        notice.className = 'task-ask-notice';
        notice.setAttribute('role', 'status');
        Object.assign(notice.style, { marginTop: '4px', fontSize: '11px', lineHeight: '1.4', color: 'var(--neko-popup-error, #dc2626)' });
        card.appendChild(notice);
    }
    if (notice && !noticed) notice.remove();
    else if (notice && notice.textContent !== noticed) notice.textContent = noticed;
};

// 差异更新已有任务卡片（避免全量 DOM 重建触发 backdrop-filter 重合成导致模型闪烁）
// 办这件事的使魔（task.familiar：后端从台账里数出来的职能、名片标题、等级，和办完这件事时
// 是不是升了级）。没有它的任务（插件、还没分到使魔的委托）照旧只写「使魔」，不显示等级。
window.AgentHUD._familiarName = function (task) {
    const base = window.t ? window.t('agent.taskHud.typeTaskAgent') : '使魔';
    const familiar = task && task.familiar;
    if (!familiar || typeof familiar !== 'object') return base;
    let role = '';
    const preset = String(familiar.preset || '');
    if (window.t && /^[a-z_]+$/.test(preset)) {
        const key = 'agent.taskHud.roles.' + preset;
        const said = window.t(key);
        if (said && said !== key) role = said;
    }
    role = role || base;
    const title = String(familiar.title || '').trim();
    return title ? role + ' "' + title + '"' : role;
};

// 等级标签上的字：平时是「Lv.5」（它现在的等级）；办完这件事升了级的那张卡写「升级 Lv.6」，
// 写的是这件事让它升到的那一级（familiar.reached），不是它后来又升到的等级。没有等级时为空。
window.AgentHUD._familiarLevelText = function (task) {
    const familiar = task && task.familiar;
    const level = familiar && typeof familiar === 'object' ? Number(familiar.level) : NaN;
    if (!Number.isInteger(level) || level < 1) return '';
    if (familiar.leveled && task.status === 'completed') {
        const up = window.t ? window.t('agent.taskHud.levelUp') : '';
        const reached = Number(familiar.reached);
        return (up && up !== 'agent.taskHud.levelUp' ? up : '升级') + ' Lv.' + (Number.isInteger(reached) && reached >= 1 ? reached : level);
    }
    return 'Lv.' + level;
};

window.AgentHUD._syncTaskFamiliar = function (headerLeft, task) {
    if (!headerLeft || !task || (task.type || task.source) !== 'task_agent') return;
    const nameSpan = headerLeft.querySelector('.task-type-name');
    const name = this._familiarName(task);
    if (nameSpan && nameSpan.textContent !== name) {
        nameSpan.textContent = name;
        if (nameSpan.parentNode) nameSpan.parentNode.title = name;
    }
    const text = this._familiarLevelText(task);
    let chip = headerLeft.querySelector('.task-familiar-level');
    if (!text) {
        if (chip) chip.remove();
        return;
    }
    if (!chip) {
        chip = document.createElement('span');
        chip.className = 'task-familiar-level';
        Object.assign(chip.style, {
            fontSize: '11px',
            fontWeight: '600',
            padding: '1px 6px',
            borderRadius: '10px',
            whiteSpace: 'nowrap',
            flexShrink: '0'
        });
        // 放在名字后面、状态徽标前面。
        const badge = headerLeft.querySelector('.task-status-badge');
        headerLeft.insertBefore(chip, badge || null);
    }
    const leveled = text.indexOf('Lv.') > 0;
    if (chip.textContent !== text) chip.textContent = text;
    chip.style.color = leveled ? 'var(--neko-popup-success, #16a34a)' : 'var(--neko-popup-text-sub, #666)';
    chip.style.background = leveled
        ? 'var(--neko-popup-success-bg, rgba(22, 163, 74, 0.1))'
        : 'var(--neko-hud-subtle-bg, rgba(0, 0, 0, 0.06))';
};

window.AgentHUD._syncTaskActions = function (card, task, isTerminal) {
    if (!card) return;
    const detailRef = this._resolveCommissionRef(task);
    card._detailRef = detailRef;
    const detailBtn = card.querySelector('.task-card-detail');
    if (detailBtn) {
        const showDetail = Boolean(detailRef);
        detailBtn.style.display = showDetail ? 'inline-flex' : 'none';
        const shortLabel = (window.t && window.t('agent.taskHud.openDetailShort') !== 'agent.taskHud.openDetailShort')
            ? window.t('agent.taskHud.openDetailShort')
            : '详文';
        const textWithArrow = shortLabel + ' ↗';
        if (detailBtn.textContent !== textWithArrow) detailBtn.textContent = textWithArrow;
        detailBtn.title = shortLabel;
        detailBtn.setAttribute('aria-label', shortLabel);
    }
    const cardCancelBtn = card.querySelector('.task-card-cancel');
    if (cardCancelBtn) {
        const cancelDisplay = isTerminal ? 'none' : 'flex';
        if (cardCancelBtn.style.display !== cancelDisplay) cardCancelBtn.style.display = cancelDisplay;
    }
    const dismissBtn = card.querySelector('.task-card-dismiss');
    if (dismissBtn) {
        const dismissDisplay = isTerminal ? 'flex' : 'none';
        if (dismissBtn.style.display !== dismissDisplay) dismissBtn.style.display = dismissDisplay;
        const dismissLabel = (window.t && window.t('agent.taskHud.dismissTask') !== 'agent.taskHud.dismissTask')
            ? window.t('agent.taskHud.dismissTask')
            : '关闭卡片';
        dismissBtn.title = dismissLabel;
        dismissBtn.setAttribute('aria-label', dismissLabel);
    }
};

window.AgentHUD._updateTaskCard = function (card, task) {
    const isRunning = task.status === 'running';
    // waiting_user：等用户回话，仍在办；blocked：卡住了，已结束。
    const isWaitingUser = task.status === 'waiting_user';
    const isCompleted = task.status === 'completed';
    const isFailed = task.status === 'failed';
    const isBlocked = task.status === 'blocked';
    const isCancelled = task.status === 'cancelled';
    const isTerminal = isCompleted || isFailed || isBlocked || isCancelled;

    // Update start_time data attribute
    if (task.start_time) card.dataset.startTime = task.start_time;

    // Compute status visuals
    let statusColor, statusText, cardBg, cardBorder;
    if (isCompleted) {
        statusColor = 'var(--neko-popup-success, #16a34a)';
        statusText = window.t ? window.t('agent.taskHud.statusCompleted') : '已完成';
        cardBg = 'var(--neko-popup-success-bg, rgba(22, 163, 74, 0.06))';
        cardBorder = 'var(--neko-popup-success-border, rgba(22, 163, 74, 0.2))';
    } else if (isFailed || isBlocked) {
        statusColor = 'var(--neko-popup-error, #dc2626)';
        statusText = isBlocked
            ? (window.t ? window.t('agent.taskHud.statusBlocked') : '卡住了')
            : (window.t ? window.t('agent.taskHud.statusFailed') : '失败');
        cardBg = 'var(--neko-popup-error-bg, rgba(220, 38, 38, 0.06))';
        cardBorder = 'var(--neko-popup-error-border, rgba(220, 38, 38, 0.2))';
    } else if (isCancelled) {
        statusColor = 'var(--neko-popup-text-sub, #666)';
        statusText = window.t ? window.t('agent.taskHud.statusCancelled') : '已取消';
        cardBg = 'var(--neko-popup-bg, rgba(249, 249, 249, 0.6))';
        cardBorder = 'var(--neko-popup-border-color, rgba(0, 0, 0, 0.06))';
    } else if (isRunning || isWaitingUser) {
        statusColor = 'var(--neko-popup-accent, #2a7bc4)';
        statusText = isWaitingUser
            ? (window.t ? window.t('agent.taskHud.statusWaitingUser') : '等你回话')
            : (window.t ? window.t('agent.taskHud.statusRunning') : '运行中');
        cardBg = 'var(--neko-popup-accent-bg, rgba(42, 123, 196, 0.08))';
        cardBorder = 'var(--neko-popup-accent-border, rgba(42, 123, 196, 0.25))';
    } else {
        statusColor = 'var(--neko-popup-text-sub, #666)';
        statusText = window.t ? window.t('agent.taskHud.statusQueued') : '队列中';
        cardBg = 'var(--neko-popup-bg, rgba(249, 249, 249, 0.6))';
        cardBorder = 'var(--neko-popup-border-color, rgba(0, 0, 0, 0.06))';
    }

    // Use semantic state key to avoid comparing CSS var() strings against resolved style values
    const stateKey = isCancelled ? 'cancelled' : isCompleted ? 'completed' : isBlocked ? 'blocked' : isFailed ? 'failed' : isWaitingUser ? 'waiting_user' : isRunning ? 'running' : 'queued';
    if (card.dataset.cardState !== stateKey) {
        card.dataset.cardState = stateKey;
        card.style.background = cardBg;
        card.style.border = `1px solid ${cardBorder}`;
        card.style.opacity = isTerminal ? (this.isStickyTerminalTask(task) ? '0.96' : '0.85') : '1';
    }

    // Update status badge text & color (keyed by same state)
    const badge = card.querySelector('.task-status-badge');
    if (badge && badge.dataset.statusState !== stateKey) {
        badge.dataset.statusState = stateKey;
        badge.textContent = statusText;
        badge.style.color = statusColor;
        const badgeBg = isCompleted ? 'var(--neko-popup-success-bg, rgba(22, 163, 74, 0.1))' : (isFailed || isBlocked) ? 'var(--neko-popup-error-bg, rgba(220, 38, 38, 0.1))' : (isRunning || isWaitingUser) ? 'var(--neko-popup-accent-bg, rgba(42, 123, 196, 0.12))' : 'var(--neko-popup-bg, rgba(0, 0, 0, 0.05))';
        badge.style.background = badgeBg;
    }

    // Update header marginBottom (running tasks have extra space for progress row)
    const headerDiv = card.firstElementChild;
    if (headerDiv) {
        const expectedMB = isRunning ? '6px' : '0';
        if (headerDiv.style.marginBottom !== expectedMB) headerDiv.style.marginBottom = expectedMB;
    }

    this._syncTaskActions(card, task, isTerminal);

    this._syncTaskDescriptionRow(card, task, isRunning);
    this._syncTaskMilestoneRow(card, task);
    this._syncTaskAsk(card, task);
    this._syncTaskFamiliar(card.querySelector('.task-card-header-left'), task);

    // Handle progress row: add if now running but missing, remove if no longer running
    const progressRow = card.querySelector('.task-progress-row');
    if (isRunning && !progressRow) {
        // Status just changed to running — rebuild the card cleanly
        const newCard = this._createTaskCard(task);
        const parent = card.parentNode;
        const oldDescRow = card.querySelector('.task-card-desc');
        if (oldDescRow && window.NekoTooltip && typeof window.NekoTooltip.destroyFor === 'function') {
            window.NekoTooltip.destroyFor(oldDescRow);
        }
        if (parent) parent.replaceChild(newCard, card);
        return newCard;
    } else if (!isRunning && progressRow) {
        // No longer running — remove progress row
        progressRow.remove();
    }

    // Update running timer inline so it stays current between setInterval ticks
    if (isRunning && task.start_time) {
        const timeEl = card.querySelector('[id^="task-time-"]');
        if (timeEl) {
            const startTime = new Date(task.start_time);
            const elapsed = Math.floor((Date.now() - startTime.getTime()) / 1000);
            const minutes = Math.floor(elapsed / 60);
            const seconds = elapsed % 60;
            timeEl.textContent = `\u23f1\ufe0f ${minutes}:${seconds.toString().padStart(2, '0')}`;
        }
    }

    // Update progress bar and step counter for running tasks
    if (isRunning && progressRow) {
        const fill = progressRow.querySelector('.task-progress-fill');
        if (fill) {
            const hasDeterminateProgress = typeof task.progress === 'number' && task.progress >= 0;
            if (hasDeterminateProgress) {
                const pct = Math.min(100, Math.max(0, Math.round(task.progress * 100)));
                const newWidth = pct + '%';
                if (fill.style.width !== newWidth) fill.style.width = newWidth;
                // Switch from indeterminate animation to determinate if needed
                if (fill.style.animation) {
                    fill.style.animation = '';
                    fill.style.transition = 'width 0.3s ease';
                }
            } else {
                // Revert to indeterminate state
                if (!fill.style.animation || fill.style.width !== '30%') {
                    fill.style.width = '30%';
                    fill.style.transition = '';
                    fill.style.animation = 'taskProgress 1.5s ease-in-out infinite';
                }
            }
        }
        const stepEl = progressRow.querySelector('.task-progress-step');
        if (typeof task.step === 'number' && typeof task.step_total === 'number' && task.step_total > 0) {
            const stepText = `${task.step}/${task.step_total}`;
            if (stepEl) {
                if (stepEl.textContent !== stepText) stepEl.textContent = stepText;
            } else {
                // Step counter appeared after card was created — append it
                const newStep = document.createElement('span');
                newStep.className = 'task-progress-step';
                newStep.textContent = stepText;
                Object.assign(newStep.style, {
                    color: 'var(--neko-popup-text-sub, #999)',
                    fontSize: '10px',
                    flexShrink: '0'
                });
                progressRow.appendChild(newStep);
            }
        } else if (stepEl) {
            // Step info no longer available — remove stale element
            stepEl.remove();
        }
    }
};

// 创建单个任务卡片
window.AgentHUD._createTaskCard = function (task) {
    const card = document.createElement('div');
    card.className = 'task-card';
    card.dataset.taskId = task.id;
    if (task.start_time) {
        card.dataset.startTime = task.start_time;
    }

    const isRunning = task.status === 'running';
    // waiting_user：等用户回话，仍在办；blocked：卡住了，已结束。
    const isWaitingUser = task.status === 'waiting_user';
    const isCompleted = task.status === 'completed';
    const isFailed = task.status === 'failed';
    const isBlocked = task.status === 'blocked';
    const isCancelled = task.status === 'cancelled';
    const isTerminal = isCompleted || isFailed || isBlocked || isCancelled;

    let statusColor, statusText, cardBg, cardBorder;
    if (isCompleted) {
        statusColor = 'var(--neko-popup-success, #16a34a)';
        statusText = window.t ? window.t('agent.taskHud.statusCompleted') : '已完成';
        cardBg = 'var(--neko-popup-success-bg, rgba(22, 163, 74, 0.06))';
        cardBorder = 'var(--neko-popup-success-border, rgba(22, 163, 74, 0.2))';
    } else if (isFailed || isBlocked) {
        statusColor = 'var(--neko-popup-error, #dc2626)';
        statusText = isBlocked
            ? (window.t ? window.t('agent.taskHud.statusBlocked') : '卡住了')
            : (window.t ? window.t('agent.taskHud.statusFailed') : '失败');
        cardBg = 'var(--neko-popup-error-bg, rgba(220, 38, 38, 0.06))';
        cardBorder = 'var(--neko-popup-error-border, rgba(220, 38, 38, 0.2))';
    } else if (isCancelled) {
        statusColor = 'var(--neko-popup-text-sub, #666)';
        statusText = window.t ? window.t('agent.taskHud.statusCancelled') : '已取消';
        cardBg = 'var(--neko-popup-bg, rgba(249, 249, 249, 0.6))';
        cardBorder = 'var(--neko-popup-border-color, rgba(0, 0, 0, 0.06))';
    } else if (isRunning || isWaitingUser) {
        statusColor = 'var(--neko-popup-accent, #2a7bc4)';
        statusText = isWaitingUser
            ? (window.t ? window.t('agent.taskHud.statusWaitingUser') : '等你回话')
            : (window.t ? window.t('agent.taskHud.statusRunning') : '运行中');
        cardBg = 'var(--neko-popup-accent-bg, rgba(42, 123, 196, 0.08))';
        cardBorder = 'var(--neko-popup-accent-border, rgba(42, 123, 196, 0.25))';
    } else {
        statusColor = 'var(--neko-popup-text-sub, #666)';
        statusText = window.t ? window.t('agent.taskHud.statusQueued') : '队列中';
        cardBg = 'var(--neko-popup-bg, rgba(249, 249, 249, 0.6))';
        cardBorder = 'var(--neko-popup-border-color, rgba(0, 0, 0, 0.06))';
    }

    Object.assign(card.style, {
        background: cardBg,
        borderRadius: '8px',
        padding: '10px 12px',
        border: `1px solid ${cardBorder}`,
        transition: 'all 0.2s ease',
        opacity: isTerminal ? (this.isStickyTerminalTask(task) ? '0.96' : '0.85') : '1'
    });

    // === 第一行：图标 + 名称 + 状态徽章 + 取消按钮 ===
    const header = document.createElement('div');
    Object.assign(header.style, {
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        marginBottom: isRunning ? '6px' : '0'
    });

    // 任务类型图标和名称
    const rawTypeName = task.type || task.source || 'unknown';
    const params = task.params || {};

    // 根据类型确定图标
    let typeIcon;
    if (rawTypeName === 'user_plugin' || rawTypeName === 'plugin_direct') {
        typeIcon = '🧩';
    } else if (rawTypeName === 'task_agent') {
        typeIcon = '🐾';
    } else if (rawTypeName === 'computer_use') {
        typeIcon = '🖱️';
    } else if (rawTypeName === 'browser_use') {
        typeIcon = '🌐';
    } else {
        typeIcon = '⚙️';
    }

    // 根据类型确定名称
    let typeName = rawTypeName;
    if (rawTypeName === 'user_plugin' || rawTypeName === 'plugin_direct') {
        // 优先级：plugin_name > plugin_id > 翻译文本
        typeName = params.plugin_name || params.plugin_id || (window.t ? window.t('agent.taskHud.typeUserPlugin') : '用户插件');
    } else if (rawTypeName === 'task_agent') {
        // 后端的 task_agent 在界面上叫「使魔」；知道是哪一只时说它的职能和名片标题。
        typeName = this._familiarName(task);
    } else if (rawTypeName === 'task') {
        // 刚登记、还没决定谁来办的委托。
        typeName = window.t ? window.t('agent.taskHud.typeTask') : '委托';
    } else if (rawTypeName === 'computer_use') {
        typeName = window.t ? window.t('agent.taskHud.typeComputerUse') : '电脑控制';
    } else if (rawTypeName === 'browser_use') {
        typeName = window.t ? window.t('agent.taskHud.typeBrowserUse') : '浏览器控制';
    }

    const typeLabel = document.createElement('span');
    typeLabel.style.whiteSpace = 'nowrap';
    typeLabel.style.overflow = 'hidden';
    typeLabel.style.textOverflow = 'ellipsis';
    typeLabel.style.minWidth = '0';
    typeLabel.title = typeName;

    // 使用 textContent 防止 XSS（避免 plugin_name 中的 HTML 被解析）
    const iconSpan = document.createElement('span');
    iconSpan.textContent = typeIcon + ' ';
    const nameSpan = document.createElement('span');
    nameSpan.className = 'task-type-name';
    nameSpan.textContent = typeName;
    Object.assign(nameSpan.style, {
        color: 'var(--neko-popup-text-sub, #666)',
        fontSize: '12px',
        fontWeight: '500'
    });
    typeLabel.appendChild(iconSpan);
    typeLabel.appendChild(nameSpan);

    const statusBadge = document.createElement('span');
    statusBadge.className = 'task-status-badge';
    statusBadge.textContent = statusText;
    Object.assign(statusBadge.style, {
        color: statusColor,
        fontSize: '11px',
        fontWeight: '500',
        padding: '1px 8px',
        background: isCompleted ? 'var(--neko-popup-success-bg, rgba(22, 163, 74, 0.1))' : (isFailed || isBlocked) ? 'var(--neko-popup-error-bg, rgba(220, 38, 38, 0.1))' : (isRunning || isWaitingUser) ? 'var(--neko-popup-accent-bg, rgba(42, 123, 196, 0.12))' : 'var(--neko-popup-bg, rgba(0, 0, 0, 0.05))',
        borderRadius: '10px',
        flexShrink: '0'
    });

    const headerLeft = document.createElement('div');
    Object.assign(headerLeft.style, { display: 'flex', alignItems: 'center', gap: '6px', minWidth: '0', flex: '1', overflow: 'hidden' });
    headerLeft.className = 'task-card-header-left';
    headerLeft.appendChild(typeLabel);
    headerLeft.appendChild(statusBadge);
    this._syncTaskFamiliar(headerLeft, task);

    const actionsWrap = document.createElement('div');
    actionsWrap.className = 'task-card-actions';
    Object.assign(actionsWrap.style, {
        display: 'flex',
        alignItems: 'center',
        gap: '4px',
        flexShrink: '0',
        marginLeft: '6px'
    });

    const detailBtn = document.createElement('button');
    detailBtn.type = 'button';
    detailBtn.className = 'task-card-detail';
    Object.assign(detailBtn.style, {
        display: 'none',
        alignItems: 'center',
        justifyContent: 'center',
        height: '18px',
        padding: '0 6px',
        borderRadius: '4px',
        border: '1px solid var(--neko-popup-accent-border, rgba(42, 123, 196, 0.28))',
        background: 'var(--neko-popup-bg, rgba(255, 255, 255, 0.72))',
        color: 'var(--neko-popup-accent, #2a7bc4)',
        font: 'inherit',
        fontSize: '10px',
        lineHeight: '1',
        cursor: 'pointer',
        whiteSpace: 'nowrap',
        transition: 'all 0.15s ease'
    });
    detailBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        if (card._detailRef) {
            window.AgentHUD.openPowerWindow(card._detailRef);
        }
    });

    const taskCancelBtn = document.createElement('div');
    taskCancelBtn.className = 'task-card-cancel';
    taskCancelBtn.innerHTML = '✕';
    Object.assign(taskCancelBtn.style, {
        width: '18px',
        height: '18px',
        borderRadius: '4px',
        background: 'var(--neko-hud-subtle-bg, rgba(0, 0, 0, 0.06))',
        display: isTerminal ? 'none' : 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        fontSize: '10px',
        color: 'var(--neko-popup-text-sub, #999)',
        cursor: 'pointer',
        transition: 'all 0.15s ease',
        flexShrink: '0'
    });
    taskCancelBtn.title = window.t ? window.t('agent.taskHud.cancelTask') : '终止任务';
    taskCancelBtn.addEventListener('click', async (e) => {
        e.stopPropagation();
        taskCancelBtn.style.opacity = '0.4';
        taskCancelBtn.style.pointerEvents = 'none';
        try {
            const r = await _agentHudMutationFetch(`/api/agent/tasks/${encodeURIComponent(task.id)}/cancel`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' }
            });
            // 2xx → the backend handled the cancel (marking locally is an
            // idempotent fallback for when its event can't arrive);
            // 404 → the backend no longer tracks this task, the card is an
            // orphan (e.g. left behind by an earlier end_all) — clear it;
            // 504 → proxy timed out AFTER forwarding, the cancel did land.
            // Anything else (502 connect error, 501 remote block) means the
            // request never reached the tool server — keep the card and
            // re-enable the button for retry.
            if (r.ok || r.status === 404 || r.status === 504) {
                // "task is not active" (200 + success:false) means the task
                // hit a different terminal state right before the click —
                // mirror that status instead of faking "cancelled".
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
                    window.AgentHUD._markTasksCancelledLocally([task.id], realStatus || undefined);
                }
            } else {
                taskCancelBtn.style.opacity = '1';
                taskCancelBtn.style.pointerEvents = 'auto';
            }
        } catch (err) {
            console.error('[AgentHUD] Cancel task failed:', err);
            // Network-level failure: the request never reached the server.
            // Re-enable the button so the user can retry.
            taskCancelBtn.style.opacity = '1';
            taskCancelBtn.style.pointerEvents = 'auto';
        }
    });

    const dismissBtn = document.createElement('button');
    dismissBtn.type = 'button';
    dismissBtn.className = 'task-card-dismiss';
    dismissBtn.textContent = '×';
    Object.assign(dismissBtn.style, {
        width: '18px',
        height: '18px',
        padding: '0',
        border: 'none',
        borderRadius: '4px',
        background: 'var(--neko-hud-subtle-bg, rgba(0, 0, 0, 0.06))',
        display: isTerminal ? 'flex' : 'none',
        alignItems: 'center',
        justifyContent: 'center',
        fontSize: '12px',
        lineHeight: '1',
        color: 'var(--neko-popup-text-sub, #888)',
        cursor: 'pointer',
        transition: 'all 0.15s ease',
        flexShrink: '0'
    });
    dismissBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        window.AgentHUD.dismissTerminalTask(task.id);
    });

    actionsWrap.appendChild(detailBtn);
    actionsWrap.appendChild(taskCancelBtn);
    actionsWrap.appendChild(dismissBtn);

    header.appendChild(headerLeft);
    header.appendChild(actionsWrap);
    card.appendChild(header);

    this._syncTaskActions(card, task, isTerminal);
    this._syncTaskDescriptionRow(card, task, isRunning);
    this._syncTaskMilestoneRow(card, task);
    this._syncTaskAsk(card, task);

    // === 第二行：倒计时 + 进度条（仅运行中任务） ===
    if (isRunning) {
        const secondRow = document.createElement('div');
        secondRow.className = 'task-progress-row';
        Object.assign(secondRow.style, {
            display: 'flex',
            alignItems: 'center',
            gap: '8px'
        });

        // 倒计时
        if (task.start_time) {
            const timeSpan = document.createElement('span');
            const startTime = new Date(task.start_time);
            const elapsed = Math.floor((Date.now() - startTime.getTime()) / 1000);
            const minutes = Math.floor(elapsed / 60);
            const seconds = elapsed % 60;

            timeSpan.id = `task-time-${task.id}`;
            timeSpan.textContent = `⏱️ ${minutes}:${seconds.toString().padStart(2, '0')}`;
            Object.assign(timeSpan.style, {
                color: 'var(--neko-popup-text-sub, #888)',
                fontSize: '11px',
                flexShrink: '0',
                whiteSpace: 'nowrap'
            });
            secondRow.appendChild(timeSpan);
        }

        // 进度条
        const hasDeterminateProgress = typeof task.progress === 'number' && task.progress >= 0;
        const progressBar = document.createElement('div');
        Object.assign(progressBar.style, {
            flex: '1',
            height: '3px',
            background: 'var(--neko-popup-accent-bg, rgba(42, 123, 196, 0.15))',
            borderRadius: '2px',
            overflow: 'hidden'
        });

        const progressFill = document.createElement('div');
        progressFill.className = 'task-progress-fill';
        if (hasDeterminateProgress) {
            const pct = Math.min(100, Math.max(0, Math.round(task.progress * 100)));
            Object.assign(progressFill.style, {
                height: '100%',
                width: pct + '%',
                background: 'linear-gradient(90deg, var(--neko-popup-accent, #2a7bc4), #66b5ff)',
                borderRadius: '2px',
                transition: 'width 0.3s ease'
            });
        } else {
            Object.assign(progressFill.style, {
                height: '100%',
                width: '30%',
                background: 'linear-gradient(90deg, var(--neko-popup-accent, #2a7bc4), #66b5ff)',
                borderRadius: '2px',
                animation: 'taskProgress 1.5s ease-in-out infinite'
            });
        }
        progressBar.appendChild(progressFill);
        secondRow.appendChild(progressBar);

        // Step counter (e.g. "2/3") — 紧凑显示在进度条右侧
        if (typeof task.step === 'number' && typeof task.step_total === 'number' && task.step_total > 0) {
            const stepSpan = document.createElement('span');
            stepSpan.className = 'task-progress-step';
            stepSpan.textContent = `${task.step}/${task.step_total}`;
            Object.assign(stepSpan.style, {
                color: 'var(--neko-popup-text-sub, #999)',
                fontSize: '10px',
                flexShrink: '0'
            });
            secondRow.appendChild(stepSpan);
        }

        card.appendChild(secondRow);
    }

    return card;
};

// 设置HUD全局拖拽功能
window.AgentHUD._setupDragging = function (hud) {
    if (isStandaloneAgentHudPage()) {
        hud.addEventListener('dragstart', (e) => e.preventDefault());
        this._cleanupDragging = () => {};
        return;
    }

    let isDragging = false;
    let dragOffsetX = 0;
    let dragOffsetY = 0;

    const resetDragVisualState = () => {
        hud.style.cursor = 'move';
        hud.style.boxShadow = 'var(--neko-popup-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 8px 16px rgba(0,0,0,0.08), 0 16px 32px rgba(0,0,0,0.04))';
        hud.style.opacity = '1';
        hud.style.transition = 'opacity 0.3s ease, transform 0.3s ease, box-shadow 0.2s ease, width 0.3s ease, padding 0.3s ease, max-height 0.3s ease';
    };

    const cancelDragState = () => {
        if (!isDragging && !touchDragging) return;
        isDragging = false;
        touchDragging = false;
        setAgentHudDraggingState(false);
        resetDragVisualState();
    };

    // 高性能拖拽函数
    const performDrag = (clientX, clientY) => {
        if (!isDragging) return;

        // 使用requestAnimationFrame确保流畅动画
        requestAnimationFrame(() => {
            // 计算新位置
            const newX = clientX - dragOffsetX;
            const newY = clientY - dragOffsetY;

            // 获取HUD尺寸和窗口尺寸
            const hudRect = hud.getBoundingClientRect();
            const windowWidth = window.innerWidth;
            const windowHeight = window.innerHeight;

            // 边界检查 - 确保HUD不会超出窗口
            const constrainedX = Math.max(0, Math.min(newX, windowWidth - hudRect.width));
            const constrainedY = Math.max(0, Math.min(newY, windowHeight - hudRect.height));

            // 使用transform进行高性能定位
            hud.style.left = constrainedX + 'px';
            hud.style.top = constrainedY + 'px';
            hud.style.right = 'auto';
            hud.style.transform = 'none';
        });
    };

    // 鼠标按下事件 - 全局可拖动
    const handleMouseDown = (e) => {
        // 排除内部可交互元素
        const interactiveSelectors = ['button', 'input', 'textarea', 'select', 'a', '.task-card', '#agent-task-hud-minimize', '#agent-task-hud-cancel', '.task-card-cancel', '.collapse-button'];
        const isInteractive = e.target.closest(interactiveSelectors.join(','));

        if (isInteractive) return;

        // Body-level tooltips are outside the HUD tree, so close them before moving the HUD.
        if (window.NekoTooltip && typeof window.NekoTooltip.hide === 'function') {
            window.NekoTooltip.hide();
        }

        isDragging = true;
        setAgentHudDraggingState(true);

        // 视觉反馈
        hud.style.cursor = 'grabbing';
        hud.style.boxShadow = '0 12px 48px rgba(0, 0, 0, 0.6), 0 0 0 1px rgba(255, 255, 255, 0.2)';
        hud.style.opacity = '0.95';
        hud.style.transition = 'none'; // 拖拽时禁用过渡动画

        const rect = hud.getBoundingClientRect();
        // 计算鼠标相对于HUD的偏移
        dragOffsetX = e.clientX - rect.left;
        dragOffsetY = e.clientY - rect.top;

        e.preventDefault();
        e.stopPropagation();
    };

    // 鼠标移动事件 - 高性能处理
    const handleMouseMove = (e) => {
        if (!isDragging) return;

        // 使用节流优化性能
        performDrag(e.clientX, e.clientY);

        e.preventDefault();
        e.stopPropagation();
    };

    // 鼠标释放事件
    const handleMouseUp = (e) => {
        if (!isDragging) return;

        isDragging = false;
        setAgentHudDraggingState(false);

        // 恢复视觉状态
        resetDragVisualState();

        // DOM HUD 使用 viewport 坐标；不要混用 Electron screen 坐标。
        requestAnimationFrame(() => {
            clampAgentHudElementToViewport(hud, { persist: true });
        });

        e.preventDefault();
        e.stopPropagation();
    };

    // 绑定事件监听器 - 全局拖拽
    hud.addEventListener('mousedown', handleMouseDown);
    document.addEventListener('mousemove', handleMouseMove);
    document.addEventListener('mouseup', handleMouseUp);

    // 防止在拖拽时选中文本
    hud.addEventListener('dragstart', (e) => e.preventDefault());

    // 触摸事件支持（移动设备）- 全局拖拽
    let touchDragging = false;

    // 触摸开始
    const handleTouchStart = (e) => {
        // 排除内部可交互元素
        const interactiveSelectors = ['button', 'input', 'textarea', 'select', 'a', '.task-card', '#agent-task-hud-minimize', '#agent-task-hud-cancel', '.task-card-cancel', '.collapse-button'];
        const isInteractive = e.target.closest(interactiveSelectors.join(','));

        if (isInteractive) return;

        // Body-level tooltips are outside the HUD tree, so close them before moving the HUD.
        if (window.NekoTooltip && typeof window.NekoTooltip.hide === 'function') {
            window.NekoTooltip.hide();
        }

        touchDragging = true;
        isDragging = true;  // 让performDrag函数能正常工作
        setAgentHudDraggingState(true);

        // 视觉反馈
        hud.style.boxShadow = '0 12px 48px rgba(0, 0, 0, 0.6), 0 0 0 1px rgba(255, 255, 255, 0.2)';
        hud.style.opacity = '0.95';
        hud.style.transition = 'none';

        const touch = e.touches[0];
        const rect = hud.getBoundingClientRect();
        // 使用与鼠标事件相同的偏移量变量喵
        dragOffsetX = touch.clientX - rect.left;
        dragOffsetY = touch.clientY - rect.top;

        e.preventDefault();
    };

    // 触摸移动
    const handleTouchMove = (e) => {
        if (!touchDragging) return;

        const touch = e.touches[0];
        performDrag(touch.clientX, touch.clientY);

        e.preventDefault();
    };

    // 触摸结束
    const handleTouchEnd = (e) => {
        if (!touchDragging) return;

        touchDragging = false;
        isDragging = false;  // 确保performDrag函数停止工作
        setAgentHudDraggingState(false);

        // 恢复视觉状态
        resetDragVisualState();

        // DOM HUD 使用 viewport 坐标；不要混用 Electron screen 坐标。
        requestAnimationFrame(() => {
            clampAgentHudElementToViewport(hud, { persist: true });
        });

        e.preventDefault();
    };

    // 绑定触摸事件
    hud.addEventListener('touchstart', handleTouchStart, { passive: false });
    document.addEventListener('touchmove', handleTouchMove, { passive: false });
    document.addEventListener('touchend', handleTouchEnd, { passive: false });
    document.addEventListener('touchcancel', cancelDragState, { passive: true });
    window.addEventListener('blur', cancelDragState);
    window.addEventListener('pointercancel', cancelDragState, true);

    // 窗口大小变化时重新校准位置（多屏幕支持）
    const handleResize = () => {
        if (isDragging || touchDragging) return;

        requestAnimationFrame(() => {
            const rect = hud.getBoundingClientRect();
            const viewport = getAgentHudViewportBounds();

            if (rect.left < viewport.left || rect.top < viewport.top ||
                rect.right > viewport.left + viewport.width || rect.bottom > viewport.top + viewport.height) {
                clampAgentHudElementToViewport(hud, { persist: true });
            }
        });
    };

    window.addEventListener('resize', handleResize);

    // 清理函数
    this._cleanupDragging = () => {
        setAgentHudDraggingState(false);
        hud.removeEventListener('mousedown', handleMouseDown);
        document.removeEventListener('mousemove', handleMouseMove);
        document.removeEventListener('mouseup', handleMouseUp);
        hud.removeEventListener('touchstart', handleTouchStart);
        document.removeEventListener('touchmove', handleTouchMove);
        document.removeEventListener('touchend', handleTouchEnd);
        document.removeEventListener('touchcancel', cancelDragState);
        window.removeEventListener('blur', cancelDragState);
        window.removeEventListener('pointercancel', cancelDragState, true);
        window.removeEventListener('resize', handleResize);
    };
};

// 添加任务进度动画样式
(function () {
    if (document.getElementById('agent-task-hud-styles')) return;

    const style = document.createElement('style');
    style.id = 'agent-task-hud-styles';
    style.textContent = `
        @keyframes taskProgress {
            0% { transform: translateX(-100%); }
            50% { transform: translateX(200%); }
            100% { transform: translateX(-100%); }
        }
        
        #agent-task-hud::-webkit-scrollbar {
            width: 4px;
        }
        
        #agent-task-hud::-webkit-scrollbar-track {
            background: rgba(0, 0, 0, 0.03);
            border-radius: 2px;
        }
        
        #agent-task-hud::-webkit-scrollbar-thumb {
            background: rgba(0, 0, 0, 0.12);
            border-radius: 2px;
        }
        
        #agent-task-list::-webkit-scrollbar {
            width: 4px;
        }
        
        #agent-task-list::-webkit-scrollbar-track {
            background: transparent;
        }
        
        #agent-task-list::-webkit-scrollbar-thumb {
            background: rgba(0, 0, 0, 0.1);
            border-radius: 2px;
        }
        
        .task-card:hover {
            background: rgba(68, 183, 254, 0.12) !important;
            transform: translateX(-2px);
        }
        
        .task-card-cancel:hover {
            background: rgba(220, 53, 69, 0.15) !important;
            color: #dc3545 !important;
            transform: scale(1.15);
        }
        
        .task-card-cancel:active {
            transform: scale(0.9);
        }
        
        #agent-task-hud-minimize:hover {
            background: rgba(68, 183, 254, 0.25);
            transform: scale(1.1);
        }
        
        #agent-task-hud-minimize:active {
            transform: scale(0.95);
        }
        
        #agent-task-hud-cancel:hover {
            background: rgba(220, 53, 69, 0.25);
            transform: scale(1.1);
        }
        
        #agent-task-hud-cancel:active {
            transform: scale(0.95);
        }
        
        /* 折叠功能样式 */
        #agent-task-empty {
            position: relative;
            transition: all 0.3s ease;
            overflow: hidden;
        }
        
        #agent-task-empty > div:first-child {
            transition: all 0.3s ease;
            opacity: 1;
            height: auto;
            padding: 20px;
            margin: 0;
        }
        
        #agent-task-empty.collapsed > div:first-child {
            opacity: 0;
            height: 0;
            padding: 0;
            margin: 0;
        }
        
        .collapse-button {
            position: absolute;
            top: 8px;
            right: 8px;
            width: 20px;
            height: 20px;
            border-radius: 50%;
            background: rgba(68, 183, 254, 0.12);
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 10px;
            color: #999;
            cursor: pointer;
            transition: all 0.2s ease;
            z-index: 1;
            user-select: none;
            -webkit-user-select: none;
            -moz-user-select: none;
            -ms-user-select: none;
        }
        
        .collapse-button:hover {
            background: rgba(68, 183, 254, 0.25);
            transform: scale(1.1);
        }
        
        .collapse-button:active {
            transform: scale(0.95);
        }
        
        .collapse-button.collapsed {
            background: rgba(68, 183, 254, 0.18);
            color: #888;
        }
        
        /* 移动设备优化 */
        @media (max-width: 768px) {
            .collapse-button {
                width: 24px;
                height: 24px;
                font-size: 12px;
                top: 6px;
                right: 6px;
            }
            
            .collapse-button:hover {
                transform: scale(1.05);
            }
        }
    `;
    document.head.appendChild(style);
})();

// ===== i18n 就绪 / 语言切换后重译任务 HUD 外壳 =====
// HUD 外壳文案（标题 / 统计 / 折叠·终止按钮 title / 空态文本）由 createAgentTaskHUD
// 用 window.t 直接写入且没有 data-i18n 属性，因此 i18n 的 updatePageTexts() 不会重译它们。
// 当 HUD 在 i18n 初始化完成前就抢先构建时（典型场景：启动时后端恢复了上次 NekoPower 会话的
// 任务，agenthud 页面拉到 active_tasks 后立即渲染 HUD），这些外壳文案会停留在初始兜底态，
// 表现为「i18n 文字加载异常」。这里监听 localechange（i18n 初始化完成及语言切换时派发），
// 补一次外壳重译，并用缓存快照刷新任务卡片状态/类型文案。
window.AgentHUD.refreshHudI18n = function () {
    if (typeof window.t !== 'function') return;
    // 仅当 i18n 真正解析出翻译（而非降级返回 key）时才重译，避免把兜底文案覆盖成 key。
    const titleText = window.t('agent.taskHud.title');
    if (!titleText || titleText === 'agent.taskHud.title') return;

    const title = document.getElementById('agent-task-hud-title');
    if (title) {
        // 用 DOM 节点重建（图标 span + 文本节点），避免 innerHTML 拼接触发静态扫描告警；
        // titleText 是受信任的 i18n 文案，此处仅为规避 innerHTML 用法。
        title.textContent = '';
        const icon = document.createElement('span');
        icon.textContent = '⚡';
        icon.style.color = 'var(--neko-popup-accent, #2a7bc4)';
        icon.style.marginRight = '8px';
        title.appendChild(icon);
        title.appendChild(document.createTextNode(titleText));
    }
    const stats = document.getElementById('agent-task-hud-stats');
    if (stats) {
        const labelled = stats.querySelectorAll('span[title]');
        if (labelled[0]) labelled[0].title = window.t('agent.taskHud.running');
        if (labelled[1]) labelled[1].title = window.t('agent.taskHud.queued');
    }
    const minimizeBtn = document.getElementById('agent-task-hud-minimize');
    if (minimizeBtn) minimizeBtn.title = window.t('agent.taskHud.minimize');
    const cancelBtn = document.getElementById('agent-task-hud-cancel');
    if (cancelBtn) cancelBtn.title = window.t('agent.taskHud.cancelAll');
    const emptyState = document.getElementById('agent-task-empty');
    if (emptyState && emptyState.firstElementChild) {
        emptyState.firstElementChild.textContent = window.t('agent.taskHud.noTasks');
    }

    // 用缓存的任务快照重渲染卡片，刷新状态 / 类型 / 终止按钮等文案。
    // 仅在 HUD 已存在且当前可见时执行：updateAgentTaskHUD 在 HUD 缺失时会创建、
    // 在有活动任务且隐藏时会自动显示，纯 i18n 重译不应触发这些副作用。
    const hud = document.getElementById('agent-task-hud');
    const hudVisible = !!(hud && hud.style.display !== 'none' && hud.style.opacity !== '0');
    if (hudVisible && this._latestTasksData && typeof this.updateAgentTaskHUD === 'function') {
        // 卡片走差分更新：_updateTaskCard 仅在状态变化时改状态徽标，且从不更新类型标签 /
        // 卡片终止按钮 title。语言切换而任务状态不变时（例如运行中的 computer_use 任务）
        // 卡片文案会停留旧语言。差分门控是每次 WS 更新的热路径，不宜改动；因此在这条低频的
        // 重译路径里显式清空已有卡片，再走 updateAgentTaskHUD（保留其 RAF 节流，与常规渲染
        // 管线一致）用当前语言重建，完整覆盖状态 / 类型 / 终止按钮等本地化字段。
        const taskList = document.getElementById('agent-task-list');
        if (taskList) {
            taskList.querySelectorAll('.task-card').forEach((card) => {
                const descRow = card.querySelector('.task-card-desc');
                if (descRow && window.NekoTooltip && typeof window.NekoTooltip.destroyFor === 'function') {
                    try { window.NekoTooltip.destroyFor(descRow); } catch (_) { /* ignore */ }
                }
                card.remove();
            });
            // 卡片下面挂着的子使魔问话也一样：作答框只在换题时才重画，不拿掉就会停在旧语言。
            // 上一次展开的是哪只、各问到哪条留着，重建后照旧展开那只，也不会多停一下。
            taskList.querySelectorAll('.task-sub-asks').forEach(block => block.remove());
            if (this._subAskBlocks) this._subAskBlocks.clear();
        }
        try { this.updateAgentTaskHUD(this._latestTasksData); } catch (_) { /* ignore */ }
    }
};

window.addEventListener('localechange', function () {
    try {
        if (window.AgentHUD && typeof window.AgentHUD.refreshHudI18n === 'function') {
            window.AgentHUD.refreshHudI18n();
        }
    } catch (_) { /* ignore */ }
});
