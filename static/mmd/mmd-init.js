/**
 * MMD Init - 模块加载器和自动初始化
 * 参考 vrm-init.js 结构
 */

(function initMMDLoadingHelpers() {
    if (window.MMDLoadingOverlay) return;

    const STAGE_KEYS = {
        engine: 'mmd.loadingOverlay.engine',
        settings: 'mmd.loadingOverlay.settings',
        model: 'mmd.loadingOverlay.model',
        physics: 'mmd.loadingOverlay.physics',
        idle: 'mmd.loadingOverlay.idle',
        done: 'mmd.loadingOverlay.done',
        failed: 'mmd.loadingOverlay.failed'
    };

    const STAGE_FALLBACKS = {
        engine: 'Preparing MMD engine...',
        settings: 'Loading MMD settings...',
        model: 'Loading model resources...',
        physics: 'Initializing physics...',
        idle: 'Loading idle animation...',
        done: 'MMD ready',
        failed: 'Failed to load MMD'
    };

    const OVERLAY_STYLE_ID = 'neko-mmd-loading-overlay-style';
    const OVERLAY_ID = 'neko-mmd-loading-overlay';

    function translateStage(stage) {
        const key = STAGE_KEYS[stage] || STAGE_KEYS.engine;
        const fallback = STAGE_FALLBACKS[stage] || STAGE_FALLBACKS.engine;
        if (typeof window.t === 'function') {
            return window.t(key, fallback);
        }
        return fallback;
    }

    function ensureStyle() {
        if (document.getElementById(OVERLAY_STYLE_ID)) return;
        const style = document.createElement('style');
        style.id = OVERLAY_STYLE_ID;
        style.textContent = `
            #${OVERLAY_ID} {
                position: absolute;
                inset: 0;
                display: flex;
                align-items: center;
                justify-content: center;
                box-sizing: border-box;
                padding: 24px;
                background: rgba(10, 14, 18, 0.08);
                backdrop-filter: blur(1px);
                -webkit-backdrop-filter: blur(1px);
                opacity: 0;
                visibility: hidden;
                transition: opacity 180ms ease, visibility 180ms ease;
                z-index: 30;
            }

            #${OVERLAY_ID}.is-visible {
                opacity: 1;
                visibility: visible;
            }

            #${OVERLAY_ID} .neko-mmd-loading-card {
                min-width: 240px;
                max-width: min(70vw, 420px);
                padding: 20px 22px;
                border-radius: 18px;
                border: 1px solid rgba(255, 255, 255, 0.18);
                background: rgba(10, 15, 20, 0.46);
                box-shadow: 0 12px 28px rgba(0, 0, 0, 0.14);
                color: #f4f7fb;
                text-align: center;
                font-family: inherit;
            }

            #${OVERLAY_ID} .neko-mmd-loading-spinner {
                width: 38px;
                height: 38px;
                margin: 0 auto 14px;
                border-radius: 999px;
                border: 3px solid rgba(255, 255, 255, 0.16);
                border-top-color: rgba(255, 255, 255, 0.88);
                animation: neko-mmd-loading-spin 0.9s linear infinite;
            }

            #${OVERLAY_ID} .neko-mmd-loading-stage {
                font-size: 15px;
                line-height: 1.45;
                font-weight: 700;
                letter-spacing: 0.01em;
            }

            #${OVERLAY_ID} .neko-mmd-loading-detail {
                min-height: 18px;
                margin-top: 7px;
                font-size: 12px;
                line-height: 1.5;
                color: rgba(244, 247, 251, 0.74);
                word-break: break-word;
            }

            @media (max-width: 960px) {
                #${OVERLAY_ID} {
                    padding: 16px;
                }

                #${OVERLAY_ID} .neko-mmd-loading-card {
                    max-width: min(84vw, 360px);
                }
            }

            @keyframes neko-mmd-loading-spin {
                from { transform: rotate(0deg); }
                to { transform: rotate(360deg); }
            }
        `;
        (document.head || document.documentElement).appendChild(style);
    }

    function ensureContainerVisible(container) {
        if (!container) return null;
        const computed = window.getComputedStyle(container);
        if (computed.position === 'static') {
            container.style.position = 'fixed';
            container.style.top = '0';
            container.style.left = '0';
            container.style.width = '100%';
            container.style.height = '100%';
        }
        if (!container.style.zIndex) {
            container.style.zIndex = '10';
        }
        container.style.display = 'block';
        container.style.visibility = 'visible';
        container.classList.remove('hidden');
        return container;
    }

    function getSidebarSafeOffset() {
        const sidebar = document.getElementById('sidebar');
        if (!sidebar) return 0;

        const computed = window.getComputedStyle(sidebar);
        if (computed.display === 'none' || computed.visibility === 'hidden') {
            return 0;
        }

        const rect = sidebar.getBoundingClientRect();
        const viewportWidth = window.innerWidth || document.documentElement.clientWidth || 0;
        if (rect.width < 1 || rect.height < 1 || viewportWidth <= 960) {
            return 0;
        }

        // 模型管理页的预览区在 sidebar 右侧，overlay 卡片应按预览区居中，
        // 而不是按整个窗口居中，避免卡片贴近左侧控制面板。
        const safeOffset = Math.max(0, Math.ceil(rect.right + 28));
        const remainingWidth = viewportWidth - safeOffset;
        if (remainingWidth < 320) {
            return 0;
        }

        return Math.min(safeOffset, Math.round(viewportWidth * 0.42));
    }

    function syncOverlayLayout(overlay) {
        if (!overlay) return;

        const sidebarSafeOffset = getSidebarSafeOffset();
        overlay.style.paddingTop = '';
        overlay.style.paddingRight = '';
        overlay.style.paddingBottom = '';
        overlay.style.paddingLeft = '';

        if (sidebarSafeOffset > 0) {
            overlay.style.paddingTop = '24px';
            overlay.style.paddingRight = '24px';
            overlay.style.paddingBottom = '24px';
            overlay.style.paddingLeft = `${sidebarSafeOffset}px`;
            overlay.dataset.layout = 'sidebar-safe';
        } else {
            overlay.dataset.layout = 'centered';
        }
    }

    function ensureOverlay(container) {
        let overlay = container.querySelector(`#${OVERLAY_ID}`);
        if (overlay) {
            syncOverlayLayout(overlay);
            return overlay;
        }

        overlay = document.createElement('div');
        overlay.id = OVERLAY_ID;
        overlay.setAttribute('aria-live', 'polite');
        overlay.setAttribute('aria-hidden', 'true');
        overlay.hidden = true;
        overlay.innerHTML = `
            <div class="neko-mmd-loading-card">
                <div class="neko-mmd-loading-spinner"></div>
                <div class="neko-mmd-loading-stage"></div>
                <div class="neko-mmd-loading-detail"></div>
            </div>
        `;
        container.appendChild(overlay);
        syncOverlayLayout(overlay);
        return overlay;
    }

    function getOverlayState({ ensureVisible = false } = {}) {
        const container = document.getElementById('mmd-container');
        if (!container) return { container: null, overlay: null };
        if (ensureVisible) {
            ensureContainerVisible(container);
        }
        ensureStyle();
        return {
            container,
            overlay: ensureVisible ? ensureOverlay(container) : container.querySelector(`#${OVERLAY_ID}`)
        };
    }

    function isActiveSession(container, sessionId) {
        return !!container && container.dataset.mmdLoadingSessionId === String(sessionId);
    }

    function renderOverlay(overlay, stage, detail) {
        const safeStage = STAGE_KEYS[stage] ? stage : 'engine';
        overlay.dataset.stage = safeStage;
        overlay.querySelector('.neko-mmd-loading-stage').textContent = translateStage(safeStage);
        overlay.querySelector('.neko-mmd-loading-detail').textContent = detail ? String(detail) : '';
    }

    window._createMMDLoadingSessionId = function createMMDLoadingSessionId(prefix = 'mmd') {
        const rand = Math.random().toString(36).slice(2, 8);
        return `${prefix}-${Date.now()}-${rand}`;
    };

    window._waitForMMDModules = function waitForMMDModules(timeoutMs = 10000) {
        if (window.mmdModuleLoaded) {
            return Promise.resolve();
        }
        if (window._mmdModulesFailed) {
            return Promise.reject(new Error(`MMD modules failed: ${window._mmdModulesFailed.join(', ')}`));
        }
        return new Promise((resolve, reject) => {
            let settled = false;
            const cleanup = () => {
                window.removeEventListener('mmd-modules-ready', onReady);
                window.removeEventListener('mmd-modules-failed', onFailed);
                clearTimeout(timer);
            };
            const onReady = () => {
                if (settled) return;
                settled = true;
                cleanup();
                resolve();
            };
            const onFailed = (event) => {
                if (settled) return;
                settled = true;
                cleanup();
                const failedModules = event?.detail?.failedModules || window._mmdModulesFailed || [];
                reject(new Error(`MMD modules failed: ${failedModules.join(', ')}`));
            };
            const timer = setTimeout(() => {
                if (settled) return;
                settled = true;
                cleanup();
                reject(new Error('MMD Module Load Timeout'));
            }, timeoutMs);

            window.addEventListener('mmd-modules-ready', onReady, { once: true });
            window.addEventListener('mmd-modules-failed', onFailed, { once: true });
        });
    };

    window._waitForMMDRenderFrame = async function waitForMMDRenderFrame(manager, timeoutMs = 2000) {
        if (!manager) return;
        if (typeof manager.waitForRenderFrame === 'function') {
            await manager.waitForRenderFrame(timeoutMs);
            return;
        }
        if (manager.core && typeof manager.core.waitForRenderFrame === 'function') {
            await manager.core.waitForRenderFrame(timeoutMs);
            return;
        }
        await new Promise((resolve) => {
            let settled = false;
            let timeoutId = null;

            const finish = () => {
                if (settled) return;
                settled = true;
                if (timeoutId) {
                    clearTimeout(timeoutId);
                    timeoutId = null;
                }
                resolve();
            };

            requestAnimationFrame(() => {
                if (settled) return;
                requestAnimationFrame(finish);
            });

            timeoutId = window.setTimeout(finish, Math.max(0, Number(timeoutMs) || 0));
        });
    };

    window.MMDLoadingOverlay = {
        begin(sessionId, { stage = 'engine', detail = '' } = {}) {
            const { container, overlay } = getOverlayState({ ensureVisible: true });
            if (!container || !overlay) return false;
            container.dataset.mmdLoadingSessionId = String(sessionId);
            renderOverlay(overlay, stage, detail);
            overlay.hidden = false;
            overlay.setAttribute('aria-hidden', 'false');
            overlay.classList.add('is-visible');
            return true;
        },

        update(sessionId, { stage = 'engine', detail = '' } = {}) {
            const { container, overlay } = getOverlayState();
            if (!container || !overlay || !isActiveSession(container, sessionId)) return false;
            renderOverlay(overlay, stage, detail);
            return true;
        },

        end(sessionId) {
            const { container, overlay } = getOverlayState();
            if (!container || !overlay || !isActiveSession(container, sessionId)) return false;
            delete container.dataset.mmdLoadingSessionId;
            overlay.classList.remove('is-visible');
            overlay.setAttribute('aria-hidden', 'true');
            overlay.hidden = true;
            overlay.dataset.stage = '';
            overlay.querySelector('.neko-mmd-loading-detail').textContent = '';
            return true;
        },

        fail(sessionId, { detail = '', autoHideMs = 2200 } = {}) {
            if (!this.update(sessionId, { stage: 'failed', detail })) {
                return false;
            }
            window.setTimeout(() => {
                this.end(sessionId);
            }, autoHideMs);
            return true;
        }
    };
})();

