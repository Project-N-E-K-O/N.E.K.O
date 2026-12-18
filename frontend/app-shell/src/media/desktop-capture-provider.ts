/**
 * Resolve the desktop capture bridge exposed by the active desktop shell.
 *
 * Electron installs `window.electronDesktopCapturer` from its preload script.
 * Tauri injects `window.tauriDesktopCapturer` after navigating to the local
 * backend page. Consumers must resolve the provider at call time because the
 * Tauri bridge is not present while the startup document is loading.
 */
export interface CaptureSource { id: string; name?: string }
export interface CaptureProvider {
    sourceEnumerationMayPrompt?: boolean;
    getSources?(options: {
        types: Array<'window' | 'screen'>; thumbnailSize: { width: number; height: number };
    }): Promise<CaptureSource[]>;
    captureSourceAsDataUrl?(sourceId: string): Promise<{ success: boolean; dataUrl?: string } | null>;
    [name: string]: unknown;
}
type CaptureMethod = (...args: unknown[]) => unknown;

declare const window: Window & {
    tauriDesktopCapturer?: CaptureProvider;
    electronDesktopCapturer?: CaptureProvider;
    getDesktopCaptureProvider(): CaptureProvider | null;
    desktopSourceEnumerationMayPrompt(provider?: CaptureProvider | null): boolean;
    invokeDesktopCaptureWithTimeout(
        provider: CaptureProvider | null, methodName: string,
        methodArgs: readonly unknown[], timeoutMs?: number,
    ): Promise<unknown>;
    captureDesktopSourceWithTimeout(
        provider: CaptureProvider | null, methodName: string, sourceId: string,
        options: unknown, timeoutMs?: number,
    ): Promise<unknown>;
};

export function init(): void {
    'use strict';

    var DESKTOP_CAPTURE_TIMEOUT_MS = 3000;

    window.getDesktopCaptureProvider = function () {
        if (window.tauriDesktopCapturer) return window.tauriDesktopCapturer;
        if (window.electronDesktopCapturer) return window.electronDesktopCapturer;
        return null;
    };

    /**
     * Whether enumerating the provider's sources may open a system dialog
     * (xdg-desktop-portal on Linux/Wayland). Every consumer reads this instead
     * of the raw `sourceEnumerationMayPrompt` field.
     *
     * Bridges that predate the flag are inferred from the renderer platform,
     * mirroring the flag's value in N.E.K.O.-PC (`process.platform === 'linux'`).
     * They must not all be treated as prompting: a legacy macOS bridge without
     * screen-recording permission also returns a single source on one display,
     * which would be mistaken for a portal pick.
     */
    window.desktopSourceEnumerationMayPrompt = function (provider) {
        if (!provider) return false;
        if (typeof provider.sourceEnumerationMayPrompt === 'boolean') {
            return provider.sourceEnumerationMayPrompt;
        }
        var userAgent = String((navigator && navigator.userAgent) || '');
        return /Linux/.test(userAgent) && !/Android/.test(userAgent);
    };

    /**
     * Invoke a desktop capture bridge method with one shared timeout contract.
     *
     * Calling through the provider preserves Electron preload methods that rely
     * on `this`, while the explicit argument array preserves each bridge method's
     * public call shape. The underlying native request cannot be cancelled, but
     * its late result is detached after the bounded wait.
     */
    window.invokeDesktopCaptureWithTimeout = async function (
        provider,
        methodName,
        methodArgs,
        timeoutMs
    ) {
        if (!provider || typeof provider[methodName] !== 'function') {
            throw new Error('Desktop capture method unavailable: ' + methodName);
        }

        var args = Array.isArray(methodArgs) ? methodArgs : [];

        var effectiveTimeoutMs = Number(timeoutMs);
        if (!Number.isFinite(effectiveTimeoutMs) || effectiveTimeoutMs <= 0) {
            effectiveTimeoutMs = DESKTOP_CAPTURE_TIMEOUT_MS;
        }

        var timeoutId: ReturnType<typeof setTimeout> | null = null;
        try {
            return await Promise.race([
                Promise.resolve().then(function () {
                    return (provider[methodName] as CaptureMethod).apply(provider, args);
                }),
                new Promise(function (_, reject) {
                    timeoutId = setTimeout(function () {
                        var error: Error & { code?: string } = new Error('Desktop capture timeout: ' + methodName);
                        error.code = 'DESKTOP_CAPTURE_TIMEOUT';
                        reject(error);
                    }, effectiveTimeoutMs);
                })
            ]);
        } finally {
            if (timeoutId !== null) clearTimeout(timeoutId);
        }
    };

    window.captureDesktopSourceWithTimeout = function (
        provider,
        methodName,
        sourceId,
        options,
        timeoutMs
    ) {
        return window.invokeDesktopCaptureWithTimeout(
            provider,
            methodName,
            [sourceId, options],
            timeoutMs
        );
    };
}
