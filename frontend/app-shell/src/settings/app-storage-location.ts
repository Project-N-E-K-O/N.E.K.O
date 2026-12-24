import { getShellInitScript } from '../runtime-registry';
import type { NekoIconsApi } from '../foundation/neko-icons-types';

// Storage settings are initialized from either the startup barrier or the memory browser.
type StoragePhase = 'hidden' | 'loading' | 'selection_intro' | 'selection_required' | 'maintenance' | 'error';

interface StartupDecision {
    canContinue: true;
    reason: 'status_ready' | 'continue_current_session';
}

interface RetainedCopies {
    retained_hobby_paths?: string[];
    unverified_hobby_paths?: string[];
}

interface CompletionNotice extends RetainedCopies {
    completed?: boolean;
    completed_at?: string;
    accepted_existing_target?: boolean;
    copiesOnly?: boolean;
    target_root?: string;
    retained_root?: string;
    retained_root_exists?: boolean;
    source_root?: string;
    selection_source?: string;
    cleanup_available?: boolean;
    v1_catch_up_skipped?: string[];
}

interface StorageMigration extends RetainedCopies {
    txid?: string;
    status?: string;
    source_root?: string;
    target_root?: string;
    transaction_root?: string;
    error_code?: string;
    can_accept_target?: boolean;
}

interface StorageFlags {
    selection_required?: boolean;
    recovery_required?: boolean;
    migration_pending?: boolean;
    blocking_reason?: string;
}

interface StorageProblem {
    error_code?: string;
    error?: string;
    blocking_error_code?: string;
}

interface Preflight {
    target_root: string;
    estimated_required_bytes: number;
    target_free_bytes: number;
    permission_ok: boolean;
    warning_codes: string[];
    restart_mode?: string | null;
    target_has_existing_content: boolean;
    target_work_revision?: string;
    requires_existing_target_confirmation: boolean;
    existing_target_confirmation_message: string;
    blocking_error_code: string;
    blocking_error_message: string;
}

// The system, bootstrap and polling endpoints supply different subsets of this status.
interface StorageStatus extends StorageFlags, StorageProblem, Partial<Preflight> {
    ok?: boolean;
    ready?: boolean;
    status?: string;
    lifecycle_state?: string;
    storage?: StorageFlags;
    migration?: StorageMigration;
    migration_stage?: string;
    completion_notice?: CompletionNotice | null;
    poll_interval_ms?: number;
    recommended_root?: string;
    current_root?: string;
    effective_root?: string;
    selected_root?: string;
    selection_source?: string;
    result?: string;
}

interface CleanupResult extends StorageProblem {
    ok?: boolean;
    remaining_entries?: string[];
    retained_root_unlistable?: boolean;
    retained_root_kept?: boolean;
}

interface DirectoryChoice extends StorageProblem {
    ok: boolean;
    cancelled: boolean;
    selected_root: string;
}

interface StorageHost {
    closeWindow?(): Promise<{ ok: boolean }>;
    pickDirectory?(options: { startPath: string; title: string }): Promise<Partial<DirectoryChoice>>;
    openPath?(options: { path: string }): Promise<{ ok: boolean; error?: string }>;
}

interface RestartMessage {
    type?: string;
    sender_id?: string;
    payload?: StorageStatus;
}

interface MaintenanceProgress {
    percent: number;
    activeIndex: number;
    hasError: boolean;
    label: string;
    steps: string[];
}

interface StorageController {
    formatError(payload: StorageProblem | null, fallbackText: string): string;
    buildCleanupIncompleteMessage(payload: CleanupResult): string;
    describeV1CatchUpSkipped(notice?: CompletionNotice | null): string;
    buildCompletionNoticeDismissKey(notice?: CompletionNotice | null): string;
    buildMaintenanceProgressModel(status?: StorageStatus | null): MaintenanceProgress;
    init(): Promise<StartupDecision>;
    waitUntilMainUiAllowed(): Promise<StartupDecision>;
    refreshCompletionNotice(): Promise<boolean>;
    enterExternalMaintenanceMode(payload?: StorageStatus | null): void;
    STORAGE_RESTART_MESSAGE_TYPE: string;
    STORAGE_RESTART_CHANNEL: string;
}

declare const window: Pick<Window,
    'addEventListener' | 'localStorage' | 'location' | 'innerHeight' | 'innerWidth'
    | 'confirm' | 'close' | 'setTimeout' | 'clearTimeout'
> & {
    appStorageLocation?: StorageController;
    __nekoStorageLocationPageId?: string;
    __nekoStorageLocationStartupBarrier?: Promise<StartupDecision>;
    waitForStorageLocationStartupBarrier?: () => Promise<StartupDecision>;
    nekoHost?: StorageHost;
    showStatusToast?(message: string, duration: number): void;
    NekoIcons?: NekoIconsApi;
    safeT?(key: string, fallback: string): string;
    t?(key: string, options: { defaultValue: string }): string;
};

interface CompletionView {
    card: HTMLElement;
    title: HTMLElement;
    paths: HTMLElement;
    skipped: HTMLElement;
    target: HTMLElement;
    retained: HTMLElement;
    retainedLabel: HTMLElement;
    openTargetButton: HTMLButtonElement;
    openRetainedButton: HTMLButtonElement;
    cleanupButton: HTMLButtonElement;
}

interface StorageState {
    initialized: boolean;
    initPromise: Promise<StartupDecision> | null;
    startupDecision: { promise: Promise<StartupDecision>; resolve(value: StartupDecision): void };
    submitting: boolean;
    phase: StoragePhase;
    systemStatus: StorageStatus | null;
    bootstrap: StorageStatus | null;
    overlay: HTMLElement | null;
    loadingView: HTMLElement | null;
    loadingTitle: HTMLElement | null;
    loadingSubtitle: HTMLElement | null;
    maintenanceView: HTMLElement | null;
    maintenanceTitle: HTMLElement | null;
    maintenanceSubtitle: HTMLElement | null;
    maintenanceProgressBar: HTMLElement | null;
    maintenanceProgressFill: HTMLElement | null;
    maintenanceProgressLabel: HTMLElement | null;
    maintenanceProgressValue: HTMLElement | null;
    maintenanceProgressSteps: HTMLElement[];
    maintenanceAcceptTargetButton: HTMLButtonElement | null;
    maintenanceAcceptTargetMessage: HTMLElement | null;
    acceptTargetInFlight: boolean;
    acceptTargetResult: { txid?: string } & (
        { accepted: true; retainedRoot?: string } | { accepted?: false; error: string }
    ) | null;
    lastMaintenanceProgressPayload: StorageStatus | null;
    selectionStatusI18nKey: string;
    selectionStatusI18nFallback: string;
    errorTextI18nKey: string;
    errorTextI18nFallback: string;
    maintenancePollPromise: Promise<void> | null;
    retryMaintenanceRead: (() => void) | null;
    completionPollTimer: number | null;
    completionPollGeneration: number;
    completionNotice: CompletionNotice | null;
    completionNoticeStartupReleased: boolean;
    completionNoticeDeferredKey: string;
    completionView: CompletionView | null;
    cleanupProblem: CleanupResult | null;
    externalMaintenanceNoticeKey: string;
    selectionIntroView: HTMLElement | null;
    selectionView: HTMLElement | null;
    errorView: HTMLElement | null;
    banner: HTMLElement | null;
    recommendedPath: HTMLElement | null;
    currentPath: HTMLElement | null;
    recommendedButton: HTMLButtonElement | null;
    customInput: HTMLInputElement | null;
    pickFolderButton: HTMLButtonElement | null;
    useOtherButton: HTMLButtonElement | null;
    selectionActions: HTMLElement | null;
    previewPanel: HTMLElement | null;
    previewText: HTMLElement | null;
    previewEstimated: HTMLElement | null;
    previewFreeSpace: HTMLElement | null;
    previewBlocking: HTMLElement | null;
    previewConfirmButton: HTMLButtonElement | null;
    previewActions: HTMLElement | null;
    selectionStatus: HTMLElement | null;
    errorText: HTMLElement | null;
    actionButtons: HTMLButtonElement[];
    pendingSelection: { path: string; source: string; preflight: Preflight | null };
    otherSelection: { key: string; path: string };
}