// --- MMD 模块加载逻辑 ---
(async function initMMDModules() {
    if (window.mmdModuleLoaded || window._mmdModulesLoading) return;

    const MMD_VERSION = '1.0.0';

    const loadModules = async () => {
        window._mmdModulesLoading = true;
        window._mmdModulesFailed = null;
        console.log('[MMD] 开始加载依赖模块');
        const lightweightEmbed = window.__NEKO_CARD_MAKER_EMBED__ === true;

        // 核心模块（无相互依赖，可并行）
        // vrm-lipsync-formant.js 是共享分析器（挂 window.FormantLipSyncAnalyzer），
        // MMD 与 VRM 复用同一实现。mmd-animation 在 startLipSync 时才懒实例化
        // 分析器，故与并行加载时序兼容；缺失时回退单通道路径。
        const parallelModules = [
            '/static/vrm/vrm-lipsync-formant.js',
            '/static/mmd/mmd-core.js',
            '/static/mmd/mmd-expression.js',
            '/static/mmd/mmd-animation.js',
            ...(!lightweightEmbed ? [
                '/static/avatar/avatar-touch-gestures.js',
                '/static/avatar/avatar-click-shake.js',
                '/static/mmd/mmd-interaction.js',
                '/static/mmd/mmd-cursor-follow.js'
            ] : []),
            '/static/mmd/mmd-manager.js'
        ];

        // UI 模块（公共定位 → 公共 mixin → 统一配置 → buttons → debug）
        // avatar-popup-common, avatar-ui-popup, avatar-ui-popup-config, avatar-ui-buttons
        // 已由 HTML 静态 <script> 加载，此处不再重复加载
        const sequentialModules = lightweightEmbed ? [] : [
            '/static/mmd/mmd-ui-buttons.js',
            '/static/mmd/mmd-ui-debug.js'
        ];

        const failedModules = [];
        const appendScriptSafely = (script) => {
            const attachScript = () => {
                const parent = document.head || document.body || document.documentElement;
                parent.appendChild(script);
            };
            if (!document.head && !document.body) {
                document.addEventListener('DOMContentLoaded', attachScript, { once: true });
            } else {
                attachScript();
            }
        };

        const loadScript = (moduleSrc) => {
            const baseSrc = moduleSrc.split('?')[0];
            if (document.querySelector(`script[src^="${baseSrc}"]`)) {
                return Promise.resolve();
            }

            return new Promise((resolve) => {
                const script = document.createElement('script');
                script.src = `${baseSrc}?v=${MMD_VERSION}`;
                script.onload = () => {
                    console.log(`[MMD] 模块加载成功: ${moduleSrc}`);
                    resolve();
                };
                script.onerror = () => {
                    console.error(`[MMD] 模块加载失败: ${moduleSrc}`);
                    failedModules.push(moduleSrc);
                    resolve();
                };
                appendScriptSafely(script);
            });
        };

        // 1. 并行加载核心模块
        await Promise.all(parallelModules.map(loadScript));

        // 2. 顺序加载 UI 模块
        for (const moduleSrc of sequentialModules) {
            await loadScript(moduleSrc);
        }

        if (failedModules.length === 0) {
            window.mmdModuleLoaded = true;
            window._mmdModulesLoading = false;
            window.dispatchEvent(new CustomEvent('mmd-modules-ready'));
            console.log('[MMD] 所有模块加载完成');
        } else {
            window.mmdModuleLoaded = false;
            window._mmdModulesLoading = false;
            window._mmdModulesFailed = failedModules.slice();
            window.dispatchEvent(new CustomEvent('mmd-modules-failed', {
                detail: { failedModules }
            }));
            console.error('[MMD] 部分模块加载失败:', failedModules);
        }
    };

    // Three.js 就绪后加载
    if (typeof window.THREE === 'undefined') {
        window.addEventListener('three-ready', loadModules, { once: true });
    } else {
        loadModules();
    }
})();

