/**
 * 主页模块
 * 负责初始化主页相关功能，包括页面配置加载、VRM 路径缓存等
 */
// 页面配置 - 从 URL 或 API 获取
let lanlan_config = {
    lanlan_name: ""
};

const RESERVED_PAGE_PATHS = new Set([
    'api',
    'chat',
    'chat_full',
    'focus',
    'static',
    'templates',
    'toast',
    'web_chat_compact',
]);

function isReservedPagePath(pathname) {
    const pathParts = String(pathname || '').split('/').filter(Boolean);
    return pathParts.length > 0 && RESERVED_PAGE_PATHS.has(pathParts[0]);
}

const roleWindowsEnabled = window.document?.documentElement?.dataset?.nekoRoleRuntime === '1';

function explicitPageCharacterName() {
    const fromQuery = new URLSearchParams(window.location.search || '').get('lanlan_name');
    if (fromQuery) return roleWindowsEnabled ? fromQuery.trim() : fromQuery;
    const pathParts = String(window.location.pathname || '').split('/').filter(Boolean);
    if (!pathParts.length || RESERVED_PAGE_PATHS.has(pathParts[0])) return '';
    try {
        const name = decodeURIComponent(pathParts[0]);
        return roleWindowsEnabled ? name.trim() : name;
    } catch (_) { return ''; }
}

// A named preview still follows the default unless the window opts in.
// Pinning is local to this document and never writes the default character.
function pageRoleBinding() {
    const query = roleWindowsEnabled ? new URLSearchParams(window.location?.search || '') : null;
    const pin = query?.get('pin_role') === '1';
    let pinnedName = pin ? explicitPageCharacterName() : '';
    const ids = query?.getAll('character_uid') || [];
    const pinnedUid = pinnedName && ids.length === 1 && /^[0-9a-f]{32}$/.test(ids[0]) ? ids[0] : '';
    let leaving = false;

    function renamedUrl(name) {
        const { pathname, search, hash } = window.location;
        const params = new URLSearchParams(search);
        params.set('lanlan_name', name);
        // Canonicalize a /<role> preview so the old name is gone from the path, too.
        return (isReservedPagePath(pathname) ? pathname : '/') + '?' + params + (hash || '');
    }

    // Called after a rejected snapshot or socket, never on the normal send path.
    // A missing broadcast may leave this tab holding a name which has been reused.
    async function recover(isCurrent = () => true) {
        if (leaving || !pinnedName) return leaving;
        const previous = pinnedName;
        if (pinnedUid) {
            let roles;
            try {
                roles = (await readPageSnapshot('/api/characters', { timeoutMs: 5000 }))?.['猫娘'];
            } catch (_) {
                return false; // transient failure: leave ordinary reconnect in charge
            }
            if (leaving || previous !== pinnedName || !isCurrent()) return true;
            if (!roles) return false;
            const matches = Object.keys(roles).filter(name => roles[name]?._reserved?.character_uid === pinnedUid);
            if (matches.length === 1) {
                if (matches[0] === previous) return false;
                leaving = true;
                window.location.replace(renamedUrl(matches[0]));
                return true;
            }
        }
        // Name-only bookmarks, missing roles and ambiguous IDs require a new choice.
        leaving = true;
        // The alert may stay open. Stop a pending socket wait before showing it.
        lanlan_config.lanlan_name ??= '';
        const key = 'character.pinnedRoleUnavailable';
        const fallback = '无法确认这个窗口原来绑定的角色，请从角色卡重新选择。';
        const message = window.t?.(key, { defaultValue: fallback });
        await window.showAlert?.(message && message !== key ? message : fallback);
        window.location.replace('/character_card_manager');
        return true;
    }

    return Object.freeze({
        get pinnedName() { return pinnedName; },
        get leaving() { return leaving; },
        pinnedUid,
        recover,
        accepts(name) { return !leaving && (!pinnedName || name === pinnedName); },
        prepareRename(oldName, newName, uid, predecessor) {
            if (leaving || !pinnedName || !newName || oldName === newName || !uid || uid !== pinnedUid) return null;
            // A successor may only extend the exact in-flight role. On replay
            // there is no predecessor, so re-check the committed pin and UID.
            if (!predecessor && oldName !== pinnedName) return null;
            const identity = predecessor || window.appChatAvatarState?.getIdentity?.();
            if (identity?.name !== oldName || identity.uid !== uid) return null;
            // Wait for both the switch revision and the loaded target UID to match.
            return () => {
                window.history.replaceState(window.history.state, '', renamedUrl(newName));
                pinnedName = newName;
            };
        },
    });
}
window.nekoWindowRole = pageRoleBinding();
if (window.nekoWindowRole.pinnedName) {
    // The page sets a role-specific title. Later translations must not replace it with the generic app name.
    window.document?.querySelector?.('title[data-i18n="app.title"]')?.removeAttribute('data-i18n');
}

function pageNeedsModelSnapshotSettlement() {
    const pathname = String(window.location.pathname || '');
    if (explicitPageCharacterName()) return true;
    const first = pathname.split('/').filter(Boolean)[0] || '';
    return !first || first === 'web_chat_compact';
}
window.lanlan_config = lanlan_config;
let cubism4Model = "";
let vrmModel = "";
let pinnedPageModelSnapshot = null;
let stampedDesktopVrmSnapshot = null;
window.isAcceptedStampedDesktopVrmSnapshot = (name, revision, path) => stampedDesktopVrmSnapshot?.name === name
    && stampedDesktopVrmSnapshot.revision === revision && stampedDesktopVrmSnapshot.path === path;

window.isAcceptedPinnedPageModelSnapshot = (renderer, name, path) => name === explicitPageCharacterName()
    && pinnedPageModelSnapshot?.renderer === renderer
    && pinnedPageModelSnapshot.name === name && pinnedPageModelSnapshot.path === path;

// VRM 路径配置缓存（从后端获取）
let VRM_PATHS_CACHE = {
    user_vrm: '/user_vrm',
    static_vrm: '/static/vrm'
};

// 初始化 VRM 路径配置（使用默认值，等待 vrm-init.js 的 fetchVRMConfig 完成）
function loadVRMPathsConfig() {
    // 初始化 window.VRM_PATHS（使用默认值，供 window.convertVRMModelPath 使用）
    window.VRM_PATHS = window.VRM_PATHS || {
        user_vrm: '/user_vrm',
        static_vrm: '/static/vrm',
        isLoaded: false
    };

    // 使用事件机制等待 vrm-init.js 中的 fetchVRMConfig 完成
    const handleVRMPathsLoaded = (event) => {
        const paths = event.detail?.paths || window.VRM_PATHS;
        if (paths && paths.user_vrm && paths.static_vrm) {
            VRM_PATHS_CACHE = {
                user_vrm: paths.user_vrm,
                static_vrm: paths.static_vrm
            };
            window.VRM_PATHS.isLoaded = true;
        }
        window.removeEventListener('vrm-paths-loaded', handleVRMPathsLoaded);
    };

    // 监听配置加载完成事件
    window.addEventListener('vrm-paths-loaded', handleVRMPathsLoaded);

    // 如果配置已经加载（事件可能已经派发），立即处理
    if (window.VRM_PATHS && window.VRM_PATHS.isLoaded) {
        handleVRMPathsLoaded({ detail: { paths: window.VRM_PATHS } });
    } else {
        // 超时保护：如果 5 秒后仍未加载，使用默认值
        setTimeout(() => {
            if (!window.VRM_PATHS?.isLoaded) {
                console.warn('[主页] VRM 路径配置加载超时，使用默认值');
                window.removeEventListener('vrm-paths-loaded', handleVRMPathsLoaded);
            }
        }, 5000);
    }
}

