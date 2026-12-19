/** Floating button mixin, entrance effects, resource initialization and teardown. */

import { _cancelNekoIdleCat1Journey } from '../cat-playground/drag/journey-state';
import { _forEachNekoIdleReturnButton } from '../cat-playground/drag/return-controls';
import {
    _cancelNekoIdleCat1EatAction,
    _cancelNekoIdleCat1PlayAction,
    _cancelNekoIdleCat1StretchAction,
    _cancelNekoIdleCat1VisualAction,
    _stopNekoIdleCat1AmbientSound,
    _stopNekoIdleSleepSound,
    _syncNekoIdleCat1AmbientSoundForTier,
    _syncNekoIdleSleepSoundForTier,
} from '../cat-playground/idle-actions-and-audio';
import { _finishNekoIdleReturnDragAction } from '../cat-playground/idle-drag-and-subactions';
import { _stopNekoIdleSoundAudio } from '../cat-playground/interaction/assets-and-sound';
import { _clearNekoIdleCat1PlaygroundQuestionBlockClone } from '../cat-playground/interaction/question-mark';
import { _getActiveNekoIdleReturnTier } from '../cat-playground/interaction/runtime-gates';
import { _releaseNekoIdleCat1PlaygroundDropLifecycle } from '../cat-playground/playground/runtime';
import { _cancelNekoIdleCat1PlaygroundPendingEntry } from '../cat-playground/playground/scene';
import {
    _getNekoCatAppearanceUrl,
    _getNekoCatAppearanceUrls,
    _getNekoCatVoiceUrls,
    _nekoIdleCat1DragSoundState,
    _nekoIdleCat1RapidDragSoundState,
    writeIdleCatAudioPreference,
} from './cat-resources';
import {
    NEKO_YUI_GUIDE_LOCK_SPOTLIGHT_DEFAULT_BOTTOM_PX,
    _NEKO_IDLE_SLEEP_SOUND_VOLUME,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_CAT2,
    _NEKO_IDLE_TIER_CAT3,
} from './constants';
import { avatarBaseState } from './state';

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
export function isNekoYuiGuideFloatingToolbarSuppressed() {
    return !!(
        typeof window !== 'undefined'
        && window.nekoYuiGuideFloatingToolbarSuppressed === true
    );
}

export function isNekoYuiGuideLockSpotlightSafeAreaActive() {
    return !!(
        typeof window !== 'undefined'
        && window.nekoYuiGuideLockSpotlightSafeAreaActive === true
    );
}

export function getNekoYuiGuideLockSpotlightBottomPx() {
    if (typeof window === 'undefined') {
        return NEKO_YUI_GUIDE_LOCK_SPOTLIGHT_DEFAULT_BOTTOM_PX;
    }
    const configured = Number(window.nekoYuiGuideLockSpotlightSafeAreaBottomPx);
    return Number.isFinite(configured) && configured >= 0
        ? configured
        : NEKO_YUI_GUIDE_LOCK_SPOTLIGHT_DEFAULT_BOTTOM_PX;
}

export function getNekoYuiGuideLockIconMaxTop(defaultMaxTop?: any, iconSize?: any) {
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

export function _ensureFloatingButtonsAnimationStyles() {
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

export function _cleanupFloatingButtonsEntrance(container?: any) {
    if (!container) return;
    if (container._nekoEntranceTimer) {
        clearTimeout(container._nekoEntranceTimer);
        container._nekoEntranceTimer = null;
    }
    if (typeof container._nekoRestoreDisplayHooks === 'function') {
        try { container._nekoRestoreDisplayHooks(); } catch (_: any) {}
        container._nekoRestoreDisplayHooks = null;
    }
    container.classList.remove('neko-floating-buttons-animating');
    container.removeAttribute('data-anim-state');
    container._nekoPlayEntrance = null;
}

export function _removeFloatingButtonsElement(el?: any) {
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
            _cancelNekoIdleCat1StretchAction(returnButton, { restoreArt: false });
            _cancelNekoIdleCat1PlayAction(returnButton, { restoreArt: false });
            _finishNekoIdleReturnDragAction(returnButton, { restoreArt: false });
            _cancelNekoIdleCat1Journey(returnButton);
        }
    }
    _cleanupFloatingButtonsEntrance(el);
    if (el._nekoVisibilityObserver) {
        try { el._nekoVisibilityObserver.disconnect(); } catch (_: any) {}
        el._nekoVisibilityObserver = null;
    }
    el.remove();
}

