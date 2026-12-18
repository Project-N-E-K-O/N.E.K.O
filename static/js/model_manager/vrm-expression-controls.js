/* VRM expression selector and playback preview controls for model_manager. */
(function (root) {
    'use strict';

    function createModelManagerVrmExpressionControls(deps = {}) {
        const doc = deps.document || root.document;
        const vrmExpressionSelect = deps.vrmExpressionSelect !== undefined
            ? deps.vrmExpressionSelect
            : doc.getElementById('vrm-expression-select');
        const vrmExpressionSelectBtn = deps.vrmExpressionSelectBtn !== undefined
            ? deps.vrmExpressionSelectBtn
            : doc.getElementById('vrm-expression-select-btn');
        const vrmExpressionDropdown = deps.vrmExpressionDropdown !== undefined
            ? deps.vrmExpressionDropdown
            : doc.getElementById('vrm-expression-dropdown');
        const triggerVrmExpressionBtn = deps.triggerVrmExpressionBtn !== undefined
            ? deps.triggerVrmExpressionBtn
            : doc.getElementById('trigger-vrm-expression-btn');
        const getVrmManager = deps.getVrmManager || (() => null);
        const getVrmExpressionManager = deps.getVrmExpressionManager || (() => null);
        let fallbackPlaying = false;
        const getIsVrmExpressionPlaying = deps.getIsVrmExpressionPlaying || (() => fallbackPlaying);
        const setIsVrmExpressionPlaying = deps.setIsVrmExpressionPlaying || ((val) => { fallbackPlaying = Boolean(val); });
        const setButtonAccessibilityLabel = deps.setButtonAccessibilityLabel || (() => {});
        const showStatusFn = deps.showStatus || (() => {});
        const t = deps.t || ((_key, fallback) => fallback);
        const EventCtor = deps.Event || root.Event;

        // 加载 VRM 表情列表
        function loadVRMExpressions() {
            const vrmManager = getVrmManager();
            if (!vrmExpressionSelect || !vrmManager || !vrmManager.expression) return;

            const expressions = vrmManager.expression.getExpressionList();

            vrmExpressionSelect.innerHTML = '';
            const noExpressionOption = doc.createElement('option');
            noExpressionOption.value = '_no_expression_';
            noExpressionOption.textContent = t('live2d.noExpression', '无表情');
            vrmExpressionSelect.appendChild(noExpressionOption);

            if (expressions.length > 0) {
                expressions.forEach(name => {
                    const opt = doc.createElement('option');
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
                const item = doc.createElement('div');
                item.className = 'dropdown-item';
                item.dataset.value = option.value;
                item.dataset.optionIndex = String(optionIndex);
                item.setAttribute('role', 'option');
                item.setAttribute('aria-selected', isSelected ? 'true' : 'false');
                item.tabIndex = isSelected ? 0 : -1;
                const textSpan = doc.createElement('span');
                textSpan.className = 'dropdown-item-text';
                const text = option.textContent || option.value || '';
                textSpan.textContent = text;
                textSpan.setAttribute('data-text', text);
                item.appendChild(textSpan);
                item.addEventListener('click', (e) => {
                    e.stopPropagation();
                    vrmExpressionSelect.selectedIndex = optionIndex;
                    vrmExpressionSelect.dispatchEvent(new EventCtor('change', { bubbles: true }));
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
            const vrmExpressionManager = getVrmExpressionManager();
            if (vrmExpressionManager) {
                vrmExpressionManager.updateButtonText();
            }
        }

        // 更新VRM表情播放按钮图标
        function updateVRMExpressionPlayButtonIcon() {
            if (!triggerVrmExpressionBtn) return;
            const isPlaying = Boolean(getIsVrmExpressionPlaying());
            triggerVrmExpressionBtn.classList.toggle('is-playing', isPlaying);
            const icon = triggerVrmExpressionBtn.querySelector('.vrm-expression-play-icon');
            if (icon) {
                if (isPlaying) {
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
                isPlaying ? 'common.pause' : 'common.play',
                isPlaying ? '暂停' : '播放'
            );
        }

        function bindEvents() {
            // VRM表情选择事件
            if (vrmExpressionSelect) {
                vrmExpressionSelect.addEventListener('change', async (e) => {
                    const selectedValue = e.target.value;
                    const vrmManager = getVrmManager();

                    // 空值仅作为无可用表情/异常状态兜底；正常列表不再提供"选择表情"选项。
                    if (selectedValue === '') {
                        showStatusFn(t('live2d.vrmExpression.builtInOnly', 'VRM表情通常是模型内置的，无法单独上传'), 3000);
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
                            setIsVrmExpressionPlaying(false);
                            updateVRMExpressionPlayButtonIcon();
                            showStatusFn(t('live2d.expressionCleared', '表情已清除'), 1000);
                        }
                        if (triggerVrmExpressionBtn) triggerVrmExpressionBtn.disabled = true;
                        return;
                    }

                    updateVRMExpressionSelectButtonText();
                    const expressionName = e.target.value;
                    if (expressionName && triggerVrmExpressionBtn) {
                        triggerVrmExpressionBtn.disabled = false;
                        // 切换表情时，如果正在播放，先停止
                        if (getIsVrmExpressionPlaying() && vrmManager && vrmManager.expression) {
                            vrmManager.expression.resetBaseExpression();
                            setIsVrmExpressionPlaying(false);
                            updateVRMExpressionPlayButtonIcon();
                        }
                    } else {
                        if (triggerVrmExpressionBtn) triggerVrmExpressionBtn.disabled = true;
                        // 如果没有选择表情，停止播放
                        if (getIsVrmExpressionPlaying() && vrmManager && vrmManager.expression) {
                            vrmManager.expression.resetBaseExpression();
                            setIsVrmExpressionPlaying(false);
                            updateVRMExpressionPlayButtonIcon();
                        }
                    }
                });
            }

            // VRM表情播放/暂停按钮点击事件
            if (triggerVrmExpressionBtn) {
                triggerVrmExpressionBtn.addEventListener('click', () => {
                    const name = vrmExpressionSelect.value;
                    if (!name || name === '_no_expression_') {
                        showStatusFn(t('live2d.vrmExpression.selectFirst', '请先选择一个表情'));
                        return;
                    }

                    const vrmManager = getVrmManager();
                    if (getIsVrmExpressionPlaying()) {
                        // 当前正在播放，点击后停止
                        if (vrmManager && vrmManager.expression) {
                            vrmManager.expression.resetBaseExpression();
                            setIsVrmExpressionPlaying(false);
                            updateVRMExpressionPlayButtonIcon();
                            showStatusFn(t('live2d.vrmExpression.stopped', '表情已停止'), 2000);
                        }
                    } else {
                        // 当前未播放，点击后播放
                        if (vrmManager && vrmManager.expression) {
                            // 【修改】手动播放时禁用自动回到 neutral，保持表情直到手动停止
                            vrmManager.expression.autoReturnToNeutral = false;
                            vrmManager.expression.setBaseExpression(name);
                            setIsVrmExpressionPlaying(true);
                            updateVRMExpressionPlayButtonIcon();
                            showStatusFn(t('live2d.vrmExpression.playing', `正在播放表情: ${name}`, { name: name }), 2000);
                        }
                    }
                });
            }
        }

        return {
            loadVRMExpressions,
            updateVRMExpressionDropdown,
            updateVRMExpressionSelectButtonText,
            updateVRMExpressionPlayButtonIcon,
            bindEvents,
        };
    }

    root.createModelManagerVrmExpressionControls = createModelManagerVrmExpressionControls;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createModelManagerVrmExpressionControls };
    }
})(typeof window !== 'undefined' ? window : globalThis);
