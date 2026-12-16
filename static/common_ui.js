/**
 * Common UI - Electron 全局快捷键桥接接口
 * 功能:
 *  - 暴露供 Electron 主进程通过 IPC 调用的语音、屏幕分享、截图快捷键入口
 */

// ========== Electron 全局快捷键接口 ==========
// 以下接口供 Electron 主进程通过 IPC 调用，用于全局快捷键功能

function blockNekoShortcutDuringTutorial(actionName) {
    if (typeof window.isNekoShortcutBlockedByTutorial !== 'function'
        || !window.isNekoShortcutBlockedByTutorial()) {
        return false;
    }
    console.log('[Electron Shortcut] ' + actionName + ': blocked - tutorial active');
    return true;
}

function getAvatarMicButtons() {
    const managers = [
        window.live2dManager,
        window.vrmManager,
        window.mmdManager,
        window.pngtuberManager,
    ];
    const buttons = [];
    for (const manager of managers) {
        const button = manager && manager._floatingButtons && manager._floatingButtons.mic && manager._floatingButtons.mic.button;
        if (button) buttons.push(button);
    }
    return buttons;
}

/**
 * 切换语音会话状态（开始/结束）
 * Electron 调用此接口来触发语音按钮的切换
 */
window.toggleVoiceSession = function () {
    if (blockNekoShortcutDuringTutorial('toggleVoiceSession')) return;
    // PNGTuber 的麦克风挂在 pngtuberManager 上。任一模型按钮已激活，或会话已在录音，再按都关闭。
    const isActive = getAvatarMicButtons().some((button) => button.dataset.active === 'true')
        || window.isRecording === true;

    // 派发切换事件
    const event = new CustomEvent('live2d-mic-toggle', {
        detail: { active: !isActive }
    });
    window.dispatchEvent(event);

    console.log('[Electron Shortcut] toggleVoiceSession:', !isActive ? 'start' : 'stop');
};

/**
 * 切换屏幕分享状态（开始/结束）
 * Electron 兼容入口；可见 UI 已并入语音控制按钮。
 */
window.toggleScreenShare = function () {
    if (blockNekoShortcutDuringTutorial('toggleScreenShare')) return;
    // 屏幕共享浮动按钮槽位已被社交按钮顶替；可见入口并入语音控制按钮。
    // 当前共享状态以 SessionControlStore 为准（无 store 的隔离环境安全降级为 false）。
    const sessionControl = window.nekoSessionControl;
    let isActive = false;
    if (sessionControl) {
        if (typeof sessionControl.isScreenSharing === 'function') {
            isActive = Boolean(sessionControl.isScreenSharing());
        } else if (typeof sessionControl.getState === 'function') {
            const controlState = sessionControl.getState();
            isActive = Boolean(controlState && (controlState.screenSharing || (controlState.screen && controlState.screen.active)));
        }
    }
    const isStartPending = typeof window.isScreenSharingStartPending === 'function'
        && window.isScreenSharingStartPending();
    const isActiveOrPending = isActive || isStartPending;
    const isRecording = window.isRecording || false;

    // 屏幕分享仅在语音会话中有效
    // 如果尝试开启屏幕分享但语音会话未开启，显示提示并阻止操作
    if (!isActiveOrPending && !isRecording) {
        console.log('[Electron Shortcut] toggleScreenShare: blocked - voice session not active');
        if (typeof window.showStatusToast === 'function') {
            window.showStatusToast(
                window.t ? window.t('app.screenShareRequiresVoice') : '屏幕分享仅用于音视频通话',
                3000
            );
        }
        return;
    }

    // 派发切换事件
    const event = new CustomEvent('live2d-screen-toggle', {
        detail: { active: !isActiveOrPending }
    });
    window.dispatchEvent(event);

    console.log('[Electron Shortcut] toggleScreenShare:', !isActiveOrPending ? 'start' : 'stop');
};

/**
 * 触发截图功能
 * Electron 调用此接口来触发截图按钮点击
 */
window.triggerScreenshot = function () {
    if (blockNekoShortcutDuringTutorial('triggerScreenshot')) return;
    // 语音会话中禁止截图（文本框处于禁用态时意味着用户处于语音会话中）
    if (window.isRecording) {
        console.log('[Electron Shortcut] triggerScreenshot: blocked - in voice session');
        return;
    }
    if (typeof window.isNekoGoodbyeModeActive === 'function' && window.isNekoGoodbyeModeActive()) {
        console.log('[Electron Shortcut] triggerScreenshot: blocked - goodbye mode active');
        return;
    }
    if ((window.nekoReadonlyLock && typeof window.nekoReadonlyLock.isLocked === 'function' && window.nekoReadonlyLock.isLocked())
        || (window.nekoTerminalControl && (
            (typeof window.nekoTerminalControl.isReadonly === 'function' && window.nekoTerminalControl.isReadonly())
            || (typeof window.nekoTerminalControl.isHandoverPending === 'function' && window.nekoTerminalControl.isHandoverPending())
        ))) {
        console.log('[Electron Shortcut] triggerScreenshot: blocked - readonly terminal');
        return;
    }

    const screenshotButton = document.getElementById('screenshotButton');
    if (screenshotButton) {
        if (!screenshotButton.disabled) {
            screenshotButton.click();
            console.log('[Electron Shortcut] triggerScreenshot: triggered');
        } else {
            console.log('[Electron Shortcut] triggerScreenshot: button disabled');
        }
    } else if (window.appButtons && typeof window.appButtons.captureScreenshotToPendingList === 'function') {
        window.appButtons.captureScreenshotToPendingList();
        console.log('[Electron Shortcut] triggerScreenshot: triggered via appButtons');
    } else {
        console.log('[Electron Shortcut] triggerScreenshot: button disabled or not found');
    }
};