export function _setupFloatingButtonsEntranceHooks(container?: any) {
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
    const writeDisplay = (value?: any) => {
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
    const onLockPointerDown = (event?: any) => {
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
        Array.prototype.forEach.call(container.children, (child?: any) => {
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
            (child?: any) => window.getComputedStyle(child).display !== 'none');
        const visibleCount = visibleChildren.length;
        visibleChildren.forEach((child?: any, index?: any) => {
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

    const maybePlayAfterDisplayChange = (prev?: any) => {
        const cur = readDisplay();
        if (cur === prev) return;
        if (cur !== 'none' && prev === 'none') {
            playEntrance();
        }
    };

    try {
        Object.defineProperty(styleDecl, 'display', {
            configurable: true,
            enumerable: displayDescriptor ? displayDescriptor.enumerable : true,
            get: readDisplay,
            set: (value?: any) => {
                const prev = readDisplay();
                writeDisplay(value);
                maybePlayAfterDisplayChange(prev);
            }
        });
    } catch (_: any) {
        container._nekoPlayEntrance = playEntrance;
        container._nekoRestoreDisplayHooks = removeLockListener;
        return;
    }

    styleDecl.setProperty = function(this: any, name?: any, value?: any, priority?: any) {
        const isDisplay = String(name).toLowerCase() === 'display';
        const prev = isDisplay ? readDisplay() : null;
        const result = originalSetProperty.call(this, name, value, priority);
        if (isDisplay) maybePlayAfterDisplayChange(prev);
        return result;
    };
    styleDecl.removeProperty = function(this: any, name?: any) {
        const isDisplay = String(name).toLowerCase() === 'display';
        const prev = isDisplay ? readDisplay() : null;
        const result = originalRemoveProperty.call(this, name);
        if (isDisplay) maybePlayAfterDisplayChange(prev);
        return result;
    };

    container._nekoPlayEntrance = playEntrance;
    container._nekoRestoreDisplayHooks = () => {
        removeLockListener();
        try { delete styleDecl.display; } catch (_: any) {}
        styleDecl.setProperty = originalSetProperty;
        styleDecl.removeProperty = originalRemoveProperty;
    };
}

export function setNekoIdleCatAudioEnabled(enabled?: any) {
    const next = enabled !== false;
    writeIdleCatAudioPreference(next);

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

export function _stopNekoIdleCat1ActionSounds() {
    _forEachNekoIdleReturnButton((button?: any) => {
        _stopNekoIdleSoundAudio(button.__nekoIdleCat1EatActionState);
        _stopNekoIdleSoundAudio(button.__nekoIdleCat1PlayActionState);
        _stopNekoIdleSoundAudio(button.__nekoIdleCat1StretchActionState);
        if (button.__nekoIdleCat1VisualActionState?.audio) {
            _stopNekoIdleSoundAudio(button.__nekoIdleCat1VisualActionState);
        }
    });
}

export const AvatarButtonMixin: any = {
    methods: {},
    apply: function(ManagerPrototype?: any, prefix?: any, options: any = {}) {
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

        Object.values(AvatarButtonMixin.methods).forEach((installMethods?: any) => {
            installMethods(ManagerPrototype, prefix, options);
        });
    }
};

export function initCore(): void {
    // Populate lazy resource-registry and asset-version fields (moved out of top-level evaluation).

    avatarBaseState.rapidDragAssetUrl = _getNekoCatAppearanceUrl('drag.rapid', { random: false }) || '';

    avatarBaseState.returnDragAssetUrlsByTier = Object.freeze({

        [_NEKO_IDLE_TIER_CAT1]: Object.freeze([..._getNekoCatAppearanceUrls('drag.cat1')]),

        [_NEKO_IDLE_TIER_CAT2]: Object.freeze([..._getNekoCatAppearanceUrls('drag.cat2')]),

        [_NEKO_IDLE_TIER_CAT3]: Object.freeze([..._getNekoCatAppearanceUrls('drag.cat3')]),

    });

    avatarBaseState.playgroundAirAssetUrl = _getNekoCatAppearanceUrl('playground.cat1.air', { random: false }) || '';

    avatarBaseState.playAssetUrl = _getNekoCatAppearanceUrl('action.cat1.play_yarn', { random: false }) || '';

    avatarBaseState.sleepSoundByTier = Object.freeze({

        [_NEKO_IDLE_TIER_CAT2]: Object.freeze({

            srcs: Object.freeze([..._getNekoCatVoiceUrls('cat2.sleep')]),

            volume: _NEKO_IDLE_SLEEP_SOUND_VOLUME,

        }),

        [_NEKO_IDLE_TIER_CAT3]: Object.freeze({

            srcs: Object.freeze([..._getNekoCatVoiceUrls('cat3.sleep')]),

            volume: _NEKO_IDLE_SLEEP_SOUND_VOLUME,

        }),

    });

    avatarBaseState.returnAssetVersion = (() => {

        try {

            const currentScript = document.currentScript as HTMLScriptElement | null;

            if (currentScript && currentScript.src) {

                const version = new URL(currentScript.src, window.location.href).searchParams.get('v');

                if (version) {

                    return version;

                }

            }

        } catch (_) {}

        try {

            if (typeof (window as any).APP_VERSION === 'string' && (window as any).APP_VERSION) {

                return (window as any).APP_VERSION;

            }

        } catch (_) {}

        return String(Date.now());

    })();

    if (typeof window !== 'undefined') {
        window.isNekoYuiGuideFloatingToolbarSuppressed = isNekoYuiGuideFloatingToolbarSuppressed;
        window.isNekoYuiGuideLockSpotlightSafeAreaActive = isNekoYuiGuideLockSpotlightSafeAreaActive;
        window.getNekoYuiGuideLockIconMaxTop = getNekoYuiGuideLockIconMaxTop;
    }

    window._removeNekoFloatingButtonsElement = _removeFloatingButtonsElement;

    window._cleanupNekoFloatingButtonsEntrance = _cleanupFloatingButtonsEntrance;
}
