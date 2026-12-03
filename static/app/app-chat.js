/**
 * app-chat.js — 聊天/消息渲染模块
 * 从 app.js lines 2135-2634 提取：
 *   - getCurrentTimeString()
 *   - createGeminiBubble()
 *   - processRealisticQueue()
 *   - dispatchMusicPlay()
 *   - processMusicCommands()
 *   - appendMessage()
 *   - checkAndUnlockFirstDialogueAchievement()
 *   - 首次交互跟踪变量
 */
(function () {
    'use strict';

    const mod = {};
    const S = window.appState;
    // const C = window.appConst;  // unused in this module for now

    // ======================== 模块级变量 ========================
    let _musicDispatchId = 0;
    let _queuedMusicDispatchCancel = null;
    let _reactMessageSeq = 0;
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

    function getReactChatHost() {
        return window.reactChatWindowHost || null;
    }

    function sanitizeDisplayName(value) {
        if (value == null) return '';
        var text = String(value).trim();
        return text;
    }

    function getCurrentAssistantName() {
        return sanitizeDisplayName(
            window.__NEKO_TUTORIAL_ASSISTANT_NAME_OVERRIDE__
            || (window.lanlan_config && window.lanlan_config.lanlan_name)
            || window._currentCatgirl
            || window.currentCatgirl
        ) || 'Neko';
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

    function getRoleDisplayName(role, fallbackAuthor) {
        var resolvedFallback = sanitizeDisplayName(fallbackAuthor);
        if (resolvedFallback) return resolvedFallback;
        return role === 'user' ? getCurrentUserName() : getCurrentAssistantName();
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

    function getAssistantAvatarUrl() {
        if (!window.appChatAvatar || typeof window.appChatAvatar.getCurrentAvatarDataUrl !== 'function') {
            return '';
        }
        return window.appChatAvatar.getCurrentAvatarDataUrl() || '';
    }

    function getAssistantAvatarLabel() {
        var name = getCurrentAssistantName();
        var first = Array.from(name || '')[0] || '';
        return first ? first.toUpperCase() : undefined;
    }

    function nextReactMessageId(prefix) {
        _reactMessageSeq += 1;
        return (prefix || 'msg') + '-' + Date.now() + '-' + _reactMessageSeq;
    }

    function getOrAssignReactMessageId(element, prefix) {
        if (!element || element.nodeType !== Node.ELEMENT_NODE) return nextReactMessageId(prefix);
        if (!element.dataset.reactChatMessageId) {
            element.dataset.reactChatMessageId = nextReactMessageId(prefix);
        }
        return element.dataset.reactChatMessageId;
    }

    function extractMessageText(text) {
        return String(text || '')
            .replace(/^\[\d{2}:\d{2}:\d{2}\]\s+[\u{1F380}\u{1F4AC}]\s*/u, '')
            .trim();
    }

    function buildReactTextMessage(messageId, role, author, timeText, text, status) {
        var cleanText = extractMessageText(text);
        if (!cleanText) return null;
        var avatarUrl = role === 'assistant' ? getAssistantAvatarUrl() : '';
        var resolvedAuthor = getRoleDisplayName(role, author);

        return {
            id: messageId,
            role: role,
            author: resolvedAuthor,
            time: timeText || getCurrentTimeString(),
            createdAt: Date.now(),
            avatarLabel: resolvedAuthor ? String(resolvedAuthor).trim().slice(0, 1).toUpperCase() : undefined,
            avatarUrl: avatarUrl || undefined,
            blocks: [
                {
                    type: 'text',
                    text: cleanText
                }
            ],
            status: status
        };
    }

    function appendReactTextMessage(element, role, author, text, status) {
        var host = getReactChatHost();
        if (!host || typeof host.appendMessage !== 'function') return;

        var messageId = getOrAssignReactMessageId(element, role);
        var timeStr = getCurrentTimeString();
        // Cache the initial timestamp on the element so updateReactTextMessage can reuse it
        if (element && element.dataset) {
            element.dataset.reactChatInitTime = timeStr;
        }
        var message = buildReactTextMessage(messageId, role, author, timeStr, text, status);
        if (!message) return;
        try {
            host.appendMessage(message);
        } catch (error) {
            console.warn('[Chat] React message mirror append failed', error);
        }
    }

    function appendReactUserMessage(payload) {
        var host = getReactChatHost();
        if (!host || typeof host.appendMessage !== 'function') return null;

        payload = payload || {};
        var text = String(payload.text || '').trim();
        var imageUrls = Array.isArray(payload.imageUrls) ? payload.imageUrls.filter(Boolean) : [];
        if (!text && imageUrls.length === 0) return null;

        var author = getCurrentUserName();
        var blocks = [];

        if (text) {
            blocks.push({
                type: 'text',
                text: text
            });
        }

        imageUrls.forEach(function (url, index) {
            var translatedAlt = window.t ? window.t('chat.pendingImageAlt', { index: index + 1 }) : '';
            blocks.push({
                type: 'image',
                url: String(url),
                alt: (typeof translatedAlt === 'string' && translatedAlt ? translatedAlt : '图片 ' + (index + 1))
            });
        });

        return host.appendMessage({
            id: payload.id ? String(payload.id) : nextReactMessageId('user'),
            role: 'user',
            author: author,
            time: payload.time ? String(payload.time) : getCurrentTimeString(),
            createdAt: Date.now(),
            avatarLabel: String(author).trim().slice(0, 1).toUpperCase(),
            blocks: blocks,
            status: payload.status ? String(payload.status) : 'sent'
        });
    }

    function updateReactTextMessage(element, role, author, text, status) {
        var host = getReactChatHost();
        if (!host || typeof host.updateMessage !== 'function' || !element) return;

        var messageId = getOrAssignReactMessageId(element, role);
        // Reuse the stable timestamp from the initial append to avoid time drift during streaming
        var stableTime = (element.dataset && element.dataset.reactChatInitTime) || getCurrentTimeString();
        var message = buildReactTextMessage(messageId, role, author, stableTime, text, status);
        if (!message) return;

        host.updateMessage(messageId, {
            author: message.author,
            time: message.time,
            avatarUrl: message.avatarUrl,
            blocks: message.blocks,
            status: status
        });
    }

    function setReactMessageStatus(element, role, status) {
        var host = getReactChatHost();
        if (!host || typeof host.updateMessage !== 'function' || !element) return;

        var messageId = getOrAssignReactMessageId(element, role);
        host.updateMessage(messageId, {
            status: status
        });
    }

    function refreshReactAssistantAvatars() {
        var host = getReactChatHost();
        if (!host || typeof host.getState !== 'function' || typeof host.updateMessage !== 'function') return;

        var avatarUrl = getAssistantAvatarUrl();
        var author = getCurrentAssistantName();
        var avatarLabel = getAssistantAvatarLabel();
        var snapshot = host.getState();
        if (!snapshot || !Array.isArray(snapshot.messages)) return;

        // 与 app-chat-adapter.js 保持一致：头像/昵称没变的消息不发 update，
        // 否则每次窗口聚焦都会让聊天窗整窗重解析并重渲染全部消息。
        snapshot.messages.forEach(function (message) {
            if (!message || message.role !== 'assistant') return;
            if (message.author === author
                    && message.avatarLabel === avatarLabel
                    && (message.avatarUrl || '') === (avatarUrl || '')) {
                return;
            }
            host.updateMessage(message.id, {
                author: author,
                avatarLabel: avatarLabel,
                avatarUrl: avatarUrl || undefined
            });
        });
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

    // ======================== 气泡创建 ========================

    function createGeminiBubble(sentence) {
        const chatContainer = S.dom.chatContainer;
        const messageDiv = document.createElement('div');
        messageDiv.classList.add('message', 'gemini');
        const cleanSentence = (sentence || '').replace(/\[play_music:[^\]]*(\]|$)/g, '');
        messageDiv.textContent = "[" + getCurrentTimeString() + "] \u{1F380} " + cleanSentence;
        chatContainer.appendChild(messageDiv);
        appendReactTextMessage(messageDiv, 'assistant', getCurrentAssistantName(), messageDiv.textContent);
        window.currentGeminiMessage = messageDiv;

        // ========== 追踪本轮气泡 ==========
        window.currentTurnGeminiBubbles = window.currentTurnGeminiBubbles || [];
        window.currentTurnGeminiBubbles.push(messageDiv);
        if (typeof window.ensureAssistantTurnStarted === 'function') {
            window.ensureAssistantTurnStarted('create_gemini_bubble');
        }

        // AI 可见回复出现时才尝试解锁首次对话成就
        markAssistantVisibleResponse();
    }

    function normalizeGeminiText(s) {
        return (s || '').replace(/\r\n/g, '\n');
    }

    function sanitizeGeminiChunk(rawText, options) {
        options = options || {};
        var consumePending = options.consumePending !== false;
        var s = normalizeGeminiText(rawText);
        if (window._pendingMusicCommand) {
            s = window._pendingMusicCommand + s;
            if (consumePending) {
                window._pendingMusicCommand = '';
            }
        }
        var m = s.match(/\[[^\]]*$/);
        if (m) {
            var partial = m[0].toLowerCase();
            var target = "[play_music:";
            if (partial.startsWith(target) || target.startsWith(partial)) {
                if (consumePending) {
                    window._pendingMusicCommand = m[0];
                }
                s = s.slice(0, m.index);
            }
        }
        return s.replace(/\[play_music:[^\]]*(\]|$)/g, '');
    }

    function cleanMusicFromChunk(rawText) {
        return sanitizeGeminiChunk(rawText, { consumePending: true });
    }

    // ======================== 拟真输出队列 ========================

    function createRealisticQueueOwnerToken() {
        return 'realistic-queue-' + Date.now() + '-' + Math.random().toString(36).slice(2);
    }

    async function processRealisticQueue(queueVersion) {
        queueVersion = queueVersion || (window._realisticGeminiVersion || 0);
        if (window._realisticProcessingOwner) return;

        const processingOwner = createRealisticQueueOwnerToken();
        window._realisticProcessingOwner = processingOwner;
        window._isProcessingRealisticQueue = true;

        const chatContainer = S.dom.chatContainer;

        try {
            while (window._realisticGeminiQueue && window._realisticGeminiQueue.length > 0) {
                if (window._realisticProcessingOwner !== processingOwner) {
                    break;
                }
                if ((window._realisticGeminiVersion || 0) !== queueVersion) {
                    break;
                }
                // 基于时间戳的延迟：确保每句之间至少间隔2秒
                const now = Date.now();
                const timeSinceLastBubble = now - (window._lastBubbleTime || 0);
                if (window._lastBubbleTime > 0 && timeSinceLastBubble < 2000) {
                    await new Promise(function (resolve) { setTimeout(resolve, 2000 - timeSinceLastBubble); });
                }

                if ((window._realisticGeminiVersion || 0) !== queueVersion) {
                    break;
                }
                if (window._realisticProcessingOwner !== processingOwner) {
                    break;
                }

                const s = window._realisticGeminiQueue.shift();
                if (s && (window._realisticGeminiVersion || 0) === queueVersion) {
                    // 在修改 DOM 之前记录用户是否在底部附近
                    var _wrap = chatContainer.parentElement;
                    var wasNearBottom = _wrap && (_wrap.scrollHeight - _wrap.scrollTop - _wrap.clientHeight) < 60;
                    createGeminiBubble(s);
                    // 仅在用户之前已处于底部附近时自动滚动
                    if (wasNearBottom && _wrap) {
                        _wrap.scrollTop = _wrap.scrollHeight;
                    }
                    window._lastBubbleTime = Date.now();
                }
            }
        } finally {
            // 只有当前 owner 仍然匹配时，才说明处理中没有被外部路径接管。
            // 这时才允许当前实例释放 owner/lock 并决定是否继续拉起下一轮处理。
            if (window._realisticProcessingOwner === processingOwner) {
                window._realisticProcessingOwner = null;
                if (window._isProcessingRealisticQueue) {
                    window._isProcessingRealisticQueue = false;
                    if (window._realisticGeminiQueue && window._realisticGeminiQueue.length > 0) {
                        processRealisticQueue(window._realisticGeminiVersion || 0);
                    }
                }
            }
        }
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
        // 的推荐会被当前播放拦下；插件 music_play_url、
        // [play_music:] 指令等（app-websocket.js 的 dispatchMusicPlay 调用不带
        // source 字段）仍允许直接切歌。用户/插件意图 > 被动推荐。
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

    // ======================== 音乐指令解析 ========================

    /**
     * 解析并处理 AI 文本中的音乐播放指令
     *
     * 【当前状态 - 预留功能】
     * 此函数目前未被调用。当前主动搭话音乐功能走的是另一条路径：
     *   后端 proactive_chat_prompt_music → 返回搜索关键词 → 后端搜索 → source_links → 前端播放
     *
     * 【未来用途】
     * 当需要在普通对话中让 AI 主动触发音乐播放时，需要在角色系统提示词中添加指令说明，
     * 让 AI 输出 [play_music: {"name": "歌曲名", "artist": "歌手名"}] 格式的指令。
     * 届时在消息处理流程中调用此函数即可解析并播放音乐。
     *
     * 【指令格式】
     * [play_music: {"name": "歌曲名", "artist": "歌手名"}]
     * - name: 必填，歌曲名称
     * - artist: 可选，歌手名称
     *
     * @param {string} text - 可能包含音乐指令的文本
     */
    window.processMusicCommands = async function (text) {
        if (!text) return;
        var musicRegex = /\[play_music:\s*({[\s\S]*?})\]/g;
        var match;

        function levenshteinDistance(a, b) {
            if (!a || !b) return 999;
            a = a.toLowerCase();
            b = b.toLowerCase();
            if (a === b) return 0;
            var matrix = [];
            for (var i = 0; i <= b.length; i++) {
                matrix[i] = [i];
            }
            for (var j = 0; j <= a.length; j++) {
                matrix[0][j] = j;
            }
            for (var i = 1; i <= b.length; i++) {
                for (var j = 1; j <= a.length; j++) {
                    if (b.charAt(i - 1) === a.charAt(j - 1)) {
                        matrix[i][j] = matrix[i - 1][j - 1];
                    } else {
                        matrix[i][j] = Math.min(
                            matrix[i - 1][j - 1] + 1,
                            matrix[i][j - 1] + 1,
                            matrix[i - 1][j] + 1
                        );
                    }
                }
            }
            return matrix[b.length][a.length];
        }

        function calculateSimilarity(a, b) {
            if (!a || !b) return 0;
            a = a.toLowerCase().trim();
            b = b.toLowerCase().trim();
            if (a === b) return 100;
            var distance = levenshteinDistance(a, b);
            var maxLen = Math.max(a.length, b.length);
            return Math.max(0, Math.round((1 - distance / maxLen) * 100));
        }

        function findBestMatch(tracks, targetName, targetArtist) {
            if (!tracks || tracks.length === 0) return null;
            
            var scoredTracks = tracks.map(function(track) {
                var nameScore = calculateSimilarity(track.name, targetName);
                var artistScore = targetArtist ? calculateSimilarity(track.artist, targetArtist) : 50;
                var totalScore = nameScore * 0.6 + artistScore * 0.4;
                
                if (targetArtist && track.artist) {
                    var artistLower = track.artist.toLowerCase();
                    var targetArtistLower = targetArtist.toLowerCase();
                    if (artistLower.includes(targetArtistLower) || targetArtistLower.includes(artistLower)) {
                        totalScore += 20;
                    }
                }
                
                if (track.name && targetName) {
                    var nameLower = track.name.toLowerCase();
                    var targetNameLower = targetName.toLowerCase();
                    if (nameLower.includes(targetNameLower) || targetNameLower.includes(nameLower)) {
                        totalScore += 15;
                    }
                }
                
                return {
                    track: track,
                    score: Math.min(totalScore, 100),
                    nameScore: nameScore,
                    artistScore: artistScore
                };
            });
            
            scoredTracks.sort(function(a, b) { return b.score - a.score; });
            
            console.log('[Music] 匹配结果排序:');
            scoredTracks.slice(0, 3).forEach(function(item, idx) {
                console.log('  #' + (idx + 1) + ' ' + item.track.name + ' - ' + item.track.artist + ' (总分:' + item.score + ', 歌名:' + item.nameScore + ', 歌手:' + item.artistScore + ')');
            });
            
            return scoredTracks[0].track;
        }

        while ((match = musicRegex.exec(text)) !== null) {
            try {
                var aiTrackInfo = JSON.parse(match[1]);

                if (!aiTrackInfo.name) {
                    console.warn('[Music Parser] 缺少 name 字段，跳过:', match[1]);
                    continue;
                }

                var query = (aiTrackInfo.name + ' ' + (aiTrackInfo.artist || '')).trim();

                if (query) {
                    var myEpoch = ++window._musicSearchEpoch;

                    var response = await fetch('/api/music/search?query=' + encodeURIComponent(query));
                    var result = await response.json();

                    if (myEpoch !== window._musicSearchEpoch) {
                        console.log('[Music] 指令搜索结果过时，已丢弃: "' + query + '"');
                        continue;
                    }

                    if (result.netease_cookie_invalid && typeof window.showStatusToast === 'function') {
                        var now = Date.now();
                        if (!window._cookieWarnLastTime || now - window._cookieWarnLastTime > 300000) {
                            var musiccookieWarnMsg = (window.t && window.t('music.cookieExpired')) || '音乐Cookie已失效';
                            window.showStatusToast(musiccookieWarnMsg, 5000);
                            window._cookieWarnLastTime = now;
                        }
                    }

                    if (!result.success) {
                        console.error('[Music] Search API failed:', result.error);
                        if (window.showStatusToast) {
                            var failMsg = window.safeT ? window.safeT('music.searchFailed', '音乐搜索失败') : '音乐搜索失败';
                            window.showStatusToast(result.message || result.error || failMsg, 3000);
                        }
                        continue;
                    }

                    if (result.data && result.data.length > 0) {
                        var realTrack = findBestMatch(result.data, aiTrackInfo.name, aiTrackInfo.artist);
                        if (!realTrack) {
                            console.warn('[Music] 智能匹配失败，使用第一条结果');
                            realTrack = result.data[0];
                        }
                        console.log('[Music] 指令搜歌最终选择:', realTrack.name, '-', realTrack.artist);

                        if (typeof window.dispatchMusicPlay === 'function') {
                            window.dispatchMusicPlay(realTrack);
                        } else {
                            console.warn('[Music] dispatchMusicPlay 不可用，尝试直接发送');
                            window.sendMusicMessage(realTrack);
                        }
                    } else {
                        if (window.showStatusToast) {
                            var defaultStr = '找不到歌曲: ' + aiTrackInfo.name;
                            var notFoundMsg = window.t ? window.t('music.notFound', {
                                query: aiTrackInfo.name,
                                defaultValue: defaultStr
                            }) : defaultStr;

                            if (typeof notFoundMsg !== 'string') notFoundMsg = defaultStr;
                            window.showStatusToast(notFoundMsg, 3000);
                        }
                    }
                }
            } catch (e) {
                console.error('[Music Parser] 音乐指令解析或请求失败:', e);
            }
        }
    };

    // ======================== appendMessage ========================

    /**
     * 添加消息到聊天界面
     */
    function appendMessage(text, sender, isNewMessage, options) {
        if (typeof isNewMessage === 'undefined') isNewMessage = true;
        options = options || {};

        var chatContainer = S.dom.chatContainer;
        var bubbleCountBefore = window.currentTurnGeminiBubbles ? window.currentTurnGeminiBubbles.length : 0;
        var createdVisibleBubble = false;

        // 在任何 DOM 变更之前快照滚动位置，供尾部通用自动滚动使用
        var _wrapForScroll = chatContainer && chatContainer.parentElement;
        var _wasNearBottom = _wrapForScroll && (_wrapForScroll.scrollHeight - _wrapForScroll.scrollTop - _wrapForScroll.clientHeight) < 60;

        function isMergeMessagesEnabled() {
            if (typeof window.mergeMessagesEnabled !== 'undefined') return window.mergeMessagesEnabled;
            return S.mergeMessagesEnabled;
        }

        function splitIntoSentences(buffer) {
            // 逐字符扫描，尽量兼容中英文标点与流式输入
            var sentences = [];
            var s = normalizeGeminiText(buffer);
            var start = 0;

            var isPunctForBoundary = function (ch) {
                return ch === '\u3002' || ch === '\uFF01' || ch === '\uFF1F' || ch === '!' || ch === '?' || ch === '.' || ch === '\u2026';
            };

            var isBoundary = function (ch, next) {
                if (ch === '\n') return true;
                // 连续标点只在最后一个标点处分段，避免 "！？"、"..." 被拆开
                if (isPunctForBoundary(ch) && next && isPunctForBoundary(next)) return false;
                // 流式输入：缓冲区末尾的标点暂不分段，等下一个 chunk 确认是否为连续标点
                if (isPunctForBoundary(ch) && !next) return false;
                if (ch === '\u3002' || ch === '\uFF01' || ch === '\uFF1F') return true;
                if (ch === '!' || ch === '?') return true;
                if (ch === '\u2026') return true;
                if (ch === '.') {
                    // 英文句点：尽量避免把小数/缩写切断，要求后面是空白/换行/结束/常见结束符
                    if (!next) return true;
                    return /\s|\n|["')\]]/.test(next);
                }
                return false;
            };

            for (var i = 0; i < s.length; i++) {
                var ch = s[i];
                var next = i + 1 < s.length ? s[i + 1] : '';
                if (isBoundary(ch, next)) {
                    var piece = s.slice(start, i + 1);
                    var trimmed = piece.replace(/^\s+/, '').replace(/\s+$/, '');
                    if (trimmed) sentences.push(trimmed);
                    start = i + 1;
                }
            }

            var rest = s.slice(start);
            return { sentences: sentences, rest: rest };
        }

        function looksLikeStructuredRichText(text) {
            // 统一复用 app-chat-text-utils.js 里的唯一实现，避免与 adapter 路径分叉。
            return window.appChatTextUtils.looksLikeStructuredRichText(text);
        }

        function renderStructuredGeminiMessage(fullText) {
            var cleanFullText = normalizeGeminiText(fullText).replace(/\[play_music:[^\]]*(\]|$)/g, '').trim();
            if (!cleanFullText) return;

            // 进入 structured 模式前，收拢本轮旧的拟真气泡（保留最后一个用于升级）
            if (window.currentTurnGeminiBubbles && window.currentTurnGeminiBubbles.length > 1) {
                var host = getReactChatHost();
                var oldBubbles = window.currentTurnGeminiBubbles.slice(0, -1);
                for (var bi = 0; bi < oldBubbles.length; bi++) {
                    var oldBubble = oldBubbles[bi];
                    // 移除 React 镜像消息
                    if (host && typeof host.removeMessage === 'function' && oldBubble.dataset && oldBubble.dataset.reactChatMessageId) {
                        host.removeMessage(oldBubble.dataset.reactChatMessageId);
                    }
                    // 移除 DOM 节点
                    if (oldBubble.parentNode) {
                        oldBubble.parentNode.removeChild(oldBubble);
                    }
                }
                window.currentTurnGeminiBubbles = [window.currentTurnGeminiBubbles[window.currentTurnGeminiBubbles.length - 1]];
            }

            if (!window.currentTurnGeminiBubbles || window.currentTurnGeminiBubbles.length === 0 ||
                !window.currentGeminiMessage || !window.currentGeminiMessage.isConnected) {
                var msgDiv = document.createElement('div');
                msgDiv.classList.add('message', 'gemini');
                msgDiv.textContent = "[" + getCurrentTimeString() + "] \u{1F380} " + cleanFullText;
                chatContainer.appendChild(msgDiv);
                appendReactTextMessage(msgDiv, 'assistant', getCurrentAssistantName(), msgDiv.textContent, 'streaming');

                window.currentGeminiMessage = msgDiv;
                window.currentTurnGeminiBubbles = window.currentTurnGeminiBubbles || [];
                window.currentTurnGeminiBubbles.push(msgDiv);

                markAssistantVisibleResponse();
                return;
            }

            // 时间前缀只在第一条 chunk 上解析一次：此前每 chunk 都对整段
            // textContent 跑一次正则（O(全文)），是流式路径上的二次增长来源。
            var timePrefix = window.currentGeminiMessage.dataset.nekoTimePrefix;
            if (!timePrefix) {
                var prefixMatch = window.currentGeminiMessage.textContent.match(/^\[\d{2}:\d{2}:\d{2}\] \u{1F380} /u);
                timePrefix = prefixMatch ? prefixMatch[0] : "[" + getCurrentTimeString() + "] \u{1F380} ";
                window.currentGeminiMessage.dataset.nekoTimePrefix = timePrefix;
            }
            var legacyText = timePrefix + cleanFullText;
            window.currentGeminiMessage.textContent = legacyText;
            updateReactTextMessage(window.currentGeminiMessage, 'assistant', getCurrentAssistantName(), legacyText, 'streaming');
        }

        // 维护"本轮 AI 回复"的完整文本（用于 turn end 时整段翻译/情感分析）
        if (sender === 'gemini') {
            if (isNewMessage) {
                window._realisticGeminiVersion = (window._realisticGeminiVersion || 0) + 1;
                window._geminiTurnFullText = '';
                window._pendingMusicCommand = '';
                window._structuredGeminiStreaming = false;
                window._turnIsStructured = false;
                // ========== 重置本轮气泡追踪 ==========
                window.currentTurnGeminiBubbles = [];
                window.currentTurnGeminiAttachments = [];
                // 提前复位字幕 turn 状态：neko-assistant-turn-start 事件在
                // 首个 chunk 不可渲染时会延后到首个可见气泡创建才派发，而
                // updateSubtitleStreamingText 在首个 chunk 就会被调用；必须
                // 在此解锁 isCurrentTurnFinalized 闸门，否则上一轮结束留下
                // 的 true 会把本轮首个 chunk 吞掉。
                if (typeof window.beginSubtitleTurn === 'function') {
                    window.beginSubtitleTurn();
                }
            }
            var prevFull = typeof window._geminiTurnFullText === 'string' ? window._geminiTurnFullText : '';
            window._geminiTurnFullText = prevFull + normalizeGeminiText(text);

            // 结构化富文本（markdown / code / table / latex）→ 字幕显示 [markdown] 占位，
            // 不再流式写原文，turn_end 也跳过翻译。检测命中后幂等，不会往回切。
            var streamingText = window._geminiTurnFullText.replace(/\[play_music:[^\]]*(\]|$)/g, '');
            if (!window._turnIsStructured && looksLikeStructuredRichText(streamingText)) {
                window._turnIsStructured = true;
            }

            if (window._turnIsStructured) {
                if (typeof window.markSubtitleStructured === 'function') {
                    window.markSubtitleStructured();
                }
            } else if (typeof window.updateSubtitleStreamingText === 'function') {
                // 把整轮累积的原文流式写入字幕（常驻字幕，跨气泡持续显示）
                // turn 结束时由 app-websocket.js 调用翻译替换；turn-start 事件清空
                window.updateSubtitleStreamingText(streamingText);
            }
        }

        if (sender === 'gemini' && !isMergeMessagesEnabled()) {
            // 拟真输出（合并消息关闭）：流式内容先缓冲，按句号/问号/感叹号/换行等切分，每句一个气泡
            if (isNewMessage) {
                window._realisticGeminiBuffer = '';
                window._realisticGeminiQueue = []; // 新一轮开始时，清空队列
                window._lastBubbleTime = 0; // 重置时间戳，第一句立即显示
                window._pendingMusicCommand = ''; // 新一轮开始时，清空待闭合的音乐指令
            }

            var incoming = normalizeGeminiText(text);

            // 处理未闭合的音乐指令片段
            if (window._pendingMusicCommand) {
                incoming = window._pendingMusicCommand + incoming;
                window._pendingMusicCommand = '';
            }

            // 捕获字符串末尾尚未闭合的任意中括号块（防止 JSON 片段泄漏到聊天气泡）
            var openBracketMatch = incoming.match(/\[[^\]]*$/);
            if (openBracketMatch) {
                var partialText = openBracketMatch[0];
                var normalizedPartial = normalizeGeminiText(partialText).toLowerCase();

                // 这样即使只收到 "[" 或 "[pl"，或者已经包含了部分 JSON 体
                var targetPrefix = "[play_music:";
                var isPlayMusicPrefix =
                    normalizedPartial.startsWith(targetPrefix) ||
                    targetPrefix.startsWith(normalizedPartial);

                if (isPlayMusicPrefix) {
                    window._pendingMusicCommand = partialText;
                    incoming = incoming.slice(0, openBracketMatch.index);
                    console.log('[Music] 拦截到不完整指令片段: ' + partialText);
                }
            }

            var prev = typeof window._realisticGeminiBuffer === 'string' ? window._realisticGeminiBuffer : '';
            var combined = prev + incoming;
            combined = combined.replace(/\[play_music:[^\]]*(\]|$)/g, '');

            var fullTurnText = (typeof window._geminiTurnFullText === 'string' ? window._geminiTurnFullText : '')
                .replace(/\[play_music:[^\]]*(\]|$)/g, '');

            if (looksLikeStructuredRichText(fullTurnText) || looksLikeStructuredRichText(combined)) {
                window._structuredGeminiStreaming = true;
                window._realisticGeminiBuffer = combined;
                window._realisticGeminiQueue = [];
                // 在修改 DOM 之前记录用户是否在底部附近
                var _wrapStructured = chatContainer.parentElement;
                var wasNearBottomStructured = _wrapStructured && (_wrapStructured.scrollHeight - _wrapStructured.scrollTop - _wrapStructured.clientHeight) < 60;
                renderStructuredGeminiMessage(fullTurnText || combined);
                if (wasNearBottomStructured && _wrapStructured) {
                    _wrapStructured.scrollTop = _wrapStructured.scrollHeight;
                }
                return;
            }

            var splitResult = splitIntoSentences(combined);
            window._realisticGeminiBuffer = splitResult.rest;

            if (splitResult.sentences.length > 0) {
                window._realisticGeminiQueue = window._realisticGeminiQueue || [];
                window._realisticGeminiQueue.push.apply(window._realisticGeminiQueue, splitResult.sentences);
                processRealisticQueue(window._realisticGeminiVersion || 0);
                createdVisibleBubble = (window.currentTurnGeminiBubbles ? window.currentTurnGeminiBubbles.length : 0) > bubbleCountBefore;
            }
        } else if (sender === 'gemini' && isMergeMessagesEnabled() && isNewMessage) {
            // 合并消息开启：新一轮开始时，清空拟真缓冲，防止残留
            window._realisticGeminiBuffer = '';
            window._realisticGeminiQueue = [];
            window._lastBubbleTime = 0;

            // 1. 清洗文本（含未闭合指令片段的拦截）
            var cleanNewText = cleanMusicFromChunk(text);

            // 2. 只有当清洗后还有实质性文本时，才去创建气泡 DOM；否则清空指针以避免误追加
            if (cleanNewText.trim()) {
                var messageDiv = document.createElement('div');
                messageDiv.classList.add('message', 'gemini');
                messageDiv.textContent = "[" + getCurrentTimeString() + "] \u{1F380} " + cleanNewText;

                chatContainer.appendChild(messageDiv);
                appendReactTextMessage(messageDiv, 'assistant', getCurrentAssistantName(), messageDiv.textContent, 'streaming');
                window.currentGeminiMessage = messageDiv;

                // ========== 追踪本轮气泡 ==========
                window.currentTurnGeminiBubbles.push(messageDiv);
                createdVisibleBubble = true;
                markAssistantVisibleResponse();
            } else {
                window.currentGeminiMessage = null;
            }
        } else if (sender === 'gemini' && isMergeMessagesEnabled()) {
            // 【核心重构】不再依赖 isNewMessage 标志，而是根据"本轮是否已有气泡"来决策。
            // 解决首个 chunk 被清洗为空（纯指令）时导致的渲染坠落 Bug
            var cleanText = cleanMusicFromChunk(text);

            // 场景 A: 本轮尚未创建气泡
            if (!window.currentTurnGeminiBubbles || window.currentTurnGeminiBubbles.length === 0) {
                if (cleanText.trim()) {
                    var msgDiv = document.createElement('div');
                    msgDiv.classList.add('message', 'gemini');
                    msgDiv.textContent = "[" + getCurrentTimeString() + "] \u{1F380} " + cleanText;
                    chatContainer.appendChild(msgDiv);
                    appendReactTextMessage(msgDiv, 'assistant', getCurrentAssistantName(), msgDiv.textContent, 'streaming');

                    window.currentGeminiMessage = msgDiv;
                    window.currentTurnGeminiBubbles = window.currentTurnGeminiBubbles || [];
                    window.currentTurnGeminiBubbles.push(msgDiv);
                    createdVisibleBubble = true;
                    markAssistantVisibleResponse();
                } else {
                    // 仅有指令无文本，继续保持指针为空，直到出现有意义的文本块
                    window.currentGeminiMessage = null;
                }
            }
            // 场景 B: 气泡已存在，执行平滑追加
            else if (window.currentGeminiMessage && window.currentGeminiMessage.isConnected) {
                var fullText = window._geminiTurnFullText.replace(/\[play_music:[^\]]*(\]|$)/g, '');

                var timePrefix = window.currentGeminiMessage.textContent.match(/^\[\d{2}:\d{2}:\d{2}\] \u{1F380} /u);
                if (!timePrefix) {
                    timePrefix = "[" + getCurrentTimeString() + "] \u{1F380} ";
                } else {
                    timePrefix = timePrefix[0];
                }
                window.currentGeminiMessage.textContent = timePrefix + fullText;
                updateReactTextMessage(window.currentGeminiMessage, 'assistant', getCurrentAssistantName(), window.currentGeminiMessage.textContent, 'streaming');
            }
        } else {
            // 创建新消息 (user / 其他 sender)
            var newDiv = document.createElement('div');
            newDiv.classList.add('message', sender);

            // 根据sender设置不同的图标
            var icon = sender === 'user' ? '\u{1F4AC}' : '\u{1F380}';
            var cleanedText = (text || '').replace(/\[play_music:[^\]]*(\]|$)/g, '');
            newDiv.textContent = "[" + getCurrentTimeString() + "] " + icon + " " + cleanedText;
            chatContainer.appendChild(newDiv);
            if (!options.skipReactSync) {
                appendReactTextMessage(
                    newDiv,
                    sender === 'user' ? 'user' : 'assistant',
                    sender === 'user' ? getCurrentUserName() : getCurrentAssistantName(),
                    newDiv.textContent
                );
            }

            // 如果是Gemini消息，更新当前消息引用
            if (sender === 'gemini') {
                window.currentGeminiMessage = newDiv;
                // ========== 追踪本轮气泡 ==========
                window.currentTurnGeminiBubbles.push(newDiv);
                createdVisibleBubble = true;

                // AI 可见回复出现时才尝试解锁首次对话成就
                markAssistantVisibleResponse();
            }
        }
        // 仅在用户已处于底部附近时自动滚动（使用函数开头缓存的快照）
        if (_wasNearBottom && _wrapForScroll) {
            _wrapForScroll.scrollTop = _wrapForScroll.scrollHeight;
        }
        return createdVisibleBubble;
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

    // 向后兼容：旧代码中直接使用 window.appendMessage 等
    window.appendMessage = appendMessage;
    window.createGeminiBubble = createGeminiBubble;
    window.processRealisticQueue = processRealisticQueue;
    window.checkAndUnlockFirstDialogueAchievement = checkAndUnlockFirstDialogueAchievement;
    window.getCurrentTimeString = getCurrentTimeString;
    window.setReactMessageStatus = setReactMessageStatus;

    window.addEventListener('chat-avatar-preview-updated', refreshReactAssistantAvatars);
    window.addEventListener('chat-avatar-preview-cleared', refreshReactAssistantAvatars);
    window.addEventListener('neko:tutorial-chat-identity-changed', refreshReactAssistantAvatars);

    // 音乐搜索纪元：向后兼容全局变量（原来定义在 app.js IIFE 外部的 currentMusicSearchEpoch）
    if (typeof window._musicSearchEpoch === 'undefined') {
        window._musicSearchEpoch = 0;
    }

    window.appChat = mod;
})();
