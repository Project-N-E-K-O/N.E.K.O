import type { WebSocketEnvironment } from './types';

export function createCaptureBridgeCodec(
    env: WebSocketEnvironment,
) {
    const { window, S } = env;

    const CAPTURE_BRIDGE_REANNOUNCE_INTERVAL_MS = 250;
    const CAPTURE_BRIDGE_REANNOUNCE_MAX_ATTEMPTS = 40;
    const CAPTURE_BRIDGE_REGION_IMAGE_MAX_CHARS = 9 * 1024 * 1024;

    function resolveDesktopCaptureProvider() {
        return typeof window.getDesktopCaptureProvider === 'function'
            ? window.getDesktopCaptureProvider()
            : null;
    }

    function announceCaptureBridgeStatus(socket: WebSocket) {
        if (!socket || socket !== S.socket || socket.readyState !== WebSocket.OPEN) {
            return true;
        }
        try {
            var dc = resolveDesktopCaptureProvider();
            var available = !!(dc && (
                (dc.getSources && dc.captureSourceAsDataUrl)
                || dc.captureDesktopRegionAsDataUrl
            ));
            socket.send(JSON.stringify({
                action: 'capture_bridge_status',
                available: available,
                capabilities: {
                    getSources: !!(dc && dc.getSources),
                    captureSourceAsDataUrl: !!(dc && dc.captureSourceAsDataUrl),
                    captureSourceWithoutNeko: !!(dc && dc.captureSourceWithoutNeko),
                    captureDesktopRegionAsDataUrl: !!(dc && dc.captureDesktopRegionAsDataUrl),
                    captureComputerUseScreen: !!(dc && dc.captureComputerUseScreen)
                }
            }));
            return available;
        } catch (_) {
            return false;
        }
    }

    function getCaptureBridgeCropTranslations() {
        var keys = [
            'chat.cropTabScreenshot', 'chat.cropTabHideNeko', 'chat.cropTabCancel',
            'chat.cropClearSelectionTitle', 'chat.cropConfirmTitle'
        ];
        var translations: Record<string, string> = {};
        if (typeof window.t !== 'function') return translations;
        keys.forEach(function (key) {
            try {
                var value = window.t(key);
                if (typeof value === 'string' && value && value !== key) {
                    translations[key] = value;
                }
            } catch (_) { /* use crop overlay fallback */ }
        });
        return translations;
    }

    function loadCaptureBridgeImage(dataUrl: string) {
        return new Promise<HTMLImageElement>(function (resolve, reject) {
            var image = new Image();
            image.onload = function () { resolve(image); };
            image.onerror = function () { reject(new Error('invalid_capture_image')); };
            image.src = dataUrl;
        });
    }

    async function boundCaptureBridgeRegionImage(dataUrl: string) {
        if (typeof dataUrl !== 'string' || dataUrl.indexOf('data:image/') !== 0) return null;
        if (dataUrl.length <= CAPTURE_BRIDGE_REGION_IMAGE_MAX_CHARS) return dataUrl;

        var image;
        try {
            image = await loadCaptureBridgeImage(dataUrl);
        } catch (_) {
            return null;
        }
        var scales = [1, 0.85, 0.7, 0.55];
        var qualities = [0.92, 0.85, 0.75];
        for (var scaleIndex = 0; scaleIndex < scales.length; scaleIndex++) {
            var canvas = document.createElement('canvas');
            canvas.width = Math.max(1, Math.round(image.naturalWidth * scales[scaleIndex]));
            canvas.height = Math.max(1, Math.round(image.naturalHeight * scales[scaleIndex]));
            var context = canvas.getContext('2d');
            if (!context) return null;
            context.drawImage(image, 0, 0, canvas.width, canvas.height);
            for (var qualityIndex = 0; qualityIndex < qualities.length; qualityIndex++) {
                var candidate = canvas.toDataURL('image/jpeg', qualities[qualityIndex]);
                if (candidate.length <= CAPTURE_BRIDGE_REGION_IMAGE_MAX_CHARS) {
                    return candidate;
                }
                await Promise.resolve();
            }
        }
        return null;
    }

    function reannounceCaptureBridgeWhenReady(socket: WebSocket, attempt: number) {
        if (attempt >= CAPTURE_BRIDGE_REANNOUNCE_MAX_ATTEMPTS) return;
        setTimeout(function () {
            if (!socket || socket !== S.socket || socket.readyState !== WebSocket.OPEN) return;
            if (!announceCaptureBridgeStatus(socket)) {
                reannounceCaptureBridgeWhenReady(socket, attempt + 1);
            }
        }, CAPTURE_BRIDGE_REANNOUNCE_INTERVAL_MS);
    }

    return {
        boundCaptureBridgeRegionImage, resolveDesktopCaptureProvider, announceCaptureBridgeStatus,
        reannounceCaptureBridgeWhenReady, getCaptureBridgeCropTranslations,
    };
}
