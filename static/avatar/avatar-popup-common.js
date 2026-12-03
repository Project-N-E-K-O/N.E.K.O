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

    // ---- 弹层元素集合缓存 -------------------------------------------------
    // 浮动按钮（锁图标等）以 12.5Hz 的 tick 调用 isRectOverlappedByVisibleOverlay，
    // 旧实现每次都 querySelectorAll 整棵 DOM：空闲（无任何弹层）时是纯空转。
    // 弹层元素集合只在「弹层元素进/出 DOM」或「其 id / sidepanel-owner 属性变化」时
    // 改变，因此用 body 级 MutationObserver 维护一个纪元计数，集合未变时直接复用
    // 缓存数组；可见性与矩形仍在每次调用时实时读取，行为与逐帧查询完全一致。
    // 附 1s TTL 强制重扫作为兜底，防止任何未预见的失效路径长期卡住。
    const OVERLAY_ELEMENT_SELECTOR = [
        '[id*="-popup-"]',
        '[data-neko-sidepanel-owner]',
        '.neko-social-hub-layer',
        '.neko-social-hub-panel',
        '.neko-social-hub-presence-menu'
    ].join(', ');
    const OVERLAY_CACHE_TTL_MS = 1000;
    let _overlayEpoch = 0;
    let _overlayCache = { epoch: -1, at: 0, elements: [] };
    let _overlayObserver = null;

    function _bumpOverlayEpoch() { _overlayEpoch += 1; }

    function _ensureOverlayObserver() {
        if (_overlayObserver || !document.body || typeof MutationObserver !== 'function') return;
        try {
            _overlayObserver = new MutationObserver(records => {
                for (const record of records) {
                    if (record.type === 'attributes') {
                        if (record.target && record.target.matches &&
                                record.target.matches(OVERLAY_ELEMENT_SELECTOR)) {
                            _bumpOverlayEpoch();
                            return;
                        }
                        continue;
                    }
                    const nodes = record.addedNodes.length ? record.addedNodes : record.removedNodes;
                    for (const node of nodes) {
                        if (!node || node.nodeType !== 1) continue;
                        if (node.matches(OVERLAY_ELEMENT_SELECTOR) ||
                                (typeof node.querySelector === 'function' &&
                                 node.querySelector(OVERLAY_ELEMENT_SELECTOR))) {
                            _bumpOverlayEpoch();
                            return;
                        }
                    }
                }
            });
            _overlayObserver.observe(document.body, {
                childList: true,
                subtree: true,
                attributes: true,
                // 只有这三个属性会改变上面的选择器命中结果：id（[id*="-popup-"]）、
                // class（社交中枢各层）、sidepanel-owner。不过滤的话，页面上任何
                // 内联 style 写入（响应气泡、滑块、麦克风电平）都会产生一条记录。
                // hidden / visibility 不参与集合判定，可见性每次调用实时读取。
                attributeFilter: ['id', 'class', 'data-neko-sidepanel-owner']
            });
        } catch (_) { _overlayObserver = null; }
    }

    function _cachedOverlayElements() {
        _ensureOverlayObserver();
        const nowTs = performance.now();
        if (_overlayCache.epoch !== _overlayEpoch ||
                nowTs - _overlayCache.at > OVERLAY_CACHE_TTL_MS) {
            _overlayCache = {
                epoch: _overlayEpoch,
                at: nowTs,
                elements: Array.prototype.slice.call(
                    document.querySelectorAll(OVERLAY_ELEMENT_SELECTOR))
            };
        }
        return _overlayCache.elements;
    }

    function _isPopupElement(el) {
        return typeof el.id === 'string' && el.id.indexOf('-popup-') !== -1;
    }

    function _isSidePanelElement(el) {
        return el.hasAttribute && el.hasAttribute('data-neko-sidepanel-owner');
    }

    function _isSocialHubElement(el) {
        return Boolean(el.classList) && (el.classList.contains('neko-social-hub-panel') ||
            el.classList.contains('neko-social-hub-presence-menu'));
    }

    // ownerPrefix 为空时任何弹层/侧板/社交中枢都算命中；非空时只匹配
    // `${prefix}-popup-` 前缀的弹层与同前缀的侧板，社交中枢始终参与（与旧查询选择器一致）。
    function _overlayMatchesOwner(el, ownerPrefix) {
        if (!ownerPrefix) return true;
        if (_isPopupElement(el) && el.id.startsWith(`${ownerPrefix}-popup-`)) return true;
        if (_isSidePanelElement(el)) {
            const owner = String(el.getAttribute('data-neko-sidepanel-owner') || '');
            if (owner.startsWith(`${ownerPrefix}-popup-`)) return true;
        }
        return false;
    }

    function _socialHubLayerVisible(el) {
        const layer = el.closest ? el.closest('.neko-social-hub-layer') : null;
        return Boolean(layer && !layer.hasAttribute('hidden'));
    }

    function hasVisiblePopup(ownerPrefix = '') {
        return _cachedOverlayElements().some(el =>
            _isPopupElement(el) && _overlayMatchesOwner(el, ownerPrefix) && isOverlayVisible(el));
    }

    function hasVisibleSidePanel(ownerPrefix = '') {
        return _cachedOverlayElements().some(el =>
            _isSidePanelElement(el) && _overlayMatchesOwner(el, ownerPrefix) && isOverlayVisible(el));
    }

    function hasVisibleSocialHub() {
        return _cachedOverlayElements().some(el =>
            _isSocialHubElement(el) && _socialHubLayerVisible(el) && isOverlayVisible(el));
    }

    function hasVisibleOverlay(ownerPrefix = '') {
        // 串门面板与设置 popup 一样依附于当前模型按钮列。无论当前模型前缀是什么，
        // 只要串门仍打开，就要阻止悬浮按钮因鼠标移出模型而自动淡出。
        return hasVisiblePopup(ownerPrefix) || hasVisibleSidePanel(ownerPrefix) || hasVisibleSocialHub();
    }

    function isRectOverlappedByVisibleOverlay(rect, ownerPrefix = '') {
        if (!rect) return false;
        return _cachedOverlayElements().some(element => {
            if (_isSocialHubElement(element)) {
                // 社交中枢面板/在线列表不区分 owner 前缀，但必须处于未隐藏的层内
                if (!_socialHubLayerVisible(element)) return false;
            } else if (!_overlayMatchesOwner(element, ownerPrefix)) {
                return false;
            }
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
            const currentSignature = signature();
            if (currentSignature === lastSignature) return;
            onLayout();
            if (!stopped) lastSignature = currentSignature;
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
        if (preserveDirection) {
            opensLeft = popup.dataset.opensLeft === 'true';
        } else if (effectiveRight > viewport.right - rightMargin) {
            const button = document.getElementById(`${buttonPrefix}${buttonId}`);
            const buttonWidth = button ? button.offsetWidth : 48;
            popup.style.left = 'auto';
            popup.style.right = '0';
            popup.style.marginLeft = '0';
            // 从 popup 定位容器的右边缘到按钮左边缘的实际距离，确保面板不遮挡按钮
            // 注意：popup 在 transform:scale(X) 容器内，getBoundingClientRect 返回视觉坐标（已缩放），
            // 但 CSS margin 作用于本地坐标系（未缩放），需要除以 scale 转换
            let rightClearance = buttonWidth + gap;
            if (button && popup.parentElement) {
                const parentRect = popup.parentElement.getBoundingClientRect();
                const buttonRect = button.getBoundingClientRect();
                rightClearance = toLocalCssPx(parentRect.right - buttonRect.left, sidePanelScale) + gap;
            }
            popup.style.marginRight = `${Math.max(rightClearance, 0)}px`;
            opensLeft = true;
            if (triggerIcon) triggerIcon.style.transform = 'rotate(180deg)';
        } else {
            popup.style.left = popup.style.left || '100%';
            popup.style.right = 'auto';
            popup.style.marginLeft = `${gap}px`;
            popup.style.marginRight = '0';
            if (triggerIcon) triggerIcon.style.transform = 'rotate(0deg)';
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
        return (header.offsetHeight + insets.height + gap + contentHeight) * scale;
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
        isRectOverlappedByVisibleOverlay
    };
})();
