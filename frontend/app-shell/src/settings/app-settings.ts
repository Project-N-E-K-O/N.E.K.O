import type {
    ConversationSettings,
    DeferredSnapshot,
    KeyWrites,
    ParsedMeta,
    ReplayGroup,
    Revisions,
    SaveOptions,
    ServerSnapshot,
    SettingDecision,
    SettingsApi,
    SettingsBus,
    SettingsEvent,
    SettingsResponse,
    SettingsRuntimeHost,
    SettingsStore,
    SharedWriteMeta,
    Snapshot,
    StoreChange,
    SubtitleChange,
    SubtitlePatch,
    SubtitleSyncOptions,
    SyncEnvelope,
    SyncOptions,
    WriteToken,
} from './conversation-settings-contracts';

// registerSettingsDomain ensures appState, appConst and appUtils are loaded.
// Keep this view of the host local to this module.
declare const window: SettingsRuntimeHost;

/**
 * app-settings.ts — 设置保存/加载模块
 * 负责 saveSettings / loadSettings、地区检测、设置迁移
 * 依赖: app-state.js (window.appState, window.appConst, window.appUtils)
 */
export function init(): void {
    'use strict';

    const S = window.appState;
    const C = window.appConst;
    const U = window.appUtils;

    // ======================== 内部辅助 ========================

    // 变更驱动防抖落盘状态（已彻底移除周期 setInterval 盲推）
    const SAVE_DEBOUNCE_MS = 250;
    const _SYNC_RETRY_DELAYS_MS = [4000, 12000, 30000];
    let _debouncedSaveTimerId: ReturnType<typeof setTimeout> | null = null;
    let _debouncedSaveOptions: SaveOptions | null = null;
    let _syncRetryTimerId: ReturnType<typeof setTimeout> | null = null;
    let _syncRetryAttempt = 0;
    let _queuedSyncCount = 0;
    let _hasFailedServerSync = false;
    let _hasTutorialDeferredSync = false;

    // Browser timers are numeric. In a Node host a pending retry must not keep the process alive.
    function _unrefTimer(timer: number | { unref?(): void }) {
        if (timer && typeof timer !== 'number' && typeof timer.unref === 'function') timer.unref();
    }

    function _settingsStore() {
        return (window.NekoSettingsStore && typeof window.NekoSettingsStore === 'object')
            ? window.NekoSettingsStore
            : null;
    }

    function _syncStoreHydrated(flag: boolean) {
        const store = _settingsStore();
        if (store && typeof store.markHydrated === 'function') {
            store.markHydrated(flag === true);
        }
    }

    function _syncStoreExplicitDirty(key: string) {
        const store = _settingsStore();
        if (store && typeof store.markExplicitDirty === 'function') {
            store.markExplicitDirty(key);
        }
    }
    // Field-level user authority (Codex P2): _dirtySettingsKeys records which
    // conversation-settings keys the user explicitly changed since boot.
    // _pendingSettingsKeys is narrower: it contains only changes not yet
    // acknowledged by a successful POST. A delayed boot GET preserves pending
    // keys unconditionally and preserves acknowledged dirty keys only when the
    // returned revision does not supersede the POST that acknowledged them.
    const _dirtySettingsKeys = new Set<string>();
    const _pendingSettingsKeys = new Set<string>();
    const _forcedDirtySettingsKeys = new Set<string>();
    const _subtitleBusRolledBaselineKeys = new Map<string, unknown>();
    let _crossWindowMutationVersion = 0;
    const _crossWindowKeyMutationVersions: Revisions = Object.create(null);
    let _settingsBaseline: Snapshot | null = null;
    // Cross-window write metadata (Codex P2): saveSettings() writes EVERY
    // conversation key into the shared localStorage snapshot, so a receiving
    // window cannot tell a real independentAsrEnabled toggle from the
    // incidental copy that rides along with an unrelated preference save.
    // Inferring intent from a value difference alone let an UNHYDRATED
    // window's unrelated save (carrying a pre-merge boot default) look like an
    // explicit ASR flip to a window that had already merged the server value:
    // the receiver adopted the stale value, marked the key user-dirty and
    // stamped the wrong route on the next handshake. Every write now carries
    // the keys the writing user EXPLICITLY changed plus a monotonic write id,
    // and the listener grants ASR authority only on that evidence.
    const _SHARED_WRITE_META_KEY = '_sharedWriteMeta';
    const _ASR_WRITE_ID_MAX_FUTURE_SKEW_MS = 365 * 24 * 60 * 60 * 1000;
    let _lastSharedWriteId = 0;
    let _lastAppliedSharedWriteId = 0;
    // Latest explicit non-ASR write token this window has incorporated per
    // shared key. A server-merge snapshot gets a fresh envelope writeId, but
    // that does not prove its field values observed every earlier user edit.
    // Carrying these per-key source tokens lets receivers compare the data's
    // actual provenance instead of mistaking the envelope timestamp for it.
    const _knownSharedKeyWrites: KeyWrites = Object.create(null);
    // Server revision floors are deliberately separate from per-key browser
    // write provenance. A GET/merge can prove that a server revision won, but
    // its freshly minted localStorage envelope did not produce that field and
    // must not become the field's source token.
    const _knownServerKeyRevisions: Revisions = Object.create(null);
    // Window-unique second sort key for concurrent shared-settings writes. Per
    // document load; stability across reloads is not needed because every
    // comparison reads the id off the write itself, and sessionStorage would be
    // WORSE -- the browser copies it into a duplicated tab, destroying the
    // uniqueness this depends on.
    const _SHARED_WRITER_ID = (Date.now().toString(36) + Math.random().toString(36).slice(2, 10));
    // (writeId, writerId, value) of the newest EXPLICIT independentAsrEnabled
    // write this window knows about, INCLUDING ITS OWN. _lastAppliedSharedWriteId
    // records only writes RECEIVED here, so it cannot order this window's own
    // pending toggle against a concurrent one from another window: without this,
    // two windows holding divergent values that both write before observing each
    // other each adopt the other and stay swapped forever. That needs no
    // millisecond tie at all -- a strictly older foreign write still wins.
    let _lastAsrDecision: SettingDecision | null = null;
    let _asrDecisionWriteIdFloor = 0;
    function _isInteger(value: unknown): value is number {
        return Number.isInteger(value);
    }
    function _isValidAsrWriteId(value: unknown, serverAuthoritative?: boolean): value is number {
        if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0
            || value > Number.MAX_SAFE_INTEGER - 1) return false;
        // The server is the clock authority for persisted decision tuples.
        // Rechecking its accepted ceiling against this browser's Date.now()
        // makes a lagging browser reject a valid winner. Keep the clock-relative
        // bound only for untrusted localStorage/write metadata.
        if (serverAuthoritative === true) return true;
        const maxAccepted = Math.min(
            Number.MAX_SAFE_INTEGER - 1,
            Date.now() + _ASR_WRITE_ID_MAX_FUTURE_SKEW_MS
        );
        return value <= maxAccepted;
    }
    function _noteSettingDecision(
        current: SettingDecision | null,
        writeId: number,
        writerId: string,
        value: boolean | undefined,
        isFreshChoice?: boolean
    ) {
        // A write that merely re-asserts the value already decided is not a new
        // choice: _dirtySettingsKeys is monotone, so every later save from a
        // window that once toggled declares the key explicit, and treating those
        // as fresh intent would shield this window from a genuinely newer toggle.
        if (
            current
            && current.value === value
            && isFreshChoice !== true
        ) return current;
        if (current
            && !(writeId > current.writeId
                || (writeId === current.writeId && writerId > current.writerId))) {
            return current;
        }
        return { writeId: writeId, writerId: writerId || '', value: value };
    }
    let _lastOptimizationDecision: SettingDecision | null = null;
    // Durable write-ahead bit for the optimization handshake. A localStorage
    // decision can outlive the page that issued its POST; keep it authoritative
    // across reloads until the exact decision is acknowledged by the server.
    let _optimizationDecisionPendingSync = false;
    function _noteAsrDecision(
        writeId: number,
        writerId: string,
        value: boolean | undefined,
        isFreshChoice?: boolean
    ) {
        const nextDecision = _noteSettingDecision(
            _lastAsrDecision,
            writeId,
            writerId,
            value,
            isFreshChoice
        );
        _lastAsrDecision = nextDecision;
        if (nextDecision) {
            _asrDecisionWriteIdFloor = Math.max(
                _asrDecisionWriteIdFloor,
                nextDecision.writeId
            );
        }
    }
    function _noteOptimizationDecision(
        writeId: number,
        writerId: string,
        value: boolean | undefined,
        isFreshChoice?: boolean
    ) {
        _lastOptimizationDecision = _noteSettingDecision(
            _lastOptimizationDecision,
            writeId,
            writerId,
            value,
            isFreshChoice
        );
    }
    function _settingWriteOutranksLocalChoice(
        meta: ParsedMeta,
        settingKey: string,
        decisionKey: 'asrDecision' | 'optimizationDecision',
        localDecision: SettingDecision | null
    ) {
        if (!localDecision) return true;
        // Order on the DECISION that produced this value, not on the id of the
        // write that happens to carry it. _dirtySettingsKeys is monotone and
        // every save copies shared settings, so once a window has toggled once,
        // each later unrelated save re-declares the dirty key with a fresh id.
        const decision = meta[decisionKey]
            || (meta.changedKeys.indexOf(settingKey) !== -1 ? meta : null);
        // No tuple AND not declared explicit: an incidental copy of whatever
        // this writer happened to hold. It must never outrank an explicit local
        // choice. Previous-build snapshots that DO declare the key keep today's
        // writeId ordering through the fallback above.
        if (!decision) return false;
        if (decision.writeId > localDecision.writeId) return true;
        if (decision.writeId < localDecision.writeId) return false;
        // Equal ids are unordered in time; break on the window-unique key so
        // both windows pick the SAME winner. An absent writerId (previous
        // build) reads as '' and loses, keeping this window's own choice.
        return (decision.writerId || '') > localDecision.writerId;
    }
    function _asrWriteOutranksLocalChoice(meta: ParsedMeta) {
        return _settingWriteOutranksLocalChoice(
            meta,
            'independentAsrEnabled',
            'asrDecision',
            _lastAsrDecision
        );
    }
    function _optimizationWriteOutranksLocalChoice(meta: ParsedMeta) {
        return _settingWriteOutranksLocalChoice(
            meta,
            'voiceInputResourceOptimizationEnabled',
            'optimizationDecision',
            _lastOptimizationDecision
        );
    }
    function _normalizeServerAsrDecision(value: unknown, serverAuthoritative?: boolean): SettingDecision | null {
        if (!value || typeof value !== 'object') return null;
        if (!('writeId' in value) || !_isValidAsrWriteId(value.writeId, serverAuthoritative)) return null;
        if (!('writerId' in value) || typeof value.writerId !== 'string'
            || !/^[\x20-\x7E]{1,128}$/.test(value.writerId)) return null;
        if (!('value' in value) || typeof value.value !== 'boolean') return null;
        return {
            writeId: value.writeId,
            writerId: value.writerId,
            value: value.value
        };
    }
    function _asrDecisionOutranks(candidate: SettingDecision | null, current: SettingDecision | null) {
        if (!candidate) return false;
        if (!current) return true;
        if (candidate.writeId > current.writeId) return true;
        if (candidate.writeId < current.writeId) return false;
        return candidate.writerId > current.writerId;
    }
    function _asrDecisionsEqual(left: SettingDecision | null, right: SettingDecision | null) {
        return !!left && !!right
            && left.writeId === right.writeId
            && left.writerId === right.writerId
            && left.value === right.value;
    }
    function _sharedWriteTokenOutranks(candidate: WriteToken | null, current: WriteToken | null) {
        if (!candidate) return false;
        if (!current) return true;
        if (candidate.writeId > current.writeId) return true;
        if (candidate.writeId < current.writeId) return false;
        return (candidate.writerId || '') > (current.writerId || '');
    }
    function _sharedWriteTokensEqual(left: WriteToken | null, right: WriteToken | null) {
        return !!left && !!right
            && left.writeId === right.writeId
            && (left.writerId || '') === (right.writerId || '');
    }
    function _seedSubtitleKnownWriteTokens() {
        const subtitleStore = window.nekoSubtitleShared;
        if (!subtitleStore || typeof subtitleStore.seedKnownWriteTokens !== 'function') return;
        const tokens: KeyWrites = {};
        let hasTokens = false;
        for (const key of ['subtitleEnabled', 'userLanguage']) {
            const tok = _knownSharedKeyWrites[key];
            if (tok && typeof tok.writeId === 'number' && Number.isFinite(tok.writeId) && tok.writeId >= 0) {
                tokens[key] = { writeId: tok.writeId, writerId: tok.writerId || '' };
                hasTokens = true;
            }
        }
        if (hasTokens) {
            try { subtitleStore.seedKnownWriteTokens(tokens); } catch (_) { }
        }
    }
    function _rememberSharedKeyWrites(keys: string[], token: WriteToken, acceptedSettings?: Snapshot) {
        if (!Array.isArray(keys) || !token) return;
        let updatedSubtitleFloor = false;
        for (const key of keys) {
            if (key === 'independentAsrEnabled') continue;
            if (_SHARED_SETTINGS_KEYS.indexOf(key) === -1) continue;
            if (acceptedSettings
                && !Object.prototype.hasOwnProperty.call(acceptedSettings, key)) continue;
            const candidate: WriteToken = {
                writeId: token.writeId,
                writerId: token.writerId || ''
            };
            if (_isInteger(token.confirmedRevision)
                && token.confirmedRevision >= 0) {
                candidate.confirmedRevision = token.confirmedRevision;
            }
            if (_sharedWriteTokenOutranks(candidate, _knownSharedKeyWrites[key])) {
                _knownSharedKeyWrites[key] = candidate;
                if (key === 'subtitleEnabled' || key === 'userLanguage') {
                    updatedSubtitleFloor = true;
                }
            } else if (_sharedWriteTokensEqual(
                candidate,
                _knownSharedKeyWrites[key]
            ) && _isInteger(candidate.confirmedRevision)
                && (!_isInteger(
                    _knownSharedKeyWrites[key].confirmedRevision
                ) || candidate.confirmedRevision
                    > _knownSharedKeyWrites[key].confirmedRevision)) {
                _knownSharedKeyWrites[key].confirmedRevision =
                    candidate.confirmedRevision;
            }
        }
        if (updatedSubtitleFloor) {
            _seedSubtitleKnownWriteTokens();
        }
    }
    function _rememberKnownSharedKeyWrites(knownWrites: KeyWrites, acceptedSettings: Snapshot) {
        if (!knownWrites) return;
        for (const key of Object.keys(knownWrites)) {
            _rememberSharedKeyWrites([key], knownWrites[key], acceptedSettings);
        }
    }
    function _knownSharedKeyWritesSnapshot() {
        const snapshot: KeyWrites = {};
        for (const key of Object.keys(_knownSharedKeyWrites)) {
            snapshot[key] = {
                writeId: _knownSharedKeyWrites[key].writeId,
                writerId: _knownSharedKeyWrites[key].writerId
            };
            if (_isInteger(
                _knownSharedKeyWrites[key].confirmedRevision
            )) {
                snapshot[key].confirmedRevision =
                    _knownSharedKeyWrites[key].confirmedRevision;
            }
        }
        return snapshot;
    }
    function _rememberServerKeyRevisions(revisions: Record<string, number | null>, acceptedSettings: Snapshot) {
        if (!revisions || typeof revisions !== 'object') return;
        for (const key of Object.keys(revisions)) {
            if (_SHARED_SETTINGS_KEYS.indexOf(key) === -1) continue;
            if (acceptedSettings
                && !Object.prototype.hasOwnProperty.call(acceptedSettings, key)) continue;
            const revision = revisions[key];
            if (!_isInteger(revision) || revision < 0) continue;
            _knownServerKeyRevisions[key] = Math.max(
                _isInteger(_knownServerKeyRevisions[key])
                    ? _knownServerKeyRevisions[key]
                    : 0,
                revision
            );
        }
    }
    function _knownServerKeyRevisionsSnapshot() {
        return Object.assign({}, _knownServerKeyRevisions);
    }
    // Whether another window's per-key write token for `key` was confirmed
    // by the server at a revision older than one this window already knows
    // for that key: the server has since superseded that write, so the value
    // it travels with is stale whatever its token order. Shared by the
    // storage listener's per-key checks and _unseenSharedRevocationToken.
    function _keyTokenPredatesServerFloor(key: string, token: WriteToken | null) {
        const localServerRevision = _knownServerKeyRevisions[key];
        return !!(token
            && _isInteger(token.confirmedRevision)
            && _isInteger(localServerRevision)
            && token.confirmedRevision < localServerRevision);
    }
    function _confirmSharedKeyWrites(
        payload: Snapshot,
        serverSettings: Snapshot | null | undefined,
        revision: number | null | undefined
    ) {
        if (!_isInteger(revision) || !serverSettings
            || typeof serverSettings !== 'object') return;
        const currentSettings = getConversationSettings();
        for (const key of Object.keys(payload || {})) {
            if (key === 'independentAsrEnabled') continue;
            if (payload[key] !== serverSettings[key]) continue;
            if (currentSettings[key] !== serverSettings[key]) continue;
            const currentToken = _knownSharedKeyWrites[key];
            if (!currentToken) continue;
            currentToken.confirmedRevision = Math.max(
                _isInteger(currentToken.confirmedRevision)
                    ? currentToken.confirmedRevision
                    : 0,
                revision
            );
        }
    }
    function _serverAsrDecision(data: ServerSnapshot) {
        const decisions = data && data.decisions;
        return _normalizeServerAsrDecision(
            decisions && decisions.independentAsrEnabled,
            true
        );
    }
    function _adoptAsrDecisionTuple(value: unknown, serverAuthoritative: boolean) {
        const decision = _normalizeServerAsrDecision(value, serverAuthoritative);
        if (!decision) return false;
        const alreadyCurrent = _asrDecisionsEqual(
            decision,
            _lastAsrDecision
        );
        if (!alreadyCurrent
            && !_asrDecisionOutranks(decision, _lastAsrDecision)) return false;
        if (!alreadyCurrent) {
            _lastAsrDecision = decision;
        }
        _asrDecisionWriteIdFloor = Math.max(
            _asrDecisionWriteIdFloor,
            decision.writeId
        );
        return true;
    }
    function _rebaseAsrDecisionForReset(serverDecision: SettingDecision | null, resetValue: boolean) {
        let floor = _asrDecisionWriteIdFloor;
        if (_lastAsrDecision) {
            floor = Math.max(floor, _lastAsrDecision.writeId);
        }
        if (serverDecision) {
            floor = Math.max(floor, serverDecision.writeId);
        }
        if (floor >= Number.MAX_SAFE_INTEGER - 1) {
            _asrDecisionWriteIdFloor = floor;
            _lastAsrDecision = null;
            return;
        }
        const writeId = Math.max(Date.now(), floor + 1);
        // Materialize reset authority as a matching decision tuple. The reset
        // writeback sends this tuple instead of asking the server to mint a
        // potentially later legacy tuple; a user toggle made while that
        // request is in flight therefore mints strictly above the response.
        _lastAsrDecision = {
            writeId,
            writerId: _SHARED_WRITER_ID,
            value: resetValue
        };
        _asrDecisionWriteIdFloor = writeId;
    }
    function _responseEtag(response: Response) {
        try {
            return response && response.headers && typeof response.headers.get === 'function'
                ? response.headers.get('ETag')
                : null;
        } catch (_) {
            return null;
        }
    }
    function _adoptServerAsrDecision(data: ServerSnapshot) {
        const decision = _serverAsrDecision(data);
        if (!decision || !_adoptAsrDecisionTuple(decision, true)) return false;
        // Decision ordering is independent from localStorage envelope ordering.
        // In particular, a server clock ahead of this browser must not raise the
        // shared-write floor and make later envelopes invalid to sibling windows.
        const serverSettings = data && data.settings;
        if (serverSettings
            && typeof serverSettings.independentAsrEnabled === 'boolean'
            && serverSettings.independentAsrEnabled === decision.value) {
            applySharedRuntimeSettings({
                independentAsrEnabled: serverSettings.independentAsrEnabled
            });
            S.settingsHydrated = true;
            if (_settingsBaseline) {
                _settingsBaseline.independentAsrEnabled = S.independentAsrEnabled;
            }
        }
        return true;
    }
    function _dispatchConversationSettingsHydrated() {
        try {
            if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
                window.dispatchEvent(new CustomEvent('neko:conversation-settings-hydrated'));
            }
        } catch (_) {}
    }

    function _mergeConversationSettingsSnapshot(data: ServerSnapshot, preservedKeys: ReadonlySet<string>) {
        const serverSettings = _serverSettingsForMerge(data);
        if (!serverSettings || typeof serverSettings !== 'object') return;
        const previousSubtitleEnabled = S.subtitleEnabled;
        const previousUserLanguage = S.userLanguage;
        const protectedKeys = preservedKeys || _pendingSettingsKeys;
        const resetSnapshot = !!(data && data.reset === true);
        const rawServerAsrDecision = _serverAsrDecision(data);
        const resetReplacesAsrDecision = resetSnapshot
            && !protectedKeys.has('independentAsrEnabled')
            && typeof serverSettings.independentAsrEnabled === 'boolean';
        if (resetReplacesAsrDecision && typeof serverSettings.independentAsrEnabled === 'boolean') {
            _rebaseAsrDecisionForReset(
                rawServerAsrDecision,
                serverSettings.independentAsrEnabled
            );
        }
        // A reset tombstone invalidates the persisted tuple. Preserve a pending
        // local choice, or adopt the materialized reset default without
        // re-adopting the stale pre-reset tuple.
        const adoptedAsr = resetSnapshot
            ? false
            : _adoptServerAsrDecision(data);
        const serverAsrDecision = resetSnapshot ? null : rawServerAsrDecision;
        const preserveLocalAsrDecision = resetSnapshot
            ? !resetReplacesAsrDecision
            : !!(_lastAsrDecision
            && (!serverAsrDecision
                || _asrDecisionOutranks(_lastAsrDecision, serverAsrDecision)));
        const acceptedSettings: Snapshot = {};
        for (const key of Object.keys(serverSettings)) {
            if (key === 'independentAsrEnabled'
                && (adoptedAsr || preserveLocalAsrDecision)) continue;
            if (protectedKeys.has(key)) continue;
            if (serverSettings[key] !== undefined) {
                acceptedSettings[key] = serverSettings[key];
            }
        }
        let shouldReschedule = hasSharedSchedulingChanges(acceptedSettings);
        let changed = false;
        _activeSubtitleSyncContext = { persist: true, serverAuthoritative: true };
        try {
            changed = applySharedRuntimeSettings(acceptedSettings);
        } finally {
            _activeSubtitleSyncContext = null;
        }
        // Preserve server-only conversation keys that are intentionally not in
        // the cross-window shared-settings list.
        for (const key of Object.keys(acceptedSettings)) {
            if (_SHARED_SETTINGS_KEYS.indexOf(key) !== -1 || key === 'userLanguage') continue;
            if (S[key] !== acceptedSettings[key]) {
                changed = true;
                shouldReschedule = true;
            }
            S[key] = acceptedSettings[key];
            if (Object.prototype.hasOwnProperty.call(window, key)) {
                window[key] = S[key];
            }
        }
        _settingsMergedFromServer = true;
        S.settingsHydrated = true;
        _syncStoreHydrated(true);
        S.independentAsrAuthoritative = true;
        S.voiceInputResourceOptimizationAuthoritative = true;
        S.independentAsrProviderPreferenceAuthoritative = true;
        if (_settingsBaseline) {
            for (const key of Object.keys(serverSettings)) {
                if (protectedKeys.has(key)) continue;
                if (serverSettings[key] !== undefined) {
                    _settingsBaseline[key] = S[key];
                    _subtitleBusRolledBaselineKeys.delete(key);
                    _forcedDirtySettingsKeys.delete(key);
                }
            }
        }
        // Persist the reconciled runtime snapshot for offline restarts and
        // notify sibling windows, but do not advertise server winners as fresh
        // user intent or enqueue another POST.
        saveSettings({
            skipServerSync: true,
            serverMerged: true,
            serverAuthoritativeKeys: Object.keys(acceptedSettings).filter(
                (key) => _SHARED_SETTINGS_KEYS.indexOf(key) !== -1
            )
        });
        if (Object.prototype.hasOwnProperty.call(acceptedSettings, 'subtitleEnabled')
            && S.subtitleEnabled !== previousSubtitleEnabled
            && window.subtitleBridge
            && typeof window.subtitleBridge.setSubtitleEnabled === 'function') {
            window.subtitleBridge.setSubtitleEnabled(S.subtitleEnabled, {
                persist: false,
                source: 'server-settings-refresh'
            });
        }
        if (Object.prototype.hasOwnProperty.call(acceptedSettings, 'userLanguage')
            && S.userLanguage !== previousUserLanguage
            && window.subtitleBridge
            && typeof window.subtitleBridge.setUserLanguage === 'function') {
            window.subtitleBridge.setUserLanguage(S.userLanguage, {
                persist: false,
                source: 'server-settings-refresh'
            });
        }
        if (changed && shouldReschedule) {
            if (typeof window.appProactive !== 'undefined'
                && window.appProactive.scheduleProactiveChat) {
                window.appProactive.scheduleProactiveChat();
            } else if (typeof window.scheduleProactiveChat === 'function') {
                window.scheduleProactiveChat();
            }
        }
        _dispatchConversationSettingsHydrated();
    }
    // Bounded gate for the boot settings GET: settings POST bodies are built
    // at send time AFTER awaiting this gate, so once the GET settled the merge
    // has already run and fields the user never touched carry server truth
    // instead of boot defaults. Starts resolved (no GET in flight yet) and
    // never rejects, so the sync chain can never stall on it.
    let _settingsGetGate = Promise.resolve();
    const SETTINGS_GET_GATE_TIMEOUT_MS = 3000;
    // Whether server values were actually MERGED into the local settings view.
    // Deliberately NOT "the boot GET attempt finished" (Codex P2, round 16):
    // those are different facts, and only the merge licenses a full-snapshot
    // write. The bound above only preserves liveness — it must never turn into
    // authority: while no merge has happened the local snapshot still holds
    // pre-merge boot/localStorage values for untouched keys, and a FULL write
    // would overwrite the server-persisted preferences (independentAsrEnabled
    // included). That is true whether the GET is still in flight OR resolved to
    // null (HTTP error, bad JSON, success:false, empty body) — a failed read
    // teaches this client nothing about server truth, so it must not re-enable
    // full writes. The backend also resolves telemetry BEFORE reading the
    // settings file (main_routers/config_router/preferences.py
    // get_conversation_settings), so a slow GET would resume by reading back
    // the file such a POST just overwrote and the field-level merge could no
    // longer restore the originals.
    // While this flag is false every POST carries ONLY the user-dirty keys
    // (see _pickDirtySettings), which loses nothing: the backend MERGES partial
    // payloads, so each user change is persisted per key and untouched keys
    // simply keep server truth. It starts false (nothing merged yet; loadSettings
    // arms the boot GET at module load, below) and flips to true only inside the
    // merge callback, i.e. exactly when a usable server result was applied —
    // late-settling boots therefore still resume full writes and converge the
    // server. A permanently failing GET keeps this window dirty-only for the
    // whole session on purpose: that mode never blocks persistence, and the
    // alternative (re-fetching from the periodic timer) would trade a
    // guaranteed-safe path for extra requests without persisting anything the
    // dirty-only path does not already persist. A fresh page load re-runs the
    // GET and restores full writes on its first successful merge.
    let _settingsMergedFromServer = false;
    // Serialization tail for conversation-settings POSTs (Codex P2): rapid
    // successive syncSettingsToServer calls used to issue concurrent POSTs,
    // and the backend saves each one in its own asyncio.to_thread, so the
    // OLDER request could finish LAST and persist a stale toggle value. Every
    // sync now queues behind this tail; runSync never rejects, so the tail
    // can never become a permanently rejected promise that stalls the chain.
    //
    // The tail remains per-JS-realm, so cross-window requests can overlap.
    // Their server persistence is ordered separately by the ETag CAS protocol
    // below plus the same ASR decision tuple localStorage already uses.
    let _syncChainTail: Promise<void | boolean> = Promise.resolve();
    let _conversationSettingsEtag: string | null = null;
    let _conversationSettingsRevision: number | null = null;
    // Highest server revision whose full field set has been reconciled by this
    // window (direct server GET, own confirmed 200 POST, or a peer server
    // snapshot with zero filtered keys and zero unreconciled cross-window
    // mutations). Used to deduplicate incoming WebSocket
    // `conversation_settings_changed` notices so an observed-only CAS revision
    // from a partially merged peer snapshot cannot suppress a same-revision
    // server GET needed to advance per-key ETag watermarks.
    let _reconciledConversationSettingsRevision: number | null = null;
    // Cross-window mutation version represented by the current ETag. A field
    // explicitly edited after this watermark is absent from that server
    // revision even when the edit arrived before the next CAS request began.
    // Preserve such fields across a 412; mutationVersionAtSend alone only sees
    // edits that arrive after the request snapshot.
    const _conversationSettingsEtagKeyMutationVersions: Revisions = Object.create(null);
    const _CONVERSATION_SETTINGS_MAX_ATTEMPTS = 3;
    const _CONVERSATION_SETTINGS_REQUEST_TIMEOUT_MS = 15000;
    // 「首启等 settings/telemetry 决议」专属 marker：只有 localStorage 走过首启分支才会写
    // 「1」，branch 决议后清掉。用 marker 在不在判断「是否仍在等待首次决议」，避免拿
    // 「没见过 branch 」当首启代名——升级用户也都没见过 branch，那个口径会误伤他们的
    // 既有偏好。offline 首启错过 branch 时 marker 留着，下次在线再补
    const _FIRST_LAUNCH_PENDING_KEY = '_neko_first_launch_branch_pending';
    // 主动搭话间隔默认值 A/B 实验组（与 utils/token_tracker/telemetry.py 的 _TELEMETRY_BRANCHES
    // 对齐）。控制组 main 用 app-state.js 的 DEFAULT_PROACTIVE_CHAT_INTERVAL（15s）。
    const _PROACTIVE_INTERVAL_AB_BRANCH = 'proactive_interval_40s';
    const _PROACTIVE_INTERVAL_AB_VALUE = 40;
    const _SHARED_SETTINGS_KEYS = [
        'activityContextPromptEnabled',
        'proactiveChatEnabled',
        'proactiveVisionEnabled',
        'proactiveVisionChatEnabled',
        'proactiveNewsChatEnabled',
        'proactiveCommunityChatEnabled',
        'proactiveVideoChatEnabled',
        'proactivePersonalChatEnabled',
        'proactiveMusicEnabled',
        'proactiveMemeEnabled',
        'proactiveTheaterInviteEnabled',
        'mergeMessagesEnabled',
        'focusModeEnabled',
        'focusCognitionEnabled',
        'autoMemoryRecallEnabled',
        'noiseReductionEnabled',
        'independentAsrEnabled',
        'independentAsrProviderPreference',
        'voiceInputResourceOptimizationEnabled',
        'avatarReactionBubbleEnabled',
        'avatarBubbleTextEnabled',
        'slopFilterEnabled',
        'captureSelfUiMaskEnabled',
        'visitEnabled',
        'visitVoiceEnabled',
        'proactiveChatInterval',
        'proactiveVisionInterval',
        'subtitleEnabled',
        'userLanguage',
        'textGuardMaxLength',
        'renderQuality',
        'targetFrameRate',
        'forgeDropEffectsEnabled',
        'modelClickShakeEnabled',
        'chatTypingEffectEnabled',
        'chatTypingEffectStyle'
    ];

    // 聊天栏打字特效（frontend/react-neko-chat/src/composer/typingEffect.ts）。走对话设置而不是各窗口自己的 localStorage：
    // 桌面端的完整聊天窗在独立的存储分区里，只有这条（服务端 + WebSocket 广播）够得着它。
    // 样式名单与 typingEffect.ts 的 TYPING_EFFECT_STYLES、utils/conversation_settings_constants.py 的
    // CHAT_TYPING_EFFECT_STYLES 一致，第一项是默认。
    const _CHAT_TYPING_EFFECT_STYLES = ['glow-line', 'starburst', 'combo', 'paw', 'notes'];
    const _CHAT_TYPING_EFFECT_CHANGED_EVENT = 'neko-chat-typing-effect-changed';
    // 只影响画面、不该让主动搭话重新排时间的共享键
    const _NON_SCHEDULING_SHARED_KEYS = [
        'activityContextPromptEnabled',
        'avatarBubbleTextEnabled',
        'chatTypingEffectEnabled',
        'chatTypingEffectStyle'
    ];

    function _normalizeChatTypingEffectStyle(value: unknown): string {
        return typeof value === 'string' && _CHAT_TYPING_EFFECT_STYLES.indexOf(value) !== -1
            ? value
            : _CHAT_TYPING_EFFECT_STYLES[0];
    }

    // 打字特效的两项变了就告诉聊天窗（本页保存、别的窗口同步过来、服务端合并，三条路最后都经过这里）。
    // 第一次只记下当前值：聊天窗挂上时自己会读，放特效前也会再读一次，不需要「从无到有」的那一次通知
    let _lastChatTypingEffectSignature: string | null = null;
    function _notifyChatTypingEffectIfChanged() {
        const signature = (S.chatTypingEffectEnabled === true ? '1' : '0')
            + '|' + _normalizeChatTypingEffectStyle(S.chatTypingEffectStyle);
        if (signature === _lastChatTypingEffectSignature) return;
        const isFirstObservation = _lastChatTypingEffectSignature === null;
        _lastChatTypingEffectSignature = signature;
        if (isFirstObservation) return;
        try {
            window.dispatchEvent(new CustomEvent(_CHAT_TYPING_EFFECT_CHANGED_EVENT));
        } catch (_) {}
    }

    function _normalizeIndependentAsrProviderPreference(value: unknown) {
        // Accepted values mirror INDEPENDENT_ASR_PROVIDER_PREFERENCES in
        // utils/conversation_settings_constants.py; anything else follows the
        // Core route.
        if (typeof value !== 'string') return 'auto';
        return ['auto', 'faster_whisper'].indexOf(value) !== -1
            ? value
            : 'auto';
    }

    function _defaultConversationSettingsForReset(): ConversationSettings & Snapshot {
        return {
            activityContextPromptEnabled: true,
            proactiveChatEnabled: true,
            proactiveVisionEnabled: _isUserRegionChina(),
            proactiveVisionChatEnabled: true,
            proactiveNewsChatEnabled: false,
            proactiveCommunityChatEnabled: false,
            proactiveVideoChatEnabled: true,
            proactivePersonalChatEnabled: false,
            proactiveMusicEnabled: true,
            proactiveMemeEnabled: true,
            proactiveTheaterInviteEnabled: true,
            mergeMessagesEnabled: false,
            focusModeEnabled: false,
            focusCognitionEnabled: true,
            autoMemoryRecallEnabled: true,
            noiseReductionEnabled: true,
            independentAsrEnabled: false,
            independentAsrProviderPreference: 'auto',
            voiceInputResourceOptimizationEnabled: true,
            avatarReactionBubbleEnabled: true,
            avatarBubbleTextEnabled: true,
            slopFilterEnabled: true,
            captureSelfUiMaskEnabled: true,
            visitEnabled: false,
            visitVoiceEnabled: true,
            proactiveChatInterval: Number.isFinite(C.DEFAULT_PROACTIVE_CHAT_INTERVAL)
                ? C.DEFAULT_PROACTIVE_CHAT_INTERVAL
                : 15,
            proactiveVisionInterval: Number.isFinite(C.DEFAULT_PROACTIVE_VISION_INTERVAL)
                ? C.DEFAULT_PROACTIVE_VISION_INTERVAL
                : 10,
            subtitleEnabled: false,
            userLanguage: null,
            textGuardMaxLength: 300,
            chatTypingEffectEnabled: false,
            chatTypingEffectStyle: _CHAT_TYPING_EFFECT_STYLES[0]
        };
    }

    function _serverSettingsForMerge(data: ServerSnapshot): Snapshot | null | undefined {
        const settings = data && data.settings;
        if (data && data.reset === true) {
            return Object.assign(
                _defaultConversationSettingsForReset(),
                settings && typeof settings === 'object' ? settings : {}
            );
        }
        return settings;
    }

    function getDefaultRenderQuality() {
        return S.renderQuality || 'medium';
    }

    function syncMouseTrackingRuntimeManagers() {
        const enabled = window.mouseTrackingEnabled !== false;
        [window.live2dManager, window.vrmManager, window.pngtuberManager].forEach((manager) => {
            if (manager && typeof manager.setMouseTrackingEnabled === 'function') {
                manager.setMouseTrackingEnabled(enabled);
            }
        });
    }

    /**
     * 获取对话相关设置（仅包含需要同步到服务器的设置）
     * 注意：不包含 renderQuality、targetFrameRate、mouseTrackingEnabled 等性能/外观设置
     */
    function getConversationSettings(): ConversationSettings & Snapshot {
        const settings: ConversationSettings & Snapshot = {
            activityContextPromptEnabled: S.activityContextPromptEnabled,
            proactiveChatEnabled: S.proactiveChatEnabled,
            proactiveVisionEnabled: S.proactiveVisionEnabled,
            proactiveVisionChatEnabled: S.proactiveVisionChatEnabled,
            proactiveNewsChatEnabled: S.proactiveNewsChatEnabled,
            proactiveCommunityChatEnabled: S.proactiveCommunityChatEnabled,
            proactiveVideoChatEnabled: S.proactiveVideoChatEnabled,
            proactivePersonalChatEnabled: S.proactivePersonalChatEnabled,
            proactiveMusicEnabled: S.proactiveMusicEnabled,
            proactiveMemeEnabled: S.proactiveMemeEnabled,
            proactiveTheaterInviteEnabled: S.proactiveTheaterInviteEnabled,
            mergeMessagesEnabled: S.mergeMessagesEnabled,
            focusModeEnabled: S.focusModeEnabled,
            focusCognitionEnabled: S.focusCognitionEnabled,
            autoMemoryRecallEnabled: S.autoMemoryRecallEnabled,
            noiseReductionEnabled: S.noiseReductionEnabled,
            independentAsrEnabled: S.independentAsrEnabled,
            independentAsrProviderPreference: _normalizeIndependentAsrProviderPreference(
                S.independentAsrProviderPreference
            ),
            voiceInputResourceOptimizationEnabled: S.voiceInputResourceOptimizationEnabled,
            avatarReactionBubbleEnabled: S.avatarReactionBubbleEnabled,
            avatarBubbleTextEnabled: S.avatarBubbleTextEnabled,
            slopFilterEnabled: S.slopFilterEnabled,
            captureSelfUiMaskEnabled: S.captureSelfUiMaskEnabled,
            visitEnabled: S.visitEnabled,
            visitVoiceEnabled: S.visitVoiceEnabled,
            proactiveChatInterval: S.proactiveChatInterval,
            proactiveVisionInterval: S.proactiveVisionInterval,
            subtitleEnabled: S.subtitleEnabled,
            textGuardMaxLength: S.textGuardMaxLength,
            chatTypingEffectEnabled: S.chatTypingEffectEnabled === true,
            chatTypingEffectStyle: _normalizeChatTypingEffectStyle(S.chatTypingEffectStyle)
        };
        // 只有在 S 上存在 userLanguage 属性时才包含（含 null，支持显式清除语义）
        if ('userLanguage' in S) {
            settings.userLanguage = S.userLanguage;
        }
        return settings;
    }

    /**
     * Record which conversation-settings keys the user explicitly changed by
     * diffing the current state against _settingsBaseline, then roll the
     * baseline forward. Runs synchronously inside every userInitiated sync,
     * so a toggle-and-back still leaves its key dirty (the set is monotone —
     * a key the user touched stays user-authoritative for the boot merge).
     */
    function markUserDirtySettingsKeys(keys: string[], options?: { force?: boolean }) {
        if (!Array.isArray(keys)) return;
        const force = !!(options && options.force === true);
        for (const key of keys) {
            if (key !== 'subtitleEnabled' && key !== 'userLanguage') continue;
            if (force) {
                _subtitleBusRolledBaselineKeys.delete(key);
                _forcedDirtySettingsKeys.add(key);
                continue;
            }
            if (_subtitleBusRolledBaselineKeys.has(key)
                && _subtitleBusRolledBaselineKeys.get(key) === S[key]) {
                _subtitleBusRolledBaselineKeys.delete(key);
                _forcedDirtySettingsKeys.add(key);
            }
        }
    }

    function _markUserDirtySettings(options?: { rollBaseline?: boolean }) {
        const rollBaseline = !(options && options.rollBaseline === false);
        const current = getConversationSettings();
        const baseline = _settingsBaseline;
        if (baseline) {
            const keys = new Set(
                Object.keys(current).concat(Object.keys(baseline))
            );
            keys.forEach((key) => {
                const cur = Object.prototype.hasOwnProperty.call(current, key)
                    ? current[key]
                    : undefined;
                const base = Object.prototype.hasOwnProperty.call(baseline, key)
                    ? baseline[key]
                    : undefined;
                if (cur !== base) {
                    _dirtySettingsKeys.add(key);
                    _pendingSettingsKeys.add(key);
                    _subtitleBusRolledBaselineKeys.delete(key);
                    _syncStoreExplicitDirty(key);
                }
            });
        }
        if (_forcedDirtySettingsKeys.size > 0) {
            for (const key of _forcedDirtySettingsKeys) {
                if (Object.prototype.hasOwnProperty.call(current, key)) {
                    _dirtySettingsKeys.add(key);
                    _pendingSettingsKeys.add(key);
                    _subtitleBusRolledBaselineKeys.delete(key);
                    _syncStoreExplicitDirty(key);
                }
            }
            _forcedDirtySettingsKeys.clear();
        }
        if (rollBaseline) {
            _settingsBaseline = current;
        }
    }

    /**
     * Monotonic id for shared-settings writes. The wall clock keeps ids
     * comparable across windows (same browser profile, one clock) and the
     * max()-style bump keeps them strictly increasing inside a window when two
     * saves land in the same millisecond. Ids are NOT globally unique: two
     * windows saving in the same millisecond before observing each other mint
     * the same id, which is unavoidable at mint time. A receiver can therefore
     * tell strictly-older from strictly-newer, and resolves an exact tie on
     * explicit intent instead (see the asrWriteIsNewer tie rule in the storage
     * listener).
     */
    function _nextSharedWriteId() {
        let now = 0;
        try { now = Date.now(); } catch (_) { now = 0; }
        // Floor the mint by the highest id this window has ever APPLIED, not
        // just the highest it has minted. Without it, a window that already
        // applied another window's write could mint an id at or below it and
        // have its own write read as superseded — discarding a genuine
        // cross-window ASR toggle, not just an incidental copy.
        // This covers only the case where the other write was already OBSERVED
        // here. A genuinely CONCURRENT same-millisecond tie (neither window has
        // processed the other's storage event yet) cannot be broken at mint
        // time at all; the listener resolves it on explicit intent instead.
        const baseFloor = Math.max(_lastSharedWriteId, _lastAppliedSharedWriteId);
        const subtitleShared = window.nekoSubtitleShared;
        const subtitleFloor = (
            subtitleShared
            && typeof subtitleShared.getLatestWriteId === 'function'
        ) ? subtitleShared.getLatestWriteId() : 0;
        const idFloor = (
            typeof subtitleFloor === 'number'
            && Number.isFinite(subtitleFloor)
            && subtitleFloor > baseFloor
        ) ? subtitleFloor : baseFloor;
        _lastSharedWriteId = now > idFloor ? now : idFloor + 1;
        return _lastSharedWriteId;
    }

    function _nextAsrDecisionWriteId(envelopeWriteId: number) {
        const decisionFloor = Math.max(
            _asrDecisionWriteIdFloor,
            _lastAsrDecision
            && Number.isSafeInteger(_lastAsrDecision.writeId)
            ? _lastAsrDecision.writeId
            : 0
        );
        if (decisionFloor >= Number.MAX_SAFE_INTEGER - 1) {
            return envelopeWriteId;
        }
        return Math.max(envelopeWriteId, decisionFloor + 1);
    }

    /**
     * Keys of `snapshot` this window may claim explicit user authority over:
     * still-pending keys plus keys that diverge from the current dirty-diff
     * baseline. Do not use the monotone _dirtySettingsKeys set here: after an
     * acknowledged edit, a later unrelated save must not mint a fresh per-key
     * token for an old value. The divergence term matters because the
     * independent-ASR toggle handler persists locally (saveSettings with
     * skipServerSync) BEFORE its userInitiated sync runs _markUserDirtySettings,
     * so at write time the diff is the only evidence the key was just toggled.
     */
    function _collectExplicitSharedKeys(snapshot: Snapshot) {
        const keys: string[] = [];
        _SHARED_SETTINGS_KEYS.forEach((key) => {
            if (!Object.prototype.hasOwnProperty.call(snapshot, key)) return;
            const divergedFromBaseline = !!_settingsBaseline
                && Object.prototype.hasOwnProperty.call(_settingsBaseline, key)
                && _settingsBaseline[key] !== snapshot[key];
            if (_pendingSettingsKeys.has(key) || _forcedDirtySettingsKeys.has(key) || divergedFromBaseline) {
                keys.push(key);
            }
        });
        return keys;
    }

    function _settingDivergedFromBaseline(snapshot: Snapshot, key: string) {
        return !!_settingsBaseline
            && Object.prototype.hasOwnProperty.call(_settingsBaseline, key)
            && _settingsBaseline[key] !== snapshot[key];
    }

    /**
     * Persist the shared settings snapshot with its write metadata.
     * `hydrated` records whether this window held ANY authoritative settings
     * event when it wrote — informational only, because it also flips on a
     * user edit that never touched the ASR key. `asrAuthoritative` is the
     * per-key fact a receiver actually needs: whether THIS window's
     * independentAsrEnabled came from a merged server GET, an explicit ASR
     * toggle, or a cross-window ASR flip (S.independentAsrAuthoritative, the
     * same latch the start_session handshake gates on). Without it a window
     * whose boot GET never merged flips `hydrated` true on any unrelated edit
     * and then stamps its pre-merge boot ASR default as trustworthy, and a
     * window that HAD merged the server value adopts it, mis-stamps its next
     * handshake, and POSTs the wrong value back on its next full sync.
     */
    function _writeSharedSettings(
        snapshot: Snapshot,
        explicitKeys: string[],
        pendingRecovery?: boolean,
        serverAuthoritativeKeys?: string[] | null
    ) {
        const payload: Snapshot = Object.assign({}, snapshot);
        payload[_SHARED_WRITE_META_KEY] = {
            writeId: _nextSharedWriteId(),
            writerId: _SHARED_WRITER_ID,
            changedKeys: explicitKeys || [],
            hydrated: S.settingsHydrated === true,
            serverMerged: _settingsMergedFromServer === true,
            asrAuthoritative: S.independentAsrAuthoritative === true,
            // A recovery write reasserts this window's pending values after it
            // filtered an incidental copy from another full snapshot. Another
            // pending window must not answer it with another recovery write,
            // or conflicting snapshots can bounce through localStorage forever.
            pendingRecovery: pendingRecovery === true
        };
        const ownMeta = payload[_SHARED_WRITE_META_KEY];
        _rememberSharedKeyWrites(ownMeta.changedKeys, ownMeta);
        // Server authority and browser write tokens are separate clocks. A
        // server winner must carry its real revision instead of borrowing this
        // broadcast envelope's fresh writeId, which could make an old GET look
        // newer than an explicit edit the sender never observed.
        if (Array.isArray(serverAuthoritativeKeys)
            && serverAuthoritativeKeys.length > 0
            && _isInteger(_conversationSettingsRevision)) {
            ownMeta.serverRevision = _conversationSettingsRevision;
            ownMeta.serverAuthoritativeKeys =
                serverAuthoritativeKeys.slice();
            // Persist the server floor independently from source provenance. A
            // reloaded window may need the revision before its boot GET returns,
            // but the merge envelope did not produce any of these field values.
            for (const key of ownMeta.serverAuthoritativeKeys) {
                _knownServerKeyRevisions[key] = Math.max(
                    _isInteger(_knownServerKeyRevisions[key])
                        ? _knownServerKeyRevisions[key]
                        : 0,
                    ownMeta.serverRevision
                );
            }
        }
        ownMeta.knownKeyWrites = _knownSharedKeyWritesSnapshot();
        ownMeta.serverKeyRevisions = _knownServerKeyRevisionsSnapshot();
        if (ownMeta.changedKeys.indexOf('independentAsrEnabled') !== -1) {
            _noteAsrDecision(
                _nextAsrDecisionWriteId(ownMeta.writeId),
                ownMeta.writerId,
                snapshot.independentAsrEnabled,
                _settingDivergedFromBaseline(
                    snapshot,
                    'independentAsrEnabled'
                )
            );
        }
        if (ownMeta.changedKeys.indexOf('voiceInputResourceOptimizationEnabled') !== -1) {
            const isFreshOptimizationChoice = _settingDivergedFromBaseline(
                snapshot,
                'voiceInputResourceOptimizationEnabled'
            );
            _noteOptimizationDecision(
                ownMeta.writeId,
                ownMeta.writerId,
                snapshot.voiceInputResourceOptimizationEnabled,
                isFreshOptimizationChoice
            );
            if (isFreshOptimizationChoice) {
                _optimizationDecisionPendingSync = true;
            }
        }
        // Stamp the ASR key with the id of the decision that PRODUCED this
        // value. _noteAsrDecision already refuses to advance the LOCAL decision
        // for a mere re-assertion; the TRANSMITTED id must agree, or an
        // unrelated save re-stamps a stale choice with a fresh id and reverts a
        // newer toggle in another window. Omitted when the local decision does
        // not describe the value being written, so receivers fall back to the
        // write id exactly as they do for previous-build snapshots.
        if (_lastAsrDecision
            && _lastAsrDecision.value === snapshot.independentAsrEnabled) {
            ownMeta.asrDecision = {
                writeId: _lastAsrDecision.writeId,
                writerId: _lastAsrDecision.writerId,
                value: _lastAsrDecision.value
            };
        }
        if (_lastOptimizationDecision
            && _lastOptimizationDecision.value
                === snapshot.voiceInputResourceOptimizationEnabled) {
            ownMeta.optimizationDecision = {
                writeId: _lastOptimizationDecision.writeId,
                writerId: _lastOptimizationDecision.writerId,
                value: _lastOptimizationDecision.value
            };
            ownMeta.optimizationDecisionPendingSync =
                _optimizationDecisionPendingSync === true;
        }
        let persistedLocally = false;
        try {
            localStorage.setItem('project_neko_settings', JSON.stringify(payload));
            persistedLocally = true;
        } catch (error) {
            // Local persistence/cross-window fan-out is best-effort. Do not
            // abort saveSettings before its CAS sync can persist and apply the
            // user's choice to the backend and active runtime.
            console.warn('[app-settings] 本地设置持久化失败，继续服务器同步:', error);
        }
        if (persistedLocally) {
            _publishSharedSettingsOverBus(payload);
        }
        return ownMeta;
    }

    const _SETTINGS_SYNC_BUS_TOPIC = 'settings-sync';
    const _SETTINGS_SYNC_BUS_KIND = 'conversation-snapshot';
    let _boundSettingsSyncBus: SettingsBus | null = null;
    let _unsubscribeSettingsSyncBus: (() => void) | null = null;
    let _settingsSyncBusDomReadyBound = false;
    const _seenIncomingSnapshotTransports = new Map<string, 'bus' | 'storage'>();
    const _deferredPendingSharedSnapshots = new Map<string, DeferredSnapshot>();
    let _boundDeferredPendingStore: SettingsStore | null = null;
    let _deferredPendingStoreUnsub: (() => void) | null = null;
    let _deferredPendingEventBound = false;
    let _deferredPendingReplaying = false;

    function _rememberIncomingSnapshotTransport(dedupKey: string, transport: 'bus' | 'storage') {
        if (!dedupKey) return true;
        const prev = _seenIncomingSnapshotTransports.get(dedupKey);
        if (prev && (prev !== transport || transport === 'bus')) {
            return false;
        }
        _seenIncomingSnapshotTransports.set(dedupKey, transport);
        if (_seenIncomingSnapshotTransports.size > 64) {
            const oldest = _seenIncomingSnapshotTransports.keys().next().value;
            if (oldest !== undefined) _seenIncomingSnapshotTransports.delete(oldest);
        }
        return true;
    }

    function _publishSharedSettingsOverBus(payload: Snapshot) {
        const bus = _ensureSettingsSyncBus();
        if (!bus || typeof bus.publish !== 'function') return;
        try {
            bus.publish(
                _SETTINGS_SYNC_BUS_TOPIC,
                {
                    kind: _SETTINGS_SYNC_BUS_KIND,
                    snapshot: payload
                },
                { targetScope: 'others' }
            );
        } catch (error) {
            console.warn('[app-settings] CrossWindowBus 广播设置快照失败:', error);
        }
    }

    function _extractSharedKeyProvenance(meta: ParsedMeta, key: string) {
        const isExplicit = Array.isArray(meta.changedKeys) && meta.changedKeys.indexOf(key) !== -1;
        const isServerAuth = _isInteger(meta.serverRevision)
            && Array.isArray(meta.serverAuthoritativeKeys)
            && meta.serverAuthoritativeKeys.indexOf(key) !== -1;
        const serverRev = isServerAuth
            ? meta.serverRevision
            : (meta.serverKeyRevisions && _isInteger(meta.serverKeyRevisions[key])
                ? meta.serverKeyRevisions[key]
                : null);
        let token: WriteToken | null = null;
        if (key === 'independentAsrEnabled') {
            if (meta.asrDecision) {
                token = { writeId: meta.asrDecision.writeId, writerId: meta.asrDecision.writerId || '' };
            } else if (isExplicit) {
                token = { writeId: meta.writeId, writerId: meta.writerId || '' };
            }
        } else if (key === 'voiceInputResourceOptimizationEnabled') {
            if (meta.optimizationDecision) {
                token = { writeId: meta.optimizationDecision.writeId, writerId: meta.optimizationDecision.writerId || '' };
            } else if (isExplicit) {
                token = { writeId: meta.writeId, writerId: meta.writerId || '' };
            } else if (meta.knownKeyWrites && meta.knownKeyWrites[key]) {
                token = meta.knownKeyWrites[key];
            }
        } else if (isExplicit) {
            const known = meta.knownKeyWrites && meta.knownKeyWrites[key];
            token = { writeId: meta.writeId, writerId: meta.writerId || '' };
            if (
                known
                && known.writeId === meta.writeId
                && (known.writerId || '') === (meta.writerId || '')
                && _isInteger(known.confirmedRevision)
            ) {
                token.confirmedRevision = known.confirmedRevision;
            }
        } else if (meta.knownKeyWrites && meta.knownKeyWrites[key]) {
            token = meta.knownKeyWrites[key];
        } else if (!meta.knownKeyWritesPresent && !isServerAuth) {
            token = { writeId: meta.writeId, writerId: meta.writerId || '' };
        }
        return isServerAuth && serverRev !== null
            ? { isExplicit, isServerAuth: true, serverRev, token } as const
            : { isExplicit, isServerAuth: false, serverRev, token } as const;
    }

    function _compareSharedKeyProvenance(key: string, candMeta: ParsedMeta | null, prevMeta: ParsedMeta | null) {
        if (!candMeta) return prevMeta ? -1 : 0;
        if (!prevMeta) return 1;
        const cand = _extractSharedKeyProvenance(candMeta, key);
        const prev = _extractSharedKeyProvenance(prevMeta, key);
        if (cand.isServerAuth && !prev.isServerAuth) {
            if (prev.token && !_isInteger(prev.token.confirmedRevision)) return -1;
            if (prev.token && _isInteger(prev.token.confirmedRevision) && cand.serverRev < prev.token.confirmedRevision) return -1;
            if (_isInteger(prev.serverRev) && cand.serverRev < prev.serverRev) return -1;
            if (_isInteger(prev.serverRev) && cand.serverRev === prev.serverRev) return 0;
            return 1;
        }
        if (prev.isServerAuth && !cand.isServerAuth) {
            if (cand.token && !_isInteger(cand.token.confirmedRevision)) return 1;
            if (cand.token && _isInteger(cand.token.confirmedRevision) && prev.serverRev < cand.token.confirmedRevision) return 1;
            if (_isInteger(cand.serverRev) && prev.serverRev < cand.serverRev) return 1;
            if (_isInteger(cand.serverRev) && prev.serverRev === cand.serverRev) return 0;
            return -1;
        }
        if (cand.isServerAuth && prev.isServerAuth && cand.serverRev !== prev.serverRev) {
            return cand.serverRev > prev.serverRev ? 1 : -1;
        }
        if (cand.token && _isInteger(cand.token.confirmedRevision)
            && _isInteger(prev.serverRev)
            && cand.token.confirmedRevision < prev.serverRev) {
            return -1;
        }
        if (prev.token && _isInteger(prev.token.confirmedRevision)
            && _isInteger(cand.serverRev)
            && prev.token.confirmedRevision < cand.serverRev) {
            return 1;
        }
        if (cand.token && prev.token) {
            if (_sharedWriteTokenOutranks(cand.token, prev.token)) return 1;
            if (_sharedWriteTokenOutranks(prev.token, cand.token)) return -1;
            if (_isInteger(cand.serverRev) && _isInteger(prev.serverRev) && cand.serverRev !== prev.serverRev) {
                return cand.serverRev > prev.serverRev ? 1 : -1;
            }
            if (_isInteger(cand.serverRev) && !_isInteger(prev.serverRev)) return 1;
            if (!_isInteger(cand.serverRev) && _isInteger(prev.serverRev)) return -1;
            if (cand.isExplicit !== prev.isExplicit) return cand.isExplicit ? 1 : -1;
            const candConf = _isInteger(cand.token.confirmedRevision) ? cand.token.confirmedRevision : -1;
            const prevConf = _isInteger(prev.token.confirmedRevision) ? prev.token.confirmedRevision : -1;
            if (candConf !== prevConf) return candConf > prevConf ? 1 : -1;
            return 0;
        }
        if (cand.token && !prev.token) return 1;
        if (!cand.token && prev.token) return -1;
        if (_isInteger(cand.serverRev) && _isInteger(prev.serverRev) && cand.serverRev !== prev.serverRev) {
            return cand.serverRev > prev.serverRev ? 1 : -1;
        }
        if (_isInteger(cand.serverRev) && !_isInteger(prev.serverRev)) return 1;
        if (!_isInteger(cand.serverRev) && _isInteger(prev.serverRev)) return -1;
        if (cand.isExplicit !== prev.isExplicit) return cand.isExplicit ? 1 : -1;
        return 0;
    }

    function _mergeMirroredSharedWriteMeta(existing: Snapshot | null, existingMeta: ParsedMeta | null, settings: Snapshot, meta: ParsedMeta | null, wroteKeys: ReadonlySet<string>, fullAccept: boolean): SharedWriteMeta | null {
        const rawIncomingMeta = settings && settings[_SHARED_WRITE_META_KEY];
        if (!meta || !rawIncomingMeta || typeof rawIncomingMeta !== 'object') {
            return existing && existing[_SHARED_WRITE_META_KEY] ? existing[_SHARED_WRITE_META_KEY] : null;
        }
        if (fullAccept && !existingMeta) {
            return JSON.parse(JSON.stringify(rawIncomingMeta));
        }
        const rawExistingMeta = (existing && existing[_SHARED_WRITE_META_KEY] && typeof existing[_SHARED_WRITE_META_KEY] === 'object')
            ? existing[_SHARED_WRITE_META_KEY]
            : null;
        const existingWriteId = existingMeta ? existingMeta.writeId : 0;
        const incomingWriteId = meta.writeId;
        const advanceEnvelope = !existingMeta || incomingWriteId >= existingWriteId;
        const nextKnownKeyWrites: KeyWrites = {};
        if (existingMeta) {
            for (const key of Object.keys(existingMeta.knownKeyWrites)) {
                nextKnownKeyWrites[key] = Object.assign({}, existingMeta.knownKeyWrites[key]);
            }
            if (!existingMeta.knownKeyWritesPresent && existingMeta.changedKeys.length > 0) {
                for (const key of existingMeta.changedKeys) {
                    if (key === 'independentAsrEnabled') continue;
                    if (!nextKnownKeyWrites[key]) {
                        nextKnownKeyWrites[key] = {
                            writeId: existingMeta.writeId,
                            writerId: existingMeta.writerId || ''
                        };
                    }
                }
            }
        }
        const nextServerKeyRevisions: Revisions = {};
        if (existingMeta) {
            for (const key of Object.keys(existingMeta.serverKeyRevisions)) {
                nextServerKeyRevisions[key] = existingMeta.serverKeyRevisions[key];
            }
        }
        for (const key of wroteKeys) {
            if (key !== 'independentAsrEnabled') {
                if (meta.knownKeyWrites && meta.knownKeyWrites[key]) {
                    nextKnownKeyWrites[key] = Object.assign({}, meta.knownKeyWrites[key]);
                } else if (meta.changedKeys.indexOf(key) !== -1) {
                    nextKnownKeyWrites[key] = {
                        writeId: meta.writeId,
                        writerId: meta.writerId || ''
                    };
                } else if (_isInteger(meta.serverRevision)
                    && meta.serverAuthoritativeKeys.indexOf(key) !== -1) {
                    delete nextKnownKeyWrites[key];
                }
            }
            if (meta.serverKeyRevisions && _isInteger(meta.serverKeyRevisions[key])) {
                nextServerKeyRevisions[key] = Math.max(
                    _isInteger(nextServerKeyRevisions[key]) ? nextServerKeyRevisions[key] : 0,
                    meta.serverKeyRevisions[key]
                );
            }
            if (_isInteger(meta.serverRevision) && meta.serverAuthoritativeKeys.indexOf(key) !== -1) {
                nextServerKeyRevisions[key] = Math.max(
                    _isInteger(nextServerKeyRevisions[key]) ? nextServerKeyRevisions[key] : 0,
                    meta.serverRevision
                );
            }
        }
        const nextChangedKeys = advanceEnvelope
            ? meta.changedKeys.filter((key) => wroteKeys.has(key))
            : (existingMeta ? existingMeta.changedKeys.filter((key) => !wroteKeys.has(key)) : []);
        const nextMeta: SharedWriteMeta = {
            writeId: Math.max(existingWriteId, incomingWriteId),
            writerId: advanceEnvelope ? (meta.writerId || '') : (existingMeta ? (existingMeta.writerId || '') : ''),
            changedKeys: nextChangedKeys,
            hydrated: (existingMeta ? existingMeta.hydrated === true : false)
                || (fullAccept && meta.hydrated === true)
                || (wroteKeys.has('independentAsrEnabled') && meta.hydrated === true)
                || (wroteKeys.has('voiceInputResourceOptimizationEnabled') && meta.hydrated === true),
            serverMerged: (existingMeta ? existingMeta.serverMerged === true : false)
                || (fullAccept && meta.serverMerged === true),
            asrAuthoritative: wroteKeys.has('independentAsrEnabled')
                ? meta.asrAuthoritative === true
                : (existingMeta ? existingMeta.asrAuthoritative === true : false),
            pendingRecovery: false,
            knownKeyWrites: nextKnownKeyWrites,
            serverKeyRevisions: nextServerKeyRevisions
        };
        const incomingAuthWrote = _isInteger(meta.serverRevision)
            ? meta.serverAuthoritativeKeys.filter((key) => wroteKeys.has(key))
            : [];
        const existingRev = existingMeta && _isInteger(existingMeta.serverRevision)
            ? existingMeta.serverRevision
            : null;
        const existingAuth = existingMeta && Array.isArray(existingMeta.serverAuthoritativeKeys)
            ? existingMeta.serverAuthoritativeKeys.filter((key) => !wroteKeys.has(key))
            : [];
        if (incomingAuthWrote.length > 0 && meta.serverRevision !== null
            && (existingRev === null || meta.serverRevision > existingRev)) {
            nextMeta.serverRevision = meta.serverRevision;
            nextMeta.serverAuthoritativeKeys = incomingAuthWrote;
        } else if (incomingAuthWrote.length > 0 && meta.serverRevision === existingRev) {
            nextMeta.serverRevision = existingRev;
            nextMeta.serverAuthoritativeKeys = Array.from(new Set(existingAuth.concat(incomingAuthWrote)));
        } else if (existingRev !== null && existingAuth.length > 0) {
            nextMeta.serverRevision = existingRev;
            nextMeta.serverAuthoritativeKeys = existingAuth;
        }
        if (wroteKeys.has('independentAsrEnabled')) {
            if (rawIncomingMeta.asrDecision) {
                nextMeta.asrDecision = Object.assign({}, rawIncomingMeta.asrDecision);
            }
        } else if (rawExistingMeta && rawExistingMeta.asrDecision) {
            nextMeta.asrDecision = Object.assign({}, rawExistingMeta.asrDecision);
        }
        if (wroteKeys.has('voiceInputResourceOptimizationEnabled')) {
            if (rawIncomingMeta.optimizationDecision) {
                nextMeta.optimizationDecision = Object.assign({}, rawIncomingMeta.optimizationDecision);
                nextMeta.optimizationDecisionPendingSync = rawIncomingMeta.optimizationDecisionPendingSync === true;
            }
        } else if (rawExistingMeta && rawExistingMeta.optimizationDecision) {
            nextMeta.optimizationDecision = Object.assign({}, rawExistingMeta.optimizationDecision);
            nextMeta.optimizationDecisionPendingSync = rawExistingMeta.optimizationDecisionPendingSync === true;
        }
        return nextMeta;
    }

    function _mirrorBusSnapshotToIsolatedStorage(settings: Snapshot, incoming: Snapshot, meta: ParsedMeta | null) {
        if (typeof localStorage === 'undefined' || !localStorage
            || typeof localStorage.getItem !== 'function'
            || typeof localStorage.setItem !== 'function') {
            return;
        }
        try {
            const existingRaw = localStorage.getItem('project_neko_settings');
            const existing: Snapshot | null = existingRaw ? JSON.parse(existingRaw) : null;
            const existingMeta = _readSharedWriteMeta(existing);
            if (existingMeta && !meta) {
                // 不允许无元数据的旧快照覆写带版本元数据的 localStorage。
                return;
            }
            const merged: Snapshot = existing && typeof existing === 'object'
                ? Object.assign({}, existing)
                : {};
            const candidateKeys = _SHARED_SETTINGS_KEYS.slice();
            if (candidateKeys.indexOf('userLanguage') === -1) {
                candidateKeys.push('userLanguage');
            }
            const wroteKeys = new Set<string>();
            for (const key of candidateKeys) {
                if (!Object.prototype.hasOwnProperty.call(incoming, key)) continue;
                const incomingVal = incoming[key];
                const hasExistingKey = !!existing && Object.prototype.hasOwnProperty.call(existing, key);
                let shouldWrite = false;
                if (!existing) {
                    shouldWrite = true;
                } else if (!existingMeta) {
                    shouldWrite = !hasExistingKey || existing[key] !== incomingVal || !!meta;
                } else if (meta) {
                    const candProv = _extractSharedKeyProvenance(meta, key);
                    const prevProv = _extractSharedKeyProvenance(existingMeta, key);
                    const sameTokenAlreadyStored = !!(
                        hasExistingKey
                        && existing[key] === incomingVal
                        && candProv.token
                        && prevProv.token
                        && _sharedWriteTokensEqual(candProv.token, prevProv.token)
                        && (
                            !_isInteger(candProv.token.confirmedRevision)
                            || (
                                _isInteger(prevProv.token.confirmedRevision)
                                && prevProv.token.confirmedRevision >= candProv.token.confirmedRevision
                            )
                        )
                        && (
                            !_isInteger(candProv.serverRev)
                            || (
                                _isInteger(prevProv.serverRev)
                                && prevProv.serverRev >= candProv.serverRev
                            )
                        )
                    );
                    const cmp = _compareSharedKeyProvenance(key, meta, existingMeta);
                    if (sameTokenAlreadyStored || cmp < 0) {
                        // 严禁把共享或隔离 localStorage 中更新版本的键倒滚为旧值，也不对已落盘的同源版本重复回写。
                        shouldWrite = false;
                    } else if (cmp > 0) {
                        shouldWrite = true;
                    } else {
                        const sameWriterAlreadyAtOrAhead = !!(
                            meta.writerId
                            && existingMeta.writerId === meta.writerId
                            && existingMeta.writeId >= meta.writeId
                        );
                        if (!hasExistingKey) {
                            shouldWrite = true;
                        } else if (sameWriterAlreadyAtOrAhead) {
                            shouldWrite = false;
                        } else if (existing[key] !== incomingVal) {
                            const incomingHydratesBoot = existingMeta.serverMerged === false && meta.serverMerged === true;
                            const incomingRevertsHydrated = existingMeta.serverMerged === true && meta.serverMerged === false;
                            shouldWrite = !incomingRevertsHydrated && (incomingHydratesBoot || meta.writeId > existingMeta.writeId);
                        }
                    }
                }
                if (shouldWrite) {
                    merged[key] = incomingVal;
                    wroteKeys.add(key);
                }
            }
            if (wroteKeys.size === 0) return;
            const nextMeta = _mergeMirroredSharedWriteMeta(
                existing,
                existingMeta,
                settings,
                meta,
                wroteKeys,
                incoming === settings
            );
            if (nextMeta) {
                merged[_SHARED_WRITE_META_KEY] = nextMeta;
            }
            localStorage.setItem('project_neko_settings', JSON.stringify(merged));
        } catch (_) { }
    }

    function _isSharedKeyPendingInStore(store: SettingsStore | null, sharedKey: string) {
        if (!store || typeof store.isPending !== 'function') return false;
        if (store.isPending(sharedKey)) return true;
        if (sharedKey === 'focusModeEnabled' && store.isPending('allowInterrupt')) return true;
        if (sharedKey === 'proactiveVisionEnabled' && store.isPending('privacyMode')) return true;
        return false;
    }

    function _sharedKeysForStoreKey(storeKey: string | null | undefined) {
        if (storeKey === 'allowInterrupt') return ['focusModeEnabled'];
        if (storeKey === 'privacyMode') return ['proactiveVisionEnabled'];
        if (typeof storeKey === 'string' && storeKey) return [storeKey];
        return [];
    }

    function _replaySettledPendingSharedSnapshots(settledDetail: StoreChange | null) {
        if (_deferredPendingReplaying || _deferredPendingSharedSnapshots.size === 0) return;
        const store = _settingsStore();
        // 本窗写入以 ok: true 落定时，丢弃排队中的无元数据旧快照，防止无版本旧包盲覆写刚成功的本窗写入。
        if (settledDetail && settledDetail.external !== true && settledDetail.ok === true) {
            const settledSharedKeys = _sharedKeysForStoreKey(settledDetail.key);
            for (const sharedKey of settledSharedKeys) {
                const entry = _deferredPendingSharedSnapshots.get(sharedKey);
                if (entry && !entry.meta && !_isSharedKeyPendingInStore(store, sharedKey)) {
                    _deferredPendingSharedSnapshots.delete(sharedKey);
                }
            }
        }
        const readyByGroup = new Map<string, ReplayGroup>();
        for (const [sharedKey, entry] of Array.from(_deferredPendingSharedSnapshots.entries())) {
            if (_isSharedKeyPendingInStore(store, sharedKey)) continue;
            _deferredPendingSharedSnapshots.delete(sharedKey);
            const groupKey = `${entry.fromBus ? '1' : '0'}:${entry.raw}`;
            let group = readyByGroup.get(groupKey);
            if (!group) {
                group = { raw: entry.raw, fromBus: entry.fromBus, keys: new Set<string>() };
                readyByGroup.set(groupKey, group);
            }
            group.keys.add(sharedKey);
        }
        if (readyByGroup.size === 0) return;
        _deferredPendingReplaying = true;
        try {
            for (const group of readyByGroup.values()) {
                _handleIncomingSharedSettingsEvent({
                    key: 'project_neko_settings',
                    newValue: group.raw,
                    _fromCrossWindowBus: group.fromBus,
                    _isDeferredReplay: true,
                    _deferredReplayKeys: group.keys
                });
            }
        } finally {
            _deferredPendingReplaying = false;
        }
    }

    function _ensureDeferredPendingWatcher() {
        const store = _settingsStore();
        if (store && typeof store.subscribe === 'function') {
            if (_boundDeferredPendingStore !== store) {
                if (typeof _deferredPendingStoreUnsub === 'function') {
                    try { _deferredPendingStoreUnsub(); } catch (_) { }
                    _deferredPendingStoreUnsub = null;
                }
                _boundDeferredPendingStore = store;
                _deferredPendingStoreUnsub = store.subscribe(function (detail) {
                    if (detail && detail.external === true) return;
                    _replaySettledPendingSharedSnapshots(detail);
                });
            }
            return;
        }
        if (!_deferredPendingEventBound && typeof window.addEventListener === 'function') {
            _deferredPendingEventBound = true;
            window.addEventListener('neko:settings-changed', function (event) {
                const evt = event as CustomEvent<StoreChange>;
                if (evt && evt.detail && evt.detail.external === true) return;
                _replaySettledPendingSharedSnapshots(evt && evt.detail ? evt.detail : null);
            });
        }
    }

    function _deferPendingSharedSnapshot(sharedKey: string, settingsSnapshot: Snapshot, fromCrossWindowBus: boolean, parsedMeta?: ParsedMeta | null) {
        if (!sharedKey || !settingsSnapshot || typeof settingsSnapshot !== 'object') return;
        try {
            const candidateMeta = parsedMeta !== undefined ? parsedMeta : _readSharedWriteMeta(settingsSnapshot);
            const existingEntry = _deferredPendingSharedSnapshots.get(sharedKey);
            if (existingEntry) {
                const cmp = _compareSharedKeyProvenance(sharedKey, candidateMeta, existingEntry.meta);
                if (cmp < 0 || (cmp === 0 && candidateMeta && existingEntry.meta)) {
                    return;
                }
            }
            _deferredPendingSharedSnapshots.set(sharedKey, {
                raw: JSON.stringify(settingsSnapshot),
                fromBus: Boolean(fromCrossWindowBus),
                meta: candidateMeta || null
            });
            _ensureDeferredPendingWatcher();
        } catch (_) { }
    }

    function _handleSettingsSyncBusMessage(envelope: SyncEnvelope) {
        const payload = envelope && envelope.payload;
        if (!payload || typeof payload !== 'object' || payload.kind !== _SETTINGS_SYNC_BUS_KIND) {
            return;
        }
        const snapshot = payload.snapshot;
        if (!snapshot || typeof snapshot !== 'object') return;
        try {
            _handleIncomingSharedSettingsEvent({
                key: 'project_neko_settings',
                newValue: JSON.stringify(snapshot),
                _fromCrossWindowBus: true
            });
        } catch (_) { }
    }

    function _ensureSettingsSyncBus(explicitBus?: SettingsBus): SettingsBus | null {
        const candidate = explicitBus || (
            window.nekoCrossWindowBus && typeof window.nekoCrossWindowBus.subscribe === 'function'
                ? window.nekoCrossWindowBus
                : null
        );
        if (!candidate) {
            if (
                !_settingsSyncBusDomReadyBound
                && typeof document !== 'undefined'
                && document
                && document.readyState === 'loading'
                && typeof document.addEventListener === 'function'
            ) {
                _settingsSyncBusDomReadyBound = true;
                document.addEventListener('DOMContentLoaded', function () {
                    _ensureSettingsSyncBus();
                }, { once: true });
            }
            return null;
        }
        if (candidate === _boundSettingsSyncBus) {
            return _boundSettingsSyncBus;
        }
        if (typeof _unsubscribeSettingsSyncBus === 'function') {
            try { _unsubscribeSettingsSyncBus(); } catch (_) { }
            _unsubscribeSettingsSyncBus = null;
        }
        try {
            _unsubscribeSettingsSyncBus = candidate.subscribe(
                _SETTINGS_SYNC_BUS_TOPIC,
                _handleSettingsSyncBusMessage
            );
            _boundSettingsSyncBus = candidate;
        } catch (_) {
            _boundSettingsSyncBus = null;
            _unsubscribeSettingsSyncBus = null;
        }
        return _boundSettingsSyncBus;
    }

    /**
     * Read the write metadata of an incoming shared snapshot. Returns null for
     * payloads that carry none — a window still running the previous build —
     * so those keep falling back to the legacy value-difference detection.
     */
    function _readSharedWriteMeta(settings: Snapshot | null): ParsedMeta | null {
        const meta = settings ? settings[_SHARED_WRITE_META_KEY] : null;
        if (!meta || typeof meta !== 'object') return null;
        if (!_isValidAsrWriteId(meta.writeId)) return null;
        const knownKeyWrites: KeyWrites = {};
        const serverKeyRevisions: Revisions = {};
        const rawKnownKeyWrites = meta.knownKeyWrites;
        const knownKeyWritesPresent = !!rawKnownKeyWrites
            && typeof rawKnownKeyWrites === 'object';
        if (knownKeyWritesPresent) {
            for (const key of Object.keys(rawKnownKeyWrites)) {
                const token = rawKnownKeyWrites[key];
                if (!token || typeof token !== 'object') continue;
                if (!_isValidAsrWriteId(token.writeId)) continue;
                knownKeyWrites[key] = {
                    writeId: token.writeId,
                    writerId: typeof token.writerId === 'string'
                        ? token.writerId
                        : ''
                };
                if (_isInteger(token.confirmedRevision)
                    && token.confirmedRevision >= 0) {
                    knownKeyWrites[key].confirmedRevision =
                        token.confirmedRevision;
                }
            }
        }
        const rawServerKeyRevisions = meta.serverKeyRevisions;
        if (rawServerKeyRevisions
            && typeof rawServerKeyRevisions === 'object') {
            for (const key of Object.keys(rawServerKeyRevisions)) {
                const revision = rawServerKeyRevisions[key];
                if (_SHARED_SETTINGS_KEYS.indexOf(key) !== -1
                    && _isInteger(revision)
                    && revision >= 0) {
                    serverKeyRevisions[key] = revision;
                }
            }
        }
        const serverRevision = _isInteger(meta.serverRevision)
            && meta.serverRevision >= 0
            ? meta.serverRevision
            : null;
        const serverAuthoritativeKeys =
            Array.isArray(meta.serverAuthoritativeKeys)
                ? meta.serverAuthoritativeKeys.filter(
                    (key) => _SHARED_SETTINGS_KEYS.indexOf(key) !== -1
                )
                : [];
        if (serverRevision !== null) {
            for (const key of serverAuthoritativeKeys) {
                serverKeyRevisions[key] = Math.max(
                    _isInteger(serverKeyRevisions[key])
                        ? serverKeyRevisions[key]
                        : 0,
                    serverRevision
                );
                // Upgrade snapshots written by the previous implementation:
                // it stamped the merge envelope itself as field provenance.
                const token = knownKeyWrites[key];
                if (token
                    && token.writeId === meta.writeId
                    && token.writerId === (
                        typeof meta.writerId === 'string' ? meta.writerId : ''
                    )
                    && token.confirmedRevision === serverRevision) {
                    delete knownKeyWrites[key];
                }
            }
        }
        return {
            writeId: meta.writeId,
            // Absent on snapshots written by the previous build: '' sorts below
            // every live writer id, so an untagged concurrent write never
            // outranks this window's own explicit choice.
            writerId: typeof meta.writerId === 'string' ? meta.writerId : '',
            changedKeys: Array.isArray(meta.changedKeys) ? meta.changedKeys : [],
            hydrated: meta.hydrated === true,
            hydratedPresent: typeof meta.hydrated === 'boolean',
            serverMerged: typeof meta.serverMerged === 'boolean' ? meta.serverMerged : null,
            // Absent on snapshots written by the previous build: default false
            // (fail closed). Such a writer's non-explicit ASR value is simply
            // not adopted by an already-hydrated receiver; a GENUINE toggle
            // from that build still carries independentAsrEnabled in
            // changedKeys and keeps flowing through asrChangedByOtherWindow.
            asrAuthoritative: meta.asrAuthoritative === true,
            pendingRecovery: meta.pendingRecovery === true,
            serverRevision,
            serverAuthoritativeKeys,
            knownKeyWrites,
            knownKeyWritesPresent,
            serverKeyRevisions,
            // Absent on previous-build snapshots and on writers with no
            // matching decision: null routes the comparison back to
            // (writeId, writerId), i.e. today's behaviour.
            asrDecision: (meta.asrDecision
                && _isValidAsrWriteId(
                    meta.asrDecision.writeId,
                    Number.isInteger(meta.serverRevision)
                ))
                ? {
                    writeId: meta.asrDecision.writeId,
                    writerId: typeof meta.asrDecision.writerId === 'string'
                        ? meta.asrDecision.writerId
                        : '',
                    value: meta.asrDecision.value
                }
                : null,
            optimizationDecision: (meta.optimizationDecision
                && _isValidAsrWriteId(
                    meta.optimizationDecision.writeId,
                    Number.isInteger(meta.serverRevision)
                ))
                ? {
                    writeId: meta.optimizationDecision.writeId,
                    writerId: typeof meta.optimizationDecision.writerId === 'string'
                        ? meta.optimizationDecision.writerId
                        : '',
                    value: meta.optimizationDecision.value
                }
                : null,
            // Snapshots from the previous PR head already carry the decision
            // tuple but not this bit. Treat those as pending so an interrupted
            // POST cannot be forgotten during rollout.
            optimizationDecisionPendingSync: !!meta.optimizationDecision
                && meta.optimizationDecisionPendingSync !== false
        };
    }

    /**
     * Build the POST body for a sync that runs before any server merge landed
     * (GET still in flight, or it failed and none ever will): only the keys the
     * user explicitly changed are authoritative, every other local value is a
     * pre-merge boot value that must not overwrite the server copy. Safe
     * because the backend MERGES
     * partial payloads instead of replacing the entry wholesale — see
     * utils/preferences.py save_global_conversation_settings, which copies the
     * existing global entry and applies `global_pref.update(filtered_settings)`
     * (fields absent from the request keep their persisted values), and
     * validates per field, so omitted keys are simply left alone.
     */
    function _pickDirtySettings(settings: Snapshot) {
        const partial: Snapshot = {};
        _pendingSettingsKeys.forEach((key) => {
            if (Object.prototype.hasOwnProperty.call(settings, key)) {
                partial[key] = settings[key];
            }
        });
        return partial;
    }

    function _clearAcknowledgedPendingSettings(payload: Snapshot) {
        const current = getConversationSettings();
        for (const key of Object.keys(payload)) {
            // A later local edit may have happened while this POST was in
            // flight. Clear only keys whose current value is still exactly the
            // value the server just acknowledged.
            if (Object.prototype.hasOwnProperty.call(current, key)
                && current[key] === payload[key]) {
                _pendingSettingsKeys.delete(key);
            }
        }
    }

    function _settingsChangedSince(snapshot: Snapshot, mutationVersion: number) {
        const changedKeys = new Set<string>();
        const current = getConversationSettings();
        const keys = new Set(Object.keys(snapshot).concat(Object.keys(current)));
        keys.forEach((key) => {
            const before = Object.prototype.hasOwnProperty.call(snapshot, key)
                ? snapshot[key]
                : undefined;
            const now = Object.prototype.hasOwnProperty.call(current, key)
                ? current[key]
                : undefined;
            if (before !== now
                || (_crossWindowKeyMutationVersions[key] || 0) > mutationVersion) {
                changedKeys.add(key);
            }
        });
        return changedKeys;
    }

    function _etagKeyMutationVersionsSnapshot() {
        const snapshot: Revisions = {};
        _SHARED_SETTINGS_KEYS.forEach((key) => {
            snapshot[key] =
                _conversationSettingsEtagKeyMutationVersions[key] || 0;
        });
        return snapshot;
    }

    function _crossWindowSettingsNewerThanEtag(etagKeyMutationVersions: Revisions) {
        const changedKeys = new Set<string>();
        _SHARED_SETTINGS_KEYS.forEach((key) => {
            if ((_crossWindowKeyMutationVersions[key] || 0)
                > (etagKeyMutationVersions[key] || 0)) {
                changedKeys.add(key);
            }
        });
        return changedKeys;
    }

    // Whether this window's value for `key` is a write the server confirmed
    // at a revision older than a server snapshot that now holds a different
    // value: the server changed the key after that write, so the snapshot's
    // value is the newer one. Used by the 412 merge so a value received from
    // another window does not overwrite a newer server value on retry. A
    // write without a confirmed revision (unconfirmed, or this window's own
    // edit) cannot be ordered against the server and is left to the caller.
    function _confirmedValueSupersededOnServer(key: string, serverSettings: Snapshot | null | undefined, serverRevision: number | null | undefined) {
        if (key === 'independentAsrEnabled') return false;
        if (!serverSettings || typeof serverSettings !== 'object'
            || !_isInteger(serverRevision)) return false;
        if (!Object.prototype.hasOwnProperty.call(serverSettings, key)) return false;
        const token = _knownSharedKeyWrites[key];
        if (!token || !_isInteger(token.confirmedRevision)) return false;
        // A delayed 412 can be older than a server value this window has
        // since taken from a server merge; only a snapshot newer than both
        // may replace the current value.
        const localServerRevision = _knownServerKeyRevisions[key];
        const floor = _isInteger(localServerRevision)
            ? Math.max(token.confirmedRevision, localServerRevision)
            : token.confirmedRevision;
        return serverRevision > floor
            && serverSettings[key] !== getConversationSettings()[key];
    }

    function _hasUnreconciledCrossWindowMutations() {
        for (const key of _SHARED_SETTINGS_KEYS) {
            if ((_crossWindowKeyMutationVersions[key] || 0)
                > (_conversationSettingsEtagKeyMutationVersions[key] || 0)) {
                return true;
            }
        }
        return false;
    }

    function _markReconciledConversationSettingsRevision(revision: number | null | undefined) {
        if (!_isInteger(revision)) return;
        if (
            !_isInteger(_reconciledConversationSettingsRevision)
            || revision > _reconciledConversationSettingsRevision
        ) {
            _reconciledConversationSettingsRevision = revision;
        }
    }

    function _markEtagConfirmedSharedSettings(
        settingsAtSend: Snapshot,
        serverSettings: Snapshot | null | undefined,
        mutationVersionAtSend: number
    ) {
        if (!serverSettings || typeof serverSettings !== 'object') return;
        _SHARED_SETTINGS_KEYS.forEach((key) => {
            if (!Object.prototype.hasOwnProperty.call(serverSettings, key)) return;
            if (!Object.prototype.hasOwnProperty.call(settingsAtSend, key)
                || settingsAtSend[key] !== serverSettings[key]) return;
            _conversationSettingsEtagKeyMutationVersions[key] =
                mutationVersionAtSend;
        });
    }

    function _noteCrossWindowMutations(settings: Snapshot, explicitKeys: string[] | null) {
        _SHARED_SETTINGS_KEYS.forEach((key) => {
            if (!Object.prototype.hasOwnProperty.call(settings, key)) return;
            // Metadata declares user intent per key, including a same-value
            // choice made while a request is in flight. Server-merge broadcasts
            // carry an empty list; metadata-less previous-build writers retain
            // their value-change fallback.
            if (explicitKeys) {
                if (explicitKeys.indexOf(key) === -1) return;
            } else if (S[key] === settings[key]) {
                return;
            }
            _crossWindowMutationVersion += 1;
            _crossWindowKeyMutationVersions[key] = _crossWindowMutationVersion;
        });
    }

    // Preserve existing scheduling behavior except for the keys in _NON_SCHEDULING_SHARED_KEYS (prompt-only and
    // purely visual preferences). A new shared key that never affects scheduling must be added to that list too.
    function hasSharedSchedulingChanges(settings: Snapshot) {
        return !!settings && _SHARED_SETTINGS_KEYS.some((key) =>
            _NON_SCHEDULING_SHARED_KEYS.indexOf(key) === -1
            && Object.prototype.hasOwnProperty.call(settings, key)
            && S[key] !== settings[key]);
    }

    let _activeSubtitleSyncContext: SubtitleSyncOptions | null = null;

    function _buildSubtitleSyncContextForIncomingEvent(incoming: Snapshot, meta: ParsedMeta | null, event: SettingsEvent) {
        const fromBus = !!(event && event._fromCrossWindowBus);
        const syncWriteTokens: KeyWrites = {};
        const serverAuthoritativeKeys: string[] = [];
        if (meta) {
            for (const key of ['subtitleEnabled', 'userLanguage']) {
                if (!Object.prototype.hasOwnProperty.call(incoming, key)) continue;
                const prov = _extractSharedKeyProvenance(meta, key);
                if (prov.isServerAuth) {
                    serverAuthoritativeKeys.push(key);
                } else if (prov.token) {
                    syncWriteTokens[key] = {
                        writeId: prov.token.writeId,
                        writerId: prov.token.writerId || ''
                    };
                }
            }
        }
        return {
            persist: fromBus,
            serverAuthoritative: false,
            serverAuthoritativeKeys,
            syncWriteTokens
        };
    }

    function applySharedRuntimeSettings(settings: Snapshot) {
        if (!settings || typeof settings !== 'object') return false;
        let changed = false;
        const changedKeys: string[] = [];
        _SHARED_SETTINGS_KEYS.forEach((key) => {
            if (!Object.prototype.hasOwnProperty.call(settings, key)) return;
            if (S[key] !== settings[key]) {
                S[key] = settings[key];
                changed = true;
                changedKeys.push(key);
            }
            // saveSettings() prefers several window.* mirrors over S. Keep every
            // mirror already present on this window aligned with the accepted
            // shared value so a later save cannot roll the merge back.
            if (Object.prototype.hasOwnProperty.call(window, key)) {
                window[key] = S[key];
            }
        });
        if (Object.prototype.hasOwnProperty.call(settings, 'noiseReductionEnabled')) {
            try {
                localStorage.setItem(
                    'neko_noise_reduction',
                    S.noiseReductionEnabled ? '1' : '0'
                );
            } catch (_) { }
        }
        if (
            Object.prototype.hasOwnProperty.call(settings, 'userLanguage') &&
            S.userLanguage !== settings.userLanguage
        ) {
            S.userLanguage = settings.userLanguage;
            changed = true;
            if (changedKeys.indexOf('userLanguage') === -1) {
                changedKeys.push('userLanguage');
            }
        }
        if (changed && S.renderQuality) {
            window.cursorFollowPerformanceLevel = U.mapRenderQualityToFollowPerf(S.renderQuality);
        }
        const subtitlePatch: SubtitlePatch = {};
        if (Object.prototype.hasOwnProperty.call(settings, 'subtitleEnabled')
            && typeof settings.subtitleEnabled === 'boolean') {
            subtitlePatch.subtitleEnabled = S.subtitleEnabled;
        }
        if (Object.prototype.hasOwnProperty.call(settings, 'userLanguage')
            && settings.userLanguage !== undefined) {
            subtitlePatch.userLanguage = S.userLanguage;
        }
        if (
            Object.keys(subtitlePatch).length > 0
            && window.nekoSubtitleShared
            && typeof window.nekoSubtitleShared.updateSettings === 'function'
        ) {
            try {
                const subtitleSyncOptions: SubtitleSyncOptions = { source: 'app-settings-sync' };
                if (_activeSubtitleSyncContext) {
                    if (typeof _activeSubtitleSyncContext.persist === 'boolean') {
                        subtitleSyncOptions.persist = _activeSubtitleSyncContext.persist;
                    }
                    if (_activeSubtitleSyncContext.serverAuthoritative === true) {
                        subtitleSyncOptions.serverAuthoritative = true;
                    }
                    if (Array.isArray(_activeSubtitleSyncContext.serverAuthoritativeKeys)
                        && _activeSubtitleSyncContext.serverAuthoritativeKeys.length > 0) {
                        subtitleSyncOptions.serverAuthoritativeKeys = _activeSubtitleSyncContext.serverAuthoritativeKeys;
                    }
                    if (_activeSubtitleSyncContext.syncWriteTokens) {
                        subtitleSyncOptions.syncWriteTokens = _activeSubtitleSyncContext.syncWriteTokens;
                    }
                }
                window.nekoSubtitleShared.updateSettings(subtitlePatch, subtitleSyncOptions);
            } catch (_) { }
        }
        _seedSubtitleKnownWriteTokens();
        syncActivityContextPromptSetting();
        _notifyChatTypingEffectIfChanged();
        if (changedKeys.length > 0) {
            const store = _settingsStore();
            if (store && typeof store.notifyExternalChange === 'function') {
                for (const key of changedKeys) {
                    const notifyKey = key === 'focusModeEnabled' ? 'allowInterrupt' : key;
                    try { store.notifyExternalChange(notifyKey); } catch (_) { }
                    if (key === 'proactiveVisionEnabled') {
                        try { store.notifyExternalChange('privacyMode'); } catch (_) { }
                    }
                }
            }
        }
        return changed;
    }

    function syncActivityContextPromptSetting() {
        if (window.appContextPrompt && typeof window.appContextPrompt.syncSetting === 'function') {
            window.appContextPrompt.syncSetting();
        }
    }

    function isManualScreenShareActive() {
        return window.nekoReadSessionScreenSharing?.() ?? false;
    }

    // Whether a server-merge snapshot's value for `key` (the key is in
    // meta.serverAuthoritativeKeys and meta.serverRevision is set) is older
    // than what this window already holds: an older server revision, an
    // explicit local write the server has not confirmed yet, or one it
    // confirmed at a later revision. The storage listener drops such values;
    // sharedSwitchRevokedElsewhere uses the same rule.
    function _serverSnapshotIsOlderForKey(meta: ParsedMeta, key: string) {
        if (meta.serverRevision === null) return false;
        const localToken = _knownSharedKeyWrites[key];
        const mergeToken = meta.knownKeyWrites[key];
        let confirmedRevision = localToken
            && _isInteger(localToken.confirmedRevision)
            ? localToken.confirmedRevision
            : null;
        if (_sharedWriteTokensEqual(localToken, mergeToken)
            && _isInteger(mergeToken.confirmedRevision)) {
            confirmedRevision = Math.max(
                _isInteger(confirmedRevision) ? confirmedRevision : 0,
                mergeToken.confirmedRevision
            );
        }
        const localServerRevision = _knownServerKeyRevisions[key];
        return !!((_isInteger(_conversationSettingsRevision)
                && meta.serverRevision < _conversationSettingsRevision)
            || (localToken && !_isInteger(confirmedRevision))
            || (_isInteger(confirmedRevision)
                && meta.serverRevision < confirmedRevision)
            || (_isInteger(localServerRevision)
                && meta.serverRevision < localServerRevision));
    }

    // Another window may have turned a shared switch off (for screen consent:
    // turned privacy mode on) before its storage event reached this window.
    // Returns that write's token, or null.
    // Read-only. Only a revocation carrying the key's own write token counts
    // (the explicit write, or the knownKeyWrites token that window's later
    // unrelated saves keep carrying) and only when it is newer than what this
    // window already holds -- the storage listener's per-key write-token
    // comparison and its server-floor check. The listener's pending-key and
    // server-merge revision rules are not repeated: in those races this may
    // revoke where the listener would keep a pending value for a moment, and
    // the revoking window's own event, arriving next, settles the same way.
    // An incidental stale "false" another window copied along in an
    // unrelated save is not a choice and is ignored.
    function _unseenSharedRevocationToken(key: string) {
        let stored: Snapshot | null = null;
        try {
            const raw = localStorage.getItem('project_neko_settings');
            stored = raw ? JSON.parse(raw) : null;
        } catch (_) {
            return null;
        }
        if (!stored || stored[key] !== false) return null;
        const meta = _readSharedWriteMeta(stored);
        if (!meta || meta.writerId === _SHARED_WRITER_ID) return null;
        const token = meta.changedKeys.indexOf(key) !== -1
            ? meta
            : meta.knownKeyWrites[key];
        if (!_sharedWriteTokenOutranks(token, _knownSharedKeyWrites[key])) return null;
        // Same server-floor check as the listener: a write the server has
        // since superseded is not a pending revocation.
        if (_keyTokenPredatesServerFloor(
            key,
            meta.knownKeyWrites[key]
        )) return null;
        return token;
    }

    function _unseenVisionRevocationToken() {
        return _unseenSharedRevocationToken('proactiveVisionEnabled');
    }

    // Whether another window turned this shared boolean setting off and this
    // window has not received that write yet: an explicit write carrying the
    // key's newer write token, or a server value another window merged (the
    // key is server-authoritative in that snapshot and not older than what
    // this window holds, the storage listener's rule). A stale "false" copied
    // along in an unrelated save is neither and does not count.
    function sharedSwitchRevokedElsewhere(key: string) {
        if (_SHARED_SETTINGS_KEYS.indexOf(key) === -1) return false;
        if (_unseenSharedRevocationToken(key)) return true;
        let stored: Snapshot | null = null;
        try {
            const raw = localStorage.getItem('project_neko_settings');
            stored = raw ? JSON.parse(raw) : null;
        } catch (_) {
            return false;
        }
        if (!stored || stored[key] !== false) return false;
        const meta = _readSharedWriteMeta(stored);
        if (!meta || meta.writerId === _SHARED_WRITER_ID) return false;
        if (!_isInteger(meta.serverRevision)
            || meta.serverAuthoritativeKeys.indexOf(key) === -1) return false;
        return !_serverSnapshotIsOlderForKey(meta, key);
    }

    // Live screen consent this window reports to the backend and acts on
    // (settings save, cross-window sync, WebSocket reconnect): this window's
    // value, overridden by an unseen revocation from another window. A failed
    // local save does not change it: this window's own value is used. (If that
    // save failed AND another window's newer revocation is stored, this
    // reports "not allowed" even for a fresh local enable: the safe side.)
    function visionConsentForBackend() {
        if (S.proactiveVisionEnabled !== true) return S.proactiveVisionEnabled;
        return !_unseenVisionRevocationToken();
    }

    // Saving this window's stale "allowed" copy would overwrite an unseen
    // revocation in localStorage and the server body. Adopt it first, the way
    // the storage listener will once the event arrives. A value this window
    // changed since its last sync is newer intent and stays.
    function _adoptUnseenVisionRevocation(value: boolean) {
        const key = 'proactiveVisionEnabled';
        if (value !== true) return value;
        if (_settingsBaseline
            && Object.prototype.hasOwnProperty.call(_settingsBaseline, key)
            && _settingsBaseline[key] !== value) return value;
        const token = _unseenVisionRevocationToken();
        if (!token) return value;
        _rememberSharedKeyWrites([key], token);
        // Record it as a cross-window change, as the listener does, so a 412
        // conflict merge keeps it instead of restoring the server's older
        // "allowed" (see preservedKeys in syncSettingsToServer).
        _noteCrossWindowMutations({ [key]: false }, [key]);
        // Even when this window toggled the key before (it stays in the dirty
        // set), the adopted value is another window's choice: roll the
        // baseline so this save and the next do not claim it as this
        // window's explicit write with a fresh write id.
        if (_settingsBaseline) {
            _settingsBaseline[key] = false;
        }
        return false;
    }

    // Privacy mode, Proactive Chat and its Screen Share option together
    // decide whether the voice-call heartbeat may look at the screen. Run
    // after every save and every cross-window sync, like the privacy check.
    function syncSpeechVisionWithSwitches() {
        try {
            if (typeof window.syncProactiveVisionDuringSpeech === 'function') {
                window.syncProactiveVisionDuringSpeech();
            }
        } catch (error) {
            console.warn('[app-settings] 同步语音主动视觉失败:', error);
        }
    }

    function stopVisionAfterPrivacyEnabled() {
        const consent = visionConsentForBackend();
        // Screenshots taken before a revocation must not ride a later request,
        // even if consent is re-enabled before that request is sent.
        if (window.appProactive && typeof window.appProactive.noteProactiveVisionConsent === 'function') {
            window.appProactive.noteProactiveVisionConsent(consent);
        }
        // Notify live work before the queued settings POST reaches disk. Reconnect
        // repeats this snapshot; enabling still needs persisted backend consent.
        if (window.appWebSocket && typeof window.appWebSocket.syncProactiveVisionConsent === 'function') {
            window.appWebSocket.syncProactiveVisionConsent(consent);
        }
        if (consent !== false) return;

        try {
            if (typeof window.stopProactiveVisionDuringSpeech === 'function') {
                window.stopProactiveVisionDuringSpeech();
            }
        } catch (error) {
            console.warn('[app-settings] 停止语音主动视觉失败:', error);
        }

        // 隐私模式不关手动分享：进行中的手动启动（授权对话框还开着、按钮还
        // 不是 active）也算手动分享，不能在这里把它的流停掉。
        if (isManualScreenShareActive()) return;
        if (typeof window.isScreenSharingStartPending === 'function'
            && window.isScreenSharingStartPending()) return;

        try {
            // 这里停的是主动视觉的发送，不是收尾，不取消任何分享启动。
            if (typeof window.stopScreening === 'function') {
                window.stopScreening();
            }
        } catch (error) {
            console.warn('[app-settings] 停止屏幕发送循环失败:', error);
        }

        try {
            if (S.screenCaptureStream && typeof S.screenCaptureStream.getTracks === 'function') {
                S.screenCaptureStream.getTracks().forEach((track) => {
                    try { track.stop(); } catch (_) { }
                });
            }
        } catch (error) {
            console.warn('[app-settings] 释放隐私模式屏幕流失败:', error);
        } finally {
            S.screenCaptureStream = null;
            S.screenCaptureStreamLastUsed = null;
            if (S.screenCaptureStreamIdleTimer) {
                clearTimeout(S.screenCaptureStreamIdleTimer);
                S.screenCaptureStreamIdleTimer = null;
            }
        }
    }

    /**
     * 从服务器加载对话设置（异步）
     * 成功时返回设置对象，失败时返回 null
     */
    async function loadSettingsFromServer(options?: { bounded?: boolean }): Promise<ServerSnapshot | null> {
        const bounded = !!(options && options.bounded);
        try {
            let response: Response;
            let data: SettingsResponse;
            if (bounded) {
                const res = await _fetchConversationSettingsJsonWithTimeout(
                    '/api/config/conversation-settings',
                    {
                        method: 'GET',
                        headers: { 'Content-Type': 'application/json' }
                    }
                );
                response = res.response;
                data = res.data;
                if (!response.ok) return null;
            } else {
                response = await fetch('/api/config/conversation-settings', {
                    method: 'GET',
                    headers: { 'Content-Type': 'application/json' }
                });
                if (!response.ok) return null;
                data = await response.json();
            }
            if (!data || !data.success) return null;
            const hasSettings = data.settings && Object.keys(data.settings).length > 0;
            const telemetryBranch = (typeof data.telemetryBranch === 'string' && data.telemetryBranch) || null;
            const etag = _responseEtag(response);
            if (!hasSettings && !telemetryBranch && !etag) return null;
            return {
                settings: hasSettings ? data.settings : null,
                telemetryBranch,
                etag,
                revision: _isInteger(data.revision) ? data.revision : null,
                decisions: data.decisions || null,
                reset: data.reset === true
            };
        } catch (e) {
            console.warn('[app-settings] 从服务器加载设置失败:', e);
        }
        return null;
    }

    function _fetchConversationSettingsJsonWithTimeout(url: string, options: RequestInit): Promise<{ response: Response; data: SettingsResponse }> {
        const AbortControllerCtor =
            (typeof window.AbortController === 'function'
                && window.AbortController)
            || (typeof AbortController === 'function' && AbortController)
            || null;
        const abortController = AbortControllerCtor
            ? new AbortControllerCtor()
            : null;
        const requestOptions = Object.assign({}, options);
        if (abortController) {
            requestOptions.signal = abortController.signal;
        }
        let timeoutId: ReturnType<typeof setTimeout> | null = null;
        const timeoutPromise = new Promise<never>((_, reject) => {
            timeoutId = setTimeout(() => {
                if (abortController) abortController.abort();
                reject(new Error('conversation settings request timed out'));
            }, _CONVERSATION_SETTINGS_REQUEST_TIMEOUT_MS);
            _unrefTimer(timeoutId);
        });
        const requestPromise = (async () => {
            const response = await fetch(url, requestOptions);
            const data: SettingsResponse = await response.json();
            return { response, data };
        })();
        return Promise.race([requestPromise, timeoutPromise]).finally(() => {
            if (timeoutId !== null && typeof clearTimeout === 'function') {
                clearTimeout(timeoutId);
            }
        });
    }

    function _hasPendingServerSync() {
        return _pendingSettingsKeys.size > 0 || _optimizationDecisionPendingSync === true;
    }

    function _cancelFailedSyncRetry(resetAttempt: boolean) {
        if (_syncRetryTimerId !== null) {
            if (typeof clearTimeout === 'function') {
                clearTimeout(_syncRetryTimerId);
            }
            _syncRetryTimerId = null;
        }
        if (resetAttempt === true) {
            _syncRetryAttempt = 0;
        }
    }

    function _canFlushPendingServerSync() {
        return S.settingsHydrated === true
            && _queuedSyncCount === 0
            && _debouncedSaveTimerId === null
            && _hasPendingServerSync();
    }

    function _canRetryFailedServerSync() {
        return _hasFailedServerSync === true
            && _canFlushPendingServerSync();
    }

    function _scheduleFailedSyncRetry() {
        if (!_canRetryFailedServerSync()) {
            _cancelFailedSyncRetry(true);
            return;
        }
        if (_syncRetryTimerId !== null) return;
        if (_syncRetryAttempt >= _SYNC_RETRY_DELAYS_MS.length) return;
        const delayMs = _SYNC_RETRY_DELAYS_MS[_syncRetryAttempt];
        _syncRetryAttempt += 1;
        _syncRetryTimerId = setTimeout(() => {
            _syncRetryTimerId = null;
            if (!_canRetryFailedServerSync()) {
                _syncRetryAttempt = 0;
                return;
            }
            syncSettingsToServer({ isRetry: true });
        }, delayMs);
        _unrefTimer(_syncRetryTimerId);
    }

    function _isHomeTutorialSuppressionActive() {
        try {
            const controller = window.NekoHomeTutorialFeatureController;
            return !!(controller && typeof controller.isActive === 'function' && controller.isActive());
        } catch (_) {
            // keep settings sync best-effort if the tutorial controller is unavailable
            return false;
        }
    }

    /**
     * 将对话设置同步到服务器（异步，不阻塞）
     * 仅由变更驱动触发，不设周期定时器盲推；POST 失败时仅对未确认的待同步键执行有界退避重试或联网补发。
     *
     * @param {{ userInitiated?: boolean, isRetry?: boolean }} [options] 用户显式改设置的路径必须传
     *   userInitiated: true——只有这类调用才把设置标记为已水合（S.settingsHydrated）。
     *   非用户发起的调用不传 userInitiated，永远不标记。
     */
    async function syncSettingsToServer(options?: SyncOptions): Promise<void> {
        const userInitiated = !!(options && options.userInitiated);
        const isRetry = !!(options && options.isRetry);
        const isPendingFlush = !!(options && options.isPendingFlush);
        // 只有用户显式改设置的路径（saveSettings 完整路径、app-audio-capture.js 的独立
        // ASR 开关 handler，均传 userInitiated: true）才标记设置已水合
        // （S.settingsHydrated，见 app-state.js）：用户动作即使发生在 server GET 之前
        // 也是权威值，且本 POST 会把本地变更持久化到服务器；POST 失败也要立刻
        // 算权威，否则 start_session 握手退回省略字段、后端读到的还是用户刚改掉的旧
        // 持久化值，握手兜底（attachStartSessionHandshake）就失效了，所以在 await 前
        // 同步标记。非 userInitiated 调用绝不标记，防止未水合启动默认值污染握手。
        // 首启初始化那次 saveSettings 走 skipServerSync 不进这里，不会误标记。
        if (userInitiated) {
            S.settingsHydrated = true;
            _cancelFailedSyncRetry(true);
            // Synchronously (before any await) record WHICH keys this user
            // change touched: the in-flight boot GET's merge preserves exactly
            // these dirty keys while still hydrating every untouched field
            // from the server, instead of dropping the whole merge.
            _markUserDirtySettings();
            // Per-key authority for the one key the start_session handshake
            // carries. An unrelated user change (settings popup, subtitle
            // toggle, chat-window translate toggle) also sets settingsHydrated,
            // but that says nothing about independentAsrEnabled: while the boot
            // GET is pending or permanently failing it is still the boot
            // default, and stamping it would override the backend's persisted
            // choice. Mark ASR authority only when THIS user change actually
            // touched the ASR key, synchronously before any await so the very
            // next start_session already carries it.
            if (_dirtySettingsKeys.has('independentAsrEnabled')) S.independentAsrAuthoritative = true;
            if (_dirtySettingsKeys.has('voiceInputResourceOptimizationEnabled')) {
                S.voiceInputResourceOptimizationAuthoritative = true;
            }
            if (_dirtySettingsKeys.has('independentAsrProviderPreference')) {
                S.independentAsrProviderPreferenceAuthoritative = true;
            }
        } else if (!isRetry) {
            _cancelFailedSyncRetry(false);
        }
        _queuedSyncCount += 1;
        // Serialize the POST behind any in-flight sync (Codex P2): the
        // settings snapshot is built inside runSync, at SEND time — after the
        // predecessor completed — so the last-issued request always carries
        // the final local state and at most one request is in flight, making
        // completion order equal issue order (a stale body can never win the
        // backend persistence race). The hydration/dirty-key marks above
        // stay synchronous at call time so the handshake stamp and the
        // field-level merge guard keep their pre-await semantics.
        const runSync = async () => {
            let syncFailed = false;
            let syncSucceeded = false;
            let skippedByTutorial = false;
            try {
                // Wait (bounded, never rejecting) for the boot settings GET to
                // settle before building the send-time snapshot: after the merge,
                // fields the user never touched carry server truth, so this POST
                // cannot overwrite persisted preferences with boot defaults. When
                // the GET outlives the bound (or fails outright) the POST still
                // goes out (liveness), but restricted to the user-dirty keys —
                // see _settingsMergedFromServer.
                await _settingsGetGate;
                if (isRetry && (!_hasFailedServerSync || !_hasPendingServerSync())) {
                    return;
                }
                if (isPendingFlush && !_hasPendingServerSync()) {
                    return;
                }
                if (_isHomeTutorialSuppressionActive()) {
                    skippedByTutorial = true;
                    console.log('[app-settings] home tutorial suppression active, skip conversation settings sync');
                    return;
                }
                for (let attempt = 0; attempt < _CONVERSATION_SETTINGS_MAX_ATTEMPTS; attempt += 1) {
                    const settings = getConversationSettings();
                    const mutationVersionAtSend = _crossWindowMutationVersion;
                    const etagKeyMutationVersionsAtSend =
                        _etagKeyMutationVersionsSnapshot();
                    const mergedAtSend = _settingsMergedFromServer;
                    // Full snapshot only once server values were actually merged. If
                    // the gate opened on its timeout instead — or the GET resolved to
                    // null and merged nothing — a full body would clobber every
                    // untouched server-persisted preference with this boot's values.
                    // Rebuild on every CAS retry so a newer cross-window ASR decision
                    // adopted from the conflict response replaces the stale body.
                    const payload = _settingsMergedFromServer ? settings : _pickDirtySettings(settings);
                    if (Object.keys(payload).length === 0) {
                        return;
                    }
                    const requestDecision = (
                        Object.prototype.hasOwnProperty.call(payload, 'independentAsrEnabled')
                        && _lastAsrDecision
                        && _lastAsrDecision.value === payload.independentAsrEnabled
                    ) ? {
                        writeId: _lastAsrDecision.writeId,
                        writerId: _lastAsrDecision.writerId,
                        value: _lastAsrDecision.value
                    } : null;
                    const optimizationDecisionAtSend = (
                        Object.prototype.hasOwnProperty.call(
                            payload,
                            'voiceInputResourceOptimizationEnabled'
                        )
                        && _lastOptimizationDecision
                        && _lastOptimizationDecision.value
                            === payload.voiceInputResourceOptimizationEnabled
                    )
                        ? Object.assign({}, _lastOptimizationDecision)
                        : null;
                    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
                    const revisionAtSend = _conversationSettingsRevision;
                    if (_conversationSettingsEtag) {
                        headers['If-Match'] = _conversationSettingsEtag;
                    }
                    if (mergedAtSend) {
                        headers['X-Conversation-Settings-Full-Snapshot'] = '1';
                    }
                    if (requestDecision) {
                        headers['X-Conversation-Settings-ASR-Decision'] =
                            JSON.stringify(requestDecision);
                    }
                    try {
                        const { response, data } =
                            await _fetchConversationSettingsJsonWithTimeout(
                                '/api/config/conversation-settings',
                                {
                                    method: 'POST',
                                    headers,
                                    body: JSON.stringify(payload)
                                }
                            );
                        const nextEtag = _responseEtag(response);
                        // A 412 that arrives late can carry a snapshot older than
                        // the revision this window has since taken from a server
                        // merge in another window. Keep the newer ETag, revision
                        // and values, and just retry with them. A snapshot older
                        // than the revision known when the request was sent is not
                        // late (the server had reached that revision already): the
                        // server's revision went back, so adopt it as before.
                        // A skip still uses up an attempt. Known cost: if the
                        // revision this window holds was raised while the request
                        // was in flight, a 412 that is not late is skipped once
                        // and adopted on the next attempt. That happens with a
                        // losing ASR decision (its 412 has the If-Match
                        // revision), or after a rollback when another window
                        // broadcasts the pre-rollback revision. Only further
                        // concurrent writes using up every attempt drop the sync;
                        // the edit stays pending for retry or next save.
                        if (response.status === 412
                            && _isInteger(data.revision)
                            && _isInteger(_conversationSettingsRevision)
                            && data.revision < _conversationSettingsRevision
                            && !(_isInteger(revisionAtSend)
                                && data.revision < revisionAtSend)) {
                            if (attempt + 1 < _CONVERSATION_SETTINGS_MAX_ATTEMPTS) {
                                continue;
                            }
                            console.error('[app-settings] 同步设置到服务器失败: HTTP', response.status);
                            syncFailed = true;
                            return;
                        }
                        if (nextEtag) _conversationSettingsEtag = nextEtag;
                        if (_isInteger(data.revision)) {
                            _conversationSettingsRevision = data.revision;
                            if (
                                _isInteger(_reconciledConversationSettingsRevision)
                                && data.revision < _reconciledConversationSettingsRevision
                            ) {
                                _reconciledConversationSettingsRevision = null;
                            }
                        }
                        if (response.status === 412) {
                            const preservedKeys = new Set(_pendingSettingsKeys);
                            _crossWindowSettingsNewerThanEtag(
                                etagKeyMutationVersionsAtSend
                            ).forEach((key) => {
                                preservedKeys.add(key);
                            });
                            _settingsChangedSince(settings, mutationVersionAtSend).forEach((key) => {
                                preservedKeys.add(key);
                            });
                            // A value received from another window is kept over
                            // the 412 snapshot only while it may be the newer
                            // one. When its write was confirmed before a server
                            // revision that holds a different value, the server
                            // changed the key since: take the server's value.
                            // Unsaved local edits stay preserved.
                            const conflictServerSettings = _serverSettingsForMerge(data);
                            for (const key of Array.from(preservedKeys)) {
                                if (_pendingSettingsKeys.has(key)) continue;
                                if (_confirmedValueSupersededOnServer(
                                    key,
                                    conflictServerSettings,
                                    data.revision
                                )) {
                                    preservedKeys.delete(key);
                                }
                            }
                            _mergeConversationSettingsSnapshot(data, preservedKeys);
                            if (attempt + 1 < _CONVERSATION_SETTINGS_MAX_ATTEMPTS) {
                                continue;
                            }
                        }
                        if (!response.ok) {
                            console.error('[app-settings] 同步设置到服务器失败: HTTP', response.status);
                            syncFailed = true;
                            return;
                        }
                        if (!data.success) {
                            console.error('[app-settings] 同步设置到服务器失败:', data.error || '未知错误');
                            syncFailed = true;
                            return;
                        }
                        if (
                            optimizationDecisionAtSend
                            && _lastOptimizationDecision
                            && optimizationDecisionAtSend.writeId
                                === _lastOptimizationDecision.writeId
                            && optimizationDecisionAtSend.writerId
                                === _lastOptimizationDecision.writerId
                            && optimizationDecisionAtSend.value
                                === _lastOptimizationDecision.value
                            && S.voiceInputResourceOptimizationEnabled
                                === optimizationDecisionAtSend.value
                        ) {
                            _optimizationDecisionPendingSync = false;
                            _writeSharedSettings(getConversationSettings(), []);
                        }
                        _confirmSharedKeyWrites(
                            payload,
                            data.settings,
                            data.revision
                        );
                        if (nextEtag) {
                            _markEtagConfirmedSharedSettings(
                                settings,
                                data.settings,
                                mutationVersionAtSend
                            );
                        }
                        const changedWhileInFlight = _settingsChangedSince(
                            settings,
                            mutationVersionAtSend
                        );
                        _clearAcknowledgedPendingSettings(payload);
                        const adoptedServerAsrDecision =
                            _adoptServerAsrDecision(data);
                        // A successful dirty-only write returns the complete
                        // authoritative snapshot. If the boot GET failed or lost
                        // the gate race, hydrate untouched fields from this response
                        // while preserving edits made after the request was sent.
                        if (!mergedAtSend) {
                            _crossWindowSettingsNewerThanEtag(
                                _conversationSettingsEtagKeyMutationVersions
                            ).forEach((key) => {
                                changedWhileInFlight.add(key);
                            });
                            _mergeConversationSettingsSnapshot(data, changedWhileInFlight);
                        } else if (adoptedServerAsrDecision) {
                            // Re-broadcast a server-generated/confirmed tuple with
                            // serverRevision authority. Its decision clock may be
                            // ahead of a sibling browser's local Date.now() bound.
                            saveSettings({
                                skipServerSync: true,
                                serverMerged: true,
                                serverAuthoritativeKeys: ['independentAsrEnabled']
                            });
                        }
                        if (
                            _isInteger(data.revision)
                            && !_hasUnreconciledCrossWindowMutations()
                        ) {
                            _markReconciledConversationSettingsRevision(data.revision);
                        }
                        syncSucceeded = true;
                        return;
                    } catch (err) {
                        console.error('[app-settings] 同步设置到服务器失败:', err);
                        syncFailed = true;
                        return;
                    }
                }
            } finally {
                _queuedSyncCount = Math.max(0, _queuedSyncCount - 1);
                if (!_hasPendingServerSync()) {
                    _hasFailedServerSync = false;
                    _hasTutorialDeferredSync = false;
                    _cancelFailedSyncRetry(true);
                } else if (syncFailed) {
                    _hasFailedServerSync = true;
                    if (_queuedSyncCount === 0) {
                        _scheduleFailedSyncRetry();
                    }
                } else if (syncSucceeded) {
                    // Only clear failed-sync recovery when no locally owned
                    // pending keys remain: a newer local edit queued while an
                    // older retry POST was in flight must keep recovery active
                    // if its subsequent save is skipped by tutorial suppression.
                    if (_pendingSettingsKeys.size === 0) {
                        _hasFailedServerSync = false;
                        _hasTutorialDeferredSync = false;
                        _cancelFailedSyncRetry(true);
                    }
                } else if (skippedByTutorial) {
                    _hasTutorialDeferredSync = true;
                    if (_hasFailedServerSync && _queuedSyncCount === 0) {
                        // Reschedule within the bounded backoff budget when
                        // home tutorial suppression skips a retry while failed
                        // pending edits remain; if the tutorial outlasts all
                        // backoff slots, the suppression-ended event flushes
                        // on tutorial exit.
                        _scheduleFailedSyncRetry();
                    }
                }
            }
        };
        // runSync swallows its own failures, so chaining with it on both
        // fulfillment and rejection keeps the returned promise — the one the
        // toggle handler publishes as S.pendingSettingsSyncPromise for the
        // ensureWebSocketOpen gate — always resolving, never rejecting.
        const chained = _syncChainTail.then(runSync, runSync);
        _syncChainTail = chained;
        return chained;
    }

    /**
     * 取消尚未触发的变更防抖落盘定时器
     */
    function cancelDebouncedSave() {
        if (_debouncedSaveTimerId !== null) {
            clearTimeout(_debouncedSaveTimerId);
            _debouncedSaveTimerId = null;
        }
        _debouncedSaveOptions = null;
    }

    /**
     * 立即执行排队的防抖落盘（若当前有待落盘变更）
     */
    function flushDebouncedSave() {
        if (_debouncedSaveTimerId === null) return false;
        const options = _debouncedSaveOptions;
        cancelDebouncedSave();
        saveSettings(options || undefined);
        return true;
    }

    function _syncMirroredGlobalsBeforeDirtyMark() {
        if (!_settingsBaseline) return;
        for (const key of Object.keys(_settingsBaseline)) {
            if (typeof window[key] === 'undefined') continue;
            if (window[key] !== _settingsBaseline[key] && S[key] === _settingsBaseline[key]) {
                S[key] = window[key];
            }
        }
    }

    function _mergeStringKeyLists(prevList: string[] | undefined, nextList: string[] | undefined) {
        const merged: string[] = [];
        const seen = new Set<string>();
        const addAll = (list: string[] | undefined) => {
            if (!Array.isArray(list)) return;
            for (const key of list) {
                if (typeof key !== 'string' || !key || seen.has(key)) continue;
                seen.add(key);
                merged.push(key);
            }
        };
        addAll(prevList);
        addAll(nextList);
        return merged;
    }

    function _mergeDebouncedSaveOptions(prevOpts: SaveOptions | null, nextOpts: SaveOptions) {
        if (!prevOpts) return nextOpts;
        const merged = Object.assign({}, prevOpts, nextOpts);
        // 只要前后任一次需要同步服务器，就不能降级为 skipServerSync / serverMerged / pendingRecovery
        merged.skipServerSync = !!(prevOpts.skipServerSync && nextOpts.skipServerSync);
        merged.serverMerged = !!(prevOpts.serverMerged && nextOpts.serverMerged);
        merged.pendingRecovery = !!(prevOpts.pendingRecovery && nextOpts.pendingRecovery);
        const prevExplicit = prevOpts.explicitSharedKeys;
        const nextExplicit = nextOpts.explicitSharedKeys;
        const prevHasExplicit = Array.isArray(prevExplicit);
        const nextHasExplicit = Array.isArray(nextExplicit);
        if (prevHasExplicit && nextHasExplicit) {
            merged.explicitSharedKeys = _mergeStringKeyLists(
                prevOpts.explicitSharedKeys,
                nextOpts.explicitSharedKeys
            );
        } else if (prevHasExplicit && nextOpts.serverMerged) {
            merged.explicitSharedKeys = prevExplicit.slice();
        } else if (nextHasExplicit && prevOpts.serverMerged) {
            merged.explicitSharedKeys = nextExplicit.slice();
        } else {
            // 混入普通用户编辑时交由 saveSettings 按 _collectExplicitSharedKeys 自动收集全部待同步键
            delete merged.explicitSharedKeys;
        }
        const mergedServerAuth = _mergeStringKeyLists(
            prevOpts.serverAuthoritativeKeys,
            nextOpts.serverAuthoritativeKeys
        );
        if (mergedServerAuth.length > 0) {
            merged.serverAuthoritativeKeys = mergedServerAuth;
        } else {
            delete merged.serverAuthoritativeKeys;
        }
        return merged;
    }

    /**
     * 变更驱动的防抖落盘：仅在发生真实设置变更时触发，合并短时间内的连续写入。
     * 不再使用周期性 setInterval 盲推，彻底避免未水合默认值定时覆盖服务端。
     */
    function scheduleDebouncedSave(options?: SaveOptions) {
        const opts = options && typeof options === 'object' ? options : {};
        const delayMs = Number.isFinite(Number(opts.debounceMs)) && Number(opts.debounceMs) >= 0
            ? Number(opts.debounceMs)
            : SAVE_DEBOUNCE_MS;
        const saveOpts = Object.assign({}, opts);
        delete saveOpts.debounce;
        delete saveOpts.debounceMs;
        // 在排队阶段即同步记录显式编辑的键，但不提前滚动 _settingsBaseline，
        // 保留后续真正进入 saveSettings() 时的 _adoptUnseenVisionRevocation 与
        // _writeSharedSettings fresh choice 基线比对不变量；同时取消旧失败重试定时防抢跑。
        if (!saveOpts.skipServerSync && !saveOpts.serverMerged) {
            _cancelFailedSyncRetry(false);
            _syncMirroredGlobalsBeforeDirtyMark();
            _markUserDirtySettings({ rollBaseline: false });
        }
        _debouncedSaveOptions = _mergeDebouncedSaveOptions(_debouncedSaveOptions, saveOpts);
        if (_debouncedSaveTimerId !== null) {
            clearTimeout(_debouncedSaveTimerId);
        }
        _debouncedSaveTimerId = setTimeout(() => {
            const pendingOpts = _debouncedSaveOptions;
            _debouncedSaveTimerId = null;
            _debouncedSaveOptions = null;
            saveSettings(pendingOpts || undefined);
        }, delayMs);
        _unrefTimer(_debouncedSaveTimerId);
    }

    /**
     * Refresh conversation settings from the server (e.g. on a
     * `conversation_settings_changed` WebSocket broadcast). Chained onto
     * `_syncChainTail` with revision deduplication and bounded timeout so
     * unsaved local edits are preserved and subsequent saves carry the latest
     * ETag/revision without ever wedging `_syncChainTail`.
     */
    function refreshFromServer(notice?: { revision?: number }): Promise<boolean> {
        const runRefresh = async () => {
            await _settingsGetGate;
            try {
                const noticeRevision = notice && _isInteger(notice.revision)
                    ? notice.revision
                    : null;
                if (noticeRevision !== null
                    && _isInteger(_reconciledConversationSettingsRevision)
                    && noticeRevision <= _reconciledConversationSettingsRevision) {
                    return false;
                }
                const mutationVersionAtGetStart = _crossWindowMutationVersion;
                const etagKeyMutationVersionsBeforeGet = _etagKeyMutationVersionsSnapshot();
                const data = await loadSettingsFromServer({ bounded: true });
                if (!data) return false;
                const dataRevision = _isInteger(data.revision) ? data.revision : null;
                if (dataRevision !== null
                    && _isInteger(_conversationSettingsRevision)
                    && dataRevision < _conversationSettingsRevision) {
                    return false;
                }
                const preservedKeys = new Set(_pendingSettingsKeys);
                _crossWindowSettingsNewerThanEtag(etagKeyMutationVersionsBeforeGet).forEach((key) => {
                    preservedKeys.add(key);
                });
                for (const key of Object.keys(_crossWindowKeyMutationVersions)) {
                    if ((_crossWindowKeyMutationVersions[key] || 0) > mutationVersionAtGetStart) {
                        preservedKeys.add(key);
                    }
                }
                const refreshServerSettings = _serverSettingsForMerge(data);
                for (const key of Array.from(preservedKeys)) {
                    if (_pendingSettingsKeys.has(key)) continue;
                    if (_confirmedValueSupersededOnServer(
                        key,
                        refreshServerSettings,
                        data.revision
                    )) {
                        preservedKeys.delete(key);
                    }
                }
                const currentSettingsBeforeMerge = getConversationSettings();
                if (data.etag) {
                    _conversationSettingsEtag = data.etag;
                    _SHARED_SETTINGS_KEYS.forEach((key) => {
                        const serverAlreadyMatchesPreserved = preservedKeys.has(key)
                            && !_pendingSettingsKeys.has(key)
                            && refreshServerSettings
                            && Object.prototype.hasOwnProperty.call(refreshServerSettings, key)
                            && refreshServerSettings[key] === currentSettingsBeforeMerge[key];
                        if (preservedKeys.has(key) && !serverAlreadyMatchesPreserved) return;
                        _conversationSettingsEtagKeyMutationVersions[key] =
                            mutationVersionAtGetStart;
                    });
                }
                if (dataRevision !== null) {
                    _conversationSettingsRevision = dataRevision;
                    if (!_hasUnreconciledCrossWindowMutations()) {
                        _reconciledConversationSettingsRevision = dataRevision;
                    } else if (
                        _isInteger(_reconciledConversationSettingsRevision)
                        && dataRevision < _reconciledConversationSettingsRevision
                    ) {
                        _reconciledConversationSettingsRevision = null;
                    }
                }
                _mergeConversationSettingsSnapshot(data, preservedKeys);
                return true;
            } catch (err) {
                console.warn('[app-settings] Failed to refresh settings from server:', err);
                return false;
            }
        };
        const chained = _syncChainTail.then(runRefresh, runRefresh);
        _syncChainTail = chained;
        return chained;
    }

    /**
     * 检测用户是否处于中国地区
     * 通过时区和浏览器语言判断
     */
    function _isUserRegionChina() {
        try {
            const tz = (Intl.DateTimeFormat().resolvedOptions().timeZone || '').toLowerCase();
            if (/^asia\/(shanghai|chongqing|urumqi|harbin|kashgar)$/.test(tz)) return true;
            const lang = (navigator.language || '').toLowerCase();
            if (lang === 'zh' || lang.startsWith('zh-cn') || lang.startsWith('zh-hans')) return true;
        } catch (_) { }
        return false;
    }

    // ======================== saveSettings ========================

    /**
     * 将当前设置保存到 localStorage
     * 从 window 全局变量读取最新值（确保同步 live2d.js 中的更改）
     *
     * @param {{
     *   skipServerSync?: boolean,
     *   serverMerged?: boolean,
     *   pendingRecovery?: boolean,
     *   explicitSharedKeys?: string[],
     *   serverAuthoritativeKeys?: string[]
     * }} [options]
     *   传 skipServerSync 跳过 POST；
     *   serverMerged 表示共享快照来自服务端合并，不得标记成新的用户修改。
     *   首启用——避免在 loadSettingsFromServer 拿到 telemetryBranch 之前就把首启本地
     *   默认值写到服务器、回头被自己的 GET 当成「云端已有偏好」，干扰首启决议时序
     */
    function saveSettings(options?: SaveOptions) {
        if (options && options.debounce === true) {
            scheduleDebouncedSave(options);
            return;
        }
        const skipServerSync = !!(options && options.skipServerSync);
        const pendingNeedsServerSync = _debouncedSaveTimerId !== null
            && !(_debouncedSaveOptions && _debouncedSaveOptions.skipServerSync);
        // 仅当本次保存会接管服务器写入，或排队保存本身也不写服务器时，才清除防抖计时器；
        // 接管排队中的服务器写入时先合并选项，避免 boot GET 的 serverMerged:true 覆盖掉
        // 排队中用户编辑的 changedKeys / explicitSharedKeys / 决策元组。
        if (!skipServerSync && pendingNeedsServerSync) {
            options = _mergeDebouncedSaveOptions(
                _debouncedSaveOptions,
                options && typeof options === 'object' ? options : {}
            );
            cancelDebouncedSave();
        } else if (!skipServerSync || !pendingNeedsServerSync) {
            cancelDebouncedSave();
        }
        const serverMerged = !!(options && options.serverMerged);
        const pendingRecovery = !!(options && options.pendingRecovery);
        const explicitSharedKeys = options && Array.isArray(options.explicitSharedKeys)
            ? options.explicitSharedKeys
            : null;
        const serverAuthoritativeKeys =
            options && Array.isArray(options.serverAuthoritativeKeys)
                ? options.serverAuthoritativeKeys
                : [];
        // 从全局变量读取最新值（确保同步 live2d.js 中的更改）
        const currentProactive = typeof window.proactiveChatEnabled !== 'undefined'
            ? window.proactiveChatEnabled
            : S.proactiveChatEnabled;
        const currentVision = _adoptUnseenVisionRevocation(
            typeof window.proactiveVisionEnabled !== 'undefined'
                ? window.proactiveVisionEnabled
                : S.proactiveVisionEnabled
        );
        const currentContextPrompt = typeof window.activityContextPromptEnabled !== 'undefined'
            ? window.activityContextPromptEnabled !== false
            : S.activityContextPromptEnabled !== false;
        const currentVisionChat = typeof window.proactiveVisionChatEnabled !== 'undefined'
            ? window.proactiveVisionChatEnabled
            : S.proactiveVisionChatEnabled;
        const currentNewsChat = typeof window.proactiveNewsChatEnabled !== 'undefined'
            ? window.proactiveNewsChatEnabled
            : S.proactiveNewsChatEnabled;
        const currentCommunityChat = typeof window.proactiveCommunityChatEnabled !== 'undefined'
            ? window.proactiveCommunityChatEnabled
            : S.proactiveCommunityChatEnabled;
        const currentVideoChat = typeof window.proactiveVideoChatEnabled !== 'undefined'
            ? window.proactiveVideoChatEnabled
            : S.proactiveVideoChatEnabled;
        const currentMerge = typeof window.mergeMessagesEnabled !== 'undefined'
            ? window.mergeMessagesEnabled
            : S.mergeMessagesEnabled;
        const currentFocus = typeof window.focusModeEnabled !== 'undefined'
            ? window.focusModeEnabled
            : S.focusModeEnabled;
        const currentFocusCognition = typeof window.focusCognitionEnabled !== 'undefined'
            ? window.focusCognitionEnabled
            : S.focusCognitionEnabled;
        const currentAutoMemoryRecall = typeof window.autoMemoryRecallEnabled !== 'undefined'
            ? window.autoMemoryRecallEnabled
            : S.autoMemoryRecallEnabled;
        const currentIndependentAsr = S.independentAsrEnabled === true;
        const currentVoiceResourceOptimization =
            S.voiceInputResourceOptimizationEnabled !== false;
        const currentIndependentAsrProviderPreference =
            _normalizeIndependentAsrProviderPreference(
                S.independentAsrProviderPreference
            );
        const currentProactiveChatInterval = typeof window.proactiveChatInterval !== 'undefined'
            ? window.proactiveChatInterval
            : S.proactiveChatInterval;
        const currentProactiveVisionInterval = typeof window.proactiveVisionInterval !== 'undefined'
            ? window.proactiveVisionInterval
            : S.proactiveVisionInterval;
        const currentPersonalChat = typeof window.proactivePersonalChatEnabled !== 'undefined'
            ? window.proactivePersonalChatEnabled
            : S.proactivePersonalChatEnabled;
        const currentMusicChat = typeof window.proactiveMusicEnabled !== 'undefined'
            ? window.proactiveMusicEnabled
            : S.proactiveMusicEnabled;
        const currentMemeChat = typeof window.proactiveMemeEnabled !== 'undefined'
            ? window.proactiveMemeEnabled
            : S.proactiveMemeEnabled;
        const currentTheaterInviteChat = typeof window.proactiveTheaterInviteEnabled !== 'undefined'
            ? window.proactiveTheaterInviteEnabled
            : S.proactiveTheaterInviteEnabled;
        const currentAvatarReactionBubble = typeof window.avatarReactionBubbleEnabled !== 'undefined'
            ? window.avatarReactionBubbleEnabled
            : S.avatarReactionBubbleEnabled;
        const currentAvatarBubbleText = typeof window.avatarBubbleTextEnabled !== 'undefined'
            ? window.avatarBubbleTextEnabled
            : S.avatarBubbleTextEnabled;
        const currentSlopFilter = typeof window.slopFilterEnabled !== 'undefined'
            ? window.slopFilterEnabled
            : S.slopFilterEnabled;
        const currentCaptureSelfUiMask = typeof window.captureSelfUiMaskEnabled !== 'undefined'
            ? window.captureSelfUiMaskEnabled
            : S.captureSelfUiMaskEnabled;
        const currentVisitEnabled = typeof window.visitEnabled !== 'undefined'
            ? window.visitEnabled
            : S.visitEnabled;
        const currentVisitVoiceEnabled = typeof window.visitVoiceEnabled !== 'undefined'
            ? window.visitVoiceEnabled
            : S.visitVoiceEnabled;
        const currentTextGuardMaxLength = typeof window.textGuardMaxLength !== 'undefined'
            ? window.textGuardMaxLength
            : S.textGuardMaxLength;
        const currentRenderQuality = typeof window.renderQuality !== 'undefined'
            ? window.renderQuality
            : S.renderQuality;
        // 串门取帧期间 window.targetFrameRate 被临时拉高（static/visit/parent-bridge.js），
        // 保存的是用户自己的值，不能把临时值写进设置；当前值已不是临时值（用户刚改过）就照常保存
        const targetFrameRateHold = window.nekoTargetFrameRateHold;
        const currentTargetFrameRate = targetFrameRateHold && typeof targetFrameRateHold.userFps === 'number'
            && window.targetFrameRate === targetFrameRateHold.heldFps
            ? targetFrameRateHold.userFps
            : (typeof window.targetFrameRate !== 'undefined'
                ? window.targetFrameRate
                : S.targetFrameRate);
        const currentMouseTracking = typeof window.mouseTrackingEnabled !== 'undefined'
            ? window.mouseTrackingEnabled
            : true;
        const currentLive2dFullscreenTracking = typeof window.live2dFullscreenTrackingEnabled !== 'undefined'
            ? window.live2dFullscreenTrackingEnabled
            : false;
        const currentHumanoidLocalTracking = typeof window.humanoidLocalTrackingEnabled !== 'undefined'
            ? window.humanoidLocalTrackingEnabled
            : false;
        const currentLockedHoverFade = typeof window.lockedHoverFadeEnabled !== 'undefined'
            ? window.lockedHoverFadeEnabled
            : true;
        const currentForgeDropEffects = typeof window.forgeDropEffectsEnabled !== 'undefined'
            ? window.forgeDropEffectsEnabled
            : true;
        const currentModelClickShake = typeof window.modelClickShakeEnabled !== 'undefined'
            ? window.modelClickShakeEnabled
            : true;
        const currentChatTypingEffect = S.chatTypingEffectEnabled === true;
        const currentChatTypingEffectStyle = _normalizeChatTypingEffectStyle(S.chatTypingEffectStyle);

        // 读取字幕设置（统一走 subtitle-shared store，避免多处直接写 localStorage）
        const subtitleStore = window.nekoSubtitleShared;
        const subtitleState = subtitleStore && typeof subtitleStore.getSettings === 'function'
            ? subtitleStore.getSettings()
            : null;
        const currentSubtitleEnabled = typeof S.subtitleEnabled !== 'undefined'
            ? S.subtitleEnabled
            : (subtitleState ? !!subtitleState.subtitleEnabled : (localStorage.getItem('subtitleEnabled') === 'true'));
        const currentUserLanguage = S.hasOwnProperty('userLanguage')
            ? S.userLanguage
            : (subtitleState ? subtitleState.userLanguage : (localStorage.getItem('userLanguage') || null));

        const settings = {
            activityContextPromptEnabled: currentContextPrompt,
            proactiveChatEnabled: currentProactive,
            proactiveVisionEnabled: currentVision,
            proactiveVisionChatEnabled: currentVisionChat,
            proactiveNewsChatEnabled: currentNewsChat,
            proactiveCommunityChatEnabled: currentCommunityChat,
            proactiveVideoChatEnabled: currentVideoChat,
            proactivePersonalChatEnabled: currentPersonalChat,
            proactiveMusicEnabled: currentMusicChat,
            proactiveMemeEnabled: currentMemeChat,
            proactiveTheaterInviteEnabled: currentTheaterInviteChat,
            mergeMessagesEnabled: currentMerge,
            focusModeEnabled: currentFocus,
            focusCognitionEnabled: currentFocusCognition,
            autoMemoryRecallEnabled: currentAutoMemoryRecall,
            noiseReductionEnabled: S.noiseReductionEnabled,
            independentAsrEnabled: currentIndependentAsr,
            independentAsrProviderPreference: currentIndependentAsrProviderPreference,
            voiceInputResourceOptimizationEnabled: currentVoiceResourceOptimization,
            avatarReactionBubbleEnabled: currentAvatarReactionBubble,
            avatarBubbleTextEnabled: currentAvatarBubbleText,
            slopFilterEnabled: currentSlopFilter,
            captureSelfUiMaskEnabled: currentCaptureSelfUiMask,
            visitEnabled: currentVisitEnabled,
            visitVoiceEnabled: currentVisitVoiceEnabled,
            proactiveChatInterval: currentProactiveChatInterval,
            proactiveVisionInterval: currentProactiveVisionInterval,
            textGuardMaxLength: currentTextGuardMaxLength,
            renderQuality: currentRenderQuality,
            targetFrameRate: currentTargetFrameRate,
            mouseTrackingEnabled: currentMouseTracking,
            live2dFullscreenTrackingEnabled: currentLive2dFullscreenTracking,
            humanoidLocalTrackingEnabled: currentHumanoidLocalTracking,
            lockedHoverFadeEnabled: currentLockedHoverFade,
            forgeDropEffectsEnabled: currentForgeDropEffects,
            modelClickShakeEnabled: currentModelClickShake,
            chatTypingEffectEnabled: currentChatTypingEffect,
            chatTypingEffectStyle: currentChatTypingEffectStyle,
            subtitleEnabled: currentSubtitleEnabled,
            userLanguage: currentUserLanguage
        };
        // Stamp the keys the user explicitly changed (plus a monotonic write id)
        // into the shared snapshot: every save copies independentAsrEnabled
        // along, so the receiving window needs this metadata to tell a real
        // cross-window toggle from an unrelated save's incidental copy.
        const writtenMeta = _writeSharedSettings(
            settings,
            explicitSharedKeys !== null
                ? explicitSharedKeys
                : (serverMerged ? [] : _collectExplicitSharedKeys(settings)),
            pendingRecovery,
            serverAuthoritativeKeys
        );

        // 同步回共享状态，保持一致性
        S.activityContextPromptEnabled = currentContextPrompt;
        syncActivityContextPromptSetting();
        S.proactiveChatEnabled = currentProactive;
        S.proactiveVisionEnabled = currentVision;
        S.proactiveVisionChatEnabled = currentVisionChat;
        S.proactiveNewsChatEnabled = currentNewsChat;
        S.proactiveCommunityChatEnabled = currentCommunityChat;
        S.proactiveVideoChatEnabled = currentVideoChat;
        S.proactivePersonalChatEnabled = currentPersonalChat;
        S.proactiveMusicEnabled = currentMusicChat;
        S.proactiveMemeEnabled = currentMemeChat;
        S.proactiveTheaterInviteEnabled = currentTheaterInviteChat;
        S.mergeMessagesEnabled = currentMerge;
        S.focusModeEnabled = currentFocus;
        S.focusCognitionEnabled = currentFocusCognition;
        S.autoMemoryRecallEnabled = currentAutoMemoryRecall;
        S.independentAsrEnabled = currentIndependentAsr;
        S.independentAsrProviderPreference = currentIndependentAsrProviderPreference;
        S.voiceInputResourceOptimizationEnabled = currentVoiceResourceOptimization;
        S.avatarReactionBubbleEnabled = currentAvatarReactionBubble;
        S.avatarBubbleTextEnabled = currentAvatarBubbleText;
        S.slopFilterEnabled = currentSlopFilter;
        S.captureSelfUiMaskEnabled = currentCaptureSelfUiMask;
        S.visitEnabled = currentVisitEnabled;
        S.visitVoiceEnabled = currentVisitVoiceEnabled;
        S.proactiveChatInterval = currentProactiveChatInterval;
        S.proactiveVisionInterval = currentProactiveVisionInterval;
        S.textGuardMaxLength = currentTextGuardMaxLength;
        S.renderQuality = currentRenderQuality;
        S.targetFrameRate = currentTargetFrameRate;
        S.chatTypingEffectEnabled = currentChatTypingEffect;
        S.chatTypingEffectStyle = currentChatTypingEffectStyle;
        _notifyChatTypingEffectIfChanged();
        stopVisionAfterPrivacyEnabled();
        syncSpeechVisionWithSwitches();
        // 同步字幕设置到共享状态
        S.subtitleEnabled = currentSubtitleEnabled;
        S.userLanguage = currentUserLanguage;
        if (subtitleStore && typeof subtitleStore.updateSettings === 'function') {
            const subtitleSaveTokens: KeyWrites = {};
            const writtenAuthKeys = writtenMeta && Array.isArray(writtenMeta.serverAuthoritativeKeys)
                ? writtenMeta.serverAuthoritativeKeys
                : [];
            const writtenChangedKeys = writtenMeta && Array.isArray(writtenMeta.changedKeys)
                ? writtenMeta.changedKeys
                : [];
            const writtenKnownKeyWrites = writtenMeta && writtenMeta.knownKeyWrites && typeof writtenMeta.knownKeyWrites === 'object'
                ? writtenMeta.knownKeyWrites
                : null;
            for (const key of ['subtitleEnabled', 'userLanguage']) {
                if (writtenAuthKeys.indexOf(key) !== -1) continue;
                if (writtenMeta) {
                    if (writtenChangedKeys.indexOf(key) !== -1) {
                        subtitleSaveTokens[key] = {
                            writeId: writtenMeta.writeId,
                            writerId: writtenMeta.writerId || ''
                        };
                    } else if (writtenKnownKeyWrites && writtenKnownKeyWrites[key]) {
                        subtitleSaveTokens[key] = {
                            writeId: writtenKnownKeyWrites[key].writeId,
                            writerId: writtenKnownKeyWrites[key].writerId || ''
                        };
                    }
                }
            }
            subtitleStore.updateSettings({
                subtitleEnabled: S.subtitleEnabled,
                userLanguage: S.userLanguage
            }, {
                source: 'app-settings-save',
                syncWriteTokens: subtitleSaveTokens
            });
            _seedSubtitleKnownWriteTokens();
        }

        // 同步到服务器（异步，不阻塞）；首启走 skipServerSync 等 branch 解析后再 POST。
        // userInitiated: true——不走 skipServerSync 的 saveSettings 调用要么来自用户显式
        // 改设置的 UI 路径（设置弹窗、字幕开关、聊天窗翻译开关等），要么来自 server merge
        // 成功后的回写（那时 settingsHydrated 已在 merge 回调里标记，重复标记无副作用），
        // 都是合法的水合来源。
        if (!skipServerSync) {
            syncSettingsToServer({ userInitiated: true });
        }
    }

    // ======================== loadSettings ========================

    /**
     * 从 localStorage 加载设置，包含迁移逻辑
     * 首次启动时检测用户地区，中国用户自动开启自主视觉
     * 加载后异步从服务器同步最新设置
     */
    function loadSettings() {
        // 内层 try：仅处理本地 JSON 解析与迁移
        try {
            const saved = localStorage.getItem('project_neko_settings');
            if (saved) {
                const settings: Snapshot = JSON.parse(saved);
                // A booting window has by definition already "applied" the
                // snapshot it is loading, so seed the applied-id floor from it.
                // Otherwise this window's first write can mint an id at or
                // below one another window already published, and the strict
                // freshness test drops it.
                const bootMeta = _readSharedWriteMeta(settings);
                if (bootMeta && bootMeta.writeId > _lastAppliedSharedWriteId) {
                    _lastAppliedSharedWriteId = bootMeta.writeId;
                }
                if (bootMeta) {
                    _rememberKnownSharedKeyWrites(bootMeta.knownKeyWrites, settings);
                    _rememberServerKeyRevisions(
                        bootMeta.serverKeyRevisions,
                        settings
                    );
                    _rememberSharedKeyWrites(bootMeta.changedKeys, bootMeta, settings);
                    if (_isInteger(bootMeta.serverRevision)) {
                        _conversationSettingsRevision =
                            bootMeta.serverRevision;
                        _conversationSettingsEtag =
                            `"conversation-settings-${bootMeta.serverRevision}"`;
                        for (const key of bootMeta.serverAuthoritativeKeys) {
                            if (!Object.prototype.hasOwnProperty.call(
                                settings,
                                key
                            )) continue;
                            _rememberServerKeyRevisions({
                                [key]: bootMeta.serverRevision
                            }, settings);
                        }
                    }
                }
                if (bootMeta && bootMeta.asrDecision
                    && settings.independentAsrEnabled === bootMeta.asrDecision.value) {
                    // A server-merge snapshot intentionally has no changedKeys:
                    // it carries authority, not a fresh user action. Restore its
                    // matching decision tuple anyway so reloads retain both the
                    // ordering token and the floor for the next local choice.
                    _adoptAsrDecisionTuple(
                        bootMeta.asrDecision,
                        _isInteger(bootMeta.serverRevision)
                    );
                } else if (bootMeta
                    && bootMeta.changedKeys.indexOf('independentAsrEnabled') !== -1) {
                    const bootDecision = bootMeta.asrDecision || bootMeta;
                    _noteAsrDecision(bootDecision.writeId, bootDecision.writerId, settings.independentAsrEnabled);
                }
                if (
                    bootMeta
                    && (
                        bootMeta.optimizationDecision
                        || bootMeta.changedKeys.indexOf(
                            'voiceInputResourceOptimizationEnabled'
                        ) !== -1
                    )
                ) {
                    const optimizationDecision =
                        bootMeta.optimizationDecision || bootMeta;
                    _noteOptimizationDecision(
                        optimizationDecision.writeId,
                        optimizationDecision.writerId,
                        settings.voiceInputResourceOptimizationEnabled
                    );
                    if (
                        bootMeta.optimizationDecisionPendingSync
                        && typeof settings.voiceInputResourceOptimizationEnabled
                            === 'boolean'
                    ) {
                        _optimizationDecisionPendingSync = true;
                        _dirtySettingsKeys.add(
                            'voiceInputResourceOptimizationEnabled'
                        );
                        _pendingSettingsKeys.add(
                            'voiceInputResourceOptimizationEnabled'
                        );
                        S.settingsHydrated = true;
                        S.voiceInputResourceOptimizationAuthoritative = true;
                    }
                }

                // 迁移逻辑：检测旧版设置并迁移到新字段
                // 如果旧版 proactiveChatEnabled=true 但新字段未定义，则迁移
                let needsSave = false;
                if (settings.proactiveChatEnabled === true) {
                    const hasNewFlags = settings.proactiveVisionChatEnabled !== undefined ||
                    settings.proactiveNewsChatEnabled !== undefined ||
                    settings.proactiveCommunityChatEnabled !== undefined ||
                    settings.proactiveVideoChatEnabled !== undefined ||
                    settings.proactivePersonalChatEnabled !== undefined ||
                    settings.proactiveMusicEnabled !== undefined ||
                    settings.proactiveMemeEnabled !== undefined ||
                    settings.proactiveTheaterInviteEnabled !== undefined;
                    if (!hasNewFlags) {
                        // 根据旧的视觉偏好决定迁移策略
                        if (settings.proactiveVisionEnabled === false) {
                            // 用户之前禁用了视觉，保留偏好并默认启用新闻搭话
                            settings.proactiveVisionEnabled = false;
                            settings.proactiveVisionChatEnabled = false;
                            settings.proactiveNewsChatEnabled = true;
                            settings.proactivePersonalChatEnabled = false;
                            settings.proactiveMusicEnabled = false;
                            settings.proactiveMemeEnabled = false;
                            console.log('迁移旧版设置：保留禁用的视觉偏好，已启用新闻搭话');
                        } else {
                            // 视觉偏好为 true 或 undefined，默认启用视觉搭话
                            settings.proactiveVisionEnabled = true;
                            settings.proactiveVisionChatEnabled = true;
                            settings.proactivePersonalChatEnabled = false;
                            settings.proactiveMusicEnabled = false;
                            settings.proactiveMemeEnabled = false;
                            console.log('迁移旧版设置：已启用视觉搭话和自主视觉');
                        }
                        needsSave = true;
                    }
                }

                // 如果进行了迁移，持久化更新后的设置。走 _writeSharedSettings 带上写入
                // 元数据：迁移发生在水合之前、也不是用户显式改动，其他窗口据此不会把这份
                // 快照里的 independentAsrEnabled 当成一次跨窗口开关翻转
                if (needsSave) {
                    _writeSharedSettings(settings, []);
                }

                // 使用 ?? 运算符提供更好的默认值处理（避免将 false 误判为需要使用默认值）
                S.proactiveChatEnabled = settings.proactiveChatEnabled ?? true;
                S.proactiveVisionEnabled = settings.proactiveVisionEnabled ?? false;
                S.activityContextPromptEnabled = settings.activityContextPromptEnabled ?? true;
                S.proactiveVisionChatEnabled = settings.proactiveVisionChatEnabled ?? true;
                S.proactiveNewsChatEnabled = settings.proactiveNewsChatEnabled ?? false;
                S.proactiveCommunityChatEnabled = settings.proactiveCommunityChatEnabled ?? false;
                S.proactiveVideoChatEnabled = settings.proactiveVideoChatEnabled ?? true;
                S.proactivePersonalChatEnabled = settings.proactivePersonalChatEnabled ?? false;
                S.proactiveMusicEnabled = settings.proactiveMusicEnabled ?? true;
                S.proactiveMemeEnabled = settings.proactiveMemeEnabled ?? true;
                S.proactiveTheaterInviteEnabled = settings.proactiveTheaterInviteEnabled ?? true;
                S.mergeMessagesEnabled = settings.mergeMessagesEnabled ?? false;
                S.focusModeEnabled = settings.focusModeEnabled ?? false;
                S.focusCognitionEnabled = settings.focusCognitionEnabled ?? true;
                S.autoMemoryRecallEnabled = settings.autoMemoryRecallEnabled ?? true;
                S.independentAsrEnabled = settings.independentAsrEnabled ?? false;
                S.voiceInputResourceOptimizationEnabled =
                    settings.voiceInputResourceOptimizationEnabled ?? true;
                S.independentAsrProviderPreference =
                    _normalizeIndependentAsrProviderPreference(
                        settings.independentAsrProviderPreference
                    );
                S.avatarReactionBubbleEnabled = settings.avatarReactionBubbleEnabled ?? true;
                S.avatarBubbleTextEnabled = settings.avatarBubbleTextEnabled ?? true;
                S.slopFilterEnabled = settings.slopFilterEnabled ?? true;
                S.captureSelfUiMaskEnabled = settings.captureSelfUiMaskEnabled ?? true;
                S.visitEnabled = settings.visitEnabled ?? false;
                S.visitVoiceEnabled = settings.visitVoiceEnabled ?? true;
                S.chatTypingEffectEnabled = settings.chatTypingEffectEnabled === true;
                S.chatTypingEffectStyle = _normalizeChatTypingEffectStyle(settings.chatTypingEffectStyle);
                S.proactiveChatInterval = settings.proactiveChatInterval ?? C.DEFAULT_PROACTIVE_CHAT_INTERVAL;
                S.proactiveVisionInterval = settings.proactiveVisionInterval ?? C.DEFAULT_PROACTIVE_VISION_INTERVAL;
                // 回复 token 上限（默认 300 tiktoken tokens；0 = 无限制）
                S.textGuardMaxLength = settings.textGuardMaxLength ?? 300;
                window.textGuardMaxLength = S.textGuardMaxLength;
                // 画质设置
                S.renderQuality = settings.renderQuality ?? getDefaultRenderQuality();
                window.cursorFollowPerformanceLevel = U.mapRenderQualityToFollowPerf(S.renderQuality);
                // 帧率设置（0 = 不限帧 / VSync）
                S.targetFrameRate = settings.targetFrameRate ?? 60;
                // 鼠标跟踪设置（严格转换为布尔值）
                if (typeof settings.mouseTrackingEnabled === 'boolean') {
                    window.mouseTrackingEnabled = settings.mouseTrackingEnabled;
                } else if (typeof settings.mouseTrackingEnabled === 'string') {
                    window.mouseTrackingEnabled = settings.mouseTrackingEnabled === 'true';
                } else {
                    window.mouseTrackingEnabled = true;
                }
                syncMouseTrackingRuntimeManagers();

                // 跟踪模式设置
                if (typeof settings.live2dFullscreenTrackingEnabled === 'boolean') {
                    window.live2dFullscreenTrackingEnabled = settings.live2dFullscreenTrackingEnabled;
                } else if (typeof settings.live2dFullscreenTrackingEnabled === 'string') {
                    window.live2dFullscreenTrackingEnabled = settings.live2dFullscreenTrackingEnabled === 'true';
                }

                if (typeof settings.humanoidLocalTrackingEnabled === 'boolean') {
                    window.humanoidLocalTrackingEnabled = settings.humanoidLocalTrackingEnabled;
                } else if (typeof settings.humanoidLocalTrackingEnabled === 'string') {
                    window.humanoidLocalTrackingEnabled = settings.humanoidLocalTrackingEnabled === 'true';
                }

                // 锁定悬停淡化设置
                if (typeof settings.lockedHoverFadeEnabled === 'boolean') {
                    window.lockedHoverFadeEnabled = settings.lockedHoverFadeEnabled;
                } else if (typeof settings.lockedHoverFadeEnabled === 'string') {
                    window.lockedHoverFadeEnabled = settings.lockedHoverFadeEnabled === 'true';
                } else {
                    window.lockedHoverFadeEnabled = true;
                }

                // 锻造券掉落动画与音效设置
                if (typeof settings.forgeDropEffectsEnabled === 'boolean') {
                    window.forgeDropEffectsEnabled = settings.forgeDropEffectsEnabled;
                } else if (typeof settings.forgeDropEffectsEnabled === 'string') {
                    window.forgeDropEffectsEnabled = settings.forgeDropEffectsEnabled === 'true';
                } else {
                    window.forgeDropEffectsEnabled = true;
                }

                // 点击模型原地颤动反馈设置
                if (typeof settings.modelClickShakeEnabled === 'boolean') {
                    window.modelClickShakeEnabled = settings.modelClickShakeEnabled;
                } else if (typeof settings.modelClickShakeEnabled === 'string') {
                    window.modelClickShakeEnabled = settings.modelClickShakeEnabled === 'true';
                } else {
                    window.modelClickShakeEnabled = true;
                }

                // 同步到运行中的实例
                if (typeof window.live2dManager !== 'undefined' && window.live2dManager && typeof window.live2dManager.setFullscreenTrackingEnabled === 'function') {
                    window.live2dManager.setFullscreenTrackingEnabled(window.live2dFullscreenTrackingEnabled === true);
                }
                if (typeof window.vrmManager !== 'undefined' && window.vrmManager && window.vrmManager._cursorFollow && typeof window.vrmManager._cursorFollow.setLocalTrackingEnabled === 'function') {
                    window.vrmManager._cursorFollow.setLocalTrackingEnabled(window.humanoidLocalTrackingEnabled === true);
                }
                if (typeof window.mmdManager !== 'undefined' && window.mmdManager && window.mmdManager.cursorFollow && typeof window.mmdManager.cursorFollow.setLocalTrackingEnabled === 'function') {
                    window.mmdManager.cursorFollow.setLocalTrackingEnabled(window.humanoidLocalTrackingEnabled === true);
                }

                console.log('已加载设置:', {
                    proactiveChatEnabled: S.proactiveChatEnabled,
                    proactiveVisionEnabled: S.proactiveVisionEnabled,
                    proactiveVisionChatEnabled: S.proactiveVisionChatEnabled,
                    proactiveNewsChatEnabled: S.proactiveNewsChatEnabled,
                    proactiveCommunityChatEnabled: S.proactiveCommunityChatEnabled,
                    proactiveVideoChatEnabled: S.proactiveVideoChatEnabled,
                    proactivePersonalChatEnabled: S.proactivePersonalChatEnabled,
                    mergeMessagesEnabled: S.mergeMessagesEnabled,
                    focusModeEnabled: S.focusModeEnabled,
                    proactiveChatInterval: S.proactiveChatInterval,
                    proactiveVisionInterval: S.proactiveVisionInterval,
                    focusModeDesc: S.focusModeEnabled ? 'AI说话时自动静音麦克风（不允许打断）' : '允许打断AI说话'
                });
            } else {
                // 首次启动：隐私模式按用户地区分流（仅中国地区默认关闭隐私 / vision 开）。
                // 历史上这里挂过隐私默认值实验（privacy_default_off_v2，已退役）和屏幕分享
                // 来源默认值实验（vision_chat_default_off，已合并进 main、默认回到「开」），
                // 现都不再做首启覆写，仅保留地区分流。搭话间隔实验的覆写在下方 branch 决议后做。
                if (_isUserRegionChina()) {
                    S.proactiveVisionEnabled = true;
                }

                // 首次启动默认开启音乐/meme搭话 + 小剧场邀请
                S.proactiveMusicEnabled = true;
                S.proactiveMemeEnabled = true;
                S.activityContextPromptEnabled = true;
                S.proactiveTheaterInviteEnabled = true;
                // 首次启动默认 token 上限 300（tiktoken o200k_base）
                S.textGuardMaxLength = 300;
                window.textGuardMaxLength = 300;

                console.log('未找到保存的设置，使用默认值');
                window.cursorFollowPerformanceLevel = U.mapRenderQualityToFollowPerf(S.renderQuality);
                window.mouseTrackingEnabled = true;
                syncMouseTrackingRuntimeManagers();
                window.live2dFullscreenTrackingEnabled = false;
                window.humanoidLocalTrackingEnabled = false;
                window.lockedHoverFadeEnabled = true;
                window.forgeDropEffectsEnabled = true;
                window.modelClickShakeEnabled = true;

                // 首启专属 marker：告诉下方异步合并块「这次仍在等首次 settings/telemetry
                // 决议」。升级用户走的是 if (saved) 分支不会写这个，于是不会被误判成首启
                try { localStorage.setItem(_FIRST_LAUNCH_PENDING_KEY, '1'); } catch (_) {}
                // 持久化首次启动设置到 localStorage，避免每次重新检测。注意：故意跳过
                // 服务器 POST——loadSettingsFromServer GET 还没拿到 telemetryBranch，
                // 这时把首启本地默认值上行会被自家 GET 当作「云端已有偏好」回读、干扰设置
                // 合并与首启决议时序。等 branch 解析后再做一次完整 saveSettings 推送
                saveSettings({ skipServerSync: true });
            }

        } catch (error) {
            console.error('加载本地设置失败:', error);
            // 出错时也要确保全局变量被初始化
            S.textGuardMaxLength = 300;
            window.textGuardMaxLength = 300;
            window.cursorFollowPerformanceLevel = U.mapRenderQualityToFollowPerf(S.renderQuality);
            window.mouseTrackingEnabled = true;
            syncMouseTrackingRuntimeManagers();
            window.live2dFullscreenTrackingEnabled = false;
            window.humanoidLocalTrackingEnabled = false;
            window.lockedHoverFadeEnabled = true;
            window.forgeDropEffectsEnabled = true;
            window.modelClickShakeEnabled = true;
        }

        // 以下逻辑不依赖本地 JSON 解析结果，始终执行

        // 凝神总开关镜像到 window：设置弹窗（avatar-ui-popup.js）只读 window 全局，
        // 而 window.focusCognitionEnabled 否则仅在 server-merge 命中时才赋值——用户存了
        // 关、reload 时若没触发 merge，window 会是 undefined 让弹窗误显示为开。这里在
        // 每次 loadSettings 末尾从 S 权威镜像一次兜住该时序漏洞。
        window.focusCognitionEnabled = S.focusCognitionEnabled;
        window.autoMemoryRecallEnabled = S.autoMemoryRecallEnabled;
        // 同理：自然表达开关也镜像到 window，避免设置弹窗在 reload 后误显示为开。
        window.slopFilterEnabled = S.slopFilterEnabled;
        window.captureSelfUiMaskEnabled = S.captureSelfUiMaskEnabled;
        window.avatarBubbleTextEnabled = S.avatarBubbleTextEnabled;
        window.visitEnabled = S.visitEnabled;
        window.visitVoiceEnabled = S.visitVoiceEnabled;
        _notifyChatTypingEffectIfChanged();

        // 加载字幕设置（统一从 subtitle-shared store 读取）
        const subtitleStore = window.nekoSubtitleShared;
        const subtitleState = subtitleStore && typeof subtitleStore.getSettings === 'function'
            ? subtitleStore.getSettings()
            : null;
        S.subtitleEnabled = subtitleState ? !!subtitleState.subtitleEnabled : (localStorage.getItem('subtitleEnabled') === 'true');
        S.userLanguage = subtitleState ? subtitleState.userLanguage : (localStorage.getItem('userLanguage') || null);
        _seedSubtitleKnownWriteTokens();

        // 异步：从服务器加载对话设置并合并（不阻塞 UI）
        const _firstLaunchPending = (() => {
            try { return localStorage.getItem(_FIRST_LAUNCH_PENDING_KEY) === '1'; } catch (_) { return false; }
        })();
        // Snapshot the pre-GET settings as the dirty-diff baseline: keys the
        // user changes while the GET is in flight diverge from this snapshot,
        // get recorded in _dirtySettingsKeys, and are preserved by the
        // field-level merge below.
        _settingsBaseline = getConversationSettings();
        // No re-arming of _settingsMergedFromServer here: it already starts
        // false, and once a merge HAS happened the local snapshot holds server
        // truth for untouched keys — a later re-read does not make that
        // knowledge stale enough to justify dropping back to partial writes.
        // Until the first merge lands, POST bodies stay restricted to the
        // user-dirty keys so they cannot overwrite the server-persisted
        // preferences this client has not read yet.
        const mutationVersionAtGetStart = _crossWindowMutationVersion;
        try {
            const mergeSettled = loadSettingsFromServer().then(serverResult => {
                if (!serverResult) return;
                // server GET 成功返回：前端从此持有权威设置视图，标记水合
                // （S.settingsHydrated，见 app-state.js），start_session 握手才允许携带
                // independent_asr_enabled。GET 永久失败时 serverResult 为 null，这里
                // 不会执行——字段保持省略、由后端持久化值兜底，正是期望行为。
                S.settingsHydrated = true;
                // The GET merged server values into S, so independentAsrEnabled
                // now holds either server truth or a user change the field-level
                // merge preserved — authoritative for the handshake either way.
                S.independentAsrAuthoritative = true;
                S.voiceInputResourceOptimizationAuthoritative = true;
                S.independentAsrProviderPreferenceAuthoritative = true;
                // Distinct from the hydration mark above (which a user action
                // also sets, because a user choice is authoritative for the
                // handshake even before any GET): THIS flag means server values
                // were really merged into the local view, which is the only
                // evidence that licenses full-snapshot POSTs. Set before the
                // merge/writeback below so the writeback saveSettings() already
                // posts the converged full snapshot. A serverResult with a
                // telemetry branch but no settings counts too: the server holds
                // no persisted conversation settings at all, so there is
                // nothing a full write could clobber (and the first-launch
                // forced push below depends on it).
                _settingsMergedFromServer = true;
                _syncStoreHydrated(true);
                const serverSnapshotOlderThanCurrent =
                    _isInteger(serverResult.revision)
                    && _isInteger(_conversationSettingsRevision)
                    && serverResult.revision < _conversationSettingsRevision;
                const serverSettings = serverSnapshotOlderThanCurrent
                    ? null
                    : _serverSettingsForMerge(serverResult);
                const telemetryBranch = serverResult.telemetryBranch;
                const rawServerAsrDecision = serverSnapshotOlderThanCurrent
                    ? null
                    : _serverAsrDecision(serverResult);
                const resetReplacesAsrDecision =
                    !serverSnapshotOlderThanCurrent
                    && serverResult.reset === true
                    && serverSettings
                    && typeof serverSettings.independentAsrEnabled === 'boolean'
                    && !_pendingSettingsKeys.has('independentAsrEnabled')
                    && (_crossWindowKeyMutationVersions.independentAsrEnabled || 0)
                        <= mutationVersionAtGetStart;
                if (resetReplacesAsrDecision && typeof serverSettings.independentAsrEnabled === 'boolean') {
                    _rebaseAsrDecisionForReset(
                        rawServerAsrDecision,
                        serverSettings.independentAsrEnabled
                    );
                }
                const serverAsrDecision = serverResult.reset === true
                    ? null
                    : rawServerAsrDecision;
                // A cross-window toggle can reach localStorage before its POST
                // reaches the server. In that window the local decision tuple is
                // newer than the GET snapshot, so the generic field merge must
                // not copy the older server value into S before the decision
                // merge gets a chance to reject it.
                const preserveLocalAsrDecision =
                    !serverSnapshotOlderThanCurrent
                    && serverResult.reset === true
                    ? !resetReplacesAsrDecision
                    : !!(_lastAsrDecision
                    && (!serverAsrDecision
                        || _asrDecisionOutranks(_lastAsrDecision, serverAsrDecision)));
                const serverSnapshotNewerThanCurrent =
                    (!serverSnapshotOlderThanCurrent
                        && serverResult.reset === true)
                    || (_isInteger(serverResult.revision)
                        && _isInteger(_conversationSettingsRevision)
                        && serverResult.revision > _conversationSettingsRevision);
                const shouldAdoptServerVersion =
                    !_isInteger(_conversationSettingsRevision)
                    || (_isInteger(serverResult.revision)
                        && serverResult.revision
                            >= _conversationSettingsRevision);
                if (serverResult.etag && shouldAdoptServerVersion) {
                    _conversationSettingsEtag = serverResult.etag;
                    if (_isInteger(serverResult.revision)) {
                        _conversationSettingsRevision = serverResult.revision;
                    }
                    _SHARED_SETTINGS_KEYS.forEach((key) => {
                        _conversationSettingsEtagKeyMutationVersions[key] =
                            mutationVersionAtGetStart;
                    });
                    if (
                        _isInteger(serverResult.revision)
                        && !_hasUnreconciledCrossWindowMutations()
                    ) {
                        _markReconciledConversationSettingsRevision(serverResult.revision);
                    }
                }
                let hasUpdate = false;
                let shouldReschedule = false;

                // 只要 server 给了 branch，本次首启决议就算完成，清掉 pending marker；下次
                // 启动不再尝试。GET 失败则 marker 留着，下次在线启动重新决议。原本这里还会
                // 对实验组 vision_chat_default_off 把屏幕分享来源（proactiveVisionChatEnabled）
                // 首启默认翻成「关」，现该实验已合并进 main、默认回到控制组「开」（见
                // app-state.js / loadSettings 的 ?? true），故不再做该覆写；marker 决议时序
                // 仍供下方搭话间隔实验覆写使用，情境弹窗 app-context-prompt.js 也靠下方
                // neko:telemetry-branch-resolved 广播判断 settings 已就绪。
                const branchResolutionFinalized = !!(telemetryBranch && _firstLaunchPending);
                if (branchResolutionFinalized) {
                    try { localStorage.removeItem(_FIRST_LAUNCH_PENDING_KEY); } catch (_) {}
                    // 首启决议完后强制 POST 一次：没有 server merge 时 hasUpdate 仍是 false，
                    // 若用户在 60s periodic 之前关掉 app，首启的本地默认值就永远到不了服务器。
                    // 这里 hasUpdate=true 让下方 saveSettings 走完整路径推一次
                    hasUpdate = true;
                    shouldReschedule = true;
                }

                const acceptedSharedSettings: Snapshot = {};
                if (serverSettings) {
                    // Field-level merge (Codex P2): apply server values to the
                    // keys the user never touched, preserve the dirty ones. A
                    // user change during the in-flight GET therefore keeps its
                    // own keys authoritative while every other field still
                    // hydrates from the server — the old whole-merge-drop let
                    // one unrelated toggle turn the entire boot-default
                    // snapshot into the POSTed truth.
                    for (const key of Object.keys(serverSettings)) {
                        if (serverSettings[key] === undefined) continue;
                        if (_pendingSettingsKeys.has(key)) continue;
                        if (_dirtySettingsKeys.has(key)
                            && !serverSnapshotNewerThanCurrent) continue;
                        if ((_crossWindowKeyMutationVersions[key] || 0)
                            > mutationVersionAtGetStart) continue;
                        if (key === 'independentAsrEnabled' && preserveLocalAsrDecision) continue;
                        if (_SHARED_SETTINGS_KEYS.indexOf(key) !== -1
                            || key === 'userLanguage') {
                            acceptedSharedSettings[key] = serverSettings[key];
                            _subtitleBusRolledBaselineKeys.delete(key);
                            _forcedDirtySettingsKeys.delete(key);
                        } else if (S[key] !== serverSettings[key]) {
                            S[key] = serverSettings[key];
                            hasUpdate = true;
                            shouldReschedule = true;
                        }
                    }
                    shouldReschedule = shouldReschedule || hasSharedSchedulingChanges(acceptedSharedSettings);
                    _activeSubtitleSyncContext = { persist: true, serverAuthoritative: true };
                    try {
                        if (applySharedRuntimeSettings(acceptedSharedSettings)) {
                            hasUpdate = true;
                        }
                    } finally {
                        _activeSubtitleSyncContext = null;
                    }
                    // Subtitle bridge mirrors follow the same accepted-key gating so
                    // user-changed or cross-window subtitle preferences survive the merge.
                    if (Object.prototype.hasOwnProperty.call(acceptedSharedSettings, 'subtitleEnabled')
                        && window.subtitleBridge
                        && typeof window.subtitleBridge.setSubtitleEnabled === 'function') {
                        window.subtitleBridge.setSubtitleEnabled(S.subtitleEnabled, {
                            persist: false,
                            source: 'server-settings-boot'
                        });
                    }
                    if (Object.prototype.hasOwnProperty.call(acceptedSharedSettings, 'userLanguage')
                        && window.subtitleBridge
                        && typeof window.subtitleBridge.setUserLanguage === 'function') {
                        window.subtitleBridge.setUserLanguage(S.userLanguage, {
                            persist: false,
                            saveSettings: false,
                            source: 'server-settings-boot'
                        });
                    }
                }
                if (!serverSnapshotOlderThanCurrent
                    && serverResult.reset !== true
                    && serverResult.decisions) {
                    const previousAsr = S.independentAsrEnabled;
                    const adoptedAsrDecision = _adoptServerAsrDecision({
                        settings: serverSettings,
                        decisions: serverResult.decisions
                    });
                    if (adoptedAsrDecision
                        || S.independentAsrEnabled !== previousAsr) {
                        hasUpdate = true;
                        shouldReschedule = true;
                    }
                }

                // A/B 实验组 proactive_interval_40s（全地区）：真·首启时把主动搭话间隔默认值
                // 从控制组 DEFAULT_PROACTIVE_CHAT_INTERVAL（15s）改成 40s。守卫：服务器没存过
                // 间隔偏好、用户在 GET 期间（含其他窗口）没改过、本地仍是控制组默认值。放在
                // 基线滚动之前，覆写值算默认值而不是用户改动。
                const serverHasIntervalPref = !!serverSettings
                    && serverSettings.proactiveChatInterval !== undefined;
                const userTouchedInterval = _dirtySettingsKeys.has('proactiveChatInterval')
                    || _pendingSettingsKeys.has('proactiveChatInterval')
                    || (_crossWindowKeyMutationVersions.proactiveChatInterval || 0)
                        > mutationVersionAtGetStart;
                if (branchResolutionFinalized
                        && !serverSnapshotOlderThanCurrent
                        && telemetryBranch === _PROACTIVE_INTERVAL_AB_BRANCH
                        && !serverHasIntervalPref
                        && !userTouchedInterval
                        && S.proactiveChatInterval === C.DEFAULT_PROACTIVE_CHAT_INTERVAL) {
                    S.proactiveChatInterval = _PROACTIVE_INTERVAL_AB_VALUE;
                    hasUpdate = true;
                    shouldReschedule = true;
                    console.log('[app-settings] A/B 实验组', telemetryBranch, '：主动搭话间隔默认', _PROACTIVE_INTERVAL_AB_VALUE, '秒');
                }

                // Roll the baseline to the merged state BEFORE the writeback
                // save below: server-applied values must not be misattributed
                // as user-dirty by the writeback's own userInitiated diff, while
                // queued/pending user edits preserve their pre-edit baseline so
                // saveSettings() fresh-choice and vision-revocation checks stay intact.
                const prevPendingBaseline = (_settingsBaseline && _pendingSettingsKeys.size > 0)
                    ? Object.assign({}, _settingsBaseline)
                    : null;
                _settingsBaseline = getConversationSettings();
                if (prevPendingBaseline) {
                    for (const key of _pendingSettingsKeys) {
                        if (Object.prototype.hasOwnProperty.call(prevPendingBaseline, key)) {
                            _settingsBaseline[key] = prevPendingBaseline[key];
                        }
                    }
                }

                if (hasUpdate) {
                    console.log('[app-settings] 已从服务器合并对话设置');
                    // 同步 window 镜像变量，防止 saveSettings() 回滚
                    window.proactiveChatEnabled = S.proactiveChatEnabled;
                    window.proactiveVisionEnabled = S.proactiveVisionEnabled;
                    window.activityContextPromptEnabled = S.activityContextPromptEnabled;
                    window.proactiveVisionChatEnabled = S.proactiveVisionChatEnabled;
                    window.proactiveNewsChatEnabled = S.proactiveNewsChatEnabled;
                    window.proactiveCommunityChatEnabled = S.proactiveCommunityChatEnabled;
                    window.proactiveVideoChatEnabled = S.proactiveVideoChatEnabled;
                    window.proactivePersonalChatEnabled = S.proactivePersonalChatEnabled;
                    window.proactiveMusicEnabled = S.proactiveMusicEnabled;
                    window.proactiveMemeEnabled = S.proactiveMemeEnabled;
                    window.proactiveTheaterInviteEnabled = S.proactiveTheaterInviteEnabled;
                    window.mergeMessagesEnabled = S.mergeMessagesEnabled;
                    window.focusModeEnabled = S.focusModeEnabled;
                    window.focusCognitionEnabled = S.focusCognitionEnabled;
                    window.autoMemoryRecallEnabled = S.autoMemoryRecallEnabled;
                    window.avatarReactionBubbleEnabled = S.avatarReactionBubbleEnabled;
                    window.avatarBubbleTextEnabled = S.avatarBubbleTextEnabled;
                    window.slopFilterEnabled = S.slopFilterEnabled;
                    window.captureSelfUiMaskEnabled = S.captureSelfUiMaskEnabled;
                    window.visitEnabled = S.visitEnabled;
                    window.visitVoiceEnabled = S.visitVoiceEnabled;
                    window.proactiveChatInterval = S.proactiveChatInterval;
                    window.proactiveVisionInterval = S.proactiveVisionInterval;
                    window.textGuardMaxLength = S.textGuardMaxLength;
                    // 同步回 localStorage
                    saveSettings({
                        serverMerged: true,
                        serverAuthoritativeKeys: Object.keys(
                            acceptedSharedSettings
                        )
                    });
                    // 重新初始化主动搭话调度器（使用最新标志）
                    if (shouldReschedule) {
                        if (typeof window.appProactive !== 'undefined' && window.appProactive.scheduleProactiveChat) {
                            window.appProactive.scheduleProactiveChat();
                        } else if (typeof window.scheduleProactiveChat === 'function') {
                            window.scheduleProactiveChat();
                        }
                    }
                }

                // An open voice panel decided its local-ASR switch from the boot
                // default; let it re-decide now that every server value is merged
                // into S (dispatching earlier would still show the boot default).
                _dispatchConversationSettingsHydrated();

                // 把 branch 暴露给情境弹窗模块（app-context-prompt.js）并广播 settings-ready
                // 信号——必须放在所有设置合并（server merge + saveSettings）之后。否则被缓存的
                // context 在重放时，_isActionable 会读到合并前的旧 proactiveVisionChatEnabled，
                // 误判该不该弹（Codex P2）。GET 失败 telemetryBranch 为 null 时不挂、不广播，弹窗
                // 模块拿不到「就绪」信号默认不弹（fail-closed，宁可漏弹也不拿未合并设置误弹）。
                if (telemetryBranch) {
                    window.nekoTelemetryBranch = telemetryBranch;
                    window.dispatchEvent(new CustomEvent('neko:telemetry-branch-resolved', {
                        detail: { branch: telemetryBranch },
                    }));
                }
            }).finally(() => {
                // Runs on both the merged and the failed path — which is
                // exactly why it must NOT touch _settingsMergedFromServer: on
                // the failure path (serverResult === null) nothing was merged,
                // so re-enabling full snapshots here would let the next user
                // edit POST the whole boot snapshot and overwrite every
                // untouched persisted preference. The merged path already set
                // the flag inside the callback above, before mergeSettled
                // resolves, so a sync woken by the gate observes it.
                // Settings are now final (merged, or local on a failed GET), and
                // a merge without changes saves nothing: give the switch
                // reconcile its baseline here, so the first switch-off in this
                // window is seen as a change and ends in-flight vision rounds.
                syncSpeechVisionWithSwitches();
            });
            // Gate settings POSTs (bounded) behind the GET+merge so their
            // send-time snapshots carry server truth for untouched fields;
            // the catch keeps the gate non-rejecting if the merge throws.
            _settingsGetGate = Promise.race([
                mergeSettled.catch(() => { }),
                new Promise<void>((resolve) => { setTimeout(resolve, SETTINGS_GET_GATE_TIMEOUT_MS); })
            ]);
        } catch (error) {
            console.error('服务器设置同步启动失败:', error);
            // The GET never got off the ground, so nothing was merged either:
            // _settingsMergedFromServer stays false and POSTs stay dirty-only.
            // (No in-flight read can be clobbered here, but the local snapshot
            // is still pre-merge, so a full write would overwrite server-side
            // preferences with this boot's values just the same.)
            syncSpeechVisionWithSwitches(); // baseline, as in the finally above
        }
    }

    // ======================== 初始化调用 ========================

    function _handleIncomingSharedSettingsEvent(event: SettingsEvent) {
        if (event.key !== 'project_neko_settings' || !event.newValue) return;
        try {
            const settings: Snapshot = JSON.parse(event.newValue);
            // Cross-window independent-ASR flips are authoritative (Codex P2):
            // detect the flip BEFORE applySharedRuntimeSettings mutates S.
            const meta = _readSharedWriteMeta(settings);
            if (event._fromCrossWindowBus && meta && meta.writerId === _SHARED_WRITER_ID) {
                return;
            }
            if (!event._isDeferredReplay && meta && meta.writerId && Number.isFinite(meta.writeId)) {
                const dedupKey = `${meta.writerId}:${meta.writeId}`;
                const transport = event._fromCrossWindowBus ? 'bus' : 'storage';
                if (!_rememberIncomingSnapshotTransport(dedupKey, transport)) {
                    return;
                }
            }
            const writeIdFloorBeforeIncoming = event._isDeferredReplay
                ? _lastSharedWriteId
                : Math.max(
                    _lastSharedWriteId,
                    _lastAppliedSharedWriteId
                );
            const deferredKeys = event._deferredReplayKeys || null;
            const asrReplayWriteFloor = Math.max(
                (_lastAsrDecision && Number.isFinite(_lastAsrDecision.writeId)) ? _lastAsrDecision.writeId : 0,
                (_knownSharedKeyWrites.independentAsrEnabled && Number.isFinite(_knownSharedKeyWrites.independentAsrEnabled.writeId))
                    ? _knownSharedKeyWrites.independentAsrEnabled.writeId
                    : 0
            );
            const asrValueDiffers =
                (!deferredKeys || deferredKeys.has('independentAsrEnabled')) &&
                Object.prototype.hasOwnProperty.call(settings, 'independentAsrEnabled') &&
                S.independentAsrEnabled !== settings.independentAsrEnabled;
            const asrMarkedExplicit = !!meta
                && meta.changedKeys.indexOf('independentAsrEnabled') !== -1;
            const asrWriteIsNewer = !meta
                || (
                    event._isDeferredReplay
                        ? (
                            meta.writeId > asrReplayWriteFloor
                            || (meta.writeId === asrReplayWriteFloor && asrMarkedExplicit)
                        )
                        : (
                            meta.writeId > _lastAppliedSharedWriteId
                            || (meta.writeId === _lastAppliedSharedWriteId && asrMarkedExplicit)
                        )
                );
            // With metadata, a value difference alone proves nothing — every
            // saveSettings() copies independentAsrEnabled into the snapshot.
            // Require the writer to have marked the key as an explicit user
            // change AND the write to be newer than the last one applied here
            // (out-of-order or replayed snapshots must not re-flip a route).
            // An EQUAL id is not supersession, though: two windows saving in
            // the same millisecond before either observed the other's storage
            // event both mint that millisecond (the applied-id floor in
            // _nextSharedWriteId only rises once the other write has been
            // APPLIED here), and a strict `>` would drop whichever arrived
            // second — silently discarding a genuine ASR toggle and leaving
            // this window to stamp the pre-toggle route on its next handshake.
            // Concurrent writes are unordered, so break the tie on INTENT
            // rather than the clock: an explicitly toggled key wins, which
            // makes both delivery orders converge on the user's choice. A
            // strictly OLDER write is still refused, and no new metadata field
            // is involved, so windows on the previous build are unaffected.
            // Metadata-less payloads come from a window still running the
            // previous build: keep the legacy value-difference behaviour so a
            // genuine toggle from such a window is not silently dropped.
            const asrOutranksLocalChoice = !meta || _asrWriteOutranksLocalChoice(meta);
            const asrChangedByOtherWindow = meta
                ? (asrValueDiffers && asrMarkedExplicit && asrWriteIsNewer
                    && asrOutranksLocalChoice)
                : asrValueDiffers;
            const optimizationKey = 'voiceInputResourceOptimizationEnabled';
            const optimizationReplayWriteFloor = Math.max(
                (_lastOptimizationDecision && Number.isFinite(_lastOptimizationDecision.writeId))
                    ? _lastOptimizationDecision.writeId
                    : 0,
                (_knownSharedKeyWrites[optimizationKey] && Number.isFinite(_knownSharedKeyWrites[optimizationKey].writeId))
                    ? _knownSharedKeyWrites[optimizationKey].writeId
                    : 0
            );
            const optimizationValueDiffers =
                (!deferredKeys || deferredKeys.has(optimizationKey)) &&
                Object.prototype.hasOwnProperty.call(settings, optimizationKey)
                && S[optimizationKey] !== settings[optimizationKey];
            const optimizationMarkedExplicit = !!meta
                && meta.changedKeys.indexOf(optimizationKey) !== -1;
            const optimizationWriteIsNewer = !meta
                || (
                    event._isDeferredReplay
                        ? (
                            meta.writeId > optimizationReplayWriteFloor
                            || (
                                meta.writeId === optimizationReplayWriteFloor
                                && optimizationMarkedExplicit
                            )
                        )
                        : (
                            meta.writeId > _lastAppliedSharedWriteId
                            || (
                                meta.writeId === _lastAppliedSharedWriteId
                                && optimizationMarkedExplicit
                            )
                        )
                );
            const optimizationOutranksLocalChoice =
                !meta || _optimizationWriteOutranksLocalChoice(meta);
            // Like independentAsrEnabled, this key is copied into every shared
            // snapshot. With metadata, only an explicit user change may alter
            // another window; otherwise an unhydrated writer's boot default
            // could overwrite a server-merged preference incidentally.
            const optimizationChangedByOtherWindow = meta
                ? (
                    optimizationValueDiffers
                    && optimizationMarkedExplicit
                    && optimizationWriteIsNewer
                    && optimizationOutranksLocalChoice
                )
                : optimizationValueDiffers;
            const optimizationSyncAcknowledgesLocalDecision = !!meta
                && !!meta.optimizationDecision
                && meta.optimizationDecisionPendingSync === false
                && !!_lastOptimizationDecision
                && !_isSharedKeyPendingInStore(_settingsStore(), optimizationKey)
                && meta.optimizationDecision.writeId
                    === _lastOptimizationDecision.writeId
                && meta.optimizationDecision.writerId
                    === _lastOptimizationDecision.writerId
                && meta.optimizationDecision.value
                    === _lastOptimizationDecision.value;
            if (optimizationSyncAcknowledgesLocalDecision) {
                _optimizationDecisionPendingSync = false;
            }
            // The provider choice also rides the start_session handshake, and
            // every save copies it along. Only an explicit change from another
            // window may move it here; an incidental copy (possibly another
            // window's boot default) must not replace this window's value.
            const providerPreferenceKey = 'independentAsrProviderPreference';
            const providerPreferenceReplayWriteFloor = (
                _knownSharedKeyWrites[providerPreferenceKey]
                && Number.isFinite(_knownSharedKeyWrites[providerPreferenceKey].writeId)
            ) ? _knownSharedKeyWrites[providerPreferenceKey].writeId : 0;
            const providerPreferenceValueDiffers =
                (!deferredKeys || deferredKeys.has(providerPreferenceKey)) &&
                Object.prototype.hasOwnProperty.call(settings, providerPreferenceKey)
                && S[providerPreferenceKey] !== settings[providerPreferenceKey];
            const providerPreferenceMarkedExplicit = !!meta
                && meta.changedKeys.indexOf(providerPreferenceKey) !== -1;
            const providerPreferenceWriteIsNewer = !meta
                || (
                    event._isDeferredReplay
                        ? (
                            meta.writeId > providerPreferenceReplayWriteFloor
                            || (
                                meta.writeId === providerPreferenceReplayWriteFloor
                                && providerPreferenceMarkedExplicit
                            )
                        )
                        : (
                            meta.writeId > _lastAppliedSharedWriteId
                            || (
                                meta.writeId === _lastAppliedSharedWriteId
                                && providerPreferenceMarkedExplicit
                            )
                        )
                );
            const providerPreferenceChangedByOtherWindow = meta
                ? (
                    providerPreferenceValueDiffers
                    && providerPreferenceMarkedExplicit
                    && providerPreferenceWriteIsNewer
                )
                : providerPreferenceValueDiffers;
            // A peer's server merge (e.g. another device changed the persisted
            // provider) lists the key as server-authoritative without marking
            // it explicit. Leave such a value to the server-revision check
            // below instead of discarding it here as a stale boot default.
            const providerPreferenceServerAuthoritative = !!meta
                && Number.isInteger(meta.serverRevision)
                && Array.isArray(meta.serverAuthoritativeKeys)
                && meta.serverAuthoritativeKeys.indexOf(providerPreferenceKey) !== -1;
            const providerPreferenceValueIsStale = !!meta
                && providerPreferenceValueDiffers
                && !providerPreferenceChangedByOtherWindow
                && !providerPreferenceServerAuthoritative;
            // A peer's server-merge value may still be dropped by the revision
            // checks below; whether it was adopted is decided after them.
            const providerPreferenceServerCandidate =
                providerPreferenceValueDiffers
                && providerPreferenceServerAuthoritative
                && !providerPreferenceChangedByOtherWindow;
            const activeRouteBeforeSharedVoiceChange = S.voiceChatActive === true
                ? (
                    S.independentAsrActive === true
                    || (
                        S.voiceInputLifecycleState === 'blocked'
                        && S.independentAsrEnabled === true
                    )
                )
                : null;
            // Drop the key from the apply set when the snapshot's ASR value
            // carries neither user intent nor trustworthy server truth: an
            // already-superseded write, or one made before its own window
            // hydrated (pre-merge boot default for every key the user did not
            // touch) while this window already merged the server value. A
            // hydrated writer's non-explicit value still propagates as before,
            // and every other shared key keeps syncing untouched.
            const asrValueIsStale = !!meta
                && !asrChangedByOtherWindow
                && (!asrWriteIsNewer || !asrOutranksLocalChoice
                    || (!meta.asrAuthoritative && S.settingsHydrated === true));
            const optimizationValueIsStale = !!meta
                && optimizationValueDiffers
                && (
                    !optimizationChangedByOtherWindow
                    || !optimizationOutranksLocalChoice
                );
            if (meta && meta.writeId > _lastAppliedSharedWriteId) {
                _lastAppliedSharedWriteId = meta.writeId;
            }
            let incoming = settings;
            if (
                asrValueIsStale
                || optimizationValueIsStale
                || providerPreferenceValueIsStale
            ) {
                incoming = Object.assign({}, settings);
                if (asrValueIsStale) delete incoming.independentAsrEnabled;
                if (optimizationValueIsStale) delete incoming[optimizationKey];
                if (providerPreferenceValueIsStale) {
                    delete incoming[providerPreferenceKey];
                }
            }
            if (meta) {
                for (const key of meta.changedKeys) {
                    if (key === 'independentAsrEnabled') continue;
                    if (!Object.prototype.hasOwnProperty.call(
                        incoming,
                        key
                    )) continue;
                    const localToken = _knownSharedKeyWrites[key];
                    if (_keyTokenPredatesServerFloor(
                        key,
                        meta.knownKeyWrites[key]
                    )
                        || (localToken
                            && !_sharedWriteTokenOutranks(meta, localToken)
                            && !_sharedWriteTokensEqual(meta, localToken))) {
                        if (incoming === settings) {
                            incoming = Object.assign({}, settings);
                        }
                        delete incoming[key];
                    }
                }
            }
            const serverMergePredatesLocalWrite = !!meta
                && meta.changedKeys.length === 0
                && !meta.knownKeyWritesPresent
                && meta.writeId <= writeIdFloorBeforeIncoming;
            if (serverMergePredatesLocalWrite) {
                if (incoming === settings) incoming = Object.assign({}, settings);
                // Compatibility for snapshots written before knownKeyWrites:
                // once this window has written a newer snapshot, an older merge
                // arriving late must not roll confirmed local values back. New
                // peers use the per-key provenance check below instead. ASR
                // keeps its independent decision-tuple ordering above.
                for (const key of _SHARED_SETTINGS_KEYS) {
                    if (key === 'independentAsrEnabled') continue;
                    delete incoming[key];
                }
            }
            if (meta && meta.knownKeyWritesPresent) {
                for (const key of _SHARED_SETTINGS_KEYS) {
                    if (key === 'independentAsrEnabled') continue;
                    if (!Object.prototype.hasOwnProperty.call(incoming, key)) continue;
                    const localToken = _knownSharedKeyWrites[key];
                    const mergeToken = meta.knownKeyWrites[key];
                    const serverAuthoritative =
                        _isInteger(meta.serverRevision)
                        && meta.serverAuthoritativeKeys.indexOf(key) !== -1;
                    if (serverAuthoritative) {
                        if (_serverSnapshotIsOlderForKey(meta, key)) {
                            if (incoming === settings) {
                                incoming = Object.assign({}, settings);
                            }
                            delete incoming[key];
                        }
                        continue;
                    }
                    // The merge envelope may be newer while this particular
                    // field still predates an explicit write already accepted
                    // here. Apply only when the sender's per-key provenance is
                    // at least as new as ours, and the server has not since
                    // confirmed a newer value for the key: a stale window's
                    // unrelated save can carry an old value under the same
                    // token this window holds. A sender that has seen a newer
                    // server revision for the key than this window carries a
                    // server-merged value under the same old token: that
                    // value is newer, not a stale copy.
                    const senderServerRevision = meta.serverKeyRevisions[key];
                    const senderKnowsNewerServer =
                        _isInteger(senderServerRevision)
                        && _isInteger(_knownServerKeyRevisions[key])
                        && senderServerRevision > _knownServerKeyRevisions[key];
                    if (!senderKnowsNewerServer
                        && _keyTokenPredatesServerFloor(key, mergeToken)) {
                        if (incoming === settings) incoming = Object.assign({}, settings);
                        delete incoming[key];
                        continue;
                    }
                    if (localToken
                        && !_sharedWriteTokenOutranks(mergeToken, localToken)
                        && !(mergeToken
                            && mergeToken.writeId === localToken.writeId
                            && mergeToken.writerId === localToken.writerId)) {
                        if (incoming === settings) incoming = Object.assign({}, settings);
                        delete incoming[key];
                    }
                }
            }
            // 逐键水合闸门：发送窗口尚未完成服务端 GET 合并时，只放行其显式编辑键、
            // 服务端权威键或携带明确跨窗来源背书的键，丢弃顺带附带的未水合启动默认值，
            // 防止未水合窗的普通编辑覆盖已水合窗的其余服务端偏好。
            const senderUnhydrated = !!meta && (
                meta.serverMerged === false
                || (meta.serverMerged === null && meta.hydratedPresent && meta.hydrated === false)
            );
            if (senderUnhydrated) {
                for (const key of _SHARED_SETTINGS_KEYS) {
                    if (!Object.prototype.hasOwnProperty.call(incoming, key)) continue;
                    if (meta.changedKeys.indexOf(key) !== -1) continue;
                    const serverAuth = _isInteger(meta.serverRevision)
                        && meta.serverAuthoritativeKeys.indexOf(key) !== -1;
                    if (serverAuth) continue;
                    if (meta.knownKeyWrites && meta.knownKeyWrites[key]) continue;
                    if (meta.serverKeyRevisions && _isInteger(meta.serverKeyRevisions[key])) continue;
                    if (incoming === settings) incoming = Object.assign({}, settings);
                    delete incoming[key];
                }
            }
            if (event._deferredReplayKeys) {
                for (const key of _SHARED_SETTINGS_KEYS) {
                    if (!event._deferredReplayKeys.has(key) && Object.prototype.hasOwnProperty.call(incoming, key)) {
                        if (incoming === settings) incoming = Object.assign({}, settings);
                        delete incoming[key];
                    }
                }
            }
            const storeForSync = _settingsStore();
            if (storeForSync && typeof storeForSync.isPending === 'function') {
                for (const key of _SHARED_SETTINGS_KEYS) {
                    if (!Object.prototype.hasOwnProperty.call(incoming, key)) continue;
                    const aliasPending = (key === 'focusModeEnabled' && storeForSync.isPending('allowInterrupt'))
                        || (key === 'proactiveVisionEnabled' && storeForSync.isPending('privacyMode'));
                    if (storeForSync.isPending(key) || aliasPending) {
                        if (incoming === settings) incoming = Object.assign({}, settings);
                        delete incoming[key];
                        _deferPendingSharedSnapshot(key, settings, !!event._fromCrossWindowBus, meta);
                    }
                }
            }
            const subtitleSharedForSync = window.nekoSubtitleShared;
            if (subtitleSharedForSync && typeof subtitleSharedForSync.isWriteTokenOutranked === 'function') {
                for (const key of ['subtitleEnabled', 'userLanguage']) {
                    if (!Object.prototype.hasOwnProperty.call(incoming, key)) continue;
                    const prov = meta ? _extractSharedKeyProvenance(meta, key) : null;
                    if ((!prov || !prov.isServerAuth) && subtitleSharedForSync.isWriteTokenOutranked(key, prov ? prov.token : null)) {
                        if (incoming === settings) incoming = Object.assign({}, settings);
                        delete incoming[key];
                    }
                }
            }
            const pendingKeysToReassert: string[] = [];
            const supersededPendingKeys: string[] = [];
            if (meta) {
                // Keep this as for...of: static listener-contract tests slice
                // at the first callback terminator.
                for (const key of _pendingSettingsKeys) {
                    // A full snapshot carries incidental copies of every other
                    // key. A sender-declared edit supersedes local pending
                    // intent only when its per-key token is at least as new,
                    // survived subtitle token filtering above, and (for
                    // unconfirmed subtitle keys) actually replaces the local value.
                    const localToken = _knownSharedKeyWrites[key];
                    const incomingIsExplicit =
                        meta.changedKeys.indexOf(key) !== -1;
                    const incomingHasKey = Object.prototype.hasOwnProperty.call(incoming, key);
                    const isSubtitlePendingKey = key === 'subtitleEnabled' || key === 'userLanguage';
                    const incomingSubtitleProv = isSubtitlePendingKey && meta ? _extractSharedKeyProvenance(meta, key) : null;
                    const incomingSubtitleConfirmed = !!(
                        incomingSubtitleProv
                        && (
                            incomingSubtitleProv.isServerAuth
                            || (incomingSubtitleProv.token && _isInteger(incomingSubtitleProv.token.confirmedRevision))
                        )
                    );
                    const incomingSubtitleSameValueUnconfirmed = isSubtitlePendingKey
                        && incomingHasKey
                        && incoming[key] === S[key]
                        && !incomingSubtitleConfirmed;
                    const incomingCanSupersede = incomingIsExplicit
                        && incomingHasKey
                        && (!localToken
                            || _sharedWriteTokenOutranks(meta, localToken)
                            || (meta.writeId === localToken.writeId
                                && meta.writerId === localToken.writerId));
                    if (incomingCanSupersede) {
                        if (incomingSubtitleSameValueUnconfirmed) {
                            // Peer explicitly wrote the same subtitle value without server
                            // confirmation: keep this window's pending POST retry intact
                            // rather than assuming the server already persisted it.
                            continue;
                        }
                        // The other window's newer edit replaces this
                        // window's unsaved one, so it is no longer this
                        // window's to send: the baseline rolls to it below.
                        // Left pending, the next unrelated save would send the
                        // received value out as this window's explicit write.
                        supersededPendingKeys.push(key);
                        continue;
                    }
                    if (!Object.prototype.hasOwnProperty.call(settings, key)) continue;
                    if (incomingHasKey) {
                        if (incoming === settings) incoming = Object.assign({}, settings);
                        delete incoming[key];
                    }
                    pendingKeysToReassert.push(key);
                }
                for (const key of supersededPendingKeys) {
                    _pendingSettingsKeys.delete(key);
                    _forcedDirtySettingsKeys.delete(key);
                    _subtitleBusRolledBaselineKeys.delete(key);
                }
                if (supersededPendingKeys.length > 0 && !_hasPendingServerSync()) {
                    _hasFailedServerSync = false;
                    _hasTutorialDeferredSync = false;
                    _cancelFailedSyncRetry(true);
                }
            }
            const asrAdoptedByOtherWindow = asrChangedByOtherWindow
                && Object.prototype.hasOwnProperty.call(incoming, 'independentAsrEnabled');
            const optimizationAdoptedByOtherWindow = optimizationChangedByOtherWindow
                && Object.prototype.hasOwnProperty.call(incoming, optimizationKey);
            const providerPreferenceAdoptedByOtherWindow = providerPreferenceChangedByOtherWindow
                && Object.prototype.hasOwnProperty.call(incoming, providerPreferenceKey);
            _noteCrossWindowMutations(incoming, meta ? meta.changedKeys : null);
            const shouldReschedule = hasSharedSchedulingChanges(incoming);
            _activeSubtitleSyncContext = _buildSubtitleSyncContextForIncomingEvent(incoming, meta, event);
            const changed = applySharedRuntimeSettings(incoming);
            _activeSubtitleSyncContext = null;
            // Adopted = survived every stale / revision check and was applied.
            // Not this window's handshake authority, but an open voice panel
            // must still reconcile the local-ASR toggle with it. An older
            // snapshot that was dropped must not report a pending change.
            const providerPreferenceAdoptedFromServer =
                providerPreferenceServerCandidate
                && Object.prototype.hasOwnProperty.call(incoming, providerPreferenceKey);
            if (meta) {
                _rememberKnownSharedKeyWrites(meta.knownKeyWrites, incoming);
                _rememberServerKeyRevisions(
                    meta.serverKeyRevisions,
                    incoming
                );
                _rememberSharedKeyWrites(meta.changedKeys, meta, incoming);
                for (const key of meta.serverAuthoritativeKeys) {
                    if (Object.prototype.hasOwnProperty.call(incoming, key)) {
                        _rememberServerKeyRevisions({
                            [key]: meta.serverRevision
                        }, incoming);
                    }
                }
                if (_isInteger(meta.serverRevision)) {
                    if (!_isInteger(_conversationSettingsRevision)
                        || meta.serverRevision > _conversationSettingsRevision) {
                        _conversationSettingsRevision = meta.serverRevision;
                        _conversationSettingsEtag =
                            `"conversation-settings-${meta.serverRevision}"`;
                    }
                    if (meta.serverRevision === _conversationSettingsRevision) {
                        let allServerAuthKeysAdopted = Array.isArray(meta.serverAuthoritativeKeys)
                            && meta.serverAuthoritativeKeys.length > 0;
                        for (const key of meta.serverAuthoritativeKeys) {
                            if (!Object.prototype.hasOwnProperty.call(
                                incoming,
                                key
                            )) {
                                allServerAuthKeysAdopted = false;
                                continue;
                            }
                            _conversationSettingsEtagKeyMutationVersions[key] =
                                _crossWindowKeyMutationVersions[key] || 0;
                        }
                        if (allServerAuthKeysAdopted) {
                            for (const key of _SHARED_SETTINGS_KEYS) {
                                if (!Object.prototype.hasOwnProperty.call(settings, key)) continue;
                                if (meta.serverAuthoritativeKeys.indexOf(key) === -1) {
                                    allServerAuthKeysAdopted = false;
                                    break;
                                }
                            }
                        }
                        if (allServerAuthKeysAdopted && !_hasUnreconciledCrossWindowMutations()) {
                            _markReconciledConversationSettingsRevision(meta.serverRevision);
                        }
                    }
                }
            }
            if (meta && meta.asrDecision
                && Object.prototype.hasOwnProperty.call(
                    incoming,
                    'independentAsrEnabled'
                )
                && incoming.independentAsrEnabled === meta.asrDecision.value) {
                _adoptAsrDecisionTuple(
                    meta.asrDecision,
                    _isInteger(meta.serverRevision)
                );
            }
            // Roll the dirty-diff baseline for every key just adopted from
            // another window. _markUserDirtySettings diffs against this
            // baseline, so without the roll a value this window merely
            // RECEIVED looks like a local user edit on the next unrelated
            // save: the key gets marked dirty, that dirty mark grants
            // S.independentAsrAuthoritative, the key rides out in changedKeys
            // as an explicit toggle other windows then trust, and the still
            // pending settings GET skips it as user-owned. A received value
            // laundered into user intent that way can pin a whole window to a
            // stale ASR route and POST it back over the server's. Keys this
            // window really did touch stay dirty and keep their authority:
            // _dirtySettingsKeys is not changed here.
            // The roll covers dirty keys too. An edit this window already
            // saved (dirty, no longer pending) does not make a later value
            // from another window this window's own: without the roll, the next
            // unrelated save re-marks the key pending and sends the received
            // value out as a fresh explicit write (new write token, kept over
            // the server value on a 412), overwriting a newer change the other
            // window made in the meantime. An unsaved change here (still
            // pending) was dropped from `incoming` above and is reasserted
            // (unless a newer explicit write from the other window superseded
            // it), so it is not rolled: the same rule as the save-time adoption
            // (_adoptUnseenVisionRevocation), where this window's unsaved value
            // stays and a value it merely received is never sent out as its own.
            // for...of rather than a forEach callback on purpose: the
            // callback's closing punctuation would truncate the listener slice
            // that test_cross_window_asr_flip_marks_hydration_and_asr_dirty
            // extracts by string split.
            if (_settingsBaseline) {
                for (const key of _SHARED_SETTINGS_KEYS) {
                    if (!Object.prototype.hasOwnProperty.call(incoming, key) || _pendingSettingsKeys.has(key)) continue;
                    _settingsBaseline[key] = S[key];
                    if (_subtitleBusRolledBaselineKeys.has(key)) {
                        const prov = meta ? _extractSharedKeyProvenance(meta, key) : null;
                        const confirmedOrServer = !!(
                            prov
                            && (
                                prov.isServerAuth
                                || (prov.token && _isInteger(prov.token.confirmedRevision))
                            )
                        );
                        if (confirmedOrServer || _subtitleBusRolledBaselineKeys.get(key) !== S[key]) {
                            _subtitleBusRolledBaselineKeys.delete(key);
                            _forcedDirtySettingsKeys.delete(key);
                        }
                    }
                }
            }
            if (Object.prototype.hasOwnProperty.call(incoming, 'independentAsrEnabled')) {
                if (asrChangedByOtherWindow) {
                    // The writer marked independentAsrEnabled as an explicit user
                    // change (or is a metadata-less legacy window, where a value
                    // difference is the only signal available). Either way this is
                    // a real cross-window toggle, not the incidental copy an
                    // unrelated save carries. Treat it exactly like a local user
                    // change: mark hydration so the next start_session handshake stamps the new
                    // value (app-websocket.js attachStartSessionHandshake gates on
                    // S.settingsHydrated; without it the backend would read the OLD
                    // persisted value while the other window's POST is in flight),
                    // and mark the key dirty so this window's still-pending settings
                    // GET preserves the flip during its field-level merge instead of
                    // overwriting it and POSTing the old value back via
                    // saveSettings(). Deliberately no
                    // POST from here: the originating window owns persistence, and a
                    // receiving-window POST would duplicate writes and loop storage
                    // events. Other shared keys stay non-authoritative — they never
                    // reach the handshake, and marking hydration for them would let
                    // a first-launch write in another window arm this window's
                    // periodic sync with non-authoritative boot values.
                    S.settingsHydrated = true;
                    _dirtySettingsKeys.add('independentAsrEnabled');
                    S.independentAsrAuthoritative = true;
                    if (meta) {
                        const adopted = meta.asrDecision || meta;
                        _noteAsrDecision(adopted.writeId, adopted.writerId, settings.independentAsrEnabled);
                    }
                }
            }
            if (Object.prototype.hasOwnProperty.call(incoming, optimizationKey)) {
                if (optimizationChangedByOtherWindow) {
                    // Preserve a genuine cross-window toggle across this window's
                    // still-pending server merge without granting unrelated fields
                    // handshake authority or emitting a duplicate POST.
                    S.settingsHydrated = true;
                    S.voiceInputResourceOptimizationAuthoritative = true;
                    _dirtySettingsKeys.add(optimizationKey);
                    _optimizationDecisionPendingSync = !meta
                        || meta.optimizationDecisionPendingSync;
                    if (meta) {
                        const adopted = meta.optimizationDecision || meta;
                        _noteOptimizationDecision(
                            adopted.writeId,
                            adopted.writerId,
                            settings[optimizationKey]
                        );
                    }
                }
            }
            if (Object.prototype.hasOwnProperty.call(incoming, providerPreferenceKey)) {
                if (providerPreferenceChangedByOtherWindow) {
                    // A real cross-window provider choice: authoritative for this
                    // window's next handshake, and preserved across its pending GET.
                    S.settingsHydrated = true;
                    S.independentAsrProviderPreferenceAuthoritative = true;
                    _dirtySettingsKeys.add(providerPreferenceKey);
                }
            }
            if (
                asrAdoptedByOtherWindow
                || optimizationAdoptedByOtherWindow
                || providerPreferenceAdoptedByOtherWindow
                || providerPreferenceAdoptedFromServer
            ) {
                const targetEpoch = (Number(S.voiceSessionStartEpoch) || 0) + 1;
                if (
                    asrAdoptedByOtherWindow
                    && (
                        S.voiceSettingsPendingUntilEpoch !== targetEpoch
                        || S.pendingVoiceRouteIndependentAsr === null
                    )
                ) {
                    S.pendingVoiceRouteIndependentAsr =
                        activeRouteBeforeSharedVoiceChange;
                }
                S.voiceSettingsPendingUntilEpoch = targetEpoch;
                window.dispatchEvent(new CustomEvent(
                    'neko:voice-settings-pending-changed'
                ));
            }
            stopVisionAfterPrivacyEnabled();
            syncSpeechVisionWithSwitches();
            if (changed && shouldReschedule && typeof window.scheduleProactiveChat === 'function') {
                window.scheduleProactiveChat();
            }
            if (event._fromCrossWindowBus) {
                _mirrorBusSnapshotToIsolatedStorage(
                    settings,
                    incoming,
                    meta
                );
            }
            if (pendingKeysToReassert.length > 0 && !(meta && meta.pendingRecovery)) {
                // A server-merge broadcast can have been built before this
                // window's latest pending edit reached its sender. Restore the
                // local full snapshot without claiming a NEW user edit. Mark it
                // as a one-hop recovery: another pending window still filters
                // its own values, but does not answer with another recovery and
                // start a localStorage ping-pong. The already queued user sync
                // remains the sole server writer.
                saveSettings({
                    skipServerSync: true,
                    serverMerged: true,
                    pendingRecovery: true
                });
            }
        } catch (error) {
            console.warn('[app-settings] 跨窗口设置同步失败:', error);
        } finally {
            _activeSubtitleSyncContext = null;
        }
    }

    window.addEventListener('storage', _handleIncomingSharedSettingsEvent);
    _ensureSettingsSyncBus();

    // 网络恢复、页面重新可见或首页教程抑制结束时仅补发已水合且此前 POST 失败的待同步设置；
    // 页面隐藏前主动 flush 尚未落盘的防抖队列，避免关页丢写入。
    if (typeof window.addEventListener === 'function') {
        const retryFailedSyncOnResume = function () {
            if (!_canRetryFailedServerSync()) return;
            _cancelFailedSyncRetry(true);
            syncSettingsToServer({ isRetry: true });
        };
        window.addEventListener('online', retryFailedSyncOnResume);
        window.addEventListener('neko:home-tutorial-features-suppressed', function (event) {
            const detail = (event as CustomEvent<{ active?: boolean }>)?.detail;
            if (!detail || detail.active !== false) return;
            if (_isHomeTutorialSuppressionActive()) return;
            if (!(_hasFailedServerSync || _hasTutorialDeferredSync)) return;
            if (!_canFlushPendingServerSync()) return;
            _hasTutorialDeferredSync = false;
            _cancelFailedSyncRetry(true);
            syncSettingsToServer({ isPendingFlush: true });
        });
        const subtitleSettingsEventName = (
            window.nekoSubtitleShared && typeof window.nekoSubtitleShared.SETTINGS_EVENT === 'string'
        ) ? window.nekoSubtitleShared.SETTINGS_EVENT : 'neko-subtitle-settings-change';
        window.addEventListener(subtitleSettingsEventName, function (event) {
            const detail = (event as CustomEvent<SubtitleChange>)?.detail;
            if (!detail || (detail.source !== 'subtitle-bus-sync' && detail.source !== 'subtitle-storage-sync')) {
                return;
            }
            const changedKeys = Array.isArray(detail.changedKeys) ? detail.changedKeys : [];
            const state = detail.state && typeof detail.state === 'object' ? detail.state : null;
            if (!state || !changedKeys.length) return;
            const appliedKeys: string[] = [];
            const storeNotifyKeys: string[] = [];
            let removedPending = false;
            const incomingTokens = detail.keyWriteTokens && typeof detail.keyWriteTokens === 'object'
                ? detail.keyWriteTokens
                : null;
            for (const key of ['subtitleEnabled', 'userLanguage']) {
                if (changedKeys.indexOf(key) === -1) continue;
                if (!Object.prototype.hasOwnProperty.call(state, key)) continue;
                const rawToken = incomingTokens && Object.prototype.hasOwnProperty.call(incomingTokens, key)
                    ? incomingTokens[key]
                    : null;
                const normalizedToken = (
                    rawToken
                    && typeof rawToken === 'object'
                    && typeof rawToken.writeId === 'number'
                    && Number.isFinite(rawToken.writeId)
                    && rawToken.writeId >= 0
                )
                    ? {
                        writeId: Math.floor(rawToken.writeId),
                        writerId: typeof rawToken.writerId === 'string' ? rawToken.writerId : ''
                    }
                    : null;
                const existingToken = _knownSharedKeyWrites[key];
                if (existingToken && (!normalizedToken || _sharedWriteTokenOutranks(existingToken, normalizedToken))) {
                    continue;
                }
                const valueChanged = S[key] !== state[key];
                appliedKeys.push(key);
                if (valueChanged) {
                    storeNotifyKeys.push(key);
                }
                S[key] = state[key];
                if (_settingsBaseline && (valueChanged || !_pendingSettingsKeys.has(key))) {
                    _settingsBaseline[key] = state[key];
                }
                if (valueChanged) {
                    _subtitleBusRolledBaselineKeys.set(key, state[key]);
                    _forcedDirtySettingsKeys.delete(key);
                    if (_pendingSettingsKeys.delete(key)) {
                        removedPending = true;
                    }
                }
                if (normalizedToken && _sharedWriteTokenOutranks(normalizedToken, existingToken)) {
                    // Store as an unconfirmed write token (without confirmedRevision):
                    // _confirmedValueSupersededOnServer stays false (won't treat this
                    // newer subtitle write as superseded by an older server revision),
                    // while _serverSnapshotIsOlderForKey still shields it against
                    // delayed same-revision server-authoritative snapshots from peers.
                    _knownSharedKeyWrites[key] = normalizedToken;
                }
            }
            if (appliedKeys.length > 0) {
                _noteCrossWindowMutations(state, appliedKeys);
            }
            if (
                storeNotifyKeys.length > 0
                && (detail.source === 'subtitle-bus-sync' || detail.source === 'subtitle-storage-sync')
            ) {
                const store = _settingsStore();
                if (store && typeof store.notifyExternalChange === 'function') {
                    for (const key of storeNotifyKeys) {
                        try { store.notifyExternalChange(key); } catch (_) { }
                    }
                }
            }
            if (removedPending && !_hasPendingServerSync()) {
                _hasFailedServerSync = false;
                _hasTutorialDeferredSync = false;
                _cancelFailedSyncRetry(true);
            }
        });
        window.addEventListener('pagehide', function () {
            flushDebouncedSave();
        });
    }
    if (typeof document !== 'undefined' && document && typeof document.addEventListener === 'function') {
        document.addEventListener('visibilitychange', function () {
            if (document.visibilityState !== 'visible') return;
            if (!_canRetryFailedServerSync()) return;
            _cancelFailedSyncRetry(true);
            syncSettingsToServer({ isRetry: true });
        });
    }

    // 加载设置
    loadSettings();

    // ======================== 启动后调度 ========================

    /**
     * 初始化后启动主动搭话调度器
     * 需要在其他模块加载完成后由 app.js 主调度器调用
     * 或在 DOMContentLoaded / 入口处调用
     */
    function initProactiveChatScheduler() {
        // 防止重复初始化
        if (S._proactiveSchedulerInitialized) {
            console.log('[主动搭话] 调度器已初始化，跳过重复调用');
            return;
        }
        
        // 加载麦克风设备选择
        if (typeof window.appAudioCapture !== 'undefined' && window.appAudioCapture.loadSelectedMicrophone) {
            window.appAudioCapture.loadSelectedMicrophone();
        } else if (typeof window.loadSelectedMicrophone === 'function') {
            window.loadSelectedMicrophone();
        }

        // 加载麦克风增益设置
        if (typeof window.appAudioCapture !== 'undefined' && window.appAudioCapture.loadMicGainSetting) {
            window.appAudioCapture.loadMicGainSetting();
        } else if (typeof window.loadMicGainSetting === 'function') {
            window.loadMicGainSetting();
        }

        // 加载降噪设置
        if (typeof window.appAudioCapture !== 'undefined' && window.appAudioCapture.loadNoiseReductionSetting) {
            window.appAudioCapture.loadNoiseReductionSetting();
        }

        // 加载扬声器音量设置
        if (typeof window.appAudioPlayback !== 'undefined' && window.appAudioPlayback.loadSpeakerVolumeSetting) {
            window.appAudioPlayback.loadSpeakerVolumeSetting();
        } else if (typeof window.loadSpeakerVolumeSetting === 'function') {
            window.loadSpeakerVolumeSetting();
        }

        // 加载播放设备选择；默认显式使用 Chromium 的 default 多媒体输出，
        // 不使用 communications 默认语音通话设备。
        if (typeof window.appAudioPlayback !== 'undefined' && window.appAudioPlayback.loadSelectedSpeaker) {
            window.appAudioPlayback.loadSelectedSpeaker();
        } else if (typeof window.loadSelectedSpeaker === 'function') {
            window.loadSelectedSpeaker();
        }

        // 如果已开启主动搭话且选择了搭话方式，立即启动定时器
        if (S.proactiveChatEnabled && (S.proactiveVisionChatEnabled || S.proactiveNewsChatEnabled || S.proactiveCommunityChatEnabled || S.proactiveVideoChatEnabled || S.proactivePersonalChatEnabled || S.proactiveMusicEnabled || S.proactiveMemeEnabled || S.proactiveTheaterInviteEnabled)) {
            // 主动搭话启动自检
            console.log('========== 主动搭话启动自检 ==========');
            console.log('[自检] proactiveChatEnabled: ' + S.proactiveChatEnabled);
            console.log('[自检] proactiveVisionChatEnabled: ' + S.proactiveVisionChatEnabled);
            console.log('[自检] proactiveNewsChatEnabled: ' + S.proactiveNewsChatEnabled);
            console.log('[自检] proactiveCommunityChatEnabled: ' + S.proactiveCommunityChatEnabled);
            console.log('[自检] proactiveVideoChatEnabled: ' + S.proactiveVideoChatEnabled);
            console.log('[自检] proactivePersonalChatEnabled: ' + S.proactivePersonalChatEnabled);
            console.log('[自检] proactiveMusicEnabled: ' + S.proactiveMusicEnabled);
            console.log('[自检] proactiveMemeEnabled: ' + S.proactiveMemeEnabled);
            console.log('[自检] proactiveTheaterInviteEnabled: ' + S.proactiveTheaterInviteEnabled);
            console.log('[自检] localStorage设置: ' + (localStorage.getItem('project_neko_settings') ? '已存在' : '不存在'));

            // 检查WebSocket连接状态
            var wsStatus = S.socket ? S.socket.readyState : undefined;
            console.log('[自检] WebSocket状态: ' + wsStatus + ' (1=OPEN, 0=CONNECTING, 2=CLOSING, 3=CLOSED)');

            if (typeof window.appProactive !== 'undefined' && window.appProactive.scheduleProactiveChat) {
                window.appProactive.scheduleProactiveChat();
            } else if (typeof window.scheduleProactiveChat === 'function') {
                window.scheduleProactiveChat();
            }
            console.log('========== 主动搭话启动自检完成 ==========');
        } else {
            console.log('[App] 主动搭话未满足启动条件，跳过调度器启动:');
            console.log('  - proactiveChatEnabled: ' + S.proactiveChatEnabled);
            console.log('  - 任意搭话模式启用: ' + (S.proactiveVisionChatEnabled || S.proactiveNewsChatEnabled || S.proactiveCommunityChatEnabled || S.proactiveVideoChatEnabled || S.proactivePersonalChatEnabled || S.proactiveMusicEnabled || S.proactiveMemeEnabled || S.proactiveTheaterInviteEnabled));
        }

        // 所有步骤完成后，最后才设置初始化成功的标志
        S._proactiveSchedulerInitialized = true;
    }

    // ======================== 导出 ========================

    const mod: SettingsApi = {
        saveSettings,
        markUserDirtySettingsKeys,
        scheduleDebouncedSave,
        flushDebouncedSave,
        cancelDebouncedSave,
        connectCrossWindowBus: _ensureSettingsSyncBus,
        visionConsentForBackend,
        sharedSwitchRevokedElsewhere,
        loadSettings,
        syncSettingsToServer,
        refreshFromServer,
        getConversationSettings,
        initProactiveChatScheduler,
        _isUserRegionChina,
    };
    window.appSettings = mod;

    // 与权威 NekoSettingsStore 共享持久化与水合状态桥接（未加载 store 的页面安全跳过）
    const store = _settingsStore();
    if (store && typeof store.bindPersistenceBridge === 'function') {
        store.bindPersistenceBridge({
            isServerMerged: () => _settingsMergedFromServer === true,
            isHydrated: () => S.settingsHydrated === true,
            getDirtyKeys: () => Array.from(_dirtySettingsKeys),
            getPendingPersistenceKeys: () => Array.from(_pendingSettingsKeys),
            save: (options) => saveSettings(options),
            scheduleDebouncedSave,
            flushDebouncedSave,
            cancelDebouncedSave,
            syncToServer: (options) => syncSettingsToServer(options)
        });
        if (typeof store.connectCrossWindowBus === 'function') {
            store.connectCrossWindowBus();
        }
    }

    // 暴露到全局作用域，供 live2d.js 等其他模块调用（向后兼容）
    window.saveNEKOSettings = saveSettings;
}
