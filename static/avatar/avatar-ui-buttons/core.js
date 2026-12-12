/**
 * Avatar UI Buttons Mixin - 统一的浮动按钮系统
 * 为 Live2D/VRM/MMD 提供通用的按钮逻辑
 *
 * 使用方式：
 *   AvatarButtonMixin.apply(XXXManager.prototype, 'xxx', { options });
 */

// 浮动按钮入场动画（错位级联滑入 + 淡入；从上往下）。
// 退场不做动画 —— 直接 display:none，因为浏览器在 microtask 拦截前已 commit
// display:none 到下一帧渲染流程，可靠的退场需要改大量调用点，权衡之下放弃。
function isNekoYuiGuideFloatingToolbarSuppressed() {
    return !!(
        typeof window !== 'undefined'
        && window.nekoYuiGuideFloatingToolbarSuppressed === true
    );
}

const NEKO_YUI_GUIDE_LOCK_SPOTLIGHT_DEFAULT_BOTTOM_PX = 112;

function isNekoYuiGuideLockSpotlightSafeAreaActive() {
    return !!(
        typeof window !== 'undefined'
        && window.nekoYuiGuideLockSpotlightSafeAreaActive === true
    );
}

function getNekoYuiGuideLockSpotlightBottomPx() {
    if (typeof window === 'undefined') {
        return NEKO_YUI_GUIDE_LOCK_SPOTLIGHT_DEFAULT_BOTTOM_PX;
    }
    const configured = Number(window.nekoYuiGuideLockSpotlightSafeAreaBottomPx);
    return Number.isFinite(configured) && configured >= 0
        ? configured
        : NEKO_YUI_GUIDE_LOCK_SPOTLIGHT_DEFAULT_BOTTOM_PX;
}

function getNekoYuiGuideLockIconMaxTop(defaultMaxTop, iconSize) {
    const fallbackMaxTop = Number(defaultMaxTop);
    const normalizedDefault = Number.isFinite(fallbackMaxTop) ? fallbackMaxTop : 0;
    if (!isNekoYuiGuideLockSpotlightSafeAreaActive() || typeof window === 'undefined') {
        return normalizedDefault;
    }
    const viewportHeight = Number(window.innerHeight);
    if (!Number.isFinite(viewportHeight) || viewportHeight <= 0) {
        return normalizedDefault;
    }
    const normalizedIconSize = Number.isFinite(Number(iconSize)) && Number(iconSize) > 0
        ? Number(iconSize)
        : 40;
    const safeMaxTop = Math.max(
        0,
        viewportHeight - normalizedIconSize - getNekoYuiGuideLockSpotlightBottomPx()
    );
    return Math.min(normalizedDefault, safeMaxTop);
}

if (typeof window !== 'undefined') {
    window.isNekoYuiGuideFloatingToolbarSuppressed = isNekoYuiGuideFloatingToolbarSuppressed;
    window.isNekoYuiGuideLockSpotlightSafeAreaActive = isNekoYuiGuideLockSpotlightSafeAreaActive;
    window.getNekoYuiGuideLockIconMaxTop = getNekoYuiGuideLockIconMaxTop;
}

function _getNekoDesktopVirtualViewportOrigin() {
    const fallbackX = Number.isFinite(Number(window.screenX)) ? Number(window.screenX) : 0;
    const fallbackY = Number.isFinite(Number(window.screenY)) ? Number(window.screenY) : 0;
    try {
        const cropApi = window.__nekoNiriPetPhysicalCrop;
        const cropState = cropApi && typeof cropApi.getState === 'function'
            ? cropApi.getState()
            : null;
        const virtualBounds = cropState && cropState.enabled === true
            ? cropState.virtualBounds
            : null;
        const virtualX = virtualBounds && virtualBounds.x != null
            ? Number(virtualBounds.x)
            : NaN;
        const virtualY = virtualBounds && virtualBounds.y != null
            ? Number(virtualBounds.y)
            : NaN;
        if (virtualBounds && Number.isFinite(virtualX) && Number.isFinite(virtualY)) {
            return { x: virtualX, y: virtualY };
        }
        const offsetX = cropState && cropState.offsetX != null
            ? Number(cropState.offsetX)
            : NaN;
        const offsetY = cropState && cropState.offsetY != null
            ? Number(cropState.offsetY)
            : NaN;
        if (
            cropState
            && (cropState.active === true || cropState.enabled === true)
            && Number.isFinite(offsetX)
            && Number.isFinite(offsetY)
        ) {
            return { x: fallbackX - offsetX, y: fallbackY - offsetY };
        }
    } catch (_) {}
    return { x: fallbackX, y: fallbackY };
}

function _getNekoDesktopVirtualViewportSize() {
    const fallbackWidth = Math.max(1, Number(window.innerWidth) || 1);
    const fallbackHeight = Math.max(1, Number(window.innerHeight) || 1);
    try {
        const cropApi = window.__nekoNiriPetPhysicalCrop;
        const cropState = cropApi && typeof cropApi.getState === 'function'
            ? cropApi.getState()
            : null;
        const virtualBounds = cropState && cropState.enabled === true
            ? cropState.virtualBounds
            : null;
        const width = Number(virtualBounds && virtualBounds.width);
        const height = Number(virtualBounds && virtualBounds.height);
        if (Number.isFinite(width) && width > 0 &&
            Number.isFinite(height) && height > 0) {
            return { width, height };
        }
    } catch (_) {}
    return { width: fallbackWidth, height: fallbackHeight };
}

