import type { Payload, WebSocketEnvironment } from './types';
import type { createCaptureBridgeCodec } from './capture-bridge-codec';

export function createComputerUseCaptureBridge(
    env: WebSocketEnvironment, captureCodec: ReturnType<typeof createCaptureBridgeCodec>,
) {
    const { window, S } = env;
    const { boundCaptureBridgeRegionImage, resolveDesktopCaptureProvider } = captureCodec;

    let _computerUseStream: MediaStream | null = null;
    let _computerUseStreamPending: Promise<boolean> | null = null;
    let _computerUseDisplayRequestPending: Promise<MediaStream> | null = null;
    let _computerUseStreamGeneration = 0;
    let _computerUseStreamOwnerToken: string | null = null;
    let _computerUseCaptureFailure = '';

    window.computerUseNeedsCaptureStream = function () {
        var provider = resolveDesktopCaptureProvider();
        return !!(provider && provider.computerUseNeedsStream);
    };
    window.getComputerUseCaptureFailure = function () { return _computerUseCaptureFailure; };
    window.computerUseNativeCaptureAvailable = async function () {
        try {
            var controller = new AbortController();
            var timer = setTimeout(function () { controller.abort(); }, 1500);
            try {
                var response = await fetch('/api/agent/computer-use/native-capture-available', {
                    cache: 'no-store', signal: controller.signal
                });
                if (!response.ok) return false;
                var body = await response.json();
                return body && body.success === true && body.available === true;
            } finally { clearTimeout(timer); }
        } catch (_) { return false; }
    };

    function releaseComputerUseCapture() {
        _computerUseStreamGeneration += 1;
        _computerUseStreamPending = null;
        var provider = resolveDesktopCaptureProvider();
        if (provider && _computerUseStreamOwnerToken
            && typeof provider.setComputerUseStreamOwner === 'function') {
            provider.setComputerUseStreamOwner(false, _computerUseStreamOwnerToken).catch(function () {});
        }
        _computerUseStreamOwnerToken = null;
        var stream = _computerUseStream;
        _computerUseStream = null;
        if (stream) stream.getTracks().forEach(function (track: MediaStreamTrack) { track.stop(); });
    }

    async function captureComputerUseLiveStream(provider: Payload) {
        var stream = _computerUseStream && _computerUseStream.active
            ? _computerUseStream : S.screenCaptureStream;
        var videoTrack = stream && stream.getVideoTracks && stream.getVideoTracks()[0];
        var surface = videoTrack && videoTrack.getSettings
            ? videoTrack.getSettings().displaySurface : null;
        var selectedScreen = stream === _computerUseStream
            || (typeof S.selectedScreenSourceId === 'string'
                && S.selectedScreenSourceId.startsWith('screen:'));
        if (!stream || !stream.active || !videoTrack || videoTrack.readyState !== 'live'
            || (surface !== 'monitor' && (surface || !selectedScreen))
            || typeof window.captureFrameFromStream !== 'function') return null;
        // A failed display lookup or frame read means "no reusable frame", so
        // callers still reach their fallback instead of reporting a hard error.
        try {
            var displayCount = typeof provider.getComputerUseDisplayCount === 'function'
                ? await provider.getComputerUseDisplayCount() : null;
            if (displayCount !== 1) return null;
            var frame = await window.captureFrameFromStream(stream, 0.8, true);
            return frame && frame.dataUrl ? await boundCaptureBridgeRegionImage(frame.dataUrl) : null;
        } catch (_) {
            return null;
        }
    }

    var computerUseBrokerProvider = resolveDesktopCaptureProvider();
    if (computerUseBrokerProvider && typeof computerUseBrokerProvider.onComputerUseFrameRequest === 'function') {
        computerUseBrokerProvider.onComputerUseFrameRequest(async function () {
            var image = await captureComputerUseLiveStream(computerUseBrokerProvider);
            return image ? { success: true, dataUrl: image } : { success: false };
        });
    }

    // Called synchronously from the user's keyboard-control toggle so Chromium
    // sees a user gesture. The portal chooser is opened once and the live stream
    // is reused by later Agent requests.
    window.prepareComputerUseCapture = function () {
        var provider = resolveDesktopCaptureProvider();
        // Only a Wayland desktop needs the authorised stream. Elsewhere the
        // backend captures natively, so a screen-share prompt (or macOS
        // screen-recording indicator) would be pure cost.
        if (!provider || provider.computerUseNeedsStream !== true) {
            _computerUseCaptureFailure = '';
            return Promise.resolve(false);
        }
        if (typeof provider.captureComputerUseScreen !== 'function'
            || !navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia
            || (window.screen && window.screen.isExtended === true)
            || (typeof S.selectedScreenSourceId === 'string'
                && S.selectedScreenSourceId.startsWith('window:'))) {
            _computerUseCaptureFailure = 'capture_unavailable_or_window_selected';
            return Promise.resolve(false);
        }
        if (_computerUseStream && _computerUseStream.active) {
            _computerUseCaptureFailure = '';
            return Promise.resolve(true);
        }
        if (_computerUseStreamPending) return _computerUseStreamPending;
        // The UI timeout cannot cancel Chromium's chooser. Wait for that
        // request to settle before allowing another system permission prompt.
        if (_computerUseDisplayRequestPending) {
            _computerUseCaptureFailure = 'display_media_pending';
            return Promise.resolve(false);
        }

        var generation = _computerUseStreamGeneration;
        // Invoke getDisplayMedia before any await: transient user activation
        // would otherwise be lost while querying Electron display metadata.
        var request;
        try {
            // Numbered by the mask module (#3474): this request replaces the
            // source the desktop shell remembers for this window.
            var captureMask = window.appCaptureMask;
            var displayMediaOptions = {
                video: { displaySurface: 'monitor', frameRate: { max: 1 } },
                audio: false
            };
            request = captureMask && typeof captureMask.requestDisplayMedia === 'function'
                ? captureMask.requestDisplayMedia(navigator.mediaDevices, displayMediaOptions)
                : navigator.mediaDevices.getDisplayMedia(displayMediaOptions);
        } catch (_) {
            _computerUseCaptureFailure = 'display_media_request_failed';
            return Promise.resolve(false);
        }
        var displayRequest = Promise.resolve(request);
        _computerUseDisplayRequestPending = displayRequest;
        displayRequest.then(function () {
            if (_computerUseDisplayRequestPending === displayRequest) _computerUseDisplayRequestPending = null;
        }, function () {
            if (_computerUseDisplayRequestPending === displayRequest) _computerUseDisplayRequestPending = null;
        });
        // Chromium may leave getDisplayMedia pending without showing a portal
        // chooser. Settle the UI, and stop any stream delivered after timeout.
        var requestTimedOut = false;
        var boundedRequest = new Promise<MediaStream | null>(function (resolve, reject) {
            var timer = setTimeout(function () {
                requestTimedOut = true;
                resolve(null);
            }, 5000);
            displayRequest.then(function (stream) {
                if (requestTimedOut) {
                    stream.getTracks().forEach(function (track: MediaStreamTrack) { track.stop(); });
                    return;
                }
                clearTimeout(timer);
                resolve(stream);
            }, function (error) {
                if (requestTimedOut) return;
                clearTimeout(timer);
                reject(error);
            });
        });
        var pending = boundedRequest.then(async function (stream) {
            if (!stream) {
                _computerUseCaptureFailure = 'display_media_timeout';
                return false;
            }
            var track = stream.getVideoTracks()[0];
            var surface = track && track.getSettings ? track.getSettings().displaySurface : null;
            var displayCount = null;
            try {
                displayCount = typeof provider.getComputerUseDisplayCount === 'function'
                    ? await provider.getComputerUseDisplayCount() : null;
            } catch (_) { /* no trusted display mapping */ }
            if (generation !== _computerUseStreamGeneration || !track
                || track.readyState !== 'live'
                || (surface && surface !== 'monitor')
                || displayCount !== 1) {
                _computerUseCaptureFailure = displayCount !== 1
                    ? 'single_display_required' : 'monitor_stream_unavailable';
                stream.getTracks().forEach(function (item: Payload) { item.stop(); });
                return false;
            }
            if (typeof provider.setComputerUseStreamOwner === 'function') {
                var ownerToken = String(generation) + ':' + Date.now();
                var ownership;
                try {
                    ownership = await provider.setComputerUseStreamOwner(true, ownerToken);
                } catch (error) {
                    stream.getTracks().forEach(function (item: Payload) { item.stop(); });
                    throw error;
                }
                if (!ownership || ownership.success !== true || generation !== _computerUseStreamGeneration) {
                    provider.setComputerUseStreamOwner(false, ownerToken).catch(function () {});
                    _computerUseCaptureFailure = 'screen_stream_owner_unavailable';
                    stream.getTracks().forEach(function (item: Payload) { item.stop(); });
                    return false;
                }
                _computerUseStreamOwnerToken = ownerToken;
            }
            _computerUseStream = stream;
            _computerUseCaptureFailure = '';
            track.addEventListener('ended', function () {
                if (_computerUseStream === stream) releaseComputerUseCapture();
            }, { once: true });
            return true;
        }).catch(function (error) {
            _computerUseCaptureFailure = error && error.name || 'display_media_denied';
            return false;
        }).finally(function () {
            if (_computerUseStreamPending === pending) _computerUseStreamPending = null;
        });
        _computerUseStreamPending = pending;
        return pending;
    };
    window.releaseComputerUseCapture = releaseComputerUseCapture;
    window.addEventListener('beforeunload', releaseComputerUseCapture);

    function hasComputerUseStream() {
        return Boolean(_computerUseStream);
    }

    return {
        releaseComputerUseCapture, hasComputerUseStream, captureComputerUseLiveStream,
    };
}
