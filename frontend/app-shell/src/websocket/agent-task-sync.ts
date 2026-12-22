import type { Payload, WebSocketEnvironment } from './types';

export function createAgentTaskSync(
    env: WebSocketEnvironment,
) {
    const { window } = env;

    let _agentTaskReconcileTimer: ReturnType<typeof setInterval> | null = null;
    let _agentTaskReconcileInFlight = false;
    const _agentTaskMissingCounts = new Map();

    const AGENT_TASK_TERMINAL_LINGER_MS = 25000;

    function isStickyTerminalAgentTask(task: Payload) {
        if (window.AgentHUD && typeof window.AgentHUD.isStickyTerminalTask === 'function') {
            return window.AgentHUD.isStickyTerminalTask(task);
        }
        if (!task || typeof task !== 'object') return false;
        if (task.status === 'failed' || task.status === 'blocked') return true;
        if (task.status === 'completed') {
            if (task.familiar && task.familiar.leveled) return true;
            if (task.has_artifacts === true) return true;
        }
        return false;
    }

    function emitAgentTasksUpdated() {
        try {
            var tasks = window._agentTaskMap && typeof window._agentTaskMap.values === 'function'
                ? Array.from(window._agentTaskMap.values())
                : [];
            if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
                window.dispatchEvent(new CustomEvent('neko:agent-tasks-updated', {
                    detail: { tasks: tasks }
                }));
            }
        } catch (_) { /* ignore */ }
    }

    function extractNotificationOutcomeBrief(text: string) {
        if (typeof text !== 'string') return '';
        var clean = text.replace(/\s+/g, ' ').trim();
        if (!clean) return '';
        var firstSentence = clean.split(/[。！？!?\n]/)[0].trim() || clean;
        return firstSentence.length > 48 ? firstSentence.slice(0, 47) + '…' : firstSentence;
    }

    // 刚在悬浮窗里收走的那一件（停下、知道了收走）：common-ui-hud.js 把它记在 window._agentDismissedTaskIds 里
    // （收走的时刻 at、到哪一刻为止 until）。这期间说它已经结束的，是比「停下」的回复晚到的终态推送；
    // 收走后头几秒里说它还在办的（进度推送、任务快照），是收走之前就发出、晚到的旧消息：都不再把它加回来。
    // 过了这几秒还说它在办，是又接着做了（卡住的、结束了的差事都可能被再接起来），照常显示，记录也不再要。
    const AGENT_TASK_DISMISS_STALE_MS = 5000;
    function isLateWordOfDismissedTask(task: Payload) {
        var dismissed = window._agentDismissedTaskIds;
        var id = task && task.id ? String(task.id) : '';
        var entry = id && dismissed ? dismissed.get(id) : null;
        if (!entry) return false;
        var now = Date.now();
        if (!(entry.until > now)) {
            dismissed.delete(id);
            return false;
        }
        var ended = !task.status || ['completed', 'failed', 'cancelled', 'blocked'].indexOf(task.status) !== -1;
        if (ended || now - entry.at < AGENT_TASK_DISMISS_STALE_MS) return true;
        dismissed.delete(id);
        return false;
    }

    function mergeActiveTasksSnapshot(filteredSnapshotTasks: Payload[], curName: string) {
        var prevMap = window._agentTaskMap;
        var now = Date.now();
        var nextMap = new Map<string, Payload>();
        (filteredSnapshotTasks || []).forEach(function (t: Payload) {
            if (t && t.id && !isLateWordOfDismissedTask(t)) nextMap.set(t.id, t);
        });
        if (prevMap && typeof prevMap.forEach === 'function') {
            prevMap.forEach(function (t: Payload, id: string) {
                if (!t || nextMap.has(id)) return;
                if (curName && t.lanlan_name && t.lanlan_name !== curName) return;
                var isTerminal = t.status === 'completed' || t.status === 'failed' || t.status === 'cancelled' || t.status === 'blocked';
                if (!isTerminal) return;
                if (isStickyTerminalAgentTask(t) || (t.terminal_at && (now - t.terminal_at < AGENT_TASK_TERMINAL_LINGER_MS))) {
                    nextMap.set(id, t);
                }
            });
        }
        window._agentTaskMap = nextMap;
        return nextMap;
    }

    function scheduleAgentTaskReconciliation() {
        if (_agentTaskReconcileTimer || !window._agentTaskMap) return;
        // waiting_user (waiting for the user's reply) is still under way;
        // blocked has ended, like failed.
        if (!Array.from(window._agentTaskMap.values()).some(function (task) {
            return task.status === 'running' || task.status === 'queued' || task.status === 'waiting_user';
        })) return;
        _agentTaskReconcileTimer = setInterval(async function () {
            var taskMap = window._agentTaskMap;
            if (!taskMap || !Array.from(taskMap.values()).some(function (task) {
                return task.status === 'running' || task.status === 'queued' || task.status === 'waiting_user';
            })) {
                if (_agentTaskReconcileTimer) clearInterval(_agentTaskReconcileTimer);
                _agentTaskReconcileTimer = null;
                return;
            }
            if (_agentTaskReconcileInFlight) return;
            _agentTaskReconcileInFlight = true;
            // 发请求时每个任务是哪一份：请求在途时连接上又更新过的任务（换成了新的一份），服务端这次答的比它旧。
            var askedWith = new Map(taskMap);
            try {
                var result = await fetch('/api/agent/tasks', { cache: 'no-store' });
                if (!result.ok) return;
                var body: {tasks?: Payload[]} = await result.json();
                if (!body || !Array.isArray(body.tasks)) return;
                // A WebSocket status snapshot may replace the map while the
                // HTTP request is in flight. Reconcile the current map only.
                taskMap = window._agentTaskMap;
                if (!taskMap) return;
                var serverTasks = new Map<string, Payload>(body.tasks.filter(function (task: Payload) {
                    return task && task.id;
                }).map(function (task: Payload) { return [task.id, task]; }));
                var changed = false;
                taskMap.forEach(function (task: Payload, id: string) {
                    if (task.status !== 'running' && task.status !== 'queued' && task.status !== 'waiting_user') {
                        _agentTaskMissingCounts.delete(id);
                        return;
                    }
                    var current = serverTasks.get(id);
                    if (!current) {
                        // The server is authoritative. Allow one successful
                        // poll for registration races, then retire a task whose
                        // terminal event and retained record were both missed.
                        var misses = (_agentTaskMissingCounts.get(id) || 0) + 1;
                        if (misses >= 2) {
                            taskMap.delete(id);
                            _agentTaskMissingCounts.delete(id);
                            changed = true;
                        } else {
                            _agentTaskMissingCounts.set(id, misses);
                        }
                        return;
                    }
                    _agentTaskMissingCounts.delete(id);
                    if (['completed', 'failed', 'cancelled', 'blocked'].indexOf(current.status) === -1) {
                        // 还在办的任务：等不等用户回话、问的是哪条，按服务端的来。问话的推送漏了（连接断过）
                        // 的话，悬浮窗上会一直留着上一条问话。
                        // 请求在途时连接上刚更新过的不动：那边的更新，把正在输入的问话卡换掉会丢掉打到一半的字。
                        if (askedWith.get(id) !== task) return;
                        var askedNow = current.question && current.question.id;
                        var askedHere = task.question && task.question.id;
                        // 它派出去的使魔问的话（挂在它下面）也一样：哪几只在问、各问的是哪条。
                        var askedBelow = function (one: Payload) {
                            return (Array.isArray(one.sub_questions) ? one.sub_questions : []).map(function (item: Payload) {
                                return item && typeof item === 'object' ? item.id + ':' + (item.question && item.question.id) : '';
                            }).join('|');
                        };
                        if (current.status !== task.status || askedNow !== askedHere || askedBelow(current) !== askedBelow(task)) {
                            taskMap.set(id, Object.assign({}, task, current));
                            changed = true;
                        }
                        return;
                    }
                    var terminalAt = Date.now();
                    var terminalTask = Object.assign({}, task, current, { terminal_at: terminalAt });
                    taskMap.set(id, terminalTask);
                    changed = true;
                    if (!window._agentTaskRemoveTimers) window._agentTaskRemoveTimers = new Map();
                    if (window._agentTaskRemoveTimers.has(id)) {
                        clearTimeout(window._agentTaskRemoveTimers.get(id));
                        window._agentTaskRemoveTimers.delete(id);
                    }
                    if (!isStickyTerminalAgentTask(terminalTask)) {
                        window._agentTaskRemoveTimers.set(id, setTimeout(function () {
                            if (window._agentTaskMap.get(id)?.terminal_at === terminalAt) {
                                window._agentTaskMap.delete(id);
                                if (window.AgentHUD && typeof window.AgentHUD.updateAgentTaskHUD === 'function') {
                                    var remaining = Array.from(window._agentTaskMap.values());
                                    window.AgentHUD.updateAgentTaskHUD({
                                        success: true, tasks: remaining, total_count: remaining.length,
                                        running_count: remaining.filter(function (item) { return item.status === 'running' || item.status === 'waiting_user'; }).length,
                                        queued_count: remaining.filter(function (item) { return item.status === 'queued'; }).length,
                                        completed_count: remaining.filter(function (item) { return item.status === 'completed'; }).length,
                                        failed_count: remaining.filter(function (item) { return item.status === 'failed'; }).length,
                                        timestamp: new Date().toISOString()
                                    });
                                } else {
                                    emitAgentTasksUpdated();
                                }
                                if (typeof window.checkAndToggleTaskHUD === 'function') window.checkAndToggleTaskHUD();
                            }
                            window._agentTaskRemoveTimers.delete(id);
                        }, AGENT_TASK_TERMINAL_LINGER_MS));
                    }
                });
                _agentTaskMissingCounts.forEach(function (_count, id) {
                    if (!taskMap.has(id)) _agentTaskMissingCounts.delete(id);
                });
                if (changed) {
                    if (window.AgentHUD && typeof window.AgentHUD.updateAgentTaskHUD === 'function') {
                        var tasks = Array.from(taskMap.values());
                        window.AgentHUD.updateAgentTaskHUD({
                            success: true, tasks: tasks, total_count: tasks.length,
                            running_count: tasks.filter(function (task) { return task.status === 'running' || task.status === 'waiting_user'; }).length,
                            queued_count: tasks.filter(function (task) { return task.status === 'queued'; }).length,
                            completed_count: tasks.filter(function (task) { return task.status === 'completed'; }).length,
                            failed_count: tasks.filter(function (task) { return task.status === 'failed'; }).length,
                            timestamp: new Date().toISOString()
                        });
                    } else {
                        emitAgentTasksUpdated();
                    }
                }
            } catch (_) { /* WebSocket remains primary; retry on the next tick. */ }
            finally { _agentTaskReconcileInFlight = false; }
        }, 5000);
    }

    return {
        mergeActiveTasksSnapshot, scheduleAgentTaskReconciliation, emitAgentTasksUpdated,
        extractNotificationOutcomeBrief, isLateWordOfDismissedTask, isStickyTerminalAgentTask,
        AGENT_TASK_TERMINAL_LINGER_MS,
    };
}
