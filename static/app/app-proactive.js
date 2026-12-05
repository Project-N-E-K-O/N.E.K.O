/**
 * app-proactive.js — 主动搭话（Proactive Chat）模块
 *
 * 包含：
 *   - syncProactiveFlags (no-op, 由 app-state.js defineProperty 桥接代替)
 *   - hasAnyChatModeEnabled / canTriggerProactively
 *   - scheduleProactiveChat / stopProactiveChatSchedule
 *   - triggerProactiveChat / _showProactiveChatSourceLinks
 *   - resetProactiveChatBackoff
 *   - getAvailablePersonalPlatforms
 *   - sendOneProactiveVisionFrame
 *   - startProactiveVisionDuringSpeech / stopProactiveVisionDuringSpeech
 *   - captureProactiveChatScreenshot / acquireProactiveVisionStream / releaseProactiveVisionStream
 *   - isWindowsOS (helper)
 *   - captureCanvasFrame / captureFrameFromStream / acquireOrReuseCachedStream (screen-capture helpers)
 *   - fetchBackendScreenshot / scheduleScreenCaptureIdleCheck (screen-capture helpers)
 */
(function () {
    'use strict';

    const mod = {};
    const S = window.appState;
    const C = window.appConst;
    const NEW_USER_ICEBREAKER_STORAGE_KEY = 'neko.new_user_icebreaker.v1';
    const NEW_USER_ICEBREAKER_BLOCKING_WINDOW_MS = 2 * 60 * 60 * 1000;
    const MEME_LOAD_FAILED_STICKER_URL = '/static/icons/meme-image-load-failed-sticker.png';

    function isMusicOccupiedNow() {
        if (window.nekoMusicRecommendations && typeof window.nekoMusicRecommendations.hasPending === 'function'
            && window.nekoMusicRecommendations.hasPending()) return true;
        if (typeof window.isMusicOccupied === 'function') return window.isMusicOccupied();
        return ((typeof window.isMusicPlaying === 'function') && window.isMusicPlaying())
            || ((typeof window.isMusicPending === 'function') && window.isMusicPending())
            || ((typeof window.isRemoteMusicActive === 'function') && window.isRemoteMusicActive());
    }

    function getDesktopProvider() {
        return typeof window.getDesktopCaptureProvider === 'function'
            ? window.getDesktopCaptureProvider()
            : null;
    }

    // ======================== proactive leader election ========================
    //
    // 背景：index.html（Pet 主窗口）和 chat.html（聊天浮窗）共用 app-proactive.js，
    // 各自跑 setTimeout 调度，会同时发 /api/proactive_chat 请求 / 推屏幕帧。
    // 后端把它们当两次独立请求处理，结果双倍 LLM 调用、双倍音乐推荐、双倍 vision 帧。
    //
    // 约定：Pet (index.html) 为主，chat.html 为从。同时存活时只有 Pet 跑调度；
    // Pet 关闭后 chat.html 通过 TTL 自动接班。
    //
    // 协议：广播 'neko_proactive_leader'。每 5s 心跳，15s TTL。
    // rank 越小越优先：Pet=0, chat.html=1, 其它页面=99（不参与）。
    //
    const PROACTIVE_LEADER_CHANNEL = 'neko_proactive_leader';
    const PROACTIVE_LEADER_HEARTBEAT_MS = 5000;
    const PROACTIVE_LEADER_TTL_MS = 15000;
    const PROACTIVE_LEADER_RECHECK_MS = 8000; // 非 leader 的自检周期
    // 打字时下次搭话距最后一次聚焦/输入至少留这么久；剩余时间本来更长的不受影响。
    const PROACTIVE_CHAT_INPUT_MIN_DELAY_MS = 30000;
    // 定时器可能略早于截止时间触发。这个余量内视为同一窗口已经结束，避免聚焦状态下多等一轮。
    const PROACTIVE_CHAT_INPUT_SLOWDOWN_SLACK_MS = 250;

    const PROACTIVE_SELF_ID = (Date.now().toString(36) + Math.random().toString(36).slice(2, 10));

    function _isElectronFullChatHost(path) {
        const normalizedPath = path || '';
        if (normalizedPath !== '/chat_full' && normalizedPath !== '/chat_full/') return false;
        const body = document.body;
        return !!(
            body &&
            body.classList &&
            body.classList.contains('neko-electron-runtime') &&
            body.getAttribute('data-chat-host-kind') === 'full'
        );
    }

    function _computeSelfRank() {
        try {
            const path = (window.location && window.location.pathname) || '';
            // Electron full chat 使用独立 session，只显示/控制同步过来的聊天与播放器。
            // Web /chat_full 没有 neko-electron-runtime，仍需参与 proactive leader 选举。
            if (_isElectronFullChatHost(path)) return 99;
            // chat.html 浮窗 → 从节点
            if (path === '/chat') return 1;
            // 不参与 proactive 的页面（model_manager / jukebox / subtitle / agenthud / toast / cookies_login 等）
            // 它们本来就不加载 app-proactive.js，但保险起见显式归类为不参与
            if (
                path === '/model_manager' || path === '/l2d' ||
                path === '/live2d_parameter_editor' || path === '/jukebox' ||
                path === '/jukebox/manager' || path === '/subtitle' ||
                path === '/agenthud' || path === '/toast'
            ) return 99;
            // 其它（/、/{lanlan_name}）一律视为 Pet 主窗口
            return 0;
        } catch (_) {
            return 0;
        }
    }
    const PROACTIVE_SELF_RANK = _computeSelfRank();

    // peer_id -> { rank, expireAt }
    const _proactivePeers = new Map();
    let _proactiveLeaderChannel = null;
    let _proactiveLeaderHeartbeatTimer = null;
    let _wasLeaderLastTick = null; // 用于 leader 状态切换时主动 reschedule
    let _chatInputSlowdownUntil = 0;
    const _homeTutorialSuppressionSources = new Set();

    // ======================== 没人回应时逐步停下 ========================
    //
    // owner 2026-12-05 定的方向：主动搭话连续没人回应时先拉长间隔，再没人回应就停下，
    // 用户一有动静就恢复到初始节奏。「没人回应」指两次主动搭话之间用户没有发过消息
    // （文字或语音）。只数后端真的说出来的那几次（响应 success 且 action === 'chat'）；
    // 让路、跳过、409/403、系统非活动、没发出去的请求都不算。
    //
    // 下面三个数是默认值，owner 可以直接改。沙箱 tests/nekobox/frontend/proactive.py
    // 照着页面写了同一套节奏，改这里要同步改那里。
    //   - 连续 SLOWDOWN_AFTER 次没人回应之后，之后每次的等待翻倍（乘在原有退避上：
    //     第 6 次之前 ×2，第 7 次之前 ×4，第 8 次之前 ×8）；
    //   - 连续 STOP_COUNT 次没人回应就停下，不再请求；
    //   - 或者从第一次没人回应起累计 STOP_MS：下一次请求会落在这条线之后，也停下。
    //     基础间隔本来就在 30 分钟上下（设置里最长 60 分钟），或者退避已经爬到 30 分钟以上时，
    //     说出一句没人回，下一次就落在线外，于是说一句就停；用户有动静后从初始节奏恢复。
    //     这是「累计 30 分钟没人回应就停」的直接结果，有意保留。
    //
    // 只管文字模式的定时器（含屏幕专注态的固定间隔）。语音通话本来就有
    // 「连续 10 次无回复就停」，这里不动它。
    //
    // 「有动静」：发消息（resetProactiveChatBackoff 的各个调用点：发文字、语音转写、
    // 开关麦、结束会话、改搭话设置、从告别状态回来）；在 NEKO 的窗口里按键、点按、
    // 滚轮、触摸；窗口有焦点时移动鼠标；窗口拿到焦点或在有焦点时重新可见。只认浏览器
    // 自己产生的事件（isTrusted），页面脚本派发的不算。动静只清计数、取消已经拉长的
    // 那一次等待，不动原有的退避级别；从「停下」恢复时才回到初始节奏（级别 0）。
    // 这样人在旁边偶尔碰一下窗口时，节奏和改之前一样，不会比原来说得更多。
    //
    // 多窗口：定时器只在 leader 窗口跑（见上面的主备选举），计数也只由 leader 累加。
    // 每个窗口都留一份计数的副本：leader 每次改动都广播一次，心跳里也带着；
    // 别的窗口的动静和发消息通过同一个频道送到 leader。leader 换人（Pet 关掉、
    // chat.html 接班，或 Pet 重新打开）时，新 leader 用手里最新的那份接着算，
    // 已经停下的不会因为换了窗口又开始发。计数只在内存里：只开着一个窗口时页面重新加载
    // （比如后端下发重载）会从零开始，最多再说一轮。
    var PROACTIVE_UNANSWERED_SLOWDOWN_AFTER = 5;
    var PROACTIVE_UNANSWERED_STOP_COUNT = 8;
    var PROACTIVE_UNANSWERED_STOP_MS = 30 * 60 * 1000;

    // count：连续没人回应的次数；since：其中第一次的时间；stopped：已停下；
    // at：最后一次改动的时间，多窗口之间按它取最新的那份。
    var _unanswered = { count: 0, since: 0, stopped: false, at: 0 };
    // 最近一次 triggerProactiveChat（文字模式）后端是否真的说了话。
    var _lastTextProactiveDelivered = false;

    function _unansweredSnapshot() {
        return {
            count: _unanswered.count,
            since: _unanswered.since,
            stopped: _unanswered.stopped,
            at: _unanswered.at
        };
    }
    mod._getUnansweredState = _unansweredSnapshot;

    function _unansweredDelayMultiplier() {
        var over = _unanswered.count - PROACTIVE_UNANSWERED_SLOWDOWN_AFTER;
        return over >= 0 ? Math.pow(2, over + 1) : 1;
    }

    // 从第一次没人回应起，到 at 这一刻是否已经满了 STOP_MS。
    function _unansweredTimeIsUp(at) {
        return _unanswered.count > 0 && at - _unanswered.since >= PROACTIVE_UNANSWERED_STOP_MS;
    }

    // 每次改动的时间戳都比上一次大，哪怕在同一毫秒里（说出一句和随后的停下常常就是），
    // 别的窗口才能按「更新」收下它。
    function _nextUnansweredStamp() {
        return Math.max(Date.now(), _unanswered.at + 1);
    }

    function _resetUnanswered() {
        _unanswered = { count: 0, since: 0, stopped: false, at: _nextUnansweredStamp() };
    }

    function _stopForUnanswered(why) {
        if (_unanswered.stopped) return;
        _unanswered.stopped = true;
        _unanswered.at = _nextUnansweredStamp();
        console.log('[ProactiveChat] ' + why + '，主动搭话停下，用户有动静后恢复');
        _proactiveBroadcast('unanswered_state');
    }

    // 后端真的说了一句：没人回应的次数加一，够数就停下。只在 leader 的文字模式定时器里调用。
    function _noteUnansweredDelivery() {
        var now = Date.now();
        if (!_unanswered.count) _unanswered.since = now;
        _unanswered.count += 1;
        _unanswered.at = _nextUnansweredStamp();
        if (_unanswered.count >= PROACTIVE_UNANSWERED_STOP_COUNT) {
            _stopForUnanswered('连续 ' + _unanswered.count + ' 次主动搭话没人回应');
            return;
        }
        console.log('[ProactiveChat] 主动搭话已说出，连续没人回应 ' + _unanswered.count + ' 次');
        _proactiveBroadcast('unanswered_state');
    }

    function _isUnansweredRecord(rec) {
        return !!rec && typeof rec === 'object'
            && typeof rec.count === 'number' && isFinite(rec.count) && rec.count >= 0
            && typeof rec.since === 'number' && isFinite(rec.since)
            && typeof rec.stopped === 'boolean'
            && typeof rec.at === 'number' && isFinite(rec.at);
    }

    function _isClearedRecord(rec) {
        return rec.count === 0 && !rec.stopped;
    }

    // 别的窗口带来的计数比自己这份新时换成它的；时间戳相同时清零的那份优先（两个窗口
    // 可能在同一毫秒里一个计数、一个清零，宁可少算一次）。leader 随之调整排着的文字定时器：
    // 从「在发」变成「停下」时撤掉；从「停下」变成「在发」时（错过了那次动静的广播）
    // 回到初始节奏重新排；还在发、但拉长的倍数变了（刚接班的窗口拿到更大的计数，或者清零）
    // 时按新倍数重排。
    function _adoptUnansweredFromPeer(rec) {
        if (!_isUnansweredRecord(rec)) return;
        var newer = rec.at > _unanswered.at
            || (rec.at === _unanswered.at && _isClearedRecord(rec) && !_isClearedRecord(_unanswered));
        if (!newer) return;
        var wasStopped = _unanswered.stopped;
        var oldMultiplier = _unansweredDelayMultiplier();
        _unanswered = { count: rec.count, since: rec.since, stopped: rec.stopped, at: rec.at };
        if (!isProactiveLeader()) return;
        if (_unanswered.stopped) {
            if (!wasStopped && !S.isRecording && S.proactiveChatTimer) {
                clearTimeout(S.proactiveChatTimer);
                S.proactiveChatTimer = null;
                console.log('[ProactiveChat] 另一个窗口里主动搭话已因没人回应停下，本窗口同样停下');
            }
            return;
        }
        if (S.isProactiveChatRunning) return;
        if (wasStopped) {
            S.proactiveChatBackoffLevel = 0;
            scheduleProactiveChat();
        } else if (oldMultiplier !== _unansweredDelayMultiplier() && !S.isRecording && S.proactiveChatTimer) {
            scheduleProactiveChat();
        }
    }

    // 用户有动静：清掉没人回应的计数。已经停下的恢复到初始节奏；正在拉长的那一次
    // 等待按原节奏重排。fromPeer 表示动静发生在别的窗口，已经由那边广播过。
    function _noteUserPresence(source, opts) {
        var fromPeer = !!(opts && opts.fromPeer);
        if (!_unanswered.count && !_unanswered.stopped) return;
        var wasStopped = _unanswered.stopped;
        // 排着的文字定时器是按清零之前的计数拉长的（计数只在说出一句后变，随即重排）。
        var hadSlowdown = !S.isRecording && !!S.proactiveChatTimer && _unansweredDelayMultiplier() > 1;
        _resetUnanswered();
        console.log('[ProactiveChat] 用户有动静（' + source + '），没人回应的计数清零' + (wasStopped ? '，恢复主动搭话' : ''));
        if (!fromPeer) _proactiveBroadcast('user_presence', { source: String(source || '') });
        if (!isProactiveLeader()) return;
        if (wasStopped) S.proactiveChatBackoffLevel = 0;
        if ((wasStopped || hadSlowdown) && !S.isProactiveChatRunning) scheduleProactiveChat();
    }

    function isProactiveVisionEnabledNow() {
        // 跨窗口时 leader 可能还没收到 storage 事件；以 localStorage 的最新保存值兜底。
        try {
            const raw = localStorage.getItem('project_neko_settings');
            if (raw) {
                const settings = JSON.parse(raw);
                if (settings && typeof settings.proactiveVisionEnabled === 'boolean') {
                    return settings.proactiveVisionEnabled;
                }
            }
        } catch (_) { }

        if (typeof window.proactiveVisionEnabled !== 'undefined') {
            return !!window.proactiveVisionEnabled;
        }
        return !!S.proactiveVisionEnabled;
    }

    mod.isProactiveVisionEnabledNow = isProactiveVisionEnabledNow;

    // Whether the speech-time vision heartbeat may look at the screen right now.
    // Every heartbeat start entry, the per-tick re-check and every "keep the
    // screen stream during a call" decision use this one function; change the
    // rule here only. It requires privacy mode off, Proactive Chat on and its
    // Screen Share option on. Turning any of them off wins from either side:
    // the latest saved setting (another window may have saved first) or this
    // window's own value (the local save may have failed).
    function canProactiveVisionRunDuringSpeech() {
        return isVisionConsentHeldNow()
            && isSwitchOnNow('proactiveChatEnabled')
            && isSwitchOnNow('proactiveVisionChatEnabled');
    }

    function isSwitchOnNow(key) {
        if (!S[key]) return false;
        try {
            var raw = localStorage.getItem('project_neko_settings');
            if (raw) {
                var saved = JSON.parse(raw);
                if (saved && saved[key] === false) return false;
            }
        } catch (_) { }
        return true;
    }

    // Switch rule for the trigger gate (canTriggerProactively). Unlike
    // isSwitchOnNow it ignores a stale "false" another window copied along in
    // an unrelated save: the listener rejects that copy, so no later event
    // would correct it, and a failed trigger check stops scheduling until the
    // next save. Only this window's value or another window's explicit
    // write (with its write token, appSettings.sharedSwitchRevokedElsewhere)
    // turns it off. Without appSettings, falls back to isSwitchOnNow.
    function isTriggerSwitchOnNow(key) {
        if (!S[key]) return false;
        var settingsApi = window.appSettings;
        if (settingsApi && typeof settingsApi.sharedSwitchRevokedElsewhere === 'function') {
            try {
                return !settingsApi.sharedSwitchRevokedElsewhere(key);
            } catch (_) { }
        }
        return isSwitchOnNow(key);
    }

    // Screen consent alone, shared by text-chat vision and stream acquisition;
    // the speech gate above may add conditions on top of it. Both this
    // window's value and the latest saved setting must allow it, so a
    // revocation on either side (including a failed local save) wins.
    // (window.proactiveVisionEnabled is bound to S.proactiveVisionEnabled.)
    function isVisionConsentHeldNow() {
        return !!S.proactiveVisionEnabled && isProactiveVisionEnabledNow();
    }

    // Whether proactive vision (speech heartbeat or text-chat screenshots)
    // still needs the cached screen stream. The single keep-the-stream rule
    // for app-screen and releaseProactiveVisionStream.
    function holdsProactiveVisionStream() {
        // The speech heartbeat (during a call) and text-chat screenshots need
        // the same switches today, so the speech gate answers for both. Split
        // this if their conditions ever diverge.
        return canProactiveVisionRunDuringSpeech();
    }
    mod.holdsProactiveVisionStream = holdsProactiveVisionStream;
    mod.isVisionConsentHeldNow = isVisionConsentHeldNow;
    mod.canProactiveVisionRunDuringSpeech = canProactiveVisionRunDuringSpeech;

    // Also bumped when Proactive Chat or its Screen Share option takes vision
    // from allowed to not allowed (syncProactiveVisionDuringSpeech).
    // 每次撤回授权递增。截图之后递增过，这张图就属于撤权前：即使随后又重新
    // 开启，也不能随请求发出——后端只能察觉它收到请求之后的撤权。
    var proactiveVisionRevocationSeq = 0;

    function noteProactiveVisionConsent(enabled) {
        if (enabled === false) proactiveVisionRevocationSeq += 1;
    }

    function currentProactiveVisionRevocationSeq() {
        return proactiveVisionRevocationSeq;
    }

    // vision 与 window 同属视觉授权（见 latestModes），撤权时两者一起去掉。
    function discardVisionRevokedSince(requestBody, seqAtCapture) {
        var modes = requestBody.enabled_modes || [];
        if (!requestBody.screenshot_data && !requestBody.window_title
            && modes.indexOf('vision') === -1 && modes.indexOf('window') === -1) return false;
        // 另一窗口的撤权先落 localStorage，本窗口的同步事件可能还没到，序号未变。
        // holdsProactiveVisionStream also reads the Proactive Chat and Screen
        // Share switches, so one turned off elsewhere counts too.
        if (seqAtCapture === proactiveVisionRevocationSeq && holdsProactiveVisionStream()) return false;
        delete requestBody.screenshot_data;
        delete requestBody.screenshot_allow_desktop_fallback;
        delete requestBody.avatar_position;
        delete requestBody.window_title;
        requestBody.enabled_modes = modes.filter(function (m) { return m !== 'vision' && m !== 'window'; });
        return true;
    }

    mod.noteProactiveVisionConsent = noteProactiveVisionConsent;
    mod.currentProactiveVisionRevocationSeq = currentProactiveVisionRevocationSeq;
    mod.discardVisionRevokedSince = discardVisionRevokedSince;

    function isHomeTutorialFeatureSuppressed() {
        if (window.isNekoClickGuideActive === true) return true;
        try {
            if (_homeTutorialSuppressionSources.size > 0) {
                return true;
            }
            const controller = window.NekoHomeTutorialFeatureController;
            if (controller && typeof controller.isActive === 'function' && controller.isActive()) {
                return true;
            }
            // 头像重载层的运行时抑制：覆盖它单独抑制的窗口（feature controller
            // begin 之前）以及 teardown 时持久化护栏已提前放行、但模型恢复
            // 尚未完成的窗口——期间经其他入口重排的定时器触发时也要被拦下，
            // 不能对着仍在展示的临时教程模型开口。仅本窗口的触发闸门，
            // 不进 leader 心跳广播、不影响剧场语音守卫。
            const manager = window.universalTutorialManager;
            const reloadController = manager ? manager._tutorialAvatarReloadController : null;
            if (reloadController && typeof reloadController.isProactiveRuntimeHeld === 'function'
                && reloadController.isProactiveRuntimeHeld()) {
                return true;
            }
            return typeof window.isNekoHomeTutorialInteractionLocked === 'function'
                && window.isNekoHomeTutorialInteractionLocked() === true;
        } catch (_) {
            return false;
        }
    }

    function readNewUserIcebreakerStore() {
        try {
            if (typeof localStorage === 'undefined') return null;
            const raw = localStorage.getItem(NEW_USER_ICEBREAKER_STORAGE_KEY);
            if (!raw) return null;
            const parsed = JSON.parse(raw);
            return parsed && typeof parsed === 'object' ? parsed : null;
        } catch (_) {
            return null;
        }
    }

    function isRecentNewUserIcebreakerEntry(entry) {
        if (!entry || typeof entry !== 'object') return false;
        const timestamps = [
            Number(entry.triggeredAt || 0),
            Number(entry.updatedAt || 0),
            Number(entry.completedAt || 0),
            Number(entry.endedAt || 0)
        ].filter((value) => Number.isFinite(value) && value > 0);
        if (!timestamps.length) return false;
        const latest = Math.max.apply(Math, timestamps);
        return Date.now() - latest <= NEW_USER_ICEBREAKER_BLOCKING_WINDOW_MS;
    }

    function isNewUserIcebreakerEntryBlocking(entry) {
        return !!(entry && entry.completed !== true && isRecentNewUserIcebreakerEntry(entry));
    }

    function getNewUserIcebreakerBlockingRetryMs() {
        try {
            if (window.newUserIcebreaker && typeof window.newUserIcebreaker.getActiveSession === 'function') {
                if (window.newUserIcebreaker.getActiveSession()) {
                    return getNewUserIcebreakerRetryDelayMs();
                }
            }
        } catch (_) {}

        const store = readNewUserIcebreakerStore();
        const days = store && typeof store.days === 'object' ? store.days : null;
        if (!days) return 0;
        const finalDay = days['7'];
        if (finalDay && finalDay.completed === true) return 0;

        let latest = 0;
        for (let day = 1; day <= 7; day += 1) {
            const entry = days[String(day)];
            if (!entry || typeof entry !== 'object') continue;
            if (entry.completed === true) continue;
            [
                Number(entry.triggeredAt || 0),
                Number(entry.updatedAt || 0),
                Number(entry.completedAt || 0),
                Number(entry.endedAt || 0)
            ].forEach((value) => {
                if (Number.isFinite(value) && value > latest) {
                    latest = value;
                }
            });
        }
        if (!latest) return 0;
        const remaining = NEW_USER_ICEBREAKER_BLOCKING_WINDOW_MS - (Date.now() - latest);
        return remaining > 0 ? remaining : 0;
    }

    /**
     * Returns whether a new-user icebreaker is currently owning the greeting slot.
     *
     * A live icebreaker session wins immediately; persisted day entries only
     * suppress nearby reconnect/proactive work so older day history does not
     * mute normal sessions for the rest of the seven-day onboarding.
     *
     * @returns {boolean} True when proactive chat should be suppressed for onboarding.
     */
    function isNewUserIcebreakerPeriodActive() {
        try {
            if (window.newUserIcebreaker && typeof window.newUserIcebreaker.getActiveSession === 'function') {
                if (window.newUserIcebreaker.getActiveSession()) return true;
            }
        } catch (_) {}
        try {
            const state = window.NekoNewUserIcebreakerState;
            if (state && typeof state.isPeriodActive === 'function' && state.isPeriodActive()) return true;
        } catch (_) {}

        const store = readNewUserIcebreakerStore();
        const days = store && typeof store.days === 'object' ? store.days : null;
        if (!days) return false;
        const finalDay = days['7'];
        if (finalDay && finalDay.completed === true) return false;
        for (let day = 1; day <= 7; day += 1) {
            const entry = days[String(day)];
            if (isNewUserIcebreakerEntryBlocking(entry)) {
                return true;
            }
        }
        return false;
    }
    mod.isNewUserIcebreakerPeriodActive = isNewUserIcebreakerPeriodActive;

    function getNewUserIcebreakerRetryDelayMs() {
        let remainingMs = 0;
        const store = readNewUserIcebreakerStore();
        const days = store && typeof store.days === 'object' ? store.days : null;
        if (days) {
            for (let day = 1; day <= 7; day += 1) {
                const entry = days[String(day)];
                if (!entry || typeof entry !== 'object') continue;
                if (entry.completed === true) continue;
                const latest = Math.max(
                    Number(entry.triggeredAt || 0),
                    Number(entry.updatedAt || 0),
                    Number(entry.completedAt || 0),
                    Number(entry.endedAt || 0)
                );
                if (Number.isFinite(latest) && latest > 0) {
                    remainingMs = Math.max(remainingMs, NEW_USER_ICEBREAKER_BLOCKING_WINDOW_MS - (Date.now() - latest));
                }
            }
        }
        return Math.max(5000, Math.min(remainingMs || 5000, 30000));
    }

    try {
        if (typeof BroadcastChannel !== 'undefined' && PROACTIVE_SELF_RANK !== 99) {
            _proactiveLeaderChannel = new BroadcastChannel(PROACTIVE_LEADER_CHANNEL);
            _proactiveLeaderChannel.onmessage = function (event) {
                const data = event && event.data;
                if (!data || typeof data !== 'object') return;
                if (!data.id || data.id === PROACTIVE_SELF_ID) return;
                if (data.type === 'announce' || data.type === 'heartbeat') {
                    const isNewPeer = !_proactivePeers.has(data.id);
                    _proactivePeers.set(data.id, {
                        rank: typeof data.rank === 'number' ? data.rank : 99,
                        expireAt: Date.now() + PROACTIVE_LEADER_TTL_MS,
                        // 对端（如运行小剧场的 chat.html）请求的临时抑制，随心跳 TTL 过期自动失效。
                        suppressed: data.suppressed === true
                    });
                    // 新 peer 上线：立即回一个 heartbeat，让它在第一次决策前就能感知到我，
                    // 避免新窗口在 announce 后的"无人响应"窗口里误以为只有自己。
                    if (data.type === 'announce') {
                        _proactiveBroadcast('heartbeat');
                    }
                    // 拓扑变化（新 peer 或 announce）时重新评估自己的角色
                    if (isNewPeer || data.type === 'announce') {
                        _onProactiveLeadershipMaybeChanged();
                    }
                    _syncProactiveSuppression();
                    // 角色定下之后再看对方带来的没人回应计数，刚接班或刚打开的窗口据此接着算。
                    _adoptUnansweredFromPeer(data.unanswered);
                } else if (data.type === 'unanswered_state') {
                    _adoptUnansweredFromPeer(data.unanswered);
                } else if (data.type === 'user_presence') {
                    _noteUserPresence('peer:' + (typeof data.source === 'string' ? data.source : ''), { fromPeer: true });
                } else if (data.type === 'goodbye') {
                    _proactivePeers.delete(data.id);
                    _onProactiveLeadershipMaybeChanged();
                    _syncProactiveSuppression();
                } else if (data.type === 'user_input_reset') {
                    // 分发环境（Electron）下 chat.html 承担文本输入，但 proactive 计时器
                    // 只在 index.html (leader) 运行。chat.html 本地调 resetProactiveChatBackoff
                    // 对 leader 的 S.proactiveChatBackoffLevel 不可见，因此转成 IPC 转发到
                    // 所有窗口，由 leader 真正重置退避级别 + 重排 timer。
                    // { _fromIpc: true } 阻止二次广播，靠 data.id !== SELF_ID 已避免回环。
                    try {
                        resetProactiveChatBackoff({ _fromIpc: true });
                    } catch (e) {
                        console.warn('[Proactive] 处理 user_input_reset IPC 失败:', e);
                    }
                } else if (data.type === 'reviewed_input_activity') {
                    receiveReviewedInputActivity(data);
                } else if (data.type === 'chat_input_focus_slowdown') {
                    // 其他窗口的聚焦或继续输入。只刷新本窗口的截止时间，不再向外广播。
                    _refreshChatInputSlowdown({ fromPeer: true });
                }
            };
        }
    } catch (e) {
        console.log('[Proactive] BroadcastChannel 不可用，主备协调失效:', e);
    }

    function _proactiveBroadcast(type, activity = {}) {
        if (!_proactiveLeaderChannel) return;
        try {
            _proactiveLeaderChannel.postMessage({
                type: type || 'heartbeat',
                id: PROACTIVE_SELF_ID,
                rank: PROACTIVE_SELF_RANK,
                // 只广播本窗口自身的抑制来源，不转发从其他对端听来的状态，避免互相续命。
                suppressed: isProactiveSuppressedLocally(),
                // 没人回应的计数随每条消息带上，接班的窗口靠它接着算（见上面「没人回应时逐步停下」）。
                unanswered: _unansweredSnapshot(),
                ts: Date.now(),
                ...activity
            });
        } catch (_) { /* ignore */ }
    }

    /**
     * Was this 403 produced by ``_validate_local_mutation_request``
     * (i.e. CSRF/Origin guard), or by something else (future business
     * rule, reverse proxy, WAF, …)? The unified-guard contract is
     * ``error_code === "csrf_validation_failed"`` (see
     * ``static/app-prompt-shared.js`` 520-541 and
     * ``static/tutorial/core/universal-manager.js`` 120-134).
     *
     * Only the CSRF case warrants the ``refreshToken()`` + retry-once
     * recovery path; treating *every* 403 as benign-and-skip means a
     * token-expired heartbeat looks identical to a "real" 403 and the
     * caller never recovers — proactive chat would silently stall until
     * a full page reload (CodeRabbit Major on PR #1530).
     */
    async function _proactiveIsCsrfValidationFailure(resp) {
        if (!resp || resp.status !== 403) return false;
        try {
            var cloned = typeof resp.clone === 'function' ? resp.clone() : resp;
            var body = await cloned.json();
            return Boolean(body && body.error_code === 'csrf_validation_failed');
        } catch (_) {
            return false;
        }
    }

    function _applyProactiveLanguagePayload(payload, lanlanName) {
        // Durable preference and request-only rendering fallback are deliberately
        // separate. In particular, never promote the latter to i18n_language.
        var explicitConversationLanguage = '';
        var renderConversationLanguage = '';
        try {
            if (typeof window.getExplicitConversationLanguagePreference === 'function') {
                explicitConversationLanguage = window.getExplicitConversationLanguagePreference(lanlanName);
            }
        } catch (_) { explicitConversationLanguage = ''; }
        try {
            if (typeof window.getConversationLanguagePreference === 'function') {
                renderConversationLanguage = window.getConversationLanguagePreference(lanlanName);
            }
        } catch (_) { renderConversationLanguage = ''; }
        if (explicitConversationLanguage) {
            payload.i18n_language = explicitConversationLanguage;
        }
        if (renderConversationLanguage) {
            payload.render_language = renderConversationLanguage;
        }
        return payload;
    }

    function _isChatInputElement(element) {
        if (!element || element.nodeType !== 1 || typeof element.matches !== 'function') {
            return false;
        }
        if (!element.matches(
            '#textInputBox, ' +
            '#react-chat-window-shell textarea.composer-input, ' +
            '#react-chat-window-root textarea.composer-input'
        )) {
            return false;
        }
        return element.disabled !== true && element.readOnly !== true;
    }

    function _getChatInputSlowdownDelay() {
        // 截止时间只在聚焦或实际输入时刷新。复查和再次排程都取剩余时间，
        // 输入框还聚焦也不能把等待重置成完整的 30 秒。
        return Math.max(0, _chatInputSlowdownUntil - Date.now());
    }

    function _markChatInputSlowdownWindow() {
        _chatInputSlowdownUntil = Date.now() + PROACTIVE_CHAT_INPUT_MIN_DELAY_MS;
    }

    function _chatInputSlowdownApplies() {
        return !!(S.proactiveChatEnabled && hasAnyChatModeEnabled());
    }

    // 聚焦或每次实际输入都把截止时间刷新到 30 秒后，不论搭话间隔多长。
    // 已排好的定时器不重排：剩余时间不足 30 秒的，到点时由
    // _deferProactiveChatForInputSlowdown 补到窗口结束再判；本来就超过 30 秒的照原时间触发。
    function _refreshChatInputSlowdown(options) {
        if (!_chatInputSlowdownApplies()) return;
        _markChatInputSlowdownWindow();
        if (!options || options.fromPeer !== true) {
            _proactiveBroadcast('chat_input_focus_slowdown');
        }
        if (S.proactiveChatTimer) return;
        scheduleProactiveChat();
    }

    function _inputSlowdownStillBlocksSend() {
        return _chatInputSlowdownUntil - Date.now() > PROACTIVE_CHAT_INPUT_SLOWDOWN_SLACK_MS;
    }

    function _deferProactiveChatForInputSlowdown(label, retry) {
        const remaining = _chatInputSlowdownUntil - Date.now();
        if (remaining <= PROACTIVE_CHAT_INPUT_SLOWDOWN_SLACK_MS) {
            return false;
        }
        // 短合并可能留下一个比新截止时间更早的定时器。这里只补到窗口结束再判定，
        // 不走 scheduleProactiveChat：那条路径在输入框仍聚焦时会再给一整段最小延迟。
        console.log(label);
        _noteProactiveTimerDue(remaining);
        S.proactiveChatTimer = setTimeout(retry, remaining);
        return true;
    }

    // ======================== system sleep / inactive session ========================
    //
    // While the machine sleeps every timer is frozen; on wake the overdue
    // proactive tick fires immediately, i.e. right when the user comes back
    // (#3552). The tick compares its actual firing time with the time it was
    // armed for: being late by more than one base interval (and never less
    // than SYSTEM_SLEEP_LATE_FLOOR_MS, so CPU load or hidden-tab throttling
    // cannot trigger it) means the machine slept. That tick is dropped and the
    // schedule restarts with at least SYSTEM_RETURN_QUIET_MS of quiet.
    //
    // The backend additionally answers PASS_SYSTEM_INACTIVE while the local
    // display is off, the session is locked or just came back (Windows only,
    // requests from this machine only). Such a pass is not an attempt: it does
    // not raise the text backoff level nor the voice no-response counter.
    var PROACTIVE_REASON_PASS_SYSTEM_INACTIVE = 'PASS_SYSTEM_INACTIVE';
    var SYSTEM_SLEEP_LATE_FLOOR_MS = 120 * 1000;
    // Mirrors SYSTEM_RETURN_QUIET_SECONDS in main_logic/activity/system_presence.py.
    var SYSTEM_RETURN_QUIET_MS = 60 * 1000;
    // After a PASS_SYSTEM_INACTIVE the next tick waits at least this long (or one
    // base interval if longer). The backoff level is left alone so the user is
    // not pushed to hour-long intervals on return, but a screen that stays off
    // all night is no longer polled (screenshot + window title + POST) at the
    // fastest interval.
    var SYSTEM_INACTIVE_RECHECK_MS = 60 * 1000;
    var _proactiveTimerDueAt = 0;
    var _systemQuietUntil = 0;

    function _noteProactiveTimerDue(delay) {
        _proactiveTimerDueAt = Date.now() + Math.max(0, Number(delay) || 0);
    }

    // Timers may fire a few ms before Date.now() reaches the deadline; treat
    // that as "quiet over" instead of waiting another full interval.
    var SYSTEM_QUIET_SLACK_MS = 50;

    function _getSystemQuietDelay() {
        var remaining = Math.max(0, _systemQuietUntil - Date.now());
        // The deadline is wall-clock based: if the clock is set back after wake
        // (e.g. a time sync), don't let the quiet window stretch with it. No
        // quiet window is ever longer than one base interval or the 60s floors.
        var baseMs = (Number(S.proactiveChatInterval) || 0) * 1000;
        var cap = Math.max(baseMs, SYSTEM_RETURN_QUIET_MS, SYSTEM_INACTIVE_RECHECK_MS);
        if (remaining > cap) {
            // Rebase the stored deadline too, otherwise every later tick would
            // see a future deadline again and keep waiting.
            _systemQuietUntil = Date.now() + cap;
            remaining = cap;
        }
        return remaining;
    }

    function _systemQuietPending() {
        return _getSystemQuietDelay() > SYSTEM_QUIET_SLACK_MS;
    }

    // Called first thing in a firing tick. Returns true when the tick is a
    // catch-up after system sleep and must be dropped.
    function _proactiveTickMissedBySleep() {
        // On wake the tick may fire before the heartbeat does; check the wall
        // clock here too so a short-late tick still gets the quiet window.
        _checkWallClockJump();
        if (!_proactiveTimerDueAt) return false;
        var lateBy = Date.now() - _proactiveTimerDueAt;
        var baseMs = (Number(S.proactiveChatInterval) || 0) * 1000;
        if (lateBy <= Math.max(baseMs, SYSTEM_SLEEP_LATE_FLOOR_MS)) return false;
        var wakeQuietUntil = Date.now() + SYSTEM_RETURN_QUIET_MS;
        if (!(_systemQuietUntil >= wakeQuietUntil)) _systemQuietUntil = wakeQuietUntil;
        console.log('[ProactiveChat] Timer fired ' + Math.round(lateBy / 1000) + 's late (system sleep); dropping this tick and staying quiet for ' + Math.round(_getSystemQuietDelay() / 1000) + 's');
        return true;
    }
    mod._proactiveTickMissedBySleep = _proactiveTickMissedBySleep;
    // Test hook: remaining quiet / recheck wait in ms.
    mod._getSystemQuietDelay = function () { return _getSystemQuietDelay(); };

    // Every window also watches its own wall clock: a sampler (and the leader
    // heartbeat, when BroadcastChannel exists) runs every few seconds, so a gap
    // above SYSTEM_SLEEP_LATE_FLOOR_MS between two checks means the machine slept. Without this a follower that takes over
    // right after wake (the leader's heartbeat expired during sleep) would
    // schedule a fresh tick with no quiet window. Each window detects the
    // jump itself, so no cross-window state is needed. Only active while the
    // sampler keeps the stamp fresh (independent of BroadcastChannel, so a
    // single window without the channel is covered too); otherwise a long idle
    // gap would look like sleep. Known harmless false positive: a browser tab frozen by the
    // page lifecycle (or a debugger pause) for over the floor gets 60s of quiet.
    var _lastWallClockCheckAt = 0;
    var WALL_CLOCK_SAMPLE_MS = 15 * 1000;
    var _wallClockSamplerTimer = null;

    function _checkWallClockJump() {
        if (!_wallClockSamplerTimer) return;
        var now = Date.now();
        var last = _lastWallClockCheckAt;
        _lastWallClockCheckAt = now;
        if (!last || now - last <= SYSTEM_SLEEP_LATE_FLOOR_MS) return;
        var quietUntil = now + SYSTEM_RETURN_QUIET_MS;
        if (!(_systemQuietUntil >= quietUntil)) _systemQuietUntil = quietUntil;
        console.log('[ProactiveChat] Wall clock jumped ' + Math.round((now - last) / 1000) + 's (system sleep); staying quiet for ' + Math.round(_getSystemQuietDelay() / 1000) + 's');
    }

    function _isSystemInactivePass(result) {
        return !!(result && result.action === 'pass'
            && result.reason_code === PROACTIVE_REASON_PASS_SYSTEM_INACTIVE);
    }

    // Send boundary check: the tick passed its sleep/quiet checks, but the
    // machine may have slept during an await before fetch (mutation headers,
    // screenshot). Drop the send; the caller treats it like an input cancel
    // (not an attempt) and rescheduling honours the quiet deadline.
    function _systemQuietBlocksSend() {
        _checkWallClockJump();
        return _systemQuietPending();
    }

    // Push the earliest next tick out by the recheck interval; scheduling and
    // the tick callbacks already honour _systemQuietUntil.
    function _deferAfterSystemInactivePass() {
        var baseMs = (Number(S.proactiveChatInterval) || 0) * 1000;
        var until = Date.now() + Math.max(baseMs, SYSTEM_INACTIVE_RECHECK_MS);
        if (!(_systemQuietUntil >= until)) _systemQuietUntil = until;
    }

    let reviewedInputAt = 0;
    let reviewedInputBroadcastAt = -Infinity;
    let reviewedInputBroadcastTimer = null;
    let reviewedInputPending = null;
    function receiveReviewedInputActivity(message) {
        if (message?.type !== 'reviewed_input_activity') return;
        const name = window.lanlan_config?.lanlan_name || '';
        const timestamp = message.timestamp;
        if (!name || message.lanlan_name !== name || typeof timestamp !== 'number'
            || !Number.isFinite(timestamp) || timestamp > Date.now()
            || Date.now() - timestamp > 5000 || timestamp <= reviewedInputAt) return;
        recordReviewedInputActivity(true, timestamp);
    }
    mod.receiveReviewedInputActivity = receiveReviewedInputActivity;
    function recordReviewedInputActivity(fromPeer = false, timestamp = Date.now()) {
        reviewedInputAt = Math.max(reviewedInputAt, timestamp);
        const manager = window.pngtuberManager;
        if (manager?.hasReviewedActions?.()) manager._reviewedIdleSince = null;
        if (fromPeer) return;
        reviewedInputPending = { name: window.lanlan_config?.lanlan_name || '', socket: S.socket, timestamp };
        const broadcast = () => {
            reviewedInputBroadcastTimer = null;
            reviewedInputBroadcastAt = Date.now();
            const pending = reviewedInputPending;
            if (!pending?.name || pending.name !== window.lanlan_config?.lanlan_name
                || pending.timestamp > Date.now() || Date.now() - pending.timestamp > 5000) return;
            _proactiveBroadcast('reviewed_input_activity', { lanlan_name: pending.name, timestamp: pending.timestamp });
            if (_isElectronFullChatHost(window.location?.pathname)) {
                if (pending.socket !== S.socket || pending.socket?.readyState !== 1) return;
                try {
                    pending.socket.send(JSON.stringify({
                        action: 'reviewed_input_activity',
                        lanlan_name: pending.name,
                        timestamp: pending.timestamp
                    }));
                } catch (_) { /* A closed desktop window must not interrupt typing. */ }
            }
        };
        const remaining = 1000 - (Date.now() - reviewedInputBroadcastAt);
        if (remaining <= 0) {
            if (reviewedInputBroadcastTimer !== null) clearTimeout(reviewedInputBroadcastTimer);
            broadcast();
        } else if (reviewedInputBroadcastTimer === null) {
            // Keep a trailing notification so the owner observes the end of a burst.
            reviewedInputBroadcastTimer = setTimeout(broadcast, remaining);
        }
    }

    window.addEventListener('beforeunload', () => {
        if (reviewedInputBroadcastTimer !== null) clearTimeout(reviewedInputBroadcastTimer);
        reviewedInputBroadcastTimer = null;
        reviewedInputPending = null;
    });

    document.addEventListener('focusin', function (event) {
        if (!_isChatInputElement(event.target)) return;
        recordReviewedInputActivity();
        _refreshChatInputSlowdown();
    }, true);

    document.addEventListener('input', function (event) {
        if (!_isChatInputElement(event.target)) return;
        recordReviewedInputActivity();
        _refreshChatInputSlowdown();
    }, true);

    // 用户在 NEKO 窗口里的动静（见「没人回应时逐步停下」）。计数为零且没停下时
    // _noteUserPresence 直接返回，所以鼠标移动这类高频事件不用另外节流。
    function _isBrowserUserEvent(event) {
        return !!event && event.isTrusted !== false;
    }

    function _documentHasFocus() {
        try {
            return !!(document && typeof document.hasFocus === 'function' && document.hasFocus());
        } catch (_) {
            return false;
        }
    }

    if (PROACTIVE_SELF_RANK !== 99) {
        ['pointerdown', 'keydown'].forEach(function (type) {
            document.addEventListener(type, function (event) {
                if (_isBrowserUserEvent(event)) _noteUserPresence(type);
            }, true);
        });
        ['wheel', 'touchstart'].forEach(function (type) {
            document.addEventListener(type, function (event) {
                if (_isBrowserUserEvent(event)) _noteUserPresence(type);
            }, { capture: true, passive: true });
        });
        // 只认窗口有焦点时的移动：桌面壳的透明窗口会把经过它的鼠标移动转给页面，
        // 用户在别的程序里干活时不该算作对 NEKO 有动静。
        document.addEventListener('pointermove', function (event) {
            if (_isBrowserUserEvent(event) && _documentHasFocus()) _noteUserPresence('pointermove');
        }, { capture: true, passive: true });
        window.addEventListener('focus', function (event) {
            if (_isBrowserUserEvent(event)) _noteUserPresence('focus');
        });
        document.addEventListener('visibilitychange', function (event) {
            if (!_isBrowserUserEvent(event) || document.visibilityState !== 'visible') return;
            if (_documentHasFocus()) _noteUserPresence('visible');
        });
    }

    function _purgeStaleProactivePeers() {
        const now = Date.now();
        let removed = false;
        for (const [id, info] of _proactivePeers) {
            if (now > info.expireAt) {
                _proactivePeers.delete(id);
                removed = true;
            }
        }
        return removed;
    }

    // ======================== transient suppression ========================
    //
    // 小剧场等临时场景需要暂停普通主动搭话，但不能改写 S.proactiveChatEnabled：
    // 该值由 saveSettings 持久化并同步到其他窗口，临时改写会在剧场期间任意一次保存时
    // 把用户设置永久写成关闭。这里的抑制只存在于内存：本窗口由剧场运行态按会话是否活跃
    // 实时回答；其他窗口的抑制随 leader 心跳传播，发起窗口关闭或崩溃后按 TTL 自动失效。
    let _lastProactiveSuppression = false;

    function isProactiveSuppressedLocally() {
        try {
            const theater = window.nekoTheaterRuntime;
            return !!(theater
                && typeof theater.suppressesProactiveChat === 'function'
                && theater.suppressesProactiveChat() === true);
        } catch (_) {
            return false;
        }
    }

    function isProactiveSuppressedByPeer() {
        _purgeStaleProactivePeers();
        for (const info of _proactivePeers.values()) {
            if (info && info.suppressed === true) return true;
        }
        return false;
    }

    function isProactiveChatSuppressed() {
        return isProactiveSuppressedLocally() || isProactiveSuppressedByPeer();
    }
    mod.isProactiveChatSuppressed = isProactiveChatSuppressed;
    // 对端抑制目前只来自小剧场运行态；Pet 窗口的麦克风守卫据此得知另一窗口正在演绎（同样按 TTL 过期）。
    mod.isProactiveSuppressedByPeer = isProactiveSuppressedByPeer;

    function _syncProactiveSuppression() {
        const suppressed = isProactiveChatSuppressed();
        if (suppressed === _lastProactiveSuppression) return;
        _lastProactiveSuppression = suppressed;
        if (suppressed) {
            // follower 的定时器是接班 recheck，不能清掉；它接班后的调度仍会被闸门拦下。
            if (isProactiveLeader()) stopProactiveChatSchedule();
            return;
        }
        // 解除时清退避并重新调度（仅本窗口，各窗口各自处理自己的解除）。没人回应的计数不清：
        // 解除也可能是另一个窗口崩溃后抑制按 TTL 过期，不是用户的动静；用户在小剧场里的
        // 点按、按键已经各自清过计数。
        try {
            resetProactiveChatBackoff({ _fromIpc: true, keepUnanswered: true });
        } catch (e) {
            console.warn('[Proactive] 解除临时抑制后重新调度失败:', e);
        }
    }

    /**
     * 本窗口的抑制来源（如小剧场运行态）变化后调用：立即广播给其他窗口，
     * 并在本窗口按新状态停止或恢复调度。不读写任何持久化设置。
     */
    function refreshProactiveSuppression() {
        _proactiveBroadcast('heartbeat');
        _syncProactiveSuppression();
    }
    mod.refreshProactiveSuppression = refreshProactiveSuppression;

    function isProactiveLeader() {
        if (PROACTIVE_SELF_RANK === 99) return false; // 不参与的页面永远不是
        _purgeStaleProactivePeers();
        // 找出存活节点中最优 rank（含自己），同 rank 时 ID 字典序小者胜
        let bestRank = PROACTIVE_SELF_RANK;
        let bestId = PROACTIVE_SELF_ID;
        for (const [id, info] of _proactivePeers) {
            if (info.rank < bestRank || (info.rank === bestRank && id < bestId)) {
                bestRank = info.rank;
                bestId = id;
            }
        }
        return bestId === PROACTIVE_SELF_ID;
    }
    mod.isProactiveLeader = isProactiveLeader;

    function _onProactiveLeadershipMaybeChanged() {
        const nowLeader = isProactiveLeader();
        if (_wasLeaderLastTick === nowLeader) return;
        _wasLeaderLastTick = nowLeader;
        console.log('[Proactive] 主备状态切换：自己现在' + (nowLeader ? '是 leader（开始调度 proactive_chat / vision）' : '是 follower（停止调度，等待 leader 失联）'));
        if (nowLeader) {
            // 接班：立刻安排一次 proactive_chat
            try { scheduleProactiveChat(); } catch (e) {
                console.warn('[Proactive] 接班时调度 proactive_chat 失败:', e);
            }
            // 接班：如果当前正在录音，启动 vision-during-speech
            try {
                if (S.isRecording && canProactiveVisionRunDuringSpeech()) startProactiveVisionDuringSpeech();
            } catch (e) {
                console.warn('[Proactive] 接班时启动 vision-during-speech 失败:', e);
            }
        } else {
            // 让位：清掉本地 proactive 定时器和 vision 心跳
            if (S.proactiveChatTimer) {
                clearTimeout(S.proactiveChatTimer);
                S.proactiveChatTimer = null;
            }
            try { stopProactiveVisionDuringSpeech(); } catch (e) {
                console.warn('[Proactive] 让位时停止 vision-during-speech 失败:', e);
            }
        }
    }

    // 启动：先 announce 一下，再周期性 heartbeat
    // Wall-clock sampler for sleep detection; does not depend on BroadcastChannel.
    if (PROACTIVE_SELF_RANK !== 99) {
        _wallClockSamplerTimer = setInterval(_checkWallClockJump, WALL_CLOCK_SAMPLE_MS);
        window.addEventListener('beforeunload', function () {
            if (_wallClockSamplerTimer) {
                clearInterval(_wallClockSamplerTimer);
                _wallClockSamplerTimer = null;
            }
        });
    }

    if (_proactiveLeaderChannel) {
        _proactiveBroadcast('announce');
        _proactiveLeaderHeartbeatTimer = setInterval(function () {
            // Before any takeover below: a woken follower must inherit the quiet window.
            _checkWallClockJump();
            _proactiveBroadcast('heartbeat');
            // 心跳节奏顺手扫一下过期 peer，防止 leader 被关掉后 follower 不知情
            if (_purgeStaleProactivePeers()) {
                _onProactiveLeadershipMaybeChanged();
            }
            // 抑制方窗口崩溃时不会发送解除消息，只能靠心跳 TTL 过期后在这里恢复调度。
            _syncProactiveSuppression();
        }, PROACTIVE_LEADER_HEARTBEAT_MS);
        // 窗口关闭前广播 goodbye，让对端立即接班
        window.addEventListener('beforeunload', function () {
            _proactiveBroadcast('goodbye');
            if (_proactiveLeaderHeartbeatTimer) {
                clearInterval(_proactiveLeaderHeartbeatTimer);
                _proactiveLeaderHeartbeatTimer = null;
            }
        });
    }

    // ======================== screen-capture helpers (delegate to app-screen.js) ========================

    function captureCanvasFrame(video, jpegQuality, detectBlack) {
        return window.appScreen.captureCanvasFrame(video, jpegQuality, detectBlack);
    }

    function captureFrameFromStream(stream, jpegQuality) {
        return window.appScreen.captureFrameFromStream(stream, jpegQuality);
    }

    function acquireOrReuseCachedStream(opts) {
        return window.appScreen.acquireOrReuseCachedStream(opts);
    }

    function fetchBackendScreenshot() {
        return window.appScreen.fetchBackendScreenshot();
    }

    function scheduleScreenCaptureIdleCheck() {
        return window.appScreen.scheduleScreenCaptureIdleCheck();
    }

    function normalizeNativeCaptureDataUrlForStream(dataUrl) {
        return window.appScreen.normalizeNativeCaptureDataUrlForStream(dataUrl);
    }

    function buildStreamDataMessage(dataUrl, inputType, sourceId, explicitCaptureType) {
        return window.appScreen.buildStreamDataMessage(dataUrl, inputType, sourceId, explicitCaptureType);
    }

    async function buildMaskedStreamDataMessage(dataUrl, inputType, sourceId, explicitCaptureType, maskOptions) {
        if (typeof window.appScreen.buildMaskedStreamDataMessage !== 'function') {
            // 遮罩入口缺失（部分加载 / 测试桩）：按「拿不到区域」处理，等同改动前。
            return buildStreamDataMessage(dataUrl, inputType, sourceId, explicitCaptureType);
        }
        return window.appScreen.buildMaskedStreamDataMessage(dataUrl, inputType, sourceId, explicitCaptureType, maskOptions);
    }

    // ======================== self-UI mask (app-capture-mask.js, #3474) ========================
    // 模块缺失（加载顺序 / 旧测试桩）时按「拿不到区域」处理：原样返回，等同改动前。
    function beginSelfUiMaskSession(hint) {
        var mask = window.appCaptureMask;
        if (!mask || typeof mask.beginMaskSession !== 'function') return null;
        try { return mask.beginMaskSession(hint); } catch (e) { return null; }
    }

    async function maskSelfUiInFrame(dataUrl, ctx, session) {
        var mask = window.appCaptureMask;
        if (!mask || typeof mask.maskFrameForModel !== 'function') return dataUrl;
        return mask.maskFrameForModel(dataUrl, ctx, session);
    }

    // ======================== syncProactiveFlags (no-op) ========================
    // app-state.js 使用 Object.defineProperty 进行双向绑定，
    // 因此不再需要手动同步 window.xxx <-> 本地变量。
    function syncProactiveFlags() {
        // no-op: bridged by app-state.js defineProperty
    }

    // ======================== proactive chat core ========================

    /**
     * 检查是否处于「请她离开」状态
     */
    function isGoodbyeActive() {
        return (window.live2dManager && window.live2dManager._goodbyeClicked) ||
            (window.vrmManager && window.vrmManager._goodbyeClicked) ||
            (window.mmdManager && window.mmdManager._goodbyeClicked);
    }

    /**
     * 检查是否有任何搭话方式被选中
     */
    function hasAnyChatModeEnabled() {
        return S.proactiveVisionChatEnabled || S.proactiveNewsChatEnabled || S.proactiveCommunityChatEnabled ||
            S.proactiveVideoChatEnabled || S.proactivePersonalChatEnabled ||
            S.proactiveMusicEnabled || S.proactiveMemeEnabled ||
            S.proactiveMiniGameInviteEnabled || S.proactiveTheaterInviteEnabled;
    }
    mod.hasAnyChatModeEnabled = hasAnyChatModeEnabled;

    /**
     * 检查主动搭话前置条件是否满足
     */
    // AI 是否正在播放语音：proactive timer 到点时如果还在播，就跳过本次 nudge
    // 并继续按固定间隔 poll（见下面 scheduleProactiveChat 的两处 speaking 分支）。
    //
    // 分支 1（isPlaying / speechActiveTurnId）：覆盖"首个 PCM chunk 入队 → drain 完"。
    // 分支 2（turnId !== completedId + 时间窗）：覆盖"text 已开始流、首个音频 chunk
    //   还没解码"那几百毫秒空窗。PR #839 原本只靠 `turnId !== completedId` 自释放，
    //   但 drain 完时 clearAssistantTurnCompletion 会把 completedId 清回 null 而
    //   turnId 仍留着，这条件会一直 TRUE、proactive 永不触发。
    //   加 `elapsed < PROACTIVE_TURN_STARTUP_GRACE_MS` 作为硬上限：那段空窗通常只有
    //   几百毫秒，5s 已经是数量级的余裕；超出就让分支 1 的自释放信号接管。
    var PROACTIVE_TURN_STARTUP_GRACE_MS = 5000;

    // C: 用户最近发声的窗口（ms）。和后端 _user_recent_activity_window (8s) 对齐，
    // 网络来回有延迟时前端守门先挡住，请求根本不发出去，省一个 round-trip。
    // `S.userRecentSpeechTime` 由 app-audio-capture.js 里的 monitorInputVolume 持续
    // 写入（RMS > 0.01 每帧打点），这里用一个稍宽于后端的窗口，保证"前端没挡住但
    // 后端挡住"的 race 不至于频繁发生（文本触发空跑成本低，但可以省则省）。
    var USER_RECENT_SPEECH_WINDOW_MS = 8000;

    function _isAssistantSpeaking() {
        try {
            if (!S) return false;
            if (S.isPlaying || S.assistantSpeechActiveTurnId) return true;
            if (S.assistantTurnId && S.assistantTurnId !== S.assistantTurnCompletedId) {
                var startedAt = S.assistantTurnStartedAt || 0;
                if (startedAt && Date.now() - startedAt < PROACTIVE_TURN_STARTUP_GRACE_MS) {
                    return true;
                }
            }
            return false;
        } catch (_) {
            return false;
        }
    }
    mod._isAssistantSpeaking = _isAssistantSpeaking;

    // 给 proactive skip 日志带上 _isAssistantSpeaking 用到的全部输入 + 音频队列长度。
    // gate 卡死时直接看 log 就能判断哪个 flag 粘住、队列是不是真的空，
    // 不用让用户手动到 DevTools 抓快照（手动解锁前一刷新就把证据擦了）。
    function _dumpSpeakingGateState() {
        try {
            if (!S) return { snapshot: 'no_state' };
            return {
                isPlaying: S.isPlaying,
                assistantSpeechActiveTurnId: S.assistantSpeechActiveTurnId,
                assistantTurnId: S.assistantTurnId,
                assistantTurnCompletedId: S.assistantTurnCompletedId,
                assistantTurnStartedAt: S.assistantTurnStartedAt || null,
                elapsedSinceStartMs: S.assistantTurnStartedAt ? Date.now() - S.assistantTurnStartedAt : null,
                scheduledSources: (S.scheduledSources && S.scheduledSources.length) || 0,
                audioBufferQueue: (S.audioBufferQueue && S.audioBufferQueue.length) || 0,
                incomingAudioBlobQueue: (S.incomingAudioBlobQueue && S.incomingAudioBlobQueue.length) || 0
            };
        } catch (e) {
            return { snapshot: 'error', error: String(e) };
        }
    }
    mod._dumpSpeakingGateState = _dumpSpeakingGateState;

    // C: 判断用户是否最近在发声。仅在 voice 模式下使用（文本模式没有麦克风打点），
    // 用来在前端层面拦住 proactive tick，与后端 prompt_ephemeral 的
    // _user_recent_activity_time 防线形成对称冗余。
    function _isUserRecentlySpeaking() {
        try {
            if (!S || !S.isRecording) return false;
            var last = S.userRecentSpeechTime || 0;
            if (!last) return false;
            return (Date.now() - last) < USER_RECENT_SPEECH_WINDOW_MS;
        } catch (_) {
            return false;
        }
    }
    mod._isUserRecentlySpeaking = _isUserRecentlySpeaking;

    function canTriggerProactively() {
        if (isHomeTutorialFeatureSuppressed()) {
            return false;
        }
        if (isNewUserIcebreakerPeriodActive()) {
            return false;
        }

        // 「请她离开」状态下禁止一切主动搭话
        if (isGoodbyeActive()) {
            return false;
        }

        // 游戏路由 active 期间，普通 proactive 会干扰游戏语音/文本接管。
        // 赛后 game_postgame 不走 /api/proactive_chat，不受这里影响。
        if (S.gameRouteActive) {
            return false;
        }

        // 小剧场等临时抑制（可能来自其他窗口）；不依赖改写 proactiveChatEnabled。
        if (isProactiveChatSuppressed()) {
            return false;
        }

        // 必须开启主动搭话。Another window may have turned it off before its
        // storage event reached this one (see isTriggerSwitchOnNow).
        if (!isTriggerSwitchOnNow('proactiveChatEnabled')) {
            return false;
        }

        // 必须选择至少一种搭话方式
        if (!S.proactiveVisionChatEnabled && !S.proactiveNewsChatEnabled && !S.proactiveCommunityChatEnabled &&
            !S.proactiveVideoChatEnabled && !S.proactivePersonalChatEnabled &&
            !S.proactiveMusicEnabled && !S.proactiveMemeEnabled &&
            !S.proactiveMiniGameInviteEnabled && !S.proactiveTheaterInviteEnabled) {
            return false;
        }

        // 如果只选择了视觉搭话，需要同时开启自主视觉
        if (S.proactiveVisionChatEnabled && !S.proactiveNewsChatEnabled && !S.proactiveCommunityChatEnabled &&
            !S.proactiveVideoChatEnabled && !S.proactivePersonalChatEnabled &&
            !S.proactiveMusicEnabled && !S.proactiveMemeEnabled &&
            !S.proactiveMiniGameInviteEnabled && !S.proactiveTheaterInviteEnabled) {
            // Screen consent and the Screen Share option, each turned off by
            // this window or explicitly by another one (isTriggerSwitchOnNow).
            return isTriggerSwitchOnNow('proactiveVisionEnabled')
                && isTriggerSwitchOnNow('proactiveVisionChatEnabled');
        }

        // 如果只选择了个人动态搭话，需要同时开启个人动态
        if (!S.proactiveVisionChatEnabled && !S.proactiveNewsChatEnabled && !S.proactiveCommunityChatEnabled &&
            !S.proactiveVideoChatEnabled && S.proactivePersonalChatEnabled &&
            !S.proactiveMusicEnabled && !S.proactiveMemeEnabled &&
            !S.proactiveMiniGameInviteEnabled && !S.proactiveTheaterInviteEnabled) {
            return S.proactivePersonalChatEnabled;
        }

        // 音乐搭话和meme搭话不需要额外条件，总是允许
        return true;
    }
    mod.canTriggerProactively = canTriggerProactively;

    /**
     * 主动搭话定时触发功能
     */
    function scheduleProactiveChat() {
        _checkWallClockJump();
        // 清除现有定时器
        if (S.proactiveChatTimer) {
            clearTimeout(S.proactiveChatTimer);
            S.proactiveChatTimer = null;
        }

        // 明确不参与的页面不挂 recheck；/chat_full 独立 session 下会一直自封失败。
        if (PROACTIVE_SELF_RANK === 99) {
            console.log('[Proactive] 当前页面不参与 proactive 调度，跳过');
            return;
        }

        // 主备协调：非 leader 不调度，只挂一个轻量的 recheck，
        // 一旦 leader 失联（peer 过期）就自动接班。
        if (!isProactiveLeader()) {
            console.log('[Proactive] 当前不是 leader，跳过调度，等待接班 (rank=' + PROACTIVE_SELF_RANK + ')');
            S.proactiveChatTimer = setTimeout(scheduleProactiveChat, PROACTIVE_LEADER_RECHECK_MS);
            return;
        }
        _wasLeaderLastTick = true;

        // 必须开启主动搭话且选择至少一种搭话方式才启动调度
        if (!S.proactiveChatEnabled || !hasAnyChatModeEnabled()) {
            S.proactiveChatBackoffLevel = 0;
            return;
        }

        // 前置条件检查：如果不满足触发条件，不启动调度器并重置退避
        if (isNewUserIcebreakerPeriodActive()) {
            console.log('[Proactive] new-user icebreaker active, retry schedule later');
            S.proactiveChatBackoffLevel = 0;
            S.proactiveChatTimer = setTimeout(
                scheduleProactiveChat,
                getNewUserIcebreakerBlockingRetryMs() || getNewUserIcebreakerRetryDelayMs()
            );
            return;
        }
        if (!canTriggerProactively()) {
            console.log('主动搭话前置条件不满足，不启动调度器');
            S.proactiveChatBackoffLevel = 0;
            var icebreakerRetryMs = getNewUserIcebreakerBlockingRetryMs();
            if (icebreakerRetryMs > 0) {
                S.proactiveChatTimer = setTimeout(scheduleProactiveChat, icebreakerRetryMs + 250);
            }
            return;
        }

        // 如果主动搭话正在执行中，不安排新的定时器（等当前执行完成后自动安排）
        if (S.isProactiveChatRunning) {
            console.log('主动搭话正在执行中，延迟安排下一次');
            return;
        }

        // 语音模式：固定间隔（不退避），连续5轮无回复则停止
        if (S.isRecording) {
            if (S._voiceProactiveNoResponseCount >= 10) {
                console.log('[ProactiveChat] 语音模式连续5轮无回复，停止主动搭话');
                return;
            }
            var delay = S.proactiveChatInterval * 1000;
            var voiceQuietDelay = _getSystemQuietDelay();
            if (voiceQuietDelay > 0) {
                delay = Math.max(delay, voiceQuietDelay);
            }
            console.log('[ProactiveChat] 语音模式：' + (delay / 1000) + '秒后触发（无退避，无回复计数：' + (S._voiceProactiveNoResponseCount || 0) + '/10）');

            _noteProactiveTimerDue(delay);
            S.proactiveChatTimer = setTimeout(async function retryProactiveVoiceTick() {
                // setTimeout firing does not clear our stored handle.
                S.proactiveChatTimer = null;
                if (S.isProactiveChatRunning) return;
                // Catch-up after system sleep, or an on-time tick that lands inside
                // the wake quiet window (set later by the heartbeat): not an
                // attempt, not counted; rescheduling honours the quiet deadline.
                if (_proactiveTickMissedBySleep() || _systemQuietPending()) {
                    scheduleProactiveChat();
                    return;
                }
                // 设计说明（by 用户意图）：
                // 这里不"rearm-after-playback"——那样每句话说完都要严格等满一个固定间隔
                // 才能接下一句，节奏太死板。改为"继续按固定间隔轮询"：
                // 轮询到时 AI 还在说 → 跳过本次 nudge，不累加 _voiceProactiveNoResponseCount
                // （没真发请求就不算无回复），但仍然 scheduleProactiveChat() 推进下一 tick。
                // 结果：播放完成到下一次 nudge 的等待 ∈ [0, interval)，带随机感，更自然。
                if (_isAssistantSpeaking()) {
                    console.log('[ProactiveChat] 语音模式：AI 正在播放语音，本次 nudge 跳过（不计数），继续下一 tick', _dumpSpeakingGateState());
                    scheduleProactiveChat();
                    return;
                }
                // C: 前端麦克风 RMS 最近 8s 内超过语音阈值 → 用户正在说话或
                // 刚说完，不发主动文本触发。与后端 _user_recent_activity_time guard
                // 对称（8s 窗口），请求根本不出门，省一次 round-trip。
                // 同 AI-speaking 分支：不计入 no-response 计数，仍推进下一 tick。
                if (_isUserRecentlySpeaking()) {
                    console.log('[ProactiveChat] 语音模式：用户最近在发声，本次 nudge 跳过（不计数），继续下一 tick');
                    scheduleProactiveChat();
                    return;
                }
                if (_deferProactiveChatForInputSlowdown('[ProactiveChat] 语音模式：用户仍在输入，本次跳过，重新判定', retryProactiveVoiceTick)) {
                    return;
                }
                S.isProactiveChatRunning = true;
                var voiceTriggered = false;
                var voiceResetVersion = S._voiceProactiveBackoffResetVersion || 0;
                try {
                    voiceTriggered = await triggerProactiveChat();
                } finally {
                    S.isProactiveChatRunning = false;
                }
                // server 并发拒绝（HTTP 409）时 triggerProactiveChat 返回 false 表示
                // "根本没真正发起一次 proactive"——不消耗 no-response quota，否则连续
                // 409 会按 >=10 阈值熔断语音 nudge 直到下次 user 触发 reset。等同
                // _isAssistantSpeaking / _isUserRecentlySpeaking 这两个 frontend
                // guard 走的"跳过不计数"分支。Codex review on PR #1401。
                if (voiceTriggered
                    && (S._voiceProactiveBackoffResetVersion || 0) === voiceResetVersion) {
                    S._voiceProactiveNoResponseCount = (S._voiceProactiveNoResponseCount || 0) + 1;
                } else if (voiceTriggered) {
                    console.log('[ProactiveChat] 用户在本轮等待期间已回复，保留无回复计数 reset');
                }
                // 文本注入会一直 await 到 response.done；对应 turn end 可能在
                // isProactiveChatRunning 仍为 true 时先到，导致调度调用被抑制。
                // 请求完成、锁释放后兜底补排。若其它完成事件已排好 timer，
                // 保留原 timer，避免把间隔起点向后推。
                if (!S.proactiveChatTimer) {
                    scheduleProactiveChat();
                }
            }, delay);
            return;
        }

        // ── 文本模式：三段式自适应退避 ──
        //
        // 常量:
        //   BACKOFF_TARGET  = 120s (收敛目标)
        //   BACKOFF_M1      = 1.09167 (tier 1 固定倍率, = 1 + (120 - 10) / 1200)
        //   BACKOFF_M2      = 1.55 (tier 2/3 倍率)
        //   BACKOFF_SLOW    = 4 (慢区级数)
        //   BACKOFF_P_SLOW  = 0.09 (慢区升级概率)
        //   BACKOFF_HARD_CAP = 3600s (硬顶 60min)
        //
        // 自适应参数 (由 base 决定):
        //   cap1 = ceil(log(TARGET / base) / log(M1))   — tier 1 总级数
        //   cap2 = cap1 + SLOW                          — 慢区终点
        //
        // Delay 函数:
        //   level < cap1:  base × M1^level × (1 ± 12%)                   (tier 1: 每 tick 必升)
        //   level ≥ cap1:  base × M1^cap1 × M2^(level - cap1) × (1 ± 12%)  (tier 2/3)
        //   min(上式, HARD_CAP)
        //
        // Level 推进:
        //   level < cap1         → level++          (确定性)
        //   cap1 ≤ level < cap2  → 9% 概率 level++  (慢区)
        //   level ≥ cap2         → level++          (快区)
        //
        // 单调性: 固定 M1 使 delay(T) ≈ base + T×(M1-1)，
        //         ∂delay/∂base = 1 > 0，base 越高期望 delay 越高。
        //
        // ── 固定间隔分支 (proactiveFixedScheduleMode) ──
        // 当后端 propensity=restricted_screen_only（屏幕专注态：gaming /
        // focused_work）时，常规退避会让搭话间隔指数级增长，跟陪伴产品
        // 命题冲突。前端跳过 tier backoff，按 baseInterval 等间隔触发，
        // 后端在 /proactive_chat 入口注入 [0, 0.5×base] sleep 把实际间隔
        // 抹成 [base, 1.5×base] 均匀分布。详见 main_routers/system_router.py
        // 的 restricted_screen_only 处理段。
        //
        // ── 没人回应时逐步停下 ──
        // 连续没人回应满一定次数后，上面算出的等待再乘 2、4、8；够数或累计时间到了就停下，
        // 不排定时器，等用户有动静（_noteUserPresence / resetProactiveChatBackoff）再恢复。
        // 固定间隔分支同样适用。见文件开头「没人回应时逐步停下」。

        if (_unanswered.stopped) {
            console.log('[ProactiveChat] 主动搭话因连续没人回应已停下，等用户有动静再恢复（连续没人回应 ' + _unanswered.count + ' 次）');
            return;
        }

        var baseInterval = S.proactiveChatInterval;
        var BACKOFF_TARGET = 120;
        var BACKOFF_M1 = 1.09167;
        var BACKOFF_M2 = 1.55;
        var BACKOFF_SLOW = 4;
        var BACKOFF_P_SLOW = 0.09;
        var BACKOFF_HARD_CAP_MS = 3600 * 1000;

        function computeBackoffCaps(baseIntervalSeconds) {
            var c1 = (baseIntervalSeconds >= BACKOFF_TARGET) ? 0
                : Math.ceil(Math.log(BACKOFF_TARGET / baseIntervalSeconds) / Math.log(BACKOFF_M1));
            return { cap1: c1, cap2: c1 + BACKOFF_SLOW };
        }

        var caps = computeBackoffCaps(baseInterval);
        var cap1 = caps.cap1;
        var cap2 = caps.cap2;

        var fixedMode = !!S.proactiveFixedScheduleMode;
        var level = S.proactiveChatBackoffLevel;
        var delay;

        if (fixedMode) {
            // 屏幕专注态：跳过 tier backoff，重置 level，按 baseInterval 等间隔
            // 触发。抖动完全交给后端（[0, 0.5×base] sleep），前端不做乘性抖动，
            // 否则两层叠加会让方差大于设计目标。
            S.proactiveChatBackoffLevel = 0;
            level = 0;
            delay = baseInterval * 1000;
        } else if (level < cap1) {
            // Tier 1: base × M1^level，确定性爬升
            delay = (baseInterval * 1000) * Math.pow(BACKOFF_M1, level);
        } else {
            // Tier 2/3: 从收敛点开始用 M2 爬升
            var convergenceDelay = baseInterval * Math.pow(BACKOFF_M1, cap1);
            delay = convergenceDelay * 1000 * Math.pow(BACKOFF_M2, level - cap1);
            delay = Math.min(delay, BACKOFF_HARD_CAP_MS);
        }

        // 对 delay 做 ±12% 乘性随机抖动，避免节奏过于机械
        // 固定模式下抖动由后端注入，前端不再叠加
        if (!fixedMode) {
            delay *= 1 + (Math.random() - 0.5) * 0.24;
        }

        var unansweredMultiplier = _unansweredDelayMultiplier();
        delay *= unansweredMultiplier;

        // 首次启动时额外等待 6 秒，避免程序刚启动就触发音乐推荐。
        // 用一次性 flag 而非 backoffLevel === 0 —— 后者在 user_input reset 或
        // speaking-skip 重排时也会命中，导致每次都重新叠 6s，把 skip 路径期望的
        // "等待 ∈ [0, interval)" 变成 "interval + 6s"。
        var startupDelay = 0;
        if (!S._proactiveStartupDelayApplied) {
            startupDelay = 6000;
            S._proactiveStartupDelayApplied = true;
        }
        delay += startupDelay;

        // 输入放缓 floor 跟 fixed/tier 模式正交：用户在打字时不该被主动搭话打断，
        // 不管处于屏幕专注态还是常规态。两边都套这个下限。
        var inputSlowdownDelay = _getChatInputSlowdownDelay();
        if (inputSlowdownDelay > 0) {
            delay = Math.max(delay, inputSlowdownDelay);
        }

        // Quiet window after system sleep is also orthogonal to fixed/tier mode.
        var systemQuietDelay = _getSystemQuietDelay();
        if (systemQuietDelay > 0) {
            delay = Math.max(delay, systemQuietDelay);
        }

        // 下一次会落在第一次没人回应的 STOP_MS 之后：不排了，直接停下。
        if (_unansweredTimeIsUp(Date.now() + delay)) {
            _stopForUnanswered('下一次主动搭话会落在第一次没人回应的 ' + Math.round(PROACTIVE_UNANSWERED_STOP_MS / 60000) + ' 分钟之后');
            return;
        }

        var unansweredNote = '，连续没人回应：' + _unanswered.count + ' 次' + (unansweredMultiplier > 1 ? '（间隔 ×' + unansweredMultiplier + '）' : '');
        if (fixedMode) {
            console.log('主动搭话：' + (delay / 1000).toFixed(1) + '秒后触发（屏幕专注态固定间隔，base=' + baseInterval + 's，level 已重置，后端注入抖动，启动延迟：' + (startupDelay / 1000) + '秒，输入放缓：' + (inputSlowdownDelay ? ((inputSlowdownDelay / 1000) + '秒') : '无') + unansweredNote + '）');
        } else {
            console.log('主动搭话：' + (delay / 1000).toFixed(1) + '秒后触发（基础间隔：' + baseInterval + '秒，退避级别：' + level + '，cap1：' + cap1 + '，cap2：' + cap2 + '，启动延迟：' + (startupDelay / 1000) + '秒，输入放缓：' + (inputSlowdownDelay ? ((inputSlowdownDelay / 1000) + '秒') : '无') + unansweredNote + '）');
        }

        _noteProactiveTimerDue(delay);
        S.proactiveChatTimer = setTimeout(async function retryProactiveTextTick() {
            // setTimeout firing does not clear our stored handle.
            S.proactiveChatTimer = null;
            // 双重检查锁：定时器触发时再次检查是否正在执行
            if (S.isProactiveChatRunning) {
                console.log('主动搭话定时器触发时发现正在执行中，跳过本次');
                return;
            }

            // Catch-up after system sleep, or an on-time tick that lands inside the
            // wake quiet window (set later by the heartbeat): drop it without
            // touching the backoff level; rescheduling honours the quiet deadline.
            if (_proactiveTickMissedBySleep() || _systemQuietPending()) {
                scheduleProactiveChat();
                return;
            }

            // 设计说明（by 用户意图）：
            // 不 rearm-after-playback —— 那样每句话说完都要等满一个固定间隔，节奏太死。
            // 改为"继续按间隔轮询"：轮询到时 AI 还在说 → 跳过本次，不累加 backoffLevel
            // （没真发请求就不算一次尝试），但仍然 scheduleProactiveChat() 推进下一 tick。
            // 结果：播放完成到下一次 nudge 的等待 ∈ [0, interval)，带随机感，更自然。
            if (_isAssistantSpeaking()) {
                console.log('[ProactiveChat] 文本模式：AI 正在播放语音，本次跳过（不累加退避），继续下一 tick', _dumpSpeakingGateState());
                scheduleProactiveChat();
                return;
            }
            // 输入发生在本次排程之后时，旧定时器仍可能到点。这里再看一次截止时间：
            // 窗口还有效就重新排定，不把已经在打的字打断。仅聚焦且窗口已结束时照常触发。
            if (_deferProactiveChatForInputSlowdown('[ProactiveChat] 文本模式：用户仍在输入，本次跳过，重新判定', retryProactiveTextTick)) {
                return;
            }

            // 排定时还在 STOP_MS 之内，到点时晚了一点、已经越过：不发。
            if (_unansweredTimeIsUp(Date.now())) {
                _stopForUnanswered('主动搭话累计 ' + Math.round((Date.now() - _unanswered.since) / 60000) + ' 分钟没人回应');
                return;
            }

            console.log('触发主动搭话...');
            S.isProactiveChatRunning = true; // 加锁
            // 请求在途期间（后端先通过 WebSocket 说出这句、再收尾才回应答）用户回了话或有动静，
            // 计数会被清零、时间戳变化：这一句已经有人回应，不再计入。
            var unansweredStampAtSend = _unanswered.at;

            var triggered = false;
            try {
                triggered = await triggerProactiveChat();
            } finally {
                S.isProactiveChatRunning = false; // 解锁
            }

            // 后端真的说了一句才算一次没人回应；让路、跳过、被拒、没发出去的都不算。
            if (_lastTextProactiveDelivered && _unanswered.at === unansweredStampAtSend) {
                _noteUnansweredDelivery();
            }

            // 三段式 level 推进（仅在实际发送了请求时才推进）：
            //   tier 1 (level < cap1): 每次必升 — 确定性爬升阶段
            //   tier 2 (cap1 ≤ level < cap2): 9% 概率升级 — 慢区，长时间停留
            //   tier 3 (level ≥ cap2): 每次必升 — 快区，快速逼近 60min 硬顶
            // 屏幕专注态固定模式下不动 level（由 next_schedule_fixed_mode
            // 反向通知后续 reset），让用户离开屏幕态回到常规态时 backoff
            // 不会带着旧值。
            //
            // ⚠️ 用本轮调度时捕获的 ``fixedMode`` 而非已被响应同步过的
            // ``S.proactiveFixedScheduleMode``：本轮的 level 推进决策应该基于
            // 「这一 round 是按哪种模式调度的」而不是「返回后的最新模式」。
            // 否则 fixed → tier 切换的那一跳会误升一级，下一轮 tier 不能从
            // 干净的 base 起步。CodeRabbit Minor review: PR #1327。
            if (triggered && !fixedMode) {
                var currentCaps = computeBackoffCaps(S.proactiveChatInterval);
                var currentCap1 = currentCaps.cap1;
                var currentCap2 = currentCaps.cap2;

                if (S.proactiveChatBackoffLevel < currentCap1) {
                    S.proactiveChatBackoffLevel++;
                } else if (S.proactiveChatBackoffLevel < currentCap2) {
                    if (Math.random() < BACKOFF_P_SLOW) {
                        S.proactiveChatBackoffLevel++;
                        console.log('[ProactiveChat] 慢区概率升级命中，退避级别升至 ' + S.proactiveChatBackoffLevel);
                    }
                } else {
                    S.proactiveChatBackoffLevel++;
                }
            }

            // 安排下一次
            scheduleProactiveChat();
        }, delay);
    }
    mod.scheduleProactiveChat = scheduleProactiveChat;

    // ======================== getAvailablePersonalPlatforms ========================

    /**
     * 获取个人媒体cookies所有可用平台的函数
     */
    async function getAvailablePersonalPlatforms() {
        try {
            var response = await fetch('/api/auth/cookies/status');
            if (!response.ok) return [];

            var result = await response.json();
            var availablePlatforms = [];
            var personalFeedPlatforms = new Set(['bilibili', 'douyin', 'kuaishou', 'weibo', 'reddit', 'twitter']);

            if (result.success && result.data) {
                for (var _ref of Object.entries(result.data)) {
                    var platform = _ref[0];
                    var info = _ref[1];
                    // A credential can belong to a non-feed platform (for example
                    // NetEase Music or Xiaoheihe).  Presence alone must not enable
                    // the personal-dynamics source.
                    if (personalFeedPlatforms.has(platform) && info.has_cookies && info.supports_personal_dynamic === true) {
                        availablePlatforms.push(platform);
                    }
                }
            }
            return availablePlatforms;
        } catch (error) {
            console.error('获取可用平台列表失败:', error);
            return [];
        }
    }
    mod.getAvailablePersonalPlatforms = getAvailablePersonalPlatforms;

    // ======================== triggerProactiveChat ========================

    async function triggerProactiveChat() {
        var requestSent = false;
        _lastTextProactiveDelivered = false;
        var proactiveScreenTimeBeforeInputCancel = null;
        function restoreScreenCooldownAfterInputCancel() {
            if (proactiveScreenTimeBeforeInputCancel !== null) {
                S._lastProactiveChatScreenTime = proactiveScreenTimeBeforeInputCancel;
            }
        }
        try {
            // Capture before any await: clearing chat or switching character retires
            // this response's card offers even when its dialogue already committed.
            var canOfferRecommendations = window.nekoRecommendations
                && typeof window.nekoRecommendations.captureOfferContext === 'function'
                ? window.nekoRecommendations.captureOfferContext() : function () { return false; };
            if (isHomeTutorialFeatureSuppressed()) {
                console.log('[ProactiveChat] 首页新手教程接管中，跳过主动搭话');
                return false;
            }
            if (isNewUserIcebreakerPeriodActive()) {
                console.log('[ProactiveChat] 新用户破冰期未结束，跳过主动搭话');
                return false;
            }

            // 主备协调：本窗口非 leader 时不触发，避免和 Pet 主窗口重复发请求。
            // 这里再 guard 一次是为了防止 leader 切换后旧定时器仍然触发。
            if (!isProactiveLeader()) {
                console.log('[ProactiveChat] 当前不是 leader，跳过触发');
                return;
            }
            // 「请她离开」状态下不触发
            if (isGoodbyeActive()) {
                console.log('[ProactiveChat] goodbye 状态，跳过本次触发');
                return;
            }
            if (S.gameRouteActive) {
                console.log('[ProactiveChat] 游戏路由 active，跳过普通主动搭话');
                return;
            }
            // 旧定时器可能在抑制开始前已排好；语音快速路径不经过 canTriggerProactively，这里统一拦截。
            if (isProactiveChatSuppressed()) {
                console.log('[ProactiveChat] 主动搭话被临时抑制（如小剧场进行中），跳过本次触发');
                return;
            }
            // ── 语音模式快速路径：直接发 voice_mode 请求，后端注入文本触发 ──
            if (S.isRecording) {
                var lanlanName = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
                var voiceModes = [];
                if (canProactiveVisionRunDuringSpeech()) {
                    voiceModes.push('vision');
                    noteProactiveVisionInUse();
                }
                console.log('[ProactiveChat] 语音模式快速路径，modes: [' + voiceModes.join(', ') + ']');
                // 故意不带 base_interval_seconds / 不读 next_schedule_fixed_mode：
                // 语音模式在后端走 voice fast path（system_router.py 4222 行附近），
                // 在 propensity / restricted_screen_only / 抖动 sleep 这一整套门
                // 之前就早退；语音 scheduler 自己也是固定 baseInterval 不带 backoff。
                // 既然两边都不读，发了也是冗余字段。
                var voiceProactiveSec = window.nekoLocalMutationSecurity;
                var voiceProactivePayload = {
                    lanlan_name: lanlanName,
                    enabled_modes: voiceModes,
                    voice_mode: true,
                    // mini-game 邀请的用户级 toggle；后端 _maybe_deliver_mini_game_invite
                    // 与 source-driven sources 解耦，不进 enabled_modes 数组。
                    theater_invite_enabled: !!S.proactiveTheaterInviteEnabled,
                    mini_game_invite_enabled: !!S.proactiveMiniGameInviteEnabled
                };
                _applyProactiveLanguagePayload(voiceProactivePayload, lanlanName);
                async function _sendVoiceProactive() {
                    var hdrs = { 'Content-Type': 'application/json' };
                    if (voiceProactiveSec && typeof voiceProactiveSec.getMutationHeaders === 'function') {
                        try { Object.assign(hdrs, await voiceProactiveSec.getMutationHeaders()); } catch (_) { }
                    }
                    // 取请求头是异步的。这段时间里用户开始输入会刷新截止时间，不能再把搭话送出去。
                    if (_inputSlowdownStillBlocksSend() || _systemQuietBlocksSend()) {
                        return null;
                    }
                    // A switch may have gone off while the headers were
                    // fetched (also before a CSRF retry): drop vision then,
                    // keeping the field as an explicit empty list.
                    if (voiceProactivePayload.enabled_modes.length > 0
                        && !canProactiveVisionRunDuringSpeech()) {
                        voiceProactivePayload.enabled_modes = [];
                    }
                    // Tell the backend a voice call is actually running right now
                    // (read at send time, after the header await). Such requests
                    // are not gated by display-off: Windows blanks the screen
                    // after N minutes without keyboard/mouse input even while the
                    // user is talking. Lock and suspend still gate them.
                    voiceProactivePayload.voice_session_active = !!S.isRecording;
                    return fetch('/api/proactive_chat', {
                        method: 'POST',
                        headers: hdrs,
                        body: JSON.stringify(voiceProactivePayload),
                    });
                }

                var resp = await _sendVoiceProactive();
                if (!resp) {
                    console.log('[ProactiveChat] 语音模式：等待请求头期间用户开始输入或系统刚醒来，取消本次搭话');
                    return false;
                }

                // CSRF-403 retry-once: 只在 error_code === 'csrf_validation_failed'
                // 时调 refreshToken() + 重试一次。其它 403（业务规则、反代、WAF）走
                // 真实失败分支，避免把所有 403 当 benign pass，让 token 过期后
                // proactive 静默停摆到整页刷新为止（CodeRabbit Major on PR #1530）。
                if (resp.status === 403
                    && voiceProactiveSec
                    && typeof voiceProactiveSec.refreshToken === 'function'
                    && await _proactiveIsCsrfValidationFailure(resp)) {
                    try {
                        await voiceProactiveSec.refreshToken();
                        resp = await _sendVoiceProactive();
                    } catch (_) { /* fall through to 403 handling below */ }
                }
                if (!resp) {
                    console.log('[ProactiveChat] 语音模式：等待请求头期间用户开始输入或系统刚醒来，取消本次搭话');
                    return false;
                }

                // HTTP 409 = server try_start_proactive 因并发拒绝（AI 还在响应上一轮 /
                // 另一路 proactive 已占坑，见 main_routers/system_router.py:4241-4247）。
                // 本次请求**根本没真正发起**一次 proactive，标 'pass' 走上游"不计数"
                // 分支自行 schedule，否则 _voiceProactiveNoResponseCount 会被白白消耗
                // 一格、最坏 5 次 server 忙就触发"连续 5 轮无回复，停止主动搭话"。
                //
                // HTTP 403 csrf_validation_failed = 统一守卫拒绝。refresh+retry 仍失败
                // 时归入"server 拒绝"分支：token bootstrap 真没完成 / 配置错位的
                // 启动竞速窗口跟 409 同语义（server 早退、没跑业务）。当 attempt 算
                // 会让 _voiceProactiveNoResponseCount 在 token bootstrap 完成前就
                // 消耗光，触发"5 轮无回复，停止主动搭话"。
                //
                // 非 csrf 的 403（业务规则 / 反代 / WAF）会跳过上面的 retry，落到这里
                // ——也按"不消耗 attempt"处理：这些路径在 proactive 语义里同样表示
                // "server 没真正跑业务"，把它们计入 attempt 既无重试帮助又会污染调度。
                if (resp.status === 409 || resp.status === 403) {
                    console.log('[ProactiveChat] 语音模式 server 拒绝 ('
                        + resp.status + ')，不消耗 attempt');
                    S._voiceProactiveLastResult = 'pass';
                    return false;
                }
                requestSent = true;
                var result = await resp.json();
                if (_isSystemInactivePass(result)) {
                    // Local session asleep / locked / display off: not an attempt.
                    console.log('[ProactiveChat] 语音模式：系统处于非活动状态 (' + (result.system_inactive_reason || '-') + ')，不消耗 attempt');
                    S._voiceProactiveLastResult = 'pass';
                    _deferAfterSystemInactivePass();
                    return false;
                }
                if (result.success && result.action === 'chat' && canOfferRecommendations() && window.nekoRecommendations) {
                    (result.proactive_recommendations || []).slice(0, 3).forEach(function (item) {
                        window.nekoRecommendations.offer(item, result.turn_id);
                    });
                }
                S._voiceProactiveLastResult = result.action || 'unknown';
                console.log('[ProactiveChat] 语音模式结果:', S._voiceProactiveLastResult);
                return true;
            }

            var availableModes = [];
            // 收集所有启用的搭话方式
            // 视觉搭话：需要同时开启主动搭话和自主视觉
            // 同时触发 vision 和 window 模式
            if (holdsProactiveVisionStream()) {
                availableModes.push('vision');
                availableModes.push('window');
                noteProactiveVisionInUse();
            }

            // 新闻搭话：使用微博热议、贴吧与小黑盒首页内容
            if (S.proactiveNewsChatEnabled && S.proactiveChatEnabled) {
                availableModes.push('news');
            }

            // 喵宇宙社区搭话：使用发现页的公开卡牌。
            if (S.proactiveCommunityChatEnabled && S.proactiveChatEnabled) {
                availableModes.push('community');
            }

            // 视频搭话：中文地区使用 B站，非中文地区使用 YouTube 首页 Feed
            if (S.proactiveVideoChatEnabled && S.proactiveChatEnabled) {
                availableModes.push('video');
            }

            // 个人动态搭话：聚合已登录社交平台的账号信息流。
            if (S.proactivePersonalChatEnabled && S.proactiveChatEnabled) {
                // 检查是否有可用的 Cookie 凭证
                var platforms = await getAvailablePersonalPlatforms();
                if (platforms.length > 0) {
                    availableModes.push('personal');
                    console.log('[个人动态] 模式已启用，平台: ' + platforms.join(', '));
                } else {
                    // 如果开关开了但没登录，不把 personal 发给后端，避免后端抓取失败报错
                    console.warn('[个人动态] 开关已开启但未检测到登录凭证，已忽略此模式');
                }
            }
            // 音乐搭话（正在播放或冷却期内不发送 music 模式，避免后端搜歌浪费 + 污染模型上下文）
            console.log('[ProactiveChat] 检查音乐模式: proactiveMusicEnabled=' + S.proactiveMusicEnabled + ', proactiveChatEnabled=' + S.proactiveChatEnabled);
            if (S.proactiveMusicEnabled && S.proactiveChatEnabled) {
                var musicOccupied = isMusicOccupiedNow();
                var musicRateLimited = (typeof window.isMusicRecommendRateLimited === 'function') && window.isMusicRecommendRateLimited();
                var musicCooldown = (typeof window.isMusicCooldown === 'function') && window.isMusicCooldown();
                if (musicOccupied || musicRateLimited || musicCooldown) {
                    console.log('[ProactiveChat] 音乐模式跳过: occupied=' + musicOccupied + ', rateLimited=' + musicRateLimited + ', cooldown=' + musicCooldown);
                } else {
                    console.log('[ProactiveChat] 音乐模式已启用');
                    availableModes.push('music');
                }
            }

            // Meme搭话
            if (S.proactiveMemeEnabled && S.proactiveChatEnabled) {
                console.log('[ProactiveChat] Meme模式已启用');
                availableModes.push('meme');
            }

            // 如果没有选择任何搭话方式，跳过本次搭话——除非 mini-game 邀请独立开着
            // （那条路径与 enabled_modes 解耦，后端短路通道仍可能掷骰投递邀请）。
            if (availableModes.length === 0) {
                if (!S.proactiveMiniGameInviteEnabled && !S.proactiveTheaterInviteEnabled) {
                    console.log('未选择任何搭话方式，跳过本次搭话');
                    return;
                }
                console.log('availableModes 为空但 mini-game 邀请开着，让请求过去走短路通道');
            }

            console.log('主动搭话：启用模式 [' + availableModes.join(', ') + ']，将并行获取所有信息源');

            var lanlanName = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
            var requestBody = {
                lanlan_name: lanlanName,
                enabled_modes: availableModes,
                is_playing_music: (typeof window.isMusicPlaying === 'function') ? window.isMusicPlaying() : false,
                is_music_occupied: isMusicOccupiedNow(),
                current_track: (typeof window.getMusicCurrentTrack === 'function') ? window.getMusicCurrentTrack() : null,
                music_cooldown: (typeof window.isMusicCooldown === 'function') ? window.isMusicCooldown() : false,
                // mini-game 邀请的用户级 toggle；后端 _maybe_deliver_mini_game_invite
                // 与 source-driven sources 解耦，不进 enabled_modes 数组。
                theater_invite_enabled: !!S.proactiveTheaterInviteEnabled,
                mini_game_invite_enabled: !!S.proactiveMiniGameInviteEnabled,
                // 屏幕专注态后端会按 [0, 0.5×base] 注入间隔抖动，需要知道
                // 当前用户配置的 baseInterval。后端 propensity 非屏幕专注态
                // 时忽略此字段。
                base_interval_seconds: S.proactiveChatInterval
            };
            _applyProactiveLanguagePayload(requestBody, lanlanName);

            // 独立计时器：确保 vision/window 模式的屏幕感知间隔不低于 proactiveVisionInterval
            if (availableModes.includes('vision') || availableModes.includes('window')) {
                var now = Date.now();
                var minIntervalMs = S.proactiveVisionInterval * 1000;
                var elapsed = now - S._lastProactiveChatScreenTime;
                if (elapsed < minIntervalMs) {
                    console.log('[ProactiveChat] 屏幕感知间隔不足（已过 ' + Math.round(elapsed / 1000) + '秒，最低 ' + S.proactiveVisionInterval + '秒），本轮跳过 vision/window');
                    availableModes = availableModes.filter(function (m) { return m !== 'vision' && m !== 'window'; });
                    requestBody.enabled_modes = availableModes;
                    if (availableModes.length === 0) {
                        console.log('跳过屏幕感知后无其他可用模式，取消本次搭话');
                        return;
                    }
                }
            }

            // 截图开始前记下撤权序号，发送前比对（见 discardVisionRevokedSince）。
            var visionRevocationSeqAtCapture = proactiveVisionRevocationSeq;

            // 如果包含 vision 模式，需要在前端获取截图和窗口标题
            if (availableModes.includes('vision') || availableModes.includes('window')) {
                var fetchTasks = [];
                var screenshotIndex = -1;
                var windowTitleIndex = -1;

                if (availableModes.includes('vision')) {
                    screenshotIndex = fetchTasks.length;
                    // 带来源版：下面要靠 via 区分「后端整屏兜底」与「流/原生源」，
                    // 光看发送时的 S.selectedScreenSourceId 会把整屏图误判成窗口截图。
                    fetchTasks.push(captureProactiveChatScreenshotWithSource());
                }

                if (availableModes.includes('window')) {
                    windowTitleIndex = fetchTasks.length;
                    fetchTasks.push(fetch('/api/get_window_title')
                        .then(function (r) { return r.json(); })
                        .catch(function () { return { success: false }; }));
                }

                var results = await Promise.all(fetchTasks);

                // await 期间检查状态
                if (!canTriggerProactively()) {
                    console.log('功能已关闭或前置条件不满足，取消本次搭话');
                    return;
                }

                // await 期间用户可能切换模式，重新过滤可用模式
                var latestModes = [];
                if (holdsProactiveVisionStream()) {
                    latestModes.push('vision', 'window');
                }
                if (S.proactiveNewsChatEnabled && S.proactiveChatEnabled) {
                    latestModes.push('news');
                }
                if (S.proactiveCommunityChatEnabled && S.proactiveChatEnabled) {
                    latestModes.push('community');
                }
                if (S.proactiveVideoChatEnabled && S.proactiveChatEnabled) {
                    latestModes.push('video');
                }
                // 个人动态搭话：需要同时开启个人动态
                if (S.proactivePersonalChatEnabled && S.proactiveChatEnabled) {
                    latestModes.push('personal');
                }
                // 音乐搭话（重新检查冷却状态，await 期间可能变化）
                if (S.proactiveMusicEnabled && S.proactiveChatEnabled) {
                    var musicOccupiedNow = isMusicOccupiedNow();
                    var musicRateLimitedNow = (typeof window.isMusicRecommendRateLimited === 'function') && window.isMusicRecommendRateLimited();
                    var musicCooldownNow = (typeof window.isMusicCooldown === 'function') && window.isMusicCooldown();
                    if (!musicOccupiedNow && !musicRateLimitedNow && !musicCooldownNow) {
                        latestModes.push('music');
                    }
                }
                // Meme搭话
                if (S.proactiveMemeEnabled && S.proactiveChatEnabled) {
                    latestModes.push('meme');
                }
                availableModes = availableModes.filter(function (m) { return latestModes.includes(m); });
                requestBody.enabled_modes = availableModes;
                if (availableModes.length === 0) {
                    console.log('await后无可用模式，取消本次搭话');
                    return;
                }

                if (screenshotIndex !== -1 && availableModes.includes('vision')) {
                    var screenshotResult = results[screenshotIndex] || {};
                    var screenshotDataUrl = screenshotResult.dataUrl;
                    if (screenshotDataUrl) {
                        requestBody.screenshot_data = screenshotDataUrl;
                        // 先传窗口约束，Phase 2 前端失联时后端也不能扩大到整屏。
                        requestBody.screenshot_allow_desktop_fallback =
                            screenshotResult.allowDesktopFallback !== false;
                        // captureType 由截图函数在抓帧那一刻定好（见 resolveCaptureTypeFor）。
                        // 这里不再二次推断：抓帧是异步的，等到这一步 S 里的流 / 源
                        // 可能已经换人，拿它解释这张旧图会叠错或漏叠。
                        var captureType = screenshotResult.captureType || null;
                        // 位置在拿到原图后、遮罩之前算好随图返回（见 captureProactiveChatScreenshotWithSource），
                        // 遮罩和其它并行任务都会拖后这里的时间点。
                        var avatarPos = screenshotResult.avatarPositionPinned === true
                            ? (screenshotResult.avatarPosition || null)
                            : (typeof window.getAvatarScreenPosition === 'function'
                                ? window.getAvatarScreenPosition(captureType) : null);
                        if (avatarPos) {
                            requestBody.avatar_position = avatarPos;
                        }
                        if (window.unlockAchievement) {
                            window.unlockAchievement('ACH_SEND_IMAGE').catch(function (err) {
                                console.error('解锁发送图片成就失败:', err);
                            });
                        }
                    } else {
                        // 截图失败，从 enabled_modes 中移除 vision
                        console.log('截图失败，移除 vision 模式');
                        availableModes = availableModes.filter(function (m) { return m !== 'vision'; });
                        requestBody.enabled_modes = availableModes;
                    }
                }

                if (windowTitleIndex !== -1 && availableModes.includes('window')) {
                    var windowTitleResult = results[windowTitleIndex];
                    if (windowTitleResult && windowTitleResult.success && windowTitleResult.window_title) {
                        requestBody.window_title = windowTitleResult.window_title;
                        console.log('视觉搭话附加窗口标题:', windowTitleResult.window_title);
                    } else {
                        // 窗口标题获取失败，从 enabled_modes 中移除 window
                        console.log('窗口标题获取失败，移除 window 模式');
                        availableModes = availableModes.filter(function (m) { return m !== 'window'; });
                        requestBody.enabled_modes = availableModes;
                    }
                }

                if (availableModes.length === 0) {
                    console.log('所有附加模式均失败，移除后无其他可用模式，跳过本次搭话');
                    return;
                }

                // 先占上冷却，避免截图还在飞时下一轮又抓一帧。若请求最终没发出
                // （例如取请求头期间用户开始输入），下面会把这个时间戳还回去。
                if (availableModes.includes('vision') || availableModes.includes('window')) {
                    proactiveScreenTimeBeforeInputCancel = S._lastProactiveChatScreenTime || 0;
                    S._lastProactiveChatScreenTime = Date.now();
                }
            }

            // 发送请求前最终检查：确保功能状态未在 await 期间改变
            if (!canTriggerProactively()) {
                console.log('发送请求前检查失败，取消本次搭话');
                return;
            }

            // 检测用户是否在20秒内有过输入，有过输入则作废本次主动搭话
            var timeSinceLastInput = Date.now() - (window.lastUserInputTime || 0);
            if (timeSinceLastInput < 20000) {
                console.log('主动搭话作废：用户在' + Math.round(timeSinceLastInput / 1000) + '秒前有过输入');
                return;
            }

            // 前面的截图/窗口标题等待期间，播放器可能刚好开始加载或播放。
            // 在序列化请求前使用最新状态收口，避免后端为过期的 music 模式再次搜歌。
            var musicPlayingBeforeRequest = (typeof window.isMusicPlaying === 'function') && window.isMusicPlaying();
            var musicOccupiedBeforeRequest = isMusicOccupiedNow();
            var musicRateLimitedBeforeRequest = (typeof window.isMusicRecommendRateLimited === 'function') && window.isMusicRecommendRateLimited();
            var musicCooldownBeforeRequest = (typeof window.isMusicCooldown === 'function') && window.isMusicCooldown();
            requestBody.is_playing_music = !!musicPlayingBeforeRequest;
            requestBody.is_music_occupied = !!musicOccupiedBeforeRequest;
            requestBody.current_track = (typeof window.getMusicCurrentTrack === 'function') ? window.getMusicCurrentTrack() : null;
            requestBody.music_cooldown = !!musicCooldownBeforeRequest;
            if (musicOccupiedBeforeRequest || musicRateLimitedBeforeRequest || musicCooldownBeforeRequest) {
                requestBody.enabled_modes = requestBody.enabled_modes.filter(function (mode) { return mode !== 'music'; });
                if (requestBody.enabled_modes.length === 0 && !S.proactiveMiniGameInviteEnabled && !S.proactiveTheaterInviteEnabled) {
                    return;
                }
            }

            var proactiveSec = window.nekoLocalMutationSecurity;
            var proactiveBody = JSON.stringify(requestBody);

            async function _sendProactive() {
                var hdrs = { 'Content-Type': 'application/json' };
                if (proactiveSec && typeof proactiveSec.getMutationHeaders === 'function') {
                    try { Object.assign(hdrs, await proactiveSec.getMutationHeaders()); } catch (_) { }
                }
                // 取请求头是异步的。这段时间里用户开始输入会刷新截止时间，不能再把搭话送出去。
                if (_inputSlowdownStillBlocksSend() || _systemQuietBlocksSend()) {
                    return null;
                }
                // 截图、取 header、CSRF 重试期间都可能撤权后又重新开启。
                if (discardVisionRevokedSince(requestBody, visionRevocationSeqAtCapture)) {
                    console.log('截图后视觉授权被撤回过，本次请求不带截图和窗口信息');
                    proactiveBody = JSON.stringify(requestBody);
                }
                return fetch('/api/proactive_chat', {
                    method: 'POST',
                    headers: hdrs,
                    body: proactiveBody,
                });
            }

            var response = await _sendProactive();
            if (!response) {
                restoreScreenCooldownAfterInputCancel();
                console.log('[ProactiveChat] 等待请求头期间用户开始输入或系统刚醒来，取消本次搭话');
                return false;
            }

            // CSRF-403 retry-once: 只在 error_code === 'csrf_validation_failed'
            // 时调 refreshToken() + 重试一次。其它 403 走真实失败分支，避免把所有
            // 403 当 benign pass，让 token 过期后 proactive 静默停摆（CodeRabbit
            // Major on PR #1530）。
            if (response.status === 403
                && proactiveSec
                && typeof proactiveSec.refreshToken === 'function'
                && await _proactiveIsCsrfValidationFailure(response)) {
                try {
                    await proactiveSec.refreshToken();
                    response = await _sendProactive();
                } catch (_) { /* fall through to 403 handling below */ }
            }
            if (!response) {
                restoreScreenCooldownAfterInputCancel();
                console.log('[ProactiveChat] 等待请求头期间用户开始输入或系统刚醒来，取消本次搭话');
                return false;
            }

            // HTTP 409 = server try_start_proactive 因并发拒绝（AI 还在响应上一轮 /
            // 另一路 proactive 已占坑，见 main_routers/system_router.py:4241-4247）。
            // 本次请求**根本没真正发起**一次 proactive——server 在 claim 那一步就早退
            // 了，没跑过 phase 1/2 LLM、没消耗任何上下文资源。若返 true 让上游
            // scheduleProactiveChat 的 `if (triggered)` 判定通过、把 backoffLevel++，
            // 等于"server 一忙就被前端误判成 attempt 用掉一格"，惩罚性升级 backoff 把
            // 节奏整体往后拉，跟 server 实际状态正交、用户体验上变成"server 越忙、AI
            // 越沉默"。这里 requestSent 故意不翻 true、return false 让上游识别为"没
            // 真发"、下一轮按 base interval 重排，不动 level。
            //
            // HTTP 403 csrf_validation_failed = 统一守卫拒绝（refresh+retry 后仍失败）。
            // 跟 409 同语义——server 没跑业务逻辑、没消耗资源；非 csrf 的 403（业务
            // 规则 / 反代 / WAF）会跳过上面的 retry 落到这里，同样按"不消耗 attempt"
            // 处理，避免把"刚开机几秒里 token 没就位 / 部署中间态"惩罚性升级
            // backoff。下一轮 token 通常已到位，按 base interval 重排即可。
            if (response.status === 409 || response.status === 403) {
                console.log('[ProactiveChat] server 拒绝 ('
                    + response.status + ')，不消耗 backoff attempt');
                return false;
            }
            requestSent = true;

            var result = await response.json();

            // 同步下一轮调度模式：后端在 propensity=restricted_screen_only
            // 时会把这个字段置 true，前端 scheduleProactiveChat 据此跳过
            // tier backoff、按 baseInterval 等间隔触发。
            //
            // 字段缺席 ≠ 模式应该回退。短路响应路径（409 try_start_proactive
            // 冲突、voice fast path、game-route active 早退）都不走 _end_proactive，
            // 也就拿不到这个字段——但用户的活动状态没变，把模式硬重置成 false
            // 会让一次并发冲突就把客户端踢出 fixed 模式、被 tier backoff 吞几轮。
            // 改为：只有显式收到 boolean 才同步，缺席时保留旧状态。
            // Codex P2 review: PR #1327。
            if (typeof result.next_schedule_fixed_mode === 'boolean') {
                S.proactiveFixedScheduleMode = result.next_schedule_fixed_mode;
            }

            // Local session asleep / locked / display off: the server did not
            // run the round, so (like 409) do not consume a backoff attempt,
            // and hand back the screenshot cooldown this round reserved.
            if (_isSystemInactivePass(result)) {
                restoreScreenCooldownAfterInputCancel();
                _deferAfterSystemInactivePass();
                console.log('[ProactiveChat] 系统处于非活动状态 (' + (result.system_inactive_reason || '-') + ')，不消耗 backoff attempt');
                return false;
            }

            if (result.success) {
                if (result.action === 'chat') {
                    _lastTextProactiveDelivered = true;
                    console.log('主动搭话已发送:', result.message, result.source_mode ? '(来源: ' + result.source_mode + ')' : '');

                    // A proactive recommendation never starts audio before the user accepts.
                    if (canOfferRecommendations() && window.nekoRecommendations) {
                        (result.proactive_recommendations || []).slice(0, 3).forEach(function (item) {
                            window.nekoRecommendations.offer(item, result.turn_id);
                        });
                    }
                    if (canOfferRecommendations() && (result.source_mode === 'music' || result.source_mode === 'both')) {
                        var normalizedLinks = (result.source_links || []).filter(Boolean);
                        var musicLinks = normalizedLinks.filter(function (link) {
                            return link.url && (link.artist || link.source === '音乐推荐');
                        });
                        if (!musicLinks.length) musicLinks = normalizedLinks.filter(function (link) { return link.url; });
                        if (result.music_recommendation && window.nekoMusicRecommendations) {
                            window.nekoMusicRecommendations.offer(result.music_recommendation, result.turn_id);
                        } else if (musicLinks.length && typeof window.showStatusToast === 'function') {
                            window.showStatusToast(window.t ? window.t('music.recommendation.unavailable') : 'This recommendation is no longer available', 3000);
                        }
                    }

                    // Raw source_links are candidate material, not permission to
                    // display it. If registration or a card offer failed, keep
                    // the committed dialogue without bypassing the user's choice
                    // through legacy image/source attachments.

                    // 后端会直接通过session发送消息和TTS，前端无需处理显示
                } else if (result.action === 'pass') {
                    console.log('AI选择不搭话');
                }
            } else {
                console.warn('主动搭话失败:', result.error);
            }
            return true;
        } catch (error) {
            console.error('主动搭话触发失败:', error);
            return requestSent;
        }
    }
    mod.triggerProactiveChat = triggerProactiveChat;

    // ======================== attachment buffering ========================

    /**
     * 统一 flush 对应 turn_id 的主动搭话附件（表情包、来源卡片）
     */
    function _flushProactiveAttachments(turnId) {
        if (!window._proactiveAttachmentBuffer || !window._proactiveAttachmentBuffer[turnId]) {
            return; // 没有待展示的附件
        }
        
        var attachments = window._proactiveAttachmentBuffer[turnId];
        
        if (attachments.memes && attachments.memes.length > 0) {
            _showMemeBubbles(attachments.memes, turnId);
        }
        
        if (attachments.links && attachments.links.length > 0) {
            setTimeout(function () {
                _showProactiveSourceCards(attachments.links, turnId);
            }, 3000);
        }
        
        // flush 后清理 buffer
        delete window._proactiveAttachmentBuffer[turnId];
    }
    mod._flushProactiveAttachments = _flushProactiveAttachments;

    // ======================== source link card ========================

    /**
     * 在聊天区域临时显示来源链接卡片
     */
    function _showProactiveSourceCards(otherLinks, targetTurnId) {
        try {
            if (window.realisticGeminiCurrentTurnId !== targetTurnId) return;
            var host = window.reactChatWindowHost;
            if (!host || typeof host.appendMessage !== 'function' || !otherLinks.length) return;
            var message = {
                id: 'proactive-source-' + targetTurnId, role: 'assistant',
                author: (window.lanlan_config && window.lanlan_config.lanlan_name) || 'Neko',
                time: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
                turnId: targetTurnId === 'fallback' ? undefined : String(targetTurnId),
                blocks: otherLinks.slice(0, 3).map(function (link) {
                    return { type: 'link', url: link.safeUrl, title: link.title || link.url, siteName: link.source || '' };
                })
            };
            if (typeof window.__nekoMirrorChatAppend === 'function') window.__nekoMirrorChatAppend(host, message);
            else host.appendMessage(message);
        } catch (e) {
            console.warn('Proactive source card could not be displayed:', e);
        }
    }

    /**
     * 向 React 聊天窗追加一条 assistant 图片气泡。
     *
     * 消息构造、头像解析、镜像广播（__nekoMirrorChatAppend 同步到
     * chat.html 等 follower 窗口，见 music_ui.js）与兜底路径都在这里，
     * 调用方只提供 url / 文案 / id 前缀，避免每个图片来源各抄一份会
     * 各自漂移的拷贝。
     * 已知边界（与后端 send_* 的 display-plane 约束一致，见 notify.py）：
     * WS 帧只送达最新连接的窗口，镜像广播经 BroadcastChannel、不跨
     * Electron partition——隔离 partition 内的窗口（如宠物窗）看不到该
     * 气泡，属既有限制。
     * 返回 false 表示 React host 未就绪，调用方走旧 DOM 兜底。
     */
    function _appendReactImageBubble(url, alt, turnId, idPrefix, logTag, logDetail) {
        var host = window.reactChatWindowHost;
        if (!host || typeof host.appendMessage !== 'function') {
            return false;
        }
        var mirrorAppend = window.__nekoMirrorChatAppend;
        var now = new Date();
        var timeStr = now.getHours().toString().padStart(2, '0') + ':' +
            now.getMinutes().toString().padStart(2, '0');
        var assistantName = '';
        if (window.lanlan_config && window.lanlan_config.lanlan_name) assistantName = window.lanlan_config.lanlan_name;
        else if (window._currentCatgirl) assistantName = window._currentCatgirl;
        else if (window.currentCatgirl) assistantName = window.currentCatgirl;
        assistantName = assistantName || 'Neko';
        var avatarUrl = '';
        if (window.appChatAvatar && typeof window.appChatAvatar.getCurrentAvatarDataUrl === 'function') {
            avatarUrl = window.appChatAvatar.getCurrentAvatarDataUrl() || '';
        }
        var msg = {
            id: idPrefix + Date.now() + '-' + Math.random().toString(36).slice(2, 8),
            role: 'assistant',
            author: assistantName,
            time: timeStr,
            createdAt: Date.now(),
            turnId: turnId,
            avatarLabel: assistantName.trim().slice(0, 1).toUpperCase(),
            avatarUrl: avatarUrl || undefined,
            blocks: [{ type: 'image', url: url, alt: alt }],
            status: 'sent'
        };
        if (typeof mirrorAppend === 'function') {
            mirrorAppend(host, msg);
        } else {
            // 兜底：music_ui.js 未就绪时退化为只在本窗口显示
            host.appendMessage(msg);
        }
        console.log(logTag, logDetail);
        return true;
    }
    mod._appendReactImageBubble = _appendReactImageBubble;

    /**
     * 构建旧 DOM 聊天窗的图片气泡脚手架。
     *
     * 气泡结构（message/gemini/attachment 容器、时间戳+🎀 头部、居中图片
     * 容器、currentTurnGeminiAttachments 登记、追加后滚动到底）与图片来源
     * 无关，抽在这里防止每个来源各抄一份后各自漂移。返回 { bubble, img }，
     * 调用方在 img 上挂各自差异化的 click/error 行为（meme 挂的是外链重试
     * + 失败贴纸）。容器存在但不可见（React 聊天窗为主显示时旧容器
     * display:none）时大声警告——否则"渲染成功"日志会制造假安全网。容器
     * 缺失返回 null，由调用方决定如何提示。
     */
    function _createLegacyImageBubble(chatContainer, imgSrc, altText, maxHeight) {
        // 与上方 docstring 及调用方的 `if (!parts)` 守卫对齐：容器缺失时
        // 返回 null（调用方决定如何提示），而不是无条件建气泡。
        if (!chatContainer) {
            return null;
        }
        var imgBubble = document.createElement('div');
        imgBubble.classList.add('message', 'gemini', 'attachment');
        imgBubble.style.padding = '12px';
        imgBubble.style.textAlign = 'left';

        // 复刻 createGeminiBubble 的头部（与 meme 兜底同一来源）
        var now = new Date();
        var timestamp = now.getHours().toString().padStart(2, '0') + ':' +
            now.getMinutes().toString().padStart(2, '0') + ':' +
            now.getSeconds().toString().padStart(2, '0');
        var headerSpan = document.createElement('span');
        headerSpan.textContent = "[" + (window.appChat ? window.appChat.getCurrentTimeString() : timestamp) + "] \uD83C\uDF80 ";
        imgBubble.appendChild(headerSpan);

        var imgOuter = document.createElement('div');
        imgOuter.style.marginTop = '8px';
        imgOuter.style.textAlign = 'center';

        var img = document.createElement('img');
        img.src = imgSrc;
        img.alt = altText;
        img.style.cssText = 'max-width: 100%; max-height: ' + maxHeight + 'px; border-radius: 8px; cursor: pointer; display: inline-block;';
        img.addEventListener('load', function () {
            chatContainer.scrollTop = chatContainer.scrollHeight;
        });

        imgOuter.appendChild(img);
        imgBubble.appendChild(imgOuter);
        chatContainer.appendChild(imgBubble);

        if (window.currentTurnGeminiAttachments) {
            window.currentTurnGeminiAttachments.push(imgBubble);
        }

        chatContainer.scrollTop = chatContainer.scrollHeight;

        if (!chatContainer.offsetParent) {
            console.warn('[LegacyChat] 旧 DOM 聊天容器当前不可见（React 聊天窗为主显示），图片气泡将不可见:', imgSrc);
        }

        return { bubble: imgBubble, img: img };
    }
    mod._createLegacyImageBubble = _createLegacyImageBubble;

    function _showMemeBubbles(memeLinks, targetTurnId) {
        if (window.realisticGeminiCurrentTurnId !== targetTurnId) return;
        // [优化] 不再此处手动 addToHistory，因为正向的对话流(response_text) 已经由 finish_proactive_delivery 记录。
        // 表情包作为 UI 侧挂件展示，无需单独污染 LLM 上下文。
        if (!memeLinks || !Array.isArray(memeLinks) || memeLinks.length === 0) {
            return;
        }

        // 表情包绑定它所属主动搭话轮的 turn_id（与同轮台词共享同一个值：flush 条件是
        // realisticGeminiCurrentTurnId === captureTurnId，而台词的 turnId 也是 String(turn_id)）。
        // compact overlay 靠它判定「新一轮发言才换场、同轮台词不顶掉」。turn_id 缺失（'fallback'/空）
        // 时留 undefined，React 侧回退到旧的「只有用户开口才收起」逻辑。
        var memeTurnId = (targetTurnId !== undefined && targetTurnId !== null
            && targetTurnId !== '' && targetTurnId !== 'fallback')
            ? String(targetTurnId) : undefined;

        // 优先通过 React 聊天窗口 API 显示表情包
        // （PR #780 之后 proactive 只在 leader 触发，meme 只会暂存在 leader
        // 的 _proactiveAttachmentBuffer 里；镜像广播由 _appendReactImageBubble
        // 内部的 __nekoMirrorChatAppend 同步到所有窗口。）
        var host = window.reactChatWindowHost;
        if (host && typeof host.appendMessage === 'function') {
            for (var i = 0; i < memeLinks.length; i++) {
                var meme = memeLinks[i];
                if (!meme || !meme.safeUrl) continue;
                var proxyUrl = '/api/meme/proxy-image?url=' + encodeURIComponent(meme.safeUrl);
                _appendReactImageBubble(
                    proxyUrl, meme.title || 'Meme', memeTurnId, 'meme-',
                    '[Meme] 已展示图片气泡 (React):', meme.title
                );
            }
            return;
        }

        // 回退：旧 DOM 方式（chatContainer 可见时）
        var chatContainer = S.dom.chatContainer || document.getElementById('chatContainer');
        if (!chatContainer) {
            console.warn('[Meme] chatContainer not found, cannot show meme bubbles');
            return;
        }

        for (var i = 0; i < memeLinks.length; i++) {
            (function (meme) {
                if (!meme || !meme.safeUrl) return;

                var proxyUrl = '/api/meme/proxy-image?url=' + encodeURIComponent(meme.safeUrl);
                var parts = _createLegacyImageBubble(chatContainer, proxyUrl, meme.title || 'Meme', 350);
                if (!parts) return;
                var img = parts.img;

                // 【修复】添加重试机制，最多重试 2 次
                var retryCount = 0;
                var maxRetries = 2;

                img.addEventListener('click', function (e) {
                    if (img.dataset.failed === 'true') return;
                    e.preventDefault();
                    if (window.electronShell && window.electronShell.openExternal) {
                        window.electronShell.openExternal(meme.safeUrl);
                    } else {
                        window.open(meme.safeUrl, '_blank', 'noopener,noreferrer');
                    }
                });
                img.addEventListener('error', function () {
                    if (img.dataset.failed) return;
                    retryCount++;
                    if (retryCount <= maxRetries) {
                        console.log('[Meme] 加载失败，重试第', retryCount, '次:', meme.title);
                        // 添加随机参数避免缓存（proxyUrl 已包含 ?url=，所以用 &）
                        img.src = proxyUrl + '&retry=' + retryCount + '&t=' + Date.now();
                    } else {
                        img.dataset.failed = "true";
                        img.src = MEME_LOAD_FAILED_STICKER_URL;
                        Object.assign(img.style, {
                            objectFit: "contain",
                            backgroundColor: "#fff",
                            border: "none",
                            minWidth: "160px",
                            minHeight: "160px",
                            cursor: "default"
                        });
                    }
                });

                // 【修复】拦截图片失效后的点击事件
                img.addEventListener('click', function (e) {
                    if (img.dataset.failed === "true") {
                        e.preventDefault();
                        e.stopPropagation();
                        return false;
                    }
                });

                console.log('[Meme] 已展示图片气泡:', meme.title);
            })(memeLinks[i]);
        }
    }
    mod._showMemeBubbles = _showMemeBubbles;

    // ======================== backoff reset ========================

    /**
     * 重置主动搭话退避级别 + 语音无回复计数，并 reschedule timer；
     * 同时通过 BroadcastChannel 广播，让所有窗口（包括 leader）同步 reset。
     * @param {Object} [opts]
     * @param {boolean} [opts._fromIpc] 标记本次调用源自 IPC 消息，避免回环广播。
     * @param {boolean} [opts.keepUnanswered] 不清没人回应的计数（调用方不是用户的动静）。
     */
    function resetProactiveChatBackoff(opts) {
        // 重置退避级别
        S.proactiveChatBackoffLevel = 0;
        // 语音模式：用户说话了，重置无回复计数
        S._voiceProactiveNoResponseCount = 0;
        S._voiceProactiveBackoffResetVersion =
            (S._voiceProactiveBackoffResetVersion || 0) + 1;
        // 用户发了消息（或做了同等的操作）：没人回应的计数清零，已停下的恢复。
        if (!opts || !opts.keepUnanswered) _resetUnanswered();
        // 重新安排定时器
        scheduleProactiveChat();
        // 跨窗口同步：分发环境下 chat.html 输入只会 reset 它自己这份无用的 state，
        // proactive 真正的计时器在 index.html (leader)。广播 user_input_reset，
        // 让所有窗口（包括 leader）本地再跑一次 reset。_fromIpc 表示本次调用源自
        // IPC 消息，不再回广播，避免回环。
        if (!opts || !opts._fromIpc) {
            _proactiveBroadcast('user_input_reset');
        }
    }
    mod.resetProactiveChatBackoff = resetProactiveChatBackoff;

    // ======================== proactive vision during speech ========================

    var proactiveVisionFrameInFlight = false;
    // Set when a fresh frame was asked for while one was still being captured
    // (e.g. a quick off -> on toggle, which also voids that frame): send the
    // fresh one as soon as the capture in flight finishes.
    var proactiveVisionFrameRetryAfterInFlight = false;

    /**
     * 发送单帧屏幕数据（统一使用 acquireOrReuseCachedStream → captureFrameFromStream → 后端兜底）
     */
    async function sendOneProactiveVisionFrame() {
        if (proactiveVisionFrameInFlight) return;
        proactiveVisionFrameInFlight = true;
        var frameSent = false;
        try {
            if (!canProactiveVisionRunDuringSpeech() || !S.isRecording) {
                stopProactiveVisionDuringSpeech();
                return;
            }
            if (!S.socket || S.socket.readyState !== WebSocket.OPEN) return;
            // 这一帧属于当前这条连接的会话：采集和遮罩期间 connectWebSocket() 可能换掉 S.socket
            // （例如切换角色），帧不能发到新连接上。
            var captureSocket = S.socket;
            // A revocation during this capture voids the frame, even if
            // consent is granted again before it would be sent.
            // Only an actual "not allowed now" stops the heartbeat: after a
            // revoke-then-regrant a newer heartbeat may already be running.
            var revocationSeqAtStart = proactiveVisionRevocationSeq;
            var offSeqAtStart = _speechVisionOffSeq;
            var frameStale = function () {
                return revocationSeqAtStart !== proactiveVisionRevocationSeq
                    || offSeqAtStart !== _speechVisionOffSeq;
            };

            var rememberedWindowCapture = { required: false, allowed: true };
            if (typeof window.prepareRememberedWindowCapture === 'function') {
                rememberedWindowCapture = await window.prepareRememberedWindowCapture();
                if (rememberedWindowCapture && rememberedWindowCapture.required
                    && !rememberedWindowCapture.allowed) {
                    console.warn('[ProactiveVision] 记忆窗口无法确认，停止本次语音视觉帧');
                    return;
                }
            }

            var dataUrl = null;
            // 这一帧来自哪种画面来源，决定 Avatar 坐标怎么映射到截图坐标系。
            // 三条来源判据各不相同且逐级回退，必须在取到画面的那一步就定下来——
            // 发送时的 S.screenCaptureStream / S.selectedScreenSourceId 描述的是
            // 「本会话配置抓什么」，不是「这一帧抓到了什么」。
            var captureType = null;
            // 遮罩（#3474）要知道这一帧来自哪个源、哪条路径，同 captureType 一样在取到画面时钉住。
            var captureSourceId = null;
            var captureVia = null;
            var captureStream = null;
            // 截图前那次取区域在每次抓帧前取（见 retargetScopeMaskSession）。
            var maskScope = { maskSession: null };

            // 优先前端流（缓存流 → Electron源 → 不弹窗）
            var stream = await acquireOrReuseCachedStream({ allowPrompt: false });
            if (stream) {
                // 同上：抓帧是异步的，源 ID 要跟这条流一起钉住，事后再读可能已经换人。
                // 必须在 acquireOrReuseCachedStream 之后取——它自己就会改写这个字段。
                var streamSourceId = S.selectedScreenSourceId;
                var streamMaskSourceId = streamCaptureSourceId(stream);
                retargetScopeMaskSession(maskScope, streamMaskSourceId, 'stream', stream);
                var frame = await captureFrameFromStream(stream, 0.8);
                if (frame && frame.dataUrl) {
                    dataUrl = frame.dataUrl;
                    captureType = window.detectScreenshotCaptureType(stream, streamSourceId);
                    captureSourceId = streamMaskSourceId;
                    captureVia = 'stream';
                    captureStream = stream;
                } else if (S.screenCaptureStream === stream) {
                    // 空帧（黑帧或空壳流），废弃缓存流
                    console.warn('[ProactiveVision] 缓存流提取帧失败，废弃该流');
                    try { stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) { } }); } catch (e) { }
                    S.screenCaptureStream = null;
                    S.screenCaptureStreamLastUsed = null;
                }
            }

            // Native desktop shells return encoded frames instead of a
            // Chromium MediaStream. Do not start that capture once consent is gone.
            if (!dataUrl && S.selectedScreenSourceId && !canProactiveVisionRunDuringSpeech()) {
                stopProactiveVisionDuringSpeech();
                releaseProactiveVisionStream();
                return;
            }
            if (!dataUrl && S.selectedScreenSourceId && frameStale()) return;
            if (!dataUrl && S.selectedScreenSourceId) {
                var desktopProvider = getDesktopProvider();
                if (desktopProvider
                    && desktopProvider.nativeFrameCapture
                    && typeof desktopProvider.captureSourceAsDataUrl === 'function') {
                    // 捕获前先钉住源 ID：下面隔着两个 await，期间用户换源会让
                    // S.selectedScreenSourceId 变掉，事后再读就会拿新源去解释旧帧
                    // （窗口换成屏幕 → 给一张没有 Avatar 的窗口图叠字）。
                    var nativeSourceId = S.selectedScreenSourceId;
                    retargetScopeMaskSession(maskScope, nativeSourceId);
                    try {
                        var direct = await window.captureDesktopSourceWithTimeout(
                            desktopProvider,
                            'captureSourceAsDataUrl',
                            nativeSourceId
                        );
                        if (direct && direct.success && direct.dataUrl) {
                            // 桌面壳的 NativeImage.toDataURL() 通常出 PNG，而后端屏幕数据
                            // 校验只接受 data:image/jpeg;base64,（utils/screenshot_utils.py:120），
                            // 不转码会让整帧被判为「无效的屏幕数据格式」直接丢掉。
                            var nativeDataUrl = await normalizeNativeCaptureDataUrlForStream(direct.dataUrl);
                            if (nativeDataUrl) {
                                dataUrl = nativeDataUrl;
                                captureType = window.detectScreenshotCaptureType(null, nativeSourceId);
                                captureSourceId = nativeSourceId;
                                captureVia = 'native';
                            } else {
                                console.warn('[ProactiveVision] 原生帧转 JPEG 失败，尝试后端兜底');
                            }
                        } else if (typeof window.maybeClearSourceOnNotFound === 'function') {
                            window.maybeClearSourceOnNotFound(direct, '主动视觉原生捕获源已失效');
                        }
                    } catch (directError) {
                        if (typeof window.maybeClearSourceOnNotFound === 'function') {
                            window.maybeClearSourceOnNotFound(
                                { error: directError && directError.message },
                                '主动视觉原生捕获源已失效'
                            );
                        }
                        console.warn('[ProactiveVision] 原生捕获失败，尝试后端兜底:', directError);
                    }
                }
            }

            // Remember-window is a fail-closed boundary. A validated window whose
            // stream/native capture failed must not widen to the full desktop.
            if (!dataUrl && rememberedWindowCapture
                && rememberedWindowCapture.required) {
                console.warn('[ProactiveVision] 记忆窗口捕获失败，停止整桌面兜底');
                return;
            }

            // Do not start a desktop screenshot once consent is gone.
            if (!dataUrl && !canProactiveVisionRunDuringSpeech()) {
                stopProactiveVisionDuringSpeech();
                releaseProactiveVisionStream();
                return;
            }
            if (!dataUrl && frameStale()) return;

            // 后端 pyautogui 兜底
            if (!dataUrl) {
                // 后端整屏图的遮罩区域按 'backend' 口径重取（#3474）：前面按选中源取的那次
                // 对不上这个目标。
                retargetScopeMaskSession(maskScope, null, 'backend');
                var backendResult = await fetchBackendScreenshot();
                dataUrl = backendResult.dataUrl;
                if (dataUrl) {
                    // pyautogui 抓的是整屏桌面，与已选窗口源 / 缓存流都无关，必须显式
                    // 定成 'screen'，否则会被残留的 window:* 源判成不叠加。
                    // 多屏下由 getAvatarScreenPosition 的闸门兜底返回 null。
                    captureType = 'screen';
                    captureSourceId = null;
                    captureVia = 'backend';
                }
                // macOS 403 权限提示
                if (backendResult.status === 403 && !S.screenRecordingPermissionHintShown) {
                    S.screenRecordingPermissionHintShown = true;
                    if (typeof window.showStatusToast === 'function') {
                        window.showStatusToast(window.t ? window.t('app.screenRecordingPermissionDenied') : '\u26A0\uFE0F 屏幕录制权限未授权，请在系统设置中允许屏幕录制', 6000);
                    }
                    console.warn('[ProactiveVision] 后端截图返回 403，请在"系统设置 → 隐私与安全性 → 屏幕录制"中授权 N.E.K.O');
                }
            }

            // 屏幕帧先遮住聊天记录 / 选项区再构造消息（#3474），遮好才发。
            // 与持续屏幕分享共用同一个构造函数，避免两条链路的 avatar_position 口径分叉。
            // 第 3 参传 null：来源已由 captureType 显式给出，不需要再按 sourceId 推断。
            // 遮罩是异步的，所以放在下面这组发送前复查之前，复查覆盖它。
            var visionMessage = null;
            if (dataUrl) {
                var visionInputType = (window.appUtils && window.appUtils.isMobile) ? (window.appUtils.isMobile() ? 'camera' : 'screen') : 'screen';
                visionMessage = await buildMaskedStreamDataMessage(
                    dataUrl, visionInputType, null, captureType,
                    { sourceId: captureSourceId, via: captureVia, session: maskScope.maskSession, stream: captureStream }
                );
            }

            // 教程可能在本次异步采集途中开始：stop 停得掉 interval、停不掉
            // 已在飞的调用，而新方案下设置内存保持真值（开），发送前
            // 必须显式复查抑制闸门，否则这一帧会落在教程期间。命中时还要
            // 把竞态中已存入的屏幕流一并释放（抑制开始时的释放看不到尚未
            // 存入的流），否则 OS 采集指示灯会亮到空闲清理。
            var suppressedByTutorial = isHomeTutorialFeatureSuppressed();
            var visionDisabled = !canProactiveVisionRunDuringSpeech();
            if (visionDisabled || !S.isRecording || suppressedByTutorial) {
                stopProactiveVisionDuringSpeech();
                if (suppressedByTutorial || visionDisabled) releaseProactiveVisionStream();
                return;
            }
            if (frameStale()) {
                console.log('[ProactiveVision] 采集期间发生过撤权，丢弃这一帧');
                return;
            }
            if (rememberedWindowCapture && rememberedWindowCapture.required
                && typeof rememberedWindowCapture.isCurrent === 'function'
                && !rememberedWindowCapture.isCurrent()) {
                console.warn('[ProactiveVision] 记忆窗口身份已变化，丢弃过期语音视觉帧');
                return;
            }
            if (visionMessage && S.socket !== captureSocket) {
                console.log(S.socket
                    ? '[ProactiveVision] 采集期间连接已更换，丢弃这一帧'
                    : '[ProactiveVision] 采集期间连接已关闭，丢弃这一帧');
                return;
            }
            // 上面已确认 S.socket 仍是采集时那条连接。
            if (visionMessage && S.socket.readyState === WebSocket.OPEN) {
                S.socket.send(JSON.stringify(visionMessage));
                frameSent = true;
                console.log('[ProactiveVision] 发送单帧屏幕数据');
            }
        } catch (e) {
            console.error('sendOneProactiveVisionFrame 失败:', e);
        } finally {
            proactiveVisionFrameInFlight = false;
            if (proactiveVisionFrameRetryAfterInFlight) {
                proactiveVisionFrameRetryAfterInFlight = false;
                // The frame in flight already went out (it was not voided):
                // that is the fresh frame, do not send a second one.
                if (!frameSent && S.proactiveVisionFrameTimer) {
                    sendOneProactiveVisionFrame();
                }
            }
        }
    }
    mod.sendOneProactiveVisionFrame = sendOneProactiveVisionFrame;

    function startProactiveVisionDuringSpeech() {
        // 如果已有定时器先清理
        if (S.proactiveVisionFrameTimer) {
            clearInterval(S.proactiveVisionFrameTimer);
            S.proactiveVisionFrameTimer = null;
        }

        // 主备协调：proactive vision 也由 Pet 主窗口负责，chat.html 不参与。
        // 否则两个窗口都会向后端推屏幕帧，带宽和 LLM 调用翻倍。
        if (!isProactiveLeader()) {
            console.log('[ProactiveVision] 当前不是 leader，跳过启动');
            return;
        }

        // 「请她离开」状态下禁止启动
        if (isGoodbyeActive()) {
            return;
        }

        // 首页教程/头像重载运行时抑制期间禁止启动（含 teardown 的模型恢复
        // 窗口：该窗口持久化护栏已放行、内存标志已恢复，但临时教程模型仍在
        // 展示，此时开始的语音会话不应触发屏幕帧推送）。
        if (isHomeTutorialFeatureSuppressed()) {
            return;
        }

        // 仅在条件满足时启动：已开启主动视觉 && 正在录音 && 未手动屏幕共享
        if (!canProactiveVisionRunDuringSpeech() || !S.isRecording) return;
        var screenButton = document.getElementById('screenButton');
        if (screenButton && screenButton.classList.contains('active')) return; // 手动共享时不启动
        noteProactiveVisionInUse();

        S.proactiveVisionFrameTimer = setInterval(async function () {
            // 在每次执行前再做一次检查，避免竞态
            if (!canProactiveVisionRunDuringSpeech() || !S.isRecording || isGoodbyeActive()
                || isHomeTutorialFeatureSuppressed()) {
                stopProactiveVisionDuringSpeech();
                return;
            }
            // leader 切换的兜底：发帧前再核对一次
            if (!isProactiveLeader()) {
                stopProactiveVisionDuringSpeech();
                return;
            }

            // 如果手动开启了屏幕共享，重置计数器（即跳过发送）
            var sb = document.getElementById('screenButton');
            if (sb && sb.classList.contains('active')) {
                // do nothing this tick, just wait for next interval
                return;
            }

            await sendOneProactiveVisionFrame();
        }, S.proactiveVisionInterval * 1000);
    }
    mod.startProactiveVisionDuringSpeech = startProactiveVisionDuringSpeech;

    function stopProactiveVisionDuringSpeech() {
        if (S.proactiveVisionFrameTimer) {
            clearInterval(S.proactiveVisionFrameTimer);
            S.proactiveVisionFrameTimer = null;
        }
    }
    mod.stopProactiveVisionDuringSpeech = stopProactiveVisionDuringSpeech;

    // Tell the backend that proactive vision just went from allowed to not
    // allowed, so a proactive round already in flight (a voice nudge looking
    // at the screen, a text round carrying a screenshot) stops using it. The
    // switches only gate new requests here; privacy mode has its own
    // consent message, which also clears frame caches -- this one does not.
    function invalidateProactiveVisionRounds() {
        if (!S.socket || S.socket.readyState !== WebSocket.OPEN) return;
        try {
            S.socket.send(JSON.stringify({ action: 'proactive_vision_invalidate' }));
        } catch (error) {
            console.warn('[ProactiveVision] in-flight vision invalidation failed:', error);
        }
    }

    // Bring the speech heartbeat in line with the switches after any of them
    // changed (this window's save or another window's saved settings). Off:
    // stop the heartbeat and, on the allowed -> not allowed change, release
    // the screen stream so the capture indicator goes out and end in-flight
    // rounds' screen access on the backend. On: start it when in a call.
    // Settings are saved often, so this must be idempotent.
    var _speechVisionAllowedLast = null;
    // Bumped whenever a sync finds speech vision not allowed (a switch or
    // privacy mode went off), so a frame captured before an off -> on toggle
    // is dropped even though the gate is open again when it completes.
    var _speechVisionOffSeq = 0;
    // Settings load does not run the sync above, so a window can start
    // proactive rounds with vision while _speechVisionAllowedLast is still
    // null. Record "allowed" wherever this window actually starts using the
    // screen (a round asking for vision, the speech heartbeat), so the first
    // switch-off after that still sends the invalidation. Only ever records
    // true: a "not allowed" read during early startup proves nothing.
    function noteProactiveVisionInUse() {
        _speechVisionAllowedLast = true;
    }
    function syncProactiveVisionDuringSpeech() {
        var allowed = canProactiveVisionRunDuringSpeech();
        var wasAllowed = _speechVisionAllowedLast;
        _speechVisionAllowedLast = allowed;
        if (!allowed) {
            _speechVisionOffSeq += 1;
            stopProactiveVisionDuringSpeech();
            if (wasAllowed !== false) {
                // A text-chat screenshot taken before this must not ride its
                // request even if the switches come back on before it is sent
                // (discardVisionRevokedSince).
                proactiveVisionRevocationSeq += 1;
                releaseProactiveVisionStream();
            }
            // Only on a real change seen by this window. Not on its first sync
            // (wasAllowed null), which may run before its settings loaded and
            // would end another window's legitimate round; every open window
            // sees the change through the cross-window sync and sends this.
            // Only when a switch did it: a privacy-mode revocation already
            // sends proactive_vision_consent, which moves the same epoch.
            if (wasAllowed === true && isVisionConsentHeldNow()) {
                invalidateProactiveVisionRounds();
            }
            return;
        }
        if (S.isRecording && !S.proactiveVisionFrameTimer) {
            startProactiveVisionDuringSpeech();
            // Re-enabled during a call: send a fresh frame now instead of
            // after one full interval, so a voice nudge in that gap cannot
            // describe a frame cached before the switch was turned off.
            requestFreshProactiveVisionFrame();
        }
    }

    // Send a fresh frame now, or right after the capture in flight finishes
    // (that one may be voided by an off -> on toggle). Heartbeat only.
    function requestFreshProactiveVisionFrame() {
        if (!S.proactiveVisionFrameTimer) return;
        if (proactiveVisionFrameInFlight) {
            proactiveVisionFrameRetryAfterInFlight = true;
            return;
        }
        sendOneProactiveVisionFrame();
    }

    // Called from a switch the user just turned on (a click, so a capture
    // picker may be shown). In a browser the stream was released when a
    // switch went off, and the captures that use it never prompt, so ask for
    // it here: for the speech heartbeat in a call and for text-chat
    // screenshots outside one (whichever switch was turned on last).
    var _userEnableAcquireInFlight = null;
    function acquireProactiveVisionAfterUserEnable() {
        if (!holdsProactiveVisionStream()) return;
        // A manual share picker, or one opened by an earlier click, is
        // already open: do not open a second one.
        if (typeof window.isScreenSharingStartPending === 'function'
            && window.isScreenSharingStartPending() === true) return;
        if (_userEnableAcquireInFlight) return;
        _userEnableAcquireInFlight = acquireProactiveVisionStream();
        _userEnableAcquireInFlight.finally(function () {
            _userEnableAcquireInFlight = null;
        }).catch(function () { });
        _userEnableAcquireInFlight.then(function (ok) {
            // The frame sent when the switch came back on had no stream yet
            // in a browser; send one now that it is here.
            if (ok === true && S.isRecording) {
                requestFreshProactiveVisionFrame();
            }
        }).catch(function (e) {
            console.warn('[ProactiveVision] 开关开启后重新获取屏幕流失败:', e);
        });
    }
    mod.acquireProactiveVisionAfterUserEnable = acquireProactiveVisionAfterUserEnable;
    mod.syncProactiveVisionDuringSpeech = syncProactiveVisionDuringSpeech;

    function stopProactiveChatSchedule() {
        if (S.proactiveChatTimer) {
            clearTimeout(S.proactiveChatTimer);
            S.proactiveChatTimer = null;
        }
        if (S._voiceSessionInitialTimer) {
            clearTimeout(S._voiceSessionInitialTimer);
            S._voiceSessionInitialTimer = null;
        }
    }
    mod.stopProactiveChatSchedule = stopProactiveChatSchedule;

    // ======================== isWindowsOS ========================

    /**
     * 安全的Windows系统检测函数
     * 优先使用 navigator.userAgentData，然后 fallback 到 navigator.userAgent，最后才用已弃用的 navigator.platform
     * @returns {boolean} 是否为Windows系统
     */
    function isWindowsOS() {
        try {
            // 优先使用现代 API（如果支持）
            if (navigator.userAgentData && navigator.userAgentData.platform) {
                var platform = navigator.userAgentData.platform.toLowerCase();
                return platform.includes('win');
            }

            // Fallback 到 userAgent 字符串检测
            if (navigator.userAgent) {
                var ua = navigator.userAgent.toLowerCase();
                return ua.includes('win');
            }

            // 最后的兼容方案：使用已弃用的 platform API
            if (navigator.platform) {
                var plat = navigator.platform.toLowerCase();
                return plat.includes('win');
            }

            // 如果所有方法都不可用，默认返回false
            return false;
        } catch (error) {
            console.error('Windows检测失败:', error);
            return false;
        }
    }
    mod.isWindowsOS = isWindowsOS;

    // ======================== captureProactiveChatScreenshot ========================

    /**
     * 主动搭话截图函数
     * 优先级：
     *   0a. 复用有效缓存流（屏幕共享活跃时零成本）
     *   0b. 主进程 desktopCapturer 直接对选中源做快照（Electron 桌面 + 用户已选源；最可靠）
     *   1.  acquireOrReuseCachedStream（创建新流：Electron chromeMediaSourceId / getDisplayMedia）
     *   2.  后端 pyautogui 兜底
     *
     * 0b 解决聊天框截图按钮在 Electron 41/Win11 + useSystemPicker 下对窗口源总是
     * 返回整屏的问题；同时也改善此函数走 WS_HOOK / CHAT_CHANNELS.REQUEST_SCREENSHOT
     * 路径时的准确性。
     */
    /**
     * 把「这一帧是怎么抓来的」翻译成 Avatar 坐标的映射方式。
     *
     * 必须在**抓帧的那一刻**用当时的流 / 源算出来：抓帧是异步的，调用方事后再读
     * S.screenCaptureStream / S.selectedScreenSourceId 可能已经换人，会拿新源去
     * 解释旧帧。原生帧的调用点传 stream=null——那条缓存流描述的是另一次捕获，
     * 源被清空时会替原生帧答出 'screen'，给一张窗口图叠上不存在的 Avatar。
     */
    function resolveCaptureTypeFor(via, stream, sourceId) {
        // pyautogui 抓的是整屏桌面，与流 / 已选源都无关。
        if (via === 'backend') return 'screen';
        if (typeof window.detectScreenshotCaptureType === 'function') {
            return window.detectScreenshotCaptureType(stream, sourceId);
        }
        // detect 因加载顺序拿不到时的降级兜底：无流无源即整屏。这条不能删——
        // 后端把「不带坐标」当成明确的否定信号，删了会从「默认整屏叠」静默
        // 变成「永久不叠」。
        return (!stream && !sourceId) ? 'screen' : null;
    }

    // Screen consent from both sides (isVisionConsentHeldNow): the latest
    // saved setting, so another window's revocation counts before its storage
    // event arrives, and this window's own value, so a revocation here counts
    // even if its local save failed or a stale window copied "allowed" back.
    function isProactiveScreenshotBlocked() {
        return isHomeTutorialFeatureSuppressed() || !isVisionConsentHeldNow();
    }

    function declinedProactiveScreenshot() {
        // “不允许”必须保留到后端；普通空图仍表示技术失败、允许原有兜底。
        return { dataUrl: null, via: null, captureType: null, declined: true, allowDesktopFallback: false };
    }

    // 截图前那次取区域（#3474）：在钉住源 ID 之后、紧挨着抓帧之前取，按实际要截的源。
    // 截图前后两次取交集，所以这次取得越贴近抓帧越准；取早了，中途移动或新出现的
    // 区域会让交集变小。每次抓帧尝试都重取，结果记在 captureScope 上由外层使用。
    // 单张截图和语音心跳共用。via 'backend'：后端整屏兜底图，按 backend 口径取（sourceId 恒为 null）。
    function retargetScopeMaskSession(captureScope, sourceId, via, stream) {
        if (!captureScope) return;
        captureScope.maskSession = beginSelfUiMaskSession({
            sourceId: sourceId || null,
            via: via === 'backend' ? 'backend' : 'stream',
            // The stream this attempt captures: a superseded getDisplayMedia
            // stream is not queried (see appCaptureMask.requestDisplayMedia).
            stream: stream || null
        });
    }

    // The source a stream actually captures (#3474 mask queries only), or
    // null when it was not recorded (e.g. a getDisplayMedia stream). Never the
    // selection cache: it may name a different source (a stale selection that
    // fell back to the first screen is cleared, and only the stream knows),
    // and the shell then answers for the wrong frame or, on Linux with several
    // displays, refuses. With null the shell uses its own record of what
    // getDisplayMedia handed this window. captureType (Avatar annotation)
    // still uses the pinned selected source; in the fallback case the two may
    // differ (captureType conservatively becomes null), which is intended.
    function streamCaptureSourceId(stream) {
        var screenMod = window.appScreen;
        var id = screenMod && typeof screenMod.getStreamCaptureSourceId === 'function'
            ? screenMod.getStreamCaptureSourceId(stream) : null;
        return id || null;
    }

    async function captureProactiveChatScreenshotWithSourceInternal(captureScope) {
        var rememberedWindowCapture = { required: false, allowed: true };
        if (typeof window.prepareRememberedWindowCapture === 'function') {
            rememberedWindowCapture = await window.prepareRememberedWindowCapture();
            if (isProactiveScreenshotBlocked()) return declinedProactiveScreenshot();
            if (rememberedWindowCapture && rememberedWindowCapture.required
                && !rememberedWindowCapture.allowed) {
                console.warn('[主动搭话截图] 记忆窗口无法唯一确认，停止本次截图');
                return declinedProactiveScreenshot();
            }
        }

        var allowDesktopFallback = !(rememberedWindowCapture && rememberedWindowCapture.required);

        function rememberedCaptureStillCurrent() {
            return !rememberedWindowCapture
                || !rememberedWindowCapture.required
                || typeof rememberedWindowCapture.isCurrent !== 'function'
                || rememberedWindowCapture.isCurrent();
        }

        // 外层在遮罩（异步）完成后还要再确认一次记忆窗口没换（#3474）。
        captureScope.rememberedCaptureStillCurrent = rememberedCaptureStillCurrent;

        function discardSupersededRememberedFrame(path) {
            if (rememberedCaptureStillCurrent()) return false;
            console.warn('[主动搭话截图] ' + path + ' 完成时记忆窗口已变化，丢弃旧帧');
            return true;
        }

        // 策略 0a: 复用有效缓存流（避免打扰正在进行的屏幕共享）
        if (S.screenCaptureStream && S.screenCaptureStream.active) {
            try {
                var cachedStream = S.screenCaptureStream;
                var cachedSourceId = S.selectedScreenSourceId;
                var tracks = cachedStream.getVideoTracks();
                if (tracks.length > 0 && tracks.some(function (t) { return t.readyState === 'live'; })) {
                    var cachedMaskSourceId = streamCaptureSourceId(cachedStream);
                    retargetScopeMaskSession(captureScope, cachedMaskSourceId, 'stream', cachedStream);
                    var cachedFrame = await captureFrameFromStream(cachedStream, 0.85);
                    if (cachedFrame && cachedFrame.dataUrl) {
                        if (discardSupersededRememberedFrame('缓存流截图')) {
                            return declinedProactiveScreenshot();
                        }
                        S.screenCaptureStreamLastUsed = Date.now();
                        if (window.scheduleScreenCaptureIdleCheck) window.scheduleScreenCaptureIdleCheck();
                        console.log('[主动搭话截图] 缓存流截图成功');
                        return {
                            dataUrl: cachedFrame.dataUrl,
                            via: 'stream',
                            sourceId: cachedMaskSourceId,
                            stream: cachedStream,
                            allowDesktopFallback: allowDesktopFallback,
                            captureType: resolveCaptureTypeFor('stream', cachedStream, cachedSourceId)
                        };
                    }
                }
            } catch (e) { console.warn('[主动搭话截图] 缓存流截图失败，继续:', e); }
        }

        // 策略 0b: 桌面壳直接捕获选中源（Electron / Tauri）
        if (isProactiveScreenshotBlocked()) return declinedProactiveScreenshot();
        var desktopProvider = getDesktopProvider();
        if (S.selectedScreenSourceId && desktopProvider
            && typeof desktopProvider.captureSourceAsDataUrl === 'function') {
            // 捕获前钉住源 ID：下面是异步的，事后再读会拿新源解释旧帧。
            var nativeSourceId = S.selectedScreenSourceId;
            retargetScopeMaskSession(captureScope, nativeSourceId);
            try {
                var direct = await window.captureDesktopSourceWithTimeout(
                    desktopProvider,
                    'captureSourceAsDataUrl',
                    nativeSourceId
                );
                if (direct && direct.success && direct.dataUrl) {
                    if (discardSupersededRememberedFrame('主进程直接捕获')) {
                        return declinedProactiveScreenshot();
                    }
                    console.log('[主动搭话截图] 主进程直接捕获成功:', nativeSourceId);
                    return {
                        dataUrl: direct.dataUrl,
                        via: 'native',
                        sourceId: nativeSourceId,
                        allowDesktopFallback: allowDesktopFallback,
                        captureType: resolveCaptureTypeFor('native', null, nativeSourceId)
                    };
                } else if (direct && direct.error) {
                    console.warn('[主动搭话截图] 主进程直接捕获失败，将回退到流路径:', direct.error);
                    if (typeof window.maybeClearSourceOnNotFound === 'function') {
                        window.maybeClearSourceOnNotFound(direct, '主动搭话截图 capture-source-as-dataurl Source not found');
                    }
                }
            } catch (e) { console.warn('[主动搭话截图] 主进程直接捕获抛错，将回退到流路径:', e); }
        }

        // 策略1: 缓存流 / Electron窗口ID / getDisplayMedia（非user gesture不弹窗）
        if (isProactiveScreenshotBlocked()) return declinedProactiveScreenshot();
        var stream = await acquireOrReuseCachedStream({ allowPrompt: false });
        if (isProactiveScreenshotBlocked()) {
            releaseProactiveVisionStream();
            return declinedProactiveScreenshot();
        }
        if (stream) {
            // 快照必须取在 acquireOrReuseCachedStream 之后——它自己就会改写这个字段。
            var streamSourceId = S.selectedScreenSourceId;
            var streamMaskSourceId = streamCaptureSourceId(stream);
            retargetScopeMaskSession(captureScope, streamMaskSourceId, 'stream', stream);
            var frame = await captureFrameFromStream(stream, 0.85);
            if (frame && frame.dataUrl) {
                if (discardSupersededRememberedFrame('前端流截图')) {
                    return declinedProactiveScreenshot();
                }
                console.log('[主动搭话截图] 前端截图成功');
                return {
                    dataUrl: frame.dataUrl,
                    via: 'stream',
                    sourceId: streamMaskSourceId,
                    stream: stream,
                    allowDesktopFallback: allowDesktopFallback,
                    captureType: resolveCaptureTypeFor('stream', stream, streamSourceId)
                };
            }
            // 黑帧或抓帧失败 → 废弃流，重试一次
            console.warn('[主动搭话截图] 帧提取失败或纯黑帧，废弃缓存流并重试');
            if (S.screenCaptureStream === stream) {
                try { stream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) { }
                S.screenCaptureStream = null;
                S.screenCaptureStreamLastUsed = null;
            }
            if (isProactiveScreenshotBlocked()) return declinedProactiveScreenshot();
            // 重试：会走 Electron sourceId 路径
            stream = await acquireOrReuseCachedStream({ allowPrompt: false });
            if (isProactiveScreenshotBlocked()) {
                releaseProactiveVisionStream();
                return declinedProactiveScreenshot();
            }
            if (stream) {
                var retrySourceId = S.selectedScreenSourceId;
                var retryMaskSourceId = streamCaptureSourceId(stream);
                retargetScopeMaskSession(captureScope, retryMaskSourceId, 'stream', stream);
                frame = await captureFrameFromStream(stream, 0.85);
                if (frame && frame.dataUrl) {
                    if (discardSupersededRememberedFrame('前端流重试截图')) {
                        return declinedProactiveScreenshot();
                    }
                    return {
                        dataUrl: frame.dataUrl,
                        via: 'stream',
                        sourceId: retryMaskSourceId,
                        stream: stream,
                        allowDesktopFallback: allowDesktopFallback,
                        captureType: resolveCaptureTypeFor('stream', stream, retrySourceId)
                    };
                }
                // 二次重试仍然失败，废弃这个流
                console.warn('[主动搭话截图] 二次重试仍失败，废弃流');
                if (S.screenCaptureStream === stream) {
                    try { stream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) { }
                    S.screenCaptureStream = null;
                    S.screenCaptureStreamLastUsed = null;
                }
            }
        }

        // Remember-window is a fail-closed boundary. A validated window whose
        // direct/stream capture failed must not widen to a desktop screenshot.
        if (rememberedWindowCapture && rememberedWindowCapture.required) {
            // 截图期间记忆窗口已换：旧图属于未确认的窗口，必须明确拒绝。
            if (discardSupersededRememberedFrame('记忆窗口捕获失败')) {
                return declinedProactiveScreenshot();
            }
            console.warn('[主动搭话截图] 记忆窗口捕获失败，停止整桌面兜底');
            // 窗口仍是同一个、只是这次没截到：属于技术失败，不是拒绝。后端仍可回用
            // 本轮同窗口旧图，allowDesktopFallback=false 保证不扩大到整桌面。
            return { dataUrl: null, via: null, captureType: null, allowDesktopFallback: false };
        }

        // 策略2: 后端 pyautogui 兜底
        if (isProactiveScreenshotBlocked()) return declinedProactiveScreenshot();
        // 后端整屏图的遮罩区域按 'backend' 口径取（#3474），见外层 captureProactiveChatScreenshotWithSource。
        retargetScopeMaskSession(captureScope, null, 'backend');
        var backendResult = await fetchBackendScreenshot();
        if (backendResult.dataUrl) {
            console.log('[主动搭话截图] 后端截图成功');
            return {
                dataUrl: backendResult.dataUrl,
                via: 'backend',
                sourceId: null,
                captureType: resolveCaptureTypeFor('backend', null, null)
            };
        }

        console.warn('[主动搭话截图] 所有截图方式均失败');
        return { dataUrl: null, via: null, captureType: null };
    }
    async function captureProactiveChatScreenshotWithSource() {
        if (isProactiveScreenshotBlocked()) {
            return declinedProactiveScreenshot();
        }
        // 聊天记录 / 选项区的位置：抓帧前（内层每次抓帧前取，记在 captureScope 上）
        // 和遮罩时各取一次，取交集，只遮两次都覆盖到的部分（#3474，拿不准时少遮）。
        var captureScope = { maskSession: null };
        var shot = await captureProactiveChatScreenshotWithSourceInternal(captureScope);
        // 遮罩必须在返回（即发送）之前完成：调用方拿到的就是要发的那张图。
        if (shot && shot.dataUrl) {
            // Avatar 位置在拿到原图后、遮罩之前算好，随图返回：遮罩是异步的，调用方事后再读会和图对不上。
            // 调用方见到 avatarPositionPinned 就直接用 avatarPosition（null 表示这张图不标注）。
            shot.avatarPosition = typeof window.getAvatarScreenPosition === 'function'
                ? (window.getAvatarScreenPosition(shot.captureType || null) || null) : null;
            shot.avatarPositionPinned = true;
            // 截这张图之前按实际目标取的那次区域。
            var maskSession = captureScope.maskSession;
            var maskedDataUrl = await maskSelfUiInFrame(shot.dataUrl, {
                captureType: shot.captureType || null,
                sourceId: shot.sourceId || null,
                via: shot.via,
                // 浏览器标签页共享时用来判断截的是不是本页（#3474）。
                stream: shot.stream || null,
                // 按这张图抓取时的质量重编码：后端整屏图是 JPEG 80，前端流截图是 0.85。
                // 桌面壳直接截图（via 'native'）通常是 PNG，遮完仍按 PNG 无损输出，质量参数不起作用；
                // 壳给的是 JPEG 时质量未知，按前端单张截图同一档 0.85。
                jpegQuality: shot.via === 'backend' ? 0.8 : 0.85
            }, maskSession);
            if (!maskedDataUrl) {
                shot = { dataUrl: null, via: null, captureType: null, allowDesktopFallback: false };
            } else {
                shot.dataUrl = maskedDataUrl;
            }
            // 遮罩期间记忆窗口换了：这张图属于旧窗口，和内层的同类检查一样明确拒绝。
            if (typeof captureScope.rememberedCaptureStillCurrent === 'function'
                && !captureScope.rememberedCaptureStillCurrent()) {
                console.warn('[主动搭话截图] 遮罩完成时记忆窗口已变化，丢弃旧帧');
                return declinedProactiveScreenshot();
            }
        }
        // 统一结果闸门：缓存帧、原生捕获、前端流和后端截图的所有异步
        // 成功路径都经过这里，避免教程/隐私在抓帧期间开启后返回屏幕内容。
        if (isProactiveScreenshotBlocked()) {
            releaseProactiveVisionStream();
            return declinedProactiveScreenshot();
        }
        return shot;
    }
    mod.captureProactiveChatScreenshotWithSource = captureProactiveChatScreenshotWithSource;

    // 旧契约薄封装：只要 dataUrl 的调用方继续用这个。
    async function captureProactiveChatScreenshot() {
        var res = await captureProactiveChatScreenshotWithSource();
        return res && res.dataUrl ? res.dataUrl : null;
    }
    mod.captureProactiveChatScreenshot = captureProactiveChatScreenshot;

    // ======================== acquireProactiveVisionStream ========================

    /**
     * 主动视觉开关切换时的流生命周期管理
     * 开启时：优先测试后端 pyautogui（静默无弹窗），不可用则通过前端流获取（用户手势上下文可弹 getDisplayMedia）
     */
    async function acquireProactiveVisionStream() {
        if (isHomeTutorialFeatureSuppressed()) return false;
        var rememberedWindowCapture = { required: false, allowed: true };
        if (typeof window.prepareRememberedWindowCapture === 'function') {
            rememberedWindowCapture = await window.prepareRememberedWindowCapture();
            if (rememberedWindowCapture && rememberedWindowCapture.required
                && !rememberedWindowCapture.allowed) {
                console.warn('[主动视觉] 记忆窗口无法确认，停止启用');
                return false;
            }
        }
        if (isHomeTutorialFeatureSuppressed()) return false;

        // Consent may be revoked while the remembered window was being checked.
        if (!holdsProactiveVisionStream()) return false;

        // 策略1: 无记忆窗口约束时测试后端 pyautogui（静默，无弹窗）
        if (!rememberedWindowCapture || !rememberedWindowCapture.required) {
            var backendResult = await fetchBackendScreenshot();
            if (isHomeTutorialFeatureSuppressed()) return false;
            if (!holdsProactiveVisionStream()) return false;
            if (backendResult.dataUrl) {
                console.log('[主动视觉] 后端 pyautogui 可用，无需前端流');
                return true;
            }
        }

        // 策略2: 后端不可用，尝试前端流（用户手势上下文，可弹 getDisplayMedia）
        var stream = await acquireOrReuseCachedStream({ allowPrompt: true });
        // 采集授权/原生流创建期间教程可能开始，开始时的释放看不到晚到的流。
        // 在统一入口复查并释放，覆盖开麦、换麦和视觉开关的所有调用方。
        if (isHomeTutorialFeatureSuppressed()) {
            releaseProactiveVisionStream();
            return false;
        }
        if (stream) {
            // Consent revoked while the picker was open: do not keep the stream.
            if (!holdsProactiveVisionStream()) {
                releaseProactiveVisionStream();
                return false;
            }
            if (rememberedWindowCapture && rememberedWindowCapture.required
                && typeof rememberedWindowCapture.isCurrent === 'function'
                && !rememberedWindowCapture.isCurrent()) {
                console.warn('[主动视觉] 记忆窗口身份已变化，忽略过期流');
                return false;
            }
            console.log('[主动视觉] 前端流获取/复用成功');
            return true;
        }

        console.warn('[主动视觉] 无可用的截图方式');
        return false;
    }
    mod.acquireProactiveVisionStream = acquireProactiveVisionStream;

    // ======================== releaseProactiveVisionStream ========================

    function releaseProactiveVisionStream() {
        // 如果用户手动开启了屏幕共享，不要释放流
        var screenButton = document.getElementById('screenButton');
        if (screenButton && screenButton.classList.contains('active')) {
            console.log('[主动视觉] 手动屏幕共享活跃中，不释放流');
            return;
        }
        // 教程抑制期间设置内存保持用户真值（开），但视觉属于被暂停面：
        // 不能因「设置仍开着」而保留屏幕流，抑制期的 stop 三件套必须真正释放。
        // 浏览器 getDisplayMedia 流释放后需要新的用户手势才能重新申请。
        // 若后端截图也不可用，教程结束后的静默重排无法恢复这条来源，需
        // 用户重新开麦或启用视觉；这里仍释放自动采集以停止 OS 录屏指示。
        var suppressionBlocksVision = isHomeTutorialFeatureSuppressed();

        // A manual share still starting (picker open) may be about to use it;
        // tutorial suppression still releases, as before.
        if (!suppressionBlocksVision
            && typeof window.isScreenSharingStartPending === 'function'
            && window.isScreenSharingStartPending() === true) {
            return;
        }

        // Speech heartbeat or text-chat vision may still use the stream: keep it.
        if (!suppressionBlocksVision && holdsProactiveVisionStream()) {
            console.log('[主动视觉] 主动视觉仍在使用屏幕流，不释放流');
            return;
        }

        if (S.screenCaptureStream) {
            try {
                if (typeof S.screenCaptureStream.getTracks === 'function') {
                    S.screenCaptureStream.getTracks().forEach(function (track) {
                        try { track.stop(); } catch (e) { }
                    });
                }
            } catch (e) {
                console.warn('[主动视觉] 停止 tracks 失败:', e);
            }
            S.screenCaptureStream = null;
            S.screenCaptureStreamLastUsed = null;
            if (S.screenCaptureStreamIdleTimer) {
                clearTimeout(S.screenCaptureStreamIdleTimer);
                S.screenCaptureStreamIdleTimer = null;
            }
            console.log('[主动视觉] 屏幕流已释放');
        }
    }
    mod.releaseProactiveVisionStream = releaseProactiveVisionStream;

    function rearmProactiveVisionAfterSuppression() {
        // 抑制期间开始的录音被视觉闸门拒建定时器，且此后没有周期性重试：
        // 释放时若录音仍在进行必须补挂，否则该会话在用户重开麦克风之前
        // 永远不推视觉帧。启动函数内部会自查 leader/视觉开关/goodbye/
        // 手动共享等全部条件，这里只负责补一次机会。
        // 可静默重建的桌面源/后端截图可以恢复；浏览器 getDisplayMedia
        // 不能由教程解锁事件重新授权，后端不可用时需用户手势重新获取。
        try {
            if (S.isRecording && canProactiveVisionRunDuringSpeech()) {
                startProactiveVisionDuringSpeech();
            }
        } catch (e) {
            console.warn('[Proactive] 教程抑制解除后补挂主动视觉失败:', e);
        }
    }

    window.addEventListener('neko:home-tutorial-features-suppressed', function (event) {
        var detail = event && event.detail ? event.detail : {};
        if (detail.active === true) {
            _homeTutorialSuppressionSources.add(detail.source || 'default');
            stopProactiveChatSchedule();
            stopProactiveVisionDuringSpeech();
        } else if (detail.active === false) {
            _homeTutorialSuppressionSources.delete(detail.source || 'default');
            if (_homeTutorialSuppressionSources.size > 0) return;
            if (S.proactiveChatEnabled && hasAnyChatModeEnabled()) {
                scheduleProactiveChat();
            }
            rearmProactiveVisionAfterSuppression();
        }
    });

    // click-guide 的抑制源是 isNekoClickGuideActive（不走 home-tutorial 事件面），
    // 视觉 tick 闸门会在导览期间停表：它自己的释放事件必须同样补挂，
    // 否则导览期间进行中的录音在其余下会话里永远不再推帧。
    // 聊天定时器若在导览期间到点，触发和重排都会被闸门拦下、不留新表，
    // 释放时也必须重排；调度器尚未初始化时由初始化器负责首次排程。
    window.addEventListener('neko:click-guide-active', function (event) {
        var detail = event && event.detail ? event.detail : {};
        if (detail.active === true) {
            stopProactiveVisionDuringSpeech();
            releaseProactiveVisionStream();
            return;
        }
        if (detail.active !== false) return;
        if (S._proactiveSchedulerInitialized === true && S.proactiveChatEnabled && hasAnyChatModeEnabled()) {
            scheduleProactiveChat();
        }
        rearmProactiveVisionAfterSuppression();
    });

    // 教程的最终释放边：teardown 直接清 isInTutorial/isTutorialRunning，
    // 不经过任何抑制层的 end；而各来源的 features-suppressed false 事件
    // 都可能早于这次最终解锁到达——scheduleProactiveChat 在闸门仍关时
    // 直接返回、不留定时器，早到的重排等于白白停摆。交互锁的 locked:false
    // 转变聚合了全部锁层（pending / isInTutorial / suppression / isTutorialRunning），
    // 是唯一可靠的统一重排与补挂时机。
    // 只认「先锁→后解」的转变：home-tutorial-runtime 模块加载时会同步派发
    // locked:false（reason:'init'），那不是教程释放——彼时 app.js ready()
    // 还没过存储/页面配置屏障，提前武装会吃掉启动宽限（_proactiveStartupDelayApplied），
    // 甚至让定时器在 WebSocket 初始化前就挂着。
    var _homeTutorialLockObserved = null;
    window.addEventListener('neko:home-tutorial-lock-changed', function (event) {
        var detail = event && event.detail ? event.detail : {};
        var locked = detail.locked === true;
        var wasLocked = _homeTutorialLockObserved === true;
        _homeTutorialLockObserved = locked;
        if (locked || !wasLocked) return;
        try {
            // 首启的 pending-lock 超时转变可能早于 app.js ready() 调
            // initProactiveChatScheduler()：调度器未初始化时跳过——初始化器
            // 随后会按设计完成排程（含 _proactiveStartupDelayApplied 启动
            // 宽限），此处强行 scheduleProactiveChat 会吃掉宽限、在
            // WebSocket 就绪前挂上定时器。真正的教程抑制释放必然发生在
            // ready() 之后，不受影响。
            if (S._proactiveSchedulerInitialized !== true) return;
            if (S.proactiveChatEnabled && hasAnyChatModeEnabled()) {
                scheduleProactiveChat();
            }
            rearmProactiveVisionAfterSuppression();
        } catch (e) {
            console.warn('[Proactive] 教程锁释放后恢复调度/补挂视觉失败:', e);
        }
    });

    // ======================== backward-compat window exports ========================

    window.hasAnyChatModeEnabled = hasAnyChatModeEnabled;
    window.resetProactiveChatBackoff = resetProactiveChatBackoff;
    window.stopProactiveChatSchedule = stopProactiveChatSchedule;
    window.startProactiveVisionDuringSpeech = startProactiveVisionDuringSpeech;
    window.stopProactiveVisionDuringSpeech = stopProactiveVisionDuringSpeech;
    window.canProactiveVisionRunDuringSpeech = canProactiveVisionRunDuringSpeech;
    window.holdsProactiveVisionStream = holdsProactiveVisionStream;
    window.syncProactiveVisionDuringSpeech = syncProactiveVisionDuringSpeech;
    window.acquireProactiveVisionAfterUserEnable = acquireProactiveVisionAfterUserEnable;
    window.acquireProactiveVisionStream = acquireProactiveVisionStream;
    window.releaseProactiveVisionStream = releaseProactiveVisionStream;
    window.scheduleProactiveChat = scheduleProactiveChat;
    window.isProactiveLeader = isProactiveLeader;
    window.isProactiveChatSuppressed = isProactiveChatSuppressed;
    // 教程抑制的统一运行时闸门，供 app-screen / app-buttons / app-audio-capture
    // 等按设置值决定保留/申请屏幕流的路径复用（新方案下教程不再改写设置内存，
    // 所有「因为开关是开的所以保留资源」的判断都要显式过这道闸）。
    window.isNekoHomeTutorialProactiveSuppressed = isHomeTutorialFeatureSuppressed;
    mod.isHomeTutorialFeatureSuppressed = isHomeTutorialFeatureSuppressed;
    window.captureCanvasFrame = captureCanvasFrame;
    window.fetchBackendScreenshot = fetchBackendScreenshot;
    window.scheduleScreenCaptureIdleCheck = scheduleScreenCaptureIdleCheck;
    window.captureProactiveChatScreenshot = captureProactiveChatScreenshot;
    window.isWindowsOS = isWindowsOS;
    window.getAvailablePersonalPlatforms = getAvailablePersonalPlatforms;

    // ======================== module export ========================

    // Read-only activity gate for opt-in reviewed PNGTuber idle performances.
    window.getReviewedPNGTuberActivity = function () {
        return { proactiveEnabled: !!S.proactiveChatEnabled, owner: isProactiveLeader(),
            inputAt: reviewedInputAt,
            busy: !!(S.gameRouteActive || isProactiveChatSuppressed() || _isAssistantSpeaking()
                || S.isProactiveChatRunning || (Date.now() - (S.userRecentSpeechTime || 0) < 2000)) };
    };
    window.appProactive = mod;
})();
