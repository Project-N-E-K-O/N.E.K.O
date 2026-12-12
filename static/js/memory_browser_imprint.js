(function () {
    'use strict';

    const ADVANCED_DIAG_STORAGE_KEY = 'neko_memory_advanced_diagnostics';

    let activeTab = 'imprint';
    let activeCharacter = '';
    let activeProfileFilter = 'about_you';
    let overviewData = null;
    let overviewCharacter = '';
    let starMapData = null;
    // 星图接口没取到，手上也没有上一份可用的：星图那一块显示出错的样子和「重试」。
    let starMapFailed = false;
    // 星图挂着的时候：从外面选中一颗星（右页点一行、翻到另一个星团时用）。没挂星图时是 null。
    let selectStarOnMap = null;
    // 右页的清单读到哪了：面板整块重画以后放回去。key 是哪一页，refocus 是这一次换选中要不要把焦点带过去。
    const clusterPageView = { key: '', scrollTop: 0, refocus: false };
    // 「我们的印记」现在露着哪一页：'map' 星图那一页，'letter' 她写给你的话；'' 是这位角色还没定落在哪。
    let imprintPage = '';
    // 信那一页读到哪了（at），和在页内导航上点中的是哪一节（section，没点是空串），整块重画以后放回去。
    const letterReading = { at: 0, section: '' };
    // 窗口窄的时候星图那一页自己上下滚：读到哪了，整块重画以后放回去。
    let mapReadingAt = 0;
    // 信那一页现在这一份：把滚动放回读到的地方、标出当前节（那一页每次重画都换成新的）。
    let settleLetterPage = function () {};
    // 右页清单现在这一份：把滚动放回读到的地方，把跟着滚动走的淡出和连线摆对（清单每次重画都换成新的）。
    let settleClusterList = function () {};
    // 星图那一页现在这一份：把滚动放回读到的地方，把顶上的淡出摆对（窗口宽的时候这一页不滚，什么都不变）。
    let settleMapPage = function () {};
    // 面板里跟着尺寸走的观察器（卡面多高、小切换多宽）：面板每次整块重画都换成新的，重画以前把上一份的断开。
    let imprintSizeObservers = [];
    // 她的卡面：这位角色问到过的图的地址（没有图是空串）。
    const herImage = { name: null, url: '' };
    let searchResults = null;
    let searchQuery = '';
    let searchPending = false;
    let searchError = '';
    let healthExpanded = false;
    let loadingRequestId = 0;
    let starMapRequestId = 0;
    let noteGenerating = false;
    let clusterLabeling = false;
    let relatedCheckContext = null;
    let snapshotsList = [];
    let snapshotsLoading = false;
    let snapshotsRequestId = 0;
    let snapshotCreating = false;
    let snapshotRestoringId = '';
    let snapshotDeletingId = '';
    let snapshotConfirmation = null;
    let snapshotDeleteError = null;
    let dagExpanded = false;
    let dagData = null;
    let dagLoading = false;
    let deepConflictsData = null;
    let deepConflictsLoading = false;
    let exportingMode = '';
    let activeToast = null;
    let csrfTokenCache = '';
    let overviewError = '';
    let dataVersion = 0;
    let searchRequestId = 0;
    let lineageRequestId = 0;
    let lineageOpener = null;
    let dagRequestId = 0;
    let unmountStarMap = null;
    // 右侧边窗里正开着的那一项：'' | 'vault' | 'character-card'
    let sideView = '';
    let vaultMaxKeep = null;

    async function fetchCsrfToken(forceRefresh) {
        if (csrfTokenCache && !forceRefresh) {
            return csrfTokenCache;
        }
        try {
            const resp = await fetch('/api/config/page_config', { cache: 'no-store' });
            if (resp.ok) {
                const cfg = await resp.json();
                if (cfg && typeof cfg.autostart_csrf_token === 'string' && cfg.autostart_csrf_token) {
                    csrfTokenCache = cfg.autostart_csrf_token;
                    return csrfTokenCache;
                }
            }
        } catch (_err) {
            // Non-fatal fallback for mocked/preview environments
        }
        return csrfTokenCache;
    }

    async function postJsonWithCsrf(url, bodyObj) {
        const payload = JSON.stringify(bodyObj || {});
        const token = await fetchCsrfToken(false);
        const headers = { 'Content-Type': 'application/json' };
        if (token) {
            headers['X-CSRF-Token'] = token;
        }
        let resp = await fetch(url, {
            method: 'POST',
            headers: headers,
            body: payload,
        });
        if (resp.status === 403) {
            let isCsrfError = false;
            try {
                const clone = await resp.clone().json();
                isCsrfError = Boolean(clone && clone.error_code === 'csrf_validation_failed');
            } catch (_e) {
                // ignore parse failure
            }
            if (isCsrfError) {
                const fresh = await fetchCsrfToken(true);
                if (fresh) {
                    const retryHeaders = {
                        'Content-Type': 'application/json',
                        'X-CSRF-Token': fresh,
                    };
                    resp = await fetch(url, {
                        method: 'POST',
                        headers: retryHeaders,
                        body: payload,
                    });
                }
            }
        }
        return resp;
    }

    function tr(key, fallback, vars) {
        if (typeof window.t === 'function') {
            try {
                const res = window.t(key, vars);
                if (res && res !== key) {
                    return res;
                }
            } catch (_e) {
                // fallback below
            }
        }
        let text = fallback || key;
        if (vars && typeof vars === 'object') {
            Object.keys(vars).forEach(function (k) {
                text = text.replace(new RegExp('\\{\\{' + k + '\\}\\}', 'g'), String(vars[k]));
            });
        }
        return text;
    }

    function el(tag, attrs, children) {
        const node = document.createElement(tag);
        if (attrs) {
            Object.keys(attrs).forEach(function (k) {
                const v = attrs[k];
                if (v === null || v === undefined || v === false) return;
                if (k === 'className') {
                    node.className = v;
                } else if (k === 'textContent') {
                    node.textContent = v;
                } else if (k.startsWith('on') && typeof v === 'function') {
                    node.addEventListener(k.slice(2).toLowerCase(), v);
                } else if (v === true) {
                    node.setAttribute(k, '');
                } else {
                    node.setAttribute(k, String(v));
                }
            });
        }
        if (Array.isArray(children)) {
            children.forEach(function (c) {
                if (c === null || c === undefined) return;
                if (typeof c === 'string') {
                    node.appendChild(document.createTextNode(c));
                } else {
                    node.appendChild(c);
                }
            });
        }
        return node;
    }

    // 样式库的按钮（五种之一）。字放在 span 里，和样式库里图标、文字并排的对齐规则一致。
    function nkButton(kind, label, attrs) {
        const options = Object.assign({}, attrs || {});
        const size = options.size ? ' nk-btn--' + options.size : '';
        delete options.size;
        return el('button', Object.assign({
            type: 'button',
            className: 'nk-btn nk-btn--' + kind + size,
        }, options), [el('span', { textContent: label })]);
    }

    // 舞台中央的一种状态（没选角色、加载中、出错）：加载中带三颗小星，后面一句话，需要时一颗按钮。
    function renderStageNote(kind, message, action) {
        return el('div', {
            className: 'memory-stage-note is-' + kind,
            role: kind === 'error' ? 'alert' : 'status',
        }, [
            kind === 'loading'
                ? el('span', { className: 'memory-stage-note-stars', 'aria-hidden': 'true' }, [
                    el('i', { className: 'nk-star' }),
                    el('i', { className: 'nk-star' }),
                    el('i', { className: 'nk-star' }),
                ])
                : null,
            el('p', { className: 'memory-stage-note-text', textContent: message }),
            action || null,
        ]);
    }

    function getUiLanguage() {
        const cands = [
            window.i18n && window.i18n.language,
            window.i18next && window.i18next.language,
            document.documentElement && document.documentElement.lang,
        ];
        for (let i = 0; i < cands.length; i += 1) {
            if (typeof cands[i] === 'string' && cands[i].trim()) {
                return cands[i].trim();
            }
        }
        return 'zh-CN';
    }

    function isAdvancedDiagnosticsEnabled() {
        try {
            return window.localStorage.getItem(ADVANCED_DIAG_STORAGE_KEY) === 'true';
        } catch (_e) {
            return false;
        }
    }

    function setAdvancedDiagnosticsEnabled(enabled) {
        try {
            window.localStorage.setItem(ADVANCED_DIAG_STORAGE_KEY, enabled ? 'true' : 'false');
        } catch (_e) {
            // ignore storage errors
        }
        if (enabled) {
            healthExpanded = true;
        }
        syncAdvancedDiagnosticsToggle();
        renderProfilePanel();
    }

    function syncAdvancedDiagnosticsToggle() {
        const checkbox = document.getElementById('advanced-diagnostics-toggle-checkbox');
        const label = document.getElementById('advanced-diagnostics-toggle-text');
        const enabled = isAdvancedDiagnosticsEnabled();
        if (checkbox) {
            checkbox.checked = enabled;
        }
        if (label) {
            label.textContent = enabled
                ? tr('memory.enabled', '已开启')
                : tr('memory.disabled', '已关闭');
        }
    }

    function notifyMainWindowMemoryEdited(characterName) {
        if (!characterName) return;
        try {
            if (typeof BroadcastChannel !== 'undefined') {
                const channel = new BroadcastChannel('neko_page_channel');
                channel.postMessage({
                    action: 'memory_edited',
                    catgirl_name: characterName,
                });
                channel.close();
                return;
            }
        } catch (_e) {
            // fallback to postMessage
        }
        try {
            if (window.parent && window.parent !== window) {
                window.parent.postMessage(
                    { type: 'memory_edited', catgirl_name: characterName },
                    window.location.origin
                );
            }
        } catch (_e) {
            // ignore
        }
    }

    function renderActiveToastIntoHost() {
        // 排在后面的可见位置优先；只放一处，读屏不会把同一句念两遍。
        const hosts = [
            'memory-imprint-toast-slot',
            'memory-profile-toast-slot',
            'memory-recent-toast-slot',
            'memory-side-toast-slot',
        ].map(function (id) { return document.getElementById(id); }).filter(Boolean);
        hosts.forEach(function (host) { host.textContent = ''; });
        const host = hosts.reverse().find(function (node) { return !node.closest('[hidden]'); });
        if (!host || !activeToast || !activeToast.message) return;
        host.appendChild(el('div', {
            className: 'memory-profile-toast' + (activeToast.isError ? ' is-error' : ''),
            role: 'status',
            textContent: activeToast.message,
        }));
    }

    function showToast(message, isError) {
        activeToast = message ? { message: String(message), isError: Boolean(isError) } : null;
        renderActiveToastIntoHost();
        window.clearTimeout(showToast._timer);
        if (activeToast) {
            showToast._timer = window.setTimeout(function () {
                activeToast = null;
                renderActiveToastIntoHost();
            }, 3600);
        }
    }

    function formatShortDate(iso) {
        if (!iso) return '';
        const d = new Date(iso);
        if (Number.isNaN(d.getTime())) return String(iso).slice(0, 10);
        const y = d.getFullYear();
        const m = String(d.getMonth() + 1).padStart(2, '0');
        const day = String(d.getDate()).padStart(2, '0');
        return y + '-' + m + '-' + day;
    }

    // 「11月25日」这种不带年份的日子，不是今年的带上年份；月日的写法跟着界面语言走。
    function formatDayLabel(iso) {
        const date = new Date(iso || NaN);
        if (Number.isNaN(date.getTime())) return String(iso || '').slice(0, 10);
        const parts = { month: 'short', day: 'numeric' };
        if (date.getFullYear() !== new Date().getFullYear()) parts.year = 'numeric';
        try {
            return new Intl.DateTimeFormat(getUiLanguage(), parts).format(date);
        } catch (_e) {
            return formatShortDate(iso);
        }
    }

    function formatShortDateTime(iso) {
        const d = new Date(iso || NaN);
        if (Number.isNaN(d.getTime())) return '';
        return formatShortDate(iso) + ' ' + String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
    }

    function setActiveTab(tabName) {
        if (tabName !== 'imprint' && tabName !== 'profile' && tabName !== 'recent' && tabName !== 'history') {
            tabName = 'imprint';
        }
        const tabChanged = activeTab !== tabName;
        activeTab = tabName;
        document.querySelectorAll('#memory-view-tabs .memory-view-tab').forEach(function (btn) {
            const selected = btn.getAttribute('data-memory-tab') === tabName;
            btn.setAttribute('aria-selected', selected ? 'true' : 'false');
        });
        const panels = {
            imprint: document.getElementById('memory-panel-imprint'),
            profile: document.getElementById('memory-panel-profile'),
            recent: document.getElementById('memory-panel-recent'),
            history: document.getElementById('memory-panel-history'),
        };
        Object.keys(panels).forEach(function (key) {
            if (panels[key]) {
                panels[key].hidden = key !== tabName;
            }
        });
        // 「我们的印记」露出来了：它藏着的时候如果整块重画过（换语言、后台刷新），里面会滚的框停在顶上，这时放回去
        if (tabName === 'imprint') settleImprintPages();
        const titleEl = document.getElementById('memory-editor-active-title');
        if (titleEl) {
            if (activeCharacter) {
                titleEl.textContent = activeCharacter;
            } else {
                titleEl.textContent = tr('memory.title', '记忆浏览');
            }
        }
        if (tabChanged) renderActiveToastIntoHost();
        syncManageExtra();
        window.dispatchEvent(new CustomEvent('neko:memory-tab-changed', {
            detail: { tab: tabName, changed: tabChanged },
        }));
    }

    async function fetchOverview(characterName) {
        if (!characterName) {
            overviewData = null;
            overviewCharacter = '';
            overviewError = '';
            starMapData = null;
            relatedCheckContext = null;
            snapshotsList = [];
            dagData = null;
            deepConflictsData = null;
            snapshotConfirmation = null;
            snapshotDeleteError = null;
            renderImprintPanel();
            renderProfilePanel();
            updateAttentionBadges();
            return;
        }
        const reqId = ++loadingRequestId;
        overviewError = '';
        if (overviewCharacter !== characterName) {
            overviewData = null;
            overviewCharacter = characterName;
            renderImprintPanel();
            renderProfilePanel();
        }
        // 改完一条记忆后列表会整个重来，把正在看的搜索也重查一遍，别让结果凭空消失。
        if (searchQuery && characterName === activeCharacter) runSearch(searchQuery);
        fetchStarMap(characterName);
        fetchSnapshots(characterName);
        try {
            const resp = await fetch(
                '/api/memory/overview/' + encodeURIComponent(characterName)
            );
            const data = await resp.json();
            if (reqId !== loadingRequestId) return;
            if (!resp.ok || !data.success) {
                overviewData = null;
                overviewError = data.error || tr('memory.loadFailed', '加载失败');
                renderImprintPanel();
                renderProfilePanel();
                return;
            }
            overviewError = '';
            overviewData = data;
            updateAttentionBadges();
            renderImprintPanel();
            renderProfilePanel();
        } catch (err) {
            if (reqId !== loadingRequestId) return;
            overviewData = null;
            overviewError = (err && err.message) ? err.message : tr('memory.loadFailed', '加载失败');
            renderImprintPanel();
            renderProfilePanel();
        }
    }

    async function fetchStarMap(characterName) {
        if (!characterName) {
            starMapData = null;
            starMapFailed = false;
            return;
        }
        const reqId = ++starMapRequestId;
        let loaded = false;
        try {
            const resp = await fetch(
                '/api/memory/star_map/' + encodeURIComponent(characterName)
            );
            const data = await resp.json();
            if (reqId !== starMapRequestId) return;
            if (resp.ok && data && data.success) {
                starMapData = data;
                loaded = true;
            }
        } catch (err) {
            if (reqId !== starMapRequestId) return;
            console.warn('[MemoryBrowser] star map failed to load:', err);
        }
        // 没取到：手上还有上一份就接着用它（下一次刷新会再取），一份都没有才显示出错的样子。
        starMapFailed = !loaded && !starMapData;
        if (loaded || starMapFailed) renderImprintPanel();
    }

    async function fetchSnapshots(characterName) {
        if (!characterName) {
            snapshotsList = [];
            return;
        }
        const reqId = ++snapshotsRequestId;
        snapshotsLoading = true;
        try {
            const resp = await fetch(
                '/api/memory/snapshots/' + encodeURIComponent(characterName)
            );
            const data = await resp.json();
            if (reqId !== snapshotsRequestId) return;
            if (resp.ok && data && data.success && Array.isArray(data.snapshots)) {
                snapshotsList = data.snapshots;
                vaultMaxKeep = data.max_keep || null;
            }
        } catch (_err) {
            // Non-blocking
        } finally {
            if (reqId === snapshotsRequestId) {
                snapshotsLoading = false;
                renderVaultPanel();
            }
        }
    }

    function isVaultBusy() {
        return Boolean(snapshotCreating || snapshotRestoringId || snapshotDeletingId);
    }

    async function handleCreateSnapshot(labelText) {
        const targetChar = activeCharacter;
        if (!targetChar || isVaultBusy()) return;
        const label = String(labelText || '').trim();
        snapshotCreating = true;
        renderVaultPanel();
        try {
            const resp = await postJsonWithCsrf(
                '/api/memory/snapshots/create/' + encodeURIComponent(targetChar),
                { label: label, reason: 'manual' }
            );
            const data = await resp.json();
            if (targetChar !== activeCharacter) return;
            if (!resp.ok || !data.success) {
                showToast(data.error || tr('memory.snapshotCreateFailed', '创建安全点失败'), true);
            } else {
                const input = document.getElementById('memory-snapshot-label-input');
                // 等待期间用户可能已经在写下一条备注了。
                if (input && input.value.trim() === label) input.value = '';
                showToast(tr('memory.snapshotCreatedToast', '已创建记忆安全点'), false);
                await fetchSnapshots(targetChar);
            }
        } catch (err) {
            if (targetChar !== activeCharacter) return;
            showToast((err && err.message) || tr('memory.snapshotCreateFailed', '创建安全点失败'), true);
        } finally {
            if (targetChar === activeCharacter) {
                snapshotCreating = false;
                renderVaultPanel();
            }
        }
    }

    async function handleRestoreSnapshot(snapshotId) {
        const targetChar = activeCharacter;
        if (!targetChar || !snapshotId || isVaultBusy()) return;
        snapshotRestoringId = snapshotId;
        snapshotConfirmation = null;
        renderVaultPanel();
        try {
            const resp = await postJsonWithCsrf(
                '/api/memory/snapshots/restore/' + encodeURIComponent(targetChar),
                { snapshot_id: snapshotId }
            );
            const data = await resp.json();
            if (resp.ok && data && data.success) {
                notifyMainWindowMemoryEdited(targetChar);
            }
            if (targetChar !== activeCharacter) return;
            if (!resp.ok || !data.success) {
                showToast(data.error || tr('memory.snapshotRestoreFailed', '恢复安全点失败'), true);
            } else {
                showToast(tr('memory.snapshotRestoredToast', '已恢复记忆安全点（恢复前已自动留存备份）'), false);
                dagData = null;
                deepConflictsData = null;
                await fetchOverview(targetChar);
            }
        } catch (err) {
            if (targetChar !== activeCharacter) return;
            showToast((err && err.message) || tr('memory.snapshotRestoreFailed', '恢复安全点失败'), true);
        } finally {
            if (targetChar === activeCharacter) {
                snapshotRestoringId = '';
                renderVaultPanel();
            }
        }
    }

    async function handleDeleteSnapshot(snapshotId) {
        const targetChar = activeCharacter;
        if (!targetChar || !snapshotId || isVaultBusy()) return;
        snapshotDeletingId = snapshotId;
        snapshotConfirmation = null;
        snapshotDeleteError = null;
        renderVaultPanel();
        let deleted = false;
        let message = tr('memory.snapshotDeleteFailed', '删除备份失败，请重试。');
        try {
            const resp = await postJsonWithCsrf(
                '/api/memory/snapshots/delete/' + encodeURIComponent(targetChar),
                { snapshot_id: snapshotId }
            );
            const data = await resp.json();
            deleted = Boolean(resp.ok && data.success);
            if (data.error === 'snapshot_in_use') {
                message = tr('memory.snapshotDeleteInUse', '上一次恢复还没做完，还要用到这份备份，暂时不能删。');
            }
        } catch (_err) {
            // 请求没走完，按失败提示
        }
        if (targetChar !== activeCharacter) return;
        if (deleted) {
            snapshotsList = snapshotsList.filter(function (snap) { return snap.snapshot_id !== snapshotId; });
            showToast(tr('memory.snapshotDeletedToast', '已删除备份'), false);
        } else {
            snapshotDeleteError = { id: snapshotId, message: message };
        }
        // 先刷新列表再放开按钮：没删干净的备份已经不能恢复了，别让它闪回「恢复至此」。
        await fetchSnapshots(targetChar);
        if (targetChar !== activeCharacter) return;
        snapshotDeletingId = '';
        renderVaultPanel();
    }

    async function handleExportZip(mode) {
        const targetChar = activeCharacter;
        if (!targetChar || exportingMode) return;
        const normMode = mode === 'diagnostics' ? 'diagnostics' : 'keepsake';
        exportingMode = normMode;
        if (normMode === 'keepsake') renderImprintPanel();
        else renderProfilePanel();
        try {
            const resp = await fetch(
                '/api/memory/export/' + encodeURIComponent(targetChar) + '?mode=' + normMode
            );
            if (!resp.ok) {
                let errMsg = tr('memory.exportFailed', '导出失败');
                try {
                    const j = await resp.json();
                    if (j && j.error) errMsg = j.error;
                } catch (_e) { /* ignore */ }
                if (targetChar === activeCharacter) {
                    showToast(errMsg, true);
                }
                return;
            }
            const blob = await resp.blob();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = normMode === 'diagnostics'
                ? 'neko_memory_diagnostics_redacted.zip'
                : (targetChar + '_keepsake.zip');
            document.body.appendChild(a);
            a.click();
            a.remove();
            URL.revokeObjectURL(url);
            if (targetChar === activeCharacter) {
                showToast(
                    normMode === 'diagnostics'
                        ? tr('memory.exportDiagnosticsSuccess', '脱敏诊断包 (ZIP) 已开始下载')
                        : tr('memory.exportKeepsakeSuccess', '珍藏记忆包 (ZIP) 已开始下载'),
                    false
                );
            }
        } catch (err) {
            if (targetChar === activeCharacter) {
                showToast((err && err.message) || tr('memory.exportFailed', '导出失败'), true);
            }
        } finally {
            if (targetChar === activeCharacter) {
                exportingMode = '';
                renderImprintPanel();
                renderProfilePanel();
            }
        }
    }

    async function handleToggleDag() {
        const targetChar = activeCharacter;
        if (!targetChar) return;
        if (dagExpanded) {
            dagExpanded = false;
            renderProfilePanel();
            return;
        }
        dagExpanded = true;
        if (dagData && dagData.character_name === targetChar && dagData._dataVersion === dataVersion) {
            renderProfilePanel();
            return;
        }
        const reqId = ++dagRequestId;
        const reqVer = dataVersion;
        dagLoading = true;
        renderProfilePanel();
        try {
            const resp = await fetch(
                '/api/memory/lineage_graph/' + encodeURIComponent(targetChar)
            );
            const data = await resp.json();
            if (targetChar !== activeCharacter || reqId !== dagRequestId || reqVer !== dataVersion) return;
            if (!resp.ok || !data.success) {
                showToast(data.error || tr('memory.dagLoadFailed', '加载记忆因果图失败'), true);
                dagExpanded = false;
            } else {
                data._dataVersion = reqVer;
                dagData = data;
            }
        } catch (err) {
            if (targetChar !== activeCharacter || reqId !== dagRequestId) return;
            showToast((err && err.message) || tr('memory.dagLoadFailed', '加载记忆因果图失败'), true);
            dagExpanded = false;
        } finally {
            if (targetChar === activeCharacter && reqId === dagRequestId) {
                dagLoading = false;
                renderProfilePanel();
            }
        }
    }

    async function handleRunDeepConflictCheck() {
        const targetChar = activeCharacter;
        if (!targetChar || deepConflictsLoading) return;
        deepConflictsLoading = true;
        renderProfilePanel();
        try {
            const resp = await postJsonWithCsrf(
                '/api/memory/deep_conflicts/' + encodeURIComponent(targetChar),
                { language: getUiLanguage() }
            );
            const data = await resp.json();
            if (targetChar !== activeCharacter) return;
            if (!resp.ok || !data.success) {
                showToast(data.error || tr('memory.deepConflictFailed', '深度矛盾核查失败，请检查纠错模型配置'), true);
            } else {
                deepConflictsData = data;
                showToast(
                    tr('memory.deepConflictDone', '深度核查完成，共检查 {{count}} 组高相似记忆', {
                        count: data.checked_pairs || 0,
                    }),
                    false
                );
            }
        } catch (err) {
            if (targetChar !== activeCharacter) return;
            showToast((err && err.message) || tr('memory.deepConflictFailed', '深度矛盾核查失败'), true);
        } finally {
            if (targetChar === activeCharacter) {
                deepConflictsLoading = false;
                renderProfilePanel();
            }
        }
    }

    async function handleLabelStarMapClusters() {
        const targetChar = activeCharacter;
        if (!targetChar || clusterLabeling) return;
        clusterLabeling = true;
        renderImprintPanel();
        try {
            const resp = await postJsonWithCsrf(
                '/api/memory/star_map/label_clusters/' + encodeURIComponent(targetChar),
                { language: getUiLanguage() }
            );
            const data = await resp.json();
            if (targetChar !== activeCharacter) return;
            if (!resp.ok || !data.success) {
                // Backend error text (machine codes, English exception text) is
                // for diagnosis; the user gets the translated hint.
                if (data && data.error) console.warn('[MemoryBrowser] star map labeling failed:', data.error);
                if (resp.status === 429) {
                    // Manual cooldown: say how long to wait, not that the model is misconfigured.
                    showToast(tr('memory.starMapLabelCooldown', '操作太频繁，请 {{seconds}} 秒后再刷新星团名称', {
                        seconds: (data && data.retry_after) || 15,
                    }), true);
                } else {
                    showToast(tr('memory.starMapLabelFailed', '刷新星团名称失败'), true);
                }
            } else {
                if (data.star_map) {
                    starMapData = Object.assign({ success: true }, data.star_map);
                } else {
                    await fetchStarMap(targetChar);
                }
                showToast(tr('memory.starMapLabelSuccess', '星团名称已更新'), false);
            }
        } catch (err) {
            if (targetChar !== activeCharacter) return;
            console.warn('[MemoryBrowser] star map labeling failed:', err);
            showToast(tr('memory.starMapLabelFailed', '刷新星团名称失败'), true);
        } finally {
            if (targetChar === activeCharacter) {
                clusterLabeling = false;
                renderImprintPanel();
            }
        }
    }

    async function checkRelatedMemoriesAfterMutation(kind, entryId, text, expectedChar, scopeMeta) {
        const targetChar = expectedChar || activeCharacter;
        if (!targetChar || targetChar !== activeCharacter || !text) return;
        const scope = scopeMeta || {};
        try {
            const resp = await postJsonWithCsrf(
                '/api/memory/related/' + encodeURIComponent(targetChar),
                {
                    kind: kind,
                    entry_id: entryId || '',
                    text: text,
                    top_k: 4,
                    subject_kind: scope.subject_kind || '',
                    subject_id: scope.subject_id || '',
                    scope: scope.scope || '',
                }
            );
            const data = await resp.json();
            if (targetChar !== activeCharacter) return;
            if (resp.ok && data && data.success && Array.isArray(data.related) && data.related.length > 0) {
                relatedCheckContext = {
                    sourceText: text,
                    items: data.related,
                };
                updateRelatedBannerSlot();
            }
        } catch (_err) {
            // Best-effort cascade helper
        }
    }

    function closeLineageDrawer() {
        const drawer = document.getElementById('memory-lineage-drawer');
        const backdrop = document.getElementById('memory-lineage-backdrop');
        const opener = lineageOpener;
        lineageOpener = null;
        if (backdrop) backdrop.hidden = true;
        if (!drawer || drawer.hidden) return;
        drawer.hidden = true;
        // 在抽屉里忘掉一条记忆会重绘后面的页面，原来那颗按钮就没了，退回当前页签。
        const target = opener && opener.isConnected && !opener.closest('[hidden]')
            ? opener
            : document.querySelector('#memory-view-tabs [aria-selected="true"]');
        if (target) target.focus({ preventScroll: true });
    }

    async function openLineageDrawer(item) {
        const targetChar = activeCharacter;
        if (!targetChar || !item || !item.id) return;
        const reqId = ++lineageRequestId;
        const drawer = document.getElementById('memory-lineage-drawer');
        const backdrop = document.getElementById('memory-lineage-backdrop');
        const body = document.getElementById('memory-lineage-drawer-body');
        if (!drawer || !backdrop || !body) return;

        if (drawer.hidden) lineageOpener = document.activeElement;
        backdrop.hidden = false;
        drawer.hidden = false;
        drawer.focus();
        body.textContent = '';
        body.appendChild(el('div', {
            className: 'memory-empty-state',
            textContent: tr('memory.loading', '加载中...'),
        }));

        try {
            const qs = '?kind=' + encodeURIComponent(item.kind || 'persona')
                + '&entry_id=' + encodeURIComponent(item.id);
            const resp = await fetch(
                '/api/memory/lineage/' + encodeURIComponent(targetChar) + qs
            );
            const data = await resp.json();
            if (targetChar !== activeCharacter || reqId !== lineageRequestId) return;
            if (!resp.ok || !data.success) {
                body.textContent = '';
                body.appendChild(el('div', {
                    className: 'memory-empty-state',
                    textContent: data.error || tr('memory.lineageLoadFailed', '暂时找不到这条记忆的来龙去脉'),
                }));
                return;
            }
            renderLineageStory(body, data);
        } catch (err) {
            if (targetChar !== activeCharacter || reqId !== lineageRequestId) return;
            body.textContent = '';
            body.appendChild(el('div', {
                className: 'memory-empty-state',
                textContent: (err && err.message) || tr('memory.lineageLoadFailed', '暂时找不到这条记忆的来龙去脉'),
            }));
        }
    }

    function renderLineageStory(body, story) {
        body.textContent = '';
        const steps = story.steps || {};
        const target = story.target || {};
        const conversations = steps.conversations || [];
        const facts = steps.facts || [];
        const reflections = steps.reflections || [];

        // Step 1: Conversations
        const step1 = el('section', { className: 'lineage-step-card' }, [
            el('div', { className: 'lineage-step-head' }, [
                el('span', { className: 'lineage-step-num', textContent: tr('memory.lineageStep1Title', '① 当时的那几句聊天') }),
                conversations.some(function (c) { return c.inferred; })
                    ? el('span', { className: 'memory-mini-badge', textContent: tr('memory.lineageInferredTag', '推测来自这段聊天') })
                    : null,
            ]),
        ]);
        if (!conversations.length) {
            step1.appendChild(el('div', {
                className: 'imprint-note-meta',
                textContent: tr('memory.lineageNoConv', '原始对话已较久远，未匹配到直接片段。'),
            }));
        } else {
            conversations.forEach(function (c) {
                const who = c.role === 'ai'
                    ? (activeCharacter || 'AI')
                    : tr('memory.me', '我');
                step1.appendChild(el('div', { className: 'lineage-snippet' }, [
                    el('div', { className: 'lineage-snippet-meta' }, [
                        el('span', { textContent: who }),
                        el('span', { textContent: formatShortDate(c.timestamp) }),
                    ]),
                    el('div', { textContent: c.text }),
                ]));
            });
        }
        body.appendChild(step1);

        // Step 2: Concrete Facts (with 1-click root forget!)
        const step2 = el('section', { className: 'lineage-step-card' }, [
            el('div', { className: 'lineage-step-head' }, [
                el('span', { className: 'lineage-step-num', textContent: tr('memory.lineageStep2Title', '② 记下的那件事') }),
                steps.facts_inferred
                    ? el('span', { className: 'memory-mini-badge', textContent: tr('memory.lineageInferredFactTag', '关联推测') })
                    : null,
            ]),
        ]);
        if (!facts.length) {
            step2.appendChild(el('div', {
                className: 'imprint-note-meta',
                textContent: tr('memory.lineageNoFacts', '没有关联到独立的事件记录（可能来自手动添加或外部导入）。'),
            }));
        } else {
            facts.forEach(function (f) {
                const snippet = el('div', { className: 'lineage-snippet' }, [
                    el('div', { className: 'lineage-snippet-meta' }, [
                        el('span', { textContent: f.archived ? tr('memory.lineageFactArchived', '已归档事件') : tr('memory.lineageFactActive', '具体事件') }),
                        el('span', { textContent: formatShortDate(f.created_at) }),
                    ]),
                    el('div', { textContent: f.text }),
                ]);
                if (!f.archived && f.id) {
                    snippet.appendChild(el('div', { className: 'memory-card-actions' }, [
                        el('button', {
                            type: 'button',
                            className: 'memory-pill-btn is-danger is-sm',
                            textContent: tr('memory.lineageForgetRootFact', '忘掉这条源头记忆'),
                            onClick: async function () {
                                const ok = await postMutation('/api/memory/fact/archive', {
                                    character_name: activeCharacter,
                                    fact_id: f.id,
                                }, tr('memory.lineageRootForgottenToast', '已忘掉源头事件'));
                                if (ok) {
                                    openLineageDrawer(target);
                                }
                            },
                        }),
                    ]));
                }
                step2.appendChild(snippet);
            });
        }
        body.appendChild(step2);

        // Step 3: Current Impression
        const targetDisplayText = target.text || (target.archived ? tr('memory.badgeArchived', '已归档') : '');
        const step3 = el('section', { className: 'lineage-step-card' }, [
            el('div', { className: 'lineage-step-head' }, [
                el('span', { className: 'lineage-step-num', textContent: tr('memory.lineageStep3Title', '③ 最终形成的印象') }),
            ]),
            el('div', { className: 'lineage-snippet' }, [
                el('div', { className: 'lineage-snippet-meta' }, [
                    el('span', { textContent: tr('memory.lineageCurrentImpression', '当前记忆') }),
                    el('span', { textContent: formatShortDate(target.created_at) }),
                ]),
                el('div', { textContent: targetDisplayText }),
            ]),
        ]);
        reflections.forEach(function (r) {
            const displayText = r.text || (r.archived ? tr('memory.badgeArchived', '已归档') : '');
            const sameAsTarget = target.kind === 'reflection'
                && String(r.id || '') !== ''
                && String(r.id || '') === String(target.id || '');
            if (displayText && !sameAsTarget && displayText !== targetDisplayText) {
                step3.appendChild(el('div', { className: 'lineage-snippet' }, [
                    el('div', { className: 'lineage-snippet-meta' }, [
                        el('span', { textContent: tr('memory.lineageLinkedReflection', '中间总结') }),
                        el('span', { textContent: formatShortDate(r.created_at) }),
                    ]),
                    el('div', { textContent: displayText }),
                ]));
            }
        });
        const versionHist = Array.isArray(steps.version_history) ? steps.version_history : [];
        if (versionHist.length > 0) {
            versionHist.slice().reverse().forEach(function (vh) {
                step3.appendChild(el('div', { className: 'lineage-snippet' }, [
                    el('div', { className: 'lineage-snippet-meta' }, [
                        el('span', { textContent: tr('memory.evolutionTag', '印象演变') }),
                        el('span', { textContent: formatShortDate(vh.replaced_at) }),
                    ]),
                    el('div', { textContent: vh.text }),
                ]));
            });
        }
        body.appendChild(step3);
    }

    function renderErrorState(msg) {
        const imp = document.getElementById('memory-panel-imprint');
        const prof = document.getElementById('memory-panel-profile');
        [imp, prof].forEach(function (panel) {
            if (!panel) return;
            panel.textContent = '';
            panel.appendChild(el('div', {
                className: 'memory-empty-state',
                textContent: msg,
            }));
        });
    }

    function updateAttentionBadges() {
        const badge = document.getElementById('memory-profile-tab-badge');
        if (!badge) return;
        const count = (overviewData && overviewData.imprint && overviewData.imprint.stats)
            ? Number(overviewData.imprint.stats.pending_attention_count || 0)
            : 0;
        if (count > 0) {
            badge.textContent = String(count);
            badge.hidden = false;
        } else {
            badge.textContent = '';
            badge.hidden = true;
        }
    }

    async function postMutation(url, payload, successToast) {
        const targetChar = (payload && payload.character_name) || activeCharacter;
        try {
            const resp = await postJsonWithCsrf(url, payload);
            const data = await resp.json();
            if (targetChar !== activeCharacter) {
                if (resp.ok && data.success) {
                    notifyMainWindowMemoryEdited(targetChar);
                }
                return Boolean(resp.ok && data.success);
            }
            if (!resp.ok || !data.success) {
                showToast(data.error || tr('memory.operationFailed', '操作失败'), true);
                if (resp.status === 409) {
                    await fetchOverview(targetChar);
                }
                return false;
            }
            if (successToast) {
                showToast(successToast, false);
            }
            dataVersion += 1;
            dagData = null;
            deepConflictsData = null;
            notifyMainWindowMemoryEdited(targetChar);
            await fetchOverview(targetChar);
            return true;
        } catch (err) {
            if (targetChar === activeCharacter) {
                showToast(err && err.message ? err.message : tr('memory.operationFailed', '操作失败'), true);
            }
            return false;
        }
    }

    // ── Tab 1: Imprint Rendering ─────────────────────────────────────

    function renderRadarSvg(dimensions) {
        const ns = 'http://www.w3.org/2000/svg';
        const svg = document.createElementNS(ns, 'svg');
        svg.setAttribute('viewBox', '0 0 280 240');
        svg.setAttribute('class', 'imprint-radar-svg');
        svg.setAttribute('role', 'img');
        svg.setAttribute('aria-label', tr('memory.imprintRadarTitle', 'TA 眼中的你维度分布'));

        const cx = 140;
        const cy = 120;
        const maxR = 76;
        const count = dimensions.length || 6;

        function pointAt(idx, radius) {
            const angle = (-Math.PI / 2) + (idx * 2 * Math.PI) / count;
            return [cx + Math.cos(angle) * radius, cy + Math.sin(angle) * radius];
        }

        // 4 concentric rings
        [0.25, 0.5, 0.75, 1.0].forEach(function (level) {
            const pts = [];
            for (let i = 0; i < count; i += 1) {
                const p = pointAt(i, maxR * level);
                pts.push(p[0].toFixed(1) + ',' + p[1].toFixed(1));
            }
            const poly = document.createElementNS(ns, 'polygon');
            poly.setAttribute('points', pts.join(' '));
            poly.setAttribute('class', 'imprint-radar-grid');
            svg.appendChild(poly);
        });

        // Axes & Labels
        const dataPts = [];
        const dotCoords = [];
        dimensions.forEach(function (dim, i) {
            const outer = pointAt(i, maxR);
            const axis = document.createElementNS(ns, 'line');
            axis.setAttribute('x1', String(cx));
            axis.setAttribute('y1', String(cy));
            axis.setAttribute('x2', outer[0].toFixed(1));
            axis.setAttribute('y2', outer[1].toFixed(1));
            axis.setAttribute('class', 'imprint-radar-axis');
            svg.appendChild(axis);

            const ratio = Math.max(dim.count > 0 ? 0.18 : 0.06, Math.min(1, Number(dim.ratio || 0)));
            const dp = pointAt(i, maxR * ratio);
            dataPts.push(dp[0].toFixed(1) + ',' + dp[1].toFixed(1));
            dotCoords.push(dp);

            const lp = pointAt(i, maxR + 22);
            const label = document.createElementNS(ns, 'text');
            label.setAttribute('x', lp[0].toFixed(1));
            label.setAttribute('y', (lp[1] + 4).toFixed(1));
            label.setAttribute('text-anchor', lp[0] < cx - 8 ? 'end' : (lp[0] > cx + 8 ? 'start' : 'middle'));
            label.setAttribute('class', 'imprint-radar-label');
            const dimTitle = tr('memory.dim_' + dim.key, dim.key);
            label.textContent = dimTitle;
            svg.appendChild(label);
        });

        const area = document.createElementNS(ns, 'polygon');
        area.setAttribute('points', dataPts.join(' '));
        area.setAttribute('class', 'imprint-radar-area');
        svg.appendChild(area);

        dotCoords.forEach(function (dp) {
            const dot = document.createElementNS(ns, 'circle');
            dot.setAttribute('cx', dp[0].toFixed(1));
            dot.setAttribute('cy', dp[1].toFixed(1));
            dot.setAttribute('r', '3.5');
            dot.setAttribute('class', 'imprint-radar-dot');
            svg.appendChild(dot);
        });

        return svg;
    }

    function getFallbackWarmCopy(imprint, charName) {
        const stats = imprint.stats || {};
        const warm = imprint.warm_summary || {};
        const stage = warm.stage_key || 'fresh';
        const topDims = (warm.top_dimensions || [])
            .map(function (k) { return tr('memory.dim_' + k, k); })
            .join(' · ');

        const summary = tr(
            'memory.warmSummary_' + stage,
            '你们已经相伴 {{days}} 天，聊过 {{messages}} 次，留下了 {{imprints}} 条专属了解与 {{facts}} 段珍贵记忆。',
            {
                name: charName || '',
                days: stats.companion_days || 0,
                messages: stats.total_messages || 0,
                imprints: stats.imprint_persona_count || 0,
                facts: stats.facts_total || 0,
            }
        );
        const commentary = topDims
            ? tr('memory.warmCommentaryWithDims', '{{name}} 最常记挂关于你的方面：{{dims}}。', {
                name: charName || '',
                dims: topDims,
            })
            : tr('memory.warmCommentaryEmpty', '随着日常对话慢慢积累，{{name}} 会越来越懂你的小习惯与偏好。', {
                name: charName || '',
            });
        const blessing = tr('memory.warmBlessing_' + stage, '愿接下来的每一天，都有温暖的陪伴和被记住的安心。', {
            name: charName || '',
        });
        return { summary, commentary, blessing };
    }

    async function handleGenerateWarmNote() {
        const targetChar = activeCharacter;
        if (!targetChar || noteGenerating) return;
        noteGenerating = true;
        renderImprintPanel();
        try {
            const resp = await postJsonWithCsrf(
                '/api/memory/imprint_note/' + encodeURIComponent(targetChar),
                { language: getUiLanguage() }
            );
            const data = await resp.json();
            if (targetChar !== activeCharacter) return;
            if (!resp.ok || !data.success) {
                showToast(data.error || tr('memory.generateNoteFailed', '生成寄语失败，请检查总结模型配置'), true);
            } else {
                if (overviewData && overviewData.imprint && overviewData.imprint.warm_summary) {
                    overviewData.imprint.warm_summary.cached_note = data.note;
                }
                showToast(tr('memory.generateNoteSuccess', '专属关系寄语已更新'), false);
            }
        } catch (err) {
            if (targetChar !== activeCharacter) return;
            showToast(err && err.message ? err.message : tr('memory.generateNoteFailed', '生成寄语失败'), true);
        } finally {
            if (targetChar === activeCharacter) {
                noteGenerating = false;
                renderImprintPanel();
            }
        }
    }

    // ── 对开的右页：选中那颗星所在的星团里，她记下的每一件事 ──────────────

    // 清单上下两边淡出去的那一截有多高（和样式表里清单的遮罩是一个数）。顶上那一截滚下去多少就长多少，长到这个数为止。
    const CLUSTER_LIST_FADE = 32;
    // 从选中的星引到右页那一行的细线：离星心多远起笔（让开选中的圈）。
    const STAR_LINK_START = 12;
    // 把那条线按现在的位置重画一遍（星图那一页每次重画都换成新的）。
    let redrawStarLink = function () {};

    // 不属于任何星团的星归在一起，算作最后一页。
    const LOOSE_CLUSTER_KEY = 'loose';

    function clusterKeyOf(point) {
        return point && Number(point.cluster_id) >= 0 ? String(point.cluster_id) : LOOSE_CLUSTER_KEY;
    }

    // 带星团颜色的小圆点。颜色跟着日夜换，由 paintClusterDots 统一上色。
    function clusterDot(clusterId) {
        return el('i', { className: 'starmap-legend-dot', 'data-cluster-dot': String(clusterId), 'aria-hidden': 'true' });
    }

    function paintClusterDots() {
        const colorOf = window.nekoMemoryStarMap && window.nekoMemoryStarMap.clusterColor;
        if (typeof colorOf !== 'function') return;
        document.querySelectorAll('#memory-cluster-page [data-cluster-dot]').forEach(function (dot) {
            dot.style.backgroundColor = colorOf(Number(dot.getAttribute('data-cluster-dot')));
        });
    }

    // 右页的每一页：星团照星图给的顺序排；有不属于任何星团的星时，它们排在最后一页。
    function clusterPages() {
        const points = (starMapData && starMapData.points) || [];
        const pages = ((starMapData && starMapData.clusters) || []).map(function (cluster) {
            return { key: String(cluster.id), clusterId: cluster.id, label: cluster.label, medoidUid: cluster.medoid_uid };
        });
        if (points.some(function (p) { return clusterKeyOf(p) === LOOSE_CLUSTER_KEY; })) {
            pages.push({
                key: LOOSE_CLUSTER_KEY,
                clusterId: -1,
                label: tr('memory.clusterPageLoose', '还没有归进星团的'),
                medoidUid: '',
            });
        }
        pages.forEach(function (page) {
            // 按记下的日子排，最近的在前
            page.members = points.filter(function (p) { return clusterKeyOf(p) === page.key; })
                .sort(function (a, b) { return String(b.created_at || '').localeCompare(String(a.created_at || '')); });
        });
        return pages.filter(function (page) { return page.members.length > 0; });
    }

    function renderClusterRow(point, selected, pointByUid) {
        const strength = Math.max(1, Math.min(3, Number(point.strength || 1)));
        const strengthLabel = tr('memory.strengthHint', '记忆深刻度') + ' ' + strength + ' / 3';
        const stars = el('span', { className: 'cluster-page-stars', role: 'img', 'aria-label': strengthLabel, title: strengthLabel });
        for (let i = 0; i < strength; i += 1) stars.appendChild(el('i', { className: 'nk-star' }));
        const row = el('button', {
            type: 'button',
            className: 'cluster-page-row',
            'aria-current': selected ? 'true' : null,
            'data-star-uid': point.uid,
            // 已经展开的那一行也能点：镜头还在全景（刚打开、点过「重置视角」）时对到它的星团上去。
            onClick: function () {
                if (typeof selectStarOnMap !== 'function') return;
                clusterPageView.refocus = true;
                selectStarOnMap(point.uid);
            },
        }, [
            stars,
            el('span', { className: 'cluster-page-text nk-voice', textContent: point.text }),
            el('span', { className: 'cluster-page-when' }, [
                el('span', {
                    className: 'cluster-page-date',
                    textContent: selected
                        ? tr('memory.starMapNotedOn', '{{date}}记下', { date: formatDayLabel(point.created_at) })
                        : formatDayLabel(point.created_at),
                }),
                point.user_pinned
                    ? el('span', { className: 'cluster-page-kept' }, [
                        el('i', { className: 'cluster-page-paw', 'aria-hidden': 'true' }),
                        el('span', { textContent: tr('memory.badgePinned', '已牢记') }),
                    ])
                    : null,
            ]),
        ]);
        const item = el('li', { className: 'cluster-page-item' + (selected ? ' is-current' : '') }, [row]);
        if (!selected) return item;

        // 选中的那一条：下面展开和它相连的记忆（最多两条，各占一行）和两颗按钮。别的行不摆按钮。
        const related = (point.neighbors || []).map(function (uid) { return pointByUid[uid]; }).filter(Boolean).slice(0, 2);
        const open = el('div', { className: 'cluster-page-open' });
        if (related.length) {
            open.appendChild(el('div', { className: 'cluster-page-rel-title', textContent: tr('memory.starMapRelatedStars', '与之相连的记忆') }));
            open.appendChild(el('div', { className: 'cluster-page-rel-list' }, related.map(function (other) {
                return el('button', {
                    type: 'button',
                    className: 'cluster-page-rel',
                    title: other.text,
                    onClick: function () {
                        if (typeof selectStarOnMap !== 'function') return;
                        clusterPageView.refocus = true;
                        selectStarOnMap(other.uid);
                    },
                }, [clusterDot(other.cluster_id), el('span', { className: 'cluster-page-rel-text nk-voice', textContent: other.text })]);
            })));
        }
        const actions = el('div', { className: 'cluster-page-actions' });
        if (point.id) {
            actions.appendChild(nkButton('secondary', tr('memory.actionWhyRemember', '为什么这么记？'), {
                size: 'sm',
                onClick: function () { openLineageDrawer(point); },
            }));
        }
        actions.appendChild(nkButton('tonal', tr('memory.starMapGoCorrect', '去校准'), {
            size: 'sm',
            onClick: function () {
                if (!point.text) return;
                setActiveTab('profile');
                runSearch(point.text.slice(0, 14), true);
            },
        }));
        open.appendChild(actions);
        item.appendChild(open);
        return item;
    }

    // 把一样东西挪进它所在的滚动框看得见的地方：只动这个框自己，不带着外面的页一起滚。
    // fade：框的两沿（竖着滚是上下，横着滚是左右）各有多宽的一截是淡出去的，不算看得见
    // （滚到头的那一沿没有淡出，浏览器自己会停在头上）。fadeEnd：后面那一沿和前面的不一样宽时另给。
    function revealWithin(scroller, node, horizontal, fade, fadeEnd) {
        const box = scroller.getBoundingClientRect();
        const rect = node.getBoundingClientRect();
        const far = fadeEnd === undefined ? fade : fadeEnd;
        const top = box.top + fade;
        const bottom = box.bottom - far;
        if (horizontal) {
            const left = box.left + fade;
            const right = box.right - far;
            if (rect.left < left) scroller.scrollLeft -= left - rect.left;
            else if (rect.right > right) scroller.scrollLeft += Math.min(rect.left - left, rect.right - right);
        } else if (rect.top < top) {
            scroller.scrollTop -= top - rect.top;
        } else if (rect.bottom > bottom) {
            scroller.scrollTop += Math.min(rect.top - top, rect.bottom - bottom);
        }
    }

    // 把图例里的一颗整个挪到两头淡出的那两截中间。那两截就是图例左右的留白（右边的比左边宽）。
    function revealLegendPill(pill) {
        const legend = pill.parentElement;
        const edges = window.getComputedStyle(legend);
        revealWithin(legend, pill, true, parseFloat(edges.paddingInlineStart) || 0, parseFloat(edges.paddingInlineEnd) || 0);
    }

    // 清单顶上淡出多高：没滚的时候不淡（第一行是完整的），往下滚了多少就淡多少，到 CLUSTER_LIST_FADE 为止。
    function fadeClusterListTop(list) {
        list.style.setProperty('--cluster-list-fade-top', Math.min(list.scrollTop, CLUSTER_LIST_FADE) + 'px');
    }

    // 星图上选中的星变了（含刚挂上的那一次）：右页换成它所在的那一页，选中的那一行展开。
    // changed：是不是真的换了选中（点星、点图例、点右页）；刚挂上、整块重画以后的那一次不算。
    function renderClusterPageBody(body, point, changed) {
        body.textContent = '';
        if (!point) return;
        const pages = clusterPages();
        const index = pages.findIndex(function (page) { return page.key === clusterKeyOf(point); });
        if (index < 0) return;
        const page = pages[index];
        const pointByUid = {};
        starMapData.points.forEach(function (p) { pointByUid[p.uid] = p; });

        const list = el('ul', { className: 'cluster-page-list', 'aria-labelledby': 'memory-cluster-page-title' },
            page.members.map(function (member) { return renderClusterRow(member, member.uid === point.uid, pointByUid); }));
        body.appendChild(el('header', { className: 'cluster-page-head' }, [
            el('h3', { id: 'memory-cluster-page-title', className: 'cluster-page-title' }, [
                page.clusterId >= 0 ? clusterDot(page.clusterId) : null,
                el('span', { textContent: page.label }),
            ]),
            el('p', {
                className: 'cluster-page-count',
                textContent: tr('memory.clusterPageCount', '{{name}} 记下了 {{count}} 条，最近的在前', {
                    name: activeCharacter,
                    count: page.members.length,
                }),
            }),
        ]));
        body.appendChild(list);

        // 页脚：上一个、下一个星团，按钮上写的是星团的名字。点了选中那一团的代表星（和点图例一样）。
        if (pages.length > 1) {
            const turnTo = function (step, labelKey, labelFallback, className) {
                const target = pages[(index + step + pages.length) % pages.length];
                const star = pointByUid[target.medoidUid] || target.members[0];
                return nkButton('secondary', target.label, {
                    size: 'sm',
                    className: 'nk-btn nk-btn--secondary nk-btn--sm ' + className,
                    'aria-label': tr(labelKey, labelFallback, { name: target.label }),
                    onClick: function () {
                        if (typeof selectStarOnMap !== 'function') return;
                        clusterPageView.refocus = true;
                        selectStarOnMap(star.uid);
                    },
                });
            };
            body.appendChild(el('footer', { className: 'cluster-page-pager' }, [
                turnTo(-1, 'memory.clusterPagePrev', '上一个星团：{{name}}', 'cluster-page-prev'),
                turnTo(1, 'memory.clusterPageNext', '下一个星团：{{name}}', 'cluster-page-next'),
            ]));
        }
        paintClusterDots();

        // 清单在自己里面滚。整块重画以后还在同一页：放回读到的地方，不替人滚。
        // 换了选中、换了页（含刚打开）：选中的那一行、图例上它那一团不在视野里就挪到看得见。
        // 刚打开时选中的就是第一行（星图默认选这个星团里最近记下的一条），清单停在最顶上。
        const current = list.querySelector('.cluster-page-item.is-current');
        const samePage = clusterPageView.key === page.key;
        if (!samePage) {
            clusterPageView.key = page.key;
            clusterPageView.scrollTop = 0;
        }
        // 还欠着的「挪到看得见」，清单露着的那一次落定才做。行：换了选中、换了页才欠；
        // 图例：每次重画都是新的、从头排起，所以每次都欠，读到清单哪里不受它影响
        let revealRow = changed || !samePage;
        let revealPill = true;
        settleClusterList = function () {
            // 清单藏着的时候（页签没露着、翻在手账那一页）量不到东西、也滚不动：什么都不做，读到的地方原样存着
            if (!list.clientHeight) return;
            list.scrollTop = clusterPageView.scrollTop;
            if (revealRow) {
                revealRow = false;
                if (current) revealWithin(list, current, false, CLUSTER_LIST_FADE);
            }
            if (revealPill) {
                revealPill = false;
                const legend = document.querySelector('#memory-starmap-host .starmap-legend');
                const pill = legend && page.clusterId >= 0 ? legend.children[index] : null;
                if (pill) revealLegendPill(pill);
            }
            clusterPageView.scrollTop = list.scrollTop;
            fadeClusterListTop(list);
            redrawStarLink();
        };
        settleClusterList();
        list.addEventListener('scroll', function () {
            clusterPageView.scrollTop = list.scrollTop;
            fadeClusterListTop(list);
            redrawStarLink();
        }, { passive: true });
        // 是点右页换的选中：点的那颗按钮已经重画掉了，焦点放到新选中的那一行上。
        if (clusterPageView.refocus && current) current.querySelector('.cluster-page-row').focus({ preventScroll: true });
        clusterPageView.refocus = false;
    }

    // 一行提醒：有待确认的事时才有。两页各有一份（星图那一页在右页最上面，手账在信的上面），同一时刻只露着一份；
    // 全页唯一点亮的按钮在这里。
    function renderAttentionRow(count) {
        if (!(count > 0)) return null;
        return el('div', { className: 'imprint-attention-banner' }, [
            el('span', {
                className: 'imprint-attention-text',
                textContent: tr(
                    'memory.imprintPendingBanner',
                    '有 {{count}} 条记忆待确认或需要整理，帮 {{name}} 校准一下？',
                    { count: count, name: activeCharacter }
                ),
            }),
            nkButton('primary', tr('memory.goReviewNow', '去看看'), {
                size: 'sm',
                onClick: function () {
                    setActiveTab('profile');
                    const title = document.getElementById('memory-attention-title');
                    if (title) title.focus({ preventScroll: true });
                },
            }),
        ]);
    }

    // 对开：左页是整幅星图，右页是清单。星图要量画布的大小，所以调用的人先把这一块挂进面板再调 mountInto。
    function buildImprintSpread(starMapView, pendingCount) {
        const starMapHost = el('div', { id: 'memory-starmap-host' });
        const pageBody = el('div', { className: 'cluster-page-body' });
        const page = el('aside', {
            id: 'memory-cluster-page',
            className: 'cluster-page',
            'aria-label': tr('memory.clusterPageLabel', '这个星团里记下的事'),
        }, [renderAttentionRow(pendingCount), pageBody]);
        const node = el('div', { className: 'imprint-spread' }, [
            el('section', {
                id: 'memory-starmap-card',
                className: 'imprint-spread-map',
                'aria-label': tr('memory.starMapTitle', '专属记忆星图'),
            }, [starMapHost]),
            page,
        ]);

        // 选中的那颗星和右页展开的那一行之间一条很细的线，颜色是它的星团的颜色。
        // 镜头对到那个星团以后才画（全景时不画）；星被拖到画布外面、那一行滚出了清单看得见的范围时不画。
        const link = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        const linkPath = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        link.setAttribute('class', 'imprint-link');
        link.setAttribute('aria-hidden', 'true');
        link.appendChild(linkPath);
        node.appendChild(link);
        let starAt = null;
        redrawStarLink = function () {
            const stage = starMapHost.querySelector('.starmap-stage');
            const list = pageBody.querySelector('.cluster-page-list');
            const row = pageBody.querySelector('.cluster-page-item.is-current');
            let d = '';
            if (starAt && stage && list && row) {
                const base = node.getBoundingClientRect();
                const stageBox = stage.getBoundingClientRect();
                const listBox = list.getBoundingClientRect();
                const rowBox = row.getBoundingClientRect();
                // 线落在那一行第一行字的高度上
                const y = rowBox.top + Math.min(rowBox.height / 2, 32);
                if (y > listBox.top + Math.min(list.scrollTop, CLUSTER_LIST_FADE) && y < listBox.bottom - CLUSTER_LIST_FADE) {
                    const x1 = stageBox.left - base.left + starAt.x + STAR_LINK_START;
                    const y1 = stageBox.top - base.top + starAt.y;
                    const x2 = rowBox.left - base.left;
                    const y2 = y - base.top;
                    const bend = Math.max(0, x2 - x1) / 2;
                    d = 'M' + x1.toFixed(1) + ' ' + y1.toFixed(1)
                        + ' C' + (x1 + bend).toFixed(1) + ' ' + y1.toFixed(1)
                        + ' ' + (x2 - bend).toFixed(1) + ' ' + y2.toFixed(1)
                        + ' ' + x2.toFixed(1) + ' ' + y2.toFixed(1);
                }
            }
            linkPath.setAttribute('d', d);
            linkPath.style.stroke = starAt ? starAt.color : '';
        };

        function mountInto() {
            selectStarOnMap = null;
            if (starMapData && window.nekoMemoryStarMap && typeof window.nekoMemoryStarMap.mount === 'function') {
                unmountStarMap = window.nekoMemoryStarMap.mount(starMapHost, starMapData, {
                    view: starMapView,
                    spotlight: true,
                    // 面板左上角的小切换压在画布上：它占的那一块里不写星团的名字（照它现在实际多大）
                    keepClear: function () {
                        const pages = document.querySelector('#memory-panel-imprint > .imprint-switch');
                        return pages ? pages.getBoundingClientRect() : null;
                    },
                    coldStartInfoHost: pageBody,
                    onSelect: function (point, info) { renderClusterPageBody(pageBody, point, !info.initial); },
                    onSelectedAt: function (at) {
                        starAt = at && at.focused ? at : null;
                        redrawStarLink();
                    },
                });
                if (typeof unmountStarMap === 'function') selectStarOnMap = unmountStarMap.select;
                // 用 Tab 在图例里走：横着滚的框里，一颗只要露着三十来个像素浏览器就算看得见、不替人滚，
                // 会停在淡出的那一截里或者切掉一半，这里补上。鼠标按下去的不管：按着的那一颗不能从指针底下挪走
                const legend = starMapHost.querySelector('.starmap-legend');
                if (legend) {
                    legend.addEventListener('focusin', function (ev) {
                        if (ev.target.matches(':focus-visible')) revealLegendPill(ev.target);
                    });
                }
            } else if (starMapFailed) {
                starMapHost.appendChild(renderStageNote(
                    'error',
                    tr('memory.starMapLoadFailed', '星图没能加载出来'),
                    nkButton('secondary', tr('memory.retry', '重试'), {
                        size: 'sm',
                        onClick: function () {
                            starMapFailed = false;
                            renderImprintPanel();
                            fetchStarMap(activeCharacter);
                        },
                    })
                ));
            } else {
                starMapHost.appendChild(renderStageNote('loading', tr('memory.starMapLoading', '正在展开星图')));
            }
        }
        return { node: node, mountInto: mountInto };
    }

    // 「刷新星团名称」这颗按钮（放在「记忆管理」菜单里）。星图没就绪、一个星团都没有时没有它。
    function renderClusterRelabelButton() {
        if (!starMapData || !starMapData.ready || !(starMapData.clusters || []).length) return null;
        return el('button', {
            type: 'button',
            className: 'memory-manage-item',
            disabled: clusterLabeling,
            onClick: handleLabelStarMapClusters,
        }, [el('span', {
            textContent: clusterLabeling
                ? tr('memory.starMapLabeling', '正在为星团命名...')
                : tr('memory.starMapRefreshLabels', '刷新星团名称'),
        })]);
    }

    // 「记忆管理」菜单最下面留给当前页签的那个空位：在印记页签时放「刷新星团名称」，离开就拿走。
    // 焦点正停在那颗按钮上时（后台刷新到了）：交给换上来的那一颗；没有了、或者点不了，就交给「记忆管理」。
    function syncManageExtra() {
        const slot = document.getElementById('memory-manage-extra');
        if (!slot) return;
        const hadFocus = slot.contains(document.activeElement);
        slot.textContent = '';
        const relabel = activeTab === 'imprint' && activeCharacter ? renderClusterRelabelButton() : null;
        if (relabel) slot.appendChild(relabel);
        if (!hadFocus) return;
        const next = relabel && !relabel.disabled ? relabel : document.getElementById('memory-manage-trigger');
        if (next) next.focus({ preventScroll: true });
    }

    // ── 第二页：她写给你的话 ───────────────────────────────────────

    // 这一页里的一节。data-imprint-sec 是给卡面下面那三个字的页内导航认的。
    function renderImprintSection(key, navLabel, attrs, children) {
        return el('section', Object.assign({
            className: 'imprint-sec',
            'data-imprint-sec': key,
            'data-imprint-sec-label': navLabel,
        }, attrs || {}), children);
    }

    // 一节的标题行：左边标题和一句副标题，右端放这一节自己的东西（按钮，或者一个数）。
    function renderImprintSectionHead(titleId, title, sub, aside) {
        return el('header', { className: 'imprint-sec-head' }, [
            el('div', { className: 'imprint-sec-heading' }, [
                el('h3', { id: titleId, className: 'imprint-sec-title', textContent: title }),
                el('p', { className: 'imprint-sec-sub', textContent: sub }),
            ]),
            aside || null,
        ]);
    }

    // 她的卡面：图问外壳给的 window.nekoMemoryHer.image(name)（交回地址或 null）。没有它、没有图时是一颗星。
    // 同一位角色问到过的地址记着，整块重画时直接用，不闪一下占位再出来。
    function renderHerCard(name) {
        const figure = el('figure', { className: 'imprint-her-card' }, [el('i', { className: 'nk-star', 'aria-hidden': 'true' })]);
        const show = function (url) {
            if (!url) return;
            const img = el('img', { alt: '', draggable: 'false' });
            img.addEventListener('load', function () { figure.classList.add('has-image'); });
            img.src = url;
            figure.appendChild(img);
        };
        if (herImage.name === name) {
            show(herImage.url);
        } else if (window.nekoMemoryHer && typeof window.nekoMemoryHer.image === 'function') {
            Promise.resolve(window.nekoMemoryHer.image(name)).then(function (url) {
                herImage.name = name;
                herImage.url = url || '';
                if (figure.isConnected && name === activeCharacter) show(herImage.url);
            }).catch(function () {
                // 取不到图就留着那颗星
            });
        }
        return figure;
    }

    // 信那一节：她写的三段、落款、落款下面一行小字（相伴几天、聊过几句、记住几件事）、两颗只有字的小按钮。
    // 还没有寄语时是一句话加「生成专属寄语」：没有待确认的事时它是这一页点亮的那一颗；有的时候点亮的是上面那一行的
    // 「去看看」（有事等着人答，生成寄语什么时候都行），它退成次按钮。
    function renderLetterSection(imprint, pendingCount) {
        const stats = imprint.stats || {};
        const cached = (imprint.warm_summary || {}).cached_note;
        const navLabel = tr('memory.navLetter', '寄语');
        const keepsakeBtn = nkButton('ghost', exportingMode === 'keepsake'
            ? tr('memory.exportingZip', '打包中...')
            : tr('memory.exportKeepsakeZip', '珍藏导出 (ZIP)'), {
            id: 'memory-export-keepsake-btn',
            size: 'sm',
            disabled: exportingMode === 'keepsake',
            onClick: function () { handleExportZip('keepsake'); },
        });
        const noteBtn = nkButton(cached ? 'ghost' : (pendingCount > 0 ? 'secondary' : 'primary'), noteGenerating
            ? tr('memory.generatingNote', '正在整理寄语...')
            : (cached ? tr('memory.refreshWarmNote', '刷新专属寄语') : tr('memory.generateWarmNote', '生成专属寄语')), {
            id: 'memory-generate-note-btn',
            size: 'sm',
            disabled: noteGenerating,
            onClick: handleGenerateWarmNote,
        });
        const statsLine = el('p', {
            className: 'imprint-letter-stats',
            textContent: tr('memory.letterStatsLine', '相伴 {{days}} 天 · 聊过 {{messages}} 句 · 记住 {{facts}} 件事', {
                days: stats.companion_days > 0 ? stats.companion_days : '—',
                messages: stats.total_messages || 0,
                facts: stats.facts_total || 0,
            }),
        });
        // 记忆还不到能排出星图的数：信下面一行说一声，带进度。
        let growing = null;
        if (starMapData && !starMapData.ready) {
            const cur = Number(starMapData.embedded_count || 0);
            const need = Number(starMapData.min_required || 15);
            const pct = Math.max(4, Math.min(100, Math.round((cur / Math.max(1, need)) * 100)));
            growing = el('div', { className: 'imprint-letter-growing' }, [
                el('span', {
                    id: 'imprint-letter-growing-label',
                    textContent: tr('memory.starMapGrowing', '星图还在长：{{cur}} / {{need}}', { cur: cur, need: need }),
                }),
                el('div', {
                    className: 'nk-meter',
                    role: 'progressbar',
                    // 这条进度是什么的进度：就是旁边那句话
                    'aria-labelledby': 'imprint-letter-growing-label',
                    'aria-valuemin': 0,
                    'aria-valuemax': need,
                    'aria-valuenow': Math.min(cur, need),
                    style: '--p: ' + pct + '%; --p-inv: ' + (100 / pct),
                }, [el('div', { className: 'nk-meter__fill' })]),
            ]);
        }
        const attrs = { className: 'imprint-sec imprint-letter', 'aria-label': navLabel };
        // 这一节里的东西都装在 .imprint-letter-main 里，最少和左边的卡面一样高：提醒那一行在最上面，
        // 信在剩下的那一块里，比它矮的时候上下居中。
        const section = function (children) {
            return renderImprintSection('letter', navLabel, attrs, [el('div', { className: 'imprint-letter-main' }, [
                renderAttentionRow(pendingCount),
                el('div', { className: 'imprint-letter-body' }, children),
            ])]);
        };

        if (!cached) {
            return section([
                el('p', {
                    className: 'imprint-letter-empty',
                    textContent: tr('memory.letterEmpty', '{{name}} 还没有给你写寄语', { name: activeCharacter }),
                }),
                el('div', { className: 'imprint-letter-tools' }, [noteBtn, keepsakeBtn]),
                statsLine,
                growing,
            ]);
        }

        // 模型没给全的那一段用按阶段拼的固定文案补上。
        const fallback = getFallbackWarmCopy(imprint, activeCharacter);
        const signature = cached.generated_at
            ? tr('memory.letterSignature', '{{name}} · {{date}}', { name: activeCharacter, date: formatDayLabel(cached.generated_at) })
            : activeCharacter;
        return section([
            el('div', { className: 'imprint-letter-text nk-voice' }, [
                el('p', { className: 'imprint-summary-text', textContent: cached.summary || fallback.summary }),
                el('p', { className: 'imprint-commentary-text', textContent: cached.commentary || fallback.commentary }),
                el('p', { className: 'imprint-blessing-text', textContent: cached.blessing || fallback.blessing }),
            ]),
            el('p', { className: 'imprint-letter-sign nk-voice' }, [
                el('i', { className: 'nk-star', 'aria-hidden': 'true' }),
                el('span', { textContent: signature }),
            ]),
            statsLine,
            el('div', { className: 'imprint-letter-tools' }, [noteBtn, keepsakeBtn]),
            growing,
        ]);
    }

    // 4. 维度一节：左边雷达看形状，右边按条数从多到少排一列看数；标题行右端是「刻进心里的了解」的条数。
    function renderDimsSection(imprint) {
        const dimensions = imprint.dimensions || [];
        const stats = imprint.stats || {};
        const ranked = dimensions.slice().sort(function (a, b) {
            return Number(b.count || 0) - Number(a.count || 0);
        });
        return renderImprintSection('dims', tr('memory.navDims', '维度'), { 'aria-labelledby': 'imprint-dims-title' }, [
            renderImprintSectionHead(
                'imprint-dims-title',
                tr('memory.imprintRadarTitle', 'TA 了解你的维度'),
                tr('memory.imprintRadarSub', '记录你们在偏好、习惯、性格、回忆、约定与共同成长上的沉淀'),
                el('p', { className: 'imprint-sec-aside imprint-dims-total' }, [
                    el('span', { textContent: tr('memory.statImprintPersona', '刻进心里的了解') }),
                    el('b', { textContent: String(stats.imprint_persona_count || 0) }),
                ])
            ),
            el('div', { className: 'imprint-dims' }, [
                el('div', { className: 'imprint-radar-wrap' }, [renderRadarSvg(dimensions)]),
                el('ol', { className: 'imprint-dims-list' }, ranked.map(function (dim) {
                    const share = Math.max(0, Math.min(1, Number(dim.ratio || 0)));
                    return el('li', { className: 'imprint-dims-row' }, [
                        el('span', { className: 'imprint-dims-name', textContent: tr('memory.dim_' + dim.key, dim.key) }),
                        el('span', { className: 'imprint-dims-track', 'aria-hidden': 'true' }, [
                            el('span', { className: 'imprint-dims-fill', style: '--share: ' + share }),
                        ]),
                        el('span', { className: 'imprint-dims-count', textContent: String(dim.count || 0) }),
                    ]);
                })),
            ]),
        ]);
    }

    // 5. 足迹一节：高光印记（最多 6 条）和印象变迁（最多 4 条）排成一条时间线，新的在上。
    function renderTrailSection(imprint) {
        const entries = (imprint.milestones || []).slice(0, 6).map(function (m) {
            return {
                date: m.date,
                kind: tr('memory.milestoneCat_' + m.category, m.category || 'highlight'),
                text: m.text,
            };
        }).concat((imprint.evolution || []).slice(0, 4).map(function (ev) {
            return {
                date: ev.changed_at,
                kind: tr('memory.evolutionTag', '印象演变'),
                previous: ev.previous_text,
                text: ev.current_text,
            };
        }));
        entries.sort(function (a, b) {
            return String(b.date || '').localeCompare(String(a.date || ''));
        });
        const body = entries.length
            ? el('ul', { className: 'imprint-timeline-list', 'aria-labelledby': 'imprint-timeline-title' }, entries.map(function (entry) {
                return el('li', { className: 'imprint-timeline-item' }, [
                    el('span', { className: 'imprint-timeline-date', textContent: formatDayLabel(entry.date) }),
                    el('span', { className: 'imprint-timeline-tag', textContent: entry.kind }),
                    el('p', { className: 'imprint-timeline-text nk-voice' }, entry.previous
                        ? [
                            el('del', { className: 'imprint-evolution-old', textContent: entry.previous }),
                            el('span', { className: 'imprint-evolution-new', textContent: entry.text }),
                        ]
                        : [entry.text]),
                ]);
            }))
            : el('p', {
                className: 'imprint-sec-empty',
                textContent: tr('memory.noMilestonesYet', '随着一起经历更多故事，重要的回忆与默契会沉淀在这里。'),
            });
        return renderImprintSection('trail', tr('memory.navTrail', '足迹'), { 'aria-labelledby': 'imprint-timeline-title' }, [
            renderImprintSectionHead(
                'imprint-timeline-title',
                tr('memory.milestonesTitle', '高光印记与印象变迁'),
                tr('memory.milestonesSub', '那些被牢记的共同片段，以及 TA 对你认识的悄然更新')
            ),
            body,
        ]);
    }

    // 第二页：左边一栏是她的卡面、名字、阶段和三个字的页内导航（不跟着滚），右边是信、维度、足迹（会滚）。
    function buildLetterPage(imprint, pendingCount) {
        const stage = (imprint.warm_summary && imprint.warm_summary.stage_key) || 'fresh';
        const sections = [renderLetterSection(imprint, pendingCount), renderDimsSection(imprint), renderTrailSection(imprint)];
        const scroller = el('div', { className: 'imprint-letter-scroll' }, sections);

        // 页内导航：跟着滚动标出当前节，点了滚过去（减少动效时直接到）。
        const nav = el('nav', { className: 'imprint-her-nav', 'aria-label': tr('memory.imprintPageNav', '这一页的内容') });
        // 点了哪个就标哪个：下面的内容不够长时滚到底也到不了那一节的顶上，按滚动位置判会标成最后一节。
        // 点中的是哪一节记在 letterReading.section 里（整块重画以后接着算数），这里记它要滚到的地方（top）、离那里还差多少（gap）。
        const picked = { top: 0, gap: 0 };
        const pickedIndex = function () {
            return sections.findIndex(function (section) { return section.getAttribute('data-imprint-sec') === letterReading.section; });
        };
        const aimAtPicked = function () {
            const section = sections[pickedIndex()];
            if (!section) return;
            picked.top = Math.max(0, Math.min(section.offsetTop, scroller.scrollHeight - scroller.clientHeight));
            picked.gap = Math.abs(scroller.scrollTop - picked.top);
        };
        const links = sections.map(function (section) {
            const link = el('button', {
                type: 'button',
                textContent: section.getAttribute('data-imprint-sec-label'),
                onClick: function () {
                    const smooth = !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
                    letterReading.section = section.getAttribute('data-imprint-sec');
                    aimAtPicked();
                    // 已经停在那里（比如早就滚到底了）就不会再滚：标记这就换
                    mark();
                    scroller.scrollTo({ top: section.offsetTop, behavior: smooth ? 'smooth' : 'auto' });
                },
            });
            nav.appendChild(link);
            return link;
        });
        const mark = function () {
            // 这一页没露着的时候量不出东西，不动
            if (!scroller.clientHeight) return;
            let current = 0;
            sections.forEach(function (section, i) {
                if (section.offsetTop - scroller.scrollTop <= scroller.clientHeight * 0.35) current = i;
            });
            if (scroller.scrollTop > 0 && scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop <= 2) current = sections.length - 1;
            if (letterReading.section) current = pickedIndex();
            links.forEach(function (link, i) { link.setAttribute('aria-current', i === current ? 'true' : 'false'); });
            letterReading.at = scroller.scrollTop;
        };
        scroller.addEventListener('scroll', function () {
            if (letterReading.section) {
                // 往点中的那一节去的一路上、到了以后，标的都是它；离它越来越远就是人自己在滚了，交回按滚动位置判。
                // 窗口变高时能滚的变少，停在底部的会被浏览器往上收一截，那不是人滚的：要去的地方也跟着收到新的底部
                picked.top = Math.min(picked.top, Math.max(0, scroller.scrollHeight - scroller.clientHeight));
                const gap = Math.abs(scroller.scrollTop - picked.top);
                if (gap > picked.gap + 1) letterReading.section = '';
                else picked.gap = gap;
            }
            mark();
        }, { passive: true });

        const card = renderHerCard(activeCharacter);
        const node = el('div', { className: 'imprint-page imprint-page-letter', 'data-imprint-page-name': 'letter' }, [
            el('aside', { className: 'imprint-her' }, [
                card,
                el('p', { className: 'imprint-her-name', textContent: activeCharacter }),
                el('p', { className: 'imprint-her-stage' }, [
                    el('i', { className: 'nk-star', 'aria-hidden': 'true' }),
                    el('span', { textContent: tr('memory.stage_' + stage, stage) }),
                ]),
                nav,
            ]),
            scroller,
        ]);
        // 卡面现在多高告诉样式表（窗口矮的时候它会缩）：信比卡面矮的时候照这个数和它上下居中。
        watchImprintSize(card, function () {
            node.style.setProperty('--imprint-her-card-height', card.offsetHeight + 'px');
        });
        // 挂进页面以后、这一页翻出来以后：放回读到的地方，标出当前节。
        settleLetterPage = function () {
            if (!scroller.clientHeight) return;
            scroller.scrollTop = letterReading.at;
            aimAtPicked();
            mark();
        };
        return { node: node };
    }

    // ── 两页之间 ───────────────────────────────────────────────────

    // 两页里会滚的框（星团清单、窗口窄时的星图那一页、手账）：整块重画以后是新的，要放回读到的地方。
    // 框还藏着的时候（页签没露着，或者露着的是另一页）量不到东西、也滚不动，落定什么都不做，读到的地方原样存着；
    // 所以每一个「露出来」的时机都落定一次：整块重画完、翻到另一页、切回「我们的印记」。
    function settleImprintPages() {
        settleClusterList();
        settleMapPage();
        settleLetterPage();
    }

    // 面板里跟着某一块的大小走的事（卡面多高、小切换多宽）：观察器记在模块里，面板重画以前统一断开。
    function watchImprintSize(node, onResize) {
        if (typeof ResizeObserver !== 'function') return;
        const observer = new ResizeObserver(onResize);
        observer.observe(node);
        imprintSizeObservers.push(observer);
    }

    // 面板要清空重画了：指着旧那一份的东西先放手（观察器断开，落定、连线换回空的），不连着摘下来的那棵树。
    // 星图自己的观察器由它的卸载函数断开。
    function releaseImprintPanel() {
        imprintSizeObservers.forEach(function (observer) { observer.disconnect(); });
        imprintSizeObservers = [];
        settleClusterList = function () {};
        settleMapPage = function () {};
        settleLetterPage = function () {};
        redrawStarLink = function () {};
    }

    // 一打开落在哪一页：面板上的 data-imprint-entry（auto、map、letter）。auto：星图就绪落在星图那一页；
    // 记忆还不到能排星图的数落在信那一页；星图没取回来落在星图那一页（那里有出错的话和「重试」）。
    // 星图还没取到时先不定，取到了再说；人自己翻过页以后就照他的。
    function resolveImprintPage(panel) {
        if (imprintPage) return imprintPage;
        const entry = panel.getAttribute('data-imprint-entry') || 'auto';
        if (entry === 'map' || entry === 'letter') {
            imprintPage = entry;
        } else if (starMapData) {
            imprintPage = starMapData.ready ? 'map' : 'letter';
        }
        return imprintPage || 'map';
    }

    // 面板左上角的小切换：两个词「星图」「手账」，当前那一页标出来，点另一个整页互换。
    // 它在两页的外面，两页上在同一个位置，换页时自己不动。它不是页签（上面那一条里的才是）：一组普通的按钮，
    // 当前那一个带 aria-current="page"；左右方向键在两个词之间挪焦点。
    function renderImprintSwitch() {
        const nav = el('nav', {
            className: 'imprint-switch',
            'aria-label': tr('memory.imprintSwitchLabel', '这一页签的两页'),
        });
        [
            ['map', tr('memory.imprintSwitchMap', '星图')],
            ['letter', tr('memory.imprintSwitchJournal', '手账')],
        ].forEach(function (item) {
            nav.appendChild(el('button', {
                type: 'button',
                className: 'imprint-switch-item',
                'data-imprint-go': item[0],
                onClick: function () { setImprintPage(item[0], true); },
            }, [
                el('i', { className: 'nk-star', 'aria-hidden': 'true' }),
                // data-text：样式表照它留出加粗以后的宽度，标出当前页时两个词都不挪
                el('span', { className: 'imprint-switch-word', 'data-text': item[1], textContent: item[1] }),
            ]));
        });
        nav.addEventListener('keydown', function (ev) {
            if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
            const items = Array.from(nav.children);
            const at = items.indexOf(document.activeElement);
            if (at < 0) return;
            ev.preventDefault();
            items[(at + (ev.key === 'ArrowRight' ? 1 : items.length - 1)) % items.length].focus({ preventScroll: true });
        });
        return nav;
    }

    // 小切换上代表某一页的那个词。
    function imprintSwitchItem(panel, page) {
        return panel.querySelector(':scope > .imprint-switch > [data-imprint-go="' + page + '"]');
    }

    // 小切换上标出现在是哪一页。
    function markImprintSwitch(panel, page) {
        ['map', 'letter'].forEach(function (name) {
            const item = imprintSwitchItem(panel, name);
            if (!item) return;
            if (name === page) item.setAttribute('aria-current', 'page');
            else item.removeAttribute('aria-current');
        });
    }

    // 键盘只走得进要去的那一页：前一页开始淡出就已经走不进去了（它一藏，走进去的焦点就没处落）。
    function keepKeyboardOnPage(panel, page) {
        panel.querySelectorAll(':scope > .imprint-page').forEach(function (node) {
            node.inert = node.getAttribute('data-imprint-page-name') !== page;
        });
    }

    // 换页。整页换整页只动不透明度：前一页先退，退完后一页再进，中间不重叠；减少动效时直接换。
    // 小切换上的标记马上跟过去；moveFocus：焦点留在小切换上这一页的那个词上（就是被点的那一个）。
    function setImprintPage(page, moveFocus) {
        const panel = document.getElementById('memory-panel-imprint');
        if (!panel || (page !== 'map' && page !== 'letter')) return;
        imprintPage = page;
        markImprintSwitch(panel, page);
        const word = moveFocus ? imprintSwitchItem(panel, page) : null;
        if (word) word.focus({ preventScroll: true });
        keepKeyboardOnPage(panel, page);
        const show = function (fadeIn) {
            panel.classList.remove('is-turning');
            panel.setAttribute('data-imprint-page', page);
            settleImprintPages();
            if (fadeIn) {
                // 后一页从看不见开始进：先不带过渡地放到 0，量一下让它落定，再放开。
                panel.classList.add('is-arriving');
                void panel.offsetWidth;
                panel.classList.remove('is-arriving');
            }
        };
        window.clearTimeout(setImprintPage.timer);
        if (panel.getAttribute('data-imprint-page') === page
            || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
            show(false);
            return;
        }
        panel.classList.add('is-turning');
        const leaving = panel.querySelector('.imprint-page:not([hidden])');
        const wait = leaving ? parseFloat(window.getComputedStyle(leaving).transitionDuration) * 1000 : 0;
        setImprintPage.timer = window.setTimeout(function () { show(true); }, wait || 0);
    }

    // 「我们的印记」是两页：星图那一页（对开）和她写给你的话那一页。两页都画出来，
    // 面板上的 data-imprint-page 决定露哪一页；整块重画以后停在原来那一页。两页外面、面板左上角是小切换。
    function paintImprintPanel(panel) {
        let starMapView = null;
        if (typeof unmountStarMap === 'function') {
            starMapView = unmountStarMap();
            unmountStarMap = null;
        }
        // 重画以前焦点在面板里的什么上（不在面板里就不管）：重画以后放回去。
        // 小切换的词、有 id 的按钮认原来那一个；清单里的认现在选中的那一行；别的、或者原来那个没有了点不了了，给小切换上这一页的词。
        const active = document.activeElement;
        const hadFocus = Boolean(active && active !== panel && panel.contains(active));
        const focusedWord = hadFocus ? active.getAttribute('data-imprint-go') : null;
        const focusedId = hadFocus ? active.id : '';
        clusterPageView.refocus = hadFocus && Boolean(active.closest('.cluster-page-body'));
        window.clearTimeout(setImprintPage.timer);
        panel.classList.remove('is-turning');
        releaseImprintPanel();
        panel.textContent = '';
        panel.appendChild(el('div', { id: 'memory-imprint-toast-slot' }));
        renderActiveToastIntoHost();

        if (!activeCharacter) {
            panel.appendChild(renderStageNote(
                'empty',
                tr('memory.selectCharacterPrompt', '请先在左侧选择一位角色')
            ));
            return;
        }
        if (overviewError) {
            panel.appendChild(renderStageNote('error', overviewError, nkButton('secondary', tr('memory.retry', '重试'), {
                size: 'sm',
                onClick: function () {
                    overviewError = '';
                    renderImprintPanel();
                    renderProfilePanel();
                    fetchOverview(activeCharacter);
                },
            })));
            return;
        }
        if (!overviewData || !overviewData.imprint) {
            panel.appendChild(renderStageNote('loading', tr('memory.loading', '加载中...')));
            return;
        }

        const imprint = overviewData.imprint;
        const pendingCount = Number((imprint.stats || {}).pending_attention_count || 0);
        const spread = buildImprintSpread(starMapView, pendingCount);
        const letter = buildLetterPage(imprint, pendingCount);
        const page = resolveImprintPage(panel);
        const pages = renderImprintSwitch();
        const mapPage = el('div', { className: 'imprint-page imprint-page-map', 'data-imprint-page-name': 'map' }, [spread.node]);
        panel.setAttribute('data-imprint-page', page);
        panel.appendChild(pages);
        panel.appendChild(mapPage);
        panel.appendChild(letter.node);
        markImprintSwitch(panel, page);
        keepKeyboardOnPage(panel, page);
        // 小切换现在多宽告诉样式表：窗口窄的时候第二页的页内导航和它排在同一行，照这个数给它让出位置。
        watchImprintSize(pages, function () {
            panel.style.setProperty('--imprint-switch-width', pages.offsetWidth + 'px');
        });
        // 窗口窄的时候星图那一页自己上下滚，小切换留在面板左上角不动：滚上去的内容到它那一截先淡掉
        // （滚了多少淡多少，到小切换的下沿为止），不和那两个词叠在一起。
        const readMapPage = function () {
            mapReadingAt = mapPage.scrollTop;
            const reach = pages.offsetTop + pages.offsetHeight;
            mapPage.style.setProperty('--imprint-map-veil', Math.min(mapPage.scrollTop, reach) + 'px');
        };
        mapPage.addEventListener('scroll', readMapPage, { passive: true });
        settleMapPage = function () {
            if (!mapPage.clientHeight) return;
            mapPage.scrollTop = mapReadingAt;
            readMapPage();
        };
        spread.mountInto();
        settleImprintPages();
        clusterPageView.refocus = false;
        if (hadFocus && focusedId && !panel.contains(document.activeElement)) {
            const same = document.getElementById(focusedId);
            if (same) same.focus({ preventScroll: true });
        }
        if (hadFocus && !panel.contains(document.activeElement)) {
            imprintSwitchItem(panel, focusedWord || page).focus({ preventScroll: true });
        }
    }

    function renderImprintPanel() {
        const panel = document.getElementById('memory-panel-imprint');
        if (!panel) return;
        paintImprintPanel(panel);
        syncManageExtra();
    }

    // ── Tab 2: Profile / Correction & 6-Axis Technical Health ────────

    function resolveOptimisticTone(score, rawStatus) {
        const s = Number(score == null ? 100 : score);
        if (rawStatus === 'bad' || s < 65) return 'care';
        if (s >= 88 && rawStatus !== 'bad') return 'great';
        if (s >= 75) return 'good';
        return 'care';
    }

    function renderHealthDiagnostics(health) {
        if (!health) return null;
        const advMode = isAdvancedDiagnosticsEnabled();
        const expanded = healthExpanded;
        const overallStatus = health.overall_status || 'good';
        const overallTone = resolveOptimisticTone(health.overall_score, overallStatus);

        const statusText = tr(
            'memory.healthStatus_' + overallStatus,
            overallStatus === 'bad'
                ? '基础稳固，几处细节待整理'
                : (overallStatus === 'warn' ? '整体很棒，稍作梳理更贴合你' : '记忆井井有条')
        );
        const encourageText = tr(
            'memory.healthEncourage_' + overallStatus,
            overallStatus === 'bad'
                ? '大部分记忆都在稳定工作，顺手整理一下标出的条目就能很快恢复最佳状态。'
                : (overallStatus === 'warn'
                    ? '记忆库状态非常稳健！只有几处小细节可以顺手确认，整体已经很懂你啦。'
                    : '每一份被留下的回忆都清晰稳固，继续轻松聊天、留下更多印记吧。')
        );

        const bar = el('button', {
            type: 'button',
            className: 'memory-health-summary-bar',
            'aria-expanded': expanded ? 'true' : 'false',
            onClick: function () {
                healthExpanded = !expanded;
                renderProfilePanel();
            },
        }, [
            el('span', { className: 'memory-health-summary-left' }, [
                el('span', { className: 'memory-health-dot is-' + overallTone }),
                el('span', {
                    textContent: tr('memory.healthBarTitle', '多维度健康诊断 · {{status}} ({{score}}/100)', {
                        status: statusText,
                        score: health.overall_score,
                    }),
                }),
            ]),
            el('span', {
                className: 'memory-health-toggle-hint',
                textContent: expanded
                    ? tr('memory.collapseDiagnostics', '收起诊断')
                    : tr('memory.expandDiagnostics', '展开技术诊断'),
            }),
        ]);

        const body = el('div', { className: 'memory-health-body', hidden: !expanded });
        if (expanded) {
            body.appendChild(el('div', { className: 'memory-health-overview' }, [
                el('div', { className: 'memory-health-overall' }, [
                    el('strong', { textContent: String(health.overall_score) }),
                    el('span', { className: 'memory-health-score-total', textContent: '/100' }),
                ]),
                el('p', { className: 'memory-health-encourage-note', textContent: encourageText }),
                el('meter', {
                    className: 'memory-health-meter',
                    min: 0,
                    max: 100,
                    value: health.overall_score,
                    'aria-hidden': 'true',
                }),
            ]));

            const grid = el('div', { className: 'memory-health-grid' });
            (health.dimensions || []).forEach(function (dim) {
                const dimTone = resolveOptimisticTone(dim.score, dim.status);
                const metricsLines = [];
                const m = dim.metrics || {};
                if (dim.key === 'consistency') {
                    metricsLines.push(tr('memory.diagConsistencyMetrics', '待确认的冲突 {{c}} · 可信度偏低 {{n}} · 持续低分 {{s}}', {
                        c: m.pending_corrections || 0,
                        n: m.negative_evidence || 0,
                        s: m.sub_zero_entries || 0,
                    }));
                } else if (dim.key === 'redundancy') {
                    metricsLines.push(tr('memory.diagRedundancyMetrics', '可能重复 {{n}} 对', {
                        n: m.near_duplicate_pairs || 0,
                    }));
                } else if (dim.key === 'embedding') {
                    metricsLines.push(tr('memory.diagEmbeddingMetrics', '已生成搜索数据 {{e}}/{{t}} ({{p}}%) · 待更新 {{s}} · 有异常 {{c}}', {
                        e: m.embedded || 0,
                        t: m.total || 0,
                        p: m.coverage_pct != null ? m.coverage_pct : 100,
                        s: m.stale || 0,
                        c: m.corrupt || 0,
                    }));
                } else if (dim.key === 'structure') {
                    metricsLines.push(tr('memory.diagStructureMetrics', '编号重复 {{dup}} · 原记录找不到 {{d4}} · 猜想缺少来源 {{d1}}', {
                        dup: m.duplicate_ids || 0,
                        d4: m.dangling_fact_refs || 0,
                        d1: m.sourceless_reflections || 0,
                    }));
                } else if (dim.key === 'pipeline') {
                    metricsLines.push(tr('memory.diagPipelineMetrics', '待整理的记录 {{u}} · 久未处理的猜想 {{st}} · 近 30 天转为长期记忆 {{p}}', {
                        u: m.unabsorbed_facts || 0,
                        st: m.stalled_pending_reflections || 0,
                        p: m.promoted_30d || 0,
                    }));
                } else if (dim.key === 'freshness') {
                    metricsLines.push(tr('memory.diagFreshnessMetrics', '近 30 天新增 {{a}} · 暂不提起 {{sup}} · 避开的话题 {{dir}}', {
                        a: m.recent_30d_activity || 0,
                        sup: m.suppressed_entries || 0,
                        dir: m.active_directives || 0,
                    }));
                }

                const findingsList = el('ul', { className: 'memory-health-findings' });
                (dim.findings || []).forEach(function (f) {
                    const text = tr('memory.finding_' + f.code, f.code, { count: f.count });
                    findingsList.appendChild(el('li', {
                        className: 'memory-health-finding is-' + f.severity,
                        textContent: advMode ? '[' + f.code + '] ' + text : text,
                    }));
                });

                grid.appendChild(el('div', { className: 'memory-health-card' }, [
                    el('div', { className: 'memory-health-card-head' }, [
                        el('span', { textContent: tr('memory.healthDim_' + dim.key, dim.key) }),
                        el('span', {
                            className: 'memory-health-score is-' + dimTone,
                            textContent: String(dim.score),
                        }),
                    ]),
                    el('div', { className: 'memory-health-metrics', textContent: metricsLines.join(' ') }),
                    (dim.findings && dim.findings.length) ? findingsList : null,
                ]));
            });
            body.appendChild(grid);

            const funnel = health.funnel_30d || {};
            const exportBtn = el('button', {
                type: 'button',
                className: 'memory-pill-btn is-sm',
                textContent: tr('memory.exportDiagnosticsJson', '导出诊断报告 (JSON)'),
                onClick: function () {
                    const report = {
                        character_name: activeCharacter,
                        generated_at: overviewData && overviewData.generated_at,
                        stats: overviewData && overviewData.imprint && overviewData.imprint.stats,
                        health: health,
                    };
                    const blob = new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' });
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement('a');
                    a.href = url;
                    a.download = 'neko-memory-diagnostics-' + activeCharacter + '.json';
                    document.body.appendChild(a);
                    a.click();
                    a.remove();
                    URL.revokeObjectURL(url);
                },
            });

            body.appendChild(el('div', { className: 'memory-health-funnel-row' }, [
                el('span', {
                    textContent: tr(
                        'memory.funnelSummary30d',
                        '近 30 天 · 新记下 {{f}} 条 · 形成猜想 {{s}} 条 · 确认 {{c}} 条 · 转为长期记忆 {{p}} 条 · 排除 {{d}} 条',
                        {
                            f: funnel.facts_added || 0,
                            s: funnel.reflections_synthesized || 0,
                            c: funnel.reflections_confirmed || 0,
                            p: funnel.reflections_promoted || 0,
                            d: funnel.reflections_denied || 0,
                        }
                    ),
                }),
                exportBtn,
            ]));

            // Developer Mode deep inspection tools (strictly unlocked when toggle is ON)
            if (advMode) {
                const devBox = el('div', { className: 'memory-dev-tools-box', id: 'memory-dev-tools-box' });
                devBox.appendChild(el('div', { className: 'memory-dev-tools-head' }, [
                    el('div', { className: 'memory-dev-tools-title-wrap' }, [
                        el('span', { className: 'memory-mini-badge is-accent', textContent: tr('memory.devModeBadge', '开发者模式') }),
                        el('span', { className: 'memory-dev-tools-title', textContent: tr('memory.devToolsTitle', '高级因果分析与深度巡检') }),
                    ]),
                    el('div', { className: 'memory-dev-tools-actions' }, [
                        el('button', {
                            type: 'button',
                            id: 'memory-export-diagnostics-btn',
                            className: 'memory-pill-btn is-sm',
                            disabled: exportingMode === 'diagnostics',
                            textContent: exportingMode === 'diagnostics'
                                ? tr('memory.exportingZip', '打包中...')
                                : tr('memory.exportDiagnosticsZip', '导出脱敏诊断包 (ZIP)'),
                            onClick: function () { handleExportZip('diagnostics'); },
                        }),
                        el('button', {
                            type: 'button',
                            id: 'memory-deep-conflict-btn',
                            className: 'memory-pill-btn is-sm',
                            disabled: deepConflictsLoading,
                            textContent: deepConflictsLoading
                                ? tr('memory.deepConflictRunning', '正在深度核查...')
                                : tr('memory.deepConflictRunBtn', '深度矛盾核查 (LLM)'),
                            onClick: handleRunDeepConflictCheck,
                        }),
                        el('button', {
                            type: 'button',
                            id: 'memory-dag-toggle-btn',
                            className: 'memory-pill-btn is-sm is-primary',
                            textContent: dagExpanded
                                ? tr('memory.dagCollapseBtn', '收起 5 泳道因果图')
                                : tr('memory.dagExpandBtn', '展开 5 泳道因果图 (DAG)'),
                            onClick: handleToggleDag,
                        }),
                    ]),
                ]));

                // Deep conflict results (if run)
                if (deepConflictsData && deepConflictsData.character_name === activeCharacter) {
                    const summary = deepConflictsData.summary || {};
                    const findings = deepConflictsData.findings || [];
                    const dcWrap = el('div', { className: 'memory-deep-conflict-panel', id: 'memory-deep-conflict-results' }, [
                        el('div', { className: 'memory-deep-conflict-summary' }, [
                            el('span', {
                                textContent: tr(
                                    'memory.deepConflictSummary',
                                    '核查 {{total}} 组：潜在矛盾 {{c}} · 高度重复 {{d}} · 互补 {{m}} · 无关 {{u}}',
                                    {
                                        total: deepConflictsData.checked_pairs || 0,
                                        c: summary.contradiction || 0,
                                        d: summary.duplicate || 0,
                                        m: summary.complementary || 0,
                                        u: summary.unrelated || 0,
                                    }
                                ),
                            }),
                        ]),
                    ]);
                    if (!findings.length) {
                        dcWrap.appendChild(el('div', {
                            className: 'imprint-note-meta',
                            textContent: tr('memory.deepConflictClean', '未发现需要重点复核的高相似冲突对，当前记忆一致性良好。'),
                        }));
                    } else {
                        findings.forEach(function (f) {
                            const vTone = f.verdict === 'contradiction'
                                ? 'is-warn'
                                : (f.verdict === 'duplicate' ? 'is-accent' : '');
                            dcWrap.appendChild(el('div', { className: 'memory-deep-conflict-card' }, [
                                el('div', { className: 'memory-entry-badges' }, [
                                    el('span', {
                                        className: 'memory-mini-badge ' + vTone,
                                        textContent: tr('memory.verdict_' + f.verdict, f.verdict),
                                    }),
                                    el('span', {
                                        className: 'memory-mini-badge',
                                        textContent: Math.round((f.similarity || 0) * 100) + '%',
                                    }),
                                ]),
                                el('div', { className: 'memory-compare-grid' }, [
                                    el('div', { className: 'memory-compare-side' }, [
                                        el('span', { className: 'memory-compare-label', textContent: 'A · ' + (f.left && f.left.kind || '') }),
                                        el('span', { className: 'memory-compare-text', textContent: (f.left && f.left.text) || '' }),
                                    ]),
                                    el('div', { className: 'memory-compare-side' }, [
                                        el('span', { className: 'memory-compare-label', textContent: 'B · ' + (f.right && f.right.kind || '') }),
                                        el('span', { className: 'memory-compare-text', textContent: (f.right && f.right.text) || '' }),
                                    ]),
                                ]),
                                f.reason
                                    ? el('div', { className: 'memory-deep-conflict-reason', textContent: f.reason + (f.suggestion ? ' · ' + f.suggestion : '') })
                                    : null,
                            ]));
                        });
                    }
                    devBox.appendChild(dcWrap);
                }

                // 5-Lane Causal DAG host
                if (dagExpanded) {
                    const dagHost = el('div', { className: 'memory-dag-host', id: 'memory-dag-host' });
                    if (dagLoading) {
                        dagHost.appendChild(el('div', {
                            className: 'memory-empty-state',
                            textContent: tr('memory.loading', '加载中...'),
                        }));
                    } else if (dagData && window.nekoMemoryDag && typeof window.nekoMemoryDag.mount === 'function') {
                        window.nekoMemoryDag.mount(dagHost, dagData, {
                            onTrace: function (item) { openLineageDrawer(item); },
                        });
                    }
                    devBox.appendChild(dagHost);
                }

                body.appendChild(devBox);
            }
        }

        return el('section', { className: 'memory-health-shell' }, [bar, body]);
    }

    function renderPendingAttentionBox(memories) {
        const corrections = memories.pending_corrections || [];
        const reflections = memories.pending_reflections || [];
        const duplicates = memories.near_duplicates || [];
        const counts = [
            { count: corrections.length, label: tr('memory.badgeContradiction', '发现矛盾记忆') },
            { count: reflections.length, label: tr('memory.badgeGuess', 'TA 的近期猜想') },
            { count: duplicates.length, label: tr('memory.badgeDuplicate', '高度相似记忆') },
        ].filter(function (type) { return type.count > 0; });
        if (!counts.length) {
            return null;
        }

        const box = el('section', { className: 'memory-attention-box', 'aria-labelledby': 'memory-attention-title' }, [
            el('div', { className: 'memory-attention-header' }, [
                el('h4', {
                    id: 'memory-attention-title',
                    className: 'imprint-section-title',
                    tabindex: -1,
                    textContent: tr('memory.attentionSectionTitle', '帮 TA 确认一下'),
                }),
                el('p', { className: 'imprint-section-sub memory-attention-summary' }, [
                    el('span', {
                        textContent: tr('memory.attentionSummary', '共 {{count}} 条等你看一眼', {
                            count: corrections.length + reflections.length + duplicates.length,
                        }),
                    }),
                ].concat(counts.map(function (type) {
                    return el('span', { textContent: type.label + ' ' + type.count });
                }))),
            ]),
        ]);

        // 1. Contradiction resolution cards
        const cardChar = activeCharacter;
        corrections.forEach(function (c) {
            const mergeInput = el('textarea', {
                className: 'memory-inline-textarea',
                placeholder: tr('memory.mergeTextPlaceholder', '也可以直接修改成你想让 TA 记住的话...'),
            });
            mergeInput.value = c.new_text || c.old_text || '';
            const baseCorrPayload = {
                character_name: cardChar,
                correction_index: c.index,
                correction_id: c.correction_id || null,
                expected_old_text: c.old_text || '',
                expected_new_text: c.new_text || '',
                expected_entity: c.entity || 'master',
                expected_scope: c.scope || '',
                expected_queued_at: c.queued_at || '',
            };

            box.appendChild(el('div', { className: 'memory-attention-item' }, [
                el('div', { className: 'memory-entry-badges' }, [
                    el('span', { className: 'memory-mini-badge is-warn', textContent: tr('memory.badgeContradiction', '发现矛盾记忆') }),
                ]),
                el('div', { className: 'memory-compare-grid' }, [
                    el('div', { className: 'memory-compare-side' }, [
                        el('span', { className: 'memory-compare-label', textContent: tr('memory.oldImpression', '之前的印象') }),
                        el('span', { className: 'memory-compare-text', textContent: c.old_text }),
                    ]),
                    el('div', { className: 'memory-compare-side' }, [
                        el('span', { className: 'memory-compare-label', textContent: tr('memory.newDiscovery', '后来的新发现') }),
                        el('span', { className: 'memory-compare-text', textContent: c.new_text }),
                    ]),
                ]),
                mergeInput,
                el('div', { className: 'memory-card-actions' }, [
                    el('button', {
                        type: 'button',
                        className: 'memory-pill-btn is-primary is-sm',
                        textContent: tr('memory.actionKeepNew', '按新的更新'),
                        onClick: function () {
                            postMutation('/api/memory/correction/resolve', Object.assign({}, baseCorrPayload, {
                                action: 'keep_new',
                                merged_text: mergeInput.value.trim() || c.new_text,
                            }), tr('memory.correctionResolvedToast', '已更新记忆'));
                        },
                    }),
                    el('button', {
                        type: 'button',
                        className: 'memory-pill-btn is-sm',
                        textContent: tr('memory.actionKeepOld', '保留原来的'),
                        onClick: function () {
                            postMutation('/api/memory/correction/resolve', Object.assign({}, baseCorrPayload, {
                                action: 'keep_old',
                            }), tr('memory.correctionKeptOldToast', '已保留原印象'));
                        },
                    }),
                    el('button', {
                        type: 'button',
                        className: 'memory-pill-btn is-sm',
                        textContent: tr('memory.actionMerge', '按编辑框合并'),
                        onClick: function () {
                            postMutation('/api/memory/correction/resolve', Object.assign({}, baseCorrPayload, {
                                action: 'merge',
                                merged_text: mergeInput.value.trim(),
                            }), tr('memory.correctionResolvedToast', '已更新记忆'));
                        },
                    }),
                ]),
            ]));
        });

        // 2. Pending reflection guesses
        reflections.forEach(function (r) {
            const editBox = el('textarea', { className: 'memory-inline-textarea', hidden: true });
            editBox.value = r.text || '';
            const saveEditBtn = el('button', {
                type: 'button',
                className: 'memory-pill-btn is-primary is-sm',
                hidden: true,
                textContent: tr('memory.saveAndConfirm', '保存并确认'),
                onClick: function () {
                    postMutation('/api/memory/reflection/review', {
                        character_name: activeCharacter,
                        reflection_id: r.id,
                        decision: 'confirm',
                        edited_text: editBox.value.trim(),
                    }, tr('memory.reflectionConfirmedToast', '已确认这条印象'));
                },
            });

            box.appendChild(el('div', { className: 'memory-attention-item' }, [
                el('div', { className: 'memory-entry-badges' }, [
                    el('span', { className: 'memory-mini-badge is-accent', textContent: tr('memory.badgeGuess', 'TA 的近期猜想') }),
                ]),
                el('p', { className: 'memory-entry-text', textContent: r.text }),
                editBox,
                el('div', { className: 'memory-card-actions' }, [
                    el('button', {
                        type: 'button',
                        className: 'memory-pill-btn is-primary is-sm',
                        textContent: tr('memory.actionConfirmGuess', '确实如此'),
                        onClick: function () {
                            postMutation('/api/memory/reflection/review', {
                                character_name: activeCharacter,
                                reflection_id: r.id,
                                decision: 'confirm',
                            }, tr('memory.reflectionConfirmedToast', '已确认这条印象'));
                        },
                    }),
                    el('button', {
                        type: 'button',
                        className: 'memory-pill-btn is-sm',
                        textContent: tr('memory.actionEditGuess', '不太对，改一下'),
                        onClick: function () {
                            editBox.hidden = false;
                            saveEditBtn.hidden = false;
                            editBox.focus();
                        },
                    }),
                    saveEditBtn,
                    el('button', {
                        type: 'button',
                        className: 'memory-pill-btn is-danger is-sm',
                        textContent: tr('memory.actionForget', '忘掉这个'),
                        onClick: function () {
                            postMutation('/api/memory/reflection/review', {
                                character_name: activeCharacter,
                                reflection_id: r.id,
                                decision: 'forget',
                            }, tr('memory.forgottenToast', '已遗忘该条记忆'));
                        },
                    }),
                ]),
            ]));
        });

        // 3. Near duplicates merge suggestions
        duplicates.slice(0, 5).forEach(function (dup) {
            const mergedInput = el('textarea', { className: 'memory-inline-textarea' });
            mergedInput.value = dup.a_text.length >= dup.b_text.length ? dup.a_text : dup.b_text;
            box.appendChild(el('div', { className: 'memory-attention-item' }, [
                el('div', { className: 'memory-entry-badges' }, [
                    el('span', { className: 'memory-mini-badge', textContent: tr('memory.badgeDuplicate', '高度相似记忆') }),
                ]),
                el('div', { className: 'memory-compare-grid' }, [
                    el('div', { className: 'memory-compare-side' }, [
                        el('span', { className: 'memory-compare-label', textContent: 'A' }),
                        el('span', { className: 'memory-compare-text', textContent: dup.a_text }),
                    ]),
                    el('div', { className: 'memory-compare-side' }, [
                        el('span', { className: 'memory-compare-label', textContent: 'B' }),
                        el('span', { className: 'memory-compare-text', textContent: dup.b_text }),
                    ]),
                ]),
                mergedInput,
                el('div', { className: 'memory-card-actions' }, [
                    el('button', {
                        type: 'button',
                        className: 'memory-pill-btn is-primary is-sm',
                        textContent: tr('memory.actionMergeDuplicate', '合并为一条'),
                        onClick: function () {
                            postMutation('/api/memory/duplicate/merge', {
                                character_name: activeCharacter,
                                kind: dup.kind,
                                entity: dup.entity,
                                keep_id: dup.a_id,
                                drop_id: dup.b_id,
                                merged_text: mergedInput.value.trim(),
                            }, tr('memory.mergedDuplicateToast', '已合并相似记忆'));
                        },
                    }),
                ]),
            ]));
        });

        return box;
    }

    // 次要操作收进一个小菜单。浮层画在最顶层，不会被滚动区裁掉；不支持的浏览器退回就地展开。
    function renderMoreActions(buttons, disabled) {
        const label = tr('memory.entryMoreActions', '更多操作');
        const menu = el('div', { className: 'memory-more-menu', popover: 'auto' }, buttons);
        if (typeof menu.hidePopover !== 'function' || !CSS.supports('position-area', 'bottom span-left')) {
            menu.removeAttribute('popover');
            buttons.forEach(function (button) { button.disabled = Boolean(disabled); });
            return el('details', { className: 'memory-more' }, [
                el('summary', { className: 'memory-pill-btn is-sm', textContent: label }),
                menu,
            ]);
        }
        const trigger = el('button', {
            type: 'button',
            className: 'memory-pill-btn is-sm',
            'aria-haspopup': 'true',
            disabled: disabled,
            textContent: label,
        });
        trigger.popoverTargetElement = menu;
        // 捕获阶段先收起菜单，按钮自己的处理才能放心重绘这一行。
        menu.addEventListener('click', function (event) {
            if (!event.target.closest('button')) return;
            menu.hidePopover();
            trigger.focus({ preventScroll: true });
        }, true);
        return el('div', { className: 'memory-more' }, [trigger, menu]);
    }

    function renderMemoryCard(item) {
        const isProtected = Boolean(item.protected);
        const isArchived = Boolean(item.archived);
        const isPermRetired = Boolean(item.permanent_suppression);
        const isReadOnly = isProtected || isArchived;
        const card = el('article', {
            className: 'memory-entry-card'
                + (item.user_pinned ? ' is-pinned' : '')
                + ((item.suppress || isPermRetired) ? ' is-suppressed' : ''),
        });

        const badges = el('div', { className: 'memory-entry-badges' });
        if (item.user_pinned) {
            badges.appendChild(el('span', { className: 'memory-mini-badge is-accent', textContent: tr('memory.badgePinned', '已牢记') }));
        }
        if (isPermRetired) {
            badges.appendChild(el('span', { className: 'memory-mini-badge is-warn', textContent: tr('memory.badgePermanentlyRetired', '已自动退役') }));
        } else if (item.suppress) {
            badges.appendChild(el('span', { className: 'memory-mini-badge is-warn', textContent: tr('memory.badgeSuppressed', '暂不提起') }));
        }
        if (isArchived) {
            badges.appendChild(el('span', { className: 'memory-mini-badge', textContent: tr('memory.badgeArchived', '已归档') }));
        } else if (isProtected) {
            badges.appendChild(el('span', { className: 'memory-mini-badge', textContent: tr('memory.badgeCardProtected', '角色初始设定') }));
        }
        const strength = Number(item.strength || 1);
        if (!isReadOnly) {
            badges.appendChild(el('span', {
                className: 'memory-mini-badge',
                textContent: '★'.repeat(Math.max(1, Math.min(3, strength))),
                title: tr('memory.strengthHint', '记忆深刻度'),
            }));
        }

        card.appendChild(el('div', { className: 'memory-entry-head' }, [
            badges,
            item.created_at
                ? el('span', { className: 'imprint-note-meta', textContent: formatShortDate(item.created_at) })
                : null,
        ]));

        const textEl = el('p', { className: 'memory-entry-text', textContent: item.text });
        card.appendChild(textEl);

        if (isPermRetired) {
            card.appendChild(el('div', {
                className: 'imprint-note-meta',
                textContent: tr('memory.permanentlyRetiredNote', '该条印象已由自动整理退役，不会再被提起。'),
            }));
        }

        if (!isReadOnly && item.id) {
            const editArea = el('textarea', { className: 'memory-inline-textarea', hidden: true });
            editArea.value = item.text || '';
            const saveBtn = el('button', {
                type: 'button',
                className: 'memory-pill-btn is-primary is-sm',
                hidden: true,
                textContent: tr('memory.save', '保存'),
                onClick: async function () {
                    const nextText = editArea.value.trim();
                    if (!nextText) return;
                    const targetChar = activeCharacter;
                    let ok = false;
                    if (item.kind === 'persona') {
                        ok = await postMutation('/api/memory/persona/edit', {
                            character_name: targetChar,
                            entity: item.entity,
                            entry_id: item.id,
                            text: nextText,
                        }, tr('memory.savedToast', '已保存修改'));
                    } else if (item.kind === 'reflection') {
                        ok = await postMutation('/api/memory/reflection/review', {
                            character_name: targetChar,
                            reflection_id: item.id,
                            decision: 'edit',
                            edited_text: nextText,
                        }, tr('memory.savedToast', '已保存修改'));
                    } else {
                        ok = await postMutation('/api/memory/fact/edit', {
                            character_name: targetChar,
                            fact_id: item.id,
                            text: nextText,
                        }, tr('memory.savedToast', '已保存修改'));
                    }
                    if (ok && targetChar === activeCharacter) {
                        checkRelatedMemoriesAfterMutation(item.kind, item.id, item.text || nextText, targetChar, {
                            subject_kind: item.subject_kind || '',
                            subject_id: item.subject_id || '',
                            scope: item.scope || '',
                        });
                    }
                },
            });
            const cancelBtn = el('button', {
                type: 'button',
                className: 'memory-pill-btn is-sm',
                hidden: true,
                textContent: tr('memory.cancelSwitch', '取消'),
                onClick: function () {
                    editArea.hidden = true;
                    saveBtn.hidden = true;
                    cancelBtn.hidden = true;
                    textEl.hidden = false;
                },
            });

            const actions = el('div', { className: 'memory-card-actions' }, isPermRetired ? [] : [
                el('button', {
                    type: 'button',
                    className: 'memory-pill-btn is-sm',
                    textContent: tr('memory.actionEdit', '修改'),
                    onClick: function () {
                        textEl.hidden = true;
                        editArea.hidden = false;
                        saveBtn.hidden = false;
                        cancelBtn.hidden = false;
                        editArea.focus();
                    },
                }),
                saveBtn,
                cancelBtn,
            ]);

            actions.appendChild(el('button', {
                type: 'button',
                className: 'memory-pill-btn is-sm',
                textContent: tr('memory.actionWhyRemember', '为什么这么记？'),
                onClick: function () {
                    openLineageDrawer(item);
                },
            }));

            const moreActions = [];
            if (item.kind === 'persona' && !isPermRetired) {
                moreActions.push(el('button', {
                    type: 'button',
                    className: 'memory-more-item',
                    textContent: item.user_pinned
                        ? tr('memory.actionUnpin', '取消牢记')
                        : tr('memory.actionPin', '牢记'),
                    onClick: function () {
                        postMutation('/api/memory/persona/flags', {
                            character_name: activeCharacter,
                            entity: item.entity,
                            entry_id: item.id,
                            user_pinned: !item.user_pinned,
                        }, item.user_pinned
                            ? tr('memory.unpinnedToast', '已取消牢记')
                            : tr('memory.pinnedToast', '已标记为牢记'));
                    },
                }));
                moreActions.push(el('button', {
                    type: 'button',
                    className: 'memory-more-item',
                    textContent: item.suppress
                        ? tr('memory.actionUnsuppress', '恢复提及')
                        : tr('memory.actionSuppress', '最近别提'),
                    onClick: function () {
                        postMutation('/api/memory/persona/flags', {
                            character_name: activeCharacter,
                            entity: item.entity,
                            entry_id: item.id,
                            suppress: !item.suppress,
                        }, item.suppress
                            ? tr('memory.unsuppressedToast', '已恢复提及')
                            : tr('memory.suppressedToast', '已设为最近别提'));
                    },
                }));
            }
            moreActions.push(el('button', {
                type: 'button',
                className: 'memory-more-item is-danger',
                textContent: tr('memory.actionForget', '遗忘'),
                onClick: async function () {
                    const targetChar = activeCharacter;
                    let ok = false;
                    if (item.kind === 'persona') {
                        ok = await postMutation('/api/memory/persona/archive', {
                            character_name: targetChar,
                            entity: item.entity,
                            entry_id: item.id,
                        }, tr('memory.forgottenToast', '已遗忘该条记忆'));
                    } else if (item.kind === 'reflection') {
                        ok = await postMutation('/api/memory/reflection/review', {
                            character_name: targetChar,
                            reflection_id: item.id,
                            decision: 'forget',
                        }, tr('memory.forgottenToast', '已遗忘该条记忆'));
                    } else {
                        ok = await postMutation('/api/memory/fact/archive', {
                            character_name: targetChar,
                            fact_id: item.id,
                        }, tr('memory.forgottenToast', '已遗忘该条记忆'));
                    }
                    if (ok && targetChar === activeCharacter) {
                        checkRelatedMemoriesAfterMutation(item.kind, item.id, item.text, targetChar, {
                            subject_kind: item.subject_kind || '',
                            subject_id: item.subject_id || '',
                            scope: item.scope || '',
                        });
                    }
                },
            }));
            actions.appendChild(renderMoreActions(moreActions));

            card.appendChild(editArea);
            card.appendChild(actions);

            // Version history rollback
            if (Array.isArray(item.version_history) && item.version_history.length > 0) {
                const histDetails = el('details', {}, [
                    el('summary', {
                        className: 'imprint-note-meta',
                        textContent: tr('memory.viewHistoryVersions', '查看历史版本 ({{count}})', {
                            count: item.version_history.length,
                        }),
                    }),
                ]);
                const histBox = el('div', { className: 'memory-entry-history' });
                item.version_history.slice().reverse().forEach(function (vh) {
                    histBox.appendChild(el('div', { className: 'memory-history-row' }, [
                        el('span', { textContent: vh.text + (vh.replaced_at ? ' (' + formatShortDate(vh.replaced_at) + ')' : '') }),
                        el('button', {
                            type: 'button',
                            className: 'memory-pill-btn is-sm',
                            textContent: tr('memory.actionRestoreVersion', '恢复此版'),
                            onClick: function () {
                                postMutation('/api/memory/persona/restore_version', {
                                    character_name: activeCharacter,
                                    entity: item.entity,
                                    entry_id: item.id,
                                    version_index: vh.index,
                                    expected_text: vh.text || '',
                                    expected_replaced_at: vh.replaced_at || '',
                                }, tr('memory.restoredVersionToast', '已恢复为该历史版本'));
                            },
                        }),
                    ]));
                });
                histDetails.appendChild(histBox);
                card.appendChild(histDetails);
            }
        }

        return card;
    }

    function renderDirectivesSection(memories) {
        const container = el('div', { className: 'memory-cards-list' });
        const input = el('input', {
            type: 'text',
            className: 'memory-search-input',
            placeholder: tr('memory.directivePlaceholder', '输入希望 TA 别再提的话题（2-40字）...'),
            maxlength: '40',
        });

        async function submitDirective() {
            const term = input.value.trim();
            if (term.length < 2) {
                showToast(tr('memory.directiveTooShort', '请输入 2 到 40 个字的话题'), true);
                return;
            }
            const ok = await postMutation('/api/memory/directive/add', {
                character_name: activeCharacter,
                term: term,
                language: getUiLanguage(),
            }, tr('memory.directiveAddedToast', '已添加禁提边界'));
            if (ok) {
                input.value = '';
            }
        }

        input.addEventListener('keydown', function (e) {
            if (e.key === 'Enter') {
                e.preventDefault();
                submitDirective();
            }
        });

        container.appendChild(el('div', { className: 'memory-directive-form' }, [
            input,
            el('button', {
                type: 'button',
                className: 'memory-pill-btn is-primary',
                textContent: tr('memory.directiveAddBtn', '添加边界'),
                onClick: submitDirective,
            }),
        ]));

        const directives = memories.directives || [];
        const suppressed = memories.suppressed || [];

        if (!directives.length && !suppressed.length) {
            container.appendChild(el('div', {
                className: 'memory-empty-state',
                textContent: tr('memory.noDirectivesYet', '当前没有禁提话题或暂不提及的记忆。'),
            }));
            return container;
        }

        if (directives.length) {
            const chipList = el('div', { className: 'memory-directive-chip-list' });
            directives.forEach(function (d) {
                chipList.appendChild(el('span', { className: 'memory-directive-chip' }, [
                    el('span', { textContent: d.term }),
                    el('button', {
                        type: 'button',
                        className: 'memory-pill-btn is-sm is-danger',
                        textContent: tr('memory.directiveRemoveBtn', '解除'),
                        onClick: function () {
                            postMutation('/api/memory/directive/remove', {
                                character_name: activeCharacter,
                                term: d.term,
                            }, tr('memory.directiveRemovedToast', '已解除禁提边界'));
                        },
                    }),
                ]));
            });
            container.appendChild(chipList);
        }

        suppressed.forEach(function (item) {
            container.appendChild(renderMemoryCard(item));
        });

        return container;
    }

    // ``reveal`` brings the results into view: the search came from elsewhere on the page.
    async function runSearch(query, reveal) {
        const targetChar = activeCharacter;
        searchQuery = (query || '').trim();
        const reqId = ++searchRequestId;
        searchPending = Boolean(searchQuery && targetChar);
        searchResults = null;
        searchError = '';
        const input = document.getElementById('memory-search-input');
        if (input && reveal) {
            input.value = searchQuery;
            input.focus({ preventScroll: true });
        }
        renderBrowseResults(reveal);
        if (!searchPending) return;
        try {
            const resp = await postJsonWithCsrf(
                '/api/memory/search/' + encodeURIComponent(targetChar),
                { query: searchQuery, top_k: 25 }
            );
            const data = await resp.json();
            if (targetChar !== activeCharacter || reqId !== searchRequestId) return;
            if (!resp.ok || !data.success) {
                searchError = data.error || tr('memory.searchFailed', '搜索失败');
            } else {
                searchResults = data.results || [];
            }
        } catch (err) {
            if (targetChar !== activeCharacter || reqId !== searchRequestId) return;
            searchError = (err && err.message) || tr('memory.searchFailed', '搜索失败');
        }
        searchPending = false;
        renderBrowseResults(reveal);
    }

    function renderRelatedBannerSlot() {
        const slot = el('div', { id: 'memory-related-banner-slot' });
        if (!relatedCheckContext || !Array.isArray(relatedCheckContext.items) || !relatedCheckContext.items.length) {
            return slot;
        }
        const relBanner = el('section', { className: 'memory-related-banner', id: 'memory-related-check-banner' }, [
            el('div', { className: 'memory-related-banner-head' }, [
                el('span', {
                    textContent: tr(
                        'memory.relatedCheckTitle',
                        '发现还有 {{count}} 条相近记忆也提到了相关内容，要不要顺便一起看看？',
                        { count: relatedCheckContext.items.length }
                    ),
                }),
                el('button', {
                    type: 'button',
                    className: 'memory-pill-btn is-sm',
                    textContent: tr('memory.relatedCheckDismiss', '知道了'),
                    onClick: function () {
                        relatedCheckContext = null;
                        updateRelatedBannerSlot();
                    },
                }),
            ]),
        ]);
        const relList = el('div', { className: 'memory-related-list' });
        relatedCheckContext.items.forEach(function (relItem) {
            relList.appendChild(el('div', { className: 'memory-related-row' }, [
                el('span', { className: 'memory-related-text', textContent: relItem.text }),
                el('div', { className: 'memory-card-actions' }, [
                    el('button', {
                        type: 'button',
                        className: 'memory-pill-btn is-sm',
                        textContent: tr('memory.actionWhyRemember', '为什么这么记？'),
                        onClick: function () { openLineageDrawer(relItem); },
                    }),
                    el('button', {
                        type: 'button',
                        className: 'memory-pill-btn is-danger is-sm',
                        textContent: tr('memory.actionForget', '遗忘'),
                        onClick: async function () {
                            const targetChar = activeCharacter;
                            const ep = relItem.kind === 'persona'
                                ? '/api/memory/persona/archive'
                                : (relItem.kind === 'reflection' ? '/api/memory/reflection/review' : '/api/memory/fact/archive');
                            const payload = relItem.kind === 'persona'
                                ? { character_name: targetChar, entity: relItem.entity, entry_id: relItem.id }
                                : (relItem.kind === 'reflection'
                                    ? { character_name: targetChar, reflection_id: relItem.id, decision: 'forget' }
                                    : { character_name: targetChar, fact_id: relItem.id });
                            const ok = await postMutation(ep, payload, tr('memory.forgottenToast', '已遗忘该条记忆'));
                            if (ok && targetChar === activeCharacter && relatedCheckContext) {
                                relatedCheckContext.items = relatedCheckContext.items.filter(function (x) {
                                    return !(x.kind === relItem.kind && x.id === relItem.id);
                                });
                                updateRelatedBannerSlot();
                            }
                        },
                    }),
                ]),
            ]));
        });
        relBanner.appendChild(relList);
        slot.appendChild(relBanner);
        return slot;
    }

    function updateRelatedBannerSlot() {
        const existingSlot = document.getElementById('memory-related-banner-slot');
        if (existingSlot && existingSlot.parentNode) {
            existingSlot.replaceWith(renderRelatedBannerSlot());
        }
    }

    function renderProfilePanel() {
        const panel = document.getElementById('memory-panel-profile');
        if (!panel) return;
        renderCharacterCardPanel();
        renderVaultPanel();
        panel.textContent = '';

        panel.appendChild(el('div', { id: 'memory-profile-toast-slot' }));

        if (!activeCharacter) {
            panel.appendChild(el('div', {
                className: 'memory-empty-state',
                textContent: tr('memory.selectCharacterPrompt', '请先在左侧选择一位角色'),
            }));
            return;
        }
        if (overviewError) {
            panel.appendChild(el('div', { className: 'memory-empty-state' }, [
                el('p', { textContent: overviewError }),
                el('button', {
                    type: 'button',
                    className: 'memory-pill-btn is-sm',
                    textContent: tr('memory.retry', '重试'),
                    onClick: function () {
                        overviewError = '';
                        renderImprintPanel();
                        renderProfilePanel();
                        fetchOverview(activeCharacter);
                    },
                }),
            ]));
            return;
        }
        if (!overviewData || !overviewData.memories) {
            panel.appendChild(el('div', {
                className: 'memory-empty-state',
                textContent: tr('memory.loading', '加载中...'),
            }));
            return;
        }

        const memories = overviewData.memories;
        renderActiveToastIntoHost();

        // 1. Technical 6-Axis Health Diagnostics (collapsible, auto-expanded in Developer Mode)
        const healthNode = renderHealthDiagnostics(overviewData.health);
        if (healthNode) {
            panel.appendChild(healthNode);
        }

        // 1b. Cascade related-memories review banner (shown after an edit or forget)
        panel.appendChild(renderRelatedBannerSlot());

        // 2. Pending Attention Box
        const attentionBox = renderPendingAttentionBox(memories);
        if (attentionBox) {
            panel.appendChild(attentionBox);
        }

        // 3. Category chips, keyword search and the memory cards
        panel.appendChild(renderBrowseSection(memories));
        renderBrowseResults();
    }

    function renderBrowseSection(memories) {
        const groups = memories.groups || {};
        const filterSpecs = [
            { key: 'about_you', label: tr('memory.groupAboutYou', '关于你'), count: (groups.about_you || []).length },
            { key: 'relationship', label: tr('memory.groupRelationship', '我们的关系与回忆'), count: (groups.relationship || []).length },
            { key: 'growth', label: tr('memory.groupGrowth', '因你而成长的 TA'), count: (groups.growth || []).length },
            {
                key: 'directives',
                label: tr('memory.groupDirectives', '禁提边界'),
                count: (memories.directives || []).length + (memories.suppressed || []).length,
            },
        ];

        const chipsRow = el('div', { className: 'memory-filter-chips' });
        filterSpecs.forEach(function (spec) {
            chipsRow.appendChild(el('button', {
                type: 'button',
                className: 'memory-filter-chip',
                'data-memory-filter': spec.key,
                onClick: function () {
                    activeProfileFilter = spec.key;
                    searchInput.value = '';
                    runSearch('');
                },
            }, [
                el('span', { textContent: spec.label }),
                el('span', { className: 'memory-chip-count', textContent: String(spec.count) }),
            ]));
        });

        const searchInput = el('input', {
            id: 'memory-search-input',
            type: 'search',
            className: 'memory-search-input',
            'aria-label': tr('memory.searchFooterLabel', '按关键词查找某段记忆'),
            placeholder: tr('memory.searchPlaceholder', '搜索 TA 记住的关键词（如：咖啡、熬夜、猫）...'),
            onInput: function () {
                if (!searchInput.value && searchQuery) runSearch('');
            },
        });
        searchInput.value = searchQuery;
        const searchForm = el('form', {
            className: 'memory-search-bar',
            role: 'search',
            onSubmit: function (event) {
                event.preventDefault();
                runSearch(searchInput.value);
            },
        }, [
            searchInput,
            el('button', {
                type: 'submit',
                className: 'memory-pill-btn is-primary',
                textContent: tr('memory.searchBtn', '搜索'),
            }),
            el('button', {
                id: 'memory-search-clear',
                type: 'button',
                className: 'memory-pill-btn',
                textContent: tr('memory.clearSearchBtn', '清空'),
                onClick: function () {
                    searchInput.value = '';
                    runSearch('');
                    searchInput.focus({ preventScroll: true });
                },
            }),
        ]);

        return el('section', {
            id: 'memory-browse-section',
            className: 'memory-browse-section',
            'aria-label': tr('memory.browseMemories', '浏览记忆'),
        }, [
            el('div', { className: 'memory-browse-toolbar' }, [chipsRow, searchForm]),
            el('div', { id: 'memory-browse-results', className: 'memory-cards-list' }),
        ]);
    }

    function renderBrowseResults(reveal) {
        const section = document.getElementById('memory-browse-section');
        const results = document.getElementById('memory-browse-results');
        if (!section || !results || !overviewData || !overviewData.memories) return;
        const memories = overviewData.memories;
        const searching = Boolean(searchQuery);
        section.querySelectorAll('.memory-filter-chip').forEach(function (chip) {
            chip.setAttribute('aria-pressed', String(!searching && chip.dataset.memoryFilter === activeProfileFilter));
        });
        document.getElementById('memory-search-clear').hidden = !searching;
        if (results.contains(document.activeElement)) {
            document.getElementById('memory-search-input').focus({ preventScroll: true });
        }
        results.textContent = '';

        function notice(text, role) {
            results.appendChild(el('div', { className: 'memory-empty-state', role: role, textContent: text }));
        }

        if (searchPending) {
            notice(tr('memory.loading', '加载中...'), 'status');
        } else if (searchError) {
            notice(searchError, 'status');
        } else if (searching) {
            const items = searchResults || [];
            results.appendChild(el('h4', {
                className: 'imprint-section-title',
                textContent: tr('memory.searchResultsTitle', '搜索结果 ({{count}})', { count: items.length }),
            }));
            items.forEach(function (item) { results.appendChild(renderMemoryCard(item)); });
            if (!items.length) notice(tr('memory.noSearchResults', '没有找到与该关键词相关的长期记忆。'));
        } else if (activeProfileFilter === 'directives') {
            results.appendChild(renderDirectivesSection(memories));
        } else {
            const items = (memories.groups || {})[activeProfileFilter] || [];
            items.forEach(function (item) { results.appendChild(renderMemoryCard(item)); });
            if (!items.length) {
                notice(tr('memory.emptyGroupPlaceholder', '这一类还没有沉淀长期记忆，多聊聊天就会慢慢积累起来。'));
            }
        }

        // 结果只有一两条时页面不够长，滚不到顶；搜索期间把这一段撑到一屏高。
        const scroller = section.closest('.memory-tab-panel');
        section.style.minHeight = searching ? (scroller.clientHeight - 32) + 'px' : '';
        if (reveal) section.scrollIntoView({ block: 'start' });
    }

    function renderCharacterCardPanel() {
        const host = document.getElementById('memory-character-card-content');
        const items = characterCardItems();
        document.getElementById('memory-character-card-trigger').disabled = !items.length;
        host.textContent = '';
        host.appendChild(el('div', { className: 'memory-cards-list' }, items.map(renderMemoryCard)));
        syncSideWindow();
    }

    function characterCardItems() {
        const ready = activeCharacter && !overviewError && overviewData && overviewData.memories;
        return (ready && overviewData.memories.groups && overviewData.memories.groups.character_card) || [];
    }

    // ── Side window: the vault and the character card, next to every tab ──

    function sideTrigger(view) {
        return document.getElementById('memory-' + view + '-trigger');
    }

    function syncSideWindow() {
        ['vault', 'character-card'].forEach(function (view) {
            sideTrigger(view).setAttribute('aria-expanded', String(sideView === view));
            document.getElementById('memory-' + view + '-content').hidden = sideView !== view;
        });
        document.getElementById('memory-side-panel').hidden = !sideView;
        document.getElementById('memory-side-title').textContent = sideView === 'character-card'
            ? tr('memory.characterCardSection', '角色初始设定（受保护 · {{count}}）', { count: characterCardItems().length })
            : tr('memory.vaultTitle', '记忆保险箱 · 安全点与撤回 ({{count}})', { count: snapshotsList.length });
    }

    function setSideView(view) {
        const closing = sideView;
        const focusInside = document.getElementById('memory-side-panel').contains(document.activeElement);
        sideView = view;
        syncSideWindow();
        renderActiveToastIntoHost();
        // 内容收起来了，里面的焦点交还给打开它的图标。
        if (!view && closing && focusInside) sideTrigger(closing).focus({ preventScroll: true });
    }

    function initSideWindow() {
        // 边窗右上角的关闭：只在边窗开着的时候看得见
        document.getElementById('memory-side-toggle').addEventListener('click', function () {
            setSideView('');
        });
        ['vault', 'character-card'].forEach(function (view) {
            sideTrigger(view).addEventListener('click', function () {
                setSideView(sideView === view ? '' : view);
            });
        });
        document.addEventListener('keydown', function (event) {
            if (event.key !== 'Escape' || !sideView || event.defaultPrevented) return;
            const active = document.activeElement;
            const side = document.getElementById('memory-side');
            if (active !== document.body && !side.contains(active)) return;
            // 上面还盖着别的东西时，Escape 先关那一层。不认识 :popover-open 的浏览器会因为它整串报错，先问一声。
            const openPopover = CSS.supports('selector(:popover-open)') ? ':popover-open, ' : '';
            if (document.body.classList.contains('memory-aux-panel-open') || document.querySelector(
                openPopover + '#memory-lineage-drawer:not([hidden]), #storage-location-overlay:not([hidden]), '
                + '#storage-location-modal:not([hidden]), #memory-unsaved-switch-dialog:not([hidden])'
            )) return;
            const view = sideView;
            setSideView('');
            sideTrigger(view).focus({ preventScroll: true });
        });
    }

    // ``focusRow`` = { id, action }: the control of a row to focus after the redraw.
    function renderVaultPanel(focusRow) {
        const host = document.getElementById('memory-vault-content');
        const ready = Boolean(activeCharacter && !overviewError && overviewData && overviewData.memories);
        sideTrigger('vault').disabled = !ready;
        syncSideWindow();
        const previousInput = host.querySelector('#memory-snapshot-label-input');
        const hadFocus = host.contains(document.activeElement);
        const typing = hadFocus && document.activeElement === previousInput;
        host.textContent = '';
        if (ready) {
            host.appendChild(renderMemoryVaultSection());
        } else {
            host.appendChild(el('div', {
                className: 'memory-empty-state',
                textContent: overviewError || tr('memory.loading', '加载中...'),
            }));
        }
        const nextInput = host.querySelector('#memory-snapshot-label-input');
        if (nextInput && previousInput) nextInput.value = previousInput.value;
        if (!hadFocus) return;
        // 重绘会把焦点弄丢：先找要去的那一行，再退回输入框或边窗本身。
        const row = focusRow && host.querySelector('[data-snapshot-id="' + CSS.escape(focusRow.id) + '"]');
        const target = (row && row.querySelector('[data-snapshot-action="' + focusRow.action + '"]'))
            || (typing && nextInput)
            || document.getElementById('memory-side-panel');
        target.focus({ preventScroll: true });
    }

    function renderMemoryVaultSection() {
        const vaultBody = el('div', { id: 'memory-vault-section', className: 'memory-vault-body' });
        vaultBody.appendChild(el('p', {
            className: 'imprint-section-sub',
            textContent: tr('memory.vaultDesc', '批量整理或合并重复记忆前可创建安全点；恢复任何历史安全点前会自动留存当前状态的备份。'),
        }));

        const labelInput = el('input', {
            type: 'text',
            id: 'memory-snapshot-label-input',
            className: 'memory-search-input',
            placeholder: tr('memory.snapshotLabelPlaceholder', '给这个安全点起个备注（可选，例如：大整理前）'),
        });
        const createBtn = el('button', {
            type: 'button',
            id: 'memory-snapshot-create-btn',
            className: 'memory-pill-btn is-primary is-sm',
            disabled: isVaultBusy(),
            textContent: snapshotCreating
                ? tr('memory.snapshotCreating', '创建中...')
                : tr('memory.snapshotCreateBtn', '创建安全点'),
            onClick: function () { handleCreateSnapshot(labelInput.value); },
        });
        vaultBody.appendChild(el('div', { className: 'memory-vault-create-row' }, [labelInput, createBtn]));

        if (snapshotsLoading && !snapshotsList.length) {
            vaultBody.appendChild(el('div', {
                className: 'imprint-note-meta',
                textContent: tr('memory.loading', '加载中...'),
            }));
        } else if (!snapshotsList.length) {
            vaultBody.appendChild(el('div', {
                className: 'memory-empty-state',
                textContent: tr('memory.vaultEmpty', '还没有安全点，点击上方按钮即可随时备份当前长期记忆。'),
            }));
        } else {
            vaultBody.appendChild(el('div', { className: 'memory-vault-list' }, snapshotsList.map(renderVaultRow)));
        }
        if (vaultMaxKeep) {
            vaultBody.appendChild(el('p', {
                className: 'memory-vault-keep-note',
                textContent: tr(
                    'memory.vaultKeepNote',
                    '手动备份留最近 {{manual}} 份，自动备份留最近 {{auto}} 份，更旧的会自动清掉。',
                    { manual: vaultMaxKeep.manual, auto: vaultMaxKeep.auto }
                ),
            }));
        }
        return vaultBody;
    }

    function renderVaultRow(snap) {
        const id = snap.snapshot_id;
        const stats = snap.stats || {};
        const reason = tr('memory.snapshotReason_' + (snap.reason || 'manual'), snap.reason || 'manual');
        // 没起名的、自动建的备份没有能看的名字（编号或一串时间），用「类型 · 时间」当标题。
        const label = String(snap.label || '').trim();
        const named = (snap.reason || 'manual') === 'manual' && label && label !== id && !/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(label);
        const when = formatShortDateTime(snap.created_at);
        const title = named ? label : (when ? reason + ' · ' + when : id);
        const confirming = snapshotConfirmation && snapshotConfirmation.id === id ? snapshotConfirmation.action : '';
        const deleting = snapshotDeletingId === id;
        // 上次没删干净的备份：只剩「再删一次」可做。
        const pendingDelete = Boolean(snap.pending_delete);
        let note = '';
        let noteIsError = false;
        if (snapshotDeleteError && snapshotDeleteError.id === id) {
            note = snapshotDeleteError.message;
            noteIsError = true;
        } else if (pendingDelete && !deleting) {
            note = tr('memory.snapshotDeleteFailed', '删除备份失败，请重试。');
            noteIsError = true;
        } else if (confirming === 'delete') {
            note = tr('memory.snapshotConfirmDeleteHint', '删除后，这条备份将无法用于恢复。');
        }

        function action(name, className, text, onClick) {
            return el('button', {
                type: 'button',
                className: 'memory-pill-btn is-sm ' + className,
                'data-snapshot-action': name,
                disabled: isVaultBusy(),
                textContent: text,
                onClick: onClick,
            });
        }

        function ask(kind) {
            if (isVaultBusy()) return;
            snapshotConfirmation = { id: id, action: kind };
            snapshotDeleteError = null;
            renderVaultPanel({ id: id, action: 'confirm' });
        }

        let buttons;
        if (deleting) {
            buttons = [action('delete', '', tr('memory.snapshotDeleting', '删除中…'))];
        } else if (pendingDelete) {
            buttons = [action('delete', 'is-danger', tr('memory.retry', '重试'), function () { handleDeleteSnapshot(id); })];
        } else if (confirming) {
            buttons = [
                confirming === 'delete'
                    ? action('confirm', 'is-danger', tr('memory.snapshotConfirmDeleteBtn', '确认删除'), function () { handleDeleteSnapshot(id); })
                    : action('confirm', 'is-primary', tr('memory.snapshotConfirmRestoreBtn', '确认恢复'), function () { handleRestoreSnapshot(id); }),
                action('cancel', '', tr('memory.cancel', '取消'), function () {
                    snapshotConfirmation = null;
                    renderVaultPanel({ id: id, action: 'restore' });
                }),
            ];
        } else {
            buttons = [
                action('restore', '', snapshotRestoringId === id
                    ? tr('memory.snapshotRestoring', '恢复中...')
                    : tr('memory.snapshotRestoreBtn', '恢复至此'), function () { ask('restore'); }),
                renderMoreActions([
                    el('button', {
                        type: 'button',
                        className: 'memory-more-item is-danger',
                        textContent: tr('memory.snapshotDeleteBtn', '删除'),
                        onClick: function () { ask('delete'); },
                    }),
                ], isVaultBusy()),
            ];
        }

        return el('div', { className: 'memory-vault-row', 'data-snapshot-id': id }, [
            el('div', { className: 'memory-vault-info' }, [
                el('div', { className: 'memory-vault-row-head' }, [
                    el('span', { className: 'memory-vault-label', textContent: title, title: id }),
                    named && !pendingDelete ? el('span', { className: 'memory-mini-badge', textContent: reason }) : null,
                ]),
                pendingDelete ? null : el('div', {
                    className: 'imprint-note-meta',
                    textContent: (named ? when + ' · ' : '') + tr(
                        'memory.snapshotStatsLine',
                        '了解 {{p}} · 猜想 {{r}} · 事实 {{f}}',
                        {
                            p: stats.persona_count || 0,
                            r: stats.reflections_count || 0,
                            f: stats.facts_count || 0,
                        }
                    ),
                }),
                named || title === id ? null : el('div', { className: 'imprint-note-meta memory-vault-id', textContent: id }),
                note ? el('div', {
                    className: 'memory-vault-note' + (noteIsError ? ' is-error' : ''),
                    role: 'status',
                    textContent: note,
                }) : null,
            ]),
            el('div', { className: 'memory-card-actions' }, buttons),
        ]);
    }

    function init() {
        initSideWindow();
        // Determine initial tab (default: 'imprint', allow ?tab=recent|profile|imprint|history override)
        let initialTab = 'imprint';
        try {
            const params = new URLSearchParams(window.location.search || '');
            const requested = params.get('tab');
            if (
                requested === 'imprint'
                || requested === 'profile'
                || requested === 'recent'
                || requested === 'history'
            ) {
                initialTab = requested;
            }
        } catch (_e) {
            // ignore
        }

        document.querySelectorAll('#memory-view-tabs .memory-view-tab').forEach(function (btn) {
            btn.addEventListener('click', function () {
                const tab = btn.getAttribute('data-memory-tab');
                setActiveTab(tab);
            });
        });

        const advCheckbox = document.getElementById('advanced-diagnostics-toggle-checkbox');
        if (advCheckbox) {
            syncAdvancedDiagnosticsToggle();
            if (isAdvancedDiagnosticsEnabled()) {
                healthExpanded = true;
            }
            advCheckbox.addEventListener('change', function () {
                setAdvancedDiagnosticsEnabled(Boolean(advCheckbox.checked));
            });
        }

        if (window.__nekoMemoryLimitedMode) {
            initialTab = 'recent';
        }
        setActiveTab(initialTab);

        window.addEventListener('neko:memory-limited-state', function () {
            setActiveTab('recent');
        });

        const closeDrawerBtn = document.getElementById('memory-lineage-drawer-close');
        const lineageBackdrop = document.getElementById('memory-lineage-backdrop');
        if (closeDrawerBtn) {
            closeDrawerBtn.addEventListener('click', closeLineageDrawer);
        }
        if (lineageBackdrop) {
            lineageBackdrop.addEventListener('click', closeLineageDrawer);
        }
        document.addEventListener('keydown', function (ev) {
            if (ev.key === 'Escape') {
                const drawer = document.getElementById('memory-lineage-drawer');
                if (drawer && !drawer.hidden) {
                    closeLineageDrawer();
                }
            }
        });

        window.addEventListener('neko:memory-character-selected', function (evt) {
            const catName = (evt && evt.detail && evt.detail.catName) ? String(evt.detail.catName) : '';
            // 在列表里再选一次同一位是刷新：数据重新取，人还停在原来那一页、原来读到的地方
            if (catName !== activeCharacter) {
                clusterPageView.key = '';
                imprintPage = '';
                letterReading.at = 0;
                letterReading.section = '';
                mapReadingAt = 0;
            }
            activeCharacter = catName;
            overviewData = null;
            starMapData = null;
            starMapFailed = false;
            snapshotsList = [];
            relatedCheckContext = null;
            searchRequestId += 1;
            searchQuery = '';
            searchResults = null;
            searchPending = false;
            searchError = '';
            dagData = null;
            dagExpanded = false;
            dagLoading = false;
            deepConflictsData = null;
            deepConflictsLoading = false;
            noteGenerating = false;
            clusterLabeling = false;
            snapshotCreating = false;
            snapshotRestoringId = '';
            snapshotDeletingId = '';
            snapshotConfirmation = null;
            snapshotDeleteError = null;
            exportingMode = '';
            closeLineageDrawer();
            setActiveTab(activeTab);
            updateAttentionBadges();
            renderImprintPanel();
            renderProfilePanel();
            fetchOverview(catName);
        });

        window.addEventListener('neko:memory-refresh-overview', function () {
            if (activeCharacter) {
                fetchOverview(activeCharacter);
            }
        });

        // 换了日夜：右页上跟着星团走的色点重新上色（星图自己会重画）。
        new MutationObserver(paintClusterDots)
            .observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

        window.addEventListener('localechange', function () {
            syncAdvancedDiagnosticsToggle();
            setActiveTab(activeTab);
            renderImprintPanel();
            renderProfilePanel();
        });

        // Expose lightweight API for cross-script coordination & testing
        window.nekoMemoryImprint = {
            setActiveTab: setActiveTab,
            getActiveTab: function () { return activeTab; },
            refresh: function () { return fetchOverview(activeCharacter); },
        };
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