// 同步设置默认值（不阻塞页面加载）
loadVRMPathsConfig();

function validPageSwitchRevision(value) {
    return Number.isSafeInteger(value) && value > 0 ? value : 0;
}

let pageSwitchRevisionHighWater = validPageSwitchRevision(window.lanlan_config?.switch_revision);

function rememberPageSwitchRevision(value) {
    pageSwitchRevisionHighWater = Math.max(pageSwitchRevisionHighWater, validPageSwitchRevision(value));
    return pageSwitchRevisionHighWater;
}

function latestPageSwitchRevision() {
    rememberPageSwitchRevision(window.lanlan_config?.switch_revision);
    rememberPageSwitchRevision(window.appState?._latestCatgirlSwitchRevision);
    return pageSwitchRevisionHighWater;
}

// A named preview can publish revision zero without erasing an earlier committed receipt.
window.getPageSwitchRevision = latestPageSwitchRevision;

// Avatar eligibility follows the applied identity, not the receipt high-water
// (which can already include a queued or failed switch).
let pageAvatarIdentity = null;
function applyReadyPendingIpcAvatar(retireUnversioned = false) {
    const avatar = window.__nekoPendingAvatar;
    if (!avatar) return;
    const identity = avatar.identity;
    if (identity?.name && (!pageAvatarIdentity || identity.revision > pageAvatarIdentity.revision)) return;
    // Unversioned Guide relay data can fill the same displayed identity, but
    // cannot survive an authoritative change. Positive stamps must match exactly.
    if (!identity?.name || identity.name !== pageAvatarIdentity.name
        || (identity.revision < pageAvatarIdentity.revision && (identity.revision || retireUnversioned))) {
        delete window.__nekoPendingAvatar;
        return;
    }
    const target = window.appChatAvatar;
    if (typeof target?.setExternalAvatar !== 'function') return;
    delete window.__nekoPendingAvatar;
    const accepted = pageAvatarIdentity;
    return target.setExternalAvatar(avatar.dataUrl, avatar.modelType, {
        ...avatar,
        // A named preview may project config revision zero without changing
        // the already accepted avatar actor. Follow the same authority.
        isCurrentIdentity: () => pageAvatarIdentity?.name === accepted.name
            && pageAvatarIdentity.revision === accepted.revision,
    });
}

async function restorePendingIpcAvatar(retireUnversioned = false) {
    try { await applyReadyPendingIpcAvatar(retireUnversioned); }
    catch (error) { console.warn('[chat-avatar] Could not restore the pending IPC avatar:', error); }
}

function reconcilePendingIpcAvatar(name, revision) {
    const previous = pageAvatarIdentity;
    // A revision-zero snapshot in a pinned preview still confirms the preview's
    // already accepted portrait identity, not a change of the current character.
    if (!revision && previous?.name === name && explicitPageCharacterName() === name) {
        revision = previous.revision;
    }
    pageAvatarIdentity = { name, revision };
    restorePendingIpcAvatar(previous?.name !== name || previous?.revision !== revision);
}
window.reconcilePendingIpcAvatar = reconcilePendingIpcAvatar;
window.restorePendingIpcAvatar = restorePendingIpcAvatar;

// Stamp checks happen before any model/DOM writes. If a live switch already owns
// the runtime, use its existing pending/rollback path instead of racing its model load.
function handoffPageSnapshotToSwitch(name, revision, modelBoot = null, explicitPreview = false) {
    const state = window.appState;
    const retryHandoff = modelBoot?.retryHandoff;
    const recover = !!retryHandoff && retryHandoff.name === name && revision >= retryHandoff.revision;
    // A late IPC bootstrap can outlive a switch that mounted an older revision
    // of the same role. A receipt/config revision alone does not own its model.
    const replaceOlderRenderer = !!modelBoot
        && window.appCharacter?.hasCommittedPageModel?.(name, revision, { olderThan: true });
    // Serialize a named preview with the first in-flight switch too: even
    // without a mounted owner, that switch can still publish or roll back.
    const previewTakeover = explicitPreview && (state?.isSwitchingCatgirl
        || window.appCharacter?.hasOtherCommittedPageModel?.(name));
    const orderedHandoff = revision && (recover || replaceOlderRenderer || state?.isSwitchingCatgirl
        || (latestPageSwitchRevision() && name !== window.lanlan_config?.lanlan_name)
        || window.appCharacter?.needsCurrentCharacterRecovery?.(name, { fromSnapshot: true }));
    if (name && typeof window.handleCatgirlSwitch === 'function' && (previewTakeover || orderedHandoff)) {
        return Promise.resolve(window.handleCatgirlSwitch(name, window.lanlan_config?.lanlan_name || '', {
            switchRevision: revision, ...((recover || replaceOlderRenderer || previewTakeover) ? { forceReload: true } : {})
        })).then(applied => {
            const pending = state?._pendingCatgirlSwitch;
            const pendingRevision = validPageSwitchRevision(pending?.switchRevision);
            // A same-name live successor can finish boot, but wait for its
            // actual revision rather than treating it as the zero preview.
            const queued = applied !== true && pending?.newCatgirl === name
                && (pendingRevision === revision || (previewTakeover && pendingRevision > revision))
                ? { name, revision: pendingRevision } : null;
            return { applied: applied === true, queued };
        });
    }
    return null;
}

function publishPinnedPreviewRevision(name, revision) {
    const config = window.lanlan_config;
    if (revision === 0 && config?.lanlan_name === name && explicitPageCharacterName() === name
        && window.appCharacter?.hasCommittedPageModel?.(name, 0, { pinnedPreview: true })) {
        rememberPageSwitchRevision(config.switch_revision);
        config.switch_revision = revision;
    }
}

function queuedPageSwitchMatches(name, revision) {
    const pending = window.appState?._pendingCatgirlSwitch;
    return pending?.newCatgirl === name && validPageSwitchRevision(pending.switchRevision) === revision;
}

function pageSwitchIntentApplied(name, revision) {
    if (revision === 0) {
        const currentRevision = validPageSwitchRevision(window.lanlan_config?.switch_revision);
        return !!(window.appCharacter?.hasCommittedPageModel?.(name, 0, { pinnedPreview: true })
            || (currentRevision && window.appCharacter?.hasCommittedPageModel?.(name, currentRevision)));
    }
    return window.lanlan_config?.lanlan_name === name
        && latestPageSwitchRevision() >= revision
        && !window.appCharacter?.needsCurrentCharacterRecovery?.(
            name, { fromSnapshot: true, switchRevision: revision }
        );
}

function retirePageModelBootstrap(expected) {
    if (expected && window.__nekoPageModelConfigPending === expected) {
        window.__nekoPageModelConfigPending = null;
        expected.retire?.();
    }
}

