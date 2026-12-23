/* Connectivity status labels, input indicators and localized error displays. */
(function (root) {
    'use strict';

    function createApiSettingsConnectivityIndicators({
        window = root, document = window.document, LightStatus,
    }) {
        function getCustomModelDisplayLabel(modelType) {
            const labelMap = {
                conversation: ['api.conversationModelConfig', '聊天模型'],
                memory: ['api.summaryModelConfig', '记忆整理（大模型）'],
                gameMain: ['api.gameMainModelConfig', '小游戏聊天模型'],
                gameSummary: ['api.gameSummaryModelConfig', '小游戏记忆模型'],
                gameRecognition: ['api.gameRecognitionModelConfig', '小游戏识别模型'],
                recognition: ['api.emotionModelConfig', '识别模型（小模型）'],
                decision: ['api.decisionModelConfig', '决策模型（专用接口）'],
                agent: ['api.agentApiConfigTitle', '使魔模型·通用'],
                omni: ['api.realtimeModelConfig', '实时语音（本地）'],
                tts: ['api.ttsModelConfig', '语音合成'],
                agentSmall: ['api.agentSmallApiConfigTitle', '使魔模型·小型'],
                agentAdvanced: ['api.agentAdvancedApiConfigTitle', '使魔模型·高级'],
            };
            const [key, fallback] = labelMap[modelType] || ['', modelType];
            if (!key || !window.t) return fallback;
            const translated = window.t(key, fallback);
            return translated && translated !== key ? translated : fallback;
        }

        function buildConnectivityLightTitle(lightElement, statusLabel) {
            const tooltipLabel = lightElement.dataset.tooltipLabel || '';
            if (!tooltipLabel) return statusLabel;

            const modelType = lightElement.dataset.modelType || '';
            const modelIdInput = modelType ? document.getElementById(`${modelType}ModelId`) : null;
            const modelId = modelIdInput ? modelIdInput.value.trim() : '';

            const firstLine = `${tooltipLabel} ${statusLabel}`;
            if (modelId) {
                const modelIdLabel = window.t ? window.t('api.modelId', '模型ID') : '模型ID';
                return `${firstLine}\n${modelIdLabel}: ${modelId}`;
            }

            return firstLine;
        }

        /**
         * 创建指示灯 DOM 元素，插入到 inputElement 前方。
         * @param {HTMLElement} inputElement - 关联的输入框
         * @param {object} context - 上下文信息（用于后续 ConnectivityManager 注册）
         * @returns {HTMLElement} 创建的指示灯 <span> 元素
         */
        function createIndicatorLight(inputElement, context) {
            const light = document.createElement('span');
            light.className = 'connectivity-light';
            light.dataset.status = LightStatus.NOT_CONFIGURED;
            light.title = window.t ? window.t('connectivity.status.not_configured', '未配置') : '未配置';

            // 存储上下文信息，供后续 ConnectivityManager 使用
            if (context) {
                light.dataset.context = JSON.stringify(context);
                if (context.type === 'custom' && context.modelType) {
                    light.dataset.modelType = context.modelType;
                    light.dataset.tooltipLabel = getCustomModelDisplayLabel(context.modelType);
                }
            }

            // 将灯和 input 包在一个水平 flex 容器中，确保同行对齐
            if (inputElement && inputElement.parentNode) {
                const fieldRow = inputElement.closest('.field-row');
                const wrapper = document.createElement('div');
                wrapper.className = 'connectivity-input-row';
                inputElement.parentNode.insertBefore(wrapper, inputElement);
                wrapper.appendChild(light);
                wrapper.appendChild(inputElement);

                // 服务商配置可能先于连通性组件初始化。此时“前往管理簿”已经被
                // 插入 field-row，需要一并移入横向容器，避免它留在输入框下一行。
                const keyBookShortcut = fieldRow
                    ? Array.from(fieldRow.querySelectorAll('.key-book-shortcut')).find(
                        link => !link.dataset.sourceInputId || link.dataset.sourceInputId === inputElement.id
                    )
                    : null;
                if (keyBookShortcut) {
                    wrapper.appendChild(keyBookShortcut);
                }
            }

            return light;
        }

        /**
         * 更新指示灯的状态（颜色、tooltip、动画）。
         * @param {HTMLElement} lightElement - 指示灯 DOM 元素
         * @param {string} status - 状态值：connected | failed | untested | not_configured | testing
         */
        function updateLightStatus(lightElement, status) {
            if (!lightElement) return;

            lightElement.dataset.status = status;

            // 通过 i18n 获取 tooltip 文本
            const tooltipKey = `connectivity.status.${status}`;
            const fallbackMap = {
                [LightStatus.CONNECTED]: '已连通',
                [LightStatus.FAILED]: '连接失败',
                [LightStatus.UNTESTED]: '未测试',
                [LightStatus.NOT_CONFIGURED]: '未配置',
                [LightStatus.TESTING]: '测试中...',
            };
            const fallback = fallbackMap[status] || status;
            const statusLabel = window.t ? window.t(tooltipKey, fallback) : fallback;
            lightElement.title = buildConnectivityLightTitle(lightElement, statusLabel);
            if (lightElement.classList.contains('connectivity-summary-light')) {
                lightElement.setAttribute('aria-label', lightElement.title);
            }
        }

        /** 决策槽位检测走了聊天回退时，指示灯提示里追加的说明；其他情况返回空串。 */
        function getDecisionFallbackNote(reason) {
            if (reason === 'workspace_missing') {
                return window.t
                    ? window.t('connectivity.decisionFallback.workspace_missing', '未填百炼 API Host，决策模型暂用聊天模型')
                    : '未填百炼 API Host，决策模型暂用聊天模型';
            }
            if (reason === 'region_unsupported') {
                return window.t
                    ? window.t('connectivity.decisionFallback.region_unsupported', '当前地域没有原生决策接口，决策模型用聊天模型')
                    : '当前地域没有原生决策接口，决策模型用聊天模型';
            }
            return '';
        }

        // ==================== 连通性测试：错误信息展示 UI 组件 ====================

        /**
         * 创建错误信息展示 DOM 元素，插入到 inputElement 后方。
         * @param {HTMLElement} inputElement - 关联的输入框
         * @returns {HTMLElement} 创建的错误信息 <span> 元素
         */
        function createErrorMessageDisplay(inputElement) {
            const errorSpan = document.createElement('span');
            errorSpan.className = 'connectivity-error-msg';
            errorSpan.style.display = 'none';

            // 插入到 inputElement 后方
            if (inputElement && inputElement.parentNode) {
                // insertBefore(newNode, referenceNode.nextSibling) 等效于 insertAfter
                inputElement.parentNode.insertBefore(errorSpan, inputElement.nextSibling);
            }

            return errorSpan;
        }

        /**
         * 更新错误信息展示内容。
         * @param {HTMLElement} errorDisplayElement - 错误信息 DOM 元素
         * @param {string|null} errorCode - 错误代码（null 表示成功/重置，隐藏错误信息）
         * @param {string} errorDetail - 后端返回的原始错误描述（作为 i18n fallback）
         */
        function updateErrorMessage(errorDisplayElement, errorCode, errorDetail) {
            if (!errorDisplayElement) return;

            // 成功或重置：隐藏错误信息
            if (!errorCode) {
                errorDisplayElement.textContent = '';
                errorDisplayElement.style.display = 'none';
                return;
            }

            // 尝试从 i18n 获取本地化错误信息
            const i18nKey = `connectivity.error.${errorCode}`;
            let message = '';
            if (window.t) {
                const translated = window.t(i18nKey);
                // i18next 在 key 不存在时返回 key 本身，需要判断
                message = (translated && translated !== i18nKey) ? translated : '';
            }

            // i18n key 不存在时回退到 errorDetail
            if (!message) {
                message = errorDetail || errorCode;
            }

            errorDisplayElement.textContent = message;
            errorDisplayElement.style.display = 'inline';
        }

        return {
            getCustomModelDisplayLabel, buildConnectivityLightTitle,
            createIndicatorLight, updateLightStatus, getDecisionFallbackNote,
            createErrorMessageDisplay, updateErrorMessage,
        };
    }

    root.createApiSettingsConnectivityIndicators = createApiSettingsConnectivityIndicators;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createApiSettingsConnectivityIndicators };
    }
})(typeof window !== 'undefined' ? window : globalThis);
