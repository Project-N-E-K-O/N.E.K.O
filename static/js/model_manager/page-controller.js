
document.addEventListener('DOMContentLoaded', async () => {
    console.log('[模型管理] DOMContentLoaded 开始初始化');

    let _modelManagerCsrfToken = '';
    async function getModelManagerMutationHeaders(forceRefresh, signal) {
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
        } catch (_) { /* fall back to our own request */ }
        if (forceRefresh) _modelManagerCsrfToken = '';
        if (_modelManagerCsrfToken) {
            return { 'X-CSRF-Token': _modelManagerCsrfToken };
        }
        try {
            const resp = await fetch('/api/config/mutation_token', { cache: 'no-store', signal });
            const cfg = resp && resp.ok ? await resp.json() : null;
            const token = cfg && cfg.autostart_csrf_token;
            if (typeof token === 'string' && token) {
                _modelManagerCsrfToken = token;
                return { 'X-CSRF-Token': token };
            }
        } catch (error) {
            if (signal && signal.aborted) throw error;
            /* guarded POST will surface rejection */
        }
        return {};
    }

    async function modelManagerMutationFetch(url, options) {
        async function send(forceRefresh) {
            const csrfHeaders = await getModelManagerMutationHeaders(forceRefresh, options && options.signal);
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

    const {
        ensureStatusDom, showStatus, showModelManagerToast,
        markMMDCanvasLoadingSession, restoreMMDCanvasForLoadingSession, showStatusForMMDLoadingSession,
    } = window.createModelManagerStatusNotifications({
        window, document, t,
        getCurrentModelInfo: () => currentModelInfo,
    });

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
    // 上传状态行里的成功、失败、警告：图标（登记表 check-circle / x-circle / warning）和字分两段，
    // 不再往文字里拼 ✓ ✗ ⚠（兜底文案里带的这几个符号在这里去掉）
    // 「正在上传」会一直留到传完，要传 i18nKey：键留在文字上，中途切语言才会重译，换下一条或清空时随这段字一起没了
    const setUploadStatusMessage = (text, icon, i18nKey) => {
        if (!uploadStatus) return;
        const message = String(text == null ? '' : text).replace(/^\s*[✓✗⚠]\uFE0F?\s*/, '');
        uploadStatus.replaceChildren();
        if (icon && window.NekoIcons) {
            uploadStatus.append(window.NekoIcons.create(icon, { className: 'nk-icon--sm mm-upload-status__icon' }));
        }
        const textSpan = document.createElement('span');
        textSpan.textContent = message;
        if (i18nKey) textSpan.setAttribute('data-i18n', i18nKey);
        uploadStatus.append(textSpan);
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
    async function restoreLive2DIdleAnimation(verifiedConfig, isCurrentSelection = () => true) {
        try {
            const initialModel = window.live2dManager?.getCurrentModel() || live2dModel;
            if (!initialModel) return false;
            const token = window._currentLive2DMotionToken;
            const stillCurrent = () => isCurrentSelection() && token === window._currentLive2DMotionToken
                && window.live2dManager?.getCurrentModel() === initialModel;

            // Card loads already have the destination snapshot. Manual model picks
            // need a fresh read and must yield to a newer preview or user action.
            let charData = verifiedConfig;
            if (!charData) {
                const characterName = await getCharacterName();
                if (!characterName || !stillCurrent()) return false;
                const readCard = () => RequestHelper.fetchJson('/api/characters', { cache: 'no-store' });
                let data;
                try {
                    data = await readCard();
                } catch {
                    if (!stillCurrent()) return false;
                    data = await readCard();
                }
                charData = data?.['猫娘']?.[characterName];
            }
            if (!charData || !stillCurrent()) return false;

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
            if (!motionSelect) return false;

            const motionFiles = currentModelFiles?.motion_files;
            if (!Array.isArray(motionFiles)) return false;
            delete motionSelect.dataset.preserveIdle;
            delete motionSelect.dataset.idleOwnerUid;
            console.log('[Live2D Restore] motionFiles:', motionFiles);
            if (!live2dIdleAnimation) {
                if (hasExplicitIdleAnimation) {
                    console.log('[Live2D Restore] 待机动作已明确清空');
                    return true;
                }
                if (motionFiles.length === 1) {
                    live2dIdleAnimation = motionFiles[0];
                    console.log('[Live2D Restore] 没有保存的待机动作，使用唯一 motion 作为默认待机动作:', live2dIdleAnimation);
                } else {
                    console.log('[Live2D Restore] 没有保存的待机动作');
                    return true;
                }
            }

            console.log('[Live2D Restore] 检查动作是否在列表中:', motionFiles.includes(live2dIdleAnimation));
            if (!motionFiles.includes(live2dIdleAnimation)) {
                // A different model may never have this action. Its fallback is
                // preview-only until the user explicitly changes the idle choice.
                if (typeof live2dIdleAnimation !== 'string') return false;
                motionSelect.dataset.preserveIdle = '1';
                // Keep the identity guard even after the user explicitly clears/replaces the fallback.
                motionSelect.dataset.idleOwnerUid = charData._reserved?.character_uid || charData.character_uid || '';
                motionSelect.value = '_no_motion_';
                if (typeof updateMotionSelectButtonText === 'function') updateMotionSelectButtonText();
                if (typeof updateMotionDropdown === 'function') updateMotionDropdown();
                return true;
            }

            motionSelect.value = live2dIdleAnimation;
            if (motionSelect.value !== live2dIdleAnimation) return false;
            if (typeof updateMotionSelectButtonText === 'function') {
                updateMotionSelectButtonText();
            }
            if (typeof updateMotionDropdown === 'function') {
                updateMotionDropdown();
            }

            // A model's sole default is optional when there is no stored action.
            // A saved action must actually start before the link guard can be released.
            const playbackCurrent = () => stillCurrent() && motionSelect.value === live2dIdleAnimation;
            const motionIndex = motionFiles.indexOf(live2dIdleAnimation);
            const motionManager = initialModel.internalModel?.motionManager;
            const groupName = 'PreviewAll';
            if (!playbackCurrent()) return false;
            if (!motionManager) return !hasExplicitIdleAnimation;

            motionManager.motionGroups ??= {};
            motionManager.motionGroups[groupName] ??= [];
            try {
                await motionManager.loadMotion(groupName, motionIndex);
                if (!playbackCurrent()) return false;
                const motionInstance = motionManager.motionGroups?.[groupName]?.[motionIndex];
                if (!motionInstance) return !hasExplicitIdleAnimation;
                if (typeof motionInstance.setIsLoop === 'function') {
                    motionInstance.setIsLoop(true);
                } else if (motionInstance._loop !== undefined) {
                    motionInstance._loop = true;
                }
                motionManager.stopAllMotions();
                const started = await initialModel.motion(groupName, motionIndex, 3);
                if (!playbackCurrent()) return false;
                if (started !== true) return !hasExplicitIdleAnimation;
            } catch (error) {
                console.warn('[Live2D] 加载待机动作失败:', error);
                return !hasExplicitIdleAnimation && playbackCurrent();
            }
            isMotionPlaying = true;
            updateMotionPlayButtonIcon();
            console.log('[Live2D] 已恢复待机动作并循环播放:', live2dIdleAnimation);
            return true;
        } catch (error) {
            console.error('[Live2D] 恢复待机动作失败:', error);
            return false;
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
    let vrmMotionEdit = null;
    let isVrmExpressionPlaying = false; // 跟踪VRM表情播放状态
    let pendingMmdPreview = null;
    let isMmdAnimationPlaying = false; // 跟踪MMD手动预览动画播放状态
    let isMmdIdlePlaying = false; // 跟踪MMD待机动画播放状态（与手动预览分离）
    let isMmdAnimationUploading = false; // 防止VMD动画重复上传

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

    const vrmExpressionControls = window.createModelManagerVrmExpressionControls({
        vrmExpressionSelect,
        vrmExpressionSelectBtn,
        vrmExpressionDropdown,
        triggerVrmExpressionBtn,
        getVrmManager: () => vrmManager,
        getVrmExpressionManager: () => vrmExpressionManager,
        getIsVrmExpressionPlaying: () => isVrmExpressionPlaying,
        setIsVrmExpressionPlaying: (value) => { isVrmExpressionPlaying = Boolean(value); },
        setButtonAccessibilityLabel: (...args) => setButtonAccessibilityLabel(...args),
        showStatus: (...args) => showStatus(...args),
        t: (...args) => t(...args),
    });
    const {
        loadVRMExpressions,
        
        updateVRMExpressionSelectButtonText,
        updateVRMExpressionPlayButtonIcon,
    } = vrmExpressionControls;

    // ======================== 删除对话框焦点与叠层管理 ========================
    const deleteModalFocus = window.createModelManagerDeleteModalFocus({ document });
    const {
        openDeleteModalFocus,
        closeDeleteModalFocus,
        syncDeleteModalFocusAfterConfirm,
    } = deleteModalFocus;

    // ======================== MMD 模型删除 / 动画删除 ========================
    const mmdDeleteModals = window.createModelManagerMmdDeleteModals({
        document,
        window,
        requestHelper: RequestHelper,
        showConfirm: (...args) => showConfirm(...args),
        showStatus: (...args) => showStatus(...args),
        t: (...args) => t(...args),
        focusController: deleteModalFocus,
        getMmdModelSelect: () => mmdModelSelect,
        getPlayMmdAnimationBtn: () => playMmdAnimationBtn,
        getDeleteMmdAnimationBtn: () => deleteMmdAnimationBtn,
        loadMMDModels: () => loadMMDModels(),
        loadMMDAnimations: ({onSelectionRemoved}) => loadMMDAnimations({refreshIdle:true, onSelectionRemoved}),
        updateMMDAnimationPlayButtonIcon: () => updateMMDAnimationPlayButtonIcon(),
        resetMmdPlaybackState: () => {
            isMmdAnimationPlaying = false;
            isMmdIdlePlaying = false;
        },
    });
    const {
        deleteMMDModelModal,
        deleteMMDAnimationModal,
        hideDeleteMMDModelModal,
        hideDeleteMMDAnimationModal,
    } = mmdDeleteModals;
    mmdDeleteModals.bindEvents();

    // VRM 打光/描边控制与 MMD 光照渲染设置控制器
    const lightingMmdControls = window.createModelManagerLightingMmdControls({
        document,
        window,
        localStorage,
        requestHelper: RequestHelper,
        mmdAmbientIntensitySlider,
        mmdAmbientColorPicker,
        mmdDirectionalIntensitySlider,
        mmdDirectionalColorPicker,
        mmdTonemappingSelect,
        mmdExposureSlider,
        mmdOutlineToggle,
        getVrmManager: () => vrmManager,
        getCurrentModelType: () => currentModelType,
        getCurrentLive3dSubType: () => currentLive3dSubType,
        getCharacterName: () => getCharacterName(),
        updateMmdOutlineStatusText: () => updateMmdOutlineStatusText(),
        getMmdSettingsLoadPromise: () => _mmdSettingsLoadPromise,
        setMmdSettingsLoadPromise: (promise) => { _mmdSettingsLoadPromise = promise; },
    });
    const {
        setupMmdControlBindings,
        collectMmdSettings,
        getMmdSettingsUid,
        retryMmdSettingsForSave,
        fetchMmdSettings,
        loadMmdSettingsFromServer,
        applyLightingValues,
    } = lightingMmdControls;
    lightingMmdControls.bindVrmLightingControls();

    // 延迟初始化管理器（确保 DOM 已加载）
    function initDropdownManagers() {
        if (!modelTypeManager) {
            modelTypeManager = new DropdownManager({
                buttonId: 'model-type-select-btn',
                selectId: 'model-type-select',
                dropdownId: 'model-type-dropdown',
                textSpanId: 'model-type-text',
                iconClass: 'model-type-icon',
                iconName: 'box',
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
                iconName: 'box',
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
                iconName: 'motion',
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
                iconName: 'smile',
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
                iconName: 'pin',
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
                iconName: 'box',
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
                iconName: 'motion',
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
                iconName: 'smile',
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
                iconName: 'motion',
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
                iconName: 'panel',
                defaultText: window.i18next?.t('live2d.pngtuberStatePreview') || '状态预览',
                defaultTextKey: 'live2d.pngtuberStatePreview',
                iconAlt: window.i18next?.t('live2d.pngtuberStatePreview') || '状态预览',
                iconAltKey: 'live2d.pngtuberStatePreview',
                alwaysShowDefault: true,
                shouldSkipOption: (option) => !option.value,
                getText: (option) => option.textContent, // 「状态 N」的译文带编号，不能用默认那种只按键重译的取法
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
        // 始终显示播放图标，绝不使用暂停图标
        if (icon && window.NekoIcons && icon.getAttribute('data-nk-icon') !== 'media-play') {
            window.NekoIcons.set(icon, 'media-play');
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
        let backIcon = backToMainBtn.querySelector('.back-icon');

        // 如果结构被破坏了，重新创建
        if (!textSpan || !backIcon) {
            backToMainBtn.innerHTML = '<svg class="nk-icon nk-icon--sm back-icon" data-nk-icon="chev-left" aria-hidden="true"></svg><span class="round-stroke-text" id="back-text" data-text="返回主页">返回主页</span>';
            textSpan = document.getElementById('back-text');
            backIcon = backToMainBtn.querySelector('.back-icon');
        }

        const isPopupWindow = isModelManagerPopupWindow();
        // 弹出窗口里这颗钮是「关闭」，图标跟着换成叉
        if (backIcon && window.NekoIcons) {
            const iconName = isPopupWindow ? 'x' : 'chev-left';
            if (backIcon.getAttribute('data-nk-icon') !== iconName || !backIcon.childElementCount) {
                window.NekoIcons.set(backIcon, iconName);
            }
        }
        if (textSpan) {
            let text;
            if (isPopupWindow) {
                text = t('common.close', '关闭');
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
        let importIcon = uploadBtn.querySelector('.import-icon');

        // 如果结构被破坏了，重新创建
        if (!textSpan || !importIcon) {
            uploadBtn.innerHTML = '<svg class="nk-icon nk-icon--sm import-icon" data-nk-icon="import" aria-hidden="true"></svg><span class="round-stroke-text" id="upload-text" data-text="导入模型">导入模型</span>';
            textSpan = document.getElementById('upload-text');
            if (window.NekoIcons) window.NekoIcons.hydrate(uploadBtn);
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
        return modelManagerText(key, fallback, params);
    }

    let currentModelInfo = null;
    let availableModels = [];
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

    const idleAnimationPicker = window.createModelManagerIdleAnimationPicker({
        window, document, t, normalizeBundledVrmAnimationUrl,
    });
    const {
        getSelectedIdleAnimations, setSelectedIdleAnimations, updateIdleMultiselectHeader, toggleIdleMultiselect,
    } = idleAnimationPicker;
    const materialFade = window.createModelManagerIdleMaterialFade({
        window, getVrmManager: () => vrmManager,
    });
    const { startIdleRotation, stopIdleRotation } = window.createModelManagerIdleRotation({
        window, materialFade,
        // Rotation re-reads the picker on every loop and fallback timeout.
        getSelectedIdleAnimations(containerId) {
            const checked = getSelectedIdleAnimations(containerId);
            return containerId === 'vrm-idle-animation-multiselect'
                ? checked.filter(isSupportedVrmIdlePath) : checked;
        },
        getVrmManager: () => vrmManager,
        getCurrentModelType: () => currentModelType,
        getCurrentLive3dSubType: () => currentLive3dSubType,
        isVrmAnimationPlaying: () => isVrmAnimationPlaying,
        isMmdAnimationPlaying: () => isMmdAnimationPlaying,
        getMmdIdlePlaying: () => isMmdIdlePlaying,
        setMmdIdlePlaying: (playing) => { isMmdIdlePlaying = playing; },
    });

    const {
        normalizeLive2DSelectionPath, live2DStoredPath, getLive2DModelSelection, getLive2DOptionSelection,
        readRememberedLive2DSelection, rememberLive2DSelection, rememberSelectedLive2DModel,
        rememberDormantLive2DModelFromCharacterConfig, live2DSelectionForMatch, findLive2DModelBySelection,
        findLive2DOptionForSelection, selectLive2DOption, createLive2DModelOption, ensureLive2DOptionForModel,
        reloadSelectedLive2DModelAfterModeSwitch,
    } = window.createModelManagerLive2DSelection({
        window, document, modelSelect,
        getAvailableModels: () => availableModels,
        getCurrentModelType: () => currentModelType,
        updateLive2DModelDropdown, updateLive2DModelSelectButtonText, dispatchModelManagerChange,
    });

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
            throw new Error(t('modelManager.live2dManagerMissing', 'Live2D 管理器没有加载成功，请刷新页面重试'));
        }
        await window.live2dManager.ensurePIXIReady('live2d-canvas', 'live2d-container');
        showStatus(t('live2d.pixiInitialized', 'PIXI 初始化完成'));
    } catch (pixiError) {
        console.error('[模型管理] PIXI 初始化失败:', pixiError);
        const errMsg = (pixiError && typeof pixiError.message === 'string') ? pixiError.message : String(pixiError ?? 'Unknown error');
        showStatus(t('live2d.pixiInitFailed', `PIXI 初始化失败: ${errMsg}`, { error: errMsg }), 0, 'error');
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
        if (typeof code === 'string' && code.startsWith('model_file_')) return describeModelFileError(result);
        return result?.error || t('modelWorkshop.importFailed', 'Model import failed');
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
                modelSelect.innerHTML = `<option value="" data-i18n="live2d.noModelsFound">${t('live2d.noModelsFound', '未找到可用模型')}</option>`;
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

    // ⚠️ 位置约束：以下世代号和角色归属声明必须位于初始化处第一个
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
    let vrmLightingOwner = null;
    let vrmIdleEditRevision = 0;
    let mmdIdleOwner = null;
    let mmdMotionSelection = null;
    let characterRevision = 0;
    let manualMmdOwner = null;
    let nameLookupSequence = 0;
    let appliedNameLookup = 0;
    let live2dModelLoadGeneration = 0;
    const live2dPreviewStillCurrent = loadGeneration =>
        loadGeneration === live2dModelLoadGeneration && currentModelType === 'live2d';
    let expressionPreviewSequence = 0;
    const pendingPersistentEdits = new Map();

    // A persistent edit plays its mapped expressions through the same SDK as
    // manual preview. Its POST can finish before that playback has settled.
    // Track edits independently so saves retain their existing ordering.
    function beginPersistentEdit(loadGeneration, model = live2dModel) {
        let finish;
        const done = new Promise(resolve => { finish = resolve; });
        pendingPersistentEdits.set(done, { model, loadGeneration });
        return () => {
            pendingPersistentEdits.delete(done);
            finish();
        };
    }

    function cancelExpressionPreview() {
        if (window._expressionPreviewRestoreTimer != null) {
            clearTimeout(window._expressionPreviewRestoreTimer);
            window._expressionPreviewRestoreTimer = null;
        }
        window._currentExpressionPreviewToken = null;
    }

    function beginExpressionPreview(model) {
        cancelExpressionPreview();
        const loadGeneration = live2dModelLoadGeneration;
        const manager = window.live2dManager;
        const token = ++expressionPreviewSequence;
        window._currentExpressionPreviewToken = token;
        const ownsPreview = () => window._currentExpressionPreviewToken === token
            && live2dPreviewStillCurrent(loadGeneration)
            && manager === window.live2dManager
            && model === (manager ? manager.getCurrentModel() : live2dModel);
        const earlierEdits = [];
        for (const [done, edit] of pendingPersistentEdits) {
            if (edit.model === model && edit.loadGeneration === loadGeneration) earlierEdits.push(done);
        }
        // A switched model no longer owns this request, but its stale token
        // can still be ours to release. Never release a successor's token.
        const releasePreview = () => {
            if (window._currentExpressionPreviewToken === token) cancelExpressionPreview();
        };
        // Both an explicit clear and the reset fallback replay the resident
        // expressions through the SDK. A later preview must wait for that too.
        const clear = async () => {
            const finish = beginPersistentEdit(loadGeneration, model);
            try {
                await manager?.clearExpression?.();
            } finally {
                finish();
            }
        };
        return { ownsPreview, earlierEdits, releasePreview, clear };
    }

    async function clearExpressionPreview(announce = false) {
        const manager = window.live2dManager;
        const model = manager?.getCurrentModel();
        if (currentModelType !== 'live2d' || !model || typeof manager.clearExpression !== 'function') return;
        const { ownsPreview, earlierEdits, releasePreview, clear } = beginExpressionPreview(model);
        try {
            if (earlierEdits.length) await Promise.all(earlierEdits);
            if (!ownsPreview() || expressionSelect.value !== '_no_expression_') return;
            await clear();
            if (announce && ownsPreview() && expressionSelect.value === '_no_expression_') {
                showStatus(t('live2d.expressionCleared', '表情已清除'), 1000);
            }
        } catch (error) {
            console.warn('[Live2D] 清除表情失败:', error);
        } finally {
            releasePreview();
        }
    }

    async function applyPersistentEdit(loadGeneration, previousPreview) {
        const manager = window.live2dManager;
        if (!manager) return;
        try {
            await manager.syncEmotionMappingWithServer({ replacePersistentOnly: true });
            if (!live2dPreviewStillCurrent(loadGeneration) || manager !== window.live2dManager
                || manager.getCurrentModel() !== live2dModel) return;
            // A newer request is waiting for this edit. Only the old preview
            // should lose its timer when setup supersedes its SDK playback.
            if (window._currentExpressionPreviewToken === previousPreview) cancelExpressionPreview();
            await manager.setupPersistentExpressions();
        } catch (error) {
            console.warn('应用常驻表情到预览模型失败:', error);
        }
    }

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
                showStatus(t('live2d.pngtuberLoadFailed', `PNGTuber 模型加载失败: ${message}`, { error: message }), 3000);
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
        if (!options.deferSuccess) {
            showStatus(t('live2d.pngtuberLoaded', `已加载PNGTuber模型: ${committedName}`, { name: committedName }), 2000);
        }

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
        if (options.characterConfig) {
            // The runtime derives missing placement from the card itself (e.g.
            // mobile scale from desktop scale). Only inherit catalog assets.
            for (const key of ['scale', 'offset_x', 'offset_y', 'mobile_scale', 'mobile_offset_x',
                'mobile_offset_y', 'position_anchor', 'mirror']) {
                delete pngtuberConfig[key];
            }
            pngtuberConfig = { ...pngtuberConfig, ...options.characterConfig };
        }
        rememberSelectedPNGTuberModel(selectedOption, pngtuberConfig);
        const loaded = await previewPNGTuberConfig(pngtuberConfig, {
            name: modelName,
            label: selectedOption.dataset.optionalName || selectedOption.textContent || modelName,
            folder: selectedOption.getAttribute('data-folder') || modelName,
            path: selectedOption.getAttribute('data-url') || '',
            url: selectedOption.getAttribute('data-url') || '',
        }, options);
        if (loaded && !options.deferSuccess && selectedOption.selected && selectedOption.isConnected) {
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

    async function getCharacterName() {
        // 优先从 URL 获取
        const search = window.location.search;
        const urlParams = new URLSearchParams(search);
        let characterName = urlParams.get('lanlan_name') || '';

        // 如果 URL 中没有，从 API 获取（使用 RequestHelper）
        if (!characterName) {
            const revision = characterRevision;
            const selection = userModelSelectionGeneration;
            const lookup = ++nameLookupSequence;
            try {
                const data = await RequestHelper.fetchJson('/api/config/page_config');
                if (data.success && data.lanlan_name) {
                    characterName = data.lanlan_name;
                    // An unnamed window follows the active card. Never let an older
                    // lookup undo a newer response or a local character/model choice.
                    if (revision !== characterRevision || window.location.search !== search) return '';
                    if (lookup < appliedNameLookup && characterName !== window._modelManagerCharacterName) return '';
                    if (selection === userModelSelectionGeneration && lookup > appliedNameLookup) {
                        appliedNameLookup = lookup;
                        if (mmdMotionSelection?.saved && mmdMotionSelection.owner.name !== characterName) {
                            mmdMotionSelection = null;
                        }
                        if (manualMmdOwner?.name && manualMmdOwner.name !== characterName) manualMmdOwner = null;
                        if (window._modelManagerCharacterName && window._modelManagerCharacterName !== characterName) {
                            window._modelManagerParameterEditedSinceSave = false;
                            window._modelManagerParameterSaveNoticeShown = false;
                        }
                        window._modelManagerCharacterName = characterName;
                    }
                }
            } catch (error) {
                console.error('获取 lanlan_name 失败:', error);
            }
        }

        return characterName;
    }

    // 动态设置参数编辑器链接，传递 lanlan_name 参数
    (async function updateParameterEditorLink() {
        try {
            const paramEditorBtn = document.getElementById('parameter-editor-btn');
            if (paramEditorBtn) {
                const characterName = await getCharacterName();
                if (characterName) {
                    rememberModelManagerCharacterNameFallback(characterName);
                    paramEditorBtn.href = `/live2d_parameter_editor?lanlan_name=${encodeURIComponent(characterName)}`;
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

    let wardrobeInitialLayout = null;
    let linkedTarget = null;
    let linkedUid = null;
    // A confirmed binding, a completed local transfer and a restored preview
    // are separate milestones. Retry only the stages that have not succeeded.
    let linkedSaveReceipt = null;
    let characterLoading = true;
    async function saveModelToCharacter(modelName, itemId, { characterName, positionPath, isCurrentPreview, checkedUid }) {
        const savingModelType = currentModelType;
        let effectiveLive3dSubType = currentLive3dSubType || '';
        let reloadTarget, linkDetails;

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
            characterName ??= await getCharacterName();
            // 位置保存和角色名查询期间可能切换预览，不能把新预览写入旧保存请求。
            if (!isCurrentPreview()) {
                return createModelSaveResult('fail', t('live2d.saveFailedGeneral', '保存失败!'), { reason: 'preview_changed' });
            }
            if (!characterName || characterName.trim() === '') {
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
                        const errorMsg = t('live2d.vrmModelPathInvalid', '模型路径无效，无法保存。请重新选择模型。', { name: characterName });
                        showStatus(errorMsg, 5000);
                        throw new Error(errorMsg);
                    }
                }
            }

            console.log('[Live2D Save] saveModelToCharacter called, currentModelType:', currentModelType);
            console.log('[Live2D Save] currentModelInfo:', currentModelInfo);
            console.log('[Live2D Save] modelName:', modelName);

            // The save handler owns the loading status and its sequence.
            // 2. 构建模型数据，使用专用接口保存
            const modelData = {
                model_type: savingModelType,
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
                    const errorMsg = t('live2d.pngtuberConfigInvalid', 'PNGTuber模型配置无效，无法保存。请重新导入或选择模型。');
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
                if (motionSelect?.dataset?.idleOwnerUid !== undefined) {
                    modelData.expected_character_uid = motionSelect.dataset.idleOwnerUid || null;
                }
                if (motionSelect && !motionSelect.dataset?.preserveIdle) {
                    const motionVal = motionSelect.value;
                    modelData.live2d_idle_animation = (motionVal && motionVal !== '_no_motion_') ? motionVal : "";
                    console.log('[Live2D Save] Added live2d_idle_animation to modelData:', modelData.live2d_idle_animation);
                }
                console.log('[Live2D Save] Final modelData:', JSON.stringify(modelData, null, 2));
            }

            
            // An unavailable catalog is not an explicit request to clear the saved idle set.
            let idleDraftSkipped = false;
            if (savingModelType === 'live3d' &&
                document.getElementById(effectiveLive3dSubType + '-idle-animation-multiselect')?.dataset?.catalogFailed === 'true') {
                idleDraftSkipped = effectiveLive3dSubType === 'mmd' && hasMmdIdleDraft(characterName);
                delete modelData.idle_animation;
                delete modelData.mmd_idle_animation;
            }
            // Cross-card association transfers only model identity, never the source card's controls.
            const linking = linkedTarget === characterName;
            if (linking) {
                // Explicit null guards a legacy card against replacement by a named successor with a UID.
                modelData.expected_character_uid = linkedUid || null;
            }
            const identityOnly = linking && !window._modelManagerLocalLink;
            if (identityOnly) {
                for (const field of ['live2d_idle_animation', 'mmd_animation', 'mmd_idle_animation', 'vrm_animation', 'idle_animation']) {
                    delete modelData[field];
                }
                if (modelData.pngtuber) {
                    const selected = modelSelect.options[modelSelect.selectedIndex];
                    const config = JSON.parse(selected.getAttribute('data-pngtuber') || '{}');
                    if (!config.idle_image) throw new Error(t('live2d.pleaseSelectModel', '请先选择模型'));
                    modelData.preserve_pngtuber_placement = true;
                    modelData.pngtuber = config;
                    // Pin even an empty inference before PUT. A lost response must
                    // not make the retry depend on later changes to the catalog.
                    const idle = String(config.idle_image).trim().replace(/\\/g, '/');
                    if (!String(config.layered_metadata || config.metadata || '').trim()
                        && /^\/(?:user_pngtuber|static|workshop)\//.test(idle)) {
                        const probe = await RequestHelper.fetchJson('/api/characters/catgirl/'
                            + encodeURIComponent(characterName) + '/pngtuber_metadata?idle_image=' + encodeURIComponent(idle),
                            { cache: 'no-store' });
                        if (!isCurrentPreview() || !probe?.success || probe.idle_image !== idle || typeof probe.metadata !== 'string') {
                            throw new Error(t('live2d.saveModelSettingsFailed', '保存模型设置失败'));
                        }
                        modelData.expected_pngtuber_metadata = probe.metadata;
                    }
                }
            }
            // 3. 使用【专用模型接口】保存模型设置（包含光照和待机动作）
            // 以提交时的预览为准，返回后控件可能已经切换或移除。
            const ambient = document.getElementById('ambient-light-slider');
            const main = document.getElementById('main-light-slider');
            const saveLighting = savingModelType === 'live3d' && effectiveLive3dSubType === 'vrm' && Boolean(ambient && main);
            const saveMmdSettings = savingModelType === 'live3d' && effectiveLive3dSubType === 'mmd';
            const lightingOwner = saveLighting ? vrmLightingOwner : null;
            const lightingReady = lightingOwner?.name === characterName
                && (!linking || lightingOwner.uid === linkedUid);
            if (saveLighting && !lightingReady) {
                // Both selectors can also still show the previous card after a failed settings read.
                delete modelData.idle_animation;
                delete modelData.vrm_animation;
            } else if (saveLighting && !linking) {
                modelData.expected_character_uid = lightingOwner.uid;
            }
            // Omit the whole field to preserve legacy entries on unrelated saves.
            // Report a partial save if a new idle selection still contains one.
            if (savingModelType === 'live3d' && effectiveLive3dSubType === 'vrm'
                && modelData.idle_animation?.some(url => !isSupportedVrmIdlePath(url))) {
                const baseline = window._savedModelSnapshot?.idleAnimation ?? lightingOwner?.idleAnimation;
                idleDraftSkipped = baseline != null && baseline !== JSON.stringify(modelData.idle_animation);
                delete modelData.idle_animation;
            }
            let submittedMotion, submittedIdle;
            if (saveMmdSettings && !identityOnly) {
                // Catalog defaults are not a character's saved idle selection.
                // The VMD picker is preview-only until selected or uploaded.
                const loaded = window._modelManagerLoadedOwner;
                const uid = linking ? linkedUid : getMmdSettingsUid(characterName);
                const selection = mmdMotionSelection;
                const motion = selection?.value === mmdAnimationSelect?.value ? selection : null;
                const idle = mmdIdleOwner;
                // Reading the card's idle controls can succeed even when its
                // original model failed to load. Authorize only the idle field.
                const restoredIdleUid = !linking && loaded?.name !== characterName &&
                    idle?.name === characterName && idle.revision === undefined && (!uid || uid === idle.uid)
                    ? idle.uid : null;
                const pending = [motion?.owner, idle].filter(edit => edit?.revision !== undefined);
                if (loaded && loaded.name !== characterName && (motion?.owner === loaded || idle === loaded)) {
                    throw new Error(t('wardrobe.checkBindingMotion', '无法确认动作所属的角色。请核对角色并重新选择动作后再保存。'));
                }
                // Loading a legacy card supplies no UID to compare with an earlier
                // edit. Recheck the active binding just as for a manual preview.
                const loadedLegacy = loaded?.name === characterName && loaded.uid === null && !uid;
                if (pending.length && (loadedLegacy || (loaded?.name !== characterName && !linking))) {
                    // A failed read must leave the edits dirty, not advance the saved snapshot.
                    const data = await RequestHelper.fetchJson('/api/characters', { cache: 'no-store' });
                    const roster = data?.['猫娘'];
                    const card = roster && Object.hasOwn(roster, characterName) && roster[characterName];
                    const verifiedUid = card?._reserved?.character_uid || card?.character_uid || null;
                    const controlsChanged = idle !== mmdIdleOwner || selection !== mmdMotionSelection ||
                        (motion && motion.value !== mmdAnimationSelect?.value) ||
                        (modelData.mmd_idle_animation && JSON.stringify(getSelectedIdleAnimations('mmd-idle-animation-multiselect'))
                            !== JSON.stringify(modelData.mmd_idle_animation));
                    if (window._modelManagerCharacterName !== characterName || !manualMmdOwner ||
                        (loadedLegacy && verifiedUid)) {
                        throw new Error(t('wardrobe.checkBindingMotion', '无法确认动作所属的角色。请核对角色并重新选择动作后再保存。'));
                    }
                    if (!card || !isCurrentPreview() || controlsChanged || window._modelManagerLoadedOwner !== loaded ||
                        (uid && uid !== verifiedUid) || getMmdSettingsUid(characterName) !== uid ||
                        manualMmdOwner?.revision !== characterRevision) {
                        throw new Error(t('live2d.saveModelSettingsFailed', '保存模型设置失败'));
                    }
                    const owner = manualMmdOwner;
                    const avatar = card._reserved?.avatar;
                    const legacyMatch = !verifiedUid && !owner.uid && owner.name === characterName &&
                        ['live3d', 'vrm'].includes(avatar?.model_type || card.model_type) &&
                        (avatar?.live3d_sub_type || card.live3d_sub_type) === 'mmd' &&
                        (avatar?.mmd?.model_path || card.mmd?.model_path || card.mmd) === modelData.mmd;
                    if (owner.uid === undefined && verifiedUid && (!owner.name || owner.name === characterName)) {
                        // A newly discovered UID is usable for future choices only. Never
                        // relabel edits made before we knew which same-name card was present.
                        manualMmdOwner = { name: characterName, uid: verifiedUid, revision: characterRevision };
                    }
                    if (!pending.every(edit => edit === manualMmdOwner) || owner.name !== characterName ||
                        (verifiedUid ? owner.uid !== verifiedUid : !legacyMatch)) {
                        throw new Error(t('wardrobe.checkBindingMotion', '无法确认动作所属的角色。请核对角色并重新选择动作后再保存。'));
                    }
                    owner.uid = verifiedUid;
                    modelData.expected_character_uid = verifiedUid;
                    // The other control may already belong to the loaded card.
                    if (!pending.includes(motion?.owner) && !(loadedLegacy && motion?.owner === loaded)) {
                        delete modelData.mmd_animation;
                    }
                    if (!pending.includes(idle) && !(restoredIdleUid && restoredIdleUid === verifiedUid) &&
                        !(loadedLegacy && idle?.name === characterName && idle.uid === null)) {
                        delete modelData.mmd_idle_animation;
                    }
                } else {
                    const owner = loaded?.name === characterName ? loaded : null;
                    const ready = owner && (linking ? owner.uid === uid : !uid || owner.uid === uid);
                    // A choice made before loading completed can be adopted only
                    // by the same verified card. Never silently discard an unverified edit.
                    if (pending.length && (!ready || !owner.uid || !pending.every(edit =>
                        edit.name === owner.name && edit.uid === owner.uid && edit.revision === characterRevision))) {
                        throw new Error(t('wardrobe.checkBindingMotion', '无法确认动作所属的角色。请核对角色并重新选择动作后再保存。'));
                    }
                    if (!restoredIdleUid && (!ready || idle?.name !== characterName || idle.uid !== owner.uid)) {
                        delete modelData.mmd_idle_animation;
                    }
                    const sameCard = owner?.uid && motion?.owner.name === owner.name && motion.owner.uid === owner.uid;
                    if (!ready || (motion?.owner !== owner && !sameCard)) delete modelData.mmd_animation;
                    if (!linking && (uid || restoredIdleUid || owner)) {
                        modelData.expected_character_uid = uid || restoredIdleUid || owner.uid;
                    }
                }
                if ('mmd_animation' in modelData) submittedMotion = motion;
                if ('mmd_idle_animation' in modelData) submittedIdle = idle;
            }
            // A later roster or settings read must never authorize the loaded
            // model's controls for a successor, regardless of model type.
            const loadedOwner = window._modelManagerLoadedOwner;
            if (!linking && loadedOwner?.name === characterName) {
                if (modelData.expected_character_uid !== undefined && modelData.expected_character_uid !== loadedOwner.uid) {
                    throw new Error(t('live2d.loadCurrentModelFailed', '加载当前角色模型失败'));
                }
                modelData.expected_character_uid = loadedOwner.uid;
            }
            // A manual selection may have no loaded owner. Pin the card checked
            // before confirmation, even when a legacy card has an explicit null UID.
            if (!linking && checkedUid !== undefined) {
                if (modelData.expected_character_uid !== undefined && modelData.expected_character_uid !== checkedUid) {
                    throw new Error(t('wardrobe.bindingChangedRetry', '角色已变更，请重新选择角色后再保存。'));
                }
                modelData.expected_character_uid = checkedUid;
            }
            // 模型与光照分别提交。各自发送时记录对应控件，不用回执到达时的值覆盖。
            const submittedSettings = savingModelType === 'live3d' ? captureSettingsSnapshot() : null;
            if (idleDraftSkipped) {
                delete submittedSettings[saveMmdSettings ? 'mmdIdleAnimation' : 'idleAnimation'];
            }
            // 回执丢失后只核对本次提交的模型，不能再读取可能已经切换的预览。
            reloadTarget = {
                characterName, modelType: savingModelType, subType: effectiveLive3dSubType,
                path: positionPath || modelData.vrm || modelData.mmd || modelData.pngtuber?.idle_image
            };
            // Capture the actual Live2D entry before the PUT. The folder alone
            // cannot distinguish a builtin from a same-named user model.
            const expectedBinding = savingModelType === 'live2d'
                ? { ...reloadTarget, path: window.live2dManager?._lastLoadedModelPath }
                : submittedSettings && { ...reloadTarget, value: submittedSettings.live3d };
            if (identityOnly) {
                linkDetails = {
                    characterName, effectiveLive3dSubType, expectedCharacterUid: modelData.expected_character_uid,
                    expectedBinding: modelData.pngtuber ? {
                        ...reloadTarget, pngtuber: modelData.pngtuber, metadata: modelData.expected_pngtuber_metadata
                    } : expectedBinding,
                    workshopEntry: modelData.live2d?.startsWith('/workshop/') ? modelData.live2d : null
                };
            }
            console.log('[Live2D Save] Sending request to server...');
            const modelResult = await RequestHelper.fetchJson(
                `/api/characters/catgirl/l2d/${encodeURIComponent(characterName)}`,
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
                throw new Error(modelResult.error || t('live2d.saveModelSettingsFailed', '保存模型设置失败'));
            }

            if (identityOnly) {
                // Keep the link guard through destination reload. A retry must not
                // send the source's controls if the target could not be restored.
                if (modelData.pngtuber) linkDetails.expectedBinding.metadata = modelResult.pngtuber_layered_metadata;
                return createModelSaveResult('ok', '', linkDetails);
            }
            // Only retire edits confirmed by this PUT. Edits made while waiting
            // for the response must still block a save to a different character.
            if (submittedMotion && submittedMotion === mmdMotionSelection) submittedMotion.saved = true;
            if (submittedIdle && submittedIdle === mmdIdleOwner && isCurrentPreview() &&
                JSON.stringify(getSelectedIdleAnimations('mmd-idle-animation-multiselect')) === JSON.stringify(modelData.mmd_idle_animation)) {
                mmdIdleOwner = {name:submittedIdle.name, uid:submittedIdle.uid};
            }
            const savedAppearance = modelResult.saved_appearance;
            let lightingResult = null;
            let settingsSkipped = (saveLighting || saveMmdSettings) && !isCurrentPreview();

            // 4. 如果是 VRM/Live3D 模式且当前子类型为 VRM，单独保存光照设置
            // PUT 返回时预览可能已切换，不能让旧请求保存新预览的设置。
            if (saveLighting && !settingsSkipped && lightingReady && lightingOwner === vrmLightingOwner) {
                const fillSlider = document.getElementById('fill-light-slider');
                const rimSlider = document.getElementById('rim-light-slider');
                const topSlider = document.getElementById('top-light-slider');
                const bottomSlider = document.getElementById('bottom-light-slider');
                const lightingData = {
                    expected_character_uid: lightingOwner.uid,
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
                    Object.assign(submittedSettings, captureVrmLightingSnapshot());
                    lightingResult = await RequestHelper.fetchJson(
                        `/api/characters/catgirl/${encodeURIComponent(characterName)}/lighting`,
                        {
                            method: 'PUT',
                            headers: {
                                'Content-Type': 'application/json',
                            },
                            body: JSON.stringify(lightingData)
                        }
                    );
                    if (lightingResult?.success && savedAppearance?.kind === 'vrm') {
                        savedAppearance.fields.lighting = lightingData.lighting;
                    }
                } catch (e) {
                    console.warn('保存光照设置失败:', e);
                    lightingResult = { success: false, error: e.message, unconfirmed: e.writeUnconfirmed };
                }
            }

            // 5. 如果是 MMD 模式，保存MMD专属设置
            let mmdSettingsResult = null;
            if (saveMmdSettings && !settingsSkipped) {
                try {
                    if (_mmdSettingsLoadPromise) {
                        await _mmdSettingsLoadPromise;
                        settingsSkipped = !isCurrentPreview();
                    }
                    if (!settingsSkipped) {
                        await retryMmdSettingsForSave(characterName, isCurrentPreview);
                        settingsSkipped = !isCurrentPreview();
                    }
                    if (!settingsSkipped) {
                        const collected = collectMmdSettings(characterName);
                        // A settings retry must not redirect the second PUT to a same-name replacement.
                        if (modelData.expected_character_uid !== undefined) {
                            if (collected.expected_character_uid && collected.expected_character_uid !== modelData.expected_character_uid) {
                                throw new Error(t('live2d.saveModelSettingsFailed', '保存模型设置失败'));
                            }
                            collected.expected_character_uid = modelData.expected_character_uid;
                        }
                        // The shared cache may belong to another card. Only submit this editor's controls.
                        Object.assign(submittedSettings, captureMmdLightingSnapshot());
                        mmdSettingsResult = await RequestHelper.fetchJson(
                            `/api/characters/catgirl/${encodeURIComponent(characterName)}/mmd_settings`,
                            {
                                method: 'PUT',
                                headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify(collected)
                            }
                        );
                        if (mmdSettingsResult?.success && savedAppearance?.kind === 'mmd') {
                            // The server includes defaults and retained rendering fields such as pixelRatio.
                            const confirmed = mmdSettingsResult.saved_settings ?? collected;
                            savedAppearance.fields.lighting = confirmed.lighting;
                            savedAppearance.fields.rendering = confirmed.rendering;
                        }
                    }
                } catch (e) {
                    console.warn('保存MMD设置失败:', e);
                    mmdSettingsResult = { success: false, error: e.message, unconfirmed: e.writeUnconfirmed };
                }
            }

            const modelDisplayName = (savingModelType === 'live3d')
                ? modelName.split(/[\\/]/).pop().replace(/\.(vrm|pmx|pmd)$/i, '') 
                : modelName;
            let saveMessage;
            // 预览切换后跳过的附加设置也未保存，模型绑定成功只能算部分成功。
            const settingsUnconfirmed = Boolean(lightingResult?.unconfirmed || mmdSettingsResult?.unconfirmed);
            const lightingFailed = saveLighting && !settingsSkipped && !settingsUnconfirmed && !lightingResult?.success;
            const mmdSettingsFailed = saveMmdSettings && !settingsSkipped && !settingsUnconfirmed && !mmdSettingsResult?.success;
            const partial = settingsSkipped || settingsUnconfirmed || lightingFailed || mmdSettingsFailed || idleDraftSkipped;

            if (settingsSkipped) {
                saveMessage = t('live2d.modelSavedSettingsSkipped', '模型已保存。预览已切换，附加设置未保存。');
            } else if (settingsUnconfirmed) {
                saveMessage = t('live2d.modelSavedSettingsUnconfirmed', '模型已保存。附加设置的保存结果未确认，请核对后再试。');
            } else if (mmdSettingsFailed) {
                saveMessage = t('live2d.modelSavedMmdSettingsFailed', `已保存模型设置，MMD设置保存失败`, { name: modelDisplayName });
            } else if (lightingFailed) {
                saveMessage = t('live2d.modelSavedLightingFailed', `已保存模型设置，光照设置保存失败`, { name: modelDisplayName });
            } else if (idleDraftSkipped) {
                saveMessage = t('live2d.partialSaveWarning', '已保存模型设置，但部分设置保存失败');
                if (!saveMmdSettings) saveMessage += ' · ' + t('modelManager.fileError.invalid_path', '文件路径无效');
            } else if (saveLighting) {
                saveMessage = t('live2d.modelSettingsSavedWithLighting', `已保存模型和光照设置`, { name: modelDisplayName });
            } else {
                saveMessage = t('live2d.modelSettingsSaved', `已保存模型设置`, { name: modelDisplayName });
            }
            showStatus(saveMessage, partial ? 3000 : 2000);
            return createModelSaveResult(
                partial ? 'partial' : 'ok',
                saveMessage,
                {
                    characterName,
                    expectedCharacterUid: modelData.expected_character_uid,
                    lightingFailed,
                    mmdSettingsFailed,
                    settingsSkipped,
                    settingsUnconfirmed,
                    idleDraftSkipped,
                    submittedSettings,
                    savedAppearance,
                    modelSaved: true,
                    lightingError: lightingResult && lightingResult.error,
                    mmdSettingsError: mmdSettingsResult && mmdSettingsResult.error,
                    effectiveLive3dSubType
                }
            );

        } catch (error) {
            if (error?.writeUnconfirmed) {
                const message = t('live2d.modelSaveUnconfirmed', '无法确认模型绑定结果，请核对后再试。');
                return createModelSaveResult('unconfirmed', message, { error, reloadTarget, ...linkDetails });
            }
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
                if (!options.deferPNGTuberPreview) {
                    await selectAndPreviewFirstPNGTuberModelAfterModeSwitch(options.preferredPNGTuberConfig || null);
                }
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
                const stale = () => switchGeneration !== modelDisplaySwitchGeneration || options.isStale?.();
                if (stale()) return false;
                const restoreStale = captureVrmIdleRestoreGuard(stale);
                await loadIdleAnimationOptions();
                if (!restoreStale()) await restoreVrmIdleAnimation(restoreStale, options.restoreOwner);
                if (stale()) return false;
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
                        throw new Error(t('live2d.vrmModuleTimeout', 'VRM 模块加载超时，请刷新页面重试'));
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
                        const _characterName = options.restoreOwner?.name ?? await getCharacterName();
                        if (_characterName) {
                            const _charData = await RequestHelper.fetchJson('/api/characters');
                            savedLightingConfig = _charData['猫娘']?.[_characterName]?.lighting || null;
                        }
                    } catch (e) {
                        console.warn('[模型管理] 获取光照配置失败，使用默认值:', e);
                    }
                    await vrmManager.initThreeJS('vrm-canvas', 'vrm-container', savedLightingConfig);
                    // 再次验证初始化是否成功
                    if (!vrmManager.scene || !vrmManager.camera || !vrmManager.renderer) {
                        throw new Error(t('modelManager.sceneIncomplete', '3D 场景没有准备好，请刷新页面重试'));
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
                    const revision = characterRevision;
                    const isSuperseded = () => revision !== characterRevision ||
                        switchGeneration !== modelDisplaySwitchGeneration || options.isStale?.();
                    if (isSuperseded()) return false;
                    await initializeMmdAnimations(isSuperseded, options.restoreOwner);
                    if (isSuperseded()) return false;
                    try {
                        const ordinaryFor = options.restoreOwner?.name ?? await getCharacterName();
                        await loadMmdSettingsFromServer({
                            ordinaryFor, isSuperseded, restoreOwner: options.restoreOwner,
                            expectedUid: options.restoreOwner ? options.restoreOwner.uid : window.wardrobeCardUid?.(ordinaryFor)
                        });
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
                    const staged = window.wardrobeStagedOption?.(type) || window.wardrobeManualOption?.(type);
                    if (staged && vrmModelSelect) {
                        vrmModelSelect.selectedIndex = staged.index;
                        dispatchModelManagerChange(vrmModelSelect);
                        return;
                    }
                    let matched = false;
                    const characterName = await getCharacterName();
                    if (characterName) {
                        const charactersData = await RequestHelper.fetchJson('/api/characters');
                        const catgirlConfig = charactersData['猫娘']?.[characterName];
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
                    modelSelect.innerHTML = `<option value="" data-i18n="live2d.pngtuberNoModels">${t('live2d.pngtuberNoModels', '未找到PNGTuber模型')}</option>`;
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
        if (pngtuberStatePreviewManager) {
            pngtuberStatePreviewManager.updateButtonText();
        }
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
            return name ? String(name) : '';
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
            const number = index + 1;
            option.value = String(number);
            if (label) {
                option.textContent = label;
            } else {
                // 工程里没起名的状态用「状态 N」；带上 data-i18n，切语言时跟着重译
                option.textContent = t('live2d.pngtuberStateNumber', `状态 ${number}`, { number });
                option.setAttribute('data-i18n', 'live2d.pngtuberStateNumber');
                option.setAttribute('data-i18n-params', JSON.stringify({ number }));
            }
            option.dataset.stateNumber = String(number);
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
                showStatus(t('live2d.pngtuberNotLoaded', 'PNGTuber 模型尚未加载'), 2000);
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
    // An upload owns the canvas through orientation checks and the empty interval
    // before auto-selection. A newer load supersedes it even if parsing is unfinished.
    const vrmUploadTokens = new WeakMap();
    function isVrmUploadPreview() {
        const manager = window.vrmManager;
        return currentModelType === 'live3d' && currentLive3dSubType !== 'mmd'
            && vrmUploadTokens.has(manager) && vrmUploadTokens.get(manager) === manager._activeLoadToken;
    }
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
    function loadSelectedVrmModel(e, previousValue) {
        e.modelLoad = runVrmSelection(e, previousValue);
        return e.modelLoad;
    }
    async function runVrmSelection(e, previousValue = vrmAdmittedSelectionLoad?.modelUrl || currentModelInfo?.url || vrmManager?.currentModel?.url || '') {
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
            const voiceStatus = await checkVoiceModeStatus(e.restoreOwner);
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
                    await switchModelDisplay('live3d', 'mmd', { restoreOwner: e.restoreOwner });
                    if (!isCurrentSelection()) return;
                    if (e.restoreOwner?.changed) return false;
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
                    const switchGeneration = modelDisplaySwitchGeneration;
                    const pendingMmd = dispatchModelManagerChange(mmdModelSelect, {
                        suppress: isSuppressedModelManagerChangeEvent(e), waitForLoad: true, restoreOwner: e.restoreOwner
                    });
                    // Dispatch starts the inner job synchronously. A superseded job returns
                    // undefined; only a failure of this exact selection may clear shared state.
                    const loadGeneration = mmdModelLoadGeneration;
                    const loaded = await pendingMmd;
                    if (!isCurrentSelection() || currentModelType !== 'live3d' || currentLive3dSubType !== 'mmd'
                        || switchGeneration !== modelDisplaySwitchGeneration || loadGeneration !== mmdModelLoadGeneration
                        || loaded === undefined) return false;
                    if (!loaded) {
                        vrmModelSelect.value = '';
                        mmdModelSelect.value = '';
                        updateVRMModelSelectButtonText();
                        updateMMDModelSelectButtonText();
                        currentModelInfo = null;
                        if (savePositionBtn) savePositionBtn.disabled = true;
                        return false;
                    }
                } else {
                    return false;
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
                return true;
            }

            // 确保切换到Live3D模式（VRM子类型）
            // 注意：必须在判断之前检查旧值，否则条件永远为 false
            const needsSwitch = currentModelType !== 'live3d' || currentLive3dSubType !== 'vrm';
            stopIdleRotation('mmd');
            currentLive3dSubType = 'vrm';
            localStorage.setItem('live3dSubType', 'vrm');
            if (needsSwitch) {
                await switchModelDisplay('live3d', 'vrm', { restoreOwner: e.restoreOwner });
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
                        throw new Error(t('live2d.vrmModuleTimeout', 'VRM 模块加载超时，请刷新页面重试'));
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
                        throw new Error(t('modelManager.sceneIncomplete', '3D 场景没有准备好，请刷新页面重试'));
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
                const loadedVrm = await loadVrmModelWithCatalogReset(vrmMotionCatalogPlayer, vrmManager, modelUrl, {
                    addShadow: false,
                    autoPlay: selectionJob.idleSelection?.length !== 0,
                    idleAnimation: '/static/vrm/animation/wait03.vrma.gz'
                }, selectionJob);
                if (!isCurrentSelection()) return;
                if (!loadedVrm || loadedVrm !== vrmManager.currentModel) return false;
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
                const restoring = isSuppressedModelManagerChangeEvent(e);
                const settings = await loadCharacterLighting({
                    restore: restoring, restoreOwner: e.restoreOwner, selectionJob,
                    isSuperseded: () => !isCurrentSelection()
                });
                if (!isCurrentSelection()) return;
                if (e.restoreOwner?.changed) {
                    // This selection was enabled before loading started. It is no longer safe to submit.
                    currentModelInfo = null;
                    if (savePositionBtn) savePositionBtn.disabled = true;
                    return false;
                }
                if (restoring && linkedTarget && !settings) return false;
                const animationsReady = await loadVRMAnimations(false, restoring ? settings : null, isCurrentSelection, e.restoreOwner);
                if (!isCurrentSelection()) return;
                if (restoring && linkedTarget && !animationsReady) return false;
                if (restoring && !settings) {
                    showModelManagerToast(t('modelManager.loadLightingConfigFailed', '加载打光配置失败'), 4000, 'warning');
                } else if (restoring && !animationsReady) {
                    showModelManagerToast(t('modelManager.loadAnimationListFailed', '加载动作列表失败'), 4000, 'warning');
                }

                window.dispatchEvent(new Event('wardrobe:3d-ready'));
                if (vrmModelSelect.value === modelPath) {
                    reportWardrobePreview(vrmModelSelect.selectedOptions[0], !isSuppressedModelManagerChangeEvent(e));
                }
                showStatus(t('live2d.vrmModelLoaded', `VRM 模型 ${modelPath} 加载成功`, { model: modelPath }));
                return true;
            } catch (error) {
                if (!isCurrentSelection()) return;
                console.error('加载 VRM 模型失败:', error);
                const errMsg = (error && typeof error.message === 'string') ? error.message : String(error ?? 'Unknown error');
                showStatus(t('live2d.vrmModelLoadFailed', `加载 VRM 模型失败: ${errMsg}。您仍可以保存模型设置。`, { error: errMsg }));
                // 即使模型加载失败，也尝试加载动作列表（可能用户想预览其他动作）
                try {
                    await loadVRMAnimations(false, null, isCurrentSelection, e.restoreOwner);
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
            void loadVRMAnimations(true);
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
        const previousToken = manager._activeLoadToken;
        const loading = loadVrmModelWithCatalogReset(vrmMotionCatalogPlayer, manager, modelUrl,
            { autoPlay: false, addShadow: false });
        const loadToken = manager._activeLoadToken;
        // A rejected admission (both slots busy) never took over the canvas.
        if (loadToken !== previousToken) vrmUploadTokens.set(manager, loadToken);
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
                setUploadStatusMessage(t('live2d.vrmUpload.orientationFixed',
                    `模型朝向已修正并保存 (${rotationDegrees}度)`, { degrees: rotationDegrees }), 'check-circle');
            } else {
                setUploadStatusMessage(t('live2d.vrmUpload.orientationFixedButSaveFailed', '朝向已修正但保存失败'), 'warning');
                console.error(`[上传检测] 保存失败: ${modelUrl}`);
            }
        } else {
            setUploadStatusMessage(t('live2d.vrmUpload.cannotSaveOrientation', '无法保存朝向配置'), 'warning');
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
                setUploadStatusMessage(t('live2d.vrmUpload.orientationDetectionFailed', '朝向检测失败，但模型已上传'), 'warning');
            }
            return detected;
        } catch (orientationError) {
            if (vrmSelectionLoadsDisposed) return null;
            console.warn('检测模型朝向时出错，将继续添加到列表:', orientationError);
            setUploadStatusMessage(t('live2d.vrmUpload.orientationDetectionFailed', '朝向检测失败，但模型已上传'), 'warning');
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
    async function loadVRMAnimations(refreshCatalog = false, restoreSettings = null, isCurrent = () => true, restoreOwner) {
        // 打开选择器时复用正在恢复的角色动作。上传或切换语言则等恢复完成后再刷新目录。
        // 即使打光配置读取失败，指定了角色的请求仍负责恢复该角色的动作。
        const restoring = Boolean(restoreSettings || restoreOwner);
        const pending = loadVRMAnimations.latest;
        if (!restoring && pending?.restore?.isCurrent()) {
            if (!refreshCatalog) return pending.restore.result;
            if (!await pending.restore.result || loadVRMAnimations.latest !== pending) return false;
        }

        const request = {};
        loadVRMAnimations.latest = request;
        const result = populateVrmAnimations(restoreSettings,
            () => loadVRMAnimations.latest === request && isCurrent(), restoreOwner);
        if (!restoring) return result;
        request.restore = { result, isCurrent };
        try {
            return await result;
        } finally {
            delete request.restore;
        }
    }

    async function populateVrmAnimations(restoreSettings, isCurrentRequest, restoreOwner) {
        const editBeforeLookup = vrmMotionEdit;
        try {
            showStatus(t('live2d.vrmAnimation.loading', '正在加载动作列表...'));
            const data = await RequestHelper.fetchJson('/api/model/vrm/animations');
            let catalogAnimations = [];
            try {
                catalogAnimations = await loadVrmMotionCatalog();
            } catch (catalogError) {
                console.warn('[VRM] 动作清单不可用，保留用户导入动作列表:', catalogError);
            }
            if (!isCurrentRequest()) return false;
            vrmAnimations = mergeVrmAnimationLists(
                (data.success && data.animations) ? data.animations : [],
                catalogAnimations
            );

            if (vrmAnimationSelect) {
                // A character reload owns its selection. A catalog refresh keeps local edits.
                const previousValue = restoreSettings || restoreOwner ? null : vrmAnimationSelect.value;
                // Keep the open picker usable until both the catalog and saved motion are ready.
                const options = [];
                const noMotionOption = document.createElement('option');
                noMotionOption.value = '_no_motion_';
                noMotionOption.textContent = t('live2d.noMotion', '无动作');
                options.push(noMotionOption);

                const addAnimationOption = document.createElement('option');
                addAnimationOption.value = '';
                addAnimationOption.textContent = t('live2d.vrmAnimation.addAnimation', '添加动作');
                options.push(addAnimationOption);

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
                        options.push(option);
                    });
                }
                // 模板初始值也是“无动作”。只有当前角色手动清空过，刷新目录才保留它。
                const keepClear = !restoreSettings && !restoreOwner
                    && editBeforeLookup?.revision === characterRevision && editBeforeLookup.value === '_no_motion_';
                let resolvedValue = '_no_motion_';
                if (previousValue && previousValue !== '_no_motion_' && options
                        .some(option => option.value === previousValue)) {
                    resolvedValue = previousValue;
                } else if (!keepClear) {
                    const savedAnimation = restoreSettings
                        ? restoreSettings.vrm_animation
                        : await getSavedVrmAnimationUrl(restoreOwner);
                    if (!isCurrentRequest()) return false;
                    persistedVrmAnimationValue = (typeof savedAnimation === 'string' && savedAnimation) || null;
                    if (persistedVrmAnimationValue) {
                        const availableValues = new Set(options
                            .map(option => option.value));
                        const normalizedSavedAnimation = normalizeBundledVrmAnimationUrl(
                            savedAnimation,
                            availableValues
                        );
                        let matched = options.find(option =>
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
                            options.push(matched);
                        }
                        resolvedValue = matched.value;
                    }
                }
                if (restoreOwner?.savedControls) restoreOwner.savedControls.vrmAnimation = resolvedValue;
                // 手选可能发生在目录请求或已保存动作读取期间，连选相同动作也算新选择。
                if (vrmMotionEdit !== editBeforeLookup && vrmMotionEdit?.revision === characterRevision) {
                    resolvedValue = vrmMotionEdit.value;
                    const selected = vrmAnimationSelect.selectedOptions?.[0];
                    if (selected?.value === resolvedValue && !options.some(option => option.value === resolvedValue)) {
                        options.push(selected);
                    }
                } else if (restoreSettings || restoreOwner) {
                    vrmMotionEdit = null;
                }
                vrmAnimationSelect.innerHTML = '';
                for (const option of options) vrmAnimationSelect.appendChild(option);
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
            return true;
        } catch (error) {
            if (!isCurrentRequest()) return false;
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
                getSelectedIdleAnimations('vrm-idle-animation-multiselect').filter(isSupportedVrmIdlePath)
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
            // The picker starts playback before isVrmAnimationPlaying is set.
            // Invalidate an in-flight idle load before it can retry over this choice.
            stopIdleRotation('vrm');
            if (vrmMotionCatalogPlayer) {
                vrmMotionCatalogPlayer.cancel('model_manager_direct_playback', { resume: false });
            }
            if (!vrmManager) throw new Error('VRM manager is unavailable');
            const originalPath = selectedOption.getAttribute('data-path') || selectedOption.value;
            const finalAnimationUrl = ModelPathHelper.vrmToUrl(originalPath, 'animation');
            const manager = vrmManager;
            const model = manager.currentModel;
            try {
                const played = await vrmManager.playVRMAAnimation(finalAnimationUrl, {
                    loop: true,
                    timeScale: 1.0,
                    isIdle: false
                });
                if (played !== true) throw new Error('VRM animation playback did not start');
            } catch (error) {
                // A replaced request also returns false. Never interrupt its successor.
                if (requestIsCurrent() && manager === vrmManager && model && model === manager.currentModel &&
                    currentModelType === 'live3d' && currentLive3dSubType === 'vrm') {
                    isVrmAnimationPlaying = false;
                    const urls = getSelectedIdleAnimations('vrm-idle-animation-multiselect').filter(isSupportedVrmIdlePath);
                    if (urls.length) startIdleRotation('vrm', urls);
                }
                throw error;
            }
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

            vrmMotionEdit = {revision: characterRevision, value: selectedValue};
            window.hasUnsavedChanges = true;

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
        if (icon && window.NekoIcons) {
            window.NekoIcons.set(icon, isVrmAnimationPlaying ? 'media-pause' : 'media-play');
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
                    const vrmIdleUrls = getSelectedIdleAnimations('vrm-idle-animation-multiselect').filter(isSupportedVrmIdlePath);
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

    function captureMmdEditOwner() {
        const name = window._modelManagerCharacterName;
        const loaded = window._modelManagerLoadedOwner;
        if (loaded && loaded.name === name) return loaded;
        // Manual preview can still work after the initial character read failed.
        // Keep this intent local to the editor until the card has been verified.
        // Keep the card identity across edits, including uploads and catalog rebuilds.
        // Only switching the character can release a known UID (or a verified legacy null).
        if (manualMmdOwner?.revision !== characterRevision || manualMmdOwner.name !== name) {
            const uid = name && (getMmdSettingsUid(name) || window.wardrobeCardUid?.(name));
            manualMmdOwner = { name, uid: uid || undefined, revision: characterRevision };
        }
        return manualMmdOwner;
    }

    // The MMD loader supersedes any earlier preview, including on the same model.
    function beginMmdPreview() {
        const manager = window.mmdManager;
        const model = manager.currentModel;
        const isCurrent = () => pendingMmdPreview === isCurrent
            && window.mmdManager === manager && manager.currentModel === model;
        pendingMmdPreview = isCurrent;
        return isCurrent;
    }

    async function loadMMDAnimations({refreshIdle = false, isSuperseded, onSelectionRemoved} = {}) {
        // Upload, delete and mode initialization can finish out of order.
        const request = {};
        loadMMDAnimations.latest = request;
        const stale = () => loadMMDAnimations.latest !== request || isSuperseded?.();
        try {
            const data = await RequestHelper.fetchJson('/api/model/mmd/animations');
            if (stale()) return 'stale';
            if (!data?.success || !Array.isArray(data.animations)) throw new Error('Invalid MMD animation list');
            mmdAnimations = data.animations;
            // Upload and deletion already fetched the catalog. Reuse that exact
            // list without adopting defaults or changing the edited character.
            if (refreshIdle) {
                const before = getSelectedIdleAnimations('mmd-idle-animation-multiselect');
                const ready = await loadMmdIdleAnimationOptions({catalog:data, keepSelection:()=>true, isSuperseded:stale});
                if (stale()) return 'stale';
                if (ready && before.length !== getSelectedIdleAnimations('mmd-idle-animation-multiselect').length) {
                    applyMmdIdleSelection();
                }
            }
            if (!mmdAnimationSelect) return 'failed';

            // Read after the last await. Closing the delete dialog allows a new
            // choice while either the write or the catalog request is pending.
            const selected = refreshIdle ? mmdAnimationSelect.value : '';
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
            if (selected && Array.from(mmdAnimationSelect.options).some(option => option.value === selected)) {
                mmdAnimationSelect.value = selected;
            }
            mmdAnimationSelect.disabled = false;
            if (mmdAnimationSelectBtn) mmdAnimationSelectBtn.disabled = false;
            updateMMDAnimationDropdown();
            updateMMDAnimationSelectButtonText();
            if (selected && !mmdAnimationSelect.value) onSelectionRemoved?.(selected);
            return 'ready';
        } catch (error) {
            if (stale()) return 'stale';
            console.error('加载MMD动画列表失败:', error);
            if (refreshIdle) {
                // An older idle request cannot certify the catalog after a file change.
                const pending = loadMmdIdleAnimationOptions._pending;
                if (pending) pending.catalog = {success:false};
                const idle = document.getElementById('mmd-idle-animation-multiselect');
                if (idle) idle.dataset.catalogFailed = 'true';
            }
            if (mmdAnimationSelect) {
                mmdAnimationSelect.innerHTML = `<option value="">${t('live2d.loadFailed', '加载失败')}</option>`;
            }
            updateMMDAnimationDropdown();
            updateMMDAnimationSelectButtonText();
            return 'failed';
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
                if (options.waitForLoad) return dispatchModelManagerChange(vrmModelSelect, { suppress: true, waitForLoad: true, restoreOwner: options.restoreOwner });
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
            if (options.waitForLoad) return dispatchModelManagerChange(vrmModelSelect, { suppress: true, waitForLoad: true, restoreOwner: options.restoreOwner });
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
        mmdModelSelect.addEventListener('change', e => {
            e.modelLoad = loadSelectedMmdModel(e);
            return e.modelLoad;
        });
        async function loadSelectedMmdModel(e) {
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
                    return false;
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
                if (window.MMDLoadingOverlay) {
                    window.MMDLoadingOverlay.update(loadingSessionId, { stage: 'settings' });
                }
                const restoring = isSuppressedModelManagerChangeEvent(e);
                let mmdSnapshot = null;
                if (restoring) {
                    // Physics is created inside loadModel. Use the target card, never the source cache.
                    const characterName = e.restoreOwner?.name ?? await getCharacterName();
                    if (characterName && !isMmdLoadSuperseded(true)) {
                        try {
                            mmdSnapshot = await fetchMmdSettings(characterName, linkedUid, e.restoreOwner);
                        } catch (error) {
                            console.warn('[MMD] Settings unavailable before loading', error);
                        }
                    }
                    if (isMmdLoadSuperseded(true) || e.restoreOwner?.changed || (linkedTarget && !mmdSnapshot)) {
                        abortSupersededMmdLoad();
                        return false;
                    }
                    window.mmdManager.enablePhysics = mmdSnapshot?.settings.physics?.enabled ?? true;
                } else {
                    try {
                        const settings = JSON.parse(localStorage.getItem('mmdSettings') || 'null');
                        if (settings?.physics?.enabled != null) {
                            window.mmdManager.enablePhysics = !!settings.physics.enabled;
                        }
                    } catch (e) { /* ignore */ }
                }
                if (window.MMDLoadingOverlay) {
                    window.MMDLoadingOverlay.update(loadingSessionId, { stage: 'model' });
                }
                const loadedModel = await window.mmdManager.loadModel(modelPath, { loadingSessionId });
                if (isMmdLoadSuperseded(true)) {
                    abortSupersededMmdLoad();
                    return;
                }
                if (!loadedModel || window.mmdManager.currentModel?.url !== modelPath) {
                    throw new Error(t('live2d.loadCurrentModelFailed', '加载当前角色模型失败'));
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

                const settings = await loadCharacterLighting({
                    restore: restoring, restoreOwner: e.restoreOwner, mmdSnapshot, isMmdSuperseded: () => isMmdLoadSuperseded(true)
                });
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
                if (e.restoreOwner?.changed) return false;
                if (restoring && !linkedTarget && (!settings || !mmdSnapshot ||
                    (window.mmdManager.enablePhysics && !loadedModel.hasPhysics))) {
                    showModelManagerToast(t('modelManager.loadLightingConfigFailed', '加载打光配置失败'), 4000, 'warning');
                }
                return !restoring || !linkedTarget || Boolean(settings);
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
                return false;
            }
        }
    }

    // MMD 动画选择事件
    if (mmdAnimationSelect) {
        mmdAnimationSelect.addEventListener('change', async (e) => {
            const animPath = e.target.value;
            // The empty placeholder isn't an edit. _no_motion_ explicitly clears the motion.
            mmdMotionSelection = animPath ? {owner:captureMmdEditOwner(), value:animPath} : null;
            if (animPath) window.hasUnsavedChanges = true;
            updateMMDAnimationSelectButtonText();

            // 如果选择的是第一个选项（空值），完全重置播放状态
            if (!animPath) {
                pendingMmdPreview = null;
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
                pendingMmdPreview = null;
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

            const previewIsCurrent = beginMmdPreview();
            try {
                // 不在此处 stopAnimation — loadAnimation 内部会清理旧动画
                // 保持旧动画播放直到新动画加载完成，避免 T-pose 闪烁
                showStatus(t('live2d.mmdAnimation.loading', '正在加载VMD动画...'), 0);
                const clip = await window.mmdManager.loadAnimation(animPath);
                if (!clip || !previewIsCurrent()) return;
                if (playMmdAnimationBtn) playMmdAnimationBtn.disabled = false;
                // 加载成功后自动播放
                window.mmdManager.playAnimation();
                isMmdAnimationPlaying = true;
                updateMMDAnimationPlayButtonIcon();
                showStatus(t('live2d.mmdAnimation.playing', 'VMD动画开始播放'), 2000);
            } catch (error) {
                if (!previewIsCurrent()) return;
                console.error('加载VMD动画失败:', error);
                showStatus(t('live2d.mmdAnimation.loadFailed', 'VMD动画加载失败: {{error}}', { error: error.message }), 3000);
                if (playMmdAnimationBtn) playMmdAnimationBtn.disabled = true;
            } finally {
                if (pendingMmdPreview === previewIsCurrent) pendingMmdPreview = null;
            }
        });
    }

    // 更新MMD动画播放按钮图标（仅反映手动预览状态，idle 不影响按钮）
    function updateMMDAnimationPlayButtonIcon() {
        if (!playMmdAnimationBtn) return;
        playMmdAnimationBtn.classList.toggle('is-playing', Boolean(isMmdAnimationPlaying));
        const icon = playMmdAnimationBtn.querySelector('.mmd-animation-play-icon');
        if (icon && window.NekoIcons) {
            window.NekoIcons.set(icon, isMmdAnimationPlaying ? 'media-pause' : 'media-play');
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
                pendingMmdPreview = null;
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
                const previewIsCurrent = beginMmdPreview();
                try {
                    const clip = await window.mmdManager.loadAnimation(mmdAnimationSelect.value);
                    if (!clip || !previewIsCurrent()) return;
                    window.mmdManager.playAnimation();
                    isMmdAnimationPlaying = true;
                    updateMMDAnimationPlayButtonIcon();
                    showStatus(t('live2d.mmdAnimation.playing', 'VMD动画开始播放'), 2000);
                } catch (e) {
                    if (!previewIsCurrent()) return;
                    console.warn('[MMD] 加载手动动画失败:', e);
                    showStatus(t('live2d.mmdAnimation.playFailed', '播放动画失败'), 2000);
                } finally {
                    if (pendingMmdPreview === previewIsCurrent) pendingMmdPreview = null;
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

    // VRM 表情选择与播放事件绑定（控制器已在顶部初始化，确保本地化刷新无 TDZ）
    vrmExpressionControls.bindEvents();

    // 点击外部关闭下拉菜单已由 DropdownManager 处理
    // 保持与其他下拉组件相同的外部点击响应顺序。
    window.addEventListener('click', idleAnimationPicker.closeIdleMultiselects);

    /** checkbox 变更时触发：更新 header、标记未保存、启动/停止轮换 */
    function onIdleAnimationCheckboxChange(type) {
        if (type === 'mmd') mmdIdleOwner = captureMmdEditOwner();
        const containerId = type === 'vrm' ? 'vrm-idle-animation-multiselect' : 'mmd-idle-animation-multiselect';
        const container = document.getElementById(containerId);
        if (container) updateIdleMultiselectHeader(container);
        window.hasUnsavedChanges = true;

        const checked = getSelectedIdleAnimations(containerId);
        const urls = type === 'vrm' ? checked.filter(isSupportedVrmIdlePath) : checked;
        // A late settings or catalog response must not undo an edit made during this load.
        if (type === 'vrm') {
            vrmIdleEditRevision++;
            if (vrmAdmittedSelectionLoad) vrmAdmittedSelectionLoad.idleSelection = checked;
        }
        if (urls.length === 0) {
            if (type === 'vrm') {
                stopVrmIdlePlayback();
                if (!isVrmAnimationPlaying) showStatus(t('vrm.idleAnimation.stopped', '待机动作已停止'), 2000);
                return;
            }
            stopIdleRotation(type);
            if (type === 'mmd' && !isMmdAnimationPlaying) {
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
        loadIdleAnimationOptions._promise = _doLoadIdleAnimationOptions().then(ready => {
            const field = document.getElementById('vrm-idle-animation-multiselect');
            if (field?.dataset) field.dataset.catalogFailed = String(!ready);
            return ready;
        }).finally(() => {
            loadIdleAnimationOptions._promise = null;
        });
        return loadIdleAnimationOptions._promise;
    }
    async function _doLoadIdleAnimationOptions() {
        const container = document.getElementById('vrm-idle-animation-multiselect');
        if (!container) {
            console.debug('[VRM IdleAnimation] 待机动作多选元素未找到，跳过加载');
            return false;
        }
        const optionsEl = container.querySelector('.idle-animation-options');
        if (!optionsEl) return false;

        const ownerChanged = captureVrmIdleOwnerGuard();
        const edit = vrmIdleEditRevision;
        try {
            console.log('[VRM IdleAnimation] 正在从 API 加载待机动作列表...');
            const data = await RequestHelper.fetchJson('/api/model/vrm/animations');
            if (!data?.success || !Array.isArray(data.animations)) throw new Error('Invalid idle animation list');
            const animations = data.animations;
            // A model load replays its own edits after recording the destination defaults.
            const edited = edit !== vrmIdleEditRevision && !ownerChanged() && !vrmAdmittedSelectionLoad?.idleSelection
                ? getSelectedIdleAnimations('vrm-idle-animation-multiselect') : null;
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

                    appendVrmIdleOption(optionsEl, finalUrl, displayName, isDefault);
                });
                console.log(`[VRM IdleAnimation] 待机动作列表加载成功，共 ${animations.length} 个动画`);
            } else {
                const empty = document.createElement('div');
                empty.className = 'multiselect-item idle-catalog-empty';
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
            if (edited) {
                container.dataset.catalogFailed = 'false';
                applyVrmIdleSelection(edited);
            } else {
                updateIdleMultiselectHeader(container);
            }
            return true;
        } catch (error) {
            console.error('[VRM IdleAnimation] 加载待机动作列表失败:', error);
            optionsEl.innerHTML = '';
            const errEl = document.createElement('div');
            errEl.className = 'multiselect-item';
            errEl.textContent = t('live2d.loadFailed', '加载失败');
            optionsEl.appendChild(errEl);
            return false;
        }
    }

    function captureVrmIdleOwnerGuard() {
        const revision = characterRevision;
        const display = modelDisplaySwitchGeneration;
        const selection = userModelSelectionGeneration;
        const owner = vrmLightingOwner;
        return () => revision !== characterRevision || display !== modelDisplaySwitchGeneration
            || selection !== userModelSelectionGeneration || owner !== vrmLightingOwner;
    }

    function captureVrmIdleRestoreGuard(isSuperseded) {
        // An uncheck followed by a recheck is still a newer choice.
        const edit = vrmIdleEditRevision;
        const ownerChanged = captureVrmIdleOwnerGuard();
        return () => edit !== vrmIdleEditRevision || ownerChanged() || isSuperseded?.();
    }

    async function restoreVrmIdleAnimation(stale = captureVrmIdleRestoreGuard(), restoreOwner) {
        try {
            const currentSelection = () => JSON.stringify(getSelectedIdleAnimations('vrm-idle-animation-multiselect'));
            const before = currentSelection();
            const characterName = restoreOwner?.name ?? await getCharacterName();
            if (!characterName || stale()) return;

            const data = await RequestHelper.fetchJson('/api/characters', { cache: 'no-store' });
            if (stale() || before !== currentSelection()) return;
            const charData = data['猫娘']?.[characterName];
            let vrmIdleAnimation = charData?.idle_animation;
            if (vrmIdleAnimation == null) {
                vrmIdleAnimation = charData?.idleAnimations ?? charData?.idleAnimation;
            }

            if (vrmIdleAnimation == null) return;
            if (typeof vrmIdleAnimation === 'string') vrmIdleAnimation = vrmIdleAnimation ? [vrmIdleAnimation] : [];
            if (!Array.isArray(vrmIdleAnimation)) return;

            console.log('[VRM] restoreVrmIdleAnimation - vrmIdleAnimation:', vrmIdleAnimation);
            applyVrmIdleSelection(vrmIdleAnimation);
        } catch (error) {
            console.error('[VRM] 恢复待机动作失败:', error);
        }
    }

    // 读取角色已保存的单个 VRM 动作（reserved vrm.animation）。
    // 与 restoreVrmIdleAnimation 对偶：后者恢复待机动作多选，本函数为 loadVRMAnimations
    // 提供单动作下拉的恢复值，避免首次进入页面时下拉默认落在 _no_motion_。
    async function getSavedVrmAnimationUrl(restoreOwner) {
        try {
            const characterName = restoreOwner?.name ?? await getCharacterName();
            if (!characterName) return null;

            const data = await RequestHelper.fetchJson('/api/characters', { cache: 'no-store' });
            const charData = data['猫娘']?.[characterName];
            const uid = charData?._reserved?.character_uid || charData?.character_uid || null;
            if (restoreOwner && restoreOwner.uid !== uid) return null;
            const saved = charData?.vrm_animation;
            return typeof saved === 'string' ? saved : null;
        } catch (error) {
            console.error('[VRM] 读取已保存动作失败:', error);
            return null;
        }
    }

    async function loadMmdIdleAnimationOptions({catalog, keepSelection, isSuperseded} = {}) {
        const container = document.getElementById('mmd-idle-animation-multiselect');
        if (!container) {
            console.debug('[MMD IdleAnimation] 待机动作多选元素未找到，跳过加载');
            return false;
        }
        const optionsEl = container.querySelector('.idle-animation-options');
        if (!optionsEl) return false;

        try {
            console.log('[MMD IdleAnimation] 正在从 API 加载待机动作列表...');
            // Share the request, not its UI side effects. Only the current
            // preview may rebuild the picker after the asynchronous fetch.
            let data = catalog;
            if (catalog) {
                // A completed upload/delete refresh supersedes an older list
                // still in flight, even if that request eventually fails.
                const pending = loadMmdIdleAnimationOptions._pending;
                if (pending) pending.catalog = catalog;
            } else {
                const pending = loadMmdIdleAnimationOptions._pending ??= {
                    request: RequestHelper.fetchJson('/api/model/mmd/animations')
                };
                try {
                    const response = await pending.request;
                    data = pending.catalog ?? response;
                } catch (error) {
                    if (!pending.catalog) throw error;
                    data = pending.catalog;
                } finally {
                    if (loadMmdIdleAnimationOptions._pending === pending) loadMmdIdleAnimationOptions._pending = null;
                }
            }
            if (isSuperseded?.()) return false;
            if (!data?.success || !Array.isArray(data.animations)) throw new Error('Invalid idle animation list');
            const animations = data.animations;
            const selected = keepSelection?.() ? getSelectedIdleAnimations('mmd-idle-animation-multiselect') : null;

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
            if (selected) {
                if (hasMmdIdleDraft(window._modelManagerCharacterName)) {
                    setSelectedIdleAnimations('mmd-idle-animation-multiselect', selected);
                } else {
                    restoreMmdIdleSelection(selected, mmdIdleOwner);
                }
            } else {
                mmdIdleOwner = null;
                updateIdleMultiselectHeader(container);
            }
            container.dataset.catalogFailed = 'false';
            return true;
        } catch (error) {
            if (isSuperseded?.()) return false;
            console.error('[MMD IdleAnimation] 加载待机动作列表失败:', error);
            container.dataset.catalogFailed = 'true';
            if (keepSelection?.()) return false;
            mmdIdleOwner = null;
            optionsEl.innerHTML = '';
            const errEl = document.createElement('div');
            errEl.className = 'multiselect-item';
            errEl.textContent = t('common.loadFailed', '加载失败');
            optionsEl.appendChild(errEl);
            return false;
        }
    }

    function restoreMmdIdleSelection(urls, owner) {
        const picker = 'mmd-idle-animation-multiselect';
        setSelectedIdleAnimations(picker, urls);
        // A partial catalog can preview the available clips, but must not replace
        // the saved list. An explicit checkbox edit will capture its own owner.
        const selected = new Set(getSelectedIdleAnimations(picker));
        mmdIdleOwner = urls.every(url => selected.has(url)) ? owner : null;
    }

    function hasMmdIdleDraft(name) {
        return Boolean(name && mmdIdleOwner?.name === name &&
            (mmdIdleOwner === window._modelManagerLoadedOwner ||
                (mmdIdleOwner === manualMmdOwner && mmdIdleOwner.revision === characterRevision)));
    }

    async function initializeMmdAnimations(isSuperseded, restoreOwner) {
        const keepSelection = () => hasMmdIdleDraft(window._modelManagerCharacterName);
        const refreshed = await loadMMDAnimations({isSuperseded});
        if (refreshed === 'stale' || isSuperseded()) return;
        const ready = await loadMmdIdleAnimationOptions({keepSelection, isSuperseded});
        if (!ready || isSuperseded() || keepSelection()) return;
        await restoreMmdIdleAnimation(isSuperseded, restoreOwner);
    }

    /**
     * 从角色配置恢复MMD待机动作选择并播放
     */
    async function restoreMmdIdleAnimation(isSuperseded, restoreOwner) {
        const revision = characterRevision;
        try {
            const characterName = restoreOwner?.name ?? await getCharacterName();
            if (!characterName) return;

            const data = await RequestHelper.fetchJson('/api/characters');
            const charData = data['猫娘']?.[characterName];
            if (revision !== characterRevision || isSuperseded?.() || hasMmdIdleDraft(characterName) ||
                !charData || !Object.hasOwn(data['猫娘'], characterName)) return;
            const owner = {name:characterName, uid:charData._reserved?.character_uid || charData.character_uid || null};
            let mmdIdleAnimation = charData.mmd_idle_animations ?? charData.mmd_idle_animation;

            // A first binding keeps the catalog's checked defaults. A failed
            // roster read cannot authorize them, nor can it replace a manual edit.
            if (mmdIdleAnimation == null) {
                mmdIdleOwner ??= owner;
                return;
            }
            // 向前兼容: string -> array
            if (typeof mmdIdleAnimation === 'string') mmdIdleAnimation = mmdIdleAnimation ? [mmdIdleAnimation] : [];
            if (!Array.isArray(mmdIdleAnimation)) return;

            // 只恢复 UI 勾选状态; startIdleRotation 由模型加载完成后
            // 的 loadCharacterLighting 路径触发, 避免在模型未加载时启动 timer
            console.log('[MMD] restoreMmdIdleAnimation - mmdIdleAnimation:', mmdIdleAnimation);
            restoreMmdIdleSelection(mmdIdleAnimation, owner);
        } catch (error) {
            console.error('[MMD] 恢复待机动作失败:', error);
        }
    }


    // VRM 鼠标跟踪已移至 popup-ui 统一控制，不在外观管理页单独配置

    // ==================== MMD 控件事件绑定（由 lighting-mmd-controls.js 提供） ====================
    setupMmdControlBindings();

    function applyMmdIdleSelection() {
        const selected = getSelectedIdleAnimations('mmd-idle-animation-multiselect');
        if (selected.length) {
            startIdleRotation('mmd', selected);
            return;
        }
        stopIdleRotation('mmd');
        // Rotation cleanup alone leaves the model's bootstrap wait03 playing.
        if (window.mmdManager?.currentModel && !isMmdAnimationPlaying && isMmdIdlePlaying) {
            window.mmdManager.stopAnimation();
            isMmdIdlePlaying = false;
        }
    }

    // Match the character model PUT contract even when an old card predates it.
    function isSupportedVrmIdlePath(url) {
        return typeof url === 'string' && /^\/(?:user_vrm|static\/vrm)\/animation\//.test(url)
            && !url.includes('://') && !url.includes('..');
    }

    function appendVrmIdleOption(optionsEl, finalUrl, displayName, isDefault) {
        const item = document.createElement('div');
        item.className = 'multiselect-item';
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.value = finalUrl;
        checkbox.checked = isDefault;
        const span = document.createElement('span');
        span.textContent = isSupportedVrmIdlePath(finalUrl) ? displayName
            : '⚠ ' + t('modelManager.fileError.invalid_path', '文件路径无效') + ' · ' + displayName;
        item.appendChild(checkbox);
        item.appendChild(span);
        item.addEventListener('click', (e) => {
            if (e.target.tagName !== 'INPUT') checkbox.checked = !checkbox.checked;
            onIdleAnimationCheckboxChange('vrm');
            e.stopPropagation();
        });
        optionsEl.appendChild(item);
    }

    // The catalog can omit saved or recently edited clips. Keep them selectable
    // until the user unchecks them, using the same URLs for playback and saving.
    function applyVrmIdleSelection(urls) {
        const picker = 'vrm-idle-animation-multiselect';
        const container = document.getElementById(picker);
        const options = container?.querySelector('.idle-animation-options');
        const available = new Set(Array.from(
            options?.querySelectorAll('input[type="checkbox"]') || [], input => input.value
        ));
        const selected = [...new Set(urls.filter(url => typeof url === 'string' && url)
            .map(url => normalizeBundledVrmAnimationUrl(url, available)))];
        if (options && container.dataset.catalogFailed !== 'true') {
            for (const url of selected) {
                if (available.has(url)) continue;
                options.querySelector('.idle-catalog-empty')?.remove();
                appendVrmIdleOption(options, url, url.split('/').pop() || url, true);
            }
        }
        setSelectedIdleAnimations(picker, selected);
        return selected.filter(isSupportedVrmIdlePath);
    }

    function stopVrmIdlePlayback() {
        stopIdleRotation('vrm');
        vrmManager?.cancelIdleAnimationRetry?.();
        // loadModel starts wait03 outside the rotation. Stop just that idle
        // action, preserving any manual animation request still in flight.
        const animation = vrmManager?.animation;
        if (!animation?.isIdleAnimation || !animation.currentAction) return;
        vrmManager.stopVRMAAnimation({ expectedAction: animation.currentAction, preservePending: true });
        isVrmAnimationPlaying = false;
        updateVRMAnimationPlayButtonIcon();
    }

    // 加载角色的打光配置并应用
    // 【保留但简化】只加载角色的”直接打光配置”，去掉了预设逻辑
    async function loadCharacterLighting(options = {}) {
        // A usable model preview does not mean its character's controls have loaded.
        const vrmLoad = options.isMmdSuperseded ? null : {};
        if (vrmLoad) vrmLightingOwner = vrmLoad;
        const stale = options.isSuperseded || options.isMmdSuperseded || (() => false);
        const isSuperseded = () => stale() || (vrmLoad && vrmLightingOwner !== vrmLoad);
        try {
            const characterName = options.restoreOwner?.name ?? await getCharacterName();
            if (!characterName) return;
            if (isSuperseded()) return false;

            // 使用 RequestHelper 确保统一的错误处理和超时
            const data = await RequestHelper.fetchJson('/api/characters', { cache: 'no-store' });
            if (isSuperseded()) return false;
            const charData = data['猫娘']?.[characterName];
            const uid = charData?._reserved?.character_uid || charData?.character_uid || null;
            const owner = options.restoreOwner;
            if (owner && (!charData || owner.name !== characterName || owner.uid !== uid)) {
                owner.changed = true;
                return false;
            }
            if (!charData || (options.restore && linkedUid && uid !== linkedUid)) return false;
            const restoringMmd = options.restore && !!options.isMmdSuperseded;
            if (restoringMmd) {
                // Recheck the target after loading; the physics engine was built from the earlier snapshot.
                const restored = await loadMmdSettingsFromServer({
                    ...(linkedTarget ? {restoreFor:characterName} : {ordinaryFor:characterName}),
                    isSuperseded, mmdSnapshot: options.mmdSnapshot,
                    expectedUid: linkedUid || uid, restoreOwner: owner
                });
                if (isSuperseded() || owner?.changed || (!restored && linkedTarget)) return false;
                if (!restored) showModelManagerToast(t('modelManager.loadLightingConfigFailed', '加载打光配置失败'), 4000, 'warning');
            } else if (vrmLoad) {
                // Missing or partial settings must not inherit the prior character's sliders.
                const lighting = { outlineWidthScale: 1, ...window.VRM_DEFAULT_LIGHTING, ...charData.lighting };
                if (applyLightingValues(lighting, { requireReady: true }) === false) return false;
                if (owner?.savedControls) Object.assign(owner.savedControls, captureVrmLightingSnapshot());
                vrmLoad.name = characterName;
                vrmLoad.uid = uid;
            }

            if (!restoringMmd) {
                // 加载待机动作选项并恢复保存的选择（多选）
                // 优先读取 snake_case `idle_animation`，这是主保存路径（见 line 1822）实际写入的字段；
                // 再兼容历史的 `idleAnimations` / `idleAnimation`。与 restoreVrmIdleAnimation 保持一致，
                // 否则我的 loadModel bootstrap (wait03) 会在此后无法被用户保存的 idle 列表覆盖。
                const vrmIdleReady = await loadIdleAnimationOptions();
                if (isSuperseded()) return false;
                const picker = 'vrm-idle-animation-multiselect';
                let storedIdle = charData.idle_animation ?? charData.idleAnimations ?? charData.idleAnimation;
                if (typeof storedIdle === 'string') storedIdle = storedIdle ? [storedIdle] : [];
                const editedIdle = options.selectionJob?.idleSelection;
                const requestedIdle = editedIdle ?? storedIdle;
                if (Array.isArray(requestedIdle) && !requestedIdle.length) stopVrmIdlePlayback();
                if (options.restore && !vrmIdleReady) {
                    if (linkedTarget) return false;
                    showModelManagerToast(t('modelManager.loadAnimationListFailed', '加载动作列表失败'), 4000, 'warning');
                    return charData;
                }
                // Read the destination in picker order (including catalog defaults)
                // before replaying edits made while the model was loading.
                let rotation = Array.isArray(storedIdle) ? applyVrmIdleSelection(storedIdle) : null;
                if (vrmLoad || owner?.savedControls) {
                    const baseline = JSON.stringify(getSelectedIdleAnimations(picker));
                    if (vrmLoad) vrmLoad.idleAnimation = baseline;
                    if (owner?.savedControls) owner.savedControls.idleAnimation = baseline;
                }
                if (editedIdle) rotation = applyVrmIdleSelection(editedIdle);
                if (requestedIdle == null && options.restore) rotation = getSelectedIdleAnimations(picker);
                if (rotation?.length) startIdleRotation('vrm', rotation);
            }

            // 加载MMD待机动作选项并恢复保存的选择（仅对 MMD 角色生效）
            const activeLive3dSubType = String(charData?.live3d_sub_type || '').toLowerCase();
            const currentCharacterModelType = String(charData?.model_type || '').toLowerCase();
            const isMmdCharacter = (currentCharacterModelType === 'live3d' || currentCharacterModelType === 'vrm')
                ? (activeLive3dSubType ? activeLive3dSubType === 'mmd' : !!charData?.mmd)
                : false;
            const idleUid = charData._reserved?.character_uid || charData.character_uid || null;
            // Check at render time so edits during the fetch survive, including
            // an empty selection on a card previewing MMD for the first time.
            const keepSelection = () => !options.restore && options.isMmdSuperseded &&
                hasMmdIdleDraft(characterName) && mmdIdleOwner.uid === idleUid;
            if (options.restore ? restoringMmd : isMmdCharacter || keepSelection()) {
                const mmdIdleReady = await loadMmdIdleAnimationOptions({keepSelection, isSuperseded});
                if (isSuperseded() || (options.restore && linkedTarget && !mmdIdleReady)) return false;
                if (!mmdIdleReady) {
                    showModelManagerToast(t('modelManager.loadAnimationListFailed', '加载动作列表失败'), 4000, 'warning');
                    return charData;
                }
                if (keepSelection()) {
                    applyMmdIdleSelection();
                    return charData;
                }
                let mmdIdleAnims = charData.mmd_idle_animations ?? charData.mmd_idle_animation;
                if (mmdIdleAnims == null) {
                    mmdIdleOwner = {name:characterName, uid:idleUid};
                    if (options.restore) applyMmdIdleSelection();
                } else {
                    // 向前兼容: string -> array
                    if (typeof mmdIdleAnims === 'string') mmdIdleAnims = mmdIdleAnims ? [mmdIdleAnims] : [];
                    if (Array.isArray(mmdIdleAnims)) {
                        restoreMmdIdleSelection(mmdIdleAnims, {name:characterName, uid:idleUid});
                        applyMmdIdleSelection();
                        console.log('[MMD] 已恢复待机动作:', mmdIdleAnims);
                    }
                }
            }
            return charData;
        } catch (error) {
            console.error('加载打光配置失败:', error);
            return false;
        }
    }

    // 注意：VRM 模型列表已在 switchModelDisplay('live3d') 中加载，无需重复加载
    // 如果需要确保列表已加载（比如默认是 live2d 模式），可以在这里检查
    // 但不要重复加载，因为这会覆盖 loadCurrentCharacterModel() 设置的选择器值

    // 检查语音模式状态的辅助函数
    async function checkVoiceModeStatus(restoreOwner) {
        try {
            const characterName = restoreOwner?.name ?? await getCharacterName();
            if (!characterName) return { isVoiceMode: false, isCurrent: false };

            // 使用 RequestHelper，设置较短的超时时间（5秒）
            // RequestHelper.fetchJson 已经返回解析后的 JSON 数据
            const data = await RequestHelper.fetchJson(
                `/api/characters/catgirl/${encodeURIComponent(characterName)}/voice_mode_status`,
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
                throw new Error(filesData.error || t('live2d.modelFilesFetchFailed', '无法获取模型文件列表'));
            }

            // 确保字段存在，防止 undefined 访问导致 TypeError
            // A failed catalog read must not look like a verified empty catalog.
            if (options.idleConfig && !Array.isArray(filesData.motion_files)) return false;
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
            wardrobeInitialLayout = createLive2DModelRuntimePreferenceOverride(live2dModel);
            window.dispatchEvent(new Event('wardrobe:model-ready'));

            // 添加模型交互监听器，跟踪位置和缩放变化
            if (live2dModel && live2dModel.internalModel) {
                const canvas = document.getElementById('live2d-canvas');
                if (canvas) {
                    // 位置和缩放的自动保存现在由 live2d-interaction.js 处理
                }
            }

            // The shared selector must not carry another card's UID into this preview.
            // Omit the placeholder on save until restoration or an explicit choice.
            if (motionSelect.dataset.idleCardRevision !== String(characterRevision)) {
                delete motionSelect.dataset.idleOwnerUid;
            }
            motionSelect.dataset.idleCardRevision = String(characterRevision);
            motionSelect.dataset.preserveIdle = '1';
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
            // Keep the binding receipt until the destination's idle control is restored.
            const idleReady = restoreLive2DIdleAnimation(options.idleConfig, isCurrentSelection);
            if (options.waitForIdle && !await idleReady) return false;
            if (!isCurrentSelection()) return false;
            setControlsDisabled(false);
            showStatus(t('live2d.modelLoadSuccess', `模型 ${modelName} 加载成功`, { model: modelName }));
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

    playMotionBtn.addEventListener('click', () => previewMotion(motionSelect.value));
    window.previewWardrobeMotion = file => previewMotion(file, true);
    function previewMotion(file, force = false) {
        if (!live2dModel) {
            showStatus(t('live2d.pleaseLoadModel', '请先加载模型'), 2000);
            return;
        }

        if (file === '_no_motion_') {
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

        if (!file) {
            showStatus(t('live2d.pleaseSelectMotion', '请先选择动作'), 2000);
            return;
        }

        // 检查是否有动作文件
        if (currentModelFiles.motion_files.length === 0) {
            showStatus(t('live2d.noMotionFilesStatus', '没有动作文件'), 2000);
            return;
        }

        // 切换播放/停止状态（图标始终显示播放图标，绝不切换为暂停图标）
        if (isMotionPlaying && !force) {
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
            const motionIndex = currentModelFiles.motion_files.indexOf(file);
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
                    showStatus(t('live2d.playingMotion', `播放动作: ${file}`, { motion: file }), 1000);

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
                        const motionFile = file;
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
                    showStatus(t('live2d.playMotionFailed', `播放动作失败: ${file}`, { motion: file }), 2000);
                }
            } else {
                showStatus(t('live2d.motionFileNotExists', '动作文件不存在'), 2000);
            }
        }
    }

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

        delete motionSelect.dataset.preserveIdle;
        if (selectedValue === '_no_motion_') {
            window.hasUnsavedChanges = true;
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
                playExpressionBtn.disabled = false;
                await clearExpressionPreview();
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
            await clearExpressionPreview(true);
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
        const { ownsPreview, earlierEdits, releasePreview, clear } = beginExpressionPreview(currentModel);

        try {
            // 使在途的动作预览 fetch 回调失效，防止异步返回后设置恢复定时器打断表情
            if (window._motionPreviewRestoreTimer) {
                clearTimeout(window._motionPreviewRestoreTimer);
                window._motionPreviewRestoreTimer = null;
            }
            window._currentMotionPreviewId = null;

            if (earlierEdits.length) {
                await Promise.all(earlierEdits);
                if (!ownsPreview() || expressionSelect.value !== selectedFile) return releasePreview();
            }

            // expression 方法是异步的，需要使用 await
            // 注意：Live2D SDK 的 expression 方法可能返回 null/undefined 但仍然成功播放
            const result = expressionIndex >= 0 && typeof expressionManager.setExpression === 'function'
                ? await expressionManager.setExpression(expressionIndex)
                : await currentModel.expression(expressionName);

            // await 返回后检查标记是否仍然匹配（可能已被新的预览覆盖）
            if (!ownsPreview()) return releasePreview();

            // Live2D SDK 的 expression 方法成功时可能返回 falsy 值，这里改为检查是否抛出异常
            // 如果没有抛出异常，就认为播放成功
            showStatus(t('live2d.playingExpression', `播放表情: ${expressionName}`, { expression: expressionName }), 1000);

            // 设置自动恢复定时器：5秒后平滑恢复到初始状态
            window._expressionPreviewRestoreTimer = setTimeout(async () => {
                if (!ownsPreview()) return releasePreview();
                window._expressionPreviewRestoreTimer = null;
                console.log('[ModelManager] 表情预览结束，自动恢复到初始状态');
                const manager = window.live2dManager;
                try {
                    if (typeof manager?.smoothResetToInitialState === 'function') {
                        try {
                            await manager.smoothResetToInitialState();
                            return;
                        } catch (error) {
                            console.warn('[ModelManager] 平滑恢复失败:', error);
                        }
                    }
                    if (ownsPreview()) await clear();
                } catch (error) {
                    console.warn('[Live2D] 清除表情失败:', error);
                } finally {
                    releasePreview();
                }
            }, 5000);
        } catch (error) {
            const current = ownsPreview();
            releasePreview();
            if (!current) return;
            console.error('播放表情失败:', error);
            showStatus(t('live2d.playExpressionFailed', `播放表情失败: ${expressionName}`, { expression: expressionName }), 2000);
        }
    });

    let savingInProgress = false;
    let pendingModelReload = null;

    async function restoreWardrobeSource(cleanup) {
        // A legacy source requires a fresh owner read. Serialize it with saves and switches.
        savingInProgress = true;
        try {
            const restored = await cleanup.restoreSource();
            if (cleanup.reselectTarget && linkedSaveReceipt?.cleanup === cleanup) {
                // The detached wardrobe now owns recovery. Let the existing
                // Save guard ask for a new target instead of retrying the old one.
                linkedSaveReceipt = null;
                return true;
            }
            return restored;
        } finally {
            savingInProgress = false;
        }
    }

    function modelSaveBlocked() {
        return savingInProgress || characterLoading || (currentModelType === 'live3d' && Boolean(vrmSelectionLoad))
            || window.wardrobeCardSelectionPending?.() || isVrmUploadPreview();
    }

    function recordModelManagerSave(characterName, positionPath) {
        window._modelManagerHasSaved = true;
        if (characterName?.trim()) {
            window._modelManagerReloadCharacterName = characterName;
            pendingModelReload = null;
        } else if (positionPath) {
            // 正常退出时核对本次保存的路径，直接关窗或核对失败时仍通知上次确认的角色。
            pendingModelReload = { modelType: 'live2d', path: positionPath };
        }
    }

    async function resolvePendingModelReload() {
        const target = pendingModelReload;
        if (!target?.path) return;
        const { characterName, modelType, subType, path } = target;
        const query = characterName ? `?lanlan_name=${encodeURIComponent(characterName)}` : '';
        try {
            const config = await RequestHelper.fetchJson('/api/config/page_config' + query);
            if (pendingModelReload !== target || !config?.success || !config.lanlan_name?.trim()
                || (characterName && config.lanlan_name !== characterName) || config.model_type !== modelType
                || (modelType === 'live3d' && config.live3d_sub_type !== subType)) return;
            // page_config 对本地 VRM 路径做 URL 编码，MMD 保留文件名原文。
            const encodedVrm = modelType === 'live3d' && subType === 'vrm'
                && /^\/(?:user_vrm|static\/vrm|workshop)\//.test(path);
            if ((encodedVrm ? decodeURIComponent(config.model_path) : config.model_path) !== path) return;
            // 只确认主页需要刷新。当前绑定匹配无法证明这次 PUT 成功，不能清除未保存状态。
            window._modelManagerReloadCharacterName = config.lanlan_name;
            pendingModelReload = null;
        } catch {
            // 断线时保留核对目标，正常退出可重试读取。
        }
    }

    savePositionBtn.addEventListener('click', async () => {
        if (modelSaveBlocked()) return;
        const currentReceipt = () => linkedTarget && linkedSaveReceipt?.name === linkedTarget
            && linkedSaveReceipt.name === window._modelManagerCharacterName && linkedSaveReceipt.uid === linkedUid
            && linkedSaveReceipt.type === currentModelType && linkedSaveReceipt.selection === userModelSelectionGeneration
            ? linkedSaveReceipt : null;
        // Finish an interrupted rollback even if the linked card has vanished.
        if (linkedTarget && linkedSaveReceipt?.cleanup?.restoreSource && !await restoreWardrobeSource(linkedSaveReceipt.cleanup)) {
            const warning = t('wardrobe.sourceRollbackPending', '原分组未能恢复。请检查存储空间和分组冲突，在关闭窗口前重试保存。');
            showStatus(warning, 0, 'warning');
            showModelManagerToast(warning, 6500, 'warning');
            return;
        }
        const retry = currentReceipt();
        const restoreOnly = retry?.transferComplete === true;
        if (window.wardrobeCanSave) {
            const allowed = await window.wardrobeCanSave(currentModelType, restoreOnly ? retry.name : null,
                restoreOnly && typeof retry.cleanup?.checkSource === 'function');
            if (allowed == null) showStatus(t('live2d.pleaseSelectModel', '请先选择模型'), 2000);
            if (allowed !== true || modelSaveBlocked() || retry !== currentReceipt()) return;
        }
        if (!restoreOnly && currentModelType === 'pngtuber' && !optionalPNGTuberSelectionReadyToSave()) {
            showStatus(t('live2d.pngtuberDownload.saveBlocked','请先下载并选中模型，等待加载完成后再保存设置。'),3000);
            return;
        }

        const settingsAtClick = captureSettingsSnapshot();
        const beforeSaveSnapshot = window._savedModelSnapshot ? { ...window._savedModelSnapshot } : settingsAtClick;
        let previewInfo = currentModelInfo;
        const previewType = currentModelType;
        const previewSubType = currentLive3dSubType;
        const selectionGeneration = userModelSelectionGeneration;
        const displayGeneration = modelDisplaySwitchGeneration;
        const loadGeneration = live2dModelLoadGeneration;
        const isCurrentPreview = () => !isVrmUploadPreview()
            && currentModelType === previewType && currentModelInfo === previewInfo
            && currentLive3dSubType === previewSubType && userModelSelectionGeneration === selectionGeneration
            && modelDisplaySwitchGeneration === displayGeneration
            && (previewType !== 'live2d' || live2dPreviewStillCurrent(loadGeneration));

        savingInProgress = true;
        const wasSaveButtonDisabled = savePositionBtn.disabled;
        savePositionBtn.disabled = true;
        try {
            // Saving another type would replace the staged link. Confirm before
            // sending even the first write, so cancelling can resume that draft.
            if (window.wardrobeHasForeignDraft?.(previewType) &&
                (!await window.confirmWardrobeDiscard() || !isCurrentPreview())) return;
            // Resolve once, before writing either preferences or the model.
            let checkedName;
            const saveTarget = { isCurrentPreview };
            if (!retry && window.wardrobeCheckSaveTarget) {
                checkedName = await getCharacterName();
                if (!isCurrentPreview() || !await window.wardrobeCheckSaveTarget(checkedName, saveTarget) || !isCurrentPreview()) return;
            }
            let positionSuccess = false;
            if (retry) {
                // A failed load can leave no runtime model or selected option.
                // Do not read transforms or submit the preview again.
                if (await getCharacterName() !== retry.name || currentReceipt() !== retry || !isCurrentPreview()) return;
                saveTarget.characterName = retry.name;
            } else if (previewType === 'live2d') {
                if (!previewInfo || !live2dModel) {
                    const message = !previewInfo ? t('live2d.pleaseSelectModel', '请先选择模型')
                        : t('live2d.pleaseLoadModel', '请先加载模型');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 2600, 'warning');
                    return;
                }
                // 点击时就查询绑定目标，按模型路径保存的位置无需等待角色接口。
                const path = live2DPreferencePath(previewInfo);
                const position = { x: live2dModel.x, y: live2dModel.y };
                const scale = { x: live2dModel.scale.x, y: live2dModel.scale.y };
                const characterLookup = checkedName ?? getCharacterName();
                // Cross-card binding must not copy the source preview transform.
                const skipPosition = linkedTarget != null && !window._modelManagerLocalLink && linkedTarget === await characterLookup;
                if (!skipPosition) {
                    positionSuccess = await window.live2dManager.saveUserPreferences(path, position, scale);
                }
                if (positionSuccess) recordModelManagerSave(null, path);
                if (!skipPosition) saveTarget.positionPath = path;
                const characterName = await characterLookup;
                if (positionSuccess && characterName?.trim()) recordModelManagerSave(characterName);
                // 缺少角色时保留空目标，不能用旧缓存绑定或通知。
                if (isCurrentPreview() && characterName?.trim()) {
                    if (window._modelManagerCharacterName && window._modelManagerCharacterName !== characterName) {
                        window._modelManagerParameterEditedSinceSave = false;
                        window._modelManagerParameterSaveNoticeShown = false;
                    }
                    window._modelManagerCharacterName = characterName;
                    rememberModelManagerCharacterNameFallback(characterName);
                }
                saveTarget.characterName = characterName;
            } else {
                // Resolve once before capturing the card-face prompt context.
                saveTarget.characterName = checkedName ?? await getCharacterName();
            }
            const hasCharacterTarget = Boolean(saveTarget.characterName?.trim());
            const parameterEditedSinceSave = !retry && isCurrentPreview() && hasCharacterTarget
                && (window._modelManagerParameterEditedSinceSave === true
                    || await restorePendingParameterEditorSaveState(savePositionBtn, { currentModelInfo }));
            if (!isCurrentPreview()) {
                if (previewType === 'live2d') {
                    const message = positionSuccess
                        ? t('live2d.positionSavedModelFailed', '位置保存成功，模型设置保存失败!')
                        : t('live2d.saveFailedGeneral', '保存失败!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 3200, positionSuccess ? 'warning' : 'error');
                } else {
                    const message = t('live2d.saveFailedGeneral', '保存失败!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 3200, 'error');
                }
                return;
            }
            // Live3D模式下，即使模型未加载，只要有选择的模型就可以保存
            if (!retry && currentModelType === 'live3d') {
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
                    previewInfo = currentModelInfo;
                }
            } else if (!retry && !currentModelInfo) {
                const message = t('live2d.pleaseSelectModel', '请先选择模型');
                showStatus(message, 2000);
                showModelManagerToast(message, 2600, 'warning');
                return;
            }

            const saveContext = captureModelManagerSaveContext({
                modelType: currentModelType,
                live3dSubType: currentLive3dSubType,
                modelInfo: currentModelInfo,
                settingsSnapshot: settingsAtClick
            });
            const bindingOnly = linkedTarget === saveContext.characterName && !window._modelManagerLocalLink;
            const savingModelType = saveContext.modelType;
            const savingLive3dSubType = saveContext.live3dSubType;
            if (retry && (!bindingOnly || retry !== currentReceipt())) return;
            // A lost response does not authorize replaying a cross-card PUT.
            // Resume the local move only if this exact binding is already present.
            if (retry?.result.status === 'unconfirmed') {
                const matches = await verifyTransferDestination(retry).catch(() => null);
                if (currentReceipt() !== retry || !isCurrentPreview()) return;
                if (matches !== true) {
                    const warning = t('wardrobe.checkBinding', '无法确认目标绑定。请核对后重试，或重新选择模型再保存。');
                    showStatus(warning, 6500, 'warning');
                    showModelManagerToast(warning, 6500, 'warning');
                    return;
                }
                retry.result = { status: 'ok', details: retry.result.details };
                recordModelManagerSave(retry.name);
                notifyModelManagerCardSaved(retry.name);
            }

            const savingMessage = t('live2d.savingSettings', '正在保存设置...');
            showStatus(savingMessage);
            const savingStatusSeq = window._nekoModelManagerStatusSeq;
            const dismissSavingToast = showModelManagerToast(savingMessage, 0, 'loading');

            const modelSaveResult = retry ? retry.result
                : savingModelType === 'live2d'
                    ? await saveModelToCharacter(previewInfo.name, previewInfo.item_id, saveTarget)
                    : await saveModelToCharacter(previewInfo.path || previewInfo.name, null, saveTarget);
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

            if (!retry && modelSavedAtLeastPartially) recordModelManagerSave(modelSaveResult.details.characterName);
            if (!retry && hasCharacterTarget && (positionSuccess || modelSavedAtLeastPartially)) {
                notifyModelManagerCardSaved(window._modelManagerReloadCharacterName);
            }

            if (modelStatus === 'unconfirmed') {
                let message = modelMessage;
                if (bindingOnly && modelSaveResult.details.expectedBinding) {
                    if (isCurrentPreview()) rememberLinkedResult();
                    message = t('wardrobe.checkBinding', '无法确认目标绑定。请核对后重试，或重新选择模型再保存。');
                } else if (savingModelType === 'live2d') {
                    message = positionSuccess
                        ? t('live2d.positionSavedModelUnconfirmed', '位置已保存。模型绑定结果未确认，请核对后再试。')
                        : `${modelMessage} ${positionSaveFailedSuffix}`;
                }
                showStatus(message, 4000);
                showModelManagerToast(message, 4000, 'warning');
                const target = modelSaveResult.details.reloadTarget;
                if (target && target.characterName !== window._modelManagerReloadCharacterName && isModelManagerPopupWindow()) {
                    pendingModelReload = target;
                    void resolvePendingModelReload();
                }
                return;
            }

            if (modelStatus === 'ok' && modelSaveResult.details?.submittedSettings) {
                saveContext.settingsSnapshot = modelSaveResult.details.submittedSettings;
            }
            const saveContextStillCurrent = isModelManagerSaveContextCurrent(saveContext, {
                modelType: currentModelType,
                live3dSubType: currentLive3dSubType,
                modelInfo: currentModelInfo,
                settingsSnapshot: captureSettingsSnapshot()
            }) && isCurrentPreview();
            if (bindingOnly) {
                if (modelStatus === 'ok' && !saveContextStillCurrent) {
                    // The saved request belongs to the previous preview.
                    dismissSavingToast?.();
                    if (window._nekoModelManagerStatusSeq === savingStatusSeq) {
                        const model = currentModelInfo?.name;
                        showStatus(model ? t('live2d.currentModel', `当前模型: ${model}`, {model}) : '');
                    }
                    return;
                }
                if (modelStatus !== 'ok') {
                    const message = modelMessage || t('live2d.saveFailedGeneral', '保存失败!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 2600, 'error');
                }
            } else if (savingModelType === 'pngtuber') {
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
                } else if (modelStatus === 'partial') {
                    showStatus(partialMessage, 3000);
                    showModelManagerToast(partialMessage, 3200, 'warning');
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
                    if (isCurrentPreview()) {
                        window._savedModelSnapshot = { ...saveContext.settingsSnapshot };
                        window.hasUnsavedChanges = !saveContextStillCurrent;
                    }
                } else if (modelStatus === 'partial') {
                    showStatus(partialMessage, 3000);
                    showModelManagerToast(partialMessage, 3200, 'warning');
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
                } else if (positionSuccess && modelStatus === 'partial') {
                    showStatus(modelMessage, 3000);
                    showModelManagerToast(partialMessage, 3200, 'warning');
                } else if (positionSuccess) {
                    const message = t('live2d.positionSavedModelFailed', '位置保存成功，模型设置保存失败!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 3200, 'warning');
                } else if (modelStatus === 'partial') {
                    showStatus(modelPartialAndPositionFailedMessage, 3000);
                    showModelManagerToast(modelPartialAndPositionFailedMessage, 3600, 'warning');
                } else if (modelSavedAtLeastPartially) {
                    const message = t('live2d.modelSavedPositionFailed', '模型设置保存成功，位置保存失败!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 3200, 'warning');
                    if (modelStatus === 'ok') {
                        if (saveContextStillCurrent) {
                            window._savedModelSnapshot = captureSettingsSnapshot();
                        }
                    }
                } else {
                    const message = modelMessage || t('live2d.saveFailedGeneral', '保存失败!');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 3200, 'error');
                }
            }

            const modelFullySaved = (bindingOnly || savingModelType === 'live3d' || savingModelType === 'pngtuber')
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
            function rememberLinkedResult() {
                // A new selection for the same owner can replace the binding
                // while cleanup for the earlier selection is still pending.
                const previous = linkedSaveReceipt?.name === saveContext.characterName
                    && linkedSaveReceipt.uid === linkedUid && linkedSaveReceipt.type === saveContext.modelType
                    ? linkedSaveReceipt : null;
                linkedSaveReceipt = {
                    name: saveContext.characterName, uid: linkedUid, type: saveContext.modelType,
                    selection: selectionGeneration, result: modelSaveResult, transferComplete: false,
                    groupSaved: !!previous?.groupSaved, cleanup: previous?.cleanup
                };
                return linkedSaveReceipt;
            }
            if (modelSavedAtLeastPartially && saveContextStillCurrent) {
                const transferResult = {};
                if (bindingOnly && modelFullySaved) {
                    const receipt = retry || rememberLinkedResult();
                    if (!restoreOnly) {
                        // Even the first response may arrive after a deletion or rebind.
                        // Keep the receipt so a failed read can resume without another PUT.
                        const valid = await verifyTransferDestination(receipt).catch(() => null);
                        if (currentReceipt() !== receipt || !isCurrentPreview()) {
                            dismissSavingToast?.();
                            return;
                        }
                        if (valid !== true) {
                            window.hasUnsavedChanges = true;
                            window._savedModelSnapshot = null;
                            if (shouldOfferCardFace) markModelChangedForCardFacePrompt();
                            const message = valid === 'missingUid'
                                ? t('wardrobe.missingUid', '无法读取目标角色的 UID，已保留原分组。请刷新角色列表。')
                                : valid === false
                                    ? t('cloudsave.error.localCharacterChanged', '本地角色已变更，请刷新列表后重试。')
                                    : t('wardrobe.retry', '角色列表加载失败，请再次点击保存重试');
                            showStatus(message, 6500, 'warning');
                            showModelManagerToast(message, 6500, 'warning');
                            return;
                        }
                    }
                    if (!restoreOnly && window.commitWardrobeTransfer?.(receipt.name, receipt.uid, transferResult) === false) {
                        window.hasUnsavedChanges = true;
                        window._savedModelSnapshot = null;
                        if (shouldOfferCardFace) markModelChangedForCardFacePrompt();
                        const warning = transferResult.conflict
                            ? t('wardrobe.transferConflict', '分组已在其他窗口更改。草稿已保留，切换角色会放弃草稿。')
                            : [t('wardrobe.skins', '皮肤切换'), t('wardrobe.unsaved', '未保存'),
                                t('common.retry', '重试')].join(' · ');
                        const duration = transferResult.conflict ? 6500 : 4000;
                        showStatus(warning, duration);
                        showModelManagerToast(warning, duration, 'warning');
                        return;
                    }
                    linkedSaveReceipt.transferComplete = true;
                    linkedSaveReceipt.groupSaved ||= transferResult.groupSaved === true;
                    if (transferResult.finishSource) linkedSaveReceipt.cleanup = transferResult;
                }
                // Same-card links save the complete settings above. Publish their
                // local group only after success, without reloading over newer edits.
                if (window._modelManagerLocalLink && linkedTarget === saveContext.characterName && modelFullySaved) {
                    if (window.commitWardrobeTransfer?.(linkedTarget, linkedUid) === false) {
                        window.hasUnsavedChanges = true;
                        window._savedModelSnapshot = null;
                        const warning = t('wardrobe.transferConflict', '分组已更改，草稿已保留。');
                        showStatus(warning, 6500, 'warning');
                        showModelManagerToast(warning, 6500, 'warning');
                        return;
                    }
                    window._modelManagerLocalLink = false;
                    linkedTarget = linkedUid = linkedSaveReceipt = null;
                }
                if (!restoreOnly) await window.refreshWardrobeBindings?.({
                    afterSave:true, submission:bindingOnly ? null : modelSaveResult.details,
                    confirmed: !bindingOnly && saveTarget.confirmed
                });
                if (bindingOnly && modelFullySaved) {
                    const entry = modelSaveResult.details?.workshopEntry;
                    const savedControls = {};
                    if (!isCurrentPreview() || await loadCurrentCharacterModel(
                        modelSaveResult.details?.expectedBinding, linkedSaveReceipt.uid, savedControls
                    ) !== true
                        || (entry && window.live2dManager?._lastLoadedModelPath !== entry)) {
                        if (shouldOfferCardFace) markModelChangedForCardFacePrompt();
                        const sourceState = await linkedSaveReceipt.cleanup?.checkSource?.();
                        let warning = linkedSaveReceipt.groupSaved
                            ? t('wardrobe.groupSavedPreviewFailed', '皮肤分组已保存，但角色预览恢复失败。请先核对模型绑定。')
                            : t('live2d.loadCurrentModelFailed', '加载当前角色模型失败');
                        if (sourceState === 'retained') {
                            warning = t('wardrobe.sourceRestored', '目标角色已不存在，皮肤分组仍保留在原角色中。');
                        } else if (sourceState === 'conflict') {
                            warning = t('wardrobe.sourceRecoveryFailed', '目标角色已不存在，无法确认原分组。请检查原角色的衣橱。');
                        }
                        showStatus(warning, 0, 'warning');
                        showModelManagerToast(warning, linkedSaveReceipt.groupSaved ? 6500 : 4000, 'warning');
                        return;
                    }
                    // Binding only restores the destination controls. Edits during
                    // either cleanup read have not been submitted to the server.
                    const restoredSettings = { ...captureSettingsSnapshot(), ...savedControls };
                    if (linkedSaveReceipt.cleanup) {
                        const receipt = linkedSaveReceipt;
                        const valid = await verifyTransferDestination(receipt).catch(() => null);
                        if (currentReceipt() !== receipt) return;
                        const cleanup = receipt.cleanup;
                        const finished = valid === true && cleanup.finishSource() &&
                            (!cleanup.verifyCleanup || await cleanup.verifyCleanup(() => verifyTransferDestination(receipt)));
                        // A new skin may inherit this receipt while the owner read is
                        // pending. Retire completed work without marking that skin saved.
                        if (finished && receipt.cleanup === cleanup) receipt.cleanup = null;
                        if (currentReceipt() !== receipt) return;
                        if (!finished) {
                            window.hasUnsavedChanges = true;
                            window._savedModelSnapshot = null;
                            if (cleanup.reselectTarget) {
                                // Keep the link guard until explicit re-selection.
                                // wardrobeCanSave blocks the detached draft across all families.
                                linkedSaveReceipt = null;
                                const warning = t('wardrobe.transferConflict', '分组已更改，草稿已保留。')
                                    + ' ' + t('wardrobe.unlinked', '未绑定 · 关联角色卡');
                                showStatus(warning, 0, 'warning');
                                showModelManagerToast(warning, 6500, 'warning');
                                return;
                            }
                            if (cleanup.retryTransfer) {
                                receipt.transferComplete = false;
                                receipt.cleanup = null;
                            }
                            const warning = cleanup.restoreSource
                                ? t('wardrobe.sourceRollbackPending', '原分组未能恢复。请检查存储空间和分组冲突，在关闭窗口前重试保存。')
                                : t('wardrobe.sourceCleanupPending', '原分组尚未清理。请检查两边的分组后重试。');
                            showStatus(warning, 0, 'warning');
                            showModelManagerToast(warning, 6500, 'warning');
                            return;
                        }
                    }
                    window._savedModelSnapshot = restoredSettings;
                    window.hasUnsavedChanges = !snapshotsEqual(restoredSettings, captureSettingsSnapshot());
                    linkedTarget = null;
                    linkedUid = null;
                    linkedSaveReceipt = null;
                    // A Workshop catalog row and its verified loaded entry can have different keys.
                    if (entry) saveContext.modelKey = currentModelInfo.path || currentModelInfo.url || currentModelInfo.name;
                    saveContext.settingsSnapshot = window._savedModelSnapshot;
                    const message = window.hasUnsavedChanges
                        ? t('wardrobe.unsaved', '未保存') : t('wardrobe.saved', '已保存');
                    showStatus(message, 2000);
                    showModelManagerToast(message, 2600, window.hasUnsavedChanges ? 'warning' : 'success');
                }
            }
            // Slider edits during the request stay dirty, but the previous
            // submission is now the baseline for the next overwrite check.
            if (!saveContextStillCurrent && modelFullySaved && !bindingOnly && !restoreOnly &&
                !linkedTarget && isCurrentPreview() && window._modelManagerCharacterName === saveContext.characterName) {
                await window.refreshWardrobeBindings?.({
                    afterSave:true, submission:modelSaveResult.details, confirmed:saveTarget.confirmed
                });
            }
            if (modelFullySaved && saveContextStillCurrent) {
                await clearPendingParameterEditorSaveState();
            }
            if (shouldOfferCardFace) {
                const savedLive3dSubType = modelSaveResult?.details?.effectiveLive3dSubType || savingLive3dSubType;
                offerCardFaceAfterModelSave({
                    currentModelType: savingModelType,
                    currentLive3dSubType: savedLive3dSubType,
                    saveContext,
                    expectedCharacterUid: modelSaveResult?.details?.expectedCharacterUid,
                    isCurrentPreview: savingModelType === 'live3d' && savedLive3dSubType !== 'mmd'
                        ? () => !isVrmUploadPreview() : undefined,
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
            // Keep retry reachable even when loadModel disabled the runtime controls.
            savePositionBtn.disabled = currentReceipt()?.transferComplete ? false : wasSaveButtonDisabled;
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
        // An embedded form may still own unsaved fields or a temporary profile.
        if (window.resumeWardrobeCards?.()) return false;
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
        if (window.hasUnsavedChanges || window.hasWardrobeEditorDrafts?.()) {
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
            window._modelManagerDraftExitConfirmed = Boolean(window.hasWardrobeEditorDrafts?.());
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

        if (isModelManagerPopupWindow()) {
            if (pendingModelReload) await resolvePendingModelReload();
            if (window._modelManagerReloadCharacterName?.trim()) {
                sendMessageToMainPage('reload_model', { lanlan_name: window._modelManagerReloadCharacterName });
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
            if (isModelManagerPopupWindow() && window._modelManagerReloadCharacterName) {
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
                    const uploadError = legacyModelUploadError(result);
                    showStatus(t('live2d.uploadMotionFailed', `上传失败: ${uploadError}`, { error: uploadError }), 3000);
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
                        await loadVRMAnimations(true);
                    } catch (error) {
                        console.error('重新加载VRM动作列表失败:', error);
                        showStatus(t('live2d.reloadVRMAnimationsFailed', '文件上传成功，但重新加载动作列表失败'), 3000);
                    }
                } else {
                    const uploadError = legacyModelUploadError(result);
                    showStatus(t('live2d.uploadVRMAnimationFailed', `上传失败: ${uploadError}`, { error: uploadError }), 3000);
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
                showStatus(t('live2d.mmdModel.selectFile', '请选择 .pmx、.pmd 或 .zip 文件'), 3000);
                mmdFileUpload.value = '';
                return;
            }

            showStatus(t('live2d.mmdModel.uploading', '正在上传MMD模型...'), 0);
            setControlsDisabled(true);
            try {
                const formData = new FormData();
                formData.append('file', file);
                const uploadUrl = isZip ? '/api/model/mmd/upload_zip' : '/api/model/mmd/upload';
                const response = await modelManagerMutationFetch(uploadUrl, {
                    method: 'POST',
                    body: formData
                });
                const result = await response.json();
                if (result.success) {
                    const uploadedName = result.filename || file.name;
                    showStatus(t('live2d.mmdModel.uploadSuccess', `MMD模型 ${uploadedName} 上传成功`, { name: uploadedName }), 2000);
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
                showStatus(t('live2d.uploadError', `上传失败: ${error.message}`, { error: error.message }), 3000);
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

            const uploadRevision = characterRevision;
            const uploadOwner = captureMmdEditOwner();
            const selectionAtUpload = mmdMotionSelection;
            isMmdAnimationUploading = true;
            if (uploadMmdAnimationBtn) uploadMmdAnimationBtn.disabled = true;
            showStatus(t('live2d.mmdAnimation.uploading', '正在上传VMD动画...'), 0);
            setControlsDisabled(true);
            try {
                const formData = new FormData();
                formData.append('file', file);
                const response = await modelManagerMutationFetch('/api/model/mmd/upload_animation', {
                    method: 'POST',
                    body: formData
                });
                const result = await response.json();
                if (result.success) {
                    const refreshed = await loadMMDAnimations({refreshIdle:true});

                    // Uploading adds an option without interrupting a manual preview
                    // or changing the selected motion while it is still loading.
                    if (refreshed === 'ready' && characterRevision === uploadRevision &&
                        mmdAnimationSelect && mmdMotionSelection === selectionAtUpload &&
                        !isMmdAnimationPlaying && !pendingMmdPreview?.()) {
                        const newOption = findUploadedMMDAnimationOption(mmdAnimationSelect.options, result);
                        
                        if (newOption) {
                            mmdAnimationSelect.value = newOption.value;
                            mmdMotionSelection = {owner:uploadOwner, value:newOption.value};
                            window.hasUnsavedChanges = true;
                            // Selecting without a change event keeps the upload from auto-playing,
                            // so enable the play button here; it plays the selected value. Without
                            // a loaded model, playback cannot work; loading the model enables it.
                            if (playMmdAnimationBtn && window.mmdManager && window.mmdManager.currentModel) {
                                playMmdAnimationBtn.disabled = false;
                            }
                            updateMMDAnimationSelectButtonText();
                        }
                    }

                    showStatus(t('live2d.mmdAnimation.uploadSuccess', 'VMD动画 {{name}} 上传成功', { name: result.filename || file.name }), 2000);
                } else {
                    const uploadError = legacyModelUploadError(result);
                    showStatus(t('live2d.mmdAnimation.uploadFailed', `上传失败: ${uploadError}`, { error: uploadError }), 3000);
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
                    const uploadError = legacyModelUploadError(result);
                    showStatus(t('live2d.uploadExpressionFailed', `上传失败: ${uploadError}`, { error: uploadError }), 3000);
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

        setUploadStatusMessage(t('live2d.uploadingModel', '正在上传模型...'), null, 'live2d.uploadingModel');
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
                // 后端的 message 固定是中文，这里只取模型名
                setUploadStatusMessage(t('live2d.modelUploaded', `模型 ${result.model_name} 上传成功`, { name: result.model_name }), 'check-circle');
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
                setUploadStatusMessage(t('live2d.uploadFailed', 'Upload failed: {{error}}', { error: legacyModelUploadError(result) }), 'x-circle');
                setUploadStatusTone('error');
                setTimeout(() => {
                    uploadStatus.textContent = '';
                }, 5000);
            }
        } catch (error) {
            console.error('上传失败:', error);
            setUploadStatusMessage(t('live2d.uploadError', `上传失败: ${error.message}`, { error: error.message }), 'x-circle');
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

        setUploadStatusMessage(t('live2d.pngtuberUploading', '正在上传PNGTuber模型...'), null, 'live2d.pngtuberUploading');
        if (uploadStatus.dataset) uploadStatus.dataset.tone = 'info';
        uploadBtn.disabled = true;

        try {
            const formData = new FormData();
            for (const file of files) {
                formData.append('files', file, file.webkitRelativePath || file.name);
            }

            const response = await modelManagerMutationFetch('/api/model/pngtuber/upload_model', {
                method: 'POST',
                body: formData
            });
            const result = await response.json();

            if (result.success) {
                setUploadStatusMessage(t('live2d.pngtuberImportSuccess', 'PNGTuber model imported successfully.'), 'check-circle');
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
                setUploadStatusMessage(legacyModelUploadError(result), 'x-circle');
                if (uploadStatus.dataset) uploadStatus.dataset.tone = 'error';
                setTimeout(() => { uploadStatus.textContent = ''; }, 5000);
            }
        } catch (error) {
            console.error('上传PNGTuber模型失败:', error);
            setUploadStatusMessage(t('live2d.uploadError', `上传失败: ${error.message}`, { error: error.message }), 'x-circle');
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
            showStatus(t('live2d.mmdModel.uploadingZip', '正在上传MMD模型包（ZIP）...'), 0);
            setControlsDisabled(true);
            try {
                const formData = new FormData();
                formData.append('file', zipFile);
                const response = await modelManagerMutationFetch('/api/model/mmd/upload_zip', {
                    method: 'POST',
                    body: formData
                });
                const result = await response.json();
                if (result.success) {
                    // 后端的 message 固定是中文，这里只取模型名
                    const uploadedName = result.model_name || zipFile.name;
                    showStatus(t('live2d.mmdModel.uploadSuccess', `MMD模型 ${uploadedName} 上传成功`, { name: uploadedName }), 3000);
                    await loadLive3DModels();
                } else {
                    showStatus(t('live2d.uploadFailed', 'Upload failed: {{error}}', { error: legacyModelUploadError(result) }), 3000);
                }
            } catch (error) {
                console.error('上传MMD ZIP包失败:', error);
                showStatus(t('live2d.uploadError', `上传失败: ${error.message}`, { error: error.message }), 3000);
            } finally {
                setControlsDisabled(false);
                vrmFileUpload.value = '';
            }
            return;
        }

        // 检查文件类型（VRM）
        const vrmFile = files.find(f => f.name.toLowerCase().endsWith('.vrm'));
        if (!vrmFile) {
            setUploadStatusMessage(t('live2d.uploadVRMFailed', '请选择 .vrm 或 .zip 文件', { error: '请选择 .vrm 或 .zip 文件' }), 'x-circle');
            setUploadStatusTone('error');
            setTimeout(() => {
                uploadStatus.textContent = '';
            }, 3000);
            vrmFileUpload.value = '';
            return;
        }

        setUploadStatusMessage(t('live2d.uploadingVRMModel', '正在上传VRM模型...'), null, 'live2d.uploadingVRMModel');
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
                setUploadStatusMessage(t('live2d.modelUploaded', `模型 ${result.model_name} 上传成功`, { name: result.model_name }), 'check-circle');
                setUploadStatusTone('success');

                // 【新增】在上传成功后，先检测并修正模型朝向，然后再添加到列表

                if (result.model_path && window.VRMOrientationDetector && window.vrmManager) {
                    try {
                        setUploadStatusMessage(t('live2d.vrmUpload.detectingOrientation', '正在检测并修正模型朝向...'), null, 'live2d.vrmUpload.detectingOrientation');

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
                            setUploadStatusMessage(t('live2d.vrmUpload.orientationDetectionFailed', '朝向检测失败，但模型已上传'), 'warning');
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
                setUploadStatusMessage(t('live2d.uploadVRMFailed', 'Upload failed: {{error}}', { error: legacyModelUploadError(result) }), 'x-circle');
                setUploadStatusTone('error');
                setTimeout(() => {
                    uploadStatus.textContent = '';
                }, 5000);
            }
        } catch (error) {
            console.error('上传失败:', error);
            setUploadStatusMessage(t('live2d.uploadVRMError', `上传失败: ${error.message}`, { error: error.message }), 'x-circle');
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

    function showUserModelListMessage(key, fallback) {
        const message = document.createElement('div');
        message.className = 'empty-message';
        setModelManagerLocalizedText(message, key, fallback);
        userModelList.innerHTML = '';
        userModelList.appendChild(message);
    }

    async function loadUserModels(generation = deleteModelModalGeneration) {
        const isCurrent = () => generation === deleteModelModalGeneration && deleteModelModal?.classList.contains('show');
        if (!isCurrent()) return;
        try {
            showUserModelListMessage('live2d.loadingModels', '加载中...');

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
                showUserModelListMessage('live2d.noUserModels', '暂无可删除的用户模型');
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
                    checkbox.setAttribute('data-i18n-title', 'live2d.cannotDeleteBoundModel');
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
                    setModelManagerLocalizedText(boundBadge, 'live2d.modelInUse', '使用中');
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
            showUserModelListMessage('live2d.loadModelsFailed', '加载模型失败');
        }
    }

    function updateConfirmDeleteButton() {
        if (confirmDeleteBtn) {
            confirmDeleteBtn.disabled = selectedDeleteModels.size === 0;
            const count = selectedDeleteModels.size || 0;
            setModelManagerLocalizedText(confirmDeleteBtn, 'live2d.deleteSelected', `删除选中 (${count})`, { count });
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
        setModelManagerLocalizedText(confirmDeleteBtn, 'live2d.deleting', '删除中...');

        let successCount = 0;
        let failCount = 0;
        let unconfirmedCount = 0;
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
                } else if (type === 'vrm') {
                    result = await RequestHelper.fetchJson(
                        '/api/model/vrm/model',
                        { method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url: key }) }
                    );
                } else if (type === 'mmd') {
                    result = await RequestHelper.fetchJson(
                        '/api/model/mmd/model',
                        { method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url: key }) }
                    );
                } else if (type === 'pngtuber') {
                    result = await RequestHelper.fetchJson(
                        '/api/model/pngtuber/model',
                        { method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ folder: key }) }
                    );
                }
                if (result && result.success) {
                    successCount++;
                } else {
                    console.error(`Failed to delete model ${modelId}:`, result && result.error);
                    if (result && result.error) lastErrorMessage = describeModelFileError(result);
                    failCount++;
                }
            } catch (error) {
                if (!error?.writeUnconfirmed) {
                    console.error(`Error deleting model ${modelId}:`, error);
                    lastErrorMessage = error && error.message ? String(error.message) : String(error);
                    failCount++;
                    continue;
                }
                unconfirmedCount++;
            }
            // 删除可能已经执行。只重读受影响的列表，不重发 DELETE。
            if (type === 'live2d') deletedLive2D = true;
            if (type === 'vrm' || type === 'mmd') deletedLive3D = true;
            if (type === 'pngtuber') deletedPNGTuber = true;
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
        const skippedMessage = [
            skippedBoundCount > 0 && t('live2d.deleteSkippedBound', '跳过 {{count}} 个正在使用的模型', { count: skippedBoundCount }),
            unconfirmedCount > 0 && t('live2d.deleteUnconfirmed', '有 {{count}} 项删除结果未确认，请先核对列表。', { count: unconfirmedCount })
        ].filter(Boolean).join(' ');
        const skippedPart = skippedMessage ? `，${skippedMessage}` : '';
        if (successCount > 0) {
            const successMessage = t('live2d.deleteSuccess', '成功删除 {{count}} 个模型', { count: successCount }) + (failCount > 0 ? `，${t('live2d.deleteFailed', '失败 {{count}} 个', { count: failCount })}` : '') + skippedPart;
            await showAlert(successMessage);
        } else if (failCount > 0) {
            const failedPart = t('live2d.deleteFailed', '失败 {{count}} 个', { count: failCount, reason: lastErrorMessage });
            const reasonPart = lastErrorMessage ? `：${lastErrorMessage}` : '';
            await showAlert(`${failedPart}${reasonPart}${skippedPart}`);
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
    deleteModalFocus.bindDeleteModalKeydown(() => [
        { modal: deleteModelModal, hide: hideDeleteModelModal },
        { modal: deleteMMDModelModal, hide: hideDeleteMMDModelModal },
        { modal: deleteMMDAnimationModal, hide: hideDeleteMMDAnimationModal },
    ]);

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
            character: window._modelManagerCharacterName,
            markPath: currentModelInfo.path,
            layout: wardrobeInitialLayout, model: live2dModel, name: currentModelInfo.name, path: live2DPreferencePath(currentModelInfo),
            mappingUrl: emotionMappingUrl(), queueMappingChange, workshop: workshopPreviewLoaded(),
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

    // 情感和常驻表情共用整份配置。同一地址的读、改、写必须一起排队，切换面板也不能中断。
    const mappingChanges = new Map();
    function queueMappingChange(mappingUrl, operation) {
        const previous = mappingChanges.get(mappingUrl) || Promise.resolve();
        const result = previous.then(operation);
        const release = () => {
            if (mappingChanges.get(mappingUrl) === tail) mappingChanges.delete(mappingUrl);
        };
        const tail = result.then(release, release);
        mappingChanges.set(mappingUrl, tail);
        return result;
    }

    function changePersistentExpressions(loadGeneration, change) {
        const mappingUrl = emotionMappingUrl();     // 排队时可能换了模型，地址以点的那一刻为准
        return queueMappingChange(mappingUrl, async () => {
            if (!live2dPreviewStillCurrent(loadGeneration)) return null;
            const data = await RequestHelper.fetchJson(mappingUrl);
            const config = live2dPreviewStillCurrent(loadGeneration) ? change(data) : null;
            return config && savePersistentExpressions(mappingUrl, config);
        });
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
        const previousPreview = window._currentExpressionPreviewToken;
        const finishEdit = beginPersistentEdit(loadGeneration);

        try {
            const saveData = await changePersistentExpressions(loadGeneration, data => {
                if (!data?.success || !data.config) {
                    showStatus(t('live2d.persistentExpressionAddFailed', '添加常驻表情失败'), 2000);
                    return null;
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
                    return null;
                }

                // 添加到常驻表情列表
                currentConfig.expressions['常驻'].push(selectedFile);
                return currentConfig;
            });
            if (!saveData || !live2dPreviewStillCurrent(loadGeneration)) return;
            if (saveData.success) {
                showStatus(t('live2d.persistentExpressionAdded', '常驻表情已添加'), 2000);
                await loadPersistentExpressions();
                if (!live2dPreviewStillCurrent(loadGeneration)) return;
                persistentSelect.value = '';
                await applyPersistentEdit(loadGeneration, previousPreview);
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
            finishEdit();
            if (live2dPreviewStillCurrent(loadGeneration)) persistentSelect.disabled = false;
        }
    });

    function savePersistentExpressions(mappingUrl, config) {
        return RequestHelper.fetchJson(mappingUrl, {
            send: modelManagerMutationFetch,
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(config)
        });
    }

    // 删除常驻表情
    window.removePersistentExpression = async function (file) {
        if (!currentModelInfo || !live2dModel) return;
        const loadGeneration = live2dModelLoadGeneration;
        const previousPreview = window._currentExpressionPreviewToken;
        const finishEdit = beginPersistentEdit(loadGeneration);

        try {
            const saveData = await changePersistentExpressions(loadGeneration, data => {
                const currentConfig = data?.success ? data.config : null;
                const files = currentConfig?.expressions?.['常驻'];
                const index = files ? files.indexOf(file) : -1;
                if (index < 0) return null;
                files.splice(index, 1);
                return currentConfig;
            });
            if (!saveData || !live2dPreviewStillCurrent(loadGeneration)) return;
            if (saveData.success) {
                showStatus(t('live2d.persistentExpressionRemoved', '常驻表情已删除'), 2000);
                await loadPersistentExpressions();
                if (!live2dPreviewStillCurrent(loadGeneration)) return;
                await applyPersistentEdit(loadGeneration, previousPreview);
            } else {
                showStatus(t('live2d.persistentExpressionRemoveFailed', '删除常驻表情失败'), 2000);
            }
        } catch (e) {
            console.error('删除常驻表情失败:', e);
            if (live2dPreviewStillCurrent(loadGeneration)) {
                showStatus(t('live2d.persistentExpressionRemoveFailed', '删除常驻表情失败'), 2000);
            }
        } finally {
            finishEdit();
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
            // Even with no files, allow explicitly clearing an incompatible saved idle.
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
        const active = avatar.live3d_sub_type || config?.live3d_sub_type;
        return (active === 'mmd' ? ['mmd','vrm'] : ['vrm','mmd']).map(key => {
            if (!path(key)) return null;
            return key === 'mmd' ? ModelPathHelper.findMmdOption(vrmModelSelect.options, path(key))
                : ModelPathHelper.findVrmOption(vrmModelSelect.options, path(key));
        });
    };
    window.addEventListener('wardrobe:error', event => showModelManagerToast(event.detail, 2600, 'error'));
    window.wardrobeRollbackPending = () => !!linkedSaveReceipt?.cleanup?.restoreSource;
    window.wardrobeSaving = () => savingInProgress || characterLoading || (currentModelType === 'live3d' && Boolean(vrmSelectionLoad));
    window.confirmWardrobeOverwrite = () => showConfirm(
        t('wardrobe.bindingChanged', '角色卡的外形设置已变更。确定用当前预览覆盖吗？'),
        t('dialogs.confirm', '确认'), { danger:true });
    window.confirmWardrobeDiscard = () => showConfirm(
        t('dialogs.unsavedChanges', '您有未保存的设置，确定要离开吗？'),
        t('dialogs.confirmLeave', '确认离开'), { danger: true });
    window.previewWardrobeCharacter = async function (name, keepPreview = false, uid = null, {deferLink = false} = {}) {
        if (savingInProgress || characterLoading) return false;
        const cleanup = linkedSaveReceipt?.cleanup;
        const recoveryPending = cleanup?.restoreSource && !await restoreWardrobeSource(cleanup);
        // Save can continue into the binding picker, but this preview was
        // requested before recovery. Keep the URL and linked owner unchanged.
        if (cleanup?.reselectTarget) {
            showModelManagerToast(t('wardrobe.transferConflict', '分组已更改，草稿已保留。')
                + ' ' + t('wardrobe.unlinked', '未绑定 · 关联角色卡'), 6500, 'warning');
            return false;
        }
        if (recoveryPending && !await showConfirm(
            t('wardrobe.sourceRollbackPending', '原分组未能恢复。请检查存储空间和分组冲突，在关闭窗口前重试保存。') + '\n' + t('dialogs.unsavedChanges', '您有未保存的设置，确定要离开吗？'),
            t('dialogs.confirmLeave', '确认离开'), { danger:true })) return false;
        if (keepPreview) {
            // Recovery may have refreshed the roster. Let the wardrobe check
            // the candidate before changing the URL, linked UID or receipt.
            const applyLink = () => beginWardrobePreview(name, true, uid);
            return deferLink ? applyLink : applyLink();
        }
        const dirty = window.hasUnsavedChanges && (!window._savedModelSnapshot ||
            window._modelManagerParameterEditedSinceSave || !snapshotsEqual(window._savedModelSnapshot, captureSettingsSnapshot()));
        if (dirty && !recoveryPending && !await window.confirmWardrobeDiscard()) return false;
        const {previous, link} = beginWardrobePreview(name, false, uid);
        characterLoading = true;
        try {
            const savedControls = {};
            if (await loadCurrentCharacterModel(null, uid, savedControls) !== true) {
                history.replaceState(history.state, '', previous.url);
                window._modelManagerCharacterName = previous.name;
                window._modelManagerLocalLink = previous.localLink;
                linkedTarget = previous.linkedTarget;
                linkedUid = previous.linkedUid;
                linkedSaveReceipt = previous.linkedSaveReceipt;
                rememberModelManagerCharacterNameFallback(previous.name);
                if (link) link.href = '/live2d_parameter_editor?lanlan_name=' + encodeURIComponent(previous.name);
                const restored = previous.name && await loadCurrentCharacterModel(null, previous.uid, null, previous);
                if (!restored && savePositionBtn) savePositionBtn.disabled = true;
                showStatus(previous.identityChanged
                    ? t('wardrobe.bindingChangedRetry', '角色已变更，请重新选择角色后再保存。')
                    : t('live2d.loadCurrentModelFailed', '加载当前角色模型失败'));
                return false;
            }
            window._modelManagerModelChangedSinceSave = false;
            window._savedModelSnapshot = { ...captureSettingsSnapshot(), ...savedControls };
        } finally {
            characterLoading = false;
        }
        return true;
    };

    function beginWardrobePreview(name, keepPreview, uid) {
        const url = new URL(location.href);
        url.searchParams.set('lanlan_name', name);
        if (keepPreview && name === window._modelManagerCharacterName) {
            // Keep this explicit link pinned even in a window opened without a name.
            history.replaceState(history.state, '', url);
            // A second confirmation on a cross-card preview still has the source controls.
            const owner = window._modelManagerLoadedOwner;
            window._modelManagerLocalLink = (!linkedTarget || window._modelManagerLocalLink === true)
                && owner?.name === name && owner.uid === uid;
            linkedTarget = name;
            linkedUid = uid;
            linkedSaveReceipt = null;
            markModelChangedForCardFacePrompt();
            return true;
        }
        if (window._modelManagerHasSaved && window._modelManagerCharacterName) {
            sendMessageToMainPage('reload_model', { lanlan_name: window._modelManagerCharacterName });
        }
        // An explicit link can still show the source controls. Otherwise the
        // loaded owner takes precedence over a roster refreshed after loading.
        const previousName = window._modelManagerCharacterName;
        const owner = window._modelManagerLoadedOwner;
        const previousUid = linkedTarget === previousName ? linkedUid
            : owner && owner.name === previousName ? owner.uid : window.wardrobeCardUid?.(previousName);
        const previous = { url: location.href, name: previousName, uid: previousUid || null,
            linkedTarget, linkedUid, linkedSaveReceipt, localLink: window._modelManagerLocalLink };
        window._modelManagerLocalLink = false;
        characterRevision++;
        linkedTarget = keepPreview ? name : null;
        linkedUid = keepPreview ? uid : null;
        linkedSaveReceipt = null;
        window.hasUnsavedChanges = false;
        history.replaceState(history.state, '', url);
        window._modelManagerCharacterName = name;
        window._modelManagerHasSaved = false;
        rememberModelManagerCharacterNameFallback(name);
        const link = document.getElementById('parameter-editor-btn');
        if (link) link.href = '/live2d_parameter_editor?lanlan_name=' + encodeURIComponent(name);
        if (keepPreview) {
            window._savedModelSnapshot = null;
            window.hasUnsavedChanges = true;
            markModelChangedForCardFacePrompt();
            return true;
        }
        return {previous, link};
    }

    // Match appearance assets, never placement. Runtime fills omitted states
    // from idle/talking, while the server may infer a sibling metadata file.
    function pngtuberBindingKey(config, metadata) {
        const path = value => String(value || '').trim().replace(/\\/g, '/');
        const idle = path(config?.idle_image);
        if (!idle) return null;
        const talking = path(config.talking_image) || idle;
        return JSON.stringify([
            idle, talking, path(config.drag_image) || idle, path(config.click_image) || talking,
            path(config.happy_image), path(config.sad_image), path(config.angry_image),
            path(config.surprised_image), path(metadata ?? (config.layered_metadata || config.metadata))
        ]);
    }

    function matchesLive2DBinding(live, expected, uid) {
        // The resolver explicitly returns null for a legacy character. Never
        // downgrade a known UID or accept an older response missing this field.
        return live?.success === true && live.catgirl_name === expected.characterName
            && live.character_uid === uid && live.model_type === 'live2d'
            && !!live.model_name && !live.model_info?.is_fallback && !!expected.path
            && live.model_info?.path === expected.path;
    }

    // A successful PUT is historical evidence. Before a destructive
    // local transfer, check the current owner and binding without loading a
    // preview, changing the picker, or replacing the staged wardrobe.
    async function verifyTransferDestination({ name, uid, type, result }) {
        const expected = result.details?.expectedBinding;
        if (!expected?.path || expected.characterName !== name || expected.modelType !== type) return false;
        const options = { cache: 'no-store' };
        if (type === 'live2d') {
            // Resolve identity and catalog path from one character snapshot.
            // A separate roster lookup can see a different owner of this name.
            const params = new URLSearchParams({ catgirl_name: name });
            const live = await RequestHelper.fetchJson('/api/characters/current_live2d_model?' + params, options);
            if (!live?.success) return null;
            if (live.character_uid === undefined || (uid && !live.character_uid && !live.model_info?.is_fallback)) {
                return 'missingUid';
            }
            return matchesLive2DBinding(live, expected, uid);
        }
        const data = await RequestHelper.fetchJson('/api/characters', options);
        const roster = data?.['猫娘'];
        if (!roster) return null;
        const card = Object.hasOwn(roster, name) && roster[name];
        if (!card) return false;
        const ownerUid = card._reserved?.character_uid || card.character_uid || null;
        if (uid && !ownerUid) return 'missingUid';
        if (ownerUid !== uid) return false;
        const avatar = card._reserved?.avatar;
        const active = avatar?.model_type || card.model_type;
        if ((active === 'vrm' ? 'live3d' : active) !== type) return false;
        if (type === 'live3d') {
            const subType = avatar?.live3d_sub_type || card.live3d_sub_type;
            const stored = avatar?.[subType]?.model_path || card[subType]?.model_path || card[subType];
            return subType === expected.subType && stored === expected.path;
        }
        if (type === 'pngtuber') {
            const stored = avatar?.pngtuber || card.pngtuber;
            const submitted = expected.pngtuber;
            const key = pngtuberBindingKey(submitted, expected.metadata);
            return !!key && pngtuberBindingKey(stored) === key;
        }
        return false;
    }

    // Test-speaking and clicks change the live image source. Probe each distinct
    // flat asset independently so interactions cannot abort an in-flight decode.
    function pngtuberAssetReady(src) {
        return new Promise(resolve => {
            const image = new Image();
            const finish = ok => {
                clearTimeout(timer);
                image.onload = image.onerror = null;
                resolve(ok);
            };
            const timer = setTimeout(() => finish(false), 10000);
            image.onerror = () => finish(false);
            image.onload = async () => {
                try {
                    await image.decode?.();
                    finish(image.naturalWidth > 0);
                } catch (_) {
                    finish(false);
                }
            };
            if (/^(?:https?:)?\/\//i.test(src)) image.crossOrigin = 'anonymous';
            image.src = src;
        });
    }

    async function pngtuberBindingReady(manager, stale) {
        const config = manager?.config;
        if (!config?.idle_image) return false;
        if (config.layered_metadata || config.metadata) return manager.isLayeredActive?.() === true;
        const image = manager.image;
        if (!image) return false;
        const sources = new Set([
            config.idle_image, config.talking_image, config.drag_image, config.click_image,
            config.happy_image, config.sad_image, config.angry_image, config.surprised_image
        ].filter(Boolean));
        const ready = await Promise.all(Array.from(sources, pngtuberAssetReady));
        if (!ready.every(Boolean)) return false;

        // setState skips an unchanged src, even if the reused preview failed to
        // load it. Follow the current state while waiting, without forcing idle.
        return new Promise(resolve => {
            const retried = new Set();
            const finish = ok => {
                clearTimeout(timer);
                image.removeEventListener('load', check);
                image.removeEventListener('error', check);
                resolve(ok);
            };
            const check = () => {
                if (stale() || window.pngtuberManager !== manager || manager.image !== image
                    || manager.config !== config) return finish(false);
                const src = image.getAttribute('src');
                if (!sources.has(src)) return finish(false);
                if (!image.complete) return;
                if (image.naturalWidth > 0) return finish(true);
                if (retried.has(src)) return finish(false);
                retried.add(src);
                image.src = src;
            };
            const timer = setTimeout(() => finish(false), 10000);
            image.addEventListener('load', check);
            image.addEventListener('error', check);
            check();
        });
    }

    async function loadCurrentCharacterModel(expectedBinding = null, expectedUid = expectedBinding ? linkedUid : undefined,
        savedControls = null, rollback = null) {
        try {
            window._modelManagerLoadedFallbackModel = false;
            // 自动加载链携带的手动选择世代号：本链的任何 await（取角色名、
            // /api/characters、切换链）期间用户手动选了模型，整条链都应让位——
            // 同模式选择不会触发 switchModelDisplay，切换链世代号拦不住它
            const selectionGenerationAtStart = userModelSelectionGeneration;
            // An unnamed window's active card can change during a failed switch.
            const characterName = rollback?.name ?? await getCharacterName();
            if (!characterName) {
                return;
            }

            // 获取角色配置（使用 RequestHelper 确保统一的错误处理和超时）
            const readOptions = { cache: 'no-store' };
            const charactersData = await RequestHelper.fetchJson('/api/characters', readOptions);
            const catgirlConfig = charactersData['猫娘']?.[characterName];

            if (!catgirlConfig) {
                if (rollback && charactersData['猫娘']) rollback.identityChanged = true;
                return;
            }
            const ownerUid = catgirlConfig._reserved?.character_uid || catgirlConfig.character_uid || null;
            if ((linkedTarget === characterName && linkedUid && ownerUid !== linkedUid) ||
                (expectedUid !== undefined && ownerUid !== expectedUid)) {
                if (rollback) rollback.identityChanged = true;
                return false;
            }
            // Pin all nested 3D reads to this card, including a legacy null UID.
            // On rollback an unnamed URL may already resolve to a different active card.
            // A missing settings service is recoverable, a different card is not.
            const restoreOwner = { name: characterName, uid: ownerUid, savedControls };

            // 手动选择世代号复查（在 catgirlConfig 提取之后）：用户已手动选过模型，
            // 自动加载链整体让位——但休眠 Live2D 绑定仍须记录。当前类型不是 live2d
            // 时，本链是唯一记录角色 _reserved.avatar.live2d 的路径，漏记会让之后
            // 切到 live2d 时 reloadSelectedLive2DModelAfterModeSwitch 读到全局单槽里
            // 跨角色的旧选择，用户再保存就把错误的 Live2D 绑定写进当前角色。
            // live2d 模式下不补记：让本链失效的那次手选已通过 rememberLive2DSelection
            // 写入同一全局槽，覆盖会造成「界面显示 B、记忆是 A」的错位。
            if (selectionGenerationAtStart !== userModelSelectionGeneration) {
                if (currentModelType !== 'live2d') {
                    rememberDormantLive2DModelFromCharacterConfig(catgirlConfig, characterName);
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
            rememberDormantLive2DModelFromCharacterConfig(catgirlConfig, characterName);

            // A link may release its binding-only guard only after restoring the
            // submitted model. Normal startup allows filename/default fallbacks.
            if (expectedBinding && (characterName !== expectedBinding.characterName
                || modelType !== expectedBinding.modelType || !expectedBinding.path)) return false;
            if (expectedBinding && modelType === 'live3d') {
                const { subType, path, value } = expectedBinding;
                const stored = catgirlConfig._reserved?.avatar?.[subType]?.model_path
                    || catgirlConfig[subType]?.model_path || catgirlConfig[subType];
                if (storedLive3dSubType !== subType || stored !== path) return false;

                const switched = await switchModelDisplay('live3d', subType, { restoreOwner });
                if (restoreOwner.changed) return false;
                const stillCurrent = () => selectionGenerationAtStart === userModelSelectionGeneration
                    && currentModelType === 'live3d' && currentLive3dSubType === subType;
                if (switched !== true || !stillCurrent() || !vrmModelSelect) return false;

                const matchesPath = value => typeof value === 'string'
                    && value.replace(/^https?:\/\/[^/]+(?=\/(?:user_vrm|user_mmd|static\/vrm|static\/mmd|workshop)\/)/, '') === path;
                // Rebuilding the select implicitly picks its first row. Clear it
                // on a miss so retry cannot submit that unrelated row.
                const index = Array.from(vrmModelSelect.options).findIndex(option =>
                    option.value && option.value === value && !option.disabled
                    && option.getAttribute('data-sub-type') === subType
                    && matchesPath(option.getAttribute('data-path') || option.value));
                vrmModelSelect.selectedIndex = index;
                updateVRMModelSelectButtonText();
                if (index < 0) return false;
                const loaded = await dispatchModelManagerChange(vrmModelSelect, { suppress: true, waitForLoad: true, restoreOwner });
                if (loaded !== true || !stillCurrent() || vrmModelSelect.value !== value
                    || currentModelInfo?.type !== subType
                    || !matchesPath(currentModelInfo.path)) return false;
                // VRMCore may retry the same filename under another root. The
                // catalog selection and currentModelInfo still describe the request.
                if (subType === 'vrm' && vrmManager?.currentModel?.url !== value) return false;
                InitializationTouchSet(catgirlConfig);
                window._modelManagerLoadedOwner = {name:characterName, uid:ownerUid};
                return true;
            }

            if (modelType === 'pngtuber' && expectedBinding) {
                const submitted = expectedBinding.pngtuber;
                const key = pngtuberBindingKey(submitted, expectedBinding.metadata);
                if (!hasValidPNGTuber || !key || pngtuberBindingKey(pngtuberConfig) !== key) return false;

                // Ordinary startup may pick a remembered model or match just one
                // image. A linked reload must never preview that fallback.
                const stale = () => selectionGenerationAtStart !== userModelSelectionGeneration;
                const switched = await switchModelDisplay('pngtuber', '', {
                    deferPNGTuberPreview: true, isStale: stale
                });
                if (switched !== true || stale() || currentModelType !== 'pngtuber' || !modelSelect) return false;
                const catalogKey = pngtuberBindingKey(submitted);
                const index = Array.from(modelSelect.options).findIndex(option => {
                    if (!option.value || option.disabled || option.dataset.modelType !== 'pngtuber'
                        || option.dataset.optionalUnavailable === 'true') return false;
                    try {
                        return pngtuberBindingKey(JSON.parse(option.getAttribute('data-pngtuber'))) === catalogKey;
                    } catch (_) { return false; }
                });
                modelSelect.selectedIndex = index;
                updateLive2DModelSelectButtonText();
                if (index < 0) return false;
                const selected = modelSelect.options[index];
                const loaded = await loadSelectedPNGTuberOption(selected, {
                    markDirty: false, characterConfig: pngtuberConfig, deferSuccess: true
                });
                const manager = window.pngtuberManager;
                if (!loaded || stale() || pngtuberBindingKey(manager?.config) !== key
                    || !await pngtuberBindingReady(manager, stale)) return false;
                if (stale() || window.pngtuberManager !== manager
                    || currentModelType !== 'pngtuber' || currentModelInfo?.type !== 'pngtuber'
                    || modelSelect.options[modelSelect.selectedIndex] !== selected
                    || pngtuberBindingKey(currentModelInfo.pngtuber) !== key
                    || pngtuberBindingKey(manager.config) !== key) return false;
                reportWardrobePreview(selected, false);
                showStatus(t('live2d.pngtuberCharacterLoaded', '已加载角色 ' + characterName + ' 的 PNGTuber 模型', { name: characterName }), 2000);
                window._modelManagerLoadedOwner = {name:characterName, uid:ownerUid};
                return true;
            }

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
                    previewed = await loadSelectedPNGTuberOption(matchedOption, { markDirty: false, characterConfig: pngtuberConfig });
                } else {
                    previewed = await previewPNGTuberConfig(pngtuberConfig, {
                        name: characterName,
                        folder: pngtuberConfig.folder || pngtuberConfig.model_folder || '',
                        path: pngtuberConfig.idle_image,
                        url: pngtuberConfig.idle_image,
                    }, { markDirty: false });
                }
                // 预览失败或加载期间用户又切走时不再误报成功
                //（加载失败已有 previewPNGTuberConfig catch 分支的报错提示）。
                if (previewed && currentModelType === 'pngtuber') {
                    window._modelManagerLoadedOwner = {name:characterName, uid:ownerUid};
                    showStatus(t('live2d.pngtuberCharacterLoaded', `已加载角色 ${characterName} 的 PNGTuber 模型`, { name: characterName }), 2000);
                }
                return previewed && currentModelType === 'pngtuber';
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
                console.warn(`[模型管理] 角色 ${characterName} 的模型类型设置为 Live3D，但模型路径无效或未设置，自动修复为 Live2D:`, catgirlConfig.vrm);
                showStatus(t('live2d.autoFixModelType', `角色 ${characterName} 的模型类型配置不一致，已自动修复为 Live2D`, { name: characterName }), 3000);

                // 自动修复：将 model_type 改为 'live2d'（使用 RequestHelper）
                try {
                    const fixResult = await RequestHelper.fetchJson(
                        `/api/characters/catgirl/${encodeURIComponent(characterName)}`,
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
            await switchModelDisplay(modelType, live3dSubType, { restoreOwner });
            if (restoreOwner.changed) return false;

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
                        if (await dispatchModelManagerChange(vrmModelSelect, { suppress: true, waitForLoad: true, restoreOwner }) !== true) return false;
                    } else {
                        console.warn('[模型管理] 未找到匹配的 MMD 选项:', mmdPath);
                        if (await selectDefaultLive3DModel({ suppressChange: true, waitForLoad: true, restoreOwner }) !== true) return false;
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
                        console.warn(`[模型管理] 角色 ${characterName} 的 VRM 模型路径无效，尝试自动修复:`, catgirlConfig.vrm);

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
                                            `/api/characters/catgirl/l2d/${encodeURIComponent(characterName)}`,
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
                            console.warn(`[模型管理] 角色 ${characterName} 的 VRM 模型路径无效且无法自动修复:`, catgirlConfig.vrm);
                            showStatus(t('live2d.vrmModelPathInvalid', `角色 ${characterName} 的 VRM 模型路径无效，请手动选择模型`, { name: characterName }));
                            return;
                        }
                    }

                    // 在合并列表中查找匹配的 VRM 选项
                    const matchedOption = ModelPathHelper.findVrmOption(vrmModelSelect.options, vrmModelPath);

                    if (matchedOption) {
                        vrmModelSelect.value = matchedOption.value;
                        if (await dispatchModelManagerChange(vrmModelSelect, { suppress: true, waitForLoad: true, restoreOwner }) !== true) return false;
                    } else {
                        console.warn('[模型管理] 未找到匹配的 VRM 选项:', vrmModelPath, '，尝试加载默认模型');
                        if (await selectDefaultLive3DModel({ suppressChange: true, waitForLoad: true, restoreOwner }) !== true) return false;
                    }
                }
            } else if (modelType !== 'live2d') {
                // Live3D 但无有效路径 → 尝试加载内置默认模型
                console.warn(`[模型管理] 模型类型 ${modelType} 无有效路径，尝试加载默认模型`);
                if (await selectDefaultLive3DModel({ suppressChange: true, waitForLoad: true, restoreOwner }) !== true) return false;
            } else {
                // Live2D 模型
                if (currentModelType !== 'live2d'
                    || selectionGenerationAtStart !== userModelSelectionGeneration) return;
                // Let the backend resolve this character's saved workshop item and nested
                // model path. An explicit item_id would override the character binding.
                const params = new URLSearchParams({catgirl_name: characterName});
                const currentModelData = await RequestHelper.fetchJson('/api/characters/current_live2d_model?' + params, readOptions);
                if (currentModelType !== 'live2d'
                    || selectionGenerationAtStart !== userModelSelectionGeneration) return;

                if (!currentModelData.success) {
                    showStatus(currentModelData.error || t('live2d.loadCurrentModelFailed', '加载当前角色模型失败'));
                    return;
                }

                const { catgirl_name, model_name, model_info } = currentModelData;
                // The roster and resolver can straddle deletion and recreation under the same name.
                if (catgirl_name !== characterName || currentModelData.character_uid !== ownerUid) return false;
                if (expectedBinding && !matchesLive2DBinding(currentModelData, expectedBinding, expectedUid)) return false;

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
                    const loaded = await loadModel(model_name, model_info, model_info.item_id, {
                        idleConfig: catgirlConfig, waitForIdle: Boolean(expectedBinding)
                    });
                    if (!loaded || (expectedBinding
                        && window.live2dManager?._lastLoadedModelPath !== expectedBinding.path)) return false;
                    if (currentModelType !== 'live2d'
                        || selectionGenerationAtStart !== userModelSelectionGeneration) return;

                    showStatus(t('live2d.modelLoaded', `已加载角色 ${catgirl_name} 的模型: ${model_name}`, { name: catgirl_name, model: model_name }));
                } else {
                    // 如果角色没有设置模型，显示提示信息
                    showStatus(t('live2d.modelNotSet', `角色 ${catgirl_name} 未设置模型，请手动选择`, { name: catgirl_name }));
                }
            }
            if (selectionGenerationAtStart !== userModelSelectionGeneration) return false;
            InitializationTouchSet(catgirlConfig);
            window._modelManagerLoadedOwner = {name:characterName, uid:ownerUid};
            return true;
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

    characterLoading = false;
    window.dispatchEvent(new Event('wardrobe:controller-ready'));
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
            capture: async () => ({ character: await getCharacterName(),
                settings: captureSettingsSnapshot(), selection: userModelSelectionGeneration }),
            current: async (context, name) => {
                const character = await getCharacterName();
                return context && character === name && context.character === name
                    && !savingInProgress && !window.hasUnsavedChanges && !window.hasWardrobeEditorDrafts?.()
                    && !window._modelManagerParameterEditedSinceSave && !isModelManagerSettingsWaiting()
                    && context.selection === userModelSelectionGeneration
                    && snapshotsEqual(context.settings, captureSettingsSnapshot());
            },
            applied: (data, clean) => {
                // Market 已提交的结果即使与本地编辑交错也要保留；主界面仍只接收原有重载通知。
                if (data.phase === 'saved') notifyModelManagerCardSaved(data.character_name);
                // Use the established role-filtered notification, then the page's
                // original startup loader. No form fields or second save are sent.
                sendMessageToMainPage('reload_model', { lanlan_name: data.character_name });
                if (clean && !window.hasWardrobeEditorDrafts?.()) {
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
    const snapshotRevision = characterRevision;
    setTimeout(async () => {
        if (characterLoading || snapshotRevision !== characterRevision || window.hasUnsavedChanges) return;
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
      // 出错的原因可能就是翻译或写状态栏的脚本没加载，所以先直接写一遍，能翻译再换成译文
      const _failedText = `初始化失败: ${_fatalError.message}`;
      _s.removeAttribute('data-i18n');
      _s.removeAttribute('data-i18n-params');
      _s.textContent = _failedText;
      _s.title = _failedText;
      if (window.modelManagerText && window.writeModelManagerStatusText) {
        window.writeModelManagerStatusText(
          _s, window.modelManagerText('modelManager.initFailedStatus', _failedText, { error: _fatalError.message })
        );
      }
    }
  }
});

// 监听页面卸载事件，确保返回时主界面可见