async function waitForQueuedPageHandoff(name, revision, expected, pinnedPreview = expected?.pinned && revision === 0) {
    const deadline = Date.now() + 46000;
    const hasSwitchWork = () => window.appState?.isSwitchingCatgirl
        || (pinnedPreview ? !!window.appState?._pendingCatgirlSwitch : queuedPageSwitchMatches(name, revision));
    while (Date.now() < deadline) {
        if (!pinnedPreview && window.__nekoPageModelConfigPending !== expected) {
            return pageSwitchIntentApplied(name, revision);
        }
        if (!hasSwitchWork()) {
            // A replay claims the latch in a microtask. A pinned preview must
            // check the mounted owner after it, even when its bootstrap retired.
            await Promise.resolve();
            if (!hasSwitchWork()) {
                return (pinnedPreview || window.__nekoPageModelConfigPending !== expected)
                    && pageSwitchIntentApplied(name, revision);
            }
        }
        await new Promise(resolve => setTimeout(resolve, 50));
    }
    return false;
}

// Leave time for the backend's bounded wait on an in-progress rename of the
// current role (30s); the rest of the UI keeps its separate startup deadline.
const MODEL_SNAPSHOT_TIMEOUT_MS = 32000;
const MODEL_SNAPSHOT_RETRY_DELAYS = [600, 1200, 1800, 2400, 3000, 3600];
const MODEL_BOOT_RETIRED = Symbol('model boot retired');

async function readPageSnapshot(url, { timeoutMs = 0, retired = null } = {}) {
    const controller = timeoutMs && typeof AbortController !== 'undefined' ? new AbortController() : null;
    const read = async () => {
        const resp = await fetch(url, { cache: 'no-store', ...(controller ? { signal: controller.signal } : {}) });
        if (resp.ok === false) {
            const error = new Error('Snapshot HTTP ' + resp.status);
            error.status = resp.status;
            throw error;
        }
        return resp.json();
    };
    if (!timeoutMs) return read();
    let timer;
    try {
        const contenders = [read(), new Promise((_, reject) => {
            timer = setTimeout(() => {
                controller?.abort();
                reject(new Error('Snapshot deadline exceeded'));
            }, timeoutMs);
        })];
        if (retired) contenders.push(retired.then(() => {
            controller?.abort();
            throw MODEL_BOOT_RETIRED;
        }));
        return await Promise.race(contenders);
    } finally {
        clearTimeout(timer);
    }
}

function waitForModelRetry(delay, retired) {
    let timer;
    return Promise.race([new Promise(resolve => {
        timer = setTimeout(resolve, delay);
    }), retired]).finally(() => clearTimeout(timer));
}

// The original pageConfigReady promise remains pending across a small retry
// budget. All local renderers continue to consume that one validated snapshot.
async function finishModelBootstrap(expected) {
    for (let attempt = 0; attempt <= MODEL_SNAPSHOT_RETRY_DELAYS.length; attempt++) {
        if (window.__nekoPageModelConfigPending !== expected) return false;
        expected.retryable = false;
        const loaded = await loadPageConfig({ modelBoot: expected });
        if (loaded || window.__nekoPageModelConfigPending !== expected) return loaded;
        if (expected.handoffQueued) {
            const { name, revision } = expected.handoffQueued;
            const applied = await waitForQueuedPageHandoff(name, revision, expected);
            expected.handoffQueued = false;
            if (applied) {
                if (expected.pinned) publishPinnedPreviewRevision(name, revision);
                retirePageModelBootstrap(expected);
                return true;
            }
            if (window.__nekoPageModelConfigPending !== expected) return false;
            expected.retryHandoff = { name, revision };
            expected.retryable = true;
        }
        // A real stamped receipt can take over a failed/stalled boot, including
        // during retry. It cannot take over a healthy first read by name alone.
        expected.failed = true;
        const receipt = expected.receipt;
        if (receipt) {
            expected.receipt = null;
            Promise.resolve(window.handleCatgirlSwitch(expected.name, receipt.oldCatgirl, {
                switchRevision: receipt.switchRevision,
            })).catch(error => console.warn('[主页] 角色配置恢复失败:', error));
        }
        if (!expected.retryable || attempt === MODEL_SNAPSHOT_RETRY_DELAYS.length) {
            if (window.__nekoPageModelConfigPending === expected) {
                window.__nekoPageModelConfigFailed = {
                    name: expected.name || window.lanlan_config?.lanlan_name || '',
                    revision: expected.revision || latestPageSwitchRevision(),
                };
                window.__nekoPageModelConfigPending = null;
                expected.retire?.();
            }
            return false;
        }
        await waitForModelRetry(MODEL_SNAPSHOT_RETRY_DELAYS[attempt], expected.retired);
    }
    return false;
}

