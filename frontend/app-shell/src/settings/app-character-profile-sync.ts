/* Static profile consent and retained conflicts; OAuth remains in the backend. */
interface ProfileField { key: string; value: string }
interface Profile {
    name: string;
    nickname: string;
    systemPrompt: string;
    fields: ProfileField[];
    persona?: { promptGuidance: string; fields: ProfileField[] };
}
interface ProfileRevision {
    local_hash: string;
    head_revision: number;
    conflict: boolean;
    renameRequired: boolean;
    apply_pending: boolean;
}
interface ProfileCandidate extends ProfileRevision {
    local: Profile;
    head: Profile | null;
    dirty: boolean;
}
interface CharacterStatus {
    displayName: string;
    characterSyncId: string;
    syncEnabled?: boolean;
    syncSetupError?: string;
    syncSetupDiagnostic?: string;
    binding?: {
        bindingId?: string | null;
        generation: number;
        writerRecoveryRequired?: boolean;
        profile?: ProfileRevision;
    };
}
interface Status { characters: CharacterStatus[]; writerRecoveryRequired?: boolean }
interface CloudRole {
    characterSyncId: string;
    displayName: string;
    boundLocally?: boolean;
    locallyDeleted?: boolean;
}
interface CloudRolesResponse { characters: CloudRole[] }
interface CloudRevision { profile: Profile | null; revision: number; profileHash: string }
interface PromptProfileOptions { titleKey?: string; confirmText?: string; danger?: boolean }

declare const window: Window & {
    t?: (key: string, values?: Record<string, string>) => string;
    loadCharacterCards?: () => unknown;
    showMessage(message: string, kind: 'success' | 'warning' | 'import-error'): void;
    nekoChatSync?: { describeError(error: unknown): string };
    nekoCharacterProfileSync?: {
        afterCardSave(name: string, enabled?: boolean): Promise<void>;
        afterSave(name: string): Promise<void>;
        getSyncChoice(name: string): Promise<boolean>;
        review(uid: string, state: ProfileCandidate): Promise<boolean>;
        poll(): Promise<void>;
        cloudImport(): Promise<void>;
    };
};

