/**
 * VRM 情感映射管理器 - JavaScript 模块
 */

(function() {
    'use strict';

    // DOM 元素
    const inlineFrame = window.frameElement?.id === 'salon-3d-emotion' ? window.frameElement : null;
    const getHost = () => inlineFrame ? window.parent : window.opener;
    if (inlineFrame) document.body.classList.add('emotion-inline');

    const modelSelect = document.getElementById('model-select');
    const modelSingleselect = document.getElementById('model-singleselect');
    const modelSingleselectHeader = modelSingleselect.querySelector('.singleselect-header');
    const modelSingleselectText = modelSingleselect.querySelector('.selected-text');
    const modelSingleselectOptions = modelSingleselect.querySelector('.singleselect-options');
    const emotionConfig = document.getElementById('emotion-config');
    const saveBtn = document.getElementById('save-btn');
    const resetBtn = document.getElementById('reset-btn');
    const statusMessage = document.getElementById('status-message');
    const previewButtons = document.getElementById('preview-buttons');
    const previewSection = previewButtons ? previewButtons.closest('.preview-section') : null;
    const emptyHint = document.querySelector('.emotion-empty-hint');
    const loadStatePanel = document.getElementById('emotion-load-state');
    const loadMessage = document.getElementById('emotion-load-message');
    const retryBtn = document.getElementById('retry-load-btn');
    const unavailableBindings = document.getElementById('unavailable-bindings');

    // 状态变量
    const emotions = ['neutral', 'happy', 'relaxed', 'sad', 'angry', 'surprised'];
    let currentModelInfo = null;
    let draft;
    const submittingDrafts = new WeakSet();
    let mappingRevision = 0;
    let modelListState = 'loading';
    let availableExpressions = [];
    let currentSelectionId = 0;
    let phase = 'idle';
    let capability = null;
    let operation = null;
    let saveController = null;
    let saveDeadline = null;
    let modelListController = null;
    let statusTimer = null;
    let statusMessageSource = null;
    let loadMessageSource = null;
    let previewTimer = null;
    let disposed = false;
    let retainedBindings = {};
    const LOAD_TIMEOUT_MS = 120000;

    function resolveLocalizedMessage(spec) {
        return typeof spec === 'function' ? spec() : (spec || '');
    }

    function createLocalizedError(formatMessage) {
        const error = new Error(resolveLocalizedMessage(formatMessage));
        error.formatMessage = formatMessage;
        return error;
    }

    function setState(state, message = '') {
        phase = state;
        const ready = state === 'ready';
        loadStatePanel.dataset.state = state;
        loadStatePanel.hidden = ready || state === 'idle';
        loadStatePanel.className = `status-message status-${state === 'failed' ? 'error' : 'info'}`;
        loadMessageSource = message || null;
        loadMessage.textContent = resolveLocalizedMessage(loadMessageSource);
        retryBtn.hidden = state !== 'failed';
        retryBtn.disabled = state === 'loading';
        emotionConfig.style.display = ready ? 'block' : 'none';
        if (previewSection) previewSection.hidden = !ready;
        if (previewButtons) previewButtons.querySelectorAll('button').forEach(el => { el.disabled = !ready; });
        emotionConfig.toggleAttribute('inert', !ready);
        emotionConfig.setAttribute('aria-disabled', String(!ready));
        emotionConfig.querySelectorAll('input, button').forEach(el => { el.disabled = !ready; });
        emotionConfig.querySelectorAll('.multiselect-header').forEach(el => {
            el.setAttribute('aria-disabled', String(!ready));
            el.tabIndex = ready ? 0 : -1;
        });
        syncMappingButtons();
    }

    function syncMappingButtons() {
        const disabled = phase !== 'ready' || draft?.saving;
        saveBtn.disabled = disabled || !!saveController;
        resetBtn.disabled = disabled;
    }

    inlineFrame?.addEventListener('vrm-save-finished', ({detail: {name, committed}}) => {
        if (disposed || currentModelInfo?.name !== name || !draft) return;
        // A replacement frame may have read the shared mapping before this commit.
        // Keep newer edits, and never reload the frame that submitted the save.
        if (committed && !submittingDrafts.has(draft) && !draft.read()) {
            mappingRevision++;
            if (phase === 'ready' && canOperate()) {
                void loadModelExpressions(name, currentModelInfo, ++currentSelectionId);
                return;
            }
        }
        syncMappingButtons();
    });

    function getSource() {
        try {
            return getHost() && !getHost().closed ? getHost().VRMEmotionSource : null;
        } catch (_) {
            return null;
        }
    }

    function canOperate() {
        if (disposed || phase !== 'ready' || !capability) return false;
        const source = getSource();
        if (!source || !source.isCurrent(capability)) {
            setState('failed', () => t('vrmEmotionManager.sourceChanged', '预览模型已改变或不可用，请重试加载所选模型'));
            return false;
        }
        return true;
    }

    function waitForNextCheck(signal) {
        return new Promise((resolve, reject) => {
            if (signal.aborted) { reject(signal.reason); return; }
            const cancel = () => { clearTimeout(timer); signal.removeEventListener('abort', cancel); reject(signal.reason); };
            const timer = setTimeout(() => { signal.removeEventListener('abort', cancel); resolve(); }, 250);
            signal.addEventListener('abort', cancel, { once: true });
        });
    }

    function cancelOperation(cancelSave = true) {
        if (operation) {
            clearTimeout(operation.deadline);
            operation.controller.abort();
            operation = null;
        }
        if (cancelSave) {
            saveController?.abort();
            saveController = null;
            clearTimeout(saveDeadline);
            saveDeadline = null;
        }
        clearTimeout(previewTimer);
        previewTimer = null;
    }

    // 下拉菜单位置计算辅助函数
    function computeDropdownPlacement(header, options, maxHeight = 250) {
        const viewportHeight = window.innerHeight;
        const headerRect = header.getBoundingClientRect();
        const optionsHeight = Math.min(options.scrollHeight, maxHeight);
        const gap = 8;
        const pageHeader = document.querySelector('.nk-page-header');
        const topBound = pageHeader ? Math.max(0, pageHeader.getBoundingClientRect().bottom) : 0;
        const spaceBelow = Math.max(0, viewportHeight - headerRect.bottom - gap);
        const spaceAbove = Math.max(0, headerRect.top - topBound - gap);
        
        let placement, maxHeightValue;
        
        if (spaceBelow >= optionsHeight) {
            placement = 'open-down';
            maxHeightValue = maxHeight;
        } else if (spaceAbove >= optionsHeight) {
            placement = 'open-up';
            maxHeightValue = maxHeight;
        } else if (spaceBelow > spaceAbove) {
            placement = 'open-down';
            maxHeightValue = Math.floor(spaceBelow);
        } else {
            placement = 'open-up';
            maxHeightValue = Math.floor(spaceAbove);
        }
        
        return { placement, maxHeight: maxHeightValue };
    }

    // 应用下拉菜单位置
    function applyDropdownDirection(container, header, options, maxHeight = 250) {
        const { placement, maxHeight: computedMaxHeight } = computeDropdownPlacement(header, options, maxHeight);
        
        container.classList.toggle('open-up', placement === 'open-up');
        container.classList.toggle('open-down', placement === 'open-down');
        options.style.maxHeight = `${computedMaxHeight}px`;
        
        requestAnimationFrame(() => {
            if (options.scrollHeight > options.clientHeight) {
                options.classList.add('has-scrollbar');
            } else {
                options.classList.remove('has-scrollbar');
            }
        });
    }

    // i18n 辅助函数
    function t(key, paramsOrFallback, fallback) {
        if (typeof i18next !== 'undefined' && i18next.isInitialized) {
            return i18next.t(key, paramsOrFallback);
        }
        // Fallback: 返回 fallback 或 key 的最后部分
        if (typeof paramsOrFallback === 'string') {
            return paramsOrFallback;
        }
        return fallback || key.split('.').pop();
    }

    // 标准 VRM 预设表情的本地化显示键映射（底层 value / data-expression / 保存配置保持原始键名）
    const VRM_EXPRESSION_LABEL_KEYS = {
        neutral: 'neutral',
        happy: 'happy',
        joy: 'joy',
        relaxed: 'relaxed',
        sad: 'sad',
        sorrow: 'sorrow',
        angry: 'angry',
        anger: 'anger',
        surprised: 'surprised',
        surprise: 'surprise',
        fun: 'fun',
        blink: 'blink',
        blinkleft: 'blinkLeft',
        blinkright: 'blinkRight',
        smile: 'smile',
        calm: 'calm',
        shock: 'shock',
        grief: 'grief',
        content: 'content',
    };

    function translateExpressionLabel(rawName) {
        if (typeof rawName !== 'string' || !rawName) return '';
        const canonicalKey = VRM_EXPRESSION_LABEL_KEYS[rawName.toLowerCase()];
        if (!canonicalKey) return rawName;
        const i18nKey = `vrmEmotionManager.expressionLabels.${canonicalKey}`;
        if (typeof i18next !== 'undefined' && i18next.isInitialized) {
            const translated = i18next.t(i18nKey, { defaultValue: '' });
            if (translated && translated !== i18nKey) {
                return translated;
            }
        }
        return rawName;
    }

    function buildExpressionLabelMap(rawNames) {
        const uniqueNames = [...new Set((rawNames || []).filter(name => typeof name === 'string' && name))];
        const baseGroups = new Map();
        uniqueNames.forEach(raw => {
            const base = translateExpressionLabel(raw);
            if (!baseGroups.has(base)) baseGroups.set(base, []);
            baseGroups.get(base).push(raw);
        });
        const labelMap = new Map();
        baseGroups.forEach((group, base) => {
            if (group.length === 1) {
                labelMap.set(group[0], base);
                return;
            }
            group.forEach(raw => {
                labelMap.set(raw, raw === base ? base : `${base} (${raw})`);
            });
        });
        let hasCollision = true;
        while (hasCollision) {
            hasCollision = false;
            const finalGroups = new Map();
            labelMap.forEach((label, raw) => {
                if (!finalGroups.has(label)) finalGroups.set(label, []);
                finalGroups.get(label).push(raw);
            });
            finalGroups.forEach(group => {
                if (group.length > 1) {
                    group.forEach(raw => {
                        if (labelMap.get(raw) !== raw) {
                            labelMap.set(raw, raw);
                            hasCollision = true;
                        }
                    });
                }
            });
        }
        return labelMap;
    }

    function getCurrentExpressionLabelMap() {
        const retainedNames = Object.values(retainedBindings).flat();
        return buildExpressionLabelMap([...availableExpressions, ...retainedNames]);
    }

    function formatExpressionLabel(rawName, labelMap = null) {
        if (typeof rawName !== 'string' || !rawName) return '';
        if (labelMap && labelMap.has(rawName)) {
            return labelMap.get(rawName);
        }
        return translateExpressionLabel(rawName);
    }

    function refreshPreviewButtonLabels(labelMap = getCurrentExpressionLabelMap()) {
        previewButtons.querySelectorAll('.preview-btn').forEach(btn => {
            const raw = btn.dataset.expression;
            if (!raw) return;
            const label = formatExpressionLabel(raw, labelMap);
            btn.textContent = label;
            if (label !== raw) btn.title = raw;
            else btn.removeAttribute('title');
        });
        const emptyPreview = previewButtons.querySelector('.preview-empty');
        if (emptyPreview) {
            emptyPreview.textContent = t('vrmEmotionManager.noExpressionsFound', '没有可用的表情');
        }
    }

    function refreshMultiselectLabels(labelMap = getCurrentExpressionLabelMap()) {
        document.querySelectorAll('.custom-multiselect').forEach(ms => {
            ms.querySelectorAll('.multiselect-item').forEach(item => {
                const cb = item.querySelector('input[type="checkbox"]');
                const span = item.querySelector('span');
                if (!cb || !span) return;
                const raw = cb.value;
                const label = formatExpressionLabel(raw, labelMap);
                span.textContent = label;
                cb.setAttribute('aria-label', label);
                if (label !== raw) item.title = raw;
                else item.removeAttribute('title');
            });
            updateMultiselectHeader(ms);
        });
    }

    function updateUnavailableBindingsNotice(labelMap = getCurrentExpressionLabelMap()) {
        const retained = Object.entries(retainedBindings).map(([emotion, names]) => {
            const emotionLabel = t(`vrmEmotionManager.emotions.${emotion}`, emotion);
            const exprLabels = names.map(name => formatExpressionLabel(name, labelMap));
            return `${emotionLabel}: ${exprLabels.join(', ')}`;
        });
        unavailableBindings.hidden = !retained.length;
        unavailableBindings.textContent = retained.length
            ? t('vrmEmotionManager.retainedBindings', '以下已有绑定在当前模型中不可配置，保留但不参与预览：') + ' ' + retained.join('; ')
            : '';
    }

    function getModelPlaceholderKey() {
        if (modelListState === 'empty') {
            return 'vrmEmotionManager.noModelsFound';
        }
        if (modelListState === 'error') {
            return 'vrmEmotionManager.loadModelListFailed';
        }
        if (modelListState === 'ready') {
            return 'vrmEmotionManager.pleaseSelectModel';
        }
        return 'common.loading';
    }

    function getModelPlaceholderText() {
        if (modelListState === 'empty') {
            return t('vrmEmotionManager.noModelsFound', '没有找到可用的VRM模型');
        }
        if (modelListState === 'error') {
            return t('vrmEmotionManager.loadModelListFailed', '加载模型列表失败');
        }
        if (modelListState === 'ready') {
            return t('vrmEmotionManager.pleaseSelectModel', '请选择模型');
        }
        return t('common.loading', '加载中...');
    }

    function syncModelSelectorPlaceholder() {
        const placeholderKey = getModelPlaceholderKey();
        const placeholder = getModelPlaceholderText();
        if (modelSelect.options.length > 0 && modelSelect.options[0].value === '') {
            modelSelect.options[0].setAttribute('data-i18n', placeholderKey);
            modelSelect.options[0].textContent = placeholder;
        }
        if (currentModelInfo) {
            modelSingleselectText.removeAttribute('data-i18n');
            modelSingleselectText.textContent = currentModelInfo.name;
        } else if (modelSelect.options.length > 0 && !modelSelect.value) {
            modelSingleselectText.setAttribute('data-i18n', placeholderKey);
            modelSingleselectText.textContent = placeholder;
        }
    }

    function syncEmptyHint() {
        if (emptyHint) {
            emptyHint.setAttribute('data-i18n', getModelPlaceholderKey());
            emptyHint.textContent = getModelPlaceholderText();
        }
    }

    function refreshLocalizedLabels() {
        syncModelSelectorPlaceholder();
        syncEmptyHint();
        const labelMap = getCurrentExpressionLabelMap();
        refreshPreviewButtonLabels(labelMap);
        refreshMultiselectLabels(labelMap);
        updateUnavailableBindingsNotice(labelMap);
        if (!loadStatePanel.hidden && loadMessageSource) {
            loadMessage.textContent = resolveLocalizedMessage(loadMessageSource);
        }
        if (statusMessageSource && statusMessage.style.display !== 'none') {
            statusMessage.textContent = resolveLocalizedMessage(statusMessageSource);
        }
    }

    // Default mood map (fallback)
    const defaultMoodMap = {
        'neutral': ['neutral'],
        'happy': ['happy', 'joy', 'fun', 'smile', 'joy_01'],
        'relaxed': ['relaxed', 'joy', 'fun', 'content'],
        'sad': ['sad', 'sorrow', 'grief'],
        'angry': ['angry', 'anger'],
        'surprised': ['surprised', 'surprise', 'shock', 'e', 'o']
    };

    // 显示状态消息
    function showStatus(message, type = 'info') {
        clearTimeout(statusTimer);
        statusMessageSource = message;
        statusMessage.textContent = resolveLocalizedMessage(message);
        statusMessage.className = `status-message status-${type}`;
        statusMessage.style.display = 'block';

        statusTimer = setTimeout(() => {
            statusTimer = null;
            statusMessageSource = null;
            statusMessage.style.display = 'none';
        }, 3000);
    }

    // 加载模型列表
    async function loadModelList() {
        modelListController?.abort();
        const controller = new AbortController();
        modelListController = controller;
        modelListState = 'loading';
        refreshLocalizedLabels();
        try {
            const response = await fetch('/api/model/vrm/models', { signal: controller.signal });
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}: ${response.statusText}`);
            }
            const data = await response.json();
            if (disposed || controller.signal.aborted) return;

            if (data.success && Array.isArray(data.models) && data.models.length > 0) {
                modelListState = 'ready';
                modelSelect.innerHTML = `<option value="">${t('vrmEmotionManager.pleaseSelectModel', '请选择模型')}</option>`;
                modelSingleselectOptions.innerHTML = '';

                // Mapping APIs share one identity per exact stem, including built-in/user copies.
                const mappingNames = new Set();
                const requested = inlineFrame?.dataset.path;
                const matches = model => model.path === requested || model.url === requested;
                if (requested) data.models.sort((a,b) => Number(matches(b)) - Number(matches(a)));
                data.models.forEach(model => {
                    if (mappingNames.has(model.name)) return;
                    mappingNames.add(model.name);
                    const option = document.createElement('option');
                    option.value = model.name;
                    option.dataset.info = JSON.stringify(model);
                    option.textContent = model.name;
                    modelSelect.appendChild(option);

                    const item = document.createElement('div');
                    item.className = 'singleselect-item';
                    item.setAttribute('role', 'option');
                    item.setAttribute('tabindex', '0');
                    item.setAttribute('aria-selected', 'false');
                    item.dataset.value = model.name;
                    item.dataset.info = JSON.stringify(model);
                    item.textContent = model.name;
                    item.addEventListener('click', () => selectModelFromDropdown(model.name, model));
                    item.addEventListener('keydown', (e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            selectModelFromDropdown(model.name, model);
                            modelSingleselect.classList.remove('active', 'open-up', 'open-down');
                            modelSingleselectHeader.setAttribute('aria-expanded', 'false');
                        }
                    });
                    modelSingleselectOptions.appendChild(item);
                });

                syncModelSelectorPlaceholder();
                syncEmptyHint();
                if (inlineFrame && !currentModelInfo) {
                    const {path, model} = inlineFrame.dataset;
                    const options = Array.from(modelSelect.options).filter(option => option.dataset.info);
                    const selected = options.find(option => {
                        const info = JSON.parse(option.dataset.info);
                        return path && (info.path === path || info.url === path);
                    }) || options.find(option => option.value === model);
                    if (selected) selectModelFromDropdown(selected.value, JSON.parse(selected.dataset.info));
                }
            } else {
                modelListState = 'empty';
                const emptyText = getModelPlaceholderText();
                modelSelect.innerHTML = `<option value="">${emptyText}</option>`;
                modelSingleselectOptions.innerHTML = '';
                syncModelSelectorPlaceholder();
                syncEmptyHint();
                showStatus(() => t('vrmEmotionManager.noModelsFound', '没有找到可用的VRM模型，请先上传模型'), 'warning');
            }
        } catch (error) {
            if (disposed || controller.signal.aborted) return;
            console.error('加载模型列表失败:', error);
            modelListState = 'error';
            const errorText = getModelPlaceholderText();
            modelSelect.innerHTML = `<option value="">${errorText}</option>`;
            modelSingleselectOptions.innerHTML = '';
            syncModelSelectorPlaceholder();
            syncEmptyHint();
            showStatus(() => t('vrmEmotionManager.loadModelListFailed', '加载模型列表失败') + ': ' + error.message, 'error');
        } finally {
            if (modelListController === controller) modelListController = null;
        }
    }

    // 从下拉框选择模型
    function selectModelFromDropdown(modelName, modelInfo) {
        currentSelectionId++;
        const selectionId = currentSelectionId;
        
        currentModelInfo = modelInfo;
        draft = inlineFrame?.emotionDraft?.('vrm', modelInfo);
        modelSelect.value = modelName;
        modelSingleselectText.removeAttribute('data-i18n');
        modelSingleselectText.textContent = modelName;
        modelSingleselect.classList.remove('active', 'open-up', 'open-down');
        modelSingleselectHeader.setAttribute('aria-expanded', 'false');
        
        modelSingleselectOptions.querySelectorAll('.singleselect-item').forEach(item => {
            const isSelected = item.dataset.value === modelName;
            item.classList.toggle('selected', isSelected);
            item.setAttribute('aria-selected', isSelected ? 'true' : 'false');
        });

        void loadModelExpressions(modelName, modelInfo, selectionId);
    }

    // 切换模型选择下拉框
    function toggleModelDropdown(event) {
        const wasActive = modelSingleselect.classList.contains('active');

        document.querySelectorAll('.custom-multiselect').forEach(ms => {
            ms.classList.remove('active', 'open-up', 'open-down');
            const h = ms.querySelector('.multiselect-header');
            if (h) h.setAttribute('aria-expanded', 'false');
        });

        if (wasActive) {
            modelSingleselect.classList.remove('active', 'open-up', 'open-down');
            modelSingleselectHeader.setAttribute('aria-expanded', 'false');
        } else {
            modelSingleselect.classList.add('active');
            modelSingleselectHeader.setAttribute('aria-expanded', 'true');
            
            // 检测下拉菜单是否超出视口，选择展开方向
            applyDropdownDirection(modelSingleselect, modelSingleselectHeader, modelSingleselectOptions, 250);
        }

        event.stopPropagation();
    }

    modelSingleselectHeader.addEventListener('click', toggleModelDropdown);
    modelSingleselectHeader.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            toggleModelDropdown(e);
        }
    });

    // Only the selected model's completed load can grant editing permission.
    async function loadModelExpressions(modelName, modelInfo, selectionId, force = false) {
        // A submitted save may already have committed. Keep its single bounded
        // request alive; its captured selection fences UI on late completion.
        cancelOperation(false);
        capability = null;
        availableExpressions = [];
        retainedBindings = {};
        unavailableBindings.hidden = true;
        previewButtons.replaceChildren();
        clearTimeout(statusTimer);
        statusTimer = null;
        statusMessageSource = null;
        statusMessage.style.display = 'none';
        setState('loading', () => t('vrmEmotionManager.waitingForModel', '正在加载所选模型，请稍候…'));
        const controller = new AbortController();
        const signal = controller.signal;
        const job = { controller, deadline: setTimeout(() => controller.abort(createLocalizedError(() =>
            t('vrmEmotionManager.loadTimeout', '加载超时，请重试；原配置未修改'))), LOAD_TIMEOUT_MS) };
        operation = job;
        try {
            let result;
            while (!signal.aborted) {
                const source = getSource();
                if (!source) throw createLocalizedError(() => t('vrmEmotionManager.sourceUnavailable', '请从模型管理窗口打开此页面，并保持该窗口开启'));
                result = source.request(modelInfo, force);
                force = false;
                if (result.state !== 'loading') break;
                await waitForNextCheck(signal);
            }
            if (signal.aborted) throw signal.reason;
            if (selectionId !== currentSelectionId || disposed) return false;
            if (result.state === 'failed') {
                if (result.error) throw new Error(result.error);
                const errorCode = result.errorCode || 'modelLoadFailed';
                const fallbackMsg = result.errorCode === 'recoveryBlocked'
                    ? '两次模型加载仍未结束，请等待完成或重新打开模型管理窗口后重试' : '所选模型未成功加载，请重试';
                throw createLocalizedError(() => t(`vrmEmotionManager.${errorCode}`, fallbackMsg));
            }
            if (result.state !== 'ready' || !Array.isArray(result.expressions)
                || new URL(result.modelUrl, window.location.href).href !== new URL(modelInfo.url, window.location.href).href) {
                throw createLocalizedError(() => t('vrmEmotionManager.sourceChanged', '预览模型已改变或不可用，请重试加载所选模型'));
            }
            const realExpressions = [...new Set(result.expressions.filter(name => typeof name === 'string' && name))];
            if (!realExpressions.length) {
                setState('empty', () => t('vrmEmotionManager.noConfigurableExpressions', '模型已加载，但没有可配置的表情'));
                return false;
            }
            capability = result;
            // neutral is a reset operation, added only after genuine configurable expressions exist.
            availableExpressions = [...new Set(['neutral', ...realExpressions])];
            populateSelects();
            populatePreviewButtons();
            await loadEmotionMapping(modelName, selectionId, signal);
            if (signal.aborted || selectionId !== currentSelectionId || disposed) return false;
            if (!getSource()?.isCurrent(capability)) throw createLocalizedError(() => t('vrmEmotionManager.sourceChanged', '预览模型已改变或不可用，请重试加载所选模型'));
            setState('ready');
            showStatus(() => t('vrmEmotionManager.expressionsLoadedFromModel', '已从当前模型加载表情列表'), 'success');
            return true;
        } catch (error) {
            if (selectionId !== currentSelectionId || disposed || operation !== job) return false;
            capability = null;
            setState(
                'failed',
                typeof error?.formatMessage === 'function'
                    ? error.formatMessage
                    : (error?.message || (() => t('vrmEmotionManager.modelLoadFailed', '所选模型未成功加载，请重试')))
            );
            return false;
        } finally {
            clearTimeout(job.deadline);
            if (operation === job) operation = null;
        }
    }

    // 填充预览按钮
    function populatePreviewButtons() {
        previewButtons.innerHTML = '';

        // 过滤掉口型和视线相关的表情
        const excludeKeywords = ['aa', 'ih', 'ou', 'ee', 'oh', 'look'];
        const filteredExpressions = availableExpressions.filter(name => {
            const lowerName = name.toLowerCase();
            return !excludeKeywords.some(keyword => lowerName.includes(keyword));
        });

        if (filteredExpressions.length === 0) {
            previewButtons.innerHTML = `<span class="preview-empty">${t('vrmEmotionManager.noExpressionsFound', '没有可用的表情')}</span>`;
            return;
        }

        const labelMap = getCurrentExpressionLabelMap();
        filteredExpressions.forEach(exprName => {
            const btn = document.createElement('button');
            const label = formatExpressionLabel(exprName, labelMap);
            btn.type = 'button';
            btn.className = 'preview-btn nk-btn nk-btn--tonal nk-btn--sm';
            btn.textContent = label;
            btn.dataset.expression = exprName;
            if (label !== exprName) btn.title = exprName;
            btn.setAttribute('aria-pressed', 'false');

            btn.addEventListener('click', () => {
                if (!canOperate() || !getSource().preview(capability, exprName)) return;
                // 移除其他按钮的playing状态
                document.querySelectorAll('.preview-btn').forEach(b => {
                    b.classList.remove('playing');
                    b.setAttribute('aria-pressed', 'false');
                    if (b !== btn && window.NekoUI && typeof window.NekoUI.cancelFlash === 'function') {
                        window.NekoUI.cancelFlash(b);
                    }
                });
                btn.classList.add('playing');
                btn.setAttribute('aria-pressed', 'true');
                if (window.NekoUI && typeof window.NekoUI.flash === 'function') {
                    window.NekoUI.flash(btn);
                }

                // 3秒后取消playing状态
                clearTimeout(previewTimer);
                previewTimer = setTimeout(() => {
                    previewTimer = null;
                    btn.classList.remove('playing');
                    btn.setAttribute('aria-pressed', 'false');
                    if (window.NekoUI && typeof window.NekoUI.cancelFlash === 'function') {
                        window.NekoUI.cancelFlash(btn);
                    }
                }, 3000);
            });

            previewButtons.appendChild(btn);
        });
    }

    // 切换下拉菜单
    function toggleDropdown(event) {
        if (!canOperate()) return;
        const multiselect = event.currentTarget.closest('.custom-multiselect');
        const header = multiselect.querySelector('.multiselect-header');
        const options = multiselect.querySelector('.multiselect-options');
        const wasActive = multiselect.classList.contains('active');

        // 关闭所有其他下拉菜单
        document.querySelectorAll('.custom-multiselect').forEach(ms => {
            ms.classList.remove('active', 'open-up', 'open-down');
            const h = ms.querySelector('.multiselect-header');
            if (h) h.setAttribute('aria-expanded', 'false');
        });
        modelSingleselect.classList.remove('active', 'open-up', 'open-down');
        modelSingleselectHeader.setAttribute('aria-expanded', 'false');

        if (!wasActive) {
            multiselect.classList.add('active');
            if (header) header.setAttribute('aria-expanded', 'true');
            
            // 检测下拉菜单是否超出视口，选择展开方向
            if (options) {
                applyDropdownDirection(multiselect, header, options, 250);
            }
        }

        event.stopPropagation();
    }

    // 点击外部关闭下拉菜单
    window.addEventListener('click', () => {
        document.querySelectorAll('.custom-multiselect').forEach(ms => {
            ms.classList.remove('active', 'open-up', 'open-down');
            const h = ms.querySelector('.multiselect-header');
            if (h) h.setAttribute('aria-expanded', 'false');
        });
        modelSingleselect.classList.remove('active', 'open-up', 'open-down');
        modelSingleselectHeader.setAttribute('aria-expanded', 'false');
    });

    // 更新头部显示
    function updateMultiselectHeader(multiselect) {
        const checkboxes = multiselect.querySelectorAll('input[type="checkbox"]:checked');
        const headerContainer = multiselect.querySelector('.selected-text');

        headerContainer.innerHTML = '';

        if (checkboxes.length === 0) {
            headerContainer.textContent = t('vrmEmotionManager.selectExpression', '选择表情');
        } else {
            checkboxes.forEach(cb => {
                const label = cb.closest('.multiselect-item').querySelector('span').textContent;
                const tag = document.createElement('span');
                tag.className = 'selected-tag';
                tag.textContent = label;
                if (label !== cb.value) tag.title = cb.value;
                headerContainer.appendChild(tag);
            });
        }
    }

    // 填充下拉菜单
    function populateSelects() {
        const labelMap = getCurrentExpressionLabelMap();
        emotions.forEach(emotion => {
            const expressionContainer = document.querySelector(`.emotion-expression-select[data-emotion="${emotion}"] .multiselect-options`);

            if (expressionContainer) {
                expressionContainer.innerHTML = '';
                expressionContainer.onclick = (e) => e.stopPropagation();

                availableExpressions.forEach(expression => {
                    const item = document.createElement('div');
                    const label = formatExpressionLabel(expression, labelMap);
                    item.className = 'multiselect-item';
                    item.setAttribute('role', 'option');
                    if (label !== expression) item.title = expression;

                    const checkbox = document.createElement('input');
                    checkbox.type = 'checkbox';
                    checkbox.value = expression;
                    checkbox.setAttribute('aria-label', label);

                    const pawmark = document.createElement('i');
                    pawmark.className = 'nk-pawmark';
                    pawmark.setAttribute('aria-hidden', 'true');

                    const span = document.createElement('span');
                    span.textContent = label;

                    item.appendChild(checkbox);
                    item.appendChild(pawmark);
                    item.appendChild(span);

                    const syncCheckboxFeedback = () => {
                        if (window.NekoUI) {
                            if (checkbox.checked && typeof window.NekoUI.flash === 'function') window.NekoUI.flash(pawmark);
                            else if (!checkbox.checked && typeof window.NekoUI.flashOff === 'function') window.NekoUI.flashOff(pawmark);
                        }
                        updateMultiselectHeader(expressionContainer.closest('.custom-multiselect'));
                        mappingRevision++;
                        draft?.write(collectMapping());
                    };

                    checkbox.addEventListener('change', () => {
                        if (!canOperate()) {
                            checkbox.checked = !checkbox.checked;
                            return;
                        }
                        syncCheckboxFeedback();
                    });

                    item.addEventListener('click', (e) => {
                        e.stopPropagation();
                        if (!canOperate()) return;
                        if (e.target.tagName === 'INPUT') return;
                        checkbox.checked = !checkbox.checked;
                        syncCheckboxFeedback();
                    });
                    expressionContainer.appendChild(item);
                });

                updateMultiselectHeader(expressionContainer.closest('.custom-multiselect'));

                const header = expressionContainer.closest('.custom-multiselect').querySelector('.multiselect-header');
                header.onclick = toggleDropdown;
                header.onkeydown = (e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        toggleDropdown(e);
                    }
                };
            }
        });
    }

    // 加载情感映射配置
    async function loadEmotionMapping(modelName, selectionId = currentSelectionId, signal = operation?.controller.signal) {
        const revision = mappingRevision;
        const draftAtStart = draft?.read();
        const response = await fetch(`/api/model/vrm/emotion_mapping/${encodeURIComponent(modelName)}`, { signal });
        if (!response.ok) {
            const status = response.status;
            throw createLocalizedError(() => t('vrmEmotionManager.configLoadFailed', '配置加载失败') + `: HTTP ${status}`);
        }
        const data = await response.json();
        if (disposed || signal?.aborted || selectionId !== currentSelectionId) return;
        if (!data.success) throw createLocalizedError(() => t('vrmEmotionManager.configLoadFailed', '配置加载失败'));
        const currentDraft = draft?.read();
        // A different path can commit the same mapping even without a draft here.
        if (!currentDraft && (draftAtStart || revision !== mappingRevision)) {
            return loadEmotionMapping(modelName, selectionId, signal);
        }
        retainedBindings = {};
        const config = currentDraft ?? data.config;
        // Default candidates absent from this model are not custom bindings to retain.
        if (!config || (!currentDraft && data.is_default)) {
            applyDefaultConfig();
            return;
        }
        emotions.forEach(emotion => {
            const expressionMS = document.querySelector(`.emotion-expression-select[data-emotion="${emotion}"]`);
            expressionMS.querySelectorAll('input').forEach(cb => { cb.checked = false; });
            const value = config[emotion];
            const names = (Array.isArray(value) ? value : value ? [value] : []).filter(name => typeof name === 'string');
            names.forEach(name => {
                const cb = expressionMS.querySelector(`input[value="${CSS.escape(name)}"]`);
                if (cb) cb.checked = true;
            });
            const missing = [...new Set(names.filter(name => !availableExpressions.includes(name)))];
            if (missing.length) retainedBindings[emotion] = missing;
            updateMultiselectHeader(expressionMS);
        });
        const labelMap = getCurrentExpressionLabelMap();
        if (Object.keys(retainedBindings).length > 0) {
            refreshPreviewButtonLabels(labelMap);
            refreshMultiselectLabels(labelMap);
        }
        updateUnavailableBindingsNotice(labelMap);
    }

    // 应用默认配置
    function applyDefaultConfig() {
        emotions.forEach(emotion => {
            const expressionMS = document.querySelector(`.emotion-expression-select[data-emotion="${emotion}"]`);

            if (expressionMS) {
                expressionMS.querySelectorAll('input').forEach(cb => { cb.checked = false; });

                const defaults = defaultMoodMap[emotion] || [];
                defaults.forEach(expr => {
                    const cb = expressionMS.querySelector(`input[value="${CSS.escape(expr)}"]`);
                    if (cb) cb.checked = true;
                });

                updateMultiselectHeader(expressionMS);
            }
        });
    }

    function collectMapping() {
        const config = {};

        emotions.forEach(emotion => {
            const expressionMS = document.querySelector(`.emotion-expression-select[data-emotion="${emotion}"]`);

            if (expressionMS) {
                const selected = [...new Set([
                    ...Array.from(expressionMS.querySelectorAll('input:checked')).map(cb => cb.value),
                    ...(retainedBindings[emotion] || [])
                ])];
                if (selected.length > 0) config[emotion] = selected;
            }
        });
        return config;
    }

    // 保存情感映射配置
    function showSaveSuccess(config, revision) {
        if (Object.keys(config).length === 0) {
            // A late reset response must not overwrite edits made during the request.
            if (revision === mappingRevision) applyDefaultConfig();
            showStatus(() => t('vrmEmotionManager.configReset', '已重置为默认配置'), 'success');
        } else {
            showStatus(() => t('vrmEmotionManager.configSaveSuccess', '配置保存成功！'), 'success');
        }
    }

    async function saveInlineMapping(config, revision) {
        const submitted = draft;
        const selectionId = currentSelectionId;
        submittingDrafts.add(submitted);
        try {
            const task = submitted.saveVrm(JSON.stringify(config), submitted.read(), LOAD_TIMEOUT_MS);
            syncMappingButtons();
            const data = await task;
            if (disposed || selectionId !== currentSelectionId) return;
            if (data?.success) {
                showSaveSuccess(config, revision);
            } else {
                throw new Error(data?.error || t('common.unknownError', '未知错误'));
            }
        } catch (error) {
            if (disposed || selectionId !== currentSelectionId) return;
            showStatus(() => error.name === 'TimeoutError'
                ? t('vrmEmotionManager.saveTimeout', '保存超时，结果未确认；请检查配置后再重试')
                : t('vrmEmotionManager.saveFailed', '保存失败') + ': ' + error.message, 'error');
        } finally {
            submittingDrafts.delete(submitted);
        }
    }

    async function saveEmotionMapping() {
        if (!currentModelInfo) {
            showStatus(() => t('vrmEmotionManager.pleaseSelectModelFirst', '请先选择模型'), 'error');
            return;
        }

        if (!canOperate() || saveController || draft?.saving) return;
        const config = collectMapping();
        const revision = mappingRevision;
        if (draft?.saveVrm) return saveInlineMapping(config, revision);
        const selectionId = currentSelectionId;
        const modelName = currentModelInfo.name;
        const controller = new AbortController();
        saveController = controller;
        saveBtn.disabled = true;
        const deadline = setTimeout(() => {
            controller.abort();
            if (!disposed && selectionId === currentSelectionId && saveController === controller) {
                showStatus(() => t('vrmEmotionManager.saveTimeout', '保存超时，结果未确认；请检查配置后再重试'), 'error');
            }
        }, LOAD_TIMEOUT_MS);
        saveDeadline = deadline;

        const submittedDraft = draft;
        const submitted = submittedDraft?.read();

        try {
            const response = await window.localMutationFetch(`/api/model/vrm/emotion_mapping/${encodeURIComponent(modelName)}`, {
                method: 'POST',
                signal: controller.signal,
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify(config)
            });

            if (disposed || controller.signal.aborted) return;

            if (!response.ok) {
                if (selectionId !== currentSelectionId) return;
                console.error(`保存情感映射配置失败: HTTP ${response.status}`, await response.text().catch(() => ''));
                if (disposed || controller.signal.aborted || selectionId !== currentSelectionId) return;
                const status = response.status;
                showStatus(() => t('vrmEmotionManager.saveFailed', '保存失败') + `: HTTP ${status}`, 'error');
                return;
            }

            const data = await response.json();
            if (disposed || controller.signal.aborted) return;
            // The submitted snapshot belongs to the original model. Only its UI
            // feedback depends on that model still being selected.
            if (data.success) submittedDraft?.saved(submitted);
            if (selectionId !== currentSelectionId) return;

            if (data.success) {
                showSaveSuccess(config, revision);
            } else {
                const detail = data.error;
                showStatus(() => t('vrmEmotionManager.saveFailed', '保存失败') + ': ' + (detail || t('common.unknownError', '未知错误')), 'error');
            }
        } catch (error) {
            if (disposed || controller.signal.aborted || selectionId !== currentSelectionId) return;
            console.error('保存情感映射配置失败:', error);
            showStatus(() => t('vrmEmotionManager.saveFailed', '保存失败') + ': ' + error.message, 'error');
        } finally {
            clearTimeout(deadline);
            if (saveController === controller) {
                saveController = null;
                saveDeadline = null;
                saveBtn.disabled = !canOperate();
            }
        }
    }

    // 重置配置
    function resetConfig() {
        if (!canOperate() || draft?.saving) return;
        const hadRetained = Object.keys(retainedBindings).length > 0;
        retainedBindings = {};
        unavailableBindings.hidden = true;
        unavailableBindings.textContent = '';
        if (hadRetained) {
            const labelMap = getCurrentExpressionLabelMap();
            refreshPreviewButtonLabels(labelMap);
            refreshMultiselectLabels(labelMap);
        }
        applyDefaultConfig();
        mappingRevision++;
        draft?.write(collectMapping());
        showStatus(() => t('vrmEmotionManager.configReset', '已重置为默认配置'), 'info');
    }

    // 事件监听
    saveBtn.addEventListener('click', saveEmotionMapping);
    resetBtn.addEventListener('click', resetConfig);
    retryBtn.addEventListener('click', () => {
        if (disposed || !currentModelInfo || phase === 'loading') return;
        currentSelectionId += 1;
        void loadModelExpressions(currentModelInfo.name, currentModelInfo, currentSelectionId, true);
    });

    function dispose(event) {
        if (event?.persisted) return;
        disposed = true;
        currentSelectionId += 1;
        cancelOperation();
        modelListController?.abort();
        modelListController = null;
        clearTimeout(statusTimer);
        statusTimer = null;
        statusMessageSource = null;
        loadMessageSource = null;
        capability = null;
        retainedBindings = {};
        availableExpressions = [];
        window.removeEventListener('pagehide', dispose);
        window.removeEventListener('focus', recheckCapability);
        window.removeEventListener('localechange', refreshLocalizedLabels);
    }
    function recheckCapability() { if (phase === 'ready') canOperate(); }
    window.addEventListener('pagehide', dispose);
    window.addEventListener('focus', recheckCapability);
    window.addEventListener('localechange', refreshLocalizedLabels);

    // 初始化
    loadModelList();

    // 暴露到全局（用于调试）
    window.VRMEmotionManager = {
        t,
        showStatus,
        loadModelList,
        saveEmotionMapping,
        resetConfig,
        dispose
    };
})();
