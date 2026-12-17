/**
 * MMD UI Buttons - 浮动按钮系统（精简版）
 * 使用 AvatarButtonMixin 的 MMD 特定实现
 */

// 应用 mixin 到 MMD Manager
AvatarButtonMixin.apply(MMDManager.prototype, 'mmd', {
    containerElementId: 'mmd-floating-buttons',
    returnContainerId: 'mmd-return-button-container',
    returnBtnId: 'mmd-btn-return',
    lockIconId: 'mmd-lock-icon',
    popupPrefix: 'mmd',
    buttonClassPrefix: 'mmd-floating-btn',
    triggerBtnClass: 'mmd-trigger-btn',
    triggerIconClass: 'mmd-trigger-icon',
    returnBtnClass: 'mmd-return-btn',
    returnBreathingStyleId: 'mmd-return-button-breathing-styles'
});

function isYuiGuideFloatingToolbarSuppressed() {
    return !!(
        window.isNekoYuiGuideFloatingToolbarSuppressed
        && window.isNekoYuiGuideFloatingToolbarSuppressed()
    );
}

/**
 * 设置浮动按钮系统（MMD 特定）
 */
MMDManager.prototype.setupFloatingButtons = function() {
    if (window.location.pathname.includes('model_manager')) return;

    // 防御性检查：当前模型类型不是 MMD 时不创建按钮（防止过时的异步回调）
    // 守卫形式与 vrm-ui-buttons.js 对齐：cfgType 为空时放行（启动早期 lanlan_config
    // 尚未注入的窗口期），仅当明确切到非 MMD 类型才退出。
    var cfgType = (window.lanlan_config && window.lanlan_config.model_type || '').toLowerCase();
    var cfgSub = (window.lanlan_config && window.lanlan_config.live3d_sub_type || '').toLowerCase();
    var isMmd = cfgType === 'mmd' || (cfgType === 'live3d' && cfgSub === 'mmd');
    if (cfgType && !isMmd) return;

    // 基础框架初始化
    const buttonsContainer = this.setupFloatingButtonsBase();

    const opts = this._avatarButtonOptions;

    buttonsContainer.addEventListener('mouseenter', () => {
        this._mmdButtonsHovered = true;
        if (this._uiAnchorController) this._uiAnchorController.markDirty('mouse');
    });
    buttonsContainer.addEventListener('mouseleave', () => {
        this._mmdButtonsHovered = false;
        if (this._uiAnchorController) this._uiAnchorController.markDirty('mouse');
    });

    // MMD 特定的响应式布局处理
    const applyResponsiveFloatingLayout = () => {
        this.syncResponsiveButtonVisibility(buttonsContainer);
        if (isYuiGuideFloatingToolbarSuppressed()) {
            buttonsContainer.style.display = 'none';
            buttonsContainer.style.visibility = 'hidden';
            buttonsContainer.style.opacity = '0';
            return;
        }
        buttonsContainer.style.removeProperty('visibility');
        buttonsContainer.style.removeProperty('opacity');
        if (this._isInReturnState) { buttonsContainer.style.display = 'none'; return; }
        const isLocked = this.isLocked;
        if (isLocked) { buttonsContainer.style.display = 'none'; return; }
        if (window.isMobileWidth && window.isMobileWidth()) {
            buttonsContainer.style.flexDirection = 'column';
            buttonsContainer.style.bottom = '116px';
            buttonsContainer.style.right = '16px';
            buttonsContainer.style.left = '';
            buttonsContainer.style.top = '';
            buttonsContainer.style.display = 'flex';
        } else {
            buttonsContainer.style.flexDirection = 'column';
            buttonsContainer.style.bottom = '';
            buttonsContainer.style.right = '';
            buttonsContainer.style.left = '';
            buttonsContainer.style.top = '';
        }
        if (this._uiAnchorController) this._uiAnchorController.markDirty('layout');
    };
    applyResponsiveFloatingLayout();

    // 锁图标显示逻辑
    const shouldShowLockIcon = () => {
        if (isYuiGuideFloatingToolbarSuppressed()) return false;
        // 教程期间始终显示锁图标，防止高亮框位置异常
        if (window.isInTutorial) return true;
        const isLocked = this.isLocked;
        if (this._isInReturnState) return false;
        if (isLocked) return true;
        const mouse = this._mmdMousePos;
        if (!mouse) return false;
        if (!this._mmdMousePosTs || (Date.now() - this._mmdMousePosTs > 1500)) return false;
        if (this._mmdLockIcon) {
            const lockVisible = this._mmdLockIcon.style.display !== 'none'
                && this._mmdLockIcon.style.visibility !== 'hidden'
                && this._mmdLockIcon.style.opacity !== '0';
            const rect = lockVisible
                ? ((this._uiAnchorController && this._uiAnchorController.getCachedLockRect())
                    || this._mmdLockIcon.getBoundingClientRect())
                : null;
            const expandPx = 8;
            if (rect && mouse.x >= rect.left - expandPx && mouse.x <= rect.right + expandPx &&
                mouse.y >= rect.top - expandPx && mouse.y <= rect.bottom + expandPx) return true;
        }
        const centerX = this._mmdModelCenterX;
        const centerY = this._mmdModelCenterY;
        if (typeof centerX !== 'number' || typeof centerY !== 'number') return false;
        if (this._mmdMouseInModelRegion) return true;
        const dx = mouse.x - centerX;
        const dy = mouse.y - centerY;
        const dist = Math.hypot(dx, dy);
        const modelHeight = Math.max(0, Number(this._mmdModelScreenHeight) || 0);
        const threshold = Math.max(90, Math.min(260, modelHeight * 0.55));
        return dist <= threshold;
    };
    this._shouldShowMmdLockIcon = shouldShowLockIcon;

    // 鼠标位置跟踪（遵守帧率不变式 #4：同坐标合成事件不唤醒锚定循环）
    const updateMousePosition = (e) => {
        const nextX = typeof e.clientX === 'number' ? e.clientX : 0;
        const nextY = typeof e.clientY === 'number' ? e.clientY : 0;
        const prev = this._mmdMousePos;
        if (prev && prev.x === nextX && prev.y === nextY) return;
        this._mmdMousePos = { x: nextX, y: nextY };
        this._mmdMousePosTs = Date.now();
        if (this._uiAnchorController) this._uiAnchorController.markDirty('mouse');
    };
    const mouseListenerOptions = { passive: true, capture: true };
    window.addEventListener('mousemove', updateMousePosition, mouseListenerOptions);
    this._uiWindowHandlers.push({ event: 'mousemove', handler: updateMousePosition, target: window, options: mouseListenerOptions });
    window.addEventListener('pointermove', updateMousePosition, mouseListenerOptions);
    this._uiWindowHandlers.push({ event: 'pointermove', handler: updateMousePosition, target: window, options: mouseListenerOptions });
    window.addEventListener('resize', applyResponsiveFloatingLayout);
    this._uiWindowHandlers.push({ event: 'resize', handler: applyResponsiveFloatingLayout, target: window });

    // 获取按钮配置
    const buttonConfigs = this.getDefaultButtonConfigs();
    this._buttonConfigs = buttonConfigs;
    this._floatingButtons = this._floatingButtons || {};

    // 创建按钮
    buttonConfigs.forEach(config => {
        if (window.isMobileWidth && window.isMobileWidth() && (config.id === 'agent' || config.id === 'goodbye')) return;

        const { btnWrapper, btn, imgOff, imgOn } = this.createButtonElement(config, buttonsContainer);

        // 点击事件处理
        btn.addEventListener('click', (e) => {
            e.stopPropagation();
            e.preventDefault();

            if (config.id === 'mic') {
                const isMicStarting = window.isMicStarting || false;
                if (isMicStarting) {
                    if (btn.dataset.active !== 'true') this.setButtonActive(config.id, true);
                    return;
                }
            }
            if (config.id === 'screen') {
                const isRecording = window.isRecording || false;
                const wantToActivate = btn.dataset.active !== 'true';
                if (wantToActivate && !isRecording) {
                    if (typeof window.showStatusToast === 'function') {
                        window.showStatusToast(window.t ? window.t('app.screenShareRequiresVoice') : '屏幕分享仅用于音视频通话', 3000);
                    }
                    return;
                }
            }
            if (config.popupToggle) return;

            const currentActive = btn.dataset.active === 'true';
            let targetActive = !currentActive;

            if (config.id === 'mic' || config.id === 'screen') {
                window.dispatchEvent(new CustomEvent(`live2d-${config.id}-toggle`, { detail: { active: targetActive } }));
                this.setButtonActive(config.id, targetActive);
            } else if (config.id === 'goodbye') {
                window.dispatchEvent(new CustomEvent('live2d-goodbye-click'));
                return;
            } else if (config.id === 'social') {
                // 与 Live2D 共用 opener（app-ui.js 监听 live2d-social-click）
                window.dispatchEvent(new CustomEvent('live2d-social-click'));
                return;
            }

            btn.style.background = targetActive ? 'var(--neko-btn-bg-active, rgba(255,255,255,0.75))' : 'var(--neko-btn-bg-hover, rgba(255,255,255,0.8))';
        });

        btnWrapper.appendChild(btn);

        // 语音会话快捷控制（仅非手机模式下的麦克风按钮）
        if (config.id === 'mic' && config.hasPopup && config.separatePopupTrigger && !(window.isMobileWidth && window.isMobileWidth())) {
            this.createVoiceSessionQuickControls(btnWrapper);
        }

        // 处理弹窗
        let triggerBtn = null;
        let triggerImg = null;
        if (config.hasPopup && config.separatePopupTrigger) {
            if (window.isMobileWidth && window.isMobileWidth() && config.id === 'mic') {
                buttonsContainer.appendChild(btnWrapper);
                this._floatingButtons[config.id] = { button: btn, imgOff, imgOn, triggerButton: null, triggerImg: null };
                return;
            }

            const popup = this.createPopup(config.id);
            triggerBtn = document.createElement('button');
            triggerBtn.type = 'button';
            triggerBtn.className = 'mmd-trigger-btn';
            triggerBtn.setAttribute('aria-label', 'Open popup');

            const iconVersion = window.APP_VERSION ? `?v=${window.APP_VERSION}` : '?v=1.0.0';
            // 展开小钮的图标：线性箭头（没有图标库时退回原来的图片）
            const useLineTriggerIcon = !!(window.NekoIcons && window.NekoIcons.has('chev-right'));
            triggerImg = document.createElement(useLineTriggerIcon ? 'span' : 'img');
            if (useLineTriggerIcon) {
                triggerImg.appendChild(window.NekoIcons.create('chev-right'));
            } else {
                triggerImg.src = '/static/icons/play_trigger_icon.png' + iconVersion;
                triggerImg.alt = '';
            }
            triggerImg.className = `mmd-trigger-icon-${config.id}`;
            Object.assign(triggerImg.style, {
                width: '22px', height: '22px', objectFit: 'contain',
                pointerEvents: 'none', imageRendering: 'crisp-edges',
                transition: 'transform 0.3s cubic-bezier(0.1, 0.9, 0.2, 1)'
            });
            Object.assign(triggerBtn.style, {
                width: '24px', height: '24px', borderRadius: '50%',
                background: 'var(--neko-btn-bg, rgba(255,255,255,0.65))', backdropFilter: 'saturate(180%) blur(20px)',
                border: 'var(--neko-btn-border, 1px solid rgba(255,255,255,0.18))',
                display: 'flex', alignItems: 'center', justifyContent: 'center',
                cursor: 'pointer', userSelect: 'none',
                boxShadow: 'var(--neko-btn-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 4px 8px rgba(0,0,0,0.08))',
                transition: 'all 0.1s ease', marginLeft: '-10px'
            });
            triggerBtn.appendChild(triggerImg);

            const stopTriggerEvent = (e) => { e.stopPropagation(); };
            ['pointerdown', 'mousedown', 'touchstart'].forEach(evt => triggerBtn.addEventListener(evt, stopTriggerEvent));

            const isPopupVisible = () => popup.style.display === 'flex' && popup.style.opacity === '1';
            const repositionPopup = () => {
                if (!isPopupVisible()) return;
                const popupUi = window.AvatarPopupUI || null;
                if (!popupUi || typeof popupUi.positionPopup !== 'function') return;
                void popup.offsetHeight;
                const pos = popupUi.positionPopup(popup, {
                    buttonId: config.id,
                    buttonPrefix: 'mmd-btn-',
                    triggerPrefix: 'mmd-trigger-icon-',
                    rightMargin: 20,
                    bottomMargin: 60,
                    topMargin: 8,
                    gap: 8,
                    sidePanelWidth: (config.id === 'settings' || config.id === 'agent') ? 320 : 0
                });
                popup.dataset.opensLeft = String(!!(pos && pos.opensLeft));
            };

            triggerBtn.addEventListener('click', async (e) => {
                e.stopPropagation();
                if (isPopupVisible()) {
                    this.showPopup(config.id, popup);
                    return;
                }

                this.showPopup(config.id, popup);
                await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                if (!isPopupVisible()) return;

                if (config.id === 'mic') {
                    if (typeof window.renderFloatingMicList === 'function') {
                        await window.renderFloatingMicList(popup);
                        repositionPopup();
                    }
                }
                if (config.id === 'screen') {
                    await this.renderScreenSourceList(popup);
                    repositionPopup();
                }
            });

            const triggerWrapper = document.createElement('div');
            triggerWrapper.style.position = 'relative';
            ['pointerdown', 'mousedown', 'touchstart'].forEach(evt => triggerWrapper.addEventListener(evt, stopTriggerEvent));

            triggerWrapper.appendChild(triggerBtn);
            triggerWrapper.appendChild(popup);
            btnWrapper.appendChild(triggerWrapper);
        } else if (config.popupToggle) {
            const popup = this.createPopup(config.id);
            btnWrapper.appendChild(popup);

            let isToggling = false;
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                if (isToggling) return;
                const isPopupVisible = popup.style.display === 'flex' && popup.style.opacity !== '0' && popup.style.opacity !== '';
                if (!isPopupVisible && config.exclusive) {
                    this.closePopupById(config.exclusive);
                    const exclusiveData = this._floatingButtons[config.exclusive];
                    if (exclusiveData && exclusiveData.button) {
                        exclusiveData.button.style.background = 'var(--neko-btn-bg, rgba(255,255,255,0.65))';
                    }
                    if (exclusiveData && exclusiveData.imgOff && exclusiveData.imgOn) {
                        exclusiveData.imgOff.style.opacity = '1';
                        exclusiveData.imgOn.style.opacity = '0';
                    }
                }
                isToggling = true;
                this.showPopup(config.id, popup);
                setTimeout(() => {
                    const newPopupVisible = popup.style.display === 'flex' && popup.style.opacity !== '0' && popup.style.opacity !== '';
                    if (newPopupVisible) {
                        btn.style.background = 'var(--neko-btn-bg-active, rgba(255,255,255,0.75))';
                        if (imgOff && imgOn) { imgOff.style.opacity = '0'; imgOn.style.opacity = '1'; }
                    } else {
                        btn.style.background = 'var(--neko-btn-bg, rgba(255,255,255,0.65))';
                        if (imgOff && imgOn) { imgOff.style.opacity = '1'; imgOn.style.opacity = '0'; }
                    }
                    isToggling = false;
                }, 200);
            });
        }

        buttonsContainer.appendChild(btnWrapper);
        this._floatingButtons[config.id] = {
            button: btn,
            imgOff,
            imgOn,
            triggerButton: (config.hasPopup && config.separatePopupTrigger && !(window.isMobileWidth && window.isMobileWidth())) ? triggerBtn : null,
            triggerImg: (config.hasPopup && config.separatePopupTrigger && !(window.isMobileWidth && window.isMobileWidth())) ? triggerImg : null
        };
    });
    applyResponsiveFloatingLayout();

    // 处理"请她离开"事件
    // 注意：返回按钮的位置、显示、以及浮动按钮的隐藏均由 app-ui 统一处理，
    // 此处仅更新内部状态标志。不能在此隐藏按钮容器，否则 app-ui 无法读取按钮位置。
    const goodbyeHandler = () => {
        this._isInReturnState = true;
        if (this._physicsRestoreTimer) {
            clearTimeout(this._physicsRestoreTimer);
            this._physicsRestoreTimer = null;
        }
        if (this._uiAnchorController) this._uiAnchorController.markDirty('state');
    };
    this._uiWindowHandlers.push({ event: 'live2d-goodbye-click', handler: goodbyeHandler });
    window.addEventListener('live2d-goodbye-click', goodbyeHandler);

    // 处理"请她回来"事件
    const returnHandler = () => {
        this._isInReturnState = false;
        this._snapUIPosition = true;
        if (this._returnButtonContainer) this._returnButtonContainer.style.display = 'none';

        // 回来时先禁用物理、重置姿态，等渐入动画结束再恢复
        const hadPhysics = this.enablePhysics;
        this.enablePhysics = false;
        if (this.currentModel && this.currentModel.physics && typeof this.currentModel.physics.reset === 'function') {
            this.currentModel.physics.reset();
        }

        const bc = document.getElementById('mmd-floating-buttons');
        if (!bc) { this.setupFloatingButtons(); return; }
        const isMobile = window.isMobileWidth && window.isMobileWidth();
        if (isMobile) {
            bc.style.removeProperty('display');
            bc.style.removeProperty('visibility');
            bc.style.removeProperty('opacity');
        } else {
            bc.style.display = 'none';
            bc.style.visibility = 'hidden';
            bc.style.opacity = '0';
        }

        if (this.core && typeof this.core.setLocked === 'function') {
            this.core.setLocked(false);
        }

        if (isMobile) {
            applyResponsiveFloatingLayout();
        }

        if (this._mmdLockIcon) {
            this._mmdLockIcon.style.backgroundImage = 'url(/static/icons/unlocked_icon.png)';
            if (isMobile) {
                this._mmdLockIcon.style.removeProperty('display');
                this._mmdLockIcon.style.removeProperty('visibility');
                this._mmdLockIcon.style.removeProperty('opacity');
                this._mmdLockIcon.style.display = shouldShowLockIcon() ? 'block' : 'none';
            } else {
                this._mmdLockIcon.style.display = 'none';
                this._mmdLockIcon.style.visibility = 'hidden';
                this._mmdLockIcon.style.opacity = '0';
            }
        }

        if (hadPhysics) {
            if (this._physicsRestoreTimer) clearTimeout(this._physicsRestoreTimer);
            this._physicsRestoreTimer = setTimeout(() => {
                this._physicsRestoreTimer = null;
                if (this._isInReturnState) return;
                if (this.currentModel && this.currentModel.physics && typeof this.currentModel.physics.reset === 'function') {
                    this.currentModel.physics.reset();
                }
                this.enablePhysics = true;
            }, 800);
        }
        if (this._uiAnchorController) this._uiAnchorController.markDirty('all');
    };
    this._uiWindowHandlers.push({ event: 'mmd-return-click', handler: returnHandler });
    this._uiWindowHandlers.push({ event: 'live2d-return-click', handler: returnHandler });
    window.addEventListener('mmd-return-click', returnHandler);
    window.addEventListener('live2d-return-click', returnHandler);

    // 创建"请她回来"按钮
    const returnButtonContainer = this.createReturnButton();
    this._addReturnButtonBreathingAnimation();

    // 创建锁图标
    document.querySelectorAll('#mmd-lock-icon').forEach(el => el.remove());
    const lockIcon = document.createElement('div');
    lockIcon.id = 'mmd-lock-icon';
    lockIcon.dataset.mmdLock = 'true';
    document.body.appendChild(lockIcon);
    this._mmdLockIcon = lockIcon;

    Object.assign(lockIcon.style, {
        position: 'fixed', zIndex: '99999', width: '32px', height: '32px',
        cursor: 'pointer', display: 'none',
        backgroundImage: 'url(/static/icons/unlocked_icon.png)',
        backgroundSize: 'contain', backgroundRepeat: 'no-repeat', backgroundPosition: 'center',
        transition: 'transform 0.1s'
    });

    const toggleLock = (e) => {
        if (e) { e.preventDefault(); e.stopPropagation(); }
        const currentLocked = this.isLocked;
        const newLocked = !currentLocked;
        if (this.core && typeof this.core.setLocked === 'function') {
            this.core.setLocked(newLocked);
        }
        const isLocked = this.isLocked;
        lockIcon.style.backgroundImage = isLocked ? 'url(/static/icons/locked_icon.png)' : 'url(/static/icons/unlocked_icon.png)';

        const currentTransform = lockIcon.style.transform || '';
        const baseScaleMatch = currentTransform.match(/scale\(([\d.]+)\)/);
        const baseScale = baseScaleMatch ? parseFloat(baseScaleMatch[1]) : 1.0;
        lockIcon.style.transform = `scale(${baseScale * 0.9})`;
        setTimeout(() => { lockIcon.style.transform = `scale(${baseScale})`; }, 100);

        lockIcon.style.display = shouldShowLockIcon() ? 'block' : 'none';
        applyResponsiveFloatingLayout();
        if (this._uiAnchorController) this._uiAnchorController.markDirty('state');
    };
    lockIcon.addEventListener('mousedown', toggleLock);
    lockIcon.addEventListener('touchstart', toggleLock, { passive: false });

    const suppressionChangeHandler = () => {
        const applySuppression = () => {
            applyResponsiveFloatingLayout();
            const currentLockIcon = this._mmdLockIcon;
            if (currentLockIcon && !this._isInReturnState) {
                const shouldShowLock = !!(this._shouldShowMmdLockIcon && this._shouldShowMmdLockIcon());
                currentLockIcon.style.display = shouldShowLock ? 'block' : 'none';
                currentLockIcon.style.visibility = shouldShowLock ? 'visible' : 'hidden';
                currentLockIcon.style.opacity = shouldShowLock ? '' : '0';
            }
            if (this._uiAnchorController) this._uiAnchorController.markDirty('all');
        };
        if (window.nekoFramePacing && typeof window.nekoFramePacing.requestPacedFrame === 'function') {
            window.nekoFramePacing.requestPacedFrame(applySuppression);
        } else {
            requestAnimationFrame(applySuppression);
        }
    };
    this._uiWindowHandlers.push({
        event: 'neko:yui-guide-floating-toolbar-suppression-change',
        handler: suppressionChangeHandler,
        target: window
    });
    window.addEventListener('neko:yui-guide-floating-toolbar-suppression-change', suppressionChangeHandler);

    // 启动 UI 更新循环
    const uiLoopStarted = this._startUIUpdateLoop();

    // 初始化后显示按钮（追踪 timer ID 以便 cleanupFloatingButtons 取消滞后回调）
    if (this._initialLayoutTimerId) {
        clearTimeout(this._initialLayoutTimerId);
        this._initialLayoutTimerId = null;
    }
    this._initialLayoutTimerId = setTimeout(() => {
        this._initialLayoutTimerId = null;
        if (this._uiUpdateLoopId === null || this._uiUpdateLoopId === undefined) return;
        if (buttonsContainer && buttonsContainer.isConnected === false) return;
        applyResponsiveFloatingLayout();
        if (this._uiAnchorController) {
            this._uiAnchorController.markDirty('all');
        } else if (this._mmdLockIcon) {
            this._mmdLockIcon.style.display = shouldShowLockIcon() ? 'block' : 'none';
        }
    }, 100);
    this._uiWindowHandlers = this._uiWindowHandlers || [];
    this._uiWindowHandlers.push({
        event: 'neko-mmd-initial-layout-timer',
        handler: () => {},
        target: {
            removeEventListener: () => {
                if (this._initialLayoutTimerId) {
                    clearTimeout(this._initialLayoutTimerId);
                    this._initialLayoutTimerId = null;
                }
            }
        }
    });

    this._syncButtonStatesWithGlobalState();

    // 点击按钮栏/弹窗/侧面板之外的区域时，自动关闭所有弹窗
    if (this._outsideClickHandler) {
        document.removeEventListener('click', this._outsideClickHandler);
    }
    this._outsideClickHandler = (e) => {
        const path = e.composedPath ? e.composedPath() : (e.path || []);
        if (path.includes(buttonsContainer)) return;
        if (path.some(n => n && n.id && n.id.startsWith('mmd-popup-'))) return;
        if (path.some(n => n && typeof n.hasAttribute === 'function' && n.hasAttribute('data-neko-sidepanel'))) return;
        const openPopup = Array.from(document.querySelectorAll('[id^="mmd-popup-"]')).find(el =>
            getComputedStyle(el).display === 'flex');
        if (!openPopup) return;
        this.closeAllPopups();
    };
    document.addEventListener('click', this._outsideClickHandler);
    this._uiWindowHandlers = this._uiWindowHandlers || [];
    this._uiWindowHandlers.push({ event: 'click', handler: this._outsideClickHandler, target: document });

    // 通知外部浮动按钮已就绪（通过 AvatarRuntimeHost 统一派发并保留旧事件别名）
    // 锚点启动显式返回 false（例如共享脚本未加载）时不发布就绪事件，避免误报锚定已就绪（仅在后续再次调用 setupFloatingButtons 时重新初始化）。
    if (uiLoopStarted !== false) {
        if (window.AvatarRuntimeHost && typeof window.AvatarRuntimeHost.emitFloatingButtonsReady === 'function') {
            window.AvatarRuntimeHost.emitFloatingButtonsReady('mmd', this);
        } else {
            window.dispatchEvent(new CustomEvent('neko:avatar-floating-buttons-ready', {
                detail: { kind: 'mmd', manager: this }
            }));
            window.dispatchEvent(new CustomEvent('live2d-floating-buttons-ready', {
                detail: { kind: 'mmd', manager: this }
            }));
        }
    }
};

