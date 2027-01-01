(function (root) {
    'use strict';
    root.createVoiceIdentityReadiness = function (hooks) {
        const originalRequest = hooks.request;
        hooks = { ...hooks, request: async function (path, options) {
            const config = options || {};
            const { timeoutMs = 15000, ...requestConfig } = config;
            const controller = new AbortController();
            const abort = () => controller.abort();
            if (config.signal) { if (config.signal.aborted) abort(); else config.signal.addEventListener('abort', abort, { once: true }); }
            let timer;
            try {
                return await Promise.race([
                    originalRequest(path, { ...requestConfig, signal: controller.signal }),
                    new Promise((_, reject) => { timer = root.setTimeout(() => { abort(); reject(new Error('request_timeout')); }, timeoutMs); })
                ]);
            } finally { root.clearTimeout(timer); if (config.signal) config.signal.removeEventListener('abort', abort); }
        } };
        const el = {};
        ['microphone', 'actual-device', 'input-notice', 'input-setup', 'input-settings', 'input-close', 'input-summary', 'resource-card', 'resource-overview', 'resource-actions', 'resource-primary-slot', 'resource-maintenance-slot', 'resource-progress', 'resource-progress-panel', 'resource-phase', 'resource-step', 'resource-targets', 'resource-download-info', 'resource-attempt', 'gain', 'gain-value', 'meter', 'test', 'test-cancel', 'test-result', 'resources', 'prepare', 'download', 'repair', 'resource-cancel', 'resource-message', 'wake-enable', 'wake-download-group'].forEach(name => { el[name] = document.getElementById('voice-identity-' + name); });
        if (!el.microphone) return null;
        const t = hooks.translate;
        let wakeCheckControl = null;
        if (el['wake-enable'] && root.NekoUI && typeof root.NekoUI.createCheck === 'function'
            && typeof el['wake-enable'].closest === 'function') {
            const oldWake = el['wake-enable'];
            const oldLabel = oldWake.closest('label.wake-enable-label');
            if (oldLabel && oldLabel.parentNode && typeof oldLabel.replaceWith === 'function') {
                const labelSpan = typeof oldLabel.querySelector === 'function' ? oldLabel.querySelector('[data-i18n]') : null;
                const titleKey = (labelSpan && typeof labelSpan.getAttribute === 'function' && labelSpan.getAttribute('data-i18n')) || 'voiceIdentity.wakeEnable';
                const titleFallback = (labelSpan && labelSpan.textContent) || t('voiceIdentity.wakeEnable', '启用唤醒词');
                wakeCheckControl = root.NekoUI.createCheck({
                    id: oldWake.id || 'voice-identity-wake-enable',
                    className: 'wake-enable-check',
                    titleKey,
                    title: titleFallback,
                    checked: oldWake.checked,
                    disabled: oldWake.disabled
                });
                oldLabel.replaceWith(wakeCheckControl.element);
                el['wake-enable'] = wakeCheckControl.input;
            }
        }
        if (el.gain && root.NekoUI && typeof root.NekoUI.enhanceSlider === 'function') {
            root.NekoUI.enhanceSlider(el.gain);
        }
        let micSelectControl = null;
        let micSelectOptionsKey = '';
        function readMicSelectOptions() {
            const raw = Array.from(el.microphone.options || el.microphone.children || []);
            if (raw.length > 0) {
                return raw.map(opt => ({ value: opt.value, label: opt.textContent || '' }));
            }
            return [{ value: '', label: t('voiceIdentity.inputDefault', 'System default') }];
        }
        function isFocusInsideMicMenu() {
            if (!micSelectControl || !micSelectControl.element) return false;
            const expanded = typeof micSelectControl.element.getAttribute === 'function'
                && micSelectControl.element.getAttribute('aria-expanded') === 'true';
            if (!expanded) return false;
            const active = document.activeElement;
            if (!active) return false;
            if (micSelectControl.menu && typeof micSelectControl.menu.contains === 'function') {
                return micSelectControl.menu.contains(active);
            }
            return typeof active.closest === 'function' && Boolean(active.closest('.nk-select__menu'));
        }
        function syncMicSelect({ forceOptions = false } = {}) {
            if (!micSelectControl) return;
            const options = readMicSelectOptions();
            const key = JSON.stringify(options);
            const needsOptionRebuild = forceOptions || key !== micSelectOptionsKey;
            const restoreTriggerFocus = needsOptionRebuild && isFocusInsideMicMenu();
            if (needsOptionRebuild) {
                micSelectOptionsKey = key;
                micSelectControl.setOptions(options);
            }
            const nextValue = el.microphone.value || '';
            micSelectControl.setValue(nextValue);
            micSelectControl.element.value = nextValue;
            micSelectControl.setDisabled(Boolean(el.microphone.disabled));
            if (typeof micSelectControl.element.setAttribute === 'function') {
                micSelectControl.element.setAttribute('aria-label', t('voiceIdentity.inputSelect', '麦克风'));
            }
            if (restoreTriggerFocus
                && !el.microphone.disabled
                && (!el['input-setup'] || !el['input-setup'].hidden)
                && micSelectControl.element.isConnected !== false
                && typeof micSelectControl.element.focus === 'function') {
                micSelectControl.element.focus({ preventScroll: true });
            }
        }
        if (el.microphone && root.NekoUI && typeof root.NekoUI.createSelect === 'function'
            && el.microphone.parentNode && typeof el.microphone.parentNode.insertBefore === 'function') {
            const micId = el.microphone.id || 'voice-identity-microphone';
            const wrap = document.createElement('div');
            wrap.className = 'mic-select-wrap';
            el.microphone.parentNode.insertBefore(wrap, el.microphone);
            wrap.appendChild(el.microphone);
            el.microphone.id = micId + '-native';
            if (el.microphone.classList && typeof el.microphone.classList.toggle === 'function') {
                el.microphone.classList.toggle('mic-select-native', true);
            }
            el.microphone.tabIndex = -1;
            el.microphone.setAttribute('aria-hidden', 'true');
            const initialOptions = readMicSelectOptions();
            micSelectOptionsKey = JSON.stringify(initialOptions);
            micSelectControl = root.NekoUI.createSelect({
                options: initialOptions,
                value: el.microphone.value || '',
                placeholderKey: 'voiceIdentity.inputDefault',
                placeholder: t('voiceIdentity.inputDefault', 'System default'),
                ariaLabelKey: 'voiceIdentity.inputSelect',
                ariaLabel: t('voiceIdentity.inputSelect', '麦克风'),
                disabled: Boolean(el.microphone.disabled),
                className: 'mic-select-trigger',
                onChange(nextValue) {
                    if (el.microphone.disabled) return;
                    if (el.microphone.value !== nextValue) {
                        el.microphone.value = nextValue;
                        if (typeof el.microphone.dispatchEvent === 'function' && typeof Event === 'function') {
                            el.microphone.dispatchEvent(new Event('change', { bubbles: true }));
                        } else {
                            selectedId = nextValue;
                            try { localStorage.setItem('neko_selected_microphone', selectedId); } catch (_) {}
                            invalidate('voiceIdentity.inputChanged');
                        }
                    }
                    syncMicSelect();
                }
            });
            micSelectControl.element.id = micId;
            micSelectControl.element.value = el.microphone.value || '';
            wrap.appendChild(micSelectControl.element);
        }
        const completeDialog = document.getElementById('voice-identity-resource-complete');
        const completeClose = document.getElementById('voice-identity-resource-complete-close');
        let completeNoticeTimer = null;
        let resourceActionReturnFocus = null;
        const resourceDetails = document.getElementById('voice-identity-resource-details');
        let resourceCollapseTimer = null;
        function resolveActionSlotFocusTarget(targetSlot, preferredBtn) {
            const details = targetSlot && typeof targetSlot.closest === 'function'
                ? targetSlot.closest('details')
                : (targetSlot === el['resource-maintenance-slot'] ? resourceDetails : null);
            if (details && !details.open && typeof details.querySelector === 'function') {
                return details.querySelector('summary');
            }
            if (preferredBtn && !preferredBtn.hidden && !preferredBtn.disabled) {
                return preferredBtn;
            }
            return null;
        }
        function resolveWakeDownloadFallbackFocus() {
            if (el['resource-primary-slot'] && !el['resource-primary-slot'].hidden
                && el.prepare && !el.prepare.hidden && !el.prepare.disabled) {
                return el.prepare;
            }
            const wakeTarget = wakeCheckControl ? wakeCheckControl.element : el['wake-enable'];
            if (wakeTarget && !wakeTarget.hidden && !wakeTarget.disabled) {
                return wakeTarget;
            }
            return null;
        }
        function restoreResourceActionFocusIfLost() {
            const trigger = resourceActionReturnFocus;
            resourceActionReturnFocus = null;
            if (!trigger) return;
            const active = document.activeElement;
            const inClosedDialog = Boolean(completeDialog && typeof completeDialog.contains === 'function' && completeDialog.contains(active));
            if (active && active !== document.body && active !== completeDialog && !inClosedDialog) return;
            const downloadGroup = el['wake-download-group'];
            const fromDownload = trigger === el.download
                || Boolean(downloadGroup && typeof downloadGroup.contains === 'function' && downloadGroup.contains(trigger));
            if (fromDownload) {
                const target = downloadGroup && !downloadGroup.hidden && !el.download.disabled
                    ? el.download
                    : resolveWakeDownloadFallbackFocus();
                if (target && typeof target.focus === 'function') {
                    target.focus({ preventScroll: true });
                }
                return;
            }
            const slot = el['resource-actions'] ? el['resource-actions'].parentElement : null;
            const target = resolveActionSlotFocusTarget(slot, trigger);
            if (target && typeof target.focus === 'function') {
                target.focus({ preventScroll: true });
            }
        }
        function cancelResourceCollapse() {
            if (resourceCollapseTimer !== null) root.clearTimeout(resourceCollapseTimer);
            resourceCollapseTimer = null;
        }
        function canCollapseResources() {
            return resources && resources.can_enroll === true && !resourceFeedbackIssue
                && Object.values(resources.resources || {}).every(value => !value.required || value.state === 'ready');
        }
        function scheduleResourceCollapse(at) {
            cancelResourceCollapse();
            if (!resourceDetails || !canCollapseResources()) return;
            const timer = root.setTimeout(() => {
                if (resourceCollapseTimer !== timer) return;
                resourceCollapseTimer = null;
                if (at !== epoch || pageHidden || pending || operation || hooks.enrolling() || !canCollapseResources()) return;
                if (typeof resourceDetails.contains === 'function' && resourceDetails.contains(document.activeElement)) {
                    const summaryEl = typeof resourceDetails.querySelector === 'function' ? resourceDetails.querySelector('summary') : null;
                    if (summaryEl && typeof summaryEl.focus === 'function') summaryEl.focus({ preventScroll: true });
                }
                resourceDetails.open = false;
                render(false);
            }, 5000);
            resourceCollapseTimer = timer;
        }
        resourceDetails?.addEventListener('toggle', cancelResourceCollapse);
        function closeResourceNotice() {
            if (completeNoticeTimer !== null) root.clearTimeout(completeNoticeTimer);
            completeNoticeTimer = null;
            const wasOpen = Boolean(completeDialog && completeDialog.open);
            if (wasOpen) {
                completeDialog.close();
                restoreResourceActionFocusIfLost();
            }
        }
        function isEnrollmentAllowed() {
            return typeof hooks.enrollmentAllowed === 'function'
                ? Boolean(hooks.enrollmentAllowed())
                : true;
        }
        function showResourceNotice(at, needsAttention = false) {
            if (at !== epoch || pageHidden || !completeDialog || typeof completeDialog.showModal !== 'function') return;
            closeResourceNotice();
            completeDialog.classList.toggle('needs-attention', needsAttention);
            const title = document.getElementById('voice-identity-resource-complete-title');
            const titleKey = needsAttention ? 'voiceIdentity.resourceCheckAttention' : 'voiceIdentity.resourceCheckComplete';
            title.setAttribute('data-i18n', titleKey);
            title.textContent = t(titleKey, needsAttention ? 'Check finished: action needed' : 'Check complete');
            const help = document.getElementById('voice-identity-resource-complete-help');
            const resourcesKey = resourcesHintKey();
            const enrollmentAllowed = isEnrollmentAllowed();
            const helpKey = needsAttention
                ? resourcesKey === 'voiceIdentity.resourcesReady' ? 'voiceIdentity.resourceRepair' : resourcesKey
                : enrollmentAllowed
                    ? 'voiceIdentity.resourcesReadyForInput'
                    : resourcesKey;
            help.setAttribute('data-i18n', helpKey);
            help.textContent = t(helpKey, RESOURCE_HINT_FALLBACKS[helpKey] || (needsAttention ? 'Check the resource status and repair the unavailable components' : 'Resources are ready. Select your microphone and complete the input test below'));
            const unresolved = needsAttention && repairDetails();
            if (unresolved) {
                help.removeAttribute('data-i18n');
                help.textContent = unresolved;
            }
            completeDialog.showModal();
            const timer = root.setTimeout(() => {
                if (completeNoticeTimer !== timer) return;
                completeNoticeTimer = null;
                if (at === epoch && !pageHidden && completeDialog.open) completeDialog.close();
            }, 5000);
            completeNoticeTimer = timer;
        }
        completeClose?.addEventListener('click', closeResourceNotice);
        completeDialog?.addEventListener('close', () => {
            if (!completeDialog.open) closeResourceNotice();
            restoreResourceActionFocusIfLost();
        });
        completeDialog?.addEventListener('keydown', event => {
            if (event.key === 'Tab' && !event.isComposing) {
                event.preventDefault();
                completeClose.focus();
            }
        });
        let epoch = 0;
        let accepted = null;
        let inputChangedDuringEnrollment = false;
        try { inputChangedDuringEnrollment = localStorage.getItem('neko_voice_enrollment_input_changed') === '1'; } catch (_) {}
        let resources = null;
        let resourceSequence = 0;
        let deviceSequence = 0;
        let operation = null;
        let pending = false;
        let trialActive = false;
        let isolationId = null;
        let isolationToken = null;
        let isolationServerOwned = false;
        const isolationReleases = new Set();
        let requestAbort = null;
        let pollTimer = null;
        let pollResolve = null;
        let selectedId = '';
        let gainDb = 0;
        let fallbackRequired = false;
        let actualLabel = '';
        let actualDeviceId = '';
        let fallbackShown = false;
        let currentMessage = null;
        let inputSetupRequested = false;
        let inputSetupDismissed = false;
        let reenrollRequested = false;
        const SETUP_FEEDBACK_VISIBLE_MS = 3000;
        let setupFeedbackTimer = null;
        let compactSetupProof = null;
        let resourceFeedbackIssue = false;
        let resourceMessageDuplicatesProgress = false;
        let resourceFeedback = null;
        let pageHidden = false;
        function displayedGainDb() {
            return el.gain && el.gain.value !== '' ? root.nekoMicrophoneInput.gain(el.gain.value) : gainDb;
        }
        function setResourceMessage(text, { duplicatesProgress = false } = {}) {
            resourceMessageDuplicatesProgress = Boolean(duplicatesProgress);
            el['resource-message'].textContent = text;
        }
        try { selectedId = localStorage.getItem('neko_selected_microphone') || ''; gainDb = root.nekoMicrophoneInput.gain(localStorage.getItem('neko_mic_gain_db')); } catch (_) {}
        el.gain.value = String(gainDb);
        const RESOURCE_HINT_FALLBACKS = {
            'voiceIdentity.resourcesChecking': 'Enrollment resources are not confirmed — check and load them',
            'voiceIdentity.resourcesReady': 'Voice enrollment resources are ready',
            'voiceIdentity.resourcesReadyWakeRepair': 'Voice enrollment resources are ready; wake word components need repair — select “Repair resources”',
            'voiceIdentity.resourcesNeeded': 'Enrollment resources are not ready — check and load resources',
            'voiceIdentity.resourcesNeedRepair': 'Required enrollment resources are missing or unavailable — select “Repair resources”'
        };
        // A missing or corrupt cache-managed wake model is fixed by downloading
        // a fresh bundle. A configured model directory takes precedence over
        // the cache, so download cannot fix that one.
        function wakeModelDownloadable() {
            const model = resources && resources.resources && resources.resources.wake_model;
            return !!model && !resources.wake_configured && (model.state === 'missing'
                || (model.state === 'unavailable' && model.reason === 'WAKE_WORD_MODEL_INVALID'));
        }
        // Wake components only become required once wake word is on.
        function needsRepair(name, value) {
            return !!value && value.required && ['missing', 'unavailable'].includes(value.state)
                && !(name === 'wake_model' && wakeModelDownloadable());
        }
        function wakeNeedsRepair() {
            const items = resources && resources.resources || {};
            return ['wake_model', 'wake_runtime'].some(name => needsRepair(name, items[name]));
        }
        // Loading cannot fix a missing or unavailable enrollment resource; repair can.
        // The details are folded away, so name a wake repair in the visible summary.
        function resourcesHintKey() {
            if (!resources) return 'voiceIdentity.resourcesChecking';
            if (resources.can_enroll === true) return wakeNeedsRepair() ? 'voiceIdentity.resourcesReadyWakeRepair' : 'voiceIdentity.resourcesReady';
            const items = resources.resources || {};
            return ['campp', 'silero', 'noise_reduction'].some(name => needsRepair(name, items[name]))
                ? 'voiceIdentity.resourcesNeedRepair' : 'voiceIdentity.resourcesNeeded';
        }
        function message(key, fallback, error) { currentMessage = { key, fallback, error }; el['test-result'].textContent = t(key, fallback); el['test-result'].classList.toggle('is-error', !!error); }
        function updateSetupFeedback(inputReady, inputSetupVisible, resourcesKey) {
            const canCompact = inputReady && !inputSetupVisible && !pending && !operation
                && !resourceFeedbackIssue && resourcesKey === 'voiceIdentity.resourcesReady' && !pageHidden;
            if (!canCompact) {
                if (setupFeedbackTimer !== null) root.clearTimeout(setupFeedbackTimer);
                setupFeedbackTimer = null;
                compactSetupProof = null;
            } else if (setupFeedbackTimer === null && compactSetupProof !== accepted) {
                const proof = accepted;
                const at = epoch;
                const timer = root.setTimeout(() => {
                    if (setupFeedbackTimer !== timer) return;
                    setupFeedbackTimer = null;
                    if (at !== epoch || proof !== accepted || pageHidden) return;
                    compactSetupProof = proof;
                    render(false);
                }, SETUP_FEEDBACK_VISIBLE_MS);
                setupFeedbackTimer = timer;
            }
            const compact = canCompact && compactSetupProof === accepted;
            el['resource-card'].classList.toggle('is-compact', compact);
            const summary = document.getElementById('voice-identity-resource-summary');
            if (summary) summary.hidden = compact;
            el['resource-message'].hidden = compact;
            el['input-summary'].hidden = !inputReady || inputSetupVisible || compact;
        }
        function transferFeedback(detail) {
            if (!detail || typeof detail !== 'object') return null;
            const phases = {
                checking: ['voiceIdentity.resourcePhaseChecking', 'Checking {{resource}}'],
                downloading: ['voiceIdentity.resourcePhaseDownloading', 'Downloading {{resource}}'],
                verifying: ['voiceIdentity.resourcePhaseVerifying', 'Verifying {{resource}}'],
                loading: ['voiceIdentity.resourcePhaseLoading', 'Loading {{resource}}'],
                refreshing: ['voiceIdentity.resourcePhaseRefreshing', 'Refreshing voice resources']
            };
            if (!Object.prototype.hasOwnProperty.call(phases, detail.phase)) return null;
            const name = ['campp', 'silero', 'noise_reduction', 'wake_model', 'wake_runtime'].includes(detail.resource)
                ? t('voiceIdentity.resource_' + detail.resource, detail.resource) : '';
            const copy = phases[detail.phase];
            const phase = t(copy[0], copy[1].replace('{{resource}}', name), { resource: name });
            let progress = null, text = '', attempt = '';
            if (detail.phase === 'downloading' && Number.isSafeInteger(detail.downloaded_bytes) && detail.downloaded_bytes >= 0) {
                const received = detail.downloaded_bytes;
                const total = Number.isSafeInteger(detail.total_bytes) && detail.total_bytes > 0 && received <= detail.total_bytes ? detail.total_bytes : null;
                const number = new Intl.NumberFormat(document.documentElement.lang || undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
                const downloaded = number.format(received / 1000000);
                if (total !== null) {
                    progress = received / total;
                    const size = number.format(total / 1000000), percent = number.format(progress * 100);
                    text = t('voiceIdentity.resourceDownloadProgressKnown', downloaded + ' / ' + size + ' MB · ' + percent + '%', { downloaded, total: size, percent });
                } else text = t('voiceIdentity.resourceDownloadProgressUnknown', downloaded + ' MB downloaded', { downloaded });
                if (Number.isSafeInteger(detail.attempt) && detail.attempt > 1) attempt = t('voiceIdentity.resourceDownloadRetry', 'Retry ' + detail.attempt, { attempt: detail.attempt });
            }
            return { phase, progress, text, attempt };
        }
        function render(updateParent = true) {
            el['resource-overview'].hidden = false;
            const resourceBusy = pending && resourceFeedback && resourceFeedback.epoch === epoch;
            const preparing = resourceBusy && resourceFeedback.kind === 'prepare';
            const repairing = resourceBusy && resourceFeedback.kind === 'repair';
            el['resource-card'].classList.toggle('is-loading-resources', !!resourceBusy);
            el['resource-message'].classList.toggle('is-progress-duplicate', Boolean(resourceBusy && resourceMessageDuplicatesProgress));
            el['resource-progress-panel'].hidden = !resourceBusy;
            el['resource-progress'].hidden = !resourceBusy;
            const transfer = resourceBusy && resourceFeedback.phase === 'running' ? transferFeedback(resourceFeedback.detail) : null;
            const progress = resourceBusy && resourceFeedback.detail ? transfer && transfer.progress : resourceBusy && resourceFeedback.progress;
            if (resourceBusy && Number.isFinite(progress)) el['resource-progress'].value = progress;
            else el['resource-progress'].removeAttribute('value');
            el['resource-download-info'].hidden = !transfer || !transfer.text;
            if (transfer) el['resource-download-info'].textContent = transfer.text;
            el['resource-attempt'].textContent = transfer?.attempt || '';
            if (resourceBusy) {
                const phase = resourceFeedback.phase;
                const phaseCopy = phase === 'confirming'
                    ? ['voiceIdentity.resourceProgressConfirming', 'Confirming the result', 3]
                    : phase === 'running'
                        ? repairing ? ['voiceIdentity.resourceProgressRepairing', 'Checking and repairing resources', 2]
                            : ['voiceIdentity.resourceOperation_running', 'Resource operation running', 2]
                        : ['voiceIdentity.resourceProgressSubmitting', 'Submitting the resource task', 1];
                const phaseText = transfer ? transfer.phase : t(phaseCopy[0], phaseCopy[1]);
                if (el['resource-phase'].textContent !== phaseText) el['resource-phase'].textContent = phaseText;
                el['resource-step'].textContent = t('voiceIdentity.resourceProgressStep', 'Step ' + phaseCopy[2] + ' / 3', { current: phaseCopy[2], total: 3 });
                el['resource-targets'].hidden = !repairing;
                if (repairing) {
                    const names = ['campp', 'silero'];
                    if (resources && resources.wake_enabled) names.push('wake_runtime', 'wake_model');
                    const labels = { campp: 'CAM++', silero: 'Silero VAD', wake_runtime: 'Sherpa ONNX', wake_model: 'Wake word model' };
                    const targets = names.map(name => t('voiceIdentity.resource_' + name, labels[name])).join(' / ');
                    el['resource-targets'].textContent = t('voiceIdentity.resourceRepairTargets', 'Resources: ' + targets, { resources: targets });
                }
            }
            const prepareKey = preparing ? 'voiceIdentity.resourcePreparing' : 'voiceIdentity.resourcePrepare';
            el.prepare.setAttribute('data-i18n', prepareKey);
            el.prepare.textContent = t(prepareKey, preparing ? 'Checking…' : 'Check resources');
            el.prepare.classList.toggle('is-loading', !!preparing);
            el.repair.textContent = t(repairing ? 'voiceIdentity.resourceRepairing' : 'voiceIdentity.resourceRepairButton', repairing ? 'Repairing resources…' : 'Repair resources');
            el.repair.setAttribute('data-i18n', repairing ? 'voiceIdentity.resourceRepairing' : 'voiceIdentity.resourceRepairButton');
            el.repair.classList.toggle('is-loading', !!repairing);
            const initFailed = typeof hooks.initializationError === 'function' && Boolean(hooks.initializationError());
            const hasProfile = typeof hooks.hasProfile === 'function' && Boolean(hooks.hasProfile());
            const enrollmentAllowed = isEnrollmentAllowed();
            const enrolling = Boolean(hooks.enrolling());
            const resourcesReady = Boolean(resources && resources.can_enroll === true);
            const resourcesKey = resourcesHintKey();
            const wakeState = name => resources && resources.resources && resources.resources[name] && resources.resources[name].state;
            const wakeReady = wakeState('wake_model') === 'ready' && wakeState('wake_runtime') === 'ready';
            const wakeEnabled = Boolean(resources && resources.wake_enabled);
            const wakeRuntime = resources && resources.resources && resources.resources.wake_runtime;
            const wakeRuntimeUnavailable = Boolean(wakeRuntime && ['missing', 'unavailable'].includes(wakeRuntime.state));
            const wakeNeedsPrepare = hasProfile && wakeEnabled && !wakeReady && !wakeNeedsRepair() && !wakeModelDownloadable();
            const resourceNeedsRepair = resourcesKey === 'voiceIdentity.resourcesNeedRepair'
                || resourcesKey === 'voiceIdentity.resourcesReadyWakeRepair';
            const resourceNeedsPrepare = resourcesKey === 'voiceIdentity.resourcesChecking'
                || resourcesKey === 'voiceIdentity.resourcesNeeded'
                || wakeNeedsPrepare;
            const resourceNeedsAttention = !initFailed && (
                resourceNeedsRepair || resourceNeedsPrepare || resourceFeedbackIssue || Boolean(resourceBusy) || Boolean(operation)
            );
            const inputReady = resourcesReady && Boolean(accepted) && accepted.inputSnapshot === snapshot();
            const autoOpenInputSetup = resourcesReady && enrollmentAllowed && !hasProfile && !inputReady
                && !inputSetupDismissed && !enrolling && !initFailed && !resourceBusy && !operation;
            const inputSetupVisible = !enrolling && !initFailed && (
                trialActive
                || (resourcesReady && enrollmentAllowed && ((inputSetupRequested && !inputSetupDismissed) || autoOpenInputSetup))
            );
            el['input-setup'].hidden = !inputSetupVisible;
            el['input-settings'].hidden = !resourcesReady || !enrollmentAllowed || inputSetupVisible || initFailed;
            el['input-settings'].disabled = pending || !!operation || enrolling;
            el['input-settings'].setAttribute('aria-expanded', String(inputSetupVisible));
            el['input-close'].hidden = !inputSetupVisible || pending || !!operation || trialActive || enrolling;
            el['input-close'].disabled = pending || !!operation || trialActive || enrolling;
            el['input-close'].setAttribute('aria-expanded', String(inputSetupVisible));
            el.prepare.classList.toggle('needs-input-setup', !inputReady);
            el['input-summary'].hidden = !inputReady || inputSetupVisible;
            const inputSummary = inputReady ? t('voiceIdentity.inputPassed', 'Input test passed.') + ' ' + actualLabel : '';
            if (el['input-summary'].textContent !== inputSummary) el['input-summary'].textContent = inputSummary;
            el.microphone.disabled = el.gain.disabled = !trialActive && (pending || !!operation);
            if (micSelectControl) {
                if (!inputSetupVisible && typeof micSelectControl.element.getAttribute === 'function'
                    && micSelectControl.element.getAttribute('aria-expanded') === 'true') {
                    micSelectControl.setDisabled(true);
                }
                syncMicSelect();
            }
            el.test.disabled = pending || enrolling;
            el['test-cancel'].hidden = !trialActive;
            el.prepare.disabled = pending || !!operation || enrolling;
            el.download.disabled = pending || !!operation || enrolling || !resources || !resources.resources || !resources.resources.wake_runtime || ['missing', 'unavailable'].includes(resources.resources.wake_runtime.state);
            const wakeDisabled = pending || enrolling || !resources || resources.wake_managed === true;
            const wakeChecked = !!(resources && resources.wake_enabled);
            if (wakeCheckControl) {
                wakeCheckControl.setDisabled(wakeDisabled);
                wakeCheckControl.setChecked(wakeChecked);
            } else {
                el['wake-enable'].disabled = wakeDisabled;
                el['wake-enable'].checked = wakeChecked;
            }
            const actionsEl = el['resource-actions'];
            const primarySlot = el['resource-primary-slot'];
            const maintenanceSlot = el['resource-maintenance-slot'];
            if (actionsEl && primarySlot && maintenanceSlot
                && typeof primarySlot.appendChild === 'function'
                && typeof maintenanceSlot.appendChild === 'function') {
                const targetSlot = resourceNeedsAttention ? primarySlot : maintenanceSlot;
                if (actionsEl.parentElement !== targetSlot) {
                    const focusedBtn = (typeof actionsEl.contains === 'function' && actionsEl.contains(document.activeElement))
                        ? document.activeElement
                        : null;
                    targetSlot.appendChild(actionsEl);
                    const focusTarget = focusedBtn ? resolveActionSlotFocusTarget(targetSlot, focusedBtn) : null;
                    if (focusTarget && typeof focusTarget.focus === 'function') {
                        focusTarget.focus({ preventScroll: true });
                    }
                }
                if (actionsEl.classList && typeof actionsEl.classList.toggle === 'function') {
                    actionsEl.classList.toggle('is-maintenance', !resourceNeedsAttention);
                }
                primarySlot.hidden = !resourceNeedsAttention;
            }
            const showRepairInPrimary = resourceNeedsRepair || Boolean(repairing) || resourceFeedbackIssue;
            el.repair.hidden = resourceNeedsAttention ? !showRepairInPrimary : false;
            el.prepare.hidden = false;
            el.prepare.classList.toggle('nk-btn--sm', !resourceNeedsAttention);
            el.repair.classList.toggle('nk-btn--sm', !resourceNeedsAttention);
            el.repair.disabled = pending || !!operation || enrolling;
            el['resource-cancel'].hidden = !operation;
            if (el['gain-value']) el['gain-value'].textContent = displayedGainDb() + ' dB';
            updateSetupFeedback(inputReady, inputSetupVisible, resourcesKey);
            const resourceHealth = resourceNeedsRepair ? 'repair'
                : resourceNeedsPrepare ? 'prepare'
                : resourceFeedbackIssue ? 'issue'
                : resourcesReady ? 'ready'
                : 'checking';
            if (el['resource-card'] && typeof el['resource-card'].setAttribute === 'function') {
                el['resource-card'].setAttribute('data-resource-health', resourceHealth);
            }
            const summary = document.getElementById('voice-identity-resource-summary');
            if (summary) {
                const guideInputNext = enrollmentAllowed && !hasProfile && inputSetupVisible && !inputReady && resourcesKey === 'voiceIdentity.resourcesReady';
                const text = resourceBusy
                    ? t(repairing ? 'voiceIdentity.resourceRepairing' : preparing ? 'voiceIdentity.resourcePreparing' : 'voiceIdentity.resourceOperation_running', 'Preparing resources…')
                    : guideInputNext
                        ? t('voiceIdentity.resourcesReadyForInput', 'Resources are ready. Select your microphone and complete the input test below')
                        : t(resourcesKey, RESOURCE_HINT_FALLBACKS[resourcesKey]);
                if (summary.textContent !== text) {
                    summary.textContent = text;
                    if (root.NekoUI && typeof root.NekoUI.highlightActionRefs === 'function') root.NekoUI.highlightActionRefs(summary);
                }
                summary.classList.toggle('is-ready', !resourceBusy && resourcesKey === 'voiceIdentity.resourcesReady');
                summary.classList.toggle('is-next', !resourceBusy && guideInputNext);
            }
            const actionAllowed = !initFailed && !resourceBusy && !pending && !operation && !enrolling;
            const needsRepairAction = actionAllowed && resourceNeedsRepair;
            const needsPrepareAction = actionAllowed && !needsRepairAction && (resourceNeedsPrepare || resourceFeedbackIssue);
            const needsInputSettingsAction = actionAllowed && enrollmentAllowed && !hasProfile
                && !needsRepairAction && !needsPrepareAction
                && resourcesReady && !inputSetupVisible && !inputReady;
            const needsInputTestAction = actionAllowed && enrollmentAllowed
                && !needsRepairAction && !needsPrepareAction
                && resourcesReady && inputSetupVisible && !inputReady
                && (!hasProfile || reenrollRequested);
            const needsWakeDownloadAction = actionAllowed && enrollmentAllowed && hasProfile
                && wakeEnabled && !wakeReady && wakeModelDownloadable() && !el.download.disabled
                && !needsRepairAction && !needsPrepareAction && !needsInputSettingsAction && !needsInputTestAction
                && !reenrollRequested;
            const nextAction = needsRepairAction ? 'repair'
                : needsPrepareAction ? 'prepare'
                : needsInputSettingsAction ? 'input-settings'
                : needsInputTestAction ? 'input-test'
                : needsWakeDownloadAction ? 'wake-download'
                : 'none';
            if (el['resource-card'] && typeof el['resource-card'].setAttribute === 'function') {
                el['resource-card'].setAttribute('data-next-action', nextAction);
            }
            const preparePrimary = needsPrepareAction || Boolean(preparing && !resourceNeedsRepair);
            const repairPrimary = needsRepairAction || Boolean(repairing) || Boolean(preparing && resourceNeedsRepair);
            el.prepare.classList.toggle('is-guided-action', needsPrepareAction);
            el.prepare.classList.toggle('nk-btn--primary', preparePrimary);
            el.prepare.classList.toggle('nk-btn--secondary', !preparePrimary);
            el.prepare.classList.toggle('nk-nudge', needsPrepareAction);
            el.repair.classList.toggle('is-guided-action', needsRepairAction);
            el.repair.classList.toggle('nk-btn--primary', repairPrimary);
            el.repair.classList.toggle('nk-btn--secondary', !repairPrimary);
            el.repair.classList.toggle('nk-nudge', needsRepairAction);
            if (el['input-settings'] && el['input-settings'].classList) {
                el['input-settings'].classList.toggle('is-guided-action', needsInputSettingsAction);
                el['input-settings'].classList.toggle('nk-btn--primary', needsInputSettingsAction);
                el['input-settings'].classList.toggle('nk-btn--secondary', !needsInputSettingsAction);
                el['input-settings'].classList.toggle('nk-nudge', needsInputSettingsAction);
            }
            if (el.test && el.test.classList) {
                el.test.classList.toggle('nk-nudge', needsInputTestAction);
            }
            if (el.download && el.download.classList) {
                el.download.classList.toggle('is-guided-action', needsWakeDownloadAction);
                el.download.classList.toggle('nk-btn--primary', needsWakeDownloadAction);
                el.download.classList.toggle('nk-btn--secondary', !needsWakeDownloadAction);
                el.download.classList.toggle('nk-nudge', needsWakeDownloadAction);
            }
            if (el['wake-download-group']) {
                const hideDownloadGroup = !wakeEnabled || wakeReady || (!wakeModelDownloadable() && !wakeRuntimeUnavailable);
                const hadDownloadFocus = hideDownloadGroup && !el['wake-download-group'].hidden
                    && (document.activeElement === el.download
                        || (typeof el['wake-download-group'].contains === 'function'
                            && el['wake-download-group'].contains(document.activeElement)));
                el['wake-download-group'].hidden = hideDownloadGroup;
                if (hadDownloadFocus) {
                    const fallbackTarget = resolveWakeDownloadFallbackFocus();
                    if (fallbackTarget && typeof fallbackTarget.focus === 'function') {
                        fallbackTarget.focus({ preventScroll: true });
                    }
                }
            }
            const wakeSummary = document.getElementById('voice-identity-wake-summary');
            if (wakeSummary) {
                const [key, fallback] = !resources || !resources.wake_enabled
                    ? ['voiceIdentity.wakeOptional', 'Off — conversation activates on your voice only']
                    : wakeReady
                        ? ['voiceIdentity.wakeReady', 'Wake-word components are ready; active whenever voice activation is on']
                        : wakeNeedsRepair()
                            ? ['voiceIdentity.wakeNeedsRepair', 'Not active yet — wake-word components are unavailable and will work once repaired']
                            : wakeModelDownloadable()
                                ? ['voiceIdentity.wakeNeedsModel', 'Not active yet — download the wake-word model to enable']
                                : ['voiceIdentity.wakeNeedsResources', 'Not active yet — click “Check resources” to finish setup'];
                const text = !resources ? '' : t(key, fallback);
                if (wakeSummary.textContent !== text) {
                    wakeSummary.textContent = text;
                    if (root.NekoUI && typeof root.NekoUI.highlightActionRefs === 'function') root.NekoUI.highlightActionRefs(wakeSummary);
                }
            }
            const downloadHelp = document.getElementById('voice-identity-download-help');
            if (downloadHelp) {
                const showManagedDownloadHelp = wakeEnabled || Boolean(resources && resources.wake_managed === true);
                downloadHelp.hidden = !showManagedDownloadHelp || !wakeRuntimeUnavailable;
                const text = downloadHelp.hidden ? '' : wakeRuntime.required || resources.wake_managed === true
                    ? t('voiceIdentity.downloadNeedsRuntime', 'Install or repair the wake word runtime before downloading the model.')
                    : t('voiceIdentity.downloadNeedsWakeOn', 'The wake-word runtime is unavailable. Turn on wake word, then repair the runtime and download the model.');
                if (downloadHelp.textContent !== text) downloadHelp.textContent = text;
            }
            if (updateParent) hooks.render();
        }
        function snapshot() {
            const track = root.nekoMicrophoneInput.liveTrack(hooks.stream());
            const settings = track && typeof track.getSettings === 'function' ? track.getSettings() : {};
            return JSON.stringify({ device: settings.deviceId || actualDeviceId || selectedId, gain: gainDb });
        }
        function invalidate(key) {
            closeResourceNotice();
            cancelResourceCollapse();
            inputSetupDismissed = false;
            epoch += 1;
            accepted = null;
            if (hooks.enrolling()) {
                inputChangedDuringEnrollment = true;
                try { localStorage.setItem('neko_voice_enrollment_input_changed', '1'); } catch (_) {}
            }
            if (requestAbort) requestAbort.abort();
            if (pollTimer !== null) root.clearTimeout(pollTimer);
            if (pollResolve) pollResolve();
            pollTimer = null; pollResolve = null;
            hooks.stop('capture_cancelled');
            if (hooks.enrolling()) hooks.cancel();
            pending = false;
            trialActive = false;
            if (key) message(key, '', true);
            render();
        }
        async function enumerate() {
            if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return;
            const at = epoch;
            const sequence = ++deviceSequence;
            const devices = await navigator.mediaDevices.enumerateDevices();
            if (at !== epoch || sequence !== deviceSequence) return;
            el.microphone.replaceChildren();
            const defaultOption = document.createElement('option');
            defaultOption.value = '';
            defaultOption.textContent = t('voiceIdentity.inputDefault', 'System default');
            el.microphone.appendChild(defaultOption);
            let index = 0;
            devices.filter(device => device.kind === 'audioinput').forEach(device => {
                const option = document.createElement('option');
                option.value = device.deviceId;
                option.textContent = device.label || t('voiceIdentity.inputUnnamed', 'Microphone {{index}}', { index: ++index });
                el.microphone.appendChild(option);
            });
            el.microphone.value = selectedId;
            syncMicSelect();
        }
        function receivedStream(info) {
            const newSnapshot = JSON.stringify({ device: info.deviceId || selectedId, gain: gainDb });
            if (info.fallback || !accepted || accepted.inputSnapshot !== newSnapshot) accepted = null;
            actualDeviceId = info.deviceId || selectedId;
            actualLabel = info.label || t('voiceIdentity.inputUnnamed', 'Microphone', { index: 1 });
            if (typeof el['actual-device'].removeAttribute === 'function') el['actual-device'].removeAttribute('data-i18n');
            el['actual-device'].textContent = actualLabel;
            if (info.fallback) {
                fallbackShown = true;
                fallbackRequired = true;
                if (hooks.enrolling()) {
                    inputChangedDuringEnrollment = true;
                    try { localStorage.setItem('neko_voice_enrollment_input_changed', '1'); } catch (_) {}
                }
                selectedId = info.deviceId || '';
                try { localStorage.setItem('neko_selected_microphone', selectedId); } catch (_) {}
                el['input-notice'].textContent = t('voiceIdentity.inputFallback', 'Selected microphone unavailable. Using the displayed device; repeat the input test.');
            }
            enumerate().catch(() => {});
        }
        function resourceText(name, value, { includeRepairFallback = false } = {}) {
            const label = t('voiceIdentity.resource_' + name, name);
            const status = value && value.state || 'unavailable';
            const stateText = t('voiceIdentity.resourceState_' + status, status);
            const reason = value && value.reason;
            if (!reason) return label + ': ' + stateText;
            const specificReason = t('voiceIdentity.resourceReason_' + reason, '');
            if (specificReason) return label + ': ' + stateText + ' — ' + specificReason;
            if (includeRepairFallback) {
                return label + ': ' + stateText + ' — ' + t('voiceIdentity.resourceRepair', 'Check or repair this resource.');
            }
            return label + ': ' + stateText;
        }
        function repairDetails() {
            const unresolved = Object.entries(resources && resources.resources || {})
                .filter(([name, value]) => needsRepair(name, value));
            const details = unresolved.map(([name, value]) => resourceText(name, value, { includeRepairFallback: true }));
            if (unresolved.some(([name, value]) => ['campp', 'silero', 'noise_reduction'].includes(name) && value.repair_action === 'app_repair')) {
                details.push(t('voiceIdentity.resourceAppRepairHelp', 'This page cannot restore packaged CAM++, Silero, or RNNoise. Check for updates in desktop Settings → About, or reinstall N.E.K.O.; if it runs on another computer, contact the person maintaining it.'));
            }
            return details.join('\n');
        }
        function renderResourceList(entries) {
            el.resources.replaceChildren();
            const list = Object.entries(entries || {}).map(([name, value]) => {
                const status = value && value.state || 'unavailable';
                const required = Boolean(value && value.required);
                const reason = value && value.reason;
                const specificReason = reason ? t('voiceIdentity.resourceReason_' + reason, '') : '';
                return { name, value, status, required, specificReason };
            });
            // Place compact items before full-width reason items so the 2-column grid stays balanced without orphan rows.
            list.sort((a, b) => Number(Boolean(a.specificReason)) - Number(Boolean(b.specificReason)));
            list.forEach(({ name, value, status, required, specificReason }) => {
                const item = document.createElement('li');
                item.textContent = resourceText(name, value, { includeRepairFallback: false });
                if (typeof item.setAttribute === 'function') {
                    item.setAttribute('data-state', status);
                    item.setAttribute('data-required', required ? 'true' : 'false');
                }
                if (specificReason && item.classList && typeof item.classList.toggle === 'function') item.classList.toggle('has-reason', true);
                el.resources.appendChild(item);
            });
        }
        async function refreshResources() {
            const at = epoch;
            const sequence = ++resourceSequence;
            const payload = await hooks.request('/resources', { method: 'GET' }).catch(error => {
                if (at === epoch && sequence === resourceSequence) {
                    resourceFeedbackIssue = true;
                    setResourceMessage(hooks.error(error));
                    render(false);
                }
                throw error;
            });
            if (at !== epoch || sequence !== resourceSequence) return;
            const previousContract = resources && resources.audio_contract;
            resources = payload;
            if (previousContract && payload.audio_contract && JSON.stringify(previousContract) !== JSON.stringify(payload.audio_contract)) {
                // The current resource action already discarded its input proof.
                // Its own refreshed contract must not cancel its completion feedback.
                const ownedResourceAction = pending && resourceFeedback && resourceFeedback.epoch === epoch && !hooks.enrolling();
                if (!ownedResourceAction) invalidate('voiceIdentity.inputChanged');
            }
            renderResourceList(payload.resources);
            render();
        }
        async function inactiveTicket(id, at) {
            const ticket = await hooks.request('/audio/check/isolation', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ request_id: id }) });
            if (at !== epoch) { hooks.request('/audio/check/isolation/release', { method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: ticket.token }) }).catch(() => {}); throw new Error('capture_cancelled'); }
            isolationId = id; isolationToken = ticket.token; isolationServerOwned = true;
        }
        async function prepareIsolation(at) {
            const id = root.nekoMicrophoneInput.operationId();
            if (root.nekoVoiceEnrollment && typeof root.nekoVoiceEnrollment.prepare === 'function') {
                try {
                    const ack = await root.nekoVoiceEnrollment.prepare({ operationId: id });
                    if (at !== epoch || !ack || ack.operationId !== id || ack.stopped !== true || !ack.token) throw new Error('capture_cancelled');
                    isolationId = id;
                    isolationToken = ack.token;
                    isolationServerOwned = false;
                } catch (error) {
                    try { await root.nekoVoiceEnrollment.release({ operationId: id }); } catch (_) {}
                    if (at !== epoch) throw error;
                    // IPC failure is not proof of inactivity: the server must
                    // check every producer before granting this fallback.
                    await inactiveTicket(id, at);
                }
                return;
            }
            if (!root.opener || root.opener.closed) {
                await inactiveTicket(id, at); return;
            }
            try { await new Promise((resolve, reject) => {
                let timedOut = false;
                const retire = root.setTimeout(() => root.removeEventListener('message', receive), 75000);
                const timer = root.setTimeout(() => { timedOut = true; reject(new Error('capture_owner_unavailable')); }, 15000);
                function receive(event) {
                    if (event.origin !== root.location.origin || event.source !== root.opener || !event.data || event.data.type !== 'neko-voice-enrollment-stopped' || event.data.operationId !== id) return;
                    root.clearTimeout(timer); root.clearTimeout(retire); root.removeEventListener('message', receive);
                    if (timedOut || at !== epoch) {
                        if (event.data.token) {
                            root.opener.postMessage({ type: 'neko-voice-enrollment-release', operationId: id, token: event.data.token }, root.location.origin);
                            hooks.request('/audio/check/isolation/release', { method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: event.data.token }) }).catch(() => {});
                        }
                        reject(new Error('capture_cancelled'));
                        return;
                    }
                    if (event.data.stopped === true && at === epoch && event.data.token) { isolationToken = event.data.token; resolve(); } else reject(new Error('capture_cancelled'));
                }
                root.addEventListener('message', receive);
                root.opener.postMessage({ type: 'neko-voice-enrollment-prepare', operationId: id }, root.location.origin);
            }); } catch (error) {
                if (at !== epoch) throw error;
                // Silence from an opener is never proof of inactivity. Only the
                // server can issue this fallback after checking every producer.
                await inactiveTicket(id, at);
            }
            isolationId = id;
        }
        async function releaseIsolation(owned) {
            if (!owned || !owned.token) return;
            if (isolationId === owned.id && isolationToken === owned.token) { isolationId = null; isolationToken = null; }
            let releasing;
            if (root.nekoVoiceEnrollment && !owned.serverOwned) releasing = root.nekoVoiceEnrollment.release({ operationId: owned.id });
            else {
                if (root.opener && !root.opener.closed) root.opener.postMessage({ type: 'neko-voice-enrollment-release', operationId: owned.id, token: owned.token }, root.location.origin);
                releasing = hooks.request('/audio/check/isolation/release', { method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: owned.token }) });
            }
            isolationReleases.add(releasing);
            try { await releasing; }
            finally { isolationReleases.delete(releasing); }
        }
        let closePromise = null;
        function close() {
            if (closePromise) return closePromise;
            pageHidden = true;
            const owned = { id: isolationId, token: isolationToken, serverOwned: isolationServerOwned };
            let timer = null;
            // The close button also uses this hook without a parent deadline.
            // Keep cleanup requests alive, but never treat a timeout as release.
            const deadline = new Promise((_, reject) => {
                timer = root.setTimeout(() => reject(new Error('voice_control_timeout')), 13000);
            });
            closePromise = Promise.race([
                Promise.all([cancelOperation(), releaseIsolation(owned), ...isolationReleases]),
                deadline
            ]).then(() => {}).finally(() => root.clearTimeout(timer));
            return closePromise;
        }
        async function testInput() {
            if (pending || hooks.enrolling()) return;
            const returnFocus = typeof el['input-setup'].contains === 'function' && el['input-setup'].contains(document.activeElement);
            const at = ++epoch;
            accepted = null;
            pending = true;
            trialActive = true;
            requestAbort = new AbortController();
            render();
            let pcm;
            let ownedIsolation = null;
            try {
                await prepareIsolation(at);
                if (at !== epoch) return;
                ownedIsolation = { id: isolationId, token: isolationToken, serverOwned: isolationServerOwned };
                await hooks.microphone();
                if (at !== epoch) return;
                if (fallbackRequired) { fallbackRequired = false; message('voiceIdentity.inputFallback', 'Selected microphone unavailable. Repeat the input test using the displayed device.', true); return; }
                const inputSnapshot = snapshot();
                message('voiceIdentity.inputTesting', 'Recording for three seconds. Say “hello” a few times or speak a short sentence.', false);
                pcm = await hooks.capture(3000);
                if (at !== epoch || inputSnapshot !== snapshot()) return;
                const payload = await hooks.request('/audio/check', {
                    method: 'POST', body: pcm,
                    // Body read (15s) plus audio worker (30s), with IPC margin.
                    timeoutMs: 50000,
                    signal: requestAbort.signal,
                    headers: { 'Content-Type': 'audio/pcm;format=pcm_s16le;rate=48000;channels=1', 'X-Voice-Audio-Contract': 'owner-campplus-desktop-v1', 'X-Voice-Input-Check': isolationToken || '' }
                });
                if (at !== epoch || inputSnapshot !== snapshot()) return;
                if (payload.accepted === true) {
                    accepted = { inputSnapshot, audioContract: payload.audio_contract };
                    inputChangedDuringEnrollment = false;
                    try { localStorage.removeItem('neko_voice_enrollment_input_changed'); } catch (_) {}
                    message('voiceIdentity.inputPassed', 'Input test passed.', false);
                } else {
                    const reason = payload.reason;
                    message('voiceIdentity.inputReason_' + reason, hooks.error(new Error(reason || 'no_speech_detected')), true);
                }
            } catch (error) {
                if (at === epoch) message('voiceIdentity.inputReason_' + (error.name === 'NotAllowedError' ? 'permission_denied' : error.message), hooks.error(error), true);
            } finally {
                if (pcm) new Uint8Array(pcm).fill(0);
                if (at === epoch) hooks.stop('capture_cancelled');
                try { await releaseIsolation(ownedIsolation); } catch (error) { if (at === epoch) { accepted = null; message('voiceIdentity.inputReason_capture_owner_unavailable', hooks.error(error), true); } }
                if (at === epoch) {
                    pending = false; trialActive = false; hooks.pause(); requestAbort = null;
                    if (accepted) {
                        inputSetupRequested = false;
                        inputSetupDismissed = false;
                    }
                    render();
                    if (accepted && returnFocus && el['input-setup'].hidden
                        && (document.activeElement === document.body || el['input-setup'].contains(document.activeElement))) {
                        const hasProfileNow = typeof hooks.hasProfile === 'function' && Boolean(hooks.hasProfile());
                        const reenrollBtn = document.getElementById('voice-identity-reenroll');
                        if (hasProfileNow && reenrollRequested && reenrollBtn && !reenrollBtn.hidden && !reenrollBtn.disabled && typeof reenrollBtn.focus === 'function') {
                            reenrollBtn.focus({ preventScroll: true });
                        } else if (typeof el['input-settings'].focus === 'function') {
                            el['input-settings'].focus();
                        }
                    }
                }
            }
        }
        function operationReason(reason) {
            if (reason === 'runtime_degraded') return t('voiceIdentity.reasonRuntimeDegraded', 'Voice activation is temporarily unavailable; standby audio will not be uploaded.');
            return t('voiceIdentity.resourceReason_' + reason, t('voiceIdentity.resourceRepair', 'Check or repair this resource.'));
        }
        // Resource changes may alter audio processing, so a passed test no
        // longer counts. Replace its "passed" result, which would now mislead.
        function discardTestForResources() {
            if (accepted) message('voiceIdentity.inputRetestAfterResources', 'Resource changes invalidate the passed input test. Repeat the test.', false);
            accepted = null;
        }
        async function runResource(kind) {
            if (pending || operation || hooks.enrolling()) return;
            closeResourceNotice();
            cancelResourceCollapse();
            resourceFeedbackIssue = false;
            const activeEl = document.activeElement;
            const inResourceActions = Boolean(el['resource-actions'] && typeof el['resource-actions'].contains === 'function'
                && el['resource-actions'].contains(activeEl));
            const inDownloadGroup = activeEl === el.download
                || Boolean(el['wake-download-group'] && typeof el['wake-download-group'].contains === 'function'
                    && el['wake-download-group'].contains(activeEl));
            resourceActionReturnFocus = (inResourceActions || inDownloadGroup) ? activeEl : null;
            const enrollmentAllowed = isEnrollmentAllowed();
            if ((kind === 'prepare' || kind === 'repair') && enrollmentAllowed) { inputSetupDismissed = false; }
            const at = ++epoch;
            discardTestForResources(); pending = true;
            resourceFeedback = { epoch: at, kind, phase: 'submitting', progress: null };
            setResourceMessage(
                kind === 'repair'
                    ? t('voiceIdentity.resourceRepairingHelp', 'Downloading and verifying missing voice models, then checking whether they can load. Verified downloads are kept if cancelled.')
                    : enrollmentAllowed
                        ? t('voiceIdentity.resourcePreparingHelp', 'Preparing voice resources. Test your microphone below when loading finishes. The first load may take a little time.')
                        : t('voiceIdentity.resourcePreparing', 'Checking and loading…'),
                { duplicatesProgress: kind !== 'repair' && !enrollmentAllowed }
            );
            requestAbort = new AbortController(); render();
            let ownedOperation = null;
            let completionResult = null;
            try {
                // Reserving an ID cannot load or download anything. Once start
                // is sent we already own its ID, even if the receipt is lost.
                const payload = await hooks.request('/resources/operations', { method: 'POST', signal: requestAbort.signal,
                    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind }) });
                if (typeof payload.operation_id !== 'string' || !payload.operation_id || payload.operation_id.length > 128) throw new Error('invalid_resource_operation');
                ownedOperation = payload.operation_id;
                if (at !== epoch) { hooks.request('/resources/operations/' + encodeURIComponent(ownedOperation) + '/cancel', { method: 'POST', keepalive: true }).catch(() => {}); return; }
                operation = payload.operation_id;
                render();
                await hooks.request('/resources/operations/' + encodeURIComponent(operation) + '/start', { method: 'POST', signal: requestAbort.signal });
                if (at !== epoch) { hooks.request('/resources/operations/' + encodeURIComponent(ownedOperation) + '/cancel', { method: 'POST', keepalive: true }).catch(() => {}); return; }
                resourceFeedback.phase = 'running';
                render(false);
                // Repair may use runtime check/stage/publish (30+240+15s),
                // model download/publish (180+5s), and primary repair (420s).
                // Allow their 890s total plus 70s for retirement and refresh.
                const deadline = Date.now() + (kind === 'repair' ? 960000 : kind === 'download' ? 210000 : 60000);
                while (at === epoch && operation) {
                    const id = operation;
                    const result = await hooks.request('/resources/operations/' + encodeURIComponent(id), { method: 'GET', signal: requestAbort.signal });
                    if (at !== epoch || operation !== id) return;
                    resourceFeedbackIssue = ['failed', 'cancelled'].includes(result.state) || !!result.reason;
                    const pollText = t('voiceIdentity.resourceOperation_' + result.state, result.state || '')
                        + (!result.progress_detail && Number.isFinite(result.progress) ? ' ' + Math.round(result.progress * 100) + '%' : '')
                        + (result.reason ? ' — ' + operationReason(result.reason) : '');
                    setResourceMessage(pollText, {
                        duplicatesProgress: !resourceFeedbackIssue && ['pending', 'queued', 'running', 'succeeded'].includes(result.state)
                    });
                    resourceFeedback.progress = Number.isFinite(result.progress) ? Math.max(0, Math.min(1, result.progress)) : null;
                    resourceFeedback.detail = result.progress_detail || null;
                    render(false);
                    if (['succeeded', 'failed', 'cancelled'].includes(result.state)) {
                        completionResult = result;
                        operation = null;
                        break;
                    }
                    if (Date.now() >= deadline) throw new Error('resource_operation_timeout');
                    await new Promise(resolve => { pollResolve = resolve; pollTimer = root.setTimeout(resolve, 1000); });
                    pollTimer = null; pollResolve = null;
                }
                if (at === epoch) {
                    resourceFeedback.phase = 'confirming';
                    render(false);
                    await refreshResources();
                    if (at === epoch) await hooks.status();
                }
            } catch (error) {
                if (ownedOperation) {
                    try {
                        const result = await hooks.request('/resources/operations/' + encodeURIComponent(ownedOperation) + '/cancel', { method: 'POST', keepalive: true });
                        if (operation === ownedOperation && ['succeeded', 'failed', 'cancelled'].includes(result.state)) operation = null;
                        if (at === epoch && result.committed === true) {
                            completionResult = result;
                            resourceFeedbackIssue = result.state !== 'succeeded' || !!result.reason;
                            setResourceMessage(
                                t('voiceIdentity.resourceOperation_' + result.state, result.state) + (result.reason ? ' — ' + operationReason(result.reason) : ''),
                                { duplicatesProgress: !resourceFeedbackIssue }
                            );
                            render(false);
                            await refreshResources();
                            if (at === epoch) await hooks.status();
                            return;
                        }
                    } catch (cancelError) {
                        // This server never recreates an unknown reservation.
                        // Retirement is not reported as successful cancellation.
                        if (operation === ownedOperation && cancelError.status === 400 && cancelError.message === 'invalid_resource_operation') operation = null;
                    }
                }
                if (at === epoch) {
                    resourceFeedbackIssue = true;
                    setResourceMessage(error.message === 'resource_repair_unavailable'
                        ? [operationReason(error.message), repairDetails()].filter(Boolean).join('\n')
                        : hooks.error(error));
                }
            } finally {
                if (at === epoch) {
                    if (kind === 'repair' && completionResult && completionResult.state === 'succeeded' && !completionResult.reason && !resourceFeedbackIssue) {
                        const unresolved = repairDetails();
                        if (unresolved) { resourceFeedbackIssue = true; setResourceMessage(unresolved); }
                    }
                    resourceMessageDuplicatesProgress = false;
                    pending = false; resourceFeedback = null; requestAbort = null; render();
                    if ((kind === 'prepare' || kind === 'repair') && completionResult && completionResult.state !== 'cancelled') {
                        const needsAttention = completionResult.state !== 'succeeded' || resourceFeedbackIssue || resourcesHintKey() !== 'voiceIdentity.resourcesReady';
                        showResourceNotice(at, needsAttention);
                        if (kind === 'repair' && !needsAttention) scheduleResourceCollapse(at);
                    }
                    if (!completeDialog || !completeDialog.open) {
                        restoreResourceActionFocusIfLost();
                    }
                }
            }
        }
        async function cancelOperation() {
            const id = operation;
            invalidate('voiceIdentity.inputTestRequired');
            if (!id) return;
            const at = epoch;
            pending = true; render();
            try {
                const result = await hooks.request('/resources/operations/' + encodeURIComponent(id) + '/cancel', { method: 'POST', keepalive: true });
                if (operation === id && ['succeeded', 'failed', 'cancelled'].includes(result.state)) operation = null;
                if (at !== epoch || pageHidden) return;
                resourceFeedbackIssue = result.state !== 'succeeded' || !!result.reason;
                setResourceMessage(t('voiceIdentity.resourceOperation_' + result.state, result.state || '')
                    + (result.reason ? ' — ' + operationReason(result.reason) : ''));
                await refreshResources();
                if (at === epoch) await hooks.status();
            } catch (error) {
                if (operation === id && error.status === 400 && error.message === 'invalid_resource_operation') operation = null;
                if (at === epoch) { resourceFeedbackIssue = true; setResourceMessage(hooks.error(error)); }
            } finally { if (at === epoch) { pending = false; render(); } }
        }
        function isElementVisibleInViewport(node) {
            if (!node || typeof node.getBoundingClientRect !== 'function') return true;
            const rect = node.getBoundingClientRect();
            const vh = root.innerHeight || (document.documentElement && document.documentElement.clientHeight) || 0;
            if (vh <= 0) return true;
            if (rect.top < 0 || rect.bottom > vh) return false;
            let parent = node.parentElement;
            while (parent && parent !== document.body && parent !== document.documentElement) {
                if (typeof root.getComputedStyle === 'function' && typeof parent.getBoundingClientRect === 'function') {
                    const overflowY = root.getComputedStyle(parent).overflowY;
                    if ((overflowY === 'auto' || overflowY === 'scroll') && parent.scrollHeight > parent.clientHeight) {
                        const pRect = parent.getBoundingClientRect();
                        if (rect.top < pRect.top || rect.bottom > pRect.bottom) return false;
                    }
                }
                parent = parent.parentElement;
            }
            return true;
        }
        function revealFocusedControlAfterExpand(control) {
            if (!control) return;
            const revealIfNeeded = () => {
                if (el['input-setup'].hidden) return;
                if (document.activeElement !== control) return;
                if (!isElementVisibleInViewport(control) && typeof control.scrollIntoView === 'function') {
                    const reduced = typeof root.matchMedia === 'function' && root.matchMedia('(prefers-reduced-motion: reduce)').matches;
                    control.scrollIntoView({ block: 'nearest', behavior: reduced ? 'auto' : 'smooth' });
                }
            };
            if (root.NekoUI && typeof root.NekoUI.waitTransition === 'function') {
                root.NekoUI.waitTransition(el['input-setup'], { property: 'block-size' }).then(revealIfNeeded);
            } else {
                revealIfNeeded();
            }
        }
        function openInputSetup({ forReenroll = false } = {}) {
            if (pending || operation || hooks.enrolling() || !resources || resources.can_enroll !== true || !isEnrollmentAllowed()) {
                return false;
            }
            cancelResourceCollapse();
            inputSetupDismissed = false;
            inputSetupRequested = true;
            if (forReenroll) reenrollRequested = true;
            render();
            const focusTarget = forReenroll ? el.test : (micSelectControl ? micSelectControl.element : el.microphone);
            if (focusTarget && typeof focusTarget.focus === 'function') {
                focusTarget.focus({ preventScroll: true });
            }
            revealFocusedControlAfterExpand(focusTarget);
            return true;
        }
        el.test.addEventListener('click', testInput);
        el['input-settings'].addEventListener('click', () => {
            openInputSetup({ forReenroll: false });
        });
        el['input-close'].addEventListener('click', () => {
            if (pending || operation || trialActive || hooks.enrolling()) return;
            inputSetupRequested = false;
            inputSetupDismissed = true;
            reenrollRequested = false;
            render();
            if (typeof el['input-settings'].focus === 'function') el['input-settings'].focus({ preventScroll: true });
        });
        el['test-cancel'].addEventListener('click', () => invalidate('voiceIdentity.inputTestRequired'));
        el.prepare.addEventListener('click', () => runResource('prepare'));
        el.download.addEventListener('click', () => runResource('download'));
        // Let the backend validate its repair capability. A discovery snapshot
        // cannot rule out repair of an existing but unusable model. Keep an
        // unsupported installation's reason here instead of opening raw docs.
        el.repair.addEventListener('click', () => runResource('repair'));
        el['resource-cancel'].addEventListener('click', () => (operation ? cancelOperation().catch(() => {}) : Promise.resolve()));
        el['wake-enable'].addEventListener('change', async () => {
            if (pending || hooks.enrolling()) return;
            const desired = el['wake-enable'].checked;
            const at = ++epoch;
            discardTestForResources();
            requestAbort = new AbortController();
            pending = true; render();
            try { await hooks.request('/resources/wake-word/preference', { method: 'POST', signal: requestAbort.signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled: desired }) }); if (at === epoch) await refreshResources(); }
            catch (error) { if (at === epoch) { resourceFeedbackIssue = true; setResourceMessage(hooks.error(error)); } }
            finally { if (at === epoch) { pending = false; requestAbort = null; render(); } }
        });
        el.microphone.addEventListener('change', () => { selectedId = el.microphone.value; try { localStorage.setItem('neko_selected_microphone', selectedId); } catch (_) {} syncMicSelect(); invalidate('voiceIdentity.inputChanged'); });
        el.gain.addEventListener('input', () => {
            if (el['gain-value']) el['gain-value'].textContent = displayedGainDb() + ' dB';
        });
        el.gain.addEventListener('change', () => { gainDb = root.nekoMicrophoneInput.gain(el.gain.value); try { localStorage.setItem('neko_mic_gain_db', String(gainDb)); } catch (_) {} invalidate('voiceIdentity.inputChanged'); });
        root.addEventListener('storage', event => {
            if (!['neko_selected_microphone', 'neko_mic_gain_db', 'neko_noise_reduction'].includes(event.key)) return;
            try { selectedId = localStorage.getItem('neko_selected_microphone') || ''; gainDb = root.nekoMicrophoneInput.gain(localStorage.getItem('neko_mic_gain_db')); } catch (_) {}
            el.microphone.value = selectedId;
            syncMicSelect();
            el.gain.value = String(gainDb);
            if (hooks.enrolling()) {
                enumerate().catch(() => {});
                inputChangedDuringEnrollment = true;
                try { localStorage.setItem('neko_voice_enrollment_input_changed', '1'); } catch (_) {}
                accepted = null;
                message('voiceIdentity.inputChanged', 'Input settings changed. Cancel enrollment and repeat the input test.');
                render();
                return;
            }
            invalidate('voiceIdentity.inputChanged');
            enumerate().catch(() => {});
        });
        root.addEventListener('localechange', () => {
            if (wakeCheckControl && wakeCheckControl.title) {
                wakeCheckControl.title.textContent = t('voiceIdentity.wakeEnable', wakeCheckControl.title.textContent);
            }
            if (actualLabel) el['actual-device'].textContent = actualLabel;
            if (fallbackShown) el['input-notice'].textContent = t('voiceIdentity.inputFallback', 'Selected microphone unavailable. Using the displayed device; repeat the input test.');
            if (currentMessage) message(currentMessage.key, currentMessage.fallback, currentMessage.error);
            if (resources) {
                renderResourceList(resources.resources);
            }
            syncMicSelect({ forceOptions: true });
            enumerate().catch(() => {}); render();
        });
        if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) navigator.mediaDevices.addEventListener('devicechange', async () => {
            // Trial tracks have already been released. A default-device change
            // still invalidates that saved input proof, even without a live track.
            if (accepted && !hooks.enrolling()) invalidate('voiceIdentity.inputChanged');
            const stream = hooks.stream();
            const at = epoch;
            try {
                const devices = await navigator.mediaDevices.enumerateDevices();
                if (at !== epoch || stream !== hooks.stream()) return;
                const track = root.nekoMicrophoneInput.liveTrack(stream);
                const actualId = track && typeof track.getSettings === 'function' && track.getSettings().deviceId;
                const ids = devices.filter(device => device.kind === 'audioinput').map(device => device.deviceId);
                if (stream && (!track || (actualId && !ids.includes(actualId)) || (selectedId && !ids.includes(selectedId)))) invalidate('voiceIdentity.inputReason_microphone_unavailable');
                await enumerate();
            } catch (_) { if (at === epoch && stream) invalidate('voiceIdentity.inputReason_microphone_unavailable'); }
        });
        root.addEventListener('pagehide', () => {
            pageHidden = true;
            if (setupFeedbackTimer !== null) root.clearTimeout(setupFeedbackTimer);
            setupFeedbackTimer = null;
            cancelOperation().catch(() => {});
            if (isolationId && root.nekoVoiceEnrollment) root.nekoVoiceEnrollment.release({ operationId: isolationId }).catch(() => {});
            if (isolationToken) {
                if (root.opener && !root.opener.closed) root.opener.postMessage({ type: 'neko-voice-enrollment-release', operationId: isolationId, token: isolationToken }, root.location.origin);
                hooks.request('/audio/check/isolation/release', { method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: isolationToken }) }).catch(() => {});
            }
            isolationId = null; isolationToken = null;
            if (pollTimer !== null) root.clearTimeout(pollTimer);
        });
        root.addEventListener('pageshow', () => { pageHidden = false; closePromise = null; render(false); });
        if (root.opener && !root.opener.closed) {
            root.opener.postMessage({ type: 'neko-voice-enrollment-opened', operationId: root.nekoMicrophoneInput.operationId() }, root.location.origin);
        }
        enumerate().catch(() => {});
        // The single enrollment gate; canStart and the button hint both read it.
        function startHintKey() {
            if (pending) return 'voiceIdentity.setupBusy';
            if (!resources || resources.can_enroll !== true) return resourcesHintKey();
            if (!accepted || accepted.inputSnapshot !== snapshot()) return 'voiceIdentity.inputTestRequired';
            return 'voiceIdentity.enrollmentReady';
        }
        return {
            refreshResources, receivedStream, close, controls: () => render(false), isPending: () => pending,
            startHintKey,
            canStart: () => startHintKey() === 'voiceIdentity.enrollmentReady',
            canOpenInputSetup: () => Boolean(resources && resources.can_enroll === true && !pending && !operation && isEnrollmentAllowed()),
            openInputSetup,
            isReenrollReady: () => Boolean(reenrollRequested && startHintKey() === 'voiceIdentity.enrollmentReady'),
            clearReenrollIntent: () => { reenrollRequested = false; },
            canResume: () => !inputChangedDuringEnrollment,
            requireTest: () => message('voiceIdentity.inputTestRequired', 'Complete the input test before enrollment.', true),
            contractChanged: () => { accepted = null; message('voiceIdentity.inputChanged', 'Input settings changed. Repeat the input test.', true); render(); },
            updateMeter: rms => { el.meter.value = Math.min(1, rms * 8); },
            deviceLost: () => invalidate('voiceIdentity.inputReason_microphone_unavailable'),
            audioContract: () => accepted && accepted.audioContract
        };
    };
})(window);
