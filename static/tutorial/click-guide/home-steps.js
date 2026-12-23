(function (root) {
    'use strict';
    const api = root.NekoClickGuide;
    const tools = ['screenshot', 'avatar', 'translate', 'jukebox', 'import', 'export', 'galgame'];
    const find = selector => api.resolveTarget(selector);
    const drawerOpen = () => document.querySelector('.compact-input-tool-drawer')?.dataset.compactInputToolDrawerOpen === 'true';
    const chatGlassRect = () => document.querySelector('.compact-chat-surface-frame')?.getBoundingClientRect();
    const t = key => root.t('clickGuide.' + key);
    let revealLock = () => {};
    const avatar = suffix => () => find(['live2d', 'vrm', 'mmd', 'pngtuber'].map(p => `#${p}-${suffix}`).join(','));
    const manager = () => {
        const button = avatar('btn-settings')();
        const prefix = button?.id.split('-')[0];
        return prefix && root[prefix + 'Manager'];
    };
    function step(id, target, options = {}) {
        return { id, title: t(id + '.title'), body: t(id + '.body'), target, ...options };
    }
    const click = (id, target, ready) => step(id, target, { advanceOnClick: true, requireClick: true, ready });
    const optional = (id, target, options) => step(id, target, { nextLabel: t('next'), ...options });
    const windowGuide = () => ({ title: t('openedWindow.title'), body: t('openedWindow.body'),
        nextLabel: t('openedWindow.close'),
        closePending: t('openedWindow.pending'),
        manualClose: t('openedWindow.manualClose'), returnToPage: t('openedWindow.returnToPage'),
        closeSelector: '[data-neko-window-control="close"], #backToMainBtn, .jukebox-close, .page-title-bar .close-page-btn, .neko-window-controls .close-btn, .chat-export-preview-close' });
    function popupView(id) {
        const button = avatar('btn-' + id)();
        const prefix = button?.id.split('-')[0];
        const popup = prefix && find(`#${prefix}-popup-${id}`);
        if (!popup) return null;
        return { title: t(id + '.title'), body: t(id + 'Menu.body'), target: popup,
            shape: 'rect', nextLabel: t('closeMenu'),
            onAdvance() { manager()?.closeAllPopups?.(); } };
    }

    function setToolDrawer(host, open, reason) {
        // A cached host may predate the drawer command. Issue just one request.
        const command = host.setCompactToolDrawerOpen ?? host.setCompactToolFanOpen;
        return command.call(host, open, reason);
    }

    function historyBarRect(element) {
        const button = element.getBoundingClientRect();
        const line = root.getComputedStyle(element, '::before');
        const width = line.width.endsWith('%')
            ? button.width * parseFloat(line.width) / 100 : parseFloat(line.width);
        const height = parseFloat(line.height);
        if (!Number.isFinite(width) || !Number.isFinite(height)) return button;
        const x = button.left + button.width / 2;
        const y = button.top + button.height / 2;
        return { left: x - width / 2, right: x + width / 2,
            top: y - height / 2, bottom: y + height / 2 };
    }

    function expandedHistoryRect(element) {
        const bar = historyBarRect(element);
        const panel = document.querySelector('.compact-export-history-anchor[data-compact-export-history-open="true"] .compact-export-history-panel');
        const area = panel?.getBoundingClientRect();
        if (!area?.width || !area?.height) return bar;
        return { left: Math.min(bar.left, area.left), top: Math.min(bar.top, area.top),
            right: Math.max(bar.right, area.right), bottom: Math.max(bar.bottom, area.bottom) };
    }

    function floatingButtonsRect(element) {
        const prefix = element.id.replace(/-floating-buttons$/, '');
        const buttons = ['mic', 'agent', 'social', 'settings', 'goodbye']
            .map(id => element.querySelector(`#${prefix}-btn-${id}`));
        const rects = buttons.filter(button => button && root.getComputedStyle(button).display !== 'none')
            .map(button => button.getBoundingClientRect()).filter(rect => rect.width && rect.height);
        if (!rects.length) return element.getBoundingClientRect();
        return { left: Math.min(...rects.map(rect => rect.left)),
            top: Math.min(...rects.map(rect => rect.top)),
            right: Math.max(...rects.map(rect => rect.right)),
            bottom: Math.max(...rects.map(rect => rect.bottom)) };
    }

    api.prepareChat = async function (chat = {}) {
        let signal = chat.signal || new AbortController().signal;
        await api.waitUntil(() => root.reactChatWindowHost?.getState && root.reactChatWindowHost?.openWindow,
            signal, 10000);
        const host = root.reactChatWindowHost;
        if (!host?.getState) throw new Error('chat_host_unavailable');
        const snapshot = host.getState();
        const chatWasVisible = document.getElementById('react-chat-window-overlay')?.hidden === false;
        const historyOpen = find('.compact-history-visibility-handle')?.getAttribute('aria-expanded') === 'true';
        const wasDrawerOpen = drawerOpen();
        const native = root.nekoChatWindow;
        let nativeSnapshot;
        // The compact desktop host shares the seven-day guide's temporary ownership.
        // Browsers and cached shells retain the original surface snapshot fallback.
        const prepare = root.appInterpage?.prepareClickGuideChat;
        if (prepare && host.getShellState?.()?.authoritativeSnapshotActive) {
            chat.lease = await prepare(chat.runId || api.createRunId('click-'), signal);
            if (!chat.lease) throw new Error('native_chat_not_ready');
            if (chat.lease.lost && root.AbortSignal?.any) {
                signal = root.AbortSignal.any([signal, chat.lease.lost]);
            }
        }
        try {
            if (!chat.lease) {
                if (native?.prepareExpandedForTutorial) {
                    nativeSnapshot = await native.prepareExpandedForTutorial();
                    if (!nativeSnapshot.ready) throw new Error('native_chat_not_ready');
                }
                await host.openWindow({ source: 'tutorial' });
            }
            await api.waitUntil(() => host.getState()?.mounted, signal, 10000);
            if (chat.lease?.lost?.aborted) throw new Error('native_chat_not_ready');
            if (!chat.lease) host.setChatSurfaceMode('compact');
            host.setCompactChatState('input');
        } catch (error) {
            try {
                if (chat.lease) await chat.lease.release();
                else if (nativeSnapshot?.wasCollapsed) await native.restoreCollapsedAfterTutorial?.();
                else if (!chatWasVisible) host.closeWindow?.();
            } catch (restoreError) {
                console.warn('[ClickGuide] Failed to restore chat after preparation:', restoreError);
            }
            throw error;
        }
        // The React composer appears on the next render; inspect its real draft only then.
        await api.waitUntil(() => !!document.querySelector('.compact-chat-surface-frame .composer-input')
            || host.getState()?.composerHidden, signal, 2000).catch(() => {});
        // Only presentation is restored. Drafts, attachments and user-selected switches are untouched.
        return async () => {
            let released;
            try {
                host.setAvatarToolMenuOpen(false, 'click-guide-end');
                host.deactivateAvatarTool();
                setToolDrawer(host, wasDrawerOpen, 'click-guide-end');
                host.setCompactHistoryOpen(historyOpen, 'click-guide-end');
                if (!chat.lease) host.setChatSurfaceMode(snapshot.chatSurfaceMode);
                host.setCompactChatState(snapshot.compactChatState);
            } finally {
                released = await chat.lease?.release();
            }
            if (released === false) throw new Error('native_chat_release_unconfirmed');
            if (chat.lease) return;
            if (nativeSnapshot?.wasCollapsed) await native.restoreCollapsedAfterTutorial?.();
            else if (!chatWasVisible) host.closeWindow?.();
        };
    };
    api.chatSteps = function ({ lease } = {}) {
        const host = () => root.reactChatWindowHost;
        const history = '.compact-history-visibility-handle';
        const historyOpen = () => find(history)?.getAttribute('aria-expanded') === 'true';
        let skipTools = false;
        const hasDraft = () => !!document.querySelector('.compact-input-tool-toggle[type="submit"]')
            || !!host()?.getState?.()?.composerAttachments?.length;
        const startedWithDraft = hasDraft();
        const inputAvailable = !!document.querySelector('.compact-chat-surface-frame .composer-input:not(:disabled):not([readonly])');
        let reviewedOverview = false;
        const items = [
            optional('chatOverview', '.compact-chat-surface-frame', {
                shape: 'rect', padding: 0, radiusMode: 'target',
                body() {
                    if (reviewedOverview) return t('chatOverviewBack.body');
                    if (startedWithDraft) return t('chatOverviewDraft.body');
                    if (!inputAvailable) return t('unavailable');
                    return t(find('.composer-input')?.value.trim() ? 'chatOverviewSend.body' : 'chatOverview.body');
                },
                requireInput: !startedWithDraft && inputAvailable,
                advanceOnKey: startedWithDraft || !inputAvailable ? null : 'Enter',
                keyTarget: '.compact-chat-surface-frame .composer-input',
                keyReady: element => !!element.value.trim(),
                ready: () => !document.querySelector('.composer-input')?.value.trim(),
                enter(signal, { backward } = {}) {
                    if (backward) {
                        reviewedOverview = true;
                        this.requireInput = false;
                        this.advanceOnKey = null;
                    }
                    host().setCompactChatState('input');
                    host().setCompactHistoryOpen(false, 'click-guide-overview');
                    setToolDrawer(host(), false, 'click-guide-overview');
                }
            }),
            { ...click('history', history, historyOpen),
                shape: 'rect', catEars: true,
                focusRect: element => historyOpen() ? expandedHistoryRect(element) : historyBarRect(element),
                animateFocus: historyOpen, cursorVisible: () => !historyOpen(),
                async onAdvance({ by, signal }) {
                    if (by !== 'target') return;
                    await api.waitUntil(historyOpen, signal);
                    const revealUntil = Date.now() + 550;
                    await api.waitUntil(() => Date.now() >= revealUntil, signal, 3000);
                },
                enter() { host().setCompactHistoryOpen(false, 'click-guide'); } },
            { ...click('historyClose', history, () => find(history)?.getAttribute('aria-expanded') === 'false'),
                shape: 'rect', catEars: true, focusRect: historyBarRect,
                animateFocus: true, cursorOnTarget: true,
                secondaryTarget: '.compact-export-history-anchor[data-compact-export-history-open="true"] .compact-export-history-panel',
                secondaryShape: 'rect',
                enter(signal, { backward } = {}) {
                    if (backward) host().setCompactHistoryOpen(true, 'click-guide-back');
                } },
            // 有草稿时指挪到圆钮左边的小加号；条太窄（不到 220）时小加号不挪出来、点不到，
            // 这时找不到目标，走现成的「暂时不可用，点下一步继续」，不去高亮一个看不见的按钮
            step('tools', () => find(hasDraft() ? '.compact-input-tool-plus[data-out]' : '.compact-input-tool-toggle[type="button"]'), {
                // 抽屉只能点开（悬停不展开）：点到加号、等抽屉真的开了才往下走
                advanceOnClick: true, ready: drawerOpen,
                cardAvoid: chatGlassRect,
                body: () => t(hasDraft() ? 'toolsDraft.body' : 'tools.body'),
                enter() {
                    host().setCompactChatState('input');
                    setToolDrawer(host(), false, 'click-guide-tools');
                },
                onAdvance({ by }) {
                    skipTools = by === 'next';
                },
                nextLabel: t('skipTools')
            })
        ];
        tools.forEach((tool) => {
            items.push(optional(tool, `.compact-input-tool-item-${tool}`, {
                when: () => !skipTools,
                body: () => t(tool + '.body') + ' ' + t('toolContinueHint'),
                advanceOnClick: true,
                consumeTargetClick: true,
                cardAvoid: chatGlassRect,
                async enter(signal) {
                    if (host().getChatSurfaceMode() === 'minimized') {
                        if (lease) {
                            if (!await lease.setPresentation('expanded')) return;
                        } else host().setChatSurfaceMode('compact');
                    }
                    if (signal?.aborted) return;
                    host().setAvatarToolMenuOpen(false, 'click-guide');
                    host().deactivateAvatarTool();
                    if (find(history)?.getAttribute('aria-expanded') === 'true') {
                        host().setCompactHistoryOpen(false, 'click-guide-tools');
                    }
                    // 打开就能看到，不用转；不动草稿。用户可能把这一个拿掉了：把讲的是哪个写在理由里，聊天窗临时补上它
                    setToolDrawer(host(), true, 'click-guide:' + tool);
                }
            }));
        });
        items.push({ ...click('minimize', '.compact-chat-minimize-ball', () => host().getChatSurfaceMode() === 'minimized'),
            // This demonstration must not change the saved presentation or override a game round.
            consumeTargetClick: !!lease,
            async onAdvance({ by }) {
                if (by === 'target' && lease && !await lease.setPresentation('minimized')) {
                    throw new Error('native_chat_not_ready');
                }
            },
            async enter(signal) {
                if (host().getChatSurfaceMode() === 'minimized') {
                    if (lease) {
                        if (!await lease.setPresentation('expanded')) return;
                    } else host().setChatSurfaceMode('compact');
                }
                if (signal?.aborted) return;
                host().setAvatarToolMenuOpen(false, 'click-guide');
                host().deactivateAvatarTool();
                setToolDrawer(host(), false, 'click-guide');
                host().setCompactHistoryOpen(false, 'click-guide');
            } });
        items.push({ ...click('restore', '#react-chat-window-shell.is-minimized', () => host().getChatSurfaceMode() === 'compact'),
            when: () => host().getChatSurfaceMode() === 'minimized',
            // The actual ball click belongs to the user. Stop overriding their requested surface.
            async onAdvance({ by }) {
                if (by === 'target' && lease && !await lease.release()) {
                    throw new Error('native_chat_release_unconfirmed');
                }
            },
            nativeTarget: 'minimizedBall', shape: 'circle' });
        return items;
    };
    api.floatingSteps = function () {
        const close = () => manager()?.closeAllPopups?.();
        let wentHome = false;
        return [
            optional('floatingOverview', () => {
                const prefix = root.universalTutorialManager?.constructor.detectModelPrefix();
                return prefix && find(`#${prefix}-floating-buttons`);
            }, { shape: 'rect', focusRect: floatingButtonsRect, enter: close,
                advanceOnClick: true, consumeTargetClick: true,
                acceptTargetClick(event, group) {
                    const button = event.target.closest?.('[id$="-btn-mic"], [id$="-btn-agent"], [id$="-btn-social"], [id$="-btn-settings"], [id$="-btn-goodbye"]');
                    return !!button && group.contains(button);
                },
                cursorTarget: avatar('btn-mic'),
                // 用户隐藏了喵宇宙按钮时，总览里也不再提它
                body: () => t(root.nekoCommunityEntry && root.nekoCommunityEntry.isHidden()
                    ? 'floatingOverviewWithoutSocial' : 'floatingOverview.body') + ' ' + t('floatingOverviewContinueHint') }),
            optional('mic', avatar('btn-mic'), { enter: close, view: () => popupView('mic') }),
            optional('agent', avatar('btn-agent'), { enter: close, view: () => popupView('agent'), windowGuide: windowGuide() }),
            optional('social', avatar('btn-social'), { enter: close, windowGuide: windowGuide(),
                // 标题直接用按钮名，各语言里喵宇宙的叫法只维护 buttons.social 一处
                title: root.t('buttons.social'),
                // 用户隐藏了喵宇宙入口时按钮不在，直接跳过这一步。
                when: () => !(root.nekoCommunityEntry && root.nekoCommunityEntry.isHidden()), view() {
                return find('.neko-social-embed-close')
                    ? click('socialClose', '.neko-social-embed-close', () => !find('.neko-social-embed-close')) : null;
            } }),
            optional('settings', avatar('btn-settings'), { enter: close,
                view: () => popupView('settings'), windowGuide: windowGuide() }),
            optional('goodbye', avatar('btn-goodbye'), {
                async enter(signal, { backward } = {}) {
                    close();
                    if (backward && find('.neko-idle-return-btn')) {
                        find('.neko-idle-return-btn').click();
                        await api.waitUntil(() => !!avatar('btn-goodbye')(), signal);
                    }
                },
                advanceOnClick: true, ready: () => !!find('.neko-idle-return-btn'),
                onAdvance({ by }) { wentHome = by === 'target'; }
            }),
            step('return', '.neko-idle-return-btn', {
                when: () => wentHome && !!find('.neko-idle-return-btn'),
                advanceOnClick: true, ready: () => !!avatar('btn-settings')(),
                requireClick: true,
                async enter(signal, { backward } = {}) {
                    if (backward && !find('.neko-idle-return-btn')) {
                        avatar('btn-goodbye')()?.click();
                        await api.waitUntil(() => !!find('.neko-idle-return-btn'), signal);
                    }
                }
            }),
            optional('lock', avatar('lock-icon'), { enter() { close(); revealLock(); } }),
            step('finish', null, { nextLabel: t('finishButton') })
        ];
    };
    api.prepareFloating = async function () {
        const prefix = root.universalTutorialManager.constructor.detectModelPrefix();
        const signal = new AbortController().signal;
        const isAway = () => root[prefix + 'Manager']?._goodbyeClicked === true || root[prefix + 'Manager']?._isInReturnState === true;
        const wasAway = isAway();
        const recall = async () => {
            await api.waitUntil(() => !!find('.neko-idle-return-btn'), signal);
            find('.neko-idle-return-btn').click();
            await api.waitUntil(() => !isAway(), signal);
        };
        if (wasAway) await recall();
        await api.waitUntil(() => document.getElementById(prefix + '-floating-buttons'), signal);
        const container = document.getElementById(prefix + '-floating-buttons');
        const oldMarker = container.getAttribute('data-in-tutorial');
        const styles = ['display', 'opacity', 'visibility'].map(name => [name, container.style.getPropertyValue(name), container.style.getPropertyPriority(name)]);
        const mgr = root[prefix + 'Manager'];
        let lock = document.getElementById(prefix + '-lock-icon');
        let lockStyles = lock && ['display', 'opacity', 'visibility'].map(name => [name, lock.style.getPropertyValue(name), lock.style.getPropertyPriority(name)]);
        // Near a screen edge the lock icon can overlap the last toolbar button.
        // Keep its own lesson separate without moving the model or the toolbar.
        lock?.classList.add('click-guide-hidden-control');
        revealLock = () => {
            const currentLock = document.getElementById(prefix + '-lock-icon');
            if (currentLock !== lock) {
                lock?.classList.remove('click-guide-hidden-control');
                lock = currentLock;
                lockStyles = lock && ['display', 'opacity', 'visibility'].map(name => [name, lock.style.getPropertyValue(name), lock.style.getPropertyPriority(name)]);
            }
            lock?.classList.remove('click-guide-hidden-control');
            if (lock) {
                lock.style.setProperty('display', 'block', 'important');
                lock.style.setProperty('opacity', '1', 'important');
                lock.style.setProperty('visibility', 'visible', 'important');
            }
        };
        const openMenus = ['mic', 'agent', 'settings'].filter(id => find(`#${prefix}-popup-${id}`));
        container.setAttribute('data-in-tutorial', 'true');
        container.style.display = 'flex';
        container.style.opacity = '1';
        container.style.visibility = 'visible';
        return async () => {
            try {
                if (!wasAway && isAway()) {
                    await recall();
                }
                mgr?.closeAllPopups?.();
                for (const id of openMenus) {
                    const popup = document.getElementById(`${prefix}-popup-${id}`);
                    if (popup && (popup.style.display !== 'flex' || popup._hideTimeoutId)) mgr?.showPopup?.(id, popup);
                }
            } finally {
                revealLock = () => {};
                lock?.classList.remove('click-guide-hidden-control');
                for (const [name, value, priority] of isAway() ? [] : (lockStyles || [])) {
                    if (value) lock.style.setProperty(name, value, priority);
                    else lock.style.removeProperty(name);
                }
                if (oldMarker === null) container.removeAttribute('data-in-tutorial');
                else container.setAttribute('data-in-tutorial', oldMarker);
                for (const [name, value, priority] of isAway() ? [] : styles) {
                    if (value) container.style.setProperty(name, value, priority);
                    else container.style.removeProperty(name);
                }
                if (wasAway && !isAway()) {
                    // Restore the original away state through the existing button handler.
                    document.getElementById(prefix + '-btn-goodbye')?.click();
                    await api.waitUntil(isAway, signal);
                }
            }
        };
    };
})(window);
