import type { WebSocketServices } from '../services';
import type { Payload, WsHandlers } from '../types';

export function createCaptureHandlers(services: WebSocketServices) {
    const { window, S } = services;
    const { captureComputerUseLiveStream } = services.computerUse;
    const {
        boundCaptureBridgeRegionImage, getCaptureBridgeCropTranslations, resolveDesktopCaptureProvider,
    } = services.captureCodec;

    // init.js owns document.currentScript only during synchronous activation.
    // Keep the page's static asset version for the later inspection request.
    let inspectionQuery = '';
    try {
        const script = typeof document !== 'undefined' ? document.currentScript : null;
        if (script && 'src' in script && script.src) {
            const version = new URL(script.src, document.baseURI).searchParams.get('v');
            if (version) inspectionQuery = '?v=' + encodeURIComponent(version);
        }
    } catch { /* Non-browser hosts can still load the unversioned asset. */ }

    return {
        // -------- capture_bridge_computer_use_request (full desktop) --------
        capture_bridge_computer_use_request(response, _thisSocket) {
            (async function () {
                var responseSocket = _thisSocket;
                var requestId = response.request_id || '';
                var sendResult = function (payload: Payload) {
                    if (!responseSocket || responseSocket.readyState !== WebSocket.OPEN) return;
                    payload.action = 'capture_bridge_computer_use_response';
                    payload.request_id = requestId;
                    responseSocket.send(JSON.stringify(payload));
                };
                try {
                    var dc = resolveDesktopCaptureProvider();
                    if (!dc || typeof dc.captureComputerUseScreen !== 'function') {
                        sendResult({ success: false, error: 'unavailable' });
                        return;
                    }
                    var reused = await captureComputerUseLiveStream(dc);
                    if (reused) {
                        sendResult({ success: true, image: reused });
                        return;
                    }
                    // A Linux source enumeration may reopen the desktop
                    // portal every step. A broker reads the already-owned
                    // stream in Chat without enumerating sources.
                    if (dc.sourceEnumerationMayPrompt === true
                        && !(dc.computerUseSharedStreamBroker === true
                            && dc.computerUseNeedsStream === true)) {
                        sendResult({ success: false, error: 'SCREEN_STREAM_REQUIRED' });
                        return;
                    }
                    var frame = await window.invokeDesktopCaptureWithTimeout(
                        dc, 'captureComputerUseScreen', [], 22000
                    );
                    if (!frame || frame.success !== true || !frame.dataUrl) {
                        sendResult({ success: false, error: frame && frame.error || 'capture_failed' });
                        return;
                    }
                    var boundedFrame = await boundCaptureBridgeRegionImage(frame.dataUrl);
                    if (!boundedFrame) {
                        sendResult({ success: false, error: 'image_too_large' });
                        return;
                    }
                    sendResult({ success: true, image: boundedFrame });
                } catch (captureError) {
                    const code = captureError && typeof captureError === 'object' && 'code' in captureError
                        ? captureError.code : undefined;
                    sendResult({ success: false, error: code || 'capture_failed' });
                }
            })();
        },

        // -------- capture_bridge_region_request (interactive desktop selection) --------
        capture_bridge_region_request(response, _thisSocket) {
            (async function () {
                var requestId = response.request_id || '';
                var responseSocket = _thisSocket;
                var sendRegionResp = function (payload: Payload) {
                    if (!responseSocket || responseSocket.readyState !== WebSocket.OPEN) return;
                    payload.action = 'capture_bridge_region_response';
                    payload.request_id = requestId;
                    responseSocket.send(JSON.stringify(payload));
                };
                try {
                    var dc = resolveDesktopCaptureProvider();
                    if (!dc || typeof dc.captureDesktopRegionAsDataUrl !== 'function') {
                        sendRegionResp({ success: false, error: 'unavailable' });
                        return;
                    }
                    var regionResult = await dc.captureDesktopRegionAsDataUrl({
                        selectionOnly: response.selection_only === true,
                        copyToClipboard: response.copy_to_clipboard !== false,
                        sessionTimeoutMs: response.session_timeout_ms,
                        allowPin: false,
                        returnDataUrl: true,
                        includeOriginalDataUrl: false,
                        translations: getCaptureBridgeCropTranslations()
                    });
                    if (!regionResult || regionResult.canceled || regionResult.cancelled) {
                        sendRegionResp({ success: false, canceled: true });
                        return;
                    }
                    if (regionResult.success === false) {
                        sendRegionResp({
                            success: false,
                            error: regionResult.error || regionResult.code || 'capture_failed'
                        });
                        return;
                    }
                    var regionDataUrl = typeof regionResult === 'string'
                        ? regionResult
                        : regionResult.dataUrl;
                    regionDataUrl = await boundCaptureBridgeRegionImage(regionDataUrl);
                    if (!regionDataUrl) {
                        sendRegionResp({ success: false, error: 'image_too_large' });
                        return;
                    }
                    sendRegionResp({ success: true, image: regionDataUrl });
                } catch (regionError) {
                    const reason = regionError && typeof regionError === 'object' ? regionError : {};
                    const regionCode = ('code' in reason && reason.code) || ('message' in reason && reason.message);
                    sendRegionResp({ success: false, error: regionCode || 'internal_error' });
                }
            })();
        },

        // -------- capture_bridge_request (galgame OCR window capture) --------
        capture_bridge_request(response, _thisSocket) {
            (async function () {
                var requestId = response.request_id || '';
                var responseSocket = _thisSocket;
                var sendResp = function (payload: Payload) {
                    if (!responseSocket || responseSocket.readyState !== WebSocket.OPEN) return;
                    payload.action = 'capture_bridge_response';
                    payload.request_id = requestId;
                    responseSocket.send(JSON.stringify(payload));
                };
                var sourcePidMatches = function (source: Payload, pidValue: unknown) {
                    if (!source || !pidValue) return false;
                    var expected = String(pidValue);
                    var directPid = source.pid || source.processId || source.ownerPid;
                    if (directPid !== undefined && directPid !== null && String(directPid) === expected) {
                        return true;
                    }
                    return false;
                };
                var sourceIdMatchesTarget = function (source: Payload, targetValue: unknown) {
                    if (!source || !targetValue) return false;
                    var expected = String(targetValue);
                    var sourceId = String(source.id || '');
                    if (sourceId === expected) return true;
                    var tokens = sourceId.split(/[^0-9A-Za-z]+/);
                    for (var idx = 0; idx < tokens.length; idx++) {
                        if (tokens[idx] === expected) return true;
                    }
                    return false;
                };
                var normalizeCaptureBridgeImage = function (result: Payload | string) {
                    if (typeof result === 'string') return result || null;
                    if (!result || typeof result !== 'object') return null;
                    if (result.success === false) return null;
                    return (typeof result.dataUrl === 'string' && result.dataUrl) ? result.dataUrl : null;
                };
                try {
                    var dc = resolveDesktopCaptureProvider();
                    if (!dc || !dc.getSources) {
                        sendResp({ success: false, error: 'unavailable' });
                        return;
                    }
                    var targetId = typeof response.target_id === 'string'
                        ? response.target_id.trim() : '';
                    if (targetId === '0' || targetId === '<target_id>') {
                        targetId = '';
                    }
                    var pid = typeof response.pid === 'number' ? response.pid : 0;
                    var title = typeof response.title === 'string' ? response.title : '';
                    var pidStr = pid > 0 ? String(pid) : '';
                    var lowerTitle = title.toLowerCase();
                    var sources = [];
                    try {
                        sources = await dc.getSources({
                            types: ['window'],
                            thumbnailSize: { width: 80, height: 45 }
                        });
                    } catch (gsErr) {
                        sendResp({ success: false, error: 'get_sources_failed' });
                        return;
                    }
                    if (!sources || !sources.length) {
                        sendResp({ success: false, error: 'source_not_found' });
                        return;
                    }
                    // Match priority: target_id exact/source-token > exact pid/token > title substring.
                    // Never blindly pick the first window.
                    var matched = null;
                    if (targetId) {
                        for (var i = 0; i < sources.length; i++) {
                            if (sourceIdMatchesTarget(sources[i], targetId)) {
                                matched = sources[i];
                                break;
                            }
                        }
                    }
                    if (!matched && pidStr) {
                        for (var j = 0; j < sources.length; j++) {
                            if (sourcePidMatches(sources[j], pidStr)) {
                                matched = sources[j];
                                break;
                            }
                        }
                    }
                    if (!matched && lowerTitle) {
                        for (var k = 0; k < sources.length; k++) {
                            var name = (sources[k].name || '').toLowerCase();
                            if (name && name.indexOf(lowerTitle) !== -1) {
                                matched = sources[k];
                                break;
                            }
                        }
                    }
                    if (!matched) {
                        sendResp({ success: false, error: 'source_not_found' });
                        return;
                    }
                    var dataUrl = null;
                    var captureResult = null;
                    if (typeof dc.captureSourceWithoutNeko === 'function') {
                        try {
                            captureResult = await window.captureDesktopSourceWithTimeout(
                                dc,
                                'captureSourceWithoutNeko',
                                matched.id
                            );
                            dataUrl = normalizeCaptureBridgeImage(captureResult);
                        } catch (_woNekoErr) {
                            dataUrl = null;
                        }
                    }
                    if (!dataUrl && typeof dc.captureSourceAsDataUrl === 'function') {
                        try {
                            captureResult = await window.captureDesktopSourceWithTimeout(
                                dc,
                                'captureSourceAsDataUrl',
                                matched.id
                            );
                            dataUrl = normalizeCaptureBridgeImage(captureResult);
                        } catch (_dataUrlErr) {
                            dataUrl = null;
                        }
                    }
                    if (!dataUrl) {
                        sendResp({ success: false, error: 'capture_failed' });
                        return;
                    }
                    sendResp({
                        success: true,
                        image: dataUrl,
                        source_id: matched.id || ''
                    });
                } catch (capErr) {
                    try { sendResp({ success: false, error: 'internal_error' }); } catch (_) {}
                }
            })();
        },

        // Screen inspection remains lazy and separate from the capture bridge.
        request_screen_inspection(response, _thisSocket) {
            const inspectionModule: string = '/static/dist/app-shell/neko-screen-inspection.js';
            import(/* @vite-ignore */ inspectionModule + inspectionQuery)
                .then(mod => mod.handleScreenInspection(response, S, _thisSocket))
                .catch(() => {
                    if (_thisSocket === S.socket && _thisSocket.readyState === WebSocket.OPEN) {
                        _thisSocket.send(JSON.stringify({action: 'screen_inspection_response',
                            request_id: response.request_id, success: false, error: 'capture_failed'}));
                    }
                });
        },

        request_screenshot(response) {
            (async function () {
                // 应答属于收到请求的这条连接：截图和遮罩期间 S.socket 可能被换掉（例如切换角色），
                // 不能把旧会话的截图发到新连接上。
                var requestSocket = S.socket;
                function sendScreenshotReply(reply: Payload) {
                    if (!S.socket || S.socket !== requestSocket || S.socket.readyState !== WebSocket.OPEN) {
                        if (S.socket !== requestSocket) console.log('[截图请求] 截图期间连接已更换，不发送应答');
                        return;
                    }
                    // Echo the ID for every reply, including privacy/tutorial
                    // declines and the legacy capture-function path.
                    if (typeof response.request_id === 'string' && response.request_id) {
                        reply.request_id = response.request_id;
                    }
                    S.socket.send(JSON.stringify(reply));
                }
                function replySuppressedScreenshot() {
                    var tutorialBlocked = typeof window.isNekoHomeTutorialProactiveSuppressed === 'function'
                        && window.isNekoHomeTutorialProactiveSuppressed();
                    // Screen consent from both this window's value and the
                    // latest saved setting (appProactive.isVisionConsentHeldNow):
                    // a revocation on either side declines.
                    var proactiveApi = window.appProactive;
                    var privacyBlocked;
                    if (proactiveApi && typeof proactiveApi.isVisionConsentHeldNow === 'function') {
                        privacyBlocked = !proactiveApi.isVisionConsentHeldNow();
                    } else {
                        privacyBlocked = S.proactiveVisionEnabled === false
                            || (!!proactiveApi
                                && typeof proactiveApi.isProactiveVisionEnabledNow === 'function'
                                && !proactiveApi.isProactiveVisionEnabledNow());
                    }
                    if (!tutorialBlocked && !privacyBlocked) return false;
                    sendScreenshotReply({ action: 'screenshot_response', data: '', declined: true });
                    return true;
                }
                try {
                    if (replySuppressedScreenshot()) return;
                    var dataUrl = null;
                    // captureType 由截图函数在抓帧那一刻定好，这里不再二次推断：
                    // 抓帧是异步的，等到这一步 S 里的流 / 源可能已经换人。
                    var shotCaptureType = null;
                    var hasPairedCaptureType = false;
                    var pinnedAvatarPos = null;
                    var hasPinnedAvatarPos = false;
                    if (window.appProactive
                        && typeof window.appProactive.captureProactiveChatScreenshotWithSource === 'function') {
                        var shot = await window.appProactive.captureProactiveChatScreenshotWithSource();
                        if (shot && shot.declined === true) {
                            sendScreenshotReply({ action: 'screenshot_response', data: '', declined: true });
                            return;
                        }
                        dataUrl = shot && shot.dataUrl ? shot.dataUrl : null;
                        shotCaptureType = shot ? (shot.captureType || null) : null;
                        hasPairedCaptureType = true;
                        // 截图函数在拿到原图后、遮罩之前算好的 Avatar 位置（遮罩是异步的，事后再读会对不上）。
                        if (shot && shot.avatarPositionPinned === true) {
                            pinnedAvatarPos = shot.avatarPosition || null;
                            hasPinnedAvatarPos = true;
                        }
                    } else if (typeof window.captureProactiveChatScreenshot === 'function') {
                        dataUrl = await window.captureProactiveChatScreenshot();
                    }
                    if (replySuppressedScreenshot()) return;
                    // 拿不到图（dataUrl 为空）时不回应答，后端超时后会自己截整屏兜底（不遮）。
                    // 若以后遮罩的退化策略改成丢帧，这里要对被丢的帧回 declined: true，
                    // 见 app-capture-mask.js 的 decideWhenGeometryUnavailable。
                    if (dataUrl && S.socket && S.socket.readyState === WebSocket.OPEN) {
                        var respMsg: Payload = { action: 'screenshot_response', data: dataUrl };
                        // null = 窗口截图或无法确定 → 不叠加
                        var captureType = null;
                        if (hasPairedCaptureType) {
                            captureType = shotCaptureType;
                        } else {
                            // 旧契约兜底：拿不到带来源的截图函数时只能就地推断。
                            if (typeof window.detectScreenshotCaptureType === 'function') {
                                captureType = window.detectScreenshotCaptureType(
                                    S.screenCaptureStream, S.selectedScreenSourceId
                                );
                            }
                            // 这一步必须是独立判断而不是 else：detect 存在但判不出
                            // （无流无源的后端整屏兜底）时也要提升成 'screen'。写成
                            // else if 会让它只在 detect 缺席时生效，后端把「不带坐标」
                            // 当明确的否定信号，于是整屏图变成永久不叠。
                            if (captureType === null
                                && !S.screenCaptureStream && !S.selectedScreenSourceId) {
                                captureType = 'screen';
                            }
                        }
                        var avatarPos = hasPinnedAvatarPos
                            ? pinnedAvatarPos
                            : (typeof window.getAvatarScreenPosition === 'function'
                                ? window.getAvatarScreenPosition(captureType) : null);
                        if (avatarPos) {
                            respMsg.avatar_position = avatarPos;
                        }
                        sendScreenshotReply(respMsg);
                    }
                } catch (e2) {
                    // 抛错也可能发生在权限撤回之后，不能静默超时再由后端补截。
                    if (replySuppressedScreenshot()) return;
                    console.warn('[App] request_screenshot capture failed:', e2);
                }
            })();
        },
    } satisfies WsHandlers;
}
