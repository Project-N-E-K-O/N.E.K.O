/**
 * frontend/app-shell/src/avatar/floating-controls/methods-state-and-cleanup.ts
 * Migrated 1:1 from static/avatar/avatar-ui-buttons/methods-state-and-cleanup.js (Track 1B-C4b).
 * Strictly zero top-level side effects: runtime initialization runs only when
 * `initMethodsStateAndCleanup()` executes via `window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-base')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { isNekoIdleCatAudioEnabled } from './cat-resources';
import { AvatarButtonMixin, _removeFloatingButtonsElement, setNekoIdleCatAudioEnabled } from './core';

export function initMethodsStateAndCleanup(): void {
    Object.assign(AvatarButtonMixin.methods, {
        stateAndCleanup(ManagerPrototype?: any, prefix?: any, _options?: any) {
            const readSessionScreenSharing = () => {
                const sessionControl: any = window.nekoSessionControl;
                if (sessionControl && typeof sessionControl.isScreenSharing === 'function') {
                    return Boolean(sessionControl.isScreenSharing());
                }
                if (sessionControl && typeof sessionControl.getState === 'function') {
                    const state = sessionControl.getState();
                    return Boolean(state && (state.screenSharing || (state.screen && state.screen.active)));
                }
                return false;
            };

            const getVoiceSessionQuickControlsRail = (btnWrapper?: any) => {
                if (btnWrapper._nekoVoiceSessionQuickControlsRail) {
                    return btnWrapper._nekoVoiceSessionQuickControlsRail;
                }
                const rail = document.createElement('div');
                rail.className = `${prefix}-voice-session-quick-controls`;
                rail.dataset.nekoVoiceSessionQuickControls = 'true';
                Object.assign(rail.style, {
                    position: 'absolute',
                    left: '-24px',
                    top: '0',
                    width: '22px',
                    height: '48px',
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    justifyContent: 'center',
                    gap: '4px',
                    pointerEvents: 'none',
                    zIndex: '1'
                });
                btnWrapper.appendChild(rail);
                btnWrapper._nekoVoiceSessionQuickControlsRail = rail;
                return rail;
            };

            const createVoiceSessionQuickControlSlot = (button?: any) => {
                const slot = document.createElement('div');
                slot.className = `${prefix}-voice-session-quick-control-slot`;
                slot.dataset.nekoVoiceSessionQuickControlSlot = 'true';
                Object.assign(slot.style, {
                    width: '22px',
                    height: '0',
                    minHeight: '0',
                    flex: '0 0 0px',
                    display: 'none',
                    alignItems: 'center',
                    justifyContent: 'center',
                    overflow: 'hidden',
                    borderRadius: '11px',
                    pointerEvents: 'none'
                });
                slot.appendChild(button);
                button._nekoVoiceSessionQuickControlSlot = slot;
                return slot;
            };

            const setVoiceSessionQuickButtonVisible = (button?: any, visible?: any, delay: any = 0) => {
                const slot = button._nekoVoiceSessionQuickControlSlot;
                if (!slot) {
                    button.style.display = visible ? 'flex' : 'none';
                    return;
                }

                const wasVisible = slot.style.display !== 'none';
                if (!visible) {
                    slot._nekoQuickControlVisibilityGeneration =
                        (slot._nekoQuickControlVisibilityGeneration || 0) + 1;
                    if (typeof slot.getAnimations === 'function') {
                        slot.getAnimations().forEach((animation?: any) => animation.cancel());
                    }
                    slot.style.display = 'none';
                    slot.style.height = '0';
                    slot.style.flexBasis = '0px';
                    slot.style.overflow = 'hidden';
                    button.style.display = 'none';
                    return;
                }

                slot.style.display = 'flex';
                slot.style.height = '22px';
                slot.style.flexBasis = '22px';
                button.style.display = 'flex';
                if (wasVisible) return;

                const visibilityGeneration =
                    (slot._nekoQuickControlVisibilityGeneration || 0) + 1;
                slot._nekoQuickControlVisibilityGeneration = visibilityGeneration;
                slot.style.overflow = 'hidden';

                const reduceMotion = typeof window.matchMedia === 'function'
                    && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
                if (reduceMotion || typeof slot.animate !== 'function') {
                    slot.style.overflow = 'visible';
                    return;
                }

                const animation = slot.animate([
                    { height: '0px', flexBasis: '0px' },
                    { height: '22px', flexBasis: '22px' }
                ], {
                    duration: 220,
                    delay,
                    easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)',
                    fill: 'backwards'
                });
                animation.finished.then(() => {
                    if (slot._nekoQuickControlVisibilityGeneration === visibilityGeneration
                        && slot.style.display !== 'none') {
                        slot.style.overflow = 'visible';
                    }
                }).catch(() => {});
            };

            ManagerPrototype.createMicMuteButton = function(this: any, btnWrapper?: any) {
                const opts = this._avatarButtonOptions;
                const prefix = this._avatarPrefix;

                const muteBtn = document.createElement('div');
                muteBtn.id = `${prefix}-btn-mic-mute`;
                muteBtn.className = `${opts.buttonClassPrefix} ${prefix}-mic-mute-btn`;
                muteBtn.classList.add('nk-orb-mini');   // 「星辉」小圆钮的样式钩子
                muteBtn.title = window.t ? window.t('buttons.micMute') : '静音麦克风';
                muteBtn.setAttribute('data-i18n-title', 'buttons.micMute');

                // 登记表的小图标：平时 mic，静音时原地换成 mic-off（颜色由样式表按 data-muted 给）
                const createQuickIcon = (name: string): any => (window.NekoIcons
                    ? window.NekoIcons.create(name)
                    : document.createElementNS('http://www.w3.org/2000/svg', 'svg'));
                const setQuickIcon = (svg: any, name: string) => {
                    if (window.NekoIcons && svg.getAttribute('data-nk-icon') !== name) window.NekoIcons.set(svg, name);
                };
                const muteSvg = createQuickIcon('mic');
                Object.assign(muteSvg.style, {
                    pointerEvents: 'none',
                    display: 'block',
                    transition: 'transform 0.1s ease',
                    transform: 'scale(1)'
                });

                muteBtn.appendChild(muteSvg);

                Object.assign(muteBtn.style, {
                    width: '22px', height: '22px', minWidth: '22px', minHeight: '22px', borderRadius: '50%',
                    background: 'var(--neko-btn-bg, rgba(255,255,255,0.65))',
                    backdropFilter: 'saturate(180%) blur(20px)',
                    border: 'var(--neko-btn-border, 1px solid rgba(255,255,255,0.18))',
                    display: 'none', alignItems: 'center', justifyContent: 'center',
                    cursor: 'pointer', userSelect: 'none',
                    boxShadow: 'var(--neko-btn-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 4px 8px rgba(0,0,0,0.08))',
                    transition: 'background 0.1s ease, box-shadow 0.1s ease', pointerEvents: 'auto',
                    position: 'relative',
                    flex: '0 0 22px',
                    boxSizing: 'border-box'
                });

                const stopMuteEvent = (e?: any) => { e.stopPropagation(); };
                ['pointerdown', 'mousedown', 'touchstart'].forEach((evt: any) => muteBtn.addEventListener(evt, stopMuteEvent));

                const updateMuteButtonState = (isMuted?: any) => {
                    // 颜色由样式表按 data-muted 给（静音 = 警示色），这里只管图标和提示文字
                    muteBtn.dataset.muted = isMuted ? 'true' : 'false';
                    muteBtn.setAttribute('aria-pressed', isMuted ? 'true' : 'false');
                    setQuickIcon(muteSvg, isMuted ? 'mic-off' : 'mic');
                    if (isMuted) {
                        muteBtn.style.background = 'rgba(255, 71, 87, 0.25)';
                        muteBtn.title = window.t ? window.t('buttons.micUnmute') : '取消静音';
                    } else {
                        muteBtn.style.background = 'var(--neko-btn-bg, rgba(255,255,255,0.65))';
                        muteBtn.title = window.t ? window.t('buttons.micMute') : '静音麦克风';
                    }
                };

                const updateMuteButtonVisibility = (visible?: any) => {
                    setVoiceSessionQuickButtonVisible(muteBtn, Boolean(visible));
                };

                if (typeof window.isMicMuted === 'function') {
                    updateMuteButtonState(window.isMicMuted());
                }

                muteBtn.addEventListener('mouseenter', () => {
                    muteSvg.style.transform = 'scale(1.08)';
                    muteBtn.style.boxShadow = 'var(--neko-btn-shadow-hover, 0 4px 8px rgba(0,0,0,0.08), 0 8px 16px rgba(0,0,0,0.08))';
                    const isMuted = typeof window.isMicMuted === 'function' && window.isMicMuted();
                    if (!isMuted) {
                        muteBtn.style.background = 'var(--neko-btn-bg-hover, rgba(255,255,255,0.8))';
                    }
                });

                muteBtn.addEventListener('mouseleave', () => {
                    muteSvg.style.transform = 'scale(1)';
                    muteBtn.style.boxShadow = 'var(--neko-btn-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 4px 8px rgba(0,0,0,0.08))';
                    const isMuted = typeof window.isMicMuted === 'function' && window.isMicMuted();
                    updateMuteButtonState(isMuted);
                });

                muteBtn.addEventListener('click', (e?: any) => {
                    e.stopPropagation();
                    e.preventDefault();
                    if (typeof window.toggleMicMute === 'function') {
                        const newMuted = window.toggleMicMute();
                        updateMuteButtonState(newMuted);
                    }
                });

                const micMuteStateChangedHandler = (e?: any) => {
                    updateMuteButtonState(Boolean(e && e.detail && e.detail.muted));
                };
                window.addEventListener('mic-mute-state-changed', micMuteStateChangedHandler);
                if (!this._uiWindowHandlers) {
                    this._uiWindowHandlers = [];
                }
                this._uiWindowHandlers.push({
                    event: 'mic-mute-state-changed',
                    handler: micMuteStateChangedHandler,
                    target: window
                });

                getVoiceSessionQuickControlsRail(btnWrapper).appendChild(createVoiceSessionQuickControlSlot(muteBtn));
                updateMuteButtonVisibility(Boolean(window.isRecording));

                const muteData: any = {
                    button: muteBtn,
                    svg: muteSvg,
                    updateVisibility: updateMuteButtonVisibility
                };

                if (this._floatingButtons) {
                    this._floatingButtons['mic-mute'] = muteData;
                }

                return muteData;
            };

            /**
             * 创建屏幕分享快捷按钮（附加在麦克风按钮的外侧快捷轨道）
             * @param {HTMLElement} btnWrapper - 麦克风按钮的包装器
             * @returns {Object|null} 屏幕分享按钮数据
             */
            ManagerPrototype.createScreenShareQuickButton = function(this: any, btnWrapper?: any) {
                const opts = this._avatarButtonOptions;
                const prefix = this._avatarPrefix;

                const previousQuickButton = this._floatingButtons && this._floatingButtons['screen-share-quick'];
                if (previousQuickButton && typeof previousQuickButton.cleanup === 'function') {
                    previousQuickButton.cleanup();
                }

                const screenShareBtn = document.createElement('div');
                screenShareBtn.id = `${prefix}-btn-screen-share-quick`;
                screenShareBtn.className = `${opts.buttonClassPrefix} ${prefix}-screen-share-quick-btn neko-screen-share-quick-btn`;
                screenShareBtn.classList.add('nk-orb-mini');   // 「星辉」小圆钮的样式钩子
                screenShareBtn.setAttribute('role', 'button');
                screenShareBtn.setAttribute('tabindex', '0');

                // 登记表的小图标 screen（显示器）；正在共享时整颗按钮点亮，图标跟着文字色变
                const monitorSvg: any = window.NekoIcons
                    ? window.NekoIcons.create('screen')
                    : document.createElementNS('http://www.w3.org/2000/svg', 'svg');
                Object.assign(monitorSvg.style, {
                    display: 'block',
                    pointerEvents: 'none',
                    transition: 'transform 0.1s ease',
                    transform: 'scale(1)'
                });

                screenShareBtn.appendChild(monitorSvg);

                Object.assign(screenShareBtn.style, {
                    width: '22px', height: '22px', minWidth: '22px', minHeight: '22px', borderRadius: '50%',
                    background: 'var(--neko-btn-bg, rgba(255,255,255,0.65))',
                    backdropFilter: 'saturate(180%) blur(20px)',
                    border: 'var(--neko-btn-border, 1px solid rgba(255,255,255,0.18))',
                    display: 'none', alignItems: 'center', justifyContent: 'center',
                    color: '#4a90d9', cursor: 'pointer', userSelect: 'none',
                    boxShadow: 'var(--neko-btn-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 4px 8px rgba(0,0,0,0.08))',
                    transition: 'background 0.2s ease, color 0.2s ease, box-shadow 0.2s ease',
                    pointerEvents: 'auto', position: 'relative', flex: '0 0 22px', boxSizing: 'border-box'
                });

                let screenShareActive = false;
                let voiceSessionActive = false;

                const updateScreenShareButtonVisibility = () => {
                    const visible = voiceSessionActive || screenShareActive;
                    setVoiceSessionQuickButtonVisible(screenShareBtn, visible, 45);
                };

                const currentScreenShareState = () => readSessionScreenSharing();

                const updateScreenShareState = (active?: any) => {
                    screenShareActive = Boolean(active);
                    screenShareBtn.dataset.active = screenShareActive ? 'true' : 'false';
                    screenShareBtn.setAttribute('aria-pressed', screenShareActive ? 'true' : 'false');
                    const titleKey = screenShareActive ? 'voiceControl.stopShare' : 'buttons.screenShare';
                    const title = screenShareActive
                        ? (window.t ? window.t(titleKey) : '停止屏幕分享')
                        : (window.t ? window.t(titleKey) : '屏幕分享');
                    screenShareBtn.title = title;
                    screenShareBtn.setAttribute('aria-label', title);
                    screenShareBtn.setAttribute('data-i18n-title', titleKey);
                    screenShareBtn.setAttribute('data-i18n-aria', titleKey);
                    screenShareBtn.style.color = screenShareActive ? '#fff' : '#4a90d9';
                    screenShareBtn.style.background = screenShareActive
                        ? '#44b7fe'
                        : 'var(--neko-btn-bg, rgba(255,255,255,0.65))';
                    screenShareBtn.style.boxShadow = 'var(--neko-btn-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 4px 8px rgba(0,0,0,0.08))';
                    updateScreenShareButtonVisibility();
                };

                const updateVoiceSessionState = (active?: any) => {
                    voiceSessionActive = Boolean(active);
                    screenShareBtn.dataset.voiceSessionActive = voiceSessionActive ? 'true' : 'false';
                    updateScreenShareButtonVisibility();
                };

                const stopQuickButtonEvent = (event?: any) => { event.stopPropagation(); };
                ['pointerdown', 'mousedown', 'touchstart'].forEach((eventName?: any) => {
                    screenShareBtn.addEventListener(eventName, stopQuickButtonEvent);
                });

                const activateScreenShareQuickButton = (event?: any) => {
                    event.preventDefault();
                    event.stopPropagation();
                    if (typeof window.toggleScreenShare === 'function') {
                        window.toggleScreenShare();
                    }
                };

                screenShareBtn.addEventListener('click', activateScreenShareQuickButton);
                screenShareBtn.addEventListener('keydown', (event?: any) => {
                    if (!event.repeat && (event.key === 'Enter' || event.key === ' ')) {
                        activateScreenShareQuickButton(event);
                    }
                });
                screenShareBtn.addEventListener('mouseenter', () => {
                    monitorSvg.style.transform = 'scale(1.08)';
                    if (!screenShareActive) {
                        screenShareBtn.style.background = 'var(--neko-btn-bg-hover, rgba(255,255,255,0.8))';
                        screenShareBtn.style.boxShadow = 'var(--neko-btn-shadow-hover, 0 4px 8px rgba(0,0,0,0.08), 0 8px 16px rgba(0,0,0,0.08))';
                    }
                });
                screenShareBtn.addEventListener('mouseleave', () => {
                    monitorSvg.style.transform = 'scale(1)';
                    updateScreenShareState(screenShareActive);
                });

                const sessionControl: any = window.nekoSessionControl;
                let unsubscribeScreenShareState: any = null;
                if (sessionControl && typeof sessionControl.subscribeScreenSharing === 'function') {
                    unsubscribeScreenShareState = sessionControl.subscribeScreenSharing((sharing?: any) => {
                        updateScreenShareState(Boolean(sharing));
                    });
                } else if (sessionControl && typeof sessionControl.subscribe === 'function') {
                    unsubscribeScreenShareState = sessionControl.subscribe(() => {
                        updateScreenShareState(currentScreenShareState());
                    });
                }

                const micToggleHandler = (event?: any) => {
                    const active = Boolean(event && event.detail && event.detail.active);
                    const muteButtonData = this._floatingButtons && this._floatingButtons['mic-mute'];
                    if (muteButtonData && typeof muteButtonData.updateVisibility === 'function') {
                        muteButtonData.updateVisibility(active);
                    }
                    updateVoiceSessionState(active);
                };
                window.addEventListener('live2d-mic-toggle', micToggleHandler);

                getVoiceSessionQuickControlsRail(btnWrapper).appendChild(createVoiceSessionQuickControlSlot(screenShareBtn));
                updateScreenShareState(currentScreenShareState());
                updateVoiceSessionState(Boolean(window.isRecording));

                const screenShareData: any = {
                    button: screenShareBtn,
                    svg: monitorSvg,
                    updateState: updateScreenShareState,
                    updateVoiceSessionState: updateVoiceSessionState,
                    cleanup: () => {
                        if (typeof unsubscribeScreenShareState === 'function') {
                            unsubscribeScreenShareState();
                            unsubscribeScreenShareState = null;
                        }
                        window.removeEventListener('live2d-mic-toggle', micToggleHandler);
                        const slot = (screenShareBtn as any)._nekoVoiceSessionQuickControlSlot;
                        if (slot) slot.remove();
                        else screenShareBtn.remove();
                    }
                };

                if (this._floatingButtons) {
                    this._floatingButtons['screen-share-quick'] = screenShareData;
                }

                return screenShareData;
            };

            ManagerPrototype.createVoiceSessionQuickControls = function(this: any, btnWrapper?: any) {
                const screenShare = this.createScreenShareQuickButton(btnWrapper);
                const mute = this.createMicMuteButton(btnWrapper);
                return { screenShare, mute };
            };

            /**
             * 同步独立弹窗触发器（三角形）方向
             */
            ManagerPrototype.updateSeparatePopupTriggerIcon = function(this: any, buttonId?: any, expanded?: any) {
                if (!buttonId) return;

                const buttonData = this._floatingButtons && this._floatingButtons[buttonId];
                const triggerIcon = buttonData && buttonData.triggerImg
                    ? buttonData.triggerImg
                    : document.querySelector(`.${this._avatarPrefix}-trigger-icon-${buttonId}`);
                if (!triggerIcon) return;

                if (typeof expanded === 'boolean') {
                    triggerIcon.style.transform = expanded ? 'rotate(180deg)' : 'rotate(0deg)';
                    return;
                }

                const popup = document.getElementById(`${this._avatarPrefix}-popup-${buttonId}`);
                const popupExpanded = !!(
                    popup &&
                    popup.style.display === 'flex' &&
                    (popup.style.opacity !== '0' || popup.classList.contains('is-positioning'))
                );
                triggerIcon.style.transform = popupExpanded ? 'rotate(180deg)' : 'rotate(0deg)';
            };

            /**
             * 设置按钮激活状态
             */
            ManagerPrototype.setButtonActive = function(this: any, buttonId?: any, active?: any) {
                if (buttonId === 'screen') {
                    const screenShareQuickData = this._floatingButtons && this._floatingButtons['screen-share-quick'];
                    if (screenShareQuickData && typeof screenShareQuickData.updateState === 'function') {
                        screenShareQuickData.updateState(active);
                    }
                }
                if (buttonId === 'mic') {
                    const muteButtonData = this._floatingButtons && this._floatingButtons['mic-mute'];
                    if (muteButtonData && muteButtonData.updateVisibility) {
                        muteButtonData.updateVisibility(active);
                    }
                    const screenShareQuickData = this._floatingButtons && this._floatingButtons['screen-share-quick'];
                    if (screenShareQuickData && typeof screenShareQuickData.updateVoiceSessionState === 'function') {
                        screenShareQuickData.updateVoiceSessionState(active);
                    }
                }

                const buttonData = this._floatingButtons && this._floatingButtons[buttonId];
                if (!buttonData || !buttonData.button) return;

                if (typeof buttonData.updateState === 'function') {
                    buttonData.updateState(active);
                    return;
                }

                buttonData.button.dataset.active = active ? 'true' : 'false';
                buttonData.button.style.background = active
                    ? 'var(--neko-btn-bg-active, rgba(255, 255, 255, 0.75))'
                    : 'var(--neko-btn-bg, rgba(255, 255, 255, 0.65))';
                // 图标只有一层，亮起时靠 data-active 收色（见 neko-avatar-menu.css），不再换透明度

                this.updateSeparatePopupTriggerIcon(buttonId);

            };

            /**
             * 重置所有按钮状态
             */
            ManagerPrototype.resetAllButtons = function(this: any) {
                if (!this._floatingButtons) return;
                Object.keys(this._floatingButtons).forEach((btnId: any) => {
                    this.setButtonActive(btnId, false);
                });
            };

            /**
             * 同步按钮状态与全局状态
             */
            ManagerPrototype._syncButtonStatesWithGlobalState = function(this: any) {
                if (!this._floatingButtons) return;

                // 麦克风状态
                const isRecording = window.isRecording || false;
                if (this._floatingButtons.mic) {
                    this.setButtonActive('mic', isRecording);
                }

                // 桌面槽位由 social 取代，但移动布局仍有独立的 screen 按钮。
                // 桌面快捷按钮与移动端完整按钮都以 SessionControlStore 为真实状态，
                // 避免重建按钮后保留乐观状态。
                if (this._floatingButtons.screen || this._floatingButtons['screen-share-quick']) {
                    this.setButtonActive('screen', readSessionScreenSharing());
                }
            };

            /**
             * 清理浮动按钮
             */
            ManagerPrototype.cleanupFloatingButtons = function(this: any) {
                const opts = this._avatarButtonOptions;

                // Cancel before removing the old return container so no release
                // timeout or queued animation frame can publish stale drag state.
                if (this._returnButtonDragHandlers &&
                    typeof this._returnButtonDragHandlers.cleanup === 'function') {
                    this._returnButtonDragHandlers.cleanup();
                }

                if (this._floatingButtons) {
                    Object.values(this._floatingButtons).forEach((buttonData?: any) => {
                        if (buttonData && typeof buttonData.cleanup === 'function') {
                            buttonData.cleanup();
                        }
                    });
                }

                // 停止 RAF 循环
                if (this._uiUpdateLoopId !== null && this._uiUpdateLoopId !== undefined) {
                    cancelAnimationFrame(this._uiUpdateLoopId);
                    this._uiUpdateLoopId = null;
                }
                // 空闲低频模式下 UI 循环停在 pending 的再入定时器里：显式清掉，
                // 让停止即刻生效（不依赖定时器触发时的自检兜底）
                if (this._uiLoopIdleTimeout) {
                    clearTimeout(this._uiLoopIdleTimeout);
                    this._uiLoopIdleTimeout = null;
                }
                this._updateFloatingButtonsPositionNow = null;

                // 摘除浮动按钮 / 锁图标 ticker —— 下方会删掉它们的 DOM，但 _removeFloatingButtonsElement
                // 只调 el.remove() 不会摘 ticker；与 setupFloatingButtonsBase 同病：不在此处摘除，旧 ticker 会
                // 变成孤儿继续每帧 mutate 已脱离文档的节点（CPU 泄漏）。换模型时本方法被用于清理“切出去”的旧
                // manager（见 setupFloatingButtonsBase 的 otherPrefixes 分支、card_maker 等），正是该泄漏的真实触发点。
                if (this._lockIconTicker && this.pixi_app && this.pixi_app.ticker) {
                    try { this.pixi_app.ticker.remove(this._lockIconTicker); } catch (_: any) {}
                    this._lockIconTicker = null;
                }
                if (this._floatingButtonsTicker && this.pixi_app && this.pixi_app.ticker) {
                    try { this.pixi_app.ticker.remove(this._floatingButtonsTicker); } catch (_: any) {}
                    this._floatingButtonsTicker = null;
                }

                // 移除 DOM 元素（先清理自己的入场动画状态）
                document.querySelectorAll(`#${opts.containerElementId}, #${opts.lockIconId}, #${opts.returnContainerId}`)
                    .forEach((el: any) => _removeFloatingButtonsElement(el));

                // 移除侧边面板
                document.querySelectorAll(`[data-neko-sidepanel-owner^="${opts.popupPrefix}-popup-"]`).forEach((panel: any) => {
                    if (typeof window.clearAvatarSidePanelHoverState === 'function') {
                        window.clearAvatarSidePanelHoverState(panel);
                    } else {
                        if (panel._collapseTimeout) { clearTimeout(panel._collapseTimeout); panel._collapseTimeout = null; }
                        if (panel._hoverCollapseTimer) { clearTimeout(panel._hoverCollapseTimer); panel._hoverCollapseTimer = null; }
                        if (typeof panel._stopHoverPointerTracking === 'function') panel._stopHoverPointerTracking();
                    }
                    panel.remove();
                });

                // 移除事件监听
                if (this._uiWindowHandlers) {
                    this._uiWindowHandlers.forEach(({ event, handler, target, options: opts }: any) => {
                        (target || window).removeEventListener(event, handler, opts);
                    });
                    this._uiWindowHandlers = [];
                }

                if (this._returnButtonDragHandlers) {
                    document.removeEventListener('mousemove', this._returnButtonDragHandlers.mouseMove);
                    document.removeEventListener('mouseup', this._returnButtonDragHandlers.mouseUp);
                    document.removeEventListener('touchmove', this._returnButtonDragHandlers.touchMove);
                    document.removeEventListener('touchend', this._returnButtonDragHandlers.touchEnd);
                    document.removeEventListener('touchcancel', this._returnButtonDragHandlers.touchCancel);
                    document.removeEventListener('visibilitychange', this._returnButtonDragHandlers.visibilityChange);
                    window.removeEventListener('blur', this._returnButtonDragHandlers.windowBlur);
                    window.removeEventListener(
                        'neko:niri-pet-physical-crop-state-applied',
                        this._returnButtonDragHandlers.cropStateApplied
                    );
                    this._returnButtonDragHandlers = null;
                }

                if (this._physicsRestoreTimer) {
                    clearTimeout(this._physicsRestoreTimer);
                    this._physicsRestoreTimer = null;
                }

                // 清理锁定淡化相关的键盘 / blur 监听器
                if (this._mmdCtrlKeyDownListener) {
                    window.removeEventListener('keydown', this._mmdCtrlKeyDownListener);
                    this._mmdCtrlKeyDownListener = null;
                }
                if (this._mmdCtrlKeyUpListener) {
                    window.removeEventListener('keyup', this._mmdCtrlKeyUpListener);
                    this._mmdCtrlKeyUpListener = null;
                }
                if (this._mmdWindowBlurListener) {
                    window.removeEventListener('blur', this._mmdWindowBlurListener);
                    this._mmdWindowBlurListener = null;
                }
                if (this._mmdLockedHoverFadeChangedListener) {
                    window.removeEventListener('neko-locked-hover-fade-changed', this._mmdLockedHoverFadeChangedListener);
                    this._mmdLockedHoverFadeChangedListener = null;
                }
                this._setMmdLockedHoverFade = null;

                // 清理引用
                this._floatingButtons = null;
                this._floatingButtonsContainer = null;
                this._returnButtonContainer = null;
                this._buttonConfigs = null;
            };
        }
    });

    window.nekoIdleCatAudio = Object.freeze({
        isEnabled: isNekoIdleCatAudioEnabled,
        setEnabled: setNekoIdleCatAudioEnabled,
    });
}