/**
 * MMD UI dirty-flag anchor loop (delegated to shared window.NekoAvatar3DUIAnchor).
 */
MMDManager.prototype._startUIUpdateLoop = function() {
    if (this._uiUpdateLoopId !== null && this._uiUpdateLoopId !== undefined) return true;
    if (this._uiAnchorController && typeof this._uiAnchorController.stop === 'function') {
        this._uiAnchorController.stop();
    }

    const getVisibleButtonCount = () => {
        const mobile = window.isMobileWidth && window.isMobileWidth();
        // Estimated count when toolbar height has not yet been measured (agent stays in panel)
        return [{ id: 'mic' }, { id: 'screen', mobileOnly: true }, { id: 'social' }, { id: 'settings' }, { id: 'goodbye' }]
            .filter(c => !(c.mobileOnly && !mobile))
            .filter(c => !(mobile && c.id === 'goodbye')).length;
    };

    if (!window.NekoAvatar3DUIAnchor || typeof window.NekoAvatar3DUIAnchor.createController !== 'function') {
        console.warn('[MMD UI] window.NekoAvatar3DUIAnchor unavailable; deferring floating buttons ready signal');
        return false;
    }

    const controller = window.NekoAvatar3DUIAnchor.createController({
        manager: this,
        prefix: 'mmd',
        containerId: 'mmd-floating-buttons',
        fadeContainerId: 'mmd-container',
        debugLabel: 'MMD UI',
        getModelRoot: () => this.currentModel && this.currentModel.mesh,
        getLockIcon: () => this._mmdLockIcon,
        isLocked: () => !!this.isLocked,
        getVisibleButtonCount,
        getTickSource: () => this.core || this,
        getMousePos: () => this._mmdMousePos,
        getMousePosTs: () => this._mmdMousePosTs,
        isButtonsHovered: () => this._mmdButtonsHovered === true,
        shouldShowLockIcon: () => !!(this._shouldShowMmdLockIcon && this._shouldShowMmdLockIcon()),
        onMetricsUpdate: ({ modelCenterX, modelCenterY, modelScreenHeight, mouseInModelRegion }) => {
            this._mmdModelCenterX = modelCenterX;
            this._mmdModelCenterY = modelCenterY;
            this._mmdModelScreenHeight = modelScreenHeight;
            this._mmdMouseInModelRegion = mouseInModelRegion;
        },
        getNearModel: () => this._mmdUiNearModel,
        onNearModelChange: (near) => { this._mmdUiNearModel = near; },
        enableHoverFade: true
    });
    return !!controller;
};

