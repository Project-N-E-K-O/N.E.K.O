/* Shared VRM and MMD idle animation multiselect. */
(function (root) {
    'use strict';

    function createModelManagerIdleAnimationPicker({
        window = root, document = window.document, t, normalizeBundledVrmAnimationUrl,
    }) {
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
            closeIdleMultiselects();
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

        function closeIdleMultiselects() {
            document.querySelectorAll('.idle-animation-multiselect').forEach(ms => {
                ms.classList.remove('active', 'open-up', 'open-down');
                ms.querySelector('.multiselect-header')?.setAttribute('aria-expanded', 'false');
            });
        }

        return {
            getSelectedIdleAnimations, setSelectedIdleAnimations,
            updateIdleMultiselectHeader, toggleIdleMultiselect, closeIdleMultiselects,
        };
    }

    root.createModelManagerIdleAnimationPicker = createModelManagerIdleAnimationPicker;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createModelManagerIdleAnimationPicker };
    }
})(typeof window !== 'undefined' ? window : globalThis);
