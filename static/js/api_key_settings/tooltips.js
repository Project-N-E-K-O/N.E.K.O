/* Viewport placement and hover timing for settings hints. */
(function (root) {
    'use strict';

    function createApiSettingsTooltips({
        window = root, document = window.document,
    }) {
        // Tooltip 动态定位功能
        function positionTooltip(iconElement, tooltipElement) {
            const viewportMargin = 20;
            const tooltipGap = 10;
            const iconRect = iconElement.getBoundingClientRect();
            tooltipElement.style.removeProperty('--tooltip-max-height');
            let tooltipRect = tooltipElement.getBoundingClientRect();

            const spaceAbove = Math.max(0, iconRect.top - viewportMargin - tooltipGap);
            const spaceBelow = Math.max(0, window.innerHeight - iconRect.bottom - viewportMargin - tooltipGap);
            let opensBelow = false;

            if (tooltipRect.height > spaceAbove) {
                opensBelow = tooltipRect.height <= spaceBelow || spaceBelow > spaceAbove;
            }

            const availableHeight = opensBelow ? spaceBelow : spaceAbove;
            // The outer card keeps overflow visible so its arrow is not clipped; only
            // the inner content scrolls when neither side can fit the full explanation.
            tooltipElement.style.setProperty(
                '--tooltip-max-height',
                Math.max(0, Math.floor(availableHeight - 2)) + 'px'
            );
            tooltipRect = tooltipElement.getBoundingClientRect();

            let left = iconRect.left + iconRect.width / 2 - tooltipRect.width / 2;
            let top = opensBelow
                ? iconRect.bottom + tooltipGap
                : iconRect.top - tooltipRect.height - tooltipGap;

            let iconCenter = iconRect.left + iconRect.width / 2;

            if (left < viewportMargin) {
                left = viewportMargin;
            }

            if (left + tooltipRect.width > window.innerWidth - viewportMargin) {
                left = window.innerWidth - tooltipRect.width - viewportMargin;
            }

            let arrowLeft = iconCenter - left;
            arrowLeft = Math.max(15, Math.min(arrowLeft, tooltipRect.width - 15));

            if (opensBelow) {
                tooltipElement.setAttribute('data-position', 'bottom');
            } else {
                tooltipElement.setAttribute('data-position', 'top');
            }

            top = Math.max(
                viewportMargin,
                Math.min(top, window.innerHeight - tooltipRect.height - viewportMargin)
            );

            tooltipElement.style.left = left + 'px';
            tooltipElement.style.top = top + 'px';
            tooltipElement.style.setProperty('--arrow-left', arrowLeft + 'px');
        }

        // 初始化所有tooltip
        function initTooltips() {
            const tooltipContainers = document.querySelectorAll('.tooltip-container');

            tooltipContainers.forEach(container => {
                const icon = container.querySelector('.tooltip-icon');
                const tooltip = container.querySelector('.tooltip-content');

                if (!icon || !tooltip) return;

                let hideTimeout = null;

                function cancelHide() {
                    if (hideTimeout !== null) {
                        window.clearTimeout(hideTimeout);
                        hideTimeout = null;
                    }
                }

                // 气泡是 popover，打开时进浏览器的顶层：滚动区上下沿的淡出、屏头、换屏的位移都影响不到它，收着时不参与排版
                function setRaised(raised) {
                    if (typeof tooltip.showPopover !== 'function' || tooltip.matches(':popover-open') === raised) return;
                    if (raised) tooltip.showPopover();
                    else tooltip.hidePopover();
                }

                function scheduleHide() {
                    cancelHide();
                    hideTimeout = window.setTimeout(() => {
                        hideTimeout = null;
                        // 键盘焦点还在问号或气泡上：鼠标只是路过，不收
                        const active = document.activeElement;
                        if (active && container.contains(active) && active.matches(':focus-visible')) return;
                        tooltip.style.opacity = '0';
                        tooltip.style.visibility = 'hidden';
                        setRaised(false);
                    }, 180);
                }

                function showTooltip() {
                    cancelHide();
                    setRaised(true);
                    tooltip.style.visibility = 'visible';
                    tooltip.style.opacity = '0';

                    window.requestAnimationFrame(() => {
                        if (tooltip.style.visibility !== 'visible') return;
                        positionTooltip(icon, tooltip);
                        tooltip.style.opacity = '1';
                    });
                }

                icon.addEventListener('mouseenter', showTooltip);
                icon.addEventListener('mouseleave', scheduleHide);
                // 键盘：焦点到了问号上就打开，离开才收。内容放不下时气泡自己能滚、也能接住焦点，所以听的是整个容器；
                // 鼠标还停在上面时（比如正在气泡里选字）焦点走了不收
                icon.addEventListener('focus', () => {
                    if (tooltip.style.visibility !== 'visible') showTooltip();
                });
                container.addEventListener('focusin', cancelHide);
                container.addEventListener('focusout', () => {
                    // 气泡在顶层里，鼠标停在它上面时外面的容器不算 :hover，两个都要看
                    if (!icon.matches(':hover') && !tooltip.matches(':hover')) scheduleHide();
                });
                tooltip.addEventListener('mouseenter', function () {
                    cancelHide();
                    setRaised(true);
                    tooltip.style.visibility = 'visible';
                    tooltip.style.opacity = '1';
                });
                tooltip.addEventListener('mouseleave', scheduleHide);
            });

            let resizeTimeout;
            window.addEventListener('resize', function () {
                window.clearTimeout(resizeTimeout);
                resizeTimeout = window.setTimeout(() => {
                    const visibleTooltips = document.querySelectorAll('.tooltip-content[style*="visibility: visible"]');
                    visibleTooltips.forEach(tooltip => {
                        const container = tooltip.closest('.tooltip-container');
                        if (container) {
                            const icon = container.querySelector('.tooltip-icon');
                            if (icon) {
                                positionTooltip(icon, tooltip);
                            }
                        }
                    });
                }, 100);
            });
        }

        return {
            positionTooltip, initTooltips,
        };
    }

    root.createApiSettingsTooltips = createApiSettingsTooltips;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createApiSettingsTooltips };
    }
})(typeof window !== 'undefined' ? window : globalThis);