// 异步获取页面配置
async function loadPageConfig({ bounded = false, modelBoot = null, coldStart = false } = {}) {
    try {
        // Query and path-form previews share one parser.
        const role = window.nekoWindowRole;
        if (role.leaving) return false;
        if (role.pinnedName && !role.pinnedUid) {
            await role.recover();
            return false;
        }
        const characterNameFromUrl = role.pinnedName || explicitPageCharacterName();

        // Only model/bootstrap reads opt into waiting for lifecycle settlement.
        const params = new URLSearchParams();
        if (characterNameFromUrl) params.set('lanlan_name', characterNameFromUrl);
        if (modelBoot || pageNeedsModelSnapshotSettlement()) params.set('model_boot', '1');
        const query = params.toString();
        const apiUrl = '/api/config/page_config' + (query ? '?' + query : '');

        const data = await readPageSnapshot(apiUrl, modelBoot
            ? { timeoutMs: MODEL_SNAPSHOT_TIMEOUT_MS, retired: modelBoot.retired }
            : { timeoutMs: bounded ? 1500 : 0 });
        if (modelBoot && window.__nekoPageModelConfigPending !== modelBoot) return false;

        if (role.pinnedName && (!data.success || data.character_uid !== role.pinnedUid)) {
            if (role.pinnedName === characterNameFromUrl) {
                const handled = await role.recover(() => !modelBoot || window.__nekoPageModelConfigPending === modelBoot);
                // No redirect: the same role is still listed, or the registry read was transient.
                if (!handled && modelBoot) modelBoot.retryable = true;
            }
            return false;
        }
        if (data.success) {
            // Check before applying any part of the snapshot, including paths, DOM and boot side effects.
            if (!window.nekoWindowRole.accepts(data.lanlan_name)) return false;
            const switchRevision = validPageSwitchRevision(data.switch_revision);
            const expected = window.__nekoPageModelConfigPending;
            // Explicit named previews are intentionally outside current-character
            // ordering when the backend returns revision 0. This is true both for
            // the initial pinned bootstrap and later reloadPageConfig() reads.
            const explicitPreview = !!characterNameFromUrl && switchRevision === 0;
            const priorHighWater = latestPageSwitchRevision();
            if (!explicitPreview && switchRevision < priorHighWater) {
                if (modelBoot) modelBoot.retryable = true;
                return false;
            }
            const expectedMismatch = !!expected && (
                !data.lanlan_name || typeof data.model_type !== 'string' || !data.model_type.trim()
                || typeof data.model_path !== 'string'
                || (expected.pinned
                    ? data.lanlan_name !== expected.name
                        || (!explicitPreview && !!expected.revision && switchRevision < expected.revision)
                    : switchRevision < expected.revision
                        || (switchRevision === expected.revision && data.lanlan_name !== expected.name))
            );
            if (expectedMismatch) {
                if (modelBoot) modelBoot.retryable = true;
                return false;
            }
            const name = characterNameFromUrl || data.lanlan_name || "";
            // Decide takeover against ordering evidence that existed before this
            // read. The first authoritative HTTP bootstrap must not turn itself
            // into a live switch merely by publishing its own revision early.
            const snapshotType = String(data.model_type || '').toLowerCase();
            const snapshotSubType = String(data.live3d_sub_type || '').toLowerCase();
            const snapshotHasLocalModel = snapshotType === 'live2d' || snapshotType === 'vrm'
                || (snapshotType === 'live3d' && ['mmd', 'vrm'].includes(snapshotSubType));
            const snapshotAsset = typeof data.model_path === 'string' ? data.model_path.trim() : '';
            const state = window.appState;
            const currentName = window.lanlan_config?.lanlan_name;
            // The active attempt can still be awaiting the roles response.
            const originalModelAttempt = coldStart && !modelBoot && !expected && !characterNameFromUrl
                && switchRevision > 0 && switchRevision === priorHighWater
                && (!currentName || name === currentName)
                && snapshotHasLocalModel && snapshotAsset && !['undefined', 'null'].includes(snapshotAsset)
                && state?.isSwitchingCatgirl ? state._currentSwitchAttemptId : null;
            // A named revision-zero snapshot is local to this preview. If a
            // same-name switch is already mounting a positive revision, its
            // identity commit alone does not consume this preview's asset.
            const isPinnedColdBoot = (coldStart && !modelBoot && !expected)
                || (!!modelBoot?.pinned && expected === modelBoot);
            const originalPinnedModelAttempt = isPinnedColdBoot && explicitPreview
                && data.lanlan_name === name && (!currentName || currentName === name)
                && snapshotHasLocalModel
                && snapshotAsset && !['undefined', 'null'].includes(snapshotAsset)
                && state?.isSwitchingCatgirl ? state._currentSwitchAttemptId : null;
            const liveSwitch = handoffPageSnapshotToSwitch(name, switchRevision, modelBoot,
                explicitPreview && data.lanlan_name === name);
            if (liveSwitch) {
                const outcome = await liveSwitch;
                // Ordinary web boot has no modelBoot to await a queued preview,
                // and a pinned desktop IPC boot must also retain its validated
                // snapshot asset across a same-name positive commit.
                if (explicitPreview && (outcome.applied || (outcome.queued && (!modelBoot || originalPinnedModelAttempt != null)))) {
                    const priorCommittedAttempt = window.appCharacter?.committedPageModelAttempt?.() ?? null;
                    const ownsPreview = await waitForQueuedPageHandoff(name, switchRevision, modelBoot, true);
                    if (!ownsPreview || !pageSwitchIntentApplied(name, switchRevision)) {
                        const newerOtherOwner = window.appCharacter?.hasOtherCommittedPageModel?.(name)
                            && (window.appCharacter?.committedPageModelAttempt?.() ?? null) !== priorCommittedAttempt;
                        if (modelBoot && window.__nekoPageModelConfigPending === modelBoot
                            && outcome.queued && !newerOtherOwner) {
                            modelBoot.retryHandoff = outcome.queued;
                            modelBoot.retryable = true;
                        } else {
                            retirePageModelBootstrap(modelBoot);
                        }
                        return false;
                    }
                    const committedRevision = validPageSwitchRevision(window.lanlan_config?.switch_revision);
                    const keepQueuedPinnedModelSnapshot = originalPinnedModelAttempt != null
                        && outcome.queued?.revision === 0 && committedRevision > 0
                        && (snapshotType !== 'live2d' || window.lanlan_config?.model_type === 'live2d')
                        && committedRevision === priorHighWater
                        && !state.isSwitchingCatgirl
                        && (!window.__nekoPageModelConfigPending || window.__nekoPageModelConfigPending === modelBoot)
                        && latestPageSwitchRevision() === priorHighWater
                        && window.appCharacter?.committedPageModelAttempt?.() === originalPinnedModelAttempt
                        && window.appCharacter?.hasCommittedPageModel?.(name, committedRevision);
                    if (!keepQueuedPinnedModelSnapshot) {
                        publishPinnedPreviewRevision(name, switchRevision);
                        retirePageModelBootstrap(modelBoot);
                        return true;
                    }
                } else if (outcome.applied) {
                    return true;
                } else {
                    // A cold model snapshot can carry a freshly saved asset at the
                    // same revision. A duplicate queued switch commits identity,
                    // not this asset. Apply the validated snapshot only after that
                    // very attempt commits and no successor has superseded it.
                    const keepQueuedModelSnapshot = originalModelAttempt != null
                        && outcome.queued?.revision === switchRevision
                        && await window.appCharacter?.waitForSwitchSettlement?.()
                        && !state.isSwitchingCatgirl && !window.__nekoPageModelConfigPending
                        && latestPageSwitchRevision() === switchRevision
                        && window.appCharacter?.committedPageModelAttempt?.() === originalModelAttempt
                        && window.appCharacter?.hasCommittedPageModel?.(name, switchRevision);
                    if (!keepQueuedModelSnapshot) {
                        if (modelBoot) {
                            modelBoot.handoffQueued = outcome.queued;
                            modelBoot.retryable = !outcome.queued;
                        }
                        return false;
                    }
                }
            }
            lanlan_config.lanlan_name = name;
            lanlan_config.switch_revision = switchRevision;
            rememberPageSwitchRevision(switchRevision);
            const modelPath = data.model_path || "";
            pinnedPageModelSnapshot = null;
            stampedDesktopVrmSnapshot = expected && !expected.pinned && switchRevision > 0
                && data.lanlan_name === name && snapshotAsset && !['undefined', 'null'].includes(snapshotAsset)
                && (snapshotType === 'vrm' || (snapshotType === 'live3d' && snapshotSubType === 'vrm'))
                ? {name, revision: switchRevision, path: modelPath} : null;
            const prevModelType = lanlan_config.model_type;
            const prevLive3dSubType = lanlan_config.live3d_sub_type;
            const prevVrmModel = window.vrmManager?.currentModel?.url || window.vrmModel || '';
            // 使用API返回的model_type，并转换为小写以防后端/旧数据大小写不一致
            const modelType = (data.model_type || 'live2d').toLowerCase();
            // 将 model_type 写回 lanlan_config，减少各处"猜模式"的分支
            lanlan_config.model_type = modelType;
            // 保存 live3d_sub_type 供 vrm-init.js / mmd-init.js 判断
            const live3dSubType = (data.live3d_sub_type || '').toLowerCase();
            lanlan_config.live3d_sub_type = live3dSubType;
            // master 信息（与 index.html 内联脚本对齐）
            lanlan_config.master_name = data.master_name || '';
            lanlan_config.master_profile_name = data.master_profile_name || '';
            lanlan_config.master_nickname = data.master_nickname || '';
            lanlan_config.master_display_name = data.master_display_name || data.master_nickname || data.master_name || '';
            lanlan_config.lighting = (data.lighting && typeof data.lighting === 'object')
                ? Object.assign({}, data.lighting)
                : null;
            lanlan_config.pngtuber = (data.pngtuber && typeof data.pngtuber === 'object')
                ? Object.assign({}, data.pngtuber)
                : null;
            window.master_name = lanlan_config.master_name;
            window.master_profile_name = lanlan_config.master_profile_name;
            window.master_nickname = lanlan_config.master_nickname;
            window.master_display_name = lanlan_config.master_display_name;
            window.lanlan_config = lanlan_config;
            if (expected) {
                window.cubism4Model = cubism4Model = "";
                window.vrmModel = vrmModel = "";
                window.mmdModel = "";
            }
            // 根据model_type判断是Live2D还是Live3D (VRM/MMD) / PNGTuber，统一经由 AvatarRuntimeHost 调度
            const avatarHost = window.AvatarRuntimeHost && typeof window.AvatarRuntimeHost.activate === 'function'
                ? window.AvatarRuntimeHost
                : null;
            if (modelType === 'pngtuber') {
                cubism4Model = "";
                window.cubism4Model = "";
                vrmModel = "";
                window.vrmModel = "";
                window.mmdModel = "";
                const shouldSkipPngtuberBoot = window.NekoAvatarFloatingBoot
                    && typeof window.NekoAvatarFloatingBoot.shouldSkipUserModelBoot === 'function'
                    && window.NekoAvatarFloatingBoot.shouldSkipUserModelBoot();
                if (shouldSkipPngtuberBoot && typeof window.NekoAvatarFloatingBoot.markUserModelBootSkipped === 'function') {
                    window.NekoAvatarFloatingBoot.markUserModelBootSkipped('pngtuber-init');
                }
                if (avatarHost && avatarHost.hasAdapter('pngtuber')) {
                    if (shouldSkipPngtuberBoot) {
                        console.log('[主页] 新手教程启动预测命中，跳过用户 PNGTuber 模型加载');
                        if (typeof avatarHost.unmountOthers === 'function') {
                            try {
                                Promise.resolve(avatarHost.unmountOthers('pngtuber', 'tutorial-skip')).catch((err) => {
                                    console.warn('[主页] AvatarRuntimeHost 教程跳过清理失败:', err);
                                });
                            } catch (err) {
                                console.warn('[主页] AvatarRuntimeHost 教程跳过清理失败:', err);
                            }
                        }
                        if (typeof avatarHost.deactivate === 'function' && avatarHost.getActiveKind?.() === 'pngtuber') {
                            try {
                                Promise.resolve(avatarHost.deactivate('pngtuber', 'tutorial-skip')).catch((err) => {
                                    console.warn('[主页] AvatarRuntimeHost 教程跳过停用 PNGTuber 失败:', err);
                                });
                            } catch (err) {
                                console.warn('[主页] AvatarRuntimeHost 教程跳过停用 PNGTuber 失败:', err);
                            }
                        }
                        const pngtuberC = document.getElementById('pngtuber-container');
                        if (pngtuberC) {
                            pngtuberC.style.display = 'none';
                            pngtuberC.classList.add('hidden');
                        }
                    } else {
                        const liveVrmForPngtuber = Boolean(
                            !window.appState?.isSwitchingCatgirl
                            && window.vrmManager
                            && !window.vrmManager._isDisposed
                            && window.vrmManager.currentModel?.vrm
                        );
                        const hostActiveKindForPngtuber = avatarHost.getActiveKind?.() || null;
                        const hostLatestKindForPngtuber = avatarHost.getLatestRequestedKind?.() || null;
                        const hostTokenForPngtuber = typeof avatarHost.getSwitchToken === 'function'
                            ? avatarHost.getSwitchToken()
                            : null;
                        const isHostSwitchedToOtherNonPngtuber = Boolean(
                            (hostActiveKindForPngtuber && hostActiveKindForPngtuber !== 'vrm' && hostActiveKindForPngtuber !== 'pngtuber')
                            || (hostLatestKindForPngtuber && hostLatestKindForPngtuber !== 'vrm' && hostLatestKindForPngtuber !== 'pngtuber')
                        );
                        const pendingVrmRelay = window._nekoPendingHotSwitchVrm || null;
                        const relayHostTokenChanged = Boolean(
                            pendingVrmRelay
                            && pendingVrmRelay.expectedHostToken !== null
                            && hostTokenForPngtuber !== null
                            && pendingVrmRelay.expectedHostToken !== hostTokenForPngtuber
                        );
                        const validRelayForPngtuber = (liveVrmForPngtuber
                            && pendingVrmRelay
                            && pendingVrmRelay.manager === window.vrmManager
                            && pendingVrmRelay.model === window.vrmManager.currentModel
                            && (window.vrmManager._activeLoadToken ?? null) === pendingVrmRelay.expectedVrmToken
                            && !relayHostTokenChanged
                            && !isHostSwitchedToOtherNonPngtuber)
                            ? pendingVrmRelay
                            : null;
                        const vrmPendingForInFlightPngtuber = Boolean(
                            liveVrmForPngtuber
                            && !validRelayForPngtuber
                            && hostActiveKindForPngtuber === null
                            && hostLatestKindForPngtuber === 'pngtuber'
                            && avatarHost.getAdapter?.('vrm')?.hasPendingCommit?.() === true
                        );
                        const hadMountedVrmForPngtuber = Boolean(
                            liveVrmForPngtuber
                            && (hostActiveKindForPngtuber === 'vrm' || validRelayForPngtuber || vrmPendingForInFlightPngtuber)
                        );
                        const preservedVrmMgr = hadMountedVrmForPngtuber ? window.vrmManager : null;
                        const preservedVrmModel = preservedVrmMgr ? preservedVrmMgr.currentModel : null;
                        const preservedPrevVrmConfig = hadMountedVrmForPngtuber
                            ? (validRelayForPngtuber?.prevVrmConfig || {
                                modelType: (prevModelType && prevModelType !== 'pngtuber') ? prevModelType : 'vrm',
                                live3dSubType: (prevModelType && prevModelType !== 'pngtuber') ? (prevLive3dSubType || '') : '',
                                vrmModel: prevVrmModel || window.vrmManager?.currentModel?.url || ''
                            })
                            : null;
                        const inheritedProvisionalPngtuber = Boolean(validRelayForPngtuber?.provisionalShown);
                        const expectedActivateToken = hostTokenForPngtuber !== null
                            ? (hostTokenForPngtuber + 1)
                            : null;
                        const activatePromise = avatarHost.activate({
                            kind: 'pngtuber',
                            modelPath,
                            config: lanlan_config.pngtuber || { idle_image: modelPath },
                            unmountReason: hadMountedVrmForPngtuber ? 'switch-pending-commit' : 'switch',
                            preserveVrmForHostSwitch: hadMountedVrmForPngtuber,
                            prevVrmConfig: preservedPrevVrmConfig,
                            inheritedProvisionalPngtuber,
                            source: 'page-config'
                        });
                        Promise.resolve(activatePromise).catch((err) => {
                            console.warn('[主页] AvatarRuntimeHost 激活 PNGTuber 失败:', err);
                            const stillOwnsFailedActivate = Boolean(
                                hadMountedVrmForPngtuber
                                && preservedVrmMgr
                                && !window.appState?.isSwitchingCatgirl
                                && (expectedActivateToken === null || avatarHost.getSwitchToken?.() === expectedActivateToken)
                                && avatarHost.getAdapter?.('vrm')?.hasPendingCommit?.() === true
                                && window.vrmManager === preservedVrmMgr
                                && !preservedVrmMgr._isDisposed
                                && preservedVrmMgr.currentModel === preservedVrmModel
                                && !preservedVrmMgr._goodbyeClicked
                                && !preservedVrmMgr._isInReturnState
                            );
                            if (!stillOwnsFailedActivate) return;
                            if (window._nekoPendingHotSwitchVrm
                                && window._nekoPendingHotSwitchVrm.manager === preservedVrmMgr
                                && window._nekoPendingHotSwitchVrm.model === preservedVrmModel) {
                                window._nekoPendingHotSwitchVrm = null;
                            }
                            if (window.lanlan_config && String(window.lanlan_config.model_type || '').trim().toLowerCase() === 'pngtuber') {
                                window.lanlan_config.model_type = preservedPrevVrmConfig?.modelType || 'vrm';
                                window.lanlan_config.live3d_sub_type = preservedPrevVrmConfig?.live3dSubType || '';
                            }
                            const restoredVrmUrl = preservedPrevVrmConfig?.vrmModel || preservedVrmModel?.url || '';
                            if (!window.vrmModel && restoredVrmUrl) {
                                vrmModel = restoredVrmUrl;
                                window.vrmModel = restoredVrmUrl;
                            }
                            if (inheritedProvisionalPngtuber
                                && window.pngtuberManager
                                && typeof window.pngtuberManager.hide === 'function') {
                                try { window.pngtuberManager.hide(); } catch (_) { /* ignore */ }
                            }
                            const vrmC = document.getElementById('vrm-container');
                            if (vrmC) {
                                vrmC.classList.remove('hidden');
                                vrmC.style.display = 'block';
                            }
                            const domEl = preservedVrmMgr.renderer?.domElement;
                            if (domEl && domEl.style) {
                                domEl.style.display = 'block';
                                domEl.style.visibility = 'visible';
                            }
                            if (typeof preservedVrmMgr.resumeRendering === 'function') {
                                try { preservedVrmMgr.resumeRendering(); } catch (_) { /* ignore */ }
                            }
                            if (typeof preservedVrmMgr.setupFloatingButtons === 'function'
                                && !document.getElementById('vrm-floating-buttons')
                                && !window.nekoYuiGuideSuppressFloatingToolbar) {
                                try { preservedVrmMgr.setupFloatingButtons(); } catch (_) { /* ignore */ }
                            }
                            if (typeof window._restorePausedVrmIdleRotation === 'function') {
                                try { window._restorePausedVrmIdleRotation(preservedVrmMgr); } catch (_) { /* ignore */ }
                            }
                            if (typeof avatarHost.markActive === 'function') {
                                try { avatarHost.markActive('vrm', { source: 'page-config-rollback' }); } catch (_) { /* ignore */ }
                            }
                        });
                    }
                } else {
                    const live2dC = document.getElementById('live2d-container');
                    const vrmC = document.getElementById('vrm-container');
                    const mmdC = document.getElementById('mmd-container');
                    if (live2dC) {
                        live2dC.style.display = 'none';
                        live2dC.classList.add('hidden');
                    }
                    const live2dCanvas = document.getElementById('live2d-canvas');
                    if (live2dCanvas) {
                        live2dCanvas.style.visibility = 'hidden';
                        live2dCanvas.style.pointerEvents = 'none';
                    }
                    if (vrmC) vrmC.style.display = 'none';
                    if (mmdC) mmdC.style.display = 'none';
                    if (typeof window.hideOtherAvatarRuntimesForPNGTuber === 'function') {
                        window.hideOtherAvatarRuntimesForPNGTuber();
                    }
                    if (shouldSkipPngtuberBoot) {
                        console.log('[主页] 新手教程启动预测命中，跳过用户 PNGTuber 模型加载');
                    } else if (typeof window.loadPNGTuberAvatar === 'function') {
                        window.loadPNGTuberAvatar(lanlan_config.pngtuber || { idle_image: modelPath });
                    }
                }
            } else if (modelType === 'live3d' || modelType === 'vrm') {
                const validPath = modelPath &&
                    modelPath !== 'undefined' &&
                    modelPath !== 'null' &&
                    typeof modelPath === 'string' &&
                    modelPath.trim() !== '';
                if (validPath) {
                    const renderer = live3dSubType === 'mmd' ? 'mmd' : 'vrm';
                    if (renderer === 'mmd') {
                        // MMD 子类型：路径给 mmdModel，不设置 vrmModel
                        window.mmdModel = modelPath;
                        vrmModel = '';
                        window.vrmModel = '';
                    } else {
                        // VRM 子类型（默认）
                        vrmModel = modelPath;
                        window.vrmModel = vrmModel;
                        window.mmdModel = '';
                    }
                    if (explicitPreview && data.lanlan_name === name) {
                        pinnedPageModelSnapshot = { renderer, name, path: modelPath };
                    }
                    cubism4Model = "";
                    window.cubism4Model = "";

                    // 尽早切换容器可见性，避免空白 live2d-container 闪烁
                    if (avatarHost && avatarHost.hasAdapter(renderer)) {
                        Promise.resolve(avatarHost.activate({
                            kind: renderer,
                            modelPath,
                            prepareOnly: true,
                            source: 'page-config'
                        })).catch((err) => {
                            console.warn(`[主页] AvatarRuntimeHost 预切换 ${renderer} 失败:`, err);
                        });
                    } else {
                        const live2dC = document.getElementById('live2d-container');
                        if (live2dC) { live2dC.style.display = 'none'; }
                        if (renderer === 'mmd') {
                            const mmdC = document.getElementById('mmd-container');
                            if (mmdC) { mmdC.style.display = 'block'; mmdC.style.visibility = 'visible'; }
                        } else {
                            const vrmC = document.getElementById('vrm-container');
                            if (vrmC) { vrmC.style.display = 'block'; }
                        }
                    }
                }
            } else {
                cubism4Model = modelPath;
                window.cubism4Model = cubism4Model;
                vrmModel = "";
                window.vrmModel = "";
                window.mmdModel = "";
                if (avatarHost && avatarHost.hasAdapter('live2d')) {
                    Promise.resolve(avatarHost.activate({
                        kind: 'live2d',
                        modelPath,
                        prepareOnly: true,
                        source: 'page-config'
                    })).catch((err) => {
                        console.warn('[主页] AvatarRuntimeHost 预切换 Live2D 失败:', err);
                    });
                } else {
                    if (window.pngtuberManager && typeof window.pngtuberManager.hide === 'function') {
                        window.pngtuberManager.hide();
                    }
                    if (window.cleanupPNGTuberOverlayUI && typeof window.cleanupPNGTuberOverlayUI === 'function') {
                        window.cleanupPNGTuberOverlayUI();
                    }
                    const pngtuberC = document.getElementById('pngtuber-container');
                    if (pngtuberC) {
                        pngtuberC.style.display = 'none';
                        pngtuberC.classList.add('hidden');
                    }
                    const live2dCanvas = document.getElementById('live2d-canvas');
                    if (live2dCanvas) {
                        live2dCanvas.style.visibility = 'visible';
                        live2dCanvas.style.pointerEvents = '';
                    }
                    const live2dC = document.getElementById('live2d-container');
                    if (live2dC) live2dC.classList.remove('hidden');
                }
            }

            // 动态设置页面标题
            document.title = `${lanlan_config.lanlan_name} Terminal - Project N.E.K.O.`;

            reconcilePendingIpcAvatar(name, switchRevision);
            if (expected) window.__nekoPageModelConfigPending = null;
            const failedBoot = window.__nekoPageModelConfigFailed;
            if (failedBoot?.name === name
                && (!failedBoot.revision || !switchRevision || switchRevision >= failedBoot.revision)) {
                window.__nekoPageModelConfigFailed = null;
            }
            return true;
        }
        if (modelBoot) modelBoot.retryable = true;
        console.error('获取页面配置失败:', data.error);
    } catch (error) {
        if (error === MODEL_BOOT_RETIRED || (modelBoot && window.__nekoPageModelConfigPending !== modelBoot)) return false;
        if (modelBoot) {
            const status = error?.status;
            modelBoot.retryable = !status || status === 408 || status === 429 || status >= 500;
        }
        console.error('加载页面配置时出错:', error);
        if (modelBoot && window.nekoWindowRole.pinnedUid) return false;
    }
    // A failed read cannot invalidate a switch or a prior successful bootstrap.
    if (!lanlan_config.lanlan_name && !latestPageSwitchRevision()) {
        lanlan_config.lanlan_name = "";
        lanlan_config.lighting = null;
        cubism4Model = "";
        vrmModel = "";
        window.lanlan_config = lanlan_config;
        window.cubism4Model = "";
        window.vrmModel = "";
    }
    return false;
}

