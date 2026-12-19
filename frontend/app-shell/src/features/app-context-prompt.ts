/**
 * app-context-prompt.js — 「情境弹窗」
 *
 * 后端活动 tracker 检测到用户「进入」游戏/娱乐 或「进入」专注工作时，经 WebSocket
 * 推 { type:'activity_context_prompt', context:'play'|'work' }；app-websocket.js 把它
 * 转给本模块的 handle()。
 *
 * 本模块只负责「要不要弹 + 弹什么 + 用户选了之后改哪个设置」：
 *   - 对所有用户生效（原 A/B 实验组 vision_chat_default_off 的机制已合并进 main）；
 *   - activityContextPromptEnabled 可持久关闭两类提示，不改变主动搭话或屏幕来源；
 *     设置里的开关和弹窗里的「不再提醒」改的是同一个值，拦截只在前端做；
 *   - 每个 app 会话每类（play / work）最多弹一次（模块级标志，刷新页面即新会话）；
 *   - play（游戏/娱乐）→ 问要不要开启主动搭话里的「屏幕分享来源」；
 *   - work（专注工作）→ 问要不要关掉「屏幕分享来源」避嫌（不动搭话频率，尊重用户原设定）。
 *
 * 这里说的「屏幕分享」全部指 proactiveVisionChatEnabled（主动搭话的屏幕来源），不是
 * 隐私模式（proactiveVisionEnabled）。后端只在隐私模式关时才会推送，所以无需在此再判隐私。
 *
 * 时序：handle() 要读合并后的 proactiveVisionChatEnabled 才能判断「还有没有可改的」，
 * 故在 settings 合并完成前先把事件按类暂存，等 app-settings.js 广播
 * neko:telemetry-branch-resolved（settings 已合并就绪的信号）后再重放。
 *
 * 依赖: app-state.js (window.appState)、common_dialogs.js (window.showDecisionPrompt)、
 *       app-settings.js (window.saveNEKOSettings)、app-settings 广播的
 *       neko:telemetry-branch-resolved 事件。
 */
import type { PromptWindow } from './prompt-types';

type ActivityContext = 'play' | 'work';
type Flag = 'proactiveVisionChatEnabled' | 'proactiveChatEnabled' | 'activityContextPromptEnabled';
type ContextFlags = Partial<Record<Flag, boolean>>;
type ContextEvent = Event & { detail?: { action?: string; source?: string; active?: boolean; locked?: boolean } };

declare const window: Window & PromptWindow & ContextFlags & {
    nekoTelemetryBranch?: string;
    saveNEKOSettings?: () => void;
    appProactive?: { scheduleProactiveChat?: () => void };
    scheduleProactiveChat?: () => void;
    acquireProactiveVisionAfterUserEnable?: () => unknown;
    appContextPrompt?: { handle(context: unknown): Promise<void>; syncSetting(): void };
};

