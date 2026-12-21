/**
 * VRM Init - 全局导出和自动初始化
 */

// --- VRM 模块加载逻辑 ---
(async function initVRMModules() {
    // 如果已经加载过模块，或者正由 model_manager/runtime-loaders.js 加载中，则不再重复加载
    if (window.vrmModuleLoaded || window._vrmModulesLoading) return;

    // Propagate the page's cache-busting version to every dynamically loaded
    // VRM module. A fixed submodule version leaves old VMC sampling code in
    // browser cache even after vrm-init.js itself changes.
    const initScriptSrc = document.currentScript && document.currentScript.src;
    const VRM_VERSION = initScriptSrc
        ? (new URL(initScriptSrc, window.location.href).searchParams.get('v') || '1.0.1')
        : '1.0.1';

    const loadModules = async () => {
        console.log('[VRM] 开始加载依赖模块');
        const lightweightEmbed = window.__NEKO_CARD_MAKER_EMBED__ === true;

        // 可以并行加载的核心模块（无相互依赖）
        const parallelModules = [
            '/static/vrm/vrm-orientation.js',
            '/static/vrm/vrm-core.js',
            '/static/vrm/vrm-expression.js',
            '/static/vrm/vrm-lipsync-formant.js',
            '/static/vrm/vrm-animation.js',
            '/static/vrm/vrm-physics-profile.js',
            ...(!lightweightEmbed ? [
                '/static/avatar/avatar-touch-gestures.js',
                '/static/avatar/avatar-click-shake.js',
                '/static/vrm/vrm-interaction.js',
                '/static/vrm/vrm-cursor-follow.js'
            ] : []),
            '/static/vrm/vrm-manager.js',
            // Only install the lightweight API facade here. The full VMC
            // sender is loaded after an explicit enable/control call so the
            // disabled path has no polling, timers, or frame sampling.
            ...(!lightweightEmbed ? ['/static/vrm/vrm-vmc-loader.js'] : [])
        ];

        // 必须顺序加载的 UI 模块（公共定位 → 公共 mixin → 统一配置 → buttons）
        // avatar-popup-common, avatar-ui-popup, avatar-ui-popup-config, avatar-ui-buttons
        // 已由 HTML 静态 <script> 加载，此处不再重复加载
        const sequentialModules = lightweightEmbed ? [] : [
            '/static/vrm/vrm-ui-buttons.js'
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
            // 检查脚本是否已存在
            if (document.querySelector(`script[src^="${moduleSrc}"]`)) {
                return Promise.resolve();
            }

            return new Promise((resolve) => {
                const script = document.createElement('script');
                script.src = `${moduleSrc}?v=${VRM_VERSION}`;
                script.onload = () => {
                    console.log(`[VRM] 模块加载成功: ${moduleSrc}`);
                    resolve();
                };
                script.onerror = () => {
                    console.error(`[VRM] 模块加载失败: ${moduleSrc}`);
                    failedModules.push(moduleSrc);
                    resolve(); // 即使失败也继续
                };
                appendScriptSafely(script);
            });
        };

        // 1. 并行加载核心模块
        await Promise.all(parallelModules.map(loadScript));

        // 2. 顺序加载 UI 模块（确保 popup 在 buttons 之前完成）
        for (const moduleSrc of sequentialModules) {
            await loadScript(moduleSrc);
        }

        if (failedModules.length === 0) {
            window.vrmModuleLoaded = true;
            window.dispatchEvent(new CustomEvent('vrm-modules-ready'));
        } else {
            window.vrmModuleLoaded = false;
            window.dispatchEvent(new CustomEvent('vrm-modules-failed', {
                detail: { failedModules }
            }));
        }
    };

    // 如果 THREE 还没好，就等事件；好了就直接加载
    if (typeof window.THREE === 'undefined') {
        window.addEventListener('three-ready', loadModules, { once: true });
    } else {
        loadModules();
    }
})();

// 全局路径配置对象 (带默认值作为保底)
window.VRM_PATHS = {
    user_vrm: '/user_vrm',
    static_vrm: '/static/vrm'
};

// 全局：判断是否为移动端宽度（如果不存在则定义，避免重复定义）
window.isMobileWidth = window.isMobileWidth || (() => !window.__NEKO_IS_ELECTRON_PET__ && window.innerWidth <= 768);

const isModelManagerPage = () => window.location.pathname.includes('model_manager') || document.querySelector('#vrm-model-select') !== null;
window.vrmManager = null;

/**
 * 从后端同步路径配置
 */
async function fetchVRMConfig() {
    try {
        const response = await fetch('/api/model/vrm/config');
        if (response.ok) {
            const data = await response.json();
            if (data.success && data.paths) {
                const defaultPaths = {
                    user_vrm: '/user_vrm',
                    static_vrm: '/static/vrm'
                };

                // 合并后端返回的路径配置，保留默认值作为后备
                window.VRM_PATHS = {
                    ...defaultPaths,
                    ...data.paths,         // 后端返回的配置（覆盖默认值）
                    isLoaded: true         // 标记已加载
                };

                // 派发配置加载完成事件
                window.dispatchEvent(new CustomEvent('vrm-paths-loaded', {
                    detail: { paths: window.VRM_PATHS }
                }));

                return true;
            }
        } else {
            console.warn('[VRM Init] 获取路径配置失败，HTTP 状态:', response.status, response.statusText);
        }
        return false;
    } catch (error) {
        console.warn('[VRM Init] 无法获取路径配置，使用默认值:', error);
        return false;
    }
}

