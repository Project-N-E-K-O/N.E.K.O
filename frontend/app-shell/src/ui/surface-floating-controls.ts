/**
 * frontend/app-shell/src/ui/surface-floating-controls.ts
 * UI display helpers migrated from static/app/app-ui/.
 *
 * Strictly zero top-level side effects.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import type { UiRuntime } from './bootstrap-goodbye-and-toasts';

export function initSurfaceFloatingControls(rt: UiRuntime): void {
    window.appUi = window.appUi || {};
    if (!rt.mod) {
        rt.mod = window.appUi;
    }
    const PROGRAMMATIC_GOODBYE_RETURN_TIMEOUT_MS = 15000;
    let programmaticGoodbyeReturnPromise: Promise<boolean> | null = null;

    rt.setGoodbyePointerBlocked = function setGoodbyePointerBlocked(element, blocked, options) {
        if (!element) return;
        if (window.NekoPointerGate && typeof window.NekoPointerGate.setElementBlocked === 'function') {
            window.NekoPointerGate.setElementBlocked(element, 'goodbye', blocked, options);
            return;
        }
        if (blocked) {
            if (typeof element.setAttribute === 'function') {
                element.setAttribute('data-neko-pe-blocked', 'true');
            }
            if (element.style && typeof element.style.setProperty === 'function') {
                element.style.setProperty('pointer-events', 'none', 'important');
            }
        } else {
            if (typeof element.removeAttribute === 'function') {
                element.removeAttribute('data-neko-pe-blocked');
            }
            if (options && options.clearLegacyInlineNone === true && element.style &&
                typeof element.style.getPropertyValue === 'function' &&
                typeof element.style.removeProperty === 'function') {
                const inlineVal = String(element.style.getPropertyValue('pointer-events') || '').trim().toLowerCase();
                if (inlineVal === 'none') element.style.removeProperty('pointer-events');
            }
        }
    };
    const setGoodbyePointerBlocked = rt.setGoodbyePointerBlocked;

    function clearGoodbyeBlockIfHeld(el: any) {
        if (!el) return;
        const gate = window.NekoPointerGate;
        const hadGoodbye = (gate && typeof gate.isElementBlocked === 'function')
            ? gate.isElementBlocked(el, 'goodbye')
            : (typeof el.getAttribute === 'function' && el.getAttribute('data-neko-pe-blocked') === 'true');
        rt.setGoodbyePointerBlocked(el, false, hadGoodbye ? { clearLegacyInlineNone: true } : undefined);
    }

    rt.clearGoodbyePointerBlocks = function clearGoodbyePointerBlocks() {
        if (typeof document === 'undefined') return;
        const interactiveIds = [
            'live2d-canvas',
            'vrm-container',
            'vrm-canvas',
            'mmd-container',
            'mmd-canvas'
        ];
        for (let i = 0; i < interactiveIds.length; i++) {
            const el = document.getElementById(interactiveIds[i]);
            if (el) {
                clearGoodbyeBlockIfHeld(el);
            }
        }
        const pngtuberContainer = document.getElementById('pngtuber-container');
        if (pngtuberContainer) {
            // Preserve #pngtuber-container root passthrough (pointer-events: none !important);
            // only release the 'goodbye' token so child .pngtuber-image becomes clickable again.
            rt.setGoodbyePointerBlocked(pngtuberContainer, false);
            const pngtuberImage = typeof pngtuberContainer.querySelector === 'function'
                ? pngtuberContainer.querySelector('.pngtuber-image')
                : null;
            if (pngtuberImage) {
                clearGoodbyeBlockIfHeld(pngtuberImage);
            }
        }
        if (typeof document.querySelectorAll === 'function') {
            const popupSelectors = [
                '[id^="live2d-popup-"]',
                '[id^="vrm-popup-"]',
                '[id^="mmd-popup-"]',
                '[id^="pngtuber-popup-"]'
            ];
            for (let i = 0; i < popupSelectors.length; i++) {
                const popups = document.querySelectorAll(popupSelectors[i]);
                if (popups && typeof popups.forEach === 'function') {
                    popups.forEach((popup) => {
                        clearGoodbyeBlockIfHeld(popup);
                    });
                }
            }
        }
    };

    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        window.addEventListener('neko:goodbye-state-cleared', () => {
            rt.clearGoodbyePointerBlocks();
        });
    }

    rt.cancelGoodbyeReturn = function cancelGoodbyeReturn(reason = 'goodbye') {
        const operation = rt.nekoCatReturnOperation;
        rt.nekoCatReturnOperation = null;
        rt.nekoCatReturnInProgress = false;
        rt.cancelModelReturnEnter?.(reason);
        operation?.cancel(reason);
    };

    function getVisibleGoodbyeReturnContainer() {
        if (typeof rt.getVisibleIdleReturnBallContainer === 'function') {
            const container = rt.getVisibleIdleReturnBallContainer();
            if (container) return container;
        }
        return document.querySelector(
            '[id$="-return-button-container"][data-neko-return-visible="true"]'
        );
    }

    function isGoodbyeRuntimeActive() {
        if (typeof window.isNekoGoodbyeModeActive === 'function' && window.isNekoGoodbyeModeActive()) {
            return true;
        }
        return !!(
            (window.live2dManager && window.live2dManager._goodbyeClicked)
            || (window.vrmManager && window.vrmManager._goodbyeClicked)
            || (window.mmdManager && window.mmdManager._goodbyeClicked)
            || (window.pngtuberManager && window.pngtuberManager._goodbyeClicked)
        );
    }

    function isModelCatTransitionActive(direction?: any) {
        return typeof rt.isNekoModelCatTransitionActive === 'function'
            && rt.isNekoModelCatTransitionActive(direction);
    }

    function isReturnBallViewportActive() {
        const pendingRestoreBounds = typeof rt.getPendingModelViewportRestoreBounds === 'function'
            ? rt.getPendingModelViewportRestoreBounds()
            : null;
        if (pendingRestoreBounds) return true;
        return !!(
            window.nekoPetDrag
            && typeof rt.isNativeReturnBallViewportSize === 'function'
            && rt.isNativeReturnBallViewportSize(window.innerWidth, window.innerHeight)
        );
    }

    function resolveGoodbyeReturnModelType(container: any) {
        const visibleTypeMatch = container && String(container.id || '')
            .match(/^(live2d|vrm|mmd|pngtuber)-return-button-container$/);
        if (visibleTypeMatch) return visibleTypeMatch[1];

        const configuredType = String(window.lanlan_config?.model_type || 'live2d').toLowerCase();
        const live3dSubType = String(window.lanlan_config?.live3d_sub_type || '').toLowerCase();
        if (configuredType === 'live3d') {
            return live3dSubType === 'mmd' ? 'mmd' : 'vrm';
        }
        return ['live2d', 'vrm', 'mmd', 'pngtuber'].includes(configuredType)
            ? configuredType
            : 'live2d';
    }

    function waitForGoodbyeReturnTerminal(options: Record<string, any>): Promise<boolean> {
        const timeoutMs = Number.isFinite(Number(options.timeoutMs))
            ? Math.max(1000, Number(options.timeoutMs))
            : PROGRAMMATIC_GOODBYE_RETURN_TIMEOUT_MS;

        return new Promise<boolean>((resolve) => {
            let settled = false;
            let timeoutId: any = null;
            const waitForTransitionToSettle = async (direction: any) => {
                while (!settled && isModelCatTransitionActive(direction)) {
                    const transition = rt.nekoModelCatTransitionActive;
                    if (transition && transition.promise && typeof transition.promise.then === 'function') {
                        try {
                            await transition.promise;
                        } catch (_) {
                            // A rejected transition may remain registered until
                            // its owner's cleanup runs. Yield before rechecking
                            // so the loop cannot starve that cleanup or timeout.
                            await new Promise((resume) => window.setTimeout(resume, 16));
                        }
                    } else {
                        await new Promise((resume) => window.setTimeout(resume, 16));
                    }
                }
            };
            const finish = (restored: boolean) => {
                if (settled) return;
                settled = true;
                if (timeoutId !== null) window.clearTimeout(timeoutId);
                window.removeEventListener('neko:cat-return-complete', handleComplete);
                window.removeEventListener('neko:cat-return-abort', handleAbort);
                resolve(restored === true);
            };
            const handleComplete = () => {
                // The canonical handler publishes complete from inside its
                // finally-protected lifecycle. Let that stack unwind and wait
                // for the concurrently running cat-to-model smoke transition
                // before allowing a model reload to replace its container.
                Promise.resolve().then(async () => {
                    await waitForTransitionToSettle('cat-to-model');
                    const fullyRestored = !isGoodbyeRuntimeActive()
                        && !getVisibleGoodbyeReturnContainer()
                        && !isReturnBallViewportActive()
                        && !rt.nekoCatReturnInProgress
                        && !isModelCatTransitionActive('model-to-cat')
                        && !isModelCatTransitionActive('cat-to-model');
                    finish(fullyRestored);
                }).catch((error) => {
                    console.error('[App] 等待猫咪返回过渡结束失败:', error);
                    finish(false);
                });
            };
            const handleAbort = () => finish(false);

            window.addEventListener('neko:cat-return-complete', handleComplete);
            window.addEventListener('neko:cat-return-abort', handleAbort);
            timeoutId = window.setTimeout(() => {
                console.warn('[App] 程序化恢复模型超时:', options.source || 'unknown');
                finish(false);
            }, timeoutMs);

            const dispatchReturnWhenReady = async () => {
                // “请她离开”会先置 goodbye 标志，再播放 model-to-cat 动画；
                // 统一 return handler 在动画结束前会忽略事件，因此这里先加入动画。
                await waitForTransitionToSettle('model-to-cat');
                if (settled) return;

                // 用户可能已先点了“请她回来”。此时只等待同一条标准返回链的
                // terminal event，不能再派发一次并发恢复。
                if (rt.nekoCatReturnInProgress) {
                    return;
                }
                if (isModelCatTransitionActive('cat-to-model')) {
                    // A manual return may have already published its terminal
                    // event just before this helper installed listeners. Join
                    // the remaining visual transition, then adjudicate state.
                    await waitForTransitionToSettle('cat-to-model');
                    if (settled) return;
                    if (!isGoodbyeRuntimeActive()
                        && !getVisibleGoodbyeReturnContainer()
                        && !isReturnBallViewportActive()) {
                        finish(true);
                        return;
                    }
                }

                const visibleReturnContainer = getVisibleGoodbyeReturnContainer();
                if (!isGoodbyeRuntimeActive()
                    && !visibleReturnContainer
                    && !isReturnBallViewportActive()) {
                    finish(true);
                    return;
                }

                const activeType = resolveGoodbyeReturnModelType(visibleReturnContainer);
                let returnButtonRect = null;
                if (visibleReturnContainer && typeof visibleReturnContainer.getBoundingClientRect === 'function') {
                    const clientRect = visibleReturnContainer.getBoundingClientRect();
                    const transitionRect = typeof rt.toNekoVirtualTransitionRect === 'function'
                        ? (rt.toNekoVirtualTransitionRect(clientRect) || clientRect)
                        : clientRect;
                    returnButtonRect = {
                        left: transitionRect.left,
                        top: transitionRect.top,
                        width: transitionRect.width,
                        height: transitionRect.height
                    };
                }
                window.dispatchEvent(new CustomEvent(`${activeType}-return-click`, {
                    detail: {
                        source: options.source || 'programmatic-return',
                        retryViewportRestore: options.retryViewportRestore === true,
                        returnButtonRect
                    }
                }));
            };

            dispatchReturnWhenReady().catch((error) => {
                console.error('[App] 程序化恢复模型失败:', error);
                finish(false);
            });
        });
    }

    rt.returnFromGoodbye = function returnFromGoodbye(options = {}) {
        options = options && typeof options === 'object' ? options : {};
        if (programmaticGoodbyeReturnPromise) return programmaticGoodbyeReturnPromise;

        const hasReturnState = isGoodbyeRuntimeActive()
            || !!getVisibleGoodbyeReturnContainer()
            || !!rt.nekoCatReturnInProgress
            || isModelCatTransitionActive('model-to-cat')
            || isModelCatTransitionActive('cat-to-model')
            || isReturnBallViewportActive();
        if (!hasReturnState) return Promise.resolve(true);

        const returnPromise = waitForGoodbyeReturnTerminal(options);
        programmaticGoodbyeReturnPromise = returnPromise;
        const clearProgrammaticReturn = () => {
            if (programmaticGoodbyeReturnPromise === returnPromise) {
                programmaticGoodbyeReturnPromise = null;
            }
        };
        returnPromise.then(clearProgrammaticReturn, clearProgrammaticReturn);
        return returnPromise;
    };

    function initFloatingButtonListeners() {
        // 麦克风按钮（toggle模式） — Live2D / VRM 浮动按钮共用
        function isScreenSharingActive() {
            const sessionControl: any = window.nekoSessionControl;
            if (sessionControl && typeof sessionControl.isScreenSharing === 'function') {
                return sessionControl.isScreenSharing();
            }
            return false;
        }

        let screenSharingStartedByVoice = false;

        async function startScreenSharingFromVoiceButton() {
            if (isScreenSharingActive()) {
                return;
            }
            if (typeof window.startScreenSharing !== 'function') {
                console.error('startScreenSharing function not found');
                return;
            }
            await window.startScreenSharing();
            // startScreenSharing handles user cancellation internally, so a
            // resolved Promise alone does not prove capture actually started.
            screenSharingStartedByVoice = isScreenSharingActive();
        }

        async function stopScreenSharingFromVoiceButton() {
            if (!screenSharingStartedByVoice) {
                return;
            }
            if (!isScreenSharingActive()) {
                screenSharingStartedByVoice = false;
                return;
            }
            if (typeof window.stopScreenSharing !== 'function') {
                console.error('stopScreenSharing function not found');
                return;
            }
            await window.stopScreenSharing();
            screenSharingStartedByVoice = false;
        }

        // 「语音时自动共享屏幕」开关：默认关（隐私安全）——只想开麦的用户不会被静默录屏
        // （Electron 下若存过采集源，startScreenSharing 会无提示直接续采）。想要旧的
        // 「语音=顺带共享屏幕」统一体验的人可显式打开；localStorage 持久化，可被设置项同步覆盖。
        function voiceAutoScreenEnabled() {
            try { return localStorage.getItem('neko_voice_auto_screen') === '1'; }
            catch (_) { return false; }
        }
        try {
            window.nekoVoiceAutoScreen = {
                get: voiceAutoScreenEnabled,
                set: function (on: any) {
                    try { localStorage.setItem('neko_voice_auto_screen', on ? '1' : '0'); } catch (_) {}
                },
            };
        } catch (_) {}

        function waitForVoiceRecordingReady(timeoutMs: number) {
            const startedAt = Date.now();
            return new Promise((resolve) => {
                const check = () => {
                    if (rt.S.isRecording || Date.now() - startedAt >= timeoutMs) {
                        resolve(!!rt.S.isRecording);
                        return;
                    }
                    setTimeout(check, 50);
                };
                check();
            });
        }

        // The floating controls become visible before the return flow has
        // finished resetting the hidden session buttons. Preserve a mic click
        // made in that window and replay it after the return is complete.
        let catReturnInProgress = false;
        let floatingMicToggleGeneration = 0;

        window.addEventListener('neko:cat-return-commit', () => {
            catReturnInProgress = true;
        });
        window.addEventListener('neko:cat-return-complete', () => {
            catReturnInProgress = false;
        });
        window.addEventListener('neko:cat-return-abort', () => {
            catReturnInProgress = false;
        });

        function waitForCatReturnComplete(timeoutMs: number) {
            if (!catReturnInProgress) {
                return Promise.resolve(true);
            }
            return new Promise((resolve) => {
                let settled = false;
                let timeoutId: any = null;
                const finish = (completed: boolean) => {
                    if (settled) return;
                    settled = true;
                    if (timeoutId) clearTimeout(timeoutId);
                    window.removeEventListener('neko:cat-return-complete', handleComplete);
                    window.removeEventListener('neko:cat-return-abort', handleAbort);
                    resolve(completed);
                };
                const handleComplete = () => finish(true);
                const handleAbort = () => finish(false);
                window.addEventListener('neko:cat-return-complete', handleComplete);
                window.addEventListener('neko:cat-return-abort', handleAbort);
                timeoutId = setTimeout(() => finish(false), timeoutMs);
            });
        }

        function reconcileFloatingMicButtonState() {
            const active = !!(rt.S.isRecording || rt.S.voiceStartPending || window.isMicStarting);
            if (typeof window.syncFloatingMicButtonState === 'function') {
                window.syncFloatingMicButtonState(active);
            }
            return active;
        }

        window.addEventListener('live2d-mic-toggle', async (e: any) => {
            const toggleGeneration = ++floatingMicToggleGeneration;
            if (e.detail.active) {
                if (catReturnInProgress) {
                    const returnCompleted = await waitForCatReturnComplete(15000);
                    if (toggleGeneration !== floatingMicToggleGeneration) {
                        return;
                    }
                    if (!returnCompleted) {
                        reconcileFloatingMicButtonState();
                        return;
                    }
                }
                if (rt.S.isRecording) {
                    // 已在录音：仅按需联动自动共享屏幕
                    if (voiceAutoScreenEnabled()) {
                        await startScreenSharingFromVoiceButton();
                    }
                    return;
                }
                if (rt.S.voiceStartPending || window.isMicStarting) {
                    return;
                }
                const sessionControl: any = window.nekoSessionControl;
                if (sessionControl && typeof sessionControl.startVoice === 'function') {
                    // 按钮卡在 active 但未真正录音时，通过原子 prePatch+forceEnable 在
                    // 门控放行后再清状态重试，避免被 readonly/handover 拒绝时脏改状态或空等 5s。
                    const startResult = !sessionControl.isMicActive()
                        ? sessionControl.startVoice({
                            reason: 'floating-mic-toggle',
                            requestControlOnReadonly: true
                        })
                        : sessionControl.startVoice({
                            reason: 'floating-mic-stale-recovery',
                            requestControlOnReadonly: true,
                            forceEnable: true,
                            prePatch: { mic: { active: false, recording: false, disabled: false } }
                        });
                    if (startResult !== false) {
                        await waitForVoiceRecordingReady(5000);
                    }
                }
                if (toggleGeneration !== floatingMicToggleGeneration) {
                    return;
                }
                // Disabled native buttons silently reject click(). Reconcile
                // the optimistic floating state so its screen-share shortcut
                // cannot remain visible after a rejected or failed start.
                reconcileFloatingMicButtonState();
                // 仅当用户显式开启「语音时自动共享屏幕」才联动起屏；默认关 = 开麦只开麦。
                if (rt.S.isRecording && voiceAutoScreenEnabled()) {
                    await startScreenSharingFromVoiceButton();
                }
            } else {
                // 只清理由本次语音流程自动开启的共享；用户之后即使关掉了自动共享
                // 设置，也仍需释放此前由语音开启的采集。
                await stopScreenSharingFromVoiceButton();
                if (!rt.S.isRecording) {
                    return;
                }
                if (typeof window.stopMicCapture === 'function') {
                    await window.stopMicCapture();
                }
            }
        });

        // 屏幕分享按钮（toggle模式）
        window.addEventListener('live2d-screen-toggle', async (e: any) => {
            try {
                if (e.detail.active) {
                    if (typeof window.startScreenSharing === 'function') {
                        await window.startScreenSharing();
                    } else {
                        console.error('startScreenSharing function not found');
                    }
                } else {
                    if (typeof window.stopScreenSharing === 'function') {
                        await window.stopScreenSharing();
                        screenSharingStartedByVoice = false;
                    } else {
                        console.error('stopScreenSharing function not found');
                    }
                }
            } finally {
                if (typeof window.syncFloatingScreenButtonState === 'function') {
                    window.syncFloatingScreenButtonState(isScreenSharingActive());
                }
            }
        });

        // Agent工具按钮
        window.addEventListener('live2d-agent-click', () => {
            console.log('Agent工具按钮被点击，显示弹出框');
        });

        const SOCIAL_OPEN_DEDUPE_MS = 1200;
        const SOCIAL_OPEN_RELEASE_DELAY_MS = 800;
        const SOCIAL_WINDOW_NAME = 'neko-social';
        const SOCIAL_OAUTH_CALLBACK_PATHS = new Set([
            '/oauth/callback',
            '/api/card-drop/oauth/callback'
        ]);

        function getSocialOpenState() {
            if (!window.__nekoSocialOpenState || typeof window.__nekoSocialOpenState !== 'object') {
                window.__nekoSocialOpenState = {
                    inFlight: false,
                    lastStartedAt: 0,
                    releaseTimer: null,
                    generation: 0,
                    // Keep the community window singleton across click handlers;
                    // only a closed window may be opened again.
                    windowRef: null
                };
            }
            return window.__nekoSocialOpenState;
        }

        function getOpenSocialWindow() {
            const state = getSocialOpenState();
            const socialWindow = state.windowRef;
            if (!socialWindow) return null;
            try {
                if (socialWindow.closed) {
                    state.windowRef = null;
                    state.inFlight = false;
                    state.lastStartedAt = 0;
                    state.generation = (Number(state.generation) || 0) + 1;
                    if (state.releaseTimer) {
                        clearTimeout(state.releaseTimer);
                        state.releaseTimer = null;
                    }
                    return null;
                }
            } catch (_) {
                // A cross-origin WindowProxy may reject property access. Keep the
                // reference in that case; focus() below is still safe to try.
            }
            return socialWindow;
        }

        function rememberSocialWindow(socialWindow: any, generation: any = null) {
            const state = getSocialOpenState();
            if (generation !== null && Number(state.generation) !== Number(generation)) {
                return socialWindow;
            }
            if (socialWindow) {
                state.windowRef = socialWindow;
            }
            return socialWindow;
        }

        function forgetSocialWindow(socialWindow: any, generation: any = null) {
            const state = getSocialOpenState();
            if (generation !== null && Number(state.generation) !== Number(generation)) {
                return;
            }
            if (!socialWindow || state.windowRef === socialWindow) {
                state.windowRef = null;
            }
        }

        function focusOpenSocialWindow() {
            const socialWindow = getOpenSocialWindow();
            if (!socialWindow) return false;
            if (isSocialOAuthCallbackWindow(socialWindow)) {
                // Let the click flow probe the named window again and reuse it
                // for the community feed instead of trapping the user on the
                // completed OAuth callback page.
                forgetSocialWindow(socialWindow);
                return false;
            }
            try {
                if (typeof socialWindow.focus === 'function') socialWindow.focus();
            } catch (_) {
                // If the native window disappeared between the closed check and
                // focus(), clear the stale reference so the next click can reopen it.
                forgetSocialWindow(socialWindow);
                return false;
            }
            return true;
        }

        // NEKO-PC 主进程把新签的 native_delegate 写进已开社区窗口当前页的哈希并聚焦它。
        // 返回 null 表示宿主没有这个桥（浏览器或旧版 NEKO-PC），调用方走原有流程；
        // 否则返回 { handled }，handled=false 表示主进程那边没有社区窗口。
        // 主进程只有找到社区窗口时才会去签凭证（先聚焦再签），所以迟迟不返回说明窗口在、
        // 只是签发慢：超时按已处理算，凭证签好后主进程照样写进窗口。没有上限的话，
        // 宿主卡住会让 social-open 锁永远不释放，按钮从此点不动。
        const DESKTOP_COMMUNITY_HANDOFF_TIMEOUT_MS = 8000;
        async function requestDesktopCommunityHandoff() {
            const bridge = window.nekoSocial;
            if (!bridge || typeof bridge.refreshCommunityHandoff !== 'function') {
                return null;
            }
            let timeoutId;
            try {
                const result = await Promise.race([
                    bridge.refreshCommunityHandoff(),
                    new Promise(resolve => {
                        timeoutId = setTimeout(
                            () => resolve({ handled: true, timedOut: true }),
                            DESKTOP_COMMUNITY_HANDOFF_TIMEOUT_MS
                        );
                    })
                ]);
                if (result && result.timedOut) {
                    console.warn('[social] desktop community handoff is still pending; not waiting for it');
                }
                return { handled: !!(result && result.handled) };
            } catch (error) {
                console.warn('[social] desktop community handoff failed (non-fatal):', error);
                return { handled: false };
            } finally {
                clearTimeout(timeoutId);
            }
        }

        function isSocialOpenRequestCurrent(generation: any) {
            return generation === null
                || generation === undefined
                || Number(getSocialOpenState().generation) === Number(generation);
        }

        function isSocialOAuthCallbackWindow(socialWindow: any) {
            if (!socialWindow) return false;
            try {
                const href = String(socialWindow.location && socialWindow.location.href || '');
                const callbackUrl = new URL(href, window.location.href);
                return callbackUrl.origin === window.location.origin
                    && SOCIAL_OAUTH_CALLBACK_PATHS.has(
                        callbackUrl.pathname.replace(/\/+$/, '') || '/'
                    );
            } catch (_) {
                return false;
            }
        }

        function probeNamedSocialWindow() {
            let socialWindow = null;
            try {
                // An empty URL returns an existing named window without navigating
                // it. If the name is not present, it creates the blank popup that
                // the browser flow can reuse for the current user gesture.
                socialWindow = window.open('', SOCIAL_WINDOW_NAME);
            } catch (_) {
                return null;
            }
            if (!socialWindow) return null;
            try {
                const href = String(socialWindow.location && socialWindow.location.href || '');
                return {
                    socialWindow,
                    // The OAuth callback is a completed one-shot page, not the
                    // community surface. Reuse that named window for the next
                    // feed navigation instead of focusing a dead-end callback.
                    existing: href !== '' && href !== 'about:blank'
                        && !isSocialOAuthCallbackWindow(socialWindow)
                };
            } catch (_) {
                // A cross-origin community page cannot expose location to the
                // opener; that is the existing-window case we need to recover.
                return { socialWindow, existing: true };
            }
        }

        function shouldIgnoreSocialOpenRequest() {
            const now = Date.now();
            const state = getSocialOpenState();
            if (state.inFlight || (now - (state.lastStartedAt || 0)) < SOCIAL_OPEN_DEDUPE_MS) {
                console.debug('[social] duplicate open request ignored');
                return true;
            }
            if (state.releaseTimer) {
                clearTimeout(state.releaseTimer);
                state.releaseTimer = null;
            }
            state.inFlight = true;
            state.lastStartedAt = now;
            state.generation = (Number(state.generation) || 0) + 1;
            return false;
        }

        function releaseSocialOpenRequest(generation: any = null) {
            const state = getSocialOpenState();
            if (generation !== null && Number(state.generation) !== Number(generation)) {
                return;
            }
            if (state.releaseTimer) {
                clearTimeout(state.releaseTimer);
            }
            const releaseGeneration = generation === null ? null : Number(generation);
            state.releaseTimer = setTimeout(() => {
                const latestState = getSocialOpenState();
                if (releaseGeneration !== null
                    && Number(latestState.generation) !== releaseGeneration) {
                    return;
                }
                latestState.inFlight = false;
                latestState.releaseTimer = null;
            }, SOCIAL_OPEN_RELEASE_DELAY_MS);
        }

        function isResolvedDarkTheme() {
            return window.nekoTheme && typeof window.nekoTheme.isDark === 'function'
                ? window.nekoTheme.isDark()
                : document.documentElement.getAttribute('data-theme') === 'dark';
        }

        function getSocialThemeBridgeState() {
            if (!window.__nekoSocialThemeBridgeState || typeof window.__nekoSocialThemeBridgeState !== 'object') {
                window.__nekoSocialThemeBridgeState = { targets: [] };
            }
            if (!Array.isArray(window.__nekoSocialThemeBridgeState.targets)) {
                window.__nekoSocialThemeBridgeState.targets = [];
            }
            return window.__nekoSocialThemeBridgeState;
        }

        function registerSocialThemeTarget(targetWindow: any, targetUrl: any) {
            if (!targetWindow) return null;
            try {
                const parsed = new URL(String(targetUrl), window.location.href);
                if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
                const state = getSocialThemeBridgeState();
                const existing = state.targets.find((target: any) => target.targetWindow === targetWindow);
                if (existing) {
                    existing.targetOrigin = parsed.origin;
                    return existing;
                } else {
                    const target = { targetWindow, targetOrigin: parsed.origin };
                    state.targets = [target];
                    return target;
                }
            } catch (_) {
                return null;
            }
        }

        // 社区页跨源，找回的窗口读不到 location；首开时记下社区源，渲染进程刷新后
        // 找回窗口时据此重新登记主题目标。
        const SOCIAL_COMMUNITY_ORIGIN_KEY = 'neko_social_community_origin';

        function rememberSocialCommunityOrigin(targetUrl: any) {
            try {
                const parsed = new URL(String(targetUrl), window.location.href);
                if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return;
                getSocialThemeBridgeState().communityOrigin = parsed.origin;
                try { sessionStorage.setItem(SOCIAL_COMMUNITY_ORIGIN_KEY, parsed.origin); } catch (_) { /* ignore */ }
            } catch (_) { /* ignore */ }
        }

        function recallSocialCommunityOrigin() {
            const state = getSocialThemeBridgeState();
            if (state.communityOrigin) return state.communityOrigin;
            try {
                const stored = sessionStorage.getItem(SOCIAL_COMMUNITY_ORIGIN_KEY);
                if (stored) {
                    state.communityOrigin = stored;
                    return stored;
                }
            } catch (_) { /* ignore */ }
            return '';
        }

        // 找回已开的社区窗口后（浏览器 probe、Electron 主进程交接）重新登记主题目标并补发
        // 当前主题，否则渲染进程刷新后 targets 为空，之后的主题切换到不了社区窗口。
        function resyncRecoveredSocialTheme(socialWindow: any) {
            const origin = recallSocialCommunityOrigin();
            if (!socialWindow || !origin) return null;
            const target = registerSocialThemeTarget(socialWindow, origin);
            queueSocialThemeSync(target);
            return target;
        }

        function postSocialTheme(target: any, darkMode: boolean) {
            target.targetWindow.postMessage({
                source: 'neko-desktop',
                type: 'theme-change',
                theme: darkMode ? 'dark' : 'light'
            }, target.targetOrigin);
        }

        function publishSocialTheme(darkMode: boolean) {
            const state = getSocialThemeBridgeState();
            state.targets = state.targets.filter((target: any) => {
                try {
                    postSocialTheme(target, darkMode);
                    return true;
                } catch (_) {
                    return false;
                }
            });
        }

        function queueSocialThemeSync(target: any) {
            if (!target) return;
            [0, 100, 300, 1000].forEach((delayMs) => {
                setTimeout(() => {
                    try {
                        postSocialTheme(target, isResolvedDarkTheme());
                    } catch (_) { /* target may still be navigating or already closed */ }
                }, delayMs);
            });
        }

        if (!window.__nekoSocialThemeBridgeInstalled) {
            window.__nekoSocialThemeBridgeInstalled = true;
            window.addEventListener('neko-theme-changed', (event: any) => {
                const requestedTheme = event.detail && event.detail.darkMode;
                publishSocialTheme(
                    typeof requestedTheme === 'boolean' ? requestedTheme : isResolvedDarkTheme()
                );
            });
            window.addEventListener('message', (event) => {
                const state = getSocialThemeBridgeState();
                const target = state.targets.find((candidate: any) => (
                    event.source === candidate.targetWindow && event.origin === candidate.targetOrigin
                ));
                if (!target) return;
                const data = event.data;
                if (!data || data.source !== 'neko-community' || data.type !== 'theme-ready') return;
                try {
                    postSocialTheme(target, isResolvedDarkTheme());
                } catch (_) { /* requesting community window may have closed */ }
            });
        }

        // 喵宇宙（社交平台）按钮：占用原 screen 槽位。
        // 从 /api/system/social/config 拿云端 base URL，从 /api/system/client-id 拿 device 身份。
        // Electron：window.open → setWindowOpenHandler 识别 social feed，以带 OS chrome 的内置
        // framed 子窗口打开（见 NEKO-PC pet-window-lifecycle）。浏览器：预开 about:blank 保手势。
        // 桌面端这里不发起 OAuth：账号在托盘设置里登录，或直接在社区页登录后由桌面静默认领；
        // 仅浏览器环境未登录时在预开的弹窗里走 OAuth。
        window.addEventListener('live2d-social-click', async () => {
            // 桌面端与浏览器都优先复用贴着社交按钮出现的页面内浮层。
            // 面板里的“打开完整社区”设置一次性旁路标记，再复用下方 OAuth 流程。
            if (window.__nekoOpenFullCommunityOnce) {
                window.__nekoOpenFullCommunityOnce = false;
            } else if (window.nekoSocialHub && typeof window.nekoSocialHub.handlePrimaryClick === 'function') {
                // 与设置菜单一致，优先复用页面内、贴着按钮出现的浮层。
                if (window.nekoSocialHub.handlePrimaryClick() !== false) return;
            } else if (window.electronShell && typeof window.electronShell.openSocialHub === 'function') {
                // 兼容尚未加载页面内浮层的旧页面；正常桌面入口不会走到这里。
                const socialButton = Array.from(document.querySelectorAll('[id$="-btn-social"]')).find((button) => {
                    const rect = button.getBoundingClientRect();
                    const style = window.getComputedStyle(button);
                    return rect.width > 0 && rect.height > 0
                        && style.display !== 'none' && style.visibility !== 'hidden';
                });
                const rect = socialButton ? socialButton.getBoundingClientRect() : null;
                const result = await window.electronShell.openSocialHub({
                    anchorRect: rect ? {
                        left: rect.left,
                        top: rect.top,
                        right: rect.right,
                        bottom: rect.bottom,
                        width: rect.width,
                        height: rect.height,
                    } : null,
                });
                if (!result || result.handled !== false) return;
            }
            if (window.nekoSocialUnlock && window.nekoSocialUnlock.isLocked()) {
                return;
            }
            const isElectronHost = !!(window.electronShell && typeof window.electronShell.openExternal === 'function');
            const requestDesktopHandoff = () => (typeof requestDesktopCommunityHandoff === 'function'
                ? requestDesktopCommunityHandoff()
                : Promise.resolve(null));
            if (isElectronHost) {
                // 社区窗口已开时不能只聚焦：铸造页等页面需要一张新的 native_delegate，
                // 由主进程写进窗口当前页的哈希（#3450）。渲染进程刷新后 windowRef 丢失
                // 也能靠主进程找回已开窗口。桥缺失（旧版 NEKO-PC）时退回仅聚焦。
                if (shouldIgnoreSocialOpenRequest()) {
                    return;
                }
                const handoffGeneration = typeof getSocialOpenState === 'function'
                    ? (Number(getSocialOpenState().generation) || 0)
                    : null;
                const desktopHandoff = await requestDesktopHandoff();
                if (desktopHandoff && desktopHandoff.handled) {
                    // 渲染进程没刷新过时手里还有窗口引用：补登主题目标并同步当前主题。
                    if (typeof resyncRecoveredSocialTheme === 'function' && typeof getOpenSocialWindow === 'function') {
                        resyncRecoveredSocialTheme(getOpenSocialWindow());
                    }
                    if (typeof releaseSocialOpenRequest === 'function') releaseSocialOpenRequest(handoffGeneration);
                    return;
                }
                if (!desktopHandoff && typeof focusOpenSocialWindow === 'function' && focusOpenSocialWindow()) {
                    if (typeof releaseSocialOpenRequest === 'function') releaseSocialOpenRequest(handoffGeneration);
                    return;
                }
                // 没有社区窗口：沿用本次已占用的 social-open 锁继续首开流程。
                // focusOpenSocialWindow 发现 windowRef 已关闭时会顺手清掉锁；这里重新占锁，
                // 否则下一次点击会并行跑第二条首开流程。
                if (typeof getSocialOpenState === 'function' && !getSocialOpenState().inFlight
                    && shouldIgnoreSocialOpenRequest()) {
                    return;
                }
            } else {
                if (typeof focusOpenSocialWindow === 'function' && focusOpenSocialWindow()) {
                    return;
                }
                if (shouldIgnoreSocialOpenRequest()) {
                    return;
                }
            }
            const socialOpenGeneration = typeof getSocialOpenState === 'function'
                ? (Number(getSocialOpenState().generation) || 0)
                : null;
            const releaseSocialOpenRequestForFlow = () => {
                if (typeof releaseSocialOpenRequest === 'function') {
                    releaseSocialOpenRequest(socialOpenGeneration);
                }
            };
            const isElectron = !!(window.electronShell && typeof window.electronShell.openExternal === 'function');
            let pendingSocialWindow = null;
            if (!isElectron && typeof probeNamedSocialWindow === 'function') {
                const probe = probeNamedSocialWindow();
                if (probe && probe.existing) {
                    rememberSocialWindow(probe.socialWindow, socialOpenGeneration);
                    if (typeof resyncRecoveredSocialTheme === 'function') {
                        resyncRecoveredSocialTheme(probe.socialWindow);
                    }
                    try { probe.socialWindow.focus && probe.socialWindow.focus(); } catch (_) { /* ignore */ }
                    const releaseExistingSocialWindowRequest = releaseSocialOpenRequestForFlow;
                    releaseExistingSocialWindowRequest();
                    return;
                }
                if (probe && probe.socialWindow) {
                    pendingSocialWindow = probe.socialWindow;
                    rememberSocialWindow(pendingSocialWindow, socialOpenGeneration);
                }
            }
            let socialOpenRequestReleased = false;
            let popupRef: any = null;
            const closePopup = () => {
                if (!popupRef) {
                    return;
                }
                try {
                    if (!popupRef.closed) {
                        popupRef.close();
                    }
                } catch (_) { /* ignore */ }
                if (typeof forgetSocialWindow === 'function') {
                    forgetSocialWindow(popupRef, socialOpenGeneration);
                }
                popupRef = null;
            };
            let remoteRelayChannel: any = null;
            const navigateBrowserPopup = (targetUrl: any, options: Record<string, any> = {}) => {
                if (remoteRelayChannel && remoteRelayChannel.completed
                    && (!popupRef || popupRef.closed)) {
                    const target = new URL(String(targetUrl), window.location.href);
                    if (target.searchParams.get('neko_source_origin') === window.location.origin) {
                        attachResolvedTheme(target);
                    }
                    remoteRelayChannel.channel.postMessage({ type: 'navigate',
                        state: remoteRelayChannel.state, url: target.toString() });
                    remoteRelayChannel.channel.close();
                    remoteRelayChannel = null;
                    return true;
                }
                if (typeof isSocialOpenRequestCurrent === 'function'
                    && !isSocialOpenRequestCurrent(socialOpenGeneration)) {
                    return true;
                }
                if (!popupRef) {
                    return false;
                }
                const currentPopup = popupRef;
                let navigationTarget = targetUrl;
                let themeTarget = null;
                try {
                    const parsedTarget = new URL(String(targetUrl), window.location.href);
                    if (parsedTarget.searchParams.get('neko_source_origin') === window.location.origin) {
                        attachResolvedTheme(parsedTarget);
                        navigationTarget = parsedTarget.toString();
                        themeTarget = registerSocialThemeTarget(currentPopup, parsedTarget);
                        if (themeTarget) rememberSocialCommunityOrigin(parsedTarget);
                    }
                } catch (_) { /* non-community navigation */ }
                // The external page receives theme-only messages but never a reference
                // that could navigate or otherwise control the local N.E.K.O page.
                try { currentPopup.opener = null; } catch (_) { /* ignore */ }
                let navigated = true;
                try {
                    currentPopup.location.replace(navigationTarget);
                } catch (_) {
                    // Once OAuth has moved the popup cross-origin, Location methods may
                    // be inaccessible even though assigning a new URL is still allowed.
                    try {
                        currentPopup.location = navigationTarget;
                    } catch (_) {
                        navigated = false;
                    }
                }
                try { currentPopup.focus && currentPopup.focus(); } catch (_) { /* ignore */ }
                if (navigated) queueSocialThemeSync(themeTarget);
                if (navigated && !options.keepReference) {
                    popupRef = null;
                }
                return navigated;
            };
            const oauthCompletedStates = new Set();
            const oauthPendingRelays = new Set();
            const waitForOAuthCompletion = async (timeoutMs: number, state: string) => {
                const deadline = Date.now() + timeoutMs;
                let pollDelayMs = 1000;
                while (Date.now() < deadline) {
                    if (oauthCompletedStates.has(state)) return true;
                    if (remoteRelayChannel && remoteRelayChannel.failed) return false;
                    if (!popupRef && !oauthPendingRelays.has(state) && !remoteRelayChannel) {
                        return false;
                    }
                    try {
                        if (popupRef && popupRef.closed) {
                            if (typeof forgetSocialWindow === 'function') {
                                forgetSocialWindow(popupRef, socialOpenGeneration);
                            }
                            popupRef = null;
                            if (!oauthPendingRelays.has(state) && !remoteRelayChannel) return false;
                        }
                    } catch (_) { /* ignore */ }
                    const remainingMs = deadline - Date.now();
                    if (remainingMs <= 0) {
                        return false;
                    }
                    await new Promise((resolve) => setTimeout(
                        resolve,
                        Math.min(pollDelayMs, remainingMs)
                    ));
                    pollDelayMs = Math.min(Math.ceil(pollDelayMs * 1.5), 5000);
                    try {
                        const statusRes = await fetch(`/api/card-drop/oauth/completion?state=${encodeURIComponent(state)}`, { cache: 'no-store' });
                        if (statusRes.ok) {
                            const statusJson = await statusRes.json();
                            if (statusJson && statusJson.logged_in) {
                                if (remoteRelayChannel && remoteRelayChannel.state === state) {
                                    remoteRelayChannel.completed = true;
                                }
                                return true;
                            }
                        }
                    } catch (_) { /* retry until the OAuth window closes or expires */ }
                }
                return false;
            };
            const openElectronSocialWindow = (targetUrl: any) => {
                if (typeof isSocialOpenRequestCurrent === 'function'
                    && !isSocialOpenRequestCurrent(socialOpenGeneration)) {
                    return true;
                }
                // frameName=neko-social：NEKO-PC setWindowOpenHandler 靠名字识别社区窗，
                // 强制 frame/thickFrame + 原生最小/最大/关（尤其 Windows 右上角）。
                // features 为兜底提示；最终以主进程 overrideBrowserWindowOptions 为准。
                const resolvedTargetUrl = attachResolvedTheme(
                    new URL(String(targetUrl), window.location.href)
                );
                const socialWin = window.open(
                    resolvedTargetUrl.toString(),
                    'neko-social',
                    'popup=yes,width=1200,height=800,resizable=yes'
                );
                if (!socialWin) {
                    return false;
                }
                if (typeof rememberSocialWindow === 'function') {
                    rememberSocialWindow(socialWin, socialOpenGeneration);
                }
                if (registerSocialThemeTarget(socialWin, resolvedTargetUrl)) {
                    rememberSocialCommunityOrigin(resolvedTargetUrl);
                }
                try { socialWin.focus && socialWin.focus(); } catch (_) { /* ignore */ }
                return true;
            };
            const attachResolvedTheme = (targetUrl: URL) => {
                targetUrl.searchParams.set('neko_theme', isResolvedDarkTheme() ? 'dark' : 'light');
                if (window.location.protocol === 'http:' || window.location.protocol === 'https:') {
                    targetUrl.searchParams.set('neko_source_origin', window.location.origin);
                }
                return targetUrl;
            };
            const fetchNativeSyncTicket = async () => {
                const controller = new AbortController();
                // Both proof endpoints may validate for 60s and refresh for
                // another 30s. Keep the request alive past the initial window
                // navigation budget so the completed handoff can still arrive.
                const timeoutId = setTimeout(() => controller.abort(), 120000);
                try {
                    const response = await fetch('/api/card-drop/sync-ticket', {
                        cache: 'no-store',
                        signal: controller.signal,
                    });
                    if (!response.ok) {
                        console.warn(`[social] native session sync ticket fetch failed: HTTP ${response.status}`);
                        return '';
                    }
                    const payload = await response.json();
                    return payload && payload.sync_ticket ? String(payload.sync_ticket) : '';
                } catch (error) {
                    console.warn('[social] native session sync ticket fetch failed (non-fatal):', error);
                    return '';
                } finally {
                    clearTimeout(timeoutId);
                }
            };
            const fetchNativeDelegate = async () => {
                const controller = new AbortController();
                const timeoutId = setTimeout(() => controller.abort(), 120000);
                try {
                    const response = await fetch('/api/card-drop/native-delegate', {
                        cache: 'no-store',
                        signal: controller.signal,
                    });
                    if (!response.ok) {
                        // 后端只在确实没有桌面会话时回 409；凭据并发轮换、云端暂不可验证都回 503。
                        if (response.status === 409) {
                            return { nativeDelegate: '', loginState: 'logged-out' };
                        }
                        console.warn(`[social] native delegate fetch failed (non-fatal): HTTP ${response.status}`);
                        return { nativeDelegate: '', loginState: 'unknown' };
                    }
                    const payload = await response.json();
                    const nativeDelegate = payload && payload.native_delegate
                        ? String(payload.native_delegate)
                        : '';
                    return {
                        nativeDelegate,
                        loginState: nativeDelegate ? 'logged-in' : 'unknown'
                    };
                } catch (error) {
                    console.warn('[social] native delegate fetch failed (non-fatal):', error);
                    return { nativeDelegate: '', loginState: 'unknown' };
                } finally {
                    clearTimeout(timeoutId);
                }
            };
            const fetchSocialClientId = async () => {
                try {
                    const response = await fetch('/api/system/client-id');
                    if (!response.ok) {
                        return '';
                    }
                    const payload = await response.json();
                    return payload && payload.client_id ? String(payload.client_id) : '';
                } catch (error) {
                    console.warn('[social] client_id fetch failed (non-fatal):', error);
                    return '';
                }
            };
            const waitForInitialNativeProof = async (proofPromise: any, fallback: any = '') => {
                let timeoutId: any;
                try {
                    return await Promise.race([
                        proofPromise,
                        new Promise(resolve => { timeoutId = setTimeout(() => resolve(fallback), 4000); })
                    ]);
                } finally {
                    clearTimeout(timeoutId);
                }
            };
            const applyNativeSyncTicket = (targetUrl: URL, syncTicket: string) => {
                targetUrl.hash = '';
                const hashParams = new URLSearchParams();
                if (syncTicket) {
                    hashParams.set('native_sync', syncTicket);
                }
                const hash = hashParams.toString();
                if (hash) targetUrl.hash = hash;
                return targetUrl;
            };
            const attachNativeSyncTicket = async (targetUrl: URL) => applyNativeSyncTicket(
                targetUrl,
                await fetchNativeSyncTicket()
            );
            const delegateTransportAllowed = (targetUrl: URL) => {
                // 明文 HTTP 只允许回环地址，与后端 proof_transport_allowed 同一规则。
                if (targetUrl.protocol === 'https:') return true;
                const host = targetUrl.hostname.toLowerCase();
                return targetUrl.protocol === 'http:'
                    && (host === 'localhost' || host === '127.0.0.1' || host === '[::1]');
            };
            const attachNativeDelegate = (targetUrl: URL, nativeDelegate: string) => {
                const hashParams = new URLSearchParams(targetUrl.hash.replace(/^#/, ''));
                // Scoped credits/facts proof — never the platform OAuth bearer.
                if (nativeDelegate && delegateTransportAllowed(targetUrl)) {
                    hashParams.set('native_delegate', nativeDelegate);
                }
                const hash = hashParams.toString();
                targetUrl.hash = hash;
                return targetUrl;
            };
            const completeInitialCommunityHandoff = async (targetUrl: any, initialNativeDelegate = '', pendingProofs: Record<string, any> = {}) => {
                // Electron 首个 window.open 已带上 delegate：只差晚到的同步票据时才补送。
                // delegate 只是授信证明，社区页登录靠 native_sync，票据不能丢（#3451 review）。
                // initialUrlDelegate 是首个 URL 实际带上的 delegate 本身：它可能在 4 秒就绪期之后
                // 才落定，此时 initialNativeDelegate 仍是超时占位的空串，回退时必须用它。
                if (isElectron && pendingProofs.initialUrlDelegate) {
                    // 票据和 delegate 都已在首个 URL 里，无需补送。
                    if (!pendingProofs.syncTicket) return;
                    let lateTicket = await pendingProofs.syncTicket;
                    // 主进程会签一对新的票据和 delegate 写进窗口当前页，首次签发为空也不影响。
                    const desktopHandoff = await requestDesktopHandoff();
                    if (desktopHandoff && desktopHandoff.handled) return;
                    if (desktopHandoff) {
                        console.warn('[social] desktop community handoff found no community window');
                    }
                    // 旧版 NEKO-PC 没有桥、或桥没送达（没找到窗口/调用失败）：退回原行为。
                    // 首次签发为空（瞬时错误）时照旧重签一次，再把票据随同一 delegate 再 window.open 一次。
                    if (!lateTicket) lateTicket = await fetchNativeSyncTicket();
                    if (!lateTicket) return;
                    const ticketTargetUrl = applyNativeSyncTicket(new URL(targetUrl, window.location.href), lateTicket);
                    attachNativeDelegate(ticketTargetUrl, pendingProofs.initialUrlDelegate);
                    if (!openElectronSocialWindow(ticketTargetUrl.toString())) {
                        console.warn('[social] failed to deliver late sync ticket to Electron community window');
                    }
                    return;
                }
                // 已登录快速路径直接复用并行取得的 delegate。仅在状态接口失败、
                // 但 auth-status 兜底确认已登录时重试一次，避免重复解析 OAuth 会话。
                let nativeDelegate = initialNativeDelegate;
                if (!nativeDelegate && pendingProofs.nativeHandoff) {
                    nativeDelegate = (await pendingProofs.nativeHandoff).nativeDelegate;
                }
                // 已明确判定未登录时重试也只会再拿一次 409，白白多一次本地往返并延长 social-open 锁。
                if (!nativeDelegate && !pendingProofs.loggedOut) {
                    const retryHandoff = await fetchNativeDelegate();
                    nativeDelegate = retryHandoff.nativeDelegate;
                }
                if (nativeDelegate) {
                    // A ticket omitted from the first navigation is still
                    // unused. Reuse its late result; only mint again when the
                    // first ticket was already sent or issuance actually failed.
                    const unusedTicket = pendingProofs.syncTicket ? await pendingProofs.syncTicket : '';
                    const delegateTargetUrl = unusedTicket
                        ? applyNativeSyncTicket(new URL(targetUrl, window.location.href), unusedTicket)
                        : await attachNativeSyncTicket(new URL(targetUrl, window.location.href));
                    attachNativeDelegate(delegateTargetUrl, nativeDelegate);
                    if (isElectron) {
                        // 对已开的 neko-social 再 window.open 落不到内置窗口上（#3450）：
                        // 交给主进程写进社区窗口当前页的哈希。旧版 NEKO-PC 没有桥、或桥没送达
                        // （没找到窗口/调用失败）时保留原行为，随初始 URL 交付。
                        const desktopHandoff = await requestDesktopHandoff();
                        if (!desktopHandoff || !desktopHandoff.handled) {
                            if (desktopHandoff) {
                                console.warn('[social] desktop community handoff found no community window');
                            }
                            if (!openElectronSocialWindow(delegateTargetUrl.toString())) {
                                console.warn('[social] failed to refresh Electron community window with native delegate');
                            }
                        }
                    } else if (popupRef) {
                        navigateBrowserPopup(delegateTargetUrl.toString());
                    }
                } else if (!isElectron) {
                    // The browser popup stays blank until auth readiness is
                    // known, so even guest handoff must now navigate it.
                    if (popupRef) navigateBrowserPopup(targetUrl);
                }
            };
            try {
                if (!isElectron) {
                    // 浏览器通常只为一次用户手势放行一个弹窗。先保留唯一的
                    // WindowProxy，完成登录态判断后再决定导航到社区或 OAuth。
                    // Chromium 在 windowFeatures 里指定 noopener 时可能直接返回 null。
                    if (pendingSocialWindow) {
                        popupRef = pendingSocialWindow;
                        pendingSocialWindow = null;
                    } else {
                        popupRef = window.open('about:blank', '_blank');
                    }
                    if (!popupRef) {
                        if (typeof window.showStatusToast === 'function') {
                            window.showStatusToast(
                                (window.t && (window.t as any)('app.socialOpenFailed', { error: 'popup blocked' }))
                                    || '社交窗口打开失败：请允许弹窗',
                                4000
                            );
                        }
                        return;
                    }
                    if (typeof rememberSocialWindow === 'function') {
                        rememberSocialWindow(popupRef, socialOpenGeneration);
                    }
                    try {
                        const popupRoot = popupRef.document.documentElement;
                        const popupDark = isResolvedDarkTheme();
                        popupRoot.style.colorScheme = popupDark ? 'dark' : 'light';
                        popupRoot.style.backgroundColor = popupDark ? '#070c13' : '#edf8ff';
                    } catch (_) { /* about:blank may already be leaving this origin */ }
                }
                const cfgRes = await fetch('/api/system/social/config');
                if (!cfgRes.ok) {
                    if (typeof window.showStatusToast === 'function') {
                        window.showStatusToast(
                            (window.t && window.t('app.socialUnavailable')) || '社交服务不可用 (config fetch failed)',
                            3000
                        );
                    }
                    closePopup();
                    return;
                }
                const cfg = await cfgRes.json();
                if (cfg && cfg.enabled === false) {
                    if (typeof window.showStatusToast === 'function') {
                        window.showStatusToast(
                            (window.t && window.t('app.socialDisabled')) || '社交服务已禁用',
                            3000
                        );
                    }
                    closePopup();
                    return;
                }
                let url = (cfg && cfg.social_base_url) ? cfg.social_base_url.replace(/\/+$/, '') + '/feed' : null;
                if (!url) {
                    console.warn('[social] no social_base_url from /api/system/social/config');
                    closePopup();
                    return;
                }
                const targetUrl = new URL(url, window.location.href);
                if (targetUrl.protocol !== 'http:' && targetUrl.protocol !== 'https:') {
                    throw new Error('unsupported social URL protocol');
                }
                // 把本体已经解析后的明暗状态交给社区首帧，避免暗色模式打开时短暂闪白。
                // 只传 dark/light，不改变社区独立保存的主题偏好。
                attachResolvedTheme(targetUrl);
                // 配置确认后即可并行准备三项互不依赖的本地数据。delegate 内部会
                // 完成 OAuth 会话校验，因此成功/未登录结果可直接作为登录态依据。
                const initialSyncTicketPromise = fetchNativeSyncTicket();
                const initialClientIdPromise = fetchSocialClientId();
                const initialNativeHandoffPromise = fetchNativeDelegate();
                const initialNativeHandoffReadiness = waitForInitialNativeProof(
                    initialNativeHandoffPromise,
                    { nativeDelegate: '', loginState: 'unknown' }
                );
                // Electron：delegate 若在票据之前已就绪，就直接放进首个 window.open（#3450），
                // 免去一次补跳；没就绪也不额外等待，迟到的由主进程写进已开窗口。
                let settledInitialHandoff: any = null;
                initialNativeHandoffPromise.then(handoff => { settledInitialHandoff = handoff; }, () => {});
                const [initialSyncTicket, clientId] = await Promise.all([
                    waitForInitialNativeProof(initialSyncTicketPromise),
                    initialClientIdPromise
                ]);
                // 只有从本体按钮打开的页面才能拿到一次性同步票据。票据放 fragment，
                // 不进入社区服务器 access log / Referer；社区页读取后会立即从地址栏移除。
                applyNativeSyncTicket(targetUrl, initialSyncTicket);
                const initialUrlDelegate = (isElectron && settledInitialHandoff
                    && settledInitialHandoff.nativeDelegate) || '';
                if (initialUrlDelegate) {
                    attachNativeDelegate(targetUrl, initialUrlDelegate);
                }
                // 顺手把 client_id 拼进 URL（仅关联游客身份，不构成登录态同步授权）。
                if (clientId) {
                    targetUrl.searchParams.set('cid', clientId);
                }
                url = targetUrl.toString();
                // 先打开猫娘社区。桌面端的登录在设置页完成，这里不再另开浏览器。
                if (isElectron) {
                    // 目标 URL 直接交给 setWindowOpenHandler，才能命中 isSocialFeedUrl → framed 内置窗。
                    // 复用 'neko-social' 名：已开则聚焦/导航同一窗口，避免叠多个社区窗。
                    if (!openElectronSocialWindow(url)) {
                        throw new Error('popup blocked');
                    }
                }
                // Keep the reserved browser popup same-origin with its opener
                // until we know whether the fixed OAuth relay is needed.
                const initialNativeHandoff = await initialNativeHandoffReadiness;
                let communityLoggedIn = initialNativeHandoff.loginState === 'logged-in';
                // 只有明确判定为未登录才提示去设置页登录；delegate 超时且 auth-status
                // 兜底也失败时状态未知，已登录用户不能被误提示。
                let communityLoggedOut = initialNativeHandoff.loginState === 'logged-out';
                if (initialNativeHandoff.loginState === 'unknown') {
                    try {
                        const statusRes = await fetch('/api/card-drop/auth-status', { cache: 'no-store' });
                        if (statusRes.ok) {
                            const statusJson = await statusRes.json();
                            communityLoggedIn = !!(statusJson && statusJson.logged_in);
                            // 云端暂时校验不了（离线、超时、5xx）时本地会话仍在，
                            // 后端以 session_saved 标出；这种情况不是登出，不能提示去登录。
                            communityLoggedOut = !communityLoggedIn
                                && !(statusJson && statusJson.session_saved);
                        }
                    } catch (statusErr) {
                        console.warn('[social] auth-status fetch failed (non-fatal):', statusErr);
                    }
                }
                if (!communityLoggedIn && !isElectron) {
                    let browserOAuthStarted = false;
                    let browserOAuthState = '';
                    let browserOAuthTimeoutMs = 10 * 60 * 1000;
                    try {
                        const oauthRes = await fetch('/api/card-drop/oauth/start', {
                            method: 'POST',
                            cache: 'no-store',
                        });
                        if (oauthRes.ok) {
                            const oauthJson = await oauthRes.json();
                            browserOAuthState = String(oauthJson.state || '');
                            const authUrl = oauthJson && oauthJson.auth_url
                                ? String(oauthJson.auth_url)
                                : '';
                            if (authUrl) {
                                const expiresInSec = Number(oauthJson && oauthJson.expires_in);
                                if (Number.isFinite(expiresInSec) && expiresInSec > 0) {
                                    browserOAuthTimeoutMs = Math.min(
                                        browserOAuthTimeoutMs,
                                        expiresInSec * 1000
                                    );
                                }
                                if (oauthJson.relay_origin) {
                                    const relayState = browserOAuthState;
                                    const channel = new BroadcastChannel('neko-oauth:' + relayState);
                                    remoteRelayChannel = { channel, state: relayState, completed: false };
                                    const cleanupTimer = setTimeout(() => channel.close(), browserOAuthTimeoutMs);
                                    channel.onmessage = async (event) => {
                                        const data = event.data;
                                        if (!data || data.state !== relayState) return;
                                        if (data.type === 'redeeming') oauthPendingRelays.add(relayState);
                                        if (data.type !== 'complete') return;
                                        // Channel messages are hints. Only the owner/session-bound
                                        // backend completion endpoint can confirm a successful login.
                                        try {
                                            const response = await fetch(`/api/card-drop/oauth/completion?state=${encodeURIComponent(relayState)}`, { cache: 'no-store' });
                                            if (response.ok && (await response.json()).logged_in) {
                                                oauthCompletedStates.add(relayState);
                                                if (remoteRelayChannel) remoteRelayChannel.completed = true;
                                                clearTimeout(cleanupTimer);
                                            } else if (data.ok === false && remoteRelayChannel) {
                                                remoteRelayChannel.failed = true;
                                                clearTimeout(cleanupTimer);
                                                channel.close();
                                            }
                                        } catch (_) { /* polling observes the same saved completion */ }
                                        finally { oauthPendingRelays.delete(relayState); }
                                    };
                                }
                                if (!navigateBrowserPopup(authUrl, { keepReference: true })) {
                                    closePopup();
                                    if (typeof window.showStatusToast === 'function') {
                                        window.showStatusToast(
                                            (window.t && (window.t as any)('app.socialOpenFailed', { error: 'OAuth popup blocked' }))
                                                || '登录窗口打开失败：请允许弹窗后重试',
                                            4000
                                        );
                                    }
                                } else {
                                    browserOAuthStarted = true;
                                }
                                if (browserOAuthStarted && typeof window.showStatusToast === 'function') {
                                    const oauthPromptKey = 'app.socialOAuthPrompt';
                                    const oauthPrompt = (typeof window.t === 'function')
                                        ? window.t(oauthPromptKey)
                                        : '';
                                    window.showStatusToast(
                                        (oauthPrompt && oauthPrompt !== oauthPromptKey)
                                            ? oauthPrompt
                                            : '请在浏览器完成统一账号登录',
                                        4000
                                    );
                                }
                            }
                        }
                    } catch (oauthErr) {
                        console.warn('[social] oauth/start failed (non-fatal):', oauthErr);
                    } finally {
                        if (browserOAuthStarted) {
                            releaseSocialOpenRequestForFlow();
                            socialOpenRequestReleased = true;
                            const oauthCompleted = await waitForOAuthCompletion(
                                browserOAuthTimeoutMs, browserOAuthState
                            );
                            if (oauthCompleted) {
                                const refreshedDelegatePromise = fetchNativeDelegate();
                                const refreshedTargetUrl = await attachNativeSyncTicket(
                                    new URL(url, window.location.href)
                                );
                                const refreshedHandoff = await refreshedDelegatePromise;
                                attachNativeDelegate(
                                    refreshedTargetUrl,
                                    refreshedHandoff.nativeDelegate
                                );
                                if (popupRef || (remoteRelayChannel && remoteRelayChannel.completed)) {
                                    if (!navigateBrowserPopup(refreshedTargetUrl.toString())) {
                                        console.warn('[social] failed to navigate browser community window after OAuth');
                                        closePopup();
                                        if (typeof window.showStatusToast === 'function') {
                                            window.showStatusToast(
                                                (window.t && (window.t as any)('app.socialOpenFailed', { error: 'community navigation failed' }))
                                                    || '社交窗口打开失败：community navigation failed',
                                                4000
                                            );
                                        }
                                    }
                                }
                            }
                        } else {
                            await completeInitialCommunityHandoff(
                                url,
                                initialNativeHandoff.nativeDelegate,
                                {
                                    nativeHandoff: initialNativeHandoffPromise,
                                    syncTicket: initialSyncTicket ? null : initialSyncTicketPromise,
                                    loggedOut: communityLoggedOut,
                                    initialUrlDelegate
                                }
                            );
                        }
                    }
                } else {
                    if (communityLoggedOut && typeof window.showStatusToast === 'function') {
                        const settingsPromptKey = 'app.socialSettingsLoginPrompt';
                        const settingsPrompt = (typeof window.t === 'function')
                            ? window.t(settingsPromptKey)
                            : '';
                        window.showStatusToast(
                            (settingsPrompt && settingsPrompt !== settingsPromptKey)
                                ? settingsPrompt
                                : '桌面端还没有登录 N.E.K.O 账号。已在社区页登录的话会自动同步到桌面，也可以从托盘菜单打开设置登录',
                            4000
                        );
                    }
                    await completeInitialCommunityHandoff(
                        url,
                        initialNativeHandoff.nativeDelegate,
                        {
                            nativeHandoff: initialNativeHandoffPromise,
                            syncTicket: initialSyncTicket ? null : initialSyncTicketPromise,
                            loggedOut: communityLoggedOut,
                            initialUrlDelegate
                        }
                    );
                }
                return;
            } catch (err: any) {
                closePopup();
                console.error('[social] open failed:', err);
                if (typeof window.showStatusToast === 'function') {
                    window.showStatusToast(
                        (window.t && (window.t as any)('app.socialOpenFailed', { error: err.message }))
                            || `社交窗口打开失败：${err.message}`,
                        4000
                    );
                }
            } finally {
                if (!socialOpenRequestReleased) {
                    releaseSocialOpenRequestForFlow();
                }
            }
        });

        // 睡觉按钮（请她离开）
        const runGoodbyeResetClickIfActive = (reason?: any) => {
            const goodbyeStillActive = !!(
                (window.live2dManager && window.live2dManager._goodbyeClicked) ||
                (window.vrmManager && window.vrmManager._goodbyeClicked) ||
                (window.mmdManager && window.mmdManager._goodbyeClicked)
            );
            if (!goodbyeStillActive) {
                console.log('[App] 跳过过期的 resetSession：当前已不在 goodbye 状态', reason || '');
                return false;
            }
            console.log('[App] 触发 resetSession，当前 goodbyeClicked 状态:', window.live2dManager ? window.live2dManager._goodbyeClicked : 'undefined', 'reason:', reason || 'delayed-goodbye-reset');
            // 语音启动会把离开控制置为 disabled；程序化触发需先恢复，
            // 后续最终控制状态仍交给 reset handler 统一收口。
            const sessionControl: any = window.nekoSessionControl;
            if (sessionControl && typeof sessionControl.resetSession === 'function') {
                return sessionControl.resetSession({
                    forceEnable: true,
                    reason: reason || 'delayed-goodbye-reset'
                });
            }
            console.error('[App] sessionControl.resetSession 未找到！');
            return false;
        };

        window.addEventListener('live2d-goodbye-click', (event: any) => {
            const goodbyeDetail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
            const live2DPeekEdgeAnchor = goodbyeDetail.edgeAnchor
                || (event && event.__nekoLive2DPeekEdgeAnchor)
                || null;
            const goodbyeTransitionToken = rt.reserveNekoModelCatTransition('model-to-cat');
            if (!goodbyeTransitionToken) {
                console.log('[App] 模型/猫切换进行中，忽略本次请她离开点击');
                return;
            }
            // A new departure owns the UI immediately. Old awaits/animations
            // must neither move its hidden model nor retain the return lock.
            rt.cancelGoodbyeReturn('new-goodbye');
            // 第零步：在任何状态变更之前立即捕获模型位置。
            // return-ball 会以这个位置为锚点，再限制到屏幕内。
            const requestedRestoreRect = event && event.detail && event.detail.restoreSavedGoodbyeRect;
            // 教程结束恢复猫咪态时，用户模型刚被临时重载到教程站位；必须沿用教程前
            // 猫咪/返回按钮锚点，不能把临时模型位置误存成新的猫咪位置。
            const savedModelRect = requestedRestoreRect
                && Number.isFinite(Number(requestedRestoreRect.left))
                && Number.isFinite(Number(requestedRestoreRect.top))
                && Number(requestedRestoreRect.width) > 0
                && Number(requestedRestoreRect.height) > 0
                ? {
                    left: Number(requestedRestoreRect.left),
                    top: Number(requestedRestoreRect.top),
                    width: Number(requestedRestoreRect.width),
                    height: Number(requestedRestoreRect.height)
                }
                : rt.getActiveModelTransitionRect();

            // 按钮位置只作为模型 bounds 不可用时的兜底。
            // 其他 handler（VRM/MMD goodbyeHandler）可能先于此处执行并隐藏按钮容器，
            // 所以必须在最前面读取位置。
            const _live2dGoodbyeBtn = document.getElementById('live2d-btn-goodbye');
            const _vrmGoodbyeBtn = document.getElementById('vrm-btn-goodbye');
            const _mmdGoodbyeBtn = document.getElementById('mmd-btn-goodbye');
            const _pngtuberGoodbyeBtn = document.getElementById('pngtuber-btn-goodbye');
            let savedGoodbyeRect = null;
            for (const btn of [_mmdGoodbyeBtn, _vrmGoodbyeBtn, _pngtuberGoodbyeBtn, _live2dGoodbyeBtn]) {
                if (!btn) continue;
                try {
                    const r = btn.getBoundingClientRect();
                    if (r.width > 0 && r.height > 0) {
                        savedGoodbyeRect = rt.toNekoVirtualTransitionRect(r);
                        break;
                    }
                } catch (_) { /* ignore */ }
            }
            savedGoodbyeRect = savedModelRect || savedGoodbyeRect;
            console.log('[App] 请她离开按钮被点击，savedGoodbyeRect:', savedGoodbyeRect ? `${Math.round(savedGoodbyeRect.left)},${Math.round(savedGoodbyeRect.top)}` : 'null', 'source:', savedModelRect ? 'model' : 'button-fallback');

            window._savedGoodbyeRect = savedGoodbyeRect ? {
                left: savedGoodbyeRect.left,
                top: savedGoodbyeRect.top,
                width: savedGoodbyeRect.width,
                height: savedGoodbyeRect.height
            } : null;
            rt.savedGoodbyeReturnBallRect = null;

            // 第一步：立即设置标志位
            if (window.live2dManager) {
                window.live2dManager._goodbyeClicked = true;
            }
            if (window.vrmManager) {
                window.vrmManager._goodbyeClicked = true;
            }
            if (window.mmdManager) {
                window.mmdManager._goodbyeClicked = true;
            }
            // pngtuber 也要设：Electron 输入区域桥（pet-input-region-bridge 的
            // isCurrentModelInGoodbyeMode）按当前模型类型只读对应 manager 的
            // _goodbyeClicked；漏设会让猫咪态的点击穿透命中测试与鼠标轮询
            // 走"模型在场"分支，长按拖动返回球期间穿透状态抖动、位移事件断流，
            // 松手被兜底判成无位移点击而误触发"请她回来"。
            if (window.pngtuberManager) {
                window.pngtuberManager._goodbyeClicked = true;
            }
            if (window.appInterpage && typeof window.appInterpage.postGoodbyeChatComposerHiddenState === 'function') {
                window.appInterpage.postGoodbyeChatComposerHiddenState(true, 'live2d-goodbye-click');
            } else if (typeof window.postGoodbyeChatComposerHiddenState === 'function') {
                window.postGoodbyeChatComposerHiddenState(true, 'live2d-goodbye-click');
            }
            console.log('[App] 设置 goodbyeClicked 为 true，当前状态:', window.live2dManager ? window.live2dManager._goodbyeClicked : 'undefined', 'VRM:', window.vrmManager ? window.vrmManager._goodbyeClicked : 'undefined');

            // 立即关闭所有弹窗（四种渲染后端对称通过 NekoPointerGate 挂起交互）
            const allLive2dPopups = document.querySelectorAll<HTMLElement>('[id^="live2d-popup-"]');
            allLive2dPopups.forEach(popup => {
                popup.style.setProperty('display', 'none', 'important');
                popup.style.setProperty('visibility', 'hidden', 'important');
                popup.style.setProperty('opacity', '0', 'important');
                setGoodbyePointerBlocked(popup, true);
            });
            const allVrmPopups = document.querySelectorAll<HTMLElement>('[id^="vrm-popup-"]');
            allVrmPopups.forEach(popup => {
                popup.style.setProperty('display', 'none', 'important');
                popup.style.setProperty('visibility', 'hidden', 'important');
                popup.style.setProperty('opacity', '0', 'important');
                setGoodbyePointerBlocked(popup, true);
            });
            const allPngtuberPopups = document.querySelectorAll<HTMLElement>('[id^="pngtuber-popup-"]');
            allPngtuberPopups.forEach(popup => {
                popup.style.setProperty('display', 'none', 'important');
                popup.style.setProperty('visibility', 'hidden', 'important');
                popup.style.setProperty('opacity', '0', 'important');
                setGoodbyePointerBlocked(popup, true);
            });
            const allMmdPopups = document.querySelectorAll<HTMLElement>('[id^="mmd-popup-"]');
            allMmdPopups.forEach(popup => {
                popup.style.setProperty('display', 'none', 'important');
                popup.style.setProperty('visibility', 'hidden', 'important');
                popup.style.setProperty('opacity', '0', 'important');
                setGoodbyePointerBlocked(popup, true);
            });
            if (window.live2dManager && window.live2dManager._popupTimers) {
                Object.values(window.live2dManager._popupTimers).forEach((timer: any) => {
                    if (timer) clearTimeout(timer);
                });
                window.live2dManager._popupTimers = {};
            }
            console.log('[App] 已关闭所有弹窗，Live2D数量:', allLive2dPopups.length, 'VRM数量:', allVrmPopups.length);

            // 使用统一的状态管理方法重置所有浮动按钮
            if (window.live2dManager && typeof window.live2dManager.resetAllButtons === 'function') {
                window.live2dManager.resetAllButtons();
            }
            if (window.vrmManager && typeof window.vrmManager.resetAllButtons === 'function') {
                window.vrmManager.resetAllButtons();
            }
            if (window.pngtuberManager && typeof window.pngtuberManager.resetAllButtons === 'function') {
                window.pngtuberManager.resetAllButtons();
            }

            // 判断当前 PNGTuber 是否激活，告别态只锁定正在使用的 2D 图片模型。
            const pngtuberContainerForState = document.getElementById('pngtuber-container');
            const isPngtuberActiveForState = (window.lanlan_config?.model_type || '').toLowerCase() === 'pngtuber'
                && pngtuberContainerForState
                && pngtuberContainerForState.style.display !== 'none'
                && !pngtuberContainerForState.classList.contains('hidden');

            // 设置锁定状态
            if (window.live2dManager && typeof window.live2dManager.setLocked === 'function') {
                window.live2dManager.setLocked(true, { updateFloatingButtons: false });
            }
            if (window.vrmManager && window.vrmManager.core && typeof window.vrmManager.core.setLocked === 'function') {
                window.vrmManager.core.setLocked(true);
            }
            if (window.mmdManager && window.mmdManager.core && typeof window.mmdManager.core.setLocked === 'function') {
                window.mmdManager.core.setLocked(true);
            }
            if (isPngtuberActiveForState && window.pngtuberManager && typeof window.pngtuberManager.setLocked === 'function') {
                window.pngtuberManager.setLocked(true, { updateFloatingButtons: false });
            }

            // 不立即隐藏 canvas，先仅禁用交互
            const live2dCanvas = document.getElementById('live2d-canvas');
            if (live2dCanvas) {
                setGoodbyePointerBlocked(live2dCanvas, true);
                console.log('[App] 已禁用 live2d-canvas 交互（NekoPointerGate:goodbye），等待过渡动画完成后再隐藏');
            }

            // 语音启动中 reset 控件会短暂 disabled；先在 goodbye 事件内让 Live2D
            // 立即进入退出态，避免 reset 触发被拦截时模型停在原位。
            const live2dContainerForGoodbye = document.getElementById('live2d-container');
            if (live2dContainerForGoodbye) {
                rt.playModelGoodbyeExit(live2dContainerForGoodbye, savedGoodbyeRect);
                console.log('[App] goodbye 事件已立即最小化 live2d-container');
            }

            // 判断当前激活的模型类型
            const vrmContainer = document.getElementById('vrm-container');
            const mmdContainer = document.getElementById('mmd-container');
            const pngtuberContainer = document.getElementById('pngtuber-container');
            const isVrmActive = vrmContainer &&
                vrmContainer.style.display !== 'none' &&
                !vrmContainer.classList.contains('hidden');
            const isMmdActive = mmdContainer &&
                mmdContainer.style.display !== 'none' &&
                !mmdContainer.classList.contains('hidden');
            const isPngtuberActive = (window.lanlan_config?.model_type || '').toLowerCase() === 'pngtuber' && pngtuberContainer &&
                pngtuberContainer.style.display !== 'none' &&
                !pngtuberContainer.classList.contains('hidden');
            console.log('[App] 判断当前模型类型 - isVrmActive:', isVrmActive, 'isMmdActive:', isMmdActive);
            const activeGoodbyeModelType = isMmdActive
                ? 'mmd'
                : (isVrmActive ? 'vrm' : (isPngtuberActive ? 'pngtuber' : 'live2d'));
            const goodbyeResourceToken = rt.beginGoodbyeResourceSuspend({
                activeModelType: activeGoodbyeModelType
            });

            // VRM 也先仅禁用交互
            const vrmCanvas = document.getElementById('vrm-canvas');
            if (vrmContainer) {
                setGoodbyePointerBlocked(vrmContainer, true);
                console.log('[App] 已禁用 vrm-container 交互，等待过渡动画完成后再隐藏');
            }
            if (vrmCanvas) {
                setGoodbyePointerBlocked(vrmCanvas, true);
                console.log('[App] 已禁用 vrm-canvas 交互');
            }

            // MMD：禁用交互 + 立即停物理；容器退场统一走 playModelGoodbyeExit。
            const mmdCanvas = document.getElementById('mmd-canvas');
            if (mmdContainer) {
                setGoodbyePointerBlocked(mmdContainer, true);
            }
            if (mmdCanvas) {
                setGoodbyePointerBlocked(mmdCanvas, true);
            }
            if (window._mmdCanvasFadeInId) {
                clearTimeout(window._mmdCanvasFadeInId);
                window._mmdCanvasFadeInId = null;
            }
            if (isMmdActive && window.mmdManager) {
                window.mmdManager.enablePhysics = false;
            }
            if (isMmdActive && mmdContainer) {
                rt.playModelGoodbyeExit(mmdContainer, savedGoodbyeRect);
            }

            if (isPngtuberActive && pngtuberContainer) {
                setGoodbyePointerBlocked(pngtuberContainer, true);
                const pngtuberImage = pngtuberContainer.querySelector('.pngtuber-image');
                if (pngtuberImage) {
                    setGoodbyePointerBlocked(pngtuberImage, true);
                }
            }
            if (isPngtuberActive && pngtuberContainer) {
                rt.playModelGoodbyeExit(pngtuberContainer, savedGoodbyeRect);
            }

            // 为 VRM 容器添加 minimized 类
            if (isVrmActive && vrmContainer) {
                if (window._vrmCanvasFadeInId) {
                    clearInterval(window._vrmCanvasFadeInId);
                    window._vrmCanvasFadeInId = null;
                }
                const vrmCanvasForHide = document.getElementById('vrm-canvas');
                if (vrmCanvasForHide) {
                    vrmCanvasForHide.style.opacity = '';
                }
                rt.playModelGoodbyeExit(vrmContainer, savedGoodbyeRect);
                console.log('[App] 已为 vrm-container 添加 minimized 类，触发退出动画');
            }

            // 延迟隐藏 canvas / container
            if (window._goodbyeHideTimerId) clearTimeout(window._goodbyeHideTimerId);
            window._goodbyeHideTimerId = setTimeout(() => {
                window._goodbyeHideTimerId = null;
                if (live2dCanvas) {
                    live2dCanvas.style.setProperty('visibility', 'hidden', 'important');
                    console.log('[App] 过渡完成，已隐藏 live2d-canvas（visibility: hidden）');
                }
                if (vrmContainer) {
                    vrmContainer.style.setProperty('visibility', 'hidden', 'important');
                    vrmContainer.style.setProperty('display', 'none', 'important');
                    console.log('[App] 过渡完成，已隐藏 vrm-container');
                }
                if (vrmCanvas) {
                    vrmCanvas.style.setProperty('visibility', 'hidden', 'important');
                    console.log('[App] 过渡完成，已隐藏 vrm-canvas');
                }
                if (mmdContainer) {
                    mmdContainer.style.setProperty('visibility', 'hidden', 'important');
                    mmdContainer.style.setProperty('display', 'none', 'important');
                }
                if (mmdCanvas) {
                    mmdCanvas.style.setProperty('visibility', 'hidden', 'important');
                    mmdCanvas.style.transition = '';
                }
                if (isPngtuberActive && pngtuberContainer) {
                    pngtuberContainer.style.setProperty('visibility', 'hidden', 'important');
                    pngtuberContainer.style.setProperty('display', 'none', 'important');
                }
                rt.completeGoodbyeResourceSuspend(goodbyeResourceToken);
            }, rt.shouldAnimateModelCatTransition() ? rt.NEKO_MODEL_CAT_TRANSITION_DURATION_MS : 0);

            // 隐藏所有浮动按钮和锁按钮
            const live2dFloatingButtons = document.getElementById('live2d-floating-buttons');
            if (live2dFloatingButtons) {
                live2dFloatingButtons.style.setProperty('display', 'none', 'important');
                live2dFloatingButtons.style.setProperty('visibility', 'hidden', 'important');
                live2dFloatingButtons.style.setProperty('opacity', '0', 'important');
            }
            const vrmFloatingButtons = document.getElementById('vrm-floating-buttons');
            if (vrmFloatingButtons) {
                vrmFloatingButtons.style.setProperty('display', 'none', 'important');
                vrmFloatingButtons.style.setProperty('visibility', 'hidden', 'important');
                vrmFloatingButtons.style.setProperty('opacity', '0', 'important');
            }

            const live2dLockIcon = document.getElementById('live2d-lock-icon');
            if (live2dLockIcon) {
                live2dLockIcon.style.setProperty('display', 'none', 'important');
                live2dLockIcon.style.setProperty('visibility', 'hidden', 'important');
                live2dLockIcon.style.setProperty('opacity', '0', 'important');
            }
            const vrmLockIcon = document.getElementById('vrm-lock-icon');
            if (vrmLockIcon) {
                vrmLockIcon.style.setProperty('display', 'none', 'important');
                vrmLockIcon.style.setProperty('visibility', 'hidden', 'important');
                vrmLockIcon.style.setProperty('opacity', '0', 'important');
            }
            const mmdFloatingButtons = document.getElementById('mmd-floating-buttons');
            if (mmdFloatingButtons) {
                mmdFloatingButtons.style.setProperty('display', 'none', 'important');
                mmdFloatingButtons.style.setProperty('visibility', 'hidden', 'important');
                mmdFloatingButtons.style.setProperty('opacity', '0', 'important');
            }
            const mmdLockIcon = document.getElementById('mmd-lock-icon');
            if (mmdLockIcon) {
                mmdLockIcon.style.setProperty('display', 'none', 'important');
                mmdLockIcon.style.setProperty('visibility', 'hidden', 'important');
                mmdLockIcon.style.setProperty('opacity', '0', 'important');
            }
            const pngtuberFloatingButtons = document.getElementById('pngtuber-floating-buttons');
            if (pngtuberFloatingButtons) {
                pngtuberFloatingButtons.style.setProperty('display', 'none', 'important');
                pngtuberFloatingButtons.style.setProperty('visibility', 'hidden', 'important');
                pngtuberFloatingButtons.style.setProperty('opacity', '0', 'important');
            }
            const isReturningToPngtuber = (window.lanlan_config?.model_type || '').toLowerCase() === 'pngtuber';
            const pngtuberLockIcon = document.getElementById('pngtuber-lock-icon');
            if (isReturningToPngtuber && pngtuberLockIcon) {
                pngtuberLockIcon.style.setProperty('display', 'none', 'important');
                pngtuberLockIcon.style.setProperty('visibility', 'hidden', 'important');
                pngtuberLockIcon.style.setProperty('opacity', '0', 'important');
            }

            // 显示独立的"请她回来"按钮
            const live2dReturnButtonContainer = document.getElementById('live2d-return-button-container');
            let vrmReturnButtonContainer = document.getElementById('vrm-return-button-container');
            let mmdReturnButtonContainer = document.getElementById('mmd-return-button-container');
            let pngtuberReturnButtonContainer = document.getElementById('pngtuber-return-button-container');

            const useMmdReturn = isMmdActive;
            const useVrmReturn = isVrmActive && !isMmdActive;
            const usePngtuberReturn = isPngtuberActive && !isVrmActive && !isMmdActive;

            let activeReturnButtonContainer = null;

            // MMD 返回按钮
            if (useMmdReturn && !mmdReturnButtonContainer && window.mmdManager) {
                if (typeof window.mmdManager.setupFloatingButtons === 'function') {
                    window.mmdManager.setupFloatingButtons();
                    mmdReturnButtonContainer = document.getElementById('mmd-return-button-container');
                }
            }
            if (useMmdReturn && mmdReturnButtonContainer) {
                activeReturnButtonContainer = rt.showReturnBallContainer(mmdReturnButtonContainer, savedGoodbyeRect, { deferReveal: true, captureReturnOrigin: true });
            } else {
                rt.hideReturnBallContainer(mmdReturnButtonContainer);
            }

            // 显示Live2D的返回按钮（仅在非VRM/非MMD/非PNGTuber模式时显示）
            const useLive2dReturn = !useVrmReturn && !useMmdReturn && !usePngtuberReturn;
            let live2dReturnContainer = live2dReturnButtonContainer;
            // 与 VRM/MMD/PNGTuber 分支对齐：返回球容器缺失时（模型切换 / 打开过模型管理 / 上一次告别拆除
            // 了浮动按钮）用 setupFloatingButtons 重建，否则 Live2D 会"自动变猫后直接消失"——模型已最小化，
            // 却没有任何可点的毛线球留下，且无法点回来。这是四种模型里唯一漏掉自愈重建的分支。
            if (useLive2dReturn && !live2dReturnContainer && window.live2dManager
                && typeof window.live2dManager.setupFloatingButtons === 'function') {
                const live2dModelForReturn = typeof window.live2dManager.getCurrentModel === 'function'
                    ? window.live2dManager.getCurrentModel()
                    : window.live2dManager.currentModel;
                if (live2dModelForReturn && !live2dModelForReturn.destroyed) {
                    window.live2dManager.setupFloatingButtons(live2dModelForReturn);
                    live2dReturnContainer = document.getElementById('live2d-return-button-container');
                    // setupFloatingButtons 会重新显示主浮动按钮工具栏与锁图标；告别态需再次隐藏，
                    // 并恢复上面 setLocked(true) 的锁定，保持与本 handler 既有隐藏逻辑一致。
                    const rebuiltFloatingButtons = document.getElementById('live2d-floating-buttons');
                    if (rebuiltFloatingButtons) {
                        rebuiltFloatingButtons.style.setProperty('display', 'none', 'important');
                        rebuiltFloatingButtons.style.setProperty('visibility', 'hidden', 'important');
                        rebuiltFloatingButtons.style.setProperty('opacity', '0', 'important');
                    }
                    const rebuiltLockIcon = document.getElementById('live2d-lock-icon');
                    if (rebuiltLockIcon) {
                        rebuiltLockIcon.style.setProperty('display', 'none', 'important');
                        rebuiltLockIcon.style.setProperty('visibility', 'hidden', 'important');
                        rebuiltLockIcon.style.setProperty('opacity', '0', 'important');
                    }
                    if (typeof window.live2dManager.setLocked === 'function') {
                        window.live2dManager.setLocked(true, { updateFloatingButtons: false });
                    }
                }
            }
            if (useLive2dReturn && live2dReturnContainer) {
                activeReturnButtonContainer = rt.showReturnBallContainer(live2dReturnContainer, savedGoodbyeRect, {
                    deferReveal: true,
                    captureReturnOrigin: true,
                    edgeAnchor: live2DPeekEdgeAnchor
                });
            } else {
                rt.hideReturnBallContainer(live2dReturnContainer);
            }

            if (usePngtuberReturn && !pngtuberReturnButtonContainer && window.pngtuberManager) {
                if (typeof window.pngtuberManager.setupFloatingButtons === 'function') {
                    window.pngtuberManager.setupFloatingButtons();
                    pngtuberReturnButtonContainer = document.getElementById('pngtuber-return-button-container');
                }
            }
            if (usePngtuberReturn && pngtuberReturnButtonContainer) {
                // 与 MMD/VRM/Live2D 分支一致延迟显形：等 model-to-cat 烟雾转场
                // 收尾再 reveal。早显会让返回球在转场期间就可交互，且桌面桥的
                // 窗口收缩（return-ball-show）与转场抢窗口几何，拖拽起步易丢位移。
                activeReturnButtonContainer = rt.showReturnBallContainer(pngtuberReturnButtonContainer, savedGoodbyeRect, { deferReveal: true, captureReturnOrigin: true });
            } else {
                rt.hideReturnBallContainer(pngtuberReturnButtonContainer);
            }

            // 显示VRM的返回按钮
            console.log('[App] VRM返回按钮检查 - useVrmReturn:', useVrmReturn, 'vrmReturnButtonContainer存在:', !!vrmReturnButtonContainer);

            if (useVrmReturn && !vrmReturnButtonContainer && window.vrmManager) {
                console.log('[App] VRM返回按钮不存在，重新创建浮动按钮系统');
                if (typeof window.vrmManager.setupFloatingButtons === 'function') {
                    window.vrmManager.setupFloatingButtons();
                    vrmReturnButtonContainer = document.getElementById('vrm-return-button-container');
                    console.log('[App] 重新创建后VRM返回按钮存在:', !!vrmReturnButtonContainer);
                }
            }

            if (useVrmReturn && vrmReturnButtonContainer) {
                activeReturnButtonContainer = rt.showReturnBallContainer(vrmReturnButtonContainer, savedGoodbyeRect, { deferReveal: true, captureReturnOrigin: true });
            } else {
                rt.hideReturnBallContainer(vrmReturnButtonContainer);
            }

            rt.ensureMultiWindowReturnBallDrag(activeReturnButtonContainer);
            if (activeReturnButtonContainer) {
                let didRevealActiveReturnBall = false;
                const revealActiveReturnBall = (reason: any) => {
                    if (didRevealActiveReturnBall) return;
                    if (
                        activeReturnButtonContainer &&
                        activeReturnButtonContainer.isConnected &&
                        activeReturnButtonContainer.style.display !== 'none' &&
                        activeReturnButtonContainer.getAttribute('data-neko-return-visible') === 'true'
                    ) {
                        didRevealActiveReturnBall = true;
                        if (rt.getReturnButtonAppearance(activeReturnButtonContainer) !== rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {
                            rt.restartNekoModelCatRevealArt(activeReturnButtonContainer);
                        } else {
                            rt.applyGoodbyeIdleAppearanceToReturnButton(activeReturnButtonContainer, rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL);
                        }
                        rt.revealReturnBallContainer(activeReturnButtonContainer, reason);
                        const actualAppearance = rt.getReturnButtonAppearance(activeReturnButtonContainer);
                        rt.publishCatLocalActive(
                            actualAppearance === rt.NEKO_GOODBYE_IDLE_APPEARANCE_CAT,
                            Object.assign({}, goodbyeDetail, {
                                source: goodbyeDetail.source || 'goodbye-appearance',
                                reason: reason,
                                appearance: actualAppearance
                            })
                        );
                    }
                };
                requestAnimationFrame(() => {
                    if (
                        activeReturnButtonContainer &&
                        activeReturnButtonContainer.isConnected &&
                        activeReturnButtonContainer.style.display !== 'none' &&
                        activeReturnButtonContainer.getAttribute('data-neko-return-visible') === 'true'
                    ) {
                        if (rt.getReturnButtonAppearance(activeReturnButtonContainer) === rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {
                            if (!rt.shouldAnimateModelCatTransition()) {
                                rt.prepareModelCatForm('cat').then(() => {
                                    rt.releaseNekoModelCatTransition(goodbyeTransitionToken);
                                    revealActiveReturnBall('return-ball-power-save');
                                });
                                return;
                            }
                            rt.releaseNekoModelCatTransition(goodbyeTransitionToken);
                            revealActiveReturnBall('return-ball-legacy-ball');
                            return;
                        }
                        const transitionAnchorRect = savedGoodbyeRect
                            || rt.toNekoVirtualTransitionRect(activeReturnButtonContainer.getBoundingClientRect());
                        rt.playNekoModelCatTransition({
                            direction: 'model-to-cat',
                            anchorRect: transitionAnchorRect,
                            transitionToken: goodbyeTransitionToken,
                            container: activeReturnButtonContainer,
                            onBeforeOverlayCleanup: () => {
                                revealActiveReturnBall('return-ball-model-cat-transition-smoke-cover');
                            }
                        }).then((transitionResult: any) => {
                            if (transitionResult && transitionResult.blocked) return;
                            revealActiveReturnBall('return-ball-model-cat-transition-done');
                        }).catch(() => {
                            revealActiveReturnBall('return-ball-model-cat-transition-fallback');
                        });
                    } else {
                        rt.releaseNekoModelCatTransition(goodbyeTransitionToken);
                    }
                });
            } else {
                rt.releaseNekoModelCatTransition(goodbyeTransitionToken);
                rt.publishCatLocalActive(false, {
                    source: goodbyeDetail.source || 'goodbye-appearance',
                    reason: 'return-container-unavailable'
                });
            }

            // 触发原有的离开逻辑（经 SessionControlStore 显式动作）
            const sessionControlForGoodbye: any = window.nekoSessionControl;
            if (sessionControlForGoodbye && typeof sessionControlForGoodbye.resetSession === 'function') {
                if (window._goodbyeResetClickTimerId) {
                    clearTimeout(window._goodbyeResetClickTimerId);
                }
                window._goodbyeResetClickTimerId = setTimeout(() => {
                    window._goodbyeResetClickTimerId = null;
                    runGoodbyeResetClickIfActive('delayed-goodbye-reset');
                }, 10);
            } else {
                console.error('[App] sessionControl.resetSession 未找到！');
            }
        });

        function restoreReturnBallAfterBlockedModelViewport(event: any) {
            const eventType = String(event && event.type || '');
            const match = eventType.match(/^([a-z0-9-]+)-return-click$/i);
            const returnRect = event && event.detail && event.detail.returnButtonRect;
            const container: any = match && match[1]
                ? document.getElementById(`${match[1]}-return-button-container`)
                : rt.getVisibleIdleReturnBallContainer();
            if (!container) return;
            if (container.style.display === 'none') {
                if (container.__nekoLive2DPeekEdgeAnchor) {
                    rt.showReturnBallContainer(container, returnRect, {
                        edgeAnchor: container.__nekoLive2DPeekEdgeAnchor
                    });
                } else {
                    rt.showReturnBallContainer(container, returnRect);
                }
            }
            rt.revealReturnBallContainer(container, 'return-ball-model-viewport-blocked');
        }

        // 请她回来按钮（统一处理函数）
        const handleReturnClick = async (event: any) => {
            console.log('[App] 请她回来按钮被点击，开始恢复所有界面');
            if (rt.isNekoModelCatTransitionActive('model-to-cat')) {
                console.log('[App] 模型正在切换为猫形态，忽略本次请她回来事件');
                return;
            }
            if (rt.nekoCatReturnInProgress) {
                console.log('[App] 请她回来流程已在执行，忽略重复事件');
                return;
            }
            rt.nekoCatReturnInProgress = true;
            const returnOperation: Record<string, any> = {};
            rt.nekoCatReturnOperation = returnOperation;
            const isCurrentReturn = () => rt.nekoCatReturnOperation === returnOperation;
            let returnTerminalPublished = false;
            let returnAbortPublished = false;
            const publishReturnAbort = (reason = 'return-incomplete') => {
                if (returnTerminalPublished || returnAbortPublished) return;
                returnAbortPublished = true;
                window.dispatchEvent(new CustomEvent('neko:cat-return-abort', {
                    detail: {
                        source: event && event.type ? event.type : 'return-click',
                        reason,
                        timestamp: Date.now()
                    }
                }));
            };
            returnOperation.cancel = publishReturnAbort;
            const abortReturnBeforeTerminalGuard = () => {
                if (isCurrentReturn()) {
                    rt.nekoCatReturnOperation = null;
                    rt.nekoCatReturnInProgress = false;
                    try {
                        const returnContainer = rt.getVisibleIdleReturnBallContainer();
                        if (returnContainer && (returnContainer.style.visibility === 'hidden'
                            || returnContainer.style.opacity === '0')) {
                            rt.revealReturnBallContainer(returnContainer, 'return-aborted');
                        }
                    } catch (error) {
                        console.warn('[App] 恢复中止返回按钮失败:', error);
                    }
                }
                publishReturnAbort();
            };
            let live2DPeekRestoreAnchor = null;
            try {
            const returnDetail = event && event.detail && typeof event.detail === 'object'
                ? event.detail
                : {};
            const hadPendingGoodbyeReset = !!window._goodbyeResetClickTimerId;
            if (hadPendingGoodbyeReset) {
                clearTimeout(window._goodbyeResetClickTimerId);
                window._goodbyeResetClickTimerId = null;
            }
            if (window._goodbyeHideTimerId) {
                clearTimeout(window._goodbyeHideTimerId);
                window._goodbyeHideTimerId = null;
                console.log('[App] handleReturnClick: 已取消 goodbye 延迟隐藏定时器');
            }
            const preReturnViewportReady = await rt.ensureModelViewportReadyBeforeShowCurrentModel({ isCurrent: isCurrentReturn });
            if (!isCurrentReturn()) return;
            if (!preReturnViewportReady.ready) {
                let retryViewportReady = preReturnViewportReady;
                if (returnDetail.retryViewportRestore === true) {
                    // Electron 的 Pet carrier 从 160x160 恢复到完整 viewport 是异步的。
                    // 托盘触发时额外给有限次数重试，避免 resize 通知略晚于首轮等待。
                    for (let attempt = 0; attempt < 2 && !retryViewportReady.ready; attempt += 1) {
                        await new Promise((resolve) => window.setTimeout(resolve, 50));
                        if (!isCurrentReturn()) return;
                        retryViewportReady = await rt.ensureModelViewportReadyBeforeShowCurrentModel({ isCurrent: isCurrentReturn });
                        if (!isCurrentReturn()) return;
                    }
                }
                if (retryViewportReady.ready) {
                    console.log('[App] Pet viewport 重试后已恢复，继续请她回来流程');
                } else {
                    console.warn('[App] 请她回来已暂缓：Pet viewport 仍处于猫形态小窗口，保留 return 状态');
                    restoreReturnBallAfterBlockedModelViewport(event);
                    if (hadPendingGoodbyeReset) {
                        runGoodbyeResetClickIfActive('return-viewport-blocked');
                    }
                    abortReturnBeforeTerminalGuard();
                    return;
                }
            }
            let hadCatCycle = false;
            try {
                const returnContainer = rt.getVisibleIdleReturnBallContainer();
                hadCatCycle = !!(returnContainer &&
                    rt.getReturnButtonAppearance(returnContainer) === rt.NEKO_GOODBYE_IDLE_APPEARANCE_CAT);
                const catMindState = window.nekoCatMind && typeof window.nekoCatMind.getState === 'function'
                    ? window.nekoCatMind.getState()
                    : null;
                hadCatCycle = hadCatCycle || !!(catMindState && (catMindState.active || catMindState.returnSummaryDraft));
                // 变猫前模型若处于贴边探身态，goodbye 会把探身锚点暂存在 return-ball 容器上，
                // 回来时用它恢复探身态。拖过 return-ball 会在 drag-start 清除该锚点，此时不恢复。
                if (returnContainer && returnContainer.__nekoLive2DPeekEdgeAnchor) {
                    live2DPeekRestoreAnchor = returnContainer.__nekoLive2DPeekEdgeAnchor;
                }
            } catch (_) {}
            rt.publishCatLocalActive(false, {
                source: event && event.type ? event.type : 'return-click',
                reason: 'return-commit',
                returnCommitted: true,
                returnSource: event && event.type ? event.type : 'return-click'
            });
            window.dispatchEvent(new CustomEvent('neko:cat-return-commit', {
                detail: {
                    source: event && event.type ? event.type : 'return-click',
                    hadCatCycle: hadCatCycle,
                    timestamp: Date.now()
                }
            }));
            } catch (error) {
                abortReturnBeforeTerminalGuard();
                throw error;
            }
            try {
            if (!isCurrentReturn()) return;
            const isReturningToPngtuber = (window.lanlan_config?.model_type || '').toLowerCase() === 'pngtuber';
            if (rt.multiWindowReturnBallDragState) {
                rt.multiWindowReturnBallDragState.dragSessionToken += 1;
                rt.clearMultiWindowReturnBallDeferredWork(rt.multiWindowReturnBallDragState);
            }
            // 同步 window 中的设置值到状态
            if (typeof window.focusModeEnabled !== 'undefined') {
                rt.S.focusModeEnabled = window.focusModeEnabled;
                console.log('[App] 同步 focusModeEnabled:', rt.S.focusModeEnabled);
            }
            if (typeof window.proactiveChatEnabled !== 'undefined') {
                rt.S.proactiveChatEnabled = window.proactiveChatEnabled;
                console.log('[App] 同步 proactiveChatEnabled:', rt.S.proactiveChatEnabled);
            }

            // 清除"请她离开"标志
            if (window.live2dManager) {
                console.log('[App] 清除 live2dManager._goodbyeClicked，之前值:', window.live2dManager._goodbyeClicked);
                window.live2dManager._goodbyeClicked = false;
            }
            if (window.live2d) {
                window.live2d._goodbyeClicked = false;
            }
            if (window.vrmManager) {
                console.log('[App] 清除 vrmManager._goodbyeClicked，之前值:', window.vrmManager._goodbyeClicked);
                window.vrmManager._goodbyeClicked = false;
            }
            if (window.mmdManager) {
                window.mmdManager._goodbyeClicked = false;
            }
            // 与 goodbye 入口对称：pngtuber 的标志不清会让 Electron 输入桥
            // 一直按猫咪态处理命中测试，回来后模型区域持续点击穿透。
            if (window.pngtuberManager) {
                window.pngtuberManager._goodbyeClicked = false;
            }
            console.log('[App] 标志清除后 - live2dManager._goodbyeClicked:', window.live2dManager?._goodbyeClicked);
            console.log('[App] 标志清除后 - vrmManager._goodbyeClicked:', window.vrmManager?._goodbyeClicked);
            rt.restoreGoodbyeResourceSuspend('return-click');

            // 隐藏"请她回来"按钮
            const live2dReturnButtonContainer = document.getElementById('live2d-return-button-container');
            const vrmReturnButtonContainer = document.getElementById('vrm-return-button-container');
            const mmdReturnButtonContainer = document.getElementById('mmd-return-button-container');
            const pngtuberReturnButtonContainer = document.getElementById('pngtuber-return-button-container');
            rt.hideReturnBallContainer(live2dReturnButtonContainer);
            rt.hideReturnBallContainer(vrmReturnButtonContainer);
            rt.hideReturnBallContainer(mmdReturnButtonContainer);
            rt.hideReturnBallContainer(pngtuberReturnButtonContainer);
            rt.ensureMultiWindowReturnBallDrag(null);

            // 如果返回按钮被拖拽到新位置，先偏移模型再显示，避免闪烁
            const returnRect = event && event.detail && event.detail.returnButtonRect;
            const savedRect = window._savedGoodbyeRect;
            const returnOriginRect = rt.savedGoodbyeReturnBallRect || savedRect;
            window._nekoModelReturnEnterRect = returnRect || savedRect || null;
            let returnModelWasMoved = false;
            if (returnRect && returnOriginRect) {
                const returnCenterX = returnRect.left + returnRect.width / 2;
                const returnCenterY = returnRect.top + returnRect.height / 2;
                const savedCenterX = returnOriginRect.left + returnOriginRect.width / 2;
                const savedCenterY = returnOriginRect.top + returnOriginRect.height / 2;
                const screenDx = returnCenterX - savedCenterX;
                const screenDy = returnCenterY - savedCenterY;

                if (Math.abs(screenDx) > 5 || Math.abs(screenDy) > 5) {
                    console.log('[App] 返回按钮被拖拽，应用屏幕偏移:', Math.round(screenDx), Math.round(screenDy));
                    if (window.vrmManager && typeof window.vrmManager.applyScreenDelta === 'function') {
                        window.vrmManager.applyScreenDelta(screenDx, screenDy, { clamp: false });
                    }
                    if (window.mmdManager && typeof window.mmdManager.applyScreenDelta === 'function') {
                        window.mmdManager.applyScreenDelta(screenDx, screenDy, { clamp: false });
                    }
                    if (window.live2dManager) {
                        const liveModel = typeof window.live2dManager.getCurrentModel === 'function'
                            ? window.live2dManager.getCurrentModel() : null;
                        if (liveModel && !liveModel.destroyed) {
                            liveModel.x += screenDx;
                            liveModel.y += screenDy;
                        }
                    }
                    if (isReturningToPngtuber && window.pngtuberManager && window.pngtuberManager.config) {
                        rt.pendingPngtuberReturnConfig = rt.applyPngtuberScreenDelta(screenDx, screenDy);
                    }
                    returnModelWasMoved = true;
                }
            }
            window._savedGoodbyeRect = null;
            rt.savedGoodbyeReturnBallRect = null;
            const isMobileViewport = typeof window.isMobileWidth === 'function'
                ? window.isMobileWidth()
                : (window.innerWidth <= 768);

            // 使用 showCurrentModel() 做最终裁决
            const returnEnterSequence = rt.modelReturnEnterSequence;
            let modelDisplayReady = true;
            try {
                modelDisplayReady = await rt.showCurrentModel({ isCurrent: isCurrentReturn, prepareModelForm: true });
            } catch (error) {
                if (!isCurrentReturn()) return;
                console.error('[App] showCurrentModel 失败:', error);
                rt.showLive2d({ prepareModelForm: true });
            }
            if (!isCurrentReturn()) return;
            if (modelDisplayReady === false) {
                return;
            }
            if (!rt.shouldAnimateModelCatTransition()) {
                await rt.ensureModelReturnFormReady(returnEnterSequence);
                if (!isCurrentReturn()) return;
            }

            await rt.settleReturnedModelBounds(returnModelWasMoved, { isCurrentSettlement: isCurrentReturn });
            if (!isCurrentReturn()) return;

            // 恢复 VRM canvas 的可见性
            rt.clearGoodbyePointerBlocks();

            const vrmCanvas = document.getElementById('vrm-canvas');
            if (vrmCanvas && !window._vrmCanvasFadeInId) {
                vrmCanvas.style.removeProperty('visibility');
                vrmCanvas.style.visibility = 'visible';
                console.log('[App] 已恢复 vrm-canvas 的可见性');
            }

            // 恢复 Live2D canvas 的可见性
            const live2dCanvas = document.getElementById('live2d-canvas');
            if (live2dCanvas && !window._returnFadeTimer) {
                live2dCanvas.style.removeProperty('visibility');
                live2dCanvas.style.visibility = 'visible';
                live2dCanvas.style.pointerEvents = 'auto';
                console.log('[App] 已恢复 live2d-canvas 的可见性');
            }

            // 恢复锁按钮
            const live2dLockIcon = document.getElementById('live2d-lock-icon');
            if (live2dLockIcon) {
                live2dLockIcon.style.display = 'block';
                live2dLockIcon.style.removeProperty('visibility');
                live2dLockIcon.style.removeProperty('opacity');
            }
            const vrmLockIcon = document.getElementById('vrm-lock-icon');
            if (vrmLockIcon) {
                if (isMobileViewport) {
                    vrmLockIcon.style.removeProperty('display');
                    vrmLockIcon.style.removeProperty('visibility');
                    vrmLockIcon.style.removeProperty('opacity');
                } else {
                    vrmLockIcon.style.display = 'none';
                    vrmLockIcon.style.visibility = 'hidden';
                    vrmLockIcon.style.opacity = '0';
                }
            }
            const mmdLockIcon = document.getElementById('mmd-lock-icon');
            if (mmdLockIcon) {
                if (isMobileViewport) {
                    mmdLockIcon.style.removeProperty('display');
                    mmdLockIcon.style.removeProperty('visibility');
                    mmdLockIcon.style.removeProperty('opacity');
                } else {
                    mmdLockIcon.style.display = 'none';
                    mmdLockIcon.style.visibility = 'hidden';
                    mmdLockIcon.style.opacity = '0';
                }
            }
            // 回来后统一清理锁定状态，不回放离开前的锁定快照，避免 UI、拖拽和穿透状态分叉。
            const pngtuberLockIcon = document.getElementById('pngtuber-lock-icon');
            if (pngtuberLockIcon) {
                pngtuberLockIcon.style.removeProperty('display');
                pngtuberLockIcon.style.removeProperty('visibility');
                pngtuberLockIcon.style.removeProperty('opacity');
            }
            if (window.live2dManager && typeof window.live2dManager.setLocked === 'function') {
                window.live2dManager.setLocked(false, { updateFloatingButtons: false });
            }
            if (window.vrmManager && window.vrmManager.core && typeof window.vrmManager.core.setLocked === 'function') {
                window.vrmManager.core.setLocked(false);
            }
            if (window.mmdManager && window.mmdManager.core && typeof window.mmdManager.core.setLocked === 'function') {
                window.mmdManager.core.setLocked(false);
            }
            if (window.pngtuberManager && typeof window.pngtuberManager.setLocked === 'function') {
                window.pngtuberManager.setLocked(false, { updateFloatingButtons: false });
            }

            // 恢复浮动按钮系统
            const live2dFloatingButtons = document.getElementById('live2d-floating-buttons');
            if (live2dFloatingButtons) {
                live2dFloatingButtons.style.removeProperty('display');
                live2dFloatingButtons.style.removeProperty('visibility');
                live2dFloatingButtons.style.removeProperty('opacity');

                live2dFloatingButtons.style.setProperty('display', 'flex', 'important');
                live2dFloatingButtons.style.setProperty('visibility', 'visible', 'important');
                live2dFloatingButtons.style.setProperty('opacity', '1', 'important');

                if (window.live2dManager && window.live2dManager._floatingButtons) {
                    Object.keys(window.live2dManager._floatingButtons).forEach(btnId => {
                        const buttonData = window.live2dManager._floatingButtons[btnId];
                        if (buttonData && buttonData.button) {
                            buttonData.button.style.removeProperty('display');
                        }
                    });
                }

                const allLive2dPopups = document.querySelectorAll<HTMLElement>('[id^="live2d-popup-"]');
                allLive2dPopups.forEach(popup => {
                    popup.style.removeProperty('visibility');
                    clearGoodbyeBlockIfHeld(popup);
                });
                console.log('[App] 已恢复所有Live2D弹窗的交互能力，数量:', allLive2dPopups.length);
            }

            // 恢复VRM浮动按钮系统
            const vrmFloatingButtons = document.getElementById('vrm-floating-buttons');
            if (vrmFloatingButtons) {
                if (isMobileViewport) {
                    vrmFloatingButtons.style.removeProperty('display');
                    vrmFloatingButtons.style.removeProperty('visibility');
                    vrmFloatingButtons.style.removeProperty('opacity');
                } else {
                    vrmFloatingButtons.style.display = 'none';
                    vrmFloatingButtons.style.visibility = 'hidden';
                    vrmFloatingButtons.style.opacity = '0';
                }

                if (window.vrmManager && window.vrmManager._floatingButtons) {
                    Object.keys(window.vrmManager._floatingButtons).forEach(btnId => {
                        const buttonData = window.vrmManager._floatingButtons[btnId];
                        if (buttonData && buttonData.button) {
                            buttonData.button.style.removeProperty('display');
                        }
                    });
                }

                const allVrmPopups = document.querySelectorAll<HTMLElement>('[id^="vrm-popup-"]');
                allVrmPopups.forEach(popup => {
                    popup.style.removeProperty('visibility');
                    clearGoodbyeBlockIfHeld(popup);
                });
                console.log('[App] 已恢复所有VRM弹窗的交互能力，数量:', allVrmPopups.length);
            }

            // 恢复MMD浮动按钮系统
            const mmdFloatingButtons = document.getElementById('mmd-floating-buttons');
            if (mmdFloatingButtons) {
                if (isMobileViewport) {
                    mmdFloatingButtons.style.removeProperty('display');
                    mmdFloatingButtons.style.removeProperty('visibility');
                    mmdFloatingButtons.style.removeProperty('opacity');
                } else {
                    mmdFloatingButtons.style.display = 'none';
                    mmdFloatingButtons.style.visibility = 'hidden';
                    mmdFloatingButtons.style.opacity = '0';
                }

                if (window.mmdManager && window.mmdManager._floatingButtons) {
                    Object.keys(window.mmdManager._floatingButtons).forEach(btnId => {
                        const buttonData = window.mmdManager._floatingButtons[btnId];
                        if (buttonData && buttonData.button) {
                            buttonData.button.style.removeProperty('display');
                        }
                    });
                }

                const allMmdPopups = document.querySelectorAll<HTMLElement>('[id^="mmd-popup-"]');
                allMmdPopups.forEach(popup => {
                    popup.style.removeProperty('visibility');
                    clearGoodbyeBlockIfHeld(popup);
                });
                console.log('[App] 已恢复所有MMD弹窗的交互能力，数量:', allMmdPopups.length);
            }

            if (window.vrmManager && window.vrmManager._uiAnchorController &&
                typeof window.vrmManager._uiAnchorController.markDirty === 'function') {
                window.vrmManager._uiAnchorController.markDirty('all');
            }
            if (window.mmdManager && window.mmdManager._uiAnchorController &&
                typeof window.mmdManager._uiAnchorController.markDirty === 'function') {
                window.mmdManager._uiAnchorController.markDirty('all');
            }

            // 恢复 PNGTuber 浮动按钮
            const pngtuberFloatingButtons = document.getElementById('pngtuber-floating-buttons');
            if (isReturningToPngtuber && pngtuberFloatingButtons) {
                pngtuberFloatingButtons.style.removeProperty('display');
                pngtuberFloatingButtons.style.removeProperty('visibility');
                pngtuberFloatingButtons.style.removeProperty('opacity');
                pngtuberFloatingButtons.style.setProperty('display', 'flex', 'important');
                pngtuberFloatingButtons.style.setProperty('visibility', 'visible', 'important');
                pngtuberFloatingButtons.style.setProperty('opacity', '1', 'important');

                const allPngtuberPopups = document.querySelectorAll<HTMLElement>('[id^="pngtuber-popup-"]');
                allPngtuberPopups.forEach(popup => {
                    popup.style.removeProperty('visibility');
                    clearGoodbyeBlockIfHeld(popup);
                });
            }

            // 恢复基本的按钮状态
            rt.S.isSwitchingMode = true;

            // 清除所有语音相关的状态类
            const returnSessionControl: any = window.nekoSessionControl;
            if (returnSessionControl && typeof returnSessionControl.patch === 'function') {
                returnSessionControl.patch({
                    mic: { recording: false, active: false },
                    screen: { active: false }
                }, 'return-click-clear-voice-classes');
            }

            // 确保停止录音状态
            rt.S.isRecording = false;
            window.isRecording = false;

            // 同步更新Live2D浮动按钮的状态
            if (window.live2dManager && window.live2dManager._floatingButtons) {
                ['mic', 'screen'].forEach(buttonId => {
                    const buttonData = window.live2dManager._floatingButtons[buttonId];
                    if (buttonData && buttonData.button) {
                        buttonData.button.dataset.active = 'false';
                        if (buttonData.imgOff) {
                            buttonData.imgOff.style.opacity = '0.75';
                        }
                        if (buttonData.imgOn) {
                            buttonData.imgOn.style.opacity = '0';
                        }
                    }
                });
                // 隐藏静音按钮（语音功能未开启时不显示）
                const muteButtonData = window.live2dManager._floatingButtons['mic-mute'];
                if (muteButtonData && muteButtonData.button) {
                    muteButtonData.button.style.display = 'none';
                }
            }
            // 同步更新VRM浮动按钮的状态
            if (window.vrmManager && window.vrmManager._floatingButtons) {
                ['mic', 'screen'].forEach(buttonId => {
                    const buttonData = window.vrmManager._floatingButtons[buttonId];
                    if (buttonData && buttonData.button) {
                        buttonData.button.dataset.active = 'false';
                        if (buttonData.imgOff) {
                            buttonData.imgOff.style.opacity = '0.75';
                        }
                        if (buttonData.imgOn) {
                            buttonData.imgOn.style.opacity = '0';
                        }
                    }
                });
                // 隐藏静音按钮（语音功能未开启时不显示）
                const vrmMuteButtonData = window.vrmManager._floatingButtons['mic-mute'];
                if (vrmMuteButtonData && vrmMuteButtonData.button) {
                    vrmMuteButtonData.button.style.display = 'none';
                }
            }
            // 同步更新MMD浮动按钮的状态
            if (window.mmdManager && window.mmdManager._floatingButtons) {
                ['mic', 'screen'].forEach(buttonId => {
                    const buttonData = window.mmdManager._floatingButtons[buttonId];
                    if (buttonData && buttonData.button) {
                        buttonData.button.dataset.active = 'false';
                        if (buttonData.imgOff) {
                            buttonData.imgOff.style.opacity = '0.75';
                        }
                        if (buttonData.imgOn) {
                            buttonData.imgOn.style.opacity = '0';
                        }
                    }
                });
                // 隐藏静音按钮（语音功能未开启时不显示）
                const mmdMuteButtonData = window.mmdManager._floatingButtons['mic-mute'];
                if (mmdMuteButtonData && mmdMuteButtonData.button) {
                    mmdMuteButtonData.button.style.display = 'none';
                }
            }

            // 启用基本输入按钮并禁用语音控制按钮
            if (returnSessionControl && typeof returnSessionControl.patch === 'function') {
                returnSessionControl.patch({
                    mic: { disabled: false },
                    reset: { disabled: false },
                    mute: { disabled: true },
                    screen: { disabled: true },
                    stop: { disabled: true }
                }, 'return-click-restore-controls');
            }

            // 显示文本输入区
            rt.S.voiceChatActive = false;
            if (typeof window.syncVoiceChatComposerHidden === 'function') {
                window.syncVoiceChatComposerHidden(false);
            }

            // 标记文本会话为非活跃状态
            rt.S.isTextSessionActive = false;

            // 显示欢迎消息
            // Desktop preload owns window.showStatusToast and routes it to the
            // independent top-right Toast window. Calling the private in-page
            // helper here would pin this bubble to the physically cropped Pet
            // carrier, so it would move and clip together with the avatar.
            const lanlanConfig = window.lanlan_config || (typeof lanlan_config !== 'undefined' ? lanlan_config : {});
            const welcomeBackText = window.t
                ? (window.t as any)('app.welcomeBack', { name: lanlanConfig.lanlan_name })
                : `\u{1FAF4} ${lanlanConfig.lanlan_name}回来了！`;
            if (typeof window.showStatusToast === 'function') {
                window.showStatusToast(welcomeBackText, 3000);
            } else if (typeof rt.showStatusToast === 'function') {
                rt.showStatusToast(welcomeBackText, 3000);
            }

            // 恢复主动搭话与主动视觉调度
            try {
                const currentProactiveChat = typeof window.proactiveChatEnabled !== 'undefined'
                    ? window.proactiveChatEnabled
                    : rt.S.proactiveChatEnabled;
                const currentProactiveVision = typeof window.proactiveVisionEnabled !== 'undefined'
                    ? window.proactiveVisionEnabled
                    : rt.S.proactiveVisionEnabled;

                if (currentProactiveChat || currentProactiveVision) {
                    if (typeof window.resetProactiveChatBackoff === 'function') {
                        window.resetProactiveChatBackoff();
                    }
                }
            } catch (e) {
                console.warn('恢复主动搭话/主动视觉失败:', e);
            }

            // 延迟重置模式切换标志
            setTimeout(() => {
                if (rt.nekoCatReturnOperation && !isCurrentReturn()) return;
                if (isGoodbyeRuntimeActive()) return;
                rt.S.isSwitchingMode = false;
            }, 500);

            if (window.appInterpage && typeof window.appInterpage.postGoodbyeChatComposerHiddenState === 'function') {
                window.appInterpage.postGoodbyeChatComposerHiddenState(false, 'return-complete');
            } else if (typeof window.postGoodbyeChatComposerHiddenState === 'function') {
                window.postGoodbyeChatComposerHiddenState(false, 'return-complete');
            }
            // 恢复贴边探身态：变猫前模型若在边缘探身，回来时只回到边缘 base 位置而不会重新探身。
            // 用 goodbye 捕获的锚点重新对齐边缘并应用探身变换；贴边已关闭、模型失效或锚点缺失时静默跳过，
            // 不阻塞普通 return。fire-and-forget，避免探身动画推迟 return-complete 的后续业务。
            if (live2DPeekRestoreAnchor
                && window.nekoLive2DPeek
                && typeof window.nekoLive2DPeek.restoreAnchor === 'function') {
                try {
                    window.nekoLive2DPeek.restoreAnchor(live2DPeekRestoreAnchor).catch(() => {});
                } catch (_) {}
            }
            returnTerminalPublished = true;
            window.dispatchEvent(new CustomEvent('neko:cat-return-complete', {
                detail: {
                    source: event && event.type ? event.type : 'return-click',
                    timestamp: Date.now()
                }
            }));

            console.log('[App] 请她回来完成，未自动开始会话，等待用户主动发起对话');
            } finally {
                if (isCurrentReturn()) {
                    rt.nekoCatReturnOperation = null;
                    rt.nekoCatReturnInProgress = false;
                }
                if (!returnTerminalPublished) {
                    publishReturnAbort();
                }
            }
        };

        // 统一监听各模型类型的回来事件
        window.addEventListener('live2d-return-click', handleReturnClick);
        window.addEventListener('vrm-return-click', handleReturnClick);
        window.addEventListener('mmd-return-click', handleReturnClick);
        window.addEventListener('pngtuber-return-click', handleReturnClick);
    }

    rt.mod.initFloatingButtonListeners = initFloatingButtonListeners;
    rt.mod.returnFromGoodbye = rt.returnFromGoodbye;

    // ================================================================
    //  5. ensureHiddenElements & final UI init  (wrapup-final-guards.js)
    // ================================================================

    Object.assign(window.appUi, rt.mod || {});
}
