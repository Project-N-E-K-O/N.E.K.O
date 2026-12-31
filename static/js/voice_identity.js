(function () {
    'use strict';

    const TARGET_SAMPLE_RATE = 48000;
    const AUDIO_PROCESSOR_CACHE_VERSION = 'voice-identity-flush-v1';
    const RUNTIME_CHUNK_SAMPLES = 480;
    const REFERENCE_RECORDING_MS = 3000;
    const VERIFICATION_RECORDING_MS = 5000;
    // Count actual collected samples before padding; the backend separately
    // validates human speech. Keep the fixed 3 s / 5 s upload shape.
    const MINIMUM_RECORDING_MS = 1500;
    const MAX_RECORDING_MS = VERIFICATION_RECORDING_MS;
    // Keep a bounded handoff window for worklet flush, upload, and the
    // server response instead of starting a segment at lease expiry.
    const ENROLLMENT_PROCESSING_MARGIN_MS = 5000;
    const ENROLLMENT_SEGMENT_COUNT = 4;
    const SEGMENT_HEADER = 'X-Voice-Identity-Segment';
    const AUDIO_CONTRACT_HEADER = 'X-Voice-Audio-Contract';
    const AUDIO_CONTRACT_ID = 'owner-campplus-desktop-v1';
    const CAPTURE_TIMEOUT_GRACE_MS = 1000;
    const FLUSH_TIMEOUT_MS = 400;
    const SILENCE_HINT_MS = 800;
    const ACTIVE_FRAME_RMS = 0.008;
    const WINDOW_CLOSE_START_WAIT_MS = 500;
    const CANCEL_STATUS_TIMEOUT_MS = 1000;
    const FINAL_STATUS_TIMEOUT_MS = 1000;
    const RETRY_CONNECTION_TIMEOUT_MS = 5000;
    const CANCEL_REQUEST_TIMEOUT_MS = 5000;
    const ROUTE_RECOVERY_POLL_INTERVAL_MS = 600;
    const ROUTE_RECOVERY_TIMEOUT_MS = 8000;
    const PROMPT_PAINT_TIMEOUT_MS = 1000;
    const SESSION_HEADER = 'X-Voice-Identity-Enrollment';
    const PROFILE_HEADER = 'X-Voice-Identity-Profile';
    const API_ROOT = '/api/voice-identity';
    const EFFECTIVE_REASON_KEYS = Object.freeze({
        disabled: 'voiceIdentity.reasonDisabled',
        ready: 'voiceIdentity.profileReady',
        no_profile: 'voiceIdentity.profileMissing',
        model_unavailable: 'voiceIdentity.reasonModelUnavailable',
        profile_incompatible: 'voiceIdentity.reasonProfileIncompatible',
        audio_contract_mismatch: 'voiceIdentity.reasonAudioContractMismatch',
        secure_storage_unavailable: 'voiceIdentity.reasonSecureStorageUnavailable',
        enrollment_active: 'voiceIdentity.reasonEnrollmentActive',
        runtime_degraded: 'voiceIdentity.reasonRuntimeDegraded',
        unsupported_asr_route: 'voiceIdentity.reasonUnsupportedAsrRoute'
    });
    const ENROLLMENT_ERROR_MESSAGES = Object.freeze({
        invalid_pcm: ['voiceIdentity.errorInvalidPcm', '录音格式无效，请重新录入。'],
        audio_too_long: ['voiceIdentity.errorAudioTooLong', '录音时间过长，请换一句较短的话重新录入。'],
        speech_too_short: ['voiceIdentity.errorSpeechTooShort', '录音长度不足，请重录当前段。'],
        volume_too_low: ['voiceIdentity.errorVolumeTooLow', '录音音量过低，请重录当前段。'],
        no_speech_detected: ['voiceIdentity.errorNoSpeechDetected', '未检测到足够的有效人声，请重录当前段。'],
        silence: ['voiceIdentity.errorSilence', '没有检测到声音，请检查麦克风后重试。'],
        severe_clipping: ['voiceIdentity.errorSevereClipping', '声音过大或失真，请稍微远离麦克风。'],
        incomplete_capture: ['voiceIdentity.errorIncompleteCapture', '录音没有完整采集，请重试。'],
        inconsistent_segments: ['voiceIdentity.errorInconsistentSegments', '几段声音差异较大，请按提示重新录入。'],
        voice_samples_inconsistent: ['voiceIdentity.errorVoiceSamplesInconsistent', '几段声音差异较大，请按提示重新录入。'],
        owner_verification_failed: ['voiceIdentity.errorOwnerVerificationFailed', '声纹验证未通过，请重录当前段。'],
        segment_in_progress: ['voiceIdentity.errorSegmentInProgress', '当前录音仍在检查，请稍后继续。'],
        stale_enrollment: ['voiceIdentity.errorStaleEnrollment', '本次录入已过期，请重新开始。'],
        model_unavailable: ['voiceIdentity.errorModelUnavailable', '声纹模型暂时不可用，请检查模型资源后重试。'],
        audio_processing_unavailable: ['voiceIdentity.errorAudioProcessingUnavailable', '麦克风音频处理暂时不可用，请重启麦克风后重试。'],
        secure_storage_unavailable: ['voiceIdentity.errorSecureStorageUnavailable', '安全存储不可用，无法保存声纹。'],
        feature_disabled: ['voiceIdentity.featureDisabled', '声纹功能当前已关闭，无法录入或开启声纹激活；已保存的声纹仍可删除。'],
        insufficient_enrollment_time: ['voiceIdentity.errorInsufficientTime', '剩余时间不足以完成下一段，请重新开始录入。']
    });

    const READINESS_HINT_FALLBACKS = Object.freeze({
        'voiceIdentity.setupBusy': '正在准备或检查，请稍候',
        'voiceIdentity.resourcesChecking': '录入资源尚未确认，请点击「检查资源」',
        'voiceIdentity.resourcesNeeded': '录入资源未就绪，请点击「检查资源」',
        'voiceIdentity.resourcesNeedRepair': '录入所需资源缺失或不可用，请点击「修复资源」',
        'voiceIdentity.inputTestRequired': '请先完成试录，再开始录入',
        'voiceIdentity.enrollmentReady': '试录与资源检查已通过，可以开始录入'
    });

    const state = {
        csrfToken: '',
        enrollmentId: null,
        enrollmentRemainingSeconds: null,
        enrollmentStatusAt: 0,
        nextSegmentIndex: 1,
        profileId: null,
        profileAvailable: false,
        profileRevision: null,
        requestedEnabled: false,
        effectiveEnabled: false,
        effectiveReason: 'no_profile',
        runtimeDisabled: false,
        mediaStream: null,
        audioContext: null,
        captureAbort: null,
        uploadAbort: null,
        statusAbort: null,
        startAbort: null,
        captureFinish: null,
        promptPaintAbort: null,
        captureReady: false,
        recording: false,
        saving: false,
        cancelPending: false,
        cancelReleaseWhenIdle: false,
        statusEpoch: 0,
        microphoneSetupGeneration: 0,
        statusRefreshSequence: 0,
        statusRefreshAppliedSequence: 0,
        filterPending: false,
        busy: false,
        initialized: false,
        closeStarted: false,
        closeCancellationPromise: null,
        closeCancellationEnrollmentId: null,
        unconfirmedCancelEnrollmentId: null,
        microphoneSetupEpoch: null,
        startSettled: null,
        voiceStatus: 'waiting',
        lastVoiceAt: 0,
        segmentIndex: 0,
        segmentPhase: 'idle',
        segmentAdvance: null,
        uiPhase: 'idle',
        // The final verification is returned only by the segment-4 upload
        // response. Keep the result in page state so the subsequent status
        // refresh and the finally block cannot discard it.
        completionResult: null,
        resultWasVisible: false,
        profileManageAutoOpenedForIssue: false,
        profileManageAutoOpenedForReenroll: false,
        routeRecoveryTask: null,
        initializationError: false,
        statusRefreshFallback: null,
        statusRefreshFallbackEpoch: 0,
        statusRefreshFallbackSequence: 0,
        statusRefreshFailureSequence: 0,
        statusRefreshRecoverySequence: 0,
        progressAnimationReady: false
    };

    const elements = {};
    let readiness = null;

    function translate(key, fallback, options) {
        if (typeof window.t === 'function') {
            const translated = window.t(key, options || {});
            if (typeof translated === 'string' && translated && translated !== key) {
                return translated;
            }
        }
        return fallback;
    }

    function cacheElements() {
        elements.statusDot = document.getElementById('voice-identity-status-dot');
        elements.profileStatus = document.getElementById('voice-identity-profile-status');
        elements.enrollment = document.getElementById('voice-identity-enrollment');
        elements.captureStatus = document.getElementById('voice-identity-capture-status');
        elements.stepCount = document.getElementById('voice-identity-step-count');
        elements.stepTitle = document.getElementById('voice-identity-step-title');
        elements.stepBody = document.getElementById('voice-identity-step-body');
        elements.eyebrow = document.getElementById('voice-identity-eyebrow');
        elements.actions = document.getElementById('voice-identity-actions');
        elements.result = document.getElementById('voice-identity-result');
        elements.resultTitle = document.getElementById('voice-identity-result-title');
        elements.matchPercent = document.getElementById('voice-identity-match-percent');
        elements.resultStatus = document.getElementById('voice-identity-result-status');
        elements.resultNext = document.getElementById('voice-identity-result-next');
        elements.resultClose = document.getElementById('voice-identity-result-close');
        elements.resultDone = document.getElementById('voice-identity-result-done');
        elements.prompt = document.getElementById('voice-identity-prompt');
        elements.progress = typeof document.querySelectorAll === 'function' ? Array.from(document.querySelectorAll('#voice-identity-progress span')) : [];
        elements.next = document.getElementById('voice-identity-next');
        elements.captureLabel = document.getElementById('voice-identity-capture-label');
        elements.voiceState = document.getElementById('voice-identity-voice-state');
        elements.timer = document.getElementById('voice-identity-timer');
        elements.message = document.getElementById('voice-identity-message');
        elements.retry = document.getElementById('voice-identity-retry');
        elements.start = document.getElementById('voice-identity-start');
        elements.startLabel = document.getElementById('voice-identity-start-label') || elements.start;
        elements.finish = document.getElementById('voice-identity-finish');
        elements.cancel = document.getElementById('voice-identity-cancel');
        elements.profileControls = document.getElementById('voice-identity-profile-controls');
        elements.wakeSection = document.getElementById('voice-identity-wake-section');
        elements.profileManage = document.getElementById('voice-identity-profile-manage');
        elements.profileActions = document.getElementById('voice-identity-profile-actions');
        elements.reenroll = document.getElementById('voice-identity-reenroll');
        elements.delete = document.getElementById('voice-identity-delete');
        elements.filter = document.getElementById('voice-identity-filter');
    }

    function upgradeFilterSwitch() {
        if (!elements.filter || !window.NekoUI || typeof window.NekoUI.createSwitch !== 'function') return;
        if (elements.filter.classList && elements.filter.classList.contains('nk-switch')) return;
        const oldInput = elements.filter;
        const wrapper = typeof oldInput.closest === 'function' ? oldInput.closest('label.switch') : null;
        const mountTarget = wrapper || oldInput;
        if (!mountTarget || !mountTarget.parentNode || typeof mountTarget.replaceWith !== 'function') return;
        const control = window.NekoUI.createSwitch({
            id: oldInput.id || 'voice-identity-filter',
            checked: oldInput.checked,
            disabled: oldInput.disabled
        });
        if (typeof oldInput.getAttribute === 'function' && typeof control.input.setAttribute === 'function') {
            for (const attr of ['aria-labelledby', 'aria-describedby', 'aria-label', 'data-i18n-aria']) {
                const value = oldInput.getAttribute(attr);
                if (value !== null) control.input.setAttribute(attr, value);
            }
        }
        mountTarget.replaceWith(control.element);
        elements.filter = control.input;
    }

    function triggerStepPawStamp(item) {
        if (!item || !item.classList || typeof item.getAnimations !== 'function') return;
        if (typeof window.matchMedia === 'function'
            && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
            return;
        }
        item.classList.toggle('is-paw-stamped', false);
        if (typeof item.offsetWidth === 'number') void item.offsetWidth;
        item.classList.add('is-paw-stamped');
        let running = [];
        try {
            running = item.getAnimations({ subtree: true }).filter(function (animation) {
                const effect = animation.effect;
                if (!effect || effect.target !== item) return false;
                const timing = typeof effect.getComputedTiming === 'function' ? effect.getComputedTiming() : null;
                return Boolean(timing && Number.isFinite(timing.endTime));
            });
        } catch (_) { running = []; }
        if (!running.length) {
            item.classList.toggle('is-paw-stamped', false);
            return;
        }
        Promise.all(running.map(function (animation) {
            return animation.finished.catch(function () {});
        })).then(function () {
            item.classList.toggle('is-paw-stamped', false);
        });
    }

    async function loadCsrfToken(signal) {
        const response = await fetch('/api/config/page_config', {
            cache: 'no-store',
            credentials: 'same-origin',
            signal
        });
        if (!response.ok) throw new Error('page_config_unavailable');
        const payload = await response.json();
        state.csrfToken = typeof payload.autostart_csrf_token === 'string'
            ? payload.autostart_csrf_token
            : '';
        if (!state.csrfToken) throw new Error('csrf_token_unavailable');
    }

    async function apiRequest(path, options) {
        const config = options || {};
        const method = String(config.method || 'GET').toUpperCase();
        const isMutation = method !== 'GET' && method !== 'HEAD' && method !== 'OPTIONS';

        async function sendOnce() {
            const headers = new Headers(config.headers || {});
            if (isMutation) headers.set('X-CSRF-Token', state.csrfToken);
            if (state.enrollmentId && !headers.has(SESSION_HEADER)) {
                headers.set(SESSION_HEADER, state.enrollmentId);
            }
            const response = await fetch(`${API_ROOT}${path}`, {
                credentials: 'same-origin',
                cache: 'no-store',
                ...config,
                headers
            });
            let payload = {};
            try {
                payload = await response.json();
            } catch (_) {
                payload = {};
            }
            return { response, payload };
        }

        let result = await sendOnce();
        if (
            isMutation
            && result.response.status === 403
            && result.payload.error_code === 'csrf_validation_failed'
        ) {
            await loadCsrfToken(config.signal);
            result = await sendOnce();
        }
        if (!result.response.ok) {
            const error = new Error(result.payload.error_code || 'request_failed');
            error.status = result.response.status;
            error.payload = result.payload;
            throw error;
        }
        return result.payload;
    }

    function firstBoolean(sources, names, fallback) {
        for (const source of sources) {
            if (!source || typeof source !== 'object') continue;
            for (const name of names) {
                if (typeof source[name] === 'boolean') return source[name];
            }
        }
        return fallback;
    }

    function firstString(sources, names, fallback) {
        for (const source of sources) {
            if (!source || typeof source !== 'object') continue;
            for (const name of names) {
                if (typeof source[name] === 'string' && source[name]) return source[name];
            }
        }
        return fallback;
    }

    function firstScalar(sources, names, fallback) {
        for (const source of sources) {
            if (!source || typeof source !== 'object') continue;
            for (const name of names) {
                if (typeof source[name] === 'string' || typeof source[name] === 'number') {
                    return source[name];
                }
            }
        }
        return fallback;
    }

    function applyStatus(payload) {
        const status = payload && typeof payload === 'object' ? payload : {};
        const enrollment = status.enrollment && typeof status.enrollment === 'object'
            ? status.enrollment
            : {};
        const profile = status.profile && typeof status.profile === 'object'
            ? status.profile
            : {};
        const filter = status.filter && typeof status.filter === 'object'
            ? status.filter
            : {};
        const enrollmentId = firstString(
            [status, enrollment],
            ['enrollment_id', 'id', 'session_id'],
            null
        );
        const enrollmentActive = firstBoolean(
            [status, enrollment],
            ['enrollment_active', 'active'],
            Boolean(enrollmentId)
        );
        if (enrollmentActive && enrollmentId) {
            state.enrollmentId = enrollmentId;
            const rawRemainingSeconds = firstScalar(
                [enrollment], ['remaining_seconds'], null
            );
            const remainingSeconds = Number(rawRemainingSeconds);
            state.enrollmentRemainingSeconds = rawRemainingSeconds !== null
                && Number.isFinite(remainingSeconds) ? remainingSeconds : null;
            state.enrollmentStatusAt = performance.now();
            state.profileId = firstString(
                [status, enrollment],
                ['profile_id'],
                state.profileId
            );
            const rawNextSegment = firstScalar(
                [enrollment, status], ['next_segment_index'], 1
            );
            const nextSegment = Number(rawNextSegment);
            state.nextSegmentIndex = Number.isInteger(nextSegment)
                && nextSegment >= 1 && nextSegment <= ENROLLMENT_SEGMENT_COUNT
                ? nextSegment : 1;
            if (state.segmentIndex === 0) state.segmentIndex = state.nextSegmentIndex;
        } else if (
            Object.prototype.hasOwnProperty.call(status, 'enrollment_active')
            || Object.prototype.hasOwnProperty.call(status, 'enrollment')
        ) {
            state.enrollmentId = null;
            state.enrollmentRemainingSeconds = null;
            state.nextSegmentIndex = 1;
            state.profileId = null;
            state.segmentIndex = 0;
            state.segmentPhase = 'idle';
            state.uiPhase = 'idle';
            state.voiceStatus = 'waiting';
            state.captureReady = false;
        }

        state.profileAvailable = firstBoolean(
            [status, profile],
            ['has_profile', 'profile_available', 'available'],
            state.profileAvailable
        );
        state.profileRevision = firstScalar(
            [status, profile],
            ['profile_generation'],
            state.profileRevision
        );
        state.requestedEnabled = firstBoolean(
            [status, filter],
            ['requested_enabled', 'enabled'],
            state.requestedEnabled
        );
        state.effectiveEnabled = firstBoolean(
            [status, filter],
            ['effective_enabled'],
            state.requestedEnabled && state.profileAvailable
        );
        state.effectiveReason = firstString(
            [status, filter],
            ['effective_reason', 'reason'],
            state.effectiveEnabled ? 'ready' : (state.profileAvailable ? 'disabled' : 'no_profile')
        );
        if (!state.profileAvailable) {
            state.effectiveEnabled = false;
        }
        if (typeof status.runtime_mode === 'string') {
            state.runtimeDisabled = status.runtime_mode === 'off';
        }
        render();
        startRouteRecoveryPolling();
    }

    function routeRecoveryNeeded() {
        return !state.runtimeDisabled
            && state.profileAvailable
            && !state.effectiveEnabled
            && ['runtime_degraded', 'unsupported_asr_route'].includes(
                state.effectiveReason,
            );
    }

    function startRouteRecoveryPolling() {
        if (!routeRecoveryNeeded() || state.closeStarted || state.cancelPending || state.routeRecoveryTask) return;
        const epoch = state.statusEpoch;
        const deadline = Date.now() + ROUTE_RECOVERY_TIMEOUT_MS;
        const pollTask = (async function () {
            while (Date.now() < deadline) {
                await new Promise(function (resolve) {
                    window.setTimeout(resolve, ROUTE_RECOVERY_POLL_INTERVAL_MS);
                });
                if (epoch !== state.statusEpoch || state.closeStarted || !routeRecoveryNeeded()) return;
                const status = await reconcileStatus({
                    timeoutMs: FINAL_STATUS_TIMEOUT_MS,
                });
                if (status && (state.effectiveEnabled || !routeRecoveryNeeded())) return;
            }
        }()).finally(function () {
            if (state.routeRecoveryTask !== pollTask) return;
            state.routeRecoveryTask = null;
            render();
            // A newer status could not claim the occupied slot. Hand it the
            // task only after retirement; the same epoch keeps its deadline.
            if (epoch !== state.statusEpoch) startRouteRecoveryPolling();
        });
        state.routeRecoveryTask = pollTask;
    }

    async function reconcileStatus(options) {
        const config = options || {};
        const requestEpoch = state.statusEpoch;
        const requestSequence = ++state.statusRefreshSequence;
        const statusController = typeof AbortController === 'function'
            ? new AbortController() : null;
        state.statusAbort = statusController;
        state.statusRefreshFallback = null;
        state.statusRefreshFailureSequence = 0;
        state.statusRefreshRecoverySequence = 0;
        let timeoutId = null;
        try {
            const request = apiRequest('/status', {
                method: 'GET',
                signal: statusController ? statusController.signal : undefined
            });
            const timeoutMs = Number(config.timeoutMs);
            const status = Number.isFinite(timeoutMs) && timeoutMs > 0
                ? await Promise.race([
                    request,
                    new Promise(function (_, reject) {
                        timeoutId = window.setTimeout(function () {
                            if (statusController) statusController.abort();
                            reject(new Error('status_timeout'));
                        }, timeoutMs);
                    })
                ])
                : await request;
            if (requestEpoch !== state.statusEpoch) return null;
            if (requestSequence === state.statusRefreshSequence) {
                if (requestSequence < state.statusRefreshAppliedSequence) return null;
                applyStatus(status);
                state.statusRefreshAppliedSequence = requestSequence;
                state.statusRefreshFallback = null;
                state.statusRefreshRecoverySequence = 0;
                return status;
            }
            if (state.statusRefreshFailureSequence === state.statusRefreshSequence) {
                if (state.statusRefreshRecoverySequence > 0
                    && requestSequence <= state.statusRefreshRecoverySequence) return null;
                if (state.statusRefreshFallback
                    && state.statusRefreshFallbackSequence > state.statusRefreshAppliedSequence) {
                    const fallback = state.statusRefreshFallback;
                    state.statusRefreshFallback = null;
                    state.statusRefreshRecoverySequence = state.statusRefreshFallbackSequence;
                    applyStatus(fallback);
                    state.statusRefreshAppliedSequence = state.statusRefreshRecoverySequence;
                    return fallback;
                }
                if (requestSequence <= state.statusRefreshAppliedSequence) return null;
                applyStatus(status);
                state.statusRefreshAppliedSequence = requestSequence;
                state.statusRefreshFallback = null;
                state.statusRefreshRecoverySequence = requestSequence;
                return status;
            }
            if (!state.statusRefreshFallback
                || requestSequence > state.statusRefreshFallbackSequence) {
                state.statusRefreshFallback = status;
                state.statusRefreshFallbackEpoch = requestEpoch;
                state.statusRefreshFallbackSequence = requestSequence;
            }
            return null;
        } catch (_) {
            if (requestEpoch !== state.statusEpoch
                || requestSequence !== state.statusRefreshSequence) return null;
            state.statusRefreshFailureSequence = requestSequence;
            if (state.statusRefreshFallbackEpoch === requestEpoch
                && state.statusRefreshFallback
                && state.statusRefreshFallbackSequence > state.statusRefreshAppliedSequence) {
                const fallback = state.statusRefreshFallback;
                state.statusRefreshFallback = null;
                state.statusRefreshRecoverySequence = state.statusRefreshFallbackSequence;
                applyStatus(fallback);
                state.statusRefreshAppliedSequence = state.statusRefreshRecoverySequence;
                return fallback;
            }
            return null;
        } finally {
            if (timeoutId !== null) window.clearTimeout(timeoutId);
            if (state.statusAbort === statusController) state.statusAbort = null;
        }
    }

    // 传函数，切语言时才能按新语言重译（出错常早于语言包到位）；清空时传 ''
    let messageSource = '';
    function messageText() {
        return (typeof messageSource === 'function' ? messageSource() : messageSource) || '';
    }

    function setMessage(message, isError) {
        messageSource = message;
        elements.message.textContent = messageText();
        elements.message.classList.toggle('error', Boolean(isError));
        if (typeof elements.message.setAttribute === 'function') {
            elements.message.setAttribute('role', isError ? 'alert' : 'status');
            elements.message.setAttribute('aria-live', isError ? 'assertive' : 'polite');
        }
        if (elements.retry) elements.retry.hidden = !isError || !state.initializationError;
    }

    function enrollmentErrorMessage(error) {
        const code = error && (error.message || error.code);
        if (code === 'preview_owner_active') return translate('voiceIdentity.errorStopMainMicrophone', '主会话麦克风仍在使用，请先关闭主会话麦克风，再重试此操作。');
        if (code === 'audio_contract_changed') return translate('voiceIdentity.inputChanged', '输入已变化，请重新试录并开始录入。');
        if (code === 'microphone_unavailable' || (error && ['NotFoundError', 'NotReadableError'].includes(error.name))) return translate('voiceIdentity.inputReason_microphone_unavailable', '麦克风已断开或不可用，请重新选择或连接设备。');
        if (error && error.name === 'NotAllowedError') return translate('voiceIdentity.inputReason_permission_denied', '麦克风权限被拒绝，请允许访问后重试。');
        if (code === 'input_test_required' || code === 'capture_owner_unavailable') return translate('voiceIdentity.inputTestRequired', '请先完成试录，再开始录入。');
        const configured = code && ENROLLMENT_ERROR_MESSAGES[code];
        if (configured) return translate(configured[0], configured[1]);
        if (['invalid_pcm', 'speech_too_short', 'silence', 'severe_clipping', 'audio_too_long', 'volume_too_low', 'no_speech_detected', 'incomplete_capture'].includes(code)) return translate('voiceIdentity.qualityCheckFailed', '声音质量未达标，请重录当前段。');
        if (code === 'media_devices_unavailable' || code === 'audio_worklet_unavailable' || (error && ['NotAllowedError', 'NotFoundError', 'NotReadableError'].includes(error.name))) return translate('voiceIdentity.microphoneDenied', '无法使用麦克风，请检查权限和设备。');
        if (code === 'page_config_unavailable' || code === 'csrf_token_unavailable' || code === 'status_unavailable' || code === 'initialization_failed') return translate('voiceIdentity.initializationFailed', '声纹录入初始化失败，请检查连接后重试。');
        if (code === 'profile_status_unavailable' || code === 'profile_not_confirmed' || code === 'request_failed' || (error && error.status >= 500)) return translate('voiceIdentity.saveFailed', '声纹保存未完成，请稍后重试。');
        if (code === 'crypto_unavailable') return translate('voiceIdentity.requestFailed', '操作失败，请稍后重试。');
        if (error && (error.status === 0 || !error.status)) return translate('voiceIdentity.backendUnavailable', '无法连接声纹服务，请检查网络后重试。');
        return translate('voiceIdentity.requestFailed', '操作失败，请稍后重试。');
    }

    function enrollmentVerification(payload) {
        const verification = payload && typeof payload.verification === 'object'
            ? payload.verification : null;
        if (!verification || typeof verification.passed !== 'boolean') return null;
        const rawScore = verification.match_percent;
        const matchPercent = rawScore == null || rawScore === '' ? NaN : Number(rawScore);
        return {
            passed: verification.passed,
            matchPercent: Number.isFinite(matchPercent) ? matchPercent : null,
        };
    }

    function verificationRetryMessage(verification) {
        const percent = verification && verification.matchPercent !== null
            ? verification.matchPercent : '--';
        return translate(
            'voiceIdentity.verificationRetry',
            `声纹验证未通过（最低匹配 ${percent}%），请保持自然语气重录当前段。`,
            { percent },
        );
    }

    function phaseLabel() {
        const labels = { idle: ['voiceIdentity.phaseIdle', '准备录入'], preparing: ['voiceIdentity.phasePreparing', '正在准备录音…'], recording: ['voiceIdentity.phaseRecording', '正在录音…'], checking: ['voiceIdentity.phaseChecking', '正在检查声音质量…'], ready: ['voiceIdentity.phaseSegmentReady', '本段已保存，可以继续下一段'], retry: ['voiceIdentity.phaseRetry', '请重录当前段'], finalizing: ['voiceIdentity.phaseFinalizing', '正在完成声纹保存…'], success: ['voiceIdentity.phaseSuccess', '声纹录入完成'] };
        const item = labels[state.uiPhase] || labels.idle;
        return translate(item[0], item[1]);
    }

    function reasonMessage() {
        if (state.runtimeDisabled) {
            return translate(
                'voiceIdentity.featureDisabled',
                '声纹功能当前已关闭，无法录入或开启声纹激活；已保存的声纹仍可删除。'
            );
        }
        if (!state.profileAvailable) {
            if (['disabled', 'no_profile'].includes(state.effectiveReason)) {
                return translate('voiceIdentity.profileMissing', '尚未录入 Owner 声纹');
            }
            const unavailableKey = EFFECTIVE_REASON_KEYS[state.effectiveReason]
                || 'voiceIdentity.reasonRuntimeDegraded';
            return translate(unavailableKey, '声纹暂时不可用，激活未就绪时不会上传待机音频');
        }
        if (state.effectiveEnabled) {
            return translate('voiceIdentity.profileReady', 'Owner 声纹已保存并启用');
        }
        if (!state.requestedEnabled || state.effectiveReason === 'disabled') {
            return translate('voiceIdentity.profileSavedDisabled', 'Owner 声纹已保存，过滤当前关闭');
        }
        const key = EFFECTIVE_REASON_KEYS[state.effectiveReason]
            || 'voiceIdentity.reasonRuntimeDegraded';
        return translate(key, '声纹暂时不可用，激活未就绪时不会上传待机音频');
    }

    function enrollmentCompleteMessage() {
        if (state.effectiveEnabled) {
            return translate(
                'voiceIdentity.enrollmentComplete',
                'Owner 声纹已保存并启用。'
            );
        }
        if (!state.requestedEnabled) {
            return translate(
                'voiceIdentity.profileSavedDisabled',
                'Owner 声纹已保存，过滤当前关闭'
            );
        }
        return reasonMessage();
    }

    function enrollmentNextStepMessage() {
        if (state.effectiveEnabled) {
            return translate(
                'voiceIdentity.verificationNextStepEnabled',
                '声纹激活已开启，请在主界面重新开启麦克风'
            );
        }
        if (!state.requestedEnabled) {
            return translate(
                'voiceIdentity.verificationNextStepDisabled',
                '声纹激活已关闭，可前往设置开启'
            );
        }
        return translate(
            'voiceIdentity.verificationNextStepPending',
            '新声纹已保存，处理完上方提示后即可生效；你也可以先查看设置或关闭此窗口。'
        );
    }

    function renderProfile() {
        const hasMessage = Boolean(
            elements.message
            && elements.message.textContent
            && elements.message.textContent.trim()
        );
        const enrollmentActive = !state.profileAvailable
            || state.busy || state.cancelPending || Boolean(state.enrollmentId);
        const enrollmentVisible = enrollmentActive || hasMessage
            || Boolean(state.completionResult);
        elements.enrollment.hidden = !enrollmentVisible;
        const enrollmentBusy = state.busy || state.cancelPending
            || Boolean(state.enrollmentId) || state.segmentIndex > 0;
        elements.profileControls.hidden = enrollmentBusy
            || (!state.profileAvailable && !state.requestedEnabled);
        if (elements.wakeSection) {
            elements.wakeSection.hidden = !state.profileAvailable || enrollmentBusy;
        }
        if (elements.profileManage) {
            elements.profileManage.hidden = !state.profileAvailable || enrollmentBusy;
        }
        elements.profileActions.hidden = !state.profileAvailable || enrollmentBusy;
        elements.statusDot.className = 'status-dot';
        if (state.effectiveEnabled) {
            elements.statusDot.classList.add('ready');
        } else if (state.profileAvailable) {
            elements.statusDot.classList.add('warning');
        }
        const nextProfileStatusText = reasonMessage();
        if (elements.profileStatus.textContent !== nextProfileStatusText) {
            const shouldAnimateStatus = state.initialized && Boolean(elements.profileStatus.textContent);
            elements.profileStatus.textContent = nextProfileStatusText;
            if (shouldAnimateStatus && elements.profileStatus.classList && typeof elements.profileStatus.offsetWidth === 'number') {
                elements.profileStatus.classList.toggle('is-swapping', false);
                void elements.profileStatus.offsetWidth;
                elements.profileStatus.classList.add('is-swapping');
            }
        }

        const pending = !state.initialized || state.busy
            || state.cancelPending || state.filterPending || Boolean(readiness && readiness.isPending());
        const enrollmentUnavailable = state.runtimeDisabled
            || state.effectiveReason === 'secure_storage_unavailable'
            || (!readiness && state.effectiveReason === 'model_unavailable');
        elements.start.hidden = state.busy || state.cancelPending
            || (state.profileAvailable && !state.enrollmentId);
        elements.start.disabled = pending || enrollmentUnavailable || Boolean(readiness && (state.enrollmentId ? readiness.canResume && !readiness.canResume() : !readiness.canStart()));
        elements.startLabel.textContent = state.enrollmentId
            ? translate('voiceIdentity.continueEnrollment', '继续录入')
            : translate('voiceIdentity.recordReference', '开始录制第 1 段', { index: 1 });
        elements.cancel.hidden = !state.cancelPending
            && !state.enrollmentId
            && !state.startSettled
            && !state.segmentIndex;
        elements.cancel.disabled = state.cancelPending;
        const canOpenInputForReenroll = Boolean(
            readiness && typeof readiness.canOpenInputSetup === 'function' && readiness.canOpenInputSetup()
        );
        const reenrollCanStartNow = Boolean(!readiness || readiness.canStart());
        elements.reenroll.disabled = pending || enrollmentUnavailable || (!reenrollCanStartNow && !canOpenInputForReenroll);
        const resourceSummaryEl = document.getElementById('voice-identity-resource-summary');
        const visibleResourceSummaryText = (resourceSummaryEl && !resourceSummaryEl.hidden)
            ? String(resourceSummaryEl.textContent || '').trim()
            : '';
        for (const [id, hidden, blocked] of [
            ['voice-identity-start-hint', elements.start.hidden, elements.start.disabled],
            ['voice-identity-reenroll-hint', elements.profileActions.hidden, elements.reenroll.disabled || !reenrollCanStartNow]
        ]) {
            const hint = document.getElementById(id);
            if (!hint) continue;
            hint.hidden = hidden;
            let text = '';
            if (state.initializationError) text = translate('voiceIdentity.setupConnectionFailed', '连接失败，请点击「重试连接」');
            else if (enrollmentUnavailable) text = state.runtimeDisabled
                ? reasonMessage() : enrollmentErrorMessage(new Error(state.effectiveReason));
            else if (pending) text = translate('voiceIdentity.setupBusy', '正在准备或检查，请稍候。');
            else if (state.enrollmentId) text = blocked
                ? translate('voiceIdentity.inputChanged', '输入设置已更改；如正在录入，请取消后重新试录。')
                : '';
            else if (readiness && readiness.startHintKey) {
                const key = readiness.startHintKey();
                text = translate(key, READINESS_HINT_FALLBACKS[key] || '');
            }
            if (hint.textContent !== text) {
                hint.textContent = text;
                if (window.NekoUI && typeof window.NekoUI.highlightActionRefs === 'function') {
                    window.NekoUI.highlightActionRefs(hint);
                }
            }
            hint.classList.toggle('is-ready', !blocked);
            // 若正下方资源卡已展示完全相同的资源提示语，视觉上隐藏此处重复行，但保留 textContent 供 aria-describedby 与读屏读取。
            const isDuplicateOfResourceSummary = Boolean(
                !hidden
                && text
                && visibleResourceSummaryText
                && text.trim() === visibleResourceSummaryText
            );
            hint.classList.toggle('is-duplicate-hint', isDuplicateOfResourceSummary);
        }
        const resourceCard = document.getElementById('voice-identity-resource-card');
        const readinessGuiding = Boolean(
            resourceCard
            && typeof resourceCard.getAttribute === 'function'
            && resourceCard.getAttribute('data-next-action')
            && resourceCard.getAttribute('data-next-action') !== 'none'
        );
        const guideStart = !readinessGuiding && !elements.start.hidden && !elements.start.disabled;
        if (elements.start.classList) {
            elements.start.classList.toggle('nk-nudge', guideStart);
        }
        const guideReenroll = !readinessGuiding && !elements.profileActions.hidden && !elements.reenroll.disabled
            && Boolean(readiness && typeof readiness.isReenrollReady === 'function' && readiness.isReenrollReady());
        if (elements.profileManage) {
            const profileNeedsReenrollIssue = state.profileAvailable && !enrollmentBusy
                && ['profile_incompatible', 'audio_contract_mismatch'].includes(state.effectiveReason);
            if (guideReenroll && !state.profileManageAutoOpenedForReenroll) {
                elements.profileManage.open = true;
                state.profileManageAutoOpenedForReenroll = true;
            } else if (!guideReenroll) {
                state.profileManageAutoOpenedForReenroll = false;
            }
            if (profileNeedsReenrollIssue && !state.profileManageAutoOpenedForIssue) {
                elements.profileManage.open = true;
                state.profileManageAutoOpenedForIssue = true;
            } else if (!profileNeedsReenrollIssue) {
                state.profileManageAutoOpenedForIssue = false;
            }
        }
        if (elements.reenroll.classList) {
            elements.reenroll.classList.toggle('nk-btn--primary', guideReenroll);
            elements.reenroll.classList.toggle('nk-btn--secondary', !guideReenroll);
            elements.reenroll.classList.toggle('is-guided-action', guideReenroll);
            elements.reenroll.classList.toggle('nk-nudge', guideReenroll);
        }
        elements.delete.disabled = pending;
        if (!state.filterPending) elements.filter.checked = state.requestedEnabled;
        elements.filter.disabled = pending
            || (state.runtimeDisabled && !state.requestedEnabled);
        if (elements.retry) {
            elements.retry.hidden = !state.initializationError || state.busy;
            elements.retry.disabled = state.busy;
            if (elements.retry.classList) {
                const guideRetry = !elements.retry.hidden && !elements.retry.disabled;
                elements.retry.classList.toggle('is-guided-action', guideRetry);
                elements.retry.classList.toggle('nk-btn--primary', guideRetry);
                elements.retry.classList.toggle('nk-btn--secondary', !guideRetry);
                elements.retry.classList.toggle('nk-nudge', guideRetry);
                if (guideRetry) {
                    for (const otherId of ['voice-identity-prepare', 'voice-identity-repair', 'voice-identity-input-settings', 'voice-identity-test', 'voice-identity-download']) {
                        const otherBtn = document.getElementById(otherId);
                        if (!otherBtn || !otherBtn.classList) continue;
                        otherBtn.classList.toggle('nk-nudge', false);
                        otherBtn.classList.toggle('is-guided-action', false);
                        if (otherId !== 'voice-identity-test') {
                            otherBtn.classList.toggle('nk-btn--primary', false);
                            otherBtn.classList.toggle('nk-btn--secondary', true);
                        }
                    }
                }
            }
        }
    }

    function fixedPrompts() {
        const prompts = [];
        for (let index = 1; index <= ENROLLMENT_SEGMENT_COUNT; index += 1) {
            prompts.push(translate(
                `voiceIdentity.readingPrompt${index}`,
                ['今天我想和你分享一件趣事。', '窗外的光线正在慢慢变化。', '今天也用自然的声音聊天。', '我正在用自己平时的声音说话。'][index - 1],
            ));
        }
        return prompts;
    }

    function syncEnrollmentCardPosition(resultVisible) {
        const card = elements.enrollment;
        const parent = card && card.parentNode;
        if (!card || !parent) return;
        const profileCard = elements.profileControls;
        const activeEl = document.activeElement;
        const restoreFocus = !resultVisible && !card.hidden && activeEl && activeEl !== document.body
            && typeof card.contains === 'function' && card.contains(activeEl)
            && !activeEl.hidden && !activeEl.disabled && typeof activeEl.focus === 'function'
            ? activeEl
            : null;
        if (resultVisible) {
            if (profileCard && profileCard.parentNode === parent
                && card.nextElementSibling !== profileCard
                && typeof parent.insertBefore === 'function') {
                parent.insertBefore(card, profileCard);
            }
            return;
        }
        if (parent.lastElementChild !== card && typeof parent.appendChild === 'function') {
            parent.appendChild(card);
            if (restoreFocus) {
                restoreFocus.focus({ preventScroll: true });
            }
        }
    }

    // A single decorative wave follows the visible panel, including the saved-profile view.
    let sky;
    let resonance;
    function initResonance(wave) {
        const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
        const svg = wave.querySelector('svg');
        const effects = new Set();
        const canAnimate = () => !reduced.matches && !document.hidden && !state.cancelPending;
        function resetTilt() {
            for (const key of ['--rx', '--ry', '--zoom']) wave.style.removeProperty(key);
        }
        function clearEffects() {
            resetTilt();
            for (const animation of effects) animation.cancel();
        }
        wave.addEventListener('pointerenter', event => {
            if (event.pointerType === 'mouse' && canAnimate() && !state.recording) sky.pulseWave();
        });
        wave.addEventListener('pointermove', event => {
            if (event.pointerType !== 'mouse' || !canAnimate()) return;
            const rect = wave.getBoundingClientRect();
            wave.style.setProperty('--rx', (0.5 - (event.clientY - rect.top) / rect.height) * 14 + 'deg');
            wave.style.setProperty('--ry', ((event.clientX - rect.left) / rect.width - 0.5) * 18 + 'deg');
            wave.style.setProperty('--zoom', '1.05');
        });
        wave.addEventListener('pointerleave', resetTilt);
        document.addEventListener('visibilitychange', clearEffects);
        reduced.addEventListener('change', () => {
            clearEffects();
            syncRecording();
        });

        // Keep the current orbit phase when the microphone starts or stops.
        function syncRecording() {
            wave.classList.toggle('is-recording', state.recording);
            for (const light of svg.querySelectorAll('.resonance-light')) {
                for (const animation of light.getAnimations()) {
                    animation.updatePlaybackRate(state.recording ? 3 : 1);
                }
            }
        }
        function center(node, ratio = .5) {
            const rect = node.getBoundingClientRect();
            return { x: rect.left + rect.width / 2, y: rect.top + rect.height * ratio };
        }
        function playEffect(el, frames, duration, delay = 0) {
            document.body.append(el);
            const motion = el.animate(frames, { duration, delay, easing: 'ease-out', fill: 'both' });
            effects.add(motion);
            motion.onfinish = motion.oncancel = () => {
                effects.delete(motion);
                el.remove();
            };
        }
        function spark(point, size, frames, duration, delay = 0, ring = false) {
            const el = document.createElement('span');
            el.className = ring ? 'resonance-spark is-ring' : 'resonance-spark';
            el.setAttribute('aria-hidden', 'true');
            Object.assign(el.style, {
                left: point.x - size / 2 + 'px', top: point.y - size / 2 + 'px',
                width: size + 'px', height: size + 'px'
            });
            playEffect(el, frames, duration, delay);
        }
        function pulse(origin, delay) {
            spark(origin, 90, [{ scale: .25, opacity: .85 }, { scale: 2, opacity: 0 }], 560, delay, true);
        }
        function segmentDone(item) {
            if (!canAnimate() || !svg.getClientRects().length) return;
            const origin = center(svg, .445);
            const target = center(item);
            pulse(origin, 0);
            spark(origin, 18, [
                { transform: 'scale(.4)', opacity: 0 },
                { transform: `translate(${(target.x - origin.x) * .35 + 24}px, ${(target.y - origin.y) * .55}px)`, opacity: 1 },
                { transform: `translate(${target.x - origin.x}px, ${target.y - origin.y}px) scale(.5)`, opacity: 0 }
            ], 540);
        }
        // Capture positions before the result card replaces the recording layout.
        function finish() {
            if (!canAnimate() || !svg.getClientRects().length) return;
            const origin = center(svg, .445);
            const rect = svg.getBoundingClientRect();
            const bars = svg.cloneNode(true);
            bars.removeAttribute('id');
            for (const light of bars.querySelectorAll('.resonance-light')) light.remove();
            bars.classList.add('resonance-finish');
            Object.assign(bars.style, { left: rect.left + 'px', top: rect.top + 'px', width: rect.width + 'px' });
            playEffect(bars, [{ scale: 1 }, { scale: 0 }], 300);
            for (const star of svg.querySelectorAll('.resonance-star')) {
                const start = center(star);
                spark(start, 18, [{ transform: 'none' }, {
                    transform: `translate(${origin.x - start.x}px, ${origin.y - start.y}px)`
                }], 300);
            }
            spark(origin, 54, [{ scale: 0 }, { scale: 1.15, opacity: 1 }, { scale: .7, opacity: 0 }], 480, 250);
            pulse(origin, 300);
            return origin;
        }
        function leaveIntro() {
            const intro = elements.stepTitle.parentElement;
            if (!canAnimate() || !intro.getClientRects().length) return;
            const rect = intro.getBoundingClientRect();
            const copy = intro.cloneNode(true);
            copy.querySelector('h2').removeAttribute('id');
            copy.setAttribute('aria-hidden', 'true');
            copy.inert = true;
            copy.classList.add('is-leaving');
            Object.assign(copy.style, { left: rect.left + 'px', top: rect.top + 'px', width: rect.width + 'px' });
            playEffect(copy, [{ opacity: 1 }, { opacity: 0, translate: '0 -12px' }], 200);
        }
        return { syncRecording, segmentDone, finish, clearEffects, leaveIntro };
    }
    function initSky() {
        if (!window.createVoiceSky) return;
        sky = window.createVoiceSky();
        elements.wave = document.querySelector('.identity-wave');
        elements.rest = document.querySelector('.identity-rest');
        resonance = initResonance(elements.wave);
        elements.enrollment.addEventListener('click', event => {
            if (event.target.closest('button:not(:disabled)')) sky.pulseWave();
        });
    }

    function renderEnrollment() {
        const resultVisible = Boolean(
            state.completionResult && state.completionResult.passed
        );
        const origin = resonance && resultVisible && !state.resultWasVisible && resonance.finish();
        syncEnrollmentCardPosition(resultVisible);
        if (sky) {
            if (elements.enrollment.hidden) {
                if (elements.wave.parentNode !== elements.rest) elements.rest.append(elements.wave);
            } else if (elements.wave.parentNode !== elements.enrollment) {
                elements.enrollment.insertBefore(elements.wave, elements.captureStatus);
            }
            if (!state.recording) elements.wave.style.removeProperty('--voice-level');
            if (elements.wave.classList.contains('is-recording') !== state.recording) resonance.syncRecording();
            if (state.cancelPending || (!resultVisible && state.resultWasVisible)) resonance.clearEffects();
        }
        const active = state.segmentIndex > 0 || resultVisible;
        const captureVisible = !resultVisible && active
            && ['preparing', 'recording', 'checking', 'finalizing'].includes(state.uiPhase);
        if (elements.result) elements.result.hidden = !resultVisible;
        if (elements.eyebrow) elements.eyebrow.hidden = true;
        if (elements.actions) elements.actions.hidden = resultVisible;
        if (elements.stepTitle) elements.stepTitle.hidden = resultVisible;
        if (elements.stepBody) elements.stepBody.hidden = true;
        if (elements.resultTitle && resultVisible) {
            elements.resultTitle.textContent = translate(
                'voiceIdentity.verificationResultTitle',
                '声纹验证通过',
            );
        }
        if (elements.matchPercent) {
            const matchPercent = resultVisible ? state.completionResult.matchPercent : null;
            const hasScore = Number.isFinite(matchPercent);
            elements.matchPercent.hidden = !hasScore;
            elements.matchPercent.textContent = hasScore ? `${matchPercent}%` : '';
        }
        if (elements.resultStatus && resultVisible) {
            elements.resultStatus.textContent = state.requestedEnabled && !state.effectiveEnabled
                ? reasonMessage()
                : translate('voiceIdentity.verificationSavedStatus', '你的声纹已保存');
        }
        if (elements.resultNext && resultVisible) {
            const nextStepText = enrollmentNextStepMessage();
            if (elements.resultNext.textContent !== nextStepText) {
                elements.resultNext.textContent = nextStepText;
                if (window.NekoUI && typeof window.NekoUI.highlightActionRefs === 'function') {
                    window.NekoUI.highlightActionRefs(elements.resultNext);
                }
            }
        }
        const closeIsPrimary = Boolean(state.effectiveEnabled);
        if (elements.resultClose && elements.resultClose.classList) {
            elements.resultClose.classList.toggle('nk-btn--primary', closeIsPrimary);
            elements.resultClose.classList.toggle('nk-btn--secondary', !closeIsPrimary);
        }
        if (elements.resultDone && elements.resultDone.classList) {
            elements.resultDone.classList.toggle('nk-btn--primary', !closeIsPrimary);
            elements.resultDone.classList.toggle('nk-btn--secondary', closeIsPrimary);
        }
        if (resultVisible && !state.resultWasVisible) {
            if (elements.profileManage) {
                elements.profileManage.open = false;
            }
            const scroller = typeof document.querySelector === 'function'
                ? document.querySelector('.voice-identity-shell > .container-content')
                : null;
            const reduced = typeof window.matchMedia === 'function'
                && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
            if (scroller && typeof scroller.scrollTo === 'function') {
                scroller.scrollTo({ top: 0, behavior: reduced ? 'auto' : 'smooth' });
            }
            const focusTarget = closeIsPrimary ? elements.resultClose : elements.resultDone;
            if (focusTarget && typeof focusTarget.focus === 'function') {
                const activeEl = document.activeElement;
                const focusSafe = !activeEl || activeEl === document.body
                    || (elements.enrollment && typeof elements.enrollment.contains === 'function' && elements.enrollment.contains(activeEl));
                if (focusSafe) {
                    focusTarget.focus({ preventScroll: true });
                }
            }
        }
        state.resultWasVisible = resultVisible;
        elements.captureStatus.hidden = !captureVisible;
        elements.captureStatus.classList.toggle('preparing', state.uiPhase === 'preparing');
        elements.captureStatus.classList.toggle('saving', state.saving);
        elements.captureStatus.classList.toggle('voice-detected', state.voiceStatus === 'detected');
        elements.captureStatus.classList.toggle('voice-quiet', state.voiceStatus === 'quiet');
        elements.captureStatus.classList.toggle('voice-waiting', state.voiceStatus === 'waiting');
        elements.captureLabel.textContent = phaseLabel();
        if (elements.voiceState) {
            const voiceStatusKeys = { detected: ['voiceIdentity.voiceDetected', '检测到声音'], quiet: ['voiceIdentity.voiceQuiet', '声音偏小，请靠近麦克风'], waiting: ['voiceIdentity.voiceWaiting', '等待说话'] };
            const configured = voiceStatusKeys[state.voiceStatus] || voiceStatusKeys.waiting;
            elements.voiceState.textContent = state.saving ? '' : translate(configured[0], configured[1]);
        }
        if (elements.finish) {
            elements.finish.hidden = resultVisible || !state.recording;
            // Keep the action clickable during capture so an early click can
            // explain the minimum speech requirement instead of looking inert.
            elements.finish.disabled = !state.recording;
            elements.finish.textContent = translate('voiceIdentity.finish', '说完了');
        }
        if (elements.next) {
            const nextVisible = !resultVisible
                && (state.segmentPhase === 'ready' || state.segmentPhase === 'retry');
            elements.next.hidden = !nextVisible;
            elements.next.disabled = !nextVisible;
            const nextIndex = state.segmentIndex + 1;
            elements.next.textContent = state.segmentPhase === 'retry'
                ? translate('voiceIdentity.retrySegment', '重录本段')
                : nextIndex === ENROLLMENT_SEGMENT_COUNT
                    ? translate('voiceIdentity.recordVerification', '开始录制验证音频')
                    : translate('voiceIdentity.recordReference', '开始录制第 ' + nextIndex + ' 段', { index: nextIndex });
        }
        // While waiting for Next the prompt already shows the upcoming
        // sentence, so the count and progress follow the upcoming segment too.
        const displayedSegment = state.segmentPhase === 'ready'
            ? Math.min(ENROLLMENT_SEGMENT_COUNT, state.segmentIndex + 1)
            : state.segmentIndex;
        if (resonance && state.segmentIndex > 0 && !elements.stepCount.textContent && !resultVisible) {
            resonance.leaveIntro();
        }
        if (elements.stepCount) {
            const fallback = '第 ' + displayedSegment + ' / ' + ENROLLMENT_SEGMENT_COUNT + ' 段';
            elements.stepCount.textContent = resultVisible ? '' : active
                ? translate('voiceIdentity.stepCount', fallback, { current: displayedSegment, total: ENROLLMENT_SEGMENT_COUNT })
                : '';
        }
        if (elements.progress) elements.progress.forEach((item, index) => {
            const wasCompleted = Boolean(item.classList && item.classList.contains('completed'));
            const completed = resultVisible || (active && index < displayedSegment - 1);
            const current = !resultVisible && active && index === displayedSegment - 1;
            item.classList.toggle('active', completed || current);
            item.classList.toggle('completed', completed);
            item.classList.toggle('current', current);
            if (!completed && item.classList) {
                item.classList.toggle('is-paw-stamped', false);
            } else if (!wasCompleted && completed && state.progressAnimationReady && !state.cancelPending) {
                triggerStepPawStamp(item);
                if (resonance && state.segmentPhase === 'ready' && !resultVisible) resonance.segmentDone(item);
            }
            if (typeof item.setAttribute === 'function') {
                item.setAttribute('aria-current', current ? 'step' : 'false');
                const progressKey = completed
                    ? 'voiceIdentity.segmentCompleted'
                    : current ? 'voiceIdentity.segmentCurrent' : 'voiceIdentity.segmentPending';
                const progressFallback = completed
                    ? `Segment ${index + 1} completed`
                    : current ? `Segment ${index + 1} current` : `Segment ${index + 1} pending`;
                item.setAttribute('aria-label', translate(progressKey, progressFallback, { index: index + 1 }));
            }
            item.textContent = completed ? '' : String(index + 1);
        });
        if (elements.stepTitle) elements.stepTitle.textContent = active ? translate('voiceIdentity.readingPromptLabel', '朗读提示语') : translate('voiceIdentity.stageTitle', '让她认识你的声音');
        if (elements.stepBody) elements.stepBody.textContent = translate('voiceIdentity.activeRecordingBody', '请按平时的音量和语速朗读下面的完整句子。');
        if (elements.prompt) {
            let promptIndex = 0;
            if (!resultVisible && active) {
                promptIndex = state.segmentPhase === 'ready'
                    ? Math.min(ENROLLMENT_SEGMENT_COUNT, state.segmentIndex + 1)
                    : state.segmentIndex;
            } else if (!resultVisible && !state.profileAvailable) {
                // Let the user read the first line before starting capture.
                promptIndex = 1;
            }
            const prompt = promptIndex > 0 ? fixedPrompts()[promptIndex - 1] : '';
            // The prompt is a live region; rewriting identical text would make
            // screen readers re-announce it on every voice-activity change.
            if (elements.prompt.textContent !== (prompt || '')) {
                elements.prompt.textContent = prompt || '';
                if (prompt && elements.prompt.classList && typeof elements.prompt.offsetWidth === 'number') {
                    elements.prompt.classList.toggle('is-swapping', false);
                    void elements.prompt.offsetWidth;
                    elements.prompt.classList.add('is-swapping');
                }
            }
            elements.prompt.hidden = !prompt;
        }
        if (origin) {
            const badge = elements.result.querySelector('.verification-success-icon');
            const rect = badge.getBoundingClientRect();
            // Start where the two stars met, even when the result reflows the page.
            const shift = origin.y - rect.top - rect.height / 2;
            badge.style.setProperty('--verification-rise', Math.max(-300, Math.min(300, shift)) + 'px');
        }
    }

    function render() {
        if (readiness) readiness.controls();
        renderProfile();
        renderEnrollment();
    }

    async function ensureMicrophone() {
        const setupEpoch = state.statusEpoch;
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            throw new Error('media_devices_unavailable');
        }
        if (state.mediaStream && window.nekoMicrophoneInput && !window.nekoMicrophoneInput.liveTrack(state.mediaStream)) {
            stopMicrophone('microphone_unavailable');
        }
        const setupGeneration = state.microphoneSetupGeneration;
        const isStale = function () {
            return setupEpoch !== state.statusEpoch || setupGeneration !== state.microphoneSetupGeneration || state.cancelPending || state.closeStarted;
        };
        if (!state.mediaStream) {
            let selectedMicrophoneId = null;
            try { selectedMicrophoneId = localStorage.getItem('neko_selected_microphone'); } catch (_) {}
            const constraints = {
                noiseSuppression: false,
                echoCancellation: true,
                autoGainControl: false,
                channelCount: 1
            };
            const selectedConstraints = selectedMicrophoneId
                ? { ...constraints, deviceId: { exact: selectedMicrophoneId } } : constraints;
            if (window.nekoMicrophoneInput) {
                const info = await window.nekoMicrophoneInput.open(navigator.mediaDevices, selectedMicrophoneId, () => !isStale());
                state.mediaStream = info.stream;
                if (readiness) readiness.receivedStream(info);
                if (info.track && typeof info.track.addEventListener === 'function') info.track.addEventListener('ended', function () {
                    if (state.mediaStream !== info.stream) return;
                    stopMicrophone('microphone_unavailable');
                    if (readiness) readiness.deviceLost();
                }, { once: true });
            } else try {
                const stream = await navigator.mediaDevices.getUserMedia({ audio: selectedConstraints, video: false });
                if (isStale()) {
                    stream.getTracks().forEach(function (track) { track.stop(); });
                    throw new Error('capture_cancelled');
                }
                state.mediaStream = stream;
            } catch (error) {
                if (!selectedMicrophoneId || !['NotFoundError', 'NotReadableError', 'OverconstrainedError'].includes(error && error.name)) throw error;
                const stream = await navigator.mediaDevices.getUserMedia({ audio: constraints, video: false });
                if (isStale()) {
                    stream.getTracks().forEach(function (track) { track.stop(); });
                    throw new Error('capture_cancelled');
                }
                state.mediaStream = stream;
            }
        } else {
            state.mediaStream.getTracks().forEach(function (track) {
                track.enabled = true;
            });
        }
        if (!state.audioContext) {
            const AudioContextClass = window.AudioContext || window.webkitAudioContext;
            if (!AudioContextClass || typeof AudioWorkletNode !== 'function') {
                throw new Error('audio_worklet_unavailable');
            }
            // Some browsers cannot honor the requested rate. The worklet
            // receives the actual context rate and resamples to the 48 kHz
            // enrollment contract before upload, so do not block enrollment
            // on a browser-specific context choice.
            const context = new AudioContextClass({ sampleRate: TARGET_SAMPLE_RATE });
            state.audioContext = context;
            try {
                await context.audioWorklet.addModule(
                    `/static/audio-processor.js?v=${AUDIO_PROCESSOR_CACHE_VERSION}`
                );
                if (isStale()) throw new Error('capture_cancelled');
            } catch (error) {
                if (state.audioContext === context) {
                    state.audioContext = null;
                    await context.close();
                }
                throw error;
            }
        }
    }

    function asPcm16(data) {
        if (data instanceof Int16Array) return data;
        if (data instanceof ArrayBuffer) return new Int16Array(data);
        if (data && data.buffer instanceof ArrayBuffer) {
            return new Int16Array(data.buffer, data.byteOffset || 0, data.byteLength / 2);
        }
        return new Int16Array(data || 0);
    }

    function updateVoiceActivity(chunk) {
        if (!chunk || !chunk.length) return false;
        const previousStatus = state.voiceStatus;
        let sumSquares = 0;
        for (let index = 0; index < chunk.length; index += 1) {
            const sample = chunk[index] / 32768;
            sumSquares += sample * sample;
        }
        const rms = Math.sqrt(sumSquares / chunk.length);
        if (readiness) readiness.updateMeter(rms);
        if (sky) elements.wave.style.setProperty('--voice-level', String(.42 + Math.min(1, rms * 8)));
        const active = rms >= ACTIVE_FRAME_RMS;
        const now = performance.now();
        if (active) {
            state.voiceStatus = 'detected';
            state.lastVoiceAt = now;
        } else if (rms > ACTIVE_FRAME_RMS * 0.25) {
            state.voiceStatus = 'quiet';
            // Quiet speech is still audio; only genuine silence may fall back
            // to "waiting", or the live region flickers between the two.
            state.lastVoiceAt = now;
        }
        if (state.voiceStatus !== previousStatus) renderEnrollment();
        return active;
    }

    function waitForPromptPaint() {
        return new Promise(function (resolve) {
            let settled = false;
            let timeoutId = null;
            const finish = function () {
                if (settled) return;
                settled = true;
                if (timeoutId !== null) window.clearTimeout(timeoutId);
                if (state.promptPaintAbort === finish) state.promptPaintAbort = null;
                resolve();
            };
            state.promptPaintAbort = finish;
            timeoutId = window.setTimeout(finish, PROMPT_PAINT_TIMEOUT_MS);
            if (typeof window.requestAnimationFrame === 'function') {
                window.requestAnimationFrame(finish);
            } else {
                window.setTimeout(finish, 0);
            }
        });
    }

    async function capturePcm16(maxRecordingMs = MAX_RECORDING_MS) {
        if (!Number.isFinite(maxRecordingMs) || maxRecordingMs <= 0) {
            throw new Error('invalid_recording_duration');
        }
        const captureEpoch = state.statusEpoch;
        await ensureMicrophone();
        if (captureEpoch !== state.statusEpoch || state.cancelPending || state.closeStarted) {
            throw new Error('capture_cancelled');
        }
        const context = state.audioContext;
        const source = context.createMediaStreamSource(state.mediaStream);
        const processor = new AudioWorkletNode(context, 'audio-processor', {
            numberOfInputs: 1,
            numberOfOutputs: 1,
            outputChannelCount: [1],
            processorOptions: {
                originalSampleRate: context.sampleRate,
                targetSampleRate: TARGET_SAMPLE_RATE
            }
        });
        let inputGain = null;
        const mute = context.createGain();
        const chunks = [];
        let capturedSamples = 0;
        state.captureReady = false;
        let startedAt = null;
        let finishCapture = null;
        let flushTimeoutId = null;
        const requiredSamples = TARGET_SAMPLE_RATE * maxRecordingMs / 1000;
        const minimumSamples = TARGET_SAMPLE_RATE * Math.min(
            maxRecordingMs,
            MINIMUM_RECORDING_MS,
        ) / 1000;
        inputGain = context.createGain();
        let gainDb = 0;
        try {
            const savedGainDb = Number(localStorage.getItem('neko_mic_gain_db'));
            if (Number.isFinite(savedGainDb) && savedGainDb >= -5 && savedGainDb <= 25) gainDb = savedGainDb;
        } catch (_) {}
        const dbToLinear = window.appUtils && typeof window.appUtils.dbToLinear === 'function'
            ? window.appUtils.dbToLinear
            : value => Math.pow(10, value / 20);
        inputGain.gain.value = dbToLinear(gainDb);
        mute.gain.value = 0;
        source.connect(inputGain);
        inputGain.connect(processor);
        processor.connect(mute);
        mute.connect(context.destination);
        await context.resume();
        if (captureEpoch !== state.statusEpoch || state.cancelPending || state.closeStarted) {
            processor.disconnect();
            inputGain.disconnect();
            source.disconnect();
            mute.disconnect();
            throw new Error('capture_cancelled');
        }

        startedAt = performance.now();
        state.voiceStatus = 'waiting';
        state.lastVoiceAt = startedAt;
        const timer = window.setInterval(function () {
            const now = performance.now();
            const elapsed = Math.min(maxRecordingMs, now - startedAt);
            elements.timer.textContent = translate(
                'voiceIdentity.recordingSeconds',
                `${(elapsed / 1000).toFixed(1)} 秒`,
                { seconds: (elapsed / 1000).toFixed(1) }
            );
            if (now - state.lastVoiceAt >= SILENCE_HINT_MS && state.voiceStatus !== 'waiting') {
                state.voiceStatus = 'waiting';
                renderEnrollment();
            }
            if (elapsed >= maxRecordingMs && capturedSamples >= requiredSamples && finishCapture) finishCapture();
        }, 100);
        try {
            await new Promise(function (resolve, reject) {
                let settled = false;
                let flushing = false;
                const captureTimeoutId = window.setTimeout(function () {
                    if (finishCapture) finishCapture(new Error('incomplete_capture'));
                }, maxRecordingMs + CAPTURE_TIMEOUT_GRACE_MS);
                const settle = function (error) {
                    if (settled) return;
                    settled = true;
                    window.clearTimeout(captureTimeoutId);
                    if (flushTimeoutId !== null) window.clearTimeout(flushTimeoutId);
                    if (error) reject(error);
                    else resolve();
                };
                finishCapture = function (error) {
                    if (settled) return;
                    if (error) {
                        settle(error);
                        return;
                    }
                    if (flushing) return;
                    flushing = true;
                    try {
                        processor.port.postMessage({ type: 'flush' });
                    } catch (_) {
                        settle(new Error('incomplete_capture'));
                        return;
                    }
                    flushTimeoutId = window.setTimeout(function () {
                        settle(new Error('incomplete_capture'));
                    }, FLUSH_TIMEOUT_MS);
                };
                state.captureAbort = function (error) {
                    settle(error || new Error('capture_cancelled'));
                };
                state.captureFinish = finishCapture;
                processor.port.onmessage = function (event) {
                    const data = event.data;
                    if (data && data.type === 'flush_complete') {
                        const tail = asPcm16(data.pcmData);
                        if (tail.length) {
                            chunks.push(tail);
                            capturedSamples += tail.length;
                            updateVoiceActivity(tail);
                            state.captureReady = capturedSamples >= minimumSamples;
                        }
                        settle();
                        return;
                    }
                    const chunk = asPcm16(data);
                    if (chunk.length === 0) return;
                    chunks.push(chunk);
                    capturedSamples += chunk.length;
                    updateVoiceActivity(chunk);
                    state.captureReady = capturedSamples >= minimumSamples;
                    if (capturedSamples >= requiredSamples && finishCapture) finishCapture();
                };
            });
            if (capturedSamples <= 0) throw new Error('incomplete_capture');
            if (capturedSamples < minimumSamples) throw new Error('speech_too_short');
            const alignedSamples = Math.floor(
                Math.min(capturedSamples, requiredSamples) / RUNTIME_CHUNK_SAMPLES
            ) * RUNTIME_CHUNK_SAMPLES;
            if (alignedSamples < minimumSamples) throw new Error('speech_too_short');
            // Keep the fixed model input shape while allowing a short natural
            // utterance. The backend validates the real speech portion.
            const pcm = new Int16Array(requiredSamples);
            let offset = 0;
            for (const chunk of chunks) {
                const count = Math.min(chunk.length, pcm.length - offset);
                if (count <= 0) break;
                pcm.set(chunk.subarray(0, count), offset);
                offset += count;
            }
            return pcm.buffer;
        } finally {
            chunks.forEach(function (chunk) { chunk.fill(0); });
            state.captureReady = false;
            state.voiceStatus = 'waiting';
            state.lastVoiceAt = 0;
            state.captureAbort = null;
            state.captureFinish = null;
            window.clearInterval(timer);
            if (flushTimeoutId !== null) window.clearTimeout(flushTimeoutId);
            processor.port.onmessage = null;
            try { processor.port.postMessage({ type: 'shutdown' }); } catch (_) {}
            try { if (typeof processor.port.close === 'function') processor.port.close(); } catch (_) {}
            processor.disconnect();
            inputGain.disconnect();
            source.disconnect();
            mute.disconnect();
            elements.timer.textContent = '';
            pauseMicrophone();
        }

    }

    function stopMicrophone(reason) {
        state.microphoneSetupGeneration += 1;
        const startAbort = state.startAbort;
        state.startAbort = null;
        if (startAbort) {
            try { startAbort.abort(); } catch (_) {}
        }
        const uploadAbort = state.uploadAbort;
        state.uploadAbort = null;
        if (uploadAbort) {
            try { uploadAbort.abort(); } catch (_) {}
        }
        const abort = state.captureAbort;
        state.captureAbort = null;
        if (abort) abort(new Error(reason || 'capture_cancelled'));
        const promptPaintAbort = state.promptPaintAbort;
        state.promptPaintAbort = null;
        if (promptPaintAbort) promptPaintAbort();
        if (state.mediaStream) {
            state.mediaStream.getTracks().forEach(function (track) {
                track.stop();
            });
            state.mediaStream = null;
        }
        if (state.audioContext) {
            const context = state.audioContext;
            state.audioContext = null;
            Promise.resolve(context.close()).catch(function () {});
        }
    }

    function pauseMicrophone() {
        if (!state.mediaStream) return;
        state.mediaStream.getTracks().forEach(function (track) {
            track.enabled = false;
        });
    }

    function createProfileId() {
        if (window.crypto && typeof window.crypto.randomUUID === 'function') {
            return window.crypto.randomUUID();
        }
        if (!window.crypto || typeof window.crypto.getRandomValues !== 'function') {
            throw new Error('crypto_unavailable');
        }
        const bytes = new Uint8Array(16);
        window.crypto.getRandomValues(bytes);
        bytes[6] = (bytes[6] & 0x0f) | 0x40;
        bytes[8] = (bytes[8] & 0x3f) | 0x80;
        const hex = Array.from(bytes, function (value) {
            return value.toString(16).padStart(2, '0');
        }).join('');
        return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
    }

    async function cancelSession(options) {
        const config = options || {};
        const enrollmentId = state.enrollmentId;
        if (!enrollmentId) return;
        const headers = new Headers({
            'X-CSRF-Token': state.csrfToken,
            [SESSION_HEADER]: enrollmentId
        });
        if (config.keepalive) {
            state.enrollmentId = null;
            state.profileId = null;
            const cancellation = fetch(`${API_ROOT}/enrollment/cancel`, {
                method: 'POST',
                headers,
                credentials: 'same-origin',
                keepalive: true
            }).catch(function () {});
            state.closeCancellationPromise = cancellation;
            state.closeCancellationEnrollmentId = enrollmentId;
            cancellation.then(function () {
                if (state.closeCancellationPromise === cancellation) {
                    state.closeCancellationPromise = null;
                    state.closeCancellationEnrollmentId = null;
                }
            });
            return;
        }
        const timeoutMs = Number(config.timeoutMs);
        const cancelController = Number.isFinite(timeoutMs) && timeoutMs > 0
            && typeof AbortController === 'function' ? new AbortController() : null;
        const timeoutId = cancelController
            ? window.setTimeout(function () { cancelController.abort(); }, timeoutMs) : null;
        let payload;
        try {
            payload = await apiRequest('/enrollment/cancel', {
                method: 'POST',
                headers,
                signal: cancelController ? cancelController.signal : undefined
            });
        } catch (error) {
            // Without a response the server may still apply this cancellation
            // later; remember it so the next start cancels the session first.
            if (!error || error.status === undefined) {
                state.unconfirmedCancelEnrollmentId = enrollmentId;
            }
            throw error;
        } finally {
            if (timeoutId !== null) window.clearTimeout(timeoutId);
        }
        if (state.unconfirmedCancelEnrollmentId === enrollmentId) {
            state.unconfirmedCancelEnrollmentId = null;
        }
        state.enrollmentId = null;
        state.profileId = null;
        state.nextSegmentIndex = 1;
        applyStatus(payload);
    }

    async function waitForCloseCancellation(promise) {
        if (!promise) return true;
        let timeoutId = null;
        const timeout = new Promise(function (resolve) {
            timeoutId = window.setTimeout(function () { resolve(false); }, CANCEL_STATUS_TIMEOUT_MS);
        });
        try {
            const completed = await Promise.race([
                promise.then(function () { return true; }, function () { return true; }),
                timeout
            ]);
            return completed;
        } finally {
            if (timeoutId !== null) window.clearTimeout(timeoutId);
        }
    }

    function requireCaptureTime(durationMs) {
        if (!Number.isFinite(state.enrollmentRemainingSeconds)) return;
        const remainingMs = state.enrollmentRemainingSeconds * 1000
            - (performance.now() - state.enrollmentStatusAt);
        if (remainingMs <= durationMs + ENROLLMENT_PROCESSING_MARGIN_MS) throw new Error('insufficient_enrollment_time');
    }

    function enrollmentRemainingMs() {
        if (!Number.isFinite(state.enrollmentRemainingSeconds)
            || !Number.isFinite(state.enrollmentStatusAt)) return null;
        return state.enrollmentRemainingSeconds * 1000
            - (performance.now() - state.enrollmentStatusAt);
    }

    async function waitForSegmentAdvance() {
        const remainingMs = enrollmentRemainingMs();
        const enrollmentId = state.enrollmentId;
        let leaseTimer = null;
        let advance;
        const result = await new Promise(function (resolve) {
            let settled = false;
            const settle = function (value) {
                if (settled) return;
                settled = true;
                resolve(value);
            };
            advance = function (value) {
                settle(value === true ? 'advance' : 'cancel');
            };
            state.segmentAdvance = advance;
            if (remainingMs !== null) {
                leaseTimer = window.setTimeout(function () {
                    if (state.segmentAdvance === advance) state.segmentAdvance = null;
                    state.segmentPhase = 'checking';
                    state.uiPhase = 'checking';
                    render();
                    settle('expired');
                }, Math.max(0, Math.ceil(remainingMs)));
            }
        });
        if (leaseTimer !== null) window.clearTimeout(leaseTimer);
        if (state.segmentAdvance === advance) state.segmentAdvance = null;
        if (result !== 'expired') return result === 'advance';

        const reconciled = await reconcileStatus({ timeoutMs: CANCEL_STATUS_TIMEOUT_MS });
        if (!state.cancelPending && !state.closeStarted
            && state.enrollmentId && state.enrollmentId === enrollmentId) {
            try {
                await cancelSession({ silent: true, timeoutMs: CANCEL_STATUS_TIMEOUT_MS });
            } catch (_) {}
        }
        if (!state.cancelPending && !state.closeStarted) {
            setMessage(() => enrollmentErrorMessage(new Error('stale_enrollment')), true);
        }
        return false;
    }

    async function startEnrollment() {
        if (state.busy || state.filterPending || state.cancelPending) return;
        if (readiness && state.enrollmentId && readiness.canResume && !readiness.canResume()) { readiness.contractChanged(); return; }
        if (readiness && !state.enrollmentId && !readiness.canStart()) { readiness.requireTest(); return; }
        state.statusEpoch += 1;
        const operationEpoch = state.statusEpoch;
        const isStale = function () {
            return operationEpoch !== state.statusEpoch || state.cancelPending || state.closeStarted;
        };
        let startSettled = null;
        let settleStart = null;
        let segmentRequestPending = false;
        let finalSegmentCommitted = false;
        let finalVerification = null;
        let preserveActiveSession = false;
        let ownedMediaStream = null;
        let ownedAudioContext = null;
        const stopOwnedMicrophone = function () {
            if (!ownedMediaStream && !ownedAudioContext) {
                if (!isStale()) stopMicrophone();
                return;
            }
            if (state.mediaStream !== ownedMediaStream || state.audioContext !== ownedAudioContext) return;
            stopMicrophone();
        };
        const profileWasAvailable = state.profileAvailable;
        const profileRevisionBefore = state.profileRevision;
        // A new enrollment invalidates any result from the previous page
        // lifetime. The score is intentionally not read from /status.
        if (readiness && typeof readiness.clearReenrollIntent === 'function') {
            readiness.clearReenrollIntent();
        }
        state.completionResult = null;
        state.busy = true;
        state.segmentIndex = state.nextSegmentIndex;
        state.segmentPhase = 'preparing';
        state.uiPhase = 'preparing';
        setMessage('');
        render();
        try {
            // Marks the initial permission/setup wait so Cancel can release the
            // page immediately, also when resuming an existing server session.
            state.microphoneSetupEpoch = operationEpoch;
            try {
                await ensureMicrophone();
            } finally {
                if (state.microphoneSetupEpoch === operationEpoch) state.microphoneSetupEpoch = null;
            }
            ownedMediaStream = state.mediaStream;
            ownedAudioContext = state.audioContext;
            if (isStale()) return;
            if (readiness && state.enrollmentId && readiness.canResume && !readiness.canResume()) throw new Error('audio_contract_changed');
            if (readiness && !state.enrollmentId && !readiness.canStart()) throw new Error('input_test_required');
            startSettled = new Promise(function (resolve) { settleStart = resolve; });
            state.startSettled = startSettled;
            const startController = typeof AbortController === 'function'
                ? new AbortController() : null;
            state.startAbort = startController;
            // A restore or a timed-out Cancel may release the page while a
            // cancellation for the old session is still unresolved. Starting
            // now would resume that session and let the late cancellation
            // delete it, so cancel it explicitly first and let
            // /enrollment/start create a new session.
            const unsettledCloseEnrollmentId = (state.closeCancellationPromise
                ? state.closeCancellationEnrollmentId : null)
                || state.unconfirmedCancelEnrollmentId;
            if (unsettledCloseEnrollmentId) {
                const preflightTimeoutId = startController
                    ? window.setTimeout(function () { startController.abort(); }, CANCEL_REQUEST_TIMEOUT_MS)
                    : null;
                try {
                    await apiRequest('/enrollment/cancel', {
                        method: 'POST',
                        headers: { [SESSION_HEADER]: unsettledCloseEnrollmentId },
                        signal: startController ? startController.signal : undefined
                    });
                } finally {
                    if (preflightTimeoutId !== null) window.clearTimeout(preflightTimeoutId);
                }
                if (state.unconfirmedCancelEnrollmentId === unsettledCloseEnrollmentId) {
                    state.unconfirmedCancelEnrollmentId = null;
                }
                // The old session is gone; forget it locally so a Cancel
                // during the replacement start cannot target the old ID and
                // then adopt (and keep) the new server session.
                if (state.enrollmentId === unsettledCloseEnrollmentId) {
                    state.enrollmentId = null;
                    state.profileId = null;
                    state.nextSegmentIndex = 1;
                }
                if (isStale()) return;
            }
            let started;
            try {
                if (readiness && !state.enrollmentId && !readiness.canStart()) throw new Error('input_test_required');
                const previewContract = readiness && !state.enrollmentId ? readiness.audioContract() : null;
                started = await apiRequest('/enrollment/start', {
                    method: 'POST',
                    ...(previewContract ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ preview_audio_contract: previewContract }) } : {}),
                    signal: startController ? startController.signal : undefined
                });
            } catch (error) {
                if (operationEpoch !== state.statusEpoch) throw error;
                const canonical = await reconcileStatus({
                    timeoutMs: isStale()
                        ? CANCEL_STATUS_TIMEOUT_MS : undefined
                });
                if (!canonical || !state.enrollmentId) throw error;
                started = canonical;
            }
            finally {
                if (state.startAbort === startController) state.startAbort = null;
                if (settleStart) settleStart();
                if (state.startSettled === startSettled) state.startSettled = null;
            }
            applyStatus(started);
            state.enrollmentId = firstString([started, started.enrollment], ['enrollment_id', 'id', 'session_id'], state.enrollmentId);
            state.profileId = firstString([started, started.enrollment], ['profile_id'], state.profileId || createProfileId());
            if (!state.enrollmentId) throw new Error('enrollment_id_missing');
            if (isStale()) {
                try {
                    await cancelSession(state.closeStarted
                        ? { keepalive: true, silent: true }
                        : { silent: true, timeoutMs: CANCEL_REQUEST_TIMEOUT_MS });
                } catch (_) {}
                return;
            }
            const serverNextSegment = Number(firstScalar(
                [started, started.enrollment], ['next_segment_index'], 1
            ));
            let segment = Number.isInteger(serverNextSegment)
                && serverNextSegment >= 1 && serverNextSegment <= ENROLLMENT_SEGMENT_COUNT
                ? serverNextSegment : 1;
            segmentLoop: while (segment <= ENROLLMENT_SEGMENT_COUNT) {
                state.segmentIndex = segment;
                let segmentAccepted = false;
                // Set after segment_in_progress: another submission of this
                // segment may have been accepted while the user waited, and the
                // service answers an already-accepted index with plain success
                // without using the new audio, so adopt its progress first.
                let recheckServerProgress = false;
                while (!segmentAccepted) {
                    const recordingDurationMs = segment === ENROLLMENT_SEGMENT_COUNT
                        ? VERIFICATION_RECORDING_MS : REFERENCE_RECORDING_MS;
                    if (segment > 1 || recheckServerProgress) {
                        const refreshed = await reconcileStatus();
                        if (!refreshed && !state.enrollmentId) throw new Error('status_unavailable');
                        if (isStale()) return;
                        if (recheckServerProgress && refreshed && state.enrollmentId
                            && state.nextSegmentIndex > segment) {
                            recheckServerProgress = false;
                            segment = state.nextSegmentIndex - 1;
                            state.segmentIndex = segment;
                            setMessage('');
                            segmentAccepted = true;
                            continue;
                        }
                        recheckServerProgress = false;
                    }
                    if (isStale()) return;
                    if (!state.enrollmentId || (
                        Number.isFinite(state.enrollmentRemainingSeconds)
                        && state.enrollmentRemainingSeconds <= 0
                    )) {
                        throw new Error('stale_enrollment');
                    }
                    requireCaptureTime(recordingDurationMs);
                    state.segmentPhase = 'preparing'; state.uiPhase = 'preparing';
                    state.recording = false;
                    state.saving = false;
                    render();
                    await ensureMicrophone();
                    ownedMediaStream = state.mediaStream;
                    ownedAudioContext = state.audioContext;
                    if (isStale()) return;
                    await waitForPromptPaint();
                    if (isStale()) return;
                    requireCaptureTime(recordingDurationMs);
                    state.captureReady = false;
                    state.segmentPhase = 'recording'; state.uiPhase = 'recording';
                    state.recording = true;
                    render();
                    let pcm16;
                    try {
                        try { pcm16 = await capturePcm16(recordingDurationMs); }
                        finally { state.recording = false; }
                    } catch (error) {
                        if (isStale()) return;
                        const retryable = ['incomplete_capture', 'speech_too_short'].includes(error && error.message);
                        if (!retryable || !state.enrollmentId) throw error;
                        state.saving = false;
                        state.segmentPhase = 'retry'; state.uiPhase = 'retry';
                        setMessage(() => enrollmentErrorMessage(error), true);
                        render();
                        const proceed = await waitForSegmentAdvance();
                        if (!proceed || isStale()) return;
                        continue;
                    }
                    if (isStale()) {
                        new Uint8Array(pcm16).fill(0);
                        return;
                    }
                    state.segmentPhase = 'checking'; state.uiPhase = 'checking';
                    state.saving = true;
                    render();
                    segmentRequestPending = true;
                    try {
                        let payload;
                        const uploadController = typeof AbortController === 'function'
                            ? new AbortController() : null;
                        state.uploadAbort = uploadController;
                        try {
                            payload = await apiRequest('/enrollment/segment', {
                                method: 'PUT',
                                body: pcm16,
                                signal: uploadController ? uploadController.signal : undefined,
                                headers: { 'Content-Type': 'audio/pcm;format=pcm_s16le;rate=48000;channels=1', [AUDIO_CONTRACT_HEADER]: AUDIO_CONTRACT_ID, [SESSION_HEADER]: state.enrollmentId, [PROFILE_HEADER]: state.profileId, [SEGMENT_HEADER]: String(segment) }
                            });
                        } finally {
                            if (state.uploadAbort === uploadController) state.uploadAbort = null;
                            new Uint8Array(pcm16).fill(0);
                        }
                        segmentRequestPending = false;
                        if (isStale()) return;
                        applyStatus(payload);
                        const verification = segment === ENROLLMENT_SEGMENT_COUNT
                            ? enrollmentVerification(payload) : null;
                        if (verification && !verification.passed) {
                            const nextSegment = Number(
                                payload && payload.enrollment && payload.enrollment.next_segment_index,
                            );
                            state.saving = false;
                            state.segmentPhase = 'retry'; state.uiPhase = 'retry';
                            if (nextSegment === 1) {
                                state.segmentIndex = 1;
                                setMessage(() => translate(
                                    'voiceIdentity.errorInconsistentSegments',
                                    '参考录音需要重新开始，请从第 1 段录入。',
                                ), true);
                            } else {
                                setMessage(() => verificationRetryMessage(verification), true);
                            }
                            render();
                            const proceed = await waitForSegmentAdvance();
                            if (!proceed || isStale()) return;
                            if (nextSegment === 1) {
                                segment = 1;
                                state.segmentIndex = 1;
                                continue segmentLoop;
                            }
                            continue;
                        }
                        if (segment === ENROLLMENT_SEGMENT_COUNT && verification && verification.passed) {
                            // Keep the transient response before the following
                            // status refresh, which deliberately omits it.
                            finalVerification = verification;
                        }
                        setMessage('');
                        segmentAccepted = true;
                        if (segment === ENROLLMENT_SEGMENT_COUNT && state.profileAvailable) {
                            finalSegmentCommitted = true;
                        }
                    } catch (error) {
                        if (isStale()) return;
                        const retryable = ['invalid_pcm', 'speech_too_short', 'silence', 'severe_clipping', 'audio_too_long', 'volume_too_low', 'no_speech_detected', 'segment_in_progress'].includes(error && error.message);
                        if (!retryable && state.enrollmentId) preserveActiveSession = true;
                        let canonical = error && error.payload && typeof error.payload === 'object'
                            ? error.payload : null;
                        if (canonical && canonical.enrollment) applyStatus(canonical);
                        const segmentInProgress = error && error.message === 'segment_in_progress';
                        if ((!retryable || segmentInProgress) && (!canonical || !canonical.enrollment)) {
                            canonical = await reconcileStatus();
                            if (isStale()) return;
                        }
                        if (canonical && state.enrollmentId) {
                            if (!retryable) preserveActiveSession = true;
                            const canonicalNext = Number(firstScalar(
                                [canonical.enrollment, canonical], ['next_segment_index'], null
                            ));
                            if (Number.isInteger(canonicalNext)
                                && canonicalNext >= 1 && canonicalNext <= ENROLLMENT_SEGMENT_COUNT
                                && canonicalNext !== segment) {
                                if (canonicalNext === 1 && segment === 3) {
                                    state.saving = false;
                                    state.segmentIndex = 1;
                                    state.segmentPhase = 'retry'; state.uiPhase = 'retry';
                                    setMessage(() => enrollmentErrorMessage(error), true);
                                    render();
                                    const proceed = await waitForSegmentAdvance();
                                    if (!proceed || isStale()) return;
                                    segment = 1;
                                    continue segmentLoop;
                                }
                                segment = canonicalNext - 1;
                                segmentAccepted = true;
                                continue;
                            }
                        }
                        if (!retryable || !state.enrollmentId) throw error;
                        segmentRequestPending = false;
                        state.saving = false;
                        state.segmentPhase = 'retry'; state.uiPhase = 'retry';
                        setMessage(() => enrollmentErrorMessage(error), true);
                        render();
                        const proceed = await waitForSegmentAdvance();
                        if (!proceed || isStale()) return;
                        recheckServerProgress = segmentInProgress;
                    }
                }
                state.saving = false;
                if (segment < ENROLLMENT_SEGMENT_COUNT) {
                    state.segmentPhase = 'ready'; state.uiPhase = 'ready';
                    render();
                    if (window.__voiceIdentityTestAutoAdvance && elements.next) window.setTimeout(function () { elements.next.emit('click'); }, 0);
                    const proceed = await waitForSegmentAdvance();
                    if (!proceed || isStale()) return;
                }
                segment += 1;
            }
            state.segmentPhase = 'finalizing'; state.uiPhase = 'finalizing';
            state.saving = true;
            render();
            const finalizedStatus = await reconcileStatus({ timeoutMs: FINAL_STATUS_TIMEOUT_MS });
            const finalProfileConfirmed = state.profileAvailable && (
                finalizedStatus
                || finalSegmentCommitted
            );
            if (!finalProfileConfirmed) throw new Error('profile_not_confirmed');
            if (profileWasAvailable && (
                profileRevisionBefore === null
                || state.profileRevision === null
                || state.profileRevision === profileRevisionBefore
            )) {
                throw new Error('profile_replacement_not_confirmed');
            }
            state.enrollmentId = null;
            state.profileId = null;
            state.completionResult = finalVerification || { passed: true, matchPercent: null };
            state.uiPhase = 'success';
            setMessage(() => enrollmentCompleteMessage(), false);
        } catch (error) {
            stopOwnedMicrophone();
            if (isStale()) return;
            if (readiness && error && error.message === 'audio_contract_changed') readiness.contractChanged();
            const reconciled = await reconcileStatus({ timeoutMs: FINAL_STATUS_TIMEOUT_MS });
            const replacementConfirmed = segmentRequestPending || finalSegmentCommitted;
            const profileCommitConfirmed = replacementConfirmed
                && (reconciled || finalSegmentCommitted)
                && state.profileAvailable
                && (!profileWasAvailable || (profileRevisionBefore !== null && state.profileRevision !== null && state.profileRevision !== profileRevisionBefore));
            if (profileCommitConfirmed) {
                state.enrollmentId = null;
                state.profileId = null;
                // A transport error can happen after the profile commit. In
                // that path finalVerification is absent, so never invent a
                // score from the ordinary status response.
                state.completionResult = finalVerification || { passed: true, matchPercent: null };
                setMessage(() => enrollmentCompleteMessage(), false);
            } else if (preserveActiveSession && state.enrollmentId) {
                setMessage(() => enrollmentErrorMessage(error), true);
            } else {
                try { await cancelSession({ timeoutMs: CANCEL_REQUEST_TIMEOUT_MS }); } catch (_) {}
                const microphoneError = error && (error.name === 'NotAllowedError' || error.name === 'NotFoundError' || error.name === 'NotReadableError' || error.message === 'audio_worklet_unavailable' || error.message === 'media_devices_unavailable');
                if (!isStale()) setMessage(() => microphoneError ? translate('voiceIdentity.microphoneDenied', '无法使用麦克风，请检查权限和设备。') : enrollmentErrorMessage(error), true);
            }
        } finally {
            stopOwnedMicrophone();
            if (settleStart && state.startSettled === startSettled) { state.startSettled = null; settleStart(); }
            if (operationEpoch !== state.statusEpoch && !state.cancelPending && !state.closeStarted) return;
            if (state.segmentAdvance) { state.segmentAdvance(false); state.segmentAdvance = null; }
            state.recording = false; state.saving = false; state.segmentPhase = 'idle'; state.uiPhase = 'idle'; state.segmentIndex = 0; state.voiceStatus = 'waiting'; state.busy = false;
            if (state.cancelReleaseWhenIdle) {
                state.cancelReleaseWhenIdle = false;
                state.cancelPending = false;
            }
            render();
        }
    }

    async function cancelEnrollment(options) {
        const config = options || {};
        const pendingStart = state.startSettled;
        const waitingForMicrophone = !pendingStart && state.busy && (
            !state.enrollmentId || state.microphoneSetupEpoch === state.statusEpoch
        );
        state.statusEpoch += 1;
        state.completionResult = null;
        state.cancelPending = true;
        if (state.statusAbort) state.statusAbort.abort();
        if (state.segmentAdvance) { state.segmentAdvance(false); state.segmentAdvance = null; }
        stopMicrophone('capture_cancelled');
        render();
        try {
            if (pendingStart) {
                let timeoutId = null;
                const waitLimit = new Promise(function (resolve) {
                    timeoutId = window.setTimeout(resolve, WINDOW_CLOSE_START_WAIT_MS);
                });
                await Promise.race([pendingStart, waitLimit]);
                if (timeoutId !== null) window.clearTimeout(timeoutId);
            }
            // A stalled explicit cancellation must not keep every control
            // disabled; keepalive cancellation is fire-and-forget already.
            const sessionConfig = config.keepalive
                ? config : { ...config, timeoutMs: CANCEL_REQUEST_TIMEOUT_MS };
            await cancelSession(sessionConfig);
            if (!config.keepalive && !state.enrollmentId && pendingStart) {
                const reconciled = await reconcileStatus({ timeoutMs: CANCEL_STATUS_TIMEOUT_MS });
                if (reconciled && state.enrollmentId) await cancelSession(sessionConfig);
            }
            if (!config.silent) setMessage('');
        } catch (_) {
            if (!config.keepalive) {
                const reconciled = await reconcileStatus({ timeoutMs: CANCEL_STATUS_TIMEOUT_MS });
                if (!config.silent && (!reconciled || state.enrollmentId)) {
                    setMessage(
                        () => translate('voiceIdentity.requestFailed', '操作失败，请稍后重试。'),
                        true
                    );
                }
            }
        } finally {
            if (waitingForMicrophone && !state.enrollmentId) {
                state.busy = false;
                state.cancelPending = false;
                state.cancelReleaseWhenIdle = false;
                state.recording = false;
                state.saving = false;
                state.segmentPhase = 'idle';
                state.uiPhase = 'idle';
                state.segmentIndex = 0;
                state.voiceStatus = 'waiting';
            } else if (!state.busy) state.cancelPending = false;
            else state.cancelReleaseWhenIdle = true;
            render();
        }
    }

    async function deleteProfile() {
        if (state.busy || state.filterPending) return;
        state.statusEpoch += 1;
        state.busy = true;
        setMessage('');
        render();
        try {
            const message = translate(
                'voiceIdentity.deleteConfirm',
                '删除后需要重新录入才能使用声纹过滤。'
            );
            let confirmed = false;
            if (typeof window.showConfirm === 'function') {
                confirmed = await window.showConfirm(
                    message,
                    translate('voiceIdentity.delete', '删除声纹'),
                    { danger: true }
                );
            } else if (typeof window.confirm === 'function') {
                confirmed = window.confirm(message);
            }
            if (!confirmed) return;
            state.completionResult = null;
            const payload = await apiRequest('/profile', { method: 'DELETE' });
            applyStatus(payload);
            if (state.profileAvailable) await reconcileStatus();
        } catch (_) {
            const reconciled = await reconcileStatus();
            if (!reconciled || state.profileAvailable) {
                setMessage(
                    () => translate('voiceIdentity.requestFailed', '操作失败，请稍后重试。'),
                    true
                );
            }
        } finally {
            state.busy = false;
            render();
        }
    }

    async function updateFilter() {
        if (state.filterPending || state.busy) return;
        state.statusEpoch += 1;
        const desired = elements.filter.checked;
        const isFactorySwitch = Boolean(elements.filter.classList && elements.filter.classList.contains('nk-switch'));
        const flashTarget = isFactorySwitch ? elements.filter : (elements.filter.nextElementSibling || null);
        if (desired && !isFactorySwitch && flashTarget && window.NekoUI && typeof window.NekoUI.flash === 'function') {
            window.NekoUI.flash(flashTarget);
        }
        state.filterPending = true;
        setMessage('');
        render();
        try {
            const payload = await apiRequest('/filter', {
                method: 'PUT',
                body: JSON.stringify({ enabled: desired }),
                headers: { 'Content-Type': 'application/json' }
            });
            applyStatus(payload);
        } catch (_) {
            const reconciled = await reconcileStatus();
            if (!reconciled || state.requestedEnabled !== desired) {
                elements.filter.checked = state.requestedEnabled;
                if (!state.requestedEnabled && flashTarget
                    && window.NekoUI && typeof window.NekoUI.cancelFlash === 'function') {
                    window.NekoUI.cancelFlash(flashTarget);
                }
                setMessage(
                    () => translate('voiceIdentity.requestFailed', '操作失败，请稍后重试。'),
                    true
                );
            }
        } finally {
            state.filterPending = false;
            render();
        }
    }

    function bindEvents() {
        elements.start.addEventListener('click', startEnrollment);
        elements.reenroll.addEventListener('click', function () {
            if (readiness && !state.enrollmentId && !readiness.canStart()) {
                if (typeof readiness.openInputSetup === 'function' && readiness.openInputSetup({ forReenroll: true })) {
                    return;
                }
            }
            return startEnrollment();
        });
        if (elements.next) elements.next.addEventListener('click', function () {
            if ((state.segmentPhase === 'ready' || state.segmentPhase === 'retry') && state.segmentAdvance) state.segmentAdvance(true);
        });
        elements.finish.addEventListener('click', function () {
            if (!state.recording || !state.captureFinish) return;
            if (!state.captureReady) {
                setMessage(() => translate(
                    'voiceIdentity.finishTooSoon',
                    '录音尚未满 1.5 秒，请继续录制。',
                ), false);
                renderEnrollment();
                return;
            }
            state.captureFinish();
        });
        elements.cancel.addEventListener('click', function () {
            cancelEnrollment().catch(function () {});
        });
        elements.delete.addEventListener('click', deleteProfile);
        elements.filter.addEventListener('change', updateFilter);
        if (elements.resultDone) {
            elements.resultDone.addEventListener('click', function () {
                state.completionResult = null;
                setMessage('');
                render();
                const scroller = typeof document.querySelector === 'function'
                    ? document.querySelector('.voice-identity-shell > .container-content')
                    : null;
                const reduced = typeof window.matchMedia === 'function'
                    && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
                if (scroller && typeof scroller.scrollTo === 'function') {
                    scroller.scrollTo({ top: 0, behavior: reduced ? 'auto' : 'smooth' });
                }
                if (elements.filter && !elements.filter.disabled && typeof elements.filter.focus === 'function') {
                    elements.filter.focus({ preventScroll: true });
                } else if (elements.profileManage && !elements.profileManage.hidden && typeof elements.profileManage.querySelector === 'function') {
                    const manageSummary = elements.profileManage.querySelector('summary');
                    if (manageSummary && typeof manageSummary.focus === 'function') {
                        manageSummary.focus({ preventScroll: true });
                    }
                }
            });
        }
        if (elements.resultClose) {
            elements.resultClose.addEventListener('click', function () {
                const headerClose = typeof document.querySelector === 'function'
                    ? document.querySelector('[data-neko-window-control="close"]')
                    : null;
                if (headerClose && typeof headerClose.click === 'function') {
                    headerClose.click();
                } else if (typeof window.close === 'function') {
                    window.close();
                }
            });
        }
        if (elements.retry) elements.retry.addEventListener('click', retryConnection);
        window.addEventListener('localechange', function () {
            elements.message.textContent = messageText();
        });
        window.addEventListener('localechange', render);
        const refreshVisibleStatus = function () {
            if (state.busy || state.filterPending || state.cancelPending || state.closeStarted || document.visibilityState === 'hidden') return;
            reconcileStatus().catch(function () {});
            if (readiness && !readiness.isPending()) readiness.refreshResources().catch(function () {});
        };
        window.addEventListener('focus', refreshVisibleStatus);
        document.addEventListener('visibilitychange', refreshVisibleStatus);
        window.nekoBeforeWindowClose = async function () {
            state.closeStarted = true;
            state.cancelPending = true;
            stopMicrophone('capture_cancelled');
            const cancellation = cancelEnrollment({ keepalive: true, silent: true });
            const cleanup = readiness && typeof readiness.close === 'function' ? readiness.close() : Promise.resolve();
            await Promise.all([cancellation, cleanup]);
            return true;
        };
        if (typeof window.nekoVoiceEnrollment?.onBeforeClose === 'function') {
            window.nekoVoiceEnrollment.onBeforeClose(window.nekoBeforeWindowClose);
        }
        window.addEventListener('pagehide', function () {
            window.nekoBeforeWindowClose().catch(function () {});
        });
        window.addEventListener('pageshow', async function (event) {
            if (!event.persisted) return;
            const restoreEpoch = state.statusEpoch + 1;
            const closeCancellation = state.closeCancellationPromise;
            state.statusEpoch = restoreEpoch;
            if (state.startAbort) state.startAbort.abort();
            if (state.uploadAbort) state.uploadAbort.abort();
            if (state.statusAbort) state.statusAbort.abort();
            state.closeStarted = false;
            state.cancelPending = Boolean(closeCancellation);
            state.busy = true;
            render();
            try {
                const cancellationSettled = await waitForCloseCancellation(closeCancellation);
                if (restoreEpoch !== state.statusEpoch) return;
                if (!cancellationSettled) {
                    setMessage(
                        () => translate('voiceIdentity.requestFailed', '操作失败，请稍后重试。'),
                        true
                    );
                    // The keepalive request may never settle after a BFCache
                    // restore. Do not leave the restored page permanently
                    // locked; a late completion is still reconciled below
                    // unless a newer operation has taken over this epoch.
                    state.cancelPending = false;
                    state.busy = false;
                    render();
                    closeCancellation.then(async function () {
                        if (restoreEpoch !== state.statusEpoch) return;
                        state.cancelPending = false;
                        state.busy = true;
                        render();
                        try {
                            const recovered = await reconcileStatus({ timeoutMs: CANCEL_STATUS_TIMEOUT_MS });
                            if (recovered && restoreEpoch === state.statusEpoch) {
                                // Recovery succeeded; drop the timeout alert.
                                state.initialized = true;
                                state.initializationError = false;
                                setMessage('');
                            }
                        } finally {
                            if (restoreEpoch === state.statusEpoch) {
                                state.busy = false;
                                render();
                            }
                        }
                    });
                    return;
                }
                state.cancelPending = false;
                const reconciled = await reconcileStatus({ timeoutMs: CANCEL_STATUS_TIMEOUT_MS });
                if (restoreEpoch !== state.statusEpoch) return;
                if (reconciled) {
                    // The restore may have superseded an initialization retry;
                    // a canonical status is enough to leave the retry state.
                    state.initialized = true;
                    state.initializationError = false;
                } else {
                    if (!state.initialized) state.initializationError = true;
                    setMessage(
                        () => translate('voiceIdentity.requestFailed', '操作失败，请稍后重试。'),
                        true
                    );
                }
            } finally {
                if (restoreEpoch === state.statusEpoch) {
                    state.busy = false;
                    render();
                }
            }
        });
    }

    async function retryConnection() {
        if (state.busy) return;
        state.statusEpoch += 1;
        const retryEpoch = state.statusEpoch;
        state.busy = true;
        state.initializationError = false;
        setMessage('');
        render();
        // Both requests are bounded: this handler holds busy, so a stalled
        // request would otherwise hide Retry and lock every control.
        const pageConfigController = typeof AbortController === 'function'
            ? new AbortController() : null;
        let pageConfigTimeoutId = null;
        const pageConfigTimeout = new Promise(function (resolve, reject) {
            pageConfigTimeoutId = window.setTimeout(function () {
                if (pageConfigController) pageConfigController.abort();
                reject(new Error('page_config_unavailable'));
            }, RETRY_CONNECTION_TIMEOUT_MS);
        });
        try {
            try {
                await Promise.race([
                    loadCsrfToken(pageConfigController ? pageConfigController.signal : undefined),
                    pageConfigTimeout
                ]);
            } finally {
                window.clearTimeout(pageConfigTimeoutId);
            }
            // A restore may have taken over while the token was loading; a
            // stale retry must not issue (and apply) its own status read.
            if (retryEpoch !== state.statusEpoch) return;
            const status = await reconcileStatus({ timeoutMs: RETRY_CONNECTION_TIMEOUT_MS });
            if (retryEpoch !== state.statusEpoch) return;
            if (!status) throw new Error('status_unavailable');
            state.initialized = true;
            applyStatus(status);
            state.progressAnimationReady = true;
        } catch (error) {
            if (retryEpoch !== state.statusEpoch) return;
            state.completionResult = null;
            state.initializationError = true;
            setMessage(() => enrollmentErrorMessage(error), true);
        } finally {
            if (retryEpoch === state.statusEpoch) {
                state.busy = false;
                render();
            }
        }
    }

    function formatGuideNoteParagraph(paragraph) {
        if (!paragraph || typeof paragraph.replaceChildren !== 'function'
            || typeof document.createElement !== 'function'
            || typeof document.createTextNode !== 'function') return;
        if (typeof paragraph._guideNoteFallback !== 'string') {
            paragraph._guideNoteFallback = String(paragraph.textContent || '').trim();
        }
        const key = typeof paragraph.getAttribute === 'function' ? paragraph.getAttribute('data-i18n') : '';
        const rawText = key
            ? translate(key, paragraph._guideNoteFallback)
            : paragraph._guideNoteFallback;
        const match = rawText.match(/^([^：:]{1,24}[：:])([\s\S]*)$/);
        if (!match) {
            paragraph.replaceChildren(document.createTextNode(rawText));
        } else {
            const lead = document.createElement('strong');
            lead.className = 'voice-identity-guide-note-lead';
            lead.textContent = match[1];
            paragraph.replaceChildren(lead, document.createTextNode(match[2]));
        }
        if (!paragraph._updateLabelText) {
            paragraph._updateLabelText = function () {
                formatGuideNoteParagraph(paragraph);
            };
        }
    }

    function boldGuideNoteLeadTerms() {
        if (typeof document.querySelectorAll !== 'function') return;
        document.querySelectorAll('.voice-identity-guide-notes-body p').forEach(formatGuideNoteParagraph);
    }

    function initializeUsageGuide() {
        const dialog = document.getElementById('voice-identity-guide');
        const trigger = document.getElementById('voice-identity-guide-open');
        if (!dialog || typeof dialog.showModal !== 'function' || !trigger) return;
        const closeButton = document.getElementById('voice-identity-guide-close');
        const confirmButton = document.getElementById('voice-identity-guide-confirm');
        boldGuideNoteLeadTerms();
        window.addEventListener('localechange', boldGuideNoteLeadTerms);

        trigger.addEventListener('click', function () {
            boldGuideNoteLeadTerms();
            if (!dialog.open) dialog.showModal();
        });
        closeButton.addEventListener('click', function () {
            dialog.close();
        });
        confirmButton.addEventListener('click', function () {
            dialog.close();
        });
        dialog.addEventListener('keydown', function (event) {
            if (event.key === 'Tab') {
                event.stopPropagation();
                if (event.shiftKey && document.activeElement === closeButton) {
                    event.preventDefault();
                    confirmButton.focus();
                } else if (!event.shiftKey && document.activeElement === confirmButton) {
                    event.preventDefault();
                    closeButton.focus();
                }
            }
            if (event.key === 'Escape') {
                event.stopPropagation();
                if (event.isComposing) event.preventDefault();
            }
        });
        dialog.addEventListener('close', function () {
            trigger.focus({ preventScroll: true });
        });
        dialog.showModal();
    }

    function emphasizeClipCounts() {
        const sequence = document.querySelector?.('.identity-sequence');
        if (!sequence) return;
        const text = translate('voiceIdentity.privacyTitle', '先录 3 段参考音频，再录 1 段验证音频');
        const fragments = text.split(/([13](?:\s*段|回|회)?)/u);
        sequence.replaceChildren(...fragments.map((text, index) => {
            if (index % 2 === 0) return text;
            const count = document.createElement('strong');
            count.textContent = text;
            return count;
        }));
    }

    async function initialize() {
        cacheElements();
        emphasizeClipCounts();
        window.addEventListener('localechange', emphasizeClipCounts);
        // Decorative effects must not block guide, microphone or enrollment controls.
        try {
            initSky();
        } catch (error) {
            sky = resonance = null;
            console.warn('Voice sky unavailable', error);
        }
        upgradeFilterSwitch();
        initializeUsageGuide();
        if (typeof window.createVoiceIdentityReadiness === 'function') readiness = window.createVoiceIdentityReadiness({
            translate, request: apiRequest, status: reconcileStatus, render,
            error: enrollmentErrorMessage,
            stream: () => state.mediaStream,
            enrolling: () => state.busy || state.enrollmentId || state.cancelPending,
            hasProfile: () => Boolean(state.profileAvailable || state.profileId),
            enrollmentAllowed: () => !state.runtimeDisabled && state.effectiveReason !== 'secure_storage_unavailable',
            initializationError: () => state.initializationError,
            microphone: ensureMicrophone, capture: capturePcm16,
            pause: pauseMicrophone, stop: stopMicrophone,
            cancel: () => cancelEnrollment({ silent: true }).catch(function () {})
        });
        bindEvents();
        state.busy = true;
        render();
        try {
            await loadCsrfToken();
            const status = await apiRequest('/status', { method: 'GET' });
            state.initialized = true;
            state.initializationError = false;
            applyStatus(status);
            state.progressAnimationReady = true;
            if (readiness) {
                // Resource diagnostics own their error display and retry flow.
                try { await readiness.refreshResources(); } catch (_) {}
            }
        } catch (error) {
            state.completionResult = null;
            state.initializationError = true;
            setMessage(() => enrollmentErrorMessage(error), true);
        } finally {
            state.busy = false;
            render();
        }
    }

    document.addEventListener('DOMContentLoaded', initialize);
})();