export function init(): void {
    if (window.appStorageLocation) return;

    var STORAGE_APP_FOLDER_NAME = 'N.E.K.O';
    var STORAGE_RESTART_MESSAGE_TYPE = 'storage_location_restart_initiated';
    var STORAGE_RESTART_CHANNEL = 'neko_storage_location_channel';
    var STORAGE_COMPLETION_NOTICE_DISMISSED_KEY = 'neko.storageLocation.completionNoticeDismissedKey.v1';
    var HOME_TUTORIAL_STARTUP_RELEASE_EVENT = 'neko:startup-greeting-release';
    var STORAGE_RESTART_PAGE_ID = window.__nekoStorageLocationPageId || (
        'storage-location-' + Date.now() + '-' + Math.random().toString(36).slice(2)
    );
    window.__nekoStorageLocationPageId = STORAGE_RESTART_PAGE_ID;
    const autoStart = getShellInitScript()?.getAttribute?.('data-storage-location-auto-start') !== 'false';

    var state: StorageState = {
        initialized: false,
        initPromise: null,
        submitting: false,
        phase: 'hidden',
        systemStatus: null,
        startupDecision: createDeferred(),
        bootstrap: null,
        overlay: null,
        loadingView: null,
        loadingTitle: null,
        loadingSubtitle: null,
        maintenanceView: null,
        maintenanceTitle: null,
        maintenanceSubtitle: null,
        maintenanceProgressBar: null,
        maintenanceProgressFill: null,
        maintenanceProgressLabel: null,
        maintenanceProgressValue: null,
        maintenanceProgressSteps: [],
        maintenanceAcceptTargetButton: null,
        maintenanceAcceptTargetMessage: null,
        acceptTargetInFlight: false,
        acceptTargetResult: null,
        lastMaintenanceProgressPayload: null,
        // 记录最近一次 setSelectionStatus / showError 时使用的 i18n key（如有）。
        // rebuildModalForLocale 在切语言后会优先按 key 重新翻译，避免快照里塞回旧 locale 的字面文案。
        // 来自后端透传的运行时错误（error.message 等）则不带 key，rebuild 时按原文回填。
        selectionStatusI18nKey: '',
        selectionStatusI18nFallback: '',
        errorTextI18nKey: '',
        errorTextI18nFallback: '',
        maintenancePollPromise: null,
        retryMaintenanceRead: null,
        completionPollTimer: null,
        completionPollGeneration: 0,
        completionNotice: null,
        completionNoticeStartupReleased: false,
        completionNoticeDeferredKey: '',
        completionView: null,
        cleanupProblem: null,
        externalMaintenanceNoticeKey: '',
        selectionIntroView: null,
        selectionView: null,
        errorView: null,
        banner: null,
        recommendedPath: null,
        currentPath: null,
        recommendedButton: null,
        customInput: null,
        pickFolderButton: null,
        useOtherButton: null,
        selectionActions: null,
        previewPanel: null,
        previewText: null,
        previewEstimated: null,
        previewFreeSpace: null,
        previewBlocking: null,
        previewConfirmButton: null,
        previewActions: null,
        selectionStatus: null,
        errorText: null,
        actionButtons: [],
        pendingSelection: {
            path: '',
            source: '',
            preflight: null,
        },
        otherSelection: {
            key: '',
            path: '',
        },
    };

    function createDeferred(): StorageState['startupDecision'] {
        let fulfill: (value: StartupDecision) => void;
        const promise = new Promise<StartupDecision>(resolve => { fulfill = resolve; });
        return { promise, resolve: value => fulfill(value) };
    }

    function problemMessage(error: unknown): unknown {
        return error && typeof error === 'object' && 'message' in error ? error.message : undefined;
    }

    function translate(key: string, fallback: string) {
        try {
            if (typeof window.safeT === 'function') {
                var safeTranslated = window.safeT(key, fallback);
                if (typeof safeTranslated === 'string' && safeTranslated && safeTranslated !== key) {
                    return safeTranslated;
                }
            }
            if (typeof window.t === 'function') {
                var translated = window.t(key, { defaultValue: fallback });
                if (typeof translated === 'string' && translated && translated !== key) return translated;
            }
        } catch (_) {}

        return fallback || key;
    }

    function createElement<Tag extends keyof HTMLElementTagNameMap>(tag: Tag, className?: string, text?: string) {
        var element = document.createElement(tag);
        if (className) element.className = className;
        if (typeof text === 'string') element.textContent = text;
        return element;
    }

    function readStorageItem(key: string) {
        try {
            if (!window.localStorage) return '';
            return String(window.localStorage.getItem(key) || '');
        } catch (_) {
            return '';
        }
    }

    function writeStorageItem(key: string, value: string) {
        try {
            if (!window.localStorage) return;
            window.localStorage.setItem(key, String(value || ''));
        } catch (_) {}
    }

    function retainedHobbyPaths(migration?: RetainedCopies | null, key?: keyof RetainedCopies): string[] {
        var paths = migration && migration[key || 'retained_hobby_paths'];
        if (!Array.isArray(paths)) return [];
        return Array.from(new Set(paths.filter(function (path) {
            return typeof path === 'string' && path.trim();
        })));
    }

    function withRetainedHobbyPaths(message: string, migration?: RetainedCopies | null) {
        var paths = retainedHobbyPaths(migration);
        var locations = retainedHobbyPaths(migration, 'unverified_hobby_paths');
        var lines = [message];
        if (paths.length) lines.push(translate('storage.retainedHobbyPaths',
            '请记下这些位置，核对作品并单独备份。副本不会随数据迁移，也不会自动备份或删除。'), ...paths);
        if (locations.length) lines.push(translate('storage.unverifiedHobbyPaths',
            '以下是上次记录的位置，无法确认当前目录是否仍是原副本。请先核对内容，再单独备份。'), ...locations);
        return lines.filter(Boolean).join('\n');
    }

    function buildCompletionNoticeDismissKey(notice?: CompletionNotice | null) {
        if (!notice || typeof notice !== 'object') {
            return '';
        }
        var parts: (string | string[] | { unverified: string[] })[] = [
            notice.completed_at,
            notice.target_root,
            notice.retained_root,
            notice.source_root,
            notice.selection_source
        ].map(function (value) {
            return String(value || '').trim();
        });
        // Data a later v1 catch-up could not bring over is news even after
        // the plain completion notice was dismissed. Only added when present,
        // so notices dismissed before keep their key.
        var skipped = Array.isArray(notice.v1_catch_up_skipped)
            ? notice.v1_catch_up_skipped.map(function (entry) { return String(entry); }).join(',')
            : '';
        if (skipped) {
            parts.push(skipped);
        }
        var copies = retainedHobbyPaths(notice);
        if (copies.length) parts.push(copies);
        var locations = retainedHobbyPaths(notice, 'unverified_hobby_paths');
        if (locations.length) parts.push({ unverified: locations });
        return JSON.stringify(parts);
    }

    function isCompletionNoticeDismissed(notice: CompletionNotice) {
        var key = buildCompletionNoticeDismissKey(notice);
        return !!key && readStorageItem(STORAGE_COMPLETION_NOTICE_DISMISSED_KEY) === key;
    }

    function dismissCompletionNotice() {
        if (state.completionNotice && (state.completionNotice.completed || state.completionNotice.copiesOnly)) {
            writeStorageItem(
                STORAGE_COMPLETION_NOTICE_DISMISSED_KEY,
                buildCompletionNoticeDismissKey(state.completionNotice)
            );
        }
        if (state.completionView) {
            state.completionView.card.hidden = true;
        }
    }

    function deferCompletionNoticeForSession() {
        state.completionNoticeDeferredKey = buildCompletionNoticeDismissKey(state.completionNotice);
        if (state.completionView) {
            state.completionView.card.hidden = true;
        }
    }

    function isCompletionNoticeDeferredForSession(notice: CompletionNotice) {
        var key = buildCompletionNoticeDismissKey(notice);
        return !!key && state.completionNoticeDeferredKey === key;
    }

    function trimPathTrailingSeparators(value: string) {
        var pathText = String(value || '').trim();
        if (/^[A-Za-z]:[\\/]*$/.test(pathText)) {
            return pathText.replace(/[\\/]*$/, '\\');
        }
        if (/^\/+$/.test(pathText)) {
            return '/';
        }
        return pathText.replace(/[\\/]+$/, '');
    }

    function getPathLeafName(pathText: string) {
        var normalized = trimPathTrailingSeparators(pathText);
        if (!normalized || normalized === '/') return '';
        var parts = normalized.split(/[\\/]+/);
        return parts.length ? parts[parts.length - 1] : '';
    }

    function pathEndsWithAppFolder(pathText: string) {
        return getPathLeafName(pathText).toLowerCase() === STORAGE_APP_FOLDER_NAME.toLowerCase();
    }

    function normalizeCustomStorageRootForDisplay(pathText: string) {
        var normalized = trimPathTrailingSeparators(pathText);
        if (!normalized || pathEndsWithAppFolder(normalized)) {
            return normalized;
        }
        if (normalized === '/') {
            return '/' + STORAGE_APP_FOLDER_NAME;
        }
        if (/^[A-Za-z]:\\$/.test(normalized)) {
            return normalized + STORAGE_APP_FOLDER_NAME;
        }
        var separator = normalized.lastIndexOf('\\') > normalized.lastIndexOf('/') ? '\\' : '/';
        return normalized + separator + STORAGE_APP_FOLDER_NAME;
    }

    function applyCustomStorageRootDisplay(pathText: string) {
        var normalized = normalizeCustomStorageRootForDisplay(pathText);
        if (state.customInput) {
            state.customInput.value = normalized;
        }
        state.otherSelection.key = 'custom';
        state.otherSelection.path = normalized;
        return normalized;
    }

    function shouldRequestAppShutdownBeforeClose() {
        if (state.phase === 'selection_intro'
            || state.phase === 'selection_required'
            || state.phase === 'maintenance'
            || state.phase === 'error') {
            return true;
        }
        return shouldBlockMainUi(state.bootstrap);
    }

    async function requestStorageLocationAppShutdown() {
        var response = await fetch('/api/storage/location/exit', {
            method: 'POST',
            cache: 'no-store',
            headers: {
                'Accept': 'application/json',
                'X-Neko-Storage-Action': 'exit'
            }
        });

        var payload: StorageStatus | null = null;
        try {
            payload = await response.json();
        } catch (_) {}

        if (!response.ok || !payload || payload.ok !== true) {
            throw new Error(
                extractResponseError(
                    payload,
                    translate('storage.restartUnavailable', '当前应用暂时无法执行受控重启，请稍后重试。')
                )
            );
        }
    }

    async function closeHostWindowOnly() {
        var host = window.nekoHost || {};
        if (host && typeof host.closeWindow === 'function') {
            try {
                var result = await host.closeWindow();
                if (result && result.ok === true) return;
            } catch (_) {}
        }

        try {
            window.close();
        } catch (_) {}
    }

    async function requestHostWindowClose() {
        if (state.submitting) return;
        if (shouldRequestAppShutdownBeforeClose()) {
            try {
                await requestStorageLocationAppShutdown();
            } catch (error) {
                console.warn('[storage-location] app shutdown request before close failed', error);
                return;
            }
        }
        await closeHostWindowOnly();
    }

    function buildStorageLocationCloseButton(onClick?: () => void) {
        var closeButton = createElement('button', 'storage-location-close nk-winbtn nk-winbtn--close');
        closeButton.type = 'button';
        closeButton.setAttribute('aria-label', translate('common.close', '关闭'));
        closeButton.setAttribute('title', translate('common.close', '关闭'));
        // 叉走图标登记表（x）。这个脚本比登记表先加载，建钮时登记表可能还没到：那时先抄一份同形的路径
        var icons = window.NekoIcons;
        var xPath = icons && typeof icons.path === 'function' && icons.path('x')
            ? icons.path('x')
            : '<path d="M6 6L18 18M18 6L6 18"/>'; // 和登记表 x 同形
        closeButton.innerHTML = '<svg class="nk-icon" viewBox="0 0 24 24" data-nk-icon="x" aria-hidden="true" focusable="false">' + xPath + '</svg>';
        closeButton.addEventListener('click', onClick || requestHostWindowClose);
        return closeButton;
    }

    function buildTitleHeading(text: string) {
        var row = createElement('div', 'storage-location-title-row');
        var star = createElement('span', 'nk-star nk-star--mark nk-star--idle');
        star.setAttribute('aria-hidden', 'true');
        var heading = createElement('h2', 'storage-location-title', text);
        row.appendChild(star);
        row.appendChild(heading);
        return { row: row, heading: heading };
    }

    function pathEquals(left?: string, right?: string) {
        return String(left || '').trim() === String(right || '').trim();
    }

    function formatBytes(value: number) {
        var size = Number(value || 0);
        if (!Number.isFinite(size) || size <= 0) {
            return translate('storage.unknownBytes', '暂未估算');
        }

        var units = ['B', 'KB', 'MB', 'GB', 'TB'];
        var index = 0;
        while (size >= 1024 && index < units.length - 1) {
            size /= 1024;
            index += 1;
        }
        var digits = size >= 100 || index === 0 ? 0 : 1;
        return size.toFixed(digits) + ' ' + units[index];
    }

    function normalizeWarningCodes(value?: string[]): string[] {
        return Array.isArray(value) ? value.filter(Boolean) : [];
    }

    function buildRestartPreviewReminder() {
        return translate(
            'storage.restartPreviewReminder',
            '更改存储位置后会重启，旧数据默认保留。'
        );
    }

    function existingTargetConfirmationText() {
        return translate(
            'storage.confirmExistingTargetContent',
            '目标文件夹已经包含 N.E.K.O 运行时数据。继续后，迁移会覆盖目标中的同名运行时数据目录，目标目录里的其他文件会保留。确认继续吗？'
        );
    }

    function translateResponseErrorCode(code: string, fallbackText: string) {
        switch (String(code || '').trim()) {
            case 'migration_already_pending':
                return translate('storage.migrationAlreadyPending', '请先处理当前迁移或恢复状态，再变更存储位置。');
            case 'selected_root_empty':
                return translate('storage.selectedRootEmpty', '目标路径不能为空。');
            case 'selected_root_not_absolute':
                return translate('storage.selectedRootNotAbsolute', '目标路径必须是绝对路径。');
            case 'selected_root_inside_project':
                return translate('storage.selectedRootInsideProject', '目标路径不能位于项目目录内，请选择其他位置。');
            case 'selected_root_is_file':
            case 'selected_root_not_directory':
                return translate('storage.selectedRootNotDirectory', '目标路径必须是文件夹，不能是文件。');
            case 'selected_root_parent_missing':
                return translate('storage.selectedRootParentMissing', '找不到目标路径的父目录，无法创建，请选择其他位置。');
            case 'selected_root_parent_not_writable':
                return translate('storage.selectedRootParentNotWritable', '目标路径的父目录不可写，无法创建，请选择其他位置。');
            case 'selected_root_inside_cloudsave':
            case 'selected_root_inside_staging':
            case 'selected_root_inside_backups':
            case 'selected_root_inside_anchor_root':
                return translate('storage.selectedRootReserved', '目标路径位于保留的存储区域，请选择其他位置。');
            case 'cloudsave_local_state_unavailable':
                return translate('storage.cloudsaveLocalStateUnavailable', '本机状态目录不可用，当前会话已禁用云存档。请先修复 state 路径并重启应用，再进行存储位置变更。');
            case 'directory_picker_unavailable':
                return translate('storage.pickFolderUnavailable', '当前系统目录选择器不可用，请手动输入路径。');
            case 'insufficient_space':
                return translate('storage.blockingInsufficientSpace', '目标卷剩余空间不足，无法安全迁移。');
            // Model migration uses stable codes; raw filesystem errors and
            // internal ownership details never become page copy.
            case 'model_workshop_busy':
                return translate('storage.modelWorkshopBusy', '模型操作仍在进行，请等待完成后再迁移存储位置。');
            case 'model_workshop_pending':
                return translate('storage.modelWorkshopPending', '请先在当前存储位置处理未完成的模型安装，再重试迁移。');
            case 'model_workshop_state_unreadable':
                return translate('storage.modelWorkshopUnavailable', '无法确认模型安装状态，请检查当前存储位置并重启 N.E.K.O. 后重试。');
            case 'model_workshop_root_conflict':
                return translate('storage.modelWorkshopRootConflict', '所选位置会混用不同目录的模型和安装记录，请选择空文件夹。');
            case 'recovery_source_unavailable':
                return translate('storage.recoverySourceUnavailable', '原始数据路径当前不可用。请先重连原路径，或显式切回推荐默认路径继续当前会话。');
            case 'restart_not_required':
                return translate('storage.restartNotRequired', '目标路径与当前路径一致，不需要重启。');
            case 'restart_schedule_failed':
                return translate('storage.restartScheduleFailed', '受控重启启动失败，请稍后重试。');
            case 'restart_unavailable':
                return translate('storage.restartUnavailable', '当前应用暂时无法执行受控重启，请稍后重试。');
            case 'retained_source_cleanup_failed':
                return translate('storage.retainedSourceCleanupFailed', '清理旧数据保留目录失败，请稍后重试。');
            case 'migration_character_backup_pending':
                return translate('storage.migrationCharacterBackupPending', '上次迁移的角色备份尚未确认移交，暂时无法再次迁移。请保留旧目录及其备份，确认原存储位置可访问后重启应用。若问题持续，请检查文件占用和权限，并寻求帮助以人工核对未识别的备份。');
            case 'retained_source_character_backup_pending':
                return translate('storage.retainedSourceCharacterBackupPending', '旧目录中可能还有恢复角色所需的文件，清理已暂停。请重启应用后重试，不要手动删除旧目录或其中的备份。若问题持续，请检查文件占用和权限，并寻求帮助以人工核对未识别的备份。');
            case 'retained_source_cleanup_incomplete':
                return translate('storage.retainedSourceCleanupIncomplete', '已清理能确认复制完整的部分。以下条目与新目录不一致或缺少复制记录，已原样保留，请手动确认并删除后再点一次「清理旧数据」：');
            case 'retained_source_mismatch':
                return translate('storage.retainedSourceMismatch', '请求的清理路径与当前保留目录不一致，请刷新后重试。');
            case 'retained_source_not_found':
                return translate('storage.retainedSourceNotFound', '当前没有可清理的旧数据保留目录。');
            case 'selected_root_inside_state':
                return translate('storage.selectedRootInsideState', '该位置位于 N.E.K.O 运行时状态目录内，不能作为存储根目录。');
            case 'selected_root_unavailable':
                return translate('storage.selectedRootUnavailable', '原始数据路径当前仍不可用，请先恢复该路径后再重试。');
            case 'startup_release_failed':
                return translate('storage.startupReleaseFailed', '当前会话暂时无法解除受限启动，请重试或刷新页面后再继续。');
            case 'storage_operation_failed':
                return translate('storage.storageOperationFailed', '提交存储位置操作失败，未发生落盘改动，请稍后重试。');
            case 'storage_bootstrap_blocking':
                return translate('storage.storageBootstrapBlocking', '当前存储状态仍需恢复或迁移，暂时不能继续当前会话。');
            case 'storage_policy_rollback_failed':
                return translate('storage.storagePolicyRollbackFailed', '写入存储位置配置失败，且未能恢复原有状态，请检查本机状态目录是否可写；若仍异常请手动确认状态文件。');
            case 'startup_release_rollback_failed':
                return translate('storage.startupReleaseRollbackFailed', '解除受限启动失败且未能确认原有状态已恢复，请检查或恢复状态文件。');
            case 'restart_rollback_failed':
                return translate('storage.restartRollbackFailed', '受控重启失败且未能确认原有状态已恢复，请检查或恢复状态文件。');
            case 'storage_policy_write_failed':
                return translate('storage.storagePolicyWriteFailed', '写入存储位置配置失败，已恢复原有状态，请检查本机状态目录是否可写后重试。');
            case 'storage_state_unreadable':
                return translate('storage.storageStateUnreadable', '写入存储位置配置失败：状态文件当前无法读取（可能不存在，或所在目录不可访问），未发生落盘改动，请稍后重试或检查本机状态目录是否可访问。');
            case 'storage_state_invalid':
                return translate('storage.storageStateInvalid', '存储状态文件内容损坏或格式无效，未发生落盘改动，请检查或恢复状态文件。');
            case 'target_confirmation_required':
                return existingTargetConfirmationText();
            case 'target_not_empty':
                return translate('storage.targetNotEmpty', '目标路径已经包含运行时数据，请确认目标目录后再继续迁移。');
            case 'target_not_writable':
            case 'selected_root_not_writable':
                return translate('storage.blockingTargetNotWritable', '目标路径当前不可写，无法开始迁移流程。');
            default:
                return fallbackText || '';
        }
    }

    function translatePreflightBlocking(preflight: Preflight) {
        if (!preflight || !preflight.blocking_error_code) return '';
        return translateResponseErrorCode(
            preflight.blocking_error_code,
            translate('storage.blockingGeneric', '当前无法使用所选存储位置，请换一个位置或稍后重试。')
        );
    }

    function translateMaintenanceSubtitle(statusPayload: StorageStatus, fallbackText?: string) {
        var blockingReason = String(
            statusPayload && (
                statusPayload.blocking_reason
                || (statusPayload.storage && statusPayload.storage.blocking_reason)
            ) || ''
        ).trim();

        switch (blockingReason) {
            case 'migration_pending':
                return translate('storage.maintenanceWaitingSubtitle', '正在关闭，数据会在关闭后迁移并自动重启。');
            case 'recovery_required':
                return translate('storage.recoveryRequired', '检测到需要恢复的存储状态，请先重新确认本次使用的存储位置。');
            case 'selection_required':
                return '';
            default:
                return fallbackText || translate('storage.maintenanceWaitingSubtitle', '正在关闭，数据会在关闭后迁移并自动重启。');
        }
    }

    function extractPreflightDetails(payload: StorageStatus | null, fallbackTargetPath: string): Preflight {
        if (!payload || typeof payload !== 'object') {
            return {
                target_root: String(fallbackTargetPath || '').trim(),
                estimated_required_bytes: 0,
                target_free_bytes: 0,
                permission_ok: true,
                warning_codes: [],
                target_has_existing_content: false,
                requires_existing_target_confirmation: false,
                existing_target_confirmation_message: '',
                blocking_error_code: '',
                blocking_error_message: ''
            };
        }

        return {
            target_root: String(payload.target_root || payload.selected_root || fallbackTargetPath || '').trim(),
            estimated_required_bytes: Number(payload.estimated_required_bytes || 0),
            target_free_bytes: Number(payload.target_free_bytes || 0),
            permission_ok: payload.permission_ok !== false,
            warning_codes: normalizeWarningCodes(payload.warning_codes),
            restart_mode: String(payload.restart_mode || 'migrate_after_shutdown').trim(),
            target_has_existing_content: payload.target_has_existing_content === true,
            target_work_revision: typeof payload.target_work_revision === 'string' ? payload.target_work_revision : '',
            requires_existing_target_confirmation: payload.requires_existing_target_confirmation === true,
            existing_target_confirmation_message: String(payload.existing_target_confirmation_message || '').trim(),
            blocking_error_code: String(payload.blocking_error_code || '').trim(),
            blocking_error_message: String(payload.blocking_error_message || '').trim()
        };
    }

    function registerActionButton(button: HTMLButtonElement) {
        if (!button) return button;
        state.actionButtons.push(button);
        return button;
    }

    function resolveStartupDecision(payload: StartupDecision) {
        state.startupDecision.resolve(payload || {
            canContinue: true,
            reason: 'continue_current_session',
        });
    }

    function setPhase(phase: StoragePhase) {
        state.phase = phase;
        if (!state.overlay || !state.loadingView || !state.maintenanceView || !state.selectionIntroView
                || !state.selectionView || !state.errorView) return;

        state.overlay.hidden = phase === 'hidden';
        document.body.classList.toggle('storage-location-modal-open', phase !== 'hidden');

        state.loadingView.hidden = phase !== 'loading';
        state.maintenanceView.hidden = phase !== 'maintenance';
        state.selectionIntroView.hidden = phase !== 'selection_intro';
        state.selectionView.hidden = phase !== 'selection_required';
        state.errorView.hidden = phase !== 'error';
    }

    function hideOverlay() {
        // 正常模式下，覆盖层关闭后是否再次出现由后端状态决定：
        // 首次未完成、存在待迁移检查点或恢复态时仍会阻断，其余情况直接放行。
        setPhase('hidden');
    }

    function setSubmitting(submitting: boolean) {
        state.submitting = !!submitting;
        state.actionButtons.forEach(function (button) {
            button.disabled = state.submitting || !!button.dataset.forceDisabled;
        });
        if (state.customInput) {
            state.customInput.disabled = state.submitting;
        }
    }

    function setSelectionStatus(message: string, isError: boolean, options?: { i18nKey: string; i18nFallback: string }) {
        // options.i18nKey + options.i18nFallback 表示这条 status 是翻译出来的，
        // rebuildModalForLocale 切语言后会用 translate(key, fallback) 重新算文案。
        // 不传 options 则视作运行时动态文本（如后端 error.message），rebuild 时
        // 沿用旧文案不重译。
        var text = String(message || '').trim();
        if (text && options && options.i18nKey) {
            state.selectionStatusI18nKey = String(options.i18nKey);
            state.selectionStatusI18nFallback = String(options.i18nFallback || '');
        } else {
            state.selectionStatusI18nKey = '';
            state.selectionStatusI18nFallback = '';
        }
        if (!state.selectionStatus) return;
        state.selectionStatus.hidden = !text;
        state.selectionStatus.textContent = text;
        state.selectionStatus.classList.toggle('storage-location-note--error', !!isError && !!text);
    }

    function setSelectionStatusByKey(key: string, fallback: string, isError: boolean) {
        setSelectionStatus(translate(key, fallback), isError, {
            i18nKey: key,
            i18nFallback: fallback,
        });
    }

    function setLoadingCopy(title: string, subtitle: string) {
        if (state.loadingTitle && typeof title === 'string' && title) {
            state.loadingTitle.textContent = title;
        }
        if (state.loadingSubtitle && typeof subtitle === 'string' && subtitle) {
            state.loadingSubtitle.textContent = subtitle;
        }
    }

    function setMaintenanceCopy(title: string | null, subtitle: string | null, status?: string) {
        if (state.maintenanceTitle && typeof title === 'string' && title) {
            state.maintenanceTitle.textContent = title;
        }
        if (state.maintenanceSubtitle) {
            state.maintenanceSubtitle.textContent = buildMaintenanceSubtitleText(subtitle, status);
        }
    }

    function buildMaintenanceSubtitleText(subtitle: string | null, status?: string) {
        var subtitleText = String(subtitle || '').trim();
        var statusText = String(status || '').trim();
        if (!statusText || statusText === subtitleText || isRedundantMaintenanceStatus(statusText)) {
            return subtitleText;
        }
        return subtitleText ? subtitleText + ' ' + statusText : statusText;
    }

    function isRedundantMaintenanceStatus(text: string) {
        var normalized = String(text || '').trim();
        return normalized === translate('storage.maintenanceWaitingStatus', '服务尚未恢复前，页面会继续停留在这里并自动重试连接。')
            || normalized === translate('storage.maintenanceClosingStatus', '正在关闭...');
    }

    function sleep(ms: number): Promise<void> {
        return new Promise(function (resolve) {
            window.setTimeout(resolve, ms);
        });
    }

    function shouldBlockMainUi(statusPayload: StorageStatus | null) {
        if (!statusPayload || typeof statusPayload !== 'object') {
            return true;
        }

        var storage = statusPayload.storage || {};
        return statusPayload.ready !== true
            || statusPayload.status === 'migration_required'
            || !!storage.selection_required
            || !!storage.migration_pending
            || !!storage.recovery_required;
    }

    function shouldShowSelectionView(bootstrapPayload: StorageStatus | null) {
        if (!bootstrapPayload || typeof bootstrapPayload !== 'object') {
            return false;
        }

        var blockingReason = String(bootstrapPayload.blocking_reason || '').trim();
        return blockingReason === 'selection_required'
            || blockingReason === 'recovery_required'
            || !!bootstrapPayload.selection_required
            || !!bootstrapPayload.recovery_required;
    }

    function shouldShowMaintenanceView(bootstrapPayload: StorageStatus | null) {
        if (!bootstrapPayload || typeof bootstrapPayload !== 'object') {
            return false;
        }

        var blockingReason = String(bootstrapPayload.blocking_reason || '').trim();
        return blockingReason === 'migration_pending'
            || (!!bootstrapPayload.migration_pending && !bootstrapPayload.recovery_required);
    }

    async function fetchSystemStatus(): Promise<StorageStatus> {
        var response = await fetch('/api/system/status', {
            cache: 'no-store',
            headers: {
                'Accept': 'application/json'
            }
        });
        if (!response.ok) {
            throw new Error('system status request failed: ' + response.status);
        }

        var payload: StorageStatus = await response.json();
        if (!payload || payload.ok !== true) {
            throw new Error(
                translate('storage.systemStatusUnexpected', '存储启动状态接口返回了未识别的结果。')
            );
        }
        state.systemStatus = payload;
        return payload;
    }

    async function fetchStorageLocationStatus(): Promise<StorageStatus> {
        var response = await fetch('/api/storage/location/status', {
            cache: 'no-store',
            headers: {
                'Accept': 'application/json'
            }
        });
        if (!response.ok) {
            throw new Error('storage location status request failed: ' + response.status);
        }

        var payload: StorageStatus = await response.json();
        if (!payload || payload.ok !== true) {
            throw new Error(
                translate('storage.statusUnexpected', '存储维护状态接口返回了未识别的结果。')
            );
        }
        return payload;
    }

    async function fetchStorageLocationBootstrap(): Promise<StorageStatus> {
        var response = await fetch('/api/storage/location/bootstrap', {
            cache: 'no-store',
            headers: {
                'Accept': 'application/json'
            }
        });
        if (!response.ok) {
            throw new Error('bootstrap request failed: ' + response.status);
        }
        return response.json();
    }

    async function waitForSystemStatus() {
        var lastError: unknown = null;

        for (var attempt = 0; attempt < 20; attempt += 1) {
            try {
                var payload = await fetchSystemStatus();
                if (payload.status !== 'starting') {
                    return payload;
                }
            } catch (error) {
                lastError = error;
            }

            setLoadingCopy(
                translate('storage.loadingTitle', '正在确认存储布局状态'),
                translate('storage.loadingWaitSubtitle', '主业务界面会在存储状态确认完成后再继续加载。')
            );
            await sleep(250);
        }

        throw lastError || new Error(
            translate('storage.systemStatusUnavailable', '暂时无法确认本地服务状态，请重试。')
        );
    }

    function resetPreviewState() {
        state.pendingSelection.path = '';
        state.pendingSelection.source = '';
        state.pendingSelection.preflight = null;
        if (state.previewPanel) {
            state.previewPanel.hidden = true;
        }
        if (state.selectionActions) {
            state.selectionActions.hidden = false;
        }
    }

    function needsMigrationUpgrade(payload?: StorageStatus | null) {
        if (!payload) return false;
        var migration = payload.migration;
        var currentRoot = payload.current_root || payload.effective_root;
        return !!(migration && migration.status === 'failed'
            && migration.error_code === 'migration_requires_newer_version'
            && (!payload.migration_stage || payload.migration_stage === 'failed')
            && (!currentRoot || pathEquals(currentRoot, migration.source_root)));
    }

    function migrationUpgradeMessage() {
        return translate('storage.migrationRequiresNewerVersion',
            '当前版本无法迁移作品。请选择“保持当前路径”继续使用原目录，更新到支持作品迁移的版本后再发起迁移。');
    }

    function updateSelectionSummary() {
        if (!state.bootstrap || !state.banner) return;

        var currentRoot = state.bootstrap.current_root || '';
        var recommendedRoot = state.bootstrap.recommended_root || '';

        if (state.currentPath) {
            state.currentPath.textContent = currentRoot;
            state.currentPath.title = currentRoot;
        }
        if (state.recommendedPath) {
            state.recommendedPath.textContent = recommendedRoot;
            state.recommendedPath.title = recommendedRoot;
        }
        if (state.recommendedButton) {
            var recommendedDisabled = !String(recommendedRoot || '').trim();
            state.recommendedButton.dataset.forceDisabled = recommendedDisabled ? '1' : '';
            state.recommendedButton.disabled = state.submitting || recommendedDisabled;
            state.recommendedButton.title = recommendedDisabled ? '' : recommendedRoot;
        }

        if (state.bootstrap.migration_pending) {
            state.banner.hidden = false;
            state.banner.textContent = translate(
                'storage.migrationPending',
                '检测到尚未完成的迁移计划。当前主页会继续保持阻断，直到服务恢复到可继续状态。'
            );
        } else if (state.bootstrap.recovery_required) {
            state.banner.hidden = false;
            var recovery = needsMigrationUpgrade(state.bootstrap)
                ? migrationUpgradeMessage()
                : translate('storage.recoveryRequired', '检测到需要恢复的存储状态，请先重新确认本次使用的存储位置。');
            state.banner.textContent = withRetainedHobbyPaths(recovery, state.bootstrap.migration);
        } else {
            state.banner.hidden = true;
            state.banner.textContent = '';
        }

        updateOtherButtonState();
    }

    function updateOtherButtonState() {
        if (!state.useOtherButton) return;
        var disabled = !String(state.otherSelection.path || '').trim();
        state.useOtherButton.dataset.forceDisabled = disabled ? '1' : '';
        state.useOtherButton.disabled = state.submitting || disabled;
    }

    function backToSelection() {
        resetPreviewState();
        setSelectionStatus('', false);
        if (state.customInput) state.customInput.focus();
        setPhase('selection_required');
    }

    function shouldShowSelectionIntro(bootstrapPayload: StorageStatus | null) {
        if (!shouldShowSelectionView(bootstrapPayload)) {
            return false;
        }
        if (!bootstrapPayload || typeof bootstrapPayload !== 'object') {
            return false;
        }
        var blockingReason = String(bootstrapPayload.blocking_reason || '').trim();
        return blockingReason === 'selection_required'
            || (!!bootstrapPayload.selection_required && !bootstrapPayload.recovery_required && !bootstrapPayload.migration_pending);
    }

    function showStorageSelection() {
        resetPreviewState();
        setSelectionStatus('', false);
        updateSelectionSummary();
        setPhase(shouldShowSelectionIntro(state.bootstrap) ? 'selection_intro' : 'selection_required');
    }

    function continueFromSelectionIntro() {
        updateSelectionSummary();
        setPhase('selection_required');
        if (state.customInput) {
            state.customInput.focus();
        }
    }

    function getDirectoryPickerStartPath() {
        var currentInputPath = String(state.customInput && state.customInput.value || '').trim();
        if (currentInputPath) return currentInputPath;
        if (String(state.otherSelection.path || '').trim()) return String(state.otherSelection.path || '').trim();
        if (state.bootstrap) {
            if (String(state.bootstrap.recommended_root || '').trim()) return String(state.bootstrap.recommended_root || '').trim();
            if (String(state.bootstrap.current_root || '').trim()) return String(state.bootstrap.current_root || '').trim();
        }
        return '';
    }

    async function pickDirectoryWithHostBridge(startPath: string): Promise<DirectoryChoice | null> {
        var host = window.nekoHost;
        if (!host || typeof host.pickDirectory !== 'function') {
            return null;
        }

        try {
            var result = await host.pickDirectory({
                startPath: startPath,
                title: translate('storage.pickFolder', '选择文件夹')
            });
            if (!result || typeof result !== 'object') {
                throw new Error('Host directory picker returned an invalid result.');
            }
            if (result.cancelled) {
                return {
                    ok: true,
                    cancelled: true,
                    selected_root: ''
                };
            }
            var selectedRoot = String(result.selected_root || '').trim();
            if (!selectedRoot) {
                throw new Error('Host directory picker returned an empty path.');
            }
            return {
                ok: true,
                cancelled: false,
                selected_root: selectedRoot
            };
        } catch (error) {
            console.warn('[storage-location] host directory picker failed, falling back to backend picker', error);
            return null;
        }
    }

    async function pickDirectoryWithBackend(startPath: string): Promise<DirectoryChoice> {
        var response = await fetch('/api/storage/location/pick-directory', {
            method: 'POST',
            headers: {
                'Accept': 'application/json',
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({
                start_path: startPath
            })
        });

        var payload: DirectoryChoice | null = null;
        try {
            payload = await response.json();
        } catch (_) {}

        if (!response.ok || !payload || payload.ok !== true) {
            throw new Error(
                extractResponseError(
                    payload,
                    translate('storage.pickFolderFailed', '打开文件夹选择器失败，请手动输入路径。')
                )
            );
        }

        return payload;
    }

    function getHostBridge() {
        var host = window.nekoHost;
        return host && typeof host === 'object' ? host : null;
    }

    async function openPathWithHostBridge(pathText?: string | null) {
        var normalizedPath = String(pathText || '').trim();
        if (!normalizedPath) return;

        var host = getHostBridge();
        if (!host || typeof host.openPath !== 'function') {
            if (typeof window.showStatusToast === 'function') {
                window.showStatusToast(
                    translate('storage.openPathFailed', '当前环境无法打开该目录，请手动前往路径。'),
                    4000
                );
            }
            return;
        }

        try {
            var result = await host.openPath({ path: normalizedPath });
            if (result && result.ok === false) {
                throw new Error(result.error || 'openPath failed');
            }
        } catch (error) {
            console.warn('[storage-location] host openPath failed', error);
            if (typeof window.showStatusToast === 'function') {
                window.showStatusToast(
                    translate('storage.openPathFailed', '当前环境无法打开该目录，请手动前往路径。'),
                    4000
                );
            }
        }
    }

    async function pickOtherDirectory() {
        if (!state.customInput) return;

        setSubmitting(true);
        setSelectionStatus('', false);
        try {
            var startPath = getDirectoryPickerStartPath();
            var payload = await pickDirectoryWithHostBridge(startPath);
            if (!payload) {
                payload = await pickDirectoryWithBackend(startPath);
            }

            if (payload.cancelled) {
                return;
            }

            var selectedRoot = String(payload.selected_root || '').trim();
            if (!selectedRoot) {
                return;
            }

            applyCustomStorageRootDisplay(selectedRoot);
            updateOtherButtonState();
            state.customInput.focus();
        } catch (error) {
            setSelectionStatus(
                String((problemMessage(error)) || error || translate('storage.pickFolderFailed', '打开文件夹选择器失败，请手动输入路径。')),
                true
            );
        } finally {
            setSubmitting(false);
        }
    }

    function updateRestartPreviewPreflight(preflight: Preflight) {
        if (!preflight) return;
        if (state.previewText) {
            state.previewText.textContent = buildRestartPreviewReminder();
        }
        if (state.previewEstimated) {
            state.previewEstimated.textContent = formatBytes(preflight.estimated_required_bytes);
        }
        if (state.previewFreeSpace) {
            state.previewFreeSpace.textContent = formatBytes(preflight.target_free_bytes);
        }
        if (state.previewBlocking) {
            var blockingText = translatePreflightBlocking(preflight);
            var confirmationText = preflight.requires_existing_target_confirmation === true
                ? existingTargetConfirmationText()
                : '';
            var noteText = blockingText || confirmationText;
            state.previewBlocking.hidden = !noteText;
            state.previewBlocking.textContent = noteText;
            state.previewBlocking.classList.toggle('storage-location-note--error', !!blockingText);
        }
        if (state.previewConfirmButton) {
            state.previewConfirmButton.dataset.forceDisabled = preflight.blocking_error_code ? '1' : '';
            state.previewConfirmButton.disabled = state.submitting || !!state.previewConfirmButton.dataset.forceDisabled;
        }
    }

    // 仅根据 preflight 填充预览面板的字段并显示预览面板，不切换 phase、
    // 不清空 selectionStatus。供 showRestartRequired 走完整流程，以及
    // rebuildModalForLocale 在快照恢复路径上单独使用。
    function populateRestartPreview(payload: StorageStatus, fallbackTargetPath: string, selectionSource: string) {
        if (!state.bootstrap || !state.previewPanel || !state.previewText) return null;

        var preflight = extractPreflightDetails(payload, fallbackTargetPath);
        state.pendingSelection.path = preflight.target_root || '';
        state.pendingSelection.source = selectionSource || '';
        state.pendingSelection.preflight = preflight;
        if (preflight.restart_mode === 'rebind_only') {
            state.previewText.textContent = translate(
                'storage.rebindPreviewNotice',
                '后端已确认：原路径已经可以重新连接。后续会重启到该路径，本次不会复制运行时数据。'
            );
            if (state.previewConfirmButton) {
                state.previewConfirmButton.textContent = translate('storage.confirmReconnect', '确认并重启到原路径');
            }
        } else {
            state.previewText.textContent = buildRestartPreviewReminder();
            if (state.previewConfirmButton) {
                state.previewConfirmButton.textContent = translate('storage.confirmRestart', '确认并重启');
            }
        }
        updateRestartPreviewPreflight(preflight);
        state.previewPanel.hidden = false;
        if (state.selectionActions) {
            state.selectionActions.hidden = true;
        }
        return preflight;
    }

    function showRestartRequired(payload: StorageStatus, fallbackTargetPath: string, selectionSource: string) {
        if (!populateRestartPreview(payload, fallbackTargetPath, selectionSource)) return;
        setSelectionStatus('', false);
        setPhase('selection_required');
    }

    function buildMaintenanceStatusText(statusPayload: StorageStatus) {
        if (!statusPayload || typeof statusPayload !== 'object') {
            return translate('storage.maintenanceWaitingStatus', '服务尚未恢复前，页面会继续停留在这里并自动重试连接。');
        }

        if (String(statusPayload.blocking_reason || '').trim() === 'recovery_required') {
            return translate('storage.recoveryRequired', '检测到需要恢复的存储状态，请先重新确认本次使用的存储位置。');
        }
        return translate('storage.maintenanceWaitingStatus', '服务尚未恢复前，页面会继续停留在这里并自动重试连接。');
    }

    function canAcceptTarget(migration?: StorageMigration | null): migration is StorageMigration & { transaction_root: string } {
        return !!(migration && migration.can_accept_target === true && migration.transaction_root);
    }

    function maintenanceTransactionPath(migration: StorageMigration) {
        if (migration.transaction_root) return migration.transaction_root;
        // Older launchers only supply the root and transaction ID. This
        // fallback is for display only, never for confirming an acceptance.
        var root = String(migration.target_root || '').trim();
        var prefix = String(migration.txid || '').slice(0, 12);
        if (!root || !/^[0-9a-f]{12}$/.test(prefix)) return root;
        var separator = /^(?:[A-Za-z]:\\|\\\\)/.test(root) ? '\\' : '/';
        return [root, '.smtx', prefix].join(separator);
    }

    function buildMaintenanceProgressModel(statusPayload?: StorageStatus | null): MaintenanceProgress {
        var lifecycleState = String(
            statusPayload && (statusPayload.lifecycle_state || statusPayload.status) || ''
        ).trim();
        var migrationStage = String(
            statusPayload && (statusPayload.migration_stage || (statusPayload.migration && statusPayload.migration.status)) || ''
        ).trim();
        var restartMode = String(
            statusPayload && statusPayload.restart_mode
            || state.pendingSelection && state.pendingSelection.preflight && state.pendingSelection.preflight.restart_mode
            || ''
        ).trim();
        var isRebindOnly = restartMode === 'rebind_only';
        var migrationErrorCode = String(
            statusPayload && statusPayload.migration && statusPayload.migration.error_code || ''
        ).trim();
        // The commit could not be confirmed (unreadable policy): the stage
        // stays committing so the next start decides again, but nothing is
        // running until then.
        var commitAmbiguous = migrationStage === 'committing' && migrationErrorCode === 'migration_commit_ambiguous';
        var hasError = lifecycleState === 'recovery_required' || migrationStage === 'failed' || migrationStage === 'rollback_required' || commitAmbiguous;
        var percent = 14;
        var activeIndex = 0;
        var label = translate('storage.progressWaitingShutdown', '正在关闭');

        if (lifecycleState === 'ready') {
            percent = 100;
            activeIndex = 3;
            label = translate('storage.progressRecovered', '服务已恢复，正在重新连接页面');
        } else {
            switch (migrationStage) {
                case 'pending':
                    percent = 18;
                    activeIndex = 0;
                    label = translate('storage.progressPending', '正在关闭');
                    break;
                case 'preflight':
                    percent = 34;
                    activeIndex = 1;
                    label = isRebindOnly
                        ? translate('storage.progressRebindPreflight', '正在准备重连原始存储位置')
                        : translate('storage.progressPreflight', '正在检查目标位置并准备迁移');
                    break;
                case 'copying':
                    percent = 56;
                    activeIndex = 1;
                    label = translate('storage.progressCopying', '正在迁移运行时数据');
                    break;
                case 'verifying':
                    percent = 74;
                    activeIndex = 2;
                    label = translate('storage.progressVerifying', '正在校验迁移结果');
                    break;
                case 'committing':
                    activeIndex = 2;
                    if (commitAmbiguous) {
                        percent = 100;
                        label = translate('storage.progressCommitAmbiguous', '无法确认新的存储位置是否已经生效（存储策略文件无法读取或已损坏），迁移已暂停，新旧两边的数据都原样保留。请重启应用重试；如果仍然如此，请检查数据目录下 state 文件夹里的存储策略文件。');
                    } else {
                        percent = 86;
                        label = translate('storage.progressCommitting', '正在提交新的存储位置');
                    }
                    break;
                case 'retaining_source':
                    percent = 94;
                    activeIndex = 2;
                    label = translate('storage.progressRetaining', '正在保留旧数据目录以便后续手动清理');
                    break;
                case 'completed':
                    percent = 98;
                    activeIndex = 3;
                    label = translate('storage.progressCompleted', '迁移已完成，正在恢复服务');
                    break;
                case 'failed':
                case 'rollback_required':
                    percent = 100;
                    activeIndex = 2;
                    var migrationPayload = statusPayload && statusPayload.migration;
                    if (needsMigrationUpgrade(statusPayload)) {
                        label = migrationUpgradeMessage();
                    } else if (migrationStage === 'rollback_required' && migrationErrorCode === 'migration_hobby_keep_failed') {
                        label = translate('storage.progressHobbyKeepFailed', '未能另存作品。请保留原件和下方事务目录，关闭占用相关文件的程序后重启应用重试。若仍无法恢复，请联系支持人员。');
                        if (migrationPayload?.transaction_root) label += '\n' + migrationPayload.transaction_root;
                    } else if (migrationStage === 'rollback_required' && migrationErrorCode === 'migration_hobby_stage_review') {
                        label = translate('storage.progressHobbyStageReview', '暂存的作品与原件不一致，迁移已暂停。请保留原件和下方事务目录，联系支持人员核对后再继续。')
                            + ' ' + maintenanceTransactionPath(migrationPayload || {});
                    } else if (migrationPayload && migrationPayload.error_code === 'migration_source_missing') {
                        // Nothing is rolled back until the source is back; tell
                        // the user which directory that is instead of "waiting".
                        label = translate('storage.progressSourceMissing', '原始数据目录或其中的数据不见了，迁移已暂停，新旧两边的数据都原样保留。请把原始数据目录恢复原样后重启：')
                            + ' ' + String(migrationPayload.source_root || '').trim();
                    } else if (migrationPayload && (
                        migrationPayload.error_code === 'migration_publish_conflict'
                        || migrationPayload.error_code === 'migration_stage_unreadable'
                    )) {
                        // The original target data lives in the transaction
                        // backup, the staged copies in its stage; deleting
                        // that directory would lose them.
                        label = migrationPayload.error_code === 'migration_stage_unreadable'
                            ? translate('storage.progressStageUnreadable', '迁移暂存的数据无法读取，迁移已暂停，新旧两边的数据都原样保留。暂存数据在下面这个事务目录的 stage 里，请勿删除，检查它的读取权限后重启应用：')
                            : translate('storage.progressPublishConflict', '迁移时目标位置被其他程序重新创建，迁移已暂停，新旧数据都已保留。原来的数据在下面这个事务目录的 backup 里，请勿删除，确认后再手动处理：');
                        label += ' ' + maintenanceTransactionPath(migrationPayload || {});
                    } else {
                        label = translate('storage.progressFailed', '迁移未能完成，正在等待恢复处理');
                    }
                    label = withRetainedHobbyPaths(label, migrationPayload);
                    break;
                default:
                    percent = isRebindOnly ? 38 : 14;
                    activeIndex = isRebindOnly ? 1 : 0;
                    label = isRebindOnly
                        ? translate('storage.progressRebinding', '正在关闭并重连原始路径')
                        : translate('storage.progressWaitingShutdown', '正在关闭');
                    break;
            }
        }

        return {
            percent: percent,
            activeIndex: activeIndex,
            hasError: hasError,
            label: label,
            steps: [
                translate('storage.progressStepShutdown', '正在关闭'),
                translate('storage.progressStepTransfer', '处理存储目录'),
                translate('storage.progressStepCommit', '校验并生效'),
                translate('storage.progressStepRecover', '恢复服务')
            ]
        };
    }

    function applyMaintenanceProgress(statusPayload: StorageStatus) {
        // 缓存最近一次驱动进度条渲染的 payload，供 rebuildModalForLocale 在
        // 语言切换重建后立刻按当前 locale 重渲一次进度条，避免等下一次轮询。
        state.lastMaintenanceProgressPayload = statusPayload || null;

        renderAcceptTarget();

        if (!state.maintenanceProgressBar || !state.maintenanceProgressFill) {
            return;
        }

        var progress = buildMaintenanceProgressModel(statusPayload);
        state.maintenanceProgressBar.setAttribute('aria-valuenow', String(progress.percent));
        state.maintenanceProgressBar.setAttribute('aria-valuetext', progress.label);
        state.maintenanceProgressFill.style.width = progress.percent + '%';
        if (state.maintenanceProgressLabel) {
            state.maintenanceProgressLabel.textContent = progress.label;
        }
        if (state.maintenanceProgressValue) {
            state.maintenanceProgressValue.textContent = progress.percent + '%';
        }
        state.maintenanceProgressBar.classList.toggle('is-error', !!progress.hasError);

        state.maintenanceProgressSteps.forEach(function (step, index) {
            step.textContent = progress.steps[index] || '';
            step.classList.toggle('is-active', index === progress.activeIndex);
            step.classList.toggle('is-completed', index < progress.activeIndex || progress.percent >= 100);
        });
    }

    function renderAcceptTarget() {
        // A locale change replaces both elements, even while the request is pending.
        var button = state.maintenanceAcceptTargetButton;
        var message = state.maintenanceAcceptTargetMessage;
        if (!button || !message) return;
        var migration = state.lastMaintenanceProgressPayload && state.lastMaintenanceProgressPayload.migration;
        var result = state.acceptTargetResult;
        if (!migration || !result || migration.txid !== result.txid) result = null;
        button.hidden = !canAcceptTarget(migration) || !!(result && result.accepted);
        button.disabled = state.acceptTargetInFlight;
        if (!button.hidden) {
            setMaintenanceCopy(
                translate('storage.migrationPausedTitle', '存储迁移已暂停'),
                translate('storage.migrationPausedChoice', '如果无法恢复原始数据，可以改用目标目录的现有数据。目标数据可能不完整。')
            );
        }
        message.hidden = !result;
        if (result) {
            message.textContent = result.accepted
                ? translate('storage.acceptTargetRestarting', '已选定目标目录，正在重启。暂存和备份保留在') + ' ' + result.retainedRoot
                : result.error;
        }
    }

    async function acceptPausedMigrationTarget() {
        var migration = state.lastMaintenanceProgressPayload && state.lastMaintenanceProgressPayload.migration;
        if (state.acceptTargetInFlight || !canAcceptTarget(migration)) return;

        var confirmation = [
            translate('storage.acceptTargetConfirm', '应用将使用目标目录的现有数据并重启。目标数据可能不完整，暂存和备份会保留。'),
            translate('storage.acceptTargetPath', '目标目录') + '\n' + migration.target_root,
            translate('storage.acceptTargetRetained', '暂存和备份目录') + '\n' + migration.transaction_root
        ].join('\n\n');
        if (!window.confirm(confirmation)) return;

        state.acceptTargetInFlight = true;
        state.acceptTargetResult = null;
        renderAcceptTarget();
        var failed = translate('storage.acceptTargetFailed', '无法使用目标目录结束迁移，请检查存储状态后重试。');
        try {
            var response = await fetch('/api/storage/location/migration/accept-target', {
                method: 'POST',
                headers: {
                    'Accept': 'application/json',
                    'Content-Type': 'application/json',
                    'X-Neko-Storage-Action': 'accept-target'
                },
                body: JSON.stringify({ txid: migration.txid, confirmed: true })
            });
            var payload: (StorageStatus & { retained_transaction_root?: string }) | null = await response.json().catch(function () { return null; });
            if (!response.ok || !payload || payload.result !== 'restart_initiated') {
                throw new Error(extractResponseError(payload, failed));
            }
            state.acceptTargetResult = {
                txid: migration.txid, accepted: true, retainedRoot: payload.retained_transaction_root
            };
        } catch (error) {
            state.acceptTargetResult = { txid: migration.txid, error: String(problemMessage(error) || failed) };
        } finally {
            state.acceptTargetInFlight = false;
            renderAcceptTarget();
        }
    }

    function buildCompletionNoticeCard(): CompletionView {
        if (state.completionView) return state.completionView;

        var card = createElement('section', 'storage-location-completion-card nk nk-glass--sky nk-shell-enter');
        card.hidden = true;
        card.appendChild(buildStorageLocationCloseButton(dismissCompletionNotice));

        var title = createElement('h3', 'storage-location-panel-title', translate('storage.completionTitle', '存储迁移已完成'));
        var pathList = createElement('div', 'storage-location-path-list storage-location-completion-path-list nk-card');

        var targetItem = buildInfoPathRow(translate('storage.targetLabel', '当前生效路径'), 'storage-location-completion-path-item');
        var retainedItem = buildInfoPathRow(translate('storage.retainedRoot', '旧数据目录'), 'storage-location-completion-path-item');
        var openTargetButton = createElement('button', 'storage-location-completion-link', translate('storage.openTargetRoot', '打开当前路径'));
        openTargetButton.type = 'button';
        openTargetButton.addEventListener('click', function () {
            openPathWithHostBridge(state.completionNotice && state.completionNotice.target_root);
        });
        targetItem.item.appendChild(openTargetButton);

        var openRetainedButton = createElement('button', 'storage-location-completion-link', translate('storage.openRetainedRoot', '打开旧数据目录'));
        openRetainedButton.type = 'button';
        openRetainedButton.addEventListener('click', function () {
            openPathWithHostBridge(state.completionNotice && state.completionNotice.retained_root);
        });
        retainedItem.item.appendChild(openRetainedButton);
        pathList.appendChild(targetItem.item);
        pathList.appendChild(retainedItem.item);
        var skippedNote = createElement('p', 'storage-location-completion-skipped', '');
        skippedNote.setAttribute('role', 'status');
        skippedNote.hidden = true;

        var actions = createElement('div', 'storage-location-actions storage-location-completion-actions');
        var cleanupButton = createElement('button', 'storage-location-btn storage-location-btn--primary nk-btn nk-btn--primary nk-btn--sm', translate('storage.cleanupRetainedRoot', '清理旧数据'));
        cleanupButton.type = 'button';
        cleanupButton.addEventListener('click', cleanupRetainedSourceRoot);
        actions.appendChild(cleanupButton);

        var deferButton = createElement('button', 'storage-location-btn storage-location-completion-later nk-btn nk-btn--ghost nk-btn--sm', translate('storage.deferRetainedRootCleanup', '暂时不处理'));
        deferButton.type = 'button';
        deferButton.setAttribute('data-nk-ghost-exit', 'true');
        deferButton.addEventListener('click', deferCompletionNoticeForSession);
        actions.appendChild(deferButton);

        state.completionView = {
            card, title, paths: pathList, skipped: skippedNote,
            target: targetItem.value, retained: retainedItem.value, retainedLabel: retainedItem.label,
            openTargetButton, openRetainedButton, cleanupButton,
        };

        title.classList.add('storage-location-panel-title--with-close');
        title.classList.add('storage-location-completion-drag-handle');
        card.appendChild(title);
        card.appendChild(pathList);
        card.appendChild(skippedNote);
        card.appendChild(actions);
        document.body.appendChild(card);
        installCompletionCardDragging(card);
        return state.completionView;
    }

    function installCompletionCardDragging(card: HTMLElement) {
        var dragState: { offsetX: number; offsetY: number; width: number; height: number } | null = null;

        function isInteractiveTarget(target: EventTarget | null) {
            return !!(
                target
                && 'closest' in target && typeof target.closest === 'function'
                && target.closest('button, a, input, textarea, select, [role="button"], .storage-location-completion-skipped')
            );
        }

        function moveCard(clientX: number, clientY: number) {
            if (!dragState) return;
            var nextLeft = clientX - dragState.offsetX;
            var nextTop = clientY - dragState.offsetY;
            var maxLeft = Math.max(0, window.innerWidth - dragState.width);
            var maxTop = Math.max(0, window.innerHeight - dragState.height);

            card.style.left = Math.min(Math.max(0, nextLeft), maxLeft) + 'px';
            card.style.top = Math.min(Math.max(0, nextTop), maxTop) + 'px';
            card.style.right = 'auto';
            card.style.bottom = 'auto';
        }

        function stopDragging() {
            if (!dragState) return;
            dragState = null;
            card.classList.remove('is-dragging');
            document.removeEventListener('pointermove', onPointerMove);
            document.removeEventListener('pointerup', stopDragging);
            document.removeEventListener('pointercancel', stopDragging);
        }

        function onPointerMove(event: PointerEvent) {
            moveCard(event.clientX, event.clientY);
        }

        card.addEventListener('pointerdown', function (event) {
            if (event.button !== 0 || isInteractiveTarget(event.target)) {
                return;
            }

            var rect = card.getBoundingClientRect();
            dragState = {
                offsetX: event.clientX - rect.left,
                offsetY: event.clientY - rect.top,
                width: rect.width,
                height: rect.height
            };
            card.style.width = rect.width + 'px';
            card.style.left = rect.left + 'px';
            card.style.top = rect.top + 'px';
            card.style.right = 'auto';
            card.style.bottom = 'auto';
            card.classList.add('is-dragging');
            document.addEventListener('pointermove', onPointerMove);
            document.addEventListener('pointerup', stopDragging);
            document.addEventListener('pointercancel', stopDragging);
            event.preventDefault();
        });
    }

    // A dragged card is pinned by its top edge, so text added later grows it
    // downwards. Pull it back up when that would push its buttons off screen.
    function keepDraggedCardInWindow(card: HTMLElement) {
        if (!card.style.top) return;
        var rect = card.getBoundingClientRect();
        var maxTop = Math.max(0, window.innerHeight - rect.height);
        if (rect.top > maxTop) {
            card.style.top = maxTop + 'px';
        }
    }

    function applyCompletionNotice(notice?: CompletionNotice | null) {
        state.completionNotice = notice && typeof notice === 'object' ? notice : null;
        var targetAccepted = state.completionNotice && state.completionNotice.accepted_existing_target === true;
        var copiesOnly = state.completionNotice && state.completionNotice.copiesOnly;
        if (!state.completionNotice || (!copiesOnly && (state.completionNotice.completed !== true || (!targetAccepted && !state.completionNotice.retained_root_exists)))) {
            // The old directory it was about is gone or no longer offered.
            state.cleanupProblem = null;
            if (state.completionView) {
                state.completionView.card.hidden = true;
            }
            return;
        }
        if (isCompletionNoticeDismissed(state.completionNotice)) {
            if (state.completionView) {
                state.completionView.card.hidden = true;
            }
            return;
        }
        if (isCompletionNoticeDeferredForSession(state.completionNotice)) {
            if (state.completionView) {
                state.completionView.card.hidden = true;
            }
            return;
        }
        if (!state.completionNoticeStartupReleased) {
            if (state.completionView) {
                state.completionView.card.hidden = true;
            }
            return;
        }

        var view = buildCompletionNoticeCard();
        view.paths.hidden = !!copiesOnly;
        if (copiesOnly) {
            view.title.textContent = translate('storage.retainedHobbyTitle', '另存的作品副本');
            view.skipped.textContent = withRetainedHobbyPaths('', state.completionNotice);
            view.skipped.hidden = false;
            view.cleanupButton.hidden = true;
            view.card.hidden = false;
            keepDraggedCardInWindow(view.card);
            return;
        }
        view.title.textContent = targetAccepted
            ? translate('storage.acceptTargetCompleted', '已使用目标目录的现有数据')
            : translate('storage.completionTitle', '存储迁移已完成');
        view.retainedLabel.textContent = targetAccepted
            ? translate('storage.acceptTargetRetained', '暂存和备份目录')
            : translate('storage.retainedRoot', '旧数据目录');
        view.openRetainedButton.textContent = targetAccepted
            ? translate('storage.openRetainedTransaction', '打开暂存和备份目录')
            : translate('storage.openRetainedRoot', '打开旧数据目录');
        view.target.textContent = String(state.completionNotice.target_root || '').trim();
        view.retained.textContent = String(state.completionNotice.retained_root || '').trim();
        view.openTargetButton.hidden = !String(state.completionNotice.target_root || '').trim();
        view.openRetainedButton.hidden = !state.completionNotice.retained_root_exists
            || !String(state.completionNotice.retained_root || '').trim();
        view.cleanupButton.hidden = targetAccepted || !state.completionNotice.cleanup_available;
        var skippedText = [
            state.cleanupProblem ? buildCleanupIncompleteMessage(state.cleanupProblem) : '',
            withRetainedHobbyPaths(describeV1CatchUpSkipped(state.completionNotice), state.completionNotice)
        ].filter(Boolean).join('\n');
        view.skipped.textContent = skippedText;
        view.skipped.hidden = !skippedText;
        view.card.hidden = false;
        keepDraggedCardInWindow(view.card);
    }

    // Data an old (v1) migration left in the old directory that could not be
    // copied over later, because the current location had its own.
    function describeV1CatchUpSkipped(notice?: CompletionNotice | null) {
        var entries = Array.isArray(notice?.v1_catch_up_skipped)
            ? notice.v1_catch_up_skipped.map(function (entry) { return String(entry); }).filter(Boolean)
            : [];
        if (!entries.length) {
            return '';
        }
        return translate('storage.v1CatchUpSkipped', '旧数据目录里还有这些数据没有搬到当前路径（当前路径里已有同名数据，没有覆盖）。请确认后自行处理：')
            + ' ' + entries.join(', ');
    }

    function handleHomeTutorialStartupRelease(event: Event & { detail?: { released?: boolean } }) {
        var detail = event && event.detail;
        if (!detail || typeof detail.released !== 'boolean') {
            return;
        }

        // Storage initializes before the tutorial manager. Keep this gate closed by default,
        // then follow the manager's teardown-safe release signal instead of tutorial-completed.
        state.completionNoticeStartupReleased = detail.released === true;
        if (!state.completionNoticeStartupReleased) {
            if (state.completionView) {
                state.completionView.card.hidden = true;
            }
            return;
        }

        applyCompletionNotice(state.completionNotice);
    }

    async function checkReadyStateCompletionNotice() {
        var generation = state.completionPollGeneration;
        try {
            var statusPayload = await fetchStorageLocationStatus();
            if (generation !== state.completionPollGeneration) return false;
            if (statusPayload && statusPayload.ready === true) {
                var notice = statusPayload.completion_notice;
                var migration = statusPayload.migration || {};
                var copies = {
                    retained_hobby_paths: retainedHobbyPaths(migration),
                    unverified_hobby_paths: retainedHobbyPaths(migration, 'unverified_hobby_paths')
                };
                if (notice && migration.status === 'completed') {
                    notice = Object.assign({}, notice, copies);
                }
                // Returning to the source is not a completed migration. No cleanup action.
                if ((!migration.status || migration.status === 'failed')
                    && (copies.retained_hobby_paths.length || copies.unverified_hobby_paths.length)) {
                    applyCompletionNotice(Object.assign({ copiesOnly: true }, copies));
                    return true;
                }
                applyCompletionNotice(notice);
                return !!(
                    statusPayload.completion_notice
                    && statusPayload.completion_notice.completed === true
                    && (statusPayload.completion_notice.retained_root_exists || statusPayload.completion_notice.accepted_existing_target)
                );
            }
        } catch (error) {
            console.warn('[storage-location] completion notice check failed', error);
        }
        return false;
    }

    function clearCompletionNoticePolling() {
        // A status fetch may outlive its timer and finish during maintenance.
        state.completionPollGeneration += 1;
        if (state.completionPollTimer !== null) {
            window.clearTimeout(state.completionPollTimer);
            state.completionPollTimer = null;
        }
    }

    function scheduleCompletionNoticePolling() {
        clearCompletionNoticePolling();
        var generation = state.completionPollGeneration;
        var attempts = 0;

        async function tick() {
            if (generation !== state.completionPollGeneration) return;
            state.completionPollTimer = null;
            attempts += 1;
            var completed = await checkReadyStateCompletionNotice();
            if (generation !== state.completionPollGeneration || completed || attempts >= 10) return;
            state.completionPollTimer = window.setTimeout(tick, 500);
        }

        state.completionPollTimer = window.setTimeout(tick, 0);
    }

    async function cleanupRetainedSourceRoot() {
        if (!state.completionNotice || state.completionNotice.cleanup_available !== true) {
            return;
        }

        var retainedRoot = String(state.completionNotice.retained_root || '').trim();
        if (!retainedRoot) {
            return;
        }

        if (!window.confirm(translate('storage.cleanupRetainedRootConfirm', '这会删除当前保留的旧数据目录，且不会影响当前已经生效的新目录。要继续吗？'))) {
            return;
        }

        if (state.completionView) {
            state.completionView.cleanupButton.disabled = true;
        }

        try {
            var response = await fetch('/api/storage/location/retained-source/cleanup', {
                method: 'POST',
                headers: {
                    'Accept': 'application/json',
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({
                    retained_root: retainedRoot
                })
            });
            var payload: CleanupResult | null = null;
            try {
                payload = await response.json();
            } catch (_) {}
            if (payload && (payload.error_code === 'retained_source_cleanup_incomplete'
                || payload.error_code === 'retained_source_character_backup_pending')) {
                if (state.completionView) {
                    state.completionView.cleanupButton.disabled = false;
                }
                // The kept entries are listed in full, so this can be long. The card
                // covers the status toast; show it in the card, where it stays. Keep the
                // payload, not the text: a language switch builds the card again.
                state.cleanupProblem = payload;
                // Shown first: the refresh below has no timeout.
                applyCompletionNotice(state.completionNotice);
                await checkReadyStateCompletionNotice();
                if ((!state.completionView || state.completionView.card.hidden)
                    && typeof window.showStatusToast === 'function') {
                    window.showStatusToast(buildCleanupIncompleteMessage(payload), 8000);
                }
                return;
            }
            if (!response.ok || !payload || payload.ok !== true) {
                throw new Error(extractResponseError(payload, translate('storage.cleanupRetainedRootFailed', '清理旧数据目录失败，请稍后重试。')));
            }

            state.cleanupProblem = null;
            applyCompletionNotice({ completed: false });
            if (typeof window.showStatusToast === 'function') {
                window.showStatusToast(
                    payload.retained_root_kept === true
                        ? translate('storage.cleanupRetainedRootDoneKept', '旧数据目录里迁移过的数据已清理；目录里还有其他文件，已原样保留。')
                        : translate('storage.cleanupRetainedRootDone', '旧数据目录已清理，当前仅保留新的运行目录。'),
                    4000
                );
            }
        } catch (error) {
            if (state.completionView) {
                state.completionView.cleanupButton.disabled = false;
            }
            if (typeof window.showStatusToast === 'function') {
                window.showStatusToast(
                    String((problemMessage(error)) || error || translate('storage.cleanupRetainedRootFailed', '清理旧数据目录失败，请稍后重试。')),
                    5000
                );
            }
        }
    }

    // Part of the old directory is already gone; say so and name what was
    // kept instead of reporting a plain failure.
    function buildCleanupIncompleteMessage(payload: CleanupResult) {
        // Older servers may list character backups under the generic partial cleanup code.
        if (payload.error_code === 'retained_source_character_backup_pending'
            || (Array.isArray(payload.remaining_entries) && payload.remaining_entries.includes('.rollback_tmp'))) {
            return translateResponseErrorCode('retained_source_character_backup_pending', '');
        }
        var remainingEntries = Array.isArray(payload.remaining_entries)
            ? payload.remaining_entries.map(function (entry) { return String(entry); }).join(', ')
            : '';
        var parts: string[] = [];
        if (remainingEntries) {
            parts.push(extractResponseError(payload, '') + ' ' + remainingEntries);
        }
        if (payload && payload.retained_root_unlistable === true) {
            parts.push(translate('storage.retainedRootUnlistable', '旧数据目录的内容无法列出，里面可能还有清理到一半的条目，已暂停清理。请检查该目录的读取权限后再点一次「清理旧数据」。'));
        }
        return parts.length ? parts.join(' ') : extractResponseError(payload, '');
    }

    function extractResponseError(payload: StorageProblem | null, fallbackText: string) {
        if (payload && typeof payload === 'object') {
            var rawError = typeof payload.error === 'string' ? String(payload.error).trim() : '';
            var code = String(payload.error_code || payload.blocking_error_code || '').trim();
            var codedText = translateResponseErrorCode(code, '');
            if (codedText) {
                return codedText;
            }
            // 未在 translateResponseErrorCode 命中的 error_code 走通用兜底：
            // 本仓 i18n 设计哲学是「错误码翻译完整性在评审时强制，不做运行时
            // hit 兜底」，所以这里不要把后端 raw payload.error 透出给 UI——
            // 详情打到 console 给开发者，UI 走调用方传入的 fallbackText 概括语。
            if (rawError) {
                try {
                    console.warn(
                        '[storage-location] unhandled storage error_code, raw detail:',
                        code || '(none)',
                        rawError
                    );
                } catch (_) {}
            }
        }
        return fallbackText;
    }

    async function submitSelection(targetPath: string, selectionSource: string) {
        if (!state.bootstrap) return;

        var normalizedTargetPath = String(targetPath || '').trim();
        if (!normalizedTargetPath) {
            setSelectionStatusByKey('storage.selectPathRequired', '请先提供目标路径。', true);
            return;
        }

        setSubmitting(true);
        setSelectionStatus('', false);

        try {
            var response = await fetch('/api/storage/location/select', {
                method: 'POST',
                headers: {
                    'Accept': 'application/json',
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({
                    selected_root: normalizedTargetPath,
                    selection_source: selectionSource
                })
            });

            var payload: StorageStatus | null = null;
            try {
                payload = await response.json();
            } catch (_) {}

            if (!response.ok) {
                throw new Error(
                    extractResponseError(
                        payload,
                        translate('storage.selectionSubmitFailed', '提交存储位置选择失败，请稍后重试。')
                    )
                );
            }

            if (!payload || payload.ok !== true) {
                throw new Error(
                    translate('storage.selectionSubmitUnexpected', '存储位置选择接口返回了未识别的结果。')
                );
            }

            if (payload.result === 'continue_current_session') {
                resetPreviewState();
                hideOverlay();
                resolveStartupDecision({
                    canContinue: true,
                    reason: 'continue_current_session',
                });
                scheduleCompletionNoticePolling();
                return;
            }

            if (payload.result === 'restart_required') {
                showRestartRequired(
                    payload,
                    String(payload.selected_root || normalizedTargetPath),
                    selectionSource
                );
                return;
            }

            throw new Error(
                translate('storage.selectionSubmitUnexpected', '存储位置选择接口返回了未识别的结果。')
            );
        } catch (error) {
            console.warn('[storage-location] select failed', error);
            resetPreviewState();
            setSelectionStatus(
                String((problemMessage(error)) || error || translate('storage.selectionSubmitFailed', '提交存储位置选择失败，请稍后重试。')),
                true
            );
            setPhase('selection_required');
        } finally {
            setSubmitting(false);
        }
    }

    function waitForMaintenanceRetry(intervalMs: number): Promise<void> {
        return new Promise(function (resolve) {
            function retry() {
                if (state.retryMaintenanceRead !== retry) return;
                window.clearTimeout(timer);
                state.retryMaintenanceRead = null;
                resolve();
            }
            var timer = window.setTimeout(retry, Number.isFinite(intervalMs) && intervalMs > 0 ? intervalMs : 1200);
            state.retryMaintenanceRead = retry;
        });
    }

    async function startMaintenancePolling(): Promise<void> {
        if (state.maintenancePollPromise) {
            return state.maintenancePollPromise;
        }

        async function readUntilReady(): Promise<void> {
            var failureCount = 0;
            var readRetryMs: number | null = null;

            while (state.phase === 'maintenance' || (readRetryMs !== null && state.phase === 'error')) {
                if (readRetryMs !== null) {
                    await waitForMaintenanceRetry(readRetryMs);
                    if (state.maintenancePollPromise !== poll || state.phase !== 'error') return;
                }
                var pollIntervalMs = 0;
                try {
                    var statusPayload = await fetchStorageLocationStatus();
                    if (state.maintenancePollPromise !== poll) return;
                    failureCount = 0;
                    pollIntervalMs = Number(statusPayload.poll_interval_ms || 0);

                    // A repaired root or a safely stopped migration can require /select.
                    // Keep the barrier and poll ownership until we have the current paths.
                    var refreshSelection = (readRetryMs !== null || needsMigrationUpgrade(statusPayload))
                        && !statusPayload.error_code && shouldShowSelectionView(statusPayload);
                    if (refreshSelection) {
                        statusPayload = await fetchStorageLocationBootstrap();
                        if (state.maintenancePollPromise !== poll) return;
                        state.bootstrap = statusPayload;
                    }
                    if (showRootStateError(statusPayload)) {
                        if (statusPayload.error_code === 'storage_state_unreadable') {
                            readRetryMs = pollIntervalMs;
                            continue;
                        }
                        state.maintenancePollPromise = null;
                        return;
                    }
                    if (refreshSelection && !shouldShowMaintenanceView(statusPayload) && shouldShowSelectionView(statusPayload)) {
                        state.maintenancePollPromise = null;
                        showStorageSelection();
                        return;
                    }
                    if (readRetryMs !== null) {
                        readRetryMs = null;
                        setPhase('maintenance');
                    }
                    if (statusPayload.ready === true) {
                        setMaintenanceCopy(
                            translate('storage.maintenanceTitle', '正在优化存储布局...'),
                            translate('storage.maintenanceReconnectSubtitle', '检测到服务已经恢复，正在重新连接应用。'),
                            translate('storage.maintenanceReconnectStatus', '请保持当前页面打开，主页会自动恢复。')
                        );
                        applyMaintenanceProgress({
                            ready: true,
                            status: 'ready',
                            lifecycle_state: 'ready',
                            migration_stage: 'completed'
                        });
                        window.location.reload();
                        return;
                    }

                    setMaintenanceCopy(
                        translate('storage.maintenanceTitle', '正在优化存储布局...'),
                        translateMaintenanceSubtitle(statusPayload),
                        buildMaintenanceStatusText(statusPayload)
                    );
                    applyMaintenanceProgress(statusPayload);
                } catch (_) {
                    if (state.maintenancePollPromise !== poll) return;
                    // Only a fresh storage read may clear the error, even if the system reports ready.
                    if (readRetryMs !== null) continue;
                    try {
                        var fallbackStatusPayload = await fetchSystemStatus();
                        if (state.maintenancePollPromise !== poll) return;
                        failureCount = 0;
                        if (!shouldBlockMainUi(fallbackStatusPayload)) {
                            setMaintenanceCopy(
                                translate('storage.maintenanceTitle', '正在优化存储布局...'),
                                translate('storage.maintenanceReconnectSubtitle', '检测到服务已经恢复，正在重新连接应用。'),
                                translate('storage.maintenanceReconnectStatus', '请保持当前页面打开，主页会自动恢复。')
                            );
                            applyMaintenanceProgress({
                                ready: true,
                                status: 'ready',
                                lifecycle_state: 'ready',
                                migration_stage: 'completed'
                            });
                            window.location.reload();
                            return;
                        }

                        setMaintenanceCopy(
                            translate('storage.maintenanceTitle', '正在优化存储布局...'),
                            translate('storage.maintenanceWaitingSubtitle', '正在关闭，数据会在关闭后迁移并自动重启。'),
                            buildMaintenanceStatusText(fallbackStatusPayload)
                        );
                        applyMaintenanceProgress(fallbackStatusPayload);
                    } catch (error) {
                        if (state.maintenancePollPromise !== poll) return;
                        failureCount += 1;
                        setMaintenanceCopy(
                            translate('storage.maintenanceTitle', '正在优化存储布局...'),
                            translate('storage.maintenanceWaitingSubtitle', '正在关闭，数据会在关闭后迁移并自动重启。'),
                            failureCount <= 1
                                ? translate('storage.maintenanceClosingStatus', '正在关闭...')
                                : translate('storage.maintenanceOfflineStatus', '连接已暂时中断，正在等待服务恢复。请不要关闭当前页面。')
                        );
                        applyMaintenanceProgress({
                            status: 'maintenance',
                            lifecycle_state: 'maintenance',
                            restart_mode: state.pendingSelection && state.pendingSelection.preflight && state.pendingSelection.preflight.restart_mode
                        });
                    }
                }

                if (!(pollIntervalMs > 0)) {
                    pollIntervalMs = failureCount > 0 ? 1200 : 900;
                }
                await sleep(pollIntervalMs);
                if (state.maintenancePollPromise !== poll) return;
            }
        }

        // Retain this exact promise as the ownership token across every network wait.
        const poll = readUntilReady();
        state.maintenancePollPromise = poll;
        return state.maintenancePollPromise;
    }

    function enterMaintenanceMode(payload: StorageStatus) {
        setMaintenanceCopy(
            translate('storage.maintenanceTitle', '正在优化存储布局...'),
            translateMaintenanceSubtitle(payload),
            buildMaintenanceStatusText(payload)
        );
        applyMaintenanceProgress(payload || {});
        setPhase('maintenance');
        startMaintenancePolling();
    }

    function enterExternalMaintenanceMode(payload?: StorageStatus | null) {
        var normalizedPayload: StorageStatus = payload && typeof payload === 'object' ? payload : {};
        var migration = normalizedPayload.migration && typeof normalizedPayload.migration === 'object'
            ? normalizedPayload.migration
            : {};
        var targetRoot = String(
            normalizedPayload.target_root
            || normalizedPayload.selected_root
            || migration.target_root
            || ''
        ).trim();
        var noticeKey = [
            String(normalizedPayload.result || '').trim(),
            String(normalizedPayload.restart_mode || '').trim(),
            targetRoot
        ].join('|');
        if (noticeKey && noticeKey === state.externalMaintenanceNoticeKey && state.phase === 'maintenance') {
            return;
        }

        buildModalDom();
        clearCompletionNoticePolling();
        state.externalMaintenanceNoticeKey = noticeKey;
        if (state.retryMaintenanceRead) state.retryMaintenanceRead();
        state.maintenancePollPromise = null;
        state.pendingSelection.path = targetRoot;
        state.pendingSelection.source = String(normalizedPayload.selection_source || 'custom').trim();
        state.pendingSelection.preflight = extractPreflightDetails(normalizedPayload, targetRoot);
        enterMaintenanceMode(normalizedPayload);
    }

    function handleExternalStorageRestartMessage(message?: RestartMessage | null) {
        if (!message || typeof message !== 'object' || message.type !== STORAGE_RESTART_MESSAGE_TYPE) {
            return;
        }
        if (message.sender_id && message.sender_id === STORAGE_RESTART_PAGE_ID) {
            return;
        }
        enterExternalMaintenanceMode(message.payload || {});
    }

    function confirmExistingTargetContentForRestart(_preflight: Preflight) {
        return window.confirm(existingTargetConfirmationText());
    }

    async function requestRestart() {
        var selection = state.pendingSelection;
        var targetPath = selection.path;
        var source = selection.source;
        function isCurrent(preflight: Preflight) {
            return state.pendingSelection === selection && selection.preflight === preflight
                && selection.path === targetPath && selection.source === source;
        }
        if (!targetPath || !selection.preflight) {
            setSelectionStatusByKey('storage.selectPathRequired', '请先提供目标路径。', true);
            return;
        }

        setSubmitting(true);
        setSelectionStatus('', false);

        try {
            while (true) {
                var preflight = selection.preflight;
                var needsConfirmation = preflight.requires_existing_target_confirmation === true;
                if (needsConfirmation && !confirmExistingTargetContentForRestart(preflight)) return;
                if (!isCurrent(preflight)) return;

                var response = await fetch('/api/storage/location/restart', {
                    method: 'POST',
                    headers: {
                        'Accept': 'application/json',
                        'Content-Type': 'application/json'
                    },
                    body: JSON.stringify({
                        selected_root: targetPath,
                        selection_source: source || 'user_selected',
                        target_work_revision: preflight.target_work_revision || undefined,
                        confirm_existing_target_content: needsConfirmation
                    })
                });

                var payload: StorageStatus | null = null;
                try {
                    payload = await response.json();
                } catch (_) {}

                if (!response.ok) {
                    if (!isCurrent(preflight)) return;
                    if (payload && state.previewPanel) {
                        var updated = extractPreflightDetails(payload, targetPath);
                        if (pathEquals(updated.target_root, targetPath)) {
                            updateRestartPreviewPreflight(updated);
                            state.previewPanel.hidden = false;
                            if (payload.error_code === 'target_confirmation_required') {
                                // A changed preview needs its own answer. Never repeat an accepted request.
                                selection.preflight = updated;
                                if (!needsConfirmation && !updated.blocking_error_code
                                    && updated.requires_existing_target_confirmation) continue;
                            }
                        }
                    }
                    throw new Error(
                        extractResponseError(
                            payload,
                            translate('storage.restartRequestFailed', '准备重启与迁移失败，请稍后重试。')
                        )
                    );
                }

                if (!payload || payload.ok !== true || payload.result !== 'restart_initiated') {
                    throw new Error(
                        translate('storage.restartRequestUnexpected', '重启和迁移准备接口返回了未识别的结果。')
                    );
                }

                enterMaintenanceMode(payload);
                return;
            }
        } catch (error) {
            console.warn('[storage-location] restart failed', error);
            setSelectionStatus(
                String((problemMessage(error)) || error || translate('storage.restartRequestFailed', '准备重启与迁移失败，请稍后重试。')),
                true
            );
            setPhase('selection_required');
        } finally {
            setSubmitting(false);
        }
    }

    function showRootStateError(payload: StorageStatus) {
        var code = payload && payload.error_code;
        if (code !== 'storage_state_invalid' && code !== 'storage_state_unreadable') return false;
        // A failed state read cannot tell us which root to offer for recovery.
        showError(null, code);
        return true;
    }

    function showError(error: unknown, errorCode?: string) {
        if (!state.errorText) return;
        if (error) {
            // 运行时透传的错误（fetch / parse 失败等）。文案由调用方/异常自带，
            // 不打 i18n key，rebuild 切语言时按原文回填。
            state.errorTextI18nKey = '';
            state.errorTextI18nFallback = '';
            state.errorText.textContent = String(problemMessage(error) || error);
        } else {
            state.errorTextI18nKey = errorCode === 'storage_state_invalid'
                ? 'storage.storageStateInvalid'
                : 'storage.bootstrapError';
            state.errorTextI18nFallback = '无法读取存储位置初始化信息，请重试。';
            state.errorText.textContent = translate(state.errorTextI18nKey, state.errorTextI18nFallback);
        }
        setPhase('error');
    }

    function buildInfoPathRow(labelText: string, modifierClass: string) {
        var item = createElement('div', 'storage-location-path-item' + (modifierClass ? ' ' + modifierClass : ''));
        var label = createElement('div', 'storage-location-label', labelText);
        item.appendChild(label);
        var value = createElement('div', 'storage-location-path');
        item.appendChild(value);
        return { item, label, value };
    }

    function continueWithCurrentPath() {
        if (!state.bootstrap) return;
        submitSelection(state.bootstrap.current_root || '', 'current');
    }

    function continueWithRecommendedPath() {
        if (!state.bootstrap) return;
        var recommendedRoot = String(state.bootstrap.recommended_root || '').trim();
        if (!recommendedRoot) {
            updateSelectionSummary();
            return;
        }
        submitSelection(recommendedRoot, 'recommended');
    }

    function useOtherPath() {
        var selectionPath = String(
            state.customInput && state.customInput.value
            || state.otherSelection.path
            || ''
        ).trim();
        selectionPath = applyCustomStorageRootDisplay(selectionPath);
        updateOtherButtonState();
        submitSelection(selectionPath, 'custom');
    }

    function buildSelectionView() {
        var view = createElement('section', 'storage-location-view');
        var shell = createElement('div', 'storage-location-shell storage-location-shell--selection');

        var hero = createElement('div', 'storage-location-hero');
        hero.appendChild(buildTitleHeading(translate('storage.selectionTitle', '存储位置选择')).row);
        shell.appendChild(hero);

        var banner = createElement('div', 'storage-location-banner');
        banner.hidden = true;
        state.banner = banner;
        shell.appendChild(banner);

        var grid = createElement('div', 'storage-location-grid');

        var pathsPanel = createElement('section', 'storage-location-panel storage-location-selection-panel nk-card');
        var pathList = createElement('div', 'storage-location-path-list');

        var recommendedPath = buildInfoPathRow(
            translate('storage.recommendedPath', '推荐路径'),
            'storage-location-path-item--recommended'
        );
        state.recommendedPath = recommendedPath.value;
        pathList.appendChild(recommendedPath.item);
        var currentPath = buildInfoPathRow(
            translate('storage.currentPath', '当前路径'),
            'storage-location-path-item--inline'
        );
        state.currentPath = currentPath.value;
        pathList.appendChild(currentPath.item);

        var selectedPathItem = createElement('div', 'storage-location-path-item storage-location-path-item--selection-input');
        selectedPathItem.appendChild(createElement('div', 'storage-location-label', translate('storage.selectedPath', '选择路径')));
        var inputRow = createElement('div', 'storage-location-input-row');
        var customInput = createElement('input', 'storage-location-input');
        customInput.type = 'text';
        customInput.placeholder = translate('storage.customPathPlaceholder', '选择一个父目录，应用会使用其中的 N.E.K.O 子文件夹');
        customInput.addEventListener('focus', function () {
            state.otherSelection.key = 'custom';
        });
        customInput.addEventListener('input', function () {
            state.otherSelection.key = 'custom';
            state.otherSelection.path = String(customInput.value || '').trim();
            updateOtherButtonState();
        });
        state.customInput = customInput;
        inputRow.appendChild(customInput);

        var pickFolderButton = registerActionButton(
            createElement('button', 'storage-location-btn storage-location-btn--secondary storage-location-btn--compact nk-btn nk-btn--secondary nk-btn--sm', translate('storage.pickFolder', '选择文件夹'))
        );
        pickFolderButton.type = 'button';
        pickFolderButton.addEventListener('click', pickOtherDirectory);
        state.pickFolderButton = pickFolderButton;
        inputRow.appendChild(pickFolderButton);
        selectedPathItem.appendChild(inputRow);
        pathList.appendChild(selectedPathItem);
        pathsPanel.appendChild(pathList);
        grid.appendChild(pathsPanel);
        shell.appendChild(grid);

        var actions = createElement('div', 'storage-location-actions storage-location-selection-actions');

        var recommendedButton = registerActionButton(
            createElement('button', 'storage-location-btn storage-location-btn--primary nk-btn nk-btn--primary', translate('storage.useRecommended', '使用推荐路径'))
        );
        recommendedButton.type = 'button';
        recommendedButton.addEventListener('click', continueWithRecommendedPath);
        state.recommendedButton = recommendedButton;
        actions.appendChild(recommendedButton);

        var currentButton = registerActionButton(
            createElement('button', 'storage-location-btn storage-location-btn--secondary nk-btn nk-btn--secondary', translate('storage.useCurrent', '保持当前路径'))
        );
        currentButton.type = 'button';
        currentButton.addEventListener('click', continueWithCurrentPath);
        actions.appendChild(currentButton);

        var useOtherButton = registerActionButton(
            createElement('button', 'storage-location-btn storage-location-btn--secondary nk-btn nk-btn--secondary', translate('storage.previewOther', '提交该位置'))
        );
        useOtherButton.type = 'button';
        useOtherButton.addEventListener('click', useOtherPath);
        state.useOtherButton = useOtherButton;
        actions.appendChild(useOtherButton);

        shell.appendChild(actions);
        state.selectionActions = actions;

        var selectionStatus = createElement('p', 'storage-location-note');
        selectionStatus.hidden = true;
        state.selectionStatus = selectionStatus;
        shell.appendChild(selectionStatus);

        var previewPanel = createElement('section', 'storage-location-panel storage-location-preview-panel nk-card');
        previewPanel.hidden = true;
        state.previewPanel = previewPanel;
        var previewText = createElement('p', 'storage-location-note storage-location-preview-note');
        state.previewText = previewText;
        previewPanel.appendChild(previewText);

        var preflightList = createElement('div', 'storage-location-summary-list');

        var estimatedItem = createElement('div', 'storage-location-summary-item');
        estimatedItem.appendChild(createElement('div', 'storage-location-label', translate('storage.estimatedPayload', '预计迁移体量')));
        var previewEstimated = createElement('div', 'storage-location-summary-value');
        state.previewEstimated = previewEstimated;
        estimatedItem.appendChild(previewEstimated);
        preflightList.appendChild(estimatedItem);

        var freeSpaceItem = createElement('div', 'storage-location-summary-item');
        freeSpaceItem.appendChild(createElement('div', 'storage-location-label', translate('storage.targetFreeSpace', '目标卷剩余空间')));
        var previewFreeSpace = createElement('div', 'storage-location-summary-value');
        state.previewFreeSpace = previewFreeSpace;
        freeSpaceItem.appendChild(previewFreeSpace);
        preflightList.appendChild(freeSpaceItem);

        previewPanel.appendChild(preflightList);

        var previewBlocking = createElement('p', 'storage-location-note');
        previewBlocking.hidden = true;
        state.previewBlocking = previewBlocking;
        previewPanel.appendChild(previewBlocking);

        var previewActions = createElement('div', 'storage-location-restart-actions');
        var backButton = registerActionButton(
            createElement('button', 'storage-location-btn storage-location-btn--secondary nk-btn nk-btn--secondary', translate('common.back', '返回重新选择'))
        );
        backButton.type = 'button';
        backButton.addEventListener('click', backToSelection);
        previewActions.appendChild(backButton);

        var confirmRestartButton = registerActionButton(
            createElement('button', 'storage-location-btn storage-location-btn--primary nk-btn nk-btn--primary', translate('storage.confirmRestart', '确认并重启'))
        );
        confirmRestartButton.type = 'button';
        confirmRestartButton.addEventListener('click', requestRestart);
        state.previewConfirmButton = confirmRestartButton;
        previewActions.appendChild(confirmRestartButton);
        previewPanel.appendChild(previewActions);
        state.previewActions = previewActions;
        shell.appendChild(previewPanel);

        view.appendChild(shell);
        state.selectionView = view;
        return view;
    }

    function buildSelectionIntroView() {
        var view = createElement('section', 'storage-location-view');
        view.hidden = true;

        var shell = createElement('div', 'storage-location-shell storage-location-shell--intro');
        var card = createElement('section', 'storage-location-intro-card nk-glass--sky');
        var artwork = createElement('div', 'storage-location-intro-art');
        var image = document.createElement('img');
        image.className = 'storage-location-intro-image';
        image.src = '/static/icons/small_easter_egg.png';
        image.alt = translate('storage.selectionIntroImageAlt', 'N.E.K.O 存储位置迁移插图');
        image.loading = 'eager';
        artwork.appendChild(image);
        card.appendChild(artwork);

        var content = createElement('div', 'storage-location-intro-content');
        var introText = createElement(
            'p',
            'storage-location-intro-text nk-voice',
            translate(
                'storage.selectionIntroBody',
                '喵呜～人类注意啦！为了让你的角色、记忆和设定更安全，我们把数据搬到更稳的专属小窝啦！再也不怕目录乱跑、权限捣乱弄丢数据咯～你可以继续用原来的窝，也可以给她们选个新的小窝哦！'
            )
        );
        content.appendChild(introText);

        var actions = createElement('div', 'storage-location-actions storage-location-intro-actions');
        var useDedicatedButton = registerActionButton(
            createElement('button', 'storage-location-btn storage-location-btn--primary storage-location-intro-button storage-location-intro-button--primary nk-btn nk-btn--primary', translate('storage.selectionIntroPickNew', '推荐存储位置'))
        );
        useDedicatedButton.type = 'button';
        useDedicatedButton.addEventListener('click', continueWithCurrentPath);
        actions.appendChild(useDedicatedButton);

        var chooseOtherButton = registerActionButton(
            createElement('button', 'storage-location-btn storage-location-btn--secondary storage-location-intro-button storage-location-intro-button--secondary nk-btn nk-btn--secondary', translate('storage.selectionIntroUseCurrent', '其他位置'))
        );
        chooseOtherButton.type = 'button';
        chooseOtherButton.addEventListener('click', continueFromSelectionIntro);
        actions.appendChild(chooseOtherButton);
        content.appendChild(actions);

        card.appendChild(content);
        shell.appendChild(card);

        view.appendChild(shell);
        state.selectionIntroView = view;
        return view;
    }

    function buildLoadingView() {
        var view = createElement('section', 'storage-location-view');
        view.hidden = true;

        var shell = createElement('div', 'storage-location-shell');
        var hero = createElement('div', 'storage-location-hero');
        var loadingHeading = buildTitleHeading(translate('storage.loadingTitle', '正在确认存储布局状态'));
        var loadingTitle = loadingHeading.heading;
        var loadingSubtitle = createElement('p', 'storage-location-subtitle', translate('storage.loadingSubtitle', '主业务界面会在存储状态确认完成后再继续加载。'));
        state.loadingTitle = loadingTitle;
        state.loadingSubtitle = loadingSubtitle;
        hero.appendChild(loadingHeading.row);
        hero.appendChild(loadingSubtitle);
        shell.appendChild(hero);
        shell.appendChild(createElement('div', 'storage-location-loader'));
        view.appendChild(shell);

        state.loadingView = view;
        return view;
    }

    function buildMaintenanceView() {
        var view = createElement('section', 'storage-location-view');
        view.hidden = true;

        var shell = createElement('div', 'storage-location-shell');
        var hero = createElement('div', 'storage-location-hero');
        var maintenanceHeading = buildTitleHeading(translate('storage.maintenanceTitle', '正在优化存储布局...'));
        var maintenanceTitle = maintenanceHeading.heading;
        var maintenanceSubtitle = createElement('p', 'storage-location-subtitle', translate('storage.maintenanceWaitingSubtitle', '正在关闭，数据会在关闭后迁移并自动重启。'));
        var maintenanceProgress = createElement('section', 'storage-location-progress nk-card');
        var progressMeta = createElement('div', 'storage-location-progress-meta');
        var progressLabel = createElement('div', 'storage-location-progress-label', translate('storage.progressWaitingShutdown', '正在关闭'));
        var progressValue = createElement('div', 'storage-location-progress-value', '14%');
        var progressTrack = createElement('div', 'storage-location-progress-track');
        progressTrack.setAttribute('role', 'progressbar');
        progressTrack.setAttribute('aria-valuemin', '0');
        progressTrack.setAttribute('aria-valuemax', '100');
        progressTrack.setAttribute('aria-valuenow', '14');
        progressTrack.setAttribute('aria-valuetext', translate('storage.progressWaitingShutdown', '正在关闭'));
        var progressFill = createElement('div', 'storage-location-progress-fill');
        progressTrack.appendChild(progressFill);
        progressMeta.appendChild(progressLabel);
        progressMeta.appendChild(progressValue);
        maintenanceProgress.appendChild(progressMeta);
        maintenanceProgress.appendChild(progressTrack);

        var progressSteps = createElement('div', 'storage-location-progress-steps');
        var maintenanceStepItems: HTMLElement[] = [];
        [
            translate('storage.progressStepShutdown', '正在关闭'),
            translate('storage.progressStepTransfer', '处理存储目录'),
            translate('storage.progressStepCommit', '校验并生效'),
            translate('storage.progressStepRecover', '恢复服务')
        ].forEach(function (text, index) {
            var step = createElement('div', 'storage-location-progress-step', text);
            if (index === 0) {
                step.classList.add('is-active');
            }
            progressSteps.appendChild(step);
            maintenanceStepItems.push(step);
        });
        maintenanceProgress.appendChild(progressSteps);

        state.maintenanceTitle = maintenanceTitle;
        state.maintenanceSubtitle = maintenanceSubtitle;
        state.maintenanceProgressBar = progressTrack;
        state.maintenanceProgressFill = progressFill;
        state.maintenanceProgressLabel = progressLabel;
        state.maintenanceProgressValue = progressValue;
        state.maintenanceProgressSteps = maintenanceStepItems;

        hero.appendChild(maintenanceHeading.row);
        hero.appendChild(maintenanceSubtitle);
        shell.appendChild(hero);
        shell.appendChild(maintenanceProgress);

        var acceptTargetButton = createElement('button', 'storage-location-btn storage-location-btn--secondary nk-btn nk-btn--secondary',
            translate('storage.acceptTargetAction', '使用目标现有数据'));
        acceptTargetButton.type = 'button';
        acceptTargetButton.hidden = true;
        acceptTargetButton.addEventListener('click', acceptPausedMigrationTarget);
        var acceptTargetMessage = createElement('p', 'storage-location-note');
        acceptTargetMessage.setAttribute('role', 'status');
        acceptTargetMessage.hidden = true;
        shell.appendChild(acceptTargetButton);
        shell.appendChild(acceptTargetMessage);
        state.maintenanceAcceptTargetButton = acceptTargetButton;
        state.maintenanceAcceptTargetMessage = acceptTargetMessage;
        view.appendChild(shell);

        state.maintenanceView = view;
        return view;
    }

    function buildErrorView() {
        var view = createElement('section', 'storage-location-view');
        view.hidden = true;

        var shell = createElement('div', 'storage-location-shell');
        var hero = createElement('div', 'storage-location-hero');
        hero.appendChild(buildTitleHeading(translate('storage.errorTitle', '暂时无法读取存储位置引导信息')).row);
        var errorText = createElement('p', 'storage-location-error-text');
        state.errorText = errorText;
        hero.appendChild(errorText);
        shell.appendChild(hero);

        var actions = createElement('div', 'storage-location-error-actions');
        var retryButton = createElement('button', 'storage-location-btn storage-location-btn--primary nk-btn nk-btn--primary', translate('common.retry', '重试'));
        retryButton.type = 'button';
        retryButton.addEventListener('click', function () {
            if (state.maintenancePollPromise) {
                if (state.retryMaintenanceRead) state.retryMaintenanceRead();
                return;
            }
            beginSentinelFlow();
        });
        actions.appendChild(retryButton);
        shell.appendChild(actions);
        view.appendChild(shell);

        state.errorView = view;
        return view;
    }

    function buildModalDom() {
        if (state.overlay) return;

        var overlay = createElement('div', 'storage-location-overlay');
        overlay.id = 'storage-location-overlay';
        overlay.hidden = true;

        var modal = createElement('div', 'storage-location-modal nk nk-glass--ice nk-shell-enter nk-surface-enter');
        modal.setAttribute('role', 'dialog');
        modal.setAttribute('aria-modal', 'true');
        modal.setAttribute('aria-label', translate('storage.dialogLabel', '存储位置选择'));

        modal.appendChild(buildStorageLocationCloseButton());
        modal.appendChild(buildLoadingView());
        modal.appendChild(buildMaintenanceView());
        modal.appendChild(buildSelectionIntroView());
        modal.appendChild(buildSelectionView());
        modal.appendChild(buildErrorView());

        overlay.appendChild(modal);
        document.body.appendChild(overlay);
        state.overlay = overlay;
    }

    // 当 i18next 加载完成或用户切换语言时，模态框里通过 translate(key, fallback)
    // 取到的静态文本不会自动刷新（DOM 在更早就已经构建出来）。这里把模态框
    // 拆掉重建，并把不依赖 DOM 的关键状态恢复回去，保证语言切换可见。
    function clearModalDom() {
        if (!state.overlay) return;
        if (state.overlay.parentNode) {
            state.overlay.parentNode.removeChild(state.overlay);
        }
        state.overlay = null;
        state.loadingView = null;
        state.maintenanceView = null;
        state.selectionIntroView = null;
        state.selectionView = null;
        state.errorView = null;
        state.banner = null;
        state.recommendedPath = null;
        state.currentPath = null;
        state.recommendedButton = null;
        state.customInput = null;
        state.pickFolderButton = null;
        state.useOtherButton = null;
        state.selectionActions = null;
        state.previewPanel = null;
        state.previewText = null;
        state.previewEstimated = null;
        state.previewFreeSpace = null;
        state.previewBlocking = null;
        state.previewConfirmButton = null;
        state.previewActions = null;
        state.selectionStatus = null;
        state.errorText = null;
        state.loadingTitle = null;
        state.loadingSubtitle = null;
        state.maintenanceTitle = null;
        state.maintenanceSubtitle = null;
        state.maintenanceProgressBar = null;
        state.maintenanceProgressFill = null;
        state.maintenanceProgressLabel = null;
        state.maintenanceProgressValue = null;
        state.maintenanceProgressSteps = [];
        state.maintenanceAcceptTargetButton = null;
        state.maintenanceAcceptTargetMessage = null;
        state.actionButtons = [];

        if (state.completionView && state.completionView.card.parentNode) {
            state.completionView.card.parentNode.removeChild(state.completionView.card);
        }
        state.completionView = null;
    }

    function rebuildModalForLocale() {
        if (!state.overlay) return;

        var snapshot = {
            phase: state.phase,
            submitting: state.submitting,
            previewPanelHidden: state.previewPanel ? state.previewPanel.hidden : true,
            customInputValue: state.customInput ? state.customInput.value : '',
            errorText: state.errorText ? state.errorText.textContent : '',
            errorTextI18nKey: state.errorTextI18nKey,
            errorTextI18nFallback: state.errorTextI18nFallback,
            selectionStatusText: state.selectionStatus ? state.selectionStatus.textContent : '',
            selectionStatusIsError: state.selectionStatus
                ? state.selectionStatus.classList.contains('storage-location-note--error')
                : false,
            selectionStatusI18nKey: state.selectionStatusI18nKey,
            selectionStatusI18nFallback: state.selectionStatusI18nFallback,
            // 处于 maintenance 阶段时，下一次轮询可能要 ~900ms-1200ms 才到，
            // 直接抓 DOM 文案先把视觉占住，避免重建瞬间退回构建期默认值。
            maintenanceTitleText: state.maintenanceTitle ? state.maintenanceTitle.textContent : '',
            maintenanceSubtitleText: state.maintenanceSubtitle ? state.maintenanceSubtitle.textContent : '',
            lastMaintenanceProgressPayload: state.lastMaintenanceProgressPayload,
            pendingSelection: {
                path: state.pendingSelection.path,
                source: state.pendingSelection.source,
                preflight: state.pendingSelection.preflight
                    ? Object.assign({}, state.pendingSelection.preflight)
                    : null,
            },
            otherSelection: {
                key: state.otherSelection.key,
                path: state.otherSelection.path,
            },
            completionNotice: state.completionNotice,
            completionCardVisible: !!(state.completionView && !state.completionView.card.hidden),
        };

        clearModalDom();
        buildModalDom();
        state.pendingSelection = snapshot.pendingSelection;
        state.otherSelection = snapshot.otherSelection;

        if (state.customInput) {
            state.customInput.value = snapshot.customInputValue;
        }

        if (state.bootstrap) {
            updateSelectionSummary();
        }

        if (snapshot.pendingSelection.preflight && state.bootstrap && state.previewPanel) {
            // 用 populate-only 版本，避免它内部 setPhase 再被下面 setPhase(snapshot.phase) 盖掉。
            populateRestartPreview(
                snapshot.pendingSelection.preflight,
                snapshot.pendingSelection.path,
                snapshot.pendingSelection.source
            );
        }

        if (state.errorText) {
            // 优先按 i18n key 重新翻译，避免快照里塞回旧 locale 的字面文案；
            // 没有 key 的情况（运行时错误透传等）保留快照原文。
            if (snapshot.errorTextI18nKey) {
                state.errorTextI18nKey = snapshot.errorTextI18nKey;
                state.errorTextI18nFallback = snapshot.errorTextI18nFallback;
                state.errorText.textContent = translate(
                    snapshot.errorTextI18nKey,
                    snapshot.errorTextI18nFallback
                );
            } else if (snapshot.errorText) {
                state.errorTextI18nKey = '';
                state.errorTextI18nFallback = '';
                state.errorText.textContent = snapshot.errorText;
            }
        }

        if (snapshot.selectionStatusI18nKey) {
            setSelectionStatusByKey(
                snapshot.selectionStatusI18nKey,
                snapshot.selectionStatusI18nFallback,
                snapshot.selectionStatusIsError
            );
        } else if (snapshot.selectionStatusText) {
            setSelectionStatus(snapshot.selectionStatusText, snapshot.selectionStatusIsError);
        }

        if (snapshot.phase === 'maintenance') {
            // 先用快照的旧文案立刻填充（避免重建瞬间显示构建期默认值），下一次
            // 轮询会用新 locale 覆盖这层临时文案。再立刻按缓存 payload 重渲一遍
            // 进度条——这一步本身就走 translate()，所以进度条文案立刻就是新 locale 的了。
            setMaintenanceCopy(
                snapshot.maintenanceTitleText,
                snapshot.maintenanceSubtitleText,
                ''
            );
            if (snapshot.lastMaintenanceProgressPayload) {
                applyMaintenanceProgress(snapshot.lastMaintenanceProgressPayload);
            }
        }

        setPhase(snapshot.phase);
        setSubmitting(snapshot.submitting);

        if (snapshot.completionCardVisible && snapshot.completionNotice) {
            applyCompletionNotice(snapshot.completionNotice);
        }
    }

    function handleLocaleChange() {
        // 重建可能涉及修改大量 DOM；只有当模态框已经挂载时才需要刷新。
        if (!state.overlay) return;
        try {
            rebuildModalForLocale();
        } catch (error) {
            console.warn('[storage-location] locale rebuild failed', error);
        }
    }

    var localeListenerAttached = false;
    function attachLocaleListener() {
        if (localeListenerAttached) return;
        localeListenerAttached = true;
        window.addEventListener('localechange', handleLocaleChange);
    }

    async function fetchBootstrap(flowStartTime: number) {
        // 延迟显示 loading overlay，避免从状态确认到 bootstrap 请求整体很快完成时闪屏
        var elapsedTime = Date.now() - flowStartTime;
        var remainingDelay = Math.max(0, 150 - elapsedTime);
        var showTimer = setTimeout(function () {
            setPhase('loading');
            setLoadingCopy(
                translate('storage.loadingTitle', '正在确认存储布局状态'),
                translate('storage.loadingFetchBootstrapSubtitle', '正在准备存储位置选择页面。')
            );
        }, remainingDelay);
        try {
            state.bootstrap = await fetchStorageLocationBootstrap();
            clearTimeout(showTimer);
            if (showRootStateError(state.bootstrap)) return;
            if (shouldShowMaintenanceView(state.bootstrap)) {
                enterMaintenanceMode(state.bootstrap);
                return;
            }
            if (shouldShowSelectionView(state.bootstrap)) {
                showStorageSelection();
                return;
            }

            hideOverlay();
            resolveStartupDecision({
                canContinue: true,
                reason: 'status_ready',
            });
            scheduleCompletionNoticePolling();
        } catch (error) {
            clearTimeout(showTimer);
            console.warn('[storage-location] bootstrap failed', error);
            showError(error);
        }
    }

    async function beginSentinelFlow() {
        buildModalDom();
        attachLocaleListener();
        // 延迟显示 loading overlay，避免 waitForSystemStatus 很快完成时闪屏
        var flowStartTime = Date.now();
        var showTimer = setTimeout(function () {
            setPhase('loading');
            setLoadingCopy(
                translate('storage.loadingTitle', '正在确认存储布局状态'),
                translate('storage.loadingWaitSubtitle', '主业务界面会在存储状态确认完成后再继续加载。')
            );
        }, 150);

        try {
            var statusPayload = await waitForSystemStatus();
            clearTimeout(showTimer);
            if (!shouldBlockMainUi(statusPayload)) {
                hideOverlay();
                resolveStartupDecision({
                    canContinue: true,
                    reason: 'status_ready',
                });
                scheduleCompletionNoticePolling();
                return;
            }

            await fetchBootstrap(flowStartTime);
        } catch (error) {
            clearTimeout(showTimer);
            console.warn('[storage-location] sentinel init failed', error);
            showError(error);
        }
    }

    async function init() {
        if (state.initPromise) return state.initPromise;
        state.initialized = true;
        state.initPromise = state.startupDecision.promise;
        beginSentinelFlow();
        return state.initPromise;
    }

    function scheduleEarlyInit() {
        function start() {
            init();
        }

        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', start, { once: true });
            return;
        }

        window.setTimeout(start, 0);
    }

    window.appStorageLocation = {
        formatError: extractResponseError,
        buildCleanupIncompleteMessage: buildCleanupIncompleteMessage,
        describeV1CatchUpSkipped: describeV1CatchUpSkipped,
        buildCompletionNoticeDismissKey: buildCompletionNoticeDismissKey,
        buildMaintenanceProgressModel: buildMaintenanceProgressModel,
        init: init,
        waitUntilMainUiAllowed: function () {
            return init();
        },
        refreshCompletionNotice: function () {
            return checkReadyStateCompletionNotice();
        },
        enterExternalMaintenanceMode: enterExternalMaintenanceMode,
        STORAGE_RESTART_MESSAGE_TYPE: STORAGE_RESTART_MESSAGE_TYPE,
        STORAGE_RESTART_CHANNEL: STORAGE_RESTART_CHANNEL,
    };

    window.addEventListener('message', function (event) {
        if (event.origin !== window.location.origin) return;
        handleExternalStorageRestartMessage(event.data);
    });
    window.addEventListener(HOME_TUTORIAL_STARTUP_RELEASE_EVENT, handleHomeTutorialStartupRelease);

    try {
        if (typeof BroadcastChannel !== 'undefined') {
            var storageRestartChannel = new BroadcastChannel(STORAGE_RESTART_CHANNEL);
            storageRestartChannel.onmessage = function (event) {
                handleExternalStorageRestartMessage(event.data);
            };
        }
    } catch (error) {
        console.warn('[storage-location] restart channel setup failed', error);
    }

    if (autoStart) {
        window.waitForStorageLocationStartupBarrier = function waitForStorageLocationStartupBarrier() {
            return init();
        };
        window.__nekoStorageLocationStartupBarrier = init();
        scheduleEarlyInit();
    }
}
