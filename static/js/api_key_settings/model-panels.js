/* Paired model rows, collapse transitions and navigation to nested slots. */
(function (root) {
    'use strict';

    function createApiSettingsModelPanels({
        window = root, document = window.document, MODEL_CONFIG_ROW_PAIRS, MODEL_CONFIG_EXPANSION_PATHS,
    }) {
        function finishModelConfigCollapse(content, pairedContent, transitionId) {
            if (content.dataset.collapseTransitionId !== transitionId) return;

            delete content.dataset.collapseTransitionId;
            const expandedPair = pairedContent?.classList.contains('expanded') ? pairedContent : null;
            if (expandedPair) {
                expandedPair.classList.add('is-reflowing');
                expandedPair.getBoundingClientRect();
            }

            content.classList.remove('is-collapsing');
            content.style.removeProperty('max-height');

            if (expandedPair) {
                window.setTimeout(() => {
                    expandedPair.classList.remove('is-reflowing');
                }, 260);
            }
        }

        // 二级折叠功能：切换模型配置的展开/折叠状态
        function toggleModelConfig(modelType) {
            const content = document.getElementById(`${modelType}-model-content`);
            if (!content) return;

            const header = content.previousElementSibling;
            if (!header) return;

            const icon = header.querySelector('.toggle-icon');
            if (!icon) return;

            if (content.classList.contains('expanded')) {
                const pairedType = MODEL_CONFIG_ROW_PAIRS[modelType];
                const pairedContent = pairedType
                    ? document.getElementById(`${pairedType}-model-content`)
                    : null;
                const transitionId = `${Date.now()}-${Math.random()}`;

                content.dataset.collapseTransitionId = transitionId;
                content.classList.add('is-collapsing');
                content.style.maxHeight = `${content.scrollHeight}px`;
                content.getBoundingClientRect();
                content.classList.remove('expanded');
                icon.style.transform = 'rotate(0deg)';
                header.setAttribute('aria-expanded', 'false');
                content.setAttribute('aria-hidden', 'true');
                content.inert = true;   // 收着的、正在收的都不能被 Tab 进去

                window.requestAnimationFrame(() => {
                    if (content.dataset.collapseTransitionId === transitionId) {
                        content.style.maxHeight = '0px';
                    }
                });

                const handleTransitionEnd = event => {
                    if (event.target !== content || event.propertyName !== 'max-height') return;
                    content.removeEventListener('transitionend', handleTransitionEnd);
                    finishModelConfigCollapse(content, pairedContent, transitionId);
                };
                content.addEventListener('transitionend', handleTransitionEnd);
                window.setTimeout(() => {
                    content.removeEventListener('transitionend', handleTransitionEnd);
                    finishModelConfigCollapse(content, pairedContent, transitionId);
                }, 360);
            } else {
                delete content.dataset.collapseTransitionId;
                content.classList.remove('is-collapsing');
                content.style.removeProperty('max-height');
                content.classList.add('expanded');
                icon.style.transform = 'rotate(180deg)';
                header.setAttribute('aria-expanded', 'true');
                content.setAttribute('aria-hidden', 'false');
                content.inert = false;
            }
        }

        function navigateToCustomModelConfig(modelType) {
            const expansionPath = MODEL_CONFIG_EXPANSION_PATHS[modelType];
            if (!expansionPath) return false;

            const customApiOptions = document.getElementById('custom-api-options');
            const customApiToggleBtn = document.getElementById('custom-api-toggle-btn');
            if (customApiOptions && window.getComputedStyle(customApiOptions).display === 'none') {
                customApiOptions.style.display = 'block';
                if (customApiToggleBtn) customApiToggleBtn.classList.add('rotated');
            }

            const customApiContainer = document.getElementById('custom-api-container');
            if (customApiContainer && window.getComputedStyle(customApiContainer).display === 'none') {
                customApiContainer.style.display = 'grid';
            }
            // 总开关关着时每张卡自己也藏着：只把要去的那张放出来，开关不替用户动
            const targetCard = document.getElementById(`${expansionPath[0]}-model-content`)?.closest('.model-config-container');
            if (targetCard && window.getComputedStyle(targetCard).display === 'none') {
                targetCard.style.display = 'block';
            }

            let expandedConfig = false;
            expansionPath.forEach(configType => {
                const content = document.getElementById(`${configType}-model-content`);
                if (content && !content.classList.contains('expanded')) {
                    toggleModelConfig(configType);
                    expandedConfig = true;
                }
            });

            const targetType = expansionPath[expansionPath.length - 1];
            const targetContent = document.getElementById(`${targetType}-model-content`);
            const targetHeader = targetContent?.previousElementSibling;
            if (!targetHeader) return false;
            const targetPanel = targetHeader.closest(
                '.nested-model-config-container, .model-config-container'
            ) || targetHeader;

            const prefersReducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
            window.setTimeout(() => {
                targetPanel.scrollIntoView({
                    behavior: prefersReducedMotion ? 'auto' : 'smooth',
                    block: 'center'
                });
            }, expandedConfig ? 320 : 0);

            return true;
        }

        return {
            finishModelConfigCollapse, toggleModelConfig, navigateToCustomModelConfig,
        };
    }

    root.createApiSettingsModelPanels = createApiSettingsModelPanels;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createApiSettingsModelPanels };
    }
})(typeof window !== 'undefined' ? window : globalThis);