// 暴露给模型初始化层做"模型路径缺失"时的有界自愈重取（live2d-init.js scheduleLive2DConfigRetry）。
// 重新拉取 page_config 并刷新 window.cubism4Model / window.vrmModel 等全局，再由调用方重试初始化。
window.reloadPageConfig = options => {
    const modelBoot = window.__nekoPageModelConfigPending;
    return modelBoot?.inFlight || loadPageConfig(options);
};

let resolvePageConfigReady = null;
window.pageConfigReady = new Promise(function (resolve) {
    resolvePageConfigReady = resolve;
});

let pageConfigLoadStarted = false;
let pageConfigLoadPromise = null;

function resolvePageConfig(result) {
    if (typeof resolvePageConfigReady === 'function') {
        resolvePageConfigReady(result);
        resolvePageConfigReady = null;
    }
    return result;
}

function startMultiWindowPageConfigLoad() {
    return new Promise(function (resolve, reject) {
        var settled = false;
        var emptyConfigRetryTimer = null;
        function requestInjectedConfig(delay) {
            if (typeof window.__nekoRequestConfigInjection !== 'function') {
                return;
            }
            if (emptyConfigRetryTimer) {
                clearTimeout(emptyConfigRetryTimer);
                emptyConfigRetryTimer = null;
            }
            emptyConfigRetryTimer = setTimeout(function () {
                emptyConfigRetryTimer = null;
                if (!settled && typeof window.__nekoRequestConfigInjection === 'function') {
                    window.__nekoRequestConfigInjection();
                }
            }, typeof delay === 'number' ? delay : 0);
        }
        async function applyInjectedAvatar(detail, revision, options) {
            if (!detail.avatarDataUrl || !detail.lanlan_name || window.__nekoPendingAvatar?.identity?.revision > revision) return;
            window.__nekoPendingAvatar = {
                dataUrl: detail.avatarDataUrl,
                modelType: detail.avatarModelType || '',
                identity: { name: detail.lanlan_name, revision },
                ...options,
            };
            await applyReadyPendingIpcAvatar();
        }
        async function loadMatchingPageConfig(name, revision, pinned = false, injected = null) {
            const priorHighWater = latestPageSwitchRevision();
            if (revision && revision < priorHighWater) return false;
            let avatar = name && injected?.lanlan_name === name ? injected : null;
            function publishMatchingAvatar() {
                if (!avatar?.avatarDataUrl || (revision && revision < latestPageSwitchRevision())
                    || (!pinned && window.lanlan_config?.lanlan_name !== name)) return;
                // Keep an unstamped pinned portrait local until the named
                // snapshot is applied. Publishing against a different owner
                // would make the IPC gate drop it before the pin is ready.
                if (pinned && !revision && pageAvatarIdentity?.name !== name) return;
                // Secondary windows can show the matching portrait without
                // publishing the Pet window's canonical card-drop identity.
                applyInjectedAvatar(avatar, revision, { displayOnly: true })
                    .catch(() => console.warn('[主页] Could not restore the injected avatar.'));
                avatar = null;
            }
            // An early live receipt may already have committed this precise
            // identity while desktop IPC was pairing its metadata. Do not
            // replace established model ownership with a new boot attempt.
            if (window.appCharacter?.hasCommittedPageModel?.(name, revision)) {
                publishMatchingAvatar();
                return true;
            }
            let retire;
            const retired = new Promise(resolve => { retire = resolve; });
            const expected = { name, revision, pinned, failed: false, handoffQueued: false, retired, retire };
            window.__nekoPageModelConfigPending = expected;
            // Identity is useful to the chat/socket layer, but is not model readiness.
            // Leave the existing full fetch in charge of boot; app.js already
            // bounds how long the rest of the UI waits for pageConfigReady.
            if (!window.nekoWindowRole.pinnedUid && !window.lanlan_config?.lanlan_name
                && !window.appState?.isSwitchingCatgirl && (!priorHighWater || revision >= priorHighWater)) {
                lanlan_config.lanlan_name = name;
                lanlan_config.switch_revision = revision;
                reconcilePendingIpcAvatar(name, revision);
                document.title = name + ' Terminal - Project N.E.K.O.';
            }
            rememberPageSwitchRevision(revision);
            publishMatchingAvatar();
            expected.inFlight = finishModelBootstrap(expected);
            try {
                const loaded = await expected.inFlight;
                if (loaded) publishMatchingAvatar();
                return loaded;
            } finally {
                expected.inFlight = null;
                retirePageModelBootstrap(expected);
            }
        }
        async function applyInjectedConfig(detail) {
            if (settled) {
                return;
            }
            var d = detail || {};
            if (!Object.prototype.hasOwnProperty.call(d, 'lanlan_name')) {
                requestInjectedConfig(500);
                return;
            }
            settled = true;
            if (emptyConfigRetryTimer) {
                clearTimeout(emptyConfigRetryTimer);
                emptyConfigRetryTimer = null;
            }
            window.removeEventListener('neko:config-injected', handler);
            const explicitName = window.nekoWindowRole.pinnedName || explicitPageCharacterName();
            if (explicitName && explicitName !== d.lanlan_name) {
                resolve(await loadMatchingPageConfig(explicitName, 0, true));
                return;
            }
            let switchRevision = validPageSwitchRevision(d.switch_revision);
            if (explicitName && !switchRevision) {
                // A pinned preview without a stamped committed revision is local
                // preview state. Never borrow the current character's revision.
                resolve(await loadMatchingPageConfig(explicitName, 0, true, d));
                return;
            }
            if (!switchRevision) {
                // Legacy desktop IPC includes the name but not its commit order. Pair it with
                // the small current-character snapshot; never borrow another character's revision.
                try {
                    const current = await readPageSnapshot('/api/characters/current_catgirl', { timeoutMs: 1500 });
                    if (current.current_catgirl === d.lanlan_name) {
                        switchRevision = validPageSwitchRevision(current.switch_revision);
                    } else if (current.current_catgirl && !explicitName) {
                        resolve(await loadMatchingPageConfig(current.current_catgirl, validPageSwitchRevision(current.switch_revision)));
                        return;
                    }
                } catch (error) {
                    console.warn('[主页] Could not verify injected character revision:', error);
                }
            }
            const priorHighWater = latestPageSwitchRevision();
            if (switchRevision < priorHighWater) {
                resolve(false);
                return;
            }
            if (!window.lanlan_config?.lanlan_name && !window.appState?.isSwitchingCatgirl
                && (!priorHighWater || switchRevision >= priorHighWater)) {
                lanlan_config.lanlan_name = d.lanlan_name || '';
                lanlan_config.switch_revision = switchRevision;
                reconcilePendingIpcAvatar(lanlan_config.lanlan_name, switchRevision);
            }
            rememberPageSwitchRevision(switchRevision);
            if (!/^\/chat(?:_full)?(?:\/|$)/.test(window.location.pathname || '')) {
                // IPC conveys chat display data, not model URLs needed by the local renderers.
                resolve(await loadMatchingPageConfig(d.lanlan_name, switchRevision, !!explicitName, d));
                return;
            }
            const liveSwitch = handoffPageSnapshotToSwitch(d.lanlan_name, switchRevision);
            if (liveSwitch) {
                // The switch may still be queued. Give its own commit gate the
                // stamped portrait before returning from the IPC listener.
                applyInjectedAvatar(d, switchRevision, { displayOnly: true })
                    .catch(error => console.warn('[主页] Could not restore the injected avatar:', error));
                resolve((await liveSwitch).applied === true);
                return;
            }
            lanlan_config.switch_revision = switchRevision;
            lanlan_config.lanlan_name = d.lanlan_name || '';
            lanlan_config.model_type = (d.model_type || 'live2d').toLowerCase();
            lanlan_config.live3d_sub_type = (d.live3d_sub_type || '').toLowerCase();
            lanlan_config.lighting = (d.lighting && typeof d.lighting === 'object')
                ? Object.assign({}, d.lighting)
                : null;
            window.lanlan_config = lanlan_config;
            reconcilePendingIpcAvatar(lanlan_config.lanlan_name, switchRevision);
            // master 信息
            window.master_name = d.master_name || '';
            window.master_profile_name = d.master_profile_name || '';
            window.master_nickname = d.master_nickname || '';
            window.master_display_name = d.master_display_name || d.master_nickname || d.master_name || '';
            lanlan_config.master_name = window.master_name;
            lanlan_config.master_profile_name = window.master_profile_name;
            lanlan_config.master_nickname = window.master_nickname;
            lanlan_config.master_display_name = window.master_display_name;
            var pageTitleName = window.nekoWindowRole.pinnedName || lanlan_config.master_display_name || lanlan_config.lanlan_name;
            document.title = pageTitleName ? `${pageTitleName} Terminal - Project N.E.K.O.` : 'Project N.E.K.O.';
            if (d.avatarDataUrl) await applyInjectedAvatar(d, switchRevision);
            // resolve 类型与 5s 超时分支（loadPageConfig() → bool）保持一致，
            // 避免未来有 consumer 做 result === true 判断时 IPC 路径悄悄失效。
            resolve(true);
        }
        // preload 通过 IPC 拿到 Pet 窗口的 lanlan_config 后派发此事件
        var handler = function (event) {
            applyInjectedConfig((event && event.detail) || {}).catch(reject);
        };
        const cached = window.__nekoInjectedConfig;
        const hasCachedConfig = cached && Object.prototype.hasOwnProperty.call(cached, 'lanlan_name');
        const explicitName = explicitPageCharacterName();
        if (window.nekoWindowRole.pinnedUid
            || (explicitName && !hasCachedConfig && typeof window.__nekoRequestConfigInjection !== 'function')) {
            // A named preview can start its validated HTTP read immediately;
            // the desktop multi-window flag alone does not advertise IPC.
            loadMatchingPageConfig(explicitName, 0, true).then(resolve, reject);
            return;
        }
        window.addEventListener('neko:config-injected', handler);
        if (hasCachedConfig) {
            applyInjectedConfig(cached).catch(reject);
            return;
        }
        requestInjectedConfig(0);
        // 超时保护：5 秒后 fallback 到 HTTP API
        setTimeout(function () {
            if (settled) {
                return;
            }
            settled = true;
            if (emptyConfigRetryTimer) {
                clearTimeout(emptyConfigRetryTimer);
                emptyConfigRetryTimer = null;
            }
            window.removeEventListener('neko:config-injected', handler);
            console.warn('[主页] 多窗口 IPC 配置超时，fallback 到 API');
            loadPageConfig().then(resolve);
        }, 5000);
    });
}

