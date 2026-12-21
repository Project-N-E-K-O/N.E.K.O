import type { Payload, WebSocketEnvironment } from './types';

type MusicChannel = Pick<BroadcastChannel, 'postMessage' | 'close'> & {
    _nekoCoordType: string;
    _nekoCoordId: string;
};

interface PlayOptions {
    source?: string;
    isCurrent?: () => boolean;
}

export function createMusicPlayback(
    env: WebSocketEnvironment,
) {
    const { window } = env;

    const MUSIC_PLAY_URL_FOLLOWER_GRACE_MS = 500;
    const MUSIC_PLAY_URL_SECONDARY_CONFIRM_MS = 100;
    const MUSIC_PLAY_URL_CLAIM_TTL_MS = 5000;
    const MUSIC_PLAY_URL_CLAIM_CLEANUP_MS = 60000;
    const MUSIC_PLAY_URL_COORD_CHANNEL_NAME = 'neko_music_play_url_coord';
    const MUSIC_PLAY_URL_COORD_STORAGE_KEY = 'neko_music_play_url_coord';

    let _musicPlayUrlCoordChannel: MusicChannel | null = null;
    let _musicPlayUrlCoordChannelReady = false;
    let _musicPlayUrlClaims = Object.create(null);
    let _musicPlayUrlClaimCleanupTimer: ReturnType<typeof setInterval> | 0 = 0;
    let _musicPlayUrlCoordBeforeUnloadBound = false;
    let _musicPlayUrlBroadcastUnavailableWarned = false;
    let _jukeboxControlQueue = Promise.resolve();

    // 「顶替」世代。就地取消只够停住「已经在跑」的那条；还在队列里等着的那条尚未
    // 取到任何取消世代，轮到它时会把此刻的世代当成最新的，于是在用户最后那条指令
    // 之后又响起来——而 play 要等运行时初始化、预检、动画加载，这一响可能是好几秒。
    // 播放类指令到达时记下当时的世代，轮到执行时对不上就整条跳过。
    //
    // 谁能顶替，按「绝对 / 相对」分：
    //   stop 与 play 是绝对的——一个要静音，一个点名要这首，排在它们前面还没开跑
    //   的播放指令一律作废；
    //   next / previous 是相对当前曲目算的，把排在它前面那条 play 吞掉的话，它算
    //   的就是旧位置了，所以它们只被顶替、不顶替别人。
    // set_volume / set_mode 两头都不沾，永远不会被顺手丢掉。
    //
    // 放在这里而不是 Jukebox 里：转发出去的指令在拥有者窗口用的是另一套计数器，
    // 作废判定必须留在发件的这一侧。
    let _jukeboxSupersedeGeneration = 0;
    const MUSIC_PLAY_URL_SENDER_ID = (Date.now().toString(36) + Math.random().toString(36).slice(2, 10));

    function handleMusicPlayUrlCoordMessage(data: Payload) {
        if (!data || typeof data !== 'object') return;
        if (data.sender === MUSIC_PLAY_URL_SENDER_ID) return;
        if (data.type === 'music_play_url_claim' && data.key && data.sender && data.token) {
            _musicPlayUrlClaims[data.key] = {
                sender: data.sender,
                token: data.token,
                expires: Date.now() + MUSIC_PLAY_URL_CLAIM_TTL_MS
            };
        } else if (
            data.type === 'music_play_url_claim_release'
            && data.key
            && data.sender
            && data.token
        ) {
            var claim = getValidMusicPlayUrlClaim(data.key);
            if (claim && claim.sender === data.sender && claim.token === data.token) {
                delete _musicPlayUrlClaims[data.key];
            }
        }
    }

    function startMusicPlayUrlClaimCleanup() {
        if (_musicPlayUrlClaimCleanupTimer) return;
        _musicPlayUrlClaimCleanupTimer = setInterval(pruneMusicPlayUrlClaims, MUSIC_PLAY_URL_CLAIM_CLEANUP_MS);
    }

    function bindMusicPlayUrlCoordCleanup() {
        if (_musicPlayUrlCoordBeforeUnloadBound) return;
        _musicPlayUrlCoordBeforeUnloadBound = true;
        window.addEventListener('beforeunload', function () {
            if (_musicPlayUrlClaimCleanupTimer) {
                clearInterval(_musicPlayUrlClaimCleanupTimer);
                _musicPlayUrlClaimCleanupTimer = 0;
            }
            releaseOwnedMusicPlayUrlClaims();
            try {
                if (_musicPlayUrlCoordChannel && typeof _musicPlayUrlCoordChannel.close === 'function') {
                    _musicPlayUrlCoordChannel.close();
                    _musicPlayUrlCoordChannel = null;
                }
            } catch (error) {
                console.warn('[Music] music_play_url 协调通道关闭失败:', error, {
                    channelId: MUSIC_PLAY_URL_COORD_CHANNEL_NAME,
                    sender: MUSIC_PLAY_URL_SENDER_ID
                });
            }
        });
    }

    function createMusicPlayUrlStorageCoord() {
        if (typeof window.addEventListener !== 'function' || typeof localStorage === 'undefined') {
            throw new Error('localStorage coordination unavailable');
        }
        var storageListener = function (event: StorageEvent) {
            if (!event || event.key !== MUSIC_PLAY_URL_COORD_STORAGE_KEY || !event.newValue) return;
            try {
                handleMusicPlayUrlCoordMessage(JSON.parse(event.newValue));
            } catch (error) {
                console.warn('[Music] music_play_url localStorage 协调消息解析失败:', error, {
                    channelId: MUSIC_PLAY_URL_COORD_STORAGE_KEY,
                    sender: MUSIC_PLAY_URL_SENDER_ID
                });
            }
        };
        window.addEventListener('storage', storageListener);
        return {
            _nekoCoordType: 'localStorage',
            _nekoCoordId: MUSIC_PLAY_URL_COORD_STORAGE_KEY,
            postMessage: function (payload: Payload) {
                var serialized = JSON.stringify(Object.assign({
                    storageNonce: Date.now().toString(36) + Math.random().toString(36).slice(2, 8)
                }, payload || {}));
                localStorage.setItem(MUSIC_PLAY_URL_COORD_STORAGE_KEY, serialized);
                setTimeout(function () {
                    try {
                        if (localStorage.getItem(MUSIC_PLAY_URL_COORD_STORAGE_KEY) === serialized) {
                            localStorage.removeItem(MUSIC_PLAY_URL_COORD_STORAGE_KEY);
                        }
                    } catch (_) { /* 忽略 */ }
                }, 0);
            },
            close: function () {
                window.removeEventListener('storage', storageListener);
            }
        };
    }

    function activateMusicPlayUrlCoordChannel(channel: MusicChannel) {
        _musicPlayUrlCoordChannel = channel;
        _musicPlayUrlCoordChannelReady = true;
        bindMusicPlayUrlCoordCleanup();
        startMusicPlayUrlClaimCleanup();
        return _musicPlayUrlCoordChannel;
    }

    function getMusicPlayUrlCoordChannel() {
        if (_musicPlayUrlCoordChannelReady) {
            return _musicPlayUrlCoordChannel;
        }
        try {
            if (typeof BroadcastChannel !== 'undefined') {
                var channel = new BroadcastChannel(MUSIC_PLAY_URL_COORD_CHANNEL_NAME) as BroadcastChannel & MusicChannel;
                channel._nekoCoordType = 'BroadcastChannel';
                channel._nekoCoordId = MUSIC_PLAY_URL_COORD_CHANNEL_NAME;
                channel.onmessage = function (event) {
                    handleMusicPlayUrlCoordMessage(event && event.data);
                };
                return activateMusicPlayUrlCoordChannel(channel);
            }
            if (!_musicPlayUrlBroadcastUnavailableWarned) {
                _musicPlayUrlBroadcastUnavailableWarned = true;
                console.warn('[Music] music_play_url BroadcastChannel 不可用，使用 localStorage 后备通道', {
                    channelId: MUSIC_PLAY_URL_COORD_CHANNEL_NAME,
                    sender: MUSIC_PLAY_URL_SENDER_ID
                });
            }
        } catch (error) {
            console.warn('[Music] music_play_url BroadcastChannel 初始化失败，使用 localStorage 后备通道:', error, {
                channelId: MUSIC_PLAY_URL_COORD_CHANNEL_NAME,
                sender: MUSIC_PLAY_URL_SENDER_ID
            });
        }

        try {
            return activateMusicPlayUrlCoordChannel(createMusicPlayUrlStorageCoord());
        } catch (error) {
            console.warn('[Music] music_play_url localStorage 后备通道初始化失败:', error, {
                channelId: MUSIC_PLAY_URL_COORD_STORAGE_KEY,
                sender: MUSIC_PLAY_URL_SENDER_ID
            });
            _musicPlayUrlCoordChannel = null;
            return null;
        }
    }

    function pruneMusicPlayUrlClaims() {
        var now = Date.now();
        Object.keys(_musicPlayUrlClaims).forEach(function (key) {
            var claim = _musicPlayUrlClaims[key];
            var expires = claim && typeof claim === 'object' ? claim.expires : claim;
            if (!claim || !expires || expires <= now) {
                delete _musicPlayUrlClaims[key];
            }
        });
    }

    function getMusicPlayUrlClaimKey(response: Payload) {
        if (!response || !response.url) return '';
        var parts = [
            String(response.url || '').trim(),
            String(response.name || '').trim(),
            String(response.artist || '').trim()
        ];
        // A toolkit play carries its own id: asking for the same song again is a new request.
        if (response.request_id) parts.push(String(response.request_id));
        return JSON.stringify(parts);
    }

    function hasMusicPlayUrlClaim(key: string) {
        if (!key) return false;
        return !!getValidMusicPlayUrlClaim(key);
    }

    function getValidMusicPlayUrlClaim(key: string) {
        if (!key) return null;
        pruneMusicPlayUrlClaims();
        var claim = _musicPlayUrlClaims[key];
        if (!claim || typeof claim !== 'object' || !claim.sender || !claim.token || !claim.expires) {
            if (claim) delete _musicPlayUrlClaims[key];
            return null;
        }
        if (claim.expires <= Date.now()) {
            delete _musicPlayUrlClaims[key];
            return null;
        }
        return claim;
    }

    function claimMusicPlayUrl(key: string) {
        if (!key) return '';
        pruneMusicPlayUrlClaims();
        var token = MUSIC_PLAY_URL_SENDER_ID + ':' + Date.now().toString(36)
            + ':' + Math.random().toString(36).slice(2, 10);
        _musicPlayUrlClaims[key] = {
            sender: MUSIC_PLAY_URL_SENDER_ID,
            token: token,
            expires: Date.now() + MUSIC_PLAY_URL_CLAIM_TTL_MS
        };
        var channel = getMusicPlayUrlCoordChannel();
        if (!channel) return token;
        var timestamp = Date.now();
        try {
            channel.postMessage({
                type: 'music_play_url_claim',
                key: key,
                sender: MUSIC_PLAY_URL_SENDER_ID,
                token: token,
                ts: timestamp
            });
        } catch (error) {
            console.warn('[Music] music_play_url claim 广播失败:', error, {
                key: key,
                sender: MUSIC_PLAY_URL_SENDER_ID,
                timestamp: timestamp,
                channelId: channel._nekoCoordId || MUSIC_PLAY_URL_COORD_CHANNEL_NAME,
                channelType: channel._nekoCoordType || 'unknown'
            });
        }
        return token;
    }

    function releaseMusicPlayUrlClaim(key: string, token: string) {
        var claim = getValidMusicPlayUrlClaim(key);
        if (
            !claim
            || claim.sender !== MUSIC_PLAY_URL_SENDER_ID
            || !token
            || claim.token !== token
        ) return;
        delete _musicPlayUrlClaims[key];
        var channel = _musicPlayUrlCoordChannel;
        if (!channel || typeof channel.postMessage !== 'function') return;
        var timestamp = Date.now();
        try {
            channel.postMessage({
                type: 'music_play_url_claim_release',
                key: key,
                sender: MUSIC_PLAY_URL_SENDER_ID,
                token: token,
                ts: timestamp
            });
        } catch (error) {
            console.warn('[Music] music_play_url claim 释放广播失败:', error, {
                key: key,
                sender: MUSIC_PLAY_URL_SENDER_ID,
                timestamp: timestamp,
                channelId: channel._nekoCoordId || MUSIC_PLAY_URL_COORD_CHANNEL_NAME,
                channelType: channel._nekoCoordType || 'unknown'
            });
        }
    }

    function releaseOwnedMusicPlayUrlClaims() {
        var keys = Object.keys(_musicPlayUrlClaims).filter(function (key) {
            var claim = getValidMusicPlayUrlClaim(key);
            return claim && claim.sender === MUSIC_PLAY_URL_SENDER_ID;
        });
        keys.forEach(function (key) {
            var claim = getValidMusicPlayUrlClaim(key);
            if (claim) releaseMusicPlayUrlClaim(key, claim.token);
        });
    }

    function isStandaloneChatPageForMusic() {
        var pathname = (window.location && window.location.pathname) || '';
        return pathname === '/chat' || pathname === '/chat/';
    }

    function hasLocalMusicOwnerOrPending() {
        try {
            if (typeof window.getMusicPlayerInstance === 'function' && window.getMusicPlayerInstance()) {
                return true;
            }
        } catch (_) {}
        try {
            if (typeof window.isMusicPlaying === 'function' && window.isMusicPlaying()) {
                return true;
            }
        } catch (_) {}
        try {
            if (typeof window.isMusicPending === 'function' && window.isMusicPending()) {
                return true;
            }
        } catch (_) {}
        return false;
    }

    function hasRemoteMusicLeaderHint() {
        try {
            if (typeof window.isRemoteMusicActive === 'function' && window.isRemoteMusicActive()) {
                return true;
            }
        } catch (_) {}
        try {
            var musicBar = document.getElementById('music-player-bar');
            if (musicBar && musicBar.dataset && musicBar.dataset.mirror === 'true') {
                return true;
            }
        } catch (_) {}
        return false;
    }

    function getMusicPlayUrlFollowerGraceMs() {
        var configured = NaN;
        try {
            if (window.NEKO_MUSIC_PLAY_URL_FOLLOWER_GRACE_MS !== undefined) {
                configured = Number(window.NEKO_MUSIC_PLAY_URL_FOLLOWER_GRACE_MS);
            } else if (typeof localStorage !== 'undefined') {
                configured = Number(localStorage.getItem('neko_music_play_url_follower_grace_ms'));
            }
        } catch (_) {
            configured = NaN;
        }
        if (Number.isFinite(configured) && configured >= 100 && configured <= 3000) {
            return configured;
        }
        return MUSIC_PLAY_URL_FOLLOWER_GRACE_MS;
    }

    function shouldSkipMusicPlayUrlForOtherWindow(key: string) {
        return !hasLocalMusicOwnerOrPending() && (hasRemoteMusicLeaderHint() || hasMusicPlayUrlClaim(key));
    }

    async function dispatchMusicPlayUrlResponse(response: Payload, reason: string, playOptions?: PlayOptions) {
        if (!response || !response.url || typeof window.dispatchMusicPlay !== 'function') {
            return false;
        }
        playOptions = playOptions || {};
        if (typeof playOptions.isCurrent === 'function' && !playOptions.isCurrent()) {
            console.log('[Music] 跳过过期的播放指令：之后已收到停止指令');
            return false;
        }
        var key = getMusicPlayUrlClaimKey(response);
        var track = {
            name: response.name || 'Plugin Music',
            artist: response.artist || 'External',
            url: response.url,
            cover: response.cover || undefined
        };
        // music_ui only manages its own player: a jukebox song on the
        // jukebox's own player or window would play on alongside. Stopped
        // before the hand-over, not after: the jukebox stops through
        // getPlayer(), which prefers music_ui's player once it exists, and
        // would then pause the requested song instead of its own. A voided
        // play (checked above) leaves the jukebox alone.
        if (playOptions.source === 'toolkit') {
            // A jukebox play still queued or resolving its song (search, link
            // preflight) is not playing yet but would start later and take
            // over the shared player: void it too, as a toolkit stop does,
            // without moving playRequestId (an idle restore may be under way).
            _jukeboxSupersedeGeneration += 1;
            if (isJukeboxPlaying()) {
                handleJukeboxControlResponse({ type: 'jukebox_control', command: { action: 'stop' } });
            } else if (window.Jukebox && !window.Jukebox.__nativeBridgeFacade
                && typeof window.Jukebox.voidPendingPlay === 'function') {
                window.Jukebox.voidPendingPlay();
            }
        }
        var dispatchResult;
        try {
            dispatchResult = await window.dispatchMusicPlay(track, {
                source: playOptions.source || 'music_play_url',
                reason: reason || 'websocket',
                getCancellationReason: () => playOptions?.isCurrent && !playOptions.isCurrent() ? 'superseded' : ''
            });
        } catch (error) {
            console.warn('[Music] music_play_url 播放派发失败，未发布跨窗口 claim:', error, {
                key: key,
                url: response.url,
                reason: reason || 'websocket'
            });
            return false;
        }
        if (dispatchResult === true) {
            claimMusicPlayUrl(key);
            console.log('[Music] Received direct play command from backend:', response.url);
            return true;
        }
        if (dispatchResult === 'queued') {
            console.log('[Music] music_play_url 播放派发仍在等待接口就绪，暂不发布跨窗口 claim:', {
                key: key,
                url: response.url,
                reason: reason || 'websocket'
            });
            return false;
        }
        console.warn('[Music] music_play_url 播放派发被拒绝，未发布跨窗口 claim:', {
            key: key,
            url: response.url,
            reason: reason || 'websocket',
            result: dispatchResult
        });
        return false;
    }

    function handleMusicPlayUrlResponse(response: Payload, playOptions?: PlayOptions) {
        if (!response || !response.url || typeof window.dispatchMusicPlay !== 'function') {
            return;
        }

        var key = getMusicPlayUrlClaimKey(response);
        getMusicPlayUrlCoordChannel();

        // chat.html 是独立聊天窗口时默认作为从窗口，给主窗口一个很短的
        // 抢占窗口；若主窗口不存在或没有接管播放，再由 chat.html 兜底。
        if (isStandaloneChatPageForMusic() && !hasLocalMusicOwnerOrPending()) {
            setTimeout(function () {
                if (shouldSkipMusicPlayUrlForOtherWindow(key)) {
                    console.log('[Music] 跳过 music_play_url：其他窗口已接管播放');
                    return;
                }
                setTimeout(function () {
                    if (shouldSkipMusicPlayUrlForOtherWindow(key)) {
                        console.log('[Music] 跳过 music_play_url：其他窗口已接管播放');
                        return;
                    }
                    dispatchMusicPlayUrlResponse(response, 'chat-fallback', playOptions);
                }, MUSIC_PLAY_URL_SECONDARY_CONFIRM_MS);
            }, getMusicPlayUrlFollowerGraceMs());
            return;
        }

        if (shouldSkipMusicPlayUrlForOtherWindow(key)) {
            console.log('[Music] 跳过 music_play_url：其他窗口已接管播放');
            return;
        }

        dispatchMusicPlayUrlResponse(response, 'websocket', playOptions);
    }

    // Player commands of the toolkit tool (main_logic/toolkit/music.py).
    // A play shares music_play_url's cross-window arbitration: the main window
    // plays, a multi-window chat page only falls back. A stop is carried out
    // by whichever window owns the player and is a no-op elsewhere; it also
    // voids a play that is still waiting for that arbitration.
    var _musicCommandStopGeneration = 0;

    // Whether the jukebox may be making sound: its own player exists here, or
    // its standalone window announced itself as the control owner. A stop is
    // not sent otherwise, so it never loads the jukebox just to stop nothing.
    function isJukeboxPlaying() {
        try {
            var loader = window.__nekoJukeboxLoader;
            if (loader && typeof loader.hasControlOwner === 'function' && loader.hasControlOwner()) return true;
            // The native bridge facade has no control path; see the stop branch.
            if (window.Jukebox && window.Jukebox.__nativeBridgeFacade) return false;
            var state = window.Jukebox && window.Jukebox.State;
            // What plays, not what exists: State.player outlives a stop, and a
            // second stop through the jukebox's own path would cut short the
            // idle-animation restore the first one started. isPlaying also
            // covers a song on music_ui's shared player and one still loading
            // its dance.
            return !!(state && (state.isPlaying || state.isPaused || state.isVMDPlaying));
        } catch (_) {
            return false;
        }
    }

    function handleMusicCommandResponse(response: Payload) {
        if (!response || typeof response !== 'object') return;
        if (response.op === 'play') {
            if (!response.url) return;
            var arrivalGeneration = _musicCommandStopGeneration;
            handleMusicPlayUrlResponse(response, {
                source: 'toolkit',
                isCurrent: function () { return arrivalGeneration === _musicCommandStopGeneration; }
            });
            return;
        }
        if (response.op === 'stop') {
            _musicCommandStopGeneration++;
            window.dispatchEvent?.(new CustomEvent('neko:music-stop'));
            if (typeof window.cancelQueuedMusicDispatch === 'function') window.cancelQueuedMusicDispatch();
            // A play already inside the player's start pipeline (URL check,
            // library load, init) has no player instance yet: void its token.
            if (typeof window.cancelPendingMusicMediaReady === 'function') window.cancelPendingMusicMediaReady();
            var player = typeof window.getMusicPlayerInstance === 'function' ? window.getMusicPlayerInstance() : null;
            if (player && typeof window.destroyMusicPlayer === 'function') {
                window.destroyMusicPlayer(true, true, true);
            }
            // A jukebox play still waiting for its shards to load is voided
            // like a queued one, without loading anything for it.
            _jukeboxSupersedeGeneration += 1;
            // The jukebox runs a player of its own (Jukebox.State.player), or
            // lives in its own window: stop it through its control path,
            // which forwards to the owner and dedupes across windows.
            if (isJukeboxPlaying()) {
                handleJukeboxControlResponse({ type: 'jukebox_control', command: { action: 'stop' } });
            } else if (window.Jukebox && window.Jukebox.__nativeBridgeFacade) {
                // The native bridge facade only runs the dance. Its stopVMD
                // also voids one still loading and is a no-op when nothing
                // plays or loads, so an idle restore under way goes on.
                if (typeof window.Jukebox.stopVMD === 'function') window.Jukebox.stopVMD(false);
            } else if (window.Jukebox && typeof window.Jukebox.voidPendingPlay === 'function') {
                // A first jukebox play still resolving its link has no player
                // yet: void it, without disturbing an idle restore under way.
                window.Jukebox.voidPendingPlay();
            }
        }
    }

    // 多窗口分发形态下同一条 WS 消息会被 RAW_MESSAGE 转发给多个窗口，chat 窗口和
    // pet 窗口都会走到这里。谁来执行必须唯一，判据都能在本窗口内直接判定：
    //   1. 独立点唱机窗口开着 -> 它才持有可见播放器，转发给它
    //   2. 多窗口下的 chat 窗口 -> 让位给主窗口（它和点唱机窗口同 partition，
    //      能听见拥有者；chat 处于 persist:neko-full-chat，听不见）
    //   3. 其余（网页端单窗口、pet 窗口）-> 本地执行
    function isSecondaryJukeboxControlSurface() {
        return window.__NEKO_MULTI_WINDOW__ === true
            && /^\/chat(?:_full)?(?:\/|$)/.test(window.location.pathname || '');
    }

    function dispatchJukeboxControl(payload: Payload, isNotSuperseded: () => boolean) {
        // 归属必须在真正要执行的这一刻算，不能用入队之前的快照：排队期间独立
        // 点唱机窗口可能刚打开（那就该转发，否则会在隐藏窗口里另起一条音轨），
        // 也可能刚关闭（那就该本地执行，否则白等一次转发超时）。
        var loader = window.__nekoJukeboxLoader;
        var ownerAlive = !!(loader && typeof loader.hasControlOwner === 'function' && loader.hasControlOwner());
        if (ownerAlive) return loader.forwardControl(payload);
        if (!window.Jukebox || typeof window.Jukebox.executeControl !== 'function') {
            // 分片正在加载：bootstrap.js 一落地就把带 executeControl 的惰性门面
            // 换成了空对象，而 executeControl 定义在第五个分片里。这中间到达的
            // 指令不该被丢掉（冷缓存/慢盘下这个窗口有几百毫秒到数秒），交给
            // loader 等分片加载完再执行。
            if (loader && typeof loader.load === 'function') {
                return Promise.resolve(loader.load()).then(function (jukebox) {
                    // 分片加载是几百毫秒到数秒的窗口，入队之前算好的两件事到这里
                    // 都可能已经过期，都要重算。
                    //
                    // 顶替：这段时间里来的 stop / play 推进了顶替世代，但它那次
                    // 就地取消对本条毫无作用 —— 分片加载期间 window.Jukebox 是
                    // bootstrap 换上的空对象，cancelActivePlayback 还不存在，那次
                    // 调用是静默空操作。runCommand 入口那次判定也早过去了。
                    if (typeof isNotSuperseded === 'function' && !isNotSuperseded()) {
                        console.log('[Jukebox] 跳过点歌台控制：分片加载期间已被后来的指令作废');
                        return null;
                    }
                    // 归属：独立点唱机窗口可能刚打开并宣告归属，否则这条指令会在
                    // 本窗口另起一条隐藏音轨。
                    if (typeof loader.hasControlOwner === 'function' && loader.hasControlOwner()) {
                        return loader.forwardControl(payload);
                    }
                    if (!jukebox || typeof jukebox.executeControl !== 'function') {
                        console.log('[Jukebox] 跳过点歌台控制：分片加载后仍无控制入口');
                        return null;
                    }
                    return jukebox.executeControl(payload);
                });
            }
            console.log('[Jukebox] 跳过点歌台控制：当前窗口没有点歌台控制入口');
            return Promise.resolve(null);
        }
        return window.Jukebox.executeControl(payload);
    }

    function handleJukeboxControlResponse(response: Payload) {
        if (!response) return;

        var command = response.command && typeof response.command === 'object' ? response.command : response;
        var payload = {
            action: command.action,
            query: command.query || '',
            value: command.value,
            mode: command.mode,
            headless: true
        };

        // 让位判据与有没有拥有者无关：同一条消息会被 RAW_MESSAGE 转给多个角色
        // 窗口，它们都能看见同一个拥有者，于是会各转发一次、拥有者执行两遍 ——
        // 一条 adjust_volume 被叠加，play 和切歌互相抢。只有主控制窗口能继续。
        if (isSecondaryJukeboxControlSurface()) {
            console.log('[Jukebox] 跳过点歌台控制：多窗口下由主窗口执行');
            return;
        }

        var arrivalSupersedeGeneration: number | null = null;
        // 判据只写一处，两个检查点共用：入队等待期间，以及分片加载的等待期间。
        var isNotSuperseded = function () {
            return arrivalSupersedeGeneration === null
                || arrivalSupersedeGeneration === _jukeboxSupersedeGeneration;
        };
        var runCommand = function () {
            // 排队期间被顶替了：整条跳过，别等轮到自己才把声音放出来。
            if (!isNotSuperseded()) {
                console.log('[Jukebox] 跳过点歌台控制：排队期间已被后来的指令作废');
                return Promise.resolve();
            }
            return Promise.resolve(dispatchJukeboxControl(payload, isNotSuperseded)).then(function (result) {
                console.log('[Jukebox] 点歌台控制完成:', result);
            }).catch(function (error) {
                console.warn('[Jukebox] 点歌台控制失败:', error);
            }).then(function () {
                // The synchronous cancel of a stop left the idle restore owed.
                // A local stop has settled it already; when the stop went to the
                // owner window or failed, settle it here so the model is not left
                // in a dance pose.
                if (normalizedControlAction === 'stop'
                    && window.Jukebox
                    && typeof window.Jukebox.settleIdleRestore === 'function') {
                    try {
                        window.Jukebox.settleIdleRestore();
                    } catch (error) {
                        console.warn('[Jukebox] 恢复待机动画失败:', error);
                    }
                }
            });
        };

        // 取消动作排在它要取消的那个操作后面毫无意义：一条卡在慢动画加载里的
        // play 会把后面所有指令一起堵死，而声音早就出来了。这不止 stop —— 后来的
        // play / next / previous 同样是替换意图，用户已经不要那条在途的了。
        //
        // 但直接插队执行会把同一拍到达的两条颠倒（入队走的是微任务，插队是同步的），
        // 结果变成「新的先跑、旧的后跑」。所以只把「作废在途播放」这一步就地做掉——
        // 声音立刻停，卡住的那条也会在下一个世代检查处解开——指令本身仍然按顺序
        // 排队执行，次序不变。
        var normalizedControlAction = String(payload.action || '').trim().toLowerCase();
        if (normalizedControlAction === 'stop' || normalizedControlAction === 'play') {
            _jukeboxSupersedeGeneration += 1;
        }
        if (normalizedControlAction === 'play'
            || normalizedControlAction === 'next'
            || normalizedControlAction === 'previous') {
            // 自增在前、取号在后，所以顶替者自己记的是新世代，不会被自己顶掉。
            arrivalSupersedeGeneration = _jukeboxSupersedeGeneration;
        }
        var preemptingActions = ['stop', 'play', 'next', 'previous'];
        if (preemptingActions.indexOf(normalizedControlAction) >= 0) {
            // 取消也得按归属走：在途的那条 play 可能正跑在独立点唱机窗口里，
            // 本窗口的 cancelActivePlayback 够不着它，队列里的 stop 就只能干等
            // 一次转发超时。
            //
            // 两个可能的播放方都要取消，不能二选一（归属允许在指令排队期间变化），
            // 而且必须各自包 try —— 共用一个的话前一个抛异常会把后一个整个跳过，
            // 那正是这段代码要堵的洞。
            var cancelLoader = window.__nekoJukeboxLoader;
            var cancelOwnerAlive = !!(cancelLoader
                && typeof cancelLoader.hasControlOwner === 'function'
                && cancelLoader.hasControlOwner());
            if (cancelOwnerAlive && typeof cancelLoader.cancelOnOwner === 'function') {
                try {
                    cancelLoader.cancelOnOwner(normalizedControlAction);
                } catch (error) {
                    console.warn('[Jukebox] 作废拥有者在途播放失败:', error);
                }
            }
            if (window.Jukebox && typeof window.Jukebox.cancelActivePlayback === 'function') {
                try {
                    // 相对导航不静音：目标可能不存在，那时这条指令是空操作，
                    // 不该把正在放的歌停掉。判据与顶替那套一致。
                    window.Jukebox.cancelActivePlayback({
                        silenceAudio: normalizedControlAction !== 'next'
                            && normalizedControlAction !== 'previous',
                        // The queued stop below bumps playRequestId again and
                        // would abandon an idle restore started now; let it
                        // restore once instead (runCommand settles any leftover).
                        // The sound still stops now; the idle pose comes back
                        // when the stop's turn in the queue comes.
                        deferIdleRestore: normalizedControlAction === 'stop'
                    });
                } catch (error) {
                    console.warn('[Jukebox] 作废本地在途播放失败:', error);
                }
            }
        }
        _jukeboxControlQueue = _jukeboxControlQueue.then(runCommand, runCommand);
    }

    function cancelPendingMusicCommand() {
        _musicCommandStopGeneration++;
    }

    return {
        cancelPendingMusicCommand, handleMusicPlayUrlResponse, handleMusicCommandResponse,
        handleJukeboxControlResponse,
    };
}
