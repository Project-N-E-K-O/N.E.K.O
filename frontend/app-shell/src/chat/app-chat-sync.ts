/* Opt-in sync controls and foreground wake; chat history stays with the chat host. */
type SyncChannel = { lastError?: string; status?: string; lastSuccessAt?: number };
type SyncBinding = {
    enabled?: boolean;
    writerRecoveryRequired?: boolean;
    localMemoryDiagnostics?: string[];
    longTermWipe?: { bindingId: string; generation: number; revision: number; completedAt: number; choice?: 'apply' | 'keep' | null };
    channelStatus?: Record<string, SyncChannel>;
    profile?: { conflict?: boolean; dirty?: boolean; pending?: boolean; apply_pending?: boolean };
    pendingOriginals?: number;
    pendingDeletions?: number;
    lastSyncError?: string;
};
type SyncStatus = {
    writerRecoveryRequired?: boolean;
    characters: Array<{
        displayName: string;
        characterSyncId: string;
        binding?: SyncBinding;
        syncSetupError?: string;
        syncSetupDiagnostic?: string;
        syncEnabled?: boolean;
        syncPending?: boolean;
    }>;
};
type ModelStatus = {
    candidate?: { name: string; path: string; token: string };
    pending?: boolean;
    conflict?: boolean;
    failed?: boolean;
};
type ChannelRow = { name: string; tone: 'ok' | 'warn' | 'off'; label: string; details: string[] };
type StatusFlight = { name: string; epoch: number; promise: Promise<boolean> };
type ChatHost = { getState(): { messages?: Array<{ status?: string; turnId?: string }> } };
interface SyncHost {
    t(key: string, values?: Record<string, unknown>): string;
    lanlan_config?: { lanlan_name?: string };
    _currentCatgirl?: string;
    appState?: {
        isSwitchingCatgirl?: boolean;
        _switchAttemptCounter?: number;
        assistantTurnCompletedId?: string;
        assistantTurnSettledId?: string;
        assistantTurnId?: string;
        assistantTurnAwaitingBubble?: boolean;
        isPlaying?: boolean;
        isRecording?: boolean;
        voiceChatActive?: boolean;
        voiceStartPending?: boolean;
        userRecentSpeechTime?: number;
        pendingTextTurnSubmitAt?: number;
    };
    __nekoTemporaryAvatarOverrideActive?: boolean;
    __nekoTemporaryAvatarOverrideToken?: number;
    _isProcessingRealisticQueue?: boolean;
    NekoSpeechPlaybackState?: { active?: boolean };
    reactChatWindowHost?: ChatHost;
    appInterpage?: { handleMemoryEdited(name: string, options: { silent: boolean }): unknown };
    isMicStarting?: boolean;
    live2dManager?: {
        _lastLoadedModelPath?: string;
        _modelLoadState?: string;
        getCurrentModel?(): unknown;
    };
    handleModelReload?(name: string, options: {
        suppressToast: boolean;
        throwOnError?: boolean;
        preservePreviousUntilLoaded?: boolean;
        temporaryConfig?: { model_type: 'live2d'; live3d_sub_type: ''; model_path: string };
    }): Promise<boolean | void>;
    showStatusToast?(message: string, duration: number): void;
    nekoChatSync?: {
        openSettings(name?: string): Promise<void>;
        describeError(error: unknown): string;
        notifyMediaChanged(): Promise<void>;
        requestMemoryRefresh(name: string): void;
    };
}