window.startPageConfigLoad = function startPageConfigLoad() {
    if (pageConfigLoadStarted) {
        return pageConfigLoadPromise || window.pageConfigReady;
    }

    pageConfigLoadStarted = true;
    const role = window.nekoWindowRole;
    // Missing name means "still loading" to the socket if the UI starts before the pin is verified.
    if (role.pinnedUid && !lanlan_config.lanlan_name) delete lanlan_config.lanlan_name;
    pageConfigLoadPromise = (async function () {
        try {
            // 存储位置首屏哨兵要先放行，再开始页面配置与主业务加载；
            // 这样网页端启动更贴近“先意图捕获、后主界面”的受限启动语义。
            if (window.__nekoStorageLocationStartupBarrier
                && typeof window.__nekoStorageLocationStartupBarrier.then === 'function') {
                await window.__nekoStorageLocationStartupBarrier;
            }
            if (window.__nekoSevenDayTutorialStateReady
                && typeof window.__nekoSevenDayTutorialStateReady.then === 'function') {
                await window.__nekoSevenDayTutorialStateReady;
            }
            await window.NekoAvatarFloatingBoot?.waitForAuthoritativeState?.();

            // A pinned window uses the bounded HTTP bootstrap, never the default IPC identity.
            const useDesktopConfig = !role.pinnedName && window.__NEKO_MULTI_WINDOW__
                && (isReservedPagePath(window.location.pathname) || !!explicitPageCharacterName());
            if (role.pinnedUid || useDesktopConfig) {
                return resolvePageConfig(await startMultiWindowPageConfigLoad());
            }

            return resolvePageConfig(await loadPageConfig({ coldStart: true }));
        } catch (error) {
            console.warn('[主页] 页面配置加载失败，继续使用回退配置:', error);
            return resolvePageConfig(false);
        } finally {
            // An empty name stops socket retries on an exhausted or failed bootstrap.
            if (role.pinnedUid) lanlan_config.lanlan_name ??= '';
        }
    })();

    return pageConfigLoadPromise;
};

// 对话区提示自动消失功能
function initChatTooltipAutoHide() {
    const tooltip = document.getElementById('chat-tooltip');
    if (tooltip) {
        setTimeout(() => {
            tooltip.classList.add('hidden');
        }, 3000);
    }
}

// 页面加载完成后初始化提示框自动消失
window.addEventListener('load', initChatTooltipAutoHide);