// 模块加载完成后，若当前是 MMD 模式则自动初始化并加载模型
async function autoInitMMDOnMainPage() {
    // 模型管理页面和角色卡导出页不自动加载
    if (window._cardExportPage) return;
    if (window.location.pathname.includes('model_manager') || document.querySelector('#vrm-model-select') !== null) return;

    if (window.__nekoStorageLocationStartupBarrier && typeof window.__nekoStorageLocationStartupBarrier.then === 'function') {
        await window.__nekoStorageLocationStartupBarrier;
    }
    await window.NekoAvatarFloatingBoot?.waitForAuthoritativeState?.();

    if (window.NekoAvatarFloatingBoot && typeof window.NekoAvatarFloatingBoot.shouldSkipUserModelBoot === 'function'
        && window.NekoAvatarFloatingBoot.shouldSkipUserModelBoot()) {
        if (typeof window.NekoAvatarFloatingBoot.markUserModelBootSkipped === 'function') {
            window.NekoAvatarFloatingBoot.markUserModelBootSkipped('mmd-init');
        }
        console.log('[MMD Init] 新手教程启动预测命中，跳过用户 MMD 模型加载');
        return;
    }

    // 等待页面配置加载完成
    if (window.pageConfigReady && typeof window.pageConfigReady.then === 'function') {
        await window.pageConfigReady;
    }

    if (window.__nekoPageModelConfigPending) return;
    if (window.appState?.isSwitchingCatgirl) {
        // Tutorial recovery can start before a switch reaches teardown. Read
        // the settled role below, not the old or provisional role mid-switch.
        do {
            if (!await window.appCharacter?.waitForSwitchSettlement?.()) return;
        } while (window.appState?.isSwitchingCatgirl);
        if (window.__nekoPageModelConfigPending || window.NekoAvatarFloatingBoot?.shouldSkipUserModelBoot?.()) return;
    }
    const modelType = (window.lanlan_config?.model_type || '').toLowerCase();
    const subType = (window.lanlan_config?.live3d_sub_type || '').toLowerCase();
    if (modelType !== 'live3d' || subType !== 'mmd') return;

    // This boot is not a central character switch. Once a switch takes over,
    // do not resume old settings/assets on the successor's (possibly reused) manager.
    const catgirlName = window.lanlan_config?.lanlan_name;
    const startupAttempt = window.appState?._switchAttemptCounter || 0;
    const initialHostToken = window.AvatarRuntimeHost?.getSwitchToken?.() ?? null;
    const effectiveMmdPath = value => {
        const raw = typeof value === 'string' ? value.trim() : '';
        return raw && raw !== 'undefined' && raw !== 'null'
            ? raw
            : '/static/mmd/Miku/Miku.pmx';
    };
    const startupMmdPath = effectiveMmdPath(window.mmdModel);
    let manager, loadToken;
    let loadStarted = false;
    let loadCompleted = false;
    let recoveryScheduled = false;
    let recordLoadedRefresh;
    const currentStillTargetsMmd = () => window.lanlan_config?.lanlan_name === catgirlName
        && (window.lanlan_config?.model_type || '').toLowerCase() === 'live3d'
        && (window.lanlan_config?.live3d_sub_type || '').toLowerCase() === 'mmd';
    const currentMmdPath = () => effectiveMmdPath(window.mmdModel);
    const rendererNeedsRecovery = () => window.appCharacter?.rolledBackRendererNeedsRecovery?.(catgirlName) === true;
    const startupAttemptChanged = () => (window.appState?._switchAttemptCounter || 0) !== startupAttempt;
    const resolvedMmdPath = value => window._mmdConvertPath ? window._mmdConvertPath(value) : value;
    const mountedManager = window.mmdManager;
    const mounted = mountedManager?.currentModel;
    // A timed-out switch can have attached a mesh without committing its owner.
    if (mounted?.mesh && mounted.url === resolvedMmdPath(startupMmdPath) && !rendererNeedsRecovery()) return;
    const revision = window.lanlan_config?.switch_revision;
    const bootOwnerAttempt = window.appCharacter?.committedPageModelAttempt?.();
    const pinnedSnapshotRefresh = revision === 0
        && window.isAcceptedPinnedPageModelSnapshot?.('mmd', catgirlName, window.mmdModel)
        && window.appCharacter?.hasCommittedPageModel?.(catgirlName, revision,
            { pinnedPreview: true, allowPositivePreviewOwner: true });
    const refreshAttempt = mounted?.mesh && mounted.url !== resolvedMmdPath(startupMmdPath)
        && (window.appCharacter?.hasCommittedPageModel?.(catgirlName, revision)
            || window.appCharacter?.hasCommittedPageModel?.(catgirlName, revision, { olderThan: true })
            || pinnedSnapshotRefresh)
        ? bootOwnerAttempt : null;
    const mountedToken = mountedManager?._activeLoadToken;
    // A failed switch can leave the same accepted refresh and the same old mesh alive.
    const ownsAcceptedRefresh = () => refreshAttempt != null
        && window.appCharacter?.committedPageModelAttempt?.() === refreshAttempt
        && window.mmdManager === mountedManager && !mountedManager._isDisposed
        && mountedManager.currentModel === mounted && mountedManager._activeLoadToken === mountedToken;
    const stillOwnsStartup = () => !window.appState?.isSwitchingCatgirl
        && currentStillTargetsMmd()
        && currentMmdPath() === startupMmdPath
        && (!manager || (window.mmdManager === manager && !manager._isDisposed))
        && (loadStarted
            ? manager._activeLoadToken === loadToken
            : !startupAttemptChanged() || ownsAcceptedRefresh()
                || (!!manager && window.mmdManager === manager
                    && !manager._isDisposed && !window.mmdManager?.currentModel?.mesh));
    const retirePendingVrmOnStartupFailure = () => {
        if (!window.appState?.isSwitchingCatgirl
            && (initialHostToken === null || window.AvatarRuntimeHost?.getSwitchToken?.() === initialHostToken)
            && window.AvatarRuntimeHost?.getLatestRequestedKind?.() === 'mmd'
            && window.AvatarRuntimeHost?.getAdapter?.('vrm')?.hasPendingCommit?.() === true) {
            window.AvatarRuntimeHost.getAdapter('vrm').retirePendingCommit();
        }
    };
    const scheduleCurrentMmdRecovery = () => {
        // A fresh initializer exits while a switch owns the page. Preserve the
        // one recovery opportunity for the surviving owner after settlement.
        if (recoveryScheduled || window.appState?.isSwitchingCatgirl || !currentStillTargetsMmd()) return;
        recoveryScheduled = true;
        Promise.resolve().then(() => autoInitMMDOnMainPage()).catch(error => {
            console.warn('[MMD Init] 回滚/路径刷新后的重新启动失败:', error);
        });
    };
    const ownsStartupAfterSwitchSettlement = async () => {
        const deadline = Date.now() + 46000;
        while (window.appState?.isSwitchingCatgirl && Date.now() < deadline) {
            await new Promise(resolve => setTimeout(resolve, 50));
        }
        if (window.appState?.isSwitchingCatgirl && loadStarted) {
            // Keep the same post-load continuation without polling or reloading
            // a mesh that may already be mounted behind the hidden canvas.
            window.MMDLoadingOverlay.end(loadingSessionId);
            const settled = await new Promise(resolve => {
                const finish = result => {
                    window.removeEventListener('neko-character-switch-settled', onSettled);
                    window.removeEventListener('pagehide', onPageHide);
                    resolve(result);
                };
                const onSettled = () => {
                    if (!window.appState?.isSwitchingCatgirl) finish(true);
                };
                const onPageHide = event => {
                    if (!event.persisted) finish(false);
                };
                window.addEventListener('neko-character-switch-settled', onSettled);
                window.addEventListener('pagehide', onPageHide);
            });
            if (!settled || window.appCharacter?.committedPageModelAttempt?.() !== bootOwnerAttempt) return false;
        } else if (window.appState?.isSwitchingCatgirl && (refreshAttempt != null || !mounted?.mesh)) {
            // A cold boot and an accepted path refresh can both outlive the
            // bounded wait. Retry only if the same role and owner survive it.
            const clearResume = () => {
                window.removeEventListener('neko-character-switch-settled', resumeBoot);
                window.removeEventListener('pagehide', onPageHide);
            };
            const resumeBoot = () => {
                if (window.appState?.isSwitchingCatgirl) return;
                clearResume();
                if (currentStillTargetsMmd() && currentMmdPath() === startupMmdPath
                    && window.appCharacter?.committedPageModelAttempt?.() === bootOwnerAttempt) {
                    scheduleCurrentMmdRecovery();
                }
            };
            const onPageHide = event => {
                if (!event.persisted) clearResume();
            };
            window.addEventListener('neko-character-switch-settled', resumeBoot);
            window.addEventListener('pagehide', onPageHide);
        }
        const owns = stillOwnsStartup();
        if (!owns && currentStillTargetsMmd()) {
            const activeManager = window.mmdManager;
            const pathChanged = currentMmdPath() !== startupMmdPath;
            // Preserve a successful intermediate mesh only when handing off a new saved path.
            if (pathChanged) recordLoadedRefresh?.();
            const managerReplaced = !!manager && (activeManager !== manager || manager._isDisposed);
            const startupManagerLost = !manager && startupAttemptChanged();
            const desiredResolvedPath = resolvedMmdPath(currentMmdPath());
            const activeResolvedPath = activeManager?.currentModel?.url || '';
            const wrongRenderer = rendererNeedsRecovery();
            const activeAlreadyCurrent = !!activeManager?.currentModel?.mesh
                && activeResolvedPath === desiredResolvedPath && !wrongRenderer;
            if (!activeAlreadyCurrent && (pathChanged || managerReplaced || startupManagerLost || wrongRenderer)) {
                // A same-name config refresh needs the new path; an MMD→MMD
                // failed takeover may have disposed this startup's manager.
                // Restart from current globals/settings instead of reviving the
                // stale instance.
                scheduleCurrentMmdRecovery();
            }
        }
        return owns;
    };

    const loadingSessionId = window._createMMDLoadingSessionId('mmd-main');
    window.MMDLoadingOverlay.begin(loadingSessionId, { stage: 'engine' });

    let mmdPath = startupMmdPath;
    if (!window.mmdModel || window.mmdModel === 'undefined' || window.mmdModel === 'null' || String(window.mmdModel).trim() === '') {
        console.warn('[MMD Init] MMD 模型路径为空，使用默认模型');
    }

    console.log('[MMD Init] 检测到 MMD 模式，自动初始化并加载:', mmdPath);

    // 隐藏 VRM 容器，显示 MMD 容器
    const vrmContainer = document.getElementById('vrm-container');
    if (vrmContainer) { vrmContainer.style.display = 'none'; vrmContainer.classList.add('hidden'); }
    const live2dContainer = document.getElementById('live2d-container');
    if (live2dContainer) { live2dContainer.style.display = 'none'; live2dContainer.classList.add('hidden'); }
    const mmdContainer = document.getElementById('mmd-container');
    if (mmdContainer) { mmdContainer.classList.remove('hidden'); mmdContainer.style.display = 'block'; mmdContainer.style.visibility = 'visible'; }
    const mmdCanvas = document.getElementById('mmd-canvas');
    if (mmdCanvas) {
        // 保持 canvas 隐藏直到模型真正 ready，避免旧帧或首帧透过 loading overlay 露出。
        mmdCanvas.style.visibility = 'hidden';
        mmdCanvas.style.pointerEvents = 'none';
    }

    try {
        await window._waitForMMDModules(10000);
        if (!await ownsStartupAfterSwitchSettlement()) return;
        // A stale mesh does not make its canvas or renderer stale. loadModel
        // already retires the old mesh and animation without recreating WebGL.
        if (mounted?.mesh && window.mmdManager === mountedManager && mountedManager.currentModel === mounted
            && mountedManager.scene && mountedManager.renderer && !mountedManager._isDisposed
            && !mountedManager.renderer.getContext?.()?.isContextLost?.()) {
            manager = mountedManager;
            _stopMmdIdleRotation();
            manager.currentAnimationUrl = null;
        } else {
            manager = await initMMDModel();
        }
        if (!await ownsStartupAfterSwitchSettlement()) return;
        if (!manager) {
            const replacementManager = window.mmdManager;
            if (replacementManager && !replacementManager._isDisposed) {
                // Another owner replaced the manager while initMMDModel awaited.
                // Its loading/model lifecycle owns the surface; do not overlay a
                // stale failure from this retired startup attempt.
                window.MMDLoadingOverlay.end(loadingSessionId);
                return;
            }
            const detail = (window.t && window.t('mmd.managerInitFailed')) || 'MMD 管理器初始化失败';
            window.MMDLoadingOverlay.fail(loadingSessionId, { detail });
            retirePendingVrmOnStartupFailure();
            return;
        }
        if (manager) {
            // 先获取保存的设置，预置影响加载路径的字段（如物理开关）
            let savedSettings = null;
            if (catgirlName) {
                try {
                    window.MMDLoadingOverlay.update(loadingSessionId, { stage: 'settings' });
                    const settingsRes = await fetch('/api/characters/catgirl/' + encodeURIComponent(catgirlName) + '/mmd_settings');
                    if (settingsRes.ok) {
                        const settingsData = await settingsRes.json();
                        if (!await ownsStartupAfterSwitchSettlement()) return;
                        if (settingsData.success && settingsData.settings) {
                            savedSettings = settingsData.settings;
                        }
                    }
                } catch (settingsErr) {
                    console.warn('[MMD Init] 获取MMD设置失败:', settingsErr);
                }
            }

            if (!await ownsStartupAfterSwitchSettlement()) return;
            const resolvedPath = window._mmdConvertPath ? window._mmdConvertPath(mmdPath) : mmdPath;
            window.MMDLoadingOverlay.update(loadingSessionId, { stage: 'model' });
            // Once this load starts, its own resulting mesh is not evidence of
            // takeover. The manager's existing token already distinguishes it.
            // A switch can own the renderer in the microtask after settlement. Wait
            // for a failed takeover rather than retiring the only current-model boot.
            while (!stillOwnsStartup()) {
                if (!await ownsStartupAfterSwitchSettlement()) return;
            }
            // Fall back to the active quality preset, not the previous role's settings.
            // An explicit per-role override still wins before any physics warmup.
            const physics = savedSettings?.physics;
            manager.enablePhysics = physics?.enabled == null ? window.renderQuality !== 'low' : !!physics.enabled;
            manager.physicsStrength = physics?.strength == null ? 1.0 : Math.max(0.1, Math.min(2.0, physics.strength));
            const loading = manager.loadModel(resolvedPath, { loadingSessionId });
            loadToken = manager._activeLoadToken;
            loadStarted = true;
            const loaded = await loading;
            const loadedModel = manager.currentModel;
            loadCompleted = true;
            if (refreshAttempt != null && loaded && loadedModel?.url === resolvedPath) {
                recordLoadedRefresh = () => window.appCharacter?.recordCommittedRendererRefresh?.(catgirlName, 'mmd', {
                    attempt: refreshAttempt, manager, token: loadToken,
                    previous: mounted.mesh, mounted: loadedModel.mesh,
                });
            }
            if (!await ownsStartupAfterSwitchSettlement()) return;

            // 加载完成后应用外观设置（光照/渲染/鼠标跟踪）
            // physics 已在 loadModel 前预置，不在此重复应用
            // （warmup 后变更重力或切换物理开关会导致拉丝/爆炸）
            if (savedSettings) {
                const { physics, ...nonPhysicsSettings } = savedSettings;
                manager.applySettings(nonPhysicsSettings);
            }

            // 播放待机动作 & 启动轮换
            if (catgirlName) {
                try {
                    const charRes = await fetch('/api/characters');
                    if (charRes.ok) {
                        const charData = await charRes.json();
                        if (!await ownsStartupAfterSwitchSettlement()) return;
                        const catData = charData?.['猫娘']?.[catgirlName];
                        // 优先取列表，向前兼容单字符串
                        let idleList = catData?.mmd_idle_animations;
                        if (!Array.isArray(idleList)) {
                            const single = catData?.mmd_idle_animation;
                            idleList = single ? [single] : [];
                        }
                        if (idleList.length > 0) {
                            try {
                                window.MMDLoadingOverlay.update(loadingSessionId, { stage: 'idle' });
                                await manager.loadAnimation(idleList[0]);
                                if (!await ownsStartupAfterSwitchSettlement()) return;
                                manager.playAnimation();
                                console.log('[MMD Init] 已播放待机动作:', idleList[0]);
                                // 多于 1 个时启动轮换
                                _startMmdIdleRotation(idleList);
                            } catch (idleErr) {
                                console.warn('[MMD Init] 播放待机动作失败:', idleErr);
                            }
                        }
                    }
                } catch (idleErr) {
                    console.warn('[MMD Init] 获取角色待机动作失败:', idleErr);
                }
            }

            if (!await ownsStartupAfterSwitchSettlement()) return;
            window.MMDLoadingOverlay.update(loadingSessionId, { stage: 'done' });
            await window._waitForMMDRenderFrame(manager);
            if (!await ownsStartupAfterSwitchSettlement()) return;
            window.MMDLoadingOverlay.end(loadingSessionId);
            if (mmdCanvas) {
                mmdCanvas.style.visibility = 'visible';
                mmdCanvas.style.pointerEvents = 'auto';
            }
            recordLoadedRefresh?.();
            window.appCharacter?.confirmRestoredRenderer?.(catgirlName, 'mmd', manager.currentModel?.mesh);
            const hostForMmd = window.AvatarRuntimeHost;
            const hostSwitchedAwayFromMmd = Boolean(
                hostForMmd
                && typeof hostForMmd.getLatestRequestedKind === 'function'
                && hostForMmd.getLatestRequestedKind()
                && hostForMmd.getLatestRequestedKind() !== 'mmd'
            );
            if (!hostSwitchedAwayFromMmd && !manager._isDisposed && manager.currentModel?.mesh) {
                hostForMmd?.markActive?.('mmd', { modelPath: resolvedPath, source: 'mmd-init' });
            }
            console.log('[MMD Init] MMD 模型自动加载完成');
        }
    } catch (e) {
        const deferredFailure = loadStarted && !loadCompleted && window.appState?.isSwitchingCatgirl;
        if (deferredFailure) {
            // The loader already tried its normal fallback. Report its error
            // only if this startup still owns the page after the switch settles.
            window.MMDLoadingOverlay.end(loadingSessionId);
            do {
                if (!await window.appCharacter?.waitForSwitchSettlement?.()) return;
            } while (window.appState?.isSwitchingCatgirl);
            if (window.appCharacter?.committedPageModelAttempt?.() !== bootOwnerAttempt
                || mmdContainer?.dataset.mmdLoadingSessionId) return;
        }
        if (stillOwnsStartup()) {
            console.error('[MMD Init] MMD 自动加载失败:', e);
            if (deferredFailure) window.MMDLoadingOverlay.begin(loadingSessionId, { stage: 'failed' });
            window.MMDLoadingOverlay.fail(loadingSessionId, { detail: e?.message || String(e) });
            retirePendingVrmOnStartupFailure();
        }
    } finally {
        if (!stillOwnsStartup()) window.MMDLoadingOverlay.end(loadingSessionId);
    }
}

