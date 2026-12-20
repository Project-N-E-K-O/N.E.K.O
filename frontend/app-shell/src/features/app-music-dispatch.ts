/**
 * app-music-dispatch.js — 音乐播放派发模块
 * 从原 app-chat.js 拆分出来的点歌调度职责：
 *   - window.dispatchMusicPlayDetailed()
 *   - window.dispatchMusicPlay()
 *   - window.cancelQueuedMusicDispatch()
 *   - window._musicSearchEpoch
 */
import type { OfferContext } from './recommendation-types';

interface Track {
    url?: string;
    name?: string;
    artist?: string;
    [key: string]: unknown;
}
interface DispatchOptions {
    source?: string;
    /** Recommendation origin stays proactive for media limits, including a manual choice. */
    automatic?: boolean;
    recommendationId?: string;
    cardScopeId?: string;
    offerContext?: OfferContext;
    getCancellationReason?: () => string;
}
interface DispatchResult {
    ok: boolean;
    reason: string;
    canTryNextCandidate: boolean;
}
export interface MusicDispatch {
    dispatchMusicPlayDetailed(track: Track, options?: DispatchOptions): Promise<DispatchResult>;
    dispatchMusicPlay(track: Track, options?: DispatchOptions): Promise<boolean>;
    cancelQueuedMusicDispatch(): boolean;
}

declare const window: Window & MusicDispatch & {
    _musicSearchEpoch: number;
    appMusicDispatch?: MusicDispatch;
    appChat?: Partial<MusicDispatch>;
    isMusicPlaying?: () => boolean;
    isMusicPending?: () => boolean;
    isRemoteMusicActive?: () => boolean;
    isMusicRecommendRateLimited?: () => boolean;
    sendMusicMessage?: (track: Track, play: boolean, options: DispatchOptions) => boolean | Promise<boolean>;
    sendMusicMessageDetailed?: (track: Track, play: boolean, options: DispatchOptions) => Promise<DispatchResult>;
};

export function init(): void {
    'use strict';

    let _musicDispatchId = 0;
    let _queuedMusicDispatchCancel: (() => void) | null = null;

    /**
     * 构造统一的点歌派发结果对象
     * @param {boolean} ok
     * @param {string} reason
     * @param {boolean} canTryNextCandidate
     */
    function musicDispatchResult(ok: boolean, reason: string, canTryNextCandidate: boolean): DispatchResult {
        return {
            ok: ok === true,
            reason: reason || '',
            canTryNextCandidate: canTryNextCandidate === true
        };
    }

    // Check before replacing a queued request and again before the UI takes it.
    function dispatchBlocker(options: DispatchOptions): string {
        const canceled = options.getCancellationReason?.();
        if (canceled) return canceled;
        if (options.source === 'proactive' && (
            window.isMusicPlaying?.() || window.isMusicPending?.()
            || window.isRemoteMusicActive?.() || window.isMusicRecommendRateLimited?.()
        )) return 'busy';
        return '';
    }

    async function sendMusicDetailed(trackInfo: Track, options: DispatchOptions) {
        if (typeof window.sendMusicMessageDetailed === 'function') {
            return window.sendMusicMessageDetailed(trackInfo, true, options);
        }
        var accepted = await window.sendMusicMessage!(trackInfo, true, options);
        return musicDispatchResult(accepted === true, accepted === true ? '' : 'player_error', false);
    }

    /**
     * 向音频组件派发播放请求 [Async Ready]
     * @param {Object} trackInfo
     * @param {Object} options
     */
    window.dispatchMusicPlayDetailed = async function (trackInfo, options) {
        options = options || {};
        const originalCheck = options.getCancellationReason;
        // The card carries its original check from first exposure through to
        // play(). Only an unbound proactive request needs a new ticket here.
        if (options.source === 'proactive' && options.automatic !== false
            && !(options.recommendationId && originalCheck)) {
            const ticket = window.nekoActions?.capture('music');
            if (ticket) options = { ...options, getCancellationReason: () => originalCheck?.()
                || (ticket.allowed() ? '' : 'autoplay_interrupted') };
        }
        var canceled = dispatchBlocker(options);
        if (canceled) return musicDispatchResult(false, canceled, false);

        if (!trackInfo || !trackInfo.url) {
            console.warn('[MusicDispatch] 无效的音乐信息，跳过播放');
            return musicDispatchResult(false, 'invalid_track', true);
        }

        var currentDispatchId = ++_musicDispatchId;

        if (window.sendMusicMessage) {
            try {
                return await sendMusicDetailed(trackInfo, options);
            } catch (error) {
                console.error('[MusicDispatch] playback failed:', error);
                return musicDispatchResult(false, 'player_error', false);
            }
        } else {
            console.warn('[MusicDispatch] sendMusicMessage 尚未就绪，启动等待 (ID: ' + currentDispatchId + ')...');

            return new Promise<DispatchResult>(function (resolve) {
                var settled = false;
                var attempting = false;
                var pollTimer: ReturnType<typeof setInterval> | null = null;
                var timeoutTimer: ReturnType<typeof setTimeout> | null = null;
                var cancelQueuedDispatch: (() => void) | null = null;

                var cleanup = function () {
                    if (pollTimer) clearInterval(pollTimer);
                    if (timeoutTimer) clearTimeout(timeoutTimer);
                    window.removeEventListener('music-ui-ready', retryPlay);
                    if (_queuedMusicDispatchCancel === cancelQueuedDispatch) {
                        _queuedMusicDispatchCancel = null;
                    }
                };

                var finish = function (result: DispatchResult) {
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
                    var canceled = dispatchBlocker(options);
                    if (canceled) {
                        finish(musicDispatchResult(false, canceled, false));
                        return;
                    }
                    // 门闩校验：只允许最新的 dispatch 请求执行
                    if (currentDispatchId !== _musicDispatchId) {
                        console.log('[MusicDispatch] 放弃过时的播放请求 (ID: ' + currentDispatchId + ')');
                        finish(musicDispatchResult(false, 'superseded', false));
                        return;
                    }

                    if (!window.sendMusicMessage) return;
                    attempting = true;
                    cleanup();
                    console.log('[MusicDispatch] 接口已就绪，补发播放请求 (ID: ' + currentDispatchId + ')');
                    try {
                        finish(await sendMusicDetailed(trackInfo, options));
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

    // 音乐搜索纪元：向后兼容全局变量（原来定义在 app.js IIFE 外部的 currentMusicSearchEpoch）
    if (typeof window._musicSearchEpoch === 'undefined') {
        window._musicSearchEpoch = 0;
    }

    window.appMusicDispatch = Object.assign(window.appMusicDispatch || {}, {
        dispatchMusicPlayDetailed: window.dispatchMusicPlayDetailed,
        dispatchMusicPlay: window.dispatchMusicPlay,
        cancelQueuedMusicDispatch: window.cancelQueuedMusicDispatch
    });

    window.appChat = Object.assign(window.appChat || {}, {
        dispatchMusicPlayDetailed: window.dispatchMusicPlayDetailed,
        dispatchMusicPlay: window.dispatchMusicPlay,
        cancelQueuedMusicDispatch: window.cancelQueuedMusicDispatch
    });
}