function _getNekoDesktopVirtualRect(rect) {
    if (!rect || typeof rect !== 'object') return null;
    const left = Number.isFinite(Number(rect.left)) ? Number(rect.left) : Number(rect.x);
    const top = Number.isFinite(Number(rect.top)) ? Number(rect.top) : Number(rect.y);
    const width = Number(rect.width);
    const height = Number(rect.height);
    if (!Number.isFinite(left) || !Number.isFinite(top) ||
        !Number.isFinite(width) || !Number.isFinite(height) ||
        width <= 0 || height <= 0) {
        return null;
    }

    let virtualRect = null;
    let fallbackOffsetX = 0;
    let fallbackOffsetY = 0;
    try {
        const cropApi = window.__nekoNiriPetPhysicalCrop;
        const cropState = cropApi && typeof cropApi.getState === 'function'
            ? cropApi.getState()
            : null;
        const offsetX = cropState && cropState.offsetX != null
            ? Number(cropState.offsetX)
            : NaN;
        const offsetY = cropState && cropState.offsetY != null
            ? Number(cropState.offsetY)
            : NaN;
        if (
            cropState
            && (cropState.active === true || cropState.enabled === true)
            && Number.isFinite(offsetX)
            && Number.isFinite(offsetY)
        ) {
            fallbackOffsetX = offsetX;
            fallbackOffsetY = offsetY;
        }
        virtualRect = cropApi && typeof cropApi.toVirtualRect === 'function'
            ? cropApi.toVirtualRect({ x: left, y: top, width, height })
            : null;
    } catch (_) {
        virtualRect = null;
    }

    const virtualLeft = virtualRect && virtualRect.x != null
        ? Number(virtualRect.x)
        : NaN;
    const virtualTop = virtualRect && virtualRect.y != null
        ? Number(virtualRect.y)
        : NaN;
    const normalizedLeft = Number.isFinite(virtualLeft) ? virtualLeft : left + fallbackOffsetX;
    const normalizedTop = Number.isFinite(virtualTop) ? virtualTop : top + fallbackOffsetY;
    return {
        x: normalizedLeft,
        y: normalizedTop,
        left: normalizedLeft,
        top: normalizedTop,
        width,
        height,
        right: normalizedLeft + width,
        bottom: normalizedTop + height
    };
}

function _getNekoDesktopVirtualElementRect(element) {
    if (!element || typeof element.getBoundingClientRect !== 'function') return null;
    try {
        return _getNekoDesktopVirtualRect(element.getBoundingClientRect());
    } catch (_) {
        return null;
    }
}

function _ensureFloatingButtonsAnimationStyles() {
    if (document.getElementById('neko-floating-buttons-animation-styles')) return;
    const style = document.createElement('style');
    style.id = 'neko-floating-buttons-animation-styles';
    // 入场延迟梯度：第一个子元素 0ms（顶部最先到达，往下级联）
    let staggerCss = '';
    for (let i = 1; i <= 8; i++) {
        const enterDelay = (i - 1) * 70;
        staggerCss += `.neko-floating-buttons-animating[data-anim-state="entering"] > *:nth-child(${i}) { animation-delay: ${enterDelay}ms; }\n`;
    }
    staggerCss += `.neko-floating-buttons-animating[data-anim-state="entering"] > *:nth-child(n+9) { animation-delay: 560ms; }\n`;

    style.textContent = `
        @keyframes nekoFloatingBtnIn {
            0%   { opacity: 0; transform: translate3d(0, -16px, 0) scale(0.82); }
            60%  { opacity: 1; transform: translate3d(0, 2px, 0)  scale(1.04); }
            100% { opacity: 1; transform: translate3d(0, 0, 0)    scale(1);    }
        }
        /* 从锁那里往上长出来：和上面那段方向相反（解锁时用，见 playEntrance） */
        @keyframes nekoFloatingBtnInUp {
            0%   { opacity: 0; transform: translate3d(0, 16px, 0) scale(0.82); }
            60%  { opacity: 1; transform: translate3d(0, -2px, 0) scale(1.04); }
            100% { opacity: 1; transform: translate3d(0, 0, 0)    scale(1);    }
        }
        .neko-floating-buttons-animating > * {
            will-change: opacity, transform;
        }
        .neko-floating-buttons-animating[data-anim-state="entering"] > * {
            animation: nekoFloatingBtnIn 0.42s cubic-bezier(0.22, 1.0, 0.36, 1) both;
        }
        .neko-floating-buttons-animating[data-anim-state="entering-up"] > * {
            animation: nekoFloatingBtnInUp 0.42s cubic-bezier(0.22, 1.0, 0.36, 1) both;
        }
        @media (prefers-reduced-motion: reduce) {
            .neko-floating-buttons-animating[data-anim-state="entering"] > *,
            .neko-floating-buttons-animating[data-anim-state="entering-up"] > * {
                animation-duration: 0.01ms;
            }
        }
        ${staggerCss}
    `;
    document.head.appendChild(style);
}

function _cleanupFloatingButtonsEntrance(container) {
    if (!container) return;
    if (container._nekoEntranceTimer) {
        clearTimeout(container._nekoEntranceTimer);
        container._nekoEntranceTimer = null;
    }
    if (typeof container._nekoRestoreDisplayHooks === 'function') {
        try { container._nekoRestoreDisplayHooks(); } catch (_) {}
        container._nekoRestoreDisplayHooks = null;
    }
    container.classList.remove('neko-floating-buttons-animating');
    container.removeAttribute('data-anim-state');
    container._nekoPlayEntrance = null;
}

function _removeFloatingButtonsElement(el) {
    if (!el) return;
    if (el.matches && el.matches('[id$="-return-button-container"]')) {
        _stopNekoIdleSleepSound({ reason: 'container-removed' });
        _stopNekoIdleCat1AmbientSound({ reason: 'container-removed' });
        const returnButton = el.querySelector('.neko-idle-return-btn');
        if (returnButton) {
            _cancelNekoIdleCat1PlaygroundPendingEntry(returnButton);
            _clearNekoIdleCat1PlaygroundQuestionBlockClone(returnButton);
            _releaseNekoIdleCat1PlaygroundDropLifecycle(returnButton, 'container-removed');
            _cancelNekoIdleCat1EatAction(returnButton, { restoreArt: false });
            _cancelNekoIdleCat1VisualAction(returnButton, { restoreArt: false, reason: 'container-removed' });
            _clearNekoIdleCatAppearanceStateUnlessTier(_NEKO_IDLE_TIER_NONE);
            _cancelNekoIdleCat1StretchAction(returnButton, { restoreArt: false });
            _cancelNekoIdleCat1PlayAction(returnButton, { restoreArt: false });
            _finishNekoIdleReturnDragAction(returnButton, { restoreArt: false });
            _cancelNekoIdleCat1Journey(returnButton);
        }
    }
    _cleanupFloatingButtonsEntrance(el);
    if (el._nekoVisibilityObserver) {
        try { el._nekoVisibilityObserver.disconnect(); } catch (_) {}
        el._nekoVisibilityObserver = null;
    }
    el.remove();
}

