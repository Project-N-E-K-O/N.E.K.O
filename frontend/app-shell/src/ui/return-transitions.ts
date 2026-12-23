/**
 * frontend/app-shell/src/ui/return-transitions.ts
 * UI display helpers migrated from static/app/app-ui/.
 *
 * Strictly zero top-level side effects.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import type { UiRuntime } from './bootstrap-goodbye-and-toasts';

export function initReturnTransitions(rt: UiRuntime): void {
    window.appUi = window.appUi || {};
    if (!rt.mod) {
        rt.mod = window.appUi;
    }
    rt.MULTI_WINDOW_RETURN_BALL_DRAG_SHRINK_SIZE = 160;
    rt.RETURN_BALL_DRAG_RECOVERY_POLL_MS = 250;
    rt.RETURN_BALL_DRAG_STALE_RECOVERY_MS = 12000;
    rt.MULTI_WINDOW_RETURN_BALL_DRAG_SHRINK_FALLBACK_MS = 220;
    rt.MULTI_WINDOW_RETURN_BALL_DRAG_RESTORE_FALLBACK_MS = 600;
    rt.MULTI_WINDOW_RETURN_BALL_REVEAL_FALLBACK_MS = 600;
    rt.multiWindowReturnBallDragState = null;
    let idleReturnBallDesktopDragStateFrame = 0;
    let idleReturnBallDesktopDragStatePending: any = null;
    rt.pendingPngtuberReturnConfig = null;
    rt.NEKO_MODEL_FORM_PREPARE_TIMEOUT_MS = 3000;
    rt.modelReturnEnterSequence = 0;

    // [ARCHIVED / ALPHA] 完整「节能模式」形态切换兼容钩子：完整节能模式因新版本 UI 大变动已归档并移除入口，
    // 桌面端默认关闭（仅在 alpha flag 启用时开启；「节能探身」不跳过转场动画）；此处兼容代码暂保留不清理。
    rt.shouldAnimateModelCatTransition = function shouldAnimateModelCatTransition() {
        const bridge = window.nekoPetPowerSave;
        try {
            return !(bridge && typeof bridge.isEnabled === 'function' && bridge.isEnabled()
                && typeof bridge.prepareFormChange === 'function');
        } catch (_) {
            return true;
        }
    };

    rt.prepareModelCatForm = async function prepareModelCatForm(target) {
        if (rt.shouldAnimateModelCatTransition()) return;
        let timeoutId = null;
        try {
            await Promise.race([
                window.nekoPetPowerSave.prepareFormChange(target),
                new Promise(resolve => {
                    timeoutId = setTimeout(() => {
                        console.warn('[App] prepare model/cat window timed out:', target);
                        resolve(false);
                    }, rt.NEKO_MODEL_FORM_PREPARE_TIMEOUT_MS);
                })
            ]);
        } catch (error) {
            console.warn('[App] prepare model/cat window failed:', error);
        } finally {
            if (timeoutId !== null) clearTimeout(timeoutId);
        }
    };

    rt.ensureModelReturnFormReady = async function ensureModelReturnFormReady(sequence) {
        if (rt.shouldAnimateModelCatTransition()) return;
        // 显示入口可能提前返回；已经完成的准备不能因为 promise 已清理而重发。
        if (!window._nekoModelReturnEnterPromise && rt.modelReturnEnterSequence === sequence) {
            const containerId = ['pngtuber-container', 'mmd-container', 'vrm-container', 'live2d-container']
                .find(id => {
                    const container = document.getElementById(id);
                    if (!container || !isModelContainerActive(id) || container.classList.contains('minimized')
                        || container.style.visibility === 'hidden') return false;
                    const style = typeof window.getComputedStyle === 'function' ? window.getComputedStyle(container) : null;
                    return !style || (style.display !== 'none' && style.visibility !== 'hidden');
                });
            if (containerId) {
                rt.playModelReturnEnter(document.getElementById(containerId), null);
            } else {
                await rt.prepareModelCatForm('model');
            }
        }
        if (window._nekoModelReturnEnterPromise) await window._nekoModelReturnEnterPromise;
    };

    function resolveModelReturnEnter(reason: any) {
        const container = window._nekoModelReturnEnterContainer;
        if (container && typeof container.removeAttribute === 'function') container.removeAttribute('data-neko-model-form-pending');
        const resolve = window._nekoModelReturnEnterResolve;
        window._nekoModelReturnEnterResolve = null;
        window._nekoModelReturnEnterPromise = null;
        window._nekoModelReturnEnterContainer = null;
        if (typeof resolve === 'function') {
            try {
                resolve({ reason });
            } catch (_) {}
            window.dispatchEvent(new CustomEvent('neko:model-transition-end'));
        }
    }

    rt.cancelModelReturnEnter = function cancelModelReturnEnter(reason = 'cancelled') {
        if (window._nekoModelReturnEnterTimer) {
            clearTimeout(window._nekoModelReturnEnterTimer);
            window._nekoModelReturnEnterTimer = null;
        }
        const container = window._nekoModelReturnEnterContainer;
        if (container && typeof container.getAttribute === 'function'
            && container.getAttribute('data-neko-model-form-pending') === 'true') {
            container.style.removeProperty('opacity');
            container.style.removeProperty('transition');
            container.style.removeProperty('transform');
        }
        resolveModelReturnEnter(reason);
    };

    function startModelReturnEnterWait(container: any) {
        resolveModelReturnEnter('replaced');
        rt.modelReturnEnterSequence += 1;
        let resolveWait: ((value?: any) => void) | null = null;
        const promise = new Promise(resolve => {
            resolveWait = resolve;
        });
        window._nekoModelReturnEnterContainer = container || null;
        window._nekoModelReturnEnterResolve = resolveWait;
        window._nekoModelReturnEnterPromise = promise;
        return promise;
    }

    async function waitForModelReturnEnterToSettle() {
        const promise = window._nekoModelReturnEnterPromise;
        if (promise && typeof promise.then === 'function') {
            let timeoutId: any = null;
            await Promise.race([
                promise,
                new Promise(resolve => {
                    timeoutId = setTimeout(resolve, rt.NEKO_MODEL_RETURN_ENTER_CLEANUP_MS + rt.NEKO_MODEL_RETURN_ENTER_SETTLE_BUFFER_MS);
                })
            ]);
            if (timeoutId) {
                clearTimeout(timeoutId);
            }
        }
        await rt.waitForAnimationFrames(2);
    }

    rt.waitForAnimationFrames = function waitForAnimationFrames(count) {
        const remaining = Math.max(1, Number(count) || 1);
        return new Promise(resolve => {
            const step = (left: number) => {
                if (left <= 0) {
                    resolve();
                    return;
                }
                requestAnimationFrame(() => step(left - 1));
            };
            step(remaining);
        });
    }

    function isModelContainerVisible(containerId: string) {
        const el = document.getElementById(containerId);
        if (!el || el.classList.contains('hidden')) return false;
        const style = typeof window.getComputedStyle === 'function' ? getComputedStyle(el) : el.style;
        return style.display !== 'none' && style.visibility !== 'hidden';
    }

    function clampPngtuberOffset(value: any) {
        return Math.max(-5000, Math.min(5000, Number(value) || 0));
    }

    const AVATAR_HOST_KINDS = ['live2d', 'vrm', 'mmd', 'pngtuber'] as const;
    const LEGACY_AVATAR_MANAGER_KEYS: Record<string, string> = {
        live2d: 'live2dManager',
        vrm: 'vrmManager',
        mmd: 'mmdManager',
        pngtuber: 'pngtuberManager',
    };

    function getAvatarHost(): any {
        return window.AvatarRuntimeHost || null;
    }

    function getAvatarAdapter(kind: string): any {
        const host = getAvatarHost();
        if (!host || typeof host.getAdapter !== 'function') return null;
        return host.getAdapter(kind) || null;
    }

    function getAvatarManager(kind: string): any {
        const normalized = String(kind || '').trim().toLowerCase();
        const adapter = getAvatarAdapter(normalized);
        if (adapter && typeof adapter.getManager === 'function') {
            const manager = adapter.getManager();
            if (manager) return manager;
        }
        const legacyKey = LEGACY_AVATAR_MANAGER_KEYS[normalized];
        return legacyKey ? (window as Record<string, any>)[legacyKey] || null : null;
    }

    function isAnyAvatarGoodbyeClicked(): boolean {
        let clicked = false;
        const seenKinds = new Set<string>();
        const host = getAvatarHost();
        if (host && typeof host.forEachAdapter === 'function') {
            host.forEachAdapter((adapter: any, mgr: any) => {
                const kind = String(adapter?.kind || '').trim().toLowerCase();
                if (kind) seenKinds.add(kind);
                const resolved = mgr || (typeof adapter?.getManager === 'function' ? adapter.getManager() : null);
                if (resolved && resolved._goodbyeClicked) {
                    clicked = true;
                }
            });
        }
        if (clicked) return true;
        return AVATAR_HOST_KINDS.some((kind) => {
            if (seenKinds.has(kind)) return false;
            return !!getAvatarManager(kind)?._goodbyeClicked;
        });
    }

    function getPngtuberManager() {
        return getAvatarManager('pngtuber');
    }

    function syncPngtuberReturnConfig(config: any) {
        if (!config) return null;
        const manager = getPngtuberManager();
        if (manager && manager.config) {
            manager.config = Object.assign({}, manager.config, config);
            if (typeof manager.applyTransform === 'function') {
                manager.applyTransform();
            }
            if (typeof manager.syncGlobalConfig === 'function') {
                manager.syncGlobalConfig();
            } else if (window.lanlan_config && typeof window.lanlan_config === 'object') {
                window.lanlan_config.pngtuber = Object.assign({}, manager.config);
            }
            if (typeof manager.updateFloatingButtonsPosition === 'function') {
                manager.updateFloatingButtonsPosition();
            }
            if (typeof manager.updateLockIconPosition === 'function') {
                manager.updateLockIconPosition();
            }
            return Object.assign({}, manager.config);
        }
        if (window.lanlan_config && typeof window.lanlan_config === 'object') {
            window.lanlan_config.pngtuber = Object.assign({}, window.lanlan_config.pngtuber || {}, config);
            return Object.assign({}, window.lanlan_config.pngtuber);
        }
        return Object.assign({}, config);
    }

    rt.applyPngtuberScreenDelta = function applyPngtuberScreenDelta(screenDx, screenDy) {
        const manager = getPngtuberManager();
        const baseConfig = Object.assign(
            {},
            window.lanlan_config && window.lanlan_config.pngtuber ? window.lanlan_config.pngtuber : {},
            manager && manager.config ? manager.config : {}
        );
        baseConfig.offset_x = clampPngtuberOffset((Number(baseConfig.offset_x) || 0) + screenDx);
        baseConfig.offset_y = clampPngtuberOffset((Number(baseConfig.offset_y) || 0) + screenDy);
        return syncPngtuberReturnConfig(baseConfig);
    }

    function getPngtuberScreenRect() {
        const manager = getPngtuberManager();
        const candidates = [
            manager && manager.image,
            manager && manager.canvasElement,
            manager && manager.imageElement,
            document.querySelector('#pngtuber-container .pngtuber-image'),
            document.getElementById('pngtuber-container')
        ];
        for (const candidate of candidates) {
            if (!candidate || typeof candidate.getBoundingClientRect !== 'function') continue;
            try {
                const rect = normalizeNekoScreenRect(candidate.getBoundingClientRect());
                if (rect) return rect;
            } catch (_) {}
        }
        return null;
    }

    function getPngtuberSnapDelta(rect: any) {
        const normalized = normalizeNekoScreenRect(rect);
        if (!normalized) return null;
        const viewportWidth = Math.max(1, window.innerWidth || document.documentElement.clientWidth || 1);
        const viewportHeight = Math.max(1, window.innerHeight || document.documentElement.clientHeight || 1);
        const margin = 12;

        let dx = 0;
        let dy = 0;
        if (normalized.width <= viewportWidth - margin * 2) {
            if (normalized.left < margin) dx = margin - normalized.left;
            if (normalized.right + dx > viewportWidth - margin) dx = viewportWidth - margin - normalized.right;
        } else {
            dx = viewportWidth / 2 - (normalized.left + normalized.width / 2);
        }
        if (normalized.height <= viewportHeight - margin * 2) {
            if (normalized.top < margin) dy = margin - normalized.top;
            if (normalized.bottom + dy > viewportHeight - margin) dy = viewportHeight - margin - normalized.bottom;
        } else {
            dy = viewportHeight / 2 - (normalized.top + normalized.height / 2);
        }

        if (Math.abs(dx) < 1) dx = 0;
        if (Math.abs(dy) < 1) dy = 0;
        return { dx, dy };
    }

    async function snapPngtuberIntoScreen(isCurrentSettlement: () => boolean) {
        if (!isCurrentSettlement()) return false;
        const manager = getPngtuberManager();
        if (!manager || !manager.config || !isModelContainerVisible('pngtuber-container')) {
            return false;
        }
        const delta = getPngtuberSnapDelta(getPngtuberScreenRect());
        if (!delta || (!delta.dx && !delta.dy)) return false;
        rt.applyPngtuberScreenDelta(delta.dx, delta.dy);
        await rt.waitForAnimationFrames(1);
        return isCurrentSettlement();
    }

    async function saveReturnModelPosition(modelType: string, isCurrentSettlement: () => boolean) {
        if (!isCurrentSettlement()) return;
        try {
            if (modelType === 'mmd') {
                const mmdManager = getAvatarManager('mmd');
                const interaction = mmdManager && mmdManager.interaction;
                if (interaction && typeof interaction._savePositionAfterInteraction === 'function') {
                    await interaction._savePositionAfterInteraction({ isCurrentSettlement });
                }
                return;
            }
            if (modelType === 'vrm') {
                const vrmManager = getAvatarManager('vrm');
                const interaction = vrmManager && vrmManager.interaction;
                if (interaction && typeof interaction._savePositionAfterInteraction === 'function') {
                    await interaction._savePositionAfterInteraction();
                }
                return;
            }
            if (modelType === 'pngtuber') {
                const manager = getPngtuberManager();
                if (manager && typeof manager.saveCurrentConfig === 'function') {
                    await manager.saveCurrentConfig();
                }
                return;
            }
            const live2dManager = getAvatarManager('live2d');
            if (live2dManager && typeof live2dManager._savePositionAfterInteraction === 'function') {
                await live2dManager._savePositionAfterInteraction({ isCurrentSettlement });
            }
        } catch (error) {
            console.warn('[App] 保存回来后的模型位置失败:', error);
        }
    }

    rt.settleReturnedModelBounds = async function settleReturnedModelBounds(shouldSaveWhenUnchanged, options = {}) {
        const isCurrentSettlement = () => {
            if (typeof options.isCurrentSettlement === 'function' && !options.isCurrentSettlement()) return false;
            if (isAnyAvatarGoodbyeClicked()) return false;
            if (rt.multiWindowReturnBallDragState?.isDragging) return false;
            if (rt.isNativeReturnBallViewportSize?.(window.innerWidth, window.innerHeight)) return false;
            const restoreBounds = rt.getPendingModelViewportRestoreBounds?.();
            return !restoreBounds || rt.isModelViewportRestored(restoreBounds);
        };
        if (!isCurrentSettlement()) return;
        // showCurrentModel 会恢复容器和 canvas；等布局提交后再读边界，避免拿到隐藏态尺寸。
        await waitForModelReturnEnterToSettle();
        if (!isCurrentSettlement()) return;
        await rt.waitForAnimationFrames(2);
        if (!isCurrentSettlement()) return;

        let activeModelType = null;
        try {
            const mmdManager = getAvatarManager('mmd');
            if (mmdManager && mmdManager.currentModel && isModelContainerVisible('mmd-container')) {
                activeModelType = 'mmd';
                const interaction = mmdManager.interaction;
                if (interaction && typeof interaction._snapModelIntoScreen === 'function') {
                    const snapped = await interaction._snapModelIntoScreen({ animate: true, isCurrentSettlement });
                    if (!snapped && shouldSaveWhenUnchanged) {
                        await saveReturnModelPosition('mmd', isCurrentSettlement);
                    }
                } else if (shouldSaveWhenUnchanged) {
                    await saveReturnModelPosition('mmd', isCurrentSettlement);
                }
                return;
            }

            const vrmManager = getAvatarManager('vrm');
            if (vrmManager && vrmManager.currentModel && isModelContainerVisible('vrm-container')) {
                activeModelType = 'vrm';
                const interaction = vrmManager.interaction;
                if (interaction && typeof interaction._snapModelIntoScreen === 'function') {
                    const snapped = await interaction._snapModelIntoScreen({ animate: true, isCurrentSettlement });
                    if (snapped) {
                        // VRM 的回弹方法只负责动画，最终位置需要由外层保存。
                        await saveReturnModelPosition('vrm', isCurrentSettlement);
                    } else if (shouldSaveWhenUnchanged) {
                        await saveReturnModelPosition('vrm', isCurrentSettlement);
                    }
                } else if (shouldSaveWhenUnchanged) {
                    await saveReturnModelPosition('vrm', isCurrentSettlement);
                }
                return;
            }

            if ((window.lanlan_config?.model_type || '').toLowerCase() === 'pngtuber'
                && getPngtuberManager()
                && isModelContainerVisible('pngtuber-container')) {
                activeModelType = 'pngtuber';
                const snapped = await snapPngtuberIntoScreen(isCurrentSettlement);
                if (snapped || shouldSaveWhenUnchanged) {
                    await saveReturnModelPosition('pngtuber', isCurrentSettlement);
                }
                return;
            }

            const live2dManager = getAvatarManager('live2d');
            if (live2dManager && isModelContainerVisible('live2d-container')) {
                activeModelType = 'live2d';
                const liveModel = typeof live2dManager.getCurrentModel === 'function'
                    ? live2dManager.getCurrentModel() : null;
                if (liveModel && !liveModel.destroyed && typeof live2dManager._checkAndPerformSnap === 'function') {
                    const snapped = await live2dManager._checkAndPerformSnap(liveModel, { allowWhenNotReady: true, isCurrentSettlement });
                    if (!snapped && shouldSaveWhenUnchanged) {
                        await saveReturnModelPosition('live2d', isCurrentSettlement);
                    }
                } else if (shouldSaveWhenUnchanged) {
                    await saveReturnModelPosition('live2d', isCurrentSettlement);
                }
            }
        } catch (error) {
            console.warn('[App] 回来后的边界回弹计算失败:', error);
            if (shouldSaveWhenUnchanged && activeModelType) {
                await saveReturnModelPosition(activeModelType, isCurrentSettlement);
            }
        }
    }

    function cancelReturnBallReveal(container: any) {
        if (!container) return;
        const revealFrameId = container.__nekoReturnBallRevealFrame;
        if (typeof revealFrameId === 'number') {
            cancelAnimationFrame(revealFrameId);
        }
        container.__nekoReturnBallRevealFrame = null;
    }

    rt.restoreSavedReturnBallStyle = function restoreSavedReturnBallStyle(container, state) {
        if (!container) return false;
        const dragState = state ||
            (rt.multiWindowReturnBallDragState && rt.multiWindowReturnBallDragState.container === container
                ? rt.multiWindowReturnBallDragState
                : null);
        const savedStyle = dragState && dragState.savedBallStyle;
        if (!savedStyle) return false;

        container.style.left = savedStyle.left;
        container.style.top = savedStyle.top;
        container.style.right = savedStyle.right;
        container.style.bottom = savedStyle.bottom;
        container.style.transform = savedStyle.transform;
        container.style.opacity = savedStyle.opacity;
        container.style.visibility = savedStyle.visibility;
        container.style.transition = savedStyle.transition;
        container.style.willChange = savedStyle.willChange;
        container.style.removeProperty('--neko-ball-drag-size');
        dragState.savedBallStyle = null;
        return true;
    }

    function buildNekoModelCatTransitionAssetUrl(playbackToken = '') {
        const params = [];
        if (rt.NEKO_MODEL_CAT_TRANSITION_VERSION) {
            params.push(`v=${encodeURIComponent(rt.NEKO_MODEL_CAT_TRANSITION_VERSION)}`);
        }
        if (playbackToken) {
            params.push(`play=${encodeURIComponent(String(playbackToken))}`);
        }
        if (!params.length) {
            return rt.NEKO_MODEL_CAT_TRANSITION_ASSET;
        }
        const separator = rt.NEKO_MODEL_CAT_TRANSITION_ASSET.includes('?') ? '&' : '?';
        return `${rt.NEKO_MODEL_CAT_TRANSITION_ASSET}${separator}${params.join('&')}`;
    }

    function buildNekoModelCatRevealPlaybackUrl(src: any, playbackToken: any) {
        if (!src) return '';
        try {
            const url = new URL(src, window.location.href);
            if (!/\/static\/assets\/cat-resources\/appearance\/.+\.(?:gif|webp)$/i.test(url.pathname)) {
                return src;
            }
            url.searchParams.set('reveal', String(playbackToken));
            return url.href;
        } catch (_) {
            return src;
        }
    }

    // Chromium shares an animated-image timeline across elements using the same
    // URL, so a restart needs a URL that no other return-button art (including
    // this one, or a hidden button of another model) is showing right now.
    // Pick the smallest free token instead of counting up: an ever-new URL
    // misses the immutable HTTP cache (re-downloading a multi-MB cat animation
    // on every reveal) and leaves one more decoded image in the memory cache
    // each time. With one button this alternates between reveal=1 and reveal=2.
    function nextNekoModelCatRevealPlaybackUrl(src: any) {
        const resolve = (value: any) => {
            try {
                return new URL(value, window.location.href).href;
            } catch (_) {
                return value;
            }
        };
        const inUse = new Set();
        document.querySelectorAll('img.neko-idle-return-art').forEach((img) => {
            const value = img.getAttribute('src');
            if (value) inUse.add(resolve(value));
        });
        // Among inUse.size + 1 tokens at least one is free.
        for (let token = 1; token <= inUse.size + 1; token += 1) {
            const candidate = buildNekoModelCatRevealPlaybackUrl(src, token);
            if (!inUse.has(resolve(candidate))) return candidate;
        }
        // Not a cat-resource animation: buildNekoModelCatRevealPlaybackUrl
        // leaves it unchanged, so restart it in place as before.
        return src;
    }

    rt.restartNekoModelCatRevealArt = function restartNekoModelCatRevealArt(container) {
        const art = container && typeof container.querySelector === 'function'
            ? container.querySelector('.neko-idle-return-art:not(.neko-idle-return-art-next)')
            : null;
        if (!art) return false;
        const currentSrc = art.getAttribute('src') || art.currentSrc || '';
        if (!currentSrc) return false;
        const nextSrc = nextNekoModelCatRevealPlaybackUrl(currentSrc);
        art.__nekoIdleGifPlaybackToken = (art.__nekoIdleGifPlaybackToken || 0) + 1;
        art.__nekoIdleHoverToken = (art.__nekoIdleHoverToken || 0) + 1;
        art.removeAttribute('src');
        void art.offsetWidth;
        art.src = nextSrc || currentSrc;
        return true;
    }

    function normalizeNekoScreenRect(rect: any) {
        if (!rect) return null;
        const readFinite = (value: any) => (
            value !== null && value !== undefined && Number.isFinite(Number(value))
                ? Number(value)
                : NaN
        );
        const normalizedLeft = readFinite(rect.left);
        const normalizedTop = readFinite(rect.top);
        const left = Number.isFinite(normalizedLeft) ? normalizedLeft : readFinite(rect.x);
        const top = Number.isFinite(normalizedTop) ? normalizedTop : readFinite(rect.y);
        const width = Number(rect.width);
        const height = Number(rect.height);
        const normalizedRight = readFinite(rect.right);
        const normalizedBottom = readFinite(rect.bottom);
        const right = Number.isFinite(normalizedRight) ? normalizedRight : left + width;
        const bottom = Number.isFinite(normalizedBottom) ? normalizedBottom : top + height;
        const normalizedWidth = Number.isFinite(width) && width > 0 ? width : right - left;
        const normalizedHeight = Number.isFinite(height) && height > 0 ? height : bottom - top;
        if (![left, top, normalizedWidth, normalizedHeight].every(Number.isFinite)) return null;
        if (normalizedWidth <= 1 || normalizedHeight <= 1) return null;
        return {
            left: left,
            top: top,
            right: left + normalizedWidth,
            bottom: top + normalizedHeight,
            width: normalizedWidth,
            height: normalizedHeight
        };
    }

    rt.toNekoVirtualTransitionRect = function toNekoVirtualTransitionRect(rect) {
        const normalizedRect = normalizeNekoScreenRect(rect);
        if (!normalizedRect) return null;
        try {
            const cropApi = window.__nekoNiriPetPhysicalCrop;
            if (!cropApi || typeof cropApi.toVirtualRect !== 'function') {
                return normalizedRect;
            }
            const virtualRect = cropApi.toVirtualRect({
                x: normalizedRect.left,
                y: normalizedRect.top,
                width: normalizedRect.width,
                height: normalizedRect.height
            });
            return normalizeNekoScreenRect(virtualRect) || normalizedRect;
        } catch (_) {
            return normalizedRect;
        }
    };

    // `coordinateSpace` describes the source space of `rect`: virtual input is
    // already aligned, while client input must be projected into virtual space.
    function getNekoTransitionRect(rect: any, coordinateSpace = 'client') {
        return coordinateSpace === 'virtual'
            ? normalizeNekoScreenRect(rect)
            : rt.toNekoVirtualTransitionRect(rect);
    }

    function getNekoTransitionVirtualViewportSize() {
        try {
            const cropApi = window.__nekoNiriPetPhysicalCrop;
            const cropState = cropApi && typeof cropApi.getState === 'function'
                ? cropApi.getState()
                : null;
            const virtualBounds = cropState && cropState.enabled === true
                ? cropState.virtualBounds
                : null;
            const width = Number(virtualBounds && virtualBounds.width);
            const height = Number(virtualBounds && virtualBounds.height);
            if (Number.isFinite(width) && width > 0 && Number.isFinite(height) && height > 0) {
                return { width, height };
            }
        } catch (_) {}
        return {
            width: Math.max(1, Number(window.innerWidth) || 1),
            height: Math.max(1, Number(window.innerHeight) || 1)
        };
    }

    function getModelRectFromManager(manager: any, options: Record<string, any> = {}) {
        if (!manager) return null;
        const screenBoundsSpace = options.screenBoundsSpace || 'client';
        const modelBoundsSpace = options.modelBoundsSpace || screenBoundsSpace;
        if (typeof manager.getModelScreenBounds === 'function') {
            try {
                const rect = getNekoTransitionRect(
                    manager.getModelScreenBounds(),
                    screenBoundsSpace
                );
                if (rect) return rect;
            } catch (_) {}
        }

        if (manager.image && typeof manager.image.getBoundingClientRect === 'function') {
            try {
                // DOMRect is always relative to the physically cropped renderer
                // viewport, regardless of the manager's own coordinate contract.
                const rect = rt.toNekoVirtualTransitionRect(manager.image.getBoundingClientRect());
                if (rect) return rect;
            } catch (_) {}
        }

        const model = typeof manager.getCurrentModel === 'function'
            ? manager.getCurrentModel()
            : manager.currentModel;
        if (model && typeof model.getBounds === 'function') {
            try {
                const rect = getNekoTransitionRect(model.getBounds(), modelBoundsSpace);
                if (rect) return rect;
            } catch (_) {}
        }
        return null;
    }

    function isModelContainerActive(containerId: string) {
        const container = document.getElementById(containerId);
        if (!container) return false;
        return container.style.display !== 'none' && !container.classList.contains('hidden');
    }

    rt.getActiveModelTransitionRect = function getActiveModelTransitionRect() {
        const isPngtuberModelActive = (window.lanlan_config?.model_type || '').toLowerCase() === 'pngtuber'
            && isModelContainerActive('pngtuber-container');
        const candidates = [
            {
                active: isPngtuberModelActive,
                manager: getAvatarManager('pngtuber'),
                screenBoundsSpace: 'client',
                modelBoundsSpace: 'client'
            },
            {
                active: isModelContainerActive('mmd-container'),
                manager: getAvatarManager('mmd'),
                screenBoundsSpace: 'client',
                modelBoundsSpace: 'client'
            },
            {
                active: isModelContainerActive('vrm-container'),
                manager: getAvatarManager('vrm'),
                screenBoundsSpace: 'client',
                modelBoundsSpace: 'client'
            },
            {
                active: true,
                manager: getAvatarManager('live2d'),
                // PIXI getBounds/getModelScreenBounds are measured in the
                // virtual renderer canvas. Converting them as DOM client rects
                // applies the Niri crop offset twice.
                screenBoundsSpace: 'virtual',
                modelBoundsSpace: 'virtual'
            }
        ];

        for (const candidate of candidates) {
            if (!candidate.active) continue;
            const rect = getModelRectFromManager(candidate.manager, candidate);
            if (rect) return rect;
        }
        return null;
    }

    function setModelExitTransformOrigin(container: any, rect: any) {
        if (!container || !rect) return;
        const normalizedRect = normalizeNekoScreenRect(rect);
        if (!normalizedRect) return;
        const originX = normalizedRect.left + normalizedRect.width / 2;
        const originY = normalizedRect.top + normalizedRect.height / 2;
        container.style.setProperty('--neko-model-exit-origin-x', `${Math.round(originX)}px`);
        container.style.setProperty('--neko-model-exit-origin-y', `${Math.round(originY)}px`);
    }

    function getNekoTransitionNowMs() {
        try {
            return window.performance && typeof window.performance.now === 'function'
                ? window.performance.now()
                : Date.now();
        } catch (_) {
            return Date.now();
        }
    }

    function getModelCatTransitionScaleTransform() {
        return `scale(${rt.NEKO_MODEL_CAT_TRANSITION_MODEL_SCALE}) translateZ(0)`;
    }

    function applyNekoTransitionMask(element: any) {
        if (!element || !element.style) return;
        Object.assign(element.style, {
            maskImage: rt.NEKO_MODEL_CAT_TRANSITION_EDGE_MASK,
            maskRepeat: 'no-repeat',
            maskPosition: 'center',
            maskSize: '100% 100%',
        });
        element.style.webkitMaskImage = rt.NEKO_MODEL_CAT_TRANSITION_EDGE_MASK;
        element.style.webkitMaskRepeat = 'no-repeat';
        element.style.webkitMaskPosition = 'center';
        element.style.webkitMaskSize = '100% 100%';
        element.style.setProperty('-webkit-mask-image', rt.NEKO_MODEL_CAT_TRANSITION_EDGE_MASK);
        element.style.setProperty('-webkit-mask-repeat', 'no-repeat');
        element.style.setProperty('-webkit-mask-position', 'center');
        element.style.setProperty('-webkit-mask-size', '100% 100%');
    }

    rt.prepareModelReturnContainer = function prepareModelReturnContainer(container, rect, options = {}) {
        if (!container) return false;
        const hasReturnRect = !!rect;
        container.style.transition = 'none';
        if (options.removeHidden !== false) {
            container.classList.remove('hidden');
        }
        container.classList.remove('minimized');
        container.removeAttribute('data-neko-model-goodbye-exiting');
        container.style.visibility = 'visible';
        container.style.display = options.display || 'block';
        container.style.opacity = hasReturnRect ? '0' : '1';
        container.style.transform = hasReturnRect ? getModelCatTransitionScaleTransform() : 'none';
        if (options.clearPointerEvents) {
            if (!rt.keepAvatarRootContainerPassthrough(container)) {
                if (typeof rt.setGoodbyePointerBlocked === 'function') {
                    rt.setGoodbyePointerBlocked(container, false, { clearLegacyInlineNone: true });
                } else {
                    container.style.removeProperty('pointer-events');
                }
            } else if (typeof rt.setGoodbyePointerBlocked === 'function') {
                rt.setGoodbyePointerBlocked(container, false);
            }
        }
        return true;
    }

    function applyModelGoodbyeVisualFade(container: any, options: Record<string, any> = {}) {
        const visualLayer = container && typeof container.querySelector === 'function'
            ? container.querySelector('canvas')
            : null;
        if (!visualLayer) return false;
        visualLayer.style.transition = rt.NEKO_MODEL_GOODBYE_VISUAL_FADE_TRANSITION;
        if (options.restart !== false) {
            visualLayer.style.opacity = '1';
            void visualLayer.offsetWidth;
        }
        visualLayer.style.opacity = '0';
        return true;
    }

    rt.playModelGoodbyeExit = function playModelGoodbyeExit(container, rect) {
        if (!container) return;
        if (!rt.shouldAnimateModelCatTransition()) {
            container.style.transition = 'none';
            container.style.opacity = '0';
            container.style.visibility = 'hidden';
            container.style.transform = 'none';
            container.classList.add('minimized');
            return;
        }
        if (container.getAttribute('data-neko-model-goodbye-exiting') === 'true') {
            applyModelGoodbyeVisualFade(container, { restart: false });
            return;
        }
        setModelExitTransformOrigin(container, rect);
        container.setAttribute('data-neko-model-goodbye-exiting', 'true');
        container.classList.remove('minimized');
        container.style.removeProperty('visibility');
        container.style.removeProperty('display');
        container.style.removeProperty('transition');
        container.style.removeProperty('opacity');
        container.style.removeProperty('transform');
        void container.offsetWidth;
        container.classList.add('minimized');
        applyModelGoodbyeVisualFade(container, { restart: true });
    }

    rt.consumeModelReturnEnterRect = function consumeModelReturnEnterRect() {
        const rect = normalizeNekoScreenRect(window._nekoModelReturnEnterRect);
        window._nekoModelReturnEnterRect = null;
        return rect;
    }

    rt.playModelReturnEnter = function playModelReturnEnter(container, rect) {
        if (!container) return false;
        if (!rt.shouldAnimateModelCatTransition()) {
            rt.cancelModelReturnEnter('replaced');
            const enterPromise = startModelReturnEnterWait(container);
            container.style.transition = 'none';
            container.style.opacity = '0';
            container.style.transform = 'none';
            container.setAttribute('data-neko-model-form-pending', 'true');
            rt.prepareModelCatForm('model').then(() => {
                if (window._nekoModelReturnEnterPromise !== enterPromise) return;
                if (container.isConnected) {
                    // 教程保活等清理可能移除内联 transition；揭示前重新禁止淡入。
                    container.style.transition = 'none';
                    container.style.removeProperty('opacity');
                }
                resolveModelReturnEnter('power-save');
                if (container.isConnected) {
                    // 先提交无动画的最终样式，再交还 hover/锁定淡化等既有 CSS。
                    void container.offsetWidth;
                    container.style.removeProperty('transition');
                    container.style.removeProperty('transform');
                }
            });
            return true;
        }
        if (!rect) return false;
        setModelExitTransformOrigin(container, rect);
        rt.cancelModelReturnEnter('replaced');
        const enterPromise = startModelReturnEnterWait(container);

        container.style.transition = 'none';
        container.style.opacity = '0';
        container.style.transform = getModelCatTransitionScaleTransform();
        void container.offsetWidth;

        requestAnimationFrame(() => {
            if (window._nekoModelReturnEnterPromise !== enterPromise) return;
            if (!container || !container.isConnected) {
                resolveModelReturnEnter('disconnected-before-raf');
                return;
            }
            container.style.transition = rt.NEKO_MODEL_RETURN_ENTER_TRANSITION;
            container.style.opacity = '1';
            container.style.transform = 'scale(1) translateZ(0)';
            window._nekoModelReturnEnterTimer = setTimeout(() => {
                if (window._nekoModelReturnEnterPromise !== enterPromise) return;
                if (container && container.isConnected) {
                    container.style.removeProperty('transition');
                    container.style.removeProperty('opacity');
                    container.style.removeProperty('transform');
                }
                window._nekoModelReturnEnterTimer = null;
                resolveModelReturnEnter('cleanup');
            }, rt.NEKO_MODEL_RETURN_ENTER_CLEANUP_MS);
        });
        return true;
    }

    function mergeNekoTransitionAnchorRect(anchorRect: any, coverRect: any) {
        const anchor = normalizeNekoScreenRect(anchorRect);
        const cover = normalizeNekoScreenRect(coverRect);
        if (!anchor || !cover) return anchor || cover || null;
        return {
            left: anchor.left + anchor.width / 2 - cover.width / 2,
            top: anchor.top + anchor.height / 2 - cover.height / 2,
            right: anchor.left + anchor.width / 2 + cover.width / 2,
            bottom: anchor.top + anchor.height / 2 + cover.height / 2,
            width: cover.width,
            height: cover.height
        };
    }

    function normalizeNekoTransitionRect(anchorRect: any, container: any, coverRect: any) {
        let rect = anchorRect || null;
        if (!rect && container && typeof container.getBoundingClientRect === 'function') {
            try {
                rect = container.getBoundingClientRect();
            } catch (_) {
                rect = null;
            }
        }
        rect = mergeNekoTransitionAnchorRect(rect, coverRect);

        const width = Math.max(1, Number(rect && rect.width) || 0);
        const height = Math.max(1, Number(rect && rect.height) || 0);
        const centerX = Number.isFinite(Number(rect && rect.left))
            ? Number(rect.left) + width / 2
            : window.innerWidth - 80;
        const centerY = Number.isFinite(Number(rect && rect.top))
            ? Number(rect.top) + height / 2
            : window.innerHeight - 160;
        const basis = Math.max(width, height, rt.NEKO_MODEL_CAT_TRANSITION_MIN_SIZE);
        const size = Math.max(
            rt.NEKO_MODEL_CAT_TRANSITION_MIN_SIZE,
            Math.min(rt.NEKO_MODEL_CAT_TRANSITION_MAX_SIZE, Math.round(basis * rt.NEKO_MODEL_CAT_TRANSITION_SIZE_FACTOR))
        );

        return {
            left: Math.round(centerX - size / 2),
            top: Math.round(centerY - size / 2),
            width: size,
            height: size,
        };
    }

    function clearNekoModelCatTransitionOverlay(keepToken = '') {
        document.querySelectorAll('#neko-model-cat-transition').forEach((existing) => {
            if (keepToken && existing.getAttribute('data-neko-model-cat-transition-token') === String(keepToken)) {
                return;
            }
            if (existing.parentNode) {
                existing.parentNode.removeChild(existing);
            }
        });
    }

    function getNekoModelCatOverlayVisibleMs() {
        return Math.max(0, rt.NEKO_MODEL_CAT_TRANSITION_DURATION_MS - rt.NEKO_MODEL_CAT_TRANSITION_LOOP_GUARD_MS);
    }

    function getNekoModelCatSettleMs(direction: any) {
        return direction === 'cat-to-model'
            ? Math.max(rt.NEKO_MODEL_CAT_TRANSITION_DURATION_MS, rt.NEKO_MODEL_CAT_TO_MODEL_LOCK_MS)
            : rt.NEKO_MODEL_CAT_TRANSITION_DURATION_MS;
    }

    function createNekoModelCatTransitionOverlay(rect: any, direction: any, token: any) {
        const overlay = document.createElement('div');
        overlay.id = 'neko-model-cat-transition';
        overlay.setAttribute('data-neko-model-cat-transition-direction', direction);
        overlay.setAttribute('data-neko-model-cat-transition-token', String(token || ''));
        Object.assign(overlay.style, {
            position: 'fixed',
            left: `${rect.left}px`,
            top: `${rect.top}px`,
            width: `${rect.width}px`,
            height: `${rect.height}px`,
            zIndex: '100080',
            pointerEvents: 'none',
            overflow: 'hidden',
            borderRadius: '50%',
            opacity: '1',
            transform: 'translateZ(0)',
            willChange: 'opacity, transform',
        });
        applyNekoTransitionMask(overlay);

        const image = document.createElement('img');
        image.alt = '';
        image.draggable = false;
        Object.assign(image.style, {
            width: '100%',
            height: '100%',
            display: 'block',
            objectFit: 'contain',
            objectPosition: 'center',
            pointerEvents: 'none',
            userSelect: 'none',
        });
        applyNekoTransitionMask(image);
        overlay.appendChild(image);
        return { overlay, image };
    }

    rt.isNekoModelCatTransitionActive = function isNekoModelCatTransitionActive(direction = '') {
        if (!rt.nekoModelCatTransitionActive) return false;
        if (!direction) return true;
        return rt.nekoModelCatTransitionActive.direction === direction;
    }

    rt.reserveNekoModelCatTransition = function reserveNekoModelCatTransition(direction) {
        if (rt.nekoModelCatTransitionActive) return null;
        const token = ++rt.nekoModelCatTransitionToken;
        rt.nekoModelCatTransitionActive = {
            token,
            direction: direction || 'model-to-cat',
            reserved: true,
            promise: null
        };
        return token;
    }

    rt.releaseNekoModelCatTransition = function releaseNekoModelCatTransition(token) {
        if (rt.nekoModelCatTransitionActive && rt.nekoModelCatTransitionActive.token === token) {
            rt.nekoModelCatTransitionActive = null;
            window.dispatchEvent(new CustomEvent('neko:model-transition-end'));
        }
    }

    function isNekoModelCatTransitionTokenCurrent(token: any) {
        return !!(
            rt.nekoModelCatTransitionActive &&
            rt.nekoModelCatTransitionActive.token === token
        );
    }

    function shouldBlockCatToModelTransitionForModelViewport(direction: any) {
        if (direction !== 'cat-to-model') return false;
        const restoreBounds = rt.getPendingModelViewportRestoreBounds();
        if (restoreBounds && !rt.isModelViewportRestored(restoreBounds)) {
            return true;
        }
        const blockRawShrink = rt.isNativeReturnBallViewportSize(window.innerWidth, window.innerHeight);
        return blockRawShrink;
    }

    rt.playNekoModelCatTransition = function playNekoModelCatTransition(options = {}) {
        const container = options.container || null;
        const anchorRect = options.anchorRect || null;
        const coverRect = options.coverRect || null;
        const direction = options.direction || 'model-to-cat';
        const transitionToken = options.transitionToken || null;
        const onBeforeOverlayCleanup = typeof options.onBeforeOverlayCleanup === 'function'
            ? options.onBeforeOverlayCleanup
            : null;
        const beforeOverlayCleanupMs = Number.isFinite(Number(options.beforeOverlayCleanupMs))
            ? Math.max(0, Number(options.beforeOverlayCleanupMs))
            : rt.NEKO_MODEL_CAT_REVEAL_BEFORE_SMOKE_HIDE_MS;
        let token = transitionToken;
        if (shouldBlockCatToModelTransitionForModelViewport(direction)) {
            return Promise.resolve({
                blocked: true,
                direction,
                reason: 'model-viewport-not-restored'
            });
        }
        if (rt.nekoModelCatTransitionActive) {
            const ownsActiveTransition = transitionToken &&
                rt.nekoModelCatTransitionActive.token === transitionToken &&
                rt.nekoModelCatTransitionActive.direction === direction;
            if (!ownsActiveTransition) {
                return Promise.resolve({
                    blocked: true,
                    direction: rt.nekoModelCatTransitionActive.direction
                });
            }
        } else {
            token = rt.reserveNekoModelCatTransition(direction);
        }
        if (!token) {
            return Promise.resolve({
                blocked: true,
                direction: rt.nekoModelCatTransitionActive ? rt.nekoModelCatTransitionActive.direction : direction
            });
        }
        if (!rt.shouldAnimateModelCatTransition()) {
            if (container && direction === 'cat-to-model') {
                container.style.transition = 'none';
                container.style.opacity = '0';
                container.style.visibility = 'hidden';
                container.style.pointerEvents = 'none';
            }
            const ready = direction === 'model-to-cat' ? rt.prepareModelCatForm('cat') : Promise.resolve();
            return ready.then(() => {
                if (isNekoModelCatTransitionTokenCurrent(token) && onBeforeOverlayCleanup) {
                    try { onBeforeOverlayCleanup(); } catch (error) {
                        console.warn('[App] model/cat transition cleanup failed:', error);
                    }
                }
                return { completed: true, direction, animationSkipped: true };
            }).finally(() => {
                if (container && direction === 'cat-to-model' && isNekoModelCatTransitionTokenCurrent(token)) {
                    // 等统一 hide/reveal 恢复可见性，避免透明子按钮仍可点击或拖拽。
                    container.style.removeProperty('opacity');
                    container.style.removeProperty('transition');
                }
                rt.releaseNekoModelCatTransition(token);
            });
        }
        const rect = normalizeNekoTransitionRect(anchorRect, container, coverRect);
        const src = buildNekoModelCatTransitionAssetUrl(token);

        if (container) {
            container.setAttribute('data-neko-model-cat-transitioning', direction);
            container.style.pointerEvents = 'none';
            if (direction === 'cat-to-model') {
                container.style.opacity = '0';
                container.style.visibility = 'hidden';
            }
        }

        clearNekoModelCatTransitionOverlay(token);
        const { overlay, image } = createNekoModelCatTransitionOverlay(rect, direction, token);
        let playbackStartedAt = getNekoTransitionNowMs();
        let overlayCleanupTimer: any = null;
        let beforeOverlayCleanupTimer: any = null;
        let finishTimer: any = null;
        let imageLoadFallbackTimer: any = null;
        let didImageLoad = false;
        let didStartPlayback = false;
        let didSchedulePlayback = false;
        let didCallBeforeOverlayCleanup = false;
        let didCleanupOverlay = false;
        let didFinish = false;
        const isCurrentTransition = () => isNekoModelCatTransitionTokenCurrent(token);
        const runBeforeOverlayCleanup = () => {
            if (!isCurrentTransition()) return;
            if (didFinish || didCallBeforeOverlayCleanup || !onBeforeOverlayCleanup) return;
            didCallBeforeOverlayCleanup = true;
            try {
                onBeforeOverlayCleanup();
            } catch (error) {
                console.warn('[App] model/cat transition before-overlay-cleanup callback failed:', error);
            }
        };
        const cleanupOverlay = () => {
            if (!isCurrentTransition()) return;
            if (didCleanupOverlay) return;
            didCleanupOverlay = true;
            if (overlay.parentNode) {
                overlay.parentNode.removeChild(overlay);
            }
        };
        const finishTransition = (resolve: (value: any) => void) => {
            if (didFinish) return;
            didFinish = true;
            if (imageLoadFallbackTimer) {
                clearTimeout(imageLoadFallbackTimer);
                imageLoadFallbackTimer = null;
            }
            if (isCurrentTransition()) {
                cleanupOverlay();
                if (container && container.isConnected) {
                    container.removeAttribute('data-neko-model-cat-transitioning');
                    if (direction === 'cat-to-model') {
                        container.style.removeProperty('visibility');
                    }
                }
                rt.releaseNekoModelCatTransition(token);
            }
            resolve({ completed: true, direction });
        };
        const scheduleTransitionTimers = (resolve: (value: any) => void) => {
            if (didFinish) return;
            if (didSchedulePlayback) return;
            didSchedulePlayback = true;
            if (imageLoadFallbackTimer) {
                clearTimeout(imageLoadFallbackTimer);
                imageLoadFallbackTimer = null;
            }
            if (overlayCleanupTimer) clearTimeout(overlayCleanupTimer);
            if (beforeOverlayCleanupTimer) clearTimeout(beforeOverlayCleanupTimer);
            if (finishTimer) clearTimeout(finishTimer);
            const elapsedMs = Math.max(0, getNekoTransitionNowMs() - playbackStartedAt);
            const visibleDurationMs = getNekoModelCatOverlayVisibleMs();
            const settleDurationMs = getNekoModelCatSettleMs(direction);
            const overlayRemainingMs = Math.max(0, visibleDurationMs - elapsedMs);
            const finishRemainingMs = Math.max(0, settleDurationMs - elapsedMs);
            if (onBeforeOverlayCleanup && didImageLoad && !didCallBeforeOverlayCleanup) {
                const revealRemainingMs = Math.max(0, overlayRemainingMs - beforeOverlayCleanupMs);
                beforeOverlayCleanupTimer = setTimeout(runBeforeOverlayCleanup, revealRemainingMs);
            }
            overlayCleanupTimer = setTimeout(cleanupOverlay, overlayRemainingMs);
            finishTimer = setTimeout(() => {
                finishTransition(resolve);
            }, finishRemainingMs);
        };
        const transitionPromise = new Promise((resolve) => {
            const ensureOverlayVisible = () => {
                if (!overlay.parentNode) {
                    document.body.appendChild(overlay);
                }
            };
            const startVisibleSmokePlayback = () => {
                if (didFinish || didStartPlayback) return;
                didStartPlayback = true;
                if (!isCurrentTransition()) return;
                image.src = src;
                playbackStartedAt = getNekoTransitionNowMs();
                ensureOverlayVisible();
            };
            const startTransitionPlayback = () => {
                if (didFinish || didSchedulePlayback) return;
                if (imageLoadFallbackTimer) {
                    clearTimeout(imageLoadFallbackTimer);
                    imageLoadFallbackTimer = null;
                }
                if (!isCurrentTransition()) {
                    finishTransition(resolve);
                    return;
                }
                startVisibleSmokePlayback();
                scheduleTransitionTimers(resolve);
            };
            const preloadImage = new Image();
            preloadImage.addEventListener('load', () => {
                didImageLoad = true;
                startTransitionPlayback();
            }, { once: true });
            preloadImage.addEventListener('error', () => {
                didImageLoad = true;
                startTransitionPlayback();
            }, { once: true });
            startVisibleSmokePlayback();
            preloadImage.src = src;
            imageLoadFallbackTimer = setTimeout(() => {
                didImageLoad = true;
                startTransitionPlayback();
            }, rt.NEKO_MODEL_CAT_TRANSITION_LOAD_FALLBACK_MS);
        });
        if (rt.nekoModelCatTransitionActive && rt.nekoModelCatTransitionActive.token === token) {
            rt.nekoModelCatTransitionActive.promise = transitionPromise;
            rt.nekoModelCatTransitionActive.reserved = false;
        }
        return transitionPromise;
    }

    window.isNekoModelCatTransitionActive = rt.isNekoModelCatTransitionActive;
    window.playNekoModelCatTransition = rt.playNekoModelCatTransition;

    function getNekoGoodbyeIdleAppearance() {
        return rt.normalizeNekoGoodbyeIdleAppearance(window.__nekoGoodbyeIdleAppearance || rt.nekoGoodbyeIdleAppearance);
    }

    window.getNekoGoodbyeIdleAppearance = getNekoGoodbyeIdleAppearance;

    function getReturnButtonElement(container: any) {
        return container && typeof container.querySelector === 'function'
            ? container.querySelector('.neko-idle-return-btn')
            : null;
    }

    function getReturnButtonArtElement(container: any) {
        return container && typeof container.querySelector === 'function'
            ? container.querySelector('.neko-idle-return-art:not(.neko-idle-return-art-next)')
            : null;
    }

    rt.getReturnButtonAppearance = function getReturnButtonAppearance(container) {
        const button = getReturnButtonElement(container);
        const raw = (container && container.getAttribute(rt.NEKO_GOODBYE_IDLE_APPEARANCE_ATTR)) ||
            (button && button.getAttribute(rt.NEKO_GOODBYE_IDLE_APPEARANCE_ATTR)) ||
            getNekoGoodbyeIdleAppearance();
        return rt.normalizeNekoGoodbyeIdleAppearance(raw);
    }

    function getCurrentNekoIdleReturnTier() {
        try {
            if (window.nekoAutoGoodbye && typeof window.nekoAutoGoodbye.getState === 'function') {
                const state = window.nekoAutoGoodbye.getState();
                const tier = state && state.visualTier;
                return (tier === 'cat2' || tier === 'cat3' || tier === 'none') ? tier : 'cat1';
            }
        } catch (_) {}
        return 'cat1';
    }

    function normalizeRestorableNekoIdleReturnTier(tier: any) {
        return (tier === 'cat1' || tier === 'cat2' || tier === 'cat3') ? tier : '';
    }

    function getRestorableNekoIdleReturnTier(fallbackTier = '') {
        const currentTier = normalizeRestorableNekoIdleReturnTier(getCurrentNekoIdleReturnTier());
        return currentTier || normalizeRestorableNekoIdleReturnTier(fallbackTier) || 'cat1';
    }

    function clearReturnButtonBallOnlyVisualState(container: any) {
        const button = getReturnButtonElement(container);
        if (!button || !button.classList) return;
        const visualActionClassNames = [
            'is-cat1-visual-action',
            'is-cat1-happy',
            'is-cat1-touching',
            'is-cat1-cosplay-1'
        ];
        [
            'is-tier-transitioning',
            'is-thought-bubble-active',
            'is-thought-bubble-sleeping',
            'is-thought-bubble-popping',
            'is-cat1-facing-right',
            'is-cat1-walking',
            ...visualActionClassNames,
            'is-cat1-stretching',
            'is-cat1-playing',
            'is-cat1-eating',
            'is-cat1-hover-paused',
            'is-drag-action',
            'is-drag-action-pending'
        ].forEach((className) => button.classList.remove(className));
        if (container && container.classList) {
            visualActionClassNames.forEach((className) => container.classList.remove(className));
        }
        button.removeAttribute('data-neko-cat1-visual-action');
        button.removeAttribute('data-neko-cat1-visual-layout');
        if (typeof rt.clearNekoIdleCat1EdgePeek === 'function') {
            rt.clearNekoIdleCat1EdgePeek(container);
        }
    }

    function setGoodbyeIdleAppearanceAttributes(container: any, appearance: any) {
        const button = getReturnButtonElement(container);
        const nextAppearance = rt.normalizeNekoGoodbyeIdleAppearance(appearance);
        if (container) {
            container.setAttribute(rt.NEKO_GOODBYE_IDLE_APPEARANCE_ATTR, nextAppearance);
        }
        if (button) {
            button.setAttribute(rt.NEKO_GOODBYE_IDLE_APPEARANCE_ATTR, nextAppearance);
        }
    }

    rt.applyGoodbyeIdleAppearanceToReturnButton = function applyGoodbyeIdleAppearanceToReturnButton(container, appearance = getNekoGoodbyeIdleAppearance()) {
        if (!container) return;
        const nextAppearance = rt.normalizeNekoGoodbyeIdleAppearance(appearance);
        const button = getReturnButtonElement(container);
        const art = getReturnButtonArtElement(container);
        setGoodbyeIdleAppearanceAttributes(container, nextAppearance);

        if (nextAppearance === rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {
            clearReturnButtonBallOnlyVisualState(container);
            const previousTier = button
                ? normalizeRestorableNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'))
                : '';
            if (button) {
                button.dataset.nekoGoodbyeIdleCatTier = getRestorableNekoIdleReturnTier(
                    previousTier || button.dataset.nekoGoodbyeIdleCatTier
                );
                button.setAttribute('data-neko-idle-tier', 'none');
            }
            container.setAttribute('data-neko-idle-tier', 'none');
            if (art) {
                // avatar-ui-buttons 的监听器先运行，会预存该 tier 规范待机图的快照
                // （DOM src 此刻可能是一次性 GIF，不可信）；这里只在 avatar 侧
                // 未预存时兜底快照当前 src。tier 标签用按钮当时的真实 tier：
                // 标签为空（tier none）的快照在恢复时不回写
                const currentSrc = art.getAttribute('src') || art.currentSrc || '';
                if (currentSrc && currentSrc.indexOf(rt.NEKO_GOODBYE_IDLE_BALL_ASSET) === -1 && !art.dataset.nekoGoodbyeIdleCatSrc) {
                    art.dataset.nekoGoodbyeIdleCatSrc = currentSrc;
                    art.dataset.nekoGoodbyeIdleCatSrcTier = previousTier;
                }
                if ((art.getAttribute('src') || '') !== rt.NEKO_GOODBYE_IDLE_BALL_ASSET) {
                    art.src = rt.NEKO_GOODBYE_IDLE_BALL_ASSET;
                }
                art.setAttribute('data-neko-idle-tier', 'none');
                art.setAttribute('aria-hidden', 'true');
                if (art.__nekoIdleTransitionTimer) {
                    clearTimeout(art.__nekoIdleTransitionTimer);
                    art.__nekoIdleTransitionTimer = 0;
                }
                if (art.__nekoIdleHoverTimer) {
                    clearTimeout(art.__nekoIdleHoverTimer);
                    art.__nekoIdleHoverTimer = 0;
                }
                // 必须同时递增 token 并清掉 hover tier，否则挂起中的 gif 时长 promise
                // 仍能通过 token/tier 校验，把猫图写回来盖掉球图
                art.__nekoIdleHoverToken = (art.__nekoIdleHoverToken || 0) + 1;
                delete art.__nekoIdleHoverSrc;
                delete art.__nekoIdleHoverTier;
                delete art.__nekoIdleHoverStartedAt;
                delete art.__nekoIdleTransitionTo;
            }
            if (button && typeof button.querySelectorAll === 'function') {
                button.querySelectorAll('.neko-idle-return-art-next').forEach((nextArt: Element) => nextArt.remove());
            }
            return;
        }

        const restoredTier = getRestorableNekoIdleReturnTier(button && button.dataset.nekoGoodbyeIdleCatTier);
        if (button) {
            button.setAttribute('data-neko-idle-tier', restoredTier);
            delete button.dataset.nekoGoodbyeIdleCatTier;
        }
        container.setAttribute('data-neko-idle-tier', restoredTier);
        if (art && art.dataset.nekoGoodbyeIdleCatSrc) {
            // 快照的 tier 标签与恢复 tier 一致才回写；球形态期间 tier 推进过或
            // 快照来源不明时，保留 avatar 侧监听器已按当前 tier 重画的图
            const savedSrcTier = normalizeRestorableNekoIdleReturnTier(art.dataset.nekoGoodbyeIdleCatSrcTier);
            if (savedSrcTier && savedSrcTier === restoredTier) {
                art.src = art.dataset.nekoGoodbyeIdleCatSrc;
            }
            delete art.dataset.nekoGoodbyeIdleCatSrc;
            delete art.dataset.nekoGoodbyeIdleCatSrcTier;
        }
        if (art) {
            art.setAttribute('data-neko-idle-tier', restoredTier);
            art.removeAttribute('aria-hidden');
        }
    }

    function syncGoodbyeIdleAppearanceForReturnButtons(reason = 'goodbye-idle-appearance') {
        const appearance = getNekoGoodbyeIdleAppearance();
        document.querySelectorAll('[id$="-return-button-container"]').forEach((container) => {
            rt.applyGoodbyeIdleAppearanceToReturnButton(container, appearance);
        });
        rt.scheduleIdleReturnBallDesktopBridge(reason);
    }

    function resetReturnBallTemporaryStyle(container: any) {
        if (!container) return;
        container.style.removeProperty('opacity');
        container.style.removeProperty('visibility');
        container.style.removeProperty('transition');
        container.style.removeProperty('will-change');
        container.style.removeProperty('--neko-ball-drag-size');
        container.setAttribute('data-dragging', 'false');
    }

    rt.hideReturnBallContainer = function hideReturnBallContainer(container, reason = 'return-ball-hide') {
        if (!container) return;
        const button = container.querySelector && container.querySelector('.neko-idle-return-btn');
        [window.NekoDesktopWindowEdgePeek, window.NekoDesktopWindowTopEdgePerch].forEach((runner) => {
            if (runner && typeof runner.cancel === 'function') runner.cancel(button, { reason: reason || 'return-ball-hide' });
        });
        rt.clearNekoIdleCat1EdgePeek(container);
        cancelReturnBallReveal(container);
        rt.restoreSavedReturnBallStyle(container);
        resetReturnBallTemporaryStyle(container);
        container.removeAttribute('data-neko-return-visible');
        container.style.display = 'none';
        container.style.pointerEvents = 'none';
        container.style.removeProperty('visibility');
        rt.scheduleIdleReturnBallDesktopBridge(reason || 'return-ball-hide', container);
    }

    window.hideNekoReturnBallContainer = rt.hideReturnBallContainer;

    const NEKO_LIVE2D_PEEK_RETURN_EDGE_ANCHORS = [
        'left',
        'right',
        'top-left',
        'top-right',
        'bottom-left',
        'bottom-right'
    ];

    function clearLive2DPeekReturnBallEdgeAnchor(container: any) {
        if (!container) return;
        const button = getNekoIdleCat1EdgePeekButton(container);
        if (button && window.NekoEdgePeekController) window.NekoEdgePeekController.clear(button);
        container.removeAttribute('data-neko-live2d-peek-anchor');
        container.__nekoLive2DPeekEdgeAnchor = null;
    }

    function positionLive2DPeekReturnBallAtEdge(container: any, edgeAnchor: any) {
        if (!container || !edgeAnchor || edgeAnchor.kind !== 'live2d-edge-peek') return false;
        const edge = String(edgeAnchor.edge || edgeAnchor.side || '');
        if (!NEKO_LIVE2D_PEEK_RETURN_EDGE_ANCHORS.includes(edge)) return false;

        const width = Math.round(container.offsetWidth) || 64;
        const height = Math.round(container.offsetHeight) || 64;
        const virtualViewport = getNekoTransitionVirtualViewportSize();
        const viewportWidth = Math.max(width, virtualViewport.width);
        const viewportHeight = Math.max(height, virtualViewport.height);
        const hiddenX = width * 0.4;
        const hiddenY = height * 0.4;
        const ratio = Math.max(0, Math.min(1, Number(edgeAnchor.edgeAnchorRatio) || 0.5));
        let left = Math.round((viewportWidth - width) / 2);
        let top = Math.round((viewportHeight - height) * ratio);

        if (edge.endsWith('left') || edge === 'left') left = Math.round(-hiddenX);
        if (edge.endsWith('right') || edge === 'right') left = Math.round(viewportWidth - width + hiddenX);
        if (edge.startsWith('top-')) top = Math.round(-hiddenY);
        if (edge.startsWith('bottom-')) top = Math.round(viewportHeight - height + hiddenY);

        container.setAttribute('data-neko-live2d-peek-anchor', edge);
        container.__nekoLive2DPeekEdgeAnchor = Object.assign({}, edgeAnchor, { edge });
        const button = getNekoIdleCat1EdgePeekButton(container);
        if (button && window.NekoEdgePeekController) {
            window.NekoEdgePeekController.begin({
                button, container, mode: 'live2d-edge-peek', edge, phase: 'peeking',
                releaseAnchor: () => clearLive2DPeekReturnBallEdgeAnchor(container)
            });
        }
        container.style.left = `${left}px`;
        container.style.top = `${top}px`;
        container.style.right = '';
        container.style.bottom = '';
        container.style.transform = 'none';
        return true;
    }

    function positionReturnBallContainer(container: any, anchorRect: any, edgeAnchor: any = null) {
        if (!container) return;

        container.style.left = '';
        container.style.top = '';
        container.style.right = '';
        container.style.bottom = '';
        container.style.transform = 'none';

        if (positionLive2DPeekReturnBallAtEdge(container, edgeAnchor)) return;
        clearLive2DPeekReturnBallEdgeAnchor(container);

        if (anchorRect) {
            const containerWidth = Math.round(container.offsetWidth) || 64;
            const containerHeight = Math.round(container.offsetHeight) || 64;
            const virtualViewport = getNekoTransitionVirtualViewportSize();
            const maxLeft = Math.max(0, virtualViewport.width - containerWidth);
            const maxTop = Math.max(0, virtualViewport.height - containerHeight);
            const left = Math.round(anchorRect.left + (anchorRect.width - containerWidth) / 2);
            const top = Math.round(anchorRect.top + (anchorRect.height - containerHeight) / 2);
            container.style.left = `${Math.max(0, Math.min(left, maxLeft))}px`;
            container.style.top = `${Math.max(0, Math.min(top, maxTop))}px`;
            return;
        }

        container.style.right = '16px';
        container.style.bottom = '116px';
    }

    rt.revealReturnBallContainer = function revealReturnBallContainer(container, reason = 'return-ball-revealed') {
        if (!container || container.style.display === 'none') return;
        container.__nekoReturnBallRevealFrame = null;
        container.removeAttribute('data-neko-model-cat-transitioning');
        container.style.visibility = 'visible';
        container.style.pointerEvents = 'auto';
        container.style.opacity = '1';
        container.style.transform = 'none';
        rt.scheduleIdleReturnBallDesktopBridge(reason, container);
    }

    rt.showReturnBallContainer = function showReturnBallContainer(container, anchorRect, options = {}) {
        if (!container) return null;

        cancelReturnBallReveal(container);
        rt.restoreSavedReturnBallStyle(container);
        resetReturnBallTemporaryStyle(container);
        container.setAttribute('data-neko-return-visible', 'true');
        container.style.display = 'flex';
        container.style.visibility = 'hidden';
        container.style.pointerEvents = 'none';
        rt.applyGoodbyeIdleAppearanceToReturnButton(container);
        positionReturnBallContainer(container, anchorRect, options.edgeAnchor);
        if (options.captureReturnOrigin) {
            // 记录限位后的虚拟坐标，且必须早于下面的入场 transform。
            // 模型放大后中心可能在屏幕外，不能把返回球自动限位当成拖拽。
            rt.savedGoodbyeReturnBallRect = rt.toNekoVirtualTransitionRect(container.getBoundingClientRect());
        }
        container.style.opacity = '0';
        container.style.transform = 'translate3d(0, 8px, 0) scale(0.94)';
        container.style.transition = 'opacity 325ms cubic-bezier(0.22, 1, 0.36, 1), transform 400ms cubic-bezier(0.22, 1, 0.36, 1)';
        if (!rt.shouldAnimateModelCatTransition()) {
            container.style.transition = 'none';
            container.style.transform = 'none';
        }
        container.style.willChange = 'opacity, transform';

        void container.offsetWidth;

        if (!options.deferReveal) {
            const revealFrameId = requestAnimationFrame(() => {
                if (container.__nekoReturnBallRevealFrame !== revealFrameId) return;
                rt.revealReturnBallContainer(container, 'return-ball-revealed');
            });
            container.__nekoReturnBallRevealFrame = revealFrameId;
            rt.scheduleIdleReturnBallDesktopBridge('return-ball-show', container);
        }
        return container;
    }

    rt.getVisibleIdleReturnBallContainer = function getVisibleIdleReturnBallContainer() {
        return document.querySelector('[id$="-return-button-container"][data-neko-return-visible="true"]');
    }

    function getIdleReturnBallScreenRect(container: any) {
        if (!container || typeof container.getBoundingClientRect !== 'function') return null;
        const rect = container.getBoundingClientRect();
        if (!rect || rect.width <= 0 || rect.height <= 0) return null;
        const screenLeft = Number.isFinite(window.screenX) ? window.screenX : 0;
        const screenTop = Number.isFinite(window.screenY) ? window.screenY : 0;
        return {
            left: Math.round(screenLeft + rect.left),
            top: Math.round(screenTop + rect.top),
            width: Math.round(rect.width),
            height: Math.round(rect.height),
            right: Math.round(screenLeft + rect.left + rect.width),
            bottom: Math.round(screenTop + rect.top + rect.height)
        };
    }

    rt.isIdleCat1PlaygroundActiveForReturnBallDesktopBridge = function isIdleCat1PlaygroundActiveForReturnBallDesktopBridge() {
        const buttons = document.querySelectorAll('.neko-idle-return-btn');
        for (let i = 0; i < buttons.length; i += 1) {
            const btn: any = buttons[i];
            const state = btn.__nekoIdleCat1PlaygroundDropState;
            if (state && state.active && !state.released) return true;
            if (btn.__nekoIdleCat1PlaygroundPendingEntry) return true;
        }
        return false;
    }

    function canPostIdleReturnBallDesktopState() {
        const body = document.body;
        return !(body && body.classList && body.classList.contains('electron-chat-window')) &&
            !rt.isIdleCat1PlaygroundActiveForReturnBallDesktopBridge();
    }

    function postIdleReturnBallDesktopState(reason: any, container?: any, overrideScreenRect?: any) {
        if (!canPostIdleReturnBallDesktopState()) return;
        const target = container || rt.getVisibleIdleReturnBallContainer();
        const visible = !!(target &&
            target.getAttribute('data-neko-return-visible') === 'true' &&
            target.style.display !== 'none' &&
            target.style.visibility !== 'hidden' &&
            target.style.opacity !== '0');
        const tier = visible
            ? (target.getAttribute('data-neko-idle-tier') || 'none')
            : 'none';
        const appearance = visible
            ? rt.getReturnButtonAppearance(target)
            : getNekoGoodbyeIdleAppearance();
        const screenRect = overrideScreenRect || (visible ? getIdleReturnBallScreenRect(target) : null);
        const payload = {
            action: 'idle_return_ball_state',
            source: 'pet-window',
            reason: reason || 'sync',
            visible: visible,
            tier: tier,
            appearance: appearance,
            screenRect: visible ? screenRect : null,
            lanlan_name: (window.lanlan_config && window.lanlan_config.lanlan_name) || '',
            timestamp: Date.now()
        };

        window.dispatchEvent(new CustomEvent('neko:idle-return-ball-state', { detail: payload }));

        const channel = window.appInterpage && window.appInterpage.nekoBroadcastChannel;
        if (channel && typeof channel.postMessage === 'function') {
            try {
                channel.postMessage(payload);
            } catch (_) {}
        }
    }

    rt.scheduleIdleReturnBallDesktopBridge = function scheduleIdleReturnBallDesktopBridge(reason, container, overrideScreenRect) {
        if (!canPostIdleReturnBallDesktopState()) return;
        requestAnimationFrame(() => {
            requestAnimationFrame(() => {
                postIdleReturnBallDesktopState(reason, container, overrideScreenRect);
            });
        });
    }

    function clearIdleReturnBallDesktopDragStateFrame() {
        if (idleReturnBallDesktopDragStateFrame) {
            cancelAnimationFrame(idleReturnBallDesktopDragStateFrame);
            idleReturnBallDesktopDragStateFrame = 0;
        }
        idleReturnBallDesktopDragStatePending = null;
    }

    rt.scheduleIdleReturnBallDesktopDragState = function scheduleIdleReturnBallDesktopDragState(container, overrideScreenRect) {
        if (!canPostIdleReturnBallDesktopState()) return;
        idleReturnBallDesktopDragStatePending = {
            container: container,
            overrideScreenRect: overrideScreenRect
        };
        if (idleReturnBallDesktopDragStateFrame) return;
        idleReturnBallDesktopDragStateFrame = requestAnimationFrame(() => {
            idleReturnBallDesktopDragStateFrame = 0;
            const pending = idleReturnBallDesktopDragStatePending;
            idleReturnBallDesktopDragStatePending = null;
            if (!pending) return;
            postIdleReturnBallDesktopState(
                'return-ball-dragging',
                pending.container,
                pending.overrideScreenRect
            );
        });
    }

    rt.getReturnBallDragScreenRect = function getReturnBallDragScreenRect(screenX, screenY, width, height) {
        const w = Math.max(1, Math.round(width || 64));
        const h = Math.max(1, Math.round(height || 64));
        const left = Math.round(screenX - w / 2);
        const top = Math.round(screenY - h / 2);
        return {
            left: left,
            top: top,
            width: w,
            height: h,
            right: left + w,
            bottom: top + h
        };
    }

    function syncIdleReturnBallDesktopStateFromManualMove(detail: any) {
        if (!detail || typeof detail !== 'object') return;
        const reason = typeof detail.reason === 'string' ? detail.reason : '';
        if (!reason.startsWith('return-ball-drag-') && reason !== 'return-ball-edge-pull') return;
        const container = detail.container || rt.getVisibleIdleReturnBallContainer();
        if (!container) return;
        if (reason === 'return-ball-drag-motion') {
            const sx = Number(detail.screenX);
            const sy = Number(detail.screenY);
            const width = container.offsetWidth || Number(detail.width) || 64;
            const height = container.offsetHeight || Number(detail.height) || 64;
            const screenRect = Number.isFinite(sx) && Number.isFinite(sy)
                ? rt.getReturnBallDragScreenRect(sx, sy, width, height)
                : null;
            rt.scheduleIdleReturnBallDesktopDragState(container, screenRect);
            rt.scheduleIdleReturnBallDesktopBridge('return-ball-dragging', container);
            return;
        }
        rt.scheduleIdleReturnBallDesktopBridge(reason, container);
    }

    window.addEventListener('neko:return-ball-manual-move', (event) => {
        const detail = (event as CustomEvent)?.detail;
        if (detail && detail.source === 'cat1-playground') return;
        // 只有真正发生位移（超过点击阈值）才清除贴边探身锚点：无移动的普通点击
        // 也会先经过 mousedown 的 drag-start，若在这里清掉，return 时锚点已为空，
        // 贴边探身态将无法恢复。drag-active 表示用户确实在拖 return-ball，
        // 此时尊重新位置，不再自动恢复探身。
        if (detail && detail.reason === 'return-ball-drag-active' && detail.container) {
            clearLive2DPeekReturnBallEdgeAnchor(detail.container);
        }
        syncIdleReturnBallDesktopStateFromManualMove(detail);
    });

    window.addEventListener('neko:auto-goodbye:state-change', (event) => {
        const rawDetail = (event as CustomEvent)?.detail;
        const detail = rawDetail && typeof rawDetail === 'object' ? rawDetail : null;
        if (!detail || detail.type !== 'visual-tier') return;
        const container = rt.getVisibleIdleReturnBallContainer();
        if (getNekoGoodbyeIdleAppearance() === rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {
            syncGoodbyeIdleAppearanceForReturnButtons('goodbye-idle-appearance-visual-tier');
            if (container && container.__nekoLive2DPeekEdgeAnchor) {
                requestAnimationFrame(() => {
                    positionLive2DPeekReturnBallAtEdge(container, container.__nekoLive2DPeekEdgeAnchor);
                });
            }
            return;
        }
        if (container && container.__nekoLive2DPeekEdgeAnchor) {
            requestAnimationFrame(() => {
                positionLive2DPeekReturnBallAtEdge(container, container.__nekoLive2DPeekEdgeAnchor);
            });
        }
        rt.scheduleIdleReturnBallDesktopBridge(
            detail.source === 'return-ball-drag-demotion' || detail.source === 'cat-sleep-wake-demotion'
                ? detail.source
                : 'visual-tier'
        );
    });
    window.addEventListener('neko:goodbye-idle-appearance', (event) => {
        const rawDetail = (event as CustomEvent)?.detail;
        const detail = rawDetail && typeof rawDetail === 'object' ? rawDetail : null;
        const mode = detail && typeof detail.mode === 'string' ? detail.mode : '';
        rt.nekoGoodbyeIdleAppearance = rt.normalizeNekoGoodbyeIdleAppearance(mode);
        window.__nekoGoodbyeIdleAppearance = rt.nekoGoodbyeIdleAppearance;
        syncGoodbyeIdleAppearanceForReturnButtons(
            detail && detail.reason ? `goodbye-idle-appearance-${detail.reason}` : 'goodbye-idle-appearance'
        );
        if (rt.nekoGoodbyeIdleAppearance === rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {
            rt.publishCatLocalActive(false, {
                source: 'goodbye-idle-appearance',
                reason: detail && detail.reason ? detail.reason : 'appearance-change',
                appearance: rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL,
                mode: mode,
                timestamp: detail && detail.timestamp
            });
            return;
        }
        const visibleContainer = rt.getVisibleIdleReturnBallContainer();
        if (visibleContainer) {
            const actualAppearance = rt.getReturnButtonAppearance(visibleContainer);
            let autoGoodbye = false;
            let visualTier = '';
            try {
                const autoGoodbyeState = window.nekoAutoGoodbye && typeof window.nekoAutoGoodbye.getState === 'function'
                    ? window.nekoAutoGoodbye.getState()
                    : null;
                autoGoodbye = !!(autoGoodbyeState && autoGoodbyeState.autoGoodbyeTriggered);
                visualTier = autoGoodbyeState && typeof autoGoodbyeState.visualTier === 'string'
                    ? autoGoodbyeState.visualTier
                    : '';
            } catch (_) {}
            rt.publishCatLocalActive(
                actualAppearance === rt.NEKO_GOODBYE_IDLE_APPEARANCE_CAT,
                {
                    source: 'goodbye-idle-appearance',
                    reason: detail && detail.reason ? detail.reason : 'appearance-change',
                    appearance: actualAppearance,
                    mode: mode,
                    autoGoodbye: autoGoodbye,
                    tier: visualTier,
                    timestamp: detail && detail.timestamp
                }
            );
        }
    });
    window.addEventListener('resize', () => {
        const container = rt.getVisibleIdleReturnBallContainer();
        if (container && container.__nekoLive2DPeekEdgeAnchor) {
            positionLive2DPeekReturnBallAtEdge(container, container.__nekoLive2DPeekEdgeAnchor);
        }
        rt.scheduleIdleReturnBallDesktopBridge('viewport-resize');
    });

    rt.clearMultiWindowReturnBallDeferredWork = function clearMultiWindowReturnBallDeferredWork(state) {
        clearIdleReturnBallDesktopDragStateFrame();
        if (!state) return;
        if (state.viewportWaitFallbackTimer) {
            clearTimeout(state.viewportWaitFallbackTimer);
            state.viewportWaitFallbackTimer = null;
        }
        if (state.transitionCleanupTimer) {
            clearTimeout(state.transitionCleanupTimer);
            state.transitionCleanupTimer = null;
        }
        if (state.viewportWaitOnResize) {
            window.removeEventListener('resize', state.viewportWaitOnResize);
            state.viewportWaitOnResize = null;
        }
    }

    rt.clearReturnBallDragRecoveryTimer = function clearReturnBallDragRecoveryTimer(state) {
        if (!state || !state.dragRecoveryTimer) return;
        clearTimeout(state.dragRecoveryTimer);
        state.dragRecoveryTimer = null;
    }

    rt.getReturnBallDragScreenCoordinate = function getReturnBallDragScreenCoordinate(value, fallback) {
        return Number.isFinite(value) ? value : fallback;
    }

    const NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO = 0.025;
    const NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO = 0.4;
    const NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES = [
        'is-cat1-edge-peek-left',
        'is-cat1-edge-peek-right',
        'is-cat1-edge-peek-top',
        'is-cat1-edge-peek-bottom',
        'is-cat1-edge-peek-top-left',
        'is-cat1-edge-peek-top-right',
        'is-cat1-edge-peek-bottom-left',
        'is-cat1-edge-peek-bottom-right'
    ];

    function clampNekoIdleCat1EdgePeekCoordinate(value: any, minValue: any, maxValue: any) {
        const normalized = Number(value);
        const min = Number(minValue);
        const max = Number(maxValue);
        if (!Number.isFinite(normalized)) return Number.isFinite(min) ? min : 0;
        if (!Number.isFinite(min) || !Number.isFinite(max) || max < min) return normalized;
        return Math.max(min, Math.min(normalized, max));
    }

    function getNekoIdleCat1EdgePeekButton(container: any) {
        return container && typeof container.querySelector === 'function'
            ? container.querySelector('.neko-idle-return-btn')
            : null;
    }

    rt.clearNekoIdleCat1EdgePeek = function clearNekoIdleCat1EdgePeek(container, options = {}) {
        const button = getNekoIdleCat1EdgePeekButton(container);
        if (!button) return;
        if (!options.preserveController && window.NekoEdgePeekController) window.NekoEdgePeekController.clear(button);
        NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES.forEach((className) => {
            button.classList.remove(className);
        });
        const art = button.querySelector('.neko-idle-return-art');
        if (art) {
            art.style.removeProperty('--neko-idle-return-edge-visual-shift-y');
        }
    }

    rt.isNekoIdleCat1EdgePeekEligible = function isNekoIdleCat1EdgePeekEligible(container) {
        const button = getNekoIdleCat1EdgePeekButton(container);
        return (button && button.getAttribute('data-neko-idle-tier')) === 'cat1';
    }

    rt.getNekoIdleCat1EdgePeekPlacement = function getNekoIdleCat1EdgePeekPlacement(left, top, width, height, viewportWidth, viewportHeight) {
        const w = Math.max(1, Number(width) || 0);
        const h = Math.max(1, Number(height) || 0);
        const viewportW = Math.max(w, Number(viewportWidth) || 0);
        const viewportH = Math.max(h, Number(viewportHeight) || 0);
        const currentLeft = Number(left);
        const currentTop = Number(top);
        if (!Number.isFinite(currentLeft) || !Number.isFinite(currentTop)) return null;

        const nearLeft = currentLeft <= w * NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO;
        const nearRight = viewportW - (currentLeft + w) <= w * NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO;
        const nearTop = currentTop <= h * NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO;
        const nearBottom = viewportH - (currentTop + h) <= h * NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO;
        if (!nearLeft && !nearRight && !nearTop && !nearBottom) return null;

        let edge = '';
        const centerX = currentLeft + w / 2;
        if (nearTop) {
            if (nearLeft || centerX <= w) edge = 'top-left';
            else if (nearRight || centerX >= viewportW - w) edge = 'top-right';
            else edge = 'top';
        } else if (nearBottom) {
            if (nearLeft || centerX <= w) edge = 'bottom-left';
            else if (nearRight || centerX >= viewportW - w) edge = 'bottom-right';
            else edge = 'bottom';
        } else if (nearLeft) {
            edge = 'left';
        } else if (nearRight) {
            edge = 'right';
        }

        const hiddenX = w * NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO;
        const hiddenY = h * NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO;
        const nextLeft = edge === 'left' || edge === 'top-left' || edge === 'bottom-left'
            ? -hiddenX
            : (edge === 'right' || edge === 'top-right' || edge === 'bottom-right'
                ? viewportW - w + hiddenX
                : clampNekoIdleCat1EdgePeekCoordinate(currentLeft, 0, viewportW - w));
        const nextTop = edge === 'top' || edge === 'top-left' || edge === 'top-right'
            ? -hiddenY
            : (edge === 'bottom' || edge === 'bottom-left' || edge === 'bottom-right'
                ? viewportH - h + hiddenY
                : clampNekoIdleCat1EdgePeekCoordinate(currentTop, 0, viewportH - h));

        return {
            edge,
            left: Math.round(nextLeft),
            top: Math.round(nextTop)
        };
    }

    rt.applyNekoIdleCat1EdgePeek = function applyNekoIdleCat1EdgePeek(container, placement) {
        const button = getNekoIdleCat1EdgePeekButton(container);
        if (!container || !button || !placement || !placement.edge) return false;
        rt.clearNekoIdleCat1EdgePeek(container);
        button.classList.add(`is-cat1-edge-peek-${placement.edge}`);
        const visualShiftY = Number(placement.visualShiftY);
        if (Number.isFinite(visualShiftY) && visualShiftY !== 0) {
            const art = button.querySelector('.neko-idle-return-art');
            if (art) {
                art.style.setProperty('--neko-idle-return-edge-visual-shift-y', `${Math.round(visualShiftY)}px`);
            }
        }
        container.style.left = `${placement.left}px`;
        container.style.top = `${placement.top}px`;
        container.style.right = '';
        container.style.bottom = '';
        container.style.transform = 'none';
        if (window.NekoEdgePeekController) {
            window.NekoEdgePeekController.begin({ button, container, mode: 'drag-edge', phase: 'peeking', edge: placement.edge });
        }
        return true;
    }

    rt._getNekoIdleCat1EdgePeekVisualShiftY = function _getNekoIdleCat1EdgePeekVisualShiftY(bounds, height) {
        const offsetY = Number(bounds && bounds.actualBoundsOffset && bounds.actualBoundsOffset.y);
        if (!Number.isFinite(offsetY) || offsetY <= 0) return 0;
        const maxShift = Math.max(0, Math.round(Number(height) || 0));
        return -Math.min(Math.round(offsetY), maxShift || Math.round(offsetY));
    }

    rt.restoreNekoIdleCat1EdgePeekBeforeDrag = function restoreNekoIdleCat1EdgePeekBeforeDrag(container) {
        if (!container) return;
        rt.clearNekoIdleCat1EdgePeek(container);
        if (!rt.isNekoIdleCat1EdgePeekEligible(container)) return;
        const w = container.offsetWidth || 64;
        const h = container.offsetHeight || 64;
        const rect = container.getBoundingClientRect && container.getBoundingClientRect();
        const virtualRect = rect ? rt.toNekoVirtualTransitionRect(rect) : null;
        const rawLeft = parseFloat(container.style.left);
        const rawTop = parseFloat(container.style.top);
        const currentLeft = Number.isFinite(rawLeft)
            ? rawLeft
            : (virtualRect ? virtualRect.left : (rect ? rect.left : 0));
        const currentTop = Number.isFinite(rawTop)
            ? rawTop
            : (virtualRect ? virtualRect.top : (rect ? rect.top : 0));
        const virtualViewport = getNekoTransitionVirtualViewportSize();
        const viewportWidth = Math.max(w, virtualViewport.width);
        const viewportHeight = Math.max(h, virtualViewport.height);
        container.style.left = `${Math.round(clampNekoIdleCat1EdgePeekCoordinate(currentLeft, 0, viewportWidth - w))}px`;
        container.style.top = `${Math.round(clampNekoIdleCat1EdgePeekCoordinate(currentTop, 0, viewportHeight - h))}px`;
        container.style.right = '';
        container.style.bottom = '';
        container.style.transform = 'none';
    }

    rt.isNativeReturnBallDragDisabled = function isNativeReturnBallDragDisabled() {
        const runtime: any = window.__NEKO_DESKTOP_RUNTIME__ || {};
        return !!(
            window.__NEKO_DISABLE_NATIVE_RETURN_BALL_DRAG__ ||
            runtime.disableNativeReturnBallDrag
        );
    }

    rt.isNiriPhysicalCropReturnBallDragActive = function isNiriPhysicalCropReturnBallDragActive() {
        const cropApi = window.__nekoNiriPetPhysicalCrop;
        if (!cropApi) return false;
        try {
            if (typeof cropApi.isActive === 'function' && cropApi.isActive()) return true;
        } catch (_) {}
        try {
            const cropState = typeof cropApi.getState === 'function' ? cropApi.getState() : null;
            if (cropState && cropState.enabled) return true;
        } catch (_) {}
        try {
            if (document.documentElement &&
                document.documentElement.classList.contains('neko-niri-pet-physical-crop')) {
                return true;
            }
        } catch (_) {}
        return false;
    }

    rt.cleanupMultiWindowReturnBallDrag = function cleanupMultiWindowReturnBallDrag() {
        const state = rt.multiWindowReturnBallDragState;
        if (!state) return;

        const shouldStopNativeDrag = state.isDragging;
        const stopScreenX = rt.getReturnBallDragScreenCoordinate(state.releaseScreenX, state.startScreenX);
        const stopScreenY = rt.getReturnBallDragScreenCoordinate(state.releaseScreenY, state.startScreenY);

        state.dragSessionToken += 1;
        state.isDragging = false;
        rt.clearReturnBallDragRecoveryTimer(state);
        rt.clearMultiWindowReturnBallDeferredWork(state);
        if (state.container) {
            if (state.handlePointerDown) state.container.removeEventListener('pointerdown', state.handlePointerDown, true);
            state.container.removeEventListener('mousedown', state.handleMouseDown, true);
            state.container.removeEventListener('touchstart', state.handleTouchStart, true);
            state.container.removeEventListener('click', state.handleClick, true);
        }
        document.removeEventListener('mousemove', state.handleMouseMove);
        document.removeEventListener('mouseup', state.handleMouseUp);
        document.removeEventListener('pointermove', state.handlePointerMove, true);
        document.removeEventListener('pointerup', state.handlePointerUp, true);
        document.removeEventListener('pointercancel', state.handlePointerCancel, true);
        document.removeEventListener('touchmove', state.handleTouchMove);
        document.removeEventListener('touchend', state.handleTouchEnd);
        document.removeEventListener('touchcancel', state.handleTouchEnd);
        window.removeEventListener('blur', state.handleWindowBlur);
        window.removeEventListener('pagehide', state.handlePageHide);
        document.removeEventListener('visibilitychange', state.handleVisibilityChange);
        if (state.suppressDomClickTimer) {
            clearTimeout(state.suppressDomClickTimer);
            state.suppressDomClickTimer = null;
        }

        if (state.container) {
            const edgeButton = getNekoIdleCat1EdgePeekButton(state.container);
            const edgeMode = window.NekoEdgePeekController && window.NekoEdgePeekController.getActiveMode(edgeButton);
            // A desktop presentation may have taken over the same button.
            if (!edgeMode || edgeMode === 'drag-edge') {
                rt.clearNekoIdleCat1EdgePeek(state.container);
            } else {
                rt.clearNekoIdleCat1EdgePeek(state.container, { preserveController: true });
            }
            rt.restoreSavedReturnBallStyle(state.container, state);
            resetReturnBallTemporaryStyle(state.container);
            state.container.setAttribute('data-dragging', 'false');
            state.container.removeAttribute('data-neko-return-click-suppressed');
        }
        delete document.body.dataset.nekoBallDrag;
        rt.multiWindowReturnBallDragState = null;

        if (shouldStopNativeDrag && window.nekoPetDrag && typeof window.nekoPetDrag.stop === 'function') {
            Promise.resolve()
                .then(() => window.nekoPetDrag.stop(stopScreenX, stopScreenY))
                .finally(() => {
                    if (window.nekoPetDrag && typeof window.nekoPetDrag.reveal === 'function') {
                        return window.nekoPetDrag.reveal();
                    }
                    return null;
                })
                .catch(() => {});
        }
    }

    Object.assign(window.appUi, rt.mod || {});
}
