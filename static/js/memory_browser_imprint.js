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
    let loadingRequestId = 0;
    let starMapRequestId = 0;
    let noteGenerating = false;
    let clusterLabeling = false;
    let relatedCheckContext = null;
    let relatedRequestId = 0;
    let snapshotsList = [];
    let snapshotsLoading = false;
    // 保险箱的清单没取到，手上也没有上一份：显示出错和「重试」，不说成「还没有安全点」
    let snapshotsFailed = false;
    let snapshotsRequestId = 0;
    let snapshotCreating = false;
    let snapshotRestoringId = '';
    let snapshotDeletingId = '';
    let snapshotConfirmation = null;
    // 没删成的原因，一个安全点记一句：收起来再展开还在，别的行的事也冲不掉它。再删一次、或者那一份没了才拿走
    const snapshotDeleteErrors = new Map();
    // 保险箱里展开着的那一行（一次只展开一行），和这一次重画是不是刚点开它
    let vaultOpenId = '';
    let vaultEntering = false;
    let dagExpanded = false;
    let dagData = null;
    let dagLoading = false;
    let deepConflictsData = null;
    let deepConflictsLoading = false;
    let exportingMode = '';
    let activeToast = null;
    // 带按钮的那一条（「重试」）：那件事还没着落就一直记着。别的提示说话时它先让一让，说完了再回来
    let standingToast = null;
    let shownToast = { toast: null, node: null };
    let csrfTokenCache = '';
    let overviewError = '';
    let dataVersion = 0;
    let searchRequestId = 0;
    let lineageRequestId = 0;
    let lineageOpener = null;
    // 抽屉里现在讲的是哪一条
    let lineageTargetKey = '';
    let dagRequestId = 0;
    let unmountStarMap = null;
    // 右侧边窗里正开着的那一项：'' | 'vault' | 'character-card'
    let sideView = '';
    // 边窗里摆着的内容是哪一项：收起来以后还留着，淡出的那一小会儿里面不空
    let sideShown = 'vault';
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
            tabindex: -1,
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

    // 焦点原来就在这一块里、里面整个换成了一种状态：出错落在「重试」上，加载中落在这句话上，不掉回页面顶上。
    function focusStageNote(note) {
        (note.querySelector('button') || note).focus({ preventScroll: true });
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
            'memory-lineage-toast-slot',
        ].map(function (id) { return document.getElementById(id); }).filter(Boolean);
        // 抽屉里只说它正看着的那一条：别的记忆的结果、后面那一页自己的事（「没刷新成」），不混进来
        const inDrawer = Boolean(activeToast && activeToast.about) && activeToast.about === lineageTargetKey;
        const host = hosts.slice().reverse().find(function (node) {
            return !node.closest('[hidden]') && (inDrawer || node.id !== 'memory-lineage-toast-slot');
        });
        // 同一条已经摆在该在的地方：别的页签重画也会走到这里，不拆了重来（焦点可能正停在它的按钮上）
        if (host && activeToast && shownToast.toast === activeToast && shownToast.node.parentNode === host) return;
        hosts.forEach(function (node) { node.textContent = ''; });
        shownToast = { toast: null, node: null };
        if (!host || !activeToast || !activeToast.message) return;
        const action = activeToast.action;
        const node = el('div', {
            className: 'memory-profile-toast' + (activeToast.isError ? ' is-error' : ''),
            role: 'status',
        }, [
            el('span', { textContent: activeToast.message }),
            action ? nkButton('ghost', action.label, { id: action.id, size: 'sm', onClick: action.onClick }) : null,
        ]);
        host.appendChild(node);
        shownToast = { toast: activeToast, node: node };
    }

    // action（{ id, label, onClick }）：带一颗按钮的提示条，不自己消失，等那件事有了着落再拿走（standingToast）。
    // about：在抽屉里做的事，说的是哪一条记忆（entryKeyOf）。
    function showToast(message, isError, action, about) {
        // 键盘正停在它的按钮上就被别的提示顶掉了：记着，它回来时放回去
        if (standingToast && shownToast.toast === standingToast && shownToast.node.contains(document.activeElement)) {
            standingToast.hadFocus = true;
        }
        activeToast = message
            ? { message: String(message), isError: Boolean(isError), action: action || null, about: about || '' }
            : null;
        if (activeToast && activeToast.action) standingToast = activeToast;
        renderActiveToastIntoHost();
        window.clearTimeout(showToast._timer);
        if (activeToast && !activeToast.action) {
            showToast._timer = window.setTimeout(function () {
                activeToast = standingToast;
                renderActiveToastIntoHost();
                if (!standingToast || !standingToast.hadFocus) return;
                standingToast.hadFocus = false;
                if (shownToast.node && document.activeElement === document.body) {
                    shownToast.node.querySelector('button').focus({ preventScroll: true });
                }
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

    function setActiveTab(tabName) {
        if (tabName !== 'imprint' && tabName !== 'profile' && tabName !== 'recent' && tabName !== 'history') {
            tabName = 'imprint';
        }
        const tabChanged = activeTab !== tabName;
        activeTab = tabName;
        if (tabChanged) {
            statStart = null;
            updateTabCount();
        }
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

    const REFRESH_RETRY_ID = 'memory-refresh-retry';

    // 这一次没取到。手上还有这位角色上一次取到的：照旧摆着，另说一句、给一颗「重试」；一份都没有才是整页出错。
    function settleFailedOverview(characterName, reason) {
        if (overviewData && overviewCharacter === characterName) {
            console.warn('[MemoryBrowser] memory overview refresh failed:', reason);
            const retrying = document.activeElement && document.activeElement.id === REFRESH_RETRY_ID;
            showToast(tr('memory.refreshFailed', '没刷新成，先看刚才的'), true, {
                id: REFRESH_RETRY_ID,
                label: tr('memory.retry', '重试'),
                onClick: function () { fetchOverview(characterName); },
            });
            const retry = retrying ? document.getElementById(REFRESH_RETRY_ID) : null;
            if (retry) retry.focus({ preventScroll: true });
            return;
        }
        overviewData = null;
        overviewError = reason;
        renderImprintPanel();
        renderProfilePanel();
    }

    // 取到新的一份了（或者换了角色）：「没刷新成」那一条拿走。焦点正停在它的「重试」上时，交给这一页签里的东西。
    function dropRefreshNotice() {
        if (!standingToast || standingToast.action.id !== REFRESH_RETRY_ID) return;
        const shown = activeToast === standingToast;
        const active = document.activeElement;
        const hadFocus = shown ? active && active.id === REFRESH_RETRY_ID : standingToast.hadFocus && active === document.body;
        standingToast = null;
        // 正说着别的一句的话，那一句照常说完，后面没有它了
        if (shown) showToast('');
        if (!hadFocus) return;
        const panel = document.getElementById('memory-panel-' + activeTab);
        const next = panel && (panel.querySelector(':scope > .imprint-switch > [aria-current="page"]')
            || panel.querySelector('#memory-attention-title')
            || panel.querySelector('.profile-stage'));
        (next || document.querySelector('#memory-view-tabs [aria-selected="true"]')).focus({ preventScroll: true });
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
            snapshotDeleteErrors.clear();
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
                settleFailedOverview(characterName, data.error || tr('memory.loadFailed', '加载失败'));
                return;
            }
            overviewError = '';
            overviewData = data;
            dropRefreshNotice();
            updateAttentionBadges();
            renderImprintPanel();
            renderProfilePanel();
        } catch (err) {
            if (reqId !== loadingRequestId) return;
            settleFailedOverview(characterName, (err && err.message) ? err.message : tr('memory.loadFailed', '加载失败'));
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
        let loaded = false;
        try {
            const resp = await fetch(
                '/api/memory/snapshots/' + encodeURIComponent(characterName)
            );
            const data = await resp.json();
            if (reqId !== snapshotsRequestId) return;
            if (resp.ok && data && data.success && Array.isArray(data.snapshots)) {
                snapshotsList = data.snapshots;
                Array.from(snapshotDeleteErrors.keys()).forEach(function (id) {
                    if (!snapshotsList.some(function (snap) { return snap.snapshot_id === id; })) snapshotDeleteErrors.delete(id);
                });
                vaultMaxKeep = data.max_keep || null;
                loaded = true;
            }
        } catch (err) {
            console.warn('[MemoryBrowser] memory vault failed to load:', err);
        } finally {
            if (reqId === snapshotsRequestId) {
                snapshotsLoading = false;
                snapshotsFailed = !loaded && !snapshotsList.length;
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
                returnVaultFocus(['label']);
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
                returnVaultFocus(['row:' + snapshotId, 'label']);
            }
        }
    }

    async function handleDeleteSnapshot(snapshotId) {
        const targetChar = activeCharacter;
        if (!targetChar || !snapshotId || isVaultBusy()) return;
        snapshotDeletingId = snapshotId;
        snapshotConfirmation = null;
        snapshotDeleteErrors.delete(snapshotId);
        renderVaultPanel();
        let deleted = false;
        let message = tr('memory.snapshotDeleteFailed', '删除备份失败，请重试');
        try {
            const resp = await postJsonWithCsrf(
                '/api/memory/snapshots/delete/' + encodeURIComponent(targetChar),
                { snapshot_id: snapshotId }
            );
            const data = await resp.json();
            deleted = Boolean(resp.ok && data.success);
            if (data.error === 'snapshot_in_use') {
                message = tr('memory.snapshotDeleteInUse', '上一次恢复还没做完，还要用到这份备份，暂时不能删');
            }
        } catch (_err) {
            // 请求没走完，按失败提示
        }
        if (targetChar !== activeCharacter) return;
        const at = snapshotsList.findIndex(function (snap) { return snap.snapshot_id === snapshotId; });
        const neighbour = snapshotsList[at + 1] || snapshotsList[at - 1];
        if (deleted) {
            vaultOpenId = '';
            snapshotsList = snapshotsList.filter(function (snap) { return snap.snapshot_id !== snapshotId; });
            showToast(tr('memory.snapshotDeletedToast', '已删除备份'), false);
        } else {
            snapshotDeleteErrors.set(snapshotId, message);
        }
        // 先刷新列表再放开按钮：没删干净的备份已经不能恢复了，别让它闪回「恢复至此」。
        await fetchSnapshots(targetChar);
        if (targetChar !== activeCharacter) return;
        snapshotDeletingId = '';
        renderVaultPanel();
        // 删掉了：焦点给挨着的那一行；没删成：给这一行自己能点的那一颗
        returnVaultFocus(deleted
            ? (neighbour ? ['row:' + neighbour.snapshot_id, 'retry:' + neighbour.snapshot_id, 'label'] : ['label'])
            : ['retry:' + snapshotId, 'row:' + snapshotId]);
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

    // anchor：是在清单的哪一份、哪一条上改的或忘的（{ view, key, index }），相近的记忆就列在那里。
    async function checkRelatedMemoriesAfterMutation(kind, entryId, text, expectedChar, scopeMeta, anchor) {
        const targetChar = expectedChar || activeCharacter;
        if (!targetChar || targetChar !== activeCharacter || !text) return;
        // 先改的那一条回来得晚，不盖掉后改的那一条已经列出来的
        const reqId = ++relatedRequestId;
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
            if (targetChar !== activeCharacter || reqId !== relatedRequestId) return;
            const related = resp.ok && data && data.success && Array.isArray(data.related) ? data.related : [];
            listRelatedMemories(related.length ? {
                sourceText: text,
                items: related,
                anchor: anchor || null,
                forgetting: '',
            } : null);
        } catch (_err) {
            // Best-effort cascade helper
            if (targetChar === activeCharacter && reqId === relatedRequestId) listRelatedMemories(null);
        }
    }

    // 横条里列的永远是最新一次检查的结果：这一次什么都没查到、或者没查成，前一条留下的也不再摆着。
    function listRelatedMemories(context) {
        if (!context && !relatedCheckContext) return;
        relatedCheckContext = context;
        paintProfile();
    }

    // ── 来由抽屉：「为什么 TA 会这么记？」 ──

    // 原话长过这么多个汉字宽（抽屉里大约三行）就先只露两行，下面一颗「看完整的这一句」
    const LINEAGE_QUOTE_WIDTH = 66;

    function closeLineageDrawer() {
        const drawer = document.getElementById('memory-lineage-drawer');
        const opener = lineageOpener;
        lineageOpener = null;
        lineageForgetting = null;
        window.nekoMemorySurface.hide(document.getElementById('memory-lineage-backdrop'));
        if (!drawer || drawer.hidden) return;
        window.nekoMemorySurface.hide(drawer);
        // 抽屉里正说着的那一句（没忘成、已遗忘）挪到后面的页面上接着说
        renderActiveToastIntoHost();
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
        // 换一条、重开一次：上一次没走完的「忘掉」不再锁着这一次的
        lineageForgetting = null;
        const drawer = document.getElementById('memory-lineage-drawer');
        const backdrop = document.getElementById('memory-lineage-backdrop');
        const body = document.getElementById('memory-lineage-drawer-body');
        if (!drawer || !backdrop || !body) return;

        // 抽屉开着、还是同一条（刚忘掉它的一条源头，重取一遍）：新的到了再换上，不整块空一下
        const again = !drawer.hidden && lineageTargetKey === entryKeyOf(item);
        lineageTargetKey = entryKeyOf(item);
        if (drawer.hidden) lineageOpener = document.activeElement;
        window.nekoMemorySurface.show(backdrop);
        window.nekoMemorySurface.show(drawer);
        renderActiveToastIntoHost();
        // 里面的东西整个换掉：焦点原来在里面（或者跟着没了），就落到抽屉自己身上
        const fill = function (node) {
            const active = document.activeElement;
            const adrift = !active || active === document.body || body.contains(active);
            body.textContent = '';
            body.appendChild(node);
            if (adrift) drawer.focus({ preventScroll: true });
        };
        const fail = function (message) {
            fill(renderStageNote('error', message || tr('memory.lineageLoadFailed', '暂时找不到这条记忆的来龙去脉'),
                nkButton('secondary', tr('memory.retry', '重试'), {
                    size: 'sm',
                    onClick: function () {
                        lineageTargetKey = '';
                        openLineageDrawer(item);
                    },
                })));
        };
        if (!again) {
            fill(renderStageNote('loading', tr('memory.loading', '加载中...')));
            drawer.focus({ preventScroll: true });
        } else {
            // 留着的是旧的：只能看。刚忘掉的那一条还在上面，再点一次只会说找不到它
            const active = document.activeElement;
            if (active && active.closest('.lineage-fact') && body.contains(active)) drawer.focus({ preventScroll: true });
            body.querySelectorAll('.lineage-fact button').forEach(function (button) { button.disabled = true; });
        }

        try {
            const qs = '?kind=' + encodeURIComponent(item.kind || 'persona')
                + '&entry_id=' + encodeURIComponent(item.id);
            const resp = await fetch(
                '/api/memory/lineage/' + encodeURIComponent(targetChar) + qs
            );
            const data = await resp.json();
            if (targetChar !== activeCharacter || reqId !== lineageRequestId) return;
            if (!resp.ok || !data.success) {
                fail(data.error);
                return;
            }
            fill(renderLineageStory(data));
        } catch (err) {
            if (targetChar !== activeCharacter || reqId !== lineageRequestId) return;
            fail(err && err.message);
        }
    }

    // 这几条是不是同一天的：是就给那一天（写在这一段标题的右端），不是就空着（各条自己写）。
    function sharedDay(items, key) {
        const days = items.map(function (item) { return formatDayLabel(item[key]); });
        return days.length && days[0] && days.every(function (day) { return day === days[0]; }) ? days[0] : '';
    }

    // 一段：线上的一颗星、标题（后面可以跟一个小记号）、右端的日子，下面是这一段的内容。
    function renderLineageStep(title, when, content, options) {
        const opts = options || {};
        return el('li', { className: 'lineage-step' + (opts.now ? ' is-now' : '') }, [
            el('i', { className: 'lineage-node', 'aria-hidden': 'true' }),
            el('header', { className: 'lineage-step-head' }, [
                el('h4', { textContent: title }),
                opts.flag ? el('span', { className: 'memory-panel-note lineage-flag', textContent: opts.flag }) : null,
                when ? el('span', { className: 'memory-panel-note lineage-when', textContent: when }) : null,
            ]),
        ].concat(content));
    }

    // 一句原话：左边窄列是谁说的，右边是话（她的话用她的字体）。太长的先露两行。
    function renderLineageQuote(line) {
        const hers = line.role === 'ai';
        const words = el('p', { className: 'lineage-words' + (hers ? ' nk-voice' : ''), textContent: line.text });
        const side = el('div', { className: 'lineage-quote' }, [words]);
        if (voiceWidth(line.text) > LINEAGE_QUOTE_WIDTH) {
            const toggle = el('button', {
                type: 'button',
                className: 'lineage-more',
                onClick: function () { fold(words.classList.contains('is-clamped')); },
            });
            const fold = function (open) {
                words.classList.toggle('is-clamped', !open);
                toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
                toggle.textContent = open
                    ? tr('common.collapse', '收起')
                    : tr('memory.lineageWholeQuote', '看完整的这一句');
            };
            fold(false);
            side.appendChild(toggle);
        }
        return [
            el('span', {
                className: 'lineage-who',
                textContent: hers ? (activeCharacter || 'AI') : tr('memory.lineageSpeakerMe', '我'),
            }),
            side,
        ];
    }

    function renderLineageTalk(lines) {
        const oneDay = Boolean(sharedDay(lines, 'timestamp'));
        let day = '';
        return el('div', { className: 'lineage-talk' }, lines.reduce(function (cells, line) {
            const on = formatDayLabel(line.timestamp);
            if (!oneDay && on && on !== day) {
                day = on;
                cells.push(el('span', { className: 'memory-panel-note lineage-talk-day', textContent: on }));
            }
            return cells.concat(renderLineageQuote(line));
        }, []));
    }

    // 一条正在忘的时候，别的「忘掉」都显示成点不动；正在忘的那一条自己也不能再点、不能取消。
    // 换了角色、关了抽屉、换一条看，这把锁就放开（见 openLineageDrawer、closeLineageDrawer）。
    let lineageForgetting = null;
    function syncLineageForget() {
        document.querySelectorAll('#memory-lineage-drawer-body .lineage-fact').forEach(function (row) {
            const mine = Boolean(lineageForgetting) && lineageForgetting.row === row;
            row.querySelectorAll('button').forEach(function (button) {
                const pressed = mine && button.matches('[data-profile-focus$=":forget-confirm"]');
                button.disabled = Boolean(lineageForgetting) && !pressed;
                if (pressed) button.setAttribute('aria-busy', 'true');
                else button.removeAttribute('aria-busy');
            });
        });
    }

    // 记下的一件事：正文（她的字体），右端是日子；指到、键盘走到这一条，日子的位置换成「忘掉」（触摸屏上一直都在）。
    // 点了在这一条下面原地换成一句话加「取消」「确认遗忘」，确认了才真的忘。已归档的那几条只能看。
    function renderLineageFact(fact, target) {
        const row = el('li', { className: 'lineage-fact' + (fact.archived ? ' is-archived' : '') });
        const when = formatDayLabel(fact.created_at);
        const side = el('div', { className: 'lineage-fact-side' }, [
            el('span', {
                className: 'memory-panel-note lineage-fact-when',
                textContent: fact.archived
                    ? [when, tr('memory.badgeArchived', '已归档')].filter(Boolean).join(' ')
                    : when,
            }),
        ]);
        row.appendChild(el('p', { className: 'lineage-memory nk-voice', textContent: fact.text }));
        row.appendChild(side);
        if (fact.archived || !fact.id) return row;

        const whole = tr('memory.lineageForgetRootFact', '忘掉这条源头记忆');
        const ask = nkButton('danger', tr('memory.lineageForget', '忘掉'), {
            className: 'nk-btn nk-btn--danger nk-btn--sm lineage-fact-forget',
            'aria-label': whole,
            title: whole,
            onClick: function () {
                row.classList.add('is-asking');
                row.appendChild(confirmation);
                revealWithin(document.getElementById('memory-lineage-drawer-body'), row, false, 8, 24);
                confirmation.querySelector('[data-profile-focus="lineage:forget-cancel"]').focus({ preventScroll: true });
            },
        });
        const stopAsking = function () {
            if (lineageForgetting && lineageForgetting.row === row) return false;
            row.classList.remove('is-asking');
            confirmation.remove();
            ask.focus({ preventScroll: true });
            return true;
        };
        const confirmation = renderForgetConfirm('lineage', stopAsking, async function () {
            if (lineageForgetting) return;
            const mine = { row: row };
            lineageForgetting = mine;
            syncLineageForget();
            const targetChar = activeCharacter;
            const opened = lineageRequestId;
            const ok = await postMutation('/api/memory/fact/archive', {
                character_name: targetChar,
                fact_id: fact.id,
            }, tr('memory.lineageRootForgottenToast', '已忘掉源头事件'), null, lineageTargetKey);
            // 锁已经不是这一次的了：人关了抽屉、看了别的一条、换了角色。忘掉已经成了，但不把抽屉再打开、不抢焦点
            if (lineageForgetting !== mine) return;
            lineageForgetting = null;
            syncLineageForget();
            if (!ok) stopAsking();
            else if (targetChar === activeCharacter && opened === lineageRequestId) openLineageDrawer(target);
        }, 'sm');
        side.appendChild(ask);
        return row;
    }

    // 一条从上到下的线，越往下越接近现在这条：哪几句聊天 → 记下的事 → 中间的猜想 → 现在这条记忆（点亮的那一颗）。
    // 哪一段没有就跳过；一段都没有时说一声它没有来由可查。推测出来的在标题上写明。
    function renderLineageStory(story) {
        const steps = story.steps || {};
        const target = story.target || {};
        const byTime = function (a, b) { return String(a.timestamp || '').localeCompare(String(b.timestamp || '')); };
        const conversations = (steps.conversations || []).slice().sort(byTime);
        const facts = steps.facts || [];
        const archivedText = function (entry) {
            return entry.text || (entry.archived ? tr('memory.badgeArchived', '已归档') : '');
        };
        const nowText = archivedText(target);
        const reflections = (steps.reflections || []).filter(function (r) {
            const text = archivedText(r);
            const sameAsTarget = target.kind === 'reflection' && String(r.id || '') !== ''
                && String(r.id || '') === String(target.id || '');
            return text && !sameAsTarget && text !== nowText;
        });
        const versions = (Array.isArray(steps.version_history) ? steps.version_history : []).slice().reverse();
        const items = [];
        [
            [tr('memory.lineageStep1Title', '当时的那几句聊天'), conversations.filter(function (c) { return !c.inferred; })],
            [tr('memory.lineageInferredTag', '推测来自这几句聊天'), conversations.filter(function (c) { return c.inferred; })],
        ].forEach(function (group) {
            if (!group[1].length) return;
            items.push(renderLineageStep(group[0], sharedDay(group[1], 'timestamp'), [renderLineageTalk(group[1])]));
        });
        if (facts.length) {
            items.push(renderLineageStep(tr('memory.lineageStep2Title', '记下的那件事'), '', [
                el('ul', { className: 'lineage-rows' }, facts.map(function (fact) { return renderLineageFact(fact, target); })),
            ], { flag: steps.facts_inferred ? tr('memory.lineageInferredFactTag', '推测有关') : '' }));
        }
        if (reflections.length) {
            const day = sharedDay(reflections, 'created_at');
            items.push(renderLineageStep(tr('memory.lineageLinkedReflection', '中间的猜想'), day, [
                el('ul', { className: 'lineage-rows' }, reflections.map(function (r) {
                    const notes = [day ? '' : formatDayLabel(r.created_at), r.archived ? tr('memory.badgeArchived', '已归档') : '']
                        .filter(Boolean).join(' ');
                    return el('li', { className: 'lineage-fact' + (r.archived ? ' is-archived' : '') }, [
                        el('p', { className: 'lineage-memory nk-voice', textContent: archivedText(r) }),
                        notes ? el('span', { className: 'memory-panel-note', textContent: notes }) : null,
                    ]);
                })),
            ]));
        }
        const lonely = !items.length;
        const changed = versions.length ? formatDayLabel(versions[0].replaced_at) : '';
        items.push(renderLineageStep(
            tr('memory.lineageStep3Title', '现在这条记忆'),
            changed ? tr('memory.lineageChangedOn', '{{date}}改过', { date: changed }) : formatDayLabel(target.created_at),
            [
                el('p', { className: 'lineage-memory nk-voice', textContent: nowText }),
                versions.length ? el('div', { className: 'lineage-before' }, [
                    el('span', { className: 'memory-panel-note', textContent: tr('memory.lineageBefore', '以前记的是') }),
                ].concat(versions.map(function (version) {
                    return el('p', {}, [
                        el('span', { className: 'lineage-memory nk-voice', textContent: version.text }),
                        version.replaced_at
                            ? el('span', { className: 'memory-panel-note', textContent: formatDayLabel(version.replaced_at) })
                            : null,
                    ]);
                }))) : null,
                lonely ? el('p', {
                    className: 'memory-panel-note lineage-none',
                    textContent: tr('memory.lineageNoSource', '没找到它是从哪儿来的，可能是手动添加或从外部导入的'),
                }) : null,
            ],
            { now: true }
        ));
        return el('ol', { className: 'lineage-story' }, items);
    }

    // 有几件事等人确认：页签角标、印记两页上的提醒、目录和舞台都按这一个数，就是舞台上真要一件件问的那几件。
    // 后端另给的 pending_attention_count 不算「先留着、等 TA 聊天时自己问」的矛盾，可它们照样在清单里等着，
    // 照那个数会出现目录写着 1、角标却没有。清单没取到时才用它。
    function attentionCount() {
        const memories = overviewData && overviewData.memories;
        if (memories) {
            return ['pending_corrections', 'pending_reflections', 'near_duplicates'].reduce(function (sum, key) {
                return sum + (memories[key] || []).length;
            }, 0);
        }
        const stats = overviewData && overviewData.imprint && overviewData.imprint.stats;
        return Number((stats && stats.pending_attention_count) || 0);
    }

    function updateAttentionBadges() {
        const badge = document.getElementById('memory-profile-tab-badge');
        if (!badge) return;
        const count = attentionCount();
        if (count > 0) {
            badge.textContent = String(count);
            badge.hidden = false;
        } else {
            badge.textContent = '';
            badge.hidden = true;
        }
    }

    // onAccepted：这一次写入成了、重取数据以前叫一声（重取回来的那次重画就要用到「它成了」）。
    // about：同 showToast。
    async function postMutation(url, payload, successToast, onAccepted, about) {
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
                showToast(data.error || tr('memory.operationFailed', '操作失败'), true, null, about);
                if (resp.status === 409) {
                    await fetchOverview(targetChar);
                }
                return false;
            }
            if (successToast) {
                showToast(successToast, false, null, about);
            }
            dataVersion += 1;
            dagData = null;
            deepConflictsData = null;
            if (typeof onAccepted === 'function') onAccepted();
            notifyMainWindowMemoryEdited(targetChar);
            await fetchOverview(targetChar);
            return true;
        } catch (err) {
            if (targetChar === activeCharacter) {
                showToast(err && err.message ? err.message : tr('memory.operationFailed', '操作失败'), true, null, about);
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
                const button = nkButton('secondary', target.label, {
                    size: 'sm',
                    className: 'nk-btn nk-btn--secondary nk-btn--sm ' + className,
                    'aria-label': tr(labelKey, labelFallback, { name: target.label }),
                    onClick: function () {
                        if (typeof selectStarOnMap !== 'function') return;
                        clusterPageView.refocus = true;
                        selectStarOnMap(star.uid);
                    },
                });
                // 「‹ 上一团」「下一团 ›」：箭头是登记表的 chev-left / chev-right
                if (step < 0) button.prepend(profileIcon('back'));
                else button.append(profileIcon('next'));
                return button;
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

    // 雷达两侧的维度名有多长，按字母数估（一个汉字、假名、谚文算 1.7 个字母）；上下两个居中写，不往两边伸。
    function radarSideLabelLength(dimensions) {
        const middle = dimensions.length / 2;
        return dimensions.reduce(function (longest, dim, i) {
            if (i === 0 || i === middle) return longest;
            const letters = Array.from(tr('memory.dim_' + dim.key, dim.key)).reduce(function (sum, char) {
                return sum + (char.codePointAt(0) >= 0x1100 ? 1.7 : 1);
            }, 0);
            return Math.max(longest, letters);
        }, 0);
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
                el('div', { className: 'imprint-radar-wrap', style: '--radar-label: ' + radarSideLabelLength(dimensions) }, [renderRadarSvg(dimensions)]),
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

    // 整页的三种状态：没选角色、没取到（带「重试」）、正在取。「我们的印记」「TA 眼中的你」两页都用它。
    function renderOverviewNote() {
        if (!activeCharacter) {
            return renderStageNote('empty', tr('memory.selectCharacterPrompt', '请先在左侧选择一位角色'));
        }
        if (!overviewError) return renderStageNote('loading', tr('memory.loading', '加载中...'));
        return renderStageNote('error', overviewError, nkButton('secondary', tr('memory.retry', '重试'), {
            size: 'sm',
            onClick: function () {
                overviewError = '';
                renderImprintPanel();
                renderProfilePanel();
                fetchOverview(activeCharacter);
            },
        }));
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

        if (!activeCharacter || overviewError || !overviewData || !overviewData.imprint) {
            const note = renderOverviewNote();
            panel.appendChild(note);
            if (hadFocus) focusStageNote(note);
            return;
        }

        const imprint = overviewData.imprint;
        const pendingCount = attentionCount();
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

    // 天数只在首次移动鼠标时播放，另外两项从切换到对应页签时开始。
    let daysStarted = false;
    let daysCounter = null;
    let statStart = null;
    let statFrame = 0;
    function startDaysCount() {
        if (daysStarted || !daysCounter) return;
        daysStarted = true;
        const days = Number(daysCounter.dataset.days);
        if (Number.isSafeInteger(days) && days > 0) animateCount(daysCounter, days, performance.now());
    }

    function animateCount(counter, target, start, isTab = false) {
        // 注册指针事件后和计数途中，系统的动效偏好都可能改变。
        const motion = window.matchMedia(isTab ? '(prefers-reduced-motion: no-preference)'
            : '(hover: hover) and (prefers-reduced-motion: no-preference)');
        function tick(now) {
            if (!counter.isConnected) return;
            const t = motion.matches ? Math.min(1, Math.max(0, now - start) / 1600) : 1;
            const value = t === 1 ? target : Math.floor(target * t * (2 - t));
            if (counter.textContent !== String(value)) counter.textContent = String(value);
            if (t < 1) {
                const frame = requestAnimationFrame(tick);
                if (isTab) statFrame = frame;
            }
        }
        tick(performance.now());
    }

    function updateTabCount() {
        cancelAnimationFrame(statFrame);
        document.querySelectorAll('.imprint-orbit-stats [data-count-tab]').forEach(function (slot) {
            const counter = slot.firstElementChild;
            const label = slot.getAttribute('aria-label');
            const target = Number(label);
            if (slot.dataset.countTab !== activeTab || !Number.isSafeInteger(target) || target <= 0 ||
                window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
                counter.textContent = label;
                return;
            }
            // 后台刷新会重建统计行，沿用本次切换的起点。
            statStart ??= performance.now();
            animateCount(counter, target, statStart, true);
        });
    }

    function renderOrbitCounts(stats) {
        const text = tr('memory.orbitStats', '聊过 {{messages}} 句 · 记住 {{facts}} 件事', {
            messages: '{messages}', facts: '{facts}',
        });
        return el('div', { className: 'orbit-counts' }, text.split(/(\{messages\}|\{facts\})/).map(function (part) {
            if (part !== '{messages}' && part !== '{facts}') return part;
            const messages = part === '{messages}';
            const label = String((messages ? stats.total_messages : stats.facts_total) ?? 0);
            return el('span', { 'data-count-tab': messages ? 'recent' : 'profile', 'aria-label': label }, [
                el('span', { textContent: label, 'aria-hidden': 'true' }),
            ]);
        }));
    }

    // 角色和相伴统计位于页签之外，切换视图时保持不动。
    function paintOrbitCompanion(panel) {
        let companion = panel.parentElement.querySelector('.memory-orbit-companion');
        if (!companion) {
            companion = el('aside', { className: 'memory-orbit-companion' });
            const root = document.documentElement;
            const syncTheme = () => companion.toggleAttribute('data-day', root.dataset.theme !== 'dark');
            syncTheme();
            new MutationObserver(syncTheme).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
            panel.before(companion);
        }
        companion.replaceChildren();
        const imprint = overviewData && overviewData.imprint;
        if (!activeCharacter || overviewError || !imprint) return;
        const stage = (imprint.warm_summary && imprint.warm_summary.stage_key) || 'fresh';
        const stats = imprint.stats || {};
        const days = Number(stats.companion_days);
        const label = String(stats.companion_days ?? '—');
        if (!daysCounter || daysCounter.dataset.days !== label) {
            const count = !daysStarted && Number.isSafeInteger(days) && days > 0 &&
                window.matchMedia('(hover: hover) and (prefers-reduced-motion: no-preference)').matches;
            daysCounter = el('span', { 'data-days': label, textContent: label });
            if (count) document.addEventListener('pointermove', startDaysCount, { once: true, passive: true });
        }
        const orbitStats = el('div', { className: 'imprint-orbit-stats' }, [
            el('strong', { 'aria-label': label }, [daysCounter]),
            el('span', { textContent: tr('memory.orbitDays', '天相伴') }),
            renderOrbitCounts(stats),
        ]);
        companion.append(renderHerCard(activeCharacter), el('p', { className: 'imprint-her-stage' }, [
            el('i', { className: 'nk-star', 'aria-hidden': 'true' }),
            el('span', { textContent: tr('memory.stage_' + stage, stage) }),
        ]), orbitStats);
        updateTabCount();
    }

    function renderImprintPanel() {
        const panel = document.getElementById('memory-panel-imprint');
        if (!panel) return;
        paintImprintPanel(panel);
        paintOrbitCompanion(panel);
        syncManageExtra();
    }

    // ── Tab 2: 「TA 眼中的你」 ──────────────────────────────────────
    // 左边一条窄栏（目录，下面挂健康诊断的小卡），右边是舞台。舞台上是四样之一：
    // 一次确认一件（目录第一项）、没有等确认的事、清单（目录后四项，含搜索结果）、完整诊断。
    // 骨架只搭一次，之后每次重画只换各块里面的东西：写入成功后的重取不会让整页闪一下，
    // 焦点、没写完的输入、清单滚到哪都留着。

    const HEALTH_CARD_STORAGE_KEY = 'neko_memory_health_card_folded';
    // 窗口宽不到 1080：目录横成一行，小卡折成那一行右端的一颗圆环（和样式表里的断点是同一个数）。
    const PROFILE_NARROW_QUERY = '(max-width: 1079px)';
    const SVG_NS = 'http://www.w3.org/2000/svg';
    // 进度那一排记号最多画几个；再多就只留当前那一颗，件数看旁边的字。
    const ASK_MARKS_MAX = 12;
    const ASK_NEXT_ROWS = 3;
    const KEEPSAKE_ROWS = 4;
    const PROFILE_GROUPS = ['about_you', 'relationship', 'growth'];
    // 这两页用到的图标在登记表（static/avatar/avatar-ui-icons.js）里的名字；调用处沿用原来的叫法
    const PROFILE_ICON_NAMES = { search: 'search', pencil: 'edit', lock: 'lock', caret: 'chev-down', next: 'chev-right', back: 'chev-left' };

    // 舞台上现在是哪一样：'ask' 一次确认一件（没有待确认时是那一屏空的样子）、'list' 清单、'health' 完整诊断。
    let profileView = 'ask';
    // 从完整诊断返回时回到哪：'ask'，或者清单的哪一类。
    let profileReturn = 'ask';
    // 窄窗口里搜索框平时收着，点了那颗图标按钮才露出来。
    let profileSearchOpen = false;
    // 这一次重画以后把搜索框填上、拿到焦点（从星图「去校准」带着词过来、点了搜索图标时）。
    let profileSearchReveal = false;
    // 这一次重画是换了目录里的一项：舞台只动不透明度地进来一次。数据重取引起的重画不算。
    let profileArrive = false;
    // 一次确认一件的队列。order：每一件的记号，照这个顺序问（跳过的排到队尾，只在这次打开页面期间算数）；
    // done：这次打开期间答了几件；answering：正在提交的那一件；editingKey、forgettingKey：猜想在改、在等确认遗忘。
    const askState = { order: [], done: 0, answering: null, editingKey: '', forgettingKey: '', landed: false };
    // 清单里展开的那一条（一次只展开一条）。mode：'' 平常、'edit' 在改、'forget' 等确认遗忘。
    // entering：这一次重画是刚点开它（展开的那一块落下来一次）；reveal：这一次重画以后把它挪到看得见的地方。
    const listState = { openKey: '', mode: '', versionsFolded: false, entering: false, reveal: false, busy: false, sitting: null };
    // 健康诊断的小卡：宽窗口里折没折（记在这台设备上）；窄窗口里它平时是一颗圆环，peek 是点开了没有。
    let healthCardFolded = false;
    let healthCardPeek = false;
    let healthCardEntering = false;
    // 她的小圆像：同一位角色只做一颗，重画时把这一颗挪回去。
    const profileFace = { name: null, node: null };
    // 舞台上现在这一页是谁（哪一页、问的是哪一件）：重画以后还是它，才把滚到的地方放回去。
    let profileScrollId = '';

    function isProfileNarrow() {
        return window.matchMedia(PROFILE_NARROW_QUERY).matches;
    }

    function readHealthCardFolded() {
        try {
            return window.localStorage.getItem(HEALTH_CARD_STORAGE_KEY) === 'true';
        } catch (_e) {
            return false;
        }
    }

    // 图标走登记表（16px 细线）；登记表还没加载时先放占位，登记表加载完自己填
    function profileIcon(name, className) {
        const registryName = PROFILE_ICON_NAMES[name] || name;
        const cls = 'nk-icon--sm' + (className ? ' ' + className : '');
        if (window.NekoIcons && typeof window.NekoIcons.create === 'function') {
            return window.NekoIcons.create(registryName, { className: cls });
        }
        const svg = document.createElementNS(SVG_NS, 'svg');
        svg.setAttribute('viewBox', '0 0 24 24');
        svg.setAttribute('class', 'nk-icon ' + cls);
        svg.setAttribute('aria-hidden', 'true');
        svg.setAttribute('data-nk-icon', registryName);
        return svg;
    }

    // 只有字和一个小箭头的入口（「先跳过这一件 ›」「完整诊断 ›」「‹ 返回」）：箭头是登记表的 chev-right / chev-left。
    function profileLink(className, label, onClick, attrs) {
        const back = /(^|\s)profile-back(\s|$)/.test(className);
        const text = el('span', { textContent: label });
        return el('button', Object.assign({
            type: 'button',
            className: 'profile-link ' + className,
            onClick: onClick,
        }, attrs || {}), back ? [profileIcon('back'), text] : [text, profileIcon('next')]);
    }

    // 一段话大概有几个汉字宽：全角的算一个，半角的字母数字算半个。用来定她的话用大字还是小一档。
    function voiceWidth(text) {
        let width = 0;
        Array.from(String(text || '')).forEach(function (ch) {
            width += ch.codePointAt(0) > 0x2e7f ? 1 : 0.5;
        });
        return width;
    }

    // 她的小圆像：和页头下面那一条的小圆像问的是同一处（window.nekoMemoryHer.image）。没有图是一颗星。
    function renderProfileFace(large) {
        const name = activeCharacter;
        if (profileFace.name !== name || !profileFace.node) {
            const node = el('span', { className: 'profile-face', 'aria-hidden': 'true' }, [el('i', { className: 'nk-star' })]);
            const show = function (url) {
                if (!url) return;
                const img = el('img', { alt: '', draggable: 'false' });
                img.addEventListener('load', function () { node.classList.add('has-image'); });
                img.src = url;
                node.appendChild(img);
            };
            if (herImage.name === name) {
                show(herImage.url);
            } else if (window.nekoMemoryHer && typeof window.nekoMemoryHer.image === 'function') {
                Promise.resolve(window.nekoMemoryHer.image(name)).then(function (url) {
                    herImage.name = name;
                    herImage.url = url || '';
                    if (profileFace.node === node) show(herImage.url);
                }).catch(function () {
                    // 取不到图就留着那颗星
                });
            }
            profileFace.name = name;
            profileFace.node = node;
        }
        profileFace.node.classList.toggle('is-large', Boolean(large));
        return profileFace.node;
    }

    // 按 data-profile-focus 找一样东西。记号里可能带着记忆的原文，所以逐个比属性，不拿它拼选择器。
    function findProfileFocus(root, focusKey) {
        if (!focusKey) return null;
        return Array.from(root.querySelectorAll('[data-profile-focus]')).find(function (node) {
            return node.getAttribute('data-profile-focus') === focusKey && !node.disabled;
        }) || null;
    }

    // 把焦点放到这一页签里带这个记号的那样东西上（没有就不动）。
    function focusProfile(focusKey) {
        const panel = document.getElementById('memory-panel-profile');
        const target = panel ? findProfileFocus(panel, focusKey) : null;
        if (target) target.focus({ preventScroll: true });
    }

    // 重画一块：里面有焦点就放回同一样东西上（按 data-profile-focus 认），没写完的输入框里的字也留着
    // （按 data-profile-keep 认）。原来那样东西没了，焦点给清单里展开着的那一行；也没有，就落到这一块自己身上，
    // 不掉回页面顶上。
    function repaintKeeping(container, paint) {
        const active = document.activeElement;
        const inside = Boolean(active && active !== document.body && container.contains(active));
        const holder = inside ? active.closest('[data-profile-focus]') : null;
        const focusKey = holder && container.contains(holder) ? holder.getAttribute('data-profile-focus') : '';
        const kept = {};
        container.querySelectorAll('[data-profile-keep]').forEach(function (field) {
            kept[field.getAttribute('data-profile-keep')] = {
                value: field.value,
                start: field === active ? field.selectionStart : null,
                end: field === active ? field.selectionEnd : null,
            };
        });
        paint();
        container.querySelectorAll('[data-profile-keep]').forEach(function (field) {
            const was = kept[field.getAttribute('data-profile-keep')];
            if (!was) return;
            field.value = was.value;
            if (was.start !== null) field.setSelectionRange(was.start, was.end);
        });
        if (!inside) return;
        (findProfileFocus(container, focusKey)
            || container.querySelector('.profile-item.is-current .profile-row')
            || container).focus({ preventScroll: true });
    }

    // ── 一次确认一件：队列 ──

    function askKeyOf(type, data) {
        if (type === 'correction') {
            return 'c:' + (data.correction_id || [data.index, data.queued_at || '', data.old_text || '', data.new_text || ''].join('|'));
        }
        if (type === 'reflection') return 'r:' + (data.id || data.text || '');
        return 'd:' + [data.kind || '', data.a_id || '', data.b_id || ''].join('|');
    }

    // 等确认的事排成一队：先是矛盾，再是猜想，再是相似（和原来页面上的顺序一样），
    // 被跳过、被点到前面来的照 askState.order 里记的顺序；新冒出来的排在后面。
    function askQueue(memories) {
        const items = [];
        const seen = {};
        const add = function (type, data) {
            let key = askKeyOf(type, data);
            seen[key] = (seen[key] || 0) + 1;
            if (seen[key] > 1) key += '#' + seen[key];
            items.push({ type: type, key: key, data: data });
        };
        (memories.pending_corrections || []).forEach(function (c) { add('correction', c); });
        (memories.pending_reflections || []).forEach(function (r) { add('reflection', r); });
        (memories.near_duplicates || []).forEach(function (d) { add('duplicate', d); });
        const byKey = {};
        items.forEach(function (item) { byKey[item.key] = item; });
        const known = askState.order.filter(function (key) { return byKey[key]; });
        const listed = new Set(known);
        const fresh = items.map(function (item) { return item.key; })
            .filter(function (key) { return !listed.has(key); });
        askState.order = known.concat(fresh);
        return askState.order.map(function (key) { return byKey[key]; });
    }

    function askKindLabel(type) {
        if (type === 'correction') return tr('memory.badgeContradiction', '发现矛盾记忆');
        if (type === 'reflection') return tr('memory.badgeGuess', 'TA 的近期猜想');
        return tr('memory.badgeDuplicate', '高度相似记忆');
    }

    // 「接下来」那几行上写的开头：矛盾写后来的新发现，猜想写猜想，相似写长的那一段。
    function askPreview(item) {
        const data = item.data;
        if (item.type === 'correction') return data.new_text || data.old_text || '';
        if (item.type === 'reflection') return data.text || '';
        return String(data.a_text || '').length >= String(data.b_text || '').length ? data.a_text : data.b_text;
    }

    function focusAskTitle() {
        const title = document.getElementById('memory-attention-title');
        if (title) title.focus({ preventScroll: true });
    }

    // 提交一件的回答。点的那一颗保持原样，别的先不能点；接口、提示条、重取都是 postMutation 原来的那一套。
    // 成了：重取回来的那一次重画里这一件记成答过（见 settleAskAnswer），下一件换上来。没成：放开按钮。
    async function answerAsk(item, action, url, payload, successToast) {
        if (askState.answering) return false;
        const mine = { key: item.key, action: action, accepted: false, seen: null, returned: false };
        askState.answering = mine;
        paintProfile();
        const ok = await postMutation(url, payload, successToast, function () {
            mine.accepted = true;
            mine.seen = overviewData;
        });
        mine.returned = true;
        // 没成：放开按钮。成了的等新的一份清单到了再结算（见 settleAskAnswer），没取回来就记着，按「重试」取到以后再算
        if (askState.answering === mine && !mine.accepted) paintProfile();
        return ok;
    }

    // 正在提交的那一件自己的写入成了、写入以后取的那一份清单也到了，才算答过，进度上多一枚猫爪。
    // 在那以前引来的重画（窗口变窄、别处的写入、几次重取撞在一起）什么都不改：它还在台上，按钮照旧点不动。
    // 没成：走完了就放开按钮。
    function settleAskAnswer() {
        const mine = askState.answering;
        if (!mine) return;
        if (mine.accepted ? overviewData === mine.seen : !mine.returned) return;
        askState.answering = null;
        if (!mine.accepted) return;
        askState.done += 1;
        askState.editingKey = '';
        askState.forgettingKey = '';
        askState.landed = true;
    }

    function skipAsk() {
        if (askState.answering || askState.order.length < 2) return;
        askState.order.push(askState.order.shift());
        askState.editingKey = '';
        askState.forgettingKey = '';
        paintProfile();
        focusAskTitle();
    }

    function bringAskForward(key) {
        if (askState.answering) return;
        askState.order = [key].concat(askState.order.filter(function (k) { return k !== key; }));
        askState.editingKey = '';
        askState.forgettingKey = '';
        paintProfile();
        focusAskTitle();
    }

    // ── 一次确认一件：舞台 ──

    // 进度：答过的是猫爪，当前这一件是大一点的星，后面的是淡的星。
    function renderAskProgress(done, total) {
        const marks = el('span', { className: 'profile-progress-marks', 'aria-hidden': 'true' });
        if (total <= ASK_MARKS_MAX) {
            for (let i = 0; i < total; i += 1) {
                marks.appendChild(el('i', { className: i < done ? 'is-done' : (i === done ? 'is-now' : null) }));
            }
        } else {
            marks.appendChild(el('i', { className: 'is-now' }));
        }
        return el('div', { className: 'profile-progress' }, [
            marks,
            el('span', {
                className: 'profile-progress-text',
                textContent: tr('memory.askProgress', '第 {{i}} 件，共 {{n}} 件', { i: done + 1, n: total }),
            }),
        ]);
    }

    // 可以改的那一格：上面一行写清它是什么、能改，格子是多行输入框，里面是她的字体。
    function renderAskEditBox(keepKey, value, placeholder) {
        const box = el('textarea', {
            className: 'nk-textarea nk-voice profile-hand',
            rows: '2',
            placeholder: placeholder || null,
            'data-profile-keep': keepKey,
            'data-profile-focus': keepKey,
        });
        box.value = value || '';
        const node = el('label', { className: 'profile-merge' }, [
            el('span', { className: 'profile-merge-head' }, [
                profileIcon('pencil'),
                el('span', { className: 'profile-merge-label', textContent: tr('memory.askRemember', 'TA 以后这样记') }),
                el('span', { className: 'profile-merge-hint', textContent: tr('memory.askRememberHint', '可以直接改') }),
            ]),
            box,
        ]);
        return { node: node, box: box };
    }

    // 两段话左右对着放，中间一条竖线。两段都短的时候字大一档。
    function renderAskPair(labelA, textA, labelB, textB) {
        const side = function (label, text, className) {
            return el('div', { className: 'profile-pair-side ' + className }, [
                label ? el('span', { className: 'profile-pair-label', textContent: label }) : null,
                el('p', { className: 'profile-ask-text nk-voice', textContent: text }),
            ]);
        };
        const short = Math.max(voiceWidth(textA), voiceWidth(textB)) <= 12;
        return el('div', { className: 'profile-pair' + (short ? ' is-short' : '') }, [
            side(labelA, textA, 'is-old'),
            side(labelB, textB, 'is-new'),
        ]);
    }

    function askButton(kind, label, focusKey, onClick, attrs) {
        return nkButton(kind, label, Object.assign({ 'data-profile-focus': focusKey, onClick: onClick }, attrs || {}));
    }

    // 点了「遗忘」以后动作那一行原地换成的样子：一句话加「取消」「确认遗忘」。不弹窗。
    // Esc 和「取消」回到原样。「确认遗忘」落在刚才「遗忘」的位置上，连着点的第二下不算数。
    // size：两颗按钮多大（清单里是小号 'sm'，舞台上回答的那一行是平常大小，不传）。
    function renderForgetConfirm(focusBase, onCancel, onConfirm, size) {
        const row = el('div', {
            className: 'profile-acts profile-acts-confirm',
            role: 'group',
            'aria-label': tr('memory.forgetConfirmBtn', '确认遗忘'),
            onKeydown: function (event) {
                // onCancel 说 false：已经在办了、收不回来，这一下 Escape 留给外面那一层（抽屉照样关得掉）
                if (event.key !== 'Escape' || onCancel() === false) return;
                event.preventDefault();
                event.stopPropagation();
            },
        }, [
            el('p', { className: 'profile-warn' }, [
                el('i', { className: 'profile-dot is-danger', 'aria-hidden': 'true' }),
                el('span', {
                    textContent: tr('memory.forgetConfirmHint', '遗忘后，{{name}} 不会再记得这件事', { name: activeCharacter }),
                }),
            ]),
            el('span', { className: 'profile-acts-end' }, [
                nkButton('ghost', tr('memory.cancel', '取消'), {
                    size: size,
                    'data-profile-focus': focusBase + ':forget-cancel',
                    onClick: onCancel,
                }),
                nkButton('danger', tr('memory.forgetConfirmBtn', '确认遗忘'), {
                    size: size,
                    'data-profile-focus': focusBase + ':forget-confirm',
                    onClick: function (event) {
                        if (event.detail > 1) return;
                        onConfirm();
                    },
                }),
            ]),
        ]);
        return row;
    }

    // 矛盾：之前的印象、后来的新发现、一个可以改的合并结果；「按新的更新」是点亮的那一颗。
    function buildAskCorrection(item) {
        const c = item.data;
        const edit = renderAskEditBox(
            'ask:' + item.key + ':merge',
            c.new_text || c.old_text || '',
            tr('memory.mergeTextPlaceholder', '也可以直接修改成你想让 TA 记住的话...')
        );
        const basePayload = {
            character_name: activeCharacter,
            correction_index: c.index,
            correction_id: c.correction_id || null,
            expected_old_text: c.old_text || '',
            expected_new_text: c.new_text || '',
            expected_entity: c.entity || 'master',
            expected_scope: c.scope || '',
            expected_queued_at: c.queued_at || '',
        };
        return {
            when: c.queued_at
                ? tr('memory.askFoundOn', '{{date}}发现', { date: formatDayLabel(c.queued_at) })
                : '',
            content: [
                renderAskPair(
                    tr('memory.oldImpression', '之前的印象'), c.old_text,
                    tr('memory.newDiscovery', '后来的新发现'), c.new_text
                ),
                edit.node,
            ],
            acts: [
                askButton('primary', tr('memory.actionKeepNew', '按新的更新'), 'ask:keep_new', function () {
                    answerAsk(item, 'keep_new', '/api/memory/correction/resolve', Object.assign({}, basePayload, {
                        action: 'keep_new',
                        merged_text: edit.box.value.trim() || c.new_text,
                    }), tr('memory.correctionResolvedToast', '已更新记忆'));
                }),
                askButton('secondary', tr('memory.actionKeepOld', '保留原来的'), 'ask:keep_old', function () {
                    answerAsk(item, 'keep_old', '/api/memory/correction/resolve', Object.assign({}, basePayload, {
                        action: 'keep_old',
                    }), tr('memory.correctionKeptOldToast', '已保留原印象'));
                }),
                askButton('secondary', tr('memory.actionMerge', '按编辑框合并'), 'ask:merge', function () {
                    answerAsk(item, 'merge', '/api/memory/correction/resolve', Object.assign({}, basePayload, {
                        action: 'merge',
                        merged_text: edit.box.value.trim(),
                    }), tr('memory.correctionResolvedToast', '已更新记忆'));
                }),
            ],
        };
    }

    // 猜想：「确实如此」是点亮的那一颗；「不太对，改一下」原地变成可以改的输入框加保存、取消；「遗忘」要先确认。
    function buildAskReflection(item) {
        const r = item.data;
        const editing = askState.editingKey === item.key;
        const edit = editing ? renderAskEditBox('ask:' + item.key + ':edit', r.text || '') : null;
        const content = [
            el('p', {
                className: 'profile-ask-text profile-guess nk-voice' + (voiceWidth(r.text) > 30 ? ' is-long' : ''),
                textContent: r.text,
            }),
        ];
        if (edit) content.push(edit.node);
        const repaint = function (focusKey) {
            paintProfile();
            focusProfile(focusKey);
        };
        let acts;
        if (askState.forgettingKey === item.key) {
            acts = [renderForgetConfirm('ask', function () {
                askState.forgettingKey = '';
                repaint('ask:forget');
            }, function () {
                answerAsk(item, 'forget', '/api/memory/reflection/review', {
                    character_name: activeCharacter,
                    reflection_id: r.id,
                    decision: 'forget',
                }, tr('memory.forgottenToast', '已遗忘该条记忆'));
            })];
        } else {
            const forget = askButton('danger', tr('memory.actionForget', '遗忘'), 'ask:forget', function () {
                askState.forgettingKey = item.key;
                repaint('ask:forget-cancel');
            }, { className: 'nk-btn nk-btn--danger profile-acts-last' });
            acts = editing ? [
                askButton('primary', tr('memory.saveAndConfirm', '保存并确认'), 'ask:save', function () {
                    answerAsk(item, 'save', '/api/memory/reflection/review', {
                        character_name: activeCharacter,
                        reflection_id: r.id,
                        decision: 'confirm',
                        edited_text: edit.box.value.trim(),
                    }, tr('memory.reflectionConfirmedToast', '已确认这条印象'));
                }),
                askButton('ghost', tr('memory.cancel', '取消'), 'ask:edit-cancel', function () {
                    askState.editingKey = '';
                    repaint('ask:edit');
                }),
                forget,
            ] : [
                askButton('primary', tr('memory.actionConfirmGuess', '确实如此'), 'ask:confirm', function () {
                    answerAsk(item, 'confirm', '/api/memory/reflection/review', {
                        character_name: activeCharacter,
                        reflection_id: r.id,
                        decision: 'confirm',
                    }, tr('memory.reflectionConfirmedToast', '已确认这条印象'));
                }),
                askButton('secondary', tr('memory.actionEditGuess', '不太对，改一下'), 'ask:edit', function () {
                    askState.editingKey = item.key;
                    repaint('ask:' + item.key + ':edit');
                    // 圆盘内只滚动题目区，保留输入焦点，同时露出保存和取消。
                    const stage = document.querySelector('#memory-panel-profile .profile-stage');
                    const actions = stage?.querySelector('.profile-ask-acts');
                    if (actions && stage.scrollHeight > stage.clientHeight) {
                        const fade = parseFloat(getComputedStyle(stage).getPropertyValue('--orbit-edge')) || 0;
                        const below = actions.getBoundingClientRect().bottom - stage.getBoundingClientRect().bottom + fade;
                        if (below > 0) stage.scrollTop += Math.ceil(below);
                    }
                }),
                forget,
            ];
        }
        return {
            when: r.created_at
                ? tr('memory.askGuessedOn', '{{date}}的猜想', { date: formatDayLabel(r.created_at) })
                : '',
            content: content,
            acts: acts,
        };
    }

    // 相似：两段原文、一个可以改的合并结果（默认是长的那一段）、「合并为一条」。
    function buildAskDuplicate(item) {
        const dup = item.data;
        const textA = dup.a_text || '';
        const textB = dup.b_text || '';
        const edit = renderAskEditBox('ask:' + item.key + ':merge', textA.length >= textB.length ? textA : textB);
        return {
            when: '',
            content: [renderAskPair('', textA, '', textB), edit.node],
            acts: [
                askButton('primary', tr('memory.actionMergeDuplicate', '合并为一条'), 'ask:merge_duplicate', function () {
                    answerAsk(item, 'merge_duplicate', '/api/memory/duplicate/merge', {
                        character_name: activeCharacter,
                        kind: dup.kind,
                        entity: dup.entity,
                        keep_id: dup.a_id,
                        drop_id: dup.b_id,
                        merged_text: edit.box.value.trim(),
                    }, tr('memory.mergedDuplicateToast', '已合并相似记忆'));
                }),
            ],
        };
    }

    // 「接下来」：最多三行（哪一种加开头的字，放不下省略，指针移上去滚动着露出来），点一行先看那一件。
    function renderAskNext(queue, busy) {
        const rest = queue.slice(1);
        const shown = rest.slice(0, ASK_NEXT_ROWS);
        const list = el('ol', { className: 'profile-next-list' }, shown.map(function (item) {
            const text = el('span', { className: 'profile-next-text nk-voice', textContent: askPreview(item) });
            const row = el('button', {
                type: 'button',
                className: 'profile-next-row',
                disabled: busy,
                onClick: function () { bringAskForward(item.key); },
            }, [
                el('span', { className: 'profile-next-kind', textContent: askKindLabel(item.type) }),
                text,
            ]);
            if (window.NekoUI && typeof window.NekoUI.attachMarquee === 'function') {
                window.NekoUI.attachMarquee(text, row);
            }
            return el('li', {}, [row]);
        }));
        return el('section', { className: 'profile-next' }, [
            el('h3', { className: 'profile-next-cap' }, [
                el('span', {
                    textContent: rest.length
                        ? tr('memory.askUpNext', '接下来')
                        : tr('memory.askLast', '这是最后一件'),
                }),
                rest.length > shown.length
                    ? el('span', {
                        className: 'profile-next-more',
                        textContent: tr('memory.askMore', '还有 {{n}} 件', { n: rest.length - shown.length }),
                    })
                    : null,
            ]),
            shown.length ? list : null,
        ]);
    }

    function renderAskStage(queue) {
        const item = queue[0];
        const busy = Boolean(askState.answering);
        const built = item.type === 'correction'
            ? buildAskCorrection(item)
            : (item.type === 'reflection' ? buildAskReflection(item) : buildAskDuplicate(item));
        // 刚点完的那一下：点的那一颗保持原样（主按钮还亮着），别的在下一件换上来之前不能点。
        if (busy) {
            const pressed = 'ask:' + askState.answering.action;
            built.acts.forEach(function (node) {
                const buttons = node.matches('button') ? [node] : Array.from(node.querySelectorAll('button'));
                buttons.forEach(function (button) {
                    const mine = button.getAttribute('data-profile-focus') === pressed
                        || (askState.answering.action === 'forget'
                            && button.getAttribute('data-profile-focus') === 'ask:forget-confirm');
                    if (mine) button.setAttribute('aria-busy', 'true');
                    else button.disabled = true;
                });
            });
        }
        return el('section', {
            className: 'profile-ask',
            'data-ask-kind': item.type,
            'aria-labelledby': 'memory-attention-title',
        }, [
            el('header', { className: 'profile-ask-head' }, [
                renderAskProgress(askState.done, askState.done + queue.length),
                queue.length > 1 && !busy
                    ? profileLink('profile-skip', tr('memory.askSkip', '先跳过这一件'), skipAsk, {
                        'data-profile-focus': 'ask:skip',
                    })
                    : null,
            ]),
            el('div', { className: 'profile-ask-body' }, [
                el('article', { className: 'profile-ask-item' }, [
                    el('header', { className: 'profile-ask-kind' }, [
                        renderProfileFace(false),
                        el('h3', {
                            id: 'memory-attention-title',
                            className: 'profile-ask-kind-name',
                            tabindex: -1,
                            textContent: askKindLabel(item.type),
                        }),
                        built.when ? el('span', { className: 'profile-ask-when', textContent: built.when }) : null,
                    ]),
                    el('div', { className: 'profile-ask-content' }, built.content),
                ]),
                el('footer', { className: 'profile-ask-acts' }, built.acts),
            ]),
            renderAskNext(queue, busy),
        ]);
    }

    // ── 没有等确认的事 ──

    function allProfileEntries(memories) {
        const groups = memories.groups || {};
        return PROFILE_GROUPS.reduce(function (all, key) { return all.concat(groups[key] || []); }, []);
    }

    // 标题、她的一句话、三个数、「TA 记得最牢的」几条。数取不到的那一个不摆。
    function renderClearStage(memories) {
        const stats = (overviewData.imprint && overviewData.imprint.stats) || {};
        const all = allProfileEntries(memories);
        const live = all.filter(function (m) { return !m.suppress && !m.permanent_suppression && !m.archived; });
        const pinned = live.filter(function (m) { return m.user_pinned; });
        const picks = pinned.concat(live.filter(function (m) { return !m.user_pinned && Number(m.strength || 1) >= 3; }))
            .slice(0, KEEPSAKE_ROWS);
        // 右端那颗「看「某一类」全部」去的是清单里的一类（这几条里第一条住的那一类），写的就是那一类的名字和条数
        const seeAllKey = ['about_you', 'relationship', 'growth'].find(function (key) {
            return ((memories.groups || {})[key] || []).indexOf(picks[0]) >= 0;
        }) || 'about_you';
        const seeAllCount = ((memories.groups || {})[seeAllKey] || []).length;
        const seeAllGroup = {
            about_you: tr('memory.groupAboutYou', '关于你'),
            relationship: tr('memory.groupRelationship', '我们的关系与回忆'),
            growth: tr('memory.groupGrowth', '因你而成长的 TA'),
        }[seeAllKey];
        const cleared = askState.done > 0;
        const figures = [
            [stats.imprint_persona_count, tr('memory.statImprintPersona', '刻进心里的了解')],
            [stats.confirmed_reflections_count, tr('memory.askConfirmedCount', '经你确认过')],
            [memories.groups ? all.filter(function (m) { return m.user_pinned; }).length : null, tr('memory.badgePinned', '已牢记')],
        ].filter(function (figure) { return Number.isFinite(Number(figure[0])) && figure[0] !== null && figure[0] !== ''; });
        const paws = cleared && askState.done <= ASK_MARKS_MAX
            ? el('span', { className: 'profile-progress-marks profile-clear-paws', 'aria-hidden': 'true' },
                Array.from({ length: askState.done }, function () { return el('i', { className: 'is-done' }); }))
            : null;
        return el('section', { className: 'profile-clear', 'aria-labelledby': 'memory-attention-title' }, [
            el('div', { className: 'profile-clear-top' }, [
                paws,
                el('h2', {
                    id: 'memory-attention-title',
                    className: 'profile-clear-title',
                    tabindex: -1,
                    textContent: cleared
                        ? tr('memory.askClearedTitle', '{{n}} 件都确认好了', { n: askState.done })
                        : tr('memory.askNoneTitle', '没有等你确认的事'),
                }),
                el('div', { className: 'profile-clear-say' }, [
                    renderProfileFace(true),
                    el('p', {
                        className: 'nk-bubble',
                        textContent: cleared
                            ? tr('memory.askClearedSay', '谢谢你，这下我记得更准了')
                            : tr('memory.askNoneSay', '现在没有拿不准的事啦，想起什么再告诉我'),
                    }),
                ]),
                figures.length ? el('dl', { className: 'profile-figures' }, figures.map(function (figure) {
                    return el('div', { className: 'profile-figure' }, [
                        el('dd', { textContent: String(figure[0]) }),
                        el('dt', { textContent: figure[1] }),
                    ]);
                })) : null,
            ]),
            picks.length ? el('div', { className: 'profile-keepsake' }, [
                el('header', { className: 'profile-keepsake-cap' }, [
                    el('h3', { textContent: tr('memory.askKeepsake', 'TA 记得最牢的') }),
                    profileLink('profile-more', tr('memory.askSeeAll', '看「{{group}}」全部 {{n}} 条', { group: seeAllGroup, n: seeAllCount }), function () {
                        openProfileView(seeAllKey);
                    }),
                ]),
                el('ol', { className: 'profile-list' }, picks.map(function (entry) {
                    return renderEntryRow(entry, { jump: true });
                })),
            ]) : null,
        ]);
    }

    // ── 清单：一条一行 ──

    function entryKeyOf(item) {
        return (item.kind || 'persona') + ':' + (item.id || '');
    }

    // 清单现在看的是哪一份：某个词的搜索结果，或者四类里的一类。相近记忆记着自己是在哪一份里出来的，
    // 换一个词搜就是另一份，上一个词带出来的不跟过来。
    function listViewKey() {
        return searchQuery ? 'search:' + searchQuery : activeProfileFilter;
    }

    function renderEntryStars(item) {
        const strength = Math.max(1, Math.min(3, Number(item.strength || 1)));
        const label = tr('memory.strengthHint', '记忆深刻度') + ' ' + strength + ' / 3';
        const stars = el('span', { className: 'profile-row-stars', role: 'img', 'aria-label': label, title: label });
        for (let i = 0; i < strength; i += 1) stars.appendChild(el('i', { className: 'nk-star' }));
        return stars;
    }

    // 日子旁边的记号：已牢记（带猫爪）、暂不提起或已自动退役、已归档或角色初始设定。
    function renderEntryFlags(item) {
        const flag = function (text) { return el('span', { className: 'profile-flag', textContent: text }); };
        const flags = [];
        if (item.user_pinned) {
            flags.push(el('span', { className: 'profile-flag' }, [
                el('i', { className: 'profile-paw', 'aria-hidden': 'true' }),
                el('span', { textContent: tr('memory.badgePinned', '已牢记') }),
            ]));
        }
        if (item.permanent_suppression) {
            flags.push(flag(tr('memory.badgePermanentlyRetired', '已自动退役')));
        } else if (item.suppress) {
            flags.push(flag(tr('memory.badgeSuppressed', '暂不提起')));
        }
        if (item.archived) {
            flags.push(flag(tr('memory.badgeArchived', '已归档')));
        } else if (item.protected) {
            flags.push(flag(tr('memory.badgeCardProtected', '角色初始设定')));
        }
        return flags;
    }

    function toggleEntry(key) {
        if (listState.busy) return;
        const opening = listState.openKey !== key;
        listState.openKey = opening ? key : '';
        listState.mode = '';
        listState.versionsFolded = false;
        listState.entering = opening;
        paintProfile();
    }

    // 换一种样子（平常、在改、等确认遗忘）以后把焦点放到指定的那样东西上。
    // 每换一次样子都是新的一回（sitting）：写入回来时只收起它自己那一回，后来又点开的不碰。
    function setEntryMode(mode, focusKey) {
        listState.mode = mode;
        listState.sitting = {};
        paintProfile();
        focusProfile(focusKey);
    }

    // 同一时间只让一个写入在路上：连着点第二下不再发一次。
    // work 拿到一个 held()：锁还在不在它手里。中间换过角色就不在了（换走又换回来也一样），那时页面上的事不归它管。
    async function runEntryWrite(work) {
        if (listState.busy) return false;
        // 锁认得是谁上的：换了角色锁会被清掉，上一位没走完的那次写入回来时，不能把新角色正拿着的锁放开
        const mine = {};
        listState.busy = mine;
        try {
            return await work(function () { return listState.busy === mine; });
        } finally {
            if (listState.busy === mine) listState.busy = null;
        }
    }

    function entryScope(item) {
        return {
            subject_kind: item.subject_kind || '',
            subject_id: item.subject_id || '',
            scope: item.scope || '',
        };
    }

    function saveEntryEdit(item, nextText, anchor) {
        if (!nextText) return Promise.resolve(false);
        return runEntryWrite(async function (held) {
            const targetChar = activeCharacter;
            const sitting = listState.sitting;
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
            if (ok && held()) {
                if (listState.sitting === sitting) listState.mode = '';
                paintProfile();
                checkRelatedMemoriesAfterMutation(item.kind, item.id, item.text || nextText, targetChar, entryScope(item), anchor);
            }
            return ok;
        });
    }

    function forgetEntry(item, anchor) {
        return runEntryWrite(async function (held) {
            const targetChar = activeCharacter;
            const sitting = listState.sitting;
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
            if (!held()) return ok;
            if (listState.sitting === sitting) listState.mode = '';
            if (ok && listState.openKey === entryKeyOf(item)) {
                listState.openKey = '';
                listState.mode = '';
            }
            paintProfile();
            if (ok) {
                checkRelatedMemoriesAfterMutation(item.kind, item.id, item.text, targetChar, entryScope(item), anchor);
            }
            return ok;
        });
    }

    // 历史版本：一版一行，每一版能「恢复此版」。默认摊开，标题那一行能把它收起来。
    function renderEntryVersions(item, key) {
        const versions = Array.isArray(item.version_history) ? item.version_history : [];
        if (!versions.length) return null;
        const folded = listState.versionsFolded;
        const list = el('ul', { className: 'profile-versions-list', hidden: folded }, versions.slice().reverse().map(function (vh) {
            return el('li', {}, [
                el('span', { className: 'profile-versions-text nk-voice', textContent: vh.text }),
                vh.replaced_at
                    ? el('span', { className: 'profile-versions-date', textContent: formatDayLabel(vh.replaced_at) })
                    : null,
                nkButton('secondary', tr('memory.actionRestoreVersion', '恢复此版'), {
                    size: 'sm',
                    onClick: function () {
                        runEntryWrite(function () {
                            return postMutation('/api/memory/persona/restore_version', {
                                character_name: activeCharacter,
                                entity: item.entity,
                                entry_id: item.id,
                                version_index: vh.index,
                                expected_text: vh.text || '',
                                expected_replaced_at: vh.replaced_at || '',
                            }, tr('memory.restoredVersionToast', '已恢复为该历史版本'));
                        });
                    },
                }),
            ]);
        }));
        return el('div', { className: 'profile-versions' }, [
            el('button', {
                type: 'button',
                className: 'profile-versions-toggle',
                'aria-expanded': folded ? 'false' : 'true',
                'data-profile-focus': 'versions:' + key,
                onClick: function () {
                    listState.versionsFolded = !folded;
                    paintProfile();
                },
            }, [
                el('span', {
                    textContent: tr('memory.viewHistoryVersions', '查看历史版本 ({{count}})', { count: versions.length }),
                }),
                profileIcon('caret', 'profile-caret'),
            ]),
            list,
        ]);
    }

    // 一条记忆上的全部动作。只有长期印象那一类有「牢记」「最近别提」；已自动退役的没有「修改」和这两样。
    function renderEntryActions(item, key) {
        const retired = Boolean(item.permanent_suppression);
        const flags = item.kind === 'persona' && !retired;
        const act = function (kind, label, name, onClick, className) {
            return nkButton(kind, label, {
                size: 'sm',
                className: 'nk-btn nk-btn--' + kind + ' nk-btn--sm' + (className ? ' ' + className : ''),
                'data-profile-focus': 'act:' + key + ':' + name,
                onClick: onClick,
            });
        };
        return el('div', { className: 'profile-acts' }, [
            retired ? null : act('tonal', tr('memory.actionEdit', '修改'), 'edit', function () {
                setEntryMode('edit', 'edit:' + key);
            }),
            flags ? act('secondary', item.user_pinned
                ? tr('memory.actionUnpin', '取消牢记')
                : tr('memory.actionPin', '牢记'), 'pin', function () {
                runEntryWrite(function () {
                    return postMutation('/api/memory/persona/flags', {
                        character_name: activeCharacter,
                        entity: item.entity,
                        entry_id: item.id,
                        user_pinned: !item.user_pinned,
                    }, item.user_pinned
                        ? tr('memory.unpinnedToast', '已取消牢记')
                        : tr('memory.pinnedToast', '已标记为牢记'));
                });
            }) : null,
            flags ? act('secondary', item.suppress
                ? tr('memory.actionUnsuppress', '恢复提及')
                : tr('memory.actionSuppress', '最近别提'), 'suppress', function () {
                runEntryWrite(function () {
                    return postMutation('/api/memory/persona/flags', {
                        character_name: activeCharacter,
                        entity: item.entity,
                        entry_id: item.id,
                        suppress: !item.suppress,
                    }, item.suppress
                        ? tr('memory.unsuppressedToast', '已恢复提及')
                        : tr('memory.suppressedToast', '已设为最近别提'));
                });
            }) : null,
            act('secondary', tr('memory.actionWhyRemember', '为什么这么记？'), 'why', function () {
                openLineageDrawer(item);
            }),
            act('danger', tr('memory.actionForget', '遗忘'), 'forget', function () {
                setEntryMode('forget', 'act:' + key + ':forget-cancel');
            }, 'profile-acts-last'),
        ]);
    }

    // 相近的记忆：改完或忘掉一条以后，就地列在那一条下面。每一行能看来由、能忘掉（也要先确认）。
    function renderRelatedBlock() {
        const context = relatedCheckContext;
        const forgetRelated = function (relItem) {
            runEntryWrite(async function () {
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
                // 等结果的时候可能已经换成另一条带出来的那一份了：那一份的确认不归这里管
                if (targetChar !== activeCharacter || relatedCheckContext !== context) return ok;
                // 等结果的时候人可能已经点了另一条的「遗忘」：那一条的确认留着
                if (context.forgetting === entryKeyOf(relItem)) context.forgetting = '';
                if (ok) {
                    relatedCheckContext.items = relatedCheckContext.items.filter(function (x) {
                        return !(x.kind === relItem.kind && x.id === relItem.id);
                    });
                }
                paintProfile();
                return ok;
            });
        };
        const setForgetting = function (key, focusKey) {
            context.forgetting = key;
            paintProfile();
            focusProfile(focusKey);
        };
        return el('div', { className: 'profile-related', id: 'memory-related-check-banner' }, [
            el('p', {
                className: 'profile-related-title',
                textContent: tr(
                    'memory.relatedCheckTitle',
                    '发现还有 {{count}} 条相近记忆也提到了相关内容，要不要顺便一起看看？',
                    { count: context.items.length }
                ),
            }),
            el('ul', { className: 'profile-related-list' }, context.items.map(function (relItem) {
                const key = entryKeyOf(relItem);
                const base = 'related:' + key;
                if (context.forgetting === key) {
                    return el('li', { className: 'is-confirming' }, [
                        renderForgetConfirm(base, function () {
                            setForgetting('', base + ':forget');
                        }, function () {
                            forgetRelated(relItem);
                        }, 'sm'),
                    ]);
                }
                return el('li', {}, [
                    el('span', { className: 'profile-related-text nk-voice', textContent: relItem.text }),
                    nkButton('secondary', tr('memory.actionWhyRemember', '为什么这么记？'), {
                        size: 'sm',
                        'data-profile-focus': base + ':why',
                        onClick: function () { openLineageDrawer(relItem); },
                    }),
                    nkButton('danger', tr('memory.actionForget', '遗忘'), {
                        size: 'sm',
                        'data-profile-focus': base + ':forget',
                        onClick: function () { setForgetting(key, base + ':forget-cancel'); },
                    }),
                ]);
            })),
            el('div', { className: 'profile-acts' }, [
                nkButton('ghost', tr('memory.relatedCheckDismiss', '知道了'), {
                    size: 'sm',
                    'data-profile-focus': 'related:dismiss',
                    onClick: function () {
                        // 还在路上的那一次检查也不要了：不然关掉以后又冒出来
                        relatedRequestId += 1;
                        listRelatedMemories(null);
                    },
                }),
            ]),
        ]);
    }

    function hasRelated(viewKey) {
        const context = relatedCheckContext;
        return Boolean(context && Array.isArray(context.items) && context.items.length
            && context.anchor && context.anchor.view === viewKey);
    }

    // 清单里的一行。平常只有星级、正文（她的字体，可以选中）、哪天记下的；点一行才展开，
    // 展开的那一行下面是历史版本和全部动作。只读的行（已归档、角色初始设定）展不开，没有动作。
    // options.jump：这一行摆在别处（「TA 记得最牢的」），点了去清单里它那一类把它展开。
    // options.anchor：这一行在清单里的位置，改完、忘掉以后相近的记忆就列在这里。
    function renderEntryRow(item, options) {
        const opts = options || {};
        const key = entryKeyOf(item);
        const readOnly = Boolean(item.protected) || Boolean(item.archived);
        const retired = Boolean(item.permanent_suppression);
        const canOpen = !readOnly && Boolean(item.id);
        const open = canOpen && !opts.jump && listState.openKey === key;
        const mode = open ? listState.mode : '';
        const related = !opts.jump && hasRelated(opts.anchor && opts.anchor.view) && relatedCheckContext.anchor.key === key;

        const when = el('span', { className: 'profile-row-when' }, [
            item.created_at ? el('span', {
                className: 'profile-row-date',
                textContent: open
                    ? tr('memory.starMapNotedOn', '{{date}}记下', { date: formatDayLabel(item.created_at) })
                    : formatDayLabel(item.created_at),
            }) : null,
        ].concat(renderEntryFlags(item)));
        const head = [
            readOnly ? el('span', { className: 'profile-row-stars' }) : renderEntryStars(item),
            mode === 'edit' ? null : el('span', { className: 'profile-row-text nk-voice', textContent: item.text }),
            mode === 'edit' ? null : when,
        ];
        let row;
        if (canOpen && mode !== 'edit') {
            const activate = function () {
                if (opts.jump) jumpToEntry(item);
                else toggleEntry(key);
            };
            row = el('div', {
                className: 'profile-row',
                role: 'button',
                tabindex: 0,
                'aria-expanded': opts.jump ? null : (open ? 'true' : 'false'),
                'data-profile-focus': 'row:' + key,
                onClick: function () {
                    // 在拖选她的话，不是点这一行
                    const picked = window.getSelection();
                    if (picked && !picked.isCollapsed && row.contains(picked.anchorNode)) return;
                    activate();
                },
                onKeydown: function (event) {
                    if (event.target !== row || (event.key !== 'Enter' && event.key !== ' ')) return;
                    event.preventDefault();
                    activate();
                },
            }, head);
        } else {
            row = el('div', { className: 'profile-row is-static' }, head);
        }

        const node = el('li', {
            className: 'profile-item'
                + (open ? ' is-current' : '')
                + (mode === 'edit' ? ' is-editing' : '')
                + ((item.suppress || retired) ? ' is-quiet' : ''),
            'data-entry-key': key,
        }, [row]);

        if (mode === 'edit') {
            const editArea = el('textarea', {
                className: 'nk-textarea nk-voice profile-hand profile-edit',
                rows: '2',
                'aria-label': tr('memory.actionEdit', '修改'),
                'data-profile-keep': 'edit:' + key,
                'data-profile-focus': 'edit:' + key,
            });
            editArea.value = item.text || '';
            node.appendChild(el('div', { className: 'profile-open' }, [
                editArea,
                el('div', { className: 'profile-acts' }, [
                    nkButton('tonal', tr('memory.save', '保存'), {
                        size: 'sm',
                        'data-profile-focus': 'act:' + key + ':save',
                        onClick: function () { saveEntryEdit(item, editArea.value.trim(), opts.anchor); },
                    }),
                    nkButton('ghost', tr('memory.cancelSwitch', '取消'), {
                        size: 'sm',
                        'data-profile-focus': 'act:' + key + ':edit-cancel',
                        onClick: function () { setEntryMode('', 'act:' + key + ':edit'); },
                    }),
                ]),
            ]));
        } else if (open) {
            node.appendChild(el('div', { className: 'profile-open' + (listState.entering ? ' is-entering' : '') }, [
                retired ? el('p', {
                    className: 'profile-note',
                    textContent: tr('memory.permanentlyRetiredNote', '该条印象已由自动整理退役，不会再被提起。'),
                }) : null,
                renderEntryVersions(item, key),
                mode === 'forget'
                    ? renderForgetConfirm('act:' + key, function () {
                        setEntryMode('', 'act:' + key + ':forget');
                    }, function () {
                        forgetEntry(item, opts.anchor);
                    }, 'sm')
                    : renderEntryActions(item, key),
            ]));
        }
        if (related) node.appendChild(renderRelatedBlock());
        return node;
    }

    function jumpToEntry(item) {
        const groups = overviewData.memories.groups || {};
        const key = entryKeyOf(item);
        const home = PROFILE_GROUPS.find(function (group) {
            return (groups[group] || []).some(function (entry) { return entryKeyOf(entry) === key; });
        }) || 'about_you';
        openProfileView(home, key);
    }

    // 一份清单。相近的记忆有地方挂就挂在那一条下面；那一条已经忘掉了，就在它原来的位置单列一块。
    function renderEntryList(items, viewKey) {
        const list = el('ol', { className: 'profile-list' });
        const related = hasRelated(viewKey);
        const anchor = related ? relatedCheckContext.anchor : null;
        const anchored = related && items.some(function (item) { return entryKeyOf(item) === anchor.key; });
        const loose = function () {
            return el('li', { className: 'profile-item is-related-only' }, [renderRelatedBlock()]);
        };
        items.forEach(function (item, index) {
            if (related && !anchored && index === Math.min(anchor.index, items.length)) list.appendChild(loose());
            list.appendChild(renderEntryRow(item, { anchor: { view: viewKey, key: entryKeyOf(item), index: index } }));
        });
        if (related && !anchored && anchor.index >= items.length) list.appendChild(loose());
        return list;
    }

    function renderProfileEmpty(text, role) {
        return el('div', { className: 'profile-empty', role: role || null }, [
            el('i', { className: 'nk-star', 'aria-hidden': 'true' }),
            el('p', { textContent: text }),
        ]);
    }

    // 「禁提边界」这一类：添加一个话题、不再提起的话题（每个能解除）、暂不提起的记忆（清单的行）。
    function renderDirectives(memories) {
        const directives = memories.directives || [];
        const suppressed = memories.suppressed || [];
        const input = el('input', {
            type: 'text',
            maxlength: '40',
            placeholder: tr('memory.directivePlaceholder', '输入希望 TA 别再提的话题（2-40字）...'),
            'aria-label': tr('memory.directivePlaceholder', '输入希望 TA 别再提的话题（2-40字）...'),
            'data-profile-keep': 'directive-input',
            'data-profile-focus': 'directive-input',
        });

        async function submitDirective() {
            const sent = input.value;
            const term = sent.trim();
            if (term.length < 2) {
                showToast(tr('memory.directiveTooShort', '请输入 2 到 40 个字的话题'), true);
                return;
            }
            const targetChar = activeCharacter;
            const ok = await runEntryWrite(function () {
                return postMutation('/api/memory/directive/add', {
                    character_name: targetChar,
                    term: term,
                    language: getUiLanguage(),
                }, tr('memory.directiveAddedToast', '已添加禁提边界'));
            });
            if (ok && targetChar === activeCharacter) {
                // 这时候页面已经重画过了，输入框是新的那一个。等结果的时候又写了别的，就留着
                const field = document.querySelector('#memory-panel-profile [data-profile-keep="directive-input"]');
                if (field && field.value === sent) field.value = '';
            }
        }

        const node = el('div', { className: 'profile-rules' }, [
            el('form', {
                className: 'profile-rules-add',
                onSubmit: function (event) {
                    event.preventDefault();
                    submitDirective();
                },
            }, [
                el('label', { className: 'nk-field nk-field--row' }, [input]),
                nkButton('tonal', tr('memory.directiveAddBtn', '添加边界'), {
                    type: 'submit',
                    size: 'sm',
                    'data-profile-focus': 'directive-add',
                }),
            ]),
        ]);
        // 刚忘掉最后一条暂不提起的记忆时，它的相近记忆还列在这里
        const quiet = suppressed.length > 0 || hasRelated('directives');
        if (!directives.length && !quiet) {
            node.appendChild(renderProfileEmpty(tr('memory.noDirectivesYet', '当前没有禁提话题或暂不提及的记忆。')));
            return node;
        }
        if (directives.length) {
            node.appendChild(el('h3', {
                className: 'profile-rules-heading',
                textContent: tr('memory.directiveTopicsHeading', '不再提起的话题'),
            }));
            node.appendChild(el('ul', { className: 'profile-topics' }, directives.map(function (d) {
                return el('li', {}, [
                    el('span', { className: 'profile-topics-term', textContent: d.term }),
                    nkButton('secondary', tr('memory.directiveRemoveBtn', '解除'), {
                        size: 'sm',
                        'data-profile-focus': 'directive-remove:' + d.term,
                        onClick: function () {
                            runEntryWrite(function () {
                                return postMutation('/api/memory/directive/remove', {
                                    character_name: activeCharacter,
                                    term: d.term,
                                }, tr('memory.directiveRemovedToast', '已解除禁提边界'));
                            });
                        },
                    }),
                ]);
            })));
        }
        if (quiet) {
            node.appendChild(el('h3', {
                className: 'profile-rules-heading',
                textContent: tr('memory.directiveQuietHeading', '暂不提起的记忆'),
            }));
            node.appendChild(renderEntryList(suppressed, 'directives'));
        }
        return node;
    }

    // 搜索：回车生效，框里左端那颗放大镜也是提交的按钮。把框删空就退出搜索。
    function renderSearchForm() {
        const input = el('input', {
            id: 'memory-search-input',
            type: 'search',
            'aria-label': tr('memory.searchFooterLabel', '按关键词查找某段记忆'),
            placeholder: tr('memory.searchFooterLabel', '按关键词查找某段记忆'),
            'data-profile-keep': 'search',
            'data-profile-focus': 'search',
            onInput: function () {
                if (!input.value && searchQuery) runSearch('');
            },
        });
        input.value = searchQuery;
        return el('form', {
            className: 'profile-search',
            role: 'search',
            onSubmit: function (event) {
                event.preventDefault();
                runSearch(input.value);
            },
        }, [
            el('div', { className: 'nk-field nk-field--row profile-search-field' }, [
                el('button', {
                    type: 'submit',
                    className: 'profile-search-go',
                    'aria-label': tr('memory.searchBtn', '搜索'),
                    title: tr('memory.searchBtn', '搜索'),
                    'data-profile-focus': 'search-go',
                }, [profileIcon('search')]),
                input,
            ]),
        ]);
    }

    function openProfileSearch() {
        profileSearchOpen = true;
        profileSearchReveal = true;
        if (profileView !== 'list') {
            profileView = 'list';
            profileArrive = true;
        }
        paintProfile();
    }

    // ``reveal`` brings the results into view: the search came from elsewhere on the page.
    async function runSearch(query, reveal) {
        const targetChar = activeCharacter;
        const words = (query || '').trim();
        // 同一个词再查一次是刷新（改完一条以后整份数据重取）：结果回来以前照旧摆着，展开的那一行、改到一半的字都留着
        const refresh = !reveal && Boolean(words) && words === searchQuery && Array.isArray(searchResults);
        searchQuery = words;
        const reqId = ++searchRequestId;
        searchPending = Boolean(searchQuery && targetChar) && !refresh;
        searchError = '';
        if (reveal) {
            // 带着词从别处过来：停在清单上，搜索框填上这个词并拿到焦点。
            if (profileView !== 'list') {
                profileView = 'list';
                profileArrive = true;
            }
            profileSearchOpen = true;
            profileSearchReveal = true;
        }
        if (!refresh) {
            searchResults = null;
            listState.openKey = '';
            listState.mode = '';
        }
        paintProfile();
        if (!searchQuery || !targetChar) return;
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
        if (searchError) searchResults = null;
        searchPending = false;
        paintProfile();
    }

    // 舞台上的清单：顶上是搜索，下面一行是这一类的名字和右端一句「记下了几条」，再下面是清单。
    function renderListStage(memories) {
        const searching = Boolean(searchQuery);
        const viewKey = listViewKey();
        const groups = memories.groups || {};
        const groupLabels = {
            about_you: tr('memory.groupAboutYou', '关于你'),
            relationship: tr('memory.groupRelationship', '我们的关系与回忆'),
            growth: tr('memory.groupGrowth', '因你而成长的 TA'),
            directives: tr('memory.groupDirectives', '禁提边界'),
        };
        const results = el('div', { id: 'memory-browse-results', className: 'profile-results' });
        let title;
        let aside = null;

        if (searching) {
            const found = searchResults || [];
            const count = searchPending ? '…' : (searchError ? '–' : found.length);
            title = tr('memory.searchResultsTitle', '搜索结果 ({{count}})', { count: count });
            aside = nkButton('ghost', tr('memory.clearSearchBtn', '清空'), {
                id: 'memory-search-clear',
                size: 'sm',
                'data-profile-focus': 'search-clear',
                onClick: function () {
                    profileSearchReveal = true;
                    runSearch('');
                },
            });
            if (searchPending) {
                results.appendChild(renderStageNote('loading', tr('memory.loading', '加载中...')));
            } else if (searchError) {
                results.appendChild(renderProfileEmpty(searchError, 'status'));
            } else if (!found.length && !hasRelated(viewKey)) {
                results.appendChild(renderProfileEmpty(tr('memory.noSearchResults', '没有找到与该关键词相关的长期记忆。'), 'status'));
            } else {
                results.appendChild(renderEntryList(found, viewKey));
            }
        } else if (activeProfileFilter === 'directives') {
            title = groupLabels.directives;
            aside = el('p', {
                className: 'profile-head-note',
                textContent: tr('memory.directiveCounts', '{{n}} 个话题 · {{m}} 条记忆', {
                    n: (memories.directives || []).length,
                    m: (memories.suppressed || []).length,
                }),
            });
            results.appendChild(renderDirectives(memories));
        } else {
            const items = groups[activeProfileFilter] || [];
            title = groupLabels[activeProfileFilter] || '';
            aside = el('p', {
                className: 'profile-head-note',
                textContent: tr('memory.profileListCount', '{{name}} 记下了 {{count}} 条', {
                    name: activeCharacter,
                    count: items.length,
                }),
            });
            if (!items.length && !hasRelated(viewKey)) {
                results.appendChild(renderProfileEmpty(
                    tr('memory.emptyGroupPlaceholder', '这一类还没有沉淀长期记忆，多聊聊天就会慢慢积累起来。')
                ));
            } else {
                results.appendChild(renderEntryList(items, viewKey));
            }
        }

        return el('section', {
            id: 'memory-browse-section',
            className: 'profile-main',
            'aria-label': tr('memory.browseMemories', '浏览记忆'),
            'data-searching': searching ? 'true' : 'false',
            'data-search-open': (profileSearchOpen || searching) ? 'true' : 'false',
        }, [
            renderSearchForm(),
            el('header', { className: 'profile-head' }, [
                el('h2', { className: 'profile-head-title', textContent: title }),
                aside,
            ]),
            results,
        ]);
    }

    // ── 健康诊断：左栏目录下面的一张小卡，和舞台上的完整诊断 ──

    function healthWords(health) {
        const status = health.overall_status || 'good';
        return {
            status: tr(
                'memory.healthStatus_' + status,
                status === 'bad'
                    ? '基础稳固，几处细节待整理'
                    : (status === 'warn' ? '整体很棒，稍作梳理更贴合你' : '记忆井井有条')
            ),
            cheer: tr(
                'memory.healthEncourage_' + status,
                status === 'bad'
                    ? '大部分记忆都在稳定工作，顺手整理一下标出的条目就能很快恢复最佳状态。'
                    : (status === 'warn'
                        ? '记忆库状态非常稳健！只有几处小细节可以顺手确认，整体已经很懂你啦。'
                        : '每一份被留下的回忆都清晰稳固，继续轻松聊天、留下更多印记吧。')
            ),
        };
    }

    function clampScore(score) {
        return Math.max(0, Math.min(100, Number(score) || 0));
    }

    // 分数的圆环：走过的一段是主色的实线，没走到的是槽的颜色。分数高的时候角上长一颗星。
    function renderScoreRing(score, size, stroke, starred) {
        const radius = (size - stroke) / 2;
        const around = 2 * Math.PI * radius;
        const part = clampScore(score) / 100 * around;
        const svg = document.createElementNS(SVG_NS, 'svg');
        svg.setAttribute('viewBox', '0 0 ' + size + ' ' + size);
        svg.setAttribute('aria-hidden', 'true');
        const circle = function (className) {
            const node = document.createElementNS(SVG_NS, 'circle');
            node.setAttribute('class', className);
            node.setAttribute('cx', String(size / 2));
            node.setAttribute('cy', String(size / 2));
            node.setAttribute('r', String(radius));
            node.setAttribute('stroke-width', String(stroke));
            svg.appendChild(node);
            return node;
        };
        circle('profile-ring-track');
        if (part > 0) {
            const arc = circle('profile-ring-arc');
            arc.setAttribute('stroke-dasharray', part.toFixed(1) + ' ' + (around - part + 1).toFixed(1));
            arc.setAttribute('transform', 'rotate(-90 ' + (size / 2) + ' ' + (size / 2) + ')');
        }
        const ring = el('span', { className: 'profile-ring' }, [
            svg,
            el('b', { className: 'profile-ring-num', textContent: String(score) }),
            starred ? el('i', { className: 'profile-ring-star', 'aria-hidden': 'true' }) : null,
        ]);
        ring.style.setProperty('--profile-ring', size + 'px');
        return ring;
    }

    function findingText(finding, withCode) {
        const text = tr('memory.finding_' + finding.code, finding.code, { count: finding.count });
        return withCode ? '[' + finding.code + '] ' + text : text;
    }

    // 小卡里的一个维度：名字、一条走到分数的线、分数、一个记号。这一维有要看一眼的发现时记号是小圆点，
    // 下面跟一行第一条发现（还有别的跟「+几」）；九十分以上又没有这类发现的是猫爪。
    function renderHealthCardDim(dim) {
        const notable = (dim.findings || []).filter(function (f) { return f.severity && f.severity !== 'info'; });
        const steady = !notable.length && Number(dim.score) >= 90;
        const bar = el('span', { className: 'profile-dim-bar' }, [el('i')]);
        bar.style.setProperty('--p', clampScore(dim.score) + '%');
        return el('li', { className: 'profile-dim' }, [
            el('span', { className: 'profile-dim-name', textContent: tr('memory.healthDim_' + dim.key, dim.key) }),
            bar,
            el('span', { className: 'profile-dim-score', textContent: String(dim.score) }),
            el('i', {
                className: 'profile-dim-mark' + (notable.length ? ' is-find' : (steady ? ' is-steady' : '')),
                'aria-hidden': 'true',
            }),
            notable.length ? el('span', { className: 'profile-dim-find' }, [
                el('span', { textContent: findingText(notable[0], false) }),
                notable.length > 1
                    ? el('span', { className: 'profile-dim-more', textContent: '+' + (notable.length - 1) })
                    : null,
            ]) : null,
        ]);
    }

    // 近 30 天的五个数：数字大、名字小。
    function renderHealthFlow(funnel) {
        const cells = [
            [funnel.facts_added, tr('memory.healthFlowAdded', '新记下')],
            [funnel.reflections_synthesized, tr('memory.healthFlowGuessed', '形成猜想')],
            [funnel.reflections_confirmed, tr('memory.healthFlowConfirmed', '确认')],
            [funnel.reflections_promoted, tr('memory.healthFlowPromoted', '转为长期记忆')],
            [funnel.reflections_denied, tr('memory.healthFlowDenied', '排除')],
        ];
        return el('div', { className: 'profile-flow' }, [
            el('span', { className: 'profile-flow-cap', textContent: tr('memory.healthFlowCaption', '近 30 天') }),
            el('dl', { className: 'profile-flow-cells' }, cells.map(function (cell) {
                return el('div', {}, [
                    el('dd', { textContent: String(cell[0] || 0) }),
                    el('dt', { textContent: cell[1] }),
                ]);
            })),
        ]);
    }

    function toggleHealthCard() {
        if (isProfileNarrow()) {
            healthCardPeek = !healthCardPeek;
            healthCardEntering = healthCardPeek;
        } else {
            healthCardFolded = !healthCardFolded;
            healthCardEntering = !healthCardFolded;
            try {
                window.localStorage.setItem(HEALTH_CARD_STORAGE_KEY, healthCardFolded ? 'true' : 'false');
            } catch (_e) {
                // ignore storage errors
            }
        }
        paintProfile();
    }

    function openHealthPage() {
        profileReturn = profileView === 'list' ? activeProfileFilter : 'ask';
        profileView = 'health';
        healthCardPeek = false;
        profileArrive = true;
        paintProfile();
        const back = document.querySelector('#memory-panel-profile .profile-back');
        if (back) back.focus({ preventScroll: true });
    }

    function closeHealthPage() {
        profileView = profileReturn === 'ask' ? 'ask' : 'list';
        profileArrive = true;
        paintProfile();
        const panel = document.getElementById('memory-panel-profile');
        for (const selector of ['.orbit-health-link', '.profile-health-full', '.profile-health-chip']) {
            const entry = panel?.querySelector(selector);
            if (entry && entry.offsetParent !== null) {
                entry.focus({ preventScroll: true });
                break;
            }
        }
    }

    // 左栏那一格里放两样：一颗带分数的圆环（窗口窄时才露出来，在目录那一行的右端）和小卡本身。
    // 宽窗口里小卡一直在，折起来只剩最上面一行；窄窗口里小卡平时收着，点了圆环从它下面落下来。
    // 完整诊断那一页不摆小卡；诊断数据没取到也不摆（目录照常）。
    function paintHealthCard(shell) {
        const slot = shell.querySelector('.profile-health-slot');
        const health = overviewData.health;
        if (!health || profileView === 'health') {
            slot.hidden = true;
            slot.textContent = '';
            return;
        }
        slot.hidden = false;
        const narrow = isProfileNarrow();
        const open = narrow ? healthCardPeek : !healthCardFolded;
        const words = healthWords(health);
        const starred = (health.overall_status || 'good') === 'good';
        const title = tr('memory.healthCardTitle', '健康诊断');
        const foldLabel = open ? tr('common.collapse', '收起') : tr('common.expand', '展开');

        const chip = el('button', {
            type: 'button',
            className: 'profile-health-chip',
            'aria-expanded': healthCardPeek ? 'true' : 'false',
            'aria-controls': 'memory-health-card',
            'aria-label': title + ' ' + health.overall_score,
            title: title + ' · ' + words.status,
            'data-profile-focus': 'health-chip',
            onClick: toggleHealthCard,
        }, [renderScoreRing(health.overall_score, 32, 4, starred)]);

        const head = el('header', { className: 'profile-health-head' }, [
            open ? renderScoreRing(health.overall_score, 72, 5, starred) : renderScoreRing(health.overall_score, 40, 4, starred),
            el('div', { className: 'profile-health-say' }, [
                el('span', { className: 'profile-health-label', textContent: title }),
                el('strong', { className: 'profile-health-status', textContent: words.status }),
            ]),
            el('button', {
                type: 'button',
                className: 'nk-iconbtn nk-iconbtn--sm profile-health-fold',
                'aria-expanded': open ? 'true' : 'false',
                'aria-controls': 'memory-health-card',
                'aria-label': foldLabel,
                title: foldLabel,
                'data-profile-focus': 'health-fold',
                onClick: function () {
                    const fromChip = isProfileNarrow();
                    toggleHealthCard();
                    // 窄窗口里收起以后小卡没了，焦点还给那颗圆环
                    if (fromChip) {
                        const next = document.querySelector('#memory-panel-profile .profile-health-chip');
                        if (next) next.focus({ preventScroll: true });
                    }
                },
            }, [profileIcon('caret', 'profile-caret')]),
        ]);
        const card = el('aside', {
            id: 'memory-health-card',
            className: 'profile-health-card' + (open ? ' is-open' : ' is-folded'),
            'aria-label': title,
        }, [head]);
        if (open) {
            card.appendChild(el('div', {
                id: 'memory-health-body',
                className: 'profile-health-body' + (healthCardEntering ? ' is-entering' : ''),
            }, [
                el('p', { className: 'profile-health-cheer', textContent: words.cheer }),
                el('ul', { className: 'profile-dims' }, (health.dimensions || []).map(renderHealthCardDim)),
                renderHealthFlow(health.funnel_30d || {}),
                el('footer', { className: 'profile-health-foot' }, [
                    profileLink('profile-more profile-health-full', tr('memory.healthCardFull', '完整诊断'), openHealthPage, {
                        'data-profile-focus': 'health-full',
                    }),
                ]),
            ]));
        }
        healthCardEntering = false;
        // 左栏不够高时小卡在自己里面滚：重画以后放回滚到的地方
        const shown = slot.querySelector('.profile-health-card');
        const scrollTop = shown ? shown.scrollTop : 0;
        repaintKeeping(slot, function () {
            slot.textContent = '';
            slot.appendChild(chip);
            slot.appendChild(card);
            slot.appendChild(profileLink('profile-more orbit-health-link', tr('memory.healthCardFull', '完整诊断'), openHealthPage, {
                'data-profile-focus': 'orbit-health',
            }));
        });
        card.scrollTop = scrollTop;
    }

    function healthMetricLine(dim) {
        const m = dim.metrics || {};
        if (dim.key === 'consistency') {
            return tr('memory.diagConsistencyMetrics', '待确认的冲突 {{c}} · 可信度偏低 {{n}} · 持续低分 {{s}}', {
                c: m.pending_corrections || 0,
                n: m.negative_evidence || 0,
                s: m.sub_zero_entries || 0,
            });
        }
        if (dim.key === 'redundancy') {
            return tr('memory.diagRedundancyMetrics', '可能重复 {{n}} 对', {
                n: m.near_duplicate_pairs || 0,
            });
        }
        if (dim.key === 'embedding') {
            return tr('memory.diagEmbeddingMetrics', '已生成搜索数据 {{e}}/{{t}} ({{p}}%) · 待更新 {{s}} · 有异常 {{c}}', {
                e: m.embedded || 0,
                t: m.total || 0,
                p: m.coverage_pct != null ? m.coverage_pct : 100,
                s: m.stale || 0,
                c: m.corrupt || 0,
            });
        }
        if (dim.key === 'structure') {
            return tr('memory.diagStructureMetrics', '编号重复 {{dup}} · 原记录找不到 {{d4}} · 猜想缺少来源 {{d1}}', {
                dup: m.duplicate_ids || 0,
                d4: m.dangling_fact_refs || 0,
                d1: m.sourceless_reflections || 0,
            });
        }
        if (dim.key === 'pipeline') {
            return tr('memory.diagPipelineMetrics', '待整理的记录 {{u}} · 久未处理的猜想 {{st}} · 近 30 天转为长期记忆 {{p}}', {
                u: m.unabsorbed_facts || 0,
                st: m.stalled_pending_reflections || 0,
                p: m.promoted_30d || 0,
            });
        }
        if (dim.key === 'freshness') {
            return tr('memory.diagFreshnessMetrics', '近 30 天新增 {{a}} · 暂不提起 {{sup}} · 避开的话题 {{dir}}', {
                a: m.recent_30d_activity || 0,
                sup: m.suppressed_entries || 0,
                dir: m.active_directives || 0,
            });
        }
        return '';
    }

    function exportHealthReport(health) {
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
    }

    // 开发者工具箱（开了「高级记忆诊断」才有）：导出脱敏诊断包、深度矛盾核查和它的结果、因果图的开关和因果图本体。
    function renderDevTools() {
        const box = el('section', { className: 'profile-dev', id: 'memory-dev-tools-box' }, [
            el('header', { className: 'profile-dev-head' }, [
                el('h3', { textContent: tr('memory.devToolsTitle', '高级因果分析与深度巡检') }),
                el('span', { className: 'profile-dev-badge', textContent: tr('memory.devModeBadge', '开发者模式') }),
            ]),
            el('div', { className: 'profile-acts' }, [
                nkButton('secondary', exportingMode === 'diagnostics'
                    ? tr('memory.exportingZip', '打包中...')
                    : tr('memory.exportDiagnosticsZip', '导出脱敏诊断包 (ZIP)'), {
                    id: 'memory-export-diagnostics-btn',
                    size: 'sm',
                    disabled: exportingMode === 'diagnostics',
                    'data-profile-focus': 'dev:export',
                    onClick: function () { handleExportZip('diagnostics'); },
                }),
                nkButton('secondary', deepConflictsLoading
                    ? tr('memory.deepConflictRunning', '正在深度核查...')
                    : tr('memory.deepConflictRunBtn', '深度矛盾核查 (LLM)'), {
                    id: 'memory-deep-conflict-btn',
                    size: 'sm',
                    disabled: deepConflictsLoading,
                    'data-profile-focus': 'dev:deep',
                    onClick: handleRunDeepConflictCheck,
                }),
                nkButton('secondary', dagExpanded
                    ? tr('memory.dagCollapseBtn', '收起 5 泳道因果图')
                    : tr('memory.dagExpandBtn', '展开 5 泳道因果图 (DAG)'), {
                    id: 'memory-dag-toggle-btn',
                    size: 'sm',
                    'aria-expanded': dagExpanded ? 'true' : 'false',
                    'data-profile-focus': 'dev:dag',
                    onClick: handleToggleDag,
                }),
            ]),
        ]);

        // Deep conflict results (if run)
        if (deepConflictsData && deepConflictsData.character_name === activeCharacter) {
            const summary = deepConflictsData.summary || {};
            const findings = deepConflictsData.findings || [];
            const panel = el('div', { className: 'profile-deep', id: 'memory-deep-conflict-results' }, [
                el('p', {
                    className: 'profile-deep-summary',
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
            ]);
            if (!findings.length) {
                panel.appendChild(el('p', {
                    className: 'profile-note',
                    textContent: tr('memory.deepConflictClean', '未发现需要重点复核的高相似冲突对，当前记忆一致性良好。'),
                }));
            } else {
                panel.appendChild(el('ul', { className: 'profile-deep-list' }, findings.map(function (f) {
                    const side = function (mark, part) {
                        return el('div', { className: 'profile-pair-side' }, [
                            el('span', { className: 'profile-pair-label', textContent: mark + ' · ' + ((part && part.kind) || '') }),
                            el('p', { className: 'profile-ask-text nk-voice', textContent: (part && part.text) || '' }),
                        ]);
                    };
                    return el('li', { className: 'profile-deep-item' }, [
                        el('div', { className: 'profile-deep-meta' }, [
                            el('span', { className: 'profile-find' }, [
                                el('i', {
                                    className: 'profile-dot' + (f.verdict === 'contradiction' ? ' is-warn' : ''),
                                    'aria-hidden': 'true',
                                }),
                                el('span', { textContent: tr('memory.verdict_' + f.verdict, f.verdict) }),
                            ]),
                            el('span', {
                                className: 'profile-deep-similarity',
                                textContent: Math.round((f.similarity || 0) * 100) + '%',
                            }),
                        ]),
                        el('div', { className: 'profile-pair' }, [side('A', f.left), side('B', f.right)]),
                        f.reason
                            ? el('p', {
                                className: 'profile-deep-reason',
                                textContent: f.reason + (f.suggestion ? ' · ' + f.suggestion : ''),
                            })
                            : null,
                    ]);
                })));
            }
            box.appendChild(panel);
        }

        // 5-Lane Causal DAG host
        if (dagExpanded) {
            const dagHost = el('div', { className: 'memory-dag-host', id: 'memory-dag-host' });
            if (dagLoading) {
                dagHost.appendChild(renderStageNote('loading', tr('memory.loading', '加载中...')));
            } else if (dagData && window.nekoMemoryDag && typeof window.nekoMemoryDag.mount === 'function') {
                window.nekoMemoryDag.mount(dagHost, dagData, {
                    onTrace: function (item) { openLineageDrawer(item); },
                });
            }
            box.appendChild(dagHost);
        }
        return box;
    }

    // 舞台上的完整诊断：返回、总分和一句状态、六个维度（分数、一行指标、全部发现）、近 30 天那一行、导出；
    // 开了「高级记忆诊断」时发现前面带代号，下面接开发者工具箱。
    function renderHealthPage(health) {
        const advMode = isAdvancedDiagnosticsEnabled();
        const words = healthWords(health);
        const groupLabels = {
            about_you: tr('memory.groupAboutYou', '关于你'),
            relationship: tr('memory.groupRelationship', '我们的关系与回忆'),
            growth: tr('memory.groupGrowth', '因你而成长的 TA'),
            directives: tr('memory.groupDirectives', '禁提边界'),
        };
        const backLabel = profileReturn === 'ask'
            ? tr('memory.attentionSectionTitle', '帮 TA 确认一下')
            : (searchQuery ? tr('memory.searchBtn', '搜索') : groupLabels[profileReturn]);
        const funnel = health.funnel_30d || {};
        return el('section', {
            className: 'profile-main profile-health',
            'aria-label': tr('memory.healthCardFull', '完整诊断'),
        }, [
            profileLink('profile-back', backLabel, closeHealthPage, { 'data-profile-focus': 'health-back' }),
            el('header', { className: 'profile-health-top' }, [
                el('div', { className: 'profile-health-score' }, [
                    el('span', { className: 'profile-score-num' }, [
                        el('span', { className: 'profile-score-big', textContent: String(health.overall_score) }),
                        el('span', { className: 'profile-score-of', textContent: '/100' }),
                    ]),
                    el('div', { className: 'profile-health-words' }, [
                        el('h2', { className: 'profile-health-title', textContent: words.status }),
                        el('p', { className: 'profile-note', textContent: words.cheer }),
                    ]),
                ]),
                nkButton('secondary', tr('memory.exportDiagnosticsJson', '导出诊断报告 (JSON)'), {
                    size: 'sm',
                    'data-profile-focus': 'health-export',
                    onClick: function () { exportHealthReport(health); },
                }),
            ]),
            el('ul', { className: 'profile-health-dims' }, (health.dimensions || []).map(function (dim) {
                const findings = dim.findings || [];
                return el('li', { className: 'profile-health-dim' }, [
                    el('span', { className: 'profile-health-dim-name', textContent: tr('memory.healthDim_' + dim.key, dim.key) }),
                    el('span', { className: 'profile-health-dim-score', textContent: String(dim.score) }),
                    el('span', { className: 'profile-health-dim-metric', textContent: healthMetricLine(dim) }),
                    findings.length ? el('span', { className: 'profile-health-dim-finds' }, findings.map(function (f) {
                        return el('span', { className: 'profile-find' }, [
                            el('i', {
                                className: 'profile-dot' + (f.severity && f.severity !== 'info' ? ' is-warn' : ''),
                                'aria-hidden': 'true',
                            }),
                            el('span', { textContent: findingText(f, advMode) }),
                        ]);
                    })) : null,
                ]);
            })),
            el('p', {
                className: 'profile-funnel',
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
            // Developer Mode deep inspection tools (strictly unlocked when toggle is ON)
            advMode ? renderDevTools() : null,
        ]);
    }

    // ── 骨架和重画 ──

    // 目录里点了一项：'ask' 是「帮 TA 确认一下」，别的是清单的一类。openKey：到了以后把这一条展开。
    function openProfileView(key, openKey) {
        const search = document.getElementById('memory-search-input');
        if (search) search.value = '';
        if (key === 'ask') {
            profileView = 'ask';
        } else {
            profileView = 'list';
            activeProfileFilter = key;
        }
        profileSearchOpen = false;
        profileArrive = true;
        listState.openKey = openKey || '';
        listState.mode = '';
        listState.versionsFolded = false;
        listState.entering = Boolean(openKey);
        listState.reveal = Boolean(openKey);
        if (searchQuery) {
            // runSearch 会把展开的那一条收起来：搜索清掉以后再放回去
            runSearch('');
            if (openKey) {
                listState.openKey = openKey;
                listState.entering = true;
                listState.reveal = true;
                paintProfile();
            }
        } else {
            paintProfile();
        }
    }

    function buildProfileShell() {
        const health = el('div', {
            className: 'profile-health-slot',
            onKeydown: function (event) {
                // 窄窗口里点开的小卡：Esc 把它收回去
                if (event.key !== 'Escape' || !healthCardPeek || !isProfileNarrow()) return;
                event.preventDefault();
                event.stopPropagation();
                healthCardPeek = false;
                paintProfile();
                const chip = health.querySelector('.profile-health-chip');
                if (chip) chip.focus({ preventScroll: true });
            },
        });
        return el('div', { className: 'profile-shell' }, [
            el('aside', { className: 'profile-side' }, [
                el('div', { className: 'orbit-profile-switch' }, [
                    el('button', { type: 'button', onClick: function () { openProfileView('ask'); } }),
                    el('button', { type: 'button', onClick: function () { openProfileView('about_you'); } }),
                ]),
                el('nav', { className: 'profile-toc' }),
                el('button', {
                    type: 'button',
                    className: 'nk-iconbtn nk-iconbtn--sm profile-search-toggle',
                    'data-profile-focus': 'search-toggle',
                    onClick: openProfileSearch,
                }, [profileIcon('search')]),
                health,
            ]),
            el('div', { className: 'profile-stage', tabindex: -1 }),
        ]);
    }

    // 目录：第一项「帮 TA 确认一下」带等确认的件数（没有时是一枚猫爪），后面四项是清单的四类各带条数。
    // 五颗按钮只造一次，之后只换字、换数、换当前是哪一项。
    function paintProfileToc(shell, memories, pending) {
        const toc = shell.querySelector('.profile-toc');
        const groups = memories.groups || {};
        const specs = [
            { key: 'ask', label: tr('memory.attentionSectionTitle', '帮 TA 确认一下'), count: pending },
            { key: 'about_you', label: tr('memory.groupAboutYou', '关于你'), count: (groups.about_you || []).length },
            { key: 'relationship', label: tr('memory.groupRelationship', '我们的关系与回忆'), count: (groups.relationship || []).length },
            { key: 'growth', label: tr('memory.groupGrowth', '因你而成长的 TA'), count: (groups.growth || []).length },
            {
                key: 'directives',
                label: tr('memory.groupDirectives', '禁提边界'),
                count: (memories.directives || []).length + (memories.suppressed || []).length,
            },
        ];
        const current = profileView === 'ask'
            ? 'ask'
            : (profileView === 'list' && !searchQuery ? activeProfileFilter : '');
        toc.setAttribute('aria-label', tr('memory.tabProfile', 'TA 眼中的你'));
        if (!toc.children.length) {
            specs.forEach(function (spec) {
                toc.appendChild(el('button', {
                    type: 'button',
                    className: 'profile-toc-item',
                    'data-profile-toc': spec.key,
                    'data-memory-filter': spec.key === 'ask' ? null : spec.key,
                    onClick: function () { openProfileView(spec.key); },
                }, [
                    el('span', { className: 'profile-toc-name' }),
                    spec.key === 'ask' ? el('span', { className: 'orbit-ask-label' }) : null,
                    el('span', { className: 'profile-toc-count' }),
                ]));
            });
        }
        const [confirm, categories] = shell.querySelector('.orbit-profile-switch').children;
        confirm.textContent = specs[0].label;
        categories.textContent = tr('memory.orbitCategories', '记忆分类');
        confirm.setAttribute('aria-pressed', String(current === 'ask'));
        categories.setAttribute('aria-pressed', String(current !== 'ask'));
        let currentItem = null;
        specs.forEach(function (spec, index) {
            const item = toc.children[index];
            const count = item.querySelector('.profile-toc-count');
            item.querySelector('.profile-toc-name').textContent = spec.label;
            if (spec.key === 'ask') item.querySelector('.orbit-ask-label').textContent = tr('memory.orbitPending', '待确认');
            // 没有等确认的事：数字的位置换成一枚猫爪
            const paw = spec.key === 'ask' && !spec.count;
            count.classList.toggle('is-paw', paw);
            count.textContent = paw ? '' : String(spec.count);
            if (spec.key === current) {
                item.setAttribute('aria-current', 'true');
                currentItem = item;
            } else {
                item.removeAttribute('aria-current');
            }
        });
        const searchLabel = tr('memory.searchFooterLabel', '按关键词查找某段记忆');
        const toggle = shell.querySelector('.profile-search-toggle');
        toggle.setAttribute('aria-label', searchLabel);
        toggle.title = searchLabel;
        // 目录横成一行、放不下的时候：当前那一项挪到看得见的地方
        if (currentItem && toc.scrollWidth > toc.clientWidth) revealWithin(toc, currentItem, true, 24);
    }

    function paintProfileStage(shell, memories, queue) {
        const stage = shell.querySelector('.profile-stage');
        let stageName;
        let build;
        if (profileView === 'health') {
            stageName = 'health';
            build = function () { return renderHealthPage(overviewData.health); };
        } else if (profileView === 'list') {
            stageName = 'list:' + (searchQuery ? 'search' : activeProfileFilter);
            build = function () { return renderListStage(memories); };
        } else if (queue.length) {
            stageName = 'ask';
            build = function () { return renderAskStage(queue); };
        } else {
            stageName = 'clear';
            build = function () { return renderClearStage(memories); };
        }
        const scrollId = stageName === 'ask' ? 'ask:' + queue[0].key : stageName;
        const same = profileScrollId === scrollId;
        // 圆盘里整道题在舞台上滚动，只有同一题重画才保留外层位置。
        const stageTop = same ? stage.scrollTop : 0;
        const scrolled = stage.querySelector('.profile-main, .profile-clear, .profile-ask-item');
        const scrollTop = scrolled ? scrolled.scrollTop : 0;
        profileScrollId = scrollId;
        stage.setAttribute('data-stage', stageName);
        shell.setAttribute('data-profile-stage', stageName.split(':')[0]);
        repaintKeeping(stage, function () {
            stage.textContent = '';
            stage.appendChild(build());
        });
        listState.entering = false;
        // 还是同一页：放回读到的地方，不替人滚
        const scroller = stage.querySelector('.profile-main, .profile-clear, .profile-ask-item');
        if (scroller && same) scroller.scrollTop = scrollTop;
        stage.scrollTop = stageTop;

        if (profileArrive && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
            // 换了一页：新的一页从看不见开始进，只动不透明度。
            stage.classList.add('is-arriving');
            void stage.offsetWidth;
            stage.classList.remove('is-arriving');
        }
        profileArrive = false;
        if (profileSearchReveal) {
            profileSearchReveal = false;
            const input = document.getElementById('memory-search-input');
            if (input) {
                input.value = searchQuery;
                input.focus({ preventScroll: true });
            }
        }
        if (listState.reveal) {
            listState.reveal = false;
            const current = stage.querySelector('.profile-item.is-current');
            if (current && scroller) revealWithin(scroller, current, false, 24);
        }
        if (askState.landed) {
            // 刚答完一件：焦点落到新换上来的这一件的名字上，不留在按钮上（按住回车不会一路答下去）
            askState.landed = false;
            if (stage.contains(document.activeElement)) focusAskTitle();
        }
    }

    // 只画这一页签自己（不碰边窗）。这一页签里点了什么要重画，都走这里。
    function paintProfile() {
        const panel = document.getElementById('memory-panel-profile');
        if (!panel) return;
        const ready = Boolean(activeCharacter && !overviewError && overviewData && overviewData.memories);
        const hadFocus = panel.contains(document.activeElement);
        let shell = panel.querySelector(':scope > .profile-shell');
        if (!ready) {
            panel.textContent = '';
            panel.appendChild(el('div', { id: 'memory-profile-toast-slot' }));
            renderActiveToastIntoHost();
            const note = renderOverviewNote();
            panel.appendChild(note);
            if (hadFocus) focusStageNote(note);
            return;
        }
        if (!shell) {
            panel.textContent = '';
            panel.appendChild(el('div', { id: 'memory-profile-toast-slot' }));
            shell = buildProfileShell();
            panel.appendChild(shell);
            renderActiveToastIntoHost();
        }
        const memories = overviewData.memories;
        settleAskAnswer();
        const queue = askQueue(memories);
        if (!queue.length) {
            askState.editingKey = '';
            askState.forgettingKey = '';
        }
        if (profileView === 'health' && !overviewData.health) profileView = 'ask';
        paintProfileToc(shell, memories, queue.length);
        paintHealthCard(shell);
        paintProfileStage(shell, memories, queue);
        // 焦点原来在「加载中」那句话上（按过「重试」）：内容来了，交给舞台上的标题，没有就落在舞台自己身上
        if (hadFocus && !panel.contains(document.activeElement)) {
            (document.getElementById('memory-attention-title') || shell.querySelector('.profile-stage'))
                .focus({ preventScroll: true });
        }
    }

    function renderProfilePanel() {
        renderCharacterCardPanel();
        renderVaultPanel();
        paintProfile();
    }

    function resetProfileState() {
        profileView = 'ask';
        profileReturn = 'ask';
        profileSearchOpen = false;
        profileSearchReveal = false;
        profileArrive = false;
        activeProfileFilter = 'about_you';
        askState.order = [];
        askState.done = 0;
        askState.answering = null;
        askState.editingKey = '';
        askState.forgettingKey = '';
        askState.landed = false;
        listState.openKey = '';
        listState.mode = '';
        listState.versionsFolded = false;
        listState.entering = false;
        listState.reveal = false;
        listState.busy = null;
        healthCardPeek = false;
        profileFace.name = null;
        profileFace.node = null;
        profileScrollId = '';
    }

    // 这一页签自己要听的几件事。要排在 init 里换角色的那个监听前面：它重画之前这里先把记着的东西清掉。
    function initProfileTab() {
        healthCardFolded = readHealthCardFolded();
        window.addEventListener('neko:memory-character-selected', function (event) {
            // 再选一次同一位是刷新：答到第几件、跳过的顺序、看着哪一类都留着
            const name = event && event.detail && event.detail.catName ? String(event.detail.catName) : '';
            if (name !== activeCharacter) resetProfileState();
        });
        // 从别的页签切进来（点页签、印记那一页的「去看看」）：停在目录第一项。
        window.addEventListener('neko:memory-tab-changed', function (event) {
            const detail = (event && event.detail) || {};
            if (detail.tab !== 'profile' || !detail.changed) return;
            profileView = 'ask';
            profileSearchOpen = false;
            healthCardPeek = false;
            listState.openKey = '';
            listState.mode = '';
            const memories = overviewData && overviewData.memories;
            // 上一轮都答完了：再进来就是平常「没有等你确认的事」的样子
            if (memories && !askQueue(memories).length) askState.done = 0;
            if (searchQuery) runSearch('');
            else paintProfile();
        });
        // 窗口跨过 1080：窄的时候小卡先折成圆环；变宽了回到这台设备记着的样子。
        window.matchMedia(PROFILE_NARROW_QUERY).addEventListener('change', function () {
            healthCardPeek = false;
            paintProfile();
        });
        // 窄窗口里点开的小卡盖在舞台上：点了别处就收回去。
        document.addEventListener('pointerdown', function (event) {
            if (!healthCardPeek || !isProfileNarrow()) return;
            const slot = document.querySelector('#memory-panel-profile .profile-health-slot');
            if (!slot || slot.contains(event.target)) return;
            healthCardPeek = false;
            // 只重画小卡：整页重画会把手指正按着的那颗按钮换掉，这一下就点空了
            paintHealthCard(slot.closest('.profile-shell'));
        });
    }

    // ── 边窗「角色初始设定」：只能看的几行 ──

    function renderCharacterCardPanel() {
        const host = document.getElementById('memory-character-card-content');
        const items = characterCardItems();
        document.getElementById('memory-character-card-trigger').disabled = !items.length;
        host.textContent = '';
        // 都是同一天写进来的：只在顶上说一次；不是同一天的各条自己写
        const day = sharedDay(items, 'created_at');
        host.appendChild(el('div', { className: 'memory-card-facts' }, [
            el('p', { className: 'memory-card-locked' }, [
                profileIcon('lock'),
                el('span', { className: 'memory-panel-hint', textContent: tr('memory.characterCardReadOnly', '受保护，只能看') }),
                day ? el('span', {
                    className: 'memory-panel-note',
                    textContent: tr('memory.characterCardWrittenOn', '{{date}}写入', { date: day }),
                }) : null,
            ]),
            el('ul', {}, items.map(function (item) { return renderCharacterCardRow(item, !day); })),
        ]));
        syncSideWindow();
    }

    function renderCharacterCardRow(item, dated) {
        const notes = renderEntryFlags(Object.assign({}, item, { protected: false }));
        if (dated && item.created_at) {
            notes.unshift(el('span', {
                textContent: tr('memory.characterCardWrittenOn', '{{date}}写入', { date: formatDayLabel(item.created_at) }),
            }));
        }
        if (item.permanent_suppression) {
            notes.push(el('span', { textContent: tr('memory.permanentlyRetiredNote', '该条印象已由自动整理退役，不会再被提起。') }));
        }
        return el('li', { className: 'memory-card-fact' }, [
            el('p', { className: 'memory-card-fact-text', textContent: item.text }),
            notes.length ? el('div', { className: 'memory-panel-note memory-card-fact-notes' }, notes) : null,
        ]);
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
        if (sideView) sideShown = sideView;
        ['vault', 'character-card'].forEach(function (view) {
            sideTrigger(view).setAttribute('aria-expanded', String(sideView === view));
            document.getElementById('memory-' + view + '-content').hidden = sideShown !== view;
        });
        const panel = document.getElementById('memory-side-panel');
        if (sideView) window.nekoMemorySurface.show(panel);
        else window.nekoMemorySurface.hide(panel);
        const card = sideShown === 'character-card';
        const count = card ? characterCardItems().length : snapshotsList.length;
        document.getElementById('memory-side-title').replaceChildren(
            (card ? tr('memory.badgeCardProtected', '角色初始设定') : tr('memory.vaultPanelTitle', '记忆保险箱')) + ' ',
            el('span', { className: 'memory-side-count', textContent: count ? String(count) : '' })
        );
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
                openPopover + '.modal-overlay, #memory-lineage-drawer:not([hidden]), #storage-location-overlay:not([hidden]), '
                + '#storage-location-modal:not([hidden]), #memory-unsaved-switch-dialog:not([hidden])'
            )) return;
            const view = sideView;
            setSideView('');
            sideTrigger(view).focus({ preventScroll: true });
        });
    }

    // ── 边窗「记忆保险箱」：最上面存一份，下面一个安全点一行 ──

    // 重画保险箱。里面有焦点、输入框里写到一半的字都留着（和「TA 眼中的你」同一套，见 repaintKeeping）。
    // focusKey：刚点的那一下要把焦点放到哪（写法是 data-profile-focus 去掉前面的 vault:）。
    function renderVaultPanel(focusKey) {
        const host = document.getElementById('memory-vault-content');
        const ready = Boolean(activeCharacter && !overviewError && overviewData && overviewData.memories);
        sideTrigger('vault').disabled = !ready;
        syncSideWindow();
        host.tabIndex = -1;
        repaintKeeping(host, function () {
            host.textContent = '';
            host.appendChild(ready ? renderMemoryVaultSection() : renderOverviewNote());
        });
        // 刚点开一行、刚问出一句：窗口矮的时候它多半在底下，挪到看得见的地方
        const current = vaultEntering || focusKey ? host.querySelector('.memory-vault-row.is-current[data-snapshot-id="' + CSS.escape(vaultOpenId) + '"]') : null;
        if (current) revealWithin(host.parentElement, current, false, 8, 24);
        vaultEntering = false;
        if (focusKey) focusVault([focusKey]);
    }

    // 按顺序找第一样点得了的，一样都没有就落在边窗自己身上。
    function focusVault(keys) {
        const host = document.getElementById('memory-vault-content');
        const target = keys.reduce(function (found, key) {
            return found || findProfileFocus(host, 'vault:' + key);
        }, null);
        (target || document.getElementById('memory-side-panel')).focus({ preventScroll: true });
    }

    // 一件事做完了：做的时候按钮都禁用着，焦点没了着落，交给接下来最该在的地方。人自己已经走到别处去了就不动。
    function returnVaultFocus(keys) {
        const active = document.activeElement;
        const adrift = !active || active === document.body
            || active.id === 'memory-vault-content' || active.id === 'memory-side-panel';
        if (sideView === 'vault' && adrift) focusVault(keys);
    }

    function vaultButton(kind, label, focusKey, onClick, attrs) {
        return nkButton(kind, label, Object.assign({
            size: 'sm',
            'data-profile-focus': 'vault:' + focusKey,
            disabled: isVaultBusy(),
            onClick: onClick,
        }, attrs || {}));
    }

    function renderMemoryVaultSection() {
        const vault = el('div', { id: 'memory-vault-section', className: 'memory-vault' });
        const label = el('input', {
            type: 'text',
            id: 'memory-snapshot-label-input',
            autocomplete: 'off',
            spellcheck: 'false',
            'aria-label': tr('memory.snapshotLabelName', '安全点的名字'),
            placeholder: tr('memory.snapshotLabelPlaceholder', '给它起个名字，可以不填'),
            'data-profile-keep': 'vault:label',
            'data-profile-focus': 'vault:label',
            onKeydown: function (event) {
                // 输入法正在组字时的回车是「上屏」
                if (event.key !== 'Enter' || event.isComposing) return;
                event.preventDefault();
                handleCreateSnapshot(label.value);
            },
        });
        vault.appendChild(el('div', { className: 'memory-vault-create' }, [
            el('div', { className: 'nk-field nk-field--row' }, [label]),
            vaultButton('tonal', snapshotCreating
                ? tr('memory.snapshotCreating', '创建中...')
                : tr('memory.snapshotCreateBtn', '创建安全点'), 'create', function () { handleCreateSnapshot(label.value); }, {
                id: 'memory-snapshot-create-btn',
                'aria-busy': snapshotCreating ? 'true' : null,
            }),
            vaultMaxKeep ? el('p', {
                className: 'memory-panel-note',
                textContent: tr('memory.vaultKeepNote', '手动的留最近 {{manual}} 份，自动的留最近 {{auto}} 份，同步删除前的留最近 {{sync}} 份', {
                    manual: vaultMaxKeep.manual,
                    auto: vaultMaxKeep.auto,
                    sync: vaultMaxKeep.sync,
                }),
            }) : null,
        ]));

        if (snapshotsList.length) {
            vault.appendChild(el('ul', { className: 'memory-vault-list' }, snapshotsList.map(renderVaultRow)));
        } else if (snapshotsLoading) {
            vault.appendChild(renderStageNote('loading', tr('memory.loading', '加载中...')));
        } else if (snapshotsFailed) {
            vault.appendChild(renderStageNote('error', tr('memory.vaultLoadFailed', '安全点没能读出来'),
                nkButton('secondary', tr('memory.retry', '重试'), {
                    size: 'sm',
                    'data-profile-focus': 'vault:reload',
                    onClick: async function () {
                        const reading = fetchSnapshots(activeCharacter);
                        const mine = snapshotsRequestId;
                        renderVaultPanel();
                        await reading;
                        // 换了角色、又读了一次：这一次的回来得再晚，焦点也不归它管
                        if (mine === snapshotsRequestId) returnVaultFocus(['reload', 'label']);
                    },
                })));
        } else {
            vault.appendChild(renderProfileEmpty(tr('memory.vaultEmpty', '还没有安全点，随时可以给现在的记忆留一份')));
        }
        return vault;
    }

    function toggleVaultRow(id) {
        const opening = vaultOpenId !== id;
        vaultOpenId = opening ? id : '';
        vaultEntering = opening;
        snapshotConfirmation = null;
        renderVaultPanel();
    }

    // 「12月10日 21:30」
    function formatMomentLabel(iso) {
        const date = new Date(iso || NaN);
        if (Number.isNaN(date.getTime())) return '';
        return formatDayLabel(iso) + ' ' + String(date.getHours()).padStart(2, '0') + ':' + String(date.getMinutes()).padStart(2, '0');
    }

    // 一个安全点一行：手动的是一颗星，自动的是一颗小点；名字，下面一行小字写时间和里面有多少条。
    // 点一行才展开，露出「恢复至此」「删除」；两样都在原地再确认一次。
    function renderVaultRow(snap) {
        const id = snap.snapshot_id;
        const stats = snap.stats || {};
        const manual = (snap.reason || 'manual') === 'manual';
        const reason = tr('memory.snapshotReason_' + (snap.reason || 'manual'), snap.reason || 'manual');
        // 没起名的、自动建的备份没有能看的名字（编号或一串时间），写它是哪一种。
        const label = String(snap.label || '').trim();
        const named = manual && label && label !== id && !/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(label);
        const confirming = snapshotConfirmation && snapshotConfirmation.id === id ? snapshotConfirmation.action : '';
        const working = snapshotDeletingId === id ? 'delete' : (snapshotRestoringId === id ? 'restore' : '');
        const failed = snapshotDeleteErrors.get(id) || '';
        // 上次没删干净的备份：只剩「再删一次」可做，不用展开。
        const pendingDelete = Boolean(snap.pending_delete);
        const open = pendingDelete || Boolean(working) || vaultOpenId === id;

        const words = [
            el('i', {
                className: 'memory-vault-mark' + (manual ? '' : ' is-auto'),
                role: named ? 'img' : null,
                'aria-label': named ? reason : null,
                'aria-hidden': named ? null : 'true',
            }),
            el('span', { className: 'memory-panel-name memory-vault-label', textContent: named ? label : reason }),
            el('span', { className: 'memory-panel-note memory-vault-when' }, [
                el('span', { textContent: formatMomentLabel(snap.created_at) }),
                pendingDelete ? null : el('span', {
                    textContent: tr('memory.snapshotStatsLine', '了解 {{p}} · 猜想 {{r}} · 事实 {{f}}', {
                        p: stats.persona_count || 0,
                        r: stats.reflections_count || 0,
                        f: stats.facts_count || 0,
                    }),
                }),
            ]),
        ];
        return el('li', {
            className: 'memory-vault-row' + (open ? ' is-current' : ''),
            'data-snapshot-id': id,
        }, [
            pendingDelete
                ? el('div', { className: 'memory-vault-save' }, words)
                : el('button', {
                    type: 'button',
                    className: 'memory-vault-save',
                    'aria-expanded': open ? 'true' : 'false',
                    'data-profile-focus': 'vault:row:' + id,
                    onClick: function () { toggleVaultRow(id); },
                }, words),
            open ? renderVaultRowOpened(id, confirming, working, pendingDelete, failed) : null,
        ]);
    }

    function renderVaultRowOpened(id, confirming, working, pendingDelete, failed) {
        const deleting = confirming === 'delete';
        const question = deleting
            ? tr('memory.snapshotConfirmDeleteTitle', '删掉这个安全点？')
            : tr('memory.snapshotConfirmRestoreTitle', '恢复到这一份？');
        const ask = function (action) {
            if (isVaultBusy()) return;
            snapshotConfirmation = { id: id, action: action };
            renderVaultPanel('cancel:' + id);
        };
        const cancel = function () {
            snapshotConfirmation = null;
            renderVaultPanel(confirming + ':' + id);
        };
        let content;
        if (working) {
            content = [el('div', { className: 'memory-panel-acts' }, [
                vaultButton(working === 'delete' ? 'danger' : 'tonal', working === 'delete'
                    ? tr('memory.snapshotDeleting', '删除中…')
                    : tr('memory.snapshotRestoring', '恢复中...'), working + ':' + id, null, { 'aria-busy': 'true' }),
            ])];
        } else if (confirming) {
            content = [
                el('p', { className: 'memory-panel-name', textContent: question }),
                el('p', {
                    className: 'memory-panel-hint',
                    textContent: deleting
                        ? tr('memory.snapshotConfirmDeleteHint', '删了以后就不能再恢复到这里')
                        : tr('memory.snapshotConfirmRestoreHint', '现在的记忆会先自动留一份'),
                }),
                el('div', { className: 'memory-panel-acts is-end' }, [
                    vaultButton('ghost', tr('memory.cancel', '取消'), 'cancel:' + id, cancel, { 'data-snapshot-action': 'cancel' }),
                    // 连着点的第二下不算数：第一下点的「恢复至此」「删除」就在这附近
                    vaultButton(deleting ? 'danger' : 'tonal', deleting
                        ? tr('memory.snapshotConfirmDeleteBtn', '确认删除')
                        : tr('memory.snapshotConfirmRestoreBtn', '确认恢复'), 'confirm:' + id, function (event) {
                        if (event.detail > 1) return;
                        if (deleting) handleDeleteSnapshot(id);
                        else handleRestoreSnapshot(id);
                    }, { 'data-snapshot-action': 'confirm' }),
                ]),
            ];
        } else {
            const note = failed || (pendingDelete ? tr('memory.snapshotDeleteFailed', '删除备份失败，请重试') : '');
            content = [
                note ? el('p', { className: 'memory-panel-hint memory-vault-failed', role: 'status', textContent: note }) : null,
                el('div', { className: 'memory-panel-acts' }, pendingDelete
                    ? [vaultButton('danger', tr('memory.retry', '重试'), 'retry:' + id, function () { handleDeleteSnapshot(id); }, {
                        'data-snapshot-action': 'delete',
                    })]
                    : [
                        vaultButton('tonal', tr('memory.snapshotRestoreBtn', '恢复至此'), 'restore:' + id, function () { ask('restore'); }, {
                            'data-snapshot-action': 'restore',
                        }),
                        el('span', { className: 'memory-panel-note', textContent: tr('memory.snapshotRestoreNote', '现在的会先留一份') }),
                        vaultButton('danger', tr('memory.snapshotDeleteBtn', '删除'), 'delete:' + id, function () { ask('delete'); }, {
                            className: 'nk-btn nk-btn--danger nk-btn--sm is-last',
                            'data-snapshot-action': 'delete',
                        }),
                    ]),
            ];
        }
        return el('div', {
            className: 'memory-vault-open' + (vaultEntering && vaultOpenId === id ? ' is-entering' : ''),
            role: confirming ? 'group' : null,
            'aria-label': confirming ? question : null,
            onKeydown: confirming ? function (event) {
                // Esc 先收回这一问，再按才收边窗
                if (event.key !== 'Escape') return;
                event.preventDefault();
                event.stopPropagation();
                cancel();
            } : null,
        }, content);
    }

    function init() {
        initSideWindow();
        initProfileTab();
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
            if (ev.key !== 'Escape' || document.querySelector('.modal-overlay')) return;
            const drawer = document.getElementById('memory-lineage-drawer');
            if (drawer && !drawer.hidden) closeLineageDrawer();
        });

        window.addEventListener('neko:memory-character-selected', function (evt) {
            const catName = (evt && evt.detail && evt.detail.catName) ? String(evt.detail.catName) : '';
            if (catName && catName === activeCharacter) {
                // 在列表里再选一次同一位是刷新：新的一份取到了再换上，在那以前照旧摆着。
                // 停在哪一页、读到哪、选中哪颗星、改到一半的字，都不动。停在出错那一页时和按「重试」一样
                const failed = Boolean(overviewError);
                // 因果图和深度核查不在重取的那一份里，留着就是旧话：收掉，要看再点一次
                const outdated = dagExpanded || Boolean(deepConflictsData);
                dataVersion += 1;
                dagData = null;
                dagExpanded = false;
                deepConflictsData = null;
                fetchOverview(catName);
                if (failed) renderImprintPanel();
                if (failed || outdated) renderProfilePanel();
                return;
            }
            clusterPageView.key = '';
            imprintPage = '';
            letterReading.at = 0;
            letterReading.section = '';
            mapReadingAt = 0;
            relatedCheckContext = null;
            relatedRequestId += 1;
            searchRequestId += 1;
            searchQuery = '';
            searchResults = null;
            searchPending = false;
            searchError = '';
            // 加载时旧节点会离开文档，即使天数相同也不能沿用中断的计数。
            daysCounter = null;
            statStart = null;
            activeCharacter = catName;
            overviewData = null;
            starMapData = null;
            starMapFailed = false;
            snapshotsList = [];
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
            snapshotDeleteErrors.clear();
            snapshotsFailed = false;
            vaultOpenId = '';
            exportingMode = '';
            dropRefreshNotice();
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