export function init(): void {
    'use strict';

    const S = window.appState || {};

    // 每会话每类去重：弹过（无论用户选了什么、甚至直接关掉）就不再弹同类。
    let _shownPlay = false;
    let _shownWork = false;
    // 同一时刻只允许一个情境弹窗，避免两类信号叠出两个 modal。
    let _promptOpen = false;
    // 情境弹窗可能已经进入 common_dialogs 的全局队列，甚至已经显示；小游戏
    // opened 事件到达时需要能取消这一条，而不影响队列里的其它类型弹窗。
    let _activeContext: ActivityContext | '' = '';
    let _activePromptOverlay: HTMLElement | null = null;
    let _activePromptResolved = false;
    let _cancelActivePrompt = false;
    // settings 还没决议就绪时收到的事件先按类别暂存，等 branch 决议后逐类重放。
    // 后端这条信号是「进入态」一次性推送、不会自动重发；GET 慢时若直接丢，
    // 本会话就再也看不到这次弹窗了。按类别存（而非单槽）避免决议前先后收到
    // play + work 时只剩最后一个、另一类被吞——与「每会话每类一次」语义保持一致。
    const _pendingContexts = new Set<ActivityContext>();
    let _pendingGeneration = 0;

    // 读 flag 当前值：优先 window 镜像，回退 appState。
    function _flag(name: Flag) {
        if (typeof window[name] !== 'undefined') return !!window[name];
        return !!(S && S[name]);
    }

    // 写 flag：window 镜像 + appState 双写，保持与 saveSettings/调度器一致。
    function _setFlag(name: Flag, value: boolean) {
        const v = !!value;
        window[name] = v;
        if (S) S[name] = v;
    }

    function tr(key: string, fallback: string) {
        try {
            if (typeof window.t === 'function') {
                const v = window.t(key);
                if (v && v !== key) return v;
            }
        } catch (_) { /* i18n 不可用就用兜底中文 */ }
        return fallback;
    }

    function _persistAndReschedule() {
        try {
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
        } catch (e) {
            console.warn('[context-prompt] saveNEKOSettings 失败:', e);
        }
        try {
            const scheduler = (window.appProactive && typeof window.appProactive.scheduleProactiveChat === 'function')
                ? window.appProactive.scheduleProactiveChat
                : (typeof window.scheduleProactiveChat === 'function' ? window.scheduleProactiveChat : null);
            if (scheduler) scheduler();
        } catch (e) {
            console.warn('[context-prompt] 重新调度主动搭话失败:', e);
        }
    }

    // 已经没什么可改的就别弹：play 时屏幕分享已开且主动搭话已开 / work 时屏幕分享已关。
    function _isActionable(context: ActivityContext) {
        const visionChatOn = _flag('proactiveVisionChatEnabled');
        if (context === 'play') {
            return !(_flag('proactiveChatEnabled') && visionChatOn);
        }
        // work
        return visionChatOn;
    }

    function _buildConfig(context: ActivityContext) {
        if (context === 'play') {
            return {
                title: tr('contextPrompt.play.title', '要不要我陪你一起看屏幕？'),
                message: tr('contextPrompt.play.message',
                    '你在打游戏 / 看番呢，我可以开启主动搭话里的屏幕分享，跟着你眼前的画面一起聊、一起吐槽。要开吗？'),
                accept: tr('contextPrompt.play.accept', '好呀，开启'),
                decline: tr('contextPrompt.play.decline', '先不用'),
            };
        }
        return {
            title: tr('contextPrompt.work.title', '要不要我安静点、别看屏幕？'),
            message: tr('contextPrompt.work.message',
                '看你在专注工作，我可以关掉主动搭话里的屏幕分享来源，免得打扰你、也避避窥屏的嫌。要关吗？'),
            accept: tr('contextPrompt.work.accept', '好，关掉屏幕分享'),
            decline: tr('contextPrompt.work.decline', '不用，继续'),
        };
    }

    function _apply(context: ActivityContext) {
        if (context === 'play') {
            // 开启主动搭话里的屏幕分享来源；若主动搭话总开关没开，一并打开。
            _setFlag('proactiveChatEnabled', true);
            _setFlag('proactiveVisionChatEnabled', true);
        } else {
            // 只关屏幕分享来源，避嫌；搭话频率 / 其它来源 / 隐私模式都不动。
            _setFlag('proactiveVisionChatEnabled', false);
        }
        _persistAndReschedule();
        // Accepting "watch the screen with me" is a click: acquire the screen
        // stream now (after the save, the gate reads saved settings), since
        // later captures never show a picker.
        if (context === 'play' && typeof window.acquireProactiveVisionAfterUserEnable === 'function') {
            try {
                window.acquireProactiveVisionAfterUserEnable();
            } catch (e) {
                console.warn('[context-prompt] 获取屏幕流失败:', e);
            }
        }
    }

    function _markShown(context: ActivityContext) {
        if (context === 'play') _shownPlay = true; else _shownWork = true;
    }

    function _dismissActiveContextPromptForGameRoute() {
        // 内置小游戏不属于活动情境提示场景。丢掉尚未重放的信号，并把 play
        // 记作已处理，避免游戏结束后把"检测到外部游戏"的过期提示补弹。
        _pendingContexts.clear();
        _shownPlay = true;
        if (!_activeContext) return;
        _markShown(_activeContext);

        // 若 prompt 还排在 common_dialogs 队列中，onShown 会在真正显示的第一帧
        // 立即 dismiss；若已经显示，则现在直接点击其遮罩，走配置里的 decline。
        _cancelActivePrompt = true;
        if (_activePromptOverlay && typeof _activePromptOverlay.click === 'function') {
            _activePromptOverlay.click();
        }
    }

    function _dismissActiveContextPromptForGoodbye() {
        // 请她离开模式开启时，所有主动搭话已静默，弹窗无意义。
        _pendingContexts.clear();
        if (!_activeContext) return;
        _markShown(_activeContext);

        _cancelActivePrompt = true;
        if (_activePromptOverlay && typeof _activePromptOverlay.click === 'function') {
            _activePromptOverlay.click();
        }
    }

    function _isGoodbyeActive() {
        return !!(window.__nekoGoodbyeSilentState && window.__nekoGoodbyeSilentState.active);
    }

    // 教程抑制期间，十个主动搭话键保持用户真值、但功能整体暂停：此时弹
    // modal 会压在导览/接管面上干扰交互。抑制期不弹、信号暂存，全部释放边
    // （controller end / 头像层模型恢复完成 / click-guide / director
    // fallback）后重放。
    // 按来源引用计数跟踪抑制状态（detail.source 缺省视为单例来源）：
    // 多源叠加时（如 fallback 环境下 director 与头像层各自派发），
    // 某一来源先释放不得提前放开闸门——petal 过渡里头像层先于 director
    // 释放，单布尔标志会让延迟的 modal 在仍在运行的导览上重放。
    // 事件标志同时兜住 controller 缺失的环境：director fallback 只派发
    // 事件、没有 isActive 可查（与 app-proactive 的
    // _homeTutorialFeatureSuppressedByEvent 同一模式）。
    const _tutorialSuppressionSources = new Set();

    function _isHomeTutorialSuppressing() {
        try {
            if (_tutorialSuppressionSources.size > 0) return true;
            if (window.isNekoClickGuideActive === true) return true;
            const controller = window.NekoHomeTutorialFeatureController;
            if (controller && typeof controller.isActive === 'function' && controller.isActive()) {
                return true;
            }
            // 头像重载层单独抑制（feature controller begin 之前 / end 之后的
            // 模型恢复窗口）同样不接受新改动。
            const manager = window.universalTutorialManager;
            const reloadController = manager ? manager._tutorialAvatarReloadController : null;
            if (reloadController
                && typeof reloadController.isProactiveRuntimeHeld === 'function'
                && reloadController.isProactiveRuntimeHeld()) {
                return true;
            }
            // 各抑制层的 active:false 事件可能早于 teardown 清 isInTutorial/
            // isTutorialRunning 到达：最终交互锁未放时也不弹，等
            // neko:home-tutorial-lock-changed(locked:false) 的二次重放。
            return typeof window.isNekoHomeTutorialInteractionLocked === 'function'
                && window.isNekoHomeTutorialInteractionLocked() === true;
        } catch (_) {
            return false;
        }
    }

    function _deferActiveContextPromptForTutorial() {
        // 抑制开始时撤回尚未作答的弹窗并重新入队；已决定、只剩淡出的
        // 弹窗仍算本会话已处理，不重新提问。
        const context = _activeContext;
        if (!context || _activePromptResolved || _cancelActivePrompt || !_isEnabled()) return;
        if (context === 'play') _shownPlay = false;
        else if (context === 'work') _shownWork = false;
        _pendingContexts.add(context);
        _cancelActivePrompt = true;
        if (_activePromptOverlay && typeof _activePromptOverlay.click === 'function') {
            _activePromptOverlay.click();
        }
    }

    function _isEnabled() {
        const value = typeof window.activityContextPromptEnabled !== 'undefined'
            ? window.activityContextPromptEnabled : S.activityContextPromptEnabled;
        return value !== false;
    }

    // "Don't remind me" in the dialog: the same switch as in the proactive chat
    // settings. Screen sharing and proactive chat stay as they are; only the
    // two suggestion dialogs stop. Saving also syncs other windows.
    function _disableFromPrompt() {
        _setFlag('activityContextPromptEnabled', false);
        try {
            if (typeof window.saveNEKOSettings === 'function') {
                window.saveNEKOSettings();
            }
        } catch (e) {
            console.warn('[context-prompt] saveNEKOSettings 失败:', e);
        }
        syncSetting();
    }

    function syncSetting() {
        if (_isEnabled()) return;
        _pendingGeneration += 1;
        _pendingContexts.clear();
        if (!_activeContext) return;
        _cancelActivePrompt = true;
        if (_activePromptOverlay && typeof _activePromptOverlay.click === 'function') {
            _activePromptOverlay.click();
        }
    }

    async function handle(context: unknown) {
        if (context !== 'play' && context !== 'work') return;
        if (S.gameRouteActive) {
            _markShown(context);
            _pendingContexts.delete(context);
            return;
        }
        // 请她离开模式：所有主动搭话已静默，弹窗无意义
        if (window.__nekoGoodbyeSilentState && window.__nekoGoodbyeSilentState.active) return;
        // settings 还没合并就绪（branch 未决议，nekoTelemetryBranch 为 undefined）：暂存
        // 这次事件，等 neko:telemetry-branch-resolved 再重放。不能直接丢——后端一次性推送
        // 不会重发。GET 失败时 branch 永远 undefined、该事件也永不重放，等于 fail-closed
        // （settings 没就绪宁可漏弹，避免拿首启默认值误判 _isActionable）。
        if (typeof window.nekoTelemetryBranch === 'undefined') {
            _pendingContexts.add(context);
            return;
        }
        // Checked only once settings are merged: before that the value may be
        // a stale local copy that the server is about to replace. Checked
        // before tutorial buffering, so a signal that arrives while the switch
        // is off is dropped, not replayed after a later re-enable.
        if (!_isEnabled()) { syncSetting(); return; }
        // 教程抑制期间：暂存信号（不标已弹），收口后由 active:false 事件重放。
        if (_isHomeTutorialSuppressing()) {
            _pendingContexts.add(context);
            return;
        }
        if (typeof window.showDecisionPrompt !== 'function') return;
        // 已有弹窗开着：暂存这次，等当前弹窗关掉（finally 里 drain）再重放，别直接丢
        // ——否则用户开着 play 弹窗时切到工作，work 信号会被吞且不再重试。同类重复入
        // Set 自动去重，重放时 _shownX 也会拦掉已弹过的。
        if (_promptOpen) {
            _pendingContexts.add(context);
            return;
        }
        if (context === 'play' && _shownPlay) return;
        if (context === 'work' && _shownWork) return;
        if (!_isActionable(context)) {
            // 没可改的也算这类「处理过」，本会话不再就同类打扰。
            _markShown(context);
            return;
        }

        // 先置去重 + 开窗标志：即便用户直接关掉弹窗，本会话也不再弹同类。
        _markShown(context);
        _promptOpen = true;
        _activeContext = context;
        _activePromptOverlay = null;
        _activePromptResolved = false;
        _cancelActivePrompt = false;

        const cfg = _buildConfig(context);
        try {
            const decision = await window.showDecisionPrompt({
                title: cfg.title,
                message: cfg.message,
                dismissValue: 'decline',
                closeOnClickOutside: true,
                closeOnEscape: true,
                buttons: [
                    { value: 'never', text: tr('contextPrompt.never', '不再提醒'), variant: 'secondary' },
                    { value: 'decline', text: cfg.decline, variant: 'secondary' },
                    { value: 'accept', text: cfg.accept, variant: 'primary' },
                ],
                onShown: function (modal) {
                    _activePromptOverlay = modal && modal.overlay ? modal.overlay : null;
                    if (_cancelActivePrompt || !_isEnabled() || S.gameRouteActive || _isGoodbyeActive()) {
                        _cancelActivePrompt = true;
                        if (_activePromptOverlay && typeof _activePromptOverlay.click === 'function') {
                            _activePromptOverlay.click();
                        }
                    }
                },
                onResolve: function (_value, modal) {
                    _activePromptResolved = true;
                    if (modal && _activePromptOverlay === modal.overlay) {
                        _activePromptOverlay = null;
                    }
                },
            });
            if (decision === 'never') {
                _disableFromPrompt();
            } else if (decision === 'accept' && !_cancelActivePrompt && _isEnabled()) {
                _apply(context);
            }
        } catch (e) {
            console.warn('[context-prompt] 弹窗失败:', e);
        } finally {
            _promptOpen = false;
            _activeContext = '';
            _activePromptOverlay = null;
            _activePromptResolved = false;
            _cancelActivePrompt = false;
            // 弹窗开着期间攒下的另一类 context，关窗后接着重放。
            _drainPending();
        }
    }

    // 串行重放暂存的 context。两处会攒 pending：①branch 未决议时收到的事件；②已有
    // 弹窗开着时收到的事件。两种都靠这里重放。必须串行 await——handle() 开窗时置
    // _promptOpen=true 并在 modal 上挂起，若并发触发第二个 ctx 会撞 _promptOpen 早退被
    // 永久丢弃；逐个 await 让第二个弹窗等第一个关掉再弹。开头先清空 Set，重入安全
    // （重放途中新攒的事件由当前弹窗 finally 再触发一次 drain 接住）。
    function _drainPending() {
        if (_pendingContexts.size === 0) return;
        // Before settings are merged (e.g. a tutorial ends first), keep the
        // signals: the switch value is still a local copy, and
        // neko:telemetry-branch-resolved drains them once it is merged.
        if (typeof window.nekoTelemetryBranch === 'undefined') return;
        const generation = _pendingGeneration;
        const pend = Array.from(_pendingContexts);
        _pendingContexts.clear();
        (async function () {
            for (const ctx of pend) {
                if (generation !== _pendingGeneration || !_isEnabled()) return;
                // 按单个 ctx 隔离异常：play/work 是一次性事件，前一个意外抛错不能连累
                // 后一个不被消费（否则那类本会话就丢了）。
                try {
                    await handle(ctx);
                } catch (e) {
                    console.warn('[context-prompt] 重放暂存事件失败:', ctx, e);
                }
            }
        })();
    }

    // settings 合并就绪后重放暂存的事件（app-settings.js 在拿到 telemetryBranch 后广播）。
    // 此时 window.nekoTelemetryBranch 已就绪、proactiveVisionChatEnabled 也已是合并后的值。
    window.addEventListener('neko:telemetry-branch-resolved', _drainPending);
    window.addEventListener('neko-game-window-state-change', function (event: ContextEvent) {
        const detail = event && event.detail ? event.detail : {};
        if (detail.action === 'opened') {
            _dismissActiveContextPromptForGameRoute();
        }
    });
    // 请她离开模式开启时，dismiss 正在显示或排队中的情境弹窗。
    // tryAutoGoodbye() 先派发 live2d-goodbye-click 再确认 isGoodbyeActive()；
    // 激活被拒时会恢复静默状态。延到微任务再检查，避免误杀。
    window.addEventListener('live2d-goodbye-click', function () {
        queueMicrotask(function () {
            if (_isGoodbyeActive()) {
                _dismissActiveContextPromptForGoodbye();
            }
        });
    });
    window.addEventListener('neko:auto-goodbye:state-change', function () {
        if (_isGoodbyeActive()) {
            _dismissActiveContextPromptForGoodbye();
        }
    });
    // 教程抑制开始：撤回展示中的弹窗并重新入队；收口：重放暂存的信号。
    // 按来源登记/注销：某来源的释放只在它是最后一个抑制源时才放开闸门。
    window.addEventListener('neko:home-tutorial-features-suppressed', function (event: ContextEvent) {
        const detail = event && event.detail ? event.detail : {};
        if (detail.active === true) {
            _tutorialSuppressionSources.add(detail.source || 'default');
            _deferActiveContextPromptForTutorial();
        } else if (detail.active === false) {
            _tutorialSuppressionSources.delete(detail.source || 'default');
            if (_tutorialSuppressionSources.size === 0) {
                _drainPending();
            }
        }
    });
    // click-guide（闸门检查的另一教程来源）走自己的事件面：激活时同样撤回
    // 展示中的弹窗（modal 压在导览上会挡住它的交互），解除时重放暂存信号。
    window.addEventListener('neko:click-guide-active', function (event: ContextEvent) {
        const detail = event && event.detail ? event.detail : {};
        if (detail.active === true) {
            _deferActiveContextPromptForTutorial();
        } else if (detail.active === false) {
            _drainPending();
        }
    });

    // 最终交互锁解锁（teardown 清 isInTutorial/isTutorialRunning 时不经任何
    // 抑制层事件）：闸门含交互锁检查，这里补最后一次重放。
    window.addEventListener('neko:home-tutorial-lock-changed', function (event: ContextEvent) {
        const detail = event && event.detail ? event.detail : {};
        if (detail.locked === false) {
            _drainPending();
        }
    });

    window.appContextPrompt = { handle, syncSetting };
}