export function init(): void {
    'use strict';
    let dialog: HTMLDialogElement | null = null;
    let promptDialog: HTMLDialogElement | null = null;
    let timer: number | null = null;
    let polling = false;
    const reviewed = new Set<string>();
    const failedUntil = new Map<string, number>();
    let promptQueue: Promise<boolean | void> = Promise.resolve();
    function text(key: string, values?: Record<string, string>) { return window.t ? window.t('chatSync.' + key, values || {}) : key; }
    async function api<T = unknown>(path: string, body?: object, method?: string): Promise<T> {
        // The browser can choose an observed hash/revision, never an owner or token.
        var httpMethod = method || (body === undefined ? 'GET' : 'POST');
        var response = await fetch('/api/chat-sync' + path, {method: httpMethod, cache: 'no-store',
            headers: body === undefined ? {} : {'Content-Type': 'application/json'},
            body: body === undefined ? undefined : JSON.stringify(body)});
        var value;
        try { value = await response.json(); }
        catch (_) { throw new Error('profile_unavailable'); }
        if (!response.ok) throw new Error(value && typeof value.detail === 'string' ? value.detail : 'profile_unavailable');
        return value;
    }
    function preview(parent: HTMLElement, profile: Profile) {
        // Show the actual persona in readable sections, never protocol IDs,
        // hashes or JSON envelopes. Text nodes keep user-authored text inert.
        var lines = [text('profileName') + ': ' + profile.name,
            text('profileNickname') + ': ' + profile.nickname,
            text('profileSetting') + ':\n' + profile.systemPrompt];
        profile.fields.forEach(function (field) { lines.push(field.key + ': ' + field.value); });
        if (profile.persona) {
            lines.push(text('profileStyle') + ':\n' + profile.persona.promptGuidance);
            profile.persona.fields.forEach(function (field) { lines.push(field.key + ': ' + field.value); });
        }
        var node = document.createElement('pre'); node.textContent = lines.join('\n\n');
        node.className = 'chat-sync-profile-preview nk-card';
        parent.appendChild(node);
    }
    function createPanel(titleKey: string, id: string) {
        var panel = document.createElement('dialog'); panel.id = id;
        // Pet and Chat use these selectors to route desktop input to the panel only.
        panel.className = 'neko-dialog nk-popup nk-glass--sky nk-surface-enter';
        panel.setAttribute('role', 'dialog');
        panel.setAttribute('aria-labelledby', id + '-title');
        if (titleKey === 'cloudImport' && document.body.classList?.contains('character-card-manager-page')) {
            panel.classList.add('cloud-import');
            var surface = document.createElement('div');
            surface.className = 'cloud-import-surface ccm-modal-dialog ccm-modal-dialog--choice';
            var heading = document.createElement('div');
            heading.className = 'ccm-modal-title';
            heading.id = id + '-title';
            heading.textContent = text(titleKey);
            surface.appendChild(heading);
            panel.appendChild(surface);
            // Older desktop webviews lack native light dismissal. Require both
            // ends of the gesture to be outside so dragging across the edge is safe.
            panel.setAttribute('closedby', 'any');
            if (!Reflect.has(panel, 'closedBy')) {
                var startedOutside = false;
                panel.addEventListener('pointerdown', function (event) {
                    startedOutside = event.target === panel && event.button === 0;
                });
                panel.addEventListener('click', function (event) {
                    if (startedOutside && event.target === panel) panel.close();
                    startedOutside = false;
                });
            }
            return panel;
        }
        var header = document.createElement('div'); header.className = 'chat-sync-dialog-header nk-popup__head';
        var star = document.createElement('i'); star.className = 'nk-star nk-star--mark'; star.setAttribute('aria-hidden', 'true');
        var title = document.createElement('h2'); title.id = id + '-title'; title.className = 'nk-popup__title'; title.textContent = text(titleKey);
        // The close icon is a registry placeholder, filled below; a registry that loads later
        // fills every placeholder already in the document by itself.
        var close = document.createElement('button'); close.type = 'button'; close.className = 'chat-sync-close nk-popup__close';
        close.setAttribute('aria-label', text('close'));
        close.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="x" aria-hidden="true"></svg>';
        close.addEventListener('click', function () { panel.close(); });
        header.appendChild(star); header.appendChild(title); header.appendChild(close); panel.appendChild(header);
        window.NekoIcons?.hydrate(header);
        return panel;
    }
    function promptProfile(message: string, confirmation?: boolean, options?: PromptProfileOptions) {
        // Every save and notice keeps its own consent result while another prompt is open.
        var pending = promptQueue.then(function () { return showProfilePrompt(message, confirmation, options); });
        promptQueue = pending.catch(function () {});
        return pending;
    }
    function showProfilePrompt(message: string, confirmation?: boolean, options?: PromptProfileOptions) {
        var opts = options || {};
        // Native top-layer dialogs also keep rename/delete confirmation above its profile preview.
        var panel = createPanel(opts.titleKey || 'title', 'character-profile-sync-prompt'), accepted = false;
        var body = document.createElement('p'); body.className = 'chat-sync-status'; body.textContent = message;
        panel.appendChild(body);
        var actions = document.createElement('div'); actions.className = 'chat-sync-actions nk-popup__foot'; panel.appendChild(actions);
        var cancel = document.createElement('button'); cancel.type = 'button'; cancel.className = 'chat-sync-button nk-btn nk-btn--' + (confirmation ? 'ghost' : 'secondary');
        cancel.textContent = confirmation ? (window.t ? window.t('common.cancel') : 'cancel') : text('close');
        cancel.addEventListener('click', function () { panel.close(); }); actions.appendChild(cancel);
        if (confirmation) {
            var confirm = document.createElement('button'); confirm.type = 'button';
            confirm.className = 'chat-sync-button nk-btn ' + (opts.danger ? 'nk-btn--danger' : 'nk-btn--primary');
            confirm.textContent = opts.confirmText || (window.t ? window.t('common.confirm') : 'confirm');
            confirm.addEventListener('click', function () { accepted = true; panel.close(); }); actions.appendChild(confirm);
        }
        return new Promise<boolean>(function (resolve) {
            panel.addEventListener('close', function () {
                panel.remove(); if (promptDialog === panel) promptDialog = null; resolve(accepted);
            });
            promptDialog = panel;
            try { document.body.appendChild(panel); panel.showModal(); }
            catch (error) { panel.remove(); if (promptDialog === panel) promptDialog = null; throw error; }
        });
    }
    function openDialog(titleKey: string) {
        // One profile dialog owns its listeners and is removed on normal close.
        var owned = createPanel(titleKey, 'character-profile-sync-dialog');
        owned.addEventListener('close', function () { owned.remove(); if (dialog === owned) dialog = null; });
        dialog = owned;
        try { document.body.appendChild(owned); owned.showModal(); }
        catch (error) { owned.remove(); if (dialog === owned) dialog = null; throw error; }
        return owned;
    }
    async function review(uid: string, state: ProfileCandidate) {
        // Raw versions are text nodes. Neither candidate is overwritten by opening
        // or dismissing this dialog, including a pending remote profile rename.
        if (dialog || promptDialog || !state.head) return false;
        var panel = openDialog(state.renameRequired ? 'profileRenamePending' : 'profileConflict'), resolving = false;
        var versions = document.createElement('div'); versions.className = 'chat-sync-versions'; panel.appendChild(versions);
        ([['profileLocal', state.local], ['profileRemote', state.head]] as const).forEach(function (candidate) {
            var section = document.createElement('section'); section.className = 'chat-sync-version';
            var label = document.createElement('h3');
            label.textContent = text(candidate[0]);
            section.appendChild(label); preview(section, candidate[1]); versions.appendChild(section);
        });
        var status = document.createElement('p'); status.className = 'chat-sync-status'; status.setAttribute('role', 'status'); panel.appendChild(status);
        var actions = document.createElement('div'); actions.className = 'chat-sync-actions nk-popup__foot'; panel.appendChild(actions);
        ['close', 'local', 'remote'].forEach(function (choice) {
            var button = document.createElement('button'); button.type = 'button'; button.dataset.profileChoice = choice;
            button.className = 'chat-sync-button nk-btn nk-btn--' + (choice === 'remote' ? 'primary' : choice === 'local' ? 'secondary' : 'ghost');
            button.textContent = text(choice === 'local' ? 'profileUseLocal' : choice === 'remote' ? 'profileUseRemote' : 'close');
            button.addEventListener('click', async function () {
                if (choice === 'close') { panel.close(); return; }
                if (resolving) return;
                resolving = true;
                try {
                    if (choice === 'remote' && state.renameRequired && !await promptProfile(text('profileRenameConfirm', {
                        oldName: state.local.name, newName: state.head!.name
                    }), true)) return;
                    if (dialog !== panel) return;
                    button.disabled = true;
                    await api('/characters/' + uid + '/profile/resolve', {choice: choice, localHash: state.local_hash,
                        revision: state.head_revision, confirmRename: choice === 'remote' && state.renameRequired});
                    panel.close();
                    // Refresh saved card names through the existing list loader;
                    // never reload the page or replace an open editor's draft.
                    if (choice === 'remote' && typeof window.loadCharacterCards === 'function') await window.loadCharacterCards();
                } catch (_) {
                    // A newer third revision must be reviewed, never force-replaced.
                    status.textContent = text('profileChanged'); reviewed.clear();
                } finally { button.disabled = false; resolving = false; }
            });
            actions.appendChild(button);
        });
        return true;
    }
    async function cloudImport() {
        // Import is an explicit user action. Listing or previewing alone never
        // binds, enables or creates a local character.
        if (dialog || promptDialog) return;
        var panel = openDialog('cloudImport'), state = document.createElement('p');
        var surface = panel.querySelector<HTMLElement>('.cloud-import-surface');
        var content = surface || panel;
        var secondary = surface ? 'nk-btn nk-btn--secondary' : 'chat-sync-button nk-btn nk-btn--ghost';
        state.className = surface ? 'ccm-modal-desc' : 'chat-sync-status'; state.textContent = text('working');
        state.setAttribute('role', 'status'); content.appendChild(state);
        var rolesList = document.createElement('div'); rolesList.className = surface ? 'chat-sync-role-list' : 'chat-sync-role-list nk-card'; content.appendChild(rolesList);
        var actions = document.createElement('div'); actions.className = surface ? 'chat-sync-actions' : 'chat-sync-actions nk-popup__foot'; content.appendChild(actions);
        var close = document.createElement('button'); close.textContent = text('close'); close.type = 'button';
        close.className = secondary;
        close.addEventListener('click', function () { panel.close(); }); actions.appendChild(close);
        let recoverButton: HTMLButtonElement | null = null;
        let recoverTargetUid: string | null = null;
        let recovering = false;
        let listGeneration = 0;

        function clearChildren(node: HTMLElement) {
            Array.from(node.children).forEach(function (child) { child.remove(); });
        }

        function clearRecoveryAction() {
            if (recoverButton) {
                recoverButton.remove();
                recoverButton = null;
            }
            recoverTargetUid = null;
        }

        function showRecoveryAction(targetUid?: string | null) {
            if (dialog !== panel) return;
            listGeneration++;
            const oldPreview = panel.querySelector('[data-profile-preview]');
            if (oldPreview) oldPreview.remove();
            clearChildren(rolesList);
            state.textContent = text('writerRecoveryRequired');
            recoverTargetUid = targetUid || null;
            if (recoverButton) return;
            const recover = document.createElement('button');
            recover.type = 'button';
            recover.dataset.syncAction = 'recover';
            recover.className = 'chat-sync-button nk-btn nk-btn--primary';
            recover.textContent = text('recoverWriter');
            recover.addEventListener('click', async function () {
                if (recovering || dialog !== panel) return;
                recovering = true;
                recover.disabled = true;
                recover.setAttribute('aria-busy', 'true');
                state.textContent = text('working');
                var targetUid = recoverTargetUid;
                try {
                    if (targetUid) {
                        var latestStatus = await api<Status>('/status');
                        if (dialog !== panel) return;
                        var targetRole = latestStatus.characters.find(function (item) {
                            return item.characterSyncId === targetUid;
                        });
                        if (latestStatus.writerRecoveryRequired) {
                            targetUid = null;
                        } else if (!targetRole || !targetRole.binding || !targetRole.binding.writerRecoveryRequired) {
                            clearRecoveryAction();
                            await loadRoles();
                            return;
                        }
                    }
                    var path = targetUid
                        ? '/characters/' + targetUid + '/recovery/preview'
                        : '/recovery/preview';
                    await api(path, undefined, 'POST');
                    if (dialog !== panel) return;
                    clearRecoveryAction();
                    await loadRoles();
                } catch (error) {
                    if (dialog === panel) {
                        state.textContent = window.nekoChatSync && typeof window.nekoChatSync.describeError === 'function'
                            ? window.nekoChatSync.describeError(error) : text('profileSaveFailed');
                    }
                } finally {
                    recovering = false;
                    if (recoverButton === recover) {
                        recover.disabled = false;
                        recover.setAttribute('aria-busy', 'false');
                    }
                }
            });
            recoverButton = recover;
            actions.appendChild(recover);
        }

        async function loadRoles() {
            const currentList = ++listGeneration;
            clearRecoveryAction();
            const oldPreview = panel.querySelector('[data-profile-preview]');
            if (oldPreview) oldPreview.remove();
            clearChildren(rolesList);
            state.textContent = text('working');
            try {
                var roles = await api<CloudRolesResponse>('/cloud/characters');
                if (dialog !== panel || currentList !== listGeneration) return;
                state.textContent = roles.characters.length ? '' : text('cloudEmpty');
                // Requests may complete after the user replaces the preview.
                let previewRequest = 0;
                let refreshPreview: (uid: string) => void;
                roles.characters.forEach(function (role) {
                    let importing = false;
                    let imported = false;
                    let deleting = false;
                    let removed = false;
                    let loading = false;
                    var choose = document.createElement('button'); choose.type = 'button';
                    choose.textContent = role.locallyDeleted ? text('cloudRoleLocallyDeleted', {name: role.displayName}) : role.displayName;
                    choose.className = surface ? 'ccm-choice-btn' : 'chat-sync-button nk-btn nk-btn--secondary';
                    choose.addEventListener('click', async function () {
                        if (loading || deleting || removed || dialog !== panel || currentList !== listGeneration) return;
                        const request = ++previewRequest;
                        loading = true;
                        choose.disabled = true;
                        try {
                            var head = await api<CloudRevision>('/cloud/characters/' + role.characterSyncId + '/profile');
                            // A closed dialog cannot issue a late import or delete request.
                            if (dialog !== panel || removed || request !== previewRequest || currentList !== listGeneration) return;
                            var old = panel.querySelector('[data-profile-preview]'); if (old) old.remove();
                            var section = document.createElement('section'); section.dataset.profilePreview = 'true'; content.insertBefore(section, actions);
                            let localDeletedHint: HTMLParagraphElement | undefined;
                            if (role.locallyDeleted) {
                                localDeletedHint = document.createElement('p');
                                localDeletedHint.className = 'chat-sync-status';
                                localDeletedHint.textContent = text('cloudLocallyDeletedHint');
                                section.appendChild(localDeletedHint);
                            }
                            if (head.profile) {
                                preview(section, head.profile);
                            } else {
                                var emptyNote = document.createElement('p');
                                emptyNote.className = 'chat-sync-status';
                                emptyNote.textContent = text('cloudProfileEmpty');
                                section.appendChild(emptyNote);
                            }
                            var previewActions = document.createElement('div');
                            previewActions.className = 'chat-sync-preview-actions';
                            section.appendChild(previewActions);
                            let create: HTMLButtonElement | null = null;
                            var del = document.createElement('button'); del.type = 'button';
                            del.textContent = text('cloudDeleteRole');
                            del.dataset.cloudAction = 'delete';
                            del.className = 'chat-sync-button nk-btn nk-btn--danger';
                            refreshPreview = uid => {
                                if (uid !== role.characterSyncId) return;
                                if (removed) { section.remove(); return; }
                                if (!role.locallyDeleted) localDeletedHint?.remove();
                                del.disabled = deleting || importing || Boolean(role.boundLocally);
                                if (create) create.disabled = deleting || importing || imported;
                            };
                            if (head.profile) {
                                create = document.createElement('button'); create.type = 'button'; create.textContent = text('cloudCreate');
                                create.className = surface ? 'nk-btn nk-btn--primary' : 'chat-sync-button nk-btn nk-btn--primary';
                                create.addEventListener('click', async function () {
                                    if (dialog !== panel || removed || deleting || importing || imported || !create || currentList !== listGeneration) return;
                                    importing = true;
                                    refreshPreview(role.characterSyncId);
                                    try {
                                        var result = await api<{ existing: boolean; displayName: string }>('/cloud/characters/' + role.characterSyncId + '/import', {
                                            revision: head.revision, profileHash: head.profileHash});
                                        if (dialog === panel && currentList === listGeneration) {
                                            state.textContent = text(result.existing ? 'cloudExisting' : 'cloudCreated', {name: result.displayName});
                                            role.boundLocally = true;
                                            role.locallyDeleted = false;
                                            imported = true;
                                            choose.textContent = role.displayName;
                                            refreshPreview(role.characterSyncId);
                                        }
                                        // Refresh the existing local card list without selecting a role
                                        // or invoking a conversation, even if the dialog closed mid-import.
                                        if (typeof window.loadCharacterCards === 'function') await window.loadCharacterCards();
                                    } catch (error) {
                                        if (dialog !== panel || currentList !== listGeneration) return;
                                        var importCode = (error as { message?: unknown } | null)?.message;
                                        if (importCode === 'chat_sync_writer_recovery_required') {
                                            let roleTarget: string | null = null;
                                            let recoveredElsewhere = false;
                                            let refreshLocalCards = false;
                                            try {
                                                var currentStatus = await api<Status>('/status');
                                                if (dialog !== panel || currentList !== listGeneration) return;
                                                var matchedRole = currentStatus.characters.find(function (item) {
                                                    return item.characterSyncId === role.characterSyncId;
                                                });
                                                if (!currentStatus.writerRecoveryRequired) {
                                                    if (matchedRole && matchedRole.binding && matchedRole.binding.writerRecoveryRequired) {
                                                        roleTarget = role.characterSyncId;
                                                        refreshLocalCards = true;
                                                    } else {
                                                        recoveredElsewhere = true;
                                                        refreshLocalCards = Boolean(matchedRole);
                                                    }
                                                }
                                            } catch (_) {
                                                if (dialog !== panel || currentList !== listGeneration) return;
                                            }
                                            if (refreshLocalCards && typeof window.loadCharacterCards === 'function') {
                                                await window.loadCharacterCards();
                                                if (dialog !== panel || currentList !== listGeneration) return;
                                            }
                                            if (recoveredElsewhere) {
                                                await loadRoles();
                                                return;
                                            }
                                            showRecoveryAction(roleTarget);
                                            return;
                                        }
                                        state.textContent = text(importCode === 'character_profile_name_conflict' ? 'cloudNameConflict' : 'profileChanged');
                                    } finally {
                                        importing = false;
                                        refreshPreview(role.characterSyncId);
                                    }
                                });
                                previewActions.appendChild(create);
                            }
                            refreshPreview(role.characterSyncId);
                            del.addEventListener('click', async function () {
                                if (dialog !== panel || removed || deleting || importing || role.boundLocally || currentList !== listGeneration) return;
                                deleting = true;
                                choose.disabled = true;
                                refreshPreview(role.characterSyncId);
                                try {
                                    var confirmed = await promptProfile(
                                        text('cloudDeleteConfirmMessage', {name: role.displayName}),
                                        true,
                                        {titleKey: 'cloudDeleteConfirmTitle', confirmText: text('cloudDeleteConfirmAction'), danger: true}
                                    );
                                    if (!confirmed || dialog !== panel || currentList !== listGeneration) return;
                                    state.textContent = text('working');
                                    await api('/cloud/characters/' + role.characterSyncId, undefined, 'DELETE');
                                    if (dialog !== panel || currentList !== listGeneration) return;
                                    removed = true;
                                    choose.remove();
                                    state.textContent = text('cloudDeleted', {name: role.displayName});
                                } catch (error) {
                                    if (dialog !== panel || currentList !== listGeneration) return;
                                    var code = (error as { message?: unknown } | null)?.message;
                                    if (code === 'chat_sync_writer_recovery_required') {
                                        showRecoveryAction();
                                        return;
                                    }
                                    if (code === 'chat_sync_delete_bound_forbidden') {
                                        role.boundLocally = true;
                                        state.textContent = text('cloudDeleteBoundForbidden');
                                    } else if (code === 'chat_sync_login_required') {
                                        state.textContent = text('loginRequired');
                                    } else {
                                        state.textContent = window.nekoChatSync && typeof window.nekoChatSync.describeError === 'function'
                                            ? window.nekoChatSync.describeError(error) : text('cloudDeleteFailed');
                                    }
                                } finally {
                                    deleting = false;
                                    choose.disabled = loading || removed;
                                    refreshPreview(role.characterSyncId);
                                }
                            });
                            previewActions.appendChild(del);
                            if (role.boundLocally) {
                                var boundHint = document.createElement('p');
                                boundHint.className = 'chat-sync-status';
                                boundHint.textContent = text('cloudDeleteBoundForbidden');
                                section.appendChild(boundHint);
                            }
                        } catch (error) {
                            if (dialog === panel && !removed && !deleting && request === previewRequest && currentList === listGeneration) {
                                if ((error as { message?: unknown } | null)?.message === 'chat_sync_writer_recovery_required') {
                                    showRecoveryAction();
                                } else {
                                    state.textContent = text('profileSaveFailed');
                                }
                            }
                        } finally {
                            loading = false;
                            choose.disabled = deleting || removed;
                        }
                    });
                    rolesList.appendChild(choose);
                });
            } catch (error) {
                if (dialog !== panel || currentList !== listGeneration) return;
                if ((error as { message?: unknown } | null)?.message === 'chat_sync_writer_recovery_required') {
                    showRecoveryAction();
                } else {
                    state.textContent = text('profileSaveFailed');
                }
            }
        }
        await loadRoles();
    }
    async function getSyncChoice(name: string) {
        const status = await api<Status>('/status');
        const role = status.characters.find(item => item.displayName === name);
        if (!role) throw new Error('chat_sync_character_not_found');
        // The backend includes a durable pending resume in the effective saved choice.
        return role.syncEnabled === true;
    }

    async function afterCardSave(name: string, enabled?: boolean) {
        // A status read still in flight supplies no consent snapshot. Keep the
        // previous setting without reporting an optional sync failure.
        if (typeof enabled !== 'boolean') return;
        try {
            const status = await api<Status>('/status');
            const role = status.characters.find(item => item.displayName === name);
            if (!role) throw new Error('chat_sync_character_not_found');
            // The labeled card switch is the sole affirmative action for saved settings and trusted history.
            await api('/characters/' + role.characterSyncId + '/sync-choice', {enabled, includeHistory: true});
            if (enabled && (status.writerRecoveryRequired || (role.binding && role.binding.writerRecoveryRequired))) {
                window.showMessage(window.nekoChatSync ? window.nekoChatSync.describeError('chat_sync_writer_recovery_required')
                    : text('writerRecoveryRequired'), 'warning');
            } else {
                window.showMessage(text('syncChoiceSaved'), 'success');
            }
        } catch (error) {
            // The card is already saved; an unreadable switch must preserve its previous consent.
            window.showMessage(window.nekoChatSync ? window.nekoChatSync.describeError(error) : text('newSyncFailed'), 'warning');
        }
    }

    async function afterSave(name: string) {
        // Local saving already succeeded. A refusal still records divergence,
        // protecting this exact saved version from automatic remote replacement.
        try {
            var state = await api<Status>('/status');
            var role = state.characters.find(function (item) { return item.displayName === name; });
            var binding = role && role.binding;
            // The first binding attempt creates a record before it succeeds. Pausing advances the generation.
            if (!role || !binding || (!binding.bindingId && binding.generation <= 1)) {
                return;
            }
            var candidate = await api<ProfileCandidate>('/characters/' + role.characterSyncId + '/profile/local', {});
            if (candidate.conflict || (candidate.renameRequired && candidate.apply_pending)) {
                await review(role.characterSyncId, candidate); return;
            }
            if (!candidate.dirty || !await promptProfile(text('profileUploadConfirm', {name: name}), true)) return;
            await api('/characters/' + role.characterSyncId + '/profile/approve', {
                localHash: candidate.local_hash, revision: candidate.head_revision});
        } catch (error) {
            // Optional sync failures cannot turn a completed local save into failure.
            var notice = text((error as { message?: unknown } | null)?.message === 'character_profile_unsupported_value' ? 'profileUnsupported' : 'profileSaveFailed');
            try { await promptProfile(notice, false); }
            catch (_) {
                if (typeof window.showMessage === 'function') {
                    try { window.showMessage(notice, 'import-error'); } catch (_) {}
                }
            }
        }
    }
    async function poll() {
        // Cheap local observations surface conflicts for all opted-in roles;
        // the backend owns authenticated cloud polling at the normal cadence.
        if (polling || dialog || promptDialog || document.visibilityState === 'hidden') return;
        polling = true;
        try {
            var state = await api<Status>('/status');
            for (var role of state.characters) {
                if (role.syncSetupError) {
                    var setupKey = role.characterSyncId + ':setup:' + role.syncSetupError;
                    if (!reviewed.has(setupKey)) {
                        reviewed.add(setupKey);
                        var setupMessage = text('setupNeedsSave', {name: role.displayName});
                        var detail = window.nekoChatSync && window.nekoChatSync.describeError(role.syncSetupError);
                        if (detail && detail !== text('errorUnknown')) setupMessage += '\n' + detail;
                        window.showMessage(setupMessage, 'warning');
                    }
                }
                if (role.syncSetupDiagnostic) {
                    var diagnosticKey = role.characterSyncId + ':diagnostic:' + role.syncSetupDiagnostic;
                    if (!reviewed.has(diagnosticKey)) {
                        reviewed.add(diagnosticKey);
                        var diagnostic = window.nekoChatSync && window.nekoChatSync.describeError(role.syncSetupDiagnostic);
                        if (diagnostic) window.showMessage(diagnostic, 'warning');
                    }
                }
                var profile = role.binding && role.binding.profile;
                if (!profile) continue;
                var key = role.characterSyncId + ':' + profile.local_hash + ':' + profile.head_revision;
                if ((profile.conflict || (profile.renameRequired && profile.apply_pending)) && !reviewed.has(key)
                    && (failedUntil.get(key) || 0) <= Date.now()) {
                    try {
                        if (await review(role.characterSyncId, await api<ProfileCandidate>('/characters/' + role.characterSyncId + '/profile/local', {}))) reviewed.add(key);
                        failedUntil.delete(key);
                    } catch (_) {
                        // Let later roles through without hiding a conflict after a transient read failure.
                        failedUntil.set(key, Date.now() + 60000);
                    }
                    break;
                }
            }
        } finally { polling = false; }
    }
    function start() {
        // BFCache restores reuse one local timer and never start cloud requests.
        if (timer === null) timer = window.setInterval(function () { return poll().catch(function () {}); }, 5000);
    }
    window.nekoCharacterProfileSync = {afterCardSave: afterCardSave, getSyncChoice: getSyncChoice,
        afterSave: afterSave, review: review, poll: poll, cloudImport: cloudImport};
    document.addEventListener('DOMContentLoaded', start);
    window.addEventListener('pageshow', start);
    window.addEventListener('pagehide', function () { if (timer !== null) window.clearInterval(timer); timer = null; });
}
