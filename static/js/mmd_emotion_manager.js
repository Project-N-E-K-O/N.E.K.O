/**
 * MMD 情感映射管理器 - JavaScript 模块
 * 基于 vrm_emotion_manager.js 适配 MMD MorphTarget 系统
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

    // 状态变量
    const emotions = ['neutral', 'happy', 'relaxed', 'sad', 'angry', 'surprised', 'fear'];
    let currentModelInfo = null;
    let draft;
    let modelListState = 'loading';
    let availableMorphs = [];
    let currentSavedMorphs = [];
    let currentSelectionId = 0;
    let mappingRevision = 0;
    // Mapping requests are keyed by model name, even across a picker round trip.
    const savingModels = new Set();

    function syncMappingButtons() {
        const disabled = !currentModelInfo || emotionConfig.inert || draft?.saving || savingModels.has(currentModelInfo.name);
        saveBtn.disabled = disabled;
        resetBtn.disabled = disabled;
    }

    let readyMorphRevision = 0;
    let _statusHideTimer = null;
    let _statusMessageSource = null;
    let _previewTimer = null;
    let _activePreviewMorph = null;

    function resolveLocalizedMessage(spec) {
        return typeof spec === 'function' ? spec() : (spec || '');
    }

    function resetActivePreviewMorph() {
        if (_previewTimer) {
            clearTimeout(_previewTimer);
            _previewTimer = null;
        }
        if (_activePreviewMorph !== null) {
            const { model, expression, morphName } = _activePreviewMorph;
            _activePreviewMorph = null;
            const manager = getHost()?.mmdManager;
            if (manager?.currentModel === model && manager?.expression === expression) {
                expression.setMorphWeight(morphName, 0);
            }
        }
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
        if (typeof paramsOrFallback === 'string') {
            return paramsOrFallback;
        }
        return fallback || key.split('.').pop();
    }

    // 常见 MMD 内置表情键的本地化显示映射（底层 value / data-morph / 保存配置保持原始名称）
    const MMD_EXPRESSION_LABEL_KEYS = {
        'default': 'default',
        'neutral': 'neutral',
        'ニュートラル': 'neutral',
        '笑い': 'laugh',
        'にやり': 'grin',
        'にこり': 'sweetSmile',
        '微笑み': 'gentleSmile',
        'smile': 'smile',
        'happy': 'happy',
        'joy': 'joy',
        'ワ': 'cheer',
        '穏やか': 'gentle',
        'relaxed': 'relaxed',
        'calm': 'calm',
        '悲しい': 'sad',
        'sad': 'sad',
        '泣き': 'cry',
        'sorrow': 'sorrow',
        'しょんぼり': 'dejected',
        '怒り': 'angry',
        'angry': 'angry',
        'anger': 'anger',
        'むっ': 'pout',
        '驚き': 'surprised',
        'surprised': 'surprised',
        'びっくり': 'startled',
        'shock': 'shock',
        'おっ': 'gasp',
        '恐怖': 'fear',
        'fear': 'fear',
        'scared': 'scared',
        'おびえ': 'timid',
        'まばたき': 'blink',
        'blink': 'blink',
    };

    function translateExpressionLabel(rawName) {
        if (typeof rawName !== 'string' || !rawName) return '';
        const canonicalKey = MMD_EXPRESSION_LABEL_KEYS[rawName] || MMD_EXPRESSION_LABEL_KEYS[rawName.toLowerCase()];
        if (!canonicalKey) return rawName;
        const i18nKey = `mmdEmotionManager.expressionLabels.${canonicalKey}`;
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
        // Safeguard: guarantee strictly unique labels even if a raw name matches a disambiguated string.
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

    function getCurrentMorphLabelMap() {
        return buildExpressionLabelMap([...availableMorphs, ...currentSavedMorphs]);
    }

    function formatExpressionLabel(rawName, labelMap = null) {
        if (typeof rawName !== 'string' || !rawName) return '';
        if (labelMap && labelMap.has(rawName)) {
            return labelMap.get(rawName);
        }
        return translateExpressionLabel(rawName);
    }

    function refreshPreviewButtonLabels(labelMap = getCurrentMorphLabelMap()) {
        previewButtons.querySelectorAll('.preview-btn').forEach(btn => {
            const raw = btn.dataset.morph;
            if (!raw) return;
            const label = formatExpressionLabel(raw, labelMap);
            btn.textContent = label;
            if (label !== raw) btn.title = raw;
            else btn.removeAttribute('title');
        });
        const emptyPreview = previewButtons.querySelector('.preview-empty');
        if (emptyPreview) {
            emptyPreview.textContent = t('mmdEmotionManager.noMorphsFound', '没有可用的表情');
        }
    }

    function getModelPlaceholderKey() {
        if (modelListState === 'empty') {
            return 'mmdEmotionManager.noModelsFound';
        }
        if (modelListState === 'error') {
            return 'mmdEmotionManager.loadModelListFailed';
        }
        if (modelListState === 'ready') {
            return 'mmdEmotionManager.pleaseSelectModel';
        }
        return 'common.loading';
    }

    function getModelPlaceholderText() {
        if (modelListState === 'empty') {
            return t('mmdEmotionManager.noModelsFound', '没有找到可用的 MMD 模型');
        }
        if (modelListState === 'error') {
            return t('mmdEmotionManager.loadModelListFailed', '加载模型列表失败');
        }
        if (modelListState === 'ready') {
            return t('mmdEmotionManager.pleaseSelectModel', '请选择模型');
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
        const labelMap = getCurrentMorphLabelMap();
        refreshPreviewButtonLabels(labelMap);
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
        if (_statusMessageSource && statusMessage.style.display !== 'none') {
            statusMessage.textContent = resolveLocalizedMessage(_statusMessageSource);
        }
    }

    // 默认 moodMap（与 mmd-expression.js 保持一致）
    const defaultMoodMap = {
        'neutral': ['default', 'ニュートラル'],
        'happy': ['笑い', 'にやり', 'にこり', 'smile', 'happy', 'joy', 'ワ'],
        'sad': ['悲しい', '泣き', 'sad', 'sorrow', 'しょんぼり'],
        'angry': ['怒り', 'angry', 'anger', 'むっ'],
        'surprised': ['驚き', 'びっくり', 'surprised', 'shock', 'おっ'],
        'relaxed': ['穏やか', 'relaxed', 'calm', '微笑み'],
        'fear': ['恐怖', 'fear', 'scared', 'おびえ']
    };

    // 显示状态消息
    function showStatus(message, type = 'info') {
        _statusMessageSource = message;
        statusMessage.textContent = resolveLocalizedMessage(message);
        statusMessage.className = `status-message status-${type}`;
        statusMessage.style.display = 'block';

        clearTimeout(_statusHideTimer);
        _statusHideTimer = setTimeout(() => {
            statusMessage.style.display = 'none';
            _statusMessageSource = null;
            _statusHideTimer = null;
        }, 3000);
    }

    // 加载模型列表
    async function loadModelList() {
        modelListState = 'loading';
        refreshLocalizedLabels();
        try {
            const response = await fetch('/api/model/mmd/models');
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}: ${response.statusText}`);
            }
            const data = await response.json();

            if (data.success && Array.isArray(data.models) && data.models.length > 0) {
                modelListState = 'ready';
                modelSelect.innerHTML = `<option value="">${t('mmdEmotionManager.pleaseSelectModel', '请选择模型')}</option>`;
                modelSingleselectOptions.innerHTML = '';

                data.models.forEach(model => {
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
                showStatus(() => getModelPlaceholderText(), 'warning');
            }
        } catch (error) {
            console.error('加载模型列表失败:', error);
            modelListState = 'error';
            const errorText = getModelPlaceholderText();
            modelSelect.innerHTML = `<option value="">${errorText}</option>`;
            modelSingleselectOptions.innerHTML = '';
            syncModelSelectorPlaceholder();
            syncEmptyHint();
            showStatus(() => t('mmdEmotionManager.loadModelListFailed', '加载模型列表失败') + ': ' + error.message, 'error');
        }
    }

    // 从下拉框选择模型
    function selectModelFromDropdown(modelName, modelInfo) {
        currentSelectionId++;
        const selectionId = currentSelectionId;

        currentModelInfo = modelInfo;
        draft = inlineFrame?.emotionDraft?.('mmd', modelInfo);
        emotionConfig.inert = true;
        emotionConfig.style.display = 'none';
        currentSavedMorphs = [];
        availableMorphs = [];
        populateSelects();
        syncMappingButtons();
        if (previewSection) previewSection.hidden = true;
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

        loadModelMorphs(modelName, selectionId).then(async (success) => {
            if (success && selectionId === currentSelectionId) {
                if (previewSection) previewSection.hidden = false;
                await refreshMapping(modelName, selectionId);
            }
        });
    }

    async function refreshMapping(name, selectionId, retry = false) {
        emotionConfig.inert = true;
        syncMappingButtons();
        const loaded = await loadEmotionMapping(name, selectionId, retry);
        if (selectionId === currentSelectionId) {
            emotionConfig.inert = !loaded;
            syncMappingButtons();
        }
    }

    if (inlineFrame) {
        inlineFrame.addEventListener('mmd-save-finished', ({detail: {name, committed}}) => {
            if (currentModelInfo?.name !== name) return;
            // Another path can share this mapping. Never discard edits made in this frame.
            if (committed && !draft?.read()) {
                mappingRevision++;
                if (!emotionConfig.inert && !savingModels.has(name)) {
                    void refreshMapping(name, currentSelectionId, true);
                    return;
                }
            }
            syncMappingButtons();
        });
        const refreshMorphs = async () => {
            const id = currentSelectionId;
            if (!currentModelInfo || !inlineFrame.isConnected) return;
            const morphs = await getMorphsFromParentWindow();
            if (!morphs?.length || id !== currentSelectionId || !inlineFrame.isConnected || !hostMatchesSelection()) return;
            const checked = Array.from(document.querySelectorAll('.emotion-morph-select input:checked'),
                input => [input.closest('.emotion-morph-select').dataset.emotion, input.value]);
            readyMorphRevision++;
            emotionConfig.style.display = 'block';
            availableMorphs = morphs;
            populateSelects([...currentSavedMorphs, ...checked.map(([,value]) => value)]);
            for (const input of document.querySelectorAll('.emotion-morph-select input')) {
                input.checked = checked.some(([emotion,value]) =>
                    input.value === value && input.closest('.emotion-morph-select').dataset.emotion === emotion);
            }
            for (const select of document.querySelectorAll('.emotion-morph-select')) {
                updateMultiselectHeader(select.closest('.custom-multiselect'));
            }
            populatePreviewButtons();
        };
        window.parent.addEventListener('wardrobe:3d-ready', refreshMorphs);
        window.addEventListener('pagehide', () => window.parent.removeEventListener('wardrobe:3d-ready', refreshMorphs), {once:true});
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

    // 从父窗口获取模型 Morph 列表
    function hostMatchesSelection() {
        if (!inlineFrame) return true;
        const path = getHost()?.mmdManager?.currentModel?.url;
        if (!path || !currentModelInfo) return false;
        const href = value => new URL(value, window.location.href).href;
        return [currentModelInfo.path, currentModelInfo.url].some(value => value && href(value) === href(path));
    }

    function getMorphsFromParentWindow() {
        return new Promise((resolve) => {
            if (!hostMatchesSelection()) return resolve(null);
            // 直接从父窗口的 mmdManager 获取
            if (getHost() && !getHost().closed && getHost().mmdManager && getHost().mmdManager.expression) {
                const morphs = getHost().mmdManager.expression.getMorphNames();
                if (morphs && morphs.length > 0) {
                    console.log('[MMD Emotion] 从父窗口获取到 Morph 列表:', morphs.length, '个');
                    resolve(morphs);
                    return;
                }
            }

            // 尝试通过 postMessage 获取
            if (getHost() && !getHost().closed) {
                const messageHandler = (event) => {
                    if (event.origin !== window.location.origin) {
                        return;
                    }
                    if (event.data && event.data.type === 'mmd-morphs-response') {
                        if (!hostMatchesSelection()) return;
                        window.removeEventListener('message', messageHandler);
                        if (event.data.morphs && event.data.morphs.length > 0) {
                            console.log('[MMD Emotion] 通过 postMessage 获取到 Morph 列表:', event.data.morphs.length, '个');
                            resolve(event.data.morphs);
                        } else {
                            resolve(null);
                        }
                    }
                };
                window.addEventListener('message', messageHandler);
                getHost().postMessage({ type: 'mmd-get-morphs' }, window.location.origin);

                setTimeout(() => {
                    window.removeEventListener('message', messageHandler);
                    resolve(null);
                }, 3000);
            } else {
                resolve(null);
            }
        });
    }

    // 加载模型 Morph 列表
    async function loadModelMorphs(modelName, selectionId) {
        // 优先从父窗口获取
        const initialRevision = readyMorphRevision;
        let morphsFromParent = null;
        try {
            morphsFromParent = await getMorphsFromParentWindow();
        } catch (e) {
            console.warn('[MMD Emotion] 从父窗口获取 Morph 列表失败:', e);
        }

        if (selectionId !== currentSelectionId) {
            return false;
        }

        // A ready event may have populated the real list while the initial request timed out.
        // Still allow the caller to load the saved mapping for this selection.
        if (initialRevision !== readyMorphRevision) return true;
        if (morphsFromParent?.length && hostMatchesSelection()) {
            availableMorphs = morphsFromParent;
            currentSavedMorphs = [];
            populateSelects();
            populatePreviewButtons();
            emotionConfig.style.display = 'block';
            showStatus(() => t('mmdEmotionManager.morphsLoadedFromModel', '已从当前模型加载表情列表'), 'success');
            return true;
        }

        // 无法从父窗口获取时，使用默认表情列表（常见 MMD 表情名称）
        availableMorphs = [
            // 表情
            'default', 'ニュートラル',
            '笑い', 'にやり', 'にこり', 'smile', 'happy', 'joy', 'ワ',
            '悲しい', '泣き', 'sad', 'sorrow', 'しょんぼり',
            '怒り', 'angry', 'anger', 'むっ',
            '驚き', 'びっくり', 'surprised', 'shock', 'おっ',
            '穏やか', 'relaxed', 'calm', '微笑み',
            '恐怖', 'fear', 'scared', 'おびえ',
            // 眨眼
            'まばたき', 'blink',
            // 口型
            'あ', 'い', 'う', 'え', 'お',
            'a', 'i', 'u', 'e', 'o'
        ];
        currentSavedMorphs = [];
        populateSelects();
        populatePreviewButtons();
        emotionConfig.style.display = 'block';
        showStatus(() => t('mmdEmotionManager.useDefaultMorphs', '使用默认表情列表（请先在主页面加载模型以获取精确列表）'), 'info');
        return true;
    }

    // 填充预览按钮
    function populatePreviewButtons() {
        resetActivePreviewMorph();
        previewButtons.innerHTML = '';

        // 过滤掉眨眼和口型相关的 morph
        const excludeNames = new Set([
            'まばたき', 'blink', 'まばたき左', 'まばたき右', 'blink_l', 'blink_r',
            'あ', 'い', 'う', 'え', 'お', 'a', 'i', 'u', 'e', 'o'
        ]);
        const filteredMorphs = availableMorphs.filter(name => !excludeNames.has(name));

        if (filteredMorphs.length === 0) {
            previewButtons.innerHTML = `<span class="preview-empty">${t('mmdEmotionManager.noMorphsFound', '没有可用的表情')}</span>`;
            return;
        }

        const labelMap = getCurrentMorphLabelMap();
        filteredMorphs.forEach(morphName => {
            const btn = document.createElement('button');
            const label = formatExpressionLabel(morphName, labelMap);
            btn.type = 'button';
            btn.className = 'preview-btn nk-btn nk-btn--tonal nk-btn--sm';
            btn.textContent = label;
            btn.dataset.morph = morphName;
            if (label !== morphName) btn.title = morphName;
            btn.setAttribute('aria-pressed', 'false');

            btn.addEventListener('click', () => {
                if (!hostMatchesSelection()) {
                    showStatus(() => t('live2d.pleaseLoadModel', '请先加载模型'), 'warning');
                    return;
                }
                // 移除其他按钮的 playing 状态，并重置上一个仍在预览的自定义 morph，避免未绑定到 moodMap 的 morph 卡在 1.0
                document.querySelectorAll('.preview-btn').forEach(b => {
                    b.classList.remove('playing');
                    b.setAttribute('aria-pressed', 'false');
                    if (b !== btn && window.NekoUI && typeof window.NekoUI.cancelFlash === 'function') {
                        window.NekoUI.cancelFlash(b);
                    }
                });
                resetActivePreviewMorph();

                // 发送 morph 预览到父窗口；仅在实际开始播放（setMorphWeight 返回 true）后才标记为 playing / aria-pressed
                let previewStarted = false;
                if (getHost() && !getHost().closed && getHost().mmdManager && getHost().mmdManager.expression) {
                    // 先清除所有情感 morph
                    getHost().mmdManager.expression._clearEmotionMorphs();
                    // 设置预览的 morph
                    if (getHost().mmdManager.expression.setMorphWeight(morphName, 1.0) === true) {
                        const { currentModel: model, expression } = getHost().mmdManager;
                        _activePreviewMorph = { model, expression, morphName };
                        previewStarted = true;
                    }
                } else if (getHost() && !getHost().closed && typeof getHost().postMessage === 'function') {
                    // postMessage 通道无播放确认回执，仅转发请求而不置播放态，避免误报成功
                    getHost().postMessage({
                        type: 'mmd-preview-morph',
                        morph: morphName
                    }, window.location.origin);
                }

                if (!previewStarted) {
                    return;
                }

                btn.classList.add('playing');
                btn.setAttribute('aria-pressed', 'true');
                if (window.NekoUI && typeof window.NekoUI.flash === 'function') {
                    window.NekoUI.flash(btn);
                }

                // 3秒后取消 playing 状态并清除 morph
                _previewTimer = setTimeout(() => {
                    _previewTimer = null;
                    btn.classList.remove('playing');
                    btn.setAttribute('aria-pressed', 'false');
                    if (window.NekoUI && typeof window.NekoUI.cancelFlash === 'function') {
                        window.NekoUI.cancelFlash(btn);
                    }
                    resetActivePreviewMorph();
                }, 3000);
            });

            previewButtons.appendChild(btn);
        });
    }

    // 切换多选下拉菜单
    function toggleDropdown(event) {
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
            headerContainer.textContent = t('mmdEmotionManager.selectMorph', '选择表情');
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
    function populateSelects(savedMorphs = []) {
        // 当前模型未在父窗口加载时，候选列表不完整；仍保留已保存名称，不能下次保存时丢失。
        // 每次重建，不向 availableMorphs 累加，避免跨模型/多次加载残留。
        currentSavedMorphs = Array.isArray(savedMorphs) ? [...savedMorphs] : [];
        const candidates = [...new Set([...availableMorphs, ...currentSavedMorphs])];
        const labelMap = buildExpressionLabelMap(candidates);
        emotions.forEach(emotion => {
            const morphContainer = document.querySelector(`.emotion-morph-select[data-emotion="${emotion}"] .multiselect-options`);

            if (morphContainer) {
                morphContainer.innerHTML = '';
                morphContainer.onclick = (e) => e.stopPropagation();

                candidates.forEach(morph => {
                    const item = document.createElement('div');
                    const label = formatExpressionLabel(morph, labelMap);
                    item.className = 'multiselect-item';
                    item.setAttribute('role', 'option');
                    if (label !== morph) item.title = morph;

                    const checkbox = document.createElement('input');
                    checkbox.type = 'checkbox';
                    checkbox.value = morph;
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
                        updateMultiselectHeader(morphContainer.closest('.custom-multiselect'));
                        draft?.write(collectMapping());
                    };

                    checkbox.addEventListener('change', syncCheckboxFeedback);

                    item.addEventListener('click', (e) => {
                        e.stopPropagation();
                        if (e.target.tagName === 'INPUT') return;
                        checkbox.checked = !checkbox.checked;
                        syncCheckboxFeedback();
                    });
                    morphContainer.appendChild(item);
                });

                updateMultiselectHeader(morphContainer.closest('.custom-multiselect'));

                const header = morphContainer.closest('.custom-multiselect').querySelector('.multiselect-header');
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
    async function loadEmotionMapping(modelName, selectionId, retry = false) {
        try {
            const revision = mappingRevision;
            const draftAtStart = draft?.read();
            const response = await fetch(`/api/model/mmd/emotion_mapping?model=${encodeURIComponent(modelName)}`);

            if (selectionId != null && selectionId !== currentSelectionId) return false;

            if (!response.ok) {
                throw new Error(`HTTP ${response.status}`);
            }

            const data = await response.json();

            if (selectionId != null && selectionId !== currentSelectionId) return false;

            if (data?.success !== true || !data.mapping || typeof data.mapping !== 'object' || Array.isArray(data.mapping)) {
                throw new Error('Invalid emotion mapping response');
            }
            const currentDraft = draft?.read();
            // The read may predate a save, even when this path never had a draft.
            if (!currentDraft && (draftAtStart || revision !== mappingRevision)) {
                return loadEmotionMapping(modelName, selectionId, true);
            }
            const config = currentDraft ?? data.mapping;
            if (Object.keys(config).length > 0) {
                const savedMorphs = emotions.flatMap(emotion => {
                    const names = config[emotion];
                    return Array.isArray(names) ? names.filter(name => typeof name === 'string')
                        : typeof names === 'string' ? [names] : [];
                });
                populateSelects(savedMorphs);
                refreshPreviewButtonLabels(getCurrentMorphLabelMap());

                emotions.forEach(emotion => {
                    const morphMS = document.querySelector(`.emotion-morph-select[data-emotion="${emotion}"]`);

                    if (morphMS) {
                        morphMS.querySelectorAll('input').forEach(cb => { cb.checked = false; });
                        updateMultiselectHeader(morphMS);
                    }

                    const configured = Object.prototype.hasOwnProperty.call(config, emotion)
                        ? config[emotion] : defaultMoodMap[emotion];
                    if (configured) {
                        const morphNames = Array.isArray(configured) ? configured : [configured];
                        if (morphMS) {
                            morphNames.forEach(name => {
                                const cb = morphMS.querySelector(`input[value="${CSS.escape(name)}"]`);
                                if (cb) cb.checked = true;
                            });
                            updateMultiselectHeader(morphMS);
                        }
                    }
                });

                showStatus(() => t('mmdEmotionManager.configLoadSuccess', '配置加载成功'), 'success');
            } else {
                currentSavedMorphs = [];
                refreshPreviewButtonLabels(getCurrentMorphLabelMap());
                applyDefaultConfig();
                showStatus(() => t('mmdEmotionManager.configUseDefault', '使用默认配置'), 'info');
            }
            return true;
        } catch (error) {
            console.error('加载情感映射配置失败:', error);
            if (selectionId == null || selectionId === currentSelectionId) {
                if (!retry) applyDefaultConfig();
                showStatus(() => t('mmdEmotionManager.configLoadFailed', '配置加载失败'), 'error');
            }
            return false;
        }
    }

    // 应用默认配置
    function applyDefaultConfig() {
        emotions.forEach(emotion => {
            const morphMS = document.querySelector(`.emotion-morph-select[data-emotion="${emotion}"]`);

            if (morphMS) {
                morphMS.querySelectorAll('input').forEach(cb => { cb.checked = false; });

                const defaults = defaultMoodMap[emotion] || [];
                defaults.forEach(name => {
                    const cb = morphMS.querySelector(`input[value="${CSS.escape(name)}"]`);
                    if (cb) cb.checked = true;
                });

                updateMultiselectHeader(morphMS);
            }
        });
    }

    function collectMapping() {
        const mapping = {};

        emotions.forEach(emotion => {
            const morphMS = document.querySelector(`.emotion-morph-select[data-emotion="${emotion}"]`);

            if (morphMS) {
                const selected = Array.from(morphMS.querySelectorAll('input:checked')).map(cb => cb.value);
                mapping[emotion] = selected;
            }
        });
        return mapping;
    }

    // 保存情感映射配置
    async function saveEmotionMapping() {
        if (saveBtn.disabled) return;
        if (!currentModelInfo) {
            showStatus(() => t('mmdEmotionManager.pleaseSelectModelFirst', '请先选择模型'), 'error');
            return;
        }

        const modelName = currentModelInfo.name;
        if (draft?.saving || savingModels.has(modelName)) return;
        const mapping = collectMapping();
        const submittedDraft = draft;
        const submitted = submittedDraft?.read();
        const selectionId = currentSelectionId;
        // Draft confirmation and model notifications still belong to the submitted model.
        function showSaveStatus(message, type) {
            if (selectionId === currentSelectionId) showStatus(message, type);
        }

        savingModels.add(modelName);
        syncMappingButtons();
        try {
            const body = JSON.stringify({model:modelName, model_url:currentModelInfo.url, mapping});
            let data;
            if (submittedDraft?.saveMmd) {
                data = await submittedDraft.saveMmd(body, submitted);
                if (!inlineFrame.isConnected) return;
            } else {
                const response = await window.localMutationFetch('/api/model/mmd/emotion_mapping', {
                    method: 'POST', headers: {'Content-Type': 'application/json'}, body
                });
                if (!response.ok) {
                    console.error(`保存情感映射配置失败: HTTP ${response.status}`, await response.text().catch(() => ''));
                    const status = response.status;
                    showSaveStatus(() => t('mmdEmotionManager.saveFailed', '保存失败') + `: HTTP ${status}`, 'error');
                    return;
                }
                data = await response.json();
            }

            if (data.success) {
                showSaveStatus(() => t('mmdEmotionManager.configSaveSuccess', '配置保存成功！'), 'success');
                if (submittedDraft?.saveMmd) return; // The host confirmed the draft and notified runtimes.
                submittedDraft?.saved(submitted);

                // 主页面和模型预览窗口均可能持有模型；同源通知也适用于没有 opener 的 Electron 窗口。
                // 通知只携带配置名，接收方从后端重读；存储项立即删除，不累积状态。
                try {
                    localStorage.setItem('neko_mmd_emotion_mapping_changed', JSON.stringify({ model: modelName }));
                    localStorage.removeItem('neko_mmd_emotion_mapping_changed');
                } catch (error) {
                    console.warn('[MMD Emotion] 跨窗口配置通知失败，尝试通知父窗口:', error);
                    // Storage may be unavailable even in a same-origin detached window.
                    // This sender owns no listener and releases its channel immediately.
                    let channel = null;
                    try {
                        channel = new BroadcastChannel('neko_mmd_emotion_mapping_changed');
                        channel.postMessage({ model: modelName });
                        return;
                    } catch (broadcastError) {
                        console.warn('[MMD Emotion] Broadcast notification unavailable:', broadcastError);
                    } finally {
                        channel?.close();
                    }
                    if (getHost() && !getHost().closed) {
                        const parentManager = getHost().mmdManager;
                        if (parentManager?.currentModel?.configName === modelName) {
                            void parentManager.expression?.loadMoodMap(modelName);
                        }
                    }
                }
            } else {
                const detail = data.error;
                showSaveStatus(() => t('mmdEmotionManager.saveFailed', '保存失败') + ': ' + (detail || t('common.unknownError', '未知错误')), 'error');
            }
        } catch (error) {
            if (inlineFrame && !inlineFrame.isConnected) return;
            console.error('保存情感映射配置失败:', error);
            showSaveStatus(() => t('mmdEmotionManager.saveFailed', '保存失败') + ': ' + error.message, 'error');
        } finally {
            savingModels.delete(modelName);
            if ((!inlineFrame || inlineFrame.isConnected) && currentModelInfo?.name === modelName) syncMappingButtons();
        }
    }

    // 重置配置
    function resetConfig() {
        if (resetBtn.disabled) return;
        applyDefaultConfig();
        draft?.write(collectMapping());
        showStatus(() => t('mmdEmotionManager.configReset', '已重置为默认配置'), 'info');
    }

    // 事件监听
    saveBtn.addEventListener('click', saveEmotionMapping);
    resetBtn.addEventListener('click', resetConfig);

    // 监听父窗口的 postMessage（用于获取 Morph 列表）
    window.addEventListener('message', (event) => {
        if (event.origin !== window.location.origin) return;

        if (event.data && event.data.type === 'mmd-morphs-response') {
            // 已在 getMorphsFromParentWindow 中处理
        }
    });

    window.addEventListener('pagehide', () => {
        resetActivePreviewMorph();
        document.querySelectorAll('.preview-btn.playing').forEach(b => {
            b.classList.remove('playing');
            b.setAttribute('aria-pressed', 'false');
        });
    });
    window.addEventListener('localechange', refreshLocalizedLabels);

    // 初始化
    loadModelList();

    // 暴露到全局（用于调试）
    window.MMDEmotionManager = {
        t,
        showStatus,
        loadModelList,
        loadEmotionMapping,
        saveEmotionMapping,
        resetConfig
    };
})();