/**
 * 将屏幕像素偏移量应用到 MMD 模型的世界坐标
 * 用于"请她回来"按钮被拖拽后，模型跟随出现在新位置
 */
MMDManager.prototype.applyScreenDelta = function(screenDx, screenDy, options = {}) {
    const mesh = this.currentModel && this.currentModel.mesh;
    if (!mesh || !this.camera || !this.renderer) return;

    const camera = this.camera;

    // canvas 在 goodbye 状态下被 display:none 隐藏，getBoundingClientRect 全为 0
    const canvasRect = this.renderer.domElement.getBoundingClientRect();
    const viewWidth = canvasRect.width > 0 ? canvasRect.width : window.innerWidth;
    const viewHeight = canvasRect.height > 0 ? canvasRect.height : window.innerHeight;
    if (!(viewWidth > 0) || !(viewHeight > 0)
        || !Number.isFinite(screenDx) || !Number.isFinite(screenDy)) return;

    // 在同一投影深度上平移。直线距离会随横向/纵向偏移增长，导致来回拖猫时越移越远。
    camera.updateWorldMatrix(true, false);
    const worldPosition = mesh.getWorldPosition(new window.THREE.Vector3());
    const depth = -worldPosition.clone().applyMatrix4(camera.matrixWorldInverse).z;
    if (!Number.isFinite(depth)) return;
    const anchor = worldPosition.clone();
    const near = Math.max(camera.near, 0.001);
    if (depth < near) {
        // 大模型旋转后，原点可在相机后方而身体仍可见；以可见深度区间的中点换算位移。
        const box = new window.THREE.Box3().setFromObject(mesh);
        if (box.isEmpty()) return;
        let minDepth = Infinity, maxDepth = -Infinity;
        for (const x of [box.min.x, box.max.x]) {
            for (const y of [box.min.y, box.max.y]) {
                for (const z of [box.min.z, box.max.z]) {
                    const point = new window.THREE.Vector3(x, y, z).applyMatrix4(camera.matrixWorldInverse);
                    minDepth = Math.min(minDepth, -point.z);
                    maxDepth = Math.max(maxDepth, -point.z);
                }
            }
        }
        // 参考深度限定在相机 near/far 内，避免选到远裁剪面之外的锚点。
        const visibleNear = Math.max(near, minDepth);
        const visibleFar = Math.min(camera.far, maxDepth);
        if (!Number.isFinite(visibleNear) || !Number.isFinite(visibleFar) || visibleFar < visibleNear) return;
        box.getCenter(anchor).applyMatrix4(camera.matrixWorldInverse);
        anchor.z = -(visibleNear + visibleFar) / 2;
        anchor.applyMatrix4(camera.matrixWorld);
    }
    const target = anchor.clone().project(camera);
    target.x += screenDx * 2 / viewWidth;
    target.y -= screenDy * 2 / viewHeight;
    target.unproject(camera);
    // 锚点仅决定换算深度；世界位移仍应用到原始模型原点。
    target.sub(anchor).add(worldPosition);
    if (mesh.parent) mesh.parent.worldToLocal(target);
    if (![target.x, target.y, target.z].every(Number.isFinite)) return;
    mesh.position.copy(target);

    if (options.clamp !== false && this.interaction && typeof this.interaction.clampModelPosition === 'function') {
        const clamped = this.interaction.clampModelPosition(mesh.position.clone());
        if (clamped && clamped.isVector3) mesh.position.copy(clamped);
    }
    if (this._uiAnchorController) this._uiAnchorController.markDirty('pose');
};