window.autoInitMMDOnMainPage = autoInitMMDOnMainPage;
autoInitMMDOnMainPage();

// ── 主页面 MMD 待机动作轮换 ──────────────────────────────
// 策略：优先在动画一轮播完（loop 事件）时切换，避免动作中途跳变；
//       20 秒回退定时器仅在动画过长时强制切换。
let _mmdIdleTimer = null;
let _mmdIdleLastUrl = null;
let _mmdIdleLoopCleanup = null;
let _mmdIdleRotationGeneration = 0;

function _clearMmdIdleSchedule() {
    if (_mmdIdleTimer) {
        clearTimeout(_mmdIdleTimer);
        _mmdIdleTimer = null;
    }
    if (_mmdIdleLoopCleanup) {
        _mmdIdleLoopCleanup();
        _mmdIdleLoopCleanup = null;
    }
}

function _startMmdIdleRotation(urls) {
    _stopMmdIdleRotation();
    const generation = _mmdIdleRotationGeneration;
    const isRotationCurrent = () => generation === _mmdIdleRotationGeneration;
    if (!Array.isArray(urls) || urls.length < 2) return;

    function pickRandom() {
        const candidates = urls.filter(u => u !== _mmdIdleLastUrl);
        return candidates[Math.floor(Math.random() * candidates.length)] || urls[0];
    }

    async function switchToNext() {
        if (!isRotationCurrent()) return;
        _clearMmdIdleSchedule();

        // Jukebox 舞蹈播放中：不打断，续期定时器等舞蹈结束后再轮换
        if (window.Jukebox?.State?.isVMDPlaying) {
            scheduleFallback();
            return;
        }

        const mgr = window.mmdManager;
        if (!mgr || mgr._isDisposed || !mgr.currentModel) return;

        try {
            const url = pickRandom();
            if (url) {
                // 不在此处 stopAnimation — stopAnimation() 会调用 skeleton.pose() 重置到 T-pose，
                // 而 await loadAnimation 期间渲染循环会显露这个 T-pose，造成闪帧。
                // loadAnimation 内部通过 _cleanupAnimation 清理旧动画，并以同步方式应用新动画第 0 帧
                // （pose() → mixer.update(0) → updateMatrixWorld 同步完成，不跨渲染帧），
                // 所以旧动画会一直播放到新动画加载完成那一刻，无 T-pose 闪烁。
                // 与 model_manager/page-controller.js 的 _playIdleAnimation 保持一致的切换策略。
                await mgr.loadAnimation(url);
                if (!isRotationCurrent() || window.mmdManager !== mgr || mgr._isDisposed || !mgr.currentModel) return;
                mgr.playAnimation();
                _mmdIdleLastUrl = url;
                console.debug('[MMD IdleRotation] 切换待机动作:', url.split('/').pop());

                // 注册 loop 事件监听：动画一轮播完时自动切换
                const mixer = mgr.animationModule?.mixer;
                if (mixer) {
                    const handler = () => {
                        if (!isRotationCurrent()) return;
                        console.debug('[MMD IdleRotation] 动画循环完成，切换下一个');
                        switchToNext();
                    };
                    mixer.addEventListener('loop', handler);
                    _mmdIdleLoopCleanup = () => mixer.removeEventListener('loop', handler);
                }
            }
        } catch (e) {
            console.warn('[MMD IdleRotation] 切换失败:', e);
        }
        if (!isRotationCurrent()) return;
        scheduleFallback();
    }

    /** 设置回退定时器 */
    function scheduleFallback() {
        if (!isRotationCurrent()) return;
        if (_mmdIdleTimer) clearTimeout(_mmdIdleTimer);
        _mmdIdleTimer = setTimeout(() => {
            if (!isRotationCurrent()) return;
            console.debug('[MMD IdleRotation] 回退定时器触发，强制切换');
            switchToNext();
        }, 20000);
    }

    scheduleFallback();

    // 如果动画已经在播放（如 app-interpage 预先播放的第一个），
    // 立即注册 loop 监听器，不必等 20 秒回退定时器
    const mixer = window.mmdManager?.animationModule?.mixer;
    if (mixer) {
        const handler = () => {
            if (!isRotationCurrent()) return;
            console.debug('[MMD IdleRotation] 初始动画循环完成，切换下一个');
            switchToNext();
        };
        mixer.addEventListener('loop', handler);
        _mmdIdleLoopCleanup = () => mixer.removeEventListener('loop', handler);
    }
}

