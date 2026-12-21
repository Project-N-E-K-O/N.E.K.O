import type { WebSocketServices } from '../services';
import type { WsHandlers } from '../types';

export function createMediaAndGameHandlers(services: WebSocketServices) {
    const { window, S } = services;
    const {
        handleMusicPlayUrlResponse, handleMusicCommandResponse, handleJukeboxControlResponse,
    } = services.music;
    const {
        rememberEndedGameRouteIdentity, advanceGameRouteStateRevision,
        pruneRecentlyEndedGameRouteIdentities,
    } = services.gameRoutes;

    return {
        // -------- music allowlist add --------
        music_allowlist_add(response) {
            if (window.MusicPluginAPI && (response.domains || response.http_urls)) {
                console.log('[Music] Received allowlist update from backend:', response.domains, response.http_urls);
                window.MusicPluginAPI.addAllowlist(response.domains || [], response.http_urls || []);
            }
        },

        // -------- music play url --------
        music_play_url(response) {
            handleMusicPlayUrlResponse(response);
        },

        // -------- music command (toolkit tool) --------
        music_command(response) {
            handleMusicCommandResponse(response);
        },

        // -------- jukebox control --------
        jukebox_control(response) {
            handleJukeboxControlResponse(response);
        },

        // -------- repetition_warning --------
        repetition_warning(response) {
            console.log(window.t('console.repetitionWarningReceived'), response.name);
            var warningMessage = window.t
                ? window.t('app.repetitionDetected', { name: response.name })
                : ('检测到高重复度对话。建议您终止对话，让' + response.name + '休息片刻。');
            if (typeof window.showStatusToast === 'function') window.showStatusToast(warningMessage, 8000);
        },

        // -------- mini_game_invite_options --------
        // 后端投递 mini-game 邀请时跟 invite text 一起 push 这条 options。
        // 通用 ChoicePrompt 抽象，前端 ChoiceWindow 渲染三按钮（accept /
        // decline / later）。多窗口模式下消息走 RAW_MESSAGE forwarding 自然
        // 转给 chat.html，无需新 IPC channel。
        mini_game_invite_options(response) {
            if (window.reactChatWindowHost
                    && typeof window.reactChatWindowHost.setMiniGameInvitePrompt === 'function') {
                window.reactChatWindowHost.setMiniGameInvitePrompt({
                    sessionId: response.session_id || '',
                    gameType: response.game_type || '',
                    options: Array.isArray(response.options) ? response.options : [],
                });
            }
        },

        // -------- mini_game_invite_resolved --------
        // 邀请被 resolve（任一 outcome：accept / cooldown / suppress）→
        // 前端 dismiss prompt UI（cross-window 一致性，pet + chat.html
        // 多窗口同时显示 prompt 时全部清掉）。accept 时 payload 同时带
        // game_url 当 launch 信号——前端 window.open 让 Electron 主进程
        // setWindowOpenHandler 拦截开独立 BrowserWindow，dedupe 由
        // launched session_id 保护防止双开。
        mini_game_invite_resolved(response) {
            if (window.reactChatWindowHost
                    && typeof window.reactChatWindowHost.handleMiniGameInviteResolved === 'function') {
                window.reactChatWindowHost.handleMiniGameInviteResolved({
                    sessionId: response.session_id || '',
                    action: response.action || '',
                    gameType: response.game_type || '',
                    // Read-only terminals dismiss the invite without opening the game.
                    url: (window.nekoTerminalControl && window.nekoTerminalControl.isReadonly()) ? '' : (response.game_url || ''),
                });
            }
        },

        // -------- activity_context_prompt --------
        // 后端活动 tracker 检测到用户「进入」游戏/娱乐（context='play'）或
        // 「进入」专注工作（context='work'）时推这条。前端（对所有用户、每会话
        // 每类一次）据此弹窗问要不要开/关主动搭话里的屏幕分享来源。去重都在
        // app-context-prompt.js（原 A/B 实验组 vision_chat_default_off 的机制已
        // 合并进 main）。
        activity_context_prompt(response) {
            if (window.appContextPrompt
                    && typeof window.appContextPrompt.handle === 'function') {
                window.appContextPrompt.handle(response.context || '');
            }
        },

        // -------- game_window_state_change --------
        // 后端 game_route_start 激活后推 'opened'，_finalize 翻 inactive
        // 后推 'closed'。前端把它转成 DOM 自定义事件让 chat.html / pet
        // index.html 各自挂监听做布局联动（chat.html → 触发内部 collapse
        // + 移到左下角；index.html → 加 body class 隐藏 live2d/vrm/mmd
        // 容器）。多窗口模式下 RAW_MESSAGE forwarding 把同一条 WS 转给
        // chat.html，两边监听同一个 DOM 事件名即可。
        game_window_state_change(response) {
            try {
                var detail = {
                    action: response.action || '',
                    lanlanName: response.lanlan_name || '',
                    gameType: response.game_type || '',
                    sessionId: response.session_id || '',
                    routeInstanceId: response.sdk_route_instance_id || ''
                };
                var currentGameSessionId = S.gameRouteSessionId || '';
                var incomingGameSessionId = detail.sessionId || '';
                var currentGameRouteInstanceId = S.gameRouteInstanceId || '';
                var incomingGameRouteInstanceId = detail.routeInstanceId || '';
                var isStaleGameWindowEvent = detail.action === 'closed'
                    && (
                        (incomingGameSessionId
                            && currentGameSessionId
                            && incomingGameSessionId !== currentGameSessionId)
                        || ((incomingGameRouteInstanceId || currentGameRouteInstanceId)
                            && incomingGameRouteInstanceId !== currentGameRouteInstanceId)
                    );
                if (isStaleGameWindowEvent) {
                    console.log(`[GameWindow] 忽略过期窗口事件 | action=${detail.action} incoming=${incomingGameSessionId} current=${currentGameSessionId}`);
                    // Same reasoning as the GAME_ROUTE_ENDED early returns above:
                    // `closed` is emitted only from route finalize, so this
                    // payload names a dead route. Its own identity only.
                    if (incomingGameSessionId) {
                        rememberEndedGameRouteIdentity(
                            detail.gameType || '',
                            incomingGameSessionId,
                            incomingGameRouteInstanceId
                        );
                    }
                } else if (detail.action === 'opened') {
                    advanceGameRouteStateRevision();
                    pruneRecentlyEndedGameRouteIdentities();
                    S.gameRouteActive = true;
                    S.gameRouteGameType = detail.gameType || '';
                    S.gameRouteCharacterName = detail.lanlanName || '';
                    S.gameRouteSessionId = incomingGameSessionId || '';
                    S.gameRouteInstanceId = incomingGameRouteInstanceId || '';
                    if (typeof window.stopProactiveChatSchedule === 'function') {
                        S.proactiveChatWasStoppedByGameRoute = !!S.proactiveChatEnabled;
                        window.stopProactiveChatSchedule();
                    }
                } else if (detail.action === 'closed') {
                    advanceGameRouteStateRevision();
                    var wasGameRouteActive = !!S.gameRouteActive;
                    rememberEndedGameRouteIdentity(
                        detail.gameType || S.gameRouteGameType || '',
                        incomingGameSessionId || currentGameSessionId,
                        incomingGameRouteInstanceId || currentGameRouteInstanceId
                    );
                    S.gameRouteActive = false;
                    S.gameRouteGameType = '';
                    S.gameRouteCharacterName = '';
                    S.gameRouteSessionId = '';
                    S.gameRouteInstanceId = '';
                    if ((wasGameRouteActive || S.proactiveChatWasStoppedByGameRoute)
                            && S.proactiveChatEnabled
                            && typeof window.scheduleProactiveChat === 'function') {
                        window.scheduleProactiveChat();
                    }
                    S.proactiveChatWasStoppedByGameRoute = false;
                }
                if (!isStaleGameWindowEvent) {
                    window.dispatchEvent(new CustomEvent('neko-game-window-state-change', { detail: detail }));
                }
            } catch (gwErr) {
                console.warn('[GameWindow] dispatch failed:', gwErr);
            }
        },
    } satisfies WsHandlers;
}
