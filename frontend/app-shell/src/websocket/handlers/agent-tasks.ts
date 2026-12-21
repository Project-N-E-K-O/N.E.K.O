import type { WebSocketServices } from '../services';
import type { Payload, WsHandlers } from '../types';

export function createAgentTasksHandlers(services: WebSocketServices) {
    const { window } = services;
    const { releaseComputerUseCapture, hasComputerUseStream } = services.computerUse;
    const { isGoodbyeUiSuppressed } = services.controls;
    const {
        mergeActiveTasksSnapshot, scheduleAgentTaskReconciliation, emitAgentTasksUpdated,
        extractNotificationOutcomeBrief, isLateWordOfDismissedTask, isStickyTerminalAgentTask,
        AGENT_TASK_TERMINAL_LINGER_MS,
    } = services.agentTasks;
    const { emitAssistantLifecycleEvent } = services.assistant;

    return {
        // -------- expression --------
        expression(response) {
            var avatarController = window.LanLan1;
            var registry = avatarController && avatarController.registered_expressions;
            var fn = registry && registry[response.message];
            if (typeof fn === 'function') {
                fn();
            } else {
                console.warn(window.t('console.unknownExpressionCommand'), response.message);
            }
        },

        // -------- vmc_state_changed --------
        vmc_state_changed(response) {
            // A plugin (or any non-browser client) enabled the backend
            // VMC sender. The browser owns the frame source, so wake it
            // here; syncStatusFromBackend() lazy-loads the real sender,
            // flips __NEKO_VMC_ACTIVE__ and starts its own polling.
            if (response.enabled === true && window.vrmVmcSender
                && typeof window.vrmVmcSender.syncStatusFromBackend === 'function') {
                Promise.resolve(window.vrmVmcSender.syncStatusFromBackend())
                    .catch(function (error) {
                        console.warn('[VMC] backend-enable sync failed:', error);
                    });
            }
        },

        // -------- agent_status_update --------
        agent_status_update(response) {
            var snapshot = response.snapshot || {};
            var snapshotMeta = { sourceCharacter: response.lanlan_name || '' };
            if (typeof window.isAgentStatusSnapshotCurrent === 'function'
                && !window.isAgentStatusSnapshotCurrent(snapshotMeta)) {
                return;
            }
            window._agentStatusSnapshot = snapshot;
            var serverOnline = snapshot.server_online !== false;
            var flags = snapshot.flags || {};
            var pendingComputerUseToggle = window.agent_ui_v2_state
                && window.agent_ui_v2_state.pending
                && window.agent_ui_v2_state.pending.has('computer_use_enabled');
            if (flags.computer_use_enabled === false && !pendingComputerUseToggle
                && hasComputerUseStream()) {
                releaseComputerUseCapture();
            }
            if (!('agent_enabled' in flags) && snapshot.analyzer_enabled !== undefined) {
                flags.agent_enabled = !!snapshot.analyzer_enabled;
            }
            if (window.agentStateMachine && typeof window.agentStateMachine.updateCache === 'function') {
                window.agentStateMachine.updateCache(serverOnline, flags);
            }
            if (typeof window.applyAgentStatusSnapshotToUI === 'function') {
                window.applyAgentStatusSnapshotToUI(snapshot, snapshotMeta);
            }
            try {
                var masterOn = !!flags.agent_enabled;
                if (masterOn && typeof window.startAgentTaskPolling === 'function' && !isGoodbyeUiSuppressed()) {
                    window.startAgentTaskPolling();
                }
                var curName2 = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
                var snapshotTasks = snapshot.active_tasks || [];
                var filteredSnapshotTasks = curName2
                    ? snapshotTasks.filter(function (t: Payload) { return !t.lanlan_name || t.lanlan_name === curName2; })
                    : snapshotTasks;
                mergeActiveTasksSnapshot(filteredSnapshotTasks, curName2);
                scheduleAgentTaskReconciliation();
                var tasks2 = Array.from(window._agentTaskMap.values());
                if (tasks2.length > 0) {
                    if (window.AgentHUD && typeof window.AgentHUD.updateAgentTaskHUD === 'function') {
                        window.AgentHUD.updateAgentTaskHUD({
                            success: true,
                            tasks: tasks2,
                            total_count: tasks2.length,
                            running_count: tasks2.filter(function (t) { return t.status === 'running' || t.status === 'waiting_user'; }).length,
                            queued_count: tasks2.filter(function (t) { return t.status === 'queued'; }).length,
                            completed_count: tasks2.filter(function (t) { return t.status === 'completed'; }).length,
                            failed_count: tasks2.filter(function (t) { return t.status === 'failed'; }).length,
                            timestamp: new Date().toISOString()
                        });
                    } else {
                        emitAgentTasksUpdated();
                    }
                } else {
                    emitAgentTasksUpdated();
                    if (typeof window.checkAndToggleTaskHUD === 'function') {
                        window.checkAndToggleTaskHUD();
                    } else if (window.AgentHUD && typeof window.AgentHUD.hideAgentTaskHUD === 'function') {
                        window.AgentHUD.hideAgentTaskHUD();
                    }
                }
            } catch (_e) { /* ignore */ }
        },

        // -------- avatar_interaction_ack --------
        avatar_interaction_ack(response) {
            emitAssistantLifecycleEvent('neko-avatar-interaction-ack', {
                interactionId: response.interaction_id || '',
                accepted: response.accepted === true,
                reason: response.reason || '',
                turnId: response.turn_id || ''
            });
        },

        // -------- agent_notification --------
        agent_notification(response) {
            var MISSING_NOTIF_SENTINEL = '__NEKO_UI_NOTICE_MISSING__';
            var renderAgentUiNoticePart = function (part: string | Payload): string {
                if (typeof part === 'string') return part;
                if (!part || typeof part !== 'object') return '';
                if (Array.isArray(part.parts)) {
                    return part.parts.map(renderAgentUiNoticePart).join(typeof part.joiner === 'string' ? part.joiner : '');
                }
                if (typeof part.key === 'string' && part.key) {
                    var rawParams = part.params && typeof part.params === 'object' ? part.params : null;
                    let resolved: Payload | null = null;
                    if (rawParams) {
                        const params: Payload = {};
                        resolved = params;
                        Object.keys(rawParams).forEach(function (k) {
                            var v = rawParams[k];
                            params[k] = (v && typeof v === 'object') ? renderAgentUiNoticePart(v) : v;
                        });
                    }
                    var translated = '';
                    var arg = resolved ? Object.assign({}, resolved, { defaultValue: MISSING_NOTIF_SENTINEL }) : MISSING_NOTIF_SENTINEL;
                    try {
                        if (typeof window.safeT === 'function') {
                            var fromSafe = window.safeT(part.key, arg);
                            if (typeof fromSafe === 'string' && fromSafe && fromSafe !== part.key && fromSafe !== MISSING_NOTIF_SENTINEL) {
                                translated = fromSafe;
                            }
                        }
                        if (!translated && typeof window.t === 'function') {
                            var fromT = window.t(part.key, resolved || {});
                            if (typeof fromT === 'string' && fromT && fromT !== part.key && fromT !== MISSING_NOTIF_SENTINEL) {
                                translated = fromT;
                            }
                        }
                    } catch (_) { translated = ''; }
                    if (translated) {
                        if (resolved) {
                            const params = resolved;
                            translated = translated.replace(/\{\{([a-zA-Z0-9_]+)\}\}|\{([a-zA-Z0-9_]+)\}/g, function (match, dbl, sgl) {
                                var name = dbl || sgl || '';
                                return Object.prototype.hasOwnProperty.call(params, name)
                                    ? (params[name] == null ? '' : String(params[name]))
                                    : match;
                            });
                        }
                        return translated;
                    }
                    return typeof part.fallback === 'string' ? part.fallback : '';
                }
                return typeof part.fallback === 'string' ? part.fallback : '';
            };
            var notifMsg = typeof response.text === 'string' ? response.text : '';
            if (response.ui_notice && typeof response.ui_notice === 'object') {
                var uiCombined = '';
                if (typeof window.translateUiNotice === 'function') {
                    try {
                        var extNotice = window.translateUiNotice(response.ui_notice);
                        if (typeof extNotice === 'string' && extNotice.trim()) uiCombined = extNotice.trim();
                    } catch (_) { /* fall through */ }
                }
                if (!uiCombined && (typeof window.t === 'function' || typeof window.safeT === 'function')) {
                    var uiBody = Array.isArray(response.ui_notice.parts)
                        ? response.ui_notice.parts.map(renderAgentUiNoticePart).join('')
                        : renderAgentUiNoticePart(response.ui_notice);
                    var uiPrefix = typeof response.ui_notice.prefix_text === 'string' ? response.ui_notice.prefix_text : '';
                    var uiJoiner = typeof response.ui_notice.joiner === 'string' ? response.ui_notice.joiner : '\n\n';
                    uiCombined = uiPrefix && uiBody ? (uiPrefix + uiJoiner + uiBody) : (uiBody || uiPrefix);
                }
                if (uiCombined) notifMsg = uiCombined;
            }
            if (notifMsg) {
                if (typeof window.setFloatingAgentStatus === 'function') window.setFloatingAgentStatus(notifMsg, response.status || 'completed');
                // Nowhere else to be seen (main_server decided that, _hud_notice_source): the task HUD says it too.
                if (response.hud_notice && typeof response.hud_notice === 'object'
                    && window.AgentHUD && typeof window.AgentHUD.showNotice === 'function') {
                    window.AgentHUD.showNotice(response.hud_notice, notifMsg);
                }
                if (typeof window.maybeShowContentFilterModal === 'function') window.maybeShowContentFilterModal(notifMsg);
                if (response.error_message && typeof window.maybeShowContentFilterModal === 'function') {
                    window.maybeShowContentFilterModal(response.error_message);
                }
                // Merge commission-attributed notification summary & structured ui_notice into the task
                // so HUD cards and yarn-ball previews reflect it in the active UI language even after locale switch.
                var notifTaskId = response.task_id || response.commission_id || '';
                if (notifTaskId && window._agentTaskMap && window._agentTaskMap.has(notifTaskId)) {
                    var targetTask = window._agentTaskMap.get(notifTaskId);
                    var rawRespBrief = typeof response.outcome_brief === 'string' ? response.outcome_brief.trim() : '';
                    var brief = rawRespBrief || extractNotificationOutcomeBrief(notifMsg);
                    var hasNoticeObj = Boolean(response.ui_notice && typeof response.ui_notice === 'object');
                    var needsBrief = Boolean(targetTask && brief && !(typeof targetTask.outcome_brief === 'string' && targetTask.outcome_brief.trim()));
                    var needsNotice = Boolean(targetTask && hasNoticeObj && !targetTask.ui_notice);
                    if (targetTask && (needsBrief || needsNotice)) {
                        var taskPatch: Payload = {};
                        if (needsBrief) taskPatch.outcome_brief = brief;
                        if (needsNotice) {
                            var hudNotice = Object.assign({}, response.ui_notice);
                            if (typeof hudNotice.prefix_text === 'string' && hudNotice.prefix_text.trim()) {
                                delete hudNotice.prefix_text;
                                delete hudNotice.joiner;
                                hudNotice.has_prefix = true;
                            } else {
                                delete hudNotice.prefix_text;
                            }
                            taskPatch.ui_notice = hudNotice;
                        }
                        var updatedTarget = Object.assign({}, targetTask, taskPatch);
                        window._agentTaskMap.set(notifTaskId, updatedTarget);
                        var mergedTasks = Array.from(window._agentTaskMap.values());
                        if (window.AgentHUD && typeof window.AgentHUD.updateAgentTaskHUD === 'function') {
                            window.AgentHUD.updateAgentTaskHUD({
                                success: true,
                                tasks: mergedTasks,
                                total_count: mergedTasks.length,
                                running_count: mergedTasks.filter(function (t) { return t.status === 'running' || t.status === 'waiting_user'; }).length,
                                queued_count: mergedTasks.filter(function (t) { return t.status === 'queued'; }).length,
                                completed_count: mergedTasks.filter(function (t) { return t.status === 'completed'; }).length,
                                failed_count: mergedTasks.filter(function (t) { return t.status === 'failed'; }).length,
                                timestamp: new Date().toISOString()
                            });
                        } else {
                            emitAgentTasksUpdated();
                        }
                    }
                }
            }
        },

        // -------- agent_task_update --------
        agent_task_update(response) {
            try {
                if (!window._agentTaskMap) window._agentTaskMap = new Map();
                if (!window._agentTaskRemoveTimers) window._agentTaskRemoveTimers = new Map();
                var task = response.task || {};
                // 刚在悬浮窗里收走的那一件：晚到的旧消息不再把它加回来（见 isLateWordOfDismissedTask）
                if (isLateWordOfDismissedTask(task)) task = {};
                if (task.id) {
                    var existing = window._agentTaskMap.get(task.id);
                    var merged = existing ? Object.assign({}, existing, task) : task;
                    if (existing && existing.params && typeof task.params === 'undefined') {
                        merged.params = existing.params;
                    }
                    var isTerminal = ['completed', 'failed', 'cancelled', 'blocked'].indexOf(task.status) !== -1;
                    if (isTerminal) {
                        if (!existing || ['completed', 'failed', 'cancelled', 'blocked'].indexOf(existing.status) === -1 || !merged.terminal_at) {
                            merged.terminal_at = Date.now();
                        }
                        if (task.ui_notice === null) {
                            delete merged.ui_notice;
                        }
                    } else {
                        delete merged.ui_notice;
                        delete merged.terminal_at;
                    }
                    window._agentTaskMap.set(task.id, merged);
                    if (isTerminal) {
                        if (window._agentTaskRemoveTimers.has(task.id)) {
                            clearTimeout(window._agentTaskRemoveTimers.get(task.id));
                            window._agentTaskRemoveTimers.delete(task.id);
                        }
                        if (!isStickyTerminalAgentTask(merged)) {
                            window._agentTaskRemoveTimers.set(task.id, setTimeout(function () {
                                var current = window._agentTaskMap.get(task.id);
                                if (current && ['completed', 'failed', 'cancelled', 'blocked'].indexOf(current.status) !== -1) {
                                    window._agentTaskMap.delete(task.id);
                                }
                                window._agentTaskRemoveTimers.delete(task.id);
                                var remaining = Array.from(window._agentTaskMap.values());
                                if (window.AgentHUD && typeof window.AgentHUD.updateAgentTaskHUD === 'function') {
                                    window.AgentHUD.updateAgentTaskHUD({
                                        success: true, tasks: remaining,
                                        total_count: remaining.length,
                                        running_count: remaining.filter(function (t) { return t.status === 'running' || t.status === 'waiting_user'; }).length,
                                        queued_count: remaining.filter(function (t) { return t.status === 'queued'; }).length,
                                        completed_count: remaining.filter(function (t) { return t.status === 'completed'; }).length,
                                        failed_count: remaining.filter(function (t) { return t.status === 'failed'; }).length,
                                        timestamp: new Date().toISOString()
                                    });
                                } else {
                                    emitAgentTasksUpdated();
                                }
                            }, AGENT_TASK_TERMINAL_LINGER_MS));
                        }
                    } else if (window._agentTaskRemoveTimers.has(task.id)) {
                        clearTimeout(window._agentTaskRemoveTimers.get(task.id));
                        window._agentTaskRemoveTimers.delete(task.id);
                    }
                }
                var tasks3 = Array.from(window._agentTaskMap.values());
                scheduleAgentTaskReconciliation();
                var hasRunning2 = tasks3.some(function (t) { return t.status === 'running' || t.status === 'queued' || t.status === 'waiting_user'; });
                if (tasks3.length > 0 && window.AgentHUD) {
                    if (typeof window.AgentHUD.showAgentTaskHUD === 'function') {
                        window.AgentHUD.showAgentTaskHUD();
                    }
                    if (hasRunning2 && !window._agentTaskTimeUpdateInterval && !isGoodbyeUiSuppressed()) {
                        window._agentTaskTimeUpdateInterval = setInterval(function () {
                            if (typeof window.updateTaskRunningTimes === 'function') window.updateTaskRunningTimes();
                        }, 1000);
                    }
                }
                if (window.AgentHUD && typeof window.AgentHUD.updateAgentTaskHUD === 'function') {
                    window.AgentHUD.updateAgentTaskHUD({
                        success: true,
                        tasks: tasks3,
                        total_count: tasks3.length,
                        running_count: tasks3.filter(function (t) { return t.status === 'running' || t.status === 'waiting_user'; }).length,
                        queued_count: tasks3.filter(function (t) { return t.status === 'queued'; }).length,
                        completed_count: tasks3.filter(function (t) { return t.status === 'completed'; }).length,
                        failed_count: tasks3.filter(function (t) { return t.status === 'failed'; }).length,
                        timestamp: new Date().toISOString()
                    });
                } else {
                    emitAgentTasksUpdated();
                }
                if (task && task.status === 'failed') {
                    var errMsg = task.error || task.reason || '';
                    if (errMsg) {
                        if (typeof window.maybeShowContentFilterModal === 'function') window.maybeShowContentFilterModal(errMsg);
                    }
                }
            } catch (e) {
                console.warn('[App] 处理 agent_task_update 失败:', e);
            }
        },

        // -------- agent_builtin_activity --------
        // 使魔开始 / 停止使用键鼠或浏览器。页面自己不画横幅：只把事件原样
        // 交出去，桌面壳（N.E.K.O.-PC）据此盖横幅、接 Esc 叫停。
        // 契约见 docs/design/nekopower-rewrite.md 11.8 节。
        agent_builtin_activity(response) {
            try {
                var activity = response.activity || {};
                if (!window._agentBuiltinActivity) window._agentBuiltinActivity = {};
                if (!window._agentBuiltinActivities) window._agentBuiltinActivities = Object.create(null);
                if (!window._agentBuiltinActivitySeen) window._agentBuiltinActivitySeen = Object.create(null);
                if (activity.group) {
                    if (activity.commission_id != null) {
                        window._agentBuiltinActivitySeen[activity.group + '\0' + String(activity.commission_id)] = true;
                    } else {
                        window._agentBuiltinActivitySeen[activity.group] = true;
                    }
                    if (activity.group === 'browser') {
                        var groupActivities = window._agentBuiltinActivities[activity.group];
                        if (!groupActivities) {
                            groupActivities = Object.create(null);
                            window._agentBuiltinActivities[activity.group] = groupActivities;
                        }
                        if (activity.state === 'started') {
                            if (activity.commission_id != null) {
                                groupActivities[activity.commission_id] = activity;
                            }
                            window._agentBuiltinActivity[activity.group] = activity;
                        } else {
                            if (activity.commission_id != null) {
                                delete groupActivities[activity.commission_id];
                            } else {
                                groupActivities = Object.create(null);
                                window._agentBuiltinActivities[activity.group] = groupActivities;
                            }
                            var remainingIds = Object.keys(groupActivities);
                            if (remainingIds.length > 0) {
                                window._agentBuiltinActivity[activity.group] = groupActivities[remainingIds[remainingIds.length - 1]];
                            } else {
                                delete window._agentBuiltinActivities[activity.group];
                                var keptBrowserActivity = window._agentBuiltinActivity[activity.group];
                                if (!keptBrowserActivity || activity.commission_id == null
                                    || keptBrowserActivity.commission_id === activity.commission_id) {
                                    delete window._agentBuiltinActivity[activity.group];
                                }
                            }
                        }
                    } else if (activity.state === 'started') {
                        window._agentBuiltinActivity[activity.group] = activity;
                    } else {
                        // 上一个任务的「结束」可能比下一个任务的「开始」晚到：
                        // 只清它自己那条，别把正在用这一组的任务清掉。
                        var keptActivity = window._agentBuiltinActivity[activity.group];
                        if (!keptActivity || activity.commission_id == null
                            || keptActivity.commission_id === activity.commission_id) {
                            delete window._agentBuiltinActivity[activity.group];
                        }
                    }
                }
                window.dispatchEvent(new CustomEvent('neko-agent-builtin-activity', { detail: activity }));
            } catch (e) {
                console.warn('[App] 处理 agent_builtin_activity 失败:', e);
            }
        },
    } satisfies WsHandlers;
}