function _stopMmdIdleRotation() {
    _mmdIdleRotationGeneration += 1;
    _clearMmdIdleSchedule();
    _mmdIdleLastUrl = null;
}

window._stopMmdIdleRotation = _stopMmdIdleRotation;
window._startMmdIdleRotation = _startMmdIdleRotation;

// 全局路径配置
window.MMD_PATHS = {
    user_mmd: '/user_mmd',
    static_mmd: '/static/mmd'
};

window.mmdManager = null;

/**
 * 从后端同步 MMD 路径配置
 */
async function fetchMMDConfig() {
    try {
        const response = await fetch('/api/model/mmd/config');
        if (response.ok) {
            const data = await response.json();
            if (data.success && data.paths) {
                window.MMD_PATHS = {
                    ...window.MMD_PATHS,
                    ...data.paths,
                    isLoaded: true
                };
                window.dispatchEvent(new CustomEvent('mmd-paths-loaded', {
                    detail: { paths: window.MMD_PATHS }
                }));
                return true;
            }
        }
        return false;
    } catch (error) {
        console.warn('[MMD Init] 无法获取路径配置，使用默认值:', error);
        return false;
    }
}

/**
 * 路径转换：将模型路径转换为可访问的 URL
 */
window._mmdConvertPath = function (modelPath, options = {}) {
    const defaultPath = options.defaultPath || '/static/mmd/Miku/Miku.pmx';

    if (!modelPath || typeof modelPath !== 'string' || modelPath.trim() === '' ||
        modelPath === 'undefined' || modelPath === 'null' || modelPath.includes('undefined')) {
        console.warn('[MMD Path] 路径无效，使用默认路径:', modelPath);
        return defaultPath;
    }

    // 如果已经是有效的站内路径，直接返回
    const userPrefix = (window.MMD_PATHS?.user_mmd || '/user_mmd');
    const staticPrefix = (window.MMD_PATHS?.static_mmd || '/static/mmd');
    if (modelPath.startsWith(userPrefix) || modelPath.startsWith(staticPrefix)) {
        return modelPath;
    }

    // 如果是完整 URL，直接返回
    if (modelPath.startsWith('http://') || modelPath.startsWith('https://') || modelPath.startsWith('/')) {
        return modelPath;
    }

    // 否则视为相对路径，加上用户目录前缀
    return `${userPrefix}/${modelPath}`;
};

