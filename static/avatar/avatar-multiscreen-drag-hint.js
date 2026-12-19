(function () {
    'use strict';

    const STORAGE_KEY = 'neko:avatar-multiscreen-drag-hint:v1';
    const SNOOZE_MS = 3 * 24 * 60 * 60 * 1000;
    const MISS_WINDOW_MS = 30 * 1000;
    const REQUIRED_MISSES = 2;
    const EDGE_RELEASE_THRESHOLD_PX = 180;
    const MIN_EDGE_DRAG_DISTANCE_PX = 48;

    const FALLBACK_TEXT = {
        title: 'Move YUI to another screen',
        body: 'Keep dragging toward the screen edge and release. If she is too close to the edge, she will bounce back first.',
        ack: 'Got it',
        never: 'Do not remind me'
    };

    let isPromptVisible = false;
    let activeToastRequest = null;
    let toastRequestId = 0;
    let missRecordQueue = Promise.resolve();
    let approachRecordQueue = Promise.resolve();
    let approachRecordPending = false;
    let latestApproachRecord = null;
    let lastDisplaySwitchMissCall = null;
    let displaySwitchRevision = 0;
    let lastDisplaySwitchAt = -Infinity;

    function now() {
        return Date.now();
    }

    function normalizeSource(source) {
        return source || 'avatar';
    }

    function translate(key, fallback) {
        try {
            if (typeof window.t !== 'function') return fallback;
            const value = window.t(key);
            return value && value !== key ? value : fallback;
        } catch (_) {
            return fallback;
        }
    }

    function readState() {
        try {
            const raw = window.localStorage && window.localStorage.getItem(STORAGE_KEY);
            if (!raw) return {};
            const parsed = JSON.parse(raw);
            return parsed && typeof parsed === 'object' ? parsed : {};
        } catch (_) {
            return {};
        }
    }

    function writeState(state) {
        try {
            if (!window.localStorage) return;
            window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state || {}));
        } catch (_) {}
    }

    function isSuppressed(state) {
        if (!state || typeof state !== 'object') return false;
        if (state.never === true) return true;
        return Number(state.snoozeUntil) > now();
    }

    function hasDisplaySwitchBridge() {
        return Boolean(
            window.electronScreen &&
            typeof window.electronScreen.getAllDisplays === 'function' &&
            typeof window.electronScreen.getCurrentDisplay === 'function' &&
            typeof window.electronScreen.moveWindowToDisplay === 'function'
        );
    }

    async function hasMultipleDisplays() {
        try {
            if (!hasDisplaySwitchBridge()) return false;
            const displays = await window.electronScreen.getAllDisplays();
            return Array.isArray(displays) && displays.length > 1;
        } catch (_) {
            return false;
        }
    }

    function removePrompt() {
        const prompt = document.getElementById('avatar-multiscreen-drag-hint');
        if (prompt) prompt.remove();
        if (activeToastRequest) {
            const { bridge, requestId } = activeToastRequest;
            activeToastRequest = null;
            try { bridge.closeAvatarDragHint(requestId); } catch (_) {}
        }
        isPromptVisible = false;
    }

    function finishPrompt(state, { snooze = false } = {}) {
        if (snooze) state.snoozeUntil = now() + SNOOZE_MS;
        state.recentMissCount = 0;
        state.lastMissAt = 0;
        writeState(state);
        removePrompt();
    }

    function ackPrompt() {
        finishPrompt(readState(), { snooze: true });
    }

    function dismissForever() {
        const state = readState();
        state.never = true;
        finishPrompt(state);
    }

    function mountPrompt(text, onAck, onNever) {
        // 样子和位置在 static/css/home-notices.css（首页页内、桌面端独立小窗共用）
        const prompt = document.createElement('div');
        prompt.id = 'avatar-multiscreen-drag-hint';
        prompt.className = 'nk-popup nk-popup--sm nk-glass--sky nk-surface-enter';
        prompt.setAttribute('role', 'status');
        prompt.setAttribute('aria-live', 'polite');

        const head = document.createElement('div');
        head.className = 'nk-popup__head';
        const star = document.createElement('i');
        star.className = 'nk-star nk-star--mark';
        star.setAttribute('aria-hidden', 'true');
        const title = document.createElement('p');
        title.className = 'nk-popup__title avatar-multiscreen-drag-hint-title';
        title.textContent = text.title;

        const body = document.createElement('p');
        body.className = 'nk-card nk-popup__body avatar-multiscreen-drag-hint-body';
        body.textContent = text.body;

        const actions = document.createElement('div');
        actions.className = 'nk-popup__foot avatar-multiscreen-drag-hint-actions';

        const neverButton = document.createElement('button');
        neverButton.type = 'button';
        neverButton.className = 'nk-btn nk-btn--ghost nk-btn--sm avatar-multiscreen-drag-hint-never';
        neverButton.setAttribute('data-nk-ghost-exit', 'true');
        neverButton.textContent = text.never;
        neverButton.addEventListener('click', onNever);

        const ackButton = document.createElement('button');
        ackButton.type = 'button';
        ackButton.className = 'nk-btn nk-btn--primary nk-btn--sm avatar-multiscreen-drag-hint-ack';
        ackButton.textContent = text.ack;
        ackButton.addEventListener('click', onAck);

        actions.appendChild(neverButton);
        actions.appendChild(ackButton);
        head.appendChild(star);
        head.appendChild(title);
        prompt.appendChild(head);
        prompt.appendChild(body);
        prompt.appendChild(actions);
        document.body.appendChild(prompt);
        return prompt;
    }

    async function showHostedPrompt(request, text) {
        let action;
        try {
            action = await request.bridge.openAvatarDragHint(request.requestId, text);
        } catch (_) {
            action = 'fallback';
        }
        if (activeToastRequest !== request) return;
        activeToastRequest = null;
        if (action === 'ack') ackPrompt();
        else if (action === 'never') dismissForever();
        else if (action === 'closed') removePrompt();
        else mountPrompt(text, ackPrompt, dismissForever);
    }

    function showPrompt() {
        if (isPromptVisible || !document.body) return;
        isPromptVisible = true;
        const text = Object.fromEntries(Object.entries(FALLBACK_TEXT).map(([key, fallback]) => [
            key, translate(`app.multiScreenDragHint.${key}`, fallback)
        ]));
        const bridge = window.electronScreen;
        if (bridge && typeof bridge.openAvatarDragHint === 'function' && typeof bridge.closeAvatarDragHint === 'function') {
            activeToastRequest = { bridge, requestId: ++toastRequestId };
            void showHostedPrompt(activeToastRequest, text);
            return;
        }
        mountPrompt(text, ackPrompt, dismissForever);
    }

    function installToastPrompt(api) {
        api.onShow(({ text, maxHeight }) => {
            document.documentElement.classList.add('neko-avatar-drag-hint-toast');
            const prompt = mountPrompt(text, () => api.choose('ack'), () => api.choose('never'));
            prompt.style.setProperty('--avatar-drag-hint-max-height', `${maxHeight}px`);
            const observer = new ResizeObserver(() => api.setHeight(prompt.getBoundingClientRect().height));
            observer.observe(prompt, { box: 'border-box' });
        });
    }

    function recordDisplaySwitchMiss(source) {
        const normalizedSource = normalizeSource(source);
        const revision = displaySwitchRevision;
        lastDisplaySwitchMissCall = {
            source: normalizedSource,
            at: now()
        };
        const nextRecord = missRecordQueue.then(function () {
            return recordDisplaySwitchMissNow(normalizedSource, revision);
        });
        missRecordQueue = nextRecord.catch(function () {});
        return nextRecord;
    }

    function normalizeDisplay(display) {
        if (!display || typeof display !== 'object') return null;
        const x = Number.isFinite(display.screenX) ? display.screenX : (display.bounds && display.bounds.x);
        const y = Number.isFinite(display.screenY) ? display.screenY : (display.bounds && display.bounds.y);
        const width = Number.isFinite(display.width) ? display.width : (display.bounds && display.bounds.width);
        const height = Number.isFinite(display.height) ? display.height : (display.bounds && display.bounds.height);
        if (!Number.isFinite(x) || !Number.isFinite(y) || !(width > 0) || !(height > 0)) return null;
        return {
            id: display.id,
            x,
            y,
            width,
            height,
            right: x + width,
            bottom: y + height
        };
    }

    function isSameDisplay(displayA, displayB) {
        if (!displayA || !displayB) return false;
        if (displayA.id !== undefined && displayB.id !== undefined) return displayA.id === displayB.id;
        return displayA.x === displayB.x && displayA.y === displayB.y &&
            displayA.width === displayB.width && displayA.height === displayB.height;
    }

    function getPointerEdgeIntents(pointer, currentDisplay) {
        if (!pointer || !currentDisplay) return [];
        const startX = Number(pointer.startScreenX);
        const startY = Number(pointer.startScreenY);
        const releaseX = Number(pointer.screenX);
        const releaseY = Number(pointer.screenY);
        if (!Number.isFinite(startX) || !Number.isFinite(startY) ||
            !Number.isFinite(releaseX) || !Number.isFinite(releaseY)) {
            return [];
        }

        const deltaX = releaseX - startX;
        const deltaY = releaseY - startY;
        const candidates = [
            {
                edge: 'right',
                distance: deltaX,
                near: releaseX >= currentDisplay.right - EDGE_RELEASE_THRESHOLD_PX
            },
            {
                edge: 'left',
                distance: -deltaX,
                near: releaseX <= currentDisplay.x + EDGE_RELEASE_THRESHOLD_PX
            },
            {
                edge: 'bottom',
                distance: deltaY,
                near: releaseY >= currentDisplay.bottom - EDGE_RELEASE_THRESHOLD_PX
            },
            {
                edge: 'top',
                distance: -deltaY,
                near: releaseY <= currentDisplay.y + EDGE_RELEASE_THRESHOLD_PX
            }
        ].filter(candidate => candidate.near && candidate.distance >= MIN_EDGE_DRAG_DISTANCE_PX);

        if (candidates.length === 0) return [];
        candidates.sort((left, right) => right.distance - left.distance);
        return candidates.map(candidate => candidate.edge);
    }

    function touchesDisplayEdge(display, currentDisplay, edge) {
        if (edge === 'right') return Math.abs(display.x - currentDisplay.right) <= 1;
        if (edge === 'left') return Math.abs(display.right - currentDisplay.x) <= 1;
        if (edge === 'bottom') return Math.abs(display.y - currentDisplay.bottom) <= 1;
        if (edge === 'top') return Math.abs(display.bottom - currentDisplay.y) <= 1;
        return false;
    }

    function releasePointMatchesDisplayEdge(display, edge, releaseX, releaseY) {
        if (!Number.isFinite(releaseX) || !Number.isFinite(releaseY)) return false;
        if (edge === 'right' || edge === 'left') {
            return releaseY >= display.y && releaseY < display.bottom;
        }
        if (edge === 'bottom' || edge === 'top') {
            return releaseX >= display.x && releaseX < display.right;
        }
        return false;
    }

    function hasAdjacentDisplayForEdge(displays, currentDisplay, edge, pointer) {
        if (!Array.isArray(displays) || !currentDisplay || !edge) return false;
        const releaseX = Number(pointer && pointer.screenX);
        const releaseY = Number(pointer && pointer.screenY);
        for (const rawDisplay of displays) {
            const display = normalizeDisplay(rawDisplay);
            if (!display || isSameDisplay(display, currentDisplay)) continue;
            if (touchesDisplayEdge(display, currentDisplay, edge) &&
                releasePointMatchesDisplayEdge(display, edge, releaseX, releaseY)) {
                return true;
            }
        }
        return false;
    }

    async function hasPointerAdjacentEdgeIntent(pointer) {
        if (!hasDisplaySwitchBridge()) return false;
        const startedAt = Number(pointer?.startedAt);
        if (startedAt > 0 && startedAt <= lastDisplaySwitchAt) return false;
        const displays = await window.electronScreen.getAllDisplays();
        if (!Array.isArray(displays) || displays.length <= 1) return false;
        const currentDisplay = normalizeDisplay(await window.electronScreen.getCurrentDisplay());
        if (!currentDisplay) return false;
        const edges = getPointerEdgeIntents(pointer, currentDisplay);
        return edges.length > 0 &&
            edges.some(edge => hasAdjacentDisplayForEdge(displays, currentDisplay, edge, pointer));
    }

    function wasDisplaySwitchMissRecordedSince(source, startedAt) {
        const since = Number(startedAt);
        if (!Number.isFinite(since)) return false;
        const normalizedSource = normalizeSource(source);
        if (lastDisplaySwitchMissCall &&
            lastDisplaySwitchMissCall.source === normalizedSource &&
            Number(lastDisplaySwitchMissCall.at) >= since) {
            return true;
        }
        const state = readState();
        return state.lastSource === normalizedSource && Number(state.lastMissAt) >= since;
    }

    async function recordPointerEdgeRelease(source, pointer) {
        const revision = displaySwitchRevision;
        try {
            if (!(await hasPointerAdjacentEdgeIntent(pointer))) return false;
            if (revision !== displaySwitchRevision) return false;
            const startedAt = Number(pointer && pointer.startedAt);
            if (wasDisplaySwitchMissRecordedSince(source, startedAt)) return false;
            return recordDisplaySwitchMiss(source);
        } catch (_) {
            return false;
        }
    }

    async function recordPointerEdgeApproachNow({ source, pointer, revision }) {
        try {
            if (revision !== displaySwitchRevision || isSuppressed(readState()) || isPromptVisible) return false;
            if (!(await hasPointerAdjacentEdgeIntent(pointer))) return false;
            const state = readState();
            if (revision !== displaySwitchRevision || isSuppressed(state) || isPromptVisible) return false;
            state.lastSource = normalizeSource(source);
            state.lastMissAt = now();
            writeState(state);
            showPrompt();
            return true;
        } catch (_) {
            return false;
        }
    }

    async function drainPointerEdgeApproaches(initialRecord) {
        let currentRecord = initialRecord;
        try {
            while (currentRecord) {
                const shown = await recordPointerEdgeApproachNow(currentRecord);
                if (shown) {
                    latestApproachRecord = null;
                    return true;
                }
                currentRecord = latestApproachRecord;
                latestApproachRecord = null;
            }
            return false;
        } finally {
            approachRecordPending = false;
        }
    }

    async function recordPointerEdgeApproach(source, pointer) {
        const record = { source, pointer, revision: displaySwitchRevision };
        if (approachRecordPending) {
            latestApproachRecord = record;
            return false;
        }
        approachRecordPending = true;
        const nextRecord = approachRecordQueue.then(function () {
            return drainPointerEdgeApproaches(record);
        });
        approachRecordQueue = nextRecord.catch(function () {});
        return nextRecord;
    }

    async function recordDisplaySwitchMissNow(source, revision) {
        if (revision !== displaySwitchRevision || isSuppressed(readState()) || isPromptVisible) return false;
        if (!(await hasMultipleDisplays())) return false;
        const state = readState();
        if (revision !== displaySwitchRevision || isSuppressed(state) || isPromptVisible) return false;

        const currentTime = now();
        const lastMissAt = Number(state.lastMissAt) || 0;
        const recentCount = currentTime - lastMissAt <= MISS_WINDOW_MS
            ? (Number(state.recentMissCount) || 0) + 1
            : 1;

        state.lastMissAt = currentTime;
        state.recentMissCount = recentCount;
        state.lastSource = source || 'avatar';
        writeState(state);

        if (state.recentMissCount >= REQUIRED_MISSES) {
            showPrompt();
            return true;
        }
        return false;
    }

    function isModelCenterOutsideCurrentWindow(model) {
        try {
            if (!model || typeof model.getBounds !== 'function') return false;
            const bounds = model.getBounds();
            if (!bounds) return false;
            const centerX = (Number(bounds.left) + Number(bounds.right)) / 2;
            const centerY = (Number(bounds.top) + Number(bounds.bottom)) / 2;
            if (!Number.isFinite(centerX) || !Number.isFinite(centerY)) return false;
            return centerX < 0 || centerX >= window.innerWidth || centerY < 0 || centerY >= window.innerHeight;
        } catch (_) {
            return false;
        }
    }

    async function isModelCenterOnAnotherDisplay(model) {
        try {
            if (!hasDisplaySwitchBridge() || !isModelCenterOutsideCurrentWindow(model)) return false;
            if (!model || typeof model.getBounds !== 'function') return false;
            const bounds = model.getBounds();
            if (!bounds) return false;
            const centerX = (Number(bounds.left) + Number(bounds.right)) / 2;
            const centerY = (Number(bounds.top) + Number(bounds.bottom)) / 2;
            if (!Number.isFinite(centerX) || !Number.isFinite(centerY)) return false;

            const currentDisplay = normalizeDisplay(await window.electronScreen.getCurrentDisplay());
            if (!currentDisplay) return false;
            const screenX = currentDisplay.x + centerX;
            const screenY = currentDisplay.y + centerY;
            const displays = await window.electronScreen.getAllDisplays();
            if (!Array.isArray(displays) || displays.length <= 1) return false;

            return displays.some(function (rawDisplay) {
                const display = normalizeDisplay(rawDisplay);
                return display && !isSameDisplay(display, currentDisplay) &&
                    screenX >= display.x && screenX < display.right &&
                    screenY >= display.y && screenY < display.bottom;
            });
        } catch (_) {
            return false;
        }
    }

    function installLive2DDisplaySwitchMissHook() {
        const Manager = window.Live2DManager;
        const proto = Manager && Manager.prototype;
        if (!proto || typeof proto._checkAndSwitchDisplay !== 'function') return false;
        if (proto._checkAndSwitchDisplay.__nekoDisplaySwitchMissHooked) return true;

        const originalCheckAndSwitchDisplay = proto._checkAndSwitchDisplay;
        const wrappedCheckAndSwitchDisplay = async function (model) {
            const displaySwitched = await originalCheckAndSwitchDisplay.apply(this, arguments);
            if (!displaySwitched && await isModelCenterOnAnotherDisplay(model)) {
                recordDisplaySwitchMiss('live2d');
            }
            return displaySwitched;
        };
        wrappedCheckAndSwitchDisplay.__nekoDisplaySwitchMissHooked = true;
        wrappedCheckAndSwitchDisplay.__nekoOriginalCheckAndSwitchDisplay = originalCheckAndSwitchDisplay;
        proto._checkAndSwitchDisplay = wrappedCheckAndSwitchDisplay;
        return true;
    }

    function scheduleLive2DDisplaySwitchMissHook() {
        [0, 50, 250, 1000, 3000, 6000].forEach(function (delay) {
            setTimeout(installLive2DDisplaySwitchMissHook, delay);
        });
    }

    function markDisplaySwitchSuccess(source) {
        displaySwitchRevision += 1;
        latestApproachRecord = null;
        const state = readState();
        state.successAt = now();
        lastDisplaySwitchAt = state.successAt;
        state.successSource = source || 'avatar';
        finishPrompt(state, { snooze: isPromptVisible });
        return true;
    }

    if (window.nekoAvatarDragHintToast) {
        installToastPrompt(window.nekoAvatarDragHintToast);
        return;
    }

    window.NekoAvatarMultiScreenDragHint = {
        recordDisplaySwitchMiss,
        recordPointerEdgeApproach,
        recordPointerEdgeRelease,
        markDisplaySwitchSuccess,
        ackPrompt,
        dismissForever,
        _readState: readState
    };

    window.addEventListener('neko:pet-display-switched', () => markDisplaySwitchSuccess('desktop-drag'));
    scheduleLive2DDisplaySwitchMissHook();
})();
