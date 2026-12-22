/**
 * frontend/app-shell/src/ui/wrapup-final-guards.ts
 * Final hidden-element UI guards, backward-compatible global exports,
 * domain initialization orchestrator (`initUiDomain`), and registry wiring
 * (`registerUiDomain`).
 *
 * Strictly zero top-level side effects: all runtime state and listeners are
 * initialized only when `initUiDomain()` executes via
 * `window.__NEKO_APP_SHELL__.initDomain('ui')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import type { AppShellRegistry } from '@neko/shared-contracts';
import {
    createUiRuntime,
    initBootstrapGoodbyeAndToasts,
    type UiRuntime,
} from './bootstrap-goodbye-and-toasts';
import { initModelDisplay } from './model-display';
import { initReturnTransitions } from './return-transitions';
import { initReturnWindowDrag } from './return-window-drag';
import { initSurfaceFloatingControls } from './surface-floating-controls';

export const UI_DOMAIN = 'ui' as const;
export const UI_REQUIRED_GLOBALS: readonly string[] = Object.freeze(['appState']);

export function initWrapupFinalGuards(rt: UiRuntime): void {
    window.appUi = window.appUi || {};
    if (!rt.mod) {
        rt.mod = window.appUi;
    }

    function ensureHiddenElements(): void {
        const elementsToHide = [
            document.getElementById('sidebar'),
            document.getElementById('sidebarbox'),
            document.getElementById('status'),
        ].filter((el): el is HTMLElement => Boolean(el));

        elementsToHide.forEach((element) => {
            if (element) {
                element.style.setProperty('display', 'none', 'important');
                element.style.setProperty('visibility', 'hidden', 'important');
            }
        });
    }

    rt.mod.ensureHiddenElements = ensureHiddenElements;

    /**
     * Set up MutationObserver to keep sidebar/sidebarbox/status hidden,
     * and register beforeunload cleanup.
     * Called once during init.
     */
    function initFinalUiGuards(): void {
        // 立即执行一次
        ensureHiddenElements();

        // MutationObserver
        const observerCallback: MutationCallback = (mutations) => {
            let needsHiding = false;
            mutations.forEach((mutation) => {
                if (mutation.type === 'attributes' && mutation.attributeName === 'style') {
                    const target = mutation.target as Element;
                    const computedStyle = window.getComputedStyle(target);
                    if (computedStyle.display !== 'none' || computedStyle.visibility !== 'hidden') {
                        needsHiding = true;
                    }
                }
            });

            if (needsHiding) {
                ensureHiddenElements();
            }
        };

        const observer = new MutationObserver(observerCallback);

        const elementsToObserve = [
            document.getElementById('sidebar'),
            document.getElementById('sidebarbox'),
            document.getElementById('status'),
        ].filter((el): el is HTMLElement => Boolean(el));

        elementsToObserve.forEach((element) => {
            observer.observe(element, {
                attributes: true,
                attributeFilter: ['style'],
            });
        });

        // beforeunload cleanup 已在 app.js orchestrator 中注册，此处不再重复
    }

    rt.mod.initFinalUiGuards = initFinalUiGuards;

    // ================================================================
    //  向后兼容 window.xxx 全局导出
    // ================================================================
    window.showVoicePreparingToast = rt.showVoicePreparingToast;
    window.hideVoicePreparingToast = rt.hideVoicePreparingToast;
    window.showReadyToSpeakToast = rt.showReadyToSpeakToast;
    window.syncFloatingMicButtonState = rt.syncFloatingMicButtonState;
    window.syncFloatingScreenButtonState = rt.syncFloatingScreenButtonState;
    window.hideLive2d = rt.hideLive2d;
    window.showLive2d = rt.showLive2d;
    window.showCurrentModel = rt.showCurrentModel;
    window.ensureHiddenElements = ensureHiddenElements;

    // ================================================================
    //  Publish module
    // ================================================================
    window.appUi = window.appUi || {};
    Object.assign(window.appUi, rt.mod);
}

export function initUiDomain(): UiRuntime {
    const rt = createUiRuntime();
    initBootstrapGoodbyeAndToasts(rt);
    initModelDisplay(rt);
    initReturnTransitions(rt);
    initReturnWindowDrag(rt);
    initSurfaceFloatingControls(rt);
    initWrapupFinalGuards(rt);
    return rt;
}

export function registerUiDomain(registry: AppShellRegistry): void {
    registry.registerDomain(UI_DOMAIN, {
        requiresGlobals: UI_REQUIRED_GLOBALS,
        init: () => {
            initUiDomain();
        },
    });
}