function _setupFloatingButtonsEntranceHooks(container) {
    _ensureFloatingButtonsAnimationStyles();

    const styleDecl = container.style;

    const findDisplayDescriptor = () => {
        let proto = styleDecl;
        while (proto) {
            const descriptor = Object.getOwnPropertyDescriptor(proto, 'display');
            if (descriptor) return descriptor;
            proto = Object.getPrototypeOf(proto);
        }
        return null;
    };

    const displayDescriptor = findDisplayDescriptor();
    const originalSetProperty = styleDecl.setProperty;
    const originalRemoveProperty = styleDecl.removeProperty;
    const readDisplay = () => {
        if (displayDescriptor && displayDescriptor.get) {
            return displayDescriptor.get.call(styleDecl);
        }
        return styleDecl.getPropertyValue('display');
    };
    const writeDisplay = (value) => {
        if (displayDescriptor && displayDescriptor.set) {
            displayDescriptor.set.call(styleDecl, value);
        } else {
            originalSetProperty.call(styleDecl, 'display', value);
        }
    };

    // 锁是栏外面的一个独立元素（id 和栏只差后缀），但看上去是栏的最后一颗，入场时跟在圆钮后面
    const findLockIcon = () => (container.id
        ? document.getElementById(container.id.replace(/-floating-buttons$/, '-lock-icon'))
        : null);
    const clearLockEntrance = () => {
        const lock = findLockIcon();
        if (lock && lock.dataset.nekoEntrance === 'true') {
            lock.style.animation = '';
            delete lock.dataset.nekoEntrance;
        }
    };

    // 圆钮是从哪里出来的，动效就从哪里开始。
    // 平时鼠标移到她身上，整栏一起出现：从上往下依次落下，锁排在最后。
    // 解锁不一样：锁本来就在那里，用户的手也正按在锁上。这时圆钮要从锁那里往上长出来（离锁最近的先出），
    // 锁自己原地不动；要是照旧从上往下重播，就成了「刚点的锁先消失，最后才回来」。
    // 四种形象的锁各有各的点击代码（click、mousedown、touchstart 都有），这里统一认「刚在锁上按下过」。
    const LOCK_ORIGIN_WINDOW_MS = 1500;
    const onLockPointerDown = (event) => {
        const lock = findLockIcon();
        if (!lock || !(event.target instanceof Node) || !lock.contains(event.target)) return;
        container._nekoLockPressedAt = performance.now();
        // 这一下如果是上锁，整栏会被收起：让它朝锁的方向收（样式在 neko-avatar-menu.css）
        container.dataset.nkLeave = 'to-lock';
        if (container._nekoLeaveHintTimer) clearTimeout(container._nekoLeaveHintTimer);
        container._nekoLeaveHintTimer = setTimeout(() => {
            container._nekoLeaveHintTimer = null;
            delete container.dataset.nkLeave;
        }, 700);
    };
    document.addEventListener('pointerdown', onLockPointerDown, true);
    const removeLockListener = () => {
        document.removeEventListener('pointerdown', onLockPointerDown, true);
        if (container._nekoLeaveHintTimer) {
            clearTimeout(container._nekoLeaveHintTimer);
            container._nekoLeaveHintTimer = null;
        }
    };

    const clearAnim = () => {
        if (container._nekoEntranceTimer) {
            clearTimeout(container._nekoEntranceTimer);
            container._nekoEntranceTimer = null;
        }
        container.classList.remove('neko-floating-buttons-animating');
        container.removeAttribute('data-anim-state');
        Array.prototype.forEach.call(container.children, (child) => {
            child.style.animationDelay = '';
        });
        clearLockEntrance();
    };

    const playEntrance = () => {
        if (!container.children.length) return;
        clearAnim();
        const lock = findLockIcon();
        // 刚在锁上按下过、锁也还在：这次是解锁，从锁那里往上展开
        const pressedAt = container._nekoLockPressedAt || 0;
        container._nekoLockPressedAt = 0;
        delete container.dataset.nkLeave;
        // pressedAt 为 0 表示没按过（不能只比时间差：页面刚打开时「现在」本身就小于时间窗）
        const fromLock = !!lock
            && pressedAt > 0
            && window.getComputedStyle(lock).display !== 'none'
            && (performance.now() - pressedAt) < LOCK_ORIGIN_WINDOW_MS;
        container.classList.add('neko-floating-buttons-animating');
        container.setAttribute('data-anim-state', fromLock ? 'entering-up' : 'entering');
        // 强制 reflow，确保 keyframes 重新触发
        void container.offsetWidth;
        // 延迟按「看得见的圆钮」排：样式表里的梯度是按 DOM 顺序给的，中间夹着隐藏的按钮
        // （手机才有的屏幕分享、收进面板的喵能力）时会空出两拍，这里用内联延迟盖掉。
        const visibleChildren = Array.prototype.filter.call(container.children,
            (child) => window.getComputedStyle(child).display !== 'none');
        const visibleCount = visibleChildren.length;
        visibleChildren.forEach((child, index) => {
            // 从上往下：最上面的先出。从锁往上：最下面（挨着锁）的先出。
            const order = fromLock ? visibleCount - 1 - index : index;
            child.style.animationDelay = `${Math.min(order, 8) * 70}ms`;
        });
        const reduceMotion = typeof window.matchMedia === 'function'
            && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        // 整栏一起出现时，锁排在最后一颗圆钮后面，用同一段入场动画；从锁展开时锁原地不动
        const animateLock = !!lock && !reduceMotion && !fromLock;
        if (animateLock) {
            lock.dataset.nekoEntrance = 'true';
            lock.style.animation = 'none';
            void lock.offsetWidth;
            lock.style.animation = `nekoFloatingBtnIn 0.42s cubic-bezier(0.22, 1.0, 0.36, 1) ${Math.min(visibleCount, 8) * 70}ms both`;
        }
        const childCount = Math.min(visibleCount + (animateLock ? 1 : 0), 9);
        const totalMs = Math.max(0, childCount - 1) * 70 + 420 + 80;
        container._nekoEntranceTimer = setTimeout(() => {
            const state = container.getAttribute('data-anim-state');
            if (state === 'entering' || state === 'entering-up') {
                clearAnim();
            }
        }, totalMs);
    };

    const maybePlayAfterDisplayChange = (prev) => {
        const cur = readDisplay();
        if (cur === prev) return;
        if (cur !== 'none' && prev === 'none') {
            playEntrance();
        }
        lastDisplay = cur;
    };

    let lastDisplay = readDisplay() || 'none';

    try {
        Object.defineProperty(styleDecl, 'display', {
            configurable: true,
            enumerable: displayDescriptor ? displayDescriptor.enumerable : true,
            get: readDisplay,
            set: (value) => {
                const prev = readDisplay();
                writeDisplay(value);
                maybePlayAfterDisplayChange(prev);
            }
        });
    } catch (_) {
        container._nekoPlayEntrance = playEntrance;
        container._nekoRestoreDisplayHooks = removeLockListener;
        return;
    }

    styleDecl.setProperty = function(name, value, priority) {
        const isDisplay = String(name).toLowerCase() === 'display';
        const prev = isDisplay ? readDisplay() : null;
        const result = originalSetProperty.call(this, name, value, priority);
        if (isDisplay) maybePlayAfterDisplayChange(prev);
        return result;
    };
    styleDecl.removeProperty = function(name) {
        const isDisplay = String(name).toLowerCase() === 'display';
        const prev = isDisplay ? readDisplay() : null;
        const result = originalRemoveProperty.call(this, name);
        if (isDisplay) maybePlayAfterDisplayChange(prev);
        return result;
    };

    container._nekoPlayEntrance = playEntrance;
    container._nekoRestoreDisplayHooks = () => {
        removeLockListener();
        try { delete styleDecl.display; } catch (_) {}
        styleDecl.setProperty = originalSetProperty;
        styleDecl.removeProperty = originalRemoveProperty;
    };
}

