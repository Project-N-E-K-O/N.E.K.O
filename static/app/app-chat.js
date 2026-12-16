/**
 * app-chat.js — 聊天辅助与音乐派发模块
 * 保留非阴影活功能：
 *   - getCurrentTimeString()
 *   - ensureUserDisplayName()（请求 /api/characters?language=zh-CN）
 *   - checkAndUnlockFirstDialogueAchievement() / markAssistantVisibleResponse() / 首次交互状态
 *   - dispatchMusicPlayDetailed() / dispatchMusicPlay() / cancelQueuedMusicDispatch() / _musicSearchEpoch
 *
 * 聊天流式与气泡渲染已统一收口至 app-chat-adapter.js 的 window.AssistantTurnPipeline；
 * 本文件对 window.appChat.* / window.* 聊天入口做调用期晚绑定委托，在未加载 adapter 时安全降级。
 */
(function () {
    'use strict';

    const mod = {};

    // ======================== 模块级变量 ========================
    let _musicDispatchId = 0;
    let _queuedMusicDispatchCancel = null;
    let _userDisplayNamePromise = null;

    // 首次交互跟踪
    let isFirstUserInput = true;   // 跟踪是否为用户第一次输入
    let isFirstAIResponse = true;  // 跟踪是否为AI第一次回复
    let firstDialogueUnlockPending = false; // unlockAchievement 尚未就绪时的补偿标记
    let firstDialogueUnlockInFlight = false;
    let firstDialogueUnlocked = false;

    // ======================== 工具函数 ========================

    function getCurrentTimeString() {
        return new Date().toLocaleTimeString('en-US', {
            hour12: false,
            hour: '2-digit',
            minute: '2-digit',
            second: '2-digit'
        });
    }

    function sanitizeDisplayName(value) {
        if (value == null) return '';
        var text = String(value).trim();
        return text;
    }

    function getCurrentUserName() {
        var candidates = [
            window.master_display_name,
            window.lanlan_config && window.lanlan_config.master_display_name,
            window.master_nickname,
            window.lanlan_config && window.lanlan_config.master_nickname,
            window.master_name,
            window.lanlan_config && window.lanlan_config.master_name,
            window.currentUser && (window.currentUser.nickname || window.currentUser.display_name || window.currentUser.displayName || window.currentUser.username || window.currentUser.name),
            window.userProfile && (window.userProfile.nickname || window.userProfile.display_name || window.userProfile.displayName || window.userProfile.username || window.userProfile.name),
            window.appUser && (window.appUser.nickname || window.appUser.display_name || window.appUser.displayName || window.appUser.username || window.appUser.name),
            window.username,
            window.userName,
            window.displayName,
            window.nickname
        ];

        for (var i = 0; i < candidates.length; i += 1) {
            var resolved = sanitizeDisplayName(candidates[i]);
            if (resolved) return resolved;
        }

        try {
            var storageKeys = ['nickname', 'displayName', 'userName', 'username'];
            for (var j = 0; j < storageKeys.length; j += 1) {
                var stored = sanitizeDisplayName(localStorage.getItem(storageKeys[j]));
                if (stored) return stored;
            }
        } catch (_) {}

        return 'You';
    }

    const MASTER_NICKNAME_KEYS = ['昵称', '暱稱', 'Nickname', 'ニックネーム', '닉네임', 'Прозвище', 'Apodo', 'Apelido'];

    function getProfileNickname(profile) {
        if (!profile || typeof profile !== 'object') return '';
        for (var i = 0; i < MASTER_NICKNAME_KEYS.length; i += 1) {
            var val = sanitizeDisplayName(profile[MASTER_NICKNAME_KEYS[i]]);
            if (val) return val;
        }
        var keys = Object.keys(profile);
        var folded = {};
        for (var j = 0; j < keys.length; j += 1) {
            var rawKey = keys[j];
            var foldedKey = String(rawKey).toLowerCase();
            var candidate = sanitizeDisplayName(profile[rawKey]);
            if (candidate && !Object.prototype.hasOwnProperty.call(folded, foldedKey)) {
                folded[foldedKey] = candidate;
            }
        }
        for (var m = 0; m < MASTER_NICKNAME_KEYS.length; m += 1) {
            var targetKey = MASTER_NICKNAME_KEYS[m].toLowerCase();
            if (Object.prototype.hasOwnProperty.call(folded, targetKey)) {
                return folded[targetKey];
            }
        }
        return '';
    }

    function resolveMasterDisplayNameFromProfile(masterProfile) {
        if (!masterProfile || typeof masterProfile !== 'object') return '';
        var nickname = getProfileNickname(masterProfile);
        if (nickname) {
            var firstNickname = nickname.split(',')[0].split('，')[0].trim();
            if (firstNickname) return firstNickname;
        }
        return sanitizeDisplayName(masterProfile['档案名']);
    }

    async function ensureUserDisplayName() {
        if (getCurrentUserName() !== 'You') {
            return getCurrentUserName();
        }

        if (_userDisplayNamePromise) {
            return _userDisplayNamePromise;
        }

        _userDisplayNamePromise = (async function () {
            try {
                var response = await fetch('/api/characters?language=zh-CN', {
                    credentials: 'same-origin'
                });
                if (!response.ok) {
                    throw new Error('HTTP ' + response.status);
                }
                var data = await response.json();
                var masterProfile = data && data['主人'];
                var displayName = resolveMasterDisplayNameFromProfile(masterProfile);
                var profileName = masterProfile && sanitizeDisplayName(masterProfile['档案名']);
                var nickname = masterProfile && getProfileNickname(masterProfile);

                if (displayName) {
                    window.master_display_name = displayName;
                    window.master_name = profileName || displayName;
                    window.master_profile_name = profileName || '';
                    window.master_nickname = nickname || '';
                    window.lanlan_config = window.lanlan_config || {};
                    window.lanlan_config.master_display_name = displayName;
                    window.lanlan_config.master_name = profileName || displayName;
                    window.lanlan_config.master_profile_name = profileName || '';
                    window.lanlan_config.master_nickname = nickname || '';
                }
                return displayName || getCurrentUserName();
            } catch (error) {
                console.warn('[Chat] ensureUserDisplayName failed:', error);
                return getCurrentUserName();
            } finally {
                _userDisplayNamePromise = null;
            }
        })();

        return _userDisplayNamePromise;
    }

    // ======================== 成就 ========================

    /**
     * 检查并解锁首次对话成就。
     * 只由 AI 可见回复路径触发；用户输入路径只负责标记 isFirstUserInput。
     */
    async function checkAndUnlockFirstDialogueAchievement() {
        if (isFirstUserInput || firstDialogueUnlockInFlight || firstDialogueUnlocked) return;

        if (!window.unlockAchievement) {
            if (!firstDialogueUnlockPending) {
                firstDialogueUnlockPending = true;
                var retryAttempts = 0;
                var maxRetryAttempts = 10;
                var retryDelayMs = 500;
                var slowRetryDelayMs = 5000;
                setTimeout(function retryFirstDialogueUnlock() {
                    if (!firstDialogueUnlockPending || firstDialogueUnlocked) {
                        firstDialogueUnlockPending = false;
                        return;
                    }
                    retryAttempts += 1;
                    if (!window.unlockAchievement) {
                        if (retryAttempts >= maxRetryAttempts) {
                            retryAttempts = 0;
                            console.warn('[Achievement] unlockAchievement not ready; continuing first dialogue retry at a slower interval');
                            setTimeout(retryFirstDialogueUnlock, slowRetryDelayMs);
                            return;
                        }
                        setTimeout(retryFirstDialogueUnlock, retryDelayMs);
                        return;
                    }
                    checkAndUnlockFirstDialogueAchievement();
                }, retryDelayMs);
            }
            return;
        }

        firstDialogueUnlockPending = false;
        firstDialogueUnlockInFlight = true;
        var firstDialogueUnlockMessage = (window.t && window.t('console.firstConversationUnlockAchievement')) || 'First conversation detected, unlocking achievement';
        console.log(firstDialogueUnlockMessage);
        try {
            await window.unlockAchievement('ACH_FIRST_DIALOGUE');
            firstDialogueUnlocked = true;
        } catch (error) {
            var achievementUnlockErrorMessage = (window.t && window.t('console.achievementUnlockError')) || 'Achievement unlock error';
            console.error(achievementUnlockErrorMessage, error);
        } finally {
            firstDialogueUnlockInFlight = false;
        }
    }

    function markAssistantVisibleResponse() {
        if (firstDialogueUnlocked) return;
        if (isFirstAIResponse) {
            isFirstAIResponse = false;
            var aiFirstReplyDetectedMessage = (window.t && window.t('console.aiFirstReplyDetected')) || 'AI first reply detected';
            console.log(aiFirstReplyDetectedMessage);
        }
        checkAndUnlockFirstDialogueAchievement();
    }

    // ======================== 音乐播放调度 ========================

    /**
     * 向音频组件派发播放请求 [Async Ready]
     * @param {Object} trackInfo
     * @param {Object} options 
     */
    function musicDispatchResult(ok, reason, canTryNextCandidate) {
        return {
            ok: ok === true,
            reason: reason || '',
            canTryNextCandidate: canTryNextCandidate === true
        };
    }

    async function sendMusicDetailed(trackInfo, options) {
        if (typeof window.sendMusicMessageDetailed === 'function') {
            return window.sendMusicMessageDetailed(trackInfo, true, options);
        }
        var accepted = await window.sendMusicMessage(trackInfo, true, options);
        return musicDispatchResult(accepted === true, accepted === true ? '' : 'player_error', false);
    }

    window.dispatchMusicPlayDetailed = async function (trackInfo, options) {
        options = options || {};
        var getCancellationReason = function () {
            return typeof options.getCancellationReason === 'function' ? options.getCancellationReason() : '';
        };
        var canceled = getCancellationReason();
        if (canceled) return musicDispatchResult(false, canceled, false);

        // 拦截逻辑：如果是主动搭话触发的切歌，且本地正在放歌 / 加载中 /
        // 其他窗口（chat.html 与 index.html 互为兄弟）也在放歌，则拦截。
        // 单纯的 isMusicPlaying() 在"已 dispatch 但 audio 还没 play"的窗口里
        // 会返回 false，导致并发的第二次 dispatch 被放行，最终两首歌同时响。
        //
        // 注意：这是有意的不对称拦截 —— 仅 source==='proactive'（主动搭话）
        // 的推荐会被当前播放拦下；插件 music_play_url、用户在对话里点名的
        // toolkit 播放（app-websocket.js 的 music_command）仍允许直接切歌。
        // 用户/插件意图 > 被动推荐。
        if (options.source === 'proactive') {
            var localPlaying = typeof window.isMusicPlaying === 'function' && window.isMusicPlaying();
            var localPending = typeof window.isMusicPending === 'function' && window.isMusicPending();
            var remoteActive = typeof window.isRemoteMusicActive === 'function' && window.isRemoteMusicActive();
            var rateLimited = typeof window.isMusicRecommendRateLimited === 'function' && window.isMusicRecommendRateLimited();
            if (localPlaying || localPending || remoteActive || rateLimited) {
                console.log('[MusicDispatch] 拦截来自主动搭话的切歌请求 (playing=' + localPlaying + ', pending=' + localPending + ', remote=' + remoteActive + ', rateLimited=' + rateLimited + ')');
                return musicDispatchResult(false, 'busy', false);
            }
        }

        if (!trackInfo || !trackInfo.url) {
            console.warn('[MusicDispatch] 无效的音乐信息，跳过播放');
            return musicDispatchResult(false, 'invalid_track', true);
        }

        var currentDispatchId = ++_musicDispatchId;

        if (window.sendMusicMessage) {
            var result;
            try {
                result = await sendMusicDetailed(trackInfo, options);
            } catch (error) {
                console.error('[MusicDispatch] playback failed:', error);
                result = musicDispatchResult(false, 'player_error', false);
            }
            // proactive 来源成功派发后打上限流时间戳，阻止接下来 18s 内的再次 proactive 推荐
            if (result.ok === true && options.source === 'proactive' && typeof window.markProactiveMusicRecommended === 'function') {
                window.markProactiveMusicRecommended();
            }
            return result;
        } else {
            console.warn('[MusicDispatch] sendMusicMessage \u5C1A\u672A\u5C31\u7EEA\uFF0C\u542F\u52A8\u7B49\u5F85 (ID: ' + currentDispatchId + ')...');

            return new Promise(function (resolve) {
                var settled = false;
                var attempting = false;
                var pollTimer = null;
                var timeoutTimer = null;
                var cancelQueuedDispatch = null;

                var cleanup = function () {
                    if (pollTimer) clearInterval(pollTimer);
                    if (timeoutTimer) clearTimeout(timeoutTimer);
                    window.removeEventListener('music-ui-ready', retryPlay);
                    if (_queuedMusicDispatchCancel === cancelQueuedDispatch) {
                        _queuedMusicDispatchCancel = null;
                    }
                };

                var finish = function (result) {
                    if (settled) return;
                    settled = true;
                    cleanup();
                    resolve(result);
                };

                cancelQueuedDispatch = function () {
                    _musicDispatchId++;
                    finish(musicDispatchResult(false, 'superseded', false));
                };
                _queuedMusicDispatchCancel = cancelQueuedDispatch;

                var retryPlay = async function () {
                    if (settled || attempting) return;
                    var canceled = getCancellationReason();
                    if (canceled) {
                        finish(musicDispatchResult(false, canceled, false));
                        return;
                    }
                    // 门闩校验：只允许最新的 dispatch 请求执行
                    if (currentDispatchId !== _musicDispatchId) {
                        console.log('[MusicDispatch] \u653E\u5F03\u8FC7\u65F6\u7684\u64AD\u653E\u8BF7\u6C42 (ID: ' + currentDispatchId + ')');
                        finish(musicDispatchResult(false, 'superseded', false));
                        return;
                    }

                    if (!window.sendMusicMessage) return;
                    attempting = true;
                    cleanup();
                    console.log('[MusicDispatch] \u63A5\u53E3\u5DF2\u5C31\u7EEA\uFF0C\u8865\u53D1\u64AD\u653E\u8BF7\u6C42 (ID: ' + currentDispatchId + ')');
                    try {
                        var result = await sendMusicDetailed(trackInfo, options);
                        if (result.ok === true && options.source === 'proactive' && typeof window.markProactiveMusicRecommended === 'function') {
                            window.markProactiveMusicRecommended();
                        }
                        finish(result);
                    } catch (error) {
                        console.error('[MusicDispatch] queued playback failed:', error);
                        finish(musicDispatchResult(false, 'player_error', false));
                    }
                };

                pollTimer = setInterval(retryPlay, 500);
                timeoutTimer = setTimeout(function () {
                    finish(musicDispatchResult(false, 'ui_not_ready', false));
                }, 5000);
                window.addEventListener('music-ui-ready', retryPlay, { once: true });
            });
        }
    };

    window.cancelQueuedMusicDispatch = function () {
        if (!_queuedMusicDispatchCancel) {
            _musicDispatchId++;
            return false;
        }
        _queuedMusicDispatchCancel();
        return true;
    };

    window.dispatchMusicPlay = async function (trackInfo, options) {
        var result = await window.dispatchMusicPlayDetailed(trackInfo, options);
        return result.ok === true;
    };

    // ======================== AssistantTurnPipeline 晚绑定委托（缺席时安全降级） ========================

    function getTurnPipeline() {
        return window.AssistantTurnPipeline || null;
    }

    function appendMessage(text, sender, isNewMessage, options) {
        var pipeline = getTurnPipeline();
        if (pipeline && typeof pipeline.appendMessage === 'function') {
            return pipeline.appendMessage(text, sender, isNewMessage, options);
        }
        return false;
    }

    function createGeminiBubble(sentence, options) {
        var pipeline = getTurnPipeline();
        if (pipeline && typeof pipeline.createGeminiBubble === 'function') {
            return pipeline.createGeminiBubble(sentence, options);
        }
        return null;
    }

    function processRealisticQueue(queueVersion) {
        var pipeline = getTurnPipeline();
        if (pipeline && typeof pipeline.processRealisticQueue === 'function') {
            return pipeline.processRealisticQueue(queueVersion);
        }
        return Promise.resolve();
    }

    function appendReactUserMessage(payload) {
        var pipeline = getTurnPipeline();
        if (pipeline && typeof pipeline.appendUserMessage === 'function') {
            return pipeline.appendUserMessage(payload);
        }
        return null;
    }

    function setReactMessageStatus(element, role, status) {
        var pipeline = getTurnPipeline();
        if (pipeline && typeof pipeline.setMessageStatus === 'function') {
            return pipeline.setMessageStatus(element, role, status);
        }
        return undefined;
    }

    // ======================== 导出 ========================

    mod.getCurrentTimeString = getCurrentTimeString;
    mod.createGeminiBubble = createGeminiBubble;
    mod.processRealisticQueue = processRealisticQueue;
    mod.appendMessage = appendMessage;
    mod.appendReactUserMessage = appendReactUserMessage;
    mod.checkAndUnlockFirstDialogueAchievement = checkAndUnlockFirstDialogueAchievement;
    mod.markAssistantVisibleResponse = markAssistantVisibleResponse;
    mod.setReactMessageStatus = setReactMessageStatus;
    mod.ensureUserDisplayName = ensureUserDisplayName;

    /**
     * 标记用户已完成首次输入（供外部模块调用）
     */
    mod.markFirstUserInput = function () {
        if (isFirstUserInput) {
            isFirstUserInput = false;
        }
    };

    /**
     * 查询首次输入/回复状态（供外部模块调用）
     */
    mod.isFirstUserInput = function () { return isFirstUserInput; };
    mod.isFirstAIResponse = function () { return isFirstAIResponse; };

    // 向后兼容：旧代码中直接使用 window.appendMessage 等（调用期晚绑定到 AssistantTurnPipeline）
    window.appendMessage = appendMessage;
    window.createGeminiBubble = createGeminiBubble;
    window.processRealisticQueue = processRealisticQueue;
    window.checkAndUnlockFirstDialogueAchievement = checkAndUnlockFirstDialogueAchievement;
    window.getCurrentTimeString = getCurrentTimeString;
    window.setReactMessageStatus = setReactMessageStatus;

    // 音乐搜索纪元：向后兼容全局变量（原来定义在 app.js IIFE 外部的 currentMusicSearchEpoch）
    if (typeof window._musicSearchEpoch === 'undefined') {
        window._musicSearchEpoch = 0;
    }

    window.appChat = Object.assign(window.appChat || {}, mod);
})();