export function init(): void {
    'use strict';
    const syncHost = window as unknown as SyncHost;
    let activeUid: string | null = null;
    let modelFlight: boolean | null = null;
    let dialog: HTMLDialogElement;
    let settingsCharacterName: string | null = null;
    let statusNode: HTMLElement;
    let statusView: HTMLElement & { _shown?: string };
    let recoveryFooter: HTMLElement;
    let wipePanel: HTMLElement & { _shown?: string };
    var operationRunning = false;
    var installationRecoveryRequired = false;
    var writerRecoveryRequired = false;
    var foregroundWakeRunning = false;
    let settingsEpoch = 0;
    let statusFlight: StatusFlight | null = null;
    let settingsTimer: number | null = null;
    var modelActionRunning = false, wipeActionRunning = false, recoveryNotice = '', actionError = '';

    function text(key: string, values?: Record<string, unknown>) {
        // All visible labels use the same eight-locale namespace.
        return syncHost.t ? syncHost.t('chatSync.' + key, values || {}) : key;
    }

    function describeError(error: unknown) {
        // Only fixed adapter codes reach diagnostics; arbitrary errors may contain credentials.
        const messages: Record<string, string> = {
            chat_sync_account_mismatch: 'errorAccountMismatch',
            chat_sync_writer_recovery_required: 'errorWriterRecovery',
            chat_sync_login_required: 'loginRequired',
            chat_sync_session_changed: 'errorSessionChanged',
            chat_sync_session_unavailable: 'errorSessionUnavailable',
            chat_sync_unavailable: 'errorUnavailable',
            chat_sync_network_unavailable: 'errorNetwork',
            chat_sync_internal_error: 'errorInternal',
            invalid_chat_sync_response: 'errorInternal',
            chat_sync_pull_timeout: 'errorNetwork',
            long_term_memory_capacity_exceeded: 'errorLongTermCapacity',
            long_term_memory_evidence_capacity_exceeded: 'errorLongTermEvidenceCapacity',
            long_term_memory_incoming_pending: 'errorLongTermPending',
            long_term_memory_wipe_blocked: 'errorLongTermWipeBlocked',
            long_term_memory_wipe_changed: 'errorLongTermWipeChanged',
            long_term_archive_subject_unavailable: 'errorArchiveSubject',
            recent_write_receipt_conflict: 'errorRecentWriteUnconfirmed',
            invalid_recent_write_receipt: 'errorRecentWriteUnconfirmed',
            recent_memory_file_unreadable: 'errorRecentFileUnreadable',
            chat_sync_retry_later: 'errorRetryLater',
            long_term_memory_conflict_unresolved: 'errorRetryLater',
            long_term_memory_upload_refused: 'errorRetryLater',
            long_term_memory_upload_unsupported: 'errorRetryLater',
            chat_sync_closing: 'errorUnavailable',
            chat_sync_service_rejected: 'errorServiceRejected',
            cloud_model_upload_unavailable: 'errorServiceRejected',
            cloud_model_download_unavailable: 'errorServiceRejected',
            chat_sync_binding_changed: 'errorBindingChanged',
            chat_sync_delete_bound_forbidden: 'cloudDeleteBoundForbidden',
            chat_sync_not_enabled: 'profileNeedsBinding',
            chat_sync_character_not_found: 'errorBindingChanged',
            character_profile_changed: 'errorProfileChanged',
            character_profile_name_conflict: 'cloudNameConflict',
            character_profile_unsupported_value: 'profileUnsupported',
            character_profile_conflict: 'profileConflict',
            profile_revision_conflict: 'profileConflict'
        };
        const code = typeof error === 'string' ? error : (error as Error | null)?.message;
        if (!code || !Object.prototype.hasOwnProperty.call(messages, code)) return text('errorUnknown');
        return text('errorDetail', { message: text(messages[code]), code: code });
    }

    // Local diagnostics that report something done, not something wrong: shown as they
    // are, without the error wording and code.
    const notices: Record<string, string> = { long_term_memory_evidence_trimmed: 'noticeLongTermEvidenceTrimmed' };

    function characterName() {
        // Resolve the current local profile, then use its persisted UID from the API.
        return settingsCharacterName || syncHost.lanlan_config && syncHost.lanlan_config.lanlan_name || syncHost._currentCatgirl || '';
    }

    async function api<T = unknown>(path: string, method?: string, body?: unknown): Promise<T> {
        // Only the local backend handles OAuth; the browser never receives its bearer.
        var response;
        try { response = await fetch('/api/chat-sync' + path, {
            method: method || 'GET', cache: 'no-store',
            headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
            body: body === undefined ? undefined : JSON.stringify(body)
        }); } catch (_) { throw new Error('chat_sync_network_unavailable'); }
        var result;
        try { result = await response.json(); }
        catch (error) {
            // A fresh body may fail in transit after fetch has received its headers.
            var interrupted = error && ((error as Error).name === 'TypeError' || (error as Error).name === 'AbortError');
            throw new Error(interrupted ? 'chat_sync_network_unavailable' : 'chat_sync_internal_error');
        }
        if (!response.ok) throw new Error(result && typeof result.detail === 'string' ? result.detail : 'chat_sync_internal_error');
        return result;
    }

    // The whole report stays in the role="status" paragraph, one sentence per line. When it
    // names channels, the same report is drawn as rows and the paragraph is kept for screen
    // readers only (chat_sync.css hides it next to a visible view).
    function showStatus(lines: string[], rows: ChannelRow[] = [], notes: string[] = []) {
        statusNode.textContent = lines.join('\n');
        statusView.hidden = !rows.length;
        const shown = JSON.stringify([rows, notes]);
        if (!rows.length || statusView._shown === shown) return;
        statusView._shown = shown;
        statusView.replaceChildren();
        const card = document.createElement('div');
        card.className = 'chat-sync-channels nk-card nk-popup__body';
        rows.forEach(function (row) {
            const channel = document.createElement('div');
            channel.className = 'chat-sync-channel';
            const line = document.createElement('div');
            line.className = 'nk-popup__row';
            const name = document.createElement('span');
            name.className = 'chat-sync-channel-name';
            name.textContent = row.name;
            line.appendChild(name);
            const state = document.createElement('span');
            state.className = 'chat-sync-channel-state is-' + row.tone;
            state.textContent = row.label;
            line.appendChild(state);
            channel.appendChild(line);
            row.details.forEach(function (detail) {
                const reason = document.createElement('p');
                reason.className = 'chat-sync-channel-detail';
                reason.textContent = detail;
                channel.appendChild(reason);
            });
            card.appendChild(channel);
        });
        statusView.appendChild(card);
        if (notes.length) {
            const say = document.createElement('p');
            say.className = 'chat-sync-notes nk-popup__say';
            say.textContent = notes.join('\n');
            statusView.appendChild(say);
        }
    }

    function canRecover() {
        return !!(activeUid ? writerRecoveryRequired : installationRecoveryRequired);
    }

    function updateControls() {
        const recover = dialog.querySelector<HTMLButtonElement>('[data-sync-action="recover"]')!;
        const recoverable = canRecover();
        recover.disabled = operationRunning || !recoverable;
        recover.setAttribute('aria-busy', String(operationRunning));
        // Nothing to recover: the action and its explanation leave with the footer.
        recoveryFooter.hidden = !recoverable && !operationRunning;
    }

    function currentSettings(name: string, epoch: number) {
        return dialog && dialog.open && settingsEpoch === epoch && characterName() === name;
    }

    function refreshStatus(afterWrite?: boolean): Promise<boolean> {
        var name = characterName(), epoch = settingsEpoch;
        if (statusFlight && statusFlight.epoch === epoch && statusFlight.name === name) {
            if (!afterWrite) return statusFlight.promise;
            // A read admitted before a write cannot acknowledge that write's result.
            return statusFlight.promise.catch(function () {}).then(function () {
                if (!currentSettings(name, epoch)) return false;
                return refreshStatus();
            });
        }
        const flight: StatusFlight = { epoch, name, promise: readStatus(name, epoch).finally(function () {
            if (statusFlight === flight) statusFlight = null;
        }) };
        statusFlight = flight;
        return flight.promise;
    }

    // Another device's version would delete most of the memory here. The user decides for exactly that version.
    function renderWipeChoice(name: string, epoch: number, wipe: SyncBinding['longTermWipe']) {
        const uid = activeUid;
        const shown = wipe && uid ? JSON.stringify([epoch, uid, wipe.bindingId, wipe.generation, wipe.revision, wipe.completedAt, wipe.choice || null]) : '';
        // An unchanged background read keeps focus and listeners.
        if ((wipePanel._shown || '') === shown) return;
        wipePanel._shown = shown;
        wipePanel.replaceChildren();
        if (!wipe || !uid) return;
        const question = document.createElement('p');
        question.textContent = text(wipe.choice ? 'wipeChosen' : 'wipeQuestion');
        wipePanel.appendChild(question);
        const choices: Array<['keep' | 'apply', string]> = [['keep', 'wipeKeep'], ['apply', 'wipeApply']];
        choices.forEach(function (entry) {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'chat-sync-button nk-btn nk-btn--' + (entry[0] === 'keep' ? 'primary' : 'secondary');
            button.textContent = text(entry[1]);
            button.disabled = wipe.choice === entry[0];
            button.addEventListener('click', async function () {
                const current = function () { return currentSettings(name, epoch) && activeUid === uid; };
                if (!current() || wipeActionRunning) return;
                wipeActionRunning = true;
                actionError = '';
                button.disabled = true;
                try {
                    await api('/characters/' + uid + '/long-term-memory/wipe-decision', 'POST',
                        { choice: entry[0], bindingId: wipe.bindingId, generation: wipe.generation,
                            revision: wipe.revision, completedAt: wipe.completedAt });
                } catch (error) {
                    if (current()) actionError = describeError(error);
                    button.disabled = false;
                } finally { wipeActionRunning = false; }
                if (!current()) return;
                await refreshStatus(true).catch(function (error) {
                    if (current()) showStatus([actionError, describeError(error)].filter(Boolean));
                });
            });
            wipePanel.appendChild(button);
        });
    }

    function onHomePage() {
        return !!syncHost.live2dManager && typeof syncHost.handleModelReload === 'function';
    }

    // The question itself sits in the sync dialog, which nobody opens unprompted, while uploads and new
    // memories wait for the answer. The home page therefore says so until it is answered or closed.
    let wipeNotice: HTMLElement | null = null, wipeNoticeKey = '';
    let waitingWipes: Array<{ name: string; key: string }> = [];
    const closedWipeNotices = new Set<string>();
    let statusAsked = 0, statusShown = 0;

    // The home page and the open dialog read the same status. An answer that comes back after
    // a later one was shown is outdated and must not bring a settled notice back.
    async function fetchStatus() {
        const asked = ++statusAsked;
        const state = await api<SyncStatus>('/status');
        if (asked > statusShown) {
            statusShown = asked;
            renderWipeNotice(state);
        }
        return state;
    }

    function renderWipeNotice(state?: SyncStatus) {
        if (!onHomePage() || !document.body) return;
        if (state) {
            waitingWipes = [];
            state.characters.forEach(function (role) {
                const wipe = role.binding && role.binding.enabled ? role.binding.longTermWipe : undefined;
                if (!wipe || wipe.choice) return;
                waitingWipes.push({ name: role.displayName, key: JSON.stringify(
                    [role.characterSyncId, wipe.bindingId, wipe.generation, wipe.revision, wipe.completedAt]) });
            });
        }
        const open = waitingWipes.filter(function (item) { return !closedWipeNotices.has(item.key); });
        const next = open.find(function (item) { return item.name === liveCharacterName(); }) || open[0];
        // An unchanged background read keeps focus and listeners. A rename changes the text and what the button opens.
        const shown = next ? JSON.stringify([next.key, next.name]) : '';
        if (wipeNotice && next && wipeNoticeKey === shown) return;
        if (wipeNotice) wipeNotice.remove();
        wipeNotice = null;
        if (!next) return;
        wipeNoticeKey = shown;
        wipeNotice = document.createElement('aside');
        wipeNotice.id = 'neko-memory-sync-notice';
        // The desktop shell treats .neko-dialog elements as clickable.
        wipeNotice.className = 'neko-dialog nk-glass--sky';
        wipeNotice.setAttribute('role', 'status');
        const mark = document.createElement('span');
        mark.className = 'neko-notice-mark';
        mark.setAttribute('aria-hidden', 'true');
        mark.dataset.kind = 'warn';
        mark.innerHTML = '<svg class="nk-icon" data-nk-icon="cloud-alert" aria-hidden="true"></svg>';
        const message = document.createElement('span');
        message.className = 'neko-notice-action-text';
        message.textContent = text('wipeNotice', { name: next.name });
        const decide = document.createElement('button');
        decide.type = 'button';
        decide.className = 'nk-btn nk-btn--secondary nk-btn--sm';
        decide.textContent = text('wipeNoticeOpen');
        decide.addEventListener('click', function () { void syncHost.nekoChatSync!.openSettings(next.name); });
        const close = document.createElement('button');
        close.type = 'button';
        close.className = 'nk-popup__close';
        close.setAttribute('aria-label', text('close'));
        close.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="x" aria-hidden="true"></svg>';
        close.addEventListener('click', function () { closedWipeNotices.add(next.key); renderWipeNotice(); });
        [mark, message, decide, close].forEach(function (node) { wipeNotice!.appendChild(node); });
        document.body.appendChild(wipeNotice);
        window.NekoIcons?.hydrate(wipeNotice);
    }

    async function readStatus(name: string, epoch: number): Promise<boolean> {
        var state = await fetchStatus();
        if (!currentSettings(name, epoch)) return false;
        const role = state.characters.find(function (item) { return item.displayName === name; });
        if (activeUid !== (role ? role.characterSyncId : null)) actionError = '';
        activeUid = role ? role.characterSyncId : null;
        const binding = role && role.binding;
        installationRecoveryRequired = !!state.writerRecoveryRequired;
        writerRecoveryRequired = !!(installationRecoveryRequired || (binding && binding.writerRecoveryRequired));
        if (writerRecoveryRequired) recoveryNotice = '';
        const modelPanel = dialog.querySelector<HTMLElement & { _syncStatus?: string }>('[data-sync-model]');
        let modelStatus: ModelStatus = {};
        let modelReadError: Error | null = null;
        if (modelPanel && activeUid && binding && binding.enabled) {
            try { modelStatus = await api<ModelStatus>('/characters/' + activeUid + '/model-sync'); }
            catch (error) { modelReadError = error as Error; }
            if (!currentSettings(name, epoch)) return false;
        }
        var diagnostics = binding && binding.localMemoryDiagnostics || [];
        var isNotice = function (code: string) { return Object.prototype.hasOwnProperty.call(notices, code); };
        const channels = binding && binding.channelStatus;
        const rows: ChannelRow[] = [], lines: string[] = [], notes: string[] = [], channelErrors = new Set<string | undefined>(), assignedDiagnostics = new Set<string>();
        if (channels && binding && role) {
            [['pull', 'channelRecent'], ['long_term', 'channelLongTerm'], ['profile', 'channelProfile'], ['model', 'channelModel']]
                .forEach(function (entry) {
                    const channel = channels[entry[0]] || {}, localErrors: string[] = [];
                    var incomingPending = entry[0] === 'long_term' && diagnostics.includes('long_term_memory_incoming_pending');
                    diagnostics.filter(function (code) {
                        return !isNotice(code) && (entry[0] === 'pull' ? code.startsWith('recent_')
                            : entry[0] === 'long_term' && code.startsWith('long_term_'));
                    }).forEach(function (code) {
                        if (code !== 'long_term_memory_incoming_pending') localErrors.push(code);
                        assignedDiagnostics.add(code);
                    });
                    if (channel.lastError) { localErrors.unshift(channel.lastError); channelErrors.add(channel.lastError); }
                    if (entry[0] === 'profile' && binding.profile && binding.profile.conflict) localErrors.push('character_profile_conflict');
                    if (entry[0] === 'model' && modelReadError) localErrors.push(modelReadError.message);
                    var needsModelChoice = entry[0] === 'model' && (modelStatus.conflict || modelStatus.failed);
                    var pendingWork = (entry[0] === 'pull' && (binding.pendingOriginals || binding.pendingDeletions))
                        || incomingPending
                        || (entry[0] === 'model' && (modelStatus.candidate || modelStatus.pending))
                        || (entry[0] === 'profile' && binding.profile &&
                            (binding.profile.dirty || binding.profile.pending || binding.profile.apply_pending));
                    var label = writerRecoveryRequired ? 'channelPaused'
                        : !binding.enabled ? (role.syncEnabled || role.syncPending ? 'channelWaiting' : 'channelDisabled')
                        : localErrors.length || needsModelChoice ? 'channelError' : pendingWork ? 'channelWaiting'
                        : channel.status === 'success' && channel.lastSuccessAt != null ? 'channelSuccess' : 'channelWaiting';
                    const details: string[] = label === 'channelError' ? Array.from(new Set(localErrors)).map(describeError) : [];
                    if (incomingPending && label === 'channelWaiting') details.push(describeError('long_term_memory_incoming_pending'));
                    rows.push({ name: text(entry[1]), label: text(label), details: details,
                        tone: label === 'channelSuccess' ? 'ok' : label === 'channelError' || label === 'channelPaused' ? 'warn' : 'off' });
                    lines.push(text('channelStatus', {channel: text(entry[1]), status: text(label)}), ...details);
                });
        }
        var errors = [role && role.syncSetupError, role && role.syncSetupDiagnostic,
            binding && !channelErrors.has(binding.lastSyncError) && binding.lastSyncError,
            !channels && modelReadError && modelReadError.message]
            .concat(diagnostics.filter(function (code) { return !isNotice(code) && !assignedDiagnostics.has(code); })).filter(Boolean);
        notes.push(...Array.from(new Set(errors)).map(describeError));
        if (recoveryNotice) notes.push(recoveryNotice);
        else if (writerRecoveryRequired) notes.push(text('writerRecoveryRequired'));
        // Rows without a problem say this already; only the text report spells it out.
        if (!notes.length) lines.push(text('recoveryNotRequired'));
        if (actionError) notes.push(actionError);
        Array.from(new Set(diagnostics.filter(isNotice))).forEach(function (code) { notes.push(text(notices[code])); });
        if (binding && (binding.pendingOriginals || binding.pendingDeletions)) {
            notes.push(text('pending', { originals: binding.pendingOriginals || 0, deletions: binding.pendingDeletions || 0 }));
        }
        showStatus(lines.concat(notes), rows, notes);
        updateControls();
        renderWipeChoice(name, epoch, binding && binding.enabled ? binding.longTermWipe : undefined);
        if (modelPanel) {
            // Preserve focus and listeners when a background read finds the same choices.
            var signature = JSON.stringify([epoch, activeUid, !!(binding && binding.enabled), !!modelStatus.conflict, !!modelStatus.failed]);
            if (modelPanel._syncStatus === signature) return true;
            modelPanel._syncStatus = signature;
            modelPanel.replaceChildren();
            if (activeUid && binding && binding.enabled) {
                var modelUid = activeUid;
                function modelButton(key: string, action: 'local' | 'cloud' | 'retry') {
                    var button = document.createElement('button');
                    button.type = 'button';
                    button.className = 'chat-sync-button nk-btn nk-btn--' + (action === 'local' ? 'secondary' : 'primary');
                    button.textContent = syncHost.t('cloudModel.' + key);
                    button.addEventListener('click', async function () {
                        if (!currentSettings(name, epoch) || activeUid !== modelUid || modelActionRunning) return;
                        modelActionRunning = true;
                        actionError = '';
                        button.disabled = true;
                        try {
                            await api('/characters/' + modelUid + '/model-sync-action', 'POST', { action: action });
                            if (currentSettings(name, epoch) && activeUid === modelUid) {
                                await refreshStatus(true).catch(function (error) {
                                    if (currentSettings(name, epoch) && activeUid === modelUid) showStatus([describeError(error)]);
                                });
                            }
                        }
                        catch (error) {
                            if (currentSettings(name, epoch) && activeUid === modelUid) {
                                actionError = describeError(error);
                                showStatus([actionError]);
                            }
                        }
                        finally { button.disabled = false; modelActionRunning = false; }
                    });
                    modelPanel!.appendChild(button);
                }
                if (modelStatus.conflict) {
                    var description = document.createElement('p'); description.textContent = syncHost.t('cloudModel.conflict'); modelPanel.appendChild(description);
                    modelButton('keepLocal', 'local'); modelButton('useCloud', 'cloud');
                } else if (modelStatus.failed) {
                    var failure = document.createElement('p'); failure.textContent = syncHost.t('cloudModel.failed'); modelPanel.appendChild(failure);
                    modelButton('retry', 'retry');
                }
            }
        }
        return true;
    }

    function stopSettingsRefresh() {
        if (settingsTimer !== null) window.clearInterval(settingsTimer);
        settingsTimer = null;
    }

    function refreshOpenSettings() {
        if (!dialog || !dialog.open || document.visibilityState === 'hidden' || operationRunning || modelActionRunning || wipeActionRunning) return;
        var name = characterName(), epoch = settingsEpoch;
        return refreshStatus().catch(function (error) {
            if (currentSettings(name, epoch)) showStatus([actionError, describeError(error)].filter(Boolean));
        });
    }

    function startSettingsRefresh() {
        if (settingsTimer === null && dialog && dialog.open) settingsTimer = window.setInterval(refreshOpenSettings, 5000);
    }

    async function recoverSync() {
        if (operationRunning || !dialog.open || !canRecover()) return;
        var requestedName = characterName(), requestedUid = activeUid, epoch = settingsEpoch;
        operationRunning = true;
        actionError = ''; recoveryNotice = '';
        updateControls();
        try {
            if (!await refreshStatus() || !currentSettings(requestedName, epoch)
                    || activeUid !== requestedUid || !canRecover()) return;
            showStatus([text('working')]);
            var path = requestedUid ? '/characters/' + requestedUid + '/recovery/preview' : '/recovery/preview';
            var recovered = await api<{ deletions: { count: number } }>(path, 'POST');
            if (!currentSettings(requestedName, epoch) || activeUid !== requestedUid) return;
            var statusReadError = null;
            await refreshStatus(true).catch(function (error) { statusReadError = error; });
            if (!currentSettings(requestedName, epoch) || activeUid !== requestedUid) return;
            var outcome = [text('recoveryChecked')];
            // Earlier local deletions that never reached the cloud stay local only.
            var kept = recovered.deletions.count;
            if (kept) outcome.push(text('recoveryCloudCopiesKept', { count: kept }));
            recoveryNotice = outcome.join('\n');
            if (statusReadError) outcome.push(describeError(statusReadError));
            showStatus(outcome);
        } catch (error) {
            if (currentSettings(requestedName, epoch) && activeUid === requestedUid) {
                actionError = describeError(error);
                showStatus([actionError]);
            }
        } finally {
            operationRunning = false;
            updateControls();
        }
    }

    function buildDialog() {
        dialog = document.createElement('dialog');
        dialog.id = 'chat-sync-dialog';
        // The desktop shell treats .neko-dialog elements as clickable.
        dialog.className = 'neko-dialog nk-popup nk-glass--sky nk-surface-enter';
        dialog.setAttribute('aria-labelledby', 'chat-sync-title');
        var header = document.createElement('div');
        header.className = 'chat-sync-dialog-header nk-popup__head';
        var star = document.createElement('i');
        star.className = 'nk-star nk-star--mark';
        star.setAttribute('aria-hidden', 'true');
        header.appendChild(star);
        var title = document.createElement('h2');
        title.id = 'chat-sync-title';
        title.className = 'nk-popup__title';
        title.textContent = text('title');
        header.appendChild(title);
        var close = document.createElement('button');
        close.type = 'button';
        close.className = 'chat-sync-close nk-popup__close';
        close.setAttribute('aria-label', text('close'));
        // Icons are registry placeholders, filled at the end of this function; a registry
        // that loads later fills every placeholder already in the document by itself.
        close.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="x" aria-hidden="true"></svg>';
        close.addEventListener('click', function () { dialog.close(); });
        header.appendChild(close);
        dialog.appendChild(header);
        statusView = document.createElement('div');
        statusView.className = 'chat-sync-view';
        // Drawn for the eye; the paragraph right after it carries the same report as text.
        statusView.setAttribute('aria-hidden', 'true');
        statusView.hidden = true;
        dialog.appendChild(statusView);
        statusNode = document.createElement('p');
        statusNode.className = 'chat-sync-status';
        statusNode.setAttribute('role', 'status');
        dialog.appendChild(statusNode);
        wipePanel = document.createElement('div');
        wipePanel.className = 'chat-sync-model';
        dialog.appendChild(wipePanel);
        var modelPanel = document.createElement('div');
        modelPanel.className = 'chat-sync-model';
        modelPanel.dataset.syncModel = '';
        dialog.appendChild(modelPanel);
        recoveryFooter = document.createElement('div');
        recoveryFooter.className = 'chat-sync-recovery-row nk-popup__foot';
        recoveryFooter.hidden = true;
        var help = document.createElement('span');
        help.className = 'chat-sync-help';
        var helpButton = document.createElement('button');
        helpButton.type = 'button';
        helpButton.className = 'chat-sync-help-button';
        helpButton.setAttribute('aria-label', text('recoverWriterHelp'));
        helpButton.setAttribute('aria-describedby', 'chat-sync-recovery-tooltip');
        helpButton.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="help" aria-hidden="true"></svg>';
        var helpLabel = document.createElement('span');
        helpLabel.textContent = text('recoverWriterHelp');
        helpButton.appendChild(helpLabel);
        help.appendChild(helpButton);
        var tooltip = document.createElement('span');
        tooltip.id = 'chat-sync-recovery-tooltip';
        tooltip.setAttribute('role', 'tooltip');
        tooltip.textContent = text('recoverWriterTooltip');
        help.appendChild(tooltip);
        recoveryFooter.appendChild(help);
        var recover = document.createElement('button');
        recover.type = 'button';
        recover.className = 'chat-sync-recover nk-btn nk-btn--primary';
        recover.dataset.syncAction = 'recover';
        recover.textContent = text('recoverWriter');
        recover.disabled = true;
        recover.setAttribute('aria-describedby', 'chat-sync-recovery-tooltip');
        recover.addEventListener('click', recoverSync);
        recoveryFooter.appendChild(recover);
        dialog.appendChild(recoveryFooter);
        dialog.addEventListener('close', function () {
            settingsCharacterName = null; settingsEpoch++; stopSettingsRefresh();
        });
        document.body.appendChild(dialog);
        window.NekoIcons?.hydrate(dialog);
    }

    syncHost.nekoChatSync = {
        openSettings: async function (name) {
            var epoch = ++settingsEpoch;
            recoveryNotice = '';
            actionError = '';
            installationRecoveryRequired = false;
            writerRecoveryRequired = false;
            settingsCharacterName = name || null;
            if (!dialog) buildDialog();
            dialog.showModal();
            showStatus([text('working')]);
            dialog.querySelector<HTMLButtonElement>('[data-sync-action="recover"]')!.disabled = true;
            recoveryFooter.hidden = true;
            startSettingsRefresh();
            try { await refreshStatus(); } catch (error) {
                if (dialog.open && settingsEpoch === epoch) showStatus([describeError(error)]);
            }
        },
        describeError: describeError,
        notifyMediaChanged: refreshReadyModel,
        requestMemoryRefresh: requestMemoryRefresh
    };

    async function applyReadyModel(uid: string, name: string) {
        if (modelFlight || syncHost.appState?.isSwitchingCatgirl || !document.getElementById('live2d-container') || typeof syncHost.handleModelReload !== 'function') return;
        var switchAttempt = syncHost.appState?._switchAttemptCounter || 0;
        function isCurrentRole() {
            return liveCharacterName() === name && !syncHost.appState?.isSwitchingCatgirl &&
                (syncHost.appState?._switchAttemptCounter || 0) === switchAttempt;
        }
        modelFlight = true;
        let candidate: ModelStatus['candidate'];
        var failed = false;
        var loaded = false;
        var prevTemporaryOverride = false;
        var prevTemporaryOverrideToken = 0;
        let ownedTemporaryOverrideToken: number | null = null;
        var enteredTemporaryReload = false;
        function ownsCurrentTemporaryOverride() {
            return isCurrentRole()
                && ownedTemporaryOverrideToken !== null
                && (Number(syncHost.__nekoTemporaryAvatarOverrideToken) || 0) === ownedTemporaryOverrideToken;
        }
        try {
            var value;
            try { value = await api<ModelStatus>('/characters/' + uid + '/model-sync'); }
            catch (_) { return; }
            candidate = value && value.candidate;
            if (!candidate || !isCurrentRole() || candidate.name !== name) return;
            // 在真正发起临时重载的时刻快照覆盖状态与令牌，避免候选请求等待期间
            // 已结束的教程覆盖把旧的 true 重新写回。
            prevTemporaryOverride = Boolean(syncHost.__nekoTemporaryAvatarOverrideActive);
            prevTemporaryOverrideToken = Number(syncHost.__nekoTemporaryAvatarOverrideToken) || 0;
            enteredTemporaryReload = true;
            await syncHost.handleModelReload(name, { temporaryConfig: {
                model_type: 'live2d', live3d_sub_type: '', model_path: candidate.path
            }, suppressToast: true, throwOnError: true, preservePreviousUntilLoaded: true });
            if (!isCurrentRole()) return;
            if (syncHost.__nekoTemporaryAvatarOverrideActive === true
                && (Number(syncHost.__nekoTemporaryAvatarOverrideToken) || 0) === prevTemporaryOverrideToken) {
                syncHost.__nekoTemporaryAvatarOverrideToken = prevTemporaryOverrideToken + 1;
            }
            ownedTemporaryOverrideToken = Number(syncHost.__nekoTemporaryAvatarOverrideToken) || 0;
            var manager = syncHost.live2dManager;
            loaded = !!(manager && manager._lastLoadedModelPath === candidate.path && manager._modelLoadState === 'ready'
                && typeof manager.getCurrentModel === 'function' && manager.getCurrentModel());
            var receipt = await api<{ applied: boolean }>('/characters/' + uid + '/model-sync/' + candidate.token, 'POST', { loaded: loaded });
            if (receipt.applied && isCurrentRole()) {
                // 候选模型已被服务端正式提交，仅在仍持有同一覆盖所有权时清除临时形象标记，
                // 避免覆盖同角色新发起的教程/同步临时覆盖。
                if (ownsCurrentTemporaryOverride()) {
                    syncHost.__nekoTemporaryAvatarOverrideToken = (Number(syncHost.__nekoTemporaryAvatarOverrideToken) || 0) + 1;
                    syncHost.__nekoTemporaryAvatarOverrideActive = false;
                }
            } else if (!receipt.applied && isCurrentRole()) {
                failed = true;
                var syncedRollbackOk = await syncHost.handleModelReload(name, { suppressToast: true });
                if (syncedRollbackOk === false && ownsCurrentTemporaryOverride()) {
                    syncHost.__nekoTemporaryAvatarOverrideToken = (Number(syncHost.__nekoTemporaryAvatarOverrideToken) || 0) + 1;
                    syncHost.__nekoTemporaryAvatarOverrideActive = prevTemporaryOverride;
                }
            }
        } catch (_) {
            failed = true;
            if (isCurrentRole()) {
                if (!loaded && candidate) await api('/characters/' + uid + '/model-sync/' + candidate.token, 'POST', { loaded: false }).catch(function () {});
                if (isCurrentRole()) {
                    var rolledBack = false;
                    await syncHost.handleModelReload(name, { suppressToast: true })
                        .then(function (ok) { rolledBack = ok !== false; })
                        .catch(function () {});
                    var expectedTokenBeforeRollback = ownedTemporaryOverrideToken !== null
                        ? ownedTemporaryOverrideToken
                        : prevTemporaryOverrideToken;
                    if (!rolledBack && enteredTemporaryReload && isCurrentRole()
                        && (Number(syncHost.__nekoTemporaryAvatarOverrideToken) || 0) === expectedTokenBeforeRollback) {
                        syncHost.__nekoTemporaryAvatarOverrideToken = (Number(syncHost.__nekoTemporaryAvatarOverrideToken) || 0) + 1;
                        syncHost.__nekoTemporaryAvatarOverrideActive = prevTemporaryOverride;
                    }
                }
            }
        } finally {
            modelFlight = null;
            if (failed && isCurrentRole() && typeof syncHost.showStatusToast === 'function') {
                syncHost.showStatusToast(syncHost.t ? syncHost.t('app.modelSwitchFailed') : 'Model switch failed', 3000);
            }
        }
    }

    async function refreshReadyModel() {
        if (!onHomePage()) return;
        // The settings dialog can show another character; only the one on stage can take a model.
        var name = liveCharacterName();
        var state = await fetchStatus();
        const role = state.characters.find(function (item) { return item.displayName === name; });
        if (role && liveCharacterName() === name) await applyReadyModel(role.characterSyncId, name);
    }

    let pendingMemoryName: string | null = null;
    var memoryRefreshFlight = false;

    function liveCharacterName() {
        return syncHost.lanlan_config && syncHost.lanlan_config.lanlan_name || syncHost._currentCatgirl || '';
    }

    function liveChatBusy(host?: ChatHost) {
        var state = syncHost.appState || {};
        var completed = new Set([state.assistantTurnCompletedId, state.assistantTurnSettledId]);
        return !!state.assistantTurnAwaitingBubble || !!syncHost._isProcessingRealisticQueue
            || !!state.isPlaying || !!(syncHost.NekoSpeechPlaybackState && syncHost.NekoSpeechPlaybackState.active)
            || !!(state.assistantTurnId && !completed.has(state.assistantTurnId))
            || !!(state.isRecording && state.userRecentSpeechTime && Date.now() - state.userRecentSpeechTime < 700)
            || (state.pendingTextTurnSubmitAt && Date.now() - state.pendingTextTurnSubmitAt < 15000)
            || ((host && host.getState().messages) || []).some(function (message) {
                return message.status === 'sending' || (message.status === 'streaming' && !completed.has(message.turnId));
            });
    }

    function requestMemoryRefresh(name: string) {
        if (typeof name !== 'string' || name !== liveCharacterName()) return;
        pendingMemoryName = name;
        flushMemoryRefresh();
    }

    function flushMemoryRefresh() {
        var state = syncHost.appState || {};
        // Sync must not restart an open voice session or cancel microphone startup.
        if (state.isRecording || state.voiceChatActive || state.voiceStartPending || syncHost.isMicStarting) return;
        if (!pendingMemoryName || memoryRefreshFlight || liveChatBusy(syncHost.reactChatWindowHost)) return;
        var name = pendingMemoryName;
        if (name !== liveCharacterName()) { pendingMemoryName = null; return; }
        if (!syncHost.appInterpage || typeof syncHost.appInterpage.handleMemoryEdited !== 'function') return;
        pendingMemoryName = null;
        memoryRefreshFlight = true;
        Promise.resolve(syncHost.appInterpage.handleMemoryEdited(name, { silent: true })).catch(function () {
            if (liveCharacterName() === name && !pendingMemoryName) pendingMemoryName = name;
        }).finally(function () { memoryRefreshFlight = false; });
    }

    window.addEventListener('voice-input-socket-open', flushMemoryRefresh);
    window.addEventListener('neko-assistant-turn-end', flushMemoryRefresh);
    window.addEventListener('neko-realistic-queue-idle', flushMemoryRefresh);
    window.addEventListener('neko-speech-playback-state', flushMemoryRefresh);
    window.addEventListener('voice-input-lifecycle-changed', flushMemoryRefresh);

    async function foregroundCatchup() {
        // The local bridge owns credentials and all enabled roles. A foreground
        // wake does not perform manual sync or bypass durable retry fences.
        if (foregroundWakeRunning || document.visibilityState === 'hidden' || !document.getElementById('react-chat-window-root')) return;
        foregroundWakeRunning = true;
        try { await api('/wake', 'POST'); await refreshReadyModel(); } catch (_) { /* Local chat stays usable. */ }
        finally { foregroundWakeRunning = false; }
    }
    document.addEventListener('neko:chat-sync-history-changed', function () {
        flushMemoryRefresh();
        refreshOpenSettings();
        return refreshReadyModel().catch(function () { /* A later foreground wake retries. */ });
    });
    document.addEventListener('DOMContentLoaded', function () {
        flushMemoryRefresh();
        window.setInterval(flushMemoryRefresh, 30000);
        if (!onHomePage()) return;
        refreshReadyModel().catch(function () {});
        window.setInterval(function () {
            if (document.visibilityState !== 'hidden') refreshReadyModel().catch(function () {});
        }, 30000);
    });
    document.addEventListener('visibilitychange', function () { refreshOpenSettings(); return foregroundCatchup(); });
    window.addEventListener('pageshow', function () {
        startSettingsRefresh(); refreshOpenSettings(); return foregroundCatchup();
    });
    window.addEventListener('pagehide', function () { settingsEpoch++; stopSettingsRefresh(); });
    window.addEventListener('localechange', function () { wipeNoticeKey = ''; renderWipeNotice(); });
}
