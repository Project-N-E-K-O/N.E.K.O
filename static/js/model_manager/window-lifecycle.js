window.addEventListener('beforeunload', (e) => {
    notifyCardMakerFallbackOwnerClosing();

    if (isModelManagerSettingsWaiting()) {
        const message = getModelManagerSettingsWaitingMessage();
        setModelManagerStatusText(message);
        e.preventDefault();
        e.returnValue = message;
        return message;
    }

    // 尝试退出全屏
    if (isFullscreen()) {
        try {
            exitFullscreen();
        } catch (err) {
            console.log('退出全屏失败:', err);
        }
    }

    // 直接关窗无法异步补查，只投递已确认保存或已核对模型的刷新目标。
    if (window.opener && window._modelManagerReloadCharacterName?.trim()) {
        sendMessageToMainPage('reload_model', { lanlan_name: window._modelManagerReloadCharacterName });
    }

});