/**
 * 全局初始化函数：初始化 MMD 模型
 */
async function initMMDModel() {
    // 如果模块还没加载完，等待
    if (!window.mmdModuleLoaded) {
        await window._waitForMMDModules(10000);
    }

    if (typeof MMDManager === 'undefined') {
        console.error('[MMD Init] MMDManager 类未定义');
        return null;
    }

    // 如果已经有实例，先销毁
    if (window.mmdManager) {
        window.mmdManager.dispose();
    }

    const manager = window.mmdManager = new MMDManager();
    try {
        await manager.init('mmd-canvas', 'mmd-container');
        if (window.mmdManager !== manager || manager._isDisposed) return null;

        // 获取后端路径配置
        await fetchMMDConfig();
        if (window.mmdManager !== manager || manager._isDisposed) return null;
    } catch (err) {
        if (window.mmdManager === manager) {
            try {
                if (typeof manager.dispose === 'function') {
                    manager.dispose();
                }
            } catch (_) { /* ignore */ }
            manager._isDisposed = true;
            if (window.mmdManager === manager) {
                window.mmdManager = null;
            }
        } else {
            manager._isDisposed = true;
        }
        throw err;
    }

    console.log('[MMD Init] MMD 管理器已初始化');
    return manager;
}

// 导出到全局
window.initMMDModel = initMMDModel;
window.fetchMMDConfig = fetchMMDConfig;

