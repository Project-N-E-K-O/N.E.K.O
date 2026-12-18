
document.addEventListener('DOMContentLoaded', async () => {
    console.log('[模型管理] DOMContentLoaded 开始初始化');

    let _modelManagerCsrfToken = '';
    async function getModelManagerMutationHeaders(forceRefresh) {
        try {
            const security = window.nekoLocalMutationSecurity;
            if (security && typeof security.getMutationHeaders === 'function') {
                if (forceRefresh && typeof security.refreshToken === 'function') {
                    await security.refreshToken();
                }
                const headers = await security.getMutationHeaders();
                if (headers && typeof headers === 'object') {
                    return headers;
                }
            }
        } catch (_) { /* fall back to page_config */ }
        if (forceRefresh) _modelManagerCsrfToken = '';
        if (_modelManagerCsrfToken) {
            return { 'X-CSRF-Token': _modelManagerCsrfToken };
        }
        try {
            const resp = await fetch('/api/config/page_config', { cache: 'no-store' });
            const cfg = resp && resp.ok ? await resp.json() : null;
            const token = cfg && cfg.autostart_csrf_token;
            if (typeof token === 'string' && token) {
                _modelManagerCsrfToken = token;
                return { 'X-CSRF-Token': token };
            }
        } catch (_) { /* guarded POST will surface rejection */ }
        return {};
    }

    async function modelManagerMutationFetch(url, options) {
        async function send(forceRefresh) {
            const csrfHeaders = await getModelManagerMutationHeaders(forceRefresh);
            return fetch(url, Object.assign({}, options, {
                headers: Object.assign({}, (options && options.headers) || {}, csrfHeaders),
            }));
        }
        const response = await send(false);
        if (response.status !== 403 || typeof response.clone !== 'function') return response;
        try {
            const payload = await response.clone().json();
            if (!payload || payload.error_code !== 'csrf_validation_failed') return response;
        } catch (_) {
            return response;
        }
        return send(true);
    }

    window.requestOptionalPNGTuber = async (url, options = {}) => {
        if (!options.method || options.method === 'GET') return RequestHelper.fetchJson(url, options);
        const response = await modelManagerMutationFetch(url, options);
        const data = await response.json();
        if (!response.ok || data.success === false) throw new Error(data.error || 'Optional model request failed');
        return data;
    };

    // ═══ 早期绑定"返回主页"按钮，确保即使初始化失败也能导航 ═══
    const _earlyBackBtn = document.getElementById('backToMainBtn');
    const _earlyBackHandler = () => {
        if (isModelManagerSettingsWaiting()) {
            setModelManagerStatusText(getModelManagerSettingsWaitingMessage());
            return;
        }
        if (window.opener && !window.opener.closed) {
            window.close();
        } else {
            window.location.href = '/';
        }
    };
    if (_earlyBackBtn) {
        _earlyBackBtn.addEventListener('click', _earlyBackHandler);
    }
    window.nekoBeforeWindowClose = () => {
        if (isModelManagerSettingsWaiting()) {
            setModelManagerStatusText(getModelManagerSettingsWaitingMessage());
            return false;
        }
        return true;
    };

  try {
    // 更新i18n翻译
    if (window.updatePageTexts && typeof window.updatePageTexts === 'function') {
        window.updatePageTexts();
    }
    // 延迟再次更新，确保i18next完全初始化
    setTimeout(() => {
        if (window.updatePageTexts && typeof window.updatePageTexts === 'function') {
            window.updatePageTexts();
        }
        // i18next更新后，重新保护按钮结构（延迟执行，确保函数已定义）
        setTimeout(() => {
            // 保护状态文本结构（如果被 i18n 覆盖）
            if (typeof ensureStatusDom === 'function') {
                ensureStatusDom();
            }
            if (typeof updateBackToMainButtonText === 'function') {
                updateBackToMainButtonText();
            }
            if (typeof updateUploadButtonText === 'function') {
                updateUploadButtonText();
            }
            if (typeof updateModelTypeButtonText === 'function') {
                updateModelTypeButtonText();
            }
            if (typeof updatePersistentExpressionButtonText === 'function') {
                updatePersistentExpressionButtonText();
            }
        }, 50);
    }, 500);

    // Electron白屏修复
    if (document.body) {
        void document.body.offsetHeight;
        const currentOpacity = document.body.style.opacity || '1';
        document.body.style.opacity = '0.99';
        requestAnimationFrame(() => {
            document.body.style.opacity = currentOpacity;
        });
    }

    const statusDiv = document.getElementById('status');
    const statusTextSpan = document.getElementById('status-text');

    const ensureStatusDom = () => {
        if (!statusDiv) return { dot: null, textSpan: null };
        let currentSpan = document.getElementById('status-text');
        let dot = statusDiv.querySelector('.nk-status-dot');
        if (!currentSpan || !dot) {
            const fallbackText = (currentSpan ? currentSpan.textContent : statusDiv.textContent) || '正在初始化...';
            statusDiv.replaceChildren();
            dot = document.createElement('span');
            dot.className = 'nk-status-dot nk-status-dot--ok';
            dot.setAttribute('aria-hidden', 'true');
            const icon = document.createElement('img');
            icon.src = '/static/icons/reminder_icon.png?v=1';
            icon.alt = '';
            icon.className = 'reminder-icon';
            currentSpan = document.createElement('span');
            currentSpan.id = 'status-text';
            currentSpan.textContent = fallbackText;
            statusDiv.append(dot, icon, currentSpan);
        }
        return { dot, textSpan: currentSpan };
    };

    let statusResetTimer = null;

    const setStatusDotTone = (tone) => {
        const { dot } = ensureStatusDom();
        let normalizedTone = 'ok';
        if (tone === 'error') {
            normalizedTone = 'error';
        } else if (tone === 'warn' || tone === 'warning') {
            normalizedTone = 'warning';
        } else if (tone === 'neutral') {
            normalizedTone = 'neutral';
        }
        if (statusDiv) {
            statusDiv.dataset.tone = normalizedTone;
        }
        if (!dot) return;
        dot.classList.remove('nk-status-dot--ok', 'nk-status-dot--warn', 'nk-status-dot--error', 'nk-status-dot--primary');
        if (normalizedTone === 'error') {
            dot.classList.add('nk-status-dot--error');
        } else if (normalizedTone === 'warning') {
            dot.classList.add('nk-status-dot--warn');
        } else if (normalizedTone === 'neutral') {
            // 保留基础 .nk-status-dot 中性色
        } else {
            dot.classList.add('nk-status-dot--ok');
        }
    };

    // 初始化状态文本（保留状态圆点结构，全程用 textContent 避免 HTML 注入，同时推进状态序列号作废旧定时回退）
    const updateStatusText = (text, tone) => {
        if (statusResetTimer) {
            clearTimeout(statusResetTimer);
            statusResetTimer = null;
        }
        window._nekoModelManagerStatusSeq = (window._nekoModelManagerStatusSeq || 0) + 1;
        const { textSpan } = ensureStatusDom();
        const safeText = String(text ?? '');
        if (textSpan) {
            textSpan.textContent = safeText;
            textSpan.title = safeText;
        }
        if (tone) {
            setStatusDotTone(tone);
        }
    };
    // 增强本页所有 .nk-slider 滑块，确保 --p / --p-inv 随交互与程序赋值实时同步
    if (window.NekoUI && typeof window.NekoUI.enhanceSlider === 'function') {
        document.querySelectorAll('input[type="range"].nk-slider').forEach((slider) => {
            window.NekoUI.enhanceSlider(slider);
        });
    }
    const modelTypeSeg = document.getElementById('model-type-seg');
    // 拆分为「未提交的语音检查序号」与「已提交的切换链序号」：
    // 点当前已激活页签仅取消尚未提交的旧语音检查，绝不中断已提交并正在拉取模型列表的切换。
    let pendingVoiceCheckSeq = 0;
    let committedModelSwitchSeq = 0;
    const syncModelTypeTabs = (type) => {
        if (!modelTypeSeg) return;
        const normalized = type === 'vrm' || type === 'mmd' ? 'live3d' : (type || 'live2d');
        modelTypeSeg.querySelectorAll('[data-model-type-tab]').forEach((tab) => {
            const active = tab.dataset.modelTypeTab === normalized;
            tab.classList.toggle('active', active);
            tab.setAttribute('aria-selected', active ? 'true' : 'false');
            tab.tabIndex = active ? 0 : -1;
        });
    };
    const restoreModelTypeTabSelection = () => {
        syncModelTypeTabs(currentModelType);
        if (modelTypeSeg && document.activeElement && modelTypeSeg.contains(document.activeElement)) {
            const activeTab = modelTypeSeg.querySelector('[data-model-type-tab].active');
            if (activeTab && activeTab !== document.activeElement && typeof activeTab.focus === 'function') {
                activeTab.focus({ preventScroll: true });
            }
        }
    };
    const setUploadStatusTone = (tone) => {
        if (!uploadStatus) return;
        uploadStatus.style.removeProperty('color');
        if (tone) {
            uploadStatus.dataset.tone = tone;
        } else {
            delete uploadStatus.dataset.tone;
        }
    };
    const modelTypeSelect = document.getElementById('model-type-select');
    const modelTypeSelectBtn = document.getElementById('model-type-select-btn');
    const modelTypeDropdown = document.getElementById('model-type-dropdown');
    const live2dModelSelectBtn = document.getElementById('live2d-model-select-btn');
    const live2dModelDropdown = document.getElementById('live2d-model-dropdown');
    const modelSelect = document.getElementById('model-select');
    const vrmModelSelect = document.getElementById('vrm-model-select');
    const vrmModelSelectBtn = document.getElementById('vrm-model-select-btn');
    const vrmModelSelectText = document.getElementById('vrm-model-select-text');
    const vrmModelDropdown = document.getElementById('vrm-model-dropdown');
    const vrmAnimationSelect = document.getElementById('vrm-animation-select');
    const vrmAnimationSelectBtn = document.getElementById('vrm-animation-select-btn');
    const vrmAnimationSelectText = document.getElementById('vrm-animation-select-text');
    const vrmAnimationDropdown = document.getElementById('vrm-animation-dropdown');
    const vrmExpressionSelect = document.getElementById('vrm-expression-select');
    const vrmExpressionSelectBtn = document.getElementById('vrm-expression-select-btn');
    const vrmExpressionSelectText = document.getElementById('vrm-expression-select-text');
    const vrmExpressionDropdown = document.getElementById('vrm-expression-dropdown');
    const live2dModelGroup = document.getElementById('live2d-model-group');
    const vrmModelGroup = document.getElementById('vrm-model-group');
    const vrmAnimationGroup = document.getElementById('vrm-animation-group');
    const vrmExpressionGroup = document.getElementById('vrm-expression-group');
    const triggerVrmExpressionBtn = document.getElementById('trigger-vrm-expression-btn');
    const live2dContainer = document.getElementById('live2d-container');
    const vrmContainer = document.getElementById('vrm-container');
    const pngtuberContainer = document.getElementById('pngtuber-container');
    const motionSelect = document.getElementById('motion-select');
    const expressionSelect = document.getElementById('expression-select');
    const playMotionBtn = document.getElementById('play-motion-btn');
    const playExpressionBtn = document.getElementById('play-expression-btn');
    const savePositionBtn = document.getElementById('save-position-btn');
    const emotionConfigBtn = document.getElementById('emotion-config-btn');

    const savePositionWrapper = document.getElementById('save-position-wrapper');
    if (savePositionBtn) {
        savePositionBtn.style.removeProperty('width');
        savePositionBtn.style.removeProperty('flex');
        savePositionBtn.style.removeProperty('max-width');
        savePositionBtn.style.removeProperty('min-width');
    }
    if (savePositionWrapper) {
        savePositionWrapper.style.removeProperty('width');
        savePositionWrapper.style.removeProperty('max-width');
    }
    const uploadBtn = document.getElementById('upload-btn');
    const modelUpload = document.getElementById('model-upload');
    const pngtuberModelUpload = document.getElementById('pngtuber-model-upload');
    const pngtuberPackageUpload = document.getElementById('pngtuber-package-upload');
    const pngtuberPreviewGroup = document.getElementById('pngtuber-preview-group');
    const pngtuberBasicPreviewSection = document.getElementById('pngtuber-basic-preview-section');
    const pngtuberTalkPreviewBtn = document.getElementById('pngtuber-talk-preview-btn');
    const pngtuberStatePreviewSection = document.getElementById('pngtuber-state-preview-section');
    const pngtuberStatePreviewList = document.getElementById('pngtuber-state-preview-list');
    const pngtuberStatePreviewSelect = document.getElementById('pngtuber-state-preview-select');
    const pngtuberStatePreviewSelectBtn = document.getElementById('pngtuber-state-preview-select-btn');
    const pngtuberStatePreviewDropdown = document.getElementById('pngtuber-state-preview-dropdown');
    let pngtuberTalkPreviewTimer = null;
    const vrmFileUpload = document.getElementById('vrm-file-upload');
    const motionFileUpload = document.getElementById('motion-file-upload');
    const expressionFileUpload = document.getElementById('expression-file-upload');
    const vrmAnimationFileUpload = document.getElementById('vrm-animation-file-upload');
    const mmdFileUpload = document.getElementById('mmd-file-upload');
    const mmdAnimationFileUpload = document.getElementById('mmd-animation-file-upload');
    const mmdModelSelect = document.getElementById('mmd-model-select');
    const mmdModelSelectBtn = document.getElementById('mmd-model-select-btn');
    const mmdModelSelectText = document.getElementById('mmd-model-select-text');
    const mmdModelDropdown = document.getElementById('mmd-model-dropdown');
    const mmdAnimationSelect = document.getElementById('mmd-animation-select');
    const mmdAnimationSelectBtn = document.getElementById('mmd-animation-select-btn');
    const mmdAnimationSelectText = document.getElementById('mmd-animation-select-text');
    const mmdAnimationDropdown = document.getElementById('mmd-animation-dropdown');
    const playMmdAnimationBtn = document.getElementById('play-mmd-animation-btn');
    const uploadMmdAnimationBtn = document.getElementById('upload-mmd-animation-btn');
    const deleteMmdAnimationBtn = document.getElementById('delete-mmd-animation-btn');
    const mmdAnimationActionsGroup = document.getElementById('mmd-animation-actions-group');
    const mmdModelGroup = document.getElementById('mmd-model-group');
    const mmdAnimationGroup = document.getElementById('mmd-animation-group');
    const mmdContainer = document.getElementById('mmd-container');
    // VRM/MMD 专属设置区域 DOM 引用
    const vrmSettingsSection = document.getElementById('vrm-settings-section');
    const mmdSettingsSection = document.getElementById('mmd-settings-section');
    async function restoreLive2DIdleAnimation() {
        try {
            const lanlanName = await getLanlanName();
            console.log('[Live2D Restore] lanlanName:', lanlanName);
            if (!lanlanName) return;

            // 捕获初始模型身份，用于后续竞态检查
            const initialModel = window.live2dManager?.getCurrentModel() || live2dModel;
            if (!initialModel) return;

            const data = await RequestHelper.fetchJson('/api/characters');
            // 模型可能已在 await 期间切换
            if (window.live2dManager?.getCurrentModel() !== initialModel) {
                console.log('[Live2D Restore] 模型已在 fetchJson 期间切换，跳过恢复');
                return;
            }
            console.log('[Live2D Restore] charData from API:', data['猫娘']?.[lanlanName]);
            const charData = data['猫娘']?.[lanlanName];

            // 优先从 _reserved 保留字段读取，兼容旧版本的直接平铺结构
            // 显式检查字段是否存在，以保留空字符串/null 语义（用户清空后的有效值）
            const hasOwn = (obj, key) => !!obj && Object.prototype.hasOwnProperty.call(obj, key);
            const reservedLive2D = charData?._reserved?.avatar?.live2d;
            const avatarLive2D = charData?.avatar?.live2d;
            let live2dIdleAnimation;
            let hasExplicitIdleAnimation = false;
            if (hasOwn(reservedLive2D, 'idle_animation')) {
                live2dIdleAnimation = reservedLive2D.idle_animation;
                hasExplicitIdleAnimation = true;
            } else if (hasOwn(avatarLive2D, 'idle_animation')) {
                live2dIdleAnimation = avatarLive2D.idle_animation;
                hasExplicitIdleAnimation = true;
            } else if (hasOwn(charData, 'live2d_idle_animation')) {
                live2dIdleAnimation = charData.live2d_idle_animation;  // 兼容旧版本平铺字段
                hasExplicitIdleAnimation = true;
            }

            console.log('[Live2D Restore] live2dIdleAnimation:', live2dIdleAnimation);

            const motionSelect = document.getElementById('motion-select');
            console.log('[Live2D Restore] motionSelect:', motionSelect);
            if (!motionSelect) return;

            const motionFiles = currentModelFiles?.motion_files || [];
            console.log('[Live2D Restore] motionFiles:', motionFiles);
            if (!live2dIdleAnimation) {
                if (hasExplicitIdleAnimation) {
                    console.log('[Live2D Restore] 待机动作已明确清空');
                    return;
                }
                if (motionFiles.length === 1) {
                    live2dIdleAnimation = motionFiles[0];
                    console.log('[Live2D Restore] 没有保存的待机动作，使用唯一 motion 作为默认待机动作:', live2dIdleAnimation);
                } else {
                    console.log('[Live2D Restore] 没有保存的待机动作');
                    return;
                }
            }

            console.log('[Live2D Restore] 检查动作是否在列表中:', motionFiles.includes(live2dIdleAnimation));
            if (!motionFiles.includes(live2dIdleAnimation)) {
                console.log('[Live2D] 保存的待机动作不在当前模型的动作列表中，跳过恢复:', live2dIdleAnimation);
                return;
            }

            motionSelect.value = live2dIdleAnimation;
            if (typeof updateMotionSelectButtonText === 'function') {
                updateMotionSelectButtonText();
            }
            if (typeof updateMotionDropdown === 'function') {
                updateMotionDropdown();
            }

            const motionIndex = motionFiles.indexOf(live2dIdleAnimation);
            console.log('[Live2D Restore] motionIndex:', motionIndex);
            if (motionIndex < 0) return;

            const currentLive2DModel = window.live2dManager?.getCurrentModel() || live2dModel;
            console.log('[Live2D Restore] currentLive2DModel:', currentLive2DModel);
            if (!currentLive2DModel) return;

            const internalModel = currentLive2DModel.internalModel;
            console.log('[Live2D Restore] internalModel:', internalModel);
            if (!internalModel?.motionManager) {
                console.log('[Live2D Restore] motionManager 不存在');
                return;
            }

            const motionManager = internalModel.motionManager;
            console.log('[Live2D Restore] motionManager:', motionManager);
            const groupName = 'PreviewAll';

            // 确保模型在 loadMotion 期间未被切换
            if (window.live2dManager?.getCurrentModel() !== initialModel) {
                console.log('[Live2D Restore] 模型已在 loadMotion 前切换，跳过恢复');
                return;
            }

            if (!motionManager.motionGroups) {
                motionManager.motionGroups = {};
            }
            if (!motionManager.motionGroups[groupName]) {
                motionManager.motionGroups[groupName] = [];
            }

            try {
                await motionManager.loadMotion(groupName, motionIndex);
            } catch (e) {
                console.warn('[Live2D] 加载待机动作失败:', e);
                return;
            }

            const motionInstance = motionManager.motionGroups?.[groupName]?.[motionIndex];
            console.log('[Live2D Restore] motionInstance:', motionInstance);
            console.log('[Live2D Restore] motionGroups[PreviewAll]:', motionManager.motionGroups?.[groupName]);
            if (motionInstance) {
                if (typeof motionInstance.setIsLoop === 'function') {
                    motionInstance.setIsLoop(true);
                } else if (motionInstance._loop !== undefined) {
                    motionInstance._loop = true;
                }
                console.log('[Live2D] 已将待机动作设置为循环播放:', live2dIdleAnimation);
            } else {
                console.log('[Live2D Restore] motionInstance 不存在，无法设置循环');
            }

            motionManager.stopAllMotions();
            const result = currentLive2DModel.motion(groupName, motionIndex, 3);
            console.log('[Live2D Restore] motion result:', result);
            isMotionPlaying = true;
            updateMotionPlayButtonIcon();
            console.log('[Live2D] 已恢复待机动作并循环播放:', live2dIdleAnimation);
        } catch (error) {
            console.error('[Live2D] 恢复待机动作失败:', error);
        }
    }


    // VRM 鼠标跟踪已移至 popup-ui 统一控制，不在外观管理页单独配置
    // MMD 光照
    const mmdAmbientIntensitySlider = document.getElementById('mmd-ambient-intensity-slider');
    const mmdAmbientColorPicker = document.getElementById('mmd-ambient-color-picker');
    const mmdDirectionalIntensitySlider = document.getElementById('mmd-directional-intensity-slider');
    const mmdDirectionalColorPicker = document.getElementById('mmd-directional-color-picker');
    // MMD 渲染
    const mmdTonemappingSelect = document.getElementById('mmd-tonemapping-select');
    const mmdExposureSlider = document.getElementById('mmd-exposure-slider');
    const mmdOutlineToggle = document.getElementById('mmd-outline-toggle');
    // MMD 待机动作（多选）
    const mmdIdleAnimationMultiselect = document.getElementById('mmd-idle-animation-multiselect');
    const mmdIdleAnimationGroup = document.getElementById('mmd-idle-animation-group');
    // 像素比例、物理模拟、拟真强度、头部跟踪 已移至 popup-ui 统一控制，不在外观管理页单独配置
    const uploadStatus = document.getElementById('upload-status');
    const backToMainBtn = document.getElementById('backToMainBtn');
    const deleteModelBtn = document.getElementById('delete-model-btn');
    const deleteModelModal = document.getElementById('delete-model-modal');
    const closeDeleteModal = document.getElementById('close-delete-modal');
    const cancelDeleteBtn = document.getElementById('cancel-delete-btn');
    const confirmDeleteBtn = document.getElementById('confirm-delete-btn');
    const userModelList = document.getElementById('user-model-list');
    const playVrmAnimationBtn = document.getElementById('play-vrm-animation-btn');
    let isVrmAnimationPlaying = false; // 跟踪VRM动作播放状态
    let vrmAnimationPlaybackRequestId = 0;
    let lastVrmAnimationSelection = '_no_motion_';
    let isVrmExpressionPlaying = false; // 跟踪VRM表情播放状态
    let isMmdAnimationPlaying = false; // 跟踪MMD手动预览动画播放状态
    let isMmdIdlePlaying = false; // 跟踪MMD待机动画播放状态（与手动预览分离）
    let isMmdAnimationUploading = false; // 防止VMD动画重复上传
    const _idleRotationTimers = { vrm: null, mmd: null };
    const _idleRotationLast = { vrm: null, mmd: null };
    const _idleLoopCleanup = { vrm: null, mmd: null };
    const _idleFadeState = { vrm: null, mmd: null };
    // MMD 待机动作切换期间临时禁用物理，防止头发/裙摆因瞬时姿态跳变而飞甩。
    // MMD 无 crossfade（loadAnimation 一步落位），骨架会单帧跳变 → MMDPhysics 积分为冲击。
    // VRM 侧走 crossfade + 跨 clip 同半球对齐，骨骼每帧位移极小，SpringBone 无冲击，不走这条路径。
    const _idleMmdPhysicsRestoreTimer = { mmd: null };
    const _idleMmdPhysicsSavedState = { mmd: null };
    // VRM 待机动作 crossfade 时长（秒）。mixer 对每根骨做加权 slerp，把单帧姿态跳变稀释成
    // 逐帧小幅位移，避开 LookAt 奇点 / 四元数跨半球长路径 / 物理飞甩。
    // previousAction 的延迟 stop 已下沉到 vrm-animation.js `_playAction` 的每次 fadeOut，
    // 跟 idle/手动切换路径解耦，不在此处维护 pending 槽。
    //
    // 0.35s 选型理由：aa2458e 之后的保护（LookAt proxy 永久 no-op / _alignClipToCurrentPose
    // 跨 clip 同半球对齐）都是根因修复，与 fadeDuration 无关，窗口可自由放宽。配合下方
    // 视觉 fade：fade-in 在 ~370ms 完成，若 crossfade 仍取 0.15s（300ms 结束），用户第一眼
    // 看到的是已定格的新 pose —— 正是主诉「硬直」的来源。拉到 0.35s 让 fade-in 完成后仍有
    // ~130ms 可见 slerp 尾巴，用户看到的第一帧是「正在微动」而不是「突然定格」，才真正
    // 消除硬直感。再长（>0.6s）无视觉 fade 配合会暴露两段无关 pose 中间态的「融化感」。
    const IDLE_VRM_FADE_SEC = 0.35;

    // 待机动作切换的视觉渐隐渐显（material opacity），仅 VRM 使用。
    // 骨骼 crossfade 只平滑骨旋转，无法掩盖两段不相关待机 clip 之间的「pose 跳变感」
    // （用户主诉的 VRM 硬直），所以 VRM 叠一层 fade-out → 切换 → fade-in 遮盖过渡。
    //
    // MMD 不走 visual fade：OutlineEffect 把描边作为独立 pass 渲染，主材质 opacity 归零时
    // 描边仍全不透明，会出现「只剩描边」的视觉 bug；强制 transparent=true 还会让 MMDToonMaterial
    // 从不透明走 alpha blend 排序、face/hair/body 多层 z-sort 错乱。原本 MMD fade 要遮盖的
    // T-pose 闪帧已在 mmd-init.js 移除 stopAnimation 调用后根治（loadAnimation 内部的
    // skeleton.pose() → mixer.update(0) 是同步块，RAF 无法插入）。
    const IDLE_VRM_VISUAL_FADE_OUT_MS = 150;
    const IDLE_VRM_VISUAL_FADE_IN_MS = 220;
    const IDLE_MMD_PHYSICS_RESTORE_MS = 250;

    function markMMDCanvasLoadingSession(canvas, loadingSessionId) {
        if (!canvas) return;
        canvas.dataset.mmdLoadingSessionId = String(loadingSessionId);
        canvas.style.display = 'block';
        canvas.style.visibility = 'hidden';
        canvas.style.pointerEvents = 'none';
    }

    function restoreMMDCanvasForLoadingSession(canvas, loadingSessionId) {
        if (!canvas) return false;
        if (canvas.dataset.mmdLoadingSessionId !== String(loadingSessionId)) {
            return false;
        }
        delete canvas.dataset.mmdLoadingSessionId;
        canvas.style.visibility = 'visible';
        canvas.style.pointerEvents = 'auto';
        return true;
    }

    function isMMDLoadingSessionActive(canvas, loadingSessionId) {
        return !!canvas && canvas.dataset.mmdLoadingSessionId === String(loadingSessionId);
    }

    function showStatusForMMDLoadingSession(canvas, loadingSessionId, message, timeout) {
        if (!isMMDLoadingSessionActive(canvas, loadingSessionId)) {
            return false;
        }
        showStatus(message, 0);
        const statusSeq = window._nekoModelManagerStatusSeq;
        if (timeout > 0) {
            statusResetTimer = setTimeout(() => {
                statusResetTimer = null;
                if (window._nekoModelManagerStatusSeq !== statusSeq) {
                    return;
                }
                if (!isMMDLoadingSessionActive(canvas, loadingSessionId)) {
                    return;
                }
                if (currentModelInfo) {
                    const modelMsg = t('live2d.currentModel', `当前模型: ${currentModelInfo.name}`, { model: currentModelInfo.name });
                    updateStatusText(modelMsg, 'ok');
                }
            }, timeout);
        }
        return true;
    }

    // 更新模型类型按钮文字的函数（使用统一管理器）
    function updateModelTypeButtonText() {
        if (modelTypeManager) {
            modelTypeManager.updateButtonText();
        }
    }

    // 更新Live2D模型选择器按钮文字的函数（使用统一管理器）
    function updateLive2DModelSelectButtonText() {
        console.log('[updateLive2DModelSelectButtonText] 被调用, live2dModelManager:', live2dModelManager);
        if (live2dModelManager) {
            live2dModelManager.updateButtonText();
            window.pngtuberOptionalSelector?.paintSelection();
        } else {
            console.warn('[updateLive2DModelSelectButtonText] live2dModelManager 未初始化');
        }
    }


    // 更新Live2D模型下拉菜单（使用统一管理器）
    function updateLive2DModelDropdown() {
        if (live2dModelManager) {
            window.pngtuberOptionalSelector?.syncOptions({ notifyChange: false });
            live2dModelManager.updateDropdown();
        }
    }

    // 初始化模型类型下拉菜单（使用统一管理器）
    // 注意：需要在 DOM 元素获取之后创建
    let modelTypeManager = null;
    let live2dModelManager = null;
    let motionManager = null;
    let expressionManager = null;
    let persistentExpressionManager = null;
    let vrmModelManager = null;
    let vrmAnimationManager = null;
    let vrmExpressionManager = null;
    let mmdAnimationManager = null;
    let pngtuberStatePreviewManager = null;

    // 防抖/合并刷新标志
    let isRefreshScheduled = false;

    // 延迟初始化管理器（确保 DOM 已加载）
    function initDropdownManagers() {
        if (!modelTypeManager) {
            modelTypeManager = new DropdownManager({
                buttonId: 'model-type-select-btn',
                selectId: 'model-type-select',
                dropdownId: 'model-type-dropdown',
                textSpanId: 'model-type-text',
                iconClass: 'model-type-icon',
                iconSrc: '/static/icons/model_type_icon.png?v=1',
                defaultText: window.i18next?.t('live2d.modelType') || '模型类型',
                defaultTextKey: 'live2d.modelType',
                iconAlt: window.i18next?.t('live2d.modelType') || '模型类型',
                iconAltKey: 'live2d.modelType',
                alwaysShowDefault: false
            });
            if (modelTypeSeg && !modelTypeSeg.dataset.mmBound) {
                modelTypeSeg.dataset.mmBound = 'true';
                const tabs = Array.from(modelTypeSeg.querySelectorAll('[data-model-type-tab]'));
                const activateTab = (tab) => {
                    const targetType = tab?.dataset?.modelTypeTab;
                    if (!targetType) return;
                    if (targetType === currentModelType) {
                        // 仅取消仍在等待语音检查的未提交切换，不影响当前已提交且正在加载列表的切换
                        pendingVoiceCheckSeq++;
                        if (modelTypeSelect) modelTypeSelect.value = currentModelType;
                        syncModelTypeTabs(currentModelType);
                        return;
                    }
                    // 不提前同步活动标签：仅在 switchModelDisplay 真正提交切换后才更新
                    if (modelTypeManager && typeof modelTypeManager.selectItem === 'function') {
                        modelTypeManager.selectItem(targetType);
                    } else if (modelTypeSelect) {
                        modelTypeSelect.value = targetType;
                        modelTypeSelect.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                };
                tabs.forEach((tab, idx) => {
                    tab.addEventListener('click', () => activateTab(tab));
                    tab.addEventListener('keydown', (e) => {
                        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
                        e.preventDefault();
                        const nextIdx = (idx + (e.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
                        tabs[nextIdx].focus();
                        activateTab(tabs[nextIdx]);
                    });
                });
            }
        }

        if (!live2dModelManager) {
            console.log('[Model Manager] 初始化 live2dModelManager');
            live2dModelManager = new DropdownManager({
                buttonId: 'live2d-model-select-btn',
                selectId: 'model-select',
                dropdownId: 'live2d-model-dropdown',
                textSpanId: 'live2d-model-select-text',
                // Let the responsive selector truncate at its actual width.
                maxVisualWidth: Infinity,
                iconClass: 'live2d-model-select-icon',
                iconSrc: '/static/icons/live2d_model_select_icon.png?v=1',
                defaultText: window.i18next?.t('live2d.selectModel') || '选择模型',
                defaultTextKey: 'live2d.selectModel',  // i18n key
                iconAlt: window.i18next?.t('live2d.selectModel') || '选择模型',
                iconAltKey: 'live2d.selectModel',
                alwaysShowDefault: false,  // 显示选中的模型名字，而不是默认文本
                onChange: () => {
                    updateLive2DModelSelectButtonText();
                }
            });
        }

        if (!motionManager) {
            motionManager = new DropdownManager({
                buttonId: 'motion-select-btn',
                selectId: 'motion-select',
                dropdownId: 'motion-dropdown',
                textSpanId: 'motion-select-text',
                iconClass: 'motion-select-icon',
                iconSrc: '/static/icons/motion_select_icon.png?v=1',
                defaultText: window.i18next?.t('live2d.selectMotion') || '选择动作',
                defaultTextKey: 'live2d.selectMotion',
                iconAlt: window.i18next?.t('live2d.selectMotion') || '选择动作',
                iconAltKey: 'live2d.selectMotion',
                onChange: () => {
                    updateMotionSelectButtonText();
                }
            });
        }

        if (!expressionManager) {
            expressionManager = new DropdownManager({
                buttonId: 'expression-select-btn',
                selectId: 'expression-select',
                dropdownId: 'expression-dropdown',
                textSpanId: 'expression-select-text',
                iconClass: 'expression-select-icon',
                iconSrc: '/static/icons/expression_chosen.png?v=1',
                defaultText: window.i18next?.t('live2d.selectExpression') || '选择表情',
                defaultTextKey: 'live2d.selectExpression',
                iconAlt: window.i18next?.t('live2d.selectExpression') || '选择表情',
                iconAltKey: 'live2d.selectExpression',
                onChange: () => {
                    updateExpressionSelectButtonText();
                }
            });
        }

        if (!persistentExpressionManager) {
            persistentExpressionManager = new DropdownManager({
                buttonId: 'persistent-expression-select-btn',
                selectId: 'persistent-expression-select',
                dropdownId: 'persistent-expression-dropdown',
                textSpanId: 'persistent-expression-text',
                iconClass: 'persistent-expression-icon',
                iconSrc: '/static/icons/persistent_expression_icon.png?v=1',
                defaultText: window.i18next?.t('live2d.selectPersistentExpression') || '常驻表情',
                defaultTextKey: 'live2d.selectPersistentExpression',
                iconAlt: window.i18next?.t('live2d.selectPersistentExpression') || '常驻表情',
                iconAltKey: 'live2d.selectPersistentExpression',
                alwaysShowDefault: true  // 始终显示默认文字，不显示选中的选项
                // 移除 disabled: true，让按钮可以正常使用
            });
        }

        if (!vrmModelManager) {
            vrmModelManager = new DropdownManager({
                buttonId: 'vrm-model-select-btn',
                selectId: 'vrm-model-select',
                dropdownId: 'vrm-model-dropdown',
                textSpanId: 'vrm-model-select-text',
                iconClass: 'vrm-model-select-icon',
                iconSrc: '/static/icons/live2d_model_select_icon.png?v=1',
                defaultText: window.i18next?.t('live2d.selectVRMModel') || '选择模型',
                defaultTextKey: 'live2d.selectVRMModel',
                iconAlt: window.i18next?.t('live2d.selectVRMModel') || '选择模型',
                iconAltKey: 'live2d.selectVRMModel',
                alwaysShowDefault: false,
                onChange: () => {
                    if (typeof updateVRMModelSelectButtonText === 'function') {
                        updateVRMModelSelectButtonText();
                    }
                }
            });
        }
        if (!vrmAnimationManager) {
            vrmAnimationManager = new DropdownManager({
                buttonId: 'vrm-animation-select-btn',
                selectId: 'vrm-animation-select',
                dropdownId: 'vrm-animation-dropdown',
                textSpanId: 'vrm-animation-select-text',
                iconClass: 'vrm-animation-select-icon',
                iconSrc: '/static/icons/motion_select_icon.png?v=1',
                defaultText: window.i18next?.t('live2d.vrmAnimation.selectAnimation') || '选择动作',
                defaultTextKey: 'live2d.vrmAnimation.selectAnimation',
                iconAlt: window.i18next?.t('live2d.vrmAnimation.selectAnimation') || '选择动作',
                iconAltKey: 'live2d.vrmAnimation.selectAnimation',
                onBeforeShow: async () => {
                    // 首次点击时加载动作列表
                    if (!animationsLoaded && currentModelType === 'live3d') {
                        animationsLoaded = true; // 防止重复加载
                        try {
                            await loadVRMAnimations(false);
                        } catch (error) {
                            console.error('加载VRM动作列表失败:', error);
                            animationsLoaded = false; // 加载失败时重置标记，允许重试
                        }
                    }
                },
                onChange: () => {
                    if (typeof updateVRMAnimationSelectButtonText === 'function') {
                        updateVRMAnimationSelectButtonText();
                    }
                }
            });
        }

        if (!vrmExpressionManager) {
            vrmExpressionManager = new DropdownManager({
                buttonId: 'vrm-expression-select-btn',
                selectId: 'vrm-expression-select',
                dropdownId: 'vrm-expression-dropdown',
                textSpanId: 'vrm-expression-select-text',
                iconClass: 'vrm-expression-select-icon',
                iconSrc: '/static/icons/expression_chosen.png?v=1',
                defaultText: window.i18next?.t('live2d.vrmExpression.selectExpression') || '选择表情',
                defaultTextKey: 'live2d.vrmExpression.selectExpression',
                iconAlt: window.i18next?.t('live2d.vrmExpression.selectExpression') || '选择表情',
                iconAltKey: 'live2d.vrmExpression.selectExpression',
                onChange: () => {
                    if (typeof updateVRMExpressionSelectButtonText === 'function') {
                        updateVRMExpressionSelectButtonText();
                    }
                }
            });
        }

        if (!mmdAnimationManager) {
            mmdAnimationManager = new DropdownManager({
                buttonId: 'mmd-animation-select-btn',
                selectId: 'mmd-animation-select',
                dropdownId: 'mmd-animation-dropdown',
                textSpanId: 'mmd-animation-select-text',
                iconClass: 'mmd-animation-select-icon',
                iconSrc: '/static/icons/motion_select_icon.png?v=1',
                defaultText: window.i18next?.t('live2d.mmdAnimation.selectAnimation') || '选择VMD动画',
                defaultTextKey: 'live2d.mmdAnimation.selectAnimation',
                iconAlt: window.i18next?.t('live2d.mmdAnimation.selectAnimation') || '选择VMD动画',
                iconAltKey: 'live2d.mmdAnimation.selectAnimation',
                onChange: () => {
                    if (typeof updateMMDAnimationSelectButtonText === 'function') {
                        updateMMDAnimationSelectButtonText();
                    }
                }
            });
        }

        if (!pngtuberStatePreviewManager) {
            pngtuberStatePreviewManager = new DropdownManager({
                buttonId: 'pngtuber-state-preview-select-btn',
                selectId: 'pngtuber-state-preview-select',
                dropdownId: 'pngtuber-state-preview-dropdown',
                textSpanId: 'pngtuber-state-preview-select-text',
                iconClass: 'pngtuber-state-preview-icon',
                iconSrc: '/static/icons/motion_select_icon.png?v=1',
                defaultText: window.i18next?.t('live2d.pngtuberStatePreview') || '状态预览',
                defaultTextKey: 'live2d.pngtuberStatePreview',
                iconAlt: window.i18next?.t('live2d.pngtuberStatePreview') || '状态预览',
                iconAltKey: 'live2d.pngtuberStatePreview',
                maxVisualWidth: 12,
                alwaysShowDefault: true,
                shouldSkipOption: (option) => !option.value,
            });
        }
    }

    // 在 DOMContentLoaded 时初始化
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initDropdownManagers);
    } else {
        initDropdownManagers();
    }

    // 暴露模型更新函数到全局作用域，供其他模块调用
    Object.assign(window, {
        updateLive2DModelDropdown() {
            if (live2dModelManager) {
                live2dModelManager.updateDropdown();
            }
        },
        updateLive2DModelSelectButtonText() {
            if (live2dModelManager) {
                live2dModelManager.updateButtonText();
            }
        },
    });

    // 刷新模型下拉菜单和按钮文字（合并每帧多次调用）
    function scheduleRefresh() {
        if (isRefreshScheduled) {
            return;
        }
        isRefreshScheduled = true;
        requestAnimationFrame(() => {
            try {
                if (live2dModelManager) {
                    live2dModelManager.updateDropdown();
                    live2dModelManager.updateButtonText();
                }
            } catch (e) {
                console.warn('[model_manager] 刷新模型列表失败:', e);
            } finally {
                isRefreshScheduled = false;
            }
        });
    }

    // 监听模型扫描完成事件，刷新模型列表（具有容错能力）
    window.addEventListener('modelsScanned', function(event) {
        console.log('[model_manager] 收到模型扫描完成事件，刷新模型列表');
        scheduleRefresh();
    });


    // 更新动作选择器按钮文字的函数（使用统一管理器）
    function updateMotionSelectButtonText() {
        if (motionManager) {
            motionManager.updateButtonText();
        }
    }

    // 更新动作下拉菜单（使用统一管理器）
    function updateMotionDropdown() {
        if (motionManager) {
            motionManager.updateDropdown();
        }
    }


    // 更新表情选择器按钮文字的函数（使用统一管理器）
    function updateExpressionSelectButtonText() {
        if (expressionManager) {
            expressionManager.updateButtonText();
        }
    }

    // 更新表情下拉菜单（使用统一管理器）
    function updateExpressionDropdown() {
        if (expressionManager) {
            expressionManager.updateDropdown();
        }
    }

    // 更新动作播放按钮图标（始终显示播放图标，不再切换）
    function setButtonAccessibilityLabel(button, iconSelector, key, fallback) {
        if (!button) return;

        const label = t(key, fallback);
        button.title = label;
        button.setAttribute('aria-label', label);
        button.removeAttribute('data-i18n-title');
        button.removeAttribute('data-i18n-aria');

        if (iconSelector) {
            const icon = button.querySelector(iconSelector);
            if (icon) {
                icon.alt = label;
                icon.removeAttribute('data-i18n-alt');
            }
        }
    }

    function updateMotionPlayButtonIcon() {
        if (!playMotionBtn) return;
        const icon = playMotionBtn.querySelector('.motion-play-icon');
        if (icon) {
            // 始终显示播放图标，强制设置为播放图标，绝不使用暂停图标
            icon.src = '/static/icons/motion_play_icon.png?v=3';
            // 确保图标路径正确，如果检测到暂停图标路径，立即修正
            if (icon.src.includes('pause')) {
                icon.src = '/static/icons/motion_play_icon.png?v=3';
            }
        }
        setButtonAccessibilityLabel(playMotionBtn, '.motion-play-icon', 'common.play', '播放');
    }

    function updateExpressionPlayButtonLabel() {
        setButtonAccessibilityLabel(playExpressionBtn, '.expression-play-icon', 'common.play', '播放');
    }

    function updateMmdOutlineStatusText() {
        const statusEl = document.getElementById('mmd-outline-status');
        if (!statusEl) return;

        const isEnabled = !!(mmdOutlineToggle && mmdOutlineToggle.checked);
        statusEl.textContent = isEnabled ? t('common.on', 'ON') : t('common.off', 'OFF');
    }

    function updatePNGTuberTalkPreviewButtonText() {
        if (!pngtuberTalkPreviewBtn) return;
        const label = t('live2d.pngtuberTalkPreview', '测试说话');
        pngtuberTalkPreviewBtn.setAttribute('data-i18n-title', 'live2d.pngtuberTalkPreview');
        pngtuberTalkPreviewBtn.setAttribute('data-i18n-aria', 'live2d.pngtuberTalkPreview');
        pngtuberTalkPreviewBtn.title = label;
        pngtuberTalkPreviewBtn.setAttribute('aria-label', label);
        const textSpan = pngtuberTalkPreviewBtn.querySelector('[data-i18n="live2d.pngtuberTalkPreview"]')
            || pngtuberTalkPreviewBtn.querySelector('span');
        if (textSpan) {
            textSpan.setAttribute('data-i18n', 'live2d.pngtuberTalkPreview');
            textSpan.textContent = label;
            textSpan.setAttribute('data-text', label);
        }
    }

    function refreshLocalizedInteractiveTexts() {
        updateMotionPlayButtonIcon();
        updateExpressionPlayButtonLabel();
        updateVRMAnimationPlayButtonIcon();
        updateVRMExpressionPlayButtonIcon();
        updateMMDAnimationPlayButtonIcon();
        updateMMDModelSelectButtonText();
        updatePNGTuberTalkPreviewButtonText();
        updateMmdOutlineStatusText();
    }

    // 动作播放状态
    let isMotionPlaying = false;

    // 确保播放按钮初始状态正确（始终显示播放图标）
    if (playMotionBtn) {
        updateMotionPlayButtonIcon();
    }
    if (playExpressionBtn) {
        updateExpressionPlayButtonLabel();
    }


    // 更新常驻表情按钮文字的函数（使用统一管理器）
    function updatePersistentExpressionButtonText() {
        if (persistentExpressionManager) {
            persistentExpressionManager.updateButtonText();
        }
    }

    // 更新返回按钮文字的函数（支持i18n）- 使用CSS文字
    function updateBackToMainButtonText() {
        // 确保按钮结构存在
        let textSpan = document.getElementById('back-text');
        let backImg = backToMainBtn.querySelector('.back-icon');
        let pawImg = backToMainBtn.querySelector('.paw-icon');

        // 如果结构被破坏了，重新创建
        if (!textSpan || !backImg || !pawImg) {
            backToMainBtn.innerHTML = '<img src="/static/icons/back_to_main_button.png?v=1" alt="" class="back-icon" draggable="false"><span class="round-stroke-text" id="back-text" data-text="返回主页">返回主页</span><img src="/static/icons/paw_ui.png?v=1" alt="" class="paw-icon" draggable="false">';
            textSpan = document.getElementById('back-text');
        }

        const isPopupWindow = isModelManagerPopupWindow();
        if (textSpan) {
            let text;
            if (isPopupWindow) {
                text = t('common.close', '✖ 关闭');
            } else {
                text = t('live2d.backToMain', '返回主页');
            }
            textSpan.textContent = text;
            textSpan.setAttribute('data-text', text);
        }
    }

    // 检测页面来源，设置返回按钮文本
    updateBackToMainButtonText();

    // 监听语言变化事件，更新按钮文字
    window.addEventListener('localechange', () => {
        updateBackToMainButtonText();
    });

    // 更新上传按钮文字的函数（支持i18n）- 使用CSS文字实现圆角描边
    function updateUploadButtonText() {
        // 确保按钮结构存在
        let textSpan = document.getElementById('upload-text');
        let importImg = uploadBtn.querySelector('.import-icon');

        // 如果结构被破坏了，重新创建
        if (!textSpan || !importImg) {
            uploadBtn.innerHTML = '<img src="/static/icons/import_model_button_icon.png?v=1" alt="" class="import-icon"><span class="round-stroke-text" id="upload-text" data-text="导入模型">导入模型</span>';
            textSpan = document.getElementById('upload-text');
        }

        // 根据模型类型更新文字 - 统一显示"导入模型"
        if (textSpan) {
            // 直接使用中文，不依赖翻译（避免翻译未初始化时显示键名）
            // 如果翻译已初始化，尝试获取翻译，否则直接使用中文
            let text = '导入模型';
            if (window.t && typeof window.t === 'function') {
                try {
                    const translated = window.t('live2d.importModel');
                    // 如果翻译返回的不是键名本身，且不是空，则使用翻译结果
                    if (translated && translated !== 'live2d.importModel' && translated !== 'importModel') {
                        text = translated.replace(/[:：]$/, ''); // 去掉冒号
                    }
                } catch (e) {
                    // 翻译失败，使用默认值
                    console.warn('翻译失败，使用默认值:', e);
                }
            }
            textSpan.textContent = text;
            textSpan.setAttribute('data-text', text);
        }
    }

    // 初始化时调用（延迟到i18next初始化后）
    // 等待更长时间确保i18next完全初始化
    setTimeout(() => {
        updateUploadButtonText();
        updateModelTypeButtonText();
        updatePersistentExpressionButtonText();
        refreshLocalizedInteractiveTexts();
    }, 800);

    // 如果i18next已经初始化，立即调用一次
    if (window.t && typeof window.t === 'function' && window.i18n && window.i18n.isInitialized) {
        updateUploadButtonText();
        updateModelTypeButtonText();
        updatePersistentExpressionButtonText();
        refreshLocalizedInteractiveTexts();
    }

    // 监听语言变化事件
    window.addEventListener('localechange', () => {
        updateUploadButtonText();
        DropdownManager.updateAllButtonText();
        refreshLocalizedInteractiveTexts();
        scheduleVrmMotionLocaleRefresh();
    });

    // 监听i18next的languageChanged事件（更可靠）
    if (window.i18n && window.i18n.on) {
        window.i18n.on('languageChanged', () => {
            updateUploadButtonText();
            DropdownManager.updateAllButtonText();
            refreshLocalizedInteractiveTexts();
            scheduleVrmMotionLocaleRefresh();
        });
    }

    // 翻译辅助函数：简化翻译调用并处理错误
    function t(key, fallback, params = {}) {
        try {
            if (window.t && typeof window.t === 'function') {
                const translated = window.t(key, params);
                // i18next 在缺失 key 时通常会直接返回 key 本身，这里统一回退到 fallback
                if (translated && translated !== key) {
                    return translated;
                }
            }
        } catch (e) {
            console.error(`[i18n] Translation failed for key "${key}":`, e);
        }
        return fallback;
    }

    let currentModelInfo = null;
    let availableModels = [];
    const LAST_LIVE2D_MODEL_SELECTION_KEY = 'lastLive2DModelSelection';
    let lastLive2DModelSelection = null;
    let currentModelFiles = { motion_files: [], expression_files: [] };
    let live2dModel = null;
    let currentEmotionMapping = null; // { motions: {...}, expressions: {...} }
    let currentModelType = 'live2d'; // 'live2d' or 'live3d'
    let currentLive3dSubType = ''; // 'vrm' or 'mmd' — 当 currentModelType === 'live3d' 时有效
    let vrmManager = null;
    let vrmAnimations = []; // VRM 动作列表
    let vrmMotionCatalogPlayer = null; // 动作清单播放器（含压缩动作完整性校验）
    let vrmMotionCatalogLoadPromise = null;
    let persistedVrmAnimationValue = null; // 后端可持久化的传统 VRMA 路径
    let vrmMotionLocaleRefreshTimer = null;
    let animationsLoaded = false; // 标记VRM动作列表是否已加载
    let mmdModels = []; // MMD 模型列表
    let mmdAnimations = []; // MMD 动画列表
    let _mmdSettingsLoadPromise = null; // 追踪进行中的 MMD 设置加载 Promise

    let modelManagerToastTimer = null;
    let modelManagerToastCleanupTimer = null;

    const showModelManagerToast = (message, duration = 2600, variant = 'info') => {
        const text = String(message || '').trim();
        let toast = document.getElementById('model-manager-toast');
        if (!toast) {
            toast = document.createElement('div');
            toast.id = 'model-manager-toast';
            toast.setAttribute('role', 'status');
            toast.setAttribute('aria-live', 'polite');
            const icon = document.createElement('span');
            icon.className = 'model-manager-toast-icon';
            const content = document.createElement('span');
            content.className = 'model-manager-toast-text';
            toast.appendChild(icon);
            toast.appendChild(content);
            document.body.appendChild(toast);
        }

        if (modelManagerToastTimer) {
            clearTimeout(modelManagerToastTimer);
            modelManagerToastTimer = null;
        }
        if (modelManagerToastCleanupTimer) {
            clearTimeout(modelManagerToastCleanupTimer);
            modelManagerToastCleanupTimer = null;
        }

        if (!text) {
            toast.classList.remove('is-visible');
            toast.classList.add('is-hiding');
            modelManagerToastCleanupTimer = setTimeout(() => {
                toast.style.display = 'none';
                modelManagerToastCleanupTimer = null;
            }, 240);
            return;
        }

        toast.className = `model-manager-toast model-manager-toast-${variant || 'info'}`;
        const content = toast.querySelector('.model-manager-toast-text');
        if (content) content.textContent = text;
        toast.style.display = 'flex';
        toast.classList.remove('is-hiding');
        void toast.offsetWidth;
        toast.classList.add('is-visible');

        if (duration > 0) {
            modelManagerToastTimer = setTimeout(() => {
                toast.classList.remove('is-visible');
                toast.classList.add('is-hiding');
                modelManagerToastCleanupTimer = setTimeout(() => {
                    toast.style.display = 'none';
                    modelManagerToastCleanupTimer = null;
                }, 240);
            }, duration);
        }
    };

    const showStatus = (msg, duration = 0, tone = 'ok') => {
        // 更新状态文本与圆点语义色（保持图标结构）；仅当本条提示仍是当前提示时才在到期后回退
        updateStatusText(msg, tone);
        const statusSeq = window._nekoModelManagerStatusSeq;
        if (duration > 0) {
            statusResetTimer = setTimeout(() => {
                statusResetTimer = null;
                if (window._nekoModelManagerStatusSeq !== statusSeq) {
                    return;
                }
                if (currentModelInfo) {
                    const modelMsg = t('live2d.currentModel', `当前模型: ${currentModelInfo.name}`, { model: currentModelInfo.name });
                    updateStatusText(modelMsg, 'ok');
                }
            }, duration);
        }
    };

    const showSettingsWaitingNotice = () => {
        const message = getModelManagerSettingsWaitingMessage();
        showStatus(message, 0, 'warning');
        showModelManagerToast(message, 0, 'loading');
    };

    const restoreStatusAfterSettingsWaiting = () => {
        if (currentModelInfo && currentModelInfo.name) {
            showStatus(
                t('live2d.currentModel', `当前模型: ${currentModelInfo.name}`, { model: currentModelInfo.name }),
                0
            );
        }
    };

    const blockSettingsWaitingSidebarInteraction = (event) => {
        if (!isModelManagerSettingsWaiting()) return;
        const target = event.target;
        if (!(target instanceof Element) || !target.closest('#sidebar')) return;

        event.preventDefault();
        event.stopPropagation();
        if (typeof event.stopImmediatePropagation === 'function') {
            event.stopImmediatePropagation();
        }
        showSettingsWaitingNotice();
    };

    const sidebar = document.getElementById('sidebar');
    if (sidebar) {
        ['click', 'pointerdown', 'mousedown', 'keydown', 'input', 'change'].forEach(eventName => {
            sidebar.addEventListener(eventName, blockSettingsWaitingSidebarInteraction, true);
        });
    }

    const setModelManagerSettingsWaitingControls = (waiting, message) => {
        const waitingMessage = message || getModelManagerSettingsWaitingMessage();
        document.body?.classList.toggle('model-manager-settings-waiting', waiting);

        document.querySelectorAll(
            '#sidebar button, #sidebar select, #sidebar input, #sidebar textarea, #sidebar a[href], #sidebar [role="button"]'
        ).forEach(control => {
            if (!(control instanceof HTMLElement)) return;
            const supportsDisabled = control instanceof HTMLButtonElement
                || control instanceof HTMLSelectElement
                || control instanceof HTMLInputElement
                || control instanceof HTMLTextAreaElement;
            if (waiting) {
                if (supportsDisabled && !control.disabled) {
                    control.dataset.modelManagerSettingsWaitingDisabled = '1';
                    control.disabled = true;
                }
                if (control.dataset.modelManagerSettingsWaitingTabindex === undefined) {
                    control.dataset.modelManagerSettingsWaitingTabindex = control.hasAttribute('tabindex')
                        ? control.getAttribute('tabindex')
                        : '';
                }
                if (control.dataset.modelManagerSettingsWaitingAriaDisabled === undefined) {
                    control.dataset.modelManagerSettingsWaitingAriaDisabled = control.getAttribute('aria-disabled') || '';
                }
                control.setAttribute('tabindex', '-1');
                control.setAttribute('aria-disabled', 'true');
                control.setAttribute('aria-busy', 'true');
            } else {
                control.removeAttribute('aria-busy');
                if (control.dataset.modelManagerSettingsWaitingDisabled === '1') {
                    control.disabled = false;
                    delete control.dataset.modelManagerSettingsWaitingDisabled;
                }
                if (control.dataset.modelManagerSettingsWaitingTabindex !== undefined) {
                    const previousTabIndex = control.dataset.modelManagerSettingsWaitingTabindex;
                    if (previousTabIndex === '') {
                        control.removeAttribute('tabindex');
                    } else {
                        control.setAttribute('tabindex', previousTabIndex);
                    }
                    delete control.dataset.modelManagerSettingsWaitingTabindex;
                }
                if (control.dataset.modelManagerSettingsWaitingAriaDisabled !== undefined) {
                    const previousAriaDisabled = control.dataset.modelManagerSettingsWaitingAriaDisabled;
                    if (previousAriaDisabled === '') {
                        control.removeAttribute('aria-disabled');
                    } else {
                        control.setAttribute('aria-disabled', previousAriaDisabled);
                    }
                    delete control.dataset.modelManagerSettingsWaitingAriaDisabled;
                }
            }
        });

        if (waiting) {
            if (typeof DropdownManager !== 'undefined' && typeof DropdownManager.hideAll === 'function') {
                DropdownManager.hideAll();
            }
            document.querySelectorAll('#sidebar [id$="-dropdown"]').forEach(dropdown => {
                if (dropdown instanceof HTMLElement) {
                    dropdown.style.display = 'none';
                    const wrapper = dropdown.parentElement;
                    wrapper?.classList.remove('is-open');
                    const trigger = wrapper?.querySelector('.mm-select-trigger');
                    trigger?.setAttribute('aria-expanded', 'false');
                }
            });
            showStatus(waitingMessage, 0, 'warning');
            showModelManagerToast(waitingMessage, 0, 'loading');
        } else {
            restoreStatusAfterSettingsWaiting();
            showModelManagerToast('', 0);
        }
    };

    window.addEventListener(MODEL_MANAGER_SETTINGS_WAITING_EVENT, event => {
        const detail = event.detail || {};
        setModelManagerSettingsWaitingControls(detail.waiting === true, detail.message);
    });
    if (isModelManagerSettingsWaiting()) {
        setModelManagerSettingsWaitingControls(true, getModelManagerSettingsWaitingMessage());
    }

    try {
        if (!window.live2dManager) {
            throw new Error('Live2DManager 未初始化');
        }
        await window.live2dManager.ensurePIXIReady('live2d-canvas', 'live2d-container');
        showStatus(t('live2d.pixiInitialized', 'PIXI 初始化完成'));
    } catch (pixiError) {
        console.error('[模型管理] PIXI 初始化失败:', pixiError);
        const errMsg = (pixiError && typeof pixiError.message === 'string') ? pixiError.message : String(pixiError ?? 'Unknown error');
        showStatus(t('live2d.pixiInitFailed', `PIXI 初始化失败: ${errMsg}`, { error: errMsg }), 0, 'error');
    }

    function normalizeLive2DSelectionPath(value) {
        let normalized = String(value || '').trim().replace(/\\/g, '/').split(/[?#]/, 1)[0];
        try {
            normalized = decodeURIComponent(normalized);
        } catch (_) {
            // 保留无法解码的原始路径
        }
        return normalized;
    }

    function live2DStoredPath(value) {
        // Keep the quoted Workshop URL. Selection matching may decode a copy,
        // but the file-list request must still decode that quoted path only once.
        return String(value || '').trim().replace(/\\/g, '/').split(/[?#]/, 1)[0];
    }

    function normalizeLive2DSelectionSource(value, path = '') {
        const source = String(value || '').trim().toLowerCase();
        if (source === 'static' || source === 'builtin') return 'builtin';
        if (source === 'documents' || source === 'user_mods' || source === 'local' || source === 'local_imported') {
            return 'local_imported';
        }
        if (source === 'workshop' || source === 'steam_workshop') return 'steam_workshop';
        if (source === 'manual_external') return source;

        const normalizedPath = normalizeLive2DSelectionPath(path);
        if (normalizedPath.startsWith('/workshop/')) return 'steam_workshop';
        if (normalizedPath.startsWith('/static/')) return 'builtin';
        if (normalizedPath.startsWith('/user_live2d/') || normalizedPath.startsWith('/user_live2d_local/')) {
            return 'local_imported';
        }
        if (/^https?:\/\//i.test(normalizedPath)) return 'manual_external';
        return '';
    }

    function getLive2DModelSelection(model) {
        if (!model) return null;
        const path = normalizeLive2DSelectionPath(model.path || model.url || '');
        return {
            item_id: String(model.item_id || '').trim(),
            path,
            source: normalizeLive2DSelectionSource(model.source, path),
            name: String(model.name || '').trim(),
        };
    }

    function getLive2DOptionSelection(option) {
        if (!option || option.dataset.modelType !== 'live2d') return null;
        const path = normalizeLive2DSelectionPath(option.dataset.modelPath || '');
        return {
            item_id: String(option.dataset.itemId || '').trim(),
            path,
            source: normalizeLive2DSelectionSource(option.dataset.modelSource, path),
            name: String(option.dataset.modelName || option.value || '').trim(),
        };
    }

    // 按 item_id → 路径 → 来源+名称 → 唯一名称恢复，避免同名模型误选。
    function findLive2DSelectionMatch(candidates, selection, getSelection) {
        if (!selection) return null;
        const target = {
            item_id: String(selection.item_id || '').trim(),
            path: normalizeLive2DSelectionPath(selection.path || ''),
            source: normalizeLive2DSelectionSource(selection.source, selection.path),
            name: String(selection.name || '').trim(),
        };
        const entries = Array.from(candidates || [])
            .map(candidate => ({ candidate, binding: getSelection(candidate) }))
            .filter(entry => entry.binding);
        const uniqueMatch = predicate => {
            const matches = entries.filter(entry => predicate(entry.binding));
            return matches.length === 1 ? matches[0].candidate : null;
        };

        if (target.item_id) {
            const itemMatches = entries.filter(entry => entry.binding.item_id === target.item_id);
            if (itemMatches.length === 1) return itemMatches[0].candidate;
            if (itemMatches.length > 1 && target.path) {
                const pathMatch = itemMatches.find(entry => entry.binding.path === target.path);
                if (pathMatch) return pathMatch.candidate;
            }
        }
        if (target.path) {
            const pathMatch = uniqueMatch(binding => binding.path === target.path);
            if (pathMatch) return pathMatch;
        }
        if (target.source && target.name) {
            const sourceMatch = uniqueMatch(binding => binding.source === target.source && binding.name === target.name);
            if (sourceMatch) return sourceMatch;
        }
        if (target.name) {
            return uniqueMatch(binding => binding.name === target.name);
        }
        return null;
    }

    function readRememberedLive2DSelection() {
        if (lastLive2DModelSelection) return lastLive2DModelSelection;
        try {
            lastLive2DModelSelection = JSON.parse(localStorage.getItem(LAST_LIVE2D_MODEL_SELECTION_KEY) || 'null');
        } catch (_) {
            lastLive2DModelSelection = null;
        }
        return lastLive2DModelSelection;
    }

    function rememberLive2DSelection(selection, characterName = '', options = {}) {
        if (!selection) return;
        const normalized = {
            item_id: String(selection.item_id || '').trim(),
            path: live2DStoredPath(selection.path || ''),
            source: normalizeLive2DSelectionSource(selection.source, selection.path),
            name: String(selection.name || '').trim(),
            character_name: String(characterName || selection.character_name || '').trim(),
        };
        if (!normalized.item_id && !normalized.path && !normalized.name) return;

        const previous = readRememberedLive2DSelection();
        if (previous && normalized.path
            && normalizeLive2DSelectionPath(previous.path) === normalizeLive2DSelectionPath(normalized.path)) {
            // An exact Workshop entry is restored with an empty item_id. Do not
            // refill the catalog row's item ID, or a later mode switch reloads the item default.
            if (!options.keepEmptyItemId) {
                normalized.item_id = normalized.item_id || String(previous.item_id || '').trim();
            }
            normalized.source = normalized.source || normalizeLive2DSelectionSource(previous.source, previous.path);
            normalized.name = normalized.name || String(previous.name || '').trim();
            normalized.character_name = normalized.character_name || String(previous.character_name || '').trim();
        }
        lastLive2DModelSelection = normalized;
        try {
            localStorage.setItem(LAST_LIVE2D_MODEL_SELECTION_KEY, JSON.stringify(normalized));
        } catch (_) {
            // localStorage 不可用时仍保留本次页面会话内的选择
        }
    }

    function findLive2DOptionBySelection(selection) {
        return findLive2DSelectionMatch(modelSelect?.options, selection, getLive2DOptionSelection);
    }

    function findLive2DModelBySelection(selection) {
        return findLive2DSelectionMatch(availableModels, selection, getLive2DModelSelection);
    }

    function isWorkshopLive2DPath(path) {
        const stored = live2DStoredPath(path);
        return stored.startsWith('/workshop/')
            || normalizeLive2DSelectionPath(stored).startsWith('/workshop/');
    }

    function isExactLive2DEntrySelection(selection) {
        // Only a saved Workshop entry is identified by path alone. Local and
        // builtin relative saves still need the unique-name fallback.
        return Boolean(
            selection
            && String(selection.path || '').trim()
            && !String(selection.item_id || '').trim()
            && isWorkshopLive2DPath(selection.path)
        );
    }

    function live2DSelectionForMatch(selection, storedPath = '') {
        if (!selection) return selection;
        return {
            ...selection,
            path: live2DStoredPath(storedPath || selection.path || ''),
        };
    }

    function findExactLive2DPathMatch(candidates, selection, getSelection) {
        if (!selection) return null;
        const path = normalizeLive2DSelectionPath(selection.path || '');
        if (!path) return null;
        const matches = Array.from(candidates || []).filter(candidate => {
            const binding = getSelection(candidate);
            return binding && binding.path === path;
        });
        return matches.length === 1 ? matches[0] : null;
    }

    function findLive2DOptionForSelection(selection) {
        // A saved Workshop entry with an empty item_id is identified by path.
        // Folder-name fallback can otherwise select another item's Nested/runtime model.
        if (isExactLive2DEntrySelection(selection)) {
            return findExactLive2DPathMatch(modelSelect?.options, selection, getLive2DOptionSelection);
        }
        return findLive2DOptionBySelection(selection);
    }

    function findLive2DModelForSelection(selection) {
        if (isExactLive2DEntrySelection(selection)) {
            return findExactLive2DPathMatch(availableModels, selection, getLive2DModelSelection);
        }
        return findLive2DModelBySelection(selection);
    }

    function selectLive2DOption(option) {
        if (!option || !modelSelect) return false;
        const index = Array.from(modelSelect.options).indexOf(option);
        if (index < 0) return false;
        modelSelect.selectedIndex = index;
        return true;
    }

    function rememberSelectedLive2DModel(option, characterName = '') {
        const optionSelection = getLive2DOptionSelection(option);
        const model = findLive2DModelBySelection(live2DSelectionForMatch(optionSelection, option?.dataset?.modelPath));
        const selection = getLive2DModelSelection(model) || optionSelection;
        if (model && model.path) selection.path = live2DStoredPath(model.path);
        rememberLive2DSelection(selection, characterName);
    }

    function rememberDormantLive2DModelFromCharacterConfig(catgirlConfig, characterName) {
        const configuredLive2D = catgirlConfig?._reserved?.avatar?.live2d ?? catgirlConfig?.live2d;
        const storedPath = live2DStoredPath(
            configuredLive2D && typeof configuredLive2D === 'object'
                ? configuredLive2D.model_path
                : configuredLive2D
        );
        const configuredPath = normalizeLive2DSelectionPath(storedPath);
        if (!configuredPath) return;

        // asset_source / asset_source_id 属于当前激活模型，保存 PNGTuber 后已不再代表休眠的 Live2D。
        const matchedModel = findLive2DModelBySelection({ path: storedPath });
        if (matchedModel) {
            const selection = getLive2DModelSelection(matchedModel);
            if (matchedModel.path) selection.path = live2DStoredPath(matchedModel.path);
            rememberLive2DSelection(selection, characterName);
            return;
        }
        const filename = configuredPath.split('/').pop() || '';
        rememberLive2DSelection({
            path: storedPath,
            name: filename.replace(/\.model3\.json$/i, ''),
        }, characterName);
    }

    function legacyModelUploadError(result) {
        // Old upload handlers consume error, while workshop guards return a stable
        // error_code. Translate only those codes; keep ordinary server errors intact.
        const code = result?.error_code;
        if (code === 'model_workshop_install_conflict') return t('modelWorkshop.conflict', 'Model installation conflict');
        if (['model_workshop_busy', 'model_workshop_state_busy', 'model_workshop_closed'].includes(code)) {
            return t('modelWorkshop.busy', 'Model service unavailable');
        }
        if (typeof code === 'string' && code.startsWith('model_workshop_')) {
            return t('modelWorkshop.stateUnavailable', 'Model installation state unavailable');
        }
        return result?.error || t('modelWorkshop.importFailed', 'Model import failed');
    }

    function ensureLive2DOptionForModel(model) {
        const selection = getLive2DModelSelection(model);
        if (!selection || !selection.path || !modelSelect) return null;
        // Change handling looks up availableModels. A catalog-omitted saved entry
        // must be registered there as well as in the dropdown, or restore returns early.
        const storedPath = live2DStoredPath(model.path || selection.path);
        const matchSelection = live2DSelectionForMatch(selection, storedPath);
        // Relative dormant paths cannot be loaded as Workshop entries.
        if (!storedPath.startsWith('/workshop/') && isExactLive2DEntrySelection(matchSelection)) {
            return findLive2DOptionForSelection(matchSelection);
        }
        if (!findLive2DModelForSelection(matchSelection)) {
            availableModels.push({
                name: selection.name || model.name || storedPath.split('/').pop(),
                display_name: model.display_name || selection.name,
                path: storedPath,
                source: selection.source || model.source,
                item_id: selection.item_id,
                model_workshop: model.model_workshop,
            });
        }
        const existing = findLive2DOptionForSelection(matchSelection);
        if (existing) return existing;
        const option = createLive2DModelOption({
            name: selection.name || model.name || storedPath.split('/').pop(),
            display_name: model.display_name || selection.name,
            path: storedPath,
            source: selection.source || model.source,
            item_id: selection.item_id,
            model_workshop: model.model_workshop,
        });
        modelSelect.appendChild(option);
        return option;
    }

    function createLive2DModelOption(model) {
        const option = document.createElement('option');
        const selection = getLive2DModelSelection(model);
        option.value = selection.name;
        // Live2D display_name also disambiguates ordinary and Steam duplicates.
        // The native value/path/item_id remain separate from this backend label.
        option.textContent = model.display_name || selection.name;
        option.setAttribute('data-model-type', 'live2d');
        option.dataset.modelName = selection.name;
        // Keep the same quoted path the catalog and remembered selection use.
        // Matching and the exact-entry restore guard both decode this value once.
        option.dataset.modelPath = live2DStoredPath(model.path || selection.path);
        option.dataset.modelSource = selection.source;
        if (selection.item_id) option.dataset.itemId = selection.item_id;
        // Local installation identity is separate from the existing Steam item ID.
        if (model.model_workshop?.install_id) option.dataset.workshopInstallId = model.model_workshop.install_id;
        return option;
    }

    async function loadLive2DModelOptions({ showLoadedStatus = true } = {}) {
        try {
            const models = await RequestHelper.fetchJson('/api/live2d/models');
            availableModels = models;
            if (availableModels.length > 0) {
                modelSelect.innerHTML = ''; // 不添加第一个"选择模型"选项
                availableModels.forEach(model => {
                    modelSelect.appendChild(createLive2DModelOption(model));
                });
                // 如果没有选择，自动选择第一个模型
                if (modelSelect.options.length > 0 && !modelSelect.value) {
                    modelSelect.value = modelSelect.options[0].value;
                }
                // 更新按钮文字和下拉菜单
                if (typeof updateLive2DModelDropdown === 'function') {
                    updateLive2DModelDropdown();
                }
                if (typeof updateLive2DModelSelectButtonText === 'function') {
                    updateLive2DModelSelectButtonText();
                }
                if (showLoadedStatus) {
                    showStatus(t('live2d.modelListLoaded', '模型列表加载成功'));
                }
            } else {
                modelSelect.innerHTML = `<option value="">${t('live2d.noModelsFound', '未找到可用模型')}</option>`;
                updateLive2DModelDropdown();
                updateLive2DModelSelectButtonText();
                if (showLoadedStatus) {
                    showStatus(t('live2d.noModelsFound', '未找到可用模型'));
                }
            }
        } catch (e) {
            console.error('加载 Live2D 列表失败:', e);
            showStatus(t('live2d.modelListLoadFailed', `加载模型列表失败: ${e.message}`));
        }
    }

    async function reloadSelectedLive2DModelAfterModeSwitch() {
        if (currentModelType !== 'live2d' || !modelSelect) return;

        const rememberedSelection = readRememberedLive2DSelection();
        let selectedOption = findLive2DOptionForSelection(rememberedSelection);
        // Catalog listing can omit a nested saved entry when a root model exists.
        // Restore that exact path instead of falling back to the first catalog row.
        if (!selectedOption && rememberedSelection && rememberedSelection.path) {
            selectedOption = ensureLive2DOptionForModel(rememberedSelection);
        }
        if (!selectedOption) {
            selectedOption = Array.from(modelSelect.options).find(option => option.dataset.modelType === 'live2d');
        }
        if (!selectedOption) return;
        selectLive2DOption(selectedOption);

        if (typeof updateLive2DModelDropdown === 'function') {
            updateLive2DModelDropdown();
        }
        if (typeof updateLive2DModelSelectButtonText === 'function') {
            updateLive2DModelSelectButtonText();
        }

        dispatchModelManagerChange(modelSelect, { suppress: true });
    }

    // PNGTuber 预览世代号：每次 previewPNGTuberConfig 通过入口检查后自增。两个预览重叠时
    // （A 仍在加载又选了 B，或切走再切回触发新预览），完成顺序没有保证，而 currentModelType
    // 无法区分同类型的两次预览——旧完成若只查类型，会把 currentModelInfo/成功提示/状态下拉
    // 覆盖回旧模型，保存时还会混入旧元数据。与 pngtuber-core 的 loadToken 同一模式：
    // 运行时层丢弃旧加载，页面层用世代号丢弃旧提交。
    let pngtuberPreviewGeneration = 0;

    // 加载进行中的 PNGTuber 预览记录（入口设置、预览退出时清空）：currentModelInfo 现在
    // 要到头像加载被接受后才提交，加载窗口内的模型改由它供 deleteSelectedModels 的安全
    // 检查与删除列表的 isBound 识别，保持与旧「入口即写 currentModelInfo」相同的
    // 「加载中的模型不可删」保护。
    let pendingPNGTuberPreview = null;

    // 已在检查点提交、但预览尚未走完（成功收尾/撤销）的 currentModelInfo 条目引用：
    // metadata fetch 挂起时预览的 finally 永远不执行，离开 pngtuber 的撤销只能由
    // switchModelDisplay 的离开块按此登记代行（同样按条目对象同一性判定）。
    let unfinalizedPNGTuberCommit = null;

    // ⚠️ 位置约束：以下两个世代号声明必须位于初始化处第一个
    // `await switchModelDisplay(savedModelType, savedSubType)` 之前——整个控制器在
    // DOMContentLoaded 的 async 回调里自上而下顺序执行，函数声明虽被提升、
    // let 绑定在声明语句执行前却处于 TDZ，提前调用会抛 ReferenceError，
    // 被初始化处的 catch 吞成「切换显示模式失败」，持久化的模型类型恢复静默失效。
    // （tests/frontend/pngtuber_preview_type_switch_race.test.cjs 有位置断言钉住。）

    // 切换链世代号：每次 switchModelDisplay 入口自增。链条内部的 await（模型列表
    // 加载等）期间用户可能切走再切回并选了新模型——旧链恢复后若继续为它的
    // preferredConfig 发起预览，会给旧模型分配比新选择更新的预览世代号，反向顶掉
    // 用户的新选择。预览世代号只在预览发起时分配，识别不了「整条切换链已过期」，
    // 需要这一层链世代号在发起预览前复查。
    let modelDisplaySwitchGeneration = 0;

    // 用户手动选择世代号：真实的（非 suppress 的）模型下拉选择**被接受**时自增。
    // 角色配置自动加载链在发起外部请求前捕获它、落地前复查——同模式下的手动选择
    // （如记忆模式已是 pngtuber、初始化已填充下拉时用户选了 B）不会触发
    // switchModelDisplay，切换链世代号对它无感知；没有这个世代号，自动加载链
    // 会在请求返回后以「最新链」的身份预览角色模型 A，反向顶掉用户刚选的 B，
    // 且后续保存的就是 A。
    let userModelSelectionGeneration = 0;
    let live2dModelLoadGeneration = 0;
    const live2dPreviewStillCurrent = loadGeneration =>
        loadGeneration === live2dModelLoadGeneration && currentModelType === 'live2d';
    let pngtuberModelListSequence = 0;
    let pngtuberModelListJob = null;

    async function previewPNGTuberConfig(pngtuberConfig, modelInfo = {}, options = {}) {
        if (!pngtuberConfig || !pngtuberConfig.idle_image) return false;
        // 入口即校验类型：调用链（如角色配置加载）在 await 期间可能已被用户手动切换打断，
        // 此时不再启动过期预览，省掉一次无谓的 PNG/元数据加载。
        // 注意自增放在入口检查之后：过期调用不得作废仍在进行的合法预览。
        if (currentModelType !== 'pngtuber') return false;
        const previewGeneration = ++pngtuberPreviewGeneration;
        // 本预览仍是最新一代且类型未切走。中间检查点、catch 静默判定、finally
        // 登记清理、尾部守卫四处共用同一判定。语义是「未被取消/未过期」而非
        // 「已成功」——新鲜的加载失败同样满足它（此时照常报错）。
        const isCurrentPreview = () => previewGeneration === pngtuberPreviewGeneration
            && currentModelType === 'pngtuber';
        const modelName = modelInfo.name || pngtuberConfig.name || pngtuberConfig.folder || pngtuberConfig.model_folder || '';
        const previewFolder = modelInfo.folder || pngtuberConfig.folder || pngtuberConfig.model_folder || modelName;
        // 检查点提交与成功提示共用的本地名称：currentModelInfo 存在按同一性撤销的
        // 写入者，提示文案不再依赖共享可变状态
        const committedName = modelInfo.label || modelName || t('live2d.pngtuber', 'PNGTuber');
        // 不在此处写 window._modelManagerCurrentAvatarType：该旗标由 switchModelDisplay() 单独维护
        // （函数入口无条件置为当前真实 model type），保证它恒等于 currentModelType。本函数的所有
        // 调用方都已先经过 switchModelDisplay('pngtuber')，单写入者纪律可避免旗标在非 pngtuber 页面
        // 被误置而导致 live2d-init 静默跳过 Live2D/VRM 初始化。
        // currentModelInfo 也不在入口写入：加载失败或被取代/取消时不能留下 pngtuber 条目，
        // 提交点在下方的「头像加载被接受」检查点（见该处注释）。
        // pending 记录带世代号：重叠预览下新预览会覆盖它，旧预览退出时只清理属于自己的记录。
        pendingPNGTuberPreview = { folder: previewFolder, generation: previewGeneration };
        // 检查点提交的 currentModelInfo 条目对象引用：撤销判定按「条目同一性」而非
        // 嵌套的 .pngtuber 同一性——摆放暂存（stageModelManagerPNGTuberPlacement）
        // 会把 .pngtuber 原地替换成新的合并对象，若比对嵌套引用，暂存过的预览被
        // 取消时撤销会失配，过期 pngtuber 条目将留在新类型下喂给保存/删除链路。
        let committedInfo = null;

        try {
            if (window.loadPNGTuberAvatar) {
                await window.loadPNGTuberAvatar(pngtuberConfig);
            } else {
                throw new Error('PNGTuber runtime not loaded');
            }
            // 加载期间可能已有更新的预览发起（同类型重叠），或用户切走了类型：
            // 被取代的旧预览到此为止，不再加载状态预览控件，也不再提交任何状态。
            if (!isCurrentPreview()) {
                return false;
            }
            // 检查点：头像已被运行时接受并显示（loadPNGTuberAvatar 内部操作同一容器），
            // 模型信息在此提交，不能等到状态预览控件的 metadata fetch 之后——该请求可能
            // 很慢甚至挂起，而期间用户已经能拖拽/缩放 PNG，stageModelManagerPNGTuberPlacement
            // 会因 !currentModelInfo 拒绝暂存摆放，这些编辑将无法持久化。
            // 竞态安全性：上面刚复查过世代号+类型；被取代的旧预览到不了这里，更新的预览
            // 会在它自己的检查点重新提交。
            currentLive3dSubType = '';
            committedInfo = {
                name: committedName,
                folder: previewFolder,
                path: modelInfo.path || pngtuberConfig.idle_image || '',
                url: modelInfo.url || pngtuberConfig.idle_image || '',
                type: 'pngtuber',
                pngtuber: pngtuberConfig,
            };
            currentModelInfo = committedInfo;
            unfinalizedPNGTuberCommit = committedInfo;
            // pending 的删除防护使命随提交结束（此后由 currentModelInfo 接管），
            // 不陪跑 metadata fetch：该请求是无超时的裸 fetch，一旦挂起，finally
            // 永远不执行，pending 记录会悬置整个页面会话，让该模型被安全检查
            // 误拦为「绑定中」而无法删除。
            if (pendingPNGTuberPreview && pendingPNGTuberPreview.generation === previewGeneration) {
                pendingPNGTuberPreview = null;
            }
            await loadPNGTuberPreviewControls(pngtuberConfig, previewGeneration);
        } catch (error) {
            // 已被取消/取代的预览（切走类型或被更新预览顶掉）加载失败是预期内事件，
            // 例如切走后其文件被删除导致 fetch 404——静默丢弃，不在其他类型页面
            // 弹出无关的 PNGTuber 失败提示。
            if (isCurrentPreview()) {
                console.error('[PNGTuber] preview failed:', error);
                const message = error && error.message ? error.message : String(error || 'Unknown error');
                showStatus(`PNGTuber 模型加载失败: ${message}`, 3000);
            }
            return false;
        } finally {
            if (pendingPNGTuberPreview && pendingPNGTuberPreview.generation === previewGeneration) {
                pendingPNGTuberPreview = null;
            }
            // 已提交未定稿条目的撤销统一放在出口兜底（正常与异常出口都覆盖），
            // 但**仅限切走类型**：同类型下被更新预览取代时不撤销——A 已到检查点、
            // B 尚未提交期间，屏上头像仍是 A，「committed=A + pending=B」正是删除
            // 防护双槽的设计状态；若在此把 A 清成 null，B 挂起或失败时页面将没有
            // 任何可保存/可暂存的记录，A 的 folder 也失去删除防护。B 到达自己的
            // 检查点会覆盖提交。按条目对象同一性判定（摆放暂存会原地替换
            // .pngtuber，不能比对嵌套引用），绝不触碰其他流程写入的条目。
            // fetch 挂起时本 finally 不执行，由 switchModelDisplay 离开块按
            // unfinalizedPNGTuberCommit 登记代行撤销。
            if (committedInfo && currentModelInfo === committedInfo
                && currentModelType !== 'pngtuber') {
                currentModelInfo = null;
            }
            if (committedInfo && unfinalizedPNGTuberCommit === committedInfo) {
                // 登记在「本预览未被取消（仍是最新一代且类型未切走——含新鲜加载
                // 失败的出口，语义是未过期而非成功）」或「条目已被其他流程覆盖/
                // 撤销」时清除。被同类型取代且条目仍是 currentModelInfo 时保留——
                // 否则 B 提交之前用户切走类型，离开块查不到登记、撤销不到 A，
                // A 的 pngtuber 条目会滞留在新类型下（删除防护 committed 槽持续
                // 误拦、保存流程读到过期记录）。B 到达自己的检查点会覆盖登记；
                // 类型切走时上方撤销已把条目清掉，走「已被覆盖」分支清除。
                if (isCurrentPreview() || currentModelInfo !== committedInfo) {
                    unfinalizedPNGTuberCommit = null;
                }
            }
        }
        // 控件加载期间用户可能已切到其他模型类型（pngtuber → live2d/live3d），
        // 或同类型下已发起更新的预览（A 加载中选了 B）。switchModelDisplay 的新类型分支
        // 已隐藏 pngtuber 容器并接管显示；pngtuber-core 的 loadPNGTuberAvatar 只保证被
        // 取代的加载不再 show()，容器可见性与提示的回写发生在这里——迟到的续体必须
        // 直接退出，否则刚加载完的 PNG 会盖住 live2d/3d 模型，或把旧 PNGTuber 报成当前模型。
        //（本预览已提交条目的撤销在上方 finally 统一处理。）
        if (!isCurrentPreview()) {
            return false;
        }
        if (live2dContainer) live2dContainer.style.display = 'none';
        if (vrmContainer) {
            vrmContainer.classList.add('hidden');
            vrmContainer.style.display = 'none';
        }
        if (mmdContainer) {
            mmdContainer.classList.add('hidden');
            mmdContainer.style.display = 'none';
        }
        if (pngtuberContainer) {
            pngtuberContainer.classList.remove('hidden');
            pngtuberContainer.style.display = 'block';
        }
        showStatus(`已加载PNGTuber模型: ${committedName}`, 2000);

        if (options.markDirty) {
            window.hasUnsavedChanges = true;
            if (savePositionBtn) {
                savePositionBtn.disabled = false;
            }
            markModelChangedForCardFacePrompt();
            console.log('已标记为未保存更改（PNGTuber模型切换），请点击 保存设置 持久化到角色配置。');
        }
        return true;
    }

    async function loadSelectedPNGTuberOption(selectedOption, options = {}) {
        if (!selectedOption || selectedOption.dataset.modelType !== 'pngtuber') return false;
        if(selectedOption.dataset.optionalUnavailable === 'true') return false;
        let pngtuberConfig = {};
        try {
            pngtuberConfig = JSON.parse(selectedOption.getAttribute('data-pngtuber') || '{}');
        } catch (error) {
            console.warn('[PNGTuber] 解析模型配置失败:', error);
        }

        const modelName = selectedOption.getAttribute('data-folder') || selectedOption.value || selectedOption.textContent || '';
        rememberSelectedPNGTuberModel(selectedOption, pngtuberConfig);
        const loaded = await previewPNGTuberConfig(pngtuberConfig, {
            name: modelName,
            label: selectedOption.dataset.optionalName || selectedOption.textContent || modelName,
            folder: selectedOption.getAttribute('data-folder') || modelName,
            path: selectedOption.getAttribute('data-url') || '',
            url: selectedOption.getAttribute('data-url') || '',
        }, options);
        if (loaded && selectedOption === modelSelect.selectedOptions[0]) {
            reportWardrobePreview(selectedOption, options.markDirty);
        }
        return loaded;
    }

    function reportWardrobePreview(option, manual) {
        if (option) window.dispatchEvent(new CustomEvent('wardrobe:preview-loaded', {
            detail: {option, manual: !!manual}
        }));
    }

    function findPNGTuberOptionByConfig(pngtuberConfig) {
        if (!modelSelect || !pngtuberConfig) return null;
        const idleImage = String(pngtuberConfig.idle_image || '');
        const talkingImage = String(pngtuberConfig.talking_image || '');
        const metadataPath = String(pngtuberConfig.layered_metadata || '');
        const deriveFolder = (value) => {
            const parts = String(value || '').split('?')[0].split('#')[0].replace(/\\/g, '/').split('/').filter(Boolean);
            if (parts[0] === 'user_pngtuber' && parts.length >= 2) return parts[1];
            if (parts[0] === 'static' && parts.length >= 2) return parts[1];
            if (parts[0] === 'workshop' && parts.length >= 2) return parts[1];
            return '';
        };
        const folderFromConfig = pngtuberConfig.folder
            || pngtuberConfig.model_folder
            || deriveFolder(idleImage)
            || deriveFolder(talkingImage)
            || deriveFolder(metadataPath);

        const options = Array.from(modelSelect.options).filter(option => option.dataset.modelType === 'pngtuber' && option.value);
        return options.find(option => {
            try {
                const cfg = JSON.parse(option.getAttribute('data-pngtuber') || '{}');
                return (!!idleImage && cfg.idle_image === idleImage)
                    || (!!talkingImage && cfg.talking_image === talkingImage)
                    || (!!metadataPath && cfg.layered_metadata === metadataPath);
            } catch (_) {
                return false;
            }
        }) || options.find(option => {
            if (!folderFromConfig || option.getAttribute('data-folder') !== folderFromConfig) return false;
            try { JSON.parse(option.getAttribute('data-pngtuber') || '{}'); return true; }
            catch (_) { return false; }
        }) || null;
    }

    async function selectAndPreviewFirstPNGTuberModelAfterModeSwitch(preferredConfig = null) {
        if (currentModelType !== 'pngtuber' || !modelSelect) return;

        let rememberedPNGTuber = null;
        try {
            rememberedPNGTuber = JSON.parse(localStorage.getItem('lastPNGTuberModelSelection') || 'null');
        } catch (_) {
            rememberedPNGTuber = null;
        }

        const findRememberedOption = () => {
            if (!rememberedPNGTuber) return null;
            const options = Array.from(modelSelect.options).filter(option => option.dataset.modelType === 'pngtuber' && option.value);
            return options.find(option => rememberedPNGTuber.url && option.getAttribute('data-url') === rememberedPNGTuber.url)
                || options.find(option => {
                    if (rememberedPNGTuber.idle_image) {
                        try {
                            const cfg = JSON.parse(option.getAttribute('data-pngtuber') || '{}');
                            return cfg.idle_image === rememberedPNGTuber.idle_image;
                        } catch (_) {
                            return false;
                        }
                    }
                    return false;
                }) || options.find(option => rememberedPNGTuber.value && option.value === rememberedPNGTuber.value)
                || options.find(option => rememberedPNGTuber.folder && option.getAttribute('data-folder') === rememberedPNGTuber.folder);
        };

        let selectedOption = modelSelect.selectedOptions && modelSelect.selectedOptions[0];
        const preferredOption = findPNGTuberOptionByConfig(preferredConfig)
            || window.wardrobePreferredOption?.('pngtuber');
        const rememberedOption = findRememberedOption();
        if (preferredOption) {
            selectedOption = preferredOption;
            modelSelect.value = preferredOption.value;
        } else if (rememberedOption) {
            selectedOption = rememberedOption;
            modelSelect.value = rememberedOption.value;
        }
        if (!selectedOption || selectedOption.dataset.modelType !== 'pngtuber' || !selectedOption.value) {
            if (preferredConfig) {
                return await previewPNGTuberConfig(preferredConfig, {
                    name: preferredConfig.name || preferredConfig.folder || preferredConfig.model_folder || '',
                    folder: preferredConfig.folder || preferredConfig.model_folder || '',
                    path: preferredConfig.idle_image || '',
                    url: preferredConfig.idle_image || '',
                }, { markDirty: false });
            }
            selectedOption = Array.from(modelSelect.options).find(option =>
                option.dataset.modelType === 'pngtuber' && option.value
            );
            if (!selectedOption) return;
            modelSelect.value = selectedOption.value;
        }

        if (typeof updateLive2DModelDropdown === 'function') {
            updateLive2DModelDropdown();
        }
        if (typeof updateLive2DModelSelectButtonText === 'function') {
            updateLive2DModelSelectButtonText();
        }

        return await loadSelectedPNGTuberOption(selectedOption, { markDirty: false });
    }

    function rememberSelectedPNGTuberModel(option, pngtuberConfig = null) {
        if (!option || option.dataset.modelType !== 'pngtuber') return;
        const config = pngtuberConfig || (() => {
            try { return JSON.parse(option.getAttribute('data-pngtuber') || '{}'); }
            catch (_) { return {}; }
        })();
        try {
            localStorage.setItem('lastPNGTuberModelSelection', JSON.stringify({
                value: option.value || '',
                folder: option.getAttribute('data-folder') || '',
                url: option.getAttribute('data-url') || '',
                idle_image: config && config.idle_image ? config.idle_image : '',
            }));
        } catch (_) {
            // ignore localStorage failures
        }
    }

    // 先加载模型列表
    await loadLive2DModelOptions();

    // 初始化模型类型（从 localStorage 或默认值）
    let savedModelType = localStorage.getItem('modelType') || 'live2d';
    // 兼容旧值：'vrm' 已合并到 'live3d'
    if (savedModelType === 'vrm') savedModelType = 'live3d';
    let savedSubType = localStorage.getItem('live3dSubType') || '';
    console.log('[模型管理] 切换显示模式:', savedModelType, savedSubType);
    try {
        await switchModelDisplay(savedModelType, savedSubType);
    } catch (switchError) {
        console.error('[模型管理] 切换模型显示模式失败:', switchError);
        const errMsg = (switchError && typeof switchError.message === 'string') ? switchError.message : String(switchError ?? 'Unknown error');
        showStatus(t('live2d.switchDisplayFailed', `切换显示模式失败: ${errMsg}`, { error: errMsg }), 3000);
    }

    // 注意：loadCurrentCharacterModel() 的调用已移到所有事件监听器注册之后
    // 这样才能正确触发 change 事件来加载模型

    // 获取 lanlan_name 的辅助函数
    async function getLanlanName() {
        // 优先从 URL 获取
        const urlParams = new URLSearchParams(window.location.search);
        let lanlanName = urlParams.get('lanlan_name') || '';

        // 如果 URL 中没有，从 API 获取（使用 RequestHelper）
        if (!lanlanName) {
            try {
                const data = await RequestHelper.fetchJson('/api/config/page_config');
                if (data.success) {
                    lanlanName = data.lanlan_name || '';
                }
            } catch (error) {
                console.error('获取 lanlan_name 失败:', error);
            }
        }

        return lanlanName;
    }

    // 动态设置参数编辑器链接，传递 lanlan_name 参数
    (async function updateParameterEditorLink() {
        try {
            const paramEditorBtn = document.getElementById('parameter-editor-btn');
            if (paramEditorBtn) {
                const lanlanName = await getLanlanName();
                if (lanlanName) {
                    rememberModelManagerLanlanNameFallback(lanlanName);
                    paramEditorBtn.href = `/live2d_parameter_editor?lanlan_name=${encodeURIComponent(lanlanName)}`;
                }
            }
        } catch (error) {
            console.error('更新参数编辑器链接失败:', error);
        }
    })();

    //
    // 注意：必须使用专用接口保存模型和光照设置，因为通用接口会过滤掉保留字段
    // 保存模型设置到角色的函数（全面升级版）
    function createModelSaveResult(status, message, details = {}) {
        return { status, message, details };
    }

    function optionalPNGTuberSelectionReadyToSave() {
        const option = modelSelect?.options[modelSelect.selectedIndex];
        if (!option?.dataset.optionalId) return true;
        if (option.dataset.optionalUnavailable === 'true' || pendingPNGTuberPreview) return false;
        try {
            const selected = JSON.parse(option.getAttribute('data-pngtuber') || '{}');
            const current = currentModelInfo?.pngtuber;
            const runtime = window.pngtuberManager?.config;
            return Boolean(selected.idle_image && current?.idle_image === selected.idle_image
                && runtime?.idle_image === selected.idle_image);
        } catch (_) {
            return false;
        }
    }

    function mergePNGTuberConfigForSave(selectedConfig, currentConfig, runtimeConfig) {
        return Object.assign(
            {},
            selectedConfig || {},
            currentConfig || {},
            runtimeConfig || {}
        );
    }

    function stageModelManagerPNGTuberPlacement(runtimeConfig) {
        if (currentModelType !== 'pngtuber' || !runtimeConfig || !currentModelInfo) {
            return false;
        }
        currentModelInfo.pngtuber = mergePNGTuberConfigForSave(
            null,
            currentModelInfo.pngtuber,
            runtimeConfig
        );
        window.hasUnsavedChanges = true;
        if (savePositionBtn) savePositionBtn.disabled = false;
        markModelChangedForCardFacePrompt();
        window.dispatchEvent(new CustomEvent('wardrobe:png-placement'));
        return true;
    }

    window.stageModelManagerPNGTuberPlacement = stageModelManagerPNGTuberPlacement;

    async function saveModelToCharacter(modelName, itemId = null, vrmAnimation = null) {
        let effectiveLive3dSubType = currentLive3dSubType || '';

        function decodeMaybeUrlComponent(value) {
            if (typeof value !== 'string') return value;
            try {
                return decodeURIComponent(value);
            } catch {
                return value;
            }
        }

        function extractLive2DFolderNameFromPath(modelPath) {
            if (!modelPath || typeof modelPath !== 'string') return null;
            const normalized = modelPath.split('?')[0].split('#')[0].replace(/\\/g, '/');
            const segments = normalized.split('/').filter(Boolean);
            if (segments.length < 2) return null;
            const filename = segments[segments.length - 1];
            const folder = segments[segments.length - 2];
            if (!/\.model3\.json$/i.test(filename)) return null;

            if (segments[0] === 'workshop') {
                if (segments.length >= 4) return decodeMaybeUrlComponent(folder);
                const base = filename.replace(/\.model3\.json$/i, '');
                return decodeMaybeUrlComponent(base) || null;
            }

            return decodeMaybeUrlComponent(folder) || null;
        }

        try {
            // 1. 获取角色名并验证
            const lanlanName = await getLanlanName();
            if (!lanlanName || lanlanName.trim() === '') {
                const errorMsg = t('live2d.cannotSaveNoCharacter', '无法保存：未指定角色名称');
                showStatus(errorMsg, 3000);
                if (typeof showToast === 'function') {
                    showToast(errorMsg, 'error');
                }
                return createModelSaveResult('fail', errorMsg, { reason: 'missing_character' });
            }

            // 在发送 PUT 请求保存数据前，添加校验
            if (currentModelType === 'live3d') {
                if (!modelName ||
                    modelName === 'undefined' ||
                    modelName === 'null' ||
                    (typeof modelName === 'string' && (
                        modelName.trim() === '' ||
                        modelName.toLowerCase().includes('undefined') ||
                        modelName.toLowerCase().includes('null')
                    ))) {
                    console.error('[模型管理] 检测到无效的模型路径，尝试自动修复:', modelName);

                    if (currentModelInfo && currentModelInfo.path &&
                        currentModelInfo.path !== 'undefined' &&
                        currentModelInfo.path !== 'null' &&
                        !currentModelInfo.path.toLowerCase().includes('undefined')) {
                        modelName = currentModelInfo.path;
                    } else if (currentModelInfo && currentModelInfo.name &&
                        currentModelInfo.name !== 'undefined' &&
                        currentModelInfo.name !== 'null' &&
                        !currentModelInfo.name.toLowerCase().includes('undefined')) {
                        const isMmdFallback = effectiveLive3dSubType === 'mmd' ||
                            (currentModelInfo.type === 'mmd') ||
                            currentModelInfo.name.toLowerCase().endsWith('.pmx') ||
                            currentModelInfo.name.toLowerCase().endsWith('.pmd');
                        if (isMmdFallback) {
                            modelName = currentModelInfo.name;
                        } else {
                            const filename = currentModelInfo.name.endsWith('.vrm')
                                ? currentModelInfo.name
                                : `${currentModelInfo.name}.vrm`;
                            modelName = ModelPathHelper.normalizeModelPath(filename, 'model');
                        }
                    } else {
                        const errorMsg = t('live2d.vrmModelPathInvalid', '模型路径无效，无法保存。请重新选择模型。');
                        showStatus(errorMsg, 5000);
                        throw new Error('模型路径无效: ' + modelName);
                    }
                }
            }

            console.log('[Live2D Save] saveModelToCharacter called, currentModelType:', currentModelType);
            console.log('[Live2D Save] currentModelInfo:', currentModelInfo);
            console.log('[Live2D Save] modelName:', modelName);

            showStatus(t('live2d.savingSettings', '正在保存设置...'));

            // 2. 构建模型数据，使用专用接口保存
            const modelData = {
                model_type: currentModelType,
            };

            if (currentModelType === 'pngtuber') {
                const selectedOpt = modelSelect && modelSelect.options[modelSelect.selectedIndex];
                let selectedPNGTuberConfig = null;
                if (selectedOpt) {
                    try {
                        selectedPNGTuberConfig = JSON.parse(selectedOpt.getAttribute('data-pngtuber') || '{}');
                    } catch (_) {
                        selectedPNGTuberConfig = null;
                    }
                }
                const currentPNGTuberConfig = currentModelInfo && currentModelInfo.pngtuber ? currentModelInfo.pngtuber : null;
                const runtimePNGTuberConfig = window.pngtuberManager && window.pngtuberManager.config
                    ? window.pngtuberManager.config
                    : null;
                const pngtuberConfig = mergePNGTuberConfigForSave(
                    selectedPNGTuberConfig,
                    currentPNGTuberConfig,
                    runtimePNGTuberConfig
                );
                ['adapter', 'layered_metadata', 'source_format', 'source_type'].forEach((key) => {
                    if (!pngtuberConfig[key] && selectedPNGTuberConfig && selectedPNGTuberConfig[key]) {
                        pngtuberConfig[key] = selectedPNGTuberConfig[key];
                    }
                    if (!pngtuberConfig[key] && currentPNGTuberConfig && currentPNGTuberConfig[key]) {
                        pngtuberConfig[key] = currentPNGTuberConfig[key];
                    }
                });
                if (!pngtuberConfig || !pngtuberConfig.idle_image) {
                    const errorMsg = 'PNGTuber模型配置无效，无法保存。请重新导入或选择模型。';
                    showStatus(errorMsg, 5000);
                    throw new Error(errorMsg);
                }
                modelData.pngtuber = pngtuberConfig;
            } else if (currentModelType === 'live3d') {
                // Live3D 模式：根据子类型（VRM 或 MMD）分别构建数据
                const selectedOpt = vrmModelSelect && vrmModelSelect.options[vrmModelSelect.selectedIndex];
                const subType = selectedOpt ? selectedOpt.getAttribute('data-sub-type') : null;
                const modelExt = modelName ? modelName.toLowerCase() : '';
                const isMmdModel = effectiveLive3dSubType === 'mmd' ||
                    subType === 'mmd' ||
                    modelExt.endsWith('.pmx') || modelExt.endsWith('.pmd') ||
                    (currentModelInfo && currentModelInfo.type === 'mmd');
                effectiveLive3dSubType = isMmdModel ? 'mmd' : 'vrm';

                if (isMmdModel) {
                    // MMD 子类型：构建 MMD 路径（后端读取 data.get('mmd')）
                    // 优先级: currentModelInfo.path(仅 mmd 类型) > selectedOpt.data-path > currentModelInfo.path > modelName(仅文件名，兜底)
                    let mmdPath = (currentModelInfo && currentModelInfo.type === 'mmd' && currentModelInfo.path)
                        || (selectedOpt && selectedOpt.getAttribute('data-sub-type') === 'mmd' && selectedOpt.getAttribute('data-path'))
                        || (currentModelInfo && currentModelInfo.path)
                        || modelName;
                    if (mmdPath && typeof mmdPath === 'string') {
                        const urlMatch = mmdPath.match(/^(?:http|https):\/\/[^/]+(\/user_mmd\/.*|\/static\/mmd\/.*|\/workshop\/.*)/);
                        if (urlMatch) mmdPath = urlMatch[1];
                    }
                    modelData.mmd = mmdPath;
                    if (mmdAnimationSelect) {
                        if (mmdAnimationSelect.value === '_no_motion_') {
                            modelData.mmd_animation = '';
                        } else if (mmdAnimationSelect.value) {
                            modelData.mmd_animation = mmdAnimationSelect.value;
                        }
                    }
                    const mmdIdleUrls = getSelectedIdleAnimations('mmd-idle-animation-multiselect');
                    modelData.mmd_idle_animation = mmdIdleUrls;
                } else {
                    // VRM 子类型：转换 VRM 路径（从完整 HTTP 路径转换为相对路径）
                    let vrmPath = (currentModelInfo && currentModelInfo.type === 'vrm' && currentModelInfo.path)
                        || (selectedOpt && selectedOpt.getAttribute('data-sub-type') !== 'mmd' && selectedOpt.getAttribute('data-path'))
                        || modelName;
                    if (vrmPath && typeof vrmPath === 'string') {
                        const urlMatch = vrmPath.match(/^(?:http|https):\/\/[^/]+(\/user_vrm\/.*|\/static\/vrm\/.*|\/workshop\/.*)/);
                        if (urlMatch) vrmPath = urlMatch[1];
                        if (!vrmPath.startsWith('/user_vrm/') && !vrmPath.startsWith('/static/vrm/') && !vrmPath.startsWith('/workshop/')) {
                            if (currentModelInfo && currentModelInfo.path) {
                                const infoPathMatch = currentModelInfo.path.match(/^(?:http|https):\/\/[^/]+(\/user_vrm\/.*|\/static\/vrm\/.*|\/workshop\/.*)/);
                                if (infoPathMatch) vrmPath = infoPathMatch[1];
                                else if (currentModelInfo.path.startsWith('/user_vrm/') || currentModelInfo.path.startsWith('/static/vrm/') || currentModelInfo.path.startsWith('/workshop/')) {
                                    vrmPath = currentModelInfo.path;
                                }
                            }
                        }
                    }
                    modelData.vrm = vrmPath;
                    if (vrmAnimationSelect) {
                        const selectedAnimationOption = vrmAnimationSelect.options[vrmAnimationSelect.selectedIndex];
                        const selectedAnimationValue = vrmAnimationSelect.value;
                        const isCatalogMotion = selectedAnimationOption
                            && selectedAnimationOption.getAttribute('data-system-motion') === 'true'
                            && selectedAnimationOption.getAttribute('data-compression') === 'gzip';
                        const isPersistableAnimation = /^\/(?:static\/vrm\/animation|user_vrm\/animation)\//i
                            .test(selectedAnimationValue);
                        if (selectedAnimationValue === '_no_motion_') {
                            modelData.vrm_animation = '';
                            persistedVrmAnimationValue = null;
                        } else if (isCatalogMotion && !isPersistableAnimation) {
                            // 动作包目录不属于角色配置允许的持久化路径，只作精确预览；
                            // /static/vrm/animation 下的官方 gzip 动作可以正常保存。
                            if (persistedVrmAnimationValue) {
                                modelData.vrm_animation = persistedVrmAnimationValue;
                            }
                        } else if (selectedAnimationValue) {
                            modelData.vrm_animation = selectedAnimationValue;
                            persistedVrmAnimationValue = selectedAnimationValue;
                        }
                    }
                    const vrmIdleUrls = getSelectedIdleAnimations('vrm-idle-animation-multiselect');
                    modelData.idle_animation = vrmIdleUrls;
                }
            } else {
                // The selected catalog row can preview a different entry declared by its card.
                // Keep the actual loaded URL intact, including escaped characters in the filename.
                const preview = window.live2dManager?._lastLoadedModelPath;
                const workshop = typeof preview === 'string' && preview.match(/^\/workshop\/(\d+)\/.+\.model3\.json$/);
                if (workshop) {
                    modelData.live2d = preview;
                    itemId = workshop[1];
                } else {
                    const folder = extractLive2DFolderNameFromPath(currentModelInfo?.path || modelName);
                    modelData.live2d = decodeMaybeUrlComponent(folder || modelName);
                }
                if (itemId != null && itemId !== '') {
                    modelData.item_id = itemId;
                    modelData.live2d_item_id = itemId;
                }
                const motionSelect = document.getElementById('motion-select');
                console.log('[Live2D Save] motionSelect element:', motionSelect);
                console.log('[Live2D Save] motionSelect.value:', motionSelect ? motionSelect.value : 'null');
                console.log('[Live2D Save] currentModelFiles.motion_files:', currentModelFiles?.motion_files);
                if (motionSelect) {
                    const motionVal = motionSelect.value;
                    modelData.live2d_idle_animation = (motionVal && motionVal !== '_no_motion_') ? motionVal : "";
                    console.log('[Live2D Save] Added live2d_idle_animation to modelData:', modelData.live2d_idle_animation);
                }
                console.log('[Live2D Save] Final modelData:', JSON.stringify(modelData, null, 2));
            }

            
            // 3. 使用【专用模型接口】保存模型设置（包含光照和待机动作）
            console.log('[Live2D Save] Sending request to server...');
            const modelResult = await RequestHelper.fetchJson(
                `/api/characters/catgirl/l2d/${encodeURIComponent(lanlanName)}`,
                {
                    method: 'PUT',
                    headers: {
                        'Content-Type': 'application/json',
                    },
                    body: JSON.stringify(modelData)
                }
            );
            console.log('[Live2D Save] Server response:', modelResult);

            if (!modelResult.success) {
                throw new Error(modelResult.error || '保存模型设置失败');
            }

            let lightingResult = null;
            const ambient = document.getElementById('ambient-light-slider');
            const main = document.getElementById('main-light-slider');

            // 4. 如果是 VRM/Live3D 模式且当前子类型为 VRM，单独保存光照设置
            const isVrmSubTypeForSave = currentModelType === 'live3d' && effectiveLive3dSubType !== 'mmd';
            if ((currentModelType === 'live3d') && isVrmSubTypeForSave && ambient && main) {
                const fillSlider = document.getElementById('fill-light-slider');
                const rimSlider = document.getElementById('rim-light-slider');
                const topSlider = document.getElementById('top-light-slider');
                const bottomSlider = document.getElementById('bottom-light-slider');
                const lightingData = {
                    lighting: {
                        ambient: parseFloat(ambient.value),
                        main: parseFloat(main.value),
                        fill: fillSlider ? parseFloat(fillSlider.value) : 0.0,
                        rim: rimSlider ? parseFloat(rimSlider.value) : 0.0,
                        top: topSlider ? parseFloat(topSlider.value) : 0.0,
                        bottom: bottomSlider ? parseFloat(bottomSlider.value) : 0.0,
                    }
                };

                const exposure = document.getElementById('exposure-slider');
                if (exposure) {
                    lightingData.lighting.exposure = parseFloat(exposure.value);
                }
                const tonemapping = document.getElementById('tonemapping-select');
                if (tonemapping) {
                    lightingData.lighting.toneMapping = parseInt(tonemapping.value);
                }
                const outlineWidthSlider = document.getElementById('vrm-outline-width-slider');
                if (outlineWidthSlider) {
                    lightingData.lighting.outlineWidthScale = parseFloat(outlineWidthSlider.value);
                }

                try {
                    lightingResult = await RequestHelper.fetchJson(
                        `/api/characters/catgirl/${encodeURIComponent(lanlanName)}/lighting`,
                        {
                            method: 'PUT',
                            headers: {
                                'Content-Type': 'application/json',
                            },
                            body: JSON.stringify(lightingData)
                        }
                    );
                } catch (e) {
                    console.warn('保存光照设置失败:', e);
                    lightingResult = { success: false, error: e.message };
                }
            }

            // 5. 如果是 MMD 模式，保存MMD专属设置
            let mmdSettingsResult = null;
            if (currentModelType === 'live3d' && effectiveLive3dSubType === 'mmd') {
                try {
                    if (_mmdSettingsLoadPromise) {
                        await _mmdSettingsLoadPromise;
                    }
                    const collected = collectMmdSettings();
                    const existing = JSON.parse(localStorage.getItem('mmdSettings') || '{}');
                    if (collected.lighting) existing.lighting = collected.lighting;
                    if (collected.rendering) {
                        existing.rendering = Object.assign(existing.rendering || {}, collected.rendering);
                    }
                    mmdSettingsResult = await RequestHelper.fetchJson(
                        `/api/characters/catgirl/${encodeURIComponent(lanlanName)}/mmd_settings`,
                        {
                            method: 'PUT',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify(existing)
                        }
                    );
                } catch (e) {
                    console.warn('保存MMD设置失败:', e);
                    mmdSettingsResult = { success: false, error: e.message };
                }
            }

            let modelDisplayName = (currentModelType === 'live3d')
                ? modelName.split(/[\\/]/).pop().replace(/\.(vrm|pmx|pmd)$/i, '') 
                : modelName;
            let saveMessage;
            const lightingFailed = (currentModelType === 'live3d') && isVrmSubTypeForSave && ambient && main && (!lightingResult || !lightingResult.success);
            const mmdSettingsFailed = mmdSettingsResult && !mmdSettingsResult.success;

            if (lightingFailed && mmdSettingsFailed) {
                saveMessage = t('live2d.modelSavedLightingFailed', `已保存模型设置，光照和MMD设置保存失败`, { name: modelDisplayName });
            } else if (mmdSettingsFailed) {
                saveMessage = t('live2d.modelSavedMmdSettingsFailed', `已保存模型设置，MMD设置保存失败`, { name: modelDisplayName });
            } else if (lightingFailed) {
                saveMessage = t('live2d.modelSavedLightingFailed', `已保存模型设置，光照设置保存失败`, { name: modelDisplayName });
            } else if ((currentModelType === 'live3d') && isVrmSubTypeForSave && ambient && main) {
                saveMessage = t('live2d.modelSettingsSavedWithLighting', `已保存模型和光照设置`, { name: modelDisplayName });
            } else if (currentModelType === 'live3d') {
                saveMessage = t('live2d.modelSettingsSaved', `已保存模型设置`, { name: modelDisplayName });
            } else {
                saveMessage = t('live2d.modelSettingsSaved', `已保存模型设置`, { name: modelDisplayName });
            }
            showStatus(saveMessage, mmdSettingsFailed || lightingFailed ? 3000 : 2000);
            return createModelSaveResult(
                mmdSettingsFailed || lightingFailed ? 'partial' : 'ok',
                saveMessage,
                {
                    lightingFailed,
                    mmdSettingsFailed,
                    modelSaved: true,
                    lightingError: lightingResult && lightingResult.error,
                    mmdSettingsError: mmdSettingsResult && mmdSettingsResult.error,
                    effectiveLive3dSubType
                }
            );

        } catch (error) {
            console.error('保存模型设置失败:', error);
            const errorMessage = t('live2d.saveFailed', `保存失败: ${error.message}`, { error: error.message });
            showStatus(errorMessage, 3000);
            return createModelSaveResult('fail', errorMessage, { reason: 'exception', error });
        }
    }

    // 模型类型切换处理
    // subType: 当 type === 'live3d' 时，传入 'vrm' 或 'mmd' 以区分子类型
    async function switchModelDisplay(type, subType, options = {}) {
        const previousModelType = currentModelType;
        const switchGeneration = ++modelDisplaySwitchGeneration;
        // 离开 pngtuber 时先作废在途预览、再释放其 pending 删除防护：页面层世代号自增
        // 让迟到完成过不了检查点，运行时层 loadToken 作废让迟到的 loadPNGTuberAvatar
        // 不再 show()。顺序不能反——若只清防护不作废，「切走→删除在途模型→切回」后
        // 旧加载完成会把已删除模型重新显示并提交，保存流程还会持久化已不存在的路径；
        // 若只作废不清防护，挂起的加载会让 pending 悬置、该模型整个会话无法删除。
        if (previousModelType === 'pngtuber' && type !== 'pngtuber') {
            pngtuberPreviewGeneration += 1;
            if (typeof window.cancelPNGTuberAvatarLoads === 'function') {
                try { window.cancelPNGTuberAvatarLoads(); } catch (_) { /* ignore */ }
            }
            pendingPNGTuberPreview = null;
            // 已在检查点提交、预览却尚未走完的条目离境撤销：metadata fetch 挂起时
            // 预览自己的 finally 永远不执行，pngtuber 条目会滞留在新类型下——删除
            // 防护双槽会一直把该 folder 误拦为「绑定中」（整个会话无法删除），保存
            // 流程也可能复用过期记录。仍按条目对象同一性判定，绝不触碰他人条目。
            if (unfinalizedPNGTuberCommit && currentModelInfo === unfinalizedPNGTuberCommit) {
                currentModelInfo = null;
            }
            unfinalizedPNGTuberCommit = null;
        }
        if (previousModelType === 'live2d' && type !== 'live2d' && currentModelInfo && currentModelInfo.type !== 'pngtuber') {
            const loaded = getLive2DModelSelection(currentModelInfo);
            if (loaded && !loaded.item_id && loaded.path) {
                if (currentModelInfo.path) loaded.path = live2DStoredPath(currentModelInfo.path);
                rememberLive2DSelection(loaded, '', { keepEmptyItemId: true });
            } else {
                rememberSelectedLive2DModel(modelSelect?.selectedOptions?.[0]);
            }
        }
        currentModelType = type;
        const optionalPanel = document.getElementById('pngtuber-optional-models');
        if (optionalPanel) optionalPanel.hidden = true;
        window._modelManagerCurrentAvatarType = type;
        if (type === 'live3d') {
            currentLive3dSubType = (subType === 'vrm' || subType === 'mmd') ? subType : 'mmd';
        } else if (type !== 'live3d') {
            currentLive3dSubType = '';
        }
        window._modelManagerCurrentLive3dSubType = currentLive3dSubType;
        localStorage.setItem('modelType', type);

        // 无论后续初始化是否成功，都保证派发教程事件
        const _dispatchTutorialEvent = () => {
            try {
                let tutorialMode = 'live2d';
                if (currentModelType === 'live3d') {
                    tutorialMode = (currentLive3dSubType === 'mmd') ? 'mmd' : 'vrm';
                }
                window.dispatchEvent(new CustomEvent('neko-model-manager-mode-set', {
                    detail: { mode: tutorialMode, modelType: currentModelType, subType: currentLive3dSubType || '' }
                }));
            } catch (err) {
                console.warn('[模型管理] 分发 neko-model-manager-mode-set 失败:', err);
            }
        };
        try {
        if (currentLive3dSubType) {
            localStorage.setItem('live3dSubType', currentLive3dSubType);
        }
        if (modelTypeSelect) modelTypeSelect.value = type;
        if (type === 'pngtuber') window.dispatchEvent(new CustomEvent('pngtuber-optional-refresh'));

        const sidebar = document.getElementById('sidebar');
        if (sidebar) {
            sidebar.classList.toggle('mode-live2d', type === 'live2d');
            sidebar.classList.toggle('mode-vrm', type === 'live3d');
            sidebar.classList.toggle('mode-pngtuber', type === 'pngtuber');
        }
        if (typeof syncModelTypeTabs === 'function') {
            syncModelTypeTabs(type);
        }

        // 更新模型类型按钮文字
        if (modelTypeManager) {
            modelTypeManager.updateButtonText();
        }

        if (type === 'pngtuber') {
            if (pngtuberPreviewGroup) pngtuberPreviewGroup.style.display = 'flex';
            if (window.live2dManager) {
                try {
                    if (window.live2dManager.currentModel && window.live2dManager.pixi_app?.stage) {
                        window.live2dManager.pixi_app.stage.removeChild(window.live2dManager.currentModel);
                    }
                } catch (cleanupError) {
                    console.warn('[模型管理] 切换PNGTuber时清理Live2D显示失败:', cleanupError);
                }
            }
            stopIdleRotation('vrm');
            stopIdleRotation('mmd');
            if (window.vrmManager && typeof window.vrmManager.pauseRendering === 'function') {
                try { window.vrmManager.pauseRendering(); } catch (_) { /* ignore */ }
            }
            if (window.mmdManager) {
                try { window.mmdManager.stopAnimation(); } catch (_) { /* ignore */ }
            }

            if (live2dModelGroup) live2dModelGroup.style.display = 'flex';
            if (vrmModelGroup) vrmModelGroup.style.display = 'none';
            if (live2dContainer) live2dContainer.style.display = 'none';
            if (vrmContainer) {
                vrmContainer.classList.add('hidden');
                vrmContainer.style.display = 'none';
            }
            if (mmdContainer) {
                mmdContainer.classList.add('hidden');
                mmdContainer.style.display = 'none';
            }
            if (pngtuberContainer) {
                pngtuberContainer.classList.remove('hidden');
                pngtuberContainer.style.display = 'block';
            }

            const hiddenGroups = [
                vrmExpressionGroup,
                vrmAnimationGroup,
                mmdModelGroup,
                mmdAnimationGroup,
                document.getElementById('mmd-animation-actions-group'),
                document.getElementById('persistent-expression-group'),
                document.getElementById('parameter-editor-group'),
                document.getElementById('vrm-settings-section'),
                document.getElementById('mmd-settings-section'),
                document.getElementById('vrm-lighting-group'),
                document.getElementById('vrm-idle-animation-group'),
                document.getElementById('live3d-emotion-config-group'),
                document.getElementById('emotion-config-group'),
            ];
            hiddenGroups.forEach(group => { if (group) group.style.display = 'none'; });
            const live2dOnlyControls = ['motion-select', 'expression-select', 'play-motion-btn', 'play-expression-btn', 'touch_set'];
            live2dOnlyControls.forEach(id => {
                const elem = document.getElementById(id);
                const group = elem ? elem.closest('.control-group') : null;
                if (group) group.style.display = 'none';
            });
            const emotionManagerGroup = document.getElementById('emotion-manager-group');
            if (emotionManagerGroup) emotionManagerGroup.style.display = 'flex';
            if (uploadBtn) updateUploadButtonText();
            if (modelUpload) modelUpload.style.display = 'none';
            if (vrmFileUpload) vrmFileUpload.style.display = 'none';
            if (pngtuberModelUpload) pngtuberModelUpload.style.display = 'none';

            try {
                // 链过期判定 = 切换链世代号 + 调用方注入的过期条件（如角色自动加载链
                // 的手动选择世代号复查）。同模式下的手动选择不触发 switchModelDisplay、
                // 不改链世代号，只靠世代号拦不住「链挂在列表请求时用户选了 B」——
                // 链内的加载器 DOM 写入与 selectAndPreview 预览都必须认这个合并判定，
                // 否则链内预览先行提交，调用方返回后的复查为时已晚。
                const chainStale = () => switchGeneration !== modelDisplaySwitchGeneration
                    || (typeof options.isStale === 'function' && options.isStale());
                // 加载器在 DOM 写入前复查链过期：过期链的列表返回不得把共享的
                // modelSelect 换成 PNGTuber 选项（用户可能已切到 live2d 并由其流程
                // 填充了下拉，PNGTuber 选项被选中会令 currentModelInfo 被清成 null）
                // The observer below handles the active job; obsolete failures stay detached.
                void loadPNGTuberModels({ isStale: chainStale }).catch(() => {});
                await waitForLatestPNGTuberModelList(chainStale);
                // 切换链过期复查：列表 await 期间用户可能已切走再切回并选了新模型，
                // 旧链此刻再发起 preferredConfig 预览会拿到更新的预览世代号、反向
                // 覆盖用户刚做的选择——链已过期则整条放弃（return 触发 finally 的
                // 教程事件派发，读的是共享 currentModelType，无害）。
                if (chainStale()) {
                    return false;
                }
                await selectAndPreviewFirstPNGTuberModelAfterModeSwitch(options.preferredPNGTuberConfig || null);
            } catch (error) {
                console.error('加载PNGTuber模型列表失败:', error);
            }
        } else if (type === 'live2d') {
            clearPNGTuberPreviewControls();
            if (pngtuberContainer) {
                pngtuberContainer.classList.add('hidden');
                pngtuberContainer.style.display = 'none';
            }
            if (window.pngtuberManager) window.pngtuberManager.hide();
            await loadLive2DModelOptions({ showLoadedStatus: false });
            if (switchGeneration !== modelDisplaySwitchGeneration || currentModelType !== 'live2d') {
                return false;
            }
            // 【新增】清理VRM资源
            if (window.vrmManager) {
                try {
                    // 停止VRM动画循环
                    if (window.vrmManager._animationFrameId) {
                        cancelAnimationFrame(window.vrmManager._animationFrameId);
                        window.vrmManager._animationFrameId = null;
                    }

                    // 清理VRM管理器
                    if (typeof window.vrmManager.dispose === 'function') {
                        await window.vrmManager.dispose();
                    }
                    if (switchGeneration !== modelDisplaySwitchGeneration || currentModelType !== 'live2d') {
                        return false;
                    }

                    // 清理Three.js渲染器（但不移除canvas，因为后续可能还要用）
                    if (window.vrmManager.renderer) {
                        window.vrmManager.renderer.dispose();
                        window.vrmManager.renderer = null;
                    }

                    // 清理场景
                    if (window.vrmManager.scene) {
                        window.vrmManager.scene.clear();
                        window.vrmManager.scene = null;
                    }

                    // 重置当前模型引用
                    window.vrmManager.currentModel = null;
                    window.vrmManager._isInitialized = false;
                    window._isVRMInitializing = false;

                    // 清理VRM的UI元素
                    const vrmFloatingButtons = document.getElementById('vrm-floating-buttons');
                    if (vrmFloatingButtons) {
                        vrmFloatingButtons.remove();
                    }

                    const vrmLockIcon = document.getElementById('vrm-lock-icon');
                    if (vrmLockIcon) {
                        vrmLockIcon.remove();
                    }

                    const vrmReturnBtn = document.getElementById('vrm-return-button-container');
                    if (vrmReturnBtn) {
                        vrmReturnBtn.remove();
                    }
                } catch (cleanupError) {
                    console.warn('[模型管理] VRM清理时出现警告:', cleanupError);
                }
            }

            if (switchGeneration !== modelDisplaySwitchGeneration || currentModelType !== 'live2d') {
                return false;
            }

            if (live2dModelGroup) live2dModelGroup.style.display = 'flex';
            if (vrmModelGroup) vrmModelGroup.style.display = 'none';
            if (live2dContainer) {
                live2dContainer.classList.remove('hidden');
                live2dContainer.style.display = 'block';
                live2dContainer.style.visibility = 'visible';
                live2dContainer.style.opacity = '';
            }
            if (vrmExpressionGroup) vrmExpressionGroup.style.display = 'none';
            if (vrmContainer) {
                vrmContainer.classList.add('hidden');
                vrmContainer.style.display = 'none';
            }
            // 隐藏 MMD 容器和控件组，并停止播放中的动画、清理 MMD 实例
            stopIdleRotation('mmd');
            if (window.mmdManager) {
                try {
                    if (typeof window.mmdManager.stopAnimation === 'function') {
                        window.mmdManager.stopAnimation();
                    }
                    if (typeof window.mmdManager.dispose === 'function') {
                        window.mmdManager.dispose();
                    }
                } catch (mmdCleanupError) {
                    console.warn('[模型管理] MMD清理时出现警告:', mmdCleanupError);
                }
                window.mmdManager = null;
            }
            isMmdAnimationPlaying = false;
            isMmdIdlePlaying = false;
            updateMMDAnimationPlayButtonIcon();
            if (playMmdAnimationBtn) playMmdAnimationBtn.disabled = true;
            if (mmdContainer) {
                mmdContainer.classList.add('hidden');
                mmdContainer.style.display = 'none';
            }
            if (mmdModelGroup) mmdModelGroup.style.display = 'none';
            if (mmdAnimationGroup) mmdAnimationGroup.style.display = 'none';
            const mmdAnimationActionsGroup = document.getElementById('mmd-animation-actions-group');
            if (mmdAnimationActionsGroup) mmdAnimationActionsGroup.style.display = 'none';
            // 显示 Live2D 特有的控件
            document.querySelectorAll('.control-group').forEach(group => {
                if (group.id !== 'live2d-model-group' &&
                    group.id !== 'pngtuber-preview-group' &&
                    group.id !== 'vrm-model-group' &&
                    group.id !== 'vrm-expression-group' &&
                    group.id !== 'vrm-animation-group' &&
                    group.id !== 'mmd-model-group' &&
                    group.id !== 'mmd-animation-group' &&
                    group.id !== 'mmd-animation-actions-group') {
                    group.style.display = 'flex';
                }
            });
            if (pngtuberPreviewGroup) pngtuberPreviewGroup.style.display = 'none';
            // 显示常驻表情组（Live2D特有）
            const persistentExpressionGroup = document.getElementById('persistent-expression-group');
            if (persistentExpressionGroup) persistentExpressionGroup.style.display = 'flex';
            // 显示参数编辑器按钮
            const parameterEditorGroup = document.getElementById('parameter-editor-group');
            if (parameterEditorGroup) parameterEditorGroup.style.display = 'flex';
            // Live2D模式下：显示保存设置按钮组
            const emotionManagerGroup = document.getElementById('emotion-manager-group');
            const emotionConfigGroup = document.getElementById('emotion-config-group');
            if (emotionManagerGroup) {
                emotionManagerGroup.style.display = 'flex';
                // 显示保存设置按钮
                const savePositionBtn = document.getElementById('save-position-btn');
                if (savePositionBtn) {
                    savePositionBtn.style.display = 'flex';
                }
            }
            // 显示情感配置按钮组
            if (emotionConfigGroup) {
                emotionConfigGroup.style.display = 'flex';
            }
            // 隐藏 Live3D 情感配置按钮（Live2D模式下）
            const live3dEmotionConfigGroup = document.getElementById('live3d-emotion-config-group');
            if (live3dEmotionConfigGroup) {
                live3dEmotionConfigGroup.style.display = 'none';
            }

            // 更新上传按钮提示文本（Live2D模式）
            if (uploadBtn) {
                updateUploadButtonText();
            }
            // 隐藏VRM文件选择器，显示Live2D文件夹选择器
            if (vrmFileUpload) vrmFileUpload.style.display = 'none';
            if (modelUpload) modelUpload.style.display = 'none'; // 保持隐藏，通过按钮触发

            // 隐藏 VRM 动作预览组
            if (vrmAnimationGroup) vrmAnimationGroup.style.display = 'none';
            // 切换到Live2D时，重置VRM动作和表情播放状态
            stopIdleRotation('vrm');
            if (isVrmAnimationPlaying && vrmManager) {
                vrmManager.stopVRMAAnimation();
                isVrmAnimationPlaying = false;
                updateVRMAnimationPlayButtonIcon();
            }
            if (isVrmExpressionPlaying && vrmManager && vrmManager.expression) {
                vrmManager.expression.resetBaseExpression();
                isVrmExpressionPlaying = false;
                updateVRMExpressionPlayButtonIcon();
            }
            // 隐藏 VRM/MMD 设置面板（Live2D模式下不显示）
            const vrmSettingsSec = document.getElementById('vrm-settings-section');
            if (vrmSettingsSec) vrmSettingsSec.style.display = 'none';
            const mmdSettingsSec = document.getElementById('mmd-settings-section');
            if (mmdSettingsSec) mmdSettingsSec.style.display = 'none';
            // 隐藏 VRM 打光设置组
            const vrmLightingGroup = document.getElementById('vrm-lighting-group');
            if (vrmLightingGroup) vrmLightingGroup.style.display = 'none';
            // 隐藏 VRM 待机动作设置组
            const vrmIdleAnimGroup = document.getElementById('vrm-idle-animation-group');
            if (vrmIdleAnimGroup) vrmIdleAnimGroup.style.display = 'none';

            // 确保 Live2D Canvas 存在（PIXI 被销毁时可能移除）
            const live2dCanvas = document.getElementById('live2d-canvas');
            if (!live2dCanvas) {
                const newCanvas = document.createElement('canvas');
                newCanvas.id = 'live2d-canvas';
                newCanvas.style.display = 'block';
                newCanvas.style.visibility = 'visible';
                newCanvas.style.pointerEvents = 'auto';
                const container = document.getElementById('live2d-container');
                if (container) {
                    container.appendChild(newCanvas);
                }
            } else {
                live2dCanvas.style.display = 'block';
                live2dCanvas.style.visibility = 'visible';
                live2dCanvas.style.opacity = '';
                live2dCanvas.style.pointerEvents = 'auto';
            }

            // 幂等初始化：仅在未就绪时初始化，避免重复重建导致首帧抖动
            if (window.live2dManager) {
                await window.live2dManager.ensurePIXIReady('live2d-canvas', 'live2d-container');
                showStatus(t('live2d.pixiInitialized', 'PIXI 初始化完成'));
            }
            if (previousModelType !== 'live2d') {
                await reloadSelectedLive2DModelAfterModeSwitch();
            }
        } else { // VRM
            clearPNGTuberPreviewControls();
            if (pngtuberContainer) {
                pngtuberContainer.classList.add('hidden');
                pngtuberContainer.style.display = 'none';
            }
            if (window.pngtuberManager) window.pngtuberManager.hide();
            // 【新增】清理Live2D资源（内存管理改进）
            if (window.live2dManager) {
                try {
                    // 1. 先从舞台移除模型（避免销毁时访问已移除的对象）
                    if (window.live2dManager.currentModel && window.live2dManager.pixi_app && window.live2dManager.pixi_app.stage) {
                        try {
                            window.live2dManager.pixi_app.stage.removeChild(window.live2dManager.currentModel);
                        } catch (e) {
                            console.warn('[模型管理] 从舞台移除模型时出现警告:', e);
                        }
                    }

                    // 2. 销毁模型本身（不要提前清空 internalModel）
                    if (window.live2dManager.currentModel) {
                        const live2dModel = window.live2dManager.currentModel;

                        // 尝试调用 release 方法释放模型资源
                        if (typeof live2dModel.release === 'function') {
                            try {
                                live2dModel.release();
                                console.log('[模型管理] Live2D 模型资源已释放');
                            } catch (releaseError) {
                                console.warn('[模型管理] 释放 Live2D 模型资源时出现警告:', releaseError);
                            }
                        }

                        // 销毁模型（让 PIXI 自己处理内部清理）
                        try {
                            live2dModel.destroy({ children: true });
                        } catch (e) {
                            console.warn('[模型管理] 销毁 Live2D 模型时出现警告:', e);
                        }

                        // 清空模型引用
                        window.live2dManager.currentModel = null;
                    }

                    // 3. 销毁PIXI应用（在模型销毁之后）
                    if (window.live2dManager.pixi_app) {
                        try {
                            // 先停止 ticker 防止渲染已销毁的对象
                            if (window.live2dManager.pixi_app.ticker) {
                                window.live2dManager.pixi_app.ticker.stop();
                            }
                            // 销毁 PIXI 应用，但不销毁 children（已经在上面处理过了）
                            window.live2dManager.pixi_app.destroy(true, {
                                children: false,
                                texture: true,
                                baseTexture: true
                            });
                            window.live2dManager.pixi_app = null;
                            // 【关键修复】重置初始化标志
                            window.live2dManager.isInitialized = false;
                            console.log('[模型管理] PIXI 应用已销毁');
                        } catch (pixiError) {
                            console.warn('[模型管理] PIXI销毁时出现警告:', pixiError);
                            // 即使销毁出错，也要重置状态
                            window.live2dManager.pixi_app = null;
                            window.live2dManager.isInitialized = false;
                        }
                    }
                } catch (cleanupError) {
                    console.warn('[模型管理] Live2D清理时出现警告:', cleanupError);
                    // 确保状态被重置
                    if (window.live2dManager) {
                        window.live2dManager.currentModel = null;
                        window.live2dManager.pixi_app = null;
                        window.live2dManager.isInitialized = false;
                    }
                }
            }

            if (live2dModelGroup) live2dModelGroup.style.display = 'none';
            if (vrmModelGroup) vrmModelGroup.style.display = 'flex';
            // VRM 表情组仅在 VRM 子类型时显示（MMD 子类型时隐藏）
            if (vrmExpressionGroup) vrmExpressionGroup.style.display = (currentLive3dSubType !== 'mmd') ? 'flex' : 'none';
            if (live2dContainer) live2dContainer.style.display = 'none';
            // 【修复】MMD 子类型时保持 VRM 容器隐藏，避免 VRM 场景中缓存的模型（如 sister1.0）
            // 在切换过程中被浏览器绘制，导致短暂闪现；同时显示 MMD 容器作为前台画布。
            if (vrmContainer) {
                if (currentLive3dSubType === 'mmd') {
                    vrmContainer.classList.add('hidden');
                    vrmContainer.style.display = 'none';
                } else {
                    vrmContainer.classList.remove('hidden');
                    vrmContainer.style.display = 'block';
                }
            }
            if (mmdContainer) {
                if (currentLive3dSubType === 'mmd') {
                    mmdContainer.classList.remove('hidden');
                    mmdContainer.style.display = 'block';
                } else {
                    mmdContainer.classList.add('hidden');
                    mmdContainer.style.display = 'none';
                }
            }
            // 更新VRM选择器按钮文字
            if (typeof updateVRMAnimationSelectButtonText === 'function') {
                updateVRMAnimationSelectButtonText();
            }
            if (typeof updateVRMExpressionSelectButtonText === 'function') {
                updateVRMExpressionSelectButtonText();
            }

            // 清理 Live2D 的 UI 元素（锁图标、浮动按钮等）
            const live2dLockIcon = document.getElementById('live2d-lock-icon');
            if (live2dLockIcon) {
                live2dLockIcon.remove();
            }
            const live2dFloatingButtons = document.getElementById('live2d-floating-buttons');
            if (live2dFloatingButtons) {
                live2dFloatingButtons.remove();
            }
            const live2dReturnBtn = document.getElementById('live2d-return-button-container');
            if (live2dReturnBtn) {
                live2dReturnBtn.remove();
            }
            // 隐藏 Live2D 特有的控件
            const live2dOnlyControls = ['motion-select', 'expression-select', 'play-motion-btn', 'play-expression-btn','touch_set'];
            live2dOnlyControls.forEach(id => {
                const elem = document.getElementById(id);
                if (elem) {
                    const group = elem.closest('.control-group');
                    if (group) group.style.display = 'none';
                }
            });
            // VRM模式下：显示保存设置按钮
            const emotionManagerGroup = document.getElementById('emotion-manager-group');
            const emotionConfigGroup = document.getElementById('emotion-config-group');
            if (emotionManagerGroup) {
                // 显示保存设置按钮（宽度由 .nk-btn--block 控制）
                const savePositionBtn = document.getElementById('save-position-btn');
                if (savePositionBtn) {
                    savePositionBtn.style.display = 'flex';
                }
                emotionManagerGroup.style.display = 'flex';
            }
            // 隐藏情感配置按钮组（VRM模式下不需要Live2D的）
            if (emotionConfigGroup) {
                emotionConfigGroup.style.display = 'none';
            }
            // 显示 Live3D 情感配置按钮（VRM/MMD 统一）
            const live3dEmotionConfigGroup = document.getElementById('live3d-emotion-config-group');
            if (live3dEmotionConfigGroup) {
                live3dEmotionConfigGroup.style.display = 'flex';
            }
            // 隐藏常驻表情组（VRM模式下不需要）
            const persistentExpressionGroup = document.getElementById('persistent-expression-group');
            if (persistentExpressionGroup) persistentExpressionGroup.style.display = 'none';
            // 保存设置按钮现在在情感配置组中，不需要单独显示
            // VRM 专属控件：仅在 VRM 子类型时显示
            const isVrmSubType = !currentLive3dSubType || currentLive3dSubType === 'vrm';
            // 显示 VRM 动作预览组
            if (vrmAnimationGroup) vrmAnimationGroup.style.display = isVrmSubType ? 'flex' : 'none';
            // 显示 VRM 打光设置组
            const vrmLightingGroup = document.getElementById('vrm-lighting-group');
            if (vrmLightingGroup) vrmLightingGroup.style.display = isVrmSubType ? 'flex' : 'none';
            // 显示 VRM 待机动作设置组（独立于打光）
            const vrmIdleAnimGroup = document.getElementById('vrm-idle-animation-group');
            if (vrmIdleAnimGroup) vrmIdleAnimGroup.style.display = isVrmSubType ? 'flex' : 'none';
            // 切换到 VRM 模式时立即加载待机动作列表
            if (isVrmSubType) {
                console.log('[VRM IdleAnimation] 切换到 VRM 模式，开始加载待机动作列表');
                await loadIdleAnimationOptions();
                await restoreVrmIdleAnimation();
            }
            // 更新上传按钮提示文本（VRM模式）
            if (uploadBtn) {
                updateUploadButtonText();
            }
            // VRM动作已改为自动循环播放，不再需要手动加载动作列表
            // 隐藏参数编辑器按钮（VRM 模式下不需要）
            const parameterEditorGroup = document.getElementById('parameter-editor-group');
            if (parameterEditorGroup) parameterEditorGroup.style.display = 'none';

            // 初始化 VRM 管理器
            // 【修复】仅在 VRM 子类型时初始化 VRM 场景。MMD 子类型时若调用 initThreeJS，
            // 会强制显示 vrm-container（见 vrm-manager.js initThreeJS），导致 VRM 场景中缓存的
            // 模型（如 sister1.0）被浏览器绘制并短暂闪现。
            if (currentLive3dSubType !== 'mmd') {
            // 1. 如果 vrmManager 不存在，创建实例
            if (!vrmManager) {
                try {
                    /**
                     * ===== 代码质量改进：修复 VRM 初始化竞争条件 =====
                     *
                     * 问题：
                     * - 如果 'vrm-modules-ready' 事件在监听器附加之前触发，会导致无限等待
                     * - 缺少超时机制可能导致用户界面卡死
                     *
                     * 解决方案：
                     * 1. 首先检查模块是否已加载（window.VRMManager 或 window.vrmModuleLoaded）
                     *    如果已加载，立即 resolve，避免等待已发生的事件
                     * 2. 使用 once: true 确保事件监听器只触发一次
                     * 3. 添加 8 秒超时机制，提供更快的反馈和防止无限等待
                     *
                     * 使用位置：
                     * - switchModelDisplay() 函数中的 VRM 初始化
                     * - vrmModelSelect change 事件监听器中的 VRM 初始化
                     */
                    const waitForVRM = () => new Promise((resolve, reject) => {
                        // 检查是否已经加载，避免等待已发生的事件
                        if (window.VRMManager || window.vrmModuleLoaded) {
                            return resolve();
                        }

                        // 添加事件监听器（使用 once 确保只触发一次）
                        window.addEventListener('vrm-modules-ready', resolve, { once: true });

                        // 添加安全超时（8秒），防止无限等待
                        setTimeout(() => {
                            reject(new Error('VRM Module Load Timeout'));
                        }, 8000);
                    });

                    showStatus(t('live2d.waitingVRMLoader', '正在初始化 VRM 管理器...'));

                    const isStillCurrentVrmSwitch = () => (
                        switchGeneration === modelDisplaySwitchGeneration
                        && !(typeof options.isStale === 'function' && options.isStale())
                    );

                    // 等待 VRM 模块加载（带超时和错误处理）
                    try {
                        await waitForVRM();
                    } catch (error) {
                        // 如果是超时错误，显示更友好的提示（仅在当前切换未被取代时写入）
                        if (isStillCurrentVrmSwitch() && error.message && error.message.includes('Timeout')) {
                            showStatus(t('live2d.vrmModuleTimeout', 'VRM 模块加载超时，请刷新页面重试'), 5000, 'error');
                        }
                        throw error;
                    }

                    if (!isStillCurrentVrmSwitch()) {
                        return false;
                    }

                    if (typeof window.VRMManager === 'undefined') {
                        throw new Error('VRM 模块加载超时或失败，请检查网络并刷新。');
                    }

                    // 创建或复用实例
                    vrmManager = window.vrmManager || new window.VRMManager();
                    window.vrmManager = vrmManager;
                } catch (error) {
                    if (switchGeneration !== modelDisplaySwitchGeneration || (typeof options.isStale === 'function' && options.isStale())) {
                        return false;
                    }
                    console.error('VRM 管理器创建失败:', error);
                    const errMsg = (error && typeof error.message === 'string') ? error.message : String(error ?? 'Unknown error');
                    showStatus(t('live2d.vrmInitFailed', `VRM 管理器创建失败: ${errMsg}`, { error: errMsg }), 0, 'error');
                    return 'init-failed';
                }
            }

            // 2. 确保容器内有 Canvas（移到 if 块外部，每次切换都会检查）
            try {
                const container = document.getElementById('vrm-container');
                if (container && !container.querySelector('canvas')) {
                    const canvas = document.createElement('canvas');
                    canvas.id = 'vrm-canvas';
                    container.appendChild(canvas);
                }

                // 3. 检查并初始化 Three.js 场景（移到 if 块外部，每次切换都会检查）
                if (!vrmManager.scene || !vrmManager.camera || !vrmManager.renderer) {
                    console.log('[模型管理] VRM 场景未完全初始化，正在初始化...');
                    // 获取已保存的光照配置，避免用错误的默认值初始化场景
                    let savedLightingConfig = null;
                    try {
                        const _lanlanName = await getLanlanName();
                        if (_lanlanName) {
                            const _charData = await RequestHelper.fetchJson('/api/characters');
                            savedLightingConfig = _charData['猫娘']?.[_lanlanName]?.lighting || null;
                        }
                    } catch (e) {
                        console.warn('[模型管理] 获取光照配置失败，使用默认值:', e);
                    }
                    await vrmManager.initThreeJS('vrm-canvas', 'vrm-container', savedLightingConfig);
                    // 再次验证初始化是否成功
                    if (!vrmManager.scene || !vrmManager.camera || !vrmManager.renderer) {
                        throw new Error('场景初始化后仍缺少必要组件');
                    }
                    // 同步光照值到 UI 滑块
                    if (savedLightingConfig) {
                        applyLightingValues(savedLightingConfig);
                    }
                    console.log('[模型管理] VRM 场景初始化成功');
                    showStatus(t('live2d.vrmInitialized', 'VRM 管理器初始化成功'));
                }
                // 【修复】对称恢复：从 MMD 子类型切回 VRM 时，MMD 分支会把 canvas 隐藏并
                // 暂停渲染循环。若场景已初始化则 initThreeJS 不会被调用，需要在此显式
                // 恢复 canvas 可见性并重启渲染循环，避免预览空白或卡在旧帧。
                if (vrmManager && vrmManager.renderer && vrmManager.renderer.domElement) {
                    vrmManager.renderer.domElement.style.display = 'block';
                }
                if (vrmManager && typeof vrmManager.resumeRendering === 'function') {
                    try { vrmManager.resumeRendering(); } catch (_) { /* ignore */ }
                }
            } catch (error) {
                console.error('VRM 场景初始化失败:', error);
                const errMsg = (error && typeof error.message === 'string') ? error.message : String(error ?? 'Unknown error');
                showStatus(t('live2d.vrmInitFailed', `VRM 场景初始化失败: ${errMsg}`, { error: errMsg }));
            }
            } else {
                // MMD 子类型：暂停 VRM 渲染循环，避免后台仍然绘制已缓存的 VRM 模型
                // （即使容器 display:none，某些浏览器在过渡/重排时仍可能短暂显示 canvas）
                //
                // 【修复 MMD→VRM 切换闪现】额外把当前 VRM 模型节点隐藏：
                // 仅靠 pauseRendering + canvas display:none 不足以覆盖从 MMD 切回 VRM 的缝隙。
                // 切回 VRM 时，switchModelDisplay 的 VRM 分支会显式 resumeRendering +
                // 显示 canvas（见上方"对称恢复"），而真正替换模型的 vrmManager.loadModel
                // 要等到 switchModelDisplay 之后才被 vrmModelSelect handler 调用。
                // 期间 loadLive3DModels / loadIdleAnimationOptions / restoreVrmIdleAnimation
                // 等多处 await 都会让浏览器绘制若干帧，此时旧 sister1.0 仍留在 scene 中
                // 就会被画出来。把 scene.visible 置 false 后，即便 canvas 可见也画不出内容
                // （renderer 使用 alpha:true，画面为透明）；新模型加载时 disposeVRM 会清掉
                // 旧节点，新节点走自己的 visible=false → fadeIn 流水线，不受影响。
                if (vrmManager && vrmManager.currentModel &&
                    vrmManager.currentModel.vrm && vrmManager.currentModel.vrm.scene) {
                    vrmManager.currentModel.vrm.scene.visible = false;
                }
                if (vrmManager && typeof vrmManager.pauseRendering === 'function') {
                    try { vrmManager.pauseRendering(); } catch (_) { /* ignore */ }
                }
                // 【修复】清除 VRM canvas 缓存帧，防止 canvas 内容在容器短暂可见时被绘制
                if (vrmManager && vrmManager.renderer) {
                    try { vrmManager.renderer.clear(); } catch (_) { /* ignore */ }
                }
                if (vrmManager && vrmManager.renderer && vrmManager.renderer.domElement) {
                    vrmManager.renderer.domElement.style.display = 'none';
                }
            }

            // 加载模型列表
            if (type === 'live3d') {
                // Live3D 模式：加载合并的 VRM+MMD 模型列表
                try {
                    await loadLive3DModels();
                } catch (error) {
                    console.error('加载Live3D模型列表失败:', error);
                }
                // MMD 模型选择器隐藏（已合并到 VRM 选择器中）
                const mmdModelGroup = document.getElementById('mmd-model-group');
                if (mmdModelGroup) mmdModelGroup.style.display = 'none';

                // ===== VRM/MMD 子类型控件分离 =====
                const effectiveSubType = currentLive3dSubType || 'vrm';
                const vrmSettingsSection = document.getElementById('vrm-settings-section');
                const mmdSettingsSection = document.getElementById('mmd-settings-section');

                if (effectiveSubType === 'mmd') {
                    // MMD 子类型：显示 MMD 专属控件，隐藏 VRM 专属控件
                    if (vrmSettingsSection) vrmSettingsSection.style.display = 'none';
                    if (mmdSettingsSection) mmdSettingsSection.style.display = 'block';
                    // MMD 动画选择器显示
                    const mmdAnimationGroup = document.getElementById('mmd-animation-group');
                    if (mmdAnimationGroup) mmdAnimationGroup.style.display = 'flex';
                    // MMD 动画上传/删除按钮显示
                    const mmdAnimationActionsGroup = document.getElementById('mmd-animation-actions-group');
                    if (mmdAnimationActionsGroup) mmdAnimationActionsGroup.style.display = 'flex';
                    // MMD 待机动作选择器显示
                    const mmdIdleAnimGroup = document.getElementById('mmd-idle-animation-group');
                    if (mmdIdleAnimGroup) mmdIdleAnimGroup.style.display = 'block';
                    try {
                        await loadMMDAnimations();
                    } catch (error) {
                        console.error('加载MMD动画列表失败:', error);
                    }
                    try {
                        await loadMmdIdleAnimationOptions();
                    } catch (error) {
                        console.error('加载MMD待机动作选项失败:', error);
                    }
                    try {
                        await restoreMmdIdleAnimation();
                    } catch (error) {
                        console.error('恢复MMD待机动作失败:', error);
                    }
                    try {
                        await loadMmdSettingsFromServer();
                    } catch (error) {
                        console.error('加载MMD服务器设置失败:', error);
                    }
                    // 隐藏 VRM 专属控件
                    const vrmLightingGroup = document.getElementById('vrm-lighting-group');
                    if (vrmLightingGroup) vrmLightingGroup.style.display = 'none';
                    const vrmIdleAnimGroup = document.getElementById('vrm-idle-animation-group');
                    if (vrmIdleAnimGroup) vrmIdleAnimGroup.style.display = 'none';
                    if (vrmAnimationGroup) vrmAnimationGroup.style.display = 'none';
                    if (vrmExpressionGroup) vrmExpressionGroup.style.display = 'none';
                } else {
                    // VRM 子类型：显示 VRM 专属控件，隐藏 MMD 专属控件
                    if (vrmSettingsSection) vrmSettingsSection.style.display = 'block';
                    if (mmdSettingsSection) mmdSettingsSection.style.display = 'none';
                    // 停止 MMD 动画播放
                    if (window.mmdManager) {
                        window.mmdManager.stopAnimation();
                    }
                    isMmdAnimationPlaying = false;
                    isMmdIdlePlaying = false;
                    updateMMDAnimationPlayButtonIcon();
                    if (playMmdAnimationBtn) playMmdAnimationBtn.disabled = true;
                    // 隐藏 MMD 动画选择器
                    const mmdAnimationGroup = document.getElementById('mmd-animation-group');
                    if (mmdAnimationGroup) mmdAnimationGroup.style.display = 'none';
                    // 隐藏 MMD 动画上传/删除按钮
                    const mmdAnimationActionsGroup = document.getElementById('mmd-animation-actions-group');
                    if (mmdAnimationActionsGroup) mmdAnimationActionsGroup.style.display = 'none';
                    // 隐藏 MMD 待机动作选择器
                    const mmdIdleAnimGroup = document.getElementById('mmd-idle-animation-group');
                    if (mmdIdleAnimGroup) mmdIdleAnimGroup.style.display = 'none';
                    // 显示 VRM 专属控件（已在上方设置）
                }
            }
        }

        // 链有效性通过返回值传给调用方：角色配置加载（loadCurrentCharacterModel）
        // 等调用方在自己的 await 返回后可能已「切走又切回并选了新模型」，届时类型
        // 复查无法识别过期（仍是 pngtuber），调用方必须据此决定是否继续发起预览，
        // 否则旧链会拿角色模型去领更新的预览世代号、反向覆盖用户的新选择。
        // 调用方注入的 isStale（手动选择世代号）一并计入。
        return switchGeneration === modelDisplaySwitchGeneration
            && !(typeof options.isStale === 'function' && options.isStale());
        } finally {
            _dispatchTutorialEvent();
        }
    }

    // 模型类型选择事件
    let modelTypeChangeHandler = null;
    if (modelTypeSelect) {
        modelTypeChangeHandler = async (e) => {
            const type = e.target.value;

            // 关键修复：自定义下拉会手动 dispatch change，即使值未变也会触发。
            // 避免重复执行 switchModelDisplay() 导致 Live2D 画布/PIXI 被重置，也避免误伤已提交且加载中的切换。
            if (type === currentModelType) {
                pendingVoiceCheckSeq++;
                if (modelTypeManager) {
                    modelTypeManager.updateButtonText();
                }
                syncModelTypeTabs(currentModelType);
                return;
            }

            const voiceCheckSeq = ++pendingVoiceCheckSeq;

            // 保存请求期间保持原模型上下文，避免切换后的状态被旧请求覆盖。
            if (savingInProgress) {
                e.target.value = currentModelType;
                if (modelTypeManager) {
                    modelTypeManager.updateButtonText();
                }
                restoreModelTypeTabSelection();
                return;
            }

            // 检查语音模式状态（用 voiceCheckSeq 防止早发晚到的异步检查覆盖更新的选择）
            const voiceStatus = await checkVoiceModeStatus();
            if (voiceCheckSeq !== pendingVoiceCheckSeq) {
                return;
            }
            if (savingInProgress) {
                e.target.value = currentModelType;
                if (modelTypeManager) {
                    modelTypeManager.updateButtonText();
                }
                restoreModelTypeTabSelection();
                return;
            }
            if (voiceStatus.isCurrent && voiceStatus.isVoiceMode) {
                showStatus(t('live2d.cannotChangeModelInVoiceMode', '语音模式下无法切换模型类型，请先停止语音对话'), 3000, 'warning');
                // 恢复之前的选择与活动标签/焦点
                e.target.value = currentModelType;
                if (modelTypeManager) {
                    modelTypeManager.updateButtonText();
                }
                restoreModelTypeTabSelection();
                return;
            }

            // 通过语音检查、正式提交切换后才递增已提交切换序号
            const committedSeq = ++committedModelSwitchSeq;

            // 切换时恢复 live3d 子类型（如有保存）
            const restoredSubType = (type === 'live3d') ? (localStorage.getItem('live3dSubType') || '') : '';
            const switchOutcome = await switchModelDisplay(type, restoredSubType, {
                isStale: () => committedSeq !== committedModelSwitchSeq
            });
            // 仅在切换已被更新请求取代（false）时退出；类别已提交但模块初始化失败（'init-failed'）时
            // 保留已提交的类别变更脏标记与既有配置模型匹配流程。
            if (switchOutcome === false || committedSeq !== committedModelSwitchSeq) {
                return;
            }

            // 模型类型本身也是角色模型配置的一部分。切换到 PNGTuber（或从
            // PNGTuber 切走）后，即使自动选中的模型与下拉框当前值相同，仍需
            // 允许用户保存，并让保存成功后的卡面处理流程感知这次变更。
            window.hasUnsavedChanges = true;
            if (savePositionBtn) savePositionBtn.disabled = false;
            markModelChangedForCardFacePrompt();

            // 从 VRM 切回 Live2D 时，确保当前 Live2D 模型会被加载出来
            //（switchModelDisplay 会重建 PIXI，但不会自动触发 model-select 的 change）
            if (type === 'live2d') {
                try {
                    const preferred = window.wardrobePreferredOption?.(type);
                    if (preferred && !preferred.selected) {
                        modelSelect.selectedIndex = preferred.index;
                        dispatchModelManagerChange(modelSelect);
                        return;
                    }
                    const hasModelLoaded = !!(window.live2dManager && window.live2dManager.currentModel);
                    if (!hasModelLoaded && modelSelect) {
                        // 优先使用当前下拉框选中项；没有则选择第一个可用模型
                        let modelName = modelSelect.value;
                        if (!modelName && modelSelect.options && modelSelect.options.length > 0) {
                            modelName = modelSelect.options[0].value;
                            modelSelect.value = modelName;
                        }

                        if (modelName) {
                            // 触发 change 事件，让 change 事件处理程序统一处理加载逻辑
                            // 这样 currentModelInfo 也会被正确更新
                            dispatchModelManagerChange(modelSelect);
                        }
                    }

                    // 【关键修复】延迟双重保险：确保 PIXI ticker 在模型加载后启动
                    // 由于 modelSelect 的 change 事件是异步的，模型可能还没有完全加载
                    // 使用延迟来确保 ticker 一定在运行
                    setTimeout(() => {
                        if (window.live2dManager?.pixi_app?.ticker) {
                            window.live2dManager.pixi_app.ticker.start();
                            console.log('[模型管理] Live2D ticker 延迟启动（从VRM切回的双重保险）');
                        }
                    }, 500);
                } catch (autoLoadError) {
                    console.warn('[模型管理] 切回 Live2D 自动加载模型失败:', autoLoadError);
                }
            }
            // 切换到 Live3D 模式时，在合并列表中查找当前角色配置的模型
            else if (type === 'live3d') {
                try {
                    let matched = false;
                    const lanlanName = await getLanlanName();
                    if (lanlanName) {
                        const charactersData = await RequestHelper.fetchJson('/api/characters');
                        const catgirlConfig = charactersData['猫娘']?.[lanlanName];
                        if (vrmModelSelect) {
                            // 使用 live3d_sub_type 决定优先匹配哪种模型；新用户无配置时沿用当前入口子类型。
                            const activeSubType = String(
                                catgirlConfig?._reserved?.avatar?.live3d_sub_type
                                || catgirlConfig?.live3d_sub_type
                                || currentLive3dSubType
                                || ''
                            ).toLowerCase();

                            const _mmdPathSwitch = catgirlConfig?._reserved?.avatar?.mmd?.model_path
                                || (catgirlConfig && catgirlConfig.mmd
                                    ? (typeof catgirlConfig.mmd === 'string' ? catgirlConfig.mmd : catgirlConfig.mmd.model_path)
                                    : '');
                            const _vrmPathSwitch = catgirlConfig?._reserved?.avatar?.vrm?.model_path || catgirlConfig?.vrm || '';

                            // 根据 live3d_sub_type 决定优先匹配顺序
                            const tryMatchMmd = () => {
                                if (!_mmdPathSwitch) return false;
                                const matchedOption = ModelPathHelper.findMmdOption(vrmModelSelect.options, _mmdPathSwitch);
                                if (matchedOption) {
                                    vrmModelSelect.value = matchedOption.value;
                                    dispatchModelManagerChange(vrmModelSelect);
                                    return true;
                                }
                                return false;
                            };

                            const tryMatchVrm = () => {
                                if (!_vrmPathSwitch) return false;
                                const vrmPath = _vrmPathSwitch;
                                const matchedOption = ModelPathHelper.findVrmOption(vrmModelSelect.options, vrmPath);
                                if (matchedOption) {
                                    vrmModelSelect.value = matchedOption.value;
                                    dispatchModelManagerChange(vrmModelSelect);
                                    return true;
                                }
                                return false;
                            };

                            if (activeSubType === 'mmd') {
                                matched = tryMatchMmd() || tryMatchVrm();
                            } else {
                                // vrm 优先（包括 activeSubType 为空的情况）
                                matched = tryMatchVrm() || tryMatchMmd();
                            }
                        }
                    }
                    if (!matched) {
                        const preferred = window.wardrobePreferredOption?.(type);
                        if (preferred) {
                            vrmModelSelect.selectedIndex = preferred.index;
                            dispatchModelManagerChange(vrmModelSelect);
                        } else selectDefaultLive3DModel();
                    }
                } catch (autoLoadError) {
                    console.warn('[模型管理] 切到 Live3D 自动加载模型失败:', autoLoadError);
                }
            }
        };
        modelTypeSelect.addEventListener('change', modelTypeChangeHandler);
    }

    // 加载 VRM 模型列表
    async function loadVRMModels() {
        try {
            showStatus(t('live2d.loading', '正在加载模型列表...'));

            // 使用助手代替 fetch
            const data = await RequestHelper.fetchJson('/api/model/vrm/models');

            const models = (data.success && Array.isArray(data.models)) ? data.models : [];
            if (!vrmModelSelect) return;

            if (models.length > 0) {
                // 与 Live2D 一致，不添加默认的"选择模型"选项
                vrmModelSelect.innerHTML = '';
                models.forEach(model => {
                    const option = document.createElement('option');

                    // 使用 ModelPathHelper 提取有效的 VRM 路径
                    const { path: modelPath, isValid, filename } = ModelPathHelper.extractVrmPath(model);

                    // 如果无效，跳过该模型
                    if (!isValid || !modelPath) {
                        console.warn('[模型管理] 跳过无效的 VRM 模型:', model);
                        return;
                    }

                    // URL is for loading; data-path preserves the raw configuration reference.
                    const validPath = ModelPathHelper.normalizeModelPath(modelPath, 'model');

                    option.value = validPath;
                    option.setAttribute('data-path', ModelPathHelper.normalizeModelPath(model.path || modelPath, 'model'));
                    if (filename) {
                        option.setAttribute('data-filename', filename);
                    }
                    if (model.item_id) {
                        option.dataset.itemId = model.item_id;
                    }
                    // The package label is display-only; value/data-path/item_id stay native.
                    option.textContent = (model.model_workshop?.install_id && model.display_name) || model.name || filename || validPath;
                    vrmModelSelect.appendChild(option);
                });
                vrmModelSelect.disabled = false;
                if (vrmModelSelectBtn) {
                    vrmModelSelectBtn.disabled = false;
                }
                // 不自动选择模型，让用户手动选择
                updateVRMModelDropdown();
                updateVRMModelSelectButtonText();
                showStatus(t('live2d.vrmModelListLoaded', 'VRM 模型列表加载成功'), 2000);
            } else {
                vrmModelSelect.innerHTML = `<option value="">${t('live2d.noVRMModelsFound', '未找到可用 VRM 模型')}</option>`;
                updateVRMModelDropdown();
                updateVRMModelSelectButtonText();
            }
        } catch (error) {
            console.error('加载 VRM 模型列表失败:', error);
            vrmModelSelect.innerHTML = `<option value="">${t('live2d.loadFailed', '加载失败')}</option>`;
            updateVRMModelDropdown();
            updateVRMModelSelectButtonText();
            showStatus(t('live2d.loadError', `错误: ${error.message}`, { error: error.message }), 5000);
        }
    }

    // 更新VRM模型下拉菜单
    function updateVRMModelDropdown() {
        if (!vrmModelDropdown || !vrmModelSelect) return;
        vrmModelDropdown.innerHTML = '';
        const selectedOption = vrmModelSelect.options[vrmModelSelect.selectedIndex] || null;
        const options = Array.from(vrmModelSelect.options);
        options.forEach((option, optionIndex) => {
            // 跳过空值选项（"选择模型"）
            if (!option.value) return;

            const isSelected = option === selectedOption;
            const item = document.createElement('div');
            item.className = 'dropdown-item';
            item.dataset.value = option.value;
            item.dataset.optionIndex = String(optionIndex);
            item.setAttribute('role', 'option');
            item.setAttribute('aria-selected', isSelected ? 'true' : 'false');
            item.tabIndex = isSelected ? 0 : -1;

            // Steam 徽章放在最前面
            if (option.dataset.itemId) {
                const steamBadge = document.createElement('span');
                steamBadge.className = 'steam-badge';
                steamBadge.textContent = 'Steam';
                item.appendChild(steamBadge);
            }

            // 添加 VRM/MMD 子类型徽章
            const subType = option.getAttribute('data-sub-type');
            if (subType === 'vrm') {
                const badge = document.createElement('span');
                badge.className = 'vrm-badge';
                badge.textContent = 'VRM';
                item.appendChild(badge);
            } else if (subType === 'mmd') {
                const badge = document.createElement('span');
                badge.className = 'mmd-badge';
                badge.textContent = 'MMD';
                item.appendChild(badge);
            }

            const textSpan = document.createElement('span');
            textSpan.className = 'dropdown-item-text';
            const text = option.textContent || option.value || '';
            textSpan.textContent = text;
            textSpan.setAttribute('data-text', text);
            item.appendChild(textSpan);

            item.addEventListener('click', (e) => {
                e.stopPropagation();
                vrmModelSelect.selectedIndex = optionIndex;
                vrmModelSelect.dispatchEvent(new Event('change', { bubbles: true }));
                vrmModelDropdown.style.display = 'none';
                vrmModelSelectBtn?.parentElement?.classList.remove('is-open');
                vrmModelSelectBtn?.setAttribute('aria-expanded', 'false');
                vrmModelSelectBtn?.focus?.({ preventScroll: true });
            });
            vrmModelDropdown.appendChild(item);
        });
    }

    // 更新VRM模型选择器按钮文字
    function updateVRMModelSelectButtonText() {
        if (vrmModelManager) {
            vrmModelManager.updateButtonText();
        }
    }

    window.refreshOptionalPNGTuberDropdown = () => {
        if(currentModelType !== 'pngtuber' || !live2dModelManager)return;
        const options=Array.from(modelSelect.options).filter(option=>!live2dModelManager.config.shouldSkipOption(option));
        const items=Array.from(live2dModelDropdown.querySelectorAll('.dropdown-item'));
        if(items.length===options.length && items.every((item,i)=>item.dataset.value===options[i].value)) {
            items.forEach((item,i)=>{const label=item.querySelector('.dropdown-item-text');if(label){label.textContent=options[i].textContent;label.setAttribute('data-text',label.textContent);}});
        } else updateLive2DModelDropdown();
        updateLive2DModelSelectButtonText();
    };

    window.addEventListener('pngtuber-optional-installed', async event => {
        let confirmed = false;
        try {
        if (currentModelType !== 'pngtuber') { confirmed = 'deferred'; return; }
        const previous = modelSelect?.value;
        const previousOption = modelSelect?.options[modelSelect.selectedIndex];
        const previousOptionalId = previousOption?.dataset?.optionalId;
        const previewNewInstall = previousOption?.dataset?.optionalUnavailable === 'true'
            && event?.detail?.modelId === previousOptionalId;
        const selection = userModelSelectionGeneration;
        const display = modelDisplaySwitchGeneration;
        const isStale = () => currentModelType !== 'pngtuber' || display !== modelDisplaySwitchGeneration;
        let ready = false;
        for (let attempt = 0; attempt < 3 && !isStale(); attempt++) {
            let failed = false;
            if (await loadPNGTuberModels({ isStale, preserveSelection: true, onError: () => { failed = true; } }) === true) { ready = true; break; }
            // A superseded request is not a network failure and must never retry over its winner.
            if (!failed) { ready = await waitForLatestPNGTuberModelList(isStale); break; }
            const retrySequence = pngtuberModelListSequence;
            if (attempt < 2 && !isStale()) await new Promise(resolve => setTimeout(resolve, 500 * (attempt + 1)));
            if (retrySequence !== pngtuberModelListSequence) { ready = await waitForLatestPNGTuberModelList(isStale); break; }
        }
        if (ready && !isStale() && selection === userModelSelectionGeneration) {
            const options=Array.from(modelSelect?.options || []);
            const restore=options.find(option=>option.value===previous) || options.find(option=>previousOptionalId && option.dataset.optionalId===previousOptionalId);
            if(restore)modelSelect.value=restore.value;
            updateLive2DModelDropdown();
            updateLive2DModelSelectButtonText();
            if (previewNewInstall && previousOptionalId && restore?.dataset.optionalId === previousOptionalId
                && restore.dataset.optionalUnavailable !== 'true') {
                await loadSelectedPNGTuberOption(restore, { markDirty: true });
            }
        }
        confirmed = isStale() ? 'deferred' : ready && Array.from(modelSelect?.options || []).some(option=>
            option.dataset?.optionalId === event?.detail?.modelId && option.dataset?.optionalUnavailable === 'false');
        } finally { event?.detail?.complete?.(confirmed); }
    });
    window.pngtuberOptionalInstallReady = true;
    window.dispatchEvent(new CustomEvent('pngtuber-optional-ready'));

    async function loadPNGTuberModels(options = {}) {
        // 过期判定统一在加载器内做，覆盖所有调用方（切换链传 isStale；上传后/删除后
        // 的刷新不传参，也至少受类型复查保护）：本加载器直接改写共享的 modelSelect/
        // 按钮/下拉，过期的列表返回不得把其他类型视图的下拉换成 PNGTuber 选项，
        // fetch 失败路径同理。
        const sequence = ++pngtuberModelListSequence;
        const isStale = () => sequence !== pngtuberModelListSequence
            || currentModelType !== 'pngtuber'
            || (typeof options.isStale === 'function' && options.isStale());
        let supersede;
        const changed = new Promise(resolve => { supersede = resolve; });
        const previous = pngtuberModelListJob;
        const job = { changed, supersede, result: null };
        pngtuberModelListJob = job;
        job.result = (async () => {
            try {
                const data = await RequestHelper.fetchJson('/api/model/pngtuber/models');
                if (isStale()) return false;
                const models = (data.success && Array.isArray(data.models)) ? data.models : [];
                if (!modelSelect) return;
                const selectedValue = modelSelect.value;
                const selectedUrl = modelSelect.options[modelSelect.selectedIndex]?.getAttribute?.('data-url');
                const selectedId = modelSelect.options[modelSelect.selectedIndex]?.dataset?.optionalId;

                if (models.length > 0) {
                    modelSelect.innerHTML = '';
                    models.forEach(model => {
                        const option = document.createElement('option');
                        const legacyValue = model.folder || model.name || model.url;
                        const sharedValue = models.some(other => other !== model && (other.folder || other.name || other.url) === legacyValue);
                        option.value = sharedValue ? model.url || `${model.location || 'user'}:${legacyValue}` : legacyValue;
                        const name = model.name || model.folder || option.value;
                        const hasUserVariant = model.location === 'builtin' && models.some(other =>
                            other.location === 'user' && (other.name || other.folder || other.url) === name);
                        if (hasUserVariant) option.dataset.builtinVariantName = name;
                        option.textContent = hasUserVariant
                            ? t('live2d.pngtuberDownload.builtinVariant', '{{name}}（内置版）', { name }) : name;
                        option.setAttribute('data-model-type', 'pngtuber');
                        option.setAttribute('data-folder', model.folder || '');
                        option.setAttribute('data-location', model.location || '');
                        option.setAttribute('data-url', model.url || '');
                        option.setAttribute('data-pngtuber', JSON.stringify(model.pngtuber || {}));
                        modelSelect.appendChild(option);
                    });
                    modelSelect.disabled = false;
                    if (live2dModelSelectBtn) live2dModelSelectBtn.disabled = false;
                } else {
                    modelSelect.innerHTML = '<option value="">未找到PNGTuber模型</option>';
                }
                updateLive2DModelDropdown();
                window.pngtuberOptionalSelector?.syncOptions({ notifyChange: false, acknowledgeLoaded: true });
                if (options.preserveSelection) {
                    const current = Array.from(modelSelect.options).find(option => selectedUrl && option.getAttribute('data-url') === selectedUrl)
                        || Array.from(modelSelect.options).find(option => option.value === selectedValue)
                        || Array.from(modelSelect.options).find(option => selectedId && option.dataset.optionalId === selectedId);
                    if (current) modelSelect.value = current.value;
                }
                updateLive2DModelSelectButtonText();
                return true;
            } catch (error) {
                if (isStale()) return false;
                options.onError?.();
                console.error('加载 PNGTuber 模型列表失败:', error);
                if (modelSelect && !options.preserveSelection) {
                    modelSelect.innerHTML = `<option value="">${t('live2d.loadFailed', '加载失败')}</option>`;
                }
                updateLive2DModelDropdown();
                updateLive2DModelSelectButtonText();
                showStatus(t('live2d.loadError', `错误: ${error.message}`, { error: error.message }), 5000);
                return null; // Network failure permits upload's direct-config preview; false means stale.
            }
        })();
        previous?.supersede();
        // Let supersession release callers even when an obsolete response body hangs.
        const result = await Promise.race([job.result, job.changed]);
        return job === pngtuberModelListJob ? result : false;
    }

    async function waitForLatestPNGTuberModelList(isStale) {
        let job = pngtuberModelListJob;
        while (job) {
            if (isStale()) return false;
            // A new request wakes the switch even if the superseded fetch hangs.
            const ready = await Promise.race([job.result, job.changed]);
            if (isStale()) return false;
            if (job !== pngtuberModelListJob) {
                job = pngtuberModelListJob;
                continue;
            }
            return ready === true;
        }
        return false;
    }

    function clearPNGTuberPreviewControls() {
        if (pngtuberTalkPreviewTimer) {
            clearTimeout(pngtuberTalkPreviewTimer);
            pngtuberTalkPreviewTimer = null;
        }
        if (window.pngtuberManager && typeof window.pngtuberManager.setSpeaking === 'function') {
            try { window.pngtuberManager.setSpeaking(false); } catch (_) { /* ignore */ }
        }
        if (pngtuberTalkPreviewBtn) {
            pngtuberTalkPreviewBtn.disabled = false;
            pngtuberTalkPreviewBtn.classList.remove('active');
            updatePNGTuberTalkPreviewButtonText();
        }
        if (pngtuberStatePreviewSelect) {
            pngtuberStatePreviewSelect.innerHTML = `<option value="">${t('live2d.pngtuberStatePreview', '状态预览')}</option>`;
            pngtuberStatePreviewSelect.value = '';
        }
        if (pngtuberStatePreviewManager) {
            pngtuberStatePreviewManager.updateDropdown();
            updatePNGTuberStatePreviewButtonText();
        }
        if (pngtuberStatePreviewSection) {
            pngtuberStatePreviewSection.style.display = 'none';
        }
        if (pngtuberPreviewGroup) {
            pngtuberPreviewGroup.style.display = 'none';
        }
    }

    function updatePNGTuberStatePreviewButtonText() {
        if (!pngtuberStatePreviewSelectBtn) return;
        let textSpan = document.getElementById('pngtuber-state-preview-select-text');
        if (!textSpan) {
            textSpan = pngtuberStatePreviewSelectBtn.querySelector('span');
        }
        if (!textSpan) return;
        textSpan.textContent = '状态预览';
        textSpan.setAttribute('data-text', '状态预览');
    }

    async function fetchPNGTuberLayeredMetadata(pngtuberConfig) {
        const metadataUrl = pngtuberConfig && typeof pngtuberConfig.layered_metadata === 'string'
            ? pngtuberConfig.layered_metadata.trim()
            : '';
        if (!metadataUrl) return null;
        try {
            const response = await fetch(metadataUrl, { cache: 'no-store' });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            return await response.json();
        } catch (error) {
            console.warn('[PNGTuber] 读取分层 metadata 失败:', error);
            return null;
        }
    }

    function getPNGTuberStateLabels(metadata) {
        if (!metadata || typeof metadata !== 'object') return [];
        const settingsStates = metadata.settings && Array.isArray(metadata.settings.states)
            ? metadata.settings.states
            : [];
        const directStates = Array.isArray(metadata.states) ? metadata.states : [];
        const sourceStates = settingsStates.length > 0 ? settingsStates : directStates;
        const stateCount = Number(metadata.state_count || metadata.stateCount || sourceStates.length || 0);
        const count = Number.isFinite(stateCount) ? Math.max(0, Math.floor(stateCount)) : 0;
        if (count <= 1) return [];

        return Array.from({ length: count }, (_, index) => {
            const state = sourceStates[index] || {};
            const name = state.name || state.label || state.display_name || state.displayName;
            return name ? String(name) : `状态 ${index + 1}`;
        });
    }

    function renderPNGTuberStatePreviewDropdown(metadata) {
        if (!pngtuberStatePreviewSelect || !pngtuberStatePreviewSection) return;
        pngtuberStatePreviewSelect.innerHTML = `<option value="">${t('live2d.pngtuberStatePreview', '状态预览')}</option>`;
        pngtuberStatePreviewSelect.value = '';
        const labels = getPNGTuberStateLabels(metadata);
        if (labels.length === 0) {
            pngtuberStatePreviewSection.style.display = 'none';
            if (pngtuberStatePreviewManager) {
                pngtuberStatePreviewManager.updateDropdown();
                updatePNGTuberStatePreviewButtonText();
            }
            return;
        }

        labels.forEach((label, index) => {
            const option = document.createElement('option');
            option.value = String(index + 1);
            option.textContent = label;
            option.dataset.stateNumber = String(index + 1);
            pngtuberStatePreviewSelect.appendChild(option);
        });
        pngtuberStatePreviewSection.style.display = 'flex';
        if (pngtuberStatePreviewSelectBtn) pngtuberStatePreviewSelectBtn.disabled = false;
        if (pngtuberStatePreviewManager) {
            pngtuberStatePreviewManager.updateDropdown();
            updatePNGTuberStatePreviewButtonText();
        }
    }

    async function loadPNGTuberPreviewControls(pngtuberConfig, generation = pngtuberPreviewGeneration) {
        clearPNGTuberPreviewControls();
        if (currentModelType !== 'pngtuber' || !pngtuberPreviewGroup) return;
        pngtuberPreviewGroup.style.display = 'flex';
        if (pngtuberBasicPreviewSection) pngtuberBasicPreviewSection.style.display = 'flex';
        if (pngtuberTalkPreviewBtn) {
            pngtuberTalkPreviewBtn.disabled = false;
            updatePNGTuberTalkPreviewButtonText();
        }

        const metadata = await fetchPNGTuberLayeredMetadata(pngtuberConfig || {});
        if (currentModelType !== 'pngtuber') return;
        // fetch 期间也可能被更新的预览取代：旧 metadata 不再渲染状态下拉，
        // 避免画面上是新模型、状态预览却是旧模型的状态列表。
        if (generation !== pngtuberPreviewGeneration) return;
        renderPNGTuberStatePreviewDropdown(metadata);
    }

    if (pngtuberTalkPreviewBtn) {
        pngtuberTalkPreviewBtn.addEventListener('click', () => {
            if (!window.pngtuberManager || typeof window.pngtuberManager.setSpeaking !== 'function') {
                showStatus('PNGTuber 模型尚未加载', 2000);
                return;
            }
            if (pngtuberTalkPreviewTimer) clearTimeout(pngtuberTalkPreviewTimer);
            pngtuberTalkPreviewBtn.disabled = true;
            pngtuberTalkPreviewBtn.classList.add('active');
            window.pngtuberManager.setSpeaking(true);
            pngtuberTalkPreviewTimer = setTimeout(() => {
                pngtuberTalkPreviewTimer = null;
                if (window.pngtuberManager && typeof window.pngtuberManager.setSpeaking === 'function') {
                    window.pngtuberManager.setSpeaking(false);
                }
                pngtuberTalkPreviewBtn.disabled = false;
                pngtuberTalkPreviewBtn.classList.remove('active');
            }, 1800);
        });
    }

    if (pngtuberStatePreviewSelect) {
        pngtuberStatePreviewSelect.addEventListener('change', () => {
            const stateNumber = Number(pngtuberStatePreviewSelect.value || 0);
            if (!stateNumber) return;
            if (typeof window.playPNGTuberAnimation === 'function') {
                window.playPNGTuberAnimation(stateNumber);
            }
            updatePNGTuberStatePreviewButtonText();
        });
    }

    window.addEventListener('pngtuber-layered-state-changed', (event) => {
        if (!pngtuberStatePreviewSelect) return;
        const detail = event.detail || {};
        const stateNumber = Number(detail.stateNumber || detail.state_number || (Number.isFinite(detail.index) ? detail.index + 1 : 0));
        if (!stateNumber) return;
        const nextValue = String(stateNumber);
        if (pngtuberStatePreviewSelect.value !== nextValue) {
            pngtuberStatePreviewSelect.value = nextValue;
        }
        updatePNGTuberStatePreviewButtonText();
    });

    // VRM模型选择按钮点击事件已由 DropdownManager 处理

    // VRM 模型选择事件
    let vrmSelectionLoad = null;
    // A pending voice check cannot revoke initialization owned by an admitted load.
    let vrmAdmittedSelectionLoad = null;
    // Selection, editor recovery and upload probes share two unfinished slots;
    // superseded work keeps its
    // slot until it settles because the underlying parser cannot be aborted.
    const vrmSelectionLoads = new Set();
    let vrmSelectionLoadsDisposed = false;
    function disposeVrmSelectionLoads(event) {
        // A cached document is frozen and may resume with the same bounded jobs.
        if (event?.persisted) return;
        vrmSelectionLoadsDisposed = true;
        vrmSelectionLoad = null;
        vrmAdmittedSelectionLoad = null;
        vrmSelectionLoads.clear();
        vrmModelSelect?.removeEventListener('change', loadSelectedVrmModel);
        window.removeEventListener('pagehide', disposeVrmSelectionLoads);
    }
    window.addEventListener('pagehide', disposeVrmSelectionLoads);
    async function loadSelectedVrmModel(e, previousValue = vrmAdmittedSelectionLoad?.modelUrl || currentModelInfo?.url || vrmManager?.currentModel?.url || '') {
        if (vrmSelectionLoadsDisposed) return {
            error: t('vrmEmotionManager.sourceUnavailable', '请从模型管理窗口打开此页面，并保持该窗口开启'),
            errorCode: 'sourceUnavailable'
        };
        const previousOption = Array.from(vrmModelSelect?.options || []).find(opt => opt.value && previousValue
            && new URL(opt.value, window.location.href).href === new URL(previousValue, window.location.href).href);
        if (vrmSelectionLoads.size >= 2) {
            e.target.value = vrmSelectionLoad?.modelUrl || previousOption?.value || '';
            updateVRMModelSelectButtonText();
            const error = t('vrmEmotionManager.recoveryBlocked', '两次模型加载仍未结束，请等待完成或重新打开模型管理窗口后重试');
            showStatus(error, 3000);
            return { error, errorCode: 'recoveryBlocked' };
        }
        const job = { modelUrl: e.target.value, startedAt: Date.now(), settled: false };
        vrmSelectionLoads.add(job);
        vrmSelectionLoad = job;
        try {
            return await handleSelectedVrmModel(e, () => vrmSelectionLoads.has(job)
                && (job.admitted ? vrmAdmittedSelectionLoad === job : vrmSelectionLoad === job), previousOption?.value || '', job);
        } finally {
            job.settled = true;
            vrmSelectionLoads.delete(job);
            if (vrmAdmittedSelectionLoad === job) vrmAdmittedSelectionLoad = null;
            if (vrmSelectionLoad === job) {
                vrmSelectionLoad = job.vetoed && vrmSelectionLoads.has(vrmAdmittedSelectionLoad)
                    ? vrmAdmittedSelectionLoad : null;
            }
        }
    }
    if (vrmModelSelect) {
        vrmModelSelect.addEventListener('change', loadSelectedVrmModel);
    }
    async function handleSelectedVrmModel(e, isCurrentSelection, previousValue, selectionJob) {
            updateVRMModelSelectButtonText();
            const modelPath = e.target.value;
            if (!modelPath) return;

            // 检查语音模式状态
            const voiceStatus = await checkVoiceModeStatus();
            if (!isCurrentSelection()) return;
            if (voiceStatus.isCurrent && voiceStatus.isVoiceMode) {
                showStatus(t('live2d.cannotChangeModelInVoiceMode', '语音模式下无法切换模型，请先停止语音对话'), 3000);
                // 恢复之前的选择
                selectionJob.vetoed = true;
                e.target.value = vrmAdmittedSelectionLoad?.modelUrl || previousValue;
                updateVRMModelSelectButtonText();
                return { error: t('live2d.cannotChangeModelInVoiceMode', '语音模式下无法切换模型，请先停止语音对话') };
            }

            selectionJob.admitted = true;
            vrmAdmittedSelectionLoad = selectionJob;

            // 真实用户的 Live3D 选择且已通过语音检查（被拒绝的选择不计数，
            // 否则角色自动加载链会误判为已被取代而放弃）
            if (!isSuppressedModelManagerChangeEvent(e)) {
                userModelSelectionGeneration += 1;
            }

            // Live3D 模式下：检测选中模型的子类型（VRM/MMD）
            const selectedOpt = vrmModelSelect.options[vrmModelSelect.selectedIndex];
            const subType = selectedOpt ? selectedOpt.getAttribute('data-sub-type') : null;

            if (subType === 'mmd' && currentModelType === 'live3d') {
                // MMD 子类型：路由到 MMD 加载流程
                // 保存选中模型信息（switchModelDisplay 会重建 select，导致原 option 脱离 DOM）
                const mmdPath = selectedOpt.getAttribute('data-path') || modelPath;
                const mmdFilename = selectedOpt.getAttribute('data-filename') || modelPath.split(/[/\\]/).pop();

                // 更新 sub_type 并刷新控件可见性
                stopIdleRotation('vrm');
                // 【修复】MMD→MMD 同类型切换时跳过冗余的 switchModelDisplay，
                // 避免触发 loadLive3DModels 等异步操作和 VRM 场景重建，减少切换闪烁窗口期。
                const wasAlreadyMmd = currentLive3dSubType === 'mmd';
                currentLive3dSubType = 'mmd';
                localStorage.setItem('live3dSubType', 'mmd');
                if (!wasAlreadyMmd) {
                    await switchModelDisplay('live3d', 'mmd');
                    if (!isCurrentSelection()) return;
                }

                // switchModelDisplay 重建了 vrmModelSelect，需要重新选中当前模型
                if (vrmModelSelect) {
                    const reselect = Array.from(vrmModelSelect.options).find(opt =>
                        opt.value === modelPath || opt.getAttribute('data-path') === mmdPath
                    );
                    if (reselect) vrmModelSelect.value = reselect.value;
                    updateVRMModelSelectButtonText();
                }

                // 切换到 MMD 前，隐藏 VRM 容器（VRM/MMD 使用独立画布，仅需 CSS 切换）
                if (vrmContainer) {
                    vrmContainer.classList.add('hidden');
                    vrmContainer.style.display = 'none';
                }

                // 同步 mmdModelSelect 的值
                if (mmdModelSelect) {
                    const matchedMmdOpt = Array.from(mmdModelSelect.options).find(opt => opt.value === mmdPath);
                    if (matchedMmdOpt) {
                        mmdModelSelect.value = matchedMmdOpt.value;
                    } else {
                        // 如果 mmdModelSelect 中没有匹配项，直接设置值
                        mmdModelSelect.value = mmdPath;
                    }
                    // 触发 MMD 模型选择的 change 事件来加载模型
                    dispatchModelManagerChange(mmdModelSelect, {
                        suppress: isSuppressedModelManagerChangeEvent(e)
                    });
                }

                // 保存 currentModelInfo 用于保存配置
                currentModelInfo = {
                    name: mmdFilename,
                    path: mmdPath,
                    url: modelPath,
                    type: 'mmd'
                };

                // 选择模型后立即启用保存按钮（即使是页面初始化的 suppressed 事件，
                // 否则进入页面后只调属性时按钮会一直保持 HTML 模板里的 disabled）
                if (savePositionBtn) {
                    savePositionBtn.disabled = false;
                }

                if (!isSuppressedModelManagerChangeEvent(e)) {
                    window.hasUnsavedChanges = true;
                    markModelChangedForCardFacePrompt();
                }
                return;
            }

            // 确保切换到Live3D模式（VRM子类型）
            // 注意：必须在判断之前检查旧值，否则条件永远为 false
            const needsSwitch = currentModelType !== 'live3d' || currentLive3dSubType !== 'vrm';
            stopIdleRotation('mmd');
            currentLive3dSubType = 'vrm';
            localStorage.setItem('live3dSubType', 'vrm');
            if (needsSwitch) {
                await switchModelDisplay('live3d', 'vrm');
                if (!isCurrentSelection()) return;
                // switchModelDisplay 重建了 vrmModelSelect，需要重新选中当前模型
                if (vrmModelSelect) {
                    const reselect = Array.from(vrmModelSelect.options).find(opt => opt.value === modelPath);
                    if (reselect) vrmModelSelect.value = reselect.value;
                    updateVRMModelSelectButtonText();
                }
            }

            // 确保vrm-container可见
            if (vrmContainer) {
                vrmContainer.classList.remove('hidden');
                vrmContainer.style.display = 'block';
            }

            // 如果vrmManager未初始化，尝试初始化
            if (!vrmManager) {
                try {
                    /**
                     * ===== 代码质量改进：修复 VRM 初始化竞争条件 =====
                     * 
                     * 与 switchModelDisplay() 中的实现保持一致
                     * 详细说明请参考 switchModelDisplay() 中的注释
                     */
                    const waitForVRM = () => new Promise((resolve, reject) => {
                        // 检查是否已经加载，避免等待已发生的事件
                        if (window.VRMManager || window.vrmModuleLoaded) {
                            return resolve();
                        }

                        // 添加事件监听器（使用 once 确保只触发一次）
                        window.addEventListener('vrm-modules-ready', resolve, { once: true });

                        // 添加安全超时（8秒），防止无限等待
                        setTimeout(() => {
                            reject(new Error('VRM Module Load Timeout'));
                        }, 8000);
                    });

                    showStatus(t('live2d.waitingVRMLoader', '正在初始化 VRM 管理器...'));

                    // 等待 VRM 模块加载（带超时和错误处理）
                    try {
                        await waitForVRM();
                        if (!isCurrentSelection()) return;
                    } catch (error) {
                        if (!isCurrentSelection()) return;
                        // 如果是超时错误，显示更友好的提示
                        if (error.message && error.message.includes('Timeout')) {
                            showStatus(t('live2d.vrmModuleTimeout', 'VRM 模块加载超时，请刷新页面重试'), 5000);
                        }
                        throw error;
                    }

                    if (typeof window.VRMManager === 'undefined') {
                        throw new Error('VRM 模块加载超时，请刷新页面重试。');
                    }

                    vrmManager = window.vrmManager || new window.VRMManager();
                    window.vrmManager = vrmManager;

                    const container = document.getElementById('vrm-container');
                    if (container && !container.querySelector('canvas')) {
                        const canvas = document.createElement('canvas');
                        canvas.id = 'vrm-canvas';
                        container.appendChild(canvas);
                    }

                    if (!vrmManager._isInitialized && (!vrmManager.scene || !vrmManager.camera || !vrmManager.renderer)) {
                        await vrmManager.initThreeJS('vrm-canvas', 'vrm-container');
                        if (!isCurrentSelection()) return;
                    }

                    showStatus(t('live2d.vrmInitialized', 'VRM 管理器初始化成功'));
                } catch (error) {
                    if (!isCurrentSelection()) return;
                    console.error('VRM 管理器初始化失败:', error);
                    const errMsg = (error && typeof error.message === 'string') ? error.message : String(error ?? 'Unknown error');
                    showStatus(t('live2d.vrmInitFailed', `VRM 管理器初始化失败: ${errMsg}`, { error: errMsg }));
                    return { error: errMsg };
                }
            }

            // 确保场景已完全初始化（即使 vrmManager 已存在，场景也可能未初始化）
            if (vrmManager && (!vrmManager.scene || !vrmManager.camera || !vrmManager.renderer)) {
                console.log('[模型管理] VRM 场景未完全初始化，正在初始化...');
                try {
                    await vrmManager.initThreeJS('vrm-canvas', 'vrm-container');
                    if (!isCurrentSelection()) return;
                    // 再次验证初始化是否成功
                    if (!vrmManager.scene || !vrmManager.camera || !vrmManager.renderer) {
                        throw new Error('场景初始化后仍缺少必要组件');
                    }
                    console.log('[模型管理] VRM 场景初始化成功');
                } catch (initError) {
                    if (!isCurrentSelection()) return;
                    console.error('[模型管理] 场景初始化失败:', initError);
                    const errMsg = (initError && typeof initError.message === 'string') ? initError.message : String(initError ?? 'Unknown error');
                    showStatus(t('live2d.vrmInitFailed', `场景初始化失败: ${errMsg}`, { error: errMsg }), 5000);
                    return { error: errMsg };
                }
            }

            // 获取选中的option，获取原始路径和文件名
            const selectedOption = Array.from(vrmModelSelect.options).find(opt => opt.value === modelPath);
            let originalPath = selectedOption ? selectedOption.getAttribute('data-path') : null;
            const filename = selectedOption ? selectedOption.getAttribute('data-filename') : null;

            // 增加逻辑判断：如果获取到的路径是 null、空或者字符串 "undefined"，立即使用 data-filename 重新构造正确路径
            // 使用 ModelPathHelper 标准化路径（DRY 原则）
            if (!originalPath ||
                originalPath === 'undefined' ||
                originalPath === 'null' ||
                originalPath.trim() === '' ||
                originalPath.toLowerCase().includes('undefined') ||
                originalPath.toLowerCase().includes('null')) {
                if (filename && filename !== 'undefined' && filename !== 'null' && !filename.toLowerCase().includes('undefined')) {
                    originalPath = ModelPathHelper.normalizeModelPath(filename, 'model');
                    console.warn('[模型管理] 检测到无效路径，已根据文件名自动修复:', originalPath);
                } else {
                    console.error('[模型管理] 无法修复无效路径，缺少有效的文件名');
                    showStatus(t('live2d.vrmModelPathInvalid', 'VRM 模型路径无效，请重新选择模型'), 3000);
                    e.target.value = '';
                    return;
                }
            }

            // modelPath 现在是 URL（如 /user_vrm/sister1.0.vrm），用于加载模型
            // originalPath 是本地文件路径，用于保存配置
            let modelUrl = modelPath; // 用于加载的URL
            let modelPathForConfig = originalPath; // 用于配置的路径

            // 确保 modelUrl 也是有效的（使用 ModelPathHelper 标准化路径）
            if (!modelUrl ||
                modelUrl === 'undefined' ||
                modelUrl === 'null' ||
                modelUrl.trim() === '' ||
                modelUrl.toLowerCase().includes('undefined') ||
                modelUrl.toLowerCase().includes('null')) {
                if (filename) {
                    modelUrl = ModelPathHelper.normalizeModelPath(filename, 'model');
                } else {
                    modelUrl = ModelPathHelper.normalizeModelPath(originalPath, 'model');
                }
            } else {
                // 即使路径看起来有效，也标准化它（处理 Windows 反斜杠等）
                modelUrl = ModelPathHelper.normalizeModelPath(modelUrl, 'model');
            }

            // 确保赋值给 currentModelInfo 的 path 是绝对有效的
            if (!modelPathForConfig ||
                modelPathForConfig === 'undefined' ||
                modelPathForConfig === 'null' ||
                modelPathForConfig.trim() === '' ||
                modelPathForConfig.toLowerCase().includes('undefined') ||
                modelPathForConfig.toLowerCase().includes('null')) {
                if (filename) {
                    // 使用 ModelPathHelper 标准化路径
                    modelPathForConfig = ModelPathHelper.normalizeModelPath(filename, 'model');
                } else {
                    console.error('[模型管理] 无法确定有效的模型路径');
                    showStatus(t('live2d.vrmModelPathInvalid', 'VRM 模型路径无效，请重新选择模型'), 3000);
                    e.target.value = '';
                    return;
                }
            }

            // 保存当前 VRM 模型信息，用于后续保存到角色配置（在加载前就设置，这样即使加载失败也能保存）
            currentModelInfo = {
                name: filename || modelPathForConfig.split(/[/\\]/).pop() || modelPathForConfig,
                path: modelPathForConfig,
                url: modelUrl,
                type: 'vrm'
            };

            // 选择模型后立即启用保存按钮（即使模型还未加载或加载失败）
            if (savePositionBtn) {
                savePositionBtn.disabled = false;
            }

            // 标记为有未保存更改
            if (!isSuppressedModelManagerChangeEvent(e)) {
                window.hasUnsavedChanges = true;
                markModelChangedForCardFacePrompt();
                console.log('已标记为未保存更改（VRM模型切换），请点击 保存设置 持久化到角色配置。');
            }

            try {
                showStatus(t('live2d.loadingVRMModel', `正在加载 VRM 模型...`));

                // 切换到 VRM 前，隐藏 MMD 容器（VRM/MMD 使用独立画布，仅需 CSS 切换）
                if (mmdContainer) {
                    mmdContainer.classList.add('hidden');
                    mmdContainer.style.display = 'none';
                }
                if (vrmContainer) {
                    vrmContainer.classList.remove('hidden');
                    vrmContainer.style.display = 'block';
                }
                // 在加载新模型前，显式停止之前的动作并清理
                stopIdleRotation('vrm');
                if (vrmManager.vrmaAction) {
                    vrmManager.stopVRMAAnimation();
                    isVrmAnimationPlaying = false;
                    updateVRMAnimationPlayButtonIcon();
                }

                // 使用 URL 加载模型，而不是本地文件路径（浏览器不允许加载 file:// 路径）
                // 把 wait03 交给 loadModel 内部的 autoPlay 流水线，由它保证"先起动画、再淡入"，
                // 避免外部 await 造成 showAndFadeIn 先于动画播放、让 T-pose 露出的竞态。
                // 用户保存的 idle 选择由 loadCharacterLighting 恢复后通过 startIdleRotation 覆盖。
                //增加 addShadow: false
                // 【注意】朝向会自动从preferences中加载（在vrm-core.js的loadModel中处理）
                await loadVrmModelWithCatalogReset(vrmMotionCatalogPlayer, vrmManager, modelUrl, {
                    addShadow: false,
                    idleAnimation: '/static/vrm/animation/wait03.vrma.gz'
                }, selectionJob);
                if (!isCurrentSelection()) return;
                // 加载新模型后，重置播放状态
                isVrmAnimationPlaying = false;
                updateVRMAnimationPlayButtonIcon();
                isVrmExpressionPlaying = false;
                updateVRMExpressionPlayButtonIcon();

                // 检查是否从preferences加载了朝向
                if (vrmManager.currentModel) {
                    const vrm = vrmManager.currentModel.vrm || vrmManager.currentModel;
                    if (vrm && vrm.scene) {
                        // 如果朝向不是0度，说明从preferences加载了保存的朝向
                        if (Math.abs(vrm.scene.rotation.y) > 0.01) {
                            // 禁用自动面向相机，保持手动设置的朝向
                            if (vrmManager.interaction) {
                                vrmManager.interaction.enableFaceCamera = false;
                            }
                        }
                        // 模型缩放计算已统一在 vrm-core.js 的 loadModel() 中处理
                    }
                }


                // 在这里加载表情
                loadVRMExpressions();

                // 加载模型特定的情感映射配置
                if (vrmManager && vrmManager.expression && modelPath) {
                    // 从模型路径提取模型名称
                    const modelName = ModelPathHelper.getVrmModelName(modelPath, filename);
                    vrmManager.expression.loadMoodMap(modelName);
                }

                // 加载新模型时重置动作列表状态，允许重新加载动作
                animationsLoaded = false;
                // 主动加载动作列表，解开下拉菜单的锁定状态
                await loadVRMAnimations();
                if (!isCurrentSelection()) return;

                // 自动加载角色的打光配置
                await loadCharacterLighting();
                if (!isCurrentSelection()) return;

                window.dispatchEvent(new Event('wardrobe:3d-ready'));
                if (vrmModelSelect.value === modelPath) {
                    reportWardrobePreview(vrmModelSelect.selectedOptions[0], !isSuppressedModelManagerChangeEvent(e));
                }
                showStatus(t('live2d.vrmModelLoaded', `VRM 模型 ${modelPath} 加载成功`, { model: modelPath }));
            } catch (error) {
                if (!isCurrentSelection()) return;
                console.error('加载 VRM 模型失败:', error);
                const errMsg = (error && typeof error.message === 'string') ? error.message : String(error ?? 'Unknown error');
                showStatus(t('live2d.vrmModelLoadFailed', `加载 VRM 模型失败: ${errMsg}。您仍可以保存模型设置。`, { error: errMsg }));
                // 即使模型加载失败，也尝试加载动作列表（可能用户想预览其他动作）
                try {
                    await loadVRMAnimations(false);
                    if (!isCurrentSelection()) return;
                } catch (animError) {
                    console.warn('加载动作列表失败:', animError);
                }
                return { error: errMsg };
            }
    }

    // Reuse the full selection pipeline, including voice-mode checks and animation reset.
    window.VRMEmotionSource = window.createVrmEmotionSource({
        getManager: () => vrmManager,
        getSelectedUrl: () => vrmSelectionLoad && !vrmSelectionLoad.admitted
            ? currentModelInfo?.url || vrmManager?.currentModel?.url || ''
            : vrmModelSelect?.value || '',
        getLoadingTask: () => vrmSelectionLoad,
        getLoadingTasks: () => [...vrmSelectionLoads],
        loadModel: (info) => {
            const option = Array.from(vrmModelSelect?.options || []).find(opt =>
                new URL(opt.value, window.location.href).href === new URL(info.url, window.location.href).href
                && opt.getAttribute('data-sub-type') !== 'mmd');
            if (!option) throw new Error(t('vrmEmotionManager.invalidModel', '模型已不可用，请重新选择模型'));
            const previousValue = vrmModelSelect.value;
            vrmModelSelect.value = option.value;
            return loadSelectedVrmModel({ target: vrmModelSelect }, previousValue);
        }
    });


    function currentMotionLocale() {
        return String(window.i18next?.language || window.i18n?.language
            || document.documentElement.lang || navigator.language || 'en');
    }

    async function loadVrmMotionCatalog() {
        if (typeof window.NekoMotionPlayer !== 'function') return [];
        if (!vrmMotionCatalogPlayer && !vrmMotionCatalogLoadPromise) {
            const candidate = new window.NekoMotionPlayer();
            vrmMotionCatalogLoadPromise = candidate.load().then(() => {
                vrmMotionCatalogPlayer = candidate;
                return candidate;
            }).finally(() => {
                vrmMotionCatalogLoadPromise = null;
            });
        }
        if (!vrmMotionCatalogPlayer) await vrmMotionCatalogLoadPromise;
        return vrmMotionCatalogPlayer.catalog(currentMotionLocale());
    }

    function scheduleVrmMotionLocaleRefresh() {
        if (!animationsLoaded) return;
        if (vrmMotionLocaleRefreshTimer) clearTimeout(vrmMotionLocaleRefreshTimer);
        vrmMotionLocaleRefreshTimer = setTimeout(() => {
            vrmMotionLocaleRefreshTimer = null;
            void loadVRMAnimations(false);
        }, 30);
    }

    function normalizeBundledVrmAnimationUrl(url, availableValues) {
        const value = String(url || '');
        const match = value.match(/^\/static\/vrm\/animation\/([^/?#]+)\.vrma(?:[?#]|$)/i);
        if (!match) return value;
        let assetName = match[1];
        try {
            assetName = decodeURIComponent(assetName);
        } catch (_) {
            // Keep the original path segment when it is not valid URI encoding.
        }
        const compressed = '/static/vrm/animation/' + assetName + '.vrma.gz';
        return availableValues && availableValues.has(compressed) ? compressed : value;
    }

    async function loadVrmModelWithCatalogReset(catalogPlayer, manager, modelUrl, options, selectionJob) {
        const unavailable = () => Object.assign(new Error(t('vrmEmotionManager.sourceUnavailable',
            '请从模型管理窗口打开此页面，并保持该窗口开启')), { errorCode: 'sourceUnavailable' });
        if (vrmSelectionLoadsDisposed || (selectionJob && !vrmSelectionLoads.has(selectionJob))) throw unavailable();
        // A selection already owns a slot through voice checks and initialization.
        // Upload orientation probes use this same wrapper without a selection job.
        if (!selectionJob && vrmSelectionLoads.size >= 2) {
            throw Object.assign(new Error(t('vrmEmotionManager.recoveryBlocked',
                '两次模型加载仍未结束，请等待完成或重新打开模型管理窗口后重试')), { errorCode: 'recoveryBlocked' });
        }
        const job = selectionJob || { modelUrl, startedAt: Date.now(), settled: false };
        if (!selectionJob) vrmSelectionLoads.add(job);
        try {
            vrmAnimationPlaybackRequestId += 1;
            if (catalogPlayer) {
                catalogPlayer.cancel('model_manager_model_load', { resume: false });
            }
            const result = await manager.loadModel(modelUrl, options);
            if (vrmSelectionLoadsDisposed || !vrmSelectionLoads.has(job)) throw unavailable();
            return result;
        } finally {
            if (!selectionJob) {
                job.settled = true;
                vrmSelectionLoads.delete(job);
            }
        }
    }

    async function detectUploadedVrmOrientation(modelUrl) {
        const manager = window.vrmManager;
        const isAlive = () => !vrmSelectionLoadsDisposed && !manager?._isDisposed && window.vrmManager === manager;
        if (!manager) return false;
        if (!isAlive()) return null;
        if (!manager.scene) {
            await manager.initThreeJS('vrm-canvas', 'vrm-container');
            if (!isAlive()) return null;
        }
        // The manager increments its token synchronously when this call starts.
        const loading = loadVrmModelWithCatalogReset(vrmMotionCatalogPlayer, manager, modelUrl,
            { autoPlay: false, addShadow: false });
        const loadToken = manager._activeLoadToken;
        let result;
        try {
            result = await loading;
        } catch (error) {
            if (!isAlive() || manager._activeLoadToken !== loadToken) return null;
            throw error;
        }
        if (!isAlive() || manager._activeLoadToken !== loadToken) return null;
        if (!result?.vrm) return false;
        if (manager.currentModel?.vrm !== result.vrm) return null;
        // An owned fallback asset is a real identity failure, not supersession.
        if (new URL(manager.currentModel.url, window.location.href).href !== new URL(modelUrl, window.location.href).href) return false;
        const isCurrent = () => isAlive() && manager._activeLoadToken === loadToken && Boolean(result?.vrm)
            && manager.currentModel?.vrm === result.vrm
            && new URL(manager.currentModel.url, window.location.href).href === new URL(modelUrl, window.location.href).href;
        if (!isCurrent()) return null;
        for (let i = 0; i < 3; i++) {
            await new Promise(resolve => requestAnimationFrame(resolve));
            if (!isCurrent()) return null;
        }
        const vrm = result.vrm;
        const detectedRotation = { x: vrm.scene.rotation.x, y: vrm.scene.rotation.y, z: vrm.scene.rotation.z };
        window.VRMOrientationDetector.applyRotation(vrm, detectedRotation);
        await new Promise(resolve => requestAnimationFrame(resolve));
        if (!isCurrent()) return null;
        if (manager.core && typeof manager.core.saveUserPreferences === 'function') {
            const position = vrm.scene.position.clone();
            const scale = vrm.scene.scale.clone();
            let saveSuccess;
            try {
                saveSuccess = await manager.core.saveUserPreferences(modelUrl,
                    { x: position.x, y: position.y, z: position.z },
                    { x: scale.x, y: scale.y, z: scale.z }, detectedRotation, null);
            } catch (error) {
                if (!isCurrent()) return null;
                throw error;
            }
            // A dispatched save may finish, but must never clean up a newer model.
            if (!isCurrent()) return null;
            if (saveSuccess) {
                const rotationDegrees = (detectedRotation.y * 180 / Math.PI).toFixed(1);
                uploadStatus.textContent = t('live2d.vrmUpload.orientationFixed',
                    `✓ 模型朝向已修正并保存 (${rotationDegrees}度)`, { degrees: rotationDegrees });
            } else {
                uploadStatus.textContent = t('live2d.vrmUpload.orientationFixedButSaveFailed', '⚠ 朝向已修正但保存失败');
                console.error(`[上传检测] 保存失败: ${modelUrl}`);
            }
        } else {
            uploadStatus.textContent = t('live2d.vrmUpload.cannotSaveOrientation', '⚠ 无法保存朝向配置');
            console.error('[上传检测] saveUserPreferences方法不存在');
        }
        if (!isCurrent()) return null;
        manager.scene.remove(vrm.scene);
        manager.core.disposeVRM();
        manager.currentModel = null;
        return true;
    }

    async function detectAndReportUploadedVrmOrientation(modelUrl) {
        try {
            const detected = await detectUploadedVrmOrientation(modelUrl);
            if (detected === false && !vrmSelectionLoadsDisposed) {
                uploadStatus.textContent = t('live2d.vrmUpload.orientationDetectionFailed', '⚠ 朝向检测失败，但模型已上传');
            }
            return detected;
        } catch (orientationError) {
            if (vrmSelectionLoadsDisposed) return null;
            console.warn('检测模型朝向时出错，将继续添加到列表:', orientationError);
            uploadStatus.textContent = t('live2d.vrmUpload.orientationDetectionFailed', '⚠ 朝向检测失败，但模型已上传');
            return false;
        }
    }

    function mergeVrmAnimationLists(importedAnimations, catalogAnimations) {
        const result = [];
        const byPath = new Map();
        const add = (animation) => {
            if (!animation) return;
            const path = String(animation.path || animation.url || '');
            if (!path) return;
            const existing = byPath.get(path);
            if (existing) {
                Object.assign(existing, animation, { path, url: path });
                byPath.set(path, existing);
                return;
            }
            const normalized = Object.assign({}, animation, { path, url: path });
            byPath.set(path, normalized);
            result.push(normalized);
        };
        (Array.isArray(importedAnimations) ? importedAnimations : []).forEach(add);
        (Array.isArray(catalogAnimations) ? catalogAnimations : []).forEach(add);
        return result;
    }

    // 加载 VRM 动作列表：用户导入动作与结构化动作清单共用一个选择器。
    async function loadVRMAnimations(autoPlaySaved = false) {
        try {
            showStatus(t('live2d.vrmAnimation.loading', '正在加载动作列表...'));
            const data = await RequestHelper.fetchJson('/api/model/vrm/animations');
            let catalogAnimations = [];
            try {
                catalogAnimations = await loadVrmMotionCatalog();
            } catch (catalogError) {
                console.warn('[VRM] 动作清单不可用，保留用户导入动作列表:', catalogError);
            }
            vrmAnimations = mergeVrmAnimationLists(
                (data.success && data.animations) ? data.animations : [],
                catalogAnimations
            );

            if (vrmAnimationSelect) {
                const previousValue = vrmAnimationSelect.value;
                vrmAnimationSelect.innerHTML = '';
                const noMotionOption = document.createElement('option');
                noMotionOption.value = '_no_motion_';
                noMotionOption.textContent = t('live2d.noMotion', '无动作');
                vrmAnimationSelect.appendChild(noMotionOption);

                const addAnimationOption = document.createElement('option');
                addAnimationOption.value = '';
                addAnimationOption.textContent = t('live2d.vrmAnimation.addAnimation', '添加动作');
                vrmAnimationSelect.appendChild(addAnimationOption);

                if (vrmAnimations.length > 0) {
                    vrmAnimations.forEach(anim => {
                        // 确保 animPath 是字符串：优先使用 anim.path，否则使用 anim.url，最后使用 anim 本身（如果是字符串）
                        const animPath = (typeof anim.path === 'string' ? anim.path : null)
                            || (typeof anim.url === 'string' ? anim.url : null)
                            || (typeof anim === 'string' ? anim : null);
                        if (!animPath) {
                            console.warn('[VRM] 跳过无效动画项:', anim);
                            return;
                        }

                        const option = document.createElement('option');
                        const isCatalogMotion = anim.systemMotion === true;
                        const finalUrl = isCatalogMotion
                            ? animPath
                            : ModelPathHelper.vrmToUrl(animPath, 'animation');

                        option.value = finalUrl;
                        option.setAttribute('data-path', animPath);
                        option.setAttribute('data-filename', anim.name || anim.filename || finalUrl.split('/').pop());
                        if (anim.id) option.setAttribute('data-motion-asset-id', anim.id);
                        if (isCatalogMotion) option.setAttribute('data-system-motion', 'true');
                        if (anim.compression) option.setAttribute('data-compression', anim.compression);
                        if (anim.playback) option.setAttribute('data-playback', anim.playback);
                        option.textContent = option.getAttribute('data-filename');
                        vrmAnimationSelect.appendChild(option);
                    });
                }
                // 选中态优先级：会话内用户主动选的真实动作（previousValue）
                // > 角色已保存的单动作（reserved vrm.animation）> 无动作。
                // 关键：模板给 select 预置了 value=_no_motion_ 的初始 option（见 model_manager.html），
                // 首次进页面 previousValue 就是这个 sentinel——必须把它排除在「会话内选择」外，
                // 否则恢复分支永远走不到，下拉停在 _no_motion_，无关保存又把 vrm_animation 清成 ''
                // （即本次要修的回归）。不恢复已保存值时，saveModelToCharacter 会把 _no_motion_
                // 映射成 vrm_animation:''，后端据此清空保留字段。
                let resolvedValue = '_no_motion_';
                if (previousValue && previousValue !== '_no_motion_' && Array.from(vrmAnimationSelect.options)
                        .some(option => option.value === previousValue)) {
                    resolvedValue = previousValue;
                } else {
                    // previousValue 是 _no_motion_ sentinel 或空（典型：首次进入页面）→ 回退到已保存动作
                    const savedAnimation = await getSavedVrmAnimationUrl();
                    if (savedAnimation) {
                        const availableValues = new Set(Array.from(vrmAnimationSelect.options)
                            .map(option => option.value));
                        const normalizedSavedAnimation = normalizeBundledVrmAnimationUrl(
                            savedAnimation,
                            availableValues
                        );
                        let matched = Array.from(vrmAnimationSelect.options).find(option =>
                            option.value === normalizedSavedAnimation
                            || option.getAttribute('data-path') === normalizedSavedAnimation);
                        if (!matched) {
                            // saved 不在当前动作列表（文件被删，或 /api/model/vrm/animations 端点临时遗漏）。
                            // 若就此回落 _no_motion_，下次无关保存会把 vrm_animation 清成 '' 静默丢数据，
                            // 故注入一个选项保留选中态——下拉如实反映已存动作，保存走设值分支原样回传。
                            let label = normalizedSavedAnimation.split('/').pop() || normalizedSavedAnimation;
                            try { label = decodeURIComponent(label); } catch { /* 解码失败则保留原始串 */ }
                            matched = document.createElement('option');
                            matched.value = normalizedSavedAnimation;
                            matched.setAttribute('data-path', normalizedSavedAnimation);
                            matched.setAttribute('data-filename', label);
                            matched.textContent = label;
                            vrmAnimationSelect.appendChild(matched);
                        }
                        resolvedValue = matched.value;
                    }
                }
                vrmAnimationSelect.value = resolvedValue;
                lastVrmAnimationSelection = vrmAnimationSelect.value || '_no_motion_';
                vrmAnimationSelect.disabled = false;
                if (vrmAnimationSelectBtn) {
                    vrmAnimationSelectBtn.disabled = false;
                }
                updateVRMAnimationDropdown();
                updateVRMAnimationSelectButtonText();
                showStatus(t('live2d.vrmAnimation.animationListLoaded', '动作列表加载成功'), 2000);
            }
        } catch (error) {
            console.error('加载 VRM 动作列表失败:', error);
            if (vrmAnimationSelect) {
                vrmAnimationSelect.innerHTML = `<option value="">${t('live2d.loadFailed', '加载失败')}</option>`;
            }
            updateVRMAnimationDropdown();
            updateVRMAnimationSelectButtonText();
            showStatus(t('live2d.loadError', `错误: ${error.message}`, { error: error.message }), 5000);
        }
    }

    // 更新VRM动作下拉菜单
    function updateVRMAnimationDropdown() {
        if (!vrmAnimationDropdown || !vrmAnimationSelect) return;
        vrmAnimationDropdown.innerHTML = '';
        const selectedOption = vrmAnimationSelect.options[vrmAnimationSelect.selectedIndex] || null;
        Array.from(vrmAnimationSelect.options).forEach((option, optionIndex) => {
            const isSelected = option === selectedOption;
            const item = document.createElement('div');
            item.className = 'dropdown-item';
            item.dataset.value = option.value;
            item.dataset.optionIndex = String(optionIndex);
            item.setAttribute('role', 'option');
            item.setAttribute('aria-selected', isSelected ? 'true' : 'false');
            item.tabIndex = isSelected ? 0 : -1;
            const textSpan = document.createElement('span');
            textSpan.className = 'dropdown-item-text';
            const text = option.textContent || option.value || '';
            textSpan.textContent = text;
            textSpan.setAttribute('data-text', text);
            item.appendChild(textSpan);
            item.addEventListener('click', (e) => {
                e.stopPropagation();
                vrmAnimationSelect.selectedIndex = optionIndex;
                vrmAnimationSelect.dispatchEvent(new Event('change', { bubbles: true }));
                vrmAnimationDropdown.style.display = 'none';
                vrmAnimationSelectBtn?.parentElement?.classList.remove('is-open');
                vrmAnimationSelectBtn?.setAttribute('aria-expanded', 'false');
                vrmAnimationSelectBtn?.focus?.({ preventScroll: true });
            });
            vrmAnimationDropdown.appendChild(item);
        });
    }

    // 更新VRM动作选择器按钮文字
    function updateVRMAnimationSelectButtonText() {
        if (vrmAnimationManager) {
            vrmAnimationManager.updateButtonText();
        }
    }

    async function playSelectedVrmAnimationOption(selectedOption, playbackRequestId) {
        if (!selectedOption) throw new Error('No VRM animation selected');
        const requestIsCurrent = () => playbackRequestId === undefined
            || playbackRequestId === vrmAnimationPlaybackRequestId;
        const assetId = selectedOption.getAttribute('data-motion-asset-id');
        const isCatalogMotion = selectedOption.getAttribute('data-system-motion') === 'true';
        const displayName = selectedOption.getAttribute('data-filename') || selectedOption.textContent || '';
        let isLooping = true;
        if (assetId && isCatalogMotion) {
            stopIdleRotation('vrm');
            if (vrmManager) vrmManager.stopVRMAAnimation();
            if (!vrmMotionCatalogPlayer) await loadVrmMotionCatalog();
            if (!requestIsCurrent()) return false;
            if (!vrmMotionCatalogPlayer) throw new Error('Motion catalog player is unavailable');
            vrmMotionCatalogPlayer.setSavedRestAnimations(
                getSelectedIdleAnimations('vrm-idle-animation-multiselect')
            );
            isLooping = ['loop', 'hold'].includes(
                selectedOption.getAttribute('data-playback')
            );
            if (!isLooping) {
                isVrmAnimationPlaying = true;
                updateVRMAnimationPlayButtonIcon();
            }
            const played = await vrmMotionCatalogPlayer.playAsset(assetId, {
                scheduleNext: false
            });
            if (played !== true) throw new Error('Motion catalog playback did not start');
        } else {
            if (vrmMotionCatalogPlayer) {
                vrmMotionCatalogPlayer.cancel('model_manager_direct_playback', { resume: false });
            }
            if (!vrmManager) throw new Error('VRM manager is unavailable');
            const originalPath = selectedOption.getAttribute('data-path') || selectedOption.value;
            const finalAnimationUrl = ModelPathHelper.vrmToUrl(originalPath, 'animation');
            const played = await vrmManager.playVRMAAnimation(finalAnimationUrl, {
                loop: true,
                timeScale: 1.0,
                isIdle: false
            });
            if (played !== true) throw new Error('VRM animation playback did not start');
        }
        showStatus(t('live2d.vrmAnimation.playingAnimation', `正在播放: ${displayName}`, { name: displayName }), 2000);
        return isLooping;
    }

    // VRM动作选择按钮点击事件已由 DropdownManager 处理

    // VRM 动作选择事件 - 首次点击时加载动作列表（保留原有逻辑作为备用）
    if (vrmAnimationSelect) {
        vrmAnimationSelect.addEventListener('focus', async () => {
            // 首次获得焦点时加载动作列表
            if (!animationsLoaded && currentModelType === 'live3d') {
                animationsLoaded = true; // 防止重复加载
                try {
                    await loadVRMAnimations(false);
                } catch (error) {
                    console.error('加载VRM动作列表失败:', error);
                    animationsLoaded = false; // 加载失败时重置标记，允许重试
                }
            }
        });

        vrmAnimationSelect.addEventListener('change', async (e) => {
            const selectedValue = e.target.value;
            const playbackRequestId = ++vrmAnimationPlaybackRequestId;

            // 如果选择的是"添加动作"入口，触发文件选择器
            if (selectedValue === '') {
                const vrmAnimationFileUpload = document.getElementById('vrm-animation-file-upload');
                if (vrmAnimationFileUpload) {
                    vrmAnimationFileUpload.click();
                }
                const restoreValue = Array.from(vrmAnimationSelect.options)
                    .some(option => option.value === lastVrmAnimationSelection)
                    ? lastVrmAnimationSelection
                    : '_no_motion_';
                e.target.value = restoreValue;
                updateVRMAnimationSelectButtonText();
                return;
            }

            // 无动作选项：停止当前播放的 VRM 动作
            if (selectedValue === '_no_motion_') {
                lastVrmAnimationSelection = '_no_motion_';
                if (vrmMotionCatalogPlayer) {
                    vrmMotionCatalogPlayer.cancel('model_manager_stop', { resume: false });
                }
                if (vrmManager) {
                    vrmManager.stopVRMAAnimation();
                    isVrmAnimationPlaying = false;
                    updateVRMAnimationPlayButtonIcon();
                    showStatus(t('live2d.motionStopped', '动作已停止'), 1000);
                }
                if (playVrmAnimationBtn) playVrmAnimationBtn.disabled = true;
                stopIdleRotation('vrm');
                updateVRMAnimationSelectButtonText();
                return;
            }

            lastVrmAnimationSelection = selectedValue;
            updateVRMAnimationSelectButtonText();
            const animationPath = e.target.value;
            if (animationPath && playVrmAnimationBtn) {
                playVrmAnimationBtn.disabled = false;
                // 不在此处 stopVRMAAnimation — playVRMAAnimation 内部会 crossfade
                // 自动播放选中的动作
                if (vrmManager) {
                    const selectedOption = vrmAnimationSelect.options[vrmAnimationSelect.selectedIndex];
                    try {
                        const playbackStarted = await playSelectedVrmAnimationOption(
                            selectedOption,
                            playbackRequestId
                        );
                        if (playbackRequestId !== vrmAnimationPlaybackRequestId) return;
                        isVrmAnimationPlaying = playbackStarted;
                        updateVRMAnimationPlayButtonIcon();
                    } catch (error) {
                        if (playbackRequestId !== vrmAnimationPlaybackRequestId) return;
                        console.error('自动播放 VRM 动作失败:', error);
                        isVrmAnimationPlaying = false;
                        updateVRMAnimationPlayButtonIcon();
                    }
                }
            } else {
                if (playVrmAnimationBtn) playVrmAnimationBtn.disabled = true;
                // 如果没有选择动作，停止播放
                if (isVrmAnimationPlaying && vrmManager) {
                    vrmManager.stopVRMAAnimation();
                    isVrmAnimationPlaying = false;
                    updateVRMAnimationPlayButtonIcon();
                }
            }
        });
    }

    // 更新VRM动作播放按钮图标
    function updateVRMAnimationPlayButtonIcon() {
        if (!playVrmAnimationBtn) return;
        playVrmAnimationBtn.classList.toggle('is-playing', Boolean(isVrmAnimationPlaying));
        const icon = playVrmAnimationBtn.querySelector('.vrm-animation-play-icon');
        if (icon) {
            if (isVrmAnimationPlaying) {
                // 显示暂停图标
                icon.src = '/static/icons/vrm_pause_icon.png?v=1';
            } else {
                // 显示播放图标
                icon.src = '/static/icons/motion_play_icon.png?v=1';
            }
        }
        setButtonAccessibilityLabel(
            playVrmAnimationBtn,
            '.vrm-animation-play-icon',
            isVrmAnimationPlaying ? 'common.pause' : 'common.play',
            isVrmAnimationPlaying ? '暂停' : '播放'
        );
    }

    // 播放/暂停 VRM 动作（切换功能）
    if (playVrmAnimationBtn) {
        playVrmAnimationBtn.addEventListener('click', async () => {
            if (!vrmManager || !vrmAnimationSelect || !vrmAnimationSelect.value || vrmAnimationSelect.value === '_no_motion_') {
                showStatus(t('live2d.vrmAnimation.selectAnimationFirst', '请先选择动作'), 2000);
                return;
            }
            const playbackRequestId = ++vrmAnimationPlaybackRequestId;

            if (isVrmAnimationPlaying) {
                // 当前正在播放，点击后停止，恢复 idle 轮换
                if (vrmMotionCatalogPlayer) {
                    vrmMotionCatalogPlayer.cancel('model_manager_pause', { resume: false });
                }
                if (vrmManager) {
                    vrmManager.stopVRMAAnimation();
                    isVrmAnimationPlaying = false;
                    updateVRMAnimationPlayButtonIcon();
                    showStatus(t('live2d.vrmAnimation.animationStopped', '动作已停止'), 2000);
                    // 恢复 idle 轮换 (空选择时保持静止)
                    const vrmIdleUrls = getSelectedIdleAnimations('vrm-idle-animation-multiselect');
                    if (vrmIdleUrls.length > 0) startIdleRotation('vrm', vrmIdleUrls);
                }
            } else {
                // 当前未播放，暂停 idle 轮换并播放手动动作
                stopIdleRotation('vrm');
                const selectedOption = vrmAnimationSelect.options[vrmAnimationSelect.selectedIndex];

                try {
                    const playbackStarted = await playSelectedVrmAnimationOption(
                        selectedOption,
                        playbackRequestId
                    );
                    if (playbackRequestId !== vrmAnimationPlaybackRequestId) return;
                    isVrmAnimationPlaying = playbackStarted;
                    updateVRMAnimationPlayButtonIcon();
                } catch (error) {
                    if (playbackRequestId !== vrmAnimationPlaybackRequestId) return;
                    console.error('播放 VRM 动作失败:', error);
                    const errMsg = (error && typeof error.message === 'string') ? error.message : String(error ?? 'Unknown error');
                    showStatus(t('live2d.vrmAnimation.animationPlayFailed', `播放动作失败: ${errMsg}`, { error: errMsg }));
                    isVrmAnimationPlaying = false;
                    updateVRMAnimationPlayButtonIcon();
                }
            }
        });
    }
    // ======================== MMD 模型/动画列表 ========================

    async function loadMMDModels() {
        try {
            const data = await RequestHelper.fetchJson('/api/model/mmd/models');
            mmdModels = (data.success && Array.isArray(data.models)) ? data.models : [];
            if (!mmdModelSelect) return;

            mmdModelSelect.innerHTML = '';
            if (mmdModels.length > 0) {
                mmdModels.forEach(model => {
                    const modelPath = model.path || model.url;
                    if (!modelPath) return;
                    const option = document.createElement('option');
                    option.value = modelPath;
                    option.setAttribute('data-path', modelPath);
                    if (model.filename) option.setAttribute('data-filename', model.filename);
                    if (model.item_id) {
                        option.dataset.itemId = model.item_id;
                    }
                    // Match the merged 3D list without reinterpreting this legacy save selector.
                    option.textContent = (model.model_workshop?.install_id && model.display_name) || model.name || model.filename || modelPath.split('/').pop();
                    mmdModelSelect.appendChild(option);
                });
                mmdModelSelect.disabled = false;
                if (mmdModelSelectBtn) mmdModelSelectBtn.disabled = false;
            } else {
                mmdModelSelect.innerHTML = `<option value="">${t('live2d.mmdModel.noModels', '未找到MMD模型')}</option>`;
            }
            updateMMDModelDropdown();
            updateMMDModelSelectButtonText();
        } catch (error) {
            console.error('加载MMD模型列表失败:', error);
            if (mmdModelSelect) {
                mmdModelSelect.innerHTML = `<option value="">${t('live2d.loadFailed', '加载失败')}</option>`;
            }
            updateMMDModelDropdown();
            updateMMDModelSelectButtonText();
        }
    }

    let stopMmdModelFloat = null;
    function hideMMDModelDropdown({ restoreFocus = false } = {}) {
        if (!mmdModelDropdown) return;
        const wasOpen = mmdModelDropdown.style.display === 'block';
        stopMmdModelFloat?.();
        stopMmdModelFloat = null;
        mmdModelDropdown.style.display = 'none';
        mmdModelSelectBtn?.parentElement?.classList.remove('is-open');
        mmdModelSelectBtn?.setAttribute('aria-expanded', 'false');
        if (restoreFocus && wasOpen && mmdModelSelectBtn && !mmdModelSelectBtn.disabled) {
            mmdModelSelectBtn.focus({ preventScroll: true });
        }
    }

    function updateMMDModelDropdown() {
        if (!mmdModelDropdown || !mmdModelSelect) return;
        mmdModelDropdown.innerHTML = '';
        const selectedOption = mmdModelSelect.options[mmdModelSelect.selectedIndex] || null;
        let hasFocusable = false;
        Array.from(mmdModelSelect.options).forEach((option, optionIndex) => {
            if (!option.value) return;
            const isSelected = option === selectedOption;
            const item = document.createElement('div');
            item.className = 'dropdown-item';
            item.dataset.value = option.value;
            item.dataset.optionIndex = String(optionIndex);
            item.setAttribute('role', 'option');
            item.setAttribute('aria-selected', isSelected ? 'true' : 'false');
            item.tabIndex = isSelected ? 0 : -1;
            if (isSelected) hasFocusable = true;

            // Steam 徽章放在最前面
            if (option.dataset.itemId) {
                const steamBadge = document.createElement('span');
                steamBadge.className = 'steam-badge';
                steamBadge.textContent = 'Steam';
                item.appendChild(steamBadge);
            }

            const textSpan = document.createElement('span');
            textSpan.className = 'dropdown-item-text';
            const text = option.textContent || option.value || '';
            textSpan.textContent = text;
            textSpan.setAttribute('data-text', text);
            item.appendChild(textSpan);

            item.addEventListener('click', (e) => {
                e.stopPropagation();
                mmdModelSelect.selectedIndex = optionIndex;
                mmdModelSelect.dispatchEvent(new Event('change', { bubbles: true }));
                hideMMDModelDropdown({ restoreFocus: true });
            });
            mmdModelDropdown.appendChild(item);
        });
        if (!hasFocusable) {
            const firstItem = mmdModelDropdown.querySelector('.dropdown-item[role="option"]');
            if (firstItem) firstItem.tabIndex = 0;
        }
    }

    function updateMMDModelSelectButtonText() {
        if (!mmdModelSelectBtn || !mmdModelSelect) return;
        const textSpan = mmdModelSelectBtn.querySelector('#mmd-model-select-text');
        if (!textSpan) return;
        const selected = mmdModelSelect.options[mmdModelSelect.selectedIndex];
        const text = (selected && selected.value) ? selected.textContent : t('live2d.mmdModel.selectModel', '选择MMD模型');
        textSpan.textContent = text;
        textSpan.setAttribute('data-text', text);
    }

    // Find the option for a freshly uploaded VMD. The upload response's
    // file_path is built from the same raw file name as the list URL that
    // loadMMDAnimations() stores in option.value (escaping happens only at
    // load time), so an exact string match is unambiguous even when a
    // built-in animation shares the file name. An exact match wins; only when
    // there is none are both sides compared in NFC, because some file systems
    // (HFS+) list non-ASCII names decomposed (NFD). Exact-first keeps the right
    // file when a directory holds both spellings (allowed on Linux).
    function findUploadedMMDAnimationOption(options, uploadResult) {
        const filePath = uploadResult && typeof uploadResult.file_path === 'string'
            ? uploadResult.file_path
            : '';
        if (!filePath) return null;
        const candidates = Array.from(options || []).filter(opt => opt && typeof opt.value === 'string');
        const exact = candidates.find(opt => opt.value === filePath);
        if (exact) return exact;
        const normalizedPath = filePath.normalize('NFC');
        return candidates.find(opt => opt.value.normalize('NFC') === normalizedPath) || null;
    }

    async function loadMMDAnimations() {
        try {
            const data = await RequestHelper.fetchJson('/api/model/mmd/animations');
            mmdAnimations = (data.success && Array.isArray(data.animations)) ? data.animations : [];
            if (!mmdAnimationSelect) return;

            mmdAnimationSelect.innerHTML = `<option value="">${t('live2d.mmdAnimation.selectAnimation', '选择VMD动画')}</option>`;
            const noMotionOption = document.createElement('option');
            noMotionOption.value = '_no_motion_';
            noMotionOption.textContent = t('live2d.noMotion', '无动作');
            mmdAnimationSelect.appendChild(noMotionOption);
            if (mmdAnimations.length > 0) {
                mmdAnimations.forEach(anim => {
                    const animPath = anim.path || anim.url || (typeof anim === 'string' ? anim : null);
                    if (!animPath) return;
                    const option = document.createElement('option');
                    option.value = animPath;
                    option.setAttribute('data-path', animPath);
                    const filename = anim.name || anim.filename || animPath.split('/').pop();
                    option.setAttribute('data-filename', filename);
                    option.textContent = filename;
                    mmdAnimationSelect.appendChild(option);
                });
            }
            mmdAnimationSelect.disabled = false;
            if (mmdAnimationSelectBtn) mmdAnimationSelectBtn.disabled = false;
            updateMMDAnimationDropdown();
            updateMMDAnimationSelectButtonText();
        } catch (error) {
            console.error('加载MMD动画列表失败:', error);
            if (mmdAnimationSelect) {
                mmdAnimationSelect.innerHTML = `<option value="">${t('live2d.loadFailed', '加载失败')}</option>`;
            }
            updateMMDAnimationDropdown();
            updateMMDAnimationSelectButtonText();
        }
    }

    function updateMMDAnimationDropdown() {
        if (!mmdAnimationDropdown || !mmdAnimationSelect) return;
        mmdAnimationDropdown.innerHTML = '';
        const selectedOption = mmdAnimationSelect.options[mmdAnimationSelect.selectedIndex] || null;
        Array.from(mmdAnimationSelect.options).forEach((option, optionIndex) => {
            const isSelected = option === selectedOption;
            const item = document.createElement('div');
            item.className = 'dropdown-item';
            item.dataset.value = option.value;
            item.dataset.optionIndex = String(optionIndex);
            item.setAttribute('role', 'option');
            item.setAttribute('aria-selected', isSelected ? 'true' : 'false');
            item.tabIndex = isSelected ? 0 : -1;
            const textSpan = document.createElement('span');
            textSpan.className = 'dropdown-item-text';
            const text = option.textContent || option.value || '';
            textSpan.textContent = text;
            textSpan.setAttribute('data-text', text);
            item.appendChild(textSpan);
            item.addEventListener('click', (e) => {
                e.stopPropagation();
                mmdAnimationSelect.selectedIndex = optionIndex;
                mmdAnimationSelect.dispatchEvent(new Event('change', { bubbles: true }));
                mmdAnimationDropdown.style.display = 'none';
                mmdAnimationSelectBtn?.parentElement?.classList.remove('is-open');
                mmdAnimationSelectBtn?.setAttribute('aria-expanded', 'false');
                mmdAnimationSelectBtn?.focus?.({ preventScroll: true });
            });
            mmdAnimationDropdown.appendChild(item);
        });
    }

    function updateMMDAnimationSelectButtonText() {
        if (mmdAnimationManager) {
            mmdAnimationManager.updateButtonText();
        }
    }

    // ======================== 删除对话框焦点与叠层管理 ========================
    const deleteModalTriggerMap = new WeakMap();

    function hasTopLevelOverlayModal() {
        return Boolean(document.querySelector('.modal-overlay'));
    }

    function getDeleteModalFocusables(modal) {
        if (!modal || typeof modal.querySelectorAll !== 'function') return [];
        const selector = 'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';
        return Array.from(modal.querySelectorAll(selector)).filter((el) => {
            if (!el || el.hidden || el.getAttribute('aria-hidden') === 'true') return false;
            if (typeof el.getClientRects === 'function' && el.getClientRects().length === 0) return false;
            return true;
        });
    }

    function focusDeleteModal(modal) {
        if (!modal) return;
        const focusables = getDeleteModalFocusables(modal);
        const target = focusables[0] || modal.querySelector?.('.mm-modal-card') || modal;
        if (target && typeof target.focus === 'function') {
            target.focus({ preventScroll: true });
        }
    }

    function ensureDeleteModalFocus(modal) {
        if (!modal || !modal.classList?.contains('show') || hasTopLevelOverlayModal()) return;
        const active = document.activeElement;
        if (active && modal.contains(active) && !active.disabled) return;
        focusDeleteModal(modal);
    }

    function openDeleteModalFocus(modal, fallbackTrigger) {
        if (!modal) return;
        const active = document.activeElement;
        if (!deleteModalTriggerMap.has(modal)) {
            const trigger = (active && active !== document.body && !modal.contains(active))
                ? active
                : (fallbackTrigger || null);
            if (trigger) deleteModalTriggerMap.set(modal, trigger);
        }
        focusDeleteModal(modal);
    }

    function closeDeleteModalFocus(modal, fallbackTrigger, wasOpen = true) {
        if (!modal) return;
        const savedTrigger = deleteModalTriggerMap.get(modal) || fallbackTrigger || null;
        deleteModalTriggerMap.delete(modal);
        if (!wasOpen || hasTopLevelOverlayModal()) return;
        const candidates = [savedTrigger, fallbackTrigger];
        for (const el of candidates) {
            if (
                el
                && el.isConnected !== false
                && !el.disabled
                && typeof el.focus === 'function'
            ) {
                el.focus({ preventScroll: true });
                return;
            }
        }
    }

    function syncDeleteModalFocusAfterConfirm(modal) {
        if (!modal || !modal.classList?.contains('show')) return;
        ensureDeleteModalFocus(modal);
    }

    // ======================== MMD 模型删除 ========================

    const deleteMMDModelBtn = document.getElementById('delete-mmd-model-btn');
    const deleteMMDModelModal = document.getElementById('delete-mmd-model-modal');
    const mmdUserModelList = document.getElementById('mmd-user-model-list');
    const confirmDeleteMMDBtn = document.getElementById('confirm-delete-mmd-btn');
    const cancelDeleteMMDBtn = document.getElementById('cancel-delete-mmd-btn');
    const closeDeleteMMDModal = document.getElementById('close-delete-mmd-modal');
    let selectedDeleteMMDModels = new Set();
    let deleteMMDModelModalGeneration = 0;

    function showDeleteMMDModelModal() {
        if (deleteMMDModelModal) {
            deleteMMDModelModalGeneration++;
            deleteMMDModelModal.style.removeProperty('display');
            deleteMMDModelModal.classList.add('show');
            selectedDeleteMMDModels.clear();
            updateConfirmDeleteMMDButton();
            openDeleteModalFocus(deleteMMDModelModal, deleteMMDModelBtn);
            loadMMDUserModels();
        }
    }

    function hideDeleteMMDModelModal() {
        if (deleteMMDModelModal) {
            const wasOpen = deleteMMDModelModal.classList.contains('show');
            deleteMMDModelModalGeneration++;
            deleteMMDModelModal.classList.remove('show');
            deleteMMDModelModal.style.removeProperty('display');
            selectedDeleteMMDModels.clear();
            closeDeleteModalFocus(deleteMMDModelModal, deleteMMDModelBtn, wasOpen);
        }
    }

    function updateConfirmDeleteMMDButton() {
        if (confirmDeleteMMDBtn) {
            confirmDeleteMMDBtn.disabled = selectedDeleteMMDModels.size === 0;
            confirmDeleteMMDBtn.textContent = selectedDeleteMMDModels.size > 0
                ? `删除选中 (${selectedDeleteMMDModels.size})`
                : '删除选中';
        }
    }

    async function loadMMDUserModels() {
        if (!mmdUserModelList) return;
        mmdUserModelList.innerHTML = '<div class="empty-message">加载中...</div>';

        try {
            const data = await RequestHelper.fetchJson('/api/model/mmd/models');
            const models = (data.success && Array.isArray(data.models)) ? data.models : [];
            const userModels = models.filter(m => m.location === 'user');

            if (userModels.length === 0) {
                mmdUserModelList.innerHTML = '<div class="empty-message">暂无可删除的用户MMD模型</div>';
                return;
            }

            mmdUserModelList.innerHTML = '';
            const currentMMDPath = mmdModelSelect ? mmdModelSelect.value : '';

            userModels.forEach(model => {
                const item = document.createElement('div');
                item.className = 'model-item';
                const isBound = currentMMDPath && currentMMDPath === model.url;

                const checkbox = document.createElement('input');
                checkbox.type = 'checkbox';
                checkbox.value = model.url;
                checkbox.setAttribute('data-name', model.name);

                const pawmark = document.createElement('i');
                pawmark.className = 'nk-pawmark';
                pawmark.setAttribute('aria-hidden', 'true');

                if (isBound) {
                    checkbox.disabled = true;
                    checkbox.title = '无法删除当前正在使用的模型';
                }

                checkbox.addEventListener('change', () => {
                    if (checkbox.checked) {
                        selectedDeleteMMDModels.add(model.url);
                        window.NekoUI?.flash?.(pawmark);
                    } else {
                        selectedDeleteMMDModels.delete(model.url);
                        window.NekoUI?.flashOff?.(pawmark);
                    }
                    updateConfirmDeleteMMDButton();
                });

                const label = document.createElement('label');
                const sizeKB = model.size ? `${(model.size / 1024).toFixed(0)} KB` : '';
                label.textContent = `${model.name} (${model.filename}) ${sizeKB}`;
                if (isBound) {
                    label.textContent += ' [使用中]';
                }

                item.appendChild(checkbox);
                item.appendChild(pawmark);
                item.appendChild(label);
                mmdUserModelList.appendChild(item);
            });
        } catch (error) {
            console.error('加载MMD用户模型列表失败:', error);
            mmdUserModelList.innerHTML = '<div class="empty-message">加载失败</div>';
        }
    }

    async function deleteSelectedMMDModels() {
        if (selectedDeleteMMDModels.size === 0) return;
        const generation = deleteMMDModelModalGeneration;

        const confirmDelete = await showConfirm(
            `确定要删除选中的 ${selectedDeleteMMDModels.size} 个MMD模型吗？模型文件夹（含纹理）将一并删除，此操作不可恢复。`,
            '删除MMD模型',
            { danger: true }
        );
        if (!confirmDelete) {
            if (generation === deleteMMDModelModalGeneration) {
                syncDeleteModalFocusAfterConfirm(deleteMMDModelModal);
            }
            return;
        }

        if (confirmDeleteMMDBtn) {
            confirmDeleteMMDBtn.disabled = true;
            confirmDeleteMMDBtn.textContent = '删除中...';
        }

        let successCount = 0;
        let failCount = 0;

        for (const modelUrl of selectedDeleteMMDModels) {
            try {
                const result = await RequestHelper.fetchJson('/api/model/mmd/model', {
                    method: 'DELETE',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ url: modelUrl })
                });
                if (result.success) {
                    successCount++;
                } else {
                    console.error(`删除 MMD 模型失败: ${modelUrl}`, result.error);
                    failCount++;
                }
            } catch (error) {
                console.error(`删除 MMD 模型出错: ${modelUrl}`, error);
                failCount++;
            }
        }

        selectedDeleteMMDModels.clear();
        updateConfirmDeleteMMDButton();
        await loadMMDUserModels();
        await loadMMDModels();

        if (successCount > 0) {
            showStatus(`成功删除 ${successCount} 个MMD模型${failCount > 0 ? `，${failCount} 个失败` : ''}`, 3000, failCount > 0 ? 'warning' : 'ok');
        } else if (failCount > 0) {
            showStatus(`删除失败: ${failCount} 个模型`, 3000, 'error');
        }
        if (generation === deleteMMDModelModalGeneration) {
            syncDeleteModalFocusAfterConfirm(deleteMMDModelModal);
        }
    }

    if (deleteMMDModelBtn) {
        deleteMMDModelBtn.addEventListener('click', showDeleteMMDModelModal);
    }
    if (cancelDeleteMMDBtn) {
        cancelDeleteMMDBtn.addEventListener('click', hideDeleteMMDModelModal);
    }
    if (closeDeleteMMDModal) {
        closeDeleteMMDModal.addEventListener('click', hideDeleteMMDModelModal);
    }
    if (confirmDeleteMMDBtn) {
        confirmDeleteMMDBtn.addEventListener('click', deleteSelectedMMDModels);
    }

    // ======================== MMD 动画删除 ========================

    const deleteMMDAnimationModal = document.getElementById('delete-mmd-animation-modal');
    const mmdUserAnimationList = document.getElementById('mmd-user-animation-list');
    const confirmDeleteMMDAnimationBtn = document.getElementById('confirm-delete-mmd-animation-btn');
    const cancelDeleteMMDAnimationBtn = document.getElementById('cancel-delete-mmd-animation-btn');
    const closeDeleteMMDAnimationModal = document.getElementById('close-delete-mmd-animation-modal');
    let selectedDeleteMMDAnimations = new Set();
    let deleteMMDAnimationModalGeneration = 0;

    function showDeleteMMDAnimationModal() {
        if (deleteMMDAnimationModal) {
            deleteMMDAnimationModalGeneration++;
            deleteMMDAnimationModal.style.removeProperty('display');
            deleteMMDAnimationModal.classList.add('show');
            selectedDeleteMMDAnimations.clear();
            updateConfirmDeleteMMDAnimationButton();
            openDeleteModalFocus(deleteMMDAnimationModal, deleteMmdAnimationBtn);
            loadMMDUserAnimations();
        }
    }

    function hideDeleteMMDAnimationModal() {
        if (deleteMMDAnimationModal) {
            const wasOpen = deleteMMDAnimationModal.classList.contains('show');
            deleteMMDAnimationModalGeneration++;
            deleteMMDAnimationModal.classList.remove('show');
            deleteMMDAnimationModal.style.removeProperty('display');
            selectedDeleteMMDAnimations.clear();
            closeDeleteModalFocus(deleteMMDAnimationModal, deleteMmdAnimationBtn, wasOpen);
        }
    }

    function updateConfirmDeleteMMDAnimationButton() {
        if (confirmDeleteMMDAnimationBtn) {
            confirmDeleteMMDAnimationBtn.disabled = selectedDeleteMMDAnimations.size === 0;
            confirmDeleteMMDAnimationBtn.textContent = selectedDeleteMMDAnimations.size > 0
                ? t('live2d.mmdAnimation.deleteSelectedCount', '删除选中 ({{count}})', { count: selectedDeleteMMDAnimations.size })
                : t('live2d.mmdAnimation.deleteSelected', '删除选中');
        }
    }

    async function loadMMDUserAnimations() {
        if (!mmdUserAnimationList) return;
        mmdUserAnimationList.innerHTML = `<div class="empty-message">${t('common.loading', '加载中...')}</div>`;

        try {
            const data = await RequestHelper.fetchJson('/api/model/mmd/animations/list');
            const animations = (data.success && Array.isArray(data.animations)) ? data.animations : [];

            if (animations.length === 0) {
                mmdUserAnimationList.innerHTML = `<div class="empty-message">${t('live2d.mmdAnimation.noUserAnimations', '暂无可删除的用户VMD动画')}</div>`;
                return;
            }

            mmdUserAnimationList.innerHTML = '';

            animations.forEach(anim => {
                const item = document.createElement('div');
                item.className = 'model-item';

                const checkbox = document.createElement('input');
                checkbox.type = 'checkbox';
                checkbox.value = anim.url;
                checkbox.setAttribute('data-name', anim.name);

                const pawmark = document.createElement('i');
                pawmark.className = 'nk-pawmark';
                pawmark.setAttribute('aria-hidden', 'true');

                checkbox.addEventListener('change', () => {
                    if (checkbox.checked) {
                        selectedDeleteMMDAnimations.add(anim.url);
                        window.NekoUI?.flash?.(pawmark);
                    } else {
                        selectedDeleteMMDAnimations.delete(anim.url);
                        window.NekoUI?.flashOff?.(pawmark);
                    }
                    updateConfirmDeleteMMDAnimationButton();
                });

                const label = document.createElement('label');
                label.textContent = `${anim.name} (${anim.filename})`;

                item.appendChild(checkbox);
                item.appendChild(pawmark);
                item.appendChild(label);
                mmdUserAnimationList.appendChild(item);
            });
        } catch (error) {
            console.error('加载VMD动画列表失败:', error);
            mmdUserAnimationList.innerHTML = `<div class="empty-message">${t('common.loadFailed', '加载失败')}</div>`;
        }
    }

    async function deleteSelectedMMDAnimations() {
        if (selectedDeleteMMDAnimations.size === 0) return;
        const generation = deleteMMDAnimationModalGeneration;

        const confirmDelete = await showConfirm(
            t('live2d.mmdAnimation.deleteConfirmMessage', '确定要删除选中的 {{count}} 个VMD动画吗？此操作不可恢复。', { count: selectedDeleteMMDAnimations.size }),
            t('live2d.mmdAnimation.deleteConfirmTitle', '删除VMD动画'),
            { danger: true }
        );
        if (!confirmDelete) {
            if (generation === deleteMMDAnimationModalGeneration) {
                syncDeleteModalFocusAfterConfirm(deleteMMDAnimationModal);
            }
            return;
        }

        if (confirmDeleteMMDAnimationBtn) {
            confirmDeleteMMDAnimationBtn.disabled = true;
            confirmDeleteMMDAnimationBtn.textContent = t('live2d.mmdAnimation.deleting', '删除中...');
        }

        // 保存当前选择的动画URL，用于删除后恢复或重置
        const previousAnimUrl = mmdAnimationSelect ? mmdAnimationSelect.value : '';
        let wasCurrentAnimDeleted = false;

        let successCount = 0;
        let failCount = 0;

        for (const animUrl of selectedDeleteMMDAnimations) {
            try {
                const result = await RequestHelper.fetchJson('/api/model/mmd/animation', {
                    method: 'DELETE',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ url: animUrl })
                });
                if (result.success) {
                    if (window.mmdManager && window.mmdManager.currentAnimationUrl === animUrl) {
                        window.mmdManager.stopAnimation();
                        isMmdAnimationPlaying = false;
                        isMmdIdlePlaying = false;
                        updateMMDAnimationPlayButtonIcon();
                        wasCurrentAnimDeleted = true;
                    }
                    successCount++;
                } else {
                    console.error(`删除 VMD 动画失败: ${animUrl}`, result.error);
                    failCount++;
                }
            } catch (error) {
                console.error(`删除 VMD 动画出错: ${animUrl}`, error);
                failCount++;
            }
        }

        selectedDeleteMMDAnimations.clear();
        updateConfirmDeleteMMDAnimationButton();
        await loadMMDUserAnimations();
        await loadMMDAnimations();

        // 检查之前选择的动画是否还存在
        if (mmdAnimationSelect && previousAnimUrl) {
            const optionExists = Array.from(mmdAnimationSelect.options).some(opt => opt.value === previousAnimUrl);
            if (optionExists) {
                // 动画仍然存在，恢复选择
                mmdAnimationSelect.value = previousAnimUrl;
                updateMMDAnimationSelectButtonText();
            } else {
                // 动画已被删除，确保播放状态完全重置
                if (!wasCurrentAnimDeleted && window.mmdManager) {
                    window.mmdManager.stopAnimation();
                }
                isMmdAnimationPlaying = false;
                isMmdIdlePlaying = false;
                updateMMDAnimationPlayButtonIcon();
                if (playMmdAnimationBtn) playMmdAnimationBtn.disabled = true;
            }
        }

        if (successCount > 0) {
            const msg = failCount > 0 
                ? t('live2d.mmdAnimation.deletePartialSuccess', '成功删除 {{count}} 个VMD动画，{{failed}} 个失败', { count: successCount, failed: failCount })
                : t('live2d.mmdAnimation.deleteSuccess', '成功删除 {{count}} 个VMD动画', { count: successCount });
            showStatus(msg, 3000, failCount > 0 ? 'warning' : 'ok');
        } else if (failCount > 0) {
            showStatus(t('live2d.mmdAnimation.deleteFailed', '删除失败: {{count}} 个动画', { count: failCount }), 3000, 'error');
        }
        if (generation === deleteMMDAnimationModalGeneration) {
            syncDeleteModalFocusAfterConfirm(deleteMMDAnimationModal);
        }
    }

    if (deleteMmdAnimationBtn) {
        deleteMmdAnimationBtn.addEventListener('click', showDeleteMMDAnimationModal);
    }
    if (cancelDeleteMMDAnimationBtn) {
        cancelDeleteMMDAnimationBtn.addEventListener('click', hideDeleteMMDAnimationModal);
    }
    if (closeDeleteMMDAnimationModal) {
        closeDeleteMMDAnimationModal.addEventListener('click', hideDeleteMMDAnimationModal);
    }
    if (confirmDeleteMMDAnimationBtn) {
        confirmDeleteMMDAnimationBtn.addEventListener('click', deleteSelectedMMDAnimations);
    }

    // Live3D 合并模型列表：同时加载 VRM 和 MMD 模型到统一的 vrmModelSelect 下拉
    async function loadLive3DModels() {
        try {
            showStatus(t('live2d.loading', '正在加载模型列表...'));
            const [vrmData, mmdData] = await Promise.all([
                RequestHelper.fetchJson('/api/model/vrm/models'),
                RequestHelper.fetchJson('/api/model/mmd/models')
            ]);
            const vrmModels = (vrmData.success && Array.isArray(vrmData.models)) ? vrmData.models : [];
            const mmdModelsList = (mmdData.success && Array.isArray(mmdData.models)) ? mmdData.models : [];
            if (!vrmModelSelect) return { status: 'refresh_failed' };
            vrmModelSelect.innerHTML = '';

            // 添加 VRM 模型
            vrmModels.forEach(model => {
                // 使用 ModelPathHelper 提取有效的 VRM 路径
                const { path: modelPath, isValid, filename } = ModelPathHelper.extractVrmPath(model);

                if (!isValid || !modelPath) return;

                const validPath = ModelPathHelper.normalizeModelPath(modelPath, 'model');

                const option = document.createElement('option');
                option.value = validPath;
                option.setAttribute('data-path', ModelPathHelper.normalizeModelPath(model.path || modelPath, 'model'));
                option.setAttribute('data-sub-type', 'vrm');
                if (filename) option.setAttribute('data-filename', filename);
                if (model.item_id) option.dataset.itemId = model.item_id;
                // Reopening uses the same registered package label as import refresh.
                const baseName = (model.model_workshop?.install_id && model.display_name) || model.name || filename || validPath;
                option.textContent = baseName;
                vrmModelSelect.appendChild(option);
            });

            // 添加 MMD 模型
            mmdModelsList.forEach(model => {
                const modelPath = model.path || model.url;
                if (!modelPath) return;
                const option = document.createElement('option');
                option.value = modelPath;
                option.setAttribute('data-path', modelPath);
                option.setAttribute('data-sub-type', 'mmd');
                if (model.filename) option.setAttribute('data-filename', model.filename);
                if (model.item_id) option.dataset.itemId = model.item_id;
                const baseName = (model.model_workshop?.install_id && model.display_name) || model.name || model.filename || modelPath.split('/').pop();
                option.textContent = baseName;
                vrmModelSelect.appendChild(option);
            });

            if (vrmModelSelect.options.length > 0) {
                vrmModelSelect.disabled = false;
                if (vrmModelSelectBtn) vrmModelSelectBtn.disabled = false;
            } else {
                vrmModelSelect.innerHTML = `<option value="">${t('live2d.noVRMModelsFound', '未找到可用模型')}</option>`;
            }

            updateVRMModelDropdown();
            updateVRMModelSelectButtonText();
            showStatus(t('live2d.vrmModelListLoaded', '模型列表加载成功'), 2000);

            // 同时更新 mmdModelSelect（供 saveModelToCharacter 等引用）
            if (mmdModelSelect) {
                mmdModelSelect.innerHTML = '';
                mmdModelsList.forEach(model => {
                    const modelPath = model.path || model.url;
                    if (!modelPath) return;
                    const option = document.createElement('option');
                    option.value = modelPath;
                    option.setAttribute('data-path', modelPath);
                    if (model.filename) option.setAttribute('data-filename', model.filename);
                    if (model.item_id) option.dataset.itemId = model.item_id;
                    option.textContent = (model.model_workshop?.install_id && model.display_name) || model.name || model.filename || modelPath.split('/').pop();
                    mmdModelSelect.appendChild(option);
                });
            }
        } catch (error) {
            console.error('加载Live3D模型列表失败:', error);
            if (vrmModelSelect) vrmModelSelect.innerHTML = `<option value="">${t('live2d.loadFailed', '加载失败')}</option>`;
            updateVRMModelDropdown();
            updateVRMModelSelectButtonText();
            showStatus(t('live2d.loadError', `错误: ${error.message}`, { error: error.message }), 5000);
        }
    }

    // 自动选择默认 Live3D 模型，当角色无已配置的 VRM/MMD 模型时使用
    function selectDefaultLive3DModel(options = {}) {
        if (!vrmModelSelect || vrmModelSelect.options.length === 0) return false;
        if ((options.preferredSubType || currentLive3dSubType) === 'mmd') {
            const mmdOption = Array.from(vrmModelSelect.options).find(opt =>
                opt.value && opt.getAttribute('data-sub-type') === 'mmd'
            );
            if (mmdOption) {
                vrmModelSelect.value = mmdOption.value;
                window._modelManagerLoadedFallbackModel = true;
                if (options.suppressChange) {
                    suppressModelManagerChange(() => dispatchModelManagerChange(vrmModelSelect));
                } else {
                    dispatchModelManagerChange(vrmModelSelect);
                }
                console.log('[模型管理] 自动加载默认 MMD 模型:', mmdOption.getAttribute('data-filename') || mmdOption.value);
                return true;
            }
        }
        const defaultFilename = 'sister1.0.vrm';
        const matchedOption = Array.from(vrmModelSelect.options).find(opt => {
            if (!opt.value) return false;
            const optFilename = opt.getAttribute('data-filename') || '';
            return optFilename === defaultFilename || opt.value.includes(defaultFilename);
        });
        if (matchedOption) {
            vrmModelSelect.value = matchedOption.value;
            window._modelManagerLoadedFallbackModel = true;
            if (options.suppressChange) {
                suppressModelManagerChange(() => dispatchModelManagerChange(vrmModelSelect));
            } else {
                dispatchModelManagerChange(vrmModelSelect);
            }
            console.log('[模型管理] 自动加载默认 Live3D 模型:', defaultFilename);
            return true;
        }
        return false;
    }

    // MMD 模型选择事件
    let mmdModelLoadGeneration = 0;
    if (mmdModelSelect) {
        mmdModelSelect.addEventListener('change', async (e) => {
            const modelPath = e.target.value;
            updateMMDModelSelectButtonText();
            if (!modelPath) return;
            if (!isSuppressedModelManagerChangeEvent(e)) {
                userModelSelectionGeneration += 1;
            }
            const mmdLoadGen = ++mmdModelLoadGeneration;
            const mmdLoadSwitchGen = modelDisplaySwitchGeneration;
            const mmdLoadSelectionGen = userModelSelectionGeneration;
            const isMmdLoadSuperseded = (requireManager) => (
                currentModelType !== 'live3d'
                || currentLive3dSubType !== 'mmd'
                || mmdLoadGen !== mmdModelLoadGeneration
                || mmdLoadSwitchGen !== modelDisplaySwitchGeneration
                || mmdLoadSelectionGen !== userModelSelectionGeneration
                || (requireManager && !window.mmdManager)
            );
            const mmdCanvas = document.getElementById('mmd-canvas');
            const loadingSessionId = window._createMMDLoadingSessionId
                ? window._createMMDLoadingSessionId('mmd-manager')
                : `mmd-manager-${Date.now()}`;
            const abortSupersededMmdLoad = () => {
                if (window.MMDLoadingOverlay) {
                    window.MMDLoadingOverlay.end(loadingSessionId);
                }
                if (mmdCanvas) {
                    restoreMMDCanvasForLoadingSession(mmdCanvas, loadingSessionId);
                }
            };
            if (window.MMDLoadingOverlay) {
                window.MMDLoadingOverlay.begin(loadingSessionId, { stage: 'engine' });
            }

            // 加载 MMD 前，隐藏 VRM 容器（VRM/MMD 使用独立画布，仅需 CSS 切换）
            if (vrmContainer) {
                vrmContainer.classList.add('hidden');
                vrmContainer.style.display = 'none';
            }
            // 【修复】清除 VRM canvas 缓存帧，防止旧 VRM 模型在切换窗口期短暂闪现
            if (window.vrmManager && window.vrmManager.renderer) {
                try { window.vrmManager.renderer.clear(); } catch (_) { /* ignore */ }
            }
            // 显示 MMD 容器
            if (mmdContainer) {
                mmdContainer.classList.remove('hidden');
                mmdContainer.style.display = 'block';
            }
            if (mmdCanvas) {
                // 预览页加载 MMD 时，物理初始化会持续一段时间；
                // 在 ready 之前保持 canvas 不可见，避免模型从 overlay 背后透出。
                markMMDCanvasLoadingSession(mmdCanvas, loadingSessionId);
            }

            try {
                // 等待 MMD 模块加载
                // 注意：必须等 mmdModuleLoaded 为 true，不能只检查 MMDManager 是否存在。
                // 并行加载时 MMDManager 可能先于 MMDAnimation 定义，
                // 此时 new MMDManager() 的 _initModules 会跳过 animationModule。
                if (!window.mmdModuleLoaded) {
                    showStatusForMMDLoadingSession(mmdCanvas, loadingSessionId, t('mmd.moduleLoading', '正在加载MMD模块...'), 0);
                    if (window._waitForMMDModules) {
                        await window._waitForMMDModules(8000);
                    } else {
                        await new Promise((resolve, reject) => {
                            if (window.mmdModuleLoaded) return resolve();
                            const failedModules = window._mmdModulesFailed || window.mmdModulesFailed;
                            if (failedModules) {
                                const modules = Array.isArray(failedModules) ? failedModules.join(', ') : failedModules;
                                return reject(new Error(`MMD modules failed: ${modules}`));
                            }

                            let timeoutId = null;
                            const cleanup = () => {
                                if (timeoutId) {
                                    clearTimeout(timeoutId);
                                    timeoutId = null;
                                }
                                window.removeEventListener('mmd-modules-ready', onReady);
                                window.removeEventListener('mmd-modules-failed', onFailed);
                            };
                            const onReady = () => {
                                cleanup();
                                resolve();
                            };
                            const onFailed = (event) => {
                                cleanup();
                                const failed = event?.detail?.failedModules || window._mmdModulesFailed || window.mmdModulesFailed || [];
                                const modules = Array.isArray(failed) ? failed.join(', ') : failed;
                                reject(new Error(`MMD modules failed: ${modules}`));
                            };

                            window.addEventListener('mmd-modules-ready', onReady, { once: true });
                            window.addEventListener('mmd-modules-failed', onFailed, { once: true });
                            timeoutId = setTimeout(() => {
                                cleanup();
                                reject(new Error('MMD Module Load Timeout'));
                            }, 8000);
                        });
                    }
                    if (isMmdLoadSuperseded(false)) {
                        abortSupersededMmdLoad();
                        return;
                    }
                }

                // 初始化 mmdManager（如果尚未存在）
                if (!window.mmdManager && typeof window.initMMDModel === 'function') {
                    await window.initMMDModel();
                    if (isMmdLoadSuperseded(false)) {
                        abortSupersededMmdLoad();
                        return;
                    }
                } else if (!window.mmdManager && typeof window.MMDManager !== 'undefined') {
                    window.mmdManager = new window.MMDManager();
                }

                if (!window.mmdManager) {
                    if (isMmdLoadSuperseded(false)) {
                        abortSupersededMmdLoad();
                        return;
                    }
                    if (window.MMDLoadingOverlay) {
                        window.MMDLoadingOverlay.fail(loadingSessionId, {
                            detail: t('mmd.managerInitFailed', 'MMD管理器初始化失败')
                        });
                    }
                    showStatusForMMDLoadingSession(mmdCanvas, loadingSessionId, t('mmd.managerInitFailed', 'MMD管理器初始化失败'), 3000);
                    return;
                }

                showStatusForMMDLoadingSession(mmdCanvas, loadingSessionId, t('mmd.modelLoading', '正在加载MMD模型...'), 0);
                if (mmdContainer) mmdContainer.classList.remove('hidden');

                // 在加载新模型前，重置动画播放状态
                stopIdleRotation('mmd');
                if (window.mmdManager) {
                    window.mmdManager.stopAnimation();
                    isMmdAnimationPlaying = false;
                    isMmdIdlePlaying = false;
                    updateMMDAnimationPlayButtonIcon();
                }
                if (playMmdAnimationBtn) playMmdAnimationBtn.disabled = true;

                if (!window.mmdManager.scene) {
                    await window.mmdManager.init('mmd-canvas', 'mmd-container');
                    if (isMmdLoadSuperseded(true)) {
                        abortSupersededMmdLoad();
                        return;
                    }
                }
                // 预置物理开关，避免 loadModel 时使用默认的 true
                // 等待进行中的设置加载完成，避免读到过期的 localStorage
                if (_mmdSettingsLoadPromise) {
                    await _mmdSettingsLoadPromise;
                    if (isMmdLoadSuperseded(true)) {
                        abortSupersededMmdLoad();
                        return;
                    }
                }
                try {
                    if (window.MMDLoadingOverlay) {
                        window.MMDLoadingOverlay.update(loadingSessionId, { stage: 'settings' });
                    }
                    const savedMmdSettings = localStorage.getItem('mmdSettings');
                    if (savedMmdSettings) {
                        const s = JSON.parse(savedMmdSettings);
                        if (s.physics?.enabled != null) {
                            window.mmdManager.enablePhysics = !!s.physics.enabled;
                        }
                    }
                } catch (e) { /* ignore */ }
                if (window.MMDLoadingOverlay) {
                    window.MMDLoadingOverlay.update(loadingSessionId, { stage: 'model' });
                }
                await window.mmdManager.loadModel(modelPath, { loadingSessionId });
                if (isMmdLoadSuperseded(true)) {
                    abortSupersededMmdLoad();
                    return;
                }
                window.dispatchEvent(new Event('wardrobe:3d-ready'));
                if (vrmModelSelect.value === modelPath) {
                    reportWardrobePreview(vrmModelSelect.selectedOptions[0], !isSuppressedModelManagerChangeEvent(e));
                }
                showStatusForMMDLoadingSession(mmdCanvas, loadingSessionId, t('mmd.modelLoaded', 'MMD模型加载成功'), 2000);

                // 加载后立即播内置 wait03 防 T-pose; 用户保存的 idle 选择
                // 由 loadCharacterLighting 恢复后通过 startIdleRotation 覆盖
                try {
                    if (window.MMDLoadingOverlay) {
                        window.MMDLoadingOverlay.update(loadingSessionId, { stage: 'idle' });
                    }
                    await window.mmdManager.loadAnimation('/static/mmd/animation/wait03.vmd');
                    if (isMmdLoadSuperseded(true)) {
                        abortSupersededMmdLoad();
                        return;
                    }
                    window.mmdManager.playAnimation();
                    isMmdIdlePlaying = true;
                    if (playMmdAnimationBtn) playMmdAnimationBtn.disabled = false;
                } catch (e) {
                    if (isMmdLoadSuperseded(false)) {
                        abortSupersededMmdLoad();
                        return;
                    }
                    console.warn('[MMD] 播放 wait03 待机动作失败:', e);
                }

                await loadCharacterLighting({ isMmdSuperseded: () => isMmdLoadSuperseded(true) });
                if (isMmdLoadSuperseded(true)) {
                    abortSupersededMmdLoad();
                    return;
                }
                if (window.MMDLoadingOverlay) {
                    window.MMDLoadingOverlay.update(loadingSessionId, { stage: 'done' });
                }
                if (window._waitForMMDRenderFrame) {
                    await window._waitForMMDRenderFrame(window.mmdManager);
                    if (isMmdLoadSuperseded(false)) {
                        abortSupersededMmdLoad();
                        return;
                    }
                }
                if (window.MMDLoadingOverlay) {
                    window.MMDLoadingOverlay.end(loadingSessionId);
                }
                restoreMMDCanvasForLoadingSession(mmdCanvas, loadingSessionId);
            } catch (error) {
                if (isMmdLoadSuperseded(false)) {
                    abortSupersededMmdLoad();
                    return;
                }
                console.error('加载MMD模型失败:', error);
                if (window.MMDLoadingOverlay) {
                    window.MMDLoadingOverlay.fail(loadingSessionId, {
                        detail: error?.message || String(error)
                    });
                }
                showStatusForMMDLoadingSession(
                    mmdCanvas,
                    loadingSessionId,
                    t('mmd.modelLoadFailed', 'MMD模型加载失败: {{error}}', { error: error.message }),
                    3000
                );
            }
        });
    }

    // MMD 动画选择事件
    if (mmdAnimationSelect) {
        mmdAnimationSelect.addEventListener('change', async (e) => {
            const animPath = e.target.value;
            updateMMDAnimationSelectButtonText();

            // 如果选择的是第一个选项（空值），完全重置播放状态
            if (!animPath) {
                if (window.mmdManager) {
                    window.mmdManager.stopAnimation();
                }
                isMmdAnimationPlaying = false;
                updateMMDAnimationPlayButtonIcon();
                if (playMmdAnimationBtn) playMmdAnimationBtn.disabled = true;
                return;
            }

            // 无动作选项：停止当前播放的 MMD 动画，并重置 idle 状态避免状态污染
            // stopAnimation() 会停掉当前待机动画，但 isMmdIdlePlaying 仍保持旧值；
            // 下一次启动 idle rotation 时可能把 stale currentAnimationUrl 当成仍在播放，
            // 导致跳过首次播放/监听器注册。因此需要同步重置 isMmdIdlePlaying。
            if (animPath === '_no_motion_') {
                if (window.mmdManager) {
                    window.mmdManager.stopAnimation();
                    isMmdAnimationPlaying = false;
                    updateMMDAnimationPlayButtonIcon();
                    showStatus(t('live2d.motionStopped', '动作已停止'), 1000);
                }
                if (playMmdAnimationBtn) playMmdAnimationBtn.disabled = true;
                isMmdIdlePlaying = false; // 重置 idle 状态，避免下一次 idle 轮换误判
                stopIdleRotation('mmd');
                return;
            }

            if (!window.mmdManager) return;

            try {
                // 不在此处 stopAnimation — loadAnimation 内部会清理旧动画
                // 保持旧动画播放直到新动画加载完成，避免 T-pose 闪烁
                showStatus(t('live2d.mmdAnimation.loading', '正在加载VMD动画...'), 0);
                await window.mmdManager.loadAnimation(animPath);
                if (playMmdAnimationBtn) playMmdAnimationBtn.disabled = false;
                // 加载成功后自动播放
                window.mmdManager.playAnimation();
                isMmdAnimationPlaying = true;
                updateMMDAnimationPlayButtonIcon();
                showStatus(t('live2d.mmdAnimation.playing', 'VMD动画开始播放'), 2000);
            } catch (error) {
                console.error('加载VMD动画失败:', error);
                showStatus(t('live2d.mmdAnimation.loadFailed', 'VMD动画加载失败: {{error}}', { error: error.message }), 3000);
                if (playMmdAnimationBtn) playMmdAnimationBtn.disabled = true;
            }
        });
    }

    // 更新MMD动画播放按钮图标（仅反映手动预览状态，idle 不影响按钮）
    function updateMMDAnimationPlayButtonIcon() {
        if (!playMmdAnimationBtn) return;
        playMmdAnimationBtn.classList.toggle('is-playing', Boolean(isMmdAnimationPlaying));
        const icon = playMmdAnimationBtn.querySelector('.mmd-animation-play-icon');
        if (icon) {
            if (isMmdAnimationPlaying) {
                icon.src = '/static/icons/vrm_pause_icon.png?v=1';
            } else {
                icon.src = '/static/icons/motion_play_icon.png?v=1';
            }
        }
        setButtonAccessibilityLabel(
            playMmdAnimationBtn,
            '.mmd-animation-play-icon',
            isMmdAnimationPlaying ? 'common.pause' : 'common.play',
            isMmdAnimationPlaying ? '暂停' : '播放'
        );
    }

    // 播放/停止 MMD 动画
    if (playMmdAnimationBtn) {
        playMmdAnimationBtn.addEventListener('click', async () => {
            if (!window.mmdManager || !mmdAnimationSelect || !mmdAnimationSelect.value) {
                showStatus(t('live2d.mmdAnimation.selectFirst', '请先选择VMD动画'), 2000);
                return;
            }

            if (isMmdAnimationPlaying) {
                window.mmdManager.stopAnimation();
                isMmdAnimationPlaying = false;
                updateMMDAnimationPlayButtonIcon();
                showStatus(t('live2d.mmdAnimation.stopped', 'VMD动画已停止'), 2000);
                // 恢复 idle 轮换 (空选择时保持静止)
                const mmdIdleUrls = getSelectedIdleAnimations('mmd-idle-animation-multiselect');
                if (mmdIdleUrls.length > 0) startIdleRotation('mmd', mmdIdleUrls);
            } else {
                stopIdleRotation('mmd');
                // 加载用户选中的动画 (idle rotation 可能已替换为 idle clip)
                try {
                    await window.mmdManager.loadAnimation(mmdAnimationSelect.value);
                    window.mmdManager.playAnimation();
                    isMmdAnimationPlaying = true;
                    updateMMDAnimationPlayButtonIcon();
                    showStatus(t('live2d.mmdAnimation.playing', 'VMD动画开始播放'), 2000);
                } catch (e) {
                    console.warn('[MMD] 加载手动动画失败:', e);
                    showStatus(t('live2d.mmdAnimation.playFailed', '播放动画失败'), 2000);
                }
            }
        });
    }

    // MMD 模型下拉按钮点击与键盘交互（同步 .is-open / aria-expanded 与 DropdownManager 互斥）
    if (mmdModelSelectBtn && mmdModelDropdown) {
        mmdModelSelectBtn.setAttribute('aria-haspopup', 'listbox');
        mmdModelSelectBtn.setAttribute('aria-expanded', 'false');
        if (mmdModelDropdown.id) {
            mmdModelSelectBtn.setAttribute('aria-controls', mmdModelDropdown.id);
        }
        mmdModelDropdown.setAttribute('role', 'listbox');
        if (mmdModelSelectBtn.id) {
            mmdModelDropdown.setAttribute('aria-labelledby', mmdModelSelectBtn.id);
        }

        const focusMmdOptionAt = (items, index) => {
            if (!items.length) return;
            const normalized = ((index % items.length) + items.length) % items.length;
            items.forEach((el, i) => { el.tabIndex = i === normalized ? 0 : -1; });
            items[normalized].focus({ preventScroll: true });
            items[normalized].scrollIntoView?.({ block: 'nearest' });
        };

        const openMmdModelDropdown = (focusTarget = 'selected') => {
            if (mmdModelSelectBtn.disabled) return;
            DropdownManager.hideAll();
            updateMMDModelDropdown();
            mmdModelDropdown.style.display = 'block';
            mmdModelSelectBtn.parentElement?.classList.add('is-open');
            mmdModelSelectBtn.setAttribute('aria-expanded', 'true');
            stopMmdModelFloat = window.NekoUI?.floatMenu?.(mmdModelDropdown, mmdModelSelectBtn, {
                maxHeight: 228,
                onLost: () => hideMMDModelDropdown({ restoreFocus: false })
            }) || null;
            const items = Array.from(mmdModelDropdown.querySelectorAll('.dropdown-item[role="option"]'));
            if (items.length) {
                let idx = 0;
                if (focusTarget === 'last') {
                    idx = items.length - 1;
                } else if (focusTarget === 'selected') {
                    const sel = items.findIndex((el) => el.getAttribute('aria-selected') === 'true');
                    idx = sel >= 0 ? sel : 0;
                }
                focusMmdOptionAt(items, idx);
            }
        };

        mmdModelSelectBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            if (mmdModelSelectBtn.disabled) return;
            const isOpen = mmdModelDropdown.style.display === 'block';
            if (isOpen) {
                hideMMDModelDropdown({ restoreFocus: true });
            } else {
                openMmdModelDropdown('selected');
            }
        });

        mmdModelSelectBtn.addEventListener('keydown', (e) => {
            if (mmdModelSelectBtn.disabled) return;
            const isOpen = mmdModelDropdown.style.display === 'block';
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                e.preventDefault();
                e.stopPropagation();
                openMmdModelDropdown(e.key === 'ArrowUp' ? 'last' : 'selected');
            } else if (e.key === 'Escape' && isOpen) {
                e.preventDefault();
                e.stopPropagation();
                hideMMDModelDropdown({ restoreFocus: true });
            }
        });

        mmdModelDropdown.addEventListener('keydown', (e) => {
            const items = Array.from(mmdModelDropdown.querySelectorAll('.dropdown-item[role="option"]'));
            if (e.key === 'Escape') {
                e.preventDefault();
                e.stopPropagation();
                hideMMDModelDropdown({ restoreFocus: true });
                return;
            }
            if (e.key === 'Tab') {
                hideMMDModelDropdown({ restoreFocus: false });
                return;
            }
            if (!items.length) return;
            const idx = items.indexOf(document.activeElement);
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                e.stopPropagation();
                focusMmdOptionAt(items, idx >= 0 ? idx + 1 : 0);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                e.stopPropagation();
                focusMmdOptionAt(items, idx >= 0 ? idx - 1 : items.length - 1);
            } else if (e.key === 'Home') {
                e.preventDefault();
                e.stopPropagation();
                focusMmdOptionAt(items, 0);
            } else if (e.key === 'End') {
                e.preventDefault();
                e.stopPropagation();
                focusMmdOptionAt(items, items.length - 1);
            } else if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                e.stopPropagation();
                const target = idx >= 0 ? items[idx] : items[0];
                if (target) target.click();
            }
        });

        if (typeof DropdownManager !== 'undefined' && typeof DropdownManager.registerExternalHide === 'function') {
            DropdownManager.registerExternalHide(() => hideMMDModelDropdown({ restoreFocus: false }));
        }

        document.addEventListener('click', (e) => {
            if (!mmdModelSelectBtn.contains(e.target) && !mmdModelDropdown.contains(e.target)) {
                hideMMDModelDropdown({ restoreFocus: false });
            }
        });
    }

    // MMD 动画下拉按钮点击事件已由 DropdownManager 处理

    // 加载 VRM 表情列表
    function loadVRMExpressions() {
        if (!vrmExpressionSelect || !vrmManager || !vrmManager.expression) return;

        const expressions = vrmManager.expression.getExpressionList();

        vrmExpressionSelect.innerHTML = '';
        const noExpressionOption = document.createElement('option');
        noExpressionOption.value = '_no_expression_';
        noExpressionOption.textContent = t('live2d.noExpression', '无表情');
        vrmExpressionSelect.appendChild(noExpressionOption);

        if (expressions.length > 0) {
            expressions.forEach(name => {
                const opt = document.createElement('option');
                opt.value = name;
                opt.textContent = name;
                vrmExpressionSelect.appendChild(opt);
            });
            vrmExpressionSelect.disabled = false;
            if (vrmExpressionSelectBtn) {
                vrmExpressionSelectBtn.disabled = false;
            }
            // 播放按钮保持禁用，直到用户选择一个表情
            if (triggerVrmExpressionBtn) triggerVrmExpressionBtn.disabled = true;
            vrmExpressionSelect.value = '_no_expression_';
            updateVRMExpressionDropdown();
            updateVRMExpressionSelectButtonText();
        } else {
            vrmExpressionSelect.innerHTML = `<option value="">${t('live2d.vrmExpression.noExpressions', '无可用表情')}</option>`;
            vrmExpressionSelect.disabled = true;
            if (vrmExpressionSelectBtn) {
                vrmExpressionSelectBtn.disabled = true;
            }
            updateVRMExpressionDropdown();
            updateVRMExpressionSelectButtonText();
        }
    }

    // 更新VRM表情下拉菜单
    function updateVRMExpressionDropdown() {
        if (!vrmExpressionDropdown || !vrmExpressionSelect) return;
        vrmExpressionDropdown.innerHTML = '';
        const selectedOption = vrmExpressionSelect.options[vrmExpressionSelect.selectedIndex] || null;
        Array.from(vrmExpressionSelect.options).forEach((option, optionIndex) => {
            const isSelected = option === selectedOption;
            const item = document.createElement('div');
            item.className = 'dropdown-item';
            item.dataset.value = option.value;
            item.dataset.optionIndex = String(optionIndex);
            item.setAttribute('role', 'option');
            item.setAttribute('aria-selected', isSelected ? 'true' : 'false');
            item.tabIndex = isSelected ? 0 : -1;
            const textSpan = document.createElement('span');
            textSpan.className = 'dropdown-item-text';
            const text = option.textContent || option.value || '';
            textSpan.textContent = text;
            textSpan.setAttribute('data-text', text);
            item.appendChild(textSpan);
            item.addEventListener('click', (e) => {
                e.stopPropagation();
                vrmExpressionSelect.selectedIndex = optionIndex;
                vrmExpressionSelect.dispatchEvent(new Event('change', { bubbles: true }));
                vrmExpressionDropdown.style.display = 'none';
                vrmExpressionSelectBtn?.parentElement?.classList.remove('is-open');
                vrmExpressionSelectBtn?.setAttribute('aria-expanded', 'false');
                vrmExpressionSelectBtn?.focus?.({ preventScroll: true });
            });
            vrmExpressionDropdown.appendChild(item);
        });
    }

    // 更新VRM表情选择器按钮文字
    function updateVRMExpressionSelectButtonText() {
        if (vrmExpressionManager) {
            vrmExpressionManager.updateButtonText();
        }
    }
    // VRM表情选择按钮点击事件已由 DropdownManager 处理

    // VRM表情选择事件
    if (vrmExpressionSelect) {
        vrmExpressionSelect.addEventListener('change', async (e) => {
            const selectedValue = e.target.value;

            // 空值仅作为无可用表情/异常状态兜底；正常列表不再提供"选择表情"选项。
            if (selectedValue === '') {
                showStatus(t('live2d.vrmExpression.builtInOnly', 'VRM表情通常是模型内置的，无法单独上传'), 3000);
                e.target.value = '_no_expression_';
                updateVRMExpressionSelectButtonText();
                // 禁用播放按钮
                if (triggerVrmExpressionBtn) {
                    triggerVrmExpressionBtn.disabled = true;
                }
                return;
            }

            // 无表情选项：清除 VRM 表情
            if (selectedValue === '_no_expression_') {
                if (vrmManager && vrmManager.expression) {
                    vrmManager.expression.resetBaseExpression();
                    isVrmExpressionPlaying = false;
                    updateVRMExpressionPlayButtonIcon();
                    showStatus(t('live2d.expressionCleared', '表情已清除'), 1000);
                }
                if (triggerVrmExpressionBtn) triggerVrmExpressionBtn.disabled = true;
                return;
            }

            updateVRMExpressionSelectButtonText();
            const expressionName = e.target.value;
            if (expressionName && triggerVrmExpressionBtn) {
                triggerVrmExpressionBtn.disabled = false;
                // 切换表情时，如果正在播放，先停止
                if (isVrmExpressionPlaying && vrmManager && vrmManager.expression) {
                    vrmManager.expression.resetBaseExpression();
                    isVrmExpressionPlaying = false;
                    updateVRMExpressionPlayButtonIcon();
                }
            } else {
                if (triggerVrmExpressionBtn) triggerVrmExpressionBtn.disabled = true;
                // 如果没有选择表情，停止播放
                if (isVrmExpressionPlaying && vrmManager && vrmManager.expression) {
                    vrmManager.expression.resetBaseExpression();
                    isVrmExpressionPlaying = false;
                    updateVRMExpressionPlayButtonIcon();
                }
            }
        });
    }

    // 更新VRM表情播放按钮图标
    function updateVRMExpressionPlayButtonIcon() {
        if (!triggerVrmExpressionBtn) return;
        triggerVrmExpressionBtn.classList.toggle('is-playing', Boolean(isVrmExpressionPlaying));
        const icon = triggerVrmExpressionBtn.querySelector('.vrm-expression-play-icon');
        if (icon) {
            if (isVrmExpressionPlaying) {
                // 显示暂停图标
                icon.src = '/static/icons/vrm_pause_icon.png?v=1';
            } else {
                // 显示播放图标
                icon.src = '/static/icons/motion_play_icon.png?v=1';
            }
        }
        setButtonAccessibilityLabel(
            triggerVrmExpressionBtn,
            '.vrm-expression-play-icon',
            isVrmExpressionPlaying ? 'common.pause' : 'common.play',
            isVrmExpressionPlaying ? '暂停' : '播放'
        );
    }

    // VRM表情播放/暂停按钮点击事件
    if (triggerVrmExpressionBtn) {
        triggerVrmExpressionBtn.addEventListener('click', () => {
            const name = vrmExpressionSelect.value;
            if (!name || name === '_no_expression_') {
                showStatus(t('live2d.vrmExpression.selectFirst', '请先选择一个表情'));
                return;
            }

            if (isVrmExpressionPlaying) {
                // 当前正在播放，点击后停止
                if (vrmManager && vrmManager.expression) {
                    vrmManager.expression.resetBaseExpression();
                    isVrmExpressionPlaying = false;
                    updateVRMExpressionPlayButtonIcon();
                    showStatus(t('live2d.vrmExpression.stopped', '表情已停止'), 2000);
                }
            } else {
                // 当前未播放，点击后播放
                if (vrmManager && vrmManager.expression) {
                    // 【修改】手动播放时禁用自动回到 neutral，保持表情直到手动停止
                    vrmManager.expression.autoReturnToNeutral = false;
                    vrmManager.expression.setBaseExpression(name);
                    isVrmExpressionPlaying = true;
                    updateVRMExpressionPlayButtonIcon();
                    showStatus(t('live2d.vrmExpression.playing', `正在播放表情: ${name}`, { name: name }), 2000);
                }
            }
        });
    }

    // 点击外部关闭下拉菜单已由 DropdownManager 处理

    // VRM 打光控制 (已简化)
    const ambientLightSlider = document.getElementById('ambient-light-slider');
    const mainLightSlider = document.getElementById('main-light-slider');
    const exposureSlider = document.getElementById('exposure-slider');
    const tonemappingSelect = document.getElementById('tonemapping-select');
    const vrmIdleAnimationMultiselect = document.getElementById('vrm-idle-animation-multiselect');
    const ambientLightValue = document.getElementById('ambient-light-value');
    const mainLightValue = document.getElementById('main-light-value');
    const exposureValue = document.getElementById('exposure-value');

    // 隐藏的辅助光控件 (保留引用以防报错，但不添加逻辑或保持静默)
    const fillLightSlider = document.getElementById('fill-light-slider');
    const rimLightSlider = document.getElementById('rim-light-slider');
    const topLightSlider = document.getElementById('top-light-slider');
    const bottomLightSlider = document.getElementById('bottom-light-slider');
    const fillLightValue = document.getElementById('fill-light-value');
    const rimLightValue = document.getElementById('rim-light-value');
    const topLightValue = document.getElementById('top-light-value');
    const bottomLightValue = document.getElementById('bottom-light-value');
    // 环境光滑块
    if (ambientLightSlider && ambientLightValue) {
        ambientLightSlider.addEventListener('input', (e) => {
            const value = parseFloat(e.target.value);
            ambientLightValue.textContent = value.toFixed(2);
            if (vrmManager && vrmManager.ambientLight) {
                vrmManager.ambientLight.intensity = value;
            }
            window.hasUnsavedChanges = true;
        });
    }

    // 主光源滑块
    if (mainLightSlider && mainLightValue) {
        mainLightSlider.addEventListener('input', (e) => {
            const value = parseFloat(e.target.value);
            mainLightValue.textContent = value.toFixed(2);
            if (vrmManager && vrmManager.mainLight) {
                vrmManager.mainLight.intensity = value;
            }
            window.hasUnsavedChanges = true;
        });
    }

    // 补光滑块
    if (fillLightSlider && fillLightValue) {
        fillLightSlider.addEventListener('input', (e) => {
            const value = parseFloat(e.target.value);
            fillLightValue.textContent = value.toFixed(2);
            if (vrmManager && vrmManager.fillLight) {
                vrmManager.fillLight.intensity = value;
            }
        });
    }

    // 轮廓光滑块
    if (rimLightSlider && rimLightValue) {
        rimLightSlider.addEventListener('input', (e) => {
            const value = parseFloat(e.target.value);
            rimLightValue.textContent = value.toFixed(2);
            if (vrmManager && vrmManager.rimLight) {
                vrmManager.rimLight.intensity = value;
            }
        });
    }

    // 顶光滑块
    if (topLightSlider && topLightValue) {
        topLightSlider.addEventListener('input', (e) => {
            const value = parseFloat(e.target.value);
            topLightValue.textContent = value.toFixed(2);
            if (vrmManager && vrmManager.topLight) {
                vrmManager.topLight.intensity = value;
            }
        });
    }

    // 底光滑块
    if (bottomLightSlider && bottomLightValue) {
        bottomLightSlider.addEventListener('input', (e) => {
            const value = parseFloat(e.target.value);
            bottomLightValue.textContent = value.toFixed(2);
            if (vrmManager && vrmManager.bottomLight) {
                vrmManager.bottomLight.intensity = value;
            }
        });
    }

    // 曝光滑块
    if (exposureSlider && exposureValue) {
        exposureSlider.addEventListener('input', (e) => {
            const value = parseFloat(e.target.value);
            exposureValue.textContent = value.toFixed(2);
            if (vrmManager && vrmManager.renderer) {
                vrmManager.renderer.toneMappingExposure = value;
            }
            window.hasUnsavedChanges = true;
        });
    }

    // 色调映射选择器
    if (tonemappingSelect) {
        tonemappingSelect.addEventListener('change', (e) => {
            const value = parseInt(e.target.value);
            if (vrmManager && vrmManager.renderer) {
                vrmManager.renderer.toneMapping = value;
                // 需要更新材质才能生效
                if (vrmManager.currentModel?.vrm?.scene) {
                    vrmManager.currentModel.vrm.scene.traverse((obj) => {
                        if (obj.material) {
                            obj.material.needsUpdate = true;
                        }
                    });
                }
            }
            // 无色调映射时禁用曝光滑块
            const isNoToneMapping = value === 0;
            if (exposureSlider) {
                exposureSlider.disabled = isNoToneMapping;
                exposureSlider.style.opacity = isNoToneMapping ? '0.5' : '1';
            }
            if (exposureValue) {
                exposureValue.style.opacity = isNoToneMapping ? '0.5' : '1';
            }
            window.hasUnsavedChanges = true;
        });
    }

    // VRM 描边粗细 — 共用 helper
    function applyVrmOutlineWidth(scale) {
        const label = document.getElementById('vrm-outline-width-value');
        if (label) label.textContent = scale.toFixed(2);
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

    const vrmOutlineWidthSlider = document.getElementById('vrm-outline-width-slider');
    if (vrmOutlineWidthSlider) {
        vrmOutlineWidthSlider.addEventListener('input', (e) => {
            applyVrmOutlineWidth(parseFloat(e.target.value));
            window.hasUnsavedChanges = true;
        });
    }

    // ===== 待机动作多选：工具函数 =====

    /** 从多选容器中获取所有已勾选的动画 URL 列表 */
    function getSelectedIdleAnimations(containerId) {
        const container = document.getElementById(containerId);
        if (!container) return [];
        return Array.from(container.querySelectorAll('.idle-animation-options input[type="checkbox"]:checked'))
            .map(cb => cb.value)
            .filter(Boolean);
    }

    /** 设置多选容器中的勾选状态 */
    function setSelectedIdleAnimations(containerId, urls) {
        const container = document.getElementById(containerId);
        if (!container) return;
        const available = new Set(Array.from(
            container.querySelectorAll('.idle-animation-options input[type="checkbox"]')
        ).map(cb => cb.value));
        const urlSet = new Set((Array.isArray(urls) ? urls : (urls ? [urls] : []))
            .map(url => normalizeBundledVrmAnimationUrl(url, available)));
        container.querySelectorAll('.idle-animation-options input[type="checkbox"]').forEach(cb => {
            cb.checked = urlSet.has(cb.value);
        });
        updateIdleMultiselectHeader(container);
    }

    /** 更新多选 header 显示已选项 tag */
    function updateIdleMultiselectHeader(container) {
        const header = container.querySelector('.multiselect-header');
        if (!header) return;
        const checked = container.querySelectorAll('.idle-animation-options input[type="checkbox"]:checked');
        header.innerHTML = '';
        if (checked.length === 0) {
            const hint = document.createElement('span');
            hint.className = 'selected-text';
            const type = container.dataset.type;
            hint.textContent = t(`${type === 'mmd' ? 'mmd' : 'vrm'}.idleAnimation.selectHint`, '选择待机动作');
            header.appendChild(hint);
        } else {
            checked.forEach(cb => {
                const label = cb.closest('.multiselect-item')?.querySelector('span')?.textContent || cb.value.split('/').pop();
                const tag = document.createElement('span');
                tag.className = 'selected-tag';
                tag.textContent = label;
                header.appendChild(tag);
            });
        }
    }

    /** 切换多选下拉展开/收起 */
    function toggleIdleMultiselect(event) {
        const ms = event.currentTarget.closest('.idle-animation-multiselect');
        if (!ms) return;
        const wasActive = ms.classList.contains('active');
        // 关闭所有待机动作多选
        document.querySelectorAll('.idle-animation-multiselect').forEach(el => {
            el.classList.remove('active', 'open-up', 'open-down');
            const h = el.querySelector('.multiselect-header');
            if (h) h.setAttribute('aria-expanded', 'false');
        });
        if (!wasActive) {
            // 判断向上/向下展开
            const rect = ms.getBoundingClientRect();
            const spaceBelow = window.innerHeight - rect.bottom;
            if (spaceBelow < 220) {
                ms.classList.add('active', 'open-up');
            } else {
                ms.classList.add('active', 'open-down');
            }
            ms.querySelector('.multiselect-header')?.setAttribute('aria-expanded', 'true');
        }
        event.stopPropagation();
    }

    // 点击外部关闭待机动作多选
    window.addEventListener('click', () => {
        document.querySelectorAll('.idle-animation-multiselect').forEach(ms => {
            ms.classList.remove('active', 'open-up', 'open-down');
            const h = ms.querySelector('.multiselect-header');
            if (h) h.setAttribute('aria-expanded', 'false');
        });
    });

    /** 清理 loop 事件监听器 */
    function _cleanupIdleLoopListener(type) {
        if (_idleLoopCleanup[type]) {
            _idleLoopCleanup[type]();
            _idleLoopCleanup[type] = null;
        }
    }

    /**
     * 冻结 MMD 物理以渡过待机动作切换。
     *
     * 【012 crossfade 后更新】：crossfade 系统提供骨骼级平滑混合，物理系统不再看到
     * 单帧大位移，因此 freeze/reset/unfreeze 机制不再需要。
     * 保留函数签名以兼容调用方，但内部改为 no-op。
     *
     * 旧行为（已移除）：禁用物理 → 250ms 后 physics.reset() → 恢复物理。
     * 问题：physics.reset() 清零惯性状态，反而导致物理跳变。
     */
    function _freezeMmdIdlePhysics() {
        // no-op: crossfade 的平滑骨骼混合不需要冻结物理
    }

    /**
     * 把 MMDPhysics 初始态对齐到当前骨架姿态，再按 savedState 恢复 enablePhysics。
     *
     * 【012 crossfade 后更新】：不再调用 physics.reset()。
     * crossfade 期间骨骼逐帧平滑变化，物理系统自然跟随，无需重置。
     * physics.reset() 会清零惯性状态导致跳变——正是我们要消除的问题。
     * 仅恢复 enablePhysics 状态（如果之前被冻结过）。
     */
    function _alignAndRestoreMmdIdlePhysics() {
        try {
            const mmd = window.mmdManager;
            // 恢复物理启用状态（兼容旧的 freeze 调用）
            if (_idleMmdPhysicsSavedState.mmd === true && mmd) {
                mmd.enablePhysics = true;
            }
            _idleMmdPhysicsSavedState.mmd = null;
        } catch (err) {
            console.warn('[MMD IdleAnimation] 恢复物理失败:', err);
        }
    }

    /** 延迟恢复物理启用状态。
     * 【012 crossfade 后更新】：不再需要延迟——crossfade 是平滑的，
     * 但保留延迟机制以防万一（恢复 enablePhysics 是幂等的）。
     */
    function _scheduleRestoreMmdIdlePhysics() {
        if (_idleMmdPhysicsRestoreTimer.mmd) {
            clearTimeout(_idleMmdPhysicsRestoreTimer.mmd);
        }
        _idleMmdPhysicsRestoreTimer.mmd = setTimeout(() => {
            _idleMmdPhysicsRestoreTimer.mmd = null;
            _alignAndRestoreMmdIdlePhysics();
        }, IDLE_MMD_PHYSICS_RESTORE_MS);
    }

    // ═══════════════════ 待机动作视觉渐隐渐显 ═══════════════════
    // 每个材质保存 {mat, origOpacity, origTransparent}，tween 期间临时翻 transparent=true
    // 让 opacity 真正生效；结束在 alpha=1 时还原 transparent，避免 MToon/MMDToonShader
    // 长期开 transparent 后的 z-sort 混乱。按 scene root uuid 验证材质身份，模型换装时
    // 旧快照自动作废（避免 setOpacity 打到已 dispose 的材质）。
    function _getFadeSceneRootUuid(type) {
        if (type === 'vrm') return vrmManager?.currentModel?.vrm?.scene?.uuid || null;
        if (type === 'mmd') return window.mmdManager?.currentModel?.mesh?.uuid || null;
        return null;
    }

    function _collectFadeMaterials(type) {
        const mats = [];
        if (type === 'vrm') {
            const scene = vrmManager?.currentModel?.vrm?.scene;
            if (!scene) return mats;
            scene.traverse(obj => {
                if (!obj.material) return;
                const arr = Array.isArray(obj.material) ? obj.material : [obj.material];
                for (const m of arr) {
                    if (m && typeof m.opacity === 'number') mats.push(m);
                }
            });
        } else if (type === 'mmd') {
            const mesh = window.mmdManager?.currentModel?.mesh;
            if (!mesh || !mesh.material) return mats;
            const arr = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
            for (const m of arr) {
                if (m && typeof m.opacity === 'number') mats.push(m);
            }
        }
        return mats;
    }

    // 同时取消：rAF tween / 延迟 fade-in setTimeout / 未决的 _fadeAlpha Promise。
    //
    // 关键点：不 resolve pendingResolve 的话，上一轮 `await _fadeAlpha(...)` 会
    // 永远挂住，调用方（_playIdleAnimation）的 try/finally 永远不执行 → MMD
    // 物理冻结无法恢复 / loop 监听器无法注册 / 回退定时器无法启动（Codex PR#774 P1）。
    // 延迟 fade-in 的 setTimeout 若不清，过期回调会在下一轮 fade-out 期间触发
    // `_fadeAlpha(type, 1, ...)`，cancel 当前 tween 并让新 await 挂住（Codex PR#774 P2）。
    function _cancelFadeTween(type) {
        const st = _idleFadeState[type];
        if (!st) return;
        if (st.rafId) {
            cancelAnimationFrame(st.rafId);
            st.rafId = null;
        }
        if (st.delayTimerId) {
            clearTimeout(st.delayTimerId);
            st.delayTimerId = null;
        }
        if (st.pendingResolve) {
            const r = st.pendingResolve;
            st.pendingResolve = null;
            try { r(); } catch (_) { /* resolve 不应抛，防御性忽略 */ }
        }
    }

    function _ensureFadeState(type) {
        const rootUuid = _getFadeSceneRootUuid(type);
        if (!rootUuid) return null;

        const existing = _idleFadeState[type];
        if (existing && existing.rootUuid === rootUuid && existing.targets.length > 0) {
            return existing;
        }
        // 根节点换了（模型切换）：丢弃旧快照，旧材质已随旧 scene 一起释放
        if (existing) _cancelFadeTween(type);

        const mats = _collectFadeMaterials(type);
        if (mats.length === 0) return null;

        _idleFadeState[type] = {
            rootUuid,
            rafId: null,
            targets: mats.map(m => ({
                mat: m,
                origOpacity: m.opacity,
                origTransparent: m.transparent,
            })),
        };
        return _idleFadeState[type];
    }

    /** 立即把所有材质还原到原始 opacity/transparent，清空快照。 */
    function _restoreFadeMaterials(type) {
        _cancelFadeTween(type);
        const st = _idleFadeState[type];
        if (!st) return;
        for (const t of st.targets) {
            if (!t.mat) continue;
            try {
                t.mat.opacity = t.origOpacity;
                t.mat.transparent = t.origTransparent;
            } catch (_) { /* 材质已 dispose，忽略 */ }
        }
        _idleFadeState[type] = null;
    }

    /**
     * 把指定模型的材质 opacity 在 durationMs 内 tween 到 toAlpha * origOpacity。
     * toAlpha: 0 = 完全不可见，1 = 还原原始 opacity。
     * 到达 alpha=1 时自动还原 transparent 标志，避免长期开 transparent 导致的 z-sort 问题。
     * 返回 Promise，tween 完成或被取消时都会 resolve（被 `_cancelFadeTween` 取消时
     * 由 cancel 端 drain pendingResolve，防止 await 挂住调用方的 try/finally）。
     */
    function _fadeAlpha(type, toAlpha, durationMs) {
        return new Promise(resolve => {
            const state = _ensureFadeState(type);
            if (!state) { resolve(); return; }
            // 先 cancel 上一次（包括 drain 其 pendingResolve），再把自己的 resolve 装进 state
            _cancelFadeTween(type);
            state.pendingResolve = resolve;

            // tween 期间强制 transparent=true，否则 opacity 在不透明材质上无视觉效果
            for (const t of state.targets) {
                if (t.mat && !t.mat.transparent) t.mat.transparent = true;
            }

            const startTs = performance.now();
            const startAlphas = state.targets.map(t =>
                (t.mat && t.origOpacity > 0) ? Math.max(0, Math.min(1, t.mat.opacity / t.origOpacity)) : 0
            );

            const safeDur = Math.max(1, durationMs);
            const step = (now) => {
                const elapsed = now - startTs;
                const p = Math.min(1, elapsed / safeDur);
                // ease-in-out cubic
                const eased = p < 0.5
                    ? 4 * p * p * p
                    : 1 - Math.pow(-2 * p + 2, 3) / 2;

                for (let i = 0; i < state.targets.length; i++) {
                    const t = state.targets[i];
                    if (!t.mat) continue;
                    const a = startAlphas[i] + (toAlpha - startAlphas[i]) * eased;
                    const clamped = Math.max(0, Math.min(1, a));
                    try { t.mat.opacity = t.origOpacity * clamped; } catch (_) {}
                }

                if (p < 1) {
                    state.rafId = requestAnimationFrame(step);
                } else {
                    state.rafId = null;
                    // 先把 pendingResolve 摘下来再做 restore（_restoreFadeMaterials 会调
                    // _cancelFadeTween，若 pendingResolve 还在 state 上会被再 resolve 一次
                    // —— Promise 第二次 resolve 是 no-op，但避免顺序混乱更清楚）
                    state.pendingResolve = null;
                    if (toAlpha >= 1) {
                        // 完全不透明：还原 transparent，清空快照，下次 fade 重新 ensure
                        _restoreFadeMaterials(type);
                    }
                    resolve();
                }
            };
            state.rafId = requestAnimationFrame(step);
        });
    }

    /** 停止待机动作轮换 */
    function stopIdleRotation(type) {
        if (_idleRotationTimers[type]) {
            clearTimeout(_idleRotationTimers[type]);
            _idleRotationTimers[type] = null;
        }
        _cleanupIdleLoopListener(type);
        if (type === 'mmd') {
            // 若 MMD 物理仍处于冻结状态，立即对齐+恢复，避免跳过 physics.reset 直接开物理
            // 让旧模拟状态撞上新骨架姿态
            if (_idleMmdPhysicsRestoreTimer.mmd) {
                clearTimeout(_idleMmdPhysicsRestoreTimer.mmd);
                _idleMmdPhysicsRestoreTimer.mmd = null;
            }
            _alignAndRestoreMmdIdlePhysics();
        }
        // 若 _playIdleAnimation 被中途打断（用户手动切换动画/禁用轮换），
        // 材质可能停留在 opacity<1 的半透明状态。立即还原，避免模型永久半隐。
        _restoreFadeMaterials(type);
        _idleRotationLast[type] = null;
    }

    function _attachMmdIdleLoopListener() {
        const mixer = window.mmdManager?.animationModule?.mixer;
        if (!mixer) return false;

        const handler = () => {
            console.debug('[MMD IdleAnimation] 动画循环完成，切换下一个');
            _triggerIdleSwitch('mmd');
        };
        mixer.addEventListener('loop', handler);
        _idleLoopCleanup.mmd = () => mixer.removeEventListener('loop', handler);
        return true;
    }

    /** 启动/重启待机动作轮换 */
    function startIdleRotation(type, urls) {
        stopIdleRotation(type);
        if (!urls || urls.length === 0) return;

        const currentMmdIdleUrl = type === 'mmd' && !isMmdAnimationPlaying && isMmdIdlePlaying
            ? window.mmdManager?.currentAnimationUrl
            : null;

        if (type === 'mmd' && currentMmdIdleUrl && urls.includes(currentMmdIdleUrl)) {
            _idleRotationLast[type] = currentMmdIdleUrl;
            if (urls.length > 1) {
                _attachMmdIdleLoopListener();
                _scheduleNextIdle(type);
            }
            return;
        }

        // 立即播放一个（回退定时器和 loop 监听器在 await 成功后由 _playIdleAnimation 内部注册）
        const firstUrl = urls.length === 1 ? urls[0] : _pickRandomDifferent(urls, currentMmdIdleUrl);
        _playIdleAnimation(type, firstUrl);
        _idleRotationLast[type] = firstUrl;
    }

    /** 触发一次待机动作切换（loop 完成或回退定时器都走这里） */
    function _triggerIdleSwitch(type) {
        // 清理当前的定时器和 loop 监听器
        if (_idleRotationTimers[type]) {
            clearTimeout(_idleRotationTimers[type]);
            _idleRotationTimers[type] = null;
        }
        _cleanupIdleLoopListener(type);

        // 模式不匹配时停止轮换
        if (!_isIdleTypeActive(type)) return;

        // 重新获取当前已选列表（用户可能在期间改了勾选）
        const containerId = type === 'vrm' ? 'vrm-idle-animation-multiselect' : 'mmd-idle-animation-multiselect';
        const currentUrls = getSelectedIdleAnimations(containerId);
        if (currentUrls.length < 2) return;

        const nextUrl = _pickRandomDifferent(currentUrls, _idleRotationLast[type]);
        _playIdleAnimation(type, nextUrl); // loop 监听器和回退定时器在 await 成功后注册
        _idleRotationLast[type] = nextUrl;
    }

    /** 设置回退定时器（仅当动画过长未触发 loop 事件时强制切换） */
    function _scheduleNextIdle(type) {
        if (_idleRotationTimers[type]) clearTimeout(_idleRotationTimers[type]);
        _idleRotationTimers[type] = setTimeout(() => {
            console.debug(`[${type.toUpperCase()} IdleAnimation] 回退定时器触发，强制切换`);
            _triggerIdleSwitch(type);
        }, 20000);
    }

    function _pickRandomDifferent(urls, lastUrl) {
        if (urls.length <= 1) return urls[0] || null;
        const candidates = urls.filter(u => u !== lastUrl);
        return candidates[Math.floor(Math.random() * candidates.length)];
    }

    /** 检查当前模式是否匹配指定的 idle 类型 */
    function _isIdleTypeActive(type) {
        if (currentModelType !== 'live3d') return false;
        if (type === 'vrm') return !currentLive3dSubType || currentLive3dSubType === 'vrm';
        if (type === 'mmd') return currentLive3dSubType === 'mmd';
        return false;
    }

    async function _playIdleAnimation(type, url) {
        if (!url) return;
        // Guard: 当前模式不匹配时不播放
        if (!_isIdleTypeActive(type)) {
            console.debug(`[${type.toUpperCase()} IdleAnimation] 模式不匹配, 跳过播放`);
            stopIdleRotation(type);
            return;
        }
        // Guard: 用户正在手动播放非 idle 动画时不覆盖
        if (type === 'vrm' && isVrmAnimationPlaying) return;
        if (type === 'mmd' && isMmdAnimationPlaying) return;

        // 播放新动画前先清理旧的 loop 监听器
        _cleanupIdleLoopListener(type);

        // VRM 侧：crossfade + 跨 clip 同半球对齐（_alignClipToCurrentPose）已经把骨骼
        // 逐帧位移稀释到无害范围，SpringBone/LookAt 都不会被单帧跳变激发，无需冻结物理。
        // MMD 侧：012 crossfade 系统同样提供骨骼级平滑混合，物理不再看到单帧跳变。
        // _freezeMmdIdlePhysics 已改为 no-op，保留调用以兼容流程。
        let mmdFrozen = false;
        if (type === 'mmd') {
            _freezeMmdIdlePhysics();
            mmdFrozen = true;
        }

        // 视觉渐隐：仅 VRM 走这条路径，遮盖两段待机 clip 姿态差异造成的「硬直」感
        // （mixer 0.35s slerp 视觉上仍突兀）。失败分支（guard return / model 未就绪）
        // 会在 finally 里 fade-in 还原，不留残影。
        //
        // MMD 不再走 visual fade：
        //   1. OutlineEffect 把描边作为独立 pass 用内部 outline material 渲染，不会跟着
        //      `mesh.material[i].opacity` 一起 fade，tween 到 0 时就会出现「只剩描边」的视觉 bug。
        //   2. 强制 `transparent=true` 会让 MMDToonMaterial 从不透明走 alpha blend 排序，
        //      face/hair/body 多层材质之间的 z-sort 会错乱。
        //   3. 原本这个 fade 要遮盖的 T-pose 闪帧，根源在主页面 _startMmdIdleRotation 调用
        //      `stopAnimation()`（skeleton.pose() → T-pose）后才 `await loadAnimation`；该问题
        //      已在 mmd-init.js 移除 stopAnimation 修复，loadAnimation 内部 pose() → mixer.update(0)
        //      是同步的，RAF 无法插入，不会暴露 T-pose。
        //   4. MMD 物理飞甩由 freeze → physics.reset → unfreeze 独立覆盖，与视觉 fade 无关。
        if (type === 'vrm') {
            await _fadeAlpha('vrm', 0, IDLE_VRM_VISUAL_FADE_OUT_MS);
        }

        // await 期间可能发生：stopIdleRotation 清空轮换（会 drain pendingResolve 唤醒这里）/
        // 用户手动播 VRMA/VMD / 切模式。原先 `_cancelFadeTween` 不 resolve Promise，await
        // 永挂成事实上的 stop gate；Codex PR#774 P1 修复后必须显式重校 guards，否则会
        // 绕过 stopIdleRotation 继续激活 mixer、注册 loop 监听器、启动回退定时器。
        // aborted 分支走完 try 仍进 finally：played=false → _alignAndRestoreMmdIdlePhysics
        // (idempotent) + fade-in（materials 已被 stopIdleRotation 还原则是 1→1 的 no-op tween）。
        const aborted = !_isIdleTypeActive(type) ||
                        (type === 'vrm' && isVrmAnimationPlaying) ||
                        (type === 'mmd' && isMmdAnimationPlaying);

        let played = false;
        try {
            if (aborted) {
                console.debug(`[${type.toUpperCase()} IdleAnimation] fade-out 期间被打断，跳过动画切换`);
            } else if (type === 'vrm') {
                if (vrmManager && vrmManager.animation && vrmManager.currentModel) {
                    // 不再先 stopVRMAAnimation（它会 0.5s fadeOut，过长且是为手动动画设计的），
                    // 改由 _playAction 的 crossfade 分支直接 fadeOut(old) + fadeIn(new)。
                    // previousAction 的延迟 stop 在 vrm-animation.js `_playAction` 内部按本次
                    // fadeDuration schedule，不再依赖 idle 轮换路径来 drain。
                    const idlePlaybackStarted = await vrmManager.playVRMAAnimation(url, {
                        loop: true,
                        immediate: false,
                        fadeDuration: IDLE_VRM_FADE_SEC,
                        isIdle: true,
                    });
                    if (idlePlaybackStarted !== true) return;
                    played = true;
                    console.log('[VRM IdleAnimation] 待机动作已切换:', url.split('/').pop());

                    // 注册 loop 事件监听：动画一轮播完时自动切换。
                    // 仅响应当前 action 的 loop，忽略 fadeOut 中的旧 action（权重 0 也会触发 loop）。
                    const mixer = vrmManager.animation?.vrmaMixer;
                    if (mixer) {
                        const handler = (event) => {
                            const cur = vrmManager.animation?.currentAction;
                            if (cur && event.action !== cur) return;
                            console.debug('[VRM IdleAnimation] 动画循环完成，切换下一个');
                            _triggerIdleSwitch('vrm');
                        };
                        mixer.addEventListener('loop', handler);
                        _idleLoopCleanup['vrm'] = () => mixer.removeEventListener('loop', handler);
                    }

                    // 动画加载成功后再启动回退定时器（从实际播放开始计时）
                    const vrmUrls = getSelectedIdleAnimations('vrm-idle-animation-multiselect');
                    if (vrmUrls.length > 1) _scheduleNextIdle('vrm');
                }
            } else {
                if (window.mmdManager && window.mmdManager.currentModel) {
                    await window.mmdManager.loadAnimation(url);
                    window.mmdManager.playAnimation();
                    played = true;
                    isMmdIdlePlaying = true;
                    console.log('[MMD IdleAnimation] 待机动作已切换:', url.split('/').pop());

                    // 注册 loop 事件监听：动画一轮播完时自动切换
                    _attachMmdIdleLoopListener();

                    // 动画加载成功后再启动回退定时器（从实际播放开始计时）
                    const mmdUrls = getSelectedIdleAnimations('mmd-idle-animation-multiselect');
                    if (mmdUrls.length > 1) _scheduleNextIdle('mmd');
                }
            }
        } catch (err) {
            console.warn(`[${type.toUpperCase()} IdleAnimation] 切换待机动作失败:`, err);
        } finally {
            if (mmdFrozen) {
                if (played) {
                    _scheduleRestoreMmdIdlePhysics();
                } else {
                    // 切换未发生（模型未就绪等）：立即对齐+解冻，姿态没变则 physics.reset 基本 no-op
                    if (_idleMmdPhysicsRestoreTimer.mmd) {
                        clearTimeout(_idleMmdPhysicsRestoreTimer.mmd);
                        _idleMmdPhysicsRestoreTimer.mmd = null;
                    }
                    _alignAndRestoreMmdIdlePhysics();
                }
            }

            // 视觉渐显：仅 VRM 走这条路径。playVRMAAnimation 已 await 返回，currentAction
            // 已是新 action，立即淡入即可。失败分支（played=false）也淡入还原，防止模型永久不可见。
            //
            // MMD 不走 visual fade（原因见 fade-out 处注释）。012 crossfade 系统提供骨骼级
            // 平滑混合，物理系统自然跟随，不需要 freeze/reset/unfreeze 也不需要视觉遮盖。
            if (type === 'vrm') {
                _fadeAlpha('vrm', 1, IDLE_VRM_VISUAL_FADE_IN_MS);
            }
        }
    }

    /** checkbox 变更时触发：更新 header、标记未保存、启动/停止轮换 */
    function onIdleAnimationCheckboxChange(type) {
        const containerId = type === 'vrm' ? 'vrm-idle-animation-multiselect' : 'mmd-idle-animation-multiselect';
        const container = document.getElementById(containerId);
        if (container) updateIdleMultiselectHeader(container);
        window.hasUnsavedChanges = true;

        const urls = getSelectedIdleAnimations(containerId);
        if (urls.length === 0) {
            stopIdleRotation(type);
            // 全部取消勾选时停止所有待机动画，允许用户保持静止姿态
            if (type === 'vrm' && !isVrmAnimationPlaying) {
                if (vrmManager && vrmManager.animation && vrmManager.currentModel) {
                    if (vrmManager.vrmaAction) vrmManager.stopVRMAAnimation();
                }
                showStatus(t('vrm.idleAnimation.stopped', '待机动作已停止'), 2000);
            } else if (type === 'mmd' && !isMmdAnimationPlaying) {
                if (window.mmdManager && window.mmdManager.currentModel) {
                    if (isMmdIdlePlaying) window.mmdManager.stopAnimation();
                    isMmdIdlePlaying = false;
                }
                showStatus(t('mmd.idleAnimation.stopped', '待机动作已停止'), 2000);
            }
        } else {
            startIdleRotation(type, urls);
            const name = urls.length === 1 ? urls[0].split('/').pop() : `${urls.length}`;
            const prefix = type === 'vrm' ? 'vrm' : 'mmd';
            if (urls.length === 1) {
                showStatus(t(`${prefix}.idleAnimation.changed`, '待机动作已切换', { name }), 2000);
            } else {
                showStatus(t(`${prefix}.idleAnimation.selectedCount`, `已选 ${urls.length} 个`, { count: urls.length }), 2000);
            }
        }
    }

    // ===== VRM 待机动作加载 =====

    async function loadIdleAnimationOptions() {
        if (loadIdleAnimationOptions._promise) return loadIdleAnimationOptions._promise;
        loadIdleAnimationOptions._promise = _doLoadIdleAnimationOptions().finally(() => {
            loadIdleAnimationOptions._promise = null;
        });
        return loadIdleAnimationOptions._promise;
    }
    async function _doLoadIdleAnimationOptions() {
        const container = document.getElementById('vrm-idle-animation-multiselect');
        if (!container) {
            console.debug('[VRM IdleAnimation] 待机动作多选元素未找到，跳过加载');
            return;
        }
        const optionsEl = container.querySelector('.idle-animation-options');
        if (!optionsEl) return;

        try {
            console.log('[VRM IdleAnimation] 正在从 API 加载待机动作列表...');
            const data = await RequestHelper.fetchJson('/api/model/vrm/animations');
            const animations = (data.success && data.animations) ? data.animations : [];
            optionsEl.innerHTML = '';
            optionsEl.onclick = (e) => e.stopPropagation();

            if (animations.length > 0) {
                animations.forEach(anim => {
                    const animPath = (typeof anim.path === 'string' ? anim.path : null)
                        || (typeof anim.url === 'string' ? anim.url : null)
                        || (typeof anim === 'string' ? anim : null);
                    if (!animPath) return;

                    const finalUrl = ModelPathHelper.vrmToUrl(animPath, 'animation');
                    const displayName = anim.name || anim.filename || finalUrl.split('/').pop();
                    const fileName = finalUrl.split('/').pop() || '';
                    const isDefault = /^wait\d*\.vrma(?:\.gz)?$/i.test(fileName) || /\/wait\d*\.vrma(?:\.gz)?$/i.test(animPath);

                    const item = document.createElement('div');
                    item.className = 'multiselect-item';
                    const checkbox = document.createElement('input');
                    checkbox.type = 'checkbox';
                    checkbox.value = finalUrl;
                    checkbox.checked = isDefault;
                    const span = document.createElement('span');
                    span.textContent = displayName;
                    item.appendChild(checkbox);
                    item.appendChild(span);
                    item.addEventListener('click', (e) => {
                        if (e.target.tagName !== 'INPUT') checkbox.checked = !checkbox.checked;
                        onIdleAnimationCheckboxChange('vrm');
                        e.stopPropagation();
                    });
                    optionsEl.appendChild(item);
                });
                console.log(`[VRM IdleAnimation] 待机动作列表加载成功，共 ${animations.length} 个动画`);
            } else {
                const empty = document.createElement('div');
                empty.className = 'multiselect-item';
                empty.textContent = t('live2d.vrmAnimation.noAnimations', '未找到动作文件');
                optionsEl.appendChild(empty);
            }

            // 绑定 header 点击
            const header = container.querySelector('.multiselect-header');
            if (header) {
                header.onclick = toggleIdleMultiselect;
                header.onkeydown = (e) => {
                    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleIdleMultiselect(e); }
                };
            }
            updateIdleMultiselectHeader(container);
        } catch (error) {
            console.error('[VRM IdleAnimation] 加载待机动作列表失败:', error);
            optionsEl.innerHTML = '';
            const errEl = document.createElement('div');
            errEl.className = 'multiselect-item';
            errEl.textContent = t('live2d.loadFailed', '加载失败');
            optionsEl.appendChild(errEl);
        }
    }

    // ===== MMD 待机动作加载 =====

    async function restoreVrmIdleAnimation() {
        try {
            const lanlanName = await getLanlanName();
            if (!lanlanName) return;

            const data = await RequestHelper.fetchJson('/api/characters');
            const charData = data['猫娘']?.[lanlanName];
            let vrmIdleAnimation = charData?.idle_animation;
            if (vrmIdleAnimation == null) {
                vrmIdleAnimation = charData?.idleAnimations ?? charData?.idleAnimation;
            }

            if (vrmIdleAnimation == null) return;
            if (typeof vrmIdleAnimation === 'string') vrmIdleAnimation = vrmIdleAnimation ? [vrmIdleAnimation] : [];
            if (!Array.isArray(vrmIdleAnimation)) return;

            console.log('[VRM] restoreVrmIdleAnimation - vrmIdleAnimation:', vrmIdleAnimation);
            setSelectedIdleAnimations('vrm-idle-animation-multiselect', vrmIdleAnimation);
        } catch (error) {
            console.error('[VRM] 恢复待机动作失败:', error);
        }
    }

    // 读取角色已保存的单个 VRM 动作（reserved vrm.animation）。
    // 与 restoreVrmIdleAnimation 对偶：后者恢复待机动作多选，本函数为 loadVRMAnimations
    // 提供单动作下拉的恢复值，避免首次进入页面时下拉默认落在 _no_motion_。
    async function getSavedVrmAnimationUrl() {
        try {
            const lanlanName = await getLanlanName();
            if (!lanlanName) return null;

            const data = await RequestHelper.fetchJson('/api/characters');
            const charData = data['猫娘']?.[lanlanName];
            const saved = charData?.vrm_animation;
            persistedVrmAnimationValue = (typeof saved === 'string' && saved) ? saved : null;
            return persistedVrmAnimationValue;
        } catch (error) {
            console.error('[VRM] 读取已保存动作失败:', error);
            return null;
        }
    }

    async function loadMmdIdleAnimationOptions() {
        if (loadMmdIdleAnimationOptions._promise) return loadMmdIdleAnimationOptions._promise;
        loadMmdIdleAnimationOptions._promise = _doLoadMmdIdleAnimationOptions().finally(() => {
            loadMmdIdleAnimationOptions._promise = null;
        });
        return loadMmdIdleAnimationOptions._promise;
    }
    async function _doLoadMmdIdleAnimationOptions() {
        const container = document.getElementById('mmd-idle-animation-multiselect');
        if (!container) {
            console.debug('[MMD IdleAnimation] 待机动作多选元素未找到，跳过加载');
            return;
        }
        const optionsEl = container.querySelector('.idle-animation-options');
        if (!optionsEl) return;

        try {
            console.log('[MMD IdleAnimation] 正在从 API 加载待机动作列表...');
            const data = await RequestHelper.fetchJson('/api/model/mmd/animations');
            const animations = (data.success && data.animations) ? data.animations : [];

            optionsEl.innerHTML = '';
            optionsEl.onclick = (e) => e.stopPropagation();

            if (animations.length > 0) {
                animations.forEach(anim => {
                    const animPath = (typeof anim.path === 'string' ? anim.path : null)
                        || (typeof anim.url === 'string' ? anim.url : null)
                        || (typeof anim === 'string' ? anim : null);
                    if (!animPath) return;

                    const finalUrl = anim.url || animPath;
                    const displayName = anim.name || anim.filename || finalUrl.split('/').pop();
                    const fileName = finalUrl.split('/').pop() || '';
                    const isDefault = /^wait\d*\.vmd$/i.test(fileName) || /\/wait\d*\.vmd$/i.test(animPath);

                    const item = document.createElement('div');
                    item.className = 'multiselect-item';
                    const checkbox = document.createElement('input');
                    checkbox.type = 'checkbox';
                    checkbox.value = finalUrl;
                    checkbox.checked = isDefault;
                    const span = document.createElement('span');
                    span.textContent = displayName;
                    item.appendChild(checkbox);
                    item.appendChild(span);
                    item.addEventListener('click', (e) => {
                        if (e.target.tagName !== 'INPUT') checkbox.checked = !checkbox.checked;
                        onIdleAnimationCheckboxChange('mmd');
                        e.stopPropagation();
                    });
                    optionsEl.appendChild(item);
                });
                console.log(`[MMD IdleAnimation] 待机动作列表加载成功，共 ${animations.length} 个动画`);
            } else {
                const empty = document.createElement('div');
                empty.className = 'multiselect-item';
                empty.textContent = t('live2d.mmdAnimation.noAnimation', '无动画');
                optionsEl.appendChild(empty);
            }

            // 绑定 header 点击
            const header = container.querySelector('.multiselect-header');
            if (header) {
                header.onclick = toggleIdleMultiselect;
                header.onkeydown = (e) => {
                    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleIdleMultiselect(e); }
                };
            }
            updateIdleMultiselectHeader(container);
        } catch (error) {
            console.error('[MMD IdleAnimation] 加载待机动作列表失败:', error);
            optionsEl.innerHTML = '';
            const errEl = document.createElement('div');
            errEl.className = 'multiselect-item';
            errEl.textContent = t('common.loadFailed', '加载失败');
            optionsEl.appendChild(errEl);
        }
    }

    /**
     * 从角色配置恢复MMD待机动作选择并播放
     */
    async function restoreMmdIdleAnimation() {
        try {
            const lanlanName = await getLanlanName();
            if (!lanlanName) return;

            const data = await RequestHelper.fetchJson('/api/characters');
            const charData = data['猫娘']?.[lanlanName];
            let mmdIdleAnimation = charData?.mmd_idle_animations ?? charData?.mmd_idle_animation;

            if (mmdIdleAnimation == null) return;
            // 向前兼容: string -> array
            if (typeof mmdIdleAnimation === 'string') mmdIdleAnimation = mmdIdleAnimation ? [mmdIdleAnimation] : [];
            if (!Array.isArray(mmdIdleAnimation)) return;

            // 只恢复 UI 勾选状态; startIdleRotation 由模型加载完成后
            // 的 loadCharacterLighting 路径触发, 避免在模型未加载时启动 timer
            console.log('[MMD] restoreMmdIdleAnimation - mmdIdleAnimation:', mmdIdleAnimation);
            setSelectedIdleAnimations('mmd-idle-animation-multiselect', mmdIdleAnimation);
        } catch (error) {
            console.error('[MMD] 恢复待机动作失败:', error);
        }
    }


    // VRM 鼠标跟踪已移至 popup-ui 统一控制，不在外观管理页单独配置

    // ==================== MMD 控件事件绑定 ====================
    function setupMmdControlBindings() {
        // --- MMD 光照 ---
        const mmdLightSliders = [
            { el: mmdAmbientIntensitySlider, valId: 'mmd-ambient-intensity-value', fmt: v => v.toFixed(1) },
            { el: mmdDirectionalIntensitySlider, valId: 'mmd-directional-intensity-value', fmt: v => v.toFixed(1) },
            { el: mmdExposureSlider, valId: 'mmd-exposure-value', fmt: v => v.toFixed(2) }
        ];
        mmdLightSliders.forEach(({ el, valId, fmt }) => {
            if (el) {
                el.addEventListener('input', (e) => {
                    const v = parseFloat(e.target.value);
                    const valEl = document.getElementById(valId);
                    if (valEl) valEl.textContent = fmt ? fmt(v) : v;
                    applyMmdSettings();
                    window.hasUnsavedChanges = true;
                });
            }
        });

        // 颜色选择器
        [
            { el: mmdAmbientColorPicker, valId: 'mmd-ambient-color-value' },
            { el: mmdDirectionalColorPicker, valId: 'mmd-directional-color-value' }
        ].forEach(({ el, valId }) => {
            if (el) {
                el.addEventListener('input', (e) => {
                    const valEl = document.getElementById(valId);
                    if (valEl) valEl.textContent = e.target.value;
                    applyMmdSettings();
                    window.hasUnsavedChanges = true;
                });
            }
        });

        // 色调映射
        if (mmdTonemappingSelect) {
            mmdTonemappingSelect.addEventListener('change', (e) => {
                applyMmdSettings();
                // 无色调映射时禁用曝光滑块
                const value = parseInt(e.target.value);
                const isNoToneMapping = value === 0;
                if (mmdExposureSlider) {
                    mmdExposureSlider.disabled = isNoToneMapping;
                    mmdExposureSlider.style.opacity = isNoToneMapping ? '0.5' : '1';
                }
                const mmdExposureValue = document.getElementById('mmd-exposure-value');
                if (mmdExposureValue) {
                    mmdExposureValue.style.opacity = isNoToneMapping ? '0.5' : '1';
                }
                window.hasUnsavedChanges = true;
            });
        }

        // 描边开关
        if (mmdOutlineToggle) {
            mmdOutlineToggle.addEventListener('change', (e) => {
                updateMmdOutlineStatusText();
                applyMmdSettings();
                window.hasUnsavedChanges = true;
            });
        }

        // 像素比例、物理、鼠标跟踪 已移至 popup-ui 统一控制
    }

    function collectMmdSettings() {
        return {
            lighting: {
                ambientIntensity: mmdAmbientIntensitySlider ? parseFloat(mmdAmbientIntensitySlider.value) : 3,
                ambientColor: mmdAmbientColorPicker ? mmdAmbientColorPicker.value : '#aaaaaa',
                directionalIntensity: mmdDirectionalIntensitySlider ? parseFloat(mmdDirectionalIntensitySlider.value) : 2,
                directionalColor: mmdDirectionalColorPicker ? mmdDirectionalColorPicker.value : '#ffffff'
            },
            rendering: {
                toneMapping: mmdTonemappingSelect ? parseInt(mmdTonemappingSelect.value) : 0,
                exposure: mmdExposureSlider ? parseFloat(mmdExposureSlider.value) : 1.0,
                outline: mmdOutlineToggle ? mmdOutlineToggle.checked : true
            }
            // physics 和 cursorFollow 由 popup-ui 统一控制，不在此收集
        };
    }

    function applyMmdSettings() {
        const settings = collectMmdSettings();
        if (window.mmdManager) {
            if (typeof window.mmdManager.applySettings === 'function') {
                window.mmdManager.applySettings(settings);
            }
        }
        // Merge into existing localStorage to preserve popup-ui fields (physics, pixelRatio, cursorFollow)
        try {
            const existing = JSON.parse(localStorage.getItem('mmdSettings') || '{}');
            if (settings.lighting) existing.lighting = settings.lighting;
            if (settings.rendering) {
                existing.rendering = Object.assign(existing.rendering || {}, settings.rendering);
            }
            localStorage.setItem('mmdSettings', JSON.stringify(existing));
        } catch (e) { /* ignore */ }
    }

    document.getElementById('vrm-reset-lighting')?.addEventListener('click', () => {
        if (currentModelType !== 'live3d' || currentLive3dSubType === 'mmd') return;
        applyLightingValues(window.VRM_DEFAULT_LIGHTING);
        window.hasUnsavedChanges = true;
    });

    document.getElementById('mmd-reset-lighting')?.addEventListener('click', () => {
        if (currentModelType !== 'live3d' || currentLive3dSubType !== 'mmd') return;
        // 使用模板初始值，只更新预览，保留待机动作及其他模型设置。
        const defaults = {
            lighting: {
                ambientIntensity: Number(mmdAmbientIntensitySlider.defaultValue),
                ambientColor: mmdAmbientColorPicker.defaultValue,
                directionalIntensity: Number(mmdDirectionalIntensitySlider.defaultValue),
                directionalColor: mmdDirectionalColorPicker.defaultValue
            },
            rendering: {
                toneMapping: Number(mmdTonemappingSelect.querySelector('option[selected]').value),
                exposure: Number(mmdExposureSlider.defaultValue),
                outline: mmdOutlineToggle.defaultChecked
            }
        };
        loadMmdSettingsToUI(defaults);
        window.mmdManager?.applySettings?.(defaults);
        window.hasUnsavedChanges = true;
    });

    function loadMmdSettingsToUI(settings) {
        try {
            const s = settings ?? JSON.parse(localStorage.getItem('mmdSettings') || 'null');
            if (!s) return;
            if (s.lighting) {
                if (mmdAmbientIntensitySlider && s.lighting.ambientIntensity != null) {
                    mmdAmbientIntensitySlider.value = s.lighting.ambientIntensity;
                    const el = document.getElementById('mmd-ambient-intensity-value');
                    if (el) el.textContent = s.lighting.ambientIntensity.toFixed ? s.lighting.ambientIntensity.toFixed(1) : s.lighting.ambientIntensity;
                }
                if (mmdAmbientColorPicker && s.lighting.ambientColor) {
                    mmdAmbientColorPicker.value = s.lighting.ambientColor;
                    const el = document.getElementById('mmd-ambient-color-value');
                    if (el) el.textContent = s.lighting.ambientColor;
                }
                if (mmdDirectionalIntensitySlider && s.lighting.directionalIntensity != null) {
                    mmdDirectionalIntensitySlider.value = s.lighting.directionalIntensity;
                    const el = document.getElementById('mmd-directional-intensity-value');
                    if (el) el.textContent = s.lighting.directionalIntensity.toFixed ? s.lighting.directionalIntensity.toFixed(1) : s.lighting.directionalIntensity;
                }
                if (mmdDirectionalColorPicker && s.lighting.directionalColor) {
                    mmdDirectionalColorPicker.value = s.lighting.directionalColor;
                    const el = document.getElementById('mmd-directional-color-value');
                    if (el) el.textContent = s.lighting.directionalColor;
                }
            }
            if (s.rendering) {
                if (mmdTonemappingSelect && s.rendering.toneMapping != null) {
                    // 统一使用数值类型，避免字符串和数字混用
                    const toneMappingValue = Number(s.rendering.toneMapping);
                    mmdTonemappingSelect.value = toneMappingValue.toString();
                    // 根据色调映射设置曝光滑块禁用状态
                    const isNoToneMapping = toneMappingValue === 0;
                    if (mmdExposureSlider) {
                        mmdExposureSlider.disabled = isNoToneMapping;
                        mmdExposureSlider.style.opacity = isNoToneMapping ? '0.5' : '1';
                    }
                    const mmdExposureValue = document.getElementById('mmd-exposure-value');
                    if (mmdExposureValue) {
                        mmdExposureValue.style.opacity = isNoToneMapping ? '0.5' : '1';
                    }
                }
                if (mmdExposureSlider && s.rendering.exposure != null) {
                    mmdExposureSlider.value = s.rendering.exposure;
                    const el = document.getElementById('mmd-exposure-value');
                    if (el) el.textContent = s.rendering.exposure.toFixed(2);
                }
                if (mmdOutlineToggle && s.rendering.outline != null) {
                    mmdOutlineToggle.checked = s.rendering.outline;
                    updateMmdOutlineStatusText();
                }
            }
            // physics 和 cursorFollow 由 popup-ui 统一控制，不在此加载
        } catch (e) {
            console.warn('[MMD Settings] 加载UI设置失败:', e);
        }
    }

    setupMmdControlBindings();
    loadMmdSettingsToUI();

    /**
     * 从服务器加载MMD设置并应用到UI和场景
     * 在切换到MMD模式时调用
     * @returns {Promise} 设置加载完成的 Promise
     */
    function loadMmdSettingsFromServer() {
        // 如果已有进行中的加载，返回同一个 Promise，避免重复请求
        if (_mmdSettingsLoadPromise) {
            return _mmdSettingsLoadPromise;
        }
        _mmdSettingsLoadPromise = (async () => {
            try {
                // 优先使用 getLanlanName() 获取角色名，fallback 到 DOM
                let lanlanName = await getLanlanName();
                if (!lanlanName) {
                    lanlanName = document.getElementById('lanlan-name')?.textContent?.trim();
                }
                // 角色名仍然缺失时，应用本地缓存的设置而非静默返回
                if (!lanlanName) {
                    console.warn('[MMD Settings] 角色名缺失，应用本地缓存设置');
                    loadMmdSettingsToUI();
                    setTimeout(() => applyMmdSettings(), 100);
                    return;
                }
                const result = await RequestHelper.fetchJson(
                    `/api/characters/catgirl/${encodeURIComponent(lanlanName)}/mmd_settings`
                );
                if (result.success && result.settings) {
                    // 写入 localStorage 并应用到UI
                    localStorage.setItem('mmdSettings', JSON.stringify(result.settings));
                    loadMmdSettingsToUI();
                    // 延迟应用到场景（等待 MMD 模型初始化）
                    setTimeout(() => applyMmdSettings(), 500);
                    console.log('[MMD Settings] 已从服务器加载MMD设置');
                }
            } catch (e) {
                console.warn('[MMD Settings] 从服务器加载MMD设置失败，使用本地缓存:', e);
                // 服务器加载失败时也尝试应用本地缓存
                loadMmdSettingsToUI();
                setTimeout(() => applyMmdSettings(), 100);
            } finally {
                _mmdSettingsLoadPromise = null;
            }
        })();
        return _mmdSettingsLoadPromise;
    }





    // 应用打光值到UI和场景
    function applyLightingValues(lighting) {
        // 【修复】非 VRM 子类型不应用 VRM 打光配置：
        // MMD 子类型时 switchModelDisplay 会跳过 VRM 初始化（避免 sister1.0 闪现），
        // 此时 vrmManager.ambientLight 等永远不存在，若继续执行会陷入每 100ms 的
        // setTimeout 重试循环，造成后台定时器长期挂起。
        if (currentModelType !== 'live3d' || currentLive3dSubType === 'mmd') {
            return;
        }
        const ui = {
            ambientLightSlider: document.getElementById('ambient-light-slider'),
            mainLightSlider: document.getElementById('main-light-slider'),
            exposureSlider: document.getElementById('exposure-slider'),
            tonemappingSelect: document.getElementById('tonemapping-select'),
            ambientLightValue: document.getElementById('ambient-light-value'),
            mainLightValue: document.getElementById('main-light-value'),
            exposureValue: document.getElementById('exposure-value'),
            fillLightSlider: document.getElementById('fill-light-slider'),
            rimLightSlider: document.getElementById('rim-light-slider'),
            topLightSlider: document.getElementById('top-light-slider'),
            bottomLightSlider: document.getElementById('bottom-light-slider'),
            fillLightValue: document.getElementById('fill-light-value'),
            rimLightValue: document.getElementById('rim-light-value'),
            topLightValue: document.getElementById('top-light-value'),
            bottomLightValue: document.getElementById('bottom-light-value'),
            vrmOutlineWidthSlider: document.getElementById('vrm-outline-width-slider')
        };

        // 确保光照已经初始化，如果没有则等待一小段时间
        if (!vrmManager?.ambientLight || !vrmManager?.mainLight || !vrmManager?.fillLight || !vrmManager?.rimLight) {
            // 如果光照未初始化，延迟重试
            setTimeout(() => {
                applyLightingValues(lighting);
            }, 100);
            return;
        }

        if (ui.ambientLightSlider && ui.ambientLightValue) {
            ui.ambientLightSlider.value = lighting.ambient;
            ui.ambientLightValue.textContent = lighting.ambient.toFixed(2);
            if (vrmManager.ambientLight) {
                vrmManager.ambientLight.intensity = lighting.ambient;
            }
        }
        if (ui.mainLightSlider && ui.mainLightValue) {
            ui.mainLightSlider.value = lighting.main;
            ui.mainLightValue.textContent = lighting.main.toFixed(2);
            if (vrmManager.mainLight) {
                vrmManager.mainLight.intensity = lighting.main;
            }
        }
        if (ui.fillLightSlider && ui.fillLightValue) {
            const fillValue = lighting.fill ?? 0.0;
            ui.fillLightSlider.value = fillValue;
            ui.fillLightValue.textContent = fillValue.toFixed(2);
            if (vrmManager.fillLight) {
                vrmManager.fillLight.intensity = fillValue;
            }
        }
        if (ui.rimLightSlider && ui.rimLightValue) {
            const rimValue = lighting.rim ?? 0.0;
            ui.rimLightSlider.value = rimValue;
            ui.rimLightValue.textContent = rimValue.toFixed(2);
            if (vrmManager.rimLight) {
                vrmManager.rimLight.intensity = rimValue;
            }
        }
        if (ui.topLightSlider && ui.topLightValue) {
            const topValue = lighting.top ?? 0.0;
            ui.topLightSlider.value = topValue;
            ui.topLightValue.textContent = topValue.toFixed(2);
            if (vrmManager.topLight) {
                vrmManager.topLight.intensity = topValue;
            }
        }
        if (ui.bottomLightSlider && ui.bottomLightValue) {
            const bottomValue = lighting.bottom ?? 0.0;
            ui.bottomLightSlider.value = bottomValue;
            ui.bottomLightValue.textContent = bottomValue.toFixed(2);
            if (vrmManager.bottomLight) {
                vrmManager.bottomLight.intensity = bottomValue;
            }
        }
        if (ui.exposureSlider && ui.exposureValue && lighting.exposure !== undefined) {
            ui.exposureSlider.value = lighting.exposure;
            ui.exposureValue.textContent = lighting.exposure.toFixed(2);
            if (vrmManager.renderer) {
                vrmManager.renderer.toneMappingExposure = lighting.exposure;
            }
        }
        if (ui.tonemappingSelect && lighting.toneMapping !== undefined) {
            // 统一使用数值类型，避免字符串和数字混用
            const toneMappingValue = Number(lighting.toneMapping);
            ui.tonemappingSelect.value = toneMappingValue.toString();
            if (vrmManager.renderer) {
                vrmManager.renderer.toneMapping = toneMappingValue;
            }
            // 根据色调映射设置曝光滑块禁用状态
            const isNoToneMapping = toneMappingValue === 0;
            if (ui.exposureSlider) {
                ui.exposureSlider.disabled = isNoToneMapping;
                ui.exposureSlider.style.opacity = isNoToneMapping ? '0.5' : '1';
            }
            if (ui.exposureValue) {
                ui.exposureValue.style.opacity = isNoToneMapping ? '0.5' : '1';
            }
        }

        // 恢复描边粗细
        if (ui.vrmOutlineWidthSlider && lighting.outlineWidthScale !== undefined) {
            const scale = Number(lighting.outlineWidthScale);
            if (!Number.isNaN(scale)) {
                ui.vrmOutlineWidthSlider.value = scale;
                applyVrmOutlineWidth(scale);
            }
        }

        // 强制渲染一次，确保光照立即生效
        if (vrmManager?.renderer && vrmManager?.scene && vrmManager?.camera) {
            vrmManager.renderer.render(vrmManager.scene, vrmManager.camera);
        }
    }

    // 加载角色的打光配置并应用
    // 【保留但简化】只加载角色的”直接打光配置”，去掉了预设逻辑
    async function loadCharacterLighting(options = {}) {
        const isMmdSuperseded = typeof options?.isMmdSuperseded === 'function' ? options.isMmdSuperseded : null;
        try {
            const lanlanName = await getLanlanName();
            if (!lanlanName) return;
            if (isMmdSuperseded && isMmdSuperseded()) return;

            // 使用 RequestHelper 确保统一的错误处理和超时
            const data = await RequestHelper.fetchJson('/api/characters');
            if (isMmdSuperseded && isMmdSuperseded()) return;
            const charData = data['猫娘']?.[lanlanName];
            const lighting = charData?.lighting;

            // 只处理直接保存的 lighting 对象
            if (lighting) {
                applyLightingValues(lighting);
            } else {
            }

            // 加载待机动作选项并恢复保存的选择（多选）
            // 优先读取 snake_case `idle_animation`，这是主保存路径（见 line 1822）实际写入的字段；
            // 再兼容历史的 `idleAnimations` / `idleAnimation`。与 restoreVrmIdleAnimation 保持一致，
            // 否则我的 loadModel bootstrap (wait03) 会在此后无法被用户保存的 idle 列表覆盖。
            await loadIdleAnimationOptions();
            if (isMmdSuperseded && isMmdSuperseded()) return;
            let vrmIdleAnims = charData?.idle_animation ?? charData?.idleAnimations ?? charData?.idleAnimation;
            if (vrmIdleAnims != null) {
                // 向前兼容: string -> array
                if (typeof vrmIdleAnims === 'string') vrmIdleAnims = vrmIdleAnims ? [vrmIdleAnims] : [];
                if (Array.isArray(vrmIdleAnims)) {
                    const idleAnimationContainer = document.getElementById('vrm-idle-animation-multiselect');
                    const availableIdleAnimationValues = new Set(Array.from(
                        idleAnimationContainer?.querySelectorAll('.idle-animation-options input[type="checkbox"]') || []
                    ).map(input => input.value));
                    vrmIdleAnims = vrmIdleAnims.map(url =>
                        normalizeBundledVrmAnimationUrl(url, availableIdleAnimationValues));
                    setSelectedIdleAnimations('vrm-idle-animation-multiselect', vrmIdleAnims);
                    if (vrmIdleAnims.length > 0) {
                        startIdleRotation('vrm', vrmIdleAnims);
                    } else {
                        stopIdleRotation('vrm');
                    }
                    console.log('[VRM] 已恢复待机动作:', vrmIdleAnims);
                }
            }

            // 加载MMD待机动作选项并恢复保存的选择（仅对 MMD 角色生效）
            const activeLive3dSubType = String(charData?.live3d_sub_type || '').toLowerCase();
            const currentCharacterModelType = String(charData?.model_type || '').toLowerCase();
            const isMmdCharacter = (currentCharacterModelType === 'live3d' || currentCharacterModelType === 'vrm')
                ? (activeLive3dSubType ? activeLive3dSubType === 'mmd' : !!charData?.mmd)
                : false;
            if (isMmdCharacter) {
                await loadMmdIdleAnimationOptions();
                if (isMmdSuperseded && isMmdSuperseded()) return;
                let mmdIdleAnims = charData?.mmd_idle_animations ?? charData?.mmd_idle_animation;
                if (mmdIdleAnims != null) {
                    // 向前兼容: string -> array
                    if (typeof mmdIdleAnims === 'string') mmdIdleAnims = mmdIdleAnims ? [mmdIdleAnims] : [];
                    if (Array.isArray(mmdIdleAnims)) {
                        setSelectedIdleAnimations('mmd-idle-animation-multiselect', mmdIdleAnims);
                        if (mmdIdleAnims.length > 0) {
                            startIdleRotation('mmd', mmdIdleAnims);
                        } else {
                            stopIdleRotation('mmd');
                        }
                        console.log('[MMD] 已恢复待机动作:', mmdIdleAnims);
                    }
                }
            }
        } catch (error) {
            console.error('加载打光配置失败:', error);
        }
    }

    // 注意：VRM 模型列表已在 switchModelDisplay('live3d') 中加载，无需重复加载
    // 如果需要确保列表已加载（比如默认是 live2d 模式），可以在这里检查
    // 但不要重复加载，因为这会覆盖 loadCurrentCharacterModel() 设置的选择器值

    // 检查语音模式状态的辅助函数
    async function checkVoiceModeStatus() {
        try {
            const lanlanName = await getLanlanName();
            if (!lanlanName) return { isVoiceMode: false, isCurrent: false };

            // 使用 RequestHelper，设置较短的超时时间（5秒）
            // RequestHelper.fetchJson 已经返回解析后的 JSON 数据
            const data = await RequestHelper.fetchJson(
                `/api/characters/catgirl/${encodeURIComponent(lanlanName)}/voice_mode_status`,
                {
                    method: 'GET',
                    headers: {
                        'Content-Type': 'application/json'
                    }
                },
                5000 // 5秒超时
            );

            return {
                isVoiceMode: data.is_voice_mode || false,
                isCurrent: data.is_current || false
            };
        } catch (error) {
            // 区分不同类型的错误
            if (error.name === 'AbortError' || error.name === 'TimeoutError') {
                console.warn('检查语音模式状态超时（服务器可能未响应）');
            } else if (error.message && (error.message.includes('Failed to fetch') || error.message.includes('ERR_CONNECTION_REFUSED'))) {
                console.warn('无法连接到服务器，请确保主服务器正在运行');
            } else {
                console.warn('检查语音模式状态失败:', error);
            }
            // 连接失败时返回默认值，允许用户继续操作
            return { isVoiceMode: false, isCurrent: false };
        }
    }

    // 修改模型选择事件，自动保存模型设置
    modelSelect.addEventListener('change', async (e) => {
        const modelName = e.target.value;

        // 更新按钮文字
        if (typeof updateLive2DModelSelectButtonText === 'function') {
            updateLive2DModelSelectButtonText();
        }

        if (!modelName) return;

        const selectedOption = e.target[e.target.selectedIndex];

        if (currentModelType === 'pngtuber') {
            if(selectedOption?.dataset.modelType === 'pngtuber' && selectedOption.dataset.optionalUnavailable === 'true') {
                if(!isSuppressedModelManagerChangeEvent(e))userModelSelectionGeneration += 1;
                window.pngtuberOptionalSelector?.paintSelection();
                return;
            }
            if (selectedOption?.dataset.modelType !== 'pngtuber') return;
            let optionHasIdleImage = false;
            try {
                const optionConfig = JSON.parse(selectedOption.getAttribute('data-pngtuber') || '{}');
                optionHasIdleImage = !!(optionConfig && optionConfig.idle_image);
            } catch (_) { /* Invalid packages cannot be previewed. */ }
            if (!optionHasIdleImage) return;
            if (!isSuppressedModelManagerChangeEvent(e)) userModelSelectionGeneration += 1;
            await loadSelectedPNGTuberOption(selectedOption, {
                markDirty: !isSuppressedModelManagerChangeEvent(e)
            });
            return;
        }

        // 检查语音模式状态
        const voiceStatus = await checkVoiceModeStatus();
        if (currentModelType !== 'live2d') return;
        if (voiceStatus.isCurrent && voiceStatus.isVoiceMode) {
            showStatus(t('live2d.cannotChangeModelInVoiceMode', '语音模式下无法切换模型，请先停止语音对话'), 3000);
            // 恢复之前的选择
            if (currentModelInfo && currentModelInfo.name) {
                e.target.value = currentModelInfo.name;
            } else {
                e.target.value = '';
            }
            return;
        }

        currentModelInfo = findLive2DModelBySelection(
            live2DSelectionForMatch(getLive2DOptionSelection(selectedOption), selectedOption?.dataset?.modelPath)
        );
        if (!currentModelInfo) return;
        // 选择已通过语音检查、且确实匹配到有效的 Live2D 模型，才计为「用户手动
        // 选择」：两条拒绝路径（语音模式挡回、类型切换过渡期下拉里残留的其他类型
        // 旧选项匹配为 null）之前自增，都会让角色自动加载链在世代号复查处误判
        // 「已被取代」而放弃，启动流程停在记忆/默认模型上
        if (!isSuppressedModelManagerChangeEvent(e)) {
            userModelSelectionGeneration += 1;
        }

        // 获取选中的option元素，从中获取item_id
        let modelSteamId = selectedOption ? selectedOption.dataset.itemId : currentModelInfo.item_id;
        const rememberedSelection = readRememberedLive2DSelection();
        const restoringExactEntry = isSuppressedModelManagerChangeEvent(e)
            && rememberedSelection
            && !String(rememberedSelection.item_id || '').trim()
            && selectedOption
            && normalizeLive2DSelectionPath(rememberedSelection.path)
                === normalizeLive2DSelectionPath(selectedOption.dataset.modelPath || '');
        if (restoringExactEntry) {
            // Mode restore must reload the saved entry, not the catalog row's item default.
            modelSteamId = '';
            currentModelInfo.item_id = '';
        } else if (modelSteamId && modelSteamId !== 'undefined') {
            currentModelInfo.item_id = modelSteamId;
        }

        const remembered = getLive2DModelSelection(currentModelInfo);
        if (currentModelInfo.path) remembered.path = live2DStoredPath(currentModelInfo.path);
        rememberLive2DSelection(remembered, '', {
            keepEmptyItemId: restoringExactEntry,
        });
        const loaded = await loadModel(currentModelInfo.name || modelName, currentModelInfo, modelSteamId);
        if (loaded && !isSuppressedModelManagerChangeEvent(e) && selectedOption === modelSelect.selectedOptions[0]) {
            window.dispatchEvent(new CustomEvent('wardrobe:model-chosen', {detail: {option: selectedOption, change: e}}));
        }
        if (currentModelType !== 'live2d') return;

        // 不自动保存模型到角色，改为标记为有未保存更改，用户需手动点击"保存设置"
        if (!isSuppressedModelManagerChangeEvent(e)) {
            window.hasUnsavedChanges = true;
            markModelChangedForCardFacePrompt();
            console.log('已标记为未保存更改（模型切换），请点击 保存设置 持久化到角色配置。');
        }
    });

    // 加载模型的函数
    async function loadModel(modelName, modelInfo, steam_id, options = {}) {
        if (!modelName || !modelInfo) return;
        if (currentModelType !== 'live2d') return false;
        const loadGeneration = ++live2dModelLoadGeneration;
        const isCurrentSelection = () => live2dPreviewStillCurrent(loadGeneration)
            && currentModelInfo === modelInfo && currentModelType === 'live2d';
        // A previous avatar can remain visible while its replacement loads. It is no longer the selection being edited.
        live2dModel = null;
        document.getElementById('persistent-list').replaceChildren();

        // 确保获取正确的steam_id，优先使用传入的，然后从modelInfo中获取
        let finalSteamId = steam_id || modelInfo.item_id;
        showStatus(t('live2d.loadingModel', `正在加载模型: ${modelName}...`, { model: modelName }));
        setControlsDisabled(true);

        try {
            // 1. 获取文件列表（根据来源选择 API）
            let apiUrl = '';
            if (modelInfo.source === 'user_mods') {
                apiUrl = `/api/live2d/model_files/${encodeURIComponent(modelName)}`;
            } else if (finalSteamId && finalSteamId !== 'undefined') {
                apiUrl = `/api/live2d/model_files_by_id/${finalSteamId}`;
            } else {
                // A restored non-default Workshop entry deliberately has no by-ID preview selection.
                apiUrl = Live2DManager.workshopModelFilesUrl(modelInfo.path)
                    || `/api/live2d/model_files/${encodeURIComponent(modelName)}`;
            }

            // 使用助手
            const filesData = await RequestHelper.fetchJson(apiUrl);
            if (!isCurrentSelection()) return false;

            // 检查 API 是否返回错误（例如模型目录不存在）
            if (filesData.success === false) {
                throw new Error(filesData.error || '获取模型文件列表失败');
            }

            // 确保字段存在，防止 undefined 访问导致 TypeError
            filesData.motion_files = filesData.motion_files || [];
            filesData.expression_files = filesData.expression_files || [];

            currentModelFiles = filesData;

            // 2. Fetch model config
            let modelJsonUrl;
            // 优先使用后端返回的model_config_url（如果有）
            if (filesData.model_config_url) {
                modelJsonUrl = filesData.model_config_url;
            } else if (modelInfo.source === 'user_mods') {
                // 对于用户mod模型，直接使用modelInfo.path（已经包含/user_mods/路径）
                modelJsonUrl = modelInfo.path;
            } else if (finalSteamId && finalSteamId !== 'undefined') {
                // 如果提供了finalSteamId但没有model_config_url，使用原来的方式构建URL（兼容模式）
                modelJsonUrl = `/workshop/${finalSteamId}/${modelName}.model3.json`;
            } else {
                // 否则使用原来的路径
                modelJsonUrl = modelInfo.path;
            }
            // 使用 RequestHelper 确保统一的错误处理和超时（模型配置文件也是JSON格式）
            const modelConfig = await RequestHelper.fetchJson(modelJsonUrl);

            // 3. Add URL context for the loader
            modelConfig.url = modelJsonUrl;

            // 4. Inject PreviewAll motion group AND ensure all expressions are referenced
            if (!modelConfig.FileReferences) modelConfig.FileReferences = {};

            // Motions
            if (!modelConfig.FileReferences.Motions) modelConfig.FileReferences.Motions = {};
            // 只有当模型有动作文件时才添加PreviewAll组
            if (currentModelFiles.motion_files.length > 0) {
                modelConfig.FileReferences.Motions.PreviewAll = currentModelFiles.motion_files.map(file => ({
                    File: file  // 直接使用API返回的完整路径
                }));
            }

            // Keep the preview button's filename-based SDK bindings alongside the author's Workshop names.
            // Shared listing paths are URL-encoded; decode the basename so touch options match
            // workshopExpressionIndex and remain playable after a main-page reload.
            const workshop = Live2DManager.workshopModelFilesUrl(modelJsonUrl);
            const declared = modelConfig.FileReferences.Expressions;
            const previews = currentModelFiles.expression_files.map(file => {
                let base = file.split('/').pop();
                if (file.startsWith('../')) {
                    try { base = decodeURIComponent(base); } catch (_) {}
                }
                return {
                    Name: base.replace('.exp3.json', ''),
                    File: workshop ? Live2DManager.workshopExpressionFile(file) : file
                };
            });
            modelConfig.FileReferences.Expressions = workshop && Array.isArray(declared) ? previews.concat(declared) : previews;

            // 5. Load preferences
            const preferences = await window.live2dManager.loadUserPreferences();
            const preferencePath = live2DPreferencePath(modelInfo, modelJsonUrl);
            const storedModelPreferences = preferences.find(p => p && p.model_path === preferencePath) || null;
            const preferenceOverride = options.preferencesOverride?.model_path === preferencePath
                ? options.preferencesOverride
                : null;
            const modelPreferences = preferenceOverride
                ? { ...(storedModelPreferences || {}), ...preferenceOverride }
                : storedModelPreferences;

            // 6. Load model FROM THE MODIFIED OBJECT
            if (!isCurrentSelection()) return false;
            await window.live2dManager.loadModel(modelConfig, {
                loadEmotionMapping: true,
                dragEnabled: true,
                wheelEnabled: true,
                preferences: modelPreferences,
                skipCloseWindows: true  // model_manager 页面不需要关闭其他窗口
            });
            if (!isCurrentSelection()) return false;
            if (window.live2dManager._lastLoadedModelPath !== modelJsonUrl) {
                throw new Error('The selected Live2D preview did not load');
            }
            live2dModel = window.live2dManager.getCurrentModel();
            window.dispatchEvent(new Event('wardrobe:model-ready'));

            // 添加模型交互监听器，跟踪位置和缩放变化
            if (live2dModel && live2dModel.internalModel) {
                const canvas = document.getElementById('live2d-canvas');
                if (canvas) {
                    // 位置和缩放的自动保存现在由 live2d-interaction.js 处理
                }
            }

            updateSelectWithOptions(motionSelect, currentModelFiles.motion_files, t('live2d.selectMotion', '选择动作'), 'motion');
            // 更新动作选择器按钮和下拉菜单
            if (typeof updateMotionSelectButtonText === 'function') {
                updateMotionSelectButtonText();
            }
            if (typeof updateMotionDropdown === 'function') {
                updateMotionDropdown();
            }
            updateSelectWithOptions(expressionSelect, currentModelFiles.expression_files, t('live2d.selectExpression', '选择表情'), 'expression');

            // 更新表情选择器按钮文字和下拉菜单
            updateExpressionSelectButtonText();
            updateExpressionDropdown();

            // 更新常驻表情选择框（只显示 .exp3.json 文件）
            await updatePersistentExpressionSelect();
            if (!isCurrentSelection()) return false;

            // 7. Load current emotion mapping for this model
            await loadEmotionMappingForModel(modelName);
            if (!isCurrentSelection()) return false;

            // 加载并显示已配置的常驻表情
            await loadPersistentExpressions();
            if (!isCurrentSelection()) return false;

            // 如果没有动作文件，禁用动作相关控件
            if (currentModelFiles.motion_files.length === 0) {
                motionSelect.disabled = true;
                const motionSelectBtn = document.getElementById('motion-select-btn');
                if (motionSelectBtn) motionSelectBtn.disabled = true;
                playMotionBtn.disabled = true;
                motionSelect.innerHTML = `<option value="" data-placeholder="true">${t('live2d.noMotionFiles', '没有动作文件')}</option>`;
                // 更新按钮文字
                if (typeof updateMotionSelectButtonText === 'function') {
                    updateMotionSelectButtonText();
                }
            } else {
                // 启用动作选择器按钮和隐藏的select
                motionSelect.disabled = false;
                const motionSelectBtn = document.getElementById('motion-select-btn');
                if (motionSelectBtn) motionSelectBtn.disabled = false;
                // 播放按钮保持可用：未选择动作时由点击逻辑提示“请先选择动作”
                playMotionBtn.disabled = false;
            }

            // 表情播放按钮：仅当有表情文件且已选择有效表情时启用
            playExpressionBtn.disabled = !(
                currentModelFiles.expression_files &&
                currentModelFiles.expression_files.length > 0 &&
                expressionSelect &&
                expressionSelect.value
            );

            // 初始化触摸配置
            if (typeof InitializationTouchSet === 'function') {
                try {
                    await InitializationTouchSet(undefined, { allowLive2DReload: true });
                } catch (error) {
                    console.warn('[ModelManager] 初始化触摸配置失败:', error);
                }
                if (!isCurrentSelection()) return false;
            }

            // 启用其他控件
            if (!isCurrentSelection()) return false;
            setControlsDisabled(false);
            showStatus(t('live2d.modelLoadSuccess', `模型 ${modelName} 加载成功`, { model: modelName }));

            // 恢复 Live2D 待机动作（如果之前保存过）
            restoreLive2DIdleAnimation();
            return true;

        } catch (error) {
            if (!isCurrentSelection()) return false;
            showStatus(t('live2d.modelLoadFailed', `加载模型 ${modelName} 失败`, { model: modelName }));
            console.error(error);
            live2dModel = null;
            setControlsDisabled(true);
            return false;
        }
    }

    // A Steam card can preview a different file from its catalog row. Its transform belongs to the preview.
    function live2DPreferencePath(info, entry = window.live2dManager?._lastLoadedModelPath) {
        return entry?.startsWith('/workshop/') ? entry : info.path;
    }

    function live2DLoadedModelFilesUrl(info = currentModelInfo) {
        const loaded = window.live2dManager?._lastLoadedModelPath;
        const workshopFiles = Live2DManager.workshopModelFilesUrl(loaded);
        if (workshopFiles) return workshopFiles;
        if (!info?.name) return '';
        if (info.source === 'user_mods') {
            return `/api/live2d/model_files/${encodeURIComponent(info.name)}`;
        }
        if (info.item_id && info.item_id !== 'undefined') {
            return `/api/live2d/model_files_by_id/${info.item_id}`;
        }
        return `/api/live2d/model_files/${encodeURIComponent(info.name)}`;
    }

    function live2DUploadFileUrl(info = currentModelInfo) {
        const loaded = window.live2dManager?._lastLoadedModelPath;
        return Live2DManager.workshopUploadFileUrl(loaded)
            || `/api/live2d/upload_file/${encodeURIComponent(info.name)}`;
    }

    function createLive2DModelRuntimePreferenceOverride(currentModel) {
        if (!currentModel || currentModel.destroyed || !currentModelInfo || !currentModelInfo.path) return null;

        const posX = Number(currentModel.x);
        const posY = Number(currentModel.y);
        const scaleX = Number(currentModel.scale?.x);
        const scaleY = Number(currentModel.scale?.y);
        if (![posX, posY, scaleX, scaleY].every(Number.isFinite)) return null;

        const rendererScreen = window.live2dManager?.pixi_app?.renderer?.screen;
        const viewportWidth = Number(rendererScreen?.width) || window.innerWidth || document.documentElement.clientWidth || 0;
        const viewportHeight = Number(rendererScreen?.height) || window.innerHeight || document.documentElement.clientHeight || 0;
        const preferenceOverride = {
            model_path: live2DPreferencePath(currentModelInfo),
            position: { x: posX, y: posY },
            scale: { x: scaleX, y: scaleY }
        };
        if (Number.isFinite(viewportWidth) && Number.isFinite(viewportHeight) && viewportWidth > 0 && viewportHeight > 0) {
            preferenceOverride.viewport = {
                width: viewportWidth,
                height: viewportHeight
            };
        }
        return preferenceOverride;
    }

    window.reloadCurrentLive2DModelInModelManager = async function(options = {}) {
        if (currentModelType !== 'live2d' || !currentModelInfo || !window.live2dManager) return false;

        const currentModel = typeof window.live2dManager.getCurrentModel === 'function'
            ? window.live2dManager.getCurrentModel()
            : window.live2dManager.currentModel;
        const preferencesOverride = options.preserveRuntimeTransform === false
            ? null
            : createLive2DModelRuntimePreferenceOverride(currentModel);
        const steamId = currentModelInfo.item_id;

        return await loadModel(currentModelInfo.name, currentModelInfo, steamId, { preferencesOverride });
    };

    playMotionBtn.addEventListener('click', () => {
        if (!live2dModel) {
            showStatus(t('live2d.pleaseLoadModel', '请先加载模型'), 2000);
            return;
        }

        if (motionSelect.value === '_no_motion_') {
            try {
                live2dModel.internalModel?.motionManager?.stopAllMotions();
                isMotionPlaying = false;
                updateMotionPlayButtonIcon();
                showStatus(t('live2d.motionStopped', '动作已停止'), 1000);
            } catch (error) {
                console.error('停止动作失败:', error);
            }
            return;
        }

        if (!motionSelect.value) {
            showStatus(t('live2d.pleaseSelectMotion', '请先选择动作'), 2000);
            return;
        }

        // 检查是否有动作文件
        if (currentModelFiles.motion_files.length === 0) {
            showStatus(t('live2d.noMotionFilesStatus', '没有动作文件'), 2000);
            return;
        }

        // 切换播放/停止状态（图标始终显示播放图标，绝不切换为暂停图标）
        if (isMotionPlaying) {
            // 停止动作
            try {
                live2dModel.motion('PreviewAll', -1, 0); // 停止动作
                isMotionPlaying = false;
                // 确保图标仍然是播放图标
                updateMotionPlayButtonIcon();
                showStatus(t('live2d.motionStopped', '动作已停止'), 1000);

                // 清除动作预览恢复定时器
                if (window._motionPreviewRestoreTimer) {
                    clearTimeout(window._motionPreviewRestoreTimer);
                    window._motionPreviewRestoreTimer = null;
                }

                // 清除预览标记
                window._currentMotionPreviewId = null;

                // 停止动作后平滑恢复到初始状态（smoothReset 内部会在快照后停止 motion/expression）
                if (window.live2dManager && typeof window.live2dManager.smoothResetToInitialState === 'function') {
                    window.live2dManager.smoothResetToInitialState().catch(e => {
                        console.warn('[ModelManager] 停止动作后平滑恢复失败:', e);
                        // 降级：尝试清除表情以确保不残留
                        if (window.live2dManager && typeof window.live2dManager.clearExpression === 'function') {
                            window.live2dManager.clearExpression();
                        }
                    });
                } else if (window.live2dManager && typeof window.live2dManager.clearExpression === 'function') {
                    window.live2dManager.clearExpression();
                }
            } catch (error) {
                console.error('停止动作失败:', error);
            }
        } else {
            // 播放动作
            const motionIndex = currentModelFiles.motion_files.indexOf(motionSelect.value);
            if (motionIndex > -1) {
                try {
                    // 清除之前的恢复定时器
                    if (window._motionPreviewRestoreTimer) {
                        clearTimeout(window._motionPreviewRestoreTimer);
                        window._motionPreviewRestoreTimer = null;
                    }
                    if (window._expressionPreviewRestoreTimer) {
                        clearTimeout(window._expressionPreviewRestoreTimer);
                        window._expressionPreviewRestoreTimer = null;
                    }
                    // 使在途的表情 await 回调失效，防止异步返回后设置恢复定时器打断动作
                    window._currentExpressionPreviewToken = null;

                    live2dModel.motion('PreviewAll', motionIndex, 3);
                    isMotionPlaying = true;
                    // 确保图标仍然是播放图标
                    updateMotionPlayButtonIcon();
                    showStatus(t('live2d.playingMotion', `播放动作: ${motionSelect.value}`, { motion: motionSelect.value }), 1000);

                    // 创建预览标记，防止快速切换预览时旧的 fetch 回调覆盖新的恢复定时器
                    window._currentMotionPreviewId = (window._currentMotionPreviewId || 0) + 1;
                    const previewId = window._currentMotionPreviewId;

                    // 尝试获取动作持续时间，设置自动恢复定时器
                    const _motionRestoreCallback = () => {
                        if (window._currentMotionPreviewId !== previewId) return; // 已被新的预览覆盖
                        window._motionPreviewRestoreTimer = null;
                        window._currentMotionPreviewId = null;
                        isMotionPlaying = false;
                        updateMotionPlayButtonIcon();
                        console.log('[ModelManager] 动作预览结束，自动恢复到初始状态');
                        if (window.live2dManager && typeof window.live2dManager.smoothResetToInitialState === 'function') {
                            window.live2dManager.smoothResetToInitialState().catch(() => {
                                if (window.live2dManager && typeof window.live2dManager.clearExpression === 'function') {
                                    window.live2dManager.clearExpression();
                                }
                            });
                        } else if (window.live2dManager && typeof window.live2dManager.clearExpression === 'function') {
                            window.live2dManager.clearExpression();
                        }
                    };
                    try {
                        const motionFile = motionSelect.value;
                        const motionUrl = window.live2dManager ? window.live2dManager.resolveAssetPath(motionFile) : motionFile;
                        RequestHelper.fetchJson(motionUrl).then(data => {
                            if (window._currentMotionPreviewId !== previewId) return; // 过时的响应
                            const dur = data?.Meta?.Duration ? data.Meta.Duration * 1000 + 500 : 10000; // 动作时长 + 500ms缓冲，或10秒后备
                            window._motionPreviewRestoreTimer = setTimeout(_motionRestoreCallback, dur);
                        }).catch(() => {
                            if (window._currentMotionPreviewId !== previewId) return; // 过时的响应
                            // fetch失败，使用10秒后备定时器
                            window._motionPreviewRestoreTimer = setTimeout(_motionRestoreCallback, 10000);
                        });
                    } catch (e) {
                        // 设置后备定时器
                        window._motionPreviewRestoreTimer = setTimeout(_motionRestoreCallback, 10000);
                    }
                } catch (error) {
                    console.error('播放动作失败:', error);
                    showStatus(t('live2d.playMotionFailed', `播放动作失败: ${motionSelect.value}`, { motion: motionSelect.value }), 2000);
                }
            } else {
                showStatus(t('live2d.motionFileNotExists', '动作文件不存在'), 2000);
            }
        }
    });

    // =====================================================================
    // Live2D 动作选择与保存功能
    //
    // 功能说明：
    // - 用户选择 .motion3.json 文件后立即播放（循环模式）
    // - 保存设置时将选中的动作路径保存到 characters.json
    //
    // motionGroups 初始化说明：
    // - 必须初始化为空数组 []，不能放入配置对象
    // - 否则 SDK 会跳过动作加载流程
    // =====================================================================

    // 当选择新动作时，立即播放选中的动作（循环模式）
    motionSelect.addEventListener('change', async (e) => {
        window._currentLive2DMotionToken = (window._currentLive2DMotionToken || 0) + 1;
        const currentToken = window._currentLive2DMotionToken;

        const selectedValue = e.target.value;

        if (selectedValue === '') {
            const motionFileUpload = document.getElementById('motion-file-upload');
            if (motionFileUpload) {
                motionFileUpload.click();
            }
            e.target.value = '';
            playMotionBtn.disabled = false;
            return;
        }

        if (selectedValue === '_no_motion_') {
            if (live2dModel?.internalModel?.motionManager) {
                live2dModel.internalModel.motionManager.stopAllMotions();
            }
            isMotionPlaying = false;
            updateMotionPlayButtonIcon();
            updateMotionSelectButtonText();
            return;
        }

        // 立即播放选中的动作（循环模式）
        const motionFiles = currentModelFiles?.motion_files || [];
        const motionIndex = motionFiles.indexOf(selectedValue);
        let playedSelectedMotion = false;
        if (motionIndex >= 0 && live2dModel) {
            const internalModel = live2dModel.internalModel;
            if (internalModel?.motionManager) {
                const motionManager = internalModel.motionManager;
                const groupName = 'PreviewAll';

                // 初始化 motionGroups（必须为空数组）
                if (!motionManager.motionGroups) {
                    motionManager.motionGroups = {};
                }
                if (!motionManager.motionGroups[groupName]) {
                    motionManager.motionGroups[groupName] = [];
                }

                const selectedMotionId = selectedValue; // 捕获当前选择用于后续验证

                // 加载并播放动作
                try {
                    // 如果用户已切换选择或模型，则丢弃本次请求
                    if (window._currentLive2DMotionToken !== currentToken || motionSelect.value !== selectedMotionId || live2dModel !== window.live2dManager?.getCurrentModel()) {
                        console.log('[Live2D] 选择或模型已变化，丢弃过期的动作加载:', selectedValue);
                        return;
                    }

                    await motionManager.loadMotion(groupName, motionIndex);

                    // 如果加载期间用户又选择了其他动作或切换了模型，则丢弃本次过时的播放请求
                    if (window._currentLive2DMotionToken !== currentToken
                        || motionSelect.value !== selectedMotionId
                        || live2dModel !== window.live2dManager?.getCurrentModel()) {
                        console.log('[Live2D] 动作加载完成，但已过期被丢弃:', selectedValue);
                        return;
                    }

                    // 设置为循环播放
                    const motionInstance = motionManager.motionGroups?.[groupName]?.[motionIndex];
                    if (motionInstance) {
                        if (typeof motionInstance.setIsLoop === 'function') {
                            motionInstance.setIsLoop(true);
                        } else if (motionInstance._loop !== undefined) {
                            motionInstance._loop = true;
                        }
                    }

                    if (window._motionPreviewRestoreTimer) {
                        clearTimeout(window._motionPreviewRestoreTimer);
                        window._motionPreviewRestoreTimer = null;
                    }
                    if (window._expressionPreviewRestoreTimer) {
                        clearTimeout(window._expressionPreviewRestoreTimer);
                        window._expressionPreviewRestoreTimer = null;
                    }
                    window._currentMotionPreviewId = null;
                    window._currentExpressionPreviewToken = null;

                    motionManager.stopAllMotions();
                    live2dModel.motion(groupName, motionIndex, 3);
                    isMotionPlaying = true;
                    playedSelectedMotion = true;
                    updateMotionPlayButtonIcon();
                    console.log('[Live2D] 已播放选中的动作（循环模式）:', selectedValue);
                } catch (err) {
                    console.warn('[Live2D] 播放动作失败:', err);
                }
            }
        }

        if (!playedSelectedMotion) {
            isMotionPlaying = false;
        }
        window.hasUnsavedChanges = true;
        // 确保图标仍然是播放图标
        updateMotionPlayButtonIcon();
        updateMotionSelectButtonText();
        // 播放按钮保持可用
        playMotionBtn.disabled = false;
    });

    // 当表情选择器值改变时，更新按钮文字
    if (expressionSelect) {
        expressionSelect.addEventListener('change', async (e) => {
            const selectedValue = e.target.value;

            if (selectedValue === '') {
                const expressionFileUpload = document.getElementById('expression-file-upload');
                if (expressionFileUpload) {
                    expressionFileUpload.click();
                }
                e.target.value = '';
                const hasExpressions = !!(
                    currentModelFiles &&
                    currentModelFiles.expression_files &&
                    currentModelFiles.expression_files.length > 0
                );
                playExpressionBtn.disabled = !(hasExpressions && e.target.value);
                return;
            }

            if (selectedValue === '_no_expression_') {
                if (window.live2dManager?.currentModel) {
                    try {
                        await window.live2dManager.clearExpression();
                    } catch (err) {
                        console.warn('[Live2D] 清除表情失败:', err);
                    }
                }
                playExpressionBtn.disabled = false;
                return;
            }

            updateExpressionSelectButtonText();
            const hasExpressions = !!(
                currentModelFiles &&
                currentModelFiles.expression_files &&
                currentModelFiles.expression_files.length > 0
            );
            playExpressionBtn.disabled = !(hasExpressions && e.target.value);
        });
    }

    playExpressionBtn.addEventListener('click', async () => {
        if (currentModelType !== 'live2d') {
            console.warn('表情预览功能仅支持 Live2D 模型');
            return;
        }

        const currentModel = window.live2dManager ? window.live2dManager.getCurrentModel() : live2dModel;
        if (!currentModel) {
            showStatus(t('live2d.pleaseLoadModel', '请先加载模型'), 2000);
            return;
        }

        if (expressionSelect.value === '_no_expression_') {
            try {
                if (window.live2dManager && typeof window.live2dManager.clearExpression === 'function') {
                    await window.live2dManager.clearExpression();
                }
                showStatus(t('live2d.expressionCleared', '表情已清除'), 1000);
            } catch (error) {
                console.warn('清除表情失败:', error);
            }
            return;
        }

        if (!expressionSelect.value) {
            showStatus(t('live2d.pleaseSelectExpression', '请先选择表情'), 2000);
            return;
        }

        // Shared listing paths are URL-encoded; the preview SDK name is the decoded basename.
        const selectedFile = expressionSelect.value;
        let expressionName = selectedFile.split('/').pop();
        if (selectedFile.startsWith('../')) {
            try { expressionName = decodeURIComponent(expressionName); } catch (_) {}
        }
        expressionName = expressionName.replace('.exp3.json', '');
        // Same basename can belong to a local file and a shared Workshop file. Play the selected resource.
        const workshop = Boolean(Live2DManager.workshopModelFilesUrl(window.live2dManager?._lastLoadedModelPath));
        const previewFile = workshop ? Live2DManager.workshopExpressionFile(selectedFile) : selectedFile;
        const expressionManager = currentModel.internalModel?.motionManager?.expressionManager;
        const definitions = expressionManager?.definitions || [];
        const expressionIndex = definitions.findIndex(definition => {
            const file = definition && (definition.File || definition.file);
            return file === previewFile;
        });

        try {
            // 清除之前的表情预览恢复定时器
            if (window._expressionPreviewRestoreTimer) {
                clearTimeout(window._expressionPreviewRestoreTimer);
                window._expressionPreviewRestoreTimer = null;
            }
            // 使在途的动作预览 fetch 回调失效，防止异步返回后设置恢复定时器打断表情
            if (window._motionPreviewRestoreTimer) {
                clearTimeout(window._motionPreviewRestoreTimer);
                window._motionPreviewRestoreTimer = null;
            }
            window._currentMotionPreviewId = null;

            // 创建预览标记，防止快速连续点击时并发 await 导致多个定时器共存
            window._currentExpressionPreviewToken = (window._currentExpressionPreviewToken || 0) + 1;
            const previewToken = window._currentExpressionPreviewToken;

            // expression 方法是异步的，需要使用 await
            // 注意：Live2D SDK 的 expression 方法可能返回 null/undefined 但仍然成功播放
            const result = expressionIndex >= 0 && typeof expressionManager.setExpression === 'function'
                ? await expressionManager.setExpression(expressionIndex)
                : await currentModel.expression(expressionName);

            // await 返回后检查标记是否仍然匹配（可能已被新的预览覆盖）
            if (window._currentExpressionPreviewToken !== previewToken) return;

            // Live2D SDK 的 expression 方法成功时可能返回 falsy 值，这里改为检查是否抛出异常
            // 如果没有抛出异常，就认为播放成功
            showStatus(t('live2d.playingExpression', `播放表情: ${expressionName}`, { expression: expressionName }), 1000);

            // 设置自动恢复定时器：5秒后平滑恢复到初始状态
            window._expressionPreviewRestoreTimer = setTimeout(() => {
                window._expressionPreviewRestoreTimer = null;
                if (window._currentExpressionPreviewToken !== previewToken) return; // 已被新的预览覆盖
                window._currentExpressionPreviewToken = null;
                console.log('[ModelManager] 表情预览结束，自动恢复到初始状态');
                if (window.live2dManager && typeof window.live2dManager.smoothResetToInitialState === 'function') {
                    window.live2dManager.smoothResetToInitialState().catch(e => {
                        console.warn('[ModelManager] 平滑恢复失败:', e);
                        if (window.live2dManager && typeof window.live2dManager.clearExpression === 'function') {
                            window.live2dManager.clearExpression();
                        }
                    });
                } else if (window.live2dManager && typeof window.live2dManager.clearExpression === 'function') {
                    window.live2dManager.clearExpression();
                }
            }, 5000);
        } catch (error) {
            console.error('播放表情失败:', error);
            showStatus(t('live2d.playExpressionFailed', `播放表情失败: ${expressionName}`, { expression: expressionName }), 2000);
        }
    });

    let savingInProgress = false;

    savePositionBtn.addEventListener('click', async () => {
        if (savingInProgress) return;
        if (window.wardrobeCanSave) {
            const allowed = window.wardrobeCanSave(currentModelType);
            if (allowed == null) showStatus(t('live2d.pleaseSelectModel', '请先选择模型'), 2000);
            if (allowed !== true) return;
        }
        if(currentModelType === 'pngtuber' && !optionalPNGTuberSelectionReadyToSave()) {
            showStatus(t('live2d.pngtuberDownload.saveBlocked','请先下载并选中模型，等待加载完成后再保存设置。'),3000);
            return;
        }

        savingInProgress = true;
        const wasSaveButtonDisabled = savePositionBtn.disabled;
        savePositionBtn.disabled = true;
        const beforeSaveSnapshot = window._savedModelSnapshot
            ? { ...window._savedModelSnapshot }
            : captureSettingsSnapshot();
        const parameterEditedSinceSave = window._modelManagerParameterEditedSinceSave === true
            || await restorePendingParameterEditorSaveState(savePositionBtn, { currentModelInfo });

        try {
            // Live3D模式下，即使模型未加载，只要有选择的模型就可以保存
            if (currentModelType === 'live3d') {
                const selectedModelPath = vrmModelSelect ? vrmModelSelect.value : null;
                if (!selectedModelPath) {
                    const message = t('live2d.pleaseSelectModel', '请先选择一个模型');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 2600, 'warning');
                    return;
                }
                // 如果没有currentModelInfo，使用当前选择的模型路径创建
                if (!currentModelInfo) {
                    const selOpt = vrmModelSelect.options[vrmModelSelect.selectedIndex];
                    const subType = selOpt ? selOpt.getAttribute('data-sub-type') : null;
                    currentModelInfo = {
                        name: selectedModelPath,
                        path: selectedModelPath,
                        type: subType || 'vrm'
                    };
                }
            } else {
                // Live2D模式下需要currentModelInfo
                if (!currentModelInfo) {
                    const message = t('live2d.pleaseSelectModel', '请先选择模型');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 2600, 'warning');
                    return;
                }
            }

            const saveContext = captureModelManagerSaveContext({
                modelType: currentModelType,
                live3dSubType: currentLive3dSubType,
                modelInfo: currentModelInfo,
                settingsSnapshot: captureSettingsSnapshot()
            });
            const savingModelType = saveContext.modelType;
            const savingLive3dSubType = saveContext.live3dSubType;

            const savingMessage = t('live2d.savingSettings', '正在保存设置...');
            showStatus(savingMessage);
            showModelManagerToast(savingMessage, 0, 'loading');

            let positionSuccess = false;
            let modelSaveResult = createModelSaveResult(
                'fail',
                t('live2d.saveFailedGeneral', '保存失败!'),
                { reason: 'not_started' }
            );

            // 根据模型类型保存不同的设置
            if (savingModelType === 'live3d' || savingModelType === 'pngtuber') {
                // Live3D/PNGTuber 模式：保存模型设置
                // 优先使用 path（含完整相对路径），name 仅为文件名
                modelSaveResult = await saveModelToCharacter(currentModelInfo.path || currentModelInfo.name, null, null);
            } else {
                // Live2D 模式：保存位置、缩放和模型设置
                if (!live2dModel) {
                    const message = t('live2d.pleaseLoadModel', '请先加载模型');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 2600, 'warning');
                    return;
                }

                // 保存位置和缩放
                positionSuccess = await window.live2dManager.saveUserPreferences(
                    live2DPreferencePath(currentModelInfo),
                    { x: live2dModel.x, y: live2dModel.y },
                    { x: live2dModel.scale.x, y: live2dModel.scale.y }
                );

                // 保存模型设置到角色，同时传入item_id
                modelSaveResult = await saveModelToCharacter(currentModelInfo.name, currentModelInfo.item_id);
            }
            const savedFallbackModelAsExplicitBinding = window._modelManagerLoadedFallbackModel === true;

            const modelStatus = modelSaveResult && modelSaveResult.status ? modelSaveResult.status : 'fail';
            const modelMessage = modelSaveResult && modelSaveResult.message
                ? modelSaveResult.message
                : t('live2d.saveFailedGeneral', '保存失败!');
            const partialMessage = modelStatus === 'partial'
                ? modelMessage
                : t('live2d.partialSaveWarning', '已保存模型设置，但部分设置保存失败');
            const positionSaveFailedSuffix = t('live2d.positionSaveFailedSuffix', '位置保存失败');
            const modelPartialAndPositionFailedMessage = `${partialMessage}；${positionSaveFailedSuffix}`;
            const modelSavedAtLeastPartially = modelStatus === 'ok' || modelStatus === 'partial';

            const saveContextStillCurrent = isModelManagerSaveContextCurrent(saveContext, {
                modelType: currentModelType,
                live3dSubType: currentLive3dSubType,
                modelInfo: currentModelInfo,
                settingsSnapshot: captureSettingsSnapshot()
            });
            if (savingModelType === 'pngtuber') {
                // PNGTuber stores its lightweight model config and transform together.
                // Keep the user-facing success text aligned with Live2D's save button.
                if (modelStatus === 'ok') {
                    const message = t('live2d.settingsSaved', '位置和模型设置保存成功!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 2600, 'success');
                    if (saveContextStillCurrent) {
                        window.hasUnsavedChanges = false;
                        window._savedModelSnapshot = captureSettingsSnapshot();
                    }
                    window._modelManagerHasSaved = true;
                } else if (modelStatus === 'partial') {
                    showStatus(partialMessage, 3000);
                    showModelManagerToast(partialMessage, 3200, 'warning');
                    window._modelManagerHasSaved = true;
                } else {
                    const message = modelMessage || t('live2d.saveFailedGeneral', '保存失败!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 3200, 'error');
                }
            } else if (savingModelType === 'live3d') {
                // Live3D 模式：只显示模型保存结果
                if (modelStatus === 'ok') {
                    const message = modelMessage || t('live2d.settingsSaved', '模型设置保存成功!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 2600, 'success');
                    if (saveContextStillCurrent) {
                        window.hasUnsavedChanges = false;
                        window._savedModelSnapshot = captureSettingsSnapshot();
                    }
                    window._modelManagerHasSaved = true;
                } else if (modelStatus === 'partial') {
                    showStatus(partialMessage, 3000);
                    showModelManagerToast(partialMessage, 3200, 'warning');
                    window._modelManagerHasSaved = true;
                } else {
                    const message = modelMessage || t('live2d.saveFailedGeneral', '保存失败!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 3200, 'error');
                }
            } else {
                // Live2D 模式：显示位置和模型保存结果
                if (positionSuccess && modelStatus === 'ok') {
                    const message = t('live2d.settingsSaved', '位置和模型设置保存成功!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 2600, 'success');
                    if (saveContextStillCurrent) {
                        window.hasUnsavedChanges = false; // 保存成功后重置标志
                        window._savedModelSnapshot = captureSettingsSnapshot();
                    }
                    window._modelManagerHasSaved = true;
                    // 不在保存时立即通知主页，而是在返回主页时通知
                    // sendMessageToMainPage('reload_model');
                } else if (positionSuccess && modelStatus === 'partial') {
                    showStatus(modelMessage, 3000);
                    showModelManagerToast(partialMessage, 3200, 'warning');
                    window._modelManagerHasSaved = true;
                } else if (positionSuccess) {
                    const message = t('live2d.positionSavedModelFailed', '位置保存成功，模型设置保存失败!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 3200, 'warning');
                    // 位置偏好已保存，主界面如触发重载可恢复位置；但仅在用户退出时才通知
                    window._modelManagerHasSaved = true;
                } else if (modelStatus === 'partial') {
                    showStatus(modelPartialAndPositionFailedMessage, 3000);
                    showModelManagerToast(modelPartialAndPositionFailedMessage, 3600, 'warning');
                    window._modelManagerHasSaved = true;
                } else if (modelSavedAtLeastPartially) {
                    const message = t('live2d.modelSavedPositionFailed', '模型设置保存成功，位置保存失败!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 3200, 'warning');
                    if (modelStatus === 'ok') {
                        if (saveContextStillCurrent) {
                            window._savedModelSnapshot = captureSettingsSnapshot();
                        }
                    }
                    window._modelManagerHasSaved = true;
                    // 不在保存时立即通知主页，而是在返回主页时通知
                    // sendMessageToMainPage('reload_model');
                } else {
                    const message = modelMessage || t('live2d.saveFailedGeneral', '保存失败!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 3200, 'error');
                }
            }

            const modelFullySaved = (savingModelType === 'live3d' || savingModelType === 'pngtuber')
                ? modelStatus === 'ok'
                : (positionSuccess && modelStatus === 'ok');
            const shouldOfferCardFace = modelFullySaved
                && saveContextStillCurrent
                && (
                    savedFallbackModelAsExplicitBinding ||
                    parameterEditedSinceSave ||
                    window._modelManagerModelChangedSinceSave
                    || modelSelectionChanged(beforeSaveSnapshot, captureSettingsSnapshot())
            );
            if (modelFullySaved && saveContextStillCurrent) {
                await clearPendingParameterEditorSaveState();
            }
            if (shouldOfferCardFace) {
                const savedLive3dSubType = modelSaveResult?.details?.effectiveLive3dSubType || savingLive3dSubType;
                offerCardFaceAfterModelSave({
                    currentModelType: savingModelType,
                    currentLive3dSubType: savedLive3dSubType,
                    saveContext,
                    getCurrentSaveContext: () => captureModelManagerSaveContext({
                        modelType: currentModelType,
                        live3dSubType: currentLive3dSubType,
                        modelInfo: currentModelInfo,
                        settingsSnapshot: captureSettingsSnapshot()
                    })
                }).catch(error => {
                    console.error('[模型管理] 保存后的卡面处理失败:', error);
                });
            }
        } catch (error) {
            console.error('保存设置失败:', error);
            const message = t('live2d.saveFailed', `保存失败: ${error.message}`, { error: error.message });
            showStatus(message, 3000);
            showModelManagerToast(message, 3600, 'error');
        } finally {
            savingInProgress = false;
            savePositionBtn.disabled = wasSaveButtonDisabled;
        }
    });

    // 情感配置伴生子窗口特征：760×520 轻巧尺寸并适度右偏，与三大情感映射管理器零底白布局匹配，避免遮挡父页中央模型
    function buildEmotionManagerWindowFeatures() {
        const width = 760;
        const height = 520;
        const screenRef = (typeof window !== 'undefined' && window.screen) || (typeof screen !== 'undefined' ? screen : {});
        const screenW = Math.max(1, Number(screenRef.availWidth || screenRef.width) || 1280);
        const screenH = Math.max(1, Number(screenRef.availHeight || screenRef.height) || 800);
        const availLeft = Number.isFinite(screenRef.availLeft) ? screenRef.availLeft : 0;
        const availTop = Number.isFinite(screenRef.availTop) ? screenRef.availTop : 0;
        const maxLeft = Math.max(0, screenW - width - 24);
        const left = availLeft + Math.min(maxLeft, Math.max(24, Math.round(screenW * 0.56)));
        const maxTop = Math.max(0, screenH - height - 24);
        const top = availTop + Math.min(maxTop, Math.max(24, Math.round((screenH - height) / 2)));
        return `width=${width},height=${height},left=${left},top=${top},resizable=yes,scrollbars=yes`;
    }

    // 情感配置按钮
    if (emotionConfigBtn) {
        emotionConfigBtn.addEventListener('click', () => {
            // 打开Live2D情感映射管理器页面
            const features = buildEmotionManagerWindowFeatures();
            if (typeof window.openOrFocusWindow === 'function') {
                window.openOrFocusWindow('/live2d_emotion_manager', 'emotionManager', features);
            } else {
                window.open('/live2d_emotion_manager', 'emotionManager', features);
            }
        });
    }

    // Live3D 情感配置按钮（VRM/MMD 统一）
    function openVrmEmotionManagerWindow(url, winName, features) {
        const editor = typeof window.openOrFocusWindow === 'function'
            ? window.openOrFocusWindow(url, winName, features, {
                // Obtain a real handle rather than a shared named-window proxy.
                navigateOnReuse: true, shouldNavigateOnReuse: () => false
            })
            : window.open(url, winName, features);
        try {
            if (editor && !editor.closed && 'opener' in editor && editor.opener !== window) {
                // Reusing a named context preserves its original opener. Replace
                // that one context so recovery binds to this model manager.
                editor.close();
                return window.open(url, winName, features);
            }
        } catch (_) {
            // A cross-origin context cannot supply trusted model capabilities.
        }
        return editor;
    }
    const live3dEmotionConfigBtn = document.getElementById('live3d-emotion-config-btn');
    if (live3dEmotionConfigBtn) {
        live3dEmotionConfigBtn.addEventListener('click', () => {
            // 根据当前模型类型决定打开哪个情感管理器
            let url = '/vrm_emotion_manager';
            let winName = 'vrmEmotionManager';

            if (currentModelType === 'live3d' && vrmModelSelect) {
                const selectedOpt = vrmModelSelect.options[vrmModelSelect.selectedIndex];
                const subType = selectedOpt ? selectedOpt.getAttribute('data-sub-type') : null;
                if (subType === 'mmd' || (currentModelInfo && currentModelInfo.type === 'mmd')) {
                    url = '/mmd_emotion_manager';
                    winName = 'mmdEmotionManager';
                }
            }

            const features = typeof buildEmotionManagerWindowFeatures === 'function'
                ? buildEmotionManagerWindowFeatures()
                : 'width=760,height=520,resizable=yes,scrollbars=yes';
            if (winName === 'vrmEmotionManager') {
                openVrmEmotionManagerWindow(url, winName, features);
            } else if (typeof window.openOrFocusWindow === 'function') {
                window.openOrFocusWindow(url, winName, features);
            } else {
                window.open(url, winName, features);
            }
        });
    }

    // 返回主页/关闭按钮 — 移除早期安全网处理器，由完整逻辑接管（与页头关闭按钮共用未保存更改守卫）
    if (_earlyBackBtn && _earlyBackHandler) {
        _earlyBackBtn.removeEventListener('click', _earlyBackHandler);
    }

    async function confirmLeaveModelManager() {
        if (isModelManagerSettingsWaiting()) {
            const message = getModelManagerSettingsWaitingMessage();
            showStatus(message, 0, 'warning');
            showModelManagerToast(message, 0, 'loading');
            return false;
        }
        // 退出前：比对当前设置和已保存快照，完全一致则视为无更改
        if (window.hasUnsavedChanges && window._savedModelSnapshot && !window._modelManagerParameterEditedSinceSave) {
            if (snapshotsEqual(window._savedModelSnapshot, captureSettingsSnapshot())) {
                window.hasUnsavedChanges = false;
            }
        }
        if (window.hasUnsavedChanges) {
            const message = t('dialogs.unsavedChanges', '您有未保存的设置，确定要离开吗？');
            const title = t('dialogs.confirmLeave', '确认离开');
            let confirmLeave;
            try {
                confirmLeave = await showConfirm(message, title, { danger: true });
            } catch (error) {
                console.error('[模型管理] 确认对话框加载失败:', error);
                showStatus(t('dialogs.confirmUnavailable', '无法显示确认对话框，设置未丢弃。'), 0, 'error');
                return false;
            }
            if (!confirmLeave) {
                return false; // 用户取消，不离开
            }
            // 用户确认离开，重置未保存状态，避免被 beforeunload 拦截
            window.hasUnsavedChanges = false;
            await clearPendingParameterEditorSaveState();
        }
        return true;
    }

    async function prepareModelManagerExit() {
        // 如果处于全屏状态，先退出全屏
        if (isFullscreen()) {
            try {
                await exitFullscreen();
                await new Promise(resolve => setTimeout(resolve, 100));
            } catch (e) {
                console.log('退出全屏失败:', e);
            }
        }

        // 如果是弹出窗口：只有在本页确实保存过设置时才刷新主界面模型
        // 否则不触发重载，避免“退出即复位/回默认模型”
        if (isModelManagerPopupWindow() && window._modelManagerHasSaved) {
            // 发送前确保 lanlan_name 已解析并缓存，避免主界面按角色过滤时因空值丢弃消息
            if (!window._modelManagerLanlanName || window._modelManagerLanlanName.trim() === '') {
                try {
                    const resolvedLanlanName = await getLanlanName();
                    if (resolvedLanlanName && resolvedLanlanName.trim() !== '') {
                        window._modelManagerLanlanName = resolvedLanlanName;
                    }
                } catch (e) {
                    console.warn('[模型管理] 获取 lanlan_name 失败，跳过缓存:', e);
                }
            }

            if (window._modelManagerLanlanName && window._modelManagerLanlanName.trim() !== '') {
                sendMessageToMainPage('reload_model', { lanlan_name: window._modelManagerLanlanName || '' });
            } else {
                console.warn('[模型管理] lanlan_name 为空，跳过 reload_model 通知以避免主界面过滤失败');
            }
        }
    }

    let _closeGuardInFlight = false;
    window.nekoBeforeWindowClose = async () => {
        if (_closeGuardInFlight) return false;
        _closeGuardInFlight = true;
        try {
            if (!(await confirmLeaveModelManager())) {
                return false;
            }
            await prepareModelManagerExit();
            if (isModelManagerPopupWindow() && window._modelManagerHasSaved) {
                await new Promise(resolve => setTimeout(resolve, 100));
            }
            return true;
        } finally {
            _closeGuardInFlight = false;
        }
    };

    backToMainBtn.addEventListener('click', async () => {
        if (_closeGuardInFlight) return;
        _closeGuardInFlight = true;
        try {
            if (!(await confirmLeaveModelManager())) {
                return;
            }
            await prepareModelManagerExit();

            // 根据窗口类型执行不同的操作
            if (isModelManagerPopupWindow()) {
                // 延迟一点确保消息发送
                setTimeout(() => {
                    window.close();
                }, 100);
            } else {
                // 如果是主窗口跳转，直接跳转即可，新页面会自动加载最新配置
                window.location.href = '/';
            }
        } finally {
            _closeGuardInFlight = false;
        }
    });

    // 上传模型功能
    let pngtuberUploadChoiceMenu = null;
    let pngtuberUploadChoiceOpeningPicker = false;

    function closePNGTuberUploadChoice() {
        const menu = pngtuberUploadChoiceMenu;
        if (menu) {
            pngtuberUploadChoiceMenu = null;
            document.removeEventListener('mousedown', handlePNGTuberUploadChoiceOutsideClick, true);
            if (menu.parentNode) {
                menu.parentNode.removeChild(menu);
            }
        }
    }

    function handlePNGTuberUploadChoiceOutsideClick(event) {
        if (!pngtuberUploadChoiceMenu) return;
        if (pngtuberUploadChoiceMenu.contains(event.target) || uploadBtn.contains(event.target)) return;
        closePNGTuberUploadChoice();
    }

    function handlePNGTuberUploadChoiceKeydown(event) {
        if (event.key === 'Escape') {
            event.preventDefault();
            closePNGTuberUploadChoice();
            if (uploadBtn) uploadBtn.focus();
        }
    }

    function handlePNGTuberUploadChoiceFocusout(event) {
        const nextTarget = event.relatedTarget;
        if (!pngtuberUploadChoiceMenu) return;
        if (pngtuberUploadChoiceOpeningPicker) return;
        if (nextTarget && (pngtuberUploadChoiceMenu.contains(nextTarget) || uploadBtn.contains(nextTarget))) return;
        closePNGTuberUploadChoice();
    }

    function createPNGTuberUploadChoiceItem(label, onSelect) {
        const item = document.createElement('div');
        item.className = 'dropdown-item';
        item.setAttribute('role', 'button');
        item.tabIndex = 0;
        item.innerHTML = `<span class="dropdown-item-text" data-text="${label}">${label}</span>`;
        const select = () => {
            pngtuberUploadChoiceOpeningPicker = true;
            try {
                onSelect();
            } finally {
                setTimeout(() => {
                    pngtuberUploadChoiceOpeningPicker = false;
                    closePNGTuberUploadChoice();
                }, 0);
            }
        };
        item.addEventListener('click', select);
        item.addEventListener('keydown', (event) => {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                select();
            }
        });
        return item;
    }

    function showPNGTuberUploadChoice() {
        if (!pngtuberPackageUpload) {
            pngtuberModelUpload.click();
            return;
        }
        if (pngtuberUploadChoiceMenu) {
            closePNGTuberUploadChoice();
            return;
        }

        const rect = uploadBtn.getBoundingClientRect();
        const menu = document.createElement('div');
        menu.className = 'model-type-dropdown';
        menu.style.display = 'block';
        menu.style.position = 'absolute';
        const menuWidth = Math.min(Math.max(rect.width, 270), window.innerWidth - 24);
        const rightEdge = Math.min(window.innerWidth, uploadBtn.closest('.mm-section')?.getBoundingClientRect().right ?? window.innerWidth);
        const left = Math.max(12, Math.min(rect.left, rightEdge - menuWidth - 12));
        menu.style.left = `${left + window.scrollX}px`;
        menu.style.top = `${rect.bottom + window.scrollY + 4}px`;
        menu.style.width = `${menuWidth}px`;
        menu.style.zIndex = '3000';
        menu.addEventListener('keydown', handlePNGTuberUploadChoiceKeydown);
        menu.addEventListener('focusout', handlePNGTuberUploadChoiceFocusout);
        menu.appendChild(createPNGTuberUploadChoiceItem(
            (window.t && window.t('live2d.pngtuberImportProjectFile')) || '导入工程文件',
            () => {
                pngtuberPackageUpload.click();
            }
        ));
        menu.appendChild(createPNGTuberUploadChoiceItem(
            (window.t && window.t('live2d.pngtuberImportFolder')) || '导入文件夹',
            () => {
                pngtuberModelUpload.click();
            }
        ));
        document.body.appendChild(menu);
        pngtuberUploadChoiceMenu = menu;
        const firstItem = menu.querySelector('.dropdown-item');
        if (firstItem) firstItem.focus({ preventScroll: true });
        setTimeout(() => {
            document.addEventListener('mousedown', handlePNGTuberUploadChoiceOutsideClick, true);
        }, 0);
    }

    uploadBtn.addEventListener('click', () => {
        // 根据当前模型类型选择不同的文件选择器
        if (currentModelType === 'pngtuber') {
            showPNGTuberUploadChoice();
        } else if (currentModelType !== 'live2d') {
            vrmFileUpload.click();
        } else {
            modelUpload.click();
        }
    });

    // 动作文件上传
    if (motionFileUpload) {
        motionFileUpload.addEventListener('change', async (e) => {
            const file = e.target.files[0];
            if (!file) return;

            if (!currentModelInfo || !currentModelInfo.name) {
                showStatus(t('live2d.pleaseSelectModel', '请先选择模型'), 2000);
                motionFileUpload.value = '';
                return;
            }

            showStatus(t('live2d.uploadingMotion', '正在上传动作文件...'), 0);
            setControlsDisabled(true);
            const loadGeneration = live2dModelLoadGeneration;
            const uploadUrl = live2DUploadFileUrl();
            const filesUrl = live2DLoadedModelFilesUrl();

            try {
                const formData = new FormData();
                formData.append('file', file);
                formData.append('file_type', 'motion');

                const response = await modelManagerMutationFetch(uploadUrl, {
                    method: 'POST',
                    body: formData
                });

                const result = await response.json();

                if (result.success) {
                    if (live2dPreviewStillCurrent(loadGeneration)) {
                        showStatus(t('live2d.uploadMotionSuccess', `动作文件 ${result.filename} 上传成功`, { filename: result.filename }), 2000);
                    }

                    // 重新获取模型文件列表并更新下拉菜单
                    try {
                        const filesData = await RequestHelper.fetchJson(filesUrl);
                        if (!live2dPreviewStillCurrent(loadGeneration)) return;
                        currentModelFiles = filesData;

                        // 更新下拉菜单
                        updateSelectWithOptions(motionSelect, currentModelFiles.motion_files, t('live2d.selectMotion', '选择动作'), 'motion');
                        if (typeof updateMotionSelectButtonText === 'function') {
                            updateMotionSelectButtonText();
                        }
                        if (typeof updateMotionDropdown === 'function') {
                            updateMotionDropdown();
                        }

                        // 启用动作相关控件
                        motionSelect.disabled = false;
                        const motionSelectBtn = document.getElementById('motion-select-btn');
                        if (motionSelectBtn) motionSelectBtn.disabled = false;
                        playMotionBtn.disabled = false;
                    } catch (error) {
                        console.error('重新加载模型文件列表失败:', error);
                        if (live2dPreviewStillCurrent(loadGeneration)) {
                            showStatus(t('live2d.reloadFilesFailed', '文件上传成功，但重新加载文件列表失败'), 3000);
                        }
                    }
                } else if (live2dPreviewStillCurrent(loadGeneration)) {
                    showStatus(t('live2d.uploadMotionFailed', `上传失败: ${result.error}`, { error: result.error }), 3000);
                }
            } catch (error) {
                console.error('上传动作文件失败:', error);
                if (live2dPreviewStillCurrent(loadGeneration)) {
                    showStatus(t('live2d.uploadMotionError', `上传失败: ${error.message}`, { error: error.message }), 3000);
                }
            } finally {
                if (live2dPreviewStillCurrent(loadGeneration)) setControlsDisabled(false);
                motionFileUpload.value = '';
            }
        });
    }

    // VRM动作文件上传
    if (vrmAnimationFileUpload) {
        vrmAnimationFileUpload.addEventListener('change', async (e) => {
            const file = e.target.files[0];
            if (!file) return;

            showStatus(t('live2d.uploadingVRMAnimation', '正在上传VRM动作文件...'), 0);
            setControlsDisabled(true);

            try {
                const formData = new FormData();
                formData.append('file', file);

                const response = await modelManagerMutationFetch('/api/model/vrm/upload_animation', {
                    method: 'POST',
                    body: formData
                });

                const result = await response.json();

                if (result.success) {
                    showStatus(t('live2d.uploadVRMAnimationSuccess', `VRM动作文件 ${result.filename} 上传成功`, { filename: result.filename }), 2000);

                    // 重新加载动作列表
                    try {
                        animationsLoaded = false; // 重置标记，强制重新加载
                        await loadVRMAnimations();
                    } catch (error) {
                        console.error('重新加载VRM动作列表失败:', error);
                        showStatus(t('live2d.reloadVRMAnimationsFailed', '文件上传成功，但重新加载动作列表失败'), 3000);
                    }
                } else {
                    showStatus(t('live2d.uploadVRMAnimationFailed', `上传失败: ${result.error}`, { error: result.error }), 3000);
                }
            } catch (error) {
                console.error('上传VRM动作文件失败:', error);
                showStatus(t('live2d.uploadVRMAnimationError', `上传失败: ${error.message}`, { error: error.message }), 3000);
            } finally {
                setControlsDisabled(false);
                vrmAnimationFileUpload.value = '';
            }
        });
    }

    // MMD 模型文件上传
    if (mmdFileUpload) {
        mmdFileUpload.addEventListener('change', async (e) => {
            const file = e.target.files[0];
            if (!file) return;

            const ext = file.name.toLowerCase();
            const isZip = ext.endsWith('.zip');
            if (!ext.endsWith('.pmx') && !ext.endsWith('.pmd') && !isZip) {
                showStatus('请选择 .pmx、.pmd 或 .zip 文件', 3000);
                mmdFileUpload.value = '';
                return;
            }

            showStatus('正在上传MMD模型...', 0);
            setControlsDisabled(true);
            try {
                const formData = new FormData();
                formData.append('file', file);
                const uploadUrl = isZip ? '/api/model/mmd/upload_zip' : '/api/model/mmd/upload';
                const response = await fetch(uploadUrl, {
                    method: 'POST',
                    body: formData
                });
                const result = await response.json();
                if (result.success) {
                    showStatus(`MMD模型 ${result.filename || file.name} 上传成功`, 2000);
                    if (currentModelType === 'live3d') {
                        // 保存当前选中值，loadLive3DModels 会重建 vrmModelSelect
                        const prevValue = vrmModelSelect ? vrmModelSelect.value : '';
                        await loadLive3DModels();
                        // 恢复之前的选中项（如果仍存在）
                        if (prevValue && vrmModelSelect) {
                            const match = Array.from(vrmModelSelect.options).find(opt => opt.value === prevValue);
                            if (match) {
                                vrmModelSelect.value = prevValue;
                                updateVRMModelSelectButtonText();
                            }
                        }
                    } else {
                        await loadMMDModels();
                    }
                } else {
                    showStatus(t('live2d.uploadFailed', 'Upload failed: {{error}}', { error: legacyModelUploadError(result) }), 3000);
                }
            } catch (error) {
                console.error('上传MMD模型失败:', error);
                showStatus(`上传失败: ${error.message}`, 3000);
            } finally {
                setControlsDisabled(false);
                mmdFileUpload.value = '';
            }
        });
    }

    // MMD 动画文件上传
    if (mmdAnimationFileUpload) {
        mmdAnimationFileUpload.addEventListener('change', async (e) => {
            const file = e.target.files[0];
            if (!file) return;

            // 防止重复上传
            if (isMmdAnimationUploading) {
                mmdAnimationFileUpload.value = '';
                return;
            }

            if (!file.name.toLowerCase().endsWith('.vmd')) {
                showStatus(t('live2d.mmdAnimation.selectVmdFile', '请选择 .vmd 文件'), 3000);
                mmdAnimationFileUpload.value = '';
                return;
            }

            isMmdAnimationUploading = true;
            if (uploadMmdAnimationBtn) uploadMmdAnimationBtn.disabled = true;
            showStatus(t('live2d.mmdAnimation.uploading', '正在上传VMD动画...'), 0);
            setControlsDisabled(true);
            try {
                const formData = new FormData();
                formData.append('file', file);
                const response = await fetch('/api/model/mmd/upload_animation', {
                    method: 'POST',
                    body: formData
                });
                const result = await response.json();
                if (result.success) {
                    // 保存当前选择状态
                    const savedAnimUrl = mmdAnimationSelect ? mmdAnimationSelect.value : '';
                    const savedIsPlaying = isMmdAnimationPlaying;
                    
                    await loadMMDAnimations();
                    
                    // 恢复选择状态
                    if (mmdAnimationSelect) {
                        // 优先选择新上传的动画，否则恢复之前的选择
                        const newOption = findUploadedMMDAnimationOption(mmdAnimationSelect.options, result);
                        
                        if (newOption) {
                            mmdAnimationSelect.value = newOption.value;
                            // Selecting without a change event keeps the upload from auto-playing,
                            // so enable the play button here; it plays the selected value. Without
                            // a loaded model, playback cannot work; loading the model enables it.
                            if (playMmdAnimationBtn && window.mmdManager && window.mmdManager.currentModel) {
                                playMmdAnimationBtn.disabled = false;
                            }
                        } else if (savedAnimUrl) {
                            const optionExists = Array.from(mmdAnimationSelect.options).some(opt => opt.value === savedAnimUrl);
                            if (optionExists) {
                                mmdAnimationSelect.value = savedAnimUrl;
                            }
                        }
                        updateMMDAnimationSelectButtonText();
                    }
                    
                    // 恢复播放状态
                    isMmdAnimationPlaying = savedIsPlaying;
                    
                    showStatus(t('live2d.mmdAnimation.uploadSuccess', 'VMD动画 {{name}} 上传成功', { name: result.filename || file.name }), 2000);
                } else {
                    showStatus(t('live2d.mmdAnimation.uploadFailed', '上传失败: {{error}}', { error: result.error }), 3000);
                }
            } catch (error) {
                console.error('上传VMD动画失败:', error);
                showStatus(t('live2d.mmdAnimation.uploadFailed', '上传失败: {{error}}', { error: error.message }), 3000);
            } finally {
                isMmdAnimationUploading = false;
                if (uploadMmdAnimationBtn) uploadMmdAnimationBtn.disabled = false;
                setControlsDisabled(false);
                mmdAnimationFileUpload.value = '';
            }
        });
    }

    // VMD动画上传按钮点击事件
    if (uploadMmdAnimationBtn) {
        uploadMmdAnimationBtn.addEventListener('click', () => {
            if (mmdAnimationFileUpload) {
                mmdAnimationFileUpload.click();
            }
        });
    }

    // 表情文件上传
    if (expressionFileUpload) {
        expressionFileUpload.addEventListener('change', async (e) => {
            const file = e.target.files[0];
            if (!file) return;

            if (!currentModelInfo || !currentModelInfo.name) {
                showStatus(t('live2d.pleaseSelectModel', '请先选择模型'), 2000);
                expressionFileUpload.value = '';
                return;
            }

            showStatus(t('live2d.uploadingExpression', '正在上传表情文件...'), 0);
            setControlsDisabled(true);
            const loadGeneration = live2dModelLoadGeneration;
            const uploadUrl = live2DUploadFileUrl();
            const filesUrl = live2DLoadedModelFilesUrl();

            try {
                const formData = new FormData();
                formData.append('file', file);
                formData.append('file_type', 'expression');

                const response = await modelManagerMutationFetch(uploadUrl, {
                    method: 'POST',
                    body: formData
                });

                const result = await response.json();

                if (result.success) {
                    if (live2dPreviewStillCurrent(loadGeneration)) {
                        showStatus(t('live2d.uploadExpressionSuccess', `表情文件 ${result.filename} 上传成功`, { filename: result.filename }), 2000);
                    }

                    // 重新获取模型文件列表并更新下拉菜单
                    try {
                        const filesData = await RequestHelper.fetchJson(filesUrl);
                        if (!live2dPreviewStillCurrent(loadGeneration)) return;
                        currentModelFiles = filesData;

                        // 更新下拉菜单
                        updateSelectWithOptions(expressionSelect, currentModelFiles.expression_files, t('live2d.selectExpression', '选择表情'), 'expression');
                        updateExpressionSelectButtonText();
                        updateExpressionDropdown();

                        // 更新常驻表情选择框
                        await updatePersistentExpressionSelect();
                    } catch (error) {
                        console.error('重新加载模型文件列表失败:', error);
                        if (live2dPreviewStillCurrent(loadGeneration)) {
                            showStatus(t('live2d.reloadFilesFailed', '文件上传成功，但重新加载文件列表失败'), 3000);
                        }
                    }
                } else if (live2dPreviewStillCurrent(loadGeneration)) {
                    showStatus(t('live2d.uploadExpressionFailed', `上传失败: ${result.error}`, { error: result.error }), 3000);
                }
            } catch (error) {
                console.error('上传表情文件失败:', error);
                if (live2dPreviewStillCurrent(loadGeneration)) {
                    showStatus(t('live2d.uploadExpressionError', `上传失败: ${error.message}`, { error: error.message }), 3000);
                }
            } finally {
                if (live2dPreviewStillCurrent(loadGeneration)) setControlsDisabled(false);
                expressionFileUpload.value = '';
            }
        });
    }

    // Live2D模型上传（文件夹）
    modelUpload.addEventListener('change', async (e) => {
        const files = Array.from(e.target.files);
        if (files.length === 0) return;

        uploadStatus.textContent = t('live2d.uploadingModel', '正在上传模型...');
        setUploadStatusTone('info');
        uploadBtn.disabled = true;

        try {
            const formData = new FormData();

            // 添加所有文件到FormData
            for (const file of files) {
                // 保留文件的相对路径
                formData.append('files', file, file.webkitRelativePath || file.name);
            }

            const response = await modelManagerMutationFetch('/api/live2d/upload_model', {
                method: 'POST',
                body: formData
            });

            const result = await response.json();

            if (result.success) {
                uploadStatus.textContent = t('live2d.uploadSuccess', `✓ ${result.message}`, { message: result.message });
                setUploadStatusTone('success');

                // 重新加载模型列表
                setTimeout(async () => {
                    try {
                        const modelsResponse = await fetch('/api/live2d/models');
                        availableModels = await modelsResponse.json();
                        modelSelect.innerHTML = `<option value="" data-placeholder="true">${t('live2d.pleaseSelectModel', '选择模型')}</option>`;
                        availableModels.forEach(model => {
                            modelSelect.appendChild(createLive2DModelOption(model));
                        });


                        // 自动选择新上传的模型
                        if (result.model_name) {
                            modelSelect.value = result.model_name;
                            modelSelect.dispatchEvent(new Event('change'));
                        }

                        // 更新自定义下拉菜单
                        if (typeof updateLive2DModelDropdown === 'function') {
                            updateLive2DModelDropdown();
                        }
                        // 更新按钮文字
                        if (typeof updateLive2DModelSelectButtonText === 'function') {
                            updateLive2DModelSelectButtonText();
                        }

                        uploadStatus.textContent = '';
                    } catch (e) {
                        console.error('重新加载模型列表失败:', e);
                    }
                }, 1500);
            } else {
                uploadStatus.textContent = t('live2d.uploadFailed', 'Upload failed: {{error}}', { error: legacyModelUploadError(result) });
                setUploadStatusTone('error');
                setTimeout(() => {
                    uploadStatus.textContent = '';
                }, 5000);
            }
        } catch (error) {
            console.error('上传失败:', error);
            uploadStatus.textContent = t('live2d.uploadError', `✗ 上传失败: ${error.message}`, { error: error.message });
            setUploadStatusTone('error');
            setTimeout(() => {
                uploadStatus.textContent = '';
            }, 5000);
        } finally {
            uploadBtn.disabled = false;
            // 重置file input以允许重新选择同一个文件夹
            modelUpload.value = '';
        }
    });

    async function uploadPNGTuberFiles(files, inputElement = null) {
        if (!files || files.length === 0) return;
        const selection = userModelSelectionGeneration, display = modelDisplaySwitchGeneration;
        const uploadCurrent = () => currentModelType === 'pngtuber' && selection === userModelSelectionGeneration && display === modelDisplaySwitchGeneration;

        uploadStatus.textContent = '正在上传PNGTuber模型...';
        if (uploadStatus.dataset) uploadStatus.dataset.tone = 'info';
        uploadBtn.disabled = true;

        try {
            const formData = new FormData();
            for (const file of files) {
                formData.append('files', file, file.webkitRelativePath || file.name);
            }

            const response = await fetch('/api/model/pngtuber/upload_model', {
                method: 'POST',
                body: formData
            });
            const result = await response.json();

            if (result.success) {
                uploadStatus.textContent = `✓ ${t('live2d.pngtuberImportSuccess', 'PNGTuber model imported successfully.')}`;
                if (uploadStatus.dataset) uploadStatus.dataset.tone = 'success';
                const refreshed = uploadCurrent() ? await loadPNGTuberModels({ isStale: () => !uploadCurrent() }) : false;
                if (refreshed === false && uploadCurrent()) {
                    await waitForLatestPNGTuberModelList(() => !uploadCurrent());
                }
                // 上传完成时用户可能已切到其他类型：加载器过期退出返回 false（列表
                // 未重建、也找不到新选项）。此时必须跳过「选中新模型/兜底直载」——
                // 否则会在后台替换 pngtuberManager 的 runtime config，用户切回
                // pngtuber 时凭空出现导入的头像，列表刷新再失败时还可能被保存。
                if (uploadCurrent() && result.folder && modelSelect) {
                    const option = Array.from(modelSelect.options).find(opt =>
                        opt.getAttribute('data-location') !== 'builtin'
                        && (opt.value === result.folder || opt.getAttribute('data-folder') === result.folder)
                    );
                    if (option) {
                        modelSelect.value = option.value;
                        modelSelect.dispatchEvent(new Event('change', { bubbles: true }));
                    } else if (result.pngtuber && window.loadPNGTuberAvatar) {
                        await window.loadPNGTuberAvatar(result.pngtuber);
                    }
                }
                setTimeout(() => { uploadStatus.textContent = ''; }, 3000);
            } else {
                uploadStatus.textContent = `✗ ${result.error}`;
                if (uploadStatus.dataset) uploadStatus.dataset.tone = 'error';
                setTimeout(() => { uploadStatus.textContent = ''; }, 5000);
            }
        } catch (error) {
            console.error('上传PNGTuber模型失败:', error);
            uploadStatus.textContent = `✗ 上传失败: ${error.message}`;
            if (uploadStatus.dataset) uploadStatus.dataset.tone = 'error';
            setTimeout(() => { uploadStatus.textContent = ''; }, 5000);
        } finally {
            uploadBtn.disabled = false;
            if (inputElement) {
                inputElement.value = '';
            }
        }
    }

    if (pngtuberModelUpload) {
        pngtuberModelUpload.addEventListener('change', async (e) => {
            if (e.target.files.length === 0) return;
            await uploadPNGTuberFiles(e.target.files, pngtuberModelUpload);
        });
    }

    if (pngtuberPackageUpload) {
        pngtuberPackageUpload.addEventListener('change', async (e) => {
            if (e.target.files.length === 0) return;
            await uploadPNGTuberFiles(e.target.files, pngtuberPackageUpload);
        });
    }

    // VRM/ZIP模型上传（单个文件）
    vrmFileUpload.addEventListener('change', async (e) => {
        const files = Array.from(e.target.files);
        if (files.length === 0) return;

        // 检查是否为 ZIP 包（MMD 模型 + 纹理）
        const zipFile = files.find(f => f.name.toLowerCase().endsWith('.zip'));
        if (zipFile) {
            showStatus('正在上传MMD模型包（ZIP）...', 0);
            setControlsDisabled(true);
            try {
                const formData = new FormData();
                formData.append('file', zipFile);
                const response = await fetch('/api/model/mmd/upload_zip', {
                    method: 'POST',
                    body: formData
                });
                const result = await response.json();
                if (result.success) {
                    showStatus(`${result.message}`, 3000);
                    await loadLive3DModels();
                } else {
                    showStatus(t('live2d.uploadFailed', 'Upload failed: {{error}}', { error: legacyModelUploadError(result) }), 3000);
                }
            } catch (error) {
                console.error('上传MMD ZIP包失败:', error);
                showStatus(`上传失败: ${error.message}`, 3000);
            } finally {
                setControlsDisabled(false);
                vrmFileUpload.value = '';
            }
            return;
        }

        // 检查文件类型（VRM）
        const vrmFile = files.find(f => f.name.toLowerCase().endsWith('.vrm'));
        if (!vrmFile) {
            uploadStatus.textContent = t('live2d.uploadVRMFailed', '✗ 请选择 .vrm 或 .zip 文件', { error: '请选择 .vrm 或 .zip 文件' });
            setUploadStatusTone('error');
            setTimeout(() => {
                uploadStatus.textContent = '';
            }, 3000);
            vrmFileUpload.value = '';
            return;
        }

        uploadStatus.textContent = t('live2d.uploadingVRMModel', '正在上传VRM模型...');
        setUploadStatusTone('info');
        uploadBtn.disabled = true;

        try {
            const formData = new FormData();
            // VRM模型只需要上传单个.vrm文件
            // 注意：后端参数名是 file（单数），不是 files
            formData.append('file', vrmFile, vrmFile.name);

            const response = await (async () => {
                async function sendVrmUpload(forceRefresh) {
                    const csrfHeaders = await getModelManagerMutationHeaders(forceRefresh);
                    return fetch('/api/model/vrm/upload', {
                        method: 'POST',
                        headers: csrfHeaders,
                        body: formData
                    });
                }
                const firstResp = await sendVrmUpload(false);
                if (firstResp.status === 403 && typeof firstResp.clone === 'function') {
                    let shouldRetryCsrf = false;
                    try {
                        const errPayload = await firstResp.clone().json();
                        shouldRetryCsrf = Boolean(errPayload && errPayload.error_code === 'csrf_validation_failed');
                    } catch (_) { /* keep original 403 */ }
                    if (shouldRetryCsrf) {
                        return sendVrmUpload(true);
                    }
                }
                return firstResp;
            })();

            const result = await response.json();

            if (result.success) {
                uploadStatus.textContent = t('live2d.uploadVRMSuccess', `✓ ${result.message}`, { message: result.message });
                setUploadStatusTone('success');

                // 【新增】在上传成功后，先检测并修正模型朝向，然后再添加到列表

                if (result.model_path && window.VRMOrientationDetector && window.vrmManager) {
                    try {
                        uploadStatus.textContent = t('live2d.vrmUpload.detectingOrientation', '正在检测并修正模型朝向...');

                        // 转换模型路径为URL格式
                        // result.model_path 可能是本地路径（如 C:/Users/.../file.vrm）
                        // 需要转换为URL格式（如 /user_vrm/file.vrm）
                        let modelUrl = result.model_path;

                        // 使用 ModelPathHelper 标准化路径（处理 Windows 路径、相对路径等）
                        modelUrl = ModelPathHelper.normalizeModelPath(modelUrl, 'model');

                        await detectAndReportUploadedVrmOrientation(modelUrl);
                    } catch (orientationError) {
                        console.warn('检测模型朝向时出错，将继续添加到列表:', orientationError);
                        if (!vrmSelectionLoadsDisposed) {
                            uploadStatus.textContent = t('live2d.vrmUpload.orientationDetectionFailed', '⚠ 朝向检测失败，但模型已上传');
                        }
                    }
                }

                // 重新加载模型列表（Live3D 模式下需同时包含 MMD 模型）
                setTimeout(async () => {
                    try {
                        // 保存当前选中值，loadLive3DModels/loadVRMModels 会重建 vrmModelSelect
                        const prevValue = vrmModelSelect ? vrmModelSelect.value : '';
                        if (currentModelType === 'live3d') {
                            await loadLive3DModels();
                        } else {
                            await loadVRMModels();
                        }
                        // 自动选择新上传的模型
                        if (result.model_path && vrmModelSelect) {
                            // 尝试匹配模型路径
                            const modelPath = result.model_path;
                            // 先尝试直接匹配完整路径
                            let option = Array.from(vrmModelSelect.options).find(opt => opt.value === modelPath);
                            // 如果没找到，尝试匹配文件名
                            if (!option && result.model_name) {
                                const fileName = result.model_name + '.vrm';
                                option = Array.from(vrmModelSelect.options).find(opt => {
                                    const optPath = opt.value;
                                    return optPath && (optPath.endsWith(fileName) || optPath.includes(fileName));
                                });
                            }

                            if (option) {
                                vrmModelSelect.value = option.value;
                                // 触发change事件以加载模型
                                vrmModelSelect.dispatchEvent(new Event('change'));
                            } else if (prevValue) {
                                // 新模型未匹配到，恢复之前的选中项
                                const restore = Array.from(vrmModelSelect.options).find(opt => opt.value === prevValue);
                                if (restore) {
                                    vrmModelSelect.value = prevValue;
                                    updateVRMModelSelectButtonText();
                                }
                            } else {
                                console.warn('无法自动选择上传的模型，请手动选择');
                            }
                        }

                        uploadStatus.textContent = '';
                    } catch (e) {
                        console.error('重新加载VRM模型列表失败:', e);
                    }
                }, 1500);
            } else {
                uploadStatus.textContent = t('live2d.uploadVRMFailed', 'Upload failed: {{error}}', { error: legacyModelUploadError(result) });
                setUploadStatusTone('error');
                setTimeout(() => {
                    uploadStatus.textContent = '';
                }, 5000);
            }
        } catch (error) {
            console.error('上传失败:', error);
            uploadStatus.textContent = t('live2d.uploadVRMError', `✗ 上传失败: ${error.message}`, { error: error.message });
            setUploadStatusTone('error');
            setTimeout(() => {
                uploadStatus.textContent = '';
            }, 5000);
        } finally {
            uploadBtn.disabled = false;
            // 重置file input以允许重新选择同一个文件
            vrmFileUpload.value = '';
        }
    });

    // 删除模型功能
    var selectedDeleteModels = new Set();
    let deleteModelModalGeneration = 0;

    function showDeleteModelModal() {
        if (deleteModelModal) {
            const generation = ++deleteModelModalGeneration;
            deleteModelModal.classList.add('show');
            selectedDeleteModels.clear();
            updateConfirmDeleteButton();
            if (typeof openDeleteModalFocus === 'function') {
                openDeleteModalFocus(deleteModelModal, typeof deleteModelBtn !== 'undefined' ? deleteModelBtn : null);
            }
            return loadUserModels(generation);
        }
    }

    function hideDeleteModelModal() {
        deleteModelModalGeneration++;
        if (deleteModelModal) {
            const wasOpen = deleteModelModal.classList.contains('show');
            deleteModelModal.classList.remove('show');
            selectedDeleteModels.clear();
            if (typeof closeDeleteModalFocus === 'function') {
                closeDeleteModalFocus(deleteModelModal, typeof deleteModelBtn !== 'undefined' ? deleteModelBtn : null, wasOpen);
            }
        }
    }

    async function loadUserModels(generation = deleteModelModalGeneration) {
        const isCurrent = () => generation === deleteModelModalGeneration && deleteModelModal?.classList.contains('show');
        if (!isCurrent()) return;
        try {
            userModelList.innerHTML = '<div class="empty-message">' + t('live2d.loadingModels', '加载中...') + '</div>';

            // 并行加载 Live2D、VRM、MMD、PNGTuber 用户模型
            const [live2dResult, vrmResult, mmdResult, pngtuberResult] = await Promise.all([
                RequestHelper.fetchJson('/api/live2d/user_models').catch(() => ({ success: false })),
                RequestHelper.fetchJson('/api/model/vrm/models').catch(() => ({ success: false })),
                RequestHelper.fetchJson('/api/model/mmd/models').catch(() => ({ success: false })),
                RequestHelper.fetchJson('/api/model/pngtuber/models').catch(() => ({ success: false }))
            ]);

            if (!isCurrent()) return;
            // 整合所有用户模型到统一列表
            const allUserModels = [];

            // Live2D 模型（注意：/api/live2d/user_models 也会返回 VRM 模型，需要过滤掉）
            if (live2dResult.success && Array.isArray(live2dResult.models)) {
                live2dResult.models.forEach(m => {
                    // 过滤掉 VRM 和 MMD 模型（它们有自己的 API）
                    if (m.type === 'vrm' || m.type === 'mmd') return;
                    allUserModels.push({
                        id: 'live2d:' + m.name,
                        name: m.name,
                        displayName: m.name.replace(/\.model3$/i, ''),
                        type: 'live2d',
                        typeLabel: 'Live2D',
                        source: m.source === 'user_documents' ? t('live2d.userDocuments', '用户文档') : t('live2d.localUpload', '本地上传'),
                        deleteKey: m.name,
                        path: m.path || ''
                    });
                });
            }

            // VRM 模型（只显示 user 位置）
            if (vrmResult.success && Array.isArray(vrmResult.models)) {
                vrmResult.models.filter(m => m.location === 'user').forEach(m => {
                    allUserModels.push({
                        id: 'vrm:' + m.url,
                        name: m.name,
                        displayName: m.name,
                        type: 'vrm',
                        typeLabel: 'VRM',
                        source: m.filename,
                        deleteKey: m.url,
                        url: m.url
                    });
                });
            }

            // MMD 模型（只显示 user 位置）
            if (mmdResult.success && Array.isArray(mmdResult.models)) {
                mmdResult.models.filter(m => m.location === 'user').forEach(m => {
                    allUserModels.push({
                        id: 'mmd:' + m.url,
                        name: m.name,
                        displayName: m.name,
                        type: 'mmd',
                        typeLabel: 'MMD',
                        source: m.filename,
                        deleteKey: m.url,
                        url: m.url
                    });
                });
            }

            // PNGTuber 模型（只显示 user 位置）
            if (pngtuberResult.success && Array.isArray(pngtuberResult.models)) {
                pngtuberResult.models.filter(m => !m.location || m.location === 'user').forEach(m => {
                    allUserModels.push({
                        id: 'pngtuber:' + (m.folder || m.name),
                        name: m.name,
                        displayName: m.name || m.folder,
                        type: 'pngtuber',
                        typeLabel: 'PNGTuber',
                        source: m.folder || m.filename || '',
                        deleteKey: m.folder || m.name,
                        url: m.url,
                        folder: m.folder
                    });
                });
            }

            if (allUserModels.length === 0) {
                userModelList.innerHTML = '<div class="empty-message">' + t('live2d.noUserModels', '暂无可删除的用户模型') + '</div>';
                return;
            }

            userModelList.innerHTML = '';
            // 获取当前使用中的模型标识
            const currentLive2DName = currentModelInfo ? currentModelInfo.name : '';
            const currentLive3DUrl = (typeof vrmModelSelect !== 'undefined' && vrmModelSelect) ? vrmModelSelect.value : '';
            const boundPNGTuberKeys = getBoundPNGTuberDeleteKeys();

            allUserModels.forEach(model => {
                const item = document.createElement('div');
                item.className = 'model-item';

                // 检查是否正在使用
                let isBound = false;
                if (model.type === 'live2d') {
                    isBound = currentLive2DName === model.name;
                } else if (model.type === 'pngtuber') {
                    // 与 deleteSelectedModels 安全检查复用同一判定（含类型门控与
                    // 已提交/pending 双槽）：被禁用的即会被拦截的，消除「复选框
                    // 可勾选、确认时却被静默移除」的不一致
                    isBound = isBoundPNGTuberDeleteKey(
                        model.deleteKey || model.folder || model.name,
                        boundPNGTuberKeys.committed,
                        boundPNGTuberKeys.pending
                    );
                } else {
                    isBound = currentLive3DUrl === model.url;
                }

                const checkbox = document.createElement('input');
                checkbox.type = 'checkbox';
                checkbox.id = 'del-' + model.id;
                checkbox.value = model.id;
                checkbox.setAttribute('data-type', model.type);
                checkbox.setAttribute('data-delete-key', model.deleteKey);

                if (isBound) {
                    checkbox.disabled = true;
                    checkbox.title = t('live2d.cannotDeleteBoundModel', '无法删除当前正在使用的模型');
                }

                const typeBadge = document.createElement('span');
                typeBadge.className = `mm-type-badge mm-type-badge--${model.type || 'live2d'}`;
                typeBadge.textContent = model.typeLabel;

                const label = document.createElement('label');
                label.setAttribute('for', 'del-' + model.id);
                label.textContent = model.displayName;

                const sourceSpan = document.createElement('span');
                sourceSpan.className = 'model-source';
                sourceSpan.textContent = model.source;

                let boundBadge = null;
                if (isBound) {
                    boundBadge = document.createElement('span');
                    boundBadge.className = 'mm-bound-badge';
                    boundBadge.textContent = t('live2d.modelInUse', '使用中');
                }

                const pawmark = document.createElement('i');
                pawmark.className = 'nk-pawmark';
                pawmark.setAttribute('aria-hidden', 'true');

                checkbox.addEventListener('change', (e) => {
                    if (e.target.checked) {
                        selectedDeleteModels.add(e.target.value);
                        window.NekoUI?.flash?.(pawmark);
                    } else {
                        selectedDeleteModels.delete(e.target.value);
                        window.NekoUI?.flashOff?.(pawmark);
                    }
                    updateConfirmDeleteButton();
                });

                item.appendChild(checkbox);
                item.appendChild(pawmark);
                item.appendChild(typeBadge);
                item.appendChild(label);
                item.appendChild(sourceSpan);
                if (boundBadge) {
                    item.appendChild(boundBadge);
                }
                userModelList.appendChild(item);
            });
        } catch (error) {
            if (!isCurrent()) return;
            console.error('Failed to load user models:', error);
            userModelList.innerHTML = '<div class="empty-message">' + t('live2d.loadModelsFailed', '加载模型失败') + '</div>';
        }
    }

    function updateConfirmDeleteButton() {
        if (confirmDeleteBtn) {
            confirmDeleteBtn.disabled = selectedDeleteModels.size === 0;
            const count = selectedDeleteModels.size || 0;
            confirmDeleteBtn.textContent = t('live2d.deleteSelected', '删除选中 ({{count}})', { count: count });
        }
    }

    // 删除防护比对：已提交的当前模型与加载进行中的 pending 预览可能是两个不同模型
    // （A 正在显示时又选了 B 加载），两者都必须拦删；空 folder 不参与匹配，避免误拦。
    function isBoundPNGTuberDeleteKey(key, committedFolder, pendingFolder) {
        if (!key) return false;
        return (!!committedFolder && key === committedFolder)
            || (!!pendingFolder && key === pendingFolder);
    }

    // PNGTuber 的两个「绑定中」标识槽位，删除弹窗 UI 与 deleteSelectedModels 安全检查
    // 共用，保证复选框禁用态与确认时的拦截永远一致：committed=已提交模型（按类型门控，
    // folder 缺失时回退 name），pending=加载中的在途预览。
    function getBoundPNGTuberDeleteKeys() {
        return {
            committed: currentModelInfo && currentModelInfo.type === 'pngtuber'
                ? (currentModelInfo.folder || currentModelInfo.name || '')
                : '',
            pending: pendingPNGTuberPreview ? pendingPNGTuberPreview.folder : '',
        };
    }

    async function deleteSelectedModels() {
        if (selectedDeleteModels.size === 0) return;
        const generation = deleteModelModalGeneration;

        // 解析选中模型的 type:key 格式
        function parseModelId(id) {
            const idx = id.indexOf(':');
            if (idx === -1) return { type: 'live2d', key: id };
            return { type: id.substring(0, idx), key: id.substring(idx + 1) };
        }

        // 安全防护：移除当前绑定的模型，不允许删除。
        // 加载进行中的 PNGTuber 预览（currentModelInfo 尚未提交）同样视为绑定中，
        // 否则「预览加载期间删除该模型」会绕过防护，删完预览又把模型显示回来。
        // 已提交与 pending 是两个槽位（A 正在显示时选了 B 加载），分别比对，
        // 不能用 || 折叠成单槽——否则加载中的那个会失去防护。
        //
        // 绑定状态不是一次性快照：确认框 await showConfirm 等待期间（以及删除循环
        // 里每个 DELETE 的 await 之间），角色配置重载/跨窗口切换等异步流程可能登记
        // 新的 pending 预览或提交新的 currentModelInfo，live2d/live3d 的绑定同样会
        // 变化。因此封装成「每次调用都读取最新状态」的判定，确认前过滤与删除循环
        // 内的逐项复查共用。
        const isDeleteBoundModel = (type, key) => {
            const live2DName = currentModelInfo ? currentModelInfo.name : '';
            const live3DUrl = (typeof vrmModelSelect !== 'undefined' && vrmModelSelect) ? vrmModelSelect.value : '';
            const boundPNGTuberKeys = getBoundPNGTuberDeleteKeys();
            return (type === 'live2d' && key === live2DName) ||
                   (type === 'pngtuber' && isBoundPNGTuberDeleteKey(key, boundPNGTuberKeys.committed, boundPNGTuberKeys.pending)) ||
                   ((type === 'vrm' || type === 'mmd') && key === live3DUrl);
        };
        // 确认前快照，仅供下方 Live2D 刷新块的既有引用使用
        const currentLive2DName = currentModelInfo ? currentModelInfo.name : '';
        for (const modelId of [...selectedDeleteModels]) {
            const { type, key } = parseModelId(modelId);
            if (isDeleteBoundModel(type, key)) {
                selectedDeleteModels.delete(modelId);
                showStatus(t('live2d.cannotDeleteBoundModel', '无法删除当前正在使用的模型'), 2000);
                updateConfirmDeleteButton();
            }
        }
        if (selectedDeleteModels.size === 0) return;

        const message = t('live2d.confirmDelete', '确定要删除选中的 {{count}} 个模型吗？此操作不可恢复。', { count: selectedDeleteModels.size });
        const title = t('live2d.deleteModelTitle', '删除已导入模型');
        const confirmedModels = [...selectedDeleteModels];
        const confirmDelete = await showConfirm(message, title, { danger: true });
        if (!confirmDelete || generation !== deleteModelModalGeneration) {
            if (!confirmDelete && generation === deleteModelModalGeneration && typeof syncDeleteModalFocusAfterConfirm === 'function') {
                syncDeleteModalFocusAfterConfirm(typeof deleteModelModal !== 'undefined' ? deleteModelModal : null);
            }
            return;
        }

        confirmDeleteBtn.disabled = true;
        confirmDeleteBtn.textContent = t('live2d.deleting', '删除中...');

        let successCount = 0;
        let failCount = 0;
        let skippedBoundCount = 0;
        let lastErrorMessage = '';
        let deletedLive2D = false;
        let deletedLive3D = false;
        let deletedPNGTuber = false;

        // 遍历快照 + 逐项 has() 复查：删除期间弹窗仍可交互（只禁用了确认按钮）——
        // 用户点取消/关闭（hideDeleteModelModal 会 clear()）或取消勾选时，未访问项
        // 必须跳过；而删除中途新勾选的项没有经过确认框，不得被访问并删除。
        // 快照+has() 同时保住这两个语义；循环体自身不修改 Set。
        for (const modelId of confirmedModels) {
            if (generation !== deleteModelModalGeneration) break;
            if (!selectedDeleteModels.has(modelId)) continue;
            const { type, key } = parseModelId(modelId);
            // DELETE 发出前用最新绑定状态逐项复查：确认框等待期间异步流程可能已把
            // 该模型变成「使用中」（新登记的 pending 预览 / 新提交的 currentModelInfo），
            // 前一个 DELETE 的 await 也给后续项留出了同样的时间窗
            if (isDeleteBoundModel(type, key)) {
                skippedBoundCount++;
                continue;
            }
            try {
                let result;
                if (type === 'live2d') {
                    result = await RequestHelper.fetchJson(
                        `/api/live2d/model/${encodeURIComponent(key)}`,
                        { method: 'DELETE' }
                    );
                    deletedLive2D = true;
                } else if (type === 'vrm') {
                    result = await RequestHelper.fetchJson(
                        '/api/model/vrm/model',
                        { method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url: key }) }
                    );
                    deletedLive3D = true;
                } else if (type === 'mmd') {
                    result = await RequestHelper.fetchJson(
                        '/api/model/mmd/model',
                        { method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url: key }) }
                    );
                    deletedLive3D = true;
                } else if (type === 'pngtuber') {
                    result = await RequestHelper.fetchJson(
                        '/api/model/pngtuber/model',
                        { method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ folder: key }) }
                    );
                    deletedPNGTuber = true;
                }
                if (result && result.success) {
                    successCount++;
                } else {
                    console.error(`Failed to delete model ${modelId}:`, result && result.error);
                    if (result && result.error) lastErrorMessage = String(result.error);
                    failCount++;
                }
            } catch (error) {
                console.error(`Error deleting model ${modelId}:`, error);
                lastErrorMessage = error && error.message ? String(error.message) : String(error);
                failCount++;
            }
        }

        await loadUserModels(generation);
        if (generation === deleteModelModalGeneration) {
            selectedDeleteModels.clear();
            updateConfirmDeleteButton();
        }

        // 刷新 Live2D 模型列表
        if (deletedLive2D && currentModelType === 'live2d') {
            try {
                availableModels = await RequestHelper.fetchJson('/api/live2d/models');
                modelSelect.innerHTML = `<option value="" data-placeholder="true">${t('live2d.pleaseSelectModel', '选择模型')}</option>`;
                availableModels.forEach(model => {
                    modelSelect.appendChild(createLive2DModelOption(model));
                });

                if (successCount > 0 && currentLive2DName) {
                    const wasDeleted = [...selectedDeleteModels].some(id => {
                        const p = parseModelId(id);
                        return p.type === 'live2d' && p.key === currentLive2DName;
                    });
                    // 注意：上面的 safety check 已阻止删当前模型，这里是 fallback
                }
            } catch (e) {
                console.error('重新加载Live2D模型列表失败:', e);
            }
        }

        // 刷新 Live3D 模型下拉（VRM/MMD）
        if (deletedLive3D) {
            const getSelectionGen = () => (typeof userModelSelectionGeneration === 'number' ? userModelSelectionGeneration : 0);
            const selectionGenAtSnapshot = getSelectionGen();
            const prevVrmValue = vrmModelSelect ? vrmModelSelect.value : '';
            const prevMmdValue = mmdModelSelect ? mmdModelSelect.value : '';
            const loadJobAtSnapshot = (typeof vrmSelectionLoad !== 'undefined') ? vrmSelectionLoad : null;
            const prevVrmWasPending = !!(loadJobAtSnapshot && prevVrmValue && loadJobAtSnapshot.modelUrl === prevVrmValue && !loadJobAtSnapshot.admitted);
            const restoreSelectSelection = (selectEl, prevValue, modelKind, selectionChanged) => {
                if (!selectEl || !selectEl.options) return false;
                const options = Array.from(selectEl.options);
                let matched = (!selectionChanged && prevValue)
                    ? (options.find(opt => opt.value === prevValue) || null)
                    : null;
                const activeLoadUrl = modelKind === 'vrm'
                    ? ((typeof vrmSelectionLoad !== 'undefined' && vrmSelectionLoad?.modelUrl)
                        || (typeof vrmAdmittedSelectionLoad !== 'undefined' && vrmAdmittedSelectionLoad?.modelUrl)
                        || '')
                    : '';
                const infoCandidates = (currentModelInfo && (
                    modelKind === 'vrm'
                        ? (currentModelInfo.type === 'vrm' || currentModelInfo.type === 'mmd')
                        : currentModelInfo.type === 'mmd'
                ))
                    ? [currentModelInfo.url, currentModelInfo.path]
                    : [];
                const activeCandidates = [activeLoadUrl, ...infoCandidates].filter(Boolean);
                if (!matched && activeCandidates.length > 0) {
                    for (const candidate of activeCandidates) {
                        matched = options.find(opt => {
                            const dataPath = typeof opt.getAttribute === 'function' ? opt.getAttribute('data-path') : '';
                            return opt.value === candidate || (dataPath && dataPath === candidate);
                        }) || null;
                        if (matched) break;
                    }
                }
                if (matched) {
                    selectEl.value = matched.value;
                    return true;
                }
                return false;
            };
            try {
                if (typeof loadLive3DModels === 'function') {
                    await loadLive3DModels();
                    const prevVrmVetoed = !!(prevVrmWasPending && loadJobAtSnapshot.vetoed);
                    const vrmSelectionChanged = getSelectionGen() !== selectionGenAtSnapshot
                        || prevVrmVetoed
                        || (typeof vrmSelectionLoad !== 'undefined' && !!(vrmSelectionLoad?.modelUrl && vrmSelectionLoad.modelUrl !== prevVrmValue));
                    if (restoreSelectSelection(vrmModelSelect, prevVrmValue, 'vrm', vrmSelectionChanged)
                        && typeof updateVRMModelSelectButtonText === 'function') {
                        updateVRMModelSelectButtonText();
                    }
                }
                if (typeof loadMMDModels === 'function') {
                    await loadMMDModels();
                    const mmdSelectionChanged = getSelectionGen() !== selectionGenAtSnapshot;
                    if (restoreSelectSelection(mmdModelSelect, prevMmdValue, 'mmd', mmdSelectionChanged)
                        && typeof updateMMDModelSelectButtonText === 'function') {
                        updateMMDModelSelectButtonText();
                    }
                }
            } catch (e) {
                console.error('重新加载Live3D模型列表失败:', e);
            }
        }

        if (deletedPNGTuber) window.dispatchEvent(new CustomEvent('pngtuber-optional-refresh'));
        if (deletedPNGTuber && currentModelType === 'pngtuber') {
            try {
                if (typeof loadPNGTuberModels === 'function') await loadPNGTuberModels();
            } catch (e) {
                console.error('重新加载PNGTuber模型列表失败:', e);
            }
        }

        // 有项被绑定复查拦下时把数量并入结果弹窗：状态条 toast 只有 2 秒且先于
        // 列表刷新，用户「选了 3 个只删了 2 个」时需要一个持久的说明。文案只计算
        // 一次，全拦下分支复用同一段；结果弹窗必带跳过数量后，循环后的 2 秒状态条
        // 属于重复反馈，已移除。
        const skippedMessage = skippedBoundCount > 0
            ? t('live2d.deleteSkippedBound', '跳过 {{count}} 个正在使用的模型', { count: skippedBoundCount })
            : '';
        const skippedPart = skippedMessage ? `，${skippedMessage}` : '';
        if (successCount > 0) {
            const successMessage = t('live2d.deleteSuccess', '✓ 成功删除 {{count}} 个模型', { count: successCount }) + (failCount > 0 ? `，${t('live2d.deleteFailed', '失败 {{count}} 个', { count: failCount })}` : '') + skippedPart;
            await showAlert(successMessage);
        } else if (failCount > 0) {
            const failedPart = t('live2d.deleteFailed', '失败 {{count}} 个', { count: failCount, reason: lastErrorMessage });
            const reasonPart = lastErrorMessage ? `：${lastErrorMessage}` : '';
            await showAlert(`✗ ${failedPart}${reasonPart}${skippedPart}`);
        } else if (skippedMessage) {
            // 全部被拦下：不弹「失败 0 个」误报，但弹窗是唯一持久的结果反馈
            await showAlert(skippedMessage);
        }
        if (generation === deleteModelModalGeneration && typeof syncDeleteModalFocusAfterConfirm === 'function') {
            syncDeleteModalFocusAfterConfirm(typeof deleteModelModal !== 'undefined' ? deleteModelModal : null);
        }
    }

    if (deleteModelBtn) {
        deleteModelBtn.addEventListener('click', showDeleteModelModal);
    }

    if (closeDeleteModal) {
        closeDeleteModal.addEventListener('click', hideDeleteModelModal);
    }

    if (cancelDeleteBtn) {
        cancelDeleteBtn.addEventListener('click', hideDeleteModelModal);
    }

    if (confirmDeleteBtn) {
        confirmDeleteBtn.addEventListener('click', deleteSelectedModels);
    }

    if (deleteModelModal) {
        deleteModelModal.addEventListener('click', (e) => {
            if (e.target === deleteModelModal) {
                hideDeleteModelModal();
            }
        });
    }
    if (deleteMMDModelModal) {
        deleteMMDModelModal.addEventListener('click', (e) => {
            if (e.target === deleteMMDModelModal) {
                hideDeleteMMDModelModal();
            }
        });
    }
    if (deleteMMDAnimationModal) {
        deleteMMDAnimationModal.addEventListener('click', (e) => {
            if (e.target === deleteMMDAnimationModal) {
                hideDeleteMMDAnimationModal();
            }
        });
    }
    document.addEventListener('keydown', (e) => {
        // 共享二次确认/提示弹窗（common_dialogs .modal-overlay）在最顶层时，由它独占 Escape 与 Tab
        if (hasTopLevelOverlayModal()) return;
        const activeDeleteModal = [
            { modal: deleteModelModal, hide: hideDeleteModelModal },
            { modal: deleteMMDModelModal, hide: hideDeleteMMDModelModal },
            { modal: deleteMMDAnimationModal, hide: hideDeleteMMDAnimationModal },
        ].find((entry) => entry.modal?.classList.contains('show'));
        if (!activeDeleteModal) return;

        if (e.key === 'Escape') {
            e.preventDefault();
            activeDeleteModal.hide();
            return;
        }
        if (e.key === 'Tab') {
            const focusables = getDeleteModalFocusables(activeDeleteModal.modal);
            if (!focusables.length) {
                e.preventDefault();
                focusDeleteModal(activeDeleteModal.modal);
                return;
            }
            const first = focusables[0];
            const last = focusables[focusables.length - 1];
            const active = document.activeElement;
            if (!activeDeleteModal.modal.contains(active)) {
                e.preventDefault();
                (e.shiftKey ? last : first).focus({ preventScroll: true });
            } else if (e.shiftKey && active === first) {
                e.preventDefault();
                last.focus({ preventScroll: true });
            } else if (!e.shiftKey && active === last) {
                e.preventDefault();
                first.focus({ preventScroll: true });
            }
        }
    });

    function workshopPreviewLoaded() {
        return Boolean(Live2DManager.workshopModelFilesUrl(window.live2dManager?._lastLoadedModelPath));
    }

    function safeDecodeWorkshopPath(file) {
        try { return decodeURIComponent(file); } catch (_) { return file; }
    }

    // Listing names keep filesystem spelling; saved Workshop mappings use the URL spelling.
    function workshopPersistentSpelling(file) {
        const files = currentModelFiles && currentModelFiles.expression_files || [];
        for (const listed of files) {
            const mapped = Live2DManager.workshopExpressionFile(listed);
            if (file === mapped) return mapped;
        }
        for (const listed of files) {
            if (file === listed) return Live2DManager.workshopExpressionFile(listed);
        }
        return file;
    }

    function samePersistentExpression(left, right, workshop) {
        if (left === right) return true;
        if (!workshop) return false;
        const leftMapped = workshopPersistentSpelling(left);
        const rightMapped = workshopPersistentSpelling(right);
        return leftMapped === rightMapped
            || safeDecodeWorkshopPath(leftMapped) === safeDecodeWorkshopPath(rightMapped);
    }

    function persistentExpressionDisplayName(file, workshop) {
        let shown = String(file || '');
        if (workshop) shown = safeDecodeWorkshopPath(workshopPersistentSpelling(shown));
        return shown.split('/').pop().replace(/\.exp3\.json$/i, '');
    }

    // 更新常驻表情选择框
    async function updatePersistentExpressionSelect() {
        const persistentSelect = document.getElementById('persistent-expression-select');
        const persistentSelectBtn = document.getElementById('persistent-expression-select-btn');
        const persistentDropdown = document.getElementById('persistent-expression-dropdown');

        if (!currentModelFiles || !currentModelFiles.expression_files) {
            persistentSelect.disabled = true;
            if (persistentSelectBtn) persistentSelectBtn.disabled = true;
            if (persistentDropdown) persistentDropdown.innerHTML = '';
            return;
        }

        // 只显示 .exp3.json 文件
        const exp3Files = currentModelFiles.expression_files.filter(file => file.toLowerCase().endsWith('.exp3.json'));
        const workshop = Boolean(Live2DManager.workshopModelFilesUrl(window.live2dManager?._lastLoadedModelPath));

        // 更新隐藏的 select 元素
        persistentSelect.innerHTML = `<option value="" data-i18n="live2d.selectPersistentExpression">${t('live2d.selectPersistentExpression', '选择常驻表情')}</option>`;
        exp3Files.forEach(file => {
            const option = document.createElement('option');
            // Scanned names keep a literal percent; the Workshop mapping must store the URL spelling.
            option.value = workshop ? Live2DManager.workshopExpressionFile(file) : file;
            option.textContent = persistentExpressionDisplayName(
                workshop ? Live2DManager.workshopExpressionFile(file) : file,
                workshop,
            );
            persistentSelect.appendChild(option);
        });

        // 确保选择框的值是空的（因为按钮始终显示默认文字）
        persistentSelect.value = '';

        // 使用 DropdownManager 更新下拉菜单（这样会自动绑定点击事件）
        if (persistentExpressionManager) {
            persistentExpressionManager.updateDropdown();
        }

        // 启用按钮和选择器
        persistentSelect.disabled = false;
        if (persistentSelectBtn) persistentSelectBtn.disabled = false;
    }

    // Keep each edit's read and write on the file actually loaded by the renderer.
    // Resolve only the committed model. The selector can already point at a pending load.
    window.getWardrobeLiveModel = () => {
        if (currentModelType !== 'live2d' || !live2dModel || !currentModelInfo ||
            live2dModel !== window.live2dManager?.getCurrentModel()) return null;
        return {
            model: live2dModel, name: currentModelInfo.name, path: live2DPreferencePath(currentModelInfo),
            mappingUrl: emotionMappingUrl(), workshop: workshopPreviewLoaded(),
            motions: currentModelFiles.motion_files || [], expressions: currentModelFiles.expression_files || [],
            reloadMapping: () => loadEmotionMappingForModel(currentModelInfo.name)
        };
    };

    function emotionMappingUrl(modelName = currentModelInfo.name) {
        return Live2DManager.emotionMappingUrl(modelName, window.live2dManager?._lastLoadedModelPath);
    }

    // 加载已配置的常驻表情
    async function loadPersistentExpressions() {
        const persistentList = document.getElementById('persistent-list');
        if (!currentModelInfo) {
            persistentList.style.display = 'none';
            return;
        }

        const loadGeneration = live2dModelLoadGeneration;
        const mappingUrl = emotionMappingUrl();
        try {
            // 使用 RequestHelper 确保统一的错误处理和超时
            const data = await RequestHelper.fetchJson(mappingUrl);
            if (!live2dPreviewStillCurrent(loadGeneration)) return;

            persistentList.replaceChildren();
            if (data && data.success && data.config && data.config.expressions && data.config.expressions['常驻']) {
                const persistentExpressions = data.config.expressions['常驻'];
                if (persistentExpressions && persistentExpressions.length > 0) {
                    const workshop = workshopPreviewLoaded();
                    persistentExpressions.forEach(file => {
                        const item = document.createElement('div');
                        item.className = 'persistent-item';
                        const fileName = persistentExpressionDisplayName(file, workshop);
                        const nameSpan = document.createElement('span');
                        nameSpan.textContent = fileName;
                        const deleteBtn = document.createElement('button');
                        deleteBtn.className = 'persistent-delete-btn';
                        deleteBtn.textContent = t('live2d.delete', '删除');
                        deleteBtn.addEventListener('click', () => {
                            if (!live2dPreviewStillCurrent(loadGeneration)) return;
                            removePersistentExpression(file);
                        });
                        item.appendChild(nameSpan);
                        item.appendChild(deleteBtn);
                        persistentList.appendChild(item);
                    });
                    persistentList.style.display = 'block';
                } else {
                    persistentList.style.display = 'none';
                }
            } else {
                persistentList.style.display = 'none';
            }
        } catch (e) {
            if (!live2dPreviewStillCurrent(loadGeneration)) return;
            console.error('加载常驻表情失败:', e);
            persistentList.style.display = 'none';
        }
    }

    // 添加常驻表情
    const persistentSelect = document.getElementById('persistent-expression-select');
    persistentSelect.addEventListener('change', async () => {
        const selectedFile = persistentSelect.value;
        if (!selectedFile || !currentModelInfo || !live2dModel) return;

        // 防止重复操作
        if (persistentSelect.disabled) return;
        persistentSelect.disabled = true;
        const loadGeneration = live2dModelLoadGeneration;

        try {
            // 获取当前配置（使用 RequestHelper 确保统一的错误处理和超时）
            const mappingUrl = emotionMappingUrl();
            const data = await RequestHelper.fetchJson(mappingUrl);
            if (!live2dPreviewStillCurrent(loadGeneration)) return;
            if (!data?.success || !data.config) {
                showStatus(t('live2d.persistentExpressionAddFailed', '添加常驻表情失败'), 2000);
                return;
            }
            const currentConfig = data.config;

            // 确保expressions对象存在
            if (!currentConfig.expressions) {
                currentConfig.expressions = {};
            }

            // 确保常驻表情数组存在
            if (!currentConfig.expressions['常驻']) {
                currentConfig.expressions['常驻'] = [];
            }

            // 检查是否已存在。工坊配置可能仍保存原始文件名，选项值则是 URL 拼写。
            const workshop = workshopPreviewLoaded();
            if (currentConfig.expressions['常驻'].some(file => samePersistentExpression(file, selectedFile, workshop))) {
                showStatus(t('live2d.persistentExpressionExists', '该表情已添加为常驻表情'), 2000);
                persistentSelect.value = '';
                return; // 注意：这里return后会在finally中恢复disabled状态
            }

            // 添加到常驻表情列表
            currentConfig.expressions['常驻'].push(selectedFile);

            // 保存配置（使用 RequestHelper 确保统一的错误处理和超时）
            const saveData = await RequestHelper.fetchJson(
                mappingUrl,
                {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(currentConfig)
                }
            );
            if (!live2dPreviewStillCurrent(loadGeneration)) return;
            if (saveData.success) {
                showStatus(t('live2d.persistentExpressionAdded', '常驻表情已添加'), 2000);
                await loadPersistentExpressions();
                if (!live2dPreviewStillCurrent(loadGeneration)) return;
                persistentSelect.value = '';
                // 立即应用常驻表情到预览模型
                if (window.live2dManager) {
                    try {
                        await window.live2dManager.syncEmotionMappingWithServer({ replacePersistentOnly: true });
                        if (!live2dPreviewStillCurrent(loadGeneration)) return;
                        await window.live2dManager.setupPersistentExpressions();
                    } catch (e) {
                        console.warn('应用常驻表情到预览模型失败:', e);
                    }
                }
            } else {
                showStatus(t('live2d.persistentExpressionAddFailed', '添加常驻表情失败'), 2000);
                persistentSelect.value = '';
            }
        } catch (e) {
            console.error('添加常驻表情失败:', e);
            if (live2dPreviewStillCurrent(loadGeneration)) {
                showStatus(t('live2d.persistentExpressionAddFailed', '添加常驻表情失败'), 2000);
                persistentSelect.value = '';
            }
        } finally {
            if (live2dPreviewStillCurrent(loadGeneration)) persistentSelect.disabled = false;
        }
    });

    // 删除常驻表情
    window.removePersistentExpression = async function (file) {
        if (!currentModelInfo || !live2dModel) return;
        const loadGeneration = live2dModelLoadGeneration;

        try {
            // 使用 RequestHelper 确保统一的错误处理和超时
            const mappingUrl = emotionMappingUrl();
            const data = await RequestHelper.fetchJson(mappingUrl);
            if (!live2dPreviewStillCurrent(loadGeneration)) return;

            const currentConfig = data && data.success ? (data.config || { motions: {}, expressions: {} }) : { motions: {}, expressions: {} };

            if (currentConfig.expressions && currentConfig.expressions['常驻']) {
                const index = currentConfig.expressions['常驻'].indexOf(file);
                if (index > -1) {
                    currentConfig.expressions['常驻'].splice(index, 1);

                    // 使用 RequestHelper 确保统一的错误处理和超时
                    const saveData = await RequestHelper.fetchJson(
                        mappingUrl,
                        {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify(currentConfig)
                        }
                    );
                    if (!live2dPreviewStillCurrent(loadGeneration)) return;
                    if (saveData.success) {
                        showStatus(t('live2d.persistentExpressionRemoved', '常驻表情已删除'), 2000);
                        await loadPersistentExpressions();
                        if (!live2dPreviewStillCurrent(loadGeneration)) return;
                        // 立即应用常驻表情变化到预览模型
                        if (window.live2dManager) {
                            try {
                                await window.live2dManager.syncEmotionMappingWithServer({ replacePersistentOnly: true });
                                if (!live2dPreviewStillCurrent(loadGeneration)) return;
                                await window.live2dManager.setupPersistentExpressions();
                            } catch (e) {
                                console.warn('应用常驻表情变化到预览模型失败:', e);
                            }
                        }
                    } else {
                        showStatus(t('live2d.persistentExpressionRemoveFailed', '删除常驻表情失败'), 2000);
                    }
                }
            }
        } catch (e) {
            console.error('删除常驻表情失败:', e);
            if (live2dPreviewStillCurrent(loadGeneration)) {
                showStatus(t('live2d.persistentExpressionRemoveFailed', '删除常驻表情失败'), 2000);
            }
        }
    };

    // 保存按钮已移除，因为表情在添加/删除时已自动保存

    // Helper functions
    function setControlsDisabled(disabled) {
        // 使用统一管理器控制选项条的启用/禁用
        if (motionManager) {
            if (disabled) motionManager.disable();
            else motionManager.enable();
        }
        if (expressionManager) {
            if (disabled) expressionManager.disable();
            else expressionManager.enable();
        }

        // 原有的控制逻辑（保留兼容性）
        motionSelect.disabled = disabled;
        const motionSelectBtn = document.getElementById('motion-select-btn');
        if (motionSelectBtn) motionSelectBtn.disabled = disabled;
        expressionSelect.disabled = disabled;
        const expressionSelectBtn = document.getElementById('expression-select-btn');
        if (expressionSelectBtn) expressionSelectBtn.disabled = disabled;
        playMotionBtn.disabled = disabled;
        playExpressionBtn.disabled = disabled;
        savePositionBtn.disabled = disabled;
        const persistentSelect = document.getElementById('persistent-expression-select');
        const persistentSelectBtn = document.getElementById('persistent-expression-select-btn');
        if (persistentSelect) persistentSelect.disabled = disabled;
        if (persistentSelectBtn) persistentSelectBtn.disabled = disabled;
    }

    function updateSelectWithOptions(select, options, defaultText, type) {
        const noMotionText = t('live2d.noMotion', '无动作');
        const noExpressionText = t('live2d.noExpression', '无表情');

        select.innerHTML = '';

        if (type === 'motion') {
            const noMotionOption = document.createElement('option');
            noMotionOption.value = '_no_motion_';
            noMotionOption.textContent = noMotionText;
            select.appendChild(noMotionOption);
        } else if (type === 'expression') {
            const noExpressionOption = document.createElement('option');
            noExpressionOption.value = '_no_expression_';
            noExpressionOption.textContent = noExpressionText;
            select.appendChild(noExpressionOption);
        }

        options.forEach(opt => {
            const option = document.createElement('option');
            option.value = opt;

            if (type === 'expression') {
                const displayName = opt.split('/').pop().replace('.exp3.json', '');
                option.textContent = displayName;
            } else if (type === 'motion') {
                const displayName = opt.split('/').pop().replace('.motion3.json', '');
                option.textContent = displayName;
            } else {
                option.textContent = opt;
            }
            select.appendChild(option);
        });

        if (type === 'motion' && motionManager) {
            motionManager.updateButtonText();
            motionManager.updateDropdown();
        } else if (type === 'expression' && expressionManager) {
            expressionManager.updateButtonText();
            expressionManager.updateDropdown();
        }
    }

    // 情绪映射加载
    async function loadEmotionMappingForModel(modelName) {
        const loadGeneration = live2dModelLoadGeneration;
        currentEmotionMapping = null;
        try {
            // 使用 RequestHelper 确保统一的错误处理和超时
            const data = await RequestHelper.fetchJson(emotionMappingUrl(modelName));
            if (!live2dPreviewStillCurrent(loadGeneration)) return;
            if (data && data.success && data.config) {
                currentEmotionMapping = data.config;
            } else {
                currentEmotionMapping = { motions: {}, expressions: {} };
            }
        } catch (e) {
            if (!live2dPreviewStillCurrent(loadGeneration)) return;
            currentEmotionMapping = { motions: {}, expressions: {} };
        }
    }

    // 智能检测并修正 VRM 模型朝向
    // 【强力调试版】智能检测并修正 VRM 模型朝向
    function autoCorrectVRMOrientation(vrm) {

        // 1. 检查对象是否存在
        if (!vrm) {
            console.error("【调试失败】传入的 vrm 是空的 (null/undefined)！无法检测。");
            // 尝试去 vrmManager 里找一下备用的
            if (window.vrmManager && window.vrmManager.model) {
                vrm = window.vrmManager.model;
            } else {
                return;
            }
        }

        // 2. 检查 Humanoid 组件
        if (!vrm.humanoid) {
            console.error("【调试失败】模型存在，但没有 Humanoid (人形骨骼) 组件！");
            return;
        }

        try {
            const humanoid = vrm.humanoid;
            const scene = vrm.scene;

            scene.updateMatrixWorld(true);

            const footNode = humanoid.getNormalizedBoneNode('leftFoot');
            const toesNode = humanoid.getNormalizedBoneNode('leftToes');

            if (footNode && toesNode) {
                const footPos = new THREE.Vector3();
                const toesPos = new THREE.Vector3();

                footNode.getWorldPosition(footPos);
                toesNode.getWorldPosition(toesPos);


                if (toesPos.z < footPos.z - 0.001) {
                    scene.rotation.y = Math.PI;
                } else {
                    scene.rotation.y = 0;
                }
            } else {
                console.warn('【VRM Check】⚠️ 未找到脚部骨骼 (leftFoot 或 leftToes 缺失)，无法判断。');
            }
        } catch (e) {
            console.error('【VRM Check】❌ 检测过程发生异常:', e);
        }
    }
    // 加载当前角色模型的函数
    // Keep the model manager mounted while selecting a different editing target.
    window.wardrobeSavedOptions = (config, type, liveName) => {
        const avatar = config?._reserved?.avatar ?? config?.avatar ?? {};
        if (type === 'pngtuber') return [findPNGTuberOptionByConfig(avatar.pngtuber || config?.pngtuber)];
        const path = key => {
            const entry = avatar[key] ?? config?.[key];
            return typeof entry === 'string' ? entry : entry?.model_path;
        };
        if (type === 'live2d') return [findLive2DOptionForSelection({name:liveName, path:path('live2d')})];
        return ['vrm','mmd'].map(key => {
            if (!path(key)) return null;
            return key === 'mmd' ? ModelPathHelper.findMmdOption(vrmModelSelect.options, path(key))
                : ModelPathHelper.findVrmOption(vrmModelSelect.options, path(key));
        });
    };
    window.wardrobeSaving = () => savingInProgress;
    window.previewWardrobeCharacter = async function (name, keepPreview = false) {
        if (savingInProgress) return false;
        const url = new URL(location.href);
        url.searchParams.set('lanlan_name', name);
        history.replaceState(history.state, '', url);
        window._modelManagerLanlanName = name;
        window._modelManagerHasSaved = false;
        rememberModelManagerLanlanNameFallback(name);
        const link = document.getElementById('parameter-editor-btn');
        if (link) link.href = '/live2d_parameter_editor?lanlan_name=' + encodeURIComponent(name);
        if (keepPreview) {
            window._savedModelSnapshot = null;
            window.hasUnsavedChanges = true;
            markModelChangedForCardFacePrompt();
        } else await loadCurrentCharacterModel();
        return true;
    };

    async function loadCurrentCharacterModel() {
        try {
            window._modelManagerLoadedFallbackModel = false;
            // 自动加载链携带的手动选择世代号：本链的任何 await（取角色名、
            // /api/characters、切换链）期间用户手动选了模型，整条链都应让位——
            // 同模式选择不会触发 switchModelDisplay，切换链世代号拦不住它
            const selectionGenerationAtStart = userModelSelectionGeneration;
            // 获取角色名称
            const lanlanName = await getLanlanName();
            if (!lanlanName) {
                return;
            }

            // 获取角色配置（使用 RequestHelper 确保统一的错误处理和超时）
            const charactersData = await RequestHelper.fetchJson('/api/characters');
            const catgirlConfig = charactersData['猫娘']?.[lanlanName];

            if (!catgirlConfig) {
                return;
            }

            // 手动选择世代号复查（在 catgirlConfig 提取之后）：用户已手动选过模型，
            // 自动加载链整体让位——但休眠 Live2D 绑定仍须记录。当前类型不是 live2d
            // 时，本链是唯一记录角色 _reserved.avatar.live2d 的路径，漏记会让之后
            // 切到 live2d 时 reloadSelectedLive2DModelAfterModeSwitch 读到全局单槽里
            // 跨角色的旧选择，用户再保存就把错误的 Live2D 绑定写进当前角色。
            // live2d 模式下不补记：让本链失效的那次手选已通过 rememberLive2DSelection
            // 写入同一全局槽，覆盖会造成「界面显示 B、记忆是 A」的错位。
            if (selectionGenerationAtStart !== userModelSelectionGeneration) {
                if (currentModelType !== 'live2d') {
                    rememberDormantLive2DModelFromCharacterConfig(catgirlConfig, lanlanName);
                }
                return;
            }

            // 检查模型类型
            // 安全地检查 VRM / MMD 模型路径是否存在且有效（含 _reserved 迁移路径）
            const _isValidPath = (v) => {
                if (v === undefined || v === null) return false;
                const s = String(typeof v === 'object' && v.model_path ? v.model_path : v).trim();
                const lower = s.toLowerCase();
                return s !== '' && lower !== 'undefined' && lower !== 'null'
                    && !s.includes('undefined') && !s.includes('null');
            };
            const hasValidVRMPath = _isValidPath(catgirlConfig._reserved?.avatar?.vrm?.model_path)
                || _isValidPath(catgirlConfig.vrm);
            const hasValidMMDPath = _isValidPath(catgirlConfig._reserved?.avatar?.mmd?.model_path)
                || _isValidPath(catgirlConfig.mmd);
            const pngtuberConfig = catgirlConfig._reserved?.avatar?.pngtuber || catgirlConfig.pngtuber || null;
            const hasValidPNGTuber = !!(pngtuberConfig && _isValidPath(pngtuberConfig.idle_image));
            // 优先使用 live3d_sub_type（后端权威来源，含 _reserved 迁移路径）
            const storedLive3dSubType = String(
                catgirlConfig._reserved?.avatar?.live3d_sub_type
                || catgirlConfig.live3d_sub_type
                || ''
            ).trim().toLowerCase();

            // 确定模型类型：优先使用 model_type，如果没有则根据是否有有效的 Live3D 路径判断
            let modelType = catgirlConfig.model_type || ((hasValidVRMPath || hasValidMMDPath) ? 'live3d' : 'live2d');
            // 兼容旧配置：'vrm' 统一为 'live3d'
            if (modelType === 'vrm') modelType = 'live3d';
            rememberDormantLive2DModelFromCharacterConfig(catgirlConfig, lanlanName);

            if (modelType === 'pngtuber' && hasValidPNGTuber) {
                const switchChainValid = await switchModelDisplay('pngtuber', '', {
                    preferredPNGTuberConfig: pngtuberConfig,
                    // 手动选择世代号复查随 options 进入切换链内部：链内列表加载器的
                    // DOM 前复查与发起预览前的复查都会认它，否则链内 selectAndPreview
                    // 会先为角色模型发起预览，本函数返回后的复查为时已晚
                    isStale: () => selectionGenerationAtStart !== userModelSelectionGeneration,
                });
                // 三种失效都要拦：①await 期间用户切到了其他类型；②用户切走又切回并
                // 选定了新模型——此时类型复查仍会通过（又是 pngtuber），但本切换链的
                // 世代号已过期；③switchModelDisplay 期间（列表请求中）用户手动选了
                // 其他模型——同模式选择不改链世代号，须复查手动选择世代号。任一命中
                // 都放弃继续预览角色模型，否则会拿到更新的预览世代号反向覆盖用户选择。
                if (!switchChainValid || currentModelType !== 'pngtuber'
                    || selectionGenerationAtStart !== userModelSelectionGeneration) return;
                const matchedOption = findPNGTuberOptionByConfig(pngtuberConfig);
                let previewed = false;
                if (matchedOption) {
                    modelSelect.value = matchedOption.value;
                    previewed = await loadSelectedPNGTuberOption(matchedOption, { markDirty: false });
                } else {
                    previewed = await previewPNGTuberConfig(pngtuberConfig, {
                        name: lanlanName,
                        folder: pngtuberConfig.folder || pngtuberConfig.model_folder || '',
                        path: pngtuberConfig.idle_image,
                        url: pngtuberConfig.idle_image,
                    }, { markDirty: false });
                }
                // 预览失败或加载期间用户又切走时不再误报成功
                //（加载失败已有 previewPNGTuberConfig catch 分支的报错提示）。
                if (previewed && currentModelType === 'pngtuber') {
                    showStatus(`已加载角色 ${lanlanName} 的 PNGTuber 模型`, 2000);
                }
                return;
            }

            // 如果模型类型是 Live3D 但没有任何有效模型路径（VRM/MMD），自动修复配置

            // 确定 Live3D 子类型（VRM 或 MMD）
            let live3dSubType = '';
            if (modelType === 'live3d') {
                if (storedLive3dSubType === 'vrm' || storedLive3dSubType === 'mmd') {
                    live3dSubType = storedLive3dSubType;
                } else if (hasValidMMDPath && !hasValidVRMPath) {
                    live3dSubType = 'mmd';
                } else if (hasValidVRMPath) {
                    live3dSubType = 'vrm';
                }
            }

            if (modelType === 'live3d' && !hasValidVRMPath && !hasValidMMDPath) {
                console.warn(`[模型管理] 角色 ${lanlanName} 的模型类型设置为 Live3D，但模型路径无效或未设置，自动修复为 Live2D:`, catgirlConfig.vrm);
                showStatus(t('live2d.autoFixModelType', `角色 ${lanlanName} 的模型类型配置不一致，已自动修复为 Live2D`, { name: lanlanName }), 3000);

                // 自动修复：将 model_type 改为 'live2d'（使用 RequestHelper）
                try {
                    const fixResult = await RequestHelper.fetchJson(
                        `/api/characters/catgirl/${encodeURIComponent(lanlanName)}`,
                        {
                            method: 'PUT',
                            headers: {
                                'Content-Type': 'application/json',
                            },
                            body: JSON.stringify({
                                model_type: 'live2d'
                            })
                        }
                    );
                    if (fixResult.success) {
                        // 更新本地配置对象
                        catgirlConfig.model_type = 'live2d';
                        // 修复后，将 modelType 设置为 'live2d'，继续执行后续逻辑
                        modelType = 'live2d';
                    } else {
                        console.error(`[模型管理] 自动修复配置失败:`, fixResult.error);
                        // 即使修复失败，也设置为 'live2d' 以避免后续错误
                        modelType = 'live2d';
                    }
                } catch (fixError) {
                    console.error(`[模型管理] 自动修复配置时发生错误:`, fixError);
                    // 即使修复失败，也设置为 'live2d' 以避免后续错误
                    modelType = 'live2d';
                }
            }

            // 先切换模型类型，清理旧模型资源（传递 live3d 子类型）
            await switchModelDisplay(modelType, live3dSubType);

            // 只有当模型类型是 Live3D 且存在有效的 VRM/MMD 路径时才加载
            if (modelType === 'live3d' && (hasValidVRMPath || hasValidMMDPath)) {
                // Live3D 模型
                // 注意：switchModelDisplay 已经等待 loadLive3DModels() 完成，此时合并列表已就绪

                if (live3dSubType === 'mmd' && hasValidMMDPath && vrmModelSelect) {
                    // MMD 模型：在合并列表中查找 [MMD] 选项
                    const rawMmdConfig = _isValidPath(catgirlConfig._reserved?.avatar?.mmd?.model_path)
                        ? catgirlConfig._reserved.avatar.mmd.model_path
                        : (typeof catgirlConfig.mmd === 'string' ? catgirlConfig.mmd : catgirlConfig.mmd?.model_path);
                    const mmdPath = typeof rawMmdConfig === 'string' ? rawMmdConfig.trim() : '';
                    const matchedOption = ModelPathHelper.findMmdOption(vrmModelSelect.options, mmdPath);
                    if (matchedOption) {
                        vrmModelSelect.value = matchedOption.value;
                        await suppressModelManagerChange(() => dispatchModelManagerChange(vrmModelSelect));
                    } else {
                        console.warn('[模型管理] 未找到匹配的 MMD 选项:', mmdPath);
                        selectDefaultLive3DModel({ suppressChange: true });
                    }
                } else if (live3dSubType === 'vrm' && hasValidVRMPath && vrmModelSelect) {
                    // VRM 模型：安全获取路径并在合并列表中查找 [VRM] 选项
                    let vrmModelPath = null;
                    const rawVrmConfig = _isValidPath(catgirlConfig._reserved?.avatar?.vrm?.model_path)
                        ? catgirlConfig._reserved.avatar.vrm.model_path
                        : catgirlConfig.vrm;
                    if (rawVrmConfig !== undefined && rawVrmConfig !== null) {
                        const rawValue = rawVrmConfig;
                        if (typeof rawValue === 'string') {
                            const trimmed = rawValue.trim();
                            if (trimmed !== '' &&
                                trimmed.toLowerCase() !== 'undefined' &&
                                trimmed.toLowerCase() !== 'null' &&
                                !trimmed.toLowerCase().includes('undefined') &&
                                !trimmed.toLowerCase().includes('null')) {
                                vrmModelPath = trimmed;
                            }
                        } else {
                            const strValue = String(rawValue);
                            const lowerStr = strValue.toLowerCase();
                            if (lowerStr !== 'undefined' && lowerStr !== 'null' && !lowerStr.includes('undefined')) {
                                vrmModelPath = strValue;
                            }
                        }
                    }

                    // 如果路径无效，尝试在下拉列表中根据文件名寻找匹配项并自动修复
                    if (!vrmModelPath ||
                        vrmModelPath === 'undefined' ||
                        vrmModelPath === 'null' ||
                        vrmModelPath.toLowerCase().includes('undefined') ||
                        vrmModelPath.toLowerCase().includes('null')) {
                        console.warn(`[模型管理] 角色 ${lanlanName} 的 VRM 模型路径无效，尝试自动修复:`, catgirlConfig.vrm);

                        if (vrmModelSelect && vrmModelSelect.options.length > 0) {
                            let possibleFilename = null;
                            if (catgirlConfig.vrm && typeof catgirlConfig.vrm === 'string') {
                                const parts = catgirlConfig.vrm.split(/[/\\]/);
                                const lastPart = parts[parts.length - 1];
                                if (lastPart && lastPart !== 'undefined' && lastPart !== 'null' && lastPart.endsWith('.vrm')) {
                                    possibleFilename = lastPart;
                                }
                            }

                            let matchedOption = null;
                            if (possibleFilename) {
                                matchedOption = Array.from(vrmModelSelect.options).find(opt => {
                                    const optFilename = opt.getAttribute('data-filename');
                                    const optPath = opt.getAttribute('data-path');
                                    return (optFilename && optFilename === possibleFilename) ||
                                        (optPath && optPath.includes(possibleFilename));
                                });
                            }

                            if (matchedOption) {
                                const fixedPath = matchedOption.getAttribute('data-path');
                                if (fixedPath && fixedPath !== 'undefined' && fixedPath !== 'null') {
                                    vrmModelPath = fixedPath;

                                    try {
                                        const fixResult = await RequestHelper.fetchJson(
                                            `/api/characters/catgirl/l2d/${encodeURIComponent(lanlanName)}`,
                                            {
                                                method: 'PUT',
                                                headers: { 'Content-Type': 'application/json' },
                                                body: JSON.stringify({
                                                    model_type: 'live3d',
                                                    vrm: vrmModelPath
                                                })
                                            }
                                        );
                                        if (fixResult.success) {
                                        }
                                    } catch (fixError) {
                                        console.warn('[模型管理] 自动修复配置时出错:', fixError);
                                    }
                                }
                            }
                        }

                        if (!vrmModelPath ||
                            vrmModelPath === 'undefined' ||
                            vrmModelPath === 'null' ||
                            vrmModelPath.toLowerCase().includes('undefined') ||
                            vrmModelPath.toLowerCase().includes('null')) {
                            console.warn(`[模型管理] 角色 ${lanlanName} 的 VRM 模型路径无效且无法自动修复:`, catgirlConfig.vrm);
                            showStatus(t('live2d.vrmModelPathInvalid', `角色 ${lanlanName} 的 VRM 模型路径无效，请手动选择模型`, { name: lanlanName }));
                            return;
                        }
                    }

                    // 在合并列表中查找匹配的 VRM 选项
                    const matchedOption = ModelPathHelper.findVrmOption(vrmModelSelect.options, vrmModelPath);

                    if (matchedOption) {
                        vrmModelSelect.value = matchedOption.value;
                        await suppressModelManagerChange(() => dispatchModelManagerChange(vrmModelSelect));
                    } else {
                        console.warn('[模型管理] 未找到匹配的 VRM 选项:', vrmModelPath, '，尝试加载默认模型');
                        selectDefaultLive3DModel({ suppressChange: true });
                    }
                }
            } else if (modelType !== 'live2d') {
                // Live3D 但无有效路径 → 尝试加载内置默认模型
                console.warn(`[模型管理] 模型类型 ${modelType} 无有效路径，尝试加载默认模型`);
                selectDefaultLive3DModel({ suppressChange: true });
            } else {
                // Live2D 模型
                if (currentModelType !== 'live2d'
                    || selectionGenerationAtStart !== userModelSelectionGeneration) return;
                // Let the backend resolve this character's saved workshop item and nested
                // model path. An explicit item_id would override the character binding.
                const params = new URLSearchParams({catgirl_name: lanlanName});
                const currentModelData = await RequestHelper.fetchJson('/api/characters/current_live2d_model?' + params);
                if (currentModelType !== 'live2d'
                    || selectionGenerationAtStart !== userModelSelectionGeneration) return;

                if (!currentModelData.success) {
                    showStatus(currentModelData.error || t('live2d.loadCurrentModelFailed', '加载当前角色模型失败'));
                    return;
                }

                const { catgirl_name, model_name, model_info } = currentModelData;

                if (model_name && model_info) {
                    // 如果角色有设置的模型，自动加载
                    showStatus(t('live2d.loadingCharacterModel', `正在加载角色 ${catgirl_name} 的模型: ${model_name}...`, { name: catgirl_name, model: model_name }));

                    // 设置模型选择器
                    currentModelInfo = model_info;
                    window._modelManagerLoadedFallbackModel = model_info.is_fallback === true;
                    const loadedSelection = getLive2DModelSelection(model_info);
                    const selectedOption = ensureLive2DOptionForModel(model_info);
                    if (selectedOption) {
                        selectLive2DOption(selectedOption);
                    } else {
                        modelSelect.value = model_name;
                    }
                    if (model_info.path) loadedSelection.path = live2DStoredPath(model_info.path);
                    rememberLive2DSelection(loadedSelection, catgirl_name, {
                        keepEmptyItemId: !loadedSelection.item_id,
                    });

                    // 更新按钮文字
                    if (typeof updateLive2DModelSelectButtonText === 'function') {
                        updateLive2DModelSelectButtonText();
                    }

                    // 加载模型
                    await loadModel(model_name, model_info, model_info.item_id);
                    if (currentModelType !== 'live2d'
                        || selectionGenerationAtStart !== userModelSelectionGeneration) return;

                    showStatus(t('live2d.modelLoaded', `已加载角色 ${catgirl_name} 的模型: ${model_name}`, { name: catgirl_name, model: model_name }));
                } else {
                    // 如果角色没有设置模型，显示提示信息
                    showStatus(t('live2d.modelNotSet', `角色 ${catgirl_name} 未设置模型，请手动选择`, { name: catgirl_name }));
                }
            }
            InitializationTouchSet(catgirlConfig);
        } catch (error) {
            console.error('加载当前角色模型失败:', error);
            showStatus(t('live2d.loadCurrentModelFailed', '加载当前角色模型失败'));
        }
    }

    // 所有事件监听器已注册，现在可以安全地加载当前角色模型
    // 这样 VRM 的 change 事件处理程序才能正确执行
    try {
        await loadCurrentCharacterModel();
    } catch (loadError) {
        console.error('[模型管理] 加载当前角色模型失败:', loadError);
        showStatus(t('live2d.loadCurrentModelFailed', '加载当前角色模型失败'));
    }

    // 如果已自动加载了一个模型，确保在下拉框中选中它
    // 这是双重保险：防止 loadCurrentCharacterModel() 内部设置失败
    if (currentModelType === 'live2d' && currentModelInfo && currentModelInfo.name) {
        const selectedOption = findLive2DOptionForSelection(
            live2DSelectionForMatch(getLive2DModelSelection(currentModelInfo), currentModelInfo.path)
        );
        if (selectedOption) selectLive2DOption(selectedOption);
    }

    // The workshop owns only a short-lived edit witness. Ordinary save,
    // character selection and model loading keep their existing semantics.
    if (window.NekoModelWorkshop) {
        window.NekoModelWorkshop.mount(document.getElementById('model-workshop-panel'), {
            translate: (key, params) => t('modelWorkshop.' + key, key, params),
            capture: async () => ({ character: await getLanlanName(),
                settings: captureSettingsSnapshot(), selection: userModelSelectionGeneration }),
            current: async (context, name) => {
                const character = await getLanlanName();
                return context && character === name && context.character === name
                    && !savingInProgress && !window.hasUnsavedChanges
                    && !window._modelManagerParameterEditedSinceSave && !isModelManagerSettingsWaiting()
                    && context.selection === userModelSelectionGeneration
                    && snapshotsEqual(context.settings, captureSettingsSnapshot());
            },
            applied: (data, clean) => {
                // Use the established role-filtered notification, then the page's
                // original startup loader. No form fields or second save are sent.
                sendMessageToMainPage('reload_model', { lanlan_name: data.character_name });
                if (clean) {
                    // The workshop saved a new type without using the local type
                    // selector. Align only its clean reload with that committed type;
                    // restoring the old mode can preload another model and race the
                    // authoritative character loader (notably VRM -> Live2D).
                    const format = data.result?.model_format;
                    try {
                        if (format === 'live2d') localStorage.setItem('modelType', 'live2d');
                        else if (format === 'vrm' || format === 'mmd') {
                            localStorage.setItem('modelType', 'live3d');
                            localStorage.setItem('live3dSubType', format);
                        }
                    } catch (_) { console.warn('[ModelWorkshop] Could not remember the saved model type'); }
                    window.location.reload();
                }
            }
        });
    }

    await restorePendingParameterEditorSaveState(savePositionBtn, {
        currentModelInfo,
        showNotice: true,
        showStatus,
        showToast: showModelManagerToast
    });

    // 等待异步设置（打光、待机动作等）加载完成后记录快照
    setTimeout(async () => {
        window._savedModelSnapshot = captureSettingsSnapshot();
        await restorePendingParameterEditorSaveState(savePositionBtn, {
            currentModelInfo,
            showNotice: true,
            showStatus,
            showToast: showModelManagerToast
        });
    }, 500);
  } catch (_fatalError) {
    console.error('[模型管理] DOMContentLoaded 致命错误:', _fatalError);
    window._nekoModelManagerStatusSeq = (window._nekoModelManagerStatusSeq || 0) + 1;
    const _statusEl = document.getElementById('status');
    if (_statusEl) _statusEl.dataset.tone = 'error';
    const _s = document.getElementById('status-text');
    if (_s) {
      _s.textContent = `初始化失败: ${_fatalError.message}`;
      _s.title = _s.textContent;
    }
  }
});

// 监听页面卸载事件，确保返回时主界面可见
