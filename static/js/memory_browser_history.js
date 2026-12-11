(function () {
    'use strict';

    const PREFS_STORAGE_KEY = 'neko.memoryBrowser.historyPrefs';
    const PAGE_LIMIT = 30;
    const SCROLL_PREFETCH_PX = 240;
    const SCHEDULE_INTERVAL_MS = 180;

    let panelEl = null;
    let mounted = false;
    let activeCharacter = '';
    let activeTab = 'imprint';
    let needsLoad = false;

    // Filter state (never persisted to storage)
    let draftQuery = '';
    let activeQuery = '';
    let selectedDay = '';
    let selectedRole = 'all';
    let prefs = loadPrefs();

    // Feed state
    let entries = [];
    let seenIds = new Set();
    let nextCursor = null;
    let hasMore = false;
    let available = true;
    let started = false;
    let feedBusy = false;
    let feedError = false;
    let scanningEmptyBatch = false;
    let feedRequestId = 0;
    let feedController = null;
    let loadTimer = 0;

    // Context view state
    let anchorId = null;
    let contextEntries = [];
    let contextBusy = false;
    let contextError = false;
    let contextRequestId = 0;
    let contextController = null;
    let savedScrollTop = 0;
    let contextTargetId = null;

    // Cached DOM refs created on mount
    let refs = null;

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

    function htr(subkey, fallback, vars) {
        return tr('memory.history.' + subkey, fallback, vars);
    }

    function loadPrefs() {
        try {
            const raw = JSON.parse(window.localStorage.getItem(PREFS_STORAGE_KEY) || '{}');
            return {
                order: raw && raw.order === 'asc' ? 'asc' : 'desc',
                times: !raw || raw.times !== false,
            };
        } catch (_e) {
            return { order: 'desc', times: true };
        }
    }

    function savePrefs() {
        try {
            window.localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify({
                order: prefs.order,
                times: prefs.times,
            }));
        } catch (_e) {
            // Storage can be disabled in private browsing contexts.
        }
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
                    node.textContent = String(v);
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
            children.forEach(function (child) {
                if (child === null || child === undefined) return;
                if (typeof child === 'string') {
                    node.appendChild(document.createTextNode(child));
                } else {
                    node.appendChild(child);
                }
            });
        }
        return node;
    }

    function escapeRegExp(text) {
        return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    }

    function appendHighlightedText(parent, text, query) {
        const content = String(text || '');
        if (!query) {
            parent.appendChild(document.createTextNode(content));
            return;
        }
        const pattern = new RegExp('(' + escapeRegExp(query) + ')', 'gi');
        const parts = content.split(pattern);
        parts.forEach(function (part, idx) {
            if (!part) return;
            if (idx % 2 === 1) {
                parent.appendChild(el('mark', { textContent: part }));
            } else {
                parent.appendChild(document.createTextNode(part));
            }
        });
    }

    function abortFeedRequest() {
        if (loadTimer) {
            window.clearTimeout(loadTimer);
            loadTimer = 0;
        }
        if (feedController) {
            feedController.abort();
            feedController = null;
        }
        feedRequestId += 1;
        feedBusy = false;
        scanningEmptyBatch = false;
    }

    function abortContextRequest() {
        if (contextController) {
            contextController.abort();
            contextController = null;
        }
        contextRequestId += 1;
        contextBusy = false;
    }

    function buildRowNode(entry, isContext) {
        const isUser = entry.role === 'user';
        const isAnchor = isContext && anchorId !== null && entry.id === anchorId;
        const classes = ['chat-archive-row', isUser ? 'is-user' : 'is-assistant'];
        if (isAnchor) classes.push('is-anchor');

        const speakerName = isUser
            ? htr('speakerUser', '你')
            : (activeCharacter || htr('speakerAssistant', '角色'));

        const headChildren = [
            el('strong', { className: 'chat-archive-speaker', textContent: speakerName }),
        ];
        if (prefs.times && entry.time) {
            headChildren.push(el('time', { className: 'chat-archive-time', textContent: entry.time }));
        }
        headChildren.push(el('span', { className: 'chat-archive-row-id', textContent: '#' + entry.id }));

        const textEl = el('p', { className: 'chat-archive-text' });
        appendHighlightedText(textEl, entry.text, activeQuery);

        const children = [
            el('div', { className: 'chat-archive-row-head' }, headChildren),
            textEl,
        ];

        if (!isContext) {
            const ctxBtn = el('button', {
                type: 'button',
                className: 'memory-pill-btn is-sm chat-archive-context-btn',
                textContent: htr('viewContext', '查看上下文'),
                onClick: function () {
                    openContext(entry.id);
                },
            });
            children.push(el('div', { className: 'chat-archive-row-actions' }, [ctxBtn]));
        }

        return el('article', {
            className: classes.join(' '),
            'data-history-id': String(entry.id),
            'data-role': entry.role,
        }, children);
    }

    function mountShell() {
        if (mounted || !panelEl) return;
        mounted = true;
        panelEl.textContent = '';

        const searchInput = el('input', {
            type: 'search',
            id: 'memory-history-search-input',
            className: 'memory-search-input',
            maxlength: '200',
            autocomplete: 'off',
        });
        searchInput.addEventListener('input', function () {
            draftQuery = searchInput.value;
            syncClearSearchButton();
        });

        const clearSearchBtn = el('button', {
            type: 'button',
            id: 'memory-history-clear-search-btn',
            className: 'memory-pill-btn is-sm',
            hidden: true,
            onClick: function () {
                draftQuery = '';
                searchInput.value = '';
                syncClearSearchButton();
                if (activeQuery) {
                    activeQuery = '';
                    closeContext(false);
                    resetAndLoadFeed();
                }
                searchInput.focus();
            },
        });

        const searchSubmitBtn = el('button', {
            type: 'submit',
            id: 'memory-history-search-btn',
            className: 'memory-pill-btn is-primary',
        });

        const searchForm = el('form', {
            className: 'chat-archive-search-form',
            onSubmit: function (ev) {
                ev.preventDefault();
                activeQuery = draftQuery.trim();
                closeContext(false);
                resetAndLoadFeed();
            },
        }, [searchInput, clearSearchBtn, searchSubmitBtn]);

        const prevDayBtn = el('button', {
            type: 'button',
            id: 'memory-history-prev-day-btn',
            className: 'memory-pill-btn is-sm chat-archive-day-step',
            textContent: '‹',
            onClick: function () {
                shiftDay(-1);
            },
        });
        const dateInput = el('input', {
            type: 'date',
            id: 'memory-history-date-input',
            className: 'chat-archive-date-input',
            onChange: function () {
                selectedDay = dateInput.value || '';
                syncAllDatesButton();
                closeContext(false);
                resetAndLoadFeed();
            },
        });
        const nextDayBtn = el('button', {
            type: 'button',
            id: 'memory-history-next-day-btn',
            className: 'memory-pill-btn is-sm chat-archive-day-step',
            textContent: '›',
            onClick: function () {
                shiftDay(1);
            },
        });
        const allDatesBtn = el('button', {
            type: 'button',
            id: 'memory-history-all-dates-btn',
            className: 'memory-pill-btn is-sm',
            onClick: function () {
                if (!selectedDay) return;
                selectedDay = '';
                dateInput.value = '';
                syncAllDatesButton();
                closeContext(false);
                resetAndLoadFeed();
            },
        });
        const dateLabelText = el('span');
        const dateGroup = el('div', { className: 'chat-archive-date-group' }, [
            el('label', { className: 'chat-archive-control-label', for: 'memory-history-date-input' }, [dateLabelText]),
            prevDayBtn,
            dateInput,
            nextDayBtn,
            allDatesBtn,
        ]);

        const roleOptAll = el('option', { value: 'all' });
        const roleOptUser = el('option', { value: 'user' });
        const roleOptAssistant = el('option', { value: 'assistant' });
        const roleSelect = el('select', {
            id: 'memory-history-role-select',
            className: 'chat-archive-select',
            onChange: function () {
                selectedRole = roleSelect.value || 'all';
                closeContext(false);
                resetAndLoadFeed();
            },
        }, [roleOptAll, roleOptUser, roleOptAssistant]);
        const roleLabelText = el('span');
        const roleLabel = el('label', { className: 'chat-archive-control-label', for: 'memory-history-role-select' }, [
            roleLabelText,
            roleSelect,
        ]);

        const orderOptDesc = el('option', { value: 'desc' });
        const orderOptAsc = el('option', { value: 'asc' });
        const orderSelect = el('select', {
            id: 'memory-history-order-select',
            className: 'chat-archive-select',
            onChange: function () {
                prefs.order = orderSelect.value === 'asc' ? 'asc' : 'desc';
                savePrefs();
                closeContext(false);
                resetAndLoadFeed();
            },
        }, [orderOptDesc, orderOptAsc]);
        orderSelect.value = prefs.order;
        const orderLabelText = el('span');
        const orderLabel = el('label', { className: 'chat-archive-control-label', for: 'memory-history-order-select' }, [
            orderLabelText,
            orderSelect,
        ]);

        const showTimeCheckbox = el('input', {
            type: 'checkbox',
            id: 'memory-history-show-time-checkbox',
            onChange: function () {
                prefs.times = Boolean(showTimeCheckbox.checked);
                savePrefs();
                rerenderEntries();
                if (anchorId !== null) renderContextResults();
            },
        });
        showTimeCheckbox.checked = prefs.times;
        const showTimeText = el('span');
        const showTimeLabel = el('label', { className: 'chat-archive-toggle-label', for: 'memory-history-show-time-checkbox' }, [
            showTimeCheckbox,
            showTimeText,
        ]);

        const filtersRow = el('div', { className: 'chat-archive-filters' }, [
            dateGroup,
            roleLabel,
            orderLabel,
            showTimeLabel,
        ]);

        const toolbar = el('div', { className: 'chat-archive-toolbar' }, [searchForm, filtersRow]);

        // List view
        const listItemsEl = el('div', { id: 'memory-history-items', className: 'chat-archive-items' });
        const listStatusEl = el('div', {
            id: 'memory-history-status',
            className: 'chat-archive-status',
            'aria-live': 'polite',
        });
        const listScrollEl = el('div', {
            id: 'memory-history-list-scroll',
            className: 'chat-archive-scroll',
        }, [listItemsEl, listStatusEl]);
        listScrollEl.addEventListener('scroll', function () {
            maybeScheduleNextBatch();
        });
        const listViewEl = el('div', {
            id: 'memory-history-list-view',
            className: 'chat-archive-list-view',
        }, [listScrollEl]);

        // Context view
        const contextBackBtn = el('button', {
            type: 'button',
            id: 'memory-history-context-back-btn',
            className: 'memory-pill-btn is-sm',
            onClick: function () {
                closeContext(true);
            },
        });
        const contextTitleEl = el('span', { className: 'chat-archive-context-title' });
        const contextBarEl = el('div', { className: 'chat-archive-context-bar' }, [
            contextBackBtn,
            contextTitleEl,
        ]);
        const contextItemsEl = el('div', { id: 'memory-history-context-items', className: 'chat-archive-items' });
        const contextStatusEl = el('div', {
            id: 'memory-history-context-status',
            className: 'chat-archive-status',
            'aria-live': 'polite',
        });
        const contextScrollEl = el('div', {
            id: 'memory-history-context-scroll',
            className: 'chat-archive-scroll',
        }, [contextItemsEl, contextStatusEl]);
        const contextViewEl = el('div', {
            id: 'memory-history-context-view',
            className: 'chat-archive-context-view',
            hidden: true,
        }, [contextBarEl, contextScrollEl]);

        const bodyEl = el('div', { className: 'chat-archive-body' }, [listViewEl, contextViewEl]);

        const footerNoteEl = el('span');
        const footerCountEl = el('span');
        const footerEl = el('div', { className: 'chat-archive-footer' }, [footerNoteEl, footerCountEl]);

        panelEl.appendChild(toolbar);
        panelEl.appendChild(bodyEl);
        panelEl.appendChild(footerEl);

        refs = {
            searchInput: searchInput,
            clearSearchBtn: clearSearchBtn,
            searchSubmitBtn: searchSubmitBtn,
            prevDayBtn: prevDayBtn,
            dateInput: dateInput,
            nextDayBtn: nextDayBtn,
            allDatesBtn: allDatesBtn,
            dateLabelText: dateLabelText,
            roleSelect: roleSelect,
            roleOptAll: roleOptAll,
            roleOptUser: roleOptUser,
            roleOptAssistant: roleOptAssistant,
            roleLabelText: roleLabelText,
            orderSelect: orderSelect,
            orderOptDesc: orderOptDesc,
            orderOptAsc: orderOptAsc,
            orderLabelText: orderLabelText,
            showTimeCheckbox: showTimeCheckbox,
            showTimeText: showTimeText,
            listViewEl: listViewEl,
            listScrollEl: listScrollEl,
            listItemsEl: listItemsEl,
            listStatusEl: listStatusEl,
            contextViewEl: contextViewEl,
            contextBackBtn: contextBackBtn,
            contextTitleEl: contextTitleEl,
            contextScrollEl: contextScrollEl,
            contextItemsEl: contextItemsEl,
            contextStatusEl: contextStatusEl,
            footerNoteEl: footerNoteEl,
            footerCountEl: footerCountEl,
        };

        applyStaticCopy();
        syncClearSearchButton();
        syncAllDatesButton();
        renderFeedStatus();
    }

    function applyStaticCopy() {
        if (!refs) return;
        refs.searchInput.placeholder = htr('searchPlaceholder', '搜索历史对话中的文字...');
        refs.searchInput.setAttribute('aria-label', htr('searchLabel', '搜索历史对话'));
        refs.clearSearchBtn.textContent = htr('clearSearch', '清除');
        refs.searchSubmitBtn.textContent = htr('searchBtn', '搜索');
        refs.dateLabelText.textContent = htr('dateLabel', '日期');
        refs.prevDayBtn.setAttribute('aria-label', htr('prevDay', '前一天'));
        refs.prevDayBtn.title = htr('prevDay', '前一天');
        refs.nextDayBtn.setAttribute('aria-label', htr('nextDay', '后一天'));
        refs.nextDayBtn.title = htr('nextDay', '后一天');
        refs.allDatesBtn.textContent = htr('allDates', '全部日期');
        refs.roleLabelText.textContent = htr('speakerLabel', '发言人');
        refs.roleOptAll.textContent = htr('speakerAll', '全部');
        refs.roleOptUser.textContent = htr('speakerUser', '你');
        refs.roleOptAssistant.textContent = activeCharacter || htr('speakerAssistant', '角色');
        refs.orderLabelText.textContent = htr('orderLabel', '排序');
        refs.orderOptDesc.textContent = htr('orderNewest', '最新在前');
        refs.orderOptAsc.textContent = htr('orderOldest', '最早在前');
        refs.showTimeText.textContent = htr('showTime', '显示时间');
        refs.contextBackBtn.textContent = htr('backToList', '返回列表');
        refs.contextTitleEl.textContent = htr('contextTitle', '同次对话上下文');
        refs.footerNoteEl.textContent = htr('savedOnlyNote', '只读浏览已归档的原始聊天记录；刚刚进行的对话稍后归档后可查。');
        syncFooterCount();
    }

    function syncClearSearchButton() {
        if (!refs) return;
        refs.clearSearchBtn.hidden = !(draftQuery || activeQuery);
    }

    function syncAllDatesButton() {
        if (!refs) return;
        refs.allDatesBtn.disabled = !selectedDay;
    }

    function syncFooterCount() {
        if (!refs) return;
        if (!activeCharacter || !started || !available) {
            refs.footerCountEl.textContent = '';
            return;
        }
        refs.footerCountEl.textContent = htr('loadedCount', '已加载 {{count}} 条', { count: entries.length });
    }

    function shiftDay(delta) {
        const base = selectedDay ? new Date(selectedDay + 'T12:00:00') : new Date();
        base.setDate(base.getDate() + delta);
        const y = base.getFullYear();
        const m = String(base.getMonth() + 1).padStart(2, '0');
        const d = String(base.getDate()).padStart(2, '0');
        selectedDay = y + '-' + m + '-' + d;
        if (refs) {
            refs.dateInput.value = selectedDay;
        }
        syncAllDatesButton();
        closeContext(false);
        resetAndLoadFeed();
    }

    function rerenderEntries() {
        if (!refs) return;
        refs.listItemsEl.textContent = '';
        const frag = document.createDocumentFragment();
        entries.forEach(function (entry) {
            frag.appendChild(buildRowNode(entry, false));
        });
        refs.listItemsEl.appendChild(frag);
    }

    function appendEntries(newRows) {
        if (!refs || !newRows.length) return;
        const frag = document.createDocumentFragment();
        newRows.forEach(function (entry) {
            if (seenIds.has(entry.id)) return;
            seenIds.add(entry.id);
            entries.push(entry);
            frag.appendChild(buildRowNode(entry, false));
        });
        refs.listItemsEl.appendChild(frag);
    }

    function renderFeedStatus() {
        if (!refs) return;
        refs.listStatusEl.textContent = '';
        syncFooterCount();

        if (!activeCharacter) {
            refs.listStatusEl.appendChild(el('div', {
                className: 'memory-empty-state',
                textContent: htr('selectCharacter', '请在左侧选择一个角色以浏览历史对话。'),
            }));
            return;
        }

        if (feedBusy) {
            refs.listStatusEl.appendChild(el('div', {
                textContent: scanningEmptyBatch
                    ? htr('scanningMore', '正在继续检索更早的记录...')
                    : tr('memory.loading', '加载中...'),
            }));
            return;
        }

        if (feedError) {
            const retryBtn = el('button', {
                type: 'button',
                className: 'memory-pill-btn is-sm',
                textContent: tr('common.retry', '重试'),
                onClick: function () {
                    feedError = false;
                    loadNextBatch();
                },
            });
            refs.listStatusEl.appendChild(el('div', {
                className: 'chat-archive-status-error',
                role: 'alert',
            }, [
                el('span', { textContent: htr('loadError', '加载历史对话失败，请稍后重试。') }),
                retryBtn,
            ]));
            return;
        }

        if (!started) return;

        if (!available) {
            refs.listStatusEl.appendChild(el('div', {
                className: 'memory-empty-state',
                textContent: htr('archiveUnavailable', '该角色目前还没有归档的历史对话记录。'),
            }));
            return;
        }

        if (hasMore) {
            refs.listStatusEl.appendChild(el('button', {
                type: 'button',
                id: 'memory-history-load-more-btn',
                className: 'memory-pill-btn is-sm',
                textContent: htr('loadMore', '加载更多'),
                onClick: function () {
                    loadNextBatch();
                },
            }));
            return;
        }

        if (entries.length === 0) {
            refs.listStatusEl.appendChild(el('div', {
                className: 'memory-empty-state',
                textContent: htr('empty', '没有找到符合条件的对话记录。'),
            }));
            return;
        }

        refs.listStatusEl.appendChild(el('div', {
            textContent: htr('endOfHistory', '已显示全部记录'),
        }));
    }

    function maybeScheduleNextBatch() {
        if (!refs || activeTab !== 'history' || anchorId !== null) return;
        if (!activeCharacter || !hasMore || feedBusy || feedError || loadTimer) return;
        const scroller = refs.listScrollEl;
        const nearBottom = (scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight) <= SCROLL_PREFETCH_PX;
        if (!nearBottom) return;
        loadTimer = window.setTimeout(function () {
            loadTimer = 0;
            loadNextBatch();
        }, SCHEDULE_INTERVAL_MS);
    }

    function resetAndLoadFeed() {
        abortFeedRequest();
        entries = [];
        seenIds = new Set();
        nextCursor = null;
        hasMore = false;
        available = true;
        started = false;
        feedError = false;
        scanningEmptyBatch = false;
        if (refs) {
            refs.listItemsEl.textContent = '';
            refs.listScrollEl.scrollTop = 0;
        }
        if (!activeCharacter) {
            needsLoad = false;
            renderFeedStatus();
            return;
        }
        if (activeTab !== 'history') {
            needsLoad = true;
            renderFeedStatus();
            return;
        }
        needsLoad = false;
        loadNextBatch();
    }

    async function loadNextBatch() {
        if (!activeCharacter || feedBusy) return;
        if (started && !hasMore) return;

        const reqId = ++feedRequestId;
        const controller = new AbortController();
        feedController = controller;
        feedBusy = true;
        feedError = false;
        renderFeedStatus();

        const params = new URLSearchParams({
            character: activeCharacter,
            q: activeQuery,
            role: selectedRole,
            limit: String(PAGE_LIMIT),
            order: prefs.order,
        });
        if (selectedDay) {
            params.set('day', selectedDay);
        }
        if (nextCursor !== null) {
            params.set('cursor', String(nextCursor));
        }

        try {
            const resp = await fetch('/api/chat-history/messages?' + params.toString(), {
                signal: controller.signal,
                cache: 'no-store',
                credentials: 'same-origin',
            });
            if (!resp.ok) {
                throw new Error('history_http_' + resp.status);
            }
            const data = await resp.json();
            if (reqId !== feedRequestId || controller.signal.aborted) return;

            started = true;
            available = data.available !== false;
            const rows = Array.isArray(data.messages) ? data.messages : [];
            nextCursor = (data.nextCursor !== null && data.nextCursor !== undefined)
                ? data.nextCursor
                : null;
            hasMore = nextCursor !== null;
            appendEntries(rows);
            feedBusy = false;
            feedController = null;

            // Continue scanning automatically when a 5,000-row scan budget batch yields no visible matches yet.
            if (rows.length === 0 && hasMore && activeTab === 'history' && anchorId === null) {
                scanningEmptyBatch = true;
                renderFeedStatus();
                loadTimer = window.setTimeout(function () {
                    loadTimer = 0;
                    loadNextBatch();
                }, SCHEDULE_INTERVAL_MS);
                return;
            }
            scanningEmptyBatch = false;
            renderFeedStatus();
            maybeScheduleNextBatch();
        } catch (err) {
            if (err && err.name === 'AbortError') return;
            if (reqId !== feedRequestId) return;
            feedBusy = false;
            feedController = null;
            scanningEmptyBatch = false;
            feedError = true;
            renderFeedStatus();
        }
    }

    function renderContextResults() {
        if (!refs) return;
        refs.contextItemsEl.textContent = '';
        refs.contextStatusEl.textContent = '';

        if (contextBusy) {
            refs.contextStatusEl.appendChild(el('div', {
                textContent: tr('memory.loading', '加载中...'),
            }));
            return;
        }

        if (contextError) {
            const retryBtn = el('button', {
                type: 'button',
                className: 'memory-pill-btn is-sm',
                textContent: tr('common.retry', '重试'),
                onClick: function () {
                    if (anchorId !== null) fetchContext(anchorId);
                },
            });
            refs.contextStatusEl.appendChild(el('div', {
                className: 'chat-archive-status-error',
                role: 'alert',
            }, [
                el('span', { textContent: htr('contextError', '加载上下文失败，请稍后重试。') }),
                retryBtn,
            ]));
            return;
        }

        const frag = document.createDocumentFragment();
        contextEntries.forEach(function (entry) {
            frag.appendChild(buildRowNode(entry, true));
        });
        refs.contextItemsEl.appendChild(frag);

        if (anchorId !== null) {
            const target = refs.contextItemsEl.querySelector('[data-history-id="' + String(anchorId) + '"]');
            if (target && typeof target.scrollIntoView === 'function') {
                target.scrollIntoView({ block: 'center' });
            }
        }
    }

    async function fetchContext(targetId) {
        if (!activeCharacter) return;
        abortContextRequest();
        const reqId = ++contextRequestId;
        const controller = new AbortController();
        contextController = controller;
        contextBusy = true;
        contextError = false;
        contextEntries = [];
        renderContextResults();

        const params = new URLSearchParams({
            character: activeCharacter,
            anchor: String(targetId),
        });
        try {
            const resp = await fetch('/api/chat-history/messages?' + params.toString(), {
                signal: controller.signal,
                cache: 'no-store',
                credentials: 'same-origin',
            });
            if (!resp.ok) {
                throw new Error('context_http_' + resp.status);
            }
            const data = await resp.json();
            if (reqId !== contextRequestId || controller.signal.aborted) return;
            contextEntries = Array.isArray(data.messages) ? data.messages : [];
            contextBusy = false;
            contextController = null;
            renderContextResults();
        } catch (err) {
            if (err && err.name === 'AbortError') return;
            if (reqId !== contextRequestId) return;
            contextBusy = false;
            contextController = null;
            contextError = true;
            renderContextResults();
        }
    }

    function openContext(targetId) {
        if (!refs || !activeCharacter) return;
        savedScrollTop = refs.listScrollEl.scrollTop;
        contextTargetId = targetId;
        anchorId = targetId;
        refs.listViewEl.hidden = true;
        refs.contextViewEl.hidden = false;
        refs.contextBackBtn.focus();
        fetchContext(targetId);
    }

    function closeContext(restoreFocus) {
        abortContextRequest();
        const hadContext = anchorId !== null;
        anchorId = null;
        contextEntries = [];
        contextError = false;
        if (!refs) return;
        refs.contextViewEl.hidden = true;
        refs.listViewEl.hidden = false;
        if (hadContext) {
            refs.listScrollEl.scrollTop = savedScrollTop;
        }
        if (restoreFocus && hadContext) {
            const selector = contextTargetId !== null
                ? '[data-history-id="' + String(contextTargetId) + '"] .chat-archive-context-btn'
                : '';
            const btn = selector ? refs.listItemsEl.querySelector(selector) : null;
            if (btn && typeof btn.focus === 'function') {
                btn.focus();
            } else if (refs.searchInput && typeof refs.searchInput.focus === 'function') {
                refs.searchInput.focus();
            }
        }
        if (hadContext) {
            contextTargetId = null;
            maybeScheduleNextBatch();
        }
    }

    function handleCharacterSelected(catName) {
        const nextName = catName ? String(catName) : '';
        activeCharacter = nextName;
        closeContext(false);
        applyStaticCopy();
        resetAndLoadFeed();
    }

    function handleTabChanged(tabName) {
        activeTab = tabName || 'imprint';
        if (activeTab === 'history') {
            if (!mounted) mountShell();
            if (needsLoad && activeCharacter) {
                needsLoad = false;
                loadNextBatch();
            } else {
                maybeScheduleNextBatch();
            }
        } else if (loadTimer) {
            window.clearTimeout(loadTimer);
            loadTimer = 0;
        }
    }

    function hasOpenOverlay() {
        const openPopover = CSS.supports && CSS.supports('selector(:popover-open)') ? ':popover-open, ' : '';
        return Boolean(
            document.body.classList.contains('memory-aux-panel-open')
            || document.querySelector(
                openPopover
                + '#memory-lineage-drawer:not([hidden]), '
                + '#storage-location-overlay:not([hidden]), '
                + '#storage-location-modal:not([hidden]), '
                + '#memory-unsaved-switch-dialog:not([hidden])'
            )
        );
    }

    function init() {
        panelEl = document.getElementById('memory-panel-history');
        if (!panelEl) return;
        mountShell();

        if (window.nekoMemoryImprint && typeof window.nekoMemoryImprint.getActiveTab === 'function') {
            activeTab = window.nekoMemoryImprint.getActiveTab();
        } else {
            const selectedBtn = document.querySelector('#memory-view-tabs .memory-view-tab[aria-selected="true"]');
            if (selectedBtn) {
                activeTab = selectedBtn.getAttribute('data-memory-tab') || 'imprint';
            }
        }

        const currentRoleBtn = document.querySelector('#memory-file-list .cat-btn[aria-current="true"]');
        if (currentRoleBtn) {
            activeCharacter = currentRoleBtn.getAttribute('data-catname') || '';
            applyStaticCopy();
            resetAndLoadFeed();
        }

        window.addEventListener('neko:memory-character-selected', function (evt) {
            const catName = (evt && evt.detail && evt.detail.catName) ? String(evt.detail.catName) : '';
            handleCharacterSelected(catName);
        });

        window.addEventListener('neko:memory-tab-changed', function (evt) {
            const tab = (evt && evt.detail && evt.detail.tab) ? String(evt.detail.tab) : 'imprint';
            handleTabChanged(tab);
        });

        window.addEventListener('neko:memory-limited-state', function () {
            abortFeedRequest();
            closeContext(false);
        });

        window.addEventListener('localechange', function () {
            applyStaticCopy();
            rerenderEntries();
            renderFeedStatus();
            if (anchorId !== null) renderContextResults();
        });

        document.addEventListener('keydown', function (ev) {
            if (ev.key !== 'Escape' || ev.defaultPrevented) return;
            if (activeTab !== 'history' || anchorId === null) return;
            if (hasOpenOverlay()) return;
            if (!panelEl.contains(document.activeElement) && document.activeElement !== document.body) return;
            ev.preventDefault();
            closeContext(true);
        });

        window.nekoMemoryHistory = {
            refresh: function () {
                closeContext(false);
                resetAndLoadFeed();
            },
            isContextOpen: function () {
                return anchorId !== null;
            },
        };
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