function createMMDAvatarAdapter() {
    const getManager = () => window.mmdManager || null;
    const hideContainer = () => {
        const container = document.getElementById('mmd-container');
        if (container) {
            if (container.dataset && container.dataset.mmdLoadingSessionId && window.MMDLoadingOverlay?.end) {
                window.MMDLoadingOverlay.end(container.dataset.mmdLoadingSessionId);
            }
            container.style.display = 'none';
            container.classList.add('hidden');
        }
    };
    const showContainer = () => {
        const container = document.getElementById('mmd-container');
        if (container) {
            container.classList.remove('hidden');
            container.style.display = 'block';
            container.style.visibility = 'visible';
        }
        const canvas = document.getElementById('mmd-canvas');
        if (canvas) {
            canvas.style.visibility = 'visible';
        }
    };
    const removeResidualMmdUi = () => {
        if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') return;
        document.querySelectorAll('#mmd-floating-buttons, #mmd-lock-icon, #mmd-return-button-container')
            .forEach((el) => {
                if (typeof window._removeNekoFloatingButtonsElement === 'function') {
                    window._removeNekoFloatingButtonsElement(el);
                } else {
                    el.remove();
                }
            });
    };
    const restoreFloatingButtonsIfNeeded = (mgr) => {
        if (!mgr || mgr._isDisposed || !mgr.currentModel?.mesh) return;
        if (typeof mgr.setupFloatingButtons !== 'function') return;
        if (document.getElementById('mmd-floating-buttons')) return;
        mgr.setupFloatingButtons();
    };

    return {
        kind: 'mmd',
        containerId: 'mmd-container',
        prefix: 'mmd',
        getManager,
        get _idleTickMode() {
            const mgr = getManager();
            return Boolean(mgr && (mgr._idleTickMode || (mgr.core && mgr.core._idleTickMode)));
        },
        get _idleTickFps() {
            const mgr = getManager();
            if (!mgr) return null;
            if (mgr._idleTickFps != null) return mgr._idleTickFps;
            return mgr.core ? (mgr.core._idleTickFps ?? null) : null;
        },
        _enterIdleTickMode(fps) {
            const mgr = getManager();
            if (!mgr) return;
            if (typeof mgr._enterIdleTickMode === 'function') return mgr._enterIdleTickMode(fps);
            if (mgr.core && typeof mgr.core._enterIdleTickMode === 'function') return mgr.core._enterIdleTickMode(fps);
        },
        _exitIdleTickMode(restartRaf) {
            const mgr = getManager();
            if (!mgr) return;
            if (typeof mgr._exitIdleTickMode === 'function') return mgr._exitIdleTickMode(restartRaf);
            if (mgr.core && typeof mgr.core._exitIdleTickMode === 'function') return mgr.core._exitIdleTickMode(restartRaf);
        },
        _hasRenderActivity() {
            const mgr = getManager();
            if (!mgr) return false;
            if (typeof mgr._hasRenderActivity === 'function') return Boolean(mgr._hasRenderActivity());
            if (mgr.core && typeof mgr.core._hasRenderActivity === 'function') return Boolean(mgr.core._hasRenderActivity());
            return false;
        },
        boostInteractiveFPS(durationMs) {
            const mgr = getManager();
            if (!mgr) return;
            if (typeof mgr.boostInteractiveFPS === 'function') return mgr.boostInteractiveFPS(durationMs);
            if (mgr.core && typeof mgr.core._boostInteractiveFPS === 'function') return mgr.core._boostInteractiveFPS(durationMs);
        },
        isMounted() {
            const mgr = getManager();
            if (!mgr || mgr._isDisposed || !mgr.currentModel || !mgr.currentModel.mesh || mgr._shouldRender === false) {
                return false;
            }
            const container = document.getElementById('mmd-container');
            if (container && (container.style?.display === 'none' || container.classList?.contains('hidden'))) {
                return false;
            }
            return true;
        },
        mount(spec = {}, guard = null) {
            if (guard && typeof guard.isStale === 'function' && guard.isStale()) {
                return { stale: true };
            }
            if (spec && spec.prepareOnly === true) {
                const existingMgr = getManager();
                if (existingMgr && (existingMgr._goodbyeClicked || existingMgr._isInReturnState)) {
                    return { prepared: true, manager: existingMgr, skippedGoodbye: true };
                }
                showContainer();
                if (existingMgr && !existingMgr._isDisposed && existingMgr.currentModel?.mesh) {
                    const requestedPath = spec.modelPath
                        ? (window._mmdConvertPath ? window._mmdConvertPath(spec.modelPath) : spec.modelPath)
                        : '';
                    const currentUrl = existingMgr.currentModel.url || '';
                    const sameModel = !requestedPath || !currentUrl || requestedPath === currentUrl;
                    if (sameModel) {
                        if (typeof existingMgr.resumeRendering === 'function') {
                            existingMgr.resumeRendering();
                        }
                        restoreFloatingButtonsIfNeeded(existingMgr);
                    }
                }
                return { prepared: true, manager: existingMgr };
            }
            showContainer();
            return (async () => {
                let mgr = getManager();
                if (!mgr || mgr._isDisposed) {
                    try {
                        mgr = await initMMDModel();
                    } catch (err) {
                        if ((guard && typeof guard.isStale === 'function' && guard.isStale())
                            || (window.mmdManager && !window.mmdManager._isDisposed)) {
                            return { stale: true };
                        }
                        throw err;
                    }
                }
                if (guard && typeof guard.isStale === 'function' && guard.isStale()) {
                    return { stale: true };
                }
                if (!mgr || mgr._isDisposed) {
                    return { aborted: true, reason: 'mmd-manager-unavailable' };
                }
                const rawPath = spec.modelPath || window.mmdModel || '';
                if (rawPath && typeof mgr.loadModel === 'function') {
                    const resolvedPath = window._mmdConvertPath ? window._mmdConvertPath(rawPath) : rawPath;
                    const loadOptions = spec.loadOptions || {};
                    let mountLoadToken = null;
                    const isLoadSuperseded = () => Boolean(
                        (guard && typeof guard.isStale === 'function' && guard.isStale())
                        || window.mmdManager !== mgr
                        || mgr._isDisposed
                        || (mountLoadToken !== undefined && mountLoadToken !== null && mgr._activeLoadToken !== mountLoadToken)
                        || (typeof loadOptions.ownsLoad === 'function' && loadOptions.ownsLoad() === false)
                    );
                    let loadedResult;
                    try {
                        const loadPromise = mgr.loadModel(resolvedPath, loadOptions);
                        mountLoadToken = mgr._activeLoadToken;
                        loadedResult = await loadPromise;
                    } catch (err) {
                        if (isLoadSuperseded()) {
                            return { stale: true };
                        }
                        throw err;
                    }
                    if (isLoadSuperseded()) {
                        return { stale: true };
                    }
                    if (loadedResult === null) {
                        return {
                            mounted: false,
                            manager: mgr,
                            model: null
                        };
                    }
                    const canvas = document.getElementById('mmd-canvas');
                    if (canvas) {
                        canvas.style.visibility = 'visible';
                    }
                }
                if (!mgr._isDisposed && mgr.currentModel?.mesh) {
                    if (typeof mgr.resumeRendering === 'function') {
                        mgr.resumeRendering();
                    }
                    restoreFloatingButtonsIfNeeded(mgr);
                }
                return {
                    mounted: Boolean(!mgr._isDisposed && mgr.currentModel && mgr.currentModel.mesh && mgr._shouldRender !== false),
                    manager: mgr,
                    model: mgr.currentModel
                };
            })();
        },
        unmount(reason = 'switch') {
            _stopMmdIdleRotation();
            hideContainer();
            const mgr = getManager();
            if (mgr) {
                mgr._activeLoadToken = (mgr._activeLoadToken || 0) + 1;
                if (reason === 'dispose') {
                    if (typeof mgr.dispose === 'function') {
                        mgr.dispose();
                    }
                    if (window.mmdManager === mgr) {
                        window.mmdManager = null;
                    }
                } else {
                    if (typeof mgr.pauseRendering === 'function') {
                        mgr.pauseRendering();
                    }
                    if (typeof mgr.cleanupUI === 'function') {
                        mgr.cleanupUI();
                    }
                }
            }
            removeResidualMmdUi();
        },
        pauseRendering() {
            const mgr = getManager();
            if (mgr && typeof mgr.pauseRendering === 'function') {
                mgr.pauseRendering();
            }
        },
        resumeRendering() {
            const mgr = getManager();
            if (mgr && typeof mgr.resumeRendering === 'function') {
                mgr.resumeRendering();
            }
        },
        cleanupUI() {
            const mgr = getManager();
            if (mgr && typeof mgr.cleanupUI === 'function') {
                mgr.cleanupUI();
            } else {
                removeResidualMmdUi();
            }
        },
        setLocked(locked) {
            const mgr = getManager();
            if (!mgr) return;
            if (typeof mgr.setLocked === 'function') {
                mgr.setLocked(Boolean(locked));
            } else if (mgr.core && typeof mgr.core.setLocked === 'function') {
                mgr.core.setLocked(Boolean(locked));
            } else {
                mgr.isLocked = Boolean(locked);
            }
        },
        isLocked() {
            const mgr = getManager();
            if (!mgr) return false;
            if (mgr.interaction && typeof mgr.interaction.checkLocked === 'function') {
                return Boolean(mgr.interaction.checkLocked());
            }
            return Boolean(mgr.isLocked);
        },
        getCaptureDrawable() {
            const mgr = getManager();
            return mgr && typeof mgr.getCaptureDrawable === 'function' ? mgr.getCaptureDrawable() : null;
        },
        getFloatingAnchor() {
            const mgr = getManager();
            if (!mgr) return null;
            if (typeof mgr.getFloatingAnchor === 'function') return mgr.getFloatingAnchor();
            if (typeof mgr.getModelScreenBounds === 'function') return mgr.getModelScreenBounds();
            return null;
        }
    };
}

if (window.AvatarRuntimeHost && typeof window.AvatarRuntimeHost.registerAdapter === 'function') {
    window.AvatarRuntimeHost.registerAdapter(createMMDAvatarAdapter());
}
