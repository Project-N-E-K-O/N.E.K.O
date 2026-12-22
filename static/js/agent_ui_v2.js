/**
 * 状态管理模块
 * 负责管理代理的状态和变更通知
 * 包含状态快照、变更通知、繁忙状态等
 */
(function () {
    const FLAG_KEYS = ['computer_use_enabled', 'browser_use_enabled', 'user_plugin_enabled'];

    const state = {
        snapshot: null,
        revision: -1,
        popupOpen: false,
        pending: new Set(),
        suppressChange: false,
        inited: false,
        masterOpSeq: 0,
        snapshotGeneration: 0,
        expectedCharacter: '',
        globalBusy: false,
        optimistic: {},
        busyTimer: null,
        // 现在的忙碌是第几次操作挂上的
        busyTicket: 0,
        globalEventsBound: false,
        // 最近一次去问开关状态，问到没有：null 还没问过，false 连不上。连不上时手里的旧状态不能再当真
        reachable: null,
        // 先后：每去问一次、每收到一次推送，clock 走一格。appliedAt 是手里这份快照的那一格
        //（问来的按去问的时候算，推来的按收到的时候算），比它晚的就是更新的
        clock: 0,
        appliedAt: 0,
        // 版本号上一次变小（喵能力服务重启过）是哪一格。在那之前就去问的，说的是旧服务的事
        restartedAt: 0,
    };
    
    // 暴露状态供 app.js 等外部脚本使用乐观更新检测
    window.agent_ui_v2_state = state;

    const byId = (id) => document.getElementById(id);
    const getEls = (...ids) => ids.map(id => byId(id)).filter(Boolean);
    const el = () => ({
        master: getEls('live2d-agent-master', 'vrm-agent-master', 'mmd-agent-master', 'pngtuber-agent-master'),
        keyboard: getEls('live2d-agent-keyboard', 'vrm-agent-keyboard', 'mmd-agent-keyboard', 'pngtuber-agent-keyboard'),
        browser: getEls('live2d-agent-browser', 'vrm-agent-browser', 'mmd-agent-browser', 'pngtuber-agent-browser'),
        userPlugin: getEls('live2d-agent-user-plugin', 'vrm-agent-user-plugin', 'mmd-agent-user-plugin', 'pngtuber-agent-user-plugin'),
        status: getEls('live2d-agent-status', 'vrm-agent-status', 'mmd-agent-status', 'pngtuber-agent-status'),
        taskHudCropNote: getEls(
            'live2d-agent-taskhud-crop-note', 'vrm-agent-taskhud-crop-note',
            'mmd-agent-taskhud-crop-note', 'pngtuber-agent-taskhud-crop-note'
        ),
    });
    // [ARCHIVED / ALPHA] 完整「节能模式」已整体归档并移除入口，「节能探身」裁剪期间仍复用此提示逻辑。
    // 桌面版的省算力模式正把桌宠窗口裁到模型附近时，任务悬浮窗不显示（common-ui-hud.js 的
    // isPetPowerSaveCropActive），「显示悬浮窗」下面说一句。面板 render 时刷新，裁剪状态变了也刷新。
    const isPetPowerSaveCropActive = () => !!(
        window.AgentHUD
        && typeof window.AgentHUD.isPetPowerSaveCropActive === 'function'
        && window.AgentHUD.isPetPowerSaveCropActive()
    );
    const syncTaskHudCropNote = () => {
        const hidden = !isPetPowerSaveCropActive();
        el().taskHudCropNote.forEach(note => { if (note) note.hidden = hidden; });
    };
    window.addEventListener('neko:niri-pet-physical-crop-state-applied', syncTaskHudCropNote);
    const sync = (cbs) => {
        if (!cbs) return;
        (Array.isArray(cbs) ? cbs : [cbs]).forEach(cb => {
            if (cb && typeof cb._updateStyle === 'function') cb._updateStyle();
        });
    };
    const getName = (key) => {
        const map = {
            computer_use_enabled: window.t ? window.t('settings.toggles.keyboardControl') : '键鼠控制',
            browser_use_enabled: window.t ? window.t('settings.toggles.browserUse') : 'Browser Control',
            user_plugin_enabled: window.t ? window.t('settings.toggles.userPlugin') : '用户插件',
        };
        return map[key] || key;
    };
    const isTutorialAgentStatusLocked = () => {
        if (window.isInTutorial !== true) return false;
        if (window.isNekoHomeTutorialPending === true) return true;
        if (window.universalTutorialManager && window.universalTutorialManager.isTutorialRunning === true) return true;
        if (typeof window.isNekoHomeTutorialInteractionLocked === 'function') {
            try {
                if (window.isNekoHomeTutorialInteractionLocked() === true) return true;
            } catch (_) {}
        }
        if (
            window.NekoHomeTutorialFeatureController
            && typeof window.NekoHomeTutorialFeatureController.isActive === 'function'
        ) {
            try {
                if (window.NekoHomeTutorialFeatureController.isActive() === true) return true;
            } catch (_) {}
        }
        return false;
    };
    const setStatus = (msg, options) => {
        const { status } = el();
        const shouldStabilizeTutorialText = options
            && options.stabilizeTutorialText === true
            && isTutorialAgentStatusLocked();
        const text = shouldStabilizeTutorialText ? 'NekoPower server ready' : (msg || '');
        status.forEach(s => { if (s) s.textContent = text; });
    };
    const currentCharacterName = () => {
        const fromConfig = window.lanlan_config && typeof window.lanlan_config.lanlan_name === 'string'
            ? window.lanlan_config.lanlan_name
            : '';
        const fromAppState = window.appState && typeof window.appState.lanlan_name === 'string'
            ? window.appState.lanlan_name
            : '';
        return String(fromConfig || fromAppState || '').trim();
    };
    const expectedCharacterName = () => String(state.expectedCharacter || currentCharacterName() || '').trim();
    const makeSnapshotToken = () => ({
        generation: state.snapshotGeneration,
        expectedCharacter: expectedCharacterName(),
        askedAt: (state.clock += 1),
    });
    const isSnapshotTokenCurrent = (token) => {
        if (!token) return true;
        if (token.generation !== undefined && token.generation !== state.snapshotGeneration) return false;
        const expected = expectedCharacterName();
        const tokenCharacter = String(token.expectedCharacter || '').trim();
        if (expected && tokenCharacter && tokenCharacter !== expected) return false;
        const sourceCharacter = String(token.sourceCharacter || '').trim();
        if (expected && sourceCharacter && sourceCharacter !== expected) return false;
        return true;
    };
    const setGlobalBusy = (busy, statusText, valveMs = 8000) => {
        state.globalBusy = !!busy;
        if (state.busyTimer) {
            clearTimeout(state.busyTimer);
            state.busyTimer = null;
        }
        if (busy) {
            if (statusText) setStatus(statusText);
            // Safety valve: never keep UI locked forever.
            state.busyTimer = setTimeout(() => {
                state.globalBusy = false;
                state.optimistic = {};
                render('busy-timeout');
            }, valveMs);
            state.busyTicket += 1;
        }
        return state.busyTicket;
    };
    // 一颗子开关换完了：只收自己挂上的那一份。它拖过了兜底的时间、期间又有别的操作时，忙碌和乐观值是人家的
    const releaseFlag = (key, ticket) => {
        state.pending.delete(key);
        if (ticket !== state.busyTicket) return;
        state.optimistic = {};
        setGlobalBusy(false);
    };
    const capabilityReady = (snapshot, key) => {
        const caps = (snapshot && snapshot.capabilities) || {};
        const map = {
            computer_use_enabled: 'computer_use',
            browser_use_enabled: 'browser_use',
            user_plugin_enabled: 'user_plugin',
        };
        const cap = caps[map[key]];
        if (!cap) return true;
        return !!cap.ready;
    };
    const capabilityReason = (snapshot, key) => {
        const caps = (snapshot && snapshot.capabilities) || {};
        const map = {
            computer_use_enabled: 'computer_use',
            browser_use_enabled: 'browser_use',
            user_plugin_enabled: 'user_plugin',
        };
        const cap = caps[map[key]];
        return (cap && cap.reason) || '';
    };
    const translateAgentReasonCode = (reason) => {
        const reasonText = String(reason || '').trim();
        if (reasonText && /^AGENT[A-Z0-9_-]*$/i.test(reasonText) && window.t) {
            const normalizedReason = reasonText
                .replace(/[^A-Za-z0-9]+/g, '_')
                .replace(/^_+|_+$/g, '')
                .toUpperCase();
            const precheckKey = `agent.precheck.${normalizedReason}`;
            const translated = window.t(precheckKey);
            if (translated && translated !== precheckKey) return translated;
        }
        return reasonText;
    };

    // 到点还没答就不等了（连接断在半路时 fetch 会一直挂着）。run 拿到的 signal 交给 fetch
    function withDeadline(run, ms) {
        const controller = typeof AbortController === 'function' ? new AbortController() : null;
        let timer = 0;
        const late = new Promise((_, reject) => {
            timer = setTimeout(() => {
                if (controller) controller.abort();
                reject(new Error('timeout'));
            }, ms);
        });
        return Promise.race([run(controller ? controller.signal : undefined), late]).finally(() => clearTimeout(timer));
    }

    const STATE_DEADLINE_MS = 4000;
    function fetchSnapshotRaw() {
        return withDeadline(async (signal) => {
            const r = await fetch('/api/agent/state', { signal });
            if (!r.ok) throw new Error(`state status ${r.status}`);
            const j = await r.json();
            if (!j || j.success !== true || !j.snapshot) throw new Error('invalid state payload');
            return j.snapshot;
        }, STATE_DEADLINE_MS);
    }

    async function fetchSnapshot() {
        const token = makeSnapshotToken();
        const snapshot = await fetchSnapshotRaw();
        applySnapshot(snapshot, 'http', token);
        return snapshot;
    }

    // 面板开着时问一次开关状态。偶尔一次没答上来（后端正忙）不算连不上，隔一会儿再问一遍；
    // 两遍都没问到，这期间也没有推送送来新状态，才算连不上。返回问到没有
    const REACH_RETRY_MS = 600;
    async function refreshPower() {
        const before = state.snapshot;
        for (let attempt = 0; attempt < 2; attempt += 1) {
            if (attempt) await new Promise((resolve) => setTimeout(resolve, REACH_RETRY_MS));
            try {
                await fetchSnapshot();
                return true;
            } catch (_) { /* 再问一遍，或者下面记成连不上 */ }
        }
        if (before === state.snapshot && state.reachable !== false) {
            state.reachable = false;
            render('unreachable');
        }
        return state.reachable !== false;
    }

    let _agentUiCsrfToken = '';
    async function getAgentMutationHeaders(forceRefresh, signal) {
        try {
            const security = window.nekoLocalMutationSecurity;
            if (security && typeof security.getMutationHeaders === 'function') {
                if (forceRefresh && typeof security.refreshToken === 'function') {
                    await security.refreshToken();
                }
                const headers = await security.getMutationHeaders();
                if (headers && typeof headers === 'object') {
                    return headers;
                }
            }
        } catch (_) { /* fall back to page_config */ }
        if (forceRefresh) _agentUiCsrfToken = '';
        if (_agentUiCsrfToken) {
            return { 'X-CSRF-Token': _agentUiCsrfToken };
        }
        try {
            const resp = await fetch('/api/config/page_config', { cache: 'no-store', signal });
            const cfg = resp.ok ? await resp.json() : null;
            const token = cfg && cfg.autostart_csrf_token;
            if (typeof token === 'string' && token) {
                _agentUiCsrfToken = token;
                return { 'X-CSRF-Token': token };
            }
        } catch (_) { /* guarded POST will surface rejection */ }
        return {};
    }

    async function sendCommand(command, payload, signal) {
        const requestId = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
        const t0 = performance.now();
        const body = { request_id: requestId, command, ...(payload || {}) };
        if (!body.lanlan_name) {
            const characterName = currentCharacterName();
            if (characterName) body.lanlan_name = characterName;
        }
        const bodyJson = JSON.stringify(body);
        async function postOnce(forceRefresh) {
            const csrfHeaders = await getAgentMutationHeaders(forceRefresh, signal);
            return fetch('/api/agent/command', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', ...csrfHeaders },
                body: bodyJson,
                signal,
            });
        }
        let r = await postOnce(false);
        if (r.status === 403 && typeof r.clone === 'function') {
            let shouldRetryCsrf = false;
            try {
                const errPayload = await r.clone().json();
                shouldRetryCsrf = Boolean(errPayload && errPayload.error_code === 'csrf_validation_failed');
            } catch (_) { /* keep original 403 */ }
            if (shouldRetryCsrf) {
                r = await postOnce(true);
            }
        }
        if (!r.ok) throw new Error(`command status ${r.status}`);
        const j = await r.json();
        if (!j || j.success !== true) throw new Error(j?.error || 'command failed');
        const roundtrip = Number((performance.now() - t0).toFixed(2));
        console.log('[AgentUIv2Timing]', { requestId, command, roundtrip_ms: roundtrip, timing: j.timing || {} });
        return j;
    }

    function applyLocalAgentOff(reason) {
        const base = state.snapshot && typeof state.snapshot === 'object' ? state.snapshot : {};
        const snapshot = {
            ...base,
            server_online: base.server_online !== false,
            analyzer_enabled: false,
            flags: {
                agent_enabled: false,
                computer_use_enabled: false,
                browser_use_enabled: false,
                user_plugin_enabled: false,
            },
            active_tasks: [],
            notification: null,
            updated_at: new Date().toISOString(),
        };
        state.pending.clear();
        state.optimistic = {};
        setGlobalBusy(false);
        state.snapshot = snapshot;
        state.appliedAt = (state.clock += 1);
        // 本地快照只用于立即收起 UI，下一次权威快照必须能覆盖它。
        state.revision = -1;
        window._agentStatusSnapshot = snapshot;
        if (typeof window.stopAgentTaskPolling === 'function') {
            window.stopAgentTaskPolling();
        }
        render(reason || 'agent-off-local');
    }

    // 两份快照在界面上看不看得出区别：只比画得出来的那几样，更新时间、任务清单不算
    const UI_FIELDS = ['server_online', 'analyzer_enabled', 'flags', 'gate', 'capabilities', 'task_hud_visible'];
    function sameForUi(before, after) {
        return !!before && UI_FIELDS.every((name) => JSON.stringify(before[name]) === JSON.stringify(after[name]));
    }

    function applySnapshot(snapshot, source = 'ws', token) {
        if (!snapshot || typeof snapshot !== 'object') return;
        if (!isSnapshotTokenCurrent(token)) return;
        const rev = Number(snapshot.revision ?? -1);
        // 问来的：去问得比手里这份晚，就是更新的，版本号没涨也收下。
        // 喵能力服务重启以后版本号从头数；使魔模型配好、拆掉（gate）也不涨版本号，只看版本号会一直停在旧状态。
        // 去问得早的才看版本号；服务重启过的话，重启以前去问的版本号和现在的没法比，不收
        const askedAt = (token && token.askedAt) || 0;
        const newest = askedAt > state.appliedAt;
        const outdated = !newest && ((askedAt > 0 && askedAt < state.restartedAt)
            || (Number.isFinite(rev) && rev <= state.revision));
        // 不收的答复也不能证明现在连得上：它可能是失联以前发出来的
        if (outdated) return;

        // 面板开着时每几秒问一次，多半什么也没变：状态记下，界面不重画（render 会连带重新判断任务悬浮窗要不要开）
        const same = rev <= state.revision && state.reachable === true && sameForUi(state.snapshot, snapshot);
        state.reachable = true;
        // 只往前走：问得早、凭版本号大收下的，不能把它往回拨，不然更旧的答复会被当成最新的
        state.appliedAt = Math.max(state.appliedAt, askedAt || (state.clock += 1));
        state.snapshot = snapshot;
        if (Number.isFinite(rev)) {
            if (newest && rev < state.revision) state.restartedAt = state.appliedAt;
            state.revision = rev;
        }
        window._agentStatusSnapshot = snapshot;
        if (same && !snapshot.notification) return;
        // 悬浮窗显不显示：后端记着的值（喵能力界面里改），同步到本页。
        if (window.AgentHUD && typeof window.AgentHUD.syncTaskHudPreference === 'function') {
            window.AgentHUD.syncTaskHudPreference(snapshot.task_hud_visible);
        }
        if (snapshot.notification && typeof window.showStatusToast === 'function') {
            const msg = window.translateStatusMessage ? window.translateStatusMessage(snapshot.notification) : snapshot.notification;
            window.showStatusToast(msg, 4000);
        }
        render(source);
    }

    // 喵能力开没开、能不能用，同一份状态画在两处：小面板里的总开关和几颗子开关（renderPopup），
    // 快捷面板里的星形总开关（nekoAgentPower 的听众，static/avatar/avatar-ui-menu-power.js）
    function render(source = 'render') {
        renderPopup(source);
        notifyPower();
    }

    function renderPopup(source) {
        const { master, keyboard, browser, userPlugin } = el();
        if (!master.length) return;
        syncTaskHudCropNote();
        const snap = state.snapshot;
        if (!snap) {
            master.forEach(m => {
                m.disabled = true;
                m.checked = false;
            });
            sync(master);
            [keyboard, browser, userPlugin].forEach(list => {
                list.forEach(cb => {
                    cb.disabled = true;
                    cb.checked = false;
                });
                sync(list);
            });
            setStatus(window.t ? window.t('agent.status.connecting') : 'Agent状态同步中...', {
                stabilizeTutorialText: true
            });
            return;
        }

        const online = isOnline();
        const analyzerEnabled = !!snap.analyzer_enabled;
        const flags = snap.flags || {};
        const effectiveAnalyzerEnabled = isEffectivelyEnabled();

        state.suppressChange = true;
        if (!online) {
            master.forEach(m => {
                m.checked = false;
                m.disabled = true;
                m.title = window.t ? window.t('settings.toggles.serverOffline') : 'Agent服务器未启动';
            });
            sync(master);
            [keyboard, browser, userPlugin].forEach(list => {
                list.forEach(cb => {
                    cb.checked = false;
                    cb.disabled = true;
                });
                sync(list);
            });
            setStatus(window.t ? window.t('settings.toggles.serverOffline') : 'Agent服务器未启动');
            state.suppressChange = false;
            return;
        }

        master.forEach(m => {
            m.checked = effectiveAnalyzerEnabled;
            m.disabled = !!state.globalBusy;
            m.title = window.t ? window.t('settings.toggles.agentMaster') : 'Agent总开关';
        });
        sync(master);

        FLAG_KEYS.forEach((k) => {
            const flagElMap = {
                computer_use_enabled: keyboard,
                browser_use_enabled: browser,
                user_plugin_enabled: userPlugin,
            };
            const list = flagElMap[k] || [];
            if (!list.length) return;
            const ready = capabilityReady(snap, k);
            const reason = capabilityReason(snap, k);
            const disabledByPending = state.pending.has(k);
            const optimisticValue = Object.prototype.hasOwnProperty.call(state.optimistic, k)
                ? !!state.optimistic[k]
                : !!flags[k];
            const canUse = effectiveAnalyzerEnabled && ready;
            list.forEach(target => {
                target.checked = optimisticValue && canUse;
                target.disabled = !!state.globalBusy || disabledByPending || !effectiveAnalyzerEnabled || !ready;
                if (canUse) {
                    target.title = getName(k);
                } else if (!effectiveAnalyzerEnabled) {
                    target.title = window.t ? window.t('settings.toggles.masterRequired', { name: getName(k) }) : '请先开启Agent总开关';
                } else {
                    // Translate precheck reason code via i18n
                    const reasonText = translateAgentReasonCode(reason);
                    target.title = reasonText
                        ? (window.t ? window.t('agent.status.precheckFailed', { reason: reasonText }) : reasonText)
                        : (window.t ? window.t('settings.toggles.capabilityNotReady', { name: getName(k) }) : `${getName(k)}尚未就绪，点击尝试启用`);
                }
            });
            sync(list);
        });

        if (state.globalBusy) {
            setStatus(window.t ? window.t('settings.toggles.checking') : '已接受操作，切换中...', {
                stabilizeTutorialText: true
            });
        } else if (!analyzerEnabled) {
            setStatus(window.t ? window.t('agent.status.ready') : 'Agent服务器就绪', {
                stabilizeTutorialText: true
            });
        } else {
            setStatus(window.t ? window.t('agent.status.enabled') : 'Agent模式已开启', {
                stabilizeTutorialText: true
            });
        }
        state.suppressChange = false;


        if (typeof window.checkAndToggleTaskHUD === 'function') {
            window.checkAndToggleTaskHUD();
        }

    }

    const isOnline = () => !!state.snapshot && state.snapshot.server_online !== false && state.reachable !== false;
    // 换的路上先按要换成的样子画，别的时候按后端说的
    function isEffectivelyEnabled() {
        const current = !!(state.snapshot && state.snapshot.analyzer_enabled);
        if (!state.globalBusy) return current;
        return Object.prototype.hasOwnProperty.call(state.optimistic, 'agent_enabled')
            ? !!state.optimistic.agent_enabled
            : current;
    }

    // 开、关喵能力只有这一条路，小面板里的总开关和快捷面板里的星走的是同一条：/api/agent/command 的
    // set_agent_enabled。喵能力控制台标题栏上的那颗星经插件服务转的也是这一条
    //（plugin/server/routes/console_proxy.py 的 set_switch），所以三处做的是同一件事。
    // 换的时候先按要换成的样子画，答复回来再按后端说的画。返回 { ok, error, result, stale }
    // 主服务自己等喵能力服务最多 8 秒，这里多留一点。到点没答不重发（可能已经换成了），问一遍现在停在哪，再让人按
    const SWITCH_DEADLINE_MS = 10000;
    async function switchMaster(enabled) {
        const opSeq = ++state.masterOpSeq;
        state.pending.add('agent_enabled');
        state.optimistic.agent_enabled = enabled;
        // 兜底的那道放在「等答复、再问两遍」都到点以后：早了的话小面板先能按、星还在忙，两处对不上
        setGlobalBusy(
            true,
            window.t ? window.t('settings.toggles.checking') : '已接受操作，切换中...',
            SWITCH_DEADLINE_MS + 2 * STATE_DEADLINE_MS + REACH_RETRY_MS + 1000
        );
        render('command');
        let outcome;
        try {
            const ts = performance.now();
            const result = await withDeadline((signal) => sendCommand('set_agent_enabled', { enabled }, signal), SWITCH_DEADLINE_MS);
            outcome = { ok: true, error: null, result };
            console.log('[AgentUIv2Timing]', { phase: 'switch_master', ms: Number((performance.now() - ts).toFixed(2)) });
        } catch (error) {
            outcome = { ok: false, error, result: null };
        }
        // 换成了、没换成、没等到答复，都先问清楚后端停在哪再放开；问不到就显示连不上，不退回换之前的样子
        if (opSeq === state.masterOpSeq) await refreshPower();
        // 换的路上又来了一次（换角色、又按了一下）：状态归后来的那次管
        outcome.stale = opSeq !== state.masterOpSeq;
        if (outcome.stale) return outcome;
        // 答复丢了，或者说没成，但问清楚以后已经是要的样子：就是换成了
        if (!outcome.ok && isOnline() && !!state.snapshot.analyzer_enabled === enabled) outcome.ok = true;
        state.pending.delete('agent_enabled');
        state.optimistic = {};
        setGlobalBusy(false);
        render('command');
        return outcome;
    }

    // ── 给页面上别的地方用的口子 ──
    const powerListeners = new Set();
    function readPower() {
        const known = isOnline();
        const gate = (state.snapshot && state.snapshot.gate) || {};
        return {
            // 知不知道开没开。还没问到、连不上时是 false，后面几项不能当真
            known,
            enabled: known && isEffectivelyEnabled(),
            // 使魔的模型配没配好，和控制台看的是同一个（app/agent_server 的 _check_agent_api_gate）。没说就当好的
            ready: gate.ready !== false,
            reason: gate.ready === false && Array.isArray(gate.reasons) ? String(gate.reasons[0] || '') : '',
            // 正在换（总开关自己，或者小面板里的子开关）
            busy: state.globalBusy || state.pending.has('agent_enabled'),
        };
    }
    let lastPower = '';
    function notifyPower() {
        const now = readPower();
        const key = JSON.stringify(now);
        if (key === lastPower) return;
        lastPower = key;
        powerListeners.forEach((listener) => {
            try { listener(now); } catch (error) { console.warn('[AgentUIv2] power listener failed:', error); }
        });
    }
    window.nekoAgentPower = {
        read: readPower,
        // 问一次后端。连不上时 read().known 变成 false
        refresh: refreshPower,
        // 正在换时不重复发
        set: (enabled) => (state.pending.has('agent_enabled')
            ? Promise.resolve({ ok: false, error: null, result: null, stale: true })
            : switchMaster(enabled === true)),
        subscribe: (listener) => {
            powerListeners.add(listener);
            return () => { powerListeners.delete(listener); };
        },
    };

    function bindEvents() {
        const { master, keyboard, browser, userPlugin } = el();
        if (!master.length) return;
        const bindChangeOnce = (cb, key, handler) => {
            if (!cb) return;
            if (!cb.__agentUiV2BoundKeys) {
                Object.defineProperty(cb, '__agentUiV2BoundKeys', {
                    value: {},
                    configurable: true,
                });
            }
            if (cb.__agentUiV2BoundKeys[key]) return;
            cb.__agentUiV2BoundKeys[key] = true;
            cb.addEventListener('change', handler);
        };
        const clearProcessing = (cbs) => {
            (Array.isArray(cbs) ? cbs : [cbs]).forEach(cb => {
                if (!cb) return;
                cb._processing = false;
                cb._processingEvent = null;
                cb._processingTime = null;
            });
        };

        const onMasterChange = async (e) => {
            if (state.suppressChange) {
                clearProcessing(master);
                return;
            }
            const enabled = !!e.target.checked;
            let outcome;
            try {
                outcome = await switchMaster(enabled);
            } finally {
                clearProcessing(master);
            }
            if (!outcome.ok) {
                if (!outcome.stale && outcome.error && typeof window.showStatusToast === 'function') {
                    const message = outcome.error.message;
                    window.showStatusToast(window.t ? window.t('agent.status.toggleFailed', { error: message }) : `Agent切换失败: ${message}`, 2500);
                }
                return;
            }
            const cmdResult = outcome.result;
            const isFreeVersion = !!(
                cmdResult && (
                    cmdResult.is_free_version ||
                    (cmdResult.agent_api_gate && cmdResult.agent_api_gate.is_free_version) ||
                    (cmdResult.snapshot && cmdResult.snapshot.gate && cmdResult.snapshot.gate.is_free_version)
                )
            );
            if (enabled && isFreeVersion && window.showAlert) {
                const msg = window.t
                    ? window.t('agent.status.freeModelWarning')
                    : '由于限额问题，免费模型使用Agent模式容易阻塞，建议您切换至自费模型。\n\n如果您已经配置好自费API，请尝试重启NEKO。';
                const title = window.t
                    ? window.t('agent.status.freeModelWarningTitle')
                    : '免费模型提示';
                window.showAlert(msg, title);
            }
        };
        master.forEach(m => bindChangeOnce(m, 'master', onMasterChange));

        const bindFlag = (cbs, key) => {
            if (!cbs || !cbs.length) return;
            cbs.forEach(cb => {
                bindChangeOnce(cb, `flag:${key}`, async (e) => {
                    if (state.suppressChange) {
                        clearProcessing(cbs);
                        return;
                    }
                    const value = !!e.target.checked;
                    // Start getDisplayMedia in this user gesture. Its result is
                    // checked before the Agent flag is enabled on Wayland.
                    const capturePreparation = key === 'computer_use_enabled' && value
                        && typeof window.prepareComputerUseCapture === 'function'
                        ? window.prepareComputerUseCapture() : null;
                    if (key === 'computer_use_enabled' && !value
                        && typeof window.releaseComputerUseCapture === 'function') {
                        window.releaseComputerUseCapture();
                    }
                    const opToken = makeSnapshotToken();
                    state.pending.add(key);
                    state.optimistic[key] = value;
                    const ticket = setGlobalBusy(true, window.t ? window.t('settings.toggles.checking') : '已接受操作，切换中...');
                    render('command');
                    try {
                        if (key === 'computer_use_enabled' && value
                            && typeof window.computerUseNeedsCaptureStream === 'function'
                            && window.computerUseNeedsCaptureStream()) {
                            const ready = capturePreparation && await capturePreparation;
                            const nativeReady = !ready
                                && typeof window.computerUseNativeCaptureAvailable === 'function'
                                && await window.computerUseNativeCaptureAvailable();
                            if (!ready && !nativeReady) {
                                const captureFailure = typeof window.getComputerUseCaptureFailure === 'function'
                                    ? window.getComputerUseCaptureFailure() : '';
                                const portalPending = captureFailure === 'display_media_pending'
                                    || captureFailure === 'display_media_timeout';
                                throw new Error(window.t
                                    ? window.t(portalPending
                                        ? 'agent.status.screenSharePendingReload'
                                        : 'agent.status.screenShareRequired')
                                    : portalPending
                                        ? 'Screen capture is still pending. Reload the page and try again.'
                                        : 'Share the entire screen before enabling keyboard control');
                            }
                        }
                        // A character switch can complete while capture permission
                        // is pending. The switch owns the new UI state and capture
                        // lifecycle, so the stale operation must not send or release.
                        if (!isSnapshotTokenCurrent(opToken)) return;
                        await sendCommand('set_flag', { key, value });
                        if (!isSnapshotTokenCurrent(opToken)) return;
                        const ts = performance.now();
                        await fetchSnapshot().catch(() => { });
                        console.log('[AgentUIv2Timing]', { phase: 'fetch_snapshot_after_flag', key, ms: Number((performance.now() - ts).toFixed(2)) });
                    } catch (err) {
                        if (!isSnapshotTokenCurrent(opToken)) return;
                        if (key === 'computer_use_enabled' && value
                            && typeof window.releaseComputerUseCapture === 'function') {
                            window.releaseComputerUseCapture();
                        }
                        releaseFlag(key, ticket);
                        render('command');   // 没换成，问回来的状态多半和手里的一样，一样的不重画：在这里画
                        fetchSnapshot().catch(() => { });
                        if (typeof window.showStatusToast === 'function') {
                            window.showStatusToast(window.t ? window.t('settings.toggles.toggleFailed', { name: getName(key), error: err.message }) : `${getName(key)}切换失败: ${err.message}`, 2500);
                        }
                        return;
                    } finally {
                        clearProcessing(cbs);
                    }
                    if (!isSnapshotTokenCurrent(opToken)) return;
                    releaseFlag(key, ticket);
                    render('command');
                });
            });
        };

        bindFlag(keyboard, 'computer_use_enabled');
        bindFlag(browser, 'browser_use_enabled');
        bindFlag(userPlugin, 'user_plugin_enabled');

        if (state.globalEventsBound) return;
        state.globalEventsBound = true;

        window.addEventListener('neko-popup-opening', async () => {
            state.popupOpen = true;
            render('popup');
            if (!state.snapshot) {
                await fetchSnapshot().catch(() => render('popup'));
                return;
            }
            // Open popup without waiting, then refresh in background.
            fetchSnapshot().catch(() => { });
        });
        window.addEventListener('neko-popup-closed', () => {
            state.popupOpen = false;
        });
    }

    window.applyAgentStatusSnapshotToUI = (snapshot, meta) => {
        applySnapshot(snapshot, 'ws', meta);
    };
    window.isAgentStatusSnapshotCurrent = (meta) => isSnapshotTokenCurrent(meta);

    window.resetAgentUiForCharacterSwitch = async function resetAgentUiForCharacterSwitch() {
        const resetMasterSeq = ++state.masterOpSeq;
        state.snapshotGeneration += 1;
        state.expectedCharacter = currentCharacterName();
        const resetToken = makeSnapshotToken();
        if (typeof window.releaseComputerUseCapture === 'function') {
            window.releaseComputerUseCapture();
        }
        applyLocalAgentOff('character-switch-local');
        try {
            const snapshot = await fetchSnapshotRaw();
            // 用户已经手动打开喵能力时，不允许切换后的慢刷新覆盖乐观开关状态。
            if (resetMasterSeq === state.masterOpSeq && state.pending.size === 0 && isSnapshotTokenCurrent(resetToken)) {
                applySnapshot(snapshot, 'character-switch-refresh', resetToken);
            }
        } catch (e) {
            if (resetMasterSeq === state.masterOpSeq && state.pending.size === 0 && isSnapshotTokenCurrent(resetToken)) {
                render('character-switch-refresh-failed');
            }
        }
    };

    window.initAgentUiV2 = function initAgentUiV2() {
        const firstInit = !state.inited;
        state.inited = true;
        bindEvents();
        if (state.snapshot) {
            render(firstInit ? 'init-render' : 'rebind');
        }
        fetchSnapshot().catch(() => render(firstInit ? 'init' : 'rebind'));
        return true;
    };
})();
