/**
 * frontend/app-shell/src/avatar/floating-controls/methods-buttons.ts
 * Migrated 1:1 from static/avatar/avatar-ui-buttons/methods-buttons.js (Track 1B-C4b).
 * Strictly zero top-level side effects: runtime initialization runs only when
 * `initMethodsButtons()` executes via `window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-base')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { AvatarButtonMixin } from './core';

export function initMethodsButtons(): void {
    (function setupSocialUnlockState() {
        const STORAGE_KEY = 'neko.social.unlock.v1';
        const LOCK_DAYS = 3;
        const DAY_MS = 24 * 60 * 60 * 1000;
        let midnightTimer: any = null;
        let localeListenerBound = false;
        let tutorialReadyRefreshBound = false;
        let tutorialLoadListenerBound = false;
        let fallbackFirstSeenDate: any = null;
        let lastPublishedUnlockStatus = '';

        function getLocalDateKey(date: any = new Date()) {
            const year = date.getFullYear();
            const month = String(date.getMonth() + 1).padStart(2, '0');
            const day = String(date.getDate()).padStart(2, '0');
            return `${year}-${month}-${day}`;
        }

        function parseDateKey(value?: any) {
            if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) {
                return null;
            }
            const [year, month, day] = value.split('-').map(Number);
            const date = new Date(year, month - 1, day);
            if (date.getFullYear() !== year || date.getMonth() !== month - 1 || date.getDate() !== day) {
                return null;
            }
            return { year, month, day };
        }

        function getCalendarDayDelta(firstSeenDate?: any, todayDate?: any) {
            const first = parseDateKey(firstSeenDate);
            const today = parseDateKey(todayDate);
            if (!first || !today) return 0;
            const firstUtc = Date.UTC(first.year, first.month - 1, first.day);
            const todayUtc = Date.UTC(today.year, today.month - 1, today.day);
            return Math.max(0, Math.floor((todayUtc - firstUtc) / DAY_MS));
        }

        function getEarlierDateKey(left?: any, right?: any) {
            const parsedLeft = parseDateKey(left);
            const parsedRight = parseDateKey(right);
            if (!parsedLeft) return parsedRight ? right : null;
            if (!parsedRight) return left;
            const leftUtc = Date.UTC(parsedLeft.year, parsedLeft.month - 1, parsedLeft.day);
            const rightUtc = Date.UTC(parsedRight.year, parsedRight.month - 1, parsedRight.day);
            return leftUtc <= rightUtc ? left : right;
        }

        function readTutorialState() {
            const tutorialApi = window.NekoSevenDayTutorialState;
            if (!tutorialApi || typeof tutorialApi.loadState !== 'function') return null;
            try {
                const state = tutorialApi.loadState({ persistMigration: false });
                return state && typeof state === 'object' ? state : null;
            } catch (_: any) {
                return null;
            }
        }

        function isExistingTutorialUser(state?: any) {
            if (!state) return false;
            const settledRounds = new Set([
                ...(Array.isArray(state.completedRounds) ? state.completedRounds : []),
                ...(Array.isArray(state.skippedRounds) ? state.skippedRounds : [])
            ].map(Number));
            const roundCount = Number(window.NekoSevenDayTutorialState?.ROUND_COUNT) || 7;
            for (let round = 1; round <= roundCount; round += 1) {
                if (!settledRounds.has(round)) return false;
            }
            return true;
        }

        function getUnlockedDateKey(todayDate?: any) {
            const unlockedDate = new Date(todayDate);
            unlockedDate.setDate(unlockedDate.getDate() - LOCK_DAYS);
            return getLocalDateKey(unlockedDate);
        }

        function publishUnlockStatus(status?: any) {
            if (!status || typeof window.dispatchEvent !== 'function'
                || typeof window.CustomEvent !== 'function') return;
            const detail: any = {
                firstSeenDate: status.firstSeenDate,
                unlocked: status.unlocked === true,
                existingUser: status.existingUser === true
            };
            const signature = `${detail.firstSeenDate}|${detail.unlocked ? 1 : 0}|${detail.existingUser ? 1 : 0}`;
            if (signature === lastPublishedUnlockStatus) return;
            try {
                window.dispatchEvent(new window.CustomEvent('neko-social-unlock-status', { detail }));
                lastPublishedUnlockStatus = signature;
            } catch (_: any) {
                // Electron preload 同步只是共享门控的镜像；失败不能影响喵宇宙入口本身。
            }
        }

        function readUnlockEvidence(todayDate?: any) {
            const today = getLocalDateKey(todayDate);
            const tutorialState = readTutorialState();
            const tutorialFirstSeenDate = tutorialState && parseDateKey(tutorialState.firstSeenDate)
                ? tutorialState.firstSeenDate
                : null;
            const existingUser = isExistingTutorialUser(tutorialState);
            let storedFirstSeenDate: any = null;
            try {
                const stored = window.localStorage && window.localStorage.getItem(STORAGE_KEY);
                if (parseDateKey(stored)) storedFirstSeenDate = stored;
            } catch (_: any) {
                // localStorage may be unavailable in private or restricted contexts.
            }

            let firstSeenDate = getEarlierDateKey(storedFirstSeenDate, tutorialFirstSeenDate);
            if (!firstSeenDate) firstSeenDate = fallbackFirstSeenDate || today;
            if (existingUser && getCalendarDayDelta(firstSeenDate, today) < LOCK_DAYS) {
                // 七日教程会把升级用户迁移为“全部轮次已结算”。将这个结论固化到
                // 社交入口自己的状态里，避免教程被重置后老用户又重新充能。
                firstSeenDate = getUnlockedDateKey(todayDate);
            }
            fallbackFirstSeenDate = firstSeenDate;

            if (storedFirstSeenDate !== firstSeenDate) {
                try {
                    if (window.localStorage) window.localStorage.setItem(STORAGE_KEY, firstSeenDate);
                } catch (_: any) {
                    // localStorage may be unavailable in private or restricted contexts.
                }
            }
            return { firstSeenDate, existingUser };
        }

        function getStatus(todayDate: any = new Date()) {
            const evidence = readUnlockEvidence(todayDate);
            const firstSeenDate = evidence.firstSeenDate;
            const today = getLocalDateKey(todayDate);
            const dayDelta = getCalendarDayDelta(firstSeenDate, today);
            const status: any = {
                firstSeenDate,
                dayDelta,
                remainingDays: Math.max(0, LOCK_DAYS - dayDelta),
                unlocked: evidence.existingUser || dayDelta >= LOCK_DAYS
            };
            publishUnlockStatus({ ...status, existingUser: evidence.existingUser });
            return status;
        }

        function getTitle(status?: any) {
            if (!status.unlocked) {
                return window.t
                    ? (window.t as any)('buttons.socialCharging', { days: status.remainingDays })
                    : `喵宇宙充能中 ${status.remainingDays}天后再回来看看吧`;
            }
            return window.t ? window.t('buttons.social') : '喵宇宙';
        }

        function applyButtonState(btn?: any, imgOff?: any, imgOn?: any, status: any = getStatus()) {
            if (!btn) return status;
            const locked = !status.unlocked;
            const title = getTitle(status);
            btn.dataset.socialButton = 'true';
            btn.dataset.socialLocked = locked ? 'true' : 'false';
            if (btn.dataset.nkTip !== undefined && !btn.hasAttribute('title')) {
                // 正悬停着：文案在自绘的小标签里（data-nk-tip），写回 title 会让浏览器提示也弹出来
                btn.dataset.nkTip = title;
                btn.setAttribute('aria-label', title);
            } else {
                btn.title = title;
            }
            btn.setAttribute('aria-disabled', locked ? 'true' : 'false');
            btn.removeAttribute('data-i18n-title');

            if (imgOff) imgOff.alt = title;
            if (imgOn) imgOn.alt = title;

            if (locked) {
                btn.style.cursor = 'default';
                btn.style.filter = 'grayscale(1)';
                btn.style.opacity = '0.58';
                btn.style.background = 'rgba(128, 128, 128, 0.45)';
                btn.style.border = 'var(--neko-btn-border, 1px solid rgba(255, 255, 255, 0.18))';
                btn.style.boxShadow = '0 2px 4px rgba(0,0,0,0.04)';
                btn.style.transform = 'scale(1)';
                if (imgOff && imgOn) {
                    imgOff.style.opacity = '0.75';
                    imgOn.style.opacity = '0';
                }
            } else {
                btn.style.cursor = 'pointer';
                btn.style.filter = '';
                btn.style.opacity = '';
                btn.style.background = 'var(--neko-btn-bg, rgba(255, 255, 255, 0.65))';
                btn.style.border = 'var(--neko-btn-border, 1px solid rgba(255, 255, 255, 0.18))';
                btn.style.boxShadow = 'var(--neko-btn-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 4px 8px rgba(0,0,0,0.08))';
            }
            return status;
        }

        function refreshButtons() {
            const status = getStatus();
            document.querySelectorAll('[data-social-button="true"]').forEach((btn?: any) => {
                // 图层是图标组件画的 SVG（没有图标组件时才是两张 img）
                const images = btn.querySelectorAll('img');
                applyButtonState(btn, btn.querySelector('.nk-orb__icon--off') || images[0], btn.querySelector('.nk-orb__icon--on') || images[1], status);
            });
            if (status.unlocked && midnightTimer) {
                clearTimeout(midnightTimer);
                midnightTimer = null;
            }
            return status;
        }

        function scheduleNextMidnight() {
            if (midnightTimer) clearTimeout(midnightTimer);
            const nextMidnight = new Date();
            nextMidnight.setHours(24, 0, 0, 50);
            midnightTimer = setTimeout(() => {
                refreshButtons();
                if (!getStatus().unlocked) scheduleNextMidnight();
            }, Math.max(1000, nextMidnight.getTime() - Date.now()));
        }

        function bindTutorialReadyRefresh() {
            if (tutorialReadyRefreshBound) return true;
            const tutorialApi = window.NekoSevenDayTutorialState;
            if (!tutorialApi || typeof tutorialApi.ready !== 'function') return false;
            tutorialReadyRefreshBound = true;
            Promise.resolve(tutorialApi.ready()).then(refreshButtons, refreshButtons);
            return true;
        }

        window.nekoSocialUnlock = window.nekoSocialUnlock || {
            getStatus,
            isUnlocked: (todayDate?: any) => getStatus(todayDate).unlocked,
            isLocked: (todayDate?: any) => !getStatus(todayDate).unlocked,
            applyButtonState,
            refreshButtons,
            registerButton: (btn?: any, imgOff?: any, imgOn?: any) => {
                const status = applyButtonState(btn, imgOff, imgOn);
                if (!localeListenerBound) {
                    window.addEventListener('localechange', refreshButtons);
                    localeListenerBound = true;
                }
                if (!bindTutorialReadyRefresh() && !tutorialLoadListenerBound) {
                    window.addEventListener('load', () => {
                        bindTutorialReadyRefresh();
                        refreshButtons();
                    }, { once: true });
                    tutorialLoadListenerBound = true;
                }
                if (!status.unlocked && !midnightTimer) scheduleNextMidnight();
                return status;
            }
        };
    })();

    (function setupCommunityEntryVisibility() {
        const STORAGE_KEY = 'neko.communityEntry.hidden';
        const CHANGE_EVENT = 'neko-community-entry-visibility-changed';
        let hidden = false;

        try {
            hidden = window.localStorage && window.localStorage.getItem(STORAGE_KEY) === 'true';
        } catch (_: any) {
            hidden = false;
        }

        function isHidden() {
            return hidden === true;
        }

        function apply() {
            document.querySelectorAll('[data-community-entry="true"]').forEach((wrapper?: any) => {
                wrapper.style.display = hidden ? 'none' : 'flex';
            });
        }

        function update(next?: any, { persist }: any = {}) {
            const changed = hidden !== next;
            hidden = next;
            if (persist) {
                try {
                    if (window.localStorage) window.localStorage.setItem(STORAGE_KEY, next ? 'true' : 'false');
                } catch (_: any) {}
            }
            apply();
            if (!changed) return;
            try {
                window.dispatchEvent(new CustomEvent(CHANGE_EVENT, { detail: { hidden: next } }));
            } catch (_: any) {}
        }

        function setHidden(next?: any) {
            update(next === true, { persist: true });
            return isHidden();
        }

        // 其他窗口改了偏好时同步（storage 事件只在别的窗口写入时触发）。
        window.addEventListener('storage', (event?: any) => {
            if (event.key !== STORAGE_KEY) return;
            update(event.newValue === 'true', { persist: false });
        });

        window.nekoCommunityEntry = window.nekoCommunityEntry || {
            STORAGE_KEY,
            CHANGE_EVENT,
            isHidden,
            setHidden,
            apply
        };
    })();

    (function () {
        function isReservedForTutorial() {
            try {
                if (window.isInTutorial === true) return true;
                const manager = window.universalTutorialManager;
                if (manager && manager.isTutorialRunning === true) return true;
                if (typeof window.isNekoShortcutBlockedByTutorial === 'function'
                    && window.isNekoShortcutBlockedByTutorial() === true) {
                    return true;
                }
            } catch (_: any) {}
            return false;
        }

        function isPopupOpen(prefix?: any) {
            const popup = document.getElementById(`${prefix}-popup-agent`);
            return !!(popup && popup.style.display === 'flex' && popup.style.opacity === '1');
        }

        function needsCaptureStream() {
            try {
                return typeof window.computerUseNeedsCaptureStream === 'function'
                    && window.computerUseNeedsCaptureStream() === true;
            } catch (_: any) {
                return false;
            }
        }

        // 返回 true 表示已经打开了喵能力界面、这次点击到此为止。
        function handleClick(event?: any, prefix?: any, manager?: any) {
            if (isReservedForTutorial() || isPopupOpen(prefix) || needsCaptureStream()) return false;
            const hud = window.AgentHUD;
            if (!hud || typeof hud.openPowerWindow !== 'function') return false;
            let opened: any = null;
            try {
                opened = hud.openPowerWindow();
            } catch (_: any) {
                opened = null;
            }
            // 窗口没开出来（被拦截、壳拒绝打开）：照旧弹小面板，这次点击不白点。
            if (!opened) return false;
            if (event) {
                event.preventDefault();
                event.stopImmediatePropagation();
            }
            // 原来点锤子会收起互斥的「设置」面板（渲染器监听里的 config.exclusive），这里照做。
            if (manager && typeof manager.closePopupById === 'function') {
                try {
                    manager.closePopupById('settings');
                } catch (_: any) {}
            }
            return true;
        }

        window.nekoAgentButton = window.nekoAgentButton || {
            isReservedForTutorial,
            needsCaptureStream,
            handleClick
        };
    })();

    Object.assign(AvatarButtonMixin.methods, {
        buttons(ManagerPrototype?: any, _prefix?: any, _options?: any) {
            ManagerPrototype.getDefaultButtonConfigs = function() {
                const iconVersion = window.APP_VERSION ? `?v=${window.APP_VERSION}` : `?v=${Date.now()}`;
                return [
                    {
                        id: 'mic',
                        emoji: '🎤',
                        icon: 'mic',
                        title: window.t ? window.t('buttons.voiceControl') : '语音聊天',
                        titleKey: 'buttons.voiceControl',
                        hasPopup: true,
                        toggle: true,
                        separatePopupTrigger: true,
                        iconOff: `/static/icons/mic_icon_off.png${iconVersion}`,
                        iconOn: `/static/icons/mic_icon_on.png${iconVersion}`
                    },
                    {
                        // 手机布局不渲染麦克风设置 trigger，因此保留一个可直接触发
                        // 屏幕分享的入口；桌面仍通过语音设置里的开关控制。
                        id: 'screen',
                        icon: 'screen',
                        title: window.t ? window.t('buttons.screenShare') : '屏幕分享',
                        titleKey: 'buttons.screenShare',
                        hasPopup: false,
                        toggle: true,
                        mobileOnly: true,
                        iconOff: `/static/icons/screen_icon_off.png${iconVersion}`,
                        iconOn: `/static/icons/screen_icon_on.png${iconVersion}`
                    },
                    {
                        // 喵能力平时收在快捷面板的磁贴里（folded），不占她身边的常驻位置。
                        // 按钮和小面板照常建在页面里：新手教程按 id 找它们，小面板打开时按钮会跟着显示。
                        id: 'agent',
                        emoji: '🔨',
                        icon: 'bolt',
                        folded: true,
                        title: window.t ? window.t('buttons.agentTools') : 'Agent工具',
                        titleKey: 'buttons.agentTools',
                        hasPopup: true,
                        popupToggle: true,
                        exclusive: 'settings',
                        iconOff: `/static/icons/Agent_off.png${iconVersion}`,
                        iconOn: `/static/icons/Agent_on.png${iconVersion}`
                    },
                    {
                        // 四芒星：打开快捷面板（三行常用设置 + 去各处的磁贴）。id 仍是 settings。
                        id: 'settings',
                        emoji: '⚙️',
                        icon: 'star',
                        title: window.t ? window.t('buttons.settings') : '设置',
                        titleKey: 'buttons.settings',
                        hasPopup: true,
                        popupToggle: true,
                        exclusive: 'agent',
                        iconOff: `/static/icons/set_off.png${iconVersion}`,
                        iconOn: `/static/icons/set_on.png${iconVersion}`
                    },
                    {
                        // N.E.K.O.Servers 社交平台入口（替代桌面 screen 槽位）。
                        id: 'social',
                        icon: 'planet',
                        title: window.t ? window.t('buttons.social') : '喵宇宙',
                        titleKey: 'buttons.social',
                        hasPopup: false,
                        iconOff: `/static/icons/neko_community_off.png${iconVersion}`,
                        iconOn: `/static/icons/neko_community_on.png${iconVersion}`,
                        imageRendering: 'auto'
                    },
                    {
                        id: 'goodbye',
                        emoji: '💤',
                        icon: 'cat-sleep',
                        title: window.t ? window.t('buttons.leave') : '休息一下',
                        titleKey: 'buttons.leave',
                        hasPopup: false,
                        iconOff: `/static/icons/rest_off.png${iconVersion}`,
                        iconOn: `/static/icons/rest_on.png${iconVersion}`
                    }
                ];
            };

            /**
             * 创建单个按钮及其包装器
             */
            ManagerPrototype.createButtonElement = function(this: any, config?: any, _buttonsContainer?: any, _index?: any) {
                const opts = this._avatarButtonOptions;
                const prefix = this._avatarPrefix;

                // 创建包装器
                const btnWrapper = document.createElement('div');
                if (config.mobileOnly) {
                    btnWrapper.dataset.mobileOnly = 'true';
                }
                if (config.id === 'social') {
                    btnWrapper.dataset.communityEntry = 'true';
                }
                btnWrapper.dataset.nkOrbWrap = config.id;
                if (config.folded) {
                    btnWrapper.dataset.nkFolded = 'true';
                }
                Object.assign(btnWrapper.style, {
                    position: 'relative',
                    display: 'flex',
                    alignItems: 'center',
                    gap: '8px',
                    pointerEvents: 'auto',
                    height: '48px',
                    minHeight: '48px',
                    flex: '0 0 48px',
                    boxSizing: 'border-box'
                });
                if (btnWrapper.dataset.communityEntry === 'true'
                    && window.nekoCommunityEntry && window.nekoCommunityEntry.isHidden()) {
                    btnWrapper.style.display = 'none';
                }

                const stopWrapperEvent = (e?: any) => { e.stopPropagation(); };
                ['pointerdown', 'pointermove', 'pointerup', 'mousedown', 'mousemove', 'mouseup', 'touchstart', 'touchmove', 'touchend'].forEach((evt: any) => {
                    btnWrapper.addEventListener(evt, stopWrapperEvent);
                });

                // 创建按钮
                const btn = document.createElement('div');
                btn.id = `${prefix}-btn-${config.id}`;
                btn.className = `${opts.buttonClassPrefix} nk-orb`;
                btn.dataset.nkOrb = config.id;
                btn.title = config.title;
                btn.setAttribute('role', 'button');
                btn.tabIndex = 0;
                btn.setAttribute('aria-label', config.title);
                if (config.titleKey) {
                    btn.setAttribute('data-i18n-title', config.titleKey);
                    btn.setAttribute('data-i18n-aria', config.titleKey);
                }

                let imgOff: any = null;
                let imgOn: any = null;

                // 创建按钮内容（图片或 emoji）
                if (config.icon && window.NekoIcons && window.NekoIcons.has(config.icon)) {
                    // 圆钮看得见的那个圆画在这一层（见 neko-avatar-menu.css）：各渲染器会往按钮本身写内联的背景和阴影，
                    // 画在按钮上就只能用 !important 去盖，而那样做不了关键帧动画。按钮本身只当可点的区域。
                    const face = document.createElement('span');
                    face.className = 'nk-orb__face';
                    face.setAttribute('aria-hidden', 'true');
                    btn.appendChild(face);
                    const iconLayers = document.createElement('span');
                    iconLayers.className = 'nk-orb__icons';
                    imgOff = window.NekoIcons.create(config.icon, { className: 'nk-orb__icon nk-orb__icon--off' });
                    imgOn = window.NekoIcons.create(config.icon, { className: 'nk-orb__icon nk-orb__icon--on' });
                    imgOff.style.opacity = '0.75';
                    imgOn.style.opacity = '0';
                    iconLayers.appendChild(imgOff);
                    iconLayers.appendChild(imgOn);
                    btn.appendChild(iconLayers);
                } else if (config.iconOff && config.iconOn) {
                    const imgContainer = document.createElement('div');
                    Object.assign(imgContainer.style, {
                        position: 'absolute',
                        inset: '-1px',
                        boxSizing: 'border-box',
                        pointerEvents: 'none'
                    });

                    imgOff = document.createElement('img');
                    imgOff.src = config.iconOff;
                    imgOff.alt = config.title;
                    Object.assign(imgOff.style, {
                        position: 'absolute',
                        inset: '0',
                        width: '100%',
                        height: '100%',
                        objectFit: 'contain',
                        display: 'block',
                        pointerEvents: 'none',
                        opacity: '0.75',
                        transition: 'opacity 0.3s ease',
                        imageRendering: config.imageRendering || 'auto'
                    });

                    imgOn = document.createElement('img');
                    imgOn.src = config.iconOn;
                    imgOn.alt = config.title;
                    Object.assign(imgOn.style, {
                        position: 'absolute',
                        inset: '0',
                        width: '100%',
                        height: '100%',
                        objectFit: 'contain',
                        display: 'block',
                        pointerEvents: 'none',
                        opacity: '0',
                        transition: 'opacity 0.3s ease',
                        imageRendering: config.imageRendering || 'auto'
                    });

                    imgContainer.appendChild(imgOff);
                    imgContainer.appendChild(imgOn);
                    btn.appendChild(imgContainer);
                } else if (config.emoji) {
                    btn.innerText = config.emoji;
                }

                // 按钮样式
                Object.assign(btn.style, {
                    width: '48px',
                    height: '48px',
                    boxSizing: 'border-box',
                    position: 'relative',
                    borderRadius: '50%',
                    background: 'var(--neko-btn-bg, rgba(255, 255, 255, 0.65))',
                    backdropFilter: 'saturate(180%) blur(20px)',
                    border: 'var(--neko-btn-border, 1px solid rgba(255, 255, 255, 0.18))',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    fontSize: '24px',
                    cursor: 'pointer',
                    userSelect: 'none',
                    boxShadow: 'var(--neko-btn-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 4px 8px rgba(0,0,0,0.08))',
                    transition: 'all 0.1s ease',
                    pointerEvents: 'auto'
                });

                if (config.id === 'social' && window.nekoSocialUnlock) {
                    // 捕获阶段拦截，保证各渲染器稍后注册的 click 监听器无法绕过锁定。
                    btn.addEventListener('click', (e?: any) => {
                        if (window.nekoSocialUnlock.isLocked()) {
                            e.preventDefault();
                            e.stopImmediatePropagation();
                        }
                    }, true);
                    window.nekoSocialUnlock.registerButton(btn, imgOff, imgOn);
                }

                if (config.id === 'agent' && window.nekoAgentButton) {
                    // 捕获阶段先处理：打开了喵能力界面就不再走各渲染器弹小面板的监听器。
                    btn.addEventListener('click', (e?: any) => {
                        window.nekoAgentButton.handleClick(e, prefix, this);
                    }, true);
                }

                // 阻止按钮上的指针事件传播
                const stopBtnEvent = (e?: any) => { e.stopPropagation(); };
                ['pointerdown', 'pointermove', 'pointerup', 'mousedown', 'mousemove', 'mouseup', 'touchstart', 'touchmove', 'touchend'].forEach((evt: any) => {
                    btn.addEventListener(evt, stopBtnEvent);
                });

                // 圆钮旁的小标签：悬停时把 title 挪到 data-nk-tip（样式用它画标签），离开再还回去，
                // 这样浏览器自带的提示不会跟着再弹一次；title 仍是文案的唯一来源（多语言刷新、喵宇宙充能提示都写它）。
                const stashTitleForTip = () => {
                    const title = btn.getAttribute('title');
                    if (title) {
                        btn.dataset.nkTip = title;
                        btn.setAttribute('aria-label', title);
                        btn.removeAttribute('title');
                    }
                };
                const restoreTitleFromTip = () => {
                    if (!btn.getAttribute('title') && btn.dataset.nkTip) {
                        btn.title = btn.dataset.nkTip;
                    }
                };
                btn.addEventListener('mouseenter', stashTitleForTip);
                btn.addEventListener('focus', stashTitleForTip);
                btn.addEventListener('mouseleave', restoreTitleFromTip);
                btn.addEventListener('blur', restoreTitleFromTip);
                btn.addEventListener('keydown', (e?: any) => {
                    if (e.key !== 'Enter' && e.key !== ' ') return;
                    e.preventDefault();
                    // 按住不放的自动重复不算：否则面板会跟着一开一关
                    if (e.repeat) return;
                    btn.click();
                });

                // 悬停效果
                btn.addEventListener('mouseenter', () => {
                    if (config.id === 'social' && window.nekoSocialUnlock && window.nekoSocialUnlock.isLocked()) {
                        window.nekoSocialUnlock.applyButtonState(btn, imgOff, imgOn);
                        return;
                    }
                    btn.style.transform = 'scale(1.05)';
                    btn.style.boxShadow = 'var(--neko-btn-shadow-hover, 0 4px 8px rgba(0,0,0,0.08), 0 8px 16px rgba(0,0,0,0.08))';
                    btn.style.background = 'var(--neko-btn-bg-hover, rgba(255, 255, 255, 0.8))';

                    if (config.separatePopupTrigger) {
                        const popup = document.getElementById(`${prefix}-popup-${config.id}`);
                        const isPopupVisible = popup && popup.style.display === 'flex' && popup.style.opacity === '1';
                        if (isPopupVisible) return;
                    }

                    if (imgOff && imgOn) {
                        imgOff.style.opacity = '0';
                        imgOn.style.opacity = '1';
                    }
                });

                btn.addEventListener('mouseleave', () => {
                    if (config.id === 'social' && window.nekoSocialUnlock && window.nekoSocialUnlock.isLocked()) {
                        window.nekoSocialUnlock.applyButtonState(btn, imgOff, imgOn);
                        return;
                    }
                    btn.style.transform = 'scale(1)';
                    btn.style.boxShadow = 'var(--neko-btn-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 4px 8px rgba(0,0,0,0.08))';
                    const isActive = btn.dataset.active === 'true';
                    const popup = document.getElementById(`${prefix}-popup-${config.id}`);
                    const isPopupVisible = popup && popup.style.display === 'flex' && popup.style.opacity === '1';
                    const shouldShowOnIcon = config.separatePopupTrigger
                        ? isActive
                        : (isActive || isPopupVisible);

                    btn.style.background = shouldShowOnIcon
                        ? 'var(--neko-btn-bg-active, rgba(255, 255, 255, 0.75))'
                        : 'var(--neko-btn-bg, rgba(255, 255, 255, 0.65))';

                    if (imgOff && imgOn) {
                        imgOff.style.opacity = shouldShowOnIcon ? '0' : '0.75';
                        imgOn.style.opacity = shouldShowOnIcon ? '1' : '0';
                    }
                });

                return { btnWrapper, btn, imgOff, imgOn };
            };

            ManagerPrototype.syncResponsiveButtonVisibility = function(buttonsContainer?: any) {
                const isMobile = typeof window.isMobileWidth === 'function'
                    ? window.isMobileWidth()
                    : window.innerWidth <= 768;
                buttonsContainer.querySelectorAll('[data-mobile-only="true"]').forEach((wrapper?: any) => {
                    wrapper.style.display = isMobile ? 'flex' : 'none';
                });
                const communityHidden = !!(window.nekoCommunityEntry && window.nekoCommunityEntry.isHidden());
                buttonsContainer.querySelectorAll('[data-community-entry="true"]').forEach((wrapper?: any) => {
                    wrapper.style.display = communityHidden ? 'none' : 'flex';
                });
            };

            /**
             * 创建"请她回来"按钮
             */
        }
    });
}
