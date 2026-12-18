import type { Payload, WebSocketEnvironment } from './types';

export function createSessionControls(
    env: WebSocketEnvironment,
) {
    const { window, S } = env;

    // ---- DOM element shortcuts (resolved lazily / once) ----
    function $id(id: string) { return document.getElementById(id) as HTMLInputElement | HTMLButtonElement | null; }

    function patchSessionControls(updates: Payload, reason: string) {
        var sessionControl = window.nekoSessionControl;
        if (sessionControl && typeof sessionControl.patch === 'function') {
            sessionControl.patch(updates, reason);
        }
    }
    function textInputBox()       { return $id('textInputBox'); }
    function textSendButton()     { return $id('textSendButton'); }
    function screenshotButton()   { return $id('screenshotButton'); }

    function isGoodbyeUiSuppressed() {
        try {
            if (typeof window.isNekoGoodbyeResourceSuspendingOrSuspended === 'function' &&
                window.isNekoGoodbyeResourceSuspendingOrSuspended()) {
                return true;
            }
            if (typeof window.isNekoGoodbyeModeActive === 'function' && window.isNekoGoodbyeModeActive()) {
                return true;
            }
        } catch (_) { }
        return false;
    }

    async function releaseVoiceCaptureResources() {
        if (S.stream && typeof S.stream.getTracks === 'function') {
            S.stream.getTracks().forEach(function (track: MediaStreamTrack) {
                if (track && typeof track.stop === 'function') {
                    try {
                        track.stop();
                    } catch (error) {
                        console.warn('[App] mic track cleanup failed:', error);
                    }
                }
            });
        }
        S.stream = null;

        [S.workletNode, S.micGainNode, S.inputAnalyser].forEach(function (node) {
            if (node && typeof node.disconnect === 'function') {
                try {
                    node.disconnect();
                } catch (_) { }
            }
        });
        S.workletNode = null;
        S.micGainNode = null;
        S.inputAnalyser = null;

        if (S.audioContext) {
            var audioContext = S.audioContext;
            S.audioContext = null;
            if (audioContext.state !== 'closed' && typeof audioContext.close === 'function') {
                try {
                    await audioContext.close();
                } catch (error) {
                    console.warn('[App] audioContext cleanup failed:', error);
                }
            }
        }

        S.isRecording = false;
        window.isRecording = false;
    }

    async function resetVoiceUiAfterAutoClose(options?: Payload) {
        var keepSwitchingMode = !!(options && options.keepSwitchingMode);

        if (S._voiceSessionInitialTimer) {
            clearTimeout(S._voiceSessionInitialTimer);
            S._voiceSessionInitialTimer = null;
        }

        if (typeof window.stopMicCapture === 'function') {
            try {
                // Stop recording WITHOUT notifying first: the backend is already
                // tearing this session down, and a pause_session from a
                // superseded recorder socket would be read as a character
                // switch and get that socket closed (see the
                // session_ended_by_server teardown below). stopMicCapture's own
                // bare stopRecording() then hits its !S.isRecording early
                // return, so no server message goes out.
                if (typeof window.stopRecording === 'function') {
                    window.stopRecording({ notifyServer: false });
                }
                await window.stopMicCapture();
            } catch (error) {
                console.warn('[App] auto_close_mic cleanup failed:', error);
            }
        }
        await releaseVoiceCaptureResources();

        if (typeof window.hideVoicePreparingToast === 'function') window.hideVoicePreparingToast();
        if (typeof window.stopSilenceDetection === 'function') window.stopSilenceDetection();
        if (typeof window.stopGameVoiceSttGate === 'function') window.stopGameVoiceSttGate({ restoreOrdinaryMic: false });
        if (typeof window.updateMicVolumeStatusNow === 'function') window.updateMicVolumeStatusNow(false);

        S.isTextSessionActive = false;
        S.voiceChatActive = false;
        S.voiceStartPending = false;
        S.isRecording = false;
        if (!keepSwitchingMode) {
            S.isSwitchingMode = false;
        }
        window.isRecording = false;
        window.isMicStarting = false;
        if (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.clearActiveBubble === 'function') {
            window.AssistantTurnPipeline.clearActiveBubble();
        }
        S.lastVoiceUserMessage = null;
        S.lastVoiceUserMessageTime = 0;

        patchSessionControls({
            mic: { active: false, recording: false, disabled: false },
            screen: { active: false, disabled: true },
            mute: { disabled: true },
            stop: { disabled: true },
            reset: { disabled: false },
            returnSession: { disabled: true }
        }, 'auto-close-mic');
        var ts = textSendButton(); if (ts) ts.disabled = false;
        var ti = textInputBox(); if (ti) ti.disabled = false;
        var ss = screenshotButton(); if (ss) ss.disabled = false;

        var textInputArea = document.getElementById('text-input-area');
        if (textInputArea) textInputArea.classList.remove('hidden');
        if (typeof window.syncVoiceChatComposerHidden === 'function') window.syncVoiceChatComposerHidden(false);
        if (typeof window.syncFloatingMicButtonState === 'function') window.syncFloatingMicButtonState(false);
        if (typeof window.syncFloatingScreenButtonState === 'function') window.syncFloatingScreenButtonState(false);
    }

    function resolveAutoCloseMicToastMessage(response: Payload) {
        var reasonCode = response && response.reason_code;
        if (reasonCode === 'free_api_silence_timeout' && typeof window.t === 'function') {
            return window.t('app.freeApiAutoCloseNotice', {
                defaultValue: '免费 API 长时间未检测到语音，已自动关闭语音会话'
            });
        }
        return (typeof window.t === 'function' && window.t('app.autoMuteTimeout'))
            || (response && response.message)
            || '长时间无语音输入，已自动关闭麦克风';
    }

    function showAutoCloseMicToast(response: Payload) {
        if (typeof window.showStatusToast !== 'function') return;
        var now = Date.now();
        if (S._lastAutoCloseMicToastAt && now - S._lastAutoCloseMicToastAt < 1500) return;
        S._lastAutoCloseMicToastAt = now;
        window.showStatusToast(
            resolveAutoCloseMicToastMessage(response),
            7000,
            { priority: 80 }
        );
    }

    return {
        isGoodbyeUiSuppressed, patchSessionControls, textSendButton, textInputBox, screenshotButton,
        showAutoCloseMicToast, resetVoiceUiAfterAutoClose,
    };
}
