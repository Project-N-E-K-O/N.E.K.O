/**
 * Shared popup positioning utilities for Live2D/VRM.
 */
(function () {
    if (window.AvatarPopupUI) return;

    // 全局侧面板注册表：确保展开新面板时能顺滑收起其他所有面板
    const _sidePanels = new Set();

    function registerSidePanel(panel) {
        _sidePanels.add(panel);
    }

    function unregisterSidePanel(panel) {
        _sidePanels.delete(panel);
    }

    function getVisibleOverlayRect(element) {
        if (!element) return null;
        const style = window.getComputedStyle(element);
        const computedOpacity = Number.parseFloat(style.opacity || '1');
        const targetOpacity = Number.parseFloat(element.style.opacity || style.opacity || '1');
        if (style.display === 'none' || style.visibility === 'hidden' ||
            (computedOpacity <= 0 && targetOpacity <= 0)) return null;
        const rect = element.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0 ? rect : null;
    }

    function isOverlayVisible(element) {
        return getVisibleOverlayRect(element) !== null;
    }

    function hasVisiblePopup(ownerPrefix = '') {
        const selector = ownerPrefix
            ? `[id^="${ownerPrefix}-popup-"]`
            : '[id*="-popup-"]';
        return Array.from(document.querySelectorAll(selector)).some(isOverlayVisible);
    }

    function hasVisibleSidePanel(ownerPrefix = '') {
        const selector = ownerPrefix
            ? `[data-neko-sidepanel-owner^="${ownerPrefix}-popup-"]`
            : '[data-neko-sidepanel-owner]';
        return Array.from(document.querySelectorAll(selector)).some(isOverlayVisible);
    }

    function hasVisibleSocialHub() {
        const layer = document.querySelector('.neko-social-hub-layer:not([hidden])');
        if (!layer) return false;
        return Array.from(layer.querySelectorAll('.neko-social-hub-panel')).some(isOverlayVisible);
    }

    function hasVisibleOverlay(ownerPrefix = '') {
        // 串门面板与设置 popup 一样依附于当前模型按钮列。无论当前模型前缀是什么，
        // 只要串门仍打开，就要阻止悬浮按钮因鼠标移出模型而自动淡出。
        return hasVisiblePopup(ownerPrefix) || hasVisibleSidePanel(ownerPrefix) || hasVisibleSocialHub();
    }

    function isRectOverlappedByVisibleOverlay(rect, ownerPrefix = '') {
        if (!rect) return false;
        const popupSelector = ownerPrefix
            ? `[id^="${ownerPrefix}-popup-"]`
            : '[id*="-popup-"]';
        const sidePanelSelector = ownerPrefix
            ? `[data-neko-sidepanel-owner^="${ownerPrefix}-popup-"]`
            : '[data-neko-sidepanel-owner]';
        return Array.from(document.querySelectorAll(
            `${popupSelector}, ${sidePanelSelector}, .neko-social-hub-layer:not([hidden]) .neko-social-hub-panel, .neko-social-hub-layer:not([hidden]) .neko-social-hub-presence-menu`
        )).some(element => {
            const overlayRect = getVisibleOverlayRect(element);
            return overlayRect &&
                rect.right > overlayRect.left && rect.left < overlayRect.right &&
                rect.bottom > overlayRect.top && rect.top < overlayRect.bottom;
        });
    }

    function clearSidePanelTimers(panel) {
        if (!panel) return;
        if (typeof window.clearAvatarSidePanelHoverState === 'function') {
            window.clearAvatarSidePanelHoverState(panel);
            return;
        }
        if (panel._collapseTimeout) {
            clearTimeout(panel._collapseTimeout);
            panel._collapseTimeout = null;
        }
        if (panel._hoverCollapseTimer) {
            clearTimeout(panel._hoverCollapseTimer);
            panel._hoverCollapseTimer = null;
        }
        if (panel._visibilitySettledTimer) {
            clearTimeout(panel._visibilitySettledTimer);
            panel._visibilitySettledTimer = null;
        }
        if (typeof panel._stopHoverPointerTracking === 'function') {
            panel._stopHoverPointerTracking();
        }
    }

    /**
     * 立即隐藏除 current 以外的所有侧面板（跳过动画）。
     * 必须在计算新面板位置之前调用，确保旧面板不影响空间判断。
     * 双重查找：注册表 + DOM 查询 data-neko-sidepanel 属性。
     * 同时完全清除位置状态，防止残留 CSS 污染后续定位。
     */
    function collapseOtherSidePanels(current) {
        // 收集所有需要隐藏的面板（注册表 + DOM 双重保障）
        const toHide = new Set();
        for (const panel of _sidePanels) {
            if (panel !== current) toHide.add(panel);
        }
        document.querySelectorAll('[data-neko-sidepanel]').forEach(panel => {
            if (panel !== current) toHide.add(panel);
        });

        for (const panel of toHide) {
            // 清除所有定时器
            clearSidePanelTimers(panel);
            // 立即隐藏 + 彻底清除位置状态，不留任何残影
            if (panel._expandFrameId) {
                cancelAnimationFrame(panel._expandFrameId);
                panel._expandFrameId = null;
            }
            panel._visibilityRevision = (panel._visibilityRevision || 0) + 1;
            if (panel.style.display === 'none') continue;
            panel.style.transition = 'none';
            panel.style.opacity = '0';
            panel.style.display = 'none';
            panel.style.pointerEvents = 'none';
            panel.style.left = '';
            panel.style.right = '';
            panel.style.top = '';
            panel.style.transform = '';
            // 清除 inline transition，让 CSS 定义的 transition 在下次 _expand() 时生效
            panel.style.transition = '';
            // 恢复原始 maxWidth
            if (panel._originalMaxWidth !== undefined) {
                panel.style.maxWidth = panel._originalMaxWidth;
            }
        }
    }

    function toNumber(value, fallback = 0) {
        const n = Number.parseFloat(value);
        return Number.isFinite(n) ? n : fallback;
    }

    function clampOverlayScale(scale) {
        const n = Number.parseFloat(scale);
        if (!Number.isFinite(n) || n <= 0) return 1;
        return Math.max(0.25, Math.min(3, n));
    }

    function parseTransformScale(transform) {
        if (!transform || transform === 'none') return 1;

        const scaleMatch = String(transform).match(/scale\(\s*([^) ,]+)/);
        if (scaleMatch) {
            return clampOverlayScale(scaleMatch[1]);
        }

        const matrixMatch = String(transform).match(/^matrix\(([^)]+)\)$/);
        if (matrixMatch) {
            const values = matrixMatch[1].split(',').map(value => Number.parseFloat(value.trim()));
            if (values.length >= 4 && Number.isFinite(values[0]) && Number.isFinite(values[1])) {
                return clampOverlayScale(Math.hypot(values[0], values[1]));
            }
        }

        const matrix3dMatch = String(transform).match(/^matrix3d\(([^)]+)\)$/);
        if (matrix3dMatch) {
            const values = matrix3dMatch[1].split(',').map(value => Number.parseFloat(value.trim()));
            if (values.length >= 16 && Number.isFinite(values[0]) && Number.isFinite(values[1])) {
                return clampOverlayScale(Math.hypot(values[0], values[1]));
            }
        }

        return 1;
    }

    function getPopupOwnerPrefix(popup) {
        if (!popup || !popup.id) return '';
        const match = String(popup.id).match(/^([a-z0-9]+)-popup-/i);
        return match ? match[1].toLowerCase() : '';
    }

    function getSidePanelOwnerPrefix(container, anchor) {
        const popup = container && container._popupElement ? container._popupElement : null;
        const popupPrefix = getPopupOwnerPrefix(popup);
        if (popupPrefix) return popupPrefix;

        const ownerId = container && typeof container.getAttribute === 'function'
            ? (container.getAttribute('data-neko-sidepanel-owner') || '')
            : '';
        const ownerMatch = ownerId.match(/^([a-z0-9]+)-popup-/i);
        if (ownerMatch) return ownerMatch[1].toLowerCase();

        const idSource = anchor && typeof anchor.id === 'string' ? anchor.id : '';
        const idMatch = idSource.match(/^(live2d|vrm|mmd|pngtuber)-/i);
        if (idMatch) return idMatch[1].toLowerCase();

        const classSource = anchor && typeof anchor.className === 'string' ? anchor.className : '';
        const classMatch = classSource.match(/\b(live2d|vrm|mmd|pngtuber)-/i);
        return classMatch ? classMatch[1].toLowerCase() : '';
    }

    function getFloatingButtonScale(ownerPrefix, popup) {
        let scaledContainer = popup && typeof popup.closest === 'function'
            ? popup.closest('[id$="-floating-buttons"]')
            : null;
        if (!scaledContainer && ownerPrefix) {
            scaledContainer = document.getElementById(`${ownerPrefix}-floating-buttons`);
        }
        if (!scaledContainer) return 1;
        return parseTransformScale(window.getComputedStyle(scaledContainer).transform);
    }

    function getSidePanelScale(container, anchor) {
        const popup = container && container._popupElement ? container._popupElement : null;
        const ownerPrefix = getSidePanelOwnerPrefix(container, anchor);
        return getFloatingButtonScale(ownerPrefix, popup);
    }

    function toLocalCssPx(visualPx, scale) {
        return visualPx / Math.max(clampOverlayScale(scale), 0.001);
    }

    function makePlacementRect(rect) {
        if (!rect) return null;
        const left = Number.isFinite(Number(rect.left)) ? Number(rect.left) : Number(rect.x);
        const top = Number.isFinite(Number(rect.top)) ? Number(rect.top) : Number(rect.y);
        const width = Number(rect.width);
        const height = Number(rect.height);
        if (!Number.isFinite(left) || !Number.isFinite(top) ||
            !Number.isFinite(width) || !Number.isFinite(height)) {
            return null;
        }
        return {
            x: left,
            y: top,
            left,
            top,
            width,
            height,
            right: left + width,
            bottom: top + height
        };
    }

    function getNiriPetPhysicalCropPlacementApi() {
        const api = window.__nekoNiriPetPhysicalCrop;
        if (!api || typeof api.isActive !== 'function') return null;
        try {
            return api.isActive() ? api : null;
        } catch (_) {
            return null;
        }
    }

    function getNiriPetPhysicalCropViewport(api) {
        if (!api || typeof api.getState !== 'function') return null;
        try {
            const state = api.getState();
            const bounds = state && state.virtualBounds;
            const width = Number(bounds && bounds.width);
            const height = Number(bounds && bounds.height);
            if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) return null;
            // [ARCHIVED / ALPHA] 完整「节能模式」已归档（桌面端默认关闭、仅 alpha flag 启用），「节能探身」裁剪期间仍复用此契约。
            // Host contract: N.E.K.O.-PC/src/preload/shared/pet-power-save-crop.js, toCropState().
            return { width, height, isPowerSave: String(state.source || '').startsWith('power-save:') };
        } catch (_) {
            return null;
        }
    }

    function toPlacementRect(rect, api) {
        const normalized = makePlacementRect(rect);
        if (!normalized || !api || typeof api.toVirtualRect !== 'function') return normalized;
        try {
            const virtualRect = api.toVirtualRect({
                x: normalized.left,
                y: normalized.top,
                width: normalized.width,
                height: normalized.height
            });
            return makePlacementRect(virtualRect) || normalized;
        } catch (_) {
            return normalized;
        }
    }

    // Popup entry/exit translations are presentation, not placement. Subtract
    // their viewport vector without cancelling an in-flight CSS transition.
    function getPopupPlacementRect(popup, api = null) {
        const rect = makePlacementRect(popup.getBoundingClientRect());
        const transform = window.getComputedStyle(popup).transform;
        if (transform && transform !== 'none') {
            const motion = new DOMMatrixReadOnly(transform);
            let ancestors = new DOMMatrixReadOnly();
            for (let parent = popup.parentElement; parent; parent = parent.parentElement) {
                const parentTransform = window.getComputedStyle(parent).transform;
                if (parentTransform && parentTransform !== 'none') {
                    ancestors = new DOMMatrixReadOnly(parentTransform).multiply(ancestors);
                }
            }
            rect.left -= ancestors.a * motion.e + ancestors.c * motion.f;
            rect.top -= ancestors.b * motion.e + ancestors.d * motion.f;
        }
        return toPlacementRect(rect, api);
    }

    function getOverlayViewport() {
        const viewport = window.visualViewport;
        const left = viewport ? viewport.offsetLeft : 0;
        const top = viewport ? viewport.offsetTop : 0;
        const width = viewport && viewport.width > 0 ? viewport.width : window.innerWidth;
        const height = viewport && viewport.height > 0 ? viewport.height : window.innerHeight;
        return { left, top, width, height, right: left + width, bottom: top + height };
    }

    function observePopupLayout(popup, onLayout, { anchors = [] } = {}) {
        const toolbar = popup.closest('[id$="-floating-buttons"]');
        const viewport = window.visualViewport;
        let panel = null;
        let panelHeader = null;
        let panelContent = null;
        let buttonNodes = [];
        let frame = null;
        let stopped = false;
        let buttonsDirty = false;
        let lastSignature = '';
        const resizeObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(queue) : null;

        function signature() {
            const view = getOverlayViewport();
            const values = [view.left, view.top, view.width, view.height, popup.dataset.opensLeft];
            const ownerRect = getPopupPlacementRect(popup);
            values.push(ownerRect.left, ownerRect.top, ownerRect.width, ownerRect.height);
            for (const element of [...anchors, ...buttonNodes, panel, panelHeader, panelContent]) {
                if (!element || !element.isConnected) continue;
                const rect = element.getBoundingClientRect();
                values.push(rect.left, rect.top, rect.width, rect.height);
            }
            if (toolbar) values.push(window.getComputedStyle(toolbar).transform);
            return values.join('|');
        }

        function sync() {
            frame = null;
            if (stopped || !popup.isConnected || popup.style.display === 'none' || popup.style.opacity === '0') return;
            if (buttonsDirty) {
                refreshButtons();
                buttonsDirty = false;
            }
            if (signature() === lastSignature) return;
            onLayout();
            if (!stopped) lastSignature = signature();
        }

        function queue() {
            if (!stopped && frame === null) frame = requestAnimationFrame(sync);
        }

        function refreshButtons() {
            if (resizeObserver) buttonNodes.forEach(node => resizeObserver.unobserve(node));
            buttonNodes = toolbar ? Array.from(toolbar.querySelectorAll('[id*="-btn-"], [class$="-trigger-btn"]')) : [];
            if (resizeObserver) buttonNodes.forEach(node => resizeObserver.observe(node));
        }

        function onToolbarMutation(records) {
            const selector = '[id*="-btn-"], [class$="-trigger-btn"]';
            const containsButton = node => node.nodeType === 1
                && (node.matches(selector) || node.querySelector(selector));
            if (records.some(record => !popup.contains(record.target)
                && [...record.addedNodes, ...record.removedNodes].some(containsButton))) {
                buttonsDirty = true;
                queue();
            }
        }

        function onMotionEnd(event) {
            if (event.target !== popup && popup.contains(event.target) && !anchors.includes(event.target)) return;
            if (event.type === 'animationend' || event.propertyName === 'transform') queue();
        }

        // Size changes are observed directly. Descendant style changes such as
        // microphone meters, sliders and hover backgrounds are not layout signals.
        const geometryObserver = new MutationObserver(queue);
        geometryObserver.observe(popup, { attributes: true, attributeFilter: ['style', 'class'] });
        const structureObserver = new MutationObserver(onToolbarMutation);
        if (toolbar) {
            geometryObserver.observe(toolbar, { attributes: true, attributeFilter: ['style', 'class'] });
            structureObserver.observe(toolbar, { childList: true, subtree: true });
            toolbar.addEventListener('transitionend', onMotionEnd);
            toolbar.addEventListener('animationend', onMotionEnd);
        }
        if (resizeObserver) [popup, ...anchors].forEach(node => resizeObserver.observe(node));
        refreshButtons();
        popup.addEventListener('scroll', queue, true);
        window.addEventListener('resize', queue);
        if (viewport) {
            viewport.addEventListener('resize', queue);
            viewport.addEventListener('scroll', queue);
        }
        queue();

        return {
            setPanel(element) {
                if (stopped) return;
                if (resizeObserver) [panel, panelHeader, panelContent].filter(Boolean).forEach(node => resizeObserver.unobserve(node));
                panel = element;
                panelHeader = panel && panel.querySelector('[data-neko-sidepanel-header]');
                panelContent = panel && panel.querySelector('[data-neko-sidepanel-content]');
                if (resizeObserver) [panel, panelHeader, panelContent].filter(Boolean).forEach(node => resizeObserver.observe(node));
                queue();
            },
            disconnect() {
                if (stopped) return;
                stopped = true;
                if (frame !== null) cancelAnimationFrame(frame);
                geometryObserver.disconnect();
                structureObserver.disconnect();
                if (resizeObserver) resizeObserver.disconnect();
                popup.removeEventListener('scroll', queue, true);
                window.removeEventListener('resize', queue);
                if (toolbar) {
                    toolbar.removeEventListener('transitionend', onMotionEnd);
                    toolbar.removeEventListener('animationend', onMotionEnd);
                }
                if (viewport) {
                    viewport.removeEventListener('resize', queue);
                    viewport.removeEventListener('scroll', queue);
                }
            }
        };
    }

    function getBoxInsets(element) {
        const style = window.getComputedStyle(element);
        return {
            width: toNumber(style.paddingLeft) + toNumber(style.paddingRight)
                + toNumber(style.borderLeftWidth) + toNumber(style.borderRightWidth),
            height: toNumber(style.paddingTop) + toNumber(style.paddingBottom)
                + toNumber(style.borderTopWidth) + toNumber(style.borderBottomWidth),
            borderBox: style.boxSizing === 'border-box'
        };
    }

    function formatSidePanelTransform(container, motion = 'none') {
        const scale = clampOverlayScale(container && container.dataset ? container.dataset.nekoUiScale : 1);
        const motionPart = motion && motion !== 'none' ? String(motion) : '';
        const scalePart = Math.abs(scale - 1) > 0.001 ? `scale(${scale})` : '';
        return [motionPart, scalePart].filter(Boolean).join(' ') || 'none';
    }

    function applySidePanelTransform(container, motion = 'none') {
        if (!container || !container.style) return;
        container.style.transform = formatSidePanelTransform(container, motion);
    }

    function resetPopupPosition(popup, options = {}) {
        const left = options.left || '100%';
        const top = options.top || '0';
        popup.style.left = left;
        popup.style.right = 'auto';
        popup.style.top = top;
        popup.style.marginLeft = '8px';
        popup.style.marginRight = '0';
    }

    function positionPopup(popup, options = {}) {
        const buttonId = options.buttonId;
        const buttonPrefix = options.buttonPrefix || 'live2d-btn-';
        const triggerPrefix = options.triggerPrefix || 'live2d-trigger-icon-';
        const rightMargin = Number.isFinite(options.rightMargin) ? options.rightMargin : 20;
        const bottomMargin = Number.isFinite(options.bottomMargin) ? options.bottomMargin : 60;
        const topMargin = Number.isFinite(options.topMargin) ? options.topMargin : 8;
        const gap = Number.isFinite(options.gap) ? options.gap : 8;
        const sidePanelWidth = Number.isFinite(options.sidePanelWidth) ? options.sidePanelWidth : 0;
        const ownerPrefix = getPopupOwnerPrefix(popup) || String(buttonPrefix).replace(/-btn-$/, '');
        const sidePanelScale = getFloatingButtonScale(ownerPrefix, popup);
        const effectiveSidePanelWidth = sidePanelWidth * sidePanelScale;
        const niriCropApi = getNiriPetPhysicalCropPlacementApi();
        const niriViewport = getNiriPetPhysicalCropViewport(niriCropApi);
        const placementApi = niriViewport ? niriCropApi : null;

        const triggerIcon = document.querySelector(`.${triggerPrefix}${buttonId}`);
        const screenWidth = niriViewport ? niriViewport.width : window.innerWidth;
        const screenHeight = niriViewport ? niriViewport.height : window.innerHeight;
        let opensLeft = false;

        // ── 关键修复：先重置到默认右弹位置再测量 ──
        // 防止上一次 opensLeft 残留的 inline styles 干扰溢出检测
        let preserveDirection = options.preserveDirection === true && !!popup.dataset.opensLeft;
        // 上一次两边都放不下、收窄过的面板：先还原宽度再从头算，窗口变宽以后才能恢复原来的样子
        if (popup._placementMaxWidth !== undefined) {
            popup.style.maxWidth = popup._placementMaxWidth;
            delete popup._placementMaxWidth;
            delete popup.dataset.narrowed;
            preserveDirection = false;
        }
        if (!preserveDirection) resetPopupPosition(popup);
        if (buttonId === 'mic' && !placementApi) {
            if (popup._placementMaxHeight === undefined) popup._placementMaxHeight = popup.style.maxHeight;
            popup.style.maxHeight = popup._placementMaxHeight;
            const viewport = getOverlayViewport();
            const insets = getBoxInsets(popup);
            const maxHeight = Math.max(1, toLocalCssPx(viewport.height - topMargin - bottomMargin, sidePanelScale)
                - (insets.borderBox ? 0 : insets.height));
            const originalMax = toNumber(window.getComputedStyle(popup).maxHeight, Infinity);
            popup.style.maxHeight = `${Math.min(originalMax, maxHeight)}px`;
        }
        void popup.offsetHeight; // 强制 reflow，确保测量基于默认位置

        // Horizontal overflow handling.
        let popupRect = getPopupPlacementRect(popup, placementApi);
        const viewport = niriViewport ? { left: 0, top: 0, right: screenWidth, bottom: screenHeight }
            : (buttonId === 'mic' ? getOverlayViewport()
                : { left: 0, top: 0, right: screenWidth, bottom: screenHeight });
        const reservedWidth = effectiveSidePanelWidth > 0 ? gap + effectiveSidePanelWidth : 0;
        if (preserveDirection && (popupRect.left - (popup.dataset.opensLeft === 'true' ? reservedWidth : 0) < viewport.left + topMargin
            || popupRect.right + (popup.dataset.opensLeft === 'true' ? 0 : reservedWidth) > viewport.right - rightMargin)) {
            preserveDirection = false;
            resetPopupPosition(popup);
            popupRect = getPopupPlacementRect(popup, placementApi);
        }
        // 考虑侧面板宽度：如果 popup + gap + 侧面板一起会溢出右边缘，提前选择向左弹出
        // sidePanelWidth 是纯面板宽度（不含 gap），gap 在此处统一添加
        const effectiveRight = effectiveSidePanelWidth > 0
            ? popupRect.right + gap + effectiveSidePanelWidth
            : popupRect.right;
        // 圆钮栏站在她左边（data-nk-side="left"）时，面板优先朝左开，离她更远；左边放不下才朝右。
        const toolbarHost = typeof popup.closest === 'function' ? popup.closest('[id$="-floating-buttons"]') : null;
        const prefersLeft = !!(toolbarHost && toolbarHost.dataset && toolbarHost.dataset.nkSide === 'left');
        const button = document.getElementById(`${buttonPrefix}${buttonId}`);
        const triggerButton = triggerIcon && triggerIcon.parentElement ? triggerIcon.parentElement : null;
        const applyOpensLeft = () => {
            const buttonWidth = button ? button.offsetWidth : 48;
            popup.style.left = 'auto';
            popup.style.right = '0';
            popup.style.marginLeft = '0';
            // 从 popup 定位容器的右边缘到按钮（或展开小钮，取更靠左的那个）左边缘的实际距离，确保面板不遮挡它们
            // 注意：popup 在 transform:scale(X) 容器内，getBoundingClientRect 返回视觉坐标（已缩放），
            // 但 CSS margin 作用于本地坐标系（未缩放），需要除以 scale 转换
            let rightClearance = buttonWidth + gap;
            if (button && popup.parentElement) {
                const parentRect = popup.parentElement.getBoundingClientRect();
                const buttonRect = button.getBoundingClientRect();
                const triggerRect = triggerButton ? triggerButton.getBoundingClientRect() : null;
                let anchorLeft = triggerRect && triggerRect.width > 0
                    ? Math.min(buttonRect.left, triggerRect.left)
                    : buttonRect.left;
                // 栏镜像到她左边时，麦克风的展开小钮比圆钮更靠外：整栏的左缘都要让出来，面板才不会压住它
                if (prefersLeft && toolbarHost) {
                    anchorLeft = Math.min(anchorLeft, toolbarHost.getBoundingClientRect().left);
                }
                rightClearance = toLocalCssPx(parentRect.right - anchorLeft, sidePanelScale) + gap;
            }
            popup.style.marginRight = `${Math.max(rightClearance, 0)}px`;
        };
        const applyOpensRight = () => {
            popup.style.left = popup.style.left && popup.style.left !== 'auto' ? popup.style.left : '100%';
            popup.style.right = 'auto';
            // 镜像布局下按钮在展开小钮的右边：从定位容器右缘再让出按钮，面板才不会压住它
            let leftClearance = gap;
            if (button && popup.parentElement) {
                const parentRect = popup.parentElement.getBoundingClientRect();
                const buttonRect = button.getBoundingClientRect();
                leftClearance += Math.max(0, toLocalCssPx(buttonRect.right - parentRect.right, sidePanelScale));
            }
            popup.style.marginLeft = `${leftClearance}px`;
            popup.style.marginRight = '0';
        };
        // 两边都放不下（手机宽度）：挑空地大的一边，面板收窄到那块空地里，不盖住圆钮。返回是否朝左。
        const fitIntoWiderSide = () => {
            // 离窗口边留 8px 就够：这里每一像素都要给面板。侧面板不预留，窄窗口里它叠在面板的上方或下方
            const edge = topMargin;
            applyOpensLeft();
            const leftRect = getPopupPlacementRect(popup, placementApi);
            applyOpensRight();
            const rightRect = getPopupPlacementRect(popup, placementApi);
            const roomLeft = leftRect.right - (viewport.left + edge);
            const roomRight = (viewport.right - edge) - rightRect.left;
            const goLeft = roomLeft > roomRight;
            const room = Math.max(roomLeft, roomRight, 0);
            if (goLeft) applyOpensLeft();
            if (rightRect.width <= room) return goLeft;

            const insets = getBoxInsets(popup);
            popup._placementMaxWidth = popup.style.maxWidth;
            popup.dataset.narrowed = 'true';   // 样式按它给里面的字腾地方
            popup.style.maxWidth = `${Math.max(0, toLocalCssPx(room, sidePanelScale)
                - (insets.borderBox ? 0 : insets.width))}px`;
            // 宽度写死、收不窄的面板（语音面板）只能整个往里挪：宁可压住圆钮，也不能开到屏幕外面
            const fitted = getPopupPlacementRect(popup, placementApi);
            const shift = goLeft
                ? Math.max(0, viewport.left + edge - fitted.left)
                : Math.min(0, Math.max(viewport.right - edge - fitted.right, viewport.left + edge - fitted.left));
            const side = goLeft ? 'marginRight' : 'marginLeft';
            const inward = toLocalCssPx(goLeft ? -shift : shift, sidePanelScale);
            popup.style[side] = `${toNumber(popup.style[side]) + inward}px`;
            return goLeft;
        };
        if (preserveDirection) {
            opensLeft = popup.dataset.opensLeft === 'true';
        } else {
            const overflowsRight = effectiveRight > viewport.right - rightMargin;
            let goLeft = overflowsRight;
            if (prefersLeft && !overflowsRight) {
                // 先按朝左摆好再量：左边（连同给侧面板预留的宽度）放得下就朝左
                applyOpensLeft();
                const leftRect = getPopupPlacementRect(popup, placementApi);
                goLeft = leftRect.left - reservedWidth >= viewport.left + topMargin;
                if (!goLeft) resetPopupPosition(popup);
            }
            if (goLeft) {
                applyOpensLeft();
                if (getPopupPlacementRect(popup, placementApi).left < viewport.left) goLeft = fitIntoWiderSide();
            } else {
                applyOpensRight();
            }
            opensLeft = goLeft;
            if (triggerIcon) triggerIcon.style.transform = goLeft ? 'rotate(180deg)' : 'rotate(0deg)';
        }

        popup.dataset.opensLeft = String(opensLeft);

        // Vertical overflow handling.
        popupRect = getPopupPlacementRect(popup, placementApi);
        const currentTop = toNumber(popup.style.top, 0);
        let nextTop = currentTop;
        if (popupRect.bottom > viewport.bottom - bottomMargin) {
            nextTop -= toLocalCssPx(popupRect.bottom - (viewport.bottom - bottomMargin), sidePanelScale);
        }
        popup.style.top = `${nextTop}px`;

        popupRect = getPopupPlacementRect(popup, placementApi);
        if (popupRect.top < viewport.top + topMargin) {
            popup.style.top = `${toNumber(popup.style.top, 0) + toLocalCssPx(viewport.top + topMargin - popupRect.top, sidePanelScale)}px`;
        }

        return { opensLeft };
    }

    /**
     * 获取所有浮动按钮的包围盒（禁区）。
     * 返回 { left, right, top, bottom, hasButtons }。
     * 优先扫描单个按钮元素；若按钮元素不可见，回退到按钮容器元素。
     * ownerPrefix: 可选，'vrm' 或 'live2d'，只扫描当前系统的按钮，避免多系统按钮混入导致包围盒偏移。
     */
    function getButtonZone(ownerPrefix, placementApi = null) {
        let left = Infinity, right = -Infinity, top = Infinity, bottom = -Infinity;
        let hasButtons = false;

        // 按系统前缀过滤按钮选择器
        const selector = ownerPrefix
            ? `[id^="${ownerPrefix}-btn-"]`
            : '[id^="vrm-btn-"], [id^="live2d-btn-"], [id^="mmd-btn-"], [id^="pngtuber-btn-"]';

        // 第一优先级：扫描所有单个按钮
        const allBtns = document.querySelectorAll(selector);
        for (const btn of allBtns) {
            const r = toPlacementRect(btn.getBoundingClientRect(), placementApi);
            if (r.width === 0 || r.height === 0) continue;
            hasButtons = true;
            if (r.left < left) left = r.left;
            if (r.right > right) right = r.right;
            if (r.top < top) top = r.top;
            if (r.bottom > bottom) bottom = r.bottom;
        }

        // 第二优先级：单个按钮找不到时，回退到按钮容器
        if (!hasButtons) {
            const containerSelector = ownerPrefix
                ? `#${ownerPrefix}-floating-buttons`
                : '#live2d-floating-buttons, #vrm-floating-buttons, [id$="-floating-buttons"]';
            const containers = document.querySelectorAll(containerSelector);
            for (const c of containers) {
                if (c.style.display === 'none' || !c.offsetWidth) continue;
                const r = toPlacementRect(c.getBoundingClientRect(), placementApi);
                if (r.width === 0 || r.height === 0) continue;
                hasButtons = true;
                if (r.left < left) left = r.left;
                if (r.right > right) right = r.right;
                if (r.top < top) top = r.top;
                if (r.bottom > bottom) bottom = r.bottom;
            }
        }

        return { left, right, top, bottom, hasButtons };
    }

    function getOverlayButtonRects(ownerPrefix) {
        const prefixes = ownerPrefix ? [ownerPrefix] : ['live2d', 'vrm', 'mmd'];
        const selector = prefixes.map(prefix =>
            `[id^="${prefix}-btn-"], .${prefix}-trigger-btn`).join(', ');
        return Array.from(document.querySelectorAll(selector))
            .map(getVisibleOverlayRect).filter(Boolean);
    }

    function rectsOverlap(a, b) {
        return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
    }

    function restoreSidePanelConstraints(container) {
        for (const property of ['maxWidth', 'maxHeight', 'overflowY']) {
            const key = '_original' + property[0].toUpperCase() + property.slice(1);
            if (container[key] === undefined) container[key] = container.style[property];
            else container.style[property] = container[key];
        }
    }

    function getSidePanelMinimumHeight(container, insets, scale, naturalHeight) {
        const header = container.querySelector('[data-neko-sidepanel-header]');
        const body = container.querySelector('[data-neko-sidepanel-body]');
        if (!header || !body) return Math.min(naturalHeight, 80 * scale);
        const controls = Array.from(body.querySelectorAll('button, input, select, textarea, [role="switch"]'));
        const controlHeight = controls.map(control => {
            const visibleControl = control.closest('label') || control;
            return visibleControl.getBoundingClientRect().height;
        }).find(height => height > 1) || 0;
        const contentHeight = Math.min(body.scrollHeight, Math.max(36, controlHeight));
        const gap = toNumber(window.getComputedStyle(container).rowGap);
        // offsetHeight 不含外边距：抬头下面那条空隙也占高度，漏算的话正文会少掉这几像素，放不下一整行控件
        const headerStyle = window.getComputedStyle(header);
        const headerHeight = header.offsetHeight + toNumber(headerStyle.marginTop) + toNumber(headerStyle.marginBottom);
        const footer = container.querySelector('[data-neko-sidepanel-footer]');
        const footerHeight = footer ? footer.offsetHeight + gap : 0;
        return (headerHeight + insets.height + gap + contentHeight + footerHeight) * scale;
    }

    function positionAdaptiveSidePanel(container, anchor, options) {
        const gap = Number.isFinite(options.gap) ? options.gap : 12;
        const edge = Number.isFinite(options.edgeMargin) ? options.edgeMargin : 8;
        const bottomSafe = Number.isFinite(options.bottomSafe) ? options.bottomSafe : 60;
        const popup = container._popupElement || anchor;
        const scale = getSidePanelScale(container, anchor);
        const viewport = getOverlayViewport();
        const owner = getPopupPlacementRect(popup);
        const ownerVisual = popup.getBoundingClientRect();
        const anchorVisual = anchor.getBoundingClientRect();
        const anchorTop = anchorVisual.top + owner.top - ownerVisual.top;
        const buttons = getOverlayButtonRects(getSidePanelOwnerPrefix(container, anchor));
        const prefersLeft = popup.dataset.opensLeft !== 'false';
        const mobile = typeof window.isMobileWidth === 'function'
            ? window.isMobileWidth() : window.innerWidth <= 768;
        const clamp = (value, min, max) => Math.max(min, Math.min(value, Math.max(min, max)));
        const leftEdge = viewport.left + edge;
        const rightEdge = Math.max(leftEdge + 1, viewport.right - edge);
        const topEdge = viewport.top + edge;

        container.dataset.nekoUiScale = String(scale);
        container.dataset.niriPhysicalCropPositioned = 'false';
        container.style.transformOrigin = 'left top';
        container.style.transform = 'none';
        restoreSidePanelConstraints(container);
        const insets = getBoxInsets(container);
        const setWidth = width => {
            container.style.maxWidth = `${Math.max(1, width / scale - (insets.borderBox ? 0 : insets.width))}px`;
        };
        setWidth(rightEdge - leftEdge);
        const naturalWidth = container.offsetWidth * scale;
        const naturalHeight = container.offsetHeight * scale;
        const minHeight = getSidePanelMinimumHeight(container, insets, scale, naturalHeight);
        // Retain the existing footer clearance unless it would eliminate the
        // header and first control. Tiny windows may use the remaining viewport.
        const bottomEdge = Math.min(viewport.bottom - edge,
            Math.max(viewport.bottom - bottomSafe, topEdge + minHeight));
        const heightLimit = Math.max(1, bottomEdge - topEdge);
        const minWidth = Math.min(naturalWidth, 240 * scale);
        const originalHeight = toNumber(window.getComputedStyle(container).maxHeight, Infinity);
        const measurements = new Map();

        function applySizeLimits(width, height) {
            setWidth(width);
            const maxHeight = height / scale - (insets.borderBox ? 0 : insets.height);
            container.style.maxHeight = `${Math.max(1, Math.min(originalHeight, maxHeight))}px`;
        }

        function measure(width, height) {
            if (!measurements.has(width)) {
                // Wrapping and the minimum usable height depend on width, not
                // on the free region's height. Measure once, then fit in memory.
                setWidth(width);
                container.style.maxHeight = container._originalMaxHeight;
                const rect = container.getBoundingClientRect();
                measurements.set(width, { width: rect.width * scale, height: rect.height * scale,
                    minHeight: getSidePanelMinimumHeight(container, insets, scale, naturalHeight) });
            }
            const size = measurements.get(width);
            const minimumBoxHeight = (insets.borderBox ? 1 : insets.height + 1) * scale;
            return { ...size, height: Math.min(size.height, Math.max(minimumBoxHeight, height)) };
        }

        function sideCandidate(left) {
            let boundary = left ? owner.left - gap : owner.right + gap;
            for (let attempt = 0; attempt <= buttons.length; attempt++) {
                const available = left ? boundary - leftEdge : rightEdge - boundary;
                if (available < minWidth - 0.5) return null;
                const size = measure(Math.min(naturalWidth, available), heightLimit);
                if (size.height < size.minHeight - 0.5) return null;
                const x = left ? boundary - size.width : boundary;
                const y = clamp(anchorTop, topEdge, bottomEdge - size.height);
                const rect = { left: x, right: x + size.width, top: y, bottom: y + size.height };
                const collisions = buttons.filter(button => rectsOverlap(rect, button));
                if (!collisions.length) return { x, y, ...size, left, placement: 'side' };
                // Move past only the buttons that this candidate actually hits.
                boundary = left ? Math.min(...collisions.map(button => button.left - gap))
                    : Math.max(...collisions.map(button => button.right + gap));
            }
            return null;
        }

        function stackedCandidate() {
            const size = measure(naturalWidth, heightLimit);
            const x = clamp(owner.left, leftEdge, rightEdge - size.width);
            const blockers = [owner, ...buttons].filter(rect => x < rect.right && x + size.width > rect.left);
            const blockedTop = Math.min(...blockers.map(rect => rect.top));
            const blockedBottom = Math.max(...blockers.map(rect => rect.bottom));
            const above = Math.max(0, blockedTop - gap - topEdge);
            const below = Math.max(0, bottomEdge - blockedBottom - gap);
            const useBelow = below >= size.height || (above < size.height && below >= above);
            const available = useBelow ? below : above;
            if (available < size.minHeight - 0.5) return null;
            const fitted = measure(naturalWidth, available);
            if (fitted.height < fitted.minHeight - 0.5) return null;
            return { x, y: useBelow ? blockedBottom + gap : blockedTop - gap - fitted.height,
                ...fitted, left: prefersLeft, placement: useBelow ? 'below' : 'above' };
        }

        function compactCandidate(regionBottom) {
            // Only when neither side nor the stack is usable may the panel
            // overlap its owner. Search free viewport regions around the actual
            // buttons; this still keeps the close button and scroll body usable.
            const xEdges = [leftEdge, rightEdge];
            for (const button of buttons) {
                xEdges.push(clamp(button.left - gap, leftEdge, rightEdge),
                    clamp(button.right + gap, leftEdge, rightEdge));
            }
            const edges = [...new Set(xEdges)].sort((a, b) => a - b);
            let best = null;
            for (let i = 0; i < edges.length - 1; i++) {
                for (let j = i + 1; j < edges.length; j++) {
                    const width = Math.min(naturalWidth, edges[j] - edges[i]);
                    if (width < Math.min(naturalWidth, 80 * scale)) continue;
                    const x = clamp(owner.left, edges[i], edges[j] - width);
                    const blockers = buttons.filter(rect => x < rect.right && x + width > rect.left)
                        .sort((a, b) => a.top - b.top);
                    let start = topEdge;
                    const spaces = [];
                    for (const rect of blockers) {
                        if (rect.bottom <= topEdge || rect.top >= regionBottom) continue;
                        spaces.push([start, Math.min(regionBottom, rect.top - gap)]);
                        start = Math.max(start, rect.bottom + gap);
                    }
                    spaces.push([start, regionBottom]);
                    for (const [top, bottom] of spaces) {
                        if (bottom <= top) continue;
                        const size = measure(width, bottom - top);
                        if (size.height < size.minHeight - 0.5) continue;
                        const y = clamp(anchorTop, top, bottom - size.height);
                        const distance = Math.abs(x - owner.left) + Math.abs(y - anchorTop);
                        const score = size.width * size.height - distance;
                        if (!best || score > best.score) best = { x, y, ...size, score,
                            left: x < owner.left, placement: 'compact' };
                    }
                }
            }
            return best;
        }

        const placement = (mobile ? stackedCandidate() : null)
            || sideCandidate(prefersLeft) || sideCandidate(!prefersLeft)
            || stackedCandidate() || compactCandidate(bottomEdge)
            || compactCandidate(viewport.bottom - edge);
        // Best effort only when the viewport cannot hold a header/control row.
        // All ordinary candidates above enforce the measured minimum height.
        const chosen = placement || { x: leftEdge, y: topEdge,
            width: Math.min(naturalWidth, rightEdge - leftEdge), height: heightLimit,
            left: prefersLeft, placement: 'compact' };
        applySizeLimits(chosen.width, chosen.height);
        container.style.left = `${chosen.x}px`;
        container.style.right = 'auto';
        container.style.top = `${chosen.y}px`;
        container.style.overflowY = 'auto';
        container.dataset.goLeft = String(chosen.left);
        container.dataset.goDown = String(chosen.placement === 'below');
        container.dataset.placement = chosen.placement;
        applySidePanelTransform(container, 'none');
    }

    /**
     * 定位侧面板：默认沿用设置菜单的级联布局；adaptivePlacement 在
     * 当前侧不可用时尝试按钮外侧、上下空间及可滚动的紧凑布局。
     * 默认级联布局的原则：
     *   1. 面板绝不能覆盖浮动按钮
     *   2. 方向由 positionPopup 的溢出检测决定（popup.dataset.opensLeft），不再独立猜测
     *   3. 水平锚点基于 popup 的实际位置（popupRect），不再基于按钮区域
     *   4. getButtonZone 仅作碰撞检测兜底
     *
     * container: 侧面板元素（position: fixed, 挂在 document.body）
     * anchor: 触发菜单项元素（用于垂直参考）
     */
    function positionSidePanel(container, anchor, options = {}, checkAfterAnimation = true) {
        const positionRevision = (container._nekoPositionRevision || 0) + 1;
        container._nekoPositionRevision = positionRevision;
        if (container._nekoPositionCheckTimer != null) {
            clearTimeout(container._nekoPositionCheckTimer);
            container._nekoPositionCheckTimer = null;
        }
        // Voice action panels opt in; preserve established settings layouts and
        // the compositor-owned virtual coordinates used by Niri physical crop.
        if (options.adaptivePlacement && !getNiriPetPhysicalCropViewport(getNiriPetPhysicalCropPlacementApi())) {
            positionAdaptiveSidePanel(container, anchor, options);
            return;
        }
        delete container.dataset.placement;
        const gap = Number.isFinite(options.gap) ? options.gap : 12;
        const edgeMargin = Number.isFinite(options.edgeMargin) ? options.edgeMargin : 8;
        const bottomSafe = Number.isFinite(options.bottomSafe) ? options.bottomSafe : 60;
        const panelScale = getSidePanelScale(container, anchor);
        container.dataset.nekoUiScale = String(panelScale);
        container.style.transformOrigin = 'left top';

        // ── Step 0：彻底清除上一次定位残留 ──
        container.style.left = '';
        container.style.right = '';
        container.style.top = '';
        container.style.transform = 'none';
        restoreSidePanelConstraints(container);
        void container.offsetHeight; // 强制 reflow，基于干净状态测量尺寸

        // ── Step 0.5：手机端特殊处理：向下展开而非向左/向右 ──
        // Electron Pet 窗口永不进入手机模式，统一走 canonical 谓词。
        const screenWidth = window.innerWidth;
        const niriCropApi = getNiriPetPhysicalCropPlacementApi();
        const niriViewport = getNiriPetPhysicalCropViewport(niriCropApi);
        const placementApi = niriViewport ? niriCropApi : null;
        const isNiriPetPhysicalCrop = !!placementApi;
        // Power-save crop shares the virtual coordinate API, but its menus
        // still follow the popup direction and fit within the full screen.
        const preserveCropPlacement = isNiriPetPhysicalCrop && !niriViewport.isPowerSave;
        const isMobile = !isNiriPetPhysicalCrop && (typeof window.isMobileWidth === 'function' ? window.isMobileWidth() : (screenWidth <= 768));
        let goDown = isMobile;

        // ── Step 1：从 popup 获取方向（取代 getButtonZone 启发式） ──
        const popup = container._popupElement;
        // 如果 opensLeft 未设置，默认为 true（保守策略：面板放在按钮左侧）
        // 手机端忽略此设置，始终向下展开
        const goLeft = preserveCropPlacement
            ? false
            : (popup ? (popup.dataset.opensLeft === 'true' || !popup.dataset.opensLeft) : true);
        container.dataset.goLeft = String(goLeft);
        container.dataset.niriPhysicalCropPositioned = 'false';

        // ── Step 2：基于 popup 实际位置定位（取代基于 button zone 定位） ──
        const popupRect = toPlacementRect(popup ? popup.getBoundingClientRect() : anchor.getBoundingClientRect(), placementApi);
        const anchorRect = toPlacementRect(anchor.getBoundingClientRect(), placementApi);
        const screenW = niriViewport ? niriViewport.width : window.innerWidth;
        const screenH = niriViewport ? niriViewport.height : window.innerHeight;
        const insets = getBoxInsets(container);
        const toPanelMaxWidth = width => Math.max(0,
            toLocalCssPx(width, panelScale) - (insets.borderBox ? 0 : insets.width));
        if (!preserveCropPlacement) {
            // Bound the rendered width, including the shared UI scale.
            const viewportWidth = Math.max(1, toPanelMaxWidth(screenW - edgeMargin * 2));
            const originalMax = parseFloat(getComputedStyle(container).maxWidth);
            container.style.maxWidth = `${Number.isFinite(originalMax) ? Math.min(originalMax, viewportWidth) : viewportWidth}px`;
        }
        const viewportMaxWidth = container.style.maxWidth;
        let panelW = container.offsetWidth * panelScale;
        let panelH = container.offsetHeight * panelScale;
        const sideSpace = goLeft ? popupRect.left - gap - edgeMargin
            : screenW - popupRect.right - gap - edgeMargin;
        if (!preserveCropPlacement && sideSpace < Math.min(240 * panelScale, panelW)) {
            goDown = true;
        }
        container.dataset.goDown = String(goDown);
        let entryMotion = 'translateX(-6px)';

        // 从 popup ID 推断系统前缀，用于过滤 getButtonZone
        const popupId = popup ? popup.id : '';
        const ownerPrefixMatch = popupId.match(/^(live2d|vrm|mmd|pngtuber)-/);
        const ownerPrefix = ownerPrefixMatch ? ownerPrefixMatch[1] : '';

        function positionSidePanelVertically() {
            // Width limits may wrap content; clamp with the rendered height.
            panelH = container.offsetHeight * panelScale;
            let topVal = anchorRect.top;
            if (topVal + panelH > screenH - bottomSafe) topVal = screenH - bottomSafe - panelH;
            if (topVal < edgeMargin) topVal = edgeMargin;
            container.style.top = `${topVal}px`;
        }

        function positionStackedPanel(buttonZone) {
            // Discard side-only constraints before measuring the stacked panel.
            container.style.maxWidth = viewportMaxWidth;
            panelW = container.offsetWidth * panelScale;
            panelH = container.offsetHeight * panelScale;
            let panelLeft = Math.max(edgeMargin, popupRect.left);
            if (panelLeft + panelW > screenW - edgeMargin) {
                panelLeft = edgeMargin;
            }
            let blockedTop = popupRect.top;
            let blockedBottom = popupRect.bottom;
            if (buttonZone && buttonZone.hasButtons
                && panelLeft + panelW > buttonZone.left && panelLeft < buttonZone.right) {
                blockedTop = Math.min(blockedTop, buttonZone.top);
                blockedBottom = Math.max(blockedBottom, buttonZone.bottom);
            }
            const above = Math.max(0, blockedTop - gap - edgeMargin);
            const below = Math.max(0, screenH - bottomSafe - blockedBottom - gap);
            const placeBelow = below >= panelH || (above < panelH && below >= above);
            const availableHeight = placeBelow ? below : above;
            // Fit the content into a free region instead of clamping a tall
            // panel across its owner. These limits are restored on reposition.
            const style = window.getComputedStyle(container);
            const verticalInsets = style.boxSizing === 'border-box' ? 0
                : parseFloat(style.paddingTop) + parseFloat(style.paddingBottom)
                    + parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
            container.style.maxHeight = `${Math.max(0, toLocalCssPx(Math.min(panelH, availableHeight), panelScale) - verticalInsets)}px`;
            container.style.overflowY = 'auto';
            panelH = container.offsetHeight * panelScale;
            const panelTop = placeBelow ? blockedBottom + gap : blockedTop - gap - panelH;
            container.style.left = `${panelLeft}px`;
            container.style.right = 'auto';
            container.style.top = `${Math.max(edgeMargin, panelTop)}px`;
        }

        if (goDown) {
            positionStackedPanel(getButtonZone(ownerPrefix, placementApi));
            entryMotion = 'translateY(-6px)';
        } else if (goLeft) {
            // popup 向左弹出 → 侧面板放在 popup 的左侧（更远离按钮）
            let panelRight = popupRect.left - gap;
            let panelLeft = panelRight - panelW;

            // 超出屏幕左边缘时限制
            if (panelLeft < edgeMargin) {
                panelLeft = edgeMargin;
                container.style.maxWidth = `${toPanelMaxWidth(panelRight - edgeMargin)}px`;
            }
            container.style.left = `${panelLeft}px`;
            container.style.right = 'auto';
            entryMotion = 'translateX(6px)';
        } else {
            // popup 向右弹出 → 侧面板放在 popup 的右侧（更远离按钮）
            let panelLeft = popupRect.right + gap;

            // 超出屏幕右边缘时限制
            if (panelLeft + panelW > screenW - edgeMargin) {
                container.style.maxWidth = `${toPanelMaxWidth(screenW - edgeMargin - panelLeft)}px`;
            }
            container.style.left = `${panelLeft}px`;
            container.style.right = 'auto';
            entryMotion = 'translateX(-6px)';
        }
        applySidePanelTransform(container, entryMotion);

        // ── Step 3：垂直定位（对齐 anchor）── 非手机端执行
        if (!goDown) positionSidePanelVertically();

        if (isNiriPetPhysicalCrop) {
            container.dataset.niriPhysicalCropPositioned = 'true';
            if (preserveCropPlacement) return;
        }

        // ── Step 4：按钮禁区安全验证（降级为 fallback，不再是主逻辑）── 非手机端执行
        const zone = getButtonZone(ownerPrefix, placementApi);
        if (zone.hasButtons) {
            const savedTransform = container.style.transform;
            applySidePanelTransform(container, 'none');
            void container.offsetHeight;
            const pr = toPlacementRect(container.getBoundingClientRect(), placementApi);
            container.style.transform = savedTransform;

            const overlapsH = pr.right > zone.left && pr.left < zone.right;
            const overlapsV = pr.bottom > zone.top && pr.top < zone.bottom;

            if (overlapsH && overlapsV) {
                // 紧急修正：强制推到按钮对侧
                const availableSideWidth = goLeft ? zone.left - gap - edgeMargin
                    : screenW - edgeMargin - zone.right - gap;
                if (goDown || availableSideWidth < Math.min(240 * panelScale, panelW)) {
                    goDown = true;
                    container.dataset.goDown = 'true';
                    positionStackedPanel(zone);
                } else if (goLeft) {
                    container.style.left = `${edgeMargin}px`;
                    container.style.maxWidth = `${toPanelMaxWidth(zone.left - gap - edgeMargin)}px`;
                } else {
                    container.style.left = `${zone.right + gap}px`;
                    container.style.maxWidth = `${toPanelMaxWidth(screenW - edgeMargin - zone.right - gap)}px`;
                }
                if (!goDown) positionSidePanelVertically();
            }
        }

        // ── Step 5：动画结束后二次验证（自愈机制）── 非手机端执行
        // 在动画完成后再次检查是否覆盖按钮，修正任何因动画/时序导致的偏差
        // A delayed correction may remeasure once, but must not start a timer loop.
        if (!checkAfterAnimation) return;
        const _containerRef = container;
        const _ownerPrefix = ownerPrefix;
        const _goLeft = goLeft;
        const _goDown = goDown;
        const _gap = gap;
        const _edgeMargin = edgeMargin;
        const _screenW = screenW;
        container._nekoPositionCheckTimer = setTimeout(() => {
            if (_containerRef._nekoPositionRevision !== positionRevision) return;
            _containerRef._nekoPositionCheckTimer = null;
            if (!_containerRef.isConnected || _containerRef.style.display === 'none' || _containerRef.style.opacity === '0') return;
            // Crop activation and display changes can invalidate the captured
            // coordinate space. Remeasure once with the current host state.
            const currentCropApi = getNiriPetPhysicalCropPlacementApi();
            const currentViewport = getNiriPetPhysicalCropViewport(currentCropApi);
            if ((currentViewport ? currentCropApi : null) !== placementApi
                || (currentViewport ? currentViewport.width : window.innerWidth) !== screenW
                || (currentViewport ? currentViewport.height : window.innerHeight) !== screenH) {
                positionSidePanel(_containerRef, anchor, options, false);
                applySidePanelTransform(_containerRef, 'none');
                return;
            }
            const z = getButtonZone(_ownerPrefix, placementApi);
            if (!z.hasButtons) return;
            const r = toPlacementRect(_containerRef.getBoundingClientRect(), placementApi);
            const oH = r.right > z.left && r.left < z.right;
            const oV = r.bottom > z.top && r.top < z.bottom;
            if (oH && oV) {
                const availableSideWidth = _goLeft ? z.left - _gap - _edgeMargin
                    : _screenW - _edgeMargin - z.right - _gap;
                if (_goDown || availableSideWidth < Math.min(240 * panelScale, panelW)) {
                    positionSidePanel(_containerRef, anchor, options, false);
                } else if (_goLeft) {
                    _containerRef.style.left = `${_edgeMargin}px`;
                    _containerRef.style.maxWidth = `${toPanelMaxWidth(z.left - _gap - _edgeMargin)}px`;
                    positionSidePanelVertically();
                } else {
                    _containerRef.style.left = `${z.right + _gap}px`;
                    _containerRef.style.maxWidth = `${toPanelMaxWidth(_screenW - _edgeMargin - z.right - _gap)}px`;
                    positionSidePanelVertically();
                }
                applySidePanelTransform(_containerRef, 'none');
            }
        }, 300);
    }

    // ── 圆钮栏的站位（Live2D / VRM / MMD / PNGTuber 共用）──
    // 圆钮栏站在她的外侧：她在屏幕右半边时站她左边，在左半边时站她右边，面板再往外开，不盖住她。
    const TOOLBAR_SIDE_HYSTERESIS = 0.06;   // 中线两侧各 6% 屏宽内保持原来的一侧，拖过中线时不来回跳
    const TOOLBAR_EDGE_INSET = 0.18;        // 从她的包围盒边缘往里收一点：包围盒通常比看得见的身体宽
    const TOOLBAR_FALLBACK_WIDTH = 70;      // 栏还没显示、量不到宽度时的估计值（圆钮 48 + 展开小钮）
    const TOOLBAR_ORB_SIZE = 48;
    const TOOLBAR_LOCK_GAP = 14;
    const TOOLBAR_LOCK_SIZE = 32;

    // 圆钮固定大小，不再跟着模型缩放（原来小模型下按钮会缩到 24px，看不清也点不准）。
    function getToolbarScale() {
        return 1;
    }

    // 锁挂在栏的正下方，是栏的一部分：栏贴到屏幕下边缘时要给它留出位置（锁的高度加间距），
    // 否则锁被屏幕边缘顶住、栏还在往下走，锁就压到最后一颗圆钮上了。
    function getToolbarLockReserve(scale) {
        const factor = Number(scale) > 0 ? Number(scale) : 1;
        return (TOOLBAR_LOCK_SIZE + TOOLBAR_LOCK_GAP) * factor;
    }

    // 临时构图可把形象移过中线。只保留原侧，圆钮和锁仍按每帧的真实边界定位。
    const toolbarSidePins = new WeakMap();

    function pinToolbarSide(host, originalCenterX, viewportWidth) {
        if (!host?.dataset) return () => {};
        let pin = toolbarSidePins.get(host);
        if (!pin) {
            let side = host.dataset.nkSide;
            if (side !== 'left' && side !== 'right') {
                if (!Number.isFinite(originalCenterX) || !(viewportWidth > 0)) return () => {};
                side = resolveToolbarSide(host, originalCenterX, viewportWidth);
            }
            pin = { side, count: 0 };
            toolbarSidePins.set(host, pin);
        }
        pin.count++;
        let released = false;
        return () => {
            if (released) return;
            released = true;
            if (--pin.count === 0) toolbarSidePins.delete(host);
        };
    }

    function resolveToolbarSide(host, modelCenterX, viewportWidth) {
        const previous = host && host.dataset ? host.dataset.nkSide : '';
        const ratio = viewportWidth > 0 ? modelCenterX / viewportWidth : 0.5;
        const pin = toolbarSidePins.get(host);
        let side = previous;
        if (pin) {
            side = pin.side;
        } else if (side !== 'left' && side !== 'right') {
            side = ratio >= 0.5 ? 'left' : 'right';
        } else if (side === 'right' && ratio > 0.5 + TOOLBAR_SIDE_HYSTERESIS) {
            side = 'left';
        } else if (side === 'left' && ratio < 0.5 - TOOLBAR_SIDE_HYSTERESIS) {
            side = 'right';
        }
        if (host && host.dataset && host.dataset.nkSide !== side) {
            host.dataset.nkSide = side;
        }
        return side;
    }

    function measureToolbar(host) {
        if (!host) return { width: TOOLBAR_FALLBACK_WIDTH, height: 0 };
        const width = host.offsetWidth;
        const height = host.offsetHeight;
        if (width > 0 && height > 0) {
            host._nkToolbarSize = { width, height };
        }
        return host._nkToolbarSize || { width: TOOLBAR_FALLBACK_WIDTH, height: 0 };
    }

    /**
     * 圆钮栏的高度（未缩放）：量得到就用量到的（喵能力收进面板后实际是四颗），
     * 栏还没显示过、量不到时用调用方给的估计值。
     */
    function resolveToolbarHeight(host, estimatedHeight) {
        const measured = measureToolbar(host).height;
        return measured > 0 ? measured : estimatedHeight;
    }

    /**
     * 圆钮栏左上角的横坐标（屏幕坐标，未做出屏夹取，调用方照旧自己夹）。
     * bounds 是她在屏幕上的左右边界；scale 是栏的缩放（现在恒为 1）。
     */
    function resolveToolbarLeft(host, bounds, viewportWidth, scale) {
        const left = Number(bounds && bounds.left) || 0;
        const right = Number(bounds && bounds.right) || 0;
        const side = resolveToolbarSide(host, (left + right) / 2, viewportWidth);
        const inset = Math.max(0, right - left) * TOOLBAR_EDGE_INSET;
        // 每次都量：顺带把栏的宽高缓存到 host._nkToolbarSize，栏隐藏时（量不到）沿用上一次的值
        const toolbarWidth = measureToolbar(host).width * (Number(scale) > 0 ? Number(scale) : 1);
        if (side === 'left') {
            return left + inset - toolbarWidth;
        }
        return right - inset;
    }

    /**
     * 锁的位置：挂在圆钮栏正下方，和圆钮同一列。栏的位置还没定时返回 null，调用方用原来的位置兜底。
     */
    function resolveLockIconPosition(ownerPrefix, lockSize) {
        const host = ownerPrefix ? document.getElementById(`${ownerPrefix}-floating-buttons`) : null;
        if (!host || !host.style) return null;
        const hostLeft = Number.parseFloat(host.style.left);
        const hostTop = Number.parseFloat(host.style.top);
        if (!Number.isFinite(hostLeft) || !Number.isFinite(hostTop)) return null;
        const size = measureToolbar(host);
        if (!(size.height > 0)) return null;
        const scale = parseTransformScale(host.style.transform);
        const iconSize = Number(lockSize) > 0 ? Number(lockSize) : 32;
        const orbCenterX = host.dataset.nkSide === 'left'
            ? hostLeft + (size.width - TOOLBAR_ORB_SIZE / 2) * scale
            : hostLeft + (TOOLBAR_ORB_SIZE / 2) * scale;
        return {
            left: orbCenterX - iconSize / 2,
            top: hostTop + size.height * scale + TOOLBAR_LOCK_GAP * scale
        };
    }

    window.AvatarPopupUI = {
        positionPopup,
        resetPopupPosition,
        registerSidePanel,
        unregisterSidePanel,
        collapseOtherSidePanels,
        positionSidePanel,
        applySidePanelTransform,
        formatSidePanelTransform,
        getPopupPlacementRect,
        observePopupLayout,
        hasVisiblePopup,
        hasVisibleSidePanel,
        hasVisibleSocialHub,
        hasVisibleOverlay,
        isRectOverlappedByVisibleOverlay,
        getToolbarScale,
        getToolbarLockReserve,
        pinToolbarSide,
        resolveToolbarSide,
        resolveToolbarLeft,
        resolveToolbarHeight,
        resolveLockIconPosition
    };
})();