window._vrmConvertPath = function (modelPath, options = {}) {
    const defaultPath = options.defaultPath ?? '/static/vrm/sister1.0.vrm';
    if (typeof modelPath !== 'string') return defaultPath;
    modelPath = modelPath.trim();
    if (!modelPath || /^(?:undefined|null)$/i.test(modelPath)) return defaultPath;
    // Preserve valid HTTPS paths and query strings before legacy placeholder/path checks.
    if (/^https?:\/\//i.test(modelPath)) return modelPath;
    if (modelPath.includes('undefined')) return defaultPath;

    // 如果路径已经是有效的站内相对路径，直接返回，避免不必要的回退到默认路径；使用 window.VRM_PATHS 动态获取前缀，而不是硬编码
    const getConfiguredPrefixes = () => {
        if (!window.VRM_PATHS) {
            // 如果配置未加载，使用默认前缀
            return ['/static/vrm/', '/user_vrm/'];
        }

        // 处理数组或对象形状的配置
        let prefixes = [];
        if (Array.isArray(window.VRM_PATHS)) {
            prefixes = window.VRM_PATHS.map(p => (typeof p === 'string' ? p : p.path || '')).filter(Boolean);
        } else if (typeof window.VRM_PATHS === 'object') {
            // 从对象中提取路径前缀
            const userVrm = window.VRM_PATHS.user_vrm || '/user_vrm';
            const staticVrm = window.VRM_PATHS.static_vrm || '/static/vrm';
            prefixes = [
                staticVrm.endsWith('/') ? staticVrm : staticVrm + '/',
                userVrm.endsWith('/') ? userVrm : userVrm + '/'
            ];
        }

        // 如果没有有效的前缀，使用默认值
        if (prefixes.length === 0) {
            return ['/static/vrm/', '/user_vrm/'];
        }

        return prefixes;
    };

    const configuredPrefixes = getConfiguredPrefixes();
    if (configuredPrefixes.some(prefix => modelPath.startsWith(prefix))) {
        return modelPath;
    }

    let modelUrl = modelPath;

    // 确保 VRM_PATHS 已初始化
    if (!window.VRM_PATHS) {
        window.VRM_PATHS = {
            user_vrm: '/user_vrm',
            static_vrm: '/static/vrm'
        };
    }

    const userVrmPath = window.VRM_PATHS.user_vrm || '/user_vrm';
    const staticVrmPath = window.VRM_PATHS.static_vrm || '/static/vrm';

    // 处理 Windows 绝对路径（驱动器字母模式，如 C:\ 或 C:/）
    const windowsPathPattern = /^[A-Za-z]:[\\/]/;
    if (windowsPathPattern.test(modelUrl) || (modelUrl.includes('\\') && modelUrl.includes(':'))) {
        // 提取文件名并使用 user_vrm 路径
        const filename = modelUrl.split(/[\\/]/).pop();
        if (filename) {
            modelUrl = `${userVrmPath}/${filename}`;
        } else {
            return defaultPath;
        }
    } else if (modelUrl.includes('\\')) {
        // 如果包含反斜杠但不是 Windows 驱动器路径，统一转换为正斜杠
        modelUrl = modelUrl.replace(/\\/g, '/');
        if (!modelUrl.startsWith('/')) {
            modelUrl = `${userVrmPath}/${modelUrl}`;
        }
    } else if (!modelUrl.startsWith('http') && !modelUrl.startsWith('/')) {
        // 如果是相对路径（不以 http 或 / 开头），添加 user_vrm 路径前缀
        if (userVrmPath !== 'undefined' &&
            userVrmPath !== 'null' &&
            modelUrl !== 'undefined' &&
            modelUrl !== 'null') {
            modelUrl = `${userVrmPath}/${modelUrl}`;
        } else {
            console.error('[VRM Path] 路径拼接参数无效，使用默认路径:', { userVrmPath, modelUrl });
            return defaultPath;
        }
    } else {
        // 如果已经是完整路径（以 / 开头），确保格式正确；只重映射单段路径，保留多段路径
        modelUrl = modelUrl.replace(/\\/g, '/');
        if (!modelUrl.startsWith(userVrmPath + '/') && !modelUrl.startsWith(staticVrmPath + '/')) {
            const pathSegments = modelUrl.split('/').filter(Boolean);
            if (pathSegments.length === 1) {
                const filename = pathSegments[0];
                if (filename) {
                    modelUrl = `${userVrmPath}/${filename}`;
                }
            }
        }
    }

    // 最终验证：确保 modelUrl 不包含 "undefined" 或 "null"
    if (typeof modelUrl !== 'string' ||
        modelUrl.includes('undefined') ||
        modelUrl.includes('null') ||
        modelUrl.trim() === '') {
        console.error('[VRM Path] 路径转换后仍包含无效值，使用默认路径:', modelUrl);
        return defaultPath;
    }

    return modelUrl;
};



// 直接赋值确保 _vrmConvertPath 的权威性，不会被已存在的 convertVRMModelPath 覆盖
window.convertVRMModelPath = window._vrmConvertPath;

function configuredVRMAssetPath() {
    const path = window.vrmModel;
    return window.convertVRMModelPath(path == null ? '' : String(path), { defaultPath: '' });
}

function encodeLocalVRMAssetPath(path) {
    if (!/^\/(?:user_vrm|static\/vrm|workshop)\//.test(path)) return path;
    const queryIndex = path.indexOf('?');
    const pathname = queryIndex < 0 ? path : path.slice(0, queryIndex);
    const suffix = queryIndex < 0 ? '' : path.slice(queryIndex);
    // page_config and managed reloads already quote local paths, including
    // literal percent signs as %25. Keep existing URL escapes and quote the raw
    // bytes still present in legacy paths (for example, a filename with '#').
    const segments = pathname.split('/').map(segment =>
        encodeURIComponent(segment).replace(/%25(?=[0-9a-f]{2})/gi, '%'));
    return segments.join('/') + suffix;
}

// 共享的路径处理工具函数（供 vrm-core.js 和 vrm-init.js 使用）
window._vrmPathUtils = window._vrmPathUtils || {
    getFilename: (path) => {
        if (!path || typeof path !== 'string') return '';
        const parts = path.split('/').filter(Boolean);
        return parts.length > 0 ? parts[parts.length - 1].toLowerCase() : '';
    },
    normalizePath: (path) => {
        if (!path || typeof path !== 'string') return '';
        let normalized = path.replace(/^https?:\/\/[^\/]+/, '');
        // 使用 window.VRM_PATHS 动态获取路径前缀，而不是硬编码
        const userPrefix = (window.VRM_PATHS?.user_vrm || '/user_vrm').replace(/\/+$/, '');
        const staticPrefix = (window.VRM_PATHS?.static_vrm || '/static/vrm').replace(/\/+$/, '');
        // 转义正则表达式特殊字符并构建匹配模式
        const escapeRegex = (str) => str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        normalized = normalized
            .replace(new RegExp(`^${escapeRegex(userPrefix)}/`), '/')
            .replace(new RegExp(`^${escapeRegex(staticPrefix)}/`), '/');
        return normalized.toLowerCase();
    }
};

/**
 * 应用 VRM 打光配置到 vrmManager
 * @param {Object} lighting - 打光配置对象，包含 ambient, main, fill, rim, top, bottom 等属性
 * @param {Object} vrmManager - VRM 管理器实例
 * @returns {void}
 */
function applyVRMLighting(lighting, vrmManager) {
    // 如果缺少参数，提前返回
    if (!lighting || !vrmManager) {
        return;
    }

    // 映射：vrmManager 的光源属性名 → lighting 配置的键名
    const lightMapping = {
        ambientLight: 'ambient',
        mainLight: 'main',
        fillLight: 'fill',
        rimLight: 'rim',
        topLight: 'top',
        bottomLight: 'bottom'
    };

    // 遍历映射，只有当 vrmManager 属性存在且 lighting[key] !== undefined 时才设置 intensity
    for (const [vrmManagerProp, lightingKey] of Object.entries(lightMapping)) {
        if (vrmManager[vrmManagerProp] && lighting[lightingKey] !== undefined) {
            vrmManager[vrmManagerProp].intensity = lighting[lightingKey];
        }
    }

    // 应用曝光设置
    if (lighting.exposure !== undefined && vrmManager.renderer) {
        vrmManager.renderer.toneMappingExposure = lighting.exposure;
    }

    // 应用色调映射
    if (lighting.toneMapping !== undefined && vrmManager.renderer) {
        vrmManager.renderer.toneMapping = lighting.toneMapping;
    }
}

/**
 * 应用 VRM 描边粗细设置
 * @param {number} scale - 描边粗细倍率
 * @param {Object} vrmManager - VRM 管理器实例
 */
function applyVRMOutlineWidth(scale, vrmManager) {
    // 参数验证：确保 scale 是有效的有限数字且非负
    const parsedScale = Number(scale);
    if (!Number.isFinite(parsedScale) || parsedScale < 0) {
        console.warn('[VRM Outline] 无效的描边粗细值:', scale, '使用默认值 1.0');
        scale = 1.0;
    } else {
        scale = parsedScale;
    }

    if (vrmManager?.core?.applyOutlineWidth) {
        vrmManager.core.applyOutlineWidth(scale);
        return;
    }
    if (!vrmManager?.currentModel?.vrm?.scene) return;
    vrmManager.currentModel.vrm.scene.traverse((object) => {
        if (!object.isMesh && !object.isSkinnedMesh) return;
        const mats = Array.isArray(object.material) ? object.material : [object.material];
        mats.forEach(mat => {
            if (!mat || !(mat._isOutline || mat.isOutline)) return;
            if (mat._originalOutlineWidthFactor === undefined) {
                mat._originalOutlineWidthFactor = mat.outlineWidthFactor !== undefined ? mat.outlineWidthFactor : 0.002;
            }
            if (mat.outlineWidthFactor !== undefined) {
                mat.outlineWidthFactor = mat._originalOutlineWidthFactor * scale;
                mat.needsUpdate = true;
            }
        });
    });
}

function initializeVRMManager() {
    if (window.vrmManager) return;

    try {
        if (typeof window.VRMManager !== 'undefined') {
            window.vrmManager = new window.VRMManager();
        }
    } catch (error) {
        console.debug('[VRM Init] VRMManager 初始化失败，可能模块尚未加载:', error);
    }
}

/**
 * 清理 Live2D 的 UI 元素（浮动按钮、锁图标、返回按钮）
 * 提取为公共函数，避免代码重复
 */
function cleanupLive2DUIElements() {
    const elementsToRemove = [
        'live2d-floating-buttons',
        'live2d-lock-icon',
        'live2d-return-button-container'
    ];
    elementsToRemove.forEach(id => {
        const el = document.getElementById(id);
        if (el) el.remove();
    });
}

// 替换掉原有的轮询，改用标准的事件监听
window.addEventListener('vrm-modules-ready', () => {
    initializeVRMManager();

    // 如果不是管理页面或角色卡导出页，尝试自动加载模型
    if (!isModelManagerPage() && !window._cardExportPage) {
        initVRMModel();
    }
});

// A startup load can wait for config before VRMManager has a load token.
// Let same-character receipts recognize that phase, and yield to a later switch.
let ownsVRMStartup = null;
window.isVRMStartupFor = name => !!name && !!ownsVRMStartup?.(name);

// 自动初始化函数
async function initVRMModel() {
    return initVRMModelWithPathRetries(2);
}

async function initVRMModelWithPathRetries(pathRetries, previousOwner = null) {
    let retryStartup;
    // 防止重复进入：使用共享锁，避免与 checkAndLoadVRM 并发
    if (window._isVRMLoading) {
        return;
    }

    try {
        // 标记开始（共享锁）- 放在 try 块内确保 finally 能正确释放
        window._isVRMLoading = true;
        let startupName = window.lanlan_config?.lanlan_name || '';
        const initialAttempt = window.appState?._switchAttemptCounter || 0;
        let startupManager, loadToken, selectedRenderer, mountedPathRefresh, retiredPinnedLoad;
        let loadStarted = false;
        let hasVrmBootTarget = false;
        const rendererType = () => {
            const config = window.lanlan_config;
            const type = String(config?.model_type || '').trim().toLowerCase();
            return type === 'live3d' ? String(config?.live3d_sub_type || '').trim().toLowerCase() : type;
        };
        const stillOwnsStartup = () => {
            if ((startupName && startupName !== window.lanlan_config?.lanlan_name)
                || (startupManager && window.vrmManager !== startupManager)
                || (selectedRenderer !== undefined && selectedRenderer !== rendererType())) return false;
            if (retiredPinnedLoad && !loadStarted) {
                return window.appCharacter?.committedPageModelAttempt?.() === null
                    && window.appCharacter?.isRetiredColdVrmLoad?.(retiredPinnedLoad.manager, retiredPinnedLoad.token);
            }
            if (mountedPathRefresh) {
                // A failed switch advances the receipt watermark, not the committed owner.
                const { attempt, manager, model, token } = mountedPathRefresh;
                if (window.appCharacter?.committedPageModelAttempt?.() !== attempt) return false;
                if (!loadStarted) {
                    return window.vrmManager === manager && manager.currentModel === model
                        && manager._activeLoadToken === token;
                }
            }
            if (loadStarted) return startupManager._activeLoadToken === loadToken;
            // A saved-path retry is still the same startup until its next load
            // claims a token. An intervening failed attempt isn't a takeover.
            if (previousOwner) return previousOwner();
            return (window.appState?._switchAttemptCounter || 0) === initialAttempt || (startupName
                && (!window.vrmManager?.currentModel?.vrm
                    || window.appCharacter?.needsCurrentCharacterRecovery?.(startupName, { fromSnapshot: true })));
        };
        const stillOwnsStartupNow = () => !window.appState?.isSwitchingCatgirl && stillOwnsStartup();
        const ownsStartupAfterSwitchSettlement = async (deadline = Date.now() + 46000) => {
            while (window.appState?.isSwitchingCatgirl && Date.now() < deadline) {
                await new Promise(resolve => setTimeout(resolve, 50));
            }
            // Stop polling at the deadline, but keep this continuation until an
            // actual settlement. The original role, manager and load-token
            // fences below still decide whether it may touch the renderer.
            while (hasVrmBootTarget && window.appState?.isSwitchingCatgirl) {
                if (!await window.appCharacter?.waitForSwitchSettlement?.()) return false;
            }
            return stillOwnsStartupNow();
        };
        ownsVRMStartup = name => name === (startupName || window.lanlan_config?.lanlan_name) && stillOwnsStartupNow();
        if (window.__nekoStorageLocationStartupBarrier && typeof window.__nekoStorageLocationStartupBarrier.then === 'function') {
            await window.__nekoStorageLocationStartupBarrier;
        }
        await window.NekoAvatarFloatingBoot?.waitForAuthoritativeState?.();
        if (window.NekoAvatarFloatingBoot && typeof window.NekoAvatarFloatingBoot.shouldSkipUserModelBoot === 'function'
            && window.NekoAvatarFloatingBoot.shouldSkipUserModelBoot()) {
            if (typeof window.NekoAvatarFloatingBoot.markUserModelBootSkipped === 'function') {
                window.NekoAvatarFloatingBoot.markUserModelBootSkipped('vrm-init');
            }
            console.log('[VRM Init] 新手教程启动预测命中，跳过用户 VRM 模型加载');
            return;
        }
        // 1. 等待配置加载完成
        if (window.pageConfigReady && typeof window.pageConfigReady.then === 'function') {
            await window.pageConfigReady;
        }
        const resolvedStartupName = window.lanlan_config?.lanlan_name || '';
        hasVrmBootTarget = rendererType() === 'vrm';
        const mountedManager = window.vrmManager;
        const mounted = mountedManager?.currentModel;
        const revision = window.lanlan_config?.switch_revision;
        const url = configuredVRMAssetPath();
        const acceptedPinnedSnapshot = revision === 0
            && window.isAcceptedPinnedPageModelSnapshot?.('vrm', resolvedStartupName, window.vrmModel);
        const pinnedSnapshotRefresh = acceptedPinnedSnapshot
            && window.appCharacter?.hasCommittedPageModel?.(resolvedStartupName, revision,
                { pinnedPreview: true, allowPositivePreviewOwner: true });
        const stampedDesktopSnapshotRefresh = revision > 0
            && window.isAcceptedStampedDesktopVrmSnapshot?.(resolvedStartupName, revision, window.vrmModel)
            && window.appCharacter?.hasCommittedPageModel?.(resolvedStartupName, 0, { pinnedPreview: true });
        if (hasVrmBootTarget && mounted?.url && url
            // The HTTP snapshot can be newer than the still-mounted model.
            && (window.appCharacter?.hasCommittedPageModel?.(resolvedStartupName, revision)
                || window.appCharacter?.hasCommittedPageModel?.(resolvedStartupName, revision, { olderThan: true })
                || pinnedSnapshotRefresh || stampedDesktopSnapshotRefresh)) {
            const escaped = encodeLocalVRMAssetPath(url);
            const attempt = window.appCharacter?.committedPageModelAttempt?.();
            if (attempt != null && mounted.url !== url && mounted.url !== escaped) {
                mountedPathRefresh = { attempt, manager: mountedManager, model: mounted, token: mountedManager._activeLoadToken };
                if (stampedDesktopSnapshotRefresh) startupName = resolvedStartupName;
                else startupName ||= resolvedStartupName;
            }
        }
        if (!startupName && resolvedStartupName && hasVrmBootTarget) {
            // Bind a cold pinned preview only to a proven retired load, not any busy manager.
            const token = mountedManager?._activeLoadToken;
            if (acceptedPinnedSnapshot && window.appCharacter?.committedPageModelAttempt?.() === null
                && window.appCharacter?.isRetiredColdVrmLoad?.(mountedManager, token)) {
                retiredPinnedLoad = { manager: mountedManager, token };
            }
            const canBindStartup = retiredPinnedLoad || (mounted?.vrm
                ? window.appCharacter?.needsRolledBackPageModelRecovery?.(resolvedStartupName)
                : !mountedManager?._isLoadingModel);
            if (canBindStartup) startupName = resolvedStartupName;
        }
        if (window.__nekoPageModelConfigPending || !await ownsStartupAfterSwitchSettlement()) return;
        startupName ||= resolvedStartupName;
        // 在此处同步后端路径配置
        await fetchVRMConfig();
        if (!await ownsStartupAfterSwitchSettlement()) return;

        // 主动去服务器拉取最新的角色详情（包含光照）
        try {
            const currentName = window.lanlan_config?.lanlan_name;
            if (currentName) {
                // 请求完整的角色列表
                const res = await fetch('/api/characters');
                if (res.ok) {
                    let data;
                    try {
                        data = await res.json();
                    } catch (parseError) {
                        console.error('[VRM Init] JSON 解析失败:', parseError);
                        throw new Error('角色数据格式错误');
                    }
                    if (!await ownsStartupAfterSwitchSettlement()) return;
                    // 提取当前角色的数据
                    const charData = data['猫娘']?.[currentName];
                    if (charData) {
                        // 把 lighting 补全到全局配置里
                        window.lanlan_config.lighting = charData.lighting;
                        // 顺便把 VRM 路径也更新一下，防止主页存的是旧路径
                        if (charData.vrm) window.lanlan_config.vrm = charData.vrm;
                        // 待机动作配置传播到全局，供 vrm-manager.js loadModel 使用
                        if (charData.idleAnimation) window.lanlan_config.vrmIdleAnimation = charData.idleAnimation;
                        // 完整动画列表用于主页面待机轮换
                        if (Array.isArray(charData.idleAnimations)) window.lanlan_config.vrmIdleAnimations = charData.idleAnimations;
                    }
                } else {
                    if (res.status === 404) {
                        console.warn('[VRM Init] 角色数据接口不存在 (404)');
                    } else if (res.status >= 500) {
                        console.error('[VRM Init] 服务器错误:', res.status, res.statusText);
                    } else {
                        console.warn('[VRM Init] 获取角色数据失败，HTTP 状态:', res.status, res.statusText);
                    }
                }
            }
        } catch (e) {
            if (e.message === '角色数据格式错误') {
                console.error('[VRM Init] 角色数据解析失败，将使用默认设置:', e);
            } else {
                console.warn('[VRM Init] 网络请求失败，将使用默认设置:', e);
            }
        }
        if (!await ownsStartupAfterSwitchSettlement()) return;
        // 2. 获取并确定模型路径
        // 如果是模型管理页面，不自动加载模型，直接返回
        if (isModelManagerPage()) {
            console.log('[VRM Init] 模型管理页面，跳过自动模型加载');
            return;
        }

        if ((window.lanlan_config?.model_type || '').toLowerCase() === 'pngtuber') {
            console.log('[VRM Init] PNGTuber 模式，跳过 VRM 加载');
            return;
        }

        // 如果是 MMD 子类型，跳过 VRM 加载（由 mmd-init.js 处理）
        if ((window.lanlan_config?.live3d_sub_type || '').toLowerCase() === 'mmd') {
            console.log('[VRM Init] MMD 子类型，跳过 VRM 加载');
            return;
        }

        // 安全获取 window.vrmModel，处理各种边界情况（包括字符串 "undefined" 和 "null"）
        selectedRenderer = rendererType();
        const configuredPathAtSelection = window.vrmModel;
        const retryIfPathChanged = () => {
            if (window.vrmModel === configuredPathAtSelection) return false;
            if (pathRetries > 0) {
                retryStartup = async () => {
                    const deadline = Date.now() + 46000;
                    if (!await ownsStartupAfterSwitchSettlement(deadline)) return;
                    // A new switch can claim the latch before this await resumes.
                    // Keep the saved path pending on rollback, never on takeover.
                    while (!stillOwnsStartupNow()) {
                        if (!window.appState?.isSwitchingCatgirl || !await ownsStartupAfterSwitchSettlement(deadline)) return;
                    }
                    if (window.vrmModel !== configuredPathAtSelection) {
                        await initVRMModelWithPathRetries(pathRetries - 1, stillOwnsStartup);
                    }
                };
            }
            return true;
        };
        let targetModelPath = configuredVRMAssetPath();
        if (!targetModelPath) {
            const failedBoot = window.__nekoPageModelConfigFailed;
            if (failedBoot?.name && failedBoot.name === startupName) {
                // The page bootstrap exhausted its authoritative config reads.
                // Release its ownership gate so receipts/self-heal can recover,
                // but do not replace an unknown configured asset with the sample
                // VRM while authority is unavailable.
                return;
            }
            // 获取当前是否应该处于 VRM 模式
            const isVRMMode = window.lanlan_config && window.lanlan_config.model_type === 'vrm';

            // 只有在 "存在 Live2D 对象" 且 "当前配置不是 VRM 模式" 时，才真的退出
            if (window.cubism4Model && !isVRMMode) {
                return; // Live2D 模式且未强制切换，跳过 VRM 默认加载
            }

            // 如果上面的 if 没拦截住（说明我们要加载 VRM），就会执行这一行，赋予默认模型
            targetModelPath = '/static/vrm/sister1.0.vrm';
        }

        if (!window.vrmManager) {
            console.warn('[VRM Init] VRM管理器未初始化，跳过加载');
            return;
        }

        // UI 切换逻辑
        const vrmContainer = document.getElementById('vrm-container');
        if (vrmContainer) vrmContainer.style.display = 'block';

        // 隐藏Live2D容器
        const live2dContainer = document.getElementById('live2d-container');
        if (live2dContainer) live2dContainer.style.display = 'none';

        // 清理Live2D的浮动按钮和锁图标
        cleanupLive2DUIElements();

        // 清理Live2D管理器和PIXI应用
        if (window.live2dManager) {
            try {
                // 清理当前模型
                if (window.live2dManager.currentModel) {
                    if (typeof window.live2dManager.currentModel.destroy === 'function') {
                        window.live2dManager.currentModel.destroy();
                    }
                    window.live2dManager.currentModel = null;
                }
                // 清理PIXI应用
                if (window.live2dManager.pixi_app) {
                    // 停止渲染循环
                    window.live2dManager.pixi_app.ticker.stop();
                    // 清理舞台
                    if (window.live2dManager.pixi_app.stage) {
                        window.live2dManager.pixi_app.stage.removeChildren();
                    }
                    // 销毁PIXI应用释放WebGL上下文，但保留canvas元素在DOM中
                    // 第一个参数传 false：不移除 canvas view，以便切回 Live2D 时复用
                    try {
                        window.live2dManager.pixi_app.destroy(false, {
                            children: true,
                            texture: true,
                            baseTexture: true
                        });
                    } catch (destroyError) {
                        console.warn('[VRM Init] PIXI应用销毁时出现警告:', destroyError);
                    }
                    window.live2dManager.pixi_app = null;
                    // 注销 initPIXI 注册的 resize 监听器，避免泄露和空引用报错
                    if (window.live2dManager._screenChangeHandler) {
                        window.removeEventListener('resize', window.live2dManager._screenChangeHandler);
                        window.live2dManager._screenChangeHandler = null;
                    }
                    window.live2dManager.isInitialized = false;
                }
            } catch (cleanupError) {
                console.warn('[VRM Init] Live2D清理时出现警告:', cleanupError);
            }
        }

        // 初始化 Three.js 场景，传入光照配置（如果存在）
        const lightingConfig = window.lanlan_config?.lighting || null;
        startupManager = window.vrmManager;
        await startupManager.initThreeJS('vrm-canvas', 'vrm-container', lightingConfig);
        const deadline = Date.now() + 46000;
        if (!await ownsStartupAfterSwitchSettlement(deadline)) return;
        const modelUrl = encodeLocalVRMAssetPath(targetModelPath);

        // A switch can start between the async check and this turn. Do not
        // steal its load token; resume the still-current cold boot on rollback.
        while (!stillOwnsStartupNow()) {
            if (!window.appState?.isSwitchingCatgirl || !await ownsStartupAfterSwitchSettlement(deadline)) return;
        }
        if (retryIfPathChanged()) return;

        // 朝向会自动检测并保存（在vrm-core.js的loadModel中处理）
        // 如果模型背对屏幕，会自动翻转180度并保存，下次加载时直接应用
        const loading = startupManager.loadModel(modelUrl);
        loadToken = startupManager._activeLoadToken;
        loadStarted = true;
        let failed = false, loadError, loadedModel;
        try { loadedModel = await loading; }
        catch (error) { failed = true; loadError = error; }
        // A same-revision asset save can arrive during the actual download,
        // not just during Three.js initialization. Never confirm the old path.
        const postLoadDeadline = Date.now() + 46000;
        if (!await ownsStartupAfterSwitchSettlement(postLoadDeadline)) return;
        // A takeover can start as this await resumes. If it rolls back without
        // replacing the load token, this boot still owns path reconciliation.
        while (!stillOwnsStartupNow()) {
            if (!window.appState?.isSwitchingCatgirl || !await ownsStartupAfterSwitchSettlement(postLoadDeadline)) return;
        }
        // A newer saved path may reuse this successful mount as its predecessor.
        if (!failed && mountedPathRefresh && loadedModel?.url === modelUrl) {
            window.appCharacter?.recordCommittedRendererRefresh?.(startupName, 'vrm', {
                attempt: mountedPathRefresh.attempt, manager: startupManager, token: loadToken,
                previous: mountedPathRefresh.model.vrm, mounted: loadedModel.vrm,
            });
        }
        if (retryIfPathChanged()) return;
        if (failed) throw loadError;
        window.appCharacter?.confirmRestoredRenderer?.(startupName, 'vrm', startupManager.currentModel?.vrm);
        const hostForVrm = window.AvatarRuntimeHost;
        const hostSwitchedAwayFromVrm = Boolean(
            hostForVrm
            && typeof hostForVrm.getLatestRequestedKind === 'function'
            && hostForVrm.getLatestRequestedKind()
            && hostForVrm.getLatestRequestedKind() !== 'vrm'
        );
        if (!hostSwitchedAwayFromVrm && startupManager && !startupManager._isDisposed && startupManager.currentModel?.vrm) {
            hostForVrm?.markActive?.('vrm', { modelPath: modelUrl, source: 'vrm-init' });
        }

        // 启动主页面待机动作轮换（loadModel 已播放第一个，这里只调度后续切换）
        _startVrmIdleRotation(window.lanlan_config?.vrmIdleAnimations);

        // 页面加载时立即应用打光配置（如果初始化时没有传入，这里会应用）
        applyVRMLighting(window.lanlan_config?.lighting, window.vrmManager);

        // 确保描边设置在模型完全加载后应用（延迟一帧确保材质已准备好）
        const currentModelRef = window.vrmManager?.currentModel;
        const outlineScale = window.lanlan_config?.lighting?.outlineWidthScale;
        requestAnimationFrame(() => {
            // 防止竞态条件：验证模型是否仍然是同一个
            if (!stillOwnsStartupNow() || startupManager.currentModel !== currentModelRef) {
                console.debug('[VRM Outline] 模型已切换，跳过描边设置应用');
                return;
            }
            if (outlineScale !== undefined) {
                applyVRMOutlineWidth(outlineScale, window.vrmManager);
            }
        });

    } catch (error) {
        console.error('[VRM Init] 错误详情:', error.stack);
    } finally {
        // 无论成功还是失败，包括所有早期返回，最后都释放锁（共享锁）
        ownsVRMStartup = null;
        window._isVRMLoading = false;
        if (retryStartup) Promise.resolve().then(retryStartup);
    }
}

window.initVRMModel = initVRMModel;

// ── 主页面 VRM 待机动作轮换 ──────────────────────────────
// 策略：优先在动画一轮播完（loop 事件）时切换，避免动作中途跳变；
//       20 秒回退定时器仅在动画过长时强制切换。
let _vrmIdleTimer = null;
let _vrmIdleLastUrl = null;
let _vrmIdleLoopCleanup = null;
let _vrmIdleRotationGeneration = 0;
let _vrmIdleActiveUrls = null;
let _vrmIdleActiveManager = null;
let _vrmIdleActiveModel = null;
let _pausedVrmIdleRotation = null;
let _pendingCommitVrmSnapshot = null;

function _clearVrmIdleSchedule() {
    if (_vrmIdleTimer) {
        clearTimeout(_vrmIdleTimer);
        _vrmIdleTimer = null;
    }
    if (_vrmIdleLoopCleanup) {
        _vrmIdleLoopCleanup();
        _vrmIdleLoopCleanup = null;
    }
}

function _startVrmIdleRotation(urls) {
    _stopVrmIdleRotation();
    const generation = _vrmIdleRotationGeneration;
    const isRotationCurrent = () => generation === _vrmIdleRotationGeneration;
    // The semantic motion state machine owns VRMA transitions on the main 3D
    // surface. Keep the currently loaded idle, but never schedule another idle
    // clip behind the state machine's back.
    if (window.__nekoMotionOwnsVrmPlayback === true) {
        console.info('[VRM IdleRotation] disabled while semantic motion owns playback');
        return;
    }
    if (!Array.isArray(urls) || urls.length < 2) return;
    _pausedVrmIdleRotation = null;
    _vrmIdleActiveUrls = urls.slice();
    _vrmIdleActiveManager = window.vrmManager || null;
    _vrmIdleActiveModel = window.vrmManager?.currentModel || null;

    function pickRandom() {
        const candidates = urls.filter(u => u !== _vrmIdleLastUrl);
        return candidates[Math.floor(Math.random() * candidates.length)] || urls[0];
    }

    async function switchToNext() {
        if (!isRotationCurrent()) return;
        _clearVrmIdleSchedule();

        // Jukebox 舞蹈播放中：不打断，续期定时器等舞蹈结束后再轮换
        if (window.Jukebox?.State?.isVMDPlaying) {
            scheduleFallback();
            return;
        }

        const mgr = window.vrmManager;
        if (!mgr || mgr._isDisposed || !mgr.currentModel || !mgr.animation) return;

        try {
            const url = pickRandom();
            if (url) {
                if (mgr.vrmaAction) mgr.stopVRMAAnimation();
                const played = await mgr.playVRMAAnimation(url, {
                    loop: true,
                    immediate: true,
                    isIdle: true
                });
                if (!isRotationCurrent() || window.vrmManager !== mgr || mgr._isDisposed || !mgr.currentModel) return;
                if (played !== true) return;
                _vrmIdleLastUrl = url;
                console.debug('[VRM IdleRotation] 切换待机动作:', url.split('/').pop());

                // 注册 loop 事件监听：动画一轮播完时自动切换
                const mixer = mgr.animation?.vrmaMixer;
                if (mixer) {
                    const handler = () => {
                        if (!isRotationCurrent()) return;
                        console.debug('[VRM IdleRotation] 动画循环完成，切换下一个');
                        switchToNext();
                    };
                    mixer.addEventListener('loop', handler);
                    _vrmIdleLoopCleanup = () => mixer.removeEventListener('loop', handler);
                }
            }
        } catch (e) {
            console.warn('[VRM IdleRotation] 切换失败:', e);
        }
        if (!isRotationCurrent()) return;
        scheduleFallback();
    }

    /** 设置回退定时器 */
    function scheduleFallback() {
        if (!isRotationCurrent()) return;
        if (_vrmIdleTimer) clearTimeout(_vrmIdleTimer);
        _vrmIdleTimer = setTimeout(() => {
            if (!isRotationCurrent()) return;
            console.debug('[VRM IdleRotation] 回退定时器触发，强制切换');
            switchToNext();
        }, 20000);
    }

    scheduleFallback();

    // 如果动画已经在播放（如外部预先播放的第一个待机动作），
    // 立即注册 loop 监听器，不必等 20 秒回退定时器
    const mixer = window.vrmManager?.animation?.vrmaMixer;
    if (mixer) {
        const handler = () => {
            if (!isRotationCurrent()) return;
            console.debug('[VRM IdleRotation] 初始动画循环完成，切换下一个');
            switchToNext();
        };
        mixer.addEventListener('loop', handler);
        _vrmIdleLoopCleanup = () => mixer.removeEventListener('loop', handler);
    }
}

function _stopVrmIdleRotation() {
    _vrmIdleRotationGeneration += 1;
    _clearVrmIdleSchedule();
    _vrmIdleLastUrl = null;
    _vrmIdleActiveUrls = null;
    _vrmIdleActiveManager = null;
    _vrmIdleActiveModel = null;
}

function _snapshotVrmIdleRotationForPendingCommit(mgr) {
    if (!mgr || mgr._isDisposed || !mgr.currentModel) {
        _pausedVrmIdleRotation = null;
        return;
    }
    if (Array.isArray(_vrmIdleActiveUrls)
        && _vrmIdleActiveUrls.length >= 2
        && _vrmIdleActiveManager === mgr
        && _vrmIdleActiveModel === mgr.currentModel) {
        _pausedVrmIdleRotation = {
            manager: mgr,
            model: mgr.currentModel,
            urls: _vrmIdleActiveUrls.slice(),
            lastUrl: _vrmIdleLastUrl
        };
    } else if (_pausedVrmIdleRotation
        && (_pausedVrmIdleRotation.manager !== mgr || _pausedVrmIdleRotation.model !== mgr.currentModel)) {
        _pausedVrmIdleRotation = null;
    }
}

function _restorePausedVrmIdleRotation(targetMgr) {
    const mgr = targetMgr || window.vrmManager;
    if (_pendingCommitVrmSnapshot && (!mgr || _pendingCommitVrmSnapshot.manager === mgr)) {
        _pendingCommitVrmSnapshot = null;
    }
    const saved = _pausedVrmIdleRotation;
    if (!saved) return false;
    if (!mgr || mgr._isDisposed || window.vrmManager !== mgr
        || mgr !== saved.manager || !mgr.currentModel || mgr.currentModel !== saved.model) {
        _pausedVrmIdleRotation = null;
        return false;
    }
    _pausedVrmIdleRotation = null;
    if (window.__nekoMotionOwnsVrmPlayback === true) {
        return false;
    }
    if (!Array.isArray(saved.urls) || saved.urls.length < 2) {
        return false;
    }
    _startVrmIdleRotation(saved.urls);
    if (saved.lastUrl) {
        _vrmIdleLastUrl = saved.lastUrl;
    }
    return true;
}

// 暴露给外部（如 app-interpage 切模型时停止旧轮换��
window._stopVrmIdleRotation = _stopVrmIdleRotation;
window._startVrmIdleRotation = _startVrmIdleRotation;
window._restorePausedVrmIdleRotation = _restorePausedVrmIdleRotation;

// Legacy model switches may leave an inline 'none'. Restore the stylesheet
// default while keeping all independent NekoPointerGate reasons intact.
function restoreVrmCanvasInput(canvas) {
    if (canvas?.style?.pointerEvents === 'none') {
        canvas.style.removeProperty?.('pointer-events');
    }
}

// 添加强制解锁函数
window.forceUnlockVRM = function () {
    if (window.vrmManager && window.vrmManager.interaction) {
        window.vrmManager.interaction.setLocked(false);
        restoreVrmCanvasInput(window.vrmManager.canvas);
    }
};

const restoreVrmFloatingButtonsIfNeeded = (mgr) => {
    if (!mgr || mgr._isDisposed || !mgr.currentModel?.vrm) return;
    if (typeof mgr.setupFloatingButtons !== 'function') return;
    if (document.getElementById('vrm-floating-buttons')) return;
    mgr.setupFloatingButtons();
};

// 手动触发主页VRM模型检查的函数
window.checkAndLoadVRM = async function () {
    // 角色卡导出页、配置启动待定或在途模型热重载期间不自动加载
    if (window._cardExportPage || window.__nekoPageModelConfigPending || window._modelReloadInFlight) return;
    // 使用共享锁，避免与 initVRMModel 并发
    if (window._isVRMLoading) return;
    window._isVRMLoading = true;
    const getLocalRenderer = () => {
        const currentType = String(window.lanlan_config?.model_type || '').trim().toLowerCase();
        const currentSub = String(window.lanlan_config?.live3d_sub_type || '').trim().toLowerCase();
        return currentType === 'live3d' ? (currentSub || 'vrm') : currentType;
    };
    const isHiddenByModelManager = () => typeof window.isMainUIHiddenByModelManager === 'function'
        && window.isMainUIHiddenByModelManager() === true;
    const hasTemporaryRuntimeAvatarOverride = () => Boolean(
        window.__nekoTemporaryAvatarOverrideActive === true
        || window.nekoYuiGuideLive2dPreparing === true
        || window.universalTutorialManager?._yuiGuideLifecycleActive === true
        || window.universalTutorialManager?.isActive === true
    );
    const initialHostToken = window.AvatarRuntimeHost?.getSwitchToken?.() ?? null;
    const initialLocalRenderer = getLocalRenderer();
    const initialReloadGeneration = Number(window._modelReloadGeneration) || 0;
    try {
        // 确保配置已同步 (防止直接调用此函数时配置还没加载) 
        if (!window.VRM_PATHS.isLoaded) {
            await fetchVRMConfig();
        }

        // 1. 获取当前角色名称
        let currentCharacterName = window.lanlan_config?.lanlan_name;
        if (!currentCharacterName) {
            console.debug('[VRM Check] 未找到当前角色名称，跳过检查');
            return;
        }
        const isStillCurrentVrmCheck = () => {
            if (window._cardExportPage || window.__nekoPageModelConfigPending || window._modelReloadInFlight) return false;
            if ((Number(window._modelReloadGeneration) || 0) !== initialReloadGeneration) return false;
            if (window.appState?.isSwitchingCatgirl) return false;
            if (currentCharacterName && window.lanlan_config?.lanlan_name && window.lanlan_config.lanlan_name !== currentCharacterName) {
                return false;
            }
            // 允许跨类型兜底（本地仍为 live2d/mmd/pngtuber、服务端已切到 vrm），
            // 仅在异步检查期间本地渲染类型发生变化且变为非 vrm 时判为过期。
            const currentRenderer = getLocalRenderer();
            if (currentRenderer && currentRenderer !== 'vrm' && currentRenderer !== initialLocalRenderer) {
                return false;
            }
            const host = window.AvatarRuntimeHost;
            if (host && initialHostToken !== null && typeof host.getSwitchToken === 'function'
                && host.getSwitchToken() !== initialHostToken) {
                return false;
            }
            return true;
        };

        // 2. 获取角色配置
        const charResponse = await fetch('/api/characters');
        if (!charResponse.ok) {
            console.error('[VRM] 获取角色配置失败');
            return;
        }

        const charactersData = await charResponse.json();
        const catgirlConfig = charactersData['猫娘']?.[currentCharacterName];

        if (!catgirlConfig) {
            console.debug('[VRM Check] 未找到当前角色配置，跳过检查');
            return;
        }

        const rawModelType = String(catgirlConfig.model_type || 'live2d').trim().toLowerCase();
        const rawLive3dSubType = String(
            catgirlConfig._reserved?.avatar?.live3d_sub_type
            || catgirlConfig.live3d_sub_type
            || ''
        ).trim().toLowerCase();
        const newModelPath = catgirlConfig.vrm || catgirlConfig._reserved?.avatar?.vrm?.model_path || '';
        const isServerVrm = rawModelType === 'vrm'
            || (rawModelType === 'live3d' && rawLive3dSubType !== 'mmd'
                && (rawLive3dSubType === 'vrm' || Boolean(newModelPath)));
        if (!isServerVrm) {
            if (!isHiddenByModelManager()) {
                window.__nekoDeferredVrmCheckAfterMainUIShow = false;
            }
            console.debug('[VRM Check] 当前角色不是 VRM 模式，跳过检查');
            return;
        }

        // 3. 获取VRM路径
        if (!newModelPath) {
            console.debug('[VRM Check] VRM 路径为空，跳过检查');
            return;
        }
        if (!isStillCurrentVrmCheck()) {
            return;
        }

        // 4. 先确认 VRM 管理器就绪，避免卸载其他形象后因缺管理器留下空白
        if (!window.vrmManager) {
            return;
        }

        // 5. 跨类型兜底清理状态快照：延后至 VRM 确认加载成功后再经 AvatarRuntimeHost 卸载其他形象，
        // 避免 VRM 初始化/加载失败时前一个 MMD/PNGTuber/Live2D 已被隐藏导致空白，同时避免稳态 visibilitychange
        // 无谓推进 switchToken 或打断其他运行时
        const hostForCheck = window.AvatarRuntimeHost;
        const localRendererBeforeCleanup = getLocalRenderer();
        const hostActiveBeforeCleanup = typeof hostForCheck?.getActiveKind === 'function'
            ? (hostForCheck.getActiveKind() || '')
            : '';
        const isOtherContainerVisible = (containerId) => {
            const el = document.getElementById(containerId);
            if (!el) return false;
            if (el.classList && el.classList.contains('hidden')) return false;
            const display = el.style?.display;
            return Boolean(display && display !== 'none');
        };
        let hasOtherVisibleContainer = false;
        let hasOtherMountedAdapter = false;
        ['live2d', 'mmd', 'pngtuber'].forEach((kind) => {
            const adapter = hostForCheck?.getAdapter?.(kind);
            if (adapter && typeof adapter.isMounted === 'function') {
                try {
                    if (adapter.isMounted()) hasOtherMountedAdapter = true;
                } catch (_e) { /* ignore */ }
            }
            if (isOtherContainerVisible(`${kind}-container`)) {
                hasOtherVisibleContainer = true;
            }
        });
        const isCrossTypeFallback = localRendererBeforeCleanup !== 'vrm'
            || (Boolean(hostActiveBeforeCleanup) && hostActiveBeforeCleanup !== 'vrm');
        // 教程临时 Live2D / 模型同步临时覆盖活跃时，本地非 VRM 属于有意覆盖而非跨类型漂移，
        // 严禁在此窗口卸载临时形象或把 lanlan_config 改回 VRM。
        if (isCrossTypeFallback && hasTemporaryRuntimeAvatarOverride()) {
            console.debug('[VRM Check] 临时/教程形象覆盖进行中，跳过跨类型 VRM 兜底');
            return;
        }
        const hasOtherAvatarInGoodbyeOrReturn = () => ['live2d', 'mmd', 'pngtuber'].some((kind) => {
            const mgr = hostForCheck?.getAdapter?.(kind)?.getManager?.() || window[`${kind}Manager`];
            return Boolean(mgr && (mgr._goodbyeClicked || mgr._isInReturnState));
        });
        // 目标 VRM 或当前在屏其他形象处于离开/返回态时，不得静默执行跨类型 VRM 交接。
        if (isCrossTypeFallback && (
            window.vrmManager?._goodbyeClicked
            || window.vrmManager?._isInReturnState
            || hasOtherAvatarInGoodbyeOrReturn()
        )) {
            console.debug('[VRM Check] 目标 VRM 或当前形象处于离开/返回状态，跳过跨类型 VRM 交接');
            return;
        }
        const needsCrossTypeCleanup = isCrossTypeFallback || hasOtherMountedAdapter || hasOtherVisibleContainer;
        const vrmContainer = document.getElementById('vrm-container');
        const vrmContainerWasHiddenBefore = Boolean(
            vrmContainer && (vrmContainer.style?.display === 'none' || vrmContainer.classList?.contains('hidden'))
        );

        // 非跨类型兜底场景下按既有行为预先显示 VRM 容器（请安/返回态或模型管理器隐藏主界面时禁止取消隐藏）；
        // 跨类型兜底场景延后至 VRM 模型加载成功后统一切换，防止加载失败遮挡旧形象
        if (!needsCrossTypeCleanup
            && vrmContainer
            && !window.vrmManager?._goodbyeClicked
            && !window.vrmManager?._isInReturnState
            && !isHiddenByModelManager()) {
            vrmContainer.classList.remove('hidden');
            vrmContainer.style.display = 'block';
        }

        // 6. 使用统一的路径转换工具函数
        const convertedPath = window.convertVRMModelPath(newModelPath);
        const modelUrl = /^\/(?:user_vrm|static\/vrm|workshop)\//.test(convertedPath)
            ? convertedPath.split('/').map(encodeURIComponent).join('/') : convertedPath;

        const checkVrmManager = window.vrmManager;
        let checkLoadToken = null;
        let needReload = false;
        const restoreFailedCrossTypeVrmContainer = () => {
            if (!needsCrossTypeCleanup || !vrmContainerWasHiddenBefore || !isStillCurrentVrmCheck()) {
                return;
            }
            if (needReload && checkLoadToken != null && window.vrmManager?._activeLoadToken !== checkLoadToken) {
                return;
            }
            const activeKindNow = typeof hostForCheck?.getActiveKind === 'function'
                ? (hostForCheck.getActiveKind() || '')
                : '';
            if (activeKindNow === 'vrm') {
                return;
            }
            if (window.vrmManager && typeof window.vrmManager.pauseRendering === 'function') {
                try { window.vrmManager.pauseRendering(); } catch (_) { /* ignore */ }
            }
            if (vrmContainer) {
                vrmContainer.style.display = 'none';
                vrmContainer.classList.add('hidden');
            }
        };

        // 7. 初始化Three.js场景，传入光照配置（如果存在）
        if (!checkVrmManager._isInitialized || !checkVrmManager.scene || !checkVrmManager.camera || !checkVrmManager.renderer) {
            if (isHiddenByModelManager()) {
                console.debug('[VRM Check] 主界面被模型管理器隐藏，推迟 VRM 冷初始化与渲染循环启动');
                window.__nekoDeferredVrmCheckAfterMainUIShow = true;
                return;
            }
            window.__nekoDeferredVrmCheckAfterMainUIShow = false;
            const lightingConfig = catgirlConfig.lighting || null;
            try {
                await checkVrmManager.initThreeJS('vrm-canvas', 'vrm-container', lightingConfig);
            } catch (vrmInitErr) {
                restoreFailedCrossTypeVrmContainer();
                throw vrmInitErr;
            }
            if (!isStillCurrentVrmCheck() || window.vrmManager !== checkVrmManager || checkVrmManager._isDisposed) {
                return;
            }
        } else if (!isHiddenByModelManager()) {
            window.__nekoDeferredVrmCheckAfterMainUIShow = false;
        }

        // 8. 检查是否需要重新加载模型（使用规范化比较，避免路径前缀差异导致不必要的重载）
        const currentModelUrl = window.vrmManager.currentModel?.url;
        needReload = currentModelUrl !== modelUrl;

        const isLocalFileUrl = value => /^\/(?:user_vrm|static\/vrm|workshop)\//.test(value || '');
        if (isLocalFileUrl(currentModelUrl) && isLocalFileUrl(modelUrl)) {
            // Normalize local path segments without turning encoded delimiters
            // into URL query/fragment syntax. Custom URLs retain exact identity.
            const normalizeLocalUrl = (value) => {
                try {
                    const url = new URL(value, 'http://vrm.local');
                    return url.pathname.split('/').map(segment =>
                        encodeURIComponent(decodeURIComponent(segment))).join('/') + url.search + url.hash;
                }
                catch (_) { return value; }
            };
            const currentPath = normalizeLocalUrl(currentModelUrl);
            const newPath = normalizeLocalUrl(modelUrl);
            const isWorkshopUrl = value => /^\/workshop\//i.test(value || '');

            if (isWorkshopUrl(currentPath) || isWorkshopUrl(newPath)) {
                // Workshop 资产按项目 ID 与子目录隔离，不同项目可能共用相同文件名，
                // 仅当规范化完整路径一致时视为同一资产（等价 URL 编码已在 normalizeLocalUrl 中对齐）。
                if (currentPath === newPath) {
                    needReload = false;
                }
            } else {
                // 使用共享的路径处理工具函数（避免与 vrm-core.js 重复）
                const getFilename = window._vrmPathUtils?.getFilename;
                const normalizePath = window._vrmPathUtils?.normalizePath;

                if (!getFilename || !normalizePath) {
                    console.warn('[VRM Init] 路径处理工具函数未初始化，跳过路径比较');
                    needReload = true;
                } else {
                    const currentFilename = getFilename(currentPath);
                    const newFilename = getFilename(newPath);

                    // 首先尝试文件名匹配（最宽松，处理路径前缀差异）
                    if (currentFilename && newFilename && currentFilename === newFilename) {
                        needReload = false;
                    } else {
                        // 如果文件名不同，尝试规范化路径匹配
                        const normalizedCurrent = normalizePath(currentPath);
                        const normalizedNew = normalizePath(newPath);
                        if (normalizedCurrent && normalizedNew && normalizedCurrent === normalizedNew) {
                            needReload = false;
                        } else if (currentModelUrl === modelUrl) {
                            // 最后尝试完整路径精确匹配
                            needReload = false;
                        }
                    }
                }
            }
        }
        // 若真实 VRMManager 明确处于未就绪的空闲态（如包围盒无效提前回退为 'idle'），
        // 即便 URL 相同也必须重新加载；正在 preparing/settling 加载中时不重复触发。
        if (!needReload && typeof window.vrmManager?._loadState === 'string'
            && window.vrmManager._loadState === 'idle' && !window.vrmManager._isLoadingModel) {
            needReload = true;
        }

        if (needReload) {
            try {
                const loadingPromise = window.vrmManager.loadModel(modelUrl);
                checkLoadToken = window.vrmManager?._activeLoadToken;
                await loadingPromise;
            } catch (vrmLoadErr) {
                restoreFailedCrossTypeVrmContainer();
                throw vrmLoadErr;
            }
        }

        // 直接使用刚刚拉取的 catgirlConfig 中的 lighting
        if (!isStillCurrentVrmCheck() || window.vrmManager !== checkVrmManager || checkVrmManager._isDisposed
            || (needReload && checkLoadToken != null && checkVrmManager._activeLoadToken !== checkLoadToken)) {
            return;
        }
        const isVrmLoadReady = typeof checkVrmManager._loadState === 'string'
            ? checkVrmManager._loadState === 'ready'
            : true;
        if (!checkVrmManager.currentModel?.vrm || !isVrmLoadReady) {
            restoreFailedCrossTypeVrmContainer();
            return;
        }
        const isVrmInGoodbyeOrReturn = Boolean(
            checkVrmManager._goodbyeClicked || checkVrmManager._isInReturnState
        );
        if (isCrossTypeFallback && (
            isVrmInGoodbyeOrReturn
            || hasOtherAvatarInGoodbyeOrReturn()
            || hasTemporaryRuntimeAvatarOverride()
        )) {
            restoreFailedCrossTypeVrmContainer();
            return;
        }

        // VRM 已就绪：此时再卸载其他跨类型运行时，确保加载失败时旧形象不受影响
        if (needsCrossTypeCleanup) {
            if (hostForCheck && typeof hostForCheck.unmountOthers === 'function') {
                const unmountRes = hostForCheck.unmountOthers('vrm', 'switch', {
                    isStale: () => !isStillCurrentVrmCheck()
                        || window.vrmManager !== checkVrmManager
                        || checkVrmManager._isDisposed
                        || (isCrossTypeFallback && (
                            Boolean(checkVrmManager._goodbyeClicked || checkVrmManager._isInReturnState)
                            || hasTemporaryRuntimeAvatarOverride()
                        ))
                        || (needReload && checkLoadToken != null && checkVrmManager._activeLoadToken !== checkLoadToken),
                    forceAllOthers: isCrossTypeFallback || hasOtherVisibleContainer
                });
                const settledUnmount = (unmountRes && typeof unmountRes.then === 'function')
                    ? await unmountRes
                    : unmountRes;
                if (settledUnmount?.stale
                    || !isStillCurrentVrmCheck()
                    || window.vrmManager !== checkVrmManager
                    || checkVrmManager._isDisposed
                    || (needReload && checkLoadToken != null && checkVrmManager._activeLoadToken !== checkLoadToken)
                    || !checkVrmManager.currentModel?.vrm
                    || (typeof checkVrmManager._loadState === 'string' && checkVrmManager._loadState !== 'ready')) {
                    return;
                }
            } else {
                // 兼容兜底：无 AvatarRuntimeHost 时隐藏其他容器并清理 Live2D UI
                ['live2d-container', 'mmd-container', 'pngtuber-container'].forEach((containerId) => {
                    const containerEl = document.getElementById(containerId);
                    if (containerEl) {
                        containerEl.style.display = 'none';
                    }
                });
                if (window.pngtuberManager && typeof window.pngtuberManager.hide === 'function') {
                    window.pngtuberManager.hide();
                }
                cleanupLive2DUIElements();
            }
        }

        // 同步本地 lanlan_config.model_type 与服务端 VRM 配置保持一致
        if (window.lanlan_config && window.lanlan_config.lanlan_name === currentCharacterName) {
            if (rawModelType === 'live3d') {
                window.lanlan_config.model_type = 'live3d';
                window.lanlan_config.live3d_sub_type = 'vrm';
            } else {
                window.lanlan_config.model_type = 'vrm';
                window.lanlan_config.live3d_sub_type = '';
            }
        }
        const canPresentVrm = !isVrmInGoodbyeOrReturn && !isHiddenByModelManager();
        if (canPresentVrm) {
            if (vrmContainer) {
                vrmContainer.classList.remove('hidden');
                vrmContainer.style.display = 'block';
                vrmContainer.style.visibility = 'visible';
                if (typeof vrmContainer.style.removeProperty === 'function') {
                    vrmContainer.style.removeProperty('pointer-events');
                }
            }
            const vrmCanvas = document.getElementById('vrm-canvas') || checkVrmManager.renderer?.domElement;
            if (vrmCanvas && vrmCanvas.style) {
                if (vrmCanvas.style.display === 'none') {
                    vrmCanvas.style.display = 'block';
                }
                vrmCanvas.style.visibility = 'visible';
                restoreVrmCanvasInput(vrmCanvas);
            }
            if (checkVrmManager.renderer?.domElement && checkVrmManager.renderer.domElement !== vrmCanvas
                && checkVrmManager.renderer.domElement.style) {
                if (checkVrmManager.renderer.domElement.style.display === 'none') {
                    checkVrmManager.renderer.domElement.style.display = 'block';
                }
                checkVrmManager.renderer.domElement.style.visibility = 'visible';
                restoreVrmCanvasInput(checkVrmManager.renderer.domElement);
            }
            // 空闲低频模式（_idleTickMode）下 _animationFrameId 亦为空，不得借 resumeRendering 打破空闲降帧
            if (!checkVrmManager._animationFrameId
                && !checkVrmManager._idleTickMode
                && typeof checkVrmManager.resumeRendering === 'function') {
                checkVrmManager.resumeRendering();
            }
            // 跨类型从 Live2D/MMD/PNGTuber 切回 VRM 时，loadModel 期间 lanlan_config 尚未同步为 vrm，
            // setupFloatingButtons 可能被配置守卫跳过；配置同步后在此补建缺失的浮动按钮。
            restoreVrmFloatingButtonsIfNeeded(checkVrmManager);
        }
        const shouldMarkActive = !isVrmInGoodbyeOrReturn && (
            needsCrossTypeCleanup
            || needReload
            || localRendererBeforeCleanup !== 'vrm'
            || hostActiveBeforeCleanup !== 'vrm'
        );
        if (shouldMarkActive) {
            window.AvatarRuntimeHost?.markActive?.('vrm', { modelPath: modelUrl, source: 'vrm-check' });
        }
        const lighting = catgirlConfig.lighting;

        // 应用打光配置
        applyVRMLighting(lighting, window.vrmManager);

        // 确保描边设置在模型完全加载后应用（延迟一帧确保材质已准备好）
        const currentModelRef = window.vrmManager?.currentModel;
        const outlineScale = lighting?.outlineWidthScale;
        requestAnimationFrame(() => {
            // 防止竞态条件：验证模型是否仍然是同一个
            if (window.vrmManager?.currentModel !== currentModelRef) {
                console.debug('[VRM Outline] 模型已切换，跳过描边设置应用');
                return;
            }
            if (outlineScale !== undefined) {
                applyVRMOutlineWidth(outlineScale, window.vrmManager);
            }
        });

        // 顺便更新一下全局变量，以防万一
        if (lighting && window.lanlan_config) {
            window.lanlan_config.lighting = lighting;
        }

    } catch (error) {
        console.error('[VRM Check] 检查失败:', error);
    } finally {
        // 释放共享锁
        window._isVRMLoading = false;
    }
};

// 监听器必须放在函数外面！
const handleVisibilityChange = () => {
    if (document.visibilityState === 'visible') {
        if (!isModelManagerPage() && !window._cardExportPage && !window._modelReloadInFlight && window.checkAndLoadVRM) {
            window.checkAndLoadVRM();
        }
    }
};

document.addEventListener('visibilitychange', handleVisibilityChange);

window.cleanupVRMInit = function () {
    document.removeEventListener('visibilitychange', handleVisibilityChange);
};

function createVRMAvatarAdapter() {
    const getManager = () => window.vrmManager || null;
    const hideContainer = () => {
        const container = document.getElementById('vrm-container');
        if (container) {
            container.style.display = 'none';
            container.classList.add('hidden');
        }
    };
    const showContainer = () => {
        const container = document.getElementById('vrm-container');
        if (container) {
            container.classList.remove('hidden');
            container.style.display = 'block';
        }
    };
    const removeResidualVrmUi = () => {
        if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') return;
        document.querySelectorAll('#vrm-floating-buttons, #vrm-lock-icon, #vrm-return-button-container')
            .forEach((el) => {
                if (typeof window._removeNekoFloatingButtonsElement === 'function') {
                    window._removeNekoFloatingButtonsElement(el);
                } else {
                    el.remove();
                }
            });
    };
    const restoreFloatingButtonsIfNeeded = restoreVrmFloatingButtonsIfNeeded;
    const hasRequiredVRMModules = () => {
        const existingMgr = getManager();
        if (
            existingMgr
            && !existingMgr._isDisposed
            && (existingMgr._isInitialized || existingMgr.core || window.vrmModuleLoaded === true || typeof window.VRMCore === 'function')
        ) {
            return true;
        }
        return Boolean(
            typeof window.VRMManager === 'function'
            && (window.vrmModuleLoaded === true || typeof window.VRMCore === 'function')
        );
    };
    const waitForVRMModules = (timeoutMs = 10000) => {
        if (hasRequiredVRMModules()) {
            return Promise.resolve(true);
        }
        return new Promise((resolve) => {
            let settled = false;
            const finish = (ok) => {
                if (settled) return;
                settled = true;
                window.removeEventListener('vrm-modules-ready', onReady);
                window.removeEventListener('vrm-modules-failed', onFailed);
                clearTimeout(timer);
                resolve(ok);
            };
            const onReady = () => finish(true);
            const onFailed = () => finish(false);
            const timer = setTimeout(() => finish(false), timeoutMs);
            window.addEventListener('vrm-modules-ready', onReady, { once: true });
            window.addEventListener('vrm-modules-failed', onFailed, { once: true });
        });
    };

    return {
        kind: 'vrm',
        containerId: 'vrm-container',
        prefix: 'vrm',
        getManager,
        get _idleTickMode() {
            const mgr = getManager();
            return Boolean(mgr && mgr._idleTickMode);
        },
        get _idleTickFps() {
            const mgr = getManager();
            return mgr ? (mgr._idleTickFps ?? null) : null;
        },
        _enterIdleTickMode(fps) {
            const mgr = getManager();
            if (mgr && typeof mgr._enterIdleTickMode === 'function') {
                return mgr._enterIdleTickMode(fps);
            }
        },
        _exitIdleTickMode(restartRaf) {
            const mgr = getManager();
            if (mgr && typeof mgr._exitIdleTickMode === 'function') {
                return mgr._exitIdleTickMode(restartRaf);
            }
        },
        _hasRenderActivity() {
            const mgr = getManager();
            return Boolean(mgr && typeof mgr._hasRenderActivity === 'function' && mgr._hasRenderActivity());
        },
        boostInteractiveFPS(durationMs) {
            const mgr = getManager();
            if (!mgr) return;
            if (typeof mgr.boostInteractiveFPS === 'function') {
                return mgr.boostInteractiveFPS(durationMs);
            }
            if (typeof mgr._boostInteractiveFPS === 'function') {
                return mgr._boostInteractiveFPS(durationMs);
            }
        },
        isMounted() {
            const mgr = getManager();
            if (!mgr || mgr._isDisposed || !mgr.currentModel || !mgr.currentModel.vrm) {
                return false;
            }
            const container = document.getElementById('vrm-container');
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
                if (existingMgr && !existingMgr._isDisposed && existingMgr.currentModel?.vrm) {
                    const requestedPath = spec.modelPath
                        ? encodeLocalVRMAssetPath(window.convertVRMModelPath ? window.convertVRMModelPath(spec.modelPath) : spec.modelPath)
                        : '';
                    const currentUrl = existingMgr.currentModel.url || '';
                    const sameModel = !requestedPath || !currentUrl || requestedPath === currentUrl;
                    if (sameModel) {
                        if (typeof existingMgr.resumeRendering === 'function') {
                            existingMgr.resumeRendering();
                        }
                        _restorePausedVrmIdleRotation(existingMgr);
                        restoreFloatingButtonsIfNeeded(existingMgr);
                    } else {
                        _pendingCommitVrmSnapshot = null;
                        _pausedVrmIdleRotation = null;
                    }
                } else {
                    _pendingCommitVrmSnapshot = null;
                }
                return { prepared: true, manager: existingMgr };
            }
            _pendingCommitVrmSnapshot = null;
            _pausedVrmIdleRotation = null;
            showContainer();
            return (async () => {
                const ready = await waitForVRMModules(spec.moduleTimeoutMs || 10000);
                if (guard && typeof guard.isStale === 'function' && guard.isStale()) {
                    return { stale: true };
                }
                if (!ready || !hasRequiredVRMModules()) {
                    return { aborted: true, reason: 'vrm-modules-unavailable' };
                }
                if (!window.vrmManager || window.vrmManager._isDisposed) {
                    window.vrmManager = new window.VRMManager();
                }
                const mgr = window.vrmManager;
                const initialLoadToken = mgr._activeLoadToken ?? 0;
                const isLoadSuperseded = (expectedToken = null) => Boolean(
                    (guard && typeof guard.isStale === 'function' && guard.isStale())
                    || window.vrmManager !== mgr
                    || mgr._isDisposed
                    || (expectedToken !== undefined && expectedToken !== null && (mgr._activeLoadToken ?? 0) !== expectedToken)
                );
                if (!mgr._isInitialized || !mgr.scene || !mgr.camera || !mgr.renderer) {
                    if (typeof mgr.initThreeJS === 'function') {
                        try {
                            await mgr.initThreeJS('vrm-canvas', 'vrm-container', spec.lighting || window.lanlan_config?.lighting || null);
                        } catch (err) {
                            if (isLoadSuperseded(initialLoadToken)) {
                                return { stale: true };
                            }
                            throw err;
                        }
                    }
                }
                if (isLoadSuperseded(initialLoadToken)) {
                    return { stale: true };
                }
                const rawPath = spec.modelPath || configuredVRMAssetPath();
                if (rawPath && typeof mgr.loadModel === 'function') {
                    const converted = window.convertVRMModelPath ? window.convertVRMModelPath(rawPath) : rawPath;
                    const modelUrl = encodeLocalVRMAssetPath(converted);
                    let mountLoadToken = null;
                    let loadedResult;
                    try {
                        const loadPromise = mgr.loadModel(modelUrl, spec.loadOptions || {});
                        mountLoadToken = mgr._activeLoadToken;
                        loadedResult = await loadPromise;
                    } catch (err) {
                        if (isLoadSuperseded(mountLoadToken)) {
                            return { stale: true };
                        }
                        throw err;
                    }
                    if (isLoadSuperseded(mountLoadToken)) {
                        return { stale: true };
                    }
                    if (loadedResult === null) {
                        return {
                            mounted: false,
                            manager: mgr,
                            model: null
                        };
                    }
                }
                if (!mgr._isDisposed && mgr.currentModel?.vrm) {
                    if (typeof mgr.resumeRendering === 'function') {
                        mgr.resumeRendering();
                    }
                    restoreFloatingButtonsIfNeeded(mgr);
                }
                return {
                    mounted: Boolean(!mgr._isDisposed && mgr.currentModel && mgr.currentModel.vrm),
                    manager: mgr,
                    model: mgr.currentModel
                };
            })();
        },
        unmount(reason = 'switch', ctx = null) {
            const mgr = getManager();
            if (reason === 'switch-pending-commit') {
                _snapshotVrmIdleRotationForPendingCommit(mgr);
            } else {
                _pausedVrmIdleRotation = null;
                _pendingCommitVrmSnapshot = null;
            }
            _stopVrmIdleRotation();
            hideContainer();
            if (mgr) {
                if (reason === 'dispose') {
                    const finalizeDispose = (fromAsync) => {
                        if (window.vrmManager === mgr) {
                            window.vrmManager = null;
                        }
                        const superseded = Boolean(
                            fromAsync && (
                                (window.vrmManager && window.vrmManager !== mgr)
                                || (ctx && typeof ctx.isStale === 'function' && ctx.isStale())
                            )
                        );
                        if (!superseded) {
                            removeResidualVrmUi();
                        }
                    };
                    if (typeof mgr.dispose === 'function') {
                        let disposeRes;
                        try {
                            disposeRes = mgr.dispose();
                        } catch (err) {
                            finalizeDispose(false);
                            throw err;
                        }
                        if (typeof disposeRes?.then === 'function') {
                            return disposeRes.then(
                                (val) => {
                                    finalizeDispose(true);
                                    return val;
                                },
                                (err) => {
                                    finalizeDispose(true);
                                    throw err;
                                }
                            );
                        }
                    }
                    finalizeDispose(false);
                    return;
                } else if (reason === 'switch-pending-commit') {
                    // 切换尚未提交时保留当前 VRM 模型实例，确保目标形象加载失败后可完整回滚；
                    // 目标提交成功后由 retirePendingCommit() 或 app-character.js 的 retireAfterNonVrmCommit() 销毁旧模型。
                    mgr._activeLoadToken = (mgr._activeLoadToken || 0) + 1;
                    _pendingCommitVrmSnapshot = (!mgr._isDisposed && mgr.currentModel?.vrm)
                        ? { manager: mgr, model: mgr.currentModel, token: mgr._activeLoadToken }
                        : null;
                    if (typeof mgr.pauseRendering === 'function') {
                        mgr.pauseRendering();
                    }
                    if (typeof mgr.cleanupUI === 'function') {
                        mgr.cleanupUI();
                    }
                } else {
                    if (typeof mgr.retireAfterNonVrmCommit === 'function') {
                        mgr.retireAfterNonVrmCommit();
                    } else {
                        mgr._activeLoadToken = (mgr._activeLoadToken || 0) + 1;
                    }
                    if (typeof mgr.pauseRendering === 'function') {
                        mgr.pauseRendering();
                    }
                    if (typeof mgr.cleanupUI === 'function') {
                        mgr.cleanupUI();
                    }
                }
            }
            removeResidualVrmUi();
        },
        hasPendingCommit() {
            const snap = _pendingCommitVrmSnapshot;
            if (!snap) return false;
            if (window.appState?.isSwitchingCatgirl) return false;
            const mgr = getManager();
            if (!mgr || mgr._isDisposed || mgr !== snap.manager
                || !mgr.currentModel || mgr.currentModel !== snap.model
                || mgr._activeLoadToken !== snap.token) {
                return false;
            }
            if (this.isMounted()) {
                return false;
            }
            return true;
        },
        retirePendingCommit() {
            const snap = _pendingCommitVrmSnapshot;
            if (!snap) return false;
            if (window.appState?.isSwitchingCatgirl) return false;
            const mgr = getManager();
            if (!mgr || mgr._isDisposed || mgr !== snap.manager
                || !mgr.currentModel || mgr.currentModel !== snap.model
                || mgr._activeLoadToken !== snap.token) {
                _pendingCommitVrmSnapshot = null;
                return false;
            }
            if (this.isMounted()) {
                _pendingCommitVrmSnapshot = null;
                return false;
            }
            _pendingCommitVrmSnapshot = null;
            _pausedVrmIdleRotation = null;
            if (typeof mgr.retireAfterNonVrmCommit === 'function') {
                mgr.retireAfterNonVrmCommit();
                return true;
            }
            return false;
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
            _restorePausedVrmIdleRotation(mgr);
        },
        cleanupUI() {
            const mgr = getManager();
            if (mgr && typeof mgr.cleanupUI === 'function') {
                mgr.cleanupUI();
            } else {
                removeResidualVrmUi();
            }
        },
        setLocked(locked) {
            const mgr = getManager();
            if (!mgr) return;
            if (typeof mgr.setLocked === 'function') {
                mgr.setLocked(Boolean(locked));
            } else if (mgr.core && typeof mgr.core.setLocked === 'function') {
                mgr.core.setLocked(Boolean(locked));
            } else if (mgr.interaction && typeof mgr.interaction.setLocked === 'function') {
                mgr.interaction.setLocked(Boolean(locked));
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
    window.AvatarRuntimeHost.registerAdapter(createVRMAvatarAdapter());
}
// VRM 系统初始化完成
