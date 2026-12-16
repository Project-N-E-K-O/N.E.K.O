(function () {
    'use strict';

    const I = window.__appReactChatWindowParts;
    const LONG_PRESS_MS = 500;
    const MOVE_TOLERANCE = 8;
    const HOVER_EXIT_MS = 100;
    const READ_KEY_LIMIT = 20;
    // 气泡最大的外框（static/css/minimized-chat-message.css 的 --message-bubble-max-inline-size 和
    // --message-max-block-size，再加两边影子）；同窗时打开前先按这么大给它腾地方。
    const SAME_WINDOW_PREVIEW_MAX_WIDTH = 328 + 28;
    const SAME_WINDOW_PREVIEW_MAX_HEIGHT = 280 + 28;
    // 同窗：视图改大小是同步的，可本页的视口要等渲染进程收到新尺寸才跟上（异步）。腾完地方后
    // 先等视口跟上（resize 事件）再量；万一等不到（比如没真变），过了这么多帧、这么久照样摆。
    // 两样都要够：高刷新率的屏上几帧只有二三十毫秒，新尺寸可能还在路上。
    const SAME_WINDOW_VIEWPORT_WAIT_FRAMES = 6;
    const SAME_WINDOW_VIEWPORT_WAIT_MS = 80;
    const SAME_WINDOW_HIDDEN_CHECK_MS = 500;
    let sameWindowViewportWait = null;
    // 上次是等够了时间、按还没跟上的视口摆的。真跟上时重摆一次；只补一次，免得一直跟不上时来回摆。
    let placedTooEarly = false;
    // 上次摆气泡时它有多宽，以及内容想要多高（上下放不下时，摆出来的比想要的矮）。
    let placedPanelWidth = 0;
    let placedPreferredHeight = 0;
    // 每次发起打开加一；关闭动画放完时若已经又发起了打开，旧的关闭回调不再藏面板。
    let previewOpenGeneration = 0;
    let message = null;
    // Recent read reply keys, so an older reply stays read when a newer one is withdrawn.
    const readKeys = new Set();
    let restoredReplyKeys = null;
    let published = null;
    let handle;
    let panel;
    let view;
    let dismissTimer;
    let touch;
    let suppressTouchEnd = false;
    let hovering = false;
    let desktopRequested = false;
    let desktopPinned = false;
    const previewShownTerminalKeys = new Set();

    function recordPreviewShownTasks(list) {
        if (!Array.isArray(list)) return;
        list.forEach(item => {
            if (item && typeof item._terminalSeenKey === 'string' && item._terminalSeenKey) {
                previewShownTerminalKeys.add(item._terminalSeenKey);
            }
        });
    }

    function flushPreviewShownTasksSeen() {
        if (!previewShownTerminalKeys.size) return;
        const seenKeys = Array.from(previewShownTerminalKeys);
        previewShownTerminalKeys.clear();
        if (typeof I.markBallBadgeSeen === 'function') {
            I.markBallBadgeSeen(seenKeys);
        }
    }

    function isYarnBall() {
        return I.minimized && !I.getShell()?.classList.contains('is-legacy-full-ball');
    }

    function canPreview() {
        return isYarnBall()
            && !I.getOverlay()?.hidden
            && I.getShell()?.dataset.nekoCat1PlayHidden !== 'true'
            && !I.isYuiGuideDragLocked();
    }

    function getTasksPreview() {
        return typeof I.getBallTasksPreview === 'function' ? I.getBallTasksPreview() : [];
    }

    function hasPreviewContent() {
        return Boolean(message) || getTasksPreview().length > 0;
    }

    // 小球和气泡由本页画：网页，以及同窗的桌面聊天页（老的宿主没有这个判断时按原来的桌面判断）。
    function usesPageBall() {
        if (typeof I.usesPageMinimizedBall === 'function') return I.usesPageMinimizedBall();
        return !(typeof I.isElectronChatWindow === 'function' && I.isElectronChatWindow());
    }

    function getPreviewLabels() {
        return {
            chatLabel: I.getI18nText('chat.title', 'Chat'),
            closeLabel: I.getI18nText('common.close', 'Close'),
            replyLabel: I.getI18nText('chat.minimizedTaskReply', '回复'),
            detailLabel: I.getI18nText('agent.taskHud.openDetailShort', '详文'),
            tasksLabel: I.getI18nText('chat.minimizedTasksHeading', '使魔动态'),
            statusLabels: {
                waiting_user: I.getI18nText('agent.taskHud.statusWaitingUser', '等你回话'),
                running: I.getI18nText('agent.taskHud.statusRunning', '运行中'),
                queued: I.getI18nText('agent.taskHud.statusQueued', '队列中'),
                completed: I.getI18nText('agent.taskHud.statusCompleted', '已完成'),
                failed: I.getI18nText('agent.taskHud.statusFailed', '失败'),
                blocked: I.getI18nText('agent.taskHud.statusBlocked', '卡住了'),
                cancelled: I.getI18nText('agent.taskHud.statusCancelled', '已取消'),
            },
        };
    }

    function buildWebPreviewPayload() {
        const base = message ? { ...message } : { key: '', text: '' };
        return {
            ...base,
            ...getPreviewLabels(),
            tasks_preview: getTasksPreview(),
        };
    }

    function handlePreviewAction(action) {
        if (!action || typeof action !== 'object') return;
        hovering = false;
        closePreview();
        if (action.kind === 'focus_chat') {
            if (typeof I.openWindow === 'function') I.openWindow();
            else if (typeof I.toggleMinimized === 'function' && I.minimized) I.toggleMinimized();
        } else if (action.kind === 'open_power_detail' && action.detailRef) {
            if (window.AgentHUD && typeof window.AgentHUD.openPowerWindow === 'function') {
                window.AgentHUD.openPowerWindow(action.detailRef);
            }
        }
    }

    function sendGesture(gesture) {
        const rect = window.__nekoMinimizedChatBallScreenRect;
        I.dispatchHostEvent('minimized-message-preview-gesture', { gesture, anchor: rect });
    }

    // 气泡在显示：已经打开，或者同窗时正等视口跟上要打开。
    function isPreviewShowing() {
        return Boolean(view?.isOpen() || sameWindowViewportWait?.open);
    }

    function closePreview() {
        window.clearTimeout(dismissTimer);
        window.clearTimeout(hiddenCheckTimer);
        placedTooEarly = false;
        if (sameWindowViewportWait) {
            // 还在等视口跟上就关了：不再打开，视图缩回只包着球。
            const waitedToOpen = sameWindowViewportWait.open && !view?.isOpen();
            sameWindowViewportWait = null;
            if (waitedToOpen && panel) {
                panel.hidden = true;
                fitSameWindowView('preview-closed');
            }
        }
        const wasOpen = Boolean(view?.isOpen() || desktopRequested);
        if (view?.isOpen()) {
            const closingGeneration = previewOpenGeneration;
            void view.setOpen(false).then(finished => {
                if (!finished || view.isOpen() || closingGeneration !== previewOpenGeneration) return;
                panel.hidden = true;
                // 同窗：气泡收完，视图缩回只包着球。
                fitSameWindowView('preview-closed');
            });
        }
        if (desktopRequested) {
            desktopRequested = false;
            desktopPinned = false;
            sendGesture('dismiss');
        }
        if (wasOpen) {
            flushPreviewShownTasksSeen();
        } else {
            previewShownTerminalKeys.clear();
        }
    }

    function scheduleClose() {
        if (desktopRequested) {
            // The desktop shell owns the pinned state and ignores `leave` while pinned.
            // Keep the request alive while pinned so an outside press still sends `dismiss`.
            sendGesture('leave');
            if (!desktopPinned) {
                desktopRequested = false;
                flushPreviewShownTasksSeen();
            }
            return;
        }
        if (!usesPageBall()) return;
        window.clearTimeout(dismissTimer);
        dismissTimer = window.setTimeout(closePreview, HOVER_EXIT_MS);
    }

    function rememberRead(key) {
        if (!key) return;
        readKeys.delete(key);
        readKeys.add(key);
        if (readKeys.size > READ_KEY_LIMIT) readKeys.delete(readKeys.values().next().value);
    }

    function markRead(key) {
        if (message?.key !== key || readKeys.has(key)) return;
        rememberRead(key);
        // 只有球上的未读标记变了，气泡的内容和大小没变，不用重摆。
        I.syncMinimizedChatMessage({ relayout: false });
    }

    // 同窗：本页叠在形象窗上，视图只贴着球。气泡打开前先把视图撑到够放（球上方或下方，
    // 按工作区里哪边放得下），放好、打开以后再收紧到球加气泡；元素在屏幕上的位置不变。
    function fitSameWindowView(reason, extraRects) {
        const api = typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
        if (!api || typeof api.fitMinimized !== 'function' || !I.minimized) return;
        try { api.fitMinimized({ reason, extraRects }); } catch (_) {}
    }

    // 返回视图大小变没变：变了的话本页视口还没跟上，先别量。
    function reserveSameWindowPreviewRoom() {
        const api = typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
        if (!api || typeof api.fitMinimized !== 'function' || !handle) return false;
        const gap = 8;
        const ball = typeof I.getMinimizedBallAnchorRect === 'function'
            ? I.getMinimizedBallAnchorRect(handle)
            : handle.getBoundingClientRect();
        const width = SAME_WINDOW_PREVIEW_MAX_WIDTH + 2 * gap;
        const height = SAME_WINDOW_PREVIEW_MAX_HEIGHT + 2 * gap;
        const workArea = typeof api.getWorkArea === 'function' ? api.getWorkArea() : null;
        const view = typeof api.getBounds === 'function' ? api.getBounds() : null;
        // 工作区在球上方、下方各剩多少。和 placePreview 一样挑：上方够就放上方，不够就放宽敞的那边。
        const above = workArea && view ? ball.top - (workArea.y - view.y) : Infinity;
        const below = workArea && view ? workArea.y + workArea.height - view.y - ball.bottom : 0;
        const showAbove = above >= height || above >= below;
        const ballCenter = (ball.left + ball.right) / 2;
        const room = {
            left: ballCenter - width / 2,
            top: showAbove ? ball.top - height : ball.bottom,
            width,
            height,
        };
        fitSameWindowView('preview-room', [room]);
        const after = typeof api.getBounds === 'function' ? api.getBounds() : null;
        return !!(view && after && (after.width !== view.width || after.height !== view.height));
    }

    function readViewportSize() {
        const viewport = window.visualViewport;
        return {
            width: viewport?.width ?? document.documentElement.clientWidth,
            height: viewport?.height ?? document.documentElement.clientHeight,
        };
    }

    // 本页的视口是不是已经和视图现在一样大。视图收紧又撑开时，收紧那次的 resize 可能晚到，
    // 按那个小视口摆会把气泡压窄压矮。读不到视图大小就当作已经跟上。
    function isSameWindowViewportSettled(api) {
        const bounds = typeof api.getBounds === 'function' ? api.getBounds() : null;
        const { width, height } = readViewportSize();
        return !bounds || (Math.abs(width - bounds.width) <= 2 && Math.abs(height - bounds.height) <= 2);
    }

    // 视口跟上了（或等够了帧）：按新视口摆气泡，需要的话打开，再把视图收紧到球加气泡。
    // tooEarly：等够了时间、视口还没跟上就摆的，真跟上时要补摆一次。
    function settleSameWindowViewport(tooEarly = false) {
        const wait = sameWindowViewportWait;
        if (!wait) return;
        sameWindowViewportWait = null;
        placedTooEarly = false;
        if (!panel || !I.minimized || (panel.hidden && !wait.open)) return;
        placedTooEarly = tooEarly;
        panel.hidden = false;
        placePreview();
        if (wait.open) void view.setOpen(true);
        fitSameWindowView(wait.reason);
        // 推迟打开的气泡到这时才真的显示出来：当时的任务和回复到这时才算看过。
        if (wait.open) {
            recordPreviewShownTasks(getTasksPreview());
            if (message?.key) markRead(message.key);
        }
    }

    function waitSameWindowViewport(reason, open, retry = false) {
        if (sameWindowViewportWait) {
            sameWindowViewportWait.reason = reason;
            sameWindowViewportWait.open = sameWindowViewportWait.open || open;
            return;
        }
        const wait = { reason, open, frames: 0, startedAt: 0 };
        sameWindowViewportWait = wait;
        const tick = (now) => {
            if (sameWindowViewportWait !== wait) return;
            if (!wait.frames) wait.startedAt = now;
            wait.frames += 1;
            const api = I.getSameWindowChatApi();
            const waitedLongEnough = wait.frames >= SAME_WINDOW_VIEWPORT_WAIT_FRAMES
                && now - wait.startedAt >= SAME_WINDOW_VIEWPORT_WAIT_MS;
            const caughtUp = Boolean(api && isSameWindowViewportSettled(api));
            if (waitedLongEnough || caughtUp) {
                settleSameWindowViewport(!caughtUp && !retry);
                return;
            }
            requestAnimationFrame(tick);
        };
        requestAnimationFrame(tick);
    }

    // 开着的气泡内容变了（新回复更长、多了任务）：同窗时先按最大的样子腾地方再摆，摆好再收紧，
    // 免得按已经收紧的视图把气泡压窄压矮。
    function replaceOpenPreview(reason, retry = false) {
        // 已经在等视口时一并等：地方已经按最大的腾好了，尺寸没变也不代表视口跟上了上一次的变化。
        if (sameWindowViewportWait || reserveSameWindowPreviewRoom()) {
            waitSameWindowViewport(reason, false, retry);
            return;
        }
        placePreview();
        fitSameWindowView(reason);
    }

    // 同窗：桌面端把聊天藏起来（全部隐藏、关聊天、你画我猜）时页面收不到 pointerleave，也没有别的事件
    // （视图藏着页面照常跑，document.hidden 不变），气泡会一直留到聊天再亮出来。开着时隔一会儿问一次桌面端。
    let hiddenCheckTimer = 0;
    function watchSameWindowHidden() {
        window.clearTimeout(hiddenCheckTimer);
        if (!isPreviewShowing() || typeof I.getSameWindowChatApi !== 'function' || !I.getSameWindowChatApi()) return;
        const desktop = window.nekoChatWindow;
        if (typeof desktop?.isIdleTargetAvailable === 'function' && desktop.isIdleTargetAvailable() === false) {
            hovering = false;
            closePreview();
            return;
        }
        hiddenCheckTimer = window.setTimeout(watchSameWindowHidden, SAME_WINDOW_HIDDEN_CHECK_MS);
    }

    // 气泡里的内容自己变了大小（字体晚到、换行变了）。
    function onPreviewContentResize() {
        if (!view.isOpen()) return;
        const api = typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
        if (!api) {
            placePreview();
            return;
        }
        // 同窗：视图已经收紧到气泡那么大，变高了要先腾地方再摆，直接摆会被裁掉。
        // 只变宽（一行字换了字体）也要重摆，气泡和尾巴是按宽度对准毛线球的。
        // 宽高都没变就不动，免得刚打开时白白多撑一次。
        if (sameWindowViewportWait) return;
        if (Math.abs(view.preferredHeight() - placedPreferredHeight) > 1
            || Math.abs(panel.offsetWidth - placedPanelWidth) > 1) {
            replaceOpenPreview('preview-layout');
        } else {
            // 大小不变，但字可能刚好超出或不再超出气泡，末尾的渐隐要跟着变。
            view.syncCopyOverflow();
        }
    }

    function placePreview() {
        const gap = 8;
        const ball = typeof I.getMinimizedBallAnchorRect === 'function'
            ? I.getMinimizedBallAnchorRect(handle)
            : handle.getBoundingClientRect();
        const viewport = window.visualViewport;
        const left = viewport?.offsetLeft ?? 0;
        const topEdge = viewport?.offsetTop ?? 0;
        const { width, height } = readViewportSize();
        const above = ball.top - topEdge - 2 * gap;
        const below = topEdge + height - ball.bottom - 2 * gap;
        panel.style.setProperty('--message-available-inline-size', Math.max(1, width - 2 * gap) + 'px');
        view.fitWidth();
        placedPreferredHeight = view.preferredHeight();
        const naturalHeight = Math.min(Math.max(1, height - 2 * gap), placedPreferredHeight);
        const showAbove = above >= naturalHeight || above >= below;
        panel.style.height = Math.min(naturalHeight, Math.max(72, showAbove ? above : below)) + 'px';
        const panelWidth = panel.offsetWidth;
        placedPanelWidth = panelWidth;
        const panelHeight = panel.offsetHeight;
        const ballCenter = (ball.left + ball.right) / 2;
        const x = Math.max(left + gap, Math.min(ballCenter - panelWidth / 2, left + width - panelWidth - gap));
        const top = showAbove ? ball.top - panelHeight - gap : ball.bottom + gap;
        panel.style.left = x + 'px';
        panel.style.top = Math.max(topEdge + gap, Math.min(top, topEdge + height - panelHeight - gap)) + 'px';
        view.setPlacement(showAbove ? 'above' : 'below', ballCenter - x);
        view.syncCopyOverflow();
    }

    function showPreview(gesture) {
        if (!canPreview() || !hasPreviewContent()) return false;
        if (!usesPageBall()) {
            if (!desktopRequested || gesture === 'pin') desktopPinned = gesture === 'pin';
            desktopRequested = true;
            recordPreviewShownTasks(getTasksPreview());
            sendGesture(gesture);
            return true;
        }
        if (!view) {
            view = window.createNekoMinimizedMessageView({
                onGesture: action => {
                    if (action === 'dismiss') {
                        // An explicit close (Esc / close button) holds until the pointer re-enters the ball.
                        hovering = false;
                        closePreview();
                    }
                    else if (action === 'hover') window.clearTimeout(dismissTimer);
                    else if (action === 'leave' && view.isOpen() && panel.dataset.pinned !== 'true' && !hovering) scheduleClose();
                },
                onAction: handlePreviewAction,
            });
            panel = view.frame;
            // 摆好之前先藏着：等视口期间桌面端重量视图时，不把还没摆的气泡算进去。
            panel.hidden = true;
            panel.setAttribute('data-neko-capture-mask', 'history');
            I.getOverlay().appendChild(panel);
            view.observeLayout(onPreviewContentResize);
        }
        window.clearTimeout(dismissTimer);
        if (!view.isOpen() || gesture === 'pin') {
            panel.dataset.pinned = String(gesture === 'pin');
        }
        // 同窗：已经开着就不重摆。视图已经收紧，按它重摆文字会换一种折行；内容变了走 syncMinimizedChatMessage。
        if (view.isOpen() && typeof I.getSameWindowChatApi === 'function' && I.getSameWindowChatApi()) return true;
        const webPayload = buildWebPreviewPayload();
        view.update(webPayload);
        const roomResized = !view.isOpen() && reserveSameWindowPreviewRoom();
        previewOpenGeneration += 1;
        if (roomResized || sameWindowViewportWait) {
            // 视口还是腾地方之前的大小：先不量、不打开，等视口跟上再摆、打开、收紧。
            waitSameWindowViewport('preview-open', true);
        } else {
            panel.hidden = false;
            placePreview();
            void view.setOpen(true);
            fitSameWindowView('preview-open');
            recordPreviewShownTasks(webPayload.tasks_preview);
            if (message?.key) markRead(message.key);
        }
        watchSameWindowHidden();
        return true;
    }

    function clearTouch() {
        if (touch) window.clearTimeout(touch.timer);
        touch = null;
    }

    function bindBall(nextHandle) {
        if (!nextHandle || handle === nextHandle) return;
        handle = nextHandle;
        handle.addEventListener('pointerenter', event => {
            if (event.pointerType !== 'mouse' || event.buttons) return;
            hovering = true;
            showPreview('hover');
        });
        handle.addEventListener('pointerleave', event => {
            if (event.pointerType !== 'mouse') return;
            hovering = false;
            if (!usesPageBall() || panel?.dataset.pinned !== 'true') scheduleClose();
        });
        handle.addEventListener('focus', () => {
            if (handle.matches(':focus-visible')) showPreview('pin');
        });
        handle.addEventListener('keydown', event => {
            if (!canPreview() || !['Enter', ' '].includes(event.key)) return;
            event.preventDefault();
            I.toggleMinimized();
        });
    }

    window.addEventListener('pointerdown', event => {
        if (!(event.target instanceof Node)) return;
        if (panel?.contains(event.target)) return;
        if (event.pointerType === 'mouse' && event.button === 0 && handle?.contains(event.target)) hovering = false;
        closePreview();
        clearTouch();
        suppressTouchEnd = false;
        if (event.pointerType !== 'touch' || !event.isPrimary || !handle?.contains(event.target) || !canPreview() || !hasPreviewContent()) return;
        touch = { id: event.pointerId, x: event.clientX, y: event.clientY };
        touch.timer = window.setTimeout(() => {
            clearTouch();
            if (!showPreview('pin')) return;
            suppressTouchEnd = true;
            // End the page-side drag without a click so releasing the long press does not restore the window.
            I.stopDrag?.({ suppressClick: true });
        }, LONG_PRESS_MS);
    }, true);
    window.addEventListener('pointermove', event => {
        if (touch?.id === event.pointerId && Math.hypot(event.clientX - touch.x, event.clientY - touch.y) >= MOVE_TOLERANCE) clearTouch();
    }, true);
    window.addEventListener('pointerup', clearTouch, true);
    window.addEventListener('pointercancel', () => {
        clearTouch();
        suppressTouchEnd = false;
    }, true);
    window.addEventListener('touchend', event => {
        if (!suppressTouchEnd) return;
        suppressTouchEnd = false;
        event.preventDefault();
    }, { capture: true, passive: false });
    window.addEventListener('contextmenu', event => {
        if ((touch || suppressTouchEnd) && handle?.contains(event.target)) event.preventDefault();
    }, true);
    window.addEventListener('keydown', event => {
        if (event.key !== 'Escape') return;
        if (sameWindowViewportWait?.open && !view?.isOpen()) {
            // 同窗时还在等视口跟上、没打开：Esc 直接取消这次打开。
            hovering = false;
            closePreview();
            return;
        }
        if (view?.isOpen()) view.escape();
    });
    function onViewportResize() {
        const api = typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
        if (api) {
            // 同窗：视口变化都是视图自己收放引起的。在等视口就等到它跟上；没在等时气泡在屏幕上的位置已经
            // 摆好，按收紧后的视口再摆一遍会把靠边的气泡挪开，和桌面端记着的可点范围对不上。
            if (sameWindowViewportWait) {
                if (isSameWindowViewportSettled(api)) settleSameWindowViewport();
            } else if (placedTooEarly) {
                placedTooEarly = false;
                if (view?.isOpen() && I.minimized) replaceOpenPreview('preview-layout', true);
            }
            return;
        }
        if (view?.isOpen()) placePreview();
    }
    window.addEventListener('resize', onViewportResize);
    window.visualViewport?.addEventListener('resize', onViewportResize);
    window.addEventListener('react-chat-window:closed', closePreview);
    window.addEventListener('react-chat-window:minimized-message-preview-read', event => markRead(event.detail?.key));
    window.addEventListener('react-chat-window:messages-replaced', event => {
        restoredReplyKeys = event.detail?.historyRestore === true
            ? new Set(event.detail.restoredReplyKeys)
            : null;
        if (event.detail?.conversationReset === true) readKeys.clear();
        // A snapshot can include the reply already shown as unread.
        if (message) restoredReplyKeys?.delete(message.key);
    });
    window.addEventListener('react-chat-window:messages-cleared', () => {
        restoredReplyKeys = null;
        readKeys.clear();
    });
    window.addEventListener('localechange', () => I.syncMinimizedChatMessage());
    window.addEventListener('neko-theme-changed', () => I.syncMinimizedChatMessage());

    I.reopenMinimizedMessageAfterDrag = function (clientX, clientY) {
        hovering = handle?.contains(document.elementFromPoint(clientX, clientY)) === true;
        if (hovering) showPreview('hover');
    };

    // relayout：气泡的内容可能变了，开着的要重摆。
    I.syncMinimizedChatMessage = function ({ relayout = true } = {}) {
        const shell = I.getShell();
        if (!shell) return;
        const minimized = isYarnBall();
        if (!minimized) {
            rememberRead(message?.key);
            if (desktopRequested || isPreviewShowing()) closePreview();
            hovering = false;
            clearTouch();
        } else {
            bindBall(I.getHeader());
        }
        const tasksPreview = getTasksPreview();
        const hasContent = Boolean(message) || tasksPreview.length > 0;
        const unread = minimized && !!message && !readKeys.has(message.key);
        shell.toggleAttribute('data-minimized-message-unread', unread);
        shell.toggleAttribute('data-minimized-message-available', minimized && hasContent);
        if (handle) {
            if (minimized) {
                handle.removeAttribute('aria-hidden');
                handle.tabIndex = 0;
                handle.setAttribute('role', 'button');
                const restore = I.getI18nText('chat.reactWindowRestore', 'Restore chat window');
                const newMessage = I.getI18nText('chat.minimizedNewMessage', 'New message');
                handle.setAttribute('aria-label', unread ? newMessage + '. ' + restore : restore);
            } else {
                handle.setAttribute('aria-hidden', 'true');
                ['role', 'tabindex', 'aria-label'].forEach(attribute => handle.removeAttribute(attribute));
            }
        }
        if (usesPageBall()) {
            if (relayout && isPreviewShowing()) {
                if (hasContent) {
                    const updatedPayload = buildWebPreviewPayload();
                    view.update(updatedPayload);
                    // 还在等着打开（没显示过）时不记，打开时按当时的内容记。
                    if (view.isOpen()) recordPreviewShownTasks(updatedPayload.tasks_preview);
                    replaceOpenPreview('preview-update');
                } else {
                    closePreview();
                }
            }
            return;
        }
        if (desktopRequested && minimized && hasContent) {
            recordPreviewShownTasks(tasksPreview);
        }
        const next = minimized && hasContent ? {
            ...(message || { key: '', text: '' }),
            ...getPreviewLabels(),
            tasks_preview: tasksPreview,
            unread,
            newMessageLabel: I.getI18nText('chat.minimizedNewMessage', 'New message'),
            dark: document.documentElement.dataset.theme === 'dark',
        } : null;
        if (!next && !published) return;
        if (next && published && JSON.stringify(next) === JSON.stringify(published)) return;
        published = next;
        I.dispatchHostEvent('minimized-message-preview-change', { message: next });
    };

    I.handleMinimizedChatMessageChange = function (next) {
        message = next;
        if (message && restoredReplyKeys?.has(message.key)) {
            rememberRead(message.key);
            // Keep the other restored keys: a withdrawn reply can bring an older restored one back.
            restoredReplyKeys.delete(message.key);
        }
        I.syncMinimizedChatMessage();
        if (!hasPreviewContent()) {
            if (desktopRequested || isPreviewShowing()) closePreview();
        } else if (isPreviewShowing()) {
            // 上面已经按新内容重摆过。还在等着打开（没显示过）时不算读过，打开时再标。
            if (message?.key && view?.isOpen()) markRead(message.key);
        } else if (hovering && !desktopRequested) {
            showPreview('hover');
        }
    };
})();
