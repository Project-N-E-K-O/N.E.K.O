/**
 * Character (猫娘) switching module
 *
 * Handles VRM <-> Live2D model hot-switching, resource cleanup,
 * container visibility toggling, and achievement unlocking.
 *
 * The host initializes window.appState before activating this domain.
 */
import type * as Character from './character-contracts';

declare const window: Character.CharacterWindow;
declare const MMDAnimation: new (manager: Character.MmdManager) => Character.MmdAnimation;
declare function applyVRMOutlineWidth(scale: number, manager: Character.VrmManager): void;
declare function initMMDModel(): Promise<Character.MmdManager | null>;

export function init(): void {
    'use strict';

    const S = window.appState;

    const notifySettledSwitch = () => {
        // A queued replay starts in an earlier microtask. If it did not take
        // ownership, tell interested boot code the renderer is now stable.
        Promise.resolve().then(() => {
            if (!S.isSwitchingCatgirl) window.dispatchEvent(new Event('neko-character-switch-settled'));
        });
    };
    function waitForSwitchSettlement() {
        if (!S.isSwitchingCatgirl) return Promise.resolve(true);
        return new Promise<boolean>(resolve => {
            const finish = (result: boolean) => {
                window.removeEventListener('neko-character-switch-settled', onSettled);
                window.removeEventListener('pagehide', onPageHide);
                resolve(result);
            };
            const onSettled = () => {
                if (!S.isSwitchingCatgirl) finish(true);
            };
            const onPageHide = (event: PageTransitionEvent) => {
                if (!event.persisted) finish(false);
            };
            window.addEventListener('neko-character-switch-settled', onSettled);
            window.addEventListener('pagehide', onPageHide);
        });
    }
    // const C = window.appConst;  // available if needed

    // ======================================================================
    // Internal state (not shared — only used within this module)
    // ======================================================================
    // isSwitchingCatgirl lives on S so other modules (e.g. WS reconnect
    // guard in app.js) can read it.

    // ======================================================================
    // Helpers — thin wrappers that delegate to functions still in app.js
    // These will be called via window globals exported by app.js.
    // ======================================================================

    /** Show a status toast (exported by app.js as window.showStatusToast) */
    function showStatusToast(message: string, duration?: number) {
        if (typeof window.showStatusToast === 'function') {
            window.showStatusToast(message, duration);
        }
    }

    /** Stop current recording session */
    function stopRecording() {
        if (typeof window.stopRecording === 'function') {
            window.stopRecording();
        }
    }

    /** Sync floating mic button visual state */
    function syncFloatingMicButtonState(isActive: boolean) {
        if (typeof window.syncFloatingMicButtonState === 'function') {
            window.syncFloatingMicButtonState(isActive);
        }
    }

    /** Sync floating screen button visual state */
    function syncFloatingScreenButtonState(isActive: boolean) {
        if (typeof window.syncFloatingScreenButtonState === 'function') {
            window.syncFloatingScreenButtonState(isActive);
        }
    }

    /** Clear audio playback queue */
    async function clearAudioQueue() {
        if (typeof window.clearAudioQueue === 'function') {
            await window.clearAudioQueue();
        }
    }

    /** Reconnect WebSocket */
    function connectWebSocket() {
        if (typeof window.connectWebSocket === 'function') {
            window.connectWebSocket();
        }
    }

    // Detaching and restoring an existing socket trigger neither onclose nor
    // onopen. Drop its studio immediately and ask again only on a live rollback.
    function bindSwitchSocket(socket: Character.Socket | null) {
        S.socket = socket;
        window.appWebSocket?.syncLifeSurface?.();
    }

    /** Show the Live2D container with proper animation */
    function showLive2d() {
        if (typeof window.showLive2d === 'function') {
            window.showLive2d();
        }
    }

    function isMainUIHiddenByModelManager() {
        if (typeof window.isMainUIHiddenByModelManager === 'function') {
            return window.isMainUIHiddenByModelManager();
        }
        return window.__NEKO_MAIN_UI_HIDDEN_BY_MODEL_MANAGER === true;
    }

    function rehideMainUIIfModelManagerOwnsVisibility(reason: string) {
        if (!isMainUIHiddenByModelManager()) return false;
        if (typeof window.handleHideMainUI === 'function') {
            window.handleHideMainUI({ preserveHiddenState: true, reason: reason || 'character-switch' });
        }
        return true;
    }

    function restoreChatComposerUnlessModelManagerHidden() {
        if (isMainUIHiddenByModelManager()) return;
        if (typeof window.syncVoiceChatComposerHidden === 'function') {
            window.syncVoiceChatComposerHidden(false);
        }
    }

    const AVATAR_HOST_KINDS = ['live2d', 'vrm', 'mmd', 'pngtuber'] as const;
    const LEGACY_AVATAR_MANAGER_KEYS = {
        live2d: 'live2dManager',
        vrm: 'vrmManager',
        mmd: 'mmdManager',
        pngtuber: 'pngtuberManager'
    } as const;

    function getAvatarHost() {
        const host = window.AvatarRuntimeHost;
        return host && typeof host === 'object' ? host : null;
    }

    function normalizeAvatarKind(rawType: unknown, rawSubType?: unknown): Character.AvatarKind | null {
        const host = getAvatarHost();
        if (host && typeof host.normalizeAvatarKind === 'function') {
            const normalized = host.normalizeAvatarKind(rawType, rawSubType);
            if (normalized) return normalized;
        }
        const type = String(rawType || '').trim().toLowerCase();
        if (type === 'live3d') {
            const sub = String(rawSubType || '').trim().toLowerCase();
            return sub === 'mmd' ? 'mmd' : 'vrm';
        }
        if (type === 'live2d' || type === 'vrm' || type === 'mmd' || type === 'pngtuber') {
            return type;
        }
        return null;
    }

    function getAvatarAdapter(kind: string) {
        const host = getAvatarHost();
        const normalized = normalizeAvatarKind(kind);
        if (!host || !normalized || typeof host.getAdapter !== 'function') return null;
        return host.getAdapter(normalized) || null;
    }

    function getAvatarManager<K extends Character.AvatarKind>(kind: K): Character.Managers[K] | null;
    function getAvatarManager(kind: string): Character.AvatarManager | null;
    function getAvatarManager(kind: string): Character.AvatarManager | null {
        const normalized = normalizeAvatarKind(kind);
        if (!normalized) return null;
        const adapter = getAvatarAdapter(normalized);
        if (adapter && typeof adapter.getManager === 'function') {
            const mgr = adapter.getManager();
            if (mgr) return mgr;
        }
        const legacyKey = LEGACY_AVATAR_MANAGER_KEYS[normalized];
        return legacyKey ? (window[legacyKey] || null) : null;
    }

    function forEachAvatarManager(fn: Character.ManagerVisitor) {
        if (typeof fn !== 'function') return;
        const host = getAvatarHost();
        if (host && typeof host.forEachAdapter === 'function') {
            const seenKinds = new Set<Character.AvatarKind>();
            host.forEachAdapter((adapter, mgr) => {
                const kind = adapter?.kind || '';
                if (kind) seenKinds.add(kind);
                const resolved = mgr || (adapter && typeof adapter.getManager === 'function' ? adapter.getManager() : null);
                fn(kind, resolved || null, adapter || null);
            });
            for (const kind of AVATAR_HOST_KINDS) {
                if (!seenKinds.has(kind)) {
                    const fallbackKey = LEGACY_AVATAR_MANAGER_KEYS[kind];
                    fn(kind, fallbackKey ? (window[fallbackKey] || null) : null, null);
                }
            }
            return;
        }
        for (const kind of AVATAR_HOST_KINDS) {
            fn(kind, getAvatarManager(kind), null);
        }
    }

    function getActiveAvatarKind() {
        const host = getAvatarHost();
        if (host && typeof host.getActiveKind === 'function') {
            const active = host.getActiveKind();
            if (active) return active;
        }
        const cfg = window.lanlan_config;
        return normalizeAvatarKind(cfg?.model_type, cfg?.live3d_sub_type) || 'live2d';
    }

    function pauseAllAvatarRuntimesForSwitch() {
        forEachAvatarManager((kind, mgr, adapter) => {
            try {
                if (adapter && typeof adapter.pauseRendering === 'function') {
                    adapter.pauseRendering();
                } else if (mgr && typeof mgr.pauseRendering === 'function') {
                    mgr.pauseRendering();
                }
                if (kind === 'live2d' && mgr?.pixi_app?.ticker && typeof mgr.pixi_app.ticker.stop === 'function') {
                    mgr.pixi_app.ticker.stop();
                } else if (kind === 'vrm' && mgr && !mgr.pauseRendering && mgr._animationFrameId) {
                    cancelAnimationFrame(mgr._animationFrameId);
                    mgr._animationFrameId = null;
                }
            } catch (_e) { /* ignore */ }
        });
    }

    function resumePausedAvatarRuntimeOnRollback(hostOverride?: Character.AvatarHost | null) {
        try {
            const rollbackHost = hostOverride || window.AvatarRuntimeHost;
            let rollbackRenderer = configuredRenderer(window.lanlan_config);
            if (!rollbackRenderer) {
                const hostActiveKind = typeof rollbackHost?.getActiveKind === 'function'
                    ? normalizeAvatarKind(rollbackHost.getActiveKind())
                    : '';
                if (hostActiveKind) {
                    rollbackRenderer = hostActiveKind;
                } else if (String(window.lanlan_config?.model_type || '').trim().toLowerCase() === 'live3d') {
                    const mmdMgrFallback = rollbackHost?.getAdapter?.('mmd')?.getManager?.() || window.mmdManager || null;
                    const vrmMgrFallback = rollbackHost?.getAdapter?.('vrm')?.getManager?.() || window.vrmManager || null;
                    if (mmdMgrFallback?.currentModel && !mmdMgrFallback._isDisposed) {
                        rollbackRenderer = 'mmd';
                    } else if (vrmMgrFallback?.currentModel && !vrmMgrFallback._isDisposed) {
                        rollbackRenderer = 'vrm';
                    }
                }
            }
            if (rollbackRenderer === 'live2d') {
                const l2dAdapter = rollbackHost?.getAdapter?.('live2d');
                const l2dMgr = l2dAdapter?.getManager?.() || window.live2dManager || null;
                if (l2dAdapter && typeof l2dAdapter.resumeRendering === 'function' && (!l2dMgr || !l2dMgr._goodbyeClicked)) {
                    l2dAdapter.resumeRendering();
                }
                const ticker = l2dMgr?.pixi_app?.ticker;
                if (ticker && !ticker.started && typeof ticker.start === 'function' && !l2dMgr._goodbyeClicked) {
                    ticker.start();
                }
            } else if (rollbackRenderer === 'vrm') {
                const vrmAdapter = rollbackHost?.getAdapter?.('vrm');
                const vrmMgr = vrmAdapter?.getManager?.() || window.vrmManager || null;
                if (vrmMgr && !vrmMgr._isDisposed && !vrmMgr._goodbyeClicked && !vrmMgr._isInReturnState
                    && !vrmMgr._animationFrameId && !vrmMgr._idleTickMode) {
                    if (vrmAdapter && typeof vrmAdapter.resumeRendering === 'function') {
                        vrmAdapter.resumeRendering();
                    } else if (typeof vrmMgr.resumeRendering === 'function') {
                        vrmMgr.resumeRendering();
                    } else if (typeof vrmMgr.startAnimation === 'function') {
                        vrmMgr.startAnimation();
                    }
                }
            } else if (rollbackRenderer === 'mmd') {
                const mmdAdapter = rollbackHost?.getAdapter?.('mmd');
                const mmdMgr = mmdAdapter?.getManager?.() || window.mmdManager || null;
                if (mmdMgr && !mmdMgr._isDisposed && !mmdMgr._goodbyeClicked && !mmdMgr._isInReturnState) {
                    if (mmdAdapter && typeof mmdAdapter.resumeRendering === 'function') {
                        mmdAdapter.resumeRendering();
                    } else if (typeof mmdMgr.resumeRendering === 'function') {
                        mmdMgr.resumeRendering();
                    }
                }
            } else if (rollbackRenderer === 'pngtuber') {
                const pngAdapter = rollbackHost?.getAdapter?.('pngtuber');
                const pngMgr = pngAdapter?.getManager?.() || window.pngtuberManager || null;
                if (pngMgr && !pngMgr._isDisposed && !pngMgr._goodbyeClicked && !pngMgr._isInReturnState) {
                    if (pngAdapter && typeof pngAdapter.resumeRendering === 'function') {
                        pngAdapter.resumeRendering();
                    } else if (typeof pngMgr.resumeRendering === 'function') {
                        pngMgr.resumeRendering();
                    }
                }
            }
        } catch (_e) { /* ignore */ }
    }

    function resetAvatarLockForCharacterSwitch(modelType: Character.AvatarKind) {
        const hiddenByModelManager = isMainUIHiddenByModelManager();
        const normalizedKind = normalizeAvatarKind(modelType) || 'live2d';
        const adapter = getAvatarAdapter(normalizedKind);

        try {
            if (adapter && typeof adapter.setLocked === 'function') {
                if (normalizedKind === 'live2d') {
                    adapter.setLocked(false, { updateFloatingButtons: !hiddenByModelManager });
                } else if (normalizedKind === 'pngtuber') {
                    const pngMgr = typeof adapter.getManager === 'function' ? adapter.getManager() : null;
                    if (pngMgr && typeof pngMgr.setLocked === 'function') {
                        pngMgr.setLocked(false, { updateFloatingButtons: !hiddenByModelManager });
                    } else {
                        adapter.setLocked(false);
                        if (pngMgr && 'image' in pngMgr && pngMgr.image) {
                            pngMgr.image.style.pointerEvents = 'auto';
                            pngMgr.image.classList.remove('is-locked');
                        }
                    }
                } else {
                    adapter.setLocked(false);
                    const lockIcon = document.getElementById(`${normalizedKind}-lock-icon`);
                    if (lockIcon) lockIcon.dataset.nkLocked = 'false';   // 锁的状态写在属性上，图形跟着换
                }
            } else if (modelType === 'vrm' && window.vrmManager) {
                if (window.vrmManager.core && typeof window.vrmManager.core.setLocked === 'function') {
                    window.vrmManager.core.setLocked(false);
                } else if (window.vrmManager.interaction && typeof window.vrmManager.interaction.setLocked === 'function') {
                    window.vrmManager.interaction.setLocked(false);
                } else {
                    window.vrmManager.isLocked = false;
                }
                const lockIcon = document.getElementById('vrm-lock-icon');
                if (lockIcon) lockIcon.dataset.nkLocked = 'false';   // 锁的状态写在属性上，图形跟着换
            } else if (modelType === 'mmd' && window.mmdManager) {
                if (window.mmdManager.core && typeof window.mmdManager.core.setLocked === 'function') {
                    window.mmdManager.core.setLocked(false);
                } else if (window.mmdManager.interaction && typeof window.mmdManager.interaction.setLocked === 'function') {
                    window.mmdManager.interaction.setLocked(false);
                    window.mmdManager.isLocked = false;
                } else {
                    window.mmdManager.isLocked = false;
                }
                const lockIcon = document.getElementById('mmd-lock-icon');
                if (lockIcon) lockIcon.dataset.nkLocked = 'false';   // 锁的状态写在属性上，图形跟着换
            } else if (modelType === 'pngtuber' && window.pngtuberManager) {
                if (typeof window.pngtuberManager.setLocked === 'function') {
                    window.pngtuberManager.setLocked(false, { updateFloatingButtons: !hiddenByModelManager });
                } else {
                    window.pngtuberManager.isLocked = false;
                    if (window.pngtuberManager.image) {
                        window.pngtuberManager.image.style.pointerEvents = 'auto';
                        window.pngtuberManager.image.classList.remove('is-locked');
                    }
                }
            } else if (window.live2dManager) {
                if (typeof window.live2dManager.setLocked === 'function') {
                    window.live2dManager.setLocked(false, { updateFloatingButtons: !hiddenByModelManager });
                } else {
                    window.live2dManager.isLocked = false;
                }
            }

            if (hiddenByModelManager) {
                rehideMainUIIfModelManagerOwnsVisibility('character-switch-lock-reset');
            }
        } catch (err) {
            console.warn('[猫娘切换] 重置模型锁定状态失败:', err);
        }
    }

    function clearGoodbyeStateForCharacterSwitch() {
        const reason = 'character-switch';

        const postFallbackReturnBallHiddenState = () => {
            const payload = {
                action: 'idle_return_ball_state',
                source: 'pet-window',
                reason: reason,
                visible: false,
                tier: 'none',
                screenRect: null,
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
        };

        const hideReturnButtonContainer = (container: HTMLElement) => {
            if (!container) return;
            if (typeof window.hideNekoReturnBallContainer === 'function') {
                window.hideNekoReturnBallContainer(container, reason);
                return;
            }

            container.removeAttribute('data-neko-return-visible');
            container.style.display = 'none';
            container.style.pointerEvents = 'none';
            container.style.removeProperty('visibility');
            postFallbackReturnBallHiddenState();
        };

        const hideAllReturnButtonContainers = () => {
            if (typeof window.hideAllNekoReturnBallContainers === 'function') {
                window.hideAllNekoReturnBallContainers(reason);
                return;
            }
            const containers: HTMLElement[] = [];
            forEachAvatarManager((_kind, manager) => {
                if (manager && manager._returnButtonContainer) {
                    containers.push(manager._returnButtonContainer);
                }
            });
            [
                document.getElementById('live2d-return-button-container'),
                document.getElementById('vrm-return-button-container'),
                document.getElementById('mmd-return-button-container'),
                document.getElementById('pngtuber-return-button-container')
            ].forEach(el => {
                if (el) containers.push(el);
            });
            containers.forEach(hideReturnButtonContainer);
        };

        const clearManagerReturnState = (manager: Character.AvatarManager | null) => {
            if (!manager) return;
            manager._goodbyeClicked = false;
            if (Object.prototype.hasOwnProperty.call(manager, '_isInReturnState')) {
                manager._isInReturnState = false;
            }
        };

        try {
            // 统一经 AvatarRuntimeHost 遍历四端（含 PNGTuber 的 _isInReturnState/_goodbyeClicked），
            // 防止切角色后工具栏被 return 态早退分支藏掉或 Electron 输入桥卡在猫咪态命中测试。
            forEachAvatarManager((_kind, manager) => {
                clearManagerReturnState(manager);
            });
            hideAllReturnButtonContainers();

            window.__nekoGoodbyeSilentState = {
                active: false,
                reason: reason,
                pending: true,
                updatedAt: Date.now()
            };

            const socket = S && S.socket;
            if (socket && typeof socket.send === 'function' && socket.readyState === WebSocket.OPEN) {
                socket.send(JSON.stringify({
                    action: 'goodbye_state',
                    active: false,
                    reason: reason
                }));
                window.__nekoGoodbyeSilentState.pending = false;
                window.__nekoGoodbyeSilentState.updatedAt = Date.now();
            }
        } catch (err) {
            console.warn('[猫娘切换] 清理 goodbye 静默状态失败:', err);
        }

        try {
            if (window.appInterpage && typeof window.appInterpage.postGoodbyeChatComposerHiddenState === 'function') {
                window.appInterpage.postGoodbyeChatComposerHiddenState(false, reason);
            } else if (typeof window.postGoodbyeChatComposerHiddenState === 'function') {
                window.postGoodbyeChatComposerHiddenState(false, reason);
            } else if (window.reactChatWindowHost && typeof window.reactChatWindowHost.setGoodbyeComposerHidden === 'function') {
                window.reactChatWindowHost.setGoodbyeComposerHidden(false, reason);
            } else {
                window.__nekoGoodbyeChatComposerHidden = {
                    hidden: false,
                    reason: reason,
                    timestamp: Date.now()
                };
                window.dispatchEvent(new CustomEvent('react-chat-window:set-goodbye-composer-hidden', {
                    detail: window.__nekoGoodbyeChatComposerHidden
                }));
            }
        } catch (err) {
            console.warn('[猫娘切换] 清理 goodbye 聊天框状态失败:', err);
        }

        try {
            window.dispatchEvent(new CustomEvent('neko:goodbye-state-cleared', {
                detail: { reason: reason }
            }));
        } catch (_) {}
    }

    function supportsLocalModelRuntime() {
        return !/^\/chat(?:_full)?(?:\/|$)/.test(window.location.pathname || '');
    }

    // Rollback restores config, not necessarily its renderer. Keep weak evidence of the
    // original mounted object: a timed-out attempt may have already mounted a different mesh.
    let rolledBackRenderer: Character.RollbackRenderer | null = null;
    const abandonedColdRenderers: Character.RendererSet = new WeakSet<Character.MountedObject>();
    const retiredColdVrmLoads = new WeakMap<Character.VrmManager, Character.LoadToken | null | undefined>();
    let rolledBackPngtuberName: string | null = null;
    let committedRenderer: Character.CommittedRenderer | null = null;
    // Post-connection model failure keeps the new character active (roll-forward)
    // and records that its local model still needs recovery across all 4 renderers.
    const MODEL_RECOVERY_SOURCE_ID = `page-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
    let failedModelRecovery: Character.FailedRecovery | null = null;
    let _recoveryBroadcastChannel: BroadcastChannel | null = null;
    let _pagehideRecoveryListenerBound = false;

    function _onPageHideClearRecovery(event: PageTransitionEvent) {
        if (event?.persisted || !failedModelRecovery) return;
        const closing = failedModelRecovery;
        _setFailedModelRecovery(null);
        publishModelRecoveryState(closing.name, false, closing.switchRevision || 0, 'pagehide');
    }

    function _setFailedModelRecovery(next: Character.FailedRecovery | null) {
        failedModelRecovery = next;
        if (typeof window.addEventListener !== 'function' || typeof window.removeEventListener !== 'function') return;
        if (next && !_pagehideRecoveryListenerBound) {
            window.addEventListener('pagehide', _onPageHideClearRecovery);
            _pagehideRecoveryListenerBound = true;
        } else if (!next && _pagehideRecoveryListenerBound) {
            window.removeEventListener('pagehide', _onPageHideClearRecovery);
            _pagehideRecoveryListenerBound = false;
        }
    }

    function publishModelRecoveryState(name: string, needsRecovery: boolean, revision = 0, reason = '', retryId = '') {
        if (!name || typeof BroadcastChannel === 'undefined') return;
        try {
            const channel = window.appInterpage?.nekoBroadcastChannel
                || (_recoveryBroadcastChannel || (_recoveryBroadcastChannel = new BroadcastChannel('neko_page_channel')));
            if (!channel || typeof channel.postMessage !== 'function') return;
            const payload: Record<string, string | number | boolean> = {
                action: 'catgirl_switch_recovery_state',
                source_id: MODEL_RECOVERY_SOURCE_ID,
                catgirl_name: name,
                needs_recovery: !!needsRecovery,
                switch_revision: Number.isSafeInteger(revision) && revision > 0
                    ? revision
                    : (window.lanlan_config?.switch_revision || 0),
                timestamp: Date.now(),
            };
            if (reason) payload.reason = reason;
            if (retryId) payload.retry_id = retryId;
            channel.postMessage(payload);
        } catch (err) {
            console.warn('[猫娘切换] 广播模型恢复状态失败:', err);
        }
    }

    function publishModelRecoveryRetrySuperseded(name: string, latestRevision: number, retryId: string) {
        if (!name || !retryId || typeof BroadcastChannel === 'undefined') return;
        try {
            const channel = window.appInterpage?.nekoBroadcastChannel
                || (_recoveryBroadcastChannel || (_recoveryBroadcastChannel = new BroadcastChannel('neko_page_channel')));
            if (!channel || typeof channel.postMessage !== 'function') return;
            channel.postMessage({
                action: 'catgirl_switch_recovery_retry_superseded',
                source_id: MODEL_RECOVERY_SOURCE_ID,
                catgirl_name: name,
                switch_revision: Number.isSafeInteger(latestRevision) && latestRevision > 0
                    ? latestRevision
                    : (window.lanlan_config?.switch_revision || 0),
                retry_id: retryId,
                timestamp: Date.now(),
            });
        } catch (err) {
            console.warn('[猫娘切换] 广播重试已过期失败:', err);
        }
    }

    function publishCurrentModelRecoveryState() {
        if (!ownsLocalRenderer()) return;
        const currentName = window.lanlan_config?.lanlan_name || '';
        if (!currentName) return;
        const needsRecovery = failedModelRecovery?.name === currentName;
        publishModelRecoveryState(
            currentName,
            needsRecovery,
            needsRecovery ? (failedModelRecovery?.switchRevision || 0) : (window.lanlan_config?.switch_revision || 0),
            'snapshot'
        );
    }
    function getMountedRenderer(type: string): Character.MountedObject | null | undefined {
        if (type === 'vrm') return getAvatarManager('vrm')?.currentModel?.vrm;
        if (type === 'mmd') return getAvatarManager('mmd')?.currentModel?.mesh;
        if (type === 'live2d') {
            const live2dMgr = getAvatarManager('live2d');
            return live2dMgr?.getCurrentModel?.() || live2dMgr?.currentModel;
        }
        return null;
    }

    function recordCommittedRendererRefresh(
        name: string, type: Character.AvatarKind,
        { attempt, manager, token, previous, mounted }: Character.RendererRefresh,
    ) {
        const owner = committedRenderer;
        const config = window.lanlan_config;
        if (!owner || owner.attemptId !== attempt || owner.name !== name || owner.type !== type
            || !owner.objects.has(previous)
            || !manager || window[LEGACY_AVATAR_MANAGER_KEYS[type]] !== manager || manager._isDisposed
            || token == null || manager._activeLoadToken !== token
            || !mounted || mounted === previous || mounted.destroyed || getMountedRenderer(type) !== mounted) return;
        if (S.isSwitchingCatgirl) {
            // The load may finish stabilizing an already-mounted model during a switch.
            // Recheck the original proof after settlement, without blocking either renderer.
            waitForSwitchSettlement().then(settled => {
                if (settled) recordCommittedRendererRefresh(name, type, { attempt, manager, token, previous, mounted });
            });
            return;
        }
        if (config?.lanlan_name !== name || configuredRenderer(config) !== type || !ownsLocalRenderer()) return;
        // This is the same committed switch, not another revision or attempt.
        owner.objects.add(mounted);
    }

    function configuredRenderer(config: Character.PageConfig | undefined) {
        const type = String(config?.model_type || '').trim().toLowerCase();
        return type === 'live3d' ? String(config?.live3d_sub_type || '').trim().toLowerCase() : type;
    }
    function ownsLocalRenderer() {
        return supportsLocalModelRuntime() && !window.NekoAvatarFloatingBoot?.shouldSkipUserModelBoot?.();
    }

    function rolledBackRendererNeedsRecovery(name: string) {
        const mounted = getMountedRenderer(configuredRenderer(window.lanlan_config));
        if (abandonedColdRenderers.has(mounted)) return true;
        return rolledBackRenderer?.name === name ? !rolledBackRenderer.original.has(mounted) : null;
    }

    function confirmRestoredRenderer(name: string, type: string, mounted: Character.MountedObject) {
        const config = window.lanlan_config;
        if (!S.isSwitchingCatgirl && config?.lanlan_name === name
            && configuredRenderer(config) === type && mounted && getMountedRenderer(type) === mounted) {
            if (rolledBackRenderer?.name === name) {
                rolledBackRenderer = null;
            }
            if (failedModelRecovery?.name === name) {
                const clearedRevision = failedModelRecovery.switchRevision || 0;
                _setFailedModelRecovery(null);
                publishModelRecoveryState(name, false, clearedRevision, 'recovered');
            }
        }
    }

    function needsCurrentCharacterRecovery(name: string, { fromSnapshot = false, switchRevision = 0 } = {}) {
        const config = window.lanlan_config;
        if (!name || config?.lanlan_name !== name) return false;
        // connectWebSocket owns /ws/<encoded character>. A failed late model load can roll
        // back the name without rolling back that connection. Ignore absent/closing sockets
        // and other transports whose URL does not prove a character mismatch.
        const socket = S.socket;
        if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
            const route = /^wss?:\/\/[^/]+\/ws\/([^/?#]*)(?:[?#].*)?$/i.exec(socket.url || '');
            if (route) {
                try { if (decodeURIComponent(route[1]) !== name) return true; } catch (_) { /* unknown owner */ }
            }
        }
        if (!ownsLocalRenderer()) return false;
        const bootstrap = window.__nekoPageModelConfigPending;
        const failedBootstrap = window.__nekoPageModelConfigFailed;
        // The current identity may be known while full desktop model config
        // failed. Let a real receipt recover it through the normal attempt even
        // after the pending bootstrap gate has been released.
        if (!fromSnapshot && (
            (bootstrap?.failed && bootstrap.name === name
                && (!bootstrap.revision || switchRevision >= bootstrap.revision))
            || (failedBootstrap?.name === name
                && (!failedBootstrap.revision || switchRevision >= failedBootstrap.revision))
        )) return true;
        const renderer = configuredRenderer(config);
        if (failedModelRecovery?.name === name) return true;
        const mounted = getMountedRenderer(renderer);
        if (renderer === 'pngtuber' && rolledBackPngtuberName === name) return true;
        const rolledBackNeedsRecovery = rolledBackRendererNeedsRecovery(name);
        if (rolledBackNeedsRecovery !== null) return rolledBackNeedsRecovery;
        // A cold snapshot supplies the original boot's path. Only a previously
        // committed VRM that has genuinely gone missing needs the switch loader
        // for a same-name HTTP snapshot after that original boot was superseded.
        const hadCommittedVrm = committedRenderer?.name === name && committedRenderer.type === 'vrm';
        const currentVrmMgr = getAvatarManager('vrm');
        return (!fromSnapshot || hadCommittedVrm) && renderer === 'vrm' && !mounted
            && !currentVrmMgr?._isLoadingModel && !window.isVRMStartupFor?.(name);
    }

    function hasOtherCommittedPageModel(name: string) {
        const owner = committedRenderer;
        if (!owner || owner.name === name || !ownsLocalRenderer()) return false;
        const mounted = getMountedRenderer(owner.type);
        return !!mounted && !mounted.destroyed && owner.objects.has(mounted);
    }

    function hasCommittedPageModel(name: string, revision: number, {
        olderThan = false, pinnedPreview = false, allowPositivePreviewOwner = false,
    } = {}) {
        const config = window.lanlan_config;
        const committedRevision = committedRenderer?.revision || 0;
        const projectedZero = pinnedPreview && revision === 0;
        // An accepted named snapshot may project zero while the model is
        // still owned by a successful positive-revision switch for that role.
        const projectedPositiveOwner = projectedZero && allowPositivePreviewOwner
            && revision === config?.switch_revision && committedRevision > 0;
        const revisionMatches = olderThan
            ? committedRevision > 0 && committedRevision < revision
            : projectedPositiveOwner
                || (committedRevision === revision && (projectedZero || config?.switch_revision === revision));
        if ((!revision && !projectedZero) || !revisionMatches
            || config?.lanlan_name !== name || committedRenderer?.name !== name
            || (S.isSwitchingCatgirl && S._currentSwitchAttemptId !== committedRenderer.attemptId)) return false;
        const type = configuredRenderer(config);
        const mounted = getMountedRenderer(type);
        return type === committedRenderer.type && !!mounted && !mounted.destroyed
            && committedRenderer.objects.has(mounted)
            && !needsCurrentCharacterRecovery(name, { fromSnapshot: true });
    }

    function weakRendererSet(model: Character.MountedObject | null | undefined): Character.RendererSet {
        return new WeakSet(model && typeof model === 'object' ? [model] : []);
    }

    function emitAssistantSpeechCancel(source: string) {
        // 文本可能已进入下一回合；角色切换先取消实际仍在播放的语音。
        var turnId = S.assistantSpeechActiveTurnId || S.assistantTurnId || null;
        S.assistantTurnId = null;
        S.assistantPendingTurnServerId = null;
        S.assistantTurnAwaitingBubble = false;
        S.assistantSpeechActiveTurnId = null;
        // 角色切换路径不走 clearPendingAssistantTurnStart()，要自己清 submit-to-first-chunk marker
        S.pendingTextTurnSubmitAt = 0;
        window.dispatchEvent(new CustomEvent('neko-assistant-speech-cancel', {
            detail: {
                turnId: turnId ? String(turnId) : null,
                source: source || 'character_switch',
                timestamp: Date.now()
            }
        }));
    }

    function markMMDCanvasLoadingSession(canvas: HTMLElement | null, loadingSessionId: string) {
        if (!canvas) return;
        canvas.dataset.mmdLoadingSessionId = String(loadingSessionId);
        canvas.style.display = 'block';
        canvas.style.visibility = 'hidden';
        canvas.style.pointerEvents = 'none';
    }

    function restoreMMDCanvasForLoadingSession(canvas: HTMLElement | null, loadingSessionId: string) {
        if (!canvas) return false;
        if (canvas.dataset.mmdLoadingSessionId !== String(loadingSessionId)) {
            return false;
        }
        delete canvas.dataset.mmdLoadingSessionId;
        canvas.style.display = 'block';
        canvas.style.visibility = 'visible';
        canvas.style.pointerEvents = 'auto';
        return true;
    }

    function clearMMDCanvasLoadingSession(canvas: HTMLElement | null) {
        if (!canvas) return;
        delete canvas.dataset.mmdLoadingSessionId;
        canvas.style.visibility = 'hidden';
        canvas.style.pointerEvents = 'none';
    }

    // ======================================================================
    // handleCatgirlSwitch — main character switching logic
    // ======================================================================

    // The avatar temporarily clears its identity while loading. Keep only the
    // verified target of this attempt; successors use the existing switch queue.
    let activeRename: Character.Rename | null = null;

    /**
     * Handle character (猫娘) switching triggered via WebSocket push.
     * Supports VRM and Live2D dual-model hot-switching.
     *
     * @param {string} newCatgirl - Name of the new character
     * @param {string} oldCatgirl - Name of the previous character
     * @returns {Promise<boolean>} Whether this target was applied (not merely queued).
     */
    async function handleCatgirlSwitch(newCatgirl: string, oldCatgirl: string, options: Character.SwitchOptions = {}): Promise<boolean> {
        // Filter another window's target before recording its revision or replacing the chat.
        const role = window.nekoWindowRole;
        const predecessor = S._pendingCatgirlSwitch?.rename || activeRename;
        const rename = options.rename ? { name: newCatgirl, uid: options.rename.character_uid } : null;
        const applyRename = rename && role?.prepareRename?.(oldCatgirl, newCatgirl, rename.uid, predecessor);
        if (rename ? !applyRename : predecessor || (role && !role.accepts(newCatgirl))) return false;
        const forceReload = !!options.forceReload;
        const recoveryRetry = !!options.recoveryRetry;
        const retryId = typeof options.retryId === 'string' ? options.retryId.trim() : '';
        const switchRevision = typeof options.switchRevision === 'number' && Number.isSafeInteger(options.switchRevision) && options.switchRevision > 0
            ? options.switchRevision
            : 0;
        if (recoveryRetry && !ownsLocalRenderer()) {
            return true;
        }
        console.log('[猫娘切换] ========== 开始切换 ==========');
        console.log('[猫娘切换] 从', oldCatgirl, '切换到', newCatgirl);
        console.log('[猫娘切换] isSwitchingCatgirl:', S.isSwitchingCatgirl);
        let mmdLoadingSessionId = '';
        // 保存旧连接引用，finally 中确保关闭（防止 try 中途 throw 导致永久泄露）
        let _switchOldSocket: Character.Socket | null = null;
        let _switchOldHeartbeat: typeof S.heartbeatInterval = null;
        // MMD→非 MMD 切换时延后 dispose 旧 mmdManager 用的引用：
        // 清理阶段无条件 dispose 会把旧 MMD 实例销毁，但失败回滚仅重启 Live2D ticker /
        // VRM animation——MMD 没有恢复路径，从 MMD 切出去时任一步失败都留下空白模型区。
        // 暂存到 commit 之后 dispose；rollback 时跳过 dispose + 重显容器/按钮。
        let _mmdDeferredDispose: Character.MmdManager | null = null;
        // 恢复延后保留的旧 MMD 实例可见性 + UI（catch rollback / watchdog 超时两条路径
        // 都要走这套逻辑）。canvas 显式 display/visibility/pointerEvents 而非用 helper：
        // clearMMDCanvasLoadingSession 实际是"退役 canvas"，会再次设 visibility:hidden +
        // pointerEvents:none（line 117-119），把刚显式恢复的 mmd-container 又藏回去。
        // restoreMMDCanvasForLoadingSession 有 sessionId 门闩匹配，rollback 时无 token，
        // 也用不上。所以这里直接内联恢复逻辑。
        const _restoreDeferredMmdUi = () => {
            if (!_mmdDeferredDispose || getAvatarManager('mmd') !== _mmdDeferredDispose) return;
            try {
                const mmdContainer = document.getElementById('mmd-container');
                if (mmdContainer) {
                    mmdContainer.style.removeProperty('display');
                    mmdContainer.classList.remove('hidden');
                }
                const mmdCanvas = document.getElementById('mmd-canvas');
                if (mmdCanvas) {
                    delete mmdCanvas.dataset.mmdLoadingSessionId;
                    mmdCanvas.style.display = 'block';
                    mmdCanvas.style.visibility = 'visible';
                    mmdCanvas.style.pointerEvents = 'auto';
                }
                if (typeof _mmdDeferredDispose.setupFloatingButtons === 'function') {
                    _mmdDeferredDispose.setupFloatingButtons();
                }
                if (!_mmdDeferredDispose._isDisposed
                    && !_mmdDeferredDispose._goodbyeClicked
                    && !_mmdDeferredDispose._isInReturnState) {
                    const mmdAdapter = getAvatarAdapter('mmd');
                    if (mmdAdapter && typeof mmdAdapter.resumeRendering === 'function'
                        && mmdAdapter.getManager?.() === _mmdDeferredDispose) {
                        mmdAdapter.resumeRendering();
                    } else if (typeof _mmdDeferredDispose.resumeRendering === 'function') {
                        _mmdDeferredDispose.resumeRendering();
                    }
                }
            } catch (recoveryErr) {
                console.warn('[猫娘切换] MMD UI 恢复出错:', recoveryErr);
            }
            // 旧实例继续作为 active mmdManager；不再 commit 时 dispose。
            _mmdDeferredDispose = null;
        };
        // 恢复尚未退役的旧 VRM 实例可见性与浮动按钮（例如 switch-pending-commit 仅暂停渲染、
        // 隐藏容器并拆除了浮动按钮，随后 PNGTuber 加载失败或超时回滚回旧角色时调用）。
        const _restoreDeferredVrmUi = (options: { skipResume?: boolean } = {}) => {
            if (configuredRenderer(window.lanlan_config) !== 'vrm') return;
            const mgr = window.AvatarRuntimeHost?.getAdapter?.('vrm')?.getManager?.() || window.vrmManager || null;
            if (!mgr || mgr._isDisposed || !mgr.currentModel || !mgr.currentModel.vrm) return;
            if (mgr._goodbyeClicked || mgr._isInReturnState) return;
            try {
                const vrmContainer = document.getElementById('vrm-container');
                if (vrmContainer) {
                    vrmContainer.classList.remove('hidden');
                    vrmContainer.style.display = 'block';
                }
                if (mgr.renderer && mgr.renderer.domElement && mgr.renderer.domElement.style?.display === 'none') {
                    mgr.renderer.domElement.style.display = 'block';
                }
                if (!options.skipResume && !mgr._animationFrameId) {
                    if (typeof mgr.resumeRendering === 'function') {
                        mgr.resumeRendering();
                    } else if (typeof mgr.startAnimation === 'function') {
                        mgr.startAnimation();
                    }
                }
                if (typeof window._restorePausedVrmIdleRotation === 'function') {
                    window._restorePausedVrmIdleRotation(mgr);
                }
                if (typeof mgr.setupFloatingButtons === 'function'
                    && !document.getElementById('vrm-floating-buttons')
                    && !window.nekoYuiGuideSuppressFloatingToolbar) {
                    mgr.setupFloatingButtons();
                }
                if (window.AvatarRuntimeHost
                    && typeof window.AvatarRuntimeHost.markActive === 'function'
                    && (window.AvatarRuntimeHost.getActiveKind?.() !== 'vrm'
                        || window.AvatarRuntimeHost.getLatestRequestedKind?.() !== 'vrm')) {
                    window.AvatarRuntimeHost.markActive('vrm', { source: 'catgirl-switch-rollback' });
                }
            } catch (recoveryErr) {
                console.warn('[猫娘切换] VRM UI 恢复出错:', recoveryErr);
            }
        };
        // dispose 延后保留的旧 MMD 实例，commit / finally 兜底 / watchdog 错配三个路径
        // 都用这个 helper（避免 dispose 调用 + window.mmdManager null 化 + 引用清空的
        // 三步散在多处出现数字后缀的代码重复）。
        const _disposeDeferredMmd = () => {
            if (!_mmdDeferredDispose) return;
            try {
                if (typeof _mmdDeferredDispose.dispose === 'function') {
                    _mmdDeferredDispose.dispose();
                }
            } catch (_e) { /* ignore */ }
            if (window.mmdManager === _mmdDeferredDispose) {
                window.mmdManager = null;
            }
            _mmdDeferredDispose = null;
        };

        const isChatFollower = !supportsLocalModelRuntime();
        let advancedPageRevision = false;
        // forceReload bypasses same-name dedupe, never backend commit order.
        if (switchRevision) {
            const observed = window.getPageSwitchRevision?.() ?? window.lanlan_config?.switch_revision ?? 0;
            const pageRevision = Number.isSafeInteger(observed) && observed > 0 ? observed : 0;
            const stateRevision = typeof S._latestCatgirlSwitchRevision === 'number'
                && Number.isSafeInteger(S._latestCatgirlSwitchRevision)
                ? S._latestCatgirlSwitchRevision
                : 0;
            if (pageRevision > stateRevision) {
                S._latestCatgirlSwitchRevision = pageRevision;
            }
            const latestRevision = Math.max(pageRevision, stateRevision);
            if (switchRevision < latestRevision) {
                console.log('[character switch] stale revision ignored:', switchRevision, latestRevision, newCatgirl);
                if (retryId && ownsLocalRenderer()) {
                    publishModelRecoveryRetrySuperseded(newCatgirl, latestRevision, retryId);
                    publishCurrentModelRecoveryState();
                }
                return false;
            }
            if (isChatFollower && S._committedChatScopeRevision === undefined) {
                S._committedChatScopeRevision = pageRevision;
            }
            if (switchRevision > latestRevision || (isChatFollower && switchRevision > pageRevision)) {
                S._latestCatgirlSwitchRevision = switchRevision;
                if (window.lanlan_config) {
                    advancedPageRevision = switchRevision > pageRevision;
                    window.lanlan_config.switch_revision = switchRevision;
                }
            }
        }

        if (S.isSwitchingCatgirl) {
            const queuedSwitch = S._pendingCatgirlSwitch;
            if (rename) {
                // A verified rename follows its predecessor even after the role
                // stops being the default and no longer has a global revision.
                S._pendingCatgirlSwitch = {
                    newCatgirl,
                    oldCatgirl: queuedSwitch?.rename ? queuedSwitch.oldCatgirl : oldCatgirl,
                    switchRevision,
                    rename,
                };
                return false;
            }
            if (newCatgirl) {
                if (!switchRevision && (queuedSwitch?.switchRevision ?? 0) > 0) {
                    console.log('[猫娘切换] 保留已排队的带版本目标，忽略无版本回执:', newCatgirl);
                    return false;
                }
                // 快速 A→B→A 时，旧逻辑会把第二次请求直接丢掉；而第一轮已经开始清理
                // A 的模型，最终就可能出现“后端已回到 A、前端模型为空”。这里只保留最新
                // 目标（last intent wins），等当前 attempt 收尾后强制重放一次。
                const requiresReload = forceReload
                    || (queuedSwitch?.newCatgirl === newCatgirl && !!queuedSwitch.forceReload);
                const queuedRetryId = retryId
                    || (queuedSwitch?.newCatgirl === newCatgirl ? (queuedSwitch.retryId || '') : '');
                const queuedRecoveryRetry = recoveryRetry
                    || (queuedSwitch?.newCatgirl === newCatgirl && !!queuedSwitch.recoveryRetry);
                S._pendingCatgirlSwitch = {
                    newCatgirl,
                    oldCatgirl,
                    switchRevision,
                    forceReload: requiresReload,
                    recoveryRetry: queuedRecoveryRetry,
                    retryId: queuedRetryId,
                };
                console.log('[猫娘切换] 正在切换中，记录最新待切换目标:', newCatgirl);
            } else {
                console.log('[猫娘切换] 正在切换中且 newCatgirl 为空，忽略');
            }
            return false;
        }
        if (!newCatgirl) return false;

        const currentConfig = window.lanlan_config;
        // Same-character model recovery retries intentionally run the full handleCatgirlSwitch
        // lifecycle so watchdog/stale isolation, renderer cleanup, socket health, and avatar scope
        // tracking stay in one path (and P5 voice-session lines reserved for issue 4474 stay intact).
        if (!forceReload && currentConfig?.lanlan_name === newCatgirl && !needsCurrentCharacterRecovery(newCatgirl, { switchRevision })) {
            const bootstrap = window.__nekoPageModelConfigPending;
            if (switchRevision && bootstrap?.name === newCatgirl && !bootstrap.failed && ownsLocalRenderer()) {
                // A healthy read still owns boot. Remember only the confirmed
                // identity stamp in case that single read later proves stalled.
                bootstrap.receipt = { oldCatgirl, switchRevision };
            }
            // A newer stamped receipt can invalidate the follower's old portrait without reloading the model.
            if (switchRevision) {
                if (isChatFollower) S._committedChatScopeRevision = switchRevision;
                const queuedModelRecovery = options.refreshFollowerModel === true;
                const refreshFollowerTypeOnly = isChatFollower && advancedPageRevision && !queuedModelRecovery;
                // Only replay recovery can re-enter the full switch. An idle
                // follower has no renderer to reload when revalidating its avatar.
                const attemptAtRequest = S._switchAttemptCounter;
                const reloadOnTypeChange = queuedModelRecovery ? (currentRevision: number) => {
                    // Even an unstamped switch to another role can have taken over.
                    if (S._switchAttemptCounter !== attemptAtRequest) return;
                    return handleCatgirlSwitch(newCatgirl, oldCatgirl, {
                        forceReload: true, switchRevision: currentRevision
                    });
                } : undefined;
                window.appChatAvatar?.onCharacterScopeCommitted?.(
                    newCatgirl, switchRevision, queuedModelRecovery || refreshFollowerTypeOnly,
                    undefined, reloadOnTypeChange, refreshFollowerTypeOnly
                );
            }
            if (retryId && ownsLocalRenderer()) {
                publishModelRecoveryState(
                    newCatgirl,
                    false,
                    switchRevision || currentConfig?.switch_revision || 0,
                    'recovered',
                    retryId
                );
            }
            console.log('[猫娘切换] 已经是当前角色', newCatgirl, '，跳过重复事件');
            return true;
        }
        // 若 VRM→PNGTuber 热切换仍处于未提交暂存阶段，校验接力记录身份与令牌，
        // 避免角色切换把临时的 pngtuber 记成切换前配置（失败回滚时导致 VRM 工具栏守卫误拦截）。
        const pendingHotVrmRelay = (() => {
            const relay = window._nekoPendingHotSwitchVrm || null;
            if (!relay || !relay.prevVrmConfig) return null;
            if (String(currentConfig?.model_type || '').trim().toLowerCase() !== 'pngtuber') return null;
            const mgr = window.AvatarRuntimeHost?.getAdapter?.('vrm')?.getManager?.() || window.vrmManager || null;
            if (!mgr || mgr._isDisposed || !mgr.currentModel?.vrm) return null;
            if (relay.manager !== mgr || relay.model !== mgr.currentModel) return null;
            if ((mgr._activeLoadToken ?? null) !== relay.expectedVrmToken) return null;
            const host = window.AvatarRuntimeHost || null;
            const hostToken = (host && typeof host.getSwitchToken === 'function') ? host.getSwitchToken() : null;
            if (relay.expectedHostToken !== null && hostToken !== null && relay.expectedHostToken !== hostToken) {
                return null;
            }
            const hostActiveKind = (host && typeof host.getActiveKind === 'function') ? host.getActiveKind() : null;
            const hostLatestKind = (host && typeof host.getLatestRequestedKind === 'function') ? host.getLatestRequestedKind() : null;
            if ((hostActiveKind && hostActiveKind !== 'vrm' && hostActiveKind !== 'pngtuber')
                || (hostLatestKind && hostLatestKind !== 'vrm' && hostLatestKind !== 'pngtuber')) {
                return null;
            }
            return relay;
        })();
        // 保存切换前的 lanlan_config 三件套用于失败回滚。三个字段都在 fallible await 之前
        // 被乐观写入：lanlan_name 在 line 489（connectWebSocket 之前），model_type / live3d_sub_type
        // 在 line ~234（VRM 模型类型分支判定之前）。任何路径上失败/超时都得整套回滚，否则：
        //   - lanlan_name 不回滚 → 重试同名被入口 dedupe 拦掉
        //   - model_type / live3d_sub_type 不回滚 → 全局类型跟实际仍跑的旧模型不一致，
        //     后续分支走偏（preload 穿透逻辑读这两个字段）
        const previousCharacterConfig = {
            lanlan_name: (currentConfig && currentConfig.lanlan_name) || '',
            model_type: pendingHotVrmRelay
                ? (pendingHotVrmRelay.prevVrmConfig.modelType || 'vrm')
                : ((currentConfig && currentConfig.model_type) || ''),
            live3d_sub_type: pendingHotVrmRelay
                ? (pendingHotVrmRelay.prevVrmConfig.live3dSubType || '')
                : ((currentConfig && currentConfig.live3d_sub_type) || ''),
            vrm_model: pendingHotVrmRelay
                ? (pendingHotVrmRelay.prevVrmConfig.vrmModel || pendingHotVrmRelay.model?.url || '')
                : '',
        };
        const renderer = configuredRenderer(previousCharacterConfig);
        const localModelPage = ownsLocalRenderer();
        let coldTarget: { type: string; before: Character.RendererSet } | null = null;
        let coldVrmLoad: Character.ColdLoad | null = null;
        let pngtuberHiddenByAttempt = false;
        let previousRenderer = rolledBackRenderer?.name === currentConfig?.lanlan_name ? rolledBackRenderer : null;
        // The backend's old and new names can match even if our last attempt rolled back.
        // 确认切换到不同角色后，清空上一任的搜歌任务
        window.invalidatePendingMusicSearch();
        activeRename = rename;
        S.isSwitchingCatgirl = true;
        _switchOldSocket = S.socket;
        _switchOldHeartbeat = S.heartbeatInterval;
        const restorePreviousCharacterConfig = () => {
            rolledBackRenderer = previousRenderer;
            if (failedModelRecovery && failedModelRecovery.name !== previousCharacterConfig.lanlan_name) {
                const clearedRecovery = failedModelRecovery;
                _setFailedModelRecovery(null);
                publishModelRecoveryState(clearedRecovery.name, false, clearedRecovery.switchRevision || 0, 'recovered');
            } else if (localModelPage && (retryId || recoveryRetry) && previousCharacterConfig.lanlan_name === newCatgirl) {
                publishModelRecoveryState(
                    newCatgirl,
                    true,
                    failedModelRecovery?.switchRevision || switchRevision,
                    'retry_failed',
                    retryId
                );
            }
            // A cold switch may time out before VRM has a mounted object to mark.
            const vrmMgrForColdCheck = window.AvatarRuntimeHost?.getAdapter?.('vrm')?.getManager?.() || window.vrmManager || null;
            if (coldVrmLoad && vrmMgrForColdCheck === coldVrmLoad.manager
                && coldVrmLoad.manager._isLoadingModel && coldVrmLoad.manager._activeLoadToken === coldVrmLoad.token) {
                retiredColdVrmLoads.set(coldVrmLoad.manager, coldVrmLoad.token);
            }
            if (coldTarget) {
                const occupant = getMountedRenderer(coldTarget.type);
                if (!occupant || coldTarget.before.has(occupant)) rolledBackRenderer = null;
                else if (!previousRenderer) abandonedColdRenderers.add(occupant);
            }
            if (window.lanlan_config) {
                window.lanlan_config.lanlan_name = previousCharacterConfig.lanlan_name;
                window.lanlan_config.model_type = previousCharacterConfig.model_type;
                window.lanlan_config.live3d_sub_type = previousCharacterConfig.live3d_sub_type;
                if (previousCharacterConfig.vrm_model && !window.vrmModel) {
                    window.vrmModel = previousCharacterConfig.vrm_model;
                }
                if (pendingHotVrmRelay && window._nekoPendingHotSwitchVrm === pendingHotVrmRelay) {
                    window._nekoPendingHotSwitchVrm = null;
                }
                const pngMgrForRollback = window.AvatarRuntimeHost?.getAdapter?.('pngtuber')?.getManager?.() || window.pngtuberManager || null;
                if (pendingHotVrmRelay?.provisionalShown
                    && pngMgrForRollback
                    && typeof pngMgrForRollback.hide === 'function') {
                    try { pngMgrForRollback.hide(); } catch (_e) { /* ignore */ }
                }
                // Roll back the avatar identity, not the high-water mark of observed receipts.
                if (isChatFollower && S._committedChatScopeRevision !== undefined) {
                    window.lanlan_config.switch_revision = S._committedChatScopeRevision;
                }
            }
            if (pngtuberHiddenByAttempt && configuredRenderer(previousCharacterConfig) === 'pngtuber') {
                rolledBackPngtuberName = previousCharacterConfig.lanlan_name;
            }
            window.appChatAvatarState?.rollbackCharacterSwitch(myAttemptId);
            if (isChatFollower) window.appChatAvatar?.resumeRestoredFollowerAvatar?.();
            else window.appChatAvatar?.resumeRestoredOwnerAvatar?.();
        };
        // 给延迟 UI 回调用的角色归属守护：handleCatgirlSwitch 完成后挂着的 setTimeout
        // (line 964/1187/1357 那些 300ms ensure-visible 回调）触发时如果用户已切到别的角色，
        // 旧回调会污染新角色的 UI（比如调 setupFloatingButtons 重建错类型按钮）。
        //
        // 双重守护：
        //   - lanlan_name === newCatgirl：cover 新 attempt 已经把 lanlan_name 改成它的目标
        //   - S._currentSwitchAttemptId === myAttemptId：cover 新 attempt 已接管 attempt id
        //     但还没跑到 line 612 改 lanlan_name 的窗口（line 203 attempt id 接管 vs line 612
        //     lanlan_name 写入之间的几百行代码 + 长 await）。这段窗口里只查 lanlan_name 会
        //     误判"自己还是当前角色"放行旧 setTimeout 的 UI mutation。
        const isStillActiveSwitchTarget = () =>
            S._currentSwitchAttemptId === myAttemptId
            && !!(window.lanlan_config && window.lanlan_config.lanlan_name === newCatgirl);
        console.log('[猫娘切换] 设置 isSwitchingCatgirl = true');

        const drainPendingCatgirlSwitch = (
            pending: Character.PendingSwitch | null | undefined, didCommit: boolean, queuedReason: string,
        ) => {
            activeRename = null;
            if (!pending?.newCatgirl) return;
            const sameCommittedTarget = didCommit && pending.newCatgirl === newCatgirl
                && (!isChatFollower || (window.lanlan_config?.lanlan_name === newCatgirl && !pending.forceReload));
            if (sameCommittedTarget && (pending.switchRevision || 0) <= switchRevision) {
                if (pending.retryId && localModelPage) {
                    publishModelRecoveryState(newCatgirl, false, switchRevision, 'recovered', pending.retryId);
                }
                console.log('[character switch] queued target already satisfied:', newCatgirl, queuedReason);
                return;
            }
            // A newer same-name receipt uses the normal path to advance avatar scope without
            // resetting chat. That path can still reload a missing model; failed or forced
            // attempts keep the full replay even if lanlan_name already matches.
            Promise.resolve().then(() => handleCatgirlSwitch(
                pending.newCatgirl,
                pending.oldCatgirl || '',
                {
                    forceReload: !isChatFollower || !sameCommittedTarget,
                    queuedReason,
                    switchRevision: pending.switchRevision || 0,
                    ...(pending.rename ? { rename: { character_uid: pending.rename.uid } } : {}),
                    recoveryRetry: !!pending.recoveryRetry,
                    retryId: pending.retryId || '',
                    // The first lookup may already have resolved a different model path.
                    refreshFollowerModel: isChatFollower && sameCommittedTarget
                }
            )).catch(err => console.error('[character switch] pending replay failed:', queuedReason, err));
        };

        // Watchdog: 切换路径上有大量没有 timeout 兜底的 await（rAF 循环、wasm reset、模型加载、
        // fetch /api/characters 等）。任何一处永挂都会让 finally 永不执行、isSwitchingCatgirl
        // 永卡 true，后续 broadcast 触发的切换全在前面 isSwitchingCatgirl 早退分支被吞掉，
        // 且 ws 重连也救不回来——只能刷页面。墙钟兜底强制重置标志，让用户能再次触发切换自愈。
        // 45s 留足真实大模型加载空间（VRM/MMD 偶尔 20-30s），又不至于让用户等到放弃。
        //
        // attempt id 归属：watchdog 触发后用户重试新一轮切换时，老 attempt 的 promise 链
        // 如果苏醒走到 finally，会把新 attempt 的标志也一并清掉、放第三次切换并发进来。
        // 给每次切换一个 id，watchdog 和 finally 都只在 id 匹配时才动 isSwitchingCatgirl，
        // 老 attempt 的副作用就被锁在自己 attempt 内。
        const myAttemptId = (S._switchAttemptCounter = (S._switchAttemptCounter || 0) + 1);
        S._currentSwitchAttemptId = myAttemptId;
        // 显式切换完成 flag：lanlan_name 在 line 612 就赋值，远早于 model load / render
        // stabilization 等长 await。如果 watchdog 用 `lanlan_name === newCatgirl` 判 "已完成"，
        // 长 await 永挂超过 45s 时会误判跳过回滚 + toast，但实际 model/UI 没切完——
        // 用户重试同名被 dedupe 拦死卡半切换。改用显式 flag：line 1546 "已切换到"toast 之前
        // 才 set true（这点说明模型/socket/UI/lanlan_config 都到位、只剩 unlockAchievement
        // 等末尾副作用 await），watchdog 检测这个 flag 精准。
        let switchHasCommitted = false;
        let switchedConnectionToTarget = false;
        const hasSwitchedToNewSocket = () => !!(
            switchedConnectionToTarget
            && S.socket
            && S.socket !== _switchOldSocket
        );
        let targetCharacterUid = '';
        let chatUiClearedForSwitch = false;
        let previousReactMessages: Character.ChatMessage[] | null = null;
        let previousReactSwitchSnapshot: object | null = null;
        let previousDocumentTitle = document.title;
        let previousChatTurnState: Character.TurnSnapshot | null = null;
        let previousAssistantTurnLifecycle: Character.TurnLifecycle | null = null;

        const restorePreviousChatUi = () => {
            if (switchHasCommitted) return;
            const wsClosed = typeof WebSocket !== 'undefined' ? WebSocket.CLOSED : 3;
            const wsClosing = typeof WebSocket !== 'undefined' ? WebSocket.CLOSING : 2;
            const oldSocketStillUsable = !!(
                _switchOldSocket
                && _switchOldSocket.readyState !== wsClosed
                && _switchOldSocket.readyState !== wsClosing
            );
            const noNewSocketTookOver = !S.socket || S.socket === _switchOldSocket;
            const socketStillBelongsToOldSession = oldSocketStillUsable && noNewSocketTookOver;
            if (!chatUiClearedForSwitch) {
                // Early failure before chat UI clear: emitAssistantSpeechCancel already
                // cleared S.assistantTurnId / pending server ID / awaiting flag at try entry.
                // Restore them when the original socket still owns the session and no newer
                // turn has taken over.
                if (previousAssistantTurnLifecycle
                        && socketStillBelongsToOldSession
                        && !S.assistantTurnId
                        && !S.assistantPendingTurnServerId
                        && !S.assistantTurnAwaitingBubble) {
                    const pipelineNow = window.AssistantTurnPipeline;
                    const pipeSnap = (pipelineNow && typeof pipelineNow.getSnapshot === 'function')
                        ? pipelineNow.getSnapshot()
                        : null;
                    const activePipeTurnId = (pipeSnap && pipeSnap.turnId)
                        ? String(pipeSnap.turnId)
                        : '';
                    const pipeEndSealed = !!(pipeSnap && pipeSnap.endSealed === true);
                    const prevLifecycleTurnId = previousAssistantTurnLifecycle.assistantTurnId
                        ? String(previousAssistantTurnLifecycle.assistantTurnId)
                        : '';
                    const oldSocketTurnTerminated = Boolean(
                        _switchOldSocket && _switchOldSocket._nekoDroppedTurnTerminal === true
                    );
                    const prevTurnAlreadyCompleted = !!(
                        prevLifecycleTurnId
                        && (S.assistantTurnCompletedId === prevLifecycleTurnId
                            || S.assistantTurnSettledId === prevLifecycleTurnId)
                    );
                    if (!oldSocketTurnTerminated
                            && !pipeEndSealed
                            && !prevTurnAlreadyCompleted
                            && (!activePipeTurnId
                                || !prevLifecycleTurnId
                                || activePipeTurnId === prevLifecycleTurnId)) {
                        if (prevLifecycleTurnId) {
                            S.assistantTurnId = prevLifecycleTurnId;
                        }
                        if (previousAssistantTurnLifecycle.assistantPendingTurnServerId) {
                            S.assistantPendingTurnServerId = previousAssistantTurnLifecycle.assistantPendingTurnServerId;
                        }
                        if (previousAssistantTurnLifecycle.assistantTurnAwaitingBubble) {
                            S.assistantTurnAwaitingBubble = true;
                        }
                        if (!S.assistantTurnRequestId && previousAssistantTurnLifecycle.assistantTurnRequestId) {
                            S.assistantTurnRequestId = previousAssistantTurnLifecycle.assistantTurnRequestId;
                        }
                    }
                }
                return;
            }
            chatUiClearedForSwitch = false;

            try {
                if (typeof previousDocumentTitle === 'string') {
                    document.title = previousDocumentTitle;
                }
                const pipeline = window.AssistantTurnPipeline;
                const hasNewTurnState = !!(
                    pipeline
                    && typeof pipeline.hasActiveTurnState === 'function'
                    && pipeline.hasActiveTurnState()
                );
                const oldSocketDroppedTurnTerminal = Boolean(
                    _switchOldSocket && _switchOldSocket._nekoDroppedTurnTerminal === true
                );
                const prevSnapTurnId = (previousChatTurnState
                    && (previousChatTurnState.turnId || previousChatTurnState.assistantTurnId))
                    ? String(previousChatTurnState.turnId || previousChatTurnState.assistantTurnId)
                    : '';
                const prevSnapAlreadyCompleted = !!(
                    prevSnapTurnId
                    && (S.assistantTurnCompletedId === prevSnapTurnId
                        || S.assistantTurnSettledId === prevSnapTurnId)
                );
                const previousTurnWasUnsealed = !!(
                    previousChatTurnState
                    && !previousChatTurnState.endSealed
                    && (previousChatTurnState.turnId
                        || previousChatTurnState.assistantTurnId
                        || previousChatTurnState.assistantTurnAwaitingBubble)
                );
                const unsealedTurnInvalidated = previousTurnWasUnsealed
                    && (prevSnapAlreadyCompleted || oldSocketDroppedTurnTerminal);
                const canRestoreActiveTurn = socketStillBelongsToOldSession
                    && !hasNewTurnState
                    && !unsealedTurnInvalidated;
                const canRescheduleGalgame = canRestoreActiveTurn
                    && !previousTurnWasUnsealed
                    && !oldSocketDroppedTurnTerminal;
                if (previousReactSwitchSnapshot
                        && window.reactChatWindowHost
                        && typeof window.reactChatWindowHost.restoreSwitchSnapshot === 'function') {
                    window.reactChatWindowHost.restoreSwitchSnapshot(previousReactSwitchSnapshot, {
                        rescheduleGalgame: canRescheduleGalgame,
                        restoreTurnLifecycle: canRestoreActiveTurn,
                    });
                } else if (Array.isArray(previousReactMessages) && window.reactChatWindowHost) {
                    const currentReactState = (typeof window.reactChatWindowHost.getState === 'function')
                        ? window.reactChatWindowHost.getState()
                        : null;
                    const liveReactMessages = (currentReactState && Array.isArray(currentReactState.messages))
                        ? currentReactState.messages
                        : [];
                    const seenIds = new Set(
                        previousReactMessages
                            .map(msg => (msg && msg.id !== undefined && msg.id !== null && msg.id !== '' ? String(msg.id) : ''))
                            .filter(Boolean)
                    );
                    const postClearReactMessages = liveReactMessages.filter(msg => {
                        if (!msg) return false;
                        const msgId = (msg.id !== undefined && msg.id !== null && msg.id !== '') ? String(msg.id) : '';
                        if (!msgId) return true;
                        if (seenIds.has(msgId)) return false;
                        seenIds.add(msgId);
                        return true;
                    });
                    const hasLivePostClearReactMessages = postClearReactMessages.some(
                        msg => Boolean(msg && !(msg.role === 'user' && msg.status === 'failed'))
                    );
                    const settleFallbackStreaming = !canRestoreActiveTurn || hasLivePostClearReactMessages;
                    const normalizedPreviousReactMessages = settleFallbackStreaming
                        ? previousReactMessages.map(msg => (
                            msg && msg.role === 'assistant' && msg.status === 'streaming'
                                ? Object.assign({}, msg, { status: 'sent' })
                                : msg
                        ))
                        : previousReactMessages;
                    const mergedReactMessages = normalizedPreviousReactMessages.concat(postClearReactMessages);
                    if (typeof window.reactChatWindowHost.setMessages === 'function') {
                        window.reactChatWindowHost.setMessages(mergedReactMessages);
                    } else if (typeof window.reactChatWindowHost.appendMessage === 'function') {
                        mergedReactMessages.forEach(msg => {
                            try { window.reactChatWindowHost?.appendMessage?.(msg); } catch (_e) { /* ignore */ }
                        });
                    }
                }
                const droppedClosedGameSessionIds = (noNewSocketTookOver
                    && _switchOldSocket
                    && _switchOldSocket._nekoDroppedClosedGameSessionIds
                    && typeof _switchOldSocket._nekoDroppedClosedGameSessionIds === 'object')
                    ? Object.keys(_switchOldSocket._nekoDroppedClosedGameSessionIds)
                    : [];
                if (droppedClosedGameSessionIds.length > 0
                        && pipeline
                        && typeof pipeline.markClosedGameSession === 'function') {
                    for (const sessionId of droppedClosedGameSessionIds) {
                        pipeline.markClosedGameSession(sessionId);
                    }
                }
                const hasCompletedCaptionSnapshot = !!(
                    previousChatTurnState
                    && (previousChatTurnState.endSealed === true
                        || (previousChatTurnState.compactCaption
                            && previousChatTurnState.compactCaption.isTurnEnded === true))
                );
                if (previousChatTurnState
                        && !hasNewTurnState
                        && noNewSocketTookOver
                        && pipeline
                        && typeof pipeline.restoreSwitchSnapshot === 'function') {
                    if (canRestoreActiveTurn) {
                        pipeline.restoreSwitchSnapshot(previousChatTurnState);
                    } else if (hasCompletedCaptionSnapshot) {
                        pipeline.restoreSwitchSnapshot(previousChatTurnState, { captionOnly: true });
                    }
                }
            } catch (chatRestoreErr) {
                console.warn('[猫娘切换] 恢复聊天 UI 失败:', chatRestoreErr);
            }
        };
        // try 体里 line 486 / 489 / 493 那一段是关键全局副作用区段：S.socket.close()、
        // lanlan_config.lanlan_name = newCatgirl、connectWebSocket()。老 attempt 卡在
        // removeModel/clearAudioQueue 这类无 timeout 的 await 上苏醒后会接着跑这一段，
        // 把新 attempt 刚连的 socket 关掉、把 lanlan_name 覆盖回老目标、用老 lanlan_name
        // 重连——直接把新切换状态打回老角色。在每个关键 await 之后调 throwIfStale 让老
        // attempt 苏醒第一时间被赶进 catch 走 finally，attempt id 校验决定不动门闩。
        const throwIfStale = () => {
            if (S._currentSwitchAttemptId !== myAttemptId) {
                const err: Error & Character.SwitchFailure = new Error('[猫娘切换] attempt ' + myAttemptId + ' superseded（已被新一轮切换取代或 watchdog 超时），中止后续 mutation');
                err.isStaleSwitchAttempt = true;
                throw err;
            }
        };
        let settleSwitchResult: (value: boolean) => void = () => {};
        const switchOutcomePromise = new Promise<boolean>((resolveSwitch) => {
            let outerSettled = false;
            settleSwitchResult = (value) => {
                if (outerSettled) return;
                outerSettled = true;
                resolveSwitch(value);
            };
        });
        const switchWatchdogId = setTimeout(() => {
            if (S._currentSwitchAttemptId !== myAttemptId) return;
            if (S.isSwitchingCatgirl) {
                // 切换可能已实际完成、只是末尾 unlockAchievement 等无关副作用 await 还在跑：
                // line 1481 toast 已 emit + connectWebSocket 已跑 + model 已加载 + lanlan_config
                // 已写入 newCatgirl。此时 watchdog 无脑 restorePreviousCharacterConfig 会把
                // lanlan_config 回滚成旧、socket 收尾把新 ws 关掉，但实际 model/server 都在新——
                // 严重 desync。检测：lanlan_name 已是 newCatgirl 说明已切完，跳过回滚 + socket
                // 收尾，只清门闩 + 收 overlay。
                // 用显式 commit flag 而非 lanlan_name 判定——后者在 line 612 就赋值，远早于
                // model load 等长 await 完成。switchHasCommitted 在 line ~1546 toast 之前才
                // set true，那时模型/socket/UI 都已到位。
                const switchAlreadyCompleted = switchHasCommitted;
                let rolledForwardByWatchdog = false;
                if (switchAlreadyCompleted) {
                    console.warn('[猫娘切换] watchdog 超时 45s，但切换已实际完成（卡在 unlockAchievement 等末尾副作用 await），跳过回滚仅清门闩');
                } else if (hasSwitchedToNewSocket()) {
                    console.error('[猫娘切换] watchdog 超时 45s，新连接已建立但模型加载未完成，保持新角色并标记待恢复');
                    rolledForwardByWatchdog = true;
                    rollForwardAfterConnectionSwitch('watchdog');
                } else {
                    console.error('[猫娘切换] watchdog 超时 45s，强制重置 isSwitchingCatgirl；上一次切换很可能挂在某个无 timeout 的 await（如 _waitForModelVisualStability / oggOpusDecoder.reset / model load）');
                    // 整套回滚 lanlan_config（lanlan_name + model_type + live3d_sub_type），否则
                    // 用户重试同名角色被 dedupe 拦掉、且 model_type 跟实际仍跑的旧模型不一致让
                    // 后续分支走偏。
                    restorePreviousCharacterConfig();
                    restorePreviousChatUi();
                    // socket 收尾：line 529 早期 retire 把 S.socket 置 null，卡死场景下 catch/finally
                    // 永远不到，_switchOldSocket 既不会被关也不会被恢复——orphan 连接到 server，
                    // 同时当前页 S.socket=null 是断联态。复用 catch+finally 的 socket 处理：
                    //   - S.socket=null 且旧 ws 还活着 → 恢复 S.socket = _switchOldSocket（让用户继续旧角色）
                    //   - 新 connectWebSocket 已跑且 S.socket 是新 ws → 直接关旧 _switchOldSocket
                    try {
                        if (_switchOldSocket
                            && _switchOldSocket.readyState !== WebSocket.CLOSED
                            && _switchOldSocket.readyState !== WebSocket.CLOSING) {
                            if (S.socket === null) {
                                _switchOldSocket._nekoDroppedTurnTerminal = false;
                                _switchOldSocket._nekoDroppedClosedGameSessionIds = null;
                                bindSwitchSocket(_switchOldSocket);
                                console.log('[猫娘切换] watchdog 触发，恢复 S.socket 引用到旧连接');
                            } else if (S.socket !== _switchOldSocket) {
                                _switchOldSocket.close();
                            }
                        }
                        if (_switchOldHeartbeat && S.heartbeatInterval !== _switchOldHeartbeat) {
                            clearInterval(_switchOldHeartbeat);
                        }
                    } catch (_e) { /* ignore socket cleanup failures */ }
                    // 渲染与延迟 UI 回滚：只要没有新 socket 接管（包含入口即 S.socket === null
                    // 的跨窗口/断联态），就恢复入口 pauseAllAvatarRuntimesForSwitch 暂停的旧形象
                    // 及延迟隐藏的 VRM/MMD UI；若新 ws 已抢占 S.socket，则 dispose 旧 MMD 避免
                    // 与后端新会话错配及 GPU 泄漏。
                    if (!S.socket || S.socket === _switchOldSocket) {
                        resumePausedAvatarRuntimeOnRollback(getAvatarHost());
                        _restoreDeferredVrmUi({ skipResume: true });
                        _restoreDeferredMmdUi();
                    } else {
                        _disposeDeferredMmd();
                    }
                }
                // 收掉可能还挂着的 MMD loading overlay：watchdog 触发说明某 await 永挂，
                // catch 永远不进，里面 stale 分支的 MMDLoadingOverlay.fail 永远不执行 →
                // overlay 留着 block UI，用户看到 toast 也没法点。这里主动 fail 它。
                // overlay 收尾不区分"已完成 vs 未完成"——已完成路径下 overlay 应该已经被 end 掉，
                // mmdLoadingSessionId 一般已为空；这里只是 defensive 兜底。
                if (mmdLoadingSessionId) {
                    try {
                        window.MMDLoadingOverlay?.fail(mmdLoadingSessionId, { detail: 'switch watchdog timeout' });
                        clearMMDCanvasLoadingSession(document.getElementById('mmd-canvas'));
                    } catch (_e) { /* ignore overlay failures */ }
                    mmdLoadingSessionId = '';
                }
                S.isSwitchingCatgirl = false;
                S._currentSwitchAttemptId = null;
                const pendingSwitch = S._pendingCatgirlSwitch;
                S._pendingCatgirlSwitch = null;
                drainPendingCatgirlSwitch(pendingSwitch, switchAlreadyCompleted, 'watchdog');
                notifySettledSwitch();
                _ensureSocketReconnectIfDropped();
                if (!switchAlreadyCompleted) {
                    try {
                        showStatusToast((window.t && window.t('app.switchCatgirlWatchdog')) || '上次切换似乎卡住了，请再点一次切换', 5000);
                    } catch (_e) { /* ignore toast failures */ }
                }
                if (switchAlreadyCompleted) {
                    settleSwitchResult(
                        window.lanlan_config?.lanlan_name === newCatgirl
                        && (!switchRevision || switchRevision >= (S._latestCatgirlSwitchRevision || 0))
                    );
                } else if (rolledForwardByWatchdog) {
                    settleSwitchResult(false);
                }
                // 已完成路径下不弹"卡住了"toast——line 1481 已 emit 的"已切换到 newCatgirl"是
                // 用户唯一应该看到的状态反馈。
            }
        }, 45000);

        (async () => {
        try {
            window.appChatAvatarState?.beginCharacterSwitch(myAttemptId);
            if (_switchOldSocket) {
                _switchOldSocket._nekoDroppedTurnTerminal = false;
                _switchOldSocket._nekoDroppedClosedGameSessionIds = null;
            }
            previousAssistantTurnLifecycle = {
                assistantTurnId: S.assistantTurnId || null,
                assistantPendingTurnServerId: S.assistantPendingTurnServerId || null,
                assistantTurnAwaitingBubble: Boolean(S.assistantTurnAwaitingBubble),
                assistantTurnRequestId: S.assistantTurnRequestId || null,
            };
            emitAssistantSpeechCancel('character_switch');
            // VRM applyLighting retry ownership token：无论新角色是 VRM/Live2D/MMD 都先刷新。
            // 之前只在 VRM 分支刷的话，VRM→Live2D/MMD 时旧 VRM retry 仍持有相同 token →
            // 继续 mutate vrmManager.scene 灯光（即便 VRM 已隐藏，scene 状态被污染、下次切回
            // VRM 时残留）。这里无条件刷成 attempt 级 token，旧 retry 比对 !== 立刻自杀。
            // 提到 try 顶部还覆盖了"非 VRM 分支也参与 ownership 流转"的语义。
            const currentSwitchId = Symbol();
            window._currentCatgirlSwitchId = currentSwitchId;

            // 0. 紧急制动：立即通过 AvatarRuntimeHost 停止所有活跃渲染循环
            pauseAllAvatarRuntimesForSwitch();

            // 1. 获取新角色的配置（包括 model_type）
            const charResponse = await fetch('/api/characters');
            throwIfStale();
            if (!charResponse.ok) {
                throw new Error('无法获取角色配置');
            }
            const charactersData: Character.CharactersResponse = await charResponse.json();
            throwIfStale();
            const catgirlConfig = charactersData['猫娘']?.[newCatgirl];

            // A later replacement can already own the renamed slot. Keep the old
            // binding unless the fetched target is still the role that was renamed.
            targetCharacterUid = catgirlConfig?._reserved?.character_uid || '';
            if (!catgirlConfig || (rename && targetCharacterUid !== rename.uid)
                || (role?.pinnedName && (!role.pinnedUid || targetCharacterUid !== role.pinnedUid))) {
                throw new Error(`未找到角色 ${newCatgirl} 的配置`);
            }

            const modelType = catgirlConfig.model_type || (catgirlConfig.vrm ? 'vrm' : 'live2d');

            // 检测 live3d 子类型：优先使用 live3d_sub_type（后端权威来源）
            const _sanitize = (v: unknown) => {
                if (v === undefined || v === null) return '';
                const s = String(v).trim();
                const lower = s.toLowerCase();
                if (!s || lower === 'undefined' || lower === 'null') return '';
                return s;
            };
            // mmdPath/vrmPath 在所有 modelType 路径上统一计算（不只 live3d），让下游 VRM/MMD
            // 加载分支可以直接复用一份已 _sanitize 的路径来源（顶层 + _reserved）：
            // - 规范化的 live3d+vrm/mmd 卡：权威路径在 _reserved.avatar.{vrm,mmd}.model_path
            // - legacy 卡（model_type='vrm'，无 live3d_sub_type）：路径在顶层 catgirlConfig.vrm
            // 之前只在 live3d 分支算 vrmPath，legacy VRM 卡走 VRM 分支时 vrmPath='' 让真实
            // 模型路径被吃掉静默 fallback 默认模型，回归 PR 之前的行为，bug 由 review 抓出。
            const mmdPath = _sanitize(catgirlConfig.mmd)
                || _sanitize(catgirlConfig._reserved?.avatar?.mmd?.model_path)
                || '';
            const vrmPath = _sanitize(catgirlConfig.vrm)
                || _sanitize(catgirlConfig._reserved?.avatar?.vrm?.model_path)
                || '';
            let effectiveModelType = modelType;
            if (modelType === 'live3d') {
                const subType = (
                    catgirlConfig._reserved?.avatar?.live3d_sub_type
                    || catgirlConfig.live3d_sub_type
                    || ''
                ).toString().trim().toLowerCase();

                if (subType === 'vrm') {
                    effectiveModelType = 'vrm';
                } else if (subType === 'mmd') {
                    effectiveModelType = 'mmd';
                } else {
                    // sub_type 缺失时根据路径探测
                    if (mmdPath && !vrmPath) {
                        effectiveModelType = 'mmd';
                    } else if (vrmPath) {
                        effectiveModelType = 'vrm';
                    } else {
                        effectiveModelType = 'live2d';
                    }
                }
                console.log('[猫娘切换] live3d 子类型检测:', effectiveModelType, '(subType:', subType, 'mmd:', !!mmdPath, 'vrm:', !!vrmPath, ')');
            }
            console.log('[猫娘切换] effectiveModelType:', effectiveModelType);

            // ⭐ 立即更新 model_type，让 preload 穿透逻辑使用正确的分支
            if (window.lanlan_config) {
                if (effectiveModelType === 'mmd' || effectiveModelType === 'vrm') {
                    window.lanlan_config.model_type = 'live3d';
                    window.lanlan_config.live3d_sub_type = effectiveModelType;
                } else if (effectiveModelType === 'pngtuber') {
                    window.lanlan_config.model_type = 'pngtuber';
                    window.lanlan_config.live3d_sub_type = '';
                } else {
                    window.lanlan_config.model_type = 'live2d';
                    window.lanlan_config.live3d_sub_type = '';
                }
                console.log('[猫娘切换] 已更新 lanlan_config.model_type =', window.lanlan_config.model_type, 'sub_type =', window.lanlan_config.live3d_sub_type);
            }

            // 2. 清理旧模型资源（温和清理，保留基础设施）

            // Capture at teardown: cold boot may have completed during the config read. If A is
            // still cold, only remember a failed attempt that actually installed a different model.
            if (!previousRenderer && localModelPage) {
                const mounted = getMountedRenderer(renderer);
                if (['live2d', 'mmd', 'vrm'].includes(renderer)) {
                    previousRenderer = { name: previousCharacterConfig.lanlan_name, original: weakRendererSet(mounted) };
                }
                if (!mounted) coldTarget = { type: effectiveModelType, before: weakRendererSet(getMountedRenderer(effectiveModelType)) };
            }

            // 清理 VRM 资源（参考 index.html 的清理逻辑）
            try {
                const vrmMgr = getAvatarManager('vrm');

                // 隐藏容器
                const vrmContainer = document.getElementById('vrm-container');
                if (vrmContainer) {
                    vrmContainer.style.display = 'none';
                    vrmContainer.classList.add('hidden');
                }

                // 【关键修复】调用 cleanupUI 来完全清理 VRM UI 资源（包括浮动按钮、锁图标和"请她回来"按钮）
                if (vrmMgr && typeof vrmMgr.cleanupUI === 'function') {
                    vrmMgr.cleanupUI();
                }

                if (vrmMgr) {
                    // 1. 停止动画循环（走 pauseRendering，理由同上：兼容空闲低频模式）
                    if (typeof vrmMgr.pauseRendering === 'function') {
                        vrmMgr.pauseRendering();
                    } else if (vrmMgr._animationFrameId) {
                        cancelAnimationFrame(vrmMgr._animationFrameId);
                        vrmMgr._animationFrameId = null;
                    }

                    // 2. 停止VRM动画并立即清理状态（用于角色切换）
                    if (vrmMgr.animation) {
                        // 立即重置动画状态，不等待淡出完成
                        if (typeof vrmMgr.animation.reset === 'function') {
                            vrmMgr.animation.reset();
                        } else {
                            vrmMgr.animation.stopVRMAAnimation();
                        }
                    }

                    // 3. 清理模型（从场景中移除，但不销毁scene）
                    if (vrmMgr.currentModel && vrmMgr.currentModel.vrm) {
                        const vrm = vrmMgr.currentModel.vrm;
                        if (vrm.scene) {
                            vrm.scene.visible = false;
                            if (vrmMgr.scene) {
                                vrmMgr.scene.remove(vrm.scene);
                            }
                        }
                    }

                    // 4. 清理动画混合器
                    if (vrmMgr.animationMixer) {
                        vrmMgr.animationMixer.stopAllAction();
                        vrmMgr.animationMixer = null;
                    }

                    // 5. 清理场景中剩余的模型对象（但保留光照、相机和控制器）
                    // 注意：vrm.scene 已经在上面（步骤3）从场景中移除了
                    // 这里只需要清理可能残留的其他模型对象
                    if (vrmMgr.scene) {
                        const childrenToRemove: Character.SceneNode[] = [];
                        vrmMgr.scene.children.forEach((child) => {
                            // 只移除模型相关的对象，保留光照、相机和控制器
                            if (!child.isLight && !child.isCamera) {
                                // 检查是否是VRM模型场景（通过检查是否有 SkinnedMesh）
                                if (child.type === 'Group' || child.type === 'Object3D') {
                                    let hasMesh = false;
                                    child.traverse((obj) => {
                                        if (obj.isSkinnedMesh || obj.isMesh) {
                                            hasMesh = true;
                                        }
                                    });
                                    if (hasMesh) {
                                        childrenToRemove.push(child);
                                    }
                                }
                            }
                        });
                        // 移除模型对象
                        childrenToRemove.forEach(child => {
                            vrmMgr.scene?.remove(child);
                        });
                    }

                    // 6. 隐藏渲染器（但不销毁）
                    if (vrmMgr.renderer && vrmMgr.renderer.domElement) {
                        vrmMgr.renderer.domElement.style.display = 'none';
                    }

                    // 7. 重置模型引用
                    vrmMgr.currentModel = null;
                    // 不在这里设置 _goodbyeClicked = true，因为这会永久短路 showCurrentModel
                    // 标志会在 finally 块中统一重置，或在加载新模型时清除
                }

            } catch (e) {
                console.warn('[猫娘切换] VRM 清理出错:', e);
            }

            // 清理 Live2D 资源（参考 index.html 的清理逻辑）
            try {
                const live2dMgr = getAvatarManager('live2d');

                // 隐藏容器
                const live2dContainer = document.getElementById('live2d-container');
                if (live2dContainer) {
                    live2dContainer.style.display = 'none';
                    live2dContainer.classList.add('hidden');
                }

                // 【关键修复】手动清理 Live2D UI 资源（Live2D没有cleanupUI方法）
                // 只有在切换到非Live2D模型时才清理UI
                if (effectiveModelType !== 'live2d') {
                    // 移除浮动按钮
                    const live2dButtons = document.getElementById('live2d-floating-buttons');
                    if (live2dButtons) {
                        if (window._removeNekoFloatingButtonsElement) {
                            window._removeNekoFloatingButtonsElement(live2dButtons);
                        } else {
                            live2dButtons.remove();
                        }
                    }

                    // 移除"请她回来"按钮
                    const live2dReturnBtn = document.getElementById('live2d-return-button-container');
                    if (live2dReturnBtn) live2dReturnBtn.remove();

                    // 清理所有可能残留的 Live2D 锁图标
                    document.querySelectorAll('#live2d-lock-icon').forEach(el => el.remove());
                }

                if (live2dMgr) {
                    // 1. 使用 Live2DManager 的统一清理入口。
                    // 只 destroy currentModel 会绕过 removeModel() 中的 ticker 回调、鼠标跟踪、
                    // idle motion 定时器、浮动按钮 ticker 等清理逻辑；这些残留会在 PIXI ticker
                    // 每帧继续运行，角色卡切换几次后表现为持续低 FPS。
                    if (typeof live2dMgr.removeModel === 'function') {
                        await live2dMgr.removeModel({ skipCloseWindows: true });
                    } else if (live2dMgr.currentModel) {
                        // 兼容兜底：旧版本没有 removeModel 时仍尽量销毁模型。
                        if (typeof live2dMgr.currentModel.destroy === 'function') {
                            live2dMgr.currentModel.destroy({ children: true });
                        }
                        live2dMgr.currentModel = null;
                    }

                    // 2. 停止 ticker（但保留 pixi_app，以便 Live2D 分支加载完成后重启）。
                    // removeModel() 为了让空舞台保持可恢复会重启 ticker；切到非 Live2D 时必须再次停掉。
                    if (live2dMgr.pixi_app && live2dMgr.pixi_app.ticker) {
                        if (effectiveModelType !== 'live2d') {
                            live2dMgr.pixi_app.ticker.stop();
                        }
                    }

                    // 3. 清理舞台残留（但不销毁 pixi_app）
                    if (live2dMgr.pixi_app && live2dMgr.pixi_app.stage) {
                        live2dMgr.pixi_app.stage.removeChildren();
                    }
                }

            } catch (e) {
                if ((e as Character.SwitchFailure | null)?.isStaleSwitchAttempt) throw e;
                console.warn('[猫娘切换] Live2D 清理出错:', e);
            }
            // 内层 try 之外做 stale 检查：line 413 await live2dManager.removeModel 是这一段唯一的
            // long await，stale attempt 可能卡在它的 ticker 回调清理里。在 try 外检查，避免
            // throwIfStale 抛错被上面的 catch 吞成 warn 让 stale attempt 继续往下跑。
            throwIfStale();

            // 清理 MMD 资源
            try {
                const mmdMgr = getAvatarManager('mmd');
                // 隐藏容器
                const mmdContainer = document.getElementById('mmd-container');
                if (mmdContainer) {
                    mmdContainer.style.display = 'none';
                    mmdContainer.classList.add('hidden');
                }
                const mmdCanvas = document.getElementById('mmd-canvas');
                if (mmdCanvas) {
                    clearMMDCanvasLoadingSession(mmdCanvas);
                }

                // 清理 MMD UI 资源（浮动按钮、锁图标等）
                // MMD→MMD 切换时需要完全销毁旧实例，避免新旧 GPU/物理 world 实例并存；
                // MMD→非 MMD 切换时延后到 commit 之后销毁，让中途失败 rollback 还能让旧
                // MMD 模型重新可见——否则用户看到空白模型区只能再切一次或刷新。
                if (mmdMgr && typeof mmdMgr.dispose === 'function') {
                    if (effectiveModelType === 'mmd') {
                        console.log('[猫娘切换] 完全销毁旧 MMD 管理器实例（MMD→MMD）');
                        mmdMgr.dispose();
                        if (window.mmdManager === mmdMgr) {
                            window.mmdManager = null;
                        }
                    } else {
                        _mmdDeferredDispose = mmdMgr;
                        console.log('[猫娘切换] 延后旧 MMD 实例 dispose 到 commit（MMD→', effectiveModelType, '）');
                    }
                }
                if (effectiveModelType !== 'mmd') {
                    document.querySelectorAll('#mmd-floating-buttons, #mmd-lock-icon, #mmd-return-button-container')
                        .forEach(el => {
                            if (window._removeNekoFloatingButtonsElement) {
                                window._removeNekoFloatingButtonsElement(el);
                            } else {
                                el.remove();
                            }
                        });
                }
            } catch (e) {
                console.warn('[猫娘切换] MMD 清理出错:', e);
            }

            try {
                if (renderer === 'pngtuber' && previousCharacterConfig.lanlan_name) {
                    pngtuberHiddenByAttempt = true;
                }
                const pngtuberMgr = getAvatarManager('pngtuber');
                if (pngtuberMgr && typeof pngtuberMgr.hide === 'function') {
                    pngtuberMgr.hide();
                }
                if (typeof window.cleanupPNGTuberOverlayUI === 'function') {
                    window.cleanupPNGTuberOverlayUI();
                }
                const pngtuberContainer = document.getElementById('pngtuber-container');
                if (pngtuberContainer) {
                    pngtuberContainer.style.display = 'none';
                    pngtuberContainer.classList.add('hidden');
                }
            } catch (e) {
                console.warn('[猫娘切换] PNGTuber 清理出错:', e);
            }

            // 3. 准备新环境
            showStatusToast(window.t ? window.t('app.switchingCatgirl', { name: newCatgirl }) : `正在切换到 ${newCatgirl}...`, 3000);

            // 先退役旧 socket，让它后续的 onmessage / onclose 在清空会话期间直接走 stale guard。
            // 保留 _nekoDroppedTurnTerminal / _nekoDroppedClosedGameSessionIds，避免丢失配置等待期间已收到的终态事件。
            if (_switchOldSocket && S.socket === _switchOldSocket) {
                bindSwitchSocket(null);
            }

            // 先保存旧角色聊天 UI 与全局 turn 状态快照，以便未 commit 前失败回滚时恢复
            previousReactSwitchSnapshot = (window.reactChatWindowHost && typeof window.reactChatWindowHost.captureSwitchSnapshot === 'function')
                ? window.reactChatWindowHost.captureSwitchSnapshot()
                : null;
            const reactState = (window.reactChatWindowHost && typeof window.reactChatWindowHost.getState === 'function')
                ? window.reactChatWindowHost.getState()
                : null;
            previousReactMessages = (reactState && Array.isArray(reactState.messages))
                ? reactState.messages.slice()
                : null;
            const turnPipeline = window.AssistantTurnPipeline;
            previousChatTurnState = (turnPipeline && typeof turnPipeline.captureSwitchSnapshot === 'function')
                ? turnPipeline.captureSwitchSnapshot()
                : null;
            if (previousChatTurnState && typeof previousChatTurnState === 'object' && previousAssistantTurnLifecycle) {
                const prevLifecycleTurnId = previousAssistantTurnLifecycle.assistantTurnId
                    ? String(previousAssistantTurnLifecycle.assistantTurnId)
                    : '';
                const snapTurnId = previousChatTurnState.turnId
                    ? String(previousChatTurnState.turnId)
                    : '';
                const oldSocketTurnTerminated = Boolean(
                    _switchOldSocket && _switchOldSocket._nekoDroppedTurnTerminal === true
                );
                const prevTurnAlreadyCompleted = !!(
                    prevLifecycleTurnId
                    && (S.assistantTurnCompletedId === prevLifecycleTurnId
                        || S.assistantTurnSettledId === prevLifecycleTurnId)
                );
                if (!oldSocketTurnTerminated
                        && !previousChatTurnState.endSealed
                        && !prevTurnAlreadyCompleted
                        && (!snapTurnId || !prevLifecycleTurnId || snapTurnId === prevLifecycleTurnId)) {
                    if (!previousChatTurnState.assistantTurnId && prevLifecycleTurnId) {
                        previousChatTurnState.assistantTurnId = prevLifecycleTurnId;
                    }
                    if (!previousChatTurnState.assistantPendingTurnServerId && previousAssistantTurnLifecycle.assistantPendingTurnServerId) {
                        previousChatTurnState.assistantPendingTurnServerId = previousAssistantTurnLifecycle.assistantPendingTurnServerId;
                    }
                    if (!previousChatTurnState.assistantTurnAwaitingBubble && previousAssistantTurnLifecycle.assistantTurnAwaitingBubble) {
                        previousChatTurnState.assistantTurnAwaitingBubble = true;
                    }
                    if (!previousChatTurnState.assistantTurnRequestId && previousAssistantTurnLifecycle.assistantTurnRequestId) {
                        previousChatTurnState.assistantTurnRequestId = previousAssistantTurnLifecycle.assistantTurnRequestId;
                    }
                }
            }
            // Phase 1 终态标记已由上面的回填守卫消费完毕；此处紧接 S.socket = null 同步复位，
            // 避免配置等待期间旧回合的终态标记泄漏至 Phase 2 回滚并误杀快照边界前已启动/结案的新回合。
            if (_switchOldSocket) {
                _switchOldSocket._nekoDroppedTurnTerminal = false;
            }
            chatUiClearedForSwitch = true;

            // 清空聊天记录和相关全局状态（流式状态统一走 AssistantTurnPipeline）
            if (window.reactChatWindowHost && typeof window.reactChatWindowHost.clearMessages === 'function') {
                window.reactChatWindowHost.clearMessages();
            }
            if (typeof window._resetReactChatSwitchState === 'function') {
                window._resetReactChatSwitchState();
            } else if (turnPipeline && typeof turnPipeline.reset === 'function') {
                turnPipeline.reset('character-switch');
            }
            window.assistantReplyCurrentTurnId = null;
            // 重置语音模式用户转录合并追踪
            S.lastVoiceUserMessage = null;
            S.lastVoiceUserMessageTime = 0;
            // 丢弃切换前已经入站但尚未消费的旧 TTS 数据
            S.incomingAudioEpoch += 1;
            S.incomingAudioBlobQueue = [];
            S.pendingAudioChunkMetaQueue = [];

            // 清理连接与状态
            if (S.autoReconnectTimeoutId) { clearTimeout(S.autoReconnectTimeoutId); S.autoReconnectTimeoutId = null; }
            if (S.isRecording) {
                stopRecording();
                syncFloatingMicButtonState(false);
                syncFloatingScreenButtonState(false);
            }
            //  等待清空音频队列完成，避免竞态条件
            await clearAudioQueue();
            throwIfStale();
            if (S.isTextSessionActive) S.isTextSessionActive = false;

            // 关键全局副作用区段开始：S.socket / lanlan_config / connectWebSocket。
            // 老 attempt 苏醒到这里若已 stale，绝对不能再动这些——会把新 attempt 的
            // socket 关掉、lanlan_name 覆盖回老目标、用老 lanlan_name 重连。
            throwIfStale();
            if (S.socket) S.socket.close();
            // 不在这里 clear 旧 heartbeat：新 connectWebSocket onopen（app-websocket.js
            // line 594-602）会自己 clearInterval + 重建。中途 close 完老 ws 还没等到新
            // onopen 这段窗口里，老 heartbeat 的 callback 已 fail-safe 检查
            // `S.socket && readyState === OPEN`，老 ws CLOSING / 新 ws CONNECTING / null
            // 期间都直接跳过，无害。
            // 关键：rollback 路径上（catch line ~1645 / watchdog line ~301 把 S.socket 从
            // null 恢复回 _switchOldSocket）老 heartbeat 必须仍活着，否则即便 socket 塞
            // 回去也没有保活，连接很快被 server idle timeout 关掉、用户失败切角色后看到
            // 莫名断线重连——pre-existing 自 PR #1167 引入 socket rollback 但漏了 heartbeat
            // 重启的这一脉。finally line ~1762 的 `S.heartbeatInterval !== _switchOldHeartbeat`
            // 已正确区分"成功路径 onopen 替换了 heartbeat → 关老的"和"失败路径 onopen 没
            // 跑过 → 不动"，所以删掉这里的提前 clear 不会引入 success-path 残留。

            window.lanlan_config.lanlan_name = newCatgirl;

            await new Promise<void>(resolve => setTimeout(resolve, 100));
            throwIfStale();
            S._pendingGreetingSwitch = true;  // 标记为切换连接，onopen 时发送 greeting_check
            connectWebSocket();
            switchedConnectionToTarget = true;
            document.title = `${newCatgirl} Terminal - Project N.E.K.O.`;

            // 4. 根据模型类型加载相应的模型
            console.log('[猫娘切换] 检测到模型类型:', modelType, '有效类型:', effectiveModelType);
            window.__nekoTemporaryAvatarOverrideToken = (Number(window.__nekoTemporaryAvatarOverrideToken) || 0) + 1;
            window.__nekoTemporaryAvatarOverrideActive = false;
            if (!supportsLocalModelRuntime()) {
                console.log('[猫娘切换] 当前页面不加载本地模型，跳过模型热切换');
                // chat.html 不走模型分支，在此显式恢复 composer（兜底 onclose 路径）
                if (!isMainUIHiddenByModelManager() && typeof window.syncVoiceChatComposerHidden === 'function') {
                    window.syncVoiceChatComposerHidden(false);
                }
            } else if (effectiveModelType === 'pngtuber') {
                console.log('[猫娘切换] 进入PNGTuber加载分支');
                const rawPngtuber = catgirlConfig._reserved?.avatar?.pngtuber || catgirlConfig.pngtuber || {};
                const pngtuberConfig = Object.assign({}, rawPngtuber);
                if (!pngtuberConfig.idle_image) {
                    pngtuberConfig.idle_image = _sanitize(rawPngtuber.idle_image)
                        || _sanitize(catgirlConfig.pngtuber_idle_image)
                        || _sanitize(catgirlConfig.pngtuber)
                        || '';
                }
                if (!pngtuberConfig.talking_image) {
                    pngtuberConfig.talking_image = _sanitize(rawPngtuber.talking_image)
                        || _sanitize(catgirlConfig.pngtuber_talking_image)
                        || '';
                }
                if (!window.PNGTuberManager || typeof window.loadPNGTuberAvatar !== 'function') {
                    throw new Error('PNGTuber runtime not loaded');
                }
                if (window.lanlan_config) {
                    window.lanlan_config.pngtuber = Object.assign({}, pngtuberConfig);
                }
                let pngtuberSwitchResult: Character.PngTuberResult = {};
                const runPngtuberSwitchLoad = async () => {
                    pngtuberSwitchResult = {};
                    await window.loadPNGTuberAvatar!(pngtuberConfig, {
                        isCurrent: () => S._currentSwitchAttemptId === myAttemptId,
                        skipMarkActive: Boolean(getAvatarHost()?.hasAdapter?.('pngtuber')),
                        resultTarget: pngtuberSwitchResult
                    });
                    throwIfStale();
                };
                await runPngtuberSwitchLoad();
                if (pngtuberSwitchResult.stale === true) {
                    // throwIfStale() 已通过，说明角色切换归属仍在本次 attempt；
                    // 仅可能被非角色切换来源推进了 pngtuberLoadSequence，重试一次避免误报切换失败。
                    await runPngtuberSwitchLoad();
                }
                if (pngtuberSwitchResult.stale === true) {
                    throw new Error('PNGTuber switch load superseded');
                }
                if (pngtuberSwitchResult.aborted === true) {
                    throw new Error('PNGTuber switch load aborted');
                }
                if (pngtuberSwitchResult.mounted === false && pngtuberSwitchResult.reason === 'load-failed') {
                    throw new Error('PNGTuber model load failed');
                }
                // 清除 goodbyeClicked 标志并恢复渲染（pauseAllAvatarRuntimesForSwitch 会在入口暂停单例 pngtuberManager）
                const loadedPngMgr = getAvatarManager('pngtuber');
                if (loadedPngMgr) {
                    loadedPngMgr._goodbyeClicked = false;
                }
                const loadedPngAdapter = getAvatarAdapter('pngtuber');
                if (loadedPngAdapter && typeof loadedPngAdapter.resumeRendering === 'function') {
                    loadedPngAdapter.resumeRendering();
                } else if (loadedPngMgr && typeof loadedPngMgr.resumeRendering === 'function') {
                    loadedPngMgr.resumeRendering();
                }
                resetAvatarLockForCharacterSwitch('pngtuber');
                restoreChatComposerUnlessModelManagerHidden();
            } else if (effectiveModelType === 'vrm') {
                // 加载 VRM 模型（currentSwitchId 在 try 顶部已无条件刷过，VRM 分支直接复用）
                console.log('[猫娘切换] 进入VRM加载分支');

                // VRM 模型路径解析：复用前面已 _sanitize 的 vrmPath（涵盖 _reserved.avatar
                // .vrm.model_path 和顶层 catgirlConfig.vrm 两条来源，无论 modelType=='live3d'
                // 还是 legacy 'vrm' 都会被填充），与 MMD 分支 `mmdModelPath = mmdPath || ...`
                // 对偶。
                // 不再在 VRM 分支自己重新解析顶层 catgirlConfig.vrm——规范化为 live3d+vrm
                // 子类型的角色卡没有顶层 vrm 字段（其权威来源是 _reserved.avatar.vrm.model_path），
                // 原本只看顶层会把它误判成"未配置"，触发 fallback 默认模型 + auto-repair PUT
                // 写 model_type='vrm' + 顶层 vrm 字段把规范化卡反向反规范化、污染后端配置。
                let vrmModelPath = vrmPath || '';

                // 仅 legacy（catgirlConfig.model_type === 'vrm'）格式参与 auto-repair：规范化
                // live3d+vrm 卡走到 fallback 时不应触发 PUT，否则反向反规范化把 model_type
                // 改回 'vrm'、写入顶层 vrm 字段，破坏 PR #510 后采用的 live3d 规范化格式。
                const isLegacyVrmCard = catgirlConfig.model_type === 'vrm';
                const hasVrmField = Object.prototype.hasOwnProperty.call(catgirlConfig, 'vrm');
                const vrmValue = catgirlConfig.vrm;
                // 检查顶层 vrm 字段是否是字符串 "undefined"/"null" 等无效字面值（仅用于决定
                // 是否触发 auto-repair 警告/PUT，不影响 vrmModelPath 解析——后者已由前置
                // _sanitize 处理）
                let isVrmValueInvalid = false;
                if (hasVrmField && vrmValue !== undefined && vrmValue !== null) {
                    const rawStr = typeof vrmValue === 'string' ? vrmValue : String(vrmValue);
                    const trimmed = rawStr.trim();
                    const lowerTrimmed = trimmed.toLowerCase();
                    isVrmValueInvalid = trimmed === ''
                        || lowerTrimmed === 'undefined'
                        || lowerTrimmed === 'null'
                        || lowerTrimmed.includes('undefined')
                        || lowerTrimmed.includes('null');
                }

                // 如果路径仍无效，使用默认模型
                if (!vrmModelPath) {
                    // effectiveModelType === 'vrm' 才进入这一分支：legacy（model_type='vrm'）
                    // 和规范化（live3d+vrm 子类型）两条路径都走默认模型 fallback。
                    // 改用 effectiveModelType 而非 catgirlConfig.model_type：规范化卡 model_type
                    // 是 'live3d'，原条件会让它走错误抛出分支拒载；现在统一 fallback 到默认。
                    vrmModelPath = '/static/vrm/sister1.0.vrm';

                    if (hasVrmField && vrmValue !== undefined && vrmValue !== null && !isVrmValueInvalid) {
                        // 走到这一分支说明顶层 vrm 字段值看起来合法但 _sanitize 没让它进 vrmPath
                        // ——理论上不该发生，留着诊断
                        const vrmValueStr = typeof vrmValue === 'string' ? `"${vrmValue}"` : String(vrmValue);
                        console.warn(`[猫娘切换] VRM 模型路径无效 (${vrmValueStr})，使用默认模型`);
                    } else {
                        console.info('[猫娘切换] VRM 模型路径未配置或无效，使用默认模型');

                        // auto-repair：仅 legacy 卡 + 顶层 vrm 字段是 "undefined" 字面值时触发。
                        // 规范化卡（live3d+vrm 子类型）跳过：PUT 写 model_type='vrm' + 顶层 vrm
                        // 会反向反规范化，污染后端配置；规范化卡的权威来源是 _reserved.avatar.vrm
                        // .model_path，正常路径下根本不该走到 fallback（vrmPath 已经覆盖）。
                        if (isLegacyVrmCard && hasVrmField && isVrmValueInvalid && typeof vrmValue === 'string') {
                            try {
                                // VRM 自动修复 PUT 是对后端配置的持久化写入。如果切换在
                                // PUT/json 两个 await 之间被新 attempt 顶掉，旧 attempt 仍替
                                // 过期目标 newCatgirl 写后端默认 VRM 路径，污染后端配置。
                                // 在每个 await 后立刻 stale check，stale 时让 catch 走 stale
                                // 分支静默退出（catch 已加 isStaleSwitchAttempt rethrow 兜底）。
                                const fixResponse = await fetch(`/api/characters/catgirl/l2d/${encodeURIComponent(newCatgirl)}`, {
                                    method: 'PUT',
                                    headers: { 'Content-Type': 'application/json' },
                                    body: JSON.stringify({
                                        model_type: 'vrm',
                                        vrm: vrmModelPath  // 使用默认模型路径
                                    })
                                });
                                throwIfStale();
                                if (fixResponse.ok) {
                                    const fixResult: { success: boolean } = await fixResponse.json();
                                    throwIfStale();
                                    if (fixResult.success) {
                                        console.log(`[猫娘切换] 已自动修复角色 ${newCatgirl} 的 VRM 模型路径配置（从 "undefined" 修复为默认模型）`);
                                    }
                                }
                            } catch (fixError) {
                                if ((fixError as Character.SwitchFailure | null)?.isStaleSwitchAttempt) throw fixError;
                                console.warn('[猫娘切换] 自动修复配置时出错:', fixError);
                            }
                        }
                    }
                    console.info('[猫娘切换] 使用默认 VRM 模型:', vrmModelPath);
                }

                // 确保 VRM 管理器已初始化
                const existingVrmMgr = getAvatarManager('vrm');
                console.log('[猫娘切换] 检查VRM管理器 - 存在:', !!existingVrmMgr, '已初始化:', existingVrmMgr?._isInitialized);

                // 等待 VRM 模块加载（双保险：事件 + 轮询）
                // VRMManager 与 VRMCore 由 vrm-init.js 并行加载，加载顺序不确定；
                // 只检查 VRMManager 会在 VRMCore 未就绪时放行，导致 initThreeJS
                // 抛 "VRMCore 尚未加载"。因此就绪条件需同时覆盖两者。
                const isVRMRuntimeReady = () =>
                    typeof window.VRMManager !== 'undefined' &&
                    typeof window.VRMCore !== 'undefined';

                if (!isVRMRuntimeReady()) {
                    await new Promise<void>((resolve, reject) => {
                        // 先检查是否已经就绪（事件可能已经发出）
                        if (isVRMRuntimeReady()) {
                            return resolve();
                        }

                        let resolved = false;
                        const timeoutId = setTimeout(() => {
                            if (!resolved) {
                                resolved = true;
                                reject(new Error('VRM 模块加载超时'));
                            }
                        }, 5000);

                        // 方法1：监听事件
                        const eventHandler = () => {
                            if (!resolved && isVRMRuntimeReady()) {
                                resolved = true;
                                clearTimeout(timeoutId);
                                window.removeEventListener('vrm-modules-ready', eventHandler);
                                resolve();
                            }
                        };
                        window.addEventListener('vrm-modules-ready', eventHandler, { once: true });

                        // 方法2：轮询检查（双保险）
                        const pollInterval = setInterval(() => {
                            if (isVRMRuntimeReady()) {
                                if (!resolved) {
                                    resolved = true;
                                    clearTimeout(timeoutId);
                                    clearInterval(pollInterval);
                                    window.removeEventListener('vrm-modules-ready', eventHandler);
                                    resolve();
                                }
                            }
                        }, 100); // 每100ms检查一次

                        // 清理轮询（在超时或成功时）
                        const originalResolve = resolve;
                        const originalReject = reject;
                        resolve = (...args) => {
                            clearInterval(pollInterval);
                            originalResolve(...args);
                        };
                        reject = (...args) => {
                            clearInterval(pollInterval);
                            originalReject(...args);
                        };
                    });
                }
                // VRMRuntimeReady wait（5s timeout）resolve 后立刻做 stale 检查：stale attempt
                // 苏醒后接下来的 vrmManager 创建 / canvas 创建 / initThreeJS 都会 mutate 共享
                // three.js 状态，必须在调任何 mutation 之前拦下，否则即便 line 723 的 throwIfStale
                // 抛错，污染已经发生了。
                throwIfStale();

                let vrmMgr = getAvatarManager('vrm');
                if (!vrmMgr) {
                    vrmMgr = new window.VRMManager();
                    window.vrmManager = vrmMgr;
                }
                // 每次都清除 goodbyeClicked 标志，确保新模型可以正常显示
                vrmMgr._goodbyeClicked = false;

                // 确保容器和 canvas 存在，并初始化 Three.js 场景。
                // 即使 vrmManager 已初始化也要调用 initThreeJS：在已初始化时是幂等的，
                // 但会无条件恢复容器/canvas 可见性——修复在 Live2D/VRM 反复切换后，
                // 容器/canvas 仍保持 display:none 导致 VRM 模型加载不出来的问题。
                {
                    const vrmContainerEl = document.getElementById('vrm-container');
                    if (vrmContainerEl && !vrmContainerEl.querySelector('canvas')) {
                        const canvas = document.createElement('canvas');
                        canvas.id = 'vrm-canvas';
                        vrmContainerEl.appendChild(canvas);
                    }
                }
                const lightingConfig = catgirlConfig.lighting || null;
                await vrmMgr.initThreeJS('vrm-canvas', 'vrm-container', lightingConfig);
                throwIfStale();

                // 转换路径为 URL（基本格式处理，vrm-core.js 会处理备用路径）
                // 再次验证 vrmModelPath 的有效性
                if (!vrmModelPath ||
                    vrmModelPath === 'undefined' ||
                    vrmModelPath === 'null' ||
                    (typeof vrmModelPath === 'string' && (vrmModelPath.trim() === '' || vrmModelPath.includes('undefined')))) {
                    console.error('[猫娘切换] vrmModelPath 在路径转换前无效，使用默认模型:', vrmModelPath);
                    vrmModelPath = '/static/vrm/sister1.0.vrm';
                }

                let modelUrl = vrmModelPath;

                // 确保 modelUrl 是有效的字符串
                if (typeof modelUrl !== 'string' || !modelUrl) {
                    console.error('[猫娘切换] modelUrl 不是有效字符串，使用默认模型:', modelUrl);
                    modelUrl = '/static/vrm/sister1.0.vrm';
                }

                // Preserve HTTP(S) before treating a colon as a drive marker.
                const remoteModelUrl = /^https?:\/\//i.test(modelUrl);
                // 处理 Windows 路径：提取文件名并转换为 Web 路径
                if (!remoteModelUrl && (modelUrl.includes('\\') || modelUrl.includes(':'))) {
                    const filename = modelUrl.split(/[\\/]/).pop();
                    if (filename && filename !== 'undefined' && filename !== 'null' && !filename.includes('undefined')) {
                        modelUrl = `/user_vrm/${filename}`;
                    } else {
                        console.error('[猫娘切换] Windows 路径提取的文件名无效，使用默认模型:', filename);
                        modelUrl = '/static/vrm/sister1.0.vrm';
                    }
                } else if (!remoteModelUrl && !modelUrl.startsWith('http') && !modelUrl.startsWith('/')) {
                    // 相对路径，添加 /user_vrm/ 前缀
                    // 再次验证 modelUrl 的有效性
                    if (modelUrl !== 'undefined' && modelUrl !== 'null' && !modelUrl.includes('undefined')) {
                        modelUrl = `/user_vrm/${modelUrl}`;
                    } else {
                        console.error('[猫娘切换] 相对路径无效，使用默认模型:', modelUrl);
                        modelUrl = '/static/vrm/sister1.0.vrm';
                    }
                } else if (!remoteModelUrl) {
                    // 确保路径格式正确（统一使用正斜杠）
                    modelUrl = modelUrl.replace(/\\/g, '/');
                }

                // 最终验证：确保 modelUrl 不包含 "undefined" 或 "null"
                if (typeof modelUrl !== 'string' ||
                    (!remoteModelUrl && (modelUrl.includes('undefined') || modelUrl.includes('null'))) ||
                    modelUrl.trim() === '') {
                    console.error('[猫娘切换] 路径转换后仍包含无效值，使用默认模型:', modelUrl);
                    modelUrl = '/static/vrm/sister1.0.vrm';
                }

                // Character configuration stores raw filenames; encode only at the URL boundary.
                if (/^\/(?:user_vrm|static\/vrm|workshop)\//.test(modelUrl)) {
                    modelUrl = modelUrl.split('/').map(encodeURIComponent).join('/');
                }
                // 加载 VRM 模型（vrm-core.js 内部已实现备用路径机制，会自动尝试 /user_vrm/ 和 /static/vrm/）
                console.log('[猫娘切换] 开始加载VRM模型:', modelUrl);
                const manager = getAvatarManager('vrm')!;
                const cold = coldTarget?.type === 'vrm' && !manager.currentModel?.vrm;
                const loading = manager.loadModel(modelUrl);
                if (cold) coldVrmLoad = { manager, token: manager._activeLoadToken };
                await loading;
                throwIfStale();
                console.log('[猫娘切换] VRM模型加载完成');
                resetAvatarLockForCharacterSwitch('vrm');

                // 【关键修复】确保VRM渲染循环已启动。历史上这里调用的
                // startAnimation() 在 VRMManager 上并不存在（typeof 守卫下静默
                // no-op）；真正的恢复 API 是 resumeRendering()——空闲低频模式引入
                // pauseRendering 停链后，这条兜底必须真的能把循环拉起来。
                const activeVrmMgr = getAvatarManager('vrm');
                if (activeVrmMgr && !activeVrmMgr._animationFrameId) {
                    console.log('[猫娘切换] VRM渲染循环未启动，手动启动');
                    if (typeof activeVrmMgr.resumeRendering === 'function') {
                        activeVrmMgr.resumeRendering();
                    } else if (typeof activeVrmMgr.startAnimation === 'function') {
                        activeVrmMgr.startAnimation();
                    }
                } else {
                    console.log('[猫娘切换] VRM渲染循环已启动，ID:', activeVrmMgr?._animationFrameId);
                }

                // 应用角色的光照配置（currentSwitchId 在 VRM 分支顶部已刷新）
                if (catgirlConfig.lighting && activeVrmMgr) {
                    const lighting = catgirlConfig.lighting;

                    // 确保光照已初始化，如果没有则等待（添加最大重试次数和切换取消条件）
                    let applyLightingRetryCount = 0;
                    const MAX_RETRY_COUNT = 50; // 最多重试50次（5秒）
                    let applyLightingTimerId: ReturnType<typeof setTimeout> | null = null;

                    const applyLighting = () => {
                        // 检查是否切换已被取消（新的切换已开始）
                        if (window._currentCatgirlSwitchId !== currentSwitchId) {
                            if (applyLightingTimerId) {
                                clearTimeout(applyLightingTimerId);
                                applyLightingTimerId = null;
                            }
                            return;
                        }

                        const lightMgr = getAvatarManager('vrm');
                        if (lightMgr?.ambientLight && lightMgr?.mainLight &&
                            lightMgr?.fillLight && lightMgr?.rimLight) {
                            // 引用全局唯一默认值（定义于 vrm-core.js）
                            const defaultLighting = window.VRM_DEFAULT_LIGHTING || {
                                ambient: 0.83, main: 1.91, fill: 0.0,
                                rim: 0.0, top: 0.0, bottom: 0.0
                            };

                            if (lightMgr.ambientLight) {
                                lightMgr.ambientLight.intensity = lighting.ambient ?? defaultLighting.ambient;
                            }
                            if (lightMgr.mainLight) {
                                lightMgr.mainLight.intensity = lighting.main ?? defaultLighting.main;
                            }
                            if (lightMgr.fillLight) {
                                lightMgr.fillLight.intensity = lighting.fill ?? defaultLighting.fill;
                            }
                            if (lightMgr.rimLight) {
                                lightMgr.rimLight.intensity = lighting.rim ?? defaultLighting.rim;
                            }
                            if (lightMgr.topLight) {
                                lightMgr.topLight.intensity = lighting.top ?? defaultLighting.top;
                            }
                            if (lightMgr.bottomLight) {
                                lightMgr.bottomLight.intensity = lighting.bottom ?? defaultLighting.bottom;
                            }

                            // 应用描边粗细设置
                            if (lighting.outlineWidthScale !== undefined && typeof applyVRMOutlineWidth === 'function') {
                                applyVRMOutlineWidth(lighting.outlineWidthScale, lightMgr);
                            }

                            // 强制渲染一次，确保光照立即生效
                            if (lightMgr.renderer && lightMgr.scene && lightMgr.camera) {
                                lightMgr.renderer.render(lightMgr.scene, lightMgr.camera);
                            }

                            // 成功应用，清理定时器
                            if (applyLightingTimerId) {
                                clearTimeout(applyLightingTimerId);
                                applyLightingTimerId = null;
                            }
                        } else {
                            // 光照未初始化，延迟重试（但限制重试次数）
                            applyLightingRetryCount++;
                            if (applyLightingRetryCount < MAX_RETRY_COUNT) {
                                applyLightingTimerId = setTimeout(applyLighting, 100);
                            } else {
                                console.warn('[猫娘切换] 光照应用失败：已达到最大重试次数');
                                if (applyLightingTimerId) {
                                    clearTimeout(applyLightingTimerId);
                                    applyLightingTimerId = null;
                                }
                            }
                        }
                    };

                    applyLighting();
                }

                if (window.LanLan1) {
                    window.LanLan1.live2dModel = null;
                    window.LanLan1.currentModel = null;
                }

                // 显示 VRM 容器

                const vrmContainer = document.getElementById('vrm-container');
                const live2dContainer = document.getElementById('live2d-container');

                console.log('[猫娘切换] 显示VRM容器 - vrmContainer存在:', !!vrmContainer, 'live2dContainer存在:', !!live2dContainer);

                if (vrmContainer) {
                    vrmContainer.classList.remove('hidden');
                    vrmContainer.style.display = 'block';
                    vrmContainer.style.visibility = 'visible';
                    vrmContainer.style.removeProperty('pointer-events');
                    console.log('[猫娘切换] VRM容器已设置为可见');

                    // 检查容器的实际状态
                    const computedStyle = window.getComputedStyle(vrmContainer);
                    console.log('[猫娘切换] VRM容器状态 - display:', computedStyle.display, 'visibility:', computedStyle.visibility, 'opacity:', computedStyle.opacity, 'zIndex:', computedStyle.zIndex);
                    console.log('[猫娘切换] VRM容器子元素数量:', vrmContainer.children.length);
                }

                if (live2dContainer) {
                    live2dContainer.style.display = 'none';
                    live2dContainer.classList.add('hidden');
                }

                // 隐藏 MMD 容器
                const mmdContainerVrm = document.getElementById('mmd-container');
                if (mmdContainerVrm) {
                    mmdContainerVrm.style.display = 'none';
                    mmdContainerVrm.classList.add('hidden');
                }
                const mmdCanvasVrm = document.getElementById('mmd-canvas');
                if (mmdCanvasVrm) {
                    clearMMDCanvasLoadingSession(mmdCanvasVrm);
                }

                // 确保 VRM 渲染器可见
                const renderedVrmMgr = getAvatarManager('vrm');
                if (renderedVrmMgr && renderedVrmMgr.renderer && renderedVrmMgr.renderer.domElement) {
                    renderedVrmMgr.renderer.domElement.style.display = 'block';
                    renderedVrmMgr.renderer.domElement.style.visibility = 'visible';
                    renderedVrmMgr.renderer.domElement.style.opacity = '1';
                    console.log('[猫娘切换] VRM渲染器已设置为可见');

                    // 恢复 VRM canvas 的指针事件
                    const vrmCanvasEl = document.getElementById('vrm-canvas');
                    if (vrmCanvasEl) {
                        vrmCanvasEl.style.pointerEvents = 'auto';
                    }

                    // 检查canvas的实际状态
                    const canvas = renderedVrmMgr.renderer.domElement;
                    const computedStyle = window.getComputedStyle(canvas);
                    console.log('[猫娘切换] VRM Canvas状态 - display:', computedStyle.display, 'visibility:', computedStyle.visibility, 'opacity:', computedStyle.opacity, 'zIndex:', computedStyle.zIndex);
                } else {
                    console.warn('[猫娘切换] VRM渲染器不存在或未初始化');
                }

                restoreChatComposerUnlessModelManagerHidden();

                // 确保 VRM 按钮和锁图标可见
                setTimeout(() => {
                    // fire-and-forget 延迟回调：用户在 300ms 内切到别角色时旧回调会重建错类型按钮
                    if (!isStillActiveSwitchTarget()) return;
                    if (rehideMainUIIfModelManagerOwnsVisibility('character-switch-vrm-delay')) return;
                    const vrmButtons = document.getElementById('vrm-floating-buttons');
                    console.log('[猫娘切换] VRM按钮检查 - 存在:', !!vrmButtons);
                    if (vrmButtons) {
                        vrmButtons.style.removeProperty('display');
                        vrmButtons.style.removeProperty('visibility');
                        vrmButtons.style.removeProperty('opacity');
                        console.log('[猫娘切换] VRM按钮已设置为可见');
                    } else {
                        console.warn('[猫娘切换] VRM浮动按钮不存在，尝试重新创建');
                        const delayedVrmMgr = getAvatarManager('vrm');
                        if (delayedVrmMgr && typeof delayedVrmMgr.setupFloatingButtons === 'function') {
                            delayedVrmMgr.setupFloatingButtons();
                            const newVrmButtons = document.getElementById('vrm-floating-buttons');
                            console.log('[猫娘切换] 重新创建后VRM按钮存在:', !!newVrmButtons);
                        }
                    }

                    // 【关键】显示 VRM 锁图标
                    const vrmLockIcon = document.getElementById('vrm-lock-icon');
                    if (vrmLockIcon) {
                        vrmLockIcon.style.removeProperty('display');
                        vrmLockIcon.style.removeProperty('visibility');
                        vrmLockIcon.style.removeProperty('opacity');
                    }
                }, 300);

            } else if (effectiveModelType === 'mmd') {
                // 加载 MMD 模型
                console.log('[猫娘切换] 进入MMD加载分支');

                // 获取 MMD 模型路径（复用前面检测阶段已净化的 mmdPath）
                let mmdModelPath = mmdPath
                    || catgirlConfig.mmd
                    || catgirlConfig._reserved?.avatar?.mmd?.model_path
                    || '';

                if (!mmdModelPath || mmdModelPath === 'undefined' || mmdModelPath === 'null') {
                    mmdModelPath = '/static/mmd/Miku/Miku.pmx';
                    console.warn('[猫娘切换] MMD 模型路径未配置或无效，使用默认模型:', mmdModelPath);
                } else {
                    console.log('[猫娘切换] MMD 模型路径:', mmdModelPath);
                }

                // 处理路径格式
                let mmdModelUrl = mmdModelPath;
                if (mmdModelUrl.startsWith('http://') || mmdModelUrl.startsWith('https://')) {
                    // 保留 HTTP(S) URL 不做修改
                } else if (/^[A-Za-z]:[\\/]/.test(mmdModelUrl) || mmdModelUrl.includes('\\')) {
                    // Windows 绝对路径——取文件名映射到 /user_mmd/
                    const filename = mmdModelUrl.split(/[\\/]/).pop();
                    if (filename) {
                        mmdModelUrl = `/user_mmd/${filename}`;
                    }
                } else if (!mmdModelUrl.startsWith('/')) {
                    mmdModelUrl = `/user_mmd/${mmdModelUrl}`;
                } else {
                    mmdModelUrl = mmdModelUrl.replace(/\\/g, '/');
                }

                // 隐藏 Live2D 容器
                const live2dContainerMmd = document.getElementById('live2d-container');
                if (live2dContainerMmd) {
                    live2dContainerMmd.style.display = 'none';
                    live2dContainerMmd.classList.add('hidden');
                }

                // 隐藏 VRM 容器
                const vrmContainerMmd = document.getElementById('vrm-container');
                if (vrmContainerMmd) {
                    vrmContainerMmd.style.display = 'none';
                    vrmContainerMmd.classList.add('hidden');
                }
                const vrmCanvasMmd = document.getElementById('vrm-canvas');
                if (vrmCanvasMmd) {
                    vrmCanvasMmd.style.visibility = 'hidden';
                    vrmCanvasMmd.style.pointerEvents = 'none';
                }
                // 【修复】清除 VRM canvas 缓存帧，防止在模型切换窗口期透穿显示旧 VRM 模型
                const vrmMgrForMmd = getAvatarManager('vrm');
                if (vrmMgrForMmd && vrmMgrForMmd.renderer) {
                    try { vrmMgrForMmd.renderer.clear(); } catch (_) { /* ignore */ }
                }

                // 显示 MMD 容器
                const mmdContainerShow = document.getElementById('mmd-container');
                if (mmdContainerShow) {
                    mmdContainerShow.classList.remove('hidden');
                    mmdContainerShow.style.display = 'block';
                    mmdContainerShow.style.visibility = 'visible';
                    mmdContainerShow.style.removeProperty('pointer-events');
                }
                const mmdCanvasShow = document.getElementById('mmd-canvas');
                mmdLoadingSessionId = window._createMMDLoadingSessionId
                    ? window._createMMDLoadingSessionId('mmd-character')
                    : `mmd-character-${Date.now()}`;
                if (mmdCanvasShow) {
                    // 先隐藏 canvas，避免旧帧或新模型首帧在半透明 loading overlay 后面透出。
                    markMMDCanvasLoadingSession(mmdCanvasShow, mmdLoadingSessionId);
                }
                window.MMDLoadingOverlay?.begin(mmdLoadingSessionId, { stage: 'engine' });

                // 初始化 MMD 管理器
                // 【优化】如果 MMD 管理器已存在且场景有效，复用现有 renderer/scene，
                // 仅清理旧模型并加载新模型，避免 dispose+重建导致的画布透明窗口期。
                console.log('[猫娘切换] 初始化/复用 MMD 管理器');
                let activeMmdMgr = getAvatarManager('mmd');
                if (activeMmdMgr && activeMmdMgr.scene && activeMmdMgr.renderer && !activeMmdMgr._isDisposed) {
                    // 复用现有场景：清理旧模型（core._clearModel），保留 renderer/scene/camera
                    if (activeMmdMgr.core) {
                        try { activeMmdMgr.core._clearModel(); } catch (e) { console.warn('[猫娘切换] _clearModel 失败:', e); }
                    }
                    // 重置动画状态
                    if (activeMmdMgr.animationModule) {
                        try { activeMmdMgr.animationModule.dispose(); } catch (_) {}
                        // 重新创建动画模块
                        if (typeof MMDAnimation !== 'undefined') {
                            activeMmdMgr.animationModule = new MMDAnimation(activeMmdMgr);
                        }
                    }
                    console.log('[猫娘切换] MMD 管理器已复用');
                } else {
                    // 首次初始化或管理器已销毁，执行完整初始化
                    let initializedManager = null;
                    if (typeof window.initMMDModel === 'function') {
                        initializedManager = await window.initMMDModel();
                    } else if (typeof initMMDModel === 'function') {
                        initializedManager = await initMMDModel();
                    }
                    throwIfStale();
                    activeMmdMgr = getAvatarManager('mmd');
                    if (!initializedManager || !activeMmdMgr || activeMmdMgr._isDisposed) {
                        console.error('[猫娘切换] MMD 管理器初始化失败');
                        window.MMDLoadingOverlay?.fail(mmdLoadingSessionId, {
                            detail: (window.t && window.t('mmd.managerInitFailed')) || 'MMD 管理器初始化失败'
                        });
                        mmdLoadingSessionId = '';
                        // 改 throw 而不 return：原本静默 return 会绕过外层 catch 的失败 toast +
                        // lanlan_config 回滚，配合本 PR 入口加的 dedupe (lanlan_name === newCatgirl)
                        // 会让用户重试同名角色被拦死、且 lanlan_config 残留半切换状态。
                        throw new Error('MMD 管理器初始化失败');
                    }
                }

                // 加载 MMD 模型（前置 if/else 已保证 activeMmdMgr 存在且未销毁）
                // 重置 goodbyeClicked 标志
                activeMmdMgr._goodbyeClicked = false;
                // 提前获取设置并预置物理开关
                let savedSettings = null;
                try {
                    window.MMDLoadingOverlay?.update(mmdLoadingSessionId, { stage: 'settings' });
                    const settingsRes = await fetch('/api/characters/catgirl/' + encodeURIComponent(newCatgirl) + '/mmd_settings');
                    throwIfStale();
                    const settingsData: { success: boolean; settings?: Character.MmdSettings } = await settingsRes.json();
                    throwIfStale();
                    if (settingsData.success && settingsData.settings) {
                        savedSettings = settingsData.settings;
                        if (savedSettings.physics?.enabled != null) {
                            // mutation 之前再一次 stale 检查：上面两道 throwIfStale 已能拦下
                            // stale 苏醒在 fetch / json await 之后的场景，但 catch 已加 stale
                            // rethrow 兜底，这道是局部防御性双保险——将来 try 里多加一个 await
                            // 时不至于漏。
                            throwIfStale();
                            activeMmdMgr.enablePhysics = !!savedSettings.physics.enabled;
                        }
                    }
                } catch (e) {
                    if ((e as Character.SwitchFailure | null)?.isStaleSwitchAttempt) throw e;
                    /* ignore - will use current enablePhysics */
                }
                // settings 段的 catch 故意 swallow 用户态错误，但要把 stale rethrow 出去；
                // 同时再做一次显式 stale 检查兜底，避免 stale attempt 在 settings fetch
                // 里苏醒后接着调 mmdManager.loadModel 跟 B 并发跑共享的 loadModel。
                throwIfStale();
                window.MMDLoadingOverlay?.update(mmdLoadingSessionId, { stage: 'model' });
                if (!window.mmdManager) throw new Error('MMD 管理器初始化失败');
                await window.mmdManager.loadModel(mmdModelUrl, {
                    loadingSessionId: mmdLoadingSessionId,
                    // Texture callbacks may finish after a successful switch has released its attempt.
                    ownsLoad: () => S._currentSwitchAttemptId === myAttemptId || committedRenderer?.attemptId === myAttemptId,
                });
                throwIfStale();
                console.log('[猫娘切换] MMD 模型加载完成');
                resetAvatarLockForCharacterSwitch('mmd');

                // 应用完整设置（光照、渲染、物理、鼠标跟踪）
                if (savedSettings) {
                    activeMmdMgr.applySettings(savedSettings);
                }

                // 播放待机动作（使用已获取的 catgirlConfig，无需重复请求）
                const mmdIdleAnimation = catgirlConfig?.mmd_idle_animation;
                if (mmdIdleAnimation) {
                    try {
                        window.MMDLoadingOverlay?.update(mmdLoadingSessionId, { stage: 'idle' });
                        await activeMmdMgr.loadAnimation(mmdIdleAnimation);
                        // playAnimation 之前补 stale 检查：A 卡在 loadAnimation 上苏醒后会
                        // 直接对 B 接管的 mmdManager 播放 A 的待机动作，串台。catch 已 rethrow
                        // stale 不会被吞。
                        throwIfStale();
                        activeMmdMgr.playAnimation();
                        console.log('[猫娘切换] 已播放待机动作:', mmdIdleAnimation);
                    } catch (idleErr) {
                        if ((idleErr as Character.SwitchFailure | null)?.isStaleSwitchAttempt) throw idleErr;
                        console.warn('[猫娘切换] 播放待机动作失败:', idleErr);
                    }
                    throwIfStale();
                }
                window.MMDLoadingOverlay?.update(mmdLoadingSessionId, { stage: 'done' });
                if (window._waitForMMDRenderFrame) {
                    await window._waitForMMDRenderFrame(activeMmdMgr);
                    throwIfStale();
                }
                window.MMDLoadingOverlay?.end(mmdLoadingSessionId);
                const mmdCanvasReady = document.getElementById('mmd-canvas');
                restoreMMDCanvasForLoadingSession(mmdCanvasReady, mmdLoadingSessionId);
                mmdLoadingSessionId = '';

                if (window.LanLan1) {
                    window.LanLan1.live2dModel = null;
                    window.LanLan1.currentModel = null;
                }

                restoreChatComposerUnlessModelManagerHidden();

                // 延时显示 MMD 浮动按钮和锁图标
                setTimeout(() => {
                    if (!isStillActiveSwitchTarget()) return;
                    if (rehideMainUIIfModelManagerOwnsVisibility('character-switch-mmd-delay')) return;
                    const mmdButtons = document.getElementById('mmd-floating-buttons');
                    const delayedMmdMgr = getAvatarManager('mmd');
                    if (mmdButtons) {
                        mmdButtons.style.removeProperty('display');
                        mmdButtons.style.removeProperty('visibility');
                        mmdButtons.style.removeProperty('opacity');
                    } else if (delayedMmdMgr && typeof delayedMmdMgr.setupFloatingButtons === 'function') {
                        delayedMmdMgr.setupFloatingButtons();
                    }

                    const mmdLockIcon = document.getElementById('mmd-lock-icon');
                    if (mmdLockIcon) {
                        mmdLockIcon.style.removeProperty('display');
                        mmdLockIcon.style.removeProperty('visibility');
                        mmdLockIcon.style.removeProperty('opacity');
                    }
                }, 300);

            } else {
                // 加载 Live2D 模型

                // 重置goodbyeClicked标志（包括 VRM 的，避免快速切换时遗留）
                forEachAvatarManager((_kind, manager) => {
                    if (manager) manager._goodbyeClicked = false;
                });

                const modelResponse = await fetch(`/api/characters/current_live2d_model?catgirl_name=${encodeURIComponent(newCatgirl)}`);
                throwIfStale();
                if (!modelResponse.ok) {
                    // 原本失败也走成功路径：configRes.ok 失败时跳进 fallback yui-lolita，
                    // 但 modelResponse 本身失败时 modelData.success/model_info 缺失，下面
                    // `if (modelData.success && modelData.model_info)` 直接跳过整个加载块，
                    // 用户看到的是空白容器但弹"已切换到 xxx"——配合本 PR 入口 dedupe，
                    // 重试同名被拦死。明确抛错让外层 catch 走完整失败路径。
                    throw new Error(`无法获取 Live2D 模型配置 (HTTP ${modelResponse.status})`);
                }
                const modelData: Character.ModelInfo = await modelResponse.json();
                throwIfStale();
                if (!modelData.success || !modelData.model_info?.path) {
                    throw new Error(modelData.error || 'Live2D 模型配置无效（缺 success 或 model_info.path）');
                }

                // 确保 Manager 存在
                let activeLive2dMgr = getAvatarManager('live2d');
                if (!activeLive2dMgr && typeof window.Live2DManager === 'function') {
                    activeLive2dMgr = new window.Live2DManager();
                    window.live2dManager = activeLive2dMgr;
                }

                if (!activeLive2dMgr) {
                    console.error('[猫娘切换] Live2DManager 不可用，无法加载模型');
                    throw new Error('Live2DManager unavailable');
                }

                // 初始化或重用 PIXI
                if (!activeLive2dMgr.pixi_app || !activeLive2dMgr.pixi_app.renderer) {
                    await activeLive2dMgr.initPIXI('live2d-canvas', 'live2d-container');
                    throwIfStale();
                }

                // 加载新模型
                if (modelData.success && modelData.model_info) {
                    const modelConfigRes = await fetch(modelData.model_info.path);
                    throwIfStale();
                    if (modelConfigRes.ok) {
                        const modelConfig: Character.Live2dConfig = await modelConfigRes.json();
                        throwIfStale();
                        modelConfig.url = modelData.model_info.path;

                        const preferences = await activeLive2dMgr.loadUserPreferences();
                        throwIfStale();
                        const modelPreferences = preferences ? preferences.find(p => p.model_path === modelConfig.url) : null;

                        if (!window.live2dManager) throw new Error('Live2DManager unavailable');
                        await window.live2dManager.loadModel(modelConfig, {
                            preferences: modelPreferences,
                            isMobile: typeof window.isMobileWidth === 'function' ? window.isMobileWidth() : (window.innerWidth <= 768)
                        });
                        throwIfStale();

                        // 角色切换后的触摸配置刷新钩子：切角色后 manager.touchSet
                        // 还是上一个角色的快照，且原生 HitArea 未接线；强制重拉
                        // 并接线，与 handleModelReload / live2d-init 的钩子一致。
                        if (typeof window.nekoRefreshLive2DTouchSet === 'function') {
                            window.nekoRefreshLive2DTouchSet({ forceRefetch: true, allowLive2DReload: true, lanlanName: newCatgirl }).catch(function (touchSetError) {
                                console.warn('[猫娘切换] 刷新触摸配置失败:', touchSetError)
                            })
                        }

                        resetAvatarLockForCharacterSwitch('live2d');

                        if (window.LanLan1) {
                            window.LanLan1.live2dModel = activeLive2dMgr.getCurrentModel();
                            window.LanLan1.currentModel = activeLive2dMgr.getCurrentModel();
                        }

                        // 确保所有 VRM 锁图标已完全移除（loadModel 内部会调用 setupHTMLLockIcon）
                        // 清理所有可能残留的 VRM 锁图标
                        document.querySelectorAll('#vrm-lock-icon, #vrm-lock-icon-hidden').forEach(el => el.remove());

                        // 【关键修复】确保 PIXI ticker 在模型加载完成后立即启动
                        if (activeLive2dMgr?.pixi_app?.ticker) {
                            try {
                                if (!activeLive2dMgr.pixi_app.ticker.started) {
                                    activeLive2dMgr.pixi_app.ticker.start();
                                    console.log('[猫娘切换] Live2D ticker 已启动');
                                }
                                // 强制触发一次更新以确保模型正常渲染
                                const currentModel = activeLive2dMgr.getCurrentModel();
                                if (currentModel && currentModel.internalModel && currentModel.internalModel.coreModel) {
                                    activeLive2dMgr.pixi_app.ticker.update();
                                }
                            } catch (tickerError) {
                                console.error('[猫娘切换] Ticker 启动失败:', tickerError);
                            }
                        }
                    } else {
                        // 模型配置获取失败（可能因 CFA/反勒索防护导致路径不可用），回退到默认模型
                        console.warn(`[猫娘切换] 模型配置获取失败 (HTTP ${modelConfigRes.status}: ${modelData.model_info.path}), 回退到默认模型 yui-lolita`);
                        try {
                            const defaultPath = '/static/yui-lolita/yui-lolita.model3.json';
                            const defaultRes = await fetch(defaultPath);
                            throwIfStale();
                            if (defaultRes.ok) {
                                const defaultConfig: Character.Live2dConfig = await defaultRes.json();
                                throwIfStale();
                                defaultConfig.url = defaultPath;
                                if (!window.live2dManager) throw new Error('Live2DManager unavailable');
                                await window.live2dManager.loadModel(defaultConfig, {
                                    isMobile: typeof window.isMobileWidth === 'function' ? window.isMobileWidth() : (window.innerWidth <= 768)
                                });
                                throwIfStale();

                                // 兜底路径同样接触摸配置刷新钩子：逻辑与主路径一致。
                                if (typeof window.nekoRefreshLive2DTouchSet === 'function') {
                                    window.nekoRefreshLive2DTouchSet({ forceRefetch: true, allowLive2DReload: true, lanlanName: newCatgirl }).catch(function (touchSetError) {
                                        console.warn('[猫娘切换] 刷新触摸配置失败:', touchSetError)
                                    })
                                }

                                resetAvatarLockForCharacterSwitch('live2d');
                                if (window.LanLan1) {
                                    window.LanLan1.live2dModel = activeLive2dMgr.getCurrentModel();
                                    window.LanLan1.currentModel = activeLive2dMgr.getCurrentModel();
                                }
                                // 确保 ticker 启动
                                if (activeLive2dMgr?.pixi_app?.ticker && !activeLive2dMgr.pixi_app.ticker.started) {
                                    activeLive2dMgr.pixi_app.ticker.start();
                                }
                                console.log('[猫娘切换] 已回退加载默认模型 yui-lolita');
                            } else {
                                // throw 而非只 log：原本静默继续会让 showLive2d() + "已切换到 xxx"
                                // toast 都跑，但实际模型没载起来。配合 dedupe 让用户看空白点不动。
                                throw new Error(`默认 Live2D 模型加载失败 (HTTP ${defaultRes.status})`);
                            }
                        } catch (fallbackErr) {
                            if ((fallbackErr as Character.SwitchFailure | null)?.isStaleSwitchAttempt) throw fallbackErr;
                            console.error('[猫娘切换] 默认模型加载失败:', fallbackErr);
                            // rethrow 让外层 catch 走完整失败路径（toast + lanlan_config 回滚）。
                            // 不 rethrow 的话同问题：UI 当成功但模型没载起来。
                            throw fallbackErr;
                        }
                        // 内层 try 之外补 stale 检查（fallback try 内部多个 await 含 loadModel，
                        // stale 抛错会被上面 catch 吞成 console.error 让 stale attempt 继续）
                        throwIfStale();
                    }
                }

                // 显示 Live2D 容器

                showLive2d();
                // Fallback if showLive2d is not available
                if (typeof window.showLive2d !== 'function') {
                    const l2dContainer = document.getElementById('live2d-container');
                    if (l2dContainer) {
                        l2dContainer.classList.remove('minimized');
                        l2dContainer.classList.remove('hidden');
                        l2dContainer.style.display = 'block';
                        l2dContainer.style.visibility = 'visible';
                    }
                }

                const vrmContainer = document.getElementById('vrm-container');
                if (vrmContainer) {
                    vrmContainer.style.display = 'none';
                    vrmContainer.classList.add('hidden');
                }

                // 隐藏 MMD 容器
                const mmdContainerL2d = document.getElementById('mmd-container');
                if (mmdContainerL2d) {
                    mmdContainerL2d.style.display = 'none';
                    mmdContainerL2d.classList.add('hidden');
                }
                const mmdCanvasL2d = document.getElementById('mmd-canvas');
                if (mmdCanvasL2d) {
                    clearMMDCanvasLoadingSession(mmdCanvasL2d);
                }

                restoreChatComposerUnlessModelManagerHidden();

                // 延时重启 Ticker 和显示按钮（双重保险）
                setTimeout(() => {
                    if (!isStillActiveSwitchTarget()) return;
                    if (rehideMainUIIfModelManagerOwnsVisibility('character-switch-live2d-delay')) return;

                    window.dispatchEvent(new Event('resize'));

                    const delayedLive2dMgr = getAvatarManager('live2d');
                    // 确保 PIXI ticker 正确启动（双重保险）
                    if (delayedLive2dMgr?.pixi_app?.ticker) {
                        // 强制启动 ticker（即使已经启动也重新启动以确保正常）
                        try {
                            if (!delayedLive2dMgr.pixi_app.ticker.started) {
                                delayedLive2dMgr.pixi_app.ticker.start();
                                console.log('[猫娘切换] Live2D ticker 延迟启动（双重保险）');
                            }
                            // 确保模型更新循环正在运行
                            const currentModel = delayedLive2dMgr.getCurrentModel();
                            if (currentModel && currentModel.internalModel && currentModel.internalModel.coreModel) {
                                // 强制触发一次更新以确保模型正常渲染
                                if (delayedLive2dMgr.pixi_app.ticker) {
                                    delayedLive2dMgr.pixi_app.ticker.update();
                                }
                            } else {
                                console.warn('[猫娘切换] Live2D 模型未完全加载，ticker 可能无法正常工作');
                            }
                        } catch (tickerError) {
                            console.error('[猫娘切换] Ticker 启动失败:', tickerError);
                        }
                    } else {
                        console.warn('[猫娘切换] Live2D pixi_app 或 ticker 不存在');
                    }

                    const l2dCanvas = document.getElementById('live2d-canvas');
                    if (l2dCanvas) l2dCanvas.style.pointerEvents = 'auto';

                    const l2dButtons = document.getElementById('live2d-floating-buttons');
                    if (l2dButtons) {
                        l2dButtons.style.setProperty('display', 'flex', 'important');
                        l2dButtons.style.visibility = 'visible';
                        l2dButtons.style.opacity = '1';
                    }

                    // 【关键】显示 Live2D 锁图标（loadModel 内部已调用 setupHTMLLockIcon）
                    const live2dLockIcon = document.getElementById('live2d-lock-icon');
                    if (live2dLockIcon) {
                        //  使用 setProperty 移除之前的 !important 样式，确保能够正常显示
                        live2dLockIcon.style.removeProperty('display');
                        live2dLockIcon.style.removeProperty('visibility');
                        live2dLockIcon.style.setProperty('display', 'block', 'important');
                        live2dLockIcon.style.setProperty('visibility', 'visible', 'important');
                        live2dLockIcon.style.setProperty('opacity', '1', 'important');
                    } else {
                        // 如果锁图标不存在，尝试重新创建
                        // 这可能发生在快速切换模型类型时，锁图标创建被阻止的情况
                        const currentModel = delayedLive2dMgr?.getCurrentModel();
                        if (currentModel && delayedLive2dMgr?.setupHTMLLockIcon) {
                            console.log('[锁图标] 锁图标不存在，尝试重新创建');
                            delayedLive2dMgr.setupHTMLLockIcon(currentModel);
                            // 再次尝试显示
                            const newLockIcon = document.getElementById('live2d-lock-icon');
                            if (newLockIcon) {
                                newLockIcon.style.removeProperty('display');
                                newLockIcon.style.removeProperty('visibility');
                                newLockIcon.style.setProperty('display', 'block', 'important');
                                newLockIcon.style.setProperty('visibility', 'visible', 'important');
                                newLockIcon.style.setProperty('opacity', '1', 'important');
                            }
                        }
                    }
                }, 300);
            }

            // 切换完成 commit 点前：先经 AvatarRuntimeHost 卸载残留非目标运行时并立刻校验 stale，
            // 使用本次切换锁定的 effectiveModelType，避免加载 await 期间共享 lanlan_config 被教程预热改写导致提交错位。
            const mountedType = normalizeAvatarKind(effectiveModelType) || configuredRenderer(window.lanlan_config);
            const commitHost = getAvatarHost();
            if (localModelPage && mountedType && commitHost && typeof commitHost.unmountOthers === 'function') {
                try {
                    const unmountRes = commitHost.unmountOthers(mountedType, 'switch', {
                        forceAllOthers: false,
                        isStale: () => S._currentSwitchAttemptId !== myAttemptId
                    });
                    if (unmountRes && typeof unmountRes.then === 'function') {
                        await unmountRes;
                    }
                } catch (hostUnmountErr) {
                    if ((hostUnmountErr as Character.SwitchFailure | null)?.isStaleSwitchAttempt) throw hostUnmountErr;
                    console.warn('[猫娘切换] AvatarRuntimeHost.unmountOthers 失败:', hostUnmountErr);
                }
                throwIfStale();
            }

            // 切换完成 commit 点：模型加载完、socket 连上、UI 收尾完成、lanlan_config 已是
            // newCatgirl，剩下的只是 unlockAchievement 等无关副作用 await。从这里开始 watchdog
            // 触发应识别为"已完成"跳过回滚（避免破坏成功状态）。
            switchHasCommitted = true;
            if (localModelPage && window.lanlan_config && mountedType) {
                if (mountedType === 'mmd' || mountedType === 'vrm') {
                    window.lanlan_config.model_type = 'live3d';
                    window.lanlan_config.live3d_sub_type = mountedType;
                } else {
                    window.lanlan_config.model_type = mountedType;
                    window.lanlan_config.live3d_sub_type = '';
                }
            }
            // A rollback before this point must keep the old pin and reopen URL.
            if (applyRename) applyRename();
            // IPC can publish the receipt high-water before this handler starts.
            // Reflect the actual committed revision without lowering a newer receipt.
            if (window.lanlan_config && switchRevision > (window.lanlan_config.switch_revision || 0)) {
                window.lanlan_config.switch_revision = switchRevision;
            }
            rolledBackRenderer = null;
            rolledBackPngtuberName = null;
            const prevFailedRecovery = failedModelRecovery;
            _setFailedModelRecovery(null);
            if (prevFailedRecovery && prevFailedRecovery.name !== newCatgirl) {
                publishModelRecoveryState(
                    prevFailedRecovery.name,
                    false,
                    prevFailedRecovery.switchRevision || switchRevision,
                    'recovered'
                );
            }
            if ((prevFailedRecovery && prevFailedRecovery.name === newCatgirl) || (retryId && localModelPage)) {
                publishModelRecoveryState(newCatgirl, false, switchRevision, 'recovered', retryId);
            }
            if (localModelPage && mountedType !== 'vrm') {
                try { getAvatarManager('vrm')?.retireAfterNonVrmCommit?.(); }
                catch (error) { console.warn('[猫娘切换] 收尾 VRM 加载失败:', error); }
            }
            const mounted = getMountedRenderer(mountedType);
            const commitMgr = getAvatarManager(mountedType);
            // Publish the mounted path at the actual commit, never from a retired startup.
            if (mountedType === 'mmd' && mounted && commitMgr?.currentModel?.url) {
                window.mmdModel = commitMgr.currentModel.url;
            } else if (localModelPage && mountedType === 'vrm' && mounted && commitMgr?.currentModel?.url) {
                window.vrmModel = commitMgr.currentModel.url;
            }
            // 四端切换统一同步提交到 AvatarRuntimeHost（单调 switchToken）
            if (localModelPage && mountedType && commitHost && typeof commitHost.markActive === 'function') {
                const commitModelPath = mountedType === 'mmd' || mountedType === 'vrm'
                    ? (commitMgr?.currentModel?.url || '')
                    : (mountedType === 'live2d'
                        ? (commitMgr?._lastLoadedModelPath || '')
                        : (window.lanlan_config?.pngtuber?.idle_image || ''));
                commitHost.markActive(mountedType, {
                    source: 'character-switch',
                    catgirl: newCatgirl,
                    modelPath: commitModelPath
                });
            }
            committedRenderer = mounted
                ? { name: newCatgirl, revision: switchRevision || 0, attemptId: myAttemptId, type: mountedType, objects: weakRendererSet(mounted) }
                : null;
            const bootstrap = window.__nekoPageModelConfigPending;
            const queued = S._pendingCatgirlSwitch;
            // A mounted pinned preview has finished boot even if a different
            // role is queued. Readiness waits separately for that successor.
            const finishedPinnedPreview = !switchRevision && mounted && bootstrap?.pinned
                && bootstrap.name === newCatgirl && queued?.newCatgirl !== newCatgirl;
            const canRetireBoot = finishedPinnedPreview || !queued
                || (queued.newCatgirl === newCatgirl && !(queued.switchRevision > switchRevision));
            // A legacy unstamped switch can show this role without owning a
            // fresher, unpinned configuration read that has not supplied its asset.
            if (bootstrap && canRetireBoot
                && (!bootstrap.revision || switchRevision >= bootstrap.revision || (!switchRevision && bootstrap.pinned))
                && (bootstrap.name === newCatgirl || (!bootstrap.pinned && switchRevision))) {
                window.__nekoPageModelConfigPending = null;
                bootstrap.retire?.();
            }
            const failedBootstrap = window.__nekoPageModelConfigFailed;
            if (failedBootstrap?.name === newCatgirl
                && (!failedBootstrap.revision || !switchRevision || switchRevision >= failedBootstrap.revision)) {
                window.__nekoPageModelConfigFailed = null;
            }
            window.reconcilePendingIpcAvatar?.(newCatgirl, switchRevision);
            if (isChatFollower) {
                S._committedChatScopeAttempt = myAttemptId;
                if (switchRevision) S._committedChatScopeRevision = switchRevision;
            }
            window.appChatAvatarState?.commitCharacterSwitch(myAttemptId, {
                uid: catgirlConfig._reserved?.character_uid || '',
                name: newCatgirl
            });
            window.appChatAvatar?.onCharacterScopeCommitted?.(
                newCatgirl, switchRevision, true, undefined, undefined, isChatFollower && !!switchRevision
            );
            // commit 之后再 dispose 延后保留的旧 MMD 实例（MMD→非 MMD 路径）。
            // commit 前 dispose 会让中途失败的 rollback 没法恢复旧 MMD（容器没渲染 + 实例已销毁）。
            _disposeDeferredMmd();
            clearGoodbyeStateForCharacterSwitch();
            // 角色卡切换后喵能力必须重新归零并拉取新快照，防止工具服务的旧全局状态污染新角色。
            if (typeof window.resetAgentUiForCharacterSwitch === 'function') {
                Promise.resolve(window.resetAgentUiForCharacterSwitch(newCatgirl))
                    .catch(err => console.warn('[猫娘切换] 刷新喵能力状态失败:', err));
            }
            rehideMainUIIfModelManagerOwnsVisibility('character-switch-commit');
            showStatusToast(window.t ? window.t('app.switchedCatgirl', { name: newCatgirl }) : `已切换到 ${newCatgirl}`, 3000);

            // 【成就】解锁换肤成就
            // 注：内层 try/catch 会吞 throwIfStale 的抛错，需要先做 stale 检查再进 try
            throwIfStale();
            if (window.unlockAchievement) {
                try {
                    await window.unlockAchievement('ACH_CHANGE_SKIN');
                } catch (err) {
                    if ((err as Character.SwitchFailure | null)?.isStaleSwitchAttempt) throw err;
                    console.error('解锁换肤成就失败:', err);
                }
                // unlockAchievement 是 try 体内最后一个 await。watchdog 在它期间触发会清门闩
                // + 回滚 lanlan_config，attempt 苏醒后如果不 stale check 会"成功"落到 finally：
                // line 1481 已经 emit 的"已切换"toast 留下来 + watchdog 后续 emit 的"卡住了"
                // toast 矛盾，且状态半截（lanlan_config 被回滚但 ws/model 已切）。补一道让
                // catch 走 stale 分支静默退场（watchdog 已弹的 toast 是用户唯一看到的）。
                throwIfStale();
            }

        } catch (error) {
            // stale attempt 主动退出：老 attempt 苏醒发现自己已被新一轮取代/watchdog 超时，
            // 静默退场。不弹 toast（不是用户当前操作的失败）、不回滚（新 attempt 持有 socket）。
            // 但 mmdLoadingSessionId 是 stale attempt 自己持有的 overlay session token，
            // 如果 stale 在 MMD 分支已 begin 了 overlay 后才被取代、且新 attempt 是 non-MMD，
            // 新 attempt 不会 end/fail 这个 session → 老 overlay 一直挂着 block UI。
            // 必须由 stale 自己 fail 它持有的 session 才能让 overlay 退出。
            //
            // stale 判定：除了 throwIfStale 抛的带 isStaleSwitchAttempt 标记的 error 外，
            // 还要看 attempt ownership——某些路径上 await 真实 reject（如 network error）发生
            // 在 watchdog 超时/新 attempt 接管之后，error 没 stale 标记但 attempt 已 stale，
            // 走 else 分支会弹"切换失败"toast 给已被取代的 attempt，干扰新 attempt 的 UI。
            // 注意：刻意不把 live2dManager.loadModel() 抛出的 LoadSuperseded 当成 isStaleAttempt——
            // 若是新角色切换接管，S._currentSwitchAttemptId !== myAttemptId 已自然命中 stale；
            // 若是直接调用（非切换）抢占了加载令牌，当前切换仍是唯一活跃 attempt，必须进入 else 回滚
            // lanlan_config / 延迟保留的旧 VRM / socket，绝不能静默跳过回滚留下半切换态。
            const failure = error as Character.SwitchFailure | null;
            const isStaleAttempt = !!failure?.isStaleSwitchAttempt
                || S._currentSwitchAttemptId !== myAttemptId;
            if (isStaleAttempt) {
                console.log('[猫娘切换] attempt', myAttemptId, '已 stale，主动退出（不影响新一轮切换状态）；error:', failure?.message || error);
                if (mmdLoadingSessionId) {
                    // 跟 watchdog 分支一样用 try/catch 包：overlay.fail 自己抛错会让后续
                    // toast / lanlan_config 回滚 / S.socket 恢复全跳过，用户卡半切换状态。
                    try {
                        window.MMDLoadingOverlay?.fail(mmdLoadingSessionId, { detail: 'switch superseded' });
                    } catch (overlayErr) { console.warn('[猫娘切换] MMDLoadingOverlay.fail 报错:', overlayErr); }
                }
            } else {
                console.error('[猫娘切换] 失败:', error);
                if (mmdLoadingSessionId) {
                    try {
                        window.MMDLoadingOverlay?.fail(mmdLoadingSessionId, { detail: failure?.message || String(error) });
                    } catch (overlayErr) { console.warn('[猫娘切换] MMDLoadingOverlay.fail 报错:', overlayErr); }
                }
                const errorMessage = failure?.message || String(error);
                showStatusToast((window.t && window.t('app.switchCatgirlError', { error: errorMessage })) || `切换失败: ${errorMessage}`, 4000);
                // 失败时整套回滚 lanlan_config（lanlan_name + model_type + live3d_sub_type）：
                // 三个字段都在 fallible await 之前被乐观写入，不回滚的话——name 让重试被入口
                // dedupe 拦死、type 让全局类型跟实际旧模型不一致让后续分支走偏。
                // attempt id 守护：只在自己仍是 currentAttempt 时回滚（与 isStaleAttempt 计算
                // 等价，但显式列出避免与上面 stale 分支耦合），避免 stale attempt 苏醒走 else
                // 分支后用自己看到的 snapshot 覆盖新 attempt 的成功状态。
                if (S._currentSwitchAttemptId === myAttemptId && !switchHasCommitted) {
                    if (hasSwitchedToNewSocket()) {
                        rollForwardAfterConnectionSwitch('error');
                    } else {
                        restorePreviousCharacterConfig();
                        restorePreviousChatUi();
                        console.log('[猫娘切换] 切换失败，已恢复切换前的 lanlan_config（', previousCharacterConfig.lanlan_name, '/', previousCharacterConfig.model_type, '/', previousCharacterConfig.live3d_sub_type, '），允许用户重试同一目标');
                        // 恢复 S.socket 引用：line 530 早期 retire 把 S.socket 设成 null（让 stale
                        // onmessage/onclose 在清空会话期间走 stale guard）。如果新 connectWebSocket
                        // 还没替换 S.socket（即 S.socket 仍是 null），下面的 ticker/vrm rollback
                        // 检查 S.socket === _switchOldSocket 永远 false → rollback 进不去，且 finally
                        // 会把 _switchOldSocket 关掉 → "切换失败 + 旧角色掉线"。如果新 attempt 已建
                        // 新 socket（S.socket 是别的对象），则它已接管，不动。
                        if (_switchOldSocket && S.socket === null
                            && _switchOldSocket.readyState !== WebSocket.CLOSED
                            && _switchOldSocket.readyState !== WebSocket.CLOSING) {
                            _switchOldSocket._nekoDroppedTurnTerminal = false;
                            _switchOldSocket._nekoDroppedClosedGameSessionIds = null;
                            bindSwitchSocket(_switchOldSocket);
                            console.log('[猫娘切换] 切换失败，恢复 S.socket 引用到旧连接，避免角色掉线');
                        }
                    }
                }
            }

            // 早期失败回滚：若新 socket 未接管（包含入口即 S.socket === null 的跨窗口/断联态），
            // try 开头的"紧急制动"已停掉活跃渲染循环，此处与旧 socket 标记恢复解耦，确保重启回旧模型
            // 渲染并恢复延迟隐藏的 VRM/MMD UI，避免切换失败后冻结在最后一帧。
            // stale attempt 与已提交 attempt 必须排除，避免干扰新一轮切换或覆盖已提交状态。
            if (!isStaleAttempt && _switchOldSocket && S.socket === _switchOldSocket) {
                _switchOldSocket._nekoDroppedTurnTerminal = false;
                _switchOldSocket._nekoDroppedClosedGameSessionIds = null;
            }
            if (!isStaleAttempt && !switchHasCommitted && (!S.socket || S.socket === _switchOldSocket)) {
                resumePausedAvatarRuntimeOnRollback(window.AvatarRuntimeHost);
                // VRM rollback 恢复：若旧 VRM 仍持有已加载模型（例如 switch-pending-commit
                // 期间隐藏了 #vrm-container 并拆除了浮动按钮），恢复其容器可见性与浮动按钮。
                _restoreDeferredVrmUi({ skipResume: true });
                // MMD rollback 恢复：清理阶段为防 MMD→非 MMD 切换中途失败让模型区空白，
                // 把旧 mmdManager.dispose 延后到了 commit 之后。这里 commit 没到，旧实例
                // 还活着；helper 恢复 mmd-container + canvas 可见性 + 浮动按钮，让用户看到
                // 旧模型而不是空白（watchdog 超时分支也复用同一个 helper）。
                _restoreDeferredMmdUi();
            }
        } finally {
            clearTimeout(switchWatchdogId);
            // attempt id 归属：watchdog 触发后老 attempt 苏醒走到这里时不能动新 attempt 的标志。
            // 注意 socket / 模型清理仍要做（否则老 attempt 持有的旧资源会泄漏），只有
            // isSwitchingCatgirl / _currentSwitchAttemptId 这两个全局门闩需要 attempt 隔离。
            const isCurrentAttempt = (S._currentSwitchAttemptId === myAttemptId);

            // 双重保障：若新 socket 已接管，确保旧连接被关闭（即使 try 中途 throw）。
            // 真正的 stale-onclose guard 在 app-websocket.js 的 onclose 早退
            // (S.socket !== _thisSocket)，本层是第二道防线。
            // 门闸 S.socket !== _switchOldSocket：切换早期失败（如 /api/characters fetch 抛错）时
            // 新 socket 尚未建立，此时保留旧 socket 让用户继续与当前猫娘对话。
            try {
                if (_switchOldSocket
                    && S.socket !== _switchOldSocket
                    && _switchOldSocket.readyState !== WebSocket.CLOSED
                    && _switchOldSocket.readyState !== WebSocket.CLOSING) {
                    _switchOldSocket.close();
                }
                if (_switchOldHeartbeat && S.heartbeatInterval !== _switchOldHeartbeat) {
                    clearInterval(_switchOldHeartbeat);
                }
            } catch (_e) { /* ignore */ }

            // 兜底 dispose 延后保留的旧 MMD 实例。commit 成功 / rollback 恢复 / 抢占
            // 退出三条路径都已把 _mmdDeferredDispose 置 null。残余 case 需要分类处理：
            //
            // - **orphan**：stale 退出且新 attempt 已替换 mmdManager
            //   （window.mmdManager !== ours）——必须 dispose 释放 GPU。
            // - **failed-no-recovery**：catch 进了非 stale 分支但 socket guard 没匹配
            //   （`S.socket !== _switchOldSocket`，常见于 connectWebSocket 已替换 S.socket
            //   后再发生的 model load 失败），rollback helper 没被调用。这条路径上
            //   isCurrentAttempt && !switchHasCommitted 同时成立、window.mmdManager 仍是
            //   旧实例——只用 orphan 检查会漏掉，让旧 MMD 永远活着 + 容器隐藏，泄漏 GPU
            //   memory（Codex P2 抓出来的回归）。这条路径 dispose 而不重显容器，保持
            //   pre-PR 在此边界 case 的"空白但无泄漏"语义，与 L2D/VRM 在同一 guard 下
            //   不重启 ticker/animation 的行为对偶。
            // - **shared with new attempt**：stale 但新 attempt 也持有同一引用——orphan
            //   检查命中 false 跳过，留给新 attempt 处理，避免双 dispose。
            if (_mmdDeferredDispose) {
                const isOrphan = getAvatarManager('mmd') !== _mmdDeferredDispose;
                const isFailedNoRecovery = isCurrentAttempt && !switchHasCommitted;
                if (isOrphan || isFailedNoRecovery) {
                    _disposeDeferredMmd();
                }
            }

            if (isCurrentAttempt) {
                S.isSwitchingCatgirl = false;
                S._currentSwitchAttemptId = null;
                const pendingSwitch = S._pendingCatgirlSwitch;
                S._pendingCatgirlSwitch = null;
                drainPendingCatgirlSwitch(pendingSwitch, switchHasCommitted, 'finally');
                notifySettledSwitch();
                _ensureSocketReconnectIfDropped();
                // window._currentCatgirlSwitchId 故意不清——它是 VRM applyLighting retry loop
                // 的 ownership token（line 794-800 用 Symbol() 标识 attempt，retry 比对
                // !== currentSwitchId 自我退出）。retry 是 setTimeout 链，可能跨 finally 还在跑；
                // 慢设备上首轮检查可能晚于 finally → null !== Symbol 判 true → retry 自杀，
                // 灯光偶发不生效。留给下次切换 line 796 的新 Symbol() 自然覆盖；老 retry 比对
                // 新 Symbol 仍然 !==，自然退出。stale attempt 苏醒走 else 分支也不动这个 token。
            } else {
                console.warn('[猫娘切换] attempt', myAttemptId, '苏醒走到 finally，但当前 attempt 已经是', S._currentSwitchAttemptId, '——保留新一轮的 isSwitchingCatgirl 不动');
            }

            // 重置 goodbyeClicked 标志，确保 showCurrentModel 可以正常运行
            forEachAvatarManager((_kind, manager) => {
                if (manager) {
                    manager._goodbyeClicked = false;
                }
            });
        }
        settleSwitchResult(
            switchHasCommitted && window.lanlan_config?.lanlan_name === newCatgirl
            && (!switchRevision || switchRevision >= (S._latestCatgirlSwitchRevision || 0))
        );
        })().catch((err) => {
            console.error('[猫娘切换] 切换收尾发生未捕获异常:', err);
            settleSwitchResult(false);
        });

        return await switchOutcomePromise;

        // Hoisted helpers placed after the P8 commit block so static order checks
        // scanning first occurrence of clearGoodbyeStateForCharacterSwitch keep matching P8.
        function _ensureSocketReconnectIfDropped() {
            if (S.isSwitchingCatgirl || S.autoReconnectTimeoutId) return;
            const sock = S.socket;
            const activeSocketDropped = !!sock && sock.readyState === WebSocket.CLOSED;
            const oldSocketDroppedBeforeReplace = !sock && !!_switchOldSocket
                && (_switchOldSocket.readyState === WebSocket.CLOSED
                    || _switchOldSocket.readyState === WebSocket.CLOSING);
            if (!activeSocketDropped && !oldSocketDroppedBeforeReplace) return;
            if (typeof connectWebSocket !== 'function') return;
            S.autoReconnectTimeoutId = setTimeout(() => {
                S.autoReconnectTimeoutId = null;
                if (S.isSwitchingCatgirl) return;
                const currentSock = S.socket;
                if (currentSock && currentSock.readyState !== WebSocket.CLOSED) return;
                connectWebSocket();
            }, 3000);
        }

        function rollForwardAfterConnectionSwitch(reason: string) {
            console.warn('[猫娘切换] 已切换到新连接但后续加载未完成，保持新角色并标记待恢复:', newCatgirl, 'reason:', reason);
            if (window.lanlan_config) {
                window.lanlan_config.lanlan_name = newCatgirl;
                if (switchRevision > (window.lanlan_config.switch_revision || 0)) {
                    window.lanlan_config.switch_revision = switchRevision;
                }
            }
            // The new role is retained even if the avatar still needs recovery.
            if (applyRename) applyRename();
            try {
                document.title = `${newCatgirl} Terminal - Project N.E.K.O.`;
            } catch (_e) { /* ignore */ }
            rolledBackRenderer = null;
            rolledBackPngtuberName = null;
            committedRenderer = null;
            if (coldVrmLoad && getAvatarManager('vrm') === coldVrmLoad.manager
                && coldVrmLoad.manager._isLoadingModel && coldVrmLoad.manager._activeLoadToken === coldVrmLoad.token) {
                retiredColdVrmLoads.set(coldVrmLoad.manager, coldVrmLoad.token);
            }
            const targetRenderer = configuredRenderer(window.lanlan_config);
            if (localModelPage && targetRenderer !== 'vrm') {
                try { getAvatarManager('vrm')?.retireAfterNonVrmCommit?.(); }
                catch (retireErr) { console.warn('[猫娘切换] 前滚收尾 VRM 加载失败:', retireErr); }
            }
            const prevRecovery = failedModelRecovery;
            if (localModelPage) {
                _setFailedModelRecovery({
                    name: newCatgirl,
                    renderer: targetRenderer,
                    switchRevision,
                });
            } else {
                _setFailedModelRecovery(null);
            }
            if (prevRecovery && prevRecovery.name !== newCatgirl) {
                publishModelRecoveryState(prevRecovery.name, false, prevRecovery.switchRevision || switchRevision, 'recovered');
            }
            if (failedModelRecovery) {
                const failureReason = (retryId || recoveryRetry)
                    ? 'retry_failed'
                    : (reason === 'watchdog' ? 'watchdog' : 'roll_forward');
                publishModelRecoveryState(newCatgirl, true, switchRevision, failureReason, retryId);
            }
            const bootstrap = window.__nekoPageModelConfigPending;
            if (bootstrap && bootstrap.name !== newCatgirl && !bootstrap.pinned && switchRevision
                && (!bootstrap.revision || switchRevision >= bootstrap.revision)) {
                window.__nekoPageModelConfigPending = null;
                bootstrap.retire?.();
            }
            try {
                if (_switchOldSocket
                    && S.socket !== _switchOldSocket
                    && _switchOldSocket.readyState !== WebSocket.CLOSED
                    && _switchOldSocket.readyState !== WebSocket.CLOSING) {
                    _switchOldSocket.close();
                }
                if (_switchOldHeartbeat && S.heartbeatInterval !== _switchOldHeartbeat) {
                    clearInterval(_switchOldHeartbeat);
                }
            } catch (_e) { /* ignore socket cleanup failures */ }
            _disposeDeferredMmd();
            try {
                window.reconcilePendingIpcAvatar?.(newCatgirl, switchRevision);
                if (isChatFollower) {
                    S._committedChatScopeAttempt = myAttemptId;
                    if (switchRevision) S._committedChatScopeRevision = switchRevision;
                }
                window.appChatAvatarState?.commitCharacterSwitch(myAttemptId, {
                    uid: targetCharacterUid,
                    name: newCatgirl
                });
                window.appChatAvatar?.onCharacterScopeCommitted?.(
                    newCatgirl, switchRevision, true, undefined, undefined, isChatFollower && !!switchRevision
                );
            } catch (avatarErr) {
                console.warn('[猫娘切换] 前滚提交头像范围失败:', avatarErr);
            }
            clearGoodbyeStateForCharacterSwitch();
            // 切换入口 pauseAllAvatarRuntimesForSwitch 暂停了四类形象（含 PNGTuber _renderingPaused=true），
            // 前滚路径必须恢复目标渲染器的渲染，防止 PNGTuber 后续 show() 后仍保持冻住。
            if (localModelPage) {
                resumePausedAvatarRuntimeOnRollback(getAvatarHost());
            }
            restoreChatComposerUnlessModelManagerHidden();
            if (typeof window.resetAgentUiForCharacterSwitch === 'function') {
                Promise.resolve(window.resetAgentUiForCharacterSwitch(newCatgirl))
                    .catch(err => console.warn('[猫娘切换] 前滚刷新喵能力状态失败:', err));
            }
            rehideMainUIIfModelManagerOwnsVisibility('character-switch-rollforward');
        }
    }

    // ======================================================================
    // Public API
    // ======================================================================
    const mod: Character.CharacterApi = {
        handleCatgirlSwitch,
        needsCurrentCharacterRecovery,
        rolledBackRendererNeedsRecovery,
        waitForSwitchSettlement,
        confirmRestoredRenderer,
        needsRolledBackPageModelRecovery: name => !!name && name === window.lanlan_config?.lanlan_name
            && ownsLocalRenderer() && rolledBackRendererNeedsRecovery(name) === true,
        isRetiredColdVrmLoad: (manager, token) => token != null && window.vrmManager === manager
            && manager?._activeLoadToken === token && retiredColdVrmLoads.get(manager) === token,
        hasCommittedPageModel,
        recordCommittedRendererRefresh,
        committedPageModelAttempt: () => committedRenderer?.attemptId ?? null,
        hasOtherCommittedPageModel,
        needsModelRecovery: name => !!name && ownsLocalRenderer()
            && failedModelRecovery?.name === name && window.lanlan_config?.lanlan_name === name,
        getModelRecoverySourceId: () => MODEL_RECOVERY_SOURCE_ID,
        publishCurrentModelRecoveryState,
        getActiveAvatarKind,
    };

    // Backward-compatible window global so app.js call-sites work unchanged
    window.handleCatgirlSwitch = handleCatgirlSwitch;

    window.appCharacter = mod;

    // ======================================================================
    // Cloudsave force-terminate: clear chat UI after character reloaded
    // ======================================================================
    window.addEventListener('neko-cloudsave-character-reloaded', function (event) {
        var character_name = ((event as CustomEvent<{ character_name?: string }>).detail || {}).character_name || '';

        if (window.reactChatWindowHost && typeof window.reactChatWindowHost.clearMessages === 'function') {
            window.reactChatWindowHost.clearMessages();
        }
        if (typeof window._resetReactChatSwitchState === 'function') {
            window._resetReactChatSwitchState();
        } else if (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.reset === 'function') {
            window.AssistantTurnPipeline.reset('character-switch');
        }

        window.assistantReplyCurrentTurnId = null;

        console.info('[cloudsave] 角色 ' + character_name + ' 数据已从云端重新加载，聊天 UI 已刷新');
    });
}