window._removeNekoFloatingButtonsElement = _removeFloatingButtonsElement;
window._cleanupNekoFloatingButtonsEntrance = _cleanupFloatingButtonsEntrance;

const _NEKO_IDLE_TIER_NONE = 'none';
const _NEKO_IDLE_TIER_CAT1 = 'cat1';
const _NEKO_IDLE_TIER_CAT2 = 'cat2';
const _NEKO_IDLE_TIER_CAT3 = 'cat3';
const _NEKO_IDLE_RETURN_BUTTON_SELECTOR = '#live2d-btn-return, #vrm-btn-return, #mmd-btn-return, #pngtuber-btn-return';
const _NEKO_CAT_IDLE_OBSERVATION_SOURCE_EVENT = 'neko:cat-mind:observation';
const _NEKO_CAT_MIND_ACTION_REQUEST_EVENT = 'neko:cat-mind:action-request';
const _NEKO_CAT_MIND_ACTION_RESULT_EVENT = 'neko:cat-mind:action-result';
const _NEKO_CAT_MIND_ACTION_IDS = Object.freeze({
    CAT1_SOCIAL_PING: 'cat1_social_ping',
    CAT1_EAT_SNACK: 'cat1_eat_snack',
    CAT1_SMALL_MOVE: 'cat1_small_move',
    CAT1_PLAY_YARN: 'cat1_play_yarn',
    CAT1_IDLE_RANDOM: 'cat1_idle_random',
    CAT2_IDLE_RANDOM: 'cat2_idle_random',
    CAT3_IDLE_RANDOM: 'cat3_idle_random',
    CAT1_INACTIVE_SAD: 'cat1_inactive_sad',
    CAT1_HARASS_HISS: 'cat1_harass_hiss',
    CAT2_NAP_FEEDBACK: 'cat2_nap_feedback',
    CAT3_SLEEP_FEEDBACK: 'cat3_sleep_feedback'
});
const _NEKO_CAT_MIND_ACTION_RESULTS = Object.freeze({
    DONE: 'done', FAILED: 'failed', CANCELLED: 'cancelled', INTERRUPTED: 'interrupted'
});
const _NEKO_CAT_IDLE_OBSERVATION_TYPES = Object.freeze({
    RAPID_DRAG: 'rapid_drag',
    CAT_HOVER_REACTION: 'cat_hover_reaction',
    CAT1_BODY_POKE: 'cat1_body_poke',
    CAT1_WALK_DONE_NEAR_CHAT: 'cat1_walk_done_near_chat',
    CAT1_STRETCH_DONE_NEAR_CHAT: 'cat1_stretch_done_near_chat',
    CAT1_LOCAL_PLAY_DONE: 'cat1_local_play_done',
    CAT1_LOCAL_PLAY_CANCELLED: 'cat1_local_play_cancelled',
    CAT1_COMPACT_TOP_EDGE_DONE: 'cat1_compact_top_edge_done',
    CAT1_COMPACT_TOP_EDGE_DROP: 'cat1_compact_top_edge_drop',
    EDGE_PEEK_AFTER_DRAG: 'edge_peek_after_drag'
});
const _NEKO_GOODBYE_IDLE_APPEARANCE_CAT = 'cat';
const _NEKO_GOODBYE_IDLE_APPEARANCE_BALL = 'ball';
const _NEKO_GOODBYE_IDLE_APPEARANCE_ATTR = 'data-neko-goodbye-idle-appearance';
const _NEKO_IDLE_CAT_AUDIO_ENABLED_STORAGE_KEY = 'neko.idleCatAudio.enabled';
const _NEKO_IDLE_RETURN_TRANSITION_MS = 820;
const _NEKO_IDLE_RETURN_GIF_DURATION_FALLBACK_MS = 900;
const _NEKO_IDLE_RETURN_GIF_DURATION_CACHE = new Map();
const _NEKO_IDLE_RETURN_GIF_PLAYBACK_SOURCE_CACHE = new Map();
const _NEKO_IDLE_CAT1_SUBSTATE_IDLE = 'idle';
const _NEKO_IDLE_CAT1_SUBSTATE_WALKING = 'walking-to-chat';
const _NEKO_IDLE_CAT1_CHAT_GAP_PX = 24;
const _NEKO_IDLE_CHAT_MINIMIZED_SIZE_PX = 51;
const _NEKO_IDLE_CAT1_MINIMIZED_RIGHT_TO_LEFT_APPROACH_PX = 0;
// GNOME Wayland 的自带毛球发布真实的 58px 可见区域。CAT1 与毛球素材仍使用
// 各自的透明画布，因此这一条路径按素材坐标计算接触点，再应用实机截图校准。
const _NEKO_IDLE_CAT1_NATIVE_YARN_ASSET_SIZE_PX = 116;
const _NEKO_IDLE_CAT1_NATIVE_YARN_VISIBLE_SIZE_PX = 58;
const _NEKO_IDLE_CAT1_NATIVE_YARN_BODY_LEFT_PX = 5;
const _NEKO_IDLE_CAT1_NATIVE_YARN_BODY_RIGHT_PX = 90;
const _NEKO_IDLE_CAT1_ASSET_SIZE_PX = 512;
const _NEKO_IDLE_CAT1_IDLE_VISIBLE_LEFT_PX = 89;
const _NEKO_IDLE_CAT1_IDLE_VISIBLE_RIGHT_PX = 394;
// 猫位于毛球左侧（朝右）时，截图与同时间 trace 显示待机和侧身素材均少走约 34px。
// 猫位于毛球右侧时容器终点保持不动，待机与侧身素材的 33px 校准由 CSS 按状态隔离。
const _NEKO_IDLE_CAT1_NATIVE_YARN_LEFT_SIDE_CONTACT_CORRECTION_PX = 34;
const _NEKO_IDLE_CAT1_NATIVE_YARN_VISUAL_ANCHOR_ATTR = 'data-neko-cat1-native-yarn-visual-anchor';
const _NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_ATTR = 'data-neko-cat1-native-yarn-side';
const _NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_LEFT = 'left';
const _NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_RIGHT = 'right';
const _NEKO_IDLE_CAT1_MINIMIZED_BACKWARD_RETREAT_TOLERANCE_PX = 2;
// 容器属性名：本次走路提交的接近侧（true=站毛球左侧/朝右，false=站毛球右侧/朝左）。
const _NEKO_IDLE_CAT1_WALK_SIDE_COMMIT_PROP = '__nekoIdleCat1WalkApproachLookRight';
const _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE = 'compact-top-edge';
const _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE = 'minimized-side';
const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_OVERLAP_PX = 28;
const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_SIDE_PADDING_PX = 12;
const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_FOLLOW_DISTANCE_PX = 200;
const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_REARM_DISTANCE_PX = 100;
const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_SPEED_PX_PER_SEC = 1100;
const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_STEP_PX = 210;
const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_FAST_MOVE_COUNT = 3;
const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_PX = 52;
const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_ANIMATION_MS = 360;
const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_COOLDOWN_MS = 900;
const _NEKO_IDLE_CAT1_COMPACT_SURFACE_SETTLE_SYNC_MS = 160;
const _NEKO_IDLE_CAT1_COMPACT_MIRROR_SETTLE_HIDE_DELAY_MS = 180;
const _NEKO_IDLE_CAT1_WALK_ENTER_DISTANCE_PX = 180;
const _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX = 14;
const _NEKO_IDLE_CAT1_WALK_SPEED_PX_PER_SEC = 82;
const _NEKO_IDLE_CAT1_WALK_MAX_SPEED_RATE = 1.5;
const _NEKO_IDLE_CAT1_WALK_DISTANCE_INCREASE_THRESHOLD_PX = 6;
const _NEKO_IDLE_CAT1_WALK_DISTANCE_GROWTH_FOR_MAX_RATE_PX = 220;
const _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX = 24;
const _NEKO_IDLE_CAT1_WALK_MIN_STEP_MS = 12;
const _NEKO_IDLE_CAT1_WALK_MAX_STEP_MS = 48;
const _NEKO_IDLE_CAT1_STRETCH_FINAL_HOLD_MS = 700;
const _NEKO_IDLE_CAT1_WALK_SHORT_DELAY_MIN_MS = 3 * 1000;
const _NEKO_IDLE_CAT1_WALK_SHORT_DELAY_MAX_MS = 18 * 1000;
const _NEKO_IDLE_CAT1_WALK_MEDIUM_DELAY_MIN_MS = 30 * 1000;
const _NEKO_IDLE_CAT1_WALK_MEDIUM_DELAY_MAX_MS = 90 * 1000;
const _NEKO_IDLE_CAT1_WALK_LONG_DELAY_MIN_MS = 2 * 60 * 1000;
const _NEKO_IDLE_CAT1_WALK_LONG_DELAY_MAX_MS = 5 * 60 * 1000;
const _NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MIN_MS = 5 * 1000;
const _NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MAX_MS = 90 * 1000;
const _NEKO_IDLE_CAT1_PAIR_MOVE_MEDIUM_DELAY_MIN_MS = 90 * 1000;
const _NEKO_IDLE_CAT1_PAIR_MOVE_MEDIUM_DELAY_MAX_MS = 3 * 60 * 1000;
const _NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MIN_MS = 3 * 60 * 1000;
const _NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MAX_MS = 5 * 60 * 1000;
const _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DISTANCE_PX = 150;
const _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX = 160;
const _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX = 150;
const _NEKO_IDLE_CAT1_PAIR_MOVE_SPEED_PX_PER_SEC = 82;
const _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DURATION_MS = 720;
const _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DURATION_MS = 2200;
const _NEKO_IDLE_CAT1_DESKTOP_PAIR_MOVE_SYNC_MIN_MS = 50;
// The settled-at-yarn branch predates Cat Mind: it is a local presentation
// choice between the play GIF and stretch, never an autonomous candidate.
const _NEKO_IDLE_CAT1_WALK_FINISH_PLAY_PROBABILITY = 0.25;
const _NEKO_IDLE_DESKTOP_CHAT_RECT_STALE_MS = 2500;
const _NEKO_IDLE_DESKTOP_COMPACT_SURFACE_RECT_STALE_MS = 10 * 1000;
const _NEKO_IDLE_RETURN_DRAG_PENDING_CLASS = 'is-drag-action-pending';
const _NEKO_IDLE_RETURN_DRAG_ACTION_CLASS = 'is-drag-action';
const _NEKO_IDLE_CAT1_PLAY_FINISHING_ATTR = 'data-neko-cat1-play-finishing';
const _NEKO_IDLE_CAT1_PLAY_YARN_RELEASE_SIZE_PX = 51;
const _NEKO_CAT_RESOURCE_REGISTRY = window.NekoCatResourceRegistry;
function _getNekoCatAppearanceUrl(slot, options) {
    const result = _NEKO_CAT_RESOURCE_REGISTRY && _NEKO_CAT_RESOURCE_REGISTRY.getAppearance(slot, options);
    return result && result.available ? result.url : '';
}
function _getNekoCatVoiceUrl(slot, options) {
    const result = _NEKO_CAT_RESOURCE_REGISTRY && _NEKO_CAT_RESOURCE_REGISTRY.getVoice(slot, options);
    return result && result.available ? result.url : '';
}
function _getNekoCatAppearanceUrls(slot) {
    const result = _NEKO_CAT_RESOURCE_REGISTRY && _NEKO_CAT_RESOURCE_REGISTRY.getAppearance(slot, { random: false });
    return result && result.available ? result.urls : [];
}
function _getNekoCatAppearanceDurationMs(assetUrl) {
    if (!_NEKO_CAT_RESOURCE_REGISTRY ||
        typeof _NEKO_CAT_RESOURCE_REGISTRY.getAppearanceDurationMs !== 'function') return 0;
    const durationMs = Number(_NEKO_CAT_RESOURCE_REGISTRY.getAppearanceDurationMs(assetUrl));
    return Number.isFinite(durationMs) && durationMs > 0 ? durationMs : 0;
}
function _getNekoCatVoiceUrls(slot) {
    const result = _NEKO_CAT_RESOURCE_REGISTRY && _NEKO_CAT_RESOURCE_REGISTRY.getVoice(slot, { random: false });
    return result && result.available ? result.urls : [];
}
function _isNekoCatAppearanceWideArtUrl(slot, assetUrl) {
    const normalizedAssetUrl = String(assetUrl || '').split(/[?#]/, 1)[0];
    if (!normalizedAssetUrl) return false;
    const result = _NEKO_CAT_RESOURCE_REGISTRY && _NEKO_CAT_RESOURCE_REGISTRY.getAppearance(slot, { random: false });
    if (!result || !result.available || !result.metadata || result.metadata.wideArt !== true) return false;
    const urls = Array.isArray(result.urls) ? result.urls : [];
    return urls.some((url) => String(url || '').split(/[?#]/, 1)[0] === normalizedAssetUrl);
}
const _NEKO_IDLE_CAT1_RAPID_DRAG_ASSET_URL = _getNekoCatAppearanceUrl('drag.rapid', { random: false });
const _NEKO_IDLE_CAT1_RAPID_DRAG_REACTION_MS = 5000;
const _NEKO_IDLE_CAT1_RAPID_DRAG_WINDOW_MS = 1100;
const _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_DISTANCE_PX = 28;
const _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SPAN_MS = 420;
const _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SUSTAINED_SPEED_PX_PER_SEC = 800;
const _NEKO_IDLE_CAT1_RAPID_DRAG_REQUIRED_REVERSALS = 6;
const _NEKO_IDLE_CAT1_RAPID_DRAG_REVERSE_DOT_THRESHOLD = 0;
const _NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO = 0.025;
const _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO = 0.4;
const _NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES = Object.freeze([
    'is-cat1-edge-peek-left',
    'is-cat1-edge-peek-right',
    'is-cat1-edge-peek-top',
    'is-cat1-edge-peek-bottom',
    'is-cat1-edge-peek-top-left',
    'is-cat1-edge-peek-top-right',
    'is-cat1-edge-peek-bottom-left',
    'is-cat1-edge-peek-bottom-right'
]);
const _NEKO_IDLE_RETURN_DRAG_ASSET_URLS_BY_TIER = Object.freeze({
    [_NEKO_IDLE_TIER_CAT1]: Object.freeze([
        ..._getNekoCatAppearanceUrls('drag.cat1')
    ]),
    [_NEKO_IDLE_TIER_CAT2]: Object.freeze([
        ..._getNekoCatAppearanceUrls('drag.cat2')
    ]),
    [_NEKO_IDLE_TIER_CAT3]: Object.freeze([
        ..._getNekoCatAppearanceUrls('drag.cat3')
    ])
});
const _NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS = 'is-thought-bubble-active';
const _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS = 'is-thought-bubble-sleeping';
const _NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS = 'is-thought-bubble-popping';
const _NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL = '/static/assets/neko-idle/thought-items/cloud-thought-bubble.gif';
const _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_ASSET_URL = '/static/assets/neko-idle/thought-items/sleeping-zzz.gif';
const _NEKO_IDLE_THOUGHT_BUBBLE_POP_ASSET_URL = '/static/assets/neko-idle/thought-items/cloud-thought-bubble-pop.gif';
const _NEKO_IDLE_THOUGHT_BUBBLE_CATNIP_POUCH_URL = '/static/assets/neko-idle/thought-items/catnip-pouch.png';
const _NEKO_IDLE_THOUGHT_BUBBLE_FISH_COOKIE_URL = '/static/assets/neko-idle/thought-items/fish-cookie.png';
const _NEKO_IDLE_THOUGHT_BUBBLE_TOY_MOUSE_URL = '/static/assets/neko-idle/thought-items/toy-mouse.png';
const _NEKO_IDLE_THOUGHT_BUBBLE_ITEM_ASSET_URLS = Object.freeze([
    _NEKO_IDLE_THOUGHT_BUBBLE_CATNIP_POUCH_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_FISH_COOKIE_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_TOY_MOUSE_URL
]);
const _NEKO_IDLE_CAT1_QUESTION_MARK_ASSET_URL = '/static/assets/neko-idle/cat1-question-mark.png';
const _NEKO_IDLE_CAT1_QUESTION_MARK_VISIBLE_MS = 10 * 1000;
const _NEKO_IDLE_CAT1_QUESTION_MARK_KEY_SEQUENCE = Object.freeze([
    'ArrowUp', 'ArrowUp', 'ArrowDown', 'ArrowDown',
    'ArrowLeft', 'ArrowLeft', 'ArrowRight', 'ArrowRight',
    'KeyB', 'KeyA', 'KeyB', 'KeyA'
]);
const _NEKO_IDLE_CAT1_PLAYGROUND_AIR_ASSET_URL = _getNekoCatAppearanceUrl('playground.cat1.air', { random: false });
const _NEKO_IDLE_CAT1_PLAYGROUND_GRAVITY_PX_PER_SECOND2 = 2600;
const _NEKO_IDLE_CAT1_PLAYGROUND_MAX_DELTA_MS = 50;
const _NEKO_IDLE_CAT1_PLAYGROUND_HORIZONTAL_DAMPING = 0.992;
const _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_DAMPING = 0.988;
const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_GROUND_DAMPING_AT_60HZ = 0.90;
const _NEKO_IDLE_CAT1_PLAYGROUND_WALL_RESTITUTION = 0.42;
const _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_RESTITUTION = 0.52;
const _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_REST_SPEED_PX_PER_SEC = 38;
const _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION = 0.48;
const _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC = 220;
const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_SWEEP_STEP_PX = 16;
// While a body is dragged, the push velocity it hands to the body it touches
// follows the measured drag speed instead of always using the flat
// _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC: slow drags nudge,
// fast swings keep the original push (never stronger than before).
const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_SPEED_FACTOR = 0.45;
const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_MIN_VELOCITY_PX_PER_SEC = 20;
// Per-frame decay of the measured drag speed while the pointer is held still.
const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_SPEED_DECAY_AT_60HZ = 0.85;
// Max distance one resolve pass may eject a body away from a dragged body;
// deeper overlaps separate over the following passes instead of teleporting.
const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_EJECT_MAX_PX = 24;
const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX = 24;
const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_MS = 56;
const _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_BODY_MASS = 1;
const _NEKO_IDLE_CAT1_PLAYGROUND_MIN_BODY_MASS = 0.2;
const _NEKO_IDLE_CAT1_PLAYGROUND_MAX_BODY_MASS = 8;
const _NEKO_IDLE_CAT1_PLAYGROUND_CAT_BODY_MASS = 2;
const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS = 0.65;
const _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_BODY_MASS = 5;
const _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_CLICK_EVENT = 'neko:idle-cat1-playground-question-block-click';
const _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE = 'cat1-playground-pair-move';
const _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_ANGULAR_DAMPING = 0.986;
const _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_GROUND_ANGULAR_DAMPING = 0.88;
const _NEKO_IDLE_CAT1_PLAYGROUND_MAX_ANGULAR_VELOCITY_RAD_PER_SEC = 14;
const _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC = 0.02;
const _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_SPEED_RAD_PER_SEC = 8;
const _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_EPSILON_RAD = 0.01;
const _NEKO_IDLE_CAT1_PLAYGROUND_CAT_VISIBLE_INSET_RATIOS = Object.freeze({
    left: 112 / 512,
    top: 2 / 512,
    right: 97 / 512,
    bottom: 15 / 512
});
const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_VISIBLE_INSET_RATIOS = Object.freeze({
    left: 62 / 512,
    top: 62 / 512,
    right: 62 / 512,
    bottom: 62 / 512
});
const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_COLLISION_INSET_RATIOS = Object.freeze({
    left: 20 / 512,
    top: 20 / 512,
    right: 20 / 512,
    bottom: 20 / 512
});
const _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_VISIBLE_INSET_RATIOS = Object.freeze({
    left: 80 / 960,
    top: 60 / 960,
    right: 80 / 960,
    bottom: 60 / 960
});
const _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC = 3;
const _NEKO_IDLE_CAT1_PLAYGROUND_POINTER_SAMPLE_LIMIT = 5;
const _NEKO_IDLE_CAT1_PLAYGROUND_MIN_CLICK_DRAG_PX = 5;
const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_TARGET_WAIT_MS = 900;
const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_ASSET_URL = '/static/assets/neko-idle/chat-minimized-yarn-ball-playground.png';
let _nekoIdleCat1PlaygroundViewportBottomPx = null;
let _nekoIdleCat1PlaygroundViewportTopPx = null;
let _nekoIdleCat1PlaygroundViewportLeftPx = null;
let _nekoIdleCat1PlaygroundViewportRightPx = null;
let _nekoIdleCat1PlaygroundViewportBottomRefreshSeq = 0;
const _NEKO_IDLE_CAT1_EAT_ASSET_SLOTS = Object.freeze([
    'action.cat1.eat',
    'action.cat1.eat_2',
    'action.cat1.eat_3'
]);
const _NEKO_IDLE_CAT1_EAT_SOUND_VOLUME = 0.12;
const _NEKO_IDLE_CAT1_EAT_SOUND_FALLBACK_MS = 5000;
const _NEKO_IDLE_CAT1_PLAY_ASSET_URL = _getNekoCatAppearanceUrl('action.cat1.play_yarn', { random: false });
const _NEKO_IDLE_CAT1_PLAY_SOUND_VOLUME = 0.10;
const _NEKO_IDLE_CAT1_CHAT_HISS_SOUND_VOLUME = 0.12;
const _NEKO_IDLE_THOUGHT_BUBBLE_VISIBLE_MS = 5000;
const _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_FALLBACK_VISIBLE_MS = 8000;
const _NEKO_IDLE_THOUGHT_BUBBLE_POP_VISIBLE_MS = 540;
const _NEKO_IDLE_CAT1_LAYER_REQUEST_HEARTBEAT_MS = 250;
const _NEKO_IDLE_CAT1_LAYER_FOLLOW_REASSERT_MS = 80;
const _NEKO_IDLE_CAT1_LAYER_RELEASE_DELAY_MS = 2600;
const _NEKO_IDLE_CAT1_AMBIENT_SOUND_INTERVAL_MS = 3 * 60 * 1000;
const _NEKO_IDLE_CAT1_AMBIENT_SOUND_VOLUME = 0.10;
const _NEKO_IDLE_CAT1_DRAG_SOUND_VOLUME = 0.12;
const _NEKO_IDLE_CAT1_DRAG_SOUND_FADE_OUT_MS = 900;
const _NEKO_IDLE_RETURN_DEFAULT_Z_INDEX = '99999';
const _NEKO_IDLE_RETURN_COMPACT_SURFACE_Z_INDEX = '100050';
const _NEKO_IDLE_SLEEP_SOUND_INTERVAL_MS = 5 * 60 * 1000;
const _NEKO_IDLE_SLEEP_SOUND_VOLUME = 0.06;
const _NEKO_IDLE_SLEEP_SOUND_BY_TIER = Object.freeze({
    [_NEKO_IDLE_TIER_CAT2]: Object.freeze({
        srcs: Object.freeze([
            ..._getNekoCatVoiceUrls('cat2.sleep')
        ]),
        volume: _NEKO_IDLE_SLEEP_SOUND_VOLUME
    }),
    [_NEKO_IDLE_TIER_CAT3]: Object.freeze({
        srcs: Object.freeze([
            ..._getNekoCatVoiceUrls('cat3.sleep')
        ]),
        volume: _NEKO_IDLE_SLEEP_SOUND_VOLUME
    })
});
const _nekoIdleSleepSoundState = {
    tier: _NEKO_IDLE_TIER_NONE,
    timer: 0,
    token: 0,
    intervalStartedAt: 0,
    audio: null
};
const _nekoIdleCat1AmbientSoundState = {
    active: false,
    timer: 0,
    token: 0,
    intervalStartedAt: 0,
    audio: null
};
let _nekoCatMindActionRunSequence = 0;
const _nekoIdleCat1QuestionMarkKeyboardState = {
    button: null,
    progress: 0,
    listening: false
};
const _nekoIdleCat1DragSoundState = {
    audio: null,
    fadeFrame: 0,
    fadeToken: 0
};
const _nekoIdleCat1RapidDragSoundState = {
    audio: null,
    fadeFrame: 0,
    fadeToken: 0
};
let _nekoIdleCatAudioEnabledMemory = true;

function isNekoIdleCatAudioEnabled() {
    try {
        const enabled = window.localStorage.getItem(_NEKO_IDLE_CAT_AUDIO_ENABLED_STORAGE_KEY) !== 'false';
        _nekoIdleCatAudioEnabledMemory = enabled;
        return enabled;
    } catch (_) {
        return _nekoIdleCatAudioEnabledMemory;
    }
}

function setNekoIdleCatAudioEnabled(enabled) {
    const next = enabled !== false;
    _nekoIdleCatAudioEnabledMemory = next;
    try {
        window.localStorage.setItem(_NEKO_IDLE_CAT_AUDIO_ENABLED_STORAGE_KEY, next ? 'true' : 'false');
    } catch (_) {}

    if (!next) {
        _stopNekoIdleSleepSound();
        _stopNekoIdleCat1AmbientSound();
        _stopNekoIdleSoundAudio(_nekoIdleCat1DragSoundState);
        _stopNekoIdleSoundAudio(_nekoIdleCat1RapidDragSoundState);
        _stopNekoIdleCat1ActionSounds();
    } else {
        _syncNekoIdleSleepSoundForTier(_getActiveNekoIdleReturnTier());
        _syncNekoIdleCat1AmbientSoundForTier(_getActiveNekoIdleReturnTier());
    }
}

function _getActiveNekoIdleReturnTier() {
    // 球形态下按钮 tier 被强制为 none，此处不能再 fallback 到 visualTier，
    // 否则重新打开猫音频开关会在呼吸球上排猫叫/睡觉声
    if (_getNekoGoodbyeIdleAppearance() === _NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {
        return _NEKO_IDLE_TIER_NONE;
    }
    let activeTier = _NEKO_IDLE_TIER_NONE;
    _forEachNekoIdleReturnButton((button) => {
        if (activeTier !== _NEKO_IDLE_TIER_NONE) return;
        activeTier = _normalizeNekoIdleReturnTier(button && button.getAttribute('data-neko-idle-tier'));
    });
    return activeTier !== _NEKO_IDLE_TIER_NONE ? activeTier : _readNekoAutoGoodbyeVisualTier();
}

function _stopNekoIdleCat1ActionSounds() {
    _forEachNekoIdleReturnButton((button) => {
        _stopNekoIdleSoundAudio(button.__nekoIdleCat1EatActionState);
        _stopNekoIdleSoundAudio(button.__nekoIdleCat1PlayActionState);
        _stopNekoIdleSoundAudio(button.__nekoIdleCat1StretchActionState);
        if (button.__nekoIdleCat1VisualActionState?.audio) {
            _stopNekoIdleSoundAudio(button.__nekoIdleCat1VisualActionState);
        }
    });
}
let _nekoIdleThoughtBubblePopPreloadImage = null;
const _NEKO_IDLE_RETURN_ASSET_VERSION = (() => {
    try {
        const currentScript = document.currentScript;
        if (currentScript && currentScript.src) {
            const version = new URL(currentScript.src, window.location.href).searchParams.get('v');
            if (version) {
                return version;
            }
        }
    } catch (_) {}

    try {
        if (typeof window.APP_VERSION === 'string' && window.APP_VERSION) {
            return window.APP_VERSION;
        }
    } catch (_) {}

    return String(Date.now());
})();



const AvatarButtonMixin = {
    methods: {},
    apply: function(ManagerPrototype, prefix, options = {}) {
        options = Object.assign({
            containerElementId: `${prefix}-floating-buttons`,
            returnContainerId: `${prefix}-return-button-container`,
            returnBtnId: `${prefix}-btn-return`,
            lockIconId: `${prefix}-lock-icon`,
            popupPrefix: prefix,
            buttonClassPrefix: `${prefix}-floating-btn`,
            triggerBtnClass: `${prefix}-trigger-btn`,
            triggerIconClass: `${prefix}-trigger-icon`,
            returnBtnClass: `${prefix}-return-btn`,
            returnBreathingStyleId: `${prefix}-return-button-breathing-styles`,
            excludeLiveD2Elements: []
        }, options);

        // 存储前缀供实例方法使用
        ManagerPrototype._avatarPrefix = prefix;
        ManagerPrototype._avatarButtonOptions = options;

        /**
         * 设置浮动按钮系统的基础框架
         * 注：具体的位置更新逻辑由系统特定的实现处理
         */

        Object.values(AvatarButtonMixin.methods).forEach((installMethods) => {
            installMethods(ManagerPrototype, prefix, options);
        });
    }
};
